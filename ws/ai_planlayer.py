# -*- coding: utf-8 -*-
"""规划层：先预测「本回合最大收益场面」并反推路径，再按路径执行、遇变重算。

用户思路（2026-09）：让 AI 给出**预测的最大收益场面**（每次执行操作获得新信息都可能变化），
并**反推出怎样达到这个场面**。本模块把它做成控制器。

三个决策点：
  * `decide_clock`（抽卡后、时计前）：枚举候选（不上 / 上第 i 张），
    各从**回合开头快照** `g0` 重跑一整回合，取「主阶段结束前排人数 → 当回合资源收益」最优
    ⇒ 得到**目标场面 + 收益值 + 主阶段动作指纹序列**；
  * `_pick_main_action`：按指纹序列执行；某一步在当前局面找不到对应动作
    ⇒ 用「已执行前缀」**重新预测剩余**（滚动重算），而不是直接放弃；
  * 其余（攻击 / 反击 / 升级选牌）沿用启发式。

**为什么用「动作指纹」而不是对象**：重跑出的局面与真实局面是不同的 `CardInstance`，
只有 `(类型, 卡号, 槽位)` 这种语义标识才能跨局面匹配 —— 这是本模块最容易踩的坑。

**为什么滚动重算可行**：`battle.play_turn` 没有阶段跳入，但我们可以**从回合开头重跑**、
把已执行的动作作为**前缀**强制重放（它们本来就由同一个确定性启发式/规划层做过），
于是任意时刻都能算"从这里继续会到哪"。
"""
from typing import List, Optional, Tuple

from . import legal
from .abilities import trigger_auto
from .ai import AIController
from .battle import play_turn
from .game import CENTER_STAGE
from .game_view import GameView
from .simulate import clone_game, resource_snapshot
from . import resources as R

DEEP_CLIMAX = 0.75        # 底潮档门槛（卡组 CX 密度）；超过则保留卡组换下回合稳定取消


# 失配现场采样（诊断用；最多留 8 条）
MISS = []


def climax_candidates(player):
    """可用的高潮卡候选（与 `AIController.do_climax_phase` 同一口径）。

    颜色条件不满足的潮不可使用（等级区或时钟区需有同色卡），
    场上一旦没有角色则整个高潮阶段无意义。
    """
    if player.stage_count() == 0:
        return []
    try:
        return [c for c in player.hand
                if c.card.is_climax and player.can_play_card(c)]
    except Exception:
        return []


def play_climax(game, player, ci, controller):
    """把 `ci` 放进高潮区并广播 OnClimaxPlay（与启发式同一套副作用）。"""
    game.move_to(ci, "climaxarea")
    try:
        from .abilities import refresh_continuous  # noqa: WPS433
        refresh_continuous(player)
        refresh_continuous(game.other(player))
    except Exception:
        pass
    game.log("[高潮] %s 将 %s 放入高潮区" % (player.name, ci.card.name))
    try:
        trigger_auto(game, player, "OnClimaxPlay", source=ci,
                     extra={"target": ci}, controller=controller,
                     include_memory=True)
    except Exception:
        pass


# ---------------------------------------------------------------- 指纹与转换
def fingerprint(eng) -> tuple:
    """引擎动作元组 → 可跨局面匹配的语义指纹。"""
    if eng is None:
        return ("end",)
    try:
        k = eng[0]
        if k == "char":
            return ("char", str(getattr(eng[1].card, "card_id", "")), str(eng[2]))
        if k == "event":
            return ("event", str(getattr(eng[1].card, "card_id", "")))
        if k == "act":
            return ("act", str(getattr(getattr(eng[1], "card", None), "card_id", "")),
                    str(eng[2]))
        if k == "move":
            return ("move", str(eng[1]), str(eng[2]))
        return (str(k),)
    except Exception:
        return ("?",)


