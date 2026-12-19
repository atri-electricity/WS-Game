# -*- coding: utf-8 -*-
"""反事实价值：模拟执行候选动作，用「执行后局面价值 − 执行前局面价值」评分。

## 出处

《AI策略2》的核心公式：

    V(effect | state) = V(state_after) − V(state_before)

并明确指出「AI 不需要理解效果，只需要能评估执行效果后的局面」。
本项目此前的做法（`_effect_value` / `_play_card_value`）是**手工把操作翻译成资源变动**，
那正是这轮修掉 4 个 bug 的根源（别名没归一、成本漏算、双重计费、换潮当检索）。
反事实价值绕开翻译：直接让引擎执行，再评估。

## 实现要点

* **不能改真状态**：用「手工浅拷贝」（比 `deepcopy` 快 274 倍：
  0.027ms vs 7.38ms 复制全部 55 个卡实例）。`CardInstance` 用 `__new__` + `__dict__.update`。
* Game 的浅拷贝不需要复制 `players`（那是真状态引用），只需替换 p1/p2 的引用。
* 只实现**单步**模拟（执行一个动作后立即评估），不做多步搜索。
"""
from __future__ import annotations

import os
import random
from typing import List, Optional, Tuple
from ws.game import _MarkerList

__all__ = ["clone_game", "simulate_play", "state_value", "candidate_values"]


# 克隆映射：一次 `clone_game` 期间累积 `id(原实例) → 克隆实例`。
# 用途：把 `EffectContext`（source/targets/peeked 都是真局面的 CardInstance）平移到克隆局面 ——
# `choose_option` 的「结合具体效果及局面」评估需要在克隆上执行选项的步骤链。
_CLONE_MAP: dict = {}
_CLONE_MAP_ON = False


def clone_map_of(g) -> dict:
    """取某个克隆局面自带的 `id(原) → 克隆` 映射；没有就返回空 dict。"""
    try:
        return dict(getattr(g, "_clone_map", None) or {})
    except Exception:
        return {}

def _map_obj(v, m: dict, depth: int = 0):
    """把值里的卡实例递归换成克隆里的对应实例；其它类型原样返回。"""
    if v is None or isinstance(v, (str, int, float, bool, bytes)):
        return v
    nv = m.get(id(v))
    if nv is not None:
        return nv
    if depth > 4:
        return v
    if isinstance(v, list):
        return [_map_obj(x, m, depth + 1) for x in v]
    if isinstance(v, tuple):
        return tuple(_map_obj(x, m, depth + 1) for x in v)
    if isinstance(v, set):
        return {_map_obj(x, m, depth + 1) for x in v}
    if isinstance(v, dict):
        return {k: _map_obj(x, m, depth + 1) for k, x in v.items()}
    return v


def clone_ctx(ctx, g_clone, ai=None):
    """把真局面的 `EffectContext` 平移到克隆局面（用 `clone_map_of(g_clone)` 的映射）。

    用途：`choose_option` 要「结合具体效果及局面」评估选项 ⇒ 必须在克隆上执行选项的步骤链，
    而步骤链读的是 ctx 里的 source/targets/peeked…（都指向真局面）。这里递归映射它们。

    映射不到的实例**原样保留**（宁可保守，也不要凭空造实例）；
    调用方可以用 `ctx_leaks(new, 真game)` 检查有没有漏网的真实例。
    """
    from .effects import EffectContext
    m = clone_map_of(g_clone)
    me = None
    try:
        p0 = g_clone.players[0]
        me = p0 if p0.name == getattr(getattr(ctx, "player", None), "name", "") else g_clone.players[1]
    except Exception:
        try:
            me = g_clone.players[0]
        except Exception:
            me = None
    ctrl = ai if ai is not None else getattr(ctx, "controller", None)
    new = EffectContext(g_clone, me, _map_obj(getattr(ctx, "source", None), m), ctrl)
    for k, v in list(getattr(ctx, "__dict__", {}).items()):
        if k in ("game", "player", "controller", "source"):
            continue
        try:
            setattr(new, k, _map_obj(v, m))
        except Exception:
            pass
    return new


def _real_card_ids(game) -> set:
    """真局面里所有卡实例的 id（用于泄漏检查）。"""
    out = set()
    for p in getattr(game, "players", None) or []:
        for z in ("deck", "hand", "waiting_room", "clock", "stock", "level",
                  "climax_area", "memory"):
            for c in (getattr(p, z, None) or []):
                if c is not None:
                    out.add(id(c))
        for c in (getattr(p, "stage", None) or {}).values():
            if c is not None:
                out.add(id(c))
    return out


def ctx_leaks(ctx_new, game_real) -> int:
    """新 ctx 里还残留多少个**真局面**的卡实例（0 = 干净）。"""
    real = _real_card_ids(game_real)
    n = 0

    def _walk(v, d=0):
        nonlocal n
        if v is None or d > 4:
            return
        if id(v) in real:
            n += 1
            return
        if isinstance(v, (list, tuple, set)):
            for x in v:
                _walk(x, d + 1)
        elif isinstance(v, dict):
            for x in v.values():
                _walk(x, d + 1)

    for k, v in list(getattr(ctx_new, "__dict__", {}).items()):
        if k == "game":
            continue
        _walk(v)
    return n



def _shallow_card(inst):
    """CardInstance 手工浅拷贝（比 deepcopy 快约 274 倍）。"""
    from .game import CardInstance
    new = CardInstance.__new__(CardInstance)
    new.__dict__.update(inst.__dict__)
    if _CLONE_MAP_ON:
        try:
            _CLONE_MAP[id(inst)] = new
        except Exception:
            pass
    return new


def _rebind_owner(ci, player):
    """把浅拷贝出来的卡实例（及其指示物）改绑到克隆体玩家。

    **为什么必须做**：`Game._remove_from_zone` 用 `ci.owner` 去定位卡所在的区域
    列表（`for lst in (owner.hand, owner.stock, ...)`），而 `_shallow_card` 只做
    `__dict__.update`，所以新实例的 `owner` 仍指向**真玩家**——克隆体上出牌时
    `ci in owner.hand` 找不到这张牌，于是什么都不移除。

    后果（实测）：模拟里「出牌/弃牌不消耗手牌」，`state_value` 的「手牌差」特征
    在真实决策点上贡献恒为 0；真局面倒是不被污染，但那个隔离性是**以失真为代价**
    换来的，模拟评分为此系统性低估出牌的手牌成本。

    指示物（`ci.markers`）同理，而且 `markers` 本身是**共享列表**，必须一并复制，
    否则修好 owner 之后，「角色离场→指示物送入休息室」会改到真卡实例。
    """
    ci.owner = player
    mks = getattr(ci, "markers", None)
    if mks:
        new_mks = []
        for mk in mks:
            if mk is None:
                new_mks.append(None)
            else:
                nm = _shallow_card(mk)
                nm.owner = player
                new_mks.append(nm)
        ci.markers = _MarkerList(ci, new_mks)
    return ci


def _shallow_player(p, new_game, deep_zones=None):
    """复制一个 PlayerState。

    `deep_zones=None` → 复制**所有**区域的卡实例（最安全，但最慢）。
    `deep_zones={...}` → 只对这些区域的卡实例做浅拷贝，其余列表新建但**共享卡实例**。

    为什么要这个开关：cProfile 显示 `_shallow_card` 是深模拟里最大的单项
    （2000 次/20 次前瞻 → 每次 clone 复制 ≈100 个实例，实测 0.383s）。
    但出牌决策只会改动很少的区域——对手的休息室/时钟/等级区在模拟中不会被碰。
    """
    new = type(p)(p.name, [])
    new.game = new_game
    ALL = ("deck", "hand", "waiting_room", "clock", "stock", "level",
           "climax_area", "memory")
    for zone in ALL:
        src = getattr(p, zone, None)
        if not isinstance(src, list):
            continue
        if deep_zones is None or zone in deep_zones:
            setattr(new, zone, [_rebind_owner(_shallow_card(c), new)
                                if c is not None else None
                                for c in src])
        else:
            setattr(new, zone, list(src))     # 新列表，共享卡实例
    if deep_zones is None or "stage" in deep_zones:
        new.stage = {k: (_rebind_owner(_shallow_card(v), new)
                         if v is not None else None)
                     for k, v in (p.stage or {}).items()}
    else:
        new.stage = dict(p.stage or {})
    for attr in ("alive", "is_ai", "max_hand_size", "refresh_points"):
        if hasattr(p, attr):
            setattr(new, attr, getattr(p, attr))
    return new


# 对照开关（spec `+oldclone`）：`clone_game` **不**复制卡实例上的容器属性（旧行为）。
OLD_CLONE = False

# 顾问模式开关：**只用玩家可见信息**。
#   * 对手手牌内容、对手牌库内容都不可见（对手场面/时计/等级/库存/休息室/高潮区/回忆区、
#     双方牌库张数、对手手牌**张数**是公开的）；
#   * 打开后：斩杀计算里的「对手压缩率」退回公开估计（`public_opp_compression`），对手牌库的
#     触发密度按不可知处理，对手手牌内容不参与「对手可支付效果伤害」估计；
#   * `ws/ai_plan.py` 的「AI 模拟策略」弹窗在分析与推演期间打开它 ⇒ AI 与玩家信息相同。
PUBLIC_INFO_ONLY = False


# 对手的**公开**区域（里面出现过的高潮卡算「已露面」）
_OPP_PUBLIC_ZONES = ("waiting_room", "climax_area", "clock", "level", "memory")


def public_opp_compression(view, total_climaxes: float = 8.0) -> float:
    """仅用**公开信息**估计对手牌库的高潮密度（替代 `view.compression(False)`）。

    公开：对手已露面的潮（休息室/高潮区/时计/等级/回忆区）、双方牌库张数、对手手牌张数。
    未知：牌库与手牌里还剩几张潮 ⇒ 按「未露面的潮在牌库+手牌里均匀分布」估计。
    标准构筑 50 张 8 潮（本仓库 CSM 卡组实测 50/8），故 `total_climaxes` 默认 8。
    """
    seen = 0.0
    for zone in _OPP_PUBLIC_ZONES:
        try:
            for ci in view.cards_of(zone, False):
                if ci is not None and getattr(ci.card, "is_climax", False):
                    seen += 1.0
        except Exception:
            pass
    hidden = 0
    for _get in (lambda: view.opp_deck_count, lambda: view.opp_hand_count):
        try:
            hidden += int(_get())
        except Exception:
            pass
    if hidden <= 0:
        return 0.0
    return max(0.0, min(1.0, (float(total_climaxes) - seen) / float(hidden)))


# 卡实例上会被引擎改动的容器属性：`_shallow_card` 只做 `__dict__.update`，所以这些
# list/dict/set 在克隆体与真卡之间**是同一个对象**。
# 实测（`_verify_ai_plan_readonly.py`）：在克隆上推演时 `GainAbility` 往 `extra_abilities`
# 追加，**真卡**的 extra_abilities 条数从 0 变成 2。
# 后果不止「模拟失真」：AI 在真对局里做前瞻，就会把前瞻里授予的能力留在真卡上。
_ZONE_ATTRS = ("hand", "deck", "stock", "waiting_room", "clock", "level", "memory",
               "climax_area")


