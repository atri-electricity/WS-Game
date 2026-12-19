# -*- coding: utf-8 -*-
"""验证：日文效果解析器样式（通用模板命中 + 未知效果记录）。"""
import sys
import os

try:  # CI 的 Windows runner 默认 cp1252 控制台，需要显式 UTF-8 输出
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ws.jp_effect import parse_jp_abilities


def dump_ab(ab, ind=0):
    pad = "  " * ind
    print(pad + "kind=%s trigger=%r cost=%d body=%d" % (
        ab.kind, ab.trigger, len(ab.cost), len(ab.body)))
    for st in ab.cost:
        print(pad + "  cost:", st.op, st.args)
    for st in ab.body:
        print(pad + "  body:", st.op, st.args,
              ("children=%d" % len(st.children) if st.children else ""))


# 1) 常驻加攻（带回合条件）
t1 = "【永】あなたのターン中、このカードのパワーを+1000。"
abs1, unk1 = parse_jp_abilities(t1)
print("== 1 ==")
assert not unk1, unk1
assert len(abs1) == 1 and abs1[0].kind == "cont"
assert abs1[0].body[0].op == "If" and [x.replace("PerTarget ", "") for x in abs1[0].body[0].args if x != "OptionalPay"] == ["MyTurn"]
assert abs1[0].body[0].children[0].op == "GainPower"
dump_ab(abs1[0])

# 2) 自动触发加攻
t2 = "【自】このカードがアタックした時、このカードのパワーを+2000。"
abs2, unk2 = parse_jp_abilities(t2)
print("== 2 ==")
assert not unk2, unk2
assert abs2[0].trigger == "OnAttack"
assert abs2[0].body[0].op == "GainPower" and [x.replace("PerTarget ", "") for x in abs2[0].body[0].args if x != "OptionalPay"] == ["2000"]
dump_ab(abs2[0])

# 3) 起效果（费用 + 效果）
t3 = "【起】［ストックを1枚使用する］このカードを思い出にする。"
abs3, unk3 = parse_jp_abilities(t3)
print("== 3 ==")
assert not unk3, unk3
assert abs3[0].kind == "act"
assert abs3[0].cost[0].op == "PayStock" and [x.replace("PerTarget ", "") for x in abs3[0].cost[0].args if x != "OptionalPay"] == ["1"]
# SendSelf：源卡→回忆区（MoveCard 依赖 targets，无前置目标时不会移动）
assert abs3[0].body[0].op == "SendSelf" and [x.replace("PerTarget ", "") for x in abs3[0].body[0].args if x != "OptionalPay"] == ["Memory"]
dump_ab(abs3[0])

# 4) 登场回收（必选1张）
t4 = "【自】このカードが登場した時、自分の控え室のキャラを1枚選び、手札に戻す。"
abs4, unk4 = parse_jp_abilities(t4)
print("== 4 ==")
assert not unk4, unk4
assert abs4[0].trigger == "OnPlay"
assert [st.op for st in abs4[0].body] == ["SearchLocationForTargets", "MoveCard"]
# [TOOL-2] 期望过时（模板已精化）：现产出在筛选前插入 "CardType Character"
# （与 L4914 等既有写法一致；本测试自 2026/9/2 起即红，非本会话回归）
assert [x.replace("PerTarget ", "") for x in abs4[0].body[0].args if x != "OptionalPay"] == ["WaitingRoom", "1", "1", "CardType Character", "Any"], \
    abs4[0].body[0].args
dump_ab(abs4[0])

# 5) 复杂效果（未覆盖）→ unknown 记录
t5 = ("【自】このカードのバトル相手がリバースした時、あなたは自分のキャラを1枚選び、"
      "そのキャラをレストし、後列の空いている枠に移動してよい。")
abs5, unk5 = parse_jp_abilities(t5)
print("== 5 ==")
assert not abs5, abs5
assert len(unk5) == 1, unk5
print("unknown 记录:", unk5[0][:60], "...")

# 6) 未知费用（手札丢弃）→ 现在应命中（第二批模板）
t6 = "【起】［手札を1枚控え室に置く］このカードを思い出にする。"
abs6, unk6 = parse_jp_abilities(t6)
print("== 6 ==")
assert not unk6, unk6
assert abs6[0].cost[0].op == "Discard" and [x.replace("PerTarget ", "") for x in abs6[0].cost[0].args if x != "OptionalPay"] == ["1", "Any"]
assert abs6[0].body[0].op == "SendSelf" and [x.replace("PerTarget ", "") for x in abs6[0].body[0].args if x != "OptionalPay"] == ["Memory"]
dump_ab(abs6[0])

# 7) 伤害
t7 = "【自】このカードが登場した時、相手に1ダメージを与える。"
abs7, unk7 = parse_jp_abilities(t7)
print("== 7 ==")
assert not unk7, unk7
assert abs7[0].trigger == "OnPlay"
assert abs7[0].body[0].op == "Burn" and [x.replace("PerTarget ", "") for x in abs7[0].body[0].args if x != "OptionalPay"] == ["1"]
dump_ab(abs7[0])

# 8) 魂+1
t8 = "【自】このカードがアタックした時、このカードのソウルを+1。"
abs8, unk8 = parse_jp_abilities(t8)
print("== 8 ==")
assert not unk8, unk8
# [JP349] ⑱：「このカードのソウルを+N」现在会先落 `TargetSelf`（前面选过目标时，
#   这一加魂必须回到此卡身上）⇒ body[0]=TargetSelf, body[1]=GainSoul。
assert abs8[0].body[0].op == "TargetSelf"
assert abs8[0].body[1].op == "GainSoul" and [x.replace("PerTarget ", "") for x in abs8[0].body[1].args if x != "OptionalPay"] == ["1"]

# 9) 常驻：レスト条件 + 加攻
t9 = "【永】このカードがレストしているなら、このカードのパワーを+1000。"
abs9, unk9 = parse_jp_abilities(t9)
print("== 9 ==")
assert not unk9, unk9
assert abs9[0].body[0].op == "If" and [x.replace("PerTarget ", "") for x in abs9[0].body[0].args if x != "OptionalPay"] == ["CardPosition rest"]
assert abs9[0].body[0].children[0].op == "GainPower"

# 10) 起效果：レスト费用 + 加攻
t10 = "【起】［このカードをレストする］このカードのパワーを+2000。"
abs10, unk10 = parse_jp_abilities(t10)
print("== 10 ==")
assert not unk10, unk10
assert abs10[0].cost[0].op == "RestSelf"
assert abs10[0].body[0].op == "GainPower" and [x.replace("PerTarget ", "") for x in abs10[0].body[0].args if x != "OptionalPay"] == ["2000"]

