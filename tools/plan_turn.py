# -*- coding: utf-8 -*-
"""预测「本回合能达到的最大收益场面」，并反推出达成路径。

用户的思路（2026-09）：**让 AI 给出预测的最大收益场面**（每次执行操作获得新信息都可能
变化），并**反推出怎样能达到这个场面**。

这与此前所有尝试有本质区别：之前是"给每个候选打一个分数"（标签来自重跑一回合的净资源
变化，实测其方差 93% 来自决策管不到的路径分岔 —— 极差 16.0，可优化仅 1.07）；
现在是**先算目标、再反推路径** —— 目标是从当前局面**算出来的**，不是学出来的。

机制（复用已验证的口径）：
  * 采样点默认取用户指正的「抽卡后、时计前」（`battle._clock_phase` 开头）；
  * 主循环在 `play_turn` **之前**存快照 `g0`（阶段完整未开始）；
  * 对每个候选（不上时钟 / 上第 i 张）：从 `g0` 重跑**一整回合**，
    用 `_PlanAI` 强制该时计决策、记录随后的**全部决策**作为"路径"；
  * 回合结束时读资源向量 ⇒ `resources.action_value` 得到该候选的当回合收益；
  * 取最大者 ⇒ **目标场面 + 达成路径**；同时给出启发式实际路径作对照。

**滚动**：`--roll N` 会在真实对局中连续做 N 次「预测 → 执行第一步 → 重新预测」，
用来展示"执行操作获得新信息后目标如何变化"。

全程只模拟一回合，不打终局、不算胜负。
用法：
  python tools/plan_turn.py --games 1 --turn 2
  python tools/plan_turn.py --games 1 --turn 2 --roll 3
"""
import argparse
import io
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

import selfplay as SP                                            # noqa: E402
import ws.ai as AI                                               # noqa: E402
import ws.battle as B                                            # noqa: E402
import ws.resources as R                                         # noqa: E402
from ws.battle import play_turn                                  # noqa: E402
from ws.game import CENTER_STAGE, Game, PlayerState              # noqa: E402
from ws.game_view import GameView                                # noqa: E402
from ws.simulate import clone_game, resource_snapshot            # noqa: E402

MAX_ROUNDS = 150
_S = {"on": False, "front_main": 0}
_ORIG_CLOCK = B._clock_phase
_ORIG_ATK = B._attack_phase
RES_LABELS = ("时计", "等级", "前场", "后场", "力量", "站立", "手牌", "费用",
              "卡组", "休息室", "指示物", "高潮区")


def _patched_attack_phase(game, p, controller):
    """攻击阶段开始那一刻 = 主阶段刚结束 ⇒ 这里的前排人数才是「站满」的口径。

    （回合**结束**时的前排会因为战斗减员，两者相差很大。）
    """
    # 无条件记录：重跑期间 _S["on"] 为 False，而这里正是唯一能取到该口径的时刻
    _S["front_main"] = sum(1 for pos in CENTER_STAGE
                           if p.stage.get(pos) is not None)
    return _ORIG_ATK(game, p, controller)


B._attack_phase = _patched_attack_phase


def _stage_str(p) -> str:
    """场上的角色（槽位 + 卡名 + 站立/横置）。"""
    out = []
    for pos in range(5):
        ci = (getattr(p, "stage", {}) or {}).get(pos)
        if ci is not None:
            out.append("%s%d《%s》%s"
                       % ("前" if pos < 3 else "后", pos,
                          getattr(ci.card, "name", "?"),
                          "站" if getattr(ci, "state", "") == "stand" else "横"))
    return "｜".join(out) if out else "（空场）"


def _stage_ids(p) -> list:
    """场地身份（槽位 + 卡名，**不含站/横**：姿态变化不该被当成换人）。"""
    out = []
    for pos in range(5):
        ci = (getattr(p, "stage", {}) or {}).get(pos)
        if ci is not None:
            out.append("%s%d《%s》" % ("前" if pos < 3 else "后", pos,
                                      getattr(ci.card, "name", "?")))
    return out


_KEY = ("[出场]", "[移动]", "[效果]", "[战斗]", "[触发检查]", "[攻击]",
        "[伤害]", "[退场]", "[触发]", "[询问]", "→ 已执行")


def _summarize(lines, limit=12) -> list:
    """从一步的日志切片里挑关键事件行（返回列表，逐条显示，不合并截断）。"""
    out = []
    for ln in lines or []:
        t = str(ln).strip()
        if any(k in t for k in _KEY):
            out.append(t)
        if len(out) >= limit:
            break
    return out


