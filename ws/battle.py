# -*- coding: utf-8 -*-
"""Turn flow and battle system for Weiss Schwarz."""
from __future__ import annotations
from typing import List, Optional

from .game import Game, PlayerState, CardInstance, ALL_STAGE, CENTER_STAGE, BACK_STAGE, FACING
from .abilities import (trigger_auto, trigger_auto_merged, refresh_continuous,
                        play_event_ability, use_act_ability,
                        act_abilities_of, _collect_pending, _execute_entry, do_standby_effect,
                        _global_lv_cant_stand_levels)
import re
from .card import Step          # [NIK-46b] shot（射）分支挂 ShotTrigger 需要（原先 NameError）
from .effects import (EffectContext, execute, _eval, _num, _icons_of, _all_player_cards,
                        slot_label_of)

# 触发图标中文名（用于反击确认窗展示对方的触发结果）
_TRIGGER_CN = {
    "soul": "魂 +1", "doublesoul": "魂 +2", "return": "风（选1回手）",
    "wind": "风（选1回手）", "lonewind": "风（选1回手）", "shot": "射（取消时烧1）",
    "treasure": "宝（回收）", "bag": "袋（堆费）", "gate": "门（回收高潮）",
    "standby": "待机（横置上场）", "draw": "抽（抽1）", "book": "书",
    "salvage": "回收（控室角色回手）", "comeback": "回收（控室角色回手）",
    "focus": "聚焦（事件/0费回手）",
    "bounce": "跳返（对方回手）",
    "choice": "选（魂触发收回/进费）",
    "pool": "袋（堆费）",
    "discovery": "发现（公开选回手）", "chance": "机会（自进休息室）",
}


# ---------------------------------------------------------------------------
# main turn flow
# ---------------------------------------------------------------------------

def _pause_wait(game: Game):
    """暂停检查：暂停时等待恢复（对局级，任何阶段/步骤处即时生效）。"""
    while getattr(game, "paused", False):
        import time
        time.sleep(0.15)


def _cleanup_turn_extra(ci: CardInstance, decrement: bool):
    """回合结束清理 until-end-of-turn 的 extra_abilities（统一规则，供结束阶段与
    play_turn 尾部两处清理点调用）：
    - 「次の相手のターンの終わりまで」跨回合免疫（NoSelfDamageInBattle /
      ImmuneToOpponentEffectDamage 标记，_immune_ttl=2）：ttl>0 时保留该标记，
      decrement（play_turn 尾部/回合真正切换）时 ttl 递减——授予回合结束保留
      （2→1），对方回合结束清除（1→0），恰好覆盖「下一对方回合结束」。
    - 结束阶段清理（decrement=False）仅保留、不递减，避免同回合递减两次。
    - 后列直接攻击许可（BackRowDirectAttack「そのターン中」）当回合有效，统一清除。"""
    imm = [e for e in getattr(ci, "extra_abilities", None) or []
           if getattr(e, "op", None) == "GainSpecialEffect"
           and "ImmuneToOpponentEffectDamage" in (getattr(e, "args", None) or [])]
    ttl = getattr(ci, "_immune_ttl", 0)
    if ttl > 0 and decrement:
        ttl -= 1
    ci._immune_ttl = ttl
    # 「次の相手のターンの終わりまで」付与能力（EncoreAbility/GainAbility，_until_opp_ttl=2）：
    # 与免疫同周期——授予回合结束保留（2→1），对方回合结束清除（1→0）
    grants = [e for e in getattr(ci, "extra_abilities", None) or []
              if getattr(e, "_until_opp_ttl", 0) > 0]
    if decrement:
        for e in grants:
            e._until_opp_ttl = getattr(e, "_until_opp_ttl", 0) - 1
    grants = [e for e in grants if getattr(e, "_until_opp_ttl", 0) > 0]
    keep = (imm if ttl > 0 else []) + grants
    ci.extra_abilities = keep
    ci._backrow_direct_ok = False


def play_turn(game: Game, controller):
    # 暂停检查：暂停时等待恢复（对局级暂停，任何阶段开始处即时生效）
    _pause_wait(game)
    # ターン開始リセット：退場原因の判定用（直前ターンの効果実行者/理由を引きずらない）
    game._effect_actor = None
    game._retire_reason = None
    p = game.turn_player
    opp = game.other(p)
    # 第1ターンの始め：先手玩家第一回合开始时，休息室中带该触发的能力发动
    # （如 RZ/S132-096 感情の共有 スバル：控え室にこのカードがあるなら手札に戻してよい）
    if game.turn_count == 1:
        for ci in list(p.waiting_room):
            trigger_auto(game, p, "OnFirstTurnStart", source=ci, controller=controller)
    # 角色从舞台进入休息室（任何时机）：再演与退场效果事件入队自选顺序
    game._on_stage_leaves = lambda ci: _queue_retire_events(game, ci)
    game._flush_events = lambda: _flush_event_queue(game)
    game.phase = "stand"
    _stand_phase(game, p)
    if game.game_over():
        return
    _flush_event_queue(game)
    game.phase = "draw"
    _draw_phase(game, p)
    if game.game_over():
        return
    _flush_event_queue(game)
    game.phase = "clock"
    _clock_phase(game, p, controller)
    if game.game_over():
        return
    _flush_event_queue(game)
    game.phase = "main"
    game.log("[主要阶段]")
    trigger_auto(game, p, "StartMyMainPhase", source=None, controller=controller,
                 include_memory=True)
    # [AUD1-5] 「メインフェイズの始め」型アラーム（クロックの一番上のカード）
    try:
        if p.clock:
            trigger_auto(game, p, "Alarm", source=p.clock[-1], controller=controller,
                         extra={"alarm_timing": "main"})
    except Exception:
        pass
    # 「相手のメインフェイズの始めに」（CSM/S96-043 等）：同一时点给对方玩家侧广播
    try:
        _opp_ctrl = (getattr(game, "controller_p2", None) if opp is game.players[1]
                     else getattr(game, "controller_p1", None))
        trigger_auto(game, opp, "StartOpponentMainPhase", source=None,
                     controller=_opp_ctrl, include_memory=True)
    except Exception:
        pass
    _shift_phase(game, p, controller)
    if game.game_over():
        return
    controller.do_main_phase(game, p)
    if game.game_over():
        return
    _flush_event_queue(game)
    # 効果「あなたのメインフェイズを終了しアンコールステップに進む」（EndMainPhase，
    # RZ/S132-047 等）：跳过高潮阶段（含アラーム）与攻击阶段，直接进入再演阶段
    skip_to_encore = bool(getattr(p, "_end_main_phase", False))
    if skip_to_encore:
        game.log("[效果] 主阶段提前结束，直接进入再演阶段")
    else:
        game.phase = "climax"
        _alarm_phase(game, p, controller)
        if game.game_over():
            return
        controller.do_climax_phase(game, p)
        if game.game_over():
            return
        _flush_event_queue(game)
        game.phase = "attack"
        _attack_phase(game, p, controller)
        if game.game_over():
            return
        _flush_event_queue(game)
    game.phase = "encore"
    _encore_phase(game, p, controller)
    if game.game_over():
        return
    _flush_event_queue(game)
    game.phase = "end"
    _end_phase(game, p)
    if game.game_over():
        return
    _flush_event_queue(game)
    # cleanup turn state: "until end of turn" effects (power/soul/level bonuses,
    # gained abilities, etc.) expire for BOTH players -- e.g. a backup (助太刀)
    # played during the opponent's attack buffs the defender for that turn only
    # [JP375] 追加回合（ExtraTurn）**不是回合切换**：同一玩家的额外回合结束时，
    #   「次の相手のターンの終わりまで」的跨回合期限不该被消耗一次 —— 否则会提前
    #   一整个对方回合失效（`_probe_jp374.py` F 节实测：授予回合 2→1、追加回合结束
    #   1→0 ⇒ 对方回合里限制已经消失）。「そのターン中」的加成仍照常清零。
    _extra_turn_end = bool(getattr(game, "extra_turn_pending", False))
    for pl in (p, opp):
        for ci in pl.all_stage_chars():
            ci.attacked = False
            ci.attacking = False
            ci.used_this_turn = False
            if getattr(ci, "_opp_bonus_ttl", 0) > 0 and not _extra_turn_end:
                ci._opp_bonus_ttl -= 1
            if getattr(ci, "_opp_bonus_ttl", 0) <= 0:
                ci.power_opp_bonus = 0
                ci.soul_opp_bonus = 0
                ci.level_opp_bonus = 0
            ci.power_bonus = 0
            ci.soul_bonus = 0
            ci.level_bonus = 0
            _cleanup_turn_extra(ci, decrement=not _extra_turn_end)
            ci.cont_power = 0
            ci.cont_soul = 0
            ci.played_this_turn = False
            # [JP538] 效果登场标记（`RZ/S116-010` 双源限制句）同样按回合清零
            ci.entered_by_effect_this_turn = False
        # 「そのメインフェイズ中、控え室からプレイしてよい」的卡若主阶段内未打：
        # 移入手牌的临时窗口过期 → 送回控え室（BD/W95-107 PlayFromWRNoColor）
        for ci in list(pl.hand):
            if any(getattr(e, "op", None) == "GainSpecialEffect"
                   and "wr_origin" in (getattr(e, "args", None) or [])
                   for e in getattr(ci, "extra_abilities", None) or []):
                pl.hand.remove(ci)
                ci.extra_abilities = [e for e in (ci.extra_abilities or [])
                                      if not (getattr(e, "op", None) == "GainSpecialEffect"
                                              and any(x in ("wr_origin", "IgnoreColorRequirement")
                                                     for x in (getattr(e, "args", None) or [])))]
                ci.zone = "waitingroom"
                pl.waiting_room.append(ci)
                game.log(f"    [回控室] {ci.card.name} 未在限期内打出，返回控え室")
    # 097 的「看到潮停下 / 029 已磨底」回合级标记
    for _c in (getattr(game, "controller_p1", None), getattr(game, "controller_p2", None)):
        if _c is not None:
            try:
                _c._peek_after_mill = False
                _c._peek_pending_hold = False
                _c._peek_hold_rounds = 0
            except Exception:
                pass
    game.retired_this_turn = []
    game._played_event_this_turn = {}   # 本回合事件记录（PlayedEventThisTurn 条件）
    game._played_names_turn = {}        # 本回合プレイ卡名记录（PlayedThisTurnName 条件）
    # 本回合临时失去/获得特征（ChooseTargetLoseTrait / CopyTraitFromTarget：そのターン中）
    # → 回合切换恢复/清除
    for _pl in (p, opp):
        # 「そのターン中、あなたは「名」を手札からプレイできない」标记（BAV/W129-038 系）：
        # 与 _played_names_turn 同属"回合级"状态 ⇒ 回合切换即清空。
        _pl._cant_play_named = set()
        for _ci in _all_player_cards(_pl):
            _ci._lost_traits = []
            _ci._gained_traits = []
            # cont_power/cont_soul 只对「在舞台上」的卡有意义，但 refresh_continuous
            # 只在舞台循环里清零。卡从舞台回到手牌/休息室时，残留值会跟着实例走，
            # 于是「手牌里的一张 UMP9 挂着 102000 持续力量」——任何读 ci.power
            # 的决策（含 AI 出牌评分）都会被带偏。这里对所有区域统一清零。
            _ci.cont_power = 0
            _ci.cont_soul = 0
    game.abilities_used_this_turn = {}
    game.block_opp = set()
    # 次の相手のターンの終わりまで系效果：作用回合（对方回合）结束时清除
    if getattr(game, "no_act_target", None) is p:
        game.no_act_target = None
    if getattr(game, "extra_turn_pending", False):
        # ExtraTurn：同一玩家立即再行动（回合数不增加）
        game.extra_turn_pending = False
    else:
        game.turn_count += 1
        game.turn_player = opp
    game.is_first_turn_of_game = False


def _stand_phase(game: Game, p: PlayerState):
    _pause_wait(game)
    # [AUD1] 「あなたのターンの始めに」＝ `StartMyTurn`（全池 2 张；回合最初的动作，
    #   在竖立阶段之前）。对手侧对称广播 `StartOpponentTurn`（键早已在解析侧存在）。
    try:
        _opp_t = game.other(p)
        trigger_auto(game, p, "StartMyTurn", source=None,
                     controller=_ctrl_for(game, p), include_memory=True)
        trigger_auto(game, _opp_t, "StartOpponentTurn", source=None,
                     controller=_ctrl_for(game, _opp_t), include_memory=True)
    except Exception:
        pass
    stood, stayed = [], []
    # すべてのプレイヤーのレベルN以下のキャラすべては、スタンドフェイズにスタンドしない
    # （RZ/S116-040 エミリア 記憶：源カー可在思い出——扫双方場上+思い出の源）
    lv_blocks = _global_lv_cant_stand_levels(game, p)
    for ci in p.all_stage_chars():
        if ci.cant_stand:
            ci.cant_stand = False   # one-time effect; stays rested
            stayed.append(ci.card.name)
        elif lv_blocks and any(ci.level <= n for n in lv_blocks):
            stayed.append(f"{ci.card.name}（全場Lv≤{min(lv_blocks)}禁站起）")
        else:
            ci.state = "stand"
            stood.append(ci.card.name)
    game.log(f"\n===== {p.name} 的回合 {game.turn_count}（竖立阶段）=====")
    game.log(f"[竖立阶段] 竖立 {len(stood)} 个角色：{'、'.join(stood) if stood else '无'}"
             + (f"；保持横置：{'、'.join(stayed)}" if stayed else ""))


def _draw_phase(game: Game, p: PlayerState):
    _pause_wait(game)
    game.log("[抽牌阶段]")
    opp = game.other(p)
    trigger_auto(game, opp, "StartOpponentDrawPhase", source=None,
                 controller=_ctrl_for(game, opp), include_memory=True)
    # 定时效果：次のあなたのドローフェイズの始めに（如 スバル 思い出→舞台）
    _fire_scheduled(game, p, "StartMyDrawPhase")
    game.draw(p, 1)
    game.log(f"[抽牌] {p.name} 抽 1 张（手牌 {len(p.hand)}）")