def _copy_card_containers(ci, seen=None):
    """把一张卡实例上的可变容器换成副本，切断与真卡实例的共享（含指示物一层）。"""
    if ci is None:
        return
    if seen is None:
        seen = set()
    if id(ci) in seen:
        return
    seen.add(id(ci))
    for k, v in list(getattr(ci, "__dict__", {}).items()):
        if isinstance(v, (list, dict, set)):
            try:
                setattr(ci, k, v.copy() if hasattr(v, "copy") else type(v)(v))
            except Exception:
                pass
    for mk in list(getattr(ci, "markers", None) or []):
        _copy_card_containers(mk, seen)


def _isolate_card_containers(g) -> None:
    """克隆局面里每张卡实例的容器属性逐个复制（`clone_game` 末尾调用）。"""
    for p in g.players:
        for attr in _ZONE_ATTRS:
            for ci in list(getattr(p, attr, None) or []):
                _copy_card_containers(ci)
        for ci in list((getattr(p, "stage", None) or {}).values()):
            _copy_card_containers(ci)


def clone_game(game):
    """浅拷贝 Game + 双方 PlayerState，用于「试算」。

    返回的新 game 与真 game 隔离：改它不会影响真局面。
    （注意：卡牌静态数据 `Card` 是共享的——它是只读的，不需要复制。）
    """
    import copy as _copy
    g = type(game).__new__(type(game))
    g.__dict__.update(game.__dict__)
    # 只深拷贝「会被改动」的区域：双方手牌/舞台/牌库/库存/休息室。
    # 时钟/等级区/高潮区/回忆区不改卡实例，共享即可（省一半 _shallow_card）。
    # 风险：共享的卡实例一旦被模拟改动就会污染真状态——
    # 脚本 tools\check_simulate.py 会验证隔离性。
    # 必须复制**所有**区域的卡实例并重绑 owner。
    # 旧实现只深拷 hand/deck/waiting_room/stock/stage，clock/level/memory/climax_area
    # 共享卡实例（省一半 _shallow_card）—— 但那些实例的 `owner` 仍指向**真** player，
    # 而引擎的 `_remove_from_zone(ci)` 是靠 `ci.owner` 找区域的。于是模拟里任何
    # 「移动时钟区/等级区/回忆区的卡」的操作都会落到真局面上：实测 +simatk 下
    # `_pay_done_go → execute → _move → move_to` 把**真时钟**清了 22 次、真休息室
    # 多出 22 张，第 2 回合的实际手牌就全变了。这是所有模拟路径共同的地雷。
    global _CLONE_MAP_ON
    _CLONE_MAP.clear()
    _CLONE_MAP_ON = True
    deep = None
    p1 = _shallow_player(game.players[0], g, deep)
    p2 = _shallow_player(game.players[1], g, deep)
    p1.opponent = p2
    p2.opponent = p1
    g.players = [p1, p2]
    # 重绑定所有仍指向**真** PlayerState 的属性。`g.__dict__.update(game.__dict__)`
    # 会把 `turn_player` 这类属性一并拷过来，它们仍指向真对象 —— 引擎里读它们的
    # 地方就会改到真局面。实测：`+simatk` 下模拟的攻击结算走到升级检查
    # （`check_level_up(g.turn_player)`），把**真时钟**清空了（clock 3 → 0），
    # 于是第 2 回合的实际手牌/时计全变、胜率被手工路径打到 83%。
    for _k, _v in list(g.__dict__.items()):
        if _v is game.players[0]:
            g.__dict__[_k] = p1
        elif _v is game.players[1]:
            g.__dict__[_k] = p2
    # rng 必须独立：模拟会消耗随机数，不能污染真实序列
    if hasattr(game, "rng") and game.rng is not None:
        try:
            # 用真 rng 的**状态**派生种子：既独立（不污染真序列），又可复现
            # （同一局面 → 同一模拟随机序列）。旧实现是
            # `random.Random(random.random())`，依赖全局未播种 rng，于是同一个
            # 局面每次模拟都给出不同分数 —— 实测同一 gid 连跑两次，40 组里 38 组
            # 胜负/回合数不同，所有 A/B 对照都失去意义。
            _st = game.rng.getstate()
            g.rng = random.Random(_st[1][0] if _st and _st[1] else 0)
        except Exception:
            g.rng = random.Random(0)
    # 这几个容器会被效果改写，复制一份
    for attr in ("event_queue", "damage_events", "custom_events",
                 "abilities_used_this_turn", "extra_trigger_checks",
                 "retired_this_turn"):
        v = getattr(game, attr, None)
        if isinstance(v, (list, dict, set)):
            setattr(g, attr, _copy.copy(v))
    # 卡实例上的容器属性也必须独立（见 `_isolate_card_containers` 的说明）：
    # 否则模拟里的 GainAbility / 指示物操作会写到**真卡**上。对照开关 `+oldclone`。
    if not OLD_CLONE:
        _isolate_card_containers(g)
    _CLONE_MAP_ON = False
    try:
        g._clone_map = dict(_CLONE_MAP)
    except Exception:
        pass
    return g


# ---- 学到的价值函数（tools/train_value.py 的产物）----------------------
# 与下面那套人工权重并列，用 `+learned` 开关切换。
#   人工版：力量差÷1000、手牌×2、费用×1.5… —— 本质是把**手工程序又写了一遍**，
#          没有手工没有的信息，所以「手工评估 + 搜索」的增量价值为零（实测
#          +sim 52.5%、2 步前瞻 61.7%、对抗前瞻 61.7%，全部不优于纯手工）。
#   学到版：直接用自对弈的**整局胜负**回归「局面 → 胜率」，31 维特征见
#          `ws/features.py:global_features`。它学到的权重方向都符合直觉
#          （等级差为负、时钟差为负、牌库厚为正…），且不依赖任何专家意见。
_LEARNED: dict = {}          # 懒加载缓存：{模型路径: (w, b)}
_DEFAULT_MODEL = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "value_model.json")


# 对照开关（spec `+olddmg`）：`_effect_damage` 的 DamageRepeat 回到旧口径
# （N·M 点、无取消折算），用于隔离验证 §12.6 的实例结构修正。
OLD_DMG = False


def _load_learned(path: str = ""):
    """按路径加载价值模型（带缓存）。

    支持按路径区分，是为了能做「**同一次 A/B 里两侧各用一个模型**」的对照实验
    （`+lpath<name>` → ws/value_<name>.json）。缓存必须以路径为键：早先只缓存
    单个模型，两侧就只能共用同一个文件，根本做不了这种对照。

    权重长度决定使用多少维特征 —— `learned_state_value` 用的是 zip(w, x)，
    按短的截断，所以 44 维的旧模型加载到 57 维特征上会自动只取前 44 维，
    正好等于「加这批新特征之前」的模型。
    """
    p = path or _DEFAULT_MODEL
    if p in _LEARNED:
        return _LEARNED[p]
    w = b = None
    try:
        import json as _json
        with open(p, "r", encoding="utf-8") as fh:
            d = _json.load(fh)
        w = [float(x) for x in d["w"]]
        b = float(d.get("b", 0.0))
    except Exception:
        w = b = None
    _LEARNED[p] = (w, b)
    return _LEARNED[p]


def learned_state_value(view, ai) -> Optional[float]:
    """学到的价值模型评估局面（±10 量纲）。模型缺失时返回 None。"""
    w, b = _load_learned(getattr(ai, "learned_value_path", "") or "")
    if w is None:
        return None
    try:
        import math as _math
        from .features import global_features
        x = global_features(view._g, view._me)
        z = float(b)
        for wi, xi in zip(w, x):
            z += wi * float(xi)
        if z < -30.0:
            return -10.0
        if z > 30.0:
            return 10.0
        return (1.0 / (1.0 + _math.exp(-z)) - 0.5) * 20.0
    except Exception:
        return None


# ---------------------------------------------------------------- 已授予能力（投资型操作）
# `extra_abilities` 是 `Step` 列表：真能力是 `Step("GainAbility", [trigger], body)`、
# 再演是 `Step("EncoreAbility", args)`、纯标记是 `Step("GainSpecialEffect"|"CantReverse"|…)`。
# 分类只用于**估值**（不参与规则判定），所以触发器/步骤名用「包含子串」匹配，宁宽勿漏。
_EARNED_W = (("WS_W_EARNED", 0.0),          # 每个已授予能力/标记的基础分
             ("WS_W_EARNED_ATK", 0.0),      # trigger 与攻击/战斗相关
             ("WS_W_EARNED_PHASE", 0.0),    # trigger 是阶段开始/高潮等「每回合会再来一次」
             ("WS_W_EARNED_POWER", 0.0),    # body 里能改力量/魂
             ("WS_W_EARNED_MOVE", 0.0),     # body 里能移动/站立/横置/换位
             ("WS_W_EARNED_MARK", 0.0))     # 纯标记类（不可侧击/不可反击/加 shot 伤害…）
_EARNED_TRIG_ATK = ("Attack", "Battle", "Frontal", "Reverse")
_EARNED_TRIG_PHASE = ("Start", "Phase", "Climax")
_EARNED_BODY_POWER = ("GainPower", "LosePower", "GainSoul", "LoseSoul")
_EARNED_BODY_MOVE = ("Move", "Stand", "Rest", "Swap", "Place")


def _earned_ops(steps, _d: int = 0) -> list:
    """递归收集步骤链里的 op 名（只用于分类；深度上限 6 防意外环）。"""
    out = []
    if _d > 6:
        return out
    for node in steps or []:
        if isinstance(node, (list, tuple)):
            out.extend(_earned_ops(node, _d + 1))
            continue
        op = getattr(node, "op", None)
        if op:
            out.append(str(op))
        out.extend(_earned_ops(getattr(node, "children", None) or [], _d + 1))
    return out


def earned_ability_breakdown(ci) -> dict:
    """一张卡上挂着的已授予能力按类别计数：{n, atk, phase, power, move, mark}。"""
    out = {"n": 0, "atk": 0, "phase": 0, "power": 0, "move": 0, "mark": 0}
    for e in getattr(ci, "extra_abilities", None) or []:
        out["n"] += 1
        op = str(getattr(e, "op", "") or "")
        if op in ("GainAbility", "EncoreAbility"):
            trig = " ".join(str(a) for a in (getattr(e, "args", None) or []))
            if any(k in trig for k in _EARNED_TRIG_ATK):
                out["atk"] += 1
            if any(k in trig for k in _EARNED_TRIG_PHASE):
                out["phase"] += 1
            body = " ".join(_earned_ops(getattr(e, "children", None) or []))
            if any(k in body for k in _EARNED_BODY_POWER):
                out["power"] += 1
            if any(k in body for k in _EARNED_BODY_MOVE):
                out["move"] += 1
        else:
            out["mark"] += 1
    return out


def _earned_holders(p) -> list:
    """可能挂着已授予能力的卡：场地 5 枠 + 等级区 + 回忆区（都在公开区域，不涉及隐藏信息）。"""
    out = []
    for ci in (getattr(p, "stage", None) or {}).values():
        if ci is not None:
            out.append(ci)
    out.extend(getattr(p, "level", None) or [])
    out.extend(getattr(p, "memory", None) or [])
    return out