# 11) 检索（山札→手札）：公开顶 1 张 → 从公开卡中选角色 → 手札
t11 = "【自】このカードが登場した時、自分の山札を上から1枚見て、その中からキャラを1枚選び、手札に加える。"
abs11, unk11 = parse_jp_abilities(t11)
print("== 11 ==")
assert not unk11, unk11
assert abs11[0].body[0].op == "RevealUpTo"
assert [x.replace("PerTarget ", "") for x in abs11[0].body[0].args if x != "OptionalPay"] == ["Deck", "1"]
assert abs11[0].body[-1].op == "MoveCard"
dump_ab(abs11[0])

# 12) 拉后移动（后排空位）
t12 = "【自】このカードのバトル相手がリバースした時、このカードを後列の空いている枠に移動してよい。"
abs12, unk12 = parse_jp_abilities(t12)
print("== 12 ==")
assert not unk12, unk12
assert abs12[0].trigger == "OnReverseOpponent"
# 単発可选（移動してよい）：机制级 Question 守卫（选否则不移动）
assert abs12[0].body[0].op == "Question"
assert abs12[0].body[0].children[0].op == "MoveToOpenPosition"
assert [x.replace("PerTarget ", "") for x in abs12[0].body[0].children[0].args if x != "OptionalPay"] == ["False", "True"]
dump_ab(abs12[0])

# 13) 变量 X 静态：控え室の「名」の枚数×1000 → 选卡存在检查 + 此卡+X
t13 = ("【自】このカードが手札から舞台に置かれた時、あなたは自分の、《魔法》か《武器》か《商人》のキャラを1枚選び、"
       "そのターン中、このカードのパワーを＋Ｘ。Ｘはあなたの控え室の「オンステージ！アナスタシア」の枚数×1000に等しい。")
abs13, unk13 = parse_jp_abilities(t13)
print("== 13 ==")
assert not unk13, unk13
ops13 = [st.op for st in abs13[0].body]
assert ops13 == ["SetXValue", "TargetCharacters", "NarrowTargets", "TargetSelf", "GainPower"], ops13
assert [x.replace("PerTarget ", "") for x in abs13[0].body[0].args if x != "OptionalPay"] == ["CountInWaitingRoom NameEquals オンステージ！アナスタシア", "*", "1000"]
assert abs13[0].body[-1].args == ["X"]
dump_ab(abs13[0])

# 14) 变量 X 动态：省略对象（作用于选中卡）+ そのキャラのソウル×1000
t14 = ("【自】このカードがアタックした時、あなたは他の自分の、《魔法》か《武器》か《商人》のキャラを1枚選び、"
       "そのターン中、パワーを＋Ｘ。Ｘはそのキャラのソウル×1000に等しい。")
abs14, unk14 = parse_jp_abilities(t14)
print("== 14 ==")
assert not unk14, unk14
ops14 = [st.op for st in abs14[0].body]
assert ops14 == ["TargetCharacters", "NarrowTargets", "SetXValue", "GainPower"], ops14
assert [x.replace("PerTarget ", "") for x in abs14[0].body[2].args if x != "OptionalPay"] == ["ThatCardSoul", "*", "1000"]
assert [x.replace("PerTarget ", "") for x in abs14[0].body[3].args if x != "OptionalPay"] == ["X"]
dump_ab(abs14[0])

# 15) 变量 X 动态：磨2张 → 此卡+X（それらのカードの…枚数×2000）
t15 = ("【自】このカードが手札から舞台に置かれた時、あなたは自分の山札の上から2枚を、控え室に置き、"
       "そのターン中、このカードのパワーを＋Ｘ。Ｘはそれらのカードの、《魔法》か《武器》か《商人》のキャラの枚数×2000に等しい。")
abs15, unk15 = parse_jp_abilities(t15)
print("== 15 ==")
assert not unk15, unk15
ops15 = [st.op for st in abs15[0].body]
assert ops15 == ["Mill", "SetXValue", "TargetSelf", "GainPower"], ops15
assert [x.replace("PerTarget ", "") for x in abs15[0].body[0].args if x != "OptionalPay"] == ["2"]
assert [x.replace("PerTarget ", "") for x in abs15[0].body[1].args if x != "OptionalPay"] == ["MilledCountInWaitingRoom HasTrait 魔法|武器|商人", "*", "2000"]
dump_ab(abs15[0])

# 16) 变量 X 动态：磨2张 → レベルＸ以下《魔女教》選び手札（それらのカードのレベルの合計）
t16 = ("【自】［手札を1枚控え室に置く］このカードが【リバース】した時、あなたはコストを払ってよい。そうしたら、"
       "あなたは自分の山札の上から2枚を、控え室に置き、自分の控え室のレベルＸ以下の《魔女教》のキャラを1枚選び、"
       "手札に戻す。Ｘはそれらのカードのレベルの合計に等しい。（CXのレベルは0として扱う）")
abs16, unk16 = parse_jp_abilities(t16)
print("== 16 ==")
assert not unk16, unk16
assert abs16[0].trigger == "OnReversed"
assert abs16[0].body[0].op == "PayCost"
kids16 = abs16[0].body[0].children
assert [st.op for st in kids16] == ["Mill", "SetXValue", "SearchLocationForTargets", "ChooseCardsFromTargets", "MoveCard"], kids16
assert [x.replace("PerTarget ", "") for x in kids16[1].args if x != "OptionalPay"] == ["SumLevelOfMilled"]
# [TOOL-2b] 同步 SearchLocationForTargets 期望（模板已精化，插入 CardType Character）
assert [x.replace("PerTarget ", "") for x in kids16[2].args if x != "OptionalPay"] == ["WaitingRoom", "1", "1", "CardType Character", "Compare ThatCardsLevel X OrLess"], kids16[2].args
assert [x.replace("PerTarget ", "") for x in kids16[3].args if x != "OptionalPay"] == ["1", "1", "HasTrait 魔女教"]
dump_ab(abs16[0])

# 17) 变量 X 动态：公開1枚 → レベルＸ以下選び手札（公開されたカードのレベル）
t17 = ("【自】［手札を1枚控え室に置く］このカードが手札から舞台に置かれた時、あなたはコストを払ってよい。そうしたら、"
       "あなたは自分の山札の上から1枚を公開し、自分の控え室のレベルＸ以下のキャラを1枚選び、手札に戻す。"
       "Ｘは公開されたカードのレベルに等しい。（CXのレベルは0として扱う。公開したカードは元に戻す）")
abs17, unk17 = parse_jp_abilities(t17)
print("== 17 ==")
assert not unk17, unk17
kids17 = abs17[0].body[0].children
assert [st.op for st in kids17] == ["RevealExactly", "SetXValue", "SearchLocationForTargets", "MoveCard"], kids17
assert [x.replace("PerTarget ", "") for x in kids17[0].args if x != "OptionalPay"] == ["Deck", "1"]
assert [x.replace("PerTarget ", "") for x in kids17[1].args if x != "OptionalPay"] == ["RevealedCardLevel"]
assert [x.replace("PerTarget ", "") for x in kids17[2].args if x != "OptionalPay"] == ["WaitingRoom", "1", "1", "CardType Character", "Compare ThatCardsLevel X OrLess"], kids17[2].args
dump_ab(abs17[0])

