# -*- coding: utf-8 -*-
"""Ability triggering: auto abilities, continuous abilities, act abilities."""
from __future__ import annotations
import re
from typing import List, Optional

from .card import Ability, Step
from .game import Game, PlayerState, CardInstance, ALL_STAGE, CENTER_STAGE, BACK_STAGE, BACKSTAGE_FRONT
from .effects import EffectContext, execute, _icons_of, _all_player_cards, slot_label_of, _normalize_op

# ---------------------------------------------------------------------------
# continuous abilities (power/soul calc)
# ---------------------------------------------------------------------------

# 效果选项文本展示辅助：剥离能力标记/费用头/同批共享前缀，让玩家能区分
# 「同一角色/同一触发时的多条效果」各自是哪一条
_AB_MARK_HEAD = re.compile(r'^【(?:永|自|起)】\s*')
_COST_BRACKET_HEAD = re.compile(r'^［[^］]*］\s*')
_HALF_COST_HEAD = re.compile(r'^\[[^\]]*\]\s*')
_WS_SPACE = re.compile(r'\s+')


def _choice_text(text: Optional[str], maxlen: int = 40) -> str:
    """单条效果选项文本：剥前置费用（半角 [cost]）、【自/永/起】标记与
    原文费用段［…］，取正文开头截断。"""
    t = _WS_SPACE.sub(' ', (text or '')).strip()
    t = _HALF_COST_HEAD.sub('', t)
    t = _AB_MARK_HEAD.sub('', t)
    t = _COST_BRACKET_HEAD.sub('', t)
    return t[:maxlen]


def _distinct_texts(texts: List[str], maxlen: int = 40) -> List[str]:
    """多条效果选项文本：先剥离彼此共享的头部前缀（同触发时机/同角色多条
    效果的相同引导句），再各自剥标记/费用并截断——使选项可见部分互不相同，
    配合调用方序号即可区分「选的是哪条效果」。无共享前缀（不同来源）时不剥。"""
    if not texts:
        return []
    ts = [_WS_SPACE.sub(' ', (t or '')) for t in texts]
    if len(ts) >= 2:
        pref = ts[0]
        for t in ts[1:]:
            n = 0
            for a, b in zip(pref, t):
                if a != b:
                    break
                n += 1
            pref = pref[:n]
            if not pref:
                break
        if len(pref) >= 6:
            ts = [t[len(pref):].lstrip('、，。:： ') for t in ts]
    return [_choice_text(t, maxlen) for t in ts]


def refresh_continuous(player: PlayerState):
    """Recompute continuous-ability bonuses for all of player's characters."""
    # 「すべての領域」类 cont 授予（AllZones* 触发图标 / 区域色授予等）每回合按
    # cont 源重算：先清空全部区域实例的 _cont_icons / _cont_colors，cont 应用时
    # 重新填充（源离场/条件消失自动失效）
    for ci in _all_player_cards(player):
        # 批 DUP-1：cont 派生的挂载物必须先清除再重算 —— 否则每调用一次 refresh 就
        # 累积一份（CSM/S96-029 重复获得『アンコール』）。只剔 _cont_derived，
        # 效果授予的 extra 项（无该标记）一律保留。
        if getattr(ci, "extra_abilities", None):
            ci.extra_abilities = [e for e in ci.extra_abilities
                                  if not getattr(e, "_cont_derived", False)]
        ci._cont_icons = []
        ci._cont_colors = []
        ci._no_colors = False   # [JP255]「色をすべて失い、色を得ない」も cont と同様に毎回リセット
        ci._link_as_names = []   # link CX 同名扱い（LinkClimaxNamesAsWR）每回合重算
        ci._lost_names = []      # [JP372]「カード名をすべて失い」标记：同 cont 周期重算（条件消失即失效）
    for ci in player.all_stage_chars():
        ci.cont_power = 0
        ci.cont_soul = 0
        # [NIK-101] 只清 cont 专用等级修正：level_bonus 归效果型「そのターン中」修正
        #   （原先清 level_bonus ⇒ 效果刚加的等级被本函数冲掉）。
        ci.cont_level = 0
    # hand cards can carry InHand level modifiers that must be recomputed too
    for ci in player.hand:
        ci.cont_level = 0
    # apply cont abilities of stage characters + hand (InHand) + climax area
    game = player.game
    if game is None:
        return
    # 批 RP-3：重算期间禁止退场判定 —— 此刻各卡的 cont_power 刚被清零、尚未补回，
    # 若中途触发 0 以下判定会把「有常驻加成的卡」误退场（CSM/S96-040）。
    game._in_refresh = True
    ctx = EffectContext(game, player, None, None)
    guard = 0
    # 持续效果来源：舞台 + 高潮区 + 手牌（InHand）+ 回忆区（記憶能力）+ 休息室
    # （控室 cont 如「あなたの控え室のこのカードは赤と青を得る」——_apply_cont 对
    # 休息室源只应用纯被动能力，防动作型误执行）
    sources = (list(player.all_stage_chars()) + list(player.climax_area)
               + list(player.hand) + list(player.memory) + list(player.waiting_room))
    # 实例级去重防御（2026-09）：同一 CardInstance 若同时位于两区（历史 move_to ghost
    # 双区 bug），会作为两个 cont 源各应用一次（061 快晴の巫女 +4000 双加→11500 症状）。
    # 物理上一实例仅应生效一次；ghost 即使再出现也不再重复计。
    seen_ids: set = set()
    dedup: List[CardInstance] = []
    for _c in sources:
        if id(_c) in seen_ids:
            continue
        seen_ids.add(id(_c))
        dedup.append(_c)
    sources = dedup
    for src in sources:
        for ab in _all_abilities(src):
            if ab.kind != "cont":
                continue
            # 記憶标记：回忆区卡只应用 memory_only 能力；非回忆区卡不应用 memory_only 能力
            if (src.zone == "memory") != bool(ab.memory_only):
                continue
            guard += 1
            if guard > 200:
                game.log(f"[警告] 常驻能力应用超限（{src.card.name} {ab.trigger}）")
                game._in_refresh = False       # 批 RP-3
                return
            _apply_cont(ctx, src, ab)
    # extra_abilities 中由 cont GainEffect 挂载的嵌套【永】效果 Step：每回合
    # 应用一次（如「此卡获得『正面与自身不能侧击』」——FacingAndSelfCantSideAttack
    # 等效果命令挂载在 extra 上需周期性执行）。标记类（GainSpecialEffect/
    # GainAbility/EncoreAbility/CanSendMarkers* 等）靠存在性生效，不在此执行。
    from .effects import _execute_step as _ex_step
    _extra_markers = ("GainSpecialEffect", "GainAbility", "EncoreAbility",
                      "OverrideTriggerIconEffect", "CanSendMarkers", "ShotTrigger",
                      "IncShotDamage", "TimesPerTurn", "Requirement", "EffectNote")
    # [NIK-104] **常驻型**授予（`GainAbility ["GiveSelf"]`：限时获得『对方的回合中+2000』
    #   这类【永】能力）的 children 必须每轮执行 —— 它不像触发型那样有事件驱动
    #   （触发型 args 是事件名，由 _collect_pending 消费）。此前与标记型一并被跳过
    #   ⇒ GFL/SZ11-016「直到下一个对方回合结束为止」的效果在对方回合内完全不生效。
    # [JP365] `GiveAssist`＝**応援の付与**（`GainAbility ["GiveAssist"]` 的 children 必须每轮执行，
    #   否则被赋予的応援永不生效 —— 此前它不在本表，被当触发型等事件（无该事件）＝死代码）。
    _cont_grant_triggers = ("GiveSelf", "GiveSelfEverywhere", "GiveSelfAnywhere", "GiveAssist")
    for ci in player.all_stage_chars():
        for st in list(getattr(ci, "extra_abilities", None) or []):
            op = _normalize_op(getattr(st, "op", ""))    # 批 LANG-1
            if op == "GainAbility":
                try:
                    _a0 = str((getattr(st, "args", None) or [""])[0])
                except Exception:
                    _a0 = ""
                if _a0 not in _cont_grant_triggers:
                    continue                    # 触发型：等事件（_collect_pending 消费）
                _assist_grant = (_a0 == "GiveAssist")
                # [JP365] `GiveAssist`＝**応援の付与**（ANM/W138-021 族）：落点必须是被付与者的
                #   **正前方**角色（与 `_apply_cont` 的 Assist 分支同口径 `BACKSTAGE_FRONT`），
                #   否则応援会加给整个前列。children 里的 `TargetCharacters` 不再重置落点；
                #   `NarrowTargets`（如 `HasTrait 風`）继续按 `that=` 逐目标收窄。
                _sub0 = None
                if _assist_grant:
                    _sub0 = EffectContext(game, player, ci, None)
                    _sub0.cont_mode = True
                    _pos0 = _pos_of(player, ci)
                    _sub0.targets = [player.stage[_f] for _f in BACKSTAGE_FRONT.get(_pos0, [])
                                     if player.stage.get(_f) is not None]
                for _ch in (getattr(st, "children", None) or []):
                    _opc = _normalize_op(getattr(_ch, "op", ""))
                    if _opc in _extra_markers:
                        continue                # 标记型：存在性已生效，不重复挂载
                    if _assist_grant and _opc == "TargetCharacters":
                        continue                # 落点已定（正前方），勿被覆盖
                    if _assist_grant and _opc == "NarrowTargets":
                        from .effects import _eval as _eval_nt
                        _nt = list(getattr(_ch, "args", None) or [])
                        if _nt and _sub0 is not None:
                            _sub0.targets = [c for c in _sub0.targets
                                             if _eval_nt(_sub0, _nt[0], that=c)]
                        continue
                    if _assist_grant and _sub0 is not None and not _sub0.targets:
                        break       # 落点为空（源不在后排 / 特征筛空）⇒ children 一律不执行：
                        #   `GainPower` 在 `targets` 为空时会**回落到 ctx.source**（＝持有者自己），
                        #   不 break 就会把応援的加攻加到被付与者本人身上（JP365 实测 500→1000）。
                    try:
                        _sub = _sub0 if _assist_grant else EffectContext(game, player, ci, None)
                        _sub.cont_mode = True   # 数值写 cont_* ⇒ 每轮重算、切回合自动失效
                        _ex_step(_sub, _ch, 0)
                    except Exception:
                        pass
                continue
            if not op or op in _extra_markers or op.startswith("CanSendMarker"):
                continue
            try:
                sub = EffectContext(game, player, ci, None)
                _ex_step(sub, st, 0)
            except Exception:
                pass
    # パワー0以下ルール退場（cont 再計算後にも検査——常駐修正の合計で0以下になる場合）
    # 批 RP-3：重算结束，恢复退场判定（下面的 _rzp 用**已补回**的 power 做正确判定）
    game._in_refresh = False
    try:
        from .effects import _retire_zero_power_chars as _rzp
        _rzp(player.game)
    except Exception:
        pass

def _all_abilities(ci: CardInstance) -> List[Ability]:
    out = list(ci.card.abilities)
    # extra abilities granted by effects are Step trees, not Ability objects
    # ——但**效果授予的 Ability 实例**（如 GainActFromTraitChars 授予的【起】）也要可见，
    # 否则 use_act_ability 的 acts 永远看不到它（Smi/W62-018）。
    # 用 isinstance 过滤：既有挂载物全是 Step ⇒ 天然不入选，行为不变。
    # 安全性：refresh_continuous 遍历 extra_abilities 时用 getattr(st, "op", "") 并对空 op continue
    # ⇒ Ability 对象（无 .op）被安全跳过，不会被误执行。
    for e in (getattr(ci, "extra_abilities", None) or []):
        if isinstance(e, Ability) and all(e is not x for x in out):
            out.append(e)
    return out


def _body_passive(steps) -> bool:
    """cont body 是否仅含纯被动步（数值/色/特征增益与条件控制）——休息室中的源卡
    只应用这类能力（如「控室の此卡は赤と青を得る」），动作型（移动/付费/付能等）
    不在休息室执行。"""
    _P = {"GainPower", "LosePower", "GainSoul", "GainLevel", "LoseLevel",
          "GainTrait", "LoseTrait", "GainColor", "GainContColor", "MarkerColorSelf",
          "PerOtherBackRowTrait", "PerAssistChar", "If", "Else", "TargetSelf",
          "TargetCharacters", "NarrowTargets", "IfTarget", "TargetAll",
          "SetXValue", "Tag", "GainTriggerIcon", "AllZonesSelfGainTriggerIcon",
          "AllZonesGiveTriggerIcon", "EffectNote",
          # [JP394] 卡名类：与「特征/数值」族**对称**补齐 —— 此前 `GainName`／`TreatSelfAsName`／
          #   `LoseSelfNames` 缺席 ⇒ 带「としても扱う／カード名をすべて失う」的 cont 在
          #   **休息室**场景被 `_body_passive` 判 False ⇒ 该能力静默失效
          #   （JP393 用 `_scan_registry_gaps.py` 扫出；与 JP381 的 `RestSelf` 白名单同类）。
          "GainName", "GainNameTarget", "LoseSelfNames", "TreatSelfAsName"}
    for st in steps or []:
        op = _normalize_op(getattr(st, "op", ""))    # 批 LANG-1
        if op not in _P:
            return False
        if not _body_passive(getattr(st, "children", None)):
            return False
    return True


def _cont_has_effect_marker(ab) -> bool:
    """cont body 是否含效果标记（GainSpecialEffect，如 choice 扩展池 ChoiceExtendWR）——
    trigger 空的 cont 凭此也按 GiveSelf 应用（把标记挂到源卡 extra_abilities）。"""
    stack = list(getattr(ab, "body", None) or [])
    while stack:
        st = stack.pop()
        if getattr(st, "op", "") == "GainSpecialEffect" and getattr(st, "args", None):
            return True
        # [JP238] 其它**标记型 op** 同样算「效果标记」（它们把标记挂到源卡 extra_abilities，
        #   如 battle 的攻击宣言检查 `CantAttack`）—— SY/W08-104 段1 的 body 就是 `If[cond]([CantAttack])`，
        #   不加这条则三项检测全否 ⇒ `_apply_cont` 直接 return（卡面效果静默失效）。
        #   [JP372] `LoseSelfNames`／`TreatSelfAsName`（「カード名をすべて失い／として扱う」）
        #   同属状态标记：不登记则 `_apply_cont` 三项检测全否 ⇒ 直接 return、卡名效果静默失效。
        if getattr(st, "op", "") in ("CantAttack", "CantSideAttack", "BlockEncore",
                                     "LoseSelfNames", "TreatSelfAsName",
                                     # [JP379] `LoseTrait`（「このカードは《X》をすべて失う」）：
                                     #   与 `LoseSelfNames`／`GainTrait` 对称的状态标记 —— 不登记则
                                     #   `_apply_cont` 三项检测全否 ⇒ 直接 return、**静默失效**
                                     #   （OS08/R08-028 实测：`_lost_traits` 始终为空）。
                                     "LoseTrait",
                                     # [JP397] `DontStand`（「このカードは…スタンドフェイズにスタンドしない」）：
                                     #   实现 `effects.py:7502` 设置 `ci.cant_stand=True`，消费点在
                                     #   `battle.py:253-256`（stand 阶段一次性检查）⇒ 也是**状态标记**；
                                     #   JP396 扫出池内 52 个 cont body 含它 ⇒ 不登记则全部静默失效。
                                     #   ⚠ 同处 `effects.py:7501` 的 [AUD-7] 注释说它「无任何卡池产出、
                                     #   引擎无引用」——**该注释已过时**（本轮顺带修正，见 effects.py）。
                                     "DontStand", "CannotStand",
                                     # [JP398] `GrantCantReverse`（「そのターン中、このカードは【リバース】しない」）：
                                     #   实现 `effects.py:7514` 挂 `CantReverse` 到源卡 `extra_abilities`
                                     #   （反转结算时读取）⇒ 同属**状态标记**；JP396 扫出 36 个 cont body 含它。
                                     #   —— `GrantSelfHandBackup`（同批 37 个）**经查属无害、不登记**：其实现
                                     #   （`effects.py:10109`）明确「无实体动作」，运行时由 `abilities.effective_backup`
                                     #   （`:2054`）**反扫 `ci.card.abilities`** 判定，与 `_apply_cont` 无关。
                                     "GrantCantReverse",
                                     # [JP400] `GainName`（「カード名は「X」として扱う／を得る」）——与
                                     #   已在表内的 `LoseSelfNames`/`TreatSelfAsName` **同族**（实现
                                     #   `effects.py:2804` 写 `extra_names`），属**卡名状态标记**。
                                     "GainName"):
            return True
            return True
        stack.extend(getattr(st, "children", None) or [])
    return False


def _cont_grants_self_ability(ab) -> bool:
    """cont body 是否含自我能力付与（If…→GainEffect→GainAbility GiveSelf/裸引）——
    trigger 空的 cont 凭此按 GiveSelf 应用（如 RZ/S68-060 全 MS 时獲得【自】観測デバフ、
    ISC/S110-054/087 マーカー时獲得【永】正面色——付与 Step 挂到源卡 extra_abilities
    后由 trigger_auto/_apply_cont_body 消费）。"""
    stack = list(getattr(ab, "body", None) or [])
    while stack:
        st = stack.pop()
        if getattr(st, "op", "") == "GainEffect":
            for ch in (getattr(st, "children", None) or []):
                # 自己付与型 GainAbility（args=付与能力 trigger 名，如 OnPlacedFromWREffect；
                # 或 GiveSelf/空 = 永续内层）——trigger 空 cont 的 GainEffect 只对自身挂载
                if getattr(ch, "op", "") == "GainAbility":
                    return True
        stack.extend(getattr(st, "children", None) or [])
    return False


