# -*- coding: utf-8 -*-
"""配对比较 + 配对 t 检验（v2：直接复用 selfplay 的已验证核心）。

## 为什么重写

第一版自己实现 `play_one`（建 Game / 洗牌 / 跑回合），结果与 selfplay
在「同一批种子」下给出相反结论（+10.5pp vs −3.17pp，差 5.6 个标准误），
且修完两处不一致后仍退化成恒定胜负。**自己重实现一遍引擎调用是错的做法**——
selfplay 的 `play_match` 已经把世界种子规则（`seed*1000003+gid*7919+first`）、
卡池加载、控制器构造都验证过了，直接复用即可。

这一版只做三件事：
  1. 调两次 `play_match` —— 第一次 A侧=规格a、B侧=规格b；第二次交换。
     两次使用**完全相同的 (seed, gid, first) 和同一批 gid**，所以世界一致，随机性抵消。
  2. 逐对求差值，做配对 t 检验。
  3. 按种子区间分片给多个进程。

## 用法

    python tools/paired_test.py --a "profile:X" --b "profile:X+v2" --games 5000
    python tools/paired_test.py --a "profile:X+v2+onlycalc" --b "profile:X+v2+noev" --games 3000

## 判读（本项目采纳门槛）

* `显著 且 差值 > 0` → 采纳 A 优于 B。
* `不显著` → **不要采纳**（无论点估计多好看）。
* 《AI策略3》建议：至少 5000 局配对比较且统计显著。
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import time
from typing import Dict, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


# ---------------------------------------------------------------- 统计（自检过）
def _betacf(a: float, b: float, x: float, itmax: int = 300,
            eps: float = 3e-16) -> float:
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    if abs(d) < 1e-300:
        d = 1e-300
    d = 1.0 / d
    h = d
    for m in range(1, itmax + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < 1e-300:
            d = 1e-300
        c = 1.0 + aa / c
        if abs(c) < 1e-300:
            c = 1e-300
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < 1e-300:
            d = 1e-300
        c = 1.0 + aa / c
        if abs(c) < 1e-300:
            c = 1e-300
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1.0) < eps:
            break
    return h


def _betai(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lbeta = (math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
             + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return math.exp(lbeta) * _betacf(a, b, x) / a
    return 1.0 - math.exp(lbeta) * _betacf(b, a, 1.0 - x) / b


def t_two_sided_p(t: float, df: float) -> float:
    if df <= 0:
        return 1.0
    return _betai(df / 2.0, 0.5, df / (df + t * t))


def t_critical(df: float, conf: float = 0.95) -> float:
    if df <= 0:
        return float("nan")
    target = 1.0 - (1.0 - conf) / 2.0
    lo, hi = 0.0, 300.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if 1.0 - t_two_sided_p(mid, df) / 2.0 < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


# ---------------------------------------------------------------- 配对执行
def _score(tag: str) -> float:
    """把胜者标签换算成分数（从 A 侧视角）。"""
    return 1.0 if tag == "A" else 0.0


def _worker(job: Dict) -> Dict:
    """子进程：对一段 gid 做配对比较。"""
    import tools.selfplay as SP
    from tools.selfplay import play_match
    from ws.parser import parse_deck_file

    cfg = dict(job["cfg"])
    cards = SP._load_cards(cfg)
    # play_match 从 selfplay 的全局 _CTX 取卡组/卡池，必须先填好
    ids = parse_deck_file(job["deck_path"])
    SP._CTX["cards"] = cards
    SP._CTX["deck_a"] = [cards[i] for i in ids if i in cards]
    SP._CTX["deck_b"] = list(SP._CTX["deck_a"])
    SP._CTX["cfg"] = cfg
    out: List[float] = []
    wins_a = wins_b = 0
    rounds = 0
    for gid in job["gids"]:
        first = (gid % 2) if cfg["balanced_start"] else 0
        # 第一遍：A 位 = 规格 a，B 位 = 规格 b
        t1, r1, _n1, _r1 = play_match(cfg, job["a"], job["b"], first,
                                      record=False, gid=gid)
        # 第二遍：交换（同一 (seed,gid,first) → 同一个世界）
        t2, r2, _n2, _r2 = play_match(cfg, job["b"], job["a"], first,
                                      record=False, gid=gid)
        # t1 是「a 在 A 位」的结果，t2 是「a 在 B 位」的结果
        s1 = 1.0 if t1 == "A" else (0.5 if t1 is None else 0.0)
        s2 = 1.0 if t2 == "B" else (0.5 if t2 is None else 0.0)
        out.append(s1 - s2)
        if s1 > s2:
            wins_a += 1
        elif s2 > s1:
            wins_b += 1
        rounds += r1 + r2
    return {"diff": out, "win_a": wins_a, "win_b": wins_b, "rounds": rounds,
            "cards": len(cards)}


def main(argv) -> int:
    ap = argparse.ArgumentParser(description="配对比较 + 配对 t 检验")
    ap.add_argument("--a", required=True, help="A 方 AI 规格")
    ap.add_argument("--b", required=True, help="B 方 AI 规格")
    ap.add_argument("--games", type=int, default=5000, help="配对对数")
    ap.add_argument("--seed", type=int, default=20260910)
    ap.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 4))
    ap.add_argument("--deck", default="", help="双方卡组")
    ap.add_argument("--data", default="all", choices=["csm", "full", "jp", "all"])
    ap.add_argument("--out", default="")
    args = ap.parse_args(argv[1:])

    from tools.selfplay import _build_cfg, _resolve_deck_path, _load_cards
    from ws.parser import parse_deck_file

    # 复用 selfplay 的配置构造（保证卡池、宏库、卡组路径完全一致）
    class _NS:
        pass
    ns = _NS()
    for k, v in (("a", args.a), ("b", args.b),
                 ("data", args.data), ("seed", args.seed),
                 ("balanced_start", True), ("max_rounds", 150),
                 ("record", False), ("record_rate", 1.0),
                 ("record_side", "a"), ("out", ""),
                 ("deck", args.deck), ("a_deck", ""), ("b_deck", "")):
        setattr(ns, k, v)
    cfg = _build_cfg(ns)
    cfg["balanced_start"] = True

    dname = args.deck
    if not dname:
        import glob
        from tools.selfplay import DEFAULT_DECKS, _ROOT
        for d in (os.path.join(_ROOT, "decks"), DEFAULT_DECKS):
            if os.path.isdir(d):
                for p in sorted(glob.glob(os.path.join(d, "*.txt"))):
                    dname = os.path.splitext(os.path.basename(p))[0]
                    break
            if dname:
                break
    deck_path = _resolve_deck_path(dname) if dname else None
    if not deck_path:
        print("[错误] 找不到卡组：%s" % (args.deck or "(自动选择失败)"))
        return 2
    ids = parse_deck_file(deck_path)
    cards = _load_cards(cfg)
    usable = [i for i in ids if i in cards]
    print("卡池 --data %s：%d 张 | 卡组 %s：%d/%d 可用"
          % (args.data, len(cards), os.path.basename(deck_path),
             len(usable), len(ids)), flush=True)
    if len(usable) < 20:
        print("[错误] 卡组可用卡不足")
        return 2

    t0 = time.time()
    workers = max(1, args.workers)
    bounds = [(i * args.games // workers, (i + 1) * args.games // workers)
              for i in range(workers)]
    jobs = [{"a": args.a, "b": args.b, "cfg": cfg, "deck_path": deck_path,
             "gids": list(range(args.seed + s0, args.seed + s1))}
            for s0, s1 in bounds if s1 > s0]
    jobs = [j for j in jobs if j["gids"]]

    diff: List[float] = []
    win_a = win_b = rounds = 0
    if len(jobs) <= 1:
        r = _worker(jobs[0] if jobs else {"a": args.a, "b": args.b, "cfg": cfg,
                                          "deck_path": deck_path, "gids": []})
        diff, win_a, win_b, rounds = r["diff"], r["win_a"], r["win_b"], r["rounds"]
    else:
        from concurrent.futures import ProcessPoolExecutor
        print("  并行 %d 进程，共 %d 对" % (len(jobs), args.games), flush=True)
        with ProcessPoolExecutor(max_workers=len(jobs)) as ex:
            for k, r in enumerate(ex.map(_worker, jobs), 1):
                diff.extend(r["diff"])
                win_a += r["win_a"]
                win_b += r["win_b"]
                rounds += r["rounds"]
                print("  分片 %d/%d 完成，累计 %d 对" % (k, len(jobs), len(diff)),
                      flush=True)

    n = len(diff)
    if n == 0:
        print("[错误] 没有跑出任何配对")
        return 2
    mean = sum(diff) / n
    var = sum((d - mean) ** 2 for d in diff) / (n - 1) if n > 1 else 0.0
    sd = math.sqrt(var)
    se = sd / math.sqrt(n) if n else 0.0
    df = n - 1
    tcrit = t_critical(df) if df > 0 else float("nan")
    lo, hi = (mean - tcrit * se, mean + tcrit * se) if se else (mean, mean)
    tstat = (mean / se) if se else (float("inf") if mean else 0.0)
    p = t_two_sided_p(abs(tstat), df) if se else (0.0 if mean else 1.0)

    L: List[str] = []
    W = L.append
    W("=" * 74)
    W("配对比较（同一批 (seed,gid,first)，A/B 位置各跑一次）")
    W("=" * 74)
    W("  配对数 %d（共 %d 局）   A=%s   B=%s" % (n, n * 2, args.a, args.b))
    W("  A 更好 %d 对 / B 更好 %d 对 / 打平 %d 对"
      % (win_a, win_b, n - win_a - win_b))
    W("  平均回合数 %.1f   耗时 %.0fs" % (rounds / max(1, n * 2), time.time() - t0))
    W("")
    W("  配对差值均值   %+.3f 分/对  → 胜率差 %+.2f 个百分点"
      % (mean, 100.0 * mean))
    W("  差值标准差     %.3f      标准误 %.4f" % (sd, se))
    W("  95%% 置信区间   [%+.2f%%, %+.2f%%]" % (100.0 * lo, 100.0 * hi))
    W("  t = %.3f (df=%d)   p = %.3g" % (tstat, df, p))
    W("")
    if p < 0.05 and mean > 0:
        W("  >>> A **显著优于** B")
    elif p < 0.05 and mean < 0:
        W("  >>> A **显著劣于** B")
    else:
        W("  >>> **无显著差异** —— 不要采纳（点估计不可信）")
    if sd > 0:
        z = 1.96
        for eff in (0.03, 0.05):
            need = int(math.ceil(2.0 * (z * sd / eff) ** 2))
            W("  想确认 %.0f 个百分点的效应需约 %d 对（当前 %d）"
              % (100 * eff, need, n))
    text = "\n".join(L)
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