def _earned_score(p, ew: dict) -> float:
    """一方所有「已授予能力」的加权总分（用于与我方求差）。"""
    tot = 0.0
    for ci in _earned_holders(p):
        b = earned_ability_breakdown(ci)
        if not b["n"]:
            continue
        tot += (b["n"] * ew["WS_W_EARNED"] + b["atk"] * ew["WS_W_EARNED_ATK"]
                + b["phase"] * ew["WS_W_EARNED_PHASE"] + b["power"] * ew["WS_W_EARNED_POWER"]
                + b["move"] * ew["WS_W_EARNED_MOVE"] + b["mark"] * ew["WS_W_EARNED_MARK"])
    return tot


def state_value(view, ai) -> float:
    """局面价值（越高越优），**量纲归一**到与 `_score_play` 同量级（±10）。

    为什么要归一：`decision.evaluate_game_state` 的各项权重差两个数量级
    （力量差 ×0.01、压缩率差 ×10），导致出个 1000 力角色就是 +10 分、
    力量完全主导，而模拟出的 ΔV 只能是 5 的倍数（实测：150 次模拟的 ΔV
    全部落在 ±5 的整数倍上），根本没区分度。
    参考尺度：每 1000 力量 ≈ 1 分、每张手牌 ≈ 2 分、每点费用 ≈ 1.5 分。
    权重可以用环境变量临时覆盖，便于扫参（不改代码即可做对照）：
      WS_W_POWER  力量差分母（默认 1000）
      WS_W_HAND   每张手牌（默认 2.0）
      WS_W_STOCK  每点费用（默认 1.5）
      WS_W_LIFE   等级 3 时每张时计（默认 3.0）
      WS_W_COMP   压缩率差倍数（默认 4.0，基率 0.16）
      WS_W_LETHAL 击杀概率权重（默认 8.0；等级 3 时按 攻击次数×取消率 算胜势）
      WS_W_ATK    攻击次数预算权重（默认 1.0）
      WS_W_OTHREAT 对手手牌威胁权重（默认 0.8）
    """
    # 权重来源优先级：AI 实例上的 `sim_weights` 字典 > 环境变量 > 默认值。
    # 为什么需要实例级：配对检验的 A/B 两侧在**同一个进程**里，
    # 环境变量对两者一样，无法做对照（早先因此得出一组无效实验）。
    W = getattr(ai, "sim_weights", None) or {}

    def _w(name: str, dflt: float) -> float:
        try:
            if name in W:
                return float(W[name])
        except Exception:
            pass
        try:
            s = os.environ.get(name)
            return float(s) if s else dflt
        except Exception:
            return dflt

    # 学到版（`+learned`）：默认**完全替代**人工权重；`+learnedblend` 则各占一半
    # （人工版里有学到版没有的东西，见函数末尾的说明）。
    _lv = None
    if getattr(ai, "use_learned_value", False):
        _lv = learned_state_value(view, ai)
        if _lv is not None and not getattr(ai, "learned_value_blend", False):
            return _lv
    v = 0.0
    # 1. 力量差
    try:
        v += (view.total_power(True) - view.total_power(False)) / _w("WS_W_POWER", 1000.0)
    except Exception:
        pass
    # 1b. **逐列对位**：总力量差看不出「3 列赢 2 列」和「1 列碾压、2 列惨败」的
    #     区别 —— 而后者意味着下回合有 2 个对位会被白打。用「可胜列数差」，与手工
    #     侧 `_beat_value` 是同一套知识。
    try:
        _lanes = 0
        for _p in (0, 1, 2):
            _m = view.stage_at(_p, True)
            _o = view.facing(_p)
            if _m is None and _o is None:
                continue
            if _o is None:
                _lanes += 1                 # 对面空列 → 可直接攻击
            elif _m is None:
                _lanes -= 1
            elif view.power_of(_m) > view.power_of(_o):
                _lanes += 1
            elif view.power_of(_m) < view.power_of(_o):
                _lanes -= 1
        v += _lanes * _w("WS_W_LANE", 1.2)
    except Exception:
        pass
    # 1c. **牌库续航**：把对手牌库打穿要洗牌罚血（3 级且时钟 ≥5 时直接败北）。
    #     文档 `evaluate_state` 的第 7 项，此前完全缺失 —— 磨牌/推牌决策看不见它。
    try:
        v += (view.my_deck_count - view.opp_deck_count) * _w("WS_W_DECK", 0.25)
    except Exception:
        pass
    # 2. 手牌差
    v += (view.my_hand_count - view.opp_hand_count) * _w("WS_W_HAND", 2.0)
    # 3. 费用差
    v += (view.my_stock_count - view.opp_stock_count) * _w("WS_W_STOCK", 1.5)
    # 4. 血线 + **伤害价值**
    #    3 级以下伤害只值 0.5 分，而打输一次要扣 1~1.5 分（力量差 ÷1000），
    #    于是模拟在低等级阶段系统性判定「攻击不划算」。伤害是这游戏唯一的胜利
    #    条件，3 级以下也要给足权重；3 级时用 `damage_weight()`（随对手血线递进
    #    到 3.0）。
    life = _w("WS_W_LIFE", 3.0)
    v -= view.my_clock_count * (life if view.my_level >= 3 else 0.5)
    if view.opp_level >= 3:
        v += view.opp_clock_count * life
    else:
        try:
            v += view.opp_clock_count * view.damage_weight() * _w("WS_W_DMG", 1.0)
        except Exception:
            v += view.opp_clock_count * _w("WS_W_DMG", 1.5)
    # 5. 压缩率：相对变化（基线 0.16）
    try:
        d = view.compression(True) - view.compression(False)
        v += (d / 0.16) * _w("WS_W_COMP", 4.0)
    except Exception:
        pass
    # 6. 击杀概率（等级 3 时，出牌真正改变的是「我能攻击的次数」）
    #    早先这里是「lv3 且时计 ≥5 → ±6 分」的静态阈值：那只是**局面危险度**，
    #    与出什么牌无关，差分恒为 0，于是在真实决策点上是死特征（实测非零率 0%）。
    #    正确做法是把「攻击次数 × 每次击点 × 对手取消率」换算成**击杀概率**：
    #      需要的未取消伤害 = 7 − 对手时计（时计满 7 即升级到 lv4 = 败北）
    #      对手的取消率      = 对手牌库高潮密度 compression(False)
    #    这样出一张前排角色 → 可攻击次数 +1 → 击杀概率上升，特征才有差分。
    #    对称地，我方 lv3 时按对手前排站立数算「我被击杀的概率」并扣分。
    lw = _w("WS_W_LETHAL", 8.0)
    try:
        if view.opp_level >= 3:
            # 效果伤害（Burn）与攻击 soul 是两个独立通道，先扣效果伤害，
            # 剩下的才需要靠攻击打满——漏掉它就是低估斩杀概率。
            need = 7 - view.opp_clock_count - _effect_damage(view, True)
            # 攻击方式**枚举取最优**：不预设「打不过就侧击」，而是让 _best_kill_prob
            # 在所有合法攻击方式里挑斩杀率最高的那个组合。
            _prof = _opp_counter_profile(view)
            # 注意：`_opp_counter_profile` 的 `soul_minus` / `backup_power` **已经**在
            # `_attack_plan_options` 里按攻击方式精细计入（正面才扣 soul、助太刀只影响「能否打赢」）——
            # 这里**不能**再对 `need` 加码，否则换到有减 soul 反击的卡组会**双重扣减**。
            opts = _attack_plan_options(view, True)
            shot_p = 0.0 if PUBLIC_INFO_ONLY else _trigger_density(view, True).get("shot", 0.0)
            oc = public_opp_compression(view) if PUBLIC_INFO_ONLY else view.compression(False)
            v += _best_kill_prob(need, opts, oc, shot_p,
                                 view.count_of("deck", False),
                                 _refresh_compression(view, True, oc),
                                 view.count_of("waiting_room", False),
                                 _prof.get("shuffle", 0) > 0,
                                 _prof.get("rest", 0),
                                 # 思出型反击只剩「我方正面打输」才触发（角色被倒置 →
                                 # 送进回忆区 → 依赖场上角色的效果落空），所以只对
                                 # frontal_lose 选项扣一次出手。
                                 # 思出型的惩罚已由 dep_loss（依赖效果失效的可付费
                                 # 伤害）精确计入，这里不再额外扣出手次数：打输的角色
                                 # 本来就已经完成攻击，离场不会让它少出手。
                                 0) * lw
        if view.my_level >= 3:
            need = 7 - view.my_clock_count - _effect_damage(view, False)
            opts = _attack_plan_options(view, False)
            shot_p = 0.0 if PUBLIC_INFO_ONLY else _trigger_density(view, False).get("shot", 0.0)
            oc = view.compression(True)
            v -= _best_kill_prob(need, opts, oc, shot_p,
                                 view.count_of("deck", True),
                                 _refresh_compression(view, False, oc),
                                 view.count_of("waiting_room", True)) * lw
    except Exception:
        pass
    # 7. 攻击次数预算：**前排角色数**，不区分站立。
    #    横置是攻击的必要条件、下回合就站起来，用「站立数」会让 state_value
    #    在攻击后的局面上系统性扣分（实测 +simatk 因此少打 1 次攻击、胜率被手工
    #    路径打到 83.3%）。这一项衡量的是「前场厚度」，不是「本回合还剩几次」。
    try:
        v += len(view.my_front) * _w("WS_W_ATK", 1.0)
    except Exception:
        pass
        pass
    # 8. 对手手牌威胁：手牌多 = 反击资源足（不完全信息的代理）
    v -= max(0, view.opp_hand_count - 4) * _w("WS_W_OTHREAT", 0.8)
    # 9. 已授予能力（**投资型操作**）：上面所有维度都看不见 `extra_abilities`，于是
    #    「授予未来能力」这类选项的 ΔV 恒为 0（`+optev` 实测 39/394 张 MCQ 卡属此类）。
    #    权重默认全 0：关闭时不进入这段（短路），既有行为逐位不变。
    try:
        _ew = dict((k, _w(k, 0.0)) for k, _d in _EARNED_W)
        if any(_ew.values()):
            v += _earned_score(view._me, _ew) - _earned_score(view._me.opponent, _ew)
    except Exception:
        pass
    # 混合模式：学到版擅长「整体胜势」，人工版里有它学不到的东西 ——
    # `_kill_prob` 的精确斩杀概率 DP、攻击次数预算、四类反击读牌。
    # 完全替代（replace）会把这些丢掉（实测 +sim+learned 50.0%，比人工版
    # 的 +sim 52.5% 还低）；`+learnedblend` 让两者各占一半。
    if _lv is not None:
        # 学到的价值在混合里占多少：**可标定**（默认 0.5 = 历史行为，逐位不变）。
        # 为什么不是「替代 vs 各半」二选一：手工版里有学到版没有的精算
        #（`_kill_prob` 的斩杀概率 DP、攻击次数预算、反击读牌）⇒ learned 该做的是
        # 「在精算基础上加多少修正」，这个比例本身就是该被数据定出来的数值。
        _bw = float(getattr(ai, "learned_blend_w", 0.5) or 0.0)
        if _bw < 0.0:
            _bw = 0.0
        elif _bw > 1.0:
            _bw = 1.0
        return (1.0 - _bw) * v + _bw * _lv
    return v


