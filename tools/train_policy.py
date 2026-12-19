# -*- coding: utf-8 -*-
"""策略打分模型训练（纯 Python，无 numpy 依赖）。

任务：给定一个候选集合，学习打分函数 s(x) = w·x，使 argmax 等于专家选择。
  损失：softmax 交叉熵（conditional logit / listwise，每次决策只有一个正例）
  优化：Adam + L2 正则

标签来源（--label）：
  chosen   数据自带的专家选择（默认；专家=启发式 AIController，见 tools/selfplay.py）
  llm      使用 LLM 标注覆盖后的选择（tools/llm_label.py 产出，写回 rec["llm_chosen"]）

输出：两个独立模型（候选特征维度不同）
  ws/policy_main.json    主阶段决策打分器   dim = 31 + 45 = 76
  ws/policy_attack.json  攻击宣言打分器     dim = 31 + 29 = 60
推理端见 ws/ai_distill.py（纯标准库点积，零依赖）。

用法：
  # 1) 采集数据（约 2 分钟 / 1000 局）
  python tools/selfplay.py --matches 1000 --workers 8 --record --out train_data/self_v1
  # 2) 训练
  python tools/train_policy.py --data train_data/self_v1 --epochs 8
  # 3) 对照评估（蒸馏 AI vs 启发式基线）
  python tools/selfplay.py --matches 400 --a distill:ws/policy_main.json --b ai --balanced-start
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
from operator import mul
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from ws import features


# ---------------------------------------------------------------- 数据
def iter_files(data: Sequence[str]) -> List[str]:
    """展开输入为分片文件列表（接受目录、glob、单文件）。"""
    out: List[str] = []
    for d in data:
        if os.path.isdir(d):
            out.extend(sorted(glob.glob(os.path.join(d, "*.jsonl.gz"))))
        elif any(ch in d for ch in "*?["):
            out.extend(sorted(glob.glob(d)))
        elif os.path.isfile(d):
            out.append(d)
    return out


def stream_records(files: Sequence[str], point: str,
                   label: str = "chosen") -> Iterator[dict]:
    """流式产出某个决策点的样本（不把整份数据读进内存）。"""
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
                if label == "llm":
                    y = rec.get("llm_chosen")
                    if y is None:
                        continue                      # 未标注的样本跳过
                elif label == "win":
                    # 终局胜负标签：候选里「应用它再打到终局能赢」的那些算正例。
                    # 数据由 tools/probe_outcome_metric.py 采集（cands[i]["win"]）。
                    _ws = [c.get("win") for c in cands]
                    if sum(1 for _v in _ws if isinstance(_v, (int, float))) < 2:
                        continue
                    y = max(range(len(_ws)),
                            key=lambda _i: (_ws[_i]
                                            if isinstance(_ws[_i], (int, float))
                                            else -1e9))
                    rec["_y"] = y
                elif label == "dv":
                    # 结果型标签：候选里 ΔV 最高的那个（反事实模拟给出的「最优动作」）。
                    # 数据来自 `tools/probe_candval.py`：每条记录的 cands[i]["dv"] 是该候选
                    # 推进 SIM_STEPS 步后的局面价值差。与「老师选了什么」无关，
                    # 因此不存在 heur_is_choice 那种「特征即标签」的泄漏。
                    _dvs = [c.get("dv") for c in cands]
                    if sum(1 for _d in _dvs if isinstance(_d, (int, float))) < 2:
                        continue                      # 可比较的候选不足 → 跳过
                    y = max(range(len(_dvs)),
                            key=lambda _i: (_dvs[_i] if isinstance(_dvs[_i], (int, float))
                                            else -1e9))
                    rec["_heur"] = rec.get("chosen")   # 保留 AI 实际选择，便于诊断
                else:
                    y = rec.get("chosen")
                if not isinstance(y, int) or not (0 <= y < len(cands)):
                    continue
                rec["_y"] = y
                yield rec
    return


# 训练时置零的列（point -> [(kind, k)]）。`--drop` 指定，见 `resolve_drop`。
_DROP: Dict[str, list] = {}


def resolve_drop(point: str, drops: Sequence[str]) -> List[str]:
    """解析 `--drop`：支持精确名与前缀通配（`heur_*`）。返回实际命中的特征名。

    为什么是「置零列」而不是「删列」：推理端 `ws/ai_distill.py::_encode` 直接拼
    `global_features + *_candidate_features`，列数与顺序必须和训练时一致；
    置零等价于让这些特征永远贡献 0，但模型文件仍与现有推理端兼容。

    典型用法：`--drop heur_is_choice`。该特征的含义是「这个候选是不是启发式会选的」，
    而默认标签 `chosen` 就是「启发式实际选了哪个」——两者是同一个东西，模型只要
    学这一维就拿到 val_acc=1.0（实测），对强度零贡献（distill vs ai 仅 53.8%）。
    """
    gnames = list(features.GLOBAL_NAMES)
    cnames = list(features.MAIN_CAND_NAMES if point == "main"
                  else features.ATK_CAND_NAMES)
    plan, hit = [], []
    for pat in drops or []:
        pat = pat.strip()
        if not pat:
            continue
        for kind, names in (("g", gnames), ("c", cnames)):
            for k, nm in enumerate(names):
                ok = nm.startswith(pat[:-1]) if pat.endswith("*") else (nm == pat)
                if ok:
                    plan.append((kind, k))
                    hit.append(nm)
    _DROP[point] = plan
    return sorted(set(hit))


# 训练期标准化状态（列均值/标准差）。保存时折进权重，推理端不需要知道。
_STD: Dict[str, Optional[list]] = {"mu": None, "sd": None}


def accumulate_std(files: Sequence[str], point: str, label: str) -> None:
    """统计训练集**所有候选行**的逐列均值/标准差（用于标准化）。

    为什么按候选行而不是按决策点统计：打分是在**候选之间**比较，
    标准化要消除的正是候选行的量纲差异。
    """
    n = 0
    s = None
    sq = None
    for rec in stream_records(files, point, label):
        X, _y = build_xy(rec, point)
        for row in X:
            if s is None:
                s = [0.0] * len(row)
                sq = [0.0] * len(row)
            for i, v in enumerate(row):
                s[i] += v
                sq[i] += v * v
            n += 1
    if not s or n == 0:
        _STD["mu"] = _STD["sd"] = None
        return
    mu = [v / n for v in s]
    sd = []
    for i in range(len(mu)):
        var = sq[i] / n - mu[i] * mu[i]
        sd.append(var ** 0.5 if var > 0 else 0.0)
    _STD["mu"], _STD["sd"] = mu, sd
    nz = sum(1 for v in sd if v > 1e-12)
    print("  标准化统计：%d 行，%d/%d 列为非常数列（常数列权重置 0）" % (n, nz, len(sd)))


def apply_std(X: List[List[float]]) -> List[List[float]]:
    """对候选行做 (x-μ)/σ；未启用标准化时原样返回。"""
    mu, sd = _STD["mu"], _STD["sd"]
    if mu is None or sd is None:
        return X
    for row in X:
        for i in range(min(len(row), len(mu))):
            if sd[i] > 1e-12:
                row[i] = (row[i] - mu[i]) / sd[i]
    return X


def fold_std(w: List[float]) -> List[float]:
    """把标准化折进权重：w'_i = w_i/σ_i（推理端 `score(x)=w·x` 保持不变）。"""
    sd = _STD["sd"]
    if sd is None:
        return list(w)
    return [(w[i] / sd[i]) if (i < len(sd) and sd[i] > 1e-12) else 0.0
            for i in range(len(w))]


