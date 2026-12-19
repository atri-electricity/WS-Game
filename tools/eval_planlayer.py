# -*- coding: utf-8 -*-
"""评估规划层：预测准不准、执行有没有达到目标、相对纯启发式如何。

**判据说明（重要）**：不能用"gap 更小"证明规划层更好 —— 它按定义就是按
「主阶段结束前排人数 → 当回合资源收益」最优来选的，比 gap 是循环论证。
所以这里测三个干净的指标：

  1. **预测准确度** = 实际达到的收益 − 预测的目标收益（越接近 0 越好）；
  2. **相对基线** = 实际达到的收益 − 纯启发式从同一回合开头能达到的收益（正数=规划层更好）；
  3. **执行统计** = 路径跟随 / 滚动重算 / 兜底 的次数。

全程只模拟一回合、不打终局、不看胜负。
用法：python tools/eval_planlayer.py --games 40 --turns 2,3,4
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
import ws.resources as R                                         # noqa: E402
from ws.ai_planlayer import (MISS, PlanLayerAI, _gaincost, _vec,  # noqa: E402
                             turn_value)
from ws.battle import play_turn                                  # noqa: E402
from ws.game import Game, PlayerState                            # noqa: E402
from ws.game_view import GameView                                # noqa: E402
from ws.simulate import clone_game                               # noqa: E402

MAX_ROUNDS = 150


def _heur_value(g0, me):
    """从同一回合开头快照跑纯启发式，得到基线收益。"""
    g2 = clone_game(g0)
    g2.controller_p1 = AI.AIController(g2, g2.players[0])
    g2.controller_p2 = AI.AIController(g2, g2.players[1])
    m2 = g2.players[0] if g2.players[0].name == me.name else g2.players[1]
    ai = AI.AIController(g2, m2)
    g2._current_controller = ai
    if g2.turn_player is g2.players[0]:
        g2.controller_p1 = ai
    else:
        g2.controller_p2 = ai
    before = _vec(m2)
    try:
        play_turn(g2, ai)
    except Exception:
        return None
    return turn_value(before, _vec(m2), GameView(g2, m2))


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
    ap.add_argument("--games", type=int, default=40)
    ap.add_argument("--turns", default="2,3,4")
    ap.add_argument("--seed", type=int, default=20260910)
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--ablate-powerest", action="store_true")
    # 卡池与卡组：默认 csm（EN 单系列）。测 JP / CN 池的策略识别适配时必须换，
    # 因为力量取数之类的开关主要作用于 JP/CN（EN 池的嵌套加值为 0 张）。
    ap.add_argument("--data", default="csm",
                    choices=["csm", "full", "jp", "all"])
    ap.add_argument("--deck", default="")
    a = ap.parse_args()
    turns = set(int(x) for x in str(a.turns).split(",") if x.strip())

    class _A:
        pass

    c = _A()
    c.a = c.b = "ai"
    c.data, c.deck, c.a_deck, c.b_deck = a.data, a.deck, a.deck, a.deck
    c.seed, c.max_rounds = a.seed, MAX_ROUNDS
    c.balanced_start, c.record_rate, c.record_side = True, 1.0, "both"
    cfg = SP._build_cfg(c)
    SP._init_worker(cfg)
    R.clock_as_cost(True)
    R.deck_as_compression(True)    # 卡组：取消张数计分，改按 CX 压缩率

    acc, base, rows = [], [], []
    acc2 = []                     # 口径对齐后（实际也带 view0/压缩项）
    d_path, d_view, d_comp = [], [], []   # 归因三分解
    d_res = {}                    # 逐资源项：actual − sim（正数=实际更多）
    cl = []                      # 高潮阶段起的 (手牌净, 费用净, 场面净, 卡组净)
    mis = []                     # 未达成预测的回合
    worse = []                   # **不如基线**的回合（= 真实损失）
    cx_stat = {}
    stat = {"predict": 0, "follow": 0, "replan": 0, "fallback": 0}
    print("=== 规划层评估（只模拟一回合；不打终局、不算胜负）===")
    print("我方 = PlanLayerAI（预测目标 + 按路径执行 + 失配重算）｜对方 = 启发式")
    for gid in range(a.games):
        first = gid % 2
        try:
            g = _new_game(cfg, gid, first)
            me = g.players[0]
            ai1 = PlanLayerAI(g, g.players[0], verbose=a.verbose)
            ai2 = AI.AIController(g, g.players[1])
            if a.ablate_powerest:
                # 消融：关掉 `use_power_est_full`（力量加值完整取数）。
                # 两边 AI 一起关，保证对照在同一口径下。
                for _ai in (ai1, ai2):
                    try:
                        _ai.use_power_est_full = False
                    except Exception:
                        pass
            g.controller_p1, g.controller_p2 = ai1, ai2
            guard = 0
            while not g.game_over() and guard < MAX_ROUNDS:
                guard += 1
                cur = g.players[0] if g.turn_player is g.players[0] else g.players[1]
                ctrl = ai1 if cur is g.players[0] else ai2
                if ctrl is ai1:
                    t = int(getattr(g, "turn_count", 0))
                    g0 = clone_game(g)
                    ai1.g0 = g0
                    before = _vec(cur)
                    if t in turns:
                        bv = _heur_value(g0, cur)
                    else:
                        bv = None
                    play_turn(g, ctrl)
                    if t in turns and bv is not None:
                        # 旧口径：实际不带 view0（与预测不可比）
                        vr = turn_value(before, _vec(cur), GameView(g, cur))
                        # 新口径：与 `simulate_turn` 对齐，补上压缩率变化项
                        try:
                            _m0 = (g0.players[0] if g0.players[0].name == cur.name
                                   else g0.players[1])
                            vr2 = turn_value(before, _vec(cur), GameView(g, cur),
                                             GameView(g0, _m0))
                        except Exception:
                            vr2 = None
                        vt = ai1.plan["v"] if ai1.plan else None
                        if vt is not None:
                            acc.append(vr - vt)
                            if vr2 is not None:
                                acc2.append(vr2 - vt)
                            # ---- 三分解归因 ----
                            _tgt = (ai1.plan or {}).get("target")
                            if _tgt is not None and vr2 is not None:
                                try:
                                    _vsim = GameView(g0, _m0)
                                    _vrea = GameView(g, cur)
                                    _gs, _cs = _gaincost(before, list(_tgt))
                                    _gr, _cr = _gaincost(before, list(_vec(cur)))
                                    # 计划路径 × **实际** view（而不是起始 view：
                                    # `simulate_turn` 内部用的是模拟结束的 view，
                                    # 用起始 view 重算会让分解不闭合）
                                    _X = R.action_value(_gs, _cs, _vrea, is_conversion=True)
                                    _C = R.action_value(_gr, _cr, _vrea, is_conversion=True)
                                    d_path.append(_C - _X)          # 纯路径差（同 view）
                                    d_view.append(_X - vt)          # 预测口径差（vt 当黑盒）
                                    d_comp.append((R.compression_value(_vrea)
                                                   - R.compression_value(_vsim)))
                                    for _k in set(list(_gs) + list(_gr)):
                                        d_res[_k] = d_res.get(_k, 0.0) + (
                                            float(_gr.get(_k, 0.0)) - float(_gs.get(_k, 0.0)))
                                    for _k in set(list(_cs) + list(_cr)):
                                        _kk = "cost:" + str(_k)
                                        d_res[_kk] = d_res.get(_kk, 0.0) + (
                                            float(_cr.get(_k, 0.0)) - float(_cs.get(_k, 0.0)))
                                except Exception:
                                    pass
                            base.append(vr - bv)
                            rows.append((t, vt, vr, bv))
                            plan = ai1.plan or {}
                            if vr < vt - 0.5:
                                mis.append({
                                    "t": t, "vt": vt, "vr": vr, "bv": bv,
                                    "plan_main": [str(x) for x in (plan.get("main") or [])],
                                    "done_main": [str(x) for x in ai1.executed],
                                    "plan_atk": [str(x) for x in (plan.get("atk") or [])],
                                    "done_atk": [str(x) for x in ai1.atk_done],
                                })
                            if bv is not None and vr < bv - 1e-9:
                                worse.append({
                                    "t": t, "vt": vt, "vr": vr, "bv": bv,
                                    "plan_main": [str(x) for x in (plan.get("main") or [])],
                                    "done_main": [str(x) for x in ai1.executed],
                                    "plan_atk": [str(x) for x in (plan.get("atk") or [])],
                                    "done_atk": [str(x) for x in ai1.atk_done],
                                    "clock": plan.get("clock"),
                                    "climax": plan.get("climax"),
                                    "front": plan.get("front"),
                                })
                            vbc = plan.get("vec_before_climax")
                            if vbc is not None:
                                va = _vec(cur)
                                cl.append((va[6] - vbc[6], va[7] - vbc[7],
                                           (va[2] + va[3]) - (vbc[2] + vbc[3]),
                                           va[8] - vbc[8]))
                                k = ("开潮#%s" % plan.get("climax")
                                     if plan.get("climax") is not None else "不开潮")
                                cx_stat[k] = cx_stat.get(k, 0) + 1
                    if t in turns:
                        for k in stat:
                            stat[k] += ai1.stats.get(k, 0)
                        # 每回合的计数是累计的，下面用差分
                        ai1.stats = {k: 0 for k in ai1.stats}
                else:
                    g._current_controller = ctrl
                    play_turn(g, ctrl)
            if (gid + 1) % 10 == 0:
                print("  %d/%d 局，样本 %d" % (gid + 1, a.games, len(acc)), flush=True)
        except Exception as e:
            print("  gid %d 异常：%s: %s" % (gid, type(e).__name__, e))

    if not acc:
        print("没有样本")
        return 1
    n = len(acc)
    aa = sorted(abs(x) for x in acc)
    print("\n样本 %d 个回合" % n)
    print("  ① 预测准确度（实际 − 预测）：均值 %+.3f｜中位 %+.3f｜绝对误差均值 %.3f"
          % (sum(acc) / n, sorted(acc)[n // 2], sum(aa) / n))
    if acc2:
        _n2 = len(acc2)
        _a2 = sorted(abs(x) for x in acc2)
        print("     ①b **口径对齐**（实际也带压缩项，与预测同一把尺）："
              "均值 %+.3f｜中位 %+.3f｜绝对误差均值 %.3f（n=%d）"
              % (sum(acc2) / _n2, sorted(acc2)[_n2 // 2], sum(_a2) / _n2, _n2))
        print("     ⇒ 压缩项贡献的偏差 = ① − ①b = %+.3f"
              % (sum(acc) / n - sum(acc2) / _n2))
    if d_path:
        _m = len(d_path)
        print("  ①c **三分解**（对 vr2 − vt，n=%d）：" % _m)
        _s = sum(d_path) / _m + sum(d_view) / _m + sum(d_comp) / _m
        print("     ① 纯路径差（同 view：实际做的 vs 计划的）：均值 %+.3f"
              % (sum(d_path) / _m))
        print("     ② 预测口径差（预测值 vs 「计划路径 × 实际 view」）：均值 %+.3f"
              % (sum(d_view) / _m))
        print("     ③ 实际压缩项：均值 %+.3f" % (sum(d_comp) / _m))
        print("     合计 %+.3f（应等于 ①b %+.3f ⇒ %s）"
              % (_s, sum(acc2) / max(1, len(acc2)),
                 "闭合 ✓" if abs(_s - sum(acc2) / max(1, len(acc2))) < 0.01 else "**不闭合**"))
    if d_res:
        _m = len(d_path) or 1
        print("  ①d **逐资源项均值（实际 − 计划）**：")
        for _k in sorted(d_res, key=lambda x: -abs(d_res[x])):
            print("     %-12s %+.3f" % (_k, d_res[_k] / _m))
    hit = sum(1 for x in acc if x >= -0.5)
    print("     实际达到 ≥ 预测 − 0.5 的比例：%d/%d = %.1f%%" % (hit, n, 100.0 * hit / n))
    print("  ② 相对纯启发式基线（正数 = 规划层更好）：均值 %+.3f｜中位 %+.3f"
          % (sum(base) / n, sorted(base)[n // 2]))
    win = sum(1 for x in base if x > 1e-9)
    lose = sum(1 for x in base if x < -1e-9)
    tie = n - win - lose
    print("     更好的回合 %d｜更差 %d｜持平 %d" % (win, lose, tie))
    print("  ③ 执行统计：预测 %d 次｜路径跟随 %d 步｜滚动重算 %d 次｜兜底 %d 次"
          % (stat["predict"], stat["follow"], stat["replan"], stat["fallback"]))
    if cl:
        m = len(cl)
        print("  ④ 高潮阶段起（含攻击阶段联动）的资源净变化：")
        print("     手牌 %+.2f｜费用 %+.2f｜场面 %+.2f｜卡组 %+.2f（均值，n=%d）"
              % (sum(x[0] for x in cl) / m, sum(x[1] for x in cl) / m,
                 sum(x[2] for x in cl) / m, sum(x[3] for x in cl) / m, m))
        print("     高潮决策分布：" + "｜".join("%s:%d" % (k, v)
                                              for k, v in sorted(cx_stat.items())))
    if mis:
        print("\n=== 未达成预测的 %d 个回合（前 4 个：计划 vs 实际）===" % len(mis))
        for m in mis[:4]:
            print("  T%d｜预测 %+.3f｜实际 %+.3f｜基线 %+.3f｜差 %+.3f"
                  % (m["t"], m["vt"], m["vr"], m["bv"], m["vr"] - m["vt"]))
            print("    计划·主阶段：%s" % m["plan_main"])
            print("    实际·主阶段：%s" % m["done_main"])
            print("    计划·攻击：  %s" % m["plan_atk"])
            print("    实际·攻击：  %s" % m["done_atk"])
    if worse:
        print("\n=== **实际不如基线**的 %d 个回合（前 4 个：这是真实损失）==="
              % len(worse))
        _exact = sum(1 for m in worse if abs(m["vr"] - m["vt"]) < 1e-9)
        print("   其中「预测 == 实际」（执行与规划完全一致）的：%d / %d"
              % (_exact, len(worse)))
        _quiet = sum(1 for m in worse if abs(m["vr"] - m["vt"]) < 1e-9)
        if _quiet == len(worse):
            print("   ⇒ 全部 loss 都是左右完全一致 ⇒ **不是执行失败**："
                  "基线跑在 clone_game 派生的新 rng 上，与真实回合不是同一个随机世界。")
        for m in worse:
            print("  T%d｜规划预测 %+.3f｜实际 %+.3f｜基线 %+.3f｜**差 %+.3f**"
                  % (m["t"], m["vt"], m["vr"], m["bv"], m["vr"] - m["bv"]))
            print("    计划·时计=%s 开潮=%s 主阶段末前排=%s"
                  % (m["clock"], m["climax"], m["front"]))
            print("    计划·主阶段：%s" % m["plan_main"][:6])
            print("    实际·主阶段：%s" % m["done_main"][:6])
            print("    计划·攻击：  %s" % m["plan_atk"][:6])
            print("    实际·攻击：  %s" % m["done_atk"][:6])
    if MISS:
        print("\n=== 失配现场（前 %d 条）===" % len(MISS))
        for m in MISS[:4]:
            print("  k=%d（已执行 %d 步，计划长 %d）"
                  % (m["k"], len(m["executed"]), m["path_len"]))
            print("    期望： %s" % (m["want"],))
            print("    当前可选：")
            for c in m["cands"]:
                print("      %s%s" % (c, "   ← 命中" if c == m["want"] else ""))
            print("    已执行： %s" % (m["executed"][:6],))
    print("\n前 8 个样本（回合｜预测｜实际｜启发式基线）：")
    for t, vt, vr, bv in rows[:8]:
        print("    T%d｜预测 %+7.3f｜实际 %+7.3f｜基线 %+7.3f｜达成 %s"
              % (t, vt, vr, bv, "是" if vr >= vt - 0.5 else "否"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