def _shift_phase(game: Game, p: PlayerState, controller):
    _pause_wait(game)
    """主要阶段开始：换装（Shift）——时计区卡的 Auto: Shift 能力逐个询问发动。
    规则：选手牌 1 张卡与时计区中的此卡交换。每回合每张卡限 1 次。"""
    from .effects import EffectContext, execute
    from .abilities import _precheck_conditions
    for ci in list(p.clock):
        for ab in ci.card.abilities:
            if not (ab.kind == "auto" and ab.trigger == "Shift"):
                continue
            key = (id(ci), id(ab), "Shift")
            if game.ability_used_count(key) >= 1:
                continue
            ctx = EffectContext(game, p, ci, controller)
            ctx.trigger = "换装Shift"   # 弹窗标题显示触发来源/原因
            if not _precheck_conditions(ctx, ab.body, ci, None):
                continue
            if getattr(controller, "is_human", False):
                try:
                    if not controller.ask_yes_no(ctx, f"是否发动 {ci.card.name} 的换装（Shift）？"):
                        continue
                except Exception:
                    pass
            game.use_ability(key)
            game.log(f"[效果] {p.name} 触发 {ci.card.name} 的Shift：Shift")
            execute(ctx, ab.body)
            # あなたが『シフト』を使った時（ISC/S81-089/090 等）：シフト发动后广播
            try:
                from .abilities import trigger_auto as _ta_shift
                _ta_shift(game, p, "OnUseShift", source=ci, controller=controller)
            except Exception:
                pass
    refresh_continuous(p)


def _clock_phase(game: Game, p: PlayerState, controller):
    _pause_wait(game)
    game.log("[时钟阶段]")
    # StartClockPhase abilities (e.g. Career Consultation Aki: peek deck top 3
    # when it has a Future Demon marker) fire at the start of the clock phase
    # [NIK-74]「时钟阶段开始」与「时钟阶段开始**或**攻击阶段开始」（PH-1 类能力）
    #   是**同一时点** ⇒ 合并成一次广播、一个队列（原先两次广播 ⇒ 固定顺序、不能自选）。
    trigger_auto_merged(game, p, [
        ("StartClockPhase", None, False),
        ("StartClockOrAttackPhase", None, False),
    ], source=None, controller=controller)
    if controller.decide_clock(game, p):
        ci = controller.choose_clock_card(game, p)
        if ci is not None:
            game.move_to(ci, "clock")
            game.check_level_up(p)
            game.draw(p, 2)
            game.log(f"[时钟] {p.name} 将 {ci.card.name} 放入时钟区，抽 2 张")
            # あなたのクロックフェイズ中、このカードが手札からクロック置場に置かれた時
            # （规则时钟操作才触发；效果把卡放时钟不触发）
            try:
                from .abilities import trigger_auto as _ta_ck
                _ta_ck(game, p, "OnClockFromHand", source=ci, controller=controller)
            except Exception:
                pass
            # [JP213] 『あなたのキャラが手札からクロック置場に置かれた時』（DC/W23-P07）：
            #   任意己方角色进时钟 ⇒ **无 source** 广播（独立触发名，不与上面那条重叠）
            try:
                from .abilities import trigger_auto as _ta_ck2
                _ta_ck2(game, p, "OnMyCharToClockFromHand", source=None, controller=controller)
            except Exception:
                pass


def _alarm_phase(game: Game, p: PlayerState, controller):
    _pause_wait(game)
    game.log("[高潮阶段]")
    """Alarm: the card on top of the clock fires its Alarm ability at the start
    of the climax phase."""
    if not p.clock:
        return
    top = p.clock[-1]
    trigger_auto(game, p, "Alarm", source=top, controller=controller, extra={"alarm_timing": "climax"})


# ---------------------------------------------------------------------------
# attack phase
# ---------------------------------------------------------------------------

def _attack_phase(game: Game, p: PlayerState, controller):
    _pause_wait(game)
    # [UI-TRIG-1] 清空上一次攻击留下的触发检查信息：攻击时效果（OnAttack）等发生
    # 在触发检查**之前**，若不清空，触发效果询问窗会把上一轮翻出的卡显示成本次触发。
    game.last_trigger_info = None
    # 官方每回合攻击次数无上限（站立角色可攻，攻后横置）；首回合（先手第 1 回合）
    # 限 1 次；「4回目以降のアタックができない」类效果设本回合上限
    # （p._attack_limit_this_turn，AttackLimitSelfThisTurn；回合级效果由效果自身设置，
    # 每回合攻击阶段开始重置）
    p._attacks_this_turn = 0
    p._attack_limit_this_turn = None   # 「4回目以降不可」等限制只在本回合生效
    p._no_attack_played_this_turn = False  # 光の在り処：本回合登场角色不可攻（每回合重置）
    game.log("[攻击阶段]")
    opp = game.other(p)
    trigger_auto(game, opp, "StartOpponentAttackPhase", source=None,
                 controller=_ctrl_for(game, opp), include_memory=True)
    # [NIK-74] 攻击阶段开始同理：两个 trigger 名属同一时点 ⇒ 合并广播（一个队列）。
    trigger_auto_merged(game, p, [
        ("StartAttackPhase", None, False),
        ("StartClockOrAttackPhase", None, False),
    ], source=None, controller=controller)
    guard = 0
    while True:
        guard += 1
        if guard > 60:
            game.log("[警告] 攻击循环超限（可能无站立角色可攻但未结束）")
            break
        if game.game_over():
            return
        refresh_continuous(p)
        refresh_continuous(game.other(p))
        # limit 每轮动态读取：首回合 1 次；效果（AttackLimitSelfThisTurn「4回目以降
        # 不可」→ 上限3）在攻击中触发设置后立即生效
        cur_limit = (1 if game.is_first_turn_of_game
                     else getattr(p, "_attack_limit_this_turn", None))
        if cur_limit is not None and p._attacks_this_turn >= cur_limit:
            game.log(f"[攻击] {p.name} 本回合攻击次数已达上限（{cur_limit} 次）")
            break
        choice = controller.declare_attack(game, p)
        if choice is None:
            break
        attacker, atype = choice
        # 此卡不能攻击（CantAttack 标记：フロントアタックできない/アタックできない）
        if any(getattr(e, "op", None) == "GainSpecialEffect"
               and "CantAttack" in (getattr(e, "args", None) or [])
               for e in getattr(attacker, "extra_abilities", None) or []):
            game.log(f"[攻击] {attacker.card.name} 因效果无法攻击，跳过本次攻击")
            attacker.attacking = False
            attacker.attacked = False
            if attacker.state == "rest" and getattr(attacker, "_was_stand_before", None):
                attacker.state = "stand"
            _flush_event_queue(game)
            continue
        # 正面高等级→不可正击（CantFrontAttackIfFacingHigherLevel）：其正面对手
        # 等级更高时不能进行正面攻击（侧击/直击不受限）
        if atype == "frontal":
            _posA = _pos_of(p, attacker)
            _face = game.front_facing(p, _posA) if _posA in CENTER_STAGE else None
            if _face is not None and any(getattr(e, "op", None) == "GainSpecialEffect"
                    and "CantFrontAttackIfFacingHigherLevel" in (getattr(e, "args", None) or [])
                    for e in getattr(attacker, "extra_abilities", None) or []):
                if (_face.card.level or 0) > (attacker.card.level or 0):
                    game.log(f"[攻击] {attacker.card.name} 正面角色等级更高，无法正击，跳过")
                    attacker.attacking = False
                    attacker.attacked = False
                    if attacker.state == "rest" and getattr(attacker, "_was_stand_before", None):
                        attacker.state = "stand"
                    _flush_event_queue(game)
                    continue
        # 非站立角色不可攻击（controller 正常只给站立，双保险）
        if getattr(attacker, "state", "") != "stand":
            game.log(f"[攻击] {attacker.card.name} 未处于站立状态，无法攻击，跳过")
            _flush_event_queue(game)
            continue
        # [NIK-70c]「大活躍」：对手前列中央有该卡时，**对方所有角色的攻击**都视为
        #   对这张卡的正面攻击（用户 2026-10-03 裁定）⇒ 不仅强制正面，还要把目标
        #   锁定到它（攻击者可能在别的列）。
        _gp = _opp_center_great_performance(game, p)
        if _gp is not None:
            attacker._gp_target = _gp
            if atype != "frontal":
                game.log(f"[攻击] 对方前列中央的 {_gp.card.name} 为「大活躍」，"
                         f"{attacker.card.name} 改为对它的正面攻击")
                atype = "frontal"
            else:
                game.log(f"[攻击] 对方前列中央的 {_gp.card.name} 为「大活躍」，"
                         f"{attacker.card.name} 的攻击目标视为它")
        # 规则：直接攻击（ダイレクトアタック）仅在对位无角色时合法——对位有角色时
        # 只能正面攻击/侧击。这里是引擎的**权威校验**（UI/AI 均按规则出牌，但联机对端
        # 可回传任意 type；不校验则对位有角色也能直击：跳过战斗、直接给玩家伤害）。
        # 例外：后列直接攻击授予（BackRowDirectAttack → _backrow_direct_ok）——效果文
        # 「このカードはダイレクトアタックする」允许其无视对位直击。
        if atype == "direct" and not getattr(attacker, "_backrow_direct_ok", False):
            _dpos = _pos_of(p, attacker)
            _dface = game.front_facing(p, _dpos) if _dpos in CENTER_STAGE else None
            if _dface is not None:
                game.log(f"[攻击] {attacker.card.name} 对位有 {_dface.card.name}，"
                         f"不可直接攻击（规则），跳过本次攻击")
                attacker.attacking = False
                attacker.attacked = False
                if attacker.state == "rest" and getattr(attacker, "_was_stand_before", None):
                    attacker.state = "stand"
                _flush_event_queue(game)
                continue
        # このカードはダイレクトアタックできない（CannotDirectAttack 标记，RZ/S46-016 等）：
        # 直击宣言被禁时跳过本次（前列空且仅此角色时由玩家结束攻击阶段）
        if atype == "direct" and any(
                getattr(e, "op", None) == "GainSpecialEffect"
                and "CannotDirectAttack" in (getattr(e, "args", None) or [])
                for e in getattr(attacker, "extra_abilities", None) or []):
            game.log(f"[攻击] {attacker.card.name} 不能直接攻击，跳过本次攻击")
            attacker.attacking = False
            attacker.attacked = False
            if attacker.state == "rest" and getattr(attacker, "_was_stand_before", None):
                attacker.state = "stand"
            _flush_event_queue(game)
            continue
        # 「そのターンのアタックフェイズ中に登場した己方キャラは攻撃できない」
        # （IMC/WE51-12 光の在り処 尾段：本回合登场角色不可攻）
        if getattr(p, "_no_attack_played_this_turn", False) \
                and getattr(attacker, "played_this_turn", False):
            game.log(f"[攻击] {attacker.card.name} 本回合登场（光の在り処限制），无法攻击，跳过")
            attacker.attacking = False
            attacker.attacked = False
            if attacker.state == "rest" and getattr(attacker, "_was_stand_before", None):
                attacker.state = "stand"
            _flush_event_queue(game)
            continue
        _attack_subphase(game, p, attacker, atype, controller)
        p._attacks_this_turn += 1
        if game.game_over():
            return
        # 每次攻击结算后立即处理事件队列（再演/退场/进入休息室时效果），
        # 不能推迟到攻击阶段结束——否则前一次攻击的效果未处理完就进入
        # 下一次攻击/下一阶段（"快进"）。
        _flush_event_queue(game)
    game.log("[攻击阶段结束]")


def _attack_abort(game: Game, attacker: CardInstance, defender: Optional[CardInstance]):
    """攻击中止收尾：攻击者在伤害判定前已离场——WS 规则该次攻击伤害无效，
    不再进行伤害判定（也不发生战斗/反转）。清理攻击标记并通知 UI 复位。"""
    attacker.attacking = False
    attacker.attacked = False
    # 089 类「2次触发检查后扣库存」挂起随攻击中止作废（未完成2次检查不扣）
    game.extra_trigger_pending = False
    game.extra_trigger_checks = 0
    if getattr(game, "_tc_pending_stock_send", False):
        game._tc_pending_stock_send = False
    if defender is not None and defender.zone == "stage":
        defender.battle_opponent = None
    cb = getattr(game, "ui_attack_cb", None)
    if cb is not None:
        try:
            cb(None, None, None)
        except Exception:
            pass


