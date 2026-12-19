# -*- coding: utf-8 -*-
"""Game engine: state, zones, rule actions for Weiss Schwarz."""
from __future__ import annotations
import random
import re
from typing import Dict, List, Optional

from .card import Card, TYPE_CHARACTER, TYPE_EVENT, TYPE_CLIMAX

# stage position ids
C0, C1, C2 = 0, 1, 2   # center (front) left/mid/right
B0, B1 = 3, 4          # back left/right
CENTER_STAGE = (C0, C1, C2)
BACK_STAGE = (B0, B1)
ALL_STAGE = (C0, C1, C2, B0, B1)

# facing relations: my center position -> opponent center position
# Same-index facing: as rendered on screen, my left slot faces opponent's left slot.
FACING = {C0: C0, C1: C1, C2: C2}

# back stage "in front of" relations
BACKSTAGE_FRONT = {B0: (C0, C1), B1: (C1, C2)}


def effective_card_level(card) -> int:
    """卡定义口径的有效等级：クライマックスは 0 级扱い（规则注记）。

    卡池数据里 CX 的 level 本就为 0（全池 1928/1928 实测），此处显式兜底，
    供磨入 / 翻出 / 公开 / 等级比较等场景共用，避免各处手写写法漂移。
    """
    if getattr(card, "is_climax", False):
        return 0
    return getattr(card, "level", 0) or 0


# [P10] Card 专有属性（CardInstance 上不存在）——开发期属性层级守卫用
_CARD_ONLY_GUARD = frozenset((
    "aliases", "is_event", "is_climax", "is_character", "traits", "triggers",
    "name", "level", "power", "soul", "cost", "card_type", "color", "text",
    "backup", "abilities", "rare", "combo", "card_id", "image",
))


class CardInstance:
    """A card in play with runtime state."""

    def __getattr__(self, name):
        """[P10] 开发期守卫：捕获"对 CardInstance 直接取 Card 专有属性"的遗漏。

        默认**静默**（只抛标准 AttributeError ⇒ 行为与原先完全一致）；
        `WS_ATTR_GUARD=1` 时打印告警，供行为探针（`_probe_cond_smoke.py`）定位。
        """
        if name in _CARD_ONLY_GUARD:
            try:
                import os as _os
                if _os.environ.get("WS_ATTR_GUARD"):
                    print("[attr-guard] CardInstance.%s 缺失（应写 .card.%s）" % (name, name))
            except Exception:
                pass
        raise AttributeError(name)

    def __init__(self, card: Card, owner: "PlayerState"):
        self.card = card
        self.owner = owner
        self.zone = "deck"
        self._state = "stand"         # stand | rest | reverse（property 化：setter 见下）
        self.power_bonus = 0          # until end of turn
        self.soul_bonus = 0           # until end of turn
        self.level_bonus = 0          # 効果による「そのターン中」のレベル修正
        # [NIK-101] cont（常驻/每轮重算）的等级修正独立字段：与效果型临时值共用
        #   level_bonus 时，结算末尾的 refresh_continuous 会把效果 +1 冲掉
        #   （DCT/S86-006『登场选1张，等级+1』实机无效的根因）。
        self.cont_level = 0
        # 「次の相手のターンの終わりまで」跨回数値加成（_opp_bonus_ttl=2 回合切换递减）
        self.power_opp_bonus = 0
        self.soul_opp_bonus = 0
        self.level_opp_bonus = 0
        self._opp_bonus_ttl = 0
        self.cost_bonus = 0
        self.cont_power = 0           # continuous-ability bonus
        self.cont_soul = 0
        self._markers: List[CardInstance] = _MarkerList(self)
        self.attacked = False         # attacked this turn
        self.battle_opponent: Optional[CardInstance] = None
        self.attacking = False
        self.used_this_turn = False   # for act abilities / once-per-turn
        self.played_this_turn = False  # 本回合从手牌登场过（「手札から舞台に置かれたターン中」）
        self.extra_abilities: List = []   # abilities granted by effects
        self.extra_triggers: List[str] = []  # trigger icons granted by effects
        self.extra_colors: List[str] = []    # colors granted by effects (GainColor)
        self.extra_names: List[str] = []     # names granted by effects (GainName)
        self.memory_sent = False
        self.under_card = None        # for standby etc. (not needed)
        self.retired_from: Optional[int] = None  # stage pos when retired this turn
        self.cant_stand = False       # cannot stand during next stand phase
        self.facedown = False         # card placed face-down (e.g. memory exile)

    # 「相手の【スタンド】しているキャラが【レスト】した時」（Ssy/W62-017）：
    # 横置（stand → rest）の遷移を **ここで一元化**して検出する。理由：`ci.state = "rest"` の
    # 代入点が abilities/battle/effects に 45 箇所あり、個別フックは必ず漏れる（広面の計装）。
    # zone == "stage" のみ（マーカー等の横置は対象外）。相手側へ 1 回だけブロードキャストする。
    @property
    def state(self) -> str:
        return self._state

    @state.setter
    def state(self, value: str) -> None:
        old = getattr(self, "_state", None)
        self._state = value
        if value == "rest" and old != "rest" and getattr(self, "zone", "") == "stage":
            self._fire_opp_char_rested()

    # [AUD1-B] `markers` 同样做**广面计装**（理由同上方 `state`：代入点散落、逐个挂钩必漏）：
    #   全池有 7 处把 markers **整体重新赋值**（清空/剔除/克隆），一旦换成普通 list，
    #   之后 `append` 就不再广播 `OnMarkerPlaced`/`OnAnyMarkerPlaced`。用 property setter
    #   保证任何赋值之后仍是 `_MarkerList`（真值存在 `_markers`）。
    @property
    def markers(self) -> List["CardInstance"]:
        return self._markers

    @markers.setter
    def markers(self, value) -> None:
        self._markers = _MarkerList(self, value or [])

    def _fire_opp_char_rested(self) -> None:
        """「相手のスタンドしているキャラがレストした時」を相手側へ 1 回ブロードキャストする。

        粒度：即時（既存の OnClockFromHand＝費用処ブロードキャストと同粒度）。
        重入：ブロードキャスト中に発生した別の横置は入れ子にしない（_rest_evt_busy）。
        """
        owner = getattr(self, "owner", None)
        g = getattr(owner, "game", None) if owner is not None else None
        if g is None or getattr(g, "_rest_evt_busy", False) or g.game_over():
            return
        try:
            from .abilities import trigger_auto
        except Exception:
            return
        g._rest_evt_busy = True
        try:
            ctrl = (getattr(g, "controller_p2", None) if g.other(owner) is g.players[1]
                    else getattr(g, "controller_p1", None))
            trigger_auto(g, g.other(owner), "OnOppCharRested", source=self, controller=ctrl)
        except Exception:
            pass
        finally:
            g._rest_evt_busy = False

    @property
    def name(self) -> str:
        return self.card.name

    @property
    def card_id(self) -> str:
        return self.card.card_id

    @property
    def power(self) -> int:
        # このカードはパワーが増減しない（SFN/S136-062 シュタルク 等：
        # trigger 空 cont 掛 GSE PowerFixed 自身）——免疫一切增減、返卡面基础力
        if any(getattr(ab, "op", None) == "GainSpecialEffect" and "PowerFixed" in (ab.args or [])
               for ab in getattr(self, "extra_abilities", []) or []):
            return self.card.power
        return self.card.power + self.power_bonus + self.cont_power + self.power_opp_bonus

    @property
    def soul(self) -> int:
        return self.card.soul + self.soul_bonus + self.cont_soul + self.soul_opp_bonus

    @property
    def level(self) -> int:
        return (self.card.level + self.level_bonus + self.level_opp_bonus
                + self.cont_level)

    @property
    def cost(self) -> int:
        return self.card.cost + self.cost_bonus

    @property
    def traits(self) -> List[str]:
        return self.card.traits

    @property
    def is_character(self) -> bool:
        return self.card.is_character

    @property
    def is_climax(self) -> bool:
        return self.card.is_climax

    @property
    def effective_level(self) -> int:
        """规则上的有效等级（含 level_bonus 等修正）：クライマックスは 0 级扱い。"""
        return 0 if self.card.is_climax else self.level

    def clone_for_display(self):
        return self

    def __repr__(self):
        return f"<{self.card.card_id} {self.card.name} {self.state}>"