def _kill_prob(need, souls, cancel_p, shot_p: float = 0.0,
               deck_left: int = 0, reset_c=None, reset_deck: int = 40,
               no_refresh_penalty: bool = False) -> float:
    """need 点伤害在「souls 给出的这几次攻击」下被打满的概率。

    **伤害结算的真实规则（这里曾经写错）**：一次攻击的伤害是**整次结算**的——
    按 soul 的数值从牌库顶翻同样张数的牌，只要其中**任何一张是 climax**，本次攻击的
    伤害就**全部取消（0 点）**；只有翻出的 s 张**全部不是 climax** 才造成 s 点伤害。
    所以单次攻击的伤害分布是两点分布（伯努利），不是逐点截断的几何分布：
        P(造成 s 点) = (1-c)^s ；P(造成 0 点) = 1 - (1-c)^s
    这个区别直接决定战术：**soul 越小越容易命中**。「打出合适的伤害」是真实收益——
    need=2 时 2 点攻击的命中率 (1-c)^2 高于 3 点攻击的 (1-c)^3。

    早先实现按「逐点截断」写（翻到高潮只作废该点之后的点数），并且验证用的蒙特卡洛
    也用了同一套错规则，两边互相印证得出「偏差 0.0017」的假结论。

    `cancel_p` 用对手的 `view.compression()`：它算的是**牌库中高潮卡密度**
    （初始 8/50 = 0.16），正是每张判定牌翻到高潮的概率。

    另外两个修正项（都会抬高斩杀线，不能漏）：
      * `souls` 允许小数：小数部分是「触发检查翻到 soul 图标」的期望加成，
        按「以该概率整体 +1 点」折算成两个 soul 档位，而不是四舍五入丢掉。
      * `shot_p`：带 shot 触发的攻击在**伤害被取消时**仍造成 1 点
        （ws/battle.py 的 `_resolve_shot`，若另有 IncShotDamage 则 1+N），
        所以取消不是 0 收益，而是 1 点下限。

    refresh（翻穿洗牌）：每次攻击翻 `s 张（伤害判定）+ 1 张（触发检查）`，这些牌离开
    牌库（进库存区）→ 压缩率随攻击上升（高潮数不变、分母变小）；一旦某次把牌库翻穿
    就触发洗牌，压缩率重置为 `reset_c`（= 洗牌方休息室的高潮密度）。
    需要传 `deck_left`（对手牌库张数）才启用这层；不传（0）则退化为固定压缩率。
    """
    if need <= 0:
        return 1.0
    if not souls:
        return 0.0
    try:
        c0 = min(max(float(cancel_p), 0.0), 1.0)
    except Exception:
        c0 = 0.0
    try:
        sp = min(max(float(shot_p), 0.0), 1.0)
    except Exception:
        sp = 0.0
    try:
        dl = max(0, int(deck_left))
    except Exception:
        dl = 0
    try:
        rd = max(1.0, float(reset_deck))
    except Exception:
        rd = 40.0
    n_climax = int(round(c0 * dl)) if dl > 0 else 0
    try:
        rc = c0 if reset_c is None else min(max(float(reset_c), 0.0), 1.0)
    except Exception:
        rc = c0
    # 洗牌罚血：`game.do_refresh` 会把休息室洗回牌库，再把牌库顶 1 张放进时计区
    # （`player.clock.append(top)`，随后 `_maybe_level_up_after_refresh` 可能直接判负）。
    # 对手时计 +1 等价于我方多造成 1 点伤害，所以它也是斩杀资源——
    # 把对手牌库打穿本身就是一种斩杀手段。
    # 但若对手有「洗牌型反击事件」，它能在被攻击时自己洗牌而不吃罚血，
    # 此时不能再把罚血算进斩杀线（由 `_opp_counter_profile` 判断）。
    penalty = 0.0 if no_refresh_penalty else 1.0

    # 状态: (累计伤害, 牌库剩余, 牌库高潮数, 是否已洗过牌) -> 概率
    # 累计伤害里**已经包含洗牌罚血**；带「高潮数」是因为未命中时那张高潮会离开牌库。
    states = {(0, float(dl), float(n_climax), False): 1.0}
    for s in souls:
        try:
            sf = float(s)
        except Exception:
            sf = 1.0
        si = max(0, int(sf))
        frac = max(0.0, sf - si)
        tiers = [(si, 1.0 - frac)]
        if frac > 1e-9:
            tiers.append((si + 1, frac))     # 触发检查到 soul 图标的那个档位
        new = {}
        for (dmg, left, ncx, refr), pr in states.items():
            if dl > 0 and not refr and left > 0:
                c_eff = min(max(ncx / float(left), 0.0), 1.0)
            elif refr:
                c_eff = rc
            else:
                c_eff = c0
            # (a) 触发检查：翻 1 张（若是高潮则高潮数 -1）
            l1 = left - 1.0
            x1 = ncx - c_eff
            r1 = refr
            d1 = 0.0
            if dl > 0 and left > 0 and l1 <= 0:
                r1 = True
                l1 = rd
                x1 = rc * rd
                d1 = penalty
            for si_t, p_t in tiers:
                if p_t <= 0.0:
                    continue
                base = pr * p_t
                p_hit = (1.0 - c_eff) ** si_t
                # (b-1) 命中：翻满 si_t 张且全无高潮 → 高潮数不变
                if p_hit > 0.0:
                    l2 = l1 - si_t
                    x2 = x1
                    r2 = r1
                    d2 = d1
                    if dl > 0 and l2 <= 0:
                        r2 = True
                        l2 = rd
                        x2 = rc * rd
                        d2 = d1 + penalty
                    k = (dmg + si_t + d2, l2, x2, r2)
                    new[k] = new.get(k, 0.0) + base * p_hit
                # (b-2) 未命中：**翻到第一张高潮就停止**，所以只翻了 k 张（k = 那张高潮的
                #       位置，1 <= k <= si_t），而不是翻满 si_t 张；那张高潮也离开牌库。
                #       条件期望 E[k] = Σ k·(1-c)^(k-1)·c / (1-(1-c)^si_t)
                miss = 1.0 - p_hit
                if miss > 1e-12:
                    exp_k = 0.0
                    for kk in range(1, si_t + 1):
                        exp_k += kk * ((1.0 - c_eff) ** (kk - 1)) * c_eff
                    l2 = l1 - exp_k / miss
                    x2 = x1 - 1.0
                    r2 = r1
                    d2 = d1
                    if dl > 0 and l2 <= 0:
                        r2 = True
                        l2 = rd
                        x2 = rc * rd
                        d2 = d1 + penalty
                    rest = base * miss
                    if sp > 0.0:
                        k1 = (dmg + 1 + d2, l2, x2, r2)
                        new[k1] = new.get(k1, 0.0) + rest * sp
                        k0 = (dmg + d2, l2, x2, r2)
                        new[k0] = new.get(k0, 0.0) + rest * (1.0 - sp)
                    else:
                        k0 = (dmg + d2, l2, x2, r2)
                        new[k0] = new.get(k0, 0.0) + rest
        states = new
    return sum(p for (d, _l, _x, _r), p in states.items() if d >= need)


def _attack_options(view, mine: bool):
    """每个前排站立角色的候选伤害（数值，展示 / 兼容用）。

    决策必须走 `_attack_plan_options`：它带上「正面 / 侧面 / 直接」标记，因为对手的
    反击只对某些方式生效（减 soul、横置都是「バトル中」条件），而助太刀会让正面攻击
    直接打不赢。只取数值会把这些区分全丢掉，所以这里只是它的一个视图。
    """
    return [[v for v, _k in o] for o in _attack_plan_options(view, mine)]


def _attacker_souls(view, mine: bool):
    """每个前排站立角色的**最大**可能伤害（展示 / 兼容用）。

    决策不能只看最大值：要按击杀率在候选之间取舍，用 `_attack_options`
    + `_best_kill_prob`。
    """
    return [max(o) for o in _attack_options(view, mine) if o]


def _attack_plan_options(view, mine: bool):
    """每个前排站立角色的候选攻击方式：[[(伤害, 方式), …], …]。

    与 `_attack_options` 的唯一区别是带上「方式」标记，因为对手的反击**只对某些方式生效**：
      * 减 soul、横置攻击者都是「バトル中」条件 → 只影响正面攻击
      * 洗牌型反击也只关心「有没有发生战斗」，同样只在正面攻击时才会被用出来
    所以这些修正绝不能无差别地扣在侧击上——那正是「侧击可规避反击」这条战术的根据；
    但侧击要付「扣对位角色等级」的代价，所以到底哪边划算必须逐个数击杀率
    （实测：对位 lv1 时侧击更优，对位 lv3 且反击只减 2 soul 时正面更优）。
    """
    ctr_soul = 0
    ctr_backup = 0
    if mine:
        _cp = _opp_counter_profile(view)
        ctr_soul = _cp.get("soul_minus", 0)
        # 付得起的助太刀会把对位角色的力量抬到我方之上 → 正面攻击直接变成 0 伤害
        ctr_backup = _cp.get("backup_power", 0)
    my_stage = view.my_stage if mine else view.opp_stage
    op_stage = view.opp_stage if mine else view.my_stage
    _td = _trigger_density(view, mine)
    exp_trig = _td.get("soul", 0.0) + 2.0 * _td.get("doublesoul", 0.0)
    # 思出型反击的定价：选「正面打输」→ 我方角色被送进回忆区 → 依赖场上角色的
    # 效果落空 → 损失它本来能造成的（可付费）伤害。未读到思出型反击、或我方
    # 没有这类依赖时 loss=0，即不需要为它改变打法。
    dep_loss = 0.0
    if mine and _opp_counter_profile(view).get("memory", 0) > 0:
        dep_loss = _dependent_effect_power(view)
    out = []
    for pos in (0, 1, 2):                       # CENTER_STAGE，只有中间位能攻击
        c = my_stage[pos] if pos < len(my_stage) else None
        if c is None or getattr(c, "state", "") != "stand":
            continue
        s = 0
        try:
            s = int(view.soul_of(c) or 0)
        except Exception:
            s = 0
        if s <= 0:
            s = int(getattr(getattr(c, "card", None), "soul", 0) or 0)
        if s <= 0:
            s = 1
        facing = op_stage[pos] if pos < len(op_stage) else None
        cand = []
        if facing is None:
            cand.append((s + 1, "direct"))       # 直接攻击：对位列空
        else:
            try:
                win = view.power_of(c) >= (view.power_of(facing) + ctr_backup)
            except Exception:
                win = True
            # 正面攻击的伤害**与战斗胜负无关**：赢了我方倒置对方，输了则我方被倒置，
            # 但伤害照常结算（ws/battle.py 的 damage step 只取 `attacker.soul`，
            # 不检查胜负；`_battle_step` 只决定谁被倒置）。
            # 所以「打不过」根本不是选侧击的理由——打输的代价不在伤害上，而在
            # 「我方角色被倒置」，那会触发对手的思出型反击
            # （GainAbility OnReverseOpponent + MoveCard Memory）让我方角色离场。
            cand.append((max(0, s - ctr_soul - (dep_loss if not win else 0.0)),
                         "frontal_lose" if not win else "frontal"))
            cand.append((max(0, s - int(getattr(facing, "level", 0) or 0)), "side"))
        uniq = []
        for v, kind in cand:
            vv = max(0, v) + exp_trig
            if all(abs(vv - x) > 1e-9 for x, _k in uniq):
                uniq.append((vv, kind))
        out.append(uniq)
    return out