# 18) 变量 X 静态比较：バトル相手レベルがＸ以下 → 时钟处理（シリウス）
t18 = ("【自】このカードが【リバース】した時、このカードのバトル相手のレベルがＸ以下なら、"
       "あなたは相手のクロックの上から1枚を、控え室に置いてよい。そうしたら、あなたはそのキャラをクロック置場に置く。"
       "Ｘはあなたの控え室の「待ちわびた人シリウス」の枚数に等しい。")
abs18, unk18 = parse_jp_abilities(t18)
print("== 18 ==")
assert not unk18, unk18
ops18 = [st.op for st in abs18[0].body]
assert ops18 == ["SetXValue", "TargetBattleOpponent", "IfTarget"], ops18
assert [x.replace("PerTarget ", "") for x in abs18[0].body[0].args if x != "OptionalPay"] == ["CountInWaitingRoom NameEquals 待ちわびた人シリウス"]
if18 = abs18[0].body[2]
assert [x.replace("PerTarget ", "") for x in if18.args if x != "OptionalPay"] == ["Compare ThatCardsLevel X OrLess"]
assert [st.op for st in if18.children] == ["OpponentClockTopToWaitingRoom", "MoveCard"]
dump_ab(abs18[0])

# 19) 嵌套『』选项（ベアトリス）：多选一 + Repeat 2 + 相手入れ替え（X=所选卡等级-1）
t19 = ("【自】このカードが手札から舞台に置かれた時、次の2つの効果のうちあなたが選んだ1つを行う。"
       "『あなたは自分のクロックの下から1枚を、控え室に置いてよい。』"
       "『次の行動を2回行う。『あなたは相手のレベル1以上のキャラを1枚選んでよい。そうしたら、"
       "相手は自分の控え室のレベルＸ以下のキャラを1枚選び、入れ替える。"
       "Ｘはあなたが選んだキャラのレベル－1に等しい。』』")
abs19, unk19 = parse_jp_abilities(t19)
print("== 19 ==")
assert not unk19, unk19
mc = abs19[0].body[0]
assert mc.op == "MultipleChoiceQuestion" and len(mc.children) == 2, mc
opt1, opt2 = mc.children
# 选项1 内容为単発可选句（…置いてよい）→ 机制级 Question 守卫
assert opt1.children[0].op == "Question"
assert opt1.children[0].children[0].op == "SendClockBottomToWaitingRoom"
rep = opt2.children[0]
assert rep.op == "Repeat" and [x.replace("PerTarget ", "") for x in rep.args if x != "OptionalPay"] == ["2"]
k2 = rep.children
assert [st.op for st in k2] == ["TargetOpponentCharacters", "NarrowTargets",
                                "ChooseCharacterFromTargets_Optional", "IfHasTarget"], k2
assert [x.replace("PerTarget ", "") for x in k2[1].args if x != "OptionalPay"] == ["CardLevel >= 1"]
inner = k2[3].children
assert inner[0].op == "SetXValue" and [x.replace("PerTarget ", "") for x in inner[0].args if x != "OptionalPay"] == ["TargetCardsLevel", "-", "1"]
assert inner[1].op == "SwapOpponentTargetWithWaitingRoom"
dump_ab(abs19[0])

# 20) InHand 手札レベル調整（ベアトリス【永】）
t20 = "【永】あなたの控え室のCXが3枚以下なら、あなたの手札のこのカードのレベルを－1。"
abs20, unk20 = parse_jp_abilities(t20)
print("== 20 ==")
assert not unk20, unk20
assert abs20[0].trigger == "InHand", abs20[0].trigger
if20 = abs20[0].body[0]
assert if20.op == "If" and [x.replace("PerTarget ", "") for x in if20.args if x != "OptionalPay"] == ["Compare ClimaxesInWaitingRoom 3 OrLess"]
assert if20.children[0].op == "LoseLevel" and [x.replace("PerTarget ", "") for x in if20.children[0].args if x != "OptionalPay"] == ["1"]
dump_ab(abs20[0])

# 21) 集中变体：めくりCX1枚につき + 复合费用（(1)+自己横置 / (1)+横置2角色）
t21a = ("【起】集中 ［(1) このカードを【レスト】する］ あなたは自分の山札の上から4枚をめくり、"
        "控え室に置く。それらのカードのCX1枚につき、あなたは自分の控え室のキャラを1枚まで選び、手札に戻す。")
abs21a, unk21a = parse_jp_abilities(t21a)
print("== 21a ==")
assert not unk21a, unk21a
# stock-first：开头 (1)=库存支付数（引擎 PayCost 首参数），横置自身在后
assert [(s.op, s.args) for s in abs21a[0].cost] == [("PayStock", ["1"]), ("RestSelf", [])], \
    [(s.op, s.args) for s in abs21a[0].cost]
assert abs21a[0].body[0].op == "Brainstorm" and [x.replace("PerTarget ", "") for x in abs21a[0].body[0].args if x != "OptionalPay"] == ["4"]
pc = abs21a[0].body[1]
assert pc.op == "PerClimax"
assert [c.op for c in pc.children] == ["SearchLocationForTargets", "MoveCard"]
assert [x.replace("PerTarget ", "") for x in pc.children[0].args if x != "OptionalPay"] == ["WaitingRoom", "0", "1", "CardType Character", "Any"], pc.children[0].args
dump_ab(abs21a[0])

t21b = ("【起】集中 ［(1) あなたのキャラを2枚【レスト】する］ あなたは自分の山札の上から4枚をめくり、"
        "控え室に置く。それらのカードのCX1枚につき、あなたは自分の山札を見て赤か《魔法》か《武器》のキャラを"
        "1枚まで選んで相手に見せ、手札に加え、その山札をシャッフルする。")
abs21b, unk21b = parse_jp_abilities(t21b)
print("== 21b ==")
assert not unk21b, unk21b
assert [(s.op, s.args) for s in abs21b[0].cost] == [("PayStock", ["1"]), ("Rest", ["2"])], \
    [(s.op, s.args) for s in abs21b[0].cost]
pcb = abs21b[0].body[1]
assert [c.op for c in pcb.children] == ["SearchLocationForTargets", "MoveCard", "Shuffle"]
assert [x.replace("PerTarget ", "") for x in pcb.children[0].args if x != "OptionalPay"] == ["Deck", "0", "1", "CardType Character", "IsColor R || HasTrait 魔法|武器"], pcb.children[0].args
dump_ab(abs21b[0])

# 22) 共鳴（Resonance）：公开手牌指定名 + CXフェイズ + 加攻 + 获得能力（バトル中伤害免疫）
t22 = ("【自】共鳴 ［手札の「オンステージ！フェルト」を1枚公開する］ あなたのCXフェイズの始めに、あなたはコストを払ってよい。"
       "そうしたら、次の相手のターンの終わりまで、このカードのパワーを＋1500し、"
       "このカードは次の能力を得る。『【永】このカードのバトル中、あなたは相手のキャラの【自】の効果によるダメージを受けない。』")
