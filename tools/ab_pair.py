"""通用「配对 A/B」：同一批 gid 各跑两局（A 先手 / B 先手），抵消先手偏差。

为什么必须配对：单个 gid 的先手优势很大，非配对比较需要几倍的样本量才能得到
同样的置信区间；配对后同一 gid 的两次对局共享洗牌以外的绝大部分方差来源。

为什么必须并行：`ab_dup_back.py` 是串行的，200 组（400 局）在 MCTS 这种
每决策 ~20ms 的规格下要跑十几分钟。这里复用 selfplay 的 ProcessPoolExecutor。

用法：
    python tools/ab_pair.py --games 200 --a "ai" --b "ai+mcts"
    python tools/ab_pair.py --games 100 --a "ai" --b "ai+mctsi64" --detail

输出：
    A/B 胜场、胜率（不计平局）、Wilson 95% CI，以及配对统计
    （2:0 / 0:2 / 1:1 —— 1:1 占比高说明胜负主要来自先手或洗牌，不是被比较的改动）。
"""
import argparse
import collections
import json
import os
import sys
import time
import traceback
from concurrent.futures import ProcessPoolExecutor
from typing import List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import selfplay as SP                                        # noqa: E402


def _run_mirror(cfg, gid):
    """跑一个 gid 的镜像两局，返回 (tags, rounds)。tags[i] ∈ {"A","B","D"}。

    为什么必须镜像、而不是「同一座位只换先手」：实测 `ai` vs `ai`（两边严格
    对称）在旧配对下给出 36:24 —— players[0] 这个座位本身带 ~10% 的胜率偏差，
    而两局里 A 始终坐 players[0]，偏差是**相加**而非相消，换先手根本抵消不掉。
    镜像局（交换两侧控制器与卡组、同时交换先手）才是它的符号相反项。
    """
    tags = []
    rounds_tot = 0
    # 局 1：A 坐 players[0]，且 players[0] 先手
    tag, rounds, _nd, _sink = SP.play_match(cfg, cfg["a"], cfg["b"], 0, False, gid)
    tags.append(tag or "D")
    rounds_tot += rounds
    # 局 2：**座位与先手同时翻转** —— 交换两侧控制器与卡组，并让 players[0]（此时
    # 是 B 规格）先手，也就是 A 规格坐 players[1] 且**后手**。
    #
    # 为什么必须同时翻转：老实现这里用 first=1，那只是把座位换到 players[1]，而先手
    # **跟着座位一起走了** —— 于是 A 在两局里都是先手，先手优势是**相加**而不是相消。
    # 实测：400 gid 的 `ai` vs `ai` 空跑（真值必为 50%）给出 44.9%、CI [41.5, 48.3]，
    # 偏离 2.9σ；而 200 gid 时恰好是 51.2%，偏差被小样本噪声掩盖，一直没被发现。
    # 这个偏差会**整体抬高低手（B 侧）的读数约 5 个百分点**，但对所有变体是同一个
    # 常数，所以变体之间的相对比较仍然成立。
    ctx = SP._CTX
    ctx["deck_a"], ctx["deck_b"] = ctx["deck_b"], ctx["deck_a"]
    try:
        tag, rounds, _nd, _sink = SP.play_match(cfg, cfg["b"], cfg["a"], 0, False, gid)
    finally:
        ctx["deck_a"], ctx["deck_b"] = ctx["deck_b"], ctx["deck_a"]
    # 局 2 里 players[0] 的控制器是 B 规格，标签要反过来才是「哪边规格赢」
    tags.append({"A": "B", "B": "A"}.get(tag or "D", "D"))
    rounds_tot += rounds
    return tags, rounds_tot


