# -*- coding: utf-8 -*-
"""偏好排序器：**离线**训练 + 评估（纯标准库，不碰对局行为）。

背景（`WORK_STATUS.md` STRAT-2 补充十九）：
AI 的手工打分在候选之间**几乎没有区分度** —— 78 个出人决策点里，top1 与 top2 的分差
中位数是 **0.00**，93% 的情形差 <1 分；细分 50 个点：**46% 是「同一张牌放不同位置完全同分」**。
也就是说「位置」这个维度根本没进打分函数，玩家的纠正恰好都落在这里。

本脚本学一个**只在并列候选之间**生效的打分修正项 `f(state, cand)`：
    选谁 = argmax( 手工分 + α · f )
并列（|手工分差| < eps）时由 `f` 决定顺序；分数差距大时 `f` 无力回天（也不会搅乱已对的决策）。

数据来源：`train_data/ai_preferences.jsonl` —— 每次 ❌ 纠正会落
  * `rejected` / `preferred`：否掉的动作 / 玩家要的动作
  * `state`：局面快照（场面、手牌、资源）+ **`cand_scores`**（每张可出牌 × 5 位置的现有打分）

用法：
    python tools/train_pref_ranker.py              # 只体检数据（多少条可用于训练）
    python tools/train_pref_ranker.py --synth      # 合成数据自测：验证管线能不能学到东西
    python tools/train_pref_ranker.py --train      # 真数据训练 + 按局面 5 折评估
    python tools/train_pref_ranker.py --train --alpha 1.0 --epochs 400

判据提醒：**一致率高不等于变强**。接进对局前必须再跑配对 A/B（`tools/ab_pair.py`），
且双 seed 一致、95% CI 下界 > 50%。本项目历史上"模仿玩家"类方案只有 46.5%，没超过手工规则。
"""
import argparse
import io
import json
import math
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
# 注意：stdout 的 UTF-8 重设放在 `__main__` 里 —— 被别的脚本 import 时**不能动**，
# 否则会把调用方的 stdout 包一层，再被 GC 关掉（`train_l3_ranker.py` 就踩过这个坑）。
from ws import l3_feats as LF       # noqa: E402  特征只有这一份定义（训练/推理共用）
FRONT, BACK = LF.FRONT, LF.BACK     # 位置常量同样不留第二份

PREFS = os.path.join(ROOT, "train_data", "ai_preferences.jsonl")
OUT = os.path.join(ROOT, "train_data", "pref_ranker.json")

# ---------------------------------------------------------------- 特征
# 实现搬到了 `ws/l3_feats.py`：训练侧与推理侧（`ws/ai.py::_score_play`）**必须共用同一份**，
# 否则导出的权重会在推理时按错的口径求值 —— 那种错误不报错，只会静默改坏行为。
feats = LF.feats
vec = LF.vec


def all_names(rows, with_pair=True):
    """`with_pair=False` 去掉需要候选表的两维（推理侧用不了，见 `ws/l3_feats.py`）。"""
    return LF.all_names(rows, with_pair)


# ---------------------------------------------------------------- 数据


def load_pairs(strict=True):
    """读偏好对，返回 [(preferred_cand, rejected_cand, state, cand_list)]（只取出人决策）。"""
    out, skipped = [], 0
    if not os.path.exists(PREFS):
        return out, 0
    for ln in open(PREFS, encoding="utf-8"):
        ln = ln.strip()
        if not ln:
            continue
        try:
            rec = json.loads(ln)
        except Exception:
            continue
        st = rec.get("state") or {}
        cands = st.get("cand_scores") or []
        pref, rej = rec.get("preferred"), rec.get("rejected")
        if not (isinstance(pref, (list, tuple)) and len(pref) >= 3 and str(pref[0]) == "play"):
            skipped += 1
            continue
        if not cands:
            skipped += 1
            continue
        def _find(action):
            for c in cands:
                if str(c[0]) == str(action[1]) and int(c[1]) == int(action[2]):
                    return c
            return None
        cp, cr = _find(pref), _find(rej)
        if cp is None:
            skipped += 1
            continue
        out.append((cp, cr, st, cands))
    return out, skipped


