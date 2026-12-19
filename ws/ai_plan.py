"""AI 策略分析与推演 —— 「🧠 AI 模拟策略」弹窗的数据层（纯标准库）。

用户需求（对战界面 · 对战控制台）：
  点击按钮 → 弹窗展示 AI 对**当前场上所有信息**的分析，并推演出**当前回合剩下的操作**
  （出人 / 发动效果 / 攻击选择 …… 都是玩家需要选择的那些点）；玩家可以给策略打
  ✅正确 / ❌错误，也可以点「🔄 再次分析」重新执行。

三条硬约束（都来自用户）：
  1. **只看不动**：分析与推演全部跑在 `clone_game` 的克隆局面上，真对局一个字节都不改
     （连日志回调都先掐掉）。
  2. **只推当前回合**：不再 `play_turn` 跑整回合，而是从 `game.phase` 出发只跑**当前阶段
     及其之后**，在 `_end_phase` 之前停下。
  3. **已经过的阶段不重复**：竖立/抽牌这类引擎一步完成的阶段，若已经过就跳过；
     已经在主阶段里也不重播 `StartMyMainPhase`。

实现要点：
  * `analyze()` 读局面（`GameView` + 现有 AI 判据）；
  * `rollout()` 在克隆局面上让 AI 接手当前回合剩余阶段，用**引擎日志**当步骤输出；
  * `save_feedback()` 把玩家的 ✅/❌ 追加到 `train_data/ai_feedback.jsonl`。
"""
from __future__ import annotations

import json
import os
import time
from typing import List, Optional

from .abilities import act_abilities_of
from .ai import AIController
from .game import BACK_STAGE, CENTER_STAGE
from .game_view import GameView
from .simulate import clone_game
from . import simulate as _sim
from . import ai_corrections as _ac


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def persistent_power(ci) -> int:
    """常驻力量（与 `ai.py::_persistent_power` 同口径）：卡面 + cont_power + power_opp_bonus。"""
    c = getattr(ci, "card", None)
    return (int(getattr(c, "power", 0) or 0)
            + int(getattr(ci, "cont_power", 0) or 0)
            + int(getattr(ci, "power_opp_bonus", 0) or 0))


def _short(name: str, n: int = 14) -> str:
    name = name or "?"
    return name if len(name) <= n else name[: n - 1] + "…"


def _names_brief(cards, n: int = 14) -> str:
    """把「要换掉的卡」列成 `名字 ×N` —— **同名卡不重复列名**。

    用户反馈：推演节与规则描述里同一张卡被写了两遍（两张同名卡 ⇒ `覚悟の抜刀、覚悟の抜刀`）。
    """
    cnt: List = []
    for _c in (cards or []):
        _nm = _short(str(getattr(getattr(_c, "card", None), "name", "") or "?"), n)
        for _i, _pair in enumerate(cnt):
            if _pair[0] == _nm:
                cnt[_i] = (_nm, _pair[1] + 1)
                break
        else:
            cnt.append((_nm, 1))
    return "、".join(("%s ×%d" % (_nm, _k)) if _k > 1 else _nm for _nm, _k in cnt)

def _side_line(p, view=None, public: bool = False) -> str:
    """一行局面摘要。`public=True`（对手）时压缩率只能用**公开信息**估计。"""
    deck = list(getattr(p, "deck", []) or [])
    if public and view is not None:
        est = float(_safe(lambda: _sim.public_opp_compression(view), 0.0) or 0.0)
        return ("%s：Lv%d · 时计 %d/7 · 手牌 %d · 库存 %d · 牌库 %d 张"
                "（压缩率 ≈%.0f%% · 公开估计）"
                % (p.name, int(getattr(p, "level_number", 0) or 0), len(p.clock), len(p.hand),
                   len(p.stock), len(deck), 100.0 * est))
    cx = sum(1 for c in deck if getattr(c.card, "is_climax", False))
    comp = (cx / len(deck)) if deck else 0.0
    return ("%s：Lv%d · 时计 %d/7 · 手牌 %d · 库存 %d · 牌库 %d（潮 %d，压缩率 %.0f%%）"
            % (p.name, int(getattr(p, "level_number", 0) or 0), len(p.clock), len(p.hand),
               len(p.stock), len(deck), cx, 100.0 * comp))


def _stage_line(p) -> str:
    def _cs(pos):
        ci = p.stage.get(pos)
        if ci is None:
            return "空"
        mark = "※" if getattr(ci, "state", "") == "rest" else ""
        return "%s %d%s" % (_short(ci.card.name, 12), persistent_power(ci), mark)
    return ("前排 " + " / ".join(_cs(x) for x in CENTER_STAGE)
            + "  ｜  后排 " + " / ".join(_cs(x) for x in BACK_STAGE))


def _front_stand(p) -> list:
    out = []
    for pos in CENTER_STAGE:
        ci = p.stage.get(pos)
        if ci is not None and getattr(ci, "state", "") == "stand":
            out.append(ci)
    return out


# ---------------------------------------------------------------------------
# 克隆隔离：`_shallow_card` 只做 __dict__.update ⇒ 容器属性是与真卡共享的
# ---------------------------------------------------------------------------

_ZONE_ATTRS = ("hand", "deck", "stock", "waiting_room", "clock", "level", "memory",
               "climax_area")


def _copy_containers(ci, seen=None):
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
        _copy_containers(mk, seen)


def _isolate_clone(g) -> None:
    """让克隆局面里的卡实例彻底独立（`clone_game` 之后立刻调用）。"""
    for p in g.players:
        for attr in _ZONE_ATTRS:
            for ci in list(getattr(p, attr, None) or []):
                _copy_containers(ci)
        for ci in list((getattr(p, "stage", None) or {}).values()):
            _copy_containers(ci)


