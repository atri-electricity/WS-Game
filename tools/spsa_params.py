"""SPSA 参数搜索：把「32 参数穷举扫描」换成十几次评估就能跑一轮的随机方向爬山。

为什么（AI_EVALUATION.md §六 L5）：现在只有穷举扫描——每个参数 4 档 = **128 次配对 A/B**
才能扫一轮，而且逐参数独立评，**看不到参数之间的交互**。SPSA
（Simultaneous Perturbation Stochastic Approximation）每轮只扰动**所有参数同时**一次，
用两次评估的差去估计方向，评估次数从 128 降到 ~30，并且天然覆盖交互项。

本实现（刻意做减法，稳为先）：
  * 目标 J(θ) = 「θ 作为 A 方、对固定基线（默认参数）的镜像配对净胜场」，
    gid 集合**全程固定**（common random numbers）→ 不同 θ 的 J 可直接比大小；
  * 每轮：Δ ∈ {−1,+1}^d 随机方向，θ± = clip(θ ± c_i Δ_i)，
    c_i = max(1, 0.25·|θ_i|)（按各参数自身量纲缩放，避免 0-999 分值与 0-7 整数混在一起时
    步长严重失衡）；取方向符号 s = sign(J(θ+) − J(θ−))，θ ← clip(θ + a_k · c ⊙ Δ · s)；
    只取符号而不是除以逐维梯度，是为了避免不同量纲下的病态步长（SPSA 的归一化变体）。
  * 每隔 `--check-every` 轮评估一次当前 θ，**记录实测最优**（搜索可以贪心，报告只认实测）。

⚠️ 纪律（容易被忽略）：固定 gid 集合 = 训练集，贪心搜索一定会过拟合它。
所以搜索结束后**必须**换 gid / 换 seed 复测——本脚本最后会自动跑一遍
`--verify-gids`（默认 150，另一批 gid + 另一个 seed），只有复测仍显著领先才值得落地。

用法：
  python tools/spsa_params.py --iters 12 --gids 50 --data csm
  python tools/spsa_params.py --iters 12 --gids 50 --data csm --out ws/spsa_best.json
"""
import argparse
import json
import os
import random
import sys
import time
from typing import Dict, List, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import selfplay as SP                                          # noqa: E402
from ws.ai_params import PARAMS, SC_GLOBAL                      # noqa: E402

REPORT_MD = os.path.join(ROOT, "train_data", "PARAM_REPORT.md")


def tunable_names() -> List[str]:
    """可调参数表：优先用 `train_data/PARAM_REPORT.md` 里扫过的那些（项目自己的口径），
    解析不到就退回「所有参数」。"""
    names: List[str] = []
    try:
        with open(REPORT_MD, encoding="utf-8") as fh:
            for line in fh:
                if not line.startswith("| `"):
                    continue
                nm = line.split("`")[1].strip()
                if nm in PARAMS:
                    names.append(nm)
    except Exception:
        pass
    if not names:
        names = sorted(PARAMS)
    return names


def _mk_cfg(data: str, seed: int, deck: str, max_rounds: int):
    class _A:
        pass

    a = _A()
    a.a, a.b = "ai", "ai"
    a.data, a.deck, a.a_deck, a.b_deck = data, deck, "", ""
    a.seed, a.max_rounds = seed, max_rounds
    a.balanced_start, a.record_rate, a.record_side = True, 1.0, "both"
    return SP._build_cfg(a)


def evaluate(cfg, theta: Dict[str, float], gids: List[int]) -> Tuple[int, int]:
    """θ 作为 A 方、对固定基线 B 的镜像配对（每 gid 两局，先手各一次）净胜场。"""
    spec = ("params:" + ",".join("%s=%g" % (k, v) for k, v in sorted(theta.items()))
            ) if theta else "ai"
    w = l = 0
    for gid in gids:
        for first in (0, 1):
            tag, _r, _n, _s = SP.play_match(cfg, spec, "ai", first, False, gid)
            if tag == "A":
                w += 1
            elif tag == "B":
                l += 1
    return w, l


def _clamp(name: str, v: float) -> float:
    return float(PARAMS[name].clamp(v))


