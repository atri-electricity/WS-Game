# -*- coding: utf-8 -*-
"""把 L3 的**反事实 ΔV** 当监督信号，训一个「手工分修正项」——不依赖玩家样本。

与 `train_pref_ranker.py` 的关系：
  * 那个用**玩家纠正**当标签（等数据，现在 0 条）；
  * 这个用**模拟器 ΔV** 当标签（随时可生成）——正例 = 该决策点 ΔV 最大的候选。
两者共用同一套特征（`ws/l3_feats.py`，训练与推理**同一份定义**），所以以后可以叠在一起比。

对照基线是 `probe_l3_action_rank.py` 的实测：**AI 手工分 argmax 与 ΔV argmax 的 top-1 一致率 38.8%**
（98 个决策点）。本脚本问的就是：**叠一个学到的修正项，能把这条一致率推高多少？**

特征维度为什么默认 17 而不是 19：
`same_card_n` / `same_card_max` 两维要看**候选表**（同一张牌放别的位置得几分），
而目标接线点 `ws/ai.py::_score_play` 自己就处在「枚举候选算分」的过程里 —— 在那里取会递归。
所以默认训 17 维（推理侧可算），`--with-pair` 打开 19 维只用于离线对照。

⚠️ 口径纪律：ΔV 是**模拟器价值函数**的口径，不是真值。一致率提高**只说明更贴模拟器**，
不等于更强 —— 真要落地仍须配对 A/B。

用法：
    python tools/train_l3_ranker.py --games 80
    python tools/train_l3_ranker.py --games 400 --out train_data/l3_ranker.json
    python tools/train_l3_ranker.py --games 400 --sweep 0.25,0.5,1.0,2.0
"""
import argparse
import io
import os
import random
import statistics
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(ROOT))
sys.path.insert(0, ROOT)
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

import selfplay as SP                       # noqa: E402
import ws.ai as AI                          # noqa: E402
import ws.simulate as SIM                   # noqa: E402
import train_pref_ranker as TPR             # noqa: E402  （同一套特征与训练器）
from ws import battle as B                  # noqa: E402
from ws import l3_feats as LF               # noqa: E402
from ws.game import Game, PlayerState       # noqa: E402


class _A:
    pass


_cfg = _A()
_cfg.a = _cfg.b = "ai"
_cfg.data, _cfg.deck, _cfg.a_deck, _cfg.b_deck = "csm", "", "", ""
_cfg.seed, _cfg.max_rounds = 20260910, 150
_cfg.balanced_start, _cfg.record_rate, _cfg.record_side = True, 1.0, "both"
SP._init_worker(SP._build_cfg(_cfg))


def mid(seed, turns=2):
    g = Game(PlayerState("玩家", list(SP._CTX["deck_a"])), PlayerState("AI-2", list(SP._CTX["deck_b"])),
             first_player=0, log=lambda m: None, rng=random.Random(seed))
    g.shuffle(g.players[0])
    g.shuffle(g.players[1])
    g.controller_p1 = AI.AIController(g, g.players[0])
    g.controller_p2 = AI.AIController(g, g.players[1])
    for pl in g.players:
        g.draw(pl, 5)
    for _ in range(turns):
        if g.game_over():
            break
        c = g.controller_p1 if g.turn_player is g.players[0] else g.controller_p2
        g._current_controller = c
        B.play_turn(g, c)
    return g


def _state_of(p, opp, g):
    """与 GUI 落的偏好对同格式的局面快照（**定义在 `ws/l3_feats.py`**，推理侧同一份）。"""
    return LF.state_from_players(p, opp, getattr(g, "turn_count", 0))


def collect(games, seed0=900):
    rows = []
    for s in range(seed0, seed0 + games):
        g = mid(s)
        if g.game_over():
            continue
        p = g.turn_player
        opp = g.other(p)
        ai = AI.AIController(g, p)
        view = ai.view
        hand = list(p.hand)
        cands = []          # [[cid, pos, 手工分, ΔV]]
        for i, ci in enumerate(hand):
            try:
                if not p.can_play_card(ci):
                    continue
            except Exception:
                continue
            for pos in range(5):
                try:
                    ms = float(ai._score_play(i, pos, view))
                    dv = SIM.simulate_play(ai, i, pos)
                except Exception:
                    continue
                if dv is None:
                    continue
                cands.append([str(getattr(ci.card, "card_id", "")), pos, ms, float(dv)])
        if len(cands) < 2:
            continue
        rows.append({"state": _state_of(p, opp, g), "cands": cands})
    return rows