abs22, unk22 = parse_jp_abilities(t22)
print("== 22 ==")
assert not unk22, unk22
assert abs22[0].trigger == "StartClimaxPhase", abs22[0].trigger
assert "Resonance:オンステージ！フェルト" in abs22[0].tags
pc22 = abs22[0].body[0]
assert pc22.op == "PayCost" and [x.replace("PerTarget ", "") for x in pc22.args if x != "OptionalPay"] == ["RevealHandNamed", "オンステージ！フェルト"]   # [P8d] 忽略可选费用标记
ops22 = [st.op for st in pc22.children]
assert ops22 == ["GainPower", "GainEffect"], ops22
assert [x.replace("PerTarget ", "") for x in pc22.children[0].args if x != "OptionalPay"] == ["1500"]
ge = pc22.children[1]
assert ge.children and ge.children[0].op == "GainSpecialEffect"
assert [x.replace("PerTarget ", "") for x in ge.children[0].args if x != "OptionalPay"] == ["ImmuneToOpponentEffectDamage"]
dump_ab(abs22[0])

# 23) InHand 異なるカード名のCX条件（014 第一段）
t23 = "【永】あなたの控え室の異なるカード名のCXが3枚以上なら、あなたの手札のこのカードのレベルを－1。"
abs23, unk23 = parse_jp_abilities(t23)
print("== 23 ==")
assert not unk23, unk23
assert abs23[0].trigger == "InHand"
assert [x.replace("PerTarget ", "") for x in abs23[0].body[0].args if x != "OptionalPay"] == ["Compare DistinctClimaxesInWaitingRoom 3 OrMore"]
assert abs23[0].body[0].children[0].op == "LoseLevel"
dump_ab(abs23[0])

# 24) 特徴在场条件：他のあなたの《A》か《B》のキャラがいるなら
t24a = ("【自】このカードが手札から舞台に置かれた時、他のあなたの、《魔法》か《武器》か《商人》のキャラがいるなら、"
        "そのターン中、このカードのパワーを＋2000。")
abs24a, unk24a = parse_jp_abilities(t24a)
print("== 24a ==")
assert not unk24a, unk24a
if24a = abs24a[0].body[0]
assert if24a.op == "If" and [x.replace("PerTarget ", "") for x in if24a.args if x != "OptionalPay"] == ["OtherCharsWithTrait 1 OrMore HasTrait 魔法|武器|商人"]
assert [x.replace("PerTarget ", "") for x in if24a.children[0].args if x != "OptionalPay"] == ["2000"]
dump_ab(abs24a[0])

t24b = ("【永】あなたのターン中、他のあなたの、赤か《魔法》か《武器》のキャラがいるなら、このカードのパワーを＋3000。")
abs24b, unk24b = parse_jp_abilities(t24b)
print("== 24b ==")
assert not unk24b, unk24b
inner24b = abs24b[0].body[0].children[0]
assert inner24b.op == "If"
assert [x.replace("PerTarget ", "") for x in inner24b.args if x != "OptionalPay"] == ["OtherCharsWithTrait 1 OrMore IsColor R || HasTrait 魔法|武器"]
dump_ab(abs24b[0])

# 25) CXコンボ：CX置場条件 + リンクCX + 等级回收（变体2）
t25 = ("【自】【CXコンボ】このカードのバトル相手が【リバース】した時、あなたのCX置場に「うちらの勝ちや」があるなら、"
       "あなたは自分の控え室のレベル2以上のキャラを1枚まで選び、手札に戻し、"
       "あなたの控え室の『【リンク】 王選』を持つ異なるカード名のCXが3枚以上なら、"
       "自分の控え室のカードを1枚まで選び、ストック置場に置く。")
abs25, unk25 = parse_jp_abilities(t25)
print("== 25 ==")
assert not unk25, unk25
if25 = abs25[0].body[0]
assert if25.op == "If" and [x.replace("PerTarget ", "") for x in if25.args if x != "OptionalPay"] == ["ClimaxInZone うちらの勝ちや"]
kids25 = if25.children
assert kids25[0].op == "SearchLocationForTargets" and [x.replace("PerTarget ", "") for x in kids25[0].args if x != "OptionalPay"] == ["WaitingRoom", "0", "1", "CardType Character", "ThatCardsLevel 2 OrMore"], (kids25[0].op, kids25[0].args)
assert kids25[2].op == "If" and [x.replace("PerTarget ", "") for x in kids25[2].args if x != "OptionalPay"] == ["Compare LinkClimaxInWaitingRoom 3 OrMore"]
dump_ab(abs25[0])

# 26) CXコンボ：获得能力（ソウル-3，变体5）
t26 = ("【自】【CXコンボ】このカードのバトル相手が【リバース】した時、あなたのCX置場に「利己的な権利」があるなら、"
       "次の相手のターンの終わりまで、このカードは次の能力を得る。『【永】 このカードの正面のキャラのソウルを－3。』")
abs26, unk26 = parse_jp_abilities(t26)
print("== 26 ==")
assert not unk26, unk26
assert [x.replace("PerTarget ", "") for x in abs26[0].body[0].args if x != "OptionalPay"] == ["ClimaxInZone 利己的な権利"]
ge26 = abs26[0].body[0].children[0]
assert ge26.op == "GainEffect" and len(ge26.children) == 2, ge26.children
assert ge26.children[0].op == "TargetFacing" and [x.replace("PerTarget ", "") for x in ge26.children[1].args if x != "OptionalPay"] == ["-3"]
dump_ab(abs26[0])

# 27) 触发时机：トリガーアイコンCX置場（treasure）
t27 = ("【自】あなたのトリガーアイコンが[[treasure.gif]]のCXがCX置場に置かれた時、"
       "あなたは自分のキャラを1枚選び、そのターン中、パワーを＋1500。")
abs27, unk27 = parse_jp_abilities(t27)
print("== 27 ==")
assert not unk27, unk27
assert abs27[0].trigger == "OnClimaxPlay TriggerIcons treasure"
assert [st.op for st in abs27[0].body] == ["TargetCharacters", "ChooseCharacterFromTargets", "GainPower"]
dump_ab(abs27[0])

# 28) 触发时机：CX置場に「名」が置かれた時 + 前列 + 特征在场条件链
t28 = ("【自】【CXコンボ】あなたのCX置場に「とっておきの大技」が置かれた時、前列にこのカードがいて、"
       "他のあなたの、赤か《魔法》か《武器》のキャラが4枚以上なら、あなたは自分の山札を上から2枚まで見て、"
       "赤か《魔法》か《武器》のキャラを2枚まで選んで相手に見せ、手札に加え、残りのカードを控え室に置く。")