def _level_zone_has_color(player: "PlayerState", color: str) -> bool:
    """等级区是否存在指定颜色的卡（ギルティ型豁免条件求值用）。"""
    return any(ci.card.color == color for ci in getattr(player, "level", []) or [])


def _cond_satisfied_simple(player: "PlayerState", cond: str) -> bool:
    """对 can_play_card 场景的简单条件求值（等级区颜色条件，支持 && / || / Not）。"""
    if not cond:
        return True
    if "||" in cond:
        parts = re.split(r"\s*\|\|\s*", cond)
        return any(_cond_satisfied_simple(player, p.strip()) for p in parts if p.strip())
    if "&&" in cond or "&" in cond:
        parts = re.split(r"\s*&+\s*", cond)
        return all(_cond_satisfied_simple(player, p.strip()) for p in parts if p.strip())
    if cond.startswith("Not "):
        return not _cond_satisfied_simple(player, cond[4:].strip())
    m = re.match(r"^LocationContains level 1 IsColor ([A-Z])$", cond.strip())
    if m:
        return _level_zone_has_color(player, m.group(1))
    return False


def _play_status(player: "PlayerState", steps) -> str:
    """在效果步骤树中判断该卡的打出限制状态：
    返回 "none"（无限制）/ "grant"（色条件豁免生效）/ "blocked"（プレイ不能或豁免条件不满足）。
    支持 IgnoreColorRequirement（豁免）与 CannotPlay（プレイ不能）两种标记（可被 If 包裹）。"""
    found = "none"
    for st in steps:
        if getattr(st, "op", None) == "GainSpecialEffect":
            args = st.args or []
            if "IgnoreColorRequirement" in args:
                return "grant"      # 无条件豁免
            if "CannotPlay" in args:
                return "blocked"    # 无条件プレイ不能
        if getattr(st, "op", None) == "If" and st.children:
            inner = _play_status(player, st.children)
            if inner == "none":
                continue
            if _cond_satisfied_simple(player, " ".join(st.args)):
                return inner        # 条件满足：豁免→grant，不能→blocked
            # 条件不满足：豁免失效 → プレイ不能；プレイ不能条件未触发 → 不限制
            if inner == "grant":
                found = "blocked"
    return found


def _ignore_color_cond_ok(card, cond: str) -> bool:
    """[JP549] `IgnoreColorRequirementTraitOrName` 附带的**条件串**判定。

    条件串形态有限（`HasTrait A|B` / `NameContains X`，可用 `||` 组合），
    用于「己方的该条件角色也能无视颜色条件打出」这类玩家级豁免。
    """
    import re as _re
    if not cond:
        return True
    if "||" in cond:
        return any(_ignore_color_cond_ok(card, p.strip())
                   for p in _re.split(r"\s*\|\|\s*", cond) if p.strip())
    c = cond.strip()
    _c = getattr(card, "card", None) or card
    if c.startswith("HasTrait "):
        want = [x for x in c[len("HasTrait "):].split("|") if x]
        _tr = list(getattr(_c, "traits", None) or [])
        return any(w in _tr for w in want)
    if c.startswith("NameContains "):
        want = _re.sub(r"\s+", "", c[len("NameContains "):])
        nm = _re.sub(r"\s+", "", (getattr(_c, "name", "") or ""))
        return bool(want) and want in nm
    return False


def _card_play_status(player: "PlayerState", card) -> str:
    """该卡自身【永】打出限制的最终状态（ギルティ 046 / クエンシー 079 型）。
    card 可为 CardInstance（含运行时授予的 extra_abilities）或 Card（静态 cont 能力）。"""
    if card is None:
        return "none"
    inst = getattr(card, "card", None)     # CardInstance → 静态 Card
    base = inst if inst is not None else card
    if inst is not None:
        s = _play_status(player, getattr(card, "extra_abilities", []) or [])
        if s != "none":
            return s
    for ab in getattr(base, "abilities", []) or []:
        if ab.kind == "cont":
            s = _play_status(player, getattr(ab, "body", []) or [])
            if s != "none":
                return s
    # [JP523] **玩家级**豁免（`OS08/R08-033`：授予『【永】あなたのイベントは、色条件を
    #   満たさずに手札からプレイできる。』）—— 这类标记不能在**被授予的卡**上找（它管的是
    #   **该玩家手牌的任一事件**）⇒ 而是看该玩家**舞台上**有没有带
    #   `IgnoreColorRequirementAllEvents` 的卡。仅对**事件卡**生效。
    if getattr(base, "card_type", None) == "event":
        p = player
        for _p in (0, 1, 2, 3, 4):
            _ci = getattr(p, "stage", {}).get(_p) if hasattr(getattr(p, "stage", None), "get") else None
            if _ci is None:
                continue
            for _e in (getattr(_ci, "extra_abilities", None) or []):
                if getattr(_e, "op", None) == "GainSpecialEffect" \
                        and "IgnoreColorRequirementAllEvents" in (getattr(_e, "args", None) or []):
                    return "grant"
            for _ab in (getattr(getattr(_ci, "card", None), "abilities", None) or []):
                if getattr(_ab, "kind", None) != "cont":
                    continue
                for _s in (getattr(_ab, "body", None) or []):
                    def _scan(st):
                        for _x in (st or []):
                            if getattr(_x, "op", None) == "GainSpecialEffect" \
                                    and "IgnoreColorRequirementAllEvents" in (getattr(_x, "args", None) or []):
                                return True
                            if _scan(getattr(_x, "children", None)):
                                return True
                        return False
                    if _scan([_s]):
                        return "grant"
    # [JP549] **玩家级**豁免（另一形态）：『あなたの《X》のキャラとクライマックスは、色条件を
    #   満たさずに手札からプレイできる』／『あなたの、カード名に「A」か「B」か「C」を含むキャラと、
    #   クライマックスは…』（`PJS/S91-017`、`ISC/S110-064` 等）。
    #   ⚠ 原先这些模板只产出**裸** `IgnoreColorRequirement` ⇒ 只能豁免**它自己**，
    #     而卡面的受益方是「己方的**该条件角色** ＋ **全部高潮**」⇒ 需玩家级扫描。
    #   条件串存在标记的 args[1]（如 `HasTrait X` / `NameContains A || NameContains B`）。
    if getattr(base, "card_type", None) in ("character", "climax"):
        for _p in (0, 1, 2, 3, 4):
            _ci = getattr(player, "stage", {}).get(_p) \
                if hasattr(getattr(player, "stage", None), "get") else None
            if _ci is None:
                continue
            _conds = []
            for _e in (getattr(_ci, "extra_abilities", None) or []):
                if getattr(_e, "op", None) == "GainSpecialEffect":
                    _a = list(getattr(_e, "args", None) or [])
                    if _a and _a[0] == "IgnoreColorRequirementTraitOrName":
                        _conds.append(" ".join(str(x) for x in _a[1:]).strip())
            for _ab in (getattr(getattr(_ci, "card", None), "abilities", None) or []):
                if getattr(_ab, "kind", None) != "cont":
                    continue
                for _s in (getattr(_ab, "body", None) or []):
                    def _scan2(st):
                        for _x in (st or []):
                            if getattr(_x, "op", None) == "GainSpecialEffect":
                                _a = list(getattr(_x, "args", None) or [])
                                if _a and _a[0] == "IgnoreColorRequirementTraitOrName":
                                    yield " ".join(str(x) for x in _a[1:]).strip()
                            for _g in _scan2(getattr(_x, "children", None)):
                                yield _g
                    for _g in _scan2([_s]):
                        _conds.append(_g)
            for _c in _conds:
                if not _c:
                    return "grant"
                # 高潮卡：池里有该标记即生效（卡面对**全部**高潮）。
                if getattr(base, "card_type", None) == "climax":
                    return "grant"
                # 角色卡：以标记里的条件串**显式**判定该卡自身。
                #   ⚠ 不能用 `_cond_satisfied_simple`——它只认「等级区颜色」类条件。
                if _ignore_color_cond_ok(base, _c):
                    return "grant"
    return "none"

class _DeckList(list):
    """牌组容器：任何 pop 使牌组归零时立即触发刷新（用户规则：任意时刻归零即刷新）。
    刚被取出的卡尚在调用方手中（未入控室）→ 天然不参与洗回；集中翻出卡在
    resolution 区同样豁免。do_refresh 进行中以 _deck_refreshing 防重入。"""
    __slots__ = ("_owner",)

    def __init__(self, owner, items=()):
        super().__init__(items)
        self._owner = owner

    def pop(self, index=-1):
        ci = list.pop(self, index)
        owner = self._owner
        g = getattr(owner, "game", None)
        if g is not None:
            try:
                g._refresh_if_deck_zero(owner)
            except Exception:
                pass
        return ci