def _attack_subphase(game: Game, p: PlayerState, attacker: CardInstance, atype: str, controller):
    opp = game.other(p)
    # 此卡不能攻击（CantAttack 标记：フロントアタックできない/アタックできない）→ 直接跳过
    if any(getattr(e, "op", None) == "GainSpecialEffect"
           and "CantAttack" in (getattr(e, "args", None) or [])
           for e in getattr(attacker, "extra_abilities", None) or []):
        game.log(f"[攻击] {attacker.card.name} 因效果无法攻击，跳过本回合攻击")
        attacker.attacking = False
        attacker.attacked = False
        attacker.state = "stand"
        return False
    attacker.attacking = True
    game.current_attack_type = atype      # 批 LANG-11：供 'DirectAttacking' 条件判定
    attacker.attacked = True
    attacker.state = "rest"
    pos = _pos_of(p, attacker)
    facing = game.front_facing(p, pos) if pos in CENTER_STAGE else None
    # [NIK-70c]「大活躍」：本次攻击的目标视为对方前列中央的那张卡（用完即清，避免残留）
    _gp_t = getattr(attacker, "_gp_target", None)
    if _gp_t is not None:
        try:
            attacker._gp_target = None
        except Exception:
            pass
        if getattr(_gp_t, "zone", "") == "stage":
            facing = _gp_t
            # [NIK-70d] 跨列锁定：力量比较的同列要求对它豁免（见 battle step）
            attacker._gp_locked = True
    # 『このカードがアタックする時、かわりに相手の後列のキャラを防御キャラとして
    # フロントアタックしてよい』（Tag SideAttackToBackstage 付与）：正击目标改指对方
    # 对应后排列（后排 B0=3 面前列 0/1，B1=4 面前列 1/2）
    _brk = any(getattr(e, "op", None) == "Tag"
               and "SideAttackToBackstage" in (getattr(e, "args", None) or [])
               for e in getattr(attacker, "extra_abilities", None) or [])
    if _brk and atype == "frontal" and pos in (0, 1, 2):
        for _bpos in ({0: (3,), 1: (3, 4), 2: (4,)}.get(pos, ())):
            if opp.stage.get(_bpos) is not None:
                facing = opp.stage[_bpos]
                break
    # AttackBackRowInstead（『かわりに相手の後列の《ロックオン》のキャラを防御キャラとして
    # フロントアタックしてよい』，BRD/W139-035 授予）：正击宣言时可改为狙击对方后列指定
    # 特征卡（human 询问是否狙击+自选目标；AI 有候选即狙）。extra_abilities 挂载
    # （授予 GainEffect 挂目标，回合清 = そのターン中）
    _ark = [e for e in getattr(attacker, "extra_abilities", None) or []
            if getattr(e, "op", None) == "AttackBackRowInstead"]
    if _ark and atype == "frontal" and pos in (0, 1, 2):
        _cond = " ".join(_ark[0].args or [])
        _pool = [c for _bp, c in opp.stage.items() if _bp in (3, 4)]
        if _cond:
            try:
                _pool = [c for c in _pool
                         if _eval(EffectContext(game, p, attacker, controller), _cond, that=c)]
            except Exception:
                _pool = []
        if _pool:
            _want = True
            if getattr(controller, "is_human", False):
                try:
                    _trait = _cond[len("HasTrait "):] if _cond.startswith("HasTrait ") else _cond
                    _want = bool(controller.ask_yes_no(
                        EffectContext(game, p, attacker, controller),
                        f"狙击对方后列《{_trait}》角色并正面攻击？"))
                except Exception:
                    _want = False
            if _want:
                try:
                    _pick = controller.choose_cards(
                        EffectContext(game, p, attacker, controller), _pool, 1, 1,
                        prompt="狙击目标：选择对方后列要正面攻击的角色")
                except Exception:
                    _pick = None
                if _pick and _pick[0] is not None and _pick[0].zone == "stage":
                    facing = _pick[0]
                    game.log(f"[攻击] {attacker.card.name} 狙击 {facing.card.name}（后列正面攻击）")
    game.log(f"[攻击] {attacker.card.name} 宣言{'直接' if atype == 'direct' else '正面' if atype == 'frontal' else '侧'}攻击")

    # [NIK-66] OnOtherAttacks（含回忆区「Easy revenge!」等 InMemory 能力）与攻击者自身的
    #   OnAttack 属**同一触发时点** ⇒ 合并到下方 on-attack 处一次广播、一个队列，
    #   由该玩家自选结算顺序（原先这里先单独广播一次，等于各排各的）。

    if atype == "direct":
        attacker.soul_bonus += 1
    elif atype == "side" and facing is not None:
        # 攻击方自身限制（此卡不能侧击——FacingAndSelfCantSideAttack 授予）
        if _has_special(attacker, "CantSideAttack"):
            game.log(f"[攻击] {attacker.card.name} 不能侧击（自身效果限制）")
            attacker.attacking = False
            return
        # このカードの正面のキャラはサイドアタックできない（被侧击方授予）
        if _has_special(facing, "FacingCantSideAttack"):
            game.log(f"[攻击] {attacker.card.name} 不能侧击 {facing.card.name}（{facing.card.name} 的效果）")
            attacker.attacking = False
            return
        if facing.level > 0:
            # 批 AUD-3：サイドアタックしてもソウルが減少しない（标记由 effects 侧挂载）
            if _has_special(attacker, "SideAttackNoSoulLoss"):
                game.log(f"[攻击] {attacker.card.name} 侧击不减魂（效果）")
            else:
                attacker.soul_bonus -= facing.level

    # battle opponent for frontal
    defender: Optional[CardInstance] = None
    if atype == "frontal" and facing is not None:
        defender = facing
        attacker.battle_opponent = defender
        defender.battle_opponent = attacker

    # 防御方控制器（任何攻击类型都定义；frontal 分支还会触发其他事件）
    def_controller = (game.controller_p2 if opp is game.players[1]
                      else getattr(game, "controller_p1", None))

    # 攻击宣言：通知 UI 高亮战斗双方的前排格子（三种模式不同颜色）
    cb = getattr(game, "ui_attack_cb", None)
    if cb is not None:
        try:
            cb(attacker, defender, atype)
        except Exception:
            pass

    # 0. on-attack abilities fire BEFORE the trigger check (official order:
    # 攻击宣言 -> 攻击时效果 -> 触发判定), so combo-granted effects (e.g. AK-12's
    # OnDamageCancel) are ready before damage resolves
    game.log(f"[SUB] {attacker.card.name} on-attack")
    # [JP249] 攻击方式自身触发：『このカードがフロント/ダイレクト/サイドアタックした時』
    #   与「アタックした時」**同一时点**（官方：同一 pick，玩家自排）⇒ 合并进同一次广播。
    #   此前这三个事件在引擎里没有任何派发点 ⇒ 62 个已解析能力完全失效
    #   （OnDirectAttack 53 / OnFrontalAttack 7 / OnSideAttack 2；_diag_trigcov2 统计）。
    #   注意：狙击（後列正面攻击）按规则不属于フロントアタック ⇒ 不派发。
    _mode_ev = {"frontal": "OnFrontalAttack", "direct": "OnDirectAttack",
                "side": "OnSideAttack"}.get(atype)
    _atk_specs = [
        ("OnOtherAttacks", {"target": attacker}, True),      # 己方角色攻击时（含回忆区 097）
        ("OnAttack", {"battle_opponent": defender}, False),  # 攻击者自身的「攻击时」
    ]
    if _mode_ev:
        _atk_specs.append((_mode_ev, {"battle_opponent": defender}, False))
    trigger_auto_merged(game, p, _atk_specs, source=attacker, controller=controller)
    # [P3e] 被攻击角色自身的『このカードがアタックされた時』：正面/侧击/狙击都以
    #   facing 为被攻击角色（直接攻击 facing=None ⇒ 无被攻击角色）；与
    #   OnFrontalAttacked（正面限定，反击步骤广播）互补。
    if facing is not None and facing.owner is opp:
        trigger_auto(game, opp, "OnAttacked", source=facing, controller=def_controller)
    # [NIK135b] 对手角色攻击时：向**防御方**广播 `OnOpponentAttacks`（extra["target"] = 攻击者）。
    #   此前该事件在任何地方都**没有被广播** ⇒ 『相手のキャラがアタックした時』与
    #   『このカードの正面のキャラがアタックした時』（FacingOnly 修饰）的能力永不触发
    #   （NIK/S135-030 被授予的内层能力等 9 个能力）。攻击宣言时点与 OnAttack/OnOtherAttacks 同步。
    # [JP257] 直接攻击拆分：『相手のキャラがダイレクトアタックした時』此前虽已由解析器映射为
    #   `OnOpponentDirectAttack`（jp_effect:633），但**引擎从未广播** ⇒ GA17/S131-014 等
    #   2 张卡「解析成功却永不触发」。与 `OnOpponentAttacks` 同一时点（攻击宣言）向防御方广播。
    _opp_specs = [
        ("OnOpponentAttacks", {"target": attacker, "battle_opponent": attacker}, False),
    ]
    if atype == "direct":
        _opp_specs.append(("OnOpponentDirectAttack", {"target": attacker}, False))
    trigger_auto_merged(game, opp, _opp_specs, source=attacker, controller=def_controller)
    refresh_continuous(p)
    # 攻击时效果（OnAttack）中攻击者已离场（规则：攻击中止，不再进行触发检查）
    if attacker.zone != "stage":
        # 诊断+中立措辞：离场可能发生于 OnAttack 效果（有 [效果]…on-attack 行）或
        # 早已不在场（无任何移动/效果日志时多为引用/状态不一致——需 zone 值定位）
        _cur_slot = next((_k for _k, _v in p.stage.items() if _v is attacker), None)
        game.log(f"[攻击] {attacker.card.name} 已不在场上（zone={attacker.zone}，"
                 f"枠内={_cur_slot}），本次攻击中止（不进行触发检查/伤害）")
        _attack_abort(game, attacker, defender)
        return

    # 1. trigger check
    game.log(f"[SUB] {attacker.card.name} trigger-check")
    _trigger_check(game, p, attacker)
    # 触发动作（触发检查/多重判定/standby 覆盖等）结束后攻击者可能已离场：
    # WS 规则——攻击者在伤害判定前离场则该次攻击伤害无效，不再进行伤害判定，
    # 后续反击/伤害/战斗全部中止
    if attacker.zone != "stage":
        game.log(f"[攻击] {attacker.card.name} 在伤害判定前离场，本次攻击中止（不进行伤害判定）")
        _attack_abort(game, attacker, defender)
        return

    # 2. counter step (frontal only)
    game.log(f"[SUB] {attacker.card.name} counter")
    if atype == "frontal" and defender is not None and not game.game_over():
        # other-frontal-attacked triggers (defender's allies)
        trigger_auto(game, opp, "OnOtherFrontalAttacked", source=None,
                     controller=def_controller, extra={"target": defender})
        # 被正面攻击的角色自己（このカードがフロントアタックされた時）
        if defender is not None:
            trigger_auto(game, opp, "OnFrontalAttacked", source=defender,
                         controller=def_controller)
        if def_controller is not None:
            used = def_controller.use_counter(game, opp, attacker, defender)
            # 追加のカウンターステップ（BD/WE35-42 白金燐子等）：守方实际使用助太刀
            # （或反击事件）后，若场上能力触发 ExtraCounterStep（置 game.extra_counter_requested，
            # 次数限制由能力 times_per_turn 在触发层控制），为守方重开追加反击窗口——
            # 追加窗口内可再打助太刀/反击事件；未再使用或未触发即退出
            extra_guard = 0
            while used and getattr(game, "extra_counter_requested", False) and extra_guard < 8:
                game.extra_counter_requested = False
                game.log("[反击] 追加のカウンターステップ（ExtraCounterStep）")
                used = def_controller.use_counter(game, opp, attacker, defender)
                extra_guard += 1
            game.extra_counter_requested = False
        refresh_continuous(p)
        refresh_continuous(opp)
    # 反击处理（助太刀等）也可能使攻击者离场 → 伤害前兜底检查（同样中止）
    if attacker.zone != "stage":
        game.log(f"[攻击] {attacker.card.name} 在伤害判定前离场（反击处理），本次攻击中止（不进行伤害判定）")
        _attack_abort(game, attacker, defender)
        return

    # 3. damage step
    game.log(f"[SUB] {attacker.card.name} damage")
    damage_canceled = False
    if not game.game_over():
        dmg = attacker.soul
        # 正面ソウル-1（このカードの正面のキャラのソウルを-1）：防守方场上若有
        # 卡正面正对攻击者且带 FacingSoulMinus1 标记 → 攻击者灵魂-1
        if dmg > 0:
            for _ci in opp.all_stage_chars():
                if _ci is defender:
                    continue
                if any(getattr(e, "op", None) == "GainSpecialEffect"
                       and "FacingSoulMinus1" in (getattr(e, "args", None) or [])
                       for e in getattr(_ci, "extra_abilities", None) or []):
                    pos = next((_p for _p, _c in opp.stage.items() if _c is _ci), None)
                    if pos in (0, 1, 2) and attacker.owner.stage.get(pos) is attacker:
                        dmg -= 1
                        break
            # 正面キャラはプレイヤーにダメージを与えることができない（FacingCantDealDamageToPlayer）
            for _ci in opp.all_stage_chars():
                if any(getattr(e, "op", None) == "GainSpecialEffect"
                       and "FacingCantDealDamageToPlayer" in (getattr(e, "args", None) or [])
                       for e in getattr(_ci, "extra_abilities", None) or []):
                    pos = next((_p for _p, _c in opp.stage.items() if _c is _ci), None)
                    if pos in (0, 1, 2) and attacker.owner.stage.get(pos) is attacker:
                        dmg = 0
                        break
                if dmg == 0:
                    break
        if dmg > 0:
            # 批 AUD-6a：ReplaceAttackDamageWithRepeat ——
            #   「かわりに相手に1ダメージをＸ回与える。Ｘはこのカードのソウルに等しい」
            #   ⇒ 以「1 点伤害 × dmg 次」逐次独立结算（每次各自判刷新/取消/受伤触发），
            #     替代原来的「一次性 dmg 点」。
            _rep = any(getattr(e, "op", None) == "GainSpecialEffect"
                       and "ReplaceAttackDamageWithRepeat" in (getattr(e, "args", None) or [])
                       for e in getattr(attacker, "extra_abilities", None) or [])
            if _rep:
                game.log(f"[伤害] {attacker.card.name} 效果：改为 1 伤害 × {dmg} 次")
                damage_canceled = False
                for _k in range(dmg):
                    if game.game_over():
                        break
                    if not game.deal_damage(opp, 1, attacker):
                        damage_canceled = True
                    try:
                        game.flush_damage_taken()
                    except Exception:
                        pass
            else:
                damage_canceled = not game.deal_damage(opp, dmg, attacker)
                # 攻击伤害结算后广播 OnDamageTaken（受伤害效果；多段效果伤害
                # 由 execute 顶层统一 flush）
                try:
                    game.flush_damage_taken()
                except Exception:
                    pass
        else:
            game.log(f"[伤害] {attacker.card.name} 灵魂为 0，不造成伤害")
    if damage_canceled and not game.game_over():
        # [JP502] `OS08/R08-022`／`-022S`：「そのターン中、あなたのキャラの与えたダメージが**2回以上**
        #   キャンセルされたなら」—— 既有 `AnotherDamageCanceledThisTurn` 只看「最近一次」⇒ 需要**计数**。
        #   这里按**发生方**（`p` = 造成伤害的一方）累加本回合取消次数；回合开始处会清零（见 `game.py`）。
        try:
            # 存 `(turn_count, 次数)`：谓词侧比较 `turn_count` 就可判定「本回合」——
            # **无需**在回合开始处清零（`game.turn_count` 见 `game.py:495`）。
            game._dmg_cancel_turn = getattr(game, "_dmg_cancel_turn", {})
            _tc = getattr(game, "turn_count", 0)
            _rec = game._dmg_cancel_turn.get(id(p))
            if _rec is None or _rec[0] != _tc:
                game._dmg_cancel_turn[id(p)] = (_tc, 1)
            else:
                game._dmg_cancel_turn[id(p)] = (_tc, _rec[1] + 1)
        except Exception:
            pass
        # e.g. AK-12: '此卡给予的伤害被取消时' (OnDamageCancel)
        trigger_auto(game, p, "OnDamageCancel", source=attacker, controller=controller)
        # 正面のキャラの与えたダメージがキャンセルされた時：也通知攻击者的正面对手（防御方）
        foe = attacker.battle_opponent
        if foe is not None and foe.owner is not p:
            trigger_auto(game, foe.owner, "OnFacingDamageCancel", source=foe,
                         controller=_ctrl_for(game, foe.owner))
        # 防御侧：'此卡战斗中，你受到的伤害被取消时'（受伤害取消事件）
        trigger_auto(game, opp, "OnMyDamageCanceled", source=None,
                     controller=def_controller, include_memory=True)
    elif not game.game_over():
        # [AUD1] 攻击侧：'このカードの与えたダメージがキャンセルされなかった時'
        #   —— 与上方 `OnDamageCancel`（被取消）**对称**。此前只广播了「被取消」这一半，
        #   于是「与えたダメージがキャンセルされなかった」形态（全池 10 张）永不触发。
        #   主体是**造成伤害的角色** ⇒ source=attacker（受伤害侧另有 OnMyDamageNotCanceled）。
        trigger_auto(game, p, "OnDamageNotCanceled", source=attacker, controller=controller)
        # 防御侧：'此卡战斗中，你受到的伤害未被取消时'（受伤害未取消事件）
        trigger_auto(game, opp, "OnMyDamageNotCanceled", source=None,
                     controller=def_controller, include_memory=True)

    # shot trigger resolution (damage canceled -> 1 damage)
    _resolve_shot(game, p, attacker, damage_canceled)

    # 4. battle step (frontal only)
    game.log(f"[SUB] {attacker.card.name} battle")
    if atype == "frontal" and defender is not None and not game.game_over():
        # 防守方角色在力量比较前已离场/离开原正面枠（如「被正面攻击时回手/移动」
        # 等效果）：WS 规则——不进行力量比较（无败者、不倒置），其余步骤照常
        _do_battle = False
        if defender.zone == "stage" and attacker.zone == "stage":
            _apos = _pos_of(p, attacker)
            _dpos = _pos_of(game.other(p), defender)
            # [NIK-70d]「大活躍」锁定的目标可能不在攻击者正面（对手所有攻击都被它
            #   接管）⇒ 力量比较豁免同列要求。
            if _apos is not None and _apos in CENTER_STAGE and _dpos is not None \
                    and ((_apos % 3) == _dpos or getattr(attacker, "_gp_locked", False)):
                _do_battle = True
        if _do_battle:
            _battle_step(game, p, attacker, defender)
        else:
            game.log(f"[战斗] {defender.card.name} 已在力量比较前离场/离开正面枠，"
                     "跳过力量比较（其余步骤照常）")

    # 5. end of attack
    game.log(f"[SUB] {attacker.card.name} end-of-attack")
    trigger_auto(game, p, "OnEndOfAttack", source=attacker, controller=controller)
    # 批 LANG-7：DelayAtAttackEnd —— 「このカードのアタックの終わりに、正面の
    #   リバースしているキャラを1枚まで選び、クロック置場に置く」
    _apply_delay_at_attack_end(game, p, attacker, controller)
    game.current_attack_type = ""          # 批 LANG-11：攻击结束即清除
    trigger_auto(game, opp, "OnEndOfAttack", source=None, controller=controller)
    attacker.attacking = False
    if getattr(attacker, "_gp_locked", False):
        try:
            attacker._gp_locked = False
        except Exception:
            pass
    if attacker.zone == "stage":
        attacker.battle_opponent = None
    if defender is not None and defender.zone == "stage":
        defender.battle_opponent = None
    # 攻击解决：通知 UI 恢复格子颜色（可选择其他角色攻击）
    cb = getattr(game, "ui_attack_cb", None)
    if cb is not None:
        try:
            cb(None, None, None)
        except Exception:
            pass


