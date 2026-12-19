# -*- coding: utf-8 -*-
"""簇式效果解析（ws/jp_cluster.py）—— PoC → 阶段2
====================================================
文法（_parse_effect_sentences 相当の簇版エントリ）：

    effect_text := 前置剥離* ( 多肢簇 | 条件簇* 動作列 )
    条件簇      := _CONDITION_PHRASES 語彙の全体収集 → 逆順 If 化（既存 15060 手順と同一）
    動作列      := 案内語* ( 対象簇 | 動作簇 | 公開簇 | 付与簇 | 動作間条件簇 )+ 任意(てよい)?

対象簇 / 動作簇は PoC 版の最小語彙を維持しつつ拡張。既存 _EFFECT_TEMPLATES と
同じ Step 文法を産み、既存 json と逐構造一致することを検証する。
"""
from __future__ import annotations
import re
from typing import List, Optional, Tuple

from .jp_effect import (Step, _CONDITION_PHRASES, _parse_gain_ability,
                        _parse_multiple_choice, _parse_x_expr, _cost_to_tokens,
                        _split_quoted_options, _COLOR_JA)

# --------------------------------------------------------------------------
# 案内語 / 接続剥離
# --------------------------------------------------------------------------
_GUIDE_RES = [
    r"^[、，,。\s]+", r"^あなたは", r"^CXコンボ", r"^し[、，,]?", r"^そのターン中",
    r"^このターン中", r"^ターン中", r"^その後", r"^そうして",
    r"^コストを払ってよい。?", r"^そうしたら[、。]?", r"^そうした場合[、。]?",
    r"^そうしたなら[、。]?", r"^このカードのアタックの終わりに[、，]?", r"^このカードのバトル中、", r"^次の相手のターンの終わりまで",
    r"^舞台のこのカードの",
]
_GUIDE_RX = [re.compile(x) for x in _GUIDE_RES]

def _strip_guides(rest: str) -> str:
    while True:
        r0 = rest
        for rx in _GUIDE_RX:
            rest = rx.sub("", rest)
        if rest == r0:
            return rest

# --------------------------------------------------------------------------
# 対象句の条件（対象句中間）
# --------------------------------------------------------------------------
def _obj_cond(text: str) -> Tuple[Optional[str], str]:
    text = re.sub(r"^[、，]", "", text)
    m = re.match(r"《([^》]+)》のキャラか「([^」]+)」", text)
    if m:
        return ("HasTrait %s || NameEquals %s" % (m.group(1), m.group(2)), text[m.end():])
    m = re.match(r"《([^》]+)》か《([^》]+)》のキャラ", text)
    if m:
        return ("HasTrait %s|%s" % (m.group(1), m.group(2)), text[m.end():])
    m = re.match(r"《([^》]+)》のキャラ", text)
    if m:
        return ("HasTrait " + m.group(1), text[m.end():])
    m = re.match(r"レベル(\d+)以上の(?:キャラ|カード)", text)
    if m:
        return ("CardLevel >= " + m.group(1), text[m.end():])
    m = re.match(r"レベルが相手のレベルより高いキャラ", text)
    if m:
        return ("CardLevel > OpponentLevel", text[m.end():])
    m = re.match(r"レベル(\d+)以下のキャラ", text)
    if m:
        return ("CardLevel <= " + m.group(1), text[m.end():])
    m = re.match(r"「([^」]+)」のキャラ", text)
    if m:
        return ("NameEquals " + m.group(1), text[m.end():])
    m = re.match(r"「([^」]+)」", text)
    if m:
        return ("NameEquals " + m.group(1), text[m.end():])
    m = re.match(r"《([^》]+)》かカード名に「([^」]+)」を含むキャラ", text)
    if m:
        return ("HasTrait %s || NameContains %s" % (m.group(1), m.group(2)), text[m.end():])
    m = re.match(r"カード名に「([^」]+)」を含むキャラ", text)
    if m:
        return ("NameContains " + m.group(1), text[m.end():])
    m = re.match(r"(?:レベル)?Ｘ以下のキャラ", text)
    if m:
        return ("Compare ThatCardsLevel X OrLess", text[m.end():])
    m = re.match(r"『([^』]+)』を持つキャラ", text)
    if m:
        return ("HasAbility " + m.group(1), text[m.end():])
    m = re.match(r"(?:クライマックス|CX)", text)
    if m:
        return ("IsClimax", text[m.end():])
    m = re.match(r"キャラ", text)
    if m:
        return (None, text[m.end():])
    m = re.match(r"カード", text)
    if m:
        return ("Any", text[m.end():])
    return (None, text)

def _qty(text: str) -> Tuple[Tuple[int, int], str]:
    m = re.match(r"^を?(\d+)枚まで", text)
    if m:
        return ((0, int(m.group(1))), text[m.end():])
    m = re.match(r"^を?Ｘ枚まで", text)
    if m:
        return (("0", "X"), text[m.end():])
    m = re.match(r"^を?(\d+)枚", text)
    if m:
        n = int(m.group(1))
        return ((n, n), text[m.end():])
    m = re.match(r"^を?1枚", text)
    if m:
        return ((1, 1), text[m.end():])
    return ((1, 1), text)

def _pick_verb(text: str) -> Tuple[bool, bool, str]:
    m = re.match(r"選んで相手に見せ[、，]", text)
    if m:
        return (True, True, text[m.end():])
    m = re.match(r"選び(?:[、，]|$)", text)
    if m:
        return (True, False, text[m.end():])
    return (False, False, text)

