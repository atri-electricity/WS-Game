# -*- coding: utf-8 -*-
"""压缩与推牌（Compression / Deck Pushing）。

《基础策略》一·三 与 三 的核心战术：卡组初始 8/50 = 16% 高潮密度，
伤害判定翻到高潮就取消。通过主动减少卡组张数、把非高潮卡送进休息室，
可以让剩余卡组的高潮密度显著提高（例如 25 张含 7 张潮 = 28%）。

    推牌是手段，压缩是目的。

本模块只做**估值与决策**，不执行任何效果——执行仍由规则引擎负责。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .game_view import GameView

# 真正的推牌手段（把卡组顶的牌送进休息室 / 加速刷新）
PUSH_OPS = ("Mill", "Brainstorm", "Refresh", "ShuffleDeck")
# 检索类（间接压缩，但收益小得多）
SEARCH_OPS = ("SearchDeck", "SearchWaitingRoom", "SearchLocationForTargets",
              "SearchMemory")

BASE_COMPRESSION = 8.0 / 50.0        # 初始高潮密度


def compression_priority(view: GameView) -> float:
    """当前对压缩的需求程度，0~1（《基础策略》一·三）。

    血线越危险越需要压缩（赌取消保命）；卡组越薄压缩收益越高。
    """
    if view.my_level >= 3 and view.my_clock_count >= 5:
        return 1.0      # 生死线：必须压缩
    if view.my_level >= 2 and view.my_clock_count >= 5:
        return 0.8
    if view.my_deck_count <= 15:
        return 0.7      # 卡组很薄，收益高
    return 0.3 + view.compression(True) * 0.5


def count_push_ops(card) -> int:
    """这张卡有几个推牌操作（递归 children）。"""
    n = 0

    def walk(steps):
        nonlocal n
        for st in steps or []:
            if getattr(st, "op", "") in PUSH_OPS:
                n += 1
            ch = getattr(st, "children", None)
            if ch:
                walk(ch)

    for ab in getattr(card, "abilities", None) or []:
        walk(getattr(ab, "body", None))
    return n


def refresh_risk(view: GameView, push_count: int = 1) -> Dict[str, Any]:
    """推 push_count 张之后触发刷新的风险（《基础策略》三·风险）。

    刷新惩罚：休息室洗回卡组后，强制把新卡组顶 1 张放进时计区，**不可取消**。
    在血线危险时这可能直接致死。
    """
    left = view.my_deck_count - max(0, int(push_count))
    if left > 0:
        return {"refreshes": False, "fatal": False, "left": left}
    fatal = view.my_level >= 3 and view.my_clock_count >= 5
    return {"refreshes": True, "fatal": fatal, "left": left}


def estimate_compression_after(view: GameView, push_count: int,
                              use_refresh_comp: bool = False) -> float:
    """推牌后的预期高潮密度（粗估：假设推出的是非高潮卡）。

    `use_refresh_comp=True`（开关 `+refcomp`，§4.8 最后一项接口）时，
    **会刷新的那一支**改用 `GameView.refresh_compression`（休息室潮占比）——
    刷新后的新卡组就是休息室洗回来的，密度本该由它决定。
    旧写法在这里返回常数 `BASE_COMPRESSION = 8/50`，等于把「休息室 6 张里 4 张潮」
    和「休息室一张潮都没有」当成同一个局面 ⇒ 无差分（§4.8 判 `+cancelexp` 死刑的同一个错）。
    """
    total = view.my_deck_count - max(0, int(push_count))
    if total <= 0:
        if not use_refresh_comp:
            # 旧口径（默认）：密度回到基准附近
            return BASE_COMPRESSION
        try:
            return float(view.refresh_compression(True))
        except Exception:
            return BASE_COMPRESSION
    climaxes = view.deck_climaxes(True)
    return climaxes / float(total)


def push_value(view: GameView, push_count: int = 1, cost: int = 0,
               use_refresh_comp: bool = False) -> float:
    """一次推牌操作的估值。正数表示值得做（《基础策略》三·决策框架）。"""
    need = compression_priority(view)
    risk = refresh_risk(view, push_count)

    # 1) 会刷新且可能致死 —— 直接否决
    if risk["fatal"]:
        return -10.0

    cur = view.compression(True)
    after = estimate_compression_after(view, push_count, use_refresh_comp)

    # 2) 生存需求最高时，只要不致死就是好操作
    if need >= 1.0:
        return 6.0 if risk["refreshes"] else 4.0

    # 3) 压缩收益：密度提升
    gain = (after - cur) * 30.0

    # 4) 已经很压缩了就别急着推（除非卡组快空、要滚动刷新）
    if cur > 0.35 and view.my_deck_count > 12:
        gain -= 2.0

    # 5) 费用代价
    gain -= cost * 0.5

    # 6) 阶段修正：前期积极建立第一次压缩，后期若对手血线危险则少推
    if view.turn <= 4:
        gain += 1.0
    if view.opp_level >= 3 and view.opp_clock_count >= 5:
        gain -= 1.0      # 自己要斩杀了，别破坏已有压缩

    return gain + need * 2.0


def should_push(view: GameView, push_count: int = 1, cost: int = 0,
                threshold: float = 0.5, use_refresh_comp: bool = False) -> bool:
    return push_value(view, push_count, cost, use_refresh_comp) > threshold


def describe(view: GameView) -> str:
    """一行文字摘要，给日志和 LLM 用。"""
    cur = view.compression(True)
    return ("压缩 %.1f%%（卡组 %d 张含 %d 潮）｜需求 %.2f｜推 1 张后预期 %.1f%%"
            % (100 * cur, view.my_deck_count, view.deck_climaxes(True),
               compression_priority(view),
               100 * estimate_compression_after(view, 1)))


# ---------------------------------------------------------------- 集中（Brainstorm）
def brainstorm_climax_prob(view: GameView, n_cards: int) -> float:
    """集中翻 `n_cards` 张，**至少翻到 1 张 CX** 的概率（无放回 = 超几何）。

    只用卡组当前的 CX 占比（压缩率）与卡组张数，所以是"用压缩率算"的期望基础。
    """
    try:
        total = int(view.my_deck_count)
        cx = int(view.deck_climaxes(True))
        n = int(n_cards)
    except Exception:
        return 0.0
    if total <= 0 or n <= 0 or cx <= 0:
        return 0.0
    n = min(n, total)
    p_none = 1.0
    for i in range(n):
        left = total - i
        if left <= 0:
            break
        p_none *= max(0.0, (total - cx - i) / float(left))
    return max(0.0, min(1.0, 1.0 - p_none))


def brainstorm_expected(view: GameView, n_cards: int,
                        value_if_cx: float, value_if_no_cx: float,
                        cost: float = 0.0) -> float:
    """集中的期望收益 = P(有 CX) × value_if_cx + P(无 CX) × value_if_no_cx − cost。

    `value_if_cx` / `value_if_no_cx` 是两个分支（引擎里的 A / B）各自的收益，
    口径与 `push_value` 一致（正数才值得做）。
    """
    p = brainstorm_climax_prob(view, n_cards)
    return p * float(value_if_cx) + (1.0 - p) * float(value_if_no_cx) - float(cost)
