# -*- coding: utf-8 -*-
"""价值函数回归：从自对弈数据学「局面 → 胜率」。

与 `train_policy.py` 的区别（这是关键）：

    train_policy.py   学「**专家会选什么**」——listwise 打分，标签是 chosen，
                      本质是行为克隆，上限就是专家本身（实测修掉泄漏后
                      43.8%~51.5%，最多追平手工）。
    train_value.py    学「**这个局面通向胜利的概率**」——标签是整局胜负，
                      不依赖任何专家意见。这才是模拟/搜索路线真正需要的东西：
                      `ws/simulate.py:state_value` 一直是人工设计的（力量差÷1000、
                      手牌×2…），只比手工评分多一种写法，所以搜索没有增量价值
                      （+sim 52.5%、2 步前瞻 61.7% 全部不优于纯手工）。

    样本： x = global_features(game, player)（31 维，做决策那一方的视角，已归一化）
           y = 1 if rec["side"] == rec["winner"] else 0
    模型： 逻辑回归（SGD + L2），纯标准库
    输出： ws/value_model.json = {w, b, meta}
           推理端把 (sigmoid(w·x + b) − 0.5) × 20 当作 ±10 量纲的局面价值。

用法：
    python tools/train_value.py --data train_data/self_v6 --out ws/value_model.json --epochs 6
"""
from __future__ import annotations

import argparse
import glob
import gzip
import json
import math
import os
import random
import sys
import time
from typing import Iterator, List, Sequence, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)


def iter_files(data: Sequence[str]) -> List[str]:
    out: List[str] = []
    for d in data:
        if os.path.isdir(d):
            out += sorted(glob.glob(os.path.join(d, "**", "*.jsonl.gz"),
                                    recursive=True))
        else:
            out += sorted(glob.glob(d))
    return sorted(set(out))

def stream(data: Sequence[str], limit: int = 0) -> Iterator[Tuple[List[float], int, int]]:
    """产出 (x, y, gid)：x = 全局特征，y = 这一方最终是否获胜。

    带上 gid 是为了**按局划分验证集**：同一局的多条决策高度相关，若随机抽样，
    同局样本会同时落在训练与验证两侧，val_acc 会虚高（这正是 train_policy.py
    用 `gid % val_mod` 的原因）。
    """
    for f in iter_files(data):
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if rec.get("type") == "match":
                    continue
                x = rec.get("g")
                side = rec.get("side")
                win = rec.get("winner")
                if not x or win is None or not side:
                    continue          # 老数据没有 side，跳过
                xv = [float(v) for v in x]
                if limit:
                    xv = xv[:limit]
                yield (xv, 1 if side == win else 0, int(rec.get("gid", 0)))

def sigmoid(z: float) -> float:
    if z < -30.0:
        return 0.0
    if z > 30.0:
        return 1.0
    return 1.0 / (1.0 + math.exp(-z))


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", nargs="+", required=True)
    ap.add_argument("--out", default=os.path.join(_ROOT, "ws", "value_model.json"))
    ap.add_argument("--epochs", type=int, default=6)
    ap.add_argument("--lr", type=float, default=0.05)
    ap.add_argument("--l2", type=float, default=1e-5)
    ap.add_argument("--val-mod", type=int, default=10,
                    help="gid %% val_mod 的样本留作验证（按文件切分不靠谱：同一局的多条决策高度相关）")
    ap.add_argument("--max-records", type=int, default=0, help="0=不限（调试用）")
    ap.add_argument("--dim", type=int, default=0,
                    help="只用前 N 维特征（0=全部）。新特征按约定追加在末尾，"
                         "所以截断后正好等于「加这批特征之前」的模型 —— "
                         "用于同一批数据、只差新增维度的对照实验")
    ap.add_argument("--seed", type=int, default=11)
    args = ap.parse_args(argv)

    files = iter_files(args.data)
    if not files:
        print("没有找到数据文件：%s" % args.data)
        return 1
    print("数据文件 %d 个" % len(files))

    # 先扫一遍维度与样本量
    dim = 0
    for x, _y, _g in stream(files[:1], args.dim):
        dim = len(x)
        break
    if not dim:
        print("样本为空")
        return 1
    print("特征维度 %d" % dim)

    rnd = random.Random(args.seed)
    w = [0.0] * dim
    b = 0.0

    def predict(x: Sequence[float]) -> float:
        return sigmoid(sum(wi * xi for wi, xi in zip(w, x)) + b)

    t0 = time.time()
    best = (-1.0, list(w), b)
    for epoch in range(1, args.epochs + 1):
        n_tr = n_va = hit_va = 0
        loss = 0.0
        for x, y, gid in stream(files, args.dim):
            # 按 gid 划分：同一局的全部决策要么都在验证侧、要么都在训练侧
            is_val = bool(args.val_mod) and (gid % args.val_mod == 0)
            if is_val:
                n_va += 1
                p = predict(x)
                if (p >= 0.5) == bool(y):
                    hit_va += 1
                continue
            if args.max_records and n_tr >= args.max_records:
                continue
            p = predict(x)
            loss += -(y * math.log(p + 1e-12) + (1 - y) * math.log(1 - p + 1e-12))
            g = p - y
            lr = args.lr / (1.0 + 0.1 * epoch)
            for i, xi in enumerate(x):
                if xi:
                    w[i] -= lr * (g * xi + args.l2 * w[i])
            b -= lr * g
            n_tr += 1
        va = hit_va / n_va if n_va else 0.0
        print("  epoch %d/%d  loss=%.4f  train=%d  val_acc=%.4f(%d)  %.0fs"
              % (epoch, args.epochs, loss / max(1, n_tr), n_tr, va, n_va,
                 time.time() - t0), flush=True)
        if va > best[0]:
            best = (va, list(w), b)

    va, w, b = best
    out = {"w": [round(v, 6) for v in w], "b": round(b, 6),
           "meta": {"dim": dim, "epochs": args.epochs, "lr": args.lr,
                    "l2": args.l2, "val_acc": round(va, 4),
                    "seconds": round(time.time() - t0, 1),
                    "files": [os.path.basename(f) for f in files]}}
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)
    print("模型写入 %s（val_acc=%.4f）" % (args.out, va))
    # 权重绝对值 top 8，看看模型在依赖哪些局面量
    order = sorted(range(dim), key=lambda i: -abs(w[i]))[:8]
    print("权重最大的 8 维: %s" % ", ".join("#%d=%.3f" % (i, w[i]) for i in order))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