# --------------------------------------------------------------------------
# 対象簇（領域別）
# --------------------------------------------------------------------------
def _try_obj(rest: str) -> Optional[Tuple[List[Step], str]]:
    # マーカーを持たない双特征対象→自身マーカー置き+対象パワー（SFN/S136-047 链同构+特徵窄化；
    # CSM/S96-050 等）
    m_nm = re.match(r"^自分のマーカーを持たない、《([^》]+)》か《([^》]+)》のキャラを1枚選び、このカードをそのキャラの下にマーカーとして表向きに置き、そのターン中、そのキャラのパワーを[+＋]?(\d+)", rest)
    if m_nm:
        return ([Step("TargetCharacters", []),
                 Step("NarrowTargets", ["Not MarkersUnderThis"]),
                 Step("NarrowTargets", ["HasTrait %s|%s" % (m_nm.group(1), m_nm.group(2))]),
                 Step("ChooseCharacterFromTargets", []),
                 Step("SaveTargets", []), Step("TargetSelf", []),
                 Step("MarkerTargetsUnderSavedTarget_FaceUp", []),
                 Step("LoadSavedTargets", []),
                 Step("GainPower", [m_nm.group(3)])], rest[m_nm.end():])
    # 控室キャラ1枚→ストック底（WaitingRoomToStockBottom 一体 op，须先于対象簇 C 消费）
    m_wb = re.match(r"^自分の控え室のキャラを1枚選び、ストック置場の下に置いてよい。?$", rest)
    if m_wb:
        return ([Step("WaitingRoomToStockBottom", ["Any", "1"])], '')
    # バトル中対象簇（あなたのバトル中のキャラをN枚選び → TargetMyCharacterInBattle；
    # 主表产物同构：TargetMyCharacterInBattle+ChooseCharacterFromTargets 等）
    m_bt = re.match(r"^(?:あなたは)?自分のバトル中のキャラを(\d+)枚(?:まで)?(?:を)?(?:選び|選んで)", rest)
    if m_bt:
        steps = [Step("TargetMyCharacterInBattle", [])]
        n = int(m_bt.group(1))
        steps.append(Step("ChooseCharacterFromTargets", []) if n == 1
                     else Step("ChooseCardsFromTargets", [str(n), str(n)]))
        return (steps, rest[m_bt.end():])
    # マーカー複合簇（控え室カード1枚→このカードの下にマーカー表向き；既存は
    # SearchWaitingRoomForTarget+Choose+MoveTargetsToMarkerUnder の専用形）
    m_mk = re.match(r"^自分の控え室のカードを1枚選び、このカードの下にマーカーとして表向きに置(?:いてよい|く)。?", rest)
    if m_mk:
        steps = [Step("SearchWaitingRoomForTarget", ["Any"]),
                 Step("ChooseCharacterFromTargets", []),
                 Step("MoveTargetsToMarkerUnder", [])]
        if "いてよい" in m_mk.group(0):
            steps = [Step("Question", ["执行本效果？（选否则跳过）"], children=steps)]
        return (steps, rest[m_mk.end():])
    # A. 自分の舞台
    m = re.match(r"^(他の)?自分の(前列|後列)?(?:の)?(?:[、，])?(.*)", rest)
    if m and ("キャラ" in rest or "カード" in rest):
        cand = m.group(3)
        other = m.group(1) is not None
        cond, c2 = _obj_cond(cand)
        if c2 != cand or cond is not None:
            (lo, hi), c3 = _qty(c2)
            picked, reveal, c4 = _pick_verb(c3)
            if picked:
                steps: List[Step] = [Step("TargetCharacters", [])]
                if other:
                    steps.append(Step("NarrowTargets", ["Other"]))
                if m.group(2) == "前列":
                    steps.append(Step("NarrowTargets", ["FrontRow"]))
                elif m.group(2) == "後列":
                    steps.append(Step("NarrowTargets", ["BackRow"]))
                if cond:
                    steps.append(Step("NarrowTargets", [cond]))
                if (lo, hi) == (1, 1):
                    steps.append(Step("ChooseCharacterFromTargets", []))
                else:
                    steps.append(Step("ChooseCardsFromTargets", [str(lo), str(hi)]))
                return (steps, c4)
    # B. 相手の舞台キャラ
    m = re.match(r"^相手の(.*)", rest)
    if m:
        cond, c2 = _obj_cond(m.group(1))
        if c2 != m.group(1) or cond is not None:
            (lo, hi), c3 = _qty(c2)
            picked, reveal, c4 = _pick_verb(c3)
            if picked:
                steps = [Step("TargetOpponentCharacters", [])]
                if cond:
                    steps.append(Step("NarrowTargets", [cond]))
                if (lo, hi) == (1, 1):
                    steps.append(Step("ChooseCharacterFromTargets", []))
                else:
                    steps.append(Step("ChooseCardsFromTargets", [str(lo), str(hi)]))
                return (steps, c4)
    # C0. 自分の手札
    m = re.match(r"^自分の手札の[、，]?(.*)", rest)
    if m:
        cond, c2 = _obj_cond(m.group(1))
        if c2 != m.group(1) or cond is not None:
            (lo, hi), c3 = _qty(c2)
            picked, reveal, c4 = _pick_verb(c3)
            if picked:
                args = ["Hand", str(lo), str(hi), cond or "Any"]
                return ([Step("SearchLocationForTargets", args)], c4)
    # C2. 自分のクライマックス置場のクライマックスを1枚選び（CSM/S96-064 等）
    m_cx = re.match(r"^自分のクライマックス置場のクライマックスを1枚選び", rest)
    if m_cx:
        return ([Step("SearchLocationForTargets", ["ClimaxArea", "1", "1", "IsClimax"])],
                rest[m_cx.end():])
    # C. 控え室
    m = re.match(r"^自分の控え室の(.*)", rest)
    if m:
        cond, c2 = _obj_cond(m.group(1))
        if c2 != m.group(1) or cond is not None:
            (lo, hi), c3 = _qty(c2)
            picked, reveal, c4 = _pick_verb(c3)
            if picked:
                args = ["WaitingRoom", str(lo), str(hi), cond or "Any"]
                return ([Step("SearchLocationForTargets", args)], c4)
    # D. 山札を見て
    m = re.match(r"^自分の山札を見て(.*)", rest)
    if m:
        cond, c2 = _obj_cond(m.group(1))
        if c2 != m.group(1) or cond is not None:
            (lo, hi), c3 = _qty(c2)
            picked, reveal, c4 = _pick_verb(c3)
            if picked:
                steps = [Step("SearchLocationForTargets",
                              ["Deck", "0", str(hi), cond or "Any"])]
                if reveal:
                    steps.append(Step("RevealTargets", []))
                return (steps, c4)
    # E. 自分の山札を上からN枚まで見て → RevealUpTo + Revealed 検索（096 型）
    m = re.match(r"^自分の山札を上から(\d+)枚まで見て、(.*)", rest)
    if m:
        n = m.group(1)
        cond, c2 = _obj_cond(m.group(2))
        if c2 != m.group(2) or cond is not None:
            (lo, hi), c3 = _qty(c2)
            picked, reveal, c4 = _pick_verb(c3)
            if picked:
                steps = [Step("RevealUpTo", ["Deck", n]),
                         Step("SearchLocationForTargets", ["Revealed", "0", str(hi), cond or "Any"])]
                if reveal:
                    steps.append(Step("RevealTargets", []))
                return (steps, c4)
    # F. 自分のクロックの上からN枚を、このカードの下にマーカーとして表向きに置く（003 型）
    m = re.match(r"^自分のクロックの上から(\d+)枚(?:まで)?(?:を)?、このカードの下にマーカーとして表向きに置(?:く|き)", rest)
    if m:
        return ([Step("ClockTopToMarker", [])], rest[m.end():])
    # G. 山札N見+レベルN以上のカード検索（完整段，主表同构：
    #    RevealExactly+SearchLocationForTargets(Revealed,CardLevel >= N)+MoveCard Hand+PutTheRest）
    m_lv = re.match(r"^自分の山札を上から(\d+)枚まで見て、レベル(\d+)以上のカードを(\d+)枚まで"
                    r"(?:選んで相手に見せ|選び)、(?:手札に加え|手札に加える)、残りのカードを控え室に置(?:く|き)。?", rest)
    if m_lv:
        return ([Step("RevealExactly", ["Deck", m_lv.group(1)]),
                 Step("SearchLocationForTargets",
                      ["Revealed", "0", m_lv.group(3), "CardLevel >= %s" % m_lv.group(2)]),
                 Step("MoveCard", ["Hand"]),
                 Step("PutTheRestIntoTheWaitingRoom", [])],
                rest[m_lv.end():])
    # H. 公開+控室レベルX以下サルベージ+X定義（完整段，主表同构 ×84 族：
    #    RevealExactly+SetXValue(RevealedCardLevel)+Search(Compare ThatCardsLevel X OrLess)+MoveCard Hand）
    m_px = re.match(r"^自分の山札の上から(\d+)枚を公開し、自分の控え室のレベルＸ以下のキャラを(\d+)枚"
                    r"(?:選び|選んで)、(?:手札に戻し|手札に戻す)。?Ｘは公開されたカードのレベルに等しい。?", rest)
    if m_px:
        return ([Step("RevealExactly", ["Deck", m_px.group(1)]),
                 Step("SetXValue", ["RevealedCardLevel"]),
                 Step("SearchLocationForTargets",
                      ["WaitingRoom", m_px.group(2), m_px.group(2),
                       "Compare ThatCardsLevel X OrLess"]),
                 Step("MoveCard", ["Hand"])],
                rest[m_px.end():])
    return None

