# WS-Game 引擎参考：op / 条件 / 位置

> `_audit_ops.py` 自动生成。分派点采集自 `ws/effects.py` + `ws/abilities.py` 全文件（`op`／`st.op`／费用 token `t` 三种变量形态）；AI 侧 `ai.py` 只读 op、不实现，不计入。

| 项 | 数量 |
| --- | --- |
| 卡池卡数 | 16466 |
| 引擎 op：有动作实现 | 720（卡池用到 487） |
| 引擎 op：空实现/忽略标记 | 46（卡池用到 18） |
| 真冗余 op：有实现但卡池从未产生 | 233 |
| **幽灵 op：卡池产生但引擎源码无此字符串** | **1** |
| 引擎条件（`_eval`） | 257（卡池用到 170） |
| **幽灵条件：卡池产生但 `_eval` 无该词** | **1** |

判定口径：**冗余** = 引擎有实现但 16466 张卡从不产生（多半是预留/其它语言/兜底，删除前须逐个确认）；**幽灵** = 卡池会产生但引擎源码里连字符串都没有 ⇒ 最可能是静默失效，优先排查。

## 一、有动作实现的 op（按用途分类，附源码注释）

### 条件与流程（16）
- `Else`  ×35
- `EndMainPhase`  —— メインフェイズを終了しアンコールステップに進む（RZ/S132-047【起】等）： 设玩家级标记，tkui/ai 的 do_main_pha  ×2
- `EndOfTurnBackToMarker`  —— ターンの終わりに、そのキャラをこのカードの下にマーカーとして表向きに置いてよい  ×7
- `EndOfTurnMemoryTarget`  —— ターンの終わりに、目標→思い出  ×12
- `EndOfTurnWR`  —— ターンの終わりに、目標→控え室（151 アイマス W41）  ×4
- `EndTurnReturn`  —— ターンの終わりに、そのキャラを控え室に置く（临时登场/换装，BD/W125-091 等）： 调度到 EndOfMyTurn 把目标（或最近放  ×2
- `If`  ×16157
- `IfHasTarget`  —— 有目标（选卡成功）才执行子块；否则走 Else  ×147
- `IfTarget`  ×881
- `Repeat`  ×154
- `RepeatCostUpToN`  —— コスト（このカードの下のマーカー1枚→控え室）を最大 N 回まで追加払い、払うたびに children 実行 （UMA/W106-108 等  ×2
- `RepeatEveryBackRowTrait`  —— 他のあなたの後列の、《X》(か《Y》)?のキャラN枚につき、次の行動を行う （Sks/W62-023、Ssy/W123-050 等）：次数   ×3
- `RepeatEveryN`  —— あなたの《X》のキャラN枚につき、次の行動を行う『…』（SE53-12）： 次数 = 己方该特征角色数 // N（不足一组则 0）  ×5
- `SetRzCenterLock`  —— RZ/S68-047：直到对方回合终，所有玩家不能把卡放到前列中央枠（0-2）  ×1
- `SetRzProtectLv1`  —— RZ/S68-054：直到对方回合终，所有玩家不受对方角色【自】效果≤1伤害  ×2
- `SetXValue`  ×1586

### 数值与属性（48）
- `AddAliasToTargets`  —— カード名は「X」としても扱う（改名：目标卡 alias 追加，NameEquals/名判定生效；RZ/S46-034）  ×1
- `AddSelfToTargets`  ×26
- `AddToOtherCardsTriggerIcon`  —— grant a trigger icon to every card of yours (in all zones) matching co  ×14
- `ApplyEffectToPlayerUntil`  —— 次の相手のターンの終わりまで、相手は…（如 舞台にいるキャラの【起】を使えない）  ×3
- `AttackLimitSelfThisTurn`  —— そのターン中、あなたはN回目以降のアタックができない（OVL/S99-036、PJS/S91-011、 THP/S130-090 等）：本回  ×7
- `ClearAllExceptSelf`  —— このカード以外のすべてのプレイヤーのキャラすべてを、控え室に置いてよい（双方除自身外清场）  ×7
- `ClearOpponentFrontLevelLte`  —— 相手の前列のレベルN以下のキャラすべてを、控え室に置く（OVL/S62-T17 等）  ×3
- `ClearStageKeepSource`  —— このカード以外のすべてのプレイヤーのキャラすべてを、控え室に置く （BAV/W112-041/041SP 多选一能力的选项①）。 ⚠ 逐行镜  ×2
- `ClearTargets`  ×9
- `CopyTraitFromTarget`  —— 相手のキャラ1枚の特徴1つ選び、そのターン中このカードはその特徴を得る （IMC/W43-011 市原仁奈：per-instance _ga  ×1
- `GainAbility`  ×2001
- `GainAbilitySelf`  —— このカードに能力を付与（条件成立时「そのターン中、このカードは次の 能力を得る『…』」）：把『…』内嵌套能力重新解析后挂到 source 的  ×20
- `GainAbilityTarget`  —— 選んだキャラに次の能力を与える『…』（そのターン中/次の相手ターン終わり まで）：把『…』内嵌套能力重新解析，执行 GainEffect 挂  ×110
- `GainActFromTraitChars`  —— 自分の、《A》か《B》のキャラの【起】を1つ選び、そのターン中、このカードはその【起】を得る （Smi/W62-018）。候选 = 己方舞台  ×1
- `GainColor`  ×51
- `GainContColor`  ×4
- `GainEffect`  —— nested ability granted to the fixed target (or self); stored on the ho  ×2598
- `GainLevel`  ×200
- `GainMarkerColors`  —— このカードはこのカードの下の表向きのマーカーすべての色を得る（永）  ×4
- `GainName`  —— 获得名字：此卡额外视为该名字（NameEquals/NameContains 命中）  ×12
- `GainNameTarget`  —— 给当前目标卡加名字（群体改名，238 SMP/W60-036）  ×1
- `GainPower`  ×11282
- `GainPowerTargeted`  —— 对刚放置的卡加攻（手札名→原位+跨回合パワー；SBY/W114-082 等）  ×10
- `GainSoul`  ×2385
- `GainSpecialEffect`  —— e.g. CannotUseBackup / CannotUseEvents: mark the source for checks 側击禁  ×731
- `GainTrait`  ×90
- `InheritMarkers`  —— 継承：他の己方登场时，此卡+マーカー1枚まで→新卡下，残りマーカー→控室（548 W137-041/045）  ×73
- `LoseChosenTrait`  —— 相手のキャラすべては、そのターン中、選んだ特徴をすべて失う（548 W137-092）  ×2
- `LoseCost`  —— 手札コスト調整 cont：带名形态（['名', n]，源在场上作用于手牌指定名卡， OVL/S99-032 减「黒い仔山羊」等）由 Game  ×11
- `LoseLevel`  ×727
- `LoseLevelInHand`  —— あなたの手札のこのカードのレベルを-N（cont 样式级：直接减 level_bonus， can_play_card 经 CardInst  ×2
- `LosePower`  ×34
- `LoseSoul`  ×25
- `LoseTrait`  ×3
- `LoseTraitAllByName`  —— 他のあなたのカード名に「名」を含むキャラすべては《X》をすべて失う（KJ8/S123-014） 实例级临时失去（_lost_traits）—  ×2
- `NoAttackPlayedCharThisTurn`  —— そのターンのアタックフェイズ中に舞台に置かれたあなたのキャラは、そのターン中、 アタックできない（IMC/WE51-12 光の在り処 尾段）  ×3
- `NoSelfDamageInBattle`  —— 次の相手のターンの終わりまで、このカードのバトル中、相手キャラの【自】 効果によるダメージを受けない（556 GBF/S134-089）：免  ×4
- `PerAssistChar`  ×2
- `PerClimax`  —— execute children once per climax revealed by the last Brainstorm  ×753
- `PerLevelZoneNameCond`  —— あなたのレベル置場の「名」1枚につき、このカードのパワーを+N（RZ/SE35-45/46/48 経験）  ×3
- `PerMarker`  —— 每张标记执行一次 children（如 マーカー1枚につきパワー+500）  ×31
- `PerMarkersOtherMinus`  —— RZ/S68-076：このカードの下のマーカーN枚につき《X》以外のキャラすべてにパワー-（cont 友好）  ×1
- `PerMemoryNameCond`  —— あなたの思い出置場の「名」1枚につき、このカードのパワーを+N（AMG/W121-015 記憶）  ×3
- `PerMyCharNameContains`  —— 他のあなたのカード名に「名」を含むキャラ1枚につき、このカードのパワーを+N（238 W60-019）  ×1
- `PerOpponentCharCond`  —— 相手の<条件>キャラ1枚につき、このカードのパワーを+N（数对方舞台角色）  ×30
- `PerOtherBackRowTrait`  —— 他のあなたの後列の《X》のキャラ1枚につき、此卡パワー+N（cont）： 计数己方后列其他匹配特征角色 × N 加到固定目标  ×17
- `PerOtherCharCond`  ×471
- `RemoveMarkers`  —— 费用：あなたの「名」1枚の下のマーカーをN枚控え室に置く （__self__ = 效果源卡自身：このカードの下のマーカーをN枚控え室に置く）  ×2