def build_xy(rec: dict, point: str) -> Tuple[List[List[float]], int]:
    """全局特征 + 候选特征拼接成 (X, y)。

    候选段的列偏移用**本条记录自己的 `g` 长度**算（而非当前 GLOBAL_DIM）：
    老数据（31 维全局）与新数据（57 维）混用时索引才不会错位。
    """
    g = rec.get("g") or []
    off = len(g)
    X = [list(g) + list(c.get("f") or []) for c in rec["cands"]]
    plan = _DROP.get(point)
    if plan:
        for row in X:
            for kind, k in plan:
                i = k if kind == "g" else off + k
                if 0 <= i < len(row):
                    row[i] = 0.0
    return X, int(rec["_y"])


# ---------------------------------------------------------------- 模型
def dot(w: Sequence[float], x: Sequence[float]) -> float:
    return sum(map(mul, w, x))


class LinearScorer:
    """线性打分器 + Adam 优化（纯 Python）。"""

    def __init__(self, dim: int, lr: float = 0.01, l2: float = 1e-5,
                 beta1: float = 0.9, beta2: float = 0.999, eps: float = 1e-8):
        self.dim = int(dim)
        self.w = [0.0] * self.dim
        self.lr = float(lr)
        self.l2 = float(l2)
        self.b1, self.b2, self.eps = beta1, beta2, eps
        self._m = [0.0] * self.dim
        self._v = [0.0] * self.dim
        self._t = 0

    # ---- 前向 ----
    def scores(self, X: Sequence[Sequence[float]]) -> List[float]:
        w = self.w
        return [dot(w, x) for x in X]

    def predict(self, X: Sequence[Sequence[float]]) -> int:
        s = self.scores(X)
        best = 0
        for i in range(1, len(s)):
            if s[i] > s[best]:
                best = i
        return best

    # ---- 一步 SGD（softmax 交叉熵） ----
    def step(self, X: Sequence[Sequence[float]], y: int,
             weight: float = 1.0) -> float:
        s = self.scores(X)
        mx = max(s)
        exps = [math.exp(v - mx) for v in s]
        Z = sum(exps) or 1.0
        p = [e / Z for e in exps]

        dim = self.dim
        grad = [0.0] * dim
        for pi, x in zip(p, X):
            if pi < 1e-9:
                continue
            grad = [g + pi * xi for g, xi in zip(grad, x)]
        xy = X[y]
        # 数据梯度 = softmax 的 (p − onehot)，再乘样本权重（按胜负加权时用）
        grad = [g - xi for g, xi in zip(grad, xy)]
        if weight != 1.0:
            grad = [g * weight for g in grad]
        # L2 只约束权重本身，**不随样本权重缩放**
        if self.l2:
            lw = self.l2
            grad = [g + lw * wi for g, wi in zip(grad, self.w)]

        # Adam
        self._t += 1
        t = self._t
        b1, b2, eps, lr = self.b1, self.b2, self.eps, self.lr
        c1 = 1.0 - b1 ** t
        c2 = 1.0 - b2 ** t
        m, v, w = self._m, self._v, self.w
        new_w = [0.0] * dim
        for j in range(dim):
            gj = grad[j]
            mj = b1 * m[j] + (1.0 - b1) * gj
            vj = b2 * v[j] + (1.0 - b2) * gj * gj
            m[j] = mj
            v[j] = vj
            new_w[j] = w[j] - lr * (mj / c1) / (math.sqrt(vj / c2) + eps)
        self.w = new_w
        return -math.log(max(p[y], 1e-12))

    # ---- 持久化 ----
    def to_dict(self, point: str, meta: dict) -> dict:
        names = list(features.GLOBAL_NAMES)
        names += list(features.MAIN_CAND_NAMES if point == "main"
                      else features.ATK_CAND_NAMES)
        return {"point": point, "dim": self.dim, "w": [round(x, 6) for x in self.w],
                "b": 0.0, "feature_names": names, "meta": meta}