def _best_kill_prob(need, options, cancel_p, shot_p: float = 0.0,
                    deck_left: int = 0, reset_c=None, reset_deck: int = 40,
                    no_refresh_penalty: bool = False, frontal_rest: int = 0,
                    frontal_lose_rest: int = 0) -> float:
    """枚举**攻击顺序 × 攻击方式**，返回最大击杀概率。

    为什么要枚举顺序（不只要方式）：顺序改变牌库被消耗的时序，从而改变
      * 洗牌罚血发生在第几次攻击之后（罚血直接把「还需要多少点」减 1）
      * 后续攻击面对的压缩率（牌库越薄、取消率越高）
    顺序还决定「打到哪儿就够了」——已经打满时，排在后面的攻击根本不必打出，
    这正是《基础策略》里「按对方血线安排前排攻击顺序」那件事。

    不预设任何规则（「打不过就侧击」「先打小的」之类），而是把
    顺序 × 方式的全部组合都数一遍取最优。组合数 = n! × ∏候选数（n<=3 时 <= 48）。
    """
    if need <= 0:
        return 1.0
    opts = [o for o in options if o]
    if not opts:
        return 0.0
    best = [0.0]

    def _rec(remaining, acc, max_atk):
        if not remaining or len(acc) >= max_atk:
            p = _kill_prob(need, acc, cancel_p, shot_p, deck_left, reset_c,
                           reset_deck, no_refresh_penalty)
            if p > best[0]:
                best[0] = p
            return
        for i in remaining:
            for item in opts[i]:
                if isinstance(item, (tuple, list)):
                    v, kind = item[0], item[1]
                else:
                    v, kind = item, ""
                nm = max_atk
                # 横置型反击：正面攻击（**不论胜负**）都会进入「バトル中」→ 我方少一次出手
                if kind in ("frontal", "frontal_lose") and frontal_rest > 0:
                    nm = max_atk - frontal_rest
                # 思出型反击：只有**正面打输**（我方角色被倒置）才触发 →
                # 角色被送进回忆区离场，依赖场上角色的效果随之落空。
                if kind == "frontal_lose" and frontal_lose_rest > 0:
                    nm = nm - frontal_lose_rest
                # 这一击会不会超出手数上限？必须在**加入之前**判，否则第 N 击
                # 已经进了序列才检查，惩罚就来不及生效（实测就是死在这里）。
                if len(acc) + 1 > nm:
                    continue
                acc.append(v)
                _rec([j for j in remaining if j != i], acc, nm)
                acc.pop()

    _rec(list(range(len(opts))), [], len(opts))
    return best[0]


_COUNTER_SHUFFLE_OPS = ("Refresh", "Shuffle", "ShuffleDeck", "ShuffleLocation",
                        "ShuffleFromWaitingRoom", "ShuffleStock", "ShuffleStockSelf")


def _stock_cost_of(steps) -> int:
    """累加费用点数（stock）。

    `card.backup` 的第三项在不同解析路径下有两种形态：card.py 的注释写的是
    cost_steps（Step 列表），但卡池实测里直接是数字——所以两种都要接，
    否则读牌时会抛 TypeError（这个 bug 就是跑场景台时当场发现的）。
    """
    if isinstance(steps, (int, float)):
        return int(steps)
    total = 0
    for st in steps or []:
        if isinstance(st, (int, float)):
            total += int(st)
            continue
        op = getattr(st, "op", None)
        if op == "PayStock":
            args = list(getattr(st, "args", None) or [])
            total += _as_int(args[0]) if args else 0
        kids = getattr(st, "children", None)
        if kids:
            total += _stock_cost_of(kids)
    return total


def _counter_cost(card) -> int:
    """用这张卡做一次反击要花多少库存（stock）。

    * **反击事件**：直接看卡的费用 `card.cost`。
    * **助太刀**：`card.backup = (力量加成, 最低等级, 使用费用步骤)`，
      费用 = 使用费用步骤里的 PayStock ＋ 助太刀能力本体里的额外费用
      （效果里再要求支付的部分也要算进去，否则会高估对手的反击能力）。
    """
    bk = getattr(card, "backup", None)
    if bk:
        try:
            steps = bk[2] if len(bk) > 2 else []
        except Exception:
            steps = []
        total = _stock_cost_of(steps)
        for ab in (getattr(card, "abilities", None) or []):
            if getattr(ab, "kind", None) == "counter":
                total += _stock_cost_of(getattr(ab, "body", None))
        return total
    try:
        return max(0, int(getattr(card, "cost", 0) or 0))
    except Exception:
        return 0


# 思出型反击：把角色送进回忆区（离开场上）。卡池里相关的 op 名（ws/effects.py）：
#   SendStageStandingNamedToMemory（把场上站立角色送入回忆）
#   SendToMemoryFaceDown / HandNamedToMemory / MarkersToMemory / OpponentStockBottomToMemory
_COUNTER_MEMORY_OPS = ("SendStageStandingNamedToMemory", "SendToMemoryFaceDown",
                       "HandNamedToMemory", "MarkersToMemory",
                       "OpponentStockBottomToMemory")


def _has_op_in(steps, want) -> bool:
    """递归判断步骤树里是否出现指定 op。"""
    for st in steps or []:
        if getattr(st, "op", None) in want:
            return True
        kids = getattr(st, "children", None)
        if kids and _has_op_in(kids, want):
            return True
    return False


# 「依赖场上角色」的触发名单（思出型反击让我方角色离场 → 这些都会落空）
_BOARD_DEP_TRIGGERS = ("OnAttackEnd", "OnEndOfAttack", "OnReverseOpponent",
                       "OnReversed", "OnReversedInBattle",
                       "StartMyEncorePhase", "StartOpponentEncorePhase")
# 满场时「其他角色」的数量：3 个中间位 + 2 个后援位 = 5 个角色，
# 除去自己还有 4 个 —— 依赖场上角色数的效果就按这个 X 估。
_FULL_BOARD_OTHERS = 4.0


def _body_damage(steps, x_val: float = 0.0) -> float:
    """从步骤树里累计「能造成的伤害点数」。

    `Burn` 是对对手的直接伤害；`GainSoul` 是加魂——加魂让这次攻击的 soul 变大，
    在斩杀语境下与伤害等价，所以也按点数计入。
    `x_val`：参数写成 "X" 时用它代入（依赖场上角色数的效果按满场估）。
    """
    total = 0.0
    for st in steps or []:
        op = getattr(st, "op", None)
        args = list(getattr(st, "args", None) or [])
        if op == "Burn":
            total += _arg_or_x(args[0] if args else 1, x_val)
        elif op == "GainSoul":
            n = _arg_or_x(args[0] if args else 0, x_val)
            if n > 0:
                total += n
        kids = getattr(st, "children", None)
        if kids:
            total += _body_damage(kids, x_val)
    return total


def _arg_or_x(v, x_val: float) -> float:
    """数值参数：能转成数字就用它；是 "X" 就用估出来的 x_val；否则 0。"""
    n = _as_int(v)
    if n:
        return n
    try:
        if str(v).strip().upper() == "X":
            return float(x_val)
    except Exception:
        pass
    return 0.0


def _card_dependent_damage(card) -> float:
    """这张卡里「依赖场上角色」的能力能造成多少伤害（按卡面缓存）。

    两条准入：
      * 触发本身就是「依赖场上角色」类的（`_BOARD_DEP_TRIGGERS`）；
      * 或者用了 `SetXToNumberOfCharacters` **并且确实拿它造成伤害**（`Burn`）。
        后者单列是因为这个 op 更常见的是拿来加力量／翻牌数（卡池实测 910 次），
        而那些落空与斩杀无关——力量胜负不影响伤害。
    X 一律按 `_FULL_BOARD_OTHERS`（满场其他角色数 4）代入。
    """
    cache = _card_dependent_damage.__dict__.setdefault("_cache", {})
    hit = cache.get(id(card))
    if hit is not None:
        return hit
    total = 0.0
    for ab in (getattr(card, "abilities", None) or []):
        ev = str(getattr(ab, "trigger", "") or "")
        body = getattr(ab, "body", None)
        if ev in _BOARD_DEP_TRIGGERS:
            total += _body_damage(body, _FULL_BOARD_OTHERS)
        elif _has_op_in(body, ("SetXToNumberOfCharacters",)) and \
                _has_op_in(body, ("Burn",)):
            total += _body_damage(body, _FULL_BOARD_OTHERS)
    cache[id(card)] = total
    return total


def _dependent_effect_power(view) -> float:
    """我方依赖效果能造成的**可付费伤害**——思出型反击的定价。

    口径与 `_effect_damage` 一致：场上角色的能力已付过费直接计入；手牌按
    「伤害/费用」效率从高到低贪心分配；动态 X 与「场上有 N 个角色」算出来的值
    静态定不了的不数；依赖场上角色数的效果，X 按**满场其他角色数 4** 估
    （`_FULL_BOARD_OTHERS`）——思出刀只让 1 个角色离场，满场时 X 就是 4。
    这些效果一旦因为我方角色被送进回忆区而落空，损失的伤害就是这个数。
    """
    try:
        hand = list(view.my_hand)
        chars = list(view.my_chars)
        stock = int(view.my_stock_count)
    except Exception:
        return 0.0
    tot = 0.0
    for c in chars:
        if c is not None:
            tot += _card_dependent_damage(getattr(c, "card", None))
    cand = []
    for c in hand:
        if c is None:
            continue
        d = _card_dependent_damage(getattr(c, "card", None))
        if d <= 0:
            continue
        try:
            cost = max(0, int(getattr(getattr(c, "card", None), "cost", 0) or 0))
        except Exception:
            cost = 0
        cand.append((d, cost))
    cand.sort(key=lambda x: (-(x[0] / max(1, x[1])), x[1]))
    for d, cost in cand:
        if cost <= stock:
            tot += d
            stock -= cost
    return tot


def _my_board_dependent(view) -> bool:
    """我方是否有「会因为角色离场而**损失伤害**」的效果——决定要不要防思出型反击。

    思出型反击把我方角色送进回忆区（离场），可能落空的是：
      * 「攻击结束时触发」的效果（OnAttackEnd / OnEndOfAttack）
      * 「再演阶段开始时触发」的效果（StartMyEncorePhase / StartOpponentEncorePhase）
      * 「需要对方被倒置」的触发（OnReverseOpponent / OnReversed）
      * 依赖场上角色数的效果（SetXToNumberOfCharacters）
    **但只有这些效果真能造成伤害时才算威胁**：加力量、翻牌数之类的效果落空
    不影响斩杀（力量胜负只决定谁被倒置，不决定伤害）。
    我方没有这类效果时，对方用不用思出型反击对我的斩杀没有影响 → 不需要防
    （《基础策略》：未识别到就不用防）。
    """
    for ci in list(view.my_chars) + list(view.my_hand):
        if _card_dependent_damage(getattr(ci, "card", None)) > 0:
            return True
    return False