class _MarkerList(list):
    """[AUD1] 「マーカー置場に置かれた」を検知してイベントを撃つ list 子类。

    全 52 处の `ci.markers.append(...)` を書き換えずに済ませるための中心挂点。

    * `OnMarkerPlaced`      —— 「このカードの下にマーカーが置かれた時」（主体＝置かれた先の卡）
    * `OnAnyMarkerPlaced`   —— 「あなたのカードがマーカー置場以外から…置かれた時」（観測型）

    `CardInstance.owner` → `PlayerState.game`（Game.__init__ で設定済み）経由で game を解決する。
    """

    def __init__(self, host=None, items=()):
        super().__init__(items)
        self._host = host

    def append(self, item):
        super().append(item)
        _notify_marker_placed(self._host, item)

    def extend(self, items):
        for _it in items:
            self.append(_it)


def _fire_zone_event(g, player, key: str, ci) -> None:
    """[AUD1] 区域移动事件广播（source=移动的那张卡；失败一律吞掉）。

    放在 `Game.move_to` 这一**唯一**分区移动入口上 ⇒ 抽牌阶段/效果移动/费用送控 全路径覆盖。
    """
    try:
        from .abilities import trigger_auto as _ta
        ctrl = (g.controller_p2 if player is g.players[1]
                else getattr(g, "controller_p1", None))
        _ta(g, player, key, source=ci, controller=ctrl)
    except Exception:
        pass


def _notify_marker_placed(host, marker) -> None:
    """[AUD1] 标记放置事件广播（失败一律吞掉：事件不得影响对局推进）。"""
    try:
        if host is None:
            return
        owner = getattr(host, "owner", None)
        g = getattr(owner, "game", None)
        if g is None:
            return
        from .abilities import trigger_auto as _ta
        ctrl = (g.controller_p2 if owner is g.players[1]
                else getattr(g, "controller_p1", None))
        extra = {"target": host, "marker": marker}
        _ta(g, owner, "OnMarkerPlaced", source=host, controller=ctrl, extra=extra)
        _ta(g, owner, "OnAnyMarkerPlaced", source=None, controller=ctrl, extra=extra)
    except Exception:
        pass


class PlayerState:
    def __init__(self, name: str, deck_cards: List[Card]):
        self.name = name
        self.deck: "_DeckList" = _DeckList(self)
        self.hand: List[CardInstance] = []
        self.stage: Dict[int, Optional[CardInstance]] = {p: None for p in ALL_STAGE}
        self.clock: List[CardInstance] = []
        self.stock: List[CardInstance] = []
        self.waiting_room: List[CardInstance] = []
        self.memory: List[CardInstance] = []
        self.level: List[CardInstance] = []
        self.climax_area: List[CardInstance] = []
        self.max_hand_size = 7        # 手牌上限（IncreaseMaxHandSize 可改变）
        self.refresh_points = 0
        self.alive = True
        self.is_ai = False
        self.opponent: Optional[PlayerState] = None
        self.game: Optional["Game"] = None
        for c in deck_cards:
            ci = CardInstance(c, self)
            self.deck.append(ci)

    @property
    def level_number(self) -> int:
        return len(self.level)

    def standing_center(self) -> List[CardInstance]:
        return [self.stage[p] for p in CENTER_STAGE if self.stage[p] is not None and self.stage[p].state == "stand"]

    def center_chars(self) -> List[CardInstance]:
        return [self.stage[p] for p in CENTER_STAGE if self.stage[p] is not None]

    def back_chars(self) -> List[CardInstance]:
        return [self.stage[p] for p in BACK_STAGE if self.stage[p] is not None]

    def all_stage_chars(self) -> List[CardInstance]:
        return [self.stage[p] for p in ALL_STAGE if self.stage[p] is not None]

    def chars_in_zone(self) -> List[CardInstance]:
        out = []
        for p in ALL_STAGE:
            if self.stage[p] is not None:
                out.append(self.stage[p])
        return out

    def stage_count(self) -> int:
        return sum(1 for p in ALL_STAGE if self.stage[p] is not None)

    def has_color(self, color: str) -> bool:
        """Color check: level zone or clock zone contains a card of this color."""
        for c in self.level:
            if c.card.color == color:
                return True
        for c in self.clock:
            if c.card.color == color:
                return True
        return False

    def can_play_card(self, card) -> bool:
        """Level/color/cost check for playing character/event from hand.
        Accepts a Card or a CardInstance (instance level includes level_bonus
        from effects like 'this card gets -1 level while in your hand')."""
        inst = getattr(card, "card", None)
        base = inst if inst is not None else card
        # 「そのターン中、あなたは「名」を手札からプレイできない」（BAV/W129-038 系）：
        # 必须在**等级/颜色守卫之外**判定 —— 下面 `if lvl > 0 and base.color:` 之内
        # 会漏掉 0 级/无色的被禁卡。标记名两侧去空格比较（与 NameEquals 同约定）。
        _cpn = getattr(self, "_cant_play_named", None)
        if _cpn:
            _cpn_nm = re.sub(r"\s+", "", getattr(base, "name", "") or "")
            if _cpn_nm and _cpn_nm in _cpn:
                return False
        if base.is_climax:
            # 高潮卡：无等级/费用要求，但使用需满足颜色条件（等级区或
            # 时钟区存在同色卡；「プレイ不能/色条件豁免」标记同样生效）
            if not base.color:
                return True
            st = _card_play_status(self, card)
            if st == "blocked":
                return False
            if st == "grant":
                return True
            return self.has_color(base.color)
        lvl = card.level if inst is not None else base.level
        if lvl > self.level_number:
            return False
        if lvl > 0 and base.color:
            st = _card_play_status(self, card)
            if st == "blocked":
                # このカードは…なら/ないなら、手札からプレイできない（プレイ不能/豁免条件不满足）
                return False
            if base.is_event and self._ignore_event_color():
                # あなたのイベントは、色条件を満たさずに手札からプレイできる
                pass
            elif st == "grant":
                # このカードは、色条件を満たさずに手札からプレイできる（ギルティ型自身豁免）
                pass
            elif not self.has_color(base.color):
                return False
        return True

    def _ignore_event_color(self) -> bool:
        """True if a stage character grants IgnoreEventColorRequirement."""
        for ci in self.all_stage_chars():
            for ab in ci.extra_abilities:
                if getattr(ab, "op", None) == "GainSpecialEffect" \
                        and "IgnoreEventColorRequirement" in (ab.args or []):
                    return True
        return False

    def stock_count(self) -> int:
        return len(self.stock)

    def clock_count(self) -> int:
        return len(self.clock)


def _has_damage_from_bottom(ci):
    """ci（含其 extra/cont 段 body 的 Tag 'DamageFromDeckBottom'）造成伤害从牌库底翻卡。"""

    def _scan(steps):
        for st in steps or []:
            if (getattr(st, "op", "") == "Tag"
                    and any(str(a).startswith("DamageFromDeckBottom")
                            for a in (getattr(st, "args", None) or []))):
                return True
            if _scan(list(getattr(st, "children", None) or [])):
                return True
        return False

    for ab in getattr(ci.card, "abilities", None) or []:
        if getattr(ab, "kind", "") == "cont" and _scan(list(getattr(ab, "body", None) or [])):
            return True
    return _scan(list(getattr(ci, "extra_abilities", None) or []))