# ---------------------------------------------------------------- 回归（MSE）
def _ridge_solve(xtx, xty, lam: float):
    """解 (XᵀX + λI) w = Xᵀy（高斯消元 + 部分主元）。纯标准库，dim≈111 秒级。"""
    d = len(xty)
    a = [[xtx[i][j] + (lam if i == j else 0.0) for j in range(d)] + [xty[i]]
         for i in range(d)]
    for col in range(d):
        piv = max(range(col, d), key=lambda r: abs(a[r][col]))
        if abs(a[piv][col]) < 1e-12:
            continue
        a[col], a[piv] = a[piv], a[col]
        inv = 1.0 / a[col][col]
        row = a[col]
        for j in range(col, d + 1):
            row[j] *= inv
        for r in range(d):
            if r == col:
                continue
            f = a[r][col]
            if f == 0.0:
                continue
            ar = a[r]
            for j in range(col, d + 1):
                ar[j] -= f * row[j]
    return [a[i][d] for i in range(d)]


def train_point_mse(files: Sequence[str], point: str, args, key: str) -> Optional[dict]:
    """回归版训练：目标 = 候选的 dv（反事实价值）或 win（终局胜负）。"""
    dim = features.GLOBAL_DIM + (features.MAIN_CAND_DIM if point == "main"
                                 else features.ATK_CAND_DIM)
    print("\n=== 训练 %s 回归器（dim=%d，target=%s，MSE+岭）===" % (point, dim, key))
    n_all = 0
    for _ in stream_records(files, point, args.label):
        n_all += 1
    if n_all == 0:
        print("  没有可用样本（point=%s label=%s）" % (point, args.label))
        return None
    print("  决策点样本 %d" % n_all)
    if getattr(args, "standardize", 1):
        accumulate_std(files, point, args.label)

    xtx = [[0.0] * dim for _ in range(dim)]
    xty = [0.0] * dim
    n_rows = 0
    for rec in stream_records(files, point, args.label):
        if int(rec.get("gid", 0)) % args.val_mod == 0 if args.val_mod else False:
            continue                                   # 训练集
        cands = rec.get("cands") or []
        X, _y = build_xy(rec, point)
        tg = [(c.get(key) if isinstance(c.get(key), (int, float)) else None)
              for c in cands]
        if getattr(args, "target_norm", "dec") == "dec":
            # 点内 z-score：ΔV 的绝对尺度跨决策点差很多，全局 MSE 会被大数值决策点主导，
            # 而决策只需要「点内排序」正确。
            _vs = [t for t in tg if t is not None]
            if len(_vs) >= 2:
                _mu = sum(_vs) / len(_vs)
                _sd = (sum((v - _mu) ** 2 for v in _vs) / len(_vs)) ** 0.5
                if _sd > 1e-9:
                    tg = [None if t is None else (t - _mu) / _sd for t in tg]
        if getattr(args, "standardize", 1):
            X = apply_std(X)
        for row, t in zip(X, tg):
            if t is None:
                continue
            for i in range(dim):
                xi = row[i]
                if xi == 0.0:
                    continue
                xtx[i][i] += 0.0
                row_i = xtx[i]
                for j in range(dim):
                    row_i[j] += xi * row[j]
            for i in range(dim):
                xty[i] += row[i] * float(t)
            n_rows += 1
    if not n_rows:
        print("  没有可用候选行")
        return None
    print("  候选行 %d（dim=%d）" % (n_rows, dim))
    w = _ridge_solve(xtx, xty, float(getattr(args, "ridge", 1.0)))

    # 验证：按决策点算「argmax(w·x) == argmax(target)」的比例
    hit = tot = 0
    for rec in stream_records(files, point, args.label):
        if not (args.val_mod and int(rec.get("gid", 0)) % args.val_mod == 0):
            continue                                   # 只看验证集
        cands = rec.get("cands") or []
        X, _y = build_xy(rec, point)
        if getattr(args, "standardize", 1):
            X = apply_std(X)
        tg = [(c.get(key) if isinstance(c.get(key), (int, float)) else None)
              for c in cands]
        ok = [(i, t) for i, t in enumerate(tg) if t is not None]
        if len(ok) < 2:
            continue
        pred = max(ok, key=lambda it: sum(wi * xi for wi, xi in zip(w, X[it[0]])))[0]
        best = max(ok, key=lambda it: it[1])[0]
        tot += 1
        hit += int(pred == best)
    va = hit / tot if tot else 0.0
    print("  验证排序准确率 %.4f（%d/%d 个决策点）" % (va, hit, tot))

    meta = {"samples": n_all, "rows": n_rows, "val_points": tot,
            "val_acc": round(va, 4), "loss": "mse", "target": key,
            "standardized": bool(getattr(args, "standardize", 1)),
            "ridge": float(getattr(args, "ridge", 1.0)), "label": args.label,
            "seconds": 0.0, "files": [os.path.basename(f) for f in files]}
    obj = {"point": point, "dim": dim,
           "w": [round(x, 8) for x in (fold_std(w) if getattr(args, "standardize", 1) else w)],
           "b": 0.0,
           "feature_names": list(features.GLOBAL_NAMES) + list(
               features.MAIN_CAND_NAMES if point == "main" else features.ATK_CAND_NAMES),
           "meta": meta}
    print("  权重写入（{} 维，val_acc={}）".format(dim, meta["val_acc"]))
    return obj