def to_engine(player, a):
    """`legal.Action` → 引擎动作元组（分派与 `AIController.do_main_phase` 一致）。"""
    try:
        if a.kind == legal.KIND_PLAY:
            return ("char", player.hand[a.hand_idx], a.pos)
        if a.kind == legal.KIND_EVENT:
            return ("event", player.hand[a.hand_idx])
        if a.kind == legal.KIND_ACT:
            ci = player.stage.get(a.pos)
            return ("act", ci, a.ab_idx) if ci is not None else None
        if a.kind == legal.KIND_MOVE:
            return ("move", a.frm, a.to)
    except Exception:
        return None
    return None


def atk_fingerprint(player, opt) -> tuple:
    """攻击指纹 = 攻击者卡号 + 攻击类型。

    用**卡号而非槽位**：角色可能在主阶段被移动/换位过，槽位不稳。
    """
    try:
        ci = player.stage.get(opt.pos)
        return ("atk", str(getattr(getattr(ci, "card", None), "card_id", "")),
                str(opt.atype))
    except Exception:
        return ("atk", "?", str(getattr(opt, "atype", "")))


def atk_fp_of_choice(choice) -> tuple:
    """把 `declare_attack` 的返回值 `(attacker, atype)` 转成指纹。"""
    if choice is None:
        return ("noatk",)
    try:
        ci, atype = choice
        return ("atk", str(getattr(getattr(ci, "card", None), "card_id", "")),
                str(atype))
    except Exception:
        return ("noatk",)


def _vec(p) -> list:
    return list(resource_snapshot(p)[:12])


def _gaincost(before, after) -> Tuple[dict, dict]:
    gains, costs = {}, {}
    m = {R.CLOCK: 0, R.LEVEL: 1, R.HAND: 6, R.STOCK: 7, R.DECK: 8}
    for key, i in m.items():
        d = after[i] - before[i]
        if d > 0:
            gains[key] = gains.get(key, 0.0) + d
        elif d < 0:
            costs[key] = costs.get(key, 0.0) + (-d)
    dv = (after[2] + after[3] + after[4] / 2500.0) - (before[2] + before[3] + before[4] / 2500.0)
    if dv > 0:
        gains[R.FIELD] = gains.get(R.FIELD, 0.0) + dv
    elif dv < 0:
        costs[R.FIELD] = costs.get(R.FIELD, 0.0) + (-dv)
    return gains, costs


def turn_value(before, after, view, view0=None) -> float:
    """当回合资源收益。`view0` 给定时加上「压缩率变化」一项。"""
    gains, costs = _gaincost(before, after)
    v = float(R.action_value(gains, costs, view, is_conversion=True))
    if view0 is not None:
        v += R.compression_value(view) - R.compression_value(view0)
    return v


def _front_at_main_end(p) -> int:
    return sum(1 for pos in CENTER_STAGE if p.stage.get(pos) is not None)