def _trigger_check(game: Game, p: PlayerState, attacker: CardInstance):
    """触发检查（含双重触发的多次检查递归）。

    OnTriggerCheckClimax 类「翻到高潮卡/指定名时」的自效果在**整个触发
    流程结束后**统一处理：收集本次流程翻出的所有卡，结束后逐张触发
    （每张 CX/指定名卡各触发一次；无条件版仅高潮卡由 _collect_pending
    过滤）——避免第一张检查时在第二张检查之前就结算。
    """
    revealed: List[CardInstance] = []
    # 触发动作（含多重判定递归）期间禁止中途 flush：严格规则下触发检查中不能
    # 插入触发卡外的效果（如 standby 覆盖旧卡诱发的退场/再演），一律延后到本
    # 动作结束统一结算（函数尾部 _flush_event_queue）。禁用对象是 trigger_auto
    # 尾部回调，效果直接执行不受影响。
    prev_fl = getattr(game, "_flush_events", None)
    game._flush_events = None

    # [JP607] 待触发的『判定到高潮』卡（等整个触发检查结束后统一处理）
    _tc_deferred: List[CardInstance] = []

    def _once():
        if not p.deck:
            game.do_refresh(p)
            if not p.deck:
                return
        ci = p.deck.pop()
        revealed.append(ci)
        game.log(f"[触发检查] {p.name} 翻到：{ci.card.name}")
        ctrl = _ctrl_for(game, p)
        # 若翻出的卡会触发 OnTriggerCheck 类效果（如 ST AR-15 翻风高潮/AN-94 时
        # 的思出联动），则不再单独弹窗展示翻卡——由触发效果自身的交互代替
        # [NIK-53] 本卡触发检查**翻到高潮**时，额外广播 OnThisTriggerCheckClimax
        #   （CSM/S96-074「このカードのトリガーチェックでクライマックスがでた時」
        #   用该触发名；引擎原先只发 OnThisTriggerCheck ⇒ 该能力永不触发）。
        if getattr(ci.card, "is_climax", False):
            # [NIK-74] 翻到高潮时同一时点有两个近义 trigger，合并成一次广播、一个队列：
            #   · OnThisTriggerCheckClimax =「このカード（攻击者）のトリガーチェックで CX が…」
            #   · OnTriggerCheckClimax    =「あなたのクライマックスがトリガーした時」
            #     （CSM/S96-096 用后者；此前**从未被广播** ⇒ 该能力永不触发。）
            # [JP607] 改为**收集**：『判定到高潮』类能力必须等**整个触发检查**
            #   （含所有触发图标效果与高潮卡效果）结算完再弹窗 —— 原先在这里就地
            #   	rigger_auto_merged 会导致「第一张检查时就在第二张检查之前结算」
            #   （用户 2026-10-27 报告）。收集到 _tc_deferred，函数尾部统一处理。
            _tc_deferred.append(ci)
        has_tc = bool(_collect_pending(game, p, "OnTriggerCheck", source=None,
                                       extra={"target": ci}))
        # 翻到高潮/有触发效果的卡：展示窗保留，等效果处理窗交付时一同关闭；
        # 无触发图标的卡不弹展示窗（只留确认窗）
        has_icons = any(t for t in _icons_of(ci))
        # [UI-TRIG-3] 展示对象＝人类 controller（旁观对方触发时也能看到翻牌）
        viewer = _human_ctrl(game) or ctrl
        spectator = viewer is not None and viewer is not ctrl
        if not spectator and not has_tc and has_icons and viewer is not None:
            try:
                viewer.show_flipped(f"触发检查：{ci.card.name}", [ci])
            except Exception:
                pass
        interacted = False
        trig_results: List[str] = []
        game.last_trigger_outcomes = []   # 每个触发图标的效果执行状态
        for icon in _icons_of(ci):
            r = _apply_trigger_icon(game, p, attacker, icon, ci)
            if r:
                interacted = True
            icon_l = str(icon).lower()
            if icon_l == "lonewind":
                icon_l = "return"
            trig_results.append(_TRIGGER_CN.get(icon_l, icon_l))
        # 记录本次触发检查信息：对方攻击时在反击确认窗口一并展示
        # outcomes = 每个触发图标的效果执行状态（如"抽1：未执行"）
        outcomes = getattr(game, "last_trigger_outcomes", None) or []
        game.last_trigger_info = {"cards": [ci], "results": trig_results,
                                  "outcomes": outcomes, "player": p.name}
        if spectator:
            # [UI-TRIG-3] 对方（AI）的触发检查：把翻出的卡展示给人类玩家。
            # 未发生触发交互时用「等确认」窗口（保证看得清）；已交互（图标效果已
            # 执行）则用非阻塞展示窗，避免流程已推进还要求确认。
            try:
                cf = getattr(viewer, "confirm_flipped", None)
                if not interacted and cf is not None:
                    cf(f"触发检查：{ci.card.name}", [ci])
                else:
                    viewer.show_flipped(f"触发检查：{ci.card.name}", [ci])
            except Exception:
                pass
        elif not interacted and not has_tc and ctrl is not None:
            try:
                cf = getattr(ctrl, "confirm_flipped", None)
                if cf is not None:
                    cf(f"触发检查：{ci.card.name}", [ci])
            except Exception:
                pass
        # OnTriggerCheck: characters react to the trigger-check reveal itself
        # (e.g. ST AR-15: when a wind climax or AN-94 is revealed, temporarily
        # memory-exile one opponent character)
        trigger_auto(game, p, "OnTriggerCheck", source=None,
                     controller=_ctrl_for(game, p), extra={"target": ci})
        # revealed card goes face down into stock (unless a trigger already moved
        # it, e.g. the treasure trigger returns it to hand)
        # 翻出卡若已被触发效果移走（treasure→手、chance→休息室）则不再入费用区；
        # 否则默认正面朝下进费用区（zone 保持 deck 表示未被移动）
        if ci.zone == "deck":
            ci.zone = "stock"
            p.stock.append(ci)
        # OnThisTriggerCheck abilities (e.g. A Moment at the Hotel's double check)
        trigger_auto(game, p, "OnThisTriggerCheck", source=attacker,
                     controller=_ctrl_for(game, p))
        # 额外触发检查：次数由 TriggerCheck / ExtraTriggerCheck 声明
        # （「2回行う」= 基础 1 次 + 额外 1 次；「3回行う」= 额外 2 次）
        while True:
            _extra = getattr(game, "extra_trigger_checks", 0)
            if _extra > 0:
                game.extra_trigger_checks = _extra - 1
            elif game.extra_trigger_pending:
                pass
            else:
                break
            game.extra_trigger_pending = False
            game.log("[触发] 额外触发检查")
            _once()
            # the double-check macro grants its next layer during the second check;
            # fire once more so that layer's actions (e.g. stock top -> waiting room)
            # run as well
            trigger_auto(game, p, "OnThisTriggerCheck", source=attacker,
                         controller=_ctrl_for(game, p))

    try:
        _once()
        # [JP607] 触发流程**真正结束**后才处理『判定到高潮』：此时本轮所有触发图标效果
        #   （含高潮卡自身的钩子）都已结算完，再统一逐张广播。
        #   注：`include_memory=True` 让**回忆区**的能力也能响应（`STS/W140-030` 第二能力）。
        for _ci in _tc_deferred:
            try:
                trigger_auto_merged(game, p, [
                    ("OnThisTriggerCheckClimax", None, False),
                    ("OnTriggerCheckClimax", {"target": _ci}, True),
                ], source=attacker, controller=_ctrl_for(game, p))
            except Exception:
                pass
    finally:
        game._flush_events = prev_fl
    # 「2回行ったら…」延迟动作（THP/S130-089 等：TriggerCheck 后挂起的库存顶扣减）
    # ——两次触发检查全部完成后才执行（攻击中止则不执行，见 _attack_abort）
    if getattr(game, "_tc_pending_stock_send", False):
        game._tc_pending_stock_send = False
        if p.stock:
            ci = p.stock.pop()
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            game.log(f"    [移动] {ci.card.name}: stock(top) -> waitingroom（2次触发检查完成）")
    # 触发动作结束：统一结算期间积累的退场/再演事件（standby 覆盖旧卡等）。
    # 严格规则：触发检查（多重判定）中不插入触发卡外的效果，一律延后至此，
    # 之后才进入反击/伤害步骤。
    _flush_event_queue(game)


def _trig_record(game: Game, text: str):
    """记录触发图标的效果执行状态（反击窗口展示用）。"""
    try:
        game.last_trigger_outcomes.append(text)
    except Exception:
        pass


def _salvage_select_names(game, p):
    """己方场上所有 Tag 'SalvageSelect:<名>' 标记的卡名集合（cont 段固化的 body 递归扫描）。"""
    names = set()

    def _scan(steps):
        for st in steps or []:
            if getattr(st, "op", "") == "Tag":
                for _a in (getattr(st, "args", None) or []):
                    _a = str(_a)
                    if _a.startswith("SalvageSelect:"):
                        names.add(_a[len("SalvageSelect:"):])
            _scan(list(getattr(st, "children", None) or []))

    for ci in p.all_stage_chars():
        for _ab in getattr(ci.card, "abilities", None) or []:
            if getattr(_ab, "kind", "") == "cont":
                _scan(list(getattr(_ab, "body", None) or []))
        _scan(list(getattr(ci, "extra_abilities", None) or []))
    return names