abs28, unk28 = parse_jp_abilities(t28)
print("== 28 ==")
assert not unk28, unk28
assert abs28[0].trigger == "OnClimaxPlay Name とっておきの大技"
# 条件链：If FrontRowSelf -> If OtherCharsWithTrait -> 检索
cond1 = abs28[0].body[0]
assert cond1.op == "If" and [x.replace("PerTarget ", "") for x in cond1.args if x != "OptionalPay"] == ["FrontRowSelf"]
cond2 = cond1.children[0]
assert cond2.op == "If" and [x.replace("PerTarget ", "") for x in cond2.args if x != "OptionalPay"] == ["OtherCharsWithTrait 4 OrMore IsColor R || HasTrait 魔法|武器"]
search = cond2.children[1]
assert search.op == "SearchLocationForTargets" and [x.replace("PerTarget ", "") for x in search.args if x != "OptionalPay"] == ["Revealed", "0", "2", "CardType Character", "IsColor R || HasTrait 魔法|武器"], (search.op, search.args)
dump_ab(abs28[0])

# 29) 次の能力を与える（目标附加能力，内层【自】→ GainAbility）
t29 = ("【自】【CXコンボ】あなたのCX置場に「待ち続ける少女」が置かれた時、他のあなたの、赤か《魔法》か《武器》のキャラが2枚以上なら、"
       "あなたは他の自分のキャラを1枚選び、そのターン中、次の能力を与える。"
       "『【自】［手札を1枚控え室に置く］ このカードのバトル相手が【リバース】した時、あなたはコストを払ってよい。そうしたら、"
       "あなたは自分の控え室の、赤か《魔法》か《武器》のキャラを2枚まで選び、手札に戻す。』")
abs29, unk29 = parse_jp_abilities(t29)
print("== 29 ==")
assert not unk29, unk29
assert abs29[0].trigger == "OnClimaxPlay Name 待ち続ける少女"
kids29 = abs29[0].body[0].children
assert [st.op for st in kids29] == ["TargetCharacters", "ChooseCharacterFromTargets", "GainEffect"]
ga29 = kids29[2].children[0]
assert ga29.op == "GainAbility" and [x.replace("PerTarget ", "") for x in ga29.args if x != "OptionalPay"] == ["OnReverseOpponent"]
assert ga29.children[0].op == "PayCost"
dump_ab(abs29[0])

# 30) トリガーアイコン gate 时机 + 获得【自】能力（トリガーチェック2回）
t30 = ("【自】あなたのトリガーアイコンが[[gate.gif]]のCXがCX置場に置かれた時、そのターン中、このカードのパワーを＋1000し、"
       "このカードは次の能力を得る。『【自】［(1)］ このカードがアタックした時、あなたはコストを払ってよい。そうしたら、"
       "そのアタック中、あなたはトリガーステップにトリガーチェックを2回行う。』")
abs30, unk30 = parse_jp_abilities(t30)
print("== 30 ==")
assert not unk30, unk30
assert abs30[0].trigger == "OnClimaxPlay TriggerIcons gate"
assert abs30[0].body[0].op == "GainPower"
ga30 = abs30[0].body[1].children[0]
assert ga30.op == "GainAbility" and [x.replace("PerTarget ", "") for x in ga30.args if x != "OptionalPay"] == ["OnAttack"]
assert ga30.children[0].op == "PayCost"
# 2026-09-11：次数保留（トリガーチェックを2回行う → ExtraTriggerCheck ['2']）
assert any(getattr(c, "op", None) == "ExtraTriggerCheck"
           and list(getattr(c, "args", None) or []) == ["2"]
           for c in ga30.children[0].children)
dump_ab(abs30[0])

# 31) アラーム（Alarm）：时钟顶 + 前置费用 + 特征/名检索
t31 = ("【自】【クロック】アラーム ［手札を1枚控え室に置く］ このカードがクロックの1番上にあるなら、あなたのCXフェイズの始めに、"
       "あなたはコストを払ってよい。そうしたら、あなたは自分の山札を上から3枚まで見て、《魔法》か《武器》か《商人》のキャラか"
       "「取り戻すための戦い」を1枚まで選んで相手に見せ、手札に加え、残りのカードを控え室に置く。")
abs31, unk31 = parse_jp_abilities(t31)
print("== 31 ==")
assert not unk31, unk31
assert abs31[0].trigger == "Alarm", abs31[0].trigger
pc31 = abs31[0].body[0]
assert pc31.op == "PayCost" and [x.replace("PerTarget ", "") for x in pc31.args if x != "OptionalPay"] == ["Discard", "1", "Any"]   # [P8d]
assert [x.replace("PerTarget ", "") for x in pc31.children[1].args if x != "OptionalPay"] == ["Revealed", "0", "1", "CardType Character", "HasTrait 魔法|武器|商人 || NameEquals 取り戻すための戦い"], pc31.children[1].args
dump_ab(abs31[0])

# 32) アラーム入れ替え（时钟顶与休息室角色互换）
t32 = ("【自】【クロック】アラーム このカードがクロックの1番上にあるなら、あなたのメインフェイズの始めに、"
       "あなたは自分の控え室のキャラを1枚とこのカードを選び、入れ替えてよい。")
abs32, unk32 = parse_jp_abilities(t32)
print("== 32 ==")
assert not unk32, unk32
# [JP530] 卡面同时含「**あなたのメインフェイズの始めに**」⇒ 多触发以 `|` 连接
#   （同 `jp_effect.py:366` 的 `StartMyMainPhase|StartClimaxPhase` 约定）。
assert abs32[0].trigger in ("Alarm", "Alarm|StartMyMainPhase"), abs32[0].trigger
# 単発可选（入れ替えてよい）→ 机制级 Question 守卫
assert abs32[0].body[0].op == "Question"
assert abs32[0].body[0].children[0].op == "SwapClockTopWithWaitingRoom"
dump_ab(abs32[0])

# 33) トリガーアイコン费用：手札のgate CXを控え室に置く
t33 = ("【自】［手札のトリガーアイコンが[[gate.gif]]のCXを1枚控え室に置く］ このカードが手札から舞台に置かれた時、"
       "あなたはコストを払ってよい。そうしたら、あなたは自分の控え室の、赤か《魔法》か《武器》のキャラを1枚選び、手札に戻す。")
abs33, unk33 = parse_jp_abilities(t33)
print("== 33 ==")
assert not unk33, unk33
assert abs33[0].body[0].op == "PayCost"
assert [x.replace("PerTarget ", "") for x in abs33[0].body[0].args if x != "OptionalPay"] == ["Discard", "1", "TriggerIcon gate && IsClimax"]   # [P8d]
assert [x.replace("PerTarget ", "") for x in abs33[0].body[0].children[0].args if x != "OptionalPay"] == ["WaitingRoom", "1", "1", "CardType Character", "IsColor R || HasTrait 魔法|武器"], abs33[0].body[0].children[0].args
dump_ab(abs33[0])

