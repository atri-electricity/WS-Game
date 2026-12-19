# -*- coding: utf-8 -*-
"""价值模型评估：**不只看准确率** —— 加 AUC 与校准曲线。

为什么需要：现有六个模型的 held-out `val_acc` 都挤在 0.65~0.69，单看这个数分不出高下；
而"能不能区分胜负局面"（AUC，对阈值不敏感）与"预测概率是否可信"（校准曲线）才是
模拟/搜索路线真正依赖的性质 —— `state_value` 用的是模型输出的**连续值**，不是 0/1 分类。

指标：
  acc     阈值 0.5 的分类准确率（与训练器口径一致，用于自检）
  auc     排序能力：随机取一个胜局样本与一个负局样本，模型给胜局更高分的概率
  ece     期望校准误差：|预测均值 − 实际胜率| 按桶加权的平均（越小越好）
  校准表  10 桶：每桶的（平均预测, 实际胜率, 样本数）—— 单调才算"概率可信"
  单调性  Spearman 相关（桶序 vs 实际胜率）

用法：python tools/eval_value_models.py [--data train_data/self_v8] [--val-mod 10]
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


def load_samples(files, dim_limit, val_mod):
    """产出 (x, y)：只取验证侧（gid % val_mod == 0）——与训练器的划分口径一致。"""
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
                if not g or win is None or not side:
                    continue
                if val_mod and (int(rec.get("gid", 0)) % val_mod) != 0:
                    continue
                x = [float(v) for v in (g[:dim_limit] if dim_limit else g)]
                yield x, (1 if side == win else 0)


def sigmoid(z):
    if z < -30.0:
        return 0.0
    if z > 30.0:
        return 1.0
    return 1.0 / (1.0 + math.exp(-z))


def auc(pairs):
    """AUC = P(正例得分 > 负例得分)（用秩和公式，含并列按 0.5 计）。"""
    pos = [s for s, y in pairs if y == 1]
    neg = [s for s, y in pairs if y == 0]
    if not pos or not neg:
        return float("nan")
    allv = sorted((s, y) for s, y in pairs)
    ranks, i = {}, 0
    r = 1.0
    while i < len(allv):
        j = i
        while j + 1 < len(allv) and allv[j + 1][0] == allv[i][0]:
            j += 1
        avg = (r + (r + (j - i))) / 2.0
        for k in range(i, j + 1):
            ranks[k] = avg
        r += (j - i + 1)
        i = j + 1
    s_pos = sum(ranks[k] for k, (s, y) in enumerate(allv) if y == 1)
    n1, n0 = len(pos), len(neg)
    return (s_pos - n1 * (n1 + 1) / 2.0) / (n1 * n0)


def spearman(a, b):
    n = len(a)
    if n < 3:
        return float("nan")

    def rank(v):
        order = sorted(range(n), key=lambda i: v[i])
        rk = [0.0] * n
        for pos, idx in enumerate(order):
            rk[idx] = float(pos)
        return rk
    ra, rb = rank(a), rank(b)
    ma, mb = sum(ra) / n, sum(rb) / n
    num = sum((ra[i] - ma) * (rb[i] - mb) for i in range(n))
    da = math.sqrt(sum((x - ma) ** 2 for x in ra))
    db = math.sqrt(sum((x - mb) ** 2 for x in rb))
    return num / (da * db) if da and db else float("nan")


def evaluate(model_path, files, val_mod, limit=0):
    obj = json.load(open(model_path, encoding="utf-8"))
    w = [float(v) for v in obj.get("w") or []]
    b = float(obj.get("b", 0.0))
    dim = len(w)
    pairs = []
    buckets = [[0, 0.0, 0.0] for _ in range(10)]     # [n, sum_p, sum_y]
    hit = n = 0
    for x, y in load_samples(files, 0, val_mod):
        if len(x) < dim:
            continue
        p = sigmoid(sum(wi * xi for wi, xi in zip(w, x)) + b)
        pairs.append((p, y))
        n += 1
        if (p >= 0.5) == bool(y):
            hit += 1
        k = min(9, max(0, int(p * 10)))
        buckets[k][0] += 1
        buckets[k][1] += p
        buckets[k][2] += y
        if limit and n >= limit:
            break
    acc = hit / n if n else float("nan")
    ece = 0.0
    rows = []
    for k, (cnt, sp, sy) in enumerate(buckets):
        if cnt:
            mp, my = sp / cnt, sy / cnt
            ece += cnt * abs(mp - my)
            rows.append((k, cnt, mp, my))
    ece = ece / n if n else float("nan")
    mid = [r[2] for r in rows]
    act = [r[3] for r in rows]
    return {"path": os.path.basename(model_path), "dim": dim, "n": n,
            "acc": acc, "auc": auc(pairs), "ece": ece,
            "mono": spearman(mid, act), "rows": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", nargs="+", default=["train_data/self_v8"])
    ap.add_argument("--val-mod", type=int, default=10)
    ap.add_argument("--limit", type=int, default=0, help="每条模型最多评估多少样本（0=全部）")
    ap.add_argument("--models", nargs="+", default=[])
    args = ap.parse_args()

    files = iter_files(args.data)
    models = args.models or sorted(glob.glob(os.path.join(ROOT, "ws", "value*.json")))
    if not files or not models:
        print("没有数据或模型"); return 1
    print("数据 %d 个分片｜验证侧 = gid %% %d == 0｜模型 %d 个\n"
          % (len(files), args.val_mod, len(models)))
    print("%-22s %-5s %-7s %-7s %-7s %-7s" % ("模型", "dim", "acc", "auc", "ece", "单调"))
    results = []
    for m in models:
        try:
            r = evaluate(m, files, args.val_mod, args.limit)
        except Exception as e:
            print("%-22s 读取失败：%s" % (os.path.basename(m), e))
            continue
        results.append(r)
        print("%-22s %-5d %-7.4f %-7.4f %-7.4f %-7.3f"
              % (r["path"], r["dim"], r["acc"], r["auc"], r["ece"], r["mono"]))
    if results:
        best = max(results, key=lambda r: (r["auc"] if r["auc"] == r["auc"] else -1))
        print("\nAUC 最高：%s（%.4f）" % (best["path"], best["auc"]))
        print("\n校准表（AUC 最高者）：桶 = 预测概率区间")
        for k, cnt, mp, my in best["rows"]:
            print("  [%.1f,%.1f)  n=%-7d 预测 %.3f  实际 %.3f  %s"
                  % (k / 10, (k + 1) / 10, cnt, mp, my, "█" * int(my * 40)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
