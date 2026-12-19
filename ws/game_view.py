# -*- coding: utf-8 -*-
"""AI 决策用的只读局面快照（GameView）。

对应《基础策略》的核心要求：

    AI 的每个决策函数只接收只读的游戏状态快照，输出候选动作；
    规则引擎负责合法性校验和执行。

**只读是怎么保证的**（不是靠自觉）：

- 本类只有查询接口，没有任何 play / move / pay / draw / 赋值 方法；
- 结构性数据一律返回 **tuple 或数字**——AI 拿不到可变容器就写不回去。
  `view.my_stage[0] = x` 会直接抛 TypeError，而不是"约定不要这么写"；
- 需要"假设性试探"的算法（如换位优化）在本类上做**纯计算**，不碰真实状态。

**例外**：卡牌实例（CardInstance）本身仍是原对象——判定器必须读它的
abilities / power / state。AI 只读其属性；任何结构性改动（移动、增减、
横置、付费）都要经过引擎。这条边界由 `tools/check_ai_readonly.py` 静态检查。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .game import ALL_STAGE, BACK_STAGE, CENTER_STAGE, CardInstance, Game, PlayerState


class GameView:
    """某一时刻局面的只读快照。构造一次即固定，不随游戏推进变化。"""

    __slots__ = ("_g", "_me", "_opp", "_cache")

    def __init__(self, game: Game, player: PlayerState):
        self._g = game
        self._me = player
        self._opp = game.other(player)
        self._cache: Dict[str, Any] = {}

    # ================================================================ 基本
    @property
    def turn(self) -> int:
        return int(getattr(self._g, "turn_count", 0) or 0)

    @property
    def phase(self) -> str:
        return str(getattr(self._g, "phase", "") or "")

    @property
    def is_first_turn(self) -> bool:
        return self.turn == 1

    @property
    def is_first_player(self) -> bool:
        try:
            return self._g.players[self._g.first_player] is self._me
        except Exception:
            return False

    @property
    def is_my_turn(self) -> bool:
        """现在是不是我的回合（供「先手第一回合」这类判断）。"""
        try:
            return self._g.turn_player is self._me
        except Exception:
            return False

    @property
    def me_name(self) -> str:
        return getattr(self._me, "name", "?")

    @property
    def opp_name(self) -> str:
        return getattr(self._opp, "name", "?") if self._opp is not None else "?"

    @property
    def game_over(self) -> bool:
        try:
            return bool(self._g.game_over())
        except Exception:
            return False

    # ================================================================ 通用取数
    def _side(self, mine: bool) -> Optional[PlayerState]:
        return self._me if mine else self._opp

    def level_of(self, mine: bool = True) -> int:
        p = self._side(mine)
        return int(getattr(p, "level_number", 0) or 0) if p is not None else 0

    def hand_of(self, mine: bool = True) -> Tuple[CardInstance, ...]:
        p = self._side(mine)
        return tuple(getattr(p, "hand", ()) or ()) if p is not None else ()

    def stage_of(self, mine: bool = True) -> Tuple[Optional[CardInstance], ...]:
        """按 ALL_STAGE 顺序返回 5 个位置（前排 C0/C1/C2 + 后排 B0/B1）；空位是 None。"""
        p = self._side(mine)
        if p is None:
            return (None,) * len(ALL_STAGE)
        st = getattr(p, "stage", None) or {}
        return tuple(st.get(pos) for pos in ALL_STAGE)

    def chars_of(self, mine: bool = True) -> Tuple[CardInstance, ...]:
        return tuple(c for c in self.stage_of(mine) if c is not None)

    def front_of(self, mine: bool = True) -> Tuple[CardInstance, ...]:
        p = self._side(mine)
        if p is None:
            return ()
        st = getattr(p, "stage", None) or {}
        return tuple(st.get(pos) for pos in CENTER_STAGE if st.get(pos) is not None)

    def back_of(self, mine: bool = True) -> Tuple[CardInstance, ...]:
        p = self._side(mine)
        if p is None:
            return ()
        st = getattr(p, "stage", None) or {}
        return tuple(st.get(pos) for pos in BACK_STAGE if st.get(pos) is not None)

    def count_of(self, zone: str, mine: bool = True) -> int:
        """zone: hand / stage / stock / clock / level / climax_area /
        waiting_room / memory / deck"""
        p = self._side(mine)
        if p is None:
            return 0
        if zone == "stage":
            return len(self.chars_of(mine))
        return len(getattr(p, zone, ()) or ())

    def cards_of(self, zone: str, mine: bool = True) -> Tuple[CardInstance, ...]:
        p = self._side(mine)
        if p is None:
            return ()
        if zone == "stage":
            return self.chars_of(mine)
        return tuple(getattr(p, zone, ()) or ())

    # ================================================================ 我方
    @property
    def my_level(self) -> int:
        return self.level_of(True)

    @property
    def my_hand(self) -> Tuple[CardInstance, ...]:
        return self.hand_of(True)

    @property
    def my_hand_count(self) -> int:
        return len(self.my_hand)

    @property
    def my_stage(self) -> Tuple[Optional[CardInstance], ...]:
        return self.stage_of(True)

    @property
    def my_chars(self) -> Tuple[CardInstance, ...]:
        return self.chars_of(True)

    @property
    def my_front(self) -> Tuple[CardInstance, ...]:
        return self.front_of(True)

    @property
    def my_back(self) -> Tuple[CardInstance, ...]:
        return self.back_of(True)

    @property
    def my_stage_count(self) -> int:
        return len(self.my_chars)

    @property
    def my_stock_count(self) -> int:
        return self.count_of("stock", True)

    @property
    def my_clock_count(self) -> int:
        return self.count_of("clock", True)

    @property
    def my_deck_count(self) -> int:
        return self.count_of("deck", True)

    @property
    def my_waiting_count(self) -> int:
        return self.count_of("waiting_room", True)

    @property
    def my_climax_area(self) -> Tuple[CardInstance, ...]:
        return self.cards_of("climax_area", True)

    # ================================================================ 对方
    @property
    def opp_level(self) -> int:
        return self.level_of(False)

    @property
    def opp_hand(self) -> Tuple[CardInstance, ...]:
        return self.hand_of(False)

    @property
    def opp_hand_count(self) -> int:
        return len(self.opp_hand)

    @property
    def opp_stage(self) -> Tuple[Optional[CardInstance], ...]:
        return self.stage_of(False)

    @property
    def opp_chars(self) -> Tuple[CardInstance, ...]:
        return self.chars_of(False)

    @property
    def opp_front(self) -> Tuple[CardInstance, ...]:
        return self.front_of(False)

    @property
    def opp_back(self) -> Tuple[CardInstance, ...]:
        return self.back_of(False)

    @property
    def opp_stock_count(self) -> int:
        return self.count_of("stock", False)

    @property
    def opp_clock_count(self) -> int:
        return self.count_of("clock", False)

    @property
    def opp_deck_count(self) -> int:
        return self.count_of("deck", False)

    # ================================================================ 位置查询
    def stage_at(self, pos: int, mine: bool = True) -> Optional[CardInstance]:
        p = self._side(mine)
        if p is None:
            return None
        return (getattr(p, "stage", None) or {}).get(pos)

    def facing(self, pos: int) -> Optional[CardInstance]:
        """我方 pos 位置正对的敌方角色。"""
        return self.stage_at(pos, mine=False)

    def pos_of(self, ci: CardInstance, mine: bool = True) -> int:
        p = self._side(mine)
        if p is None:
            return -1
        for pos in ALL_STAGE:
            if (getattr(p, "stage", None) or {}).get(pos) is ci:
                return pos
        return -1

    def is_mine(self, ci: CardInstance) -> bool:
        return getattr(ci, "owner", None) is self._me

    def is_standing(self, ci: Optional[CardInstance]) -> bool:
        return ci is not None and getattr(ci, "state", "") == "stand"

    # ================================================================ 数值查询
    def power_of(self, ci: Optional[CardInstance]) -> int:
        """当前有效力量（含增减益）。

        注意：CardInstance.power 属性本身就已经是
        `card.power + power_bonus + cont_power + power_opp_bonus`（ws/game.py），
        这里**不能再加一次 power_bonus**。早先版本加了，导致所有读 power_of
        的地方拿到的力量都偏高一个 power_bonus（实测出牌评分因此被带偏）。
        """
        if ci is None:
            return 0
        return int(getattr(ci, "power", 0) or 0)

    def soul_of(self, ci: Optional[CardInstance]) -> int:
        """当前灵魂值（含增减益）。同理不再重复计 soul_bonus。"""
        if ci is None:
            return 0
        return int(getattr(ci, "soul", 0) or 0)

    def has_color(self, color: str, mine: bool = True) -> bool:
        p = self._side(mine)
        try:
            return bool(p.has_color(color)) if p is not None else False
        except Exception:
            return False

    def can_play(self, card, mine: bool = True) -> bool:
        p = self._side(mine)
        try:
            return bool(p.can_play_card(card)) if p is not None else False
        except Exception:
            return False

    def stock_cost_ok(self, amount: int, mine: bool = True) -> bool:
        return self.count_of("stock", mine) >= int(amount or 0)

    # ================================================================ 聚合指标
    def deck_climaxes(self, mine: bool = True) -> int:
        """卡组里还剩几张高潮（算一次缓存一份）。"""
        key = "deck_climax_me" if mine else "deck_climax_opp"
        if key not in self._cache:
            n = 0
            for ci in self.cards_of("deck", mine):
                if getattr(getattr(ci, "card", None), "is_climax", False):
                    n += 1
            self._cache[key] = n
        return self._cache[key]

    def compression(self, mine: bool = True) -> float:
        """当前压缩率 = 卡组里高潮卡密度（初始 8/50 = 0.16）。"""
        total = self.count_of("deck", mine)
        if total <= 0:
            return 0.0
        return self.deck_climaxes(mine) / float(total)

    # ---- AI_EVALUATION.md §4.8 待补特征（原先这 7 项全标 ❌「未接进决策」）--------
    # 都是「现成读得到、只是没人算」的量；先做成 `GameView` 的属性，再由决策侧按开关取用。
    def _climax_n(self, zone: str, mine: bool = True) -> int:
        n = 0
        for ci in self.cards_of(zone, mine):
            if getattr(getattr(ci, "card", None), "is_climax", False):
                n += 1
        return n

    def stock_compression(self, mine: bool = True) -> int:
        """费用区压缩贡献 = stock 里「#非高潮 − #高潮」（躺在费用区里的潮等于废牌）。"""
        total = self.count_of("stock", mine)
        return (total - self._climax_n("stock", mine)) - self._climax_n("stock", mine)

    def refresh_compression(self, mine: bool = True) -> float:
        """洗牌后预期压缩率 ≈ 休息室高潮 / 休息室总数（刷新会把这些洗回卡组）。"""
        total = self.count_of("waiting_room", mine)
        if total <= 0:
            return 0.0
        return self._climax_n("waiting_room", mine) / float(total)

    def climax_area_count(self, mine: bool = True) -> int:
        """高潮区潮数（这些**不参与洗牌** ⇒ 牌库密度更干净）。"""
        return self.count_of("climax_area", mine)

    def clock_climaxes(self, mine: bool = True) -> int:
        """时钟区的潮数（升级隐患：压在时钟区的潮永远回不来）。"""
        return self._climax_n("clock", mine)

    def deck_nonclimax(self, mine: bool = True) -> int:
        """牌库非高潮数（还剩多少张「有效牌」）。"""
        return max(0, self.count_of("deck", mine) - self.deck_climaxes(mine))

    def cancel_prob(self, damage: int, mine: bool = True) -> float:
        """受到 n 点伤害时被取消的概率 ≈ 1 − (1−p)^n，p 用**对手**卡组的潮密度估计。"""
        d = int(damage or 0)
        if d <= 0:
            return 0.0
        try:
            p = float(self.compression(not mine))
        except Exception:
            p = 0.16
        p = min(0.9, max(0.0, p))
        return 1.0 - (1.0 - p) ** d

    def total_power(self, mine: bool = True) -> int:
        return sum(self.power_of(c) for c in self.chars_of(mine))

    def damage_weight(self) -> float:
        """伤害的权重：对手越接近败北，伤害越值钱（《基础策略》四）。"""
        lv, ck = self.opp_level, self.opp_clock_count
        if lv >= 3 and ck >= 5:
            return 3.0
        if lv >= 3:
            return 2.0
        if lv == 2:
            return 1.2
        return 1.0

    def refresh_risk(self, push_count: int = 1) -> bool:
        """推牌这么多张之后会不会触发刷新，且在血线危险时可能致死。"""
        left = self.my_deck_count - int(push_count or 0)
        if left > 0:
            return False
        return self.my_level >= 3 and self.my_clock_count >= 5

    # ================================================================ 输出
    def brief(self) -> Dict[str, Any]:
        """给日志 / LLM 看的局面摘要。"""
        return {
            "turn": self.turn, "phase": self.phase,
            "me": {"lv": self.my_level, "clock": self.my_clock_count,
                   "stock": self.my_stock_count, "hand": self.my_hand_count,
                   "stage": self.my_stage_count, "deck": self.my_deck_count,
                   "compression": round(self.compression(True), 3)},
            "opp": {"lv": self.opp_level, "clock": self.opp_clock_count,
                    "stock": self.opp_stock_count, "hand": self.opp_hand_count,
                    "stage": len(self.opp_chars), "deck": self.opp_deck_count,
                    "compression": round(self.compression(False), 3)},
            "damage_weight": self.damage_weight(),
        }

    def __repr__(self):
        return ("<GameView turn=%d %s lv%d/ck%d/st%d vs %s lv%d/ck%d/st%d>"
                % (self.turn, self.me_name, self.my_level, self.my_clock_count,
                   self.my_stage_count, self.opp_name, self.opp_level,
                   self.opp_clock_count, len(self.opp_chars)))
