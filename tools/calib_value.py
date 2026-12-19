# -*- coding: utf-8 -*-
"""价值模型**校准**：把模型输出的概率压平问题修掉，且**推理端零改动**。

发现的症状（`tools/eval_value_models.py`）：
  六个模型的 AUC 有 **0.81**（排序能力不差）、校准曲线**完全单调**，
  但 **ece 0.16~0.18** —— 典型表现：预测 0.15 的桶里实际胜率 0.36，预测 0.85 的桶实际 0.85+。
即 sigmoid 输出被**系统性压向中间**（逻辑回归在类不平衡 + L2 下的常见现象）。

为什么这要紧：`ws/simulate.py::learned_state_value` 直接把它当价值用：
    (sigmoid(z) − 0.5) × 20
⇒ 概率不准 = **价值尺度不准** ⇒ 在胜负未分的中盘，不同候选的价值差被压缩，排序失去信号
（对照：`+learned` 完全替代手工时 A/B **30.5%**，`+learnedblend` 46.5%）。

校准做法（Platt scaling，2 个参数）：拟合 a、c 使 `sigmoid(a·z + c)` 的 BCE 最小。
关键：它**可以折进权重** ——
    sigmoid(a·(w·x + b) + c) = sigmoid((a·w)·x + (a·b + c))
所以输出仍是同一格式 `{w, b, meta}`，`ai_distill` / `learned_state_value` / `+lpath` 都不用改。

用法：
  python tools/calib_value.py --model ws/value_v44.json --data train_data/self_v8 \
      --out ws/value_v44_cal.json
"""
import argparse
import glob
import gzip
import io
import json
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")


def iter_files(data):
    out = []
    for d in data:
        if os.path.isdir(d):
            out += sorted(glob.glob(os.path.join(d, "**", "*.jsonl.gz"), recursive=True))
        else:
            out += sorted(glob.glob(d))
    return sorted(set(out))


def sigmoid(z):
    if z < -30.0:
        return 1e-13
    if z > 30.0:
        return 1.0 - 1e-13
    return 1.0 / (1.0 + math.exp(-z))


def collect_z(files, w, b, val_mod):
    """验证侧的 (z, y)：z = w·x + b。"""
    dim = len(w)
    out = []
    for f in files:
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if rec.get("type") == "match":
                    continue
                g, side, win = rec.get("g"), rec.get("side"), rec.get("winner")
                if not g or win is None or not side or len(g) < dim:
                    continue
                if val_mod and (int(rec.get("gid", 0)) % val_mod) != 0:
                    continue
                x = [float(v) for v in g[:dim]]
                out.append((sum(wi * xi for wi, xi in zip(w, x)) + b,
                            1.0 if side == win else 0.0))
    return out


def fit_platt(samples, epochs=400, lr=0.05, l2=1e-6):
    """在 z 上拟合 a、c（牛顿太麻烦，2 参数用带动量的 GD 足够快）。"""
    a, c = 1.0, 0.0
    va = vc = 0.0
    n = len(samples)
    for ep in range(epochs):
        ga = gc = 0.0
        for z, y in samples:
            p = sigmoid(a * z + c)
            d = p - y
            ga += d * z
            gc += d
        ga = ga / n + l2 * a
        gc = gc / n
        va = 0.9 * va - lr * ga
        vc = 0.9 * vc - lr * gc
        a += va
        c += vc
    return a, c


def metrics(samples, a=1.0, c=0.0):
    n = len(samples)
    hit = 0
    ece = 0.0
    buckets = [[0, 0.0, 0.0] for _ in range(10)]
    for z, y in samples:
        p = sigmoid(a * z + c)
        if (p >= 0.5) == bool(y):
            hit += 1
        k = min(9, max(0, int(p * 10)))
        buckets[k][0] += 1
        buckets[k][1] += p
        buckets[k][2] += y
    for cnt, sp, sy in buckets:
        if cnt:
            ece += cnt * abs(sp / cnt - sy / cnt)
    return hit / n if n else float("nan"), (ece / n if n else float("nan"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--data", nargs="+", default=["train_data/self_v8"])
    ap.add_argument("--val-mod", type=int, default=10)
    ap.add_argument("--out", default="")
    ap.add_argument("--epochs", type=int, default=400)
    ap.add_argument("--lr", type=float, default=0.05)
    args = ap.parse_args()

    obj = json.load(open(args.model, encoding="utf-8"))
    w = [float(v) for v in obj.get("w") or []]
    b = float(obj.get("b", 0.0))
    files = iter_files(args.data)
    print("模型 %s（dim=%d）｜数据 %d 个分片｜验证侧 gid %% %d == 0"
          % (os.path.basename(args.model), len(w), len(files), args.val_mod))

    samples = collect_z(files, w, b, args.val_mod)
    print("样本 %d（正例 %.3f）" % (len(samples), sum(y for _z, y in samples) / max(1, len(samples))))

    acc0, ece0 = metrics(samples)
    a, c = fit_platt(samples, args.epochs, args.lr)
    acc1, ece1 = metrics(samples, a, c)
    print("校准前：acc=%.4f  ece=%.4f" % (acc0, ece0))
    print("拟合：a=%.4f  c=%+.4f" % (a, c))
    print("校准后：acc=%.4f  ece=%.4f  ⇒ ece %s%.1f%%"
          % (acc1, ece1, "降 " if ece1 < ece0 else "升 ",
             100.0 * abs(ece0 - ece1) / max(1e-9, ece0)))

    if not args.out:
        print("（未指定 --out，不写文件）")
        return 0
    new = {"w": [round(v * a, 8) for v in w],
           "b": round(b * a + c, 8),
           "meta": dict(obj.get("meta") or {},
                        calib={"a": round(a, 6), "c": round(c, 6),
                               "src": os.path.basename(args.model),
                               "acc_before": round(acc0, 4), "ece_before": round(ece0, 4),
                               "acc_after": round(acc1, 4), "ece_after": round(ece1, 4),
                               "n_val": len(samples)})}
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(new, fh, ensure_ascii=False, indent=2)
    print("写入 %s（权重已折叠校准参数，推理端无需改动）" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
