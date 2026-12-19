# -*- coding: utf-8 -*-
"""蒸馏 AI：在关键决策点用打分模型替代启发式的选择，其余保持启发式。

模型训练见 tools/train_policy.py，数据采集见 tools/selfplay.py。

权重文件（--out-dir 默认为 ws/）：
  policy_main.json    主阶段决策   dim = 31(全局) + 45(候选) = 76
  policy_attack.json  攻击宣言     dim = 31(全局) + 29(候选) = 60

设计约束：
  - 纯标准库推理（权重是 JSON 数组，点积手写），不引入 numpy；
  - 任何异常/维度不符/对象失效都回退启发式 —— 对局绝不因模型问题而崩；
  - 特征编码顺序必须与 training 端严格一致：X = 全局特征 + 候选特征；
  - records 参数可收集「模型自己下的决策」，用于 DAgger 式迭代再训练。

用法：
    from ws.ai_distill import DistilledAI
    ctrl = DistilledAI(game, player, weights_path="ws/policy_main.json")
"""
from __future__ import annotations

import json
import os
from operator import mul
from typing import Dict, List, Optional, Sequence

from .ai import AIController
from .game import ALL_STAGE
from . import legal, features
from .legal import (KIND_END, KIND_PLAY, KIND_EVENT, KIND_ACT,
                     KIND_MOVE)

_MODEL_FILES = {"main": "policy_main.json", "attack": "policy_attack.json"}


class LinearScorer:
    """线性打分器（推理端）：score(x) = w·x。"""

    __slots__ = ("point", "dim", "w", "meta", "path")

    def __init__(self, obj: dict, path: str = ""):
        self.point = str(obj.get("point") or "")
        self.w = [float(x) for x in (obj.get("w") or [])]
        self.dim = int(obj.get("dim") or len(self.w))
        self.meta = obj.get("meta") or {}
        self.path = path
        if len(self.w) != self.dim:
            raise ValueError("权重维度不一致：dim=%d len(w)=%d" % (self.dim, len(self.w)))

    def score(self, x: Sequence[float]) -> float:
        return sum(map(mul, self.w, x))

    def argmax(self, X: Sequence[Sequence[float]]) -> int:
        """返回分数最高的候选下标；维度不符时抛异常（由调用方回退）。"""
        if not X:
            raise ValueError("空候选集")
        if len(X[0]) != self.dim:
            raise ValueError("特征维度不符：需要 %d，实际 %d" % (self.dim, len(X[0])))
        w = self.w
        best_i = 0
        best_s = sum(map(mul, w, X[0]))
        for i in range(1, len(X)):
            s = sum(map(mul, w, X[i]))
            if s > best_s:
                best_s, best_i = s, i
        return best_i

    def top2(self, X: Sequence[Sequence[float]]):
        """返回 (best_idx, best_score, second_score)，用于置信度诊断。"""
        vals = [(sum(map(mul, self.w, x)), i) for i, x in enumerate(X)]
        vals.sort(reverse=True)
        if len(vals) == 1:
            return vals[0][1], vals[0][0], float("-inf")
        return vals[0][1], vals[0][0], vals[1][0]


def load_model(path: str) -> LinearScorer:
    with open(path, "r", encoding="utf-8") as fp:
        obj = json.load(fp)
    return LinearScorer(obj, path)


def _models_dir(weights_path: Optional[str]) -> Optional[str]:
    """权重路径 -> 模型所在目录（接受文件或目录）。"""
    if not weights_path:
        return None
    if os.path.isdir(weights_path):
        return weights_path
    d = os.path.dirname(os.path.abspath(weights_path))
    return d or None