# --------------------------------------------------------------------------
# 動作簇
# --------------------------------------------------------------------------
_MOVE = [
    (r"手札に戻してよい|手札に加え|手札に加える|手札に戻し|手札に戻す", "Hand"),
    (r"控え室に置き|控え室に置く|控え室に置いてよい", "WaitingRoom"),
    (r"ストック置場に置き|ストック置場に置く|ストック置場に置いてよい", "Stock"),
    (r"山札の上に置き|山札の上に置く|山札の上に置いてよい", "DeckTop"),
    (r"山札の下に置き|山札の下に置く|山札の下に置いてよい", "DeckBottom"),
    (r"山札に戻し|山札に戻す", "Deck"),
    (r"クロック置場に置き|クロック置場に置く", "Clock"),
    (r"思い出置場に置き|思い出置場に置く", "Memory"),
]
_SELF_ACT = [
    (r"^このカードを思い出に(?:してよい|する)。?", lambda: Step("SendSelf", ["Memory"])),
    (r"^このカードをストック置場に置(?:く|いてよい)。?", lambda: Step("SendSelf", ["Stock"])),
    (r"^このカードを控え室に置(?:く|いてよい)。?", lambda: Step("SendSelf", ["WaitingRoom"])),
    (r"^このカードを山札の下に置(?:く|いてよい)。?", lambda: Step("SendSelf", ["DeckBottom"])),
    (r"^このカードを手札に戻(?:してよい|す)。?", lambda: Step("SendSelf", ["Hand"])),
    (r"^このカードをクロック置場に置(?:く|いてよい)。?", lambda: Step("SendSelf", ["Clock"])),
    (r"^このカードを【?レスト】?(?:してよい|する|し[、，]?)。?", lambda: Step("RestSelf", [])),
    (r"^このカードを前列のキャラのいない枠に動かしてよい。?", lambda: Step("MoveToEmptyFront", [])),
    (r"^このカードを前列のキャラのいない枠で、正面に相手のキャラがいる枠に動かしてよい。?", lambda: Step("MoveToEmptyFront", ["Facing"])),
    (r"^このカードの下にマーカーとして裏向きに置いてよい。?", lambda: Step("MoveCard", ["Marker"])),
    (r"^このカードを【?スタンド】?(?:してよい|する|し[、，]?)。?", lambda: Step("Stand", ["Self"])),
    # cont 特殊效果語彙（储备：主表 GainSpecialEffect/DontStand 同构）
    (r"^このカードは相手の効果に選ばれない。?", lambda: Step("GainSpecialEffect", ["CannotBeTargeted"])),
    (r"^このカードはサイドアタックできない。?", lambda: Step("GainSpecialEffect", ["CantSideAttack"])),
    (r"^このカードは他の枠に動かせない。?", lambda: Step("GainSpecialEffect", ["CantMove"])),
    (r"^このカードはあなたのスタンドフェイズにスタンドしない。?", lambda: Step("DontStand", [])),
    (r"^相手は助太刀を、?手札からプレイできない。?", lambda: Step("GainSpecialEffect", ["OpponentCantPlayBackup"])),
    (r"^相手はイベントと助太刀を、?手札からプレイできない。?", lambda: Step("GainSpecialEffect", ["OpponentCannotUseEventsAndBackup"])),
    (r"^このカードは、色条件を満たさずに手札からプレイできる。?", lambda: Step("GainSpecialEffect", ["IgnoreColorRequirement"])),
    (r"^このカードは、色条件を無視して手札からプレイできる。?", lambda: Step("GainSpecialEffect", ["IgnoreColorRequirement"])),
]
_NUM_ACT = [
    (r"^パワーを\+(\d+)", lambda n: Step("GainPower", [n])),
    (r"^パワーを[-－](\d+)", lambda n: Step("GainPower", ["-" + n])),
    (r"^ソウルを\+(\d+)", lambda n: Step("GainSoul", [n])),
    (r"^ソウルを[-－](\d+)", lambda n: Step("GainSoul", ["-" + n])),
    (r"^レベルを\+(\d+)", lambda n: Step("GainLevel", [n])),
    (r"^レベルを[-－](\d+)", lambda n: Step("LoseLevel", [n])),
    (r"^相手に(\d+|Ｘ)ダメージを与え(?:る|てよい)?[、。]?", lambda n: Step("Burn", [str(n).replace("Ｘ", "X")])),
    (r"^このカードの(パワー|ソウル|レベル)を[+＋]?Ｘ",
     lambda k: Step({"パワー": "GainPower", "ソウル": "GainSoul", "レベル": "GainLevel"}[k], ["X"])),
    (r"^(パワー|ソウル|レベル)を[+＋]?Ｘ",
     lambda k: Step({"パワー": "GainPower", "ソウル": "GainSoul", "レベル": "GainLevel"}[k], ["X"])),
    (r"^そのキャラの(パワー|ソウル|レベル)を[+＋]?(-?\d+)",
     lambda k, n: Step({"パワー": "GainPower", "ソウル": "GainSoul", "レベル": "GainLevel"}[k], [n])),
    (r"^他のあなたの(前列|後列)?の?《([^》]+)》のキャラ(\d+)枚につき、このカードの(パワー|ソウル|レベル)を[+＋]?(\d+)",
     lambda row, t, n, kind, v: Step("PerOtherCharCond",
                                     ["HasTrait %s%s" % (t, " && BackRow" if row == "後列" else ""), v])),
    (r"^(\d+)枚まで?引(?:く|き[、，])", lambda n: Step("DrawCard", [n])),
    (r"^1枚引(?:く|き[、，])", lambda: Step("DrawCard", ["1"])),
    # トリガーチェックをN回行う（额外触发检查；cluster 兜底也保留次数）
    (r"^(?:そのアタック中、|そのターン中、)?あなたはトリガーステップにトリガーチェックを(\d+)回行う。?",
     lambda n: Step("ExtraTriggerCheck", [n])),
]
_AUX_ACT = [
    (r"^その山札をシャッフルする。?", lambda: Step("Shuffle", [])),
    (r"^その山札をシャッフルし[、，]?", lambda: Step("Shuffle", [])),
    (r"^残りのカードを控え室に置(?:く|き)", lambda: Step("PutTheRestIntoTheWaitingRoom", [])),
    (r"^山札をシャッフルする。?", lambda: Step("Shuffle", [])),
    (r"^相手に見せ、", lambda: Step("RevealTargets", [])),
    (r"^自分の山札の上から(\d+)枚を[、，]?控え室に置き", lambda n: Step("Mill", [n])),
    (r"^自分の山札の上から(\d+)枚(?:まで)?を[、，]?控え室に置く。?", lambda n: Step("Mill", [n])),
    # 公開簇
    (r"^自分の山札の上から(\d+)枚を公開する。?", lambda n: Step("RevealExactly", ["Deck", n])),
    (r"^自分の手札を(\d+)枚選び、控え室に置き", lambda n: Step("Discard", [n])),
    (r"^自分の手札を(\d+)枚選び、控え室に置く。?", lambda n: Step("Discard", [n])),
    (r"^自分の手札を(\d+)枚選び、ストック置場に置いてよい。?", lambda n: Step("HandToStock", [])),
    (r"^自分の山札を上から1枚見て、山札の上か下か控え室に置く。?", lambda: Step("PeekTopThenTopBottomOrWR", [])),
    (r"^そのキャラをそのキャラがいた枠にレストして置(?:く|いてよい)。?", lambda: Step("RestPlayInSameSlot", [])),
    (r"^このカードがいた枠に動か(?:す|し)", lambda: Step("PlaceOnSourceSlot", [])),
    (r"^ストック置場の下に置き", lambda: Step("MoveCard", ["StockBottom"])),
    (r"^このカードの下にマーカーとして表向きに置いてよい。?", lambda: Step("ChooseCharacterToPlaceMarkersUnder", [])),
    (r"^相手の控え室のカードを(\d+)枚まで選び、山札の上に好きな順番で置(?:く|き)",
     lambda n: Step("OpponentWRToDeckTop", [n])),
    (r"^自分の山札を見てクライマックスを(\d+)枚まで選んで公開し、自分の手札のクライマックスを(\d+)枚まで選(?:んで|び)?公開し、それらのクライマックスを入れ替え、その山札をシャッフルする。?$",
     # [R342e] 洗牌在引擎侧（`effects.SwapDeckHandClimax`）：调用方按「模板返回**单步**」
     #   把结果塞进 children，返回列表会变成嵌套列表 ⇒ 静默失效（CSM/S96-005OFR 实测）。
     lambda n1, n2: Step("SwapDeckHandClimax", [])),
    (r"^スタンドし[、，]", lambda: Step("Stand", [])),

    (r"^相手は自分のストックすべてを、山札に戻し、その山札をシャッフルし、自分の山札の上から同じ枚数をストック置場に置く。?", lambda: Step("OpponentStockAllToDeckAndBack", [])),
    # 特殊トップ動作
    (r"^自分のストックの上から1枚を[、，]?控え室に置(?:く|いてよい)。?", lambda: Step("StockTopToWR", [])),
    (r"^相手のストックの下から1枚を[、，]?控え室に置(?:く|いてよい)。?", lambda: Step("OpponentStockBottomToWaitingRoom", [])),
    (r"^自分のクロックの上から1枚を、ストック置場に置(?:く|いてよい)。?", lambda: Step("ClockTopToStock", [])),
    (r"^このカードがいた枠に置(?:く|き)", lambda: Step("PlaceOnSourceSlot", [])),
    (r"^自分のクロックの上から1枚を[、，]?控え室に置(?:く|いてよい)。?", lambda: Step("ClockTopToWaitingRoom", [])),
    (r"^自分のクロックの上から1枚までを[、，]?控え室に置(?:く|き|いてよい)", lambda: Step("ClockTopToWaitingRoom", [])),
    # [JP349] 「まで」有无是语义差别（至多＝玩家可选 0 张 vs 强制 1 张）：拆成两条，
    #   别再写 `(?:まで)?`（那是把两种语义合并成一个强制 op 的老问题）。
    (r"^自分の山札の上から1枚までを[、，]?ストック置場に置(?:く|いてよい)。?", lambda: Step("DeckTopToStockUpTo", ["1"])),
    (r"^自分の山札の上から1枚を[、，]?ストック置場に置(?:く|いてよい)。?", lambda: Step("DeckTopToStock", ["1"])),
    (r"^自分のクロックの上から1枚を、手札に戻す。?", lambda: Step("ClockTopToHand", [])),
    (r"^舞台の好きな枠に置き|^舞台の好きな枠に置く。?", lambda: Step("MoveToOpenPosition", [])),
    (r"^自分の山札を上から1枚見て、山札の上か控え室に置く。?", lambda: Step("PeekTopThenTopOrWR", [])),
    (r"^自分の山札を上から1枚見て、山札の上か下に置く。?", lambda: Step("PeekTopThenPlaceTopOrBottom", [])),
    (r"^相手の山札を上から(\d+)枚まで見て、山札の上に元の順番で置(?:く|き)", lambda n: Step("OpponentDeckPeekKeepOrder", [n])),
    (r"^相手の山札を上から(\d+)枚まで見て、山札の上に好きな順番で置(?:く|き)", lambda n: Step("OpponentDeckArrange", [n])),
    (r"^自分の山札を上から(\d+)枚まで見て、山札の上に元の順番で置(?:く|き)", lambda n: Step("PeekTop", ["Deck", n])),
    (r"^自分の山札の上から1枚(?:まで)?を[、，]?クロック置場に置く。?", lambda: Step("DeckTopToClock", ["1"])),
    (r"^相手のクロックの上から1枚を、控え室に置いてよい。そうしたら、あなたはそのキャラをクロック置場に置(?:く|いてよい)。?$",
     lambda: Step("Question", ["将对方时钟顶 1 张送入休息室？（选否则不打倒角色送入时钟）"],
                  children=[Step("OpponentClockTopToWaitingRoom", []),
                            Step("TargetBattleOpponent", []),
                            Step("MoveCard", ["Clock"])])),
    (r"^手札に加えたなら、あなたは自分の手札を1枚選び、控え室に置(?:く|き)", lambda: Step("DiscardOneAfterSearch", [])),
    (r"^残りのカードを山札の上に好きな順番で置(?:く|き)", lambda: Step("DeckPeekArrange", ["0"])),
    (r"^自分の山札の上から(\d+)枚を[、，]?控え室に置いてよい。?", lambda n: Step("MillUpTo", ["Revealed", n])),
]
# 付与簇：対象選択後に「次の能力を与える『…』」/ 自己「このカードは次の能力を得る『…』」
_GRANT_RX = [
    (re.compile(r"^(?:このカードは)?次の能力を(?:得る|与える)。?『(.+?)』"), True),
    (re.compile(r"^このカードは次の能力を得る。?『(.+?)』"), True),
    (re.compile(r"^(?:このカードは)?『(.+?)』を(?:得(?:る|て[、，])|与える)。?"), True),
]