def _stage_diff(a, b) -> str:
    """相邻两步的场地差分：谁上场、谁离场。"""
    sa, sb = set(a or []), set(b or [])
    out = ["上场 " + x for x in sorted(sb - sa)] + ["离场 " + x for x in sorted(sa - sb)]
    return "；".join(out)


def _hand_str(p) -> str:
    return "｜".join("《%s》" % getattr(ci.card, "name", "?")
                      for ci in (getattr(p, "hand", []) or [])) or "（无）"


# 触发图标效果 hook：累计「图标效果」产生的资源变化（这部分不可预测，要扣除）
_LOG = []
_CAPTURE = [False]
_WANT_LOG = [False]


def _log_sink(m):
    if _CAPTURE[0]:
        _LOG.append(str(m))


_ERR = [0]
# 图标效果的资源影响（按图标类型记账，见模块文档）
_TRIG_GAIN = {
    "treasure": {R.HAND: 1.0},
    "bag": {R.STOCK: 1.0},
    "draw": {R.HAND: 1.0, R.DECK: -1.0},
    "gate": {R.HAND: 1.0},
    "book": {R.HAND: 1.0},
    "choice": {R.HAND: 1.0},
}
_TI = {"on": False, "n": 0, "icons": {}}
_ORIG_TI = B._apply_trigger_icon


def _patched_apply_trigger_icon(game, p, attacker, icon, *rest):
    """只**记录图标类型**：效果的实际结算分散在 `_trigger_check` 里，快照抓不到。"""
    r = _ORIG_TI(game, p, attacker, icon, *rest)
    if _TI["on"]:
        _TI["n"] += 1
        k = str(icon).lower()
        _TI["icons"][k] = _TI["icons"].get(k, 0) + 1
    return r


B._apply_trigger_icon = _patched_apply_trigger_icon


def _patched_clock_phase(game, p, controller):
    if _S["on"] and isinstance(controller, PlanAI) and controller.pause_before:
        controller.pending = True
        controller.pause_before = False
    return _ORIG_CLOCK(game, p, controller)


B._clock_phase = _patched_clock_phase


def _describe(player, act) -> str:
    """把主阶段动作元组转成可读文本。"""
    if act is None:
        return "结束主阶段"
    try:
        k = act[0]
        if k == "char":
            return "登场《%s》→ 前排 %s" % (getattr(act[1].card, "name", "?"), act[2])
        if k == "event":
            return "使用事件《%s》" % getattr(act[1].card, "name", "?")
        if k == "act":
            nm = getattr(getattr(act[1], "card", None), "name", "?")
            return "发动《%s》的起动能力 #%s" % (nm, act[2])
        if k == "move":
            return "移动 %s → %s" % (act[1], act[2])
    except Exception:
        pass
    return str(act)


class PlanAI(AI.AIController):
    """强制时计决策 + 记录全部决策（产出"达成路径"）。"""

    def __init__(self, game, player, want):
        super().__init__(game, player)
        self._want = want
        self.path = []
        self.snaps = []          # [(标签, 资源向量)]，用于逐步对账

    def _snap_step(self, label):
        try:
            self.snaps.append((label, _snap(self.player),
                               _stage_ids(self.player), len(_LOG)))
        except Exception:
            pass

    def decide_clock(self, game, player):
        if self._want == "heur":
            return super().decide_clock(game, player)
        return self._want is not None

    def choose_clock_card(self, game, player):
        if self._want == "heur":
            ci = super().choose_clock_card(game, player)
            self.path.append("时计：%s" % ((
                "《%s》（启发式选择）" % getattr(getattr(ci, "card", None),
                                              "name", "?")) if ci else "不上时钟"))
            return ci
        if self._want is None:
            self.path.append("时计：不上时钟")
            self._snap_step("①回合起点（时计选择：不上）")
            return None
        try:
            ci = player.hand[self._want]
        except Exception:
            return None
        self.path.append("时计：《%s》(%s %s级) 放入时计区（抽 2 张）"
                         % (getattr(ci.card, "name", "?"),
                            getattr(ci.card, "color", "") or "无",
                            getattr(ci.card, "level", 0)))
        self._snap_step("①回合起点（时计选择：上《%s》）"
                        % getattr(ci.card, "name", "?")[:12])
        return ci

    def _pick_main_action(self):
        a = super()._pick_main_action()
        self.path.append("主阶段：" + _describe(self.player, a))
        self._snap_step("②动作执行前：" + _describe(self.player, a)[:16])
        return a

    def do_climax_phase(self, game, player):
        n0 = len(getattr(player, "climaxarea", []) or [])
        super().do_climax_phase(game, player)
        n1 = len(getattr(player, "climaxarea", []) or [])
        self._snap_step("③高潮决策前（实际%s）" % ("开潮" if n1 > n0 else "不开潮"))

    def declare_attack(self, game, player):
        # 宣言之前取：此时上一次攻击已结算完，可看到它的累计效果
        n = len([x for x in self.snaps if x[0].startswith("④")]) + 1
        self._snap_step("④第%d次攻击宣言前" % n)
        c = super().declare_attack(game, player)
        # 宣言前还不知道打谁 ⇒ 拿到返回值后回填攻击者
        try:
            lab, vec, ids, lpos = self.snaps[-1]
            if c is None:
                extra = "（不出击）"
            else:
                extra = "（攻击者《%s》→ %s）" % (getattr(c[0].card, "name", "?"), c[1])
            self.snaps[-1] = (lab + extra, vec, ids, lpos)
        except Exception:
            pass
        if c is None:
            self.path.append("攻击：不出击")
        else:
            self.path.append("攻击：《%s》→ %s"
                             % (getattr(c[0].card, "name", "?"), c[1]))
        return c

    def use_counter(self, game, player, attacker, defender):
        r = super().use_counter(game, player, attacker, defender)
        self.path.append("反击：%s" % ("使用" if r else "不用"))
        return r


