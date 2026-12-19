# -*- coding: utf-8 -*-
"""影子分歧分析器：读 `train_data/ai_shadow.jsonl`，找出「你与 AI 在哪一类决策上分歧最多」。

用法：
    python tools/analyze_shadow.py
    python tools/analyze_shadow.py --path train_data/ai_shadow.jsonl --top 12

输出：
  * 控制台摘要（分类分歧率）
  * Markdown 报告 `AI_DIVERGENCE.md`：按分歧率排序的分类表 + 「最可疑」清单
    （玩家选的那张在 AI 评分里排第几）+ 每类样例（AI 想做什么 vs 你做了什么）。

「谁对」不在这里自动判定 —— 报告只负责把分歧**定位到具体规则**（哪类决策、什么局面、
AI 的评分排序），由用户判定后我改规则。这也是本项目一贯的口径。
"""
import argparse
import io
import json
import os
import re
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_NUM = re.compile(r"\d+")


def norm_prompt(p: str) -> str:
    """把 prompt 归一化成分组键（去掉具体数字，避免同一类被拆成几百组）。"""
    p = _NUM.sub("N", str(p or "").strip())
    return p[:36] or "（无提示）"


def load(path: str):
    rows = []
    if not os.path.exists(path):
        return rows
    for ln in io.open(path, "r", encoding="utf-8", errors="replace"):
        ln = ln.strip()
        if not ln:
            continue
        try:
            rows.append(json.loads(ln))
        except Exception:
            continue
    return rows


def rank_of_human(row):
    """玩家选的那张，在 AI 的候选评分里排第几（1 = AI 也最认可）。

    只对 `choose_cards` 有意义（`scores` 是 [[卡名, 分数]]）。返回 None 表示算不出。
    """
    scores = row.get("scores") or []
    human = row.get("human") or []
    if not scores or not isinstance(human, list) or not human:
        return None
    pairs = [(n, s) for n, s in scores if isinstance(s, (int, float))]
    if not pairs:
        return None
    pairs.sort(key=lambda x: -x[1])
    target = str(human[0])
    for i, (n, _s) in enumerate(pairs):
        if str(n) == target:
            return i + 1
    return None


