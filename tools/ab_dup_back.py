"""配对 A/B：后排「不放重复同名集中」这条过滤到底有没有用。

A = `ai`（新逻辑，默认开 `dup_back_gate`）
B = `ai+nodupback`（关掉过滤，回到旧行为）

每个 gid 跑两次（A 先手 / B 先手），抵消先手偏差。同时统计两侧「主阶段结束时
后排有 >= 2 张 In a Break」的次数 —— 过滤生效时 A 侧应该显著更少。

用法：python tools/ab_dup_back.py [局数] [spec_a] [spec_b]
"""
import collections
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import selfplay as SP                                        # noqa: E402
import ws.ai as AI                                           # noqa: E402

_ORIG = AI.AIController.do_main_phase
_A = {}
_BREAK = "In a Break"
_BACK = (3, 4)


def _backs(p):
    out = {}
    for z in _BACK:
        ci = p.stage.get(z)
        if ci is not None:
            out[z] = getattr(ci.card, "name", "") or ""
    return out


def _wrapped(self, game, player):
    try:
        h0 = len(player.hand)
        b0 = _backs(player)
    except Exception:
        return _ORIG(self, game, player)
    ret = _ORIG(self, game, player)
    try:
        b1 = _backs(player)
        if b0 != b1 and len([v for v in b1.values() if _BREAK in v]) >= 2:
            side = getattr(player, "name", "?")
            _A["end2"][side] += 1
            _A["end2_h0"][(side, h0)] += 1
    except Exception:
        pass
    return ret


def main(n_games: int, spec_a: str = "ai", spec_b: str = "ai+nodupback") -> int:
    class _A2:
        a = "ai"
        b = "ai"
        data = "csm"
        deck = ""
        a_deck = ""
        b_deck = ""
        seed = 20260910
        max_rounds = 150
        balanced_start = True
        record_rate = 1.0
        record_side = "both"

    cfg = SP._build_cfg(_A2())
    cfg["a"] = spec_a
    cfg["b"] = spec_b
    SP._init_worker(cfg)
    _A["end2"] = collections.Counter()
    _A["end2_h0"] = collections.Counter()

    AI.AIController.do_main_phase = _wrapped
    win = collections.Counter()
    rounds_tot = 0
    n = 0
    try:
        for gid in range(n_games):
            for first in (0, 1):
                tag, rounds, _nr, _sink = SP.play_match(
                    cfg, spec_a, spec_b, first, False, gid)
                win[tag or "draw"] += 1
                rounds_tot += rounds
                n += 1
    finally:
        AI.AIController.do_main_phase = _ORIG

    a, b, d = win["A"], win["B"], win["draw"]
    dec = max(1, a + b)
    lo, hi = SP.wilson_ci(a, dec)
    print("=" * 84)
    print("配对 A/B：后排重复同名集中过滤")
    print("  A = %-22s   B = %s" % (spec_a, spec_b))
    print("-" * 84)
    print("  对局 %d（每个 gid 双向各一局）  平均回合 %.1f" % (n, rounds_tot / max(1, n)))
    print("  A 胜 %d   B 胜 %d   平 %d" % (a, b, d))
    print("  A 胜率（不计平局）%.1f%%  95%%CI [%.1f%%, %.1f%%]" % (
        100.0 * a / dec, 100.0 * lo, 100.0 * hi))
    print()
    print("  主阶段结束时后排 >= 2 张 In a Break 的次数：")
    print("     A 侧 %d    B 侧 %d" % (_A["end2"]["A"], _A["end2"]["B"]))
    print("  按主阶段开始手牌数分布")
    for side in ("A", "B"):
        dist = {k: v for (s, k), v in _A["end2_h0"].items() if s == side}
        print("     %s: %s" % (side, dict(sorted(dist.items()))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 120,
                          sys.argv[2] if len(sys.argv) > 2 else "ai",
                          sys.argv[3] if len(sys.argv) > 3 else "ai+nodupback"))
