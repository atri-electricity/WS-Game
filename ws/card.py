# -*- coding: utf-8 -*-
"""Card model for Weiss Schwarz (WS) engine."""
from __future__ import annotations
from typing import List, Optional

# Card types
TYPE_CHARACTER = "character"
TYPE_EVENT = "event"
TYPE_CLIMAX = "climax"

# Colors
COLOR_YELLOW = "Y"
COLOR_GREEN = "G"
COLOR_RED = "R"
COLOR_BLUE = "B"
COLOR_NONE = ""

# Trigger icons
TRIGGER_NONE = ""
TRIGGER_SOUL = "soul"
TRIGGER_RETURN = "return"
TRIGGER_POOL = "pool"
TRIGGER_COMEBACK = "comeback"
TRIGGER_DRAW = "draw"
TRIGGER_SHOT = "shot"
TRIGGER_TREASURE = "treasure"
TRIGGER_GATE = "gate"
TRIGGER_STANDBY = "standby"
TRIGGER_CHOICE = "choice"

TRIGGER_MAP = {
    "Soul": TRIGGER_SOUL,
    "Return": TRIGGER_RETURN,
    "Pool": TRIGGER_POOL,
    "Comeback": TRIGGER_COMEBACK,
    "Draw": TRIGGER_DRAW,
    "Shot": TRIGGER_SHOT,
    "Treasure": TRIGGER_TREASURE,
    "Gate": TRIGGER_GATE,
    "Standby": TRIGGER_STANDBY,
    "Choice": TRIGGER_CHOICE,
    # aliases used by CyberWS macros
    "Stock": TRIGGER_POOL,
    "Bag": TRIGGER_POOL,
    "Bar": TRIGGER_TREASURE,
    "Door": TRIGGER_COMEBACK,
    "Book": TRIGGER_COMEBACK,
    "Wind": TRIGGER_RETURN,
    "DoubleSoul": TRIGGER_SOUL,
}


class Ability:
    """A parsed ability: kind, trigger/cost/body as step trees."""

    def __init__(self, kind: str, trigger: str = ""):
        self.kind = kind            # 'auto' | 'act' | 'cont' | 'effect'
        self.trigger = trigger      # e.g. OnPlay, OnAttack, Encore, Assist, StartMainPhase...
        self.cost: List[Step] = []  # cost steps (PayCost etc.)
        self.body: List[Step] = []  # effect steps
        self.requirement: Optional[Step] = None
        self.text = ""
        self.tags: List[str] = []
        self.memory_only = False    # 'InMemory' marker: fires only from the memory zone
        self.times_per_turn = 1     # 「1ターンにつきN回まで発動する」：每回合最多触发 N 次
        self.tpt_mode = "trigger"   # 'trigger'=文本限制（触发了没使用也算次数）；
                                    # 'use'=「ターンN」官方标记（只算真正使用的次数，
                                    # 触发但玩家不发动不占次数，下次触发仍可试）
        self.unlimited = False      # 卡面**没有**次数限制（既无「ターンN」标记也无
                                    # 「この能力は1ターンにつきN回まで発動する」文本）
                                    # ⇒ 满足条件即可无限触发。解析期由 parse_jp_ability
                                    # 依"能力段文本"判定；默认 False＝保守保持每回合 1 次
        self.condition_args: Optional[List[str]] = None
        # 条件性【起】（如「あなたのレベルが1以上なら、このカードは次の能力を
        # 得る『【起】…』」提升而来）：使用前需满足的条件（_eval 条件参数，
        # 与 cont If 同语义），不满足则无法使用该起能力

    def __repr__(self):
        return f"<Ability {self.kind}:{self.trigger}>"


class Step:
    """One node in the effect command tree."""

    def __init__(self, op: str, args: Optional[list] = None, children: Optional[List["Step"]] = None):
        self.op = op
        self.args = args if args is not None else []
        self.children = children if children is not None else []

    def __repr__(self):
        return f"<Step {self.op} {self.args}>"


class Card:
    """Full card definition (static data)."""

    def __init__(self):
        self.card_id = ""
        self.name = ""
        self.color = COLOR_NONE
        self.card_type = TYPE_CHARACTER
        self.level = 0
        self.cost = 0
        self.power = 0
        self.soul = 1              # default soul is 1 icon
        self.traits: List[str] = []
        self.triggers: List[str] = []   # trigger icons (normalized)
        self.trigger_icons: List[str] = []   # raw trigger names ('Soul'/'DoubleSoul'/...)
        self.combo = ""             # combo climax name
        self.abilities: List[Ability] = []
        self.text = ""
        self.tags: List[str] = []
        self.completeness = ""      # 解析完备性标注：空=完整；否则为「部分实现」原因（；分隔）
        self.image = ""
        # 官方罕贵度代码（ws-tcg.com searchJson 的 rare 字段，如 RR/SR/SP/SSP/CC…；
        # EN/CN 卡无此字段，为空字符串）
        self.rare = ""
        self.requirement = None     # e.g. "Compare MyLevel 3 OrMore"
        # backup: (power_gain, min_level, cost_steps)
        self.backup = None
        # deck limit: 同名上限，恒为默认 4（本地数据 DeckLimit 信息不处理，
        # 官方同名限制以禁限表为准，由 DeckEditor._same_card_limit 统一判定）
        self.deck_limit = 4
        # early play requirement (from *EarlyPlay macros)
        self.early_play = None
        self.is_quick = False       # Quick keyword
        self.activation_requirement = None
        self.aliases: List[str] = []   # alternate names (e.g. English name when
                                       # the CN overlay replaced the display name)

    @property
    def is_character(self):
        return self.card_type == TYPE_CHARACTER

    @property
    def is_event(self):
        return self.card_type == TYPE_EVENT

    @property
    def is_climax(self):
        return self.card_type == TYPE_CLIMAX

    def clone(self) -> "Card":
        """Deep-enough copy for deck instances (shared static data is fine)."""
        return self

    def summary(self) -> str:
        parts = [f"{self.name} ({self.card_id})"]
        if self.is_character:
            parts.append(f"L{self.level} C{self.cost} P{self.power} S{self.soul}")
        elif self.is_event:
            parts.append(f"L{self.level} C{self.cost}")
        if self.traits:
            parts.append("《" + "/".join(self.traits) + "》")
        if self.triggers:
            parts.append("触发:" + ",".join(self.triggers))
        if self.combo:
            parts.append(f"连携[{self.combo}]")
        return " ".join(parts)

    def short(self) -> str:
        return f"{self.name}[{self.card_id}]"

    def __repr__(self):
        return f"<Card {self.card_id} {self.name}>"
