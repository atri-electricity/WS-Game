"""训练现状摘要：把 train_data / ws 下的模型与训练产物汇总成一份可读状态。

用途：回答「现在 AI 的训练情况如何」——不需要翻几十个 json。

输出：
  1. 卡组数据（train_data/self_*/summary.json）：局数、记录数、耗时、先手偏差；
  2. 价值模型（ws/value*.json）：维度、样本数、验证准确率、时间戳；
  3. 策略模型（ws/policy_*.json 与 ws/exp_*/）：维度、样本数、准确率；
  4. 最近改动的 12 个训练/评估产物（按 mtime）。

用法：python tools/training_status.py
"""
import glob
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _scalars(obj, prefix=""):
    out = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (int, float, str, bool)) or v is None:
                out.append(("%s%s" % (prefix, k), v))
            elif isinstance(v, list) and len(v) <= 4 and all(
                    isinstance(x, (int, float, str)) for x in v):
                out.append(("%s%s" % (prefix, k), v))
    return out


def _load(p):
    try:
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception as e:
        return {"_error": str(e)}


def _mt(p):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(p)))
    except Exception:
        return "-"


print("=" * 78)
print("① 自对弈数据（train_data/*/summary.json）")
print("=" * 78)
rows = []
for p in sorted(glob.glob(os.path.join(ROOT, "train_data", "*", "summary.json"))):
    d = _load(p)
    name = os.path.basename(os.path.dirname(p))
    rows.append((os.path.getmtime(p), name, d, p))
for _m, name, d, _p in sorted(rows, reverse=True):
    if "matches" not in d:
        continue
    print("  %-16s 局数=%-6s 记录=%-8s 耗时=%-7s 先手偏差=%-7s errors=%s  %s"
          % (name, d.get("matches"), d.get("records"),
             ("%.0fs" % d["seconds"]) if isinstance(d.get("seconds"), (int, float)) else "-",
             d.get("a_winrate"), d.get("errors"), _mt(_p)))

print()
print("=" * 78)
print("② 价值模型（ws/value*.json）")
print("=" * 78)
for p in sorted(glob.glob(os.path.join(ROOT, "ws", "value*.json")),
                key=os.path.getmtime, reverse=True):
    d = _load(p)
    meta = dict(_scalars(d))
    n_feat = len(d.get("w", d.get("weights", [])) or []) if isinstance(d, dict) else 0
    print("  %-18s dim=%-4s %s  [%s]" % (
        os.path.basename(p), n_feat or meta.get("dim", "-"),
        "  ".join("%s=%s" % (k, v) for k, v in list(meta.items())[:5]), _mt(p)))

print()
print("=" * 78)
print("③ 策略模型（ws/policy_*.json + ws/exp_*/）")
print("=" * 78)
for p in sorted(glob.glob(os.path.join(ROOT, "ws", "policy*.json")) +
                glob.glob(os.path.join(ROOT, "ws", "exp_*", "policy_*.json")),
                key=os.path.getmtime, reverse=True):
    d = _load(p)
    meta = dict(_scalars(d))
    rel = os.path.relpath(p, ROOT)
    print("  %-34s %s  [%s]" % (
        rel, "  ".join("%s=%s" % (k, v) for k, v in list(meta.items())[:6]), _mt(p)))

print()
print("=" * 78)
print("④ 最近改动的训练/评估产物（12 个）")
print("=" * 78)
files = []
for pat in ("train_data/**/*.json", "train_data/**/*.md", "train_data/**/*.jsonl*",
            "ws/*.json"):
    files.extend(glob.glob(os.path.join(ROOT, pat), recursive=True))
files = [f for f in files if os.path.isfile(f)]
for f in sorted(files, key=os.path.getmtime, reverse=True)[:12]:
    print("  %s  %8.1f KB  %s" % (_mt(f), os.path.getsize(f) / 1024.0,
                                  os.path.relpath(f, ROOT)))
