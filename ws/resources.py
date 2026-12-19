# -*- coding: utf-8 -*-
"""资源价值尺度（《基础策略四》）。

四个文档里前三份讲「怎么做」，这一份给的是**统一的度量衡**：六种资源各有边际
价值，任何动作都可以折算成「获得多少资源 − 付出多少资源」，于是不同决策点之间
终于可以比较了。

    手牌 HAND   战术选择空间        来源：抽卡/回收/检索  消耗：出牌/换牌/反击
    费用 STOCK  行动力              来源：触发检查/池宝  消耗：支付费用/集中
    等级 LEVEL  解锁高等级卡        来源：时计溢出/效果  消耗：不可逆
    时计 CLOCK  血量 + 升级资源     来源：伤害/计时      消耗：升级/接近败北
    场面 FIELD  攻击力与应援        来源：出牌/效果登场  消耗：被击倒
    卡组 DECK   压缩率与续航        来源：刷新/回收      消耗：抽卡/推牌/伤害判定

用法：

    v = action_value({"FIELD": 1}, {"HAND": 1, "STOCK": 1}, 1.0, view)
    # 出 1 张角色：场面 +1，付出 1 手牌 + 1 费

设计原则：数值是相对尺度，绝对值无意义；只用于同一个局面内的动作比较。
"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence

from .game_view import GameView

HAND = "HAND"
STOCK = "STOCK"
LEVEL = "LEVEL"
CLOCK = "CLOCK"
FIELD = "FIELD"
DECK = "DECK"

ALL = (HAND, STOCK, LEVEL, CLOCK, FIELD, DECK)

LABELS = {HAND: "手牌", STOCK: "费用", LEVEL: "等级区",
          CLOCK: "时计区", FIELD: "场面", DECK: "卡组"}

# 基准边际价值（文档四·六）
BASE_VALUES: Dict[str, float] = {
    HAND: 3.0, STOCK: 2.0, FIELD: 2.5,
    CLOCK: 1.5, DECK: 1.0, LEVEL: 1.0,
}
# ---------------------------------------------------------------- 时计符号口径
# 设计缺陷记录（数据依据：tools/probe_turn_reward.py，531 样本 / 133 局面）：
# `BASE_VALUES[CLOCK] = 1.5` 把「时钟增加」算成**收益**，而血线告急时
# `resource_value` 还会再 `×2.0` —— 于是在我方最接近败北时，时钟反而成了全场
# 最值钱的资源（1.5 × 2.2 × 2.0 ≈ 6.6）。本文件内部已经自相矛盾：
# `conversion_bonus`（`LEVEL in gains and CLOCK in costs`）与 `leveling_advice`
# （「等级 3 禁止主动增加时计」）都把时钟增加当**代价**。
# 实测：时钟反向口径的局内配对 65.9%（p=0.050）优于原样 64.4%（p=0.074）。
# 打开 `clock_as_cost()` 后：时钟增加记负、减少记正，危险时的 ×2.0 自然变成
# 「越接近败北，多吃一个时钟的惩罚越大」—— 语义随之正确。
# 默认关闭：关闭时行为逐位相同。

REFRESH_SAFE_DECK = 10.0        # 卡组张数 ≥ 此值：刷新风险视为 0
REFRESH_FATAL_DECK = 3.0        # 卡组张数 ≤ 此值：逼近程度满
REFRESH_MAX_PENALTY = 4.0       # 满风险时的扣分（血线告急 + 卡组见底）
COMPRESSION_VMAX = 7.0          # 压缩率的满值价值（「比手牌略大」：标准局面下手牌单位价值 6.6）
COMPRESSION_K = 2.8             # 指数饱和系数 —— 待实验确定（见 tools/probe_compression_curve.py）
_COMPRESSION_DECK = False       # 卡组价值是否改用压缩率（默认关，保证既有行为不变）
_CLOCK_AS_COST = False


def deck_as_compression(on: bool = True) -> bool:
    """把「卡组」从资源类别里拿掉，改用压缩率计价值；返回设置前的值。"""
    global _COMPRESSION_DECK
    old = _COMPRESSION_DECK
    _COMPRESSION_DECK = bool(on)
    return old


def compression_value(view) -> float:
    """我方压缩率的**后验价值**（指数饱和曲线）。

    压缩率 c = 卡组里的高潮卡张数 ÷ 剩余卡组张数。**只用我方** ——
    我方密度高 ⇒ 对方打我时容易翻到 CX 取消伤害（防守价值）；
    对方的压缩率不进本项，只在具体决策里当参考。

    曲线 `V(c) = Vmax × (1 − exp(−k·c))`（用户 2026-09 指定为指数函数）：
    压缩率的收益是**后验**的 —— 执行完动作才知道正负，所以它用于判断动作的
    **方向**（比较动作前后的 V），而不是事前折算成收益。
    边际价值随 c 上升而衰减：压缩率太低 ⇒ 需要推牌更新卡组；很高 ⇒ 尽量少动卡组。

    档位参考：低 <0.17（≈基准 8/50）｜中 0.17–0.33｜高 >0.33｜特殊 ≥0.75（底潮）。
    ⚠️ 别和「触发检查」搞混：那是攻击方翻自己卡组、只决定触发图标效果，
    与伤害取消无关；取消由**被伤害方**翻自己卡组决定（`game._deal_damage_impl`）。
    """
    try:
        c = float(view.compression(True))
    except Exception:
        return 0.0
    if c <= 0.0:
        return 0.0
    import math as _m
    return COMPRESSION_VMAX * (1.0 - _m.exp(-COMPRESSION_K * c))




def refresh_penalty(view) -> float:
    """卡组逼近刷新（耗尽）的**代价**。

    ⚠️ **当前未接入收益**（用户 2026-09：先不接入，等后续行为稳定再考虑）。
    保留实现备用；要接时在 `turn_value` / `_turn_value` 里加一行
    `v -= refresh_penalty(结束后) − refresh_penalty(回合开始)` 即可。

    刷新＝休息室洗回卡组后强制把卡组顶 1 张放进时计区，**不可取消**，
    血线危险时可能直接致死。卡组张数本身不算资源（用户 2026-09），
    但这笔风险必须有归宿，否则 AI 会不在意卡组消耗、过度推牌。

    连续量：代价 = REFRESH_MAX_PENALTY × 逼近程度 × 血线危险度。
    只在 `deck_as_compression` 打开时生效（旧口径已按张数计分，避免双重计入）。
    """
    if not _COMPRESSION_DECK:
        return 0.0
    try:
        deck = float(view.my_deck_count)
        lv = int(getattr(view, "my_level", 0) or 0)
        ck = int(getattr(view, "my_clock_count", 0) or 0)
    except Exception:
        return 0.0
    if deck >= REFRESH_SAFE_DECK:
        return 0.0
    span = max(1e-6, REFRESH_SAFE_DECK - REFRESH_FATAL_DECK)
    prox = (REFRESH_SAFE_DECK - deck) / span
    prox = max(0.0, min(1.0, prox))
    if lv >= 3 and ck >= 5:
        danger = 1.0
    elif lv >= 3 or ck >= 5:
        danger = 0.5
    else:
        danger = 0.25
    return REFRESH_MAX_PENALTY * prox * danger


def clock_as_cost(on: bool = True) -> bool:
    """设置时计符号口径；返回设置前的值（默认 False = 原样）。"""
    global _CLOCK_AS_COST
    old = _CLOCK_AS_COST
    _CLOCK_AS_COST = bool(on)
    return old


def clock_semantics() -> bool:
    """当前是否启用「时计 = 代价」口径。"""
    return _CLOCK_AS_COST


def _res_sign(name: str) -> float:
    """资源的符号：开启时计口径后 CLOCK 取负。关闭时恒为 1.0（乘 1.0 不改值，逐位相同）。"""
    return -1.0 if (_CLOCK_AS_COST and name == CLOCK) else 1.0

# ---------------------------------------------------------------- 阶段优先级
def resource_priority(view: GameView) -> List[str]:
    """当前最该关注的资源顺序（文档四·四的阶段表 + 三四·六的仲裁）。"""
    # 劣势：生存优先
    if view.my_level >= 3 and view.my_clock_count >= 5:
        return [CLOCK, DECK, STOCK, HAND, FIELD, LEVEL]
    # 优势：斩杀优先
    if view.opp_level >= 3 and view.opp_clock_count >= 5:
        return [FIELD, STOCK, HAND, CLOCK, DECK, LEVEL]
    # 前期：铺场建立基础
    if view.my_level <= 1:
        return [FIELD, HAND, STOCK, CLOCK, DECK, LEVEL]
    # 中期：手牌与费用决定战术展开
    return [HAND, STOCK, FIELD, DECK, CLOCK, LEVEL]


def resource_value(name: str, view: GameView) -> float:
    """某种资源在当前局面的边际价值（文档四·六的 resource_value）。"""
    if name == DECK and _COMPRESSION_DECK:
        return 0.0          # 卡组张数不是资源；价值改由 compression_value 计
    base = BASE_VALUES.get(name, 1.0)
    prio = resource_priority(view)
    if name in prio:
        rank = prio.index(name)
        base *= 1.0 + (6 - rank) * 0.2

    # —— 危险信号修正（文档四·一的风险列）——
    if name == HAND and view.my_hand_count <= 2:
        base *= 1.8                      # 手牌 ≤2 极度危险
    if name == STOCK and view.my_stock_count == 0:
        base *= 1.5
    if name == CLOCK:
        if view.my_level >= 3 and view.my_clock_count >= 5:
            base *= 2.0                  # 血线告急
        elif view.my_level >= 3:
            base *= 1.3
    if name == DECK and view.my_deck_count <= 5:
        base *= 1.5                      # 刷新风险
    if name == FIELD and view.my_stage_count == 0:
        base *= 1.6                      # 空场会被直接攻击
    return base


def phase_multiplier(view: GameView) -> float:
    """整体阶段修正（文档四·六）。"""
    if view.my_level >= 3 and view.my_clock_count >= 5:
        return 1.3                       # 生存危机
    if view.opp_level >= 3 and view.opp_clock_count >= 5:
        return 1.2                       # 斩杀窗口
    return 1.0


# ---------------------------------------------------------------- 转化加成
def conversion_bonus(gains: Dict[str, float], costs: Dict[str, float],
                     view: GameView) -> float:
    """资源转化效率加成（文档四·三）。"""
    bonus = 0.0
    # 手牌→费用（集中）：费用紧张时更值
    if HAND in costs and STOCK in gains:
        if view.my_stock_count < 3:
            bonus += 2.0
    # 卡组→费用（池/宝触发）
    if DECK in costs and STOCK in gains and not _COMPRESSION_DECK:
        if view.my_stock_count < 3:
            bonus += 1.5
    # 时计→等级（升级）：手上有高等级卡时更值
    if LEVEL in gains and CLOCK in costs:
        hi = sum(1 for c in view.my_hand
                 if (getattr(getattr(c, "card", None), "level", 0) or 0) > view.my_level)
        if hi:
            bonus += 2.5
    # 场面→手牌（门回收）：手牌少时更值
    if HAND in gains and view.my_hand_count <= 3:
        bonus += 1.5
    return bonus


# ---------------------------------------------------------------- 主入口
def action_value(gains: Optional[Dict[str, float]] = None,
                 costs: Optional[Dict[str, float]] = None,
                 view: Optional[GameView] = None,
                 is_conversion: bool = False) -> float:
    """一个动作的资源转化评分。越高越值得做（文档四·六 evaluate_action）。"""
    if view is None:
        return 0.0
    gains = dict(gains or {})
    costs = dict(costs or {})
    score = 0.0
    for r, n in gains.items():
        if r in BASE_VALUES:
            score += resource_value(r, view) * float(n) * _res_sign(r)
    for r, n in costs.items():
        if r in BASE_VALUES:
            score -= resource_value(r, view) * float(n) * _res_sign(r)
    if is_conversion:
        score += conversion_bonus(gains, costs, view)
    return score * phase_multiplier(view)


# ---------------------------------------------------------------- 常见错误检查
def hoarding_advice(view: GameView) -> str:
    """费用囤积检查（文档四·五·错误1）。"""
    if view.my_stock_count >= 8 and view.my_hand_count >= 5:
        return "SPEND_NOW"               # 费用与手牌都溢出，该花
    if view.my_stock_count >= 6 and view.my_stage_count < 2:
        return "SPEND_ON_FIELD"          # 有费没场面，优先铺场
    return "HOLD"


def hand_depletion_advice(view: GameView) -> str:
    """手牌耗尽检查（错误2）。"""
    if view.my_hand_count <= 3:
        return "CONSERVE_HAND"
    if view.my_hand_count <= 4:
        return "CAUTIOUS_PLAY"
    return "NORMAL"


def leveling_advice(view: GameView) -> str:
    """盲目升级检查（错误3）——等级 3 禁止主动增加时计。"""
    if view.my_level >= 3:
        return "FORBID_CLOCK_INCREASE"
    if view.my_level == 2 and view.my_clock_count >= 5:
        return "CAUTIOUS"
    return "NORMAL"


def refresh_advice(view: GameView) -> str:
    """刷新时机检查（错误4）。"""
    if view.my_deck_count <= 3 and view.my_level >= 3 and view.my_clock_count >= 5:
        return "AVOID_REFRESH"           # 刷新可能直接致死
    if view.my_deck_count <= 3 and view.my_level >= 3:
        return "CAUTIOUS_PUSH"
    return "NORMAL"


def brief(view: GameView) -> Dict[str, object]:
    """资源总览，给日志 / LLM 看。"""
    return {
        "priority": resource_priority(view),
        "values": {LABELS[r]: round(resource_value(r, view), 2) for r in ALL},
        "hand": view.my_hand_count, "stock": view.my_stock_count,
        "level": view.my_level, "clock": view.my_clock_count,
        "field": view.my_stage_count, "deck": view.my_deck_count,
        "advice": {
            "hoarding": hoarding_advice(view),
            "hand": hand_depletion_advice(view),
            "leveling": leveling_advice(view),
            "refresh": refresh_advice(view),
        },
    }