# ---------------------------------------------------------------- 单次重跑
class _PathAI(AIController):
    """从回合开头重跑：前若干步按 `prefix` 强制重放，再强制 `want`（可空），其余启发式。

    记录：强制重放后的**后续主阶段动作指纹**（= 新计划）。
    """

    def __init__(self, game, player, prefix: List[tuple], clock_want,
                 climax_want=None, atk_want=None, want_set: bool = True):
        super().__init__(game, player)
        self._prefix = list(prefix or [])
        self._clock_want = clock_want
        self._climax_want = climax_want
        self._atk_want = atk_want
        self._atk_used = False
        self._want_set = want_set
        self._i = 0
        self.record: List[tuple] = []
        self.front_main = 0
        self.vec_before_climax = None   # 用于分解「高潮 + 联动」的资源贡献
        self.atk_record: List[tuple] = []   # 攻击序列（= 计划里的攻击路径）

    # 攻击阶段：第一次攻击可按 `atk_want` 强制，其余记录启发式的选择
    def declare_attack(self, game, player):
        if not self._atk_used:
            self._atk_used = True
            if self._atk_want == ("noatk",):
                self.atk_record.append(("noatk",))
                return None
            if self._atk_want is not None:
                for opt in legal.enumerate_attack(game, player):
                    if atk_fingerprint(player, opt) == self._atk_want:
                        c = (player.stage.get(opt.pos), opt.atype)
                        self.atk_record.append(atk_fp_of_choice(c))
                        return c
        c = super().declare_attack(game, player)
        self.atk_record.append(atk_fp_of_choice(c))
        return c

    # 高潮阶段：按 `climax_want` 放置（None ⇒ 不开潮）
    def do_climax_phase(self, game, player):
        self.vec_before_climax = _vec(player)
        cs = climax_candidates(player)
        w = self._climax_want
        if w is None or not (0 <= w < len(cs)):
            return                      # 不开潮（可能与启发式选择不同，这正是规划的意义）
        play_climax(game, player, cs[w], self)

    # 时计决策：按 `clock_want` 重放（None ⇒ 不上时钟；i ⇒ 上 hand[i]）
    def decide_clock(self, game, player):
        return self._clock_want is not None

    def choose_clock_card(self, game, player):
        if self._clock_want is None:
            return None
        try:
            return player.hand[self._clock_want]
        except Exception:
            return None

    def _resolve(self, fp):
        """返回 `(engine_action, found)`。

        ⚠️ 不能用 `None` 兼表「没找到」：**结束主阶段**的引擎动作**就是 `None`**
        （`fingerprint(None) == ("end",)`），两者混淆会让路径的最后一步永远失配。
        """
        for a in legal.enumerate_main(self.game, self.player):
            eng = to_engine(self.player, a)
            if fingerprint(eng) == fp:
                return eng, True
        return None, False

    def _pick_main_action(self):
        j = self._i
        self._i += 1
        if j < len(self._prefix):
            eng, ok = self._resolve(self._prefix[j])
            if ok:
                return eng
            # 前缀失配（理论上不该发生）⇒ 落回启发式并停止记录
            self._prefix = self._prefix[:j]
            return super()._pick_main_action()
        a = super()._pick_main_action()
        eng = None
        try:
            eng = a
        except Exception:
            eng = None
        self.record.append(fingerprint(eng))
        return a


def simulate_turn(g0, me, prefix: List[tuple], clock_want, climax_want=None,
                  atk_want=None, want_set: bool = True):
    """从回合开头快照重跑一整回合。

    返回 `(收益, 终局资源向量, 后续主阶段指纹, 主阶段末前排,
    高潮阶段前资源向量, 高潮档位, 攻击指纹序列)`。
    """
    g2 = clone_game(g0)
    g2.controller_p1 = AIController(g2, g2.players[0])
    g2.controller_p2 = AIController(g2, g2.players[1])
    m2 = g2.players[0] if g2.players[0].name == me.name else g2.players[1]
    ai = _PathAI(g2, m2, prefix, clock_want, climax_want, atk_want, want_set)
    g2._current_controller = ai
    if g2.turn_player is g2.players[0]:
        g2.controller_p1 = ai
    else:
        g2.controller_p2 = ai
    before = _vec(m2)
    try:
        play_turn(g2, ai)
    except Exception:
        return None, None, None, 0, None, None, None
    after = _vec(m2)
    v = turn_value(before, after, GameView(g2, m2), GameView(g0, m2))
    return (v, after, ai.record, _front_at_main_end(m2),
            ai.vec_before_climax, ai._climax_want, ai.atk_record)