def _apply_cont(ctx: EffectContext, src: CardInstance, ab: Ability):
    trigger = ab.trigger  # GiveSelf / GiveAll / Assist / InHand / InMemory / ...
    targets: List[CardInstance] = []
    p = ctx.player
    # 休息室源：只应用纯被动能力（控室获色等数值/色授予），动作型 cont 不在休息室执行
    if src.zone == "waitingroom" and not _body_passive(ab.body):
        return
    if trigger == "GiveSelf":
        targets = [src]
    elif trigger in ("GiveSelfEverywhere", "GiveSelfAnywhere"):
        # 常驻·自身（任意区域都生效，如 AN-94 高潮区有风触发时获得图标）
        targets = [src]
    elif trigger == "GiveAll":
        # applies while the source is on stage / climax area / memory（記憶能力，如事件自我送回忆区后）
        if src.zone in ("stage", "climaxarea") \
                or (src.zone == "memory" and ab.memory_only):
            targets = p.all_stage_chars()
    elif trigger == "GiveOpponentAll":
        # 相手のキャラすべてに（如 全体赋予アンコール）
        if src.zone in ("stage", "climaxarea") \
                or (src.zone == "memory" and ab.memory_only):
            targets = ctx.game.other(p).all_stage_chars()
    elif trigger == "GiveEveryone":
        # [JP366] 「他のキャラすべてに、《X》を与える」（ANM/W138-017）—— 卡文没有「あなたの」限定
        #   ⇒ 接受者＝**双方**舞台上的角色（含对手）；「他の」由 body 顶层的 `If Other`
        #   在 `_apply_cont_body` 里逐目标排除源卡（`Other` 在逐目标白名单内）。
        if src.zone in ("stage", "climaxarea") \
                or (src.zone == "memory" and ab.memory_only):
            # 「他の」＝排除源卡自己（在 targets 层完成，体里不再需要 `If Other` ——
            #   `Other` 限定 `t.owner is p`（己方），会被对手角色误排除）。
            targets = [c for c in (list(p.all_stage_chars())
                                   + list(ctx.game.other(p).all_stage_chars()))
                       if c is not src]
    elif trigger == "Assist":
        # [ASST-1] 応援的 If 是**目标筛选**（'このカードの前の《人形》のキャラすべて'），
        # 必须逐目标求值 —— 否则源卡自己是《人形》时会把条件套给全部前排。
        ctx.cont_assist_filter = True
        if src.zone == "stage" and src.card.is_character:
            pos = _pos_of(p, src)
            if pos in BACK_STAGE:
                for fpos in BACKSTAGE_FRONT[pos]:
                    if p.stage[fpos] is not None:
                        targets.append(p.stage[fpos])
        # 応援附加目标筛选（レベルN以上 等，IMC/W43-051 类）：body 内 AssistTargetFilter 声明条件
        # 応援附加目标筛选（レベルN以上/以下 等，IMC/W43-051・SIL/W109-P02 类）：body 内
        # AssistTargetFilter 声明条件。⚠ **递归**搜索：该声明可能被 `If[MyTurn]`/条件 If 包住
        # （JP233 实测：只扫顶层时被包住的 filter 静默失效 ⇒ 等级不符的前排也被加攻）。
        _aflt = None
        _stack = list(ab.body or [])
        _guard = 0
        while _stack and _guard < 200:
            _guard += 1
            _st = _stack.pop(0)
            if getattr(_st, "op", "") == "AssistTargetFilter":
                _aflt = " ".join(getattr(_st, "args", None) or [])
                break
            _stack.extend(getattr(_st, "children", None) or [])
        if _aflt and targets:
            try:
                from .effects import EffectContext as _EC, _eval as _ev
                _c2 = _EC(ctx.game, p, src, ctx.controller)
                targets = [c for c in targets if _ev(_c2, _aflt, that=c)]
            except Exception:
                pass
    elif trigger in ("InHand",):
        if src.zone == "hand":
            targets = [src]
    else:
        # trigger 空的 cont：解析器对「このカードのパワー/ソウル/レベルを±N」类
        # 单体自身效果不设 trigger（jp 侧仅群体/応援等显式句式赋值）——含属性
        # 增益的按 GiveSelf 应用（自身）；纯效果标记型（GainSpecialEffect 如 choice
        # 扩展池 ChoiceExtendWR）同样按 GiveSelf 应用（把标记挂到源卡 extra_abilities）
        if not _cont_has_attribute_gain(ab) and not _cont_has_effect_marker(ab) \
                and not _cont_grants_self_ability(ab):
            return
        targets = [src]
    if not targets:
        return
    ctx.targets = targets
    ctx.source = src
    ctx.cont_mode = True
    # 批 DUP-1：记录挂载前长度，把本次**新增**的 extra 项标为 cont 派生
    #（refresh_continuous 每轮先剔除它们再重算 ⇒ 不再累积；
    #  效果授予的项不经此处，不会被误标）
    _holders = list(targets) + [src]
    _snap = {id(_ci): len(getattr(_ci, "extra_abilities", None) or [])
             for _ci in _holders}
    _apply_cont_body(ctx, src, ab, fixed=targets)
    for _ci in _holders:
        _ea = getattr(_ci, "extra_abilities", None)
        if not _ea:
            continue
        for _st in _ea[_snap.get(id(_ci), 0):]:
            try:
                _st._cont_derived = True
            except Exception:
                pass
    ctx.cont_mode = False
    ctx.cont_assist_filter = False


def _cont_has_attribute_gain(ab: Ability) -> bool:
    """cont 能力 body 是否含自身属性增益（GainPower/GainSoul/GainLevel）——
    trigger 空的 cont 凭此判定是否按 GiveSelf（自身）应用。"""
    stack = list(getattr(ab, "body", None) or [])
    while stack:
        st = stack.pop()
        op = _normalize_op(getattr(st, "op", ""))    # 批 LANG-1
        if op in ("GainPower", "LosePower", "GainSoul", "GainLevel", "LoseLevel", "GainTrait",
                  "PerOtherBackRowTrait", "PerAssistChar", "GainColor", "GainContColor",
                  "PerOtherCharCond",   # 批 FS-2：按其他卡数量加攻（CSM/S96-040 等）
                  # [JP399] 同族的**持续力量修正**（实现见 `effects.py:2573` / `:2658`，都是
                  #   `cont_mode` 写 `cont_power` 的「每有 1 张则 +N」形）：JP396 扫出它们不在
                  #   三关任何一关 ⇒ 被 `_apply_cont` 丢弃；与已在表内的 `PerOtherCharCond`
                  #   对称补齐。产出点：`PowerPerCount`（jp_effect 9 处）、
                  #   `PerOpponentCharCond`（jp_effect `:9928`/`:10831`/`:10834`）。
                  "PowerPerCount", "PerOpponentCharCond",
                  # [JP400] 图标/颜色类（实现 `effects.py:10114`/`:10150`/`:7975`/`:8426`，写实例字段
                  #   `ci._cont_icons` 或 marker 颜色；消费点 `effects.py:13864-13867` 的统一读取口）：
                  #   与已在表内的 `GainColor`/`GainContColor` 同族 ⇒ 同属**属性/状态类**。
                  "AllZonesSelfGainTriggerIcon", "AllZonesGiveTriggerIcon",
                  "AddToOtherCardsTriggerIcon", "MarkerColorSelf"):
            return True
        stack.extend(getattr(st, "children", None) or [])
    return False


def _apply_cont_body(ctx: EffectContext, src: CardInstance, ab: Ability, fixed: Optional[List[CardInstance]] = None):
    """Execute cont body: GainPower/GainSoul/GainLevel etc. without clearing bonuses.

    `fixed` holds the cards the Cont applies to (GiveSelf -> self, GiveAll -> all
    stage chars, Assist -> front chars). Target*/NarrowTargets commands only feed
    the If conditions; they must NOT redirect where Gain* effects land.
    """
    from .effects import _execute_step
    if fixed is None:
        fixed = list(ctx.targets)
    for st in ab.body:
        op = _normalize_op(st.op)                     # 批 LANG-1
        if op == "If":
            from .effects import _eval
            cond = " ".join(st.args)
            # 源条件（如 GiveAll 记忆能力 If(InLocation memory)——源卡在回忆区）
            # 先按 source 求值：满足则应用给全部固定目标；否则按目标逐个过滤
            # （如 GiveAll 'If Other && HasTrait' 必须排除源卡自身，逐目标求值）
            # [JP227] 条件分「源级」与「逐目标」两类：
            #   * **逐目标**（HasTrait/NameEquals/NameContains/Other/IsColor/CardType…）必须先按目标筛。
            #     旧逻辑先按 source 求值：源卡自己通常也满足《X》（群体加攻卡几乎都属该特征），
            #     于是走「源满足 ⇒ 全部 fixed」捷径，把非《X》角色也套上条件 —— 363 张
            #     「他のあなたの《X》のキャラすべてに、パワー+N」全部中招（NS/W04-103 探针实测
            #     非《本》角色也被 +500）。Assist 分支早已用 `cont_assist_filter` 修过同一问题（[ASST-1]）。
            #   * **源级**（InLocation memory / 标记 / 记忆计数 / MyTurn…）对目标求值恒假 ⇒ 保留原路径。
            # [JP454 / 显示层第 30 条·方案 A] 解析侧对**逐目标**筛选条件加了 `PerTarget ` 前缀
            #   （产物可读性：让显示层能区分「源级条件」与「逐目标筛选」）⇒ 这里**先剥掉**，
            #   并据此**强制**走逐目标路径（不再依赖下面的 `cond_head` 白名单去猜）。
            _per_target = cond.startswith("PerTarget ")
            if _per_target:
                cond = cond[len("PerTarget "):]
            cond_head = cond.split(" ", 1)[0]
            # [JP365] 舞台位置类 `InLocation`（backstage/frontstage/centerstage）在群体赋予里表达的是
            #   **目标筛选**（「他のあなたの**後列**のキャラすべてに…」⇒ 接受者＝后排角色），
            #   必须逐目标求值；而 `InLocation memory/clock/hand…` 是**源卡**位置条件（源卡在回忆区
            #   时对全体生效）⇒ 必须保持源级路径，故只按 zone 区分。
            #   全池实测（`_scan_giveall_inloc.py`）：产出该形态的仅 4 张 6 处
            #   （PJS/S125-098・SFN/S136-059・ANM/W138-021），**全部是目标筛选**，无误伤。
            _m_loc = re.match(r"^InLocation\s+(\w+)$", cond)
            _loc_is_target = bool(_m_loc) and _m_loc.group(1).lower() in (
                "backstage", "frontstage", "centerstage")
            # [JP366] `Not <逐目标类>`（如「カード名に「X」を**含まない**…」）同样必须逐目标。
            #   ⚠ 只认**内层**属于上面白名单的否定（`Not NameContains` / `Not HasTrait` …）：
            #   全池另有 50 处 `Not MyNameContainsCount`／`Not OtherStageContainsName`／
            #   `Not MarkersUnderThis` 等**源级**否定（`_scan_cont_not.py` 扫描），
            #   一律保持源级路径 —— 笼统把 `Not` 纳入会改变它们的语义。
            _m_not = re.match(r"^Not\s+(\w+)", cond)
            _not_is_target = bool(_m_not) and _m_not.group(1) in (
                "HasTrait", "NameEquals", "NameContains", "Other", "IsColor",
                "CardType", "IsClimax", "NotClimax",
                "PowerOrLess", "CostOrLess", "LevelOrLess")
            if cond_head in ("HasTrait", "NameEquals", "NameContains", "Other", "IsColor",
                             "CardType", "IsClimax", "NotClimax",
                             # [JP238] 力量/费用/等级筛选也是**逐目标**条件（CL/WE04-19
                             #   「他のあなたのパワーN以下のキャラすべてに…」）
                             "PowerOrLess", "CostOrLess", "LevelOrLess") \
                    or _loc_is_target or _not_is_target or _per_target:
                sub = [ci for ci in fixed if _eval(ctx, cond, that=ci)]
            elif not getattr(ctx, "cont_assist_filter", False) \
                    and _eval(ctx, cond, that=ctx.source):
                sub = list(fixed)
            else:
                sub = [ci for ci in fixed if _eval(ctx, cond, that=ci)]
            if sub:
                _apply_cont_body(ctx, src, _with_body(ab, st.children), sub)
        elif op == "GainPower":
            arg = st.args[0] if st.args else "0"
            if arg.startswith("PerTarget:"):
                # 応援等：每个目标各自计算（如 前キャラのレベル×1000）
                expr = arg[len("PerTarget:"):]
                m_expr = re.match(r"^(\w+)([*\-])(\d+)$", expr)
                for ci in fixed:
                    if ci.is_character:
                        if m_expr:
                            ctx.eval_that = ci
                            v = _num_arg(ctx, m_expr.group(1))
                            ctx.eval_that = None
                            if m_expr.group(2) == "*":
                                v *= int(m_expr.group(3))
                            else:
                                v -= int(m_expr.group(3))
                        else:
                            ctx.eval_that = ci
                            v = _num_arg(ctx, expr)
                            ctx.eval_that = None
                        ci.cont_power += v
            else:
                # [ASST-1] 応援「…战斗力+X。X＝那个角色的等级×N」：X 必须**逐目标**计算。
                _pt = _cont_x_per_target(ab) if arg == "X" else None
                if _pt:
                    _mp = re.match(r"^(\w+)([*\-])(\d+)$", _pt)
                    for ci in fixed:
                        if ci.is_character:
                            ctx.eval_that = ci
                            try:
                                v = _num_arg(ctx, _mp.group(1))
                                v = (v * int(_mp.group(3)) if _mp.group(2) == "*"
                                     else v - int(_mp.group(3)))
                            finally:
                                ctx.eval_that = None
                            ci.cont_power += v
                else:
                    n = _num_arg(ctx, arg)
                    for ci in fixed:
                        if ci.is_character:
                            ci.cont_power += n
        elif op == "PerOtherBackRowTrait":
            # 他のあなたの後列の《X》のキャラ1枚につき、此卡パワー+N（cont）：
            # 计数己方后列其他匹配特征角色 × N 加到固定目标
            from .effects import _eval as _eval_c
            cond = st.args[0] if st.args else ""
            n = int(st.args[1]) if len(st.args) > 1 and st.args[1].isdigit() else 0
            cnt = sum(1 for pos in (3, 4)
                      if ctx.player.stage.get(pos) is not None
                      and ctx.player.stage[pos] is not ctx.source
                      and (not cond or _eval_c(ctx, cond, that=ctx.player.stage[pos])))
            for ci in fixed:
                if ci.is_character:
                    ci.cont_power += cnt * n
        elif op == "GainSoul":
            n = _num_arg(ctx, st.args[0]) if st.args else 0
            for ci in fixed:
                if ci.is_character:
                    ci.cont_soul += n
        elif op == "GainLevel":
            n = _num_arg(ctx, st.args[0]) if st.args else 0
            for ci in fixed:
                if ci.is_character:
                    ci.cont_level += n          # [NIK-101] cont 专用（每轮重算）
        elif op == "LoseLevel":
            n = _num_arg(ctx, st.args[0]) if st.args else 0
            for ci in fixed:
                if ci.is_character:
                    ci.cont_level -= n          # [NIK-101] cont 专用（每轮重算）
        elif op == "GainTrait":
            tr = " ".join(st.args)
            for ci in fixed:
                if tr and tr not in ci.traits:
                    ci.traits.append(tr)
        elif op == "GainEffect":
            # nested ability granted to the fixed target (or self); stored on the
            # holder's extra_abilities and consumed by trigger_auto / encore
            # [JP238] 群体赋予：**对每个 fixed 目标**分别附加（原实现 `holder = fixed[0]` 只给
            #   第一个目标，而紧随其后的同名 `elif op == "GainEffect"`（「给每个目标」版）**永不可达** ——
            #   所以「…すべてに『…』を与える」类 cont 卡此前实际只在一张卡上生效（CL/WE04-19 实测）。
            _holders = list(fixed) if fixed else ([ctx.source] if ctx.source is not None else [])
            for holder in _holders:
                for ch in st.children:
                    if ch.op == "GainAbility" and ch.args and str(ch.args[0]).startswith("Encore"):
                        holder.extra_abilities.append(
                            _new_step("EncoreAbility", ch.args))
                    else:
                        # 去重：refresh_continuous 每次都会应用 cont 能力，
                        # 不查重会导致附加能力（如 GainAbility OnReverseOpponent）
                        # 累积多份，触发时重复执行
                        dup = any(getattr(e, "op", None) == ch.op
                                  and getattr(e, "args", None) == ch.args
                                  for e in holder.extra_abilities)
                        if not dup:
                            holder.extra_abilities.append(ch)
        else:
            execute(ctx, [st])


def _cont_x_per_target(ab: Ability):
    """[ASST-1] 识别 body 里的 X 定义「SetXValue N + MultiplyXValue <token>」。

    返回 '<token>*N'（供 GainPower 逐目标重算），未识别到则 None。
    `ThatCardsLevel` / `ThatCardLevel` 在此统一成 `ThatCardLevel`（同义）。
    """
    base = None
    mul = None
    stack = list(getattr(ab, "body", None) or [])
    while stack:
        st = stack.pop()
        op = _normalize_op(getattr(st, "op", ""))       # 批 LANG-1
        args = list(getattr(st, "args", None) or [])
        if op == "SetXValue" and args and str(args[0]).isdigit():
            base = int(args[0])
        elif op == "MultiplyXValue" and args:
            mul = str(args[0])
        stack.extend(getattr(st, "children", None) or [])
    if base is None or not mul:
        return None
    return "ThatCardLevel*%d" % base