# ---------------------------------------------------------------- 训练
def _cand_key(rec: dict) -> str:
    return (rec.get("cands") or [{}])[0].get("k", "")


def train_point(files: Sequence[str], point: str, args) -> Optional[dict]:
    """训练一个决策点的打分器。`args.standardize=1` 时先统计 μ/σ 再训练。"""
    dim = features.GLOBAL_DIM + (features.MAIN_CAND_DIM if point == "main"
                                 else features.ATK_CAND_DIM)
    print("\n=== 训练 %s 打分器（dim=%d）===" % (point, dim))

    # 先扫一遍统计（也是为了得到样本数）
    n_all = 0
    for _ in stream_records(files, point, args.label):
        n_all += 1
    if n_all == 0:
        print("  没有可用样本（point=%s label=%s）" % (point, args.label))
        return None
    print("  样本总数 %d" % n_all)
    try:
        _r0 = next(stream_records(files, point, args.label))
        _gd = len(_r0.get("g") or [])
        print("  记录里的全局特征维度 = %d（当前 features.GLOBAL_DIM = %d）%s"
              % (_gd, features.GLOBAL_DIM,
                 "" if _gd == features.GLOBAL_DIM
                 else "  ← 不一致：候选列偏移按记录自身长度计算"))
    except StopIteration:
        pass

    model = LinearScorer(dim, lr=args.lr, l2=args.l2)
    init_dir = getattr(args, "init_dir", "") or ""
    if init_dir:
        ip = os.path.join(init_dir, "policy_%s.json" % point)
        if os.path.isfile(ip):
            try:
                with open(ip, "r", encoding="utf-8") as fp:
                    _obj = json.load(fp)
                w0 = [float(x) for x in (_obj.get("w") or [])]
                if len(w0) == dim:
                    model.w = w0
                    print("  从 %s 初始化权重（微调模式）" % ip)
                else:
                    print("  [警告] %s 维度不符（%d != %d），改为从零训练"
                          % (ip, len(w0), dim))
            except Exception as e:
                print("  [警告] 读取 %s 失败：%s" % (ip, e))
        else:
            print("  [提示] 未找到 %s，从零训练" % ip)
    if getattr(args, "standardize", 1):
        accumulate_std(files, point, args.label)
    best_val = -1.0
    best_w = list(model.w)
    t0 = time.time()

    for epoch in range(1, args.epochs + 1):
        random.seed(args.seed + epoch)
        # 训练集：gid % val_mod != 0；验证集：gid % val_mod == 0
        n_tr = n_va = 0
        hit_tr = hit_va = 0
        loss_sum = 0.0
        for rec in stream_records(files, point, args.label):
            is_val = (int(rec.get("gid", 0)) % args.val_mod == 0) if args.val_mod else False
            X, y = build_xy(rec, point)
            if getattr(args, "standardize", 1):
                X = apply_std(X)          # (x−μ)/σ；保存时折进权重，推理端无需改动
            if is_val:
                n_va += 1
                if model.predict(X) == y:
                    hit_va += 1
                continue
            if args.max_records and n_tr >= args.max_records:
                continue
            n_tr += 1
            # 按胜负加权：`winner` 是整局的结果，`side` 是这条决策属于哪一方。
            # 默认 `chosen` 标签是**行为克隆**（学专家选了什么），上限就是专家本身
            # —— 实测 distill vs ai 只有 53.8%、val_acc 1.0（完美复现专家）。
            # `--weight winner` 改成「胜方的决策权重大、败方的权重小」，学的才是
            # 「哪个选择通向胜利」而不是「专家选了什么」。
            _wgt = 1.0
            if args.weight == "winner":
                _win = rec.get("winner")
                _side = rec.get("side")
                if _win is not None and _side:
                    _wgt = 1.0 if _win == _side else args.lose_weight
            loss_sum += model.step(X, y, _wgt)
            if model.predict(X) == y:
                hit_tr += 1

        tr_acc = hit_tr / n_tr if n_tr else 0.0
        va_acc = hit_va / n_va if n_va else 0.0
        print("  epoch %d/%d  loss=%.4f  train_acc=%.3f(%d)  val_acc=%.3f(%d)  %.1fs"
              % (epoch, args.epochs, loss_sum / max(n_tr, 1), tr_acc, n_tr,
                 va_acc, n_va, time.time() - t0), flush=True)
        if va_acc >= best_val:
            best_val = va_acc
            best_w = list(model.w)

    model.w = fold_std(best_w) if getattr(args, "standardize", 1) else best_w
    meta = {"samples": n_all, "train_samples": n_tr, "val_samples": n_va,
            "standardized": bool(getattr(args, "standardize", 1)),
            "epochs": args.epochs, "lr": args.lr, "l2": args.l2,
            "label": args.label, "val_acc": round(best_val, 4),
            "seconds": round(time.time() - t0, 1),
            "files": [os.path.basename(f) for f in files]}
    return model.to_dict(point, meta)