def usable_pairs(pairs, eps=1e-6):
    """只留「手工分并列」的样本 —— 那才是排序器能介入的地方。"""
    out = []
    for cp, cr, st, cands in pairs:
        ties = [c for c in cands if abs(float(c[2]) - float(cp[2])) <= eps and c is not cp]
        if ties:
            out.append((cp, ties, st, cands))
    return out


# ---------------------------------------------------------------- 模型


def _sig(x):
    if x < -30:
        return 0.0
    if x > 30:
        return 1.0
    return 1.0 / (1.0 + math.exp(-x))


def train(rows, names, epochs=300, lr=0.05, l2=1e-4, seed=1):
    rnd = random.Random(seed)
    w = [0.0] * len(names)
    for _ep in range(epochs):
        rnd.shuffle(rows)
        for cp, ties, st, cands in rows:
            vp = vec(feats(cp, st, cands), names)
            for cn in ties:
                vn = vec(feats(cn, st, cands), names)
                d = [a - b for a, b in zip(vp, vn)]
                s = sum(wi * di for wi, di in zip(w, d))
                g = 1.0 - _sig(s)
                for i, di in enumerate(d):
                    w[i] += lr * (g * di - l2 * w[i])
    return w


def score_of(cand, w, names, state, cands, alpha=1.0):
    return float(cand[2]) + alpha * sum(wi * fi for wi, fi in
                                        zip(w, vec(feats(cand, state, cands), names)))


def top1(cands, w, names, state, alpha=1.0):
    best = max(cands, key=lambda c: score_of(c, w, names, state, cands, alpha))
    return best


def baseline_top1(cands, cp):
    """现状：手工分最高的一批里，按 cand_scores 的**原顺序**取第一个。"""
    m = max(float(c[2]) for c in cands)
    for c in cands:
        if abs(float(c[2]) - m) <= 1e-9:
            return c
    return cands[0]


def evaluate(rows, w, names, alpha=1.0):
    n = ok_b = ok_m = 0
    for cp, _ties, st, cands in rows:
        n += 1
        ok_b += 1 if baseline_top1(cands, cp) is cp else 0
        ok_m += 1 if top1(cands, w, names, st, alpha) is cp else 0
    return n, ok_b, ok_m


# ---------------------------------------------------------------- 合成自测


def synth_rows(n_games=200, seed=7):
    """合成「同一张牌放不同位置完全同分」的局面，真规则 = 优先前排空位 > 前排替换 > 后排。"""
    rnd = random.Random(seed)
    rows = []
    for _ in range(n_games):
        my_stage, opp_stage = [], []
        for p in range(5):
            if rnd.random() < 0.4:
                my_stage.append([str(p), "M%d" % rnd.randrange(9), "stand", rnd.randrange(3, 9) * 1000])
            if rnd.random() < 0.4:
                opp_stage.append([str(p), "O%d" % rnd.randrange(9), "stand", rnd.randrange(3, 9) * 1000])
        st = {"turn": rnd.randrange(1, 6), "my_level": 1, "my_stock": 3, "my_clock": 2,
              "my_hand": ["M%d" % i for i in range(4)], "my_stage": my_stage, "opp_stage": opp_stage}
        occupied = {int(x[0]) for x in my_stage}
        facing = {int(x[0]) for x in opp_stage}
        cands = []
        for hi in range(4):
            cid = "M%d" % hi
            for pos in range(5):
                cands.append([cid, pos, 3.0])          # 全部同分 ⇒ 手工分毫无区分度
        def _truth(c):
            pos = int(c[1])
            t = 3.0
            if pos in FRONT and pos not in facing:
                t += 3.0                                # 前排空位（能直接打）
            if pos in FRONT and pos in occupied:
                t += 1.0                                # 前排替换
            if pos in BACK:
                t -= 1.0
            return t
        cp = max(cands, key=lambda c: (_truth(c), -int(c[1])))
        cr = min(cands, key=lambda c: (_truth(c), int(c[1])))
        st["cand_scores"] = cands
        rows.append((cp, cr, st, cands))
    return rows


