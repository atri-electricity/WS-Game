"""参数扫描：用配对胜负替代「人工 2500 局/档」的手工标定。

为什么是这个方向（而不是继续做「学习决策」）——本轮实测给出的诊断链：

  * 行为克隆（distill）从手工自对弈学，三条路线全部停在 **51.5%**：老师是手工，
    学生永远追不上老师。
  * MCTS 完全接管出角色 = **42.0%**（手工 58.0%）；迭代 24→96（4 倍）只涨 1.2%。
  * 模拟路径 `+simatk` = **18.5%**。
  * 「用 MCTS 仲裁手工」在原理上是循环论证：搜索答案就是 `argmax state_value`，
    拿手工答案去和它比 `state_value`，等于让裁判给自己的答案打分。
  * 换句话说：**手工 AI 是这个系统里唯一的高质量评估器**，任何「替代它」的路线
    都必然更差；而唯一**无偏**的信号是**对局胜负**。

所以「让 AI 自己学习」在这个系统里可行的形式不是学决策，而是**学参数**：
参数空间小且有明确区间（`ws/ai_params.py` 里约 40 个 `_p(...)`，每个带 lo/hi），
目标函数（胜率）可以用配对 A/B 无偏测量，而这恰好就是用户手工做过的事
（`effect_value_min` 的注释里写着 2500 局/档的标定）。

用**两个 seed 强制复核**（默认 20260910,777）——这不是保守，是必需：
实测 `back_min_value 50 vs 120` 在 seed 20260910 上是 p=0.005「显著」，换 seed 777
变成 p=0.787「无差异」。根因是**符号检验的有效配对数**（两边净胜分不同的 gid 数）
可能远小于 gid 总数：那一轮 400 个 gid 里只有 46 个有效配对，p 值建立在极少数
牌序上。所以本工具只把「两个 seed 方向一致且合并后显著」当作结论。

用法：
    python tools/tune_params.py --param keep_attacker --values 0,100
    python tools/tune_params.py --param cover_gain --values 100,200,400 --games 400
    python tools/tune_params.py --param clock_max --values 5,6,7 --seeds 20260910,777,12345
"""
import argparse
import json
import math
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from typing import List

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import ab_pair as AB                                          # noqa: E402
import selfplay as SP                                         # noqa: E402
from ws.ai_params import PARAMS                               # noqa: E402

_MIN_EFF = 100        # 有效配对数低于此值时，只报数不给结论


def _sign_p(k: int, n: int) -> float:
    """双侧符号检验的 p 值（正态近似 + 连续性修正）。"""
    if n <= 0:
        return 1.0
    z = abs(k - n / 2.0) - 0.5
    if z < 0.0:
        z = 0.0
    return math.erfc(z / math.sqrt(n / 2.0))