def _clone_with_me(game, me):
    """克隆局面 + 找到对应的玩家对象 + 立刻掐掉真对局日志。"""
    g = clone_game(game)
    _isolate_clone(g)
    try:
        g.log = lambda _m: None          # 克隆一拿到就先掐掉真对局日志
    except Exception:
        pass
    name = getattr(me, "name", None)
    me2 = None
    for p in g.players:
        if name is not None and p.name == name:
            me2 = p
            break
    if me2 is None:
        me2 = g.players[0]
    return g, me2


# ---------------------------------------------------------------------------
# 局面分析（只读）
# ---------------------------------------------------------------------------

def _analyze_impl(game, me, ai: Optional[AIController] = None) -> List[str]:
    """把「当前场上所有信息」（**仅玩家可见信息**）压成若干行给人看的分析。"""
    ai = ai if ai is not None else AIController(game, me)
    opp = game.other(me)
    view = GameView(game, me)
    out: List[str] = []

    # 对局信息（用户要求）：第几回合 / 先手还是后手 / 本回合攻击上限
    #   * 引擎口径（battle.py `_attack_phase`）：**先手第一回合只攻击 1 次**，其余回合由
    #     `_attack_limit_this_turn`（效果设置）决定，通常无上限。
    _tn = int(_safe(lambda: game.turn_count, 0) or 0)
    # 置换（マリガン）只在**还没结束**时提（用户：置换结束后推演不再提及）
    _mull_pending = in_mulligan_phase(game)
    _iamfirst = bool(_safe(lambda: game.players[int(getattr(game, "first_player", 0) or 0)] is me, False))
    _used_atk = int(getattr(me, "_attacks_this_turn", 0) or 0)
    _lim = None
    if getattr(game, "is_first_turn_of_game", False) and _iamfirst:
        _lim = 1                       # 先手第一回合：只能攻击 1 次
    else:
        _lim = getattr(me, "_attack_limit_this_turn", None)
    _lim_txt = "无上限" if _lim is None else "%d 次（剩 %d）" % (int(_lim),
                                                                 max(0, int(_lim) - _used_atk))
    out.append("【对局】第 %d 回合 · 我方%s · 本回合已攻击 %d 次 · 攻击上限 %s"
               % (_tn, "先手" if _iamfirst else "后手", _used_atk, _lim_txt))
    # 用户报过「应用纠正规则后 AI 的建议还是错」—— 最常见的原因是**规则没命中**（局面指纹不同）。
    # 所以命中了就明说：玩家一眼能看出这条纠正到底有没有生效、生效的是哪几条。
    try:
        from . import ai_corrections as _ac9
        _hit9 = [x for x in _ac9.load_rules()
                 if x.get("fingerprint") == _ac9.fingerprint(game, me)]
        if _hit9:
            out.append("【纠正】本局面命中 %d 条玩家纠正规则：" % len(_hit9))
            for _i9, _r9 in enumerate(_hit9):
                out.append("    %d) %s" % (_i9 + 1, _ac9.rule_summary(_r9)))
    except Exception:
        pass
    out.append("【信息口径】只使用玩家可见信息：对手手牌/牌库**内容**不可见"
               "（对手压缩率按公开信息估计，对手牌库触发密度按不可知处理）。")

    out.append("【局面】")
    out.append("  我方 " + _side_line(me))
    out.append("  对手 " + _side_line(opp, view=view, public=True))
    out.append("【我方场面】" + _stage_line(me))
    out.append("【对手场面】" + _stage_line(opp))
    # 【等级区调色】（用户规格）：颜色占比按**卡组构成的全卡**算；第 n 张（n = 等级区
    # 已有张数）填占比第 n 高的**合格**颜色；合格 = 卡组有「助太刀外的 1 级以上卡」。
    # 数据全部来自 `AIController.level_color_report()`（与决策同一份规则），这里只排版。
    try:
        _rep = ai.level_color_report()
        _ord_txt = " > ".join("%s(%d)" % (c, _rep["counts"].get(c, 0))
                              for c in _rep["order"]) or "无"
        _have_txt = ("（%s）" % "".join(_rep["have"])) if _rep["have"] else ""
        out.append("【等级区调色】优先序 %s ｜ 等级区已有 %d 张%s ｜ 本次目标色 %s%s"
                   % (_ord_txt, len(_rep["have"]), _have_txt, _rep["target"] or "无",
                      "（无合格颜色可选 ⇒ 退化为已选过的同色）" if _rep["fallback"] else ""))
        if _rep["skipped"]:
            out.append("    不合格颜色：" + "、".join(
                "%s（%s）" % (c, r) for c, r in sorted(_rep["skipped"].items())))
    except Exception as _exc:
        out.append("【等级区调色】（取不到：%s）" % _exc)

    stand = _front_stand(me)
    hand_chars = []
    try:
        hand_chars = [c for c in me.hand
                      if getattr(c.card, "is_character", False) and bool(me.can_play_card(c))]
    except Exception:
        pass
    acts = []
    for ci in list(me.stage.values()):
        if ci is None or getattr(ci, "state", "") != "stand":
            continue
        if _safe(lambda ci=ci: bool(act_abilities_of(ci)), False):
            acts.append(ci)
    out.append("【本回合可做】站立前排 %d 张（%s）；手牌可出角色 %d 张；可发动起能力 %d 个"
               % (len(stand), "、".join(_short(c.card.name, 10) for c in stand) or "无",
                  len(hand_chars), len(acts)))
    if getattr(me, "_attacks_this_turn", 0):
        out.append("  （本回合已攻击 %d 次）" % int(me._attacks_this_turn))

    try:
        from .simulate import _effect_damage, _opp_counter_profile, _attacker_souls
        souls = _safe(lambda: list(_attacker_souls(view, True)), []) or []
        eff = float(_safe(lambda: _effect_damage(view, True), 0.0) or 0.0)
        need = 7.0 * max(0, 4 - int(view.opp_level)) - int(view.opp_clock_count)
        kp = float(_safe(lambda: ai._current_kill_prob(view), 0.0) or 0.0)
        out.append("【斩杀】攻击序列 soul %s（合计 %d）+ 可支付效果伤害 %.0f → 距斩杀线还差 %.0f；"
                   "当前斩杀概率 %.0f%%"
                   % (souls or "无", sum(int(s) for s in souls), eff, max(0.0, need - eff), 100.0 * kp))
        prof = _safe(lambda: _opp_counter_profile(view), {}) or {}
        if prof:
            out.append("【对手反击读牌】" + "，".join("%s=%s" % (k, v) for k, v in prof.items()))
    except Exception:
        pass

    try:
        kinds = {}
        for c in me.hand:
            if getattr(c.card, "is_climax", False):
                k = _safe(lambda c=c: ai._climax_kind(c), "") or "?"
                kinds[k] = kinds.get(k, 0) + 1
        on_stage = bool(_safe(lambda: ai._combo_on_stage(view), False))
        out.append("【联动】场上联动人：%s；手牌潮：%s"
                   % ("有" if on_stage else "无",
                      "、".join("%s×%d" % (k, v) for k, v in kinds.items()) or "无"))
    except Exception:
        pass

    # 置换（マリガン）：**只在它还没结束时**才提（用户要求：置换阶段结束后推演不再提及）
    if _mull_pending:
        try:
            _swaps = _safe(lambda: list(ai.decide_mulligan(game, me)), None)
            if _swaps is None:
                out.append("【置换】第 1 回合：置换阶段——AI 无法给出建议")
            elif _swaps:
                out.append("【置换】第 1 回合：若还能置换，AI 建议换掉 %d 张 —— %s"
                           % (len(_swaps), "、".join(_short(c.card.name, 14) for c in _swaps)))
            else:
                out.append("【置换】第 1 回合：当前手牌 AI 建议**全部保留**（不置换）")
            out.append("  （置换口径：留 0 级人 / 联动组件 / 抽烟·检索类事件；爆潮多于 2 张、"
                       "手里 0 级人不足时优先换）")
        except Exception:
            pass

    # 时计阶段建议（用户要求：选择窗也要含时计阶段）：还没走到时计阶段时给出 AI 会放哪张
    if str(getattr(game, "phase", "") or "") in ("", "stand", "draw", "clock"):
        try:
            _ck = ai.choose_clock_card(game, me)
            if _ck is not None:
                out.append("【时计】AI 建议放入：%s（时计 %d → %d）"
                           % (_short(_ck.card.name, 16), len(me.clock), len(me.clock) + 1))
        except Exception:
            pass
    return out