def breakdown(files: Sequence[str], point: str, w: Sequence[float],
              label: str = "chosen") -> Dict[str, List[int]]:
    """按候选种类统计 top-1 命中（诊断用：模型在哪些动作类型上偏离专家）。"""
    dim = len(w)
    stats: Dict[str, List[int]] = {}
    for rec in stream_records(files, point, label):
        X, y = build_xy(rec, point)
        s = [dot(w, x) for x in X]
        best = max(range(len(s)), key=lambda i: s[i])
        cands = rec.get("cands") or []
        kk = (cands[y].get("k", "") if 0 <= y < len(cands) else "")
        kind = kk.split(":")[0] or "?"
        if point == "attack":
            kind = "attack"
        d = stats.setdefault(kind, [0, 0])
        d[1] += 1
        if best == y:
            d[0] += 1
    return stats


# ---------------------------------------------------------------- 主流程
def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description="WS 策略打分模型训练（纯 Python）")
    ap.add_argument("--data", nargs="+", required=True, help="数据目录/文件/glob")
    ap.add_argument("--out-dir", default=os.path.join(_ROOT, "ws"),
                    help="权重输出目录（默认 ws/）")
    ap.add_argument("--init-dir", default="",
                    help="从该目录的 policy_<point>.json 初始化权重（微调用；维度需一致）")
    ap.add_argument("--points", default="main,attack", help="训练哪些决策点")
    ap.add_argument("--loss", default="listwise", choices=["listwise", "mse"],
                    help="listwise=softmax 交叉熵（模仿/排序）；mse=岭回归（目标见 --target-key）")
    ap.add_argument("--target-key", default="",
                    help="--loss mse 时的目标字段（默认按 label：dv→dv，win→win）")
    ap.add_argument("--ridge", type=float, default=1.0, help="--loss mse 的岭系数 λ")
    ap.add_argument("--target-norm", default="dec", choices=["none", "dec"],
                    help="mse 目标是否在**决策点内** z-score（dec=推荐；见文件头说明）")
    ap.add_argument("--label", default="chosen", choices=["chosen", "llm", "dv", "win"],
                    help="标签来源：chosen=专家选择（启发式）；llm=LLM 标注覆盖；"
                         "dv=反事实动作价值最高的候选（tools/probe_candval.py 采集）")
    ap.add_argument("--weight", default="none", choices=["none", "winner"],
                    help="样本加权：none=不加权；winner=按整局胜负给决策加权"
                         "（胜方 1.0、败方 --lose-weight）。需要数据里同时有 "
                         "winner 与 side 字段，见 ws/features.py 的记录函数")
    ap.add_argument("--lose-weight", type=float, default=0.3,
                    help="--weight winner 时败方决策的权重（0=只用胜方样本）")
    ap.add_argument("--epochs", type=int, default=8)
    ap.add_argument("--lr", type=float, default=0.01)
    ap.add_argument("--l2", type=float, default=1e-5)
    ap.add_argument("--val-mod", type=int, default=10,
                    help="gid %% val_mod == 0 的样本作验证集（0=不切分）")
    ap.add_argument("--max-records", type=int, default=0, help="每轮训练样本上限（0=不限）")
    ap.add_argument("--standardize", type=int, default=1, choices=[0, 1],
                    help="1=训练前对特征列做标准化（推荐；保存时折进权重，推理端无需改动）")
    ap.add_argument("--drop", default="",
                    help="训练时置零的特征名（逗号分隔；支持前缀通配如 heur_*）。"
                         "去泄漏用：--drop heur_is_choice")
    ap.add_argument("--no-leak", action="store_true",
                    help="等价于 --drop heur_is_choice（该特征与默认标签 chosen 同义）")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args(argv)

    files = iter_files(args.data)
    if not files:
        print("[错误] 没有找到数据文件：%s" % (args.data,))
        return 2
    print("数据分片 %d 个" % len(files))

    out_dir = args.out_dir
    os.makedirs(out_dir, exist_ok=True)
    report = {}
    drops = [d for d in (args.drop or "").split(",") if d.strip()]
    if getattr(args, "no_leak", False) and "heur_is_choice" not in drops:
        drops.append("heur_is_choice")
    for point in [p.strip() for p in args.points.split(",") if p.strip()]:
        hit = resolve_drop(point, drops)
        if drops:
            print("屏蔽特征（置零列）：%s" % (", ".join(hit) if hit else "（没匹配到！）"))
        if args.loss == "mse":
            _key = (args.target_key or ("win" if args.label == "win" else "dv")).strip()
            obj = train_point_mse(files, point, args, _key)
        else:
            obj = train_point(files, point, args)
        if obj is None:
            continue
        if drops:
            obj["meta"]["drop"] = hit
        path = os.path.join(out_dir, "policy_%s.json" % point)
        with open(path, "w", encoding="utf-8") as fp:
            json.dump(obj, fp, ensure_ascii=False, separators=(",", ":"))
        print("  权重写入 %s（val_acc=%.3f）" % (path, obj["meta"]["val_acc"]))
        bd = breakdown(files, point, obj["w"], args.label)
        print("  分类别命中：", end="")
        for k, (hit, tot) in sorted(bd.items(), key=lambda x: -x[1][1]):
            print("%s=%.1f%%(%d) " % (k, 100.0 * hit / max(tot, 1), tot), end="")
        print()
        report[point] = {"path": path, "meta": obj["meta"],
                         "breakdown": {k: [v[0], v[1]] for k, v in bd.items()}}

    if report:
        rp = os.path.join(out_dir, "policy_report.json")
        with open(rp, "w", encoding="utf-8") as fp:
            json.dump(report, fp, ensure_ascii=False, indent=2)
        print("\n报告写入 %s" % rp)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