def _with_body(ab: Ability, body: List[Step]) -> Ability:
    ab2 = Ability(ab.kind, ab.trigger)
    ab2.body = body
    return ab2


def _new_step(op: str, args: list) -> Step:
    from .card import Step
    return Step(op, args)


def _num_arg(ctx: EffectContext, tok: str) -> int:
    from .effects import _num
    return _num(ctx, tok)


def _pos_of(player: PlayerState, ci: CardInstance) -> int:
    for p, c in player.stage.items():
        if c is ci:
            return p
    return -1


# ---------------------------------------------------------------------------
# auto abilities
# ---------------------------------------------------------------------------

class _GainAbilityWrap:
    """Adapter so a GainAbility Step (granted by GainEffect) can be queued and
    executed like an Ability inside trigger_auto."""
    def __init__(self, st: Step):
        self.st = st
        self.body = st.children
        self.trigger = " ".join(str(a) for a in st.args)
        self.text = ""
        self.memory_only = False


def _log_effect_done(game, ctx):
    """效果执行结束日志：执行中途被中断（异常/显式中止）→ 记录中断原因，
    不伪装成「已执行」；无中断 → 已执行。"""
    hr = getattr(ctx, "_halt_reason", None)
    if hr:
        game.log("    → 中断：" + str(hr))
    else:
        game.log("    → 已执行")


def _body_has_optional(steps) -> bool:
    """True if the effect body contains an optional prompt/cost (Question/PayCost).
    A body without them is a MANDATORY effect (e.g. UMP9's knock-down drag: no
    '是否触发' ask, the effect just resolves)."""
    for st in steps:
        if st.op in ("Question", "Question_Obvious", "PayCost"):
            return True
        if _body_has_optional(st.children):
            return True
    return False


def _text_has_optional(text: str) -> bool:
    """能力文本含"てよい/選んでよい/まで"（可弃/可选成分）→ 触发时允许玩家放弃发动。"""
    if not text:
        return False
    return bool(re.search(r"(てよい|てもよい|選んでよい|枚まで|公開してよい)", text))



def _body_has_sibling_tail(body) -> bool:
    """[M4A1-2b] 只有「If 有子块 + 兄弟全是结果句」才允许越过前置条件预检。

    判据（三者齐备）：
      ① 首步是 If/IfOther；
      ② 该 If **有非空 children** —— 它管辖的是某个**可选动作**；若 children 为空，
         这个 If 是"整个效果的前置条件"，兄弟步骤同样依赖它，**不能**放行
         （ALL/S127-081、SMP/W60-071 均为后者）；
      ③ 兄弟步骤**全部**是结果类 op（TargetSelf/GainPower/GainSoul/LosePower）——
         即写在条件块之外、无条件生效的结果句（M4A1 的「那个回合中+3000」）。
    """
    steps = list(body or [])
    if len(steps) < 2:
        return False
    first = steps[0]
    if _normalize_op(getattr(first, "op", "")) not in ("If", "IfOther"):
        return False
    if not (getattr(first, "children", None) or []):
        return False
    sibling_ops = ("TargetSelf", "GainPower", "GainSoul", "LosePower")
    return all(_normalize_op(getattr(x, "op", "")) in sibling_ops for x in steps[1:])


def _precheck_conditions(ctx, steps, source, extra):
    """Recursively evaluate the leading If/IfOther condition chain of an auto
    ability. Returns False when a condition is not met (skip triggering and the
    '是否触发' question). Stops at the first non-condition command, and does NOT
    pre-evaluate target-dependent conditions (IfTarget/IfThatCard) -- those must
    be evaluated during execution once targets are set."""
    if not steps:
        return True
    st = steps[0]
    from .effects import _eval
    if st.op == "If":
        cond = " ".join(st.args)
        if not _eval(ctx, cond):
            return False
        if st.children and st.children[0].op in ("IfTarget", "IfThatCard", "IfHasTarget"):
            return True   # 依赖执行中才产生的 targets，不能预检
        return _precheck_conditions(ctx, st.children, source, extra)
    if st.op == "IfOther":
        cond = " ".join(st.args)
        tgt = extra.get("target") if extra else None
        if tgt is not None and tgt is not source:
            if not _eval(ctx, cond, that=tgt):
                return False
        else:
            others = [c for c in ctx.player.all_stage_chars() if c is not source]
            if not any(_eval(ctx, cond, that=c) for c in others):
                return False
        if st.children and st.children[0].op in ("IfTarget", "IfThatCard", "IfHasTarget"):
            return True
        return _precheck_conditions(ctx, st.children, source, extra)
    return True


# ---------------------------------------------------------------------------
# trigger 修饰条件统一求值（2026-09-11）
# ---------------------------------------------------------------------------
# trigger 串形如 "<Event> <Mod> <args...>"，例：
#   "OnReverseOpponent BattleOpponentLevel 2 OrMore"
#   "OnTriggerCheck RevealedLevel 0 OrLess RevealedCharacter"
#   "OnClimaxPlay Name 「A」|「B」"      ← 此处 '|' 分隔**多值参数**
#   "OnReversed|OnReverseOpponent"     ← 此处 '|' 分隔**多个事件**
# 历史实现把这些判定逐个写成 `if trigger == "OnX": <前缀比对>` 分支，且整串按 '|' 切分，
# 导致多值参数只取到第一个值（Name A|B 只匹配 A）。本求值器统一解析，两种用途都正确处理。
_MOD_ARITY = {
    "Name": 1, "HasNameContains": 1, "HasTrait": 1, "TriggerIcons": 1,
    "NameOrTriggerIcons": 2,   # [NIK-35] 『「名」かトリガーアイコンがXのCXがトリガーした時』
    "NameOrClimax": 1,   # 『CXか「名」が…』（BAV/W129-071 OnRefresh）
    "Color": 1, "Level": 1, "BattleOpponentLevel": 2, "RevealedLevel": 2,
    "RevealedCharacter": 0,
    # [NIK135b] 『このカードの正面のキャラがアタックした時』（OnOpponentAttacks）的正面限定修饰：
    #   与『相手のキャラがアタックした時』同事件，靠此无参修饰区分（subject = 攻击者）
    "FacingOnly": 0,
    # [JP541] 『あなたの**前列の中央の枠**のキャラがアタックした時』（OnOtherAttacks）的中央前列限定：
    #   事件与『他のあなたのキャラがアタックした時』相同（subject = 攻击者，见 `battle.py:656`）
    #   ⇒ 靠这个无参修饰区分（与 `FacingOnly` 同源）。position 1 = 前列中央。
    "CenterFrontOnly": 0,
    # [JP241] 『このカードとバトル中のキャラが【レスト】した時』（OnOppCharRested）用：
    #   subject（被横置的卡）必须是**持有该能力的卡**当前的战斗对手（`battle_opponent`）
    "BattleWithSelf": 0,
}
# 各事件的判定主体（subject）：默认 extra["target"]；下面这些另有主体
_MOD_SUBJECT = {
    "OnMyCharReversed": "source",
    "OnOppCharReversed": "source",
    "OnOppCharRested": "source",
    "OnOtherBattleReversed": "source",
    # [AUD1] 「他のあなたの《X》のキャラが舞台から控え室に置かれた時」：
    #   过滤主体是**那张退场卡**（键里带 ` HasTrait T`，见 jp_effect/ttg）
    "OnOtherLeavesStage": "source",
    "OnClimaxPlay": "self",
}
_EVENT_HEAD_PREFIXES = ("On", "Start", "Alarm", "Auto", "Turn", "End", "Begin")


def _looks_like_trigger_event(piece: str) -> bool:
    """该片段是否像事件名（用于区分 '|' 的两种用途）。"""
    return piece.split(" ", 1)[0].startswith(_EVENT_HEAD_PREFIXES)


def _event_mod_strings(ab_trigger: str, event: str) -> list:
    """取出所有 <event> token 的修饰串（不含事件名本身，多值参数已拼回）。"""
    parts = (ab_trigger or "").split("|")
    out = []
    i = 0
    while i < len(parts):
        piece = parts[i].strip()
        if piece == event or piece.startswith(event + " "):
            mod_str = piece[len(event):].strip()
            j = i + 1
            while j < len(parts):
                nxt = parts[j].strip()
                if not nxt:
                    j += 1
                    continue
                if _looks_like_trigger_event(nxt):
                    break
                mod_str = (mod_str + "|" + nxt) if mod_str else nxt
                j += 1
            out.append(mod_str)
            i = j
        else:
            i += 1
    return out


def _parse_trigger_mods(mod_str: str) -> list:
    """解析修饰串为 [(修饰名, 参数列表)]。

    单值修饰（Name / HasNameContains / HasTrait / TriggerIcons …）的参数**可含空格**
    （卡名如「ただ一人の家族 ユズハ＆オボロ」），故参数取到下一个已知修饰名为止；
    多词参数（BattleOpponentLevel / RevealedLevel 的 'N Op'）取固定词数；无参修饰取空。
    """
    toks = (mod_str or "").split()
    out = []
    i = 0
    while i < len(toks):
        name = toks[i]
        arity = _MOD_ARITY.get(name)
        if arity is None:
            i += 1                      # 未知修饰：忽略（与历史「只认已知前缀」一致）
            continue
        i += 1
        if arity == 0:
            out.append((name, []))
            continue
        j = i
        while j < len(toks) and toks[j] not in _MOD_ARITY:
            j += 1
        chunk = toks[i:j]
        i = j
        if arity == 1:
            out.append((name, [" ".join(chunk)] if chunk else []))
        else:
            out.append((name, chunk[:arity]))
    return out


def _mod_values(arg: str) -> list:
    """多值参数按 '|' 拆分（'' 与缺失值剔除）。"""
    return [v for v in (arg or "").split("|") if v]


def _trigger_mod_check(name: str, args: list, event: str, subject,
                       self_ci=None) -> bool:
    """单个修饰的判定（subject 为该事件的判定主体卡实例；self_ci = 持有该能力的卡）。"""
    if name == "RevealedCharacter":
        return bool(subject is not None and subject.is_character)
    if subject is None:
        return False
    if name == "NameOrClimax":
        # 『あなたの、CXか「名」が…』：CX 恒满足；名字**忽略空格**比较
        # （normalize 去掉了卡文空格，而卡面 name 带空格，如「対策委員会 アヤネ」）。
        # ⚠ 本分支插在 `card = getattr(subject, "card", None)` **之前**（见 MC_ANCHOR）
        # ⇒ 不得引用 `card`，必须自行取局部变量（否则 UnboundLocalError，会被
        # do_refresh 的 try/except 静默吞掉，表现为"事件广播了但效果不执行"）。
        _c2 = getattr(subject, "card", None)
        if _c2 is not None and getattr(_c2, "is_climax", False):
            return True
        want = [re.sub(r"\s+", "", v) for v in _mod_values(args[0] if args else "")]
        names = [re.sub(r"\s+", "", (getattr(_c2, "name", "") or ""))]
        names += [re.sub(r"\s+", "", a or "") for a in (getattr(_c2, "aliases", None) or [])]
        want = [w for w in want if w]
        return bool(want) and any(n and n in want for n in names)
    card = getattr(subject, "card", None)
    if name == "Name":
        # 批 NM-1：名字**忽略空格**比较 —— normalize 产出的条件名已去掉卡文空格，
        # 而卡面 name 可能带空格（如「公安対魔特異4課 早川アキ」）⇒ 不归一化会**漏触发**
        #（与上面 NameOrClimax / 下面 HasNameContains 两支保持一致）。
        want = [re.sub(r"\s+", "", v) for v in _mod_values(args[0] if args else "")]
        want = [w for w in want if w]
        if event == "OnTriggerCheckClimax" and card is not None and card.is_climax:
            return True                     # 『あなたの、CXか「名」がトリガーした時』
        _nm1 = re.sub(r"\s+", "", (getattr(card, "name", "") or "")) if card is not None else ""
        _al1 = [re.sub(r"\s+", "", a or "") for a in (getattr(card, "aliases", None) or [])]
        if event == "OnClimaxPlay" and card is not None:
            return bool(want) and ((_nm1 and _nm1 in want)
                                   or any(a and a in want for a in _al1))
        return card is not None and bool(want) and bool(_nm1) and _nm1 in want
    if name == "HasNameContains":
        want = [v.replace(" ", "") for v in _mod_values(args[0] if args else "")]
        sname = re.sub(r"\s+", "", (getattr(card, "name", "") or ""))
        return any(w and sname.find(w) >= 0 for w in want)
    if name == "HasTrait":
        traits = set(getattr(card, "traits", None) or [])
        return any(v in traits for v in _mod_values(args[0] if args else ""))
    if name == "TriggerIcons":
        icons = set(_icons_of(subject))
        return any(v in icons for v in _mod_values(args[0] if args else ""))
    if name == "NameOrTriggerIcons":
        # [NIK-35] 『あなたの、「名」かトリガーアイコンがXのCXがトリガーした時』（NIK/S135-036）：
        #   触发高潮的**名字**命中 args[0] **或**其**图标**命中 args[1]（名字忽略空格，照 Name 分支）
        want = [re.sub(r"\s+", "", v) for v in _mod_values(args[0] if args else "")]
        want = [w for w in want if w]
        nm = re.sub(r"\s+", "", (getattr(card, "name", "") or "")) if card is not None else ""
        if nm and nm in want:
            return True
        icons = set(_icons_of(subject))
        return any(v in icons for v in _mod_values(args[1] if len(args) > 1 else ""))
    if name in ("BattleOpponentLevel", "RevealedLevel"):
        if not args or not str(args[0]).isdigit():
            return True
        n = int(args[0])
        op = args[1] if len(args) > 1 else "OrMore"
        lv = subject.effective_level        # クライマックスは 0 级扱い
        if op in ("OrMore", "OrGreater"):
            return lv >= n
        if op in ("OrLess", "OrFewer"):
            return lv <= n
        return True
    if name == "FacingOnly":
        # [NIK135b] subject = 攻击者（extra["target"]），self_ci = 持有能力的卡：
        #   仅当攻击者就在**该卡正面**（同列）时成立。position 0/1/2=前列、3/4/5=后列 ⇒ 同列 = %3 相等。
        if subject is None or self_ci is None:
            return False
        _sp = getattr(subject, "position", None)
        _fp = getattr(self_ci, "position", None)
        if _sp is None or _fp is None:
            return False
        return _sp % 3 == _fp % 3
    if name == "CenterFrontOnly":
        # [JP541] subject = 攻击者（extra["target"]）：仅当它在**己方前列中央**（position == 1）时成立。
        #   卡面：『あなたの前列の中央の枠のキャラがアタックした時』（`ISC/S81-T108` 等 8 张）。
        if subject is None:
            return False
        return getattr(subject, "position", None) == 1
    if name == "BattleWithSelf":
        # [JP241] subject = 被横置的卡（OnOppCharRested 的 source），self_ci = 持有能力的卡：
        #   仅当 subject **就是**该卡当前的战斗对手时成立（battle.py 在攻击/被攻击时设置
        #   `battle_opponent`、战斗结束时清空）⇒ 精确对应『このカードとバトル中のキャラ』。
        if subject is None or self_ci is None:
            return False
        return getattr(self_ci, "battle_opponent", None) is subject
    if name == "DirectlyBehind":
        # [JP484] `OS12/R12-090`／`-090S`：「このカードの**後ろ**のキャラが舞台から控え室に置かれた時」
        #   subject = 退场的那张，self_ci = 持有该能力的卡 ⇒ 「正后方」= **同列** 且
        #   subject 在后列（position ≥ 3）、self_ci 在前列（< 3）。（与 `FacingOnly` 同源的列判定）
        if subject is None or self_ci is None:
            return False
        _sp = getattr(subject, "position", None)
        _fp = getattr(self_ci, "position", None)
        if _sp is None or _fp is None:
            return False
        return _sp % 3 == _fp % 3 and _sp >= 3 and _fp < 3
    if name in ("Level", "LevelExactly"):
        # [JP501] `OS10/R10-004`／`-004S`：「**相手のレベルが4になった時**」——
        #   既有只有 `あなた/相手がレベルアップした時`（无等级限定）⇒ 补一个**指定等级**修饰。
        #   subject 是该事件的卡（升级者）⇒ 用其实际等级与参数比较（未指定运算符时取「等于」）。
        if not args or not str(args[0]).isdigit():
            return True
        _lv = int(getattr(subject, "effective_level", 0) or 0)
        _op = args[1] if len(args) > 1 else "Exactly"
        if _op in ("OrMore", "OrGreater"):
            return _lv >= int(args[0])
        if _op in ("OrLess", "OrFewer"):
            return _lv <= int(args[0])
        return _lv == int(args[0])
    return True


def _trigger_mods_ok(ab_trigger: str, event: str, *, target=None,
                     source=None, self_ci=None) -> bool:
    """<event> 上的所有修饰条件是否满足（无修饰 → True）。"""
    mod_strs = _event_mod_strings(ab_trigger, event)
    if not mod_strs:
        return True
    subject = {"target": target, "source": source, "self": self_ci}.get(
        _MOD_SUBJECT.get(event, "target"))
    for mod_str in mod_strs:
        for name, args in _parse_trigger_mods(mod_str):
            if not _trigger_mod_check(name, args, event, subject, self_ci=self_ci):
                return False
    return True