def _norm_cname(x) -> str:
    return re.sub(r"\s+", "", str(x or ""))


def _icon_extend_scan_tokens(steps, out):
    """递归收集 cont 段 body 里的 Tag / GainSpecialEffect 标记串。"""
    for st in steps or []:
        if getattr(st, "op", None) in ("Tag", "GainSpecialEffect"):
            for a in (getattr(st, "args", None) or []):
                out.append(str(a))
        _icon_extend_scan_tokens(getattr(st, "children", None), out)


def _icon_extend_cond(spec) -> dict:
    """统一标记的 cond 段：'lvl<N>' / 'tr<特征>' / 'cx=<名>'（'|' 分隔，可组合）。"""
    cond = {}
    for part in str(spec or "").split("|"):
        part = part.strip()
        if part.startswith("lvl"):
            cond["lvl_max"] = part[3:]
        elif part.startswith("tr"):
            cond["tr"] = part[2:]
        elif part.startswith("cx="):
            cond["cx"] = part[3:]
    return cond


def _icon_extend_entries(game, p, icon) -> list:
    """[NIK-46]「あなたは<icon>の効果で…を選んでよい」= 图标效果扩展，统一收集。

    返回 [(scope, names, kind, cond)]；scope='wr'（自己控室）/ 'self'（本卡），
    names 含 '*' 表示任意名，kind='event' 表示只收事件，cond 为 dict。
    """
    icon = str(icon).lower()
    out = []
    for ci in list(p.all_stage_chars()):
        toks = []
        for st in getattr(ci, "extra_abilities", None) or []:
            if getattr(st, "op", None) == "GainSpecialEffect":
                toks.extend(str(a) for a in (getattr(st, "args", None) or []))
        for ab in getattr(ci.card, "abilities", None) or []:
            _icon_extend_scan_tokens(getattr(ab, "body", None), toks)
        for t in toks:
            if t.startswith("IconEffectExtendWR:"):
                body = t[len("IconEffectExtendWR:"):]
                if "#" in body:
                    seg = body.split("#")
                    icons = [x.strip().lower() for x in (seg[0] or "").split("|") if x.strip()]
                    scope = (seg[1] if len(seg) > 1 else "wr").strip().lower() or "wr"
                    names = [x for x in (seg[2] if len(seg) > 2 else "").split("|") if x] or ["*"]
                    cond = _icon_extend_cond(seg[3] if len(seg) > 3 else "")
                    if not icons or icon in icons:
                        out.append((scope, names, "*", cond))
                elif icon in ("choice", "gate"):        # 旧形：choice|gate、任意类型
                    out.append(("wr", [x for x in body.split("|") if x] or ["*"], "*", {}))
            elif t.startswith("ChoiceExtendWR:") and icon == "choice":
                body = t[len("ChoiceExtendWR:"):]
                if body.startswith("cx="):              # 旧条件形 cx=<名>:lvl<N>:tr<特征>
                    seg = body.split(":")
                    cond = {"cx": seg[0][len("cx="):]}
                    for s in seg[1:]:
                        if s.startswith("lvl"):
                            cond["lvl_max"] = s[3:]
                        elif s.startswith("tr"):
                            cond["tr"] = s[2:]
                    out.append(("wr", ["*"], "*", cond))
                else:                                   # 旧形：只收事件
                    out.append(("wr", [x for x in body.split("|") if x], "event", {}))
            elif t.startswith("SalvageSelect:") and icon in ("comeback", "salvage"):
                nm = t.split(":", 1)[1]
                out.append(("wr", [x for x in nm.split("|") if x] or ["*"], "*", {}))
            elif t.startswith("ChoiceSelect:") and icon == "choice":
                nm = t.split(":", 1)[1]
                out.append(("wr", [x for x in nm.split("|") if x] or ["*"], "*", {}))
    return out


def _icon_extend_match(ci, names, kind, cond) -> bool:
    """扩展项是否命中某张控室卡。"""
    card = getattr(ci, "card", None)
    if card is None:
        return False
    if names and "*" not in names:
        nm = _norm_cname(getattr(card, "name", ""))
        if nm not in {_norm_cname(x) for x in names}:
            return False
    if kind == "event" and not getattr(card, "is_event", False):
        return False
    if cond.get("lvl_max") not in (None, ""):
        try:
            if int(getattr(card, "level", 0) or 0) > int(cond["lvl_max"]):
                return False
        except Exception:
            pass
    if cond.get("tr"):
        from .effects import _trait_has
        try:
            if not _trait_has(ci, cond["tr"]):
                return False
        except Exception:
            pass
    return True


def _icon_extend_pool(game, p, icon, base) -> list:
    """把「<icon>の効果で…を選んでよい」指定的控室卡并入候选池（保持原顺序、追加式）。"""
    pool = list(base)
    seen = {id(c) for c in pool}
    for scope, names, kind, cond in _icon_extend_entries(game, p, icon):
        if scope != "wr":
            continue
        for c in list(getattr(p, "waiting_room", None) or []):
            if id(c) in seen:
                continue
            if _icon_extend_match(c, names, kind, cond):
                pool.append(c)
                seen.add(id(c))
    return pool


def _apply_trigger_icon(game: Game, p: PlayerState, attacker: CardInstance, icon: str, revealed: CardInstance):
    """Apply one trigger icon. Returns True when the icon produced an interactive
    prompt (choose/ask) -- that interaction doubles as the player's confirmation,
    so the reveal popup can auto-close; False means no interaction happened and
    the player must confirm the reveal manually."""
    icon = str(icon).lower()
    if icon == "lonewind":
        icon = "return"   # LoneWind (AN-94 获得的风触发图标) 按风触发处理
    if icon == "salvage":
        icon = "comeback"   # salvage（回收，東方 CX 等）：控室角色可选回手（与 comeback 同效果）
    opp = game.other(p)
    controller = getattr(game, "_current_controller", None)
    if icon == "soul":
        attacker.soul_bonus += 1
        game.log(f"[触发] 魂：{attacker.card.name} +1 灵魂")
        _trig_record(game, "魂（+1）")   # 必发效果：不标注执行状态
        return False
    if icon == "doublesoul":
        # 爆（双魂）：魂+2 （必发）
        attacker.soul_bonus += 2
        game.log(f"[触发] 爆：{attacker.card.name} +2 灵魂")
        _trig_record(game, "魂+2")
        return False
    if icon == "return":
        # ST AR-15: 【永】你无法因【风】的效果将对方的角色卡返回手牌 --
        # OverrideTriggerIconEffect Wind/LoneWind turns the wind trigger into
        # an empty effect while she is on stage
        for ci2 in p.all_stage_chars():
            for st in ci2.extra_abilities:
                if getattr(st, "op", None) == "OverrideTriggerIconEffect" and st.args:
                    a = str(st.args[0]).lower()
                    if "wind" in a or "lone" in a:
                        game.log(f"[触发] 风：{attacker.card.name} 的风触发被改变，不返回角色")
                        _trig_record(game, "风：被改变不执行")
                        return False
        chars = opp.all_stage_chars()
        if chars and controller is not None:
            chosen = controller.choose_cards(EffectContext(game, p, attacker, controller), chars, 0, 1,
                                             prompt="触发·返：选择要返回手牌的对方角色（可不选）")
            for c in chosen:
                game.move_to(c, "hand")
                game.log(f"[触发] 返：{c.card.name} 返回手牌")
            _trig_record(game, "风：执行" if chosen else "风：未执行")
            return True
        _trig_record(game, "风：未执行（无角色可选）")
        return False
    if icon == "pool":
        # 袋（堆费）：选择发动——将牌库顶加入费用区
        if not p.deck:
            game.do_refresh(p)      # 牌库空：先更新（从山札取卡前空则刷新）
            if not p.deck:
                _trig_record(game, "袋：未执行（牌库空且无法刷新）")
                return False
        if controller is not None:
            top = p.deck[-1]
            asked = controller.ask_yes_no(EffectContext(game, p, attacker, controller),
                                          f"触发·袋：将牌库顶 1 张加入费用区？（否=不发动）")
        else:
            asked = True
        if asked:
            t = p.deck.pop()
            t.zone = "stock"
            p.stock.append(t)
            game.log("    [触发] 袋：牌库顶 1 张进费用区（背面，不公开）")
            _trig_record(game, "袋：执行")
        else:
            game.log("[触发] 袋：选择不发动")
            _trig_record(game, "袋：未执行")
        return False
    if icon == "comeback":
        chars = [c for c in p.waiting_room if c.is_character]
        # [NIK-46] salvage/comeback 的「<名>を選んでよい」扩展统一走 helper
        #   （兼容旧 Tag SalvageSelect，行为不变）。
        chars = _icon_extend_pool(game, p, icon, chars)
        if chars and controller is not None:
            chosen = controller.choose_cards(EffectContext(game, p, attacker, controller), chars, 0, 1,
                                             prompt="触发·回：选择等待室中要回手的卡（可不选）")
            for c in chosen:
                game.move_to(c, "hand")
                game.log(f"[触发] 回：{c.card.name} 回到手牌")
            _trig_record(game, "回：执行" if chosen else "回：未执行")
            return True
        _trig_record(game, "回：未执行（无角色可选）")
        return False
    if icon == "draw":
        # 抽（抽1）：选择发动
        if controller is not None:
            asked = controller.ask_yes_no(EffectContext(game, p, attacker, controller),
                                          "触发·抽：抽 1 张？（否=不发动）")
        else:
            asked = True
        if asked:
            game.draw(p, 1)
            game.log("[触发] 抽：抽 1 张")
            _trig_record(game, "抽1：执行")
        else:
            game.log("[触发] 抽：选择不发动")
            _trig_record(game, "抽1：未执行")
        return False
    if icon == "shot":
        attacker.extra_abilities.append(Step("ShotTrigger"))
        game.log("[触发] 射：本次伤害被取消时烧 1")
        _trig_record(game, "射")   # 必发/条件触发：不标注执行状态
        return False
    if icon == "treasure":
        # 宝：翻到的触发卡加入手牌，然后查看牌库顶 1 张，可选择加入费用区
        game.move_to(revealed, "hand")
        game.log(f"[触发] 宝：{revealed.card.name} 回到手牌")
        _trig_record(game, f"宝：回收执行（{revealed.card.name}）")
        if not p.deck:
            game.do_refresh(p)
        if p.deck and controller is not None:
            top = p.deck[-1]
            asked = controller.ask_yes_no(EffectContext(game, p, attacker, controller),
                                          f"宝：将牌库顶 1 张加入费用区？（否=留在牌库顶）")
            if asked:
                t = p.deck.pop()
                t.zone = "stock"
                p.stock.append(t)
                game.log("    [触发] 宝：牌库顶 1 张加入费用区（背面，不公开）")
                _trig_record(game, "宝：堆费执行")
            else:
                game.log("[触发] 宝：不将牌库顶加入费用区")
                _trig_record(game, "宝：堆费未执行")
            return True
        return False
    if icon == "gate":
        # OverrideTriggerIconEffect (e.g. Directly Under the Boss, Makima):
        # when a DOOR trigger fires while that character is on stage, you may
        # return a "First Inderect Kiss" from the waiting room instead
        override = False
        for ci2 in p.all_stage_chars():
            for st in ci2.extra_abilities:
                if getattr(st, "op", None) == "OverrideTriggerIconEffect" and st.args \
                        and "door" in str(st.args[0]).lower():
                    override = True
                    break
        if override and controller is not None:
            kiss = [c for c in p.waiting_room
                    if c.card.name == "First Inderect Kiss"
                    or "First Inderect Kiss" in getattr(c.card, "aliases", [])]
            if kiss:
                asked = controller.ask_yes_no(EffectContext(game, p, attacker, controller),
                                              f"触发·门：改为从等待室回手 'First Inderect Kiss'？")
                if asked:
                    game.move_to(kiss[0], "hand")
                    game.log("[触发] 门（替代）：First Inderect Kiss 回到手牌")
                    _trig_record(game, "门：执行（替代回收）")
                else:
                    _trig_record(game, "门：未执行")
                return True
            return False
        climaxes = [c for c in p.waiting_room if c.card.is_climax]
        # [NIK-46] 门效果的「<名>を選んでよい」扩展（兼容 NIK-43 旧标记）。
        climaxes = _icon_extend_pool(game, p, "gate", climaxes)
        if climaxes and controller is not None:
            chosen = controller.choose_cards(EffectContext(game, p, attacker, controller), climaxes, 0, 1,
                                             prompt=("触发·门：选择等待室中要回手的卡（可不选）"
                                                     if _icon_extend_entries(game, p, "gate")
                                                     else "触发·门：选择等待室中要回手的高潮（可不选）"))
            for c in chosen:
                game.move_to(c, "hand")
                game.log(f"[触发] 门：{c.card.name} 回到手牌")
            _trig_record(game, "门：执行" if chosen else "门：未执行")
            return True
        _trig_record(game, "门：未执行（无高潮可选）")
        return False
    if icon == "standby":
        # 共用 standby 效果（do_standby_effect，控室选 <=自己等级+1 角色横置到空位）：
        # 与 standby CX 放置高潮区（_execute_entry OnClimaxPlay 空 body 形态）同实现。
        # 返回值 True=放置成功；False=放弃/无候选/无空位。有候选即发生了选择交互
        # （弹窗兼作确认，可自动关闭翻出提示），无候选则需手动确认。
        if controller is not None:
            pool = [c for c in p.waiting_room
                    if c.is_character and c.level <= p.level_number + 1]
            ok = do_standby_effect(game, p, controller, source=attacker,
                                   prompt_head="触发·待机")
            _trig_record(game, "待机：执行" if ok else
                         ("待机：未执行（无角色可选）" if not pool else "待机：未执行"))
            return bool(pool)
        _trig_record(game, "待机：未执行")
        return False
    if icon == "bounce":
        # bounce（バウンス）：相手のキャラを1枚選び手札に戻してよい
        # （魂+1 由 json 双值 soul 提供，此分支只处理回手）
        oppb = game.other(p)
        chb = oppb.all_stage_chars()
        if chb and controller is not None:
            chosen = controller.choose_cards(EffectContext(game, p, attacker, controller), chb, 0, 1,
                                             prompt="触发·跳返：选择要返回手牌的对方角色（可不选）")
            for c in chosen:
                game.move_to(c, "hand")
                game.log(f"[触发] 跳返：{c.card.name} 返回手牌")
            _trig_record(game, "跳返：执行" if chosen else "跳返：未执行")
            return True
        _trig_record(game, "跳返：未执行（无角色可选）")
        return False
    if icon == "focus":
        # focus（ミッドサマー）：控え室のイベントかコスト０以下のキャラを1枚まで選び手札に戻してよい
        pool = [c for c in p.waiting_room
                if getattr(c.card, "is_event", False)
                or (getattr(c, "is_character", False) and (getattr(c.card, "cost", 0) or 0) <= 0)]
        pool = _icon_extend_pool(game, p, "focus", pool)   # [NIK-46]
        if pool and controller is not None:
            chosen = controller.choose_cards(EffectContext(game, p, attacker, controller), pool, 0, 1,
                                             prompt="触发·聚：选择休息室的事件或费用 0 角色回手（可不选）")
            for c in chosen:
                game.move_to(c, "hand")
                game.log(f"[触发] 聚：{c.card.name} 回到手牌")
            _trig_record(game, "聚：执行" if chosen else "聚：未执行")
            return True
        _trig_record(game, "聚：未执行（无候选）")
        return False
    if icon == "discovery":
        # discovery：山札上から3枚まで公開、キャラを1枚まで選び手札へ、残り控え室に置く
        if not p.deck:
            _trig_record(game, "发现：未执行（牌库空）")
            return False
        n = min(3, len(p.deck))
        top = list(p.deck[-n:])
        for c in top:
            p.deck.remove(c)
        chars = [c for c in top if getattr(c, "is_character", False)]
        chosen = []
        if chars and controller is not None:
            chosen = controller.choose_cards(EffectContext(game, p, attacker, controller), chars, 0, 1,
                                             prompt="触发·发现：公开牌库顶至多3张，选择至多1角色回手（其余进休息室）")
        for c in top:
            if c in chosen:
                game.move_to(c, "hand")
                game.log(f"[触发] 发现：{c.card.name} 回到手牌")
            else:
                game.move_to(c, "waitingroom")
        _trig_record(game, "发现：执行")
        return True
    if icon == "chance":
        # chance：このカードを控え室に置き、山札上から2枚まで公開、1枚選びストック置場、残り手札に加える
        game.move_to(revealed, "waitingroom")
        game.log(f"[触发] 机会：{revealed.card.name} 进入休息室")
        if p.deck:
            n = min(2, len(p.deck))
            top = list(p.deck[-n:])
            for c in top:
                p.deck.remove(c)
            chosen = []
            if controller is not None:
                chosen = controller.choose_cards(EffectContext(game, p, attacker, controller), top, 1, 1,
                                                 prompt="触发·机会：公开牌库顶至多2张，选择1张进费用区（其余加入手牌）")
            if not chosen and top:
                chosen = [top[0]]
            for c in top:
                if c in chosen:
                    game.move_to(c, "stock")
                    game.log(f"[触发] 机会：{c.card.name} 进入费用区")
                else:
                    game.move_to(c, "hand")
                    game.log(f"[触发] 机会：{c.card.name} 加入手牌")
        _trig_record(game, "机会：执行")
        return True
    if icon == "choice":
        # choice 触发：「あなたの控え室の soul 触发キャラ1枚を手札に戻すかストック置場に置く」
        # （SBY/W77-021 等标准；PJS/S109-001 神代類 效果允许额外选控室中两张指定事件回手）
        if controller is not None:
            chars = [c for c in p.waiting_room if c.is_character and "soul" in c.card.triggers]
            # [NIK-46] choice 的扩展统一走 helper：兼容旧 ChoiceExtendWR（限事件/
            #   cx=…:lvl…:tr… 条件形——原先该形态**从未被消费**）与旧 IconEffectExtendWR。
            pool = _icon_extend_pool(game, p, "choice", list(chars))
            if pool:
                chosen = controller.choose_cards(EffectContext(game, p, attacker, controller), pool, 0, 1,
                                                 prompt="触发·选：选择带魂触发的角色或指定事件回手/进费（可不选）")
                for c in chosen:
                    if c.card.is_event:
                        game.move_to(c, "hand")   # 事件不能进库存 → 直接回手
                        game.log(f"[触发] 选：{c.card.name}（choice扩展）回到手牌")
                    elif controller.ask_yes_no(EffectContext(game, p, attacker, controller),
                                               f"将 {c.card.name} 回到手牌？（否=进费用区）"):
                        game.move_to(c, "hand")
                    else:
                        game.move_to(c, "stock")
                _trig_record(game, "选：执行" if chosen else "选：未执行")
                return True
        _trig_record(game, "选：未执行（无角色可选）")
        return False
    return False