def _dedupe_decisions(items) -> List[dict]:
    """去重：同一 (kind, chosen) 只留第一条（置换/时计可能被「补记」与「推演」各记一次）。"""
    seen = set()
    out: List[dict] = []
    for d in items or []:
        key = (str(d.get("kind", "")), tuple(str(x) for x in (d.get("chosen") or ())))
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out


def analyze(game, me, ai: Optional[AIController] = None) -> List[str]:
    """对外入口：**强制只用玩家可见信息**（对手手牌/牌库内容不可见）。"""
    with public_info():
        return _analyze_impl(game, me, ai)

# ---------------------------------------------------------------------------
# 推演：只跑当前回合剩下的阶段
# ---------------------------------------------------------------------------

_PHASE_ORDER = ("stand", "draw", "clock", "main", "climax", "attack", "encore")
# 阶段名与分节标记：用户要求「分开不同阶段的处理」——推演输出按阶段分节
_PHASE_LABEL = {"stand": "竖立阶段", "draw": "抽牌阶段", "clock": "时钟阶段",
                "main": "主要阶段", "climax": "高潮阶段", "attack": "攻击阶段",
                "encore": "再演阶段"}
_PHASE_MARK = "@@PHASE@@"


def in_mulligan_phase(game) -> bool:
    """当前是否还处在**开局置换阶段**（用户要求：这时要显示置换阶段的操作）。

    两个口径取「或」：
      * `_mulligan_pending`：客户端置换循环自己置的标记（人工口径）；
      * 局面客观特征：还没 `play_turn`（`phase` 为空）且仍在第 1 回合 —— 开局置换阶段
        的本质特征。只认标记的话，标记没置上（旧进程、别的入口）整段置换就会消失。

    置换阶段一旦结束（`phase` 变成 stand/…、或进入第 2 回合），两个口径都不成立
    ⇒ 推演不再提置换。
    """
    try:
        if bool(getattr(game, "_mulligan_pending", False)):
            return True
    except Exception:
        pass
    try:
        if str(getattr(game, "phase", "") or "") != "":
            return False
        return int(getattr(game, "turn_count", 0) or 0) <= 1
    except Exception:
        return False


def pending_unknown_draw(game) -> bool:
    """本回合的**抽牌结果是否还没揭晓**（用户要求：这时不显示后续阶段的推演）。

    时钟阶段要把 1 张手牌放进时计区再抽 2 张、抽牌阶段要抽 1 张；分析发生在这些阶段
    或更早（`phase` 为空 = 开局置换阶段）时，后面所有「用抽到的牌做决策」的推演都是伪信息。
    已经进到主要阶段之后，本回合的抽牌都发生了 ⇒ 推演照常。
    """
    try:
        cur = str(getattr(game, "phase", "") or "")
    except Exception:
        return False
    return cur not in ("main", "climax", "attack", "encore", "end")

# 推演输出只留「玩家需要选择的事件」：阶段标题 / 抽牌 / 竖立这类噪音丢掉。
_NOISE_PREFIX = ("[竖立阶段]", "[抽牌阶段]", "[抽牌]", "[时钟阶段]", "=====", "[刷新]")


# 顶层动作（块首）：这些行开一个新块
_BLOCK_HEADS = ("[出场]", "[事件]", "[攻击]", "[起动]", "[能力]", "[再演]", "[反击]",
                "[助太刀]", "[伤害]", "[升级]", "[胜负]", "[置换]", "[时钟]", "[换位]")