# 34) トリガーアイコン検索 + 手札棄1（choice CX）
t34 = ("【自】このカードが舞台から控え室に置かれた時、あなたは自分の山札を上から4枚まで見て、"
       "トリガーアイコンが[[choice.gif]]のCXを1枚まで選んで相手に見せ、手札に加え、残りのカードを控え室に置く。"
       "手札に加えたなら、あなたは自分の手札を1枚選び、控え室に置く。")
abs34, unk34 = parse_jp_abilities(t34)
print("== 34 ==")
assert not unk34, unk34
assert abs34[0].trigger == "OnSentFromStageToWaitingRoom"
# _peek_fix 自动补全：RevealExactly -> 从 Revealed 检索 -> 加手 -> 弃1 -> 剩余入休息室
assert [st.op for st in abs34[0].body] == ["RevealExactly", "SearchLocationForTargets",
                                           "MoveCard", "DiscardOneAfterSearch",
                                           "PutTheRestIntoTheWaitingRoom"]
assert [x.replace("PerTarget ", "") for x in abs34[0].body[1].args if x != "OptionalPay"] == ["Revealed", "0", "1", "TriggerIcon choice"]
dump_ab(abs34[0])

# 35) InHand トリガーアイコンCX条件（gate）
t35 = "【永】あなたの控え室のトリガーアイコンが[[gate.gif]]のCXが3枚以上なら、あなたの手札のこのカードのレベルを－1。"
abs35, unk35 = parse_jp_abilities(t35)
print("== 35 ==")
assert not unk35, unk35
assert abs35[0].trigger == "InHand"
assert [x.replace("PerTarget ", "") for x in abs35[0].body[0].args if x != "OptionalPay"] == ["TriggerIconCXInWaitingRoom gate 3 OrMore"]
dump_ab(abs35[0])

# 36) ストック入れ替え（库存底↔手牌）
t36 = ("【自】このカードが手札から舞台に置かれた時、あなたは自分のストックの下から2枚までを、手札に戻し、"
       "自分の手札を同じ枚数選び、ストック置場の下に好きな順番で置く。")
abs36, unk36 = parse_jp_abilities(t36)
print("== 36 ==")
assert not unk36, unk36
assert abs36[0].body[0].op == "StockBottomToHandSwap" and [x.replace("PerTarget ", "") for x in abs36[0].body[0].args if x != "OptionalPay"] == ["2"]
dump_ab(abs36[0])

# 37) ストック全部→控え室 + スタンド（复合费用：舞台角色送休息室）
t37 = ("【自】【ターン1】［(2) 手札を2枚控え室に置き、他のあなたの舞台のキャラを1枚控え室に置く］ "
       "このカードのバトル相手が【リバース】した時、あなたはコストを払ってよい。そうしたら、"
       "あなたは自分のストックすべてを、控え室に置き、このカードを【スタンド】する。")
abs37, unk37 = parse_jp_abilities(t37)
print("== 37 ==")
assert not unk37, unk37
assert abs37[0].body[0].op == "PayCost"
assert [x.replace("PerTarget ", "") for x in abs37[0].body[0].args if x != "OptionalPay"] == ["2", "Discard", "2", "Any", "SendStageChar", "1"]
assert [st.op for st in abs37[0].body[0].children] == ["StockAllToWaitingRoom", "Stand"]
dump_ab(abs37[0])

# 38) 公開1枚→レベル0以下ならストック
t38 = ("【自】このカードが【リバース】した時、あなたは自分の山札の上から1枚を公開する。"
       "そのカードがレベル0以下のキャラならストック置場に置く。（そうでないなら元に戻す）")
abs38, unk38 = parse_jp_abilities(t38)
print("== 38 ==")
assert not unk38, unk38
assert abs38[0].body[0].op == "RevealExactly"
it38 = abs38[0].body[1]
assert it38.op == "IfTarget" and [x.replace("PerTarget ", "") for x in it38.args if x != "OptionalPay"] == ["CardLevel <= 0"]
assert it38.children[0].op == "MoveCard" and [x.replace("PerTarget ", "") for x in it38.children[0].args if x != "OptionalPay"] == ["Stock"]
dump_ab(abs38[0])

# 39) バトル中ダメージキャンセル（防御侧）：受けた伤害被取消 → 此卡回手牌
t39 = ("【自】このカードのバトル中、あなたの受けたダメージがキャンセルされた時、あなたはこのカードを手札に戻してよい。")
abs39, unk39 = parse_jp_abilities(t39)
print("== 39 ==")
assert not unk39, unk39
assert abs39[0].trigger == "OnMyDamageCanceled", abs39[0].trigger
# 単発可选（手札に戻してよい）→ 机制级 Question 守卫；SendSelf：源卡→手札
assert abs39[0].body[0].op == "Question"
assert abs39[0].body[0].children[0].op == "SendSelf"
assert [x.replace("PerTarget ", "") for x in abs39[0].body[0].children[0].args if x != "OptionalPay"] == ["Hand"]
dump_ab(abs39[0])

# 40) 与えたダメージキャンセル（攻击侧）：获得能力 → OnDamageCancel + 烧3
t40 = ("【自】［手札を1枚控え室に置く］ このカードが手札から舞台に置かれた時、あなたはコストを払ってよい。そうしたら、"
       "そのターン中、このカードは次の能力を得る。"
       "『【自】【ターン1】 このカードの与えたダメージがキャンセルされた時、あなたは相手に3ダメージを与えてよい。』"
       "（ダメージキャンセルは発生する）")
abs40, unk40 = parse_jp_abilities(t40)
print("== 40 ==")
assert not unk40, unk40
ge40 = abs40[0].body[0].children[0]
assert ge40.op == "GainEffect"
ga40 = ge40.children[0]
assert ga40.op == "GainAbility" and [x.replace("PerTarget ", "") for x in ga40.args if x != "OptionalPay"] == ["OnDamageCancel"]
# 単発可选（…ダメージを与えてよい）→ 机制级 Question 守卫
assert ga40.children[0].op == "Question"
assert ga40.children[0].children[0].op == "Burn" and [x.replace("PerTarget ", "") for x in ga40.children[0].children[0].args if x != "OptionalPay"] == ["3"]
dump_ab(abs40[0])

# 41) 複合共鳴費用：公開手牌指定名 + CX置場指定名送休息室
t41 = ("【自】【CXコンボ】共鳴 ［手札の「オンステージ！フェルト」を1枚公開し、あなたのCX置場の「顔を上げて、前を向いて」を1枚控え室に置く］ "
       "このカードのアタックの終わりに、あなたのレベルが2以上で、他のあなたのキャラが2枚以上なら、あなたはコストを払ってよい。"
       "そうしたら、あなたは自分の控え室の黄のキャラを3枚まで選び、手札に戻す。")
