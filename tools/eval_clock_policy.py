# -*- coding: utf-8 -*-
"""评估时计决策策略（只模拟一回合，不打终局、不看胜负）。

口径与用户的方案一致：固定 seed ⇒ 消掉洗牌方差；以「当回合资源收益最大化」为评价标准；
只模拟一回合。本脚本**不调用任何终局 rollout、不计算胜负、不跑 A/B**。

在「抽卡后、时计前」的每个决策点上：
  * 候选 = 不上时钟 / 上第 i 张手牌；
  * 每个候选从回合开头的快照 `g0` 重跑**一整回合**（`_ForceClock` 强制该决策，
    之后由确定性启发式接管）⇒ 阶段完整、不重复领牌；
  * 得到该点的 `v*`（当回合资源收益最优），比较三种选择者：
      - `model` —— 线性打分器（`ws/ai_clock.py` 同款编码）
      - `heur`  —— 启发式实际选择
      - 随机基线（期望 gap）

另外专门做**颜色诊断**（用户 2026-09 强调「时计还有调整颜色的策略」）：
统计三方各自选中的牌里，有多少张能**新增颜色覆盖**（`unlock_n > 0` / `matches_need`），
以及该点的「颜色瓶颈」有多大。这直接回答"模型有没有学会调色"。

用法：
  python tools/eval_clock_policy.py --games 60 --model ws/clock_policy.json
"""
import argparse
import collections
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
from ws.ai_clock import _argmax, load_clock_model                # noqa: E402
from ws.battle import play_turn                                  # noqa: E402
from ws.clock_feats import (CLOCK_CAND_NAMES, CLOCK_GLOBAL_DIM,  # noqa: E402
                            clock_features)
from ws.game import CENTER_STAGE, Game, PlayerState              # noqa: E402
from ws.game_view import GameView                                # noqa: E402
from ws.simulate import clone_game, resource_snapshot            # noqa: E402

MAX_ROUNDS = 150
_S = {"on": False}
_ORIG_CLOCK = B._clock_phase
UNLOCK_I = CLOCK_CAND_NAMES.index("unlock_n")
NEED_I = CLOCK_CAND_NAMES.index("matches_need")
NEWCOL_I = CLOCK_CAND_NAMES.index("new_col_y")


def _patched_clock_phase(game, p, controller):
    if _S["on"] and isinstance(controller, ClockAI) \
            and int(getattr(game, "turn_count", 0)) in controller.turns:
        try:
            controller.sample(game, p)
        except Exception as e:
            print("  采样异常：%s: %s" % (type(e).__name__, e))
    return _ORIG_CLOCK(game, p, controller)


B._clock_phase = _patched_clock_phase


class _ForceClock(AI.AIController):
    def __init__(self, game, player, want):
        super().__init__(game, player)
        self._want = want

    def decide_clock(self, game, player):
        return self._want is not None

    def choose_clock_card(self, game, player):
        if self._want is None:
            return None
        try:
            return player.hand[self._want]
        except Exception:
            return None


class _HeurClock(AI.AIController):
    def __init__(self, game, player):
        super().__init__(game, player)
        self.decided = None
        self.picked_idx = None

    def decide_clock(self, game, player):
        r = super().decide_clock(game, player)
        self.decided = bool(r)
        return r

    def choose_clock_card(self, game, player):
        ci = super().choose_clock_card(game, player)
        try:
            self.picked_idx = (list(player.hand).index(ci) if ci is not None else None)
        except Exception:
            self.picked_idx = None
        return ci


def _snap(p):
    s = resource_snapshot(p)[:12]
    return {"clock": s[0], "level": s[1], "field": s[2] + s[3] + s[4] / 2500.0,
            "hand": s[6], "stock": s[7], "deck": s[8]}


def _gaincost(before, after):
    gains, costs = {}, {}
    m = {"clock": R.CLOCK, "level": R.LEVEL, "field": R.FIELD,
         "hand": R.HAND, "stock": R.STOCK, "deck": R.DECK}
    for k in before:
        v = after[k] - before[k]
        if v > 0:
            gains[m[k]] = gains.get(m[k], 0.0) + v
        elif v < 0:
            costs[m[k]] = costs.get(m[k], 0.0) + (-v)
    return gains, costs