# 供时钟 hook 使用
PlanAI.pause_before = False
PlanAI.pending = False


def _snap(p):
    return list(resource_snapshot(p)[:12])


def _turn_value(before, after, view, view0=None) -> float:
    """当回合资源收益（与 `ws.resources.action_value` 同一口径）。

    `view0` 给定时加上「压缩率变化」一项 —— 卡组张数不计为资源后，
    卡组的好坏由 CX 密度体现。
    """
    gains, costs = {}, {}
    m = {"时计": R.CLOCK, "等级": R.LEVEL, "手牌": R.HAND,
         "费用": R.STOCK, "卡组": R.DECK}
    for i, lab in enumerate(RES_LABELS):
        if lab not in m:
            continue
        d = after[i] - before[i]
        if d > 0:
            gains[m[lab]] = gains.get(m[lab], 0.0) + d
        elif d < 0:
            costs[m[lab]] = costs.get(m[lab], 0.0) + (-d)
    dv = (after[2] + after[3] + after[4] / 2500.0) - (before[2] + before[3]
                                                     + before[4] / 2500.0)
    if dv > 0:
        gains[R.FIELD] = gains.get(R.FIELD, 0.0) + dv
    elif dv < 0:
        costs[R.FIELD] = costs.get(R.FIELD, 0.0) + (-dv)
    v = float(R.action_value(gains, costs, view, is_conversion=True))
    if view0 is not None:
        v += R.compression_value(view) - R.compression_value(view0)
    return v


def _fmt(vec) -> str:
    return "｜".join("%s %g" % (RES_LABELS[i], vec[i]) for i in range(min(9, len(vec))))


def _run(g0, me, want, capture=False):
    """从回合开头快照重跑一整回合。`capture=True` 时收集引擎日志。"""
    _LOG.clear()          # 始终收集：对账单要靠日志切片做事件摘要
    _CAPTURE[0] = True
    if capture:
        pass
    _S["on"] = False
    try:
        g2 = clone_game(g0)
        g2.controller_p1 = AI.AIController(g2, g2.players[0])
        g2.controller_p2 = AI.AIController(g2, g2.players[1])
        m2 = g2.players[0] if g2.players[0].name == me.name else g2.players[1]
        ai = PlanAI(g2, m2, want)
        g2._current_controller = ai
        if g2.turn_player is g2.players[0]:
            g2.controller_p1 = ai
        else:
            g2.controller_p2 = ai
        _S["front_main"] = 0        # 主阶段结束/攻击阶段开始那一刻的前排人数
        before = _snap(m2)
        st0 = _stage_str(m2)
        _TI["on"], _TI["n"], _TI["icons"] = True, 0, {}
        try:
            play_turn(g2, ai)
        except Exception as e:
            _TI["on"] = False
            if _ERR[0] < 3:      # 打印前几次，避免刷屏
                _ERR[0] += 1
                import traceback
                print("[重跑异常] %s: %s" % (type(e).__name__, e))
                traceback.print_exc()
            return (None, None, None, ["（重跑异常：%s）" % e], 0, [],
                    "", "", 0.0, {})
        _TI["on"] = False
        after = _snap(m2)
        v = _turn_value(before, after, GameView(g2, m2), GameView(g0, m2))
        # 扣掉「图标效果」的收益：翻到什么不可预测，不能算进目标
        v_trig = 0.0
        for k, cnt in (_TI["icons"] or {}).items():
            eff = _TRIG_GAIN.get(k)
            if not eff:
                continue
            gains = {kk: vv * cnt for kk, vv in eff.items() if vv > 0}
            costs = {kk: (-vv) * cnt for kk, vv in eff.items() if vv < 0}
            v_trig += float(R.action_value(gains, costs, GameView(g2, m2),
                                          is_conversion=False))
        v_pred = v - v_trig
        return (v_pred, v, after, ai.path, _S["front_main"],
                list(ai.snaps or []), st0, _stage_str(m2), v_trig,
                dict(_TI["icons"] or {}))
    finally:
        _S["on"] = True
        _CAPTURE[0] = False