# 噪音：阶段标题 / 抽牌 / 竖立这类没有决策的行（用户不需要看）
_NOISE_PREFIX = ("=====", "[竖立阶段]", "[抽牌阶段]", "[抽牌]", "[时钟阶段]", "[主要阶段]",
                 "[高潮阶段]", "[攻击阶段]", "[再演阶段]", "[结束阶段]", "[刷新]")
# 攻击方式的中文（记录、描述、UI 共用一套）
_WAY_CN = {"frontal": "正面", "side": "侧面", "direct": "直击"}


def _keep_line(ln: str) -> bool:
    s = str(ln).strip()
    if not s:
        return False
    return not any(s.startswith(p) for p in _NOISE_PREFIX)


def _group_sections(raw_lines) -> "list":
    """把日志行整理成**按阶段分节的块**：返回 `[(阶段名 or None, [(块首, [块内行…]), …]), …]`。

    用户要求：
      * 「分开不同阶段的处理」——`@@PHASE@@<阶段名>` 标记开启新的一节；
      * 「出场推演不要和登场效果分开」——`[出场] …` 之后的 `[效果]/[询问]/[展示]/[移动]/[触发]`
        全部归入同一块；只有下一个顶层动作才开新块。
    """
    sections: "list" = []

    def _cur():
        if not sections:
            sections.append((None, []))
        return sections[-1][1]

    for ln in raw_lines:
        s = str(ln)
        st = s.strip()
        if not st:
            continue
        if st.startswith(_PHASE_MARK):
            sections.append((st[len(_PHASE_MARK):] or None, []))
            continue
        if not _keep_line(st):
            continue
        _blocks = _cur()
        if any(st.startswith(h) for h in _BLOCK_HEADS) or not _blocks:
            _blocks.append((st, []))
        else:
            _blocks[-1][1].append(st)          # 归到当前动作（登场效果不拆开）
    return [(name, blks) for name, blks in sections if blks]


def _run_remaining_phases(g, p, ctl, lines=None) -> None:
    """跑**当前回合剩下的阶段**（已经过的阶段不重复），在 `_end_phase` 之前停下。

    用户要求「分开不同阶段的处理」：每个阶段**单独 try/except、单独分节** ——
    `lines`（推演日志收集器）里会写入 `@@PHASE@@<阶段名>` 标记，渲染层据此分节。

    这段刻意镜像 `battle.play_turn` 的阶段序列，但：
      * 起点 = 当前 `game.phase`（而不是从头）；
      * 竖立/抽牌这类一步完成的阶段，若已经过就跳过；
      * 已经在主阶段里时**不重播** `StartMyMainPhase` 与 `_shift_phase`；
      * 不跑 `_end_phase`，也不切换回合 —— 真回合不会被推进。
    """
    from . import battle as B
    from .abilities import trigger_auto

    opp = g.other(p)
    cur = str(getattr(g, "phase", "") or "")
    if cur == "end":
        return              # 回合已走到结束阶段：本回合没有剩余可选操作（**不从头重跑**）
    idx = _PHASE_ORDER.index(cur) if cur in _PHASE_ORDER else -1
    # stand/draw 是引擎一步做完的：当前若是它们，视为"已经过" ⇒ 从下一个阶段开始
    start = idx + 1 if cur in ("", "stand", "draw") else idx
    if start < 0:
        start = 0

    def _want(i: int) -> bool:
        return start <= i

    def _mark(i: int) -> None:
        """阶段分节标记（渲染层据此分节；不会被 `_keep_line` 当噪音丢掉）。"""
        if lines is not None and _want(i):
            lines.append(_PHASE_MARK + _PHASE_LABEL[_PHASE_ORDER[i]])

    def _bail(i: int, exc: BaseException) -> None:
        if lines is not None:
            lines.append("推演中断（%s）：%s: %s"
                         % (_PHASE_LABEL[_PHASE_ORDER[i]], type(exc).__name__, exc))

    # ---- 竖立阶段 ----
    if _want(0):
        _mark(0)
        try:
            g.phase = "stand"
            B._stand_phase(g, p)
        except Exception as exc:
            _bail(0, exc)
            return
        if g.game_over():
            return

    # ---- 抽牌阶段 ----
    if _want(1):
        _mark(1)
        try:
            g.phase = "draw"
            B._draw_phase(g, p)
            B._flush_event_queue(g)
        except Exception as exc:
            _bail(1, exc)
            return
        if g.game_over():
            return

    # ---- 时钟阶段 ----
    if _want(2):
        _mark(2)
        try:
            g.phase = "clock"
            B._clock_phase(g, p, ctl)
            B._flush_event_queue(g)
        except Exception as exc:
            _bail(2, exc)
            return
        if g.game_over():
            return

    # ---- 主要阶段 ----
    if _want(3):
        _mark(3)
        try:
            if cur != "main":
                g.phase = "main"
                g.log("[主要阶段]")
                try:
                    trigger_auto(g, p, "StartMyMainPhase", source=None, controller=ctl,
                                 include_memory=True)
                    _opp_ctl = (getattr(g, "controller_p2", None) if opp is g.players[1]
                                else getattr(g, "controller_p1", None))
                    trigger_auto(g, opp, "StartOpponentMainPhase", source=None,
                                 controller=_opp_ctl, include_memory=True)
                except Exception:
                    pass
                B._shift_phase(g, p, ctl)
            else:
                g.phase = "main"
            ctl.do_main_phase(g, p)
            B._flush_event_queue(g)
        except Exception as exc:
            _bail(3, exc)
            return
        if g.game_over():
            return

    # ---- 高潮阶段 ----
    if _want(4):
        _mark(4)
        try:
            g.phase = "climax"
            B._alarm_phase(g, p, ctl)
            if not g.game_over():
                ctl.do_climax_phase(g, p)
            B._flush_event_queue(g)
        except Exception as exc:
            _bail(4, exc)
            return
        if g.game_over():
            return

    # ---- 攻击阶段 ----
    if _want(5):
        _mark(5)
        try:
            g.phase = "attack"
            B._attack_phase(g, p, ctl)
            B._flush_event_queue(g)
        except Exception as exc:
            _bail(5, exc)
            return
        if g.game_over():
            return

    # ---- 再演阶段 ----
    if _want(6):
        _mark(6)
        try:
            g.phase = "encore"
            B._encore_phase(g, p, ctl)
        except Exception as exc:
            _bail(6, exc)
            return
    # 到此为止：不跑 _end_phase / 不切回合