def _trigger_mod_names(ab_trigger: str, event: str) -> set:
    """<event> 上出现的修饰名集合（供事件默认条款判断）。"""
    names = set()
    for mod_str in _event_mod_strings(ab_trigger, event):
        for name, _args in _parse_trigger_mods(mod_str):
            names.add(name)
    return names


def _static_cond_false(game, player, ci, ab, controller) -> bool:
    """[JP608] 能力的**顶层 If** 静态判定为假 ⇒ 该能力不该进队列。

    用户 2026-10-27：「一些不满足发动条件的效果不应该进入效果队列」——
    这样顺序弹窗里就不会出现注定「未执行（条件不满足）」的条目。
    只看 **body[0]**（顶层），子层条件留给执行时判（可能依赖选卡结果）。
    """
    try:
        body = getattr(ab, "body", None) or []
        if not body or getattr(body[0], "op", "") != "If":
            return False
        args0 = getattr(body[0], "args", None) or []
        if not args0:
            return False
        from .effects import EffectContext, _eval
        ctx = EffectContext(game, player, ci, controller)
        return not _eval(ctx, str(args0[0]))
    except Exception:
        return False


def _collect_pending(game: Game, player: PlayerState, trigger: str, source: Optional[CardInstance] = None,
                     extra: Optional[dict] = None, include_memory: bool = False):
    """Collect all matching, unused auto abilities for a trigger event.
    Returns a list of (ci, ab, key) entries. The caller decides when/how to
    execute them (trigger_auto executes immediately; _encore_phase queues them)."""
    if source is not None:
        if source.card.is_climax and trigger == "OnClimaxPlay":
            chars = list(player.all_stage_chars()) + [source]
        elif trigger in ("OnOtherAttacks", "OnOtherCharacterAttacks", "OnOtherFrontalAttacked",
                         "OnMyCharReversed", "OnOtherPlayedNormally",
                         "OnOppCharReversed", "OnOppCharRested",
                         # [JP257] 对手角色**直接攻击**时（防御方全员响应）：广播时 source=攻击者，
                         #   若不在本名单，收集集合会退化成 [source]（=攻击者）⇒ 防御方能力永不触发。
                         "OnOpponentDirectAttack",
                         # [NIK-74]「あなたのクライマックスがトリガーした時」是**己方全员**
                         #   的触发（含后排，如 CSM/S96-096）⇒ 不能只查 source 自身。
                         # [AUD1] 同理：对手高潮卡放置（`OnOpponentClimaxPlay`）与
                         #   「**他の**自分の…が舞台から控え室に置かれた時」（`OnOtherLeavesStage`）
                         #   都是**己方全员**响应、source 分别是那张 CX / 那张退场卡 ⇒ 必须走本名单。
                         # [JP476] 同理：`OnOpponentPlayedNormally`（「相手のキャラが手札から舞台に置かれた時」）
                         #   也是**己方全员**响应（source = 对手刚登场的卡）。
                         # [JP483] `StartOpponentClimaxPhase`（「相手のCXフェイズの始めに」）同样要**己方全员**
                         #   响应（无 source；由 `ui.py` 的阶段推进点对对手广播）。
                         "OnOpponentClimaxPlay", "OnOtherLeavesStage", "OnOpponentPlayedNormally",
                         "StartOpponentClimaxPhase",
                         "OnTriggerCheckClimax"):
            chars = list(player.all_stage_chars())
        else:
            chars = [source]
    else:
        chars = player.all_stage_chars()
    if include_memory:
        chars = list(chars) + [ci for ci in player.memory]
    pending = []
    for ci in chars:
        for ab in _all_abilities(ci):
            if ab.kind != "auto":
                continue
            if ci.zone == "marker" and trigger == "OnSelfLeaveMarker":
                # [JP604] 『これがマーカー置場から離れた時』：持有者卡此刻 `zone == "marker"` 且能力带
                #   `memory_only=True`；通用规则「回忆区只跑 memory_only」在这里反而会把该触发本身挡掉
                #   ⇒ 只对这一事件放行。广播时 `source=ci`，不需要额外把 marker 区的卡加入收集集合
                #   （那一步曾导致 `_probe_aud4` 的标记场景回归，已回滚）。
                pass
            elif ci.zone == "memory":
                if not ab.memory_only:
                    continue
            else:
                if ab.memory_only:
                    continue
            eff = trigger
            if trigger == "OnReverseOpponent" and not _trigger_mods_ok(
                    ab.trigger, trigger,
                    target=((extra or {}).get("target")
                            or (extra or {}).get("battle_opponent"))):
                # 『このカードのバトル相手でレベルN以上のキャラが【リバース】した時』
                # （BD/W47-050 等）：被反转角色的等级条件不满足则不触发
                continue
            if trigger == "OnTriggerCheck" and not _trigger_mods_ok(
                    ab.trigger, trigger, target=(extra or {}).get("target")):
                # 『あなたのレベルN以上のカードがトリガーした時』『…トリガーチェックで
                # レベルN以上のカードがでた時』（UMA/W134-058・BD/W73-001 等）：
                # 翻出的卡等级/是否为角色不满足则不触发
                continue
            if trigger == "OnClimaxPlay" and ci.card.is_climax:
                eff = "OnPlay" if "OnPlay" in ab.trigger else trigger
            if not _trigger_matches(ab.trigger, eff):
                continue
            # 絆（Bond）：官方は「手札からプレイして上場」時のみ誘発
            # （效果登場は含まない——ユーザー規則）：
            # 非プレイ放台（_placing_by_effect）では Bond 能力をスキップ
            if (eff == "OnPlay" and getattr(game, "_placing_by_effect", False)
                    and any(str(t).startswith("Bond") for t in (getattr(ab, "tags", None) or []))):
                continue
            if trigger == "OnClimaxPlay" and ci.card.is_climax \
                    and not _climax_placed_condition(ab.trigger, ci):
                # 『CX置場に「名」が置かれた時』『トリガーアイコンがgateのCXが置かれた時』：
                # 高潮卡的名称/触发图标条件不满足则不触发
                continue
            if trigger == "OnOtherAttacks" and not _trigger_mods_ok(
                    ab.trigger, trigger, target=(extra or {}).get("target")):
                # 『あなたの「名」がアタックした時』：攻击者名字须匹配（556 GBF/S134-004）
                continue
            if trigger == "OnOpponentAttacks" and not _trigger_mods_ok(
                    ab.trigger, trigger, target=(extra or {}).get("target"), self_ci=ci):
                # [NIK135b] 『このカードの正面のキャラがアタックした時』＝ 攻击者必须是**该卡正面**的角色
                #   （`FacingOnly` 修饰；battle.py 攻击宣言时向防御方广播 OnOpponentAttacks）：不满足则跳过
                continue
            if trigger in ("OnOppCharReversed", "OnOppCharRested"):
                # 『相手の「A」か《X》のキャラがリバースした時』：被反转的**对手**角色
                # 名字/特征须匹配（BAV/W112-028/028S）。与下面 OnMyCharReversed 同型。
                # [JP241] self_ci 供 `BattleWithSelf`（『このカードとバトル中のキャラが…』）判定
                if not _trigger_mods_ok(ab.trigger, trigger, source=source, self_ci=ci):
                    continue
            if trigger == "OnMyCharReversed":
                # 『他のあなたの「A」か「B」／《X》のキャラがリバースした時』：被反转角色
                # （source）的名字/特征须匹配（556 GBF/S134-014、513 GIM/W124-T01 等）
                if not _trigger_mods_ok(ab.trigger, trigger, source=source):
                    continue
                # 官方「他の」：能力所在卡自身被反转时不触发（self-reverse 由 OnReverseSelf 语义承载）
                if ci is source and _trigger_mod_names(ab.trigger, trigger):
                    continue
            if trigger == "OnRefresh":
                # 『あなたの、CXか「名」がリフレッシュでクロック置場に置かれた時』：
                # 被刷入时钟的卡经 extra["target"] 传入，须通过名字/CX 修饰过滤（BAV/W129-071）
                if not _trigger_mods_ok(ab.trigger, trigger,
                                        target=(extra or {}).get("target")):
                    continue
            if trigger == "OnTriggerCheckClimax":
                tgt = extra.get("target") if extra else None
                _mods = _trigger_mod_names(ab.trigger, trigger)
                # 『あなたの、CXか「名」がトリガーした時』『…トリガーアイコンがXなら』
                # （BD/W63-027 treasure 等）：翻出的卡须满足全部修饰条件
                if not _trigger_mods_ok(ab.trigger, trigger, target=tgt):
                    continue
                if "Name" not in _mods and tgt is not None and not tgt.card.is_climax:
                    # 无条件 OnTriggerCheckClimax：仅翻出高潮卡时触发
                    continue
            if trigger == "OnOtherFrontalAttacked" and not _trigger_mods_ok(
                    ab.trigger, trigger, target=(extra or {}).get("target")):
                # 『他のあなたのカード名に「名」を含むキャラがフロントアタックされた時』
                # （RZ/S46-012/073）：被正面攻击角色在 extra.target，卡名须含指定名
                continue
            if trigger == "OnOtherBattleReversed" and source is not None \
                    and not _trigger_mods_ok(ab.trigger, trigger, source=source):
                # 『他のあなたのバトル中の《A》か《B》/「名」がリバースした時』（RZ/S46-102/55-078）：
                # source=被反转角色；按特征/名过滤（source 为 None 时与历史一致放行）
                continue
            if trigger == "OnOtherLeavesStage" and source is not None \
                    and not _trigger_mods_ok(ab.trigger, trigger, source=source):
                # [AUD1] 「他のあなたの《X》のキャラが舞台から控え室に置かれた時」：
                #   source=退场卡，按 `HasTrait T` 过滤（无修饰的裸键＝任意其他角色，放行）
                continue
            # [AUD1-5] 警铃时机分流：卡面写「メインフェイズの始め」的走主要阶段那一路，
            #   其余（含「クライマックスフェイズの始め」与未写明者）走高潮阶段那一路。
            #   广播侧用 `extra["alarm_timing"]` 标注；两侧都缺省时行为与历史一致。
            if trigger == "Alarm":
                _want_t = (extra or {}).get("alarm_timing")
                if _want_t:
                    _is_main = "メインフェイズの始め" in str(getattr(ab, "text", "") or "")
                    if _is_main != (_want_t == "main"):
                        continue
            key = (id(ci), id(ab), eff)
            # 「ターンN」（tpt_mode="use"）与「1ターンにつきN回まで」显式限制：
            # 计数必须按**能力**归一，不能带"事件实例"维度——否则同回合换个 target
            # （或再离场一次）就是一个新计数桶，限制形同虚设。
            # 例：BAV/W129-071 一回合两次刷新罚血都翻到 CX ⇒ 修前会抵消两次；
            #     BD/W47-027（ターン3）每个登场角色各可用 3 次。
            # 未显式限制的能力**保持既有分桶**：它们承载"每次事件各触发一次"的语义
            # （引擎以 times_per_turn 默认 1 近似官方"每次事件都触发"）。
            _explicit_tpt = (getattr(getattr(ab, "st", ab), "tpt_mode", "trigger") == "use"
                             or getattr(getattr(ab, "st", ab), "times_per_turn", 1) > 1)
            if not _explicit_tpt:
                if extra and extra.get("target") is not None:
                    key = key + (id(extra["target"]),)
                if trigger == "OnSentFromStageToWaitingRoom":
                    # leaving the stage is a per-event trigger: the same character
                    # can be sent to the waiting room several times per turn (e.g.
                    # covered-over, re-encored, covered again) and each event fires
                    key = key + (len(game.retired_this_turn),)
            # 「1ターンにつきN回まで発動する」：默认每回合一次；times_per_turn>1 按 N 次
            limit = getattr(ab, "times_per_turn", 1)
            # 无次数限制的自能力（段内既无「ターンN」也无「1ターンにつきN回まで」）：
            # 不按回合计数 ⇒ 满足条件即可无限触发
            if (not getattr(ab, "unlimited", False)
                    and game.ability_used_count(key) >= limit):
                continue
            # [JP608] 顶层条件已不成立 ⇒ 不进队列
            if _static_cond_false(game, player, ci, ab,
                                  getattr(game, "_current_controller", None)):
                continue
            pending.append((ci, ab, key))
        for st in ci.extra_abilities:
            if getattr(st, "op", None) != "GainAbility" or not st.args:
                continue
            gtrig = " ".join(str(a) for a in st.args)
            if not _trigger_matches(gtrig, trigger):
                continue
            wrap = _GainAbilityWrap(st)
            key = (id(ci), id(st), trigger)
            limit = getattr(st, "times_per_turn", 1)
            if (not getattr(st, "unlimited", False)
                    and game.ability_used_count(key) >= limit):
                continue
            pending.append((ci, wrap, key))
    return pending


def _ability_rank(ci, ab) -> int:
    """该能力在其卡面上的序号（1-based）——同卡多效果时用于「能力N」标签。
    卡面能力直接匹配；授予/额外能力（_GainAbilityWrap 或 GainAbility Step）接在卡面之后编号。"""
    try:
        cand = list(getattr(ci.card, "abilities", None) or [])
        real = getattr(ab, "st", ab)
        for i, x in enumerate(cand, 1):
            if x is ab or x is real:
                return i
        extras = [st for st in (getattr(ci, "extra_abilities", None) or [])
                  if getattr(st, "op", "") == "GainAbility"]
        for i, st in enumerate(extras, 1):
            if st is real or st is ab:
                return len(cand) + i
    except Exception:
        pass
    return 0


def _resolve_order(game: Game, player: PlayerState, pending, trigger: str, source, controller,
                   extra_labels=None) -> list:
    """Human player picks which of the pending triggers resolves first (卡图选择).
    标签直接用「能力N」（配合卡图与卡名区分；同卡多条「アタックした時」效果前缀相同，
    長文描述反而分不清——用户规则：卡图下直接写能力1/能力2）。"""
    order = list(range(len(pending)))
    if len(pending) > 1 and getattr(controller, "is_human", False):
        # 「能力N」按该卡的**卡面能力序号**编号（同卡多效果时才有意义；求不出则退回队列下标），
        # 并附枠位 slot 供弹窗区分同名卡（用户 2026-09-10 裁定）
        ranks = [_ability_rank(ci, ab) for ci, ab, _ in pending]
        shown = [("能力%d" % ranks[i]) if ranks[i] else ("能力%d" % (i + 1))
                 for i in range(len(pending))]
        # [NIK-66b] 回忆区/休息室等非舞台区的卡：slot_label_of 只认舞台枠，这里补中文区名，
        #   否则弹窗显示「[位置不明]」分不清是哪张（实机：回忆区的 Easy revenge!）。
        _zone_cn = {"memory": "回忆区", "waitingroom": "休息室", "waiting_room": "休息室",
                    "hand": "手牌", "clock": "时钟区", "stock": "库存区", "deck": "卡组",
                    "climaxarea": "高潮区", "level": "等级区"}
        slots = [(slot_label_of(ci) or _zone_cn.get(getattr(ci, "zone", ""), ""))
                 for ci, _, _ in pending]
        if hasattr(controller, "choose_encore_event"):
            events = [{"card": ci, "label": shown[i], "slot": slots[i]}
                      for i, (ci, ab, _) in enumerate(pending)]
            try:
                choice = controller.choose_encore_event(
                    EffectContext(game, player, source, controller), events)
                if 0 <= choice < len(pending):
                    order = [choice] + [i for i in range(len(pending)) if i != choice]
                return order
            except Exception:
                pass
        labels = [f"{i + 1}. [{slots[i] or '位置不明'}] {ci.card.name}：{shown[i]}"
                  + (f"（{extra_labels[i]}）" if extra_labels and i < len(extra_labels)
                     and extra_labels[i] else "")
                  for i, (ci, ab, _) in enumerate(pending)]
        try:
            choice = controller.choose_option(
                EffectContext(game, player, source, controller),
                f"多个自效果触发（{trigger}），选择先结算的（其余按顺序）：",
                labels + ["全部按默认顺序结算"])
            if 0 <= choice < len(pending):
                order = [choice] + [i for i in range(len(pending)) if i != choice]
        except Exception:
            pass
    if len(pending) > 1 and not getattr(controller, "is_human", False):
        # [NIK-65] AI 也行使「自效果结算顺序」的选择权：优先问策略 hook。
        #   非法排列 / 抛异常 / 无 hook ⇒ 回退默认顺序（绝不冒险）。
        _hook = getattr(controller, "decide_trigger_order", None)
        if callable(_hook):
            try:
                _info = [{"index": i, "card": ci, "ability": ab, "key": _k,
                          "name": getattr(getattr(ci, "card", None), "name", ""),
                          "label": (extra_labels[i]
                                    if extra_labels and i < len(extra_labels) else ""),
                          "ops": [getattr(s, "op", "")
                                  for s in (getattr(ab, "body", None) or [])]}
                         for i, (ci, ab, _k) in enumerate(pending)]
                _got = _hook(EffectContext(game, player, source, controller),
                             _info, trigger)
                if isinstance(_got, (list, tuple)) \
                        and sorted(int(x) for x in _got) == list(range(len(pending))):
                    order = [int(x) for x in _got]
            except Exception:
                pass
    return order