def _predict(g0, me, hand_names):
    cands = [None] + list(range(len(hand_names)))
    res = []
    for w in cands:
        v, vt, after, path, front, snaps, st0, st1, vtr, iconc = _run(g0, me, w)
        if v is None:
            continue
        res.append({"w": w, "v": v, "v_total": vt, "v_trig": vtr, "after": after,
                    "path": path, "front": front, "snaps": snaps,
                    "stage0": st0, "stage1": st1, "icons": iconc})
    hv, hvt, hafter, hpath, hfront, _hs, _h0, _h1, _htr, _hic = _run(g0, me, "heur")
    heur = None if hv is None else {"v": hv, "v_total": hvt, "after": hafter,
                                    "path": hpath, "front": hfront}
    if not res:
        return None, [], heur
    best = max(res, key=lambda r: (r["front"], r["v"]))
    return best, res, heur


def _new_game(cfg, gid, first):
    rng = random.Random((int(cfg["seed"]) * 1000003 + int(gid) * 7919) & 0x7FFFFFFF)
    g = Game(PlayerState("A", list(SP._CTX["deck_a"])), PlayerState("B", list(SP._CTX["deck_b"])),
             first_player=first, log=_log_sink,
             rng=random.Random(rng.getrandbits(30)))
    g.shuffle(g.players[0])
    g.shuffle(g.players[1])
    for pl in g.players:
        g.draw(pl, 5)
    return g