class _RecordingAI(AIController):
    """推演用的 AI：顺手记录它做过的**决策点**（局面指纹 + 选了什么 + 备选有哪些）。

    这些记录是「玩家反馈→纠正规则」的定位依据：反馈不再针对整份计划，而是针对其中一个决策。
    只记「攻击选择」与「出人选择」两类（用户点名的两类），最多 `limit` 条。
    """

    def __init__(self, game, player, limit: int = 12, sink=None):
        super().__init__(game, player)
        self.decisions: List[dict] = []
        self._sink = sink if sink is not None else self.decisions
        self._limit = int(limit)
        # 用户规格（2026-09-26）：**效果内的目标选择**单独记一份 —— 原先推演只看得到
        # 「[效果] 触发 X 的OnPlay → 已执行」，看不到它选了谁（UMP9 那类要选人赋予能力）。
        self.picks: List[str] = []

    def choose_cards(self, *a, **kw):
        """记录「效果内选牌/选人」的结果（推演输出末尾单独一节展示）。"""
        _r = super().choose_cards(*a, **kw)
        try:
            _pr = str(kw.get("prompt") or "").strip()
            _nm = "、".join(str(getattr(getattr(c, "card", c), "name", "") or "")
                            for c in (_r or []))
            if _nm:
                self.picks.append("%s → %s" % (_pr[:30] or "（选牌）", _nm[:70]))
        except Exception:
            pass
        return _r

    # -- 工具 -------------------------------------------------------------
    def _fp(self, game, player) -> str:
        return str(_safe(lambda: _ac.fingerprint(game, player), "") or "")

    def _push(self, game, player, kind: str, chosen: tuple, options: List[tuple], label: str):
        if len(self.decisions) >= self._limit:
            return
        _rec = {"kind": kind, "phase": str(getattr(game, "phase", "") or ""),
                "fp": self._fp(game, player), "chosen": tuple(chosen),
                "options": [tuple(o) for o in options], "label": label}
        self.decisions.append(_rec)
        if self._sink is not self.decisions:
            self._sink.append(_rec)

    @staticmethod
    def _attack_options(game, player) -> List[tuple]:
        out: List[tuple] = []
        try:
            for pos in list(CENTER_STAGE) + list(BACK_STAGE):
                ci = player.stage.get(pos)
                if ci is None or getattr(ci, "state", "") != "stand":
                    continue
                cid = str(getattr(ci.card, "card_id", "") or "")
                facing = _safe(lambda: game.front_facing(player, pos), None)
                if facing is None:
                    out.append(("attack", cid, "direct@%s" % pos))
                else:
                    out.append(("attack", cid, "frontal@%s" % pos))
                    out.append(("attack", cid, "side@%s" % pos))
        except Exception:
            pass
        return out

    @staticmethod
    def _play_options(game, player) -> List[tuple]:
        """出人的**合法**备选：只列当前真出得来的角色 + 一个「不出」。

        用户要求：① 不满足出场条件的角色（等级/颜色/费用）不该出现在候选里；
        ② 候选里要有「不出」，纠正时可以选择不出人。
        """
        out: List[tuple] = []
        try:
            # 用户要求：位置要包括**场上的任意位置**（可以把对位/自己人换掉再出）
            for c in list(getattr(player, "hand", None) or []):
                if not getattr(c.card, "is_character", False):
                    continue
                if not bool(player.can_play_card(c)):
                    continue                      # 等级/颜色/费用不满足 ⇒ 不出现在候选
                cid = str(getattr(c.card, "card_id", "") or "")
                for p in list(CENTER_STAGE) + list(BACK_STAGE):
                    out.append(("play", cid, str(p)))
        except Exception:
            pass
        out.append(("play_none", "-", "-"))      # 「不出人」也是一个候选
        return out

    @staticmethod
    def _move_options(game, player) -> List[tuple]:
        """换位的**合法备选**：场上任意两个位置之间（移到空格，或与另一个角色交换）+ 一个「不换位」。

        用户要求：主要阶段要有换位建议 —— AI 本来就会换位（`ai._optimize_front_swap`），
        但以前既不记决策点（玩家看不到也纠不了），这里补上候选。
        """
        out: List[tuple] = []
        try:
            _slots = [str(_p) for _p in list(CENTER_STAGE) + list(BACK_STAGE)]
            _occupied = [_p for _p in _slots if (player.stage or {}).get(int(_p)) is not None]
            for _f in _occupied:
                for _t in _slots:
                    if _f != _t:
                        out.append(("move", _f, _t))
        except Exception:
            pass
        out.append(("move_none", "-", "-"))     # 「不换位」也是一个候选
        return out

    # -- 记录点 -----------------------------------------------------------
    def declare_attack(self, game, player):
        opts = self._attack_options(game, player)
        res = super().declare_attack(game, player)
        try:
            if res is not None:
                ci, atype = res
                cid = str(getattr(ci.card, "card_id", "") or "")
                _pos9 = ""
                try:
                    for _p9, _x9 in (player.stage or {}).items():
                        if _x9 is ci:
                            _pos9 = str(_p9)
                            break
                except Exception:
                    _pos9 = ""
                _no9 = int(getattr(player, "_attacks_this_turn", 0) or 0) + 1
                # 攻击方式 + **位置**一起进动作键：场上有两张同名卡时，只有位置能区分；
                # 玩家纠正「先攻谁、怎么攻」也要靠它（用户要求：攻击顺序/方式要有完整 UI）。
                self._push(game, player, "attack",
                           ("attack", cid, "%s@%s" % (atype, _pos9)), opts,
                           "攻击（第 %d 次）：%s（位置 %s）→ %s"
                           % (_no9, str(getattr(ci.card, "name", ""))[:18],
                              _pos9 or "?", _WAY_CN.get(str(atype), str(atype))))
        except Exception:
            pass
        return res
    # -- 记录点 -----------------------------------------------------------
    def decide_mulligan(self, game, player):
        """置换阶段：记录「AI 想换掉哪些卡」+ 每张手牌的「换 / 留」备选。"""
        res = super().decide_mulligan(game, player)
        try:
            _hand = list(getattr(player, "hand", None) or [])
            # 键 = (卡号, 手牌序号)：**同名卡不合并**（用户要求）——
            # 手牌里两张同名卡时，玩家要能分别决定换哪一张。
            _idx_of = {}
            for _i, _ci in enumerate(_hand):
                _idx_of[id(_ci)] = _i
            _swaps: List = []
            for _c in (res or []):
                _j = _idx_of.get(id(_c))
                if _j is not None and str(_j) not in _swaps:
                    _swaps.append(str(_j))
            _sort_key = lambda _x: int(_x) if str(_x).isdigit() else 0
            _swaps = sorted(_swaps, key=_sort_key)
            opts = []
            for _i, _c in enumerate(_hand):
                _cid = str(getattr(_c.card, "card_id", "") or "")
                opts.append(("mulligan_swap", _cid, str(_i)))
                opts.append(("mulligan_keep", _cid, str(_i)))
            if _swaps:
                _j0 = int(_swaps[0])
                chosen = ("mulligan_swap",
                          str(getattr(_hand[_j0].card, "card_id", "") or ""), _swaps[0])
            elif _hand:
                chosen = ("mulligan_keep",
                          str(getattr(_hand[0].card, "card_id", "") or ""), "0")
            else:
                chosen = ("mulligan_keep", "-", "-")
            _names = _names_brief(res) or "全部保留"
            self._push(game, player, "mulligan", chosen, opts, "置换：换掉 %s" % _names)
            try:
                # 供弹窗做**多选**预勾：AI 计划换掉的**手牌序号**（同名卡各自一条）
                self.decisions[-1]["swaps"] = list(_swaps)
                if self._sink is not self.decisions:
                    self._sink[-1]["swaps"] = list(_swaps)
            except Exception:
                pass
        except Exception:
            pass
        return res

    def choose_clock_card(self, game, player):
        """时计阶段：记录「AI 把哪张卡放进时计区」+ 每张手牌作为备选。"""
        cid = ""
        try:
            from . import ai_corrections as _ac2
            _ = _ac2
        except Exception:
            pass
        res = super().choose_clock_card(game, player)
        try:
            opts = [("clock", str(getattr(c.card, "card_id", "") or ""), "-")
                    for c in list(getattr(player, "hand", None) or [])]
            if res is not None:
                cid = str(getattr(res.card, "card_id", "") or "")
                self._push(game, player, "clock", ("clock", cid, "-"), opts,
                           "时计：放入 %s" % str(getattr(res.card, "name", ""))[:18])
        except Exception:
            pass
        return res

    def _pick_main_action(self):
        act = super()._pick_main_action()
        try:
            if act and act[0] == "char" and not (
                    self._corr_key(act) in self._correction_veto(self.game, self.player)):
                # 只记**真的会被执行**的提案：被玩家纠正否掉的动作不进记录
                _c, hand_ci, pos = act
                cid = str(getattr(hand_ci.card, "card_id", "") or "")
                self._push(self.game, self.player, "play", ("play", cid, str(pos)),
                           self._play_options(self.game, self.player),
                           "出人：%s → 位置 %s" % (str(getattr(hand_ci.card, "name", ""))[:18], pos))
            elif act and act[0] == "move":
                # 用户要求：主要阶段要有**换位建议**（AI 本来就会换位，只是以前不记决策点，
                # 玩家既看不到、也纠正不了）。
                _frm_m, _to_m = str(act[1]), str(act[2])
                self._push(self.game, self.player, "move", ("move", _frm_m, _to_m),
                           self._move_options(self.game, self.player),
                           "换位：位置 %s → 位置 %s" % (_frm_m, _to_m))
        except Exception:
            pass
        return act




