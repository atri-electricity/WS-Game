# -*- coding: utf-8 -*-
"""合法动作枚举（action enumeration）。

把「当前状态下能做什么」显式列出来，供三条流水线共用：

  1. LLM 教练 / 标注：候选清单带稳定编号，模型只需回一个下标；
  2. 蒸馏打分模型：enumerate -> score -> argmax（替代启发式的 if-else 直选）；
  3. 自对弈数据管线：动作空间定义，记录 (状态, 候选集, 实际选择, 结果)。

设计原则：
  - 纯函数：不修改任何游戏状态，可安全用于采样与日志；
  - 判定复用引擎自身逻辑（can_play_card / effective_hand_cost / _all_abilities /
    front_facing / ability_used_count），避免枚举与引擎漂移；
  - 只做「预检」：枚举出的动作在引擎执行时仍可能失败（效果条件、目标不足、
    支付被取消等），调用方必须容忍执行失败并重新枚举。
"""
from __future__ import annotations

from typing import List, Optional, Sequence

from .game import (Game, PlayerState, CardInstance, ALL_STAGE, CENTER_STAGE,
                   BACK_STAGE, FACING)
from .abilities import act_abilities_of

# ---------------------------------------------------------------- 动作类型
KIND_PLAY = "play"      # 手牌角色登场（pos 已被占 = 覆盖替换）
KIND_EVENT = "event"    # 使用手牌事件
KIND_ACT = "act"        # 使用场上角色的【起】能力
KIND_MOVE = "move"      # 舞台内换位 / 移动到空位
KIND_END = "end"        # 结束主阶段

ALL_KINDS = (KIND_PLAY, KIND_EVENT, KIND_ACT, KIND_MOVE, KIND_END)

# 攻击宣言类型
ATK_FRONTAL = "frontal"   # 正面攻击
ATK_SIDE = "side"         # 侧击（不造成战斗伤害，打点算 1 点）
ATK_DIRECT = "direct"     # 直接攻击（对位无角色时唯一可选项）

ATK_KINDS = (ATK_FRONTAL, ATK_SIDE, ATK_DIRECT)

POS_NAMES = {0: "前列左", 1: "前列中", 2: "前列右", 3: "后列左", 4: "后列右"}


# ---------------------------------------------------------------- 动作对象
class Action:
    """一个候选主阶段动作。

    只保存索引（手牌下标 / 舞台枠位 / 起能力序号），不持有 CardInstance 引用，
    因此可以直接序列化成 jsonl，也可以跨进程传递。
    """

    __slots__ = ("kind", "hand_idx", "pos", "frm", "to", "ab_idx")

    def __init__(self, kind: str, hand_idx: int = -1, pos: int = -1,
                 frm: int = -1, to: int = -1, ab_idx: int = -1):
        self.kind = kind
        self.hand_idx = hand_idx
        self.pos = pos
        self.frm = frm
        self.to = to
        self.ab_idx = ab_idx

    # ---- 稳定标识 ----
    @property
    def key(self) -> str:
        k = self.kind
        if k == KIND_PLAY:
            return "play:%d:%d" % (self.hand_idx, self.pos)
        if k == KIND_EVENT:
            return "event:%d" % self.hand_idx
        if k == KIND_ACT:
            return "act:%d:%d" % (self.pos, self.ab_idx)
        if k == KIND_MOVE:
            return "move:%d:%d" % (self.frm, self.to)
        return "end"

    def to_op(self) -> dict:
        """转成联机 op 格式（与 ws/proxy.py::do_main_phase 消费的格式一致）。"""
        k = self.kind
        if k == KIND_PLAY:
            return {"kind": "play", "hand_idx": self.hand_idx, "pos": self.pos}
        if k == KIND_EVENT:
            return {"kind": "event", "hand_idx": self.hand_idx}
        if k == KIND_ACT:
            return {"kind": "act", "pos": self.pos, "ab": self.ab_idx}
        if k == KIND_MOVE:
            return {"kind": "move", "frm": self.frm, "to": self.to}
        return {"kind": "end"}

    @staticmethod
    def from_op(op: dict) -> "Action":
        """从 op dict 还原（联机数据回放用）。"""
        k = (op or {}).get("kind", KIND_END)
        if k == KIND_PLAY:
            return Action(KIND_PLAY, hand_idx=int(op.get("hand_idx", -1)),
                          pos=int(op.get("pos", -1)))
        if k == KIND_EVENT:
            return Action(KIND_EVENT, hand_idx=int(op.get("hand_idx", -1)))
        if k == KIND_ACT:
            return Action(KIND_ACT, pos=int(op.get("pos", -1)),
                          ab_idx=int(op.get("ab", -1)))
        if k == KIND_MOVE:
            return Action(KIND_MOVE, frm=int(op.get("frm", -1)),
                          to=int(op.get("to", -1)))
        return Action(KIND_END)

    def __repr__(self):
        return "<Action %s>" % self.key