def _turn_value(g0, me, want):
    _S["on"] = False
    try:
        g2 = clone_game(g0)
        g2.controller_p1 = AI.AIController(g2, g2.players[0])
        g2.controller_p2 = AI.AIController(g2, g2.players[1])
        m2 = g2.players[0] if g2.players[0].name == me.name else g2.players[1]
        fc = _HeurClock(g2, m2) if want == "heur" else _ForceClock(g2, m2, want)
        g2._current_controller = fc
        if g2.turn_player is g2.players[0]:
            g2.controller_p1 = fc
        else:
            g2.controller_p2 = fc
        before = _snap(m2)
        try:
            play_turn(g2, fc)
        except Exception:
            return None, None, None
        gains, costs = _gaincost(before, _snap(m2))
        v = float(R.action_value(gains, costs, GameView(g2, m2), is_conversion=True))
        front = sum(1 for pos in CENTER_STAGE if m2.stage[pos] is not None)
        pick = None
        if want == "heur":
            pick = (getattr(fc, "picked_idx", None)
                    if getattr(fc, "decided", False) else None)
        return v, front, pick
    finally:
        _S["on"] = True


class ClockAI(AI.AIController):
    def __init__(self, game, player, turns, sink, mw):
        super().__init__(game, player)
        self.turns = turns
        self.sink = sink
        self.mw = mw
        self.g0 = None

    def sample(self, game, p):
        hand = list(p.hand)
        cands = [None] + list(range(len(hand)))
        vals, fronts = [], []
        for w in cands:
            v, fr, _ = _turn_value(self.g0, p, w)
            if v is None:
                return
            vals.append(v)
            fronts.append(fr)
        vh, _fh, pick = _turn_value(self.g0, p, "heur")
        if vh is None:
            return
        hi = (pick + 1) if pick is not None else 0
        if self.mw is None:
            return
        try:
            X = clock_features(game, p, cands, pick)
        except Exception:
            return
        try:
            mi = _argmax(self.mw, X)
        except Exception:
            return
        best = max(range(len(vals)), key=lambda i: (fronts[i], vals[i]))
        row = {"turn": int(game.turn_count), "v": vals, "best": best,
               "mi": mi, "hi": hi, "n": len(vals)}
        row["best_unlock"] = X[best][CLOCK_GLOBAL_DIM + UNLOCK_I]
        row["model_unlock"] = X[mi][CLOCK_GLOBAL_DIM + UNLOCK_I]
        row["heur_unlock"] = X[hi][CLOCK_GLOBAL_DIM + UNLOCK_I]
        row["model_need"] = X[mi][CLOCK_GLOBAL_DIM + NEED_I]
        row["best_need"] = X[best][CLOCK_GLOBAL_DIM + NEED_I]
        row["model_newcol"] = X[mi][CLOCK_GLOBAL_DIM + NEWCOL_I]
        self.sink.append(row)