def _record_extra_decisions(g, me, sink) -> None:
    """补记「置换」「时计」两个决策点（推演不一定走到这两阶段）。

    用户要求：选择窗也要包括置换阶段与时计阶段的操作。这两个决策发生在回合最开始，
    而推演通常从「当前阶段」往后跑，所以这里在**克隆局面**上单独问一次 AI 并记录。
    """
    rec = _RecordingAI(g, me, sink=sink)
    try:
        if in_mulligan_phase(g):
            rec.decide_mulligan(g, me)
    except Exception:
        pass
    try:
        if str(getattr(g, "phase", "") or "") in ("", "stand", "draw", "clock"):
            rec.choose_clock_card(g, me)
    except Exception:
        pass

class _AdviceAI(AIController):
    """推演用：把**我方（防守方）的应对决策**写进推演输出。

    用户要求：对手回合里要能看到「我方的倒置效果 / 反击步骤 / 再演阶段建议」。
    引擎里这些决策本来就问我方控制器（`battle._ctrl_for` 取接应、`def_controller` 取反击、
    `_do_encore_one` 取再演），但 AI 只是静默地做决定，玩家在推演里什么都看不到 ——
    这里包一层，把每次决定写成一行（归入当前阶段那一节）。
    """

    _KW = ("倒置", "Reversed", "再演", "アンコール", "反击", "助太刀", "カウンター", "Encore")

    def __init__(self, game, player, sink):
        super().__init__(game, player)
        self.sink = sink

    def _note(self, text: str) -> None:
        try:
            self.sink.append(text)
        except Exception:
            pass

    def use_counter(self, game, player, attacker, defender):
        res = super().use_counter(game, player, attacker, defender)
        try:
            _atk = str(getattr(getattr(attacker, "card", None), "name", "") or "?")
            if res:
                _nm = str(getattr(getattr(res, "card", None), "name", "") or "?")
                self._note("    [反击] 我方用 %s 反击 %s 的攻击" % (_nm, _atk))
            else:
                self._note("    [反击] 我方不使用カウンター（%s 的攻击成立）" % _atk)
        except Exception:
            pass
        return res

    def decide_encore(self, game, player, ci):
        res = bool(super().decide_encore(game, player, ci))
        try:
            self._note("    [再演] 我方%s %s"
                       % ("建议再演" if res else "建议不再演",
                          str(getattr(ci.card, "name", "") or "?")))
        except Exception:
            pass
        return res

    def ask_yes_no(self, ctx, question):
        res = super().ask_yes_no(ctx, question)
        try:
            _q = str(question or "")
            if any(_k in _q for _k in self._KW):
                self._note("    [效果] 我方%s：%s" % ("发动" if res else "不发动", _q[:48]))
        except Exception:
            pass
        return res


