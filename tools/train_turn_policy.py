# -*- coding: utf-8 -*-
"""把 `collect_turn_label.py` 采的「前排站满 + 当回合资源收益」标签蒸馏成线性打分器。

设计要点（与推理端 `ai_distill.LinearScorer` 的对齐）：

  * 推理端特征 = `global_features(60) + main_candidate_features(54)` = **114 维**，
    且 `argmax` 会校验维度 ⇒ 模型必须是 114 维。
  * 但全局那 60 维在**同一局面内是常数**，线性模型对它们的权重在候选比较中会整体
    抵消（`argmax_x (w·x + c) == argmax_x (w·x)`）⇒ 前 60 维权重恒置 0。
    这不是偷懒，是线性模型的**结构性事实**：要让局面上下文起作用必须引入
    `全局 × 候选` 交互项（例如「前排空位数 × 放到前排」），那是下一步的事。
    候选特征里已有的 `pos0..pos2`／`n_open_front`／`c_eff_cost`／`heur_*` 只能部分替代。
  * `LinearScorer.score = sum(w·x)` **没有截距** —— 没问题，截距在同一局面的候选间同样抵消。

**集合标签（关键）**：实测约 **64%** 的决策点上「(前排人数, 资源收益)」的最优候选
**不唯一**（多个候选导致完全相同的回合结果）。早期版本按"最优==次优就丢掉整点"处理，
直接丢掉三分之二的数据。正确做法是把标签当成**集合**：要求所有并列最优的候选都排在
所有非最优候选之前（pairwise），验证时命中集合中任意一个即算对。

训练：RankNet 风格 pairwise logistic，纯 stdlib。切分按 **gid**（同局不进两个集合）。

⚠️ 口径纪律：离线一致率只说明"更贴该准则"，**不等于更强** —— 落地仍须配对 A/B。
用法：
  python tools/train_turn_policy.py --epochs 200 --lr 0.02
"""
import argparse
import glob
import gzip
import json
import math
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def load_rows(pattern: str):
    rows = []
    for p in sorted(glob.glob(os.path.join(ROOT, pattern))):
        try:
            with gzip.open(p, "rt", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            rows.append(json.loads(line))
                        except Exception:
                            pass
        except EOFError:
            pass                      # 采集仍在写：容忍截断
    return rows


def keys_of(rec):
    """排序键：先前排人数，再当回合资源收益（与采集端标签口径一致）。"""
    return [(rec["front"][i], rec["v"][i]) for i in range(len(rec["v"]))]


def argmax(w, X):
    best_i, best_s = 0, float("-inf")
    for i, x in enumerate(X):
        s = 0.0
        for k, wk in enumerate(w):
            s += wk * x[k]
        if s > best_s:
            best_s, best_i = s, i
    return best_i


def _acc(w, rows, encode):
    if not rows:
        return float("nan")
    return sum(1 for r in rows if argmax(w, encode(r)) in r["bs"]) / len(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="train_data/turn_v1/*.jsonl.gz")
    ap.add_argument("--out", default="ws/pol_turn/policy_main.json")
    ap.add_argument("--epochs", type=int, default=200)
    ap.add_argument("--lr", type=float, default=0.02)
    ap.add_argument("--l2", type=float, default=1e-4)
    ap.add_argument("--val-frac", type=float, default=0.25)
    ap.add_argument("--seed", type=int, default=20260910)
    a = ap.parse_args()

    rows = load_rows(a.data)
    if not rows:
        print("没有数据：%s" % a.data)
        return 1
    dim_g = len(rows[0].get("g") or [])      # clock 数据不带全局段（已含在候选行里）
    dim_c = len(rows[0]["cands"][0])
    dim = dim_g + dim_c

    keep, n_tie, n_all_tie = [], 0, 0
    for r in rows:
        if len(r["v"]) < 2 or len(r["cands"]) != len(r["v"]):
            continue
        if any(len(c) != dim_c for c in r["cands"]):
            continue
        ks = keys_of(r)
        mx = max(ks)
        bs = [i for i, k in enumerate(ks) if k == mx]
        if len(bs) >= len(ks):
            n_all_tie += 1        # 所有候选并列 ⇒ 该点没有任何监督信号
            continue
        if len(bs) > 1:
            n_tie += 1
        r["bs"] = bs
        r["oth"] = [i for i in range(len(ks)) if i not in bs]
        keep.append(r)
    n = len(keep)
    print("读入 %d 个决策点 → 可用 %d 个（丢弃：全并列 %d）" % (len(rows), n, n_all_tie))
    print("  其中「最优不唯一」的点 %d 个（%.1f%%）⇒ 用集合标签纳入训练，不丢数据"
          % (n_tie, 100.0 * n_tie / max(1, n)))
    print("  候选均 %.2f 个｜并列最优均 %.2f 个"
          % (sum(len(r["v"]) for r in keep) / max(1, n),
             sum(len(r["bs"]) for r in keep) / max(1, n)))

    gids = sorted({r["gid"] for r in keep})
    random.Random(a.seed).shuffle(gids)
    n_val = max(1, int(len(gids) * a.val_frac))
    val_gids = set(gids[:n_val])
    tr = [r for r in keep if r["gid"] not in val_gids]
    va = [r for r in keep if r["gid"] in val_gids]
    print("训练 %d 点（%d 局）｜验证 %d 点（%d 局）"
          % (len(tr), len(gids) - n_val, len(va), n_val))
    if not tr or not va:
        print("切分后训练或验证为空，请加大数据量")
        return 1

    def encode(r):
        """只返回**候选部分**（%d 维）：全局部分同局内是常数，对 argmax 无影响。"""
        return [[float(x) for x in c] for c in r["cands"]]

    wc = [0.0] * dim_c
    for ep in range(a.epochs):
        random.Random(a.seed + ep).shuffle(tr)
        tot, npair = 0.0, 0
        for r in tr:
            X = encode(r)
            for i in r["bs"]:
                xi = X[i]
                for j in r["oth"]:
                    xj = X[j]
                    d = [xi[k] - xj[k] for k in range(dim_c)]
                    s = 0.0
                    for k in range(dim_c):
                        s += wc[k] * d[k]
                    if s > 30.0:
                        continue
                    p = 1.0 / (1.0 + math.exp(-s))
                    g_ = (1.0 - p)
                    tot += -math.log(max(p, 1e-12))
                    npair += 1
                    for k in range(dim_c):
                        wc[k] += a.lr * g_ * d[k]
        for k in range(dim_c):
            wc[k] *= (1.0 - a.l2)
        if (ep + 1) % 25 == 0 or ep == 0:
            print("  epoch %3d｜对数损失 %.4f（%d 对）｜val 命中率 %.3f"
                  % (ep + 1, tot / max(1, npair), npair, _acc(wc, va, encode)))
    # 训练完才把 54 维权重拼成 114 维（全局 60 维置 0）。
    # 注意不能提前拼：`[0.0]*dim_g + wc` 会复制值，之后 wc 的更新不会反映进去。
    w = [0.0] * dim_g + list(wc)

    val_acc = _acc(wc, va, encode)
    heur_acc = sum(1 for r in va if r.get("heur", -1) in r["bs"]) / max(1, len(va))
    rand_acc = sum(len(r["bs"]) / len(r["v"]) for r in va) / max(1, len(va))
    print("\n=== 验证集（%d 点）===" % len(va))
    print("  学到模型命中率：      **%.3f**（命中任一并列最优即算对）" % val_acc)
    print("  启发式同口径命中率：   %.3f  ← 必须显著超过这个数才有意义" % heur_acc)
    print("  随机基线：             %.3f" % rand_acc)
    hm = sum(1 for r in va if argmax(wc, encode(r)) == r.get("heur", -2))
    print("  模型与启发式选择一致率：%.3f" % (hm / max(1, len(va))))
    inc_acc = float("nan")
    wrong = [r for r in va if r.get("heur", -1) not in r["bs"]]
    if wrong:
        inc_acc = sum(1 for r in wrong if argmax(wc, encode(r)) in r["bs"]) / len(wrong)
        base_w = sum(len(r["bs"]) / len(r["v"]) for r in wrong) / len(wrong)
        print("  ★ 启发式未命中的 %d 个点（%.1f%%）：模型命中 **%.3f**（随机 %.3f）"
              % (len(wrong), 100.0 * len(wrong) / max(1, len(va)), inc_acc, base_w))

    out = os.path.join(ROOT, a.out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    obj = {"point": "main", "dim": dim, "w": [round(x, 8) for x in w],
           "meta": {"val_acc": round(val_acc, 4), "heur_acc": round(heur_acc, 4),
                    "rand_acc": round(rand_acc, 4),
                    "inc_acc_when_heur_miss": round(inc_acc, 4),
                    "n_train": len(tr), "n_val": len(va), "n_tie_points": n_tie,
                    "dim_g": dim_g, "dim_c": dim_c, "epochs": a.epochs,
                    "label": "set-label(front-then-turn-resource-value)",
                    "note": "前 %d 维（全局）恒为 0：同局内常数，对 argmax 无影响" % dim_g}}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    print("\n模型已写入 %s（dim=%d，非零权重 %d 个）"
          % (a.out, dim, sum(1 for x in w if abs(x) > 1e-9)))
    print("接进对局：python tools/selfplay.py --matches 400 "
          "--a distill:%s --b ai --balanced-start" % a.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