def _cvec(theta: Dict[str, float], names=None, rel: float = 0.10) -> Dict[str, float]:
    """每个参数的扰动幅度 c_i（按自身量纲缩放）。

    `rel` 是相对步长：上一轮用 0.25 时，31 个参数同时扰动经常一次性踩中多个"悬崖"
    （J± = −80 全败），梯度估计被悬崖主导 → 只在噪声里打转。降到 0.10 只在小邻域试探。
    """
    out = {}
    for n in (names if names is not None else theta.keys()):
        v = theta[n]
        p = PARAMS[n]
        span = float(p.hi) - float(p.lo)
        c = max(1.0, rel * abs(float(v)))
        out[n] = min(c, max(1.0, 0.4 * span))
    return out


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description="SPSA 参数搜索（配对 CRN + 复测）")
    ap.add_argument("--iters", type=int, default=12, help="SPSA 轮数")
    ap.add_argument("--gids", type=int, default=50, help="搜索用 gid 数（固定集合=训练集）")
    ap.add_argument("--verify-gids", type=int, default=150,
                    help="最后复测用 gid 数（另取一批 = 测试集）")
    ap.add_argument("--data", default="csm", choices=["csm", "full", "jp", "all"])
    ap.add_argument("--deck", default="")
    ap.add_argument("--seed", type=int, default=20260910, help="搜索用 seed")
    ap.add_argument("--verify-seed", type=int, default=777, help="复测用 seed")
    ap.add_argument("--max-rounds", type=int, default=150)
    ap.add_argument("--check-every", type=int, default=3, help="每几轮评估一次当前 θ")
    ap.add_argument("--a0", type=float, default=0.6, help="初始步长（相对 c_i）")
    ap.add_argument("--subset", type=int, default=6,
                    help="每轮只扰动这么多参数（0=全部；小扰动避免一次踩中多个参数悬崖）")
    ap.add_argument("--rel", type=float, default=0.10,
                    help="相对扰动幅度（c_i = max(1, rel*|θ_i|)）")
    ap.add_argument("--out", default=os.path.join(ROOT, "ws", "spsa_best.json"))
    args = ap.parse_args(argv)

    names = tunable_names()
    theta = {n: float(PARAMS[n].default) for n in names}
    print("=== SPSA 参数搜索 ===")
    print("可调参数 %d 个 | 搜索 gid %d | seed %d | 数据 %s"
          % (len(names), args.gids, args.seed, args.data))
    cfg = _mk_cfg(args.data, args.seed, args.deck, args.max_rounds)
    SP._init_worker(cfg)
    gids = list(range(args.gids))
    t0 = time.time()

    hist = []
    w0, l0 = evaluate(cfg, {}, gids)          # 基线自评（应≈0，兼作自检）
    print("空跑自检（θ=默认值即基线）：%d:%d（期望≈1:1）" % (w0, l0))
    best = (0, {})                            # (净胜场, θ)：基线净胜场定义为 0
    rng = random.Random(args.seed ^ 0x5F5A)

    for k in range(1, args.iters + 1):
        # 每轮只扰动 subset 个参数（其余固定）——见文件头「为什么要小扰动」
        if args.subset and args.subset < len(names):
            pick = set(rng.sample(names, args.subset))
        else:
            pick = set(names)
        delta = {n: ((1.0 if rng.random() < 0.5 else -1.0) if n in pick else 0.0)
                 for n in names}
        c = _cvec(theta, pick, args.rel)
        tp = {n: (_clamp(n, theta[n] + c[n] * delta[n]) if n in pick else theta[n])
              for n in names}
        tm = {n: (_clamp(n, theta[n] - c[n] * delta[n]) if n in pick else theta[n])
              for n in names}
        wp, lp = evaluate(cfg, tp, gids)
        wm, lm = evaluate(cfg, tm, gids)
        s = 1.0 if (wp - lp) >= (wm - lm) else -1.0
        a_k = args.a0 / (k ** 0.6)
        theta = {n: (_clamp(n, theta[n] + a_k * c[n] * delta[n] * s) if n in pick
                     else theta[n]) for n in names}
        moved = sum(1 for n in names if abs(theta[n] - float(PARAMS[n].default)) > 1e-9)
        line = ("轮 %2d: J+=%+d J-=%+d 方向=%+d 步长=%.2f 本轮扰动=%d 个 偏离默认=%d 用时=%.0fs"
                % (k, wp - lp, wm - lm, int(s), a_k, len(pick), moved, time.time() - t0))
        if k % args.check_every == 0 or k == args.iters:
            w, l = evaluate(cfg, theta, gids)
            if (w - l) > best[0]:
                best = (w - l, dict(theta))
            line += "  | 实测 J=%+d（当前最优 %+d）" % (w - l, best[0])
        print(line, flush=True)
        hist.append({"iter": k, "jp": wp - lp, "jm": wm - lm, "step": a_k})

    print("\n搜索 gid 集上的最优：净胜场 %+d / %d 局" % (best[0], 2 * args.gids))
    bt = best[1] or {}
    if not bt:
        print("  没有任何偏离默认的 θ 优于基线 → 保持默认（这本身是有价值的结论）")
    spec = "params:" + ",".join("%s=%g" % (k2, v) for k2, v in sorted(bt.items()))
    print("  规格：%s" % (spec if bt else "ai"))

    # ---- 复测：换 gid 段 + 换 seed（否则就是拿训练集当结论）----
    print("\n=== 复测（另一批 gid + seed %d）===" % args.verify_seed)
    cfg2 = _mk_cfg(args.data, args.verify_seed, args.deck, args.max_rounds)
    SP._init_worker(cfg2)
    vg = list(range(20000, 20000 + args.verify_gids))
    w, l = evaluate(cfg2, bt, vg)
    n = w + l
    lo, hi = (0.0, 0.0)
    if n:
        import math
        p = w / n
        z = 1.96
        den = 1 + z * z / n
        ctr = (p + z * z / (2 * n)) / den
        half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
        lo, hi = max(0.0, ctr - half), min(1.0, ctr + half)
    print("  %d:%d  胜率 %.1f%%  95%%CI [%.1f%%, %.1f%%]  n_eff=%d"
          % (w, l, 100.0 * (w / n if n else 0), 100 * lo, 100 * hi, n))
    verdict = ("落地：复测显著为正" if n and lo > 0.5 else
               "不落地：复测 CI 含 50%（搜索过拟合到训练 gid 段）" if n else "样本不足")
    print("  判定：%s" % verdict)

    if bt:
        out = {"params": bt, "spec": spec, "search_j": best[0],
               "verify": {"wins": w, "losses": l, "ci": [lo, hi], "verdict": verdict},
               "history": hist, "tunables": len(names), "gids": args.gids,
               "seed": args.seed, "verify_seed": args.verify_seed}
        os.makedirs(os.path.dirname(args.out), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(out, fh, ensure_ascii=False, indent=2)
        print("  结果写入 %s" % args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