class Sampler(AI.AIController):
    """在「抽卡后、时计前」做预测（不改变对局行为，控制器仍是启发式）。"""

    def __init__(self, game, player, turn, roll, out):
        super().__init__(game, player)
        self.turn = turn
        self.roll = roll
        self.out = out
        self.g0 = None
        self.done = 0

    def predict_now(self, game, p):
        names = [getattr(ci.card, "name", "?") for ci in p.hand]
        best, allres, heur = _predict(self.g0, p, names)
        log = []
        if _WANT_LOG[0] and best is not None:
            _run(self.g0, p, best["w"], capture=True)   # 再跑一次，专为收日志
            log = list(_LOG)
        self.out.append({"turn": int(game.turn_count), "hand": names,
                         "hand_str": "｜".join("《%s》" % n for n in names),
                         "all": allres, "best": best, "heur": heur,
                         "g0": self.g0, "log": log})

    def decide_clock(self, game, player):
        t = int(getattr(game, "turn_count", 0))
        if self.turn <= t < self.turn + self.roll:
            self.predict_now(game, player)
        return super().decide_clock(game, player)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", type=int, default=1)
    ap.add_argument("--turn", type=int, default=2)
    ap.add_argument("--roll", type=int, default=1,
                    help="连续预测几次（演示「执行后重新预测」）")
    ap.add_argument("--seed", type=int, default=20260910)
    ap.add_argument("--top", type=int, default=4)
    ap.add_argument("--log", action="store_true", help="打印最优候选的引擎日志")
    a = ap.parse_args()

    class _A:
        pass

    c = _A()
    c.a = c.b = "ai"
    c.data, c.deck, c.a_deck, c.b_deck = "csm", "", "", ""
    c.seed, c.max_rounds = a.seed, MAX_ROUNDS
    c.balanced_start, c.record_rate, c.record_side = True, 1.0, "both"
    cfg = SP._build_cfg(c)
    SP._init_worker(cfg)
    R.clock_as_cost(True)          # 时计 = 代价口径
    R.deck_as_compression(True)    # 卡组：取消张数计分，改按 CX 压缩率
    _WANT_LOG[0] = bool(a.log)
    _S["on"] = True

    print("=== 预测「本回合最大收益场面」并反推路径（只模拟一回合）===")
    print("采样点：抽卡后、时计前｜每候选从回合开头重跑一整回合\n")
    out = []
    for gid in range(a.games):
        first = gid % 2
        g = _new_game(cfg, gid, first)
        ai1 = Sampler(g, g.players[0], a.turn, a.roll, out)
        ai2 = Sampler(g, g.players[1], a.turn, a.roll, out)
        g.controller_p1, g.controller_p2 = ai1, ai2
        guard = 0
        while not g.game_over() and guard < MAX_ROUNDS:
            guard += 1
            cur = g.players[0] if g.turn_player is g.players[0] else g.players[1]
            ctrl = ai1 if cur is g.players[0] else ai2
            ctrl.g0 = clone_game(g)
            g._current_controller = ctrl
            play_turn(g, ctrl)

    if not out:
        print("没有采到预测点（第 %d 回合可能没到）" % a.turn)
        return 1
    for k, o in enumerate(out, 1):
        print("─" * 74)
        print("【预测 %d】第 %d 回合｜手牌 %d 张" % (k, o["turn"], len(o["hand"])))
        best = o["best"]
        if best is None:
            print("  无有效候选")
            continue
        start = best["after"]      # 仅用于展示，下面用相对量
        print("  候选评估（按 主阶段结束前排人数 → 当回合资源收益 取优）：")
        for r in sorted(o["all"], key=lambda r: -(r["v"]))[: a.top]:
            w = r["w"]
            tag = "不上时钟" if w is None else "上《%s》" % o["hand"][w]
            mark = "  ← 最优" if r is best else ""
            print("    %-30s 预测收益 %+7.3f（含触发 %+.3f → 总 %+7.3f）｜末前排 %d%s"
                  % (tag, r["v"], r["v_trig"], r["v_total"], r["front"], mark))
        print("\n  ▸ 起点场面：%s" % best.get("stage0", "?"))
        print("  ▸ 起点手牌：%s" % o.get("hand_str", ""))
        print("\n  ▸ 目标场面（回合结束时场上）：%s" % best.get("stage1", "?"))
        print("  ▸ 目标资源（回合结束）：")
        print("      " + _fmt(best["after"]))
        print("  ▸ 预测收益 %+.3f  =  总收益 %+.3f  −  触发图标 %+.3f"
              % (best["v"], best["v_total"], best["v_trig"]))
        _ic = best.get("icons") or {}
        print("     （最优候选那次重跑：「触发图标效果」被应用 %d 次；图标分布 %s）"
              % (sum(_ic.values()),
                 "｜".join("%s:%d" % (k, v) for k, v in sorted(_ic.items())) or "无"))
        hb = o.get("heur")
        if hb:
            print("\n  ▸ 对照：启发式实际打法")
            print("      收益 %+.3f｜主阶段末前排 %d｜与最优差距 %+.3f"
                  % (hb["v"], hb["front"], best["v"] - hb["v"]))
        print("\n  ▸ 逐步对账单【口径：每行是「该步开始前」的状态，相邻两行之差 = 该步产生的资源变化】")
        sl = best.get("snaps") or []
        if sl:
            print("      %-30s %4s %4s %4s %4s %4s %4s  %s"
                  % ("步骤", "手牌", "费用", "时钟", "等级", "前场", "卡组", "场面变化"))
            prev_ids, prev_lp = None, 0
            for idx, item in enumerate(sl):
                lab, v, ids, lp = item
                end = sl[idx + 1][3] if idx + 1 < len(sl) else len(_LOG)
                diff = _stage_diff(prev_ids, ids) if prev_ids is not None else ""
                print("      %-30s %4g %4g %4g %4g %4g %4g  %s"
                      % (lab[:28], v[6], v[7], v[0], v[1], v[2] + v[3], v[8], diff))
                for nl in _summarize(_LOG[prev_lp:end]):
                    print("      %-30s   ↳ %s" % ("", nl))
                prev_ids, prev_lp = ids, end
            print("      %-24s %5g %5g %5g %5g %5g %5g"
                  % ("回合结束", best["after"][6], best["after"][7],
                     best["after"][0], best["after"][1],
                     best["after"][2] + best["after"][3], best["after"][8]))
        if a.log and o.get("log"):
            print("\n  ▸ 引擎日志（最优候选那次重跑，共 %d 条）：" % len(o["log"]))
            for line in o["log"]:
                print("      " + line)
        print("\n  ▸ 反推的达成路径（最优）：")
        for i, s in enumerate(best["path"], 1):
            print("      %2d. %s" % (i, s))
        if hb:
            print("\n  ▸ 启发式路径（对照）：")
            for i, s in enumerate(hb["path"], 1):
                print("      %2d. %s" % (i, s))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