def _new_game(cfg, gid, first):
    rng = random.Random((int(cfg["seed"]) * 1000003 + int(gid) * 7919) & 0x7FFFFFFF)
    g = Game(PlayerState("A", list(SP._CTX["deck_a"])), PlayerState("B", list(SP._CTX["deck_b"])),
             first_player=first, log=lambda m: None,
             rng=random.Random(rng.getrandbits(30)))
    g.shuffle(g.players[0])
    g.shuffle(g.players[1])
    for pl in g.players:
        g.draw(pl, 5)
    return g


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", type=int, default=60)
    ap.add_argument("--turns", default="1,2,3,4,5")
    ap.add_argument("--model", default="ws/clock_policy.json")
    ap.add_argument("--seed", type=int, default=20260910)
    a = ap.parse_args()
    turns = set(int(x) for x in str(a.turns).split(",") if x.strip())

    class _A:
        pass

    c = _A()
    c.a = c.b = "ai"
    c.data, c.deck, c.a_deck, c.b_deck = "csm", "", "", ""
    c.seed, c.max_rounds = a.seed, MAX_ROUNDS
    c.balanced_start, c.record_rate, c.record_side = True, 1.0, "both"
    cfg = SP._build_cfg(c)
    SP._init_worker(cfg)
    R.clock_as_cost(True)
    R.deck_as_compression(True)    # 卡组：取消张数计分，改按 CX 压缩率
    _S["on"] = True

    mpath = a.model if os.path.isabs(a.model) else os.path.join(ROOT, a.model)
    mw = None
    if os.path.isfile(mpath):
        try:
            mw, mdim, meta = load_clock_model(mpath)
            print("模型 %s（dim=%d，val_acc=%s heur_acc=%s）"
                  % (a.model, mdim, meta.get("val_acc"), meta.get("heur_acc")))
        except Exception as e:
            print("模型载入失败：%s" % e)
    if mw is None:
        print("模型不存在或载入失败：%s（只做启发式 vs 最优的对照）" % a.model)

    sink = []
    print("=== 时计决策评估（只模拟一回合：不打终局、不算胜负）===")
    for gid in range(a.games):
        first = gid % 2
        try:
            g = _new_game(cfg, gid, first)
            ai1 = ClockAI(g, g.players[0], turns, sink, mw)
            ai2 = ClockAI(g, g.players[1], turns, sink, mw)
            g.controller_p1, g.controller_p2 = ai1, ai2
            guard = 0
            while not g.game_over() and guard < MAX_ROUNDS:
                guard += 1
                cur = g.players[0] if g.turn_player is g.players[0] else g.players[1]
                ctrl = ai1 if cur is g.players[0] else ai2
                ctrl.g0 = clone_game(g)
                g._current_controller = ctrl
                play_turn(g, ctrl)
        except Exception as e:
            print("  gid %d 异常：%s: %s" % (gid, type(e).__name__, e))
        if (gid + 1) % 20 == 0:
            print("  %d/%d 局，样本 %d" % (gid + 1, a.games, len(sink)), flush=True)

    if not sink:
        print("没有样本")
        return 1
    n = len(sink)
    print("\n决策点 %d" % n)
    hi_hit = sum(1 for x in sink if x["hi"] == x["best"])
    mi_hit = sum(1 for x in sink if x["mi"] == x["best"])
    g_h = sum(x["v"][x["best"]] - x["v"][x["hi"]] for x in sink) / n
    g_m = sum(x["v"][x["best"]] - x["v"][x["mi"]] for x in sink) / n
    g_r = sum(x["v"][x["best"]] - sum(x["v"]) / len(x["v"]) for x in sink) / n
    print("  命中（选中 == 该点当回合资源收益最优）：")
    print("    模型   %d/%d = **%.1f%%**" % (mi_hit, n, 100.0 * mi_hit / n))
    print("    启发式 %d/%d = %.1f%%" % (hi_hit, n, 100.0 * hi_hit / n))
    print("  平均差距（最优 − 实际，越小越好）：")
    print("    模型 %+.3f｜启发式 %+.3f｜随机 %+.3f" % (g_m, g_h, g_r))
    if g_m < g_h:
        print("  ⇒ 模型 gap 更小（优于启发式）")
    else:
        print("  ⇒ 模型 gap 不优于启发式")

    print("\n=== 颜色诊断（用户强调：时计还承担调色）===")
    su = sum(1 for x in sink if x["best_unlock"] > 0)
    mu = sum(1 for x in sink if x["model_unlock"] > 0)
    hu = sum(1 for x in sink if x["heur_unlock"] > 0)
    print("  最优候选能解锁颜色（unlock_n>0）的点：%d/%d = %.1f%%"
          % (su, n, 100.0 * su / n))
    print("  模型选中能解锁颜色的：%d = %.1f%%｜启发式：%d = %.1f%%"
          % (mu, 100.0 * mu / n, hu, 100.0 * hu / n))
    mn = sum(1 for x in sink if x["model_need"] > 0)
    bn = sum(1 for x in sink if x["best_need"] > 0)
    print("  模型选中「正是所缺颜色」的：%d = %.1f%%｜最优点是：%d = %.1f%%"
          % (mn, 100.0 * mn / n, bn, 100.0 * bn / n))
    print("  模型选中能**新增颜色覆盖**的：%d = %.1f%%"
          % (sum(1 for x in sink if x["model_newcol"] > 0), 
             100.0 * sum(1 for x in sink if x["model_newcol"] > 0) / n))
    tk = collections.Counter("不上" if x["best"] == 0 else "上牌" for x in sink)
    print("  最优类型：" + "｜".join("%s:%d" % (k, v) for k, v in tk.most_common()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