def _resolve_shot(game: Game, p: PlayerState, attacker: CardInstance, damage_canceled: bool):
    if damage_canceled and any(hasattr(ab, "op") and ab.op == "ShotTrigger" for ab in attacker.extra_abilities):
        # あなたの[[shot.gif]]の効果で与えるダメージを＋N（获得能力的射击伤害加成）
        bonus = sum(1 for ab in attacker.extra_abilities
                    if getattr(ab, "op", None) == "IncShotDamage")
        game.deal_damage(game.other(p), 1 + bonus, attacker)
        game.log(f"[触发] 射击生效：伤害被取消，造成 {1 + bonus} 点伤害")
    attacker.extra_abilities = [ab for ab in attacker.extra_abilities
                                if not (hasattr(ab, "op") and ab.op == "ShotTrigger")]


def _has_tag_in_steps(steps, want: str) -> bool:
    """[NIK-70] 步骤树里是否有 `Tag <want>`（递归 children）。"""
    for st in steps or []:
        if getattr(st, "op", None) == "Tag" \
                and any(want in str(a) for a in (getattr(st, "args", None) or [])):
            return True
        if _has_tag_in_steps(getattr(st, "children", None), want):
            return True
    return False


def _has_special_in_steps(steps, want: str) -> bool:
    """[NIK-70b] 步骤树里是否有 `GainSpecialEffect <want>`（递归 children）。"""
    for st in steps or []:
        if getattr(st, "op", None) == "GainSpecialEffect" \
                and any(want in str(a) for a in (getattr(st, "args", None) or [])):
            return True
        if _has_special_in_steps(getattr(st, "children", None), want):
            return True
    return False


def _has_great_performance(ci: CardInstance) -> bool:
    """[NIK-70] 是否持有「大活躍」。

    两种来源：
      · 中英池【永】：cont 的 `GainAbility GiveSelf > GainSpecialEffect
        GreatPerformance` ⇒ cont 应用时挂到 `extra_abilities`；
      · jp 池 / 部分中英池：卡面 **cont（【永】）** 里的 `Tag 大活躍`。
    **只看 cont**：获得型（如 BD/W95-055 的「加速」）把 `Tag(大活躍)` 放在
    auto 能力体内，未结算时不得视为拥有。
    """
    if _has_special(ci, "GreatPerformance"):
        return True
    # [NIK-72] extra_abilities 上的 `GainAbility(GiveSelf)` 包装里嵌的 GainSpecialEffect
    #   （GFL/SZ11-016「直到对方回合结束获得大活躍」走这条；NIK-70 只查了扁平形态）
    if _has_special_in_steps(getattr(ci, "extra_abilities", None), "GreatPerformance"):
        return True
    _card = getattr(ci, "card", ci)
    for ab in (getattr(_card, "abilities", None) or []):
        if getattr(ab, "kind", "") != "cont":
            continue
        if _has_tag_in_steps(getattr(ab, "body", None), "大活躍"):
            return True
        # [NIK-70b] 个别池把 GainSpecialEffect 直接内联在 cont 里（不经 GiveSelf
        #   应用 ⇒ refresh_continuous 前 extra_abilities 上还没有）⇒ 一并识别。
        if _has_special_in_steps(getattr(ab, "body", None), "GreatPerformance"):
            return True
    return False


def _opp_center_great_performance(game: Game, p: PlayerState):
    """[NIK-70c] **被攻击方**（对手）前列中央若有「大活躍」卡 ⇒ 返回该卡，否则 None。

    用户裁定（2026-10-03）：**对方所有角色的攻击都视为对这张卡的正面攻击**
    ⇒ 不要求攻击者与它同列；侧击/直击/打别列的正面攻击都被它接管。
    （大活躍只在**前列中央**生效：相手がアタックする時、前列の中央の枠に
      いるなら、かわりにフロントアタック。）
    """
    face = game.other(p).stage.get(1)
    if face is None or getattr(face, "zone", "") != "stage":
        return None
    return face if _has_great_performance(face) else None


def _has_special(ci: CardInstance, name: str) -> bool:
    """源卡（CardInstance）是否持有指定的 GainSpecialEffect 效果。"""
    return any(getattr(ab, "op", None) == "GainSpecialEffect" and name in (ab.args or [])
               for ab in getattr(ci, "extra_abilities", []) or [])


def _ctrl_for(game: Game, player: PlayerState):
    """Controller of a given player (for effect decisions)."""
    if player is game.players[1]:
        return getattr(game, "controller_p2", None)
    return getattr(game, "controller_p1", None)


def _human_ctrl(game: Game):
    """[UI-TRIG-3] 人类 controller（没有则 None）。

    触发检查是**公开信息**：对方（AI）触发时，人类玩家也要在触发检查这一刻
    看到翻出的卡，而不是等到反击确认窗口。
    """
    for _c in (getattr(game, "controller_p1", None),
               getattr(game, "controller_p2", None)):
        if _c is not None and getattr(_c, "is_human", False):
            return _c
    return None


def _battle_step(game: Game, p: PlayerState, attacker: CardInstance, defender: CardInstance):
    # 自卫：任一方已不在场（或不在对方原正面枠）时不做力量比较——调用方已在
    # 第4步做过在位检查，这里是事件链中二次离场（如倒置触发中离场）的兜底
    def _is_on_stage(ci):
        _st = (ci.owner.stage if ci.owner is not None else None)
        return _st is not None and any(x is ci for x in _st.values())
    if not (_is_on_stage(attacker) and _is_on_stage(defender)):
        game.log(f"[战斗] 力量比较跳过（{attacker.card.name} 或 {defender.card.name} 已离场）")
        return
    ap = attacker.power
    dp = defender.power
    game.log(f"[战斗] {attacker.card.name}({ap}) vs {defender.card.name}({dp})")
    attacker.battle_opponent = defender
    defender.battle_opponent = attacker
    # 反转免疫（そのターン中、このカードは【リバース】しない）
    def _cant_rev(ci):
        return any(getattr(ab, "op", None) == "CantReverse"
                   for ab in getattr(ci, "extra_abilities", []) or [])
    def _team_no_rev(ci):
        # そのターン中、あなたのキャラすべては【リバース】しない
        # （IMC/W41-008 未央 等：標記掛在發動者=己方場上卡，
        # 倒置結算按 owner 方整體免疫）
        own = ci.owner
        if own is None:
            return False
        return any(getattr(ab, "op", None) == "GainSpecialEffect"
                   and "AllCharsCantReverse" in (ab.args or [])
                   for c2 in own.all_stage_chars()
                   for ab in getattr(c2, "extra_abilities", []) or [])
    def _foe_no_rev(ci):
        # バトル相手带 CantReverseWithFoe（『このカードのバトル相手とこのカードは
        # リバースしない』，OVL/S99-032 赋予能力）→ 本方也不反转
        foe = ci.battle_opponent
        return bool(foe) and any(getattr(ab, "op", None) == "CantReverseWithFoe"
                                 for ab in getattr(foe, "extra_abilities", []) or [])
    if ap > dp:
        if not (_cant_rev(defender) or _foe_no_rev(defender) or _team_no_rev(defender)):
            defender.state = "reverse"
            game.log(f"[战斗] {defender.card.name} 被倒置")
            trigger_auto(game, p, "OnReverseOpponent", source=attacker, controller=_ctrl_for(game, p),
                         extra={"battle_opponent": defender, "target": defender})
            trigger_auto(game, p, "OnOtherBattleOpponentReversed", source=attacker,
                         controller=_ctrl_for(game, p),
                         extra={"battle_opponent": defender, "target": defender})
            trigger_auto(game, game.other(p), "OnReversed", source=defender,
                         controller=_ctrl_for(game, game.other(p)),
                         extra={"battle_opponent": attacker})
            trigger_auto(game, game.other(p), "OnMyCharReversed", source=defender,
                         controller=_ctrl_for(game, game.other(p)),
                         # [R343] 事件主体＝被反转的那张（「そのキャラを…」由 extra_target 提供）
                         extra={"battle_opponent": attacker, "target": defender})
            trigger_auto(game, p, "OnOppCharReversed", source=defender,
                         controller=_ctrl_for(game, p),
                         extra={"battle_opponent": attacker})
            trigger_auto(game, game.other(p), "OnOtherBattleReversed", source=defender,
                         controller=_ctrl_for(game, game.other(p)),
                         # [R342] 与同页 `OnReverseOpponent`/`OnOtherBattleOpponentReversed`
                         #   一致：把被反转的角色作为事件主体带上，供「そのキャラを…」
                         #   （`RZ/S55-078` 的 RestTarget 等）消费。
                         extra={"battle_opponent": attacker, "target": defender})
        else:
            game.log(f"[战斗] {defender.card.name} 免疫反转（リバースしない）")
    elif ap < dp:
        if not (_cant_rev(attacker) or _foe_no_rev(attacker) or _team_no_rev(attacker)):
            attacker.state = "reverse"
            game.log(f"[战斗] {attacker.card.name} 被倒置")
            trigger_auto(game, p, "OnReversed", source=attacker, controller=_ctrl_for(game, p),
                         extra={"battle_opponent": defender})
            trigger_auto(game, p, "OnMyCharReversed", source=attacker, controller=_ctrl_for(game, p),
                         extra={"battle_opponent": defender, "target": attacker})   # [R343]
            trigger_auto(game, game.other(p), "OnOppCharReversed", source=attacker,
                         controller=_ctrl_for(game, game.other(p)),
                         extra={"battle_opponent": defender})
            trigger_auto(game, game.other(p), "OnReverseOpponent", source=defender,
                         controller=_ctrl_for(game, game.other(p)),
                         extra={"battle_opponent": attacker, "target": attacker})
            trigger_auto(game, game.other(p), "OnOtherBattleOpponentReversed", source=defender,
                         controller=_ctrl_for(game, game.other(p)),
                         extra={"battle_opponent": attacker, "target": attacker})
        else:
            game.log(f"[战斗] {attacker.card.name} 免疫反转（リバースしない）")
    else:
        # 平局：双方倒置（免疫方不倒）
        if not (_cant_rev(attacker) or _foe_no_rev(attacker) or _team_no_rev(attacker)):
            attacker.state = "reverse"
        if not (_cant_rev(defender) or _foe_no_rev(defender) or _team_no_rev(defender)):
            defender.state = "reverse"
        game.log(f"[战斗] 平局，双方倒置")
        trigger_auto(game, p, "OnReverseOpponent", source=attacker, controller=_ctrl_for(game, p),
                     extra={"battle_opponent": defender, "target": defender})
        trigger_auto(game, p, "OnOtherBattleOpponentReversed", source=attacker,
                     controller=_ctrl_for(game, p),
                     extra={"battle_opponent": defender, "target": defender})
        trigger_auto(game, p, "OnReversed", source=attacker, controller=_ctrl_for(game, p),
                     extra={"battle_opponent": defender})
        trigger_auto(game, p, "OnMyCharReversed", source=attacker, controller=_ctrl_for(game, p),
                     extra={"battle_opponent": defender, "target": attacker})   # [R343]
        trigger_auto(game, game.other(p), "OnOppCharReversed", source=attacker,
                     controller=_ctrl_for(game, game.other(p)),
                     extra={"battle_opponent": defender})
        trigger_auto(game, game.other(p), "OnReversed", source=defender,
                     controller=_ctrl_for(game, game.other(p)),
                     extra={"battle_opponent": attacker})
        trigger_auto(game, game.other(p), "OnMyCharReversed", source=defender,
                     controller=_ctrl_for(game, game.other(p)),
                     extra={"battle_opponent": attacker, "target": defender})   # [R343]
        trigger_auto(game, p, "OnOppCharReversed", source=defender,
                     controller=_ctrl_for(game, p),
                     extra={"battle_opponent": attacker})
        trigger_auto(game, game.other(p), "OnReverseOpponent", source=defender,
                     controller=_ctrl_for(game, game.other(p)),
                     extra={"battle_opponent": attacker, "target": attacker})
        trigger_auto(game, game.other(p), "OnOtherBattleOpponentReversed", source=defender,
                     controller=_ctrl_for(game, game.other(p)),
                     extra={"battle_opponent": attacker, "target": attacker})
    refresh_continuous(p)
    refresh_continuous(game.other(p))
    # 联机：发生倒置时立即广播倒置状态并短暂停留，让双方看到倒置画面，
    # 再进入再演阶段（否则倒置瞬间被"再演横置上场"覆盖，看不到倒置）
    rev_any = any(c.state == "reverse" for c in (attacker, defender)
                  if c.zone == "stage")
    if rev_any:
        cb = getattr(game, "ui_attack_cb", None)
        if cb is not None:
            try:
                cb(attacker, defender, "battle")
                import time
                time.sleep(0.6)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# encore phase
