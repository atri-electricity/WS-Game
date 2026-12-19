# -*- coding: utf-8 -*-
"""TTG（Trigger-Time Grammar）触发文法 v2 —— 主语槽 × 事件动词 × 时态。

事件域：登场（来源细分）/ 攻击 / 正击 / 反转 / 伤害 / 触发检查 / CX放置 /
流程（阶段始末）/ 助太刀 / 升级 / 回合边界 / 离场移动。
与旧体系事件名对齐（引擎广播兼容）；用于未来句式免写触发 regex 与兜底。
"""
import re

_COLOR = {"赤": "R", "青": "B", "黄": "Y", "緑": "G", "綠": "G"}

# 持续性时段前缀
_PERIODS = [
    r"あなたのターン中、?", r"相手のターン中、?", r"このターン中、?",
    r"あなたのクライマックスフェイズ中、?", r"あなたのCXフェイズ中、?",
    r"バトル中、", r"このカードのバトル中、?", r"あなたのメインフェイズ中、?",
    r"次の相手のターンの終わりまで",
]
_PERIOD_RX = re.compile("^(?:" + "|".join(_PERIODS) + ")")
# 窗口前缀（事件1 + ターン中 限定：…舞台に置かれたターン中、… → 剥窗口保留主体事件）
_WINDOW_RX = re.compile(
    r"^このカードが手札から舞台に置かれたターン中、?"
    r"|^このカードが手札か控え室から、?舞台に置かれたターン中、?"
    r"|^このカードが舞台に置かれたターン中、?")


def strip_period(rest):
    while True:
        m = _PERIOD_RX.match(rest)
        if not m:
            return rest
        rest = rest[m.end():]


def _strip_pre(rest):
    rest = strip_period(rest)
    while True:
        m = _WINDOW_RX.match(rest)
        if not m:
            return rest
        rest = rest[m.end():]


# 主语形态（无修饰短形 / 修饰长形（容忍顿号）/ 纯色短形 / 双名短形）
_TRAIT_MODS = r"(?:(?:[赤青黄緑綠]か)?《[^》]+》(?:か《[^》]+》)*(?:か「[^」]+」)?の)?"
_OTHER_SUBJ = r"他のあなたの、?(?:(?:[赤青黄緑綠])のキャラ|" + _TRAIT_MODS + r"キャラ)"
_MY_SUBJ = r"あなたの、?(?:(?:[赤青黄緑綠])のキャラ|" + _TRAIT_MODS + r"キャラ)"
_OTHER_NAME = r"他のあなたの「[^」]+」"
_SUBJ3 = r"(?P<subj>このカード|" + _OTHER_SUBJ + "|" + _OTHER_NAME + "|" + _MY_SUBJ + r")"