abs41, unk41 = parse_jp_abilities(t41)
print("== 41 ==")
assert not unk41, unk41
assert abs41[0].trigger == "OnAttackEnd"
assert "Resonance:オンステージ！フェルト" in abs41[0].tags
# 条件链：If OtherMyCharsGte 2 -> If Compare MyLevel 2 OrMore -> PayCost（费用嵌套在条件内）
cond41 = abs41[0].body[0]
assert cond41.op == "If" and [x.replace("PerTarget ", "") for x in cond41.args if x != "OptionalPay"] == ["OtherMyCharsGte 2"]
assert cond41.children[0].op == "If" and [x.replace("PerTarget ", "") for x in cond41.children[0].args if x != "OptionalPay"] == ["Compare MyLevel 2 OrMore"]
pc41 = cond41.children[0].children[0]
assert pc41.op == "PayCost"
# [NIK135b] 费用按名限定：原先产物丢掉了「顔を上げて、前を向いて」这个卡名，只生成
#   `SendClimax WaitingRoom`（送 CX 区最后一张）⇒ 任何 CX 都能付这笔费用＝语义错。
#   现为 `SendClimaxNamedWR <名>`（名字去空格后单 token）。
assert [x.replace("PerTarget ", "") for x in pc41.args if x != "OptionalPay"] == ["RevealHandNamed", "オンステージ！フェルト", "SendClimaxNamedWR", "顔を上げて、前を向いて"]   # [P8d][NIK135b]
dump_ab(abs41[0])

# 42) 公開1枚→条件で相手前列-6000
t42 = ("【自】このカードが手札から舞台に置かれた時、あなたは自分の山札の上から1枚を公開する。"
       "そのカードが《魔法》か《武器》か《商人》のキャラか「取り戻すための戦い」なら、"
       "あなたは相手の前列のキャラを1枚選び、そのターン中、パワーを－6000。（公開したカードは元に戻す）")
abs42, unk42 = parse_jp_abilities(t42)
print("== 42 ==")
assert not unk42, unk42
it42 = abs42[0].body[1]
assert it42.op == "IfTarget"
assert [x.replace("PerTarget ", "") for x in it42.args if x != "OptionalPay"] == ["HasTrait 魔法|武器|商人 || NameEquals 取り戻すための戦い"]
assert [st.op for st in it42.children] == ["TargetOpponentCharacters", "NarrowTargets",
                                           "ChooseCharacterFromTargets", "GainPower"]
assert [x.replace("PerTarget ", "") for x in it42.children[1].args if x != "OptionalPay"] == ["InOpponentCenterStage"]
dump_ab(abs42[0])

# 43) 【永】群体能力赋予：指定名角色 → 加攻 + 附加【自】能力
t43 = ("【永】他のあなたの「オンステージ！ユリウス」すべてに、パワーを＋1500し、次の能力を与える。"
       "『【自】［(2) 手札を2枚控え室に置く］ このカードがアタックした時、あなたはコストを払ってよい。そうしたら、相手に2ダメージを与える。』"
       "（ダメージキャンセルは発生する）")
abs43, unk43 = parse_jp_abilities(t43)
print("== 43 ==")
assert not unk43, unk43
assert abs43[0].trigger == "GiveAll"
if43 = abs43[0].body[0]
assert if43.op == "If" and any("NameEquals オンステージ！ユリウス" in str(x) for x in if43.args)   # [JP479] 容许 PerTarget 前缀
inner43 = if43.children[0]
assert inner43.op == "If" and [x.replace("PerTarget ", "") for x in inner43.args if x != "OptionalPay"] == ["Other"]
assert [st.op for st in inner43.children] == ["GainPower", "GainEffect"]
ga43 = inner43.children[1].children[0]
assert ga43.op == "GainAbility" and [x.replace("PerTarget ", "") for x in ga43.args if x != "OptionalPay"] == ["OnAttack"]
dump_ab(abs43[0])

# 44) 【永】特征群体能力赋予 + フロントアタック + リバースしない
t44 = ("【永】他のあなたの《魔女教》のキャラすべてに、次の能力を与える。"
       "『【自】［(1) 手札の《魔女教》のキャラを1枚控え室に置く］ このカードがフロントアタックされた時、"
       "あなたはコストを払ってよい。そうしたら、そのターン中、このカードは【リバース】しない。』")
abs44, unk44 = parse_jp_abilities(t44)
print("== 44 ==")
assert not unk44, unk44
assert abs44[0].trigger == "GiveAll"
assert [x.replace("PerTarget ", "") for x in abs44[0].body[0].args if x != "OptionalPay"] == ["HasTrait 魔女教"]
ge44 = abs44[0].body[0].children[0].children[0]
ga44 = ge44.children[0]
assert ga44.op == "GainAbility" and [x.replace("PerTarget ", "") for x in ga44.args if x != "OptionalPay"] == ["OnFrontalAttacked"]
pc44 = ga44.children[0]
assert pc44.op == "PayCost" and [x.replace("PerTarget ", "") for x in pc44.args if x != "OptionalPay"] == ["1", "Discard", "1", "HasTrait 魔女教"]   # [P8d]
assert any(getattr(c, "op", None) == "GrantCantReverse" for c in pc44.children)
dump_ab(abs44[0])

# 45) CX入れ替え（手牌指定名 ↔ 休息室 choice CX）
t45 = ("【自】【CXコンボ】あなたのCXフェイズの始めに、あなたは自分の手札の「都市庁舎奪還作戦」と"
       "控え室のトリガーアイコンが[[choice.gif]]のCXを1枚ずつ選び、入れ替えてよい。")
abs45, unk45 = parse_jp_abilities(t45)
print("== 45 ==")
assert not unk45, unk45
assert abs45[0].trigger == "StartClimaxPhase"
sw45 = abs45[0].body[0]
# 単発可选（入れ替えてよい）→ 机制级 Question 守卫
assert sw45.op == "Question"
assert sw45.children[0].op == "HandWaitingRoomCXSwap"
assert [x.replace("PerTarget ", "") for x in sw45.children[0].args if x != "OptionalPay"] == ["NameEquals 都市庁舎奪還作戦", "TriggerIcon choice"]
dump_ab(abs45[0])

# 46) 次の行動：卡组 choice CX ↔ 手牌 choice CX 入れ替え
t46 = ("【自】このカードが手札から舞台に置かれた時、あなたは次の行動を行ってよい。"
       "『あなたは自分の山札を見てトリガーアイコンが[[choice.gif]]のCXを1枚まで選んで公開し、"
       "自分の手札のトリガーアイコンが[[choice.gif]]のCXを1枚まで選んで公開し、"
       "それらのCXを入れ替え、その山札をシャッフルする。』")
abs46, unk46 = parse_jp_abilities(t46)
print("== 46 ==")
assert not unk46, unk46
assert abs46[0].body[0].op == "DeckHandCXSwap" and [x.replace("PerTarget ", "") for x in abs46[0].body[0].args if x != "OptionalPay"] == ["choice"]
dump_ab(abs46[0])

# 47) 相手手札ランダム公開→思い出→回合末返回
t47 = ("【自】［手札を1枚控え室に置く］ このカードが手札から舞台に置かれた時、あなたはコストを払ってよい。そうしたら、"
       "あなたは相手の手札をランダムに1枚選んで公開し、思い出にし、次の相手のターンの終わりに、相手はそのカードを手札に戻す。")