# ---------------------------------------------------------------------------

def _notify_retire_reason(game: Game, ci, owner):
    """退場理由の説明弹窗：パワー0以下退場（game._retire_reason 設定済み）または
    相手の効果による退場（_effect_actor がオーナー以外）のとき、オーナー（人間）の
    controller.notify で説明を出す。それ以外（自効果/アンコール/カバー等）は通知しない。"""
    reason = getattr(game, "_retire_reason", None)
    game._retire_reason = None   # 使い切り
    if not reason:
        actor = getattr(game, "_effect_actor", None)
        if actor is not None and actor is not owner:
            reason = f"对方的效果（{actor.name}）"
    if not reason:
        return
    ctrl = _ctrl_for(game, owner)
    if ctrl is None or not getattr(ctrl, "is_human", False):
        return
    notify = getattr(ctrl, "notify", None)
    if notify is None:
        return
    try:
        notify(EffectContext(game, owner, ci, ctrl),
               "角色退场",
               f"{ci.card.name} 因{reason}被送入休息室。")
    except Exception:
        pass


def _queue_retire_events(game: Game, ci: CardInstance):
    """角色从舞台进入休息室（任何时机）：把"再演"与"进入休息室时"效果事件
    加入全局处理队列，供玩家自选顺序（再演阶段开始时批量处理的倒置角色除外，
    由 _encore_phase 的 _encore_batch 标记跳过——该流程同样入队后统一处理）。"""
    try:
        if game.game_over():
            return
        if getattr(game, "_replacing", False):
            return                     # 替换登场中：旧角色由 fire_cover_and_play 处理
        owner = ci.owner
        if owner is None:
            return
        # 退場理由の説明弹窗（パワー0以下 / 相手の効果）——オーナーが人間なら
        try:
            _notify_retire_reason(game, ci, owner)
        except Exception:
            pass
        # 再演事件（任何时机角色进休息室都可宣言再演）——有効性マーク
        ci._encore_offer = True
        game.event_queue.append(("encore", owner, ci))
        # "进入休息室时"效果事件
        for (c2, ab, key) in _collect_pending(game, owner, "OnSentFromStageToWaitingRoom",
                                              source=ci, extra=None, include_memory=False):
            game.event_queue.append(("trigger", owner, c2, ab, key,
                                     "OnSentFromStageToWaitingRoom"))
        # [AUD1] 「**他の**あなたの…が舞台から控え室に置かれた時」＝ `OnOtherLeavesStage`
        #   （全池 10 张，此前无广播 ⇒ 永不触发）：同一时点、source=退场卡，
        #   收集集合走 `_collect_pending` 的「己方全员」名单（该卡已离场，不含它自己）。
        for (c2, ab, key) in _collect_pending(game, owner, "OnOtherLeavesStage",
                                              source=ci, extra=None, include_memory=False):
            game.event_queue.append(("trigger", owner, c2, ab, key,
                                     "OnOtherLeavesStage"))
    except Exception:
        pass


def _flush_event_queue(game: Game):
    """处理全局事件队列：同时触发的再演/自效果让玩家自选顺序（卡图）。"""
    guard = 0
    while getattr(game, "event_queue", None) and not game.game_over():
        guard += 1
        if guard > 20:
            game.log("[警告] 事件队列循环超限")
            game.event_queue = []
            return
        events = game.event_queue
        game.event_queue = []
        ctrl = getattr(game, "_current_controller", None)
        if ctrl is None:
            ctrl = getattr(game, "controller_p1", None) or getattr(game, "controller_p2", None)
        if ctrl is not None:
            _run_event_queue(game, events, ctrl)


def _encore_phase(game: Game, p: PlayerState, controller):
    _pause_wait(game)
    game.log("[再演阶段]")
    opp = game.other(p)
    # 再演步骤开始之际（如 M4A1 的高潮联动：StartMyEncorePhase）
    if not game.game_over():
        trigger_auto(game, p, "StartMyEncorePhase", source=None, controller=controller)
    if not game.game_over():
        _fire_scheduled(game, p, "StartMyEncorePhase")   # UntilStartOfNextMyEncore 调度
    if not game.game_over():
        # 对 opp 而言这是"对手的再演阶段"（相手のアンコールステップの始めに，557 GBF/S134）
        trigger_auto(game, opp, "StartOpponentEncorePhase", source=None,
                     controller=_ctrl_for(game, opp))
    if not game.game_over():
        # 批 AUD-5：与 StartMyEncorePhase 对称——让「相手のアンコールステップの始めに」
        #   注册的定时效果（SendSelfAtOpponentEncore 等）真正触发；
        #   custom_events 以 (id(player), when) 为键，与己方 My 版互不串扰。
        _fire_scheduled(game, opp, "StartOpponentEncorePhase")
    # 再演阶段开始时：批量把倒置角色送入休息室（move_to 钩子自动把
    # "再演"与"进入休息室时"效果事件加入处理队列）
    # 効果外の退場（アンコール）なので原因判定用の actor をリセット
    game._effect_actor = None
    game._encore_batch = True
    try:
        for player in (p, opp):
            guard = 0
            while True:
                guard += 1
                if guard > 30:
                    game.log(f"[警告] 再演退场循环超限（{player.name}）")
                    break
                rev = [c for c in player.all_stage_chars() if c.state == "reverse"]
                if not rev:
                    break
                ci = rev[0]
                pos = _pos_of(player, ci)
                ci.retired_from = pos
                game.move_to(ci, "waitingroom")
                game.retired_this_turn.append(ci)
                game.log(f"[退场] {ci.card.name} 进入等待室")
    finally:
        game._encore_batch = False
    # 处理队列：再演/退场效果自选顺序（人类卡图选择，AI 按序）
    _flush_event_queue(game)


def _ev_is_peek(ev) -> bool:
    """该事件是不是「检视对手牌库底 ⇒ 放底/送休息室」的 097 类能力（按效果 op 判，不认卡号）。"""
    try:
        if not ev or ev[0] != "trigger":
            return False
        stack = [getattr(ev[3], "__dict__", None)]
        seen = set()
        while stack:
            st = stack.pop()
            if st is None:
                continue
            if isinstance(st, (list, tuple, set)):
                stack.extend(st)
                continue
            if isinstance(st, dict):
                stack.extend(st.values())
                continue
            if id(st) in seen:
                continue
            seen.add(id(st))
            if str(getattr(st, "op", "")) == "OpponentPeekBottomPlaceBottomOrWR":
                return True
            _d = getattr(st, "__dict__", None)
            if isinstance(_d, dict):
                stack.append(_d)
            _ch = getattr(st, "children", None)
            if _ch:
                stack.append(_ch)
        return False
    except Exception:
        return False


def _run_event_queue(game: Game, events: list, controller):
    """通用处理队列：同时触发的自效果 / 再演事件自选顺序。
    事件格式：("encore", player, ci) 或 ("trigger", player, ci, ab, key, trig_name)。
    回合玩家（controller）优先处理自己的事件；联机时向双方广播队列状态，
    客户端显示双方效果详情，等待中的项标记「等待中」。"""
    auto_rest = False
    events0 = list(events)   # 原始快照：同卡多效果按产生顺序（≈卡面能力序）编 能力N
    total = len(events)
    done = 0
    is_net = getattr(controller, "room", None) is not None
    while events and not game.game_over():
        # 用户规格（2026-09-26）：097「看到潮就停」⇒ 让 029 的磨底（OnAttack）先结算。
        # 这批里若还有别的（非 peek）事件，就把 peek 事件整批挪到**下一批**，
        # 等 029 磨完再继续（磨完时 effects 会置 `_peek_after_mill`）。
        if getattr(controller, "_peek_pending_hold", False):
            _pk = [e for e in events if _ev_is_peek(e)]
            _other = [e for e in events if not _ev_is_peek(e)]
            _r = int(getattr(controller, "_peek_hold_rounds", 0) or 0)
            if _pk and _other and _r < 2:
                controller._peek_hold_rounds = _r + 1
                for _e in _pk:
                    events.remove(_e)
                game.event_queue.extend(_pk)
                game.log("    [顺序] 097 看到潮 ⇒ 推迟 %d 条 097 到 029 磨底之后" % len(_pk))
                continue
        # only the human controller's OWN events are offered for ordering;
        # opponent events resolve automatically in queue order
        is_human = getattr(controller, "is_human", False)
        if is_human:
            my_events = [i for i, e in enumerate(events) if e[1] is getattr(controller, "player", None)]
        else:
            my_events = list(range(len(events)))
        # 联机：向双方广播当前队列状态（双方效果详情 + 等待中标记）
        if is_net:
            try:
                bq = getattr(controller, "broadcast_event_queue", None)
                if bq is not None:
                    bq(game, list(events), done, total)
            except Exception:
                pass
        if auto_rest or len(events) == 1 or len(my_events) <= 1 or not is_human or not my_events:
            if my_events and len(my_events) <= 1 and not auto_rest and len(events) > 1:
                # 只有 1 项可排序：不显示队列选择窗，直接处理该项（其余对手事件按序）
                ev = events.pop(my_events[0])
            else:
                ev = events.pop(0)
        else:
            pickable = [i for i in my_events]
            # 效果事件选项文本剥离共享触发头（同触发多条效果可区分是哪条）
            try:
                from .abilities import _distinct_texts as _dtexts
            except Exception:
                _dtexts = None
            eff_texts = {}
            if _dtexts is not None:
                raw = []
                order = []
                for i in pickable:
                    e = events[i]
                    if e[0] != "encore":
                        _, _pl, _ci, ab, _k, _tg = e
                        raw.append(ab.text or ab.trigger or "")
                        order.append(i)
                if raw:
                    for i, s in zip(order, _dtexts(raw, maxlen=40)):
                        eff_texts[i] = s
            # 同卡多效果：队列剩余 ≥2 条同卡效果时选项标「能力N」（按 events0
            # 快照中该卡效果的顺序编号，与 abilities._resolve_order 口径一致）
            eff_rank = {}
            _tmp_grp = {}
            for e0 in events0:
                if e0[0] != "encore":
                    _tmp_grp.setdefault(id(e0[2]), []).append(e0[3])
            for _abs in _tmp_grp.values():
                for _k2, _ab2 in enumerate(_abs, 1):
                    eff_rank[id(_ab2)] = _k2
            labels = []
            cards_data = []   # 每个事件对应的卡（用于卡图选择）
            for i in pickable:
                e = events[i]
                if e[0] == "encore":
                    _, pl, ci = e
                    _sl = slot_label_of(ci)
                    labels.append(f"再演 [{_sl or '位置不明'}] {ci.card.name}（{pl.name}，3费）")
                    cards_data.append({"card": ci, "label": "再演（3费）", "slot": _sl})
                else:
                    _, pl, ci, ab, _k, trig = e
                    rest_cnt = sum(1 for j in pickable
                                   if events[j][0] != "encore" and events[j][2] is ci)
                    _sl = slot_label_of(ci)
                    if rest_cnt > 1:
                        # 同卡多条效果：卡图下直接写「能力N」（按卡面能力顺序）
                        cap = "能力%d" % eff_rank.get(id(ab), 0) if eff_rank.get(id(ab)) else "能力?"
                        labels.append(f"效果 [{_sl or '位置不明'}]：{ci.card.name}（{cap}）")
                        cards_data.append({"card": ci, "label": cap, "slot": _sl})
                    else:
                        txt = eff_texts.get(i) or (ab.text or ab.trigger or "")[:30]
                        labels.append(f"效果 [{_sl or '位置不明'}]：{ci.card.name}（{txt}）")
                        cards_data.append({"card": ci, "label": txt[:20] or "触发效果",
                                           "slot": _sl})
            try:
                if hasattr(controller, "choose_encore_event"):
                    # 人类：显示卡图点击选择
                    choice = controller.choose_encore_event(
                        EffectContext(game, game.turn_player, None, controller),
                        cards_data)
                else:
                    choice = controller.choose_option(
                        EffectContext(game, game.turn_player, None, controller),
                        "处理队列：选择下一个要处理的事件（其余按顺序）：",
                        labels + ["全部按默认顺序"])
                if choice == len(pickable):
                    auto_rest = True
                    ev = events.pop(0)
                elif 0 <= choice < len(pickable):
                    ev = events.pop(pickable[choice])
                else:
                    ev = events.pop(0)
            except Exception:
                ev = events.pop(0)
        if game.game_over():
            return
        if ev[0] == "encore":
            _, pl, ci = ev
            try:
                _do_encore_one(game, pl, ci, _ctrl_for(game, pl))
            except Exception:
                pass   # 单个事件失败不中断队列剩余事件
        else:
            _, pl, ci, ab, key, trig = ev
            # 批 NP-4：OnOtherPlayedNormally 需要「刚登场的卡」作为 extra_target
            #（由 fire_cover_and_play 记在 game._last_played_target）
            _ex4 = None
            # [JP597] `OnMyCharPlacedFromNonStage`（『舞台以外から舞台に置かれた時』／回想）同样需要
            #   「刚登场的卡」当 extra_target（`TargetHasNoMarker` 判「その下にマーカーがない」）。
            if trig in ("OnOtherPlayedNormally", "OnMyCharPlacedFromNonStage"):
                _t4 = getattr(game, "_last_played_target", None)
                if _t4 is not None:
                    _ex4 = {"target": _t4}
            try:
                _execute_entry(game, pl, ci, ab, key, trig,
                               _ex4, _ctrl_for(game, pl))
            except Exception:
                pass   # 单个事件失败不中断队列剩余事件
        done += 1
        # 联机：处理完一个事件后再次广播（客户端刷新：该事件从队列消失）
        if is_net:
            try:
                bq = getattr(controller, "broadcast_event_queue", None)
                if bq is not None:
                    bq(game, list(events), done, total)
            except Exception:
                pass