class public_info:
    """上下文管理器：分析/推演期间打开「只用玩家可见信息」口径
    （见 `simulate.PUBLIC_INFO_ONLY`）：对手手牌 / 牌库**内容**不可见。"""

    def __enter__(self):
        self._old = bool(getattr(_sim, "PUBLIC_INFO_ONLY", False))
        _sim.PUBLIC_INFO_ONLY = True
        return self

    def __exit__(self, *_exc):
        _sim.PUBLIC_INFO_ONLY = self._old
        return False



def rollout_on(g, me, max_rounds=None, max_steps: int = 260, collect_log: bool = True,
               sink: Optional[List[dict]] = None) -> List[str]:
    """在**已克隆好**的局面 `g` 上推演当前回合剩余部分。

    `max_rounds` 仅为兼容旧调用保留（不再使用）。
    """
    lines: List[str] = []
    if collect_log:
        try:
            g.log = lines.append          # 只收集到列表，不写真对局日志
        except Exception:
            pass
    # **关键**：`play_turn` 会把两个闭包绑在**它自己那个 game** 上
    #   `game._on_stage_leaves` / `game._flush_events`（battle.py:83-84，闭包捕获的是真 game）。
    # 克隆局面直接继承了它们 ⇒ 分段推演里任何「角色离场」都会把事件塞进**真对局**的队列、
    # 并去 flush 真对局的队列 —— 实测会造成真局面/推演双方错乱。必须在推演前重绑到克隆。
    try:
        from . import battle as _B
        g._effect_actor = None
        g._retire_reason = None
        g._on_stage_leaves = lambda _ci: _B._queue_retire_events(g, _ci)
        g._flush_events = lambda: _B._flush_event_queue(g)
    except Exception:
        pass
    for attr in ("paused", "slow"):
        try:
            setattr(g, attr, False)
        except Exception:
            pass
    ctrls = {}
    for _i, p in enumerate(g.players):
        # 回合玩家用记录型（决策点），**防守方用建议型** —— 我方的反击 / 再演 / 倒置效果
        # 也要写进推演输出（用户要求：对手回合里能看到我方的应对）。
        c = (_RecordingAI(g, p, sink=sink) if p is g.turn_player
             else _AdviceAI(g, p, sink=lines))
        for attr in ("paused", "slow"):
            try:
                setattr(c, attr, False)
            except Exception:
                pass
        ctrls[p.name] = c
        # 克隆局面的 controller_p1/p2 仍指向**真对局**的控制器（clone 拷了 __dict__），
        # 不重绑的话攻击/反击阶段会去问真控制器 —— 既污染真局面也拿不到本推演上下文。
        try:
            setattr(g, "controller_p%d" % (_i + 1), c)
        except Exception:
            pass

    p = g.turn_player
    who = "我方" if p.name == me.name else "对手"
    cur = str(getattr(g, "phase", "") or "")
    # 阶段名：开局置换阶段（phase 还没被 play_turn 设过）要说「置换阶段」，
    # 否则用户看到的是「当前阶段 ?」（用户报过）。
    _cur_txt = "置换阶段" if in_mulligan_phase(g) else (cur or "?")
    out: List[str] = ["[%s回合 · 当前阶段 %s] %s（Lv%d · 时计 %d）"
                      % (who, _cur_txt, p.name,
                         int(getattr(p, "level_number", 0) or 0), len(p.clock))]
    # （纠正命中提示放在分析区 `_analyze_impl` 里，这里不重复一遍）
    if g.game_over():
        out.append("    （对局已分胜负）")
        return out
    start = len(lines)
    # 用户要求：标题写着「当前阶段 置换阶段」，推演里就该**先给「置换阶段」这一节**
    # （建议换掉哪几张、留下哪几张），而不是从竖立/时钟阶段直接开始。
    # 这里用一个**不记录**的控制器问建议，避免与 `_record_extra_decisions` 记的置换决策点重复。
    if in_mulligan_phase(g):
        _sw: List = []
        try:
            _sw = list(AIController(g, me).decide_mulligan(g, me) or [])
        except Exception:
            _sw = []
        lines.append(_PHASE_MARK + "置换阶段")
        _hand_n = len(list(getattr(me, "hand", None) or []))
        if _sw:
            _names = _names_brief(_sw)
            lines.append("    [置换] AI 建议换掉 %d 张：%s" % (len(_sw), _names))
            lines.append("    [置换] 其余 %d 张保留（判据：等级打不出 / 潮超过 2 张）"
                         % max(0, _hand_n - len(_sw)))
        else:
            lines.append("    [置换] 手牌里没有「等级打不出」或「潮超过 2 张」的卡 ⇒ 全部保留")
    if pending_unknown_draw(g):
        # 用户要求：时钟阶段（以及还没走完的抽牌/竖立、开局置换）结束时，本回合的抽牌结果
        # 还是未知的 —— 这时候往后推演等于拿「还没抽到的牌」当已知，对玩家是伪信息。
        # 所以只给到当前阶段为止，等抽完再让他点「🔄 再次分析」。
        #
        # 但**当前阶段自己的操作**还是要给出来（用户要求）：置换阶段给置换建议，
        # 时钟阶段给「AI 会把哪张放进时计区」（这不用等抽牌，是当前就能决定的事）。
        if not in_mulligan_phase(g) and cur == "clock":
            _cc: List = []
            try:
                _probe_c = AIController(g, me)
                if bool(_probe_c.decide_clock(g, me)):
                    _one = _probe_c.choose_clock_card(g, me)
                    if _one is not None:
                        _cc = [_one]
            except Exception:
                _cc = []
            lines.append(_PHASE_MARK + "时钟阶段")
            if _cc:
                lines.append("    [时钟] AI 建议把 %s 放入时计区（随后抽 2 张）" % _names_brief(_cc))
            else:
                lines.append("    [时钟] AI 建议**不放**（直接进主要阶段）")
        lines.append(_PHASE_MARK + "后续阶段")
        lines.append("    （%s还没走完：本回合的抽牌结果未知 ⇒ 不往下推演；"
                     "把时计 / 抽牌做完后点「🔄 再次分析」就能看到后续阶段）"
                     % ("置换阶段" if in_mulligan_phase(g)
                        else _PHASE_LABEL.get(cur, cur or "当前阶段")))
    else:
        try:
            g._current_controller = ctrls[p.name]
            _run_remaining_phases(g, p, ctrls[p.name], lines)
        except Exception as exc:
            out.append("    推演中断：%s: %s" % (type(exc).__name__, exc))
            return out
    # 输出：**按阶段分节**（用户要求「分开不同阶段的处理」），节内按「动作 + 它触发的效果」分块
    #   （用户要求「出场推演不要和登场效果分开」）。截断只发生在块与块之间。
    _sections = _group_sections([str(_l) for _l in lines[start:]])
    if _sections:
        _budget = int(max_steps)
        for _sec, _blocks in _sections:
            if _budget <= 0:
                break
            if _sec:
                out.append("  —— %s ——" % _sec)
            for _head, _subs in _blocks:
                if _budget <= 0:
                    break
                out.append("    " + _head)
                _budget -= 1
                for _s in _subs:
                    if _budget <= 0:
                        break
                    out.append("        " + _s)
                    _budget -= 1
    else:
        out.append("    （本回合剩余阶段没有需要选择的事件）")
    # 预算按**输出行**计（动作行与效果子行各 1 行）。用户报告过「主阶段打完就没了、
    # 看不到攻击阶段」——那就是撞到这条上限（弹窗原来只给 18 行）。推演本身**已经跑完**
    # 本回合剩余阶段，这里只是显示被截断 ⇒ 必须写明，否则会被当成推演出错。
    if _sections and _budget <= 0:
        out.append("    （已到展示上限 %d 行：本回合剩余阶段还有内容未展开 —— 这是"
                   "**输出截断**，推演本身已经跑完）" % int(max_steps))
    # 用户规格（2026-09-26）：**效果内的目标选择**单独开一节（用户选「单独一节」）。
    # 放在末尾而不是插进动作流 —— 插进去会把既有阶段分节切断。
    try:
        _picks = list(getattr(ctrls.get(p.name), "picks", None) or [])
        if _picks:
            out.append("  —— 效果内选择 ——")
            for _ln in _picks[:24]:
                out.append("    " + str(_ln))
            if len(_picks) > 24:
                out.append("    （另有 %d 条未显示）" % (len(_picks) - 24))
    except Exception:
        pass
    return out