_SELF_NUM_MAP = {"パワー": "GainPower", "ソウル": "GainSoul", "レベル": "GainLevel"}
_SELF_NUM_RX = [
    (re.compile(r"^このカードの(パワー|ソウル|レベル)を\+(\d+)"), "+"),
    (re.compile(r"^このカードの(パワー|ソウル|レベル)を[-－](\d+)"), "-"),
]

def _try_action(rest: str) -> Optional[Tuple[List[Step], str, bool]]:
    """動作簇。戻り (Steps, 残り, 任意(てよい)フラグ)"""
    # 全対象数值簇（キャラすべてに、そのターン中、パワー/ソウル/レベル ±N → TargetCharacters+Gain*）
    m_all = re.match(r"^(?:あなたは)?(?:あなたの|自分の)?キャラすべてに、そのターン中、(パワー|ソウル|レベル)を[+＋]?(\d+)", rest)
    if m_all:
        opmap = {"パワー": "GainPower", "ソウル": "GainSoul", "レベル": "GainLevel"}
        return ([Step("TargetCharacters", []), Step(opmap[m_all.group(1)], [m_all.group(2)])],
                rest[m_all.end():], False)
    # 公開→相手選キャラ/イベント→你手札+残りWR（近似：特徵限定放宽；同族 W60-031 结构）
    m_op = re.match(r"^自分の山札の上から(\d+)枚を公開し、相手はそれらのカードの、《([^》]+)》か《([^》]+)》のキャラかイベントを1枚選び、あなたの手札に加え、残りのカードを控え室に置(?:く|き)", rest)
    if m_op:
        return ([Step("RevealDeckTop", [m_op.group(1)]),
                 # [JP542] 传**特征限定**（原先裸 op，特征丢失 ⇒ 任意角色/事件都能被选）
                 Step("OpponentChoosesRevealedCharOrEventToHand",
                      ["HasTrait %s || HasTrait %s" % (m_op.group(2), m_op.group(3))]),
                 Step("PutTheRestIntoTheWaitingRoom", [])], rest[m_op.end():], False)
    m_op2 = re.match(r"^自分の山札の上から(\d+)枚を公開し、相手はそれらのカードのキャラかイベントを1枚選び、あなたの手札に加え、残りのカードをあなたの控え室に置(?:く|き)", rest)
    if m_op2:
        return ([Step("RevealDeckTop", [m_op2.group(1)]),
                 Step("OpponentChoosesRevealedCharOrEventToHand", []),
                 Step("PutTheRestIntoTheWaitingRoom", [])], rest[m_op2.end():], False)
    # 選択ダメージ（相手にNダメージかMダメージ → BurnChoice 效果方选一）
    m_bc = re.match(r"^相手に(\d+)ダメージか(\d+)ダメージを与える。?", rest)
    if m_bc:
        return ([Step("BurnChoice", [m_bc.group(1), m_bc.group(2)])], rest[m_bc.end():], False)
    # ストック全→WR + 相手にNダメージ×回（StockAllToWaitingRoom + Burn×N；主表 R5 轮 095 同构）
    m_st = re.match(r"^自分のストックすべてを、控え室に置き、相手に(\d+)ダメージを(\d+)回与える。?$", rest)
    if m_st:
        steps = [Step("StockAllToWaitingRoom", [])]
        for _ in range(int(m_st.group(2))):
            steps.append(Step("Burn", [m_st.group(1)]))
        return (steps, "", False)
    # 正面キャラ数值（このカードの正面のキャラのパワー/ソウル/レベル ±N → TargetFacing+Gain*）
    m_fa = re.match(r"^このカードの正面のキャラの(パワー|ソウル|レベル)を([+＋]?[-－]?)(\d+)", rest)
    if m_fa:
        op = {"パワー": "GainPower", "ソウル": "GainSoul", "レベル": "GainLevel"}[m_fa.group(1)]
        val = (m_fa.group(2) + m_fa.group(3)).replace("＋", "+").replace("－", "-")
        return ([Step("TargetFacing", []), Step(op, [val])], rest[m_fa.end():], False)
    # イベントと助太刀プレイ不可（你/对方回合通用禁手——两步 GainSpecialEffect 同主表）
    m_nep = re.match(r"^イベントと助太刀を手札からプレイできない。?", rest)
    if m_nep:
        return ([Step("GainSpecialEffect", ["CannotUseEvents"]),
                 Step("GainSpecialEffect", ["CannotUseBackup"])], rest[m_nep.end():], False)
    # マーカー每枚数值（このカードの下のマーカーN枚につき… → PerMarker+Gain*）
    m_pm = re.match(r"^このカードの下のマーカー(\d+)枚につき、このカードの(パワー|ソウル|レベル)を[+＋]?(\d+)", rest)
    if m_pm:
        op = {"パワー": "GainPower", "ソウル": "GainSoul", "レベル": "GainLevel"}[m_pm.group(2)]
        return ([Step("PerMarker", []), Step(op, [m_pm.group(3)])], rest[m_pm.end():], False)
    # 自身数值 し 连用（このカード…±Nし、後接动作 → 无 TargetSelf，与主表同构；
    # 单独句尾（无后续）仍走 _SELF_NUM_RX 的 TargetSelf 版，保持既有救済行为）
    m_sc = re.match(r"^このカードの(パワー|ソウル|レベル)を[+＋]?(\d+)し", rest)
    if m_sc:
        op = {"パワー": "GainPower", "ソウル": "GainSoul", "レベル": "GainLevel"}[m_sc.group(1)]
        return ([Step(op, [m_sc.group(2)])], rest[m_sc.end():], False)
    # 抽牌可选弃手（あなたはN枚引いてよい。そうしたら、手札N枚选弃 → Question 包
    # DrawCard+DiscardOneAfterSearch；与主表同构）
    m_dd = re.match(r"^(?:あなたは)?(\d+)枚引いてよい。そうしたら、あなたは自分の手札を(\d+)枚選び、控え室に置く。?$", rest)
    if m_dd:
        q = Step("Question", ["抽 %s 张？（选否则不弃牌）" % m_dd.group(1)],
                 children=[Step("DrawCard", [m_dd.group(1)]),
                           Step("DiscardOneAfterSearch", [])])
        return ([q], "", False)
    # バトル相手継続動作簇（あなたはそのキャラを思い出/リバース/各区へ——バトル相手文脈；
    # 産 TargetBattleOpponent + 動作；てよい 吞入由主循环自动 Question 包，与主表同构）
    m_bo = re.match(r"^(?:あなたは)?そのキャラを(思い出に(?:してよい|する)|リバース(?:してよい|する)|"
                    r"ストック置場に置(?:いてよい|く)|山札の下に置(?:いてよい|く)|クロック置場に置(?:いてよい|く)|"
                    r"控え室に置(?:いてよい|く)|山札の上に置(?:いてよい|く)|手札に戻(?:してよい|す))。?", rest)
    if m_bo:
        act = m_bo.group(1)
        op = "ReverseTarget"
        zone = None
        if act.startswith("思い出"):
            zone = "Memory"
        elif act.startswith("ストック"):
            zone = "Stock"
        elif act.startswith("山札の下"):
            zone = "DeckBottom"
        elif act.startswith("山札の上"):
            zone = "DeckTop"
        elif act.startswith("クロック"):
            zone = "Clock"
        elif act.startswith("控え室"):
            zone = "WaitingRoom"
        elif act.startswith("手札"):
            zone = "Hand"
        steps = [Step("TargetBattleOpponent", [])]
        if zone:
            steps.append(Step("MoveCard", [zone]))
        else:
            steps.append(Step(op, []))
        return (steps, rest[m_bo.end():], False)
    # self 数值簇（このカードのパワー/ソウル/レベル ±N → TargetSelf + Gain*/Lose*。
    # targets が他カードに化けていても正しい対象（このカード）に掛ける）
    for rx, sign in _SELF_NUM_RX:
        m = rx.match(rest)
        if m:
            kind = m.group(1)
            n = m.group(2) if sign == "+" else "-" + m.group(2)
            op = _SELF_NUM_MAP[kind]
            if kind == "レベル" and sign == "-":
                op = "LoseLevel"
            return ([Step("TargetSelf", []), Step(op, [n])], rest[m.end():], False)
    for rx, mk in _SELF_ACT:
        m = re.match(rx, rest)
        if m:
            return ([mk()], rest[m.end():], False)
    for rx, mk in _NUM_ACT:
        m = re.match(rx, rest)
        if m:
            g = m.groups()
            # 无组正则（如 ^1枚引く）不取 group(1)：组数自适应，避免 IndexError 崩溃
            return ([mk(*g) if callable(mk) else mk], rest[m.end():], False)
    for rx, mk in _AUX_ACT:
        m = re.match(rx, rest)
        if m:
            g = m.groups()
            return ([mk(*g) if callable(mk) else mk], rest[m.end():], False)
    # 指定位置への直接数値：他のあなたの前列の中央の枠のキャラに、パワーを±N
    m_c = re.match(r"^他のあなたの前列の中央の枠のキャラに、(パワー|ソウル|レベル)を([+-]\d+)", rest)
    if m_c:
        opmap = {"パワー": "GainPower", "ソウル": "GainSoul", "レベル": "GainLevel"}
        steps = [Step("TargetCharacters", []),
                 # [NIK-32b] 同 A：原 InOpponentCenterStage（对方前列）⇒ 交集恒空，改 InCenterStage
                 Step("NarrowTargets", ["InCenterStage"]),
                 Step(opmap[m_c.group(1)], [m_c.group(2)])]
        return (steps, rest[m_c.end():], False)
    # WRAllToDeck 複合簇（控え室すべて→山札+シャッフル）
    m_wr = re.match(r"^自分の控え室のカードすべてを、山札に戻し、その山札をシャッフルする。?", rest)
    if m_wr:
        return ([Step("SendFromLocationToLocation", ["WaitingRoom", "Deck", "999", "Any"]),
                 Step("Shuffle", [])],
                rest[m_wr.end():], False)
    # 自分の山札を上からN枚まで見て、好きな順番で並べ替え
    m_ro = re.match(r"^自分の山札を上から(\d+)枚まで見て、山札の上に好きな順番で置(?:く|き)", rest)
    if m_ro:
        return ([Step("RevealUpTo", ["Deck", m_ro.group(1)]),
                Step("Reorder", [])], rest[m_ro.end():], False)
    # StandSwap 簇（自分の《A》か《B》のキャラ1枚とこのカードを選び、入れ替え、このカードをスタンド）
    m_sw = re.match(r"^自分の、《([^》]+)》か《([^》]+)》のキャラを1枚とこのカードを選び、入れ替え、このカードを【?スタンド】?する。?", rest)
    if m_sw:
        return ([Step("StandSwap", ["HasTrait %s || HasTrait %s"
                                     % (m_sw.group(1), m_sw.group(2))])],
                rest[m_sw.end():], False)
    # 特徴獲得簇（このカードは《A》と《B》を得る → TargetSelf + GainTrait×2）
    m_t = re.match(r"^このカードは《([^》]+)》と《([^》]+)》を得(?:る|て[、，])", rest)
    if m_t:
        return ([Step("TargetSelf", []),
                 Step("GainTrait", [m_t.group(1)]),
                 Step("GainTrait", [m_t.group(2)])],
                rest[m_t.end():], False)
    # 正面のキャラに《X》を与える
    m_t2 = re.match(r"^このカードの正面のキャラに、《([^》]+)》を与える", rest)
    if m_t2:
        return ([Step("TargetCharacters", ["Facing"]),
                 Step("GainTrait", [m_t2.group(1)])],
                rest[m_t2.end():], False)
    # 付与簇
    for rx, _dummy in _GRANT_RX:
        m = rx.match(rest)
        if m:
            ga = _parse_gain_ability(m.group(1))
            if ga is None:
                return None
            return (ga, rest[m.end():], False)
    for rx, zone in _MOVE:
        m = re.match(rx, rest)
        if m:
            return ([Step("MoveCard", [zone])], rest[m.end():], False)
    return None