# ---------------------------------------------------------------- main


def main():
    ap = argparse.ArgumentParser(description="偏好排序器：离线训练 / 评估")
    ap.add_argument("--synth", action="store_true", help="合成数据自测（验证管线）")
    ap.add_argument("--train", action="store_true", help="用真数据训练并写模型")
    ap.add_argument("--epochs", type=int, default=300)
    ap.add_argument("--alpha", type=float, default=1.0)
    ap.add_argument("--folds", type=int, default=5)
    args = ap.parse_args()

    if args.synth:
        rows = synth_rows()
        use = usable_pairs(rows)
        names = all_names(rows)
        print("== 合成自测 ==")
        print("  局面 %d，特征 %d 维，可用于训练的并列样本 %d" % (len(rows), len(names), len(use)))
        w = train(use, names, epochs=args.epochs, seed=1)
        n, ob, om = evaluate(rows, w, names, args.alpha)
        print("  留出前（同一批）一致率：基线 %.1f%%（%d/%d） → 模型 %.1f%%（%d/%d）"
              % (100.0 * ob / n, ob, n, 100.0 * om / n, om, n))
        top = sorted(zip(names, w), key=lambda x: -abs(x[1]))[:5]
        print("  权重最大的 5 个特征：%s" % ", ".join("%s=%.2f" % (k, v) for k, v in top))
        print("  （真规则是『前排空位 > 前排替换 > 后排』；学出来的权重该朝这个方向）")
        return 0

    pairs, skipped = load_pairs()
    use = usable_pairs(pairs)
    print("== 数据体检 ==")
    print("  偏好对总数 %d（跳过 %d：非出人决策 / 缺 cand_scores）" % (len(pairs), skipped))
    print("  其中**手工分并列**、可训练 %d 条" % len(use))
    if len(pairs) < 30:
        print("\n  数据还太少 —— 正常玩并在「🧠 AI 模拟策略」里对决策点 ❌ 纠正即可积累；")
        print("  `--synth` 可以先验证训练/评估管线本身是通的。")
        return 0

    names = all_names(pairs)
    print("  特征 %d 维" % len(names))
    if not args.train:
        print("\n（加 --train 才真正训练并写模型）")
        return 0

    # 按局面折分（`fingerprint` 相同视为同一局面，避免泄漏）
    by_fp = {}
    for r in pairs:
        by_fp.setdefault(r[2].get("label", "") + str(r[2].get("turn", "")), []).append(r)
    groups = list(by_fp.values())
    random.Random(3).shuffle(groups)
    k = max(2, args.folds)
    print("\n== %d 折（按局面分组）==" % k)
    tot_n = tot_b = tot_m = 0
    for i in range(k):
        te = [r for gi, g in enumerate(groups) if gi % k == i for r in g]
        tr = [r for gi, g in enumerate(groups) if gi % k != i for r in g]
        if not te or not tr:
            continue
        w = train(usable_pairs(tr), names, epochs=args.epochs, seed=1 + i)
        n, ob, om = evaluate(te, w, names, args.alpha)
        tot_n += n
        tot_b += ob
        tot_m += om
        print("  fold%d: 测试 %d 条 | 基线 %.1f%% | 模型 %.1f%%"
              % (i + 1, n, 100.0 * ob / max(1, n), 100.0 * om / max(1, n)))
    if tot_n:
        print("  合计: %d 条 | 基线 %.1f%% | 模型 %.1f%%（提升 %+.1f 个百分点）"
              % (tot_n, 100.0 * tot_b / tot_n, 100.0 * tot_m / tot_n,
                 100.0 * (tot_m - tot_b) / tot_n))
    w = train(usable_pairs(pairs), names, epochs=args.epochs, seed=99)
    json.dump({"feature_names": names, "weights": w, "alpha": args.alpha,
               "trained_on": len(use), "note": "offline only; 未接进对局"},
              open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("\n模型已写入 %s（**未接进对局**；接之前必须跑配对 A/B）" % os.path.relpath(OUT, ROOT))
    return 0


if __name__ == "__main__":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
    sys.exit(main())