def _would_fizzle(player: PlayerState, ab) -> bool:
    """这个能力会不会**空转**（执行了也不会产生任何变化）——目前只认 `Bond`。

    `ws/effects.py::6242` 的 `Bond <name1>|<name2>`：从**休息室**按卡名取 1 张加入手牌，
    休息室里没有目标就直接 `return`。而自动能力的 cost（例：`AN-94` 的
    `PayCost(Discard 1 IsCharacter)`）在 body 之前就付掉了 ⇒ 白亏一张手牌
    （用户 2026-09-26 报告）。规则上也成立：效果不能产生任何变化时不必发动。

    只认 `Bond` 是**保守**选择（用户点头的范围），避免影响其它自动能力的结算。
    """
    try:
        # 深扫：`Bond` 通常是 `PayCost(...)` 的**子节点**（实测 `GFL/SZ11-004` 的
        # OnPlay body 顶层只有 `PayCost`，`Bond(AK-12)` 在 children 里）。
        stack = list(getattr(ab, "body", None) or [])
        while stack:
            st = stack.pop()
            if str(getattr(st, "op", "")) != "Bond":
                stack.extend(getattr(st, "children", None) or [])
                continue
            raw = " ".join(str(x) for x in (getattr(st, "args", None) or []))
            names = [x.strip() for x in raw.replace("\\|", "|").split("|") if x.strip()]
            if not names:
                continue
            try:
                from .effects import _nm as _nmf
            except Exception:
                _nmf = None

            def _k(s, _f=_nmf):
                return _f(s) if callable(_f) else str(s or "").strip()

            want = {_k(n) for n in names}
            for c in (getattr(player, "waiting_room", None) or []):
                if _k(getattr(getattr(c, "card", c), "name", "")) in want:
                    return False          # 有目标 ⇒ 不会空转
            return True                   # 休息室里没有目标 ⇒ 空转
    except Exception:
        return False
    return False


def _execute_entry(game: Game, player: PlayerState, ci, ab, key, trigger: str,
                   extra: Optional[dict], controller) -> bool:
    """Execute ONE queued trigger entry (pre-check, ask, run, refresh)."""
    if game.game_over():
        return False
    # 用户规格（2026-09-26）：**空转的能力不发动** —— 放在计次数与付 cost **之前**，
    # 否则代价已付、body 却在没有目标时直接 return（AN-94 的绊白丢一手）。
    #
    # 用户 2026-09-26 二次澄清（bug 报告）：这条**只约束 AI**。人类玩家必须照常收到
    # 询问 —— 「空发」本身就是一种可用的操作（`GFL/SZ11-004` 那类），不能替他决定。
    # 原先在引擎层**无条件**拦掉，玩家侧连询问框都不出现。
    try:
        if not getattr(controller, "is_human", False) and _would_fizzle(player, ab):
            return False
    except Exception:
        pass
    # 「ターンN」标记（tpt_mode='use'）：只算真正使用的次数——触发但条件不满足/
    # 玩家不发动不占次数，本回合再触发仍可尝试。文本限制（'trigger'，默认）：
    # 「1ターンにつきN回まで発動する」触发了就算次数（开头即计）。
    use_mode = getattr(getattr(ab, "st", ab), "tpt_mode", "trigger") == "use"
    _unlimited = getattr(getattr(ab, "st", ab), "unlimited", False)
    if not use_mode and not _unlimited:
        game.use_ability(key)
    # 批 NP-2：指定名登场事件（他のあなたの「X」が…置かれた時）按**刚登场的卡名**过滤。
    # 放在 _execute_entry 入口 —— 三条执行路径（trigger_auto / 队列 / battle）的唯一必经点。
    # 刚登场的卡由 NP-1 注入到 extra[target]。卡名比对忽略空白（引擎惯例）。
    if trigger == "OnOtherPlayedNormally":
        _src2 = (extra or {}).get("target")
        _w2 = None
        _wc2 = None
        _wt2 = None                                                     # [JP449] HasTrait 限定
        for _r2 in str(getattr(ab, "trigger", "") or "").split("|"):
            _t2 = _r2.strip()
            if _t2.startswith("OnOtherPlayedNormally Name "):
                _w2 = _t2[len("OnOtherPlayedNormally Name "):].strip()
                break
            # [JP213] NameContains A||B：卡名**包含**任一子串即命中
            #   （TL/W37-P07「他のあなたのカード名に「唯」か「春菜」を含むキャラが…」；
            #    既有 Name 分支是精确相等，逐字保留 ⇒ 两条互不干扰）
            if _t2.startswith("OnOtherPlayedNormally NameContains "):
                _wc2 = _t2[len("OnOtherPlayedNormally NameContains "):].strip()
                break
            # [JP449 / 显示层第 27 条] `OnOtherPlayedNormally HasTrait 風`：原文
            #   「他のあなたの**《風》**のキャラが手札から舞台に置かれた時」（`ANM/W138-015`）
            #   ⇒ 刚登场的卡必须持有该特征（`A||B` 亦可）。
            if _t2.startswith("OnOtherPlayedNormally HasTrait "):
                _wt2 = _t2[len("OnOtherPlayedNormally HasTrait "):].strip()
                break
        if _wt2 is not None and _src2 is not None:
            _traits2 = [x.strip() for x in _wt2.split("||") if x.strip()]
            _own2 = list(getattr(_src2.card, "traits", None) or [])
            if not any(_x in _own2 for _x in _traits2):
                return
        if _w2 is not None and _src2 is not None and \
                re.sub(r"\s+", "", _w2) != re.sub(r"\s+", "", _src2.card.name or ""):
            return
        if _wc2 is not None and _src2 is not None:
            _nm2 = re.sub(r"\s+", "", _src2.card.name or "")
            _subs2 = [re.sub(r"\s+", "", x) for x in _wc2.split("||") if x.strip()]
            if not any(_s and _s in _nm2 for _s in _subs2):
                return
    ctx = EffectContext(game, player, ci, controller)
    ctx.ability_key = key   # for RefundTimesPerTurn (re-triggerable this turn)
    ctx.current_ab = ab     # 当前执行的能力（effects 据 tags 广播 OnUseAccel 等）
    ctx.trigger = trigger   # 弹窗标题显示触发来源/原因
    if isinstance(ab, _GainAbilityWrap):
        # 供嵌套能力内 GrantNestedAbilityToTarget 使用：把当前触发中的
        # GainAbility 容器 Step 暴露给效果体（复制到其他角色即「この能力を与える」）
        ctx.grant_step = ab.st
    ctx.extra_target = extra.get("target") if extra else None
    ctx.opponent_brainstorm_climax = (extra or {}).get("brainstorm_climax", 0)
    if extra and extra.get("battle_opponent"):
        ci.battle_opponent = extra["battle_opponent"]
    from .effects import _eval
    # [NIK-61] 只报「谁 · 什么效果 · 何时」；效果原文只在弹窗/卡面显示，避免日志噪声
    log_head = f"[效果] {player.name} 触发 {ci.card.name} 的{trigger}"
    game.log(log_head)   # 触发行：是否执行在后续行标注
    if not _precheck_conditions(ctx, ab.body, ci, extra):
        # [M4A1-2] 条件块之外还有兄弟步骤时不能整体判"未执行"：条件不满足
        # 只意味着跳过 If 内的可选动作，If 之外的结果句仍须执行
        # （M4A1 GFL/SZ11-003：时钟 0 无法回血，但「那个回合中+3000」照常生效）。
        if not _body_has_sibling_tail(ab.body):
            game.log(f"    → 未执行（条件不满足）")
            return False
    first_op = ab.body[0].op if ab.body else ""
    eff = trigger
    is_climax_auto = ci.card.is_climax and eff == "OnPlay"
    # standby CX 从手牌放置高潮区：卡面【自】「このカードが手札からCX置場に置かれた
    # 時、[[standby.gif]]の効果を行う」——解析器约定该 OnClimaxPlay 能力 body 为空
    # （图标效果由触发机制处理），但放置高潮区时同样应执行 standby 效果（与触发图标
    # 版同款：控室选 <=自己等级+1 角色横置到舞台空位）。GA19/S131-135S 等全池 118 张。
    if not ab.body and trigger == "OnClimaxPlay" and ci.card.is_climax \
            and "standby" in (ab.text or ""):
        try:
            did = do_standby_effect(game, player, controller, source=ci,
                                    prompt_head="CX放置·待机")
        except Exception:
            did = False
        game.log("    → 已执行（standby CX 拉人）" if did
                 else "    → 未发动（standby CX：无可选/放弃/舞台无空位）")
        if use_mode and did:
            game.use_ability(key)
        refresh_continuous(player)
        return True
    # 批 CP-1：代价不可支付时**不询问**（用户要求）—— 先做只读预检。
    if getattr(controller, "is_human", False) and ab.body \
            and getattr(ab.body[0], "op", "") == "PayCost":
        try:
            from .effects import cost_payable as _cp1
            if not _cp1(ctx, list(getattr(ab.body[0], "args", None) or [])):
                game.log("    → 未发动（费用不足）")
                return False
        except Exception:
            pass
    if getattr(controller, "is_human", False) \
            and first_op not in ("PayCost", "Question") \
            and not is_climax_auto \
            and (_body_has_optional(ab.body) or _text_has_optional(ab.text)):
        try:
            # 效果原文（与日志区 [效果] 行同源 ab.text）一并显示在弹窗内，
            # 方便玩家核对当前询问对应哪条效果
            _eff_txt = (ab.text or "").strip()
            _q = f"是否触发 {ci.card.name} 的{trigger}效果？"
            if _eff_txt:
                _q += "\n\n" + _eff_txt
            if not controller.ask_yes_no(ctx, _q):
                game.log(f"    → 未执行（玩家选择不发动）")
                return False
        except Exception:
            pass
    if is_climax_auto:
        ctx.climax_auto = True
    execute(ctx, ab.body)
    if use_mode:
        # ターンN：只有真正发动才占次数。费用开头的能力以 PayCost 确认结果为准
        # （PayCost 成功置 ctx.cost_paid；拒绝/失败不占，下次触发仍可尝试）。
        if ab.body and ab.body[0].op == "PayCost":
            used = bool(getattr(ctx, "cost_paid", False))
        elif (len(ab.body) == 1
              and ab.body[0].op in ("Question", "Question_Obvious")):
            # 整段效果 = 一次「…してよい」可选询问：玩家跳过 ⇒ 未使用，不占次数
            # （effects 的 Question 在「拒绝且无 Else」时置 ctx.question_declined）
            used = not bool(getattr(ctx, "question_declined", False))
        else:
            used = True
        if used:
            game.use_ability(key)
    refresh_continuous(player)
    _log_effect_done(game, ctx)
    return True


def fire_cover_and_play(game: Game, player: PlayerState, old: Optional[CardInstance],
                        new_ci: CardInstance, controller):
    """覆盖出场：被替换角色的"进入休息室"效果与新卡的"登场"效果、
    退场角色的"再演"同时可处理——全部进入处理队列，玩家自选顺序（卡图）。"""
    events: List[tuple] = []
    # [NIK-106] 先重算常驻效果：**新登场卡自身的 cont 可能授予触发型能力**
    #   （DCT/S86-006『记忆满足 ⇒ 获得「登场时选其他1张，等级+1」』以 GainAbility 挂载）。
    #   refresh 原本只发生在效果结算末尾 ⇒ 这里收集 OnPlay/OnPlayHand 时能力还没挂上
    #   ⇒ 实机表现为"该效果没有任何选目标弹窗/根本没触发"。
    try:
        refresh_continuous(player)
    except Exception:
        pass
    if old is not None:
        for (c2, ab, key) in _collect_pending(game, player, "OnSentFromStageToWaitingRoom",
                                              source=old, extra=None, include_memory=False):
            events.append(("trigger", player, c2, ab, key, "OnSentFromStageToWaitingRoom"))
        # [AUD1] 「**他の**自分の…が舞台から控え室に置かれた時」＝ `OnOtherLeavesStage`
        #   （全池 10 张，此前无广播 ⇒ 永不触发）
        for (c2, ab, key) in _collect_pending(game, player, "OnOtherLeavesStage",
                                              source=old, extra=None, include_memory=False):
            events.append(("trigger", player, c2, ab, key, "OnOtherLeavesStage"))
        # 退场角色的再演：同队列可选择（WS：角色进休息室时可宣言再演）——有効性マーク
        old._encore_offer = True
        events.append(("encore", player, old))
    for (c2, ab, key) in _collect_pending(game, player, "OnPlay",
                                          source=new_ci, extra=None, include_memory=False):
        events.append(("trigger", player, c2, ab, key, "OnPlay"))
    # 手札から限定登场（OnPlayHand：「このカードが手札から舞台に置かれた時」双源句的
    # 手牌打出源，506 BD/W125-050 等）——与普通 OnPlay 分开收集，效果放台不触发
    for (c2, ab, key) in _collect_pending(game, player, "OnPlayHand",
                                          source=new_ci, extra=None, include_memory=False):
        events.append(("trigger", player, c2, ab, key, "OnPlayHand"))
    # [JP597] 「回想」（`STS/W140-0xx` 族）：『あなたのキャラが**舞台以外から**舞台に置かれた時』
    #   是**观察型**事件 —— 持有者在**回忆区**，所以要 `source=None`（扩到己方全员）
    #   ＋ `include_memory=True`（把回忆区纳入）。此前**只有**效果放台
    #   （`effects.py::_fire_placed_on_stage`）会广播，**从手牌正常登场**不广播
    #   ⇒ 手牌登场的回想从不诱发（用户 2026-10-26 报告 `STS/W140-078`）。
    for (c2, ab, key) in _collect_pending(game, player, "OnMyCharPlacedFromNonStage",
                                          source=None, extra={"target": new_ci},
                                          include_memory=True):
        events.append(("trigger", player, c2, ab, key, "OnMyCharPlacedFromNonStage"))
    # 477 アイマス：他のあなたの…が手札から舞台に置かれた時（覆盖出场也算登场）
    for (c2, ab, key) in _collect_pending(game, player, "OnOtherPlayedNormally",
                                          source=new_ci, extra={"target": new_ci},
                                          include_memory=False):
        events.append(("trigger", player, c2, ab, key, "OnOtherPlayedNormally"))
    # [AUD1] 「他のあなたの『絆』を持つキャラが手札から舞台に置かれた時」（全池 1 张）：
    #   観測型 ⇒ source=None 让收集集合自动扩到己方全员，主体放 extra.target
    #   絆判定与 `effects._eval` 的 HasBond 同款（任一能力 tags 以 `Bond` 开头）：
    #   注意那个 `_has_bond_tag` 是 `_eval` 内的**嵌套函数**，不能 import ⇒ 此处内联。
    _is_bond = False
    for _ab0 in getattr(new_ci.card, "abilities", None) or []:
        if any(str(_tg0).startswith("Bond")
               for _tg0 in (getattr(_ab0, "tags", None) or [])):
            _is_bond = True
            break
    if _is_bond:
        for (c2, ab, key) in _collect_pending(game, player, "OnOtherBondPlayed",
                                              source=None, extra={"target": new_ci},
                                              include_memory=False):
            events.append(("trigger", player, c2, ab, key, "OnOtherBondPlayed"))
    # [AUD1] 「他のあなたの《X》のキャラか**このカード**が手札から舞台に置かれた時」
    #   （全池 15 张）：条件 = 置かれた卡是别的《X》角色 **或** 就是能力持有者自己
    for (c2, ab, key) in _collect_pending(game, player, "OnOtherTraitOrSelfPlay",
                                          source=None, extra={"target": new_ci},
                                          include_memory=False):
        _mtr = re.search(r"HasTrait\s+(\S+)", str(getattr(ab, "trigger", "") or ""))
        if new_ci is c2:
            pass                                    # 「かこのカード」分支：自己登场
        elif _mtr:
            try:
                from .effects import _trait_has as _th
                if not _th(new_ci, _mtr.group(1)):
                    continue
            except Exception:
                continue
        else:
            continue
        events.append(("trigger", player, c2, ab, key, "OnOtherTraitOrSelfPlay"))
    if not events:
        return
    # 批 NP-4：队列执行不带 extra，「刚登场的卡」必须另行传递 —— 否则
    # _run_event_queue → _execute_entry(extra=None) ⇒ ctx.extra_target=None
    # ⇒ PlayedCardNoMarker 等「そのキャラ」条件恒假（日志：未执行（条件不满足））。
    game._last_played_target = new_ci
    game.event_queue.extend(events)
    fl = getattr(game, "_flush_events", None)
    if fl is not None:
        try:
            fl()
        except Exception:
            pass
    else:
        # 无 flush 回调（非对局环境）：直接顺序执行触发事件（跳过再演）
        for e in events:
            if game.game_over():
                break
            if e[0] == "encore":
                continue
            _, pl, ci, ab, key, trig = e
            # 批 NP-4：非对局环境同样带上「刚登场的卡」
            _ex4 = None
            # [JP597] 同 battle.py：回想（`OnMyCharPlacedFromNonStage`）也要刚登场的卡作 extra_target。
            if trig in ("OnOtherPlayedNormally", "OnMyCharPlacedFromNonStage"):
                _t4 = getattr(game, "_last_played_target", None)
                if _t4 is not None:
                    _ex4 = {"target": _t4}
            _execute_entry(game, pl, ci, ab, key, trig, _ex4, controller)