# ---------------------------------------------------------------- 规划层控制器
class PlanLayerAI(AIController):
    """预测目标 → 按路径执行 → 失配则用已执行前缀重算。"""

    def __init__(self, game, player, difficulty: float = 1.0, verbose: bool = False):
        super().__init__(game, player, difficulty)
        self.g0 = None                 # 回合开头快照（外部每回合设置）
        self.plan = None               # {"clock": want, "v": .., "target": vec, "main": [fp]}
        self._clock_want = None        # 本回合已决定的时计决策（主阶段重算时固定重放它）
        self._climax_want = None       # 本回合已决定的高潮卡档位（None = 不开潮）
        self._atk_i = 0                # 攻击路径指针
        # 底潮闸门：压缩率 ≥ DEEP_CLIMAX 且打不死对方时不出击（用户 2026-09 选 B）
        self.deep_climax_hold = True
        self.atk_done = []             # 实际执行的攻击（与计划对比用）
        self.executed: List[tuple] = []  # 本回合已执行的主阶段指纹
        self.stats = {"predict": 0, "follow": 0, "replan": 0, "fallback": 0, "fail": 0}
        self.verbose = verbose

    # ---------------- 预测 ----------------
    def replan(self, game, player, at_clock: bool) -> bool:
        """用「已执行前缀」重算剩余。

        `at_clock=True`（抽卡后、时计前）：枚举时计候选；
        `at_clock=False`（主阶段中途）：固定重放已做的时计决策，只在主阶段重新规划。
        """
        if self.g0 is None:
            return False
        prefix = list(self.executed)
        if at_clock:
            clock_cands = [None] + list(range(len(player.hand)))
        else:
            clock_cands = [self._clock_want]
        # 高潮卡也进搜索空间：开哪张潮决定了攻击阶段的**联动效果**（检索/回收/抽牌/加费），
        # 不开潮等于主动放弃这部分资源 ⇒ 必须与时计一起联合决定。
        cx_cands = [None] + list(range(len(climax_candidates(player))))
        best = None
        for w in clock_cands:
            for xw in cx_cands:
                v, after, rec, front, vbc, xused, atk = simulate_turn(
                    self.g0, player, prefix, w, xw)
                if v is None:
                    continue
                key = (front, v)
                if best is None or key > best["key"]:
                    best = {"key": key, "clock": w, "climax": xw, "v": v,
                            "target": after, "main": list(rec or []),
                            "front": front, "vec_before_climax": vbc,
                            "atk": list(atk or [])}
        if best is None:
            return False
        self.plan = best
        self.stats["predict"] += 1
        return True

    # ---------------- 时计决策 ----------------
    def decide_clock(self, game, player) -> bool:
        self.executed = []             # 新回合：清空已执行前缀
        self._atk_i = 0
        self.atk_done = []
        if self.g0 is None or not self.replan(game, player, True):
            return super().decide_clock(game, player)
        w = self.plan["clock"]
        if self.verbose:
            print("[plan] 目标收益 %+.3f｜主阶段末前排 %d｜路径 %d 步"
                  % (self.plan["v"], self.plan["front"], len(self.plan["main"])))
        self._clock_want = w
        self._climax_want = self.plan.get("climax")
        return w is not None

    # ---------------- 高潮阶段：按计划放置 ----------------
    def do_climax_phase(self, game, player):
        cs = climax_candidates(player)
        w = self._climax_want
        if w is None or not (0 <= w < len(cs)):
            return
        play_climax(game, player, cs[w], self)

    def choose_clock_card(self, game, player):
        w = getattr(self, "_clock_want", None)
        if w is None:
            return super().choose_clock_card(game, player)
        try:
            return player.hand[w]
        except Exception:
            return super().choose_clock_card(game, player)

    # ---------------- 攻击阶段 ----------------
    def _deep_climax_hold(self, game, player) -> bool:
        """底潮且打不死 ⇒ 不出击，保留卡组换下回合的稳定取消。"""
        try:
            v = GameView(game, player)
            if float(v.compression(True)) < DEEP_CLIMAX:
                return False
            if int(getattr(v, "opp_level", 0) or 0) < 3:
                return True         # 对方未到 3 级：时计到 7 只是升级 ⇒ 打不死 ⇒ 保留
            souls = 0
            for pos in CENTER_STAGE:
                ci = player.stage.get(pos)
                if ci is not None and getattr(ci, "state", "") == "stand":
                    souls += int(getattr(ci, "soul", 0) or 0)
            need = 7 - int(getattr(v, "opp_clock_count", 0) or 0)
            return souls < need
        except Exception:
            return False

    def _ret_atk(self, c):
        """记录实际攻击选择并返回。"""
        try:
            self.atk_done.append(atk_fp_of_choice(c))
        except Exception:
            pass
        return c

    def declare_attack(self, game, player):
        # 底潮闸门优先于一切：打不死就别动卡组（跨回合价值，收益项表达不了）
        if getattr(self, "deep_climax_hold", False) and self._atk_i == 0 \
                and self._deep_climax_hold(game, player):
            self._atk_i += 1
            self.stats["deep_hold"] = self.stats.get("deep_hold", 0) + 1
            return self._ret_atk(None)
        # 第一次攻击：枚举全部选项重新决策。
        # 必要性：我方正面攻击赢了战斗后，对方 OnReversed 可能把我方攻击者移走，
        # 白丢一个场上角色。`v` 已含这笔损失，所以搜索能算出这一拳亏不亏。
        if self._atk_i == 0 and self.g0 is not None and self.plan:
            try:
                opts = [atk_fingerprint(player, o)
                        for o in legal.enumerate_attack(game, player)]
                opts.append(("noatk",))
                best = None
                for fp in opts:
                    out = simulate_turn(self.g0, player, list(self.executed),
                                        self._clock_want, self._climax_want, fp)
                    v, _after, _rec, front, _vbc, _xu, atk = out
                    if v is None:
                        continue
                    key = (front, v)
                    if best is None or key > best["key"]:
                        best = {"key": key, "atk": list(atk or [])}
                if best is not None and best["atk"]:
                    self.plan["atk"] = best["atk"]
                    self.stats["atk_plan"] = self.stats.get("atk_plan", 0) + 1
            except Exception:
                pass
        path = (self.plan or {}).get("atk") or []
        k = self._atk_i
        if k < len(path):
            want = path[k]
            if want == ("noatk",):
                self._atk_i += 1
                return self._ret_atk(None)
            for opt in legal.enumerate_attack(game, player):
                if atk_fingerprint(player, opt) == want:
                    self._atk_i += 1
                    self.stats["atk_follow"] = self.stats.get("atk_follow", 0) + 1
                    return self._ret_atk((player.stage.get(opt.pos), opt.atype))
        self._atk_i += 1
        return self._ret_atk(super().declare_attack(game, player))

    # ---------------- 主阶段：按路径执行 ----------------
    def _pick_main_action(self):
        if self.plan:
            fp_list = self.plan.get("main") or []
            k = len(self.executed)
            if k < len(fp_list):
                want = fp_list[k]
                for a in legal.enumerate_main(self.game, self.player):
                    eng = to_engine(self.player, a)
                    if fingerprint(eng) == want:
                        self.executed.append(want)
                        self.stats["follow"] += 1
                        return eng
                # 路径失配 ⇒ 滚动重算（用已执行前缀）
                self.stats["replan"] += 1
                if len(MISS) < 8:
                    try:
                        cur = []
                        for a in legal.enumerate_main(self.game, self.player):
                            eng2 = to_engine(self.player, a)
                            cur.append(fingerprint(eng2))
                        MISS.append({"k": k, "want": want, "cands": cur[:8],
                                     "path_len": len(fp_list),
                                     "executed": list(self.executed)})
                    except Exception:
                        pass
                if self.replan(self.game, self.player, False):
                    fp_list = self.plan.get("main") or []
                    if k < len(fp_list):
                        want = fp_list[k]
                        for a in legal.enumerate_main(self.game, self.player):
                            eng = to_engine(self.player, a)
                            if fingerprint(eng) == want:
                                self.executed.append(want)
                                self.stats["follow"] += 1
                                return eng
                self.stats["fallback"] += 1
        # 没有计划 / 重算失败 ⇒ 启发式，并把它记进已执行（供后续重算重放）
        eng = super()._pick_main_action()
        self.executed.append(fingerprint(eng))
        return eng