class DistilledAI(AIController):
    """蒸馏控制器：主阶段 / 攻击宣言用模型打分，其余决策点沿用启发式。"""

    def __init__(self, game, player, weights_path: Optional[str] = None,
                 records: Optional[List[dict]] = None,
                 track_heuristic: bool = False,
                 difficulty: float = 1.0, verbose: bool = False):
        super().__init__(game, player, difficulty)
        self.records = records
        self.track_heuristic = bool(track_heuristic)
        self.verbose = bool(verbose)
        self.models: Dict[str, LinearScorer] = {}
        self.stats = {"applied_main": 0, "applied_attack": 0,
                      "fallback_main": 0, "fallback_attack": 0,
                      "diverge_main": 0, "diverge_attack": 0, "compared": 0,
                      "gate_used": 0, "gate_skip": 0}
        # 顾问模式开关：非空时只在 KIND_PLAY 候选间排序（spec `@gate=play`）。
        self.gate_kind = ""
        self._load(weights_path)

    # ---------------- 权重加载 ----------------
    def _load(self, weights_path: Optional[str]):
        d = _models_dir(weights_path)
        if d is None:
            d = os.path.dirname(os.path.abspath(__file__))     # ws/ 目录
        for point, fname in _MODEL_FILES.items():
            p = os.path.join(d, fname)
            if not os.path.isfile(p):
                continue
            try:
                self.models[point] = load_model(p)
                if self.verbose:
                    print("[distill] 载入 %s（dim=%d，val_acc=%s）"
                          % (p, self.models[point].dim,
                             self.models[point].meta.get("val_acc", "?")))
            except Exception as e:
                print("[distill] 载入失败 %s：%s" % (p, e))

    # ---------------- 编码 ----------------
    def _encode(self, point: str, cands,
                heur_key: Optional[str] = None) -> List[List[float]]:
        """与 tools/train_policy.py::build_xy 完全一致的拼接顺序。"""
        g = features.global_features(self.game, self.player)
        if point == "main":
            return [g + features.main_candidate_features(
                self.game, self.player, a, ai=self, heur_key=heur_key)
                for a in cands]
        return [g + features.attack_candidate_features(
            self.game, self.player, o, ai=self, heur_key=heur_key)
            for o in cands]

    # ---------------- 记录 ----------------
    def _record(self, point: str, cands, idx: int,
                heur_key: Optional[str] = None):
        if self.records is None:
            return
        try:
            if point == "main":
                rec = features.record_main_decision(
                    self.game, self.player, cands, idx, ai=self, heur_key=heur_key)
            else:
                rec = features.record_attack_decision(
                    self.game, self.player, cands, idx, ai=self, heur_key=heur_key)
            self.records.append(rec)
        except Exception:
            pass

    # ---------------- 启发式分歧诊断 ----------------
    def _note_divergence(self, point: str, model_act, heur_act):
        """model_act / heur_act 均为动作 key 字符串；不同则计数。"""
        if not self.track_heuristic:
            return
        self.stats["compared"] += 1
        if model_act != heur_act:
            self.stats["diverge_" + point] += 1

    # ---------------- 主阶段 ----------------
    def _pick_main_action(self):
        m = self.models.get("main")
        if m is None:
            return super()._pick_main_action()
        try:
            acts = legal.enumerate_main(self.game, self.player)
        except Exception:
            self.stats["fallback_main"] += 1
            return super()._pick_main_action()
        if len(acts) < 2:
            # 候选唯一：直接执行（无决策价值）
            if not acts:
                return super()._pick_main_action()
            v = legal.resolve_main(self.game, self.player, acts[0])
            if v is not None or acts[0].kind == KIND_END:
                return v
            self.stats["fallback_main"] += 1
            return super()._pick_main_action()

        # 启发式选择 = 残差特征（heur_is_choice）的基线；每步都要算，保持与训练一致
        try:
            heur = super()._pick_main_action()
            heur_key = self._key_of_main(heur)
        except Exception:
            heur, heur_key = None, None

        # ---- 顾问模式（spec `@gate=play`）：只在「出角色」候选之间排序 ----
        #
        # 全权接管要求模型**跨动作种类**比较分数，而线性打分器的这一层没有标定
        # （§8.2：接管后 57.8% 选 event / 95.8% 选 move，A/B 仅 6.5~37%）。
        # 顾问模式把种类选择还给规则分支，只让模型决定「同类里选哪个」。
        gate = getattr(self, "gate_kind", "")
        if gate:
            # gate="play"：只顾问「出角色」；gate="kind"：在启发式所选**种类内部**顾问。
            # 两者都避开「跨种类打分未标定」这一层，只是适用范围不同。
            if gate == "kind":
                if heur is None:
                    self.stats["gate_skip"] += 1
                    return super()._pick_main_action()
                want = {"char": KIND_PLAY, "event": KIND_EVENT, "act": KIND_ACT,
                        "move": KIND_MOVE}.get(heur[0], KIND_END)
                plays = [a2 for a2 in acts if getattr(a2, "kind", "") == want]
            else:
                if not (heur and heur[0] == "char"):
                    self.stats["gate_skip"] += 1      # 启发式没出人 → 完全不干预
                    return heur if heur is not None else super()._pick_main_action()
                plays = [a2 for a2 in acts if getattr(a2, "kind", "") == KIND_PLAY]
            if len(plays) < 2:
                self.stats["gate_skip"] += 1
                return heur
            try:
                idx_p = m.argmax(self._encode("main", plays, heur_key))
            except Exception:
                self.stats["fallback_main"] += 1
                return heur
            chosen_p = legal.resolve_main(self.game, self.player, plays[idx_p])
            if not chosen_p or chosen_p[0] != "char":
                self.stats["gate_skip"] += 1
                return heur
            if self.track_heuristic and heur_key is not None:
                self._note_divergence("main", plays[idx_p].key, heur_key)
            self.stats["applied_main"] += 1
            self.stats["gate_used"] += 1
            self._record("main", plays, idx_p, heur_key)
            return chosen_p

        try:
            idx = m.argmax(self._encode("main", acts, heur_key))
        except Exception:
            self.stats["fallback_main"] += 1
            return heur if heur is not None else super()._pick_main_action()

        a = acts[idx]
        chosen = legal.resolve_main(self.game, self.player, a)
        if chosen is None and a.kind != KIND_END:
            self.stats["fallback_main"] += 1      # 索引失效 → 交回启发式
            return heur if heur is not None else super()._pick_main_action()

        if self.track_heuristic and heur_key is not None:
            self._note_divergence("main", a.key, heur_key)
        self.stats["applied_main"] += 1
        self._record("main", acts, idx, heur_key)
        return chosen

    def _key_of_main(self, act) -> str:
        if act is None:
            return "end"
        kind = act[0]
        try:
            if kind == "char":
                _, ci, pos = act
                return "play:%d:%d" % (self.player.hand.index(ci), pos)
            if kind == "event":
                _, ci = act
                return "event:%d" % self.player.hand.index(ci)
            if kind == "act":
                _, ci, ab = act
                pos = next((p for p in ALL_STAGE if self.player.stage.get(p) is ci), -1)
                return "act:%d:%d" % (pos, ab)
            if kind == "move":
                return "move:%d:%d" % (act[1], act[2])
        except Exception:
            return "?"
        return "?"

    # ---------------- 攻击宣言 ----------------
    def declare_attack(self, game, player):
        m = self.models.get("attack")
        if m is None:
            return super().declare_attack(game, player)
        # 启发式选择：既是残差特征（heur_is_choice），也决定「是否停手」——
        # 攻击枚举里没有「不攻击」候选，故停手维度沿用启发式，避免模型被迫攻击
        try:
            heur = super().declare_attack(game, player)
        except Exception:
            heur = None
        if heur is None:
            return None
        try:
            opts = legal.enumerate_attack(game, player)
        except Exception:
            self.stats["fallback_attack"] += 1
            return heur
        if not opts:
            return heur
        hpos = next((p for p in ALL_STAGE if player.stage.get(p) is heur[0]), -1)
        heur_key = "attack:%d:%s" % (hpos, heur[1])
        if len(opts) < 2:
            return heur
        try:
            idx = m.argmax(self._encode("attack", opts, heur_key))
        except Exception:
            self.stats["fallback_attack"] += 1
            return heur

        o = opts[idx]
        ci = player.stage.get(o.pos)
        if ci is None:
            self.stats["fallback_attack"] += 1
            return heur

        if self.track_heuristic:
            self._note_divergence("attack", o.key, heur_key)
        self.stats["applied_attack"] += 1
        self._record("attack", opts, idx, heur_key)
        return (ci, o.atype)

    # ---------------- 诊断 ----------------
    def report(self) -> dict:
        s = dict(self.stats)
        tot_m = s["applied_main"] + s["fallback_main"]
        tot_a = s["applied_attack"] + s["fallback_attack"]
        s["main_fallback_rate"] = round(s["fallback_main"] / tot_m, 4) if tot_m else 0.0
        s["attack_fallback_rate"] = round(s["fallback_attack"] / tot_a, 4) if tot_a else 0.0
        s["main_diverge_rate"] = round(s["diverge_main"] / tot_m, 4) if tot_m else 0.0
        s["attack_diverge_rate"] = round(s["diverge_attack"] / tot_a, 4) if tot_a else 0.0
        s["models"] = sorted(self.models.keys())
        return s