# 動作間・公開後などの「そのカード/それらのカード」条件簇（_CONDITION_PHRASES に無い語彙）
_THAT_COND = [
    # (正規表現, 産物 op, args 変換)
    (re.compile(r"^そのカードがレベル(\d+)以下のキャラなら"),
     lambda m: ("IfTarget", "CardLevel <= %s && IsCharacter" % m.group(1))),
    (re.compile(r"^そのカードのレベルが(\d+)以上なら"),
     lambda m: ("IfTarget", "Compare ThatCardsLevel %s OrMore" % m.group(1))),
    (re.compile(r"^そのカードが《([^》]+)》のキャラなら"),
     lambda m: ("IfTarget", "TargetCharTrait %s" % m.group(1))),
    (re.compile(r"^そのカードが《([^》]+)》か《([^》]+)》のキャラなら"),
     lambda m: ("If", "RevealedHasTrait %s || RevealedHasTrait %s"
                % (m.group(1), m.group(2)))),
    (re.compile(r"^そのカードが《([^》]+)》か《([^》]+)》のキャラかイベントなら"),
     lambda m: ("If", "RevealedHasTrait %s || RevealedHasTrait %s || RevealedCardIsEvent" % (m.group(1), m.group(2)))),
    (re.compile(r"^そのカードが《([^》]+)》か《([^》]+)》のキャラか「([^」]+)」なら"),
     lambda m: ("If", "RevealedHasTrait %s || RevealedHasTrait %s || RevealedNameContains %s" % (m.group(1), m.group(2), m.group(3)))),
    (re.compile(r"^そのカードが《([^》]+)》のキャラかイベントなら"),
     lambda m: ("If", "RevealedHasTrait %s || RevealedCardIsEvent" % m.group(1))),
    (re.compile(r"^そのカードがイベントなら"),
     lambda m: ("If", "RevealedCardIsEvent")),
    (re.compile(r"^そのカードがクライマックスなら"),
     lambda m: ("IfTarget", "TargetIsClimax")),
]