class Game:
    """Top-level game state and flow control."""

    def __init__(self, p1: PlayerState, p2: PlayerState, first_player: int = 0, rng: Optional[random.Random] = None,
                 log=None):
        self.players = [p1, p2]
        p1.opponent = p2
        p2.opponent = p1
        p1.game = self
        p2.game = self
        self.turn_player = self.players[first_player]
        self.first_player = first_player     # 先手玩家索引（AI 判断第一回合先手/后手）
        self.turn_count = 1
        self.rng = rng if rng is not None else random.Random()
        self.log = log if log is not None else (lambda msg: None)
        self.winner: Optional[PlayerState] = None
        self.attack_count = 0
        self.max_attacks = 3
        self.phase = ""
        self.paused = False   # 对局暂停标志（AI 观察用）
        self.last_damage_canceled = False
        self.damage_seq = 0   # 伤害序列计数器（每次伤害结算 +1，弹窗可区分顺序）
        self.effect_stack_depth = 0
        self.pending_refresh: List[PlayerState] = []
        self.is_first_turn_of_game = True
        self.retired_this_turn: List[CardInstance] = []   # chars retired (to WR) this turn
        # 每回合能力触发计数：key → 已触发次数（默认每能力每回合一次；
        # times_per_turn > 1 的能力如「1ターンにつき2回まで発動」按 N 次计）
        self.abilities_used_this_turn: dict = {}
        self.extra_trigger_pending = False   # TriggerCheck: one more trigger check
        self.extra_trigger_checks = 0        # 额外触发检查次数（「2回行う」= 1，不含基础 1 次）
        # 伤害事件队列（OnDamageTaken「あなたがダメージを受けた時」）：同一条
        # 效果的多段伤害全部结算后统一逐段广播（回合玩家效果优先——受伤害
        # 效果不与多段伤害交错执行），见 flush_damage_taken()
        self.damage_events: List[dict] = []
        self.custom_events: dict = {}        # ScheduleEffect: (player_id, event) -> [step bodies]
        self.block_opp: set = set()          # 本回合对对方的限制（BlockOpponent*）
        self.no_act_target = None             # ApplyEffectToPlayerUntil：下个回合不能使用起能力的玩家
        self.extra_turn_pending = False      # ExtraTurn: 本回合结束后同一玩家再行动
        # 通用处理队列：同时触发的自效果/再演事件（("encore", pl, ci) 或
        # ("trigger", pl, ci, ab, key, trig)），由 battle 层 flush 让玩家自选顺序
        self.event_queue: List[tuple] = []
        self._flush_events = None            # battle 设置的 flush 回调
        self._replacing = False              # 替换登场中（旧角色不触发即时再演）

    # ------------------------------------------------------------------ utils
    # ---- 每回合能力触发计数（abilities_used_this_turn: key → count）----
    def ability_used_count(self, key) -> int:
        return self.abilities_used_this_turn.get(key, 0)

    def use_ability(self, key):
        """登记一次触发（每回合能力次数 +1）。"""
        self.abilities_used_this_turn[key] = self.abilities_used_this_turn.get(key, 0) + 1

    def refund_ability(self, key):
        """归还本回合次数（玩家拒绝发动 RefundTimesPerTurn）→ 可再次触发。"""
        self.abilities_used_this_turn.pop(key, None)

    def other(self, player: PlayerState) -> PlayerState:
        return player.opponent

    def shuffle(self, player: PlayerState):
        self.rng.shuffle(player.deck)

    def shuffle_deck(self, deck):
        """洗一副**牌堆列表**（就地洗、返回同一列表）。

        `effects.py` 的 `OpponentWRCXToDeckShuffle` / `SendAllClockToDeck` 直接传列表进来，
        而 Game 一直没有这个方法 ⇒ 这两条效果链会抛 `AttributeError` 中断（牌没洗成）。
        """
        self.rng.shuffle(deck)
        return deck

    def draw(self, player: PlayerState, n: int = 1) -> bool:
        for _ in range(n):
            if not player.deck:
                self.do_refresh(player)
                if not player.deck:
                    self.lose(player)
                    return False
            ci = player.deck.pop()
            ci.zone = "hand"
            player.hand.append(ci)
            ci._entered_hand_turn = self.turn_count   # 手牌「新入」标记
        # [AUD1] 「あなたがカードを引いた時」＝ `OnDraw`（全池 2 张，此前**无广播** ⇒ 永不触发）。
        #   放在 `draw()` 这一**唯一**抽牌入口 ⇒ 抽牌阶段/效果抽牌都覆盖；source=None 时
        #   `_collect_pending` 扫己方全员（含后排），无需额外名单化。
        try:
            from .abilities import trigger_auto as _ta_draw
            _ta_draw(self, player, "OnDraw", source=None,
                     controller=(self.controller_p2 if player is self.players[1]
                                 else getattr(self, "controller_p1", None)))
        except Exception:
            pass
        return True

    def _refresh_if_deck_zero(self, player: PlayerState):
        """牌组归零即刷新（用户规则）：任意 pop 使牌组归零且控室有卡时立即 do_refresh。
        刚取出的卡尚在调用方手中 / 集中翻出卡在 resolution 区 → 均不参与洗回。
        do_refresh 内部 pop（罚血卡）以 _deck_refreshing 防重入。"""
        if getattr(player, "_deck_refreshing", False):
            return
        if player.deck or not player.waiting_room:
            return
        try:
            player._deck_refreshing = True
            self.do_refresh(player)
        finally:
            player._deck_refreshing = False

    def _maybe_level_up_after_refresh(self, player: PlayerState):
        """刷新罚血后的升级检查。伤害判定（deal_damage）中的人类玩家会把升级
        延后到伤害段结算，由 deal_damage 弹窗让玩家选择顺序（先升级 / 先结算伤害卡）
        ——两者同时发生时升级可选卡池不同。其它路径保持即时升级。"""
        if (getattr(self, "_damage_defer_player", None) is player
                and player.clock and len(player.clock) >= 7):
            return
        self.check_level_up(player)
    def _arbitrate_clock_level_refresh(self, player: PlayerState):
        """时钟区进卡效果（牌库顶→时钟）后的规则动作仲裁：当「时钟达 7（升级）」与
        「牌组归零（刷新）」同时成立时，人类玩家自选执行顺序；否则按原逻辑各自处理。
        先升级 = 当前时钟（含刚进的效果卡）选 1 进等级区后再刷新；
        先刷新 = 刷新罚血（时钟 +1）后一并升级。AI/无 UI = 先升级后刷新（等价即时）。"""
        clock_7 = bool(player.clock and len(player.clock) >= 7)
        deck_empty = not player.deck
        wr_ok = bool(player.waiting_room)
        if deck_empty and clock_7 and wr_ok:
            _ctrl = (getattr(self, "controller_p2", None)
                     if player is self.players[1]
                     else getattr(self, "controller_p1", None))
            _aq = getattr(_ctrl, "ask_yes_no", None) if _ctrl is not None else None
            up_first = True
            if _aq is not None and getattr(_ctrl, "is_human", False):
                try:
                    up_first = bool(_aq(
                        None, "升级（时钟 7 张）与牌组刷新同时发生：先进行升级？"
                              "选否则先刷新牌组"))
                except Exception:
                    up_first = True
            if up_first:
                self.check_level_up(player)          # 先用当前时钟（含效果卡）升级
                self.do_refresh(player)             # 再刷新（罚血后 do_refresh 内会再检查升级）
            else:
                self.do_refresh(player)             # 先刷新（罚血 +1 时钟）
                if player.clock and len(player.clock) >= 7:
                    self.check_level_up(player)     # 合并升级
        else:
            if clock_7:
                self.check_level_up(player)
            if deck_empty and wr_ok:
                self.do_refresh(player)

    def do_refresh(self, player: PlayerState):
        """Reshuffle: waiting room becomes deck, then top card to clock."""
        # 刷新入时钟的卡：供 OnRefresh 事件经 extra["target"] 传递（BAV/W129-071
        # 「CXか「名」がリフレッシュでクロック置場に置かれた時、そのカードを控え室に置いてよい」）
        top = None
        if player.waiting_room:
            _n_wr = len(player.waiting_room)
            # [JP351c] 牌库里**尚未取走**的卡必须一起留进新牌库：原实现只用控室构造
            #   ⇒ 牌库非空时刷新会丢卡（[JP351] 让「不足就刷新」后暴露）。
            _keep = list(player.deck)
            player.deck = _DeckList(player, list(player.waiting_room) + _keep)
            for _enc in list(player.waiting_room):
                _enc._encore_offer = False
            player.waiting_room = []
            # sync zone attribute for every card (they were in the waiting room,
            # but a wrong zone would break _remove_from_zone and duplicate cards)
            for ci in player.deck:
                ci.zone = "deck"
            self.shuffle(player)
            player.refresh_points += 1
            if player.deck:
                top = player.deck.pop()
                top.zone = "clock"
                player.clock.append(top)
                self.log(f"[刷新] {player.name} 刷新牌库，牌库顶 {top.card.name} 进时钟区")
                # 罚血卡展示确认：刷新将控室洗回牌组，牌库顶 1 张进入时钟区
                # （人类玩家弹窗确认；AI/无 UI 跳过）
                try:
                    _ctrl = (getattr(self, "controller_p2", None)
                             if player is self.players[1]
                             else getattr(self, "controller_p1", None))
                    _cf = getattr(_ctrl, "confirm_flipped", None) if _ctrl is not None else None
                    if _cf is not None and getattr(_ctrl, "is_human", False):
                        _cf(f"牌组刷新：{_n_wr} 张回到牌组，罚血卡「{top.card.name}」进入时钟区", [top])
                except Exception:
                    pass
            # 罚血后升级检查：伤害判定中的人类玩家 → 延后到伤害段结算仲裁顺序
            self._maybe_level_up_after_refresh(player)
            # 刷新事件广播（山札をリフレッシュした時，OVL/S62-065 等）
            try:
                from .abilities import trigger_auto
                ctrl = (getattr(self, "controller_p2", None) if player is self.players[1]
                        else getattr(self, "controller_p1", None))
                trigger_auto(self, player, "OnRefresh", source=None, controller=ctrl,
                             extra=({"target": top} if top is not None else None))
            except Exception:
                pass
        else:
            # [JP351c] 只有**牌库也空**才算「无卡可用」⇒ 判负；牌库还有卡时刷新本就无事可做。
            #   （原实现控室一空就 lose ⇒ 牌库剩 4 张也会被判负。）
            if not player.deck:
                self.lose(player)

    def lose(self, player: PlayerState):
        if player.alive:
            player.alive = False
            self.winner = self.other(player)
            self.log(f"[胜负] {player.name} 输掉了游戏！")

    def check_level_up(self, player: PlayerState):
        """Rule action: 7+ clock cards -> level up."""
        while len(player.clock) >= 7 and player.alive:
            bottom7 = player.clock[:7]
            # 升级前把"升级后仍留在时计区的卡"挂到 game，供选卡弹窗同时展示
            # （玩家根据剩余时计区卡决定选哪张进等级区）
            self._levelup_remaining = list(player.clock[7:])
            # choose 1 of the bottom 7 to level zone; controller decides
            chosen = bottom7[0]
            if hasattr(self, "controller_p1") and player is self.players[0]:
                chosen = self.controller_p1.choose_level_up_card(bottom7) if self.controller_p1 else bottom7[0]
            elif hasattr(self, "controller_p2") and player is self.players[1]:
                chosen = self.controller_p2.choose_level_up_card(bottom7) if self.controller_p2 else bottom7[0]
            if chosen not in bottom7:
                chosen = bottom7[0]
            bottom7.remove(chosen)
            chosen.zone = "level"          # 同步 zone（升级前在时计区，zone=clock）
            player.level.append(chosen)
            # あなたがレベルアップした時：每次升级（含连续升级的每一级）广播——
            # 场上己方 OnLevelUp 响应能力（记忆/送走/检索等）据此触发
            try:
                from .abilities import trigger_auto as _ta_lv0
                _ta_lv0(self, player, "OnLevelUp")
            except Exception:
                pass
            # 相手がレベルアップした時：升级者对手侧的响应（BD/W63-041 等）
            try:
                from .abilities import trigger_auto as _ta_lv_opp
                _ta_lv_opp(self, self.other(player), "OnOpponentLevelUp")
            except Exception:
                pass
            # 「あなたのカードがレベル置場に置かれた時」：升级把时钟卡放入等级区即
            # 广播（BD/W47 等 レベル置場連動；收集范围为全场己方角色）
            try:
                from .abilities import trigger_auto as _ta_lv
                _ta_lv(self, player, "OnCardPlacedInLevelZone")
            except Exception:
                pass
            for c in bottom7:
                c.zone = "waitingroom"     # 同步 zone（时计区 → 休息室）
                player.waiting_room.append(c)
            # 8th card and beyond stay in clock
            player.clock = player.clock[7:]
            self.log(f"[升级] {player.name} 升至等级 {player.level_number}（{chosen.card.name} 进入等级区）")
            if player.clock and player.alive:
                # 时计区超过 7 张：升级后剩余的时计区卡展示给玩家
                ctrl = (getattr(self, "controller_p1", None) if player is self.players[0]
                        else getattr(self, "controller_p2", None))
                if ctrl is not None and hasattr(ctrl, "show_flipped"):
                    try:
                        ctrl.show_flipped(
                            f"升级后时计区剩余 {len(player.clock)} 张", list(player.clock))
                    except Exception:
                        pass
            if player.level_number >= 4:
                self.lose(player)
                return

    def pay_stock(self, player: PlayerState, n: int) -> bool:
        """Move n cards from stock to waiting room. False if insufficient.

        [STOCK-1] 费用区的卡是里向き（背面），进休息室时把**卡名**打进日志，
        否则玩家无从知道刚才支付掉的是什么卡。
        """
        if len(player.stock) < n:
            return False
        moved = []
        for _ in range(n):
            ci = player.stock.pop()
            ci.zone = "waitingroom"     # keep zone in sync with the list
            player.waiting_room.append(ci)
            moved.append(ci)
        if moved:
            self.log("    [移动] %s: stock(top) -> waitingroom（支付费用）"
                     % "、".join(c.card.name for c in moved))
        return True

    def move_to(self, ci: CardInstance, zone: str, pos: Optional[int] = None):
        """Move a card instance to a zone of its owner."""
        from_zone = ci.zone
        # 记录离开舞台前的枠位（供「このカードがいた枠に置く」等原位放置效果）
        if from_zone == "stage":
            for _p, _c in ci.owner.stage.items():
                if _c is ci:
                    ci._last_stage_pos = _p
                    break
        self._remove_from_zone(ci, send_markers=(zone != "stage"))
        ci.zone = zone
        if zone == "hand":
            ci.owner.hand.append(ci)
            ci._entered_hand_turn = self.turn_count   # 手牌「新入」标记（渲染层用）
        elif zone == "stock":
            ci.owner.stock.append(ci)
        elif zone == "waitingroom":
            ci.owner.waiting_room.append(ci)
            # [AUD1] 「このカードが手札から控え室に置かれた時」＝ `OnSentFromHandToWaitingRoom`
            #   （全池 2 张；手牌→休息室 的真实移动路径都在这里）
            if from_zone == "hand":
                _fire_zone_event(self, ci.owner, "OnSentFromHandToWaitingRoom", ci)
        elif zone == "clock":
            ci.owner.clock.append(ci)
        elif zone == "memory":
            ci.owner.memory.append(ci)
            # [AUD1] 「このカードが思い出になった時」＝ `OnSentMemory`（全池 2 张）
            if from_zone != "memory":
                _fire_zone_event(self, ci.owner, "OnSentMemory", ci)
        elif zone == "deck":
            ci.owner.deck.append(ci)
        elif zone == "deckbottom":
            ci.owner.deck.insert(0, ci)
        elif zone == "level":
            ci.owner.level.append(ci)
        elif zone == "stage":
            if pos is None:
                pos = self.first_free_stage(ci.owner)
            # RZ/S68-047：前列中央枠锁定（直到对方回合终）——中央枠不可作为放置枠
            if getattr(self, "_rz_center_lock", False) and pos in CENTER_STAGE:
                alt = next((x for x in (3, 4, 0, 1, 2)
                            if ci.owner.stage.get(x) is None and not (getattr(self, "_rz_center_lock", False) and x in CENTER_STAGE)), None)
                if alt is None:
                    self.log("    [锁定] 前列中央枠被锁定，无处放置")
                    return
                pos = alt
            ci.owner.stage[pos] = ci
            ci.state = "stand"
            # このカードが前列の、右の枠か左の枠に動いた時（枠间移动事件，
            # PJS/S109-047 等）：原已在舞台且移到前列侧枠（0/2）时广播
            if from_zone == "stage" and pos in (0, 2):
                try:
                    from .abilities import trigger_auto as _ta_mv
                    ctrl = (getattr(self, "controller_p2", None)
                            if ci.owner is self.players[1]
                            else getattr(self, "controller_p1", None))
                    _ta_mv(self, ci.owner, "OnMovedToFrontSide", source=ci,
                           controller=ctrl)
                except Exception:
                    pass
        elif zone == "climaxarea":
            ci.owner.climax_area.append(ci)
        # log zone changes (except during initial setup noise)
        if from_zone != zone:
            self.log(f"    [移动] {ci.card.name}: {from_zone} -> {zone}")
        # reset per-turn bonuses when leaving stage
        if zone != "stage":
            ci.power_bonus = 0
            ci.soul_bonus = 0
            ci.level_bonus = 0
            ci.power_opp_bonus = 0
            ci.soul_opp_bonus = 0
            ci.level_opp_bonus = 0
            ci._opp_bonus_ttl = 0
            ci.attacked = False
            ci.attacking = False
            ci.battle_opponent = None
            ci.extra_abilities = []
        # 角色从舞台进入休息室（非战斗倒置/替换流程）：即时再演钩子
        # （battle.py 在 play_turn 设置 _on_stage_leaves）
        if from_zone == "stage" and zone == "waitingroom":
            cb = getattr(self, "_on_stage_leaves", None)
            if cb is not None:
                try:
                    cb(ci)
                except Exception:
                    pass

    def _remove_from_zone(self, ci: CardInstance, send_markers: bool = True):
        """Remove a card from whatever zone it currently appears in.

        Removal is list-based (not .zone-attribute based): a stale .zone value
        can no longer leave the card stranded in an old list, which used to
        duplicate the same CardInstance across multiple zones.
        """
        # [JP566] 「回想」第三段：『これがマーカー置場から離れた時、これを思い出にする』。
        #   卡离开 marker 区（`zone == "marker"`）时广播 `OnSelfLeaveMarker`（source = 该卡），
        #   由其自身的『回想』内层能力把自己送回回忆区。与既有放台广播（`_fire_placed_on_stage`）
        #   同风格：广播失败不影响移除本身。
        if getattr(ci, "zone", None) == "marker":
            try:
                from .abilities import trigger_auto as _ta
                _g = self if hasattr(self, "players") else getattr(ci.owner, "game", None)
                if _g is not None:
                    _ta(_g, ci.owner, "OnSelfLeaveMarker", source=ci,
                        controller=getattr(ci.owner, "controller", None))
            except Exception:
                pass
        owner = ci.owner
        from_stage = False
        for p, c in owner.stage.items():
            if c is ci:
                owner.stage[p] = None
                from_stage = True
                break
        if not from_stage:
            for lst in (owner.hand, owner.stock, owner.waiting_room, owner.clock,
                        owner.memory, owner.level, owner.climax_area, owner.deck):
                if ci in lst:
                    lst.remove(ci)
                    # 休息室を離れた：キューに積まれた encore(再演)を失効させる
                    # （離脱後に再び休息室へ戻っても古い encore は実行されない）
                    if lst is owner.waiting_room:
                        ci._encore_offer = False
                    break
        # 角色离场（离开舞台）：其下的指示物全部送入休息室（WS 规则：マーカーを
        # 持つキャラが舞台から離れる時、マーカーはすべて控え室に置かれる）。
        # send_markers=False 仅用于舞台内换枠（stage→stage 重放，指示物随卡保留）。
        if from_stage and send_markers:
            for mk in list(ci.markers or []):
                if getattr(mk, "zone", "") != "marker":
                    try:
                        ci.markers.remove(mk)
                    except Exception:
                        pass
                    continue
                # [JP605] 先广播『これがマーカー置場から離れた時』：
                #   marker 挂在 ci.markers 里（**不在任何区的列表**中），所以本函数开头的
                #   「离开 marker 区」广播**不会**为它触发（那是给经 move_to 的卡用的）。
                #   回想的内层会把自己送回**回忆区**；若广播后 zone 已变，就不再按
                #   「marker 随角色进休息室」处理（否则表现为「角色离场时回想进了休息室」，
                #   用户 2026-10-27 报告）。
                try:
                    from .abilities import trigger_auto as _ta_mk2
                    _ctrl_mk2 = (getattr(self, "controller_p1", None)
                                 if owner is self.players[0]
                                 else getattr(self, "controller_p2", None))
                    _ta_mk2(self, owner, "OnSelfLeaveMarker", source=mk,
                            controller=_ctrl_mk2)
                except Exception:
                    pass
                if getattr(mk, "zone", "") != "marker":
                    try:
                        ci.markers.remove(mk)
                    except Exception:
                        pass
                    continue
                ci.markers.remove(mk)
                mk.zone = "waitingroom"
                owner.waiting_room.append(mk)
                # 「このカードがマーカー置場から控え室に置かれた時」（050 等）
                try:
                    from .abilities import trigger_auto as _ta_mk
                    _ctrl_mk = (getattr(self, "controller_p1", None)
                                if owner is self.players[0]
                                else getattr(self, "controller_p2", None))
                    _ta_mk(self, owner, "OnMarkerZoneToWR", source=mk,
                           controller=_ctrl_mk, include_memory=True)
                except Exception:
                    pass
            # WS：角色离开舞台即重置——回合/战斗标记、ターン中付与（攻击/魂/等级/
            # 费用加成、付与能力/图标/颜色/名称、不能站起、登场/使用标记等）全部失效；
            # 离场再返场视为新登场。保留：_last_stage_pos/retired_from（返场定位）。
            _reset = {"power_bonus": 0, "soul_bonus": 0, "level_bonus": 0,
                      "power_opp_bonus": 0, "soul_opp_bonus": 0, "level_opp_bonus": 0,
                      "_opp_bonus_ttl": 0,
                      "cost_bonus": 0, "attacked": False, "attacking": False,
                      "battle_opponent": None, "extra_abilities": [],
                      "used_this_turn": False, "played_this_turn": False,
                      "cant_stand": False, "extra_icons": [], "extra_triggers": [],
                      "extra_colors": [], "extra_names": [],
                      "_backrow_direct_ok": False, "_lost_traits": [],
                      "_gained_traits": []}
            for f, v in _reset.items():
                if hasattr(ci, f):
                    try:
                        setattr(ci, f, v)
                    except Exception:
                        pass

    def first_free_stage(self, player: PlayerState) -> int:
        for p in ALL_STAGE:
            if player.stage[p] is None:
                return p
        return -1

    def front_facing(self, player: PlayerState, pos: int) -> Optional[CardInstance]:
        """Opponent character facing pos (center stage only)."""
        if pos not in FACING:
            return None
        opp = self.other(player)
        return opp.stage[FACING[pos]]

    def play_character(self, player: PlayerState, hand_ci: CardInstance, pos: int) -> bool:
        """Play a character from hand to stage position pos."""
        if pos < 0 or pos > 4:
            return False
        if player.stage[pos] is not None and player.stage[pos] is hand_ci:
            return False
        if not player.can_play_card(hand_ci):
            return False
        # cost & legality already checked by caller (can_play_card)
        # プレイコスト代用（永）：弃手牌指定名卡→此卡 0 费打出（BD/W47-113 等）
        zero_cost = self._play_cost_zero_offer(player, hand_ci)
        if not self.pay_stock(player, 0 if zero_cost else self.effective_hand_cost(player, hand_ci)):
            return False
        self._remove_from_zone(hand_ci)
        if player.stage[pos] is not None:
            old = player.stage[pos]
            self._remove_from_zone(old)
            old.zone = "waitingroom"
            player.waiting_room.append(old)
            self.retired_this_turn.append(old)   # per-event counter for triggers
            self.last_covered = old              # 调用方与新卡登场效果合并触发（可自排顺序）
            self.log(f"[出场] {player.name} 将 {old.card.name} 移入等待室（被替换）")
        hand_ci.zone = "stage"
        player.stage[pos] = hand_ci
        hand_ci.state = "stand"
        hand_ci.played_this_turn = True   # 「手札から舞台に置かれたターン中」条件
        self._note_played(player, hand_ci)
        self.log(f"[出场] {player.name} 打出 {hand_ci.card.name} 到位置 {pos}（等级{hand_ci.card.level} 费{hand_ci.card.cost}）")
        return True

    def _play_cost_zero_offer(self, player: PlayerState, ci: CardInstance) -> bool:
        """プレイコスト代用（永）：「手札のこのカードをプレイするにあたり、自分の「名」を
        1枚選び控え室に置いてよい。そうしたら、このカードをコスト0でプレイできる」
        （BD/W47-113 テンパる有咲 / DCT/S86-070 若き獅子王 龍平 等）。
        打出付费前询问：手牌有指定名卡（人类问是否代用并选 1 张；AI 有则自动启用），
        弃掉后本次打出按 0 费。返回 True=启用 0 费。"""
        target = None
        _op = None
        for ab in getattr(ci.card, "abilities", []) or []:
            if ab.kind == "cont" and ab.body and ab.body[0].op in (
                    "PlayCostZeroWithDiscard", "PlayCostZeroWithBounce"):
                target = ab.body[0]
                _op = ab.body[0].op
                break
        if target is None:
            return False
        nm = re.sub(r"\s+", "", " ".join(target.args or []))
        if _op == "PlayCostZeroWithBounce":
            # 舞台の指定名キャラを手札に戻す（KMS/W133-068「手札に戻してよい」版）
            pool = [c for c in player.all_stage_chars()
                    if re.sub(r"\s+", "", c.card.name or "") == nm]
        else:
            pool = [c for c in player.hand
                    if c is not ci and re.sub(r"\s+", "", c.card.name or "") == nm]
        if not pool:
            return False
        ctrl = getattr(self, "controller_p1" if player is self.players[0] else "controller_p2", None)
        picked = None
        if ctrl is not None and getattr(ctrl, "is_human", False):
            try:
                from .effects import EffectContext
                _ask = (f"将舞台的「{nm}」收回手牌以 0 费打出 {ci.card.name}？"
                        if _op == "PlayCostZeroWithBounce"
                        else f"弃手牌的「{nm}」以 0 费打出 {ci.card.name}？")
                if not ctrl.ask_yes_no(EffectContext(self, player, ci, ctrl), _ask):
                    return False
                pc = ctrl.choose_cards(EffectContext(self, player, ci, ctrl), pool, 1, 1,
                                       prompt=("选择要收回手牌的舞台角色"
                                               if _op == "PlayCostZeroWithBounce"
                                               else "选择要弃掉的名卡"))
                picked = pc[0] if pc else None
            except Exception:
                picked = None
            if picked is None:
                return False
        else:
            picked = pool[0]   # AI/无控制器：有名卡则启用（弃第一张）
        if _op == "PlayCostZeroWithBounce":
            self._remove_from_zone(picked)
            picked.zone = "hand"
            player.hand.append(picked)
            self.log(f"[費用代用] {player.name} 将 {picked.card.name} 收回手牌，"
                     f"{ci.card.name} 以 0 费打出")
            return True
        if picked in player.hand:
            player.hand.remove(picked)
        picked.zone = "waitingroom"
        player.waiting_room.append(picked)
        self.log(f"[費用代用] {player.name} 弃 {picked.card.name}，{ci.card.name} 以 0 费打出")
        return True

    def _hand_cost_adjust(self, player: PlayerState, ci: CardInstance) -> int:
        """手札からプレイするカード的费用调整：己方活跃区（舞台/手牌/回忆/高潮区）的
        cont【永】「あなたの手札の『名』のコストを-N」（trigger InHand，LoseCost/GainCost
        带目标名）现算累计——OVL/S99-032 豊穣の母神からの返礼 アインズ 减「黒い仔山羊」
        S99-062/S108-017/W137-095 等。支持 cont 前置 If 条件（后列/记忆区/本回合未プレイ
        指定名）；条件谓词用 effects._eval 对源卡求值。返回净调整（负=减费）；
        下限由 effective_hand_cost clamp。"""
        from .effects import EffectContext, _eval
        nm = re.sub(r"\s+", "", ci.card.name or "")
        adj = 0

        def scan_steps(steps, src):
            nonlocal adj
            for st in steps or []:
                op = getattr(st, "op", "")
                a = list(getattr(st, "args", None) or [])
                if op in ("LoseCost", "GainCost") and a:
                    if len(a) >= 2:
                        tgt = re.sub(r"\s+", "", a[0] or "")
                        if tgt != nm and tgt != "__self__":
                            continue
                    elif src is not ci:
                        continue   # 旧单参形态只作用于源卡自身
                    try:
                        n = int(a[-1])
                    except Exception:
                        continue
                    adj += (-n if op == "LoseCost" else n)
                elif op == "If" and a:
                    ctx0 = EffectContext(self, player, src, None)
                    try:
                        okc = _eval(ctx0, " ".join(a), that=src)
                    except Exception:
                        okc = False
                    if okc:
                        scan_steps(getattr(st, "children", None), src)

        for src in (list(player.all_stage_chars()) + list(player.hand)
                    + list(player.climax_area) + list(player.memory)):
            for ab in getattr(src.card, "abilities", None) or []:
                if getattr(ab, "kind", None) != "cont":
                    continue
                if getattr(ab, "trigger", None) not in ("InHand", ""):
                    continue
                # 記憶标记：记忆区外的源不应用 memory_only 能力（与 refresh_continuous 一致）
                if getattr(ab, "memory_only", False) and src.zone != "memory":
                    continue
                scan_steps(getattr(ab, "body", None), src)
        return adj

    def effective_hand_cost(self, player: PlayerState, ci: CardInstance) -> int:
        """手牌打出卡的实际费用（基础 cost + 实例 cost_bonus + 场上减费 cont），下限 0。"""
        return max(0, ci.cost + self._hand_cost_adjust(player, ci))

    def _note_played(self, player: PlayerState, ci: CardInstance) -> None:
        """登记本回合已打出（プレイ）的卡名——供「このターン中、あなたが『名』を
        プレイしていない」条件（PlayedThisTurnName，SMP/W137-095/SFN/S108-017 等）
        查询；回合切换时由 play_turn 清空。"""
        store = getattr(self, "_played_names_turn", None)
        if store is None:
            store = {}
            self._played_names_turn = store
        store.setdefault(id(player), set()).add(
            re.sub(r"\s+", "", ci.card.name or ""))

    def play_event(self, player: PlayerState, hand_ci: CardInstance) -> bool:
        if not self.pay_stock(player, self.effective_hand_cost(player, hand_ci)):
            return False
        self._remove_from_zone(hand_ci)
        self._note_played(player, hand_ci)
        self.log(f"[事件] {player.name} 使用事件 {hand_ci.card.name}")
        return True

    def deal_damage(self, player: PlayerState, n: int, source: Optional[CardInstance] = None,
                    effect: bool = False, cancel_need: int = 1) -> bool:
        """Damage entry: 记录伤害上下文——翻牌循环中触发的刷新若罚血使时钟达 7（人类玩家），
        升级被延后，由伤害段结算时弹窗让玩家选择顺序（先升级 / 先结算伤害卡）。"""
        _prev = getattr(self, "_damage_defer_player", None)
        try:
            self._damage_defer_player = player
            return self._deal_damage_impl(player, n, source, effect, cancel_need)   # [P4d]
        finally:
            self._damage_defer_player = _prev

    def _deal_damage_impl(self, player: PlayerState, n: int, source: Optional[CardInstance] = None,
                          effect: bool = False, cancel_need: int = 1) -> bool:
        """Damage process. Returns True if damage was dealt (not canceled).
        effect=True 表示效果伤害（自/起效果等造成的伤害）——「相手のキャラの【自】の
        効果によるダメージを受けない」类免疫只作用于效果伤害，攻击/触发伤害不受影响。"""
        if n <= 0 or not player.alive:
            return True
        # RZ/S68-054：全プレイヤー、次の相手ターン終わりまで 相手キャラ【自】効果による
        # 1以下のダメージを受けない（effect 伤害且来源是对方角色）
        if getattr(self, "_rz_protect", None) == "Lv1Act" and effect and source is not None \
                and n <= 1 and getattr(source, "is_character", False) \
                and getattr(source, "owner", None) is not None \
                and source.owner is not player:
            self.log(f"    [免疫] {source.card.name} 的【自】效果伤害 {n} 被全体免疫（68-054）")
            return True
        # このカードはプレイヤーにダメージを与えることができない（GOLDEN SHIP 等授予
        # 给バトル中角色的效果：攻击/效果伤害均不造成玩家伤害）
        if source is not None and any(
                getattr(ab, "op", None) == "GainSpecialEffect"
                and "CantDealDamageToPlayer" in (ab.args or [])
                for ab in getattr(source, "extra_abilities", []) or []):
            self.log(f"[伤害] {source.card.name} 的效果：无法对玩家造成伤害")
            return True
        # 免疫：对方角色【自】效果造成的伤害（共鳴等获得能力『バトル中、相手のキャラの
        # 【自】の効果によるダメージを受けない』；GBF/S134-089 NoSelfDamageInBattle 同
        # 机制跨回合挂载——效果持有者在战斗中时免疫效果伤害，攻击伤害不受影响）
        if effect and source is not None and source.owner is not player:
            for ci in player.all_stage_chars():
                has_imm = any(
                    getattr(ab, "op", None) == "GainSpecialEffect"
                    and any(x in (ab.args or []) for x in
                           ("ImmuneToOpponentEffectDamage",
                            "NoDamageFromOpponentAbilities"))
                    for ab in getattr(ci, "extra_abilities", []) or [])
                if has_imm and (getattr(ci, "attacking", False)
                                or ci.battle_opponent is not None):
                    self.log(f"[伤害] {ci.card.name} 的免疫效果：不受对方自效果伤害")
                    return True
        # [JP211] 【永】带阈值的常驻版：『あなたは相手のキャラの【自】の効果によるN以上の
        #   ダメージを受けない』（LRC/W105-P02/P02S，标记 `ImmuneOppEffectDmgAlways <N>`）。
        #   与上一块（バトル中・全免疫）的两点差异：
        #   ① 常驻 ⇒ 不要求效果持有者正在战斗中；
        #   ② 只免疫 >= N 的效果伤害，低于阈值照常结算（套用全免疫标记会吞掉 1〜3 点，
        #      属于「能解析但语义错」，不允许）。
        if effect and source is not None and source.owner is not player:
            for ci in player.all_stage_chars():
                for ab in getattr(ci, "extra_abilities", []) or []:
                    if getattr(ab, "op", None) != "GainSpecialEffect":
                        continue
                    for _arg in ab.args or []:
                        if not (isinstance(_arg, str)
                                and _arg.startswith("ImmuneOppEffectDmgAlways")):
                            continue
                        try:
                            _thr = int(str(_arg).rsplit(" ", 1)[-1])
                        except Exception:
                            _thr = 1
                        if int(n) >= _thr:
                            self.log(f"[伤害] {ci.card.name} 的免疫效果："
                                     f"不受对方自效果 {_thr} 点以上伤害")
                            return True
        self.log(f"[伤害] {player.name} 受到 {n} 点伤害")
        self.damage_seq += 1   # 伤害序列序号（弹窗标题区分顺序）
        flipped: List[CardInstance] = []
        canceled = False
        # [P4d] 高潮计数：普通规则 cancel_need=1（第 1 张高潮即取消，逐字等价旧行为）；
        #   『CXをN枚めくらないとキャンセルされない』= N（第 N 张高潮才取消）。
        _need = max(1, int(cancel_need or 1))
        _climaxes = 0
        for _ in range(n):
            if not player.deck:
                self.do_refresh(player)
                if not player.deck:
                    self.lose(player)
                    return False
            # 『このカードの与えるダメージは山札の下からダメージ処理を行う』（065/090
            # 永段 Tag DamageFromDeckBottom）：伤害卡从对方牌库底翻取
            _from_bottom = (source is not None and _has_damage_from_bottom(source))
            ci = player.deck.pop(0) if _from_bottom else player.deck.pop()
            ci.zone = "resolution"
            flipped.append(ci)
            if ci.card.is_climax:
                _climaxes += 1
                if _climaxes >= _need:
                    canceled = True
                    self.log(f"[伤害] {player.name} 翻到高潮 {ci.card.name} —— 伤害取消！")
                    break
                self.log(f"[伤害] {player.name} 翻到高潮 {ci.card.name}（第 {_climaxes} 张，"
                          f"需 {_need} 张才取消）—— 本次不取消，继续判定")
        # 本次伤害翻开的卡（批 KMS-11：只读暴露，供条件 DamageRevealedNthIsClimax 使用；
        # 不改动任何结算流程）
        self.last_damage_flipped = flipped
        level_up = False
        if canceled:
            for ci in flipped:
                ci.zone = "waitingroom"
                player.waiting_room.append(ci)
            self.last_damage_canceled = True
            # 刷新罚血导致的升级（被延后）在取消分支直接处理（无伤害卡可等）
            self.check_level_up(player)
        else:
            # 升级与刷新同时发生（刷新罚血已使时钟达 7、升级被延后）：人类玩家选择顺序——
            # 先升级 = 用当前时钟（含罚血卡）选 1 张进等级区，再结算伤害卡；
            # 否则 = 先让伤害卡进时钟，再一次升级（可选卡池含伤害卡）
            if (getattr(self, "_damage_defer_player", None) is player
                    and player.clock and len(player.clock) >= 7):
                # 批 FX-1：固定「罚血优先」—— 刷新罚血引发的升级**先完成**，再处理伤害卡；
                # 不再询问玩家（用户报告：伤害判定优先级应低于罚血，不该让玩家自选）。
                # 原两种顺序：先升级 = 用当前时钟（含罚血卡）选 1 张进等级区，再结算伤害卡；
                # 否则 = 先让伤害卡进时钟，再一次升级（可选卡池含伤害卡）。
                self.check_level_up(player)
            for ci in flipped:
                ci.zone = "clock"
                player.clock.append(ci)
            self.last_damage_canceled = False
            before = len(player.level)
            self.check_level_up(player)
            level_up = len(player.level) > before
        # 伤害序列确认：展示给人类 controller（攻击方与被攻击方，双方可见）
        self._notify_damage(player, n, source, flipped, canceled, level_up)
        # 记录伤害事件：OnDamageTaken 延迟广播（同一条效果的多段伤害全部
        # 结算后由 flush_damage_taken 统一逐段处理——回合玩家效果优先）
        try:
            self.damage_events.append({"player": player, "n": n, "source": source,
                                       "canceled": canceled,
                                       "seq": self.damage_seq,
                                       "flipped": flipped[:1]})
        except Exception:
            pass
        return not canceled

    def flush_damage_taken(self):
        """多段伤害全部结算后：逐段广播 OnDamageTaken（每段一次，受伤方）。
        调用时机：效果伤害在整条效果（execute 顶层）结束后；攻击伤害在
        deal_damage 后。广播携带 n（伤害量）/canceled（是否被取消）/
        target（本段翻出的首张卡，供去重键按段区分——每段触发一次）。"""
        events = self.damage_events
        self.damage_events = []
        if not events:
            return
        try:
            from .abilities import trigger_auto
        except Exception:
            return
        for ev in events:
            try:
                pl = ev["player"]
                ctrl = (getattr(self, "controller_p2", None) if pl is self.players[1]
                        else getattr(self, "controller_p1", None))
                extra = {"n": ev["n"], "canceled": ev["canceled"],
                         "seq": ev["seq"]}
                if ev.get("flipped"):
                    extra["target"] = ev["flipped"][0]
                # source 不传：OnDamageTaken 是受伤方全体角色的事件
                # （传 source 会让 _collect_pending 只扫来源卡的能力）
                trigger_auto(self, pl, "OnDamageTaken", source=None,
                             controller=ctrl, extra=extra)
                # [NIK-47] 本段伤害被取消时，额外广播受伤方视角的 OnCancel：
                #   GFL/SZ11-024『此卡的战斗中，你受到的伤害被取消时，可以返回手牌』。
                #   与攻击侧的 OnDamageCancel（「此卡给予的伤害被取消时」）互补；
                #   同样 source=None（扫受伤方全体，由各卡 InBattle/OnStage 条件过滤）。
                if ev.get("canceled"):
                    trigger_auto(self, pl, "OnCancel", source=None,
                                 controller=ctrl, extra=extra)
            except Exception:
                pass

    def _notify_damage(self, victim: PlayerState, n: int, source: Optional[CardInstance],
                       flipped: list, canceled: bool, level_up: bool):
        """把伤害序列展示给人类 controller 确认（AI controller 无此方法则跳过）。"""
        if not flipped:
            return
        # 来源类型：攻击（source 处于攻击中）或效果（自/起效果等）
        src_kind = "攻击"
        if source is not None and not getattr(source, "attacking", False):
            src_kind = "效果"
        info = {"n": n, "source_name": getattr(source, "card", None).name if source is not None
                else "？", "source_kind": src_kind,
                "cards": [getattr(c, "card", c) for c in flipped],
                "canceled": canceled, "level_up": level_up,
                "victim_name": victim.name, "seq": self.damage_seq}
        seen = set()
        for ctrl in (getattr(self, "controller_p1", None), getattr(self, "controller_p2", None)):
            if ctrl is None or id(ctrl) in seen:
                continue
            seen.add(id(ctrl))
            show = getattr(ctrl, "show_damage", None)
            if show is not None:
                try:
                    show(info)
                except Exception:
                    pass

    def shuffle_waiting_room_into_deck(self, player: PlayerState):
        self.do_refresh(player)

    def game_over(self) -> bool:
        return self.winner is not None or not (self.players[0].alive and self.players[1].alive)

    def final_result(self) -> Optional[PlayerState]:
        if self.winner is not None:
            return self.winner
        if not self.players[0].alive and not self.players[1].alive:
            return None  # draw
        return self.winner
