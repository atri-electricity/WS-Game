"""对比两批决策记录 —— 把「胜率提升」拆解成「决策到底变了什么」。

为什么需要：`tools/tune_params.py` 只能告诉你「改动后更能赢」，说不出「赢在哪些
决策上」。而这两件事并不等价 —— 胜率提升可能是决策真的更合理，也可能只是**歪打
正着**（例如恰好压制了自对弈里对手的某个固定习惯）。本工具给出行为层面的差分：
各动作类型的每局平均次数，以及主阶段 / 攻击阶段的选择分布。

用法：
    # 先各跑一批记录（两侧都用同一套参数，避免对手差异污染行为分布）
    python tools/selfplay.py --matches 150 --a "ai" --b "ai" --record --out train_data/dec_new
    python tools/selfplay.py --matches 150 --a "<旧参数>" --b "<旧参数>" --record --out train_data/dec_old
    # 再对比
    python tools/analyze_decisions.py train_data/dec_new train_data/dec_old

动作 key 的构成（见 ws/legal.py）：
    play:<hand_idx>:<pos>   act:<pos>:<ab_idx>   event:<hand_idx>   move:<frm>:<to>   end
    attack:<pos>:<atype>    atype ∈ frontal / side / direct
"""
import collections
import glob
import gzip
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _load(dirpath):
    """读一个记录目录，返回 (对局数, 主阶段类型计数, 攻击类型计数, 总决策数)。"""
    n_games = 0
    main_t = collections.Counter()
    atk_t = collections.Counter()
    n_main = n_atk = 0
    files = sorted(glob.glob(os.path.join(dirpath, "shard_*.jsonl.gz")))
    if not files:
        raise FileNotFoundError("目录里没有 shard_*.jsonl.gz：%s" % dirpath)
    for f in files:
        with gzip.open(f, "rt", encoding="utf-8") as fp:
            for line in fp:
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if d.get("type") == "match":
                    n_games += 1
                    continue
                p = d.get("point")
                ck = d.get("chosen_key") or ""
                if p == "main":
                    n_main += 1
                    main_t[ck.split(":")[0] or "(空)"] += 1
                elif p == "attack":
                    n_atk += 1
                    parts = ck.split(":")
                    atk_t[parts[2] if len(parts) > 2 else "(空)"] += 1
    return n_games, main_t, atk_t, n_main, n_atk


def _row(label, a, b, na, nb):
    """一行对比：每局平均次数 + 差异。"""
    ra = a / na if na else 0.0
    rb = b / nb if nb else 0.0
    d = ra - rb
    pct = ("%+.1f%%" % (100.0 * d / rb)) if rb else "—"
    flag = "  ←" if rb and abs(d) / rb > 0.15 else ""
    return "  %-14s %8.3f %10.3f %10.3f %9s%s" % (label, ra, rb, d, pct, flag)


def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 1
    new_dir, old_dir = argv[0], argv[1]
    g_new, m_new, a_new, nm_new, na_new = _load(new_dir)
    g_old, m_old, a_old, nm_old, na_old = _load(old_dir)

    print("=== 决策行为差分 ===")
    print("新版：%s（%d 局）" % (new_dir, g_new))
    print("旧版：%s（%d 局）" % (old_dir, g_old))
    print("\n每局平均次数：")
    print("  %-14s %8s %10s %10s %9s" % ("项目", "新版", "旧版", "差异", "相对"))
    print("  " + "-" * 62)
    print(_row("主阶段决策", nm_new, nm_old, g_new, g_old))
    total_new = sum(m_new.values()) or 1
    total_old = sum(m_old.values()) or 1
    for k in sorted(set(m_new) | set(m_old)):
        print(_row("  " + k, m_new.get(k, 0), m_old.get(k, 0), g_new, g_old))
    print()
    print(_row("攻击决策", na_new, na_old, g_new, g_old))
    for k in sorted(set(a_new) | set(a_old)):
        print(_row("  " + k, a_new.get(k, 0), a_old.get(k, 0), g_new, g_old))

    print("\n主阶段动作占比（同一批记录内部，消除对局数差异）：")
    for k in sorted(set(m_new) | set(m_old)):
        print("  %-14s 新 %5.1f%%   旧 %5.1f%%"
              % (k, 100.0 * m_new.get(k, 0) / total_new,
                 100.0 * m_old.get(k, 0) / total_old))
    print("\n注：带 `←` 的行相对差异超过 15%。两批记录都是**自对弈**，"
          "行为分布同时受对手影响，\n    所以这里反映的是「整体风格变化」，"
          "不是「同一局面下的决策变化」。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