def _try_mid_cond(rest: str) -> Optional[Tuple[str, str]]:
    """動作間条件簇。戻り (条件文字列, 残り) — If op で包む"""
    m_ret = re.match(r"^(\d+)枚(?:手札に)?戻したなら[、，]", rest)
    if m_ret:
        return ("If:Compare TargetCount %s Exactly" % m_ret.group(1), rest[m_ret.end():])
    m_all = re.match(r"^それらのカードすべてが《([^》]+)》か《([^》]+)》のキャラなら", rest)
    if m_all:
        return ("If:MilledAllHasTrait %s|%s" % (m_all.group(1), m_all.group(2)),
                rest[m_all.end():])
    for rx, _mk in _CONDITION_PHRASES:
        m = rx.match(rest)
        if m:
            return (_mk(m), rest[m.end():])
    for rx, mk in _THAT_COND:
        m = rx.match(rest)
        if m:
            op, cond = mk(m)
            return ((op + ":" + cond), rest[m.end():])
    return None

# --------------------------------------------------------------------------
# 動作列（対象簇/動作簇/条件簇の消費ループ）
# --------------------------------------------------------------------------





def _try_hand_slot_gain(seg: str):
    """UMA/W106-T17 型：自分の手札の「名」を1枚まで選び、

    舞台の好きな枠に置き、（そのターン中、）そのキャラのパワーを+N。"""
    m = re.match(
        r"^(?:あなたは)?自分の手札の「([^」]+)」を1枚まで選び、"
        r"舞台の好きな枠に置き、"
        r"(?:そのターン中、)?そのキャラのパワーを[+＋]?(\d+)。?$",
        seg)
    if not m:
        return None
    return [Step("SearchLocationForTargets", ["Hand", "0", "1", "NameEquals %s" % m.group(1)]),
            Step("ChooseCharacterFromTargets_Optional", []),
            Step("PlayCardFromHand", []),
            Step("GainPowerTargeted", [m.group(2)])]