def _ask_next_index(game: Game, player: PlayerState, entries, trigger, source, controller,
                    labels=None):
    """[NIK-76] 询问**下一条**结算哪张。`entries` = [(ci, ab, key, trig, extra), ...]。

    返回 `(index, stop)`；`stop=True` 表示玩家选择「全部按默认顺序结算」⇒ 之后不再询问。
    人类 → `choose_option`（有卡图选择接口则优先）；AI → **每步重新问** `decide_trigger_order`。
    """
    n = len(entries)
    # [JP608] 只剩 **1 条**时也要弹一次确认：用户 2026-10-27 报告「前一张选择发动、
    #   后一张不询问就直接发动」。WS 上自动能力默认必须发动，但**至少要问一次**
    #   （否则玩家完全感知不到这张效果被结算了）。AI 侧不弹，直接按默认走。
    if n <= 1:
        if n == 1 and getattr(controller, "is_human", False):
            try:
                _yn = getattr(controller, "ask_yes_no", None)
                if _yn is not None:
                    _ci0 = entries[0][0]
                    _nm = getattr(getattr(_ci0, "card", None), "name", "")
                    _yn(EffectContext(game, player, source, controller),
                        "结算这个自效果？（%s）" % _nm)
            except Exception:
                pass
        return 0, False
    if getattr(controller, "is_human", False):
        ranks = [_ability_rank(e[0], e[1]) for e in entries]
        shown = [("能力%d" % ranks[i]) if ranks[i] else ("能力%d" % (i + 1)) for i in range(n)]
        _zone_cn = {"memory": "回忆区", "waitingroom": "休息室", "waiting_room": "休息室",
                    "hand": "手牌", "clock": "时钟区", "stock": "库存区", "deck": "卡组",
                    "climaxarea": "高潮区", "level": "等级区"}
        slots = [(slot_label_of(e[0]) or _zone_cn.get(getattr(e[0], "zone", ""), ""))
                 for e in entries]
        label_txt = [f"{i + 1}. [{slots[i] or '位置不明'}] {entries[i][0].card.name}：{shown[i]}"
                     + (f"（{labels[i]}）" if labels and i < len(labels) and labels[i] else "")
                     for i in range(n)]
        if hasattr(controller, "choose_encore_event"):
            events = [{"card": e[0], "label": shown[i], "slot": slots[i]}
                      for i, e in enumerate(entries)]
            try:
                choice = controller.choose_encore_event(
                    EffectContext(game, player, source, controller), events)
                if isinstance(choice, int) and 0 <= choice < n:
                    return choice, False
                return 0, True
            except Exception:
                pass
        try:
            choice = controller.choose_option(
                EffectContext(game, player, source, controller),
                f"多个自效果触发（{trigger}），选择**接下来**结算的：",
                label_txt + ["全部按默认顺序结算"])
        except Exception:
            choice = -1
        if isinstance(choice, int) and 0 <= choice < n:
            return choice, False
        return 0, True
    _hook = getattr(controller, "decide_trigger_order", None)
    if callable(_hook):
        try:
            info = [{"index": i, "card": e[0], "ability": e[1], "key": e[2],
                     "name": getattr(getattr(e[0], "card", None), "name", ""),
                     "label": (labels[i] if labels and i < len(labels) else ""),
                     "ops": [getattr(s, "op", "") for s in (getattr(e[1], "body", None) or [])]}
                    for i, e in enumerate(entries)]
            got = _hook(EffectContext(game, player, source, controller), info, trigger)
            if isinstance(got, (list, tuple)) and got and int(got[0]) in range(n):
                return int(got[0]), False
        except Exception:
            pass
    return 0, False


def _run_pending_sequence(game: Game, player: PlayerState, entries, trigger, source,
                          controller, labels=None):
    """[NIK-76] 逐条结算：**每结算一条重新询问下一条**（人类弹窗 / AI hook）。

    `entries` = [(ci, ab, key, trig, extra), ...]（trig/extra 为该条自己的）；
    `labels` 为来源标签（可选，弹窗文案与 AI info 用）。
    玩家/AI 可选「全部按默认顺序结算」⇒ 其后不再询问，按队列顺序走完。
    AI 的 097/029 时序规格（`_peek_pending_hold`，原 NIK-66b）在此消费。
    """
    remaining = list(range(len(entries)))
    auto = False
    while remaining:
        if auto:
            pick = remaining[0]
        else:
            sub = [entries[i] for i in remaining]
            sub_labels = [labels[i] for i in remaining] if labels else None
            got, stop = _ask_next_index(game, player, sub, trigger, source, controller,
                                        sub_labels)
            if got not in range(len(remaining)):
                got = 0
            pick = remaining[got]
            auto = stop
        remaining.remove(pick)
        ci, ab, key, trig, extra = entries[pick]
        # 批 NP-1：OnOtherPlayedNormally 由 UI/AI 层广播时只带 source（刚登场的卡），
        # extra 里没有 target ⇒ ctx.extra_target 为 None ⇒ 依赖它的条件
        # （PlayedCardNoMarker「そのキャラの下にマーカーがないなら」）恒假、整个能力被跳过
        #（CSM/S96-087 ↔ CSM/S96-096 的配合）。此处把 source 注入 extra["target"]。
        _ex = extra
        if trig == "OnOtherPlayedNormally" and source is not None:
            _ex = dict(extra or {})
            _ex.setdefault("target", source)
        _execute_entry(game, player, ci, ab, key, trig, _ex, controller)
        # [NIK-66b] AI 对 097/029 的时序规格（用户 2026-09-26）：097 看到潮时置
        #   `_peek_pending_hold`，意图是「让 029 的磨底先结算，其余 097 之后再继续」。
        if remaining and getattr(controller, "_peek_pending_hold", False):
            try:
                setattr(controller, "_peek_pending_hold", False)
            except Exception:
                pass

            def _ops_deep(steps, acc):
                for s in steps or []:
                    acc.append(getattr(s, "op", ""))
                    _ops_deep(getattr(s, "children", None), acc)
                return acc

            def _mill_first(j, _ent=entries):
                # [NIK-66c] 必须递归：029 的 body 顶层是 If(ClimaxInZone …) 容器，
                #   只看顶层 op 会漏掉里面的 OpponentDeckBottomToWR。
                _ops = _ops_deep(getattr(_ent[j][1], "body", None), [])
                return 0 if any(o.startswith(("OpponentDeck", "Mill")) for o in _ops) else 1

            remaining.sort(key=_mill_first)


def trigger_auto(game: Game, player: PlayerState, trigger: str, source: Optional[CardInstance] = None,
                 extra: Optional[dict] = None, controller=None, include_memory: bool = False):
    """Trigger matching auto abilities. When `source` is given, only the source's
    own abilities are considered (e.g. OnPlay fires only on the just-played card).
    `include_memory=True` also scans the player's memory zone (for 'InMemory'
    abilities such as Easy Revenge's OnOtherAttacks synergy).
    When multiple abilities match and the controller is human, the player picks
    the order they resolve in (0..N-1, then '全部按顺序' = default order)."""
    if game.game_over():
        return
    pending = _collect_pending(game, player, trigger, source, extra, include_memory)
    if not pending:
        return
    # [NIK-76] **逐条询问**：每结算一条后重新询问「下一条结算哪张」。
    #   原先 `_resolve_order` 只问一次，选定后其余按队列顺序一路走完
    #   ⇒ 玩家回不到选择窗（用户 2026-10-03 报告）。
    _run_pending_sequence(game, player,
                          [(ci, ab, key, trigger, extra) for ci, ab, key in pending],
                          trigger, source, controller)
    # 效果处理中产生的再演/退场事件入队后，在此统一处理（自选顺序）
    fl = getattr(game, "_flush_events", None)
    if fl is not None:
        try:
            fl()
        except Exception:
            pass


def trigger_auto_merged(game: Game, player: PlayerState, specs, source=None,
                        controller=None) -> None:
    """[NIK-66] 同一时点的多个 trigger 合并成**一次广播、一个队列**。

    `specs` = [(trigger, extra, include_memory), ...]，列表顺序 = 默认结算顺序。
    依据：『このカードがアタックした時』（攻击者自身 OnAttack）与
    『あなたの「X」がアタックした時』（回忆区/舞台的 OnOtherAttacks）是**同一时点**，
    应由该玩家自选顺序 ⇒ 不能拆成两次广播各排各的。
    """
    if game.game_over():
        return
    if controller is None:
        controller = getattr(game, "_current_controller", None)
    _cn = {"OnAttack": "攻击时", "OnOtherAttacks": "己方角色攻击时"}
    merged, labels = [], []
    for trig, extra, inc_mem in specs:
        _got = _collect_pending(game, player, trig, source, extra, inc_mem)
        for ci, ab, key in _got:
            merged.append((ci, ab, key, trig, extra))
            labels.append(_cn.get(trig, trig))
        # [NIK-68] 诊断：回忆区有『己方角色攻击时』能力却一条都没收集到 ⇒ 明确写出来，
        #   便于区分「条件不满足」与「根本没进队列」。
        #   （用户 2026-10-03「丢了一段 Easy revenge!」就缺这个信息；实机复现表明
        #    引擎每次攻击都会重新触发，故多数情况是条件不满足。）
        if not _got and inc_mem and trig == "OnOtherAttacks":
            _cand = [ci.card.name for ci in list(getattr(player, "memory", None) or [])
                     if any(getattr(a, "kind", "") == "auto"
                            and str(getattr(a, "trigger", "")).startswith("OnOtherAttacks")
                            for a in (getattr(ci.card, "abilities", None) or []))]
            if _cand:
                try:
                    game.log("    [触发] 回忆区的 %s『己方角色攻击时』本次未触发（条件不满足）"
                             % "、".join(dict.fromkeys(_cand)))
                except Exception:
                    pass
    if not merged:
        return
    # [NIK-76] 合并队列同样**逐条询问**（hold 时序规格已移入 _run_pending_sequence）
    _run_pending_sequence(game, player, merged,
                          "＋".join(str(s[0]) for s in specs), source, controller,
                          labels=labels)
    fl = getattr(game, "_flush_events", None)
    if fl is not None:
        try:
            fl()
        except Exception:
            pass


def do_standby_effect(game: Game, p: PlayerState, controller,
                      source: Optional[CardInstance] = None,
                      prompt_head: str = "触发·待机") -> bool:
    """standby 共用效果：从控室选 1 张 等级<=自己等级+1 的角色，横置放到舞台。

    放置枞由玩家自选（choose_standby_slot：5 枞均可选，已占枞选择后覆盖，
    旧卡送入控室——按 WS 裁定 standby 的「舞台の好きな枠に置く」允许压场）。

    两处调用同一实现：
    - 触发图标翻出 standby CX（battle._apply_trigger_icon 的 standby 分支）；
    - standby CX 从手牌放置高潮区（_execute_entry 中 OnClimaxPlay 且 body 空、
      文本为「[[standby.gif]]の効果を行う」形态——解析器约定图标效果由触发机制
      处理，但卡面【自】在放置高潮区时同样执行，见 GA19/S131-135S 等全池 118 张）。

    返回 True=已放置；False=未发动（无可选/玩家放弃）。"""
    if controller is None:
        return False
    chars = [c for c in p.waiting_room
             if c.is_character and c.level <= p.level_number + 1]
    if not chars:
        game.log(f"    [{prompt_head}] 未执行（控室无符合条件的角色）")
        return False
    try:
        chosen = controller.choose_cards(
            EffectContext(game, p, source, controller), chars, 0, 1,
            prompt=f"{prompt_head}：选择要横置上场的角色（可不选）")
    except Exception:
        chosen = []
    if not chosen:
        game.log(f"    [{prompt_head}] 未执行（未选择角色）")
        return False
    c = chosen[0]
    # 选枞：玩家自选（含已占枞覆盖）；无 choose_standby_slot 接口（第三方/测试）
    # 时回退默认——空位优先，全满则覆盖 0 号枞（旧卡同样送控室，不凭空消失）
    pos = None
    pick = getattr(controller, "choose_standby_slot", None)
    if pick is not None:
        try:
            pos = pick(EffectContext(game, p, source, controller), p, c)
        except Exception:
            pos = None
    if pos is None or not isinstance(pos, int) or not (0 <= pos <= 4):
        pos = game.first_free_stage(p)
        if pos == -1:
            pos = 0
    game._remove_from_zone(c)
    old = p.stage.get(pos)
    if old is not None and old is not c:
        # 覆盖：旧卡送入控室（move_to 经 _on_stage_leaves 自动入队再演/退场事件）
        game.move_to(old, "waitingroom")
        game.log(f"    [{prompt_head}] 覆盖 {old.card.name}（送控室）")
    p.stage[pos] = c
    c.zone = "stage"
    c.state = "rest"
    game.log(f"    [{prompt_head}] {c.card.name} 横置上场（位置 {pos}）")
    # 注意：覆盖旧卡产生的退场/再演事件**不在此结算**——若本效果在触发检查
    # （多重判定）中执行，严格规则下触发动作期间不能插入触发卡外的效果，
    # 退场与再演须延后到触发动作结束（battle._trigger_check 尾部统一 flush）。
    # 高潮区放置（OnClimaxPlay）场景的事件由引擎既有 flush 点处理（阶段结束）。
    # 待机登场事件：standby 限定效果（OnPlayStandby）触发；普通 OnPlay
    # （含"手札から"系，语义不同）不在此广播，保持既有近似；对方视角
    # 「相手のキャラが standby で舞台に置かれた時」（OnOpponentStandbyPlayed）
    try:
        trigger_auto(game, p, "OnPlayStandby", source=c, controller=controller)
        opp2 = game.other(p)
        ctrl2 = getattr(game, "controller_p2" if opp2 is game.players[1]
                        else "controller_p1", None)
        trigger_auto(game, opp2, "OnOpponentStandbyPlayed", source=c, controller=ctrl2)
    except Exception:
        pass
    return True


def _climax_placed_condition(ab_trigger: str, ci: CardInstance) -> bool:
    """OnClimaxPlay 事件：带『CX置場に「名」が置かれた時』『トリガーアイコンがXのCXが
    置かれた時』条件的能力，验证当前高潮卡是否满足。无条件的 OnClimaxPlay 恒真。

    判定走统一求值器（subject = 被放置的高潮卡；多值名「A」|「B」不再丢第二个）。"""
    if not _trigger_mod_names(ab_trigger, "OnClimaxPlay"):
        return True
    names = set()
    icons = []
    for mod_str in _event_mod_strings(ab_trigger, "OnClimaxPlay"):
        for name, args in _parse_trigger_mods(mod_str):
            if name == "Name":
                names |= set(_mod_values(args[0] if args else ""))
            elif name == "TriggerIcons":
                icons.extend(_mod_values(args[0] if args else ""))
    if names and (ci.card.name in names or any(
            n in (getattr(ci.card, "aliases", None) or []) for n in names)):
        return True
    if icons and any(ic in _icons_of(ci) for ic in icons):
        return True
    return False


def _trigger_matches(ab_trigger: str, event: str) -> bool:
    """Match ability trigger text against event name.
    Multiple triggers are separated by '|' (e.g. 'OnPlay|OnSentFromStageToWaitingRoom')."""
    for raw in ab_trigger.split("|"):
        t = raw.strip()
        if t == event:
            return True
        if t.startswith(event + " "):
            return True
        if t.startswith(event + "_"):
            return True
        # e.g. ab trigger 'OnAttackDeclaration' vs event 'OnAttack'
        if event == "OnAttack" and t == "OnAttackDeclaration":
            return True
        # 「アタックの終わりに」：解析は OnAttackEnd を產出するが battle の発火は
        # OnEndOfAttack（trigger 表に両表記が混在）→ 双方向エイリアス
        if event in ("OnEndOfAttack", "OnAttackEnd") and t in ("OnEndOfAttack", "OnAttackEnd"):
            return True
        # 'OnReversedInBattle' fires for the OnReversed event
        if event == "OnReversed" and t == "OnReversedInBattle":
            return True
        # 'OnOtherCharacterAttacks' fires for the OnOtherAttacks event
        if event == "OnOtherAttacks" and t == "OnOtherCharacterAttacks":
            return True
        # [AUD1] 「すべてのプレイヤーのアタックフェイズの始めに」（全池 11 张）：
        #   引擎按回合玩家/对手分别广播 StartAttackPhase / StartOpponentAttackPhase
        #   ⇒ 两边的アタックフェイズ都该触发，别名到这两个事件即可（无需新广播）。
        if event in ("StartAttackPhase", "StartOpponentAttackPhase") \
                and t == "StartAllAttackPhase":
            return True
    return False


# ---------------------------------------------------------------------------
# act abilities
# ---------------------------------------------------------------------------