def _run_pairs(job) -> dict:
    """一个进程内跑一批 gid（每个 gid 两局镜像）。"""
    wid, gids, cfg = job
    st = {"a": 0, "b": 0, "draw": 0, "errors": 0, "rounds": 0, "seconds": 0.0,
          "per_gid": {}, "err_samples": []}
    t0 = time.time()
    for gid in gids:
        try:
            tags, rounds = _run_mirror(cfg, gid)
        except Exception:
            st["errors"] += 1
            if len(st["err_samples"]) < 5:
                st["err_samples"].append(traceback.format_exc()[-800:])
            continue
        st["rounds"] += rounds
        for tag in tags:
            if tag == "A":
                st["a"] += 1
            elif tag == "B":
                st["b"] += 1
            else:
                st["draw"] += 1
        st["per_gid"][gid] = tags
    st["seconds"] = time.time() - t0
    st["worker"] = wid
    return st


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description="配对 A/B（并行）")
    ap.add_argument("--games", type=int, default=200, help="gid 数（总对局 = 2×）")
    ap.add_argument("--a", default="ai", help="A 方 AI 规格")
    ap.add_argument("--b", default="ai", help="B 方 AI 规格")
    ap.add_argument("--deck", default="", help="双方卡组（默认 CSM 内置卡组）")
    ap.add_argument("--a-deck", default="")
    ap.add_argument("--b-deck", default="")
    ap.add_argument("--data", default="csm", choices=["csm", "full", "jp", "all"])
    ap.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 4))
    ap.add_argument("--seed", type=int, default=20260910)
    ap.add_argument("--max-rounds", type=int, default=150)
    ap.add_argument("--detail", action="store_true", help="打印每个 gid 的双向结果")
    ap.add_argument("--out", default="", help="摘要 JSON 输出路径")
    args = ap.parse_args(argv)

    class _A:
        pass

    a = _A()
    a.a, a.b = args.a, args.b
    a.data, a.deck = args.data, args.deck
    a.a_deck, a.b_deck = args.a_deck, args.b_deck
    a.seed, a.max_rounds = args.seed, args.max_rounds
    a.balanced_start = True
    a.record_rate = 1.0
    a.record_side = "both"
    cfg = SP._build_cfg(a)

    gid_chunk = max(1, args.games // max(1, args.workers) + 1)
    jobs = [(i, list(range(s, min(s + gid_chunk, args.games))), cfg)
            for i, s in enumerate(range(0, args.games, gid_chunk))]

    print("=== 配对 A/B（并行） ===")
    print("A = %s" % args.a)
    print("B = %s" % args.b)
    print("gid 数 %d（对局 %d）| 进程 %d | 卡池 %s | seed %d"
          % (args.games, args.games * 2, args.workers, args.data, args.seed))
    t0 = time.time()
    agg = {"a": 0, "b": 0, "draw": 0, "errors": 0, "rounds": 0}
    per_gid = {}
    errs = []
    with ProcessPoolExecutor(max_workers=max(1, args.workers),
                             initializer=SP._init_worker, initargs=(cfg,)) as ex:
        for st in ex.map(_run_pairs, jobs):
            for k in agg:
                agg[k] += st[k]
            errs.extend(st["err_samples"])
            for gid, d in st["per_gid"].items():
                per_gid[gid] = d
    dt = time.time() - t0

    dec = agg["a"] + agg["b"]
    total = dec + agg["draw"]
    lo, hi = SP.wilson_ci(agg["a"], dec)
    print("-" * 78)
    print("总耗时 %.1fs | 有效 %d 局 | 异常 %d" % (dt, total, agg["errors"]))
    print("A 胜 %d    B 胜 %d    平 %d" % (agg["a"], agg["b"], agg["draw"]))
    if dec:
        print("A 胜率（不计平局）%.1f%%   95%%CI [%.1f%%, %.1f%%]"
              % (100.0 * agg["a"] / dec, 100.0 * lo, 100.0 * hi))
    print("平均回合 %.1f" % (agg["rounds"] / max(1, total)))

    # 配对统计
    cnt = collections.Counter()
    for gid, d in per_gid.items():
        if len(d) == 2:
            cnt["%s%s" % (d[0], d[1])] += 1
        else:
            cnt["half"] += 1
    full = sum(v for k, v in cnt.items() if k != "half")
    if full:
        print("\n配对（同一 gid 双向）：%d 组完整" % full)
        for k in ("AA", "AB", "BA", "BB", "AD", "DA", "BD", "DB", "DD"):
            if cnt.get(k):
                print("  首局=%s 次局=%s : %4d 组（%.1f%%）"
                      % (k[0], k[1], cnt[k], 100.0 * cnt[k] / full))
        swing = cnt.get("AB", 0) + cnt.get("BA", 0)
        print("  先手/洗牌决定（1:1 分裂）%d 组（%.1f%%）"
              % (swing, 100.0 * swing / full))
    if args.detail and per_gid:
        print("\n逐 gid：")
        for gid in sorted(per_gid):
            d = per_gid[gid]
            print("  gid %4d  A先手=%s  A后手=%s" % (gid, d[0], d[1]))
    for s in errs[:3]:
        print("\n--- 异常样例 ---\n%s" % s)

    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fp:
            json.dump({"a": args.a, "b": args.b, "games": args.games,
                       "a_wins": agg["a"], "b_wins": agg["b"], "draws": agg["draw"],
                       "errors": agg["errors"], "seconds": round(dt, 2),
                       "a_winrate": (agg["a"] / dec) if dec else None,
                       "ci95": [lo, hi], "pairs": dict(cnt)}, fp,
                      ensure_ascii=False, indent=2)
        print("\n摘要写入：%s" % args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