def main():
    ap = argparse.ArgumentParser(description="用 L3 的 ΔV 训一个手工分修正项")
    ap.add_argument("--games", type=int, default=80)
    ap.add_argument("--epochs", type=int, default=400)
    ap.add_argument("--alpha", type=float, default=1.0)
    ap.add_argument("--sweep", default="0.25,0.5,1.0,2.0",
                    help="留出上扫的 α 列表（接线点 `l3_rank_alpha` 就是它）")
    ap.add_argument("--with-pair", action="store_true",
                    help="保留 same_card_* 两维（19 维）：只用于离线对照，推理侧用不了")
    ap.add_argument("--folds", type=int, default=4)
    ap.add_argument("--out", default="", help="把权重写到这个 json（供接线用）")
    args = ap.parse_args()

    data = collect(args.games)
    if len(data) < 8:
        print("决策点太少（%d）—— 加大 --games" % len(data))
        return 0

    # 转成 train_pref_ranker 的行型：(正例候选, 其余候选, state, 候选表)
    rows = []
    base_top1 = 0
    for d in data:
        st = d["state"]
        cands = [[c[0], c[1], c[2]] for c in d["cands"]]        # 特征用「手工分」那一列
        best = max(d["cands"], key=lambda c: c[3])              # ΔV 最大 = 正例
        cp = next(c for c in cands if c[0] == best[0] and c[1] == best[1])
        mine = max(cands, key=lambda c: c[2])                   # 手工分 argmax = 现状
        if mine is cp:
            base_top1 += 1
        rows.append((cp, [c for c in cands if c is not cp], st, cands))

    names = TPR.all_names(rows, with_pair=args.with_pair)
    base = 100.0 * base_top1 / len(rows)
    print("== L3 蒸馏：用 ΔV 当监督信号 ==")
    print("  决策点 %d 个 | 特征 %d 维 | 候选/局面 平均 %.1f"
          % (len(rows), len(names), statistics.mean([len(r[3]) for r in rows])))
    print("  特征集：%s" % ("19 维（含 same_card_*，只有离线算得出）" if args.with_pair
                           else "17 维（无候选表依赖 ⇒ 推理侧 _score_play 里算得出）"))
    print("  基线（手工分 argmax 命中 ΔV 最优）：%.1f%%" % base)

    rnd = random.Random(5)
    idx = list(range(len(rows)))
    rnd.shuffle(idx)
    k = max(2, args.folds)
    sweep = [float(x) for x in str(args.sweep).split(",") if str(x).strip()] or [args.alpha]
    tot = {a: [0, 0, 0] for a in sweep}          # α -> [n, 命中基线, 命中模型]
    for i in range(k):
        te = [rows[j] for j in idx if j % k == i]
        tr = [rows[j] for j in idx if j % k != i]
        if not te or not tr:
            continue
        w = TPR.train(tr, names, epochs=args.epochs, seed=1 + i)
        for cp, _ties, st, cands in te:
            for a in sweep:
                tot[a][0] += 1
                if max(cands, key=lambda c: c[2]) is cp:
                    tot[a][1] += 1
                if TPR.top1(cands, w, names, st, a) is cp:
                    tot[a][2] += 1
    n0 = next((v[0] for v in tot.values() if v[0]), 0)
    best_a = args.alpha
    if n0:
        print("  留出（按局面折 %d，共 %d 个决策点）：基线 %.1f%%"
              % (k, n0, 100.0 * tot[sweep[0]][1] / n0))
        for a in sweep:
            n, b, m = tot[a]
            if not n:
                continue
            print("    α=%-5g → 模型 %.1f%%（基线之上 %+.1f 个百分点）"
                  % (a, 100.0 * m / n, 100.0 * (m - b) / n))
        best_a = max(sweep, key=lambda a: tot[a][2] / max(1, tot[a][0]))
        print("  留出最好：α=%g —— 但 α 是**看过留出**挑的，只作接线起点，判据仍是配对 A/B" % best_a)
    w = TPR.train(rows, names, epochs=args.epochs, seed=99)
    if args.out:
        import json as _json
        _json.dump({"feature_names": names, "weights": w, "alpha": best_a,
                    "alpha_sweep": {str(a): [tot[a][0], tot[a][1], tot[a][2]] for a in sweep},
                    "trained_on": len(rows), "games": args.games,
                    "baseline_top1": base, "label": "counterfactual_dv",
                    "note": "离线产物；接进对局前必须先 probe_switch_gap 测分歧率、再配对 A/B"},
                   open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("  权重已写入 %s（α=%g）" % (args.out, best_a))
    top = sorted(zip(names, w), key=lambda x: -abs(x[1]))[:6]
    print("  权重最大的 6 个特征：%s" % ", ".join("%s=%+.2f" % (k2, v) for k2, v in top))
    print("\n  提醒：ΔV 只是**模拟器口径**；一致率涨了也不等于更强，落地前必须配对 A/B。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