def use_act_ability(game: Game, player: PlayerState, ci: CardInstance, controller, ability_idx: int = -1) -> bool:
    """Player uses an act ability of a stage character. Returns True if used."""
    # このカードの【起】を使えない（授予/自身标记 CantUseActs）：此卡【起】禁用
    # （GA10/S131-114 相手後列授予 debuff；extra_abilities 由授予/cont 挂载）
    if any(getattr(e, "op", None) == "GainSpecialEffect"
           and "CantUseActs" in (getattr(e, "args", None) or [])
           for e in getattr(ci, "extra_abilities", None) or []):
        game.log(f"[能力] {ci.card.name} 因效果无法使用起能力")
        return False
    # 次の相手のターンの終わりまで、相手は舞台にいるキャラの【起】を使えない
    if getattr(game, "no_act_target", None) is player:
        game.log(f"[能力] {player.name} 被效果限制无法使用起能力（次の相手のターンまで）")
        return False
    if "BlockOpponentAct" in getattr(game, "block_opp", set()) \
            and player is not game.turn_player:
        game.log(f"[能力] {player.name} 本回合被限制无法使用起能力")
        return False
    acts = [ab for ab in _all_abilities(ci) if ab.kind == "act"]
    if not acts:
        return False
    idx = ability_idx if 0 <= ability_idx < len(acts) else 0
    ab = acts[idx]
    # 显式次数限制的起能力（ターンN 标记 或「1ターンにつきN回まで使える」）：
    # 普通【起】无限制（横置后不能再用，效果立回后可再用）→ 不计数。
    # 有限制 → 使用一次计一次，达到上限本回合不能再使用。
    tpt = getattr(ab, "times_per_turn", 1)
    limited = tpt > 1 or getattr(ab, "tpt_mode", "trigger") == "use"
    act_key = (id(ci), id(ab), "act")
    if limited and game.ability_used_count(act_key) >= tpt:
        game.log(f"[能力] {player.name} 的 {ci.card.name} 起能力本回合已达使用上限（{tpt}次）")
        return False
    ctx = EffectContext(game, player, ci, controller)
    ctx.trigger = "起能力"   # 弹窗标题显示触发来源/原因
    ctx.current_ab = ab      # 当前能力引用（加速【起】等按 tags 广播）
    # 条件性【起】（「レベルN以上/思い出N枚/控室有X 等条件で得る【起】」提升为
    # 卡级 act 时记录 condition_args）：条件不满足时该起能力不可用
    cond_args = getattr(ab, "condition_args", None)
    if cond_args:
        from .effects import _eval as _ev
        try:
            if not _ev(ctx, " ".join(str(x) for x in cond_args)):
                game.log(f"[能力] {ci.card.name} 的起能力使用条件未满足，无法使用")
                return False
        except Exception:
            pass   # 条件求值异常不阻断（保守放行，交由效果自身校验）
    # pay cost steps; compound costs (e.g. 'Discard 1 Any SendSelf BottomOfDeck')
    # are consumed segment by segment -- any segment failing cancels the whole
    # ability (no effect without cost)
    from .effects import _pay_cost_segment
    # [JP348b] 站姿预检需要与 effects 侧同一套判据（`CardPosition stand` 的求值）
    from .effects import _cost_self_filters as _csf, _eval as _ev1
    # 预检 RestSelf（レスト支払い）段：卡已横置/不在舞台则无法支付——必须在任何
    # PayStock 扣费之前返回，否则出现「横置时使用仍扣了费用」（THP/S130-064 集中）
    for _st0 in ab.cost:
        if getattr(_st0, "op", None) == "RestSelf" and (
                ci is None or ci.zone != "stage"
                or getattr(ci, "state", "") != "stand"):
            game.log(f"[能力] {ci.card.name} 已横置或不在舞台，无法支付【レスト】费用，效果不发动")
            return False
        # [JP348b] 「【スタンド】しているこのカードを…に置く」＝`SendSelf ['<zone>',
        #   'CardPosition stand']`（第 ⑯ 条 52 卡）：与上面的 RestSelf 同理，必须在任何
        #   PayStock 扣费之前拦下，否则横置时使用会先扣库存再失败。
        if getattr(_st0, "op", None) == "SendSelf":
            _cnd0 = _csf(list(getattr(_st0, "args", None) or []))
            if _cnd0 and (ci is None or not _ev1(ctx, _cnd0, that=ci)):
                game.log(f"[能力] {ci.card.name} 非站姿（或不在舞台），无法支付「竖置的此卡」费用，效果不发动")
                return False
    tokens: List[str] = []
    for st in ab.cost:
        if st.op == "PayStock":
            n = int(st.args[0]) if st.args else 1
            if len(player.stock) < n:
                game.log(f"[能力] {player.name} 费用不足（{len(player.stock)}/{n}），无法使用 {ci.card.name} 的能力")
                return False
            if n > 0 and getattr(controller, "is_human", False) and not controller.ask_yes_no(
                    ctx, (f"确认支付 {n} 费用使用 {ci.card.name} 的能力？"
                          + ((ab.text or "").strip() and "\n\n" + (ab.text or "").strip() or ""))):
                game.log(f"[能力] {player.name} 取消使用 {ci.card.name} 的能力")
                return False
            if not game.pay_stock(player, int(n)):
                return False
        else:
            # gather the non-stock cost tokens ('Discard 1 Any SendSelf BottomOfDeck')
            tokens.extend([st.op] + [str(a) for a in st.args])
    while tokens:
        tokens, ok = _pay_cost_segment(ctx, tokens)
        if not ok:
            game.log(f"[能力] {player.name} 无法支付 {ci.card.name} 的能力费用，效果不发动")
            return False
    ctx.cost_paid = True   # 费用已支付：「コストを払ったなら」门控据此放行
    game.log(f"[效果] {player.name} 使用 {ci.card.name} 的能力")
    if limited:
        game.use_ability(act_key)   # 显式限制：成功支付并发动才算一次使用
    execute(ctx, ab.body)
    # 现行官方规则：起能力使用本身不横置——仅当费用/效果文本含【レスト】（RestSelf）
    # 时该卡横置（费用段已执行）。旧规则“使用即レスト”已随官方改订废弃
    # （THP/S130-064 1效果无レスト费用：使用后保持站立）。
    refresh_continuous(player)
    _log_effect_done(game, ctx)
    # あなたが【起】を使った時：起能力使用完成后广播（费用已付、效果已结算）；
    # 场上己方 OnUseAnyAct 响应能力据此触发（每回合次数限制由触发机制处理）
    try:
        trigger_auto(game, player, "OnUseAnyAct")
        # 相手が【起】を使った時：把「对方使用了起能力」事件广播给对手玩家
        # （己方场上挂 OnOpponentUseAnyAct 的卡响应触发；DDD/S118-063 等）
        try:
            trigger_auto(game, game.other(player), "OnOpponentUseAnyAct")
        except Exception:
            pass
    except Exception:
        pass
    return True


def act_abilities_of(ci: CardInstance) -> List[Ability]:
    return [ab for ab in ci.card.abilities if ab.kind == "act"]


# ---------------------------------------------------------------------------
# event play
# ---------------------------------------------------------------------------

def _has_special_effect(player: PlayerState, name: str) -> bool:
    """True if any of the player's stage characters grants a named special effect."""
    for ci in player.all_stage_chars():
        for ab in ci.extra_abilities:
            if getattr(ab, "op", None) == "GainSpecialEffect" and name in ab.args:
                return True
    return False


def _card_has_special(ci: CardInstance, name: str) -> bool:
    """True if a single card instance carries a named GainSpecialEffect
    (e.g. このカードのバトル中、相手は『助太刀』を手札からプレイできない)."""
    return any(getattr(ab, "op", None) == "GainSpecialEffect" and name in (ab.args or [])
               for ab in getattr(ci, "extra_abilities", []) or [])


def _card_has_any_special(ci, names) -> bool:
    """单卡是否带 names 中任一 GainSpecialEffect 标记。"""
    return any(getattr(ab, "op", None) == "GainSpecialEffect"
               and any(n in (ab.args or []) for n in names)
               for ab in getattr(ci, "extra_abilities", []) or [])


# attacker（被反擊對象）側阻止標記：守方打助太刀前檢查攻擊者——含解析器复合名
# OpponentCannotUseEventsAndBackup（2026-09 补认；原名组仅 OpponentCantPlayBackup）
_ATT_BACKUP_BLOCK_MARKS = ("OpponentCantPlayBackup", "OpponentCantPlayEventAndBackup",
                           "OpponentCannotUseEventsAndBackup")




def _opp_blocks(game, player: PlayerState, marks) -> bool:
    """对方（player 的对手）场上任一卡带 marks 中的阻止标记（相手は…プレイできない）"""
    opp = game.other(player)
    for ci in opp.all_stage_chars():
        for ab in getattr(ci, "extra_abilities", []) or []:
            if getattr(ab, "op", None) == "GainSpecialEffect" \
                    and any(m in (ab.args or []) for m in marks):
                return True
    return False


def _any_blocks(game, player: PlayerState, marks) -> bool:
    """双方场上任一卡带 marks 中的全场阻止标记（すべてのプレイヤーは…できない）"""
    for pl in (player, game.other(player)):
        for ci in pl.all_stage_chars():
            for ab in getattr(ci, "extra_abilities", []) or []:
                if getattr(ab, "op", None) == "GainSpecialEffect" \
                        and any(m in (ab.args or []) for m in marks):
                    return True
    return False


def _global_lv_cant_stand_levels(game, p) -> set:
    """すべてのプレイヤーのレベルN以下のキャラすべてはスタンドフェイズにスタンドしない
    （RZ/S116-040 エミリア 記憶系：源卡可在思い出，故扫双方场上+思い出的
    extra_abilities 中的 GainSpecialEffect 标记）。返回生效中的 N 集合。"""
    ns = set()
    for pl in (p, game.other(p)):
        for ci in list(pl.all_stage_chars()) + list(pl.memory):
            for ab in getattr(ci, "extra_abilities", []) or []:
                if getattr(ab, "op", None) != "GainSpecialEffect":
                    continue
                for arg in (ab.args or []):
                    m = re.match(r"^AllLvLte(\d+)CantStand$", arg)
                    if m:
                        ns.add(int(m.group(1)))
    return ns


def _opp_lose_all_names_on(game, ci) -> bool:
    """RZ/S132-042 ライ 等：場上有带 GainSpecialEffect
    [OpponentLoseAllNames] 的卡（付予内层【永】【相手のすべての
    領域のキャラすべてはカード名をすべて失い、カード名を
    得ない】）且 ci 屬于該標記方的對手陣營→ ci 被剥名
    （名条件全部落空、也不可得新名）。"""
    if ci is None:
        return False
    base = getattr(ci, "card", None) or ci
    if not getattr(base, "is_character", False):
        return False
    for pl in (getattr(game, "players", None) or []):
        has = any(
            getattr(ab, "op", None) == "GainSpecialEffect"
            and "OpponentLoseAllNames" in (ab.args or [])
            for src in pl.all_stage_chars()
            for ab in getattr(src, "extra_abilities", []) or [])
        if has and getattr(ci, "owner", None) is game.other(pl):
            return True
    return False



# 阻止标记统一表（解析器产出的 GainSpecialEffect 名 → 阻止面）
# 2026-09 补认：OpponentCannotUseEventsAndBackup（39 张模板产物，含バトル中限定版
# 与普通版同产一名）与 OpponentCantPlayEventAndBackup 同义——事件+助太刀双封。
_BLOCK_EVENT_MARKS = ("OpponentCantPlayEvents", "OpponentCantPlayEventAndBackup",
                    "OpponentCannotUseEventsAndBackup")
_BLOCK_BACKUP_MARKS = ("OpponentCantPlayBackup", "OpponentCantPlayEventAndBackup",
                       "OpponentCannotUseEventsAndBackup")
# ⚠ `CannotUseEvents` / `CannotUseBackup` 是「**あなたは**…できない」＝只限持有者自己，
# 不得放进"全场"表（批 CSM-1：CSM/S96-040 的岸辺曾因此让**对方**也被禁）。
# 它们由各自的自分检查覆盖：backup_of / play_counter_event / 事件可行性函数 + UI/AI 侧。
_BLOCK_ALL_MARKS = ("AllPlayersCantPlayEventBackup", "CantPlayEventBackupInBattle")


# ---------------------------------------------------------------------------
# 助太刀（backup）能力解析：静态 card.backup 优先；场上 cont 的 HandAllGiveAbility
# （あなたの手札の《X》のキャラすべてに『助太刀…』を与える）动态授予兜底
# ---------------------------------------------------------------------------

def _bk_eval(game, player: PlayerState, bk):
    """[P8c] `card.backup` 的力量字段求值：int ⇒ 原样返回；
    `"X:CharsWithTrait*<N>:<特征>"` ⇒ 该玩家**舞台**上《特征》角色数 × N（助太刀Ｘ）。"""
    if not bk:
        return bk
    _p = bk[0] if isinstance(bk, (tuple, list)) else bk
    if isinstance(_p, int):
        return bk
    _s = str(_p)
    _pre = "X:CharsWithTrait*"
    if not _s.startswith(_pre):
        return (0,) + tuple(bk[1:])
    _num, _sep, _tr = _s[len(_pre):].partition(":")
    if not _sep or not _num.isdigit():
        return (0,) + tuple(bk[1:])
    _cnt = 0
    try:
        for _c in player.all_stage_chars():
            if _tr in (getattr(getattr(_c, "card", None), "traits", None) or []):
                _cnt += 1
    except Exception:
        _cnt = 0
    return (int(_num) * _cnt,) + tuple(bk[1:])


def backup_power(game, player: PlayerState, bk) -> int:
    """[P8c] 助太刀力量（int）。绕过引擎直接读 `card.backup` 的消费者（UI/画像）用这个。"""
    _e = _bk_eval(game, player, bk)
    try:
        return int(_e[0]) if _e else 0
    except Exception:
        return 0


def effective_backup(game, player: PlayerState, ci: CardInstance):
    """卡的反击助太刀能力 (power, min_level, cost) or None。
    静态 card.backup 优先；否则查场上的 HandAllGiveAbility 授出源（手牌《X》角色
    视作拥有该助太刀）。不检查玩家等级（由调用方比较 min_level）。"""
    if getattr(getattr(ci, "card", None), "backup", None) is not None:
        return _bk_eval(game, player, ci.card.backup)   # [P8c] 变量力量在此求值（12 张助太刀Ｘ）
    if not ci.is_character:
        return None
    # 手牌中自身 cont 的条件性助太刀自授（DDD/S129-042/043/046 等）：cont 树含
    # GrantSelfHandBackup 且沿途 If（手札にあり/カウンター卡/経験レベル合計）对自身
    # 求值通过 → 视作拥有该助太刀（walk 复用：src=ci、ci=自身）
    if getattr(ci, "zone", None) == "hand":
        for _ab in getattr(getattr(ci, "card", None), "abilities", None) or []:
            if getattr(_ab, "kind", None) != "cont":
                continue
            try:
                _g = _walk_hand_grant(game, player, ci, _ab, ci)
            except Exception:
                _g = None
            if _g is not None:
                return _bk_eval(game, player, _g)   # [P8c]
        return None
    for src in player.all_stage_chars():
        for ab in getattr(getattr(src, "card", None), "abilities", None) or []:
            if getattr(ab, "kind", None) != "cont":
                continue
            g = _walk_hand_grant(game, player, src, ab, ci)
            if g is not None:
                return g
    return None


def _walk_hand_grant(game, player: PlayerState, src: CardInstance, ab, ci: CardInstance):
    """递归走 cont 能力 body：HandAllGiveAbility 可达（沿途 If 条件对 source 求值
    通过）且 ci 是《X》角色 → 解析其助太刀文本为 (power, min_level, cost)。"""
    from .effects import EffectContext as _EC, _eval as _EV
    from .jp_effect import _parse_backup_seg
    ctx = _EC(game, player, src, None)

    def walk(st) -> Optional[tuple]:
        op = _normalize_op(getattr(st, "op", ""))    # 批 LANG-1
        if op == "If":
            cond = " ".join(st.args)
            if not _EV(ctx, cond, that=src):
                return None
            for ch in getattr(st, "children", None) or []:
                r = walk(ch)
                if r is not None:
                    return r
            return None
        if op == "GrantSelfHandBackup" and st.args:
            # 手札条件性助太刀自授（DDD/S129-042/043/046 等）：自身 cont 树中的授出节点
            try:
                return _parse_backup_seg(st.args[0])
            except Exception:
                return None
        if op == "HandAllGiveAbility" and st.args:
            trait = st.args[0]
            if trait.startswith("HasTrait "):
                trait = trait[len("HasTrait "):]
            if len(st.args) < 2 or not trait:
                return None
            norm_t = trait.replace(" ", "")
            ci_traits = list(getattr(ci, "traits", None) or [])
            if not any((t or "").replace(" ", "") == norm_t for t in ci_traits):
                return None
            try:
                return _parse_backup_seg(st.args[1])
            except Exception:
                return None
        return None

    for st in getattr(ab, "body", None) or []:
        r = walk(st)
        if r is not None:
            return r
    return None


def backup_of(game, player: PlayerState, ci: CardInstance):
    """反击可用的助太刀 (power, min_level, cost) or None：effective_backup + 等级检查。
    对方场上阻止标记（相手は『助太刀』を手札からプレイできない 等）或全场阻止时返回 None。"""
    # 自分版（あなたは『助太刀』を手札からプレイできない；CSM/S96-040 岸辺）
    if _has_special_effect(player, "CannotUseBackup"):
        return None
    if _opp_blocks(game, player, _BLOCK_BACKUP_MARKS) \
            or _any_blocks(game, player, _BLOCK_ALL_MARKS):
        return None
    b = effective_backup(game, player, ci)
    if b is None:
        return None
    if player.level_number < b[1]:
        return None
    return b


# ---------------------------------------------------------------------------
# カウンター事件（非助太刀的【カウンター】事件卡，如 NIK/S117-T11 瞳に映る光）
# ---------------------------------------------------------------------------

def counter_events_in_hand(player: PlayerState, controller=None) -> List[CardInstance]:
    """手牌中可打出的カウンター事件（含 kind=='counter' 能力 + 等级/颜色条件满足）。
    主阶段不可打出（只能反击时使用），故不在 play_event_ability 流程内。"""
    out = []
    for c in player.hand:
        if not c.card.is_event:
            continue
        if not any(ab.kind == "counter" for ab in getattr(c.card, "abilities", []) or []):
            continue
        if not player.can_play_card(c):
            continue
        out.append(c)
    return out