def _try_marker_chain(seg: str):
    """UMA/W119-079 型：他の自分の《X》のキャラを1枚選び、

    このカードをそのキャラの下にマーカーとして表向きに置いてよい。

    そうしたら、山札上から1枚→ストック。

    産：選び(宿主) + Question(children=[SaveTargets, TargetSelf,

    MarkerTargetsUnderSavedTarget_FaceUp, DeckTopToStock])——拒否则后续全不执行。"""
    m = re.match(
        r"^(?:あなたは)?他の自分の(?:《([^》]+)》の)?キャラを1枚選び、"
        r"このカードをそのキャラの下にマーカーとして表向きに置いてよい。"
        r"そうしたら、あなたは自分の山札の上から1枚を、ストック置場に置いてよい。?$",
        seg)
    if not m:
        return None
    steps = [Step("TargetCharacters", []), Step("NarrowTargets", ["Other"])]
    if m.group(1):
        steps.append(Step("NarrowTargets", ["HasTrait %s" % m.group(1)]))
    steps.append(Step("ChooseCharacterFromTargets", []))
    steps.append(Step("Question",
                      ["将这张卡作为标记放到所选角色下？（选否则后续不执行）"],
                      children=[
                          Step("SaveTargets", []),
                          Step("TargetSelf", []),
                          Step("MarkerTargetsUnderSavedTarget_FaceUp", []),
                          Step("DeckTopToStock", ["1"]),
                      ]))
    return steps

def _try_grant_encore_tail(seg: str):
    """选び+付与尾链（UMA/W134-024 型）：自分の《X》キャラを1枚選び、

    次の相手のターンの終わりまで、『【自】アンコール［費用］』を与える。

    産：TargetCharacters+Narrow(Optional)+Choose+GainAbilityTarget(UntilEndOfOpponentsTurn)。"""
    m = re.match(
        r"^(?:あなたは)?自分の(?:\u300a([^》]+)》の)?キャラを1枚選び、"
        r"次の相手のターンの終わりまで、"
        r"『?【自】アンコール ?［([^］]+)］』?を与える。?$",
        seg)
    if not m:
        return None
    steps = [Step("TargetCharacters", [])]
    if m.group(1):
        steps.append(Step("NarrowTargets", ["HasTrait %s" % m.group(1)]))
    steps.append(Step("ChooseCharacterFromTargets", []))
    steps.append(Step("GainAbilityTarget",
                      ["UntilEndOfOpponentsTurn", "【自】アンコール［%s］" % m.group(2)]))
    return steps

def cluster_actions(seg: str) -> Optional[List[Step]]:
    # 付与尾链先行：選び+ターン終わりアンコール付与（guide 前に検出、
    # 「次の相手のターンの終わりまで」前缀が guide 剥除で失われないよう先行処理）
    _gt = _try_grant_encore_tail(seg)
    if _gt is not None:
        return _gt
    _mk2 = _try_marker_chain(seg)
    if _mk2 is not None:
        return _mk2
    _hs = _try_hand_slot_gain(seg)
    if _hs is not None:
        return _hs
    rest = _strip_guides(seg)
    steps: List[Step] = []
    guard = 0
    last_optional = False
    while rest:
        guard += 1
        if guard > 40:
            return None
        rest = _strip_guides(rest)

        rest = re.sub(r"^（[^）]*）", "", rest)
        rest = re.sub(r"（[^）]*）$", "", rest)
        if not rest:
            break
        # 正面キャラがリバースしているなら（アタック終了退場链等 → If[FacingCharReversed]）
        m_fr = re.match(r"^(?:このカードのアタックの終わりに、)?このカードの正面のキャラがリバースしているなら", rest)
        if m_fr:
            inner = cluster_actions(rest[m_fr.end():])
            if inner is None:
                return None
            steps.append(Step("If", ["FacingCharReversed"], children=inner))
            return steps
        # バトル相手レベル条件簇（…レベルがN以下/相手のレベルより高いなら → If 包；
        # 主表 args 同构：BattleOpponentLevelLte N / BattleOpponentLevelGtOpponentLevel）
        m_bl = re.match(r"^このカードのバトル相手のレベルが(\d+)以下なら", rest)
        if m_bl:
            inner = cluster_actions(rest[m_bl.end():])
            if inner is None:
                return None
            steps.append(Step("If", ["BattleOpponentLevelLte %s" % m_bl.group(1)], children=inner))
            return steps
        m_bh = re.match(r"^このカードのバトル相手のレベルが相手のレベルより高いなら", rest)
        if m_bh:
            inner = cluster_actions(rest[m_bh.end():])
            if inner is None:
                return None
            steps.append(Step("If", ["BattleOpponentLevelGtOpponentLevel"], children=inner))
            return steps
        # 共鳴宣言費簇（共鳴［手札「名」公開+舞台特徴1控え室］…コスト払ってよい。そうしたら…）
        m_ky = re.match(r"^共鳴［手札の「([^」]+)」を1枚公開し、あなたの舞台の、《([^》]+)》か《([^》]+)》のキャラを1枚控え室に置く］あなたはコストを払ってよい。そうしたら、", rest)
        if m_ky:
            inner = cluster_actions(rest[m_ky.end():])
            if inner is None:
                return None
            return [Step("PayCost",
                         ["RevealHandNamed", m_ky.group(1),
                          "SendStageChar", "1",
                          "HasTrait %s|%s" % (m_ky.group(2), m_ky.group(3))],
                         children=inner)]
        # 遅延簇（次のあなたのアンコールステップの始めに → UntilStartOfNextMyEncore）
        m_delay = re.match(r"^次のあなたのアンコールステップの始めに", rest)
        if m_delay:
            inner = cluster_actions(rest[m_delay.end():])
            if inner is None:
                return None
            steps.append(Step("UntilStartOfNextMyEncore", [], children=inner))
            return steps
        # X 定義句（Ｘは…に等しい）が動作の直後に現れたら SetXValue を産んで剥離
        m_xdef = re.match(r"^。?Ｘは(.+?)に等しい。?", rest)
        if m_xdef:
            x_tokens = _parse_x_expr(m_xdef.group(1))
            if x_tokens is None:
                return None
            steps.insert(0, Step("SetXValue", x_tokens))
            rest = rest[m_xdef.end():]
            continue
        # 前置費用段（［費用］… → PayCost 包裹；多肢オプション内や効果冒頭の費用）
        if rest.startswith("［"):
            end = rest.find("］")
            if end < 0:
                return None
            ctk = _cost_to_tokens(rest[1:end])
            if ctk is None:
                return None
            tail = rest[end + 1:]
            inner = cluster_parse(tail)
            if inner is None:
                return None
            return steps + [Step("PayCost", ctk, children=inner)]
        # 動作間条件簇（…なら → 残り全体を If children に）
        mc = _try_mid_cond(rest)
        if mc is not None:
            cond, rest2 = mc
            if cond.startswith("IfTarget:"):
                inner = cluster_actions(rest2)
                if inner is None:
                    return None
                steps.append(Step("IfTarget", [cond[len("IfTarget:"):]], children=inner))
                return steps
            if cond.startswith("If:"):
                cond = cond[len("If:"):]
            inner = cluster_actions(rest2)
            if inner is None:
                return None
            steps.append(Step("If", [cond], children=inner))
            return steps
        m_obj = _try_obj(rest)
        if m_obj is not None:
            obj_steps, rest2 = m_obj
            steps.extend(obj_steps)
            rest = rest2
            continue
        m_act = _try_action(rest)
        if m_act is not None:
            act_steps, rest2, opt = m_act
            consumed = rest[:len(rest) - len(rest2)]
            # 任意動作（…てよい で消費）→ 産物を Question で包む（単発近似）
            if re.search(r"てよい。?$", consumed.strip("、。，, ")):
                act_steps = [Step("Question", ["执行本效果？（选否则跳过）"],
                                  children=list(act_steps))]
            # Burn X：後方の「Ｘは…に等しい」定義句を先読みして SetXValue を Burn の前に
            # （磨り1枚+レベル定義は MillUpTo(Revealed,1) に差し替え——既存テンプレと同形）
            if act_steps and getattr(act_steps[-1], "op", "") == "Burn" \
                    and list(getattr(act_steps[-1], "args", None) or []) in (["X"], ["Ｘ"]):
                mx = re.search(r"Ｘは(.+?)に等しい", rest2)
                if mx:
                    toks = _parse_x_expr(mx.group(1))
                    if toks is None:
                        return None
                    act_steps.insert(0, Step("SetXValue", toks))
                    rest2 = rest2[:mx.start()] + rest2[mx.end():]
                    if toks and str(toks[0]) == "ThatCardLevel" and steps \
                            and getattr(steps[-1], "op", "") == "Mill" \
                            and list(getattr(steps[-1], "args", None) or []) == ["1"]:
                        steps[-1] = Step("MillUpTo", ["Revealed", "1"])
            steps.extend(act_steps)
            rest = rest2
            continue
        # 「…てよい」末尾の残渣を剥がして再試行（任意フラグ）
        m_te = re.match(r"^(?:て|し)てよい", rest)
        if m_te:
            last_optional = True
            rest = rest[m_te.end():]
            continue
            rest = rest[m2.end():]
            continue
        return None
    # 単発任意：動作列全体が「…てよい」で終わり、前後に条件/そうしたらが無い場合に Question 包
    if last_optional and steps:
        pass   # 語彙側で「てよい」を吸収済みの場合は、その動作が最後なら包む
    return steps