def fmt_pick(v) -> str:
    if isinstance(v, list):
        return "、".join(str(x) for x in v) or "（空）"
    if isinstance(v, bool):
        return "是" if v else "否"
    return str(v) if v not in (None, "") else "（无）"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="影子分歧分析")
    ap.add_argument("--path", default=os.path.join(ROOT, "train_data", "ai_shadow.jsonl"))
    ap.add_argument("--out", default=os.path.join(ROOT, "AI_DIVERGENCE.md"))
    ap.add_argument("--top", type=int, default=12)
    args = ap.parse_args(argv)

    rows = load(args.path)
    print("读了 %d 条记录：%s" % (len(rows), args.path))
    if not rows:
        print("（还没有数据 —— 玩几局后 `train_data/ai_shadow.jsonl` 会自动积累）")
        return 0

    by_kind = defaultdict(lambda: {"n": 0, "d": 0})
    by_group = defaultdict(lambda: {"n": 0, "d": 0, "kind": ""})
    for r in rows:
        k = r.get("kind", "?")
        by_kind[k]["n"] += 1
        if not r.get("agree"):
            by_kind[k]["d"] += 1
        g = (k, norm_prompt(r.get("prompt")))
        by_group[g]["n"] += 1
        by_group[g]["kind"] = k
        if not r.get("agree"):
            by_group[g]["d"] += 1

    # 分类分歧率
    print("\n== 分类分歧率 ==")
    kind_rows = sorted(by_kind.items(), key=lambda kv: -(kv[1]["d"] / max(1, kv[1]["n"])))
    for k, v in kind_rows:
        print("  %-16s n=%-5d 分歧=%-5d %.1f%%" % (k, v["n"], v["d"], 100.0 * v["d"] / max(1, v["n"])))

    # 选牌类：玩家选项在 AI 评分里的名次分布
    ranks = defaultdict(int)
    susp = []
    for r in rows:
        if r.get("kind") != "choose_cards" or r.get("agree"):
            continue
        rk = rank_of_human(r)
        if rk is None:
            continue
        ranks[rk if rk <= 5 else 6] += 1
        if rk >= 3:
            susp.append((rk, r))
    print("\n== 选牌分歧：玩家选项在 AI 评分中的名次 ==")
    for k in sorted(ranks):
        label = ("第 %d" % k) if k <= 5 else "第 6 名及以后"
        print("  %-12s %d 次" % (label, ranks[k]))

    md = []
    md.append("# 影子分歧报告（你 vs AI 的并排记录）\n")
    md.append("数据源：`%s`（%d 条决策点）\n" % (os.path.relpath(args.path, ROOT), len(rows)))
    md.append("> 「谁对」不自动判定：下表只把分歧**定位到规则**（哪类决策、什么局面、AI 的评分排序），"
              "由你判定后我改规则。\n")
    md.append("\n## 一、分类分歧率\n")
    md.append("| 决策类型 | 记录数 | 分歧 | 分歧率 |\n|---|---|---|---|\n")
    for k, v in kind_rows:
        md.append("| `%s` | %d | %d | **%.1f%%** |\n"
                  % (k, v["n"], v["d"], 100.0 * v["d"] / max(1, v["n"])))

    md.append("\n## 二、按提示分组（分歧率降序，只列 n≥2）\n")
    md.append("| 决策类型 | 提示 | 记录 | 分歧 | 分歧率 |\n|---|---|---|---|---|\n")
    grp = [(g, v) for g, v in by_group.items() if v["n"] >= 2]
    grp.sort(key=lambda gv: (-(gv[1]["d"] / max(1, gv[1]["n"])), -gv[1]["n"]))
    for (k, p), v in grp[:max(1, args.top)]:
        md.append("| `%s` | %s | %d | %d | %.0f%% |\n"
                  % (k, p.replace("|", "\\|"), v["n"], v["d"], 100.0 * v["d"] / max(1, v["n"])))

    md.append("\n## 三、最可疑清单（你选的那张在 AI 评分里排第 3 名或更后）\n")
    md.append("AI 评分越低、你越坚持选它 ⇒ 越可能是规则缺口（而不是你手滑）。\n\n")
    susp.sort(key=lambda t: -t[0])
    if not susp:
        md.append("（暂无 —— 要么没有选牌分歧，要么记录里没有候选评分）\n")
    for rk, r in susp[:max(1, args.top)]:
        st = r.get("state") or {}
        md.append("* **第 %d 名** ｜ 第 %s 回合 · 等级 %s ｜ 提示：%s\n"
                  % (rk, st.get("turn"), st.get("level"), r.get("prompt")))
        md.append("  * AI 选：%s\n  * 你选：%s\n" % (fmt_pick(r.get("ai")), fmt_pick(r.get("human"))))
        sc = [(n, s) for n, s in (r.get("scores") or []) if isinstance(s, (int, float))]
        sc.sort(key=lambda x: -x[1])
        if sc:
            md.append("  * AI 评分：%s\n" % "、".join("%s=%.0f" % (n, s) for n, s in sc[:6]))

    md.append("\n## 四、样例（每类前 5 条分歧）\n")
    seen = defaultdict(int)
    for r in rows:
        if r.get("agree"):
            continue
        k = r.get("kind", "?")
        if seen[k] >= 5:
            continue
        seen[k] += 1
        st = r.get("state") or {}
        md.append("* `%s` ｜ 第 %s 回合 ｜ %s\n  * AI：%s\n  * 你：%s\n"
                  % (k, st.get("turn"), str(r.get("prompt"))[:60],
                     fmt_pick(r.get("ai")), fmt_pick(r.get("human"))))

    with io.open(args.out, "w", encoding="utf-8", newline="") as fh:
        fh.write("".join(md))
    print("\n报告已写入：%s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