class AttackOption:
    """一个攻击宣言候选：(前排枠位, 攻击类型)。"""

    __slots__ = ("pos", "atype")

    def __init__(self, pos: int, atype: str):
        self.pos = pos
        self.atype = atype

    @property
    def key(self) -> str:
        return "attack:%d:%s" % (self.pos, self.atype)

    def to_req(self) -> dict:
        return {"pos": self.pos, "type": self.atype}

    def __repr__(self):
        return "<AttackOption %s>" % self.key


# ---------------------------------------------------------------- 取对象
def action_card(player: PlayerState, a: Action):
    """动作涉及的手牌卡（play/event），否则 None。"""
    if a.kind in (KIND_PLAY, KIND_EVENT):
        if 0 <= a.hand_idx < len(player.hand):
            return player.hand[a.hand_idx]
    return None


def action_stage_char(player: PlayerState, a: Action):
    """动作涉及的场上角色（act/move 的来源），否则 None。"""
    if a.kind == KIND_ACT and 0 <= a.pos <= 4:
        return player.stage.get(a.pos)
    if a.kind == KIND_MOVE and 0 <= a.frm <= 4:
        return player.stage.get(a.frm)
    return None


# ---------------------------------------------------------------- 预检
def _all_act_abilities(ci) -> list:
    """场上角色可用【起】能力：优先取引擎使用的 _all_abilities（含被赋予的起能力），
    失败时回退到卡面 act 能力（act_abilities_of）。"""
    try:
        from .abilities import _all_abilities
        return [ab for ab in _all_abilities(ci) if getattr(ab, "kind", "") == "act"]
    except Exception:
        return list(act_abilities_of(ci))


def precheck_act(game: Game, player: PlayerState, ci, ab) -> bool:
    """复刻 abilities.use_act_ability 的前置校验（不产生任何副作用）。

    只覆盖能静态判定的分支：CantUseActs 标记、全局禁用、每回合次数上限、
    RestSelf 费用（需站立）、PayStock 费用（库存足够）。
    其余复合费用（Discard/SendSelf 等）保守放行，交由引擎执行时裁决。
    """
    if ci is None or getattr(ci, "zone", "") != "stage":
        return False
    # 1) 此卡【起】被禁用（授予 debuff / 自身标记）
    for e in getattr(ci, "extra_abilities", None) or []:
        if getattr(e, "op", None) == "GainSpecialEffect" \
                and "CantUseActs" in (getattr(e, "args", None) or []):
            return False
    # 2) 全局禁用：次の相手のターンの終わりまで / 本回合禁用
    if getattr(game, "no_act_target", None) is player:
        return False
    if "BlockOpponentAct" in getattr(game, "block_opp", set()) \
            and player is not game.turn_player:
        return False
    # 3) 每回合次数上限
    tpt = getattr(ab, "times_per_turn", 1)
    limited = tpt > 1 or getattr(ab, "tpt_mode", "trigger") == "use"
    if limited:
        try:
            if game.ability_used_count((id(ci), id(ab), "act")) >= tpt:
                return False
        except Exception:
            pass
    # 4) 费用预检
    for st in getattr(ab, "cost", None) or []:
        op = getattr(st, "op", None)
        if op == "RestSelf":
            if getattr(ci, "state", "") != "stand":
                return False
        elif op == "PayStock":
            n = int(st.args[0]) if getattr(st, "args", None) else 1
            if len(player.stock) < n:
                return False
    return True