# --------------------------------------------------------------------------
# 多肢选项の cluster 自前解析（オプション内部も cluster_parse で処理）
# --------------------------------------------------------------------------
def _mc_cluster(seg: str) -> Optional[List[Step]]:
    """次のNつの効果のうち…『…』『…』——オプション毎に cluster_parse を適用。
    既存 _parse_multiple_choice が失敗する新句式オプション（費用段・新動作列）を救済。"""
    s = re.split(r"【リプレイ】", seg)[0]
    m_choice = re.search(
        r"(?:次の(?:\d+つの)?|以下の)効果のうちあなたが選んだ1つを行(?:ってよい|う)。?", s)
    if m_choice is None:
        return None
    prefix = s[:m_choice.start()].strip("、。，, \t")
    rest2 = s[m_choice.end():]
    if rest2.startswith("『"):
        segs = _split_quoted_options(rest2)
        if segs is None:
            return None
    else:
        segs = [x for x in re.split(r"。あなたは", rest2) if x.strip()]
    options = []
    for i, ot in enumerate(segs):
        st = cluster_parse(ot)
        if st is None:
            return None
        options.append(Step("Option", ["效果%d" % (i + 1)], children=st))
    mc_steps = [Step("MultipleChoiceQuestion", ["選択要実行の効果"], children=options)]
    if prefix:
        pre = cluster_parse(prefix)
        if pre is not None:
            return pre + mc_steps
        conds = []
        p2 = prefix
        for rx, mk in _CONDITION_PHRASES:
            m = rx.search(p2)
            if m:
                conds.append(mk(m))
                p2 = p2[:m.start()] + p2[m.end():]
                break
        p2 = p2.strip("、。，, \t")
        if conds and not p2:
            for cond in reversed(conds):
                mc_steps = [Step("If", [cond], children=mc_steps)]
            return mc_steps
        return None
    return mc_steps


# --------------------------------------------------------------------------
# 主エントリ（_parse_effect_sentences 相当）
# --------------------------------------------------------------------------
def cluster_parse(seg: str) -> Optional[List[Step]]:
    """簇版效果段解析：前置剥離 → 多肢委譲 → 条件収集（既存 15060 手順）→ 動作列 → 逆順 If 化"""
    s = seg
    # 前置剥離（既存 _parse_effect_sentences 冒頭と同一語彙の最小）
    s = re.sub(r"^この能力は1ターンにつき[123]回まで発動する。?", "", s)
    s = s.strip("、。，, \t")
    # 多肢簇：既存委譲を優先（検証一致維持）→ 失敗時は cluster 自前（新句式オプション救済）
    if re.search(r"(?:次の(?:\d+つの)?|以下の)効果のうちあなたが選んだ1つを行", s):
        mc = _parse_multiple_choice(s)
        if mc is not None:
            return mc
        mc2 = _mc_cluster(s)
        if mc2 is not None:
            return mc2
    # 条件収集（既存 _parse_effect_sentences 15060 手順の移植）
    m_xdef = re.search(r"Ｘは", s)
    xdef_start = m_xdef.start() if m_xdef else -1
    quote_spans = []
    _stack = []
    for _i, _ch in enumerate(s):
        if _ch == "『":
            _stack.append(_i)
        elif _ch == "』" and _stack:
            quote_spans.append((_stack.pop(), _i))
    conds = []
    for rx, mk in _CONDITION_PHRASES:
        for m in rx.finditer(s):
            if xdef_start >= 0 and m.start() >= xdef_start:
                continue
            if any(sp <= m.start() and m.end() <= ep for sp, ep in quote_spans):
                continue
            conds.append((m.start(), m.end(), mk(m)))
    if not conds:
        return cluster_actions(s)
    conds.sort(key=lambda t: t[0])
    clean = []
    prev_end = 0
    for stt, e, cond in conds:
        if stt >= prev_end:
            clean.append((stt, e, cond))
            prev_end = e
    seg_parts = []
    prev = 0
    for stt, e, cond in clean:
        seg_parts.append((cond, s[prev:stt]))
        prev = e
    final_txt = s[prev:]
    inner = cluster_actions(final_txt)
    if inner is None:
        return None
    for cond, txt in reversed(seg_parts):
        st = cluster_actions(txt)
        if st is None:
            # 前缀为纯 trigger 头/标点残片（无动作语义，如『このカードのアタックの終わりに、』）
            # ——剥净为空则跳过该前缀，仅包条件（2026-09-10 rescue 轮 4 修正）
            if not _strip_guides(txt).strip("、。，, \t"):
                continue
            return None
        inner = st + [Step("If", [cond], children=inner)]
    return inner

# --------------------------------------------------------------------------
# Step 木 → dict（既存 json 構造との比較用）
# --------------------------------------------------------------------------
def step_to_dict(st) -> dict:
    if isinstance(st, Step):
        op = st.op
        args = list(st.args or [])
        children = list(st.children or [])
    elif isinstance(st, dict):
        op = st.get("op", "")
        args = list(st.get("args") or [])
        children = st.get("children") or []
    else:
        op = getattr(st, "op", "")
        args = list(getattr(st, "args", None) or [])
        children = getattr(st, "children", None) or []
    return {"op": op, "args": args,
            "children": [step_to_dict(c) for c in children]}

def steps_to_dict(steps) -> list:
    return [step_to_dict(s) for s in steps]