def _counter_kind(card) -> dict:
    """一张卡参与反击读牌时，它属于哪一类、要花多少费用。

    * **反击事件**：引擎用 `ab.kind == "counter"` 标记（见 ws/abilities.py 的
      `counter_events_in_hand`）。
    * **助太刀**：走 `card.backup`（力量加成, 最低等级, 使用费用）。

    注意扫描范围：反击事件的效果写在 `kind == "counter"` 的能力里，但**助太刀的效果
    可能写在别的 kind 上**（实测：思出型助太刀的「把角色送进回忆区」就不在 counter 里），
    所以只要这张卡是反击事件或助太刀，就整张卡一起扫。
    """
    # 结果只依赖卡面（静态），而 state_value 每次都走一遍读牌——不缓存的话
    # 每张卡的能力树都要重扫，模拟会被拖垮。用函数属性做缓存，不引入全局名。
    _cache = _counter_kind.__dict__.setdefault("_cache", {})
    _hit = _cache.get(id(card))
    if _hit is not None:
        return _hit
    out = {"is_counter": False, "shuffle": 0, "soul_minus": 0, "rest": 0,
           "cost": 0, "backup": 0, "memory": 0}
    abs_ = getattr(card, "abilities", None) or []
    is_counter_event = any(getattr(ab, "kind", None) == "counter" for ab in abs_)
    has_backup = bool(getattr(card, "backup", None))
    if not (is_counter_event or has_backup):
        return out                      # 既不是反击事件也不是助太刀 → 不参与读牌
    if is_counter_event:
        out["is_counter"] = True
    ops = set()
    for ab in abs_:
        stack = [getattr(ab, "body", None)]
        while stack:
            for st in (stack.pop() or []):
                op = getattr(st, "op", None)
                if op:
                    ops.add(op)
                args = list(getattr(st, "args", None) or [])
                if op == "LoseSoul":
                    out["soul_minus"] = max(out["soul_minus"],
                                            max(1, _as_int(args[0]) if args else 1))
                elif op == "GainSoul":
                    n = _as_int(args[0]) if args else 0
                    if n < 0:
                        out["soul_minus"] = max(out["soul_minus"], -n)
                # 「送入回忆区」用的不是专属 op，而是带 memory 参数的通用搬运
                # （MoveCard / SendFromLocationToLocation）——按参数判断，不猜 op 名。
                if op in ("MoveCard", "SendFromLocationToLocation"):
                    if any("memory" in str(a).lower() for a in args):
                        out["memory"] += 1          # 宽口径：有「送进回忆区」的搬运
                # 精确口径：`GainAbility OnReverseOpponent` —— 这张卡在
                # **被倒置时**授予能力，也就是「我方（攻击方）角色被倒置」的那一刻。
                # 换句话说：**只有我方正面攻击打输才会触发**——
                # 侧击不打战斗、正面打赢都不会。所以「防」的方式就是不选打输的正面攻击，
                # 而打输的正面攻击造成 0 伤害，本来就不会被斩杀枚举选中。
                if op == "GainAbility" and any("OnReverseOpponent" in str(a)
                                               for a in args):
                    out["memory_rev"] = out.get("memory_rev", 0) + 1
                kids = getattr(st, "children", None)
                if kids:
                    stack.append(kids)
    if ops & set(_COUNTER_SHUFFLE_OPS):
        # 洗牌：除了规避罚血，还会把压缩率重置为休息室的高潮密度
        # （`_kill_prob` 里 refresh 分支就是按这个算的）。
        out["shuffle"] += 1
    # 横置型：把**对手**（= 攻击方）前排的角色横置 → 我方少一次攻击。
    # 判定必须同时看到「选取对手角色」与「横置目标」两个 op。
    if "RestTarget" in ops and (ops & {"TargetOpponentCharacters",
                                       "ChooseCharacterFromTargets"}):
        out["rest"] += 1
    # 思出型：把我方（= 攻击方）的角色送进回忆区 → 角色离场，
    # 「攻击结束时触发」「再演阶段开始触发」的效果可能因此触发不了。
    if ops & set(_COUNTER_MEMORY_OPS):
        out["memory"] += 1
    out["cost"] = _counter_cost(card)
    try:
        _bk = getattr(card, "backup", None)
        if not _bk:
            out["backup"] = 0
        elif isinstance(_bk[0], int):
            out["backup"] = int(_bk[0])                     # 助太刀的力量加成
        else:
            # [P12] **变量力量**（助太刀Ｘ：`"X:CharsWithTrait*<N>:<T>"`，P8c 引入）：
            #   静态画像拿不到 game/player ⇒ 取**单位系数** N（= 1 张《T》角色时的加成）作为保守近似；
            #   实际加成由 `ws.abilities.backup_power(game, player, bk)` 在战斗时按场面求值。
            _s = str(_bk[0])
            _pre = "X:CharsWithTrait*"
            _num = _s[len(_pre):].partition(":")[0] if _s.startswith(_pre) else ""
            out["backup"] = int(_num) if _num.isdigit() else 0
    except Exception:
        out["backup"] = 0
    _counter_kind.__dict__.setdefault("_cache", {})[id(card)] = out
    return out


def _opp_counter_profile(view) -> dict:
    """从对手的**公开区域**推断他手里可能有什么反击（读牌）。

    手牌不可见，只能按「这套牌用过什么」来读：休息室里出现过【カウンター】事件卡，
    就认为牌库里还有同类卡；场上角色的 cont 能力可见，也一并扫。

    两层过滤，缺一不可：
      1. **类型**：减 soul / 横置 / 洗牌 / 思出型，影响各不相同。
      2. **用得起**：反击事件看 `card.cost`，助太刀看「使用费用＋效果费用」
         （`_counter_cost`）；费用区不够就不构成威胁。
    思出型还要看**我方是否有效果依赖场上角色**（`_my_board_dependent`）。

    返回各类型的强度；全 0 = 没读到（或都付不起），此时不做任何防守。
    """
    prof = {"counter": 0, "shuffle": 0, "soul_minus": 0, "rest": 0,
            "backup_power": 0, "memory": 0}
    try:
        stock = int(view.opp_stock_count)      # 对手的费用区（读牌要看它够不够）
    except Exception:
        stock = 0
    need_memory = _my_board_dependent(view)
    zones = []
    for zone in ("waiting_room", "climax_area", "level", "clock", "memory"):
        try:
            zones.extend(view.cards_of(zone, False))
        except Exception:
            pass
    try:
        zones.extend([c for c in view.opp_chars if c is not None])
    except Exception:
        pass
    for ci in zones:
        if ci is None:
            continue
        k = _counter_kind(getattr(ci, "card", None))
        # **付不起就用不出来**：费用区不够时这张卡不构成威胁，
        # 不该让我方为它改变打法。
        if k.get("cost", 0) > stock:
            continue
        if k["is_counter"]:
            prof["counter"] += 1
        prof["shuffle"] = max(prof["shuffle"], k["shuffle"])
        # 取最大而不是累加：一次战斗只能用一张反击，同一张卡内部的
        # If/Else 分支也是互斥的。
        prof["soul_minus"] = max(prof["soul_minus"], k["soul_minus"])
        prof["rest"] = max(prof["rest"], k.get("rest", 0))
        prof["backup_power"] = max(prof["backup_power"], k.get("backup", 0))
        if need_memory:
            prof["memory"] = max(prof["memory"], k.get("memory", 0))
    return prof
    return prof


def _refresh_compression(view, mine: bool, fallback: float) -> float:
    """洗牌（refresh）后的压缩率 = 洗牌方休息室的高潮卡密度。

    洗牌会把休息室整叠洗回牌库，所以此后的取消率由**休息室的构成**决定，而不是原来的
    牌库。休息室为空（没牌可洗）时维持原压缩率 `fallback`。
    注意 `mine` 的极性：压缩率参数始终是「对手牌库」视角的，所以问「对手洗牌后会怎样」
    要传 `mine=True`（此时取的是对手休息室）。
    """
    try:
        wr = view.cards_of("waiting_room", not mine)
    except Exception:
        return fallback
    n = len(wr)
    if n <= 0:
        return fallback
    k = 0
    for c in wr:
        if getattr(getattr(c, "card", None), "is_climax", False):
            k += 1
    return k / float(n)


def _trigger_density(view, mine: bool) -> dict:
    """牌库中各类触发图标的密度 = 触发检查翻到它的概率。

    只用三类：soul（本次攻击 +1）、doublesoul（+2）、shot（伤害被取消时补 1 点）。
    """
    out = {}
    try:
        deck = view.cards_of("deck", mine)
    except Exception:
        return out
    n = len(deck)
    if n <= 0:
        return out
    for ci in deck:
        for t in (getattr(getattr(ci, "card", None), "triggers", None) or []):
            k = str(t).lower()
            out[k] = out.get(k, 0.0) + 1.0 / n
    return out


def _as_int(v):
    try:
        return int(v)
    except Exception:
        return 0


_DMG_CACHE = {}


def _card_effect_damage(card) -> float:
    """一张卡的能力里能造成的**效果伤害**点数（上界）。

    为什么不能用现成的名字列表猜：卡池实测（tools/scan_damage_ops.py，49362 张）
      Burn 2752、DamageRepeat 32、DamageOpponent 15、DamageOpponentSame 8、DamageSelf 2
    真正的伤害 op 是 **Burn**；而 ws/ai.py 与 ws/archetype.py 里那个
    ("Burn", "SoulIncrease", "ExtraSoul", "AddSoul", "Damage") 元组中的
    SoulIncrease / ExtraSoul / AddSoul / Damage 在卡池里**一次都没出现**。

    口径：
      * 只数参数能解析成整数的（`Burn 2` → 2 点）；动态 "X" 不数（静态评估里定不了）。
      * `BurnSelf` / `DamageSelf` 不计（那是自己受伤）。
      * `GainSoul` 不在这里计：它写进 cont_soul / soul_bonus，已经体现在 `ci.soul` 里。
      * 不判断「能否实际使用」（费用/次数/条件）→ 这是**上界**：宁可高估斩杀线，
        也不要在斩杀窗口里错过致胜一击（《基础策略》里斩杀的优先级最高）。
      * 引擎里 `Burn N` 还会经 `_cx_combo_damage_boost` 放大（CX 联动加伤），
        这里只取 N，偏向低估。
    """
    key = id(card)
    cached = _DMG_CACHE.get(key)
    if cached is not None:
        return cached
    total = 0.0
    for ab in getattr(card, "abilities", None) or []:
        stack = [getattr(ab, "body", None)]
        while stack:
            for st in (stack.pop() or []):
                op = getattr(st, "op", None)
                args = list(getattr(st, "args", None) or [])
                if op in ("Burn", "DamageOpponent"):
                    total += _as_int(args[0]) if args else 1
                elif op == "BurnChoice":
                    # 选一伤害：effects.py 自己的口径是「AI/无 UI 取最大」
                    vals = [v for v in (_as_int(a) for a in args) if v]
                    if vals:
                        total += max(vals)
                elif op == "DamageRepeat":
                    # 「N 次 M 点」= N 个 M 点**独立实例**（AI_EVALUATION.md §12.6）：
                    # 一次实例里翻到潮只取消那一段，所以落地期望是 N·Σ_{i=1..M}(1−d)^i，
                    # 而不是 N·M。次数为变量（"X"，如「翻到的潮数」）时保守取 1——
                    # 这里拿不到外层翻牌数，宁可低估也不高估。
                    try:
                        _d = float(view.compression(not mine))
                    except Exception:
                        _d = 0.0
                    _per = _as_int(args[0]) if args else 1
                    _raw = str(args[1]) if len(args) > 1 else "1"
                    _cnt = int(_raw) if _raw.isdigit() else 1
                    if OLD_DMG:
                        total += _cnt * max(1, _per)          # 旧口径（对照用）
                    else:
                        try:
                            total += _cnt * sum((1.0 - _d) ** i
                                                for i in range(1, max(1, _per) + 1))
                        except Exception:
                            total += _cnt * max(1, _per)
                kids = getattr(st, "children", None)
                if kids:
                    stack.append(kids)
    _DMG_CACHE[key] = total
    return total

