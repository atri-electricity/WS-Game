"""在**同一把尺子**上比较「学到的胜率模型」与「启发式」挑选赢家的能力。

背景：`--label win` 的目标是 0/1（候选「应用它再打到终局」是否获胜），
平均每个决策点有 3.37 个候选能赢，所以 `train_policy` 里那个
「argmax == argmax」的验证指标会被**并列**卡在 ~1/3，不能反映真实能力。
这里换成与 `probe_outcome_metric` 相同的口径：

  * **命中率（不差于最好）**：所选候选的 win == 该决策点候选里的 max(win)
    —— 启发式在 390 个决策点上实测 67.4%；
  * **随机基准**：平均候选胜率（3.37/6 ≈ 56%）——低于它就是负贡献。

用法：python tools/eval_win_model.py [数据目录] [模型路径] [val_mod]
"""
import gzip
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import train_policy as TP                                        # noqa: E402


def main(data: str = "train_data/outcome_v1",
         model: str = "ws/pol_win/policy_main.json",
         val_mod: int = 10) -> int:
    jl = os.path.join(ROOT, data, "records.jsonl.gz")
    with open(os.path.join(ROOT, model), encoding="utf-8") as fh:
        w = [float(x) for x in json.load(fh)["w"]]
    recs = []
    with gzip.open(jl, "rt", encoding="utf-8") as fh:
        for line in fh:
            try:
                recs.append(json.loads(line))
            except Exception:
                continue
    print("=== 胜率模型 vs 启发式（同一口径）===")
    print("数据 %s（%d 条决策点）| 模型 %s（dim=%d）" % (data, len(recs), model, len(w)))
    for tag, use_val in (("全集", False), ("验证子集(gid%%%d==0)" % val_mod, True)):
        n = hit_m = hit_h = win_sum = cand_sum = 0
        for rec in recs:
            if use_val and val_mod and int(rec.get("gid", 0)) % val_mod != 0:
                continue
            cands = rec.get("cands") or []
            W = [c.get("win") for c in cands]
            ok = [(i, v) for i, v in enumerate(W) if isinstance(v, (int, float))]
            if len(ok) < 2:
                continue
            # 直接按「全局特征 + 候选特征」拼（与 build_xy 同构；
            # 本模型训练时未用 --drop，标准化已折进 w，所以无需再走 stream_records）
            X = [list(rec.get("g") or []) + list(c.get("f") or []) for c in cands]
            best_win = max(v for _i, v in ok)
            # 模型选择
            mi = max(ok, key=lambda it: sum(wi * xi for wi, xi in zip(w, X[it[0]])))[0]
            ch = rec.get("chosen", -1)
            win_sum += sum(v for _i, v in ok)
            cand_sum += len(ok)
            n += 1
            hit_m += int(W[mi] == best_win)
            if isinstance(ch, int) and 0 <= ch < len(cands) and isinstance(W[ch], (int, float)):
                hit_h += int(W[ch] == best_win)
        if not n:
            print("  %s：无可用样本" % tag)
            continue
        rnd = win_sum / cand_sum
        print("\n  %s（%d 个决策点）" % (tag, n))
        print("    模型命中率   %.1f%%（%d/%d）" % (100.0 * hit_m / n, hit_m, n))
        print("    启发式命中率 %.1f%%（%d/%d）" % (100.0 * hit_h / n, hit_h, n))
        print("    随机基准     %.1f%%（平均候选胜率）" % (100.0 * rnd))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else "train_data/outcome_v1",
                          sys.argv[2] if len(sys.argv) > 2 else "ws/pol_win/policy_main.json",
                          int(sys.argv[3]) if len(sys.argv) > 3 else 10))