def rollout(game, me, max_rounds=None, max_steps: int = 260) -> List[str]:
    """便利入口：自己克隆一次再推演（真局面同样只读；同样只用公开信息）。"""
    g, me2 = _clone_with_me(game, me)
    with public_info():
        return rollout_on(g, me2, max_rounds, max_steps)


# ---------------------------------------------------------------------------
# 组合 + 反馈落盘
# ---------------------------------------------------------------------------

def build_plan(game, me, ai: Optional[AIController] = None,
               max_rounds=None, max_steps: int = 260, with_rollout: bool = True) -> dict:
    """返回 {'analysis': [...], 'steps': [...], 'text': str, 'stamp': str}。

    **全程只读真局面**：克隆一次（`_clone_with_me`），分析与推演都在克隆上跑。
    """
    g2, me2 = _clone_with_me(game, me)
    ai2 = AIController(g2, me2)
    # 顾问口径：分析与推演期间只允许使用**玩家可见信息**（见 `simulate.PUBLIC_INFO_ONLY`）
    with public_info():
        _decisions: List[dict] = []
        _record_extra_decisions(g2, me2, _decisions)   # 置换 / 时计（用户要求）
        analysis = _safe(lambda: analyze(g2, me2, ai2), []) or ["（分析失败）"]
        steps = (_safe(lambda: rollout_on(g2, me2, max_steps=max_steps, sink=_decisions), [])
                 or ["（推演失败）"]) if with_rollout else ["（已跳过推演）"]
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    text = "\n".join(
        ["═══ AI 策略分析（%s）═══" % stamp, ""]
        + analysis
        + ["", "═══ 当前回合剩余阶段推演 ═══", ""]
        + steps
    )
    return {"analysis": analysis, "steps": steps, "text": text, "stamp": stamp,
            "decisions": _dedupe_decisions(_decisions if with_rollout else [])}


def feedback_path() -> str:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "train_data", "ai_feedback.jsonl")


def save_feedback(record: dict) -> str:
    """把一条反馈追加到 JSONL，返回落盘路径（失败返回 ""）。"""
    path = feedback_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        rec = dict(record)
        rec.setdefault("ts", time.strftime("%Y-%m-%d %H:%M:%S"))
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return path
    except Exception:
        return ""
