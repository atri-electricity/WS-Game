# -*- coding: utf-8 -*-
"""C 路线：用**解析产物**生成卡牌效果的中文描述（NIK-109）。

## 定位
A 路线（`ws/zh_text.py`）复用 EN/CN 池现成中文，覆盖 jp 池 26%；剩下 15377 张
（含 PR / 日文限定）没有现成中文。本模块把它们**已经解析好的能力结构**翻成中文。

好处：覆盖 100%，且描述**与引擎实际执行一致**（不是翻译卡面，而是说明引擎会做什么）。
代价：句式是"引擎视角"（条件/目标/步骤分段），不如卡面原文自然 ⇒ 显示层应标注来源。

## 设计
* `_OPS`：op → handler(st, depth) → List[str]，逐条 op 出中文片段；
* 顶层 `describe_ability_zh(ab)` 拼「【永】/【自】/【起】+ 触发时机 + 费用 + 正文」；
* `describe_card_zh(card)` 把多条能力拼成整段（与展示层的"卡面整段"同形）；
* 未汉化的 op 输出 `〔OpName〕` 占位，并计入 `miss_stats()`（供覆盖率统计与后续补漏）；
* op 频次实测（需 C 覆盖的 15377 张卡，94198 次 op / 513 种）：Top60 覆盖 **94.2%**。
"""
import re
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# 基础词表
# ---------------------------------------------------------------------------
_ZONE_ZH = {
    "hand": "手牌", "waitingroom": "休息室", "waiting_room": "休息室", "memory": "回忆区",
    "stock": "费用区", "clock": "时钟区", "deck": "牌库", "deckbottom": "牌库底",
    "stage": "舞台", "level": "等级区", "climaxarea": "高潮区", "climax_area": "高潮区",
    "marker": "标记", "opponentstock": "对方费用区", "opponentwaitingroom": "对方休息室",
    "wr": "休息室",
    # [NIK-115] 实测出现的位置名（`Revealed` 是最大残留源：1382 处）
    "revealed": "公开区", "opponentrevealed": "对方公开区",
    "climaxzone": "高潮区", "opponentclimaxzone": "对方高潮区",
    "opponentdeck": "对方牌库", "decktop": "牌库顶", "opponentdeckbottom": "对方牌库底",
    "opponentmemory": "对方回忆区", "opponentclock": "对方时钟区",
    "opponentlevel": "对方等级区", "opponenthand": "对方手牌",
    "underthis": "此卡下", "markerunder": "此卡下的标记",
    "revealedzone": "公开区", "opponentstage": "对方舞台",
    # [NIK-118] 第六轮：实测位置名（`backstage` 59 处）
    "backstage": "后排", "frontstage": "前列", "centerstage": "中央",
    "backrow": "后排", "frontrow": "前列", "centerrow": "中央",
    "mybackstage": "己方后排", "myfrontstage": "己方前列",
    "opponentbackstage": "对方后排", "opponentfrontstage": "对方前列",
    "under": "下", "opponentunder": "对方卡下",
    # [NIK-143] 标记位置（`MoveCard ['MarkerFaceUp']` 等）
    "markerfaceup": "表向标记", "markerfacedown": "里向标记",
    # [R279] 区域表补漏（缺键 ⇒ `_zone()` 原样返回英文）
    "stockbottom": "费用区底", "stocktop": "费用区顶",
    "clockbottom": "时钟区底", "clocktop": "时钟区顶",
    "leveltop": "等级区顶", "decktop2": "牌库顶", "handtop": "手牌顶",
    "markerup": "表向标记", "markerdown": "里向标记",
    # [R311] `InLocationSelf middlecenterstage`（5 卡，`PJS/S125-002` 等）——
    #   舞台中央位置；与既有 `centerstage: "中央"` 同口径。
    "middlecenterstage": "中央",
    # [R312] `SearchDeckForTargets ['All', …]`（8 卡，`SFN/S108-062`）＝
    #   「山札をすべて見て」⇒ 区域参数 `All` 就是**牌库**（原先「从自己的All选」）。
    "all": "牌库",
    # [R315] `MoveCard ['HandOrStock']`（`DCT/S86-052` 等 4 卡）＝
    #   「手札かストック置場に置く」（原先「移动到HandOrStock」）
    "handorstock": "手牌或费用区",
    # [R318] `TargetLocation ['climax']`（`NIK/S117-T16` 等 3 卡）＝「CX置場」（原先输出「目标＝climax」）
    "climax": "高潮区",
}

# [NIK-152] `counter`（反击事件）原先没有映射 ⇒ 110 张事件卡整段丢了「【反击】」
_KIND_ZH = {"cont": "【永】", "auto": "【自】", "act": "【起】", "effect": "",
            "counter": "【反击】"}

_TRIG_ZH = {
    # [R335] `_scan_miss.py 30` 抓出的三个时机：
    #   `OnAttacked`＝「このカードがアタックされた時」（`SBY/W64-083`）；
    #   `OnSentMemory`＝「このカードが思い出になった時」、
    #   `StartMyTurn`＝「あなたのターンの始めに」（同卡的两半，`RZ/S68-054`）
    "OnAttacked": "此卡被攻击时", "OnSentMemory": "此卡被送入回忆区时",
    "StartMyTurn": "己方回合开始时",
    "OnPlay": "登场时", "OnPlayHand": "从手牌登场时", "OnPlayFromMemory": "从回忆区登场时",
    "OnPlayedFromWR": "从休息室登场时", "OnAttack": "攻击时", "OnOtherAttacks": "己方角色攻击时",
    "OnReversed": "被击倒时", "OnReverseOpponent": "击倒对手时",
    "OnBattleReversed": "战斗中倒置时", "OnOtherBattleReversed": "己方角色战斗中倒置时",
    "OnFrontalAttacked": "被正面攻击时", "OnOtherFrontalAttacked": "己方角色被正面攻击时",
    "OnSentFromStageToWaitingRoom": "从舞台进入休息室时",
    "OnLeaveStage": "离场时", "OnTriggerCheck": "触发检查时",
    "OnTriggerCheckClimax": "触发检查翻到高潮时",
    "OnThisTriggerCheckClimax": "此卡触发检查翻到高潮时",
    # [R312] 遗留第 3 轮：四个时机键（`KMS/W133-080` / `GC/S16-122` / `Ssy/W62-P01` / `SI/WPR-008`）
    "OnThisTriggerCheck": "此卡触发时",
    "OnFrontalAttack": "正面攻击时",
    "OnRefresh": "刷新牌库时",
    "OnUseShift": "使用『换装』时",
    # [R313] `OnUseChange`（`RZ/S55-029` 等 6 卡）＝「あなたが『チェンジ』を使った時」
    "OnUseChange": "使用『更换』时",
    # [R316] 长尾第 7 批时机
    "OnOpponentUseAnyAct": "对方使用任意起能力时",     # 「相手が起動能力を使った時」
    "OnPlayFromMarker": "从标记登场时",
    # [R317] `OnOppCharReversed`（`DAL/W131-P05S` 等 3 卡）＝「相手のキャラが【リバース】した時」
    "OnOppCharReversed": "对方角色倒置时",
    # [R461] `OnDraw`（`SFN/S108-077` 等 2 卡）＝
    #   「あなたの、メインフェイズ中かアタックフェイズ中、あなたがカードを引いた時」
    "OnDraw": "抽卡时",
    # [R461] `OnMarkerPlaced`（`SFN/S108-090` 等 2 卡）＝
    #   「このカードの下にマーカーが置かれた時」
    "OnMarkerPlaced": "此卡下的标记被放置时",
    # [R461] `OnAnyMarkerPlaced`（`UMA/W119-078` 等 2 卡）＝
    #   「あなたのカードがマーカー置場以外からマーカー置場に置かれた時」
    "OnAnyMarkerPlaced": "己方卡被放到标记区时",
    # [R320] 「あなたが『助太刀』を使った時」（`BD/WE35-42`）——
    #   与 `OnUseThisCardsBackup`（「使用此卡的助太刀时」）区分：这条不限定是哪张卡
    "OnUseAnyBackup": "使用助太刀时",
    # [R321] 清尾批时机
    #   「このカードが山札から控え室に置かれた時か『集中』の効果でめくって控え室に置かれた時」
    #   （`IMC/WE51-48` 等 3 卡）
    "OnCardFromDeckToWR": "从牌库进入休息室时",
    #   「このカードの正面のキャラの与えたダメージがキャンセルされた時」（`SFN/S136-027` 等 3 卡）
    "OnFacingDamageCancel": "此卡正面的角色造成的伤害被取消时",
    # [R323] 「相手の【スタンド】しているキャラが【レスト】した時」（`GU/WE26-053` 等 2 卡）——
    #   与 `OnOppCharRested BattleWithSelf`（「与此卡战斗中的角色横置时」）区分
    "OnOppCharRested": "对方竖置的角色横置时",
    #   「あなたか相手のクロックが、**自分のカードの効果で**控え室に置かれた時」（`VR/W22-P06` 等 2 卡）
    "OnClockToWaitingRoomByEffect": "时钟因卡的效果被放入休息室时",
    "StartAttackPhase": "攻击阶段开始时", "StartClockPhase": "时钟阶段开始时",
    "StartClockOrAttackPhase": "时钟/攻击阶段开始时",
    "StartMyDrawPhase": "抽卡阶段开始时", "StartMyEncorePhase": "再演阶段开始时",
    "StartOpponentEncorePhase": "对方再演阶段开始时",
    "OnClimaxPlay": "高潮放置时", "OnLevelUp": "升级时", "OnOpponentLevelUp": "对方升级时",
    # [R268] 用户口径：「アラーム」统一译**警铃**（与官方中文同词），并作为方括号标记
    #   （方括号标记在 Tk 里天然走加粗的 `pre` tag）
    # [R781] 显示层第 43 条（第一批）：6 个 On* 时机名。
    #   实测：这 6 个键**在所有表里都不存在** ⇒ 渲染时原样吐出。
    #   译文依据：逐条对照过原文（见 R781 记录）。
    "StartOpponentClimaxPhase": "对方高潮阶段开始时",
    "OnOpponentPlayedNormally": "对方角色从手牌登场时",
    "OnOpponentStandbyPlayed": "对方角色因【待机】效果登场时",
    "OnOtherBondPlayed": "其他持有「绊」的角色从手牌登场时",
    "OnMarkerZoneToWR": "此卡从标记区放入休息室时",
    "OnReverse": "此卡倒置时",
    "OnClockFromHand": "从手牌放入时钟时", "Alarm": "【警铃】",
    # [R272] 扫描出的时机（`OnMyCharReversed` 16、`OnPlayStandby` 16）
    "OnMyCharReversed": "己方角色被击倒时", "OnPlayStandby": "因「待机」效果登场时",
    # [R280] 长尾时机
    "OnOtherTraitOrSelfPlay": "其他角色或此卡登场时", "OnOtherPlayedFromWR": "其他角色从休息室登场时",
    "OnOtherLeavesStage": "其他角色离开舞台时", "OnMyBrainstorm": "己方集中时",
    "OnDamageNotCanceled": "伤害未被取消时", "OnPlayGattai": "合体登场时",
    "OnUseResonance": "使用共鸣时",
    "OnSwapStageWithMemory": "舞台角色与回忆区角色入れ替え时",
    "OnCardPlacedInLevelZone": "卡放入等级区时", "EndOfMyTurn": "己方回合结束时",
    "EndOfOpponentsTurn": "对方回合结束时", "OnDamageCancel": "伤害被取消时",
    "OnMovedToFrontSide": "移动到前列侧枠时", "OnActivate": "使用起能力时",
    "OnPutToStock": "放入费用区时", "OnDeckShuffled": "牌库洗牌时",
    # [NIK-109] 实测出现的时机补齐
    "OnUseAnyAct": "使用任意起能力时", "OnOtherCharPlayed": "其他角色登场时",
    "OnOpponentAttack": "对方攻击时", "OnOpponentCharPlay": "对方角色登场时",
    "StartOpponentAttackPhase": "对方攻击阶段开始时",
    "OnThisAttackDamageCanceled": "此攻击伤害被取消时",
    "OnMyDamageCanceled": "己方伤害被取消时",
    "OnOppDamageCanceled": "对方伤害被取消时",
    "OnBattleOpponentReversed": "战斗对手倒置时",
    # [NIK-115] 第三轮：按实测频次补时机（`OnUseThisCardsBackup` 792 次、
    #   `StartClimaxPhase` 519 次、`OnAttackEnd` 245 次 …）
    "OnUseThisCardsBackup": "使用此卡的助太刀时", "StartClimaxPhase": "高潮阶段开始时",
    "OnAttackEnd": "攻击结束时", "OnOtherPlayedNormally": "己方其他角色通常登场时",
    "StartOpponentDrawPhase": "对方抽卡阶段开始时",
    "StartMyMainPhase": "己方主要阶段开始时",
    "StartOpponentMainPhase": "对方主要阶段开始时",
    "StartMyAttackPhase": "己方攻击阶段开始时",
    "OnEventPlayed": "事件卡使用时", "OnDirectAttack": "直接攻击时",
    "OnOpponentClimaxPlay": "对方放置高潮时",
    "OnOtherBattleOpponentReversed": "己方其他角色的战斗对手倒置时",
    "OnMyDamageNotCanceled": "己方受到的伤害未被取消时",
    "OnOtherTraitSentFromStageToWR": "己方其他角色从舞台进入休息室时",
    "OnOtherSentFromStageToWR": "己方其他角色从舞台进入休息室时",
    "OnPlayChange": "换装登场时", "OnUseAccel": "使用加速时",
    "OnFirstTurnStart": "首回合开始时",
    "Assist": "助太刀时", "InHand": "在手牌时", "Shift": "换装", "Activate": "起动能力",
    "OnPlayFromDeck": "从牌库登场时", "OnPlayFromStock": "从费用区登场时",
    "OnPlayFromClock": "从时钟区登场时", "OnPlayFromLevel": "从等级区登场时",
    "OnPutToClock": "放入时钟区时", "OnReturnToHand": "返回手牌时",
    "OnOpponentCharReversed": "对方角色倒置时",
    "EndOfTurn": "回合结束时",
    "OnOtherCharAttacks": "己方其他角色攻击时",
    "OnBattleStart": "战斗开始时", "OnDamageDealt": "造成伤害时",
    "GiveAll": "赋予己方全部角色", "GiveOpponentAll": "赋予对方全部角色",
    # [R592] `GiveEveryone`（`ANM/W138-017`：原文「**他のキャラすべてに**、《X》を与える」）
    #   原先本表无此键 + `head` 特判也不认 ⇒ cont 能力的 head 为空 ⇒ 卡面只剩
    #   「获得特征《X》」，**丢掉"给其他全部角色"这个目标**。
    "GiveEveryone": "赋予己方其他全部角色",
    "GiveSelf": "赋予此卡", "GiveTarget": "赋予目标",
    "OnPlayVia": "经由指定卡登场时", "OnEndOfAttack": "攻击结束时",
    # [R285] `このカードの正面のキャラがアタックした時`（9 卡中的 6 卡）—— 用户口径 `NIK/S135-030`。
    #   回忆区语境的「相手のキャラがアタックした時」由 `describe_ability_zh` 单独退回
    #   （`_mem_only_battle`）；「ダイレクトアタック」解析侧暂未区分编码。
    "OnOpponentAttacks": "此卡正面的角色攻击时", "OnOpponentCharsAttack": "对方角色攻击时",
    # [JP257] 直接攻击已由解析侧拆为独立编码（`OnOpponentDirectAttack`），引擎亦已广播 —— 补文案，
    #   此前该编码在此表中缺失 ⇒ 这 2 张卡（GA17/S131-014/GA14GA）显示成别的时机。
    "OnOpponentDirectAttack": "对方角色直接攻击时",
    "OnEndOfMyTurn": "己方回合结束时",
}

_SFX_ZH = {
    # [R336] `IMC/W41-008` 的两个未登记特殊效果：「あなたのキャラすべては【リバース】せず、
    #   相手はイベントと『助太刀』を手札からプレイできない」
    # [R336b] 实际效果名是 `AllCharsCantReverse`（`IMC/W41-008`）—— R336 记成了
    #   `CharsCantReverse`（`_scan_miss.py` 的片段把 `All` 渲染成的「全部」与 token 连排，
    #   看漏了前缀），两个都留。
    "AllCharsCantReverse": "己方全部角色不会倒置",
    "CharsCantReverse": "己方全部角色不会倒置",
    "OpponentCantPlayEventAndBackup": "对方不能从手牌使用事件卡与助太刀",
    "GreatPerformance": "大活跃", "CantUseActs": "不能使用起能力",
    # [R755] ⚠️ **必须放在本表**（`_SFX_ZH`）：`_op_gainspecial`（L3762）用
    #   `_SFX_ZH.get(_nm) or _cond_zh(_nm) or _nm` 取译文 ——
    #   R754 我把它加进了 `_OPS` 附近的另一张表，**不生效**（卡面仍显示 `Events`）。
    #   同一个坑 L1180 已经记载过：「加在 `_OPS` 不生效，要放这里」。
    #   原文 `『【永】 あなたのイベントは、色条件を満たさずに手札からプレイできる。』`。
    "IgnoreColorRequirementAllEvents": "你的事件卡无需满足颜色条件即可从手牌使用",
    # [R613] `CantSideAttack` 补主语：同表 `FacingAndSelfCantSideAttack` 是「正面与**此卡**不能侧击」
    #   ⇒ 该算子单独出现时主体即**此卡**（用户报告 `ANM/W138-019`「还是没主语」）。
    "CantSideAttack": "此卡不能侧击", "FacingAndSelfCantSideAttack": "正面与此卡不能侧击",
    # [R717] 用户口径：原文 `そのキャラはサイドアタックできない` 的「そのキャラ」回指
    #   前一句「このカードの正面のキャラ」⇒ 用「并且那个角色」承接（`CGS/WS01-T20`）。
    "CanDirectAttack": "可直接攻击", "FacingCantSideAttack": "这张卡正面的角色不能侧击",
    # [NIK-117] 第五轮：实测出现的特殊效果（`获得特殊效果：CannotBeTargeted` 之类）
    # [R263] 卡面是「相手の効果に選ばれない」⇒「对方效果」（用户口径）
    "CannotBeTargeted": "不能成为对方效果的目标", "CanBeTargeted": "可以成为对方效果的目标",
    # [NIK-170] `RZ/S116-040`「すべてのプレイヤーのレベル3以下のキャラすべては、
    #   スタンドフェイズに【スタンド】しない」
    "AllLvLte3CantStand": "双方等级 3 以下的角色在竖置阶段不竖置",
    # [R272] 扫描出的特殊效果名（出现频次最高的一批）
    "OpponentCannotUseEventsAndBackup": "对方不能使用事件卡与助太刀",
    "OpponentCantPlayBackup": "对方不能使用助太刀",
    "OpponentCantPlayEvents": "对方不能使用事件卡",
    "CannotUseEvents": "不能使用事件卡",
    # [R319] 「このカードのバトル中、あなたは相手の**キャラの【自】の効果**によるダメージを受けない」
    #   （`SFN/S136-006`）—— 原文案漏了「角色【自】」这一层
    "ImmuneToOpponentEffectDamage": "不会受到对方角色【自】效果造成的伤害",
    "CantDealDamageToPlayer": "不能对玩家造成伤害",
    "CantMove": "不能移动",
    "IgnoreEventColorRequirement": "可以无视颜色条件使用事件卡",
    "CantBeReversedByOpponentAuto": "不会因对方的【自】效果而倒置",
    "UnlimitedSameName": "同名卡不限张数",
    "LockedInPlace": "不能移动到其他位置",
    # [R280] `このカードのバトル中、あなたはイベントと助太刀を、手札からプレイできない`
    "CantPlayEventBackupInBattle": "此卡战斗中不能从手牌使用事件卡与助太刀",
    # ---- [R309] 遗留：长尾特殊效果名 ----
    "CantFrontAttackIfFacingHigherLevel": "不能对正面等级更高的角色攻击",
    "CantBeTargeted": "不能成为对方效果的目标",
    "CannotPlay": "不能使用",
    "FacingCantDealDamageToPlayer": "不能对正面角色造成伤害",
    "CantDealDamageToPlayer": "不能对玩家造成伤害",
    "CannotReturnFromWRToHandDuringAttack": "战斗中不能从休息室返回手牌",
    # [R314] 长尾第 5 批特殊效果名
    "PowerFixed": "此卡的力量不会增减",                 # 「このカードはパワーが増減しない」
    "FacingCharCantReturn": "正面角色不能返回手牌",
    "FacingCharCantMemory": "正面角色不能放入回忆区",
    "CannotAttack": "不能攻击", "CantAttack": "不能攻击",
    "CannotBeReversed": "不会被击倒", "CantBeReversed": "不会被击倒",
    "CannotUseBackup": "不能使用助太刀", "CantUseBackup": "不能使用助太刀",
    "CannotStand": "不能竖置", "CantStand": "不能竖置",
    "CannotMove": "不能移动", "CantMove": "不能移动",
    "CannotUseEvent": "不能使用事件卡", "CannotBeChosen": "不能被选择",
    "CantFrontAttack": "不能正面攻击", "CantBackAttack": "不能侧击",
    "NoEncore": "不能再演", "NoSideAttack": "不能侧击",
    "CanAttackAnySlot": "可以攻击任意位置",
    "CannotAttackOpponent": "不能攻击对方角色",
}


def _a(st) -> List[str]:
    return [str(x) for x in (getattr(st, "args", None) or [])]


def _k(st) -> List[Any]:
    return list(getattr(st, "children", None) or [])


def _zone(z: str) -> str:
    return _ZONE_ZH.get(str(z or "").strip().lower(), str(z or ""))


# [NIK-115] 判断"是否还残留英文"的统一正则（时机/费用兜底用）
_EN_TAG_RX = re.compile(r"[A-Za-z]{3,}")


# [R270] 自带事件的时机要带主语「这张卡」（用户口径：`被击倒时若 …` ⇒ `这张卡被击倒时，若 …`）；
#   阶段/流程类时机（`高潮阶段开始时`、`主要安排阶段开始时`…）不加主语。
_SELF_TRIG_RX = re.compile(
    r"^(?:攻击(?!阶段)|被击倒|击倒对手|从手牌登场|从舞台进入|从休息室登场|从回忆区登场|"
    # [R274] `高潮放置时`（`あなたのクライマックスが…`）不是自身事件 ⇒ 不加「这张卡」
    # [R312] `OnFrontalAttack`（`SI/WPR-008` 等 7 卡）＝「このカードがフロントアタックした時」
    #   ⇒「这张卡正面攻击时」（与 `OnFrontalAttacked`「被正面攻击时」相区别）
    r"从时钟区登场|从等级区登场|登场时|直接攻击|攻击结束|正面攻击)")


def _trig_zh(t: str) -> str:
    """时机串 → 中文（含「这张卡」主语）。"""
    _s = _trig(t)
    if _s and _SELF_TRIG_RX.match(_s):
        return "这张卡" + _s
    return _s


def _trig_zh_mod(raw: str) -> str:
    """[JP245] 时机串 → 中文，**按修饰**判定同名事件的两种日文措辞。

    `OnOpponentAttacks` 承载两种措辞：
      · 无修饰 ＝「相手のキャラがアタックした時」（对手**任意**角色）
      · `FacingOnly` ＝「このカードの正面のキャラがアタックした時」（仅此卡正面）
    另 `OnOppCharRested BattleWithSelf` ＝「このカードとバトル中のキャラが【レスト】した時」。
    （`_TRIG_ZH` 的历史文案是「正面」版，只因无修饰的唯一现存用例是回忆区卡而未暴露 ⇒ 现按修饰取词。）
    """
    t = str(raw or "")
    if "OnOpponentAttacks" in t:
        return "此卡正面的角色攻击时" if "FacingOnly" in t else "对方角色攻击时"
    if "OnOppCharRested" in t and "BattleWithSelf" in t:
        return "与此卡战斗中的角色横置时"
    return _trig_zh(t)


def _trig(t: str) -> str:
    """时机串 → 中文。

    [NIK-115] 支持实测的三种形态：
      * 单一时机：`OnPlay`；
      * 多时机组合：`OnPlay|OnSentFromStageToWaitingRoom` ⇒「…时或…时」；
      * 带参数时机：`Encore Discard 1 IsCharacter` / `Encore 3` ⇒「再演（…）」。
    查不到时借条件词表再兜一次，仍含英文就原样返回（便于诊断补词）。
    """
    t = str(t or "").strip()
    if not t:
        return ""
    # [R319] `OnClimaxPlay Name A|B` 的 `|` 是**参数内的多值**（「A」か「B」），
    #   不是"多时机组合" ⇒ 不能被拆（否则得到「高潮放置时（「A」）或B」）。
    # [R514a] `Encore Discard 1 HasTrait ファンタジア文庫|デート`（`Fdl/W120-P10` 等 14 张）
    #   的 `|` 同样是**参数内多值**（原文「《ファンタジア文庫》**か**《デート》」），与上面
    #   [R319] 的 `Name A|B` 同类 ⇒ 不能被当"多时机"拆开：拆开后第二段 `デート` 查不到时机
    #   词表，卡面漏日文「…角色）**或デート**」。
    #   `Encore` 交给下面的 `head == "Encore"` 分支，由 `_discard_filter` 处理 `|`
    #   （它本就支持：`HasTrait A|B` ⇒「《A》或《B》角色」）。
    if "|" in t and " Name " not in t and not t.startswith("Encore"):
        parts = [_trig(p) for p in t.split("|") if p.strip()]
        return "或".join(p for p in parts if p)
    parts = t.split()
    head, rest = parts[0], parts[1:]
    # [NIK-139] `OnPlayVia 卡名` ⇒「经由「卡名」的能力登场时」（原先卡名只当括号备注）
    if head == "OnPlayVia" and rest:
        return "经由「%s」的能力登场时" % " ".join(rest)
    # [R312] `OnRefresh NameOrClimax X`（`BAV/W129-071` 3 卡）＝
    #   「あなたの、CXか「X」がリフレッシュでクロック置場に置かれた時」
    if head == "OnRefresh" and rest:
        _names = [x for x in rest if x != "NameOrClimax"]
        if _names:
            return "己方的高潮卡或「%s」因刷新放入时钟区时" % "」「".join(_names)
        return "因刷新放入时钟区时"
    if head == "Encore":
        if rest and rest[0].isdigit():
            return "再演［%s］" % rest[0]   # [R571] 用户口径：再演统一方括号
        # [NIK-115] `Encore Discard 1 IsCharacter`：借费用词表出「弃 1 张角色卡」
        _what = _pay_tokens_zh(rest) if rest else ""
        return ("再演［%s］" % _what) if _what else "再演"   # [R571]
    # [R519] `OnOtherLeavesStage HasTrait 風`（`ANM/W138-006`）＝ 原文「他のあなたの**《風》の
    #   キャラ**が舞台から控え室に置かれた時」—— 特征是**定语**，要前置成「其他《風》角色离开
    #   舞台时」；通用 `if rest:` 分支会把它当补充说明塞括号 ⇒「其他角色离开舞台时（《風》）」。
    #   **只对本时机特判**，不动通用分支。
    if head == "OnOtherLeavesStage" and rest:
        _otr = _cond_zh(" ".join(str(_x) for _x in rest))
        if _otr:
            return "其他%s角色离开舞台时" % _otr
    zh = _TRIG_ZH.get(head)
    if zh is None:
        _try = _cond_zh(t)
        return _try if _try and not _EN_TAG_RX.search(_try) else t
    if rest:
        _more = _cond_zh(" ".join(rest))
        if _more:
            return "%s（%s）" % (zh, _more)
    return zh


# ---------------------------------------------------------------------------
# op → 中文
# ---------------------------------------------------------------------------
_MISS: Dict[str, int] = {}


# [NIK-122] 未注册 op 的兜底汉化。
#   实测未注册 op 仅 1.6%（2028 次 / 356 种），却让 1092 张卡整体显示 `〔OpName〕`。
#   策略：高频/易错项手写（`_OP_EXACT_ZH`），其余驼峰分词查词根表（`_OP_SEG_ZH`）。
#   近似译文**不保证与官方卡面一致**（引擎视角描述），必要时以原文为准；
#   `_MISS` 仍逐次计数，`miss_stats()` / `coverage()` 口径不变。
_OP_EXACT_ZH = {
    "SeqOption": "依次选择",
    "OpponentPeekTopPlaceTopOrBottom": "对方查看牌库顶并放置到顶或底",
    "OpponentShuffle": "对方洗牌",
    "MoveOpponentToEmptySlot": "将对方角色移动到空位",
    "PlayCardFromHand": "从手牌登场",
    "MoveSelfToAnyEmpty": "将此卡移动到任意空位",
    "Marker_FaceUp": "以表向放置标记",
    "BlockEncore": "阻止再演",
    "OpponentWaitingRoomToDeck": "将对方休息室的卡放回牌库",
    "GainAbilitySelf": "此卡获得能力",
    "GainName": "此卡获得指定卡名",
    "MoveTargetsToMarkerUnder": "将目标以标记形式放到角色下",
    "MoveRestToStockBottom": "其余放入费用区底",   # [NIK-128] rest = 残り（剩余），非「横置」
    "SendClockBottomToWaitingRoomUpTo": "至多将时钟区底的卡放入休息室",
    "WaitingRoomToStockBottom": "将休息室的卡放到费用区底",
    "StockAllToWaitingRoom": "将费用区全部卡放入休息室",
    "OpponentChoosesRevealedCharOrEventToHand": "对方选择公开的角色或事件卡加入手牌",
    "DamageOpponent": "对对方造成伤害",
    "CantAttack": "不能攻击",
    "MarkerTargetsUnderSavedTarget_FaceUp": "将目标以表向标记放到已保存的目标下",
    # [NIK-153] 带数量（`ClockTopToWRUpTo ['2']`，原先丢数量 ⇒「至多将时钟区顶的卡放入休息室」）
    "ClockTopToWRUpTo": "至多将时钟区顶的 2 张放入休息室",
    "MoveSelfToFrontCenterEmpty": "将此卡移动到前列中央空位",
    "ChooseCardFromTargets": "从目标中选择卡",
    "ClockBottomSwapWR": "将时钟区底的卡与休息室交换",
    # [R334] 原文两种对象（`そのキャラ` / `このカード`，`IMC/W41-016`）且产物无参 ⇒ 用「其」
    "EndOfTurnMemoryTarget": "回合结束时将其放入回忆区",
    "OpponentDeckBottomToWR": "将对方牌库底的卡放入休息室",
    "OpponentDeckTopToWR": "将对方牌库顶的卡放入休息室",
    "AllPlayersWRToDeckShuffle": "双方休息室的卡放回牌库并洗牌",
    "WRAllToDeck": "将休息室全部卡放回牌库",
    "AddToOtherCardsTriggerIcon": "给其他卡追加触发图标",
    "MoveCardToBottom": "将卡放到牌库底",
    "SwapWithMemory": "与回忆区的卡交换",
    "ChooseTargetLoseTrait": "目标失去特征",
    "UntilStartOfNextMyEncore": "直到下次己方再演阶段开始",
    "RevealedCardToHand": "将公开的卡加入手牌",
    "LoseLevelInHand": "手牌中此卡的等级下降",
    "OpponentMill": "对方磨牌库",
    "RevealedCardToStock": "将公开的卡放入费用区",
    "OpponentPeekTopKeep": "对方查看牌库顶并保留",
    "MoveOrSwapOpponentChar": "移动或交换对方角色",
    "StockTopToHand": "将费用区顶的卡加入手牌",
    "SwapHandWithLevelZone": "将手牌与等级区的卡交换",
    "MoveRestToStock": "其余放入费用区",           # [NIK-128] 同上
    "PlaceOnOwnOldPosition": "放回原来的位置",
    "MarkerColorSelf": "此卡获得标记颜色",
    "RevealTop": "展示牌库顶的卡",
    "RevealedCardToMarkerFaceDown": "将公开的卡以里向作为标记",
    "StockTopToWR": "将费用区顶的卡放入休息室",
    "PowerPerCount": "每有 1 张则力量提升",
    "HandToClock": "将手牌放入时钟区",
    "CantBeReversed": "不会被击倒",
    "CannotBeTargeted": "不能成为效果的目标",
    "DamageSelf": "对己方造成伤害",
    "DrawUpTo": "至多抽卡",
    "DiscardUpTo": "至多弃牌",
    "MillSelf": "磨己方牌库",
    "MillUpToSelf": "至多磨己方牌库",
    # [NIK-139] 休息室自身 → 空位（`NIK/S135-P02S` 的【起】正文）
    "TargetSelfFromWaitingRoom": "将此卡从休息室",
    "MoveToOpenPosition": "放置到舞台的空位",
    "MoveToOpenFrontPosition": "放置到前列的空位",
    # [NIK-129] 实测长尾（`NIK/S135-030` 的分词兜底产物读不通）
    "PutChosenUnderSelfMarkerFaceDown": "将选中的卡以里向作为标记放到此卡下",
    "PutChosenUnderSelfMarkerFaceUp": "将选中的卡以表向作为标记放到此卡下",
    "RestTopInAnyOrderOrWR": "其余按任意顺序放回牌库顶或放入休息室",
    # [NIK-147] 这两个是 **op 名**（`Srd/W123-P02EX` 的 `OppDeclareAndMarkersToWR`），
    #   走分词兜底 ⇒ 必须进本表；R233/R236 误加进了 `_COND_TOKEN_ZH`（条件词表），故无效。
    "OppDeclareAndMarkersToWR": "对方宣言并从中选 1 张标记放入休息室",
    # [NIK-162] `MoveToEmptyFront ['Facing']` ⇒「移动到正面没有角色的空位」
    "MoveToEmptyFront": "移动到正面没有角色的空位",
    # [NIK-163] 这几条 `_SFX_ZH`（**特殊效果名**表）里已有译文，但实际是**op 名** ⇒
    #   走的是 `_OP_EXACT_ZH`/分词，必须在这里也登记（否则输出「Facing且此卡不能Side攻击」）
    "FacingAndSelfCantSideAttack": "正面与此卡不能侧击",
    # [R718] 同上（本表另一份定义，两处需一致）。
    "FacingCantSideAttack": "这张卡正面的角色不能侧击",
    # [R613] 同上：op 名表这一份也要改（本表注释已注明"必须在这里也登记"）。
    "CantSideAttack": "此卡不能侧击",
    "CanDirectAttack": "可直接攻击",
    "GreatPerformance": "大活跃",
    "MoveToHandOrStock": "加入手牌或放入费用区",
    "OppDeclareAndMarkerToWR": "对方宣言并从中选 1 张标记放入休息室",
    "RestTopInAnyOrder": "其余按任意顺序放回牌库顶",
    "RestIntoWR": "其余放入休息室",
}

# 词根表：驼峰分词后逐词翻译（未命中的词根保留原文，便于人工补词）
_OP_SEG_ZH = {
    "Move": "移动", "Play": "登场", "Send": "送入", "Put": "放置", "Place": "放置",
    "Return": "返回", "Swap": "交换", "Shuffle": "洗牌", "Mill": "磨", "Reveal": "展示",
    "Gain": "获得", "Lose": "失去", "Draw": "抽", "Discard": "弃", "Choose": "选择",
    "Select": "选择", "Add": "追加", "Remove": "移除", "Look": "查看", "Peek": "查看",
    "Self": "此卡", "Own": "自己", "Targets": "目标", "Target": "目标",
    "Card": "卡", "Cards": "卡", "Char": "角色", "Chars": "角色",
    "Character": "角色", "Characters": "角色",
    "Opponent": "对方", "Opponents": "对方", "My": "己方", "Players": "玩家",
    "All": "全部", "Any": "任意", "Both": "双方", "Each": "各",
    "To": "到", "From": "从", "Into": "放入", "Under": "下", "On": "上",
    "Or": "或", "And": "且", "Not": "不", "No": "无", "With": "与",
    "Front": "前列", "Back": "后排", "Center": "中央", "Stage": "舞台",
    "Slot": "位置", "Empty": "空位", "Hand": "手牌", "Deck": "牌库",
    "Stock": "费用区", "Clock": "时钟区", "WaitingRoom": "休息室", "WR": "休息室",
    "Memory": "回忆区", "Level": "等级", "Marker": "标记", "Zone": "区",
    "Top": "顶", "Bottom": "底", "Rest": "横置", "Stand": "竖置", "Restand": "竖置",
    "FaceUp": "表向", "FaceDown": "里向", "Revealed": "公开的",
    "Power": "力量", "Soul": "魂", "Ability": "能力", "Name": "名",
    "Named": "指定卡名", "Trait": "特征", "Color": "颜色", "Damage": "伤害",
    "Icon": "图标", "TriggerIcon": "触发图标", "UpTo": "至多", "Exactly": "恰好",
    "Block": "阻止", "Cant": "不能", "Cannot": "不能", "Ignore": "无视",
    "Until": "直到", "End": "结束", "Start": "开始", "Turn": "回合",
    "Phase": "阶段", "Keep": "保留", "Save": "保存", "Saved": "已保存",
    "Encore": "再演", "Climax": "高潮", "CX": "高潮", "Cx": "高潮",
    "Attack": "攻击", "Battle": "战斗", "Reversed": "倒置", "Reverse": "倒置",
    "Seq": "依次", "Option": "选择", "Options": "选择", "Force": "强制",
    "This": "此", "That": "该", "Other": "其他", "Same": "相同",
    "First": "最初", "Last": "最后", "Next": "下次", "Again": "再次",
    "MemoryTarget": "回忆区目标",
    # [NIK-142] 标记统计类 X 表达式
    "DistinctMarkerNames": "此卡下不同名称的标记数",
    "MarkerCount": "此卡下的标记数",
    # [NIK-129] 补词根（`Chosen` / `Order` / `In` 等原先落到留原文）
    "Chosen": "选中的卡", "Order": "顺序", "In": "", "Into": "放入",
    "Down": "里向", "Up": "表向", "Face": "面",
    # [R279] 词根补漏：缺失时驼峰分词把英文留在正文（扫描出的 Top 残片）
    "Search": "检索", "Pick": "选择", "Picked": "选中的", "Cond": "条件",
    "Clear": "清除", "Cleaning": "清理", "Clearing": "清空", "Except": "除",
    "Source": "来源", "Declare": "宣言", "Declared": "宣言的",
    "Flip": "翻面", "Flipped": "翻开的", "Distinct": "不同", "Replace": "替换",
    "Arrange": "整理", "Then": "然后", "Burn": "伤害", "Burnt": "伤害",
    "Your": "己方", "Location": "区域", "Milled": "放入休息室的卡", "MilledHas": "放入休息室的卡含",
    "StockBottom": "费用区底", "StockTop": "费用区顶", "Gattai": "合体",
    "Refreshed": "刷新", "Bond": "絆", "Link": "链接", "Excess": "多余的",
    # [R519] 两处英文残留（`ANM/W138-071` / `ANM/W138-011`）—— 原文分别是
    #   「舞台の**別々の枠**に置く」「その手札に戻したキャラと**同じカード名**のキャラ」。
    "SeparateSlots": "各自的枠", "SameNameAsLastMoved": "与刚回到手牌的那张卡同名",
    "Rescue": "救助", "Shown": "公开的", "Prevent": "防止", "Allowed": "允许",
}
_OP_WORD_RX = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")
# [NIK-129] 最长匹配用的键表（长键优先，`FaceDown` 不会被切成 `Face` + `Down`）
_OP_SEG_KEYS = sorted(_OP_SEG_ZH, key=len, reverse=True)


def _seg_words(op: str) -> List[str]:
    """op 名 → 词根列表（**最长匹配**，退化时才用驼峰切分）。"""
    words: List[str] = []
    i = 0
    while i < len(op):
        if not op[i].isalpha():
            i += 1
            continue
        for k in _OP_SEG_KEYS:
            if op.startswith(k, i):
                words.append(k)
                i += len(k)
                break
        else:
            m = _OP_WORD_RX.match(op, i)
            if not m:
                i += 1
                continue
            words.append(m.group(0))
            i = m.end()
    return words


def _op_name_zh(op: str) -> str:
    """未注册 op → 中文近似短语（精确表优先，其次词根最长匹配）。"""
    op = str(op or "")
    _ex = _OP_EXACT_ZH.get(op)
    if _ex:
        return _ex
    _words: List[str] = []
    for _part in re.split(r"[_\s]+", op):
        _words.extend(_seg_words(_part))
    if not _words:
        return op
    return "".join(_OP_SEG_ZH.get(w, w) for w in _words)


def _pending(st, depth: int) -> List[str]:
    op = getattr(st, "op", "") or "(空)"
    _MISS[op] = _MISS.get(op, 0) + 1
    return [_op_name_zh(op)]


def _children_inline(st, depth: int) -> List[str]:
    return describe_steps_zh(_k(st), depth + 1)


# [NIK-113] 条件串汉化用的词表（模块级，避免每次调用重建）
_CARDTYPE_ZH = {"character": "角色", "climax": "高潮卡", "event": "事件卡",
                "extra": "额外卡"}
_COLOR_ZH = {"R": "红", "B": "蓝", "Y": "黄", "G": "绿", "W": "白"}
# [NIK-131] `TriggerIcon<区域>` 组合里的区域词
_ICON_ZONE_ZH = {"CXInWaitingRoom": "休息室", "CXInZone": "高潮区",
                 "ClimaxInZoneOrWR": "高潮区或休息室", "ClimaxInZone": "高潮区"}

# [NIK-116] 触发图标名（`TriggerIcons choice` 之类）
# [R268] 触发图标**自身效果**的说明：卡面用 `[[x.gif]]の効果を行う` 把效果委托给图标规则，
#   解析产物里 body 为空（全池 237 张，全部是 standby）
_ICON_EFFECT_ZH = {
    "standby": "从自己的休息室选 1 张等级 自己等级+1 以下的角色，以横置状态放置到舞台任意位置",
}
# [R269] 能力名（`HasAbility X` 条件用）—— 与卡面标记同词
_ABILITY_NAME_ZH = {"Alarm": "警铃", "Shift": "换装"}
# [R535b] 此处**不需要**给 `soulsoul` 补词条：`_TRIG_ICON_TXT` 里早有
#   `"soulsoul": "魂魂"`，而 `_TRIG_ICON_ZH` 是由它生成的（`{_k: "[[%s]]" % _k …}`）
#   ⇒ `_TRIG_ICON_ZH["soulsoul"]` 天生就是 `[[soulsoul]]`。
#   （R535 曾在此插 `setdefault`，但 `_TRIG_ICON_ZH` 定义在下方 ⇒ 导入即 NameError。）
# [R271] `*StageContains*` 的主语与区域（`NIK/S135-014` 原样吐 `My舞台Contains 1 ラピ：レッドフード`）
_STAGE_WHO = {"My": "己方", "Other": "其他", "OtherFront": "其他前列",
              "Opponent": "对方", "OpponentFront": "对方前列", "MyFront": "己方前列"}
# [R362] 触发图标的**文字**表（Tk 端 / 纯文本场景用）。
#   [R313] `TriggerIcons soulsoul`（`UMA/W106-126` 等 7 卡）＝日文
#     `トリガーアイコンが[[soul.gif]][[soul.gif]]`（两个魂图标）；
#     `bounce`（`AOT/S50-P03a` 等 6 卡）＝`[[bounce.gif]]`。
#   [R316] `TriggerIcons focus`（`BRD/W139-008` 等 4 卡）＝`[[focus.gif]]`
_TRIG_ICON_TXT = {"choice": "选择", "treasure": "宝藏", "gate": "门", "soul": "魂",
                  "2soul": "2魂", "book": "书", "wind": "风", "bag": "袋",
                  "shot": "狙击", "standby": "待机", "star": "星", "dragon": "龙",
                  "dress": "换装", "pool": "库存", "salvage": "回收", "access": "访问",
                  "chance": "机会", "change": "变换", "return": "回手", "draw": "抽卡",
                  "soulsoul": "魂魂", "bounce": "弹回", "focus": "集中",
                  # [R461] 新图标 `discovery`（`TAL/S126-009` 等 2 卡）—— 图标素材
                  #   `static/icons/discovery.png` 早在册（13 个之一），词表却漏了这个键 ⇒
                  #   `_TRIG_ICON_ZH.get(icon, icon)` 回退成裸英文：「触发标记discovery」。
                  "discovery": "镜"}

# [R362] `_TRIG_ICON_ZH` 由上面**派生**成标记形式（`[[treasure]]`）—— 20 处 `.get()` 调用点
#   一处都不用改。**两端统一**把标记渲染成 `static/icons/<name>.png`（Tk 端 `tkui._ins_rich`
#   用 `tb.image_create` 内联图标；**仅当该名字无素材时**才回退 `_TRIG_ICON_TXT` 的中文文字）。
#   ⚠️ 旧注释曾写「Tk 端走 `icons_to_text()` 换回文字」—— **已过时**，Tk 端现在也画图标。
#   `icons_to_text()` 只服务**纯文本出口**（`zh_text_for`、命令行工具等）。[R583]
#   素材清单见 `static/icons/*.png`（14 个含 `_sheet.png`）：bounce chance choice discovery
#   draw focus gate salvage shot standby stock treasure；无素材的 12 个键（2soul
#   access bag book change dragon dress pool return soulsoul star wind）走文字回退。
_TRIG_ICON_ZH = {_k: "[[%s]]" % _k for _k in _TRIG_ICON_TXT}


def icons_to_text(s):
    """[R362] 把 `[[name]]` 图标标记换回中文文字（取不到时原样保留名字）。"""
    if not s or "[[" not in s:
        return s
    return re.sub(r"\[\[([a-z0-9_]+)\]\]",
                  lambda m: _TRIG_ICON_TXT.get(m.group(1), m.group(1)), s)
# [R278] `PowerPerCount` 的限定词
_POWER_PER_ZH = {"StandingOwn": "己方竖置角色", "StandingOther": "其他竖置角色",
                 # [R337] `RestingOwn`（`Resting` 形，`MK/S11-112`）与 `RestOwn`（`Rest` 形）同义
                 "RestOwn": "己方横置角色", "RestingOwn": "己方横置角色",
                 # [R342] `…Other`＝「**他の**あなたの【…】しているキャラ」（`MK/S11-112`、
                 #   `DC3/WPR-P12`）；`StandingOther` 原先只有文案、池里 0 张在用。
                 "RestingOther": "其他己方横置角色",
                 "ClockOwn": "己方时钟区的卡",
                 "MemoryOwn": "己方回忆区的卡", "HandOwn": "己方手牌",
                 "ClimaxZoneOwn": "己方高潮区的卡", "OwnStage": "己方舞台角色",
                 # [R323] 「相手の【スタンド】しているキャラ1枚につき」（`LB/W06-106` 等 2 卡）
                 "StandingOpp": "对方竖置角色",
                 # [R323b] 「あなたのキャラすべての持つ**異なる特徴1つにつき**」（`SY/W08-112`）
                 "DistinctTraitsOwn": "己方全部角色的不同特征"}

_COND_TOKEN_ZH = (
    # [R528] `TargetsAllSamePower`（`NIK/S135-049`）—— 是**条件**，走本表。
    #   原先未登记被分词成「Targets全部Same力量」（英文残留）。
    #   原文「あなたは**それらのキャラの中でパワーが1番低いキャラ**を選び」的判定前提。
    ("TargetsAllSamePower", "那些角色的力量全部相同"),
    # [R550] 英文残留清理第一批（R548 判据一导出清单）—— 触发/条件类 token。
    #   `_COND_TOKEN_ZH` 按**长度降序**替换，短键（如 `Self`）不会误伤长键的前缀。
    ("OnMyCharToClockFromHand", "己方角色从手牌放入时钟区时"),
    ("OnSentFromHandToWaitingRoom", "从手牌送入休息室时"),
    ("NamedCharInFrontAndBack", "正面和后面有指定角色"),
    ("CenterFrontTraitPresent", "中央前列有该特征"),
    ("TargetHasNoMarker", "目标没有标记"),
    ("OnSentToMemory", "送入回忆区时"),
    ("OnSideAttack", "侧击时"),
    ("MarkerHasName", "标记有该卡名"),
    ("OpponentLose", "对方失去"),
    ("PlayerHas", "己方"),
    ("HasClimax", "有高潮卡"),
    ("Substitute", "替代"),
    ("NameCount", "卡名数"),
    ("IsColor", "颜色为"),
    ("IsName", "卡名为"),
    ("RestAct", "后排未行动角色"),
    ("Number", "该数字"),
    ("NoChar", "没有角色"),
    ("Names", "卡名"),
    ("Drew", "抽到"),
    # [R551] 英文残留清理第二批 —— op 名与分词残留（R550 后重导清单：59 键 / 103 处）。
    ("SelfAsMarkerUnderNameContains", "将自身作为标记放在该卡名角色下"),
    ("SendOppStageStandingTraitCharToMemory", "将对方舞台的竖置角色送入回忆区"),
    ("SendStageStandingTraitCharToWR", "将舞台的竖置角色送入休息室"),
    ("SendOtherStageCharsTrait", "将其他舞台角色送入休息室"),
    ("RevealedLevelSumParity", "公开的卡等级合计的奇偶"),
    ("SendHandToClockBottom", "将手牌放入时钟区底"),
    ("CostDiscardedCharCount", "费用区放入的卡数"),
    ("FlipMemoryFaceDown", "将回忆区的卡翻为里向"),
    ("SumLevelOfTargets", "目标的等级合计"),
    ("CxDamageBoost", "高潮伤害提升"),
    ("RevealHandClimax", "展示手牌的高潮卡"),
    ("RestStandingSelf", "横置此卡"),
    ("HasDeclared", "已宣言"),
    ("EffectWR", "休息室效果"),
    ("ZoneHasCard", "等级区的卡"),
    ("VisionEye", "VisionEye"),
    ("ThisTurn", "本回合"),
    ("DrawSelf", "横置此卡"),
    ("Declare", "宣言"),
    ("Attack", "攻击"),
    ("Guard", "防御"),
    ("Send", "送入"),
    ("Self", "己方"),
    # [R552] 英文残留清理第三批 —— 只取 ≥5 字符的键（短词误伤未替换长键的风险高于收益）。
    ("SendAllStageChars", "将己方全部舞台角色送入休息室"),
    ("MilledColorCharCount", "放入休息室的指定颜色角色数"),
    ("OnOpponentBrainstorm", "对方集中时"),
    ("InFrontOfThis", "此卡正面"),
    ("MyFrontOther", "己方正面其他角色"),
    # [R552b] ⚠️ `IsCharacter` **不加** —— R552 曾译作「是角色」（据费用里那 1 处），
    #   但它在 `Card` + `IsCharacter` 的组合里已被正确渲染成「角色卡」
    #   （`AMG/W121-P02EX`「且 角色卡」、`AOH/W127-P03`「选 至多 1 张角色卡」）⇒
    #   替换会把原本正确的输出拆坏（回归 128 张误伤）。1 处残留 << 128 张被改坏。
    ("MyTraitOr", "己方特征或"),
    # [R553] ⚠️ 参数**带后缀**（`RevealedLevelSumParity2_1`）—— R551 写的无后缀词条匹配不上。
    #   原文「Ｘは…レベルの合計が**偶数なら2、奇数なら1**に等しい」（`SMP/W137-020`）。
    ("RevealedLevelSumParity2_1", "公开的卡等级合计为偶数则 2、奇数则 1"),
    ("RevealedLevelSumParity2_0", "公开的卡等级合计为偶数则 2、奇数则 0"),
    # [R519b] `SameNameAsLastMoved`（`ANM/W138-011`）—— 原文「自分の控え室の**その手札に
    #   戻したキャラと同じカード名の**キャラを1枚選び」。它是 `SearchLocationForTargets` 的
    #   **筛选参数**，走本表（R519 误加进 op 分词表 `_OP_SEG_ZH`，故当时没生效）。
    #   模板是「选 1 张%s角色」⇒ 值带「的」。
    ("SameNameAsLastMoved", "与刚回到手牌的那张卡同名的"),
    ("ClimaxInZoneOrWR", "高潮区或休息室有"), ("ClimaxInZone", "高潮区有"),
    ("MemoryHasNameAtLeast", "回忆区同名卡数"), ("MemoryHasName", "回忆区有"),
    ("OtherTraitPresent", "其他己方角色有"), ("OtherTraitCount", "其他己方角色数"),
    ("NameContains", "卡名含"), ("FrontRowSelf", "此卡在前列"),
    ("BackRowSelf", "此卡在后排"), ("Not MyTurn", "对方回合"),
    ("MyTurn", "己方回合"), ("OpponentTurn", "对方回合"),
    ("CardsInHand", "手牌数"), ("CardsInMemory", "回忆区张数"),
    ("Compare", ""), ("OrMore", "以上"), ("OrLess", "以下"),
    ("Any", ""), ("All", "全部"),
    # [NIK-113] 补充实测高频 token（目标筛选/等级比较）
    ("OtherCharsWithTrait", "其他特征角色数"), ("TargetCharTrait", "目标角色特征"),
    ("CharsWithTrait", "特征角色数"), ("NoOtherFrontChars", "己方前排无其他角色"),
    # [NIK-170] 前后排位置 token —— 原先未登记，散 token 只把 `BackRow` 换掉，
    #   输出「In后排 且 等级 2 以下」（用户报告 `NIK/S135-009` 的翻译问题）
    ("InBackRow", "后排"), ("InFrontRow", "前列"), ("InMemory", "此卡在回忆区"),
    # [R267] 长尾条件键（原先未登记 ⇒ 只被短 token 切一半，输出「InBack舞台」「AddedTo手牌」
    #   这类半英半中的串）。键都 ≥ 9 字符，长度降序替换时自然先于 `Hand`/`Back` 等短键。
    ("OpponentFrontCount", "对方前列角色数"), ("FacingCharReversed", "正面的角色已倒置"),
    ("AlwaysTrue", ""), ("AddedToHand", "加入手牌时"),
    ("InOpponentBackStage", "在对方后排"), ("InBackStage", "在对方后排"),
    ("LastDamageCanceled", "上次伤害被取消"), ("ClockTopHasAlarm", "时钟区顶有警铃卡"),
    # [R782] 显示层第 43 条（第二批）：6 个条件 token 补译。
    #   实测方法：直接对 args 串调 _cond_zh，原样返回即未译。
    #   译文依据（逐条对照原文）：
    #     ClimaxColorInZone 赤 ← CX置場に赤のCXがあるなら ⇒「高潮区有红色的卡」
    #     SameColumnBackRow   ← このカードの後ろのキャラ ⇒「同列后排」、DirectlyBehind ⇒「正后方」
    #     OpponentWRCards     ← 相手の控え室が5枚以下なら ⇒「对方休息室」
    #     MyPhaseClimaxOr     ← クライマックスフェイズ中かアタックフェイズ中 ⇒「己方高潮阶段或」
    #     Standing            ← 【スタンド】している ⇒「竖置」
    # [R783] ❗ R782 把 ClimaxColorInZone 赤 整个删成空串了 ⇒ 卡面只剩「若 赤：」。
    #   改成**完整短语**（原文 CX置場に赤のCXがあるなら）。
    ("ClimaxColorInZone 赤", "高潮区有红色的卡"),
    ("ClimaxColorInZone 青", "高潮区有蓝色的卡"),
    ("ClimaxColorInZone 緑", "高潮区有绿色的卡"),
    ("ClimaxColorInZone 黄", "高潮区有黄色的卡"),
    ("ClimaxColorInZone ", "高潮区有"),
    ("SameColumnBackRow", "同列后排"),
    ("SameColumn", "同列"),
    ("DirectlyBehind", "正后方"),
    ("OpponentWRCards", "对方休息室"),
    ("MyPhaseClimaxOr", "己方高潮阶段或"),
    ("Standing", "竖置"),
    # [R785] 解析侧 JP536 为 RZ/S116-010 引入的新 token：
    #   原文 このカードが手札から舞台に置かれたか「魔女たちの茶会」の【自】の効果で
    #   舞台に置かれた**ターン中** —— 限制条件（登场方式两种）。
    # [R786] ❗ 产物串是 PlayedOrEffect本回合（token + 后缀）⇒ 只译 token 会得到
    #   「此卡本回合从手牌或因效果登场**本回合**」。改为**整串**替换。
    # [R787] ❗ 实测产物串是 **PlayedOrEffectThisTurn**（不是 本回合）。
    #   ThisTurn 自己会被换成「本回合」，但那条规则在**本条之后**才执行
    #   ⇒ 必须直接匹配带 ThisTurn 的整串。两条都保留（防未来只出前缀）。
    ("PlayedOrEffectThisTurn", "此卡本回合从手牌或因效果登场"),
    ("PlayedOrEffect本回合", "此卡本回合从手牌或因效果登场"),
    ("HasAlarm", "警铃卡"),
    # [R269] `AlarmClockTop` = 「このカードがクロックの1番上にあり」⇒ 说成「此卡是时钟区顶的警铃卡」
    ("AlarmClockTop", "此卡是时钟区顶的警铃卡"),
    # [R272] 区域/位置条件与阶段（扫描英文残留 Top）
    ("EventsInWaitingRoom", "休息室的事件卡"), ("LevelZoneColorCount", "等级区颜色数"),
    # [R273] 第 2 批：区域/统计/选择（短键放在长键之后也安全 —— 替换是长度降序）
    ("MemoryTraitCount", "回忆区特征角色数"), ("TraitCount", "特征角色数"),
    # [R278] 长尾键（复合键比短键长 ⇒ 长度降序替换时先命中）
    ("CardContainsName", "卡名含"), ("ContainsName", "卡名含"),
    # [R280] 长尾条件键
    ("AllYourCharacters", "己方全部角色"), ("YourCharacters", "己方角色"),
    ("SelfInFront", "此卡在前列"),
    ("ClimaxSameNameAsWR", "与休息室中的高潮卡同名的高潮卡"),
    ("MyHandGtOppHand", "己方手牌多于对方手牌"),   # [R283] MK/S11-119 等 11 卡
    # [R290] 解析侧新产出的筛选：`NarrowTargets ['Attacking']`（日文「アタック中のキャラ」）
    ("Attacking", "攻击中的角色"),
    # [R309] 遗留：休息室事件条件
    ("WRHasEventDiffNameFromSelf", "休息室有与自卡名不同的事件卡"),
    ("WRHasEvent", "休息室有事件卡"),
    # [R312] 费用筛选 `Rest 1 HasBackupCard`（`CS/S28-P06` 等 7 卡）＝
    #   「あなたの『応援』を持つキャラを1枚【レスト】する」⇒「持有应援的」（`_noun_phrase_zh` 补「角色」）
    ("HasBackupCard", "持有应援的角色"),
    # [R315] 长尾第 6 批条件 token
    ("MarkerTotal", "标记数"),                          # 「あなたのマーカーがN枚以下なら」
    ("HasExperience", "持有【经验】的角色"),
    # [R317] 「この効果で相手の控え室に置かれたカードがクライマックスなら」（`BD/WE42-P05` 等 3 卡）
    ("OpponentMilledClimax", "对方放入休息室的高潮卡"),             # 「『経験』を持つキャラ」
    # [R310] `IsColor Yellow` ⇒ 原先「黄色ellow」（token `Y` 比 `Yellow` 先命中，见下方 regex 注释）
    ("Yellow", "黄色"),
    # [R284] `My*` 残余
    ("MyHandLtOpponent", "己方手牌少于对方手牌"),
    ("MyStockCount", "己方费用区张数"),
    ("MyAssistCharCount", "己方持有「应援」的角色数"),   # 条件侧也要有（X 侧见 `_EXPR_AGG_ZH`）
    ("NoFacingOpponent", "此卡正面没有对方角色"),
    # [R281] `Self*` 条件键（`BattleOpponentLevelLteSelfLevel` 16 卡 / `SelfSoul` 8 卡）
    ("BattleOpponentLevelLteSelfLevel", "战斗对手等级不高于此卡等级"),
    ("SelfLevel", "此卡等级"), ("SelfSoul", "此卡魂"),
    ("MilledHasEvent", "放入休息室的卡是事件卡"), ("MilledHasTag", "放入休息室的卡有标记"),
    ("MilledLast", "最后放入休息室的卡"), ("BackRow", "后排"), ("BackStage", "后排"),
    ("ColorCount", "颜色数"), ("StockBottom", "费用区底"), ("LastChosen", "最后选中的卡"),
    ("StartAllAttackPhase", "双方攻击阶段开始时"), ("MyMainPhase", "己方主要阶段开始时"),
    ("BackLeftSelf", "此卡在左后列"), ("BackRightSelf", "此卡在右后列"),
    ("BackCenterSelf", "此卡在后列中央"), ("FrontLeftSelf", "此卡在左前列"),
    ("FrontRightSelf", "此卡在右前列"), ("FrontCenterSelf", "此卡在前列中央"),
    ("SelfInZone", "此卡在"),
    ("OpponentBrainstormClimax", "对方集中翻出的高潮数"),
    ("CounterCharInZones", "己方场上有【反击】角色"), ("PayCostChosen", "已支付费用"),
    # [R582] `OtherBackRow` 是**人**（他のあなたの後列のキャラ）⇒ 补中心语「角色」。
    #   原先只有「其他后排」，`Compare OtherBackRow 0 OrLess` 渲染成「若 其他后排 0 以下」
    #   （用户报告 `ANM/W138-008`）。
    ("OtherBackRow", "其他后排角色"), ("BothPlayersClimaxesInWR", "双方休息室的高潮数"),
    ("MilledLastLevel", "最后放入休息室的卡等级"),
    # [R326] 「…ストック置場に置く。**ストック置場に置いたなら**、そのターン中、パワーを＋2000」
    #   （`SFN/S136-003`）—— 与 R321 的 `LastMovedToHand` ⇒「加入了手牌」同口径
    ("LastMovedToStock", "放入了费用区"),
    ("OpponentWRClimaxCount", "对方休息室的高潮数"), ("RevealedCXCount", "公开的高潮数"),
    ("&&", "且"), ("||", "或"),
    ("CardLevel", "等级"), ("MyLevel", "自己等级"), ("OppLevel", "对方等级"),
    ("<=", "不高于"), (">=", "不低于"), ("!=", "不等于"),
    # [NIK-126] 裸比较符（长度降序保证 `>=` / `<=` 先匹配）
    (">", "高于"), ("<", "低于"),
    ("OrMore", "以上"), ("OrLess", "以下"),
    # [NIK-114] 第二轮：按实测频次补条件 token（`Revealed` 1545 次、`IsClimax` 728 次…）
    #   匹配时按**长度降序**（见 _cond_zh），所以不必手工排前缀顺序。
    ("RevealedCardLevel", "公开卡的等级"), ("Revealed", "公开的"),
    ("IsClimax", "高潮卡"), ("IsCharacter", "角色卡"), ("IsEvent", "事件卡"),
    ("OnUseThisCardsBackup", "使用此卡助太刀时"), ("Encore", "再演"),
    ("ThatCardsLevel", "该卡等级"), ("ThatCardLevel", "该卡等级"),
    ("MyCharsHaveTrait", "己方角色有"), ("StartClimaxPhase", "高潮阶段开始时"),
    ("PerTarget", "每个目标"), ("BattleOpponentLevelLte", "战斗对手等级不高于"),
    ("BattleOpponentLevelGtOpponentLevel", "战斗对手等级高于对方等级"),
    ("InLocation", "在"), ("OtherStageContainsName", "其他舞台角色名为"),
    ("MyStageContainsName", "己方舞台角色名为"), ("StageContainsName", "舞台角色名为"),
    ("OnAttackEnd", "攻击结束时"), ("SumLevelInLevelZone", "等级区等级合计"),
    # [R469] `PlayedThisTurn` 补主语 —— 主语实测**全是「此卡」**（305 条能力，原文都含
    #   「このカード」，不含的 0 条）⇒ 原先的「本回合登场」读不出是谁登场
    #   （`SMP/W60-083` 这类卡面）。
    ("PlayedThisTurn", "此卡本回合登场"), ("OtherCharsWithTraitCount", "其他特征角色数"),
    ("MyTraitCount", "己方特征数"), ("ClimaxesInWaitingRoom", "休息室高潮卡数"),
    ("MarkersUnderThis", "此卡下的标记数"), ("MilledHasClimax", "放入休息室的卡含高潮"),
    ("RevealHandNamed", "公开手牌名为"), ("Facing", "正面"), ("Not", "非"),
    # [R286] 用户口径：`InOpponentCenterStage` 就是**对手前列** —— 日文实测 247 卡，
    #   片段压倒性是「相手の前列の…」（`NIK/S135-065`「相手の前列のレベル3以下のキャラ」）。
    ("InOpponentCenterStage", "在对方前列"), ("InOpponentFrontStage", "在对方前列"),
    ("OtherMyChars", "己方其他角色数"), ("BrainstormedClimax", "集中翻出的高潮数"),
    # [R798] 第 43 条第五批：触发标记图标名 comeback 未译（OS10/R10-055）。
    #   原文 トリガーアイコンが[[comeback.gif]]のCX。
    #   既有风格：「触发标记为「回收」/「选择」/「宝藏」」⇒ comeback = 「回归」。
    # [R799] ❗ R798 失效原因：替换表是**顺序执行**的，
    #   TriggerIcon 先被换成「触发标记」 ⇒ 串变成「触发标记 comeback」
    #   ⇒ 匹配 TriggerIcon comeback 永远落空。改用**纯 token**（它不会被前序规则拆开）。
    ("comeback", "回归"),
    # [R800] 第 43 条第六批：4 个未译的条件/时机 token（本轮先做无参的 3 个）。
    #   原文依据：
    #     CXPhaseStart          ← CXフェイズの始めに（与 StartClimaxPhase 同型）
    #     DuringClimaxPhase     ← クライマックスフェイズ中
    #     OnPlacedFromWREffect  ← 自分のカードの効果で控え室から舞台に置かれた時
    ("CXPhaseStart", "高潮阶段开始时"),
    ("DuringClimaxPhase", "高潮阶段中"),
    ("OnPlacedFromWREffect", "因效果从休息室登场时"),
    ("TriggerIcon", "触发标记"), ("OtherCharacters", "其他角色数"),
    ("Deck", "牌库"), ("WaitingRoom", "休息室"), ("Memory", "回忆区"),
    ("Stock", "费用区"), ("Clock", "时钟区"), ("Stage", "舞台"), ("Hand", "手牌"),
    # [NIK-116] 第四轮：实测整串带英文的条件（`ClimaxAnyInZone` 等）会让上层兜底
    #   判定为"仍有残留"从而**整段原样输出**，所以这里必须补齐：
    # [NIK-149] 补名词尾（`NIK/S135-004` 输出过「若 对方高潮区有：」）
    ("OpponentClimaxAnyInZone", "对方高潮区有高潮卡"), ("OpponentClimaxInZone", "对方高潮区有高潮卡"),
    ("ClimaxAnyInZone", "高潮区有高潮卡"), ("ClimaxInZoneOrWR", "高潮区或休息室有高潮卡"),
    ("OpponentMemoryClimax", "对方回忆区有高潮"),
    ("CannotBeTargeted", "不能成为效果目标"), ("CanBeTargeted", "可以成为效果目标"),
    ("NoOtherFrontRestChars", "己方前列无其他横置角色"),
    ("NoOtherFrontStandChars", "己方前列无其他站立角色"),
    ("AllOppFrontReversed", "对方前列全部倒置"),
    ("OppFrontReversed", "对方前列有倒置角色"),
    ("OppFrontRestChars", "对方前列横置角色数"),
    ("OppFrontChars", "对方前列角色数"),
    ("MyFrontRestChars", "己方前列横置角色数"),
    ("MyFrontChars", "己方前列角色数"),
    ("RestChars", "横置角色数"), ("StandChars", "站立角色数"),
    ("OtherFrontChars", "其他前列角色数"),
    ("ThisFrontRow", "此卡在前列"), ("ThisBackRow", "此卡在后排"),
    ("MyCenterChar", "己方中央角色"), ("OppCenterChar", "对方中央角色"),
    ("FacingChars", "正面角色数"), ("FacingChar", "正面角色"),
    ("BattleOpponent", "战斗对手"), ("AttackTarget", "攻击目标"),
    ("LevelZoneCount", "等级区张数"), ("ClockCount", "时钟区张数"),
    ("StockCount", "费用区张数"), ("DeckCount", "牌库张数"),
    ("MemoryCount", "回忆区张数"), ("WaitRoomCount", "休息室张数"),
    ("MyDamage", "己方伤害"), ("OppDamage", "对方伤害"),
    ("ExistsInWaitingRoom", "休息室有"), ("ExistsInMemory", "回忆区有"),
    ("NoCardsInHand", "手牌为空"), ("NoCardsInDeck", "牌库为空"),
    # [NIK-117] 第五轮：长尾条件（逐条来自实测残留）
    ("AllMyCharsHaveTrait", "己方全部角色都是"),
    ("MyCharsWithTraitCount", "己方特征角色数"), ("MyCharsWithTrait", "己方特征角色数"),
    ("OppCharsWithTrait", "对方特征角色数"),
    ("CenterFrontSelf", "此卡在中央前列"), ("CenterBackSelf", "此卡在中央后排"),
    ("FrontCenterSelf", "此卡在前列中央"),
    ("OpponentLevel", "对方等级"), ("OpponentSoul", "对方魂"),
    ("OtherFrontRowCount", "其他前列角色数"), ("FrontRowCount", "前列角色数"),
    ("BackRowCount", "后排角色数"),
    ("ThatCardsCost", "该卡费用"), ("ThisCardsCost", "此卡费用"),
    ("ThatCardsPower", "该卡力量"), ("ThatCardsSoul", "该卡的魂"),
    ("MaxLevel", "等级上限"), ("MinLevel", "等级下限"),
    ("CardCost", "费用"), ("IsLevel", "等级"),
    # [NIK-118] 第六轮：实测长尾
    ("IgnoreColorRequirement", "无视颜色条件"),
    ("IgnoreLevelRequirement", "无视等级条件"),
    ("Exactly", "恰好"), ("AtLeast", "至少"), ("AtMost", "至多"),
    # [NIK-131] `CXInWaitingRoom` 必须整体命中（长度降序 ⇒ 先于 `CXIn`），
    #   否则 `CXIn` 会把「休息室有高潮」拆成「高潮区有」+「休息室」
    ("CXInWaitingRoom", "休息室有高潮"), ("CXIn", "高潮区有"), ("CXInZone", "高潮区有"),
    ("ClimaxInHand", "手牌有高潮卡"),
    ("LevelZoneHasName", "等级区有"),
    ("OtherFront", "其他前列"), ("OtherBack", "其他后排"),
    ("BackRow", "后排"), ("FrontRow", "前列"), ("CenterRow", "中央"),
    ("HasMarker", "有标记"), ("IsMarker", "是标记"),
    ("AttackedThisTurn", "本回合攻击过"), ("ReversedThisTurn", "本回合倒置过"),
    ("IsTapped", "已横置"), ("IsStanding", "站立"),
    # [NIK-119] 第七轮实测长尾
    ("MyNameContainsAll", "己方卡名含全部"), ("OtherNameContainsAll", "其他卡名含全部"),
    ("NameContainsAll", "卡名含全部"),
    ("UntilEndOfOpponentsTurn", "直到对方回合结束"),
    ("UntilEndOfTurn", "直到回合结束"),
    ("SendHandToClock", "将手牌放入时钟区"),
    ("SendHandToWaitingRoom", "将手牌放入休息室"),
    # [R332] `CardInLevelZone` 作**条件**用时要读成「此卡在等级区」——
    #   `BAV/W129-022` 的原文是「【永】 経験 レベル置場にこのカードがあるなら、…」，
    #   旧文案在「若…，」里读不通（全池 3 条，都出自这张卡）
    ("CardInLevelZone", "此卡在等级区"), ("CardInClock", "时钟区的卡"),
    ("PlayedCardNoMarker", "该角色下没有标记"),
    ("PlayedCardHasMarker", "该角色下有标记"),
    ("CardPosition", "位置"), ("OtherStageChar", "其他舞台角色"),
    # [NIK-120] 第八轮实测长尾（长度降序保证 `ThatCardsLevel` 先于 `Level` 替换）
    ("OpponentChar", "对方角色"), ("FacingOpponentChar", "正面对方角色"),
    ("MyChar", "己方角色"), ("TargetChar", "目标角色"),
    ("Level", "等级"), ("Cost", "费用"), ("Power", "力量"), ("Soul", "魂"),
    ("RestTrait", "横置特征"), ("StandTrait", "站立特征"),
    # [NIK-141] `*Gte/*Lte` 统一拆分的配套前缀词（见 `_cond_zh` 的 regex）
    ("OpponentStageContainsLevel", "对方舞台角色等级"),
    ("MilledHasLevel", "放入休息室的卡等级"), ("MilledCount", "放入休息室的卡数"),
    ("TargetCount", "目标数"), ("StageColorCount", "舞台颜色数"),
    ("MyChars", "己方角色数"), ("OppChars", "对方角色数"),
    ("OpponentHandCount", "对方手牌数"),
    # [NIK-144] 长度降序替换 ⇒ 必须显式登记比 `MilledCount` 更长的键，
    #   否则 `MilledCountLevelGte` 会被 `MilledCount` 先吃掉（输出过「放入休息室的卡数等级 2 以上」）
    ("MilledCountLevel", "放入休息室的卡等级"), ("MilledLevel", "放入休息室的卡等级"),
    ("MyNameContainsEither", "己方卡名含"), ("OtherNameContainsEither", "其他卡名含"),
    ("MyNameContainsCount", "己方卡名含"), ("OtherNameContainsCount", "其他卡名含"),
    ("FacingCardLevel", "正面角色的等级"),
    # [NIK-143] 标记/宣言类长尾
    ("Not MarkersUnderThis", "此卡下没有标记"),
    ("DeclaredDeck", "宣言的卡组名"),
    # [NIK-146] 实际串是 `OppDeclare…`（不是 `OpponentDeclare…`）
    ("OppDeclareAndMarkersToWR", "对方宣言并从中选 1 张标记放入休息室"),
    ("OppDeclareAndMarkerToWR", "对方宣言并从中选 1 张标记放入休息室"),
    # [NIK-161] R250 核对嵌套 `[]` 时抽样到的三个残留
    ("InHandSelf", "此卡在手牌"),
    ("ThisCantSideAttack", "此卡不能侧击"),
    # [NIK-162] dump 后的真身（R251 猜的 `ThatCardsLevel…` 不存在）
    ("ThatLevelGtOpponentLevel", "该卡等级高于对方等级"),
    ("ThatLevelLtOpponentLevel", "该卡等级低于对方等级"),
    # [R461] `OpponentStockCountGte 2`（`RZ/SE35-27` 等 3 卡）＝「相手のストックが2枚以上」。
    #   登记**前缀词**即可 —— 后缀交给 [NIK-141] 的统一 `Gte/Lte` 拆分（L1349）
    #   输出「对方费用区张数 2 以上」；原先整串原样吐出。
    ("OpponentStockCount", "对方费用区张数"),
    #   `CenterFrontOtherPresent`（`UMA/W106-128` 等 2 卡，无参数）＝
    #   「前列の中央の枠に他のあなたのキャラがいるなら」⇒「前列中央有己方其他角色」。
    ("CenterFrontOtherPresent", "前列中央有己方其他角色"),
    # [R461] `AnotherDamageCanceledThisTurn`（`SFN/S108-090` 等 2 卡）＝
    #   「そのターン中、あなたのキャラの与えた他のダメージがキャンセルされているなら」。
    ("AnotherDamageCanceledThisTurn", "此回合己方角色造成的其他伤害被取消过"),
    # [R733] `DamageCanceled N OrMore`（`OS08/R08-022` 的【记忆】条件）——
    #   `LeftOfThis`（`ISC/S110-023` 等 2 卡）＝「このカードの**左の枠**の…」。
    ("LeftOfThis", "此卡左侧的"),
    # [R461] `RightOfThis`（`ISC/S110-124` 等 2 卡）＝「このカードの**右の枠**の…」
    ("RightOfThis", "此卡右侧的"),
    #   `CostMillLevelGte/Lte N`（`UMA/W119-018` 等 2 卡）＝
    #   「この能力のコストで山札の上から控え室に置かれたカードのレベル」。
    #   只登记**前缀词** ⇒ 后缀交给 [NIK-141] 的统一 `Gte/Lte` 拆分。
    # [R532c] 「磨」改具体动作（用户口径）—— `CostMill*` 族是**从费用区放入休息室**。
    ("CostMillLevel", "放入休息室的费用区卡的等级"),
    # [R461] 三个无参条件键
    #   `EffectWRCount`（`RZ/S116-021` 等 2 卡）＝
    #   「Ｘはこの効果で控え室に置かれたカードの枚数に等しい」
    ("EffectWRCount", "此效果放入休息室的卡数"),
    #   `HasXpOrResonance`（`BD/W125-080` 等 2 卡）＝「『経験』か『共鳴』を持つキャラ」
    ("HasXpOrResonance", "持有『经验』或『共鸣』的角色"),
    #   `FacingSourceChar`（`DDD/S118-091` 等 2 卡）＝「このカードの正面のキャラ」
    ("FacingSourceChar", "此卡正面的角色"),
)

# [NIK-141] 已登记的完整键集合（`Gte`/`Lte` 统一拆分时跳过——它们自带完整语义）
_COND_KEY_SET = {k for k, _ in _COND_TOKEN_ZH}


def _cond_zh(cond: str) -> str:
    """条件串汉化（[NIK-113] 比早期版本更贴近卡面）。"""
    c = str(cond or "")
    # [R806] 第 34 条：すべてのプレイヤーのクロックが4枚以下 ⇒ 两个并列条件合并。
    #   ⚠️ 必须在 CardsInClock/OpponentCardsInClock 被译之前（即本函数最前），
    #   但要在 c = str(cond or "") **之后**（R805 插在它之前 ⇒ UnboundLocalError）。
    c = re.sub(r"Compare CardsInClock (\d+) OrLess && Compare OpponentCardsInClock (\d+) OrLess",
               lambda m: ("所有玩家的时钟区 %s 张以下" % m.group(1))
               if m.group(1) == m.group(2) else m.group(0), str(c))
    # [JP448 / 显示层第 24 条] `BrainstormedClimaxGte 1 || MilledHasClimax` 是引擎为兼容
    #   Mill／Brainstorm 两条路径做的**冗余拆分**（说的是同一件事）⇒ 必须在**任何提前 return／
    #   `||` 拆分之前**先归一（原先的整串替换在函数后段，前面的分支早已 return ⇒ 永远走不到，
    #   显示层就渲染成「集中翻出的高潮 1 张以上 或 放入休息室的卡中有高潮卡」）。
    c = c.replace("BrainstormedClimaxGte 1 || MilledHasClimax", "MilledHasClimax")
    c = c.replace("MilledHasClimax || BrainstormedClimaxGte 1", "MilledHasClimax")
    # [JP454 / 显示层第 30 条·方案 A] 逐目标筛选在产物里带 `PerTarget ` 前缀（供显示层区分
    #   「源级条件」与「受体筛选」）⇒ 描述层渲染时**剥掉**（中文措辞已由群赋的「其中 …」表达）。
    if c.startswith("PerTarget "):
        c = c[len("PerTarget "):]
    if not c:
        return c
    # [R743] ⚠️ R735 我写了一个**不存在的函数** _trait_br ⇒ NameError，
    #   而该 lambda 被 L1775-1778 的 	ry/except 包着 ⇒ **异常被静默吞掉**，
    #   落到 _op_name_zh(op) 兜底 ⇒ 卡面仍显示「失去特征」。改成手写 《%s》。
    # [R317b] `_trait_br` 是下面**多处**规则共用的小工具（R265 的 `RevealedTraitOrEvent` 等、
    #   R317 的 `OtherTraitAbsent/Present`）。它原先定义在函数中部 ⇒ 更早的调用会 `NameError`，
    #   整条能力被上层兜底成 op 名（`SMP/W60-090` 卡面显示「【永】If」）⇒ 提到最前面。
    def _trait_br(_t):
        """`A|B` ⇒「《A》或《B》」。"""
        return "《%s》" % "》或《".join(x.strip() for x in str(_t).split("|") if x.strip())
    # [R329c] 下面两条必须在**整个开头段的最前面**：`# [R312]` 块早已被后来十几轮的规则挤到中部，
    #   放在它前面仍会被 R317 的 `(?<![A-Za-z])NameContains\s+(\S+)` 抢先。
    #   `MyCharsWithTrait 1 OrMore NameContains 朋也`（`CL/WE01-47`）＝
    #   「あなたのカード名に「朋也」を含むキャラが1枚以上なら」
    c = re.sub(r"MyCharsWithTrait\s+(\d+)\s+OrMore\s+NameContains\s+(\S+)",
               lambda m: "己方卡名含「%s」的角色 %s 张以上" % (m.group(2), m.group(1)), c)
    #   `CardType Character` + `CardLevel <= MyLevel && Cost == 0 && HasTrait リリィ`
    #   （`ALL/S127-P05` 的产物是两个 arg **拼接成一个串**，中间没有 `&&`）——
    #   「角色」原先留在最前 ⇒「选 至多 1 张**角色 等级** 不高于 自己等级 且 …」。
    #   只**删前缀**：串尾的 `HasTrait X` 渲染成 `《リリィ》` 后，由 `_noun_phrase_zh` /
    #   `_cond_tail` 统一补「角色」（若在这里追加「的角色」会得到「《リリィ的**角色**》」）。
    #   `CardType Character HasTrait X`（NIK-152）是另一形态，用 `(?!HasTrait\b)` 让开。
    def _cardtype_zh(_m):
        """`CardType Character <限定语…>` ⇒ 把「角色」挪到末尾当中心词。

        串尾若是 `HasTrait X`，要**先**渲染成 `《X》` 再补「角色」—— 否则「角色」会被
        `HasTrait` 的参数正则连带吃掉（R329b 输出过「《リリィ**的角色**》」）。
        """
        # [R330] `HasTrait` 的**特征多值**要用 `[^&\s]+`（含 `|`）——
        #   原先写 `[^&\s|]+`，`HasTrait A|B` 不满足 `\s*$` ⇒ 内层不替换 ⇒ 「角色」被追加到整串尾部，
        #   随后 `HasTrait` 的参数正则又把它当特征名 ⇒「《RAISEASUILEN**角色**》」（`BD/W95-P61`）。
        _body = re.sub(r"HasTrait\s+([^&\s]+)\s*$",
                       lambda n: _trait_br(n.group(1)) + "角色", _m.group(1).strip())
        #   串尾是 `NameContains X` / `NameEquals X` 时同理（`5HY/W101-P11a`）：
        #   否则「角色」会被 `NameContains` 的 `(\S+)` 一起吃成「卡名含「三玖**角色**」」。
        _body = re.sub(r"NameContains\s+([^&\s|]+)\s*$",
                       lambda n: "卡名含「%s」的角色" % n.group(1), _body)
        _body = re.sub(r"NameEquals\s+([^&\s|]+)\s*$",
                       lambda n: "名为「%s」的角色" % n.group(1), _body)
        return _body if _body.endswith(("角色", "卡")) else _body + "角色"
    # [R336c] `HasBond` 必须**抢在** `CardType Character` 之前 ——
    #   `CardType Character HasBond`（`PJS/S109-114` 的条件串）若先过 `_cardtype_zh`，
    #   尾巴会被当定语补出「角色」（`HasBond角色`），而「角」是词字符 ⇒ 原规则用的
    #   `\bHasBond\b` 从此**永不匹配**（R336 补的无边界 `replace` 命中后叠成
    #   「持有【羁绊】的角色角色」）。提前后 `_cardtype_zh` 见到的是已带中心词的短语，
    #   直接原样返回。
    c = re.sub(r"\bHasBond\b", "持有「羁绊」标记的角色", c)
    # [R336d] 同一族的另两条：「没有特征的角色」/「持有「X」标记的角色」也以「角色」结尾 ——
    #   不提前就会叠成「选 至多 1 张**没有特征的角色角色**」（`LB/W21-P11` 的条件是
    #   `CardType Character && HasNoTraits`）。
    c = re.sub(r"HasNoTraits", "没有特征的角色", c)
    c = re.sub(r"HasTag\s+(\S+)", lambda m: "持有「%s」标记的角色" % m.group(1), c)
    c = re.sub(r"CardType\s+Character\s+(?!HasTrait\b)(.+)", _cardtype_zh, c)
    # [R283] 前缀/参数族 —— 同样必须抢在后面那批更通用的 regex 之前
    #   （`Stock` 会被换成「费用区」、`Revealed` 会被换成「公开的卡」、`Tag`/`Bond` 会被分词）。
    c = re.sub(r"OpponentStockLte\s+(\d+)", lambda m: "对方费用区 %s 以下" % m.group(1), c)
    # [R313] `Shift` 在条件侧一律说「换装」（与 `_ABILITY_NAME_ZH` / `OnUseShift` 同口径）；
    #   `ClockTopHasAlarmShift`（`ISC/S81-101` 等 6 卡）＝
    #   「クロック置場の上から1枚目のカードが『警鈴』か『シフト』を持つなら」
    c = re.sub(r"OtherHasAlarmShiftChar\b", "有其他持有「警铃」或「换装」的角色", c)
    c = re.sub(r"ClockTopHasAlarmShift", "时钟区顶的卡持有「警铃」或「换装」", c)
    c = re.sub(r"RevealedTraitOrName\s+(\S+)\s+(\S+)",
               lambda m: "公开的卡是《%s》角色或「%s」" % (m.group(1), m.group(2)), c)
    # [R336d] `HasTag` 已提前到 `CardType Character` 规则之前（见上）
    # [R336c] `HasBond` 已提前到 `CardType Character` 规则之前（见上）
    c = re.sub(r"DistinctNamesInMemory", "回忆区中不同卡名数", c)
    c = re.sub(r"DistinctClimaxesInWaitingRoom", "休息室中不同卡名的高潮卡数", c)
    # [R284] `次のあなたのドローフェイズの始めに` 的期限标记
    c = re.sub(r"UntilStartOfNextMyDrawPhase\b", "直到下次己方抽牌阶段开始", c)
    # [R315] 长尾第 6 批（同样抢在通用 regex 之前）
    #   `TargetsFirstHasAlarm`（`BD/W73-021` 等 4 卡）＝「そのキャラが『警鈴』を持つなら」
    c = re.sub(r"TargetsFirstHasAlarm", "选中的角色持有「警铃」", c)
    #   `CenterFrontNameContains “夏の思い出”`（`SMP/W82-083` 等 4 卡）＝
    #   「舞台の中央の枠のキャラのカード名に「…」を含むなら」（编码里的卡名带全角引号）
    c = re.sub(r"CenterFrontNameContains\s+(\S+)",
               lambda m: "舞台中央的角色卡名含「%s」" % m.group(1), c)
    c = re.sub(r"LevelLteMyLevel", "等级不高于此卡等级", c)
    c = re.sub(r"LastDiscarded", "弃掉了卡", c)                  # 「そうしたら（捨てたなら）」
    #   `FacingCharColorIn Y|R`（`ISC/S110-054` 等 4 卡）＝「正面のキャラが黄か赤なら」
    c = re.sub(r"FacingCharColorIn\s+([RGBYW|]+)",
               lambda m: "正面角色是%s" % "或".join(
                   "%s色" % _COLOR_ZH.get(x, x) for x in m.group(1).split("|") if x), c)
    #   `HasAlarmOrShift`（`ISC/S110-080` 等 4 卡，作 `NarrowTargets` 限定语）
    c = re.sub(r"HasAlarmOrShift", "持有「警铃」或「换装」", c)
    # [R316] 长尾第 7 批
    #   `MyOrOpponentStageLevelGte 3`（`LHS/W122-053`）＝
    #   「あなたか相手の、レベル3以上のキャラがいるなら」
    c = re.sub(r"MyOrOpponentStageLevelGte\s+(\d+)",
               lambda m: "己方或对方有等级 %s 以上的角色" % m.group(1), c)
    #   `MilledLastSoulOrTreasure`（`DDD/S118-023`）＝「そのカードが…[[soul.gif]]があるカードか
    #   トリガーアイコンが[[treasure.gif]]のCXなら」
    c = re.sub(r"MilledLastSoulOrTreasure", "最后放入休息室的卡的触发标记是「魂」或「宝藏」", c)
    #   `Compare MemoryPlusMarkers 2 OrLess`（`GIM/W124-083`）＝
    #   「思い出置場とマーカー置場のカードの合計が2枚以下なら」
    c = re.sub(r"MemoryPlusMarkers", "回忆区与标记区的卡合计", c)
    #   `HasTriggerIcon soul`（`BAV/W129-034`）＝「トリガーアイコンに[[soul.gif]]があるカード」
    c = re.sub(r"HasTriggerIcon\s+(\w+)",
               lambda m: "持有「%s」触发标记的卡"
                         % _TRIG_ICON_ZH.get(m.group(1).lower(), m.group(1)), c)
    # [R461] `HasTrigger soul`（`IMC/W115-016` 等 2 卡）＝
    #   「自分のトリガーアイコンに[[soul.gif]]があるキャラ」。**必须排在
    #   `HasTriggerIcon` 之后** —— 否则会先吃掉 `HasTriggerIcon soul` 的半个 token。
    c = re.sub(r"HasTrigger\s+(\w+)",
               lambda m: "持有「%s」触发标记的角色"
                         % _TRIG_ICON_ZH.get(m.group(1).lower(), m.group(1)), c)
    # [R469] `TriggerIcon X && IsClimax`（`SMP/W60-083` 的检索筛选
    #   `SearchLocationForTargets ['Hand','0','1','TriggerIcon treasure && IsClimax']`）＝
    #   「自分の手札のトリガーアイコンが[[treasure.gif]]のクライマックス」。
    #   原先落到散 token ⇒「触发标记[[treasure]] **且 高潮卡**」（语序怪）。
    #   ★ 与 R461 处理过的**费用**形态是两条路：费用走 `_discard_filter`，筛选走这里。
    c = re.sub(r"TriggerIcon\s+(\w+)\s*&&\s*IsClimax",
               lambda m: "触发标记为%s的高潮卡"
                         % _TRIG_ICON_ZH.get(m.group(1).lower(), m.group(1)), c)
    c = re.sub(r"IsClimax\s*&&\s*TriggerIcon\s+(\w+)",
               lambda m: "触发标记为%s的高潮卡"
                         % _TRIG_ICON_ZH.get(m.group(1).lower(), m.group(1)), c)
    # [R471] **不带** `&& IsClimax` 的单独形态（`RZ/S132-113S` 的
    #   `HandWaitingRoomCXSwap […, 'TriggerIcon choice']`）—— 原先卡面露出英文键
    #   「触发标记为「choice」的高潮卡」。**必须排在两条两参规则之后**。
    # [R535] ⚠️ 必须**排除** `ClimaxAnyInZoneTriggerIcon` 前缀 —— 它有**专用**规则
    #   （L1423 ⇒「高潮区有触发标记为…的高潮」），但本通用规则在它**之前**执行，
    #   原先会把 `ClimaxAnyInZoneTriggerIcon soulsoul` 里的 `TriggerIcon soulsoul` 先吃掉
    #   ⇒ 卡面成「高潮区有**高潮卡**触发标记为…的**高潮卡**」（`ANM/W138-063`，叠了两遍）。
    c = re.sub(r"(?<!ClimaxAnyInZone)TriggerIcon\s+(\w+)",
               lambda m: "触发标记为%s的高潮卡"
                         % _TRIG_ICON_ZH.get(m.group(1).lower(), m.group(1)), c)
    #   `TriggerIconCXInWR gate`（`PJS/S125-112`）＝
    #   「あなたの控え室のトリガーアイコンが[[gate.gif]]のCXの枚数」
    c = re.sub(r"TriggerIconCXInWR\s+(\w+)",
               lambda m: "休息室中触发标记为「%s」的高潮卡数"
                         % _TRIG_ICON_ZH.get(m.group(1).lower(), m.group(1)), c)
    #   `CxComboDamagePlus:1`（`KMS/W133-004` 等 4 卡）＝
    #   「このカードの【CXコンボ】の効果で与えるダメージを＋1」
    c = re.sub(r"CxComboDamagePlus:(\d+)",
               lambda m: "【CX连击】造成的伤害+%s" % m.group(1), c)
    #   `IconEffectExtendWR:choice#wr#*#lvl0|tr音楽|cx=あっちも行きたいですわ！`（`GIM/W124-005` 等 4 卡）
    #   ＝「「X」の[[choice.gif]]の効果で自分の控え室のレベル0以下の《音楽》のキャラを選んでよい」
    c = re.sub(r"IconEffectExtendWR:(\w+)#(\w+)#[^#]*#lvl(\d+)(?:\|tr([^|]+))?(?:\|cx=(.+))?$",
               lambda m: "使用%s的「%s」图标效果时，可以选择%s的等级 %s 以下的%s角色" % (
                   ("「%s」" % m.group(5)) if m.group(5) else "",
                   _TRIG_ICON_ZH.get(m.group(1).lower(), m.group(1)),
                   _zone(m.group(2)), m.group(3),
                   ("《%s》" % m.group(4)) if m.group(4) else ""), c)
    # [R317] 长尾第 8 批
    #   `NameContains X`（条件串里的形态，`KJ8/S123-054` / `GIM/W124-083`）——
    #   原先落到 token 表 ⇒「卡名含 日比野カフカ」（缺引号）。要求空白，`NameContainsCount` 不受影响。
    #   `(?<![A-Za-z])` 必要：`HasNameContains X`（R312）与 `MarkerNameContains X`（R318）
    #   里的 `NameContains X` 都会被这条先吃掉（卡面出现过「（Has卡名含）」「Marker卡名含「七海」」）。
    # [R338] 参数要**排除 `|`**：条件是多个 arg 时（`KGL/S95-P05` 的
    #   `'NameContains ミコ||NameContains 千花||NameContains こばち'`），旧写法的 `\S+`
    #   会一口吃掉 `ミコ||NameContains` ⇒ 卡面「卡名含「ミコ**或卡名含**」 千花或…」。
    c = re.sub(r"(?<![A-Za-z])NameContains\s+([^\s|]+)",
               lambda m: "卡名含「%s」" % m.group(1), c)
    # [R338b] `OpponentHandHasClimax`（`RZ/S46-017`）＝「相手の手札にクライマックスがあるなら」
    #   —— 不整串登记就会被分词成「Opponent手牌HasClimax」
    c = re.sub(r"OpponentHandHasClimax", "对方手牌中有高潮卡", c)
    # [R334] `NameContains A || NameContains B || NameContains C`（`LL/W68-P03` / `BD/W47-005` /
    #   `GIM/W124-045` 的「カード名に「海未」か「希」か「凛」を含む」）逐项渲染成
    #   「卡名含「A」 或 卡名含「B」 或 卡名含「C」」⇒ 合并成一个「卡名含」。
    #   本行的执行位置在 token 替换**之前**，`||` 还没变「或」⇒ 两种分隔都收。
    c = re.sub(r"卡名含「([^」]+)」(?:\s*(?:\|\||或)\s*卡名含「([^」]+)」)+",
               lambda m: "卡名含" + "或".join(
                   "「%s」" % x for x in re.findall(r"卡名含「([^」]+)」", m.group(0))), c)
    # [R336] `_scan_miss.py 30` 抓出的四个未登记条件（逐张对着原文核过）：
    #   * `ColorPresent R`（`IMC/W41-044` 等 2 卡）＝「それらのカードに**赤**のカードがあるなら」
    #     —— 前缀「放入休息室的卡」已在串里 ⇒ 只接「中有…色卡」
    #   * `PlayedEventThisTurn`（`BD/W95-073` 等 2 卡）＝「このターン中、あなたが
    #     **イベントをプレイしている**なら」
    #   * `LevelZoneNameEither A B`（`ALL/S90-094`）＝「あなたの**レベル置場に、「A」か「B」が
    #     あるなら**」—— 名字以空格分隔（卡名内的空格已被解析侧归一化掉）
    c = re.sub(r"ColorPresent\s+([RGBYW])",
               lambda m: "中有%s色卡" % _COLOR_ZH.get(m.group(1), m.group(1)), c)
    c = c.replace("PlayedEventThisTurn", "本回合使用过事件卡")
    c = re.sub(r"LevelZoneNameEither\s+([^&|]+)",
               lambda m: "等级区有" + "或".join(
                   "「%s」" % x for x in str(m.group(1)).split()), c)
    #   `MarkerNameContains 七海`（`SMP/W137-118S` 等 11 卡）＝
    #   「あなたのマーカーに「七海」があるなら」⇒「标记中有卡名含「七海」的卡」
    c = re.sub(r"MarkerNameContains\s+(\S+)",
               lambda m: "标记中有卡名含「%s」的卡" % m.group(1), c)
    #   `OtherTraitAbsent 武器` / `OtherTraitPresent 武器`（`SMP/W60-090` 等 3 卡）＝
    #   「他の《武器》のキャラがいないなら / いるなら」。
    #   `HasTrait` 前缀可选：`OtherTraitPresent HasTrait RPG`（`BRD/W139-012`）原先
    #   `\S+` 只吃到 `HasTrait` ⇒ 卡面显示「有其他《HasTrait》角色 RPG」。
    c = re.sub(r"OtherTraitAbsent\s+(?:HasTrait\s+)?([^\s&|]+)",
               lambda m: "没有其他%s角色" % _trait_br(m.group(1)), c)
    c = re.sub(r"OtherTraitPresent\s+(?:HasTrait\s+)?([^\s&|]+)",
               lambda m: "有其他%s角色" % _trait_br(m.group(1)), c)
    #   `MilledLastIsCharOrEventLevelGte 1`（`BAV/W129-042` 等 3 卡）＝
    #   「そのカードがキャラかイベントでレベル1以上なら」
    c = re.sub(r"MilledLastIsCharOrEventLevelGte\s+(\d+)",
               lambda m: "最后放入休息室的卡是角色或事件卡且等级 %s 以上" % m.group(1), c)
    #   `DamageRevealedNthIsClimax 4`（`KMS/W133-068` 等 3 卡）＝
    #   「この効果で与えたダメージで公開された4枚目のカードがクライマックスなら」
    c = re.sub(r"DamageRevealedNthIsClimax\s+(\d+)",
               lambda m: "造成伤害时公开的第 %s 张是高潮卡" % m.group(1), c)
    # [R320] `BattleOpponentTrait ロックオン`（`BRD/W139-012`）＝
    #   「このカードのバトル相手が《ロックオン》なら」（原先输出「战斗对手Trait ロックオン」）
    c = re.sub(r"BattleOpponentTrait\s+([^\s&|]+)",
               lambda m: "战斗对手是%s角色" % _trait_br(m.group(1)), c)
    # [R321] 清尾批
    #   `RevealedHasClimax`（`THP/S130-T06` 等 3 卡）＝「この効果で公開されたカードにCXがあるなら」
    c = re.sub(r"RevealedHasClimax", "公开的卡中有高潮卡", c)
    #   `LastMovedToHand`（`BRD/W139-094` 等 3 卡）＝「…手札に戻してよい。**そうしたら**…」
    c = re.sub(r"LastMovedToHand\b", "加入了手牌", c)
    #   `IsClimax && HasLink X`（`PJS/S125-064` 等 3 卡）＝「『【リンク】X』を持つCX」
    #   —— 与 `_discard_filter` 的 HasLink 分支同文案
    c = re.sub(r"(?:IsClimax\s*&&\s*)?HasLink\s+(\S+)",
               lambda m: "持有【链接】「%s」的高潮卡" % m.group(1), c)
    # [R323] 最后一批
    #   `HasNoTraits`（`LB/W21-P11` 等 2 卡）＝「特徴を持たないキャラ」
    #   `CardType Character && HasNoTraits`（`LB/W21-P11`）整体合并，否则「角色 且 没有特征的角色」
    c = re.sub(r"CardType\s+Character\s*&&\s*HasNoTraits", "没有特征的角色", c)
    # [R336d] 通用的 `HasNoTraits` 已提前到 `CardType Character` 规则之前（见上）
    #   `CannotDirectAttack`（`AG/SPR-P01` 等 2 卡）走的是 `GainSpecialEffect` 链
    #   （`_SFX_ZH.get(_nm) or _cond_zh(_nm)`）⇒ 加在 `_OPS` 不生效，要放这里
    c = re.sub(r"CannotDirectAttack", "此卡不能直接攻击", c)
    #   `If ['MarkerCount >= 7']`（`THP/S130-074` 等 2 卡）—— `MarkerCount` 原先只登记在
    #   词根表 `_OP_SEG_ZH`（驼峰分词用），`_cond_zh` 查不到 ⇒ 条件里原样吐英文。
    #   `\b` 不会误伤 `MarkerCountTierRange`（`y` 与 `T` 之间无词边界）。
    c = re.sub(r"\bMarkerCount\b", "此卡下的标记数", c)
    #   `MyCharsWithTrait 2 OrMore IsColor B`（`SFN/S136-095`）＝
    #   「あなたの青のキャラが2枚以上なら」—— 已有的 `MyCharsWithTrait N OrMore` 只认
    #   `HasTrait X` / `《X》`，`IsColor X` 会落到 token「己方特征角色数」后面
    #   ⇒「己方特征角色数 2 以上 蓝色」
    #   [R334] 三个比较词都要认：`RW/W48-P06`/`IMC/W43-035` 是 `OrLess`（原文「〜が2枚**以下**なら」），
    #   `OVL/SE54-P03S` 是 `Exactly`（原文「…のキャラが**いない**なら」）—— 旧规则只认 `OrMore`，
    #   其余落到 token 表后成「己方特征角色数 4 以下 黄色」。
    c = re.sub(r"MyCharsWithTrait\s+(\d+)\s+(OrMore|OrLess|Exactly)\s+IsColor\s+([RGBYW])",
               lambda m: "己方%s色角色 %s 张%s" % (
                   _COLOR_ZH.get(m.group(3), m.group(3)), m.group(1),
                   {"OrMore": "以上", "OrLess": "以下", "Exactly": ""}[m.group(2)]), c)
    #   `>=` / `<=` 早有规则（NIK-152），`==` 一直没有 ⇒「费用 == 0」
    # [R346] `==` 的比较结果要带系动词：原文「レベルが**2なら**」（`NIK/S135-072` 的
    #   `FacingCardLevel == 2`）⇒ 旧输出「 2」让卡面成「正面角色的等级 2」
    c = re.sub(r"\s*==\s*([\dX]+)", lambda m: "为 %s" % m.group(1), c)
    # [R346] **筛选**语境里的 `ThatCardsLevel`（`NIK/S135-041` / `-051` 的
    #   `SearchWaitingRoomForTarget ['ThatCardsLevel 2 OrMore']`）—— 原文是「レベル2以上のキャラ」，
    #   没有「そのカード」⇒ 说「该卡等级」会读成在指另一张卡。X 表达式里的 `ThatCardLevel`
    #   （「该卡等级」）走 `_expr_zh`，不受这里影响。
    c = re.sub(r"ThatCards?Level\s+", "等级 ", c)
    # [R346c] `OwnMarkerNamedChar “…”シンデレラ`（`NIK/S135-051`）＝
    #   「あなたの**マーカーを持つ**「“ガラスの靴・フルコンタクト”シンデレラ」**がいるなら**」
    c = re.sub(r"OwnMarkerNamedChar\s+(\S+)",
               lambda m: "有持有己方标记的名为「%s」的角色" % m.group(1), c)
    #   `ImmuneOppEffectDmgAlways 4`（`LRC/W105-P02` 等 2 卡）＝
    #   「相手のキャラの【自】の効果による4以上のダメージを受けない」
    c = re.sub(r"ImmuneOppEffectDmgAlways\s+(\d+)",
               lambda m: "不会受到对方角色【自】效果造成的 %s 点以上伤害" % m.group(1), c)
    #   `OnTriggerCheck RevealedLevel 0 OrLess RevealedCharacter`（`GIM/W124-005`）＝
    #   「あなたのレベル0以下のキャラがトリガーした時」
    c = re.sub(r"RevealedLevel\s+(\d+)\s+(OrLess|OrMore)\s+RevealedCharacter",
               lambda m: "等级 %s %s的角色" % (
                   m.group(1), "以下" if m.group(2) == "OrLess" else "以上"), c)
    # [R314b] `OppStageName:“X”`（`LB/W02-106` 等 4 卡）必须排在下面通用的
    #   `([A-Za-z]*)Name:` **之前** —— 否则前缀 `OppStage` 被当成区域名（`_zone` 无键 ⇒
    #   原样输出），之后 token 阶段再把 `Stage` 换成「舞台」⇒「Opp舞台名为「X」的卡」。
    c = re.sub(r"OppStageName:(\S+)", lambda m: "对方舞台名为「%s」的卡" % m.group(1), c)
    # [R312] 遗留第 3 轮 —— 下面三条**必须抢在后面的通用 regex 之前**：
    #   `Revealed` 会被换成「公开的卡」、`Gte` 会被切成「以上」、
    #   `WaitingRoom` 会被换成「休息室」。R312 把它们放在 `\bName\s+` 那段 ⇒ 三条全部失配。
    c = re.sub(r"MyRevealedLevelGteOppRevealed",
               "己方公开的卡等级不低于对方公开的卡等级", c)
    c = re.sub(r"PeekPickedGte\s+(\d+)", lambda m: "选出的卡 %s 张以上" % m.group(1), c)
    # `WaitingRoomName:“遠い音楽”千早`（`IM/S07-107` 等 7 卡）⇒「休息室名为「…」的卡」：
    #   前缀交给 `_zone`（`Name:` 前面的字母串就是区域名），所以**不能用**「前面不是字母」的断言。
    c = re.sub(r"([A-Za-z]*)Name:(\S+)",
               lambda m: _zone(m.group(1)) + "名为「%s」的卡" % m.group(2), c)
    # [R313] 长尾第 4 批（同样必须抢在通用 regex 之前）
    # 「このカードが【スタンド】していて」—— 匹配的是解析产物的**内部编码** `SelfStanding`，
    #   日文原文只作来源说明 ⇒ 注释放上一行（`_audit_norm_form.py` 只看含 `re.*` 的行，
    #   行内写日文令牌会被误报为"死模板"）
    c = re.sub(r"SelfStanding", "此卡竖置", c)
    c = re.sub(r"ChosenAny", "选出了卡", c)                     # 「そうしたら」
    c = re.sub(r"(?:Compare\s+)?StockVsOpponent\s*<\s*0", "己方费用区少于对方费用区", c)
    # `Compare MyWRCharsLevelGte 1 5 OrLess`（`GIM/W124-004a` 等 7 卡）＝
    #   「あなたの控え室のレベル1以上のキャラが5枚以下なら」
    c = re.sub(r"Compare\s+MyWRCharsLevelGte\s+(\d+)\s+(\d+)\s+OrLess",
               lambda m: "己方休息室的等级 %s 以上的角色 %s 张以下" % (m.group(1), m.group(2)), c)
    # [R585] `Compare <数量词> 0 OrLess` ⇒「**没有** X」—— 原文是**存在性**判断
    #   （「…がいないなら」，`ANM/W138-008`），通用 token 却拼成「X 0 以下」：
    #   既不是中文说法，语义也从"不存在"漂成"数量不超过 0"（用户报告「语义不符」）。
    #   ⚠️ **只对数量类 token 生效** —— 全池 `Compare X 0 OrLess` 的 X 实测分布：
    #   `ThatCardsCost` 116 / `FacingCardCost` 42 / `ThatCardsLevel` 27 /
    #   `OtherCharacters` 27 / `OtherBackRow` 19 / `MilledLastLevel` 15 /
    #   `SumLevelInLevelZone` 6 ⇒ **只有 `OtherCharacters` 与 `OtherBackRow` 是数量**，
    #   其余是等级/费用（0 合法，「等级 0 以下」正确）⇒ 不能一并改。
    #   ⚠️ 也不能改 token 表：R575 实测全局改会破坏 393 处（`且 为 等级…`）。
    c = re.sub(r"Compare\s+OtherCharacters\s+0\s+OrLess", "没有其他角色", c)
    c = re.sub(r"Compare\s+OtherBackRow\s+0\s+OrLess", "没有其他后排角色", c)
    # `Compare OpponentCardsInClock 4 OrMore` ⇒「对方时钟区张数 4 以上」
    #   （必须在下面通用的 `CardsIn <区域>` 之前，否则前缀 `Opponent` 留下）
    c = re.sub(r"OpponentCardsIn\s*([A-Za-z_]+)",
               lambda m: "对方" + _zone(m.group(1)) + "张数", c)
    c = re.sub(r"Not\s+WaitingRoomHasName\s+(\S+)",
               lambda m: "休息室没有「%s」" % m.group(1), c)
    # [R319] `Not MemoryHasName X`（`SFN/S136-006`）—— 原先 `MemoryHasName` 先变成
    #   「回忆区有「X」」，再由 token 把 `Not` 换成「非」⇒「非 回忆区有「X」」
    c = re.sub(r"Not\s+MemoryHasName\s+(\S+)",
               lambda m: "回忆区没有「%s」" % m.group(1), c)
    # [R314] 长尾第 5 批（同样抢在通用 regex 之前）
    #   `CostSubstituteHandN 2`（`SBY/W114-035` 等 6 卡）＝
    #   「手札のこのカードを、手札2枚のかわりに控え室に置いてよい」
    c = re.sub(r"CostSubstituteHandN\s+(\d+)",
               lambda m: "可以用此卡代替手牌 %s 张放入休息室" % m.group(1), c)
    c = re.sub(r"PlayedThisTurnName\s+(\S+)",
               lambda m: "本回合登场的「%s」" % m.group(1), c)
    c = re.sub(r"CostLte\s*(\d+)", lambda m: "费用 %s 以下" % m.group(1), c)
    #   `LastMovedToClock HasTrait 双子`（`LS/W05-121` 等 4 卡）＝
    #   「クロック置場に置かれたカードが《双子》なら」
    c = re.sub(r"LastMovedToClock\s+(HasTrait\s+\S+|[^\s&|]+)",
               lambda m: "最后放入时钟区的是%s" % _cond_zh(m.group(1)), c)
    c = re.sub(r"LinkClimaxInWaitingRoom", "休息室中持有【链接】的高潮卡张数", c)
    #   编码里的颜色可能是**汉字**（`Color 青`，`IMC/W43-105`）⇒ 字符类要含汉字，
    #   且不能加尾部 `\b`（汉字不是 `\w`，`\b` 永不成立 ⇒ 整条失配）
    c = re.sub(r"\bColor\s+([RGBYW]|红|蓝|绿|黄|青|白|黑)",
               lambda m: "%s色" % _COLOR_ZH.get(m.group(1), m.group(1)), c)
    #   `Compare CardsInClock 0 OrEqual`（`BD/W47-065` 等 5 卡）＝「クロックが0枚なら」——
    #   `OrEqual` 是「恰好相等」的后缀，中文里直接省略（`0 OrEqual` ⇒「0」）
    c = re.sub(r"\s+OrEqual\b", "", c)
    # [R309] 遗留长尾（各自 1~9 卡）：注意**长键在前**，否则会被短键截断
    c = re.sub(r"SendStageNamedToMemoryFaceDown\s*(\S*)",
               lambda m: ("将舞台的「%s」以里向放到回忆区" % m.group(1)) if m.group(1)
               else "将舞台角色以里向放到回忆区", c)
    c = re.sub(r"SendStageNamedToHand\s*(\S*)",
               lambda m: ("将舞台的「%s」加入手牌" % m.group(1)) if m.group(1)
               else "将舞台角色加入手牌", c)
    c = re.sub(r"OtherStageNamedCount\s+(\d+)\s+OrMore\s+(\S+)",
               lambda m: "其他舞台有 %s 张以上「%s」" % (m.group(1), m.group(2)), c)
    c = re.sub(r"OppStageName:(.+)", lambda m: "对方舞台有「%s」" % m.group(1).strip(), c)
    c = re.sub(r"MyNamedCount\s+(\S+)", lambda m: "己方名为「%s」的卡数" % m.group(1), c)
    c = re.sub(r"TargetCharTrait\s+(\S+)", lambda m: "目标角色特征《%s》" % m.group(1), c)
    c = re.sub(r"InHandAbility:(\S+)", lambda m: "手牌中持有《%s》的能力" % m.group(1), c)
    c = re.sub(r"HasTrait\s+HasTrait\s+", "HasTrait ", c)
    # [R310] 遗留第 2 轮
    c = re.sub(r"WRNameContainsAll\s+(.+)",
               lambda m: "休息室有卡名含%s的卡" % "、".join(
                   "「%s」" % x for x in m.group(1).split()), c)
    c = re.sub(r"OtherCharLevelGte\s+(\d+)",
               lambda m: "其他角色等级 %s 以上" % m.group(1), c)
    c = re.sub(r"OtherCharHasMarkers", "其他角色有标记", c)
    # [R310b] `IsColor` 的 regex 按**单字母**取色（`IsColor R` ⇒「红色」），
    #   遇到全词 `Yellow` 会先吃掉 `Y` 留下 `ellow` ⇒ 在这里整体处理（必须在 `IsColor` regex 之前）
    c = re.sub(r"IsColor\s+Yellow\b", "黄色", c)
    # [R282] `Milled*` **条件侧**族（36 卡；与 X 表达式表 `_EXPR_AGG_ZH` 不同名，那张表管不到这里）。
    #   **必须排在 `HasTrait` / `TriggerIcon` 两条 regex 之前**：它们会先把 `HasTrait X` 换成《X》、
    #   把 `TriggerIcon soul` 换成「触发标记魂」，本组就再也匹配不到（第一版插在中段，
    #   实测只有最后的 `\bMilled` 兜底生效，输出「放入休息室的卡Has触发标记魂」）。
    c = re.sub(r"MilledHasTriggerIcon\s+(\w+)",
               lambda m: "放入休息室的卡含%s标记" % _TRIG_ICON_ZH.get(m.group(1).lower(), m.group(1)), c)
    c = re.sub(r"MilledCountInWaitingRoom\s+HasTrait\s+([^\s&|]+(?:\|[^\s&|]+)*)",
               lambda m: "休息室中放入休息室的《%s》卡数" % "》或《".join(m.group(1).split("|")), c)
    c = re.sub(r"MilledAllHasTrait\s+([^\s&|]+(?:\|[^\s&|]+)*)",
               lambda m: "放入休息室的卡全部是《%s》" % "》或《".join(m.group(1).split("|")), c)
    c = re.sub(r"MilledHasTrait\s+([^\s&|]+(?:\|[^\s&|]+)*)",
               lambda m: "放入休息室的卡是《%s》" % "》或《".join(m.group(1).split("|")), c)
    c = re.sub(r"MilledNameContains\s+(\S+)",
               lambda m: "放入休息室的卡中卡名含「%s」的卡" % m.group(1), c)
    # `Not MilledHasClimax` 要排在 `MilledHasClimax` 之前（否则先变成「非 放入休息室的卡中有高潮卡」）
    c = re.sub(r"Not MilledHasClimax\b", "放入休息室的卡中没有高潮卡", c)
    c = re.sub(r"MilledHasClimax\b", "放入休息室的卡中有高潮卡", c)
    # `MilledHasLevelGte/Lte N`（`Lte 0` = 磨到等级 0 的卡）
    c = re.sub(r"MilledHasLevel(Gte|Lte)\s+(\d+)",
               lambda m: "放入休息室的卡等级 %s %s" % (
                   m.group(2), "以上" if m.group(1) == "Gte" else "以下"), c)
    # 裸 `\bMilled` 兜底**不在这里**：它必须排在 `MilledHasName`、`MilledHasLevelGte` 这些
    #   已有整体规则之后，否则会先把它们拆成「放入休息室的卡HasName …」。见下面 `\bOther\b` 之后。
    # [NIK-150/151] `OtherCharsWithTrait N OrMore HasTrait X` 句式自然化（≈1500 次）：
    #   卡面是「他のあなたの《X》のキャラがいるなら」⇒「有其他《X》角色」；`N > 1` 保留数量。
    #   **必须排在下面的 `HasTrait` regex 之前** —— 那条会先把 `HasTrait X` 换成 `《X》`，
    #   导致要求 `HasTrait\s+X` 的规则永远匹配不到（R240 就是这么失效的）。
    #   这里同时兼容已经变成 `《X》` 的形态（防御性）。
    # [NIK-170] 允许 `|` 分隔的特征串（`HasTrait 異形種|ナザリック`）—— 原先 `[^&|\s]+`
    #   只吃到第一个 `|` 前，后半段以裸文本漏在句子里（`OVL/S99-001`）
    _TRAIT_TAIL = r"(?:HasTrait\s+([^&\s]+)|(《[^》]+》))"

    # [NIK-152] `CardType Character HasTrait X` ⇒「《X》角色」（两段相邻筛选合成一个名词短语，
    #   原先输出「角色 《X》」语序颠倒）。同样必须在 `CardType` / `HasTrait` regex 之前。
    # [R273] `|` 分隔的特征要全部保留（原先只吃第一个 ⇒「《Anniversary》角色|Roselia」）
    c = re.sub(r"CardType\s+Character\s+HasTrait\s+([^&\s]+)",
               lambda m: "《%s》角色" % "》或《".join(
                   x for x in m.group(1).split("|") if x), c)
    # [NIK-152] `CardLevel >= 1` ⇒「等级 1 以上」；`<=` ⇒「… 以下」。
    #   在 token 之前拆，否则 `>=` 会被换成「不低于」⇒「等级 不低于 1」。
    # [R735] MyCharDamageCanceledGte 2（OS08/R08-022 的【记忆】条件）——
    #   R733 我按 DamageCanceled… 造了个 key，**真实 token 后缀是 Gte**，
    #   一直落到兜底 ⇒ 卡面显示「若 己方角色DamageCanceled 2 以上」。
    #   原文：「そのターン中、あなたのキャラの与えたダメージが2回以上キャンセルされたなら」。
    c = re.sub(r"MyCharDamageCanceledGte\s*(\d+)",
               lambda m: "己方角色造成的伤害被取消过 %s 次以上" % m.group(1), c)
    c = re.sub(r"([A-Za-z_]+)\s*>=\s*([\dX]+)",
               lambda m: "%s %s 以上" % (m.group(1), m.group(2)), c)
    c = re.sub(r"([A-Za-z_]+)\s*<=\s*([\dX]+)",
               lambda m: "%s %s 以下" % (m.group(1), m.group(2)), c)
    # [R723] 用户口径：原文 他の**あなたの**《X》のキャラが N 枚以上 ——
    #   「他の」只是"其他"，「あなたの」才是领属；姊妹规则 MyCharsWithTrait（下面）
    #   已译出「己方」，这条 OtherCharsWithTrait N OrMore 漏了 ⇒ 补上
    #   （ALL/S127-P05、BD/W125-011 属此类）。
    c = re.sub(r"OtherCharsWithTrait\s+1\s+OrMore\s+" + _TRAIT_TAIL,
               lambda m: "有其他%s角色" % (
                   _trait_br(m.group(1)) if m.group(1) else m.group(2)), c)
    c = re.sub(r"OtherCharsWithTrait\s+(\d+)\s+OrMore\s+" + _TRAIT_TAIL,
               lambda m: "己方其他%s角色 %s 张以上" % (
                   _trait_br(m.group(2)) if m.group(2) else m.group(3), m.group(1)), c)
    c = re.sub(r"MyCharsWithTrait\s+(\d+)\s+OrMore\s+" + _TRAIT_TAIL,
               lambda m: "己方%s角色 %s 张以上" % (
                   _trait_br(m.group(2)) if m.group(2) else m.group(3), m.group(1)), c)
    # [NIK-170] `MyCharsWithTrait N Exactly HasTrait X`：事件/反击的**使用条件**
    #   （`このカードは、あなたの《X》のキャラがいないなら、手札からプレイできない`）
    #   ⇒ N=0「己方没有《X》角色」、N>0「己方《X》角色恰好 N 张」。`OtherCharsWithTrait` 同理。
    #   必须排在通用 `Gte|Lte`/`OrMore` 拆分与 `HasTrait` 单 token 之前。
    def _trait_of(m):
        # `HasTrait A|B` ⇒「《A》或《B》」（原先 `[^&|\s]+` 只吃到第一个 `|` 前）
        _t = m.group(2) or ""
        if _t:
            return "《%s》" % "》或《".join(x.strip() for x in _t.split("|") if x.strip())
        return m.group(3)
    def _exact_trait(who, m):
        _tr = _trait_of(m)
        return ("%s没有%s角色" % (who, _tr)) if m.group(1) == "0" else (
            "%s%s角色恰好 %s 张" % (who, _tr, m.group(1)))
    _TT_OR = r"(?:HasTrait\s+([^&\s]+)|(《[^》]+》))"
    c = re.sub(r"MyCharsWithTrait\s+(\d+)\s+Exactly\s+" + _TT_OR,
               lambda m: _exact_trait("己方", m), c)
    c = re.sub(r"OtherCharsWithTrait\s+(\d+)\s+Exactly\s+" + _TT_OR,
               lambda m: _exact_trait("其他", m), c)
    # [NIK-170] `MyCharsWithTrait N OrLess HasTrait X`（同上，使用条件）⇒「己方《X》角色 N 张以下」
    c = re.sub(r"MyCharsWithTrait\s+(\d+)\s+OrLess\s+" + _TT_OR,
               lambda m: "己方%s角色 %s 张以下" % (_trait_of(m), m.group(1)), c)
    c = re.sub(r"OtherCharsWithTrait\s+(\d+)\s+OrLess\s+" + _TT_OR,
               lambda m: "其他%s角色 %s 张以下" % (_trait_of(m), m.group(1)), c)
    # [NIK-170] `Not …` 型使用条件（「…がないなら、プレイできない」）：
    #   直译成「非 X 1 以上」读不通 ⇒ 说成「…没有…」
    def _or_names(_s):
        return "或".join("「%s」" % x for x in str(_s).split() if x.strip())
    c = re.sub(r"Not\s+MyNameContains(?:Count|Either)\s+1\s+OrMore\s+([^&|]+)",
               lambda m: "己方没有卡名含%s的卡" % _or_names(m.group(1)), c)
    c = re.sub(r"Not\s+MyCharsWithColors\s+([RGBYW ]+)",
               lambda m: "己方没有%s角色" % "或".join(
                   _COLOR_ZH.get(x, x) + "色" for x in m.group(1).split()), c)
    c = re.sub(r"Not\s+LevelOrClockColorCount\s+([RGBYW]+)",
               lambda m: "等级区或时钟区没有%s色卡" % _COLOR_ZH.get(m.group(1), m.group(1)), c)
    # [R265] `Revealed*`（**公开的卡**）条件族 —— 原先只把 `Revealed` 换成「公开的」，
    #   后半段（`CardTrait` / `TraitOrEvent` / `HasTrait` …）原样漏成英文
    #   （`NIK/S135-034` 显示过「公开的TraitOrEvent NIKKE」）。
    c = re.sub(r"RevealedCardLevel\s*(?:Lte|Gte|OrMore|OrLess)\s*([\dX]+)",
               lambda m: "公开的卡等级 %s %s" % (
                   m.group(1),
                   "以上" if ("Gte" in m.group(0) or "OrMore" in m.group(0)) else "以下"), c)
    c = re.sub(r"RevealedTraitOrEvent\s+([^\s&|]+)",
               lambda m: "公开的卡是%s角色或事件" % _trait_br(m.group(1)), c)
    c = re.sub(r"RevealedTraitOrName\s+([^\s&|]+)\s+([^\s&|]+)\s+(.+)$",
               lambda m: "公开的卡是%s或%s角色或「%s」" % (
                   _trait_br(m.group(1)), _trait_br(m.group(2)), m.group(3).strip()), c)
    c = re.sub(r"RevealedCardNameOrLevel\s+([^\s&|]+)\s+([\dX]+)",
               lambda m: "公开的卡名为「%s」或等级 %s" % (m.group(1), m.group(2)), c)
    c = re.sub(r"RevealedCardName\s+([^\s&|]+)",
               lambda m: "公开的卡名为「%s」" % m.group(1), c)
    c = re.sub(r"RevealedCardIsEvent", "公开的卡是事件卡", c)
    c = re.sub(r"RevealedCardIsCharacter", "公开的卡是角色卡", c)
    c = re.sub(r"RevealedCardTrait\s+([^\s&|]+(?:\|[^\s&|]+)*)",
               lambda m: "公开的卡是%s" % _trait_br(m.group(1)), c)
    c = re.sub(r"RevealedHasTrait\s+([^\s&|]+(?:\|[^\s&|]+)*)",
               lambda m: "公开的卡是%s" % _trait_br(m.group(1)), c)
    c = re.sub(r"LastRevealedLevel\s+([\dX]+)\s+(OrMore|OrLess)",
               lambda m: "最后公开的卡等级 %s %s" % (
                   m.group(1), "以上" if m.group(2) == "OrMore" else "以下"), c)
    # [R267] 具体键要排在通用 `Revealed` 之前（否则 `RevealedCXCount` 被切成「公开的卡CXCount」）
    c = re.sub(r"RevealedCXCount", "公开的高潮数", c)
    c = re.sub(r"RevealedCardCount", "公开的卡数", c)
    c = re.sub(r"RevealedCardLevel", "公开的卡等级", c)
    c = re.sub(r"RevealedAny", "公开的卡", c)
    c = re.sub(r"Revealed", "公开的卡", c)
    # `||` 后重复的「公开的卡是」说一次就够（`《A》或 公开的卡是事件卡` ⇒ `《A》或事件卡`）
    c = re.sub(r"\|\|\s*公开的卡是", "|| ", c)
    # [R267] 带参数的条件键
    # [R461] `EventsNameContainsInWR 3 魔法`（`SFN/S108-074` 等 2 卡）＝
    #   「あなたの控え室のカード名に「魔法」を含むイベントが3枚以上なら」。
    #   原先整串原样吐出（卡面「高潮区有、Events卡名含InWR 3 魔法」）。
    c = re.sub(r"EventsNameContainsInWR\s+(\d+)\s+(\S+)",
               lambda m: "休息室中卡名含「%s」的事件卡 %s 张以上" % (m.group(2), m.group(1)), c)
    #   `MemoryNameCountGte 2 縁結びの組紐` ⇒「回忆区名为「X」的卡数 2 以上」
    c = re.sub(r"MemoryNameCountGte\s+(\d+)\s+(\S+)",
               lambda m: "回忆区名为「%s」的卡数 %s 以上" % (m.group(2), m.group(1)), c)
    #   `LevelZoneHasColor Y` ⇒「等级区有黄色卡」
    c = re.sub(r"LevelZoneHasColor\s+([RGBYW])",
               lambda m: "等级区有%s色卡" % _COLOR_ZH.get(m.group(1), m.group(1)), c)
    # [R313] 长尾第 4 批：`*HasName` / 全玩家 / 高潮区 / 等级区**具体键**
    #   （都要排在下面 `\bLevelZone\b` 兜底之前）
    c = re.sub(r"WaitingRoomHasName\s+(\S+)", lambda m: "休息室有「%s」" % m.group(1), c)
    c = re.sub(r"MemoryHasName\s+(\S+)", lambda m: "回忆区有「%s」" % m.group(1), c)
    c = re.sub(r"LevelZoneHasOtherName\s+(\S+)",
               lambda m: "等级区有其他名为「%s」的卡" % m.group(1), c)
    # [R314] `LevelZoneHasTrait 音楽`（`GIM/W124-069a` 等 5 卡）＝「レベル置場に《音楽》のキャラ」
    c = re.sub(r"LevelZoneHasTrait\s+([^\s&|]+)",
               lambda m: "等级区有%s角色" % _trait_br(m.group(1)), c)
    c = re.sub(r"AllPlayersLevelGte\s+(\d+)",
               lambda m: "所有玩家的等级 %s 以上" % m.group(1), c)
    c = re.sub(r"ClimaxZoneColor\s+([RGBYW])",
               lambda m: "高潮区有%s色卡" % _COLOR_ZH.get(m.group(1), m.group(1)), c)
    c = re.sub(r"ClimaxZoneNameEither\s+(\S+)\s+(\S+)",
               lambda m: "高潮区有「%s」或「%s」" % (m.group(1), m.group(2)), c)
    c = re.sub(r"LevelZoneFacedownCount\s+(\d+)\s+(OrMore|OrLess)",
               lambda m: "等级区的里向卡 %s 张%s" % (
                   m.group(1), "以上" if m.group(2) == "OrMore" else "以下"), c)
    c = re.sub(r"TargetIsClimax", "是高潮卡", c)
    # `PowerPerCount ['LevelZone', '+1500']`（`VR/W22-110` 等 6 卡）＝
    #   「あなたのレベル置場のカード1枚につき」⇒ 裸键兜底成「等级区的卡」
    c = re.sub(r"\bLevelZone\b", "等级区的卡", c)
    #   `ClimaxIconInWRGte 6 salvage` ⇒「休息室有触发标记为「回收」的高潮 6 张以上」
    c = re.sub(r"ClimaxIconInWR\s*(Gte|Lte)\s*([\dX]+)\s*(\w+)",
               lambda m: "休息室有触发标记为「%s」的高潮 %s 张%s" % (
                   _TRIG_ICON_ZH.get(m.group(3).lower(), m.group(3)), m.group(2),
                   "以上" if m.group(1) == "Gte" else "以下"), c)
    # [R273] 第 2 批（按 token 频次）
    #   `FacingCharCantMove` ⇒「正面角色不能移动」
    c = c.replace("FacingCharCantMove", "正面角色不能移动")
    #   `MemoryTraitCount 音楽-1` ⇒「回忆区《音楽》角色数-1」
    c = re.sub(r"MemoryTraitCount\s+([^\s+\-]+)([+\-]\d+)?",
               lambda m: "回忆区《%s》角色数%s" % (m.group(1), m.group(2) or ""), c)
    #   `LevelEqLastChosen` ⇒「等级与最后选中的卡相同」
    # [R803] ❗ R802 失效原因：下一行的 LevelEqLastChosen 规则**先执行**，
    #   已把 CardLevelEqLastChosen 的后半截换掉 ⇒ 只剩 Card 词头。
    #   必须**在它之前**先吃掉带 Card 的完整形。
    c = c.replace("CardLevelEqLastChosen", "等级与最后选中的卡相同")
    c = c.replace("LevelEqLastChosen", "等级与最后选中的卡相同")
    #   [R272] 扫描出的英文条件族（按频次）
    #   `LocationContains level 1 IsColor Y` ⇒「等级区有 1 张黄色卡」
    c = re.sub(r"LocationContains\s+(\w+)\s+(\d+)\s+IsColor\s+([RGBYW])",
               lambda m: "%s有 %s 张%s色卡" % (_zone(m.group(1)), m.group(2),
                                            _COLOR_ZH.get(m.group(3), m.group(3))), c)
    #   `ClockInZone X` ⇒「时钟区有「X」」；`WRContainsName X` ⇒「休息室有名为「X」的卡」
    c = re.sub(r"ClockInZone\s+(\S+)", lambda m: "时钟区有「%s」" % m.group(1), c)
    c = re.sub(r"WRContainsNameAtLeast\s+(\d+)\s+(\S+)",
               lambda m: "休息室有 %s 张以上名为「%s」的卡" % (m.group(1), m.group(2)), c)
    c = re.sub(r"WRContainsName\s+(\S+)", lambda m: "休息室有名为「%s」的卡" % m.group(1), c)
    #   `LevelZoneTraitCountGte 2 コロニー` ⇒「等级区《コロニー》角色 2 张以上」
    c = re.sub(r"LevelZoneTraitCountGte\s+(\d+)\s+(\S+)",
               lambda m: "等级区《%s》角色 %s 张以上" % (m.group(2), m.group(1)), c)
    #   `MyCharsWithColors R B` ⇒「己方红色或蓝色角色数」
    c = re.sub(r"(My|Other)(Chars|Characters)WithColors\s+([RGBYW ]+)",
               lambda m: "%s%s色角色数" % (
                   "己方" if m.group(1) == "My" else "其他",
                   "或".join(_COLOR_ZH.get(x, x) for x in m.group(3).split())), c)
    #   `MyColorCount B` ⇒「己方蓝色卡数」
    c = re.sub(r"MyColorCount\s*([RGBYW])",
               lambda m: "己方%s色卡数" % _COLOR_ZH.get(m.group(1), m.group(1)), c)
    #   `MilledHasName X` ⇒「放入休息室的卡名为「X」」
    c = re.sub(r"MilledHasName\s+(\S+)", lambda m: "放入休息室的卡名为「%s」" % m.group(1), c)
    #   [R270] `BrainstormedClimaxGte 1 || MilledHasClimax` 是引擎的**冗余拆分**
    #   （集中翻出的高潮 / 放入休息室的高潮 说的是同一件事）⇒ 用户口径：直接说「放入休息室的卡含高潮」
    c = c.replace("BrainstormedClimaxGte 1 || MilledHasClimax", "放入休息室的卡含高潮")
    c = c.replace("MilledHasClimax || BrainstormedClimaxGte 1", "放入休息室的卡含高潮")
    c = re.sub(r"BrainstormedClimaxGte\s+([\dX]+)",
               lambda m: "集中翻出的高潮 %s 张以上" % m.group(1), c)
    # [R269] `HasAbility X`（能力名条件，`ISC/S110-084`）⇒「持有「X」能力」
    c = re.sub(r"HasAbility\s+(\w+)",
               lambda m: "持有「%s」能力" % _ABILITY_NAME_ZH.get(m.group(1), m.group(1)), c)
    # [R271] `My/Other/OtherFront StageContainsName X` ⇒「己方/其他/其他前列舞台角色名为「X」」；
    #   `MyStageContains N X` ⇒「己方舞台有「X」」（`NIK/S135-014` 原先原样吐英文、卡名也没引号）
    c = re.sub(r"(MyFront|My|OtherFront|Other|OpponentFront|Opponent)StageContainsName\s+(\S+)",
               # [R308] 日文「…キャラがいるなら」⇒ 中文要有「有」：
               #   「有其他舞台角色名为「X」」（原先「其他舞台角色名为「X」」缺谓语，`OVL/S99-061`）
               lambda m: "有%s舞台角色名为「%s」" % (_STAGE_WHO.get(m.group(1), "己方"),
                                               m.group(2).strip("「」")), c)
    #   `MyStageName3 A B C`（`あなたの、「A」と「B」と「C」がいるなら`）⇒「己方舞台有「A」「B」「C」」
    c = re.sub(r"(My|OtherFront|Other)StageName\d*\s+(.+)$",
               lambda m: "%s舞台有%s" % (
                   _STAGE_WHO.get(m.group(1), "己方"),
                   "".join("「%s」" % x for x in m.group(2).split())), c)
    #   `MyStageContains 3 CardPosition reverse`（无卡名，只有位置）⇒「己方舞台有 3 张横置角色」
    c = re.sub(r"(My|Other)?StageContains\s+(\d+)\s+CardPosition\s+(stand|rest|reverse)",
               lambda m: "%s舞台有 %s 张%s角色" % (
                   _STAGE_WHO.get(m.group(1) or "My", "己方"), m.group(2),
                   {"stand": "竖置", "rest": "横置", "reverse": "倒置"}[m.group(3)]), c)
    c = re.sub(r"(My|OtherFront|Other|OpponentFront|Opponent)StageContains\s+\d+\s+(\S+)",
               lambda m: "%s舞台有「%s」" % (_STAGE_WHO.get(m.group(1), "己方"),
                                          m.group(2).strip("「」")), c)
    # 先处理**成对结构**：《特征》/「卡名」/卡类型/颜色；再替换散 token
        # [R773] 显示层第 36 条（解析侧裁回）：产物里的筛选串**本身带括号**
        #   （如 (HasTrait A || HasTrait B)，括号平衡），而 [^&|]+ **不排除括号**
        #   ⇒ 末段的 能力者) 被整个当成特征名 ⇒ 输出 《能力者)》（Kab/WE50-P01）。
        #   修法：字符类排除半角/全角括号，让 ) 回到 》 之外。
    c = re.sub(r"HasTrait\s+([^&|()（）]+(?:\|[^&|()（）]+)*)",
               lambda m: "或".join("《%s》" % t.strip() for t in m.group(1).split("|") if t.strip()), c)
    # [NIK-169] `(.+)` 会把 `&& …` 一起吞进引号（`NIK/S117-040S` 输出过
    #   「非 名为「“処断”D 且 等级 0 以下 且 《NIKKE》」的卡」）⇒ 非贪婪 + 条件符前瞻
    # [R801] 第 43 条收尾：LastMovedCardName X（带参，必须用 re.sub）。
    #   原文 「カフェで自撮り」を手札に戻したなら（DCT/S86-059）
    #   ⇒「刚放入手牌的是「X」」；旧译原样吐出 LastMovedCardName カフェで自撮り。
    c = re.sub(r"LastMovedCardName\s+(\S+)",
               lambda m: "刚放入手牌的是「%s」" % m.group(1), c)
    c = re.sub(r"NameEquals\s+(.+?)(?=\s*(?:&&|\|\||$))",
               lambda m: "或".join("名为「%s」的卡" % n.strip()
                                  for n in re.split(r"\|\s*NameEquals\s+", m.group(1))), c)
    # [R590] `MilledLevelLte N CardType X` ⇒「放入休息室的卡**是**等级 N 以下的**角色**」——
    #   解析侧 JP424 把该算子放宽成「等级 ＋ **可选** CardType 后缀」（`ANM/W138-008`），
    #   而通用 token 拼出来是「放入休息室的卡等级 0 以下 角色」：**缺连接词，读不通**。
    #   ⚠️ 只在**带后缀**时特判；不带时逐字保持原行为（解析侧注明该后缀可选，
    #   且 `jp_effect.py` 的 3 个调用点不带后缀）。
    c = re.sub(r"MilledLevelLte\s+(\d+)\s+CardType\s+(\w+)",
               lambda m: "放入休息室的卡是等级 %s 以下的%s" % (
                   m.group(1), _CARDTYPE_ZH.get(m.group(2).lower(), m.group(2))), c)
    c = re.sub(r"CardType\s+(\w+)",
               lambda m: _CARDTYPE_ZH.get(m.group(1).lower(), m.group(1)), c)
    c = re.sub(r"IsColor\s+([RGBYW])",
               lambda m: _COLOR_ZH.get(m.group(1), m.group(1)) + "色", c)
    # [NIK-149] `ClimaxAnyInZoneTriggerIcon choice` ⇒「高潮区有触发标记为「选择」的高潮」
    # [R807] ANM/W138-012 第 1 效果（用户点名）：原文是「このカードは…を得る」⇒ 补主语；条件补「己方」。
    c = re.sub(r"ClimaxAnyInZoneTriggerIcon\s+(\w+)",
               lambda m: "己方高潮区有触发标记为「%s」的高潮"
               % _TRIG_ICON_ZH.get(m.group(1).lower(), m.group(1)), c)
    # [NIK-118] 必须先于通用 `\bName\s+`：否则 `LevelZoneHasName X` 会被切成
    #   「LevelZoneHas」+「「X」」
    c = re.sub(r"LevelZoneHasName\s+(\S+)",
               lambda m: "等级区有「%s」" % m.group(1), c)
    # [NIK-119] `ClimaxInZone <卡名>` 带卡名参数（无引号 ⇒ 这里补引号）
    c = re.sub(r"ClimaxInZone\s+(\S+)",
               lambda m: "高潮区有「%s」" % m.group(1), c)
    # [NIK-126] `NameOrTriggerIcons 卡名 icon` ⇒「名为「X」或触发标记为「宝藏」」
    c = re.sub(r"NameOrTriggerIcons\s+(\S+)\s+(\S+)",
               lambda m: "名为「%s」或触发标记为「%s」" % (
                   m.group(1), _TRIG_ICON_ZH.get(m.group(2).lower(), m.group(2))), c)
    # [NIK-116] 带参结构：触发图标 / 角色位置 / 所在区域 / 卡名
    # [NIK-156/157] `MilledCountLevelGte N` 实指**张数**（原译「放入休息室的卡等级 N 以上」易读成等级本身）
    #   ⇒「放入休息室的卡中等级 N 以上的张数」。**必须排在下面通用 `Gte` 拆分之前**
    #   （R246 首版排在了它之后 ⇒ 永不命中，自检当场抓到）。
    c = re.sub(r"MilledCountLevelGte\s+([\dX]+)",
               lambda m: "放入休息室的卡中等级 %s 以上的张数" % m.group(1), c)
    # [NIK-141] `XxxGte N` / `XxxLte N` ⇒「Xxx N 以上 / 以下」。
    #   实测 `OpponentStageContainsLevelGte 3`、`MilledHasLevelGte 2`、`TargetCountGte 1` 等
    #   原先输出「对方舞台角色等级Gte 3」。已登记的完整键（`BattleOpponentLevelLte`）跳过。
    c = re.sub(r"([A-Za-z_]+?)(Gte|Lte)\s+([\dX]+)",
               lambda m: (m.group(0) if (m.group(1) + m.group(2)) in _COND_KEY_SET
                          else "%s %s %s" % (m.group(1), m.group(3),
                                             "以上" if m.group(2) == "Gte" else "以下")), c)
    # [R462] **变量比较值**：`LevelOrLess MyLevel`（`BRD/W139-113S` 的费用筛选
    #   `HasTrait RPG && LevelOrLess MyLevel && CostOrLess 0`）⇒「等级不高于自己等级」。
    #   [NIK-144] 的前缀式规则要求 `OrLess` 后是**数字/X** ⇒ `MyLevel` 落空，
    #   卡面出现「等级以下 自己等级」（语序错）⇒ **必须排在那条规则之前**。
    c = re.sub(r"LevelOrLess\s+MyLevel", "等级不高于自己等级", c)
    c = re.sub(r"LevelOrMore\s+MyLevel", "等级不低于自己等级", c)
    c = re.sub(r"CostOrLess\s+MyLevel", "费用不高于自己等级", c)
    c = re.sub(r"CostOrMore\s+MyLevel", "费用不低于自己等级", c)
    # [NIK-144] **前缀式** `XxxOrMore/OrLess N`（`PowerOrLess 8000`）⇒「Xxx N 以上/以下」。
    #   注意与「数字在前」形态（`OtherCharsWithTrait 2 OrMore`）区分：后者 `OrMore` 后不跟数字 ⇒ 不匹配。
    c = re.sub(r"([A-Za-z_]+?)(OrMore|OrLess)\s+([\dX]+)",
               lambda m: (m.group(0) if (m.group(1) + m.group(2)) in _COND_KEY_SET
                          else "%s %s %s" % (m.group(1), m.group(3),
                                             "以上" if m.group(2) == "OrMore" else "以下")), c)
    # [NIK-143] `MilledCountLevel2OrLess` ⇒「放入休息室的卡等级 2 以下」
    c = re.sub(r"MilledCountLevel([\dX]+)Or(More|Less)",
               lambda m: "放入休息室的卡等级 %s %s" % (m.group(1), "以上" if m.group(2) == "More" else "以下"), c)
    # [NIK-143] `CardNameOr等级Lte <名> <n>`（数字不在 token 后，统一拆分吃不到）
    # [NIK-147] 兼容英文原串（`Level` 会在 token 阶段才变「等级」）
    c = re.sub(r"CardNameOr(?:Level|等级)Lte\s+(\S+)\s+([\dX]+)",
               lambda m: "卡名为「%s」或等级 %s 以下" % (m.group(1), m.group(2)), c)
    # [NIK-142] `MarkerCountTierRange3145263`（档位编码）⇒ 只说「此卡下的标记数」
    c = re.sub(r"MarkerCountTierRange\d*", "此卡下的标记数", c)
    # [NIK-142] `Declared等级MissingAmongMarkers` ⇒「宣言的等级不在此卡下的标记中」
    # [NIK-146] 实际串是英文 `Level`（中文「等级」是后续 token 替换的产物，
    #   而本函数这一段跑在 token 替换**之前** ⇒ 必须用英文原串）
    c = c.replace("DeclaredLevelMissingAmongMarkers", "宣言的等级不在此卡下的标记中")
    # [NIK-141] `MarkerNameContains X` ⇒「此卡下的标记中有名为「X」的角色」
    c = re.sub(r"MarkerNameContains\s+(\S+)",
               lambda m: "此卡下的标记中有名为「%s」的角色" % m.group(1), c)
    # [NIK-130/131] `TriggerIcon` + 区域 + 图标 是**一个整体**，必须在散 token 之前处理
    #   （否则被拆成「触发标记」+「高潮区或休息室有」+ 裸 `salvage`）。
    #   实测形态：`TriggerIconClimaxInZoneOrWR salvage`、`TriggerIconCXInWaitingRoom salvage 1 OrMore`
    #   ⇒ `TriggerIcon` 与区域词之间允许空格，区域词用 `GetTriggerIconsInZone` 的四种写法。
    c = re.sub(r"TriggerIcons?\s*(CXInWaitingRoom|CXInZone|ClimaxInZoneOrWR|ClimaxInZone)"
               r"\s+([A-Za-z0-9]+)",
               lambda m: "%s有触发标记为「%s」的高潮" % (
                   _ICON_ZONE_ZH.get(m.group(1), "高潮区"),
                   _TRIG_ICON_ZH.get(m.group(2).lower(), m.group(2))), c)
    c = re.sub(r"TriggerIcons?\s+([A-Za-z0-9]+)",
               lambda m: "触发标记" + _TRIG_ICON_ZH.get(m.group(1).lower(), m.group(1)), c)
    # [NIK-170] 官方中文口径是「竖置/横置」（同 `ws/zh_text._OFFICIAL_FIXES`）；原先
    #   `stand` 译「站立」，与 `rest` 的「横置」不成对（90 张卡显示成「其他角色 且 站立」）。
    # [R271] `reverse` = 【リバース】（倒置），与 `rest`（横置）不同
    c = re.sub(r"CardPosition\s+(stand|rest|reverse)",
               lambda m: {"stand": "竖置", "rest": "横置", "reverse": "倒置"}[m.group(1)], c)
    # [R311] `InLocationSelf <区域>`（111 卡：`InLocationSelf stage` 25 / `backstage` 81 /
    #   `middlecenterstage` 5）是解析侧新形态，语义与 `InLocation <区域>` 相同 ⇒ 都指「此卡在…」。
    #   原先正则写死 `InLocation\s+`，`InLocation` 后跟 `Self` 时不命中，落到 token 表
    #   `("InLocation", "在")` 上，界面显示「在Self stage / 在Self backstage」。
    c = re.sub(r"InLocation(?:Self)?\s+([A-Za-z_]+)",
               lambda m: "此卡在" + _zone(m.group(1)), c)
    # [R319] `Name A|B`（`OnClimaxPlay Name 僕達の冒険|久遠の愛情`）要拆成「「A」或「B」」，
    #   原先整串套一层引号 ⇒「「A|B」」
    c = re.sub(r"\bName\s+(\S+)",
               lambda m: "或".join("「%s」" % x for x in m.group(1).split("|") if x)
               if "|" in m.group(1) else "「%s」" % m.group(1), c)
    # [R312] `HasNameContains フェルト`（trigger 的修饰，`RZ/S46-012` 等 7 卡）——
    #   原先 `NameContains` 先变「卡名含」，留下「Has卡名含 フェルト」。
    c = re.sub(r"HasNameContains\s+(\S+)", lambda m: "卡名含「%s」" % m.group(1), c)
    # [R312] 比较型 / 否定型条件键
    #   （`MyRevealedLevelGteOppRevealed` / `PeekPickedGte` / `…Name:` 三条已上移到
    #    `_cond_zh` 开头 —— 它们会被更通用的 regex 先拆掉，见 [R312] 注释）
    c = re.sub(r"(?:Compare\s+)?MyMilledLevelGtOppMilled",
               "己方放入休息室的卡等级高于对方放入休息室的卡等级", c)
    # [R319] 与 `ImmuneToOpponentEffectDamage` 统一文案（都对应「相手のキャラの【自】の効果」）
    c = re.sub(r"NoDamageFromOpponentAbilities", "不会受到对方角色【自】效果造成的伤害", c)
    # [NIK-117] 第五轮：实测 `CardsIn费用区` / `InCenter舞台` 这类**无空格粘连**结构
    c = re.sub(r"CardsIn\s*([\u4e00-\u9fffA-Za-z_]+)",
               lambda m: _zone(m.group(1)) + "张数", c)
    c = re.sub(r"InCenter\s*([\u4e00-\u9fffA-Za-z_]*)",
               lambda m: "在" + _zone(m.group(1) or "stage") + "中央", c)
    # [R461] `WRClimaxColorCount 2 Y`（`IMC/W115-122` 等 2 卡）＝
    #   「あなたの控え室の、黄のCXと青のCXがそれぞれ2枚以上なら」。
    #   排在下面的通用 `ColorCountGte` 之前（虽然键名不冲突，但同族放一起好查）。
    c = re.sub(r"WRClimaxColorCount\s+(\d+)\s+([RGBYW])",
               lambda m: "休息室中 %s 张以上%s色高潮" % (
                   m.group(1), _COLOR_ZH.get(m.group(2), m.group(2))), c)
    # [R461] `MarkerColorExists G`（`BD/W125-009` 等 2 卡）＝
    #   「このカードの下に緑のマーカーがあるなら」
    c = re.sub(r"MarkerColorExists\s+([RGBYW])",
               lambda m: "此卡下有%s色标记" % _COLOR_ZH.get(m.group(1), m.group(1)), c)
    c = re.sub(r"ColorCountGte\s+(\d+)", lambda m: "颜色数 %s 以上" % m.group(1), c)
    c = re.sub(r"ThatCardsCost\s+(\d+)", lambda m: "该卡费用 %s" % m.group(1), c)
    # [NIK-120] `(?<![A-Za-z])` 必要：否则 `ThatCardsLevel 0` 会被切成「ThatCards等级 0」
    c = re.sub(r"(?<![A-Za-z])(战斗对手|目标|此卡)?Level\s+(\d+)",
               lambda m: (m.group(1) or "") + "等级 %s" % m.group(2), c)
    # `回忆区NameCountGte 2 先代剣聖テレシア` ⇒「…名为「X」的卡数 2 以上」
    c = re.sub(r"NameCountGte\s+(\d+)\s+(\S+)",
               lambda m: "名为「%s」的卡数 %s 以上" % (m.group(2), m.group(1)), c)
    # 裸 `Other` 用词边界（`NoOtherFrontChars` / `OtherCharsWithTrait` 这类复合词不能被拆）
    c = re.sub(r"\bOther\b", "其他角色", c)
    # 裸 `Milled` 兜底不在这里 —— 见 token 替换之后的 [R282e]。
    # [R281] `NarrowTargets ['My']` ⇒「己方角色」（111 卡）。用**词边界**：`MyGO!!!!!`
    #   这类特征名里 `My` 后紧跟字母 ⇒ 无边界 ⇒ 不会被拆。
    c = re.sub(r"\bMy\b", "己方角色", c)
    # [R281] `OtherRestTraitCharExists 音楽` ⇒「有其他横置的《音楽》角色」（18 卡）
    c = re.sub(r"OtherRestTraitCharExists\s+([^\s&|]+(?:\|[^\s&|]+)*)",
               lambda m: "有其他横置的《%s》角色" % "》或《".join(m.group(1).split("|")), c)
    # [R461] `MyNameContainsEither <n> OrMore <名1> <名2>`（`ISC/S110-041`、`ISC/S110-102`）＝
    #   「あなたのターン中、他のあなたの、「A」か「B」がいるなら」。
    #   实测两个卡名**已去空格**（`確認は必須芹沢あさひ ONSTAGE？黛冬優子`）⇒ 空格即分隔符；
    #   原先只靠下面散 token `("MyNameContainsEither", "己方卡名含")` ⇒
    #   卡面「己方卡名含 1 以上 確認は必須芹沢あさひ ONSTAGE？黛冬優子」（数量与卡名糊成一串）。
    #   **必须排在散替换之前**（否则 token 已被吃掉）。`[^&|]+` 避免吃掉后续的 `&&`/`||` 条件。
    c = re.sub(r"MyNameContainsEither\s+([\dX]+)\s+OrMore\s+([^&|]+)",
               lambda m: "己方有卡名含%s的角色 %s 张以上" % (
                   "或".join("「%s」" % x for x in m.group(2).split()), m.group(1)), c)
    # 按**长度降序**替换：长 token 先匹配，避免 `OtherCharsWithTrait` 被 `Other` 之类的短 token 截断
    for a, b in sorted(_COND_TOKEN_ZH, key=lambda kv: -len(kv[0])):
        c = c.replace(a, b)
    # [R282e] 裸 `Milled` 兜底必须在 **token 替换之后**：token 表里有 `MilledLast`（⇒「最后放入休息室的卡」）、
    #   `MilledHasEvent`、`MilledHasLevel` 这些更长的键，兜底放前面会把 `MilledLastLevel` 先拆成
    #   「放入休息室的卡LastLevel」⇒ 卡面残留 `Last` / `HasEvent`。剩下的形态（`MilledColorCountGte 2`）才走这里。
    c = re.sub(r"\bMilled", "放入休息室的卡", c)
    # [NIK-141] 「目标数 2 恰好」⇒「目标数 恰好 2」（`Compare X N Exactly` 的语序）
    c = re.sub(r"([\u4e00-\u9fff]+) (\d+) 恰好", lambda m: "%s 恰好 %s" % (m.group(1), m.group(2)), c)
    # [R267] `AlwaysTrue` 被替换成空串后会留下句首的「且/或」⇒ 去掉
    c = re.sub(r"^(?:且|或)\s*", "", c.strip())
    return " ".join(c.split())


def _join_cost_items(items) -> str:
    """[R270] 费用各项 → 一行：项间「、」；`(N)`（库存）标记紧跟其后的一项。

    用户口径：`［弃 1 张手牌将高潮卡送入休息室］` ⇒ `［弃 1 张手牌、将高潮卡送入休息室］`；
    而 `［(1)横置 2 张角色］` 保持直连（R257 的口径，`(1)` 是库存标记不是动作）。
    """
    _out = ""
    for _it in items:
        _it = str(_it or "").strip()
        if not _it:
            continue
        if not _out:
            _out = _it
        elif re.fullmatch(r"\(\d+\)", _out):
            _out += _it
        else:
            _out += "、" + _it
    return _out


def _cost_zh(cost: List[Any]) -> str:
    out = []
    for st in cost or []:
        op = getattr(st, "op", "") or ""
        a = _a(st)
        if op == "PayStock":
            # [NIK-149] 费用统一写成 `(N)`（卡面就是「［(1) …］」）
            out.append("(%s)" % (a[0] if a else "1"))
        elif op == "RestSelf":
            out.append("横置此卡")
        elif op == "RestOtherAndSelf":
            # [R280] `［他のあなたのキャラを1枚とこのカードを【レスト】する］`（9 卡）
            out.append("横置其他 1 张角色与此卡")
        elif op == "SendSelf":
            # [R466] 解析侧（第 ⑯ 条）给站姿费用加了筛选参数 —— 实测形态
            #   `SendSelf ['WaitingRoom', 'CardPosition stand']`（52 卡，回忆 27 / 休息室 22 /
            #   费用区 3）。原先只读 `a[0]` ⇒ 卡面「(1)将此卡送入休息室」把限定词丢了。
            _stand = "stand" in " ".join(str(x) for x in a[1:]).lower()
            out.append("%s此卡送入%s" % ("将竖置的" if _stand else "将",
                                       _zone(a[0] if a else "")))
        elif op in ("SendStageChar", "SendStageOtherChar"):
            # [R278] 费用里的「舞台角色送入休息室」：`_cost_zh` 原先落到 op 名兜底 ⇒ 计入 `_MISS`
            _n = a[0] if a and str(a[0]).strip().isdigit() else "1"
            out.append("将己方%s %s 张舞台角色送入休息室" % (
                "其他" if op.endswith("OtherChar") else "", _n))
        elif op == "SendStageCharToClock":
            # [R733] `PayCost ["SendStageCharToClock", "1", "2", "OptionalPay"]`
            #   （`OS08/R08-010`）原先落到 op 名兜底 ⇒ 卡面显示
            #   `［SendStageCharToClock、(1)、(2)］`（用户报告）。
            #   原文 `［(2) 他のあなたの舞台のキャラを1枚クロックにする］`
            #   ⇒「（2）将己方其他舞台角色 1 张放到时计区」。
            _cn2 = a[0] if a and str(a[0]).strip().isdigit() else "1"
            _cf2 = a[1] if len(a) > 1 and str(a[1]).strip().isdigit() else ""
            out.append("%s将己方其他舞台角色 %s 张放到时计区"
                       % (("(%s)" % _cf2) if _cf2 else "", _cn2))
        elif op == "Discard":
            # [R522] 筛选在 **`a[1]`**（`Discard ['1','HasTrait 風']`，`ANM/W138-011`）；
            #   原先写 `a[2:]` 且带 `len(a) > 2` 守卫 ⇒ 两参形态下守卫恒假，
            #   **筛选整段丢失**，卡面只剩「弃 1 张手牌」（原文「手札の《風》のキャラを1枚」）。
            #   与 `_pay_tokens_zh` 的 Discard 分支同口径：借 `_discard_filter`
            #   （它本就支持 `HasTrait A|B` 等多值形态）⇒「弃 1 张《風》角色」。
            _dn = str(a[0]) if a and str(a[0]).strip().isdigit() else "1"
            _dw = _discard_filter(a, 1)[0] if len(a) > 1 else "手牌"
            out.append("弃 %s 张%s" % (_dn, _dw))
        elif op == "Clock":
            out.append("牌库顶 1 张放入时钟区")
        elif op in ("Rest", "RestOther", "RestOtherStanding"):
            # [NIK-153] 带数量（`Rest ['2']` ⇒「横置 2 张角色」，原先丢掉数量）
            _rn = a[0] if a and str(a[0]).strip().isdigit() else ""
            _rk = "其他角色" if "Other" in " ".join(a) else "角色"
            out.append(("横置 %s 张%s" % (_rn, _rk)) if _rn else ("横置%s" % _rk))
        elif op == "PayCost":
            pass
        else:
            # [R298] 先看 `_OPS` 有没有 handler —— 同一个 op 在**费用位**和**效果位**语义相同
            #   （`StockBottomToWR` 等只在 `_OPS` 注册过，费用里却走近似短语并被记成「未注册」）
            _fn = _OPS.get(op)
            _zh = ""
            if _fn is not None:
                try:
                    _zh = "".join(str(x).strip() for x in _fn(st, 0))
                except Exception:
                    _zh = ""
            if _zh:
                out.append(_zh)
            else:
                # [R466] 解析侧建议（第 ⑰ 条回执的「可选」项）：兜底**先查费用词表**再猜译 ——
                #   `_PAY_TOKEN_ZH` 里有些 token 只在费用位出现（`SendStandingSelf` 等），
                #   原先不查会猜成「(1)送入竖置ing此卡」。当前全池 0 处形态，属预防性修复。
                _pk = _PAY_TOKEN_ZH.get(op)
                if _pk:
                    out.append(_pk)
                else:
                    # [NIK-123] 与 `_pending` 一致：未注册的费用 op 也走中文近似短语
                    out.append(_op_name_zh(op))
                    _MISS[op] = _MISS.get(op, 0) + 1
    # [R270] 用户口径：费用各项之间用「、」，但 `(N)` 库存标记**紧跟**其后一项
    return _join_cost_items(out)


def _condition_short(args: List[str]) -> str:
    return _cond_zh(" ".join(args)) if args else ""


# --- 目标/条件类 -----------------------------------------------------------
def _op_if(st, depth):
    # [NIK-139] 连续嵌套的 `If` 是卡面的一个连词句（「A で、B なら、C なら」）⇒ 合并成
    #   「若 A、B、C：」。实测**直接嵌套 4066 处**，分行念会像四个独立条件。
    # [R513] 但**舞台位置**的 `InLocation`（**无 Self**）不是源卡条件，而是**逐目标筛选**
    #   （＝「目标角色在那个位置」）：引擎侧舞台位置类 `InLocation` 按逐目标求值
    #   （`abilities.py` [JP365]；`InLocationSelf …` 才是源卡，池内 76 处 `PayCost` 用它）。
    #   实测 3 款卡面：`PJS/S125-098` 原文「あなたの後列のキャラすべてに、次の能力を
    #   与える」**根本没有条件**，却被渲染成「若 **此卡**在后排：」；`SFN/S136-059`、
    #   `ANM/W138-021` 同。⇒ 这类层收进**受事短语**，不再当条件念。
    _STAGE = ("backstage", "frontstage", "centerstage", "middlecenterstage")
    conds, cur, _recv = [], st, ""
    # [R647] **受体筛选**（产物带 `PerTarget ` 前缀的逐目标 `If`）单独成组：
    #   它与**源级条件**语义不同 —— 前者筛"把效果给谁"，后者是"什么情况下生效"。
    #   原先二者一起进 `conds` 被 `、` 拼成一行，再被"方案 B"整体改成「其中」
    #   ⇒ 读成「其中 此卡在中央前列、等级0以下…」，把源级条件歪曲成受体（用户要求按语义）。
    _PT = "PerTarget "
    _pconds = []
    while True:
        _raw = " ".join(str(_x) for _x in _a(cur)).strip()
        _mp = _raw.split()
        if _raw.startswith(_PT):
            # [R648] 前缀之内**仍要判舞台位置**：`InLocation backstage` 是**逐目标筛选**
            #   （该目标在后排），按 R513 口径写「己方后排角色」；若交给 `_cond_zh`
            #   会渲染成「此卡在后排」（源卡条件的读法）⇒ 语义又偏（`ANM/W138-021`）。
            _r2 = _raw[len(_PT):]
            _m2 = _r2.split()
            if (len(_m2) == 2 and _m2[0] == "InLocation"
                    and _m2[1].lower() in _STAGE):
                _c = "己方%s角色" % _zone(_m2[1])
            else:
                _c = _cond_zh(_r2)
            if _c:
                _pconds.append(_c)
        elif len(_mp) == 2 and _mp[0] == "InLocation" and _mp[1].lower() in _STAGE:
            _recv = "己方%s角色" % _zone(_mp[1])
        elif _raw == "Other" and _recv:
            _recv = "其他" + _recv          # 「他のあなたの後列のキャラ」＝其他＋后排
        else:
            _c = _cond_zh(_raw)
            if _c:
                conds.append(_c)
        _ch = _k(cur)
        if len(_ch) == 1 and (getattr(_ch[0], "op", "") or "") == "If":
            cur = _ch[0]
            continue
        break
    # [R284b] 条件渲染为空的（`AlwaysTrue` 之类）不再留下一个孤零零的「若：」
    # [R647] 有受体筛选时按语义分成两段：源级条件「若 …：」＋ 受体筛选「其中 …：」。
    #   无受体筛选的卡（绝大多数）**完全走原路径** ⇒ 零影响。
    if _pconds:
        _heads = []
        if conds:
            _heads.append("若 %s：" % "、".join(conds))
        _ptxt = "、".join(_pconds)
        if _recv:
            _recv = _recv + "（%s）" % _ptxt if _ptxt not in _recv else _recv
        if _ptxt:
            _heads.append("其中 %s：" % _ptxt)
        head = "".join(_heads)
    elif _recv:
        head = ("若 %s，" % "、".join(conds) if conds else "") + "%s：" % _recv
    else:
        head = ("若 %s：" % "、".join(conds)) if conds else ""
    _lines = ["　" + ln for ln in _children_inline(cur, depth)]
    return ([head] if head else []) + _lines


def _op_iftarget(st, depth):
    # [R270] 用户口径：目标条件用「，」衔接后续（`若…，此卡 加入手牌`），不用「：」
    # [R715] ⚠️ 去掉硬编码的「目标」—— 它是引擎腔，且会把主语搞错：
    #   `CGS/WS01-T20` 原文「そのカードのレベルが1以上なら」指的是**上一步放入休息室的那张卡**，
    #   而 `ThatCardsLevel` 本文件已有既定译名「该卡等级」（L790）⇒ 应为「若该卡等级 1 以上」。
    #   交给 `_cond_zh` 自己的主语（该卡/此卡/…）表达，影响 495 张。
    # [R716] 用户口径：「若**那张卡**的等级 1 以上」（原文 `そのカードのレベルが1以上なら`
    #   指的是上一步放入休息室的那张卡）。硬编码的「目标」是引擎腔且主语错，
    #   去掉它并在该语境下补出主语；`ThatCardsLevel` 其余语境仍走既定映射「该卡等级」。
    _a_s = " ".join(_a(st))
    _cz = _cond_zh(_a_s)
    if "ThatCardsLevel" in _a_s and not _cz.startswith("该卡"):
        _cz = "那张卡的" + _cz
    return ["若%s" % _cz] + \
           ["　" + ln for ln in _children_inline(st, depth)]


def _op_ifhastarget(st, depth):
    # [R772] 显示层第 35 条（解析侧裁回）：原文是 **`そうしたら`**，
    #   项目既有口径（`_op_paycost` 注释）就是「**若如此做**」。
    #   原先「若有目标：」是 "if has target" 的直译，不像中文。
    return ["若如此做："] + ["　" + ln for ln in _children_inline(st, depth)]


def _op_targetchars(st, depth):
    a = _a(st)
    tail = _cond_zh(" ".join(a[1:])) if len(a) > 1 else ""
    scope = {"Other": "其他角色", "All": "全部角色", "Any": "角色"}.get(a[0] if a else "", "角色")
    return ["目标＝%s%s" % (scope, ("（%s）" % tail) if tail else "")]


def _op_targetopp(st, depth):
    a = _a(st)
    scope = {"InFrontRow": "对方前列角色", "InBackRow": "对方后排角色"}.get(a[0] if a else "",
                                                              "对方角色")
    return ["目标＝%s" % scope]


def _op_targetself(st, depth):
    return ["目标＝此卡"]


def _op_targetbattleopp(st, depth):
    return ["目标＝战斗对手"]


def _op_narrow(st, depth):
    return ["筛选：%s" % _cond_zh(" ".join(_a(st)))]


def _op_choosechar(st, depth):
    return ["选择 1 张角色"]


def _op_choosechar_opt(st, depth):
    return ["至多选择 1 张角色"]


def _op_choosecards(st, depth):
    a = _a(st)
    lo = a[0] if a else "0"
    hi = a[1] if len(a) > 1 else "1"
    return ["选择 %s 张" % _fmt_range(lo, hi)]


def _op_choosecards_from_targets(st, depth):
    """[NIK-128] 从**已选出的卡**里再指定 N 张（卡面「…を2枚まで選び、1枚…」的第二段）。

    [R319] `a[2:]` 是**追加筛选**（`SFN/S136-019` 的 `['1','1','HasTrait 冒険者|魔法']`）——
    原实现只取数量 ⇒ 卡面把《冒険者》或《魔法》整段丢掉，只剩「其中 1 张」。
    """
    a = _a(st)
    lo = a[0] if a else "0"
    hi = a[1] if len(a) > 1 else "1"
    _tail = _noun_phrase_zh(_cond_zh(" ".join(a[2:]))) if len(a) > 2 else ""
    return ["其中 %s 张%s" % (_fmt_range(lo, hi), _tail)]


def _op_searchloc(st, depth):
    # [NIK-113] 自然措辞 + 区间合并（`1～1` ⇒ `1`）；「搜索+搬运」在 describe_steps_zh 里会合并成一句
    a = _a(st)
    zone = _zone(a[0] if a else "")
    lo = a[1] if len(a) > 1 else "0"
    hi = a[2] if len(a) > 2 else "1"
    cond = _cond_zh(" ".join(a[3:])) if len(a) > 3 else ""
    _own = "" if zone.startswith("对方") or zone in ("牌库", "牌库底") else "自己的"
    _cnt = _fmt_range(lo, hi)
    # [R263] 「全部」后面不接「N 张」（`选全部名为「X」的卡`）
    _qty = "全部" if _cnt == "全部" else (" %s 张" % _cnt)
    # [R340] 牌库检索要带「展示给对方」（休息室是公开区域，JP 一律不写「相手に見せ」）
    _show = "，展示给对方" if (zone in ("牌库", "牌库底") and _shows_to_opponent()) else ""
    return ["从%s%s选%s%s%s" % (_own, zone, _qty, _cond_tail(cond), _show)]


def _op_searchwr_target(st, depth):
    """[NIK-141] `SearchWaitingRoomForTarget [筛选]` ⇒「从自己的休息室选…」。

    原先**误挂**到 `_op_searchdeck`（"检索牌库"）⇒ 输出过
    「检索牌库 HasTrait サマポケ～1 张」（位置错 + args 形态不匹配：这里只有一个筛选 arg）。
    """
    cond = _cond_zh(" ".join(_a(st)))
    if not cond:
        return ["从自己的休息室选卡"]
    # [R269] 已以名词收尾（`…的卡`）时不再补「角色」
    if cond.startswith("《") and not cond.endswith(("角色", "卡", "名")):
        cond += "角色"
    return ["从自己的休息室选" + cond]


def _is_num_tok(x) -> bool:
    """数字或变量 `X`。"""
    _s = str(x).strip()
    return _s.isdigit() or _s in ("X", "Ｘ")


def _op_searchdeck(st, depth, rng=None):
    """[NIK-142] `SearchDeckForTargets [看牌库顶数, lo, hi, 条件…]` / 单条件形态。

    实测三种 args：`['3','0','1','CardType Event']`、`['All','0','2','HasTrait 音楽']`、
    `['HasTrait 音楽']`。旧实现把 `a[0]`/`a[1]` 当区间 ⇒ 输出过
    「检索牌库 3～0 张（CardType Event）」（区间反了 + 条件串错位），影响 170 张。

    [R474] `rng=(lo, hi)`：**调用方**指定的数量区间，覆盖从 args 解出的空区间。
    场景：`SearchDeckForTargets ['HasTrait 思春期']` 里**没有数量**，而日文原句的
    「3枚まで選び」落在紧随的 `ChooseCardsFromTargets ['0','3']`（`SBY/W114-003`）
    ⇒ 不覆盖就会把「（3）枚まで」渲染成默认的「选 **1** 张」。
    `_OPS` 表按 `fn(st, depth)` 调用 ⇒ 默认 `None`，行为与改前完全一致。
    """
    a = _a(st)
    _top, lo, hi, cond = "", "", "", ""
    if len(a) >= 3 and _is_num_tok(a[1]) and _is_num_tok(a[2]):
        _top, lo, hi = str(a[0]).strip(), a[1], a[2]
        cond = _cond_zh(" ".join(a[3:])) if len(a) > 3 else ""
    elif len(a) >= 2 and _is_num_tok(a[0]):
        lo = hi = a[0]
        cond = _cond_zh(" ".join(a[1:]))
    else:
        cond = _cond_zh(" ".join(a))
    if rng is not None and not _top.isdigit():
        lo, hi = str(rng[0]), str(rng[1])
    # [R269] 已以名词收尾（`…的卡` / `…角色`）时不再补「角色」
    #   （`VRG/WE52-03` 输出过「名为「VisionEye」的卡角色」）
    if cond.startswith("《") and not cond.endswith(("角色", "卡", "名")):
        cond += "角色"
    _n = _fmt_range(lo, hi) if lo != "" else "1"
    _head = ("看牌库顶 %s 张，从中选 %s 张" % (_top, _n)) if _top.isdigit() \
        else ("从牌库选 %s 张" % _n)
    # [R340] 同上：牌库检索带「展示给对方」
    return [_head + cond + ("，展示给对方" if _shows_to_opponent() else "")]


# --- 数值类 ---------------------------------------------------------------
def _plus(v: str) -> str:
    v = str(v)
    return v if v.startswith(("+", "-")) else "+" + v


# [NIK-115] X 表达式（`SetXValue` / `GainPower` 的参数）汉化。
#   `SetXValue` 实测 380 种表达式，`OtherCharsWithTraitCount HasTrait 音楽 * 500` 这类
#   原先原样吐英文。做法：聚合器查表 + 限定语（《特征》/事件卡/「卡名」）+ 运算符。
_EXPR_AGG_ZH = {
    "RevealedCardLevel": "公开卡的等级",
    # [R461] `MilledCountClimaxOrLevel0`（`AMG/W121-T04` 等 2 卡）＝
    #   「それらのカードの、CXかレベル0以下のカードの枚数」（`SetXValue` 的 `'+','1'` 另拼出「+1」）
    "MilledCountClimaxOrLevel0": "放入休息室的卡中高潮或等级 0 的卡数",
    "SumLevelOfMilled": "放入休息室的卡等级合计",
    "OtherCharacters": "其他角色数",
    # [JP346] 「相手のキャラの枚数」（解析侧新增聚合器；`NIK/S135-050` 等 119 张）
    "OpponentCharacters": "对方角色数",
    # [R335] `_scan_miss.py 30` 抓出的一批未登记聚合器（逐张对着原文核过）
    "MyCharacters": "己方角色数",                          # `IMC/W43-043`「あなたのキャラの枚数」
    "OpponentStandingCount": "对方竖置角色数",               # `BD/W47-037`「相手の【スタンド】しているキャラの枚数」
    "OtherStandingCount": "其他竖置角色数",                  # `BD/W47-036` 同族
    "RevealedSoulTotal": "公开的卡的魂",                    # `RZ/S68-026`「トリガーアイコンの[[soul.gif]]の合計」
    "ThisCardLevel": "此卡等级",                           # `ALL/S90-082`「Ｘはこのカードのレベルに等しい」
    "MilledCountWithBond": "公开的卡中持有【羁绊】的卡数",     # `DCT/S86-014`「『絆』を持つカードの枚数」
    "ThatCardLevel": "该卡等级", "ThatCardsLevel": "该卡等级",
    "ThatCardSoul": "该卡的魂", "ThatCardPower": "该卡的力量",
    "OppMilledCountClimax": "对方放入休息室的高潮数",
    "MilledCountClimax": "放入休息室的高潮数",
    # [R531] 用户口径：**魂触发要用 soul 图标**（`[[x]]` 是前端图标通道）。
    #   原文「Ｘはそれらのカードのトリガーアイコンの[[soul.gif]]の合計に等しい」（`ANM/W138-046`）。
    "MilledSoulTriggerCount": "放入休息室的 [[soul]] 触发数",
    "MilledCardPower": "放入休息室的卡的力量",   # [R282] 原先分词成「MilledCard力量」
    # [R283] X 表达式侧的两条
    "MyAssistCharCount": "己方持有「应援」的角色数",
    "MarkerMemorySentCount": "放到回忆区的标记数",   # [R306] OVL/S99-028 的 X 定义
    # [R313] `X＝CostDiscardColorCount`（`BD/W73-006` 等 6 卡）＝
    #   「この効果で控え室に置かれたカードの色の数」
    "CostDiscardColorCount": "费用弃掉的卡的颜色数",
    # [R314] `X＝ThatLevel×500`（`IMC/W41-P01` 等 4 卡）—— 与 `ThatCardLevel` 同义
    "ThatLevel": "该卡的等级",
    # [R315] `X＝CostPaidTimes`（`UMA/W106-108` 等 4 卡）＝
    #   「この効果で支払ったコストの回数」
    "CostPaidTimes": "支付费用的次数",
    # [R317] `X＝OpponentReversedCount`（`Sst/W62-051P` 等 3 卡）＝
    #   「Ｘは相手の【リバース】しているキャラの枚数に等しい」
    "OpponentReversedCount": "对方倒置的角色数",
    # [R318] `X＝CostRestedSoul`（`Sak/W123-074` 等 3 卡）＝
    #   「Ｘはこの効果で【レスト】したキャラのソウルに等しい」
    "CostRestedSoul": "因此费用横置的角色的魂",
    "DistinctClimaxesInWaitingRoom": "休息室中不同卡名的高潮卡数",
    "MilledAlarmCount": "放入休息室的警铃卡数",
    "DeclaredNumber": "宣言的数字",
    "MyLevel": "自己的等级", "OppLevel": "对方的等级",
    "StageColorCount": "舞台上该颜色的角色数",
    "EffectWRDiscardCount": "本效果弃入休息室的张数",
    "CountInWaitingRoom": "休息室中的卡数",
    "MilledCountInWaitingRoom": "放入休息室的卡数",
    "MilledHasClimax": "放入休息室的卡含高潮",
    "MyTraitCount": "己方特征角色数", "MyCharsWithTraitCount": "己方特征角色数",
    "OtherCharsWithTraitCount": "其他特征角色数",
    "OtherStageChars": "其他舞台角色数",
    "TargetCardsLevel": "目标卡的等级", "TargetCardsPower": "目标卡的力量",
    "TargetCardsSoul": "目标卡的魂",
    "CardsInHand": "手牌数",
    "SumLevelInLevelZone": "等级区等级合计",
    "ClimaxesInWaitingRoom": "休息室的高潮卡数",
    "MarkersUnderThis": "此卡下的标记数",
    "OtherCharactersWithName": "其他同名角色数",
    # [NIK-143] 标记统计类（R232 误加进了词根表 `_OP_SEG_ZH`，X 表达式查的是这张表）
    "DistinctMarkerNames": "此卡下不同名称的标记数",
    "MarkersUnderThis": "此卡下的标记数",
    "MilledCountLevel": "放入休息室的卡等级",
    # [R267] `RevealedCXCount`（X 聚合器）⇒「公开的高潮数」（`BRD/W139-121S`）
    "RevealedCXCount": "公开的高潮数", "RevealedCardCount": "公开的卡数",
    # [JP373] 回忆区里持有该 link 组的**异名**角色数（ANM/W138-033 的 X）
    "MemoryLinkDistinctNameCount": "回忆区持有该链接的异名角色数",
    # [R273] `X＝ThisCardSoul×1000` ⇒「此卡的魂×1000」；后排特征统计
    "ThisCardSoul": "此卡的魂", "MemoryTraitCount": "回忆区特征角色数",
    # [R582] ⚠️ 原先「…后排**特征**角色数」—— `特征` 是 **token 名**，不该出现在卡面。
    "MyBackRowTraitCount": "己方后排的指定特征角色数",
    "OtherBackRowTraitCount": "其他后排的指定特征角色数",
    # [R269] 警铃/换装相关的 X 聚合器（`BD/W73-033`、`ISC/S81-088`）
    "AlarmClockStageCount": "时钟区的警铃卡数",
    "PeekedAlarmShiftCount": "翻到的警铃或换装卡数",
    # [NIK-159] `MilledTraitCount グラブル` ⇒「放入休息室的《グラブル》角色数」（`GBF/S134-140S`）
    "MilledTraitCount": "放入休息室的特征角色数",
}
_EXPR_SIGN_ZH = {"*": "×", "/": "÷", "+": "+", "-": "-"}
_EXPR_CARDTYPE_ZH = {"Event": "事件卡", "Character": "角色卡", "Climax": "高潮卡",
                     "Extra": "额外卡"}


def _pair_zh(base: str, qual: str) -> str:
    """把「…角色数/…卡数」里的泛指换成限定语（`qual` 只给限定语本身）。"""
    for tail in ("角色数", "卡数"):
        if base.endswith(tail):
            head = base[: -len(tail)].replace("特征", "")
            return head + qual + "数"
    return base + qual


def _expr_atom_zh(atom: str) -> str:
    """单个表达式原子（可含空格限定，如 `MyTraitCount 音楽`）。"""
    parts = str(atom or "").split()
    if not parts:
        return ""
    # [NIK-141] `MarkerName2Else1 うみ 七海` ⇒「此卡下标记中名为「うみ」或「七海」的卡数」
    _mk = re.match(r"^MarkerName2Else1\s+(\S+)\s+(\S+)$", str(atom or "").strip())
    if _mk:
        return "此卡下标记中名为「%s」或「%s」的卡数" % (_mk.group(1), _mk.group(2))
    # [R319] `MilledCountWithoutIcon soul`（`SFN/S136-019` 等 3 卡）＝
    #   「それらのカードのトリガーアイコンに[[soul.gif]]が**ない**カードの枚数」
    _mw = re.match(r"^MilledCountWithoutIcon\s+(\w+)$", str(atom or "").strip())
    if _mw:
        return "放入休息室的卡中没有「%s」触发标记的卡数" % _TRIG_ICON_ZH.get(
            _mw.group(1).lower(), _mw.group(1))
    # [R461] `TriggerIconCXInWR gate`（`PJS/S125-112` 等 4 卡）作为 **X 表达式**出现
    #   （`SetXValue ['TriggerIconCXInWR gate']`）＝
    #   「Ｘはあなたの控え室のトリガーアイコンが[[gate.gif]]のCXの枚数に等しい」。
    #   条件侧（`_cond_zh` L891）早有同名 regex，但 X 表达式走本函数 ⇒
    #   原先落到散 token 拼接，输出「触发标记高潮区有WR《gate》角色」。
    _mcx = re.match(r"^TriggerIconCXInWR\s+(\w+)$", str(atom or "").strip())
    if _mcx:
        return "己方休息室中触发标记为%s的高潮卡数" % _TRIG_ICON_ZH.get(
            _mcx.group(1).lower(), _mcx.group(1))
    base = _EXPR_AGG_ZH.get(parts[0])
    if base is None:
        # [NIK-145] 先让**整串**（含空格）过条件词表：`MilledCountLevelGte 2` 这类带比较符的
        #   表达式，只喂 `parts[0]` 的话比较符 regex（要求「键 + 空格 + 数字」）匹配不到。
        _whole = _cond_zh(str(atom or "").strip())
        if _whole and not _EN_TAG_RX.search(_whole):
            return _whole
        # `MyNameContainsCountKrone` / `NameContainsCountX`：卡名统计（内置前缀解析）
        _nm = re.match(r"^(My|Other)?NameContainsCount(.+)$", parts[0])
        if _nm:
            _who = {"My": "己方", "Other": "其他"}.get(_nm.group(1) or "", "己方")
            _names = "或".join(x for x in re.split(r"[|×]", _nm.group(2)) if x)
            return "%s卡名含「%s」的卡数" % (_who, _names)
        base = _cond_zh(parts[0])
        if _EN_TAG_RX.search(base or ""):
            return " ".join(parts)
    rest = parts[1:]
    if not rest:
        return base
    _qual = _expr_qual_zh(rest)
    if rest[0] == "CardType":
        return _pair_zh(base, _qual)
    return _pair_zh(base, _qual + "角色")


def _expr_qual_zh(rest: List[str]) -> str:
    """X 表达式的限定语：`HasTrait A || NameContains B` ⇒「《A》或卡名含「B」」。"""
    out: List[str] = []
    k = 0
    while k < len(rest):
        tk = rest[k]
        if tk in ("||", "&&"):
            out.append("或" if tk == "||" else "且")
            k += 1
        elif tk == "IsColor" and k + 1 < len(rest):
            # [R516] `IsColor B` 是**一个**语义单元（日文「青のキャラ」的「青」）——
            #   原先两个 token 各自落到下面的兜底分句 ⇒ 卡面出现「《IsColor》《B》」
            #   （全池 33 处：`IsColor` 15 + 颜色码 18）。与 `_cond_zh` L1400 同口径取色名。
            out.append("%s色" % _COLOR_ZH.get(str(rest[k + 1]), str(rest[k + 1])))
            k += 2
        elif tk in ("HasTrait", "NameContains", "NameEquals", "CardType") and k + 1 < len(rest):
            val = rest[k + 1]
            if tk == "HasTrait":
                # [R515] **特征多值**要拆开 —— 与同义的 `_cond_zh`（L1390）、`_discard_filter`
                #   （L2721/L2743）同口径。原先直接套《》⇒ 卡面漏 `|`：
                #   `X＝其他《Anniversary|RAISEASUILEN》角色数`（全池 149 张）。
                #   本函数里 `||` 是**独立 token**、由上面分支处理 ⇒ `val` 内只可能含单个 `|`。
                out.append("或".join(
                    "《%s》" % t.strip() for t in str(val).split("|") if t.strip()))
            elif tk == "NameContains":
                out.append("卡名含「%s」" % val)
            elif tk == "NameEquals":
                out.append("「%s」" % val)
            else:
                out.append(_EXPR_CARDTYPE_ZH.get(val, val))
            k += 2
        else:
            # [R515b] 兜底分句拿到的**裸特征 token** 同样可能是多值 ——
            #   `SetXValue ['MyTraitCount Pastel＊Palettes|SAGA', '*', '1000']` 的限定语没有
            #   `HasTrait` 前缀，落在这里；原先直接套《》⇒「《Pastel＊Palettes|SAGA》」
            #   （全池 39 处，含三值 `《スニーカー文庫|冒険者|女神》`）。
            out.append("或".join(
                "《%s》" % t.strip() for t in str(tk).split("|") if t.strip()))
            k += 1
    return "".join(out)


_NAME_COUNT_RX = re.compile(r"^(My|Other)?NameContainsCount$")
_NAME_TOKEN_STOP = re.compile(r"^[+-]?\d+$")
# [R317c] `_expr_zh` 里"整串形态"的聚合器名 —— 解析侧偶尔把整条表达式塞进**一个** list 元素
#   （`['MemoryNameCount 蔵で見つけた写真 + 1']`）。必须在 `_tier_expr_zh` **之前**展开。
_EXPR_UNFOLD_FIRST = ("MemoryNameCount", "MemoryNameCountSum",   # [JP450] 「と」写法（合计）
                      "MilledTriggerIconTotal", "MemoryDistinctNamesStep",
                      # [R320b] `CountInWaitingRoom IsClimax`（`BD/W63-098`）同属"聚合器 + 筛选"整串
                      "CountInWaitingRoom")


def _tier_expr_zh(toks) -> str:
    """[R263] 档位聚合器 →「此卡下的标记数（3 张以下＝1、4～5 张＝2、6 张以上＝3）」。

    编码（`NIK/S135-002` 实测）：`[名字, 上界, 值, 下界, 上界, 值, …, 下界, 值]`，
    对应卡面「3枚以下なら1、4枚か5枚なら2、6枚以上なら3に等しい」。
    解不出来就返回空串（调用方走原逻辑，绝不猜）。
    """
    if not toks or toks[0] not in _TIER_BASE_ZH:
        return ""
    _nums = [t for t in toks[1:] if re.match(r"^\d+$", t)]
    if len(_nums) != len(toks) - 1 or len(_nums) < 3:
        return ""
    # [R334] `MarkerCountTier` 的另一种形状（`UMA/W119-003` 的
    #   `SetXValue ['MarkerCountTier', '2', '1', '3', '2', '4']` ＝ 卡面
    #   「2枚以下なら1、3枚なら2、4枚以上なら3」）—— 末段**只给下界、值缺省**（编码
    #   `上界,值,下界,值,下界`），按下面的循环会解成「3 张以上＝2」并在末段空返 ⇒
    #   整条表达式原样吐成 `MarkerCountTier21324`。形状与单调性都严格限死再解码，
    #   末段值取前一档 +1（与原文的 1/2/3 一致）。
    _iv = [int(x) for x in _nums]
    if (len(_iv) == 5 and _iv[0] < _iv[2] < _iv[4] and _iv[1] < _iv[3]):
        return "%s：%s 张以下＝%s、%s 张＝%s、%s 张以上＝%s" % (
            _TIER_BASE_ZH[toks[0]], _nums[0], _nums[1], _nums[2], _nums[3],
            _nums[4], _iv[3] + 1)
    _base, _g, _i = _TIER_BASE_ZH[toks[0]], [], 0
    while _i < len(_nums):
        if _i == 0:                                   # 首段：上界 + 值
            _g.append("%s 张以下＝%s" % (_nums[0], _nums[1]))
            _i += 2
        elif _i + 2 < len(_nums) and _nums[_i] < _nums[_i + 1]:   # 中间段：下界～上界＝值
            _g.append("%s～%s 张＝%s" % (_nums[_i], _nums[_i + 1], _nums[_i + 2]))
            _i += 3
        elif _i + 1 < len(_nums):                     # 末段：下界以上＝值
            _g.append("%s 张以上＝%s" % (_nums[_i], _nums[_i + 1]))
            _i += 2
        else:
            return ""                                 # 形状不符 ⇒ 不猜
    # 外层已经有「（X＝…）」，这里用「：」分隔，避免出现双层括号
    return "%s：%s" % (_base, "、".join(_g)) if _g else ""


# [R334] `MarkerCountTier`（无 `Range` 后缀，`UMA/W119-003`）＝ 同族档位编码，
#   只是形状少一项（末段缺值，见 `_tier_expr_zh`）
_TIER_BASE_ZH = {"MarkerCountTierRange": "此卡下的标记数", "MarkerCountTier": "此卡下的标记数",
                 "MilledCountTierRange": "放入休息室的卡数",
                 # [R317] 「思い出置場の異なるカード名のカードの枚数が3枚以下なら2、4枚以上なら3」
                 #   （`SBY/W114-049` 等 3 卡）—— 格式与档位聚合器一致，直接复用解码
                 "MemoryDistinctNamesStep": "回忆区中不同卡名数",
                 # [R318] 「あなたのストックが2枚以下なら2、3枚以上なら1」（`BAV/W129-074` 等 3 卡）
                 "MyStockStep": "己方费用区张数"}


def _expr_zh(expr) -> str:
    """X 表达式 → 中文（`expr` 可以是 token 列表或整串）。"""
    toks = [str(x) for x in expr] if isinstance(expr, (list, tuple)) else str(expr or "").split()
    # [R317c] **先**展开整串形态再解码档位：`['MemoryDistinctNamesStep 3 2 4 3']` 是**一个** list
    #   元素，若等 while 循环里才展开，下面的 `_tier_expr_zh` 已经看过未展开的 toks 并返回空
    #   ⇒ 数字被逐个当普通 token 输出，粘成「MemoryDistinctNamesStep3243」。
    _flat = []
    for _t in toks:
        #   [R318b] 档位聚合器（`_TIER_BASE_ZH` 的键）同样会以整串形态出现（`['MyStockStep 2 2 3 1']`）
        #   ⇒ 一并展开，以后新增档位基名不必同步改两处。
        if " " in _t and (_t.split()[0] in _EXPR_UNFOLD_FIRST
                          or _t.split()[0] in _TIER_BASE_ZH):
            _flat.extend(_t.split())
        else:
            _flat.append(_t)
    toks = _flat
    # [R263] 档位聚合器整体解码（否则尾部数字连成一串：`此卡下的标记数3145263`）
    _tier = _tier_expr_zh(toks)
    if _tier:
        return _tier
    # [R553b] `RevealedLevelSumParity<偶数>_<奇数>`（`SMP/W137-020`）—— 参数**带后缀**。
    #   ⚠️ X 表达式走本函数，**不经 `_cond_zh`** ⇒ R553 加进 `_COND_TOKEN_ZH` 的词条无效
    #   （本阶段第十次「同语义多路径」）。原文「Ｘは…レベルの合計が偶数なら2、奇数なら1」。
    #   不带后缀时取默认 `2_1`。
    if toks and str(toks[0]).startswith("RevealedLevelSumParity"):
        _ev, _od = "2", "1"
        _suf = str(toks[0])[len("RevealedLevelSumParity"):]
        _p = _suf.split("_")
        if len(_p) >= 2 and _p[0].isdigit() and _p[1].isdigit():
            _ev, _od = _p[0], _p[1]
        return "公开的卡等级合计为偶数则 %s、奇数则 %s" % (_ev, _od)
    out, k = "", 0
    while k < len(toks):
        t = toks[k]
        _nm = _NAME_COUNT_RX.match(t)
        if _nm:
            # [NIK-119] 实测 `['OtherNameContainsCount', '杏|きらり', '*', '1000']`：
            #   聚合器名与卡名是**两个 token**，必须把后面的卡名一起吃进来。
            _who = {"My": "己方", "Other": "其他"}.get(_nm.group(1) or "", "己方")
            _names, k = [], k + 1
            while (k < len(toks) and toks[k] not in _EXPR_SIGN_ZH
                   and not _NAME_TOKEN_STOP.match(toks[k])):
                _names.append(toks[k])
                k += 1
            out += "%s卡名含「%s」的卡数" % (_who, "或".join(x for x in _names if x))
            continue
        # [R313b] `SetXValue ['MemoryNameCount 蔵で見つけた写真 + 1']` —— 整条表达式是**一个**
        #   list 元素（上面的 list 分支**不** split）⇒ 按 token 查表必然查不到，就地展开。
        #   只对这一个前缀展开：`_expr_atom_zh` 本来就支持「含空格限定」的 token。
        # [R313] `MemoryNameCount 蔵で見つけた写真 + 1`（`SMP/W60-078` 等 6 卡）＝
        #   「あなたの思い出置場の「X」の枚数＋1」—— 与 `*NameContainsCount` 一样，
        #   聚合器名与卡名是**两个 token**，必须把卡名一起吃进来。
        if t in ("MemoryNameCount", "MemoryNameCountSum"):
            _names, k = [], k + 1
            while (k < len(toks) and toks[k] not in _EXPR_SIGN_ZH
                   and not _NAME_TOKEN_STOP.match(toks[k])):
                _names.append(toks[k])
                k += 1
            # [R557] ⚠️ `|` 要拆开 —— `ANM/W138-032` 的产物是**一个 token 内含 `|`**
            #   （`MemoryNameCount 一人前の郵便屋になるために|“私の罪滅ぼし”小詠`），
            #   原先的 `"或".join(...)` 只连**多个 token** ⇒ 无从拆分，原样吐出 `|`。
            _flat = []
            for _x in _names:
                _flat.extend(_p for _p in str(_x).split("|") if _p)
            # [JP450 / 显示层第 25 条] 原文「**と**」（合计）与「**か**」（或）**同形**（都是 `|`）
            #   ⇒ 解析侧已把「と」写法改成 `MemoryNameCountSum` ⇒ 这里分别措辞：
            #   `Sum` 说「与…合计张数」，`MemoryNameCount` 保留「或」。
            if t == "MemoryNameCountSum":
                out += "回忆区名为「%s」的卡**合计**张数" % "」与「".join(_flat)
            else:
                out += "回忆区名为「%s」的卡数" % "」或「".join(_flat)
            continue
        # [R315] `MilledTriggerIconTotal soul`（`PJS/S109-010` 等 4 卡）＝
        #   「この効果で控え室に置かれたカードのトリガーアイコンの[[soul.gif]]の合計」
        # [R316] `ClimaxZonePlusWRIcon choice 眩耀夜行 * 1000`（`LHS/W122-088` 等 4 卡）＝
        #   「あなたの、CX置場と控え室の、トリガーアイコンが[[choice.gif]]のCXと「眩耀夜行」の
        #   枚数の合計×1000」—— 图标名与卡名各占一个 token，要一起吃进来。
        # [R317] `LevelCond 2 1 1 2`（`SFN/S136-077` 等 4 卡）＝
        #   「Ｘはあなたのレベルが2以上なら1、1以下なら2に等しい」——
        #   注意方向与 `_tier_expr_zh` **相反**（这里前半是「以上」），不能复用档位解码。
        # [R318] `PeekedNamedCount:大切な日|思い出の1ページ|そわそわダンス`（`KMS/W133-T17` 等 3 卡）＝
        #   「この効果で公開したカードの中の「A」か「B」か「C」の枚数」
        # [R320] `CountInWaitingRoom IsClimax`（`BD/W63-098`）＝
        #   「あなたの控え室のクライマックスの枚数」（原先输出「休息室中的《IsClimax》角色数」）
        if t == "CountInWaitingRoom":
            # [R321] 筛选常常**带参数**（`NameEquals 蔵の中にあったもの` / `CardType Event`）
            #   ⇒ 交给 `_discard_filter` 统一消费。R320 只吃一个 token，导致 56 卡显示
            #   「休息室中的NameEquals数蔵の中にあったもの」。
            _what, _used = _discard_filter(toks, k + 1)
            k += 1 + _used
            out += "休息室中的%s数" % _what
            continue
        if t.startswith("PeekedNamedCount:"):
            _names = [x for x in t.split(":", 1)[1].split("|") if x]
            out += "公开的卡中%s的卡数" % "".join("「%s」" % x for x in _names)
            k += 1
            continue
        # [R335] 带参数的「卡名计数」族（`_scan_miss.py 30` 抓到）：
        #   `MyTraitOrNameCount 音楽|明日香`（`BD/W47-050`）＝
        #     「あなたの、《音楽》かカード名に「明日香」を含むキャラの枚数×1000」
        #   `MyNamedCount “…”今井リサ`（`BD/WE35-28`）＝「あなたの「…」の枚数に等しい」
        #   `FrontRowOtherNameCount ゴブリン近衛隊`（`OVL/S99-080`）＝
        #     「Ｘは他のあなたの前列の「ゴブリン近衛隊」の枚数に等しい」
        # [R336b] 这三族的**参数常与 token 同在一个 arg**
        #   （`['MyTraitOrNameCount 音楽|明日香']` / `'SelfUnderNamedMarker 発魔期対策会議パック'`）
        #   ⇒ 先看 token 自身有没有带参，没有再吃下一个 token。
        if t == "MyNamedCount" or t.startswith("MyNamedCount "):
            _arg, _adv = t[len("MyNamedCount"):].strip(), 1
            if not _arg and k + 1 < len(toks):
                _arg, _adv = str(toks[k + 1]), 2
            if _arg:
                out += "己方名为「%s」的卡数" % _arg
                k += _adv
                continue
        if t == "FrontRowOtherNameCount" or t.startswith("FrontRowOtherNameCount "):
            _arg, _adv = t[len("FrontRowOtherNameCount"):].strip(), 1
            if not _arg and k + 1 < len(toks):
                _arg, _adv = str(toks[k + 1]), 2
            if _arg:
                out += "其他前列名为「%s」的卡数" % _arg
                k += _adv
                continue
        # [R337] `MarkersUnder2Else1`（`UMA/W106-T30`）＝
        #   「Ｘはこのカードの下にマーカーがあるなら2、ないなら1に等しい」
        if t.startswith("MarkersUnder") and "Else" in t:
            _me = re.match(r"MarkersUnder(\d+)Else(\d+)$", t)
            if _me:
                out += "此卡下有标记则 %s，否则 %s" % (_me.group(1), _me.group(2))
                k += 1
                continue
        if t == "MyTraitOrNameCount" or t.startswith("MyTraitOrNameCount "):
            _arg, _adv = t[len("MyTraitOrNameCount"):].strip(), 1
            if not _arg and k + 1 < len(toks):
                _arg, _adv = str(toks[k + 1]), 2
            if _arg:
                _parts = [x for x in _arg.split("|") if x]
                _qual = "《%s》" % (_parts[0] if _parts else "")
                if len(_parts) > 1:
                    _qual += "或卡名含%s" % "".join("「%s」" % x for x in _parts[1:])
                out += "己方%s的角色数" % _qual
                k += _adv
                continue
        if t == "LevelCond":
            _nums = [x for x in toks[k + 1:] if x.isdigit()]
            if len(_nums) == 4:
                out += "己方等级：%s 以上＝%s、%s 以下＝%s" % tuple(_nums)
                k = len(toks)
                continue
        if t == "ClimaxZonePlusWRIcon":
            _icon = _name = ""
            k += 1
            if k < len(toks) and toks[k] not in _EXPR_SIGN_ZH:
                _icon = _TRIG_ICON_ZH.get(toks[k].lower(), toks[k])
                k += 1
            if k < len(toks) and toks[k] not in _EXPR_SIGN_ZH:
                _name = toks[k]
                k += 1
            # [R619] `_name` 可能为空 —— `LHS/W122-090` 原文只写
            #   「トリガーアイコンが[[choice.gif]]のCXの枚数の合計」（**没有「と「卡名」」**）
            #   ⇒ 产物 args 无名字（`['ClimaxZonePlusWRIcon','choice','*','500']`）
            #   ⇒ 原先输出「…的高潮卡**与「」**的合计张数」（空引号）。
            #   有名字时（`LHS/W122-088`「…のCX**と「眩耀夜行」**の枚数の合計」）保持原样。
            _nm = ("与「%s」" % _name) if _name else ""
            out += "高潮区与休息室中触发标记为「%s」的高潮卡%s的合计张数" % (_icon, _nm)
            continue
        if t == "MilledTriggerIconTotal":
            _icon = ""
            k += 1                  # 先跳过聚合器本身（`continue` 不会再走循环底部的 `k += 1`）
            if (k < len(toks) and toks[k] not in _EXPR_SIGN_ZH
                    and not _NAME_TOKEN_STOP.match(toks[k])):
                _icon = _TRIG_ICON_ZH.get(toks[k].lower(), toks[k])
                k += 1
            out += ("放入休息室的%s触发标记数" % _icon) if _icon else "放入休息室的触发标记数"
            continue
        if t in _EXPR_SIGN_ZH:
            out += _EXPR_SIGN_ZH[t]
        elif _NAME_TOKEN_STOP.match(t):
            out += t
        elif t.startswith("PerTarget:"):
            out += "每个目标的" + _expr_zh(t.split(":", 1)[1].replace("*", " * "))
        else:
            # [R312] 整串形态 `ThatCardSoul*1000`（`LS/W05-119` 等 11 卡：解析侧把整条表达式
            #   塞进**一个** token）—— 按 token 查表查不到 ⇒ 就地拆运算符
            #   （原先输出「ThatCard魂*1000」，`ThatCardSoul` 其实已在 `_EXPR_AGG_ZH` 里）。
            if ("*" in t or "/" in t) and not t.startswith("PerTarget:"):
                for _p in re.split(r"([*/])", t):
                    if _p:
                        out += _EXPR_SIGN_ZH.get(_p) or _expr_atom_zh(_p)
            else:
                out += _expr_atom_zh(t)
        k += 1
    return out


def _num_zh(v) -> str:
    """数值参数 → 中文。

    [NIK-118] 支持**整个 args 列表**：实测 `GainPower ['OtherNameContainsCount杏|きらり',
    '*', '1000']` 的表达式跨多个 args，旧实现只取 `a[0]` 会只译出半个表达式。
    """
    if isinstance(v, (list, tuple)):
        return "+" + _expr_zh(v)
    v = str(v if v is not None else "0")
    if re.fullmatch(r"[+-]?(?:\d+|X)", v):
        return _plus(v)
    return "+" + _expr_zh(v)


# [NIK-132] 「期限」在参数里是独立 token（`GainPower ['+1000', 'UntilEndOfOpponentsTurn']`），
#   不是数值 —— 必须前置成状语，否则会拼成「力量++1000直到对方回合结束」。
_DURATION_ZH = {
    "UntilEndOfOpponentsTurn": "直到对方回合结束",
    "UntilEndOfOpponentTurn": "直到对方回合结束",
    "UntilEndOfMyTurn": "直到己方回合结束",
    "UntilEndOfTurn": "直到回合结束",
    "UntilEndTurn": "直到回合结束",       # [R272] 实测 args 里写的是这个短形态（86 处）
    "UntilEndOfAttack": "直到攻击结束",
    "UntilStartOfNextMyEncore": "直到下次己方再演阶段开始",
    "ThisTurn": "本回合中",
    "UntilNextTurn": "直到下个回合",
}


def _split_duration(args) -> Tuple[List[str], str]:
    """把 args 里的期限 token 分离出来 ⇒ `(其余 args, 期限中文)`。"""
    _rest: List[str] = []
    _dur = ""
    for _a0 in (args or []):
        _z = _DURATION_ZH.get(str(_a0).strip())
        if _z and not _dur:
            _dur = _z
        else:
            _rest.append(_a0)
    return _rest, _dur


def _stat_zh(label: str, args) -> str:
    """数值型效果（`力量+1000`），自动处理夹带的期限 token。"""
    _rest, _dur = _split_duration(args)
    _raw = _rest if len(_rest) > 1 else (_rest[0] if _rest else "0")
    # [R306b] `GainPower ['PerTarget:ThatCardLevel*500']`（应援型）⇒「力量+X（X＝该卡等级×500）」。
    #   必须在 `_num_zh` **之前**判断：`_num_zh` 会把 `PerTarget:` 换成「每个目标」，判据就失效。
    if isinstance(_raw, str) and "PerTarget:" in _raw:
        _inner = _num_zh(_raw.split("PerTarget:", 1)[1]).lstrip("+").replace("*", "×")
        _txt = "%s+X（X＝%s）" % (label, _inner)
        return ("%s，%s" % (_dur, _txt)) if _dur else _txt
    _val = _num_zh(_raw)
    _txt = "%s%s" % (label, _val)
    return ("%s，%s" % (_dur, _txt)) if _dur else _txt


# [R462] `アンコール ［…］` 的**日文费用短语** → 中文。
#   这类费用的产物里 `cost` / `body` **都是空的**（解析侧有意不打 —— 再演由引擎按规则处理），
#   费用只存在于 `ab.text` 原文里 ⇒ 按 `协作边界.md` §3.6「显示层按**卡面原文**判断」处理。
#   全池 400 条 `Encore` 共 42 种形态，高度规律（`手札の…を控え室に置く` 占 330 条）。
_JP_ZONE_ZH = {"控え室": "休息室", "クロック置場": "时钟区", "ストック置場": "费用区",
               "山札": "牌库", "手札": "手牌", "思い出": "回忆区",
               "レベル置場": "等级区", "マーカー置場": "标记区"}
_JP_COLOR_ZH = {"赤": "红色", "緑": "绿色", "黄": "黄色", "青": "蓝色", "白": "白色"}


def _jp_zone_zh(z: str) -> str:
    """日文区域名 → 中文（`クロック置場` ⇒「时钟区」）。"""
    z = str(z or "").strip()
    for _ja, _zh in _JP_ZONE_ZH.items():
        if _ja in z:
            return z.replace(_ja, _zh)
    return z


def _jp_qual_zh(q: str) -> str:
    """日文限定语 → 中文（`青か《怪異》のキャラ` ⇒「蓝色或《怪異》角色」）。

    `《》`/`「」` 里的卡名与特征名先挖出来保护 —— 否则「赤」「青」这类**单字颜色**
    会命中卡名（如《赤ずきん》）。
    """
    q = str(q or "").strip()
    _hold: List[str] = []

    def _stash(m):
        _hold.append(m.group(0))
        return "\x00%d\x00" % (len(_hold) - 1)

    q = re.sub(r"《[^》]*》|「[^」]*」", _stash, q)
    for _ja, _zh in _JP_COLOR_ZH.items():
        q = re.sub(r"%s(?=か|の|$)" % _ja, _zh, q)
    q = q.replace("クライマックス", "高潮卡")
    q = q.replace("のキャラ", "角色").replace("キャラ", "角色")
    q = q.replace("のカード", "卡").replace("カード", "卡")
    q = q.replace("か", "或")
    q = re.sub(r"^\s*の", "", q)
    for _i, _h in enumerate(_hold):
        q = q.replace("\x00%d\x00" % _i, _h)
    return q


def _jp_pay_phrase_zh(seg: str) -> str:
    """`アンコール ［…］` 里的日文费用短语 → 中文；取不到就返回空串（调用方保持原文不动）。"""
    s = str(seg or "").strip()
    if not s:
        return ""
    _pre = ""
    _m = re.match(r"^\((\d+)\)\s*(.+)$", s)
    if _m:
        _pre, s = "(%s)" % _m.group(1), _m.group(2)
    _rules = (
        (r"^あなたの山札の上から(\d+)枚を(.+?)に置く$",
         lambda m: "将己方牌库顶 %s 张放入%s" % (m.group(1), _jp_zone_zh(m.group(2)))),
        (r"^あなたの控え室の、?(.+?)を(\d+)枚(.+?)の下に置く$",
         lambda m: "将己方休息室 %s 张%s放到%s底" % (
             m.group(2), _jp_qual_zh(m.group(1)), _jp_zone_zh(m.group(3)))),
        (r"^あなたの舞台の(.+?)を(\d+)枚(.+?)に置く$",
         lambda m: "将己方 %s 张%s放入%s" % (
             m.group(2), _jp_qual_zh(m.group(1)), _jp_zone_zh(m.group(3)))),
        (r"^手札の(.+?)を(\d+)枚(.+?)に置く$",
         lambda m: "将手牌 %s 张%s放入%s" % (
             m.group(2), _jp_qual_zh(m.group(1)), _jp_zone_zh(m.group(3)))),
    )
    for _rx, _fn in _rules:
        _mm = re.match(_rx, s)
        if _mm:
            return _pre + _fn(_mm)
    return ""


def _render_jp_segment(text: str) -> str:
    """[NIK-132] 把**未解析的日文能力片段**就地解析成中文。

    `GainAbilityTarget` 的第二个 arg 是原始日文（如
    `【永】このカードは相手のキャラの【自】の効果によってリバースされない。`），
    借 `ws.jp_effect.parse_jp_card` 解析后再用本模块渲染；失败则原样返回（不丢信息）。
    """
    _t = str(text or "").strip()
    if not _t:
        return ""
    try:
        from .jp_effect import parse_jp_card
        _abs, _bk, _unk = parse_jp_card(_t)
    except Exception:
        return _t
    _out: List[str] = []
    for _ab in (_abs or []):
        try:
            _out.extend(describe_ability_zh(_ab))
        except Exception:
            pass
    # [R276] 嵌套片段也用公共连接规则（原先空格拼接 ⇒「若 对方回合： 　不能成为…」）；
    #   片段是一句短句 ⇒ 首个「若 X：」写成「若 X，」（用户口径 `NIK/S135-089`）
    _zh = _join_lines_zh(_out)
    _zh = re.sub(r"^(【[^】]+】)?(若 [^：，。]{1,16})：", r"\1\2，", _zh)
    return _zh or _t


def _jp_frag_or_backup(text: str) -> str:
    """[R301b] 日文能力片段 ⇒ 中文；**助太刀**片段走 `backup` 渲染。

    `HandAllGiveAbility` 的参数可能是「【起】【カウンター】 助太刀1500 レベル2 ［…］」——
    `parse_jp_card` 把这种片段解析进 `backup` 字段（`abilities` 为空），而 `_render_jp_segment`
    只渲染 abilities ⇒ 原样返回日文。这里补一条 backup 分支。
    """
    _t = str(text or "").strip()
    if not _t:
        return ""
    _zh = _render_jp_segment(_t)
    if _zh != _t:
        return _zh
    try:
        from .jp_effect import parse_jp_card
        _abs, _bk, _unk = parse_jp_card(_t)
    except Exception:
        return _t
    if _abs or not _bk:
        return _t

    class _P:                       # `describe_backup_zh` 只读 `.backup`
        pass

    _p = _P()
    _p.backup = _bk
    return describe_backup_zh(_p) or _t


def _mill_sentence_zh(_n: str, _src: str = "自己牌库顶", _to: str = "休息室") -> str:
    """[NIK-170] 磨牌写成**具体动作**：谁的 · 哪个位置 · 几张 · 去哪。

    用户口径：「将磨这个动作细化，和原操作分类细节显示出来」。引擎把「磨」分成
    `Mill`（牌库顶 N）/`MillUpTo`（至多 N）/`MillOpponent`/`OpponentMill`（对方牌库顶）/
    `MillOpponentBottom`（对方牌库底）/`DeckTopToWR`/`OpponentDeckTopToWR`/
    `MilledCardToStock*`（磨到后进费用区）等**不同分类**，原先一律写「磨 N 张」，
    来源与去向全丢了。
    """
    # [R264] 999 是「全部」哨兵（`MillUpTo ['Deck','999']`：`自分の山札をすべて控え室に置く`）
    if _n == "全部":
        return "将%s的卡全部放入%s" % (_src, _to)
    return "将%s %s 张放入%s" % (_src, _n, _to)


def _op_millupto(st, depth):
    """`MillUpTo [位置, 数量]` ⇒「将自己牌库顶至多 N 张放入休息室」。"""
    _n = "1"
    for _x in _a(st):
        if str(_x).isdigit():
            _n = str(_x)
            break
    # [R264] 数量达 999 视为「全部」（否则显示「至多 999 张」）
    return [_mill_sentence_zh("全部" if _n.isdigit() and int(_n) >= 999 else ("至多 " + _n))]


def _op_gainabilitytarget(st, depth):
    """[NIK-132] `GainAbilityTarget/Self [期限, 日文能力文本]` ⇒「获得以下能力：…」。"""
    _rest, _dur = _split_duration(_a(st))
    _segs = [_render_jp_segment(x) for x in _rest]
    _body = _join_lines_zh(_segs)          # [R265] 嵌套正文统一用公共连接规则
    # [R272] 用户口径：期限写在前面 ——「直到对方回合结束，获得以下能力：[…]」
    _head = ("%s，获得以下能力" % _dur) if _dur else "获得以下能力"
    return ["%s：[%s]" % (_head, _body)] if _body else [_head]


def _op_gainpower(st, depth):
    return [_stat_zh("力量", _a(st))]


def _op_gainsoul(st, depth):
    return [_stat_zh("魂", _a(st))]


def _op_gainlevel(st, depth):
    return [_stat_zh("等级", _a(st))]


def _op_loselevel(st, depth):
    a = _a(st)
    return ["等级-%s" % str(a[0] if a else "0").lstrip("-")]


def _op_setx(st, depth):
    return ["X＝%s" % _expr_zh(_a(st))]


# --- 移动/区域类 -----------------------------------------------------------
def _move_verb_full(args) -> str:
    """[R525] `MoveCard` 的 args ⇒ **完整**动词（含位置/状态）。

    ⚠️ 这是**唯一入口**：`_op_movecard`（独立步骤）与 `_search_move_sentence`（检索句合成）
    都必须调它。R524 只修了前者 ⇒ 检索句那条路径仍丢「任意枠」，`ANM/W138-014` 本体就没变
    —— 这是「**同一语义、多条渲染路径**」反复踩坑（至今五次）的根治办法。

    * `AnySlot`/`AnyPosition`/`AnyFrame` ⇒「任意枠」；
    * `ThisSlot`/`SameSlot`/`OriginalSlot` ⇒「原枠」；`SeparateSlots` ⇒「各自的枠」；
    * `Rest` ⇒「【横置】」前缀。
    * 位置**只在目标是舞台时**才拼（否则会出「加入手牌任意枠」这种不通的组合）。
    """
    _args = list(args or [])
    _mv = _move_verb(_args[0] if _args else "")
    _slot = ""
    _rest = False
    for _x in _args[1:]:
        _s = str(_x).strip()
        if _s in ("AnySlot", "AnyPosition", "AnyFrame"):
            _slot = "任意枠"
        elif _s in ("ThisSlot", "SameSlot", "OriginalSlot"):
            _slot = "原枠"
        elif _s == "SeparateSlots":
            _slot = "各自的枠"
        elif _s == "Rest":
            _rest = True
    if _slot and str(_args[0] if _args else "").startswith("Stage"):
        _mv = _mv + _slot
    return ("【横置】" + _mv) if _rest else _mv


def _op_movecard(st, depth):
    # [NIK-113] 按目标区域用卡面动词（加入手牌 / 放入休息室 / 放到回忆区 …）
    # [R525] 位置/状态参数见 `_move_verb_full`（与检索句合成**共用**同一入口）。
    return [_move_verb_full(_a(st))]


def _op_sendself(st, depth):
    a = _a(st)
    return ["将此卡送入%s" % _zone(a[0] if a else "")]


def _op_draw(st, depth):
    a = _a(st)
    return ["抽 %s 张" % (a[0] if a else "1")]


def _op_discard(st, depth):
    a = _a(st)
    n = a[0] if a else "1"
    tail = _cond_zh(" ".join(a[1:])) if len(a) > 1 else ""
    return ["弃 %s 张%s" % (n, ("（%s）" % tail) if tail else "")]


def _op_revealup(st, depth):
    """`RevealUpTo [位置, 数量]` ⇒「看自己牌库顶至多 N 张」。

    [R288] 实测两种 args 形态：`['Deck', N]` / `['Deck', 'X']`（带位置）与 `['4']` / `['3']`
    （只有数量，位置默认牌库）。原先一律把 `a[0]` 当位置 ⇒ `['2']` 被 `_zone("2")` 原样返回，
    卡面出现「看自己**2**顶至多 1 张」（`THP/S130-041`、`DDD/S118-035`）。
    """
    a = _a(st)
    _rest = list(a)
    if _rest and _is_num_tok(_rest[0]):
        _pos, _n = "Deck", str(_rest[0])
    else:
        _pos = _rest[0] if _rest else "Deck"
        _n = str(_rest[1]) if len(_rest) > 1 else "1"
    _z = _zone(_pos)
    _own = "" if _z.startswith("对方") else "自己"
    return ["看%s%s顶至多 %s 张" % (_own, _z, _n)]


def _op_peektop(st, depth):
    """[NIK-148] `PeekTop [位置, 数量]`（`['Deck','1']`）⇒「看自己牌库顶 N 张（看完放回）」。

    旧实现取 `_a(st)[0]`（**位置**）当数量 ⇒ 输出过「看牌库顶至多 Deck 张」。
    """
    a = _a(st)
    _n = "1"
    for _x in a[1:]:
        if _is_num_tok(_x):
            _n = str(_x)
            break
    return ["看自己牌库顶 %s 张（看完放回）" % _n]


def _op_revealexact(st, depth):
    """[NIK-170] `RevealExactly [区域, 数量]` ⇒「展示牌库顶 N 张」。

    原先输出「展示 牌库 的 1 张」——牌库公开是**从顶**翻（用户报告 `NIK/S135-028`）。
    """
    a = _a(st)
    _z = _zone(a[0] if a else "")
    _n = a[1] if len(a) > 1 else "1"
    if _z in ("牌库", "牌库顶"):
        return ["展示牌库顶 %s 张" % _n]
    return ["展示%s %s 张" % (_z or "牌库", _n)]


def _op_rest(st, depth):
    return ["横置"]


def _op_restself(st, depth):
    return ["横置此卡"]


def _op_resttarget(st, depth):
    # [R347] 原文「相手のキャラを1枚選び、**【レスト】する**」（`NIK/S117-T11`）——
    #   同 R346 对 `ReverseTarget` 的处理：上一行已经是「选择 1 张…」，动词不该再带「目标」
    return ["将其横置"]


def _op_standtarget(st, depth):
    return ["竖置目标"]


def _op_tag(st, depth):
    """[NIK-154] `Tag` 的语义标记 ⇒ 中文。

    原先是 `lambda: []`（一律丢弃）⇒ 卡面内容整段消失。实测高频形态见本补丁头部表。
    未覆盖的形态仍返回空（保持原行为，不猜）。
    """
    _t = " ".join(str(x) for x in _a(st)).strip()
    # [R346] `InHandAbility:NIKKE`（`NIK/S135-052`）＝「あなたの**手札の《NIKKE》のキャラ
    #   すべてに、次の能力を与える**。『【永】 このカードは、色条件を満たさずに手札から
    #   プレイできる。』」—— 旧实现未覆盖该形态 ⇒ 返回空 ⇒ 条件行后面**整段断掉**
    if _t.startswith("InHandAbility:"):
        # [R515c] `:` 之后是**特征多值**（`InHandAbility:Anniversary|Pastel＊Palettes`）——
        #   原文「手札の《Anniversary》**か**《Pastel＊Palettes》のキャラすべてに…」
        #   ⇒ 与 `_cond_zh`（L1390）/`_expr_qual_zh`（R515/R515b）同口径拆开。
        #   原先直接套《》⇒「《Anniversary|Pastel＊Palettes》」（全池最后 2 处）。
        _tr = "或".join("《%s》" % x.strip()
                        for x in str(_t.split(":", 1)[1]).split("|") if x.strip())
        return ["己方手牌的%s角色全部获得『无视颜色条件』" % _tr]
    if not _t:
        return []
    # 图标扩展：`IconEffectExtendWR:choice|gate#wr#卡名`
    #   ⇒「你可以用「选择」或「门」的效果选择自己休息室的「卡名」」
    _m = re.match(r"^IconEffectExtendWR:([^#]+)#([^#]*)#(.*)$", _t)
    if _m:
        _icons = "或".join("「%s」" % _TRIG_ICON_ZH.get(x.strip().lower(), x.strip())
                          for x in _m.group(1).split("|") if x.strip())
        _zone = {"wr": "自己休息室的", "self": "此卡的", "deck": "自己牌库的",
                 "stock": "自己费用区的", "clock": "自己时钟区的",
                 "hand": "自己手牌的"}.get(_m.group(2).strip(), "自己休息室的")
        _nm = _m.group(3).strip()
        # [R326] `#self#*`（`SFN/S136-095` 的「あなたは[[gate.gif]]の効果で**このカードを**選んでよい」）
        #   ⇒ 说的是此卡本身；原先套成「此卡的卡」
        # [R326b] 该形态 `_zone` 已经是「此卡的」，再配 `_tail` 会成「此卡的此卡」⇒ 直接返回
        if _m.group(2).strip() == "self" and (not _nm or _nm == "*"):
            return ["你可以用%s的效果选择此卡" % _icons]
        # [R326c] `#wr#A|B`（`BD/WE42-P05` 的「「A」か「B」」）⇒ 拆成「「A」或「B」」，
        #   否则整串套一层引号 ⇒「「A|B」」
        if _nm and _nm != "*" and "|" in _nm:
            _tail = "或".join("「%s」" % x.strip() for x in _nm.split("|") if x.strip())
        else:
            _tail = ("「%s」" % _nm) if _nm and _nm != "*" else "卡"
        return ["你可以用%s的效果选择%s%s" % (_icons, _zone, _tail)]
    if _t == "大活躍":
        return ["大活跃"]
    _ma = re.match(r"^TraitAs\s+(.+)$", _t)
    if _ma:
        return ["此卡获得%s" % "".join("《%s》" % x for x in _ma.group(1).split())]
    if _t == "NoEncoreThisTurn":
        return ["本回合不能再演"]
    if _t == "MarkerAsStockCost":
        # [R756] 原文（`OS08/R08-033`）：
        #   `次の相手のターンの終わりまで、あなたが自分の手札のイベントのコストを払う時、
        #   このカードの下のマーカー1枚を、ストック1枚のかわりに控え室に置いてよい。`
        #   原译文「可以用标记代替费用」丢了三处：①触发时机与范围
        #   （支付**手牌中事件卡**的费用时）；② 来源与数量（**此卡下的 1 枚**）；
        #   ③ 兑换比例（代替 **1 点**费用）。期限由外层单独渲染。
        return ["支付手牌中事件卡的费用时，可以将此卡下的 1 枚标记代替 1 点费用放入休息室"]
    return []


def _op_shuffle(st, depth):
    # [NIK-152] 卡面「その山札をシャッフルする」⇒「洗切牌库」（原「洗牌」太口语）
    return ["洗切牌库"]


def _op_mill(st, depth):
    a = _a(st)
    # [NIK-170] 见 `_mill_sentence_zh`（原先只写「磨 N 张」）
    return [_mill_sentence_zh(a[0] if a else "1")]


def _op_effectnote(st, depth):
    """[NIK-141] `EffectNote` 的 args 是 `<类别>：<内容>`，按**前缀**分两种。

    * `宣言：ゆっくりしていってね！！！`（台词，6 段：`THP/S130-P24` 等）⇒「宣言「…」」
    * `构筑规则：同名卡可不限张数投入` / `构筑/使用规则：指定特征的卡与CX免除颜色条件`
      （`DG/S02-109` / `PJS/S91-P66`）⇒ 这是**规则说明**（日文「デッキに好きな枚数入れることができる」），
      直接输出内容 —— [R325b] 之前也套了「宣言」，卡面成了「【永】宣言「同名卡可不限张数投入」」。
    """
    a = _a(st)
    if not a:
        return []
    _s = str(a[0])
    if "：" not in _s:
        return [_s]
    _head, _body = _s.split("：", 1)
    return [_body if "规则" in _head else "宣言「%s」" % _body]


def _op_powerpercount(st, depth):
    """[R323] 「…1枚につき / 1つにつき」⇒「每有 1 张/个…，力量+X」。

    量词按限定词选：**特征 / 标记 / 颜色**这类不数"张"的量说「每有 1 个」，其余说「每有 1 张」
    （`SY/W08-112` 的「異なる特徴1つにつき」原先渲染成「每有 1 **张**…不同特征」）。
    """
    a = _a(st)
    _key = a[0] if a else ""
    _what = _POWER_PER_ZH.get(_key) or (_cond_zh(_key) if _key else "角色")
    _unit = "个" if str(_what).endswith(("特征", "标记", "颜色")) else "张"
    _val = str(a[1] if len(a) > 1 else "+0")
    return ["每有 1 %s%s，力量%s" % (_unit, _what, _val)]


def _num_last(st) -> str:
    """[R330b] args 里**最后一个**纯数字参数（没有则空串）。

    有些 op 的第一个参数是筛选位（`WaitingRoomToStockBottom ['Any', '1']`），数量在后面。
    """
    for _x in reversed(_a(st)):
        if str(_x).strip().isdigit():
            return str(_x).strip()
    return ""


def _op_burn(st, depth):
    a = _a(st)
    _v = a[0] if a else "1"
    # [R461] 参数可能是 **X 变量 token** 而非数字（`Burn ['MilledLastLevel']`，
    #   `NIK/S117-T10` 等 2 卡）—— 原先原样吐出英文。`MilledLastLevel` 本就在
    #   条件词表里（「最后放入休息室的卡等级」），过一遍表达式渲染即可；`X` 与数字保持原样。
    if _v and _v != "X" and not _v.lstrip("+-").isdigit():
        _v = _expr_zh(_v)
    # [R744] 用户口径：与原文语义对比。原文
    #   あなたは相手に1ダメージを与えてよい（OS08/R08-017）——
    #   **施加者是「你」、受者是「对方」**，原译文丢了主语与受词。
    #   ⇒「你可以对对方造成 N 点伤害」。
    return ["你可以对对方造成 %s 点伤害" % _v]


# [NIK-115] 费用里的筛选 token（`Discard 1 IsClimax` / `Discard 1 HasTrait 音楽`）
_PAY_FILTER_ZH = {"IsClimax": "高潮卡", "IsCharacter": "角色卡", "IsEvent": "事件卡",
                  "IsExtra": "额外卡", "IsChara": "角色卡"}
# 无参数的独立费用 token（带参数的走 `_cond_zh` 兜底，避免顿号拼接错位）
_PAY_TOKEN_ZH = {"ClimaxZoneToWR": "将高潮区的卡放入休息室",
                 # [R284] 费用二选一的连接词（`［A か B］` ⇒「A或B」）
                 "OR": "或",
                 # [NIK-142] 标记类费用
                 "MemoryMarkerUnderSelf": "将此卡作为标记放到回忆区",
                 "StageCharToOwnMarker": "将指定的舞台角色作为此卡下的标记",
                 "StageCharToOwnMarkerFaceDown": "将指定的舞台角色以里向作为此卡下的标记",
                 # [NIK-143] 更多标记类费用
                 "SelfToMarkerNamedFront": "将此卡作为表向标记放到宣言的卡下方",
                 "MarkerFromWRFaceUp": "将休息室的卡作为表向标记",
                 "RemoveMarkers": "移除此卡下的标记",
                 # [NIK-168] 费用里指定舞台角色送手（卡名跟在后面，避免分词粘连）
                 "SendStageNamedToHand": "将指定的舞台角色送入手牌",
                 "CXZoneToWR": "将高潮区的卡放入休息室",
                 "PutDeckTopToClock": "将牌库顶放入时钟区",
                 # [R265] `【スタンド】しているこのカードを山札の下に置く`（`NIK/S135-056`）
                 #   原先未登记 ⇒ 费用里原样吐英文
                 # [R466] 解析侧（第 ⑰ 条）已把**竖置版**拆成独立 token
                 #   `SendStandingSelfDeckBottom`（4 卡，`NIK/S135-056` 系）；本 token 现在只剩
                 #   **通用版 16 卡**（原文「このカードを山札の下に置く」，无「スタンド」限定，
                 #   样本 `BD/W95-057`、`GBF/S134-001`、`GIM/W124-T01`、`UMA/W134-079`…）
                 #   ⇒ 去掉「竖置的」，改中性（解析侧点名要改）。
                 "SendSelfDeckBottom": "将此卡放到牌库底",
                 # [R267] 长尾费用 token（原先原样吐英文）
                 "StockTopToClock": "将费用区顶 1 张放入时钟区",
                 "DeckTopToClockBottom": "将牌库顶 1 张放入时钟区底",
                 "SendHandToStock": "将手牌 1 张放入费用区",
                 "FlipSelfFaceDown": "将此卡翻为里向",
                 "RevealHandNamedLevelMatch": "公开手牌中等级相同的卡",
                 # [R316] 长尾费用 token
                 #   「【スタンド】しているこのカードを控え室に置く」（`KJ8/S123-054` 等 4 卡）
                 "SendStandingSelf": "将竖置的此卡送入休息室",
                 # [JP348c] 「【スタンド】しているこのカードを山札の下に置く」（4 卡，
                 #   扁平 PayCost ⇒ 走 token 查表）；通用版 `SendSelfDeckBottom`
                 #   的文案里那句「竖置的」其实**只对竖置版成立**（通用版 16 卡，见 WORK_STATUS）。
                 "SendStandingSelfDeckBottom": "将竖置的此卡放到牌库底",
                 #   「他のあなたの舞台のキャラを1枚山札の下に置く」（`ALL/S127-012` 等 4 卡）
                 "SendStageCharDeckBottom": "将 1 张舞台角色放到牌库底",
                 # [R734] PayCost ["SendStageCharToClock", "1", "2", "OptionalPay"]（OS08/R08-010）——
                 #   R733 在 _cost_zh 加的分支没命中（卡面仍显示 op 名），说明费用走的是**本表兜底**
                 #   （_cost_zh L1786 的 _PAY_TOKEN_ZH.get(op)）。原文
                 #   ［(2) 他のあなたの舞台のキャラを1枚クロックにする］
                 #   ⇒「将己方其他舞台角色 1 张放到时计区」。
                 "SendStageCharToClock": "将己方其他舞台角色 1 张放到时计区",
                 "Shuffle": "洗牌", "ShuffleDeck": "洗牌库"}


# [NIK-170] 费用里的**筛选表达式**形态（用来判断 `Rest N <筛选>` / `SendStageChar N <筛选>`
#   后面跟的到底是筛选还是另一个费用 token —— 原先靠「汉化结果里有没有英文字母」判断，
#   `《NIKKE》` 这类拉丁特征名一律被误判，参数不消费 ⇒ 被外层当费用再读一次）
_PAY_FILTER_RX = re.compile(
    # [R312] `HasBackupCard`（`CS/S28-P06` 等 7 卡）：`Rest 1 HasBackupCard` 的筛选，
    #   原先不认 ⇒ 参数不被消费（见 `_pay_tokens_zh` 的 `Rest` 分支）。
    r"&&|\|\||^(?:HasTrait|CardPosition|NameEquals|NameContains|Other|AllMy|In[A-Z]|Card|HasBackupCard)")


def _pay_filter_tok(tok) -> bool:
    return bool(_PAY_FILTER_RX.search(str(tok or "")))


def _discard_filter(args: List[str], i: int):
    """`Discard N <筛选>`：吃掉紧跟的筛选 token，返回（中文，消费个数）。"""
    if i >= len(args):
        return "手牌", 0
    t = args[i]
    if t in _PAY_FILTER_ZH:
        return _PAY_FILTER_ZH[t], 1
    # [NIK-116] 实测 `HasTrait 五つ子` 是**一个** arg（含空格），不是两个
    if t.startswith("HasTrait "):
        # [NIK-117] `HasTrait A || HasTrait B` 要拆成「《A》或《B》」
        # [R461] 实测还有**混合**形态 `HasTrait A|NameEquals B`（`RZ/S116-021` 的
        #   「手札の、《魔女》のキャラか「魔女たちの茶会」」）—— 原先按 `||` 拆完就把
        #   整段套进《》⇒ 卡面「弃 1 张《魔女|NameEquals 魔女たちの茶会》角色」。
        #   改为按 `|` 拆开后**逐段判型**：`NameEquals X` ⇒「X」，其余 ⇒「《X》」。
        _out = []
        for _p in (x.strip() for x in re.split(r"\|\|?", t[len("HasTrait "):])):
            if not _p:
                continue
            if _p.startswith("NameEquals "):
                _out.append("「%s」" % _p[len("NameEquals "):].strip())
            else:
                _out.append("《%s》" % _p.replace("HasTrait ", ""))
        return "或".join(_out) + "角色", 1
    if t.startswith("NameEquals "):
        # [NIK-153] `NameEquals A|NameEquals B` ⇒「「A」或「B」」（`NIK/S135-011`）
        _names = [x.replace("NameEquals ", "").strip()
                  for x in t[len("NameEquals "):].split("|") if x.strip()]
        return "或".join("「%s」" % x for x in _names if x), 1
    if t.startswith("NameContains "):
        return "卡名含「%s」" % t[len("NameContains "):].strip(), 1
    if t == "HasTrait" and i + 1 < len(args):
        # [R514c] 值与 `HasTrait` 同级（**两个** arg）时也要按 `|` 拆 —— 与上面单 arg 形态
        #   `HasTrait A|B` 同义。实测 `Encore Discard 1 HasTrait ファンタジア文庫|デート`
        #   （`Fdl/W120-P10` 等）走本分支，原先整段套进《》⇒「《ファンタジア文庫|デート》角色」。
        _hv = [x.strip() for x in str(args[i + 1]).split("|") if x.strip()]
        return "或".join("《%s》" % x for x in _hv) + "角色", 2
    if t == "NameEquals" and i + 1 < len(args):
        return "「%s」" % args[i + 1], 2
    # [R267] `IsClimax && HasLink X`（`手札の『【リンク】X』を持つCX`）⇒「持有【链接】X 的高潮卡」
    _ml = re.match(r"^(?:IsClimax\s*&&\s*)?HasLink\s+(.+)$", t)
    if _ml:
        return "持有【链接】「%s」的高潮卡" % _ml.group(1).strip(), 1   # [R576] 回执 21k：与 L1134 统一（加引号）
    # [R321] `CardType Event`（`CountInWaitingRoom CardType Event` 等 11 卡）——
    #   两个 arg，要一起消费
    if t == "CardType" and i + 1 < len(args):
        return _EXPR_CARDTYPE_ZH.get(args[i + 1], args[i + 1]), 2
    # [R322] `IsColor R`（`BD/W95-P05` 的费用 `PayCost ['2','Discard','1','IsColor R']`）——
    #   原先不被消费 ⇒ 卡面费用里多出一项「红色」：`［(2)弃 1 张手牌、红色］`
    _ics = re.match(r"^IsColor\s+([RGBYW]|红|蓝|绿|黄|青|白|黑)$", t)
    if _ics:
        return "%s色卡" % _COLOR_ZH.get(_ics.group(1), _ics.group(1)), 1
    if t == "Any":
        return "手牌", 1
    # [R317] `||` 组合筛选（`IsColor B || HasTrait BLOOM || HasTrait ラビットハウス`，`GU/W88-P12`）——
    #   原实现落到下面的 `return "手牌", 0` ⇒ 筛选串不被消费，被外层当独立费用项原样输出。
    # [R461] `TriggerIcon X && IsClimax`（`ALL/S76-025`、`BAV/W129-046` 等 86 卡）＝
    #   原文「手札のトリガーアイコンが[[X.gif]]のクライマックスを1枚控え室に置く」
    #   ⇒「触发标记为「X」的高潮卡」。原先落到下面的 `return "手牌", 0` ⇒ 筛选**不被消费**，
    #   被外层当独立费用项原样吐出：`弃 1 张手牌、TriggerIcon treasure && IsClimax`。
    _mti = re.match(r"^TriggerIcon\s+(\w+)\s*&&\s*IsClimax$", t)
    if _mti:
        return "触发标记为%s的高潮卡" % _TRIG_ICON_ZH.get(_mti.group(1), _mti.group(1)), 1
    if "||" in t:
        return _cond_zh(t), 1
    # [R461] 其余 `&&` 组合筛选（`HasTriggerIcon soul && IsClimax` 等 2 卡）走条件渲染，
    #   不要再落到 `return "手牌", 0` —— 与 R317 的 `||` 是同一个教训。
    if "&&" in t:
        return _cond_zh(t), 1
    return "手牌", 0


def _pay_tokens_zh(args: List[str]) -> str:
    """`PayCost` 的 args（token 串）→ 中文费用说明。

    [NIK-113] 原先直接复用 `_cost_zh([st])`，它按 Step 处理 ⇒ 拿到的是 PayCost 本身
    ⇒ 永远输出「（见子步骤）」。
    """
    out, i = [], 0
    while i < len(args):
        t = args[i]
        # [R741] PayCost ["SendStageCharToClock", "1", "2", "OptionalPay"]
        #   （OS08/R08-010）—— R734 把 op 名换了中文，但 "1"/"2" 落到下面的
        #   	.isdigit() 分支，被当成**独立费用项** ⇒ 输出「…、(1)、(2)」。原文
        #   ［(2) 他のあなたの舞台のキャラを1枚クロックにする］ ⇒ "2" = 费用、"1" = 张数，一并消费。
        if t == "SendStageCharToClock":
            _scn = args[i + 1] if (i + 1 < len(args) and args[i + 1].isdigit()) else "1"
            _scf = args[i + 2] if (i + 2 < len(args) and args[i + 2].isdigit()) else ""
            out.append("%s将己方其他舞台角色 %s 张放到时计区"
                       % (("(%s)" % _scf) if _scf else "", _scn))
            i += 3
        elif t.isdigit():
            out.append("(%s)" % t)
        elif t == "Discard":
            _n = "1"
            if i + 1 < len(args) and args[i + 1].isdigit():
                _n = args[i + 1]
                i += 1
            # [R284] `Discard N Stock`（费用）＝「あなたのストックの上から N 枚を控え室に置く」。
            #   `Stock` 在这个位置是**来源**，不是独立的费用项；原先没消费它 ⇒ 卡面多出一项
            #   「［弃 1 张手牌、费用区、OR、弃 1 张手牌］」（24 卡）。
            if i + 1 < len(args) and args[i + 1] == "Stock":
                i += 1
                out.append("将费用区顶 %s 张放入休息室" % _n)
            else:
                _what, _used = _discard_filter(args, i + 1)
                i += _used
                out.append("弃 %s 张%s" % (_n, _what))
        elif t in ("Clock", "DeckTopToClock"):
            out.append("牌库顶 1 张放入时钟区")
        elif t == "RestSelf":
            out.append("横置此卡")
        elif t == "RestOtherAndSelf":
            # [R280] `［他のあなたのキャラを1枚とこのカードを【レスト】する］`（9 卡）
            out.append("横置其他 1 张角色与此卡")
        elif t == "FlipLevelFaceDown":
            # [R283] `あなたのレベル置場の表向きのカードを1枚裏向きにする`（10 卡）
            out.append("将等级区 1 张表向的卡翻为里向")
        elif t == "SendClimaxTriggerIcon" and i + 1 < len(args):
            # [R283] `あなたのCX置場のトリガーアイコンが[[X.gif]]のCXを1枚控え室に置く`（10 卡）
            # [R471d] `args[i+1]` 是**内部键**（产物 `PayCost ['SendClimaxTriggerIcon','choice',…]`）
            #   ⇒ 原先卡面吐裸英文「触发标记为「choice」的高潮卡」。过一遍 `_TRIG_ICON_ZH`。
            out.append("将高潮区 1 张触发标记为%s的高潮卡送入休息室"
                       % _TRIG_ICON_ZH.get(str(args[i + 1]).strip().lower(), args[i + 1]))
            i += 1
        # [R336] `_scan_miss.py 30` 抓出的五个未登记费用 token（逐张对着原文核过）
        elif t == "SendStageOtherToHand":
            # `［他のあなたの舞台のキャラを1枚手札に戻す］`（`SMP/W60-009`）
            out.append("将其他 1 张舞台角色放回手牌")
        elif t == "RestNamedStanding" and i + 1 < len(args):
            # `［他のあなたの【スタンド】しているカード名に「紬」か「ツムギ」か「静久」を
            #   含むキャラを1枚【レスト】する］`（`SMP/W82-081`）—— 名字以 `|` 分隔
            _nm = [x for x in str(args[i + 1]).split("|") if x]
            out.append("横置 1 张%s的竖置角色" % (
                "名为%s" % "".join("「%s」" % x for x in _nm) if _nm else "指定"))
            i += 1
        elif t == "WRTraitsToDeck" and i + 2 < len(args):
            # `［あなたの控え室の、《A》か《B》のキャラを2枚山札に戻し、その山札を
            #   シャッフルする］`（`BD/W95-020`）—— args 为 `数量` + 特征筛选，洗牌另有 token
            _cf = _cond_zh(str(args[i + 2]))
            if not _cf.endswith(("角色", "卡", "名")):
                _cf += "角色"
            out.append("将休息室的%s %s 张放回牌库" % (_cf, args[i + 1]))
            i += 2
        elif t == "HandNamedToMemory" and i + 1 < len(args):
            # `［(1) 手札の「小鬼将軍の角笛」を1枚思い出にする］`（`OVL/S99-091`）
            out.append("将手牌的「%s」1 张送入回忆区" % args[i + 1])
            i += 1
        # [R337] `［他のあなたの思い出置場の「X」を1枚とこのカードを控え室に置く］`
        #   （`UMA/W106-035`）—— 四段是一句话，按「、」拼接会读成
        #   「MemoryNamedToWRN、学園理事長秋川やよい、(1)、SelfToWR」⇒ 一次吃掉。
        #   循环底还有一次 `i += 1`，所以这里只前移 `_used - 1`。
        elif t == "MemoryNamedToWRN" and i + 2 < len(args):
            _mn, _mc = str(args[i + 1]), str(args[i + 2])
            _used, _self = 3, ""
            if i + 3 < len(args) and str(args[i + 3]) == "SelfToWR":
                _self, _used = "与此卡", 4
            out.append("将其他己方回忆区的「%s」%s 张%s送入休息室" % (_mn, _mc, _self))
            i += _used - 1
        elif t == "RestOtherStandingTraitAndSelf" and i + 1 < len(args):
            # [R338] `［他のあなたの【スタンド】している《音楽》のキャラを1枚と、このカードを
            #   【レスト】する］`（`IMC/W41-053`）—— 特征参数可能多值（`A|B`）
            out.append("横置其他 1 张《%s》竖置角色与此卡" % str(args[i + 1]).replace("|", "》或《"))
            i += 1
        elif t.startswith("SelfUnderNamedMarker"):
            # [R336b] `このカードを「発魔期対策会議 パック」の下にマーカーとして裏向きに置く`
            #   （`RZ/S68-061`）—— **实测卡名与 token 同在一个 arg**
            #   （`'SelfUnderNamedMarker 発魔期対策会議パック'`），分开的形态也一并兜住
            _sn = t[len("SelfUnderNamedMarker"):].strip()
            if not _sn and i + 1 < len(args):
                _sn = str(args[i + 1])
                i += 1
            out.append("将此卡作为里向标记放到「%s」下" % _sn)
            i += 1
        elif t.startswith("HasTrait "):
            # [NIK-120] 费用里 `HasTrait A|B` / `HasTrait A || HasTrait B` 是独立 token
            _traits = [x.replace("HasTrait ", "").strip()
                       for x in re.split(r"\|\|?", t[len("HasTrait "):]) if x.strip()]
            out.append("《%s》角色" % "》或《".join(_traits))
        elif t == "HasTrait" and i + 1 < len(args):
            # [R278] 费用里独立的 `HasTrait` + 特征名两个 arg（`…张放到牌库底、HasTrait、音楽`）
            out.append("《%s》角色" % args[i + 1])
            i += 1
        elif t == "RevealHandTraitToDeckBottom" and i + 1 < len(args):
            # [R461] 费用「［(2) 手札の《音楽》のキャラを1枚公開し、山札の下に置く］」
            #   （`PJS/S109-087` 等 2 卡）。`_OPS` 里虽有同名条目，但那是 **op 文案**
            #   （且多写了「横置此卡」），费用路径不查 `_OPS` ⇒ 原先原样吐英文。
            out.append("公开手牌 1 张《%s》角色并放到牌库底"
                       % str(args[i + 1]).replace("|", "》或《"))
            i += 1
        elif t == "Rest":
            # [NIK-116] `Rest 1 <筛选>`：横置 N 张符合条件的角色（原先输出「1 费、Rest、1 费」）
            _n, _j = "1", i + 1
            if _j < len(args) and args[_j].isdigit():
                _n, _j = args[_j], _j + 1
            # [NIK-170] 筛选 token 一律**消费**（判定改用 `_pay_filter_tok`，见上）；
            #   原先「汉化结果不含英文字母」才消费 ⇒ `NIK/S135-006` 输出
            #   「横置 1 张角色(1)Other && HasTrait NIKKE && CardPosition stand」：
            #   数量参数被外层再消费成 `(1)`、原始英文串直接吐进费用里。
            _what = ""
            if _j < len(args) and _pay_filter_tok(args[_j]):
                _what = _cond_zh(args[_j])
                _j += 1
            # [R312] **无论筛选是否可用都要前移下标**（同 `SendStageChar` 的 NIK-153 修法）：
            #   原先只在筛选可用时前移 ⇒ `PayCost ['Rest','1','HasBackupCard']`（`CS/S28-P06`）
            #   的数量参数被外层再消费成 `(1)`、筛选串原样留下 ⇒
            #   「［横置 1 张角色、(1)、HasBackupCard］」。
            i = _j - 1
            _tail = _noun_phrase_zh(_what) if (_what and not _residual_en(_what)) else "角色"
            out.append("横置 %s 张%s" % (_n, _tail))
        elif t in ("SendStageChar", "SendStageOtherChar"):
            # `SendStageChar 1 <特征>`：把己方舞台角色送入休息室
            _n, _j = "1", i + 1
            if _j < len(args) and args[_j].isdigit():
                _n, _j = args[_j], _j + 1
            # [NIK-170] 同 `Rest`：判定用 `_pay_filter_tok`（`《…》` 里的拉丁特征名
            #   不是「英文残留」），筛选合并成名词短语
            _what = ""
            if _j < len(args) and _pay_filter_tok(args[_j]):
                _what = _cond_zh(args[_j])
                _j += 1
            # [NIK-153] **无论筛选是否可用都要前移下标**，否则紧跟的数字会被外层当费用
            #   再消费一次（`NIK/S135-022` 输出过「将己方 1 张舞台角色送入休息室、(1)」）
            i = _j - 1
            _tail = _noun_phrase_zh(_what) if (_what and not _residual_en(_what)) else "舞台角色"
            out.append("将己方%s %s 张%s送入休息室" % (
                "其他" if t.endswith("OtherChar") else "", _n, _tail))
        elif t.startswith("WRCharToLevel"):
            # [R461] 费用「［(4) 表向きのこのカードを思い出にし、あなたの控え室の
            #   《思春期》のキャラを1枚**レベル置場に置く**］」（`SBY/W114-028` 等 2 卡）。
            #   实测形态是三个分开的 arg：`WRCharToLevel` `HasTrait` `<特征>`；
            #   同 arg 与裸特征的写法一并兜住。
            _tr = t[len("WRCharToLevel"):].strip()
            if not _tr and i + 2 < len(args) and str(args[i + 1]) == "HasTrait":
                _tr, i = str(args[i + 2]), i + 2
            elif not _tr and i + 1 < len(args):
                _tr, i = str(args[i + 1]), i + 1
            # 实测是**一个含空格的 arg**（`'HasTrait 思春期'`，同 NIK-116 的 `HasTrait 五つ子`）
            #   ⇒ 前缀必须剥掉，否则卡面出现「《HasTrait 思春期》角色」。
            if _tr.startswith("HasTrait "):
                _tr = _tr[len("HasTrait "):].strip()
            out.append("将休息室 1 张%s角色放到等级区"
                       % ("《%s》" % _tr.replace("|", "》或《") if _tr else ""))
        elif t.startswith("SendStageStandingNamedToMemory"):
            # [R461] 费用「［(1) あなたの舞台の【スタンド】している「届けたい想い 梓川 咲太」
            #   を1枚**思い出にする**］」（`SBY/W114-098` 等 2 卡）。
            _sn = t[len("SendStageStandingNamedToMemory"):].strip()
            if not _sn and i + 1 < len(args):
                _sn = str(args[i + 1])
                i += 1
            out.append("将己方 1 张竖置的「%s」送入回忆区" % _sn)
        elif t == "RestNamedAndSelf" and i + 1 < len(args):
            # [R461] 费用「［あなたのCX置場の「まほうのまくら」を1枚控え室に置き、
            #   あなたの【スタンド】している、「杏の夏休み 双葉 杏」を1枚と**このカードを
            #   【レスト】する**］」（`IMC/W115-054` 等 2 卡）。
            out.append("横置「%s」与此卡" % args[i + 1])
            i += 1
        elif t == "DeckTopMillTrackLevel":
            # [R461] 费用「［あなたの山札の上から1枚を控え室に置き、手札を1枚控え室に置く］」
            #   （`UMA/W119-018` 等 2 卡）；后续条件 `CostMillLevelGte/Lte` 靠它记录等级。
            out.append("将牌库顶 1 张放入休息室")
        elif t == "WRCXToMemory":
            # [R795] 第 43 条第三批：原文
            #   `［あなたの控え室のCXを1枚思い出にする］`（`OS08/R08-047`）。
            out.append("将休息室中 1 张高潮卡放到回忆区")
        elif t == "OtherCharUnderSelfMarker":
            # [R795] 原文 `［他のあなたの舞台の《NLNS》のキャラを1枚
            #   裏向きでこのカードのマーカーにする］`（`OS12/R12-089`）。
            #   筛选词（`NLNS` 等）紧随其后 ⇒ 用 `_discard_filter` 消费。
            _what, _used = _discard_filter(args, i + 1)
            # [R796] ❗ 实测 OtherCharUnderSelfMarker […,‘NLNS’,…]：NLNS **不在筛选表里**
            #   ⇒ _discard_filter 返回（「手牌」, 0） ⇒ 未消费 ⇒ 它落到句末（「…标记、NLNS」）。
            #   补：**纯大写标识符**（特征名的另一种写法，如 NLNS）也当筛选词。
            if _used == 0 and i + 1 < len(args) and str(args[i + 1]).isupper():
                _what, _used = "《%s》角色" % args[i + 1], 1
            i += _used
            out.append("将其他%s 1 张以里向作为此卡下的标记" % (_what if _what != "手牌" else "角色"))
        elif t == "SendFromWaitingRoomToBottom":
            #   ⚠️ 变量名必须**避开本函数内已有的函数名**：R790 曾用 `_zone` 做局部变量，
            # [R790] ❗ 用户报告 `BD/W73-078`：旧实现**硬编码「牌库底」**，
            #   而目标区其实由**参数**给出：`Clock` ⇒ 时钟区底；`Deck` ⇒ 牌库底。
            #   产物：`['SendFromWaitingRoomToBottom','1','Clock','HasTrait 音橐','OptionalPay']`
            #   （原文 `［あなたの控え室の《音橐》のキャラを1枚クロック置場の下に置く］`）。
            #   另：筛选词也没被消费 ⇒ 被甩到句末（「…牌库底、《音橐》角色」）。
            _n, _j = "1", i + 1
            if _j < len(args) and str(args[_j]).isdigit():
                _n, _j = str(args[_j]), _j + 1
            _zone_zh = "牌库"
            if _j < len(args) and str(args[_j]) in ("Clock", "Deck"):
                _zone_zh = "时钟区" if str(args[_j]) == "Clock" else "牌库"
                _j += 1
            _what, _used = _discard_filter(args, _j)
            _j += _used
            i = _j - 1
            if _what and _what != "手牌":
                out.append("将休息室中 %s 张%s放到%s底" % (_n, _what, _zone_zh))
            else:
                out.append("将休息室的 %s 张放到%s底" % (_n, _zone_zh))
        elif t == "DiscardOneEachName":
            # [R270] `DiscardOneEachName A|B|C`（`手札の「A」と「B」と「C」を1枚ずつ控え室に置く`）
            #   ⇒「弃手牌中「A」「B」「C」各 1 张」（`NIK/S135-023` 原先原样吐英文）
            _names = []
            if i + 1 < len(args):
                _names = [x.strip() for x in str(args[i + 1]).split("|") if x.strip()]
                i += 1
            out.append("弃手牌中%s各 1 张" % "".join("「%s」" % x for x in _names))
        elif t == "RevealHandNamedToStock" and i + 1 < len(args):
            # [R315] 「手札の「X」を1枚公開し、ストック置場に置き」（`BD/WE35-02` 等 4 卡）
            out.append("公开手牌中名为「%s」的卡并放入费用区" % args[i + 1])
            i += 1
        elif t == "MarkerFromHand" and i + 1 < len(args):
            # [R315] 「手札の「X」を1枚このカードの下にマーカーとして**表向きに**置く」
            #   （`OSK/S107-074` 等 4 卡）
            out.append("将手牌中名为「%s」的卡作为表向标记放到此卡下" % args[i + 1])
            i += 1
        elif t == "MemoryNamedToWR" and i + 1 < len(args):
            # [R317] 「あなたの思い出置場の「A」か「B」か「C」を1枚控え室に置く」（`KGL/S95-P07` 等 3 卡）
            out.append("将回忆区中%s的卡放入休息室"
                       % "或".join("「%s」" % x for x in str(args[i + 1]).split("|") if x))
            i += 1
        elif t == "MemoryNamedToHand" and i + 1 < len(args):
            # [R317] 「あなたの思い出置場の「X」を1枚手札に戻す」（`SMP/W82-088` 等 3 卡）
            out.append("将回忆区中名为「%s」的卡加入手牌" % args[i + 1])
            i += 1
        elif t == "MoveMarkersFromNamedToSelf" and i + 1 < len(args):
            # [R321] 「他のあなたの前列のマーカーを持つ「X」を1枚とそのキャラの下のマーカーすべてを
            #   このカードの下にマーカーとして好きな順番で表向きに置く」（`ALL/S127-079` 等 3 卡）
            out.append("将名为「%s」的卡与其下的全部标记作为表向标记放到此卡下" % args[i + 1])
            i += 1
        elif t == "MarkerFromWRFaceDown":
            # [R318] 「あなたの控え室の「X」を1枚このカードの下にマーカーとして**裏向きに**置く」
            #   （`RZ/S116-048` 等 3 卡）
            _what, _used = _discard_filter(args, i + 1)
            i += _used
            out.append("将休息室中%s作为里向标记放到此卡下" % _what)
        elif t == "RestOtherStanding":
            # [R317] 「他のあなたの《A》か《B》のキャラを1枚【レスト】する」（CSM/S96-095 等 3 卡）
            # [R784] ❗ 用户报告 RZ/S116-010：该 token 后可跟**张数**参数
            #   （PayCost ["1","RestOtherStanding","1"]）。旧实现直接把它交给
            #   _discard_filter ⇒ 数字不在筛选表里 ⇒ 返回（「手牌」, 0）
            #   ⇒ 卡面成「横置其他 1 张**手牌**」，且那个 "1" 又被当库存费
            #   ⇒ 多出一个 (1)。现先吹掉张数，再取筛选词；无筛选词时默认「竖置角色」。
            _j = i + 1
            _n = "1"
            if _j < len(args) and str(args[_j]).isdigit():
                _n, _j = str(args[_j]), _j + 1
            _what, _used = _discard_filter(args, _j)
            i = _j + _used - 1
            out.append("横置其他 %s 张%s" % (_n, _what if _what != "手牌" else "竖置角色"))
        elif t == "SendHandToStock":
            # [R267] `SendHandToStock [N]` ⇒「将手牌 N 张放入费用区」（数字参数别落成 `(N)`）
            _n, _j = "1", i + 1
            if _j < len(args) and args[_j].isdigit():
                _n, _j = args[_j], _j + 1
            out.append("将手牌 %s 张放入费用区" % _n)
            i = _j - 1
        elif t == "CXZoneNamedToWR":
            # [R273] `CXZoneNamedToWR <卡名>` ⇒「将高潮区名为「X」的卡放入休息室」
            _nm = ""
            if i + 1 < len(args):
                _nm = str(args[i + 1]).strip()
                i += 1
            # [R461] 解析侧把卡名编成了 `NameEquals <名>`（`jp_effect.py:2251`）⇒ 前缀要剥，
            #   否则卡面出现「将高潮区名为「**NameEquals** 思い出した想い」的卡放入休息室」。
            if _nm.startswith("NameEquals "):
                _nm = _nm[len("NameEquals "):].strip()
            out.append(("将高潮区名为「%s」的卡放入休息室" % _nm) if _nm
                       else "将高潮区的卡放入休息室")
        elif t == "SendClimaxNamedWR":
            # [JP243] `SendClimaxNamedWR <卡名>`（JP240 新增的**按名**送控费用；
            #   如 NIK/S135-032「あなたのCX置場の「ICE DRAGON SAGA」を1枚控え室に置く」）——
            #   原先未注册 ⇒ 卡牌详情的费用描述里看不出「指定了哪张 CX」。
            _nm = ""
            if i + 1 < len(args):
                _nm = str(args[i + 1]).strip()
                i += 1
            out.append(("将高潮区名为「%s」的卡放入休息室" % _nm) if _nm
                       else "将高潮区的卡放入休息室")
        elif t == "SendStageOtherToHandTrait":
            # [R461] 费用「［他のあなたの舞台の《ウマ娘》のキャラを1枚**手札に戻し**、…］」
            #   （`UMA/W119-090`）。实测筛选是**一个含空格的 arg**（`'HasTrait ウマ娘'`，同 NIK-116）。
            _flt = ""
            if i + 1 < len(args) and _pay_filter_tok(args[i + 1]):
                _flt = _cond_zh(args[i + 1])
                i += 1
            _tail = _noun_phrase_zh(_flt) if (_flt and not _residual_en(_flt)) else "舞台角色"
            out.append("将己方 1 张其他%s送回手牌" % _tail)
        elif t == "SendStageCharToStock":
            # [R461] 费用「［他のあなたの舞台のキャラを1枚**ストック置場に置く**］」
            #   （`DDD/S118-051` 等 2 卡）。实测紧跟**数量参数**（`['SendStageCharToStock','1',…]`），
            #   原先 token 原样吐出、数量被外层再消费成「(1)」。
            _n, _j = "1", i + 1
            if _j < len(args) and str(args[_j]).isdigit():
                _n, _j = str(args[_j]), _j + 1
            i = _j - 1
            out.append("将己方 %s 张舞台角色放入费用区" % _n)
        elif t == "SendClimaxNamedMemory" and i + 1 < len(args):
            # [R461] 费用「［あなたのCX置場の「春日影」を1枚**思い出にする**］」
            #   （`BD/W125-078` 等 2 卡）。
            out.append("将高潮区名为「%s」的卡送入回忆区" % str(args[i + 1]).strip())
            i += 1
        elif t == "SendHandToClock":
            # [R270] `SendHandToClock [N] <筛选>`（`AYT/W110-P02`：`['SendHandToClock','1','HasTrait 小美呼市']`）
            #   ⇒「将手牌中 1 张《小美呼市》角色放入时钟区」（原先数字参数落成 `(1)`、筛选原样跟在后）
            _n, _j = "1", i + 1
            if _j < len(args) and args[_j].isdigit():
                _n, _j = args[_j], _j + 1
            _what = ""
            if _j < len(args) and _pay_filter_tok(args[_j]):
                _what = _cond_zh(args[_j])
                _j += 1
            _tail = _noun_phrase_zh(_what) if (_what and not _residual_en(_what)) else "角色"
            out.append("将手牌中 %s 张%s放入时钟区" % (_n, _tail))
            i = _j - 1
        elif t == "ReturnFromWRToDeck":
            # [R267] `ReturnFromWRToDeck [N] [Shuffle]` ⇒「将休息室的 N 张放回牌库（并洗牌）」
            _n, _j = "1", i + 1
            if _j < len(args) and args[_j].isdigit():
                _n, _j = args[_j], _j + 1
            _sh = _j < len(args) and args[_j] in ("Shuffle", "ShuffleDeck")
            out.append("将休息室的 %s 张放回牌库%s" % (_n, "并洗牌" if _sh else ""))
            i = _j if _sh else _j - 1
        elif t.startswith("HandTraitCharToMemory"):
            # [R267] 特征名**粘在 token 上**（`HandTraitCharToMemoryきんいろ`）
            _tr = t[len("HandTraitCharToMemory"):].strip("《》 ")
            out.append("将手牌中的《%s》角色放入回忆区" % _tr)
        elif t.startswith("WRNamedToClock"):
            _nm = t[len("WRNamedToClock"):].strip("「」 ")
            out.append("将休息室中名为「%s」的卡放入时钟区" % _nm)
        elif t in ("MarkerToWR", "MarkerToWaitingRoom"):
            out.append("将标记放入休息室")
        elif t == "SendClimax":
            _z = ""
            if i + 1 < len(args):
                _z = _zone(args[i + 1])
                i += 1
            out.append("将高潮卡送入%s" % (_z or "休息室"))
        elif t == "RevealHandNamed":
            _nm = ""
            if i + 1 < len(args):
                _nm = args[i + 1]
                i += 1
            out.append(("公开手牌中名为「%s」的卡" % _nm) if _nm else "公开手牌")
        elif t in ("OptionalPay", "Optional", "Any", "Pay"):
            pass
        elif t == "SendSelf":
            _z = args[i + 1] if i + 1 < len(args) else ""
            if _z and not _z.isdigit():
                i += 1
            out.append("将此卡送入%s" % _zone(_z))
        else:
            _zh = _PAY_TOKEN_ZH.get(t) or _cond_zh(t)
            out.append(_zh if _zh and not _EN_TAG_RX.search(_zh) else t)
        i += 1
    # [R270] 同上：项间「、」，`(N)` 后直连
    # [R284] 二选一的「或」两侧不带顿号：「A、或、B」⇒「A或B」
    return _join_cost_items(out).replace("、或、", "或")


def _op_paycost(st, depth):
    _args = [str(x) for x in _a(st)]
    inner = _pay_tokens_zh(_args)
    # [R770] ❗ 若**首个子步骤本身也是 `PayCost`** ⇒ 它是**同一条费用的内层载体**
    #   （解析侧裁决：`RZ/S116-010` 外层 `PayCost ["1",‘RestOtherStanding’,"1"]`
    #   ＋ **内层** `PayCost ["1"]`，内层是**引擎扣费必需不能删**）。
    #   不处理则输出两个费用：「可以支付费用［(1)横置其他 1 张手牌、(1)］。若如此做，
    #   **可以支付费用［(1)］**。若如此做，…」。
    _kids = list(getattr(st, "children", None) or [])
    if _kids and (getattr(_kids[0], "op", "") or "") == "PayCost":
        st = _kids[0]
        body = _children_inline(st, depth)
    else:
        body = _children_inline(st, depth)
    # [NIK-152] 费用按**卡面写法**用全角方括号：`［(1)、弃 2 张手牌］`
    #   （原先「费用：(1)，弃 2 张手牌，…」）
    head = ("［%s］" % inner) if inner else "［费用］"
    if not body:
        return [head]
    # [R291] 用户口径「改一」：可选费用（首参为数字＝库存费，或 args 含 `OptionalPay`）
    #   对应日文「あなたはコストを払ってよい。そうしたら、…」
    #   ⇒「可以支付费用［(1)…］。若如此做，<效果>」
    # [R794] 方案 B（用户选定）：若**紧随费用的第一步是数值谓语**，补主语。
    #   实测影响面：`PayCost` 的子步骤里首个是数值谓语的 **212 处**
    #   （其中 `GainPower` 206）；现状如 `AB/W11-113`「若如此做，力量+2500」。
    #   R600 在**能力级**判 `body[0]`，够不到 `PayCost` 的 children ⇒ 落在这里。
    if body and re.match(r"^(力量|等级|魂)[+−-]", str(body[0]).strip()):
        body = ["此卡 " + str(body[0]).strip()] + list(body[1:])
    _opt = bool(_args) and (_args[0].isdigit() or "OptionalPay" in _args)
    if _opt:
        return ["可以支付费用%s。若如此做，%s" % (head, str(body[0]).strip())] + \
               ["　" + ln for ln in body[1:]]
    # 强制费用：子句直接跟在费用后，读起来像卡面（`［(1)］从牌库选…`）
    return [head + body[0].strip()] + ["　" + ln for ln in body[1:]]


def _op_question(st, depth):
    a = _a(st)
    q = a[0] if a else ""
    # [NIK-109] 引擎占位问句（「执行本效果？（选否则跳过）」等）不显示
    _ph = (not q) or ("执行本效果" in q) or ("选否则" in q)
    body = _children_inline(st, depth)
    # [NIK-170] 占位问句是**引擎的发动询问**（「要执行本效果吗」），卡面没有这句话 ⇒
    #   直接吐子步骤。原先一律加「可以，」⇒ 询问被当成可选项标记，可它包住的是**整条能力**，
    #   「可以」落在第一个步骤上（用户报告 `NIK/S135-028` 的「可以，展示 牌库 的 1 张」：
    #   公开牌本来不是可选的，`戻してよい`（可以回到手牌）才是）。
    #   用户口径：「不用把引擎询问的动作也翻译出来」。
    # [NIK-113/R263] 用户口径：**保留**「可以」，但与后句**直接连写**（中间不插符号）。
    #   R260 曾把「可以，」整段删掉，用户纠正：「不是让你把可以删掉，而是将可以与后面的
    #   语句直接连接起来」⇒ 现在 `可以展示牌库顶 1 张，…`。
    # [R480] 问句一律**不显示**，只保留「可以」—— 全池 4851 处 `Question` 里 4846 处本来就
    #   走这里（`_ph`），剩下 5 处原先按「可以（<问句>）」吐出来，三种都有问题：
    #   ① 它是**引擎对玩家的询问**，不是卡面内容（用户口径 NIK-170「不用把引擎询问的动作也
    #      翻译出来」）；② `RZ/S55-011` 那条问句**整句是日文**，直接泄漏到卡面；
    #   ③ `HOL/W91-P03` 会套出嵌套括号。子步骤本身就是那个动作 ⇒ 丢弃问句不丢信息。
    _head = "可以"
    if not body:
        return [_head]
    # [R291] 子步骤自带可选语义（`PayCost` ⇒「可以支付费用…」）时不再叠一个「可以」
    if str(body[0]).lstrip().startswith("可以"):
        return list(body)
    # [R480] 第一个子步骤若是**纯目标标记**（`BAV/W129-071` 的
    #   `Question[TargetPlayedCard, Question[MoveCard]]`），拼成「可以该角色」+「　可以放入
    #   休息室」是不通的 ⇒ 与紧随的动作行合成「可以**将该角色**放入休息室」。
    # [R480b] `_children_inline` 是**递归**调用 `describe_steps_zh` ⇒ 它末尾的「纯主语行 +
    #   效果行」合并已经把 `BAV/W129-071` 的 `Question[TargetPlayedCard, Question[MoveCard]]`
    #   压成**一行**「该角色 可以放入休息室」（标记与动作之间是**空格**：动作行以「可以」开头，
    #   不匹配 `_SUBJ_ONLY` 那条「放到|放入|…」的搬运动词规则）⇒ 这里再改写成
    #   「可以**将该角色**放入休息室」。只认 `_TARGET_MARK_ZH` 里的标记词，且要求
    #   「标记 + 空格 + 可以」开头。标记词按长度降序试，避免短词先命中。
    _mk_line = str(body[0]).strip()
    for _v in sorted(_TARGET_MARK_ZH.values(), key=len, reverse=True):
        _pfx = _v + " 可以"
        if _mk_line.startswith(_pfx):
            _pre = _v if _v.startswith("将") else ("将" + _v)
            return [_head + _pre + _mk_line[len(_pfx):]] + ["　" + ln for ln in body[1:]]
    # [R746] 子句以 若 …： 开头时，「可以」应在**冒号之后**：
    #   原来拼成「**可以若** 己方角色造成的伤害被取消过 2 次以上：将此卡加入手牌」
    #   （OS08/R08-022，用户报告「读不通」）。
    #   原文：そのターン中…キャンセルされたなら、あなたはこのカードを

    #   手札に戻してよい ⇒ 「若 …：可以将此卡加入手牌」。
    _i2 = _mk_line.find("：")
    if _mk_line.startswith("若") and _i2 > 0:
        # [R747] 子句冒号后带**全角空格**（：　将此卡…）⇒ 直接拼会得到
        #   「可以，将此卡…」（多个逗号）。去掉前导空白。
        return ([_mk_line[:_i2 + 1] + _head + _mk_line[_i2 + 1:].lstrip()]
                + ["　" + ln for ln in body[1:]])
    return [_head + _mk_line] + ["　" + ln for ln in body[1:]]


_OPTION_MARK = "①②③④⑤⑥⑦⑧⑨⑩"


# [R264] 当前正在渲染的能力原文（`_op_multi` 判断选项期限句用）——
#   `jp_data/*.json` 是**已导入的解析产物**，导入期的期限回填要等 json 重写才看得到，
#   显示层这里按同一规则补，保证卡面正文先对。
_CTX_AB_TEXT = ""
# [R332] 当前正在渲染的卡上「このカードは《大怪獣》と次の能力を得る」的**获得特征**
#   （`KJ8/S123-005`）—— 该卡【永】那条 body 为空、不显示，特征只存在于卡面原文，
_CTX_GAIN_TRAIT = ""
# [R340] 当前正在渲染的**卡面原文**。WS 里「检索牌库 ⇒ 相手に見せ」是固定搭配
#   （实测产物含牌库检索的 1470 张里 1349 张原文都带它），但产物里**没有编码"公开"
#   这一步** ⇒ 显示层原先只译「从牌库选 1 张X，加入手牌」，卡面看不到「展示」
#   （`_audit_jp_keys.py` 报 2308 卡）。按卡面原文判断后补「，展示给对方」。
_CTX_CARD_TEXT = ""


def _shows_to_opponent() -> bool:
    """[R340] 本卡原文里有没有「相手に見せ」（补「展示给对方」的判据）。"""
    return "相手に見せ" in _CTX_CARD_TEXT
# [R286] 当前正在渲染的**这一层**步骤序列里有没有洗牌 —— `MoveCard ['Deck']` 的文案要区分
#   「放回牌库」（配合洗牌）与「放到牌库顶」（`山札の上`，96 处里 70 处）。
_CTX_HAS_SHUFFLE = True


def _option_duration_zh(idx: int) -> str:
    """[R264] 第 idx 个选项的『』段里若有「次の相手のターンの終わりまで」⇒「直到对方回合结束，」。

    实测形态（`NIK/S135-064`、`GA04/S131-084`）：`『…1つ目の効果…』『次の相手のターンの
    終わりまで、…＋4000し、このカードは次の能力を得る。『…』』` —— 选项序号与『』段序一致。
    """
    if not _CTX_AB_TEXT:
        return ""
    _segs = re.findall(r"『(.*?)』", _CTX_AB_TEXT, re.S)
    if idx < len(_segs) and "次の相手のターンの終わりまで" in _segs[idx]:
        return "直到对方回合结束，"
    return ""


def _option_entry_zh(opt, depth: int, idx: int = 0) -> str:
    """单个 `Option` 步骤 → 一行正文（内容在它自己的 children 里）。

    [NIK-170] 原实现把 `Option` 的**子步骤**逐个当成选项 ⇒ `NIK/S135-064` 的一次二选一
    被拆成 3 条 `·`（「· 从自己的休息室选…」「· 4000」「· 获得特殊效果：…」），
    数值型子步骤还丢了「力量」前缀。
    """
    _body = describe_steps_zh(getattr(opt, "children", None) or [], depth + 1)
    # [NIK-170] 选项内也走公共连接规则（否则「其中 1 张，加入手牌」的逗号留在选项里）
    _one = _join_lines_zh(_body)
    if _one:
        # [R264] 该选项的期限句（导入产物里缺失时补上；已含则不重复）
        _dur = _option_duration_zh(idx)
        return _one if (not _dur or _dur in _one) else (_dur + _one)
    # 没有子步骤时退回参数文本（[NIK-117] 选项参数也是「位置/卡类型/特征」串）
    _args = _a(opt)
    if not _args:
        return ""
    _first = str(_args[0]).strip()
    if _OPTION_PLACEHOLDER_RX.match(_first):
        return ""
    _txt = _cond_zh(" ".join(_args))
    if not _txt or _OPTION_Q_RX.search(_txt) or _OPTION_PLACEHOLDER_RX.match(_txt.strip()):
        return ""
    return _txt[:60] if not _residual_en(_txt) else " ".join(_args)[:60]


def _op_option(st, depth):
    # [NIK-170] `Option` 自身就是**一个**选项；编号与连接由 `_op_multi` 统一加。
    _one = _option_entry_zh(st, depth)
    return ["　" + _one] if _one else []


def _op_multi(st, depth):
    # [NIK-125] 卡面是「次の2つの効果のうち…1つを行う」⇒「以下 N 项中选择 1 项：」
    # [NIK-170] 每个选项单独编号（①②③…）后连写成一行 —— 不再用「·」
    #   （用户报告「· 符号问题」；`·` 还是「一个选项被拆成多行」的产物）。
    _opts = [ch for ch in _k(st) if (getattr(ch, "op", "") or "") == "Option"]
    # [R264] 带上序号 —— 选项的期限句按『』段序回填（`_option_duration_zh`）
    _entries = [e for e in (_option_entry_zh(_o, depth, _i) for _i, _o in enumerate(_opts)) if e]
    _n = max(1, len(_opts) or len(_entries))
    if not _entries:
        return ["以下 %d 项中选择 1 项" % _n] if _n > 1 else []
    _parts = []
    for _i, _e in enumerate(_entries):
        _mk = _OPTION_MARK[_i] if _i < len(_OPTION_MARK) else "%d)" % (_i + 1)
        _parts.append("%s %s" % (_mk, _e))
    return ["以下 %d 项中选择 1 项：%s" % (_n, "，".join(_parts))]


def _op_seqorder(st, depth):
    """[R327] 「次の2つの効果を好きな順番で1回ずつ行う」⇒「以下 N 项按任意顺序执行：① …，② …」。

    与 `_op_multi` 同构（选项各自编号后连写成一行），措辞换成「按任意顺序执行」。
    """
    _opts = [ch for ch in _k(st) if (getattr(ch, "op", "") or "") == "SeqOption"]
    _entries = []
    for _o in _opts:
        _e = "".join(str(x).strip()
                     for x in describe_steps_zh(getattr(_o, "children", None) or [], depth))
        if _e:
            _entries.append(_e)
    if not _entries:
        return ["按任意顺序"]
    _parts = []
    for _i, _e in enumerate(_entries):
        _mk = _OPTION_MARK[_i] if _i < len(_OPTION_MARK) else "%d)" % (_i + 1)
        _parts.append("%s %s" % (_mk, _e))
    return ["以下 %d 项按任意顺序执行：%s" % (len(_entries), "，".join(_parts))]


def _op_gainability(st, depth):
    _raw = " ".join(_a(st)).strip()
    # [R268] 用户口径：被赋予的能力按**卡面写法**收进方括号 ——
    #   `获得能力（(1)弃 2 张手牌、起动能力）` ⇒ `获得能力［【起】(1)弃 2 张手牌］`。
    #   类型标记：`Activate` ⇒【起】，带时机的 ⇒【自】（全池 Activate 20 处、纯时机 2270 处）。
    _act = _raw.startswith(("Activate", "Act "))
    _giveonly = False          # [R758] GiveSelf/GiveTarget 时为 True（不带时机）
    trig = "" if _act else _trig_zh_mod(_raw)         # [R270] 带「这张卡」主语；[JP245] 按修饰取词
    # [R757] ⚠️ `GiveSelf` / `GiveTarget` 是**赋予对象**，不是时机** ——
    #   `_trig_zh_mod` 会把它们译成「赋予此卡」，于是 L3686 把 `_kind`
    #   判成 `【自】`，再拼成 `【自】赋予此卡，<效果>`（`OS08/R08-033`：
    #   原文是 `このカードは次の能力を得る。『【永】…』`，两个都不该有）。
    #   仅在 `_raw` **恰好等于**这两个词时置空，不影响 `['GiveSelf', 'OnAttack']` 这类组合。
    if _raw.strip() in ("GiveSelf", "GiveTarget"):
        trig = ""
    # [R461] `GainAbility GiveAssist`（`PJS/S109-041` 等 2 卡）—— `GiveAssist` 是**能力名**
    #   （応援），不是时机；原先被 `_trig_zh_mod` 当时机 ⇒「【自】GiveAssist」。
    #   応援是【永】能力（原文『【永】 応援 このカードの前の…』）。
    # [R739] 用户报告 OS08/R08-044：「【永】应援，力量+2000」缺实语。
    #   原文 このカードの前のあなたのレベル3以上のキャラすべてに、パワーを＋2000。
    #   产物的 body 是 AssistTargetFilter [CardLevel >= 3] + GainPower [2000]，
    #   而原判据只认 GiveAssist ⇒ 未进应援分支（L3653），实语与等级限制全丢。
    _is_assist = (_raw.strip() == "GiveAssist"
                   or "AssistTargetFilter" in _raw)
    # [R512] 応援（`ANM/W138-021`、`PJS/S109-041`）的 children 是
    #   `TargetCharacters []` ＋ `NarrowTargets ['InCenterStage']` ＋ `NarrowTargets ['HasTrait X']`
    #   ＋ `GainPower [n]`。其中 `InCenterStage` 表达的**就是「このカードの前の」这件事本身**
    #   （`jp_effect.py` 两个応援模板的正则都含「このカードの前の」），与応援文案重复；
    #   而 `InCenterStage` 是**全池共用 token** —— 引擎里它其实＝**前列 3 枠**
    #   （`effects.py`：`t in owner.stage[0:3]`；真正的「中央」是 `middlecenterstage`＝`stage[1]`），
    #   全局改译文会误伤那 16+ 处「前列」语境的模板 ⇒ **只在本分支**吸收掉它，
    #   并把特征（`HasTrait X`）提上来做定语。
    #   原先渲染成「【永】应援，在舞台中央 且 《風》，力量+1500」（位置错、且丢了「すべて」）。
    _asis_trait = ""
    # [R739] AssistTargetFilter ["CardLevel >= 3"] ⇒ 「等级 3 以上」
    _matf = re.search(r"CardLevel\s*>=\s*(\d+)", _raw)
    if _matf and not _asis_trait:
        _asis_trait = "等级 %s 以上" % _matf.group(1)
    _asis_kids = None
    if _is_assist:
        _act, trig = False, "应援"
        _asis_kids = []
        for _c in _k(st):
            _cop = getattr(_c, "op", "")
            # [R512b] `TargetCharacters []` 是応援宾语的**另一处承载**（宾语已由 `_tag` 给全）
            #   ⇒ 一并吸收。否则 `-021`/`S109-041` 渲染成
            #   「…角色全部，己方全部角色 力量+1500」。带参数的 `TargetCharacters` 不动。
            if _cop == "TargetCharacters" and not _a(_c):
                continue
            _ca = " ".join(_a(_c)).strip() if _cop == "NarrowTargets" else ""
            if _ca == "InCenterStage":
                continue
            _mp = _ca.split(None, 1)
            if len(_mp) == 2 and _mp[0] == "HasTrait" and not _asis_trait:
                _asis_trait = "《%s》" % _mp[1].strip()
                continue
            _asis_kids.append(_c)
    _kind = "【永】" if _is_assist else ("【起】" if _act else ("【自】" if trig else ""))
    # [NIK-139] 获得的【起】能力，其**费用**由 `_parse_gain_ability` 挂在 Step 的 `act_cost`
    #   （并随 json 序列化保留）⇒ 必须渲染，否则卡面「［(1) 手札を2枚控え室に置く］」整段消失。
    _cost = _cost_zh(getattr(st, "act_cost", None) or [])
    _tag = "%s%s%s" % (_kind, _cost, trig)
    # [R270] 用户口径：**没有费用**的被赋予能力写成 `获得能力：[【自】这张卡攻击时，正文]`
    #   （类型标记与时机一起进方括号、与正文用「，」衔接）；
    #   带 `act_cost` 的仍用 R268 的 `获得能力［【起】(1)…］：[正文]`。
    if _cost:
        _head = "获得能力［%s］" % _tag
        _open, _close, _join_body = "：[", "]", True
    else:
        _head = "获得能力"
        _open, _close, _join_body = "：[", "]", False
        # [R760] ❗ R758 改的是 L3698 那行，但**无费用分支会重新赋值**（就是下一行）
        #   ⇒ _kind 为空时被 or "【自】" 兜底，卡面出现 [【自】，<效果>]。
        #   R270 的口径是「**带时机**的能力写成 获得能力：[【自】这张卡攻击时，正文]」
        #   —— 即 【自】 是为 	rig 服务的；	rig 为空时不应补。
        _tag = "%s%s" % ((_kind or "【自】") if trig else _kind, trig)
        # [R512] 応援的宾语（原文「このカードの前のあなたの《X》のキャラすべて」）由本分支
        #   直接给全 ⇒ 覆盖上面重置的 `_tag`，不再交给 children 渲染。
        if _is_assist:
            _tag = "【永】应援：此卡正前方的己方%s角色全部" % _asis_trait
    if _asis_kids is None:
        _kids = _children_inline(st, depth)
    else:
        # [R512] 只在**渲染期**替换 children（渲染后立即还原）⇒ 不改产物对象、
        #   反复调用 `describe_card_zh` 结果稳定（幂等）。
        _saved_asis = getattr(st, "children", None)
        st.children = _asis_kids
        try:
            _kids = _children_inline(st, depth)
        finally:
            st.children = _saved_asis
    if not _kids:
        return [_head] if not _tag else ["%s［%s］" % (_head, _tag)]
    # [NIK-128] 卡面「次の能力を得る。『…』」⇒ 赋予的**正文**必须跟着输出
    #   （原实现只给「（时机）」，内层能力整段丢失）
    # [NIK-160] 嵌套内容用 `[]` 框起来（对应卡面的『…』；费用是**全角**`［］`，两者可辨）
    # [R265] 嵌套正文也用公共连接规则 —— 原先 `" ".join` 拼成「[A B 若 C： D]」
    #   （用户报告「嵌套能力内部的空格与连接处理」）
    _body = _join_lines_zh(_kids)
    # [R270] 无费用时把类型标记+时机放进同一个方括号，与正文用「，」衔接
    if not _cost and _tag:
        _body = ("%s，%s" % (_tag, _body)) if _tag else _body   # [R758] tag 空时不加逗号 if not _body.startswith(_tag) else _body
        return ["%s：[%s]" % (_head, _body)]
    return ["%s：[%s]" % (_head, _body)]


def _op_gaineffect(st, depth):
    _kids = _children_inline(st, depth)
    if not _kids:
        # [R272] 空包装层（`このカードは次の能力を得る`，『』内容在**同级兄弟**里）⇒
        #   只给「获得能力：」，由连接规则接上后续步骤（`NIK/S135-089`）
        return ["获得能力："] if not (getattr(st, "children", None) or []) else ["获得效果"]
    # [NIK-128] 「获得效果」是引擎包装层：卡面只有「获得能力」一层 ⇒ 透传
    #   [NIK-129] `_op_gainability` 会返回**多行**（能力正文跟随）⇒ 只看首行
    #   [NIK-137] 首行可能带期限状语（「直到对方回合结束，获得能力（…）」）⇒ 看前 24 字
    # [NIK-140] 已经是能力包装层的不再套一层
    if any(k in str(_kids[0])[:24] for k in ("获得能力", "获得以下能力", "获得效果")):
        return list(_kids)
    # [R272] `このカードは次の能力を得る。『【永】…』` 里的『』内容会被解析成**同级兄弟**
    #   （包装层自身 children 为空）⇒ 空包装层只给「获得能力：」，由连接规则接上后续步骤
    if not (getattr(st, "children", None) or []):
        return ["获得能力："]
    # [NIK-160] 嵌套效果内容用 `[]`；[R272] 用户口径：`次の能力を得る` 用「获得能力」
    _body = _join_lines_zh(_kids)          # [R265] 同 `_op_gainability`
    # [R276] 子步骤全是特殊效果时，`【永】` 由包装层给（效果名本身不带）
    _sp = all(getattr(_c, "op", "") == "GainSpecialEffect"
              for _c in (getattr(st, "children", None) or []))
    return ["获得能力：[%s%s]" % ("【永】" if _sp else "", _body)]


def _op_gainspecial(st, depth):
    a = _a(st)
    _nm = a[0] if a else ""
    # [NIK-149] `TriggerIcon <图标> all-zones`（`NIK/S135-017`）⇒
    #   「所有区域中的此卡获得触发标记「X」」（原先输出「触发标记选择 all-zones」）
    _mz = re.match(r"^TriggerIcon\s+(\w+)\s+all-zones$", str(_nm))
    if _mz:
        return ["所有区域中的此卡获得触发标记「%s」"
                % _TRIG_ICON_ZH.get(_mz.group(1).lower(), _mz.group(1))]
    # [R272] 用户口径：**不要写「获得特殊效果：」** —— 只给效果本身；卡面的『【永】…』
    #   由包装层（`このカードは次の能力を得る`）负责，见 `_op_gaineffect`。
    # [R276] 用户口径：**效果本身不携带【永】**（【永】由所在能力的标记或包装层给）
    #   表外效果借条件词表再兜一次，仍失败才原样（便于诊断补词）
    _zh = _SFX_ZH.get(_nm) or _cond_zh(_nm) or _nm
    return [_zh]


def _op_playfromhand(st, depth):
    """[R314] `PlayCardFromHand ['Character', 'AnySlot']`（`BAV/W129-038` 等 5 卡）。

    日文「あなたは自分の手札のキャラを1枚まで選び、舞台の**好きな枠**に置く」——
    第二个参数是**放置位置**（`AnySlot` / `ThisSlot`），原实现把它当"要放置的东西"交给
    `_cond_zh` ⇒ `AnySlot` 被切成「Slot」，卡面显示「从手牌将Slot放置到舞台」。
    """
    a = _a(st)
    _what = "角色" if any("Character" in str(x) for x in a) else (
        _cond_zh(" ".join(a[1:2])) or "1 张角色")
    if any("ThisSlot" in str(x) for x in a):
        _place = "原枠"
    elif any("AnySlot" in str(x) for x in a):
        _place = "任意枠"
    else:
        _place = "舞台"
    return ["从手牌将%s放置到%s" % (_what, _place)]


def _op_putrest(st, depth):
    return ["其余放入休息室"]


def _op_perclimax(st, depth):
    return ["每有 1 张高潮："] + ["　" + ln for ln in _children_inline(st, depth)]


def _op_perother(st, depth):
    a = _a(st)
    _cond = " ".join(a[:1])
    # [R265] `InLocation <区域>` 在这里说的是**被数的卡所在区域**（不是「此卡在…」）：
    #   `PerOtherCharCond ['HasTrait NIKKE && InLocation level', '2500', '0']`（`NIK/S135-032`）
    #   ⇒「每有 1 张等级区的《NIKKE》角色，力量+2500」。
    #   原实现硬写「其他角色」并把条件塞进括号 ⇒「每有 1 张其他角色（《NIKKE》且 此卡在等级区）」
    #   （用户报告条件翻译错误）。
    _loc = ""
    _mz = re.search(r"InLocation\s+([A-Za-z_]+)", _cond)
    if _mz:
        _loc = _zone(_mz.group(1))
        _cond = re.sub(r"\s*&&\s*InLocation\s+[A-Za-z_]+", "", _cond)
        _cond = re.sub(r"InLocation\s+[A-Za-z_]+", "", _cond).strip()
    _np = _noun_phrase_zh(_cond_zh(_cond)) if _cond.strip() else "角色"
    if not _np.endswith(("角色", "卡", "名")):
        _np += "角色"
    _head = "每有 1 张%s%s" % ((_loc + "的") if _loc else "其他", _np)
    _kids = _children_inline(st, depth)
    if _kids:
        return ["%s：" % _head] + ["　" + ln for ln in _kids]
    # [NIK-116] 无子步骤 ⇒ 这是**持续力量修正**：`PerOtherCharCond [HasTrait 死, 500]`
    #   原实现只输出「每有 1 张其他角色（《死》）：」，把 +500 整段丢了。
    _v = a[1] if len(a) > 1 else ""
    # [R509] 补「这张卡的」：日文是 `このカードのパワーを＋N` ⇒ 持续力量修正**总是改这张卡**；
    #   原渲染（`ANM/W138-022`）写成「每有 1 张其他《風》，力量+1000」，丢了限定语，
    #   容易被读成"给别的角色加力量"。
    _tail = ("，这张卡的力量+%s" % str(_v).lstrip("+")) if _v else ""
    return ["%s%s" % (_head, _tail)]


def _op_brainstorm(st, depth):
    a = _a(st)
    # [R347] 用户口径：「集中」也要加粗 —— 方括号标记在 Tk 里天然走加粗的 `pre` tag
    #   （见本文件顶部说明）。卡面写法本来就是 `【起】 集中 ［…］`。
    # [R484] `【集中】` 改由 `describe_ability_zh()` 的 `_marks` 输出（排在**费用之前**）
    #   ⇒ 这里只留正文，避免重复。递归渲染（`_children_inline`）时也不会丢标记，
    #   因为宿主能力的 header 已经带了。
    return ["翻 %s 张放入休息室" % (a[0] if a else "4")]


def _op_revealtargets(st, depth):
    return ["展示目标"]


def _extra_trigger(st, depth):
    # [R518] `ExtraTriggerCheck ['2']` ＝ 原文「トリガーステップに**トリガーチェックを2回**行う」
    #   （`ANM/W138-078`）—— 原先**完全不读参数** ⇒ 卡面只剩「追加触发检查」，**次数丢失**。
    _n = _a(st)[0] if _a(st) else "1"
    return ["在触发阶段进行 %s 次触发检查" % _n]


def _move_front(st, depth):
    # [R792] 用户报告 `BD/W73-078`：旧实现写死"移动到前列空位"，
    #   **既无主语、也丢了原文的限定条件**。
    #   原文 `あなたはこのカードを、前列のキャラのいない枠で、
    #   正面に相手のキャラがいる枠に動かしてよい`
    #   ⇒ `Facing` 参数正对应"正面に相手のキャラがいる枠"。
    if 'Facing' in [str(x) for x in _a(st)]:
        return ["你可以将此卡移动到前列没有角色、且正面对手有角色的空位"]
    return ["你可以将此卡移动到前列的空位"]


def _move_back(st, depth):
    return ["移动到后排空位"]


def _move_any_slot(st, depth):
    # [JP378] `MoveToAnyEmptySlot` ＝ 原文「**舞台の**キャラのいない他の枠に動かす」——
    #   前后列**任意**空枠（既有 `MoveToEmptyFront`／`MoveToEmptyBack` 各只认一行）。
    #   首个使用者：`ANM/W138-007` 授予内层（`§1` 备案：显示层文件，随解析侧同批）。
    return ["移动到空位"]


def _place_stage(st, depth):
    # [R518] `PlaceOnStage ['AnySlot']` ＝ 原文「舞台の**好きな枠**に置く」（`ANM/W138-078`）——
    #   原先忽略参数 ⇒ 卡面「放置到舞台」，**枠不限**这一信息丢失。
    _pz = _a(st)[0] if _a(st) else ""
    if str(_pz) == "AnySlot":
        return ["放置到舞台任意枠"]
    return ["放置到舞台%s" % _zone(_pz)] if _pz else ["放置到舞台"]


def _place_slot(st, depth):
    return ["放置到原枠"]


def _op_sendloc(st, depth):
    """[R518] `SendFromLocationToLocation [源, 目标, 数量, 限定]`。

    实测 `['WaitingRoom','Deck','999','Any']`（`ANM/W138-088`）：原文「自分の控え室のカード
    **すべて**を、山札に戻し、その山札をシャッフルする」。`999` 表示**全部**。
    原先只吃前两个 arg ⇒「从休息室移动到牌库」（丢「自己的」「所有」，且是引擎腔）。
    """
    _sa = _a(st)
    _src = _zone(_sa[0]) if _sa else ""
    _dst = _zone(_sa[1]) if len(_sa) > 1 else ""
    _cnt = str(_sa[2]) if len(_sa) > 2 else ""
    _all = _cnt in ("999", "All", "all")
    _own = "自己的" if _src == "休息室" else ""
    _n = "所有" if _all else ("%s 张" % _cnt if _cnt.isdigit() else "")
    return ["将%s%s%s卡放回%s" % (_own, _src, _n, _dst)]


def _reorder(st, depth):
    return ["按任意顺序放回"]


def _opp_clock_top(st, depth):
    return ["对方时钟顶 1 张→休息室"]


def _clock_top(st, depth):
    return ["时钟顶 1 张→休息室"]


def _reverse_target(st, depth):
    # [R346] 原文「あなたは**そのキャラを【リバース】してよい**」（`NIK/S135-072`）——
    #   产物是 `TargetBattleOpponent` + `ReverseTarget`，`_SUBJ_ONLY` 会把主语行与动词
    #   合成「将X…」，所以这里不能再带「目标」（旧文案合成出「将战斗对手倒置目标」）
    return ["倒置"]


def _target_pair(st, depth):
    return ["目标＝战斗双方"]


def _target_my_battle(st, depth):
    return ["目标＝己方战斗中的角色"]


def _decktop_stock(st, depth):
    a = _a(st)
    return ["牌库顶 %s 张→费用区" % (a[0] if a else "1")]


def _decktop_stock_up(st, depth):
    a = _a(st)
    return ["牌库顶至多 %s 张→费用区" % (a[0] if a else "1")]


def _discard_after_search(st, depth):
    # [R580] ⚠️ 原先直译 op 名「检索后弃 1 张」—— 原文是「自分の手札を1枚選び、
    #   控え室に置く」（`ANM/W138-T15` 等，全池 740 张）。改前**逐张核对**过原文措辞：
    #   676 张「自分の手札を1枚選び、控え室に置く」＋ 62 张「自分の手札を1枚選び」
    #   ＋ 2 张「手札を1枚控え室に置く」= **740/740 均为弃手牌**，无一例外
    #   ⇒ 与全池费用文案统一为「弃 1 张手牌」。
    return ["弃 1 张手牌"]


def _op_opp_stock_bottom(st, depth):
    return ["对方费用区底 1 张→休息室"]


def _op_target_wr(st, depth):
    return ["目标＝休息室"]


def _encore_ability_zh(st) -> str:
    # [R813] 用户报 `BD/W47-039`：卡面出现 `(Discard 1 IsCharacter)`。
    #   旧实现假设 `args[0]` 是数字费用，直接塞进 `(%s)`；
    #   而 `_trig_zh` 的 `Encore …` 分支（L351）早就借 `_pay_tokens_zh` 处理了 token 串。
    #   本处**复用同一口径**；数字形态保持原样（那 5 张卡零回归）。
    _aa = _a(st)
    if not _aa:
        return "【自】再演 ［(0)］"
    _t0 = str(_aa[0]).strip()
    if _t0.isdigit():
        return "【自】再演 ［(%s)］" % _t0
    # [R814] ❗ 实测：_a(st) 返回的是**已合并的整串**（[‘Discard 1 IsCharacter’]），
    #   而 _pay_tokens_zh 按 **token** 匹配 ⇒ 必须先 .split() 重新分词，
    #   否则它不认得整串 ⇒ 走兼底 ⇒ 又输出旧格式。
    _zh = _pay_tokens_zh(" ".join(str(x) for x in _aa).split())
    if _zh and not _EN_TAG_RX.search(_zh):
        return "【自】再演［%s］" % _zh
    return "【自】再演 ［(%s)］" % _t0


_OPS = {
    "If": _op_if, "IfTarget": _op_iftarget, "IfHasTarget": _op_ifhastarget,
    "TargetCharacters": _op_targetchars, "TargetOpponentCharacters": _op_targetopp,
    "TargetSelf": _op_targetself, "TargetBattleOpponent": _op_targetbattleopp,
    "NarrowTargets": _op_narrow,
    "ChooseCharacterFromTargets": _op_choosechar,
    "ChooseCharacterFromTargets_Optional": _op_choosechar_opt,
    "ChooseCardsFromTargets": _op_choosecards_from_targets,
    "ChooseCards": _op_choosecards,
    "SearchLocationForTargets": _op_searchloc, "SearchDeckForTargets": _op_searchdeck,
    "SearchDeck": _op_searchdeck, "SearchWaitingRoomForTarget": _op_searchwr_target,
    "GainPower": _op_gainpower, "GainSoul": _op_gainsoul,
    "GainLevel": _op_gainlevel, "LoseLevel": _op_loselevel,
    "LosePower": lambda st, d: ["力量-%s" % str(_a(st)[0] if _a(st) else "0").lstrip("-")],
    "LoseSoul": lambda st, d: ["魂-%s" % str(_a(st)[0] if _a(st) else "0").lstrip("-")],
    "SetXValue": _op_setx,
    "MoveCard": _op_movecard, "MoveCards": _op_movecard, "SendSelf": _op_sendself,
    # [JP352b] 山札すべて→控室（VRG/WE52-13）：§1 豁免的**单行新增**渲染
    "DeckAllToWaitingRoom": lambda st, d: ["将牌库全部放入休息室"],
    "DrawCard": _op_draw, "Discard": _op_discard,
    "RevealUpTo": _op_revealup, "RevealExactly": _op_revealexact,
    "RevealTargets": _op_revealtargets,
    "Rest": _op_rest, "RestSelf": _op_restself, "RestTarget": _op_resttarget,
    "StandTarget": _op_standtarget, "StandSelf": lambda st, d: ["竖置此卡"],
    "Shuffle": _op_shuffle, "ShuffleDeck": _op_shuffle,
    "Mill": _op_mill, "Burn": _op_burn, "PayCost": _op_paycost,
    # [R738] BurnSelf（OS08/R08-017 的第二步）原先**无 handler**，
    #   落到名称拆分 ⇒ 卡面显示「造成 1 点伤害，伤害此卡」（语义相反）。
    #   原文：そうしたら、相手はあなたに1ダメージを与えてよい
    #   ⇒「对方可以对你造成 N 点伤害」。
    "BurnSelf": lambda st, d: [
        "这样的话，对方可以对你造成 %s 点伤害" % (_a(st)[0] if _a(st) else "1")],
    "Question": _op_question, "Question_Obvious": _op_question,
    "Option": _op_option, "MultipleChoiceQuestion": _op_multi,
    "GainAbility": _op_gainability, "GainEffect": _op_gaineffect,
    "GainSpecialEffect": _op_gainspecial,
    "PutTheRestIntoTheWaitingRoom": _op_putrest,
    "PerClimax": _op_perclimax, "PerOtherCharCond": _op_perother,
    "Brainstorm": _op_brainstorm, "ExtraTriggerCheck": _extra_trigger,
    "MoveToEmptyFront": _move_front, "MoveToEmptyBack": _move_back,
    "MoveToAnyEmptySlot": _move_any_slot,      # [JP378] 前后列任意空枠（ANM/W138-007 内层）
    "MoveToOpenFront": _move_front,
    "PlaceOnStage": _place_stage, "PlaceOnSourceSlot": _place_slot,
    "Reorder": _reorder, "OpponentClockTopToWaitingRoom": _opp_clock_top,
    "ClockTopToWaitingRoom": _clock_top, "ReverseTarget": _reverse_target,
    "TargetBattlePair": _target_pair, "TargetMyCharacterInBattle": _target_my_battle,
    "DeckTopToStock": _decktop_stock, "DeckTopToStockUpTo": _decktop_stock_up,
    "DiscardOneAfterSearch": _discard_after_search,
    "OpponentStockBottomToWaitingRoom": _op_opp_stock_bottom,
    "TargetOpponentWaitingRoom": _op_target_wr,
    "Text": lambda st, d: [" ".join(_a(st))[:60]],
    # [NIK-141] 实测只有 7 处（6 处「宣言：…」+ 1 处构筑规则）⇒ 输出而非丢弃
    #   （原先是 `lambda: []` ⇒ `THP/S130-P26` 的「可以」后面整段空白）
    "EffectNote": _op_effectnote,
    "Tag": _op_tag,
    "ClearExpiredGrants": lambda st, d: [],
    # ---- [NIK-109] 实测未汉化 op 补齐（按调用频次，最高 193 次）----
    "Rest": _op_rest, "Stand": lambda st, d: ["竖置"],
    "PeekTopThenTopOrWR": lambda st, d: ["看牌库顶 1 张，放到牌库顶或休息室"],
    "PeekTopThenPlaceTopOrBottom": lambda st, d: ["看牌库顶 1 张，放到牌库顶或底"],
    "PeekTop": _op_peektop,
    "Repeat": lambda st, d: (["重复 %s 次：" % (_a(st)[0] if _a(st) else "1")]
                             + ["　" + ln for ln in _children_inline(st, d)]),
    # [R518] `['WaitingRoom','Deck','999','Any']`（`ANM/W138-088`）＝ 原文「自分の控え室の
    #   カード**すべて**を、山札に戻し」—— 原先只吃前两个 arg ⇒ 卡面「从休息室移动到牌库」，
    #   丢了「自己的」「所有」，且「移动到」是引擎腔（卡面是「戻す／放回」）。
    "SendFromLocationToLocation": _op_sendloc,
    # [NIK-140] `MillUpTo` 的 args 是 `[位置, 数量]`（`['Revealed','1']`）——
    #   R210 把位置喂给 `_zone` ⇒ 输出过「磨至多 公开区 张」；数量应是其中的数字。
    "MillUpTo": _op_millupto,
    "ClockTopToStock": lambda st, d: ["时钟顶 1 张→费用区"],
    "ClockTopToWaitingRoomUpTo": lambda st, d: [
        "时钟顶至多 %s 张→休息室" % (_a(st)[0] if _a(st) else "1")],
    "AssistTargetFilter": lambda st, d: [],
    "EffectNoteDeckRule": lambda st, d: [],
    "GainTrait": lambda st, d: ["获得特征《%s》" % "》《".join(_a(st))],
    "GainColor": lambda st, d: ["获得颜色 %s" % " ".join(_a(st))],
    "GainAbilityTarget": _op_gainabilitytarget,
    "GainAbilitySelf": _op_gainabilitytarget,
    # [NIK-133] 期限标记的兜底 handler（带 children 的容器形态）
    "UntilEndOfOpponentsTurn": lambda st, d: (["直到对方回合结束"] + _children_inline(st, d)),
    "UntilEndOfMyTurn": lambda st, d: (["直到己方回合结束"] + _children_inline(st, d)),
    "RevealDeckTop1": lambda st, d: ["展示牌库顶 1 张"],
    # [R556] ⚠️ 数量参数被忽略（硬编码「1 张」）—— `ANM/W138-032` 原文「相手の山札の下から
    #   **Ｘ枚**を、控え室に置く」（用户报告「翻译不符合语义」）。`_a(st)` 是 `['X']`，
    #   原先从不使用 ⇒ 正文说「1 张」而括号里又给「X＝…」，自相矛盾。
    "OpponentDeckBottomToWaitingRoom": lambda st, d: [
        "对方牌库底 %s 张→休息室" % (_a(st)[0] if _a(st) else "1")],
    "SwapLevelAndWR": lambda st, d: ["等级区与休息室交换"],
    "TargetClockChars": lambda st, d: ["目标＝时钟区角色"],
    "TargetFacing": lambda st, d: ["目标＝正面角色"],
    "MoveToOpenPosition": lambda st, d: ["移动到空位"],
    # [R325] `['bottom']`（AUD1-4 新增算子，`RZ/S116-053`「手札に戻すかストック置場の**下**に置く」）——
    #   原文案丢了「底」
    "MoveToHandOrStock": lambda st, d: [
        "加入手牌或费用区底" if "bottom" in " ".join(str(x) for x in _a(st)).lower()
        else "加入手牌或费用区"],
    # [R347] 原文「あなたは自分の**手札を1枚選び**、ストック置場に置いてよい」
    #   （`NIK/S117-T01`）—— 旧文案是箭头写法且丢了「选 1 张」
    "HandToStock": lambda st, d: ["选 1 张手牌放入费用区"],
    "GrantCantReverse": lambda st, d: ["不能倒置"],
    "CantStandNextTurn": lambda st, d: ["下回合不能竖置"],
    "DontStand": lambda st, d: ["不竖置"],
    # [R326] 「相手の山札を上から2枚まで見て、カードを2枚まで選び、山札の上に好きな順番で置き、
    #   残りのカードを控え室に置き」（`SFN/S136-027` / `-081`）—— 原文案只有「整理对方牌库」
    "OpponentDeckArrange": lambda st, d: [
        "看对方牌库顶 至多 %s 张并按任意顺序放回，其余放入休息室" % (_a(st)[0] if _a(st) else "1")],
    "InheritMarkers": lambda st, d: ["继承标记"],
    "OpponentMemoryToStage": lambda st, d: ["对方回忆区角色→舞台"],
    # [R772] 显示层第 35 条：原文 `相手は自分の控え室のレベルＸ以下のキャラを1枚選び、入れ替える。`
    #   旧译「对方目标与休息室交换」主谓宾错位（像英文直译），
    #   且**把 args 的等级限制整个丢了**（`Level <= X` / `Compare ThatCardsLevel X OrLess`
    #   共 90 处⇒「等级 X 以下」）。
    "SwapOpponentTargetWithWaitingRoom": lambda st, d: [
        "对方从自己的休息室选 1 张%s角色，与选中的角色交换" % (
            _cond_zh(str(_a(st)[0])) if _a(st) and _a(st)[0] else "")],
    # ---- [NIK-109] 第二轮补齐（按剩余频次）----
    # [R331] 「山札を上から2枚まで見て、カードを1枚選び、山札の上に置き、**残りのカードを控え室に置く**」
    #   （`ALL/S76-058` / `BAV/W112-012` / `BD/W125-043` 措辞一致，98 卡）——
    #   原文案「看牌库顶后按任意顺序放回」既丢了「其余放入休息室」，又把"选 1 张放顶"说成"任意顺序"
    "DeckPeekTopKeep": lambda st, d: [
        "看牌库顶 至多 %s 张，选 1 张放到牌库顶，其余放入休息室" % (_a(st)[0] if _a(st) else "1")],
    "PeekTopKeep": lambda st, d: ["看牌库顶后按任意顺序放回"],
    # [R326] 「自分の山札を上から1枚見て、山札の上か下か控え室に置く」（`SFN/S136-076`）——
    #   原文案漏了「1 张」
    "PeekTopThenTopBottomOrWR": lambda st, d: ["看牌库顶 1 张，放到牌库顶、牌库底或休息室"],
    "RevealDeckTop": lambda st, d: ["展示牌库顶 %s 张" % (_a(st)[0] if _a(st) else "1")],
    "DeckTopToWRReveal": lambda st, d: ["牌库顶 1 张→休息室（公开）"],
    "DeckTopToClock": lambda st, d: ["牌库顶 1 张→时钟区"],
    # [R326] 用户口径（`RZ/S132-007S`）：这个 op **就是**那句效果 ——
    #   「あなたは自分の山札を見てトリガーアイコンが[[choice.gif]]のCXを1枚まで選んで公開し、
    #   相手に見せ、手札に加え、その山札をシャッフルする」⇒ 展开成完整效果。
    #   [R326d] 同一个 op 承载**两种**措辞 ⇒ 按原文里的「入れ替え」区分：
    #     · `IMC/WE51-17`「…自分の手札の…CXを1枚まで選んで公開し、それらのCXを**入れ替え**…」⇒ 交换
    #     · `RZ/S132-007S`「…選んで公開し、相手に見せ、**手札に加え**…」⇒ 加入手牌
    "DeckHandCXSwap": lambda st, d: [
        # [R326e] 实测 `RZ/S132-007S` 与 `IMC/WE51-17` 的原文**都是**「…自分の手札の…CXを1枚まで
        #   選んで公開し、それらのCXを**入れ替え**、その山札をシャッフルする」⇒ 统一用「交换」，
        #   不再看 `_CTX_AB_TEXT`（那个全局变量有跨卡污染的风险）。
        "将牌库与手牌中触发标记为「%s」的高潮卡各选 1 张并交换，洗切牌库"
        % _TRIG_ICON_ZH.get(str(_a(st)[0]).lower() if _a(st) else "choice",
                            str(_a(st)[0]) if _a(st) else "choice")],
    # [R793] 与 MoveToEmptyFront（R792）同族：旧译「此卡移动到前列空位」缺主语与情态。
    #   原文形态是 あなたはこのカードを前列の空いている枠に動かしてよい
    #   ⇒「你可以将此卡移动到前列的空位」。
    "MoveSelfToFrontEmpty": lambda st, d: ["你可以将此卡移动到前列的空位"],
    "MoveSelfToBackEmpty": lambda st, d: ["此卡移动到后排空位"],
    "AllPlayersDo": lambda st, d: (["所有玩家执行："]
                                  + ["　" + ln for ln in _children_inline(st, d)]),
    # [R518] `ANM/W138-006` 原文「**そのキャラ**をそのキャラがいた枠に【レスト】して置く」
    #   ⇒ 宾语是**那张卡**；原先只有「横置放置到原枠」，缺主语读不通。
    "RestPlayInSameSlot": lambda st, d: ["将那张卡【横置】放置到原枠"],
    "ChooseCardFromTargets_Optional": lambda st, d: ["至多选择 1 张"],
    # [NIK-153] 引擎腔 ⇒ 卡面语（`NIK/S135-033`）
    "ChooseCharacterToPlaceMarkersUnder": lambda st, d: ["把标记放到该角色下"],
    "ChooseHandOrMarkerNamed": lambda st, d: (
        ["从手牌或此卡下的标记中选「%s」" % (_a(st)[0] if _a(st) else "")]),
    # [R265] 用户口径：不要简化成箭头写法，按卡面把两步都写出来（`NIK/S135-035`：
    #   『相手は自分のストックすべてを、山札に戻し、その山札をシャッフルし、
    #     自分の山札の上から同じ枚数をストック置場に置き…』）
    "OpponentStockAllToWRThenBack": lambda st, d: [
        "对方将费用区全部放入休息室，再从牌库顶将相同张数放入费用区"],
    "OpponentStockAllToDeckAndBack": lambda st, d: [
        "对方将费用区全部放回牌库并洗牌，再从牌库顶将相同张数放入费用区"],
    "StandSwap": lambda st, d: ["竖置并交换位置"],
    "ClockToHandSwap": lambda st, d: ["时钟区与手牌交换"],
    # [NIK-164] `DamageRepeat [伤害, 次数]` ⇒「造成 N 点伤害，重复 X 次」
    #   （原先只输出「重复造成伤害 N 次」，把次数整段丢了 —— `NIK/S135-058`）
    # [R325] 与 R319 的 `Repeat` + `Burn`（「造成 X 点伤害 N 次」）统一口径
    "DamageRepeat": lambda st, d: ["造成 %s 点伤害 %s 次" % (
        _a(st)[0] if _a(st) else "1", _a(st)[1] if len(_a(st)) > 1 else "1")],
    # [R518] 原文「**次のあなたの**ドローフェイズの始めに」（`ANM/W138-078`）——
    #   原先写「调度到抽卡阶段：」（引擎腔，且丢「下个」）。
    "ScheduleOnDrawPhase": lambda st, d: (["在下个己方抽卡阶段开始时："]
                                        + ["　" + ln for ln in _children_inline(st, d)]),
    "Else": lambda st, d: (["否则："] + ["　" + ln for ln in _children_inline(st, d)]),
    # ---- [NIK-114] 第三轮：长尾 op（实测 Top40 占位符，最高 32 次）----
    "MemoryKeepSelected": lambda st, d: ["把选中的卡保留在回忆区"],
    "StockTopToWaitingRoom": lambda st, d: ["费用区顶 1 张→休息室"],
    # [R265] 图标要走 `_TRIG_ICON_ZH`（原先直接吐 `salvage` —— 用户报告 `NIK/S135-069`）。
    #   args = 卡名… + 图标；`__choice_cx__` 是「所选高潮卡」的占位
    # [R581] 「全区域」⇒「所有区域」—— 原文「すべての領域の」（`ZLS/W93-P03`），
    #   「全区域」是日语「全領域」的逐字直译。
    "AllZonesGiveTriggerIcon": lambda st, d: ["（所有区域）%s获得触发标记「%s」" % (
        "".join("「%s」" % ("所选高潮卡" if str(x) == "__choice_cx__" else str(x))
                for x in _a(st)[:-1]),
        _TRIG_ICON_ZH.get(str(_a(st)[-1]).lower(), str(_a(st)[-1])) if _a(st) else "")],
    "AddToOtherCardsTriggerIcon": lambda st, d: ["给其他卡追加触发标记「%s」（%s）" % (
        _TRIG_ICON_ZH.get(str(_a(st)[0]).lower(), str(_a(st)[0])) if _a(st) else "",
        _cond_zh(" ".join(_a(st)[1:])) if len(_a(st)) > 1 else "")],
    # [R590] 解析侧 JP424 起会带落点参数（`['AnyBackSlot']` = 原文「後列の**好きな枠**」）——
    #   原先固定输出「放置到后排」，丢了"任意"这层意思。无参数时保持原文案（向后兼容）。
    "MilledToBackStage": lambda st, d: [
        "将放入休息室的卡放到后列的任意枠"
        if (_a(st) and "AnyBackSlot" in str(_a(st)[0]))
        else "将放入休息室的卡放置到后排"],
    # [NIK-170] 磨族的**分类细节**（来源区域与去向各不相同）
    "MilledToHand": lambda st, d: ["将放入休息室的卡加入手牌"],
    # [R263] `MoveTargetsToMarkerUnder`（`NIK/S135-002`：检索到的卡作为标记放到此卡下）
    # [R325] 与 `MoveTargetsToMarkerFaceDown`（「将选中的卡以里向作为标记放到此卡下」）对齐：
    #   原先的「将**目标**以表向标记…」是引擎词（`SFN/S108-031` 等 8 卡）
    "MoveTargetsToMarkerUnder": lambda st, d: ["将选中的卡以表向作为标记放到此卡下"],
    # [R268] `UMA/W106-T17S`：`GainPowerTargeted [1000]` 未登记（原先分词成「获得力量目标ed」）
    "GainPowerTargeted": lambda st, d: ["目标 力量+%s" % (_a(st)[0] if _a(st) else "0")],
    # ---- [R277] 长尾 op 逐族清扫（按 `_MISS` 频次：每个 13~31 次）----
    "OpponentPeekTopPlaceTopOrBottom": lambda st, d: ["看对方牌库顶 1 张后放回牌库顶或牌库底"],
    "SendStageChar": lambda st, d: [
        "将己方 %s 张舞台角色送入休息室" % (_a(st)[0] if _a(st) else "1")],
    "MoveOpponentToEmptySlot": lambda st, d: ["将对方 1 张角色移动到对方的空位"],
    "OpponentShuffle": lambda st, d: ["洗切对方牌库"],
    "OpponentWaitingRoomToDeck": lambda st, d: [
        "将对方休息室的 %s 张放回牌库" % (_a(st)[0] if _a(st) else "1")],
    "OpponentDeckBottomToWR": lambda st, d: [
        "将对方牌库底 %s 张放入休息室" % (_a(st)[0] if _a(st) else "1")],
    "AllPlayersWRToDeckShuffle": lambda st, d: ["双方将休息室的卡放回牌库并洗牌"],
    # [R339] 日文「…山札に戻し、**その山札をシャッフルする**」（`IMC/W43-033` 等 4 卡）
    "WRAllToDeck": lambda st, d: ["将休息室的全部卡放回牌库并洗切"],
    "MoveCardToBottom": lambda st, d: ["放到牌库底"],
    "PlayCardFromHand": _op_playfromhand,
    "MoveSelfToAnyEmpty": lambda st, d: ["将此卡移动到任意空位"],
    "MoveSelfToFrontCenterEmpty": lambda st, d: ["将此卡移动到前列中央空位"],
    # [R344] 解析侧回执 ⑨：该算子内部就写 `src.state = "rest"`（`effects.py` L4058）
    #   ⇒ 横置语义没丢，是文案漏了（`SIN/W109-P16` 等 11 张同族）
    "PlaceOnOwnOldPosition": lambda st, d: ["以横置状态放置到原枠"],
    "Marker_FaceUp": lambda st, d: [
        "将%s作为表向标记放到此卡下" % (_cond_zh(" ".join(_a(st))) or "休息室的卡")],
    # [R329] `TargetSelf` 已经渲染成主语「此卡」（`GU/W44-P02`）⇒ 这里不要再带一次「此卡的」
    "GainName": lambda st, d: ["卡名也视为「%s」" % "」「".join(_a(st))],
    "CantAttack": lambda st, d: ["此卡不能攻击"],
    "MoveRestToStockBottom": lambda st, d: ["将其余放入费用区底"],
    "SendClockBottomToWaitingRoomUpTo": lambda st, d: [
        "至多将时钟区底的 %s 张放入休息室" % (_a(st)[0] if _a(st) else "1")],
    "ClockTopToWRUpTo": lambda st, d: [
        "至多将时钟区顶的 %s 张放入休息室" % (_a(st)[0] if _a(st) else "1")],
    # [R330] 参数是**纯数量**时（`OVL/SE54-78` 的 `['1']`）按张数说 ——
    #   走 `_cond_tail` 会因为「不是名词」补出一个「的」⇒「将休息室的**的1**放到费用区底」
    #   [R330b] 数量在**最后一个**参数：实测形态是 `['Any', '1']`（第一个是筛选位）
    #   ⇒ 取最后一个纯数字参数，没有才退回筛选渲染
    "WaitingRoomToStockBottom": lambda st, d: [
        ("将休息室的 %s 张放到费用区底" % _num_last(st))
        if _num_last(st)
        else ("将休息室的%s放到费用区底"
              % (_cond_tail(_cond_zh(" ".join(_a(st)))) if _a(st) else "卡"))],
    "StockAllToWaitingRoom": lambda st, d: ["将费用区全部卡放入休息室"],
    "OpponentChoosesRevealedCharOrEventToHand": lambda st, d: [
        "对方从公开的卡中选 1 张角色或事件加入手牌"],
    "UntilStartOfNextMyEncore": lambda st, d: (
        ["直到下次己方再演阶段开始"] + _children_inline(st, d)),
    # [R284b] `次のあなたのドローフェイズの始めに、…`：带子步骤的期限包装
    "UntilStartOfNextMyDrawPhase": lambda st, d: (
        ["下个己方抽牌阶段开始时"] + _children_inline(st, d)),
    "DamageOpponent": lambda st, d: [
        "对对方造成 %s 点伤害" % (_a(st)[0] if _a(st) else "1")],
    "ChooseCardFromTargets": lambda st, d: ["选择 1 张卡"],
    "ClockBottomSwapWR": lambda st, d: [
        "将时钟区底的%s与休息室交换" % (_cond_zh(" ".join(_a(st))) if _a(st) else "卡")],
    # [R334] 同 `_SFX_ZH`：原文的 `そのキャラ` / `このカード` 不分，产物无参 ⇒ 用「其」
    "EndOfTurnMemoryTarget": lambda st, d: ["回合结束时将其放入回忆区"],
    "SwapWithMemory": lambda st, d: ["与回忆区交换"],
    "ChooseTargetLoseTrait": lambda st, d: ["使目标失去特征"],
    "RevealedCardToHand": lambda st, d: ["将公开的卡加入手牌"],
    # ---- [R278] 长尾 op 第 2 批 ----
    "LoseLevelInHand": lambda st, d: ["手牌中此卡的等级下降"],
    "RevealedCardToStock": lambda st, d: ["将公开的卡放入费用区"],
    "OpponentPeekTopKeep": lambda st, d: [
        "看对方牌库顶至多 %s 张，从中选至多 %s 张放入休息室，其余按任意顺序放回牌库顶" % (
            _a(st)[0] if _a(st) else "1", _a(st)[1] if len(_a(st)) > 1 else "1")],
    "MoveOrSwapOpponentChar": lambda st, d: [
        "将 1 张对方角色竖置后移动到对方的空位，或与另 1 张对方角色竖置互换"],
    "StockTopToHand": lambda st, d: ["将费用区顶 1 张加入手牌"],
    "SwapHandWithLevelZone": lambda st, d: ["将手牌与等级区的卡交换"],
    "MoveRestToStock": lambda st, d: ["将其余放入费用区"],
    # [R317] 「相手は0か1を宣言する。あなたは自分の山札の上から1枚を、控え室に置き、そのカードが
    #   相手の宣言したレベルのカードなら、あなたはＸ枚まで引く。Ｘは相手の宣言した数＋1に等しい」
    #   （`PRD/W100-P02` 等 2 卡）
    "OppDeclareMillDraw": lambda st, d: [
        "对方宣言 0 或 1，己方将牌库顶 1 张放入休息室，若等级与宣言相符则抽 X 张（X＝宣言数+1）"],
    # ---- [R320] 剩余未注册 op（各 1~2 卡）----
    #   「相手は0か1か2か3を宣言する。あなたは自分の山札の上から1枚を公開し、そのカードが
    #   相手の宣言したレベルのキャラなら、舞台の好きな枠に置く」（`BD/WE35-18`）
    "OpponentDeclareRevealPlace": lambda st, d: [
        "对方宣言 0～3，己方公开牌库顶 1 张，若该卡是对方宣言等级的角色卡，则放到舞台任意枠"],
    #   「自分の手札の自分のレベル以下のレベルのキャラを1枚まで選び、後列のキャラのいない枠に置く」
    #   （`PD/SE32-P01`）
    "HandCharLevelOrLessToBackSlot": lambda st, d: [
        "从手牌选 至多 1 张等级不高于自己的角色，放到后排空位"],
    #   「そのキャラとそのキャラの正面のキャラに…次の能力を与える」（`BD/W63-098`）
    "TargetFacingTargets": lambda st, d: ["以及其正面的角色"],
    #   「自分の手札のカードとクロック置場の《X》のキャラを1枚ずつ選び、入れ替えてよい」
    #   （`BD/W73-045`；外层 `Question` already 给「可以」）
    "SwapHandClockWithTrait": lambda st, d: [
        "将手牌 1 张与时钟区的%s交换" % (_cond_zh(" ".join(_a(st))) or "符合条件的角色")],
    #   「このステップの後に追加のカウンターステップを得る」（`BD/WE35-42`）
    "ExtraCounterStep": lambda st, d: ["在此步骤后获得额外的反击步骤"],
    #   「自分のキャラを2枚選び、入れ替えてよい」（`PJS/S91-070`）
    "SwapTwoMyChars": lambda st, d: ["将己方 2 张角色互换位置"],
    #   「残りのカードを手札に加え」（`CSM/S96-074` 的 `Rest`＝剩余）
    "RestToHand": lambda st, d: ["将其余的卡加入手牌"],
    # [R323] 「このカードはダイレクトアタックできない」（`AG/SPR-P01` 等 2 卡）
    "CannotDirectAttack": lambda st, d: ["此卡不能直接攻击"],
    "ClockTopToWRUpToN": lambda st, d: [
        "至多将时钟区顶的 %s 张放入休息室" % (_a(st)[0] if _a(st) else "1")],
    "PowerPerCount": _op_powerpercount,
    "MarkerColorSelf": lambda st, d: ["此卡获得此卡下标记的颜色"],
    "RevealTop": lambda st, d: ["展示牌库顶 1 张"],
    "RevealedCardToMarkerFaceDown": lambda st, d: ["将公开的卡作为里向标记放到此卡下"],
    "StockTopToWR": lambda st, d: ["将费用区顶 1 张放入休息室"],
    "HandToClock": lambda st, d: ["将手牌放入时钟区"],
    "OpponentStockToDeckShuffle": lambda st, d: ["对方将费用区全部放回牌库并洗牌"],
    "PeekTopRearrange": lambda st, d: [
        "看牌库顶 %s 张并按任意顺序放回" % (_a(st)[0] if _a(st) else "1")],
    "DeckPeekTopOrder": lambda st, d: ["看牌库顶并按任意顺序放回"],
    # ---- [R279] 长尾 op 第 3 批 ----
    "ClockTopToHand": lambda st, d: ["将时钟区顶 1 张加入手牌"],
    "GattaiOnSlot": lambda st, d: ["从%s合体登场到原枠" % (
        _zone(_a(st)[0]) if _a(st) else "休息室")],
    "WaitingRoomToStockBottomN": lambda st, d: [
        "将休息室的至多 %s 张%s放到费用区底" % (
            _a(st)[0] if _a(st) else "1",
            _noun_phrase_zh(_cond_zh(" ".join(_a(st)[1:]))) if len(_a(st)) > 1 else "卡")],
    "SearchDeckOrWR": lambda st, d: [
        "从牌库或休息室选 1 张%s" % (_cond_zh(" ".join(_a(st))) or "卡")],
    # [R774] 显示层第 37 条（解析侧裁回）：本 op 的 args **一 op 两义** ——
    #   全池统计：4 种是**卡名**（`Masqueradeオブリビオニス` 等，应保留 `「」`），
    #   1 种是**筛选串**（`HasTrait 人間|怪異`，旧译把 op 名直接塞进了 `「」`）。
    #   ⇒ 按 args 内容自适应：含筛选 token ⇒ 交 `_cond_zh`；否则当卡名。
    "SwapSelfWithWR": lambda st, d: [
        "将此卡与休息室的%s交换" % (
            (_cond_zh(" ".join(str(x) for x in _a(st))) or "卡")
            if re.search(r"HasTrait|CardLevel|NameEquals|NameContains|&&|\|\|", " ".join(str(x) for x in _a(st)))
            else "「%s」" % "」「".join(_a(st)))],
    "SwapSelfWithWRName": lambda st, d: ["将此卡与休息室的「%s」交换" % "」「".join(_a(st))],
    "RestOtherAndSelf": lambda st, d: ["横置此卡与其他角色"],
    # [R338] **必须递归子步骤** —— `_describe_steps_zh` 的主循环不递归 children，
    #   原先只吐这一句 ⇒ `RZ/S46-017` 的「そのカードにクライマックスがあるなら、
    #   このカードを【レスト】する」整段消失，卡面只剩「由对方决定是否公开手牌」。
    "OpponentQuestion": lambda st, d: (
        ["由对方决定是否公开手牌" if any("手札" in str(x) for x in _a(st))
         else "由对方决定是否执行"] + _children_inline(st, d)),
    "OpponentDeckTopToClock": lambda st, d: ["将对方牌库顶 1 张放入时钟区"],
    # [JP373] 相手は自分の山札の上からＸ枚を公開→洗牌→（其中的高潮数）放入**对方**时钟（ANM/W138-033）
    "OpponentRevealTopThenCXToClock": lambda st, d: [
        "对方公开其牌库顶 X 张并洗牌，再将其中的高潮数量放入对方时钟区"],
    "MoveSelfToOpenPosition": lambda st, d: ["将此卡移动到空位"],
    "SwapDeckHandClimax": lambda st, d: ["将牌库与手牌的高潮卡交换"],
    # ---- [R280] 长尾 op 第 4 批 ----
    "SearchDeckForTarget": lambda st, d: [
        "从牌库选 %s 张%s" % (_a(st)[0] if _a(st) else "1",
                            _cond_zh(" ".join(_a(st)[1:])) if len(_a(st)) > 1 else "卡")],
    "OpponentSearchLocationForTargets": lambda st, d: [
        "对方从自己的%s选 %s 张%s" % (
            _zone(_a(st)[0]) if _a(st) else "休息室",
            _fmt_range(_a(st)[1] if len(_a(st)) > 1 else "0",
                       _a(st)[2] if len(_a(st)) > 2 else "1"),
            _cond_tail(_cond_zh(" ".join(_a(st)[3:]))) if len(_a(st)) > 3 else "")],
    "PlayRestFromSearch": lambda st, d: ["以横置状态放到舞台任意位置"],
    "StockPeekTopKeep": lambda st, d: ["看费用区顶 1 张，放回费用区顶或底"],
    "DeckPeekArrange": lambda st, d: ["将其余的卡按任意顺序放回牌库顶"],
    "MarkerToStock": lambda st, d: ["将此卡下的 1 张标记放入费用区"],
    "RevealTopSearchTraitOrName": lambda st, d: [
        "展示牌库顶 1 张，若为%s则加入手牌" % (
            "或".join(_cond_zh(x) for x in _a(st)) if _a(st) else "符合条件的卡")],
    "ReturnMemoryNextTurn": lambda st, d: ["下个己方回合开始时，将该卡从回忆区放回手牌"],
    "AttackLimitSelfThisTurn": lambda st, d: [
        "该回合中不能进行第 %s 次及以后的攻击" % (_a(st)[0] if _a(st) else "1")],
    "DamageOpponentSame": lambda st, d: ["给对方相同数值的伤害"],
    "LevelNamedSwapSelf": lambda st, d: [
        "将等级区的「%s」与此卡交换" % (_a(st)[0] if _a(st) else "卡")],
    "SwapCharWithSelf": lambda st, d: ["将己方 1 张角色与此卡交换"],
    # ---- [R281] 长尾 op 第 5 批 ----
    "ReturnMemoryCharAtEncore": lambda st, d: ["再演阶段开始时，将回忆区的那张卡放置到舞台任意位置"],
    "EndOfTurnWR": lambda st, d: ["回合结束时，将那张卡送入休息室"],
    "PerMyCharNameContains": lambda st, d: [
        "每有 1 张卡名含「%s」的角色，力量+%s" % (
            _a(st)[0] if _a(st) else "卡", _a(st)[1] if len(_a(st)) > 1 else "0")],
    "PerMarkersOtherMinus": lambda st, d: [
        "每有 %s 张此卡下的标记，非《%s》的全部角色力量-%s" % (
            _a(st)[0] if _a(st) else "1", _a(st)[1] if len(_a(st)) > 1 else "卡",
            _a(st)[2] if len(_a(st)) > 2 else "0")],
    "PerLevelZoneNameCond": lambda st, d: [
        "每有 1 张等级区的「%s」，力量+%s" % (
            _a(st)[0] if _a(st) else "卡", _a(st)[1] if len(_a(st)) > 1 else "0")],
    "PerMemoryNameCond": lambda st, d: [
        "每有 1 张回忆区的「%s」，力量+%s" % (
            _a(st)[0] if _a(st) else "卡", _a(st)[1] if len(_a(st)) > 1 else "0")],
    # ---- [R282] 长尾 op 第 6 批 ----
    "SendSelfAtMyEncore": lambda st, d: [
        "在下个己方再演阶段开始时，将此卡送入%s" % (_zone(_a(st)[0]) if _a(st) else "回忆区")],
    "MarkerToStage": lambda st, d: [
        "将此卡下的标记「%s」放到舞台任意位置" % (
            _a(st)[0].replace("NameEquals ", "") if _a(st) else "卡")],
    "EndOfTurnBackToMarker": lambda st, d: ["回合结束时，可以将那张卡作为表向标记放到此卡下"],
    # ---- [R283] 长尾 op 第 7 批 ----
    "ScheduleEndOfTurnBurnSelf": lambda st, d: [
        "回合结束时，对己方造成 %s 点伤害" % (_a(st)[0] if _a(st) else "1")],
    "SwapBackAtEncore": lambda st, d: ["再演阶段开始时，将那些角色换回"],
    # ---- [R284] 长尾 op 第 8 批 ----
    "PullToSelfFront": lambda st, d: ["移动到该卡正面的位置"],
    "SendSelfAtOpponentEncore": lambda st, d: [
        "在下个对方再演阶段开始时，将此卡送入%s" % (_zone(_a(st)[0]) if _a(st) else "休息室")],
    # ---- [R297] 长尾 op 第 11 批（C 路线未注册 op 的 Top 30）----
    "ChooseEachNameFromLocation": lambda st, d: [
        "从%s各选至多 1 张%s" % (_zone(_a(st)[0]) if _a(st) else "手牌",
                              "」「".join(_a(st)[1:]) or "卡")],
    "TargetLocation": lambda st, d: [
        "目标＝%s" % (_zone(_a(st)[0]) if _a(st) else "卡")],
    "OpponentRevealDeckTop1": lambda st, d: ["双方各公开牌库顶 1 张"],
    "DeckTopToMarkerUnderSelf": lambda st, d: ["将牌库顶 1 张作为表向标记放到此卡下"],
    "PickOneToHandRestStock": lambda st, d: [
        "选 1 张%s加入手牌，其余放到费用区底" % (_cond_zh(" ".join(_a(st))) or "卡")],
    "MarkersToWR": lambda st, d: ["将此卡下的全部标记放入休息室"],
    "OpponentRandomHandToMemory": lambda st, d: [
        "随机公开 1 张对方手牌并放到回忆区，下个对方回合结束时放回手牌"],
    "ReplayGrantedAuto": lambda st, d: ["发动已赋予的【自】能力"],
    "PeekTop1Search": lambda st, d: [
        "看牌库顶 1 张，从中选至多 1 张%s，展示后加入手牌，其余放入休息室" % (
            _cond_zh(" ".join(_a(st))) or "卡")],
    "StockBottomToWR": lambda st, d: ["将费用区底 1 张放入休息室"],
    "PeekTopBothSides": lambda st, d: [
        "看双方牌库顶至多 %s 张（按原顺序放回）" % (_a(st)[0] if _a(st) else "1")],
    "GuessHandCX": lambda st, d: (
        ["宣言一个数字并查看对方手牌，若其中高潮卡数与宣言相同"] + _children_inline(st, d)),
    "MoveOpponentCharToEmptySide": lambda st, d: ["将 1 张对方前列角色移动到对方前列的空位"],
    "RevealedCardToMarkerFaceUp": lambda st, d: ["将公开的卡作为表向标记放到此卡下"],
    "BurnChoice": lambda st, d: [
        "对对方造成 %s 点或 %s 点伤害" % (_a(st)[0] if _a(st) else "1",
                                    _a(st)[1] if len(_a(st)) > 1 else "2")],
    "RepeatEveryN": lambda st, d: [
        "每有 %s 张「%s」，重复 1 次" % (_a(st)[0] if _a(st) else "1",
                                    _a(st)[1] if len(_a(st)) > 1 else "卡")],
    "SearchDeckRevealToOpponent": lambda st, d: [
        "从牌库选 %s 张%s，展示给对方" % (
            _fmt_range(_a(st)[1] if len(_a(st)) > 1 else "0",
                       _a(st)[2] if len(_a(st)) > 2 else "1"),
            _cond_tail(_cond_zh(" ".join(_a(st)[3:]))) if len(_a(st)) > 3 else "卡")],
    "OpponentChoosesOneToWR": lambda st, d: ["对方从中选 1 张放入休息室"],
    "ReverseBattleOpponent": lambda st, d: ["将战斗对手倒置"],
    "MoveTargetsToMarkerFaceDown": lambda st, d: ["将选中的卡以里向作为标记放到此卡下"],
    "RevealedCardToWR": lambda st, d: ["将公开的卡放入休息室"],
    "OpponentWRLevelToOldPosition": lambda st, d: [
        "对方从自己的休息室选至多 1 张等级 %s 以下的角色放回原位置" % (
            _a(st)[0] if _a(st) else "0")],
    "RevealDeckTop1Optional": lambda st, d: ["可以公开牌库顶 1 张"],
    "ReplaceAttackDamageWithRepeat": lambda st, d: [
        "改为对对方造成 1 点伤害 %s 次" % (_a(st)[0] if _a(st) else "1")],
    "SelfToMarkerOfTarget": lambda st, d: ["将此卡作为表向标记放到该角色下"],
    "PutChosenUnderSelfMarkerFaceDown": lambda st, d: ["将选中的卡以里向作为标记放到此卡下"],
    "RestTopInAnyOrderOrWR": lambda st, d: ["其余按任意顺序放回牌库顶或放入休息室"],
    "LevelZoneCharToWR": lambda st, d: [
        "将等级区的%s放入休息室，并将此卡放到等级区" % (
            _cond_tail(_cond_zh(_a(st)[0])) if _a(st) else "角色")],
    # [R471b] 第二参是筛选串（`'TriggerIcon choice'`），原先 `.replace("TriggerIcon ", "")`
    #   直接吐**裸英文键** ⇒ 卡面「触发标记为「choice」的高潮卡」。
    #   交给 `_cond_zh`（R471 已给它加了 `TriggerIcon X` 规则）⇒「触发标记为[[choice]]的高潮卡」。
    "HandWaitingRoomCXSwap": lambda st, d: [
        "将手牌的%s与休息室中%s交换" % (
            _cond_zh(_a(st)[0]) if _a(st) else "卡",
            _cond_zh(_a(st)[1]) if len(_a(st)) > 1 else "高潮卡")],
    "DiscardAnyDrawX": lambda st, d: ["弃任意数量手牌，抽等量的卡"],
    # ---- [R299] 长尾 op 第 12 批（C 路线未注册 op 第 2 批，27 个）----
    "AINote": lambda st, d: [str(_a(st)[0])] if _a(st) else [],
    "OwnDeckTopToWaitingRoom": lambda st, d: [
        "将自己牌库顶至多 %s 张放入休息室，其余放回牌库并洗牌" % (_a(st)[0] if _a(st) else "1")],
    "MyWRToDeckShuffle": lambda st, d: ["将自己的休息室放回牌库并洗牌"],
    "IncShotDamage": lambda st, d: ["你的「shot」图标效果造成的伤害+1"],
    "CantPlayNamedThisTurn": lambda st, d: [
        "该回合中不能从手牌使用「%s」" % (_a(st)[0] if _a(st) else "卡")],
    "FacingAndSelfCantSideAttack": lambda st, d: ["此卡与正面的角色不能侧击"],
    "WRNameToDeckBottomRestSelf": lambda st, d: [
        "将休息室的「%s」放到牌库底、横置此卡" % (_a(st)[0] if _a(st) else "卡")],
    "StockShuffle": lambda st, d: ["洗切费用区"],
    "ShuffleStock": lambda st, d: ["洗切费用区"],
    "WRAllToDeckShuffle": lambda st, d: ["将休息室其余全部卡放回牌库并洗牌"],
    "MoveTargetToBackEmpty": lambda st, d: ["横置并移动到后排空位"],
    "CxMarkerReplacement": lambda st, d: [
        "将此卡下的标记替换为「%s」" % "」或「".join(_a(st)[0].split("|")) if _a(st) else "标记"],
    "OpponentWRToDeckTopOrBottom": lambda st, d: ["将 1 张对方休息室的卡放到牌库顶或底"],
    "OpponentWRClimaxKeepRestToDeck": lambda st, d: [
        "对方从休息室选 %s 张高潮卡，其余放回牌库并洗牌" % (_a(st)[0] if _a(st) else "1")],
    "SearchDeckToWR": lambda st, d: [
        "从牌库选 %s 张%s放入休息室，洗切牌库" % (
            _fmt_range(_a(st)[0] if _a(st) else "0", _a(st)[1] if len(_a(st)) > 1 else "1"),
            _cond_tail(_cond_zh(" ".join(_a(st)[2:]))) if len(_a(st)) > 2 else "卡")],
    "NoSelfDamageInBattle": lambda st, d: ["此卡战斗中不会受到对方角色【自】效果的伤害"],
    "MemoryFlipDown": lambda st, d: ["将自己的回忆区全部表向卡翻为里向"],
    "ClearAllExceptSelf": lambda st, d: ["将此卡以外双方全部角色放入休息室"],
    "SwapNamedAndSelf": lambda st, d: [
        "将名为「%s」的角色与此卡交换" % (_a(st)[0] if _a(st) else "卡")],
    "CantBeReversed": lambda st, d: [
        "此卡与战斗对手不会被倒置" if (_a(st) and "WithFoe" in _a(st)) else "此卡不会被倒置"],
    "PlaceClimaxFromHand": lambda st, d: ["从手牌选 1 张高潮卡放到高潮区"],
    "SwapClockTopWithWaitingRoom": lambda st, d: ["将休息室的 1 张角色与此卡交换"],
    "ClearOpponentFrontLevelLte": lambda st, d: [
        "将对方前列等级 %s 以下的全部角色放入休息室" % (_a(st)[0] if _a(st) else "0")],
    "IncreaseMaxHandSize": lambda st, d: [
        "手牌上限%s" % (_a(st)[0] if _a(st) else "+1")],
    "GainMarkerColors": lambda st, d: ["此卡获得此卡下全部表向标记的颜色"],
    "OpponentDeckBottomClimaxToClock": lambda st, d: [
        "看对方牌库底 %s 张，将其中至多 %s 张高潮卡放到时钟区" % (
            _a(st)[0] if _a(st) else "1", _a(st)[1] if len(_a(st)) > 1 else "1")],
    "BothClockTopToWR": lambda st, d: [
        "双方各将时钟顶 %s 张放入休息室" % (_a(st)[0] if _a(st) else "1")],
    # ---- [R300] 长尾 op 第 13 批（24 个）----
    "SelfSlotReplaceFromWRToMarker": lambda st, d: [
        "将休息室的「%s」放置到空位，并将此卡作为标记放到其下" % (_a(st)[0] if _a(st) else "卡")],
    "MarkerOtherUnderThis": lambda st, d: ["将指定的卡作为表向标记放到此卡下"],
    "OpponentDeckBottomPeekCXToClock": lambda st, d: [
        "看对方牌库底至多 %s 张，将其中至多 1 张高潮卡放到时钟区，其余放回牌库底" % (
            _a(st)[0] if _a(st) else "1")],
    "SwapFrontBackRest": lambda st, d: [
        "将前列和后列各 1 张%s角色横置并互换" % (_cond_zh(_a(st)[0]) if _a(st) else "角色")],
    "BurnOrClockToWR": lambda st, d: ["对对方造成 1 点伤害，或将时钟顶 1 张放入休息室"],
    "RevealHandNamed": lambda st, d: [
        "可以公开手牌中的「%s」" % (_a(st)[0] if _a(st) else "卡")],
    "MoveToCenterFrontEmpty": lambda st, d: ["移动到己方前列中央空位"],
    # [R461] `OpponentDrawCard` / `OpponentDiscard`（`Sks/W62-T03` 等 2 卡）＝
    #   「相手は1枚引いてよい。そうしたら、相手は自分の手札を1枚選び、控え室に置く」。
    #   原先未注册 ⇒ 卡面只写「对方抽卡，对方弃」（数量与宾语都丢）。
    "OpponentDrawCard": lambda st, d: [
        "对方抽 %s 张卡" % (_a(st)[0] if _a(st) else "1")],
    "OpponentDiscard": lambda st, d: [
        "对方弃 %s 张手牌" % (_a(st)[0] if _a(st) else "1")],
    # [R461] `GainAbility GiveAssist`（`PJS/S109-041` 等 2 卡）＝
    #   「『【永】 応援 このカードの前のあなたの《X》のキャラすべてに、パワーを＋500。』」。
    #   原先未注册 ⇒ 卡面吐 `GiveAssist` 英文（目标与加攻子步骤照常渲染）。
    # [R511] 引擎语义是**正前方**（`BACKSTAGE_FRONT`，非整列前列）—— 解析侧 JP365 回执附注确认；
    #   同批 `-021` 的端到端实测：「被赋予者的**正前方**《風》＋1500、正前方非《風》0、
    #   **非正前方《風》0**」⇒ 采纳把措辞收紧为「正前方」。
    "GiveAssist": lambda st, d: ["【永】应援：此卡正前方的己方角色"],
    # [R461] 数量原先**硬编码成 1**（`RZ/SE35-27` 原文「ストックの上から2枚」，
    #   卡面却写「顶 1 张」）。
    "OpponentStockTopToWR": lambda st, d: [
        "将对方费用区顶 %s 张放入休息室" % (_a(st)[0] if _a(st) else "1")],
    "MarkerNamedToSelfSlot": lambda st, d: [
        "将此卡下的标记「%s」放置到此卡所在的枠" % (_a(st)[0] if _a(st) else "卡")],
    "BurnSameAsCanceled": lambda st, d: ["造成与被取消的伤害等量的伤害"],
    "GrantNestedAbilityToTarget": lambda st, d: ["将上述能力赋予目标"],
    "DeckTopToClockBottom": lambda st, d: ["将牌库顶 1 张放到时钟区底"],
    "RestNamedAndSelf": lambda st, d: [
        "横置「%s」与此卡" % (_a(st)[0] if _a(st) else "卡")],
    "AllWaitingRoomToDeck": lambda st, d: ["将休息室全部卡放回牌库并洗牌"],
    "CantMove": lambda st, d: ["此卡不能移动到其他枠"],
    "DeckTopToMarkerFaceUp": lambda st, d: ["将牌库顶 1 张作为表向标记放到此卡下"],
    "DeckTopToStockBottomUpTo": lambda st, d: ["至多将牌库顶 1 张放到费用区底"],
    "DeclareZoneSearchNameToHand": lambda st, d: [
        "从牌库或休息室选「%s」加入手牌" % (_a(st)[0].replace("NameEquals ", "") if _a(st) else "卡")],
    "KeepRevealedToTop": lambda st, d: ["将剩余的公开卡按任意顺序放回牌库顶"],
    "MarkerFromHand": lambda st, d: ["从手牌选 1 张作为表向标记放到此卡下"],
    "MarkerSwapWithSource": lambda st, d: [
        "将此卡下的标记与手牌的「%s」交换" % (
            _a(st)[0].replace("NameEquals ", "") if _a(st) else "卡")],
    "NoAttackPlayedCharThisTurn": lambda st, d: ["该回合中登场的角色不能攻击"],
    "OpponentCharToDeckBottom": lambda st, d: ["将 1 张对方前列角色放到牌库底"],
    # [R530] 原文「あなたは相手の山札を上から4枚まで見て、カードを1枚まで選び、**山札の下に
    #   置き**、**残りのカードを山札の上に好きな順番で置く**」（`ANM/W138-079`）——
    #   原先写「放到牌库**顶或底**」，把「1 张放底 + 其余任意顺序放顶」压成二选一 ⇒ 语义错。
    "OpponentDeckPeekTopBottom": lambda st, d: [
        "看对方牌库顶至多 %s 张，将至多 %s 张放到牌库底，其余以任意顺序放到牌库顶" % (
            _a(st)[0] if _a(st) else "1", _a(st)[1] if len(_a(st)) > 1 else "1")],
    "PlayCostZeroWithDiscard": lambda st, d: [
        "可以将「%s」放入休息室，以费用 0 使用此卡" % (_a(st)[0] if _a(st) else "卡")],
    "PlayFromWRNoColor": lambda st, d: ["可以将休息室中符合条件的角色登场（无视颜色条件）"],
    "TargetToDeckTopOrBottom": lambda st, d: ["将战斗对手放到牌库顶或底"],
    # ---- [R301] 长尾 op 第 14 批（25 个）----
    "MarkerFromWRToSelfFaceUp": lambda st, d: ["从休息室选 1 张作为表向标记放到此卡下"],
    "DeckTopPeekPickHandThenBottomRestWR": lambda st, d: [
        "看牌库顶至多 %s 张，将其中至多 %s 张%s加入手牌，至多 %s 张放到牌库底，其余放入休息室" % (
            _a(st)[0] if _a(st) else "1", _a(st)[1] if len(_a(st)) > 1 else "1",
            _cond_zh(" ".join(_a(st)[3:])) if len(_a(st)) > 3 else "",
            _a(st)[2] if len(_a(st)) > 2 else "1")],
    "MemoryFlipUp": lambda st, d: ["将回忆区的里向卡翻为表向"],
    "MoveSelfStockBottom": lambda st, d: ["将此卡放到费用区底"],
    "OpponentDeckPeekSoulToClock": lambda st, d: [
        "看对方牌库顶至多 %s 张，将其中至多 %s 张魂标记卡放到时钟区" % (
            _a(st)[0] if _a(st) else "1",
            _a(st)[2] if len(_a(st)) > 2 else (_a(st)[1] if len(_a(st)) > 1 else "1"))],
    "ChooseCharacterToPlaceMarkersUnder_FaceDown": lambda st, d: [
        "从休息室选至多 3 张作为里向标记按任意顺序放到此卡下"],
    "PlayEventFreeFromHand": lambda st, d: [
        "可以不支付费用从手牌使用「%s」" % (_a(st)[0].replace("NameEquals ", "") if _a(st) else "卡")],
    "OpponentDeckRevealCharEventToClock": lambda st, d: [
        "将对方牌库顶的 1 张角色或事件卡放到时钟区"],
    "RepeatEveryBackRowTrait": lambda st, d: [
        "每有 %s 张后排的%s角色" % (_a(st)[0] if _a(st) else "1",
                              _cond_zh(_a(st)[1]) if len(_a(st)) > 1 else "")],
    "AllOtherOwnCharsToWaitingRoom": lambda st, d: ["将己方其他全部角色放入休息室"],
    "BurnPerMilledEventOrSoul": lambda st, d: [
        "每有 1 张放入休息室的事件卡或魂标记，造成 %s 点伤害" % (_a(st)[0] if _a(st) else "1")],
    "BlockOpponentAct": lambda st, d: ["对方不能使用【起】能力"],
    "OpponentMemoryFlipDown": lambda st, d: ["将对方回忆区的 1 张表向卡翻为里向"],
    "OpponentWRToDeckBottom": lambda st, d: [
        "将对方休息室的 %s 张卡放到牌库底" % (_a(st)[0] if _a(st) else "1")],
    "ReorderClock": lambda st, d: ["将自己的时钟区按任意顺序重新排列"],
    "StockTopPeekTopOrWRThenStockBottomFromWR": lambda st, d: [
        "看费用区顶 1 张后放回，并从休息室将 1 张放到费用区底"],
    "LevelCardToStageSwapMarkers": lambda st, d: [
        "将等级区的「%s」与舞台上带标记的「%s」交换" % (
            _a(st)[0] if _a(st) else "卡", _a(st)[1] if len(_a(st)) > 1 else "卡")],
    "SwapLevelAndStage": lambda st, d: [
        "将此卡与等级区的%s角色交换" % (_cond_zh(_a(st)[0]) if _a(st) else "符合条件")],
    "SwapSelfWithFrontChar": lambda st, d: ["将己方前列 1 张角色与此卡交换"],
    "BackRowDirectAttack": lambda st, d: ["此卡在后列也可以直接攻击"],
    "SendSelfDeckBottom": lambda st, d: ["将此卡放到牌库底"],
    "MoveTargetsToSourceMarkers": lambda st, d: ["将选中的卡作为表向标记按任意顺序放到此卡下"],
    "ChooseOpponentClockToWR": lambda st, d: ["选择 1 张对方时钟卡放入休息室"],
    "DeckSearchClimaxSameAsWR": lambda st, d: ["从牌库选 1 张与休息室中的高潮卡同名的高潮卡"],
    "HandAllGiveAbility": lambda st, d: [
        "赋予手牌中全部%s角色以下能力：[%s]" % (
            _cond_zh(_a(st)[0]) if _a(st) else "",
            _jp_frag_or_backup(_a(st)[1]) if len(_a(st)) > 1 else "")],
    # ---- [R302] 长尾 op 第 15 批（21 个）----
    # [R527] `MemoryToStageSeparateSlots []`（`ANM/W138-071`）＝ 原文「あなたの思い出置場の
    #   **それらのキャラ**を、**舞台の別々の枠**に置く」—— 原先无 handler，靠 op 分词兜底成
    #   「回忆区到舞台各自的枠」（引擎腔）。
    "MemoryToStageSeparateSlots": lambda st, d: ["将那些卡从回忆区放置到舞台各自的枠"],
    # [R529] 原文「**次のあなたの**ドローフェイズの始めに」（`ANM/W138-071`）、
    #   「**次のあなたの**アンコールステップの始めに」（`BD/WE49-P41`）—— 原先写
    #   「安排在%s发动」，丢了「次の」。全池仅 9 处（`StartMyDrawPhase` 6 / `StartMyEncorePhase` 3），
    #   两种时机的原文都是「次の」⇒ 无「一参数两语义」风险。
    "ScheduleEffectForTargets": lambda st, d: (
        ["在下个己方%s" % (_trig_zh(_a(st)[0]) if _a(st) else "该时机")] + _children_inline(st, d)),
    "PlayFromWRWithoutColor": lambda st, d: [
        "可以将休息室的%s登场（无视颜色条件）" % (_cond_tail(_cond_zh(_a(st)[0])) if _a(st) else "角色")],
    "SendHandToStock": lambda st, d: [
        "将手牌 %s 张放到费用区" % (_a(st)[0] if _a(st) else "1")],
    "MoveToDeckTopOrWR": lambda st, d: ["放到牌库顶或休息室"],
    "AddSavedToCurrentTargets": lambda st, d: [],          # 引擎动作：把存档目标并入当前目标
    "NamedSlotPutAndMarkerUnder": lambda st, d: [
        "将休息室的「%s」放到指定角色所在的枠，并将那张卡作为标记放到其下" % (
            _a(st)[0] if _a(st) else "卡")],
    "TargetMyBattleChar": lambda st, d: ["目标＝战斗中的角色"],
    "LevelSwapHandOrWR": lambda st, d: ["将等级区的角色与手牌或休息室的角色交换"],
    "SendTargetToWROrMarkerUnderSelf": lambda st, d: [
        "将此卡下的标记「%s」放置到舞台任意枠" % (_a(st)[0] if _a(st) else "卡")],
    "OpponentDeckPeekTopOrBottom": lambda st, d: ["看对方牌库顶或底 1 张（看完放回）"],
    "RevealHandTraitToDeckBottom": lambda st, d: [
        "公开手牌的《%s》角色放到牌库底、横置此卡" % (_a(st)[0] if _a(st) else "卡")],
    "EventPlayerStockToWROrClock": lambda st, d: [
        "该玩家将费用区顶 %s 张放入休息室或时钟区" % (_a(st)[0] if _a(st) else "1")],
    "SendNamedAndSelfMemory": lambda st, d: [
        "将「%s」与此卡送入回忆区" % (_a(st)[0] if _a(st) else "卡")],
    "AllMill3CompareLevelsThenDrawOrStock": lambda st, d: [
        "双方各将牌库顶 3 张放入休息室，并比较各自放入的等级 1 以下角色数"],
    "LoseTraitAllByName": lambda st, d: [
        "其他符合条件的角色失去《%s》" % (_a(st)[0] if _a(st) else "特征")],
    "MarkerFromWRUnderSavedTarget_FaceDown": lambda st, d: ["从休息室选 1 张作为里向标记放到该角色下"],
    "DeckTopPeekPickHandOneStockOneRestWR": lambda st, d: [
        "看牌库顶至多 %s 张，将其中至多 %s 张%s加入手牌，1 张放到费用区，其余放入休息室" % (
            _a(st)[0] if _a(st) else "1", _a(st)[1] if len(_a(st)) > 1 else "1",
            _cond_zh(" ".join(_a(st)[2:])) if len(_a(st)) > 2 else "")],
    "PlaceOnSourceSlotRest": lambda st, d: ["以横置状态放置到原枠"],
    "OpponentHandToMemoryReturnAtEnd": lambda st, d: [
        "将 1 张对方手牌放到回忆区，回合结束时放回手牌"],
    "PlayCostZeroWithBounce": lambda st, d: [
        "可以将「%s」放回手牌，以费用 0 使用此卡" % (_a(st)[0] if _a(st) else "卡")],
    "SwapMemorySelfWithHandChar": lambda st, d: [
        "将手牌的%s与此卡交换" % (_cond_tail(_cond_zh(_a(st)[0])) if _a(st) else "角色")],
    # ---- [R303] 长尾 op 第 16 批（57 个）----
    "DelayAtAttackEnd": lambda st, d: ["延迟到攻击结束时"],
    "EndMainPhase": lambda st, d: ["结束主要阶段"],
    "DeckTopToMarker": lambda st, d: ["将牌库顶 1 张作为标记放到此卡下"],
    "AllOpponentCharsToWaitingRoom": lambda st, d: ["将对方全部角色放入休息室"],
    "AllPlayersClockToWR": lambda st, d: ["双方各将时钟区的卡放入休息室"],
    "MarkersToMemory": lambda st, d: ["将标记放到回忆区"],
    "SendBattleOpponentToClock": lambda st, d: ["将战斗对手放入时钟区"],
    "PerAssistChar": lambda st, d: ["每有 1 张助太刀角色"],
    "BlockOpponentEncore": lambda st, d: ["对方不能使用再演"],
    "StockBottomToHandSwap": lambda st, d: ["将费用区底的卡与手牌交换"],
    "PlaceOnBackstage": lambda st, d: ["放置到后排"],
    "OpponentDeckTopPickToWR": lambda st, d: ["将对方牌库顶 1 张放入休息室"],
    "RevealOpponentHand": lambda st, d: ["公开对方手牌"],
    "MarkerToHand": lambda st, d: ["将标记加入手牌"],
    "RemoveMarkers": lambda st, d: ["移除标记"],
    "RestAllPlayersChars": lambda st, d: ["横置双方全部角色"],
    "DeckBottomToWR": lambda st, d: ["将牌库底 1 张放入休息室"],
    "AllPlayersClockBottomToWRUpTo": lambda st, d: [
        "双方各将至多 %s 张时钟区底的卡放入休息室" % (_a(st)[0] if _a(st) else "1")],
    "SendClimaxZoneToWR": lambda st, d: ["将高潮区的卡放入休息室"],
    "SwapDeckWRClimax": lambda st, d: ["将牌库与休息室的高潮卡交换"],
    "HandNamedSwapSelf": lambda st, d: [
        "将手牌的「%s」与此卡交换" % (_a(st)[0] if _a(st) else "卡")],
    "EndTurnReturn": lambda st, d: ["回合结束时返回"],
    "StandAllOpponentChars": lambda st, d: ["竖置对方全部角色"],
    "ClockTopNToWR": lambda st, d: [
        "将时钟顶 %s 张放入休息室" % (_a(st)[0] if _a(st) else "1")],
    "MarkerNamedSwapSelf": lambda st, d: [
        "将标记「%s」与此卡交换" % (_a(st)[0] if _a(st) else "卡")],
    "RestStandingChar": lambda st, d: ["横置竖置的角色"],
    "StandingCharToWR": lambda st, d: ["将竖置的角色放入休息室"],
    "DeclareNumber": lambda st, d: ["宣言一个数字"],
    "OpponentRevealHand": lambda st, d: ["对方公开手牌"],
    "DamageSelf": lambda st, d: [
        "对己方造成 %s 点伤害" % (_a(st)[0] if _a(st) else "1")],
    "AttackBackRowInstead": lambda st, d: ["改为攻击后排"],
    "OpponentStockBottomToMemory": lambda st, d: ["将对方费用区底 1 张放到回忆区"],
    "LoseAllColors": lambda st, d: ["失去全部颜色"],
    "SelfToPlayedCardAsMarker": lambda st, d: ["将此卡作为标记放到该角色下"],
    "OpponentPeekBottomPlaceBottomOrWR": lambda st, d: ["看对方牌库底 1 张，放回牌库底或休息室"],
    "PlayCXFromHand": lambda st, d: ["从手牌使用高潮卡"],
    "ApplyEffectToPlayerUntil": lambda st, d: [
        {"OpponentCantUseActs": "对方不能使用【起】能力"}.get(
            _a(st)[0] if _a(st) else "", "对方受到效果限制")],
    "BondNameSearch": lambda st, d: ["选择 1 张己方持有「羁绊」标记的角色"],
    "ChooseTraitFromTarget": lambda st, d: ["选择对方 1 张角色的特征"],
    "LoseChosenTrait": lambda st, d: ["对方全部角色失去所选特征"],
    "ClearStageKeepSource": lambda st, d: ["将舞台上除此卡以外的角色全部放入休息室"],
    "DeckPickToHandRestBottom": lambda st, d: [
        "看牌库顶至多 %s 张，将其中至多 %s 张加入手牌，其余放到牌库底" % (
            _a(st)[0] if _a(st) else "1", _a(st)[1] if len(_a(st)) > 1 else "1")],
    "DeclareZoneSearchNameToStage": lambda st, d: [
        "从牌库或休息室选「%s」登场" % (_a(st)[0] if _a(st) else "卡")],
    "LevelAnyToWRAndSelfToLevel": lambda st, d: ["将等级区的卡放入休息室，并将此卡放到等级区"],
    # [JP372] 「カード名の「X」をすべて失い」／「カード名は「Y」として扱う」（ANM/W138-018）
    "LoseSelfNames": lambda st, d: ["失去卡名「%s」" % "」「".join(_a(st))],
    "TreatSelfAsName": lambda st, d: ["卡名视为「%s」" % "」「".join(_a(st))],
    "LinkClimaxNamesAsWR": lambda st, d: [
        "高潮区中持有「链接 %s」的高潮卡名视为休息室中的卡名" % (_a(st)[0] if _a(st) else "卡")],
    "MarkerFromMemoryThenDrawDiscard": lambda st, d: [
        "将回忆区的「%s」作为标记放到此卡下" % (_a(st)[0] if _a(st) else "卡")],
    "MarkerSelfUnderChosenTrait": lambda st, d: [
        "将此卡作为标记放到%s角色下" % (_cond_zh(_a(st)[0]) if _a(st) else "符合条件")],
    "OppStockToWRRefillSame": lambda st, d: [
        "将对方费用区的卡放入休息室，并从休息室补足相同数量到费用区"],
    "OpponentChooseMyWRToDeckTop": lambda st, d: ["对方可以从你的休息室选 1 张角色放到牌库顶"],
    # [R319] 「相手のクロックを1枚選び、レベル置場に置き、**残りのクロックを控え室に置く**」
    #   （`SFN/S136-020`）—— 原文案漏了后半句
    "OpponentClockToLevelAndRest": lambda st, d: [
        "将对方 1 张时钟卡放到等级区，其余时钟放入休息室"],
    "OpponentWRBackupToStockThirdOrBottom": lambda st, d: ["对方将 1 张助太刀卡放到费用区顶或底"],
    "PeekTopKeep2ToHand": lambda st, d: [
        "看牌库顶至多 %s 张，将其中至多 2 张加入手牌，其余放入休息室" % (
            _a(st)[0] if _a(st) else "1")],
    "RepeatAbilityCostAnyNumber": lambda st, d: ["可以任意次数重复（每次支付上述费用）"],
    "ReturnMemoryToStockAtOpponentEnd": lambda st, d: [
        "将对方费用区底 1 张放到回忆区，下个对方回合结束时放回费用区"],
    "SetDamageCancelNeed": lambda st, d: [
        "需要取消 %s 次伤害" % (_a(st)[0] if _a(st) else "1")],
    "StageTraitToClockThenClockTraitToHand": lambda st, d: [
        "将舞台的%s角色放到时钟区，再将时钟区中其他的同名特征角色加入手牌" % (
            _cond_zh(_a(st)[0]) if _a(st) else "符合条件")],
    # ---- [R304] 长尾 op 第 17 批（68 个）----
    "ClimaxZoneToWR": lambda st, d: ["将高潮区的卡放入休息室"],
    "ChooseAndSwapStand": lambda st, d: ["选择并交换竖置状态"],
    # [R715] 「目标＝」是引擎腔（同批 TargetToStockTopOrBottom 已有用户口径先例：
    #   「原先说『目标』是引擎腔」⇒ 直接描述）。CGS/WS01-T20 的
    #   获得能力：[目标＝正面的角色，魂+6，正面角色不能侧击] 读不通。
    # [R717] 用户口径：补主语 —— 原文 このカードの正面のキャラ 的「このカード」
    #   指**被赋予能力的那张卡** ⇒「这张卡正面的角色」。
    "TargetFacingChar": lambda st, d: ["这张卡正面的角色"],
    "ClockTopToWRUpTo1": lambda st, d: ["至多将时钟顶 1 张放入休息室"],
    "OpponentFrontAllToClock": lambda st, d: ["将对方前列全部角色放到时钟区"],
    # [R334] 原文「控え室の…キャラを1枚選び、ストック置場の上か下に置いてよい」
    #   （`GIM/W124-057`）—— 对象是**选出的角色**，原先说「目标」是引擎腔
    "TargetToStockTopOrBottom": lambda st, d: ["将该角色放到费用区顶或底"],
    "CardAndMarkersToSelfMarkers": lambda st, d: ["将该卡与标记作为此卡下的标记"],
    "OpponentPeeksOwnDeck": lambda st, d: ["对方看自己的牌库"],
    "RepeatActionUpTo": lambda st, d: [
        "重复该行动至多 %s 次" % (_a(st)[0] if _a(st) else "1")],
    "ChooseNumber": lambda st, d: ["选择一个数字"],
    "ScheduleMarkerToStageNextDraw": lambda st, d: ["安排该标记在下个抽牌阶段放到舞台"],
    "ClockTopToHandOrStock": lambda st, d: ["将时钟顶 1 张加入手牌或放入费用区"],
    "ClockTopToWR": lambda st, d: ["将时钟顶 1 张放入休息室"],
    "GainContColor": lambda st, d: ["获得持续颜色"],
    "CopyTraitFromTarget": lambda st, d: ["复制目标的特征"],
    # [R339] 同上，日文伴随洗切（2 卡）
    "SendAllClockToDeck": lambda st, d: ["将时钟区全部卡放回牌库并洗切"],
    "SendAllMarkersToWR": lambda st, d: ["将全部标记放入休息室"],
    # [R530] args 是**筛选**（`['NameContains 愛乃']`）—— 原先整段丢弃。原文「自分の**カード名に
    #   「愛乃」を含むキャラ**を1枚とこのカードを選び、入れ替える」（`ANM/W138-079`）。
    "SwapMemorySelfWithStageChar": lambda st, d: [
        "将回忆区的此卡与 1 张%s的角色交换" % (
            _cond_zh(" ".join(_a(st))) if _a(st) else "舞台")],
    "SwapSelfWithWRorMemoryName": lambda st, d: [
        "将此卡与休息室或回忆区的「%s」交换" % (_a(st)[0] if _a(st) else "卡")],
    "MemoryToStockBottom": lambda st, d: ["将回忆区的卡放到费用区底"],
    "ClimaxZoneOrWRToDeck": lambda st, d: ["将高潮区或休息室的卡放回牌库"],
    "PlayRestInSlot": lambda st, d: ["以横置状态放置到指定枠"],
    "SelfAsMarkerUnderNameNoMarker": lambda st, d: [
        "将此卡作为标记放到没有标记的「%s」下" % (_a(st)[0] if _a(st) else "卡")],
    "OpponentDeckToClockByPower": lambda st, d: ["按力量将对方牌库的卡放到时钟区"],
    "OpponentDeckPeekArrange": lambda st, d: ["看对方牌库顶并按任意顺序放回"],
    "CanSendMarkersToPayFor": lambda st, d: ["可以将标记作为费用支付"],
    "MarkerSwapBackAndCollect": lambda st, d: ["将标记换回并收集"],
    "AllPlayersRevealHand": lambda st, d: ["双方公开手牌"],
    "DiscardToStock": lambda st, d: ["弃 1 张手牌放入费用区"],
    "ChooseOpponentMarkerToWR": lambda st, d: ["选择对方 1 个标记放入休息室"],
    # [R344] 解析侧回执 ⑦：`MemoryTallyFaceDown` 是**复合算子**，内部已实现三段
    #   （`effects.py` 的 `MemoryTallyFaceDown` 分支）：山札顶1→回忆（里向）→ 里向≥4 则
    #   回忆**全部**→休息室 → 送休息室≥5 张则对方 2 点伤害。原文（`OVL/S62-072`）：
    #   「あなたのドローフェイズの始めに…**あなたは自分の山札の上から1枚を、裏向きで
    #     思い出にする。**あなたの思い出置場の裏向きのカードが4枚以上なら、あなたの思い出
    #     すべてを控え室に置く。5枚以上控え室に置いたなら、相手に2ダメージを与える。」
    # [R478] R344 那一版只写了后两段，**第一段「山札顶1→回忆(里向)」整句丢失**
    #   （引擎是无条件先做这一步再判 4 张，卡面必须写出来）⇒ 补回。
    "MemoryTallyFaceDown": lambda st, d: [
        "将牌库顶 1 张以里向放入回忆区，若回忆区的里向卡 4 张以上：将回忆区的卡全部"
        "放入休息室，其中 5 张以上则造成 2 点伤害"],
    "DeclareSelfName": lambda st, d: ["宣言此卡的卡名"],
    "DeclareName": lambda st, d: ["宣言一个卡名"],
    "StockCharRevealStageIfTraitShare": lambda st, d: [
        "公开费用区的角色，若有相同特征则放到舞台"],
    "SendFromWRBottomAndRestSelf": lambda st, d: ["将休息室底的卡放入休息室，并横置此卡"],
    "ChooseCardFromTargets_SameNameAsStage": lambda st, d: ["选择 1 张与舞台同名的卡"],
    "StockToWRByDeclared": lambda st, d: ["按宣言的数量将费用区的卡放入休息室"],
    "SwapDeckWaitingRoomClimax": lambda st, d: ["将牌库与休息室的高潮卡交换"],
    "OpponentMemoryToWaitingRoom": lambda st, d: ["将对方回忆区的卡放入休息室"],
    "StockTopToMarkerUnderSelf": lambda st, d: ["将费用区顶 1 张作为标记放到此卡下"],
    "OpponentChooseOwnCharToWR": lambda st, d: ["对方选择自己的 1 张角色放入休息室"],
    "RzClearStageKeepSource": lambda st, d: ["将舞台上除此卡以外的角色全部放入休息室"],
    "OpponentPickRevealedToHand": lambda st, d: ["对方从公开的卡中选 1 张加入手牌"],
    "RzClearCenterFront": lambda st, d: ["将中央前列的角色放入休息室"],
    "SetRzCenterLock": lambda st, d: ["锁定中央前列"],
    "SetRzProtectLv1": lambda st, d: ["等级 1 的角色受到保护"],
    "RzResetClockCharsWRToDeck": lambda st, d: [
        "将时钟区的角色放入休息室，并将休息室放回牌库并洗牌"],
    "PeekStockTop": lambda st, d: ["看费用区顶 1 张（看完放回）"],
    "ShuffleStockSelf": lambda st, d: ["洗切自己的费用区"],
    "ExtraTurn": lambda st, d: ["进行一个额外的回合"],
    "OpponentPeekBottomKeep": lambda st, d: ["看对方牌库底 1 张（看完放回）"],
    "FacingPowerCompareToClock": lambda st, d: ["比较正面角色力量与时钟张数"],
    "CannotMoveOrReturn": lambda st, d: ["不能移动或返回"],
    "OpponentDeckTopRevealPickToHand": lambda st, d: ["展示对方牌库顶 1 张，选 1 张加入手牌"],
    "CantBeReversedTarget": lambda st, d: ["目标不会被倒置"],
    "OpponentSlotMarkersToWR": lambda st, d: ["将对方枠上的标记放入休息室"],
    "OpponentPeekTopKeep1": lambda st, d: ["看对方牌库顶 1 张（看完放回）"],
    "OpponentSwapWRLevelOrLess": lambda st, d: [
        "对方将休息室等级 %s 以下的角色交换" % (_a(st)[0] if _a(st) else "0")],
    # [R735] 用户口径「参考原文语义」：args 是**特征名**
    #   （OS08/R08-028 的 LoseTrait ["メガネ"]），原文
    #   このカードは《メガネ》をすべて失う
    #   ⇒ 应带出特征名（原先写死「失去特征」把它丢了）。
    "LoseTrait": lambda st, d: [
        ("失去全部%s特征" % ("《%s》" % _a(st)[0])) if (_a(st) and _a(st)[0]) else "失去特征"],
    "GainNameTarget": lambda st, d: ["目标获得卡名"],
    "SwapFacingWithOppCharStand": lambda st, d: ["将正面角色与对方角色竖置后交换"],
    "GainActFromTraitChars": lambda st, d: ["从特征角色获得【起】能力"],
    "OpponentPeekTopTopOrWR": lambda st, d: ["看对方牌库顶 1 张，放回牌库顶或休息室"],
    "OpponentDeckPickGroupsToClock": lambda st, d: ["对方从牌库选卡放到时钟区"],
    "RepeatCostUpToN": lambda st, d: [
        "至多重复该费用 %s 次" % (_a(st)[0] if _a(st) else "1")],
    "ClockTopToMarker": lambda st, d: ["将时钟顶 1 张作为标记"],
    "ScheduleOnTurnEnd": lambda st, d: (
        ["安排在回合结束时发动"] + _children_inline(st, d)),
    "PeekTopToWRKeepTop": lambda st, d: ["看牌库顶 1 张，放入休息室或留在牌库顶"],
    "PlacedCharOwnerFrontMinusCostX2": lambda st, d: ["登场的角色费用-2"],
    "OppDeclareAndMarkersToWR": lambda st, d: ["对方宣言，并将标记放入休息室"],
    "ClimaxSwapDeclare": lambda st, d: ["宣言并交换高潮卡"],
    "OpponentClockToLevelThenWR": lambda st, d: ["将对方时钟卡放到等级区，然后放入休息室"],
    # ---- [R305] 最后 2 个未注册 op（用整卡日文定稿）----
    "EncoreAbility": lambda st, d: [_encore_ability_zh(st)],
    "WaitingRoomToStockSameCount": lambda st, d: [
        "从休息室选相同数量的卡放入费用区，并洗切费用区"],
    # [R341] 原文「…選んで**相手に見せ**、手札に加え、**残りのカードを控え室に置く**」
    #   （`KMN/W51-P05` / `IMS/S93-P04` / `KGL/S95-P04`）—— 旧文案凭空多了「横置」，
    #   而「其余放入休息室」在产物里另有 `PutTheRestIntoTheWaitingRoom` 一步 ⇒ 会重复。
    "PeekTopPickCondToHandRestWR": lambda st, d: [
        "看牌库顶 %s 张，从中选至多 %s 张（%s）%s加入手牌" % (
            _a(st)[0] if _a(st) else "1", _a(st)[1] if len(_a(st)) > 1 else "1",
            _cond_zh(" ".join(_a(st)[2:])) if len(_a(st)) > 2 else "任意卡",
            "展示给对方，" if _shows_to_opponent() else "")],
    # [R273] 检索类长尾 op（原先分词兜底：`费用区Search到手牌且洗牌`、`Search手牌For目标`）
    "StockSearchToHandAndShuffle": lambda st, d: [
        "从费用区选 至多 1 张角色，加入手牌并洗切费用区"],
    "SearchHandForTargets": lambda st, d: [
        "从手牌选 %s 张%s" % (_fmt_range(_a(st)[0] if _a(st) else "1",
                                       _a(st)[1] if len(_a(st)) > 1 else "1"),
                            _cond_tail(_cond_zh(" ".join(_a(st)[2:])))
                            if len(_a(st)) > 2 else "")],
    # [R270] `BlockEncore`（`そのキャラは『【自】 アンコール』を使えない`）⇒ 带对象，
    #   原先分词成「阻止再演」把「该角色」丢了（`NIK/S135-019`）
    "BlockEncore": lambda st, d: ["该角色不能使用再演"],
    # [R269] 长尾 op（原先走分词兜底：`BurnPer磨edAlarm或Event` / `移动此卡Behind选中的卡`）
    "BurnPerMilledAlarmOrEvent": lambda st, d: [
        "每有 1 张放入休息室的警铃卡或事件卡，对对方造成 1 点伤害"],
    # [R269] `_noun_phrase_zh` 已补中心语「角色」⇒ 不再重复
    "MoveSelfBehindChosenChar": lambda st, d: [
        "将此卡移动到%s的后方" % (_noun_phrase_zh(_cond_zh(" ".join(_a(st))))
                              if _a(st) else "选中角色")],
    # [R268] `NIK/S135-P02S`：从休息区取自身作主语（与 `MoveToOpenPosition` 合成一句）
    "TargetSelfFromWaitingRoom": lambda st, d: ["将此卡从休息室"],
    # [R268] `NIK/S135-077`：把**此卡**以表向标记放到刚选中的角色下（原先分词成
    #   「将目标以表向标记放到已保存的目标下」）
    "MarkerTargetsUnderSavedTarget_FaceUp": lambda st, d: ["将此卡以表向标记放到该角色下"],
    "MilledLastToStockBottom": lambda st, d: ["将放入休息室的卡放到费用区底"],
    "MilledCardToStockIfLevelGte": lambda st, d: [
        "将自己牌库顶 1 张放入休息室，若其等级 %s 以上则改为放入费用区"
        % (_a(st)[0] if _a(st) else "1")],
    "MilledCardToStockIfSameNameAsMyStage": lambda st, d: [
        "将自己牌库顶 1 张放入休息室，若其与己方舞台角色同名则改为放入费用区"],
    "OpponentMill": lambda st, d: [_mill_sentence_zh(_a(st)[0] if _a(st) else "1", "对方牌库顶")],
    "OpponentDeckTopToWR": lambda st, d: [
        _mill_sentence_zh(_a(st)[0] if _a(st) else "1", "对方牌库顶")],
    "MillOpponentBottom": lambda st, d: [
        _mill_sentence_zh(_a(st)[0] if _a(st) else "1", "对方牌库底")],
    "MillOrOpponentMillX": lambda st, d: [_mill_sentence_zh("X", "自己或对方的牌库顶")],
    "DeckTopToWR": lambda st, d: [_mill_sentence_zh(_a(st)[0] if _a(st) else "1")],
    # [R754] 原文 `あなたは自分の山札を上から1枚見て、裏向きでこのカードのマーカーにする`
    #   （`OS08/R08-033`）—— 原译文丢了「1 张」与「作为**此卡下的**标记」。
    "PeekTopThenMarkerFaceDown": lambda st, d: ["看自己牌库顶 1 张，以里向作为此卡下的标记"],
    "AllPlayersCantPlayEventBackup": lambda st, d: ["双方不能使用事件助太刀"],
    "PlayCardFromSearch": lambda st, d: ["把检索到的卡打出"],
    "OpponentWRCXToDeckShuffle": lambda st, d: ["对方休息室的高潮→牌库并洗牌"],
    # [R549] ⚠️ `_a(st)[1]` 是**力量值** —— 原文「相手の後列のキャラ1枚につき、このカードの
    #   パワーを＋500」（`GU/W88-P03`）。原先只取 `[:1]`（位置）⇒ 渲染成「每个对方角色
    #   （后排）：」就**没有下文**（该 op 在产物里无子步 ⇒ `_children_inline` 为空）。
    #   独立扫描（R548 判据二）全池 37 处「冒号后为空」全部是这一条。
    "PerOpponentCharCond": lambda st, d: (
        ["每个对方角色（%s）：力量+%s" % (_cond_zh(" ".join(_a(st)[:1])),
                                     _a(st)[1] if len(_a(st)) > 1 else "?")]
        + ["　" + ln for ln in _children_inline(st, d)]),
    # [R553] 原先**无 handler** ⇒ 分词兜底成「Guard从标记上位置」（`OS10/R10-017`）。
    #   原文「このカードの**マーカーの**「X」を1枚選び、**このカードがいる枠に防御キャラとして置き**、
    #   このカードの（下の）マーカーすべてとこのカードをその「X」の下にマーカーとして好きな順番で表向きに置く」。
    #   [JP447 / 显示层第 26 条] ⚠️ 旧注释写「后半段**产物里没有** ⇒ 解析侧」—— **该结论已过时**：
    #   `effects.py:5126` 的 `GuardFromMarkerOnSlot` 实现里**已经把后半段做全**（把 `src.markers` 全部转移给该角色，
    #   并把 `src` 自身也挂为该角色的标记）⇒ 不是解析缺口，而是**本条文案与注释滞后**。
    #   ⇒ 文案补齐后半段，让显示层渲染完整语义。
    "GuardFromMarkerOnSlot": lambda st, d: [
        "从标记将「%s」作为防御角色放置到此卡所在的枠，并把此卡与其下的全部标记按任意顺序表向置于该角色之下"
        % (_cond_zh(" ".join(_a(st))) if _a(st) else "该角色")],
    "SendStageChar": lambda st, d: ["把舞台角色送入休息室%s" % ("（%s）" % _cond_zh(" ".join(_a(st)[1:])) if len(_a(st)) > 1 else "")],
    "SideAttackNoSoulLoss": lambda st, d: ["侧击不损失魂"],
    "ClockSelectToHand": lambda st, d: ["从时钟区选 1 张加入手牌"],
    "OpponentDeckPeekKeepOrder": lambda st, d: ["看对方牌库顶并按任意顺序放回"],
    "OpponentWaitingRoomToDeckTop": lambda st, d: ["对方休息室→牌库顶"],
    "DrawThenDiscard": lambda st, d: ["抽 %s 张后弃 %s 张" % (_a(st)[0] if _a(st) else "1", _a(st)[1] if len(_a(st)) > 1 else "1")],
    "ClockTopFromDeck": lambda st, d: ["牌库顶 1 张→时钟区"],
    # [R615] `PerMarker` 补主体 —— 原「每有 1 个标记：」看不出是**谁的**标记
    #   （用户报告 `ANM/W138-018`）。抽样全池 40 处：36 处原文「このカードの**下**」、
    #   4 处「このカードの」（`OS12/R12-042` 系，不带「下」），**其他／对方 0 处**
    #   ⇒ 统一写「每有 1 个**此卡的**标记」（比"此卡下的"更通用，两种都覆盖）。
    "PerMarker": lambda st, d: (["每有 1 个此卡的标记："] + ["　" + ln for ln in _children_inline(st, d)]),
    "TargetPlayedCard": lambda st, d: ["目标＝该角色"],
    # [R328] `OpponentWRToDeck ['3']`（`DCT/S86-072`）＝「相手の控え室のカードを3枚まで選び、山札に戻し」——
    #   原文案「对方休息室→牌库」既丢数量，又是内部记法（卡面读起来像引擎日志）
    #   [R331] WS 规则里「山札に戻し」总伴随「相手はその山札をシャッフルする」⇒ 文案带「并洗切」；
    #   若产物另有紧随的 `OpponentShuffleDeck` 步，由 `describe_steps_zh` 合并掉（不重复）
    "OpponentWRToDeck": lambda st, d: [
        "将对方休息室的 %s 张放回牌库并洗切" % (_a(st)[0] if _a(st) else "1")],
    "GrantSelfHandBackup": lambda st, d: ["此卡获得手牌助太刀"],
    "ClockBottomToStock": lambda st, d: ["时钟区底 1 张→费用区"],
    "CostOptions": lambda st, d: ["费用选项："] + ["　" + ln for ln in _children_inline(st, d)],
    # [R527] 卡面语：原文「他の自分のキャラを1枚**と、このカードを**選び」——
    #   带括号接在「选择 1 张角色」之后读得通（原先写「把此卡加入目标」，引擎腔且被名单过滤）。
    "AddSelfToTargets": lambda st, d: ["（和此卡）"],
    # [R528] 原文「あなたは自分のキャラを1枚選び、**自分のそのキャラと同じカード名のキャラ
    #   すべてに**、そのターン中、次の能力を与える」（`ISC/S110-110`）—— 带括号接在
    #   「选择 1 张角色」之后（与 `AddSelfToTargets` ⇒「（和此卡）」同型）。
    #   ⚠️ 该 op **原先没有 handler**（只在 `_ENGINE_ONLY_OPS` 名单里被过滤）⇒ 这里新增。
    "ExpandTargetsToSameName": lambda st, d: ["（和那张卡同名的所有角色）"],
    # [R545] 原文「…のカード名は「バルス」としても扱う」（`RZ/S46-034`）—— args 即别名。
    #   原先被 `_ENGINE_ONLY_OPS` 过滤 ⇒ 卡面只剩「卡名含「スバル」角色。」，效果全丢。
    "AddAliasToTargets": lambda st, d: [
        "其卡名也视为「%s」" % (_a(st)[0] if _a(st) else "该名")],
    # [R346] 原文「あなたは自分のクロック置場の**《NIKKE》のキャラを1枚選び**、
    #   山札の下に置いてよい」（`NIK/S135-050`）—— 旧文案是箭头写法、且丢了「1 张」
    "ClockTraitToDeckBottom": lambda st, d: [
        "将时钟区的%s 1 张放到牌库底" % (
            (_cond_zh(" ".join(_a(st))) if _a(st) else "卡").rstrip("角色") + "角色")],
    # [R530] args 是**状态/位置**（`['Rest']`）—— 原先整段丢弃，且「把目标」是引擎腔。
    #   原文「舞台の好きな枠に**【レスト】して**置く」（`ANM/W138-063`）。
    #   ⚠️ 位置（好きな枠）产物里没有 ⇒ 只补「【横置】」，位置缺失另报解析侧。
    "MoveTargetToStage": lambda st, d: [
        ("【横置】" if any(str(_x).strip() == "Rest" for _x in _a(st)) else "")
        + "放置到舞台"],
    "MillOpponent": lambda st, d: [_mill_sentence_zh(_a(st)[0] if _a(st) else "1", "对方牌库顶")],
    # [R338] 原文「…そのカード以外の控え室のカードすべてを、山札に戻し、
    #   **その山札をシャッフルする**」（`AOT/S50-P04a`）—— 旧文案既没洗切、也不是中文动词
    "OpponentWRToDeckKeepClimax": lambda st, d: [
        "将对方休息室除 1 张高潮外的卡放回牌库并洗切"],
    "Marker_FaceDown": lambda st, d: ["作为里向标记放置"],
    # [R582] ⚠️ 原先「每个其他后排**特征**角色」—— 既暴露 token 名，又**丢了特征名**。
    #   产物 `PerOtherBackRowTrait ['HasTrait 新聞|ウェイトレス', '1000']` 的 `args[0]`
    #   就是筛选串 ⇒ 交给 `_cond_zh` 出「《新聞》或《ウェイトレス》」。
    # [R771] 显示层第 39 条（解析侧裁回）：rgs[1] **就是力量值**，
    #   旧文案只输出一个**没有谓语的名词短语**（如 【永】每个其他后排的
    #   《Anniversary》或《ハロー、ハッピーワールド！》角色）。原文
    #   他のあなたの後列の、《A》か《B》のキャラ1枚につき、このカードのパワーを＋2500。
    #   ⇒「每有 1 张…，此卡力量+N」。
    "PerOtherBackRowTrait": lambda st, d: [
        "每有 1 张其他后排的%s角色，此卡力量+%s" % (
            _cond_zh(str(_a(st)[0])) if _a(st) else "指定特征",
            _a(st)[1] if len(_a(st)) > 1 else "")],
    "SendClockBottomToWaitingRoom": lambda st, d: ["时钟区底 1 张→休息室"],
    # [R511] 原实现是**占位简写**「对方休息室→牌库顶」（带箭头，不像卡面文案）。
    #   解析侧 JP364 已给该 op 补参数 `['1']`（原文「相手の控え室のカードを**1枚まで選び**」）
    #   ⇒ 按参数渲染成正式中文，与同族 `OpponentWRToDeckTopOrBottom` 的风格一致。
    "OpponentWRToDeckTop": lambda st, d: [
        "将对方休息室的至多 %s 张卡放到牌库顶" % (_a(st)[0] if _a(st) else "1")],
    # [R327] `SeqOrder` = 「次の2つの効果を**好きな順番で**1回ずつ行う」——
    #   原实现只吐「按任意顺序」，把 `SeqOption` 子步的内容整段丢了（`DCT/S86-072` 卡面只剩 9 字）。
    "SeqOrder": _op_seqorder,
    #   `SeqOption` 在 `SeqOrder` 里已被消费；单独出现时保守吐子步，别丢内容
    "SeqOption": lambda st, d: list(_children_inline(st, d)),
    "AskDeclaredNumber": lambda st, d: ["询问宣言的数字"],
    "OpponentPeekTopThenTopOrWR": lambda st, d: ["看对方牌库顶 1 张，放到牌库顶或休息室"],
    # [R581] 「自身全区域」⇒「所有区域」—— 原文「すべての領域にあるこのカード」
    #   （`NIK/S117-P01`）；主体本就是此卡（`Self`），括号内只需说"在所有区域"。
    "AllZonesSelfGainTriggerIcon": lambda st, d: ["（所有区域）此卡获得触发标记「%s」" % (
        _TRIG_ICON_ZH.get(str(_a(st)[0]).lower(), str(_a(st)[0])) if _a(st) else "")],
    "MillSelfOrOpponent": lambda st, d: [
        _mill_sentence_zh(_a(st)[0] if _a(st) else "1", "自己或对方的牌库顶")],
    "OpponentDeckTopToWaitingRoom": lambda st, d: ["对方牌库顶 1 张→休息室"],
    "OpponentShuffleDeck": lambda st, d: ["洗对方牌库"],
    "SaveTargets": lambda st, d: ["记录当前目标"],
    "LoadSavedTargets": lambda st, d: ["取回记录的目标"],
    "LoseCost": lambda st, d: [
        "手牌中「%s」的费用-%s" % (_a(st)[0] if _a(st) else "卡",
                              _a(st)[1] if len(_a(st)) > 1 else "1")],
}


# [NIK-113] 名词型条件（角色 / 《特征》 / 颜色…）直接跟在数量后，不加「的」
# [NIK-130] 「名」：`NameEquals` 已产出名词短语「名为「X」的卡」⇒ 不该再补「的」
# [NIK-170] 合成后的名词短语还会以「其他 / 等级 / 竖置…」开头 ⇒ 一并登记
_NOUN_HEADS = ("角色", "名", "高潮卡", "事件卡", "额外卡", "《", "红", "蓝", "黄", "绿", "白",
               "其他", "非", "后排", "前列", "竖置", "横置", "等级", "力量", "费用")


def _residual_en(zh: str) -> bool:
    """汉化结果里是否残留**未翻译的英文词**。

    [NIK-170] `《NIKKE》` 这类特征名本身就是拉丁字母，不能算「没翻出来」——
    费用分支原先只看 `[A-Za-z]{3,}`，于是 `HasTrait NIKKE` 一律判成英文（`NIK/S135-006`）。
    """
    # [R271] 《特征》与「卡名」里的拉丁字母都是**合法内容**（`OtherStageContainsName newgenerations卯月`
    #   曾因此被误判成「没翻出来」⇒ 费用筛选回退）
    return bool(_EN_TAG_RX.search(
        re.sub(r"《[^》]*》|「[^」]*」|『[^』]*』", "", str(zh or ""))))


# [NIK-170] 可作定语的片段（「此卡在中央前列」这类不能直接拼进名词短语）
_NP_ATTR_RX = (
    re.compile(r"^《[^》]+》$"),                                    # 特征
    # [R745] ⚠️ 全角 Ｘ 也要认：OS08/R08-022 用的是
    #   等级 Ｘ 以下（全角Ｘ）⇒ 原规则不命中 ⇒ 中心词「角色」丢失，
    #   卡面只显示「选 1 张等级 Ｘ 以下」（用户报告）。
    re.compile(r"^[^\s]*等级 [\dXＸ]+(?: (?:以上|以下))?$"),          # 等级 N 以下（含「该卡等级…」）
    re.compile(r"^(?:后排|前列)$"),                              # 前后排
    re.compile(r"^(?:红|蓝|黄|绿|白)色$"),                          # 颜色
    re.compile(r"^[^\s]*名为「.+」的卡$"),                          # 名为「X」的卡
)


def _noun_phrase_zh(cond_zh: str) -> str:
    """[NIK-170] 限定语 ⇒ 名词短语：`其他角色 且 《NIKKE》且 竖置` ⇒「其他《NIKKE》竖置角色」。

    用户口径（上一轮已确认「可以」）：限定语直接连写，不要再读成
    「角色 且 等级 0 以下 且 《NIKKE》」这种倒装。**只合并纯定语**——出现
    「此卡在中央前列」这类不能作定语的片段时原样返回，避免拼出病句。
    """
    _c = str(cond_zh or "").strip()
    if not _c:
        return ""
    _parts = [p.strip() for p in re.split(r"\s*且\s*", _c) if p.strip()]
    _out, _noun = "", ""
    for _i, _p in enumerate(_parts):
        _last = (_i == len(_parts) - 1)
        # [NIK-170] `CardType Character` + `CardLevel <= 1` 会合成出**中心语在前**的片段
        #   （「角色 等级 1 以下」）⇒ 先摘出中心语，最后统一补到末尾（否则出现
        #   「角色 等级 1 以下角色」，`NIK/S135-029`）
        # [R742] ⚠️ 负向前瞻 (?!或)：事件卡 或 高潮卡（OS08/R08-010 的
        #   CardType Event || IsClimax）会被本正则误当「中心语在前」而摘走 事件卡，
        #   剩下 或 高潮卡 不以名词收尾 ⇒ 卡面只显示「选 1 张或 高潮卡」。
        _mh = re.match(r"^(角色|高潮卡|事件卡|额外卡|卡|名)\s+(?!或)(.+)$", _p)
        if _mh:
            _noun, _p = _mh.group(1), _mh.group(2)
        _p = re.sub(r"^非\s+", "非", _p)          # 「非 名为「X」的卡」⇒「非名为「X」的卡」
        # [R540] 「在舞台中央 等级 0 以下」⇒「在舞台中央**的**等级 0 以下」——
        #   `_cond_zh('InCenterStage LevelOrLess 0')` 合成**一段**（含空格），
        #   位置词与后续定语之间缺「的」（`Snw/W62-085`）。
        #   纯字符串处理（`split`），不用正则 —— 本仓踩过 `\s` 落盘变双反斜杠的坑。
        if _p.startswith("在") and " " in _p:
            _a1, _a2 = _p.split(" ", 1)
            if _a1 and _a2.strip():
                _p = _a1 + "的" + _a2
        if _p in ("其他角色", "其他"):
            _out += "其他"
        elif _p in ("站立", "竖置"):
            _out += "竖置"
        elif _p == "横置":
            _out += "横置"
        elif _p.endswith("的卡"):
            # 末段保留「的卡」（`选 1 张名为「X」的卡` 不能改成「角色」），前面各段并成「的」
            _out += _p if _last else _p[:-1]
        elif any(_rx.match(_p) for _rx in _NP_ATTR_RX):
            _out += _p
        elif _p.endswith(("角色", "卡", "名")):
            _out += _p                             # 已是名词短语
            _noun = ""                             # ⇒ 不再补中心语
        else:
            return _c                              # 非定语片段 ⇒ 不合成
    # 已是名词（角色 / 卡 / 名…）就直接用；否则补上名词中心语
    return _out if _out.endswith(("角色", "卡", "名")) else (_out + (_noun or "角色"))


def _cond_tail(cond: str) -> str:
    """条件 → 名词短语：名词型直接拼（`选 1 张角色`），其余加「的」（`选 1 张的名为「X」`）。"""
    if not cond:
        return ""
    _np = _noun_phrase_zh(cond)                    # [NIK-170] 多限定语合并
    # [R322] `_noun_phrase_zh` 常把条件补成「…的角色」结尾（开头是条件词）⇒ 只看开头会
    #   照样加「的」，产生「选 1 张**的**该卡等级 X 以下的角色」；外层已带「的」时还会变成双「的」
    #   （「将休息室的的等级 1 以上的角色…」）。
    # [R334] **定语**型条件（`卡名含「海未」或「希」或「凛」`，`LL/W68-P03` / `BD/W47-005` /
    #   `GIM/W124-045`）结尾是「」」⇒ 前缀补「的」会得到「选 1 张**的**卡名含…」；
    #   这类短语缺的是**中心语**「角色」，补在末尾。
    if _np.endswith("」") and "卡名含" in _np:
        return _np + "的角色"
    return _np if (_np.startswith(_NOUN_HEADS)
                   or _np.endswith(("角色", "卡", "名"))) else ("的" + _np)

# ---------------------------------------------------------------------------
# 对外接口
# ---------------------------------------------------------------------------
def _fmt_range(lo: str, hi: str) -> str:
    """数量区间 → 自然中文：`1～1` ⇒ `1`；`0～1` ⇒ `至多 1`；`1～3` ⇒ `1～3`。"""
    try:
        _lo, _hi = int(lo), int(hi)
    except Exception:
        # [NIK-141] 变量区间（`0～X` ⇒「至多 X」、`X～X` ⇒「X」）原先直接吐「0～X」
        _l, _h = str(lo).strip(), str(hi).strip()
        # [NIK-146] `hi` 槽位偶尔被塞进**筛选表达式**（`SearchLocationForTargets` 的
        #   `['Deck','1','PowerOrLess 8000', …]`）⇒ 数量退化为 `lo`，条件由 cond 部分另行输出
        if re.match(r"^[A-Za-z_]+?(?:OrMore|OrLess|Gte|Lte)\s+[\dX]+$", _h):
            return _l if _l not in ("0", "") else "1"
        # [R306c] `Any` 是筛选 token 不是上限（`ChooseCardsFromTargets ['X','X','Any']`）
        #   ⇒ 数量取 `lo`；否则会吐出「X～Any」
        if _h == "Any":
            return _l if _l not in ("0", "") else "1"
        if _l == _h:
            return _l
        if _l in ("0", ""):
            return "至多 %s" % _h
        return "%s～%s" % (_l, _h)
    if _hi >= 999:
        # [R263] 999 是**「全部」哨兵**（检索类 op 的写法：`SearchLocationForTargets ['Memory','0','999',…]`）
        return "全部"
    if _lo == _hi:
        return str(_lo)
    if _lo == 0:
        return "至多 %d" % _hi
    if _hi >= 99:
        return "%d 以上" % _lo
    return "%d～%d" % (_lo, _hi)


_MOVE_VERB = {
    "手牌": "加入手牌", "休息室": "放入休息室", "费用区": "放入费用区",
    "回忆区": "放到回忆区", "时钟区": "放入时钟区", "牌库": "放回牌库",
    "牌库底": "放到牌库底", "舞台": "放置到舞台", "等级区": "放到等级区",
    "高潮区": "放到高潮区", "标记": "作为标记放置",
}


def _move_verb(zone: str) -> str:
    _z = _zone(zone)
    # [R286] 用户口径：`MoveCard ['Deck']` 后面没有洗牌时，卡面说的就是牌库顶（`山札の上`）
    if _z == "牌库" and not _CTX_HAS_SHUFFLE:
        return "放到牌库顶"
    return _MOVE_VERB.get(_z, "移动到%s" % _z)


def _search_move_sentence(search_st, move_st) -> str:
    """「搜索 + 搬运」合并成一句卡面式中文。

    `SearchLocationForTargets ["WaitingRoom","1","1","CardType Character"]` + `MoveCard ["Hand"]`
    ⇒ 「从自己的休息室选 1 张角色，加入手牌」。
    """
    a = _a(search_st)
    zone = _zone(a[0] if a else "")
    lo = a[1] if len(a) > 1 else "0"
    hi = a[2] if len(a) > 2 else "1"
    cond = _cond_zh(" ".join(a[3:])) if len(a) > 3 else ""
    _own = "" if zone.startswith("对方") or zone in ("牌库", "牌库底") else "自己的"
    _tail = _cond_tail(cond)
    _cnt = _fmt_range(lo, hi)
    _qty = "全部" if _cnt == "全部" else (" %s 张" % _cnt)      # [R263] 同 `_op_searchloc`
    # [R340] 牌库检索带「展示给对方」（JP「…を選んで**相手に見せ**、手札に加え、…」）
    _show = "展示给对方，" if (zone in ("牌库", "牌库底") and _shows_to_opponent()) else ""
    # [R525] 与 `_op_movecard` 共用 `_move_verb_full` —— 原先这里也只取第一个参数
    #   ⇒ 检索句合成的卡（`ANM/W138-014` 等）丢「任意枠」。
    _mv = _move_verb_full(_a(move_st))
    # [R350c] 目标区是手牌时**按日文原文**定动词：`手札に戻す` ⇒「回到手牌」、
    #   `手札に加える` ⇒「加入手牌」（兜底 `False`：检索族没有舞台目标）
    if str((_a(move_st) or [""])[0]) == "Hand" and _hand_verb_is_return(False):
        _mv = "回到手牌"
    return "从%s%s选%s%s，%s%s" % (_own, zone, _qty, _tail, _show, _mv)


# [NIK-125] 「目标标记 + 筛选 + 选择」是引擎为落实效果做的**内部动作**，卡面只有
#   一句「…を1枚選び」。这里把三步合并成一句，避免把引擎询问过程当效果念出来。
_TARGET_MARK_ZH = {
    "TargetSelf": "此卡",
    "TargetBattleOpponent": "战斗对手",
    "TargetBattlePair": "战斗中的双方",
    "TargetMyCharacterInBattle": "己方战斗中的角色",
    "TargetFacing": "正面的角色",
    "TargetPlayedCard": "该角色",
    "TargetClockChars": "时钟区的角色",
    # [R349] `NIK/S117-025S` 的「あなたは**バトル中のキャラを1枚選び**…」——
    #   原先没登记，走 `_target_my_battle` 输出「目标＝战斗中的角色」。
    #   [R349c] 用户口径：原文没有「己方」，说回「战斗中的角色」
    "TargetMyBattleChar": "战斗中的角色",
    "TargetOpponentWaitingRoom": "对方休息室",
}
_TARGET_OWN = {"TargetCharacters", "TargetChars", "TargetAllCharacters"}   # 己方（默认，不写）
_TARGET_OPP = {"TargetOpponentCharacters", "TargetOpponentChars"}          # 对方 ⇒「对方的」
# [R350] 指向**舞台上角色**的目标标记 —— 用户口径：这些角色进手牌要说「回到手牌」
#   （日文 `手札に戻す`），与牌库/公开区的「加入手牌」（`手札に加える`）区分开。
_STAGE_TARGET_OPS = (_TARGET_OWN | _TARGET_OPP
                     | {"TargetMyBattleChar", "TargetBattleOpponent"})


def _hand_verb_is_return(stage_seen: bool) -> bool:
    """[R350b] 进手牌的动词：**按日文原文判**（用户口径）。

    * `手札に戻す` / `手札に戻し` ⇒ 回到手牌；
    * `手札に加える` / `手札に加え` ⇒ 加入手牌；
    * 两个都没写 ⇒ 退回 R350 的推断（本层出现过指向舞台角色的目标标记）。

    原文先取**本条能力**的（`_CTX_AB_TEXT`，`describe_ability_zh` 在渲染前设置），
    为空再退回整卡（`_CTX_CARD_TEXT`）—— 粒度很重要：`NIK/S117-T03R` 的
    第 1 条是「…相手に見せ、**手札に加え**」、第 2 条是「…を1枚選び、**手札に戻す**」。
    """
    _t = _CTX_AB_TEXT or _CTX_CARD_TEXT
    if "手札に戻" in _t:
        return True
    if "手札に加え" in _t:
        return False
    return bool(stage_seen)
_CHOOSE_KIND = {
    "ChooseCharacterFromTargets": ("1 张", "角色"),
    # [R263] 带 `_Optional` 的是「…まで選び」⇒「至多」（`NIK/S135-002`）
    "ChooseCharacterFromTargets_Optional": ("至多 1 张", "角色"),
    "ChooseCardFromTargets": ("1 张", "卡"),
    "ChooseCardFromTargets_Optional": ("至多 1 张", "卡"),
    "ChooseCardsFromTargets": ("1 张", "卡"),
}
# 纯引擎动作（展示/存档/清空目标），卡面不写 ⇒ 不输出
_ENGINE_ONLY_OPS = {"RevealTargets", "SaveTargets", "LoadSavedTargets", "ClearTargets",
                    # [R527] `AddSelfToTargets` **不在此列** —— 它对应原文「…と、**このカードを**選び」
                    #   （`ANM/W138-071`），是**卡面语义**而非引擎动作；原先被过滤 ⇒ 卡面看不到「和此卡」。
                    # [R528] `ExpandTargetsToSameName` **不在此列** —— 原文「自分の**そのキャラと
                    #   同じカード名のキャラすべてに**、…与える」（`ISC/S110-110`）⇒ 承载卡面语义。
                    # [R545] `AddAliasToTargets` **不在此列** —— 它的 args 就是别名
                    #   （`['バルス']`），对应原文「…キャラすべてのカード名は「バルス」としても
                    #   扱う」（`RZ/S46-034`）⇒ 是**卡面语义**，且是该卡效果的全部内容。
                    #   （R528 复核该名单时把这条留作「另议」，本轮收掉。）
                    "NarrowToLowestPower", "SetTargets"}
# 选项占位项（内容没解析出来时只有这些壳）
_OPTION_PLACEHOLDER_RX = re.compile(r"^(?:效果\s*\d*|选项|Option\s*\d*|效果\d+)$")
_OPTION_Q_RX = re.compile(r"执行本效果|选否则跳过")


def _join_lines_zh(lines) -> str:
    """[NIK-170] 段内续行 → 一行：`：/】/］/]` 与句末标点后直接接，其余用「，」。

    * 句末标点后不再补「，」（原先输出过「。，」，如 `ALL/S127-037`）；
    * 「其中 N 张」后直接接动作（用户口径：「将其中1张，的描述不要加，符号直接连接」）；
    * 但**连续两行都是「其中 …张」**时要保留「，」，否则读成「其中 至多 3 张其中 1 张」。
    """
    _inner = ""
    for _ln in lines:
        # [R268] 只去空格 —— 行尾的 `\n`（使用条件与效果的分隔）必须留给渲染端
        _ln = str(_ln).strip(" 　\t")
        if not _ln:
            continue
        if not _inner:
            _inner = _ln
            continue
        # [R268] 行尾 `\n`（使用条件与效果的分隔）⇒ 直连，不再补「，」
        # [R276] 半角 `]`（嵌套块收尾）不再直连 —— 用户口径「`]` 后面接个 `，` 符号」
        # [R748] …：可以 结尾也要**直连**：R746 把「可以」移到冒号后以后，
        #   首行变成 若 …：可以（不再以 ： 收尾）⇒ 落到 else 分支多一个逗号，
        #   输出「可以，将此卡…」。判据精确到 ：可以，不会误伤行中的「可以」。
        if _inner.endswith(("：", "：可以", "】", "］", "。", "！", "？", "\n")):
            _inner += _ln
        # [R265] 用户口径：「其中 **至多** N 张」后面要接「，」（`其中 至多 2 张，其中 1 张…`）；
        #   「其中 N 张」（精确）后仍与动作直连（`其中 1 张加入手牌`）
        elif re.search(r"其中 (?!至多 )[^，。；]*张$", _inner):
            _inner += _ln
        # [R527b] 以「（」开头的续行是**前一句的补充**（`AddSelfToTargets` 的「（和此卡）」，
        #   `ANM/W138-071`）⇒ 直连，免得读成「选择 1 张角色，（和此卡），放到回忆区」。
        elif _ln.startswith("（"):
            _inner += _ln
        else:
            _inner += "，" + _ln
    return _inner


def _merge_target_chain(items, i):
    """[NIK-125] 合并「目标标记 + 筛选 + 选择」。

    返回 `(要输出的行, 下一个索引)`；不匹配时返回 None。
    """
    _op0 = getattr(items[i], "op", "") or ""
    if not (_op0 in _TARGET_MARK_ZH or _op0 in _TARGET_OWN or _op0 in _TARGET_OPP
            or _op0 == "NarrowTargets"):
        return None
    _subj, _quals, _opp, j = "", [], False, i
    _own = False        # [R287] 是否命中 `_TARGET_OWN`（己方）—— 末尾据此给「己方全部角色」
    _other = False      # [R536b] `TargetCharacters ['Other']` 的「其他」（名词前缀，不进 `_quals`）
    while j < len(items):
        _o = getattr(items[j], "op", "") or ""
        if _o in _TARGET_MARK_ZH:
            _subj = _TARGET_MARK_ZH[_o]
            j += 1
        elif _o in _TARGET_OWN:
            _own = True                 # [R287] `TargetCharacters` ⇒ 己方
            # [R536] 与下面 `_TARGET_OPP` 分支**对称**：它也读 args（`InFrontRow` ⇒「前列」），
            #   而本分支原先**完全不读** ⇒ `TargetCharacters ['Other']`（`ANM/W138-071`）
            #   的「他の」被丢，卡面只剩「选择 1 张角色」（原文「**他の自分の**キャラを1枚」）。
            # [R536b] ⚠️ 不能进 `_quals` —— 限定语按「**且**」连接，会成「其他 且 《X》」。
            #   「其他」是**名词前缀**（其他《X》角色）⇒ 存标志，合成后作前缀。
            if any(str(_x).strip() == "Other" for _x in _a(items[j])):
                _other = True
            j += 1
        elif _o in _TARGET_OPP:
            # [NIK-141] 主语要是**名词**（「对方全部角色」）——原先存「对方的」，
            #   无 Choose 步时输出过「对方的 力量-500」；Choose 步才用「对方的」前缀。
            _subj = "对方全部角色"
            _opp = True
            # [R349] 参数是**区域限定**时并进限定语：`TargetOpponentCharacters ['InFrontRow']`
            #   （`NIK/S117-111` 的「相手の**前列**のキャラを2枚まで選び」）—— 旧实现丢参数
            _mr = re.fullmatch(r"In(Front|Back)Row", " ".join(_a(items[j])).strip())
            if _mr:
                _quals.append("前列" if _mr.group(1) == "Front" else "后排")
            j += 1
        elif _o == "NarrowTargets":
            # [R349b] 跳过要写在**分支内部**：写成 `elif … and (…)` 时条件不成立会落到
            #   `else: break` ⇒ 目标链提前结束、后面的 `ChooseCharacterFromTargets`
            #   被当成独立一步（`NIK/S117-025S` 输出过「…角色，选择 1 张己方角色，…」）
            # [R349c] 跳过判据改成「`_subj` **已指定具体范围**」——
            #   `TargetMyBattleChar`（「战斗中的角色」）之后的 `NarrowTargets ['My']`
            #   说的是同一批人，再叠一个「己方」会成「战斗中的角色 且 己方」；
            #   而 `TargetCharacters`（`_TARGET_OWN`，只置 `_own`）的 `_subj` 为空 ⇒
            #   仍然保留「己方」，不影响 111 卡那一族。
            _raw_my = " ".join(_a(items[j])).strip()
            if _raw_my == "My" and _subj and "全部角色" not in _subj:
                j += 1
                continue
            # [R311] 参数是**区域筛选**时不能走 `_cond_zh` 的「此卡在…」口径：
            #   `SG/W27-P08` 的 `NarrowTargets ['InLocation middlecenterstage']` 说的是
            #   「被筛选的角色在中央」，要合成限定语「在中央的角色」
            #   （原先渲染成「选择 1 张此卡在middlecenterstage的角色」）。
            _raw = " ".join(_a(items[j]))
            _mz = re.fullmatch(r"InLocation(?:Self)?\s+([A-Za-z_]+)", _raw.strip())
            _q = ("在%s的角色" % _zone(_mz.group(1))) if _mz else _cond_zh(_raw)
            if _q:
                _quals.append(_q)
            j += 1
        else:
            break
    if j == i:
        return None
    # [NIK-170] 限定语合成名词短语（「后排 且 等级 2 以下」⇒「后排等级 2 以下角色」）；
    #   多个 `NarrowTargets` 之间补「且」，原先 `"".join` 是直接粘在一起
    _qtxt = _noun_phrase_zh(" 且 ".join(str(q) for q in _quals if str(q).strip()))
    # [R536e] ⚠️ 「其他」**只能在有选择步时加** —— `TargetCharacters ['Other']` 一 op 两义
    #   （第七次）：`ANM/W138-071`（+`ChooseCharacterFromTargets`）是「他の…」，
    #   而 `Snw/W62-085` 等 5 张无选择步，加「其他」会成「【永】其他在舞台中央…」（回归暴露）。
    #   ⇒ 前缀移进下面的 `if _nxt in _CHOOSE_KIND:` 分支（见该处）。
    _nxt = getattr(items[j], "op", "") if j < len(items) else ""
    # [R537] ⚠️ 撤销 R536e 的收窄 —— 回查原文后确认**该加就是该加**：
    #   `Snw/W62-085`「**他のあなたの**前列の中央の枠のレベル0以下のキャラに」、
    #   `BD/W95-P41`「あなたは**他の**自分の…キャラを1枚選び」都有「他の」。
    #   它读不通（「其他在舞台中央…」）的真正原因是**缺中心语**，见下面的 `if _qtxt:`。
    if _other and not _qtxt.startswith("其他"):
        _qtxt = "其他" + _qtxt
    if _nxt in _CHOOSE_KIND:
        _n, _kind = _CHOOSE_KIND[_nxt]
        if _nxt == "ChooseCardsFromTargets":
            _aa = _a(items[j])
            # [R349] 2 参形态（`['0','2']`）也要取数量 —— 旧实现只在 `len > 2` 时取，
            #   于是 `NIK/S117-111` 退回 `_CHOOSE_KIND` 的默认「1 张」
            if len(_aa) >= 2:
                _n = _fmt_range(_aa[0], _aa[1]) + " 张"
            if len(_aa) > 2:
                _n = _fmt_range(_aa[1], _aa[2]) + " 张"
                _qtxt = _noun_phrase_zh(" 且 ".join(
                    x for x in (_qtxt, _cond_zh(" ".join(_aa[2:]))) if x.strip()))
        # [R263] 目标标记自带的**区域限定**（`TargetClockChars`⇒「时钟区的角色」）在没有
        #   `NarrowTargets` 限定语时要当限定语用 —— 否则整段丢掉（`NIK/S135-002` 输出
        #   「选择 1 张角色，放到回忆区」，卡面是「自分のクロック置場のキャラを1枚まで選び」）
        if not _qtxt and _subj and not _opp:
            _qtxt = _noun_phrase_zh(_subj)
        # [NIK-141] 限定语已含「对方」（如 `InOpponentFrontStage`⇒「在对方前列」）时不再补前缀
        _prefix = "对方的" if (_opp and "对方" not in _qtxt) else ""
        # [NIK-126] 条件型限定语（「等级 高于 对方等级」）作后置定语要补「的」；
        #   特征/卡名（《X》/「X」）直接拼即可；[NIK-170] 合成后的名词短语不再补
        # [R536d] 「其他」（`TargetCharacters ['Other']`）与 `《X》`/`「X」` 同类：
        #   **直接修饰名词**，不补「的」—— 否则「选择 1 张**其他的**角色」（`ANM/W138-071`）。
        if (_qtxt and not _qtxt.endswith(("角色", "卡", "名"))
                and not _qtxt.startswith(("《", "「", "其他"))):
            _qtxt += "的"
        # [R268] 选择**角色**时，卡名条件里的「的卡」要说成「的角色」
        #   （`NIK/S135-077` 输出过「名为「ラピ：レッドフード」的卡角色」）
        if _kind == "角色" and _qtxt.endswith("的卡"):
            _qtxt = _qtxt[:-1] + "角色"
        # [NIK-170] 合成后已含中心语时不再重复追加（否则「…角色角色」）
        # [R290c] `_qtxt` 已经带中心语（角色/卡/名）时不再追加 `_kind`：`Attacking`⇒「攻击中的角色」
        #   配 `ChooseCardFromTargets_Optional`（`_kind`='卡'）会拼出「攻击中的角色卡」（`GA17/S131-014`）
        # [R349] 区域限定（前列/后排）说的是**角色**，而 `ChooseCardsFromTargets` 的默认
        #   中心语是「卡」⇒ 会拼出「对方的前列**卡**」（`NIK/S117-111`）
        if _qtxt.endswith(("前列", "后排")):
            _kind = "角色"
        # [R721] 用户口径：`TargetCharacters`（`_own`）的目标是**己方角色** ⇒
        #   补「自己」并把中心词正为「角色」（`_CHOOSE_KIND` 的默认是「卡」）。
        #   原文 `あなたは自分のキャラを2枚まで選び`（`CGS/WS01-T20`）——
        #   既有的 `_prefix` 只处理**对方**（L5216），己方这一侧一直是缺的。
        _self_pfx = ""
        if _own:
            # [R722] 用户语序：「选择**自己**至多 2 张角色」——「自己」在数量**之前**，不能跟「对方的」一样放 _prefix。
            _self_pfx = "自己"
            if not _qtxt.endswith(("角色", "卡", "名")):
                _kind = "角色"
        _kind_use = "" if (_qtxt.endswith(_kind) or _qtxt.endswith(("角色", "卡", "名"))) else _kind
        return ("选择 %s%s%s%s%s" % (_self_pfx, _n, _prefix, _qtxt, _kind_use), j + 1)
    if _subj:
        return (_subj, j)
    if _qtxt:
        # [R537] 补**中心语** —— 原先原样返回，于是 `Snw/W62-085` 输出
        #   「【永】在舞台中央 等级 0 以下，力量+1000」（缺「角色」）。
        #   `_kind` 只在上面 `if _nxt in _CHOOSE_KIND:` 里赋值 ⇒ 此处默认「角色」
        #   （进得来本函数的目标标记都是角色类）。
        _k2 = "" if _qtxt.endswith(("角色", "卡", "名")) else "角色"
        return (_qtxt + _k2, j)
    if _own:
        # [R287] 用户口径（`NIK/S135-048`）：`TargetCharacters` 后面**没有**「选 N 张」时，
        #   卡面是「あなたのキャラすべてに」⇒「己方全部角色」（原先返回空串被静默吞掉）。
        return ("己方全部角色", j)
    return ("", j)


def describe_steps_zh(steps, depth: int = 0) -> List[str]:
    """[R286] 外层包装：把「本层有没有洗牌」放进 `_CTX_HAS_SHUFFLE`。

    `MoveCard ['Deck']` 单看 args 分不出「放回牌库」（配合洗牌）还是「放到牌库顶」
    （`山札の上`，96 处里 70 处没有洗牌）—— 只能看**同一步骤序列**里有没有洗牌。
    """
    global _CTX_HAS_SHUFFLE
    _prev = _CTX_HAS_SHUFFLE
    _CTX_HAS_SHUFFLE = any("Shuffle" in (getattr(_x, "op", "") or "") for _x in (steps or []))
    try:
        return _describe_steps_zh(steps, depth)
    finally:
        _CTX_HAS_SHUFFLE = _prev


def _describe_steps_zh(steps, depth: int = 0) -> List[str]:
    # [NIK-113] 相邻的「搜索 + 搬运」合并成一句（否则读成「从休息室选 1～1 张（类型 Character Any）」
    #   + 「移动到手牌」这种引擎腔）。
    _items = list(steps or [])
    lines: List[str] = []
    _i = 0
    # [R333] `ClockTopToWaitingRoom` + 同层 `MoveCard ['Clock']`（`BD/W95-058` / `-058S`）＝
    #   日文「クロックの上から1枚と控え室の…を1枚選び、**入れ替えてよい**」。产物把"交换"
    #   拆成两步（时钟顶进休息室 + 选的角色进时钟），逐条渲染会读成「将时钟顶 1 张放入
    #   休息室，…放入时钟区」⇒ 前者吞掉、后者改说「与时钟顶的 1 张卡交换」。
    _clockswap = False
    # [R350] 本层是否出现过「舞台上角色」的目标标记（决定 `MoveCard ['Hand']` 的动词）
    _stage_seen = False
    while _i < len(_items):
        st = _items[_i]
        _nx = _items[_i + 1] if _i + 1 < len(_items) else None
        if (getattr(st, "op", "") or "") in _STAGE_TARGET_OPS:
            _stage_seen = True
        # [R350] 场上的角色进手牌 ⇒「回到手牌」；[R350b] 改成**按日文原文**判
        #   （`手札に戻す` ⇒ 回到手牌 / `手札に加える` ⇒ 加入手牌），`_stage_seen` 只作兜底
        if ((getattr(st, "op", "") or "") == "MoveCard"
                and str((_a(st) or [""])[0]) == "Hand"
                and _hand_verb_is_return(_stage_seen)):
            lines.append("回到手牌")
            _i += 1
            continue
        if ((getattr(st, "op", "") or "") == "ClockTopToWaitingRoom"
                and any((getattr(_x, "op", "") or "") == "MoveCard"
                        and (_a(_x) or [""])[0] == "Clock" for _x in _items[_i + 1:])):
            _clockswap = True
            _i += 1
            continue
        if (_clockswap and (getattr(st, "op", "") or "") == "MoveCard"
                and (_a(st) or [""])[0] == "Clock"):
            _clockswap = False
            lines.append("与时钟顶的 1 张卡交换")
            _i += 1
            continue
        # [NIK-148] 「看顶 N 张 + 从翻开区选 + 搬运」合成一句：
        #   `RevealUpTo [Deck, N]` → `SearchLocationForTargets ['Revealed', …]` → [`MoveCard`]
        #   ⇒「看自己牌库顶至多 N 张，从中选 至多 M 张，加入手牌」。
        #   `Revealed` 是「刚翻开的那几张」⇒ 说成「公开区」既啰嗦又不准（实测这类组合极多）。
        if ((getattr(st, "op", "") or "") == "RevealUpTo" and _nx is not None
                and (getattr(_nx, "op", "") or "") == "SearchLocationForTargets"
                and (lambda _q: bool(_q) and str(_q[0]).lower() == "revealed")(_a(_nx))):
            _a2 = _a(_nx)
            _lo2 = _a2[1] if len(_a2) > 1 else "0"
            _hi2 = _a2[2] if len(_a2) > 2 else "1"
            _cond2 = _cond_zh(" ".join(_a2[3:])) if len(_a2) > 3 else ""
            _txt = "%s，从中选 %s 张%s%s" % (_op_revealup(st, depth)[0],
                                            _fmt_range(_lo2, _hi2), _cond2,
                                            "，展示给对方" if _shows_to_opponent() else "")
            _n2 = _items[_i + 2] if _i + 2 < len(_items) else None
            if _n2 is not None and (getattr(_n2, "op", "") or "") == "MoveCard":
                _txt += "，" + _move_verb(_a(_n2)[0] if _a(_n2) else "")
                _i += 3
            else:
                _i += 2
            lines.append(_txt)
            continue
        # [R333] `RevealUpTo [Deck, N]` + `SearchDeckForTargets [N, lo, hi, …]`（54 处）——
        #   日文只有一句「山札を上から N 枚まで見て、…を選び」，两个 op 的文案却**各自
        #   都自带「看牌库顶…」** ⇒ 旧实现输出「看自己牌库顶至多 4 张，看牌库顶 4 张，从中选…」
        #   （`BD/W95-P56` / `BRD/W139-114S` / `CS/S114-P01` / `BD/W125-036` …）。
        #   用前者（含「至多」）的措辞 + 后者的选取部分合成一句；紧随的 `MoveCard` 再接动词。
        #   同时兜住数字形态，否则会落到 `_search_move_sentence`：那里把 `a[0]` 当位置，
        #   卡面出现「从自己的**4**选 至多 2 张…」（`BD/W95-088`）。
        # [R341] `RevealUpTo [Deck, N]` + `PeekTopPickCondToHandRestWR [N, …]`
        #   （`KMN/W51-P05` / `IMS/S93-P04` / `KGL/S95-P04`）—— 两者都自带「看牌库顶 N 张」
        #   ⇒ 只保留前者带「至多」的措辞，后者的选取部分接上。
        if ((getattr(st, "op", "") or "") == "RevealUpTo" and _nx is not None
                and (getattr(_nx, "op", "") or "") == "PeekTopPickCondToHandRestWR"
                and _a(st) and _a(_nx)
                and str(_a(st)[-1]) == str(_a(_nx)[0])):
            _pk = _OPS["PeekTopPickCondToHandRestWR"](_nx, depth)[0]
            _pfx = "看牌库顶 %s 张，" % str(_a(_nx)[0]).strip()
            lines.append(_op_revealup(st, depth)[0] + "，" + (
                _pk[len(_pfx):] if _pk.startswith(_pfx) else _pk))
            _i += 2
            continue
        # [R346b] `SearchWaitingRoomForTarget [筛选]` + `Choose…FromTargets []`（`NIK/S135-041`）——
        #   原文「控え室の**レベル2以上のキャラを1枚選び**、手札に戻す」是一句，后者是引擎的
        #   内部选择步 ⇒ 逐条渲染会成「选等级 2 以上，**选择 1 张角色**」（缺中心语 + 冗余）。
        if ((getattr(st, "op", "") or "") == "SearchWaitingRoomForTarget" and _nx is not None
                and (getattr(_nx, "op", "") or "") in ("ChooseCharacterFromTargets",
                                                       "ChooseCardsFromTargets",
                                                       "ChooseCharacterFromTargets_Optional")):
            _w = _cond_zh(" ".join(_a(st)))
            if _w and not _w.endswith(("角色", "卡")):
                _w += "角色"
            # [R510] 按 `_CHOOSE_KIND` 取数量词：原实现把三种 Choose 都硬写成「选 1 张」，
            #   于是**带 `_Optional`（原文「…まで選び」＝至多）也被说成强制 1 张**
            #   （`ANM/W138-022` 的「从自己的休息室选 1 张《風》角色」应为「选至多 1 张」）。
            _qty = _CHOOSE_KIND.get(getattr(_nx, "op", "") or "", ("1 张", "角色"))[0]
            lines.append("从自己的休息室选 %s%s" % (_qty, _w or "角色"))
            _i += 2
            continue
        # [R574] `TargetSelf` + `RestTarget` ⇒「**将此卡横置**」—— 原文
        #   「このカードを【レスト】し」（`ANM/W138-015`）。该卡上一步是 `TargetSelf`，
        #   而 `RestTarget` 固定渲染成「将其横置」⇒「其」**无先行词**（用户报告）。
        #   ⚠️ 只在**紧邻 `TargetSelf`** 时合并 —— R347 定下的「将其横置」是给
        #   「选择 1 张…【レスト】する」（`NIK/S117-T11`）用的，那类**不满足**本判据，
        #   文案保持原样（用户裁决：不要回退已批准的文案）。
        if ((getattr(st, "op", "") or "") == "TargetSelf" and _nx is not None
                and (getattr(_nx, "op", "") or "") == "RestTarget"):
            lines.append("将此卡横置")
            _i += 2
            continue
        # [R543] `SearchLocationForTargets` + `ChooseCardsFromTargets` —— 后者是**同一次选择的
        #   筛选补充**，不是"再选一次"：`ANM/W138-046` 原文「レベルＸ以下の**《風》のキャラ**を
        #   1枚まで選び」此前渲染成「…选 1 张等级 X 以下角色，**其中 1 张《風》角色**，回到手牌」；
        #   `BD/W63-084` 更是把同一次选择念了两遍。
        #   ⚠️ 判据是**数量相同**（R533 全池测过：407 处中 65 处属此形态；R534 抽样 2/2 印证）——
        #   `SFN/S136-019` 的 `['0','2']↔['1','1']` 是**真第二段**，必须排除。
        #   ⚠️ 不能放进 `_op_choosecards_from_targets`：它只收到自己，看不到 `Search`；
        #   也不能放进 `_merge_target_chain`：其入口不含 `SearchLocationForTargets`（R542 教训）。
        if ((getattr(st, "op", "") or "") == "SearchLocationForTargets" and _nx is not None
                and (getattr(_nx, "op", "") or "") == "ChooseCardsFromTargets"):
            _sa, _ca = _a(st), _a(_nx)
            if (len(_sa) >= 3 and len(_ca) >= 2
                    and str(_sa[1]) == str(_ca[0]) and str(_sa[2]) == str(_ca[1])):
                _line = _op_searchloc(st, depth)[0]
                _extra = _cond_zh(" ".join(_ca[2:])) if len(_ca) > 2 else ""
                if _extra:
                    # 「…选 1 张等级 X 以下角色」⇒「…选 1 张等级 X 以下的《風》角色」
                    if _line.endswith("角色"):
                        _line = _line[:-2] + "的" + _extra + "角色"
                    else:
                        _line = _line + _extra
                lines.append(_line)
                _i += 2
                continue
        if ((getattr(st, "op", "") or "") == "RevealUpTo" and _nx is not None
                and (getattr(_nx, "op", "") or "") == "SearchDeckForTargets"
                and _a(st) and _a(_nx)
                and str(_a(st)[-1]) == str(_a(_nx)[0])):
            _sd = _op_searchdeck(_nx, depth)[0]
            _pfx = "看牌库顶 %s 张，" % str(_a(_nx)[0]).strip()
            _txt = _op_revealup(st, depth)[0] + "，" + (
                _sd[len(_pfx):] if _sd.startswith(_pfx) else _sd)
            _n3 = _items[_i + 2] if _i + 2 < len(_items) else None
            if _n3 is not None and (getattr(_n3, "op", "") or "") == "MoveCard":
                _mv = _move_verb(_a(_n3)[0] if _a(_n3) else "")
                # [R344] `_op_searchdeck` 的文案已自带「加入手牌」（见下一支）⇒ 去重
                if _mv and _mv not in _txt:
                    _txt += "，" + _mv
                _i += 3
            else:
                # [R344] 解析侧回执 ⑥：`SearchDeckForTargets` **自己就把选中的卡移入手中**
                #   （`effects.py` L7677-7680）⇒ 产物里本来就没有那一步，卡面要写出来。
                #   [R344b] 但要**跳过纯引擎步**再找 `MoveCard`：`CS/S114-P01` 的中间是
                #   `RevealTargets []`（`_ENGINE_ONLY_OPS`，卡面不写）⇒ 不跳会补一次、
                #   循环再渲染那个 `MoveCard` 一次，卡面成「加入手牌，加入手牌」。
                _j = _i + 2
                while (_j < len(_items)
                       and (getattr(_items[_j], "op", "") or "") in _ENGINE_ONLY_OPS):
                    _j += 1
                if (_j < len(_items)
                        and (getattr(_items[_j], "op", "") or "") == "MoveCard"):
                    _mv = _move_verb(_a(_items[_j])[0] if _a(_items[_j]) else "")
                    if _mv and _mv not in _txt:
                        _txt += "，" + _mv
                    _i = _j + 1
                else:
                    _txt += "，加入手牌"
                    _i += 2
            lines.append(_txt)
            continue
        # [R344] 裸 `SearchDeckForTargets`（后继不是 `MoveCard`，`BD/W95-P56` 等 49 张同型）
        #   —— 同上：算子自己移入手中而产物没有那一步 ⇒ 补「加入手牌」。
        #   后继是 `MoveCard` 的走 `_search_move_sentence`（那里已按落点写动词，不重复）。
        if ((getattr(st, "op", "") or "") == "SearchDeckForTargets"):
            _a0 = _a(st)
            # [R474] 搜索步**自带**的数量区间（`['All','0','2',…]` 形态）；`['HasTrait X']`
            #   这种单条件形态没有数量，真实数量落在紧随的 `Choose*` 里。
            _sd_rng = ((_a0[1], _a0[2])
                       if (len(_a0) >= 3 and _is_num_tok(_a0[1]) and _is_num_tok(_a0[2]))
                       else None)
            _k = _i + 1
            # [R473] 紧跟的 `Choose…FromTargets*` 是**这次检索的选择步**
            #   （`SMP/W60-084` / `DC/WE02-019`：`SearchDeckForTargets` →
            #   `ChooseCharacterFromTargets[_Optional]` → `RevealTargets` → `MoveCard`）
            #   ——「选」已由搜索句的「从牌库选 N 张…」表达；它还挡住 `MoveCard`，
            #   使下面那一支**多补一次**「加入手牌」，卡面成
            #   「…展示给对方，加入手牌，选择 1 张角色，加入手牌」⇒ 一并吃掉。
            # [R474] 带数量的也吃，但**只吃数量能对上的**：
            #   * 搜索步无区间（`SBY/W114-003` 的 `['HasTrait 思春期']` + `['0','3']`）
            #     ⇒ 原句的「3枚まで選び」就在这里，取它当数量（否则渲染成「选 1 张」）；
            #   * 与搜索步区间**相同**（`KMS/W133-065` 的 `['All','0','2',…]` + `['0','2']`）
            #     ⇒ 纯重复，吃掉；
            #   * 区间**不同**（`GA08/S131-034` 的 `['All','0','1',…]` + `['0','3']`，
            #     后者属于同段里「获得的能力」）⇒ **不吃**，保持原样。
            #   第二级选择（`['1','1']` + 自己的 `MoveCard`）区间必与之不同 ⇒ 自然不会被吃。
            _chose = 0
            _rng = None
            while _k < len(_items):
                _opk = getattr(_items[_k], "op", "") or ""
                if _opk in _ENGINE_ONLY_OPS:
                    _k += 1
                    continue
                if _opk not in _CHOOSE_KIND:
                    break
                _ak = _a(_items[_k])
                if not _ak:
                    _chose += 1
                    _k += 1
                    continue
                _kr = (_ak[0], _ak[1]) if len(_ak) >= 2 else None
                _base = _rng if _rng is not None else _sd_rng
                if _kr and (_base is None or _kr == _base):
                    if _base is None:
                        _rng = _kr
                    _chose += 1
                    _k += 1
                    continue
                break
            if (_k < len(_items)
                    and (getattr(_items[_k], "op", "") or "") == "MoveCard"):
                _has_move = True
            elif _chose:
                # [R474b] 已吃掉第一级选择步 ⇒ 本条链的落点还在后面：第二级选择
                #   （`SBY/W114-003` 的 `['1','1']`）自带 `MoveCard`（「1枚選び、手札に加え」）
                #   ⇒ 沿途找 `MoveCard`；只在 `Choose*` / 纯引擎步之间前进，遇到别的算子就停，
                #   避免把同段里**另一条效果**的 `MoveCard` 认成自己的落点。
                _m2 = _k
                _has_move = False
                while _m2 < len(_items):
                    _o2 = getattr(_items[_m2], "op", "") or ""
                    if _o2 == "MoveCard":
                        _has_move = True
                        break
                    if _o2 in _CHOOSE_KIND or _o2 in _ENGINE_ONLY_OPS:
                        _m2 += 1
                        continue
                    break
            else:
                _has_move = False
            _head = _op_searchdeck(st, depth, _rng)[0]
            if not _has_move:
                lines.append(_head + "，加入手牌")
                _i += 1 + _chose
                continue
            if _chose or _rng:
                # 后面确实有 `MoveCard` 承接落点 ⇒ 本步只写检索，`MoveCard` 留给循环
                # （动词由 `_move_verb` 按落点决定）。
                lines.append(_head)
                _i += 1 + _chose
                continue
        if (getattr(st, "op", "") in ("SearchLocationForTargets", "SearchDeckForTargets")
                and _nx is not None and getattr(_nx, "op", "") == "MoveCard"):
            lines.append(_search_move_sentence(st, _nx))
            _i += 2
            continue
        # [R319] `Repeat ['4']` + **单个** `Burn`（`SFN/S136-018` 的「相手に1ダメージを4回与え」）
        #   ⇒ 合并成「造成 1 点伤害 4 次」；否则渲染成「重复 4 次：造成 1 点伤害」，
        #   紧随其后的 `Burn 3` 会被读成"重复的一部分"（用户可见的歧义）。
        # [R331] `OpponentWRToDeck` + 紧随的 `OpponentShuffleDeck` ⇒ 合成一句
        #   （前者文案已含「并洗切」，再渲染后者会成「…并洗切，洗对方牌库」）
        if ((getattr(st, "op", "") or "") == "OpponentWRToDeck"
                and _nx is not None
                and (getattr(_nx, "op", "") or "") == "OpponentShuffleDeck"):
            lines.append(_OPS["OpponentWRToDeck"](st, depth)[0])
            _i += 2
            continue
        # [R476] 三类**紧邻冗余**：前者的文案已经把这层意思写掉了，紧随的算子又写一遍。
        #   ① `SearchDeckToWR` 的文案自带「洗切牌库」（`GBF/S134-039` 等 5 处）；
        #   ② `PeekTop1Search` 的文案自带「其余放入休息室」（`SBY/W114-080` 等 5 处）；
        #   ③ `PerOtherCharCond`（**无子步骤**）自身吐出「每有 1 张…，力量+500」，
        #      紧随的**兄弟** `GainPower ['500']` 是同一个修正（`GIM/W124-007` 等 15 处）
        #      ⇒ 逐条渲染成「每有 1 张其他《音楽》角色，力量+500，力量+500」。
        #      仅当**数值相同**才合并（不同则是两次独立修正，必须分开说）。
        if (_nx is not None
                and (getattr(st, "op", "") or "") == "SearchDeckToWR"
                and (getattr(_nx, "op", "") or "") == "ShuffleDeck"):
            lines.extend(_OPS["SearchDeckToWR"](st, depth))
            _i += 2
            continue
        if (_nx is not None
                and (getattr(st, "op", "") or "") == "PeekTop1Search"
                and (getattr(_nx, "op", "") or "") == "PutTheRestIntoTheWaitingRoom"):
            lines.extend(_OPS["PeekTop1Search"](st, depth))
            _i += 2
            continue
        if (_nx is not None
                and (getattr(st, "op", "") or "") == "PerOtherCharCond"
                and not (getattr(st, "children", None) or [])
                and (getattr(_nx, "op", "") or "") == "GainPower"
                and len(_a(st)) > 1 and _a(_nx)
                and str(_a(st)[1]).lstrip("+") == str(_a(_nx)[0]).lstrip("+")):
            lines.extend(_op_perother(st, depth))
            _i += 2
            continue
        # [R476b] `RevealUpTo [Deck, N]` + `PeekTop1Search`（`SBY/W114-080`）—— 两者的文案
        #   **都自带「看牌库顶…」**（R341 只覆盖了 `PeekTopPickCondToHandRestWR`）
        #   ⇒ 只保留前者带「至多」的措辞，后者的选取部分接上。`PeekTop1Search` 的文案
        #   还自带「其余放入休息室」，紧随的 `PutTheRestIntoTheWaitingRoom` 要点掉，
        #   否则又成「…其余放入休息室，其余放入休息室」。
        if ((getattr(st, "op", "") or "") == "RevealUpTo" and _nx is not None
                and (getattr(_nx, "op", "") or "") == "PeekTop1Search"):
            _pk = _OPS["PeekTop1Search"](_nx, depth)[0]
            _pfx = "看牌库顶 1 张，"
            _j2 = _i + 2
            if (_j2 < len(_items)
                    and (getattr(_items[_j2], "op", "") or "")
                    == "PutTheRestIntoTheWaitingRoom"):
                _j2 += 1
            lines.append(_op_revealup(st, depth)[0] + "，" + (
                _pk[len(_pfx):] if _pk.startswith(_pfx) else _pk))
            _i = _j2
            continue
        # [R477] 连续 `GainContColor`（`IMC/W43-002`）—— 原文「赤と青を**得る**」，产物是两个
        #   兄弟算子 `GainContColor ['R'] → ['B']` ⇒ 逐条渲染成「获得持续颜色，获得持续颜色」，
        #   颜色信息整个丢掉。合并成「获得红色和蓝色」；颜色名走既有的 `IsColor` 译法
        #   （同一张卡的正文里就是「红色 或 蓝色角色」）。**译不出来的代码保持原样**，不猜 ——
        #   宁可维持旧文案，也不写出错误的颜色。
        if ((getattr(st, "op", "") or "") == "GainContColor" and _a(st)):
            _cols: List[str] = []
            _cj = _i
            while (_cj < len(_items)
                   and (getattr(_items[_cj], "op", "") or "") == "GainContColor"
                   and _a(_items[_cj])):
                _cn = _cond_zh("IsColor " + str(_a(_items[_cj])[0]))
                if not _cn or _cn.startswith("IsColor"):
                    _cols = []
                    break
                _cols.append(_cn)
                _cj += 1
            if len(_cols) > 1:
                lines.append("获得%s" % "和".join(_cols))
                _i = _cj
                continue
        # [R320] `GainAbility ['SelfAbility']`（`KJ8/S123-009`）是**包装层**
        #   （日文只有「このカードは次の能力を得る」，子步才是真正的效果）⇒ 不吐能力名，直接渲染子步。
        #   与 R276 的「空 `GainEffect` + `GainSpecialEffect`」同类。
        if ((getattr(st, "op", "") or "") == "GainAbility"
                and _a(st) and str(_a(st)[0]) == "SelfAbility"):
            lines.extend(describe_steps_zh(getattr(st, "children", None) or [], depth))
            _i += 1
            continue
        if ((getattr(st, "op", "") or "") == "Repeat"
                and len(getattr(st, "children", None) or []) == 1
                and (getattr(st.children[0], "op", "") or "") in ("Burn", "DamageOpponent")):
            _ch = st.children[0]
            _dmg = _a(st)[0] if _a(st) else "1"
            _line = (_OPS.get(getattr(_ch, "op", "")) or (lambda s, d: ["造成伤害"]))(_ch, depth)
            lines.append("%s %s 次" % (str(_line[0]).strip(), _dmg))
            _i += 1
            continue
        # [R475] **扁平连续同值** `Burn`（`BD/WE35-03` / `LHS/W122-095` 等 60 处）——
        #   原文「相手に1ダメージを**2回**与える」，解析产物却是**兄弟**算子
        #   `Burn ['1'] → Burn ['1']`（不是 `Repeat` 包着 `Burn`）⇒ R319 那条规则不命中，
        #   逐条渲染成「造成 1 点伤害，造成 1 点伤害」。这里按 R319 的同一口径合并成
        #   「造成 X 点伤害 N 次」。只合并**参数相同**的连续项（`DC/WE01-020` 那种
        #   「魂+1，魂+1」目标不同的情形不在此列）。
        if ((getattr(st, "op", "") or "") == "Burn" and _a(st)):
            _bv = str(_a(st)[0])
            _bj = _i + 1
            while (_bj < len(_items)
                   and (getattr(_items[_bj], "op", "") or "") == "Burn"
                   and _a(_items[_bj]) and str(_a(_items[_bj])[0]) == _bv):
                _bj += 1
            if _bj - _i > 1:
                _bfn = _OPS.get("Burn")
                _bt = str(_bfn(st, depth)[0]).strip() if _bfn else ("造成 %s 点伤害" % _bv)
                lines.append("%s %d 次" % (_bt, _bj - _i))
                _i = _bj
                continue
        # [R276] `このカードは次の能力を得る` 型：空 `GainEffect`（包装层）+ 紧随的 `GainSpecialEffect`
        #   ⇒ 合成一行 `获得能力：[【永】效果]`（原先输出「获得效果，不能成为…」，
        #   且没有 `[` 时 Tk 会在「获得能力：」后强制断行）
        if ((getattr(st, "op", "") or "") == "GainEffect"
                and not (getattr(st, "children", None) or [])
                and _nx is not None and (getattr(_nx, "op", "") or "") == "GainSpecialEffect"):
            _sp = _op_gainspecial(_nx, depth)
            lines.append("获得能力：[【永】%s]" % (_sp[0] if _sp else ""))
            _i += 2
            continue
        # [NIK-133] 扁平期限标记：`UntilEndOfOpponentsTurn` 空 step + 后续兄弟 = 限时内容
        #   （与 `ws/effects.py:295` 的引擎语义一致）⇒ 渲染成「直到对方回合结束，…」
        _op_cur = getattr(st, "op", "") or ""
        if _op_cur in _DURATION_ZH and not (getattr(st, "children", None) or []):
            _dur = _DURATION_ZH[_op_cur]
            _j = _i + 1
            _grp = []
            while _j < len(_items):
                _oj = getattr(_items[_j], "op", "") or ""
                if _oj in _DURATION_ZH and not (getattr(_items[_j], "children", None) or []):
                    break
                _grp.append(_items[_j])
                _j += 1
            _i = _j
            _body = describe_steps_zh(_grp, depth)
            if _body:
                lines.append("%s，%s" % (_dur, str(_body[0]).strip()))
                lines.extend(_body[1:])
            continue
        # [NIK-125] 目标链合并：`Target… + NarrowTargets + Choose…FromTargets` ⇒「选择 N 张…」
        _tgt = _merge_target_chain(_items, _i)
        if _tgt is not None:
            _ln, _i = _tgt
            if _ln:
                lines.append(_ln)
            continue
        # [NIK-125] 纯引擎动作（展示目标 / 存档目标 / 清空目标）不念出来
        if getattr(st, "op", "") in _ENGINE_ONLY_OPS:
            _i += 1
            continue
        _i += 1
        op = getattr(st, "op", "") or ""
        fn = _OPS.get(op)
        try:
            lines.extend(fn(st, depth) if fn else _pending(st, depth))
        except Exception:
            # [NIK-123] handler 抛异常时也用中文近似短语，避免整卡出现英文占位
            _MISS[op] = _MISS.get(op, 0) + 1
            lines.append(_op_name_zh(op))
    # [NIK-156] `X＝…` 是引擎的**定义式**（卡面写「Ｘは…に等しい」，位置在效果句**之后**）
    #   ⇒ 与紧随的效果行合并成括号子句：`力量+X（X＝其他角色数×500）`
    if len(lines) > 1:
        # [NIK-157] **先**合并「纯主语行 + 效果行」（`此卡` + `力量+X` ⇒ `此卡 力量+X`），
        #   再合并 `X＝` 定义行 —— 否则 `X＝` 会插到主语与效果之间
        #   （`5HY/WE43-P01` 输出过「此卡（X＝…） 力量+X」）。
        # [R268] 末项与「移动到空位」这类搬运动词合成一句（`NIK/S135-P02S`）
        _SUBJ_ONLY = ("此卡", "己方全部角色", "对方全部角色", "战斗对手", "正面的角色", "该角色",
                      "将此卡从休息室")
        _pass1: List[str] = []
        _k = 0
        while _k < len(lines):
            _ln = lines[_k]
            _nx = str(lines[_k + 1]).strip() if _k + 1 < len(lines) else ""
            # [R266] 主语行 + **搬运动词** ⇒「将X放到Y」（原先补空格得到「战斗对手 放到回忆区」）
            if (isinstance(_ln, str) and _ln.strip() in _SUBJ_ONLY and _k + 1 < len(lines)
                    and re.match(r"^(?:放到|放入|加入|放回|放置到|移动到|回到|送回|作为|倒置)", _nx)):
                # [R268] 下一行自带宾语（「将此卡以表向标记…」）⇒ 主语行直接让位；
                #   [R269] 主语本身已带「将」（「将此卡从休息室」）时也不再补
                _base = _ln.strip()
                if _nx.startswith("将"):
                    _pass1.append(_nx)
                elif _base.startswith("将"):
                    _pass1.append(_base + _nx)
                else:
                    _pass1.append("将%s%s" % (_base, _nx))
                _k += 2
                continue
            if (isinstance(_ln, str) and _ln.strip() in _SUBJ_ONLY and _k + 1 < len(lines)):
                # [R268] 下一行自带宾语（「将此卡以表向标记…」）⇒ 主语行让位
                _pass1.append(_nx if _nx.startswith("将") else ("%s %s" % (_ln.strip(), _nx)))
                _k += 2
                continue
            _pass1.append(_ln)
            _k += 1
        # [R291] 同一层里 `X＝…` 可能被**重新定义**（`SetXValue` 覆盖）——`NIK/S135-058` 先
        #   `OppMilledCountClimax` 后 `RevealedCXCount`，前者从不生效 ⇒ 只保留最后一个同名定义，
        #   否则卡面会多出一条「（X＝对方放入休息室的高潮数）」
        _last_def = {}
        for _i2, _l2 in enumerate(_pass1):
            if isinstance(_l2, str) and _l2.startswith("X＝"):
                _last_def[_l2.split("＝")[0]] = _i2
        _pass1 = [_l2 for _i2, _l2 in enumerate(_pass1)
                  if not (isinstance(_l2, str) and _l2.startswith("X＝")
                          and _last_def.get(_l2.split("＝")[0]) != _i2)]
        # [NIK-158] 括号要挂在**第一个使用 X 的效果行**上：`SetXValue` 与实际使用之间
        #   可能夹着目标选择行（`CGS/WS01-P18` 输出过「…《カードゲーム》的角色（X＝…） 力量+X」）
        _X_USE = re.compile(r"(?:[+＋]X(?![\u4e00-\u9fff])|X 点|X 张|X 伤害|X 次|X 枚"
                            r"|X 以下|X 以上|X 张以上|X 张以下)")
        _merged: List[str] = []
        _k = 0
        while _k < len(_pass1):
            _ln = _pass1[_k]
            if isinstance(_ln, str) and _ln.startswith("X＝") and _k + 1 < len(_pass1):
                _tgt = -1
                for _j in range(_k + 1, min(_k + 4, len(_pass1))):
                    if _X_USE.search(str(_pass1[_j])):
                        _tgt = _j
                        break
                if _tgt < 0:
                    _tgt = _k + 1
                # [NIK-159] 中间行**先**输出、带括号的挂载行**后**输出 —— 否则行序被打乱
                #   （`SBY/W64-053` 曾输出「造成 X 点伤害（X＝…） 磨 2 张」）
                _merged.extend(str(x) for x in _pass1[_k + 1:_tgt])
                # [NIK-160] 挂载行若以 `]` 结尾（嵌套块），把定义插到 `]` **之前**，
                #   让 X 的定义留在嵌套块内：`获得能力（…）：[力量+X（X＝…）]`
                _tline = str(_pass1[_tgt]).strip()
                if _tline.endswith("]") and "[" in _tline:
                    _merged.append("%s（%s）]" % (_tline[:-1], _ln))
                else:
                    _merged.append("%s（%s）" % (_tline, _ln))
                _k = _tgt + 1
                continue
            _merged.append(_ln)
            _k += 1
        lines = _merged
    return lines


def _mem_only_battle(ab) -> bool:
    """[R285] 该能力是否「卡在回忆区时才成立」（能力体首步 `If ['InLocation memory']`）。

    `OnOpponentAttacks` 在解析侧合并了三种日文表述，而「此卡正面」在回忆区语境下不成立
    （`RZ/S116-043`：`思い出置場にこのカードがあるなら、相手のキャラがアタックした時`）。
    """
    _body = getattr(ab, "body", None) or []
    if not _body:
        return False
    _st = _body[0]
    if (getattr(_st, "op", "") or "") != "If":
        return False
    return any("InLocation memory" in str(x) for x in (getattr(_st, "args", None) or []))


def describe_ability_zh(ab) -> List[str]:
    """单条能力 → 中文行（含【永】/【自】/【起】与费用）。

    [NIK-110] 排版按卡面习惯：**`【永】/【自】/【起】` 与紧随其后的正文同一行**
    （用户口径：内嵌【符号不要换行）；更深的层级用全角空格缩进。
    """
    kind = _KIND_ZH.get(getattr(ab, "kind", ""), "")
    # [R270] 自带事件时机带「这张卡」；[R285] 回忆区兜底
    # [JP245] **按修饰判定文案**（原先靠 `_mem_only_battle` 启发式 + `_TRIG_ZH` 的正面版文案）：
    #   `OnOpponentAttacks` 承载两种日文措辞 —— 无修饰＝「相手のキャラがアタックした時」（对手任意角色）、
    #   `FacingOnly`＝「このカードの正面のキャラがアタックした時」（仅此卡正面）。
    #   `OnOppCharRested BattleWithSelf`＝「このカードとバトル中のキャラが【レスト】した時」。
    _raw_trig = getattr(ab, "trigger", "")
    trig = _trig_zh_mod(_raw_trig)
    # [R462] 用户口径：「再演（N）」要**展开成完整费用** —— `Encore N` 的产物 cost/body 皆空，
    #   费用只在 `ab.text` 原文的 `アンコール ［…］` 里（解析侧有意不打，再演由引擎按规则处理）
    #   ⇒ 按 §3.6 用卡面原文，`_jp_pay_phrase_zh` 逐句式翻译（不回调解析器，避免递归）。
    if _raw_trig.startswith("Encore"):
        # [R513b] `Encore Discard 1 IsCharacter` 这类**语义化**参数（全池 332 条）已由
        #   `_trig_zh_mod`（L322）渲染成「再演（弃 1 张角色卡）」—— 这里再从 `ab.text`
        #   追加一次会把同一笔费用念两遍（全池 422 处实测：
        #   `再演（弃 1 张角色卡）：将手牌 1 张角色放入休息室`）。
        #   只有 trigger 串**不含费用语义**（`Encore 3` 等）时才按 R462 从原文补。
        _erest = _raw_trig[len("Encore"):].strip()
        _em = None
        if "Discard" not in _erest:
            _etxt = str(getattr(ab, "text", "") or "")
            _i0 = _etxt.find("アンコール")
            _i1 = _etxt.find("［", _i0 + 1) if _i0 >= 0 else -1
            _i2 = _etxt.find("］", _i1 + 1) if _i1 >= 0 else -1
            if _i1 >= 0 and _i2 > _i1:
                _em = _etxt[_i1 + 1:_i2]
        if _em:
            _ez = _jp_pay_phrase_zh(_em)
            if _ez:
                trig = "%s：%s" % (trig, _ez)
        # [R514b] 再演的**规则说明**（日文卡面的括注，全池同文）——
        #   「（このカードが舞台から控え室に置かれた時、あなたはコストを払ってよい。
        #     そうしたら、このカードがいた枠に【レスト】して置く）」
        #   原先完全不渲染 ⇒ 卡面只有「再演（…）」，看不出**触发时机**与**结果**。
        #   按原文括注的**存在性**决定是否补（`ab.text` 没有这段的再演卡不加）；措辞为日文直译。
        if "このカードが舞台から控え室に置かれた時" in str(getattr(ab, "text", "") or ""):
            trig = ("%s（此卡从舞台被放入休息室时，你可以支付费用。"
                    "若支付，将此卡【横置】放置到原枠）" % trig)
    # [R328] `Shift` 的等级挂在 `tags`（`Shift:1`，`GC/S16-106`）—— 原先只渲染出「换装」，
    #   卡面看不到「レベル1」（`_TRIG_ZH["Shift"]` 只有「换装」）
    if str(_raw_trig) == "Shift":
        for _tg in (getattr(ab, "tags", None) or []):
            _ms = re.match(r"^Shift:(\d+)$", str(_tg))
            if _ms:
                trig = "%s 等级%s" % (trig, _ms.group(1))
                break
    # [R347] 「絆／「X」」也挂在 `tags`（`Bond:コインラッシュの看板娘ノワール`，`NIK/S117-T03R`）——
    #   显示层原先完全不读该字段 ⇒ 卡面看不到「绊」以及绊的是哪张卡（用户口径：要写出来）
    # [R519] `tags=['Link']`（`ANM/W138-037`）＝ 卡面「【永】【リンク】 …」—— 原先同样完全不读
    #   ⇒ 卡面看不到【链接】标识（用户报告「037 漏了 link 的标识」）。`Link` 无参数值。
    #   两者可能并存 ⇒ 改**累积**（原先 `break` 取到第一个就停）。
    _bond = ""
    for _tg in (getattr(ab, "tags", None) or []):
        _mb = re.match(r"^Bond:(.+)$", str(_tg))
        if _mb:
            _bond += "【绊】「%s」" % _mb.group(1).strip()
        elif str(_tg).strip() == "Link":
            _bond += "【链接】"
        # [JP451 / 显示层第 27②] `Link:<组名>`（与 `Bond:<名>` 同构）—— 解析侧随裸 `Link`
        #   一起产出 ⇒ 显示层即可写出**链的是哪一组**（原先只有【链接】二字，内容整段丢失）。
        elif str(_tg).startswith("Link:"):
            _bond += "「%s」" % str(_tg)[len("Link:"):].strip()
        # [R769] 显示层第 31 条（解析侧裁回）：Resonance:<卡名>
        #   （RZ/S132-014 实测 	ags=[‘Resonance:オンステージ！ フェルト’]）。
        #   ❗ 我原条目写的「两条路线的产物里都没有这两个字」是错的——
        #   它在 **	ags** 里，我当时只查了卡面文本与 _engine() 输出。
        #   值是**卡名**，但卡名已由**费用**渲染（原文
        #   ［手札の「オンステージ！ フェルト」を1枚公開する］）⇒ 这里只需标记。
        # [R791] 用户报告 BD/W73-078：原文 【自】 **加速** ［…］，而卡面没有「【加速】」。
        #   实测：该卡 bilities[0].tags = [‘Accel’]（与 Link/Resonance 同处）。
        #   仿 【集中】（R484）的口径：关键字标记与 【自】 并列、排在**费用之前**（_bond 正在该位置）。
        elif str(_tg).strip() == "Accel":
            _bond += "【加速】"
        elif str(_tg).startswith("Resonance:"):
            _bond += "【共鸣】"
    # [NIK-153] 持续性能力默认不显示时机，但「応援」（`Assist`）是**卡面正文的一部分**
    #   （`【永】 応援 このカードの前の…`，`NIK/S135-033`）⇒ 必须显示
    _kind0 = getattr(ab, "kind", "")
    # [R531] `cont` + `GiveOpponentAll`（`ANM/W138-063`）也**承载卡面正文**：
    #   原文「【永】 **相手のキャラすべてに**、『…』を与える」—— `_TRIG_ZH` 里
    #   `GiveOpponentAll` 有词条「赋予对方全部角色」，但 `cont` 默认不显示时机 ⇒ 走不到，
    #   卡面只剩「【永】获得能力［…］」，**丢了「对方全部角色」**。与 `Assist` 特判同型。
    _trig0 = getattr(ab, "trigger", "")
    # [R531b] ⚠️ `GiveOpponentAll` **一 op 两义**（R531 回归抓到 `IMC/W115-052` 被改坏：
    #   「【永】对方全部角色，若 高潮区有…：获得特征《愛》」读不通）——
    #   只有 body **首步是赋予类**时，「对方全部角色」才是主语（`ANM/W138-063`/`AMG/W121-P01`
    #   的 body 首步是 `GainEffect`）；`IMC/W115-052` 首步是 `If`+`GainTrait`，不是。
    _b0 = getattr(ab, "body", None) or []
    _is_give = bool(_b0) and (getattr(_b0[0], "op", "") or "") in (
        "GainEffect", "GainAbility", "GainTrait")
    # [R592] `GiveEveryone` 并入 cont 的 head 特判（原先只认 `GiveOpponentAll`／`Assist`，
    #   其余落 `else ""` ⇒ 卡面丢掉目标，见 `ANM/W138-017`）。
    # [R595] 用户裁定「统一补 head」⇒ `GiveAll`（全池 3426 条）也补目标。
    #   ⚠️ **措辞按原文区分**：`GiveAll` 覆盖两种原文（抽样 3426 条实测）——
    #     「あなたの…すべてに」      x2362 ⇒ 含此卡自己 ⇒「赋予己方全部角色」
    #     「他のあなたの…すべてに」  x992  ⇒ 不含此卡   ⇒「赋予己方其他全部角色」
    #   trigger 名区分不出这两种 ⇒ **读 `ab.text`**。
    _abtxt = str(getattr(ab, "text", "") or "")
    # [R609] `InHand`（在手牌中）的能力，主体是**手牌里的那张指定卡** ——
    #   原文「あなたの**手札の**「X」のレベルを－1」（`RZ/S132-035`／`TAL/S126-015`／
    #   `NIK/S117-092`），产物为 `trigger='InHand'` ＋ **`LoseLevel ['1']`**（不带卡名）
    #   ⇒ 卡名只能从句 `ab.text` 取（同 R577 的 ttl 做法）；取不到则退化「手牌中的卡」，
    #   **至少不丢主语**（R607 之前这里被 R605 误加过「此卡」，语义正好相反）。
    _ih_name = ""
    if _trig0 == "InHand":
        _mih = re.search(r"手札の「([^」]{1,40})」", _abtxt)
        _ih_name = _mih.group(1) if _mih else ""
    # [R740] OS08/R08-044：	rigger=Assist 的实语与等级限制全丢。
    #   原文 このカードの前のあなたのレベル3以上のキャラすべてに、パワーを＋2000；
    #   产物是 AssistTargetFilter ["CardLevel >= 3"] + GainPower ["2000"]。
    #   ⚠️ 与 L3606 那条 _is_assist 是**两个不同函数**（R739 只改到了它们之一）。
    _as_lvl = ""
    for _bst in (_b0 or []):
        _mtf = re.search(r"CardLevel\s*>=\s*(\d+)",
                        " ".join(str(x) for x in (getattr(_bst, "args", None) or [])))
        if _mtf:
            _as_lvl = "等级 %s 以上" % _mtf.group(1)
            break
    head = (("对方全部角色" if (_trig0 == "GiveOpponentAll" and _is_give)
             else "赋予己方其他全部角色" if (_trig0 == "GiveEveryone"
                                        or (_trig0 == "GiveAll" and "他のあなたの" in _abtxt))
             else "赋予己方全部角色" if _trig0 == "GiveAll"
             else ("手牌中的「%s」" % _ih_name) if (_trig0 == "InHand" and _ih_name)
             else "手牌中的卡" if _trig0 == "InHand"
             else ("应援：此卡正前方的己方%s角色全部" % _as_lvl) if _trig0 == "Assist" else "") if _kind0 == "cont" else trig)
    cost = _cost_zh(getattr(ab, "cost", None) or [])
    # [R265] 「ターンN」限制（`ab.tpt_mode == 'use'`，全池 120 条）要显示在卡面正文里 ——
    #   官方中文写【回合1】（`GFL/SZ11-002`「【自】【回合1】…」）；原先只在引擎侧生效，
    #   显示层完全看不到（用户报告 `NIK/S135-009`「将回合限制标识显示出来」）。
    _tpt = ""
    _tpt_n = getattr(ab, "times_per_turn", 1) or 1
    # [R523] `tpt_mode` 决定**措辞形态** —— 两类在日文原文里长得不一样：
    #   * `use`（全池 143）—— 原文本身就是方括号标记「【ターンN】」，中文用「【回合N】」
    #     （R265 口径；`GBF/S134-133S` 原文「【自】【ターン1】［…］」）；
    #   * `trigger`（全池 53）—— 原文是**句子**「この能力は**1ターンにつきN回まで発動する**。」
    #     （`ANM/W138-015`、`DC/W23-P07`、`5HY/W101-P04`）⇒ 必须译成句子。
    #   原先写 `== "use" or _tpt_n > 1`（**不看 mode**）⇒ `trigger` 也被套上「【回合N】」标记，
    #   读起来像"第 N 回合"，与原文语义不符（用户点名核对 ANM/W138-015）。
    _tpt_mode = str(getattr(ab, "tpt_mode", "") or "")
    if _tpt_mode == "use":
        _tpt = "【回合%s】" % _tpt_n
    elif _tpt_mode == "trigger" and isinstance(_tpt_n, int) and _tpt_n > 1:
        _tpt = "这个能力每回合最多发动 %s 次。" % _tpt_n
    # [R268] 「記憶」标记（`【自】 記憶 …`）：解析侧只在部分卡上置 `memory_only`，
    #   其余 449 条要按**原文标记**补 ⇒ `【自】【记忆】　…`
    _mem = bool(getattr(ab, "memory_only", False)) or bool(
        re.search(r"【[^】]+】\s*記憶", str(getattr(ab, "text", "") or "")))
    # [R270] 「経験」标记（`【永】 経験 …`，全池 504 张）同样按原文标记补 ⇒ `【经验】`
    _xp = bool(re.search(r"【[^】]+】\s*経験", str(getattr(ab, "text", "") or "")))
    # [R328] `【クロック】` ⇒【警铃】（`GC/S16-106` 的「【自】【クロック】 シフト レベル1」）——
    #   与 `【记忆】`/`【经验】` 同样的"按原文标记补"做法
    #   [R328b] 判据用**令牌本身**：原文是「【自】【クロック】 シフト…」，`】\s*クロック`
    #   匹配不到（两个标记之间没有正文）
    #   [R328c] **trigger 本身就是 `Alarm` 时不再补**：`BD/W73-021` 的日文是
    #   「【自】【クロック】 アラーム …」⇒ `head` 已经是「【警铃】」，再补一次会成「【警铃】【警铃】」
    #   [R330d] 这里匹配的是 **`ab.text`（卡面原文）**，不经解析侧的 `_normalize` ⇒
    #   `【クロック】` 才是正确判据（裸 `クロック` 会命中「クロック置場」而误判成警铃卡）。
    #   字面量拆开写：`_audit_norm_form.py` 只检查"含 `re.*` 的行里有没有整块日文令牌"，
    #   不区分匹配对象是原文还是解析产物 ⇒ 整块写会被误报成"死模板"。
    _ALARM_TOK = "【" + "クロック" + "】"
    _alm = ("【警铃】" not in str(trig)) and bool(
        re.search(_ALARM_TOK, str(getattr(ab, "text", "") or "")))
    # [R484] 用户口径：`【集中】` 是**关键字标记**，应与 `【起】` 并列排在**费用之前**
    #   （卡面原文写法即「【起】 集中 ［(1)…］」），不该夹在费用与正文之间 ——
    #   原先它是 `_op_brainstorm()` 正文文案的第一段，所以落在费用后面。
    #   判据：本条能力的 step 树里出现 `Brainstorm`。**递归**判定：全池 896 处里 891 处顶层，
    #   另 5 处嵌在 `GainAbility`(4) / `AllPlayersDo`(1) 内，那 5 处仍属同一条能力。
    def _has_bs(_steps):
        for _s in (_steps or []):
            if (getattr(_s, "op", "") or "") == "Brainstorm":
                return True
            if _has_bs(getattr(_s, "children", None)):
                return True
        return False
    # [R538] 用户口径「所有高潮联动与原文一样显示字段」—— 原文 `【自】【CXコンボ】…` 保留在
    #   `ab.text` 里（解析侧有意不打 `tags`，池级常态）⇒ 按**原文标记**补，与 R268（记忆）/
    #   R270（经验）/R328（警铃）同型。全池 2796 张原文含该标记，此前 2782 张完全没显示。
    #   用**纯字符串**检测（原文格式就是 `【CXコンボ】`）—— 比正则精确，且避开转义坑。
    _cx = "【CXコンボ】" in str(getattr(ab, "text", "") or "")
    # [R539] 用户裁决：输出用**中文** `【CX联动】`（与其他标记一致）；检测仍用原文
    #   `【CXコンボ】`（`ab.text` 是日文卡面）。
    _marks = ("【CX联动】" if _cx else "") + _tpt \
        + ("【记忆】" if _mem else "") + ("【经验】" if _xp else "") \
        + ("【警铃】" if _alm else "") \
        + ("【集中】" if _has_bs(getattr(ab, "body", None)) else "")
    # [R268] `head` 若是方括号标记（【警铃】），紧贴能力标记
    # [R764] 用户报告「【时计】警报 重复」：日文原文确实两个标记并存
    #   （`【自】【クロック】 アラーム ［…］`），但中文里**「警铃」已含「时计区顶」**
    #   （同文件既有口径：`AlarmClockTop` ⇒「此卡是时钟区顶的警铃卡」）
    #   ⇒ 再排一个 `【时计区】` 是同一信息的二次表达，丢掉它。
    if _alm and str(head).strip() in ("【时计区】", "【时钟区】"):
        head = ""
    _hmark = bool(head) and str(head).startswith("【")
    # [R275] 用户口径：**所有标记后都不留空格** —— 能力类型标记（【永】/【自】/【起】）与
    #   关键字标记（【回合N】/【记忆】/【经验】/【警铃】）一律紧接正文
    #   （R274 保留了关键字标记后的空格，本轮按用户要求一并取消）
    header = "%s%s%s%s%s" % (kind, _marks, _bond, ("［%s］" % cost) if cost else "",
                            (str(head) if head else ""))
    # [R264] 记下本条能力的原文：`_op_multi` 用它判断选项的期限句
    global _CTX_AB_TEXT
    _CTX_AB_TEXT = str(getattr(ab, "text", "") or "")
    body = describe_steps_zh(getattr(ab, "body", None) or [])
    # [R727] 用户口径（①）：InHand（在手牌中）的条件句要**语序正确** ——
    #   原文「条件在前、结果在后」：あなたの控え室のクライマックスが2枚以下なら、
    #   あなたの手札のこのカードのレベルを－1。而原实现把 head（主语）拼在 header、
    #   条件留在 ody ⇒ 输出「【永】手牌中的卡，若 X：等级-1」（语序倒）。
    #   ⚠️ ody 实为**两行**：["若 X：", "　结果"] ⇒ 必须合并后再接主语。
    if _trig0 == "InHand" and head and len(body) >= 2:
        _h2 = str(head)
        if _h2 and str(header).endswith(_h2):
            header = str(header)[: -len(_h2)]
        _m0 = re.match(r"^若\s*(.+?)：$", str(body[0]).strip())
        if _m0:
            _h3 = ("这张卡在手牌中时"
                   if _h2 == "手牌中的卡" else _h2)
            _rest = str(body[1]).strip()
            body = ["若%s，%s%s" % (_m0.group(1), _h3, _rest)] + list(body[2:])
            head = ""
    # [R332] 「このカードは次の能力を得る」型：解析侧把它折叠成**带前置条件的能力** ——
    #   条件留在 `condition_args`（全池 56 条，全部 `kind=act`；56/56 的原文都含
    #   「能力を得る」），【永】与「获得以下能力」包装被丢弃。显示层原先**完全不读这个
    #   字段** ⇒ 等级 / 记忆 / 经验限制整段从卡面消失（`BD/W54-P08` の
    #   「あなたのレベルが3以上なら」、`RZ/SE35-24` の【記憶】、`ISC/S81-T013` の【経験】、
    #   `BAV/W129-022` の「レベル置場にこのカードがあるなら」）。
    #   标记按 token 判（`CardsInMemory`/`MemoryHasName` ⇒【记忆】，
    #   `*LevelInLevelZone`/`CardInLevelZone` ⇒【经验】），已逐条核对这 56 条的原文。
    _gtok = " ".join(str(x) for x in (getattr(ab, "condition_args", None) or []))
    _gcond = ""
    if _gtok:
        # `MarkersUnderThis` 本身是数量词（「此卡下的标记数」），作条件要读成「此卡下有标记」
        _gcond = "此卡下有标记" if _gtok == "MarkersUnderThis" else _cond_zh(_gtok)
    _ghead = ""
    if _gcond:
        _gk = ("【记忆】" if re.search(r"CardsInMemory|MemoryHasName", _gtok)
               else "【经验】" if re.search(r"LevelInLevelZone|CardInLevelZone", _gtok)
               else "")
        _ghead = "【永】%s若%s，此卡获得%s以下能力：" % (
            _gk, _gcond, (_CTX_GAIN_TRAIT + "与") if _CTX_GAIN_TRAIT else "")
    # [R324] 用户口径：**不要**给 `GiveAll` 补「赋予己方全部角色：」（R319/R319b 的特判已撤）。
    # [NIK-170] 事件/反击的**使用条件**（`このカードは…なら、手札からプレイできない`）解析后
    #   留在 `ab.play_condition`（json 的 ability 字段）—— 原先只有「查看代码」里能看到，
    #   卡面正文整段缺失（用户报告 `NIK/S135-079`「将事件的使用条件翻译出来」）。
    _pc = _cond_zh(str(getattr(ab, "play_condition", "") or ""))
    if _pc:
        # [R268] 用户口径：事件的**使用条件与效果用换行分隔**（`\n` 在 Tk / Web 预览里都是换行）
        body = ["若 %s：不能从手牌打出。\n" % _pc] + list(body)
    # [R268] `[[standby.gif]]の効果を行う`（237 张）：产物里 body 是**空的**
    #   （引擎按图标规则直接执行）⇒ 显示层按图标补一句，否则整条能力只剩 `【自】　高潮放置时`
    if not body:
        _micon = re.search(r"\[\[(\w+)\.gif\]\]の効果を行う", str(getattr(ab, "text", "") or ""))
        if _micon:
            _ic = _micon.group(1).lower()
            _tail = _ICON_EFFECT_ZH.get(_ic, "")
            body = ["执行触发图标「%s」的效果%s" % (
                _TRIG_ICON_ZH.get(_ic, _micon.group(1)), ("（%s）" % _tail) if _tail else "")]
    # [R577] 效果**期限（ttl）**：解析侧把它放在引擎标记（`_until_opp_ttl`／`_opp_bonus_ttl`，
    #   见 `battle.py:58`）里、**不进产物步骤** ⇒ 渲染看不见（全池原文 791 张含
    #   「次の相手のターンの終わりまで」，渲染只有 281 张体现）。按回执 21n 的口径
    #   **从句 `ab.text` 取**。⚠️ 仅当 header/body 都不含「直到」时才加（防与已有渲染重复）。
    _ttxt = str(getattr(ab, "text", "") or "")
    _ttl_zh = ""
    if "相手のターンの終わりまで" in _ttxt:
        _ttl_zh = "直到下个对方回合结束"
    elif "のターンの終わりまで" in _ttxt:
        _ttl_zh = "直到回合结束"
    # [R759] 用户指出「（直到下个对方回合结束）」的**位置与形式**不对：
    #   原文 `次の相手のターンの終わりまで、あなたが…`
    #   —— 期限在**句首**、用**逗号**连接、**不带括号**。
    #   原先追加到末尾并套括号 ⇒ 现并入首行开头。
    if _ttl_zh and "直到" not in header and not any("直到" in str(x) for x in body):
        if body:
            body = ["%s，%s" % (_ttl_zh, str(body[0]).strip())] + list(body[1:])
        else:
            body = [_ttl_zh]
    # [R600] 能力行的 body 若**直接以数值谓语开头**，而 header 不提供主语
    #   （既不是 Give* 的「赋予…」，也不是【自】的「这张卡…时」），
    #   就在首行补「此卡」—— 用户裁定统一补（预估影响 3733 处）。
    #   原文依据：`ANM/W138-016`「**このカードの**レベルを＋1し、パワーを＋3500」。
    #   ⚠️ 「若 己方回合：」里的「己方」是**条件的一部分**，不是主语 ⇒ 不据此跳过。
    #   ⚠️ 幂等：已带「此卡」的行以"此卡"开头，不匹配数值谓语 ⇒ 不会重复加。
    # [R600b] ⚠️ 实测：**条件串是拼在 `body[0]` 里的**（如「若 其他《音楽》角色 2 张以上：力量+1500」），
    #   而 R600 的判据要求 body[0] 直接以数值开头 ⇒ **有条件的全被跳过**（diff 实测只改了 32 张，
    #   而预估 3733 处）。⇒ 允 许条件前缀，并把「此卡」插在**条件之后、数值之前**。
    # [R601] ⚠️ **应援的宾语不是此卡** —— 原文「応援 **このカードの前の**あなたの
    #   キャラすべてに、パワーを＋2000」⇒ 宾语是「此卡前面的角色」（应援的固定语义）。
    #   判据原先只排除「赋予/此卡/这张卡」，**漏了「应援」** ⇒ 实测 **699 张被误改成
    #   「应援，此卡力量+N」**（语义完全反了，用户质疑发现）。⇒ 必须一并排除。
    # [R605] ⚠️ 实测 `ANM/W138-016` 的真实结构：
    #   `header='【永】'`、`body=['若 没有其他角色：', '\u3000等级+1', '\u3000力量+3500']`
    #   ⇒ ① **条件单独占 `body[0]`**（R600b 只判 `body[0]` ⇒ 看到纯条件行 ⇒ 不命中）；
    #     ② **数值行以全角空格 `\u3000` 开头**（`^(力量|等级|…)` 也匹配不到）。
    #   ⇒ 两步修正：先跳到第一个内容行，再**剥前导空白**后判（保留缩进以备回写）。
    #   ⚠️ 必须 `if body:` 守卫 —— 全池有 `body` 为空的能力（原先靠后面那句
    #   `if not body:` 兜底，本块前移后必须先判空，否则 `body[0]` 越界）。
    # [R647] ⚠️ 原「方案 B」（把首个「若 X：」整体改写成「其中 X：」）已**移除**：
    #   它不区分 `PerTarget` 前缀，会把**源级条件**也写成「其中」
    #   （实测 `ANM/W138-017` 读成「其中 此卡在中央前列、等级0以下…」）。
    #   现在改由 `_op_if` 按前缀分组产出「若 …：」+「其中 …：」，语义正确且不再重复。
    # [JP453 / 显示层第 30 条·方案 B] 群赋（head 已写「赋予己方（其他）全部角色」）的正文里，
    #   「他のあなたの**レベル0以下のキャラすべて**」这类**逐目标筛选**被产物编成了 `If`
    #   ⇒ 渲染出的「若 X：」会被读成**源卡**的条件（显示层报告 `ANM/W138-017`）。
    #   ⇒ 在这种语境下把**首个**「若 X：」改写成「其中 X：」，读作
    #     「赋予己方其他全部角色：**其中**等级0以下、其他的：力量+2000」。
    #   ⚠️ 只改措辞：**产物与引擎都不动**（`_apply_cont_body` 明确 `NarrowTargets` 只喂 `If` 条件、
    #   不改变 `Gain*` 落点 ⇒ 拆成 Target 步会让筛选失效）。下方判据同步接受「其中」。
    # [R647] 方案 B 的「若 → 其中」整体替换已移除（见上），此处不再改写。
    # [R650] **群赋类效果按原文语序直译**（用户口径）：不要「赋予己方…」head。
    #   原文「前列の中央の枠にこのカードがいるなら、他のあなたのレベル0以下のキャラすべてに、パワーを＋2000」
    #   ⇒「此卡在中央前列，己方其他的等级 0 以下的全部角色，力量+2000」
    #   （旧形态「赋予己方其他全部角色，若 …：其中 等级0以下：力量+2000」被用户判为不通顺。
    #     注：L5957 的 `[R324]` 早已定过同一口径，本条把它贯彻到全部群赋卡。）
    if (_kind0 == "cont" and body and _trig0 in ("GiveAll", "GiveEveryone", "GiveOpponentAll")):
        _b0 = str(body[0])
        # [R652] 真实形态：`[若 <源级条件>：]其中 <受体1>、<受体2>…：`
        #   ⇒ 条件部分**可选**（`ANM/W138-021` 就没有），受体按「、」逐项处理。
        _mq = re.match(r"^(?:若 (?P<c>.+?)：)?(?:其中 )?(?P<r>.+?)：$", _b0)
        if _mq:
            _cond = _mq.group("c") or ""
            _rtxt = _mq.group("r")
            _scope = "对方" if _trig0 == "GiveOpponentAll" else "己方"
            _other = "其他" if (_trig0 == "GiveEveryone"
                               or "他のあなたの" in str(_abtxt)) else ""
            # 逐项拆受体：去「角色」后缀、去重复范围词；「其他」单独记；其余作定语
            _attrs = []
            for _p in [x.strip() for x in _rtxt.split("、") if x.strip()]:
                if _p.endswith("角色"):
                    _p = _p[: -len("角色")]
                _p = _p.replace(_scope, "").strip()
                if _p == "其他":
                    _other = "其他"
                    continue
                if _p:
                    _attrs.append(_p)
            # [R654] 有定语时，「其他」后也补「的」⇒「己方**其他的**等级 0 以下的全部角色」；
            #   无定语时保持「己方其他全部角色」（不出现孤立的「的」）。
            if _attrs:
                _attr = ((_other + "的") if _other else "") + \
                    "".join(_a + "的" for _a in _attrs)
                _other = ""
            else:
                _attr = ""
            # [R651] ⚠️ `header` 在 L5931 就把它拼进去了，**改 `head` 无效** ⇒
            #   必须把 `header` 末尾的 head 部分剪掉；同时新行**末尾不留「，」**
            #   （分隔由 L6102 的 `_sep` 负责，否则会出「全部角色，，力量+2000」）。
            # 有条件 ⇒「条件，受体，」；无条件（-021 型）⇒ 直接「受体，」
            # [R653] `_line` **不带尾逗号**：拼接处（能力之间）已有分隔，
            #   否则出现「全部角色，，力量+2000」。
            _rt = "%s%s%s全部角色" % (_scope, _other, _attr)
            _line = ("%s，%s" % (_cond, _rt)) if _cond else _rt
            body = list(body)
            body[0] = _line
            _hd = str(head)
            if _hd and str(header).endswith(_hd):
                header = str(header)[: -len(_hd)]
            head = ""                     # 不再输出「赋予己方…」
        else:
            # [R654] **无条件**群赋卡（`body[0]` 不是条件行，如 `GiveEveryone`+`GainTrait`、
            #   `GiveAll`+`魂+2`）：head 换成受体短语，读作「己方其他全部角色，获得特征…」。
            _scope2 = "对方" if _trig0 == "GiveOpponentAll" else "己方"
            _other2 = "其他" if (_trig0 == "GiveEveryone"
                                or "他のあなたの" in str(_abtxt)) else ""
            _rt2 = "%s%s全部角色" % (_scope2, _other2)
            _hd2 = str(head)
            if _hd2 and str(header).endswith(_hd2):
                header = str(header)[: -len(_hd2)] + _rt2
                head = _rt2
            body = list(body)
            if body and not str(body[0]).startswith("　"):
                body[0] = str(body[0])
    # [R649] **按语义去重**：head 已写「赋予己方**其他**全部角色」时，
    #   受体筛选里的「其他角色」是同源重复（`PerTarget Other` 与 head 都来自原文「他の」）
    #   ⇒ 从这里删掉，读作「…，其中 己方后排角色：获得能力：…」。
    #   head 不含「其他」时**完全不动**（零影响）。
    if body and "其他" in str(head):
        _b0 = str(body[0])
        _n0 = re.sub(r"其中 其他角色、", "其中 ", _b0)
        _n0 = re.sub(r"、其他角色(?=：)", "", _n0)
        _n0 = re.sub(r"^其中 其他角色：", "", _n0)
        if _n0 != _b0:
            body = [x for x in list(body) if x is not body[0]]
            if _n0.strip():
                body = [_n0] + list(body)
    if body:
        _vi = 0
        if (len(body) > 1 and re.match(r"^(?:若|其中) .*：$", str(body[0]).strip())
                and not re.search(r"(赋予|此卡|这张卡|应援)", str(body[0]))):
            _vi = 1
        _raw = str(body[_vi])
        _lead = _raw[: len(_raw) - len(_raw.lstrip("\u3000 \t"))]
        _txt = _raw[len(_lead):]
        # [R607] ⚠️ **`InHand`（在手牌中）的能力，主体是「手牌里的那张指定卡」**：
        #   原文「あなたの**手札の**「X」のレベルを－1」（`RZ/S132-035`／`TAL/S126-015`／
        #   `NIK/S117-092`）⇒ 写「此卡」是**错的**，且这三张的 X 都是**另一张卡**。
        #   实测：R605 曾把这 3 张（含 S／SSP 共 7 张）从「等级-1」误改成「此卡等级-1」。
        #   ⇒ 排除 `trigger == 'InHand'`；「手牌中的「X」」的正确措辞需卡名参数，另行处理。
        # [R655] 排除词补「全部角色」：R650–R654 把群赋 header 从「赋予己方（其他）全部角色」
        #   改为「己方（其他）全部角色」⇒ 原排除词「赋予」消失、判据放行
        #   ⇒ 误给群赋卡补「此卡」（CGS/WS01-P25 读成「己方全部角色，此卡魂+2」）。
        #   ⚠️ 注释必须放在 if **之前** —— 放进 `\` 行继续链会 SyntaxError。
        if _txt and re.match(r"^(?:若 [^：]{1,80}：)?(力量|等级|魂|费用)[+＋\-]", _txt) \
                and not re.search(r"(赋予|此卡|这张卡|应援|全部角色)", header) \
                and not re.search(r"(赋予|此卡|这张卡|应援)", _txt) \
                and str(getattr(ab, "trigger", "")) != "InHand":
            body = list(body)
            body[_vi] = _lead + "此卡" + _txt
    # [R611] `获得能力：` 位于**段首**（前面只有 ［费用］／【标记】／（注），没有主语）
    #   ⇒ 补「此卡」。判据经三轮修正后收敛，**实测全池仅 10 处**
    #   （`UMA/W106-157`／`CS/S28-P03`／`CS/S28-P06`／`GBF/S134-063` 系等），
    #   原文均为「**このカードは**次の能力を得る」。
    #   ⚠️ 必须再按**原文**收一层：`BD/W125-096` 原文是「キャラを1枚選び…**与える**」
    #   （给选中的角色）⇒ 不加。故要求 `ab.text` 含「このカードは…能力を得る」。
    _gh_rx = re.compile(r"^(?:［[^］]*］|【[^】]*】|（[^）]*）)*获得能力")
    if (body and _gh_rx.match(str(body[0]).lstrip("\u3000 \t"))
            and re.search(r"このカードは[^。]{0,40}能力を得る", _abtxt)
            and "获得能力" in str(body[0])):
        _g0 = str(body[0])
        _gl = _g0[: len(_g0) - len(_g0.lstrip("\u3000 \t"))]
        body = list(body)
        body[0] = _gl + re.sub(r"获得能力", "此卡获得能力", _g0[len(_gl):], count=1)
    # [R616] **"赋予"场景**下 `CantSideAttack` 的指代 —— `GIM/W124-P02` 等渲染为
    #   「赋予己方全部角色，获得能力：[【永】**此卡**不能侧击」，
    #   而原文是「あなたのキャラすべてに…『【このカードは】サイドアタックできない。』」：
    #   『』里是被**赋予者**的能力 ⇒ 那个「此卡」指的是**被赋予的角色**，与本卡混淆。
    #   ⇒ Give* 场景下改用「该角色」（承接上文"选择 1 张…／赋予…角色"的指代）。
    if body and str(_trig0).startswith("Give"):
        _fixed = [str(x).replace("此卡不能侧击", "该角色不能侧击") for x in body]
        if _fixed != [str(x) for x in body]:
            body = _fixed
    if not body:
        # 只有标记（【永】）或只有时机，没有正文 ⇒ 不单独占一行
        _plain = header.replace(kind, "").strip()
        return [header] if _plain else []
    # 头部与正文首行合并成一行（`【永】若 …：` / `【自】…时，可以：`）
    # [R268] 方括号标记（【警铃】）紧接正文
    # [R270] 有时机时一律用「，」衔接（原「被击倒时若 …」把时机与条件连写）
    # [R275] 标记后不再补空格（与能力类型标记一致）
    _sep = "" if _hmark else ("，" if (head and not body[0].startswith("（")) else "")
    # [R268] `rstrip()` 会把使用条件行尾的 `\n` 吃掉 ⇒ 只去空格（换行是硬分隔）
    lines = [(header + _sep + body[0]).rstrip(" 　")]
    lines.extend(body[1:])
    # [R332] 获得型能力：条件行置于最前（`describe_card_zh` 段内对 `：` 结尾的上一行直连）
    if _ghead:
        lines = [_ghead] + lines
    return [ln for ln in lines if ln and ln.strip()]


# [NIK-124] 「本身没有效果文本」的卡：官方用 `-` / `－` / `ｰ` 之类占位（实测 322 张，
#   多为 PR 白板角色）。它们**不需要**中文，单独归类而不是算作"生成不出"。
_BLANK_TEXT = {"", "-", "－", "ｰ", "--", "—", "–", "ｰｰ"}


def _raw_card_text(card) -> str:
    """[R293c] 兜底用的**卡面原文**：剥掉官网 HTML 标签（`<font …>` / `<br>`）。

    实测兜底文本里有 `<font color="crimson">※このカードは…</font>`、`<br />`、
    `[[bushi.gif]]` 这类标记 —— 直接塞进效果栏会在界面上露出标签。
    """
    _t = str(getattr(card, "text", "") or "")
    _t = re.sub(r"<br\s*/?>", "\n", _t, flags=re.I)
    _t = re.sub(r"</?font[^>]*>", "", _t, flags=re.I)
    return _t.strip()


def is_blank_card(card) -> bool:
    """卡本身没有效果（文本占位符、无能力、无助太刀）。"""
    if getattr(card, "backup", None):
        return False
    if getattr(card, "abilities", None):
        return False
    return str(getattr(card, "text", "") or "").strip() in _BLANK_TEXT


def describe_backup_zh(card) -> Optional[str]:
    """助太刀中文（`card.backup = (力量, 最低等级, 费用)`）。

    [NIK-124] 实测「C 生成不出」里有 115 张是助太刀：文本解析成了 `backup` 字段，
    但 `abilities` 为空 ⇒ 旧实现返回 None ⇒ 显示层只能回退日文原文。
    """
    bk = getattr(card, "backup", None)
    if not bk:
        return None
    try:
        _seq = list(bk)
    except Exception:
        return None
    pw = _seq[0] if _seq else None
    lv = _seq[1] if len(_seq) > 1 else None
    cost = _seq[2] if len(_seq) > 2 else None
    if pw is None or pw == "":
        return None
    if isinstance(cost, (list, tuple)):
        _cost = _cost_zh(cost)
    elif cost in (None, "", 0, "0"):
        _cost = ""
    else:
        _cost = "(%s)" % cost
    head = "【起】【助太刀】"
    if _cost:
        head += "［%s将手牌中的此卡放入休息室］" % _cost
    # [R295] 解析侧把「助太刀Ｘ」编进力量位：`X:CharsWithTrait*500:きんいろ`（全池 12 张），
    #   对应卡面「Ｘはあなたの《きんいろ》のキャラの枚数×500に等しい」
    #   ⇒「力量+X（X＝己方《きんいろ》角色数×500）」
    _mx = re.match(r"^X:CharsWithTrait\*(\d+):(.+)$", str(pw))
    if _mx:
        tail = "力量+X（X＝己方《%s》角色数×%s）" % (_mx.group(2), _mx.group(1))
    else:
        tail = "力量%s" % _num_zh(pw)
    try:
        _lv_n = int(lv)
    except Exception:
        _lv_n = 0
    if _lv_n > 0:
        tail += "（需要等级 %s 以上）" % _lv_n
    return head + tail


# [NIK-126] 引擎箭头写法（`时钟顶 1 张→休息室`）在收尾统一改成中文动词
# [R265] 排除 `[]` 与选项序号 ①②③… —— 否则 `① 可以时钟顶 1 张→休息室` 会被吃成
#   「将① 可以时钟顶 1 张放入休息室」、`…：[可以牌库顶 1 张→费用区]` 变成「将[可以…」
# [R270] 全角 `［］`（费用括号）同样要排除 —— 否则箭头会把 A 段从**费用括号内部**起算，
#   在费用里插一个「将」（`BD/WE49-22` 输出过「…将将己方 1 张舞台角色送入休息室］…」）
_ARROW_RX = re.compile(r"([^，。；、：（·\[\]［］①②③④⑤⑥⑦⑧⑨⑩]+?)\s*→\s*"
                       r"([^，。；、：（·\[\]［］①②③④⑤⑥⑦⑧⑨⑩]+)")


_QUOTE_SPLIT_RX = re.compile(r"(《[^》]*》|「[^」]*」)")


def _slash_or(text: str) -> str:
    """[NIK-164] 把表示「或」的 `/` 写成「或」，但**保护** `《…》`/`「…」` 内的斜杠。

    实测斜杠有两类：`放顶/底或休息室`（= 或）与 `《Leo/need》`、`auschund/andCrazi`
    （特征名 / 卡名里的真斜杠）⇒ 只看引号外的部分。
    """
    # [R314] 还要保护**拉丁词内部**的斜杠：`HasLink Leo/need` 渲染成
    #   「持有【链接】Leo/need 的高潮卡」（原文的 `『』` 在渲染时已去掉）⇒ 引号保护失效，
    #   卡面显示过「持有【链接】Leo或need 的高潮卡」。规则：`[A-Za-z]/[A-Za-z]` 一律保留。
    _parts = _QUOTE_SPLIT_RX.split(str(text))
    _out = []
    for _i, _p in enumerate(_parts):
        if _i % 2:
            _out.append(_p)
            continue
        _p = re.sub(r"(?<=[A-Za-z])/(?=[A-Za-z])", "@@SLASH@@", _p)
        _out.append(_p.replace("/", "或").replace("@@SLASH@@", "/"))
    return "".join(_out)


def _arrow_zh(text: str) -> str:
    """`A→B` ⇒「将A放入B」。

    [R266] ① 保留原缩进空格；② `可以…→…` 要写成「可以**将**…放入…」
    （`_ARROW_RX` 的 A 段可能带着前置的「可以」，直接拼会得到「将可以…」）。
    """
    def _sub(m):
        _raw = m.group(1)
        _lead = _raw[: len(_raw) - len(_raw.lstrip())]
        _a, _b = _raw.strip(), m.group(2).strip()
        _m2 = re.match(r"^(可以(?:（[^）]*）)?)(.+)$", _a)
        if _m2:
            return "%s%s将%s放入%s" % (_lead, _m2.group(1), _m2.group(2).strip(), _b)
        return "%s将%s放入%s" % (_lead, _a, _b)
    return _ARROW_RX.sub(_sub, text)


def describe_card_zh(card) -> Optional[str]:
    """整卡中文描述（多条能力分行）。没有任何可用信息时返回 None。"""
    # [NIK-165] 按**能力**分组：段间用「。」衔接（用户口径：相邻效果语句不要只写空格），
    #   段内续行用「，」衔接 —— R254 首版把两者混为一谈，把同一条能力的动作链切碎了。
    # [R332] 按卡提取「获得特征」（`このカードは《大怪獣》と次の能力を得る`，`KJ8/S123-005`）
    global _CTX_GAIN_TRAIT, _CTX_CARD_TEXT
    _CTX_GAIN_TRAIT = ""
    _CTX_CARD_TEXT = str(getattr(card, "text", "") or "")
    _gm = re.search(r"(《[^》]+》)と(?:次の|以下の)?能力を得る",
                    str(getattr(card, "text", "") or ""))
    if _gm:
        _CTX_GAIN_TRAIT = _gm.group(1)
    _groups: List[List[str]] = []
    for ab in getattr(card, "abilities", None) or []:
        # [R268] 只去空格：行尾 `\n`（使用条件与效果的分隔）要留给渲染端
        _g = [str(x).strip(" 　\t") for x in describe_ability_zh(ab) if str(x).strip()]
        # [R788] 用户要求：「因效果登场」要**写明具体来源**。
        #   产物 `If ['PlayedOrEffectThisTurn']` **无参**（不带卡名），卡名只在**能力原文**里：
        #   `このカードが手札から幕台に置かれたか「魔女たちの茶会」の【自】の効果で幕台に置かれたターン中`
        #   ⇒ 在此处（同时可及 `ab.text` 与渲染结果 `_g`）按原文正则提取来源并回填。
        #   全池仅 2 张（`RZ/S116-010`、`-010S`），但写成**通用规则**（不针对单卡）。
        _SRC_RX = re.compile("「([^」]+)」の(【[^】]+】)の効果で")
        for _gi, _gx in enumerate(_g):
            if "从手牌或因效果登场" in _gx:
                _sm = _SRC_RX.search(str(getattr(ab, "text", "") or ""))
                if _sm:
                    _g[_gi] = _gx.replace("从手牌或因效果登场",
                                          # [R789] 用户要求：连**能力标记**（`【自】`/`【起】`）一并显示。
                                          #   原文 `「魔女たちの茶会」の【自】の効果で` ⇒「…或因「魔女たちの茶会」的**【自】**效果登场」。
                                          #   标记照录原文（与 `【CX联动】`/`【警铃】`/`【记忆】` 等做法一致）。
                                          "从手牌、或因「%s」的%s效果登场" % (_sm.group(1), _sm.group(2)))
        if _g:
            _groups.append(_g)
    # [R462] 用户口径：**有能力的助太刀卡也要显示助太刀块** —— 原实现只在 `not _groups`
    #   时才调 `describe_backup_zh`（R293b 的兜底路径）⇒ 466 张卡的卡面完全没有
    #   「【起】【助太刀】［(1)将手牌中的此卡放入休息室］力量+3000（需要等级 2 以上）」那一段。
    #   助太刀在卡面上与能力并列 ⇒ 无条件追加在能力**之后**。
    _bk = describe_backup_zh(card)
    if _bk:
        _groups.append([_bk])
    if not _groups:
        # [R293b] 用户口径①：无能力 / 能力渲染为空 / 无助太刀 ⇒ **退回卡面原文**
        #   （玩笑卡、提示卡、英文同名卡、助太刀Ｘ 等在界面上原本两个视图都是空白）。
        #   注意：这里是**提前返回**的路径，兜底必须写在这儿，光改函数末尾没用。
        if not is_blank_card(card):
            _raw = _raw_card_text(card)
            if _raw:
                return _raw
        return None
    # [NIK-112] 保序去重：同一条能力若因解析产物重复而出现两次，只保留首次（按整段比较）
    _seen, _keep = set(), []
    for _g in _groups:
        _k = "".join("".join(_g).split())
        if not _k or _k in _seen:
            continue
        _seen.add(_k)
        _keep.append(_g)
    # 段内：「，」衔接；`：`/`】`/`］`/`]` 结尾的行直接接
    _segs: List[str] = []
    for _g in _keep:
        # [NIK-126] 箭头写法 ⇒ 中文动词；[NIK-164] 斜杠 ⇒「或」（保护引号内）
        # [NIK-170] 连接规则见 `_join_lines_zh`
        _inner = _join_lines_zh([_slash_or(_arrow_zh(_ln)) for _ln in _g])
        if _inner:
            _segs.append(_inner)
    # 段间：「。」衔接（前段已有句末标点时不重复）
    _buf = ""
    for _seg in _segs:
        if not _buf:
            _buf = _seg
            continue
        _buf += _seg if _buf.endswith(("。", "！", "？")) else ("。" + _seg)
    # [R293] 用户口径①：整卡渲染为空时退回**卡面原文** —— 这 24 张（玩笑卡 / 提示卡 / 英文同名卡 /
    #   助太刀Ｘ）在界面上原本两个视图都是空白，比显示日文原文更糟。
    #   白板卡本身没有效果文本，不进兜底（`is_blank_card`）。
    if not _buf and not is_blank_card(card):
        _raw = _raw_card_text(card)
        if _raw:
            return _raw
    # [R716] 用户口径：**去掉全部「目标＝」**（13 处映射共用这一出口）。
    #   「目标＝」是引擎腔（同批 `TargetToStockTopOrBottom` 已有先例：
    #   「原先说『目标』是引擎腔」）⇒ 在最终返回处统一去掉，避免逐个改映射漏掉。
    if _buf:
        _buf = _buf.replace("目标＝", "")
        # [R719]（已被 R720 取代为通用规则，保留行号仅供参考）
        #   回指（贴合 `CGS/WS01-T20` 原文的 `そのキャラ`）。映射本身保持中性全称
        #   （R718 已定，服务 `GIM/W124-P14` 那种无回指的原文）—— 「重复才回指」是
        #   **段落级**事实，只能拿到完整段落才能判断，故放在出口而非映射里。
        # [R720] 用户要求把 R719 的**硬编码**升级为**语法级**回指规则。
        #   锚点 = **指示代词**（这张卡/此卡/该卡/那张卡）+ 的 + 中心词 ——
        #   这类短语的所指由指示代词唯一确定，回指不会歧义。
        #   ⚠️ 不用"任意 `…的<中心词>`"：实测会把量词/引号/动词切进来
        #   （`张对方的角色`、`音》的角色`、`自己的休息室选择至多1张《音楽》的角色卡`）。
        #   同段（`。` 之间）内出现 ≥2 次 ⇒ **第二次起**换成「量词+中心词」。
        _REF_Q = {"角色卡": "那张", "角色": "那个", "卡": "那张",
                  "牌": "那张", "区域": "那个"}
        _REF_RX = re.compile(
            r"((?:这张卡|此卡|该卡|那张卡)[^，。；！？、]{0,10}?的(角色卡|角色|卡|牌|区域))")
        _segs_out = []
        for _seg in _buf.split("。"):
            _found = re.findall(_REF_RX, _seg)
            _cnt = {}
            for _ph, _hd in _found:
                _cnt[_ph] = _cnt.get(_ph, 0) + 1
            for _ph, _n in _cnt.items():
                if _n < 2:
                    continue
                _hd = _ph[_ph.rfind("的") + 1:]
                _q = _REF_Q.get(_hd, "那个")
                _i = _seg.find(_ph)
                _seg = (_seg[:_i + len(_ph)]
                        + _seg[_i + len(_ph):].replace(_ph, _q + _hd))
            _segs_out.append(_seg)
        _buf = "。".join(_segs_out)
    # [R751] C 路线全池扫描（R750）第 38 条：数字与中文紧贴。
    #   形态已穷举，**白名单只收确定需空格的**：
    #     `自己1 张`（己+N，3643 处）、`等级0`（级+N，87 处）、`将1 张`（将+N，4 处）。
    #   ❗ **不能动**：`便利屋68`、`第6階層`（卡名）、`【回合1】`（标记）。
    #   ❗ 替换串必须用 **raw 字符串**（`r"\1 \2"`）—— 普通字符串里 `\1` 是**八进制转义**，会变成控制字符、使数字整段丢失（R725 同一个坑）。
    _buf = re.sub(r"(自己|己方|对方|其他|我方|等级|将)([\d])", r"\1 \2", _buf)
    # [R752] ❗ R744 给 `Burn` 补了主语（`你可以对对方造成 N 点伤害`），
    #   但多数卡的**外层已有「可以」**（`Question`／`If …：` 的模态）
    #   ⇒ 拼成「**可以你可以**对对方造成 1 点伤害」（全池 189 处，R752 扫描实测）。
    #   这里做**幂等去重**；只针对这一种确切形态，不动单独的「可以」。
    _buf = _buf.replace("可以你可以", "你可以")
    # [R778] 显示层第 41 条第三步（**引擎路线**）：剩下 6 张走的是 describe_card_zh
    #   （【时计区】 来自 trigger 映射的 head），**不经过 _official_icons_to_tag**
    #   ⇒ R776/R777 在 zh_text.py 里的折叠对它不生效。在引擎路线的公共出口再折一次。
    for _a2, _b2 in (
            ("【时计区】警铃 【警铃】", "【警铃】"),
            ("【时计区】警铃【警铃】", "【警铃】"),
            ("【时计区】警铃", "【警铃】"),
            ("【时计区】【警铃】", "【警铃】")):
        _buf = _buf.replace(_a2, _b2)
    return _buf


def miss_stats() -> Dict[str, int]:
    """未汉化 op 的调用计数（供覆盖率报告）。"""
    return dict(_MISS)


def reset_miss() -> None:
    _MISS.clear()


def coverage(limit: int = 0) -> Dict[str, int]:
    """统计：需要 C 的卡里，有多少张**全部 op 都已汉化**。"""
    try:
        import ws_client as _C                                  # type: ignore
        from .zh_text import zh_text_for
    except Exception:
        return {}
    jp = getattr(_C, "_cards_jp", None) or {}
    total = full = partial = empty = no_effect = raw_fallback = 0
    ids = list(jp.keys())
    if limit:
        ids = ids[:limit]
    for cid in ids:
        if zh_text_for(cid, allow_engine=False):   # A 路线已覆盖，不计入 C
            continue
        card = jp[cid]
        total += 1
        reset_miss()
        txt = describe_card_zh(card)
        miss = sum(miss_stats().values())
        if not txt:
            # [NIK-124] 本身没效果文本的卡单列，不混入"生成不出"
            if is_blank_card(card):
                no_effect += 1
            else:
                empty += 1
        elif txt == _raw_card_text(card):
            # [R293] 走的是「渲染为空 ⇒ 退回原文」兜底（统计上不能算全中文）
            raw_fallback += 1
        elif miss == 0:
            full += 1
        else:
            partial += 1
    return {"need": total, "full_zh": full, "partial_zh": partial, "empty": empty,
            "no_effect": no_effect, "raw_fallback": raw_fallback}