def _effect_damage(view, mine: bool) -> float:
    """**当前资源付得起**的效果伤害点数（对对手）。

    `Burn` 走的是 `g.deal_damage(对手, N, effect=True)`，**完全不经过攻击的 soul
    通道**，所以 `ci.soul` 里看不到它；漏掉它就会在斩杀窗口里低估胜势。

    为什么必须带资源约束：早先取的是「手牌 + 场上所有卡的效果伤害之和」——那是没有
    上限的上界，只要手上堆着几张 Burn 卡就把 need 扣到 0、击杀概率恒为 1，既失真
    又让特征失去区分度。现在：
      * 场上角色的能力已经付过费，直接计入；
      * 手牌的卡只有费用 <= 剩余费用时才计入，并按「伤害 / 费用」效率从高到低分配
        —— 费用有限时这就是「资源充分利用」的贪心最优；
      * 动态参数 "X" 依旧不数（静态局面评估里定不了）。
    """
    try:
        hand = list(view.my_hand if mine else ([] if PUBLIC_INFO_ONLY else view.opp_hand))
        chars = list(view.my_chars if mine else view.opp_chars)
        stock = int(view.my_stock_count if mine else view.opp_stock_count)
    except Exception:
        return 0.0
    tot = 0.0
    for c in chars:
        if c is not None:
            tot += _card_effect_damage(getattr(c, "card", None))
    cand = []
    for c in hand:
        if c is None:
            continue
        d = _card_effect_damage(getattr(c, "card", None))
        if d <= 0:
            continue
        try:
            cost = max(0, int(getattr(getattr(c, "card", None), "cost", 0) or 0))
        except Exception:
            cost = 0
        cand.append((d, cost))
    cand.sort(key=lambda x: (-(x[0] / max(1, x[1])), x[1]))
    for d, cost in cand:
        if cost <= stock:
            tot += d
            stock -= cost
    return tot


def simulate_play(ai, hand_idx: int, pos: int) -> Optional[float]:
    """反事实价值：把「第 hand_idx 张手牌出到 pos」执行一遍，返回价值增量。

    返回 None 表示模拟失败（不该执行 / 引擎报错）。
    """
    from .game_view import GameView
    try:
        g = clone_game(ai.game)
        p = g.players[0] if g.players[0].name == ai.player.name else g.players[1]
        if not (0 <= hand_idx < len(p.hand)):
            return None
        before = state_value(GameView(g, p), ai)
        ok = g.play_character(p, p.hand[hand_idx], pos)
        if not ok:
            return None
        after = state_value(GameView(g, p), ai)
        return after - before
    except Exception:
        return None

def _ai_for(g, p, ai):
    """给（克隆后的）游戏状态造一个 AI 控制器，复用原 ai 的配置。"""
    try:
        new = type(ai)(g, p)
        if getattr(ai, "profile", None) is not None:
            new.profile = ai.profile
        for attr in ("use_v2_main", "use_beat", "use_front_first",
                     "use_effect_value", "force_bool", "force_calc",
                     "use_res_advice", "use_hand_conserve", "use_play_effect",
                     "use_compression", "use_brainstorm_ev", "use_next_combo_plan",
                     "use_levelup_edge", "use_power_est_full",
                     "use_level_color_plan", "use_level_soft_protect",
                     "use_reposition", "use_assist_align", "use_finisher_front",
                     "use_climax_gate", "use_moveoff_struct",
                     "use_front_lane_fill", "use_brainstorm_hold",
                     "use_backrow_order", "use_dispatch_prio",
                     "use_climax_combo_one", "use_onplay_order",
                     "use_back_dup_guard", "use_assist_front_guard",
                     "use_back_to_front_last", "use_event_with_acts",
                     "use_sim_move", "use_sim_event", "use_sim_act",
                     "use_mulligan_plan", "use_first_turn_one",
                     "use_power_at_score", "use_pull_back_exception",
                     "use_clock_res_climax",
                     "use_clock_res_count_gate",
                     "use_self_leave_act_guard",
                     "use_attack_buildup_order",
                     "use_lv0_useless_onplay_guard",
                     "use_empty_lane_retreat",
                     "use_cover_levelup",
                     "use_place_stage_pick",
                     "use_swap_deploy_bonus",
                     "use_swap_pair_guard",
                     "use_three_cost_encore",
                     "use_stage_target_pick",
                     "use_combo_color_first",
                     "use_kill_task_by_level",
                     "use_wr_stock_bottom_lv0",
                     "use_removal_like_wind",
                     "use_self_gain_in_pick",
                     "use_icon_override_pick",
                     "use_hand_level_down_pick",
                     "use_burn_finisher_pick",
                     "use_kill_window_lv3_pick",
                     "use_fetch_tier_pick",
                     "use_swap_fetch_base",
                     "use_same_name_pick",
                     "use_fetch_tier_pick_base",
                     "use_clock_kill_hold_lv2", "use_clock_kill_fetch_pick",
                     "use_kill_fetch_target", "use_climax_partner_priority",
                     "use_swap_pair_once", "use_loc_gain_order",
                     "use_lane_assist_recalc", "use_front_open_first",
                     "use_fetch_person_trait", "use_kill_window_pick", "use_kill_ready_hand_climax",
                      "use_search_pick", "use_discard_keep_climax",
                      "use_handcost_first", "use_stock_avoid_key", "use_kill_ready_brain_yield",
                      "use_climax_in_hand_first", "use_kill_spare_backrow",
                      "use_front_align_climax_only", "use_encore_discard_front",
                      "use_opp_encore_discard", "use_kill_stock_reserve",
                      "use_kill_cover_when_full", "use_kill_person_value", "use_plan_cover_target", "use_combo_person_cap",
                      "use_climax_cont_refresh",
                      "use_combo_cap_byname",
                      "use_combo_lane_class", "single_lane_combo_cap",
                      "use_single_lane_dup_value",
                      "use_climax_cost_rule", "use_climax_swap_lv_up",
                      "use_lv3_fetch_over_front",
                      "use_align_least_loss",
                      "use_peek_bottom_to_wr", "use_peek_last_lane_rule", "use_mcq_cost_plan",
                      "use_any_discard_cx_dump",
                     "use_backtype_swap", "use_backrow_type_only",
                     "use_lane_plan",
                     "directive", "effect_value_min",
                     "play_effect_weight", "sim_br_width"):
            if hasattr(ai, attr):
                setattr(new, attr, getattr(ai, attr))
        new.slow = False
        p.is_ai = True
        return new
    except Exception:
        return None


def _place_any(g, p, a, view) -> bool:
    """让玩家 p 用 ai a 贪心选一个「出角色」并执行；无可选则 False。"""
    try:
        act = a._pick_play_v2(view)
        if act is None or act[0] != "char":
            return False
        return bool(g.play_character(p, act[1], act[2]))
    except Exception:
        return False


def _drive(g, my_name: str, ai, steps: int) -> None:
    """让（克隆后的）局面继续走下去 steps 步（**只有自己**动）。

    为什么保留这个「单边」版本：它便宜（一次决策），且已被用作对照——
    实测与手工评分的一致率在 steps=1 时达 95%。但它有一个根本盲区：
    **对手全程不动**，所以「对手能不能惩罚这步」完全没被评估。
    需要对抗性评估时用 `simulate_play_adv`。
    """
    p_me = g.players[0] if g.players[0].name == my_name else g.players[1]
    a_me = _ai_for(g, p_me, ai)
    if a_me is None:
        return
    for _ in range(max(0, steps)):
        try:
            if g.game_over():
                break
            from .game_view import GameView
            if not _place_any(g, p_me, a_me, GameView(g, p_me)):
                break
        except Exception:
            break


def _opp_br(g, p_op, a_op, p_me) -> float:
    """对手的**最优回应**：在对手的可选动作里，选让我（p_me）局面价值最小的那个。

    返回被选中候选的**局面价值**（我的视角），并且**把选中的动作真正执行到 g 上**
    —— 调用方 `simulate_play_adv` 依赖这个副作用来读「对手回应之后」的局面。

    为什么每个候选都要克隆：`play_character` 会改写局面，在同一个 g 上依次试算
    会互相污染。早先的版本正因此退化成了「只算对手第一个候选」——循环体末尾有
    一个无条件 `break`（父节点是 try 而不是 if），且 `v0` 赋值从未被读取。
    缺陷由 tools/check_opp_br.py 发现：5/5 局面都漏掉了对手更好的回应。

    宽度可调（成本控制）：`a_op.sim_br_width`，默认 4；<=0 视为 4。
    """
    from .game_view import GameView
    try:
        from .legal import KIND_PLAY, enumerate_main
        cands = [a for a in enumerate_main(g, p_op, include_event=False,
                                           include_move=False, include_end=False)
                 if getattr(a, "kind", "") == KIND_PLAY]
    except Exception:
        cands = []
    if not cands:
        return 0.0
    try:
        width = int(getattr(a_op, "sim_br_width", 4))
    except Exception:
        width = 4
    if width <= 0:
        width = 4
    best_i = None
    best_min = None
    for i, a in enumerate(cands[:width]):
        try:
            g2 = clone_game(g)
            q = g2.players[0] if g2.players[0].name == p_op.name else g2.players[1]
            m = g2.players[0] if g2.players[0].name == p_me.name else g2.players[1]
            if not g2.play_character(q, q.hand[a.hand_idx], a.pos):
                continue
            v = state_value(GameView(g2, m), a_op)
            if best_min is None or v < best_min:
                best_min, best_i = v, i
        except Exception:
            continue
    if best_i is None:
        return 0.0
    try:
        a = cands[best_i]
        if g.play_character(p_op, p_op.hand[a.hand_idx], a.pos):
            return state_value(GameView(g, p_me), a_op)
    except Exception:
        pass
    return 0.0