abs47, unk47 = parse_jp_abilities(t47)
print("== 47 ==")
assert not unk47, unk47
assert abs47[0].body[0].op == "PayCost"
assert abs47[0].body[0].children[0].op == "OpponentRandomHandToMemory"
dump_ab(abs47[0])

# 48) 相手思い出5枚以上 + 相手记忆全部→控え室 + 磨4
t48 = ("【自】［(2)］ このカードが手札から舞台に置かれた時、他のあなたの《魔女教》のキャラが2枚以上で、"
       "相手の思い出が5枚以上なら、あなたはコストを払ってよい。そうしたら、"
       "相手は自分の思い出置場のキャラすべてを、控え室に置き、自分の山札の上から4枚を、控え室に置く。")
abs48, unk48 = parse_jp_abilities(t48)
print("== 48 ==")
assert not unk48, unk48
cond48 = abs48[0].body[0]
assert cond48.op == "If" and [x.replace("PerTarget ", "") for x in cond48.args if x != "OptionalPay"] == ["OtherCharsWithTrait 2 OrMore HasTrait 魔女教"]
inner48 = cond48.children[0]
assert inner48.op == "If" and [x.replace("PerTarget ", "") for x in inner48.args if x != "OptionalPay"] == ["Compare OpponentCardsInMemory 5 OrMore"]
# 现在动作被包在 PayCost ['2'] 下（费用 (2) 解析为独立层）
pc48 = inner48.children[0]
assert pc48.op == "PayCost" and [x.replace("PerTarget ", "") for x in pc48.args if x != "OptionalPay"] == ["2"]   # [P8d]
assert [st.op for st in pc48.children] == ["OpponentMemoryToWaitingRoom", "MillOpponent"]
dump_ab(abs48[0])

# 49) 集中 + 磨入指定名条件（オンステージ！ラム）
t49 = ("【起】集中 ［(1) このカードを【レスト】する］ あなたは自分の山札の上から4枚をめくり、控え室に置く。"
       "それらのカードのCX1枚につき、あなたは自分の控え室のキャラを1枚まで選び、手札に戻す。"
       "この効果で控え室に置かれたカードに「オンステージ！ラム」があるなら、あなたは自分の控え室の"
       "「オンステージ！ラム」を1枚まで選び、ストック置場の下に置く。")
abs49, unk49 = parse_jp_abilities(t49)
print("== 49 ==")
assert not unk49, unk49
assert [(s.op, s.args) for s in abs49[0].cost] == [("PayStock", ["1"]), ("RestSelf", [])]
pc49 = abs49[0].body[1]
assert pc49.op == "PerClimax"
if49 = pc49.children[2]
assert if49.op == "If" and [x.replace("PerTarget ", "") for x in if49.args if x != "OptionalPay"] == ["MilledHasName オンステージ！ラム"]
assert if49.children[0].op == "WaitingRoomToStockBottom"
assert [x.replace("PerTarget ", "") for x in if49.children[0].args if x != "OptionalPay"] == ["NameEquals オンステージ！ラム"]
dump_ab(abs49[0])

# 50) コスト击倒移除对面
t50 = ("【自】このカードが【リバース】した時、このカードのバトル相手のコストが0以下なら、あなたはそのキャラをストック置場に置いてよい。"
       "そうしたら、あなたは相手のストックの下から1枚を、控え室に置く。")
abs50, unk50 = parse_jp_abilities(t50)
print("== 50 ==")
assert not unk50, unk50
assert abs50[0].body[0].op == "TargetBattleOpponent"
it50 = abs50[0].body[1]
assert it50.op == "IfTarget" and [x.replace("PerTarget ", "") for x in it50.args if x != "OptionalPay"] == ["ThatCardsCost 0 OrLess"]
# 守卫：置いてよい 可选 → Question 包 送库存+对方库存底弃（选否则都不执行）
q50 = it50.children[0]
assert q50.op == "Question"
assert [st.op for st in q50.children] == ["MoveCard", "OpponentStockBottomToWaitingRoom"]
dump_ab(abs50[0])

# 51) 双触发（置かれた時かアタックした時）
t51 = ("【自】このカードが手札から舞台に置かれた時かアタックした時、あなたは自分の、《魔法》か《武器》か《商人》のキャラを1枚選び、"
       "そのターン中、パワーを＋1500。")
abs51, unk51 = parse_jp_abilities(t51)
print("== 51 ==")
assert not unk51, unk51
assert abs51[0].trigger == "OnPlay|OnAttack", abs51[0].trigger
assert [st.op for st in abs51[0].body] == ["TargetCharacters", "NarrowTargets",
                                          "ChooseCharacterFromTargets", "GainPower"]
dump_ab(abs51[0])

# 52) アンコール獲得
t52 = ("【永】他のあなたのキャラが3枚以上なら、このカードのパワーを＋2500し、このカードは『【自】アンコール ［(2)］』を得る。")
abs52, unk52 = parse_jp_abilities(t52)
print("== 52 ==")
assert not unk52, unk52
ge52 = abs52[0].body[0].children[1]
assert ge52.op == "GainEffect"
ga52 = ge52.children[0]
assert ga52.op == "GainAbility" and [x.replace("PerTarget ", "") for x in ga52.args if x != "OptionalPay"] == ["Encore 2"]
dump_ab(abs52[0])

# 53) 第1ターンの始め（先手第一回合，休息室卡回手牌）
t53 = "【自】控え室にこのカードがあるなら、あなたの第1ターンの始めに、あなたはこのカードを手札に戻してよい。"
abs53, unk53 = parse_jp_abilities(t53)
print("== 53 ==")
assert not unk53, unk53
assert abs53[0].trigger == "OnFirstTurnStart", abs53[0].trigger
assert abs53[0].body[0].op == "If" and [x.replace("PerTarget ", "") for x in abs53[0].body[0].args if x != "OptionalPay"] == ["InLocation waitingroom"]
dump_ab(abs53[0])

# 54) 加速（前置费用 + バトル相手反转回收）
t54 = ("【自】加速 ［あなたの控え室の、《魔法》か《武器》か《商人》のキャラを1枚クロック置場の下に置く］ "
       "このカードのバトル相手が【リバース】した時、あなたはコストを払ってよい。そうしたら、"
       "あなたは自分の控え室の、《魔法》か《武器》か《商人》のキャラを1枚選び、手札に戻す。")
abs54, unk54 = parse_jp_abilities(t54)
print("== 54 ==")
assert not unk54, unk54
assert abs54[0].body[0].op == "PayCost"
assert [x.replace("PerTarget ", "") for x in abs54[0].body[0].args if x != "OptionalPay"] == ["SendFromWaitingRoomToBottom", "1", "Clock", "HasTrait 魔法|武器|商人"]
dump_ab(abs54[0])

print("JP EFFECT OK")
