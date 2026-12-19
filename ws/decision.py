# -*- coding: utf-8 -*-
"""决策接口层：把「感知状态 → 评估候选 → 输出动作」固化成统一的三个概念。

对应《基础策略》文档：

    每个决策点拆解为「感知当前状态 → 评估候选动作 → 输出最优动作」的流程，
    规则引擎负责合法性校验，AI 只负责在合法动作中做选择。

三个概念：

  Directive —— 回合基调。每回合开始定一次（SURVIVE / LETHAL / FIELD /
               COMPRESS / BALANCE），决策点内只做局部复核。它通过**权重乘子**
               影响打分，而不是又插一层分支。

  Decision  —— 一次决策的完整输入：局面快照 + 基调 + 候选动作 + 上下文。

  Scorer    —— 打分器。把候选动作映射成可比较的分数，并给出**每项贡献明细**
               （explain），用于调试、日志和交给 LLM 看。

用法：

    d = Decision(kind="attack", view=view, directive=directive,
                 candidates=legal.enumerate_attack(game, player))
    best = decide(d, scorer)
    legal.resolve(...)      # 执行交给规则引擎
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .game_view import GameView

# ================================================================ 回合基调
MODE_SURVIVE = "SURVIVE"
MODE_LETHAL = "LETHAL"
MODE_FIELD = "FIELD"
MODE_COMPRESS = "COMPRESS"
MODE_BALANCE = "BALANCE"

MODE_LABELS = {
    MODE_SURVIVE: "保命",
    MODE_LETHAL: "斩杀",
    MODE_FIELD: "场面",
    MODE_COMPRESS: "压缩",
    MODE_BALANCE: "均衡",
}

# 基调 -> 各评分项的权重乘子（没列出的项按 1.0）
MODE_WEIGHTS: Dict[str, Dict[str, float]] = {
    MODE_SURVIVE: {"survival": 3.0, "compression": 2.0, "damage": 0.5,
                   "field": 0.8, "kill": 0.7, "resource": 1.5},
    MODE_LETHAL: {"damage": 3.0, "kill": 1.5, "field": 0.5,
                  "compression": 0.3, "survival": 0.6},
    MODE_FIELD: {"field": 1.5, "kill": 1.5, "damage": 1.0, "resource": 1.2},
    MODE_COMPRESS: {"compression": 3.0, "field": 1.0, "damage": 0.8,
                    "resource": 1.2},
    MODE_BALANCE: {},
}


class Directive:
    """一个回合的行动基调。"""

    __slots__ = ("mode", "weights", "reason")

    def __init__(self, mode: str = MODE_BALANCE,
                 weights: Optional[Dict[str, float]] = None,
                 reason: str = ""):
        self.mode = mode
        self.weights = dict(MODE_WEIGHTS.get(mode, {}))
        if weights:
            self.weights.update(weights)
        self.reason = reason

    def weight(self, name: str) -> float:
        return float(self.weights.get(name, 1.0))

    @property
    def label(self) -> str:
        return MODE_LABELS.get(self.mode, self.mode)

    def __repr__(self):
        return "<Directive %s %s%s>" % (
            self.mode, self.weights or "{}",
            (" " + self.reason) if self.reason else "")


def decide_priority(view: GameView) -> Directive:
    """回合基调仲裁（《基础策略》二·六）。

    优先级：保命 > 斩杀 > 场面 > 压缩 > 均衡。
    设计成纯函数，方便单测与回放。
    """
    # —— 强信号优先：条件明确、出现频率低 ——
    if view.my_level >= 3 and view.my_clock_count >= 5:
        return Directive(MODE_SURVIVE,
                         reason="我方 3 级且时计 %d，先保命" % view.my_clock_count)
    if view.opp_level >= 3 and view.opp_clock_count >= 5:
        return Directive(MODE_LETHAL,
                         reason="对手 3 级且时计 %d，进斩杀窗口" % view.opp_clock_count)
    if view.my_deck_count < 15:
        return Directive(MODE_COMPRESS,
                         reason="卡组仅剩 %d 张，压缩优先" % view.my_deck_count)
    # —— 场面明显被压制才切 FIELD ——
    # 原条件「场上不足 3 人」在 5 格舞台下过于宽松（实测吃掉 72% 的回合），
    # 收紧为「自己少于 2 人，或比对手少 2 人以上」。
    opp_n = len(view.opp_chars)
    if view.my_stage_count < 2 or view.my_stage_count + 2 <= opp_n:
        return Directive(MODE_FIELD,
                         reason="场面 %d vs %d，需要补场"
                                % (view.my_stage_count, opp_n))
    return Directive(MODE_BALANCE, reason="常规局面")


# ================================================================ 局面评估
def evaluate_game_state(view: GameView) -> float:
    """局面优劣评分，越高越好（《基础策略》二·五）。仅供比较，绝对值无意义。"""
    score = 0.0
    # 1. 等级/时计安全度
    if view.my_level >= 3:
        score -= view.my_clock_count * 2.0
    if view.opp_level >= 3:
        score += view.opp_clock_count * 2.0
    # 2. 场面力量差
    score += (view.total_power(True) - view.total_power(False)) * 0.01
    # 3. 手牌差
    score += (view.my_hand_count - view.opp_hand_count) * 1.5
    # 4. 费用差
    score += (view.my_stock_count - view.opp_stock_count) * 1.0
    # 5. 压缩率差
    try:
        from .simulate import PUBLIC_INFO_ONLY, public_opp_compression
        _opp_c = public_opp_compression(view) if PUBLIC_INFO_ONLY else view.compression(False)
    except Exception:
        _opp_c = view.compression(False)
    score += (view.compression(True) - _opp_c) * 10.0
    # 6. 等级区进度（等级区越厚说明推得越深，但离败北也更近——给小额正向）
    score += view.count_of("level", True) * 0.5
    return score


def evaluate_situation(view: GameView) -> str:
    """局势判定：AGGRESSIVE / DEFENSIVE / NEUTRAL（供宏观策略选择用）。"""
    if view.my_level >= 3 and view.my_clock_count >= 5:
        return "DEFENSIVE"
    if view.opp_level >= 3 and view.opp_clock_count >= 5:
        return "AGGRESSIVE"
    diff = view.total_power(True) - view.total_power(False)
    if diff >= 3000:
        return "AGGRESSIVE"
    if diff <= -3000:
        return "DEFENSIVE"
    return "NEUTRAL"


def decide_strategy(view: GameView, archetype: str = "BALANCED") -> str:
    """宏观策略选择（《基础策略》三）。archetype 由卡组构成推断。"""
    situation = evaluate_situation(view)
    if view.my_level <= 1:
        return "Establish Board"
    if view.my_level >= 3 and situation == "AGGRESSIVE":
        return "Maximize Damage"
    table = {
        ("BURST", "AGGRESSIVE"): "All-in Lethal",
        ("BURST", "NEUTRAL"): "Setup Combo",
        ("COMPRESSION", "DEFENSIVE"): "Max Compression",
        ("COMPRESSION", "NEUTRAL"): "Maintain Advantage",
        ("CONTROL", "AGGRESSIVE"): "Resource Denial",
        ("CONTROL", "NEUTRAL"): "Grind and Control",
    }
    return table.get((archetype, situation), "Balanced")


# ================================================================ 决策与打分
class Decision:
    """一次决策的完整输入。"""

    __slots__ = ("kind", "view", "directive", "candidates", "meta")

    def __init__(self, kind: str, view: GameView,
                 candidates: Sequence[Any],
                 directive: Optional[Directive] = None,
                 meta: Optional[Dict[str, Any]] = None):
        self.kind = kind
        self.view = view
        self.candidates = list(candidates)
        self.directive = directive or Directive()
        self.meta = dict(meta or {})

    def __len__(self):
        return len(self.candidates)

    def __repr__(self):
        return "<Decision %s %d 候选 %s>" % (self.kind, len(self.candidates),
                                             self.directive.mode)


# 评分项签名: fn(decision, action, ctx) -> float
ScoreFn = Callable[[Decision, Any, Dict[str, Any]], float]

# 各决策点的评分项注册表: kind -> [(项名, 函数, 基础权重)]
_SCORERS: Dict[str, List[Tuple[str, ScoreFn, float]]] = {}


def register(kind: str, name: str, fn: ScoreFn, weight: float = 1.0):
    """注册一个评分项。同名覆盖。"""
    items = _SCORERS.setdefault(kind, [])
    for i, (n, _f, _w) in enumerate(items):
        if n == name:
            items[i] = (name, fn, weight)
            return
    items.append((name, fn, weight))


def clear(kind: Optional[str] = None):
    if kind is None:
        _SCORERS.clear()
    else:
        _SCORERS.pop(kind, None)


def scorers_for(kind: str) -> List[Tuple[str, ScoreFn, float]]:
    return list(_SCORERS.get(kind, ()))


class Scorer:
    """默认打分器：按注册表逐项累加，权重 = 基础权重 × 基调权重。"""

    def __init__(self, table: Optional[Dict[str, List[Tuple[str, ScoreFn, float]]]] = None):
        self.table = table if table is not None else _SCORERS

    def breakdown(self, d: Decision, action: Any) -> Dict[str, float]:
        """返回每个评分项的贡献：{项名: 分数}。"""
        out: Dict[str, float] = {}
        ctx: Dict[str, Any] = {"view": d.view, "directive": d.directive}
        for name, fn, w in self.table.get(d.kind, ()):
            try:
                raw = float(fn(d, action, ctx))
            except Exception:
                raw = 0.0
            out[name] = raw * w * d.directive.weight(name)
        return out

    def score(self, d: Decision, action: Any) -> float:
        return sum(self.breakdown(d, action).values())

    def explain(self, d: Decision, action: Any) -> Dict[str, Any]:
        """给调试/LLM 看的明细：总分 + 分项 + 基调。"""
        bd = self.breakdown(d, action)
        return {"kind": d.kind, "mode": d.directive.mode,
                "total": round(sum(bd.values()), 2),
                "items": {k: round(v, 2) for k, v in bd.items()}}


_DEFAULT_SCORER = Scorer()


def decide(d: Decision, scorer: Optional[Scorer] = None,
           default: Any = None) -> Any:
    """枚举 → 打分 → 取最优。空候选返回 default。"""
    if not d.candidates:
        return default
    sc = scorer or _DEFAULT_SCORER
    best, best_score = None, float("-inf")
    for a in d.candidates:
        s = sc.score(d, a)
        if s > best_score:
            best, best_score = a, s
    return best if best is not None else default


def rank(d: Decision, scorer: Optional[Scorer] = None) -> List[Tuple[Any, float]]:
    """返回按分数降序排列的 (动作, 分数)，用于观察候选分布。"""
    sc = scorer or _DEFAULT_SCORER
    scored = [(a, sc.score(d, a)) for a in d.candidates]
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored


def describe_candidates(d: Decision, scorer: Optional[Scorer] = None,
                        limit: int = 5) -> List[str]:
    """候选动作 + 分数 + 明细，一行一个。给日志和 LLM 用。"""
    sc = scorer or _DEFAULT_SCORER
    out = []
    for a, s in rank(d, sc)[:limit]:
        bd = sc.breakdown(d, a)
        top = sorted(bd.items(), key=lambda kv: -abs(kv[1]))[:3]
        detail = " ".join("%s%+.0f" % (k, v) for k, v in top if v)
        out.append("%-46s %8.1f  %s" % (str(a)[:46], s, detail))
    return out