_EVENTS = [
    # 登场（来源细分）
    (re.compile(r"このカードが控え室から舞台に置かれた時"), lambda m: "OnPlayedFromWR"),
    (re.compile(r"このカードが(?:山札|思い出置場|レベル置場)から舞台に置かれた時"),
     lambda m: "OnPlayedFromOtherZone"),
    (re.compile(r"このカードがstandbyの効果で舞台に置かれた時"), lambda m: "OnPlayStandby"),
    (re.compile(r"このカードが手札から舞台に置かれた時"), lambda m: "OnPlayHand"),
    (re.compile(r"他のあなたのキャラが(?:控え室から|思い出置場から)舞台に置かれた時"),
     lambda m: "OnOtherPlayedFromWR"),
    (re.compile(_SUBJ3 + r"が(?:手札から|控え室から|思い出置場から)?舞台に置かれた時"),
     lambda m: "OnPlayHand" if m.group("subj") == "このカード"
     else ("OnOtherPlayedNormally" if m.group("subj").startswith("他の") else "OnPlayHand")),
    # 双触发组合（か）
    (re.compile(r"このカードが手札から舞台に置かれた時か舞台から控え室に置かれた時"),
     lambda m: "OnPlayHand|OnSentFromStageToWaitingRoom"),
    (re.compile(r"このカードが手札から舞台に置かれた時かアタックした時"),
     lambda m: "OnPlayHand|OnAttack"),
    (re.compile(r"このカードが手札か思い出置場から舞台に置かれた時"),
     lambda m: "OnPlayHand|OnPlayFromMemory"),
    (re.compile(r"このカードが手札かレベル置場から舞台に置かれた時"),
     lambda m: "OnPlayHand|OnPlayFromLevel"),
    (re.compile(r"このカードが手札から舞台に置かれた時か『チェンジ』で舞台に置かれた時"),
     lambda m: "OnPlayHand|OnChange"),
    (re.compile(r"(" + _OTHER_SUBJ + r")かこのカードが手札から舞台に置かれた時"),
     lambda m: "OnOtherTraitOrSelfPlay"),
    # 攻击
    (re.compile(_SUBJ3 + r"がアタックした時"),
     lambda m: "OnAttack" if m.group("subj") == "このカード" else "OnOtherAttacks"),
    # [JP245] 与 `jp_effect` 的 `_TRIGGER_PATTERNS` 保持一致：『このカードの正面のキャラが
    #   アタックした時』带 `FacingOnly` 修饰（无修饰＝「相手のキャラがアタックした時」＝对手任意角色）。
    (re.compile(r"このカードの正面のキャラがアタックした時"),
     lambda m: "OnOpponentAttacks FacingOnly"),
    (re.compile(r"このカードがダイレクトアタックした時"), lambda m: "OnDirectAttack"),
    (re.compile(r"(" + _OTHER_SUBJ + r"|あなたのキャラ)がダイレクトアタックした時"),
     lambda m: "OnOtherAttacks"),
    (re.compile(r"このカードのアタックの終わりに、?"), lambda m: "OnAttackEnd"),
    # 正击
    (re.compile(r"このカードがフロントアタック(?:された時|した時)"),
     lambda m: "OnFrontalAttacked" if "された" in m.group(0) else "OnFrontalAttack"),
    (re.compile(r"(" + _OTHER_SUBJ + r"|" + _OTHER_NAME + r")がフロントアタックされた時"),
     lambda m: "OnOtherFrontalAttacked"),
    # 反转
    (re.compile(r"このカードがリバースした時"), lambda m: "OnReversed"),
    (re.compile(r"バトル中のこのカードがリバースした時"), lambda m: "OnReversed"),
    (re.compile(r"このカードのバトル相手がリバースした時"), lambda m: "OnReverseOpponent"),
    (re.compile(r"他のあなたのキャラのバトル相手がリバースした時"),
     lambda m: "OnOtherBattleOpponentReversed"),
    (re.compile(r"他のあなたのバトル中のキャラがリバースした時"),
     lambda m: "OnOtherBattleReversed"),
    # レベルN以上 限定形态须先于通用形态匹配（否则条件被通用形态吃掉）
    (re.compile(r"このカードのバトル相手でレベル(\d+)以上のキャラがリバースした時"),
     lambda m: "OnReverseOpponent BattleOpponentLevel %s OrMore" % m.group(1)),
    (re.compile(r"このカードのバトル相手で[^時。]*?のキャラがリバースした時"),
     lambda m: "OnReverseOpponent"),
    (re.compile(r"このカードがアタックした時かフロントアタックされた時"),
     lambda m: "OnAttack|OnFrontalAttacked"),
    # 伤害
    (re.compile(r"このカードの与えたダメージがキャンセルされた時"), lambda m: "OnDamageCancel"),
    (re.compile(r"このカードの与えたダメージがキャンセルされなかった時"),
     lambda m: "OnDamageNotCanceled"),
    (re.compile(r"あなたの受けたダメージがキャンセルされた時"), lambda m: "OnMyDamageCanceled"),
    (re.compile(r"あなたの受けたダメージがキャンセルされなかった時"),
     lambda m: "OnMyDamageNotCanceled"),
    (re.compile(r"あなたがダメージを受けた時"), lambda m: "OnDamageTaken"),
    # 触发检查
    # レベルN以上 限定形态须先于通用形态（否则被当作 Climax 触发）
    (re.compile(r"あなたのキャラのトリガーチェックでレベル(\d+)以上のカードがでた時"),
     lambda m: "OnTriggerCheck RevealedLevel %s OrMore" % m.group(1)),
    (re.compile(r"あなたのキャラのトリガーチェックで(.+?)がでた時"),
     lambda m: "OnTriggerCheckClimax"),
    (re.compile(r"このカードのトリガーチェックで(.+?)がでた時"),
     lambda m: "OnTriggerCheckClimax"),
    (re.compile(r"相手が(?:『?集中』?|集中)を使った時"), lambda m: "OnOpponentBrainstorm"),
    (re.compile(r"あなたが(?:『?共鳴』?|共鳴)を使った時"), lambda m: "OnUseResonance"),
    # CX 放置
    (re.compile(r"あなたの(?:CX|クライマックス)置場に「([^」]+)」が置かれた時"),
     lambda m: "OnClimaxPlay Name " + m.group(1)),
    (re.compile(r"あなたのクライマックスが(?:CX|クライマックス)置場に置かれた時"),
     lambda m: "OnClimaxPlay"),
    (re.compile(r"相手のクライマックスが(?:CX|クライマックス)置場に置かれた時"),
     lambda m: "OnOpponentClimaxPlay"),
    (re.compile(r"このカードが手札から(?:CX|クライマックス)置場に置かれた時"),
     lambda m: "OnClimaxPlay"),
    (re.compile(r"(?:CX|クライマックス)がプレイされた時"), lambda m: "OnClimaxPlay"),
    # 事件使用/助太刀/升级
    (re.compile(r"あなたがイベントをプレイした時"), lambda m: "OnEventPlayed"),
    (re.compile(r"あなたが「([^」]+)」をプレイした時"), lambda m: "OnEventPlayed"),
    (re.compile(r"あなたのトリガーアイコンが([a-z]+)の(?:クライマックス|CX)が(?:CX|クライマックス)置場に置かれた時"),
     lambda m: "OnClimaxPlay"),
    (re.compile(r"あなたがこのカードの(?:『?助太刀』?|助太刀)を使った時"),
     lambda m: "OnUseThisCardsBackup"),
    (re.compile(r"あなたがレベルアップした時"), lambda m: "OnLevelUp"),
    # 离场/移动
    (re.compile(r"このカードが舞台から控え室に置かれた時"),
     lambda m: "OnSentFromStageToWaitingRoom"),
    (re.compile(r"このカードが舞台から山札に戻された時"), lambda m: "OnSentFromStageToDeck"),
    (re.compile(r"(" + _OTHER_SUBJ + r")が舞台から控え室に置かれた時"),
     # [AUD1] 与 jp_effect 侧统一到 `OnOtherLeavesStage`（该键已由引擎广播）：
     #   有《特征》时按既有约定带 ` HasTrait T`（此前该语义裂成两个键、且都没广播）
     lambda m: ("OnOtherLeavesStage HasTrait "
                + re.search(r"《([^》]+)》", m.group(1)).group(1))
     if "《" in m.group(1) else "OnOtherLeavesStage"),
    # 流程触发（阶段/回合始末）
    (re.compile(r"あなたのクライマックスフェイズの始め(?:に、?)?"), lambda m: "StartClimaxPhase"),
    (re.compile(r"あなたのCXフェイズの始め(?:に、?)?"), lambda m: "StartClimaxPhase"),
    (re.compile(r"相手のクライマックスフェイズの始め(?:に、?)?"), lambda m: "StartOpponentClimaxPhase"),
    (re.compile(r"あなたのアタックフェイズの始め(?:に、?)?"), lambda m: "StartAttackPhase"),
    (re.compile(r"アタックフェイズの始め(?:に、?)?"), lambda m: "StartAttackPhase"),
    (re.compile(r"相手のアタックフェイズの始め(?:に、?)?"), lambda m: "StartOpponentAttackPhase"),
    (re.compile(r"すべてのプレイヤーのアタックフェイズの始め(?:に、?)?"),
     lambda m: "StartAllAttackPhase"),
    (re.compile(r"あなたのメインフェイズの始め(?:に、?)?"), lambda m: "StartMyMainPhase"),
    (re.compile(r"あなたのアンコールステップの始め(?:に、?)?"), lambda m: "StartMyEncorePhase"),
    (re.compile(r"アンコールステップの始め(?:に、?)?"), lambda m: "StartMyEncorePhase"),
    (re.compile(r"相手のドローフェイズの始め(?:に、?)?"), lambda m: "StartOpponentDrawPhase"),
    (re.compile(r"あなたのドローフェイズの始め(?:に、?)?"), lambda m: "StartMyDrawPhase"),
    (re.compile(r"あなたの第1ターンの始め(?:に、?)?"), lambda m: "OnFirstTurnStart"),
    (re.compile(r"あなたの、メインフェイズの始めかクライマックスフェイズの始め(?:に、?)?"),
     lambda m: "StartMyMainPhase|StartClimaxPhase"),
    (re.compile(r"あなたのターンの始め(?:に、?)?"), lambda m: "StartMyTurn"),
    (re.compile(r"相手のターンの始め(?:に、?)?"), lambda m: "StartOpponentTurn"),
    (re.compile(r"ターンの終わりに、?"), lambda m: "EndOfMyTurn"),
    # アラーム
    (re.compile(r"^アラーム"), lambda m: "Alarm"),
]


def parse(rest: str):
    """从触发段文本解析触发时机。返回 (event_name, after) 或 (None, None)。"""
    r = _strip_pre(rest)
    r = re.sub(r"^CXコンボ、?", "", r)
    r = re.sub(r"^、", "", r)
    for rx, mk in _EVENTS:
        m = rx.match(r)
        if m:
            return mk(m), r[m.end():]
    return None, None
