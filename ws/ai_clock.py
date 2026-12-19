# -*- coding: utf-8 -*-
"""时计决策策略：用线性打分器接管 `decide_clock` / `choose_clock_card`。

**只覆盖时计阶段的两个决策**，其余（主阶段 / 攻击 / 反击 / 升级选牌）完全沿用启发式
⇒ 行为差异面很小，任何变化都能归因到这个决策点。

判据口径（用户 2026-09）：只模拟一回合、用「当回合资源收益」衡量，**不打终局、不看胜负**。
评估用 `tools/probe_clock_gap.py --model <本模型>`，它按同一口径算 gap/命中率。

`heur_is_choice` 这一维要求知道"启发式会怎么选"，所以推理时也要算一遍 —— 用**独立实例**
算，避免第二次调用 `decide_clock` 时受内部状态影响（与采集端做法一致）。
"""
import json
import os
from typing import Optional, Tuple

from .ai import AIController
from .clock_feats import clock_features

_DEFAULT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "clock_policy.json")


def load_clock_model(path: str):
    with open(path, "r", encoding="utf-8") as f:
        o = json.load(f)
    w = [float(x) for x in (o.get("w") or [])]
    return w, int(o.get("dim") or len(w)), (o.get("meta") or {})


def _argmax(w, X):
    bi, bs = 0, float("-inf")
    for i, x in enumerate(X):
        s = 0.0
        for k, wk in enumerate(w):
            s += wk * x[k]
        if s > bs:
            bs, bi = s, i
    return bi


class ClockPolicyAI(AIController):
    """时计决策走模型；模型缺失或异常时逐项回退到启发式。"""

    def __init__(self, game, player, weights_path: Optional[str] = None,
                 difficulty: float = 1.0, verbose: bool = False):
        super().__init__(game, player, difficulty)
        self.w = None
        self.dim = 0
        self.meta = {}
        self.stats = {"apply": 0, "fallback": 0, "skip": 0, "up": 0, "err": 0}
        p = weights_path or _DEFAULT
        if p and os.path.isfile(p):
            try:
                self.w, self.dim, self.meta = load_clock_model(p)
                if verbose:
                    print("[clock] 载入 %s（dim=%d）" % (p, self.dim))
            except Exception as e:
                self.w = None
                if verbose:
                    print("[clock] 载入失败 %s：%s" % (p, e))
        self._want = "unset"

    # ---------------- 启发式对照（独立实例，避免副作用） ----------------
    def _heur_pick(self, game, player) -> Optional[int]:
        try:
            tmp = AIController(game, player)
            if not tmp.decide_clock(game, player):
                return None
            ci = tmp.choose_clock_card(game, player)
            if ci is None:
                return None
            return list(player.hand).index(ci)
        except Exception:
            return None

    def _predict(self, game, player) -> Tuple[str, Optional[int]]:
        """返回 (`want`, `heur_pick`)；`want` 为 `"fallback"` 表示交回启发式。"""
        hand = list(getattr(player, "hand", []) or [])
        if self.w is None or not hand:
            self.stats["fallback"] += 1
            return "fallback", None
        cands = [None] + list(range(len(hand)))
        try:
            hp = self._heur_pick(game, player)
            X = clock_features(game, player, cands, hp)
            if len(X[0]) != len(self.w):
                self.stats["err"] += 1
                return "fallback", hp
            i = _argmax(self.w, X)
        except Exception:
            self.stats["err"] += 1
            return "fallback", None
        self.stats["apply"] += 1
        return cands[i], hp

    # ---------------- 覆盖两个决策 ----------------
    def decide_clock(self, game, player) -> bool:
        want, _hp = self._predict(game, player)
        if want == "fallback":
            self._want = "unset"
            return super().decide_clock(game, player)
        self._want = want
        if want is None:
            self.stats["skip"] += 1
            return False
        self.stats["up"] += 1
        return True

    def choose_clock_card(self, game, player):
        want = self._want
        if want == "unset" or want == "fallback":
            return super().choose_clock_card(game, player)
        if want is None:
            return None
        try:
            return player.hand[want]
        except Exception:
            return super().choose_clock_card(game, player)