# ---------------------------------------------------------------- 主阶段枚举
def enumerate_main(game: Game, player: PlayerState, *,
                   include_end: bool = True,
                   include_move: bool = True,
                   include_event: bool = True) -> List[Action]:
    """枚举主阶段全部候选动作（顺序稳定：play -> event -> act -> move -> end）。

    顺序稳定很重要：候选编号会写进数据集与 LLM 提示词，必须可复现。
    """
    out: List[Action] = []

    # 1) 手牌角色登场：等级/颜色/费用（含效果调整后的实际费用）
    for i, ci in enumerate(player.hand):
        card = getattr(ci, "card", None)
        if card is None or not card.is_character:
            continue
        try:
            if not player.can_play_card(ci):
                continue
            cost = game.effective_hand_cost(player, ci)
        except Exception:
            continue
        if len(player.stock) < cost:
            continue
        for pos in ALL_STAGE:
            out.append(Action(KIND_PLAY, hand_idx=i, pos=pos))

    # 2) 手牌事件
    if include_event:
        for i, ci in enumerate(player.hand):
            card = getattr(ci, "card", None)
            if card is None or not card.is_event:
                continue
            try:
                if not player.can_play_card(ci):
                    continue
                cost = game.effective_hand_cost(player, ci)
            except Exception:
                continue
            if len(player.stock) < cost:
                continue
            out.append(Action(KIND_EVENT, hand_idx=i))

    # 3) 场上角色【起】能力
    for pos in ALL_STAGE:
        ci = player.stage.get(pos)
        if ci is None:
            continue
        for idx, ab in enumerate(_all_act_abilities(ci)):
            if precheck_act(game, player, ci, ab):
                out.append(Action(KIND_ACT, pos=pos, ab_idx=idx))

    # 4) 舞台内换位（含移入空位；to 已被占 = 交换）
    if include_move:
        occupied = [p for p in ALL_STAGE if player.stage.get(p) is not None]
        for frm in occupied:
            for to in ALL_STAGE:
                if to == frm:
                    continue
                out.append(Action(KIND_MOVE, frm=frm, to=to))

    if include_end:
        out.append(Action(KIND_END))
    return out


# ---------------------------------------------------------------- 攻击枚举
def enumerate_attack(game: Game, player: PlayerState) -> List[AttackOption]:
    """枚举攻击宣言候选：站立的前排角色 x 可用攻击类型。

    对位无角色时只能直接攻击；有角色时可正面攻击 / 侧击 / 直接攻击
    （引擎 declare_attack 的合法集合）。
    """
    out: List[AttackOption] = []
    for pos in CENTER_STAGE:
        ci = player.stage.get(pos)
        if ci is None or getattr(ci, "state", "") != "stand":
            continue
        try:
            facing = game.front_facing(player, pos)
        except Exception:
            facing = None
        # 规则：对位有角色时只能「正面攻击」或「侧击」；
        # direct（直接攻击）仅在对位无角色时可选——与 AIController.declare_attack 一致。
        types = (ATK_FRONTAL, ATK_SIDE) if facing is not None else (ATK_DIRECT,)
        for t in types:
            out.append(AttackOption(pos, t))
    return out


# ---------------------------------------------------------------- 动作解析
def resolve_main(game: Game, player: PlayerState, a: Action):
    """把 Action 转成引擎可直接执行的形式（AIController._pick_main_action 的元组风格）。

    返回：
      ("char", CardInstance, pos) / ("event", CardInstance) /
      ("act", CardInstance, ab_idx) / ("move", frm, to)
      或 None —— None 表示结束主阶段（KIND_END 同样映射为 None）。

    索引越界或对象已不在原区域时返回 None：调用方应按「结束」处理并重新枚举，
    以避免用失效索引操作引擎。
    """
    k = a.kind
    if k == KIND_PLAY:
        ci = action_card(player, a)
        if ci is None or not (0 <= a.pos <= 4):
            return None
        return ("char", ci, a.pos)
    if k == KIND_EVENT:
        ci = action_card(player, a)
        return ("event", ci) if ci is not None else None
    if k == KIND_ACT:
        ci = action_stage_char(player, a)
        return ("act", ci, a.ab_idx) if ci is not None else None
    if k == KIND_MOVE:
        if 0 <= a.frm <= 4 and 0 <= a.to <= 4 and a.frm != a.to:
            return ("move", a.frm, a.to)
        return None
    return None