def _in_any_zone(ci: CardInstance) -> bool:
    """卡是否仍处于某个区域（用于事件回滚/进休息室的可靠判定）。"""
    p = ci.owner
    for lst in (p.hand, p.stock, p.waiting_room, p.clock,
                p.memory, p.level, p.climax_area, p.deck):
        if ci in lst:
            return True
    for _, c in p.stage.items():
        if c is ci:
            return True
    return False


def _counter_play_blocked(game: Game, player: PlayerState, hand_ci: CardInstance,
                          controller) -> bool:
    """カウンター事件的使用前置条件（「このカードは…なら、手札からプレイできない」）。
    条件不满足时无论主阶/反击都不能使用。返回 True 表示被阻止。"""
    from .effects import EffectContext, _eval
    for ab in getattr(hand_ci.card, "abilities", []) or []:
        pc = getattr(ab, "play_condition", None)
        if pc:
            # 「このカードは、<条件>なら、手札からプレイできない」：条件满足时阻止使用
            if _eval(EffectContext(game, player, None, controller), pc):
                return True
    return False


def play_counter_event(game: Game, player: PlayerState, hand_ci: CardInstance,
                       controller, attacker: Optional[CardInstance] = None,
                       defender: Optional[CardInstance] = None) -> bool:
    """反击时打出カウンター事件：付费 → 执行 counter 能力 → 进休息室。
    WS 规则：事件一旦宣言使用（付费后）必须解决效果，不提供取消回滚。
    カウンター事件主阶也可使用（规则 2.8.2.1）；此处为反击路径。
    attacker/defender：反击中的攻防双方（供 'バトル中のキャラ' 等目标引用）。"""
    from .effects import EffectContext, execute
    refresh = refresh_continuous   # 本模块顶层定义（abilities.py）
    if _counter_play_blocked(game, player, hand_ci, controller):
        game.log(f"[反击] {player.name} 不满足 {hand_ci.card.name} 的使用条件")
        return False
    # 自分版（あなたはイベントを手札からプレイできない；CSM/S96-040 岸辺）
    if _has_special_effect(player, "CannotUseEvents"):
        game.log(f"[反击] {player.name} 因自身场上的效果无法使用反击事件")
        return False
    if _opp_blocks(game, player, _BLOCK_EVENT_MARKS) \
            or _any_blocks(game, player, _BLOCK_ALL_MARKS):
        game.log(f"[反击] {player.name} 被对方场上的效果限制无法使用反击事件")
        return False
    if not player.can_play_card(hand_ci):
        return False
    eff_cost = game.effective_hand_cost(player, hand_ci)
    if eff_cost > 0 and getattr(controller, "is_human", False) \
            and not controller.ask_yes_no(
                EffectContext(game, player, hand_ci, controller),
                f"确认支付 {eff_cost} 费用使用反击事件 {hand_ci.card.name}？"):
        return False
    if not game.pay_stock(player, eff_cost):
        return False
    game._remove_from_zone(hand_ci)
    # 本回合打过事件记录（このターン中、あなたがイベントをプレイしているなら）
    _pe = getattr(game, "_played_event_this_turn", None)
    if _pe is None:
        _pe = {}
        game._played_event_this_turn = _pe
    _pe[id(player)] = True
    game._note_played(player, hand_ci)   # 本回合已打出卡名记录（PlayedThisTurnName）
    ctx = EffectContext(game, player, hand_ci, controller)
    ctx.trigger = "反击事件"
    ctx.cost_paid = True   # 反击事件成本已支付（若有）：「コストを払ったなら」门控放行
    ctx.extra_target = defender  # バトル中のキャラ（被攻击的己方角色）
    game.log(f"[反击] {player.name} 使用反击事件 {hand_ci.card.name}")
    for ab in getattr(hand_ci.card, "abilities", []) or []:
        if ab.kind == "counter":
            execute(ctx, ab.body)
            refresh(player)
            break
    # 效果未移动事件（如 T11 选项1 把事件送时钟）→ 进休息室
    if not _in_any_zone(hand_ci):
        hand_ci.zone = "waitingroom"
        player.waiting_room.append(hand_ci)
    # あなたがイベントをプレイした時（OnEventPlayed：己方舞台角色响应）
    try:
        trigger_auto(game, player, "OnEventPlayed", source=None, controller=controller)
    except Exception:
        pass
    _log_effect_done(game, ctx)
    return True


# ---------------------------------------------------------------------------
# 「动自己舞台角色」的效果识别（横置 / 离场）—— 两处消费者共用的唯一真源
# ---------------------------------------------------------------------------
#
# 为什么要抽出来（AI_EVALUATION.md §13.3 / §14.5）：
#   ① **攻击次序**：会让「自己前排角色横置/离场」的攻击者，次序不能早于它的效果目标。
#      那些目标就是「还没出手的前排同伴」——先让别人打完，效果才有安全的选人空间。
#      反例（用户原话）：「有会使自己前排角色离场或横置效果的攻击角色，攻击顺序不能
#      早于效果目标的攻击顺序」。
#   ② **成本/效果选人方向**：这类效果要挑「最不重要的人」，与「给自己角色加 buff」
#      的选人方向正好相反，不能共用一套打分。

# 次序约束的判据一：直接作用于「自己其他舞台角色」的自伤算子（费用段或效果段）。
# `RestOtherStanding`：jp 文本翻译把「他のあなたの【スタンド】している…を【レスト】」折叠成的算子。
STAGE_SELF_HARM_OPS = (
    "RestOtherStanding", "RestOtherStandingTraitAndSelf", "RestOtherAndSelf",
    "RestNamedAndSelf", "RestOtherStandingTrait",
    "SendStageChar", "SendStageCharToStock", "SendAllStageChars",
    "SendStageStandingNamedToMemory", "SendStageStandingTraitCharToWR",
    "SendStageOtherToHandTrait", "SendStageCharToMemory",
)

# 只动**自己**的算子：不占别人的攻击次数，因此与次序约束无关（TAL/S126-031 的
# `SendSelf Memory`＝这张卡攻击结束后自己去回忆区，曾被误判成自伤）。
# 但成本/效果选人（§13.3）仍需要它，所以单独留一份。
STAGE_SELF_ONLY_OPS = (
    "SendSelf", "SendStandingSelf", "SendStandingSelfToMemory", "RestSelf", "Rest",
    "SendFromWRBottomAndRestSelf",
)

# `MoveCard <zone>` 里属于「离开舞台」的落点（Deck 顶/底、Stock、休息室、回忆区、手牌）。
_STAGE_HARM_ZONES = ("Stock", "WaitingRoom", "Memory", "BottomDeck", "Hand", "Clock")


def iter_steps(steps, depth: int = 0):
    """深度优先展开效果步骤树（`Ability.cost` / `Ability.body` 通用）。"""
    if depth > 10:
        return
    for st in steps or []:
        if getattr(st, "op", None):
            yield st
        for child in iter_steps(getattr(st, "children", None), depth + 1):
            yield child


def ability_hurts_own_stage(ab) -> bool:
    """这条能力会不会「横置 / 移走自己的舞台角色」。

    两条判据（命中任一即真）：
      1. 直接算子：费用段的 `RestOtherStanding`（横置其他站立角色）、
         `SendStageCharToStock`（送费用区）等；
      2. **「选自己的舞台角色」+「把它移出舞台 / 横置」的组合**——CSM/S96-067
         （`Why so Delicate? Power`：攻击时可以选自己另一个角色送费用区）就是这一型，
         解析产物是 `TargetLocation Stage` + `NarrowTargets Other` +
         `ChooseCharacterFromTargets_Optional` + `MoveCard Stock`。
         只看算子名会漏掉它（`MoveCard` 本身是中性的，检索/堆墓也用它），
         所以必须要求同一条能力里同时出现「自己的舞台角色选择器」。
    """
    steps = list(iter_steps(getattr(ab, "cost", None))) \
        + list(iter_steps(getattr(ab, "body", None)))
    for st in steps:
        op = str(getattr(st, "op", ""))
        # 直接算子可能是独立步骤（`SendSelf Hand`），也可能被包在 `PayCost` / `Question`
        # 的**参数**里 —— jp 产物把「他のあなたの舞台の《ウマ娘》のキャラを1枚手札に戻し」
        # 解析成 `PayCost SendStageOtherToHandTrait HasTrait ウマ娘 …`（UMA/W119-090）。
        # 只查 step.op 会漏掉这一类，正好把真命中全漏光。
        for tok in [op] + [str(x) for x in (getattr(st, "args", None) or [])]:
            if tok in STAGE_SELF_HARM_OPS:
                return True
    # 文档顺序：先「选自己的舞台角色」，再把选中的东西移出舞台 / 横置。
    picks = [i for i, st in enumerate(steps)
             if str(getattr(st, "op", "")).startswith("ChooseCharacter")]
    if not picks:
        return False
    # 「选自己的舞台角色」有两种解析形态，必须都认：
    #   A. `TargetLocation ["Stage"]` —— docstring 记的形态（**csm 池**是它）
    #   B. `TargetCharacters` + `NarrowTargets <自家限定>` —— **jp 池**的产物
    #      （CSM/S96-067 `繊細じゃのお～ パワー` 在 jp 池解析成
    #        TargetCharacters → NarrowTargets Other → ChooseCharacterFromTargets
    #        → MoveCard Stock）。只认 A 时 jp 池下它被**漏判** ⇒ AI 让它第一个攻击
    #      ⇒ 它的 OnAttack 把还没横置的同伴送进费用区 ⇒ 白少一次攻击。
    _stage_sel = False
    for _st in steps:
        if str(getattr(_st, "op", "")) == "TargetLocation" \
                and any(str(x) == "Stage" for x in (getattr(_st, "args", None) or [])):
            _stage_sel = True
            break
    if not _stage_sel:
        _has_tc = any(str(getattr(_st, "op", "")) == "TargetCharacters" for _st in steps)
        _self_narrow = any(
            str(getattr(_st, "op", "")) == "NarrowTargets"
            and any(str(x) in ("Other", "Self", "YourStage", "OwnStage")
                    for x in (getattr(_st, "args", None) or []))
            for _st in steps)
        _stage_sel = bool(_has_tc and _self_narrow)
    if not _stage_sel:
        return False
    # 同一条能力里若点名了对手角色，选人段落的归属不明确 —— 不算。宁可漏判，也不要让
    # 「给对手角色 -2000」（THP/S130-013）这类效果把次序约束误挂到自家头上。
    if any(str(getattr(st, "op", "")).startswith("TargetOpponent") for st in steps):
        return False
    for st in steps[max(picks) + 1:]:
        op = str(getattr(st, "op", ""))
        args = [str(x) for x in (getattr(st, "args", None) or [])]
        if op.startswith("Rest"):
            return True
        if op in ("MoveCard", "MoveCards") and args and args[0] in _STAGE_HARM_ZONES:
            return True
    return False


def has_attack_self_harm(ci) -> bool:
    """这张卡**攻击时**会不会自伤自己的舞台角色（含被授予的 OnAttack 能力）。"""
    for ab in _all_abilities(ci):
        trig = getattr(ab, "trigger", "") or ""
        if "OnAttack" not in trig:
            continue
        if ability_hurts_own_stage(ab):
            return True
    return False


def event_play_block_reason(game: Game, player: PlayerState, hand_ci: CardInstance,
                            controller=None) -> str:
    """事件打不出来的原因（"" = 可以打）。`hand_ci=None` 只查**玩家级**限制。

    为什么抽成唯一真源：AI（`ai.py` 的 `_pre_search_action` / `_resource_event` /
    `_pick_main_action` 分支 4）原来只查 `player.can_play_card`（等级/颜色/费用），
    下面这些**引擎侧**前置检查它一个都不知道，于是反复提议打不了的事件；而
    `do_main_phase` 拿到 False 就 `break` —— 整回合剩下的出人机会一起丢。

    探针实测（`tools/probe_main_trace.py`，300 局 ai vs ai，jp 卡池）：
    `play_event_ability` 被拒 536 次，其中 123 个回合因此「前排一个人都没出」
    （占零输出回合的 85.5%）。最大来源是自己场上的「公安対魔特異4課隊長 岸辺」
    授予的 `CannotUseEvents`（0 费 6000 力的代价就是不能从手牌使用事件/助太刀）。
    """
    if _has_special_effect(player, "CannotUseEvents"):
        return "self_restricted"
    # 对方场上阻止标记（相手はイベント/イベント+助太刀を手札からプレイできない）或全场阻止
    if _opp_blocks(game, player, _BLOCK_EVENT_MARKS) \
            or _any_blocks(game, player, _BLOCK_ALL_MARKS):
        return "opp_blocked"
    if "BlockOpponentEvents" in getattr(game, "block_opp", set()) \
            and player is not game.turn_player:
        return "turn_blocked"
    if hand_ci is None:
        return ""
    # 费用（用 effective_hand_cost，减费效果算在内）：`can_play_card` **不含**费用检查，
    # 付不起时引擎在 `pay_stock` 处静默 return False。探针实测：`_pre_search_action`
    # 的事件分支原来漏了这条，残余的 176 次被拒全部来自这里。
    try:
        _cost = int(game.effective_hand_cost(player, hand_ci))
    except Exception:
        _cost = int(getattr(hand_ci.card, "cost", 0) or 0)
    if len(player.stock) < _cost:
        return "cost"
    # カウンター事件：主阶默认也可使用（规则 2.8.2.1）；前置条件（プレイ条件）不满足时阻止
    if _counter_play_blocked(game, player, hand_ci, controller):
        return "condition"
    if not player.can_play_card(hand_ci):
        return "cannot_play"
    # 'Requirement' conditions gate the event (e.g. 丹德莱: usable only when a
    # 人形 character is on stage)
    if hand_ci.card.requirement:
        from .effects import _eval
        ctx0 = EffectContext(game, player, None, controller)
        req = hand_ci.card.requirement
        if isinstance(req, (list, tuple)):
            req = " ".join(req)
        if not _eval(ctx0, req):
            return "requirement"
    return ""


# 被拒时的日志措辞（`%s` 处填卡名）。`cannot_play` 原本不打日志，故不在此表内。
_EVENT_BLOCK_MSG = {
    "self_restricted": "因场上的限制效果无法使用事件",
    "opp_blocked": "被对方场上的效果限制无法使用事件",
    "turn_blocked": "本回合被限制无法使用事件",
    "condition": "不满足 %s 的使用条件",
    "requirement": "不满足 %s 的使用条件",
}


def play_event_ability(game: Game, player: PlayerState, hand_ci: CardInstance, controller) -> bool:
    """Play an event card from hand. Returns True if played."""
    _blk = event_play_block_reason(game, player, hand_ci, controller)
    if _blk:
        _tpl = _EVENT_BLOCK_MSG.get(_blk)
        if _tpl:
            game.log(f"[事件] {player.name} "
                     + (_tpl % hand_ci.card.name if "%s" in _tpl else _tpl))
        return False
    # 使用确认（人类）：有费用询问"是否支付费用使用"，无费用询问"是否使用"；
    # 确认后进行后续处理（付费 → 执行效果 → 进休息室）
    if getattr(controller, "is_human", False):
        eff_cost = game.effective_hand_cost(player, hand_ci)
        prompt = (f"确认支付 {eff_cost} 费用使用事件 {hand_ci.card.name}？"
                  if eff_cost > 0
                  else f"确认使用事件 {hand_ci.card.name}？")
        if not controller.ask_yes_no(EffectContext(game, player, None, controller), prompt):
            game.log(f"[事件] {player.name} 取消使用 {hand_ci.card.name}")
            return False
    if not game.pay_stock(player, game.effective_hand_cost(player, hand_ci)):
        return False
    game._remove_from_zone(hand_ci)
    # 本回合打过事件记录（このターン中、あなたがイベントをプレイしているなら）
    _pe = getattr(game, "_played_event_this_turn", None)
    if _pe is None:
        _pe = {}
        game._played_event_this_turn = _pe
    _pe[id(player)] = True
    game._note_played(player, hand_ci)   # 本回合已打出卡名记录（PlayedThisTurnName）
    # source = the event card itself so effects like TargetSelf / MoveCard Memory work
    ctx = EffectContext(game, player, hand_ci, controller)
    ctx.trigger = "事件效果"   # 弹窗标题显示触发来源/原因
    ctx.cost_paid = True       # 事件成本已支付：「コストを払ったなら」门控放行
    game.log(f"[事件] {player.name} 使用事件 {hand_ci.card.name}")
    # event abilities: 'effect'（普通事件）或 'counter'（カウンター事件，主阶可用）
    for ab in hand_ci.card.abilities:
        if ab.kind in ("effect", "counter"):
            execute(ctx, ab.body)
            refresh_continuous(player)
    _log_effect_done(game, ctx)
    # the effect itself may have moved the event card (e.g. to memory);
    # only send it to the waiting room if it wasn't relocated
    if not _in_any_zone(hand_ci) and getattr(hand_ci, "zone", None) != "marker":
        # [JP253] 效果把事件卡变成**某角色的标记**时（MAR/SE40-P01「このカードをそのキャラの下に
        #   マーカーとして裏向きに置く」）zone 已是 "marker" 且不在任何玩家区 ⇒ 不能改写成休息室
        #   （否则标记数组里留着它、zone 却是 waitingroom，状态自相矛盾）。
        hand_ci.zone = "waitingroom"
        player.waiting_room.append(hand_ci)
        player.waiting_room.append(hand_ci)
    # あなたがイベントをプレイした時（OnEventPlayed：己方舞台角色响应）
    try:
        trigger_auto(game, player, "OnEventPlayed", source=None, controller=controller)
    except Exception:
        pass
    return True
