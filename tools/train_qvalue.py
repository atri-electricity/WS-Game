# -*- coding: utf-8 -*-
"""候选级 **Q 模型**：学「这个候选通向胜利的概率」，而不是「专家会选什么」。

与已有两条路的区别（都在文档里有结论）：
  * `train_policy.py --label chosen` —— 行为克隆，上限=专家（实测最多追平手工）；
  * `train_value.py` —— **局面级**价值（`global_features`），实测掺进决策越多越差
    （补充四十一：w 0.2/0.5/1.0 → 52.5%/43.2%/40.5%），根因是**局面级特征分不出相邻候选**。
  * 本脚本 —— **候选级**：输入 `g ⊕ cand_f`（与 `ai_distill.py` 推理端完全一致），
    标签 = **该决策方最终是否获胜**（`winner`）。同一决策点的所有候选共享标签，
    所以候选特征的系数**就是**排序依据 ✓ 不依赖专家、不依赖手工价值口径。

输出格式与 `policy_*.json` 相同（`{point, w, dim, meta}`）⇒ `distill:ws/qvalue_main.json`
直接可用，推理端零改动。

用法：
  python tools/train_qvalue.py --data train_data/self_v9 --point main --epochs 6
  python tools/train_qvalue.py --data train_data/self_v9 --point attack --epochs 6
"""
from __future__ import annotations

import argparse
import glob
import gzip
import io
import json
import math
import os
import random
import sys
import time
from typing import Iterator, List, Sequence, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

from ws import features                                     # noqa: E402


def iter_files(data: Sequence[str]) -> List[str]:
    out: List[str] = []
    for d in data:
        if os.path.isdir(d):
            out += sorted(glob.glob(os.path.join(d, "**", "*.jsonl.gz"), recursive=True))
        else:
            out += sorted(glob.glob(d))
    return sorted(set(out))


def stream(files: Sequence[str], point: str, max_records: int = 0,
           label: str = "outcome") -> Iterator[Tuple[List[float], float, int, int]]:
    """产出 (x, y, n_cands, gid)：x = g ⊕ cand_f（每个候选一行）。

    label="outcome"：y = 该方**整局**是否获胜（同点内所有候选共享标签 ⇒ 只能学到相关）；
    label="cf"     ：y = 该候选**自己的**反事实胜率（`cands[i]["win"]`，执行它再打到终局）
                     —— 只对有 `win` 的候选产出行，标签独立 ⇒ 因果方向。
    """
    for f in files:
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if rec.get("type") == "match" or rec.get("point") != point:
                    continue
                cands = rec.get("cands") or []
                if len(cands) < 2:
                    continue
                g, side, win = rec.get("g"), rec.get("side"), rec.get("winner")
                if not g or win is None or not side:
                    continue
                y_shared = 1.0 if side == win else 0.0
                gid = int(rec.get("gid", 0))
                gf = [float(v) for v in g]
                for c in cands:
                    fv = c.get("f")
                    if not fv:
                        continue
                    if label == "cf":
                        _w = c.get("win")
                        if _w is None:
                            continue
                        y = float(_w)
                    else:
                        y = y_shared
                    x = gf + [float(v) for v in fv]
                    yield x, y, len(cands), gid


def sigmoid(z: float) -> float:
    if z < -30.0:
        return 1e-13
    if z > 30.0:
        return 1.0 - 1e-13
    return 1.0 / (1.0 + math.exp(-z))


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", nargs="+", required=True)
    ap.add_argument("--point", default="main", choices=["main", "attack"])
    ap.add_argument("--out", default="")
    ap.add_argument("--epochs", type=int, default=6)
    ap.add_argument("--lr", type=float, default=0.05)
    ap.add_argument("--l2", type=float, default=1e-5)
    ap.add_argument("--val-mod", type=int, default=10)
    ap.add_argument("--max-records", type=int, default=0)
    ap.add_argument("--label", default="outcome", choices=["outcome", "cf"],
                    help="outcome=该方整局胜负（同点共享）；cf=候选各自的反事实胜率")
    ap.add_argument("--seed", type=int, default=20260910)
    args = ap.parse_args(argv)

    files = iter_files(args.data)
    if not files:
        print("没有找到数据文件：%s" % args.data)
        return 1
    out = args.out or os.path.join(_ROOT, "ws", "qvalue_%s.json" % args.point)

    # 维度 = 全局 + 候选（与推理端 `_encode` 的拼接口径一致）
    gn = len(features.GLOBAL_NAMES)
    cn = len(features.MAIN_CAND_NAMES if args.point == "main"
             else features.ATK_CAND_NAMES)
    dim = gn + cn
    print("数据 %d 个分片｜point=%s｜dim = %d（全局 %d + 候选 %d）"
          % (len(files), args.point, dim, gn, cn))

    w = [0.0] * dim
    b = 0.0
    best = (0.0, list(w), b)
    t0 = time.time()
    for epoch in range(1, args.epochs + 1):
        n_tr = n_va = hit_va = 0
        loss = 0.0
        for x, y, _nc, gid in stream(files, args.point, args.max_records, args.label):
            if len(x) != dim:
                continue
            is_val = bool(args.val_mod) and (gid % args.val_mod == 0)
            p = sigmoid(sum(wi * xi for wi, xi in zip(w, x)) + b)
            if is_val:
                n_va += 1
                if (p >= 0.5) == bool(y):
                    hit_va += 1
                continue
            loss += -(y * math.log(p + 1e-12) + (1 - y) * math.log(1 - p + 1e-12))
            g_ = p - y
            lr = args.lr / (1.0 + 0.1 * epoch)
            for i, xi in enumerate(x):
                if xi:
                    w[i] -= lr * (g_ * xi + args.l2 * w[i])
            b -= lr * g_
            n_tr += 1
        va = hit_va / n_va if n_va else 0.0
        print("  epoch %d/%d  loss=%.4f  train=%d  val_acc=%.4f(%d)  %.0fs"
              % (epoch, args.epochs, loss / max(1, n_tr), n_tr, va, n_va,
                 time.time() - t0), flush=True)
        if va > best[0]:
            best = (va, list(w), b)

    va, w, b = best
    obj = {"point": args.point, "dim": dim, "w": [round(v, 6) for v in w],
           "b": round(b, 6),
           "meta": {"label": args.label, "samples": n_tr, "val_samples": n_va,
                    "epochs": args.epochs, "lr": args.lr, "l2": args.l2,
                    "val_acc": round(va, 4), "seconds": round(time.time() - t0, 1),
                    "global_dim": gn, "cand_dim": cn,
                    "files": [os.path.basename(f) for f in files]}}
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
    print("模型写入 %s（val_acc=%.4f）" % (out, va))

    # 候选特征权重里最大的几维（候选部分 = 排序依据）
    cw = sorted(range(gn, dim), key=lambda i: -abs(w[i]))[:8]
    names = list(features.MAIN_CAND_NAMES if args.point == "main"
                 else features.ATK_CAND_NAMES)
    print("候选侧权重最大 8 维：%s"
          % ", ".join("%s=%.3f" % (names[i - gn], w[i]) for i in cw))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