# ---------------------------------------------------------------- 描述（给 LLM / 日志）
def card_brief(ci) -> str:
    """卡的一行摘要（紧凑，便于塞进 prompt）。"""
    if ci is None:
        return "（空）"
    c = ci.card
    parts = ["《%s》" % c.name, "L%d" % getattr(c, "level", 0)]
    if c.is_character:
        parts.append("C%d" % getattr(c, "cost", 0))
        parts.append("P%d" % (getattr(ci, "power", 0)))
        parts.append("S%d" % (getattr(ci, "soul", 0)))
        if getattr(c, "color", ""):
            parts.append(str(c.color))
        if getattr(c, "combo", ""):
            parts.append("连携[%s]" % c.combo)
    elif c.is_event:
        parts.append("C%d" % getattr(c, "cost", 0))
    elif c.is_climax:
        parts.append("高潮")
    st = getattr(ci, "state", "")
    if st and st != "stand":
        parts.append("横置" if st == "rest" else st)
    return " ".join(parts)


def describe(game: Game, player: PlayerState, a: Action) -> str:
    """动作的中文描述（LLM 候选清单用）。"""
    k = a.kind
    if k == KIND_PLAY:
        ci = action_card(player, a)
        old = player.stage.get(a.pos) if 0 <= a.pos <= 4 else None
        tail = "（覆盖 %s）" % card_brief(old) if old is not None else ""
        return "打出 %s 到 %s%s" % (card_brief(ci), POS_NAMES.get(a.pos, a.pos), tail)
    if k == KIND_EVENT:
        ci = action_card(player, a)
        return "使用事件 %s" % card_brief(ci)
    if k == KIND_ACT:
        ci = action_stage_char(player, a)
        acts = _all_act_abilities(ci) if ci is not None else []
        txt = ""
        if 0 <= a.ab_idx < len(acts):
            ab = acts[a.ab_idx]
            txt = (getattr(ab, "text", "") or getattr(ab, "trigger", "") or "")[:40]
        return "使用 %s 的起能力 #%d %s" % (card_brief(ci), a.ab_idx, txt)
    if k == KIND_MOVE:
        src = player.stage.get(a.frm)
        dst = player.stage.get(a.to)
        if dst is None:
            return "移动 %s：%s -> %s（空位）" % (
                card_brief(src), POS_NAMES.get(a.frm, a.frm), POS_NAMES.get(a.to, a.to))
        return "交换 %s 与 %s（%s <-> %s）" % (
            card_brief(src), card_brief(dst),
            POS_NAMES.get(a.frm, a.frm), POS_NAMES.get(a.to, a.to))
    return "结束主阶段"


def describe_attack(game: Game, player: PlayerState, opt: AttackOption) -> str:
    """攻击选项的中文描述。"""
    ci = player.stage.get(opt.pos)
    try:
        facing = game.front_facing(player, opt.pos)
    except Exception:
        facing = None
    type_name = {ATK_FRONTAL: "正面攻击", ATK_SIDE: "侧击", ATK_DIRECT: "直接攻击"}[opt.atype]
    tail = ""
    if opt.atype == ATK_FRONTAL and facing is not None:
        tail = "（对位 %s，力量差 %+d）" % (
            card_brief(facing), getattr(ci, "power", 0) - getattr(facing, "power", 0))
    elif opt.atype == ATK_SIDE and facing is not None:
        tail = "（对位 %s；侧击不造成战斗伤害）" % card_brief(facing)
    return "%s 用 %s %s%s" % (POS_NAMES.get(opt.pos, opt.pos), card_brief(ci),
                              type_name, tail)