def simulate_play_adv(ai, hand_idx: int, pos: int) -> Optional[float]:
    """反事实价值（**对抗版**）：我执行候选 → 对手最优回应 → 评估。

    与 `simulate_play_deep` 的区别是补上了「对手能不能惩罚这步」：
    非对抗版里对手全程不动，所以把弱卡放到会被打倒的位置不会被扣分。
    手工评分里的 `_beat_value`（对位能不能打赢）就是对抗性知识，
    这正是纯模拟评分打平而非超越手工评分的一个可能原因。
    """
    from .game_view import GameView
    try:
        g = clone_game(ai.game)
        my_name = ai.player.name
        p = g.players[0] if g.players[0].name == my_name else g.players[1]
        p_op = g.players[1] if p is g.players[0] else g.players[0]
        if not (0 <= hand_idx < len(p.hand)):
            return None
        before = state_value(GameView(g, p), ai)
        if not g.play_character(p, p.hand[hand_idx], pos):
            return None
        after_mine = state_value(GameView(g, p), ai)
        # 对手最优回应
        a_op = _ai_for(g, p_op, ai)
        if a_op is not None:
            _opp_br(g, p_op, a_op, p)
        after_opp = state_value(GameView(g, p), ai)
        return after_opp - before
    except Exception:
        return None


def simulate_play_deep(ai, hand_idx: int, pos: int, steps: int = 2) -> Optional[float]:
    """反事实价值（多步版）：执行候选动作后，再让局面走 steps 步，然后评估。

    `steps=0` 等价于单步模拟（只看执行后瞬间）。

    若 `ai.sim_adv=True` → 改走**对抗路线**（我走一步 → 对手最优回应），
    不再用单边多步。原因：单边版里对手全程不动，
    「对手能不能惩罚这步」完全没被评估，而手工评分的 `_beat_value`
    正是对抗性知识（实测同一局面下两者会给出不同的候选排序）。
    """
    if getattr(ai, "sim_adv", False):
        return simulate_play_adv(ai, hand_idx, pos)
    from .game_view import GameView
    try:
        g = clone_game(ai.game)
        my_name = ai.player.name
        p = g.players[0] if g.players[0].name == my_name else g.players[1]
        if not (0 <= hand_idx < len(p.hand)):
            return None
        before = state_value(GameView(g, p), ai)
        if not g.play_character(p, p.hand[hand_idx], pos):
            return None
        if steps > 0:
            _drive(g, my_name, ai, steps)
        after = state_value(GameView(g, p), ai)
        return after - before
    except Exception:
        return None


def candidate_values(ai, cands: List[Tuple[int, int]]) -> List[Optional[float]]:
    """批量模拟一批 (hand_idx, pos) 候选，返回各自的期望价值增量。"""
    return [simulate_play(ai, h, p) for h, p in cands]


# ===========================================================================
# 通用反事实试算：把「出角色」之外的决策也接进来
# ===========================================================================
# 原先只有出角色（play）走模拟，于是斩杀模型能触达的决策点只有 3.3%——
# 而斩杀的真正战场是「这一击怎么打」。下面四个包装把同一套试算推广到
# 攻击 / 起能力 / 用事件卡 / 换位。
#
# 为什么统一走 _try_action：克隆、取视角、推进、回差异四步在每个决策点都一样，
# 分开写只会让隔离性与「同指标对比」这两件事出现分叉。

def resource_snapshot(p) -> tuple:
    """局面资源快照 —— 即时回报 `r` 的取数口（双方各 12 项，共 24 维）。

    为什么需要它：`state_value` 给的是**局面的绝对评分**，而 `Q(s,a)` 需要的是
    「这一步操作把局面改成了什么」。信用分配上这是关键区别 —— 整局胜负太稀疏
    （一局上百个决策），而操作前后的差分是**即时、局部**的。

    取**双方**的量，这样差分能同时表达「我获得」与「对手失去」，不必额外约定方向。
    每项依次为：clock(时计，血线与升级资源双身份)、level、front、back、
    power(前、后场总力量)、stand(站立前排数 = 本回合还剩几次攻击)、
    hand、stock(费用)、deck、wr(休息室)、comp(压缩率)、cx(高潮区潮数)。
    """
    opp = getattr(p, "opponent", None)
    out = []
    for pl in (p, opp):
        if pl is None:
            out.extend([0.0] * 12)
            continue
        try:
            stage = getattr(pl, "stage", None) or {}
            deck = list(getattr(pl, "deck", []) or [])
            dcl = sum(1 for c in deck
                      if getattr(getattr(c, "card", None), "is_climax", False))
            comp = (dcl / float(len(deck))) if deck else 0.0
            front = sum(1 for pos in (0, 1, 2) if stage.get(pos) is not None)
            back = sum(1 for pos in (3, 4) if stage.get(pos) is not None)
            stand = 0
            pw = 0
            for pos in range(5):
                ci = stage.get(pos)
                if ci is None:
                    continue
                pw += int(getattr(ci, "power", 0) or 0)
                if pos in (0, 1, 2) and getattr(ci, "state", "") == "stand":
                    stand += 1
            out.extend([
                float(len(getattr(pl, "clock", []) or [])),
                float(len(getattr(pl, "level", []) or [])),
                float(front), float(back), float(pw), float(stand),
                float(len(getattr(pl, "hand", []) or [])),
                float(len(getattr(pl, "stock", []) or [])),
                float(len(deck)),
                float(len(getattr(pl, "waiting_room", []) or [])),
                comp,
                float(len(getattr(pl, "climax_area", []) or [])),
            ])
        except Exception:
            out.extend([0.0] * 12)
    return tuple(out)


def try_action_with_return(ai, apply_fn, steps: int = 1):
    """反事实试算，**同时**返回短程价值差与即时回报向量。

    返回 `(delta_v, r)`：`delta_v` 与 `_try_action` 一致（推进 steps 步之后的 ΔV），
    而 `r` 是**只执行这一步操作**造成的资源差分，用来组成
        Q(s,a) ≈ Σ wᵢ·rᵢ + γ·V(s′) − V(s)
    的左半部分。

    **在 `_drive` 之前取快照是关键**：若在 rollout 之后取，`r` 里就混进了推进
    过程自身的演化，不再是「这一步操作」的即时回报，也就失去了它相对于整局
    胜负的信用分配优势。

    独立于 `_try_action` 存在，是为了不动现有决策路径（零风险）——
    要等探针证明 `r` 确实有区分度，再考虑把它接进决策。
    """
    from .game_view import GameView
    try:
        g = clone_game(ai.game)
        my_name = ai.player.name
        p = g.players[0] if g.players[0].name == my_name else g.players[1]
        before = state_value(GameView(g, p), ai)
        snap0 = resource_snapshot(p)
        if not apply_fn(g, p):
            return None
        r = tuple(b - a for a, b in zip(snap0, resource_snapshot(p)))
        if steps > 0:
            _drive(g, my_name, ai, steps)
        after = state_value(GameView(g, p), ai)
        return after - before, r
    except Exception:
        return None

def _try_action(ai, apply_fn, steps: int = 1) -> Optional[float]:
    """通用反事实试算：克隆局面 → 执行 `apply_fn(g, p)` → 推进 steps → 返回 ΔV。

    `apply_fn(g, p)` 返回 True 表示动作确实执行了（否则返回 None，与「模拟失败」同义）。
    """
    from .game_view import GameView
    try:
        g = clone_game(ai.game)
        my_name = ai.player.name
        p = g.players[0] if g.players[0].name == my_name else g.players[1]
        before = state_value(GameView(g, p), ai)
        if not apply_fn(g, p):
            return None
        if steps > 0:
            _drive(g, my_name, ai, steps)
        after = state_value(GameView(g, p), ai)
        return after - before
    except Exception:
        return None


def _ctrl_of(g, p, ai):
    """给（克隆后的）局面造一个**绑定到该克隆局**的控制器。

    不能直接用 `g.controller_p1/p2`：`clone_game` 会把原局面的 controller 一并复制过来，
    那个 controller 内部仍指向**真局面**——而 `_attack_subphase` 过程中 controller 是要
    做决策的（反击、助太刀等），拿错对象就会去改真状态，隔离性当场破裂。
    """
    ctrl = _ai_for(g, p, ai)
    if ctrl is not None:
        return ctrl
    return (getattr(g, "controller_p1", None) if p is g.players[0]
            else getattr(g, "controller_p2", None))


def simulate_attack(ai, attacker_pos: int, atype: str, steps: int = 1) -> Optional[float]:
    """反事实价值：让 `attacker_pos` 上的角色以 `atype`（frontal/side/direct）攻击一次。

    这是斩杀模型最该待的地方：正面/侧面的取舍、能不能靠罚血收掉，全在这一击上。
    """
    def _apply(g, p):
        ci = (p.stage or {}).get(attacker_pos)
        if ci is None or getattr(ci, "state", "") != "stand":
            return False
        if getattr(ci, "zone", "") != "stage":
            return False
        # 规则校验必须自己做：`_attack_subphase` 只负责结算，合法性校验在
        # `_attack_phase` 的循环里（对位有角色时直接攻击是非法且会被跳过的）。
        # 不挡的话会算出「非法攻击也能造成 soul+1 伤害」的收益。
        if atype == "direct" and not getattr(ci, "_backrow_direct_ok", False):
            from .game import CENTER_STAGE
            if attacker_pos in CENTER_STAGE and \
                    g.front_facing(p, attacker_pos) is not None:
                return False
        if atype == "side" and \
                g.front_facing(p, attacker_pos) is None:
            return False          # 对位列空时只能直接攻击，没有可侧击的对象
        if atype == "frontal" and \
                g.front_facing(p, attacker_pos) is None:
            return False          # 对位列空时也不存在正面攻击
        from .battle import _attack_subphase
        _attack_subphase(g, p, ci, atype, _ctrl_of(g, p, ai))
        return True
    return _try_action(ai, _apply, steps)


def simulate_act(ai, pos: int, ab_idx: int = -1, steps: int = 1) -> Optional[float]:
    """反事实价值：起动 `pos` 上角色的第 `ab_idx` 个能力（-1 = 让引擎挑）。"""
    def _apply(g, p):
        ci = (p.stage or {}).get(pos)
        if ci is None:
            return False
        from .abilities import use_act_ability
        return bool(use_act_ability(g, p, ci, _ctrl_of(g, p, ai), ab_idx))
    return _try_action(ai, _apply, steps)


def simulate_event(ai, hand_idx: int, steps: int = 1) -> Optional[float]:
    """反事实价值：打出第 `hand_idx` 张事件卡。"""
    def _apply(g, p):
        if not (0 <= hand_idx < len(p.hand or [])):
            return False
        from .abilities import play_event_ability
        return bool(play_event_ability(g, p, p.hand[hand_idx], _ctrl_of(g, p, ai)))
    return _try_action(ai, _apply, steps)


def simulate_move(ai, frm: int, to: int, steps: int = 1) -> Optional[float]:
    """反事实价值：把自己前排的 `frm` 与 `to` 两个位置上的角色对调。

    换位不消耗资源，只改对位关系——手工评分里它是固定 2.0 分，
    而实际价值取决于换完之后的对位、能否被对方打倒、以及后续展开。
    """
    def _apply(g, p):
        st = p.stage or {}
        a, b = st.get(frm), st.get(to)
        if a is None or b is None:
            return False
        st[frm], st[to] = b, a
        return True
    return _try_action(ai, _apply, steps)