### 移动与区域（315）
- `AllMill3CompareLevelsThenDrawOrStock`  —— ISC/S81-108 事件：双方磨3；己方磨入中 level≤1 角色数 > 对方 level≤0 角色数 → 抽1；然后此卡→库存（样式  ×4
- `AllOpponentCharsToWaitingRoom`  —— 相手のキャラすべてを、控え室に置く（对方全场角色送休息室）  ×3
- `AllOtherOwnCharsToWaitingRoom`  —— 他の自分のキャラすべてを、控え室に置く（自己以外己方全场清场：UMA/W134-056 领域等）  ×3
- `AllPlayersCantPlayEventBackup`  —— すべてのプレイヤーはイベントと『助太刀』を手札からプレイできない： 把阻止标记挂到效果源卡（该卡在场期间全场拦截，play 入口消费）  ×24
- `AllPlayersClockBottomToWRUpTo`  —— 『すべてのプレイヤーは自分のクロックの下からN枚までを、控え室に置く』：各自至多 N 张（可 0）  ×2
- `AllPlayersClockToWR`  —— すべてのプレイヤーは自分のクロックの上からN枚までを、控え室に置く  ×3
- `AllPlayersDo`  —— すべてのプレイヤーは次の行動を行う（双方各执行一次；children 效果以 ctx.player 为执行者 → 对侧用其 player/c  ×49
- `AllPlayersRevealHand`  —— すべてのプレイヤーは自分の手札を公開する  ×2
- `AllPlayersWRToDeckShuffle`  —— すべてのプレイヤーは自分の控え室のカードすべてを、山札に戻し、シャッフルする  ×16
- `AllZonesGiveTriggerIcon`  —— 他のあなたのすべての領域の「名A」「名B」…にトリガーアイコン<icon>を与える （cont【永】居多：args 前部为卡名，末尾为 ic  ×20
- `AllZonesSelfGainTriggerIcon`  —— すべての領域にあるこのカードはトリガーアイコンに<icon>を得る（cont【永】， DCT/S86-057/NIK/S117-004 等）  ×22
- `BondNameSearch`  —— 『このカードの絆に指定されているカード名』= 源卡能力 tags 的 Bond: 名 —— 控室中同名キャラ検索（至多1枚，供后续 Move  ×3
- `BothClockTopToWR`  —— すべてのプレイヤーは自分のクロックの上からN枚までを、控え室に置く（双方各自清时钟）  ×2
- `ChooseAndSwapStand`  —— 自分の『A』か『B』か『C』を1枚とこのカードを選び、それぞれを【スタンド】して 入れ替えてよい（DCT/S86-094 相手アタックフェイ  ×1
- `ChooseCardFromTargets`  ×12
- `ChooseCardFromTargets_Optional`  ×60
- `ChooseCardFromTargets_SameNameAsStage`  —— 控え室の、自分の舞台にいるキャラと同じカード名のキャラを1枚選ぶ  ×2
- `ChooseCardsFromTargets`  ×711
- `ChooseCharacterFromTargets`  ×4011
- `ChooseCharacterFromTargets_Optional`  ×385
- `ChooseCharacterToPlaceMarkersUnder`  —— 选择 1 个角色，将当前目标作为指示物放到其下  ×50
- `ChooseCharacterToPlaceMarkersUnder_FaceDown`  —— 选择目标→此卡下里向标记  ×4
- `ChooseEachNameFromLocation`  —— 「控え室/思い出の「A」を1枚までと「B」を1枚まで…選び」：按卡名分组， **每种卡名各自至多选 1 张**（同名不可重复）；某卡名无候选  ×7
- `ChooseNumber`  —— 玩家选择 0~N 的数字，存到 ctx.chosen_number 与 X  ×2
- `ChooseOpponentClockToWR`  —— 相手のクロックを1枚選び、控え室に置いてよい（选对方时钟任意一张→休息室，OVL/S62-065）  ×5
- `ChooseOpponentMarkerToWR`  —— 相手のマーカー置場のカードを1枚選び、控え室に置いてよい（OVL/S62-015 登场）  ×1
- `ChooseTargetLoseTrait`  —— 相手のキャラを1枚とその特徴を1つ選び、そのターン中、その特徴を失わせる ——per-instance 临时失去（_lost_traits，  ×14
- `ChooseTraitFromTarget`  —— 从目标选择 1 个特征，存到 ctx.chosen_trait（供 CHOSEN_TRAIT 使用）  ×2
- `Clock`  ×10
- `ClockBottomSwapWR`  —— 自分のクロックの下から1枚と控え室の<特徴>キャラを1枚選び、入れ替えてよい （时钟最下=clock[0] ↔ 控室特征卡上台；238 SM  ×14
- `ClockBottomToStock`  —— 自分のクロックの下から1枚を、ストック置場に置く（382 BD/W95-039）  ×10
- `ClockSelectToHand`  —— 自分のクロックを1枚選び、手札に戻す（时钟任选回手） 可选条件参数（如 AMG/W121-096「クロック置場の《縁》のキャラ」）；无参数时  ×29
- `ClockToHandSwap`  —— 自分のクロックを1枚選び手札に戻し、手札を1枚選びクロック置場に置く  ×32
- `ClockTopFromDeck`  —— 自分の山札の上から1枚をクロック置場に置く（492）  ×27
- `ClockTopNToWR`  —— 自分のクロックの上から X 枚までを控え室に置く（X = 当前 X 值）  ×2
- `ClockTopToHand`  —— 己方时钟区顶部 → 手牌（自分のクロックの上から1枚を、手札に戻す）  ×10
- `ClockTopToHandOrStock`  —— 自分のクロックの上から1枚を、手札に戻すかストック置場に置く（477 アイマス）  ×2
- `ClockTopToMarker`  —— 自分のクロックの上から1枚→このカードの下にマーカーとして表向きに置く（UMA/W119-003 等）  ×2
- `ClockTopToStock`  —— 自分のクロックの上から1枚を、ストック置場に置く（时钟顶→库存）  ×134
- `ClockTopToWR`  —— 自分のクロックの上からN枚を、控え室に置く（N 默认 1）  ×2
- `ClockTopToWRUpTo`  —— 自分のクロックの上からN枚までを、控え室に置く（UMA/W134-096 カウンター等；可不选）  ×15
- `ClockTopToWRUpTo1`  —— 自分のクロックの上から1枚までを、控え室に置いてよい（可不选）  ×2
- `ClockTopToWRUpToN`  —— 自分のクロックの上からN枚までを、控え室に置く（556 GBF/S134-019）： 「まで」= 至多 N 张（可 0）→ 玩家选择（原实现  ×7
- `ClockTopToWaitingRoom`  —— 己方时钟区顶部（最近放入的一张）→ 休息室（自分のクロックの上から1枚）  ×804
- `ClockTopToWaitingRoomUpTo`  —— 『自分のクロックの上からN枚までを、控え室に置く』：至多 N 张（可 0）  ×120
- `ClockTraitToDeckBottom`  —— 自分のクロック置場の<条件>キャラを1枚選び、山札の下に置いてよい  ×26
- `DeckBottomToWR`  —— 自分の山札の下からN枚を控え室に置く（541 ALL/S127-095；牌底=列表头）  ×2
- `DeckHandCXSwap`  —— 卡组↔手牌 CX 入れ替え：检索卡组中触发图标 CX 1 张（公开），手牌选同图标 CX 1 张互换  ×51
- `DeckPeekArrange`  —— 自分の山札を上からN枚まで見て、山札の上に好きな順番で置く（548 W137-040 等； args 0 = 对 ctx.peeked 当前  ×8
- `DeckPeekTopKeep`  —— 自分の山札を上からN枚まで見て、カードをN枚まで選び、山札の上に置き、残りを控え室に置く  ×86
- `DeckPeekTopOrder`  —— 自分の山札を上からN枚まで見て、山札の上に好きな順番で置く（並べ替えのみ・ すべて山札へ戻す——控え室送りなし。THP/S130-064 集  ×8
- `DeckPickToHandRestBottom`  —— 「…見て、カードをM枚まで選び、手札に加え、残りを山札の下に好きな順番」）  ×2
- `DeckSearchClimaxSameAsWR`  —— 『山札を見て控室にあるCXと同じカード名のCXを1枚まで探す』：取控室任一张 CX 名（优先第1张），检索卡组同名 CX → 展示并入手，卡  ×5
- `DeckTopPeekPickHandOneStockOneRestWR`  —— 『自分の山札を上からN枚まで見て、<cond>をM枚まで選んで相手に見せ、1枚選び、手札に加え、 1枚選び、ストック置場に置き、残りのカード  ×2
- `DeckTopPeekPickHandThenBottomRestWR`  —— 『自分の山札を上からN枚まで見て、<cond>をM枚まで選んで相手に見せ、手札に加え、 カードをK枚まで選び、山札の下に好きな順番で置き、残  ×3
- `DeckTopToClock`  —— 自分の山札の上からN枚を、クロック置場に置く（牌顶→时钟）； N 由 args[0] 给出（数字或 X）；无参时 N=1（既有行为不变）。   ×36
- `DeckTopToClockBottom`  —— 自分の山札の上から1枚をクロック置場の下に置く（BD/W63-027 等）  ×5
- `DeckTopToMarker`  —— 自分の山札の上から1枚を、このカードの下にマーカーとして置く（151 アイマス W41）  ×4
- `DeckTopToMarkerFaceUp`  —— 山札上1枚→此卡下表向标记  ×5
- `DeckTopToMarkerUnderSelf`  —— 山札の上から1枚を、このカードの下にマーカーとして表向きに置く（506 BD/W125-009）  ×7
- `DeckTopToStock`  —— 山札の上からN枚までを、ストック置場に置く  ×232
- `DeckTopToStockBottomUpTo`  —— 『自分の山札の上からN枚までを、ストック置場の下に置く』：至多 N 张（可 0）  ×3
- `DeckTopToStockUpTo`  —— 『自分の山札の上からN枚までを、ストック置場に置く』：至多 N 张（可 0）  ×174
- `DeckTopToWR`  —— 自分の山札上N枚→控え室  ×6
- `DeckTopToWRReveal`  —— 山札上1枚→控え室（公开）  ×39
- `Discard`  ×797
- `DiscardAnyDrawX`  —— 『自分の手札を好きな枚数選び、控え室に置き、捨てた枚数だけドロー』（UMA/W119-039 等）  ×2
- `DiscardOneAfterSearch`  —— 检索到手牌后，从手牌选 1 张送休息室（手札に加えたなら…手札を1枚選び控え室に置く）。 条件：本效果实际向手牌加入了卡（MoveCard   ×627
- `DiscardToStock`  —— 自分の手札をN枚まで選び、ストック置場に置く（手牌→库存）  ×2
- `DrawCard`  ×905
- `DrawThenDiscard`  —— 『N枚まで引き、手札を同じ枚数選び控え室に置く』（TAL/S126-069 等）：抽卡 一张一张进行（每张展示，像翻卡），可随时停止；停止后  ×15
- `HandAllGiveAbility`  ×6
- `HandNamedSwapSelf`  —— 手札の「名」を1枚とこのカードを選び、入れ替える（506 BD/W125-062 选项1）  ×2
- `HandToClock`  —— 自分の手札を1枚選び、クロック置場に置く  ×5
- `HandToStock`  —— 自分の手札を1枚選び、ストック置場に置いてよい  ×55
- `HandWaitingRoomCXSwap`  —— 手牌↔休息室入れ替え：手牌选 1 张（hand_cond）与休息室选 1 张（wr_cond）互换  ×5
- `LevelAnyToWRAndSelfToLevel`  —— レベル置場のカード1枚→控室 + このカード→レベル置場（506 BD/W125-021 选项1）  ×2
- `LevelCardToStageSwapMarkers`  —— レベル置場の「名」→舞台のマーカー持ち「名」の枠 + マーカー移動 + 元卡→レベル置場（541 ALL/S127-088）  ×3
- `LevelNamedSwapSelf`  —— レベル置場の「名」とこのカードを入れ替える（541 ALL/S127-082 起）  ×8
- `LevelSwapHandOrWR`  —— レベル置場キャラ1→手札 + 手札か控え室のカード1→レベル置場（DDD/S118-075 事件）  ×3
- `LevelZoneCharToWR`  —— あなたのレベル置場の《X》のキャラを1枚控え室に置き、このカードをレベル置場に置く（费用）  ×4
- `MarkerColorSelf`  —— このカードはこのカードの下の表向きのマーカーすべての色を得る （同 GainMarkerColors：颜色并入 extra_colors，I  ×10
- `MarkerFromHand`  —— 手札の「名」を1枚このカードの下にマーカーとして表向きに置く（费用）  ×4
- `MarkerFromWRToSelfFaceUp`  —— 『自分の控え室の「名」を1枚まで選び、このカードの下にマーカーとして表向きに置き…』 （KJ8/S123-071；表向き = face_do  ×3
- `MarkerFromWRUnderSavedTarget_FaceDown`  —— 『自分の控え室の…キャラを1枚まで選び、そのキャラの下にマーカーとして裏向きに置く』 （KJ8/S123-020）：宿主 = SaveTar  ×2
- `MarkerNamedSwapSelf`  —— マーカーの「名」1枚とこのカードを選び、入れ替え、ターンの終わりにそれらを 入れ替える（382 BD/W95-017 起2）：名卡（mark  ×2
- `MarkerNamedToSelfSlot`  —— このカードのマーカーの「名」を1枚選び、このカードがいる枠に置く（506 BD/W125-006）  ×5
- `MarkerSwapBackAndCollect`  —— ターンの終わりに、それらのキャラを入れ替え、その「名2」のマーカーを1枚 選び手札に戻す（OSK/S107-074 等）：调度到 EndOf  ×2
- `MarkerSwapWithSource`  —— このカードのマーカーの「名」を1枚選び、このカードがいる枠にレストして置き、このカードをその下にマーカーとして表向きに置く  ×6
- `MarkerTargetsUnderSavedTarget_FaceUp`  —— put current targets under the saved target (e.g. Future Demon moves un  ×14
- `MarkerToHand`  —— このカードのマーカーの「名」を1枚選び、手札に戻してよい（标记→手牌）  ×2
- `MarkerToStage`  —— このカードのマーカーを1枚選び、舞台の好きな枠に置く  ×7
- `MarkerToStock`  —— 此卡マーカー→ストック  ×8
- `Marker_FaceDown`  ×26
- `Marker_FaceUp`  —— choose up to 1 character in the waiting room and put it face up under   ×20
- `MarkersToMemory`  —— このカードの下のマーカーすべてを、思い出にし、枚数记录（OVL/S99-028 等 X=思い出にした枚数）  ×2
- `MarkersToWR`  —— このカードの下のマーカーすべてを、控え室に置く  ×8
- `MemoryFlipDown`  —— 思い出置場の表向きのカードすべてを、裏向きにする  ×5
- `MemoryFlipUp`  —— 思い出置場の裏向きのカードを1枚まで選び、表向きにする  ×3
- `MemoryKeepSelected`  —— 思い出置場のカードをN枚選び、それ以外の思い出を控え室に置く  ×32
- `MemoryTallyFaceDown`  —— OVL/S62-072 記憶：山札1→思い出(裏向き)；思い出裏向き≥4 → 思い出全部→控室；送控室数≥5 → 相手2ダメ  ×1
- `MemoryToStockBottom`  —— 思い出置場の指定条件カードを1枚まで選び、ストック置場の下（底部）に置く （KMS/W133-074/074S：「自分の思い出置場の《X》の  ×2
- `Mill`  —— 精确 N 张（卡面「N枚を」；磨入动作逐步进行，不询问张数）  ×501
- `MillOpponent`  ×24
- `MillOrOpponentMillX`  —— 自分か相手の、山札の上からX枚を、控え室に置く（X = ctx.x_value）  ×2
- `MillSelfOrOpponent`  —— 『自分か相手の山札N→控室』：效果方选择磨哪方（人类弹窗；AI 默认自己）  ×21
- `MillUpTo`  —— 翻至多 N 张（卡面「N枚まで」）：翻牌是**逐步执行的动作**，不翻即停 → 不询问张数 （牌库不足不刷新，如 Serina: MillU  ×158
- `MilledCardToStockIfLevelGte`  —— 山札1枚→控室。そのカードのレベルがN以上なら、そのカードをストック置場に置く（506 BD/W125-057 选项2）  ×2
- `MilledLastToStockBottom`  —— この効果で控え室に置かれた（最後の）カードをストック置場の下に置く （KMS/W133-T09/T09R 内層「…ならストック置場の下に置く  ×2
- `MilledToBackStage`  —— 刚磨入的等级0以下角色卡放到空后列（段13：レベル0以下キャラなら後列の好きな枠に置く）  ×18
- `MilledToHand`  —— 刚磨入的最后一张卡→手牌（そのカード…なら手札に戻す，476 アイマス TD；外层 If(MilledHasTrait) 已过滤）  ×4
- `MoveCard`  ×8867
- `MoveCardToBottom`  ×7
- `MoveOpponentCharToEmptySide`  —— 相手のキャラを1枚選び、このカードの正面の枠に動かす（正面空时）  ×4
- `MoveOpponentToEmptySlot`  —— 相手のキャラを相手舞台の空き枠へ移動（BD/W73-014 等）  ×24
- `MoveOrSwapOpponentChar`  —— 相手のキャラを1枚選び、スタンドして他の空枠に動かすか、他の相手 キャラ1枚とスタンドして入れ替える（玩家先选角色，再选移动/交换）  ×7
- `MoveRestToStock`  —— 选中/目标中剩余角色→ストック（库存顶；「残りのカードをストック置場に置く」）。 优先处理玩家本次选中的剩余（_chosen），退回落 ta  ×12
- `MoveRestToStockBottom`  —— 检索/选中中未被移走的卡 → 库存底部（残りのカードをストック置場の下に置く）。 优先处理玩家本次选中的（_chosen）：选中但未入手/未  ×11
- `MoveSelfBehindChosenChar`  —— 他の自分の前列の《X》のキャラを1枚まで選び、このカードをレストし、 選んだキャラの後ろのキャラのいない枠にこのカードを動かす（KMS/W1  ×2
- `MoveSelfStockBottom`  —— このカードをストック置場の下に置く（OVL/SE54-23 等：公开判等级后自身入库存底）  ×3
- `MoveSelfToAnyEmpty`  —— 此卡→任意舞台空位（前/后列均可，first_free）  ×18
- `MoveSelfToFrontCenterEmpty`  —— 此卡→前列中央空格  ×10
- `MoveSelfToFrontEmpty`  —— 此卡→前列空格  ×51
- `MoveSelfToOpenPosition`  —— 『このカードを舞台のキャラのいない枠に置く/動かしてよい』（BD/WE35-43 思い出から 登場、TAL/S126-031 同）——自身进  ×9
- `MoveTargetToBackEmpty`  —— 目標→後列空格  ×4
- `MoveTargetToStage`  —— 检索到的目标卡放到舞台任意格（控え室/山札から登場等，492）  ×21
- `MoveTargetsToMarkerUnder`  —— 选中的卡全部放到此卡下作为表向きマーカー（556 GBF/S134-065a）  ×12
- `MoveTargetsToSourceMarkers`  —— 选中的卡（多张）→ 源卡下 marker 表向き、保持选择顺序 （BD/W63-084 等：山札見て選んだカードを好きな順番でマーカーとして  ×3
- `MoveToCenterFrontEmpty`  —— 自分の《A》のキャラを1枚選び、自分の前列の中央のキャラのいない枠に動かしてよい  ×4
- `MoveToDeckTopOrWR`  —— 目标（如时钟区角色）→ 山札顶或休息室（玩家选择去向）  ×3
- `MoveToEmptyBack`  —— 後列のキャラのいない枠に動かす（将 targets[0] 移到空后列）  ×153
- `MoveToEmptyFront`  —— このカードを前列のキャラのいない枠に動かしてよい；带 "Facing" 参数时 仅移动到"空前列且正面有对手角色"的格子（560 E11 回  ×160
- `MoveToHandOrStock`  —— 手札に加えるかストック置場の上に置く（检索后二选一） 参数 ["bottom"]：库存侧改为放**底部**（KMS/W133-083「ストッ  ×58
- `MoveToOpenFront`  —— 『このカードを前列のキャラのいない枠に動かしてよい』（RZ/S68-008）—— 仅前列(0-2)空位；无可动则效果中止  ×1
- `MoveToOpenPosition`  —— move targets to an open position of their owner's stage; characters al  ×86
- `MyWRToDeckShuffle`  —— 自分の控え室のカードすべてを、山札に戻し、シャッフルする（己方单方；W114-073 等）  ×5
- `NarrowTargets`  ×2875
- `OpponentCharToDeckBottom`  —— 相手のキャラ1枚を山札の下に置く（440 BD/WE42-036）  ×3
- `OpponentChooseMyWRToDeckTop`  —— 相手はあなたの控え室のキャラを1枚選び、山札の上に置いてよい（IMC/W43-058）： 对方（对手）controller 从我方休息室选   ×2
- `OpponentChooseOwnCharToWR`  —— 相手は自分のキャラを1枚選び、控え室に置く（RZ/S46-045：由对方 controller 自选）  ×1
- `OpponentChoosesOneToWR`  —— 展示的卡中对方选1张放控室，其余加入己方手牌（526 BD/WE49-04）  ×7
- `OpponentClockToLevelAndRest`  —— 相手のクロックを1枚選び、レベル置場に置き、残りのクロックを控え室に置く  ×2
- `OpponentClockToLevelThenWR`  —— 『相手は自分のクロックを1枚選び、レベル置場に置き、残りのクロックを 控え室に置く』（UMA/W119-056 効果1 等）——相手玩家选择  ×5
- `OpponentClockTopToWaitingRoom`  —— 对方时钟区顶部（最近放入的一张）→ 休息室（相手のクロックの上から1枚）  ×189
- `OpponentDeckArrange`  —— 相手の山札を上からN枚まで見て、カードをN枚まで選び、山札の上に好きな順番で置き、残りを控え室に置く  ×63
- `OpponentDeckBottomClimaxToClock`  —— 相手の山札を下からN枚まで見て、クライマックスをM枚まで選び、クロック置場に置き、残りを控え室に置く（PJS/S91-036b）  ×5
- `OpponentDeckBottomPeekCXToClock`  —— 相手の山札を下からN枚まで見て、CXを1枚まで選びクロック置場に置き、残りを控え室に置く（311 W82-079）  ×5
- `OpponentDeckBottomToWR`  —— 相手の山札下N枚→控え室  ×13
- `OpponentDeckBottomToWaitingRoom`  —— 相手の山札の下からN枚を、控え室に置く（对方卡组底→休息室）  ×103
- `OpponentDeckPeekArrange`  —— 相手の山札を上からN枚まで見て、カードをM枚まで選び、山札の上に好きな順番で置き、残りを控え室に置く  ×2
- `OpponentDeckPeekKeepOrder`  —— 相手の山札を上からN枚まで見て、山札の上に元の順番で置く（仅展示后放回原位）  ×27
- `OpponentDeckPeekSoulToClock`  —— 相手の山札を上からN枚まで見て、トリガーアイコンにXがあるカードをM枚まで選び、クロック置場に置き、残りを控え室に置く（PJS/S125-0  ×3
- `OpponentDeckPeekTopBottom`  —— 相手の山札を上からN枚まで見て、カードをM枚まで選び、山札の下に置き、残りを山札の上に好きな順番で置く（PJS/S125-088）  ×5
- `OpponentDeckPeekTopOrBottom`  —— 相手の山札を上か下から1枚見る（見たカードは元に戻す，GA12/S131-008）： 纯查看——展示对方牌库顶或底 1 张后放回原处（不改变  ×3
- `OpponentDeckPickGroupsToClock`  —— 相手の山札上N枚見て、キャラかイベント0..1枚とCX0..1枚を選びクロックへ、残りを相手控え室へ（UMA/W106-011 等）  ×2
- `OpponentDeckRevealCharEventToClock`  —— 相手は自分の山札の上からＸ枚を公開し、あなたはそれらのカードのキャラかイベントを Ｘ枚まで選び、クロック置場に好きな順番で置き、残りのカード  ×3
- `OpponentDeckToClockByPower`  —— 相手の山札を上からN枚まで見て、パワーの合計がＸ以下になるようにキャラをM枚まで選び、クロック置場に好きな順番で置き、残りを控え室に置く  ×2
- `OpponentDeckTopPickToWR`  —— RZ/S55-028：相手山札上N枚まで見てM枚まで選び→控室、残り→山札に戻し相手シャッフル  ×2
- `OpponentDeckTopToClock`  —— 相手の山札の上から1枚を、クロック置場に置く（554 GA10-004）  ×9
- `OpponentDeckTopToWR`  —— 相手の山札上N枚→控え室  ×13
- `OpponentDeckTopToWaitingRoom`  —— 相手の山札を上からN枚まで見て、カードをN枚まで選び、控え室に置き、残りを山札に戻し、シャッフル  ×16
- `OpponentDeclareRevealPlace`  —— BD/WE35-18 等：相手は0か1か2か3を宣言 → 公开己方牌库顶1张， 等级==宣言且为角色 → 放舞台空位；否则放回牌库顶  ×2
- `OpponentDiscard`  —— 对手随机弃 N 张手牌  ×2
- `OpponentDrawCard`  —— 相手はN枚引いてよい（Sks/W62-T03/T03R）。镜像 DrawCard 的**非交互路径**： DrawCard 里"『N枚まで引  ×2
- `OpponentFrontAllToClock`  —— 相手の前列のキャラすべてを、クロック置場に好きな順番で置く（556 GBF/S134-082）  ×2
- `OpponentHandToMemoryReturnAtEnd`  —— 『あなたは相手の手札を見てカードを1枚まで選び、思い出にし、ターンの終わりに、 相手はそのカードを手札に戻す』（KJ8/S123-078）  ×2
- `OpponentMemoryFlipDown`  —— 相手の思い出置場の表向きのカード1枚選び、裏向きにしてよい（337 S76-050； ターンの終わりに表向きにする时机样式级简化）  ×1
- `OpponentMemoryToStage`  —— 相手は自分の思い出置場のそのキャラを、舞台の好きな枠に置く  ×51
- `OpponentMemoryToWaitingRoom`  —— 相手は自分の思い出置場のキャラすべてを、控え室に置く  ×2
- `OpponentMill`  —— 相手は自分の山札の上からN枚を、控え室に置く  ×11
- `OpponentPeekBottomKeep`  —— 相手の山札を下からN枚まで見て、カードをM枚まで選び、山札の下に好きな順番で 置き、残りのカードを控え室に置く（SFN/S108-009）：  ×2
- `OpponentPeekBottomPlaceBottomOrWR`  —— 相手の山札を下から1枚見て、山札の下か控え室に置く（097）  ×2
- `OpponentPeekTopKeep`  —— 相手の山札を上からN枚まで見て、カードをM枚まで選び、山札の上に好きな 順番で置き、残りのカードを控え室に置く（IMC/WE51-65 渋谷  ×11
- `OpponentPeekTopPlaceTopOrBottom`  —— 相手の山札を上から1枚見て、山札の上か下に置く  ×31
- `OpponentPeekTopThenTopOrWR`  —— 相手の山札を上から1枚見て、山札の上か控え室に置く（简化：放回顶）  ×31
- `OpponentPeekTopTopOrWR`  —— 相手の山札を上から1枚見て、山札の上か控え室に置く（玩家选去向）  ×2
- `OpponentPickRevealedToHand`  —— RZ/S55-033：公开的 2 张中对手选 1 张キャラ/イベント→你手札，残り→你控室  ×1
- `OpponentQuestion`  —— 询问对手（对手 controller 决定），子块仍由本方执行  ×9
- `OpponentRandomHandToMemory`  —— 相手の手札をランダムに1枚選んで公開し、思い出にし、次の相手のターンの終わりに手札に戻す  ×8
- `OpponentSearchDeckForTargets`  —— 「相手は自分の山札を上からN枚公開し、<cond>を1枚まで選び手札に加え、 残りを控え室に置く」——对方视角检索（选择由当前 contro  ×2
- `OpponentSearchLocationForTargets`  —— the opponent searches a zone and picks cards (e.g. choose the climax t  ×3
- `OpponentShuffle`  ×25
- `OpponentShuffleDeck`  —— 相手はその山札をシャッフルする（g.shuffle 期待 player，勿传 deck list——旧代码 传 list 必 Attribu  ×30
- `OpponentSlotMarkersToWR`  —— 相手の枠のマーカー→控え室  ×2
- `OpponentStockAllToDeckAndBack`  —— 相手は自分のストックすべてを、山札に戻し、シャッフルし、上から同じ枚数をストック置場に置く  ×61
- `OpponentStockAllToWRThenBack`  —— 相手は自分のストックすべてを、控え室に置き、山札の上から同じ枚数をストック置場に置く  ×51
- `OpponentStockBottomToMemory`  —— 相手のストック底→思い出  ×2
- `OpponentStockBottomToWaitingRoom`  —— 对手库存区底部（最早放入的一张）→ 休息室（相手のストックの下から1枚）  ×184
- `OpponentStockToDeckShuffle`  —— 相手は自分のストックすべてを山札に戻し、シャッフルし、同じ枚数をストック置場に置く（556 GBF/S134-058/088）  ×9
- `OpponentStockTopToWR`  —— 相手は自分のストックの上からN枚を、控え室に置いてよい  ×6
- `OpponentSwapWRLevelOrLess`  —— 相手の控え室レベルX以下のキャラ1枚と、选中的对方舞台角色交换 （选中角色→控え室，控室卡→其位置）；X=ctx.x_value 选卡主体=  ×2
- `OpponentWRBackupToStockThirdOrBottom`  —— 相手の控え室のカウンター（助太刀）があるカードを1枚まで選び、 相手はそのカードをストック置場の上から3枚目かストック置場の下に置く  ×2
- `OpponentWRCXToDeckShuffle`  —— 相手は自分の控え室のCXを1枚選び、他すべて山札へ + シャッフル  ×30
- `OpponentWRClimaxKeepRestToDeck`  —— 相手は自分の控え室のCXを1枚選び、そのカード以外の控え室のカードすべてを山札に戻し、シャッフル（556 GBF/S134-088）  ×3
- `OpponentWRLevelToOldPosition`  —— 相手は自分の控え室のレベルN以下のキャラを1枚まで選び、そのキャラがいた枠に 置く：选择权给对方（效果方的对手），放回刚被送走卡的空枠  ×6
- `OpponentWRToDeck`  —— 相手の控え室のカードをN枚まで選び、山札に戻し、相手はその山札をシャッフルする （玩家从对方休息室选至多 N 张回其卡组并洗牌；AI/默认取  ×41
- `OpponentWRToDeckBottom`  —— 相手の控え室のカードをN枚まで選び、山札の下に置く（382 BD/W95-007b）  ×4
- `OpponentWRToDeckKeepClimax`  —— 相手は自分の控え室のクライマックスを1枚選び（留下），そのカード以外の 控え室のカードすべてを山札に戻し、シャッフルする  ×27
- `OpponentWRToDeckTop`  —— 相手の控え室のカードをX枚まで選び、山札の上に好きな順番で置く（556 GBF/S134-002）  ×24
- `OpponentWRToDeckTopOrBottom`  —— 相手の控え室のカードを1枚まで選び、山札の上か下に置く  ×6
- `OpponentWaitingRoomToDeck`  —— 相手の控え室のカードをN枚まで選び、相手の山札に戻す（洗入）  ×19
- `OpponentWaitingRoomToDeckTop`  —— 相手の控え室のカードを1枚まで選び、山札の上に置く  ×28
- `PlaceClimaxFromHand`  —— 自分の手札の「名」をクライマックス置場に置く  ×6
- `PlaceOnBackstage`  —— 目标放置到后列空位（3/4 号位），无空位则任意空位  ×4
- `PlaceOnOwnOldPosition`  —— このカードをこのカードがいた枠にレストして置いてよい（回到原位置横置）  ×6
- `PlaceOnSourceSlot`  —— 『このカードがいた枠に置く』：把 targets[0] 放到效果源卡离开前所在枠 （source 通常已被送走；枠空出则原位 stand 登  ×246
- `PlaceOnSourceSlotRest`  —— 『…を1枚選び、このカードがいた枠に【レスト】して置く』（KJ8/S123-054）  ×2
- `PlaceOnStage`  —— 效果放台：args token —— 'AnySlot'=舞台の好きな枠（可覆盖选枠，2026-09-10 裁定）； 'Rest'=レストで  ×264
- `PlacedCharOwnerFrontMinusCostX2`  —— 観測置台デバフ（RZ/S68-060）：置かれたカード（extra_target）のオーナー側前列すべて にパワー-（そのカードのコスト×2  ×1
- `PutTheRestIntoTheWaitingRoom`  ×1860
- `Reorder`  —— 检视后以任意顺序放回卡组顶（人类玩家重排；AI/默认保持原顺序）  ×245
- `ReorderClock`  —— 自分のクロックすべてを好きな順番で並べ直す（ISC/S110-088 起）： 引擎无 UI 重排入口 → 样式级：提示玩家任意顺序（AI 视  ×4
- `ReturnMemoryCharAtEncore`  —— アンコール時、思い出の卡回到场上  ×4
- `ReturnMemoryNextTurn`  —— 次のあなたのターンの始めに、思い出置場のそのキャラを手札に戻す MoveCard 末尾会清空 ctx.targets ⇒ 回退 last_m  ×6
- `ReturnMemoryToStockAtOpponentEnd`  ×2
- `RevealDeckTop`  —— 山札上N枚公開（入 ctx.peeked 供 KeepRevealedToTop / RevealedCXCount 等）  ×36
- `RevealDeckTop1`  ×118
- `RevealDeckTop1Optional`  ×6
- `RevealExactly`  —— 精确展示卡组顶 N 张（不足不刷新）  ×1030
- `RevealHandNamed`  —— 共鳴等：展示手牌中指定名的卡（公开后返回手牌，不移动） 双名公开（"A||B"：任一命中即可，KJ8/S123-T10）  ×4
- `RevealHandTraitToDeckBottom`  —— 费用：手札の《X》のキャラを1枚公開し、山札の下に置く（556 GBF/S134-046）  ×3
- `RevealOpponentHand`  ×2
- `RevealTargets`  —— 公开已选目标（RevealUpTo 后的目标）  ×721
- `RevealTop`  —— 自分の山札の上から1枚を公開する（公开后返回/记录）  ×11
- `RevealTopSearchTraitOrName`  —— 自分の山札を上から1枚見て、《A》のキャラか「名」を1枚まで選んで相手に見せ、手札に加え、残りを控え室に置く  ×8
- `RevealUpTo`  —— 産物側に 2 形式が混在：["Deck", N]（zone 明示）と [N]（枚数のみ）—— 枚数のみ形式は args[0] を zone   ×2084
- `RevealedCardToHand`  —— 公開したカードを手札に加える  ×13
- `RevealedCardToMarkerFaceDown`  ×11
- `RevealedCardToMarkerFaceUp`  —— 公開したカードをこのカードの下にマーカーとして表向きに置いてよい（371 ALL/S90-072）  ×7
- `RevealedCardToStock`  ×13
- `RevealedCardToWR`  ×5
- `SearchDeck`  —— CyberWS semantics: search that zone for up to 1 matching card and add   ×25
- `SearchDeckForTarget`  ×9
- `SearchDeckForTargets`  —— 自分の山札検索（args: 翻看数, 最少, 最多, 条件）  ×201
- `SearchDeckOrWR`  —— 山札か控え室を宣言し、その領域から指定条件卡检索（简化：先问区域）  ×10
- `SearchDeckRevealToOpponent`  —— 山札検索（条件卡N枚まで選んで相手に見せる；不移动，卡留在牌堆）， 后续由 OpponentChoosesOneToWR 分配（526 BD  ×7
- `SearchDeckToWR`  —— 山札を見て条件のカードをN枚まで選び、控え室に置く（556 GBF/S134-039/064）  ×5
- `SearchHandForTargets`  —— 自分の手札から条件のカードを検索（506 BD/W125-082a；后续 MoveToOpenPosition 等消费）  ×8
- `SearchLocationForTargets`  ×6988
- `SearchWaitingRoomForTarget`  —— 从休息室搜索目标（SearchWaitingRoomForTarget <cond>），后续命令消费  ×245
- `SelfSlotReplaceFromWRToMarker`  —— 控室「名」1枚選びこのカードがいる枠にレストで置き、このカードをそのキャラの下に マーカーとして表向きに置く（チェンジ，SBY/W136-0  ×4
- `SelfToMarkerOfTarget`  —— このカードをそのキャラの下にマーカーとして表向きに置いてよい（556 GBF/S134-004）  ×5
- `SelfToPlayedCardAsMarker`  —— 『このカードをそのキャラの下にマーカーとして表向きに置く』（087）： 宿主 = 事件 extra target（OnOtherPlayed  ×1
- `SendAllClockToDeck`  —— 自分のクロックすべてを山札に戻し、その山札をシャッフルする（ISC/S110-093）： 时钟全卡→牌库并洗牌（注意此时钟卡不入休息室、不触  ×2
- `SendAllMarkersToWR`  —— このカードの下のマーカーすべてを控え室に置く（ISC/S81-066） 并计入 effect_wr_count（供后续 X=置かれた枚数 读  ×2
- `SendBattleOpponentToClock`  —— そのバトル相手をクロック置場に置く  ×3
- `SendClimaxZoneToWR`  —— 费用：あなたのCX置場の「名」を1枚控え室に置く（492 知識欲の発露）  ×2
- `SendClockBottomToWaitingRoom`  —— 时钟区底部（最早放入的）N 张 -> 休息室（クロックの下からN枚まで，TAL/S126-045 等）  ×30
- `SendClockBottomToWaitingRoomUpTo`  —— 『自分のクロックの下からN枚までを、控え室に置く』：至多 N 张（可 0），玩家选择  ×15
- `SendFromLocationToLocation`  —— 区域间移动：SendFromLocationToLocation <from> <to> <n> <cond>  ×120
- `SendFromWRBottomAndRestSelf`  —— 費用：あなたの控え室の《X》のキャラを1枚クロック置場の下に置き、このカードをレストする  ×2
- `SendHandToStock`  —— 费用：手牌 N 张放库存（手札をN枚ストック置場に置く）  ×3
- `SendNamedAndSelfMemory`  —— あなたの舞台の「名」を1枚とこのカードを思い出にする（151 アイマス W41）  ×3
- `SendSelf`  ×1259
- `SendSelfDeckBottom`  —— 费用：このカードを山札の下に置く（548 W137-057）  ×2
- `SendStageChar`  —— 费用：己方舞台角色 N 张送休息室（他のあなたの舞台のキャラをN枚控え室に置く）  ×29
- `SendTargetToWROrMarkerUnderSelf`  —— そのキャラを控え室に置くかこのカードの下にマーカーとして表向きに置く （554 GA07-073 等：目标=args[0] 名卡的场上实例（  ×3
- `Shuffle`  ×1373
- `ShuffleDeck`  —— 自分の山札をシャッフルする  ×243
- `ShuffleStock`  ×8
- `ShuffleStockSelf`  —— 自分のストック置場をシャッフルする（RZ/SE35-38）  ×1
- `StockAllToWaitingRoom`  —— 自分のストックすべてを、控え室に置く  ×16
- `StockBottomToHandSwap`  —— ストック入れ替え：库存底（最早放入）N 张回手牌，然后手牌选 N 张放库存底（喜好顺序）  ×4
- `StockBottomToWR`  —— 費用：ストックの下から1枚を、控え室に置く（库存底1张→休息室）  ×8
- `StockCharRevealStageIfTraitShare`  —— OVL/S99-048：己方角色1→库存；翻牌顶若与放库存角色共享特征则放舞台（否则放回）  ×1
- `StockPeekTopKeep`  —— 自分のストックを上から1枚見て、ストックの上か下に置く（玩家选择）  ×9
- `StockSearchToHandAndShuffle`  —— 自分のストックを見てキャラを1枚まで選んで相手に見せ、手札に戻し、そのストックをシャッフルする  ×2
- `StockShuffle`  —— そのストックをシャッフルする（BD/W73-002 等：ストック検索後洗牌） 注：g.shuffle 只洗牌组（player.deck），ス  ×4
- `StockToWRByDeclared`  —— 0/1/2宣言：ストックを宣言した枚数控え室に置く（492 魔女たちの茶会，样式级）  ×2
- `StockTopPeekTopOrWRThenStockBottomFromWR`  —— リプレイ「ラプラス」（ALL/S127-051）：ストック上1枚見て、上か控え室に置く。 控え室に置いたなら、控え室のカード1枚選びストック  ×3
- `StockTopToHand`  —— 自分のストックの上から1枚を、手札に戻してよい（库存顶→手牌）  ×12
- `StockTopToMarkerUnderSelf`  —— 自分のストックの上から1枚を、このカードの下にマーカーとして置く（RZ/S46-016 等）  ×1
- `StockTopToWR`  —— 自分のストックの上からN枚を、控え室に置く（默认1枚）  ×7
- `StockTopToWaitingRoom`  —— 自分のストックの上から1枚を、控え室に置く（库存顶→休息室） 「2回行ったら…」形態（THP/S130-089 妖夢：攻击时先声明 2 次触  ×48
- `SwapCharWithSelf`  —— 自分のキャラを1枚とこのカードを選び、入れ替える（アラーム 换位 BD/W95-051 等）：此卡（时钟顶）与己方场上一角色互换——角色→时  ×8
- `SwapClockTopWithWaitingRoom`  —— アラーム入れ替え：时钟顶的此卡与休息室选的角色互换（休息室卡进时钟，此卡上舞台空位）  ×4
- `SwapDeckHandClimax`  —— 山札のCXと手札のCXを1枚ずつ入れ替える  ×9
- `SwapDeckWRClimax`  —— 山札のCXと**控え室**の指定名CXを1枚ずつ入れ替える（BAV/W112-088/088SP）。 逐行镜像 SwapDeckHandCl  ×2
- `SwapDeckWaitingRoomClimax`  —— 山札からCXを1枚まで選び控え室に置き、置いたなら控え室のCXを1枚まで選び山札に戻す（洗牌）  ×2
- `SwapFrontBackRest`  —— 前列の条件キャラ1枚と後列の条件キャラ1枚を選び、それぞれをレストして入れ替える （UMA/W106-095 型：複数位置制約対象の交換。a  ×6
- `SwapHandClockWithTrait`  —— 手札のカードとクロック置場の《X》のキャラを1枚ずつ入れ替え（BD/W73-045 等）  ×1
- `SwapHandWithLevelZone`  —— 手札のカード1枚とレベル置場の<cond>キャラ1枚を選び入れ替えてよい （BRD/W139-094 等：「してよい」整体可选——玩家取消=  ×12
- `SwapLevelAndStage`  —— 自分のレベル置場の《X》のキャラと舞台のキャラを1枚ずつ選び、入れ替える （BAV/W129-075/075EX/075S）。逐行镜像 Sw  ×3
- `SwapLevelAndWR`  —— 自分のレベル置場のカードと控え室のカードを1枚ずつ選び、入れ替える （可选 cond 过滤控え室候选，如 SwapLevelAndWR Ha  ×85
- `SwapMemorySelfWithHandChar`  —— 思い出置場のこのカードと、手札の《X》のキャラを入れ替える（KMS/W133-T03）。 语义＝**所在区互换**：自身 → 手牌；手牌角色  ×3
- `SwapMemorySelfWithStageChar`  —— 思い出置場のこのカードと、舞台の《X》のキャラを入れ替える（KMS/W133-018 第2段）。 舞台角色 → 思い出置場；自身 → 该角色  ×2
- `SwapNamedAndSelf`  —— 自分の前列の「名」を1枚とこのカードを選び、それぞれを入れ替える  ×5
- `SwapOpponentTargetWithWaitingRoom`  —— 入れ替え：选中的对方角色 ↔ 对方休息室中符合条件的1张（由对方玩家选择）  ×83
- `SwapSelfWithFrontChar`  —— 自分の前列のキャラを1枚とこのカードを選び、入れ替える（506 BD/W125-039）  ×3
- `SwapSelfWithWR`  —— このカードと控え室のカードを入れ替え（506 BD/W125-010/049/052 等； args 为名（空格归一比较）或 cond（Ha  ×10
- `SwapSelfWithWRName`  —— 控え室の「名」1枚とこのカードを選び、入れ替える（自身→控室、名卡→自身格；SBY/W136-003）  ×10
- `SwapSelfWithWRorMemoryName`  —— 控え室**或**思い出置場の「名」1枚とこのカードを入れ替える（KMS/W133-039）。 名卡 → 自身原枠（stand）；自身 → 名  ×2
- `SwapTwoMyChars`  —— 自分のキャラを2枚選び、入れ替える  ×1
- `SwapWithMemory`  —— 思い出置場の「名」1枚とこのカードを選び、入れ替え、アンコールステップの 始めにそれらを入れ替える（DCT/S86-011/084/088   ×13
- `TargetBattleOpponent`  ×967
- `TargetBattlePair`  —— バトル中のキャラ（己方源卡与其战斗对手中在场者）  ×154
- `TargetCharacters`  —— 目标 = 自己的舞台角色（可按条件过滤，如赫波 'TargetCharacters MyCard'）  ×3536
- `TargetClockChars`  —— 自分のクロック置場のキャラ（492 CXトリガー回収等）  ×65
- `TargetFacing`  —— target = the opponent character facing the source (center stage)  ×60
- `TargetFacingChar`  —— このカードの正面のキャラ（554 GA18-075）  ×2
- `TargetFacingTargets`  —— 目标 = 面对我方目标卡的所有对方角色  ×1
- `TargetLocation`  ×8
- `TargetMyCharacterInBattle`  —— target = the character in battle (its battle opponent, or the card pro  ×159
- `TargetOpponentCharacters`  —— 目标 = 对手的舞台角色（可按条件过滤，如 相手のレベルN以上のキャラ）  ×1105
- `TargetOpponentWaitingRoom`  —— 目标=对方休息室（设 targets）  ×33
- `TargetPlayedCard`  ×27
- `TargetSelf`  ×759
- `TargetToDeckTopOrBottom`  —— その（バトル相手等の）カードを山札の上か下に置いてよい（GIM/W124-079）： 询问「是=放卡组底」；目标归谁则由目标 owner 的  ×3
- `TargetToStockTopOrBottom`  —— そのカードをストック置場の上か下に置いてよい（GIM/W124-057 控室→库存）： 询问「是=放库存底」（底=最旧位）  ×2
- `WRAllToDeck`  —— 控え室全部→山札 + 洗牌  ×14
- `WRAllToDeckShuffle`  —— 控え室のカードすべてを山札に戻し、シャッフル（样式级：全回山札，440 BD/WE42-050）  ×7
- `WRNameToDeckBottomRestSelf`  —— 費用：あなたの控え室の「名」を1枚山札の下に置き、このカードをレストする（BD/W54-071 等）  ×4
- `WaitingRoomToStockBottom`  —— 控え室の指定条件カードをN枚まで選び、ストック置場の下（底部）に置く 第二参数 "1" 表示必选 1 张（效果文"1枚選び"），否则至多 1  ×17
- `WaitingRoomToStockBottomN`  —— 控え室の《X》のキャラをN枚まで選び、ストック置場の下（底部）に置く  ×10
- `WaitingRoomToStockSameCount`  —— 控え室からカードを同じ枚数選び、ストック置場に置く  ×2

### 战斗与伤害（38）
- `BlockEncore`  ×16
- `BlockOpponentAct`  —— 本回合限制对方：再演/助太刀/事件/起能力/高潮  ×3
- `Brainstorm`  ×784
- `Burn`  ×1436
- `BurnChoice`  —— 相手にNダメージかMダメージを与える（选择伤害：效果使用者选一；AI/无 UI 取最大）  ×5
- `BurnOrClockToWR`  —— 『相手に1ダメージを与えるか、自分のクロック頂→控室』：效果方二选一（AI 默认烧血）  ×5
- `BurnPerMilledAlarmOrEvent`  —— 磨入卡中『アラーム』持ちカードかイベント 1 枚につき相手に 1 伤害（BD/W73-027 等）  ×4
- `BurnPerMilledEventOrSoul`  —— 磨入カード中「イベントかトリガーアイコンにsoul.gif」卡 1 枚につき N 傷害（UMA/W134-074 等： 逐张 deal_da  ×3
- `BurnSameAsCanceled`  —— 相手に同じダメージを与える（506 BD/W125-030 内層）：攻击伤害逐点独立 翻卡，被取消的就是翻到 CX 的那 1 点 → 重复   ×4
- `CantAttack`  —— このカードは(フロント)アタックできない：把标记挂到目标/源卡 （battle 攻击宣言检查；cont 每回合刷新保持）  ×13
- `CantBeReversed`  —— 内层【永】『…このカードはリバースしない』（多被 If(OpponentTurn) 条件包裹、 由 refresh_continuous 每  ×6
- `CantBeReversedTarget`  —— そのターン中、【リバース】しない（授予己方バトル中角色等，SFN/S108-051）： 给目标挂 CantReverse 免疫（battle  ×2
- `CantMove`  —— 『このカードは他の枠に動かせない』（样式级：引擎移动效果少，标记后无动作）  ×3
- `CantPlayNamedThisTurn`  —— そのターン中、あなたは「名」を手札からプレイできない（BAV/W129-038 系）。 ⚠ 不能像 OpponentCantPlayBack  ×5
- `CantStandNextTurn`  —— 次の(あなた/相手の)スタンドフェイズにスタンドしない：ci.cant_stand 一次性 标记——对应玩家下个竖立阶段跳过站起并消费（ba  ×60
- `DamageOpponent`  ×15
- `DamageOpponentSame`  ×8
- `DamageRepeat`  —— 相手にNダメージをM回与える（重复烧血，含刷新与取消判定）  ×39
- `DamageSelf`  ×2
- `ExtraCounterStep`  —— BD/WE35-42 白金燐子「あなたが『助太刀』を使った時、このステップの後に 追加のカウンターステップを得る」：置 game 标志，ba  ×1
- `ExtraTriggerCheck`  —— そのアタック中、トリガーステップにトリガーチェックをN回行う（541 ALL/S127-002 等） args[0] = 总次数 N（缺省   ×342
- `ExtraTurn`  —— 额外回合：本回合结束后同一玩家再行动一次  ×1
- `Rest`  —— Rest (no args): rest the chosen targets -- UMP9-style chains choose a   ×341
- `RestNamedAndSelf`  —— あなたのスタンドしている、「名」を1枚とこのカードをレストする（横置站姿指定名+自身费用，477 アイマス）  ×4
- `RestOtherAndSelf`  —— 他のあなたのキャラを1枚とこのカードをレストする（费用）  ×8
- `RestPlayInSameSlot`  —— 检索/控室卡放到其原枠【レスト】（复活原位：目标退场时记于 retired_from / _last_stage_pos；原枠被占/未知则任  ×54
- `RestSelf`  —— 默认レスト源卡；带条件（RestSelf 1 <cond>，如色/名限定站姿卡）则从己方站姿中选 N 张レスト  ×1448
- `RestStandingChar`  —— スタンドしているキャラを1枚選びレストする（382 BD/W95-025 事件）  ×2
- `RestTarget`  —— 目標角色レスト  ×57
- `RestToHand`  —— 「（選び）残りのカードを手札に加え」：targets 中仍留在牌库的卡进手牌 （已先被移到ストック等的选中卡按 zone 排除）——074   ×1
- `ReverseBattleOpponent`  —— このカードのバトル相手をリバースする（382 BD/W95-055 内層）  ×4
- `ReverseTarget`  —— そのキャラをリバースしてよい（目标反转）  ×175
- `Stand`  ×119
- `StandAllOpponentChars`  —— 相手のキャラすべてをスタンドする（BD/W47-036 等）  ×2
- `StandSelf`  —— このカードを【スタンド】する（554 GA19-076）  ×3
- `StandSwap`  —— 「Aを1枚とこのカードを選び、それぞれをスタンドして入れ替える」： args=选择条件（NameEquals/HasTrait/空=任意己方  ×52
- `StandTarget`  ×55
- `StandingCharToWR`  —— スタンドしている《X》のキャラを1枚選び、控え室に置く（382 BD/W95-072）  ×2

### 费用与代价（3）
- `CostOptions`  —— 费用选项（CostOptions 选项文本）；选择结果存 ctx.cost_option_choice  ×23
- `PayCost`  ×7059
- `PayStock`  ×1278

### 其它信息类（34）
- `AskDeclaredNumber`  —— 宣言数字（X=宣言值）。可选范围参数 [lo, hi]（如「0か1か2を宣言」RZ/S116-021）； 无参默认 1..50（宣言伤害数；  ×26
- `DeclareName`  —— 以下のカード名のうち選んだ1つを宣言し、このカードのカード名は 宣言した名としても扱う（舞台を離れるまで；时限样式级简化—— extra_n  ×1
- `DeclareSelfName`  —— 『あなたはこのカードのカード名を宣言してよい』（OVL/S62-093）： 宣言名 = 自身卡名（引擎无跨卡名引用机制，记录 declare  ×1
- `DeclareZoneSearchNameToHand`  —— 山札か控え室を宣言し、宣言した領域から指定名1枚まで選び手札に加える （山札を宣言したなら洗牌；KJ8/S123-069）  ×3
- `DeclareZoneSearchNameToStage`  —— 山札か控え室を宣言し、宣言した領域から指定名1枚まで選び舞台好きな枠に置く（OVL/SE54-74； 宣言用 choose_option 弹  ×2
- `DontStand`  —— このカードは(次の)あなたのスタンドフェイズにスタンドしない：目标默认=源卡 （自身副作用）；无 source 兜底时 targets 空则  ×54
- `LoadSavedTargets`  —— 恢复保存的目标（SaveTargets 之后：目标作为 marker 被处理过， 恢复 targets 供后续 GainPower 等作用于  ×7
- `NamedSlotPutAndMarkerUnder`  —— 『自分の「B」がいる枠に置き、その「B」をその「A」の下にマーカーとして 表向きに置く』（CSM/S96-T16）：targets=[控室选  ×2
- `PeekStockTop`  —— 自分のストックを1枚選び、見てよい（RZ/SE35-24；查看后放回）  ×1
- `PeekTop`  —— 自分の山札上N枚を見る（展示后原样放回，不改变顺序）  ×53
- `PeekTop1Search`  —— 山札上1枚（ctx.peeked 顶1，RevealUpTo 已翻）→ 满足条件则可加入手牌 （否/不满足 → 由后续 PutTheRest  ×7
- `PeekTopBothSides`  —— 自分の山札と相手の山札を上からN枚まで見て、元の順番で戻す（仅展示）  ×8
- `PeekTopKeep`  —— 己方版：山札上N枚まで見て、カードをM枚まで選び、山札の上に好きな順番で置き、 残りのカードを控え室に置く  ×67
- `PeekTopKeep2ToHand`  —— 山札上X枚見て、カードを2枚まで選び手札に加え、残りを控え室に置く  ×1
- `PeekTopRearrange`  —— 山札上N枚まで見て、山札の上に好きな順番で置く（玩家重排放回己方顶）  ×9
- `PeekTopThenMarkerFaceDown`  —— 自分の山札を上から1枚見て、このカードの下にマーカーとして裏向きに置く  ×36
- `PeekTopThenPlaceTopOrBottom`  —— 自分の山札を上から1枚見て、山札の上か下に置く（玩家选择）  ×115
- `PeekTopThenTopBottomOrWR`  —— 自分の山札を上から1枚見て、山札の上か下か控え室に置く（三选）  ×50
- `PeekTopThenTopOrWR`  —— 自分の山札を上から1枚見て、山札の上か控え室に置く（二选）  ×232
- `PeekTopToWRKeepTop`  —— 己方版：山札上N枚まで見て、カードをM枚まで選び、控え室に置き、残りの カードを山札の上に好きな順番で置く（VRG/WE52-59）——Pe  ×2
- `PlayCXFromHand`  —— 手牌CX→CX置場  ×2
- `PlayCardFromHand`  —— 手牌指定类型卡→场上（args 含 'ThisSlot' = 放效果源卡原枠——此卡先送控室/思い出后 手牌同名补位，IMC/W43-114  ×22
- `PlayCardFromSearch`  —— 检索到的卡放到场上（targets[0]，玩家选空枠；无空位则不放）；记录供 GainPowerTargeted  ×28
- `PlayEventFreeFromHand`  —— 手札のレベル条件と色条件を満たした「名」を1枚まで選び、コストを払わずにプレイする  ×6
- `PlayFromWRNoColor`  —— 控え室のカードを「そのメインフェイズ中、色条件免除で控え室からプレイ」 （BD/W95-107）：把目标卡移入手牌并挂 IgnoreColo  ×4
- `PlayFromWRWithoutColor`  —— 控え室の卡无视颜色条件打出（玩家选空枠；无空位则不放）  ×3
- `PlayRestFromSearch`  ×9
- `PlayRestInSlot`  —— 检索到的卡放到舞台空位（玩家选枠；无空位则不放）  ×2
- `Question`  ×4211
- `SaveTargets`  ×18
- `ScheduleEndOfTurnBurnSelf`  —— ターンの終わりに、あなたにNダメージを与える（DDD/S118-085 等）： 调度到 EndOfMyTurn 对己方玩家结算伤害（Dama  ×2
- `ScheduleMarkerToStageNextDraw`  —— マーカー延迟登场（次のドローフェイズ始め）：把刚放的 marker 卡排程放舞台  ×2
- `ScheduleOnDrawPhase`  —— 次のあなたのドローフェイズの始めに执行（スバル 思い出→舞台等）  ×36
- `ScheduleOnTurnEnd`  —— ターンの終わりに（自分のターン終了時）1回実行（UMA/W119-083 等；battle.py 1440 で発火）  ×2

### 其它（33）
- `BackRowDirectAttack`  —— 後列にスタンドしているこのカード…ダイレクトアタック（506 BD/W125-085 内層）： 允许把后列站立的此卡作为攻击者选择，其攻击按  ×4
- `CardAndMarkersToSelfMarkers`  —— 自分の「名」1枚(まで)選び、そのカードの下のマーカーすべてとそのカードを自身の下に マーカーとして置く（GIM/W124-078 段1）：  ×2
- `ClimaxSwapDeclare`  —— 山札か控え室を宣言→その領域の「A」か「B」CX1枚 と CX置場の「C」か「D」 CX1枚を選び、カード名が異なるなら入れ替え；山札宣言な  ×2
- `ClimaxZoneOrWRToDeck`  —— CX置場または控え室のCX→山札（简化：CX置場→山札顶）  ×2
- `ClimaxZoneToWR`  —— 自分のCX置場のCXをN枚→控え室  ×2
- `CxMarkerReplacement`  —— CXコンボ 换装（DDD/S118-003）：控室双名卡1枚→source 格（站姿登场）+ source→ 该卡下 marker（表向き）  ×6
- `ExpandTargetsToSameName`  —— 自分のキャラ1枚選んだ後：そのキャラと同じカード名の己方舞台キャラすべてを目标 （ISC/S110-110 アラーム：選んだキャラと同名すべ  ×2
- `FacingAndSelfCantSideAttack`  —— このカードの正面のキャラとこのカードはサイドアタックできない（382 BD/W95-083）： 自身挂 CantSideAttack（bat  ×4
- `GattaiOnSlot`  —— 合体正文（RZ/S68-036、DDD/S118-006/027/T07 等）：检索到的完全体 Y 置 source 同枠（站姿登场）；so  ×10
- `GrantCantReverse`  —— そのターン中、このカードは【リバース】しない（反转免疫标记）  ×53
- `GrantNestedAbilityToTarget`  —— 他の自分のキャラを1枚選び、そのターン中、この能力を与える（506 BD/W125-030）： 把「正在触发的嵌套 GainAbility」  ×4
- `GrantSelfHandBackup`  —— 手札条件性助太刀自授（DDD/S129-042/043/046 等）：自身 cont 树中的授出节点  ×35
- `GuessHandCX`  —— 好きな数を宣言、相手の手札のCX枚数 == 宣言数なら效果执行（近似：询问宣言数；SBY/W136-026/030）  ×6
- `IncShotDamage`  —— 此卡获得「射击伤害+N」标记（[[shot.gif]]効果伤害加成，battle 射击结算时 读取 extra_abilities 中 op  ×6
- `IncreaseMaxHandSize`  ×2
- `KeepRevealedToTop`  —— 已公开（ctx.peeked）的卡选 up to args[1] 张按喜欢顺序放回己方顶，其余送休息室  ×3
- `LinkClimaxNamesAsWR`  —— CX置場の『【リンク】X』を持つCXのカード名は控え室の同リンクCXと同じ名としても 扱う（PJS/S125-096 星乃一歌）：把控室同   ×2
- `MultipleChoiceQuestion`  —— args: text; children: option blocks (each child is Step('Option', [...  ×391
- `OppDeclareAndMarkersToWR`  —— 相手は好きな数を宣言し、あなたはこのカードの下のマーカーすべてを、控え室に置き、 それらのカードに相手の宣言したレベルのカードがないなら、…  ×3
- `OppStockToWRRefillSame`  —— 相手のストックすべて→控室 + 相手山札上から同数→ストック（RZ/S68-057 选项1）  ×2
- `OwnDeckTopToWaitingRoom`  —— 自分の山札を上からN枚まで見て、カードをN枚まで選び、控え室に置き、残りを山札に戻し、シャッフル（UMA/W119-074 滋養強壮ドリンク  ×5
- `PickOneToHandRestStock`  —— 『控え室の<cond>をN枚まで選び、1枚手札に戻し、残りをストック置場に置く』： 池中选 1 张入手，其余（未选走的候选）按序放入库存顶  ×7
- `PullToSelfFront`  —— 相手のキャラを1枚選び、このカードの正面の枠に動かす（拉怪，492）  ×2
- `ReplayGrantedAuto`  —— リプレイ（IMC/WE51-12/42 オールラブ・イズ・マイン ! 等）：选己方一张带 『このカードが手札から舞台に置かれた時』开头【自】  ×6
- `RzClearCenterFront`  —— RZ/S68-047：すべてのプレイヤーの前列の中央の枠（0-2）のキャラすべて→控室  ×1
- `RzClearStageKeepSource`  —— RZ/S46-080 段2：此カード以外の全プレイヤー舞台キャラ→控室 + 此卡マーカー全→控室 + 全プレイヤー控室→山札 + 洗牌  ×1
- `RzResetClockCharsWRToDeck`  —— RZ/S46-068：自分のクロック全→控室 + 全プレイヤーのキャラ全→手札 （マーカーも控室へ）+ 各プレイヤー控室全→山札 + 洗牌  ×2
- `SeqOption`  ×38
- `SeqOrder`  —— 次のNつの効果を好きな順番で1回ずつ行う：玩家自选执行顺序 （弹窗按点击顺序收集，先点=先执行）；AI/无交互按默认顺序。 args = [  ×18
- `UntilEndOfMyTurn`  —— ターンの終わりに（554 GA14-042 チェンジ尾段）：调度到本回合结束（_end_phase 触发）  ×3
- `UntilEndOfOpponentsTurn`  —— 次の相手のターンの終わりに：调度到对方回合结束（_end_phase 触发）  ×5
- `UntilStartOfNextMyDrawPhase`  —— 次のあなたのドローフェイズの始めに（554 GA06-048 等）：把 children 调度到 下次己方抽牌阶段开始执行（_fire_sc  ×6
- `UntilStartOfNextMyEncore`  —— 次のあなたのアンコールステップの始めに（554 GA18-072）：调度到下次己方 再演阶段开始（_encore_phase 触发）  ×11

## 二、真冗余 op：有实现、卡池从未产生（233）

### 条件与流程（7）
- `EndPeek`（effects.py:4299）
- `IfOther`（abilities.py:493）
- `IfOwner`（effects.py:6156） —— 条件针对源卡（拥有者）求值（如 GiveAll 'IfOwner InLocation CenterStage'）
- `IfThatCard`（effects.py:414） —— evaluate against ctx.targets[0] (or extra_target)
- `SetLevelMax`（effects.py:1711）
- `SetXToNumberOfCharacters`（effects.py:4546）
- `StopLoop`（effects.py:1652）

### 数值与属性（22）
- `AddCurrentToSavedTargets`（effects.py:6211）
- `AddSavedToCurrentTargets`（effects.py:1119） —— 维克托: deck-climax saved earlier joins the hand-climax just searched
- `AddToXValue`（effects.py:4552）
- `Change`（effects.py:5712） —— Change: exchange with specified card in specified zone
- `ChangeCost`（effects.py:6460） —— 改变此卡费用（手牌中；ChangeCost <n>）
- `ChangeRested`（effects.py:6319） —— 将目标变为横置状态
- `ClearRzProtect`（effects.py:3324）
- `CopyNamesFromTargets`（effects.py:1711）
- `CopyTraitsFrom`（effects.py:1711）
- `DivideXValue`（effects.py:1711）
- `GainChosenEffect`（effects.py:1711）
- `GainCost`（effects.py:8177）
- `GainEffectUntil`（effects.py:6522） —— same as GainEffect; the per-turn cleanup already removes it at the end
- `GainTriggerIcon`（effects.py:6466） —— 获得触发图标（如 AN-94: 高潮区有风触发时自身获得 LoneWind）
- `MultiplyXValue`（effects.py:4559）
- `OverrideTriggerIconEffect`（effects.py:6479） —— e.g. DOOR trigger override: mark the source; the trigger check consult
- `PerNamedBrainstormed`（effects.py:5952） —— 集中：それらのカードの「A」か「B」1枚につき children（按翻出的指定名卡计数）
- `ReduceAllAbilityCost`（effects.py:1711）
- `RefundTimesPerTurn`（effects.py:5939） —— player declined the effect: give back this turn's usage so it can trig
- `RemoveCurrentFromSavedTargets`（effects.py:1156）
- `RemoveTrait`（effects.py:2013）
- `SubtractFromXValue`（effects.py:4555） —— e.g. M4A1: X = 5 - 对方空位/反转数

### 移动与区域（123）
- `AllPlayersClockBottomToWR`（effects.py:3575） —— すべてのプレイヤーは自分のクロックの下からN枚までを、控え室に置く（AMG/W121-039） 时钟区底部 = index 0（与 Send
- `BlindStock`（effects.py:4565） —— put the top card of the deck face-down into the stock
- `Bond`（effects.py:5590） —— Bond <name1>|<name2>: choose 1 card of the given name(s) from the wait
- `Bounce`（effects.py:1551） —— 弹回手牌：目标返回其拥有者的手牌（HK416 选对方角色回手 / AUG 自回）
- `Choose`（effects.py:1223）
- `ChooseAct`（effects.py:1711）
- `ChooseAnyTrait`（effects.py:1789） —— 选择任意特征（从目标卡的特征或常见特征）
- `ChooseCard`（effects.py:1078）
- `ChooseCharacter`（effects.py:881） —— 从当前目标中选 1 个满足条件的角色（ChooseCharacter <cond>）
- `ChooseCharactersFromTargets`（effects.py:1216） —— choose N-M characters from the current targets
- `ChooseMultipleCharacters`（effects.py:1101）
- `ChooseRandomTarget`（effects.py:6192）
- `DeckPeekTopKeepOrWR`（effects.py:4401） —— 自分の山札を上から1枚見て、山札の上か控え室に置く（玩家选择，475 アイマス TD）
- `DeckTopMillTrackLevel`（effects.py:11029） —— 費用：山札上1枚→控え室、そのレベルを ctx.cost_mill_level に記録（UMA/W119-018 等）
- `DeckTopToStockBottom`（effects.py:6736） —— 自分の山札の上から1枚までを、ストック置場の下に置く（556 GBF/S134-087）
- `Exchange`（effects.py:1123） —— swap the target cards between deck and hand (e.g. 维克托: 卡组/手牌 的风高潮互换位置)
- `Flicker`（effects.py:5601） —— send each target to memory, then return it to any open position of its
- `HandAction`（effects.py:1711）
- `HandAllToWaitingRoom`（effects.py:10447） —— 费用：手札すべてを控え室に置く（554 GA18-075）
- `HandClock`（effects.py:6412） —— 选手牌 1 张卡放入时计区
- `HandNamedToMemory`（effects.py:10833） —— 费用：手札の「名」を1枚思い出にする（OVL/S99-091 等）
- `HandTraitCharToMemory`（effects.py:10848） —— 费用：手札の《X》のキャラを1枚思い出にする（KMS/W133-043/043S/063/063S）
- `LevelUp`（effects.py:1711）
- `MarkerCardToStageDirect`（effects.py:9417） —— 延迟调度执行体：把 marker 状态的卡放到舞台任意空位（stand）
- `MarkerFromMemory`（effects.py:1711）
- `MarkerFromWRFaceDown`（effects.py:5716） —— 费用：控え室の「名」を1枚このカードの下にマーカーとして裏向きに置く（492）
- `MarkerFromWRFaceUp`（effects.py:5731） —— 费用：控え室の「名」を1枚このカードの下にマーカーとして表向きに置く（KJ8/S123-009/078）
- `MarkerSelfUnderOther`（effects.py:1711）
- `MarkerTargetsUnderSavedTarget_FaceDown`（effects.py:1586） —— 目标 = 保存目标下的指示物（标记背面）
- `MarkerToWR`（effects.py:10534） —— 费用：このカードの下のマーカーをN枚控え室に置く（311 W82-094 / 556 GBF/S134-065）
- `MemoryMarkerUnderSelf`（effects.py:10470） —— 费用：思い出置場の指定名1枚をこのカードの下にマーカーとして表向きに置く（238 W60-051）
- `MemoryNamedToHand`（effects.py:10521） —— 费用：思い出置場の指定名1枚を手札に戻す（311 W82-088）
- `MemoryNamedToWR`（effects.py:10487） —— 费用：思い出置場の指定名1枚を控え室に置く（311 W82-034）
- `MemoryNamedToWRN`（effects.py:10500） —— 費用：思い出置場の指定名 N 枚を控え室へ（記憶【起】宣言費，UMA/W106-035）
- `MillBottom`（effects.py:1711）
- `MillOpponentBottom`（effects.py:4464） —— put the bottom N cards of the opponent's deck into their waiting room;
- `MoveCards`（effects.py:1254）
- `MoveMarkersFromNamedToSelf`（effects.py:10743） —— 费用：他の前列のマーカーを持つ「名」1枚とそのマーカーすべてをこのカードの下に表向きで移す（541 ALL/S127-079）
- `MoveToFacing`（effects.py:1711）
- `MoveToOpenPositionWithOpponent`（effects.py:5674） —— move the source to an open position and the battle opponent to an open
- `MoveToOpenPositionWithoutOpponent`（effects.py:1711）
- `NarrowToHighestLevel`（effects.py:6281）
- `NarrowToHighestPower`（effects.py:1813）
- `NarrowToLowestPower`（effects.py:1808）
- `OpponentBrainstorm`（effects.py:1760） —— 对手集中：对手翻 N 张进休息室
- `OpponentChooseCardsFromTargets`（effects.py:1085） —— opponent chooses from the current targets
- `OpponentChooseCharactersFromTargets`（effects.py:1686） —— 对手从当前目标中选择角色
- `OpponentChooseNumber`（effects.py:1711）
- `OpponentLevelSwap`（effects.py:6823） —— あなたは相手のレベルN以上のキャラ1枚を選んでよい。そうしたら、相手は自分の 控え室のレベルＸ（Ｘ=選んだレベル-1）以下のキャラ1枚を選び
- `OpponentManualTimingTrigger`（effects.py:1671）
- `OpponentMessage`（effects.py:1074）
- `OpponentMoveToOpenPosition`（effects.py:1711）
- `OpponentMultipleChoiceQuestion`（effects.py:550）
- `OpponentPay`（effects.py:6266）
- `OpponentPlaceOnStage`（effects.py:6276）
- `OpponentRefresh`（effects.py:2898）
- `OpponentView`（effects.py:1677） —— 对手查看（展示给对手的日志/弹窗）
- `PlaceOnRememberedSlot`（effects.py:1179） —— move each target into the remembered stage position
- `PlaceSelfOnSourceSlotRest`（effects.py:4161） —— 『このカードをこのカードがいた枠に【レスト】して置いてよい』（KJ8/S123-064 赋予能力） 自身离场后回到原枠并以レスト状态登场（枠
- `Refresh`（effects.py:4562）
- `ReorderOpponentsStageToMemory`（effects.py:1711）
- `ReturnFromWRToDeck`（effects.py:10928） —— 費用：あなたの控え室の(《X》の)キャラをN枚山札に戻し、その山札をシャッフルする args: <n> [<cond>] [Shuffle]
- `Reveal`（effects.py:4227）
- `RevealHand`（effects.py:6255）
- `RevealHandNamedLevelMatch`（effects.py:10573） —— 费用：手札のレベル置場のキャラと同じカード名のキャラを1枚公開する（506 BD/W125-071/074/095）
- `RevealHandNamedToStock`（effects.py:10976） —— 費用：手札の「指定名」を1枚公開し、ストック置場に置く（BD/WE35-02 CXコンボ）
- `Revive`（effects.py:1557） —— 复活：目标（休息室角色）放回其原位置（横置）
- `SearchLocationForMultipleTargets`（effects.py:6216） —— SearchLocationForMultipleTargets <zone> <n> <cond>
- `SelfAsMarkerUnderNameContains`（effects.py:10776） —— 費用：このカードをカード名に「X」を含むキャラの下にマーカーとして表向きに置く （KJ8/S123-048；source 自身离开舞台成为该
- `SelfToMarkerNamedFront`（effects.py:10712） —— 费用：このカードを表向きで他のあなたの前列の「名」のマーカーにする（541 ALL/S127-031 等）
- `SelfToWR`（effects.py:10515） —— 費用：このカード（source・思い出にいる）を控え室へ（記憶【起】宣言費，UMA/W106-035）
- `SelfUnderNamedMarker`（effects.py:9792）
- `Send`（effects.py:11041） —— Send <n> <zone> <cond>  (characters from own stage to a zone)
- `SendAllStageChars`（effects.py:9789）
- `SendClimax`（effects.py:11011） —— SendClimax <zone>: send the climax from the climax area to a zone (cos
- `SendClimaxNamedMemory`（effects.py:10561） —— 费用：CX置場の「指定名」を1枚思い出にする（506 BD/W125-078）
- `SendClimaxTriggerIcon`（effects.py:10544） —— 费用：CX置場のトリガーアイコンが<icon>のCXを1枚控え室に置く（556 GBF/S134-031）
- `SendFromHand`（effects.py:1730） —— 从手牌送出（SendFromHand <zone> <cond>）
- `SendFromMemoryToWaitingRoom`（effects.py:3764） —— 记忆区 -> 休息室（可带条件）
- `SendFromWaitingRoom`（effects.py:1823） —— 从休息室送出（SendFromWaitingRoom <zone> <cond>）
- `SendFromWaitingRoomToBottom`（effects.py:10988） —— SendFromWaitingRoomToBottom <n> <zone> <cond>
- `SendHandToClock`（effects.py:10762） —— 费用：手牌中符合条件 N 张放时钟区（手札の<特征>のキャラをN枚クロック置場に置く）
- `SendHandToClockBottom`（effects.py:10798） —— 費用：手札を1枚クロック置場の下に置く（AMG/W121-060；clock index 0 = 底部）
- `SendMarker`（effects.py:1627） —— 指示物送入目标区（SendMarker <zone>）
- `SendStageCharDeckBottom`（effects.py:10729） —— 费用：他のあなたの舞台のキャラを1枚山札の下に置く（541 ALL/S127-012）
- `SendStageCharToStock`（effects.py:10290） —— 费用：己方舞台其他角色 N 张送库存顶（他のあなたの舞台のキャラをN枚ストック置場に 置く；DDD/S118-051 等）
- `SendStageNamedToHand`（effects.py:9809）
- `SendStageNamedToMemoryFaceDown`（effects.py:9817） —— 与站姿版的唯一差别：**不要求【スタンド】**
- `SendStageOtherChar`（effects.py:10432） —— 费用：他のあなたの舞台の《X》のキャラをN枚控え室に置く（554 GA06-050）
- `SendStageOtherToHand`（effects.py:10358） —— 费用：他のあなたの舞台のキャラを1枚手札に戻す（238 W60-009）
- `SendStageOtherToHandTrait`（effects.py:10370） —— 費用：他のあなたの舞台の《X》のキャラを1枚手札に戻す（UMA/W119-090 等 特徴付き版）
- `SendStageStandingNamedToMemory`（effects.py:9813）
- `SendStageStandingTraitCharToWR`（effects.py:10862） —— 费用：他のあなたの舞台の【スタンド】している《X》のキャラを1枚控え室に置く （KMS/W133-067/067S）
- `SendStandingSelf`（effects.py:9835） —— 站姿自身送 WR 费用（TAL/S126-045 等）：源不在舞台/非站姿不可付
- `SendToMemoryFaceDown`（effects.py:3770） —— 背面朝上送入记忆区（标记 facedown）
- `ShuffleFromWaitingRoom`（effects.py:1739） —— 将休息室洗回卡组（ShuffleFromWaitingRoom）
- `ShuffleLocation`（effects.py:4321）
- `ShuffleTime`（effects.py:1711）
- `StageCharToOwnMarker`（effects.py:9799）
- `StockClock`（effects.py:1749） —— 库存顶 1 张放入时计区（StockClock）
- `StockSwap`（effects.py:4577） —— 雷电: 对方将所有库存卡送入休息室，再从卡组顶补相同张数进库存
- `StockTopToClock`（effects.py:11056） —— 費用：ストックの上から1枚をクロック置場に置く（库存顶1张→时钟）
- `StockTopToWRUpTo`（effects.py:3536） —— 『自分のストックの上からN枚までを、控え室に置く』：至多 N 张（可 0）
- `TargetAll`（effects.py:6187）
- `TargetBottom`（effects.py:790）
- `TargetBrainstormed`（effects.py:805） —— cards revealed by the most recent Brainstorm (now in waiting room)
- `TargetFormerMarkers`（effects.py:1711）
- `TargetMarkersUnderTargets`（effects.py:1576） —— 目标 = 目标卡下的全部指示物
- `TargetNthCardFromBottom`（effects.py:6205）
- `TargetNthCardFromTop`（effects.py:6199）
- `TargetOther`（effects.py:1161） —— prefer the card that matched the preceding IfOther condition; otherwis
- `TargetOwner`（effects.py:1818） —— 目标 = 源卡拥有者（通常配合后续命令；简化为源卡自身）
- `TargetRemembered`（effects.py:1193）
- `TargetRestedToPayCost`（effects.py:1850）
- `TargetSavedTargets`（effects.py:1153）
- `TargetSent`（effects.py:1682） —— 目标 = 刚送入休息室的卡（别名 last_paid_cards）
- `TargetSentToPayCost`（effects.py:6290） —— 目标 = 刚支付费用时送入休息室的卡
- `TargetTop`（effects.py:701）
- `TopCardToClock`（effects.py:7604）
- `WRCharToLevel`（effects.py:11122） —— 費用：あなたの控え室の《X》のキャラを1枚レベル置場に置く（SBY/W114-028 経験費用）
- `WRNamedToClock`（effects.py:10633） —— 费用：控え室の「名」を1枚クロック置場に置く（440 BD/WE42-043）
- `WRTraitsToClockBottom`（effects.py:10646） —— 费用：控え室の《A》か《B》のキャラをN枚クロック置場の下に置く（440 BD/WE42-050 加速）
- `WRTraitsToDeck`（effects.py:10597） —— 费用：控え室の《A》か《B》のキャラをN枚山札に戻し、シャッフル（382 BD/W95-020）

### 战斗与伤害（27）
- `Backup`（effects.py:6377） —— 作为助太刀使用时给目标/防御角色 +N 力量
- `BlockOpponentBackup`（effects.py:576） —— 本回合限制对方：再演/助太刀/事件/起能力/高潮
- `BlockOpponentClimax`（effects.py:576） —— 本回合限制对方：再演/助太刀/事件/起能力/高潮
- `BlockOpponentEncore`（effects.py:576） —— 本回合限制对方：再演/助太刀/事件/起能力/高潮
- `BlockOpponentEvents`（effects.py:576） —— 本回合限制对方：再演/助太刀/事件/起能力/高潮
- `BurnSelf`（effects.py:2893） —— 自己受到 N 点伤害（如爆炸桶）
- `CannotReceiveXOrMoreDamageFromAutoEffects`（effects.py:1711）
- `CannotRecieveXOrMoreDamageFromAutoEffects`（effects.py:1711）
- `CannotStand`（effects.py:6111） —— このカードは(次の)あなたのスタンドフェイズにスタンドしない：目标默认=源卡 （自身副作用）；无 source 兜底时 targets 空则
- `CantPlayEventBackupInBattle`（effects.py:8285） —— このカードのバトル中、すべてのプレイヤー/相手は…プレイできない（样式级：挂卡全程近似）
- `Fusion`（effects.py:5708） —— Fusion: search memory+waiting room for combo character, put on stage
- `Heal`（effects.py:3793） —— 回血：时计区顶（最后放入，clock[-1]）1 张送休息室
- `RestNamedStanding`（effects.py:10662） —— 费用：他のあなたのスタンドしているカード名に「A」か「B」か「C」を含むキャラを1枚レストする（311 W82-081）
- `RestOtherStanding`（effects.py:5758） —— 費用/効果：他のあなたの【スタンド】しているキャラを N 枚【レスト】する（492）。 args 可带条件（jp 翻译把特征写在这里，如 `
- `RestOtherStandingTraitAndSelf`（effects.py:4089） —— 他のあなたのスタンドしている《X》のキャラを1枚と、このカードをレストする（151 アイマス W41）
- `RestStandingSelf`（effects.py:10465） —— 费用：【スタンド】しているこのカードを【レスト】する（554 GA18-075）
- `RestTrait`（effects.py:10676） —— 费用：あなたの《X》のキャラをN枚レストする（548 W137-009）
- `Reverse`（effects.py:3800）
- `ReverseTargetOrder`（effects.py:1711）
- `ReverseTargets`（effects.py:796） —— ReverseTargets <zone>: replace targets with every card in that zone th
- `Sacrifice`（effects.py:3781） —— 牺牲：目标送入休息室（Sacrifice <n> <cond>）
- `Shift`（effects.py:6325） —— 换装（Shift/ClockShift）：选手牌 1 张卡，与时计区中的此卡交换
- `SkipTheBattle`（effects.py:1711）
- `SkipToEndPhase`（effects.py:1786）
- `Sunder`（effects.py:1635） —— 分离指示物：将源卡下指定名字的指示物放到舞台空位
- `TriggerCheck`（effects.py:6572） —— perform an additional trigger check during this attack 无参形态 = 额外 1 次（卡
- `TriggerCustomEvent`（effects.py:6554）

### 费用与代价（2）
- `ForcePayCost`（effects.py:6294） —— 强制付费（不询问）：ForcePayCost <cost segment> { body }
- `Requirement`（effects.py:6454） —— 条件标记：满足条件时才执行子块（Requirement <cond>）

### 其它信息类（28）
- `AIChoice`（effects.py:666） —— AI hint for choice; human path ignores 'RestAndMoveToBackstage' 提示：后续 
- `AI_BecomeAttacker`（effects.py:1711）
- `CheckAndAdd`（effects.py:5691） —— CheckAndAdd N cond: look top N, add 1 matching to hand, rest to WR
- `CheckForEmptyDeck`（effects.py:3759） —— 若牌库为空则刷新（用于防止空牌库判负的场合）
- `DoPendingMarkerCollect`（effects.py:5521） —— MarkerSwapBackAndCollect 的回合末执行：src（当前为场上卡的 marker）回场原枠、 原持有者（场上的名1卡）成
- `DoPendingMarkerSwapBack`（effects.py:6915） —— MarkerNamedSwapSelf 的回合末换回：名卡回 src 下 marker、src 回场原枠
- `DoPendingSwapBack`（effects.py:7579） —— SwapWithMemory 的定时换回（StartMyEncorePhase）：名卡→思い出、此卡→原枠
- `FirstTarget`（effects.py:901） —— 取第一个目标
- `FlipCardsFaceDown`（effects.py:1846）
- `FlipFaceUp`（effects.py:3777）
- `FlipLevelFaceDown`（effects.py:10883） —— 费用：あなたのレベル置場の表向きのカードをN枚裏向きにする（ISC/S110-073/109、UMA/W134-056 等经验系）
- `FlipSelfFaceDown`（effects.py:10878） —— 费用：表向きのこのカードを裏向きにする
- `ForEachTarget`（effects.py:905） —— 对每个目标依次执行子块
- `ManualTimingTrigger`（effects.py:1668） —— 手动触发指定时机（如 OnClimaxPlay / OnSpecificClimaxPlay X）
- `Message`（effects.py:663）
- `MessageOpponent`（effects.py:1711）
- `Peek`（effects.py:4275）
- `PlayClimax`（effects.py:1655） —— 将目标/手牌中的 1 张高潮放入高潮区
- `PlayEvent`（effects.py:6386） —— 从手牌选择 1 张事件卡并使用（PlayEvent）
- `Question_Obvious`（abilities.py:462）
- `RememberSlot`（effects.py:1174） —— remember the source's current stage position
- `ResolveInAnyOrder`（effects.py:1711）
- `ScheduleEffect`（effects.py:6547） —— register children to run when a custom event fires (e.g. 'Toast'); the
- `ScheduleEffectForTargets`（effects.py:5916） —— register a delayed effect on each target, fired at the given timing (e
- `ScheduleEffectWithTargets`（effects.py:588） —— 与 ScheduleEffectForTargets 相同（目标已选）
- `ScheduleRepeatingEffect`（effects.py:1711）
- `SelectableWithTriggerIcon`（effects.py:1711）
- `View`（effects.py:5618） —— look at up to N cards from the top of the deck and put them back in th

### 其它（24）
- `BecomeNewBattleOpponent`（effects.py:6371） —— 目标成为源卡的新战斗对手
- `CXZoneNamedToWR`（effects.py:11019） —— 費用：あなたのCX置場の「名」を1枚控え室に置く（UMA/W119-090 等）
- `CardsInAreaLoseAllNames`（effects.py:1711）
- `CounterStep`（effects.py:1711）
- `CxMarkerSwapBack`（effects.py:3990） —— ターン終わり：marker 中的源卡放回原格，登场的休息室卡收回为源卡的 marker
- `FacingSoulMinus1`（effects.py:7021） —— このカードの正面のキャラのソウルを-1（556 GBF/S134-083）：cont 把标记挂到 此卡（每回合刷新保持），battle 结算
- `OptionalExec`（effects.py:6441） —— 玩家可选执行的整组效果（『…してよい』整体可选——シャルティア型 CX 送忆回场等）：human 询问确认后执行 children；AI/无
- `OrFewer`（abilities.py:657）
- `OrGreater`（abilities.py:655）
- `OrLess`（abilities.py:657）
- `OrMore`（abilities.py:655）
- `PopTargets`（effects.py:6172）
- `PopX`（effects.py:6182）
- `PushTargets`（effects.py:6167）
- `PushX`（effects.py:6177）
- `X`（effects.py:14343）
- `XValue`（effects.py:14343）
- `characters`（effects.py:1223）
- `end`（effects.py:1223）
- `gain`（effects.py:1223）
- `of`（effects.py:1223）
- `to`（effects.py:1223）
- `until`（effects.py:1223）
- `up`（effects.py:1223）

## 三、空实现 / 忽略标记 op（分支体只有 return，46）

出现在 `if op in (...): return` 清单里 —— **本函数没有动作**。两类要分清：

- **声明型标记**：字符串出现在 `abilities/game/battle` 中 ⇒ 由别处消费，属设计如此；
- **无消费点**：除解析器产出外，引擎任何文件都不引用 ⇒ 该效果目前**完全不生效**，优先排查。

### 3.1 无消费点（卡池在用）
- `CanSendMarkersToPayFor`（effects.py:8296）**卡池在用 ×2**
- `CannotMoveOrReturn`（effects.py:8300）**卡池在用 ×2**
- `DelayAtAttackEnd`（effects.py:8379）**卡池在用 ×3**
- `FacingPowerCompareToClock`（effects.py:8419）**卡池在用 ×2**
- `MarkerOtherUnderThis`（effects.py:1583）**卡池在用 ×5** —— 条件：此卡下存在指示物（也作为命令直接通过）
- `OpponentChoosesRevealedCharOrEventToHand`（effects.py:8719）**卡池在用 ×18**
- `OpponentPeekTopKeep1`（effects.py:7925）**卡池在用 ×2**
- `Option`（effects.py:7671）**卡池在用 ×827** —— 多选一选项容器（子步骤由 MultipleChoiceQuestion 驱动）
- `ReplaceAttackDamageWithRepeat`（effects.py:7360）**卡池在用 ×7**
- `SendSelfAtMyEncore`（effects.py:7379）**卡池在用 ×6**
- `SendSelfAtOpponentEncore`（effects.py:7381）**卡池在用 ×2**
- `SideAttackNoSoulLoss`（effects.py:7383）**卡池在用 ×28**
- `SwapBackAtEncore`（effects.py:7438）**卡池在用 ×6**

### 3.2 声明型标记（别处消费，卡池在用）
- `AssistTargetFilter`（effects.py:376）×106 —— 応援目标筛选声明（レベルN以上 等）：由 abilities._apply_cont 的 Assist 分支消费并据此过
- `AttackBackRowInstead`（effects.py:8294）×2
- `PlayCostZeroWithBounce`（effects.py:8135）×3 —— プレイコスト代用（永）·回手版：「手札のこのカードをプレイするにあたり、自分の「名」を 1枚選び、手札に戻してよい→コス
- `PlayCostZeroWithDiscard`（effects.py:8141）×6 —— プレイコスト代用（永）：「手札のこのカードをプレイするにあたり、自分の「名」を 1枚選び控え室に置いてよい→コスト0」—
- `Tag`（effects.py:6578）×104 —— informational / unsupported-but-ignorable

### 3.3 空实现且卡池未用
- `AINote`（effects.py:6578） —— informational / unsupported-but-ignorable
- `Act`（effects.py:6578） —— informational / unsupported-but-ignorable
- `Act_Backup`（effects.py:6578） —— informational / unsupported-but-ignorable
- `ActivationRequirement`（effects.py:6578） —— informational / unsupported-but-ignorable
- `Alarm`（effects.py:6578） —— informational / unsupported-but-ignorable
- `Auto`（effects.py:6578） —— informational / unsupported-but-ignorable
- `AutoIfAndOnlyIf`（effects.py:6106）
- `BrainstormTrigger`（effects.py:6578） —— informational / unsupported-but-ignorable
- `CannotDamagePlayer`（effects.py:8298）
- `Combo`（effects.py:6578） —— informational / unsupported-but-ignorable
- `EffectNote`（effects.py:1702） —— 效果注释（无动作）
- `EffectText`（effects.py:6578） —— informational / unsupported-but-ignorable
- `EndRepeat`（effects.py:6578） —— informational / unsupported-but-ignorable
- `FlipFaceDown`（effects.py:6578） —— informational / unsupported-but-ignorable
- `IfCondition`（effects.py:7674） —— 条件容器（无实际执行，条件由外层 If 处理）
- `InLevel`（effects.py:1757） —— 条件/标记：此卡在等级区时（命令用法视为通过）
- `InMemory`（effects.py:6578） —— informational / unsupported-but-ignorable
- `InWaitingRoom`（effects.py:6578） —— informational / unsupported-but-ignorable
- `Quick`（effects.py:6578） —— informational / unsupported-but-ignorable
- `Resonate`（effects.py:6578） —— informational / unsupported-but-ignorable
- `Slow`（effects.py:6578） —— informational / unsupported-but-ignorable
- `TempLabel`（effects.py:6578） —— informational / unsupported-but-ignorable
- `Text`（effects.py:6578） —— informational / unsupported-but-ignorable
- `TimesPerTurn`（effects.py:5937）
- `Trait1`（effects.py:6578） —— informational / unsupported-but-ignorable
- `Trait2`（effects.py:6578） —— informational / unsupported-but-ignorable
- `Trigger`（effects.py:6578） —— informational / unsupported-but-ignorable
- `Wait`（effects.py:3790） —— 短暂停顿（UI 表现；引擎中视为瞬时）

## 四、幽灵 op：卡池会产生、引擎源码无此字符串（1）
- `EffectNoteDeckRule`  ×61  ← 需确认是否静默失效

## 五、条件（`If` 首个参数）

### 在用（170）

**数值与属性**：`AddedToHand`×20、`NoFacingOpponent`×2、`NoOtherFrontChars`×19、`NoOtherFrontRestChars`×128

**移动与区域**：`AllMyCharsHaveTrait`×591、`ClockCountGte`×8、`ClockInZone`×32、`ClockTopHasAlarm`×19、`ClockTopHasAlarmShift`×6、`LevelZoneHasColor`×15、`LevelZoneHasName`×58、`LevelZoneHasTrait`×5、`LevelZoneNameEither`×1、`MarkerColorExists`×4、`MarkerCount`×2、`MarkerHasName`×2、`MarkerNameContains`×9、`MarkersUnderThis`×211、`MemoryHasName`×133、`MemoryHasNameAtLeast`×34、`MemoryNameContains`×4、`MemoryNameCountGte`×63、`MemoryTraitCountGte`×49、`MilledAllHasTrait`×6、`MilledColorCount`×3、`MilledColorCountGte`×5、`MilledColorPresent`×4、`MilledHasClimax`×46、`MilledHasEvent`×9、`MilledHasLevelGte`×28、`MilledHasLevelLte`×16、`MilledHasName`×16、`MilledHasTrait`×7、`MilledHasTriggerIcon`×12、`MilledLastIsCharOrEventLevelGte`×3、`MilledLastIsName`×2、`MilledLastSoulOrTreasure`×4、`MilledLevelGte`×2、`MilledLevelLte`×14、`MilledNameContains`×3、`MyCharsLte`×1、`MyCharsWithColors`×27、`MyCharsWithTrait`×571、`MyFrontOtherAllStanding`×1、`MyFrontStageContainsName`×2、`MyHandLtOpponent`×1、`MyNameContainsAll`×6、`MyNameContainsCount`×15、`MyNameContainsEither`×17、`MyOrOpponentStageLevelGte`×4、`MyPhaseClimaxOrAttack`×1、`MyStageContains`×8、`MyStageContainsName`×26、`MyStageName3`×4、`MyStageName4`×4、`MyStageName5`×5、`MyStockCountGte`×1、`MyTraitOrNameCount`×1、`MyTurn`×1583、`OpponentBrainstormClimaxGte`×2、`OpponentCharsLte`×6、`OpponentClimaxAnyInZone`×25、`OpponentFrontCount`×38、`OpponentHandHasClimax`×1、`OpponentMilledClimax`×2、`OpponentStageContainsLevelGte`×25、`OpponentStockCountGte`×3、`OpponentStockLte`×1、`OpponentTurn`×112、`RevealedAny`×69、`RevealedCardLevelGte`×33、`RevealedCardLevelLte`×25、`RevealedCardNameOrLevel`×3、`RevealedCardNameOrLevelLte`×2、`RevealedCardTrait`×49、`RevealedHasClimax`×3、`RevealedHasTrait`×32、`RevealedIsClimax`×2、`RevealedNameContains`×13、`RevealedTraitOrEvent`×19、`RevealedTraitOrName`×35、`RevealedTriggerIcon`×8、`SelfStanding`×4、`StageColorCountGte`×78、`StageContains`×3、`TargetCountGte`×33、`TargetHasNoMarker`×2、`TargetsFirstHasAlarm`×4、`WRClimaxColorCount`×2、`WRContainsNameAtLeast`×29、`WRHasEvent`×7、`WRHasEventDiffNameFromSelf`×2、`WRNameContainsAll`×4

**战斗与伤害**：`BattleOpponentLevelGtOpponentLevel`×215、`BattleOpponentLevelLte`×313、`BattleOpponentLevelLteSelfLevel`×5、`BattleOpponentTrait`×2、`BrainstormedClimaxGte`×144、`DamageRevealedNthIsClimax`×3、`TriggerIcon`×3、`TriggerIconCXInWaitingRoom`×62、`TriggerIconCXInZone`×11

**费用与代价**：`CostWRGte`×2、`PayCostChosen`×18

**其它信息类**：`DeclaredDeck`×10、`DeclaredLevelMissingAmongMarkers`×3、`EffectWRHasClimax`×2、`PlayedCardNoMarker`×74、`PlayedEventThisTurn`×2、`PlayedThisTurn`×256

**其它**：`AlwaysTrue`×30、`AnotherDamageCanceledThisTurn`×2、`AnyPlayerHasLevel`×2、`BackLeftSelf`×5、`BackRightSelf`×5、`CardInLevelZone`×55、`CardLevel`×4、`CenterFrontNameContains`×4、`CenterFrontOtherPresent`×2、`CenterFrontSelf`×82、`CenterFrontTraitPresent`×2、`ChosenAny`×6、`ClimaxAnyInZone`×99、`ClimaxAnyInZoneTriggerIcon`×86、`ClimaxInZone`×1624、`ClimaxInZoneOrWR`×1、`ClimaxZoneColor`×3、`ClimaxZoneNameEither`×3、`Compare`×1820、`CounterCharInZones`×17、`DrewAny`×2、`EventsNameContainsInWR`×2、`FacingCardLevel`×100、`FacingCharColorIn`×4、`FacingCharReversed`×7、`FacingOpponentChar`×21、`FrontLeftSelf`×3、`FrontRightSelf`×3、`FrontRowSelf`×543、`HasTarget`×1、`HasTrait`×796、`InHandSelf`×41、`InLocation`×281、`IsCharacter`×1、`IsColor`×22、`LastChosenLevel`×14、`LastDamageCanceled`×21、`LastDiscarded`×4、`LastMovedCardName`×1、`LastMovedToHand`×3、`LastMovedToStock`×14、`LastRevealedLevel`×4、`LocationContains`×9、`NameContains`×32、`NameEquals`×183、`Other`×820、`OtherBackNameCountGte`×2、`OtherBackRowContainsName`×20、`OtherCharHasMarkers`×4、`OtherCharLevelGte`×4、`OtherCharsWithTrait`×2929、`OtherFrontStageContainsName`×62、`OtherFrontStageNameContains`×2、`OtherHasAlarmShiftChar`×4、`OtherMyCharsGte`×169、`OtherMyCharsLte`×27、`OtherRestTraitCharExists`×8、`OtherStageContainsName`×190、`OtherStageNamedCount`×6、`OtherTraitPresent`×26

### 冗余候选（引擎有判断、卡池未用，87）

**条件与流程**：`If`

**数值与属性**：`No`、`NoBackstageChars`

**移动与区域**：`All`、`AllCards`、`AllOppFrontReversed`、`HandContains`、`LevelLteMyLevel`、`LevelOrClockColorCount`、`LevelOrLess`、`MarkerNameAny`、`MemoryColorCountGte`、`MilledCountInWaitingRoom`、`MilledTriggerIconTotal`、`My`、`MyCard`、`MyCharacter`、`Opponent`、`OpponentCard`、`OpponentCharacter`、`OpponentHasEarlyPlay`、`RevealedCardIsEvent`、`RevealedCardName`、`SelfInFront`、`TargetCharTrait`、`TargetsContain`、`WRContains`、`WaitingRoomHasName`

**战斗与伤害**：`CannotSideAttack`、`TriggerIconCXInWR`

**费用与代价**：`Cost`、`CostLte`、`CostMillLevel`、`CostOrLess`

**其它信息类**：`PlayedThisTurnName`

**其它**：`Alarm`、`Answer`、`Any`、`AnyCard`、`AnyCharacter`、`CardLevelEqLastChosen`、`CardType`、`Climax`、`ClimaxColorInZone`、`ClimaxIconInWRGte`、`CountInWaitingRoom`、`FacingSourceChar`、`HasAbility`、`HasAlarm`、`HasAlarmOrShift`、`HasBackupCard`、`HasBond`、`HasExperience`、`HasMarkers`、`HasTag`、`HasTrigger`、`HasTriggerIcon`、`HasXpOrResonance`、`Have`、`InBackStage`、`InCenterFrontSelf`、`InCenterStage`、`InHandZone`、`InMemory`、`InOpponentBackStage`、`InOpponentCenterStage`、`InWaitingRoom`、`InWaitingRoomSelf`、`IsAI`、`IsClimax`、`IsEvent`、`IsSource`、`LeftOfThis`、`OnStage`、`OtherFrontCharsExist`、`OtherNamedCharExists`、`OtherTrait`、`OtherTraitCountGte`、`OwnCharacter`、`OwnMarkerNamedChar`、`RightOfThis`、`SameNameAsLastMoved`、`ThatCardsCost`、`ThatCardsLevel`、`ThatCardsSoul`、`ThatLevelGtOpponentLevel`、`Yes`

### 幽灵条件（自动化候选 + 人工复核，1 个真缺口）
- `AlarmClockTop`  ×6  ← **真缺口**：`_eval` 中 `AlarmClock` 一次都没出现（仅有 `Alarm`、`AlarmClockStageCount`），兜底 `return False` ⇒ 6 张卡的该条件永不成立

自动化候选其余项经人工复核为**已覆盖**（不列入缺陷）：
- `CostMillLevelGte`（×2）—— 已覆盖：`_eval:13262` `^CostMillLevel(Gte|Lte)\s+(\d+)$`
- `CostMillLevelLte`（×2）—— 已覆盖：同上（`_eval:13262`）
- `OtherTraitAbsent`（×3）—— 已覆盖：`_eval:12479` `^OtherTrait(Present|Absent)\s+(.+)$`

## 六、位置（zone）

舞台坐标（`ws/game.py`）：`C0,C1,C2 = 0,1,2` 是**前列**中/左/右，`B0,B1 = 3,4` 是**后列**左/右；
`CENTER_STAGE = (C0,C1,C2)`、`BACK_STAGE = (B0,B1)`、`ALL_STAGE` = 五者之和。

| zone | 用途 |
| --- | --- |
| `deck` | 山札；**末尾为顶**（`deck[-1]` 是顶牌、`deck[0]` 是底牌） |
| `hand` | 手牌 |
| `stage` | 舞台（前列 0-2 + 后列 3-4） |
| `centerstage` | 舞台前列（frontstage 是等价别名） |
| `backstage` | 舞台后列 |
| `waitingroom` | 控え室（休息室） |
| `clock` | 时计区（满 7 张升 1 级） |
| `stock` | 库存（支付费用的来源） |
| `level` | 等级区（升级时置入） |
| `climaxarea` | 高潮区（每回合 1 张，战斗阶段触发） |
| `memory` | 思出区（回忆区，离场后保留） |
| `marker` | 作为标记叠放在其它卡之下 |
| `under` | 卡下（叠放/标记） |

卡池实际出现的 zone：`backstage`、`centerstage`、`clock`、`deck`、`frontstage`、`hand`、`level`、`memory`、`stage`、`waitingroom`