def _do_encore_one(game: Game, player: PlayerState, ci: CardInstance, controller):
    if game.game_over() or ci.zone != "waitingroom" \
            or not getattr(ci, "_encore_offer", False):
        return   # 対象が休息室にいない / 退場後一度でも休息室を離れた → 再演しない
    # BlockOpponentEncore: 本回合对方不能再用演（回合玩家施加的限制）
    if "BlockOpponentEncore" in getattr(game, "block_opp", set()) \
            and player is not game.turn_player:
        return
    if controller.decide_encore(game, player, ci):
        if not _pay_encore_cost(game, player, ci, controller):
            return
        game._remove_from_zone(ci)   # remove from waiting room first
        pos = ci.retired_from if ci.retired_from is not None and player.stage[ci.retired_from] is None else game.first_free_stage(player)
        if pos == -1:
            pos = ci.retired_from if ci.retired_from is not None else 0
        player.stage[pos] = ci
        ci.zone = "stage"
        ci.state = "rest"
        ci.power_bonus = 0
        ci.soul_bonus = 0
        ci.power_opp_bonus = 0
        ci.soul_opp_bonus = 0
        ci.level_opp_bonus = 0
        ci._opp_bonus_ttl = 0
        game.log(f"[再演] {player.name} 再演 {ci.card.name}（位置 {pos}，横置）")
        # 再演=控室登场的场合：被再演卡自身触发「控え室から舞台に置かれた時」
        # （用户口径；再演非效果 → 不广播 OnPlayVia，fire_play=False 不触发登場句）
        try:
            from .effects import EffectContext, _fire_placed_on_stage
            _fire_placed_on_stage(EffectContext(game, player, None, controller),
                                  ci, "waitingroom")
        except Exception:
            pass


def _encore_ability_triggers(ci: CardInstance) -> List[str]:
    """All Encore trigger specs available for this card: built-in abilities plus
    conditionally-gained ones (GainAbility/HandEncoreTrait inside Cont blocks)."""
    triggers = []
    for ab in ci.card.abilities:
        if ab.kind == "auto" and ab.trigger.startswith("Encore"):
            triggers.append(ab.trigger)
    for st in ci.extra_abilities:
        if getattr(st, "op", None) == "EncoreAbility" and st.args:
            triggers.append(" ".join(str(a) for a in st.args))
    return triggers


def _pay_encore_cost(game: Game, player: PlayerState, ci: CardInstance, controller) -> bool:
    """Pay the encore cost of ci (custom Encore ability or the default 3 stock).
    Returns True when the cost was paid."""
    from .effects import EffectContext, _eval, _choose_cards
    specs = _encore_ability_triggers(ci)
    if specs:
        rest = specs[0][len("Encore"):].strip()
        ctx = EffectContext(game, player, ci, controller)
        if not rest:
            return True  # free encore
        parts = rest.split()
        if parts[0].isdigit():
            return game.pay_stock(player, int(parts[0]))
        if parts[0] == "Discard":
            n = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
            cond = " ".join(parts[2:]) if len(parts) > 2 else ""
            cards = [c for c in player.hand if not cond or _eval(ctx, cond, that=c)]
            if len(cards) < n:
                return False
            chosen = _choose_cards(ctx, cards, n, n, prompt="再演费用：选择要丢弃的卡牌")
            if len(chosen) < n:
                return False
            for c in chosen:
                game.move_to(c, "waitingroom")
            return True
        if parts[0] == "Clock":
            if not player.deck:
                game.do_refresh(player)
            if player.deck:
                top = player.deck.pop()
                top.zone = "clock"
                player.clock.append(top)
                game.check_level_up(player)
                return True
            return False
        if parts[0] == "SendStageChar":
            # 再演费用：己方舞台角色送休息室（あなたの舞台のキャラを1枚控え室に置く）
            n = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
            pool = [c for c in player.all_stage_chars() if c is not ci]
            if len(pool) < n:
                return False
            chosen = _choose_cards(ctx, pool, n, n, prompt="再演费用：选择要送入休息室的舞台角色")
            if len(chosen) < n:
                return False
            for c in chosen:
                game.move_to(c, "waitingroom")
            return True
        if parts[0] == "SendFromWaitingRoomToBottom":
            # 再演费用：控室条件卡→指定区底（クロック置場の下等，
            # 语义同 effects.SendFromWaitingRoomToBottom：排除再演主体 ci）
            n = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
            zl = parts[2].lower() if len(parts) > 2 else "clock"
            cond = " ".join(parts[3:]) if len(parts) > 3 else ""
            pool = [c for c in player.waiting_room if c is not ci
                    and (not cond or _eval(ctx, cond, that=c))]
            if len(pool) < n:
                return False
            chosen = _choose_cards(ctx, pool, n, n,
                                   prompt="再演费用：选择要放入区底部的卡牌")
            if len(chosen) < n:
                return False
            for c in chosen:
                game._remove_from_zone(c)
                c.zone = zl
                getattr(player, "waitingroom" if zl == "waitingroom" else zl).insert(0, c)
            if zl == "clock":
                game.check_level_up(player)
            return True
        # unknown custom cost: fall back to 3 stock
        return game.pay_stock(player, 3)
    return game.pay_stock(player, 3)


def _encore_cost_of(ci: CardInstance, player: PlayerState) -> Optional[int]:
    """Check card's own Encore ability for custom cost; None means default 3."""
    for ab in ci.card.abilities:
        if ab.kind == "auto" and ab.trigger.startswith("Encore"):
            # e.g. 'Encore Discard 1 IsCharacter' / 'Encore Clock' / 'Encore 2'
            rest = ab.trigger[len("Encore"):].strip()
            if not rest:
                return 0
            parts = rest.split()
            if parts[0].isdigit():
                return int(parts[0])
            # Discard N / Clock handled as special costs
            return None
    return None


# ---------------------------------------------------------------------------
# end phase
# ---------------------------------------------------------------------------

def _apply_delay_at_attack_end(game: Game, p: PlayerState, attacker: CardInstance, controller):
    """批 LANG-7：`DelayAtAttackEnd`（effects 侧挂 GainSpecialEffect 标记）在攻击结束时消费。

    卡文：「このカードのアタックの終わりに、（あなたは）このカードの正面のリバースしている
    キャラを1枚まで選び、クロック置場に置く」（水彩世界 选项2）。
    正面同列的角色最多 1 张 ⇒ 存在且已【リバース】时直接送入时计区（「1枚まで」的必然选择）。
    """
    if attacker is None or getattr(attacker, "zone", "") != "stage" or game.game_over():
        return
    marked = any(getattr(e, "op", None) == "GainSpecialEffect"
                 and any(str(a).startswith("DelayAtAttackEnd")
                         for a in (getattr(e, "args", None) or []))
                 for e in getattr(attacker, "extra_abilities", None) or [])
    if not marked:
        return
    pos = _pos_of(p, attacker)
    if pos not in CENTER_STAGE:
        return
    foe = game.front_facing(p, pos)
    if foe is None or getattr(foe, "zone", "") != "stage" or getattr(foe, "state", "") != "reverse":
        return
    game.log(f"[攻击结束] {attacker.card.name} 效果：{foe.card.name} → 时计区")
    game.move_to(foe, "clock")


def _fire_scheduled(game: Game, player: PlayerState, when: str):
    """Fire ScheduleEffectForTargets entries registered for this timing.
    targets 为空的调度（Until* 纯时点效果）对整个玩家执行一次 body。"""
    entries = game.custom_events.pop((id(player), when), [])
    if not entries:
        return
    for targets, body, ctx in entries:
        if not targets:
            sub = EffectContext(game, ctx.player, ctx.source, ctx.controller)
            try:
                execute(sub, body)
            except Exception:
                pass
            continue
        for ci in list(targets):
            sub = EffectContext(game, ctx.player, ctx.source, ctx.controller)
            sub.targets = [ci]
            sub.eval_that = ci
            try:
                execute(sub, body)
            except Exception:
                pass


def _end_phase(game: Game, p: PlayerState):
    _pause_wait(game)
    game.log("[结束阶段]")
    # scheduled effects: turn player's EndOfMyTurn, opponent's EndOfOpponentsTurn
    # (e.g. ST AR-15's temporary memory exile returns at EndOfOpponentsTurn)
    if not game.game_over():
        _fire_scheduled(game, p, "EndOfMyTurn")
        _fire_scheduled(game, game.other(p), "EndOfOpponentsTurn")
        # あなたのターンの終わりに（自效果）
        trigger_auto(game, p, "EndOfMyTurn", source=None, controller=_ctrl_for(game, p))
    # discard to hand limit (IncreaseMaxHandSize may raise it)
    limit = getattr(p, "max_hand_size", 7)
    if len(p.hand) > limit:
        # 询问玩家弃哪些（本地弹窗 / 联机请求）；不足时自动补弃
        ctrl = _ctrl_for(game, p)
        cd = getattr(ctrl, "choose_discard", None)
        if cd is not None:
            try:
                for ci in (cd(p, len(p.hand) - limit) or []):
                    if ci in p.hand:
                        game.move_to(ci, "waitingroom")
                        game.log(f"[弃牌] {p.name} 弃掉 {ci.card.name}（手牌上限 {limit}）")
            except Exception:
                pass
    guard = 0
    while len(p.hand) > limit:
        guard += 1
        if guard > 30:
            game.log(f"[警告] 结束弃牌循环超限（{p.name} 手牌 {len(p.hand)}）")
            break
        ci = p.hand[0]
        game.move_to(ci, "waitingroom")
        game.log(f"[弃牌] {p.name} 弃掉 {ci.card.name}（手牌上限 {limit}）")
    # climax area -> waiting room
    for ci in list(p.climax_area):
        game.move_to(ci, "waitingroom")
    # 结束阶段内的移动事件（弃牌/高潮区清理）立即处理，不推迟到换人
    _flush_event_queue(game)
    # until-end-of-turn effects expire (跨回合免疫标记本回合保留，ttl 在 play_turn
    # 尾部回合真正切换时递减，此处不递减避免同回合减两次)
    for ci in p.all_stage_chars():
        if getattr(ci, "_opp_bonus_ttl", 0) <= 0:
            ci.power_opp_bonus = 0
            ci.soul_opp_bonus = 0
            ci.level_opp_bonus = 0
        ci.power_bonus = 0
        ci.soul_bonus = 0
        ci.level_bonus = 0
        _cleanup_turn_extra(ci, decrement=False)


def _pos_of(player: PlayerState, ci: CardInstance) -> int:
    for p, c in player.stage.items():
        if c is ci:
            return p
    return -1
