# -*- coding: utf-8 -*-
"""知识对照实验：临时禁用/启用某个评分函数，跑同一批种子看胜率差。

为什么要用脚本而不是手改：对照实验要求「改 → 测 → 恢复」三步原子完成，
手改很容易忘了恢复（本项目已经踩过「忘了把开关打开」的坑）。

用法：
    python tools/ablate.py --func _opp_damage_value --matches 2500

原理：把 `s += self._opp_damage_value(...)` 这样的调用点临时注释掉，
跑完 A/B 再原样恢复（finally 保证恢复）。
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def main(argv) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--func", required=True, help="要禁用的评分函数名（不含括号）")
    ap.add_argument("--matches", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=515151)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--profile", default="8风少钱_llm")
    ap.add_argument("--v2", action="store_true", help="对照 v2 而不是旧分支")
    args = ap.parse_args(argv[1:])

    path = os.path.join(_ROOT, "ws", "ai.py")
    with open(path, "r", encoding="utf-8", newline="") as f:
        original = f.read()

    # 找到调用点：`score += self._func(` / `s += self._func(` / `+= self._func(...)`
    # 两种调用形式都要认：
    #   `score += self._func(...)`
    #   `_dv = self._func(...)`（先存变量再按攻击力归一）
    # 关键：不能只注释掉「有函数名的那一行」——后者会把 `_dv` 变成未定义。
    # 所以要整条语句注释掉：带函数名的行 + 后续缩进更深的延续行。
    pat = re.compile(
        r"^(\s*)((?:(?:\w+)\s*\+=\s*|\w+\s*=\s*))self\.%s\(" % re.escape(args.func),
        re.M)
    hits = pat.findall(original)

    lines = original.splitlines(keepends=True)
    kill = set()
    for i, ln in enumerate(lines):
        if not pat.match(ln):
            continue
        kill.add(i)
        indent = len(ln) - len(ln.lstrip())
        for j in range(i + 1, len(lines)):
            nxt = lines[j]
            if not nxt.strip():
                break
            nind = len(nxt) - len(nxt.lstrip())
            if nind <= indent:
                break
            kill.add(j)
    disabled = "".join(
        ("# [ablate] " + ln if (i in kill and not ln.lstrip().startswith("#")) else ln)
        for i, ln in enumerate(lines))
    if not kill:
        print("[错误] 没定位到可注释的语句")
        return 2
    print("找到语句（行号 %s），临时注释" % sorted(i + 1 for i in kill))
    tmp = path + ".ablate_backup"
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(original)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(disabled)

        spec_a = "profile:%s%s" % (args.profile, "+v2" if args.v2 else "")
        spec_b = "profile:%s" % args.profile
        cmd = [sys.executable, os.path.join(_ROOT, "tools", "selfplay.py"),
               "--matches", str(args.matches), "--workers", str(args.workers),
               "--balanced-start", "--seed", str(args.seed),
               "--a", spec_b, "--b", spec_a,
               "--out", os.path.join(os.environ.get("TEMP", "."), "ws_ablate_out")]
        print("\n禁用 %s 后跑 A/B：%s vs %s（%d 局）"
              % (args.func, spec_b, spec_a, args.matches))
        # 注意：不用 capture_output（沙箱下子进程管道可能被拒），
        # 直接把子进程 stdout 重定向到文件。
        logpath = os.path.join(os.environ.get("TEMP", "."), "ws_ablate_log.txt")
        with open(logpath, "w", encoding="utf-8") as fh:
            subprocess.run(cmd, cwd=_ROOT, stdout=fh,
                           stderr=subprocess.STDOUT)
        with open(logpath, "r", encoding="utf-8", errors="replace") as fh:
            out = fh.read()
        tail = [ln for ln in out.splitlines() if ln.strip()][-8:]
        print("\n".join(tail))
    finally:
        # 无论如何都恢复原文件
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(original)
        if os.path.isfile(tmp):
            os.remove(tmp)
        with open(path, "r", encoding="utf-8", newline="") as f:
            back = f.read()
        print("\n[恢复] %s 已还原：%s" % (args.func, "成功" if back == original else "失败！"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
