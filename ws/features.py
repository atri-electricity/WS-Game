# -*- coding: utf-8 -*-
"""决策特征提取（纯标准库，无 numpy 依赖）。

把「局面 + 候选动作」编码成固定长度的浮点向量，供两类下游使用：

  1. 蒸馏打分模型：候选特征 -> 分数 -> argmax（替代启发式 if-else 直选）；
  2. LLM 教练 / 标注：特征向量可作为紧凑的局面摘要（配合 ws/legal.py 的
     describe() 文本描述一起塞进 prompt）。

设计要点：
  - 全局特征（global_features）一次提取、所有候选共享，避免重复计算与冗余存储；
  - 候选特征（main/attack_candidate_features）只含「与候选相关」的部分，
    训练时与全局特征拼接；
  - 特征命名与顺序一经确定不得随意改动（模型权重按位置对齐），
    只能追加到末尾并在权重文件里记录 dim；
  - 启发式先验（heur_*）把现有 AIController 的判断作为特征注入，
    使模型只需学习「相对启发式的修正量」，这是小模型能追上专家的关键；
  - 隐藏信息边界：对手手牌只取数量，不取内容（与 wsproto.projection_for 一致）。
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Sequence

from .game import ALL_STAGE, CENTER_STAGE, BACK_STAGE, FACING
from . import legal
from .legal import Action, AttackOption, KIND_PLAY, KIND_EVENT, KIND_ACT, KIND_MOVE, KIND_END

# ---------------------------------------------------------------- 维度声明
GLOBAL_NAMES = (
    "turn",
    "my_lv", "my_clock", "my_stock", "my_hand", "my_deck", "my_wr",
    "my_memory", "my_cx", "my_front", "my_back", "my_stage", "my_hand_max",
    "op_lv", "op_clock", "op_stock", "op_hand", "op_deck", "op_wr",
    "op_memory", "op_cx", "op_front", "op_back", "op_stage",
    "d_lv", "d_clock", "d_stock", "d_hand", "d_stage",
    "is_first_turn", "my_deck_low",
    # --- v3 补齐：质量特征的名字（当初只在 global_features 里加了值、漏了名字）---
    "d_power", "my_power", "op_power",
    "lanes", "my_front_stand",
    "my_hand_avg_cost", "my_hand_avg_lv", "my_hand_climax_n",
    "my_deck_climax_n", "op_deck_climax_n",
    "my_stage_avg_lv", "op_stage_avg_lv",
    "my_combo_on_stage",
    # --- v4 追加：压缩率与区域风险（依据见 AI_EVALUATION.md §四）---
    # 这些量此前**完全没有进过特征**：AI 看不到压缩率、看不到费用区里堆了多少高潮、
    # 看不到洗牌后压缩率会变成什么，也看不到升级会把时钟区的高潮送进休息室。
    # 压缩率 = 牌库高潮密度，**越高越好**（对手造成 n 点伤害时从被伤害方牌库逐张翻，
    # 任何一张是高潮则整次伤害全取消），见 game.py::_deal_damage_impl。
    "my_comp", "op_comp", "comp_diff",
    "my_stock_climax_balance", "op_stock_climax_balance",
    "my_post_refresh_comp", "op_post_refresh_comp",
    "my_climax_area_n", "op_climax_area_n",
    "my_clock_climax", "op_clock_climax",
    "my_deck_nonclimax", "op_deck_nonclimax",
    # --- v5 追加：已授予能力（投资型操作）---
    # `extra_abilities` 的条数（场地 + 等级区 + 回忆区）；回合结束清空 = 「そのターン中」。
    "my_earned", "op_earned", "earned_diff",
)

MAIN_CAND_NAMES = (
    # 动作类型 one-hot（5）
    "k_play", "k_event", "k_act", "k_move", "k_end",
    # 目标枠位 one-hot（5）+ 派生（2）
    "pos0", "pos1", "pos2", "pos3", "pos4", "is_back_pos", "is_cover",
    # 对象卡属性（14）
    "c_lv", "c_cost", "c_power", "c_soul", "c_is_cx", "c_is_ev", "c_is_ch",
    "c_col_y", "c_col_g", "c_col_r", "c_col_b", "c_col_none",
    "c_combo", "c_trigger_n",
    # 对象卡能力/文本（4）
    "c_act_n", "c_auto_n", "c_text_len", "c_same_in_hand",
    # 费用与场面（5）
    "c_eff_cost", "c_cost_gap", "src_power", "src_is_rest", "src_pos_back",
    # 对位关系（3）
    "facing_exists", "facing_power", "facing_diff",
    # 启发式先验（7）
    "heur_value", "heur_prio", "heur_combo", "heur_brain", "heur_support",
    "heur_backcombo", "heur_act_worth",
    # --- v2 追加：残差与上下文特征（不得插入到上方，保持旧位置不变）---
    "heur_is_choice",           # 该候选是否就是启发式会选的那个（残差学习核心）
    "heur_front_unsafe",        # _front_unsafe(ci)：前排站不稳（启发式据此放后排）
    "heur_value_alt",           # 互补价值：前排候选给 _back_value，后排候选给 _char_value
    "target_power",             # 目标枠现有角色的力量（覆盖决策）
    "target_char_value",        # 目标枠现有角色的 _char_value（覆盖收益对比）
    "n_open_front", "n_open_back",
    "is_first_turn_rule",       # 先手第一回合且前排已有角色（启发式硬规则）
    "same_cid_on_stage",
)

ATK_CAND_NAMES = (
    # 攻击枠位 one-hot（3）
    "pos0", "pos1", "pos2",
    # 攻击类型 one-hot（3）
    "t_frontal", "t_side", "t_direct",
    # 攻击者（7）
    "my_power", "my_soul", "my_lv", "my_cost", "my_markers", "my_is_combo",
    "my_extra_ab",
    # 对位（7）
    "facing_exists", "facing_power", "facing_soul", "facing_lv", "facing_diff",
    "facing_rest", "facing_is_reverse",
    # 我方其他前排（2）
    "other_front_max_power", "other_standing_front",
    # 对手情报（5）
    "op_stock", "op_clock", "op_lv", "op_hand", "op_clock_pressure",
    "lethal_now", "dmg_after",
    # --- v2 追加 ---
    "heur_is_choice",           # 是否启发式会选的攻击选项
    "facing_beat_margin",       # 力量差是否足以击倒对位（>=0 即能赢战斗）
    "my_power_vs_other_max",    # 本人力量与我方其他前排最高力量之差
)

GLOBAL_DIM = len(GLOBAL_NAMES)
MAIN_CAND_DIM = len(MAIN_CAND_NAMES)
ATK_CAND_DIM = len(ATK_CAND_NAMES)


# ---------------------------------------------------------------- 小工具
def _f(x, scale: float) -> float:
    """数值归一化：x / scale，异常回 0。"""
    try:
        return round(float(x) / scale, 4)
    except Exception:
        return 0.0


def _b(x) -> float:
    return 1.0 if x else 0.0


def _one(pos: int, i: int) -> float:
    return 1.0 if pos == i else 0.0


def _card(ci):
    return getattr(ci, "card", None)


def _earned_count(p) -> float:
    """一方「已授予能力/标记」的总条数（场地 5 枠 + 等级区 + 回忆区，均在公开区域）。"""
    n = 0
    for ci in (getattr(p, "stage", None) or {}).values():
        if ci is not None:
            n += len(getattr(ci, "extra_abilities", None) or [])
    for z in ("level", "memory"):
        for ci in (getattr(p, z, None) or []):
            n += len(getattr(ci, "extra_abilities", None) or [])
    return float(n)


def _text_len(ci) -> int:
    c = _card(ci)
    return len(getattr(c, "text", "") or "") if c is not None else 0


def _abi_count(ci, kind: str) -> int:
    c = _card(ci)
    if c is None:
        return 0
    return sum(1 for ab in (getattr(c, "abilities", None) or [])
               if getattr(ab, "kind", "") == kind)


# ---------------------------------------------------------------- 全局特征
def global_features(game, player) -> List[float]:
    """双方公开局面 + 我方私有信息（对手手牌仅数量）。"""
    opp = game.other(player) if hasattr(game, "other") else getattr(player, "opponent", None)
    if opp is None:
        opp = player
    my_front = sum(1 for p in CENTER_STAGE if player.stage.get(p) is not None)
    my_back = sum(1 for p in BACK_STAGE if player.stage.get(p) is not None)
    op_front = sum(1 for p in CENTER_STAGE if opp.stage.get(p) is not None)
    op_back = sum(1 for p in BACK_STAGE if opp.stage.get(p) is not None)

    def _lv(pl):
        try:
            return pl.level_number
        except Exception:
            return len(getattr(pl, "level", []) or [])

    my_lv, op_lv = _lv(player), _lv(opp)
    my_deck = len(getattr(player, "deck", []) or [])
    is_first_turn = 1.0 if (getattr(game, "turn_count", 1) == 1
                            and getattr(game, "turn_player", None) is player) else 0.0
    # ---- v3「质量」特征的计算（见下方列表末尾）----
    def _pw_of(pl):
        try:
            return sum(int(getattr(c, "power", 0) or 0)
                       for c in pl.all_stage_chars())
        except Exception:
            return 0

    my_pw, op_pw = _pw_of(player), _pw_of(opp)
    lanes = 0
    my_front_stand = 0
    try:
        for _p in CENTER_STAGE:
            _m = player.stage.get(_p)
            _o = opp.stage.get(_p)
            if _m is not None and getattr(_m, "state", "") == "stand":
                my_front_stand += 1
            if _m is None and _o is None:
                continue
            if _o is None:
                lanes += 1
            elif _m is None:
                lanes -= 1
            else:
                _mp = int(getattr(_m, "power", 0) or 0)
                _op2 = int(getattr(_o, "power", 0) or 0)
                if _mp > _op2:
                    lanes += 1
                elif _mp < _op2:
                    lanes -= 1
    except Exception:
        pass

    def _avg(seq):
        seq = [v for v in seq if v is not None]
        return (sum(seq) / len(seq)) if seq else 0.0

    try:
        _hand = list(player.hand)
        my_hand_avg_cost = _avg([int(getattr(c.card, "cost", 0) or 0)
                                 for c in _hand])
        my_hand_avg_lv = _avg([int(getattr(c.card, "level", 0) or 0)
                               for c in _hand])
        my_hand_climax = sum(1 for c in _hand
                             if getattr(c.card, "is_climax", False))
    except Exception:
        my_hand_avg_cost = my_hand_avg_lv = 0.0
        my_hand_climax = 0
    try:
        my_deck_climax = sum(1 for c in player.deck
                             if getattr(c.card, "is_climax", False))
    except Exception:
        my_deck_climax = 0
    try:
        op_deck_climax = sum(1 for c in opp.deck
                             if getattr(c.card, "is_climax", False))
    except Exception:
        op_deck_climax = 0
    try:
        my_stage_avg_lv = _avg([int(getattr(c.card, "level", 0) or 0)
                                for c in player.all_stage_chars()])
    except Exception:
        my_stage_avg_lv = 0.0
    try:
        op_stage_avg_lv = _avg([int(getattr(c.card, "level", 0) or 0)
                                for c in opp.all_stage_chars()])
    except Exception:
        op_stage_avg_lv = 0.0
    my_combo_on_stage = 0
    try:
        for _c in player.all_stage_chars():
            for _ab in getattr(_c.card, "abilities", None) or []:
                if "OnSpecificClimaxPlay" in (getattr(_ab, "trigger", "") or ""):
                    my_combo_on_stage = 1
                    break
            if my_combo_on_stage:
                break
    except Exception:
        pass

    # ---- v4：压缩率与区域风险（依据见 AI_EVALUATION.md §四）----
    # 全部从 PlayerState 直接读，无需构造 GameView。
    def _comp(pl) -> float:
        """压缩率 = 牌库高潮密度。**越高越好**：对手造成伤害时从被伤害方牌库逐张翻，
        任何一张是高潮则整次伤害全部取消（game.py::_deal_damage_impl）。"""
        try:
            tot = len(getattr(pl, "deck", []) or [])
            if tot <= 0:
                return 0.0
            cl = sum(1 for c in pl.deck
                     if getattr(getattr(c, "card", None), "is_climax", False))
            return cl / float(tot)
        except Exception:
            return 0.0

    def _nonclimax(pl) -> float:
        try:
            return float(sum(1 for c in (getattr(pl, "deck", []) or [])
                             if not getattr(getattr(c, "card", None), "is_climax", False)))
        except Exception:
            return 0.0

    def _stock_balance(pl) -> float:
        """费用区 #非高潮 − #高潮。

        触发检查翻出的卡默认正面朝下进费用区，**高潮也进**（高潮没有触发图标，
        不会被 treasure→手 / chance→休息室 移走）。因此翻到非高潮提高压缩率，
        翻到高潮反而降低压缩率 —— 费用区对压缩率的符号取决于其内容。
        """
        try:
            up = dn = 0
            for c in (getattr(pl, "stock", []) or []):
                if getattr(getattr(c, "card", None), "is_climax", False):
                    dn += 1
                else:
                    up += 1
            return float(up - dn)
        except Exception:
            return 0.0

    def _post_refresh_comp(pl) -> float:
        """洗牌后预期压缩率 = 休息室高潮 / 休息室总数。

        洗牌只把 waiting_room 洗回牌库（climax_area 不参与），所以洗牌的真正代价
        是压缩率被重置成这个值 —— 罚血（牌库顶 1 张进时钟）只是次要影响。
        """
        try:
            wr = list(getattr(pl, "waiting_room", []) or [])
            if not wr:
                return 0.0
            cl = sum(1 for c in wr
                     if getattr(getattr(c, "card", None), "is_climax", False))
            return cl / float(len(wr))
        except Exception:
            return 0.0

    def _count_climax(seq) -> float:
        try:
            return float(sum(1 for c in (seq or [])
                             if getattr(getattr(c, "card", None), "is_climax", False)))
        except Exception:
            return 0.0

    my_comp_v = _comp(player)
    op_comp_v = _comp(opp)
    earned_mine = _earned_count(player)
    earned_opp = _earned_count(opp)

    feat = [
        _f(getattr(game, "turn_count", 0), 10.0),
        _f(my_lv, 3.0),
        _f(len(getattr(player, "clock", []) or []), 7.0),
        _f(len(getattr(player, "stock", []) or []), 10.0),
        _f(len(getattr(player, "hand", []) or []), 8.0),
        _f(my_deck, 20.0),
        _f(len(getattr(player, "waiting_room", []) or []), 20.0),
        _f(len(getattr(player, "memory", []) or []), 3.0),
        _f(len(getattr(player, "climax_area", []) or []), 1.0),
        _f(my_front, 3.0),
        _f(my_back, 2.0),
        _f(my_front + my_back, 5.0),
        _f(getattr(player, "max_hand_size", 7), 8.0),
        _f(op_lv, 3.0),
        _f(len(getattr(opp, "clock", []) or []), 7.0),
        _f(len(getattr(opp, "stock", []) or []), 10.0),
        _f(len(getattr(opp, "hand", []) or []), 8.0),
        _f(len(getattr(opp, "deck", []) or []), 20.0),
        _f(len(getattr(opp, "waiting_room", []) or []), 20.0),
        _f(len(getattr(opp, "memory", []) or []), 3.0),
        _f(len(getattr(opp, "climax_area", []) or []), 1.0),
        _f(op_front, 3.0),
        _f(op_back, 2.0),
        _f(op_front + op_back, 5.0),
        _f(my_lv - op_lv, 3.0),
        _f(len(getattr(player, "clock", []) or []) - len(getattr(opp, "clock", []) or []), 7.0),
        _f(len(getattr(player, "stock", []) or []) - len(getattr(opp, "stock", []) or []), 10.0),
        _f(len(getattr(player, "hand", []) or []) - len(getattr(opp, "hand", []) or []), 8.0),
        _f(my_front + my_back - op_front - op_back, 5.0),
        is_first_turn,
        _b(my_deck <= 6),
        # ---- v3「质量」特征 ----------------
        # 上面 31 维全是**数量**（几个、几张）：3000 局加到 10000 局 val_acc 不涨
        # （0.6566 → 0.6526），信息量饱和在 ~0.65。下面这些是「质量」——力量、
        # 对位胜负、压缩率、联动，用来区分「张数相同、局面质量不同」。
        _f(my_pw - op_pw, 20000.0),
        _f(my_pw, 20000.0),
        _f(op_pw, 20000.0),
        _f(lanes, 3.0),
        _f(my_front_stand, 3.0),
        _f(my_hand_avg_cost, 3.0),
        _f(my_hand_avg_lv, 3.0),
        _f(my_hand_climax, 4.0),
        _f(my_deck_climax, 8.0),
        _f(op_deck_climax, 8.0),
        _f(my_stage_avg_lv, 3.0),
        _f(op_stage_avg_lv, 3.0),
        _b(my_combo_on_stage),
        # ---- v4：压缩率与区域风险 ----
        _f(my_comp_v, 0.2),
        _f(op_comp_v, 0.2),
        _f(my_comp_v - op_comp_v, 0.2),
        _f(_stock_balance(player), 8.0),
        _f(_stock_balance(opp), 8.0),
        _f(_post_refresh_comp(player), 0.2),
        _f(_post_refresh_comp(opp), 0.2),
        _f(_count_climax(getattr(player, "climax_area", []) or []), 2.0),
        _f(_count_climax(getattr(opp, "climax_area", []) or []), 2.0),
        _f(_count_climax(getattr(player, "clock", []) or []), 3.0),
        _f(_count_climax(getattr(opp, "clock", []) or []), 3.0),
        _f(_nonclimax(player), 20.0),
        _f(_nonclimax(opp), 20.0),
        # ---- v5：已授予能力（投资型操作）----
        # 前四代特征都是「现在有什么」；这一代是「**未来**多了什么」——
        # `extra_abilities` 由 GainAbility/GainSpecialEffect 挂上、回合结束清空
        #（即「そのターン中」）。缺了它，价值模型对「投资未来」的操作完全无感。
        _f(earned_mine, 3.0),
        _f(earned_opp, 3.0),
        _f(earned_mine - earned_opp, 3.0),
    ]
    # 这个 assert 是有代价换来的：GLOBAL_NAMES 曾长期与实际返回长度不一致（31 vs 44），
    # 而 global_features 没有断言，导致不一致一直没被发现。加上它，以后加特征时
    # 忘了同步 GLOBAL_NAMES 会立刻报错，而不是安静地产生错位的 feature_names。
    assert len(feat) == GLOBAL_DIM, (len(feat), GLOBAL_DIM)
    return feat


# ---------------------------------------------------------------- 启发式先验
def _heur_prior(game, player, a: Action, ai) -> Dict[str, float]:
    """现有启发式对该候选的评分（作为特征，让模型学「修正量」而非从零学）。

    ai 为 AIController 实例或 None；缺失时全部返回 0（模型仍可用其余特征）。
    """
    out = {"value": 0.0, "prio": 0.0, "combo": 0.0, "brain": 0.0,
           "support": 0.0, "backcombo": 0.0, "act": 0.0,
           "front_unsafe": 0.0, "value_alt": 0.0}
    if ai is None:
        return out

    def call(name, *args, default=None):
        fn = getattr(ai, name, None)
        if fn is None:
            return default
        try:
            return fn(*args)
        except Exception:
            return default

    ci = legal.action_card(player, a)
    is_front_target = a.kind in (KIND_PLAY,) and a.pos in CENTER_STAGE

    if a.kind == KIND_PLAY and ci is not None:
        if is_front_target:
            out["value"] = float(call("_char_value", ci, default=0) or 0)
        else:
            out["value"] = float(call("_back_value", ci, default=0) or 0)
        out["front_unsafe"] = _b(call("_front_unsafe", ci, default=False))
        out["value_alt"] = float(call("_back_value" if is_front_target else "_char_value",
                                      ci, default=0) or 0)
        out["combo"] = _b(call("_has_combo_ability", ci, default=False))
        out["brain"] = _b(call("_is_brainstorm", ci, default=False))
        out["support"] = _b(call("_is_support", ci, default=False))
        out["backcombo"] = _b(call("_is_back_combo", ci, default=False))
        for key in ("play", "front" if is_front_target else "back", "center",
                    "keep" if not is_front_target else "attack"):
            out["prio"] += float(call("_prio", ci, key, 0, default=0) or 0)
    elif a.kind == KIND_EVENT and ci is not None:
        out["value"] = float(call("_event_value", ci, default=0) or 0)
    elif a.kind == KIND_ACT:
        src = legal.action_stage_char(player, a)
        if src is not None:
            out["value"] = float(call("_char_value", src, default=0) or 0)
            acts = legal._all_act_abilities(src)
            if 0 <= a.ab_idx < len(acts):
                out["act"] = _b(call("_act_worth", src, acts[a.ab_idx], default=False))
    elif a.kind == KIND_MOVE:
        src = legal.action_stage_char(player, a)
        if src is not None:
            out["value"] = float(call("_char_value", src, default=0) or 0)
    return out


# ---------------------------------------------------------------- 主阶段候选特征
def main_candidate_features(game, player, a: Action, ai=None,
                            heur_key: Optional[str] = None) -> List[float]:
    """单个主阶段候选的特征向量（维度 = MAIN_CAND_DIM）。"""
    ci = legal.action_card(player, a)
    src = legal.action_stage_char(player, a)
    card = _card(ci) if ci is not None else _card(src)

    # 目标枠位（play 用 pos；move 用 to；其余 -1）
    if a.kind == KIND_PLAY:
        pos = a.pos
    elif a.kind == KIND_MOVE:
        pos = a.to
    else:
        pos = -1

    is_cover = 0.0
    if a.kind == KIND_PLAY and 0 <= a.pos <= 4 and player.stage.get(a.pos) is not None:
        is_cover = 1.0

    # 对位关系（只对前排 play 有意义）
    facing_exists = 0.0
    facing_power = 0.0
    facing_diff = 0.0
    if a.kind == KIND_PLAY and a.pos in FACING:
        try:
            fac = game.front_facing(player, a.pos)
        except Exception:
            fac = None
        if fac is not None:
            facing_exists = 1.0
            facing_power = _f(getattr(fac, "power", 0), 10000.0)
            my_p = getattr(ci, "power", 0) if ci is not None else 0
            facing_diff = _f(my_p - getattr(fac, "power", 0), 5000.0)

    # 卡属性
    if card is not None:
        c_lv = _f(getattr(card, "level", 0), 3.0)
        c_cost = _f(getattr(card, "cost", 0), 5.0)
        c_power = _f(getattr(ci if ci is not None else src, "power", 0), 10000.0)
        c_soul = _f(getattr(ci if ci is not None else src, "soul", 0), 5.0)
        c_is_cx = _b(card.is_climax)
        c_is_ev = _b(card.is_event)
        c_is_ch = _b(card.is_character)
        col = str(getattr(card, "color", "") or "")
        c_col_y = _b(col == "Y")
        c_col_g = _b(col == "G")
        c_col_r = _b(col == "R")
        c_col_b = _b(col == "B")
        c_col_none = _b(col == "")
        c_combo = _b(getattr(card, "combo", ""))
        c_trig = _f(len(getattr(card, "triggers", None) or []), 3.0)
        c_act_n = _f(_abi_count(ci if ci is not None else src, "act"), 3.0)
        c_auto_n = _f(_abi_count(ci if ci is not None else src, "auto"), 3.0)
        c_text_len = _f(_text_len(ci if ci is not None else src), 200.0)
        same = sum(1 for x in player.hand
                   if getattr(_card(x), "card_id", None) == getattr(card, "card_id", None))
        c_same = _f(max(0, same - 1), 4.0)
        base_cost = getattr(card, "cost", 0)
    else:
        c_lv = c_cost = c_power = c_soul = 0.0
        c_is_cx = c_is_ev = c_is_ch = 0.0
        c_col_y = c_col_g = c_col_r = c_col_b = 0.0
        c_col_none = 1.0
        c_combo = c_trig = c_act_n = c_auto_n = c_text_len = c_same = 0.0
        base_cost = 0

    eff_cost = 0.0
    gap = 0.0
    if ci is not None and a.kind in (KIND_PLAY, KIND_EVENT):
        try:
            eff_cost = _f(game.effective_hand_cost(player, ci), 5.0)
            gap = _f(len(player.stock) - game.effective_hand_cost(player, ci), 10.0)
        except Exception:
            eff_cost = _f(base_cost, 5.0)

    src_power = _f(getattr(src, "power", 0), 10000.0) if src is not None else 0.0
    src_rest = _b(getattr(src, "state", "") != "stand") if src is not None else 0.0
    src_back = _b(a.kind == KIND_MOVE and a.frm in BACK_STAGE)

    h = _heur_prior(game, player, a, ai)

    # ---- v2 上下文/残差特征 ----
    # `is_heur`：「这个候选是不是启发式专家选的」—— **标签的直接泄漏**。
    # 有它时模型只要给这一维学个正权重就能 100% 复现专家（实测 val_acc=1.000），
    # 学到的是「专家选了什么」而不是「什么通向胜利」，于是 distill vs ai 只有
    # 53.8% —— 那只是手工评分的一个副本。默认置 0（保留维度，旧模型文件仍能
    # 加载），需要复现旧行为时设 WS_FEAT_HEUR=1。
    is_heur = 0.0
    if os.environ.get("WS_FEAT_HEUR") == "1" and heur_key is not None \
            and a.key == heur_key:
        is_heur = 1.0
    target_ci = player.stage.get(pos) if 0 <= pos <= 4 else None
    target_power = (_f(getattr(target_ci, "power", 0), 10000.0)
                    if target_ci is not None else 0.0)
    target_cv = 0.0
    if target_ci is not None:
        fn = getattr(ai, "_char_value", None) if ai is not None else None
        if fn is not None:
            try:
                target_cv = round(float(fn(target_ci)) / 1000.0, 4)
            except Exception:
                target_cv = 0.0
    n_open_front = float(sum(1 for p in CENTER_STAGE if player.stage.get(p) is None))
    n_open_back = float(sum(1 for p in BACK_STAGE if player.stage.get(p) is None))
    first_turn_rule = 0.0
    try:
        if int(getattr(game, "turn_count", 0)) == 1 and game.turn_player is player:
            _fc = sum(1 for p in CENTER_STAGE if player.stage.get(p) is not None)
            first_turn_rule = 1.0 if _fc >= 1 else 0.0
    except Exception:
        first_turn_rule = 0.0
    same_on_stage = 0.0
    if card is not None:
        _cid = getattr(card, "card_id", "")
        try:
            same_on_stage = 1.0 if any(
                getattr(_card(c), "card_id", None) == _cid
                for c in player.all_stage_chars()) else 0.0
        except Exception:
            same_on_stage = 0.0

    feat = [
        # 动作类型
        _b(a.kind == KIND_PLAY), _b(a.kind == KIND_EVENT), _b(a.kind == KIND_ACT),
        _b(a.kind == KIND_MOVE), _b(a.kind == KIND_END),
        # 枠位
        _one(pos, 0), _one(pos, 1), _one(pos, 2), _one(pos, 3), _one(pos, 4),
        _b(pos in BACK_STAGE), is_cover,
        # 卡属性
        c_lv, c_cost, c_power, c_soul, c_is_cx, c_is_ev, c_is_ch,
        c_col_y, c_col_g, c_col_r, c_col_b, c_col_none, c_combo, c_trig,
        # 能力/文本
        c_act_n, c_auto_n, c_text_len, c_same,
        # 费用与场面
        eff_cost, gap, src_power, src_rest, src_back,
        # 对位
        facing_exists, facing_power, facing_diff,
        # 启发式先验（value 缩放到与其它特征同量级）
        round(h["value"] / 1000.0, 4), round(h["prio"] / 50.0, 4),
        h["combo"], h["brain"], h["support"], h["backcombo"], h["act"],
        # v2
        is_heur, h["front_unsafe"], round(h["value_alt"] / 1000.0, 4),
        target_power, target_cv, n_open_front, n_open_back,
        first_turn_rule, same_on_stage,
    ]
    assert len(feat) == MAIN_CAND_DIM, (len(feat), MAIN_CAND_DIM)
    return feat


# ---------------------------------------------------------------- 攻击候选特征
def attack_candidate_features(game, player, opt: AttackOption, ai=None,
                              heur_key: Optional[str] = None) -> List[float]:
    """单个攻击宣言候选的特征向量（维度 = ATK_CAND_DIM）。"""
    opp = game.other(player)
    ci = player.stage.get(opt.pos)
    try:
        fac = game.front_facing(player, opt.pos)
    except Exception:
        fac = None

    my_power = getattr(ci, "power", 0) if ci is not None else 0
    my_soul = getattr(ci, "soul", 0) if ci is not None else 0
    fac_power = getattr(fac, "power", 0) if fac is not None else 0

    others = [player.stage.get(p) for p in CENTER_STAGE
              if p != opt.pos and player.stage.get(p) is not None]
    other_max = max([getattr(c, "power", 0) for c in others], default=0)
    other_standing = sum(1 for c in others if getattr(c, "state", "") == "stand")

    op_clock = len(getattr(opp, "clock", []) or [])
    is_combo = 0.0
    extra_ab = 0
    if ci is not None:
        extra_ab = len(getattr(ci, "extra_abilities", None) or [])
        if ai is not None:
            fn = getattr(ai, "_has_combo_ability", None)
            if fn is not None:
                try:
                    is_combo = _b(fn(ci))
                except Exception:
                    is_combo = 0.0
        else:
            is_combo = _b(getattr(_card(ci), "combo", ""))

    # 伤害推进：本次攻击能推进的时钟量（粗略，仅作特征）
    dmg_after = my_soul if opt.atype in (legal.ATK_FRONTAL, legal.ATK_DIRECT) else 1
    pressure = min(1.5, (op_clock + dmg_after) / 7.0)

    feat = [
        _one(opt.pos, 0), _one(opt.pos, 1), _one(opt.pos, 2),
        _b(opt.atype == legal.ATK_FRONTAL), _b(opt.atype == legal.ATK_SIDE),
        _b(opt.atype == legal.ATK_DIRECT),
        _f(my_power, 10000.0), _f(my_soul, 5.0),
        _f(getattr(_card(ci), "level", 0) if ci is not None else 0, 3.0),
        _f(getattr(_card(ci), "cost", 0) if ci is not None else 0, 5.0),
        _f(len(getattr(ci, "markers", None) or []) if ci is not None else 0, 3.0),
        is_combo, _f(extra_ab, 3.0),
        _b(fac is not None), _f(fac_power, 10000.0),
        _f(getattr(fac, "soul", 0) if fac is not None else 0, 5.0),
        _f(getattr(_card(fac), "level", 0) if fac is not None else 0, 3.0),
        _f(my_power - fac_power, 5000.0),
        _b(fac is not None and getattr(fac, "state", "") == "rest"),
        _b(fac is not None and getattr(fac, "state", "") == "reverse"),
        _f(other_max, 10000.0), _f(other_standing, 3.0),
        _f(len(getattr(opp, "stock", []) or []), 10.0),
        _f(op_clock, 7.0),
        _f(opp.level_number if hasattr(opp, "level_number") else len(getattr(opp, "level", []) or []), 3.0),
        _f(len(getattr(opp, "hand", []) or []), 8.0),
        round(pressure, 4),
        _b(op_clock >= 5),
        _f(dmg_after, 5.0),
        # v2
        # 同 main：默认不泄漏「是不是专家选的」（设 WS_FEAT_HEUR=1 可恢复）
        (1.0 if (os.environ.get("WS_FEAT_HEUR") == "1" and heur_key is not None
                 and opt.key == heur_key) else 0.0),
        _b(fac is not None and (my_power - fac_power) >= 0),
        _f(my_power - other_max, 10000.0),
    ]
    assert len(feat) == ATK_CAND_DIM, (len(feat), ATK_CAND_DIM)
    return feat


# ---------------------------------------------------------------- 决策记录
def record_main_decision(game, player, actions: Sequence[Action],
                         chosen_idx: int, ai=None,
                         heur_key: Optional[str] = None) -> dict:
    """构造一条主阶段决策记录（供 jsonl 落盘）。

    只存「全局特征一份 + 每个候选的候选特征」，训练时拼接，避免冗余。
    """
    return {
        "point": "main",
        # 做这个决策的是哪一方（A/B）。没有它就**无法按胜负加权** —— 价值学习的
        # 标签是「哪个选择通向胜利」，而胜负是整局的结果，必须知道这条决策属于谁。
        "side": getattr(player, "name", ""),
        "turn": int(getattr(game, "turn_count", 0)),
        "g": global_features(game, player),
        "cands": [{"k": a.key,
                   "f": main_candidate_features(game, player, a, ai, heur_key)}
                  for a in actions],
        "chosen": int(chosen_idx),
        "chosen_key": actions[chosen_idx].key if 0 <= chosen_idx < len(actions) else "",
    }


def record_attack_decision(game, player, options: Sequence[AttackOption],
                           chosen_idx: int, ai=None,
                           heur_key: Optional[str] = None) -> dict:
    """构造一条攻击宣言决策记录。"""
    return {
        "point": "attack",
        "side": getattr(player, "name", ""),
        "turn": int(getattr(game, "turn_count", 0)),
        "g": global_features(game, player),
        "cands": [{"k": o.key,
                   "f": attack_candidate_features(game, player, o, ai, heur_key)}
                  for o in options],
        "chosen": int(chosen_idx),
        "chosen_key": options[chosen_idx].key if 0 <= chosen_idx < len(options) else "",
    }