def _run_scan(job) -> dict:
    """跑一批 (变体, seed, gid)，返回 {变体下标: {(seed, gid): 净胜分}}。"""
    wid, items, cfg, base, variants = job
    out: dict = {}
    errs: List[str] = []
    for vi, sd, gid in items:
        c2 = dict(cfg)
        c2["seed"] = sd
        c2["a"] = base
        c2["b"] = variants[vi]
        try:
            tags, _rounds = AB._run_mirror(c2, gid)
        except Exception:
            import traceback
            if len(errs) < 3:
                errs.append(traceback.format_exc()[-500:])
            continue
        # tags 已由 _run_mirror 归一化："A" = 基线赢，"B" = 变体赢
        sc = sum(1 if t == "B" else (-1 if t == "A" else 0) for t in tags)
        out.setdefault(vi, {})[(sd, gid)] = sc
    return {"scores": out, "errors": errs, "worker": wid}


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description="AI 参数扫描（配对胜负 + 多 seed 复核）")
    ap.add_argument("--param", required=True, help="参数名（ws/ai_params.py 里的 _p 名）")
    ap.add_argument("--values", required=True, help="候选值，逗号分隔，如 0,1,2,3")
    ap.add_argument("--games", type=int, default=300, help="每个 seed 的 gid 数")
    ap.add_argument("--seeds", default="20260910,777",
                    help="逗号分隔的 seed；多 seed 复核用来挡掉 seed 特异性的假阳性")
    ap.add_argument("--base", default="ai", help="基线规格（默认 ai）")
    ap.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 4))
    ap.add_argument("--data", default="csm", choices=["csm", "full", "jp", "all"])
    ap.add_argument("--deck", default="")
    ap.add_argument("--out", default="", help="结果 JSON 输出路径")
    args = ap.parse_args(argv)

    p = PARAMS.get(args.param)
    if p is None:
        print("未知参数：%s" % args.param)
        print("可用参数：%s" % ", ".join(sorted(PARAMS)))
        return 1
    vals = []
    for s in args.values.split(","):
        s = s.strip()
        if s:
            vals.append(p.clamp(float(s)))
    if not vals:
        print("--values 为空")
        return 1
    seeds = [int(s) for s in args.seeds.split(",") if s.strip()]
    variants = ["params:%s=%g" % (args.param, v) for v in vals]

    class _A:
        pass

    a = _A()
    a.a, a.b = args.base, variants[0]
    a.data, a.deck, a.a_deck, a.b_deck = args.data, args.deck, "", ""
    a.seed, a.max_rounds = seeds[0], 150
    a.balanced_start, a.record_rate, a.record_side = True, 1.0, "both"
    cfg = SP._build_cfg(a)

    items = [(vi, sd, gid) for vi in range(len(vals))
             for sd in seeds for gid in range(args.games)]
    chunk = max(1, len(items) // max(1, args.workers) + 1)
    jobs = [(i, items[s:s + chunk], cfg, args.base, variants)
            for i, s in enumerate(range(0, len(items), chunk))]

    print("=== 参数扫描：%s（%s） ===" % (args.param, p.label))
    print("  默认值 %g，区间 [%g, %g]" % (p.default, p.lo, p.hi))
    print("  候选值 %s" % vals)
    print("  gid 数 %d/seed | seed %s | 总对局 %d | 进程 %d"
          % (args.games, seeds, len(items) * 2, args.workers))
    t0 = time.time()
    agg: dict = {}
    errs: List[str] = []
    with ProcessPoolExecutor(max_workers=max(1, args.workers),
                             initializer=SP._init_worker, initargs=(cfg,)) as ex:
        for st in ex.map(_run_scan, jobs):
            for vi, d in st["scores"].items():
                agg.setdefault(vi, {}).update(d)
            errs.extend(st["errors"])
    dt = time.time() - t0
    print("总耗时 %.1fs" % dt)

    def _rate(vi, seed_only=None):
        d = agg.get(vi, {})
        sc = [v for (sd, _g), v in d.items() if seed_only is None or sd == seed_only]
        if not sc:
            return None
        n = 2 * len(sc)
        w = sum(1 for x in sc if x > 0) * 2 + sum(1 for x in sc if x == 0)
        return w, n, sum(1 for x in sc if x > 0), sum(1 for x in sc if x < 0)

    print("\n【合并两个 seed】" if len(seeds) > 1 else "\n【单 seed】")
    print("  %-10s %-9s %-18s %s" % ("值", "变体胜率", "95%CI", "双向（双胜/双败）"))
    for vi, v in enumerate(vals):
        r = _rate(vi)
        if r is None:
            continue
        w, n, aa, bb = r
        lo, hi = SP.wilson_ci(w, n)
        mark = "  ← 当前默认值" if v == p.default else ""
        print("  %-10g %-8.1f%% [%5.1f%%, %5.1f%%]   %d / %d%s"
              % (v, 100.0 * w / n, 100.0 * lo, 100.0 * hi, aa, bb, mark))

    if len(seeds) > 1:
        print("\n【逐 seed 单独看（用来挡 seed 特异性）】")
        for sd in seeds:
            parts = []
            for vi, v in enumerate(vals):
                r = _rate(vi, sd)
                if r:
                    parts.append("%g: %.1f%%" % (v, 100.0 * r[0] / r[1]))
            bestv = max(((v, _rate(vi, sd)) for vi, v in enumerate(vals)
                         if _rate(vi, sd)), key=lambda t: t[1][0] / t[1][1])
            print("  seed %-9d %s   → 该 seed 最优 %g" % (sd, "  ".join(parts), bestv[0]))

    # ---- 按 (seed, gid) 配对的两两比较 ----
    common = sorted(set.intersection(*[set(agg.get(vi, {}))
                                       for vi in range(len(vals))])) if vals else []
    verdicts = []
    if len(common) >= 20:
        print("\n【按 (seed,gid) 配对的两两比较】符号检验，n_eff = 两边净胜分不同的配对数")
        for i in range(len(vals)):
            for j in range(i + 1, len(vals)):
                a_ = [agg[i][k] for k in common]
                b_ = [agg[j][k] for k in common]
                wi = sum(1 for x, y in zip(a_, b_) if x > y)
                wj = sum(1 for x, y in zip(a_, b_) if x < y)
                n_eff = wi + wj
                if n_eff < 5:
                    print("  %-8g vs %-8g  有效配对仅 %d —— 无法判定"
                          % (vals[i], vals[j], n_eff))
                    continue
                pv = _sign_p(wi, n_eff)
                # 逐 seed 方向一致性：两个 seed 都指向同一边才算「稳」
                dirs = []
                for sd in seeds:
                    ai_ = [agg[i][k] for k in common if k[0] == sd]
                    bj_ = [agg[j][k] for k in common if k[0] == sd]
                    w1 = sum(1 for x, y in zip(ai_, bj_) if x > y)
                    w2 = sum(1 for x, y in zip(ai_, bj_) if x < y)
                    if w1 + w2 >= 5:
                        dirs.append(1 if w1 > w2 else -1)
                stable = len(dirs) >= 2 and len(set(dirs)) == 1
                tag = ""
                if pv < 0.05 and n_eff >= _MIN_EFF and stable:
                    tag = "   ** 稳（显著 + 跨 seed 同向）"
                elif pv < 0.05 and n_eff < _MIN_EFF:
                    tag = "   ⚠ 显著但有效配对少，不可信"
                elif pv < 0.05 and not stable:
                    tag = "   ⚠ 显著但跨 seed 方向不一致"
                print("  %-8g vs %-8g  胜 %4d / 负 %4d  n_eff=%4d  p=%.3f%s"
                      % (vals[i], vals[j], wi, wj, n_eff, pv, tag))
                verdicts.append((vals[i], vals[j], wi, wj, n_eff, pv, stable))

    # ---- 结论只在「稳」的时候给 ----
    good = [t for t in verdicts if t[5] < 0.05 and t[4] >= _MIN_EFF and t[6]]
    base_v = p.default
    print("\n【结论】")
    if not good:
        print("  没有「稳」的差异 —— 保持默认值 %g。" % base_v)
        print("  （有效配对少 / 跨 seed 不一致时不下结论，这正是 back_min_value")
        print("    那轮 p=0.005 换 seed 后变成 p=0.787 的教训。）")
    else:
        for x, y, wi, wj, ne, pv, _st in good:
            win = x if wi > wj else y
            lose = y if wi > wj else x
            print("  %g 显著优于 %g（n_eff=%d, p=%.3f，且两个 seed 同向）"
                  % (win, lose, ne, pv))
            if lose == base_v:
                print("    → 建议把 %s 的默认值从 %g 改成 %g，并同步 "
                      "ai_profiles/_base.txt" % (args.param, base_v, win))
    if errs:
        print("\n--- 异常样例 ---\n%s" % errs[0])

    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fp:
            json.dump({"param": args.param, "default": p.default,
                       "seeds": seeds, "games_per_seed": args.games,
                       "seconds": round(dt, 2),
                       "rows": [{"value": v,
                                 "winrate": (_rate(vi)[0] / _rate(vi)[1]) if _rate(vi) else None,
                                 "units": (2 * len(agg.get(vi, {})))}
                                for vi, v in enumerate(vals)],
                       "verdicts": [{"a": a_, "b": b_, "win_a": wi, "win_b": wj,
                                     "n_eff": ne, "p": pv, "stable": st}
                                    for a_, b_, wi, wj, ne, pv, st in verdicts]}, fp,
                      ensure_ascii=False, indent=2)
        print("\n结果写入：%s" % args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
