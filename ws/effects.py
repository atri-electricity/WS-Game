# -*- coding: utf-8 -*-
"""Effect interpreter for WS card abilities (CyberWS command subset)."""
from __future__ import annotations
import re
import unicodedata          # [JP248] 卡名比较的全半角归一（`_name_key`）
import random
from typing import List, Optional

from .card import Card, Ability, Step, TYPE_CHARACTER, TRIGGER_MAP
from .game import (_MarkerList, Game, PlayerState, CardInstance, ALL_STAGE, CENTER_STAGE, BACK_STAGE,
                  BACKSTAGE_FRONT, FACING, effective_card_level)

UNSUPPORTED = {}
UNKNOWN_COND = {}   # 未知条件计数（`_eval` 落空时 +1；`_audit_cond_runtime.py` 用它做动态审计）

# 数据大小写变体 -> 标准命令名（CyberWS 数据不一致）
_OP_ALIASES = {
    "Paycost": "PayCost", "Movecard": "MoveCard", "DisCard": "Discard",
    "AiChoice": "AIChoice", "SetXvalue": "SetXValue", "Targetself": "TargetSelf",
    "Gainpower": "GainPower", "BrainStorm": "Brainstorm", "else": "Else",
    "PutTheRestInToTheWaitingRoom": "PutTheRestIntoTheWaitingRoom",
    "AddtoXValue": "AddToXValue", "Targetlocation": "TargetLocation",
    "Movecards": "MoveCards", "ChoosecharacterFromTargets": "ChooseCharacterFromTargets",
    "MarkerTargetsUnderSavedTargets_FaceUp": "MarkerTargetsUnderSavedTarget_FaceUp",
    "GAinPower": "GainPower", "Gainlevel": "GainLevel", "setXValue": "SetXValue",
    "DIsCard": "Discard", "MoveCardtoBottom": "MoveCardToBottom", "ELse": "Else",
    "targetself": "TargetSelf", "view": "View", "SearchWaitingroom": "SearchWaitingRoom",
    "GainTriggericon": "GainTriggerIcon", "PutTheRestIntoWaitingRoom": "PutTheRestIntoTheWaitingRoom",
    "Restself": "RestSelf", "MoveToOpenPositionWithoutOpponent": "MoveToOpenPosition",
    # 批 LANG-2：精确核对（全量 50360 张，`_normalize_op(name) not in KNOWN`）后仅剩的可修项——
    #   `if`×31 最要紧：小写 if 不匹配 `op == "If"` ⇒ 整段条件分支被跳过（效果不执行）。
    "if": "If", "Sendself": "SendSelf",
}


def _normalize_op(op: str) -> str:
    return _OP_ALIASES.get(op, op)


# 批 LANG-1：条件头的拼写变体（中文/CyberWS 数据不一致）→ 标准名。
#   此前 `_eval` 无任何归一化 ⇒ 这些条件落到函数末尾兜底 `return False`（恒假）。
_COND_ALIASES = {
    "Myturn": "MyTurn", "isEvent": "IsEvent", "Stagecontains": "StageContains",
    "other": "Other", "Answer0": "Answer",
    # 批 LANG-3：中文卡池里的拼写变体与等价名
    "NameContanis": "NameContains", "Campare": "Compare", "NameEuqals": "NameEquals",
    "StageContans": "StageContains", "OpponentsTurn": "Not MyTurn",
    # 批 LANG-12：截断/少见变体
    "Answe": "Answer", "Myturn2": "MyTurn",
}


# 批 LANG-3：需要**重排参数**的方言条件（正则 → 引擎写法）。
#   仅作用于方言名开头的整段，不会误伤日文产物（日文不用这些名字）。
_COND_REWRITE = [
    # 引擎的 StageContains / LocationContains 本身就是「>= N」
    (re.compile(r"^StageContainsOrMore\s+(\d+)\s+(.+)$"), r"StageContains \1 \2"),
    (re.compile(r"^LocationContainsOrMore\s+(\w+)\s+(\d+)\s+(.+)$"),
     r"LocationContains \1 \2 \3"),
    # 「<= N」在引擎侧用 MyCharsWithTrait 的 OrLess 形态
    (re.compile(r"^StageContainsOrLess\s+(\d+)\s+(.+)$"),
     r"MyCharsWithTrait \1 OrLess \2"),
    (re.compile(r"^ColorIs\s+(\w+)$"), r"IsColor \1"),
    (re.compile(r"^NameIncludes\s+([^|]+)$"), r"NameContains \1"),
    (re.compile(r"^AllYourCharactersHaveTrait\s+(.+)$"),
     r"AllMyCharsHaveTrait HasTrait \1"),
]


def _char_has_ability(ci, desc: str) -> bool:
    """批 LANG-9：`With <能力描述>` 的判定 —— 角色（含授予的能力）是否拥有该能力。

    只认能**可靠对应**到引擎既有表示的形态（trigger / kind / tags）；无法对应时返回 False，
    不猜测（参数是中文/日文/英文关键词混用的描述文本）。
    """
    if ci is None or not desc:
        return False
    d = desc.upper()
    ab_list = list(getattr(getattr(ci, "card", None), "abilities", None) or [])
    ab_list += list(getattr(ci, "extra_abilities", None) or [])

    def _trig(a):
        return str(getattr(a, "trigger", "") or "")

    def _kind(a):
        return str(getattr(a, "kind", "") or "")

    def _tags(a):
        return [str(x) for x in (getattr(a, "tags", None) or [])]

    if "再演" in desc or "ENCORE" in d:
        if any(_trig(a).startswith("Encore") or "Encore" in _kind(a) for a in ab_list):
            return True
    if "变身" in desc or "CHANGE" in d:
        if any(any("Change" in t for t in _tags(a)) or "Change" in _kind(a) for a in ab_list):
            return True
    if "BOND" in d or "絆" in desc:
        if any(any(t.startswith("Bond") for t in _tags(a)) for a in ab_list):
            return True
    if "EXPERIENCE" in d or "經驗" in desc or "经验" in desc:
        if any(any("Experience" in t for t in _tags(a)) for a in ab_list):
            return True
    if "ASSIST" in d or "助太刀" in desc:
        if any(_kind(a) == "backup" or any("Assist" in t for t in _tags(a)) for a in ab_list):
            return True
    if "ALARM" in d or "警铃" in desc or "アラーム" in desc:
        if any("Alarm" in _kind(a) or "Alarm" in _trig(a) for a in ab_list):
            return True
    if "SHIFT" in d:
        if any("Shift" in _kind(a) or "Shift" in _trig(a)
               or any("Shift" in t for t in _tags(a)) for a in ab_list):
            return True
    return False


def _normalize_cond(cond: str) -> str:
    """中文卡池条件 → 引擎条件：先归一化分隔符与首词，再按需重排参数。

    复合条件按 `&&` / `||` 分段逐段处理（中文产物还用过 `&&&`）。
    """
    # 批 LANG-12：NameIncludes A | B | C（多名字）⇒ NameContains A || NameContains B ...
    _mi = re.match(r"^NameIncludes\s+(.+)$", cond)
    if _mi and "|" in _mi.group(1):
        _ns = [x.strip() for x in _mi.group(1).split("|") if x.strip()]
        if _ns:
            return " || ".join("NameContains " + x for x in _ns)
    # 批 LANG-11：被空格拆开的多词条件名 + 常见拼写变体
    c = (cond.replace("Location Contains", "LocationContains")
         .replace("Has Trait", "HasTrait")
         .replace("ThatCard ", "")
         .replace("HasTempLabal", "HasTempLabel")
         .replace("StageContians", "StageContains")
         .replace("StageContain ", "StageContains ")
         .replace("Commpare", "Compare")
         .replace("CardNamePlayedThisTurn ", "PlayedThisTurnName "))
    # 批 LANG-12b：`OrHigher` 只在**独立词**位置替换为 `OrMore`——
    #   原先的 str.replace 是子串替换，会把 `LevelOrHigher` 也改成 `LevelOrMore`
    #   （引擎无该条件 ⇒ 恒假 ⇒ 应援等级筛选失效，test_assist.py 抓到）。
    c = re.sub(r"(?<![A-Za-z])OrHigher\b", "OrMore", c)
    c = c.replace("&&&", "&&").replace("|||", "||")
    parts = re.split(r"(\s+&&\s+|\s+\|\|\s+)", c)
    out = []
    for seg in parts:
        if not seg or seg.strip() in ("&&", "||"):
            out.append(seg)
            continue
        s = seg.strip()
        # 批 LANG-13：`True //注释`（解析器把注释带进条件）⇒ 只取 True
        if s.startswith("True") and ("//" in s or s == "True"):
            s = "True"
        head, sep, rest = s.partition(" ")
        canon = _COND_ALIASES.get(head)
        if canon:
            s = canon + sep + rest
        else:
            for rx, rep in _COND_REWRITE:
                if rx.match(s):
                    s = rx.sub(rep, s)
                    break
        out.append((" " if seg[:1] == " " else "") + s + (" " if seg[-1:] == " " else ""))
    return "".join(out)


class _EffectHalt(Exception):
    """效果链显式中断：由 EffectContext.interrupt 抛出，execute 顶层捕获并停止整条链。"""


class EffectContext:
    def __init__(self, game: Game, player: PlayerState, source: Optional[CardInstance], controller):
        self.game = game
        self.player = player
        self.source = source
        self.controller = controller
        self.targets: List[CardInstance] = []
        self.peeked: List[CardInstance] = []     # peeked deck cards (references)
        # [R342] 检视集**范围**：`RevealUpTo`/`RevealExactly` 建立的「上からN枚」集合。
        #   `SearchDeckForTargets` 数字形靠它把检索范围收紧到这 N 张。
        #   None = 本效果没建立过范围；[] = 建立过但一张都没翻开（⇒ 无可选）。
        self.peek_scope: Optional[List[CardInstance]] = None
        self.x_value = 0
        self.saved_targets: List[CardInstance] = []
        self.brainstormed_climax = 0
        self.brainstormed_cards: List[CardInstance] = []   # cards revealed by Brainstorm
        self.triggered_climax: Optional[CardInstance] = None
        self.damage_cancel_pending = False
        self.extra_target = None     # 'that card' for IfTarget chains
        self.used_ability_ids = set()
        self.cont_mode = False       # continuous-ability application mode
        self.total_level = 0         # last Mill total level
        self.milled_cards: List[CardInstance] = []   # cards milled by Mill (for TotalSoulTriggers)
        self.eval_that = None        # current candidate card while evaluating a condition
        self.saved_slot = None       # RememberSlot: remembered stage position
        self.any_targets_moved = False   # MoveCard/MoveCardToBottom moved a target
        self.choice_canceled = False     # MultipleChoiceQuestion declined (取消)
        self.chosen_trait = ""           # ChooseTraitFromTarget 选中的特征
        self._targets_stack = []         # PushTargets/PopTargets
        self._x_stack = []               # PushX/PopX
        self.loop_stop = False           # StopLoop: 中断当前 Repeat
        self.chosen_number = 0           # ChooseNumber 结果
        self.cost_option_choice = 0      # CostOptions 选择
        self.trigger = ""                # 当前触发词（如 OnAttack），供弹窗标题显示来源
        self._halt_reason = None         # 效果中断原因（None=完整执行到结尾）
        self._halt_step = ""             # 中断时正在执行的步骤 op 名

    def interrupt(self, reason: str):
        """显式中断效果：记录原因并停止整条效果链（不抛给对局层）。"""
        if not self._halt_reason:
            self._halt_reason = str(reason)
        raise _EffectHalt()


# 搜索后允许保留全量 targets 的操作（由玩家/后续 choose 决定选择）
# [PROMPT-1] 选卡类 op：进入前会由 execute() 生成「要做什么」提示
_SUPPRESS_REVEAL_STOP_OPS = ("Exchange", "MoveCard", "MoveCardToBottom",
                              "MoveToHandOrStock", "ChooseCardsFromTargets",
                              "ChooseCharacterFromTargets", "MultipleChoiceQuestion",
                              "Question", "RevealUpTo")


_PROMPT_HINT_OPS = ("ChooseCharacterFromTargets", "ChooseCharacterFromTargets_Optional",
                    "ChooseCharacter", "ChooseCardsFromTargets", "ChooseCards",
                    "ChooseCardFromTargets_Optional")


def _describe_following_steps(steps) -> str:
    """[PROMPT-1] 把紧跟选卡之后的步骤翻成中文（弹窗提示用）。"""
    out = []
    for st in list(steps)[:5]:
        op = _normalize_op(getattr(st, "op", ""))
        a = list(getattr(st, "args", None) or [])
        if op in ("GainPower", "LosePower") and a:
            out.append("力量%s%s" % ("+" if op == "GainPower" else "-", a[0]))
        elif op == "GainSoul" and a:
            out.append("魂+%s" % a[0])
        elif op == "GainLevel" and a:
            out.append("等级+%s" % a[0])
        elif op == "GainEffect":
            out.append("并赋予其能力")
        elif op == "MoveCard" and a:
            out.append("放入%s" % a[0])
        elif op == "MoveCardToBottom" and a:
            out.append("放置入%s底部" % a[0])
        elif op in ("TargetLocation", "NarrowTargets", "Message", "If", "IfTarget",
                    "RevealTargets", "SaveTargets", "NarrowTargetsToChosen"):
            continue
        else:
            break
    return "；".join(out)


def _prompt_with_hint(ctx, base: str, fallback: str) -> str:
    """[PROMPT-1] 提示＝卡面说明（若有）＋「要做什么」（由后续步骤推断）。"""
    hint = getattr(ctx, "_prompt_hint", None)
    base = (base or "").strip()
    if hint:
        return ("%s：%s" % (base, hint)) if base else ("%s：%s" % (fallback, hint))
    return base or fallback


_SEARCH_KEEP_OPS = ("ChooseCardsFromTargets", "ChooseCards",
                    "ChooseCharacterFromTargets", "ChooseCharacter",
                    # [AK12-1] MoveCardToBottom 同样是「消费搜索上限 + 让玩家挑选」的
                    # 操作。不在本表时，execute() 会在进入它之前把 _search_max 清空、
                    # 并把 targets 截断到上限 ⇒ LANG-15 的人类弹窗永远不触发，AK-12 的
                    # 「至多1张《人形》入库存区下方」会直接取走第一张（用户报的现象）。
                    "MoveCardToBottom",
                    # [NIK-100] MoveTargetsToMarkerFaceDown 同样是「消费搜索上限 + 让玩家
                    # 挑选」的操作：不在本表时 execute() 会在进入它之前把 _search_max
                    # 清空 ⇒ 弹窗上限丢失（实机 DCT/S86-076 出场时选卡窗变成 1/全部张）。
                    "MoveTargetsToMarkerFaceDown")


def _pay_fail(ctx: EffectContext, st, depth: int):
    """[P4b] PayCost 未支付/被拒时的**统一出口**：置 cost_paid=False，并执行挂在本步骤下的
    `Else` 子步（『そうしないなら、このカードを控え室に置く』类惩罚分支）。
    无 Else 时与旧行为逐字一致（仅赋值 + 返回）。"""
    ctx.cost_paid = False
    for _ch in (getattr(st, "children", None) or []):
        if getattr(_ch, "op", "") == "Else":
            execute(ctx, _ch.children, depth + 1)


def execute(ctx: EffectContext, steps: List[Step], depth: int = 0):
    if depth > 30:
        return
    # [NIK-73] 已被「UntilEndOf* 限时分组的兄弟步骤」会登记在此，循环里跳过
    _skip_ids = set()
    for _pi, st in enumerate(steps):
        if id(st) in _skip_ids:
            continue
        if ctx.game.game_over():
            return
        # 搜索数量限制：上一步 SearchLocationForTargets 设置了 nmax（如
        # "卡组找至多 1 张风高潮"）。若当前操作不是"选择类"，自动把
        # targets 截断到 nmax——否则维克托等"搜索→交换"效果会把搜到的
        # 全部卡（4 张高潮）都交换，而不是至多 1 张。
        op = _normalize_op(getattr(st, "op", ""))    # 批 LANG-1
        # [NIK-73]「UntilEndOf*」在**中英池是扁平序列**（空标记 + 兄弟 GainEffect，
        #   见 GFL/SZ11-016 的产物）⇒ 把其后的兄弟步骤整体当作限时内容：
        #   立即执行 + 登记到期撤销。jp 池的容器形态（children 非空）照旧。
        if op in ("UntilEndOfOpponentsTurn", "UntilEndOfMyTurn") \
                and not (getattr(st, "children", None) or []):
            _when = ("EndOfOpponentsTurn" if op == "UntilEndOfOpponentsTurn"
                     else "EndOfMyTurn")
            _grp = []
            for _x in steps[_pi + 1:]:
                if _normalize_op(getattr(_x, "op", "")) in ("UntilEndOfOpponentsTurn",
                                                            "UntilEndOfMyTurn"):
                    break
                _grp.append(_x)
            if _grp:
                for _x in _grp:
                    _skip_ids.add(id(_x))
                _apply_until_end_of(ctx, _when, Step(op, [], children=_grp))
                continue
        # [PROMPT-1] 选卡前生成「要做什么」，供弹窗提示（例：力量+500；并赋予其能力）
        if op in _PROMPT_HINT_OPS:
            try:
                ctx._prompt_hint = _describe_following_steps(steps[_pi + 1:]) or None
            except Exception:
                ctx._prompt_hint = None
        # [REV-1] 展示后紧跟 Exchange 时抑制展示窗：这些卡会由 Exchange 的窗口
        # 一并展示/选择，再弹非阻塞展示窗只会被随后的决策窗顶掉（SZ11-012）。
        if op in ("Reveal", "RevealTargets"):
            _sup = False
            for _x in steps[_pi + 1:]:
                _xo = _normalize_op(getattr(_x, "op", ""))
                if _xo == "Exchange":
                    _sup = True
                    break
                if _xo in _SUPPRESS_REVEAL_STOP_OPS:
                    break
            ctx._suppress_reveal = _sup
        if getattr(ctx, "_search_max", None) is not None and op not in _SEARCH_KEEP_OPS:
            m = ctx._search_max
            ctx._search_limit = m   # 保留上限给 MoveCard 等消费操作弹窗选择
            ctx._search_max = None
            if m is not None and len(ctx.targets) > m:
                ctx.targets = ctx.targets[:m]
        # 効果実行者を記録（退場原因判定用：相手の効果による退場か）——
        # 各 Step の直前に設定（ネスト再帰の内側が上書きし、戻れば外側の次 Step で再設定）
        try:
            if ctx.player is not None:
                ctx.game._effect_actor = ctx.player
        except Exception:
            pass
        try:
            _execute_step(ctx, st, depth)
        except _EffectHalt:
            if depth > 0:
                raise
            break
        except Exception as _e:
            # 效果内部异常 → 记中断原因（含抛出位置）并停止整条链；
            # 子层（depth>0）继续向上抛，由最外层统一收口
            _tb2 = getattr(_e, "__traceback__", None)
            while _tb2 is not None and _tb2.tb_next is not None:
                _tb2 = _tb2.tb_next
            _at = "?"
            if _tb2 is not None:
                _fn = _tb2.tb_frame.f_code.co_filename
                _at = "%s:%d" % (_fn.split("\\")[-1].split("/")[-1], _tb2.tb_lineno)
            if not getattr(ctx, "_halt_reason", None):
                ctx._halt_reason = "执行异常 %s: %s（%s，步骤 %s）" % (
                    type(_e).__name__, _e, _at, getattr(st, "op", "?"))
            if depth > 0:
                raise
            break
        # パワー0以下ルール退場の検査（退場時の再演/退場時効果はイベントキューで
        # 通常の flush タイミングに処理される——即時 flush はしない）
        try:
            _retire_zero_power_chars(ctx.game)
        except Exception:
            pass
    if depth == 0:
        # 整条效果执行完毕：多段伤害全部结算后统一广播 OnDamageTaken
        # （受伤害效果不与多段伤害交错执行——回合玩家效果优先）
        try:
            ctx.game.flush_damage_taken()
        except Exception:
            pass


def _append_extra_unique(holder, st):
    """附加标记/能力到 extra_abilities（去重）：refresh_continuous 每次回合
    多次应用 cont 能力，不查重会导致标记（GainSpecialEffect/CantReverse/
    BlockEncore 等）累积多份。"""
    if holder is None:
        return
    dup = any(getattr(e, "op", None) == st.op
              and getattr(e, "args", None) == st.args
              for e in holder.extra_abilities)
    if not dup:
        holder.extra_abilities.append(st)


def _cx_combo_damage_boost(ctx: EffectContext, dmg: int) -> int:
    """CXコンボ 效果伤害修正（GIM/W124-077 記憶宣言）：己方场上有带
    GainSpecialEffect['CxDamageBoost:<名>'] 的卡（能力授予方）时，效果来源卡
    （ctx.source）卡名匹配 <名> 则伤害 += 该卡 _declared_boost（AskDeclaredNumber 所宣言数）。
    近似：不区分「CXコンボ 效果」与普通效果 Burn，也不做「他の」排除。"""
    if ctx.source is None or dmg <= 0:
        return dmg
    # 固定加伤：源卡自身持有 CxComboDamagePlus:N（KMS/W133-004「6枚以上なら、
    # このカードのCXコンボの効果で与えるダメージを+N」）——只作用于该卡自身造成的伤害
    for _st in getattr(ctx.source, "extra_abilities", None) or []:
        if getattr(_st, "op", "") != "GainSpecialEffect":
            continue
        for _a in getattr(_st, "args", None) or []:
            if isinstance(_a, str) and _a.startswith("CxComboDamagePlus:"):
                try:
                    dmg += int(_a.split(":", 1)[1])
                except ValueError:
                    pass
    p = ctx.player
    src_name = (ctx.source.card.name or "").replace(" ", "")
    if not src_name:
        return dmg
    try:
        for ci in p.all_stage_chars():
            for st in getattr(ci, "extra_abilities", None) or []:
                if getattr(st, "op", "") != "GainSpecialEffect":
                    continue
                for a in getattr(st, "args", None) or []:
                    if not isinstance(a, str) or not a.startswith("CxDamageBoost:"):
                        continue
                    want = a[len("CxDamageBoost:"):].replace(" ", "")
                    if want == src_name:
                        boost = int(getattr(ci, "_declared_boost", 0) or 0)
                        if boost > 0:
                            g = ctx.game
                            g.log(f"    [修正] {ci.card.name} 的宣言使伤害 +{boost}")
                            return dmg + boost
    except Exception:
        pass
    return dmg





def _nm(s):
    """批 NM-2：卡名归一化（忽略所有空白）。

    解析器产出的条件名已去掉卡文空格，而卡面 `name` 可能带空格
    （如「公安対魔特異4課 早川アキ」）⇒ 卡名比较必须归一化，否则**漏匹配**。
    """
    return re.sub(r"\s+", "", s or "")


# 卡名引号归一：卡文引用卡名写作直引号（`"夢見る人" ありや`），卡池 `name` 用弯引号
# （`“夢見る人” ありや`）⇒ 名字比较必须同键，否则这类换位/回收会整体漏匹配。
_QUOTE_NORM = str.maketrans({"“": '"', "”": '"', "＂": '"', "‘": "'", "’": "'", "＇": "'"})


def _name_key(s) -> str:
    """卡名键：去空白 + 引号归一 + **全半角归一**（供 NameEquals/NameContains/ClimaxInZone 等比较）。

    [JP248] 为什么要 NFKC：解析侧的文本预处理（`jp_effect._normalize`）会把全角「－」等转成半角，
    由它生成的条件串（如 `ClimaxInZone -TheLIVEエーデル-鳳ミチル`）若按**原文**比较，就永远匹配不上
    卡池里名字含全角「－」的卡 ⇒ 条件恒假（RSL/SE38-P02 实测：原文名 True、半角化名 False）。
    两侧同时归一后口径一致；官方对卡名本就不区分全半角/空白。
    """
    t = re.sub(r"\s+", "", s or "").translate(_QUOTE_NORM)
    try:
        return unicodedata.normalize("NFKC", t)
    except Exception:                                                        # noqa: BLE001
        return t


# [NIK-98] 费用段里的**控制标记**不是筛选条件：`Any`（任意手牌）/`OptionalPay`（可选支付）。
#   若混进 cond，`_eval("Any OptionalPay")` 恒假 ⇒ 手牌池判 0 ⇒ 误报"费用不足"
#   （DCT/S86-077 实机日志：「→ 未发动（费用不足）」，而手牌明明够弃）。
_COST_CTRL_TOKENS = frozenset({"Any", "OptionalPay", "Optional", "Compulsory"})


def _cost_filters(tokens) -> List[str]:
    """费用段的筛选 token：剔除控制标记（Any / OptionalPay 等）。"""
    return [t for t in tokens if t not in _COST_CTRL_TOKENS]


def _cost_self_filters(rest) -> str:
    """[JP348] `SendSelf <目的地> <筛选…>` 的筛选部分（`rest[0]` 是目的地，之后才是筛选）。

    原文「【スタンド】しているこのカードを…に置く」的费用 ⇒ 解析侧编成
    `SendSelf ['<zone>', 'CardPosition stand']`（与 [R342] 的 `Rest 1 CardPosition stand`
    同源口径：竖置限定写成筛选）。返回值在**源卡自身**上求值（`CardPosition` 判据见
    本文件 `_eval` 的 `CardPosition ` 分支）。取不到就是空串 ⇒ 无条件（通用形态不受影响）。
    """
    try:
        return " ".join(_cost_filters([str(t) for t in list(rest)[1:]]))
    except Exception:
        return ""

def _ensure_deck(p, n: int) -> int:
    """[JP351] 把牌库补到至少 n 张（**用户规则：任何情况牌库不足都刷新**）。

    与 `_DeckList.pop` 的「取到归零即刷新」同口径：都走 `game.do_refresh`
    （控室洗回牌库 + 罚血 1 张进时计），并以 `_deck_refreshing` 防重入。
    控室也空时确实无卡可补 ⇒ 返回实际张数，调用方按实际处理。
    """
    try:
        n = int(n)
    except Exception:
        return len(getattr(p, "deck", []) or [])
    if n <= 0:
        return len(getattr(p, "deck", []) or [])
    g = getattr(p, "game", None)
    if g is None:
        return len(getattr(p, "deck", []) or [])
    tries = 0
    while len(p.deck) < n and p.waiting_room and tries < 8:
        if getattr(p, "_deck_refreshing", False):
            break
        try:
            p._deck_refreshing = True
            g.do_refresh(p)
        except Exception:
            break
        finally:
            p._deck_refreshing = False
        tries += 1
    return len(p.deck)


# [JP353] 「牌库类 zone」判定：这些 zone 建池前要先 `_ensure_deck`（用户规则：任何情况
#   牌库不足都刷新）。`Revealed`/`Hand`/`WaitingRoom`/`Memory` 等**不在列**（它们不是牌库）。
_DECK_ZONES = ("deck", "deckbottom", "bottomofdeck", "decktop", "topofdeck")
_OPP_DECK_ZONES = ("opponentdeck", "opponentdeckbottom", "bottomofopponentdeck",
                   "opponentdecktop", "topofopponentdeck")


def _ensure_zone_deck(p, zone, g) -> None:
    """[JP353] 建池前按 zone 补牌库：己方/对方牌库类 zone 不足则先刷新。"""
    z = str(zone or "").strip().lower()
    if z in _DECK_ZONES:
        _ensure_deck(p, 1)
    elif z in _OPP_DECK_ZONES:
        _ensure_deck(g.other(p), 1)


def _deck_top_cards(p, n: int) -> List[Any]:
    """[JP351] 取牌库顶 n 张（牌库不足**先刷新**再取）。

    返回**自牌库顶向下**的列表（长度可能 < n：控室也空时无卡可取）。
    **不移动卡** —— 调用方照旧自行 pop / 移除（与原先 `p.deck[-n:]` 语义一致）。
    """
    try:
        n = int(n)
    except Exception:
        return []
    if n <= 0:
        return []
    _ensure_deck(p, n)
    deck = getattr(p, "deck", None) or []
    return list(deck[-n:]) if deck else []


def _nms(seq):
    """批 NM-2：对名字序列逐项归一化，返回 set（供 `in` 比较）。"""
    if seq is None:
        return set()
    if isinstance(seq, str):
        return {_nm(seq)}
    try:
        return {_nm(x) for x in seq}
    except TypeError:
        return {_nm(seq)}


def cost_payable(ctx, tokens) -> bool:
    """批 CP-1：PayCost 的**只读**可支付性预检（保守：不确定时返回 True）。

    目的：代价明显付不出时**不要弹窗询问**（用户要求）。
    只做池子层面的判断，不消耗任何卡；遇到无法安全判定的代价类型立即返回 True，
    以免误杀（宁可多问一次，不可错判为不可支付）。
    """
    p = ctx.player
    toks = [str(x) for x in (tokens or [])]
    i = 0
    while i < len(toks):
        t = toks[i]
        if t.isdigit():
            if int(t) > 0 and len(p.stock) < int(t):
                return False                     # 库存不足
            i += 1
            continue
        if t == "Discard":
            n = int(toks[i + 1]) if i + 1 < len(toks) and toks[i + 1].isdigit() else 1
            cond = " ".join(_cost_filters(toks[i + 2:]))
            pool = [c for c in p.hand if not cond or _eval(ctx, cond, that=c)]
            if len(pool) < n:
                return False                     # 手牌池不足
            return True
        if t == "CXZoneNamedToWR":
            want = re.sub(r"\s+", "", toks[i + 1]) if i + 1 < len(toks) else ""
            if not any(re.sub(r"\s+", "", c.card.name or "") == want
                       for c in p.climax_area):
                return False                     # 高潮区没有该名的高潮
            i += 2
            continue
        if t == "SendClimax":
            if not p.climax_area:
                return False                     # 高潮区为空
            i += 2
            continue
        if t == "Clock":
            if not p.deck and not p.waiting_room:
                return False
            i += 1
            continue
        if t == "RestSelf":
            src = ctx.source
            if src is None or getattr(src, "zone", "") != "stage"                     or getattr(src, "state", "") != "stand":
                return False                     # 自身无法横置支付
            i += 1
            continue
        return True                              # 无法安全判定 ⇒ 保守放行
    return True


def _retire_zero_power_chars(game):
    """パワー0以下ルール退場：場のキャラでパワーが0以下のものは控え室へ
    （WS：パワーが0以下になったキャラクターは控え室に置かれる）。
    退場は game.move_to 経由——対局中 battle._on_stage_leaves(_queue_retire_events) が
    「再演（encore）機会」と「舞台から控え室に置かれた時」効果を処理キューに積む
    （flush は通常タイミング——即時 flush しない）。退場理由 game._retire_reason を
    設定し、_queue_retire_events の説明弹窗で使う。
    再演で場に戻ったキャラは 0 以下のままでも再退場させない（_zero_power_retired
    フラグ：パワーが 0 より大きくなったら解除）。"""
    if game is None or game.game_over():
        return
    # 批 RP-3：常驻值重算途中不做退场判定（此时 cont_power 尚未补回，会误退场）——
    # refresh_continuous 末尾在重算完成后会再调用本函数做正确判定。
    if getattr(game, "_in_refresh", False):
        return
    g = game
    for p in (g.players[0], g.players[1]):
        for ci in list(p.all_stage_chars()):
            try:
                if getattr(ci, "zone", "") != "stage":
                    continue
                if ci.power > 0:
                    if getattr(ci, "_zero_power_retired", False):
                        ci._zero_power_retired = False
                    continue
                # power <= 0
                if getattr(ci, "_zero_power_retired", False):
                    continue   # 再演で戻った後は再退場させない（パワーが回復するまで）
                ci._zero_power_retired = True
                g.log(f"    [退场] {ci.card.name} パワー{ci.power}（0以下）で控え室へ（再演可）")
                # バトル中退場の防御：相互 battle_opponent 参照を解除
                foe = getattr(ci, "battle_opponent", None)
                if foe is not None:
                    ci.battle_opponent = None
                    if getattr(foe, "battle_opponent", None) is ci:
                        foe.battle_opponent = None
                    if getattr(foe, "attacking", False):
                        foe.attacking = False
                # 退場理由を記録（説明弹窗用；_queue_retire_events が読んでクリア）
                g._retire_reason = "パワーが0以下になったため"
                g.move_to(ci, "waitingroom")
            except Exception:
                continue


def _maybe_lanner_replay(ctx, st, choice, depth):
    """OVL/S99-079 ラナー連動：自分の「“蒼の薔薇”イビルアイ」のCXコンボ（2択 MCQ）
    で効果を選んで実行した後、ターン中に実行権を獲得した「やさしさの顔 ラナー」が場に
    1体だけいる（他の…がいない）なら、選ばなかった効果も 1 つ実行する。"""
    try:
        g = ctx.game
        p = ctx.player
        src = ctx.source
        if g is None or p is None or src is None:
            return
        if re.sub(r"\s+", "", src.card.name or "") != "“蒼の薔薇”イビルアイ":
            return
        opts = st.children or []
        if len(opts) != 2 or any(getattr(o, "op", "") != "Option" for o in opts):
            return
        if not (0 <= choice < 2):
            return
        lanners = []
        for ci in p.all_stage_chars():
            if re.sub(r"\s+", "", ci.card.name or "") != "やさしさの顔ラナー":
                continue
            got = False
            stack = list(getattr(ci, "extra_abilities", None) or [])
            while stack:
                e = stack.pop()
                if getattr(e, "op", "") == "GainSpecialEffect":
                    if any(a == "LannerUnpickedReplay"
                           for a in (getattr(e, "args", None) or [])):
                        got = True
                        break
                stack.extend(getattr(e, "children", None) or [])
            if got:
                lanners.append(ci)
        if len(lanners) != 1:
            return
        ctrl = ctx.controller
        do_it = True
        if ctrl is not None and getattr(ctrl, "is_human", False):
            try:
                do_it = bool(ctrl.ask_yes_no(ctx, "ラナーの効果：選ばなかった効果も実行しますか？"))
            except Exception:
                do_it = False
        if do_it:
            execute(ctx, opts[1 - choice].children, depth + 1)
    except Exception:
        pass


def _log_cond_skip(ctx: EffectContext, cond: str, depth: int) -> None:
    """[NIK-62] 顶层条件块不满足：写一条日志。

    否则触发层会照常打印「→ 已执行」，而条件块内的动作全部被跳过，
    看起来像「效果执行了但没有任何记录」（CSM/S96-029 的高潮条件即典型）。
    只在顶层打印；嵌套条件不打印，避免刷屏。
    """
    if depth != 0:
        return
    try:
        g = getattr(ctx, "game", None)
        if g is not None:
            g.log("    → 条件不满足，跳过：%s" % (str(cond or "").strip()[:70]
                                                or "（空条件）"))
    except Exception:
        pass


def _int_arg(v, default: int = 0) -> int:
    """[R342b] arg 数值解析：容忍 `+500` / `＋500` / `-500` / `－500`。

    原写法 `str(v).isdigit()` / `str(v).lstrip("-").isdigit()` 把**带正号**的值
    判成非数字 ⇒ 加攻静默变 0（`int("+500")` 本身是合法的，坏的是前置判据）：
    全池 `PowerPerCount` 10 处、`PerOtherCharCond` 10 处（＋500/＋1500 族）。
    """
    s = str(v).replace("＋", "+").replace("－", "-").strip()
    try:
        return int(s)
    except (TypeError, ValueError):
        return default


def _execute_step(ctx: EffectContext, st: Step, depth: int):
    op = _normalize_op(st.op)
    args = st.args
    g = ctx.game
    p = ctx.player
    # [FIX-2] 防御性初始化：opp 在别处（TargetFacingChar / OpponentDeckTopToClock）
    # 会被直接读取，而全函数 90+ 处 opp 赋值都写在各自的 op 分支里，分支外读取会
    # UnboundLocalError。opp 恒为对手玩家，预置无副作用。
    opp = g.other(p)

    if op == "Else":
        return
    if op == "AssistTargetFilter":
        # 応援目标筛选声明（レベルN以上 等）：由 abilities._apply_cont 的 Assist
        # 分支消费并据此过滤固定目标，effects 侧无动作（IMC/W43-051 类）
        return

    # ---------------- control flow ----------------
    if op == "If":
        cond = " ".join(args)
        # merge multi-token cond (args joined); children[0]=then, children[1]=else
        if _eval(ctx, cond):
            execute(ctx, st.children, depth + 1)
        else:
            _log_cond_skip(ctx, cond, depth)
            for ch in st.children:
                if ch.op == "Else":
                    execute(ctx, ch.children, depth + 1)
                    break
        return
    if op == "IfTarget":
        cond = " ".join(args)
        that = ctx.targets[0] if ctx.targets else None
        if _eval(ctx, cond, that=that):
            execute(ctx, st.children, depth + 1)
        else:
            _log_cond_skip(ctx, cond, depth)
            for ch in st.children:
                if ch.op == "Else":
                    execute(ctx, ch.children, depth + 1)
                    break
        return
    if op == "IfHasTarget":
        # 有目标（选卡成功）才执行子块；否则走 Else
        if ctx.targets:
            execute(ctx, st.children, depth + 1)
        else:
            _log_cond_skip(ctx, "有可用目标", depth)
            for ch in st.children:
                if ch.op == "Else":
                    execute(ctx, ch.children, depth + 1)
                    break
        return
    if op == "IfThatCard":
        # evaluate against ctx.targets[0] (or extra_target)
        cond = " ".join(args)
        that = (ctx.targets[0] if ctx.targets else None) or ctx.extra_target
        if _eval(ctx, cond, that=that):
            execute(ctx, st.children, depth + 1)
        else:
            _log_cond_skip(ctx, cond, depth)
            for ch in st.children:
                if ch.op == "Else":
                    execute(ctx, ch.children, depth + 1)
                    break
        return
    if op == "IfOther":
        # 'other' = any of my stage characters other than the source, or, for
        # OnOtherAttacks-style effects, the attacking character (extra target)
        cond = " ".join(args)
        et = ctx.extra_target
        if et is not None and et is not ctx.source:
            ok = _eval(ctx, cond, that=et)
        else:
            others = [c for c in p.all_stage_chars() if c is not ctx.source]
            ok = any(_eval(ctx, cond, that=c) for c in others)
        if ok:
            execute(ctx, st.children, depth + 1)
        else:
            _log_cond_skip(ctx, cond, depth)
            for ch in st.children:
                if ch.op == "Else":
                    execute(ctx, ch.children, depth + 1)
                    break
        return
    if op == "Repeat":
        n = _num(ctx, args[0]) if args else 1
        ctx.loop_stop = False
        for _ in range(max(0, n)):
            if ctx.loop_stop:
                break
            execute(ctx, st.children, depth + 1)
        return
    if op == "RepeatActionUpTo":
        # あなたはN回まで、次の行動を行う『…』（GU/W88-P14S 等）：
        #   逐次询问「还要再执行一次吗」，最多 N 次（行动体＝children；`loop_stop` 可提前中断）。
        #   与 `Repeat`（固定次数、不询问）的区别：这里的次数由玩家每次决定。
        n = _num(ctx, args[0]) if args else 1
        ctx.loop_stop = False
        _done = 0
        while _done < max(0, n):
            if ctx.loop_stop:
                break
            _aq = getattr(ctx.controller, "ask_yes_no", None)
            _go = True
            if _aq is not None:
                try:
                    _go = bool(_aq(ctx, "再执行一次「次の行動」吗？（剩余 %d 次）"
                                   % max(0, n - _done)))
                except Exception:
                    _go = True
            if not _go:
                break
            execute(ctx, st.children, depth + 1)
            _done += 1
        return
    if op == "RepeatEveryN":
        # あなたの《X》のキャラN枚につき、次の行動を行う『…』（SE53-12）：
        # 次数 = 己方该特征角色数 // N（不足一组则 0）
        per_n = _num(ctx, args[0]) if args else 1
        trait = " ".join(args[1:]).strip()
        cnt = sum(1 for ci in p.all_stage_chars()
                  if not trait or any(t in (ci.traits or []) for t in trait.split("|") if t))
        ctx.loop_stop = False
        for _ in range(max(0, cnt // max(1, per_n))):
            if ctx.loop_stop:
                break
            execute(ctx, st.children, depth + 1)
        return
    if op == "RepeatEveryBackRowTrait":
        # 他のあなたの後列の、《X》(か《Y》)?のキャラN枚につき、次の行動を行う
        # （Sks/W62-023、Ssy/W123-050 等）：次数 = 己方**后排**中符合特征、
        # 且**非效果源自身**的角色数 // N。与 RepeatEveryN 的区别：后者统计全部舞台角色，
        # 不区分前后排也不排除自身，套用会多算。
        per_n = _num(ctx, args[0]) if args else 1
        trait = " ".join(args[1:]).strip()
        cnt = sum(1 for ci in p.back_chars()
                  if ci is not ctx.source
                  and (not trait or any(t in (ci.traits or [])
                                        for t in trait.split("|") if t)))
        ctx.loop_stop = False
        for _ in range(max(0, cnt // max(1, per_n))):
            if ctx.loop_stop:
                break
            execute(ctx, st.children, depth + 1)
        return
    if op == "RepeatCostUpToN":
        # コスト（このカードの下のマーカー1枚→控え室）を最大 N 回まで追加払い、払うたびに children 実行
        # （UMA/W106-108 等：『Ｘはこの能力のコストを払った回数に等しい』の反復）
        n = _num(ctx, args[0]) if args else 1
        done = 0
        while done < n:
            if ctx.source is None or not getattr(ctx.source, "markers", None):
                break
            ctrl = ctx.controller
            ok = True
            if ctrl is not None:
                aq = getattr(ctrl, "ask_yes_no", None)
                if aq is not None:
                    try:
                        ok = aq(ctx, f"支付费用（此卡标记1枚→休息室）？还可支付 {n - done} 次")
                    except Exception:
                        ok = True
            if not ok:
                break
            mk = list(getattr(ctx.source, "markers", None) or [])
            if not mk:
                break
            picked = _choose_cards(ctx, mk, 1, 1, prompt="选择要送入休息室的标记卡")
            if not picked:
                break
            for ci in picked:
                if ci in getattr(ctx.source, "markers", []):
                    ctx.source.markers.remove(ci)
                g._remove_from_zone(ci)
                ci.zone = "waitingroom"
                p.waiting_room.append(ci)
            done += 1
            execute(ctx, st.children, depth + 1)
        ctx.repeat_cost_paid = done
        return
    if op == "SetDamageCancelNeed":
        # [P4d] 『このダメージはCXをN枚めくらないとキャンセルされない』：
        #   把 N 记入 ctx，供后续 Burn/DamageRepeat 等效果伤害传给 deal_damage
        #   （取消判定改为"翻到第 N 张高潮才取消"）。
        ctx.damage_cancel_need = _num(ctx, args[0]) if args else 1
        return
    if op == "RepeatAbilityCostAnyNumber":
        # [P3f] 『あなたはコストを好きな回数払う』（Sks/W123-093/093S）：
        #   args = 能力费用 tokens（[n_stock?, <cost tokens...>]，由 jp 侧
        #   _fill_repeat_cost_args 依 Ability.cost 回填）。每轮先做段级**可支付性预检**
        #   （防"部分支付"：库存已扣而后续段失败——_probe_p3f_sem 实测到该症状），
        #   再付 (n) 费、逐段 _pay_cost_segment；全部成功才算支付一次并执行 children。
        #   支付次数 ＝ 追加次数 + 发动时的首次支付（ctx.cost_paid）→ ctx.repeat_cost_paid，
        #   并按 SetXValue 记录的表达式重算 ctx.x_value（『Ｘは…払った回数＋N』）。
        def _seg_ok(tks):
            """段级预检：镜像 _pay_cost_segment 的可支付判定（覆盖常见类型；
            未覆盖类型返回 True——宁多勿少，失败仍由 _pay_cost_segment 拒绝）。"""
            if not tks:
                return True
            o0 = _normalize_op(tks[0])
            r0 = list(tks[1:])
            if o0 == "Discard":
                n0 = int(r0[0]) if r0 and r0[0].isdigit() else 1
                c0 = " ".join(r0[1:])
                if c0 == "IsSource" and ctx.source is not None:
                    return any(c is ctx.source for c in p.hand)
                return len([c for c in p.hand if not c0 or _eval(ctx, c0, that=c)]) >= n0
            if o0 == "RemoveMarkers":
                if len(r0) > 1 and r0[-1].isdigit():
                    nm0 = " ".join(r0[:-1])
                    n0 = int(r0[-1])
                else:
                    nm0 = r0[0] if r0 else ""
                    n0 = int(r0[1]) if len(r0) > 1 and r0[1].isdigit() else 1
                if nm0 == "__self__":
                    hs = [ctx.source] if ctx.source is not None else []
                else:
                    hs = [ci for ci in p.all_stage_chars() if _nm(ci.card.name) == _nm(nm0)]
                return sum(len(h.markers or []) for h in hs) >= n0
            if o0 == "RestSelf":
                return (ctx.source is not None and ctx.source.zone == "stage"
                        and getattr(ctx.source, "state", "") == "stand")
            if o0 == "SendSelf":
                return ctx.source is not None and ctx.source.zone == "stage"
            if o0 == "Clock":
                return bool(p.deck)
            if o0 == "SendFromWaitingRoomToBottom":
                n0 = int(r0[0]) if r0 and r0[0].isdigit() else 1
                cr0 = r0[2:] if len(r0) > 2 else []
                return len([c for c in p.waiting_room
                            if not cr0 or _eval(ctx, " ".join(cr0), that=c)]) >= n0
            if o0 in ("Rest", "RestOtherStanding"):
                n0 = int(r0[0]) if r0 and r0[0].isdigit() else 1
                return len([c for c in p.all_stage_chars()
                            if c is not ctx.source
                            and getattr(c, "state", "") == "stand"]) >= n0
            return True

        toks = list(args)
        n_stock = int(toks[0]) if toks and str(toks[0]).isdigit() else 0
        seg = toks[1:] if n_stock else toks
        done = 0
        guard = 0
        while guard < 32:
            guard += 1
            if n_stock and len(p.stock) < n_stock:
                break
            _segs = []
            _tmp = list(seg)
            while _tmp:
                _op0 = _normalize_op(_tmp[0])
                _zp = _ZONE_ARG_POS.get(_op0, -1)
                _end = len(_tmp)
                for _i in range(1, len(_tmp)):
                    if _tmp[_i] in _COST_OPS and _i != _zp:
                        _end = _i
                        break
                _segs.append(_tmp[:_end])
                _tmp = _tmp[_end:]
            if not all(_seg_ok(s) for s in _segs):
                break
            ctrl = ctx.controller
            ok = True
            if ctrl is not None:
                aq = getattr(ctrl, "ask_yes_no", None)
                if aq is not None:
                    try:
                        ok = aq(ctx, f"支付费用（已支付 {done} 次，可继续支付）？")
                    except Exception:
                        ok = True
            if not ok:
                break
            if n_stock and not g.pay_stock(p, n_stock):
                break
            rem = list(seg)
            paid = True
            while rem:
                rem, seg_ok = _pay_cost_segment(ctx, rem)
                if not seg_ok:
                    paid = False
                    break
            if not paid:
                break
            done += 1
            execute(ctx, st.children, depth + 1)
        total = done + (1 if getattr(ctx, "cost_paid", False) else 0)
        ctx.repeat_cost_paid = total
        _expr = getattr(ctx, "_x_set_expr", "")
        if _expr and "CostPaidTimes" in _expr:
            try:
                ctx.x_value = _eval_x_set_expr(ctx, _expr)
            except Exception:
                pass
        return
    if op == "Question" or op == "Question_Obvious":
        text = " ".join(args)
        if _ask(ctx, text):
            execute(ctx, st.children, depth + 1)
        else:
            _handled = False
            for ch in st.children:
                if ch.op == "Else":
                    execute(ctx, ch.children, depth + 1)
                    _handled = True
                    break
            if not _handled:
                # 玩家主动跳过本效果（「…してよい」型）——供 _execute_entry 判定
                # 「ターンN」（tpt_mode="use"）是否该占次数：跳过 ⇒ 不占。
                # 有 Else 时说明效果转入另一分支、确实发生 ⇒ 不置该标志。
                ctx.question_declined = True
        return
    if op == "OpponentQuestion" or op == "OpponentQuestion_Obvious":
        # 询问对手（对手 controller 决定），子块仍由本方执行
        opp = g.other(p)
        opp_ctrl = (g.controller_p2 if opp is g.players[1]
                    else getattr(g, "controller_p1", None))
        text = " ".join(args)
        if opp_ctrl is not None:
            sub = EffectContext(g, opp, ctx.source, opp_ctrl)
            if _ask(sub, text):
                execute(ctx, st.children, depth + 1)
            else:
                for ch in st.children:
                    if ch.op == "Else":
                        execute(ctx, ch.children, depth + 1)
                        break
        return
    if op == "OpponentMultipleChoiceQuestion":
        opp = g.other(p)
        opp_ctrl = (g.controller_p2 if opp is g.players[1]
                    else getattr(g, "controller_p1", None))
        text = " ".join(args)
        labels = None
        parts = text.split("|")
        # [MCQ-1] 标签串约定：'提示文本|标签1|标签2|…'（提示段可为空）。原实现取
        # parts[-2:] 只认最后两个标签 ⇒ 第 3 个及以后的选项被吞掉，且剩余标签与
        # children **整体错位**（GFL/SZ11-005「卡组顶/卡组底/休息室」只显示后两个，
        # 选「卡组底」实际执行 children[0]=放回卡组顶）。改为按选项块数量对齐。
        _mcq_cancel_data = False
        if len(parts) >= 2 and st.children:
            _mcq_all = [x.strip() for x in parts if x.strip()]
            _n_opt = len(st.children)
            if len(_mcq_all) == _n_opt:
                labels = _mcq_all            # 整串都是标签（无提示文本）
                text = ""
                _mcq_extra = []
            else:
                # [MCQ-2] 首段为提示文本、其余为标签；**按选项块顺序取前 N 个**。
                #   原 [MCQ-1b] 的 parts[-2:] 在「标签数 > 选项数」时取**最后两个** ⇒
                #   显示与执行错位（GFL/SZ11-003：数据 |烧2|烧X个1|什么都不做 而选项块
                #   只有 Answer0/Answer1 ⇒ 弹窗只显示后两个，选「烧X个1」实执行「烧2」）。
                _tail = (_mcq_all[1:] if (parts[0].strip() and _mcq_all
                                          and _mcq_all[0] == parts[0].strip()) else _mcq_all)
                labels = _tail[:_n_opt] or None
                text = parts[0].strip()
                _mcq_extra = _tail[_n_opt:]
            # 数据里**显式多出**的「什么都不做」类标签 ⇒ 作为可取消项（否则忽略）
            if _mcq_extra and any(("什么都不做" in x or "不执行" in x or "不做" in x
                                   or "何もしない" in x or "なし" in x) for x in _mcq_extra):
                _mcq_cancel_data = True
        options = [ch.op for ch in st.children]
        if labels:
            options = labels
        elif options and all(o == "Option" for o in options):
            options = [" ".join(ch.args) if ch.args else f"选项 {i}"
                       for i, ch in enumerate(st.children)]
        choice = -1
        if opp_ctrl is not None and options:
            try:
                choice = opp_ctrl.choose_option(EffectContext(g, opp, ctx.source, opp_ctrl),
                                                text, options)
            except Exception:
                choice = 0
        if 0 <= choice < len(st.children):
            execute(ctx, st.children[choice].children, depth + 1)
        return
    if op in ("BlockOpponentEncore", "BlockOpponentBackup", "BlockOpponentEvents",
              "BlockOpponentAct", "BlockOpponentClimax"):
        # 本回合限制对方：再演/助太刀/事件/起能力/高潮
        game = g
        if not hasattr(game, "block_opp"):
            game.block_opp = set()
        game.block_opp.add(op)
        g.log(f"    [限制] {p.name} 使 {g.other(p).name} 本回合不能"
              + {"BlockOpponentEncore": "再演", "BlockOpponentBackup": "助太刀",
                 "BlockOpponentEvents": "使用事件", "BlockOpponentAct": "使用起能力",
                 "BlockOpponentClimax": "放置高潮"}.get(op, op))
        return
    if op == "ScheduleEffectWithTargets":
        # 与 ScheduleEffectForTargets 相同（目标已选）
        when = " ".join(args)
        targets = list(ctx.targets)
        body = []
        for ch in st.children:
            if ch.op == "GainAbility" and not ch.args:
                body.extend(ch.children)
            else:
                body.append(ch)
        if targets and body:
            g.custom_events.setdefault((id(ctx.player), when), []).append(
                (targets, body, ctx))
        ctx.targets = []
        return
    if op == "ChooseTraitFromTarget":
        # 从目标选择 1 个特征，存到 ctx.chosen_trait（供 CHOSEN_TRAIT 使用）
        traits = []
        for ci in ctx.targets:
            for tr in ci.card.traits:
                if tr not in traits:
                    traits.append(tr)
        if len(traits) > 1 and getattr(ctx.controller, "is_human", False):
            co = getattr(ctx.controller, "choose_trait", None)
            if co is not None:
                try:
                    t = co(traits)
                    if t in traits:
                        ctx.chosen_trait = t
                        return
                except Exception:
                    pass
        ctx.chosen_trait = traits[0] if traits else ""
        return
    if op == "MultipleChoiceQuestion":
        # args: text; children: option blocks (each child is Step('Option', [...children]))
        # The trailing '|label1|label2' in the text names the options; when the
        # card uses 'If Answer N' sibling blocks instead of option children, the
        # chosen answer is recorded in ctx.x_value (and 'Answer' reads it back).
        text = " ".join(args)
        labels = None
        parts = text.split("|")
        # [MCQ-1] 标签串约定：'提示文本|标签1|标签2|…'（提示段可为空）。原实现取
        # parts[-2:] 只认最后两个标签 ⇒ 第 3 个及以后的选项被吞掉，且剩余标签与
        # children **整体错位**（GFL/SZ11-005「卡组顶/卡组底/休息室」只显示后两个，
        # 选「卡组底」实际执行 children[0]=放回卡组顶）。改为按选项块数量对齐。
        _mcq_cancel_data = False
        if len(parts) >= 2 and st.children:
            _mcq_all = [x.strip() for x in parts if x.strip()]
            _n_opt = len(st.children)
            if len(_mcq_all) == _n_opt:
                labels = _mcq_all            # 整串都是标签（无提示文本）
                text = ""
                _mcq_extra = []
            else:
                # [MCQ-2] 首段为提示文本、其余为标签；**按选项块顺序取前 N 个**。
                #   原 [MCQ-1b] 的 parts[-2:] 在「标签数 > 选项数」时取**最后两个** ⇒
                #   显示与执行错位（GFL/SZ11-003：数据 |烧2|烧X个1|什么都不做 而选项块
                #   只有 Answer0/Answer1 ⇒ 弹窗只显示后两个，选「烧X个1」实执行「烧2」）。
                _tail = (_mcq_all[1:] if (parts[0].strip() and _mcq_all
                                          and _mcq_all[0] == parts[0].strip()) else _mcq_all)
                labels = _tail[:_n_opt] or None
                text = parts[0].strip()
                _mcq_extra = _tail[_n_opt:]
            # 数据里**显式多出**的「什么都不做」类标签 ⇒ 作为可取消项（否则忽略）
            if _mcq_extra and any(("什么都不做" in x or "不执行" in x or "不做" in x
                                   or "何もしない" in x or "なし" in x) for x in _mcq_extra):
                _mcq_cancel_data = True
        options = [ch.op for ch in st.children]
        if labels:
            # trailing '|a|b' labels win (丹德莱: |推牌回收|伤害)
            options = labels
        elif options and all(o == "Option" for o in options):
            # fall back to the option blocks' own headers ('Answer 0' ...)
            options = [" ".join(ch.args) if ch.args else f"选项 {i}"
                       for i, ch in enumerate(st.children)]
        # WS 规则：事件/能力一旦宣言使用（已支付费用）必须解决效果，不提供"取消"。
        # 多选一效果必须从选项中选择；全部选项无合法目标时效果解决失败（事件仍使用完毕）。
        # [MCQ-2] 例外：数据显式给出「什么都不做」类标签时（如 GFL/SZ11-003），
        #   该标签即"不执行"选项 ⇒ 允许取消。
        allow_cancel = _mcq_cancel_data
        # `+optev` 用：把**结构化选项**（每个选项自己的步骤链）与当前深度交给控制器 ——
        # 控制器据此可以在克隆局面上逐个执行选项、按 ΔV 选，而不是靠选项文本关键词。
        # 不改 `choose_option` 的签名 ⇒ 人机/代理控制器不受影响。
        try:
            ctx.mcq_children = [list(ch.children or []) for ch in st.children]
            ctx.mcq_depth = depth
        except Exception:
            ctx.mcq_children = None
        choice = _choose_option(ctx, text, options, allow_cancel) if options else -1
        if choice >= 0:
            ctx.x_value = choice
        if 0 <= choice < len(st.children):
            # 「次の相手のターンの終わりまで…選んだ1つを得る」：選項里获得的能力
            # 需保留到对方回合结束（否则本回合结束 _cleanup_turn_extra 即清除——
            # THP/S130-060 フランドール「相手のアタックフェイズの始めに移動」实测丢失）。
            try:
                _atxt = _opp_ttl_of(ctx)
                if _atxt:
                    _mark_opp_ttl(list(st.children[choice].children), _atxt)
            except Exception:
                pass
            execute(ctx, st.children[choice].children, depth + 1)
            _maybe_lanner_replay(ctx, st, choice, depth)
        elif choice < 0:
            # 无可用选项（options 为空）：效果无法选择，视为解决失败（不执行）
            ctx.choice_canceled = True
        return
    if op == "Message":
        g.log(f"    [效果] {p.name}: {' '.join(args)}")
        return
    if op == "AIChoice":
        # AI hint for choice; human path ignores
        # 'RestAndMoveToBackstage' 提示：后续 Rest 横置后要把目标移到后排空位
        if any("RestAndMoveToBackstage" in str(a) for a in args):
            ctx._rest_and_move = True
        return

    # ---------------- targeting ----------------
    if op == "TargetSelf":
        if ctx.source is not None:
            ctx.targets = [ctx.source]
        return
    if op == "TargetBattlePair":
        # バトル中のキャラ（己方源卡与其战斗对手中在场者）
        pair = []
        if ctx.source is not None and ctx.source.zone == "stage":
            pair.append(ctx.source)
        if ctx.source is not None and ctx.source.battle_opponent is not None \
                and ctx.source.battle_opponent.zone == "stage":
            pair.append(ctx.source.battle_opponent)
        ctx.targets = pair
        return
    if op == "TargetBattleOpponent":
        if ctx.source is not None and ctx.source.battle_opponent is not None:
            ctx.targets = [ctx.source.battle_opponent]
        else:
            ctx.targets = []
        return
    if op == "TargetMyBattleChar":
        # [JP247] 『あなたは**バトルしているキャラ**を1枚選び』（DC4/WE40-P09 等）：
        #   正在进行战斗的**己方**角色 —— 引擎在战斗期间为攻守双方设置 `battle_opponent`
        #   （battle.py 605-606 / _battle_step 1513-1514），战斗结束后清空 ⇒ 据此判定。
        ctx.targets = [c for c in p.all_stage_chars()
                       if getattr(c, "battle_opponent", None) is not None]
        return
    if op == "TargetLocation":
        zone = args[0] if args else ""
        ctx.targets = _zone_cards(ctx, zone)
        ctx._search_max = None
        ctx._search_min = None
        ctx._search_zone = None
        return
    if op == "TargetTop":
        zone = args[0] if args else "Deck"
        n = _num(ctx, args[1]) if len(args) > 1 else 1
        z = zone.lower()
        if z in ("deck", "opponentdeck") or z.startswith("bottom"):
            cards = _zone_top(ctx, zone, n, up_to=False)   # exact: refresh if needed
        else:
            pool = _zone_cards(ctx, zone)
            cards = pool[-n:] if pool else []
        ctx.targets = cards
        return
    if op == "TargetOpponentCharacters":
        # 目标 = 对手的舞台角色（可按条件过滤，如 相手のレベルN以上のキャラ）
        opp = g.other(p)
        cond = " ".join(args)
        # [JP596] 『相手の効果に選ばれない』（CannotBeTargeted）：直接取对手舞台角色时
        #   也必须排除带标记的卡（此前只 SearchLocationForTargets/_choose_cards 过滤，
        #   TargetOpponentCharacters → ctx.targets 这条路会绕过 ⇒ 免疫卡被对方效果选中）。
        ctx.targets = [c for c in opp.all_stage_chars()
                       if (not cond or _eval(ctx, cond, that=c))
                       and not _untargetable_by(c, ctx.player)]
        return
    if op == "TargetFacing":
        # target = the opponent character facing the source (center stage)
        if ctx.source is not None and ctx.source.zone == "stage":
            pos = _stage_pos_of(p, ctx.source)
            if pos in (0, 1, 2):
                ctx.targets = [g.other(p).stage[FACING[pos]]]
            else:
                ctx.targets = []
        else:
            ctx.targets = []
        return
    if op == "TargetCharacters":
        # 目标 = 自己的舞台角色（可按条件过滤，如赫波 'TargetCharacters MyCard'）
        cond = " ".join(args)
        pool = [c for c in p.all_stage_chars() if not cond or _eval(ctx, cond, that=c)]
        ctx.targets = pool
        return
    if op == "TargetMyCharacterInBattle":
        # target = the character in battle (its battle opponent, or the card
        # protected by a BACKUP passed via extra_target)
        if ctx.source is not None and ctx.source.battle_opponent is not None:
            ctx.targets = [ctx.source.battle_opponent]
        elif ctx.extra_target is not None:
            ctx.targets = [ctx.extra_target]
        else:
            ctx.targets = []
        return
    if op == "TargetPlayedCard":        # 他のあなたの…が手札から舞台に置かれた時 的"そのキャラ"（OnOtherPlay 事件带 extra target，477 アイマス）
        if ctx.extra_target is not None:
            ctx.targets = [ctx.extra_target]
        else:
            ctx.targets = []
        return
    if op == "TargetFacingChar":
        # このカードの正面のキャラ（554 GA18-075）
        if ctx.source is None:
            ctx.targets = []
            return
        pos = next((pos for pos, ci in p.stage.items() if ci is ctx.source), None)
        ctx.targets = []
        if pos is not None and pos in (0, 1, 2):
            foe = opp.stage.get(pos)
            if foe is not None:
                ctx.targets = [foe]
        return
    if op == "StandSelf":
        # このカードを【スタンド】する（554 GA19-076）
        if ctx.source is not None:
            ctx.source.state = "stand"
        return
    if op == "ClockTopToHandOrStock":
        # 自分のクロックの上から1枚を、手札に戻すかストック置場に置く（477 アイマス）
        if not p.clock:
            return
        ci = p.clock[-1]
        if getattr(ctx.controller, "is_human", False):
            try:
                pick = ctx.controller.choose_option(
                    ctx, "时钟顶卡去向：", ["回手牌", "放库存"])
                to_stock = (pick == 1)
            except Exception:
                to_stock = False
        else:
            to_stock = False
        g._remove_from_zone(ci)
        if to_stock:
            ci.zone = "stock"
            p.stock.append(ci)
        else:
            ci.zone = "hand"
            p.hand.append(ci)
        return
    if op == "TargetBottom":
        zone = args[0] if args else "Deck"
        n = _num(ctx, args[1]) if len(args) > 1 else 1
        pool = _zone_cards(ctx, zone)
        ctx.targets = pool[:n] if pool else []
        return
    if op == "ReverseTargets":
        # ReverseTargets <zone>: replace targets with every card in that zone
        # that is NOT currently targeted (used e.g. for 'return every card except
        # the chosen climax to the deck')
        zone = args[0] if args else ""
        pool = _zone_cards(ctx, zone)
        ctx.targets = [c for c in pool if c not in ctx.targets]
        ctx._search_max = None
        return
    if op == "TargetBrainstormed":
        # cards revealed by the most recent Brainstorm (now in waiting room)
        ctx.targets = list(ctx.brainstormed_cards)
        return
    if op == "SearchDeck" or op == "SearchWaitingRoom" or op == "SearchMemory":
        # CyberWS semantics: search that zone for up to 1 matching card and add it
        # to your hand (choosable; skip allowed). The zone is then shuffled for deck.
        cond = " ".join(args)
        zone = {"SearchDeck": "deck", "SearchWaitingRoom": "waitingroom", "SearchMemory": "memory"}[op]
        if op == "SearchDeck":
            _ensure_deck(p, 1)          # [JP353] 牌库不足先刷新（用户规则）
        pool = _zone_cards(ctx, zone)
        matched = [c for c in pool if _eval(ctx, cond, that=c)]
        if not matched:
            return
        picked = _choose_cards(ctx, matched, 0, 1, prompt="搜索：选择要加入手牌的卡（可不选）")
        for ci in picked:
            g.move_to(ci, "hand")
        if op == "SearchDeck":
            g.shuffle(p)
        return
    if op == "SearchLocationForTargets":
        zone = args[0] if args else "Deck"
        idx = 1
        nmin = _num(ctx, args[idx]) if len(args) > idx else 0
        idx += 1
        nmax = _num(ctx, args[idx]) if len(args) > idx else 1
        idx += 1
        cond = " ".join(args[idx:])
        # [ENG-1] 多条筛选逐条 AND（旧写法把两条拼成一句 ⇒ _eval 认不出 ⇒ 恒空）
        _filters = [a for a in args[idx:] if a]
        # zone "Revealed"：从刚翻出（RevealUpTo/RevealExactly）的卡中选——
        # 「山札を上からN枚見て…選んで…」类效果（_zone_cards 已映射到 peeked）
        _ensure_zone_deck(p, zone, g)   # [JP353] 牌库 zone 先补足（不足即刷新）
        pool = _zone_cards(ctx, zone)
        matched = [c for c in pool
                   if all(_eval(ctx, f, that=c) for f in _filters)]
        if not matched and len(_filters) > 1:
            # 兼容旧编码：一条筛选被拆成多参时，拼接后仍可判
            matched = [c for c in pool if _eval(ctx, cond, that=c)]
        # 「相手の効果に選ばれない」：从对方区域选卡时排除带标记的卡
        # （区名以 opponent 开头 = 对方区域；Revealed/舞台对面卡按 owner 判断兜底）
        if zone.lower().startswith("opponent") or zone.lower() in ("facing", "opponentstage", "opponentcenterstage"):
            matched = [c for c in matched if not _untargetable_by(c, ctx.player)]
        ctx.targets = matched
        ctx._search_pool = matched      # 完整候选（供 MoveCard 等弹窗选择）
        ctx._search_limit = None        # 重置上一轮搜索的上限
        ctx._search_min = nmin
        ctx._search_max = nmax
        ctx._search_zone = zone
        return
    if op == "ChooseCardsFromTargets" or op == "ChooseCards":
        if not ctx.targets:
            return
        nmin = _num(ctx, args[0]) if args and (args[0].isdigit() or args[0] == "X") else 0
        nmax = _num(ctx, args[1]) if len(args) > 1 and (args[1].isdigit() or args[1] == "X") else 1
        cond = " ".join(args[2:])
        # [ENG-1] 多条筛选逐条 AND（单条时与旧写法完全等价）
        _filters = [a for a in args[2:] if a]
        eligible = [c for c in ctx.targets
                    if all(_eval(ctx, f, that=c) for f in _filters)]
        if not eligible and len(_filters) > 1:
            eligible = [c for c in ctx.targets if _eval(ctx, cond, that=c)]
        eligible = _filter_level_gt_opp_level(ctx, eligible)
        picked = _choose_cards(ctx, eligible, nmin, nmax,
                               prompt=_prompt_with_hint(ctx, " ".join(args[2:]),
                                                        "选择卡牌"))
        ctx.targets = picked
        ctx._search_max = None   # selection already constrained by its own max
        ctx._search_min = None
        ctx._search_zone = None
        ctx._search_pool = None  # 选择已定：MoveCard 直接消费 targets，不再用旧搜索池弹窗
        return
    if op == "ChooseCharacterFromTargets" or op == "ChooseCharacterFromTargets_Optional":
        prompt = " ".join(args)
        if not ctx.targets:
            return
        # 语义区分：ChooseCharacterFromTargets = 必选 1 张（效果文"1枚選び"）；
        # _Optional = 至多 1 张（效果文"1枚まで選び"可 0 张）
        nmin = 0 if op == "ChooseCharacterFromTargets_Optional" else 1
        picked = _choose_cards(ctx, _filter_level_gt_opp_level(ctx, ctx.targets), nmin, 1,
                              prompt=_prompt_with_hint(ctx, prompt, "选择角色"))
        ctx.targets = picked
        ctx._search_pool = None
        ctx._search_max = None
        ctx._search_min = None
        ctx._search_zone = None
        # 记录选中卡等级（LastChosenLevel 条件：选卡后 MoveCard 清空 targets 时仍可判断，
        # 526 BD/WE49-50 "選んだキャラのレベルがN以上なら"）
        if picked:
            ctx.last_chosen_level = picked[0].level
        return
    if op == "ChooseCharacter":
        # 从当前目标中选 1 个满足条件的角色（ChooseCharacter <cond>）
        cond = " ".join(args)
        eligible = [c for c in ctx.targets if not cond or _eval(ctx, cond, that=c)]
        picked = _choose_cards(ctx, eligible, 0, 1, prompt="选择角色")
        ctx.targets = picked
        ctx._search_pool = None
        ctx._search_max = None
        ctx._search_min = None
        return
    if op == "SearchWaitingRoomForTarget":
        # 从休息室搜索目标（SearchWaitingRoomForTarget <cond>），后续命令消费
        cond = " ".join(args)
        pool = p.waiting_room
        matched = [c for c in pool if not cond or _eval(ctx, cond, that=c)]
        ctx.targets = matched
        ctx._search_min = 0
        ctx._search_max = 1
        ctx._search_zone = "waitingroom"
        return
    if op == "FirstTarget":
        # 取第一个目标
        ctx.targets = ctx.targets[:1]
        return
    if op == "ForEachTarget":
        # 对每个目标依次执行子块
        for ci in list(ctx.targets):
            ctx.targets = [ci]
            execute(ctx, st.children, depth + 1)
        ctx.targets = []
        return
    if op == "SwapOpponentTargetWithWaitingRoom":
        # 入れ替え：选中的对方角色 ↔ 对方休息室中符合条件的1张（由对方玩家选择）
        cond = " ".join(args)
        if not ctx.targets:
            return
        tgt = ctx.targets[0]
        opp = g.other(p)
        pool = [c for c in opp.waiting_room if not cond or _eval(ctx, cond, that=c)]
        if not pool:
            g.log(f"    [入れ替え] {opp.name} 休息室无符合条件的卡，不交换")
            return
        opp_ctrl = (getattr(g, "controller_p2", None) if opp is g.players[1]
                    else getattr(g, "controller_p1", None))
        picked = []
        if opp_ctrl is not None and getattr(opp_ctrl, "choose_cards", None):
            try:
                picked = opp_ctrl.choose_cards(
                    EffectContext(g, opp, tgt, opp_ctrl),
                    pool, 0, 1, f"对方选择休息室中要换上场的角色（入れ替え）")
            except Exception:
                picked = []
        else:
            picked = pool[:1] if pool else []
        if not picked:
            g.log(f"    [入れ替え] {opp.name} 未选择休息室角色，不交换")
            return
        wr = picked[0]
        pos = _stage_pos_of(opp, tgt)
        g.log(f"    [入れ替え] {tgt.card.name}(舞台) <-> {wr.card.name}(休息室)")
        g._remove_from_zone(tgt)
        tgt.zone = "waitingroom"
        opp.waiting_room.append(tgt)
        _queue_swap_retire_events(g, tgt)
        g._remove_from_zone(wr)
        if pos >= 0:
            wr.zone = "stage"
            opp.stage[pos] = wr
            # 入れ替え放台（对方侧卡，对方视角统一触发：登场/控室来源区句，
            # 同 SwapSelfWithWR 等入れ替え族——放台卡「登場した時/控え室から舞台に置かれた時」诱発）
            try:
                _fctx = EffectContext(g, opp, wr, opp_ctrl)
                _fire_placed_on_stage(_fctx, wr, "waitingroom", fire_play=True)
            except Exception:
                pass
        else:
            g.move_to(wr, "waitingroom")
        return
    if op == "WaitingRoomToStockBottom":
        # 控え室の指定条件カードをN枚まで選び、ストック置場の下（底部）に置く
        # 第二参数 "1" 表示必选 1 张（效果文"1枚選び"），否则至多 1 张
        nmin = 1 if len(args) > 1 and args[1] == "1" else 0
        cond = " ".join(a for a in args if a not in ("0", "1"))
        if not cond:
            cond = " ".join(args[:1])
        n = 1
        pool = [c for c in p.waiting_room if not cond or _eval(ctx, cond, that=c)]
        chosen = _choose_cards(ctx, pool, nmin, n, prompt="选择要放入库存底部的卡") if pool else []
        for ci in chosen:
            g._remove_from_zone(ci)
            ci.zone = "stock"
            p.stock.insert(0, ci)
            g.log(f"    [移动] {ci.card.name}: waitingroom -> stock(bottom)")
        return
    if op == "MemoryToStockBottom":
        # 思い出置場の指定条件カードを1枚まで選び、ストック置場の下（底部）に置く
        # （KMS/W133-074/074S：「自分の思い出置場の《X》のキャラを1枚選び、
        #   ストック置場の下に置いてよい」——既有 WaitingRoomToStockBottom 只管控え室）
        # 第二参数 "1" 表示必选 1 张（"1枚選び"），否则至多 1 张（"1枚まで選び"/"置いてよい"）
        nmin = 1 if len(args) > 1 and args[1] == "1" else 0
        cond = " ".join(a for a in args if a not in ("0", "1"))
        if not cond:
            cond = " ".join(args[:1])
        pool = [c for c in p.memory if not cond or _eval(ctx, cond, that=c)]
        chosen = _choose_cards(ctx, pool, nmin, 1,
                               prompt="选择要放入库存底部的回忆区卡") if pool else []
        for ci in chosen:
            g._remove_from_zone(ci)
            ci.zone = "stock"
            p.stock.insert(0, ci)
            g.log(f"    [移动] {ci.card.name}: memory -> stock(bottom)")
        return
    if op == "WaitingRoomToStockBottomN":
        # 控え室の《X》のキャラをN枚まで選び、ストック置場の下（底部）に置く
        n = int(args[0]) if args and args[0].isdigit() else 1
        cond = " ".join(args[1:])
        pool = [c for c in p.waiting_room if not cond or _eval(ctx, cond, that=c)]
        chosen = _choose_cards(ctx, pool, 0, n, prompt="选择要放入库存底部的卡") if pool else []
        for ci in chosen:
            g._remove_from_zone(ci)
            ci.zone = "stock"
            p.stock.insert(0, ci)
            g.log(f"    [移动] {ci.card.name}: waitingroom -> stock(bottom)")
        return
    if op == "ClockBottomSwapWR":
        # 自分のクロックの下から1枚と控え室の<特徴>キャラを1枚選び、入れ替えてよい
        # （时钟最下=clock[0] ↔ 控室特征卡上台；238 SMP/W60-038）
        cond = " ".join(args)
        if not p.clock:
            return
        bottom = p.clock[0]
        pool = [c for c in p.waiting_room
                if c.is_character and (not cond or _eval(ctx, cond, that=c))]
        picked = _choose_cards(ctx, pool, 1, 1,
                               prompt="选择休息室与时钟最下卡互换的角色") if pool else []
        if not picked:
            return
        wr = picked[0]
        g.log(f"    [入れ替え] {bottom.card.name}(时钟最下) <-> {wr.card.name}(休息室)")
        g._remove_from_zone(bottom)
        bottom.zone = "waitingroom"
        p.waiting_room.append(bottom)
        g._remove_from_zone(wr)
        pos = g.first_free_stage(p)
        if pos >= 0:
            wr.zone = "stage"
            p.stage[pos] = wr
            wr.state = "rest"
            _fire_placed_on_stage(ctx, wr, "waitingroom")
        else:
            wr.zone = "clock"
            p.clock.append(wr)
        return
    if op == "SwapClockTopWithWaitingRoom":
        # アラーム入れ替え：时钟顶的此卡与休息室选的角色互换（休息室卡进时钟，此卡上舞台空位）
        if not p.clock:
            return
        top = p.clock[-1]
        pool = [c for c in p.waiting_room if c.is_character]
        picked = _choose_cards(ctx, pool, 1, 1, prompt="选择休息室要与时钟顶卡互换的角色") if pool else []
        if not picked:
            return
        wr = picked[0]
        g.log(f"    [入れ替え] {top.card.name}(时钟顶) <-> {wr.card.name}(休息室)")
        g._remove_from_zone(top)
        top.zone = "waitingroom"
        p.waiting_room.append(top)
        g._remove_from_zone(wr)
        pos = g.first_free_stage(p)
        if pos >= 0:
            wr.zone = "stage"
            p.stage[pos] = wr
            wr.state = "rest"
            _fire_placed_on_stage(ctx, wr, "waitingroom")
        else:
            wr.zone = "clock"
            p.clock.append(wr)
        return
    if op == "DiscardOneAfterSearch":
        # 检索到手牌后，从手牌选 1 张送休息室（手札に加えたなら…手札を1枚選び控え室に置く）。
        # 条件：本效果实际向手牌加入了卡（MoveCard hand 置 search_added_hand）或本效果
        # 抽了卡（drew_any，TAL/S126-097 『1枚引いたなら…手札を1枚選び控え室に置く』）——
        # 没加手/没抽到时不要求丢弃。
        if not getattr(ctx, "search_added_hand", False) \
                and not getattr(ctx, "drew_any", False):
            return
        ctx.search_added_hand = False
        if not p.hand:
            return
        picked = _choose_cards(ctx, list(p.hand), 1, 1, prompt="选择要送入休息室的手牌") if p.hand else []
        for ci in picked:
            g.move_to(ci, "waitingroom")
        return
    if op == "OpponentMessage":
        opp = g.other(p)
        g.log(f"    [效果] {opp.name}: {' '.join(args)}")
        return
    if op in ("ChooseCard", "ChooseCardFromTargets", "ChooseCardFromTargets_Optional"):
        prompt = " ".join(args) or "选择卡牌"
        if not ctx.targets:
            return
        picked = _choose_cards(ctx, ctx.targets, 0, 1, prompt=prompt)
        ctx.targets = picked
        return
    if op == "OpponentChooseCardsFromTargets":
        # opponent chooses from the current targets
        nmin = int(args[0]) if args and args[0].isdigit() else 0
        nmax = int(args[1]) if len(args) > 1 and args[1].isdigit() else 1
        cond = " ".join(args[2:])
        opp = ctx.game.other(ctx.player)
        opp_ctrl = (getattr(ctx.game, "controller_p2", None) if opp is ctx.game.players[1]
                    else getattr(ctx.game, "controller_p1", None))
        eligible = [c for c in ctx.targets if not cond or _eval(ctx, cond, that=c)]
        if opp_ctrl is not None:
            picked = opp_ctrl.choose_cards(ctx, eligible, nmin, nmax,
                                           prompt="对方选择卡牌")
        else:
            picked = eligible[:nmax]
        ctx.targets = picked
        return
    if op == "ChooseMultipleCharacters" or op == "ChooseCharacters":
        nmin = int(args[0]) if args and args[0].isdigit() else 0
        nmax = int(args[1]) if len(args) > 1 and args[1].isdigit() else 1
        cond = " ".join(args[2:])
        # standalone effects/events choose from both stages; MyCard / Opponent /
        # Not conditions decide which side qualifies
        pool = [c for c in (p.all_stage_chars() + g.other(p).all_stage_chars())
                if not cond or _eval(ctx, cond, that=c)]
        picked = _choose_cards(ctx, pool, nmin, nmax, prompt="选择角色")
        ctx.targets = picked
        return
    if op == "NarrowTargets":
        cond = " ".join(args)
        ctx.targets = [c for c in ctx.targets if _eval(ctx, cond, that=c)]
        return
    if op == "SaveTargets" or op == "RememberTargets":
        ctx.saved_targets = list(ctx.targets)
        return
    if op == "AddSavedToCurrentTargets" or op == "AddSavedTargets":
        # 维克托: deck-climax saved earlier joins the hand-climax just searched
        ctx.targets = ctx.targets + [c for c in ctx.saved_targets if c not in ctx.targets]
        return
    if op == "Exchange":
        # swap the target cards between deck and hand (e.g. 维克托: 卡组/手牌
        # 的风高潮互换位置); the hand card goes to the top of the deck
        deck_cards = [c for c in ctx.targets if c.zone == "deck"]
        hand_cards = [c for c in ctx.targets if c.zone == "hand"]
        # 人类玩家：弹窗分别选择卡组侧与手牌侧要交换的卡；
        # 无可用交换时显示"结束"按钮跳过
        ctrl = ctx.controller
        if ctrl is not None and getattr(ctrl, "is_human", False) \
                and (deck_cards or hand_cards):
            try:
                r = ctrl.choose_exchange(list(deck_cards), list(hand_cards))
                if r is None:
                    ctx.targets = []
                    return
                deck_cards, hand_cards = r
            except Exception:
                pass
        for dc in deck_cards:
            g._remove_from_zone(dc)
            dc.zone = "hand"
            ctx.player.hand.append(dc)
            g.log(f"    [交换] {dc.card.name}: 卡组 -> 手牌")
        for hc in hand_cards:
            g._remove_from_zone(hc)
            hc.zone = "deck"
            ctx.player.deck.append(hc)
            g.log(f"    [交换] {hc.card.name}: 手牌 -> 卡组顶")
        ctx.targets = []
        ctx._suppress_reveal = False      # [REV-1] 标志不外溢
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "TargetSavedTargets" or op == "LoadSavedTargets" or op == "LoadTargets":
        ctx.targets = list(ctx.saved_targets)
        return
    if op == "RemoveCurrentFromSavedTargets":
        for ci in ctx.targets:
            if ci in ctx.saved_targets:
                ctx.saved_targets.remove(ci)
        return
    if op == "TargetOther":
        # prefer the card that matched the preceding IfOther condition; otherwise
        # fall back to any other stage character of the player.
        # The 'other' may be an opponent's character (e.g. ハーフエルフの少女:
        # "put the battle opponent into memory" -> battle opponent is 'other')
        ev = getattr(ctx, "eval_that", None)
        if ev is not None and ev is not ctx.source and ev.zone == "stage":
            ctx.targets = [ev]
        elif ctx.extra_target is not None and ctx.extra_target.zone == "stage":
            ctx.targets = [ctx.extra_target]
        elif ctx.source is not None:
            ctx.targets = [c for c in p.all_stage_chars() if c is not ctx.source]
        return
    if op == "RememberSlot":
        # remember the source's current stage position
        if ctx.source is not None and ctx.source.zone == "stage":
            ctx.saved_slot = _stage_pos_of(p, ctx.source)
        return
    if op == "PlaceOnRememberedSlot":
        # move each target into the remembered stage position
        if ctx.saved_slot is None:
            return
        for ci in list(ctx.targets):
            owner = ci.owner
            if owner.stage[ctx.saved_slot] is not None:
                continue
            g._remove_from_zone(ci)
            ci.zone = "stage"
            ci.state = "stand"
            owner.stage[ctx.saved_slot] = ci
        ctx.targets = []
        return
    if op == "TargetRemembered":
        ctx.targets = list(ctx.saved_targets)
        return
    if op == "Marker_FaceUp":
        # choose up to 1 character in the waiting room and put it face up under
        # the source as a marker (optional cond filters the pool)
        # 可选区域参数 "Memory"（思い出置場→标记，492 叡智の書等）
        zone = "waitingroom"
        if args and args[0] == "Memory":
            zone = "memory"
            args = args[1:]
        if ctx.source is None:
            return
        cond = " ".join(args)
        pool = [c for c in (p.memory if zone == "memory" else p.waiting_room)
                if c.card.is_character
                and (not cond or _eval(ctx, cond, that=c))]
        picked = _choose_cards(ctx, pool, 0, 1, prompt="选择要放在此卡下方作为标记的卡（可不选）")
        for ci in picked:
            g._remove_from_zone(ci)
            ctx.source.markers.append(ci)
            ci.zone = "marker"
        return
    if op == "ChooseCharactersFromTargets":
        # choose N-M characters from the current targets
        nmin = int(args[0]) if args and args[0].isdigit() else 0
        nmax = int(args[1]) if len(args) > 1 and args[1].isdigit() else 1
        rest = args[2:] if len(args) > 2 else []
        cond_tokens = []
        for tok in rest:
            if tok in ("Choose", "up", "to", "characters", "to", "gain", "until", "end", "of", "turn."):
                break
            cond_tokens.append(tok)
        cond = " ".join(cond_tokens)
        eligible = [c for c in ctx.targets if not cond or _eval(ctx, cond, that=c)]
        picked = _choose_cards(ctx, eligible, nmin, nmax, prompt="选择角色")
        ctx.targets = picked
        return
    if op == "OpponentSearchLocationForTargets":
        # the opponent searches a zone and picks cards (e.g. choose the climax
        # to keep while the rest return to the deck)
        if not args:
            return
        zone = args[0]
        nmin = int(args[1]) if len(args) > 1 and args[1].isdigit() else 1
        nmax = int(args[2]) if len(args) > 2 and args[2].isdigit() else 1
        cond = " ".join(args[3:])
        # [ENG-1] 多条筛选逐条 AND（同上）
        _filters = [a for a in args[3:] if a]
        opp = g.other(p)
        opp_ctrl = g.controller_p2 if opp is g.players[1] else g.controller_p1
        opp_ctx = EffectContext(g, opp, ctx.source, opp_ctrl)
        _z_o = str(zone or "").strip().lower()
        if _z_o in _DECK_ZONES or _z_o in _OPP_DECK_ZONES:
            _ensure_deck(opp, 1)        # [JP353] 对方牌库不足先刷新（用户规则）
        pool = _zone_cards(opp_ctx, zone)
        matched = [c for c in pool
                   if all(_eval(opp_ctx, f, that=c) for f in _filters)]
        if not matched and len(_filters) > 1:
            matched = [c for c in pool if _eval(opp_ctx, cond, that=c)]
        picked = _choose_cards(opp_ctx, matched, nmin, nmax,
                               prompt="对手选择：" + (cond or zone))
        ctx.targets = picked
        ctx._search_min = nmin
        ctx._search_max = nmax
        ctx._search_zone = zone
        return

    # ---------------- actions ----------------
    if op in ("MoveCard", "MoveCards"):
        zone = args[0] if args else "WaitingRoom"
        to_move = list(ctx.targets)
        # 上限：优先当前 _search_max；若被中间操作（如 Reveal 截断）清空，
        # 用截断时保留的 _search_limit
        mx = getattr(ctx, "_search_max", None)
        if mx is None:
            mx = getattr(ctx, "_search_limit", None)
        # 完整候选池：搜索到的全部匹配卡，供人类玩家弹窗选择（如 RO635
        # 集中回收"选择至多 X 张角色回手"），而不是截断取前几张
        pool = getattr(ctx, "_search_pool", None)
        _ctrl = getattr(ctx, "controller", None)
        _human = bool(getattr(_ctrl, "is_human", False))
        # [PICK-1] **AI 也要挑**：搜索到的匹配卡常常远多于上限（实测 074 的
        #   `SearchLocationForTargets Deck 0 4 HasTrait Devil Hunter|Demon|Animal`
        #   匹配 36 张、上限 4 张），原实现只给人类弹窗、AI 直接 `to_move[:mx]`
        #   取**牌库顺序**的前几张 ⇒ 想拿的卡（如斩杀联动人 029，牌序第 29/30 位）
        #   永远轮不到。开关挂在 controller 上（默认开），`+nosearchpick` 消融。
        _ai_pick = bool(not _human and mx is not None and pool and len(pool) > mx
                        and getattr(_ctrl, "use_search_pick", False))
        if pool and (_human or _ai_pick):
            nmin = getattr(ctx, "_search_min", 0) or 0
            picked = _choose_cards(ctx, pool, nmin, mx if mx is not None else len(pool),
                                   prompt=f"选择要移入{zone}的卡（至多 {mx if mx is not None else len(pool)} 张）")
            to_move = picked
        elif mx is not None:
            to_move = to_move[:mx]
        if str(zone).lower() == "stage":
            # 效果放台到舞台：args[1:] token —— 'AnySlot'=舞台の好きな枠（可覆盖选枠，
            # 2026-09-10 裁定）、'Rest'=レストで置く；默认=空位 + stand。
            # 已在舞台的卡（换枠）走 _move 保留 markers。
            _rest = "Rest" in args[1:]
            _any = "AnySlot" in args[1:]
            placed = []
            for ci in to_move:
                if getattr(ci, "zone", "") == "stage":
                    _move(ctx, ci, zone)
                    placed.append(ci)
                    continue
                if _any:
                    if _place_any_slot(ctx, ci, rest=_rest) is not None:
                        placed.append(ci)
                else:
                    if _place_open_slot(ctx, ci, rest=_rest,
                                        prompt=f"选择 {ci.card.name} 放置的舞台空位") is not None:
                        placed.append(ci)
            to_move = placed
        else:
            for ci in to_move:
                _move(ctx, ci, zone)
                if str(zone).lower() in ("hand", "handcards"):
                    ctx.search_added_hand = True   # 供 DiscardOneAfterSearch（加手后才弃牌）
        if to_move:
            ctx.any_targets_moved = True   # e.g. AK-15: 'If HasTarget' after MoveCard
            ctx.last_moved_targets = list(to_move)   # for ScheduleEffectForTargets
        elif zone.lower() in ("hand", "handcards") and not getattr(ctx, "climax_auto", False):
            # 翻牌/回收效果：没有卡能加入手牌时，展示翻开的卡让玩家确认后继续
            shown = ctx.peeked or ctx.brainstormed_cards
            if shown:
                ctrl = ctx.controller
                if ctrl is not None and getattr(ctrl, "is_human", False):
                    cf = getattr(ctrl, "confirm_flipped", None)
                    if cf is not None:
                        try:
                            cf(f"没有可加入手牌的卡（已翻 {len(shown)} 张）", shown)
                        except Exception:
                            pass
        # [NIK-54] zone=检视区（scryarea）时**保留** targets：英文链随后要用
        #   `ChooseCardsFromTargets` 从这批卡里挑 1 张（CSM/S96-074）。
        #   其它 zone 维持原行为（清空 targets）。
        if str(zone).lower() in ("scryarea", "scry"):
            ctx.targets = list(to_move)
        else:
            ctx.targets = []
        return
    if op == "MoveToHandOrStock":
        # 手札に加えるかストック置場の上に置く（检索后二选一）
        # 参数 ["bottom"]：库存侧改为放**底部**（KMS/W133-083「ストック置場の下に置き」）
        _to_bottom = bool(args) and str(args[0]) == "bottom"
        to_move = list(ctx.targets)
        mx = getattr(ctx, "_search_max", None)
        if mx is None:
            mx = getattr(ctx, "_search_limit", None)
        pool = getattr(ctx, "_search_pool", None)
        if pool and getattr(ctx.controller, "is_human", False):
            nmin = getattr(ctx, "_search_min", 0) or 0
            picked = _choose_cards(ctx, pool, nmin, mx if mx is not None else len(pool),
                                   prompt=("选择要加入手牌或放库存%s的卡（至多 %s 张）"
                                           % ("底" if _to_bottom else "顶",
                                              mx if mx is not None else len(pool))))
            to_move = picked
        elif mx is not None:
            to_move = to_move[:mx]
        for ci in to_move:
            to_hand = True
            if getattr(ctx.controller, "is_human", False) and getattr(ctx.controller, "ask_yes_no", None):
                try:
                    to_hand = ctx.controller.ask_yes_no(
                        ctx, f"{ci.card.name}：加入手牌？(否=放库存顶)")
                except Exception:
                    to_hand = True
            g._remove_from_zone(ci)
            if to_hand:
                ci.zone = "hand"
                ci.owner.hand.append(ci)
                g.log(f"    [移动] {ci.card.name}: -> hand")
            else:
                ci.zone = "stock"
                if _to_bottom:
                    ci.owner.stock.insert(0, ci)
                    g.log(f"    [移动] {ci.card.name}: -> stock(底)")
                else:
                    ci.owner.stock.append(ci)
                    g.log(f"    [移动] {ci.card.name}: -> stock(顶)")
        if to_move:
            ctx.any_targets_moved = True
            ctx.last_moved_targets = list(to_move)
        ctx.targets = []
        return
    if op == "SwapMemorySelfWithHandChar":
        # 思い出置場のこのカードと、手札の《X》のキャラを入れ替える（KMS/W133-T03）。
        # 语义＝**所在区互换**：自身 → 手牌；手牌角色 → 思い出置場（两者皆非舞台区）。
        cond = " ".join(args).strip()
        if ctx.source is None or ctx.source.zone != "memory":
            return
        src = ctx.source
        pool = [c for c in p.hand if not cond or _eval(ctx, cond, that=c)]
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 1, 1, prompt="选择要换入回忆区的手牌角色")
        if not picked:
            return
        hc = picked[0]
        g._remove_from_zone(hc)
        hc.zone = "memory"
        p.memory.append(hc)
        g._remove_from_zone(src)
        src.zone = "hand"
        p.hand.append(src)
        g.log(f"    [交换] {src.card.name}(回忆)→手牌，{hc.card.name}(手牌)→回忆")
        ctx.targets = [hc]
        return
    if op == "SwapMemorySelfWithStageChar":
        # 思い出置場のこのカードと、舞台の《X》のキャラを入れ替える（KMS/W133-018 第2段）。
        # 舞台角色 → 思い出置場；自身 → 该角色的枠（stand）。自身在回忆区时原枠已不可知 ⇒
        # 用被换下角色所占的枠（与 SwapWithMemory 的"自身原枠"取法一致，pos 为舞台位）。
        cond = " ".join(args).strip()
        if ctx.source is None or ctx.source.zone != "memory":
            return
        src = ctx.source
        pool = [c for c in (p.stage or {}).values()
                if c is not None and c is not src and (not cond or _eval(ctx, cond, that=c))]
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 1, 1, prompt="选择要换入回忆区的己方舞台角色")
        if not picked:
            return
        st = picked[0]
        pos = next((pp for pp, c in (p.stage or {}).items() if c is st), None)
        if pos is None:
            return
        g._remove_from_zone(st)
        st.zone = "memory"
        p.memory.append(st)
        g._remove_from_zone(src)
        src.zone = "stage"
        p.stage[pos] = src
        src.state = "stand"
        g.log(f"    [交换] {src.card.name}(回忆)→舞台 {pos}，{st.card.name}(舞台)→回忆")
        _fire_placed_on_stage(ctx, src, "memory")
        ctx.targets = [st]
        return
    if op == "SwapSelfWithWRorMemoryName":
        # 控え室**或**思い出置場の「名」1枚とこのカードを入れ替える（KMS/W133-039）。
        # 名卡 → 自身原枠（stand）；自身 → 名卡原来所在的区（控え室 或 回忆区）。
        name = re.sub(r"\s+", "", " ".join(args))
        if ctx.source is None:
            return
        src = ctx.source
        pos = next((pp for pp, c in (p.stage or {}).items() if c is src), None)
        if pos is None:
            return
        mem = [c for c in p.memory if re.sub(r"\s+", "", c.card.name or "") == name]
        wr = [c for c in p.waiting_room if re.sub(r"\s+", "", c.card.name or "") == name]
        pool = list(mem) + list(wr)
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 1, 1, prompt="选择要换入舞台的「名」卡（回忆区或控え室）")
        if not picked:
            return
        nc = picked[0]
        from_mem = nc in mem
        g._remove_from_zone(nc)
        nc.zone = "stage"
        nc.state = "stand"
        p.stage[pos] = nc
        g._remove_from_zone(src)
        if from_mem:
            src.zone = "memory"
            p.memory.append(src)
        else:
            src.zone = "waitingroom"
            p.waiting_room.append(src)
        g.log(f"    [交换] {src.card.name}→{'回忆区' if from_mem else '控え室'}，{nc.card.name}→舞台 {pos}")
        _fire_placed_on_stage(ctx, nc, "memory" if from_mem else "waitingroom")
        ctx.targets = [nc]
        return
    if op == "MoveCardToBottom":
        zone = args[0] if args else "Deck"
        to_move = list(ctx.targets)
        # respect the search limit (e.g. AK-12: 选择至多1张人形入库存区下方)
        mx = getattr(ctx, "_search_max", None)
        if mx is not None:
            # 批 LANG-15：原先只有「候选数 > 上限」才弹窗 ⇒ 「至多 N 张…してよい」
            #   （nmin=0，如 AK-12 的「至多1张《人形》入库存区下方」）在候选 ≤ N 时
            #   会**直接取走**，玩家既不能挑也不能拒绝。现在：人类 controller 且允许
            #   少选（nmin < nmax）时，即使候选 ≤ 上限也弹窗询问。
            _mn = getattr(ctx, "_search_min", None)
            _mn = 0 if _mn is None else _mn
            _human = getattr(ctx.controller, "is_human", False)
            if to_move and _human and (len(to_move) > mx or _mn < mx):
                zone_cn = {"Stock": "库存区下方", "Deck": "卡组底",
                           "OpponentDeck": "对方卡组底"}.get(zone, zone)
                picked = _choose_cards(ctx, to_move, _mn, mx,
                                       prompt=f"选择要移至{zone_cn}的卡（至多 {mx} 张）")
                to_move = picked
            else:
                to_move = to_move[:mx]
        for ci in to_move:
            if zone == "OpponentDeck":
                _from = ci.zone
                g._remove_from_zone(ci)
                ci.zone = "deck"
                ci.owner = g.other(p)
                g.other(p).deck.insert(0, ci)
                # [NIK-63] 放回对方卡组底原先无日志
                g.log(f"    [移动] {ci.card.name}: {_from} -> 对方卡组底")
            elif zone.lower() in ("stock", "stockbottom"):
                # put the card on the BOTTOM of the stock (e.g. AK-12's
                # OnDamageCancel: 放置入库存区下方)
                g._remove_from_zone(ci)
                ci.zone = "stock"
                ci.owner.stock.insert(0, ci)
                g.log(f"    [移动] {ci.card.name}: 入库存区下方")
            else:
                _move(ctx, ci, "deckbottom")
        ctx.targets = []
        ctx._search_max = None      # [AK12-1] 上限已消费，避免外溢到后续步骤
        ctx._search_min = None
        return
    if op == "PutTheRestIntoTheWaitingRoom":
        for ci in ctx.peeked:
            # 跳过「選び、山札の上に置き」放回牌库顶的卡（moved_to_deck_top）
            if ci.zone == "deck" and not getattr(ci, "moved_to_deck_top", False):
                g.move_to(ci, "waitingroom")
        ctx.peeked = []
        ctx.peek_scope = None
        # 不清 ctx.targets：后续可能还要用（如黛烟 'TargetLocation ScryArea;
        # PutTheRest...; If TargetsContain 1 IsClimax'）
        return
    if op == "RestToHand":
        # 「（選び）残りのカードを手札に加え」：targets 中仍留在牌库的卡进手牌
        # （已先被移到ストック等的选中卡按 zone 排除）——074 等
        for ci in list(ctx.targets):
            if getattr(ci, "zone", "") in ("deck", "resolution"):
                _move(ctx, ci, "hand")
        ctx.targets = []
        return
    if op == "NamedSlotPutAndMarkerUnder":
        # 『自分の「B」がいる枠に置き、その「B」をその「A」の下にマーカーとして
        # 表向きに置く』（CSM/S96-T16）：targets=[控室选中的 A]；
        # B=己方场上指定名卡 → A 占 B 的枠，B 成为 A 的标记（表向き）
        if not ctx.targets:
            return
        bname = " ".join(args).strip()
        bnorm = re.sub(r"\s+", "", bname)
        bcard = None
        bpos = None
        for pos, ci in list(p.stage.items()):
            if ci is None:
                continue
            if re.sub(r"\s+", "", getattr(ci.card, "name", "") or "") == bnorm:
                bcard, bpos = ci, pos
                break
        if bcard is None or bpos is None:
            g.log("    [放置] 未找到指定名角色，效果中止")
            return
        a = ctx.targets[0]
        g._remove_from_zone(a)
        a.zone = "stage"
        p.stage[bpos] = a
        a.owner = p
        _fire_placed_on_stage(ctx, a, "waitingroom")
        # B → A 的标记（表向き）
        g._remove_from_zone(bcard)
        bcard.zone = "marker"
        bcard.face_down = False
        a.markers.append(bcard)
        ctx.targets = []
        g.log(f"    [放置] {bcard.card.name} 所在枠 → {a.card.name}（{bcard.card.name} 成为其标记）")
        return
    if op == "MoveSelfToOpenPosition":
        # 『このカードを舞台のキャラのいない枠に置く/動かしてよい』（BD/WE35-43 思い出から
        # 登場、TAL/S126-031 同）——自身进舞台空位；非舞台来源按放台处理（触发登场句）
        if ctx.source is None:
            return
        _move(ctx, ctx.source, "stage")
        return
    if op == "MoveToOpenFront":
        # 『このカードを前列のキャラのいない枠に動かしてよい』（RZ/S68-008）——
        # 仅前列(0-2)空位；无可动则效果中止
        if ctx.source is None:
            return
        _ci = ctx.source
        _pos = next((q for q in (0, 1, 2) if p.stage.get(q) is None), None)
        if _pos is None:
            g.log("    [移动] 前列无空位，效果中止")
            return
        _prev = _ci.zone
        g._remove_from_zone(_ci, send_markers=(_prev != "stage"))
        _ci.zone = "stage"
        g.move_to(_ci, "stage", _pos)
        if _prev != "stage":
            _fire_placed_on_stage(ctx, _ci, _prev)
        return
    if op == "Bounce":
        # 弹回手牌：目标返回其拥有者的手牌（HK416 选对方角色回手 / AUG 自回）
        # [NIK-47c] 无 targets 时兜底为**自身回手**（注释声明的 "AUG 自回" 形态：
        #   GFL/SZ11-024 `If InBattle && OnStage { Question { Bounce } }` 无前导 TargetSelf）。
        _bounce_tg = list(ctx.targets) or ([ctx.source] if ctx.source is not None else [])
        for ci in _bounce_tg:
            _move(ctx, ci, "hand")
        ctx.targets = []
        return
    if op == "Revive":
        # 复活：目标（休息室角色）放回其原位置（横置）
        for ci in list(ctx.targets):
            if ci.zone != "waitingroom" and ci.zone != "waiting_room":
                continue
            owner = ci.owner
            g._remove_from_zone(ci)
            pos = ci.retired_from if ci.retired_from is not None and owner.stage[ci.retired_from] is None \
                else g.first_free_stage(owner)
            if pos == -1:
                pos = 0
            ci.zone = "stage"
            ci.state = "rest"
            owner.stage[pos] = ci
            if owner is p:
                _fire_placed_on_stage(ctx, ci, "waitingroom")
            g.log(f"    [复活] {ci.card.name} 返回舞台（位置 {pos}，横置）")
        ctx.targets = []
        return
    if op == "TargetMarkersUnderTargets":
        # 目标 = 目标卡下的全部指示物
        out = []
        for ci in ctx.targets:
            out.extend(ci.markers)
        ctx.targets = out
        return
    if op == "MarkerOtherUnderThis":
        # 批 LANG-5：「他の自分の舞台の『名』1枚を、このカードの下にマーカーとして
        #   表向きに置く」（合体/FUSION 费用与效果，中文池 24 次）。
        #   args: <n> [<cond...>]（条件常被空格拆成多个 args，需 join 回来）。
        #   原先裸 return ⇒ 指示物不会被移到此卡下方。
        if ctx.source is None:
            return
        n = int(args[0]) if args and str(args[0]).isdigit() else 1
        cond = " ".join(str(a) for a in args[1:]).strip()
        pool = [c for c in p.all_stage_chars()
                if c is not ctx.source and (not cond or _eval(ctx, cond, that=c))]
        picked = _choose_cards(ctx, pool, 0, n, prompt="选择作为指示物的角色") if pool else []
        for ci in picked:
            g._remove_from_zone(ci)
            ci.zone = "marker"
            ci.face_down = False
            ctx.source.markers.append(ci)
        return
    if op == "MarkerTargetsUnderSavedTarget_FaceDown":
        # 目标 = 保存目标下的指示物（标记背面）
        out = []
        for ci in ctx.saved_targets:
            out.extend(ci.markers)
        for ci in out:
            ci.facedown = True
        ctx.targets = out
        return
    if op == "MarkerFromWRUnderSavedTarget_FaceDown":
        # 『自分の控え室の…キャラを1枚まで選び、そのキャラの下にマーカーとして裏向きに置く』
        # （KJ8/S123-020）：宿主 = SaveTargets 保存的角色；标记 = 刚从控室选出的卡（ctx.targets）
        host = ctx.saved_targets[0] if ctx.saved_targets else None
        if host is None or host.zone != "stage":
            g.log("    [标记] 未找到宿主角色，效果中止")
            return
        for ci in list(ctx.targets or []):
            if ci.zone != "waiting_room":
                continue
            g._remove_from_zone(ci)
            ci.zone = "marker"
            ci.face_down = True
            host.markers.append(ci)
            g.log(f"    [标记] {ci.card.name} 成为 {host.card.name} 的里向标记")
        ctx.targets = []
        return
    if op == "MarkerFromWRToSelfFaceUp":
        # 『自分の控え室の「名」を1枚まで選び、このカードの下にマーカーとして表向きに置き…』
        # （KJ8/S123-071；表向き = face_down False）
        if ctx.source is None:
            return
        for ci in list(ctx.targets or []):
            if ci.zone != "waiting_room":
                continue
            g._remove_from_zone(ci)
            ci.zone = "marker"
            ci.face_down = False
            ctx.source.markers.append(ci)
            g.log(f"    [标记] {ci.card.name} 成为 {ctx.source.card.name} 的表向标记")
        ctx.targets = []
        return
    if op == "SendMarker" or op == "SendMarkers":
        # 指示物送入目标区（SendMarker <zone>）
        zone = args[0] if args else "WaitingRoom"
        for ci in list(ctx.targets):
            if ci in getattr(ctx.source, "markers", []):
                _move(ctx, ci, zone)
        ctx.targets = []
        return
    if op == "AllPlayersClockToWR":
        # [JP585] 全玩家时钟全部→休息室（STS/W140-062）
        for _pl in (p, g.other(p)):
            for _c in list(getattr(_pl, "clock", None) or []):
                try:
                    _move(ctx, _c, "waitingroom")
                except Exception:
                    pass
        return
    if op == "SendOppStageAbilityCharToMemory":
        # [JP589] 效果版：自分の舞台の『回想』を持つキャラを1枚、思い出にする
        #   （走 `_parse_cost` 段级费用时产出的是本 Step）。
        _pool2 = [c for c in p.all_stage_chars()
                  if c is not ctx.source and _eval(ctx, "HasAbility 回想", that=c)]
        if not _pool2:
            return
        _ch2 = _choose_cards(ctx, _pool2, 1, 1,
                             prompt="选择要送入回忆区的『回想』持有角色")
        for _ci2 in (_ch2 or []):
            _move(ctx, _ci2, "memory")
        return
    if op == "SetXByRevealedSoul":
        # [JP592] Ｘ =「公開されたカードのトリガーアイコンに <icon> があるなら <hi>、ないなら <lo>」
        #   args = [icon, hi, lo]；写入 ctx.x_value（`SetXValue` 同一存放处，见 effects.py:180）。
        try:
            _icon = str(args[0]); _hi = int(args[1]); _lo = int(args[2])
        except Exception:
            return
        _pk = getattr(ctx, "peeked", None) or []
        _has = False
        if _pk:
            _trs = list(getattr(_pk[-1].card, "triggers", None) or [])
            _has = _icon in _trs
        ctx.x_value = _hi if _has else _lo
        return
    if op == "Sunder":
        # 分离指示物：将源卡下指定名字的指示物放到舞台空位
        name = " ".join(args).strip()
        marks = [m for m in getattr(ctx.source, "markers", [])
                 if not name or _nm(m.card.name) == _nm(name)]
        for m in marks:
            ctx.source.markers.remove(m)
            owner = ctx.source.owner
            g._remove_from_zone(m)
            pos = g.first_free_stage(owner)
            if pos == -1:
                pos = 0
            m.zone = "stage"
            m.state = "rest"
            owner.stage[pos] = m
            g.log(f"    [分离] 指示物 {m.card.name} 放置到舞台（位置 {pos}）")
        return
    if op == "StopLoop":
        ctx.loop_stop = True
        return
    if op == "PlayClimax":
        # 将目标/手牌中的 1 张高潮放入高潮区
        pool = ctx.targets if ctx.targets else [c for c in p.hand if c.card.is_climax]
        if pool:
            picked = _choose_cards(ctx, pool, 1, 1, prompt="选择要放置的高潮") if pool else []
            for ci in picked:
                g.move_to(ci, "climaxarea")
                try:
                    from .abilities import refresh_continuous as _rc_climax
                    _rc_climax(ci.owner)
                except Exception:
                    pass
                game = g
                from .abilities import trigger_auto as _ta
                _ta(game, p, "OnClimaxPlay", source=ci, extra={"target": ci},
                    controller=ctx.controller, include_memory=True)
                # [AUD1] 对手视角：「相手のクライマックスが置かれた時」（全池 47 张；此前**无广播**
                #   ⇒ 永不触发）。与上方自身广播同一时点；收集集合走 `_collect_pending` 的
                #   「己方全员」名单（source 是那张 CX，不名单化会退化成只查 CX 自身）。
                _opp = g.other(p)
                _opp_ctrl = (g.controller_p2 if _opp is g.players[1]
                             else getattr(g, "controller_p1", None))
                _ta(game, _opp, "OnOpponentClimaxPlay", source=ci, extra={"target": ci},
                    controller=_opp_ctrl, include_memory=True)
        ctx.targets = []
        return
    if op == "ManualTimingTrigger" or op == "OpponentManualTimingTrigger":
        # 手动触发指定时机（如 OnClimaxPlay / OnSpecificClimaxPlay X）
        when = " ".join(args)
        who = g.other(p) if op == "OpponentManualTimingTrigger" else p
        ctrl = (_ctrl := getattr(ctx.game, "controller_p2", None) if who is g.players[1]
                else getattr(ctx.game, "controller_p1", None))
        from .abilities import trigger_auto as _ta
        _ta(ctx.game, who, when, source=None, controller=ctrl)
        return
    if op == "OpponentView":
        # 对手查看（展示给对手的日志/弹窗）
        opp = g.other(p)
        g.log(f"    [查看] {opp.name} 查看：{' '.join(args)}")
        return
    if op == "TargetSent":
        # 目标 = 刚送入休息室的卡（别名 last_paid_cards）
        ctx.targets = list(getattr(ctx, "last_paid_cards", []))
        return
    if op == "OpponentChooseCharactersFromTargets":
        # 对手从当前目标中选择角色
        opp = g.other(p)
        opp_ctrl = (g.controller_p2 if opp is g.players[1]
                    else getattr(g, "controller_p1", None))
        nmin = int(args[0]) if args and args[0].isdigit() else 1
        nmax = int(args[1]) if len(args) > 1 and args[1].isdigit() else 1
        cond = " ".join(args[2:])
        eligible = [c for c in ctx.targets if not cond or _eval(ctx, cond, that=c)]
        if opp_ctrl is not None:
            picked = opp_ctrl.choose_cards(EffectContext(g, opp, ctx.source, opp_ctrl),
                                           eligible, nmin, nmax, prompt="对方选择角色")
        else:
            picked = eligible[:nmax]
        ctx.targets = picked
        return
    if op == "TempLabel":
        # 批 LANG-10：临时标签（「このカードは手札/『变身』から舞台に置かれた」等状态位）。
        #   标签值记**贴上时的回合号** ⇒ 读取时比对当前回合号即可，无需回合结束清理。
        #   作用对象：优先当前 targets（`TargetSelf`/`ForEachTarget` 之后），否则自身。
        _tl = [str(a) for a in args if a]
        _tgt = list(ctx.targets) or ([ctx.source] if ctx.source is not None else [])
        _turn = int(getattr(g, "turn_count", 0) or 0)
        for _ci in _tgt:
            if _ci is None:
                continue
            _d = _ci.__dict__.setdefault("_temp_labels", {})
            for _name in _tl:
                _d[_name] = _turn
            g.log(f"    [标签] {_ci.card.name} ← {_tl}")
        ctx.targets = []
        return
    if op == "EffectNote":
        # 效果注释（无动作）
        return
    if op == "ExtraCounterStep":
        # BD/WE35-42 白金燐子「あなたが『助太刀』を使った時、このステップの後に
        # 追加のカウンターステップを得る」：置 game 标志，battle 反击步骤循环
        # 检测到后为守方重开追加反击窗口（能力 times_per_turn 在触发层已限次数）
        g.extra_counter_requested = True
        return
    if op in ("HandAction", "HandAction:", "MarkerSelfUnderOther", "SelectableWithTriggerIcon",
              "ResolveInAnyOrder", "ScheduleRepeatingEffect", "ShuffleTime", "DivideXValue",
              "MillBottom", "CopyTraitsFrom", "CopyNamesFromTargets",
              "ChooseAct", "GainChosenEffect", "OpponentChooseNumber", "MoveToFacing",
              "TargetFormerMarkers", "ReorderOpponentsStageToMemory", "AI_BecomeAttacker",
              "LevelUp", "SkipTheBattle", "MessageOpponent", "TargetOwner",
              "OpponentMoveToOpenPosition", "ReverseTargetOrder", "ReduceAllAbilityCost",
              "CannotReceiveXOrMoreDamageFromAutoEffects",
              "CannotRecieveXOrMoreDamageFromAutoEffects", "CounterStep",
              "CardsInAreaLoseAllNames", "SelectableWithTriggerIcon", "SetLevelMax",
              "Requirement", "OpponentView", "OpponentMessage", "ManualTimingTrigger",
              "OpponentManualTimingTrigger",
              # [JP381] ⚠ `RestSelf` **不能**留在这个"无需额外动作"白名单里：它有真实效果实现
              #   （`:4874` → `ctx.source.state = "rest"`），列在这里会在 `_execute_step` 开头
              #   就 `return` ⇒ 全池把 `RestSelf` 当**效果步**的卡**静默失效**
              #   （`_dbg_jp380b.py` 对照实验：同夹具下 `Rest` 生效、`RestSelf` 不生效）。
              #   费用路径不受影响：`PayCost` 的 `RestSelf` 由 `_pay_cost_segment`（`:12452`）处理。
              #   —— 已把该项移出白名单（本批修复）。
              "MoveToOpenPositionWithoutOpponent",
              # [JP382] 同类误列（都是**有实现且解析器会产出**的 op；`grep 'Step("X"' ws/jp_effect.py`
              #   确认产出点：`NarrowToLowestPower`(jp_effect:3437)、`OpponentDiscard`(:3612)、
              #   `ChooseNumber`(:10893)、`CostOptions`(:21119)）—— 一并移出白名单。
              #   其余嫌疑项（`Backup`/`PlayEvent`/`Requirement`/`HandClock`/`ChooseAnyTrait` 等）
              #   在 `ws/jp_effect.py` 里**没有任何产出点** ⇒ 池内无使用者，维持原样（不为无用户
              #   的 op 改动引擎，避免无谓风险）。
              "TargetRestedToPayCost", "ChooseAnyTrait",
              "BecomeNewBattleOpponent", "Backup", "PlayEvent", "*EarlyPlayMemoryBomb",
              "*Check3Add1(Any)", "3000", "}", "MarkerFromMemory",
              "CannotRecieveXOrMoreDamageFromAutoEffects"):
        return  # 已实现/低频简化：无需额外动作
    if op == "SendFromHand":
        # 从手牌送出（SendFromHand <zone> <cond>）
        zone = args[0] if args else "WaitingRoom"
        cond = " ".join(args[1:])
        pool = [c for c in p.hand if not cond or _eval(ctx, cond, that=c)]
        chosen = _choose_cards(ctx, pool, 0, 1, prompt="选择从手牌送出的卡") if pool else []
        for ci in chosen:
            _move(ctx, ci, zone)
        return
    if op == "ShuffleFromWaitingRoom":
        # 将休息室洗回卡组（ShuffleFromWaitingRoom）
        if p.waiting_room:
            for ci in list(p.waiting_room):
                g._remove_from_zone(ci)
                ci.zone = "deck"
                p.deck.append(ci)
            g.shuffle(p)
            g.log(f"    [洗回] {p.name} 将休息室洗回卡组")
        return
    if op == "StockClock":
        # 库存顶 1 张放入时计区（StockClock）
        if p.stock:
            ci = p.stock.pop()
            ci.zone = "clock"
            p.clock.append(ci)
            g.check_level_up(p)
        return
    if op == "InLevel":
        # 条件/标记：此卡在等级区时（命令用法视为通过）
        return
    if op == "OpponentBrainstorm":
        # 对手集中：对手翻 N 张进休息室
        n = _num(ctx, args[0]) if args else 4
        opp = g.other(p)
        flipped = []
        while len(flipped) < n:
            if not opp.deck:
                g.do_refresh(opp)
                if not opp.deck:
                    break
            ci = opp.deck.pop()
            ci.zone = "resolution"
            flipped.append(ci)
        for ci in flipped:
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
        g.log(f"    [集中] {opp.name} 翻 {len(flipped)} 张进休息室")
        return
    if op == "OpponentDiscard":
        # 对手随机弃 N 张手牌
        n = _num(ctx, args[0]) if args else 1
        opp = g.other(p)
        for _ in range(min(n, len(opp.hand))):
            ci = opp.hand[0]
            g.move_to(ci, "waitingroom")
        return
    if op == "SkipToEndPhase":
        ctx.game.skip_to_end_phase = True
        return
    if op == "ChooseAnyTrait":
        # 选择任意特征（从目标卡的特征或常见特征）
        traits = []
        for ci in ctx.targets:
            for tr in ci.card.traits:
                if tr not in traits:
                    traits.append(tr)
        ctx.chosen_trait = traits[0] if traits else ""
        return
    if op == "TargetFacingTargets":
        # 目标 = 面对我方目标卡的所有对方角色
        out = []
        for ci in ctx.targets:
            if ci.zone == "stage":
                pos = _stage_pos_of(p, ci)
                if pos in (0, 1, 2):
                    out.append(g.other(p).stage[FACING[pos]])
        ctx.targets = [c for c in out if c is not None]
        return
    if op == "NarrowToLowestPower":
        if ctx.targets:
            mn = min((c.power for c in ctx.targets), default=0)
            ctx.targets = [c for c in ctx.targets if c.power == mn]
        return
    if op == "NarrowToHighestPower":
        if ctx.targets:
            mx = max((c.power for c in ctx.targets), default=0)
            ctx.targets = [c for c in ctx.targets if c.power == mx]
        return
    if op == "TargetOwner":
        # 目标 = 源卡拥有者（通常配合后续命令；简化为源卡自身）
        if ctx.source is not None:
            ctx.targets = [ctx.source]
        return
    if op == "SendFromWaitingRoom":
        # 从休息室送出（SendFromWaitingRoom <zone> <cond>）
        zone = args[0] if args else "WaitingRoom"
        cond = " ".join(args[1:])
        pool = [c for c in p.waiting_room if not cond or _eval(ctx, cond, that=c)]
        chosen = _choose_cards(ctx, pool, 0, 1, prompt="选择从休息室送出的卡") if pool else []
        for ci in chosen:
            _move(ctx, ci, zone)
        return
    if op == "ResolveInAnyOrder":
        # 任意顺序结算标记（引擎按顺序执行）
        return
    if op == "SendFromLocationToLocation":
        # 区域间移动：SendFromLocationToLocation <from> <to> <n> <cond>
        frm = args[0] if args else "WaitingRoom"
        to = args[1] if len(args) > 1 else "Deck"
        n = _num(ctx, args[2]) if len(args) > 2 else 1
        cond = " ".join(args[3:])
        _ensure_zone_deck(p, frm, g)    # [JP353] 来源是牌库时先补足
        pool = [c for c in _zone_cards(ctx, frm) if not cond or _eval(ctx, cond, that=c)]
        chosen = _choose_cards(ctx, pool, 0, n, prompt=f"选择要从{frm}移入{to}的卡") if pool else []
        for ci in chosen:
            _move(ctx, ci, to)
        return
    if op == "FlipCardsFaceDown":
        for ci in ctx.targets:
            ci.facedown = True
        return
    if op == "TargetRestedToPayCost":
        ctx.targets = list(getattr(ctx, "last_paid_cards", []))
        return
    if op == "ApplyEffectToPlayerUntil":
        # 次の相手のターンの終わりまで、相手は…（如 舞台にいるキャラの【起】を使えない）
        if args and "OpponentCantUseActs" in args:
            g.no_act_target = g.other(p)
            g.log(f"    [效果] 对方（{g.other(p).name}）下个回合不能使用起能力")
        return
    if op == "ChooseCharacterToPlaceMarkersUnder" or op == "ChooseCharacterToPlaceMarkersUnder_FaceDown":
        # 选择 1 个角色，将当前目标作为指示物放到其下
        if ctx.targets:
            picked = _choose_cards(ctx, ctx.targets, 1, 1, prompt="选择放置指示物的角色")
            for ci in picked:
                for m in list(ctx.saved_targets):
                    g._remove_from_zone(m)
                    m.zone = "stage"
                    ci.markers.append(m)
                    if op.endswith("_FaceDown"):
                        m.facedown = True
        ctx.targets = []
        return
    if op == "PowerPerCount":
        # [NIK-85] 按「数量源」每单位加攻（常驻/回合加攻）：
        #   Clock           = 自己时钟张数（あなたのクロックN枚につき）
        #   LevelZone       = 等级区卡数（あなたのレベル置場のカード1枚につき）
        #   DistinctTraitsOwn = 自己舞台角色**不同特征**种数（異なる特徴1つにつき）
        # 与 PerOtherCharCond 同构：cont_mode 写 cont_power，否则写 power_bonus。
        src = args[0] if args else ""
        per = _int_arg(args[1]) if len(args) > 1 else 0        # [R342b] 容忍 +500
        if src == "Clock":
            cnt = len(p.clock or [])
        elif src == "LevelZone":
            cnt = len(p.level or [])
        elif src == "StandingOwn":
            # [NIK-88] 己方竖置角色数（`c.state` 实测："rest" = 横置）
            cnt = sum(1 for c in p.all_stage_chars()
                      if str(getattr(c, "state", "")) != "rest")
        elif src == "RestingOwn":
            cnt = sum(1 for c in p.all_stage_chars()
                      if str(getattr(c, "state", "")) == "rest")
        elif src in ("StandingOther", "RestingOther"):
            # [R342] 「**他の**あなたの【スタンド/レスト】しているキャラ1枚につき」：
            #   池＝己方舞台角色**排除源卡**（`MK/S11-112`、`DC3/WPR-P12`）。
            #   原实现只有 `…Own`（含源卡）⇒ 「他の」在解析时被吞、张数多算自己一张。
            _want_rest = (src == "RestingOther")
            cnt = sum(1 for c in p.all_stage_chars()
                      if c is not ctx.source
                      and (str(getattr(c, "state", "")) == "rest") == _want_rest)
        elif src == "StandingOpp":
            cnt = sum(1 for c in g.other(p).all_stage_chars()
                      if str(getattr(c, "state", "")) != "rest")
        elif src.startswith("WaitingRoomName:"):
            # [NIK-88] 自己休息室指定名卡数（IM/S07-107）
            _pcn_nm = _rsub(r"\s+", "", src[len("WaitingRoomName:"):])
            cnt = sum(1 for ci in (p.waiting_room or [])
                      if _rsub(r"\s+", "", (ci.card.name or "")) == _pcn_nm)
        elif src.startswith("OppStageName:"):
            # [NIK-88] 对方舞台指定名角色数（LB/W02-106）
            _pcn_nm2 = _rsub(r"\s+", "", src[len("OppStageName:"):])
            cnt = sum(1 for c in g.other(p).all_stage_chars()
                      if _rsub(r"\s+", "", (c.card.name or "")) == _pcn_nm2)
        elif src == "DistinctTraitsOwn":
            _tr = set()
            for _c in p.all_stage_chars():
                for _t in (getattr(_c.card, "traits", None) or []):
                    _tr.add(_t)
            cnt = len(_tr)
        else:
            cnt = 0
        # [JP235] `毎N単位`：第 3 参为「每几个算一份」（省略或 1 时与旧行为**完全等价**）——
        #   SY/WE09-29「異なる特徴**2つ**につき、パワーを+500」
        _pcn_step = 1
        if len(args) > 2 and str(args[2]).isdigit() and int(args[2]) > 1:
            _pcn_step = int(args[2])
        if _pcn_step > 1:
            cnt = cnt // _pcn_step
        if ctx.source is not None:
            if ctx.cont_mode:
                ctx.source.cont_power += cnt * per
            else:
                ctx.source.power_bonus += cnt * per
        return
    if op == "RestAllPlayersChars":
        # [NIK-90] 所有玩家的舞台角色全部横置（THP/S130-P24；宣言后把全场横置）
        for _pl in (p, g.other(p)):
            for _ci in _pl.all_stage_chars():
                _ci.state = "rest"
        return
    if op == "PerOtherCharCond":
        # 他のあなたの<条件>キャラ1枚につき、このカードのパワーを+N（常驻/回合加攻）
        # 可选第 3 参数 level：每张同时加等级（レベル置場の《X》キャラ1枚につきレベル+N）
        cond = args[0] if args else "Any"
        power = _int_arg(args[1]) if len(args) > 1 else 0      # [R342b] 容忍 +500
        level = _int_arg(args[2]) if len(args) > 2 else 0
        cnt = sum(1 for c in p.all_stage_chars()
                  if c is not ctx.source and _eval(ctx, cond, that=c))
        if ctx.source is not None:
            if ctx.cont_mode:
                ctx.source.cont_power += cnt * power
                if level:
                    ctx.source.cont_level += cnt * level     # [NIK-101] cont 专用
            else:
                ctx.source.power_bonus += cnt * power
                if level:
                    ctx.source.level_bonus += cnt * level
        return
    if op == "PerOpponentCharCond":
        # 相手の<条件>キャラ1枚につき、このカードのパワーを+N（数对方舞台角色）
        cond = args[0] if args else "Any"
        power = _int_arg(args[1]) if len(args) > 1 else 0      # [R342b] 容忍 +500
        opp = g.other(p)
        if cond == "BackStage":
            # 相手の後列のキャラ（对方后排专用计数，237 SMP/W60-T16）
            cnt = sum(1 for c in opp.all_stage_chars()
                      if c.zone == "stage" and c in [opp.stage[3], opp.stage[4]])
        else:
            cnt = sum(1 for c in opp.all_stage_chars() if _eval(ctx, cond, that=c))
        if ctx.source is not None:
            if ctx.cont_mode:
                ctx.source.cont_power += cnt * power
            else:
                ctx.source.power_bonus += cnt * power
        return
    if op == "PerLevelZoneNameCond":
        # あなたのレベル置場の「名」1枚につき、このカードのパワーを+N（RZ/SE35-45/46/48 経験）
        name = re.sub(r"\s+", "", (args[0] if args else ""))
        power = _int_arg(args[1]) if len(args) > 1 else 0      # [R342b] 容忍 +500
        cnt = sum(1 for ci in (p.level or [])
                  if name and re.sub(r"\s+", "", (ci.card.name or "")) == name)
        if ctx.source is not None:
            if ctx.cont_mode:
                ctx.source.cont_power += cnt * power
            else:
                ctx.source.power_bonus += cnt * power
        return
    if op == "PerMemoryNameCond":
        # あなたの思い出置場の「名」1枚につき、このカードのパワーを+N（AMG/W121-015 記憶）
        name = re.sub(r"\s+", "", (args[0] if args else ""))
        power = _int_arg(args[1]) if len(args) > 1 else 0      # [R342b] 容忍 +500
        cnt = sum(1 for ci in (p.memory or [])
                  if name and re.sub(r"\s+", "", (ci.card.name or "")) == name)
        if ctx.source is not None:
            if ctx.cont_mode:
                ctx.source.cont_power += cnt * power
            else:
                ctx.source.power_bonus += cnt * power
        return
    if op == "GainPower":
        n = _num(ctx, args[0]) if args else 0
        targets = ctx.targets if ctx.targets else ([ctx.source] if ctx.source is not None else [])
        _opp = _opp_ttl_of(ctx)
        for ci in targets:
            if ci.is_character:
                if ctx.cont_mode:
                    ci.cont_power += n
                elif _opp:
                    ci.power_opp_bonus += n
                    ci._opp_bonus_ttl = max(getattr(ci, "_opp_bonus_ttl", 0), _opp)
                else:
                    ci.power_bonus += n
        return
    if op == "LosePower":
        # 减力量（一回合；与 GainPower 对称；跨回句同理进 opp 栏位）
        # [NIK-98] 参数取**绝对值**：本 op 自己做减法，若解析产物带负号
        #   （`LosePower ["-1500"]`，见 jp_effect 5 处旧模板）会双重取负 ⇒ **加攻**。
        n = abs(_num(ctx, args[0])) if args else 0
        targets = ctx.targets if ctx.targets else ([ctx.source] if ctx.source is not None else [])
        _opp = _opp_ttl_of(ctx)
        for ci in targets:
            if ci.is_character:
                if ctx.cont_mode:
                    ci.cont_power -= n
                elif _opp:
                    ci.power_opp_bonus -= n
                    ci._opp_bonus_ttl = max(getattr(ci, "_opp_bonus_ttl", 0), _opp)
                else:
                    ci.power_bonus -= n
        return
    if op == "GainSoul":
        n = _num(ctx, args[0]) if args else 0
        targets = ctx.targets if ctx.targets else ([ctx.source] if ctx.source is not None else [])
        _opp = _opp_ttl_of(ctx)
        for ci in targets:
            if ci.is_character:
                if ctx.cont_mode:
                    ci.cont_soul += n
                elif _opp:
                    ci.soul_opp_bonus += n
                    ci._opp_bonus_ttl = max(getattr(ci, "_opp_bonus_ttl", 0), _opp)
                else:
                    ci.soul_bonus += n
        return
    if op == "GainLevel":
        n = _num(ctx, args[0]) if args else 0
        _opp = _opp_ttl_of(ctx)
        for ci in ctx.targets:
            if ci.is_character:
                if ctx.cont_mode:
                    # [NIK-101] cont 分支走 cont_level（每轮由 refresh_continuous 重算）；
                    #   写 level_bonus 会在结算末尾被 refresh 清零（DCT/S86-006）。
                    ci.cont_level += n
                elif _opp:
                    ci.level_opp_bonus += n
                    ci._opp_bonus_ttl = max(getattr(ci, "_opp_bonus_ttl", 0), _opp)
                else:
                    ci.level_bonus += n
        return
    if op == "LoseSoul":
        n = abs(_num(ctx, args[0])) if args else 0      # [NIK-98] 同上：本 op 自己减
        _opp = _opp_ttl_of(ctx)
        for ci in ctx.targets:
            if ci.is_character:
                if _opp:
                    ci.soul_opp_bonus -= n
                    ci._opp_bonus_ttl = max(getattr(ci, "_opp_bonus_ttl", 0), _opp)
                else:
                    ci.soul_bonus -= n
        return
    if op == "LoseLevel":
        n = abs(_num(ctx, args[0])) if args else 0      # [NIK-98] 同上：本 op 自己减
        _opp = _opp_ttl_of(ctx)
        for ci in ctx.targets:
            if ci.is_character:
                if ctx.cont_mode:
                    ci.cont_level -= n              # [NIK-101] cont 专用
                elif _opp:
                    ci.level_opp_bonus -= n
                    ci._opp_bonus_ttl = max(getattr(ci, "_opp_bonus_ttl", 0), _opp)
                else:
                    ci.level_bonus -= n
        return
    if op == "GainTrait":
        tr = " ".join(args)
        for ci in (ctx.targets or ([ctx.source] if ctx.source is not None else [])):
            if tr and tr not in ci.card.traits:
                ci.card.traits.append(tr)
        return
    if op in ("LoseTrait", "RemoveTrait"):
        tr = " ".join(args)
        # [JP379] 与 `ChooseTargetLoseTrait` 同口径：**per-instance 临时失去**（`_lost_traits`，
        #   回合切换由 `battle.py` 的 `_ci._lost_traits = []` 清空）。原实现直接
        #   `ci.card.traits.remove(tr)` —— 那是 **Card 级共享数据**：会污染同名卡、回合结束不恢复
        #   （= 永久失特征），且与 `_trait_has` 的读取口径（扣 `_lost_traits`）**不一致**
        #   （OS08/R08-028 实测：走 `_trait_has` 的判定看不到失去）。
        for ci in (ctx.targets or ([ctx.source] if ctx.source is not None else [])):
            _lost = getattr(ci, "_lost_traits", None)
            if _lost is None:
                _lost = []
                ci._lost_traits = _lost
            if tr in (ci.card.traits or []) and tr not in _lost:
                _lost.append(tr)
        return
    if op == "GainName":
        # 获得名字：此卡额外视为该名字（NameEquals/NameContains 命中）
        nm = " ".join(args).strip()
        if nm and ctx.source is not None and nm not in ctx.source.extra_names:
            ctx.source.extra_names.append(nm)
        return
    if op == "GainNameTarget":
        # 给当前目标卡加名字（群体改名，238 SMP/W60-036）
        nm = " ".join(args).strip()
        if nm:
            for ci in ctx.targets:
                if nm not in ci.extra_names:
                    ci.extra_names.append(nm)
        return
    if op == "LoseChosenTrait":
        # 相手のキャラすべては、そのターン中、選んだ特徴をすべて失う（548 W137-092）
        tr = getattr(ctx, "chosen_trait", "") or ""
        if tr:
            for ci in ctx.targets:
                if tr in ci.card.traits:
                    ci.card.traits.remove(tr)
        return
    if op == "OpponentMemoryFlipDown":
        # 相手の思い出置場の表向きのカード1枚選び、裏向きにしてよい（337 S76-050；
        # ターンの終わりに表向きにする时机样式级简化）
        pool = [c for c in g.other(p).memory if not getattr(c, "face_down", False)]
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 0, 1,
                               prompt="选择要翻面的对方回忆区卡（可不选）") if pool else []
        for ci in picked:
            ci.face_down = True
        return
    if op == "RevealedCardToMarkerFaceUp":
        # 公開したカードをこのカードの下にマーカーとして表向きに置いてよい（371 ALL/S90-072）
        lr = getattr(ctx, "last_revealed", None)
        if lr is None or ctx.source is None:
            return
        if lr in p.deck:
            p.deck.remove(lr)
        lr.zone = "marker"
        lr.face_down = False
        ctx.source.markers.append(lr)
        return
    if op == "ExtraTriggerCheck":
        # そのアタック中、トリガーステップにトリガーチェックをN回行う（541 ALL/S127-002 等）
        # args[0] = 总次数 N（缺省 2）；额外次数 = N - 1（触发步骤本身有 1 次）
        _n_etc = 2
        if args and str(args[0]).isdigit():
            _n_etc = int(args[0])
        # 注意：`game` 是本函数 466 行条件分支里赋值的局部名，此处须用 g（ctx.game）
        g.extra_trigger_pending = True
        g.extra_trigger_checks = (getattr(g, "extra_trigger_checks", 0)
                                  + max(0, _n_etc - 1))
        return
    if op == "DeckPeekArrange":
        # 自分の山札を上からN枚まで見て、山札の上に好きな順番で置く（548 W137-040 等；
        # args 0 = 对 ctx.peeked 当前检视集排序放回）
        n = _num(ctx, args[0]) if args else 1
        _own_top_arange(ctx, n)
        return
    if op == "OpponentDeclareRevealPlace":
        # BD/WE35-18 等：相手は0か1か2か3を宣言 → 公开己方牌库顶1张，
        # 等级==宣言且为角色 → 放舞台空位；否则放回牌库顶
        opp = g.other(p)
        oppc = getattr(g, "controller_p2" if opp is g.players[1] else "controller_p1", None)
        declared = 0
        if oppc is not None and getattr(oppc, "choose_number", None) is not None:
            try:
                declared = oppc.choose_number(0, 3)
            except Exception:
                declared = 0
        if not isinstance(declared, int) or not (0 <= declared <= 3):
            declared = 0
        if not p.deck:
            g.do_refresh(p)
        if p.deck:
            ci = p.deck.pop()
            ci.zone = "resolution"
            _reveal_cards_ui(ctx, "%s 宣言 %d：公开牌库顶" % (opp.name, declared), [ci])
            g.log(f"    [宣言] {opp.name} 宣言 {declared}：公开 {ci.card.name}（Lv{effective_card_level(ci.card)}）")
            hit = (not ci.card.is_climax) and ci.card.is_character \
                and (ci.card.level or 0) == declared
            if hit:
                pos = g.first_free_stage(p)
                if pos >= 0:
                    p.stage[pos] = ci
                    ci.zone = "stage"
                    ci.state = "rest"
                    _fire_placed_on_stage(ctx, ci, "declare")
                else:
                    ci.zone = "waitingroom"
                    p.waiting_room.append(ci)
            else:
                ci.zone = "deck"
                p.deck.append(ci)
        return
    if op == "OppDeclareMillDraw":
        # [JP228] IAS/S61-P01・PRD/W100-P02：
        #   相手は0か1(か2)を宣言する → あなたは自分の山札の上から1枚を控え室に置き、
        #   そのカードが相手の宣言したレベルのカードなら、あなたはＸ枚まで引く（Ｘ＝宣言数＋bonus）
        # ⚠ 抽牌数由本 op 自行消费（不走 X 求值）：宣言发生在效果执行途中，
        #   而 core 的 SetXValue 前置（若发生）会早于宣言 ⇒ 用 X 会取到旧值。
        maxd = 3
        try:
            maxd = int(args[0]) if args else 3
        except (TypeError, ValueError):
            maxd = 3
        bonus = 0
        try:
            bonus = int(args[1]) if len(args) > 1 else 0
        except (TypeError, ValueError):
            bonus = 0
        opp = g.other(p)
        oppc = getattr(g, "controller_p2" if opp is g.players[1] else "controller_p1", None)
        declared = 0
        if oppc is not None and getattr(oppc, "choose_number", None) is not None:
            try:
                declared = oppc.choose_number(0, maxd)
            except Exception:
                declared = 0
        if not isinstance(declared, int) or not (0 <= declared <= maxd):
            declared = 0
        ctx.x_value = declared
        try:
            p._opp_declared = declared
        except Exception:
            pass
        if not p.deck:
            g.do_refresh(p)
        if p.deck:
            ci = p.deck.pop()
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            lv = effective_card_level(ci.card)
            _reveal_cards_ui(ctx, "%s 宣言 %d：磨入卡" % (opp.name, declared), [ci])
            g.log(f"    [宣言] {opp.name} 宣言 {declared}：磨入 {ci.card.name}（Lv{lv}）")
            if lv == declared:
                execute(ctx, [Step("DrawCard", [str(declared + bonus)])])
        return
    if op == "DeckPickToHandRestBottom":
        # 「…見て、カードをM枚まで選び、手札に加え、残りを山札の下に好きな順番」）
        see = int(args[0]) if args and args[0].isdigit() else 2
        keep = int(args[1]) if len(args) > 1 and args[1].isdigit() else 1
        pool = _deck_top_cards(p, see)
        if not pool:
            return
        _reveal_cards_ui(ctx, "查看山札上 %d 张" % see, list(reversed(pool)))
        picked = []
        ctrl = ctx.controller
        if getattr(ctrl, "is_human", False):
            try:
                picked = _choose_cards(ctx, pool, 0, keep,
                                       prompt="选择要加入手牌的卡（至多 %d 张，其余放回牌库底）" % keep)
            except Exception:
                picked = []
        else:
            picked = pool[-keep:] if keep > 0 else []
        for ci in picked:
            g._remove_from_zone(ci)
            ci.zone = "hand"
            p.hand.append(ci)
        rest = [c for c in pool if c not in picked]
        for ci in reversed(rest):
            g._remove_from_zone(ci)
            ci.zone = "deck"
            p.deck.insert(0, ci)   # index 0 = 牌库底
        ctx.peeked = []
        ctx.targets = []
        return
    if op == "StandAllOpponentChars":
        # 相手のキャラすべてをスタンドする（BD/W47-036 等）
        for ci in g.other(p).all_stage_chars():
            ci.state = "stand"
        return
    if op == "ClockTopNToWR":
        # 自分のクロックの上から X 枚までを控え室に置く（X = 当前 X 值）
        n = ctx.x_value
        for _ in range(n):
            if not p.clock:
                break
            ci = p.clock.pop(0)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
        g.check_level_up(p)
        return
    if op == "DeckTopToClockBottom":
        # 自分の山札の上から1枚をクロック置場の下に置く（BD/W63-027 等）
        if not p.deck:
            g.do_refresh(p)
        if p.deck:
            ci = list.pop(p.deck)      # 绕过归零 hook：时钟进卡后仲裁 升级×刷新 顺序
            ci.zone = "clock"
            p.clock.insert(0, ci)
            g._arbitrate_clock_level_refresh(p)
        return
    if op == "SwapHandClockWithTrait":
        # 手札のカードとクロック置場の《X》のキャラを1枚ずつ入れ替え（BD/W73-045 等）
        cond = " ".join(args)
        cpool = [c for c in p.clock if not cond or _eval(ctx, cond, that=c)]
        if not p.hand or not cpool:
            return
        hd = _choose_cards(ctx, list(p.hand), 1, 1, prompt="选择要交换的手牌") if p.hand else []
        cl = _choose_cards(ctx, cpool, 1, 1, prompt="选择要交换的时钟区角色") if cpool else []
        if hd and cl:
            a, b = hd[0], cl[0]
            p.hand.remove(a)
            p.clock.remove(b)
            a.zone = "clock"
            p.clock.append(a)
            b.zone = "hand"
            p.hand.append(b)
            g.log(f"    [入れ替え] 手牌 {a.card.name} <-> 时钟 {b.card.name}")
        return
    if op == "MoveOpponentToEmptySlot":
        # 相手のキャラを相手舞台の空き枠へ移動（BD/W73-014 等）
        # [P3d2] 本分支是**先遇**实现，遮蔽了下方同名分支（L3494，带
        #   `_facing_move_blocked` 守卫的那条）⇒ 该守卫此前从未执行、
        #   FacingCharCantMove 实为死标（`_probe_p3d_sem.py` C 段实测）。
        #   此处补同族守卫使既有标记生效（日志措辞照 L3494）；下方重复分支
        #   保持原样未删，避免改动其它语义。
        if not ctx.targets:
            return
        ci = ctx.targets[0]
        owner = ci.owner
        if owner is None or ci.zone != "stage":
            return
        if _facing_move_blocked(ctx, ci):
            g.log(f"    [防护] {ci.card.name} 因正面的阻挡卡不能被移动")
            ctx.targets = []
            return
        empty = next((pos for pos in (0, 1, 2, 3, 4) if owner.stage.get(pos) is None), None)
        if empty is None:
            return
        old = next((pos for pos, c in owner.stage.items() if c is ci), None)
        if old is not None:
            owner.stage[old] = None
        owner.stage[empty] = ci
        g.log(f"    [移动] {ci.card.name} -> 对方舞台 {empty} 号空位")
        return
    if op == "StockShuffle":
        # そのストックをシャッフルする（BD/W73-002 等：ストック検索後洗牌）
        # 注：g.shuffle 只洗牌组（player.deck），ストック需直接 rng.shuffle
        g.rng.shuffle(p.stock)
        g.log(f"    [洗牌] {p.name} 洗切费用区")
        return
    if op == "BurnPerMilledEventOrSoul":
        # 磨入カード中「イベントかトリガーアイコンにsoul.gif」卡 1 枚につき N 傷害（UMA/W134-074 等：
        # 逐张 deal_damage以保留单独ダメージキャンセル判定）
        nn = int(args[0]) if args and str(args[0]).isdigit() else 1
        for c in (getattr(ctx, "milled_cards", None) or []):
            is_ev = getattr(c.card, "card_type", "") == "event"
            has_soul = any(str(t).lower() == "soul"
                         for t in (getattr(c.card, "triggers", None) or []))
            if is_ev or has_soul:
                if g.game_over():
                    break
                g.deal_damage(g.other(p), nn, ctx.source, effect=True, cancel_need=_dmg_cancel_need(ctx))   # [P4d]
        return
    if op == "BurnPerMilledAlarmOrEvent":
        # 磨入卡中『アラーム』持ちカードかイベント 1 枚につき相手に 1 伤害（BD/W73-027 等）
        cnt = sum(1 for c in (getattr(ctx, "milled_cards", None) or [])
                  if "アラーム" in (getattr(c.card, "text", "") or "")
                  or getattr(c.card, "card_type", "") == "event")
        for _ in range(cnt):
            if g.game_over():
                break
            g.deal_damage(g.other(p), 1, ctx.source, effect=True, cancel_need=_dmg_cancel_need(ctx))   # [P4d]
        return
    if op == "LevelCardToStageSwapMarkers":
        # レベル置場の「名」→舞台のマーカー持ち「名」の枠 + マーカー移動 + 元卡→レベル置場（541 ALL/S127-088）
        lv_name = args[0] if args else ""
        st_name = args[1] if len(args) > 1 else ""
        lc = next((c for c in p.level if _nm(c.card.name) == _nm(lv_name)), None)
        sc = next((c for c in p.all_stage_chars()
                   if _nm(c.card.name) == _nm(st_name) and c.markers), None)
        if lc is None or sc is None:
            return
        pos = next((x for x, c in p.stage.items() if c is sc), None)
        g._remove_from_zone(lc)
        lc.zone = "stage"
        if pos is not None:
            p.stage[pos] = lc
            _fire_placed_on_stage(ctx, lc, "level")
        for mk in list(sc.markers):
            sc.markers.remove(mk)
            mk.zone = "marker"
            lc.markers.append(mk)
        g._remove_from_zone(sc)
        sc.zone = "level"
        p.level.append(sc)
        return
    if op == "LevelNamedSwapSelf":
        # レベル置場の「名」とこのカードを入れ替える（541 ALL/S127-082 起）
        nm = " ".join(args)
        lc = next((c for c in p.level if _nm(c.card.name) == _nm(nm)), None)
        if lc is None or ctx.source is None:
            return
        g._remove_from_zone(lc)
        lc.zone = "stage"
        pos = next((x for x, c in p.stage.items() if c is ctx.source), None)
        if pos is not None:
            p.stage[pos] = lc
            _fire_placed_on_stage(ctx, lc, "level")
        g._remove_from_zone(ctx.source)
        ctx.source.zone = "level"
        p.level.append(ctx.source)
        return
    if op == "DeckBottomToWR":
        # 自分の山札の下からN枚を控え室に置く（541 ALL/S127-095；牌底=列表头）
        n = _num(ctx, args[0]) if args else 1
        for _ in range(n):
            if not p.deck:
                g.do_refresh(p)
                if not p.deck:
                    break
            ci = p.deck.pop(0)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            ctx.milled_cards.append(ci)
        return
    if op == "InheritMarkers":
        # 継承：他の己方登场时，此卡+マーカー1枚まで→新卡下，残りマーカー→控室（548 W137-041/045）
        tgt = ctx.extra_target
        if ctx.source is None or tgt is None:
            return
        src = ctx.source
        g._remove_from_zone(src)
        src.zone = "marker"
        tgt.markers.append(src)
        picked = (_choose_cards(ctx, list(src.markers), 0, 1,
                                prompt="継承：选择要随卡转移的标记（可不选）")
                  if src.markers else [])
        for mk in list(src.markers):
            if mk in picked:
                tgt.markers.append(mk)
            else:
                mk.zone = "waitingroom"
                p.waiting_room.append(mk)
        src.markers = _MarkerList(src)   # [AUD1-A] 清空可以，但别脱钩（钩子=_MarkerList）
        return
    if op == "CardAndMarkersToSelfMarkers":
        # 自分の「名」1枚(まで)選び、そのカードの下のマーカーすべてとそのカードを自身の下に
        # マーカーとして置く（GIM/W124-078 段1）：目标(解析层已选入 ctx.targets) 连同其名下
        # 全部标记整体移为源卡标记（表向き、顺序近似保持）
        if ctx.source is None or not ctx.targets:
            return
        src = ctx.source
        for ci in list(ctx.targets):
            for mk in list(getattr(ci, "markers", None) or []):
                g._remove_from_zone(mk)
                mk.zone = "marker"
                mk.face_down = False
                src.markers.append(mk)
            ci.markers = _MarkerList(ci)
            g._remove_from_zone(ci)
            ci.zone = "marker"
            ci.face_down = False
            src.markers.append(ci)
        g.log(f"    [标记] {src.card.name} 名下新增 {len(ctx.targets)} 张卡及其标记（整体迁移）")
        return
    if op == "PerMyCharNameContains":
        # 他のあなたのカード名に「名」を含むキャラ1枚につき、このカードのパワーを+N（238 W60-019）
        sub = args[0] if args else ""
        power = _int_arg(args[1]) if len(args) > 1 else 0      # [R342b] 容忍 +500
        cnt = sum(1 for c in p.all_stage_chars()
                  if c is not ctx.source and sub and sub in c.card.name)
        if ctx.source is not None:
            if ctx.cont_mode:
                ctx.source.cont_power += cnt * power
            else:
                ctx.source.power_bonus += cnt * power
        return
    if op == "GainColor":
        # 获得颜色：此卡额外视为该颜色（IsColor 命中）
        col = " ".join(args).strip()
        if col and ctx.source is not None:
            want = col.lower()
            if all((c or "").lower() != want for c in ctx.source.extra_colors):
                ctx.source.extra_colors.append(col)
        return
    if op == "GainContColor":
        # cont 区域色授予（「あなたの控え室のこのカードは赤と青を得る」，IMC/W43-002 等）：
        # 写入 per-instance _cont_colors，refresh_continuous 每回合按 cont 源重算
        # （源离场/条件消失自动失效；IsColor 判定合并，不动 extra_colors 既有语义）
        col = " ".join(args).strip()
        if col and ctx.source is not None:
            cc = list(getattr(ctx.source, "_cont_colors", None) or [])
            if col not in cc:
                cc.append(col)
            ctx.source._cont_colors = cc
        return
    if op == "NoAttackPlayedCharThisTurn":
        # そのターンのアタックフェイズ中に舞台に置かれたあなたのキャラは、そのターン中、
        # アタックできない（IMC/WE51-12 光の在り処 尾段）：标 p 本回合登场角色不可攻，
        # battle._attack_phase 对 played_this_turn 的攻击者拦截（回合切换清除）
        p._no_attack_played_this_turn = True
        return
    if op == "AttackLimitSelfThisTurn":
        # そのターン中、あなたはN回目以降のアタックができない（OVL/S99-036、PJS/S91-011、
        # THP/S130-090 等）：本回合攻击总次数上限 = N-1（battle._attack_phase 读取；
        # 每回合攻击阶段开始时清除）。官方每回合攻击无上限，仅此类效果限制。
        n = _num(ctx, args[0]) if args else 4
        p._attack_limit_this_turn = max(1, n - 1)
        g.log(f"    [限制] {p.name} 本回合攻击次数上限 {p._attack_limit_this_turn} 次")
        return
    if op == "PayCost":
        # PayCost N { body }  |  PayCost Discard N Any|cond { body } | PayCost Clock ...
        # 'PayCost A OR B' = 二选一费用（CostOptions 已让玩家选择）
        # [P8d] 解析层给"可选费用"（卡文「コストを払ってよい。そうしたら」）加的标记：
        #   先取出并**从 args 过滤**，避免污染 _pay_cost_segment 的分段与 _pay_extra_feasible 的池检查。
        _pay_optional = any(str(_a) == "OptionalPay" for _a in args)
        if _pay_optional:
            args = [_a for _a in args if str(_a) != "OptionalPay"]
        if "OR" in args:
            idx = args.index("OR")
            choice = getattr(ctx, "cost_option_choice", 0)
            args = list(args[:idx]) if choice == 0 else list(args[idx + 1:])
        if args and args[0].isdigit():
            n = int(args[0])
            ctrl = ctx.controller
            # 指示物可代付费用：① 源卡带 CanSendMarkers* 标记；② 己方场上有
            # MarkerAsStockCost 卡（「このカードの下のマーカー1枚をストック1枚の
            # かわりに…置いてよい」）——库存不足时用代付卡 marker 补
            markers_ok = False
            marker_donors: list = []
            if ctx.source is not None and len(p.stock) < n:
                if any(getattr(st, "op", "").startswith("CanSendMarkers")
                       or getattr(st, "op", "").startswith("CanSendMarker")
                       for st in ctx.source.extra_abilities):
                    marker_donors.append(ctx.source)
                for _ci in p.all_stage_chars():
                    if _ci is ctx.source:
                        continue
                    _has = any(
                        "MarkerAsStockCost" in (getattr(a, "tags", None) or [])
                        for a in getattr(_ci.card, "abilities", None) or [])
                    if _has and getattr(_ci, "markers", None):
                        marker_donors.append(_ci)
                markers_ok = bool(marker_donors)
            if n > 0 and getattr(ctrl, "is_human", False) and len(p.stock) < n and not markers_ok:
                g.log(f"    [效果] {p.name} 费用不足（{len(p.stock)}/{n}），效果不发动")
                _pay_fail(ctx, st, depth)   # [P4b]
                return
            if n > 0 and not getattr(ctrl, "is_human", False) and len(p.stock) < n and not markers_ok:
                # AI：可选费用效果，库存不足时明确选择不发动（而非“尝试支付失败”）
                g.log(f"    [效果] {p.name} 费用不足（{len(p.stock)}/{n}），选择不发动")
                _pay_fail(ctx, st, depth)   # [P4b]
                return
            # 询问支付前先预检额外费用段（Discard 手牌/舞台送 WR/时钟等池充足与否）——
            # 不可行则不询问、不扣库存（IMC/WE51-65 リプレイ (1)+弃3蓝 等场景）
            if n > 0 and not _pay_extra_feasible(ctx, list(args[1:])):
                g.log(f"    [效果] {p.name} 额外费用无法满足（手牌/舞台不足），效果不发动")
                _pay_fail(ctx, st, depth)   # [P4b]
                return
            # コスト代用 3（CostSubstitute1to2 族，2026-09）：RZ/S132-073 キリタカ 等
            # 『…の【自】のコストを払う時、手札のこのカードを、ストック1枚かストック2枚の
            # かわりに控え室に置いてよい』——费用源名匹配且本次库存费 1..2 时可用手牌该卡替代。
            if n > 0 and ctx.source is not None:
                _ss = _hand_stock_sub(p, re.sub(r"\s+", "", ctx.source.card.name or ""), n)
                if _ss is not None:
                    _use = False
                    if getattr(ctrl, "is_human", False) and getattr(ctrl, "ask_yes_no", None) is not None:
                        try:
                            _use = ctrl.ask_yes_no(
                                ctx, f"支付费用：用手牌的 {_ss.card.name} 代替支付 {n} 费"
                                     f"（{_ss.card.name} 送入休息室）？")
                        except Exception:
                            _use = False
                    elif not getattr(ctrl, "is_human", False):
                        _use = True
                    if _use:
                        g._remove_from_zone(_ss)
                        _ss.zone = "waitingroom"
                        p.waiting_room.append(_ss)
                        g.log(f"    [费用替代] {_ss.card.name} 代替支付 {n} 费（送休息室）")
                        n = 0
            if n > 0 and getattr(ctrl, "is_human", False) and not _ask(ctx, f"确认支付 {n} 费用以发动效果？"):
                g.log(f"    [效果] {p.name} 拒绝支付 {n} 费，效果不发动")
                _pay_fail(ctx, st, depth)   # [P4b]
                return
            paid = 0
            if markers_ok and len(p.stock) < n:
                # 询问玩家分配：库存支付多少，指示物补多少
                short = n - len(p.stock)
                if getattr(ctrl, "is_human", False) and ctx.source.markers:
                    mk = getattr(ctrl, "choose_number", None)
                    if mk is not None:
                        try:
                            from_stock = mk(len(p.stock))
                            if isinstance(from_stock, int):
                                from_stock = max(0, min(len(p.stock), from_stock))
                                paid = from_stock + (n - from_stock)
                                for _ in range(from_stock):
                                    if p.stock:
                                        ci = p.stock.pop()
                                        ci.zone = "waitingroom"
                                        p.waiting_room.append(ci)
                                        ctx.game.log(f"    [移动] {ci.card.name}: stock -> waitingroom（支付费用）")
                                for _ in range(n - from_stock):
                                    if ctx.source.markers:
                                        m = ctx.source.markers.pop(0)
                                        g._remove_from_zone(m)
                                        m.zone = "waitingroom"
                                        p.waiting_room.append(m)
                                paid = n
                        except Exception:
                            paid = 0
                if paid < n:
                    # 兜底：先库存后指示物（源卡 marker，再 MarkerAsStockCost 代付卡）
                    while paid < n and p.stock:
                        ci = p.stock.pop()
                        ci.zone = "waitingroom"
                        p.waiting_room.append(ci)
                        ctx.game.log(f"    [移动] {ci.card.name}: stock -> waitingroom（支付费用）")
                        paid += 1
                    while paid < n and ctx.source is not None and ctx.source.markers:
                        m = ctx.source.markers.pop(0)
                        g._remove_from_zone(m)
                        m.zone = "waitingroom"
                        p.waiting_room.append(m)
                        paid += 1
                    for _dn in marker_donors:
                        while paid < n and _dn.markers:
                            m = _dn.markers.pop(0)
                            g._remove_from_zone(m)
                            m.zone = "waitingroom"
                            p.waiting_room.append(m)
                            paid += 1
            else:
                paid = n if g.pay_stock(p, n) else 0
            if paid >= n:
                # extra cost actions after the number: e.g. 'Discard 1 Any Rest 1 Other'
                # parse them as a sequence of segments until empty or failure
                extra_ok = True
                rem = list(args[1:])
                while rem:
                    rem, ok = _pay_cost_segment(ctx, rem)
                    if not ok:
                        extra_ok = False
                        break
                if extra_ok:
                    ctx.cost_paid = True
                    _pay_done_go(ctx, st, depth)
                else:
                    _pay_fail(ctx, st, depth)   # [P4b]
                    g.log(f"    [效果] {p.name} 额外费用无法支付，效果不发动")
            else:
                _pay_fail(ctx, st, depth)   # [P4b]
                g.log(f"    [效果] {p.name} 费用不足（{len(p.stock)}/{n}），效果不发动")
            return
        # [P8d] 卡文「あなたはコストを払ってよい。そうしたら、…」的可选费用（args 带 OptionalPay）：
        #   纯 token 费用（含下面 `args[0] in ("Discard", "Send", …)` 的特殊费用分支）此前无人询问
        #   ⇒ 强制支付；此处先询问，拒绝 = 不支付、不执行效果（AI 不询问；`ctrl` 在本分支外，故就地取）。
        if _pay_optional:
            _ctrl_8d = ctx.controller
            if getattr(_ctrl_8d, "is_human", False) \
                    and not _ask(ctx, "支付费用以发动效果？（否 = 不支付，效果不发动）"):
                g.log(f"    [效果] {p.name} 拒绝支付费用，效果不发动")
                _pay_fail(ctx, st, depth)
                return
        if args and args[0] in ("Discard", "Send", "Clock", "DiscardAndSend", "SendFromWaitingRoomToBottom",
                                "SendClimax", "MarkerFromHand", "HandClock"):
            _pay_cost_special(ctx, st, args, depth)
            return
        # 纯 token 前置费用（无 (N) 费，如 RestSelf / SendSelfDeckBottom 等）：按
        # _pay_cost_segment 顺序消费，全部成功才执行效果（506 BD/W125-010 等）
        # [P4b] 带 Else（『そうしないなら、…』惩罚）的费用 = 明确"可付可不付"：
        #   纯 token 费用此前**无人询问**（无条件支付）⇒ 强制扣费且惩罚永不触发。
        if any(getattr(_ch, "op", "") == "Else"
               for _ch in (getattr(st, "children", None) or [])) \
                and not _ask(ctx, "支付该费用？（否 = 不支付，触发『そうしないなら』分支）"):
            _pay_fail(ctx, st, depth)
            return
        # [P4b2] 纯 token 费用同样做可行性预检（`_pay_extra_feasible` 已覆盖
        #   Rest/Discard/RestOtherStanding/SendStageChar… 池检查）：此前只有 (N) 分支预检，
        #   「Rest 2」在池不足时会"少横置也算付清"（_probe_p4b_sem C 段实测）。
        if not _pay_extra_feasible(ctx, list(args)):
            g.log(f"    [效果] {p.name} 费用无法满足（池不足），效果不发动")
            _pay_fail(ctx, st, depth)
            return
        rem = list(args)
        ok = True
        while rem:
            rem, ok = _pay_cost_segment(ctx, rem)
            if not ok:
                break
        if ok:
            ctx.cost_paid = True
            _pay_done_go(ctx, st, depth)
        else:
            _pay_fail(ctx, st, depth)   # [P4b]
        return
    if op == "Discard":
        n = _num(ctx, args[0]) if args else 1
        cond = " ".join(args[1:])
        cards = [c for c in p.hand if not cond or _eval(ctx, cond, that=c)]
        if len(cards) < n:
            return
        desc = _discard_cond_text(cond)
        chosen = _choose_cards(
            ctx, cards, n, n,
            prompt=("选择要丢弃的" + desc + "手牌") if desc else "选择要丢弃的卡牌")
        for ci in chosen:
            g.move_to(ci, "waitingroom")
        ctx.discarded_this_effect = True   # 供 LastDiscarded 条件（1枚置いたなら 等）
        return
    if op == "DrawCard":
        n = _num(ctx, args[0]) if args else 1
        # 『N枚まで引く』（TAL/S126-097 等）：抽卡一张一张进行、可随时停止
        # （用户裁定抽卡逐张决定，同 DrawThenDiscard）；固定『N枚引く』满抽不变
        try:
            _atxt = getattr(getattr(ctx, "current_ab", None), "text", "") or ""
        except Exception:
            _atxt = ""
        if "枚まで引く" in _atxt and getattr(ctx.controller, "is_human", False):
            _m = 0
            while _m < n:
                if _m == 0:
                    _aq0 = getattr(ctx.controller, "ask_yes_no", None)
                    if _aq0 is not None:
                        try:
                            if not _aq0(ctx, f"抽 {n} 张牌？（否=不抽）"):
                                break
                        except Exception:
                            pass
                if not g.draw(p, 1):
                    break
                _m += 1
                ctx.drew_any = True
                if _m >= n:
                    break
                _aq = getattr(ctx.controller, "ask_yes_no", None)
                if _aq is not None:
                    try:
                        if not _aq(ctx, f"继续抽卡？（已抽 {_m}/{n} 张；否=停止）"):
                            break
                    except Exception:
                        break
            return
        g.draw(p, n)
        ctx.drew_any = True
        return
    if op == "OpponentDrawCard":
        # 相手はN枚引いてよい（Sks/W62-T03/T03R）。镜像 DrawCard 的**非交互路径**：
        # DrawCard 里"『N枚まで引く』逐张询问"那段依赖 ctx.controller.is_human 与
        # ctx.current_ab.text（本方能力原文），对**对手**（AI）既走不到、也语义错位 ⇒
        # 对手侧固定满抽，与引擎既有的 AI 路径行为一致。
        n = _num(ctx, args[0]) if args else 1
        g.draw(g.other(p), n)
        return
    if op == "DrawThenDiscard":
        # 『N枚まで引き、手札を同じ枚数選び控え室に置く』（TAL/S126-069 等）：抽卡
        # 一张一张进行（每张展示，像翻卡），可随时停止；停止后弃掉已抽张数。
        # AI/无 UI：满抽 N 张。全池 DrawThenDiscard 卡均为「枚まで」语汇。
        n1 = _num(ctx, args[0]) if args else 1
        n2 = _num(ctx, args[1]) if len(args) > 1 else n1
        human = bool(getattr(ctx.controller, "is_human", False))
        m = 0
        while m < n1:
            if not g.draw(p, 1):
                break                       # 卡组空且无法刷新（draw 内已判负）
            m += 1
            ctx.drew_any = True
            if human:
                _top = p.hand[-1] if p.hand else None
                if _top is not None:
                    _sf = getattr(ctx.controller, "show_flipped", None)
                    if _sf is not None:
                        try:
                            _sf(f"抽卡 {m}/{n1}（可停止）", [_top])
                        except Exception:
                            pass
                if m >= n1:
                    break
                _aq = getattr(ctx.controller, "ask_yes_no", None)
                if _aq is not None:
                    try:
                        if not _aq(ctx, f"继续抽卡？（已抽 {m} 张，最多 {n1} 张；否=停止并弃 {m} 张手牌）"):
                            break
                    except Exception:
                        break
        if m <= 0:
            return
        n2 = m
        if n2 <= 0:
            return
        pool = list(p.hand)
        if len(pool) < n2:
            return
        picked = _choose_cards(ctx, pool, n2, n2,
                               prompt=f"选择要弃入休息室的 {n2} 张手牌") if pool else []
        for ci in picked:
            g.move_to(ci, "waitingroom")
        return
    if op == "DiscardAnyDrawX":
        # 『自分の手札を好きな枚数選び、控え室に置き、捨てた枚数だけドロー』（UMA/W119-039 等）
        if not p.hand:
            return
        picked = _choose_cards(ctx, list(p.hand), 0, len(p.hand),
                               prompt="选择要弃入休息室的手牌（弃几张抽几张）") or []
        for ci in picked:
            g.move_to(ci, "waitingroom")
        if picked:
            g.draw(p, len(picked))
            ctx.drew_any = True
        return
    if op == "SearchDeckOrWR":
        # 山札か控え室を宣言し、その領域から指定条件卡检索（简化：先问区域）
        from .abilities import _opp_lose_all_names_on
        name = re.sub(r"\s+", "", " ".join(args).replace("NameEquals ", ""))
        zone = "Deck"
        if getattr(ctx.controller, "is_human", False) and getattr(ctx.controller, "choose_option", None):
            try:
                ch = ctx.controller.choose_option(ctx, "声明检索区域：", ["卡组", "休息室"])
                if ch == 1:
                    zone = "WaitingRoom"
            except Exception:
                pass
        def _nm_ok(ci):
            cn = re.sub(r"\s+", "", getattr(ci.card, "name", "") or "")
            if cn == name:
                return True
            return any(re.sub(r"\s+", "", str(a)) == name
                       for a in (getattr(ci.card, "aliases", None) or []))
        if zone == "Deck":
            if not p.deck:
                g.do_refresh(p)
            pool = [c for c in p.deck
                    if _nm_ok(c) and not _opp_lose_all_names_on(g, c)]
        else:
            pool = [c for c in p.waiting_room
                    if _nm_ok(c) and not _opp_lose_all_names_on(g, c)]
        ctx.targets = pool[:1]
        ctx._search_pool = pool
        ctx._search_max = 1
        ctx._search_min = 0
        ctx.declared_deck = (zone == "Deck")
        return
    if op == "DiscardToStock":
        # 自分の手札をN枚まで選び、ストック置場に置く（手牌→库存）
        n = int(args[0]) if args else 1
        if not p.hand:
            return
        picked = _choose_cards(ctx, list(p.hand), 0, n,
                               prompt="选择要放入库存区的手牌（可不选）") if p.hand else []
        for ci in picked:
            g.move_to(ci, "stock")
        return
    if op == "HandToStock":
        # 自分の手札を1枚選び、ストック置場に置いてよい
        if p.hand:
            picked = _choose_cards(ctx, list(p.hand), 0, 1,
                                   prompt="选择要放入库存区的手牌（可不选）") if p.hand else []
            for ci in picked:
                g.move_to(ci, "stock")
        return
    if op == "OpponentMill":
        # 相手は自分の山札の上からN枚を、控え室に置く
        opp = g.other(p)
        n = int(args[0]) if args else 1
        flipped = []
        for _ in range(n):
            if not opp.deck:
                g.do_refresh(opp)
                if not opp.deck:
                    break
            ci = opp.deck.pop()
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
            flipped.append(ci)
        if flipped:
            opp_milled = getattr(ctx, "opp_milled_cards", None)
            if opp_milled is None:
                opp_milled = []
                ctx.opp_milled_cards = opp_milled
            opp_milled.extend(flipped)
            for ci in flipped:
                g.log(f"    [展示] {p.name} 翻开对手牌库顶：{ci.card.name}")
            _show_flipped(ctx, f"对方翻开 {len(flipped)} 张", flipped)
        return
    if op == "AllPlayersRevealHand":
        # すべてのプレイヤーは自分の手札を公開する
        show = getattr(ctx.controller, "show_flipped", None)
        if show is not None:
            try:
                if p.hand:
                    show("我方手牌公开", list(p.hand))
                if g.other(p).hand:
                    show("对方手牌公开", list(g.other(p).hand))
            except Exception:
                pass
        return
    if op == "DeclareNumber":
        # [JP252]「あなたは0か1か2か3を宣言し」（BF/SPR-P01）：声明值存入 `ctx.declared_number`，
        #   供 `OppRevealedHandHasDeclaredLevel` 等后续条件读取。人类经 choose_number(lo,hi)。
        _nums = [int(x) for x in re.findall(r"\d+", " ".join(str(a) for a in args))]
        if not _nums:
            _nums = [0, 1]
        _val = min(_nums)
        _cn = getattr(ctx.controller, "choose_number", None)
        if _cn is not None and len(_nums) >= 2:
            try:
                _val = int(_cn(min(_nums), max(_nums)))
            except Exception:
                _val = min(_nums)
        ctx.declared_number = _val
        g.log(f"    [宣言] {p.name} 宣言 {_val}")
        return
    if op == "OpponentRevealHand":
        # [JP252]「相手は自分の手札を公開する」（BF/SPR-P01）：公开的是**对手**手牌，
        #   并把内容记到 `ctx.opp_revealed_hand` 供后续条件判定（双方可见的公开信息）。
        _opp2 = g.other(p)
        ctx.opp_revealed_hand = list(_opp2.hand)
        for _hc in _opp2.hand:
            g.log(f"    [展示] {_opp2.name} 公开手牌：{_hc.card.name}")
        _show_flipped(ctx, f"{_opp2.name} 的手牌（{len(_opp2.hand)} 张）", list(_opp2.hand))
        return
    if op == "AllPlayersDo":
        # すべてのプレイヤーは次の行動を行う（双方各执行一次；children 效果以
        # ctx.player 为执行者 → 对侧用其 player/controller 重建 ctx）
        opp = g.other(p)
        def _run_for(pl, ctrl):
            sub = EffectContext(g, pl, ctx.source, ctrl)
            sub.trigger = ctx.trigger
            try:
                execute(sub, st.children, depth + 1)
            except Exception:
                pass
        ctrl_self = ctx.controller
        ctrl_opp = (getattr(g, "controller_p2", None) if opp is g.players[1]
                    else getattr(g, "controller_p1", None))
        _run_for(p, ctrl_self)
        _run_for(opp, ctrl_opp)
        return
    if op == "BothClockTopToWR":
        # すべてのプレイヤーは自分のクロックの上からN枚までを、控え室に置く（双方各自清时钟）
        n2 = int(args[0]) if args and args[0].isdigit() else 1
        for pl in (p, g.other(p)):
            for _ in range(min(n2, len(pl.clock))):
                ci = pl.clock.pop()
                g._remove_from_zone(ci)
                ci.zone = "waitingroom"
                pl.waiting_room.append(ci)
                _notify_clock_to_wr(ctx, pl)
        return
    if op == "MemoryKeepSelected":
        # 思い出置場のカードをN枚選び、それ以外の思い出を控え室に置く
        n = int(args[0]) if args else 1
        pool = list(p.memory)
        picked = _choose_cards(ctx, pool, 0, n, prompt="选择要保留在回忆区的卡") if pool else []
        for ci in pool:
            if ci not in picked:
                g.move_to(ci, "waitingroom")
        return
    if op == "MemoryFlipDown":
        # 思い出置場の表向きのカードすべてを、裏向きにする
        for ci in p.memory:
            if not getattr(ci, "face_down", False):
                ci.face_down = True
        g.log("    [效果] 回忆区所有表向卡翻为里向")
        return
    if op == "MemoryFlipUp":
        # 思い出置場の裏向きのカードを1枚まで選び、表向きにする
        pool = [ci for ci in p.memory if getattr(ci, "face_down", False)]
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 0, 1, prompt="选择要翻正的回忆区卡（可不选）") if pool else []
        for ci in picked:
            ci.face_down = False
            g.log(f"    [效果] 回忆区 {ci.card.name} 翻正")
        return
    if op == "DeclareName":
        # 以下のカード名のうち選んだ1つを宣言し、このカードのカード名は
        # 宣言した名としても扱う（舞台を離れるまで；时限样式级简化——
        # extra_names 与现有 GainName 一致，离场不清理，237 SMP/W60-T01）
        ctrl = ctx.controller
        opts = [a for a in args if a]
        if opts and getattr(ctrl, "is_human", False) and getattr(ctrl, "choose_option", None):
            try:
                idx = ctrl.choose_option(ctx, "宣言一个卡名：", list(opts))
                nm = opts[idx] if 0 <= idx < len(opts) else opts[0]
            except Exception:
                nm = opts[0]
        else:
            nm = opts[0] if opts else ""
        nm = (nm or "").strip()
        if nm and ctx.source is not None and nm not in ctx.source.extra_names:
            ctx.source.extra_names.append(nm)
        return
    if op == "AskDeclaredNumber":
        # 宣言数字（X=宣言值）。可选范围参数 [lo, hi]（如「0か1か2を宣言」RZ/S116-021）；
        # 无参默认 1..50（宣言伤害数；上限放宽以免卡死大额宣言）。
        lo = 1
        hi = 50
        try:
            if len(args) > 0:
                lo = int(args[0])
            if len(args) > 1:
                hi = int(args[1])
        except (TypeError, ValueError):
            pass
        lo = max(0, lo)
        if hi < lo:
            hi = lo
        ctrl = ctx.controller
        v = lo
        if getattr(ctrl, "is_human", False) and getattr(ctrl, "ask_number", None):
            try:
                v = max(lo, min(hi, int(ctrl.ask_number("宣言一个数字（%d-%d）：" % (lo, hi), lo, hi))))
            except Exception:
                v = lo
        ctx.x_value = v
        # 跨效果保留：CXコンボ 伤害修正（GIM/W124-077）在能力授予卡上读该值
        if ctx.source is not None:
            try:
                ctx.source._declared_boost = v
            except Exception:
                pass
        return
    if op == "Burn":
        n = _num(ctx, args[0]) if args else 1
        n = _cx_combo_damage_boost(ctx, n)
        g.deal_damage(g.other(p), n, ctx.source, effect=True, cancel_need=_dmg_cancel_need(ctx))   # [P4d]
        return

    if op == "BondNameSearch":
        # 『このカードの絆に指定されているカード名』= 源卡能力 tags 的 Bond: 名 ——
        # 控室中同名キャラ検索（至多1枚，供后续 MoveCard Hand）
        src = ctx.source
        bnames = []
        if src is not None:
            for _ab in getattr(src.card, "abilities", None) or []:
                for _t in getattr(_ab, "tags", None) or []:
                    _ts = str(_t)
                    if _ts.startswith("Bond:"):
                        bnames.append(_ts[len("Bond:"):])
        pool = [c for c in p.waiting_room
                if bnames and any(re.sub(r"\s+", "", c.card.name or "")
                                  == re.sub(r"\s+", "", _n) for _n in bnames)]
        ctx.targets = pool[:1]
        ctx._search_pool = list(pool)
        ctx._search_min = 0
        ctx._search_max = 1
        ctx._search_zone = "WaitingRoom"
        return

    if op == "BurnChoice":
        # 相手にNダメージかMダメージを与える（选择伤害：效果使用者选一；AI/无 UI 取最大）
        if args:
            vals = [a for a in args]
            idx = len(vals) - 1
            ctrl = ctx.controller
            if ctrl is not None and getattr(ctrl, "is_human", False) \
                    and getattr(ctrl, "choose_option", None):
                try:
                    ch = ctrl.choose_option(ctx, "选择造成伤害的数值：",
                                            ["%s 伤害" % v for v in vals])
                    if isinstance(ch, int) and 0 <= ch < len(vals):
                        idx = ch
                except Exception:
                    pass
            n = _num(ctx, vals[idx])
            n = _cx_combo_damage_boost(ctx, n)
            g.deal_damage(g.other(p), n, ctx.source, effect=True, cancel_need=_dmg_cancel_need(ctx))   # [P4d]
        return
    if op == "BurnOrClockToWR":
        # 『相手に1ダメージを与えるか、自分のクロック頂→控室』：效果方二选一（AI 默认烧血）
        co = getattr(ctx.controller, "choose_option", None)
        pick_damage = True
        if co is not None:
            try:
                idx = co(ctx, "选择效果：", ["对方受到1点伤害", "自己的时钟顶送入休息室"])
                if idx == 1:
                    pick_damage = False
            except Exception:
                pass
        if pick_damage:
            g.deal_damage(g.other(p), 1, ctx.source, effect=True, cancel_need=_dmg_cancel_need(ctx))   # [P4d]
        elif p.clock:
            ci = p.clock.pop()
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            g.log(f"    [移动] {ci.card.name}: clock(top) -> waitingroom")
        return
    if op == "BurnSelf":
        # 自己受到 N 点伤害（如爆炸桶）
        n = _num(ctx, args[0]) if args else 1
        g.deal_damage(p, n, ctx.source, effect=True, cancel_need=_dmg_cancel_need(ctx))   # [P4d]
        return
    if op == "OpponentRefresh":
        g.do_refresh(g.other(p))
        g.log(f"    [刷新] {g.other(p).name} 刷新卡组")
        return
    if op == "OpponentPeekTopThenTopOrWR":
        # 相手の山札を上から1枚見て、山札の上か控え室に置く（简化：放回顶）
        opp = g.other(p)
        if not opp.deck:
            g.do_refresh(opp)
        if not opp.deck:
            return
        top = _deck_top_cards(opp, 1)[-1]
        show = getattr(ctx.controller, "show_flipped", None)
        if show is not None:
            try:
                show("查看对方卡组顶", [top])
            except Exception:
                pass
        return
    if op == "OpponentPeekBottomPlaceBottomOrWR":
        # 相手の山札を下から1枚見て、山札の下か控え室に置く（097）
        opp = g.other(p)
        if not opp.deck:
            g.do_refresh(opp)
        if not opp.deck:
            return
        bottom = opp.deck[0]
        # [NIK-64] 检视对方卡组底：只记张数、不露卡名（NIK-60 口径）
        g.log(f"    [查看] {p.name} 查看对方卡组底 1 张")
        show = getattr(ctx.controller, "show_flipped", None)
        if show is not None:
            try:
                show("查看对方卡组底", [bottom])
            except Exception:
                pass
        to_wr = False
        # 用户提问（2026-09-26）：097 配合 029 的这一步，AI 原先**没有决策**——只有人类会被问，
        # AI 走 `to_wr = False` ⇒ 永远「放回卡组底」，等于白看。现在优先问控制者的策略 hook。
        _decide = getattr(ctx.controller, "decide_bottom_to_wr", None)
        if callable(_decide):
            try:
                to_wr = bool(_decide(ctx, bottom))
            except Exception:
                to_wr = False
        elif getattr(ctx.controller, "is_human", False) and getattr(ctx.controller, "ask_yes_no", None):
            try:
                to_wr = not ctx.controller.ask_yes_no(ctx, "将对方这张卡放回卡组底？（否=送入休息室）")
            except Exception:
                to_wr = False
        g._remove_from_zone(bottom)
        if to_wr:
            bottom.zone = "waitingroom"
            opp.waiting_room.append(bottom)
            # [NIK-64] 进休息室属公开信息 ⇒ 记卡名
            g.log(f"    [移动] {bottom.card.name}: {opp.name} 的卡组底 -> 休息室（效果）")
        else:
            bottom.zone = "deck"
            opp.deck.insert(0, bottom)
            bottom.moved_to_deck_top = True
            # [NIK-64] 放回卡组底：私密，不露卡名
            g.log(f"    [查看] {p.name} 将对方卡组底 1 张放回卡组底")
        return
    if op == "SelfToPlayedCardAsMarker":
        # 『このカードをそのキャラの下にマーカーとして表向きに置く』（087）：
        # 宿主 = 事件 extra target（OnOtherPlayedNormally 的置かれた卡），无则 targets[0]
        if ctx.source is None:
            return
        host = ctx.extra_target if ctx.extra_target is not None else (ctx.targets[0] if ctx.targets else None)
        if host is None or host.zone != "stage":
            g.log("    [标记] 未找到宿主角色，效果中止")
            return
        # [JP599] 『その下にマーカーがないなら』（回想）：**运行时**再确认一次宿主下为空。
        #   解析侧虽有 If ['TargetHasNoMarker']，但多条能力是**执行前**统一 precheck 的，
        #   同一角色的两张『回想』会**都**通过 ⇒ 需要这里兜底（同一角色最多 1 张）。
        if "NoExistingMarker" in (args or []) and (getattr(host, "markers", None) or []):
            g.log("    [标记] 宿主下已有标记 ⇒『回想』不再放置")
            ctx.targets = []
            return
        g._remove_from_zone(ctx.source)
        ctx.source.zone = "marker"
        ctx.source.face_down = False
        host.markers.append(ctx.source)
        g.log(f"    [标记] {ctx.source.card.name} 成为 {host.card.name} 的标记")
        ctx.targets = []
        return
    if op == "SelfMarkerHostToTargets":
        # [JP566] 「回想」：把 `ctx.targets` 设为**持有本卡（作为 marker）的那个舞台角色**。
        #   配套条件 `SelfIsMarkerUnderStage`（解析侧用它包 `If`）——两者分开是为了让
        #   `GainPower` 能直接沿用既有实现（它读 `ctx.targets`，空时会退化为给 source 加攻，
        #   因此必须在外面用条件拦住）。
        ctx.targets = []
        _mk = ctx.source
        if _mk is not None and getattr(_mk, "zone", "") == "marker":
            _own = getattr(_mk, "owner", None)
            _st = getattr(_own, "stage", None)
            if hasattr(_st, "get"):
                for _p2 in (0, 1, 2, 3, 4):
                    _c2 = _st.get(_p2)
                    if _c2 is not None and _mk in (getattr(_c2, "markers", None) or []):
                        ctx.targets = [_c2]
                        break
        return
    if op == "OpponentPeekTopPlaceTopOrBottom":
        # 相手の山札を上から1枚見て、山札の上か下に置く
        opp = g.other(p)
        if not opp.deck:
            g.do_refresh(opp)
        if not opp.deck:
            return
        top = _deck_top_cards(opp, 1)[-1]
        show = getattr(ctx.controller, "show_flipped", None)
        if show is not None:
            try:
                show("查看对方卡组顶", [top])
            except Exception:
                pass
        to_bottom = False
        if getattr(ctx.controller, "is_human", False) and getattr(ctx.controller, "ask_yes_no", None):
            try:
                to_bottom = ctx.controller.ask_yes_no(ctx, "将对方这张卡放在卡组顶还是卡组底？(是=底部)")
            except Exception:
                to_bottom = False
        g._remove_from_zone(top)
        top.zone = "deck"
        if to_bottom:
            opp.deck.insert(0, top)
        else:
            opp.deck.append(top)
        return
    if op == "OpponentPeeksOwnDeck":
        # [JP230] **相手は自分の**山札を上から1枚見て、山札の上か下に置く（GL/S52-P02）
        #   ⚠ 与 `OpponentPeekTopPlaceTopOrBottom`（己方看**对手**牌库、己方决定）语义**相反**：
        #   本 op 的决策者是**对手**（对手看自己的牌库顶并决定放上/下）。
        opp = g.other(p)
        if not opp.deck:
            g.do_refresh(opp)
        if not opp.deck:
            return
        top = _deck_top_cards(opp, 1)[-1]
        oppc = getattr(g, "controller_p2" if opp is g.players[1] else "controller_p1", None)
        _reveal_cards_ui(ctx, "%s 查看自己的牌库顶" % opp.name, [top])
        to_bottom = False
        if oppc is not None and getattr(oppc, "is_human", False) \
                and getattr(oppc, "ask_yes_no", None):
            try:
                to_bottom = bool(oppc.ask_yes_no(ctx, "牌库顶的这张卡放在顶部还是底部？(是=底部)"))
            except Exception:
                to_bottom = False
        g._remove_from_zone(top)
        top.zone = "deck"
        if to_bottom:
            opp.deck.insert(0, top)
        else:
            opp.deck.append(top)
        g.log(f"    [效果] {opp.name} 查看自己的牌库顶（{'置于底部' if to_bottom else '留在顶部'}）")
        return
    if op == "OpponentClockToLevelAndRest":
        # 相手のクロックを1枚選び、レベル置場に置き、残りのクロックを控え室に置く
        opp = g.other(p)
        if not opp.clock:
            return
        picked = _choose_cards(ctx, list(opp.clock), 1, 1,
                               prompt="选择对方时钟区要放入等级区的卡") if opp.clock else []
        if not picked:
            return
        ci = picked[0]
        g._remove_from_zone(ci)
        ci.zone = "level"
        opp.level.append(ci)
        for c2 in list(opp.clock):
            g._remove_from_zone(c2)
            c2.zone = "waitingroom"
            opp.waiting_room.append(c2)
        g.log(f"    [效果] 对方时钟 {ci.card.name} 入等级区，其余时钟入休息室")
        return
    if op == "MoveSelfBehindChosenChar":
        # 他の自分の前列の《X》のキャラを1枚まで選び、このカードをレストし、
        # 選んだキャラの後ろのキャラのいない枠にこのカードを動かす（KMS/W133-021/021S）。
        # 舞台为 5 格：0/1/2=前列、3/4=後列；前列中央(1) 没有后列格 ⇒ 选中时不移动。
        cond = " ".join(args).strip()
        if ctx.source is None or ctx.source.zone != "stage":
            return
        src = ctx.source
        pool = []
        for _pos in (0, 1, 2):
            _c = p.stage.get(_pos)
            if _c is not None and _c is not src and (not cond or _eval(ctx, cond, that=_c)):
                pool.append(_c)
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 0, 1,
                              prompt="选择要移动到其正后方的前列角色")
        if not picked:
            return
        tgt = picked[0]
        tpos = next((pp for pp in (0, 1, 2) if p.stage.get(pp) is tgt), None)
        back = {0: 3, 2: 4}.get(tpos)
        if back is None or p.stage.get(back) is not None:
            g.log(f"    [移动] {tgt.card.name} 的正后方无可放置枠 ⇒ 不移动")
            return
        spos = next((pp for pp, c in (p.stage or {}).items() if c is src), None)
        if spos is None:
            return
        src.state = "rest"                       # 卡文：このカードを【レスト】し
        p.stage[spos] = None
        p.stage[back] = src
        g.log(f"    [移动] {src.card.name}: {spos} -> {back}（{tgt.card.name} の後ろ）")
        ctx.targets = [src]
        return
    if op == "HandCharLevelOrLessToBackSlot":
        # [JP253]「自分の手札の自分のレベル以下のレベルのキャラを1枚まで選び、
        #   後列のキャラのいない枠に置く」（PD/SE32-P01 事件效果第 2 句；手牌卡直接登场）。
        #   与 `MoveToEmptyBack` 的区别：后者只移动**已在舞台**的卡。
        _bopens = [pos for pos in (3, 4) if p.stage.get(pos) is None]
        if not _bopens:
            g.log("    [登场] 后列没有空枠 ⇒ 不放置")
            return
        _lv_max = int(getattr(p, "level_number", 0) or 0)
        _bpool = [c for c in p.hand
                  if getattr(c, "is_character", False)
                  and int(getattr(c.card, "level", 0) or 0) <= _lv_max]
        if not _bpool:
            return
        _bpicked = _choose_cards(ctx, _bpool, 0, 1,
                                 prompt="选择要放到后列空枠的手牌角色（至多1张）")
        if not _bpicked:
            return
        _bci = _bpicked[0]
        _bpos = _bopens[0]
        _bcp = getattr(ctx.controller, "choose_open_position", None)
        if _bcp is not None and len(_bopens) > 1:
            try:
                _br = _bcp(ctx, p, _bopens, _bci)
                if isinstance(_br, int) and _br in _bopens:
                    _bpos = _br
            except Exception:
                pass
        g._remove_from_zone(_bci)
        _bci.zone = "stage"
        p.stage[_bpos] = _bci
        _bci.state = "stand"
        _fire_placed_on_stage(ctx, _bci, "hand")
        g.log(f"    [登场] {_bci.card.name} → 后列枠 {_bpos}（手牌登场）")
        return
    if op == "StageTraitToClockThenClockTraitToHand":
        # [JP253]「自分の<cond>のキャラを1枚選び、クロック置場に置く。そうしたら、そのカード以外の
        #   自分のクロック置場の<cond>のキャラを1枚選び、手札に戻す」（DC/WE08-82 事件第 1-2 句）。
        #   args[0] 为候选条件（如 `HasTrait 音楽|お菓子`）。
        #   [JP546] 两组条件**可以不同**：args[0] = 第一组（舞台→时钟），args[1] = 第二组（时钟→手牌），
        #   第 2 参省略时 = 第一组（与旧行为逐字兼容）。旧写法是 `" ".join(args)`（把两组揉成一个），
        #   全池唯一调用点 `DC/WE08-82` 两组恰好相同所以看不出问题。
        _tcond = str(args[0]).strip() if args else ""
        _tcond2 = str(args[1]).strip() if len(args) > 1 else _tcond
        _tpool = [c for c in p.all_stage_chars()
                  if not _tcond or _eval(ctx, _tcond, that=c)]
        if not _tpool:
            g.log("    [时钟] 没有符合条件的己方角色 ⇒ 不执行")
            return
        _tpicked = _choose_cards(ctx, _tpool, 1, 1, prompt="选择要放入时钟区的己方角色")
        if not _tpicked:
            return
        _tc1 = _tpicked[0]
        g._remove_from_zone(_tc1)
        _tc1.zone = "clock"
        p.clock.append(_tc1)
        g.log(f"    [移动] {_tc1.card.name}: stage -> clock")
        g._arbitrate_clock_level_refresh(p)
        _tpool2 = [c for c in p.clock
                   if c is not _tc1 and (not _tcond2 or _eval(ctx, _tcond2, that=c))]
        if not _tpool2:
            return
        _tpicked2 = _choose_cards(ctx, _tpool2, 1, 1,
                                  prompt="选择要从时钟区回到手牌的角色（刚放入者除外）")
        if not _tpicked2:
            return
        _tc2 = _tpicked2[0]
        g._remove_from_zone(_tc2)
        _tc2.zone = "hand"
        p.hand.append(_tc2)
        g.log(f"    [移动] {_tc2.card.name}: clock -> hand")
        return
    if op == "MoveToAnyEmptySlot":
        # [JP378] 「このカードを舞台のキャラのいない他の枠に動かす」——前后列**任意**空枠
        #   （既有 `MoveToEmptyFront`／`MoveToEmptyBack` 各只认一行）。主体＝`ctx.source`
        #   （该能力被授予给场上某张卡，执行时它就是要移动的卡）。
        if ctx.source is None or ctx.source.zone != "stage":
            return
        src = ctx.source
        opens = [pos for pos in range(5) if p.stage.get(pos) is None]
        if not opens:
            return
        pos = opens[0]
        ctrl = ctx.controller
        cp = getattr(ctrl, "choose_open_position", None)
        if cp is not None and len(opens) > 1:
            try:
                r = cp(ctx, p, opens, src)
                if isinstance(r, int) and r in opens:
                    pos = r
            except Exception:
                pass
        for old_pos, c2 in list(p.stage.items()):
            if c2 is src:
                p.stage[old_pos] = None
                break
        p.stage[pos] = src
        g.log(f"    [移动] {src.card.name} 移至空枠 {pos}")
        return
    if op == "MoveToEmptyBack":
        # 後列のキャラのいない枠に動かす（将 targets[0] 移到空后列）
        if not ctx.targets:
            return
        ci = ctx.targets[0]
        if ci.zone != "stage":
            return
        # 多空位时由下方逻辑处理（含已在后列换空位——维持旧行为）
        opens = [pos for pos in (3, 4) if p.stage.get(pos) is None]
        if not opens:
            return
        pos = opens[0]
        ctrl = ctx.controller
        cp = getattr(ctrl, "choose_open_position", None)
        if cp is not None and len(opens) > 1:
            # 多个空后列枠：人类玩家自选（THP/S130-012 等）；本效果为强制移动，
            # 取消/无返回时回退首格
            try:
                r = cp(ctx, p, opens, ci)
                if isinstance(r, int) and r in opens:
                    pos = r
            except Exception:
                pass
        for old_pos, c2 in list(p.stage.items()):
            if c2 is ci:
                p.stage[old_pos] = None
                break
        p.stage[pos] = ci
        g.log(f"    [移动] {ci.card.name} 移至空后列 {pos}")
        return
    if op == "MoveToEmptyFront":
        # このカードを前列のキャラのいない枠に動かしてよい；带 "Facing" 参数时
        # 仅移动到"空前列且正面有对手角色"的格子（560 E11 回避效果）
        if ctx.source is None or ctx.source.zone != "stage":
            return
        src = ctx.source
        cur = None
        for pos, ci in p.stage.items():
            if ci is src:
                cur = pos
                break
        # 用户裁定（2026-09-10）：已在前列时若存在其他符合条件（空位+正面有对方）的枠
        # 仍可移动（opens 仅含空枠，天然排除自身所在枠；无符合空位则不动留在原位）
        need_facing = bool(args and args[0] == "Facing")
        opp = g.other(p)
        opens = [pos for pos in (0, 1, 2)
                 if p.stage.get(pos) is None
                 and (not need_facing or opp.stage.get(pos) is not None)]
        if not opens:
            return
        pos = opens[0]
        ctrl = ctx.controller
        cp = getattr(ctrl, "choose_open_position", None)
        if cp is not None and len(opens) > 1:
            # 多个合法空位：人类玩家自选（可点取消=不移动）
            try:
                r = cp(ctx, p, opens, src)
                if isinstance(r, int) and r in opens:
                    pos = r
                elif r is None or r == -1:
                    return   # 取消：不动
            except Exception:
                pass
        if cur is not None:
            p.stage[cur] = None
        p.stage[pos] = src
        g.log(f"    [移动] {src.card.name} 移至空前列 {pos}")
        # 前列側枠移動イベント（このカードが前列の、右の枠か左の枠に動いた時，
        # PJS/S109-047 等）：与 game.move_to stage 内移動同条件广播
        if pos in (0, 2):
            try:
                from .abilities import trigger_auto as _ta_mv
                _ta_mv(g, p, "OnMovedToFrontSide", source=src,
                       controller=ctx.controller)
            except Exception:
                pass
        return
    if op == "PeekTopBothSides":
        # 自分の山札と相手の山札を上からN枚まで見て、元の順番で戻す（仅展示）
        n = _num(ctx, args[0]) if args else 1
        opp = g.other(p)
        my_top = _deck_top_cards(p, n)
        opp_top = _deck_top_cards(opp, n)
        show = getattr(ctx.controller, "show_flipped", None)
        if show is not None:
            try:
                if my_top:
                    show("查看我方卡组顶", my_top)
                if opp_top:
                    show("查看对方卡组顶", opp_top)
            except Exception:
                pass
        return
    if op == "OpponentWRBackupToStockThirdOrBottom":
        # 相手の控え室のカウンター（助太刀）があるカードを1枚まで選び、
        # 相手はそのカードをストック置場の上から3枚目かストック置場の下に置く
        opp = g.other(p)
        pool = [c for c in opp.waiting_room if c.card.backup is not None]
        if pool:
            picked = _choose_cards(ctx, pool, 0, 1,
                                   prompt="选择对方休息室的助太刀卡（可不选）")
            for ci in picked:
                g._remove_from_zone(ci)
                ci.zone = "stock"
                # 简化：放库存底（上から3枚目相当）
                opp.stock.insert(0, ci)
                g.log(f"    [移动] 对方休息室 {ci.card.name} -> stock(下)")
        return
    if op == "MyWRToDeckShuffle":
        # 自分の控え室のカードすべてを、山札に戻し、シャッフルする（己方单方；W114-073 等）
        for ci in list(p.waiting_room):
            g._remove_from_zone(ci)
            ci.zone = "deck"
            p.deck.append(ci)
        g.shuffle(p)
        return
    if op == "AllPlayersWRToDeckShuffle":
        # すべてのプレイヤーは自分の控え室のカードすべてを、山札に戻し、シャッフルする
        for pl in (p, g.other(p)):
            for ci in list(pl.waiting_room):
                g._remove_from_zone(ci)
                ci.zone = "deck"
                pl.deck.append(ci)
            g.shuffle(pl)
        g.log("    [效果] 双方休息室全部洗回卡组")
        return
    if op == "PlaceOnOwnOldPosition":
        # このカードをこのカードがいた枠にレストして置いてよい（回到原位置横置）
        if ctx.source is None:
            return
        src = ctx.source
        old = getattr(ctx, "last_pos", None)
        if old is None:
            old = getattr(src, "last_pos", None)
        if old is None:
            old = getattr(src, "_last_stage_pos", None)   # 离场前枠位（g.move_to 记录）
        if old is None or old < 0 or old > 4:
            return
        if p.stage.get(old) is None:
            g._remove_from_zone(src)
            src.zone = "stage"
            p.stage[old] = src
            src.state = "rest"
            g.log(f"    [移动] {src.card.name} 回到原位 {old}（横置）")
        return
    if op == "MoveRestToStockBottom":
        # 检索/选中中未被移走的卡 → 库存底部（残りのカードをストック置場の下に置く）。
        # 优先处理玩家本次选中的（_chosen）：选中但未入手/未被移走的才进库存底，
        # 未选中的候选留在原区；无玩家选择时退回 _search_pool（旧行为）
        pool = getattr(ctx, "_chosen", None)
        if pool is None:
            pool = getattr(ctx, "_search_pool", None) or []
        for ci in pool:
            if ci.zone in ("deck", "waitingroom"):
                g._remove_from_zone(ci)
                ci.zone = "stock"
                p.stock.insert(0, ci)
                g.log(f"    [移动] {ci.card.name}: -> stock(bottom)")
        return
    if op == "MoveOpponentToEmptySlot":
        # 相手のキャラを1枚選び、相手の舞台のキャラのいない他の枠に動かす
        opp = g.other(p)
        empty = [pos for pos in (0, 1, 2, 3, 4) if opp.stage.get(pos) is None]
        if not empty or not ctx.targets:
            return
        ci = ctx.targets[0]
        # 正面角色不能移动（FacingCharCantMove）：对方卡正面的阻挡卡禁止其移位
        if _facing_move_blocked(ctx, ci):
            g.log(f"    [防护] {ci.card.name} 因正面的阻挡卡不能被移动")
            ctx.targets = []
            return
        g._remove_from_zone(ci)
        opp.stage[empty[0]] = ci
        ci.zone = "stage"
        g.log(f"    [移动] 对方 {ci.card.name} 移至空位 {empty[0]}")
        return
    if op == "MoveToCenterFrontEmpty":
        # 自分の《A》のキャラを1枚選び、自分の前列の中央のキャラのいない枠に動かしてよい
        if not ctx.targets:
            return
        ci = ctx.targets[0]
        empty = [pos for pos in (0, 1, 2) if p.stage.get(pos) is None]
        if not empty:
            return
        g._remove_from_zone(ci)
        p.stage[empty[0]] = ci
        ci.zone = "stage"
        g.log(f"    [移动] {ci.card.name} 移至前列空位 {empty[0]}")
        return
    if op == "AllOtherOwnCharsToWaitingRoom":
        # 他の自分のキャラすべてを、控え室に置く（自己以外己方全场清场：UMA/W134-056 领域等）
        for pos in (0, 1, 2, 3, 4):
            ci = p.stage.get(pos)
            if ci is not None and ci is not ctx.source:
                g._remove_from_zone(ci)
                ci.zone = "waitingroom"
                p.waiting_room.append(ci)
        g.log("    [效果] 他の自分のキャラすべてを控え室に置いた")
        return
    if op == "AllOpponentCharsToWaitingRoom":
        # 相手のキャラすべてを、控え室に置く（对方全场角色送休息室）
        opp = g.other(p)
        for pos in (0, 1, 2, 3, 4):
            ci = opp.stage.get(pos)
            if ci is not None:
                g._remove_from_zone(ci)
                ci.zone = "waitingroom"
                opp.waiting_room.append(ci)
        g.log("    [效果] 对方全场角色送入休息室")
        return
    if op == "OpponentDeckPeekKeepOrder":
        # 相手の山札を上からN枚まで見て、山札の上に元の順番で置く（仅展示后放回原位）
        n = _num(ctx, args[0]) if args else 1
        opp = g.other(p)
        if not opp.deck:
            g.do_refresh(opp)
        top = _deck_top_cards(opp, n)
        if not top:
            return
        show = getattr(ctx.controller, "show_flipped", None)
        if show is not None:
            try:
                show(f"查看对方卡组顶 {len(top)} 张（按原顺序放回）", top)
            except Exception:
                pass
        return
    if op == "ClearAllExceptSelf":
        # このカード以外のすべてのプレイヤーのキャラすべてを、控え室に置いてよい（双方除自身外清场）
        for pl in (p, g.other(p)):
            for pos in (0, 1, 2, 3, 4):
                ci = pl.stage.get(pos)
                if ci is not None and (ctx.source is None or ci is not ctx.source):
                    g.move_to(ci, "waitingroom")
        return
    if op == "PerMarkersOtherMinus":
        # RZ/S68-076：このカードの下のマーカーN枚につき《X》以外のキャラすべてにパワー-（cont 友好）
        per = int(args[0]) if args and args[0].isdigit() else 1
        excl = args[1] if len(args) > 1 else ""
        val = int(args[2]) if len(args) > 2 and args[2].isdigit() else 0
        cnt = 0
        if ctx.source is not None:
            cnt = len(getattr(ctx.source, "markers", None) or []) // max(1, per)
        amt = -cnt * val
        if amt == 0:
            return
        targets = []
        for pl in (p, g.other(p)):
            for c in pl.all_stage_chars():
                if excl and _trait_has(c, excl):
                    continue
                targets.append(c)
        for c in targets:
            if ctx.cont_mode:
                c.cont_power += amt
            else:
                c.power_bonus += amt
        return
    if op == "RzClearCenterFront":
        # RZ/S68-047：すべてのプレイヤーの前列の中央の枠（0-2）のキャラすべて→控室
        for pl in (p, g.other(p)):
            for pos in (0, 1, 2):
                ci = pl.stage.get(pos)
                if ci is not None:
                    pl.stage[pos] = None
                    if getattr(ci, "markers", None):
                        for mk in list(ci.markers):
                            ci.markers.remove(mk)
                            mk.zone = "waitingroom"
                            pl.waiting_room.append(mk)
                    ci.zone = "waitingroom"
                    pl.waiting_room.append(ci)
        return
    if op == "SetRzProtectLv1":
        # RZ/S68-054：直到对方回合终，所有玩家不受对方角色【自】效果≤1伤害
        g._rz_protect = "Lv1Act"
        _schedule_timed_children(ctx, "EndOfOpponentsTurn", Step("ClearRzProtect", []))
        return
    if op == "SetRzCenterLock":
        # RZ/S68-047：直到对方回合终，所有玩家不能把卡放到前列中央枠（0-2）
        g._rz_center_lock = True
        _schedule_timed_children(ctx, "EndOfOpponentsTurn", Step("ClearRzProtect", []))
        return
    if op == "ClearRzProtect":
        if hasattr(g, "_rz_protect"):
            g._rz_protect = None
        if hasattr(g, "_rz_center_lock"):
            g._rz_center_lock = None
        return
    if op == "PeekStockTop":
        # 自分のストックを1枚選び、見てよい（RZ/SE35-24；查看后放回）
        if p.stock:
            ci = p.stock[-1]
            g.log(f"    [查看] {p.name} 查看库存 1 张")
            try:
                from .abilities import _show_flipped as _sf
                _sf(ctx, f"{p.name} 查看ストック", [ci])
            except Exception:
                pass
        return
    if op == "OpponentPickRevealedToHand":
        # RZ/S55-033：公开的 2 张中对手选 1 张キャラ/イベント→你手札，残り→你控室
        pk = getattr(ctx, "peeked", None) or []
        elig = [c for c in pk if c.zone in ("deck", "peeked")]
        if not elig:
            elig = pk
        if not elig:
            return
        opp_ctrl = (g.controller_p2 if g.other(p) is g.players[1]
                    else getattr(g, "controller_p1", None))
        picked = []
        if opp_ctrl is not None and getattr(opp_ctrl, "choose_cards", None):
            try:
                picked = list(opp_ctrl.choose_cards(
                    EffectContext(g, g.other(p), ctx.source, opp_ctrl), elig, 1, 1,
                    prompt="选择公开的1张卡加入对方手牌") or [])
            except Exception:
                picked = []
        if not picked:
            picked = elig[:1]
        for ci in picked:
            _move(ctx, ci, "hand")
        for ci in list(pk):
            if ci not in picked and ci.zone != "hand":
                _move(ctx, ci, "waitingroom")
        return
    if op == "ShuffleStockSelf":
        # 自分のストック置場をシャッフルする（RZ/SE35-38）
        if len(p.stock) > 1:
            random.shuffle(p.stock)
            g.log("    [效果] ストック置場をシャッフル")
        return
    if op == "RzResetClockCharsWRToDeck":
        # RZ/S46-068：自分のクロック全→控室 + 全プレイヤーのキャラ全→手札
        # （マーカーも控室へ）+ 各プレイヤー控室全→山札 + 洗牌
        for ci in list(p.clock):
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
        p.clock = []
        for pl in (p, g.other(p)):
            for pos in list(pl.stage.keys()):
                ci = pl.stage[pos]
                if ci is not None:
                    pl.stage[pos] = None
                    if getattr(ci, "markers", None):
                        for mk in list(ci.markers):
                            ci.markers.remove(mk)
                            mk.zone = "waitingroom"
                            pl.waiting_room.append(mk)
                    ci.zone = "hand"
                    pl.hand.append(ci)
            for ci in list(pl.waiting_room):
                ci.zone = "deck"
                pl.deck.append(ci)
            for _enc in list(pl.waiting_room):
                _enc._encore_offer = False
            pl.waiting_room = []
            g.shuffle(pl)
        return
    if op == "ClearStageKeepSource":
        # このカード以外のすべてのプレイヤーのキャラすべてを、控え室に置く
        # （BAV/W112-041/041SP 多选一能力的选项①）。
        # ⚠ 逐行镜像 RzClearStageKeepSource 的**前半**，**故意不含**其后半的两段：
        #   ①「全プレイヤー控室→山札+洗牌」②「源卡自身的マーカー→控室」
        #   —— 那两段属于 RZ/S46-080 自己的文本，本卡没有；照抄会多洗一次牌、多搬一次标记。
        for pl in (p, g.other(p)):
            for pos in list(pl.stage.keys()):
                ci = pl.stage[pos]
                if ci is not None and ci is not ctx.source:
                    pl.stage[pos] = None
                    if getattr(ci, "markers", None):
                        for mk in list(ci.markers):
                            ci.markers.remove(mk)
                            mk.zone = "waitingroom"
                            pl.waiting_room.append(mk)
                    ci.zone = "waitingroom"
                    pl.waiting_room.append(ci)
        return
    if op == "RzClearStageKeepSource":
        # RZ/S46-080 段2：此カード以外の全プレイヤー舞台キャラ→控室 + 此卡マーカー全→控室
        # + 全プレイヤー控室→山札 + 洗牌
        for pl in (p, g.other(p)):
            for pos in list(pl.stage.keys()):
                ci = pl.stage[pos]
                if ci is not None and ci is not ctx.source:
                    pl.stage[pos] = None
                    if getattr(ci, "markers", None):
                        for mk in list(ci.markers):
                            ci.markers.remove(mk)
                            mk.zone = "waitingroom"
                            pl.waiting_room.append(mk)
                    ci.zone = "waitingroom"
                    pl.waiting_room.append(ci)
        if ctx.source is not None and getattr(ctx.source, "markers", None):
            for mk in list(ctx.source.markers):
                ctx.source.markers.remove(mk)
                mk.zone = "waitingroom"
                p.waiting_room.append(mk)
        for pl in (p, g.other(p)):
            for ci in list(pl.waiting_room):
                ci.zone = "deck"
                pl.deck.append(ci)
            for _enc in list(pl.waiting_room):
                _enc._encore_offer = False
            pl.waiting_room = []
            g.shuffle(pl)
        return
    if op == "OpponentDeckTopPickToWR":
        # RZ/S55-028：相手山札上N枚まで見てM枚まで選び→控室、残り→山札に戻し相手シャッフル
        n = _num(ctx, args[0]) if args else 4
        m = _num(ctx, args[1]) if len(args) > 1 else n
        opp = g.other(p)
        opp_ctrl = (g.controller_p2 if opp is g.players[1]
                    else getattr(g, "controller_p1", None))
        flipped = []
        for _ in range(n):
            if not opp.deck:
                g.do_refresh(opp)
            if opp.deck:
                flipped.append(opp.deck.pop())
        if not flipped:
            return
        picked = []
        if opp_ctrl is not None and getattr(opp_ctrl, "choose_cards", None):
            try:
                picked = list(opp_ctrl.choose_cards(
                    EffectContext(g, opp, ctx.source, opp_ctrl), flipped, 0, m,
                    prompt=f"选择对手卡组顶翻出的卡送入休息室（至多 {m} 张）") or [])
            except Exception:
                picked = []
        if not picked:
            picked = flipped[:m]
        for ci in picked:
            if ci in opp.deck:
                opp.deck.remove(ci)
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
        rest = [c for c in flipped if c not in picked]
        for ci in reversed(rest):
            ci.zone = "deck"
            opp.deck.append(ci)
        g.shuffle(opp)
        return
    if op == "SendClockBottomToWaitingRoomUpTo":
        # 『自分のクロックの下からN枚までを、控え室に置く』：至多 N 张（可 0），玩家选择
        n = _num(ctx, args[0]) if args else 1
        pool = list(p.clock[:max(0, n)])           # 时钟区底部 = index 0 起
        if pool:
            picked = _choose_cards(ctx, pool, 0, len(pool),
                                   prompt="选择要送入休息室的时钟区底部卡（至多 %d 张，可不选）" % n)
            for ci in picked:
                g._remove_from_zone(ci)
                ci.zone = "waitingroom"
                p.waiting_room.append(ci)
                g.log(f"    [移动] {ci.card.name}: clock(bottom) -> waitingroom")
        return
    if op == "ClockTopToWaitingRoomUpTo":
        # 『自分のクロックの上からN枚までを、控え室に置く』：至多 N 张（可 0）
        n = _num(ctx, args[0]) if args else 1
        pool = list(reversed(p.clock[-max(0, n):])) if p.clock else []
        if pool:
            picked = _choose_cards(ctx, pool, 0, len(pool),
                                   prompt="选择要送入休息室的时钟区顶部卡（至多 %d 张，可不选）" % n)
            for ci in picked:
                g._remove_from_zone(ci)
                ci.zone = "waitingroom"
                p.waiting_room.append(ci)
                g.log(f"    [移动] {ci.card.name}: clock(top) -> waitingroom")
        return
    if op == "DeckTopToStockUpTo":
        # 『自分の山札の上からN枚までを、ストック置場に置く』：至多 N 张（可 0）
        n = _num(ctx, args[0]) if args else 1
        pool = list(reversed(_deck_top_cards(p, max(0, n))))   # 牌库顶 = 末尾
        if pool:
            picked = _choose_cards(ctx, pool, 0, len(pool),
                                   prompt="选择要放入库存的牌库顶卡（至多 %d 张，可不选）" % n)
            for ci in picked:
                g._remove_from_zone(ci)
                ci.zone = "stock"
                p.stock.append(ci)
                g.log(f"    [移动] {ci.card.name}: deck(top) -> stock")
        return
    if op == "DeckTopToStockBottomUpTo":
        # 『自分の山札の上からN枚までを、ストック置場の下に置く』：至多 N 张（可 0）
        n = _num(ctx, args[0]) if args else 1
        pool = list(reversed(_deck_top_cards(p, max(0, n))))
        if pool:
            picked = _choose_cards(ctx, pool, 0, len(pool),
                                   prompt="选择要放入库存底部的牌库顶卡（至多 %d 张，可不选）" % n)
            for ci in picked:
                g._remove_from_zone(ci)
                ci.zone = "stock"
                p.stock.insert(0, ci)
                g.log(f"    [移动] {ci.card.name}: deck(top) -> stock(bottom)")
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "StockTopToWRUpTo":
        # 『自分のストックの上からN枚までを、控え室に置く』：至多 N 张（可 0）
        n = _num(ctx, args[0]) if args else 1
        pool = list(reversed(p.stock[-max(0, n):])) if p.stock else []
        if pool:
            picked = _choose_cards(ctx, pool, 0, len(pool),
                                   prompt="选择要送入休息室的库存顶部卡（至多 %d 张，可不选）" % n)
            for ci in picked:
                g._remove_from_zone(ci)
                ci.zone = "waitingroom"
                p.waiting_room.append(ci)
                g.log(f"    [移动] {ci.card.name}: stock(top) -> waitingroom")
        return
    if op == "AllPlayersClockBottomToWRUpTo":
        # 『すべてのプレイヤーは自分のクロックの下からN枚までを、控え室に置く』：各自至多 N 张（可 0）
        n = _num(ctx, args[0]) if args else 1
        for pl in (p, g.other(p)):
            pool = list(pl.clock[:max(0, n)])
            if not pool:
                continue
            picked = _choose_cards(ctx, pool, 0, len(pool),
                                   prompt="%s：选择要送入休息室的时钟区底部卡（至多 %d 张，可不选）" % (pl.name, n))
            for ci in picked:
                g._remove_from_zone(ci)
                ci.zone = "waitingroom"
                pl.waiting_room.append(ci)
                g.log(f"    [移动] {ci.card.name}: clock(bottom) -> waitingroom（{pl.name}）")
        return
    if op == "AllPlayersClockToWR":
        # すべてのプレイヤーは自分のクロックの上からN枚までを、控え室に置く
        n = _num(ctx, args[0]) if args else 1
        for pl in (p, g.other(p)):
            for _ in range(max(0, n)):
                if not pl.clock:
                    break
                ci = pl.clock.pop()
                ci.zone = "waitingroom"
                pl.waiting_room.append(ci)
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "AllPlayersClockBottomToWR":
        # すべてのプレイヤーは自分のクロックの下からN枚までを、控え室に置く（AMG/W121-039）
        # 时钟区底部 = index 0（与 SendClockBottomToWaitingRoom 同口径）
        n = _num(ctx, args[0]) if args else 1
        for pl in (p, g.other(p)):
            for _ in range(max(0, n)):
                if not pl.clock:
                    break
                ci = pl.clock.pop(0)
                ci.zone = "waitingroom"
                pl.waiting_room.append(ci)
                g.log(f"    [移动] {ci.card.name}: clock(bottom) -> waitingroom（{pl.name}）")
        return
    if op == "StockAllToWaitingRoom":
        # 自分のストックすべてを、控え室に置く
        n = len(p.stock)
        for ci in list(p.stock):
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
        ctx.stock_all_count = n
        return
    if op == "WaitingRoomToStockSameCount":
        # 控え室からカードを同じ枚数選び、ストック置場に置く
        if p.stock:
            g.log(f"    [效果] 库存非空，跳过同数换回")
            return
        n = getattr(ctx, "stock_all_count", 0) or 0
        pool = list(p.waiting_room)
        picked = _choose_cards(ctx, pool, n, n, prompt="选择要放入库存区的手牌（与库存数相同）") if pool else []
        for ci in picked:
            g._remove_from_zone(ci)
            ci.zone = "stock"
            p.stock.append(ci)
        g.shuffle(p)
        return
    if op == "OpponentWRLevelToOldPosition":
        # 相手は自分の控え室のレベルN以下のキャラを1枚まで選び、そのキャラがいた枠に
        # 置く：选择权给对方（效果方的对手），放回刚被送走卡的空枠
        opp = g.other(p)
        n = int(args[0]) if args else 0
        pool = [c for c in opp.waiting_room if c.is_character and c.level <= n]
        if pool:
            ctrl_opp = (getattr(g, "controller_p2", None) if opp is g.players[1]
                        else getattr(g, "controller_p1", None))
            sub = EffectContext(g, opp, ctx.source, ctrl_opp)
            sub.trigger = ctx.trigger
            picked = _choose_cards(sub, pool, 0, 1,
                                   prompt="选择自己休息室要放回舞台的角色（可不选）") if pool else []
            for ci in picked:
                pos = getattr(g, "_last_opp_vacated", None)
                if pos is None or opp.stage.get(pos) is not None:
                    pos = g.first_free_stage(opp)
                if pos < 0:
                    continue
                g._remove_from_zone(ci)
                ci.zone = "stage"
                opp.stage[pos] = ci
                ci.state = "stand"
                g.log(f"    [移动] {ci.card.name} 上场（对方选，枠{pos}）")
        return
    if op == "OpponentStockAllToWRThenBack":
        # 相手は自分のストックすべてを、控え室に置き、山札の上から同じ枚数をストック置場に置く
        opp = g.other(p)
        n = len(opp.stock)
        for ci in list(opp.stock):
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
        g.shuffle(opp)
        for _ in range(n):
            if not opp.deck:
                g.do_refresh(opp)
                if not opp.deck:
                    break
            ci = opp.deck.pop()
            ci.zone = "stock"
            opp.stock.append(ci)
        g.log(f"    [效果] 对方库存 {n} 张洗回后重置于库存")
        return
    if op == "OpponentStockAllToDeckAndBack":
        # 相手は自分のストックすべてを、山札に戻し、シャッフルし、上から同じ枚数をストック置場に置く
        opp = g.other(p)
        n = len(opp.stock)
        for ci in list(opp.stock):
            g._remove_from_zone(ci)
            ci.zone = "deck"
            opp.deck.append(ci)
        g.shuffle(opp)
        for _ in range(n):
            if not opp.deck:
                g.do_refresh(opp)
                if not opp.deck:
                    break
            ci = opp.deck.pop()
            ci.zone = "stock"
            opp.stock.append(ci)
        g.log(f"    [效果] 对方库存 {n} 张洗回后重置于库存")
        return
    if op == "OpponentDeckBottomPeekCXToClock":
        # 相手の山札を下からN枚まで見て、CXを1枚まで選びクロック置場に置き、残りを控え室に置く（311 W82-079）
        n = _num(ctx, args[0]) if args else 5
        opp = g.other(p)
        cards = []
        for _ in range(n):
            if not opp.deck:
                g.do_refresh(opp)
                if not opp.deck:
                    break
            cards.append(opp.deck.pop(0))
        if not cards:
            return
        g.log(f"    [查看] {p.name} 查看对方卡组底 {len(cards)} 张")
        _show_flipped(ctx, f"查看对方卡组底 {len(cards)} 张", cards)
        chosen = [c for c in cards if c.card.is_climax]
        if chosen:
            picked = chosen[:1]
            for ci in picked:
                ci.zone = "clock"
                opp.clock.append(ci)
                g.check_level_up(opp)
        for ci in cards:
            if ci.zone != "clock":
                ci.zone = "waitingroom"
                opp.waiting_room.append(ci)
        return
    if op == "OpponentDeckBottomToWaitingRoom":
        # 相手の山札の下からN枚を、控え室に置く（对方卡组底→休息室）
        n = _num(ctx, args[0]) if args else 1
        opp = g.other(p)
        moved = []
        for _ in range(n):
            if not opp.deck:
                g.do_refresh(opp)
                if not opp.deck:
                    break
            ci = opp.deck.pop(0)   # 底部（最早放入）
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
            moved.append(ci)
            # [NIK-69b] 逐张**在循环内**记卡名：`[刷新]` 因此会天然夹在
            #   「旧牌库最后一张」与「刷新后新牌库的 N 张」之间，一眼看出跨库边界。
            g.log(f"    [展示] {p.name} 翻出对手牌库底：{ci.card.name}")
        ctx.milled_cards.extend(moved)
        g.log(f"    [移动] 对方卡组底 {len(moved)} 张 -> 休息室")
        return
    if op == "Shuffle":
        g.shuffle(p)
        return
    if op == "OpponentShuffle":
        g.shuffle(g.other(p))
        return
    if op == "OpponentWaitingRoomToDeck":
        # 相手の控え室のカードをN枚まで選び、相手の山札に戻す（洗入）
        opp = g.other(p)
        n = _num(ctx, args[0]) if args else 1
        pool = [c for c in opp.waiting_room]
        chosen = _choose_cards(ctx, pool, 0, n, prompt=f"选择对方休息室要放回山札的卡") if pool else []
        for ci in chosen:
            g._remove_from_zone(ci)
            ci.zone = "deck"
            opp.deck.append(ci)
        if chosen:
            g.shuffle(opp)
        return
    if op == "OpponentWRToDeckKeepClimax":
        # 相手は自分の控え室のクライマックスを1枚選び（留下），そのカード以外の
        # 控え室のカードすべてを山札に戻し、シャッフルする
        opp = g.other(p)
        cxs = [c for c in opp.waiting_room if c.card.is_climax]
        keep = None
        if cxs:
            # 「1枚選び」的主体是**相手**：必须问对手的控制器。不能用 `_choose_cards`
            # ——它走 `ctx.controller`＝效果控制者（我方），等于**我方替对手选**留哪张
            #（会为自己挑、损害对手），且 `nmin=0` 还允许返回空列表（旧代码 `[0]` 会 IndexError）。
            opp_ctrl = (getattr(g, "controller_p2", None) if opp is g.players[1]
                        else getattr(g, "controller_p1", None))
            if opp_ctrl is not None:
                _picked = opp_ctrl.choose_cards(ctx, list(cxs), 1, 1,
                                                prompt="选择对方休息室要留下的高潮卡")
            else:
                _picked = cxs[:1]
            keep = _picked[0] if _picked else cxs[0]
        moved = False
        for ci in list(opp.waiting_room):
            if ci is keep:
                continue
            g._remove_from_zone(ci)
            ci.zone = "deck"
            opp.deck.append(ci)
            moved = True
        if moved:
            g.shuffle(opp)
        return
    if op == "ClearTargets":
        ctx.targets = []
        return
    if op == "CheckForEmptyDeck":
        # 若牌库为空则刷新（用于防止空牌库判负的场合）
        if not p.deck:
            g.do_refresh(p)
        return
    if op == "SendFromMemoryToWaitingRoom":
        # 记忆区 -> 休息室（可带条件）
        cond = " ".join(args)
        for ci in [c for c in p.memory if not cond or _eval(ctx, cond, that=c)]:
            g.move_to(ci, "waitingroom")
        return
    if op == "SendToMemoryFaceDown":
        # 背面朝上送入记忆区（标记 facedown）
        for ci in list(ctx.targets):
            _move(ctx, ci, "memory")
            ci.facedown = True
        ctx.targets = []
        return
    if op == "FlipFaceUp":
        for ci in list(ctx.targets or ([ctx.source] if ctx.source is not None else [])):
            ci.facedown = False
        return
    if op == "Sacrifice":
        # 牺牲：目标送入休息室（Sacrifice <n> <cond>）
        n = _num(ctx, args[0]) if args and args[0].isdigit() else 1
        cond = " ".join(args[1:]) if args and args[0].isdigit() else " ".join(args)
        pool = [c for c in ctx.targets if not cond or _eval(ctx, cond, that=c)]
        chosen = _choose_cards(ctx, pool, n, n, prompt="选择要牺牲的卡") if pool else []
        for ci in chosen:
            _move(ctx, ci, "waitingroom")
        return
    if op == "Wait":
        # 短暂停顿（UI 表现；引擎中视为瞬时）
        return
    if op == "Heal":
        # 回血：时计区顶（最后放入，clock[-1]）1 张送休息室
        # [HEAL-1] 记录卡名：这是"卡离开时计区"，不打日志玩家无法确认是否执行
        # （M4A1 GFL/SZ11-003 的「时计区顶1张放置到休息室」即此）。
        if p.clock:
            ci = p.clock.pop()
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            g.log(f"    [移动] {ci.card.name}: clock(top) -> waitingroom（回复）")
        else:
            g.log("    [回复] 时计区为空，无卡可送入休息室")
        return
    if op == "Reverse":
        for ci in ctx.targets:
            if ci.is_character and ci.zone == "stage":
                if _reverse_immune_by_opp_effect(ctx, ci):
                    g.log(f"    [免疫] {ci.card.name} 不被对方角色效果倒置")
                    continue
                ci.state = "reverse"
        return
    if op == "Rest":
        # Rest (no args): rest the chosen targets -- UMP9-style chains choose a
        # target ONCE (ChooseCharacterFromTargets) then Rest + MoveToOpenPosition
        # act on that same target, so no second pick dialog may pop up
        if not args and ctx.targets:
            for ci in ctx.targets:
                if ci.is_character and ci.zone == "stage":
                    ci.state = "rest"
            # RestAndMoveToBackstage（如 運命への抵抗 パック）：横置后把目标
            # 移到后排空位（OpenPositionOfBackstage）
            if getattr(ctx, "_rest_and_move", False):
                _move_targets_to_backstage(ctx)
                ctx._rest_and_move = False
            return
        # Rest N Any|cond  -> rest N own characters
        n = _num(ctx, args[0]) if args else 1
        cond = " ".join(args[1:])
        pool = [c for c in p.all_stage_chars() if not cond or _eval(ctx, cond, that=c)]
        chosen = _choose_cards(ctx, pool, n, n, prompt="选择要横置的角色") if pool else []
        for ci in chosen:
            ci.state = "rest"
        if getattr(ctx, "_cost_rest_ctx", False) and chosen:
            # 费用横置记录（Sak/W123-074『Ｘはこの効果のコストでレストしたキャラのソウル』）
            ctx.cost_rested = list(chosen)
        return
    if op == "RestSelf":
        # 默认レスト源卡；带条件（RestSelf 1 <cond>，如色/名限定站姿卡）则从己方站姿中选 N 张レスト
        if len(args) > 1 or (args and not args[0].isdigit() and args[0] not in ("X", "")):
            n = _num(ctx, args[0]) if args and (args[0].isdigit() or args[0] == "X") else 1
            cond = " ".join(args[1:])
            pool = [c for c in p.all_stage_chars()
                    if c.state == "stand" and (not cond or _eval(ctx, cond, that=c))]
            if len(pool) < n:
                return
            picked = _choose_cards(ctx, pool, n, n, prompt="支付费用：选择要レスト的站姿角色")
            for ci in picked:
                ci.state = "rest"
            return
        if ctx.source is not None:
            ctx.source.state = "rest"
        return
    if op == "SendSelf":
        zone = args[0] if args else "WaitingRoom"
        if ctx.source is not None:
            _move(ctx, ctx.source, zone)
        return
    if op == "LevelZoneCharToWR":
        # あなたのレベル置場の《X》のキャラを1枚控え室に置き、このカードをレベル置場に置く（费用）
        cond = " ".join(args[:1])
        if p.level:
            cands = [ci for ci in p.level if not cond or cond == "Any" or _eval(ctx, cond, that=ci)]
            if cands:
                picked = _choose_cards(ctx, cands, 1, 1, prompt="选择等级区要送去休息室的角色")
                for ci in picked:
                    g.move_to(ci, "waitingroom")
            else:
                return
        if "SelfToLevel" in args and ctx.source is not None:
            g._remove_from_zone(ctx.source)
            ctx.source.zone = "level"
            p.level.append(ctx.source)
            g.log(f"    [移动] {ctx.source.card.name}: -> level")
        return
    if op == "SwapLevelAndWR":
        # 自分のレベル置場のカードと控え室のカードを1枚ずつ選び、入れ替える
        # （可选 cond 过滤控え室候选，如 SwapLevelAndWR HasTrait NIKKE）
        # args 形态：SwapLevelAndWR [wr_cond] 或 [lv_cond, wr_cond]
        # （两参版：等级区候选同样按 lv_cond 过滤——DDD/S129-053 双特征换位）
        lv_cond = args[0] if len(args) > 1 else ""
        wr_cond = " ".join(args[1:] if len(args) > 1 else args)
        if not p.level or not p.waiting_room:
            return
        lv_pool = list(p.level)
        if lv_cond:
            lv_pool = [c for c in lv_pool if _eval(ctx, lv_cond, that=c)]
        wr_pool = list(p.waiting_room)
        if wr_cond:
            wr_pool = [c for c in wr_pool if _eval(ctx, wr_cond, that=c)]
        if not lv_pool or not wr_pool:
            return
        lv = _choose_cards(ctx, lv_pool, 1, 1, prompt="选择等级区要交换的卡") if lv_pool else []
        wr = _choose_cards(ctx, wr_pool, 1, 1, prompt="选择休息室要交换的卡") if wr_pool else []
        if lv and wr:
            a, b = lv[0], wr[0]
            g._remove_from_zone(a)
            g._remove_from_zone(b)
            a.zone = "waitingroom"
            p.waiting_room.append(a)
            b.zone = "level"
            p.level.append(b)
            g.log(f"    [入れ替え] 等级区 {a.card.name} <-> 休息室 {b.card.name}")
        return
    if op == "SwapWRAndMemory":
        # [JP363] ANM/W138：「自分の控え室の《風》のキャラと**思い出置場**の《風》のキャラを1枚ずつ選び、
        #   入れ替えてよい」（`ANM/W138-054`／`090` 族 4 段）——逐行镜像 `SwapLevelAndWR`，只把
        #   等级区换成**回忆区**。args 形态：`SwapWRAndMemory [wr_cond, mem_cond]` 或 `[cond]`（两侧同条件）。
        _wr_cond = args[0] if len(args) > 1 else " ".join(args)
        _mem_cond = " ".join(args[1:]) if len(args) > 1 else _wr_cond
        if not p.waiting_room or not (getattr(p, "memory", None) or []):
            return
        _wr_pool = list(p.waiting_room)
        if _wr_cond:
            _wr_pool = [c for c in _wr_pool if _eval(ctx, _wr_cond, that=c)]
        _mem_pool = list(p.memory)
        if _mem_cond:
            _mem_pool = [c for c in _mem_pool if _eval(ctx, _mem_cond, that=c)]
        if not _wr_pool or not _mem_pool:
            return
        _wr = _choose_cards(ctx, _wr_pool, 1, 1, prompt="选择休息室要交换的卡")
        _mem = _choose_cards(ctx, _mem_pool, 1, 1, prompt="选择回忆区要交换的卡")
        if _wr and _mem:
            _a, _b = _wr[0], _mem[0]
            g._remove_from_zone(_a)
            g._remove_from_zone(_b)
            _a.zone = "memory"
            p.memory.append(_a)
            _b.zone = "waitingroom"
            p.waiting_room.append(_b)
            g.log(f"    [入れ替え] 休息室 {_a.card.name} <-> 回忆区 {_b.card.name}")
        return
    if op == "SwapLevelAndStage":
        # 自分のレベル置場の《X》のキャラと舞台のキャラを1枚ずつ選び、入れ替える
        # （BAV/W129-075/075EX/075S）。逐行镜像 SwapLevelAndWR，只改一点：
        # 第二来源是**舞台**（位置字典 p.stage）而非控え室 ⇒ 必须"插回原位置"，
        # 否则角色会出现在错误格子上。
        # args 约定同兄弟：单参 = 第二来源的条件；双参 = [lv_cond, second_cond]。
        lv_cond = args[0] if len(args) > 1 else ""
        st_cond = " ".join(args[1:] if len(args) > 1 else args)
        if not p.level:
            return
        lv_pool = list(p.level)
        if lv_cond:
            lv_pool = [c for c in lv_pool if _eval(ctx, lv_cond, that=c)]
        st_pool = list(p.all_stage_chars())
        if st_cond:
            st_pool = [c for c in st_pool if _eval(ctx, st_cond, that=c)]
        if not lv_pool or not st_pool:
            return
        lv = _choose_cards(ctx, lv_pool, 1, 1, prompt="选择等级区要交换的卡") if lv_pool else []
        st = _choose_cards(ctx, st_pool, 1, 1, prompt="选择舞台上要交换的キャラ") if st_pool else []
        if lv and st:
            a, b = lv[0], st[0]
            pb = next((pos for pos, ci in p.stage.items() if ci is b), None)
            if pb is None:
                return
            g._remove_from_zone(a)
            g._remove_from_zone(b)
            p.stage[pb] = None
            a.zone = "stage"
            p.stage[pb] = a
            b.zone = "level"
            p.level.append(b)
            g.log(f"    [入れ替え] 等级区 {a.card.name} <-> 舞台 {b.card.name}")
        return
    if op == "LevelSwapHandOrWR":
        # レベル置場キャラ1→手札 + 手札か控え室のカード1→レベル置場（DDD/S118-075 事件）
        if not p.level:
            return
        lv = _choose_cards(ctx, list(p.level), 1, 1, prompt="选择要回手牌的等级区卡") if p.level else []
        if not lv:
            return
        ci = lv[0]
        g._remove_from_zone(ci)
        ci.zone = "hand"
        p.hand.append(ci)
        pool = list(p.hand) + list(p.waiting_room)
        up = _choose_cards(ctx, pool, 1, 1, prompt="选择要放入等级区的卡（手牌或休息室）") if pool else []
        if up:
            u = up[0]
            g._remove_from_zone(u)
            u.zone = "level"
            p.level.append(u)
        return
    if op == "CxMarkerReplacement":
        # CXコンボ 换装（DDD/S118-003）：控室双名卡1枚→source 格（站姿登场）+ source→
        # 该卡下 marker（表向き）+ ターン終わりに相互換位回摆（EndOfMyTurn schedule）
        if ctx.source is None or getattr(ctx.source, "zone", "") != "stage":
            return
        src = ctx.source
        pos = src.position if getattr(src, "position", None) is not None else -1
        if pos < 0:
            return
        names = [x for x in " ".join(args).split("|") if x]
        cond = " || ".join("NameEquals " + n for n in names) if names else "Any"
        pool = [c for c in p.waiting_room if _eval(ctx, cond, that=c)]
        if not pool:
            return
        wr = _choose_cards(ctx, pool, 1, 1, prompt="选择要换装登场的休息室角色")
        if not wr:
            return
        ci = wr[0]
        g._remove_from_zone(ci)
        ci.zone = "stage"
        ci.state = "stand"
        p.stage[pos] = ci
        _fire_placed_on_stage(ctx, ci, "waitingroom", fire_play=True)
        g._remove_from_zone(src)
        src.zone = "marker"
        src.face_down = False
        src._cx_pos = pos
        ci.markers.append(src)
        # ターン終わりに相互換位回摆
        try:
            ctx.targets = [ci]
            _schedule_timed_children(ctx, "EndOfMyTurn",
                                     Step("_cx_swap_back", [],
                                          children=[Step("CxMarkerSwapBack", [])]))
        except Exception:
            pass
        return
    if op == "CxMarkerSwapBack":
        # ターン終わり：marker 中的源卡放回原格，登场的休息室卡收回为源卡的 marker
        ci = ctx.targets[0] if getattr(ctx, "targets", None) else None
        src = ctx.source
        if ci is None or src is None:
            return
        pos = getattr(src, "_cx_pos", None)
        if pos is None:
            return
        if src in getattr(ci, "markers", []):
            ci.markers.remove(src)
        src.zone = "stage"
        src.state = "stand"
        p.stage[pos] = src
        _fire_placed_on_stage(ctx, src, "marker", fire_play=True)
        g._remove_from_zone(ci)
        ci.zone = "marker"
        ci.face_down = False
        src.markers.append(ci)
        src._cx_pos = None
        return
    if op == "GattaiOnSlot":
        # 合体正文（RZ/S68-036、DDD/S118-006/027/T07 等）：检索到的完全体 Y 置 source
        # 同枠（站姿登场）；source 旧マーカー全部 + source 自身 → Y 下表向きマーカー。
        # 登场触发：山札型（args[0]=="deck"，默认）= 合体専用广播 OnPlayGattai
        # （「…か『合体』で舞台に置かれた時」句のみ誘発；デッキ/山札から置かれた時句は
        #   誘発しない——チェンジ族の OnPlayChange と同口径）；控え室型（"wr"）=
        #   来源準拠 OnPlayedFromWR（SBY/W64-038 等、テキストに『合体』語なし）。
        prev = "gattai"
        if args and str(args[0]).lower() in ("wr", "waitingroom"):
            prev = "wr"
        src = ctx.source
        if src is None or getattr(src, "zone", "") != "stage":
            return
        if not ctx.targets:
            return
        ci = ctx.targets[0]
        pos = getattr(src, "position", None)
        if pos is None or pos < 0 or pos not in p.stage:
            return
        g._remove_from_zone(ci)
        ci.zone = "stage"
        ci.state = "stand"
        p.stage[pos] = ci
        _fire_placed_on_stage(ctx, ci, "wr" if prev == "wr" else "gattai")
        for m in list(src.markers):
            src.markers.remove(m)
            m.zone = "marker"
            m.face_down = False
            ci.markers.append(m)
        g._remove_from_zone(src)
        src.zone = "marker"
        src.face_down = False
        ci.markers.append(src)
        ctx.targets = []
        return
    if op == "GuardFromMarkerOnSlot":
        # [JP359] WSR：「このカードのマーカーの「X」を1枚選び、このカードがいる枠に**防御キャラとして**
        #   置き、このカードの（下の）マーカーすべてとこのカードをその「X」の下にマーカーとして
        #   好きな順番で表向きに置く」（`OS10/R10-017`／`R10-081` 族 4 段）。
        #   与上行 `GattaiOnSlot` 的三点区别：① 候选来自**本卡标记区**（不是 ctx.targets）；
        #   ② 放置为**横置**（防御角色）；③ **不广播** `OnPlayGattai`（普通效果，非「合体」关键词）。
        #   [JP486] 追加可选参数 **`Upright`**：卡面写「…に**置き**」（未说「防御キャラとして」）时
        #   不应横置（`OS10/R10-072`／`R10-087` 都是这种写法）⇒ 传 `Upright` 则保持直立。
        _upright = "Upright" in [str(a) for a in (args or [])]        # [JP486]
        src = ctx.source
        if src is None or getattr(src, "zone", "") != "stage":
            return
        _name_args = [a for a in (args or []) if str(a) != "Upright"]      # [JP486]
        name = re.sub(r"\s+", "", " ".join(str(a) for a in _name_args))
        pool = [mk for mk in (src.markers or [])
                if name and (re.sub(r"\s+", "", mk.card.name or "") == name)]
        if not pool:
            return
        chosen = _choose_cards(ctx, pool, 1, 1,
                               prompt="选择要作为防御角色放到此卡所在格的标记")
        if not chosen:
            return
        ci = chosen[0]
        pos = getattr(src, "position", None)
        if pos is None or pos < 0 or pos not in p.stage:
            return
        if ci in (src.markers or []):
            src.markers.remove(ci)
        ci.zone = "stage"
        if not _upright:                                                   # [JP486]
            ci.state = "rest"
        p.stage[pos] = ci
        for m in list(src.markers):
            src.markers.remove(m)
            m.zone = "marker"
            m.face_down = False
            ci.markers.append(m)
        g._remove_from_zone(src)
        src.zone = "marker"
        src.face_down = False
        ci.markers.append(src)
        ctx.targets = []
        return
    if op == "NamedMarkerOnSlot":
        # [JP496] `OS10/R10-073`／`-073S`：「あなたは自分の「X」を1枚**選ぶ**。あなたはそのキャラのマーカーの
        #   <条件>のキャラを1枚選び、その「X」がいる枠に置いてよい。そうしたら、その「X」のマーカーすべてと
        #   その「X」を、…その舞台に置かれたキャラのマーカーにする。」
        #   与 `GuardFromMarkerOnSlot` 同构，但：① 源不是 `ctx.source`，而是**场上指定名字**的卡；
        #   ② 候选 marker 需要**条件筛选**（等级≤自己 & 特征）；③ 无需 `Upright` 之外的额外参数。
        name = re.sub(r"\s+", "", str(args[0])) if args else ""
        cond = " ".join(str(a) for a in args[1:])
        src = None
        for _c in p.all_stage_chars():
            if name and re.sub(r"\s+", "", _c.card.name or "") == name:
                src = _c
                break
        if src is None:
            return
        pool = [mk for mk in (src.markers or [])
                if not cond or _eval(ctx, cond, that=mk)]
        if not pool:
            return
        chosen = _choose_cards(ctx, pool, 1, 1, prompt="选择要放到该格的角色")
        if not chosen:
            return
        ci = chosen[0]
        pos = getattr(src, "position", None)
        if pos is None or pos < 0 or pos not in p.stage:
            return
        if ci in (src.markers or []):
            src.markers.remove(ci)
        ci.zone = "stage"
        p.stage[pos] = ci
        for m in list(src.markers):
            src.markers.remove(m)
            m.zone = "marker"
            m.face_down = False
            ci.markers.append(m)
        g._remove_from_zone(src)
        src.zone = "marker"
        src.face_down = False
        ci.markers.append(src)
        ctx.targets = []
        return
    if op == "SelfUnderSlotChar":
        # [JP497] `OS10/R10-086`／`-086S`（チェンジ）：「このカードのマーカー**か**自分の控え室の、「X」を1枚選び、
        #   このカードがいる枠に置いてよい。そうしたら、**このカードを表向きでそのキャラのマーカーにし**、…」
        #   —— `GuardFromMarkerOnSlot` 的**反向**：新上场的卡在前，**源卡自己**变成它的 marker。
        #   候选来自两个源（本卡标记区 ∪ 休息室）；卡面只说「置いてよい」⇒ 新卡**直立**。
        name = re.sub(r"\s+", "", str(args[0])) if args else ""
        src = ctx.source
        if src is None:
            return
        def _nm(_c):
            return re.sub(r"\s+", "", getattr(_c.card, "name", "") or "")
        pool = [mk for mk in (src.markers or []) if name and _nm(mk) == name]
        pool += [c for c in p.waiting_room if name and _nm(c) == name]
        if not pool:
            return
        chosen = _choose_cards(ctx, pool, 1, 1, prompt="选择要放到此卡所在格的角色")
        if not chosen:
            return
        ci = chosen[0]
        pos = getattr(src, "position", None)
        if pos is None or pos < 0 or pos not in p.stage:
            return
        g._remove_from_zone(ci)
        ci.zone = "stage"
        p.stage[pos] = ci
        g._remove_from_zone(src)
        src.zone = "marker"
        src.face_down = False
        ci.markers.append(src)
        ctx.targets = []
        return
    if op == "OpponentWRToLevelZone":
        # [JP500] `OS12/R12-047`／`-047S`：「あなたは**相手の控え室**のレベルNのカードを1枚選び、
        #   **相手のレベル置場**に置き、…」—— 全仓 grep 无同类 op ⇒ 新增。
        opp = g.other(p)
        lvl = _num(ctx, args[0]) if args else 0
        pool = [c for c in opp.waiting_room
                if int(getattr(c.card, "level", 0) or 0) == int(lvl)]
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 1, 1, prompt="选择对方休息室的卡（放入其等级区）")
        for ci in (picked or []):
            g._remove_from_zone(ci)
            opp.level.append(ci)
            ci.zone = "level"
        return
    if op == "GainLevelToLevelZone":
        # [JP504] `OS12/R12-059`／`-059S`：【永】経験「あなたの**レベル置場**のカード名に「X」を含む
        #   キャラすべてに、レベルを＋N」—— 受体在**等级置场**（不是舞台）⇒ 不用 cont 的 `fixed`，
        #   本 op 自己遍历 `p.level`（cont 语境下用 `cont_level`，与 `GainLevel` 同口径）。
        _cond = " ".join(str(a) for a in args[:-1]) if len(args) > 1 else ""
        _n = _num(ctx, args[-1]) if args else 0
        for _ci in list(p.level):
            if not _cond or _eval(ctx, _cond, that=_ci):
                if ctx.cont_mode:
                    _ci.cont_level += _n
                else:
                    _ci.level_bonus += _n
        return
    if op == "MarkerFromWRToTargetFaceUp":
        # [JP510] `OS12/R12-085`／`-085S`：「自分の控え室のキャラを1枚まで選び、**そのキャラの下に**
        #   マーカーとして表向きに置く」—— 「そのキャラ」= 当前 target（= 本卡的后列角色）。
        #   与 `MarkerFromWRFaceUp`（作**此卡**下 marker）的区别只在**挂载宿主**。
        #   结束后把 `ctx.targets` 设为**那张 marker**（供后续 `ScheduleEffectForTargets` 使用）。
        _host = ctx.targets[0] if ctx.targets else None
        if _host is None or ctx.source is None:
            return
        _cond = " ".join(str(a) for a in args) if args else ""
        _pool = [c for c in p.waiting_room
                 if c.card.is_character and (not _cond or _eval(ctx, _cond, that=c))]
        if not _pool:
            return
        _picked = _choose_cards(ctx, _pool, 1, 1, prompt="选择要作为标记的休息室角色")
        for _ci in (_picked or []):
            g._remove_from_zone(_ci)
            _host.markers.append(_ci)
            _ci.zone = "marker"
            _ci.face_down = False
            ctx.targets = [_ci]
        return
    if op == "PlacedCharOwnerFrontMinusCostX2":
        # 観測置台デバフ（RZ/S68-060）：置かれたカード（extra_target）のオーナー側前列すべて
        # にパワー-（そのカードのコスト×2000）——そのターン中=power_bonus 减算
        placed = getattr(ctx, "extra_target", None)
        if placed is None:
            return
        cost = int(getattr(placed.card, "cost", 0) or 0)
        x = cost * 2000
        owner = getattr(placed, "owner", None)
        g.log(f"    [效果] {getattr(owner, 'name', '?') if owner else '?'} 前列パワー -{x}（{getattr(placed.card, 'name', '?')} コスト×2000）")
        if owner is None:
            return
        for pos in (0, 1, 2):
            ci = owner.stage.get(pos)
            if ci is not None and getattr(ci, "is_character", True):
                ci.power_bonus = (getattr(ci, "power_bonus", 0) or 0) - x
        return
    if op == "RestOtherAndSelf":
        # 他のあなたのキャラを1枚とこのカードをレストする（费用）
        others = [p.stage[pos] for pos in (0, 1, 2, 3, 4)
                  if p.stage.get(pos) is not None and p.stage[pos] is not ctx.source]
        if others:
            picked = _choose_cards(ctx, others, 1, 1, prompt="选择要横置的其他己方角色")
            for ci in picked:
                ci.state = "rest"
        if ctx.source is not None:
            ctx.source.state = "rest"
        return
    if op == "RestNamedAndSelf":
        # あなたのスタンドしている、「名」を1枚とこのカードをレストする（横置站姿指定名+自身费用，477 アイマス）
        name = args[0] if args else ""
        others = [p.stage[pos] for pos in (0, 1, 2, 3, 4)
                  if p.stage.get(pos) is not None and p.stage[pos] is not ctx.source
                  and p.stage[pos].state == "stand"
                  and (p.stage[pos].card.name == name
                       or name in getattr(p.stage[pos].card, "aliases", []))]
        if others:
            picked = _choose_cards(ctx, others, 1, 1, prompt="选择要横置的站姿指定名角色")
            for ci in picked:
                ci.state = "rest"
        if ctx.source is not None:
            ctx.source.state = "rest"
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "RestOtherStandingTraitAndSelf":
        # 他のあなたのスタンドしている《X》のキャラを1枚と、このカードをレストする（151 アイマス W41）
        tr = args[0] if args else ""
        others = [p.stage[pos] for pos in (0, 1, 2, 3, 4)
                  if p.stage.get(pos) is not None and p.stage[pos] is not ctx.source
                  and p.stage[pos].state == "stand" and _trait_has(p.stage[pos], tr)]
        if others:
            picked = _choose_cards(ctx, others, 1, 1, prompt="选择要横置的站姿特征角色")
            for ci in picked:
                ci.state = "rest"
        if ctx.source is not None:
            ctx.source.state = "rest"
        return
    if op == "SendNamedAndSelfMemory":
        # あなたの舞台の「名」を1枚とこのカードを思い出にする（151 アイマス W41）
        name = args[0] if args else ""
        others = [p.stage[pos] for pos in (0, 1, 2, 3, 4)
                  if p.stage.get(pos) is not None and p.stage[pos] is not ctx.source
                  and (p.stage[pos].card.name == name
                       or name in getattr(p.stage[pos].card, "aliases", []))]
        if others:
            picked = _choose_cards(ctx, others, 1, 1, prompt="选择要送入回忆区的指定名角色")
            for ci in picked:
                g._remove_from_zone(ci)
                ci.zone = "memory"
                p.memory.append(ci)
        if ctx.source is not None:
            g._remove_from_zone(ctx.source)
            ctx.source.zone = "memory"
            p.memory.append(ctx.source)
        return
    if op == "PlaceOnBackstage":
        # 目标放置到后列空位（3/4 号位），无空位则任意空位
        for ci in list(ctx.targets):
            prev_zone = ci.zone
            pos = g.first_free_stage(p)
            back = [x for x in (3, 4) if p.stage[x] is None]
            pos = back[0] if back else (pos if pos >= 0 else -1)
            if pos >= 0:
                g._remove_from_zone(ci)
                ci.zone = "stage"
                p.stage[pos] = ci
                ci.state = "rest"
                if prev_zone != "stage":
                    _fire_placed_on_stage(ctx, ci, prev_zone)
            else:
                g.move_to(ci, "waitingroom")
        ctx.targets = []
        return
    if op == "OpponentWaitingRoomToDeckTop":
        # 相手の控え室のカードを1枚まで選び、山札の上に置く
        opp = g.other(p)
        pool = [c for c in opp.waiting_room]
        picked = _choose_cards(ctx, pool, 0, 1, prompt="选择对方休息室要放回卡组顶的卡") if pool else []
        for ci in picked:
            g._remove_from_zone(ci)
            ci.zone = "deck"
            opp.deck.insert(0, ci)
        return
    if op == "PlaceOnStage":
        # 效果放台：args token —— 'AnySlot'=舞台の好きな枠（可覆盖选枠，2026-09-10 裁定）；
        # 'Rest'=レストで置く（显式）；默认=空位 + stand（用户裁定：效果放台默认 stand）。
        if ctx.targets:
            ci = ctx.targets[0]
            _rest = "Rest" in args
            if "AnySlot" in args:
                _place_any_slot(ctx, ci, rest=_rest)
            else:
                _place_open_slot(ctx, ci, rest=_rest,
                                 prompt=f"选择 {ci.card.name} 放置的舞台空位")
        ctx.targets = []
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "PlaceSelfOnSourceSlotRest":
        # 『このカードをこのカードがいた枠に【レスト】して置いてよい』（KJ8/S123-064 赋予能力）
        # 自身离场后回到原枠并以レスト状态登场（枠被占则退回任意空位）
        ci = ctx.source
        if ci is None or ci.zone == "stage":
            return
        prev_zone = ci.zone
        pos = getattr(ci, "_last_stage_pos", None)
        if pos is not None and ctx.player.stage.get(pos) is None:
            g.move_to(ci, "stage", pos)
        else:
            _move(ctx, ci, "stage")
        if ci.zone == "stage":
            ci.state = "rest"
            if prev_zone != "stage":
                _fire_placed_on_stage(ctx, ci, prev_zone)
            g.log(f"    [移动] {ci.card.name}: {prev_zone} -> stage（原枠レスト）")
        return
    if op == "PlaceOnSourceSlotRest":
        # 『…を1枚選び、このカードがいた枠に【レスト】して置く』（KJ8/S123-054）
        ci = ctx.targets[0] if ctx.targets else None
        if ci is not None:
            prev_zone = ci.zone
            pos = getattr(ctx.source, "_last_stage_pos", None) if ctx.source is not None else None
            if pos is not None and ctx.player.stage.get(pos) is None:
                g.move_to(ci, "stage", pos)
            else:
                _move(ctx, ci, "stage")
            if ci.zone == "stage":
                ci.state = "rest"
                if prev_zone != "stage":
                    _fire_placed_on_stage(ctx, ci, prev_zone)
                g.log(f"    [移动] {ci.card.name}: {prev_zone} -> stage（原枠レスト）")
        ctx.targets = []
        return
    if op == "PlaceOnSourceSlot":
        # 『このカードがいた枠に置く』：把 targets[0] 放到效果源卡离开前所在枠
        # （source 通常已被送走；枠空出则原位 stand 登场，被占则退回任意空位）
        ci = ctx.targets[0] if ctx.targets else None
        if ci is not None:
            prev_zone = ci.zone
            pos = getattr(ctx.source, "_last_stage_pos", None) if ctx.source is not None else None
            if pos is not None and ctx.player.stage.get(pos) is None:
                g.move_to(ci, "stage", pos)
                ci.state = "stand"
                if prev_zone != "stage":
                    _fire_placed_on_stage(ctx, ci, prev_zone)
            else:
                _move(ctx, ci, "stage")
                if ci.zone == "stage":
                    ci.state = "stand"
        ctx.targets = []
        # チェンジ换装放台（current_ab 带 Change tag）：对放台卡广播 OnPlayChange
        # （「…か『チェンジ』で舞台に置かれた時」双时机句 10 变体；同枠 stand 落位）
        if ci is not None and ci.zone == "stage":
            try:
                _ch_ab = getattr(ctx, "current_ab", None)
                if _ch_ab is not None and "Change" in (getattr(_ch_ab, "tags", None) or []):
                    from .abilities import trigger_auto as _ta_ch
                    _ta_ch(ctx.game, ctx.player, "OnPlayChange", source=ci,
                           controller=ctx.controller)
            except Exception:
                pass
        if ci is not None and ci.zone == "stage":
            ctx.last_placed = ci
        return
    if op == "Reveal" or op == "RevealTargets":
        mx = getattr(ctx, "_search_max", None)
        shown = ctx.targets[:mx] if mx is not None else ctx.targets
        # 集中回收类效果：展示集中翻开的卡（玩家需要看到翻的 N 张），
        # 而非随后搜索/选中的卡（如 RO635: Brainstorm 5 -> RevealTargets）
        if ctx.brainstormed_cards:
            shown = ctx.brainstormed_cards
        # Brainstorm 已展示过翻卡：不再重复展示（窗口与日志都只一次）
        if getattr(ctx, "brainstorm_shown", False):
            shown = []
        for ci in shown:
            g.log(f"    [展示] {p.name} 展示：{ci.card.name}")
        # climax OnPlay effects resolve without popups (mandatory effect)
        if not getattr(ctx, "climax_auto", False) and shown \
                and not getattr(ctx, "_suppress_reveal", False):
            _show_flipped(ctx, f"展示 {len(shown)} 张", shown)
        return
    if op == "RevealUpTo":
        # 産物側に 2 形式が混在：["Deck", N]（zone 明示）と [N]（枚数のみ）——
        # 枚数のみ形式は args[0] を zone と誤解釈して空振りするため両対応（THP/S130-064 等）
        a0 = args[0] if args else ""
        if len(args) >= 2:
            zone, n = args[0], _num(ctx, args[1])
        elif a0 and (str(a0).isdigit() or str(a0) in ("X", "Ｘ")):
            zone, n = "Deck", _num(ctx, a0)
        else:
            zone, n = (a0 or "Deck"), 1
        cards = _zone_top(ctx, zone, n)
        # 交互式逐张翻开（人类玩家）：弹窗显示"最多 N 张 + 翻开/结束"，
        # 玩家决定实际翻开几张后再进入选择/处理。
        # 方向约定：面板第 1 张翻开 = 牌库顶卡 → 展示序传 reversed(cards)
        # （cards 本身保持 底→顶），已翻开的 k 张 = 牌库最顶 k 张 = cards[-k:]
        ctrl = ctx.controller
        if cards and ctrl is not None and getattr(ctrl, "is_human", False):
            rv = getattr(ctrl, "reveal_up_to", None)
            if rv is not None:
                try:
                    k = rv(list(reversed(cards)), len(cards), f"检视牌库顶（至多 {n} 张）")
                    if not isinstance(k, int) or k < 0:
                        k = 0
                    cards = cards[-k:] if k else []
                except Exception:
                    pass
                    pass
        for ci in cards:
            g.log(f"    [展示] {p.name} 展示牌库顶：{ci.card.name}")
        ctx.peeked = cards
        ctx.targets = cards
        ctx.peek_scope = list(cards)      # [R342] 检索范围＝刚翻开的这 N 张
        return
    if op == "Peek" or op == "PeekTop":
        zone = args[0] if args else "Deck"
        n = _num(ctx, args[1]) if len(args) > 1 else 1
        ctx.peeked = _zone_top(ctx, zone, n)
        ctx.targets = ctx.peeked
        # the player always needs to see what was peeked before a follow-up
        # question (own deck peek for RO635/IDW, opponent peeks for Easy Revenge)
        opp_side = zone.lower() in ("opponentdeck", "bottomofopponentdeck", "opponentdeckbottom")
        if opp_side:
            g.log(f"    [查看] {p.name} 查看对手卡组 {len(ctx.peeked)} 张")
            _show_flipped(ctx, f"查看对手卡组 {len(ctx.peeked)} 张", ctx.peeked)
        elif not getattr(ctx, "climax_auto", False) and ctx.peeked:
            # 自己的检视：弹窗展示并等待确认后再继续后续效果
            g.log(f"    [查看] {p.name} 检视卡组顶 {len(ctx.peeked)} 张")
            ctrl = ctx.controller
            cf = getattr(ctrl, "confirm_flipped", None) if ctrl is not None else None
            if ctrl is not None and getattr(ctrl, "is_human", False) and cf is not None:
                try:
                    cf(f"检视卡组 {len(ctx.peeked)} 张", ctx.peeked)
                except Exception:
                    _show_flipped(ctx, f"检视卡组 {len(ctx.peeked)} 张", ctx.peeked)
            else:
                _show_flipped(ctx, f"检视卡组 {len(ctx.peeked)} 张", ctx.peeked)
        return
    if op == "EndPeek":
        ctx.peeked = []
        ctx.peek_scope = None
        ctx.targets = []
        return
    if op == "Reorder":
        # 检视后以任意顺序放回卡组顶（人类玩家重排；AI/默认保持原顺序）
        # [NIK-52] 被检视的卡也可能只挂在 ctx.targets（`TargetTop` 不设 peeked）——
        #   原实现只读 ctx.peeked ⇒ 不弹窗、不重排，卡留在牌库顶由后续 DrawCard 直接抽走
        #   （GFL/SZ11-037「控顶抽牌」实测：没询问玩家就抽了）。
        # [NIK-52b] 顺序约定照 `_own_top_arange`：peeked/targets 是「内→顶」⇒ 反转成
        #   「顶→下」交给 `_player_reorder`（内部即 controller.reorder_cards），
        #   再按「底→顶」逐个 append 放回。
        _inner = list(ctx.peeked) or list(ctx.targets or [])
        for ci in reversed(_player_reorder(ctx, list(reversed(_inner)))):
            # 通用多区移除：`_remove_from_zone` 不处理 deck（否则卡片会重复出现）
            for _lst in (p.deck, p.waiting_room, p.hand, p.clock, p.memory,
                         p.level, p.stock):
                try:
                    if ci in _lst:
                        _lst.remove(ci)
                except Exception:
                    pass
            ci.zone = "deck"
            p.deck.append(ci)
        ctx.peeked = []
        ctx.targets = []
        return
    if op == "ShuffleLocation":
        zone = args[0] if args else "Deck"
        if zone.lower() == "deck":
            g.shuffle(p)
        return
    if op == "Mill":
        # 精确 N 张（卡面「N枚を」；磨入动作逐步进行，不询问张数）
        n = _num(ctx, args[0]) if args else 1
        total_level = 0
        flipped = []
        while len(flipped) < n:
            if not p.deck:
                g.do_refresh(p)          # 牌组归零：先更新卡组再继续翻
                if not p.deck:
                    break
            ci = p.deck.pop()
            # [NIK-50] 磨入的卡**立即**进控室（原为挂在 resolution、循环后统一入）：
            #   这样循环中触发的刷新会把它们一并洗回牌库，与用户口径一致。
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            flipped.append(ci)
            total_level += ci.card.level
        # [NIK-50] 推满后若牌库恰好为空 ⇒ 仍要刷新一次（用户口径）：
        #   · 剩余恰好 4 张：推满 ⇒ 牌库空 ⇒ 刷新 + 罚血 ⇒ 本次推入的 4 张随控室
        #     一并洗回牌库 ⇒ 回收窗口无候选（GFL/SZ11-029）。
        #   · 剩余 1~3 张：循环内已刷新过 ⇒ 结束时牌库非空 ⇒ 此处不重复刷新。
        if not p.deck and p.waiting_room:
            g.do_refresh(p)
        # 兼容：仍在处理状态的卡统一进休息室（立即入控室后通常无事可做）
        for ci in flipped:
            if ci.zone == "resolution":
                ci.zone = "waitingroom"
                p.waiting_room.append(ci)
        ctx.total_level = total_level
        ctx.milled_cards.extend(flipped)
        for ci in flipped:
            g.log(f"    [展示] {p.name} 磨牌进休息室：{ci.card.name}")
        _show_flipped(ctx, f"翻开牌库顶 {len(flipped)} 张", flipped)
        # 磨入事件：このカードが山札から控え室に置かれた時（磨入回手等，539 アイマス）
        if flipped:
            from .abilities import trigger_auto as _ta
            for ci in flipped:
                _ta(g, p, "OnCardFromDeckToWR", source=ci, controller=ctx.controller)
        return
    if op == "MillSelfOrOpponent":
        # 『自分か相手の山札N→控室』：效果方选择磨哪方（人类弹窗；AI 默认自己）
        n = _num(ctx, args[0]) if args else 1
        target_p = p
        co = getattr(ctx.controller, "choose_option", None)
        if co is not None:
            try:
                idx = co(ctx, "选择要磨入休息室的卡组：", ["自己", "对方"])
                if idx == 1:
                    target_p = g.other(p)
            except Exception:
                pass
        flipped = []
        while len(flipped) < n:
            if not target_p.deck:
                g.do_refresh(target_p)
                if not target_p.deck:
                    break
            ci = target_p.deck.pop()
            ci.zone = "resolution"
            flipped.append(ci)
        for ci in flipped:
            ci.zone = "waitingroom"
            target_p.waiting_room.append(ci)
        if target_p is p:
            ctx.milled_cards.extend(flipped)
        for ci in flipped:
            g.log(f"    [展示] {target_p.name} 磨牌进休息室：{ci.card.name}")
        _show_flipped(ctx, f"翻开牌库顶 {len(flipped)} 张", flipped)
        return
    if op == "MillUpTo":
        # 翻**至多** N 张（卡面「N枚までを、控え室に置く」/「…置いてよい」）：张数由**玩家选择**
        #   [JP350] 第 ⑲ 条：原实现一律翻满 N 张（注释「不翻即停」），与「まで」语义不符。
        #   人类 ⇒ `choose_number(N)`（0..N 弹窗；tkui 现成，失败回 0）；
        #   AI/无头（不实现 choose_number）⇒ 维持翻满 N，避免改变既有行为。
        n = _num(ctx, args[1]) if len(args) > 1 else 1
        take = n
        _ctrl = ctx.controller
        if _ctrl is not None and getattr(_ctrl, "is_human", False):
            _cn = getattr(_ctrl, "choose_number", None)
            if _cn is not None:
                try:
                    _v = _cn(n)
                    if isinstance(_v, int):
                        take = max(0, min(n, _v))
                except Exception:
                    take = n
        # [JP421] 记录**本次**磨入的起点：`milled_cards` 在效果上下文里是**累积**的，
        #   若不标记，`MilledToBackStage` 会取到**早先别处**磨入的卡（用户报 `ANM/W138-008`
        #   「送入休息室的角色等级没有判断」＝等级判断落在错误的卡上）。
        ctx.milled_mark = len(getattr(ctx, "milled_cards", None) or [])
        flipped = []
        while len(flipped) < take:
            _ensure_deck(p, 1)        # [JP351] 牌库不足先刷新（控室也空则确实取不到）
            if not p.deck:
                break
            ci = p.deck.pop()
            ci.zone = "resolution"
            flipped.append(ci)
        for ci in flipped:
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
        ctx.milled_cards.extend(flipped)
        for ci in flipped:
            g.log(f"    [展示] {p.name} 磨牌进休息室：{ci.card.name}")
        _show_flipped(ctx, f"翻开牌库顶（至多 {len(flipped)} 张）", flipped)
        # 磨入事件（同上）
        if flipped:
            from .abilities import trigger_auto as _ta
            for ci in flipped:
                _ta(g, p, "OnCardFromDeckToWR", source=ci, controller=ctx.controller)
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "DeckPeekTopKeepOrWR":
        # 自分の山札を上から1枚見て、山札の上か控え室に置く（玩家选择，475 アイマス TD）
        if not p.deck:
            return
        ci = _deck_top_cards(p, 1)[-1]
        if getattr(ctx.controller, "is_human", False):
            try:
                pick = ctx.controller.choose_option(
                    ctx, "牌库顶 1 张去向：", ["留在牌库顶", "放入休息室"])
                to_wr = (pick == 1)
            except Exception:
                to_wr = False
        else:
            to_wr = False
        if to_wr:
            p.deck.pop()
            g.move_to(ci, "waitingroom")
        return
    if op == "MilledToHand":
        # 刚磨入的最后一张卡→手牌（そのカード…なら手札に戻す，476 アイマス TD；外层 If(MilledHasTrait) 已过滤）
        if not ctx.milled_cards:
            return
        ci = ctx.milled_cards[-1]
        if ci.zone == "waitingroom" and ci in p.waiting_room:
            p.waiting_room.remove(ci)
            ci._encore_offer = False
            ci.zone = "hand"
            p.hand.append(ci)
            g.log(f"    [回手] 磨入的 {ci.card.name} 返回手牌")
        return
    if op == "MilledToBackStage":
        # 刚磨入的等级0以下角色卡放到空后列（段13：レベル0以下キャラなら後列の好きな枠に置く）
        # [JP424] 落点**显式化**：模板会传 `['AnyBackSlot']`（後列の**好きな枠**）——
        #   本算子行为不变（仍是「任意空后列、>1 个时询问」），只是让产物带落点参数，
        #   显示层据此渲染「任意枠」（显示层第 29 条 ③）。
        _slot_hint = str(args[0]) if args else ""
        # [JP421] 只看**本次**磨入的卡（`milled_mark` 由 `MillUpTo` 在翻牌前记录）；
        #   无标记时退回旧行为（扫全部累积记录）。
        _mk = getattr(ctx, "milled_mark", None)
        _pool = ctx.milled_cards[_mk:] if isinstance(_mk, int) else ctx.milled_cards
        cands = [c for c in _pool
                 if c.card.is_character and c.card.level <= 0]
        if not cands:
            return
        ci = cands[-1]
        # [JP422] 卡面是「後列の**好きな枠**に置く」⇒ 空后列多于 1 个时**让玩家选**（
        #   既有 `choose_option` 交互，无需新机制）；只有 1 个空位或无交互方时按原顺序（3 → 4）兜底。
        _empties = [pos for pos in (3, 4) if p.stage.get(pos) is None]
        if not _empties:
            return
        _pos = _empties[0]
        if len(_empties) > 1:
            _ctrl2 = ctx.controller
            _co = getattr(_ctrl2, "choose_option", None) if _ctrl2 is not None else None
            if _co is not None:
                try:
                    _labels = [("左" if q == 3 else "右") for q in _empties]
                    _pick = _co(ctx, "选择要放置的后列空位", _labels)
                    if isinstance(_pick, int) and 0 <= _pick < len(_empties):
                        _pos = _empties[_pick]
                except Exception:                                              # noqa: BLE001
                    _pos = _empties[0]
        p.stage[_pos] = ci
        if ci in p.waiting_room:
            p.waiting_room.remove(ci)
            ci._encore_offer = False
        ci.zone = "stage"
        g.log(f"    [放置] {ci.card.name} 移至空后列 {_pos}")
        return
    if op == "MillOpponent":
        n = _num(ctx, args[0]) if args else 1
        opp = g.other(p)
        flipped = []
        while len(flipped) < n:
            if not opp.deck:
                g.do_refresh(opp)
                if not opp.deck:
                    break
            ci = opp.deck.pop()
            ci.zone = "resolution"
            flipped.append(ci)
        for ci in flipped:
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
        return
    if op == "MillOpponentBottom":
        # put the bottom N cards of the opponent's deck into their waiting room;
        # count climaxes among them for the follow-up (SetXValue TargetCount)
        n = _num(ctx, args[0]) if args else 1
        opp = g.other(p)
        flipped = []
        while len(flipped) < n:
            if not opp.deck:
                g.do_refresh(opp)          # 牌组归零：先刷新再继续翻
                if not opp.deck:
                    break
            ci = opp.deck.pop(0)           # bottom of deck = index 0
            ci.zone = "resolution"
            flipped.append(ci)
            # [NIK-69b] 逐张在循环内记卡名（`[刷新]` 会夹在跨库的两张之间）
            g.log(f"    [展示] {p.name} 翻出对手牌库底：{ci.card.name}")
        for ci in flipped:
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
        ctx.targets = flipped
        ctx.peeked = flipped
        g.log(f"    [翻底] {p.name} 将对手牌库底 {len(flipped)} 张送入等待室")
        _show_flipped(ctx, f"对手牌库底 {len(flipped)} 张进等待室", flipped)
        return
    if op == "MillTopLevelToX":
        # [NIK-110] 集中磨顶并把**磨到卡的等级**写入 X（效果侧）：
        #   『あなたは自分の山札の上から1枚をめくり、控え室に置く。あなたのキャラすべてに、
        #    そのターン中、ソウルを＋Ｘ。Ｘは控え室に置かれたカードのレベルに等しい。』
        #   args = [N, 倍率]（倍率默认 1；CX 的等级按 0 计 = effective_card_level）。
        #   费用侧同名能力是 DeckTopMillTrackLevel（写 ctx.cost_mill_level），此处独立。
        _n = int(args[0]) if args and str(args[0]).isdigit() else 1
        _mult = int(args[1]) if len(args) > 1 and str(args[1]).isdigit() else 1
        _lv = 0
        for _ in range(max(1, _n)):
            if not p.deck:
                g.do_refresh(p)
            if not p.deck:
                break
            _ci = p.deck.pop()
            _lv = effective_card_level(_ci.card)
            g._remove_from_zone(_ci)
            _ci.zone = "waitingroom"
            p.waiting_room.append(_ci)
        ctx.x_value = _lv * _mult
        ctx.milled_level = _lv
        ctx.milled_count = _n
        return

    if op == "Brainstorm":
        n = _num(ctx, args[0]) if args else 4
        count = 0
        flipped = []
        while len(flipped) < n:
            if not p.deck:
                # 归零即刷新由 _DeckList.pop hook 统一处理（材料 = 翻牌前已在控室的卡；
                # 翻出卡在 resolution 区、不参与洗回——用户规则）。此处守卫兜底
                # 初始即空等无 pop 发生的场景（控室也为空时 do_refresh 内部败北）。
                g.do_refresh(p)
                if not p.deck:
                    break
            ci = p.deck.pop()
            ci.zone = "resolution"
            flipped.append(ci)
            if ci.card.is_climax:
                count += 1
        # 所有张数处理完后再统一结算
        for ci in flipped:
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
        ctx.brainstormed_climax = count
        ctx.brainstormed_cards = flipped
        # [JP354] 集中翻开的卡**同时**记入 `ctx.milled_cards`：所有「Ｘはそれらのカードの…」
        #   求值（`MilledCountInWaitingRoom` / `MilledTraitCount` / `SumLevelOfMilled` /
        #   `MilledCountLevel0OrLess` …）与「そのカードが…なら」条件（`MilledHasClimax` /
        #   `MilledLevelLte` / `MilledHasLevelGte` …）读的都是这个账本。
        #   原先只写 `brainstormed_cards` ⇒ 这些 X 恒 0（`DCT/S86-T18` 回收等级恒 0）。
        #   同 9387 行的 MC-1 先例（同为「磨入的卡必须记账」）。
        ctx.milled_cards.extend(flipped)
        g.log(f"    [集中] {p.name} 翻 {len(flipped)} 张，其中高潮 {count} 张")
        for ci in flipped:
            g.log(f"    [集中] {p.name} 翻开：{ci.card.name}"
                  + ("（高潮）" if ci.card.is_climax else ""))
        # 集中翻开的卡要展示（玩家需要看到翻的 N 张；AI 无弹窗自动跳过）
        _show_flipped(ctx, f"集中：{p.name} 翻开 {len(flipped)} 张（其中高潮 {count} 张）",
                      flipped)
        ctx.brainstorm_shown = True   # 已展示过：后续 Reveal 不再重复展示
        # 相手が『集中』を使った時（对方场上的卡可响应，238 SMP/W60-060）
        try:
            from .abilities import trigger_auto as _ta
            _ta(g, g.other(p), "OnOpponentBrainstorm", source=None,
                extra={"brainstorm_climax": count}, controller=ctx.controller)
        except Exception:
            pass
        # あなたが『集中』を使った時（己方场上的卡可响应，556 GBF/S134-001）
        try:
            from .abilities import trigger_auto as _ta2
            _ta2(g, p, "OnMyBrainstorm", source=None,
                 extra={"brainstorm_climax": count}, controller=ctx.controller)
        except Exception:
            pass
        return
    if op == "SetXValue":
        expr = " ".join(args)
        ctx.x_value = _eval_x_set_expr(ctx, expr)     # [P3f] 抽出求值（重复费用后重算共用）
        try:
            ctx._x_set_expr = expr                    # [P3f] 供 RepeatAbilityCostAnyNumber 重算
        except Exception:
            pass
        return
    if op == "SetXToNumberOfCharacters":
        cond = " ".join(args)
        # count across the whole stage (ignore prior targets; cond filters)
        pool = p.all_stage_chars()
        ctx.x_value = sum(1 for c in pool if _eval(ctx, cond, that=c))
        return
    if op == "AddToXValue":
        ctx.x_value += _num(ctx, args[0]) if args else 0
        return
    if op == "SubtractFromXValue":
        # e.g. M4A1: X = 5 - 对方空位/反转数
        ctx.x_value -= _num(ctx, args[0]) if args else 0
        return
    if op == "MultiplyXValue":
        ctx.x_value *= _num(ctx, args[0]) if args else 1
        return
    if op == "Refresh":
        g.do_refresh(p)
        return
    if op == "BlindStock":
        # put the top card of the deck face-down into the stock
        n = _num(ctx, args[0]) if args else 1
        for _ in range(max(0, n)):
            if not p.deck:
                g.do_refresh(p)
                if not p.deck:
                    break
            ci = p.deck.pop()
            ci.zone = "stock"
            p.stock.append(ci)
        return
    if op == "StockSwap":
        # 雷电: 对方将所有库存卡送入休息室，再从卡组顶补相同张数进库存
        opp = g.other(p)
        n = len(opp.stock)
        for ci in list(opp.stock):
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
        for _ in range(n):
            if not opp.deck:
                g.do_refresh(opp)
                if not opp.deck:
                    break
            ci = opp.deck.pop()
            ci.zone = "stock"
            opp.stock.append(ci)
        g.log(f"    [交换库存] {p.name}：{opp.name} 的 {n} 张库存进休息室，卡组补 {n} 张")
        return
    if op == "StockBottomToHandSwap":
        # ストック入れ替え：库存底（最早放入）N 张回手牌，然后手牌选 N 张放库存底（喜好顺序）
        n = _num(ctx, args[0]) if args else 1
        n = min(n, len(p.stock))
        back = []
        for _ in range(n):
            ci = p.stock.pop(0)
            ci.zone = "hand"
            p.hand.append(ci)
            back.append(ci)
            g.log(f"    [入れ替え] {ci.card.name}: stock(bottom) -> hand")
        if n > 0 and p.hand:
            pool = list(p.hand)
            picked = _choose_cards(ctx, pool, n, n, prompt="选择要放回库存底的相同张数手牌") if pool else []
            for ci in picked:
                g._remove_from_zone(ci)
                ci.zone = "stock"
                p.stock.append(ci)
                g.log(f"    [入れ替え] {ci.card.name}: hand -> stock(bottom)")
        return
    if op == "StockAllToWaitingRoom":
        # ストックすべてを控え室に置く
        for ci in list(p.stock):
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
        return
    if op == "HandWaitingRoomCXSwap":
        # 手牌↔休息室入れ替え：手牌选 1 张（hand_cond）与休息室选 1 张（wr_cond）互换
        hand_cond = args[0] if args else ""
        wr_cond = " ".join(args[1:]) if len(args) > 1 else ""
        hand_pool = [c for c in p.hand if not hand_cond or _eval(ctx, hand_cond, that=c)]
        wr_pool = [c for c in p.waiting_room if not wr_cond or _eval(ctx, wr_cond, that=c)]
        if not hand_pool or not wr_pool:
            return
        hp = _choose_cards(ctx, hand_pool, 1, 1, prompt="选择手牌中要交换的卡") if hand_pool else []
        wp = _choose_cards(ctx, wr_pool, 1, 1, prompt="选择休息室中要交换的卡") if wr_pool else []
        if not hp or not wp:
            return
        h, w = hp[0], wp[0]
        g.log(f"    [入れ替え] {h.card.name}(手牌) <-> {w.card.name}(休息室)")
        g._remove_from_zone(h)
        h.zone = "waitingroom"
        p.waiting_room.append(h)
        g._remove_from_zone(w)
        w.zone = "hand"
        p.hand.append(w)
        return
    if op == "DeckHandCXSwap":
        # 卡组↔手牌 CX 入れ替え：检索卡组中触发图标 CX 1 张（公开），手牌选同图标 CX 1 张互换
        icon = args[0] if args else ""
        cond = ("TriggerIcon " + icon) if icon else ""
        pool = [c for c in p.deck if c.card.is_climax and (not cond or _eval(ctx, cond, that=c))]
        if not pool:
            return
        d = _choose_cards(ctx, pool, 0, 1, prompt="选择卡组中要公开并交换的CX") if pool else []
        if not d:
            return
        dci = d[0]
        hand_pool = [c for c in p.hand if not cond or _eval(ctx, cond, that=c)]
        hp = _choose_cards(ctx, hand_pool, 0, 1, prompt="选择手牌中要交换的CX") if hand_pool else []
        if not hp:
            return
        hci = hp[0]
        g.log(f"    [入れ替え] {dci.card.name}(卡组) <-> {hci.card.name}(手牌)")
        g._remove_from_zone(dci)
        dci.zone = "hand"
        p.hand.append(dci)
        g._remove_from_zone(hci)
        hci.zone = "deck"
        p.deck.append(hci)
        g.shuffle(p)
        return
    if op == "ClockTraitToDeckBottom":
        # 自分のクロック置場の<条件>キャラを1枚選び、山札の下に置いてよい
        cond = " ".join(args)
        pool = [c for c in p.clock if c.is_character and (not cond or _eval(ctx, cond, that=c))]
        picked = _choose_cards(ctx, pool, 1, 1, prompt="选择时钟区要放回卡组底的卡") if pool else []
        for ci in picked:
            g._remove_from_zone(ci)
            ci.zone = "deck"
            p.deck.insert(0, ci)
        return
    if op == "PeekTopThenPlaceTopOrBottom":
        # 自分の山札を上から1枚見て、山札の上か下に置く（玩家选择）
        if not p.deck:
            g.do_refresh(p)
        if not p.deck:
            return
        top = _deck_top_cards(p, 1)[-1]
        show = getattr(ctx.controller, "show_flipped", None)
        if show is not None:
            try:
                show("查看卡组顶", [top])
            except Exception:
                pass
        to_bottom = False
        if getattr(ctx.controller, "is_human", False) and getattr(ctx.controller, "ask_yes_no", None):
            try:
                to_bottom = ctx.controller.ask_yes_no(ctx, "将这张卡放在卡组顶还是卡组底？(是=底部)")
            except Exception:
                to_bottom = False
        g._remove_from_zone(top)
        top.zone = "deck"
        if to_bottom:
            p.deck.insert(0, top)
        else:
            p.deck.append(top)
        return
    if op == "TargetToDeckTopOrBottom":
        # その（バトル相手等の）カードを山札の上か下に置いてよい（GIM/W124-079）：
        # 询问「是=放卡组底」；目标归谁则由目标 owner 的卡组承载
        if not ctx.targets:
            return
        ci = ctx.targets[0]
        deck = ci.owner.deck if getattr(ci, "owner", None) is not None else p.deck
        to_bottom = False
        if getattr(ctx.controller, "is_human", False) and getattr(ctx.controller, "ask_yes_no", None):
            try:
                to_bottom = ctx.controller.ask_yes_no(
                    ctx, f"将 {ci.card.name} 放在山札顶还是山札底？(是=底部)")
            except Exception:
                to_bottom = False
        g._remove_from_zone(ci)
        ci.zone = "deck"
        if to_bottom:
            deck.insert(0, ci)
        else:
            deck.append(ci)
        g.log(f"    [移动] {ci.card.name} -> 山札{'底' if to_bottom else '顶'}")
        return
    if op == "TargetToStockTopOrBottom":
        # そのカードをストック置場の上か下に置いてよい（GIM/W124-057 控室→库存）：
        # 询问「是=放库存底」（底=最旧位）
        if not ctx.targets:
            return
        ci = ctx.targets[0]
        stock = ci.owner.stock if getattr(ci, "owner", None) is not None else p.stock
        to_bottom = False
        if getattr(ctx.controller, "is_human", False) and getattr(ctx.controller, "ask_yes_no", None):
            try:
                to_bottom = ctx.controller.ask_yes_no(
                    ctx, f"将 {ci.card.name} 放在库存顶还是库存底？(是=底部)")
            except Exception:
                to_bottom = False
        g._remove_from_zone(ci)
        ci.zone = "stock"
        if to_bottom:
            stock.insert(0, ci)
        else:
            stock.append(ci)
        g.log(f"    [移动] {ci.card.name} -> 库存{'底' if to_bottom else '顶'}")
        return
    if op == "PeekTopThenTopBottomOrWR":
        # 自分の山札を上から1枚見て、山札の上か下か控え室に置く（三选）
        if not p.deck:
            g.do_refresh(p)
        if not p.deck:
            return
        top = _deck_top_cards(p, 1)[-1]
        show = getattr(ctx.controller, "show_flipped", None)
        if show is not None:
            try:
                show("查看卡组顶", [top])
            except Exception:
                pass
        choice = None
        if getattr(ctx.controller, "is_human", False) and getattr(ctx.controller, "choose_option", None):
            try:
                choice = ctx.controller.choose_option(
                    ctx, "将这张卡放在哪里？", ["卡组顶", "卡组底", "休息室"])
            except Exception:
                choice = None
        g._remove_from_zone(top)
        if choice == 1:
            top.zone = "deck"
            p.deck.insert(0, top)
        elif choice == 2:
            g.move_to(top, "waitingroom")
        else:
            top.zone = "deck"
            p.deck.append(top)
        return
    if op == "PeekTopThenTopOrWR":
        # 自分の山札を上から1枚見て、山札の上か控え室に置く（二选）
        if not p.deck:
            g.do_refresh(p)
        if not p.deck:
            return
        top = _deck_top_cards(p, 1)[-1]
        show = getattr(ctx.controller, "show_flipped", None)
        if show is not None:
            try:
                show("查看卡组顶", [top])
            except Exception:
                pass
        to_wr = True
        if getattr(ctx.controller, "is_human", False) and getattr(ctx.controller, "ask_yes_no", None):
            try:
                to_wr = ctx.controller.ask_yes_no(ctx, "将这张卡放入休息室？(否=放回卡组顶)")
            except Exception:
                to_wr = True
        g._remove_from_zone(top)
        if to_wr:
            g.move_to(top, "waitingroom")
            # 记录"因效果放入控室"（KMS/W133-T09 内層的条件 MilledLastIsName 读它；
            # 同 KMS-6 的 DeckTopToWR 修复，二者都是 Milled* 系 X/条件的取值来源）
            ctx.milled_cards.append(top)
        else:
            top.zone = "deck"
            p.deck.append(top)
        return
    if op == "PutChosenUnderSelfMarkerFaceDown":
        # [P15] 看 N 张→选 1 张→置于**自身下裏向きマーカー**（NIK/S135-030 被授予【自】）
        if ctx.source is None or not ctx.targets:
            return
        _ci = ctx.targets[0]
        # [P15b] `g._remove_from_zone` 对山札无效 ⇒ 通用移除（list/dict 两种容器）
        _own = getattr(_ci, "owner", None)
        for _zn in ("deck", "hand", "waiting_room", "stock", "clock", "memory", "level", "stage"):
            _lst = getattr(_own, _zn, None)
            if isinstance(_lst, list) and _ci in _lst:
                _lst.remove(_ci)
            elif isinstance(_lst, dict) and _ci in list(_lst.values()):
                for _k, _v in list(_lst.items()):
                    if _v is _ci:
                        _lst[_k] = None
        _ci.zone = "marker"
        _ci.face_down = True
        ctx.source.markers.append(_ci)
        ctx.targets = []
        g.log(f"    [标记] {_ci.card.name} 置于 {ctx.source.card.name} 下方（里向き）")
        return
    if op == "RestTopInAnyOrderOrWR":
        # [P15] 剩余翻出卡「各自置顶（保持当前顺序）或控室」二选一（NIK/S135-030）
        # [P15b] 排除已选为マーカー的那张（`SearchLocationForTargets` 只设 targets、不改 peeked）
        _rest = [c for c in (getattr(ctx, "peeked", None) or [])
                 if getattr(c, "zone", "") != "marker"]
        if not _rest:
            return
        _to_wr = False
        try:
            _ctl = getattr(ctx, "controller", None)
            if getattr(_ctl, "is_human", False) and getattr(_ctl, "ask_yes_no", None) is not None:
                _to_wr = bool(_ctl.ask_yes_no(
                    ctx, "把剩余的翻出卡送入控室？（否 = 按当前顺序放回山札顶）"))
        except Exception:
            _to_wr = False
        if _to_wr:
            for _c in list(_rest):
                try:
                    g._remove_from_zone(_c)
                except Exception:
                    pass
                _c.zone = "waitingroom"
                p.waiting_room.append(_c)
        else:
            # [P15c] 复用既有「好きな順番」交互：`_player_reorder` ⇒ `controller.reorder_cards`
            #   （tkui 弹窗 / proxy 转发；AI 或无 UI 时保持原序）。
            #   `_rest` 为内→顶序，转成顶→底交给弹窗，再按 new_down 反序底→顶 append。
            _top_down = _player_reorder(ctx, list(reversed(_rest)))
            for _c in reversed(_top_down):
                try:
                    _o2 = getattr(_c, "owner", None)
                    for _zn in ("deck", "hand", "waiting_room", "stock", "clock",
                                "memory", "level", "stage"):
                        _lst = getattr(_o2, _zn, None)
                        if isinstance(_lst, list) and _c in _lst:
                            _lst.remove(_c)
                except Exception:
                    pass
                _c.zone = "deck"
                p.deck.append(_c)
        ctx.peeked = []
        g.log("    [翻出] 剩余 %d 张%s" % (len(_rest), "送入控室" if _to_wr else "按当前顺序置顶"))
        return
    if op == "PeekTopThenMarkerFaceDown":
        # 自分の山札を上から1枚見て、このカードの下にマーカーとして裏向きに置く
        if ctx.source is None:
            return
        if not p.deck:
            g.do_refresh(p)
        if not p.deck:
            return
        top = p.deck.pop()
        top.zone = "marker"
        top.face_down = True
        ctx.source.markers.append(top)
        g.log(f"    [标记] {top.card.name} 置于 {ctx.source.card.name} 下方（里向き）")
        return
    if op == "StockPeekTopKeep":
        # 自分のストックを上から1枚見て、ストックの上か下に置く（玩家选择）
        if not p.stock:
            return
        top = p.stock[-1]
        show = getattr(ctx.controller, "show_flipped", None)
        if show is not None:
            try:
                show("查看库存顶", [top])
            except Exception:
                pass
        to_bottom = False
        if getattr(ctx.controller, "is_human", False) and getattr(ctx.controller, "ask_yes_no", None):
            try:
                to_bottom = ctx.controller.ask_yes_no(ctx, "将这张卡放在库存顶还是库存底？(是=底部)")
            except Exception:
                to_bottom = False
        g._remove_from_zone(top)
        top.zone = "stock"
        if to_bottom:
            p.stock.insert(0, top)
        else:
            p.stock.append(top)
        return
    if op == "ClockToHandSwap":
        # 自分のクロックを1枚選び手札に戻し、手札を1枚選びクロック置場に置く
        if not p.clock:
            return
        ck = _choose_cards(ctx, list(p.clock), 1, 1, prompt="选择时钟区要回手牌的卡") if p.clock else []
        if not ck:
            return
        ci = ck[0]
        g._remove_from_zone(ci)
        ci.zone = "hand"
        p.hand.append(ci)
        if p.hand:
            hd = _choose_cards(ctx, list(p.hand), 1, 1, prompt="选择要放入时钟区的手牌") if p.hand else []
            if hd:
                h = hd[0]
                g._remove_from_zone(h)
                h.zone = "clock"
                p.clock.append(h)
        return
    if op == "OpponentDeckArrange":
        # 相手の山札を上から**N**枚まで見て、カードを**M**枚まで選び、山札の上に好きな順番で置き、残りを控え室に置く
        #   [JP544] 同上（见 `DeckPeekTopKeep`）：第 2 参 = 选卡上限，省略时 = N（旧行为）。
        n = _num(ctx, args[0]) if args else 1
        nmax = _num(ctx, args[1]) if len(args) > 1 else n
        opp = g.other(p)
        top = _deck_top_cards(opp, n)
        if not top:
            return
        g.log(f"    [查看] {p.name} 查看对方卡组顶 {len(top)} 张")
        picked = _choose_cards(ctx, top, 0, nmax, prompt="选择要放回对方卡组顶的卡（其余进休息室）") if top else []
        for ci in top:
            if ci not in picked:
                g._remove_from_zone(ci)
                ci.zone = "waitingroom"
                opp.waiting_room.append(ci)
        for ci in reversed(picked):
            g._remove_from_zone(ci)
            ci.zone = "deck"
            opp.deck.append(ci)
        return
    if op == "OpponentWRToDeckTopOrBottom":
        # 相手の控え室のカードを1枚まで選び、山札の上か下に置く
        opp = g.other(p)
        pool = [c for c in opp.waiting_room]
        picked = _choose_cards(ctx, pool, 0, 1, prompt="选择对方休息室要放回卡组的卡") if pool else []
        to_bottom = False
        if picked and getattr(ctx.controller, "is_human", False) \
                and getattr(ctx.controller, "ask_yes_no", None):
            try:
                to_bottom = ctx.controller.ask_yes_no(ctx, "放在卡组顶还是卡组底？(是=底部)")
            except Exception:
                to_bottom = False
        for ci in picked:
            g._remove_from_zone(ci)
            ci.zone = "deck"
            if to_bottom:
                opp.deck.insert(0, ci)
            else:
                opp.deck.append(ci)
        return
    if op == "SwapDeckWaitingRoomClimax":
        # 山札からCXを1枚まで選び控え室に置き、置いたなら控え室のCXを1枚まで選び山札に戻す（洗牌）
        pool = [c for c in p.deck if c.card.is_climax]
        d = _choose_cards(ctx, pool, 0, 1, prompt="选择卡组中要送入休息室的CX") if pool else []
        if d:
            ci = d[0]
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            g.shuffle(p)
            wr_pool = [c for c in p.waiting_room if c.card.is_climax]
            w = _choose_cards(ctx, wr_pool, 0, 1, prompt="选择休息室中要放回卡组的CX") if wr_pool else []
            if w:
                wc = w[0]
                g._remove_from_zone(wc)
                wc.zone = "deck"
                p.deck.append(wc)
                g.shuffle(p)
        return
    if op == "DeckTopToStock":
        # 山札の上からN枚までを、ストック置場に置く
        n = _num(ctx, args[0]) if args else 1
        for _ in range(max(0, n)):
            if not p.deck:
                g.do_refresh(p)
                if not p.deck:
                    break
            ci = p.deck.pop()
            ci.zone = "stock"
            p.stock.append(ci)
        return
    if op == "DeckTopToClock":
        # 自分の山札の上からN枚を、クロック置場に置く（牌顶→时钟）；
        # N 由 args[0] 给出（数字或 X）；无参时 N=1（既有行为不变）。
        # 批 KMS-15：此前硬编码 1 张且不读 args ⇒ KMS/W133-067「上からＸ枚を」会静默少放。
        n = _num(ctx, args[0]) if args else 1
        moved = []
        for _ in range(max(0, n)):
            if not p.deck:
                g.do_refresh(p)
            if not p.deck:
                break
            # 绕过归零即刷 hook：时钟进卡后统一仲裁「升级（时钟7张）×刷新」顺序
            ci = list.pop(p.deck)
            ci.zone = "clock"
            p.clock.append(ci)
            moved.append(ci)
            g.log(f"    [移动] {ci.card.name}: deck(top) -> clock"
                  + (f"（时钟 {len(p.clock)} 张）" if len(p.clock) >= 7 else ""))
            g._arbitrate_clock_level_refresh(p)
        if moved:
            ctx.last_moved_targets = moved   # [JP249] 供「そのカードが《X》のキャラなら」判定
        return
    if op == "OpponentDeckTopToClock":
        # 相手の山札の上から1枚を、クロック置場に置く（554 GA10-004）
        if not opp.deck:
            g.do_refresh(opp)
        if opp.deck:
            # 绕过归零即刷 hook：仲裁「升级（时钟7张）×刷新」顺序（对方视角）
            ci = list.pop(opp.deck)
            ci.zone = "clock"
            opp.clock.append(ci)
            g.log(f"    [移动] {ci.card.name}: opp deck(top) -> clock"
                  + (f"（时钟 {len(opp.clock)} 张）" if len(opp.clock) >= 7 else ""))
            g._arbitrate_clock_level_refresh(opp)
        return
    if op == "OpponentRevealTopThenCXToClock":
        # [JP373] 相手は自分の山札の上からＸ枚を公開し、その山札をシャッフルし、自分の山札の上から
        #   それらのカードのCXの枚数を、クロック置場に置く（ANM/W138-033）。
        #   归属：公开的是**对方**牌库、进的是**对方**时钟（对对方的干扰效果）；
        #   `_deck_top_cards` 只取视图**不移动**卡 ⇒「公開し、その山札をシャッフルし」＝放回后洗匀。
        n = _num(ctx, args[0]) if args else 1
        opp = g.other(p)
        if not opp.deck:
            g.do_refresh(opp)
        top = _deck_top_cards(opp, n)
        if not top:
            return
        _reveal_cards_ui(ctx, "对方卡组顶 %d 张公开" % len(top), list(reversed(top)))
        cx_n = sum(1 for ci in top if getattr(ci.card, "is_climax", False))
        g.shuffle(opp)
        for _i in range(cx_n):
            if not opp.deck:
                g.do_refresh(opp)
            if not opp.deck:
                break
            ci = list.pop(opp.deck)
            ci.zone = "clock"
            opp.clock.append(ci)
            g.log(f"    [移动] {ci.card.name}: opp deck(top) -> clock")
        g._arbitrate_clock_level_refresh(opp)
        return
    if op == "SendTargetToWROrMarkerUnderSelf":
        # そのキャラを控え室に置くかこのカードの下にマーカーとして表向きに置く
        # （554 GA07-073 等：目标=args[0] 名卡的场上实例（回合末调度后 targets 不可靠），
        # 二选一由玩家选择；AI 默认送休息室）
        cards = list(ctx.targets or [])
        if not cards:
            name = " ".join(args)
            if name:
                nm = re.sub(r"\s+", "", name)
                cards = [c for c in p.all_stage_chars()
                         if c is not ctx.source
                         and re.sub(r"\s+", "", (c.card.name or "")) == nm]
        if not cards or ctx.source is None:
            ctx.targets = []
            return
        ci = cards[0]
        to_marker = False
        ctrl = ctx.controller
        if ctrl is not None and getattr(ctrl, "is_human", False):
            co = getattr(ctrl, "choose_option", None)
            if co is not None:
                try:
                    to_marker = co(ctx, f"{ci.card.name} 去向：",
                                   ["送入休息室", "作为指示物置于此卡下"]) == 1
                except Exception:
                    pass
        if to_marker:
            g._remove_from_zone(ci)
            ci.zone = "marker"
            ci.face_down = False
            ctx.source.markers.append(ci)
            g.log(f"    [指示物] {ci.card.name} 置于 {ctx.source.card.name} 下")
        else:
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
        ctx.targets = []
        return
    if op == "UntilStartOfNextMyDrawPhase":
        # 次のあなたのドローフェイズの始めに（554 GA06-048 等）：把 children 调度到
        # 下次己方抽牌阶段开始执行（_fire_scheduled 在 _draw_phase 触发）
        _schedule_timed_children(ctx, "StartMyDrawPhase", st)
        return
    if op == "DamageRepeat":
        # 相手にNダメージをM回与える（重复烧血，含刷新与取消判定）
        n = _num(ctx, args[0]) if args else 1
        times = _num(ctx, args[1]) if len(args) > 1 else 1
        for _ in range(max(0, times)):
            g.deal_damage(g.other(p), n, ctx.source, effect=True, cancel_need=_dmg_cancel_need(ctx))   # [P4d]
        return
    if op == "SeqOrder":
        # 次のNつの効果を好きな順番で1回ずつ行う：玩家自选执行顺序
        # （弹窗按点击顺序收集，先点=先执行）；AI/无交互按默认顺序。
        # args = [选项标题...]，children = SeqOption 分组（每组一个选项的步骤）
        groups = [ch for ch in st.children if ch.op == "SeqOption"]
        n = len(groups)
        if n <= 1:
            for ch in groups:
                execute(ctx, ch.children, depth + 1)
            return
        order = _choose_seq_order(ctx, list(args), n)
        for idx in order:
            if 0 <= idx < n:
                execute(ctx, groups[idx].children, depth + 1)
        return
    if op == "SeqOption":
        # 自选顺序的分组容器（由 SeqOrder 驱动，自身不执行）
        return
    if op == "StockSearchToHandAndShuffle":
        # 自分のストックを見てキャラを1枚まで選んで相手に見せ、手札に戻し、そのストックをシャッフルする
        if p.stock:
            chars = [ci for ci in p.stock if ci.card.is_character]
            if chars:
                picked = _choose_cards(ctx, chars, 0, 1, prompt="选择库存中要回手牌的角色（可不选）")
                for ci in picked:
                    g.move_to(ci, "hand")
            g.shuffle(p)
        return
    if op == "OpponentDeckPeekArrange":
        # 相手の山札を上からN枚まで見て、カードをM枚まで選び、山札の上に好きな順番で置き、残りを控え室に置く
        n = _num(ctx, args[0]) if args else 1
        nmax = _num(ctx, args[1]) if len(args) > 1 else 1
        opp = g.other(p)
        if not opp.deck:
            g.do_refresh(opp)
        top = _deck_top_cards(opp, n)[::-1]
        if not top:
            return
        # 从顶N张中选至多M张放到手牌以外的处理：此处按效果把选中卡放回山札顶、其余进控え室
        kept = []
        if len(top) > nmax:
            picked = _choose_cards(ctx, top, 0, nmax, prompt="选择保留在山札顶的卡（其余进休息室）")
            kept = list(picked)
        else:
            kept = top
        # 从山札中移除 top 全部，kept 放回顶部，其余进休息室
        for ci in top:
            if ci in opp.deck:
                opp.deck.remove(ci)
        for ci in kept:
            opp.deck.append(ci)
        for ci in top:
            if ci not in kept:
                ci.zone = "waitingroom"
                opp.waiting_room.append(ci)
        return
    if op == "OpponentDeckToClockByPower":
        # 相手の山札を上からN枚まで見て、パワーの合計がＸ以下になるようにキャラをM枚まで選び、クロック置場に好きな順番で置き、残りを控え室に置く
        n = _num(ctx, args[0]) if args else 1
        nmax = _num(ctx, args[1]) if len(args) > 1 else 1
        opp = g.other(p)
        if not opp.deck:
            g.do_refresh(opp)
        top = _deck_top_cards(opp, n)[::-1]
        if not top:
            return
        # 选出合计パワー ≤ X 的至多 M 张角色
        cands = [ci for ci in top if ci.card.is_character]
        picked = []
        budget = ctx.x_value
        for ci in cands:
            if len(picked) >= nmax:
                break
            if ci.card.power <= budget:
                picked.append(ci)
                budget -= ci.card.power
        for ci in top:
            if ci in opp.deck:
                opp.deck.remove(ci)
        for ci in picked:
            ci.zone = "clock"
            opp.clock.append(ci)
        for ci in top:
            if ci not in picked:
                ci.zone = "waitingroom"
                opp.waiting_room.append(ci)
        return
    if op == "RevealTopSearchTraitOrName":
        # 自分の山札を上から1枚見て、《A》のキャラか「名」を1枚まで選んで相手に見せ、手札に加え、残りを控え室に置く
        cond1 = args[0] if args else "Any"
        cond2 = args[1] if len(args) > 1 else "Any"
        if not p.deck:
            g.do_refresh(p)
        if not p.deck:
            return
        top = p.deck.pop()
        ok = _eval(ctx, cond1, that=top) or _eval(ctx, cond2, that=top)
        if ok:
            top.zone = "hand"
            p.hand.append(top)
            g.log(f"    [展示] {top.card.name} 加入手牌")
        else:
            top.zone = "waitingroom"
            p.waiting_room.append(top)
        return
    if op == "EndMainPhase":
        # メインフェイズを終了しアンコールステップに進む（RZ/S132-047【起】等）：
        # 设玩家级标记，tkui/ai 的 do_main_phase 循环读取并结束主阶（进入高潮阶段）
        p._end_main_phase = True
        ctx.main_phase_ended = True
        g.log(f"    [主阶] {p.name} 效果结束主阶段（进入高潮阶段）")
        return
    if op == "DeckPeekTopKeep":
        # 自分の山札を上から**N**枚まで見て、カードを**M**枚まで選び、山札の上に置き、残りを控え室に置く
        #   [JP544] 「見る枚数 N」与「选中上限 M」是**两个**数字（`5HY/W90-P07` 看2选1、
        #   `ALL/S127-012` 看4选1 等 **628 张**），但这里原先把 N 同时当成了选卡上限
        #   ⇒ 卡面「看 4 选 1」会变成「看 4 选 4」。现改为第 2 参（省略时 = N，与旧行为逐字兼容），
        #   与兄弟算子 `OpponentDeckTopToWaitingRoom` / `OwnDeckTopToWaitingRoom`（[R342d]）同口径。
        n = _num(ctx, args[0]) if args else 1
        nmax = _num(ctx, args[1]) if len(args) > 1 else n
        top = _deck_top_cards(p, n)
        if not top:
            return
        picked = _choose_cards(ctx, top, 0, nmax, prompt="选择要放回卡组顶的卡（其余进休息室）") if top else []
        for ci in top:
            if ci not in picked:
                g._remove_from_zone(ci)
                ci.zone = "waitingroom"
                p.waiting_room.append(ci)
        for ci in reversed(picked):
            g._remove_from_zone(ci)
            ci.zone = "deck"
            p.deck.append(ci)
        return
    if op == "DeckPeekTopOrder":
        # 自分の山札を上からN枚まで見て、山札の上に好きな順番で置く（並べ替えのみ・
        # すべて山札へ戻す——控え室送りなし。THP/S130-064 集中 salvage CX 処理等）
        n = _num(ctx, args[0]) if args else 1
        if not p.deck:
            g.do_refresh(p)
        top = _deck_top_cards(p, n)
        if not top:
            return
        order = list(top)          # deck リスト順（下→顶）；表示は reversed
        ctrl = ctx.controller
        if ctrl is not None and getattr(ctrl, "is_human", False):
            rp = getattr(ctrl, "reorder_cards", None)
            if rp is not None:
                try:
                    vis = list(reversed(order))     # 顶→下 表示順
                    r = rp(vis)                     # 玩家返回 顶→下 期望序
                    if r is not None and len(r) == len(vis):
                        order = list(reversed(r))
                except Exception:
                    pass
        for ci in top:
            g._remove_from_zone(ci)
        for ci in order:
            ci.zone = "deck"
            p.deck.append(ci)
        ctx.peeked = []
        ctx.targets = []
        return
    if op == "OpponentDeckTopToWaitingRoom":
        # 相手の山札を上からN枚まで見て、カードをM枚まで選び、控え室に置き、残りを山札に戻し、シャッフル
        #   [R342d] 第 2 参（省略时 = N）＝可送入休息室的**上限**：原文里「見て」的张数与
        #   「選び」的上限可以不同（`GA16/S131-074` 同为 4，但模板已按两参传递）。
        n = _num(ctx, args[0]) if args else 1
        nmax = _num(ctx, args[1]) if len(args) > 1 else n
        opp = g.other(p)
        top = _deck_top_cards(opp, n)
        if not top:
            return
        picked = _choose_cards(ctx, top, 0, nmax, prompt="选择对方卡组顶要送入休息室的卡（其余放回卡组）") if top else []
        for ci in picked:
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
            # [NIK-69] 逐张卡名
            g.log(f"    [展示] {p.name} 将对手牌库顶 {ci.card.name} 送入休息室")
        for ci in reversed([c for c in top if c not in picked]):
            g._remove_from_zone(ci)
            ci.zone = "deck"
            opp.deck.append(ci)
        if picked:
            g.shuffle(opp)
        return
    if op == "OwnDeckTopToWaitingRoom":
        # 自分の山札を上からN枚まで見て、カードをM枚まで選び、控え室に置き、残りを山札に戻し、シャッフル（UMA/W119-074 滋養強壮ドリンク 等）
        #   [R342d] 第 2 参（省略时 = N）＝送入休息室的上限（与对方版同口径）
        n = _num(ctx, args[0]) if args else 1
        nmax_own = _num(ctx, args[1]) if len(args) > 1 else n
        if not p.deck:
            g.do_refresh(p)
        top = _deck_top_cards(p, n)
        if not top:
            return
        picked = _choose_cards(ctx, top, 0, nmax_own, prompt="选择要送入休息室的卡组顶卡（其余放回卡组）")
        for ci in picked:
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
        for ci in reversed([c for c in top if c not in picked]):
            g._remove_from_zone(ci)
            ci.zone = "deck"
            p.deck.append(ci)
        g.shuffle(p)
        return
    if op == "OpponentDeckPeekSoulToClock":
        # 相手の山札を上からN枚まで見て、トリガーアイコンにXがあるカードをM枚まで選び、クロック置場に置き、残りを控え室に置く（PJS/S125-089）
        n = _num(ctx, args[0]) if args else 1
        icon = args[1] if len(args) > 1 else "soul"
        m = _num(ctx, args[2]) if len(args) > 2 else 1
        opp = g.other(p)
        if not opp.deck:
            g.do_refresh(opp)
        top = _deck_top_cards(opp, n)
        if not top:
            return
        eligible = [ci for ci in top if icon in _icons_of(ci)]
        picked = _choose_cards(ctx, eligible, 0, m,
                               prompt="选择对方卡组顶带图标卡送入时钟（其余进休息室）") if eligible else []
        for ci in picked:
            g._remove_from_zone(ci)
            ci.zone = "clock"
            opp.clock.append(ci)
        for ci in [c for c in top if c not in picked]:
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
        return
    if op == "OpponentDeckRevealCharEventToClock":
        # 相手は自分の山札の上からＸ枚を公開し、あなたはそれらのカードのキャラかイベントを
        # Ｘ枚まで選び、クロック置場に好きな順番で置き、残りのカードを控え室に置く（Sak/W123-074 系）。
        # 归属判定：同族 3 张既有实现（UMA/W106-011・OSK/S107-036・PJS/S125-089）都把卡放进
        # **对方**时钟、剩余进**对方**休息室 ⇒ 本条照此（对对方的干扰效果）。「公開」= 展示给玩家。
        n = _num(ctx, args[0]) if args else 1
        opp = g.other(p)
        if not opp.deck:
            g.do_refresh(opp)
        top = _deck_top_cards(opp, n)
        if not top:
            return
        _reveal_cards_ui(ctx, "对方卡组顶 %d 张公开" % len(top), list(reversed(top)))
        eligible = [ci for ci in top if ci.card.is_character or ci.card.is_event]
        picked = _choose_cards(ctx, eligible, 0, n,
                               prompt="选择对方公开卡中的角色/事件送入对方时钟（其余进休息室）") \
            if eligible else []
        for ci in picked:
            g._remove_from_zone(ci)
            ci.zone = "clock"
            opp.clock.append(ci)
        for ci in [c for c in top if c not in picked]:
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
        return
    if op == "OpponentDeckPickGroupsToClock":
        # 相手の山札上N枚見て、キャラかイベント0..1枚とCX0..1枚を選びクロックへ、残りを相手控え室へ（UMA/W106-011 等）
        n = _num(ctx, args[0]) if args else 3
        opp = g.other(p)
        if not opp.deck:
            g.do_refresh(opp)
        top = _deck_top_cards(opp, n)
        if not top:
            return
        grp1 = [c for c in top if (c.card.is_character or c.card.is_event)]
        grp2 = [c for c in top if c.card.is_climax]
        picked = []
        if grp1:
            picked += _choose_cards(ctx, grp1, 0, 1,
                                    prompt="选择要放入对方时钟的 角色/事件（可不选；其余进休息室）")
        if grp2:
            picked += _choose_cards(ctx, grp2, 0, 1,
                                    prompt="选择要放入对方时钟的高潮卡（可不选；其余进休息室）")
        for ci in picked:
            g._remove_from_zone(ci)
            ci.zone = "clock"
            opp.clock.append(ci)
        for ci in [c for c in top if c not in picked]:
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
        return
    if op == "OpponentDeckPeekTopBottom":
        # 相手の山札を上からN枚まで見て、カードをM枚まで選び、山札の下に置き、残りを山札の上に好きな順番で置く（PJS/S125-088）
        n = _num(ctx, args[0]) if args else 1
        m = _num(ctx, args[1]) if len(args) > 1 else 1
        opp = g.other(p)
        if not opp.deck:
            g.do_refresh(opp)
        top = _deck_top_cards(opp, n)
        if not top:
            return
        picked = _choose_cards(ctx, top, 0, m,
                               prompt="选择对方卡组顶要放到底部的卡（其余放回顶部）") if top else []
        # [JP377] 落点修正：引擎口径「牌库顶 = `deck` 末尾」（`_deck_top_cards` = `deck[-n:]`）
        #   ⇒ 卡面「選んだカードを**山札の下**に置き、**残りのカードを山札の上**に好きな順番で置く」
        #   应为：选中 ⇒ `insert(0)`（底）、其余 ⇒ `append`（顶）。原实现**两者颠倒**
        #   （`ANM/W138-079` 实测：选中的那张落在牌库顶、其余落到底 ⇒ 与卡面完全相反）。
        #   影响面：全池 8 张（`PJS/S109-035`／`PJS/SE49-008`／`DDD/S118-028`／`ANM/W138-079` 系），
        #   卡面语义完全一致（`_scan_opp_peek_bottom.py`）。
        for ci in [c for c in top if c not in picked]:   # 其余 ⇒ 牌库**上**（保持原相对顺序）
            g._remove_from_zone(ci)
            ci.zone = "deck"
            opp.deck.append(ci)
        for ci in reversed(picked):                      # 选中 ⇒ 牌库**下**（reversed+insert(0) 保序）
            g._remove_from_zone(ci)
            ci.zone = "deck"
            opp.deck.insert(0, ci)
        return
    if op == "OpponentDeckBottomClimaxToClock":
        # 相手の山札を下からN枚まで見て、クライマックスをM枚まで選び、クロック置場に置き、残りを控え室に置く（PJS/S91-036b）
        n = _num(ctx, args[0]) if args else 1
        m = _num(ctx, args[1]) if len(args) > 1 else 1
        opp = g.other(p)
        if not opp.deck:
            g.do_refresh(opp)
        bottom = opp.deck[:n] if len(opp.deck) >= n else list(opp.deck)
        if not bottom:
            return
        eligible = [ci for ci in bottom if ci.card.is_climax]
        picked = _choose_cards(ctx, eligible, 0, m,
                               prompt="选择对方卡组底的高潮卡送入时钟（其余进休息室）") if eligible else []
        for ci in picked:
            g._remove_from_zone(ci)
            ci.zone = "clock"
            opp.clock.append(ci)
        for ci in [c for c in bottom if c not in picked]:
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
        return
    if op == "CopyTraitFromTarget":
        # 相手のキャラ1枚の特徴1つ選び、そのターン中このカードはその特徴を得る
        # （IMC/W43-011 市原仁奈：per-instance _gained_traits，回合切换清除；
        # _trait_has 判定合併获得特征）
        if not ctx.targets:
            return
        ci = ctx.targets[0]
        traits = list(ci.card.traits or [])
        if not traits:
            return
        tr = traits[0] if len(traits) == 1 else None
        if tr is None and getattr(ctx.controller, "choose_trait", None):
            try:
                tr = ctx.controller.choose_trait(ctx, list(traits))
            except Exception:
                tr = None
        if tr is None:
            tr = traits[0]
        if ctx.source is not None:
            got = list(getattr(ctx.source, "_gained_traits", None) or [])
            if tr not in got:
                got.append(tr)
            ctx.source._gained_traits = got
            g.log(f"    [特征] {ctx.source.card.name} 本回合获得特征《{tr}》")
        ctx.targets = []
        return
    if op == "StockTopPeekTopOrWRThenStockBottomFromWR":
        # リプレイ「ラプラス」（ALL/S127-051）：ストック上1枚見て、上か控え室に置く。
        # 控え室に置いたなら、控え室のカード1枚選びストックの下に置く
        if not p.stock:
            return
        top = p.stock[-1]
        _reveal_cards_ui(ctx, "查看自己库存顶", [top])
        to_wr = False
        ctrl = ctx.controller
        if ctrl is not None and getattr(ctrl, "is_human", False):
            co = getattr(ctrl, "choose_option", None)
            if co is not None:
                try:
                    to_wr = co(ctx, "库存顶卡去向：", ["放回库存顶", "送入休息室"]) == 1
                except Exception:
                    pass
        if to_wr:
            g._remove_from_zone(top)
            top.zone = "waitingroom"
            p.waiting_room.append(top)
            if p.waiting_room:
                if ctrl is not None and getattr(ctrl, "is_human", False):
                    picked = _choose_cards(ctx, list(p.waiting_room), 1, 1,
                                           prompt="选择要放到库存底的休息室卡")
                else:
                    picked = p.waiting_room[:1]
                for ci in picked:
                    g._remove_from_zone(ci)
                    ci.zone = "stock"
                    p.stock.insert(0, ci)
        return
    if op == "OpponentChooseMyWRToDeckTop":
        # 相手はあなたの控え室のキャラを1枚選び、山札の上に置いてよい（IMC/W43-058）：
        # 对方（对手）controller 从我方休息室选 0..1 张角色放到我方牌库顶；
        # 对方 AI 默认不执行（保守于己）
        opp = g.other(p)
        pool = [c for c in p.waiting_room if getattr(c, "is_character", False)]
        if not pool:
            return
        opp_ctrl = getattr(g, "controller_p2" if opp is g.players[1] else "controller_p1", None)
        chosen = []
        if opp_ctrl is not None and getattr(opp_ctrl, "is_human", False):
            cc = getattr(opp_ctrl, "choose_cards", None)
            if cc is not None:
                try:
                    r = cc(EffectContext(g, opp, None, opp_ctrl), pool, 0, 1,
                           prompt="选择要放到其牌库顶的对方休息室角色？（可不选）")
                    chosen = list(r or [])
                except Exception:
                    chosen = []
        for ci in chosen:
            if ci in p.waiting_room:
                g._remove_from_zone(ci)
                ci.zone = "deck"
                p.deck.append(ci)
        return
    if op == "ChooseTargetLoseTrait":
        # 相手のキャラを1枚とその特徴を1つ選び、そのターン中、その特徴を失わせる
        # ——per-instance 临时失去（_lost_traits，回合切换清除），不可永久改 card.traits
        # （卡面特征为 Card 级共享数据，永久移除会污染同名全部副本）
        if not ctx.targets:
            return
        ci = ctx.targets[0]
        lost0 = list(getattr(ci, "_lost_traits", None) or [])
        traits = [t for t in (ci.card.traits or []) if t not in lost0]
        if not traits:
            return
        tr = traits[0] if len(traits) == 1 else None
        if tr is None and getattr(ctx.controller, "choose_trait", None):
            try:
                tr = ctx.controller.choose_trait(ctx, list(traits))
            except Exception:
                tr = None
        if tr is None:
            tr = traits[0]
        if tr not in lost0:
            lost0.append(tr)
        ci._lost_traits = lost0
        g.log(f"    [特征] {ci.card.name} 本回合失去特征《{tr}》")
        return
    if op == "LoseTraitAllByName":
        # 他のあなたのカード名に「名」を含むキャラすべては《X》をすべて失う（KJ8/S123-014）
        # 实例级临时失去（_lost_traits）——卡面特征是 Card 级共享数据，永久移除会污染同名卡
        tr = " ".join(args).strip()
        if not tr:
            return
        for ci in (ctx.targets or []):
            lost0 = list(getattr(ci, "_lost_traits", None) or [])
            if tr not in lost0:
                lost0.append(tr)
            ci._lost_traits = lost0
        return
    if op == "ScheduleOnDrawPhase":
        # 次のあなたのドローフェイズの始めに执行（スバル 思い出→舞台等）
        body = list(st.children)
        g.custom_events.setdefault((id(p), "StartMyDrawPhase"), []).append(
            ([ctx.source] if ctx.source is not None else [], body, ctx))
        return
    if op == "ScheduleOnTurnEnd":
        # ターンの終わりに（自分のターン終了時）1回実行（UMA/W119-083 等；battle.py 1440 で発火）
        body = list(st.children)
        g.custom_events.setdefault((id(p), "EndOfMyTurn"), []).append(
            ([ctx.source] if ctx.source is not None else [], body, ctx))
        return
    if op == "ReverseTarget":
        # そのキャラをリバースしてよい（目标反转）
        for ci in ctx.targets:
            if ci is not None and ci.zone == "stage":
                if _reverse_immune_by_opp_effect(ctx, ci):
                    g.log(f"    [免疫] {ci.card.name} 不被对方角色效果倒置")
                    continue
                ci.state = "reverse"
        return
    if op == "MarkerToHand":
        # このカードのマーカーの「名」を1枚選び、手札に戻してよい（标记→手牌）
        name = " ".join(args).replace("NameEquals ", "")
        if ctx.source is None:
            return
        # [JP367] 空参＝**不限名**的「このカードの下のマーカーを1枚手札に戻す」
        #   （既有调用一律传 `NameEquals X` ⇒ 行为不变）
        if name:
            pool = [mk for mk in ctx.source.markers
                    if _nm(mk.card.name) == _nm(name)
                    or name in getattr(mk.card, "aliases", [])]
        else:
            pool = list(ctx.source.markers)
        if pool:
            picked = _choose_cards(ctx, pool, 0, 1, prompt="选择要回手牌的标记卡（可不选）")
            for ci in picked:
                if ci in ctx.source.markers:
                    ctx.source.markers.remove(ci)
                g._remove_from_zone(ci)
                ci.zone = "hand"
                ci.owner.hand.append(ci)
                g.log(f"    [移动] 标记 {ci.card.name} -> hand")
        return
    if op == "MarkerSwapWithSource":
        # このカードのマーカーの「名」を1枚選び、このカードがいる枠にレストして置き、このカードをその下にマーカーとして表向きに置く
        if ctx.source is None or not ctx.source.markers:
            return
        cond = " ".join(args)
        pool = [m for m in ctx.source.markers if not cond or _eval(ctx, cond, that=m)]
        picked = _choose_cards(ctx, pool, 1, 1, prompt="选择标记中要出场的卡") if pool else []
        if not picked:
            return
        mk = picked[0]
        src = ctx.source
        pos = _stage_pos_of(p, src)
        g._remove_from_zone(mk)
        mk.zone = "stage"
        if pos >= 0:
            p.stage[pos] = mk
        mk.state = "rest"
        src.markers = _MarkerList(src, [m for m in src.markers if m is not mk])
        g._remove_from_zone(src)
        src.zone = "stage"
        mk.markers.append(src)
        g.log(f"    [入れ替え] 标记 {mk.card.name} 出场，{src.card.name} 变为其标记")
        return
    if op == "MarkerSwapBackAndCollect":
        # ターンの終わりに、それらのキャラを入れ替え、その「名2」のマーカーを1枚
        # 選び手札に戻す（OSK/S107-074 等）：调度到 EndOfMyTurn 执行（原立即执行过早）
        name2 = args[1] if len(args) > 1 else ""
        if ctx.source is None:
            return
        p._pending_marker_collect = (ctx.source, name2)
        _schedule_timed_children(ctx, "EndOfMyTurn",
                                 Step("MarkerCollectSched", [],
                                      children=[Step("DoPendingMarkerCollect", [])]))
        return
    if op == "DoPendingMarkerCollect":
        # MarkerSwapBackAndCollect 的回合末执行：src（当前为场上卡的 marker）回场原枠、
        # 原持有者（场上的名1卡）成为 src 的 marker；随后名2 marker 可选回手
        sb = getattr(p, "_pending_marker_collect", None)
        if not sb:
            return
        src, name2 = sb
        p._pending_marker_collect = None
        if src is None or getattr(src, "zone", "") == "marker":
            holder = None
            for ci in p.all_stage_chars():
                for mk in (ci.markers or []):
                    if mk is src:
                        holder = ci
            if holder is not None:
                pos = _stage_pos_of(p, holder)
                g._remove_from_zone(src)
                src.zone = "stage"
                if pos >= 0:
                    p.stage[pos] = src
                holder.markers = _MarkerList(holder, [m for m in holder.markers if m is not src])
                g._remove_from_zone(holder)
                holder.zone = "marker"
                holder.face_down = False
                src.markers.append(holder)
        if name2:
            cands = [m for m in (src.markers or []) if name2 in (m.card.name or "")]
            if cands:
                picked = _choose_cards(ctx, cands, 0, 1, prompt="选择要回手牌的标记")
                for ci in picked:
                    g.move_to(ci, "hand")
        return
    if op == "OpponentRandomHandToMemory":
        # 相手の手札をランダムに1枚選んで公開し、思い出にし、次の相手のターンの終わりに手札に戻す
        opp = g.other(p)
        if not opp.hand:
            return
        ci = random.choice(opp.hand)
        g.log(f"    [思い出] {ci.card.name}: 对方手牌(随机) -> 记忆")
        g._remove_from_zone(ci)
        ci.zone = "memory"
        opp.memory.append(ci)
        ci._temp_exile = True
        g.custom_events.setdefault((id(p), "EndOfOpponentsTurn"), []).append(
            ([ci], [Step("MoveCard", ["Hand"])], ctx))
        return
    if op == "OpponentMemoryToWaitingRoom":
        # 相手は自分の思い出置場のキャラすべてを、控え室に置く
        opp = g.other(p)
        for ci in list(opp.memory):
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
        return
    if op == "OpponentMemoryToStage":
        # 相手は自分の思い出置場のそのキャラを、舞台の好きな枠に置く
        opp = g.other(p)
        for ci in list(ctx.targets):
            if ci.zone == "memory" and ci in opp.memory:
                g._remove_from_zone(ci)
                pos = g.first_free_stage(opp)
                if pos >= 0:
                    ci.zone = "stage"
                    opp.stage[pos] = ci
                    ci.state = "rest"
                else:
                    g.move_to(ci, "waitingroom")
        ctx.targets = []
        return
    if op == "MemoryToStageSeparateSlots":
        # [JP358] WSR：「次のあなたのドローフェイズの始めに、あなたは自分の思い出置場のそれらの
        #   キャラを、舞台の別々の枠に置く」（`OS08/R08-079`／`OS12/R12-013` 族 4 段）。
        #   与上行 `OpponentMemoryToStage` 的区别：对象是**自己**的回忆区，且要求「别々枠」
        #   —— 逐张取 `first_free_stage` 自然占不同格（前一张已落位）。
        for ci in list(ctx.targets):
            if ci.zone == "memory" and ci in p.memory:
                g._remove_from_zone(ci)
                pos = g.first_free_stage(p)
                if pos >= 0:
                    ci.zone = "stage"
                    p.stage[pos] = ci
                    ci.state = "rest"
                else:
                    g.move_to(ci, "waitingroom")
        ctx.targets = []
        return
    if op == "Bond":
        # Bond <name1>|<name2>: choose 1 card of the given name(s) from the
        # waiting room and return it to your hand (cost handled by PayCost above)
        names = [x.strip() for x in " ".join(args).replace("\\|", "|").split("|") if x.strip()]
        pool = [c for c in p.waiting_room if _nm(c.card.name) in _nms(names)]
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 0, 1, prompt="Bond：选择要回手牌的卡（可不选）")
        for ci in picked:
            g.move_to(ci, "hand")
        return
    if op == "Flicker":
        # send each target to memory, then return it to any open position of its
        # owner's stage (the 'Flicker' swap used by OnPlayFlicker)
        for ci in list(ctx.targets):
            owner = ci.owner
            g._remove_from_zone(ci)
            ci.zone = "memory"
            owner.memory.append(ci)
            pos = owner.game.first_free_stage(owner) if owner.game else -1
            if pos == -1:
                pos = 0
            g._remove_from_zone(ci)
            ci.zone = "stage"
            ci.state = "rest"
            owner.stage[pos] = ci
        ctx.targets = []
        return
    if op == "View":
        # look at up to N cards from the top of the deck and put them back in
        # the same order
        n = _num(ctx, args[0]) if args else 3
        cards = _zone_top(ctx, "deck", n, up_to=True)
        g.log(f"    [查看] {p.name} 查看牌库顶 {len(cards)} 张")
        _show_flipped(ctx, f"查看牌库顶 {len(cards)} 张", cards)
        return
    if op == "TargetSelfFromWaitingRoom":
        # [P14] 「あなたは控え室のこのカードを舞台のキャラのいない枠に置く」（NIK/S135-010）：
        #   把**控室里的自身**设为 targets，供随后的 `MoveToOpenPosition` 消费
        #   （该 op 对非舞台 zone 的 targets 走 `first_free_stage` 分支，已支持）。
        if ctx.source is not None and getattr(ctx.source, "zone", None) == "waitingroom":
            ctx.targets = [ctx.source]
        return
    if op == "MoveToOpenPosition":
        # move targets to an open position of their owner's stage; characters
        # already on stage are dragged to the allowed slots (拖后/拉前),
        # keeping state. Args: (allow_front, allow_back) -- 'False True' means
        # back slots only (UMP9), 'True False' front only, 'True True' any.
        def _b(v):
            s = str(v).lower()
            return s in ("true", "1", "yes", "")
        allow_front = _b(args[0]) if args else True
        allow_back = _b(args[1]) if len(args) > 1 else True
        for ci in list(ctx.targets):
            owner = ci.owner
            if ci.zone == "stage":
                cur = next((p for p, c in owner.stage.items() if c is ci), -1)
                cands = []
                if allow_back:
                    cands += [x for x in (3, 4) if owner.stage[x] is None]
                if allow_front:
                    cands += [x for x in (0, 1, 2) if owner.stage[x] is None and x != cur]
                if not cands:
                    # 没有可移动的空位：保持原位（横置状态已由 Rest 等执行）
                    continue
                pos = cands[0]
                # 人类玩家：从多个空位中选择拖到的位置
                if getattr(ctx.controller, "is_human", False) and len(cands) > 1:
                    pick = getattr(ctx.controller, "choose_open_position", None)
                    if pick is not None:
                        try:
                            pos = pick(ctx, owner, cands, ci)
                        except Exception:
                            pos = cands[0]
                if pos == -1 or owner.stage[pos] is ci:
                    continue
                g._remove_from_zone(ci)
                owner.stage[pos] = ci
                g.log(f"    [移动] {ci.card.name} 移动至{'后列' if pos in (3, 4) else '前列'}位置 {pos}"
                      f"（拉后/拖位效果）")
                continue
            g._remove_from_zone(ci)
            pos = g.first_free_stage(owner)
            if pos == -1:
                continue
            ci.zone = "stage"
            ci.state = "stand"
            owner.stage[pos] = ci
        ctx.targets = []
        return
    if op == "MoveToOpenPositionWithOpponent":
        # move the source to an open position and the battle opponent to an open
        # position on the opponent's side
        src = ctx.source
        if src is not None and src.battle_opponent is not None:
            bo = src.battle_opponent
            for ci in (src, bo):
                owner = ci.owner
                g._remove_from_zone(ci)
                pos = g.first_free_stage(owner)
                if pos == -1:
                    continue
                ci.zone = "stage"
                ci.state = "stand"
                owner.stage[pos] = ci
        ctx.targets = []
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "CheckAndAdd":
        # CheckAndAdd N cond: look top N, add 1 matching to hand, rest to WR
        n = _num(ctx, args[0]) if args else 1
        cond = " ".join(args[1:])
        top = _zone_top(ctx, "deck", n)
        ctx.peeked = top
        matched = [c for c in top if not cond or _eval(ctx, cond, that=c)]
        if matched:
            chosen = _choose_cards(ctx, matched, 0, 1, prompt="选择加入手牌的卡牌")
            for ci in chosen:
                g.move_to(ci, "hand")
        for ci in ctx.peeked:
            if ci.zone == "deck":
                g.move_to(ci, "waitingroom")
        ctx.peeked = []
        ctx.targets = []
        return
    if op == "Fusion":
        # Fusion: search memory+waiting room for combo character, put on stage
        g.log("    [融合] 融合效果执行")
        return
    if op == "Change":
        # Change: exchange with specified card in specified zone
        g.log("    [变身] 变身效果执行")
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "MarkerFromWRFaceDown":
        # 费用：控え室の「名」を1枚このカードの下にマーカーとして裏向きに置く（492）
        if ctx.source is None:
            return
        cond = " ".join(args)
        pool = [c for c in p.waiting_room if c.card.is_character
                and (not cond or _eval(ctx, cond, that=c))]
        picked = _choose_cards(ctx, pool, 1, 1, prompt="选择费用卡（放在此卡下作为标记）")
        if picked:
            ci = picked[0]
            g._remove_from_zone(ci)
            ctx.source.markers.append(ci)
            ci.zone = "marker"
            ci.facedown = True
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "MarkerFromWRFaceUp":
        # 费用：控え室の「名」を1枚このカードの下にマーカーとして表向きに置く（KJ8/S123-009/078）
        if ctx.source is None:
            return
        cond = " ".join(args)
        pool = [c for c in p.waiting_room if c.card.is_character
                and (not cond or _eval(ctx, cond, that=c))]
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 1, 1, prompt="选择费用卡（放在此卡下作为表向标记）")
        if picked:
            ci = picked[0]
            g._remove_from_zone(ci)
            ctx.source.markers.append(ci)
            ci.zone = "marker"
            ci.face_down = False
        return
    if op == "DeckSearchToSelfMarker":
        # [JP491] `OS10/R10-081`／`-081S`：「自分の山札の「A」を1枚まで…サーチし**このカードの下に
        #   マーカーとして表向きに置く**」—— 从**牌库**检索 ≤N 张（满足 args[1:] 的条件），
        #   直接挂到 `ctx.source`（此卡）下作**表向**标记（与 `MarkerFromWRFaceUp` 同构，只是源区不同）。
        if ctx.source is None:
            return
        n = _num(ctx, args[0]) if args else 1
        cond = " ".join(str(a) for a in args[1:])
        pool = [c for c in p.deck if (not cond or _eval(ctx, cond, that=c))]
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 0, n, prompt="选择要放在此卡下的卡")
        for ci in (picked or []):
            g._remove_from_zone(ci)
            ctx.source.markers.append(ci)
            ci.zone = "marker"
            ci.face_down = False
        return
    if op == "SendClimaxZoneToWR":
        # 费用：あなたのCX置場の「名」を1枚控え室に置く（492 知識欲の発露）
        cond = " ".join(args)
        for ci in list(getattr(p, "climax", []) or []):
            if not cond or _eval(ctx, cond, that=ci):
                g._remove_from_zone(ci)
                p.waiting_room.append(ci)
                ci.zone = "waitingroom"
                return
        return
    if op == "RestOtherStanding":
        # 費用/効果：他のあなたの【スタンド】しているキャラを N 枚【レスト】する（492）。
        # args 可带条件（jp 翻译把特征写在这里，如 `HasTrait デビルハンター|悪魔`）。
        #
        # 两处修正：① 横置必须写 `state = "rest"`（与 `Rest` 执行器一致）——旧代码写的
        # `ci.reversed = True` 全工程无人读取，等于**根本没横置**；② 候选池限定「竖置」，
        # 否则会把已横置的角色再"横置"一次（白付费用）。
        n = int(str(args[0])) if args and str(args[0]).isdigit() else 1
        cond = " ".join(str(a) for a in (args[1:] if (args and str(args[0]).isdigit()) else args))
        cands = [ci for ci in p.all_stage_chars()
                 if ci is not ctx.source and getattr(ci, "state", "") == "stand"
                 and (not cond or _eval(ctx, cond, that=ci))]
        if len(cands) < n:
            return
        picked = _choose_cards(ctx, cands, n, n, prompt="选择要横置的其他己方角色（费用）")
        for ci in picked:
            if ci.is_character and ci.zone == "stage":
                ci.state = "rest"
        if getattr(ctx, "_cost_rest_ctx", False) and picked:
            # 费用横置记录（Sak/W123-074『Ｘはこの効果のコストでレストしたキャラのソウル』）
            ctx.cost_rested = list(picked)
        return
    if op == "MoveTargetToStage":
        # 检索到的目标卡放到舞台任意格（控え室/山札から登場等，492）
        if not ctx.targets:
            return
        picked = _choose_cards(ctx, ctx.targets, 0, 1, prompt="选择要放到舞台的卡（可不选）")
        for ci in picked:
            prev_zone = ci.zone
            g._remove_from_zone(ci)
            pos = g.first_free_stage(p)
            if pos >= 0:
                p.stage[pos] = ci
                ci.zone = "stage"
                ci.state = "stand" if (args and args[0] == "Stand") else "rest"
                if prev_zone != "stage" and ci.owner is p:
                    _fire_placed_on_stage(ctx, ci, prev_zone)
                g.log(f"    [登场] {ci.card.name} 放到舞台 {pos}")
        ctx.targets = []
        return
    if op == "PullToSelfFront":
        # 相手のキャラを1枚選び、このカードの正面の枠に動かす（拉怪，492）
        if ctx.source is None or not ctx.targets:
            return
        ci = ctx.targets[0]
        src_pos = None
        for pos, sc in p.stage.items():
            if sc is ctx.source:
                src_pos = pos
                break
        if src_pos is None:
            return
        opp = g.other(p)
        if opp.stage.get(src_pos) is None:
            g._remove_from_zone(ci)
            opp.stage[src_pos] = ci
            ci.zone = "stage"
            g.log(f"    [拉怪] {ci.card.name} 被拉到此卡正面 {src_pos}")
        return
    if op == "TargetClockChars":
        # 自分のクロック置場のキャラ（492 CXトリガー回収等）
        ctx.targets = [c for c in p.clock if c.is_character]
        return
    if op == "ClockTopFromDeck":
        # 自分の山札の上から1枚をクロック置場に置く（492）
        _ensure_deck(p, 1)          # [JP352] 牌库不足先刷新（用户规则）
        if p.deck:
            ci = p.deck.pop()
            p.clock.append(ci)
            ci.zone = "clock"
            g.log(f"    [时钟] {ci.card.name} 置入时钟区")
        return
    if op == "StockToWRByDeclared":
        # 0/1/2宣言：ストックを宣言した枚数控え室に置く（492 魔女たちの茶会，样式级）
        n = getattr(ctx, "x_value", 0) or 0
        n = max(0, min(int(n), len(p.stock)))
        moved = 0
        for _ in range(n):
            if not p.stock:
                break
            ci = p.stock.pop()
            p.waiting_room.append(ci)
            ci.zone = "waitingroom"
            ctx.game.log(f"    [移动] {ci.card.name}: stock -> waitingroom（支付费用）")
            moved += 1
        ctx.effect_wr_count = moved
        return
    if op == "Marker_FaceDown" or op == "MarkerTargetsUnderSavedTarget_FaceUp":
        if op == "MarkerTargetsUnderSavedTarget_FaceUp":
            # put current targets under the saved target (e.g. Future Demon
            # moves under Career Consultation Aki) as face-up markers
            holder = ctx.saved_targets[0] if ctx.saved_targets else None
            if holder is not None and ctx.targets:
                ci = ctx.targets[0]
                g._remove_from_zone(ci)
                holder.markers.append(ci)
                ci.zone = "marker"
                ctx.targets = []
            return
        # Marker_FaceDown: put target under source as marker
        if ctx.source is not None and ctx.targets:
            ci = ctx.targets[0]
            g._remove_from_zone(ci)
            ctx.source.markers.append(ci)
            ci.zone = "marker"
            ctx.targets = []
        return
    if op == "MoveTargetsToSourceMarkers":
        # 选中的卡（多张）→ 源卡下 marker 表向き、保持选择顺序
        # （BD/W63-084 等：山札見て選んだカードを好きな順番でマーカーとして表向きに置く）
        if ctx.source is not None:
            for ci in list(ctx.targets):
                g._remove_from_zone(ci)
                ctx.source.markers.append(ci)
                ci.zone = "marker"
        ctx.targets = []
        return
    if op == "GainEffect":
        # nested ability granted until end of turn (kept on the target, or on
        # the source when no target is set). 群体授予（あなたのキャラすべて等）时
        # targets 有多张 → 对每个目标都挂载（原实现只挂 targets[0]）
        # 「次の相手のターン終わりまで…能力を得る/与える」語境：固化産物无 ttl
        # 标记（json 不序列化）→ 按能力文本推定补标，防回合结束提前清除
        # （THP/S130-060 等：Cross-turn granted abilities lost）
        _ottl = _opp_ttl_of(ctx)
        if _ottl:
            _mark_opp_ttl(list(st.children), _ottl)
        holders = list(ctx.targets) or ([ctx.source] if ctx.source is not None else [])
        for holder in holders:
            for ch in st.children:
                if ch.op == "GainAbility" and ch.args and str(ch.args[0]).startswith("Encore"):
                    nx = Step("EncoreAbility", ch.args)
                    nx._until_opp_ttl = getattr(ch, "_until_opp_ttl", 0)
                    holder.extra_abilities.append(nx)
                else:
                    if ch.op == "GainAbility" and ch.args and str(ch.args[0]).startswith(
                            ("自】", "起】", "永】", "【")):
                        # 旧式固化産物把内层日文全文塞给 GainAbility（THP/S130-061 等）——
                        # 直接挂載文本在 trigger_auto 掃描中匹配不到事件 key，效果永不触发；
                        # 在此結構化（trigger key + body）再挂載。
                        stx = _struct_gain_ability_text(
                            str(ch.args[0]), getattr(ch, "_until_opp_ttl", 0))
                        if stx is not None:
                            holder.extra_abilities.append(stx)
                            continue
                    holder.extra_abilities.append(ch)
        return
    if op == "UntilEndOfOpponentsTurn":
        # [NIK-71]「次の相手のターンの終わりまで」= **立即**授予/加值，到期撤销。
        #   原实现借用 _schedule_timed_children（「到该时点才执行」）⇒ GFL/SZ11-016
        #   的「直到对方回合结束获得能力」在对方回合里根本没生效（实机报告）。
        _apply_until_end_of(ctx, "EndOfOpponentsTurn", st)
        return
    if op == "UntilEndOfMyTurn":
        # [NIK-71]「ターンの終わりまで」同理：立即生效、本回合结束时撤销。
        _apply_until_end_of(ctx, "EndOfMyTurn", st)
        return
    if op == "ClearExpiredGrants":
        # [NIK-72] 限时授予到期：按 (when, holder) 从 game._expiring_grants 取回
        #   当时挂上的条目并移除（由 _fire_scheduled 以 targets=holder 调用）。
        _want = args[0] if args else ""
        _reg = getattr(g, "_expiring_grants", None) or {}
        for _ci in list(ctx.targets or []):
            _drop = _reg.pop((_want, id(_ci)), [])
            _ea = getattr(_ci, "extra_abilities", None)
            if not _drop or not _ea:
                continue
            _ids = {id(x) for x in _drop}
            _keep = [e for e in _ea if id(e) not in _ids]
            if len(_keep) != len(_ea):
                _ci.extra_abilities = _keep
                g.log(f"    [效果] {_ci.card.name} 的限时能力到期（{_want}）")
        ctx.targets = []
        return
    if op == "UntilStartOfNextMyEncore":
        # 次のあなたのアンコールステップの始めに（554 GA18-072）：调度到下次己方
        # 再演阶段开始（_encore_phase 触发）
        _schedule_timed_children(ctx, "StartMyEncorePhase", st)
        return
    if op == "ScheduleEffectForTargets":
        # register a delayed effect on each target, fired at the given timing
        # (e.g. EndOfMyTurn / EndOfOpponentsTurn -- ST AR-15's temporary memory
        # exile returns the opponent card at the end of the opponent's turn)
        when = " ".join(args)
        targets = list(ctx.targets) or list(getattr(ctx, "last_moved_targets", []))
        body = []
        for ch in st.children:
            if ch.op == "GainAbility" and not ch.args:
                body.extend(ch.children)   # unwrap 'Effect: { ... }' wrapper
            else:
                body.append(ch)
        if targets and body:
            # 临时思出（EndOf* 返回类）：标记目标卡，终局未返回时强制返回
            if "EndOf" in when:
                for ci in targets:
                    ci._temp_exile = True
            g.custom_events.setdefault((id(ctx.player), when), []).append(
                (targets, body, ctx))
        ctx.targets = []
        return
    if op == "TimesPerTurn":
        return
    if op == "RefundTimesPerTurn":
        # player declined the effect: give back this turn's usage so it can
        # trigger again (e.g. AK-12's OnDamageCancel 'Else RefundTimesPerTurn')
        k = getattr(ctx, "ability_key", None)
        g.log(f"    [效果] {p.name} 拒绝发动，本回合该效果次数归还")
        if k is not None:
            ctx.game.refund_ability(k)
        return
    if op == "PerClimax":
        # execute children once per climax revealed by the last Brainstorm
        # [NIK-44] 可选图标过滤：PerClimax ["choice"] 只数**带该图标**的高潮
        #   （GA10/S131-012「トリガーアイコンが[[choice.gif]]のCX1枚につき」）。无参数 ⇒ 与原先等价。
        _want_ic = [a for a in (" ".join(getattr(st, "args", None) or [])).split("|") if a]
        if _want_ic:
            _cnt = 0
            for _bc in getattr(ctx, "brainstormed_cards", []) or []:
                if getattr(_bc.card, "is_climax", False) \
                        and any(_ic in _icons_of(_bc) for _ic in _want_ic):
                    _cnt += 1
        else:
            _cnt = max(0, ctx.brainstormed_climax)
        for _ in range(_cnt):
            execute(ctx, st.children, depth + 1)
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "PerNamedBrainstormed":
        # 集中：それらのカードの「A」か「B」1枚につき children（按翻出的指定名卡计数）
        name1 = args[0] if args else ""
        name2 = args[1] if len(args) > 1 else ""
        cnt = 0
        for ci in getattr(ctx, "brainstormed_cards", []) or []:
            if (name1 and name1 in (ci.card.name, "")) or (name2 and name2 in (ci.card.name, "")):
                cnt += 1
        for _ in range(max(0, cnt)):
            execute(ctx, st.children, depth + 1)
        return
    if op == "PerMarker":
        # 每张标记执行一次 children（如 マーカー1枚につきパワー+500）
        n = len(ctx.source.markers) if ctx.source is not None else 0
        for _ in range(n):
            execute(ctx, st.children, depth + 1)
        return
    if op == "SendClockBottomToWaitingRoom":
        # 时钟区底部（最早放入的）N 张 -> 休息室（クロックの下からN枚まで，TAL/S126-045 等）
        n = _num(ctx, args[0]) if args else 1
        while n > 0 and p.clock:
            ci = p.clock.pop(0)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            g.log(f"    [移动] {ci.card.name}: clock(bottom) -> waitingroom")
            n -= 1
        return
    if op == "OpponentClockTopToWaitingRoom":
        # 对方时钟区顶部（最近放入的一张）→ 休息室（相手のクロックの上から1枚）
        opp = g.other(p)
        if opp.clock:
            ci = opp.clock.pop()
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
            _notify_clock_to_wr(ctx, opp)
            g.log(f"    [移动] {ci.card.name}: opponent clock(top) -> waitingroom")
        return
    if op == "ChooseOpponentClockToWR":
        # 相手のクロックを1枚選び、控え室に置いてよい（选对方时钟任意一张→休息室，OVL/S62-065）
        opp = g.other(p)
        if not opp.clock:
            return
        picked = _choose_cards(ctx, list(opp.clock), 1, 1,
                               prompt="选择对手时钟区要送入休息室的卡")
        for ci in picked:
            opp.clock.remove(ci)
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
            g.log(f"    [移动] {ci.card.name}: opponent clock -> waitingroom")
        return
    if op == "StockTopToHand":
        # 自分のストックの上から1枚を、手札に戻してよい（库存顶→手牌）
        if p.stock:
            ci = p.stock.pop()
            ci.zone = "hand"
            p.hand.append(ci)
            g.log(f"    [移动] {ci.card.name}: stock(top) -> hand")
        return
    if op == "StockTopToWaitingRoom":
        # 自分のストックの上から1枚を、控え室に置く（库存顶→休息室）
        # 「2回行ったら…」形態（THP/S130-089 妖夢：攻击时先声明 2 次触发检查再扣库存）：
        # 若本次攻击声明了额外触发检查（extra_trigger_pending 挂起），扣减延后到
        # 触发步骤完成时（battle._trigger_check 尾部 flush）——绝不先扣再翻。
        if (getattr(ctx.game, "extra_trigger_pending", False)
                or getattr(ctx.game, "extra_trigger_checks", 0) > 0):
            ctx.game._tc_pending_stock_send = True
            return
        if p.stock:
            ci = p.stock.pop()
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            g.log(f"    [移动] {ci.card.name}: stock(top) -> waitingroom")
        return
    if op == "StockCharRevealStageIfTraitShare":
        # OVL/S99-048：己方角色1→库存；翻牌顶若与放库存角色共享特征则放舞台（否则放回）
        pool = p.all_stage_chars()
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 1, 1, prompt="选择要放入库存的己方角色")
        if not picked:
            return
        ci = picked[0]
        g.move_to(ci, "stock")
        saved_traits = set(ci.card.traits or [])
        if not p.deck:
            g.do_refresh(p)
        if p.deck:
            top = p.deck.pop()
            shared = bool(saved_traits & set(top.card.traits or []))
            if shared and top.is_character:
                pos = g.first_free_stage(p)
                if pos >= 0:
                    g.move_to(top, "stage", pos)
                    top.state = "stand"
                else:
                    top.zone = "waitingroom"
                    p.waiting_room.append(top)
            else:
                top.zone = "deck"
                p.deck.append(top)
                g.log(f"    [公开] {top.card.name} 特征不匹配，放回牌顶")
        return
    if op == "ClockSelectToHand":
        # 自分のクロックを1枚選び、手札に戻す（时钟任选回手）
        # 可选条件参数（如 AMG/W121-096「クロック置場の《縁》のキャラ」）；无参数时保持原行为
        _ccond = " ".join(args)
        _cpool = [ci for ci in p.clock if not _ccond or _eval(ctx, _ccond, that=ci)]
        if _cpool:
            picked = _choose_cards(ctx, _cpool, 1, 1,
                                   prompt="选择时钟区要回手牌的卡")
            for ci in picked:
                g.move_to(ci, "hand")
        return
    if op == "ClockTopToStock":
        # 自分のクロックの上から1枚を、ストック置場に置く（时钟顶→库存）
        if p.clock:
            ci = p.clock.pop()
            ci.zone = "stock"
            p.stock.append(ci)
            g.log(f"    [移动] {ci.card.name}: clock(top) -> stock")
        return
    if op == "ClockTopToStockUpTo":
        # [JP359] 「自分のクロックの上から**N枚まで**を、ストックにする」（WSR；`OS08/R08-053`
        #   族 5 段）——「まで」＝玩家选 0..N。口径与 `MillUpTo`（JP350）一致：
        #   人类 ⇒ `choose_number(N)`；AI/无头 ⇒ 取满 N（不改变既有行为）。
        _n = 1
        if args:
            try:
                _n = int(str(args[-1]).strip())
            except Exception:
                _n = 1
        _take = min(max(_n, 0), len(p.clock))
        _ctrl = ctx.controller
        if _ctrl is not None and getattr(_ctrl, "is_human", False):
            _cn = getattr(_ctrl, "choose_number", None)
            if _cn is not None:
                try:
                    _v = _cn(_take)
                    if isinstance(_v, int):
                        _take = max(0, min(_take, _v))
                except Exception:
                    pass
        for _ in range(_take):
            if not p.clock:
                break
            ci = p.clock.pop()
            ci.zone = "stock"
            p.stock.append(ci)
            g.log(f"    [移动] {ci.card.name}: clock(top) -> stock")
        return
    if op == "ClockTopToWaitingRoom":
        # 己方时钟区顶部（最近放入的一张）→ 休息室（自分のクロックの上から1枚）
        if p.clock:
            ci = p.clock.pop()
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            _notify_clock_to_wr(ctx, p)
            g.log(f"    [移动] {ci.card.name}: clock(top) -> waitingroom")
        return
    if op == "ClockTopToMarker":
        # 自分のクロックの上から1枚→このカードの下にマーカーとして表向きに置く（UMA/W119-003 等）
        if ctx.source is not None and p.clock:
            ci = p.clock.pop()
            ci.zone = "marker"
            ci.face_down = False
            ctx.source.markers.append(ci)
            g.log(f"    [移动] {ci.card.name}: clock(top) -> marker(faceup)")
        return
    if op == "ClockTopToHand":
        # 己方时钟区顶部 → 手牌（自分のクロックの上から1枚を、手札に戻す）
        if p.clock:
            ci = p.clock.pop()
            ci.zone = "hand"
            p.hand.append(ci)
            g.log(f"    [移动] {ci.card.name}: clock(top) -> hand")
        return
    if op == "OpponentStockBottomToWaitingRoom":
        # 对手库存区底部（最早放入的一张）→ 休息室（相手のストックの下から1枚）
        opp = g.other(p)
        if opp.stock:
            ci = opp.stock.pop(0)
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
            g.log(f"    [移动] {ci.card.name}: opponent stock(bottom) -> waitingroom")
        return
    if op == "AutoIfAndOnlyIf":
        return
    if op == "BlockEncore":
        _append_extra_unique(ctx.source, Step("BlockEncore"))
        return
    # [AUD-7] ⚠ [JP397] 该审计结论**已过时**：`DontStand` 现**有卡池产出**（`ws/jp_effect.py` 的
    #   `:5332`／`:5564`／`:5574`／`:15781`，以及 `ws/jp_cluster.py:307`）且**有引擎消费点**
    #   （`battle.py:253-256` 在 stand 阶段一次性检查 `ci.cant_stand`）。JP396 扫出池内有 **52 个
    #   cont body** 含该 op —— 它们此前因「cont 三关全否」被 `_apply_cont` 丢弃（静默失效），
    #   已在 `abilities._cont_has_effect_marker` 登记 `DontStand`/`CannotStand` 修复。故**不要**清理。
    if op in ("DontStand", "CannotStand"):
        # このカードは(次の)あなたのスタンドフェイズにスタンドしない：目标默认=源卡
        # （自身副作用）；无 source 兜底时 targets 空则无动作
        for ci in (list(ctx.targets) or ([ctx.source] if ctx.source is not None else [])):
            if ci is not None and ci.is_character and ci.zone == "stage":
                ci.cant_stand = True
        ctx.targets = []
        return
    if op == "GrantCantReverse":
        # そのターン中、このカードは【リバース】しない（反转免疫标记）
        _append_extra_unique(ctx.source, Step("CantReverse"))
        return
    if op == "CantBeReversed":
        # 内层【永】『…このカードはリバースしない』（多被 If(OpponentTurn) 条件包裹、
        # 由 refresh_continuous 每回合周期执行）：挂 CantReverse 免疫标记（查重）；
        # 『バトル相手とこのカード』版额外挂 CantReverseWithFoe——battle 反转结算时
        # 该卡的バトル相手也不反转（OVL/S99-032 等 CX 赋予能力）
        _append_extra_unique(ctx.source, Step("CantReverse"))
        if args and "WithFoe" in args:
            _append_extra_unique(ctx.source, Step("CantReverseWithFoe"))
        return
    if op == "GainSpecialEffect":
        # e.g. CannotUseBackup / CannotUseEvents: mark the source for checks
        # 側击禁令名归一：历史解析产物名 CannotSideAttack → battle 侧击检查消费名
        # CantSideAttack（后者亦由 FacingAndSelfCantSideAttack 授予路径直接挂载）；
        # 一次归一生效全池（此前 62 变体死标：battle.py:468 只认 CantSideAttack）
        if args and args[0] == "CannotSideAttack":
            args[0] = "CantSideAttack"
        # [P4a] 不可选名归一：解析产物名 CantBeTargeted → 引擎消费名 CannotBeTargeted
        #   （_untargetable_by 只认后者；此前 9 张卡的「相手の効果に選ばれない」实为死标，
        #   `_probe_markers.py` 全池审计实测）。同 CannotSideAttack 归一先例。
        if args and args[0] == "CantBeTargeted":
            args[0] = "CannotBeTargeted"
        if args and args[0] == "CantStandNextOpponentStandPhase":
            # 旧固化产物（THP/S130-005 等）：该名称无消费点且挂错对象（source）；
            # 正确机制 = CantStandNextTurn —— 对选中的对方目标卡一次性 cant_stand，
            # 对方下个竖立阶段保持横置（battle._stand_phase 消费）。
            # 目标缺失（无符合条件的对方卡）→ 效果无作用对象，不回退源卡
            # （旧兜底 or ctx.source 会把「选对方卡」误标到源卡自身）
            if not ctx.targets:
                ctx.targets = []
                return
            for _cs_ci in ctx.targets:
                if _cs_ci is not None and _cs_ci.is_character and _cs_ci.zone == "stage":
                    _cs_ci.cant_stand = True
                    g.log(f"    [不站起] {_cs_ci.card.name} 下个竖立阶段保持横置")
            ctx.targets = []
            return
        _append_extra_unique(ctx.source, Step(op, args))
        return
    if op == "IfOwner":
        # 条件针对源卡（拥有者）求值（如 GiveAll 'IfOwner InLocation CenterStage'）
        cond = " ".join(args)
        if _eval(ctx, cond, that=ctx.source):
            execute(ctx, st.children, depth + 1)
        else:
            for ch in st.children:
                if ch.op == "Else":
                    execute(ctx, ch.children, depth + 1)
                    break
        return
    if op == "PushTargets":
        if not hasattr(ctx, "_targets_stack"):
            ctx._targets_stack = []
        ctx._targets_stack.append(list(ctx.targets))
        return
    if op == "PopTargets":
        stack = getattr(ctx, "_targets_stack", None)
        if stack:
            ctx.targets = stack.pop()
        return
    if op == "PushX":
        if not hasattr(ctx, "_x_stack"):
            ctx._x_stack = []
        ctx._x_stack.append(ctx.x_value)
        return
    if op == "PopX":
        stack = getattr(ctx, "_x_stack", None)
        if stack:
            ctx.x_value = stack.pop()
        return
    if op == "TargetAll":
        cond = " ".join(args)
        pool = p.all_stage_chars() + g.other(p).all_stage_chars()
        ctx.targets = [c for c in pool if not cond or _eval(ctx, cond, that=c)]
        return
    if op == "ChooseRandomTarget":
        import random as _r
        n = _num(ctx, args[0]) if args and args[0].isdigit() else 1
        pool = list(ctx.targets)
        _r.shuffle(pool)
        ctx.targets = pool[:n]
        return
    if op == "TargetNthCardFromTop":
        zone = args[0] if args else "Deck"
        n = _num(ctx, args[1]) if len(args) > 1 else 1
        _ensure_zone_deck(p, zone, g)   # [JP353]
        cards = _zone_cards(ctx, zone)
        ctx.targets = [cards[-n]] if cards and 1 <= n <= len(cards) else []
        return
    if op == "TargetNthCardFromBottom":
        zone = args[0] if args else "Deck"
        n = _num(ctx, args[1]) if len(args) > 1 else 1
        _ensure_zone_deck(p, zone, g)   # [JP353]
        cards = _zone_cards(ctx, zone)
        ctx.targets = [cards[n - 1]] if cards and 1 <= n <= len(cards) else []
        return
    if op == "AddCurrentToSavedTargets":
        for ci in ctx.targets:
            if ci not in ctx.saved_targets:
                ctx.saved_targets.append(ci)
        return
    if op == "SearchLocationForMultipleTargets":
        # SearchLocationForMultipleTargets <zone> <n> <cond>
        zone = args[0] if args else "Deck"
        idx = 1
        nmax = _num(ctx, args[idx]) if len(args) > idx else 1
        idx += 1
        cond = " ".join(args[idx:])
        _ensure_zone_deck(p, zone, g)   # [JP353] 牌库 zone 先补足（不足即刷新）
        matched = [c for c in _zone_cards(ctx, zone)
                   if not cond or _eval(ctx, cond, that=c)]
        ctx.targets = matched
        ctx._search_min = 0
        ctx._search_max = nmax
        ctx._search_zone = zone
        return
    if op == "SearchDeckForTarget":
        cond = " ".join(args)
        matched = [c for c in p.deck if not cond or _eval(ctx, cond, that=c)]
        ctx.targets = matched
        ctx._search_min = 0
        ctx._search_max = 1
        ctx._search_zone = "deck"
        return
    if op == "RevealExactly":
        # 精确展示卡组顶 N 张（[JP352] 牌库不足**先刷新**：用户规则「任何情况都刷新」）
        zone = args[0] if args else "Deck"
        n = _num(ctx, args[1]) if len(args) > 1 else 1
        cards = _zone_top(ctx, zone, n, up_to=False)
        for ci in cards:
            g.log(f"    [展示] {p.name} 展示：{ci.card.name}")
        ctx.peeked = cards
        ctx.targets = cards
        ctx.peek_scope = list(cards)      # [R342] 同 RevealUpTo
        if cards:
            ctx.last_revealed = cards[-1]   # 与 RevealDeckTop1/RevealUpTo 对齐（Revealed* 谓词用）
            # [JP249] 另存「**自己**这次效果公开的卡」（对手的公开写 opp_revealed）：
            #   两者不可共用 last_revealed —— 双方各公开 1 张时会被后者覆盖
            #   （Fsi/W65-P01「あなたの…レベルが相手の…以上なら」）。
            ctx.my_revealed = cards[-1]
            # 公开卡需向玩家展示确认（THP/S130-070 等「1枚を公開する」）
            try:
                _show_flipped(ctx, f"{p.name} 公开卡组顶 {len(cards)} 张", list(cards))
            except Exception:
                pass
        return
    if op == "RevealHand":
        for ci in p.hand:
            g.log(f"    [展示] {p.name} 展示手牌：{ci.card.name}")
        _show_flipped(ctx, f"{p.name} 的手牌（{len(p.hand)} 张）", list(p.hand))
        return
    if op == "RevealOpponentHand":
        # [NIK-58b]「相手の手札を見てよい」= 查看对手手牌（非公开）⇒ 只给发动方看
        opp = g.other(p)
        g.log(f"    [查看] {p.name} 查看 {opp.name} 的手牌 {len(opp.hand)} 张")
        _show_flipped(ctx, f"查看 {opp.name} 的手牌（{len(opp.hand)} 张）", list(opp.hand))
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "OpponentPay":
        n = _num(ctx, args[0]) if args and args[0].isdigit() else 1
        opp = g.other(p)
        if len(opp.stock) < n:
            return
        for _ in range(n):
            ci = opp.stock.pop()
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
            ctx.game.log(f"    [移动] {ci.card.name}: stock -> waitingroom（支付费用）")
        return
    if op == "OpponentPlaceOnStage":
        for ci in list(ctx.targets):
            _move(ctx, ci, "opponentstage")
        ctx.targets = []
        return
    if op == "NarrowToHighestLevel":
        if ctx.targets:
            mx = max((c.level for c in ctx.targets), default=0)
            ctx.targets = [c for c in ctx.targets if c.level == mx]
        return
    if op == "IncreaseMaxHandSize":
        n = _num(ctx, args[0]) if args else 1
        p.max_hand_size = getattr(p, "max_hand_size", 7) + n
        return
    if op == "TargetSentToPayCost":
        # 目标 = 刚支付费用时送入休息室的卡
        ctx.targets = list(getattr(ctx, "last_paid_cards", []))
        return
    if op == "ForcePayCost":
        # 强制付费（不询问）：ForcePayCost <cost segment> { body }
        if args and args[0].isdigit():
            n = int(args[0])
            if g.pay_stock(p, n):
                extra_ok = True
                rem = list(args[1:])
                while rem:
                    rem, ok = _pay_cost_segment(ctx, rem)
                    if not ok:
                        extra_ok = False
                        break
                if extra_ok:
                    execute(ctx, st.children, depth + 1)
                else:
                    for _ in range(n):
                        if p.stock:
                            ci = p.stock.pop()
                            ci.zone = "waitingroom"
                            p.waiting_room.append(ci)
                            ctx.game.log(f"    [移动] {ci.card.name}: stock -> waitingroom（支付费用）")
            return
        if args and args[0] in ("Discard", "Send", "Clock", "SendFromWaitingRoomToBottom", "SendClimax"):
            _pay_cost_special(ctx, st, args, depth)
            return
        return
    if op == "ChangeRested":
        # 将目标变为横置状态
        for ci in ctx.targets:
            if ci.is_character and ci.zone == "stage":
                ci.state = "rest"
        return
    if op == "Shift":
        # 换装（Shift/ClockShift）：选手牌 1 张卡，与时计区中的此卡交换
        if ctx.source is None or ctx.source.zone != "clock":
            return
        hand_pool = [c for c in p.hand]
        if not hand_pool:
            return
        picked = _choose_cards(ctx, hand_pool, 1, 1, prompt="换装：选择手牌中要交换的卡")
        if picked:
            hc = picked[0]
            src_pos = -1
            for i, cc in enumerate(p.clock):
                if cc is ctx.source:
                    src_pos = i
                    break
            # 时计区此卡 -> 手牌
            g._remove_from_zone(ctx.source)
            ctx.source.zone = "hand"
            p.hand.append(ctx.source)
            # 手牌卡 -> 时计区（原位置）
            g._remove_from_zone(hc)
            hc.zone = "clock"
            if src_pos >= 0:
                p.clock.insert(src_pos, hc)
            else:
                p.clock.append(hc)
            g.check_level_up(p)
            g.log(f"    [换装] {ctx.source.card.name} 回手牌，{hc.card.name} 进时计区")
        return
    if op == "ChooseNumber":
        # 玩家选择 0~N 的数字，存到 ctx.chosen_number 与 X
        n = _num(ctx, args[0]) if args else 0
        ctrl = ctx.controller
        if ctrl is not None and getattr(ctrl, "is_human", False):
            cn = getattr(ctrl, "choose_number", None)
            if cn is not None:
                try:
                    v = cn(n)
                    if isinstance(v, int) and 0 <= v <= n:
                        ctx.chosen_number = v
                        ctx.x_value = v
                        return
                except Exception:
                    pass
        ctx.chosen_number = 0
        return
    if op == "BecomeNewBattleOpponent":
        # 目标成为源卡的新战斗对手
        if ctx.source is not None and ctx.targets:
            ctx.source.battle_opponent = ctx.targets[0]
            ctx.targets[0].battle_opponent = ctx.source
        return
    if op == "Backup":
        # 作为助太刀使用时给目标/防御角色 +N 力量
        n = _num(ctx, args[0]) if args else 0
        targets = ctx.targets or ([ctx.source.battle_opponent] if ctx.source is not None
                                  and ctx.source.battle_opponent is not None else [])
        for ci in targets:
            if ci is not None and ci.is_character:
                ci.power_bonus += n
        return
    if op == "PlayEvent":
        # 从手牌选择 1 张事件卡并使用（PlayEvent）
        events = [c for c in p.hand if c.card.is_event]
        if events:
            from .abilities import play_event_ability
            picked = _choose_cards(ctx, events, 1, 1, prompt="选择要使用的事件")
            for ci in picked:
                play_event_ability(g, p, ci, ctx.controller)
        return
    if op == "PlayEventFreeFromHand":
        # 手札のレベル条件と色条件を満たした「名」を1枚まで選び、コストを払わずにプレイする
        name = " ".join(args).replace("NameEquals ", "")
        pool = [ci for ci in p.hand if ci.card.is_event
                and (_nm(ci.card.name) == _nm(name) or name in getattr(ci.card, "aliases", []))]
        if pool:
            picked = _choose_cards(ctx, pool, 0, 1, prompt="选择要免费使用的事件（可不选）")
            for ci in picked:
                g._remove_from_zone(ci)
                ctx2 = EffectContext(g, p, ci, ctx.controller)
                ctx2.trigger = "事件效果"
                for ab in ci.card.abilities:
                    # [NIK-45] 与 play_event_ability 同口径：counter 段（カウンター
                    #   事件的主效果）也必须执行，否则「卡移出手牌但效果不执行」。
                    if ab.kind in ("effect", "counter"):
                        execute(ctx2, ab.body)
                        from .abilities import refresh_continuous
                        refresh_continuous(p)
        return
    if op == "HandClock":
        # 选手牌 1 张卡放入时计区
        if p.hand:
            picked = _choose_cards(ctx, p.hand, 1, 1, prompt="选择要放入时计区的手牌")
            for ci in picked:
                g.move_to(ci, "clock")
                g.check_level_up(p)
        return
    if op == "ExtraTurn":
        # 额外回合：本回合结束后同一玩家再行动一次
        ctx.game.extra_turn_pending = True
        return
    if op == "CostOptions":
        # 费用选项（CostOptions 选项文本）；选择结果存 ctx.cost_option_choice
        text = " ".join(args)
        options = [s.strip() for s in text.split("|") if s.strip()]
        ctrl = ctx.controller
        if options and ctrl is not None and getattr(ctrl, "is_human", False):
            co = getattr(ctrl, "choose_option", None)
            if co is not None:
                try:
                    ch = co(ctx, "选择费用支付方式：", options)
                    if isinstance(ch, int) and 0 <= ch < len(options):
                        ctx.cost_option_choice = ch
                        return
                except Exception:
                    pass
        ctx.cost_option_choice = 0
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "OptionalExec":
        # 玩家可选执行的整组效果（『…してよい』整体可选——シャルティア型 CX
        # 送忆回场等）：human 询问确认后执行 children；AI/无交互默认执行
        if getattr(ctx.controller, "is_human", False) \
                and getattr(ctx.controller, "ask_yes_no", None):
            prompt = " ".join(args) if args else "是否执行该效果？"
            try:
                if not ctx.controller.ask_yes_no(ctx, prompt):
                    return
            except Exception:
                pass
        execute(ctx, st.children, depth + 1)
        return
    if op == "Requirement":
        # 条件标记：满足条件时才执行子块（Requirement <cond>）
        cond = " ".join(args)
        if _eval(ctx, cond):
            execute(ctx, st.children, depth + 1)
        return
    if op == "ChangeCost":
        # 改变此卡费用（手牌中；ChangeCost <n>）
        n = _num(ctx, args[0]) if args else 0
        if ctx.source is not None:
            ctx.source.cost_bonus += n
        return
    if op == "GainTriggerIcon":
        # 获得触发图标（如 AN-94: 高潮区有风触发时自身获得 LoneWind）
        icon = " ".join(args).strip()
        if ctx.source is not None and icon:
            if icon not in ctx.source.extra_triggers:
                ctx.source.extra_triggers.append(icon)
        return
    if op.startswith("CanSendMarkersToPayFor") or op.startswith("CanSendMarkerInsteadOfStock") \
            or op.startswith("CanSendMarkersToPay"):
        # 指示物可代付费用（标记到源卡，PayCost 支付时检查）
        if ctx.source is not None:
            ctx.source.extra_abilities.append(Step(op, args))
        return
    if op == "OverrideTriggerIconEffect":
        # e.g. DOOR trigger override: mark the source; the trigger check consults it
        if ctx.source is not None:
            ctx.source.extra_abilities.append(Step(op, args))
        return
    if op == "GainAbility":
        # conditional ability gained while a Cont condition holds (nested ability
        # headers like 'Auto: OnReverseOpponent' inside GainEffect blocks).
        # Encore abilities are consumed by the encore phase; other triggers are
        # scanned by trigger_auto and their body executed when the event fires.
        if ctx.source is not None:
            trig = " ".join(str(a) for a in args) if args else ""
            if not trig:
                # bare ability block (e.g. inside ScheduleEffect): run it now
                execute(ctx, st.children, depth + 1)
            elif trig.startswith("Encore"):
                nx = Step("EncoreAbility", args)
                nx._until_opp_ttl = getattr(st, "_until_opp_ttl", 0)
                ctx.source.extra_abilities.append(nx)
            else:
                key_or_text = trig
                if trig.startswith(("自】", "起】", "永】", "【")):
                    # 旧式固化産物：GainAbility 收到的是内层能力日文全文
                    # （『【自】…』模板剥【后的形态，如 THP/S130-061 等）——
                    # 直接掛日文文本在 trigger_auto 掃描中永遠匹配不到事件 key，
                    # 故在此結構化：parse 出 (trigger key, body) 再掛載。
                    stx = _struct_gain_ability_text(trig, getattr(st, "_until_opp_ttl", 0))
                    if stx is not None:
                        ctx.source.extra_abilities.append(stx)
                        return
                nx = Step("GainAbility", args, list(st.children))
                nx._until_opp_ttl = getattr(st, "_until_opp_ttl", 0)
                ctx.source.extra_abilities.append(nx)
        return
    if op == "Stand":
        for ci in ctx.targets:
            if ci.is_character and ci.zone == "stage":
                ci.state = "stand"
        return
    if op == "AddSelfToTargets":
        if ctx.source is not None and ctx.source not in ctx.targets:
            ctx.targets.append(ctx.source)
        return
    if op == "GainEffectUntil":
        # same as GainEffect; the per-turn cleanup already removes it at the
        # end of the turn, which matches the 'until end of X turn' semantics
        # 同 GainEffect：按能力文本推定跨对方回合标记（固化产物丢失 ttl）
        _ottl = _opp_ttl_of(ctx)
        if _ottl:
            _mark_opp_ttl(list(st.children), _ottl)
        holder = ctx.targets[0] if ctx.targets else ctx.source
        if holder is not None:
            for ch in st.children:
                if ch.op == "GainAbility" and ch.args and str(ch.args[0]).startswith("Encore"):
                    nx = Step("EncoreAbility", ch.args)
                    nx._until_opp_ttl = getattr(ch, "_until_opp_ttl", 0)
                    holder.extra_abilities.append(nx)
                else:
                    if ch.op == "GainAbility" and ch.args and str(ch.args[0]).startswith(
                            ("自】", "起】", "永】", "【")):
                        # 旧式固化産物の日文全文（同 GainEffect 処理）：結構化後挂載
                        stx = _struct_gain_ability_text(
                            str(ch.args[0]), getattr(ch, "_until_opp_ttl", 0))
                        if stx is not None:
                            holder.extra_abilities.append(stx)
                            continue
                    holder.extra_abilities.append(ch)
        return
    if op == "ScheduleEffect":
        # register children to run when a custom event fires (e.g. 'Toast');
        # the event may be written as 'OnCustomEvent <name>' or just '<name>'
        event = args[1] if len(args) > 1 and args[0] == "OnCustomEvent" else (args[0] if args else "")
        key = (id(p), event)
        g.custom_events.setdefault(key, []).append(list(st.children))
        return
    if op == "TriggerCustomEvent":
        event = args[0] if args else ""
        key = (id(p), event)
        bodies = g.custom_events.pop(key, [])
        for body in bodies:
            execute(ctx, body, depth + 1)
        return
    if op == "AddToOtherCardsTriggerIcon":
        # grant a trigger icon to every card of yours (in all zones) matching cond
        icon = args[0] if args else ""
        cond = " ".join(args[1:])
        if icon:
            inner = TRIGGER_MAP.get(icon, TRIGGER_MAP.get(icon.title(), icon.lower()))
            for ci in _all_cards_of(p):
                if not cond or _eval(ctx, cond, that=ci):
                    if inner not in ci.extra_triggers:
                        ci.extra_triggers.append(inner)
        return
    if op == "TriggerCheck":
        # perform an additional trigger check during this attack
        # 无参形态 = 额外 1 次（卡面「トリガーチェックを2回行う」）
        ctx.game.extra_trigger_pending = True
        ctx.game.extra_trigger_checks = getattr(ctx.game, "extra_trigger_checks", 0) + 1
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op in ("EndRepeat", "Tag", "Quick", "ActivationRequirement",
              "Alarm", "BrainstormTrigger", "InMemory", "FlipFaceDown",
              "AutoIfAndOnlyIf", "Text", "AIChoice", "Message", "Text:",
              "Auto:", "Act_Backup:", "Cont:", "Act_Backup", "Act:", "Act",
              "Auto", "HandAction:", "Trait1", "Trait2", "Trigger", "Combo",
              "EffectText", "AINote", "InWaitingRoom", "TempLabel", "Slow",
              "Resonate"):
        # informational / unsupported-but-ignorable
        return

    # ---------------- 补全缺失 op（第二批） ----------------
    if op == "ShuffleDeck":
        # 自分の山札をシャッフルする
        g.shuffle(p)
        return
    if op == "ShuffleStock":
        g.shuffle(p)
        return
    if op == "SearchDeckForTargets":
        # 自分の山札検索。产物里两种 arg 形（`zh_desc._op_searchdeck` 同样识别两种）：
        #   长形 [翻看数, 最少, 最多, 条件…]；短形 [条件]
        # [AUD1-6c] 多筛选必须**逐条 AND**（旧写法空格拼成一条 ⇒ `_eval` 认不出 ⇒ 候选恒空；
        #   与 `SearchLocationForTargets` 同款；单筛选调用方行为逐字不变）
        # [R342] 两处语义修复（原实现两处都坏，`_probe_sdft.py` 实跑取证）：
        #   ① 长形第一参「翻看数」原先只赋给局部 `limit` 后**从未使用** ⇒
        #      「上からN枚まで見て…選んで」（`BD/W95-P56` 等 63 张）退化成全牌库检索。
        #      现按检视集 `ctx.peek_scope`（`RevealUpTo`/`RevealExactly` 建立）收紧；
        #      没有检视范围时退回牌库顶 N 张。
        #   ② 短形（`['IsClimax']` 等 27 张）原先 `_filters = args[3:]` 恒为空、
        #      `all([])` 为真 ⇒ 条件被整条丢掉，可从牌库任取。现短形整个 args 都是条件。
        a0 = str(args[0]) if args else ""
        if len(args) < 3:
            mn, mx = 0, 1                 # 短形：最少 0 / 最多 1
            _filters = [a for a in args if a]
            _scope_arg = ""
        else:
            mn = int(args[1]) if len(args) > 1 and str(args[1]).isdigit() else 0
            mx = int(args[2]) if len(args) > 2 and str(args[2]).isdigit() else 1
            _filters = [a for a in args[3:] if a]
            # 只有数字/X 是「上からN枚まで見て」的翻看数；`All` = 真·全牌库检索
            _scope_arg = a0 if (a0.isdigit() or a0 in ("X", "Ｘ")) else ""
        cond = " ".join(_filters) if _filters else "Any"
        if _scope_arg:
            _scope = getattr(ctx, "peek_scope", None)
            if _scope is not None:
                pool = [c for c in _scope if getattr(c, "zone", "") == "deck"]
            else:
                _n = _num(ctx, _scope_arg)
                pool = _deck_top_cards(p, _n) if _n > 0 else []
        else:
            pool = list(p.deck)
        picked = []
        if pool:
            cands = [c for c in pool if all(_eval(ctx, f, that=c) for f in _filters)]
            if not cands and len(_filters) > 1:
                cands = [c for c in pool if _eval(ctx, cond, that=c)]
            picked = _choose_cards(ctx, cands, mn, mx,
                                   prompt="选择要加入手牌的卡（可不选）")
            for ci in picked:
                p.deck.remove(ci)
                _move(ctx, ci, "hand")
        ctx.targets = picked
        return
    if op == "DeckSearchClimaxSameAsWR":
        # 『山札を見て控室にあるCXと同じカード名のCXを1枚まで探す』：取控室任一张
        # CX 名（优先第1张），检索卡组同名 CX → 展示并入手，卡组洗牌
        if not p.waiting_room:
            return
        wname = None
        for _c in p.waiting_room:
            if _c.card.is_climax:
                wname = _c.card.name
                break
        if wname is None:
            return
        wname = re.sub(r"\s+", "", wname or "")
        pool = list(p.deck)
        cands = [c for c in pool if c.card.is_climax
                 and re.sub(r"\s+", "", c.card.name or "") == wname]
        if cands:
            picked = _choose_cards(ctx, cands, 0, 1,
                                   prompt="选择要加入手牌的同名高潮卡（可不选）")
            for ci in picked:
                p.deck.remove(ci)
                _move(ctx, ci, "hand")
            g.shuffle(p)
        return
    if op == "SearchDeckRevealToOpponent":
        # 山札検索（条件卡N枚まで選んで相手に見せる；不移动，卡留在牌堆），
        # 后续由 OpponentChoosesOneToWR 分配（526 BD/WE49-04）
        limit = _num(ctx, args[0]) if args else 1
        # [AUD1-6] mn/mx 走 `_num` ⇒ 支持动态 `X`（「Ｘ枚まで選んで相手に見せ」）
        mn = _num(ctx, args[1]) if len(args) > 1 else 0
        mx = _num(ctx, args[2]) if len(args) > 2 else 1
        cond = " ".join(args[3:]) if len(args) > 3 else "Any"
        # [AUD1-6d] 多筛选必须**逐条 AND**（旧写法空格拼成一条 ⇒ `_eval` 认不出 ⇒ 候选恒空；与 SearchLocationForTargets 同款）
        _filters_sd = [a for a in args[3:] if a]
        pool = list(p.deck)
        cands = [c for c in pool if all(_eval(ctx, f, that=c) for f in _filters_sd)]
        if not cands and len(_filters_sd) > 1:
            cands = [c for c in pool if _eval(ctx, cond, that=c)]
        picked = []          # [AUD1-6f] 初始化（空牌堆时 ctx.targets = picked 不能 NameError）
        if pool:
            picked = _choose_cards(ctx, cands, mn, mx,
                                   prompt="选择要展示给对手的卡（可不选）")
        ctx.targets = picked
        # [AUD1-6] 公开的这批同时进 `peeked`：后续 `PutTheRestIntoTheWaitingRoom`
        #   靠它把「其余被公开的卡」送休息室（此刻卡仍在牌堆里，zone == 'deck'）
        ctx.peeked = list(picked)
        return
    if op == "OpponentChoosesOneToWR":
        # 展示的卡中对方选1张放控室，其余加入己方手牌（526 BD/WE49-04）
        pool = list(ctx.targets or [])
        if not pool:
            return
        opp = g.other(p)
        opp_ctrl = (getattr(g, "controller_p2", None) if opp is g.players[1]
                    else getattr(g, "controller_p1", None))
        chosen = []
        if opp_ctrl is not None and getattr(opp_ctrl, "choose_cards", None):
            try:
                chosen = opp_ctrl.choose_cards(
                    EffectContext(g, opp, ctx.source, opp_ctrl),
                    pool, 1, 1, "对方选择1张放入休息室的卡")
            except Exception:
                chosen = []
        if not chosen:
            chosen = pool[:1]
        picked = chosen[0]
        g.log(f"    [展示] 对方选择了 {picked.card.name} 放入休息室")
        for ci in pool:
            p.deck.remove(ci)
            if ci is picked:
                # 对手选中的卡放入对方控室（该卡转由对手区域持有）
                g._remove_from_zone(ci)
                ci.zone = "waitingroom"
                opp.waiting_room.append(ci)
            else:
                _move(ctx, ci, "hand")
        ctx.targets = [picked]
        return
    if op == "SearchDeckToWR":
        # 山札を見て条件のカードをN枚まで選び、控え室に置く（556 GBF/S134-039/064）
        mn = int(args[0]) if args and args[0].isdigit() else 0
        mx = int(args[1]) if len(args) > 1 and args[1].isdigit() else 1
        cond = " ".join(args[2:]) if len(args) > 2 else "Any"
        pool = list(p.deck)
        picked = []
        if pool:
            cands = [c for c in pool if _eval(ctx, cond, that=c)]
            picked = _choose_cards(ctx, cands, mn, mx,
                                   prompt="选择要放入休息室的卡（可不选）")
            for ci in picked:
                p.deck.remove(ci)
                _move(ctx, ci, "waitingroom")
        ctx.targets = picked
        return
    if op == "OpponentWRToDeckTop":
        # 相手の控え室のカードをX枚まで選び、山札の上に好きな順番で置く（556 GBF/S134-002）
        opp = g.other(p)
        n = _num(ctx, args[0]) if args else 1
        pool = list(opp.waiting_room)
        chosen = _choose_cards(ctx, pool, 0, n, prompt="选择对方休息室的卡放到其卡组顶（可不选）")
        for ci in chosen:
            opp.waiting_room.remove(ci)
            ci._encore_offer = False
            ci.zone = "deck"
            opp.deck.append(ci)
        return
    if op == "OpponentFrontAllToClock":
        # 相手の前列のキャラすべてを、クロック置場に好きな順番で置く（556 GBF/S134-082）
        opp = g.other(p)
        front = [opp.stage[pos] for pos in CENTER_STAGE if opp.stage[pos] is not None]
        for ci in front:
            g._remove_from_zone(ci)
            ci.zone = "clock"
            opp.clock.append(ci)
        return
    if op == "OpponentStockToDeckShuffle":
        # 相手は自分のストックすべてを山札に戻し、シャッフルし、同じ枚数をストック置場に置く（556 GBF/S134-058/088）
        opp = g.other(p)
        n = len(opp.stock)
        for ci in list(opp.stock):
            opp.stock.remove(ci)
            ci.zone = "deck"
            opp.deck.append(ci)
        g.shuffle(opp)
        for _ in range(n):
            _ensure_deck(opp, 1)          # [JP351] 牌库不足先刷新（用户规则）
            if not opp.deck:
                break
            ci = opp.deck.pop()
            ci.zone = "stock"
            opp.stock.append(ci)
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "DeckTopToStockBottom":
        # 自分の山札の上から1枚までを、ストック置場の下に置く（556 GBF/S134-087）
        _ensure_deck(p, 1)          # [JP352] 牌库不足先刷新（用户规则）
        if p.deck:
            ci = p.deck.pop()
            ci.zone = "stock"
            p.stock.insert(0, ci)
        return
    if op == "ClockTopToWRUpToN":
        # 自分のクロックの上からN枚までを、控え室に置く（556 GBF/S134-019）：
        # 「まで」= 至多 N 张（可 0）→ 玩家选择（原实现强制取满 N 张，名不副实已修正）
        n = _num(ctx, args[0]) if args else 1
        pool = list(reversed(p.clock[-max(0, n):])) if p.clock else []
        if pool:
            picked = _choose_cards(ctx, pool, 0, len(pool),
                                   prompt="选择要送入休息室的时钟区顶部卡（至多 %d 张，可不选）" % n)
            for ci in picked:
                g._remove_from_zone(ci)
                ci.zone = "waitingroom"
                p.waiting_room.append(ci)
        return
    if op == "ClockBottomToStock":
        # 自分のクロックの下から1枚を、ストック置場に置く（382 BD/W95-039）
        if p.clock:
            ci = p.clock.pop(0)   # 底部（最早放入）
            ci.zone = "stock"
            p.stock.append(ci)
        return
    if op == "FacingAndSelfCantSideAttack":
        # このカードの正面のキャラとこのカードはサイドアタックできない（382 BD/W95-083）：
        # 自身挂 CantSideAttack（battle 攻击方侧击检查）；正面对方角色挂
        # FacingCantSideAttack（battle 被侧击方检查已有）
        if ctx.source is None:
            return
        if not any(getattr(e, "op", None) == "GainSpecialEffect"
                   and "CantSideAttack" in (getattr(e, "args", None) or [])
                   for e in ctx.source.extra_abilities):
            ctx.source.extra_abilities.append(Step("GainSpecialEffect", ["CantSideAttack"]))
        # 正面对方角色
        src_pos = next((pos for pos in (0, 1, 2) if p.stage.get(pos) is ctx.source), None)
        if src_pos is not None:
            opp = g.other(p)
            facing = opp.stage.get(src_pos)
            if facing is not None and not any(
                    getattr(e, "op", None) == "GainSpecialEffect"
                    and "FacingCantSideAttack" in (getattr(e, "args", None) or [])
                    for e in facing.extra_abilities):
                facing.extra_abilities.append(Step("GainSpecialEffect", ["FacingCantSideAttack"]))
        return
    if op == "StandingCharToWR":
        # スタンドしている《X》のキャラを1枚選び、控え室に置く（382 BD/W95-072）
        cond = " ".join(args)
        pool = [c for c in p.all_stage_chars()
                if c.state == "stand" and (not cond or _eval(ctx, cond, that=c))]
        if not pool:
            return
        chosen = _choose_cards(ctx, pool, 1, 1, prompt="选择要送入休息室的站姿己方角色")
        if not chosen:
            return
        ci = chosen[0]
        pos = next((x for x in (0, 1, 2, 3, 4) if p.stage[x] is ci), None)
        if pos is not None:
            p.stage[pos] = None
        g._remove_from_zone(ci)
        ci.zone = "waitingroom"
        p.waiting_room.append(ci)
        return
    if op == "ReverseBattleOpponent":
        # このカードのバトル相手をリバースする（382 BD/W95-055 内層）
        if ctx.source is not None and ctx.source.battle_opponent is not None:
            _bo = ctx.source.battle_opponent
            if not _reverse_immune_by_opp_effect(ctx, _bo):
                _bo.state = "reverse"
            else:
                g.log(f"    [免疫] {_bo.card.name} 不被对方角色效果倒置")
        return
    if op == "OpponentWRToDeckBottom":
        # 相手の控え室のカードをN枚まで選び、山札の下に置く（382 BD/W95-007b）
        opp = g.other(p)
        n = _num(ctx, args[0]) if args else 1
        pool = list(opp.waiting_room)
        chosen = _choose_cards(ctx, pool, 0, n, prompt="选择对方休息室的卡放到其卡组底（可不选）")
        for ci in chosen:
            opp.waiting_room.remove(ci)
            ci._encore_offer = False
            ci.zone = "deck"
            opp.deck.insert(0, ci)
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "OpponentLevelSwap":
        # あなたは相手のレベルN以上のキャラ1枚を選んでよい。そうしたら、相手は自分の
        # 控え室のレベルＸ（Ｘ=選んだレベル-1）以下のキャラ1枚を選び、入れ替える
        # （382 BD/W95-010 内层）
        opp = g.other(p)
        pool = list(getattr(opp, "level", None) or [])
        if not pool:
            return
        ctrl = ctx.controller
        if ctrl is not None and getattr(ctrl, "is_human", False):
            picked = _choose_cards(ctx, pool, 0, 1, prompt="选择对方等级区要换出的卡（可不选）")
            if not picked:
                return
            lv = picked[0]
        else:
            lv = pool[0]
        x = max(0, (getattr(lv, "level", None) or 0) - 1)
        wr_pool = [c for c in getattr(opp, "waiting_room", None) or []
                   if (getattr(c, "level", None) or 0) <= x]
        if not wr_pool:
            return
        opp_ctrl = getattr(g, "controller_p2" if opp is g.players[1] else "controller_p1", None)
        if opp_ctrl is not None and getattr(opp_ctrl, "is_human", False):
            cc = getattr(opp_ctrl, "choose_cards", None)
            picked_wr = list(cc(EffectContext(g, opp, None, opp_ctrl), wr_pool, 0, 1,
                                prompt="选择自己休息室要放入等级区的卡（可不选）") or []) if cc else []
        else:
            picked_wr = wr_pool[:1]
        if not picked_wr:
            return
        wr = picked_wr[0]
        g._remove_from_zone(lv)
        lv.zone = "waitingroom"
        opp.waiting_room.append(lv)
        g._remove_from_zone(wr)
        wr.zone = "level"
        opp.level.append(wr)
        g.log(f"    [交换] 对方等级 {lv.card.name} → 休息室，休息室 {wr.card.name} → 等级区")
        return
    if op == "PlayFromWRNoColor":
        # 控え室のカードを「そのメインフェイズ中、色条件免除で控え室からプレイ」
        # （BD/W95-107）：把目标卡移入手牌并挂 IgnoreColorRequirement（色豁免，
        # can_play_card grant）+ wr_origin 标记——打出走正常手牌流程；若主阶段
        # 结束仍未打，回合开始清理时送回控え室（近似「そのメインフェイズ中」窗口）
        if not ctx.targets:
            return
        ci = ctx.targets[0]
        if getattr(ci, "zone", "") != "waitingroom":
            return
        g._remove_from_zone(ci)
        ci.zone = "hand"
        p.hand.append(ci)
        for tag in ("IgnoreColorRequirement", "wr_origin"):
            if not any(getattr(e, "op", None) == "GainSpecialEffect"
                       and tag in (getattr(e, "args", None) or [])
                       for e in getattr(ci, "extra_abilities", None) or []):
                ci.extra_abilities.append(Step("GainSpecialEffect", [tag]))
        g.log(f"    [手牌] {ci.card.name} 移入手牌（本主阶段可从控室免色打出）")
        ctx.targets = []
        return
    if op == "NamedFromMarkerOrWRToSelfSlot":
        # [JP522] `OS10/R10-082`／`-082OFR`／`-082SP`（授予内层「チェンジ」）：
        #   `あなたはこのカードのマーカー**か**自分の控え室の、「X」を1枚選び、
        #    **このカードがいる枠に置き**、このカードを**表向きでそのキャラのマーカー**にする。`
        #   ⇒ 与既有 `MarkerNamedSwapSelf` 的差别：① 源可以是**控室**（不只是此卡下的 marker）；
        #     ② **不回换**（永久互换，无回合末 swap-back）。
        _name = re.sub(r"\s+", "", " ".join(args))
        if ctx.source is None:
            return
        _src = ctx.source
        _pool = [mk for mk in (_src.markers or [])
                 if _name and re.sub(r"\s+", "", mk.card.name or "") == _name]
        _pool += [c for c in p.waiting_room
                  if _name and re.sub(r"\s+", "", c.card.name or "") == _name]
        if not _pool:
            return
        _picked = _choose_cards(ctx, _pool, 1, 1, prompt="选择要放到此卡所在格的卡")
        if not _picked:
            return
        _mk = _picked[0]
        _pos = next((x for x in (0, 1, 2, 3, 4) if p.stage.get(x) is _src), None)
        if _pos is None:
            return
        if _mk in (_src.markers or []):
            _src.markers = _MarkerList(_src, [m for m in (_src.markers or []) if m is not _mk])
        g._remove_from_zone(_mk)
        p.stage[_pos] = _mk
        _mk.zone = "stage"
        _mk.state = "rest"
        g._remove_from_zone(_src)
        _src.zone = "marker"
        _src.face_down = False
        _mk.markers.append(_src)
        g.log(f"    [互换] {_mk.card.name} 上场，{_src.card.name} 成为其指示物（不回换）")
        ctx.targets = [_mk]
        return
    if op == "MarkerNamedSwapSelf":
        # マーカーの「名」1枚とこのカードを選び、入れ替え、ターンの終わりにそれらを
        # 入れ替える（382 BD/W95-017 起2）：名卡（marker）上場于此卡原枠、此卡成为其
        # 表向き marker；回合末 DoPendingMarkerSwapBack 换回（原状恢复）
        name = re.sub(r"\s+", "", " ".join(args))
        if ctx.source is None:
            return
        src = ctx.source
        pool = [mk for mk in (src.markers or [])
                if name and (re.sub(r"\s+", "", mk.card.name or "") == name)]
        if not pool:
            return
        mk = pool[0]
        pos = next((x for x in (0, 1, 2, 3, 4) if p.stage.get(x) is src), None)
        if pos is None:
            return
        src.markers.remove(mk)
        g._remove_from_zone(mk)
        p.stage[pos] = mk
        mk.zone = "stage"
        mk.state = "rest"
        g._remove_from_zone(src)
        src.zone = "marker"
        src.face_down = False
        mk.markers.append(src)
        g.log(f"    [互换] {mk.card.name} 上场，{src.card.name} 成为其指示物（回合末换回）")
        p._pending_marker_swap = (mk, src, pos)
        _schedule_timed_children(ctx, "EndOfMyTurn",
                                 Step("MarkerSwapBackSched", [],
                                      children=[Step("DoPendingMarkerSwapBack", [])]))
        ctx.targets = [mk]
        return
    if op == "DoPendingMarkerSwapBack":
        # MarkerNamedSwapSelf 的回合末换回：名卡回 src 下 marker、src 回场原枠
        sb = getattr(p, "_pending_marker_swap", None)
        if sb:
            mk, src, pos = sb
            p._pending_marker_swap = None
            if mk is not None and getattr(mk, "zone", "") == "stage":
                mk.markers = _MarkerList(mk, [m for m in (mk.markers or []) if m is not src])
                g._remove_from_zone(mk)
                mk.zone = "marker"
                mk.face_down = False
            if src is not None and getattr(src, "zone", "") == "marker":
                g._remove_from_zone(src)
                src.zone = "stage"
                if pos is not None and 0 <= pos <= 4 and p.stage.get(pos) is None:
                    p.stage[pos] = src
                else:
                    fp = g.first_free_stage(p)
                    if fp >= 0:
                        p.stage[fp] = src
                src.markers.append(mk)
            g.log("    [互换回] MarkerNamedSwapSelf 回合末换回")
        return
    if op == "RestStandingChar":
        # スタンドしているキャラを1枚選びレストする（382 BD/W95-025 事件）
        pool = [c for c in p.all_stage_chars() if c.state == "stand"]
        if not pool:
            return
        chosen = _choose_cards(ctx, pool, 1, 1, prompt="选择要横置的站姿己方角色")
        if chosen:
            chosen[0].state = "rest"
        return
    if op == "OpponentCharToDeckBottom":
        # 相手のキャラ1枚を山札の下に置く（440 BD/WE42-036）
        if not ctx.targets:
            return
        ci = ctx.targets[0]
        opp = g.other(p)
        pos = next((x for x in (0, 1, 2, 3, 4) if opp.stage[x] is ci), None)
        if pos is not None:
            opp.stage[pos] = None
        g._remove_from_zone(ci)
        ci.zone = "deck"
        opp.deck.insert(0, ci)
        ctx.targets = []
        return
    if op == "WRAllToDeckShuffle":
        # 控え室のカードすべてを山札に戻し、シャッフル（样式级：全回山札，440 BD/WE42-050）
        for ci in list(p.waiting_room):
            ci.zone = "deck"
            p.deck.append(ci)
        for _enc in list(p.waiting_room):
            _enc._encore_offer = False
        p.waiting_room = []
        g.shuffle(p)
        return
    if op == "MarkerColorSelf":
        # このカードはこのカードの下の表向きのマーカーすべての色を得る
        # （同 GainMarkerColors：颜色并入 extra_colors，IsColor 判定生效）
        if ctx.source is None:
            return
        cols = set(getattr(ctx.source, "extra_colors", None) or [])
        for mk in (ctx.source.markers or []):
            if getattr(mk, "face_down", False):
                continue    # 只算表向き marker
            c = getattr(mk.card, "color", "") or ""
            if c:
                cols.add(c)
        ctx.source.extra_colors = list(cols)
        return
    if op == "SelfToMarkerOfTarget":
        # このカードをそのキャラの下にマーカーとして表向きに置いてよい（556 GBF/S134-004）
        tgt = (ctx.targets[0] if ctx.targets else None) or ctx.extra_target
        if ctx.source is None or tgt is None:
            return
        g._remove_from_zone(ctx.source)
        ctx.source.zone = "marker"
        tgt.markers.append(ctx.source)
        return
    if op == "SelfAsMarkerUnderNameNoMarker":
        # [JP253]「自分のマーカーを持たないカード名に「X」を含むキャラを1枚選び、
        #   このカードをそのキャラの下にマーカーとして**裏向き**に置く」（MAR/SE40-P01 事件效果）。
        #   与费用版 `SelfAsMarkerUnderNameContains` 的区别：候选**排除已有标记的角色**、里向。
        _mname = " ".join(args).strip()
        if ctx.source is None:
            return
        _mpool = [c for c in p.all_stage_chars()
                  if (not _mname or _mname in (c.card.name or ""))
                  and not (getattr(c, "markers", None) or [])]
        if not _mpool:
            g.log("    [标记] 没有「无标记」的符合角色 ⇒ 不放置")
            return
        _mpicked = _choose_cards(ctx, _mpool, 1, 1, prompt="选择放置标记的角色（无标记）")
        if not _mpicked:
            return
        _mhost = _mpicked[0]
        g._remove_from_zone(ctx.source)
        ctx.source.zone = "marker"
        ctx.source.face_down = True
        _mhost.markers.append(ctx.source)
        g.log(f"    [标记] {ctx.source.card.name} 成为 {_mhost.card.name} 的里向标记")
        return
    if op == "LoseAllColors":
        # [JP255]「このカードは色をすべて失い、色を得ない」（CGS/WS01-P29【永】；无色）。
        #   cont 系：`refresh_continuous` 每轮先清 `_no_colors` 再重算 ⇒ 源离场/条件消失自动恢复。
        #   消费点：`effects._eff_color`（IsColor / FacingCharColorIn 已接）。
        if ctx.source is None:
            return
        ctx.source._no_colors = True
        g.log(f"    [颜色] {ctx.source.card.name} 失去所有颜色（无色）")
        return
    if op == "MarkerSelfUnderChosenTrait":
        # [JP254]「自分のマーカーを持たない<cond>のキャラを1枚選び、このカードの下のマーカーを1枚
        #   そのキャラの下にマーカーとして表向きに置き、そのターン中、そのキャラのパワーを＋N」
        #   （CTB/W118-P02【自】攻击阶段始；args = [cond, power]）
        _mcond = args[0] if args else ""
        _mpow = int(args[1]) if len(args) > 1 and str(args[1]).lstrip("+-").isdigit() else 0
        if ctx.source is None:
            return
        _src_markers = list(getattr(ctx.source, "markers", None) or [])
        if not _src_markers:
            g.log("    [标记] 此卡下没有标记 ⇒ 不执行")
            return
        _cand = [c for c in p.all_stage_chars()
                 if c is not ctx.source
                 and (not _mcond or _eval(ctx, _mcond, that=c))
                 and not (getattr(c, "markers", None) or [])]
        if not _cand:
            g.log("    [标记] 没有「无标记」的符合角色 ⇒ 不执行")
            return
        _picked = _choose_cards(ctx, _cand, 1, 1, prompt="选择要接受标记的角色")
        if not _picked:
            return
        _mtgt = _picked[0]
        _mk = _src_markers[0]
        ctx.source.markers.remove(_mk)
        _mk.zone = "marker"
        _mk.face_down = False
        _mtgt.markers.append(_mk)
        g.log(f"    [标记] {_mk.card.name}：{ctx.source.card.name} → {_mtgt.card.name}")
        if _mpow:
            _prev_t = list(ctx.targets)
            ctx.targets = [_mtgt]
            execute(ctx, [Step("GainPower", [str(_mpow)])], depth + 1)
            ctx.targets = _prev_t
        return
    if op == "MarkerFromMemoryThenDrawDiscard":
        # [JP254]「自分の思い出置場の「名」を1枚選び、このカードの下にマーカーとして表向きに置く。
        #   1枚置いたなら、あなたは1枚まで引く。1枚引いたなら、あなたは自分の手札を1枚選び、
        #   控え室に置く」（CTB/W118-P02【起】后半）：**未放置则不抽不弃**（条件链真实求值）。
        _mname = _name_key(" ".join(args).strip())
        if ctx.source is None:
            return
        _pool = [c for c in p.memory
                 if _name_key(getattr(c.card, "name", "") or "") == _mname]
        if not _pool:
            g.log("    [标记] 回忆区没有「%s」⇒ 不放置、不抽牌" % " ".join(args))
            return
        _picked = _choose_cards(ctx, _pool, 1, 1, prompt="选择要作为标记的回忆区卡")
        if not _picked:
            return
        _mk = _picked[0]
        g._remove_from_zone(_mk)
        _mk.zone = "marker"
        _mk.face_down = False
        ctx.source.markers.append(_mk)
        g.log(f"    [标记] {_mk.card.name} → {ctx.source.card.name} 的表向标记")
        execute(ctx, [Step("DrawThenDiscard", ["1", "1"])], depth + 1)
        return
    if op == "MoveTargetsToMarkerUnder":
        # 选中的卡全部放到此卡下作为表向きマーカー（556 GBF/S134-065a）
        if ctx.source is None:
            return
        # [AUD1-2] 前置 `SearchLocationForTargets` 时，口径与 `MoveTargetsToMarkerFaceDown`
        #   一致：候选取 `_search_pool`、人类玩家按 nmin/nmax 弹窗
        #   （「N枚まで選び」必须能让玩家**少选**；旧实现直接吃全部 targets）。
        #   无搜索时逐字保持旧行为（同一算子还有别的调用方）。
        _sp = getattr(ctx, "_search_pool", None)
        if _sp:
            _mn = getattr(ctx, "_search_min", 0) or 0
            _mx = getattr(ctx, "_search_max", None)
            _ctrl = getattr(ctx, "controller", None)
            if bool(getattr(_ctrl, "is_human", False)):
                _sel = _choose_cards(ctx, list(_sp), _mn,
                                     _mx if _mx is not None else len(_sp),
                                     prompt="选择要作为表向き标记放到此卡下方的卡")
            else:
                _sel = list(_sp)[:(_mx if _mx is not None else len(_sp))]
        else:
            _sel = list(ctx.targets)
        for ci in list(_sel):
            g._remove_from_zone(ci)
            ci.zone = "marker"
            ci.face_down = False
            ctx.source.markers.append(ci)
        ctx.targets = []
        return
    if op == "OpponentWRClimaxKeepRestToDeck":
        # 相手は自分の控え室のCXをN枚選び、それ以外の控え室のカードすべてを山札に戻し、シャッフル。
        # 556 GBF/S134-088 是 1 枚版；LB/WE30-P06 是「クライマックスを**2枚**選び」⇒ 保留张数由
        # args[0] 给（缺省 1、下限 1，既有调用方都不传 args ⇒ 行为逐字不变）。
        opp = g.other(p)
        _keepn = 1
        if args:
            try:
                _keepn = max(1, int(args[0]))
            except Exception:
                _keepn = 1
        cxs = [c for c in opp.waiting_room if c.card.is_climax]
        keep = []
        if cxs:
            # 「相手は…N枚選び」的主体是**对手**：不能用 `_choose_cards`（它走 `ctx.controller`
            # ＝效果控制者=我方 ⇒ 我方替对手挑要留的 CX）。与 `OpponentWRCXToDeckShuffle` 统一。
            opp_ctrl = (getattr(g, "controller_p2", None) if opp is g.players[1]
                        else getattr(g, "controller_p1", None))
            _n = min(_keepn, len(cxs))
            if opp_ctrl is not None:
                _picked = opp_ctrl.choose_cards(ctx, list(cxs), _n, _n,
                                                prompt="对方选择保留的CX（留在休息室）")
            else:
                _picked = cxs[:_n]
            keep = list(_picked) if _picked else cxs[:_n]
        for ci in list(opp.waiting_room):
            if ci in keep:
                continue
            g._remove_from_zone(ci)
            ci._encore_offer = False
            ci.zone = "deck"
            opp.deck.append(ci)
        g.shuffle(opp)
        return
    if op == "FacingSoulMinus1":
        # このカードの正面のキャラのソウルを-1（556 GBF/S134-083）：cont 把标记挂到
        # 此卡（每回合刷新保持），battle 结算攻击 soul 时按「正面」关系扣减
        if ctx.source is not None:
            if not any(getattr(e, "op", None) == "GainSpecialEffect"
                       and "FacingSoulMinus1" in (getattr(e, "args", None) or [])
                       for e in getattr(ctx.source, "extra_abilities", None) or []):
                ctx.source.extra_abilities.append(
                    Step("GainSpecialEffect", ["FacingSoulMinus1"]))
        return
    if op == "MarkerNamedToSelfSlot":
        # このカードのマーカーの「名」を1枚選び、このカードがいる枠に置く（506 BD/W125-006）
        if ctx.source is None:
            return
        name = re.sub(r"\s+", "", " ".join(args))
        pool = [mk for mk in (ctx.source.markers or [])
                if name and (re.sub(r"\s+", "", mk.card.name or "") == name)]
        if not pool:
            return
        chosen = _choose_cards(ctx, pool, 1, 1, prompt="选择此卡标记中要放回舞台的卡")
        if not chosen:
            return
        ci = chosen[0]
        if ci in (ctx.source.markers or []):
            ctx.source.markers.remove(ci)
        pos = None
        for x in (0, 1, 2, 3, 4):
            if p.stage[x] is ctx.source:
                pos = x
                break
        if pos is not None:
            ci.zone = "stage"
            p.stage[pos] = ci
        else:
            _move(ctx, ci, "waitingroom")
        return
    if op == "MarkerOrWRNamedToSelfSlot":
        # [JP356] WSR「チェンジ」变体（`OS10/R10-054` 族 7 段）：
        #   「このカードのマーカー**か自分の控え室**の、「名」を1枚選び、このカードがいる枠に置く」
        #   ——候选来源比 `MarkerNamedToSelfSlot` 多一个休息室；放好后把该卡设为 `ctx.targets`
        #   （紧随其后的 `SelfToMarkerOfTarget` 用它作为「そのキャラ」）。
        if ctx.source is None:
            return
        name = re.sub(r"\s+", "", " ".join(args))
        pool = [mk for mk in (ctx.source.markers or [])
                if name and (re.sub(r"\s+", "", mk.card.name or "") == name)]
        pool += [c for c in list(p.waiting_room)
                 if name and (re.sub(r"\s+", "", c.card.name or "") == name)
                 and c not in pool]
        if not pool:
            return
        chosen = _choose_cards(ctx, pool, 1, 1,
                               prompt="选择要放到此卡所在格的卡（标记或休息室）")
        if not chosen:
            return
        ci = chosen[0]
        if ci in (ctx.source.markers or []):
            ctx.source.markers.remove(ci)
        elif ci in p.waiting_room:
            p.waiting_room.remove(ci)
        pos = None
        for x in (0, 1, 2, 3, 4):
            if p.stage[x] is ctx.source:
                pos = x
                break
        if pos is not None:
            ci.zone = "stage"
            p.stage[pos] = ci
            ctx.targets = [ci]
        else:
            _move(ctx, ci, "waitingroom")
        return
    if op == "ChooseHandOrMarkerNamed":
        # [NIK-41] 『自分の、手札かこのカードの下のマーカーの「名」を1枚選び、舞台の好きな枠に置き…』
        #   （NIK/S135-033）：候选 = 手牌同名 ∪ 本卡下同名 marker，选 1 张放入 ctx.targets；
        #   放置与"自身进控室"由模板里的 MoveCard ["Stage","AnySlot"] / SendSelf ["WaitingRoom"] 完成。
        if ctx.source is None:
            return
        _nmz = re.sub(r"\s+", "", " ".join(args))
        if not _nmz:
            return
        _pool = [c for c in p.hand
                 if re.sub(r"\s+", "", c.card.name or "") == _nmz]
        _pool += [mk for mk in (ctx.source.markers or [])
                  if re.sub(r"\s+", "", mk.card.name or "") == _nmz]
        if not _pool:
            return
        _ch = _choose_cards(ctx, _pool, 1, 1,
                            prompt="选择要放置的卡（手牌或此卡下标记）")
        ctx.targets = list(_ch or [])
        return
    if op == "DeckTopToMarkerUnderSelf":
        # 山札の上から1枚を、このカードの下にマーカーとして表向きに置く（506 BD/W125-009）
        if ctx.source is None or not p.deck:
            return
        ci = p.deck.pop()
        ci.zone = "marker"
        ctx.source.markers.append(ci)
        return
    if op == "DeclareSelfName":
        # 『あなたはこのカードのカード名を宣言してよい』（OVL/S62-093）：
        # 宣言名 = 自身卡名（引擎无跨卡名引用机制，记录 declared_name 供后续效果/日志）
        if ctx.source is not None:
            ctx.source.declared_name = ctx.source.card.name
            g.log(f"    [宣言] {ctx.source.card.name} 宣言自身的卡名")
        return
    if op == "EndTurnReturn":
        # ターンの終わりに、そのキャラを控え室に置く（临时登场/换装，BD/W125-091 等）：
        # 调度到 EndOfMyTurn 把目标（或最近放置的卡）送回休息室（原立即送回错误）
        cards = list(ctx.targets or [])
        if not cards:
            lp = getattr(ctx, "last_placed", None)
            if lp is not None:
                cards = [lp]
        if cards:
            ctx.targets = cards
            _schedule_timed_children(ctx, "EndOfMyTurn",
                                     Step("EndTurnReturnSched", [],
                                          children=[Step("MoveCard", ["WaitingRoom"])]))
        ctx.targets = []
        return
    if op == "OpponentHandToMemoryReturnAtEnd":
        # 『あなたは相手の手札を見てカードを1枚まで選び、思い出にし、ターンの終わりに、
        # 相手はそのカードを手札に戻す』（KJ8/S123-078）
        opp = g.other(p)
        pool = list(opp.hand)
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 0, 1,
                               prompt="选择对方手牌 1 张（送入其回忆区，回合结束返回）")
        if not picked:
            return
        for ci in picked:
            _move(ctx, ci, "memory")
            ctx.targets = [ci]
            _schedule_timed_children(ctx, "EndOfMyTurn",
                                     Step("EndTurnReturnSched", [],
                                          children=[Step("MoveCard", ["Hand"])]))
        g.log("    [效果] 对方手牌 1 张送入其回忆区（回合结束返回手牌）")
        return
    if op == "MilledCardToStockIfLevelGte":
        # 山札1枚→控室。そのカードのレベルがN以上なら、そのカードをストック置場に置く（506 BD/W125-057 选项2）
        n = int(args[0]) if args and args[0].isdigit() else 1
        _ensure_deck(p, 1)            # [JP351] 牌库不足先刷新（用户规则）
        if not p.deck:
            return
        ci = p.deck.pop()
        ci.zone = "waitingroom"
        p.waiting_room.append(ci)
        if ci.card.level >= n:
            p.waiting_room.remove(ci)
            ci._encore_offer = False
            ci.zone = "stock"
            p.stock.append(ci)
        return

    if op == "MilledCardToStockIfSameNameAsMyStage":
        # [JP222] 山札1枚→控室。そのカードが**自分の舞台にいるキャラと同じカード名**なら、
        #   そのカードをストック置場に置く（UMA/W106-P01/P01S）。
        #   与 MilledCardToStockIfLevelGte 同构（自己磨、自己判定、自己移动）；
        #   卡名比较去空白 + 计入 aliases（与 ChooseCardFromTargets_SameNameAsStage 一致）。
        if not p.deck:
            g.do_refresh(p)
        if not p.deck:
            return
        ci = p.deck.pop()
        ci.zone = "waitingroom"
        p.waiting_room.append(ci)
        # ⚠ 变量名不能用 `_nm`：effects.py 的 `_nm` 是**模块级函数**（L2155 的 `_nm(m.card.name)`
        #   就在本函数内调用）⇒ 一旦此处赋值 `_nm`，整个函数作用域内它都变局部变量，
        #   L2155 的调用会抛 UnboundLocalError（`_scan_unbound2.py --strict` 抓到的真 bug）。
        _mnm = re.sub(r"\s+", "", ci.card.name or "")
        _stage_names = set()
        for _c in p.all_stage_chars():
            _stage_names.add(re.sub(r"\s+", "", _c.card.name or ""))
            for _a in getattr(_c.card, "aliases", []) or []:
                _stage_names.add(re.sub(r"\s+", "", _a or ""))
        if _mnm and _mnm in _stage_names:
            p.waiting_room.remove(ci)
            ci._encore_offer = False
            ci.zone = "stock"
            p.stock.append(ci)
            g.log(f"    [库存] 磨入的 {ci.card.name} 与己方舞台同名 ⇒ 进库存")
        return
    if op == "SwapSelfWithWR":
        # このカードと控え室のカードを入れ替え（506 BD/W125-010/049/052 等；
        # args 为名（空格归一比较）或 cond（HasTrait/IsColor/NameEquals/Compare/CardType 前缀
        # ——DDD/S118-056 特征版『控え室の《A》か《B》…入れ替えてよい』等））
        arg = " ".join(args).strip()
        if ctx.source is None:
            return
        _is_cond = arg.startswith(("HasTrait ", "IsColor ", "NameEquals ",
                                   "Compare ", "CardType ", "IsClimax"))
        nm = "" if _is_cond else re.sub(r"\s+", "", arg)
        wr_pool = []
        for c in p.waiting_room:
            if not arg:
                ok = True
            elif _is_cond:
                ok = _eval(ctx, arg, that=c)
            else:
                ok = (re.sub(r"\s+", "", c.card.name or "") == nm)
            if ok:
                wr_pool.append(c)
        if not wr_pool:
            return
        wr = _choose_cards(ctx, wr_pool, 1, 1, prompt="选择休息室要交换的卡")
        if not wr:
            return
        ci = wr[0]
        g._remove_from_zone(ci)   # 先移除 WR 列表条目再放台（防双区脏条目；2026-09-10 修复）
        pos = None
        for x in (0, 1, 2, 3, 4):
            if p.stage[x] is ctx.source:
                pos = x
                break
        if pos is None:
            return
        p.stage[pos] = ci
        ci.zone = "stage"
        g._remove_from_zone(ctx.source)
        ctx.source.zone = "waitingroom"
        p.waiting_room.append(ctx.source)
        _queue_swap_retire_events(g, ctx.source)
        ctx.targets = [ci]
        # 入れ替え放台：统一触发（fire_play=True：解析层把效果放台按登场处理，
        # 如 BD/W125-030 双源句的 OnPlayVia 分支；补 OnPlayedFromWR 来源区句）
        _fire_placed_on_stage(ctx, ci, "waitingroom", fire_play=True)
        return
    if op == "SwapSelfWithFrontChar":
        # 自分の前列のキャラを1枚とこのカードを選び、入れ替える（506 BD/W125-039）
        if ctx.source is None:
            return
        pos = None
        for x in (0, 1, 2, 3, 4):
            if p.stage[x] is ctx.source:
                pos = x
                break
        if pos is None:
            return
        pool = [p.stage[x] for x in (0, 1, 2)
                if p.stage[x] is not None and p.stage[x] is not ctx.source]
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 1, 1, prompt="选择要交换位置的前列己方角色")
        if not picked:
            return
        other = picked[0]
        opos = next((x for x in (0, 1, 2, 3, 4) if p.stage[x] is other), None)
        if opos is None:
            return
        p.stage[pos], p.stage[opos] = p.stage[opos], p.stage[pos]
        return
    if op == "HandNamedSwapSelf":
        # 手札の「名」を1枚とこのカードを選び、入れ替える（506 BD/W125-062 选项1）
        name = re.sub(r"\s+", "", " ".join(args))
        if ctx.source is None:
            return
        pool = [c for c in p.hand
                if name and (re.sub(r"\s+", "", c.card.name or "") == name)]
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 1, 1, prompt="选择手牌要交换的卡")
        if not picked:
            return
        ci = picked[0]
        pos = None
        for x in (0, 1, 2, 3, 4):
            if p.stage[x] is ctx.source:
                pos = x
                break
        if pos is None:
            return
        p.hand.remove(ci)
        p.stage[pos] = ci
        ci.zone = "stage"
        _fire_placed_on_stage(ctx, ci, "hand")
        g._remove_from_zone(ctx.source)
        ctx.source.zone = "hand"
        p.hand.append(ctx.source)
        ctx.targets = [ci]
        return
    if op == "BurnSameAsCanceled":
        # 相手に同じダメージを与える（506 BD/W125-030 内層）：攻击伤害逐点独立
        # 翻卡，被取消的就是翻到 CX 的那 1 点 → 重复 1 点伤害
        if not g.game_over():
            g.deal_damage(g.other(p), 1, ctx.source, effect=True, cancel_need=_dmg_cancel_need(ctx))   # [P4d]
        return
    if op == "BackRowDirectAttack":
        # 後列にスタンドしているこのカード…ダイレクトアタック（506 BD/W125-085 内層）：
        # 允许把后列站立的此卡作为攻击者选择，其攻击按直接攻击（无正对角色）结算。
        # 标记打在卡实例上（_backrow_direct_ok，当回合有效——回合清理统一清除），
        # 攻击者选择处（tkui/ai declare_attack）读取该标记把卡加入候选。
        if ctx.source is not None and ctx.source.zone == "stage" \
                and getattr(ctx.source, "state", None) == "stand":
            pos = next((q for q, c in getattr(p, "stage", {}).items()
                        if c is ctx.source), -1)
            if pos in BACK_STAGE:  # 後列（B0/B1）
                ctx.source._backrow_direct_ok = True
                g.log(f"    [效果] {ctx.source.card.name} 可从后列作为攻击者（直接攻击）")
        return
    if op == "SearchHandForTargets":
        # 自分の手札から条件のカードを検索（506 BD/W125-082a；后续 MoveToOpenPosition 等消费）
        mn = int(args[0]) if args and args[0].isdigit() else 0
        mx = int(args[1]) if len(args) > 1 and args[1].isdigit() else 1
        cond = " ".join(args[2:]) if len(args) > 2 else "Any"
        pool = [c for c in p.hand if _eval(ctx, cond, that=c)]
        ctx.targets = pool
        ctx._search_min = mn
        ctx._search_max = mx
        return
    if op == "LevelAnyToWRAndSelfToLevel":
        # レベル置場のカード1枚→控室 + このカード→レベル置場（506 BD/W125-021 选项1）
        if ctx.source is None or not p.level:
            return
        lv = _choose_cards(ctx, list(p.level), 1, 1, prompt="选择等级区要送入休息室的卡")
        if not lv:
            return
        ci = lv[0]
        p.level.remove(ci)
        ci.zone = "waitingroom"
        p.waiting_room.append(ci)
        g._remove_from_zone(ctx.source)
        ctx.source.zone = "level"
        p.level.append(ctx.source)
        return
    if op == "GainTriggerIcon":
        # すべての領域にあるこのカードはトリガーアイコンに<icon>を得る（样式级，556 GBF/S134-091）
        return
    if op == "NoSelfDamageInBattle":
        # 次の相手のターンの終わりまで、このカードのバトル中、相手キャラの【自】
        # 効果によるダメージを受けない（556 GBF/S134-089）：免疫由 deal_damage 按
        # ImmuneToOpponentEffectDamage 标记检查（仅效果伤害、效果持有者在战斗中）。
        # 期限「次の相手ターンの終わりまで」= 跨过本回合剩余 + 对方整回合：挂
        # _immune_ttl=2，battle.py 两处回合清理按 ttl 递减保留该标记。
        if ctx.source is not None and ctx.source.zone == "stage":
            mark = Step("GainSpecialEffect", ["ImmuneToOpponentEffectDamage"])
            if not any(getattr(e, "op", None) == "GainSpecialEffect"
                       and "ImmuneToOpponentEffectDamage" in (getattr(e, "args", None) or [])
                       for e in getattr(ctx.source, "extra_abilities", None) or []):
                ctx.source.extra_abilities.append(mark)
            ctx.source._immune_ttl = 2
            g.log(f"    [效果] {ctx.source.card.name}：下个对方回合结束前免疫对方角色【自】效果伤害")
        return
    if op == "RevealDeckTop":
        # 山札上N枚公開（入 ctx.peeked 供 KeepRevealedToTop / RevealedCXCount 等）
        n = _num(ctx, args[0]) if args else 1
        top = _deck_top_cards(p, n)
        if top:
            ctx.last_revealed = top[-1]
            ctx.last_revealed_has_climax = any(c.is_climax for c in top)
            ctx.peeked = list(top)   # 内→顶；RevealedCXCount 依 peeked 统计
            _reveal_cards_ui(ctx, "公开牌库顶 %d 张" % len(top), list(reversed(top)))
        return
    if op == "RevealDeckTop1":
        if p.deck:
            top = _deck_top_cards(p, 1)[-1]
            ctx.last_revealed = top
            ctx.last_revealed_has_climax = top.is_climax
            g.log(f"    [公开] {top.card.name}")
        return
    if op == "OpponentRevealDeckTop1":
        # 「**相手は自分の**山札の上から1枚を公開する」：公开的是**对手自己**的卡组顶
        #（对使用者而言是读牌）。不能用 `RevealDeckTop1`（那个取 `p.deck` = 我方卡组顶）。
        # 只公开、不移动卡；写进 ctx.last_revealed 供 `RevealedNameContains` 等后续判定。
        opp = g.other(p)
        if opp.deck:
            top = _deck_top_cards(opp, 1)[-1]
            ctx.last_revealed = top
            ctx.opp_revealed = top   # [JP249] 对手公开的卡（与 my_revealed 配对比较用）
            ctx.last_revealed_has_climax = top.is_climax
            g.log(f"    [公开] {opp.name} 的卡组顶：{top.card.name}")
        return
    if op == "RevealDeckTop1Optional":
        if p.deck:
            top = _deck_top_cards(p, 1)[-1]
            ctx.last_revealed = top
            ctx.last_revealed_has_climax = top.is_climax
            g.log(f"    [公开] {top.card.name}")
        return
    if op == "RevealedCardToStock":
        if getattr(ctx, "last_revealed", None) is not None:
            ci = ctx.last_revealed
            if ci in p.deck:
                p.deck.remove(ci)
                _move(ctx, ci, "stock")
        return
    if op == "RevealedCardToWR":
        if getattr(ctx, "last_revealed", None) is not None:
            ci = ctx.last_revealed
            if ci in p.deck:
                p.deck.remove(ci)
                _move(ctx, ci, "waitingroom")
        return
    if op == "RevealedCardToMarkerFaceDown":
        if ctx.source is not None and getattr(ctx, "last_revealed", None) is not None:
            ci = ctx.last_revealed
            if ci in p.deck:
                p.deck.remove(ci)
                ci.zone = "marker"
                ci.face_down = True
                ctx.source.markers.append(ci)
        return
    if op == "MoveTargetsToMarkerFaceDown":
        # [NIK-95] 把卡作为里向标记（face_down）放到源卡下。
        #   旧模板写 `MoveCard ["MarkerFaceDown"]`——MarkerFaceDown 不是 zone，
        #   `_move()` 会落到"未知移动目标区域"分支把卡丢进等待室（实机日志有警告）。
        # [NIK-100] 必须**让玩家选**：`SearchLocationForTargets` 只是把**全部**匹配塞进
        #   `ctx.targets`（它本身不询问），原实现直接消费 targets ⇒ 实机日志只有
        #   「→ 已执行」而玩家没有选择放置的卡（DCT/S86-076 出场）。口径与 `MoveCard`
        #   一致：候选取 `_search_pool`，人类弹窗（nmin/nmax 来自搜索参数）。
        if ctx.source is None:
            return
        _pool = list(getattr(ctx, "_search_pool", None) or ctx.targets or [])
        _ctrl = getattr(ctx, "controller", None)
        _mx = getattr(ctx, "_search_max", None)
        _mn = getattr(ctx, "_search_min", 0) or 0
        if _pool and bool(getattr(_ctrl, "is_human", False)):
            _sel = _choose_cards(ctx, _pool, _mn,
                                 _mx if _mx is not None else len(_pool),
                                 prompt="选择要作为里向标记放到此卡下方的卡")
        else:
            _sel = _pool[:(_mx if _mx is not None else len(_pool))]
        for ci in list(_sel):
            try:
                g._remove_from_zone(ci)
            except Exception:
                pass
            ci.zone = "marker"
            ci.face_down = True
            ctx.source.markers.append(ci)
        ctx.targets = []
        return
    if op == "RestTarget":
        # 目標角色レスト
        # [R342] `ctx.targets` 为空时退回事件主体（`extra_target`）—— 同 `RestPlayInSameSlot`
        #   的 JP249 口径：事件型触发（如 `OnOtherBattleReversed`）里「そのキャラ」就是被
        #   事件带去的那张卡（`RZ/S55-078`）。targets 非空时行为逐字不变。
        if not ctx.targets and getattr(ctx, "extra_target", None) is not None:
            ctx.targets = [ctx.extra_target]
        for ci in list(ctx.targets):
            if ci.zone == "stage":
                ci.state = "rest"
        ctx.targets = []
        return
    if op == "StandTarget":
        for ci in list(ctx.targets):
            if ci.zone == "stage":
                ci.state = "stand"
        ctx.targets = []
        return
    if op == "RestPlayInSameSlot":
        # 检索/控室卡放到其原枠【レスト】（复活原位：目标退场时记于 retired_from /
        # _last_stage_pos；原枠被占/未知则任意空位兜底）
        # [JP249] 事件主体优先取 targets；事件型 trigger 时 targets 可能为空，
        #   退回到 extra_target（「そのキャラ」＝被事件带去的那张离场卡）。
        _rps = ctx.targets[0] if ctx.targets else getattr(ctx, "extra_target", None)
        if _rps is not None:
            ci = _rps
            pos = getattr(ci, "retired_from", None)
            if pos is None or not (0 <= pos <= 4) or p.stage.get(pos) is not None:
                pos = getattr(ci, "_last_stage_pos", None)
            if pos is not None and 0 <= pos <= 4 and p.stage.get(pos) is None:
                prev_zone = ci.zone
                g._remove_from_zone(ci)
                ci.zone = "stage"
                p.stage[pos] = ci
                if prev_zone != "stage":
                    _fire_placed_on_stage(ctx, ci, prev_zone)
            else:
                _move(ctx, ci, "stage")
            ci.state = "rest"
        ctx.targets = []
        return
    if op == "ReplaceAttackDamageWithRepeat":
        # 批 AUD-6a：そのアタック中、このカードが相手にアタックのダメージを与える時、
        #   かわりに相手に1ダメージをX回与える（X＝このカードのソウル；×7 张卡）。
        #   原先裸 return ⇒ 标记无人消费 ⇒ 仍按整块 soul 伤害结算。
        #   ⇒ 挂常驻标记，由 battle 伤害结算处消费（与 CantSideAttack 同款，带去重）。
        if ctx.source is not None:
            if not any(getattr(e, "op", None) == "GainSpecialEffect"
                       and "ReplaceAttackDamageWithRepeat" in (getattr(e, "args", None) or [])
                       for e in getattr(ctx.source, "extra_abilities", None) or []):
                ctx.source.extra_abilities.append(
                    Step("GainSpecialEffect", ["ReplaceAttackDamageWithRepeat"]))
        return
    if op == "ReturnMemoryCharAtEncore":
        # アンコール時、思い出の卡回到场上
        for ci in list(p.memory):
            g._remove_from_zone(ci)
            ci.zone = "stage"
            for pos in (0, 1, 2):
                if p.stage.get(pos) is None:
                    p.stage[pos] = ci
                    _fire_placed_on_stage(ctx, ci, "memory")
                    break
        return
    if op == "ReturnMemoryToStockAtOpponentEnd":
        for ci in list(p.memory):
            g._remove_from_zone(ci)
            ci.zone = "stock"
            p.stock.append(ci)
        return
    if op == "SendSelfAtMyEncore":
        # 批 AUD-5：このカードをレストし、次のあなたのアンコールステップの始めに、
        #   このカードを思い出にする（args[0]=目标区域，默认 Memory；×6 张卡）。
        #   原先裸 return ⇒ 该「下次己方再演阶段开始」的时点效果永不执行。
        #   ⇒ 注册到 StartMyEncorePhase（battle._encore_phase 会 _fire_scheduled）。
        zone = args[0] if args else "Memory"
        _schedule_timed_children(ctx, "StartMyEncorePhase",
                                 Step("SchedSendSelf", [],
                                      children=[Step("SendSelf", [zone])]))
        return
    if op == "SendSelfAtOpponentEncore":
        # 批 AUD-5：このカードをスタンドし、相手のアンコールステップの始めに、
        #   このカードを控え室に置く（args[0]=目标区域，默认 WaitingRoom；×2 张卡）。
        #   ⇒ 注册到 StartOpponentEncorePhase；battle._encore_phase 对该时点同样
        #   _fire_scheduled（本批补上，原先只有 trigger_auto）。
        zone = args[0] if args else "WaitingRoom"
        #   注册 key 必须用**对手**的 id：该时点语义是「对手的再演阶段开始」，
        #   battle._encore_phase 以 opp 为主体 _fire_scheduled；
        #   _schedule_timed_children 固定用 ctx.player，故此处内联注册。
        _op_owner = ctx.game.other(ctx.player)
        ctx.game.custom_events.setdefault(
            (id(_op_owner), "StartOpponentEncorePhase"), []).append(
                ([], [Step("SendSelf", [zone])], ctx))
        return
    if op == "SideAttackNoSoulLoss":
        # 批 AUD-3：このカードはサイドアタックしてもソウルが減少しない（×28 张卡）。
        #   原先此处是裸 return ⇒ 标记无人消费 ⇒ 侧击照样按对方等级减魂。
        #   改为挂常驻 GainSpecialEffect，由 battle._attack_subphase 的侧击减魂处消费
        #   （与 CantSideAttack / CantPlayEventBackupInBattle 同款写法，带去重）。
        if ctx.source is not None:
            if not any(getattr(e, "op", None) == "GainSpecialEffect"
                       and "SideAttackNoSoulLoss" in (getattr(e, "args", None) or [])
                       for e in getattr(ctx.source, "extra_abilities", None) or []):
                ctx.source.extra_abilities.append(
                    Step("GainSpecialEffect", ["SideAttackNoSoulLoss"]))
        return
    if op == "StandSwap":
        # 「Aを1枚とこのカードを選び、それぞれをスタンドして入れ替える」：
        # args=选择条件（NameEquals/HasTrait/空=任意己方角色）；
        # 特殊参数 FacingAndOtherOpponentFront = 对方自身两张前列卡交换（477 W115-012）
        cond = " ".join(args)
        if cond == "FacingAndOtherOpponentFront":
            # 对方的正面卡（相对 source）与其他前列卡各 1 张交换
            opp = g.other(p)
            if ctx.source is None:
                return
            face_pos = next((pos for pos in (0, 1, 2) if p.stage.get(pos) is ctx.source), None)
            if face_pos is None:
                return
            opp_front = [pos for pos in (0, 1, 2) if opp.stage.get(pos) is not None]
            if len(opp_front) < 2:
                return
            a_pool = [opp.stage[face_pos]] if face_pos in opp_front else []
            if not a_pool:
                return
            b_pool = [opp.stage[pos] for pos in opp_front if pos != face_pos]
            a = a_pool[0]
            b = _choose_cards(ctx, b_pool, 1, 1, prompt="选择要交换的另一张对方前列角色") if b_pool else []
            if not b:
                return
            b = b[0]
            pa = next((pos for pos, ci in opp.stage.items() if ci is a), None)
            pb = next((pos for pos, ci in opp.stage.items() if ci is b), None)
            if pa is None or pb is None:
                return
            opp.stage[pa], opp.stage[pb] = opp.stage[pb], opp.stage[pa]
            for c2 in (a, b):
                c2.state = "stand"
            g.log(f"    [入れ替え] 对方 {a.card.name} <-> {b.card.name}（スタンド）")
            return
        if ctx.source is None:
            return
        pool = [c for c in p.all_stage_chars()
                if c is not ctx.source and (not cond or _eval(ctx, cond, that=c))]
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 1, 1, prompt="选择要交换并站立的己方角色")
        if not picked:
            return
        other = picked[0]
        a_slot = next((pos for pos, ci in p.stage.items() if ci is ctx.source), None)
        b_slot = next((pos for pos, ci in p.stage.items() if ci is other), None)
        if a_slot is None or b_slot is None:
            return
        p.stage[a_slot], p.stage[b_slot] = p.stage[b_slot], p.stage[a_slot]
        ctx.source.state = "stand"
        other.state = "stand"
        g.log(f"    [入れ替え] {other.card.name} <-> {ctx.source.card.name}（スタンド）")
        return
    if op == "SwapBackAtEncore":
        # 批 AUD-5：**无需动作（no-op by design）**。
        #   卡文「…入れ替え、アンコールステップの始めに、それらのキャラを入れ替える」由
        #   姊妹 op `SwapWithMemory` 完整实现：它在换位当下就注册了 StartMyEncorePhase 的
        #   `DoPendingSwapBack`（并保存 p._pending_swap_back）。
        #   若此处再注册一次，会重复触发同一次换回（取用后 _pending_swap_back 置 None，
        #   第二次虽为无害空转，但语义上属重复），故保持 no-op 并在此说明。
        return
    if op == "SwapCharWithSelf":
        # 自分のキャラを1枚とこのカードを選び、入れ替える（アラーム 换位 BD/W95-051
        # 等）：此卡（时钟顶）与己方场上一角色互换——角色→时钟区（顶）、此卡→该格
        # 站立登场。可选（入れ替えてよい）：ctx.targets 有目标（模板守卫版）则用之，
        # 否则内部 0..1 选卡，取消=不执行。
        if ctx.source is None:
            return
        tgt = ctx.targets[0] if ctx.targets else None
        ctx.targets = []
        if tgt is None:
            pool = [ci for pos, ci in p.stage.items()
                    if ci is not None and ci is not ctx.source]
            if not pool:
                return
            picked = _choose_cards(ctx, pool, 0, 1,
                                   prompt="选择要与此卡交换的己方场上角色（可不选=放弃）") if pool else []
            if not picked:
                return
            tgt = picked[0]
        pos = next((pp for pp, cc in p.stage.items() if cc is tgt), -1)
        if pos < 0:
            return
        if ctx.source in p.clock:
            p.clock.remove(ctx.source)
        g._remove_from_zone(ctx.source)
        g._remove_from_zone(tgt)
        tgt.zone = "clock"
        p.clock.append(tgt)          # 角色→时钟区顶
        p.stage[pos] = ctx.source    # 此卡→该格
        ctx.source.zone = "stage"
        ctx.source.state = "stand"
        g.log(f"    [入れ替え] {ctx.source.card.name}(时钟顶) <-> {tgt.card.name}(舞台{pos})")
        try:
            _fire_placed_on_stage(ctx, ctx.source, "clock", fire_play=True)
        except Exception:
            pass
        return
    if op == "SwapHandWithLevelZone":
        # 手札のカード1枚とレベル置場の<cond>キャラ1枚を選び入れ替えてよい
        # （BRD/W139-094 等：「してよい」整体可选——玩家取消=不执行；AI 默认换第一张）
        cond = " ".join(args)
        lv_pool = [c for c in (p.level or []) if not cond or _eval(ctx, cond, that=c)]
        if not lv_pool or not p.hand:
            return
        ctrl = ctx.controller
        if ctrl is not None and getattr(ctrl, "is_human", False):
            picked_lv = _choose_cards(ctx, lv_pool, 0, 1, prompt="选择要换入手中的等级区卡（可不选=放弃）")
            if not picked_lv:
                return
            lv_ci = picked_lv[0]
            picked_h = _choose_cards(ctx, list(p.hand), 1, 1, prompt="选择要放入等级区的手牌卡")
            if not picked_h:
                return
            hand_ci = picked_h[0]
        else:
            lv_ci = lv_pool[0]
            hand_ci = p.hand[0]
        g._remove_from_zone(lv_ci)
        lv_ci.zone = "hand"
        p.hand.append(lv_ci)
        g._remove_from_zone(hand_ci)
        hand_ci.zone = "level"
        p.level.append(hand_ci)
        g.log(f"    [交换] {lv_ci.card.name}（等级→手牌）↔ {hand_ci.card.name}（手牌→等级）")
        return
    if op == "LinkClimaxNamesAsWR":
        # CX置場の『【リンク】X』を持つCXのカード名は控え室の同リンクCXと同じ名としても
        # 扱う（PJS/S125-096 星乃一歌）：把控室同 link 组 CX 名写入 CX置場各 CX 实例
        # _link_as_names（cont 周期重算，条件消失自动失效；ClimaxInZone/NameEquals 名
        # 判定合并）
        grp = " ".join(args).strip()
        if not grp:
            return
        for c in list(getattr(p, "climax_area", None) or []):
            txt = getattr(c.card, "text", "") or ""
            if "リンク" not in txt or grp not in txt:
                continue
            names = []
            for wr in getattr(p, "waiting_room", None) or []:
                if not getattr(wr.card, "is_climax", False):
                    continue
                wt = getattr(wr.card, "text", "") or ""
                if ("リンク" in wt and grp in wt) and _nm(wr.card.name) != _nm(c).card.name \
                        and wr.card.name not in names:
                    names.append(wr.card.name)
            c._link_as_names = names
        return
    if op == "LoseSelfNames":
        # [JP372] 「このカードはカード名の「X」を**すべて失い**」——原卡名不再参与
        #   `NameEquals`／`NameContains` 匹配（`aliases`／`extra_names`／`_link_as_names` 仍可命中）。
        #   cont 周期重算 ⇒ 条件消失自动失效（`refresh_continuous` 同批清空 `_lost_names`）。
        if ctx.source is not None:
            ctx.source._lost_names = [str(a) for a in args if a]
        return
    if op == "TreatSelfAsName":
        # [JP372] 「このカードのカード名は「Y」として扱う」——复用 `_link_as_names`
        #   （`NameEquals` 已检查该字段；cont 周期重算 ⇒ 条件消失自动失效）。
        if ctx.source is not None:
            ctx.source._link_as_names = [str(a) for a in args if a]
        return
    if op == "SwapWithMemory":
        # 思い出置場の「名」1枚とこのカードを選び、入れ替え、アンコールステップの
        # 始めにそれらを入れ替える（DCT/S86-011/084/088 等）：此卡↔回忆区同名卡即时
        # 互换，再演阶段开始由 DoPendingSwapBack 换回（此卡回原枠、名卡回回忆）
        # 标志参数（可叠加）："keep"＝只换、**不**登记再演阶段换回（KMS/W133-034 チェンジ、
        # W133-041「入れ替えてよい」、W133-040 第2段）；"rest"＝上舞台的卡置为レスト
        # （KMS/W133-040 第2段「入れ替えて舞台に置かれたキャラをレストする」）
        _flags = {str(a) for a in args[1:]}
        _keep = "keep" in _flags
        _rest = "rest" in _flags
        name = " ".join(a for a in args if str(a) not in ("keep", "rest"))
        if ctx.source is None:
            return
        src = ctx.source
        nm = _name_key(name)
        pool = [c for c in (p.memory or [])
                if _name_key(c.card.name) == nm]
        if not pool:
            return
        ctrl = ctx.controller
        if ctrl is not None and getattr(ctrl, "is_human", False):
            picked = _choose_cards(ctx, pool, 0, 1, prompt="选择要换入场上的回忆区卡（可不选）")
            if not picked:
                return
            mem_ci = picked[0]
        else:
            mem_ci = pool[0]
        pos = next((pp for pp, c in (p.stage or {}).items() if c is src), None)
        # 此卡 → 思い出；名卡 → 此卡原枠
        g._remove_from_zone(src)
        src.zone = "memory"
        p.memory.append(src)
        g._remove_from_zone(mem_ci)
        mem_ci.zone = "stage"
        if pos is not None and 0 <= pos <= 4 and p.stage.get(pos) is None:
            p.stage[pos] = mem_ci
        else:
            fp = g.first_free_stage(p)
            if fp >= 0:
                p.stage[fp] = mem_ci
        # [NIK-103] 区域更换后**刷新区状态**：换入舞台的卡以竖直登场（手工放置不像
        #   move_to 会置 stand，否则会沿用离场时的横置 —— 用户口径 2026-09-24）。
        #   卡文「入れ替えて舞台に置かれたキャラをレストする」由 _rest 覆盖。
        mem_ci.state = "rest" if _rest else "stand"
        # [NIK-107] 换入舞台后重算常驻：高潮区的「あなたのキャラすべてにソウル＋N」等
        #   cont（GiveAll）只覆盖**重算那一刻在场**的卡 ⇒ 不刷新则换入的卡拿不到加魂
        #   （用户报告：交替上来的卡没吃到高潮卡的加魂）。
        try:
            from .abilities import refresh_continuous as _rc_swap
            _rc_swap(p)
        except Exception:
            pass
        _fire_placed_on_stage(ctx, mem_ci, "memory")
        g.log(f"    [交换] {src.card.name}→思い出，{mem_ci.card.name}→舞台")
        # [NIK-102] 「あなたの舞台のキャラが思い出置場のキャラと入れ替わった時」：
        #   该事件名只在 jp_effect 里定义过，**全项目原本没有任何广播点**
        #   ⇒ DCT/S86-076『入れ替え时此卡下方标记1张→费用区』永不触发。
        try:
            from .abilities import trigger_auto as _ta_swap
            _ta_swap(g, p, "OnSwapStageWithMemory", source=None, controller=ctrl)
        except Exception:
            pass
        if _keep:
            return
        # 记录换回：再演阶段开始执行 DoPendingSwapBack
        # [NIK-106] **多组并存**：同一玩家可同时有多组入れ替え（实机同时 3 组）——
        #   原实现用单槽位 `_pending_swap_back` ⇒ 后登记的覆盖先登记的
        #   ⇒ 再演阶段只换回最后一组（用户报告）。
        _pend = getattr(p, "_pending_swap_backs", None)
        if _pend is None:
            _pend = []
            p._pending_swap_backs = _pend
        _pend.append((mem_ci, src, pos))
        _schedule_timed_children(ctx, "StartMyEncorePhase",
                                 Step("SwapBackSched", [],
                                      children=[Step("DoPendingSwapBack", [])]))
        return
    if op == "DoPendingSwapBack":
        # SwapWithMemory 的定时换回（StartMyEncorePhase）：名卡→思い出、此卡→原枠
        # [NIK-106] 支持**多组**换回（列表），并兼容旧的单槽位字段。
        _items = list(getattr(p, "_pending_swap_backs", None) or [])
        _legacy = getattr(p, "_pending_swap_back", None)
        if _legacy:
            _items.append(_legacy)
        p._pending_swap_back = None
        p._pending_swap_backs = []
        for (mem_ci, src, pos) in _items:
            if mem_ci is not None and getattr(mem_ci, "zone", "") == "stage":
                g._remove_from_zone(mem_ci)
                mem_ci.zone = "memory"
                p.memory.append(mem_ci)
            if src is not None and getattr(src, "zone", "") == "memory":
                g._remove_from_zone(src)
                src.zone = "stage"
                if pos is not None and 0 <= pos <= 4 and p.stage.get(pos) is None:
                    p.stage[pos] = src
                else:
                    fp = g.first_free_stage(p)
                    if fp >= 0:
                        p.stage[fp] = src
                # [NIK-103] 换上舞台同样刷新区状态（以竖直登场，不沿用回忆区里的横置）
                src.state = "stand"
            g.log("    [交换回] SwapWithMemory 换回")
            # [NIK-102] 换回同样是「入れ替わった」⇒ 与 SwapWithMemory 同口径广播
            try:
                from .abilities import trigger_auto as _ta_swap
                _ta_swap(g, p, "OnSwapStageWithMemory", source=None, controller=ctx.controller)
            except Exception:
                pass
        # [NIK-107] 换回后同样重算常驻（口径与 SwapWithMemory 一致）
        try:
            from .abilities import refresh_continuous as _rc_swap
            _rc_swap(p)
        except Exception:
            pass
        return
    if op == "TargetOpponentWaitingRoom":
        # 目标=对方休息室（设 targets）
        ctx.targets = [c for c in g.other(p).waiting_room]
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "TopCardToClock":
        _ensure_deck(p, 1)          # [JP352] 牌库不足先刷新（用户规则）
        if p.deck:
            ci = list.pop(p.deck)      # 绕过归零 hook：时钟进卡后仲裁 升级×刷新 顺序
            _move(ctx, ci, "clock")
            g._arbitrate_clock_level_refresh(p)
        return
    if op == "WRAllToDeck":
        # 控え室全部→山札 + 洗牌
        for ci in list(p.waiting_room):
            p.waiting_room.remove(ci)
            ci._encore_offer = False
            ci.zone = "deck"
            p.deck.append(ci)
        g.shuffle(p)
        return

# ---- 早期单卡 MoveCard 死代码已删（活路径见上方 MoveCard/MoveCards 批量版；2026-09-10） ----
    if op == "MoveToDeckTopOrWR":
        # 目标（如时钟区角色）→ 山札顶或休息室（玩家选择去向）
        if not ctx.targets:
            return
        ci = ctx.targets[0]
        to_top = True
        if getattr(ctx.controller, "is_human", False) and getattr(ctx.controller, "choose_option", None):
            try:
                ch = ctx.controller.choose_option(ctx, f"将 {ci.card.name} 放到：", ["山札顶", "休息室"])
                to_top = (ch != 1)
            except Exception:
                pass
        if to_top:
            g._remove_from_zone(ci)
            ci.zone = "deck"
            p.deck.append(ci)
            g.log(f"    [移动] {ci.card.name}: -> 山札顶")
        else:
            g.move_to(ci, "waitingroom")
        ctx.targets = []
        return
    if op == "ChooseCharacterFromTargets_Optional":
        # 从目标中选1张（可不选）
        if ctx.targets:
            picked = _choose_cards(ctx, ctx.targets, 0, 1,
                                   prompt="选择1张卡（可不选）")
            ctx.targets = picked
            if picked:
                ctx.last_chosen_level = picked[0].level
        return

    # ---------------- 552/553 東方 补充 op ----------------
    if op == "RevealTop":
        # 自分の山札の上から1枚を公開する（公开后返回/记录）
        if not p.deck:
            g.do_refresh(p)
        if not p.deck:
            return
        top = _deck_top_cards(p, 1)[-1]
        ctx.last_revealed = top
        ctx.last_revealed_has_climax = top.is_climax
        return
    if op == "RevealTargets":
        # 公开已选目标（RevealUpTo 后的目标）
        for ci in list(ctx.targets):
            try:
                g.log(f"    [公开] {ci.card.name}")
            except Exception:
                pass
        return
    if op == "Option":
        # 多选一选项容器（子步骤由 MultipleChoiceQuestion 驱动）
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "IfCondition":
        # 条件容器（无实际执行，条件由外层 If 处理）
        return
    if op == "EndOfTurnBackToMarker":
        # ターンの終わりに、そのキャラをこのカードの下にマーカーとして表向きに置いてよい
        if ctx.source is not None and ctx.targets:
            for ci in list(ctx.targets):
                if ci.zone == "stage":
                    g._remove_from_zone(ci)
                    ci.zone = "marker"
                    ci.face_down = False
                    ctx.source.markers.append(ci)
        return
    if op == "GainAbilitySelf":
        # このカードに能力を付与（条件成立时「そのターン中、このカードは次の
        # 能力を得る『…』」）：把『…』内嵌套能力重新解析后挂到 source 的
        # extra_abilities（回合结束统一清空=「そのターン中」近似）
        ab_text = " ".join(args[1:]) if len(args) > 1 else " ".join(args)
        if not ab_text or ctx.source is None:
            return
        from .jp_effect import _parse_gain_ability
        try:
            steps = _parse_gain_ability(ab_text)
        except Exception:
            steps = None
        if steps:
            try:
                execute(ctx, steps, depth + 1)
            except Exception:
                pass
        return
    if op == "MarkerToStage":
        # このカードのマーカーを1枚選び、舞台の好きな枠に置く
        if ctx.source is None:
            return
        if ctx.source.markers:
            picked = _choose_cards(ctx, list(ctx.source.markers), 0, 1,
                                   prompt="选择要放到舞台的标记卡（可不选）")
            for ci in picked:
                if ci in ctx.source.markers:
                    ctx.source.markers.remove(ci)
                g._remove_from_zone(ci)
                g._place_on_stage(p, ci)
        return
    if op == "OpponentWRCXToDeckShuffle":
        # 卡文（32 张全一致）：相手は自分の控え室のCXを1枚選び、**そのカード以外の控え室の
        # カードすべて**を、山札に戻し、その山札をシャッフルする。
        # ① 「1枚選び」的主体是**相手** ⇒ 由对手选 1 张 CX **留在休息室**；
        # ② 回山札的是「那张卡以外」的休息室**全部**卡牌（角色/事件也要回去，不只是 CX）。
        # 旧实现把「全部 CX」塞回卡组：既没让对手留 1 张，也漏掉了休息室里的角色/事件 ——
        # 而「把对手整片休息室洗回卡组」正是这张卡的作用所在。
        opp = g.other(p)
        opp_wr = opp.waiting_room
        cx = [c for c in opp_wr if c.is_climax]
        keep = None
        if cx:
            opp_ctrl = (getattr(g, "controller_p2", None) if opp is g.players[1]
                        else getattr(g, "controller_p1", None))
            if opp_ctrl is not None:
                picked = opp_ctrl.choose_cards(ctx, list(cx), 1, 1,
                                               prompt="选择留在休息室的 CX")
            else:
                picked = cx[:1]
            keep = picked[0] if picked else cx[0]
        # 休息室里**没有 CX**（或对手没选出）⇒ 排除项为空：全部卡回卡组、照样洗牌。
        # 同族 `OpponentWRToDeckKeepClimax` 就是这个写法（`keep = None` ⇒ 全洗）。
        moved = [c for c in list(opp_wr) if c is not keep]
        for c in moved:
            g._remove_from_zone(c)
            opp.deck.append(c)
            c.zone = "deck"
        opp.deck = g.shuffle_deck(opp.deck)
        g.log("[效果] 对方休息室除 1 张 CX 外的 %d 张卡返回卡组并洗牌" % len(moved))
        return

    # ---------------- 补全缺失 op（各系列模板生成） ----------------
    if op == "DamageOpponent":
        n = _num(ctx, args[0]) if args else 1
        g.deal_damage(g.other(p), n, ctx.source, effect=True, cancel_need=_dmg_cancel_need(ctx))   # [P4d]
        return
    if op == "DamageOpponentSame":
        g.deal_damage(g.other(p), 1, ctx.source, effect=True, cancel_need=_dmg_cancel_need(ctx))   # [P4d]
        return
    if op == "DamageSelf":
        n = _num(ctx, args[0]) if args else 1
        g.deal_damage(p, n, ctx.source, effect=True, cancel_need=_dmg_cancel_need(ctx))   # [P4d]
        return
    if op == "OpponentShuffleDeck":
        # 相手はその山札をシャッフルする（g.shuffle 期待 player，勿传 deck list——旧代码
        # 传 list 必 AttributeError，076 効果1 实测暴露）
        try:
            g.shuffle(g.other(p))
        except Exception:
            pass
        return
    if op == "OpponentWRToDeck":
        # 相手の控え室のカードをN枚まで選び、山札に戻し、相手はその山札をシャッフルする
        # （玩家从对方休息室选至多 N 张回其卡组并洗牌；AI/默认取前 N 张）
        opp = g.other(p)
        n = _num(ctx, args[0]) if args else 99
        pool = list(opp.waiting_room)
        if not pool:
            return
        ctrl = ctx.controller
        if ctrl is not None and getattr(ctrl, "is_human", False):
            chosen = _choose_cards(ctx, pool, 0, n,
                                   prompt="选择对方休息室要返回其卡组的卡（至多 %d 张，可 0 张）" % n)
        else:
            chosen = pool[:n]
        moved = 0
        for ci in chosen:
            if ci in opp.waiting_room:
                opp.waiting_room.remove(ci)
                ci._encore_offer = False
                ci.zone = "deck"
                opp.deck.append(ci)
                moved += 1
        if moved:
            g.shuffle(opp)
        g.log(f"[效果] 对方休息室 {moved} 张卡返回卡组并洗牌")
        return
    if op == "OpponentDeckTopToWR":
        # 相手の山札上N枚→控え室
        n = _num(ctx, args[0]) if args else 1
        opp = g.other(p)
        for _ in range(n):
            if not opp.deck:
                g.do_refresh(opp)
                if not opp.deck:
                    break
            ci = opp.deck.pop()
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
            # [NIK-69] 逐张卡名（含跨刷新）
            g.log(f"    [展示] {p.name} 翻出对手牌库顶：{ci.card.name}")
        return
    if op == "OpponentDeckBottomToWR":
        # 相手の山札下N枚→控え室
        n = _num(ctx, args[0]) if args else 1
        opp = g.other(p)
        moved = []
        for _ in range(n):
            if not opp.deck:
                g.do_refresh(opp)
                if not opp.deck:
                    break
            ci = opp.deck.pop(0)
            ci.zone = "waitingroom"
            opp.waiting_room.append(ci)
            moved.append(ci)
        # 批 MC-1：磨到的卡必须记入 ctx.milled_cards —— 否则「Ｘはそれらのカードの
        # クライマックスの枚数に等しい」（MilledCountClimax）恒为 0，伤害永不发生
        #（CSM/S96-029 第 3 效果）。同义的 OpponentDeckBottomToWaitingRoom 本就有此行。
        ctx.milled_cards.extend(moved)
        if moved:
            ctx.targets = moved   # 供 IfTarget（そのカードのレベルが…等）引用
            # [NIK-64] 磨对手牌库底此前完全没有日志（CSM/S96-029 的推牌）
            g.log(f"    [翻底] {p.name} 将对手牌库底 {len(moved)} 张送入等待室")
            for ci in moved:
                g.log(f"    [展示] {p.name} 翻出对手牌库底：{ci.card.name}")
        # 用户规格（2026-09-26）：磨底已经发生 ⇒ 通知 AI：「之后未执行的 097 一律推掉」，
        # 并解除「看到潮停下」的推迟状态。
        for _c in (getattr(g, "controller_p1", None), getattr(g, "controller_p2", None)):
            if _c is not None and hasattr(_c, "decide_bottom_to_wr"):
                try:
                    _c._peek_after_mill = True
                    _c._peek_pending_hold = False
                except Exception:
                    pass
        return
    if op == "DeckTopToWR":
        # 自分の山札上N枚→控え室
        n = _num(ctx, args[0]) if args else 1
        for _ in range(n):
            if not p.deck:
                g.do_refresh(p)
                if not p.deck:
                    break
            ci = p.deck.pop()
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            # [NIK-69] 逐张卡名（含跨刷新）
            g.log(f"    [展示] {p.name} 磨牌进休息室：{ci.card.name}")
            # 记录磨入：MilledSoulTriggerCount / MilledTriggerIconTotal 等 X 变量靠它取值
            # （2026-09-13 批 KMS-6 修复：此前不记录 ⇒ KMS/W133-087 与既有春風ブランコ的 X 恒为 0）
            ctx.milled_cards.append(ci)
        return
    if op == "DeckAllToWaitingRoom":
        # [JP352b] 『自分の山札すべてを、控え室に置く』：把**当前**牌库全部送控室。
        #   语义上既不是「至多 N 张」也不是「N 张」⇒ 不询问、不刷新（牌库变空是结果，
        #   不是「不足」）、不罚血；逐张发 `OnCardFromDeckToWR`（与 Mill / MillUpTo 同口径）。
        _all = list(p.deck)
        if not _all:
            return
        p.deck.clear()
        for ci in _all:
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            g.log(f"    [移动] {p.name} 牌库全部 -> 休息室：{ci.card.name}")
        try:
            from .abilities import trigger_auto as _ta_all
            for ci in _all:
                _ta_all(g, p, "OnCardFromDeckToWR", source=ci, controller=ctx.controller)
        except Exception:
            pass
        return
    if op == "DeckTopToWRReveal":
        # 山札上1枚→控え室（公开）
        _ensure_deck(p, 1)          # [JP352] 牌库不足先刷新（用户规则）
        if p.deck:
            ci = p.deck.pop()
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            g.log(f"[公开] {ci.card.name} 置入休息室")
        return
    if op == "ReplayGrantedAuto":
        # リプレイ（IMC/WE51-12/42 オールラブ・イズ・マイン ! 等）：选己方一张带
        # 『このカードが手札から舞台に置かれた時』开头【自】的指定色角色，以该【自】
        # 的身份执行其效果体（近似：取目标卡第一个匹配的登场 auto 能力，source=目标卡）
        cond = " ".join(args)
        pool = []
        for c in p.all_stage_chars():
            if cond and not _eval(ctx, cond, that=c):
                continue
            for a in getattr(c.card, "abilities", None) or []:
                if getattr(a, "kind", None) == "auto" \
                        and "手札から舞台に置かれた時" in (getattr(a, "text", "") or ""):
                    pool.append(c)
                    break
        if not pool:
            return
        if getattr(ctx.controller, "is_human", False):
            chosen = _choose_cards(ctx, pool, 1, 1,
                                   prompt="リプレイ：选择要发动登场【自】的角色")
        else:
            chosen = pool[:1]
        if not chosen:
            return
        tgt = chosen[0]
        for a in getattr(tgt.card, "abilities", None) or []:
            if getattr(a, "kind", None) == "auto" \
                    and "手札から舞台に置かれた時" in (getattr(a, "text", "") or ""):
                sub = EffectContext(g, p, tgt, ctx.controller)
                try:
                    execute(sub, a.body)
                except Exception:
                    pass
                break
        ctx.targets = []
        return
    if op == "OpponentPeekTopKeep":
        # 相手の山札を上からN枚まで見て、カードをM枚まで選び、山札の上に好きな
        # 順番で置き、残りのカードを控え室に置く（IMC/WE51-65 渋谷凛 等 69 张）：
        # 翻对方牌堆顶至多 N 张给玩家看 → 选 0..M 张 → 玩家按喜欢顺序放回对方
        # 牌堆顶（不选则 AI/默认保留顶侧前 M 张）→ 其余送入对方休息室
        opp = g.other(p)
        see = _num(ctx, args[0]) if args else 1
        keep_max = _num(ctx, args[1]) if len(args) > 1 else see
        if not opp.deck:
            g.do_refresh(opp)
        if not opp.deck:
            return
        deck_cards = _deck_top_cards(opp, see)            # 内→顶 自然序
        top_down = list(reversed(deck_cards))   # 顶→底（玩家视角）
        ctrl = ctx.controller
        shown = False
        if ctrl is not None:
            sf = getattr(ctrl, "show_flipped", None) or getattr(ctrl, "confirm_flipped", None)
            if sf is not None:
                try:
                    sf(f"查看对方卡组顶 {len(top_down)} 张", list(top_down))
                    shown = True
                except Exception:
                    pass
        if not shown:
            g.log(f"    [查看] {p.name} 查看对手卡组顶 {len(top_down)} 张")
        chosen = []
        if ctrl is not None and getattr(ctrl, "is_human", False):
            chosen = _choose_cards(ctx, list(top_down), 0, keep_max,
                                   prompt=f"选择放回对方卡组顶的卡（至多 {keep_max} 张，可 0 张；其余送入其休息室）")
            if chosen and len(chosen) > 1:
                rp = getattr(ctrl, "reorder_cards", None)
                if rp is not None:
                    try:
                        order = rp(list(chosen))   # 顶→底 期望序
                        if order is not None and len(order) == len(chosen):
                            chosen = list(order)
                    except Exception:
                        pass
        else:
            chosen = list(top_down[:keep_max])    # 默认：顶侧前 M 张保留原序
        chosen_ids = set(id(c) for c in chosen)
        # 放回对方牌堆顶：reversed(chosen) 依序 append → chosen[0] 成顶（保持玩家排序）
        for ci in reversed(chosen):
            g._remove_from_zone(ci)
            ci.zone = "deck"
            opp.deck.append(ci)
        # 未选 → 对方休息室
        for ci in top_down:
            if id(ci) not in chosen_ids:
                g._remove_from_zone(ci)
                ci.zone = "waitingroom"
                opp.waiting_room.append(ci)
        ctx.targets = []
        ctx.peeked = []
        return
    if op == "OpponentPeekTopKeep1":
        # 批 LANG-6：「相手の山札を上から2枚まで見て、カードを1枚まで選び、控え室に置き、
        #   残りのカードを山札の上に好きな順番で置く」（一番好きな魔法 选项2；×2）。
        #   选中卡直接送休息室后，其余卡自然留在牌库顶且**顺序不变** ⇒ 满足卡文。
        _opp = g.other(p)
        _top = [c for c in _deck_top_cards(_opp, 2) if c is not None]
        if not _top:
            return
        _picked = _choose_cards(ctx, _top, 0, 1, prompt="选择对手牌库顶要送入休息室的卡")
        for ci in _picked:
            g.move_to(ci, "waitingroom")
            g.log(f"    [对手牌库] {ci.card.name} → 休息室")
        return
    if op == "OpponentPeekBottomKeep":
        # 相手の山札を下からN枚まで見て、カードをM枚まで選び、山札の下に好きな順番で
        # 置き、残りのカードを控え室に置く（SFN/S108-009）：翻对方牌库底 ≤N 张 →
        # 玩家选 0..M 张按喜欢顺序放回对方底，其余送对方休息室
        opp = g.other(p)
        see = _num(ctx, args[0]) if args else 1
        keep_max = _num(ctx, args[1]) if len(args) > 1 else see
        if not opp.deck:
            g.do_refresh(opp)
        if not opp.deck:
            return
        bottom_up = list(opp.deck[:min(int(see), len(opp.deck))])   # 底(0)→上
        view = list(reversed(bottom_up))                             # 视觉 上→底
        _reveal_cards_ui(ctx, "查看对方牌库底 %d 张" % len(bottom_up), view)
        ctrl = ctx.controller
        if ctrl is not None and getattr(ctrl, "is_human", False):
            chosen = _choose_cards(ctx, list(view), 0, int(keep_max),
                                   prompt="选择放回对方牌库底的卡（至多 %d 张，可 0 张；其余送入其休息室）" % int(keep_max))
            if chosen and len(chosen) > 1:
                chosen = _player_reorder(ctx, chosen)
        else:
            chosen = list(view[:int(keep_max)])
        keep_ids = set(id(c) for c in chosen)
        # 放回对方牌库底：chosen 视觉 上→底，依序 insert(0) → chosen[-1]（视觉最底）成 deck 最底
        for ci in chosen:
            g._remove_from_zone(ci)
            ci.zone = "deck"
            opp.deck.insert(0, ci)
        for ci in bottom_up:
            if id(ci) not in keep_ids:
                g._remove_from_zone(ci)
                ci.zone = "waitingroom"
                opp.waiting_room.append(ci)
        ctx.targets = []
        ctx.peeked = []
        return
    if op == "OpponentPeekTopTopOrWR":
        # 相手の山札を上から1枚見て、山札の上か控え室に置く（玩家选去向）
        opp = g.other(p)
        if not opp.deck:
            g.do_refresh(opp)
        if not opp.deck:
            return
        top = _deck_top_cards(opp, 1)[-1]
        _reveal_cards_ui(ctx, "查看对方牌库顶", [top])
        to_wr = False
        ctrl = ctx.controller
        if ctrl is not None and getattr(ctrl, "is_human", False):
            co = getattr(ctrl, "choose_option", None)
            if co is not None:
                try:
                    to_wr = co(ctx, "对方牌库顶卡去向：", ["放回牌库顶", "送入休息室"]) == 1
                except Exception:
                    pass
        if to_wr:
            g._remove_from_zone(top)
            top.zone = "waitingroom"
            opp.waiting_room.append(top)
        return
    if op == "PeekTop":
        # 自分の山札上N枚を見る（展示后原样放回，不改变顺序）
        zone = args[0] if args else "Deck"
        n = _num(ctx, args[1]) if len(args) > 1 else 1
        cards = _zone_top(ctx, zone, n)
        if not cards:
            return
        _reveal_cards_ui(ctx, "查看己方牌库顶 %d 张（原样放回）" % len(cards),
                         list(reversed(cards)))
        ctx.peeked = list(cards)
        ctx.targets = list(cards)
        return
    if op == "PeekTopKeep":
        # 己方版：山札上N枚まで見て、カードをM枚まで選び、山札の上に好きな順番で置き、
        # 残りのカードを控え室に置く
        _own_keep_top(ctx, _num(ctx, args[0]) if args else 0,
                      _num(ctx, args[1]) if len(args) > 1 else 1)
        return
    if op == "PeekTopToWRKeepTop":
        # 己方版：山札上N枚まで見て、カードをM枚まで選び、控え室に置き、残りの
        # カードを山札の上に好きな順番で置く（VRG/WE52-59）——PeekTopKeep の逆選択
        _own_top_to_wr_keep_top(ctx, _num(ctx, args[0]) if args else 0,
                                _num(ctx, args[1]) if len(args) > 1 else 1)
        return
    if op == "PeekTop1Search":
        # 山札上1枚（ctx.peeked 顶1，RevealUpTo 已翻）→ 满足条件则可加入手牌
        # （否/不满足 → 由后续 PutTheRestIntoTheWaitingRoom 送入休息室）
        cond = " ".join(args)
        pool = list(getattr(ctx, "peeked", None) or [])
        if not pool:
            return
        ci = pool[0]
        if not _eval(ctx, cond, that=ci):
            return
        take = True
        ctrl = ctx.controller
        if ctrl is not None and getattr(ctrl, "is_human", False):
            aq = getattr(ctrl, "ask_yes_no", None)
            if aq is not None:
                try:
                    take = aq(ctx, "将公开的 %s 加入手牌？（否=送入休息室）" % ci.card.name)
                except Exception:
                    take = False
        if take:
            g._remove_from_zone(ci)
            ci.zone = "hand"
            p.hand.append(ci)
            ctx.peeked = [c for c in ctx.peeked if c is not ci]
        return
    if op == "KeepRevealedToTop":
        # 已公开（ctx.peeked）的卡选 up to args[1] 张按喜欢顺序放回己方顶，其余送休息室
        _own_keep_top(ctx, 0, _num(ctx, args[1]) if len(args) > 1 else 1)
        return
    if op == "PlayCardFromSearch":
        # 检索到的卡放到场上（targets[0]，玩家选空枠；无空位则不放）；记录供 GainPowerTargeted
        if ctx.targets:
            ci = ctx.targets[0]
            if _place_open_slot(ctx, ci, prompt=f"选择 {ci.card.name} 放置的舞台空位") is not None:
                ci.state = "rest"
                ctx.last_placed = ci
        ctx.targets = []
        return
    if op == "PlayRestFromSearch":
        if ctx.targets:
            ci = ctx.targets[0]
            if _place_open_slot(ctx, ci, prompt=f"选择 {ci.card.name} 放置的舞台空位") is not None:
                ci.state = "rest"
        ctx.targets = []
        return
    if op == "PlayRestInSlot":
        # 检索到的卡放到舞台空位（玩家选枠；无空位则不放）
        if ctx.targets:
            ci = ctx.targets[0]
            if _place_open_slot(ctx, ci, prompt=f"选择 {ci.card.name} 放置的舞台空位") is not None:
                ci.state = "rest"
        ctx.targets = []
        return
    if op == "PlayCardFromHand":
        # 手牌指定类型卡→场上（args 含 'ThisSlot' = 放效果源卡原枠——此卡先送控室/思い出后
        # 手牌同名补位，IMC/W43-114 高垣楓 等；'AnySlot' = 舞台の好きな枠（可覆盖已占枠，
        # TAL/S126-076 等）；否则选空枠放置）；记录供 GainPowerTargeted
        if ctx.targets:
            ci = ctx.targets[0]
            placed = False
            if ctx.source is not None and "ThisSlot" in args:
                pos = getattr(ctx.source, "_last_stage_pos", None)
                if pos is not None and 0 <= pos <= 4 and p.stage.get(pos) is None:
                    g._remove_from_zone(ci)
                    ci.zone = "stage"
                    p.stage[pos] = ci
                    _fire_placed_on_stage(ctx, ci, "hand")
                    placed = True
            if not placed and "AnySlot" in args:
                # 舞台の好きな枠：5 枠均可选（已占枠覆盖，旧卡送控室——同 standby/076 裁定）；
                # 统一走 _place_any_slot（玩家选枠 choose_any_slot/choose_standby_slot，
                # AI 空位优先全满兜底 0；手牌登场落位 stand）
                if _place_any_slot(ctx, ci) is not None:
                    placed = True
            if not placed:
                if _place_open_slot(ctx, ci,
                                    prompt=f"选择 {ci.card.name} 放置的舞台空位") is not None:
                    placed = True
            if placed:
                ctx.last_placed = ci
        ctx.targets = []
        return
    if op == "GainPowerTargeted":
        # 对刚放置的卡加攻（手札名→原位+跨回合パワー；SBY/W114-082 等）
        n = _num(ctx, args[0]) if args else 0
        ci = getattr(ctx, "last_placed", None)
        if ci is not None and ci.is_character:
            if _opp_ttl_of(ctx):
                ci.power_opp_bonus += n
                ci._opp_bonus_ttl = max(getattr(ci, "_opp_bonus_ttl", 0), 2)
            else:
                ci.power_bonus += n
        return
    if op == "OppStockToWRRefillSame":
        # 相手のストックすべて→控室 + 相手山札上から同数→ストック（RZ/S68-057 选项1）
        opp = g.other(p)
        n = len(opp.stock)
        if n:
            for ci in list(opp.stock):
                ci.zone = "waitingroom"
                opp.waiting_room.append(ci)
            opp.stock = []
            g.log(f"    [清库] 对手 {n} 张ストック → 控え室")
        for _ in range(n):
            if not opp.deck:
                g.do_refresh(opp)
            if opp.deck:
                ci = opp.deck.pop()
                ci.zone = "stock"
                opp.stock.append(ci)
        return
    if op == "PlayCXFromHand":
        # 手牌CX→CX置場
        if ctx.targets:
            ci = ctx.targets[0]
            _move(ctx, ci, "climaxarea")
            try:
                from .abilities import refresh_continuous as _rc_climax
                _pl_cx = getattr(ctx, "player", None)
                if _pl_cx is not None:
                    _rc_climax(_pl_cx)
            except Exception:
                pass
        ctx.targets = []
        return
    if op == "PlayFromWRWithoutColor":
        # 控え室の卡无视颜色条件打出（玩家选空枠；无空位则不放）
        if ctx.targets:
            ci = ctx.targets[0]
            _place_open_slot(ctx, ci, prompt=f"选择 {ci.card.name} 放置的舞台空位")
        ctx.targets = []
        return
    if op == "PlayCostZeroWithBounce":
        # プレイコスト代用（永）·回手版：「手札のこのカードをプレイするにあたり、自分の「名」を
        # 1枚選び、手札に戻してよい→コスト0」（KMS/W133-068）——打出流程由
        # game._play_cost_zero_offer 的 Bounce 分支询问并把**舞台**的名角色收回手牌；
        # 此处 cont 周期挂载 no-op。
        return
    if op == "PlayCostZeroWithDiscard":
        # プレイコスト代用（永）：「手札のこのカードをプレイするにあたり、自分の「名」を
        # 1枚選び控え室に置いてよい→コスト0」——打出流程由 game._play_cost_zero_offer
        # 在 play_character 付费前询问并弃名卡（BD/W47-113 等）；此处 cont 周期挂载 no-op。
        return
    if op == "ClimaxZoneToWR":
        # 自分のCX置場のCXをN枚→控え室
        n = _num(ctx, args[0]) if args else 1
        cx = list(getattr(p, "climax_area", []) or [])
        moved = 0
        for ci in cx:
            if moved >= n:
                break
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            moved += 1
        return
    if op == "ClimaxZoneOrWRToDeck":
        # CX置場または控え室のCX→山札（简化：CX置場→山札顶）
        cx = list(getattr(p, "climax_area", []) or [])
        for ci in cx:
            g._remove_from_zone(ci)
            ci.zone = "deck"
            p.deck.append(ci)
        return
    if op == "LoseCost":
        # 手札コスト調整 cont：带名形态（['名', n]，源在场上作用于手牌指定名卡，
        # OVL/S99-032 减「黒い仔山羊」等）由 Game.effective_hand_cost 在打出付费时
        # 现算，此处无动作；['n'] 与 ['__self__', n]（手札のこのカード）作用于源自身
        if len(args) >= 2 and args[0] != "__self__":
            return
        n = _num(ctx, args[-1]) if args else 1
        if ctx.source is not None:
            ctx.source.cost_bonus -= n
        return
    if op == "GainCost":
        if len(args) >= 2 and args[0] != "__self__":
            return
        n = _num(ctx, args[-1]) if args else 1
        if ctx.source is not None:
            ctx.source.cost_bonus += n
        return
    if op == "GainAbilityTarget":
        # 選んだキャラに次の能力を与える『…』（そのターン中/次の相手ターン終わり
        # まで）：把『…』内嵌套能力重新解析，执行 GainEffect 挂到 ctx.targets[0]
        # （extra_abilities 每回合结束清空≈期限；与 GainEffect 的既有周期一致）
        ab_text = " ".join(args[1:]) if len(args) > 1 else " ".join(args)
        if not ctx.targets or not ab_text:
            return
        from .jp_effect import _parse_gain_ability
        try:
            steps = _parse_gain_ability(ab_text)
        except Exception:
            steps = None
        if steps:
            # 「次の相手のターンの終わりまで」：付与能力标 ttl=2（授予回合+对方回合
            # 结束时递减清除——覆盖到对方回合终了；被 GainAbility 附加时随 Step 复制）
            if args and args[0] == "UntilEndOfOpponentsTurn":
                for _s in steps:
                    if getattr(_s, "op", "") in ("GainAbility", "GainEffect", "EncoreAbility"):
                        _s._until_opp_ttl = 2
                    for _c in (getattr(_s, "children", None) or []):
                        if getattr(_c, "op", "") in ("GainAbility", "GainEffect", "EncoreAbility"):
                            _c._until_opp_ttl = 2
            try:
                execute(ctx, steps, depth + 1)
            except Exception:
                pass
        return
    if op == "HandAllGiveAbility":
        # あなたの手札の《X》のキャラすべてに『…』を与える（助太刀付与）：目标
        # 动态（手牌卡实时变化），运行时由 abilities.effective_backup 反扫场上的
        # cont 授出源动态判定（手牌《X》角色可作助太刀反击）。此处无实体动作。
        return
    if op == "GrantSelfHandBackup":
        # 手札中此卡条件性获得『助太刀』（DDD/S129-042/043/046 等）：无实体动作，
        # 运行时由 abilities.effective_backup 反扫手牌卡自身 cont 树动态判定
        # （条件 If 链求值通过 + GrantSelfHandBackup → _parse_backup_seg 解析）
        return
    if op == "AllZonesGiveTriggerIcon":
        # 他のあなたのすべての領域の「名A」「名B」…にトリガーアイコン<icon>を与える
        # （cont【永】居多：args 前部为卡名，末尾为 icon token）——写入各目标实例
        # _cont_icons，refresh_continuous 每回合按 cont 源重算（源离场自动失效）
        # 特殊目标 __choice_cx__ = 己方全部区域中带 choice 图标的 CX（BD/WE49-03）
        if not args:
            return
        icon = str(args[-1])
        names = [re.sub(r"\s+", "", x) for x in args[:-1]]
        if ctx.source is None:
            return
        if names == ["__choice_cx__"]:
            targets = [c for c in _all_player_cards(p)
                       if getattr(c.card, "is_climax", False) and "choice" in _icons_of(c)]
        elif len(names) == 1 and names[0].startswith("__") and names[0].endswith("_cx__") \
                and len(names[0]) == 8 and names[0][2].upper() in "RGBY":
            # [NIK-44] __<色>_cx__：己方全部区域的**该颜色** CX
            #   （GA10/S131-012「あなたのすべての領域の黄のCXの…」；照 __choice_cx__ 先例）
            _col = names[0][2].upper()
            targets = [c for c in _all_player_cards(p)
                       if getattr(c.card, "is_climax", False)
                       and str(getattr(c.card, "color", "") or "").upper() == _col]
        else:
            targets = []
            for ci in _all_player_cards(p):
                nm = re.sub(r"\s+", "", (ci.card.name or ""))
                if nm in names or any(re.sub(r"\s+", "", a or "") in names
                                      for a in getattr(ci.card, "aliases", [])):
                    targets.append(ci)
        for ci in targets:
            cur = list(getattr(ci, "_cont_icons", None) or [])
            for ic in _split_icon_str(icon):
                if ic not in cur:
                    cur = cur + [ic]
            ci._cont_icons = cur
        return
    if op == "AllZonesSelfGainTriggerIcon":
        # すべての領域にあるこのカードはトリガーアイコンに<icon>を得る（cont【永】，
        # DCT/S86-057/NIK/S117-004 等）：效果源卡同名的全部实例获得该 icon
        icon = " ".join(args).strip()
        if ctx.source is None or not icon:
            return
        name = re.sub(r"\s+", "", ctx.source.card.name or "")
        for ci in _all_player_cards(p):
            if re.sub(r"\s+", "", (ci.card.name or "")) == name:
                if icon not in getattr(ci, "_cont_icons", []):
                    ci._cont_icons = list(getattr(ci, "_cont_icons", None) or []) + [icon]
        return
    if op == "AllPlayersCantPlayEventBackup":
        # すべてのプレイヤーはイベントと『助太刀』を手札からプレイできない：
        # 把阻止标记挂到效果源卡（该卡在场期间全场拦截，play 入口消费）
        if ctx.source is not None:
            if not any(getattr(e, "op", None) == "GainSpecialEffect"
                       and "AllPlayersCantPlayEventBackup" in (getattr(e, "args", None) or [])
                       for e in getattr(ctx.source, "extra_abilities", None) or []):
                ctx.source.extra_abilities.append(
                    Step("GainSpecialEffect", ["AllPlayersCantPlayEventBackup"]))
        return
    if op == "CantPlayNamedThisTurn":
        # そのターン中、あなたは「名」を手札からプレイできない（BAV/W129-038 系）。
        # ⚠ 不能像 OpponentCantPlayBackup 那样挂在 ctx.source.extra_abilities 上：
        #   本卡是**事件卡**，结算后进控室，挂卡标记随卡离场 ⇒ can_play_card 的执法点看不到。
        #   故存到 PlayerState._cant_play_named，由 battle.py 的回合初始化清空
        #   （正好实现卡文的「そのターン中」）。
        nm = re.sub(r"\s+", "", " ".join(args))
        if nm:
            cur = getattr(p, "_cant_play_named", None)
            if cur is None:
                cur = set()
                p._cant_play_named = cur
            cur.add(nm)
        return
    if op == "CantPlayEventBackupInBattle":
        # このカードのバトル中、すべてのプレイヤー/相手は…プレイできない（样式级：挂卡全程近似）
        if ctx.source is not None:
            if not any(getattr(e, "op", None) == "GainSpecialEffect"
                       and "CantPlayEventBackupInBattle" in (getattr(e, "args", None) or [])
                       for e in getattr(ctx.source, "extra_abilities", None) or []):
                ctx.source.extra_abilities.append(
                    Step("GainSpecialEffect", ["CantPlayEventBackupInBattle"]))
        return
    if op == "AttackBackRowInstead":
        return
    if op == "CanSendMarkersToPayFor":
        return
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "CannotDamagePlayer":
        return
    if op == "CannotMoveOrReturn":
        # 批 LANG-7：「このカードは他の枠に動かせず、手札に戻せない」（内层永续；×2）
        #   ⇒ 挂常驻标记，由 `_move()` 开头统一拦截（手牌 + 舞台内换枠）。
        if ctx.source is not None:
            if not any(getattr(e, "op", None) == "GainSpecialEffect"
                       and "CannotMoveOrReturn" in (getattr(e, "args", None) or [])
                       for e in getattr(ctx.source, "extra_abilities", None) or []):
                ctx.source.extra_abilities.append(
                    Step("GainSpecialEffect", ["CannotMoveOrReturn"]))
        return
    if op == "CantAttack":
        # このカードは(フロント)アタックできない：把标记挂到目标/源卡
        # （battle 攻击宣言检查；cont 每回合刷新保持）
        holder = ctx.targets[0] if ctx.targets else ctx.source
        if holder is not None:
            if not any(getattr(e, "op", None) == "GainSpecialEffect"
                       and "CantAttack" in (getattr(e, "args", None) or [])
                       for e in getattr(holder, "extra_abilities", None) or []):
                holder.extra_abilities.append(Step("GainSpecialEffect", ["CantAttack"]))
        ctx.targets = []
        return
    if op == "CantBeReversedTarget":
        # そのターン中、【リバース】しない（授予己方バトル中角色等，SFN/S108-051）：
        # 给目标挂 CantReverse 免疫（battle 反转结算 _cant_rev 消费；extra_abilities
        # 回合结束清空 = そのターン中）
        for ci in list(ctx.targets):
            if ci is not None and ci.is_character and ci.zone == "stage":
                if not any(getattr(e, "op", None) == "CantReverse"
                           for e in getattr(ci, "extra_abilities", None) or []):
                    ci.extra_abilities.append(Step("CantReverse"))
                    g.log(f"    [免疫] {ci.card.name} 本回合不会被反转")
        ctx.targets = []
        return
    if op == "CantStandNextTurn":
        # 次の(あなた/相手の)スタンドフェイズにスタンドしない：ci.cant_stand 一次性
        # 标记——对应玩家下个竖立阶段跳过站起并消费（battle._stand_phase）。授予对方
        # 版 targets=选中的对方卡；自身副作用版由模板前置 TargetSelf（targets=源卡）。
        # 目标缺失（如对方后列无等级高于对方玩家等级的角色）→ 效果无作用对象，直接
        # 结束——绝不回退到源卡自身（旧兜底 or ctx.source 会把「选对方卡」误标到源卡，
        # THP/S130-005：无符合对象时 005 自己被标 cant_stand，下回合不站起）
        holders = [c for c in (ctx.targets or []) if c is not None]
        if not holders:
            return
        for ci in holders:
            if ci.is_character and ci.zone == "stage":
                ci.cant_stand = True
                g.log(f"    [不站起] {ci.card.name} 下个竖立阶段保持横置")
        ctx.targets = []
        return
    if op == "ChooseAndSwapStand":
        # 自分の『A』か『B』か『C』を1枚とこのカードを選び、それぞれを【スタンド】して
        # 入れ替えてよい（DCT/S86-094 相手アタックフェイズ始め）：自阵内选指定名卡与源卡
        # 交换位置并把两者站起（可选：询问取消则不动）
        names = [re.sub(r"\s+", "", x or "") for x in args]
        src_pos = next((pos for pos, ci in p.stage.items() if ci is ctx.source), None)
        if src_pos is None or ctx.source is None:
            return
        cands = [c for c in p.all_stage_chars()
                 if c is not ctx.source
                 and (re.sub(r"\s+", "", (c.card.name or "")) in names
                      or any(re.sub(r"\s+", "", a or "") in names
                             for a in getattr(c.card, "aliases", [])))]
        if not cands:
            return
        picked = _choose_cards(ctx, cands, 0, 1,
                               prompt="选择要与此卡交换位置的角色（站起后互换，可不选）") if cands else []
        if not picked:
            return
        other = picked[0]
        o_pos = next((pos for pos, ci in p.stage.items() if ci is other), None)
        if o_pos is None:
            return
        p.stage[src_pos], p.stage[o_pos] = p.stage[o_pos], p.stage[src_pos]
        ctx.source.state = "stand"
        other.state = "stand"
        g.log(f"    [入れ替え] {ctx.source.card.name} <-> {other.card.name}（双方站起）")
        return
    if op == "ChooseCharacterToPlaceMarkersUnder_FaceDown":
        # 选择目标→此卡下里向标记
        if ctx.targets and ctx.source is not None:
            ci = ctx.targets[0]
            ctx.targets.remove(ci)
            g._remove_from_zone(ci)
            ci.zone = "marker"
            ci.face_down = True
            ctx.source.markers.append(ci)
        return
    if op == "DelayAtAttackEnd":
        # 批 LANG-7：「このカードのアタックの終わりに、このカードの正面のリバースして
        #   いるキャラを1枚まで選び、クロック置場に置く」（水彩世界 选项2；×3）
        #   ⇒ 挂标记（带 args 区分形态），由 battle._apply_delay_at_attack_end 在
        #     OnEndOfAttack 时点消费。
        if ctx.source is not None:
            _tag = "DelayAtAttackEnd:" + (str(args[0]) if args else "FacingReversedToClock")
            if not any(getattr(e, "op", None) == "GainSpecialEffect"
                       and _tag in (getattr(e, "args", None) or [])
                       for e in getattr(ctx.source, "extra_abilities", None) or []):
                ctx.source.extra_abilities.append(Step("GainSpecialEffect", [_tag]))
        return
    if op == "EndOfTurnMemoryTarget":
        # ターンの終わりに、目標→思い出
        for ci in list(ctx.targets):
            g._remove_from_zone(ci)
            ci.zone = "memory"
            p.memory.append(ci)
        ctx.targets = []
        return
    if op == "EndOfTurnWR":
        # ターンの終わりに、目標→控え室（151 アイマス W41）
        for ci in list(ctx.targets):
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
        ctx.targets = []
        return
    if op == "ScheduleEndOfTurnBurnSelf":
        # ターンの終わりに、あなたにNダメージを与える（DDD/S118-085 等）：
        # 调度到 EndOfMyTurn 对己方玩家结算伤害（DamageSelf 走 damage 通道）
        n = args[0] if args else "1"
        try:
            _schedule_timed_children(ctx, "EndOfMyTurn",
                                     Step("_end_burn", [],
                                          children=[Step("DamageSelf", [n])]))
        except Exception:
            pass
        return
    if op == "DeckTopToMarker":
        # 自分の山札の上から1枚を、このカードの下にマーカーとして置く（151 アイマス W41）
        _ensure_deck(p, 1)            # [JP351] 牌库不足先刷新（用户规则）
        if not p.deck:
            return
        if ctx.source is None:
            return
        ci = p.deck.pop()
        ci.zone = "marker"
        ci.face_down = False
        ctx.source.markers.append(ci)
        return
    if op == "FacingPowerCompareToClock":
        # 批 LANG-6：「このカードの正面のキャラを1枚選び、このカードのパワーより選んだ
        #   キャラのパワーが低いなら、そのキャラをクロック置場に置く。高いなら、
        #   このカードをクロック置場に置く」（断頭台のアウラ；×2）。
        #   原先裸 return ⇒ 比较与移场都不发生。力量相等时卡文未规定 ⇒ 都不动。
        if ctx.source is None:
            return
        _pos = next((k for k, c in p.stage.items() if c is ctx.source), None)
        if _pos is None:
            return
        _foe = g.front_facing(p, _pos)
        if _foe is None:
            return
        if _foe.power < ctx.source.power:
            g.log(f"    [比较] {_foe.card.name} 力量低于 {ctx.source.card.name} ⇒ 进时计区")
            _move(ctx, _foe, "Clock")
        elif _foe.power > ctx.source.power:
            g.log(f"    [比较] {ctx.source.card.name} 力量低于 {_foe.card.name} ⇒ 自身进时计区")
            _move(ctx, ctx.source, "Clock")
        return
    if op == "LoadSavedTargets":
        # 恢复保存的目标（SaveTargets 之后：目标作为 marker 被处理过，
        # 恢复 targets 供后续 GainPower 等作用于原目标）
        ctx.targets = list(getattr(ctx, "saved_targets", []) or [])
        return
    if op == "MarkerToStock":
        # 此卡マーカー→ストック
        if ctx.source is not None and ctx.source.markers:
            mk = ctx.source.markers.pop()
            mk.zone = "stock"
            p.stock.append(mk)
        return
    if op == "DeckTopToMarkerFaceUp":
        # 山札上1枚→此卡下表向标记
        if ctx.source is not None and p.deck:
            ci = p.deck.pop()
            ci.zone = "marker"
            ci.face_down = False
            ctx.source.markers.append(ci)
        return
    if op == "MoveOrSwapOpponentChar":
        # 相手のキャラを1枚選び、スタンドして他の空枠に動かすか、他の相手
        # キャラ1枚とスタンドして入れ替える（玩家先选角色，再选移动/交换）
        opp = g.other(p)
        front = [pos for pos in (0, 1, 2, 3, 4) if opp.stage.get(pos) is not None]
        if len(front) < 1:
            return
        a_pool = [opp.stage[pos] for pos in front]
        a = _choose_cards(ctx, a_pool, 1, 1, prompt="选择对方的角色") if a_pool else []
        if not a:
            return
        a = a[0]
        do_swap = False
        if len(front) >= 2 and getattr(ctx.controller, "is_human", False) \
                and getattr(ctx.controller, "choose_option", None):
            try:
                ch = ctx.controller.choose_option(ctx, f"对 {a.card.name}：", ["移到空位", "与另一角色交换"])
                do_swap = (ch == 1)
            except Exception:
                pass
        pa = next((pos for pos, ci in opp.stage.items() if ci is a), None)
        if pa is None:
            return
        if do_swap:
            b_pool = [opp.stage[pos] for pos in front
                      if opp.stage[pos] is not a]
            b = _choose_cards(ctx, b_pool, 1, 1, prompt="选择要交换的另一张对方角色") if b_pool else []
            if b:
                b = b[0]
                pb = next((pos for pos, ci in opp.stage.items() if ci is b), None)
                if pb is not None:
                    opp.stage[pa], opp.stage[pb] = opp.stage[pb], opp.stage[pa]
                    a.state = "stand"
                    b.state = "stand"
                    g.log(f"    [入れ替え] 对方 {a.card.name} <-> {b.card.name}")
        else:
            empty = [pos for pos in range(5) if opp.stage.get(pos) is None]
            if empty:
                opp.stage[pa] = None
                opp.stage[empty[0]] = a
                a.state = "stand"
                g.log(f"    [移动] 对方 {a.card.name} -> 空位 {empty[0]}（スタンド）")
        return
    if op == "MoveRestToStock":
        # 选中/目标中剩余角色→ストック（库存顶；「残りのカードをストック置場に置く」）。
        # 优先处理玩家本次选中的剩余（_chosen），退回落 targets
        # [NIK-75e] 候选必须是**仍留在牌库的翻出卡**（= 未被选中的「剩余」）：
        #   `ctx._chosen` 是**被选中**的卡（本卡即「选 1 张加入手牌」那张，已在手牌），
        #   拿它当「剩余」会一张都搬不动（CSM/S96-011 实测：剩余卡留在牌库、费用区为空）。
        pool = [c for c in (getattr(ctx, "peeked", None) or [])
                if getattr(c, "zone", "") == "deck"]
        if not pool:
            pool = getattr(ctx, "_chosen", None) or []
        if not pool:
            pool = list(ctx.targets)
        for ci in pool:
            # [NIK-75] 只搬运**仍在牌库/翻出区**的剩余卡：原实现允许 `waitingroom`，
            #   若前置步骤已把剩余卡送进休息室，这里会把它们再搬进费用区（同一张卡
            #   两边都动过）。语义上「残りのカード」指翻出的卡，休息室不在其列。
            if ci.zone in ("deck", "scry", "resolution"):
                g._remove_from_zone(ci)
                ci.zone = "stock"
                p.stock.append(ci)
        ctx.targets = []
        return
    if op == "DeckTopPeekPickHandOneStockOneRestWR":
        # 『自分の山札を上からN枚まで見て、<cond>をM枚まで選んで相手に見せ、1枚選び、手札に加え、
        #   1枚選び、ストック置場に置き、残りのカードを控え室に置く』（KJ8/S123-052）
        _n = int(args[0]) if args and args[0].isdigit() else 3
        _mx = int(args[1]) if len(args) > 1 and args[1].isdigit() else 2
        _cond = " ".join(args[2:])
        _top = _deck_top_cards(p, _n)      # 末尾 = 牌库顶
        if not _top:
            return
        _reveal_cards_ui(ctx, "查看山札上 %d 张" % _n, list(reversed(_top)))
        _pool = [c for c in _top if (not _cond or _eval(ctx, _cond, that=c))]
        _picked = []
        if _pool:
            if getattr(ctx.controller, "is_human", False):
                _picked = _choose_cards(ctx, _pool, 0, _mx,
                                        prompt="选择要公开的卡（至多 %d 张；第1张入手、第2张入库存）" % _mx)
            else:
                _picked = _pool[:_mx]
        for _i, _ci in enumerate(_picked[:2]):
            g._remove_from_zone(_ci)
            if _i == 0:
                _ci.zone = "hand"
                p.hand.append(_ci)
                g.log(f"    [移动] {_ci.card.name}: deck(top) -> hand")
            else:
                _ci.zone = "stock"
                p.stock.append(_ci)
                g.log(f"    [移动] {_ci.card.name}: deck(top) -> stock")
        for _ci in _top:
            if _ci in _picked:
                continue
            g._remove_from_zone(_ci)
            _ci.zone = "waitingroom"
            p.waiting_room.append(_ci)
        ctx.targets = []
        return
    if op == "DeckTopPeekPickHandThenBottomRestWR":
        # 『自分の山札を上からN枚まで見て、<cond>をM枚まで選んで相手に見せ、手札に加え、
        #   カードをK枚まで選び、山札の下に好きな順番で置き、残りのカードを控え室に置く』（KJ8/S123-075）
        _n = int(args[0]) if args and args[0].isdigit() else 3
        _mx = int(args[1]) if len(args) > 1 and args[1].isdigit() else 1
        _k = int(args[2]) if len(args) > 2 and args[2].isdigit() else 2
        _cond = " ".join(args[3:])
        _top = _deck_top_cards(p, _n)
        if not _top:
            return
        _reveal_cards_ui(ctx, "查看山札上 %d 张" % _n, list(reversed(_top)))
        _pool = [c for c in _top if (not _cond or _eval(ctx, _cond, that=c))]
        _picked = []
        if _pool:
            if getattr(ctx.controller, "is_human", False):
                _picked = _choose_cards(ctx, _pool, 0, _mx, prompt="选择要加入手牌的卡（至多 %d 张）" % _mx)
            else:
                _picked = _pool[:_mx]
        for _ci in _picked:
            g._remove_from_zone(_ci)
            _ci.zone = "hand"
            p.hand.append(_ci)
            g.log(f"    [移动] {_ci.card.name}: deck(top) -> hand")
        _rest = [c for c in _top if c not in _picked]
        _bottom = []
        if _rest:
            if getattr(ctx.controller, "is_human", False):
                _bottom = _choose_cards(ctx, _rest, 0, _k,
                                        prompt="选择要放到牌库底的卡（至多 %d 张，按选择顺序自底向上）" % _k)
            else:
                _bottom = _rest[:_k]
        for _ci in _bottom:                     # 选择顺序 = 好きな順番（先选的更靠底）
            g._remove_from_zone(_ci)
            _ci.zone = "deck"
            p.deck.insert(0, _ci)               # index 0 = 牌库底
            g.log(f"    [移动] {_ci.card.name}: deck(top) -> deck(bottom)")
        for _ci in _rest:
            if _ci in _bottom:
                continue
            g._remove_from_zone(_ci)
            _ci.zone = "waitingroom"
            p.waiting_room.append(_ci)
        ctx.targets = []
        return
    if op == "PickFromTargetsOneHandRestStock":
        # [JP599] 『…をN枚まで選び、1枚選び、手札に加え、残りのカードをストック置場に置く』
        #   池 = **ctx.targets**（例如刚从卡组翻开的卡），不是休息室。
        #   args = [nmax]；先让玩家选最多 nmax 张，再从中选 1 张进手牌，其余**选中的**进库存顶。
        #   未选中的卡不动（交给后续 `PutTheRestIntoTheWaitingRoom`）。
        _nmax = 2
        try:
            if args:
                _nmax = int(args[0])
        except Exception:
            _nmax = 2
        pool = list(getattr(ctx, "targets", None) or [])
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 1, _nmax, prompt="选择要处理的卡")
        if not picked:
            ctx.targets = []
            return
        one = _choose_cards(ctx, picked, 1, 1, prompt="选择加入手牌的1张")
        if not one:
            one = picked[:1]
        try:
            g.move_to(one[0], "hand")
        except Exception:
            pass
        for ci in picked:
            if ci is one[0]:
                continue
            try:
                g.move_to(ci, "stock")
            except Exception:
                pass
        ctx.targets = []
        return
    if op == "PickOneToHandRestStock":
        # 『控え室の<cond>をN枚まで選び、1枚手札に戻し、残りをストック置場に置く』：
        # 池中选 1 张入手，其余（未选走的候选）按序放入库存顶
        cond = " ".join(args)
        pool = [ci for ci in p.waiting_room
                if ci is not ctx.source and (not cond or _eval(ctx, cond, that=ci))]
        if pool:
            picked = _choose_cards(ctx, pool, 1, 1,
                                   prompt="选择要加入手牌的休息室角色") if pool else []
            if picked:
                g.move_to(picked[0], "hand")
                for ci in pool:
                    if ci is not picked[0] and ci.zone == "waitingroom":
                        g.move_to(ci, "stock")
        ctx.targets = []
        return
    if op == "MoveSelfToFrontCenterEmpty":
        # 此卡→前列中央空格
        if ctx.source is not None:
            for pos in (1,):
                if p.stage.get(pos) is None:
                    g._remove_from_zone(ctx.source)
                    ctx.source.zone = "stage"
                    p.stage[pos] = ctx.source
                    break
        return
    if op == "MoveSelfToFrontEmpty":
        # 此卡→前列空格
        if ctx.source is not None:
            for pos in (0, 1, 2):
                if p.stage.get(pos) is None:
                    g._remove_from_zone(ctx.source)
                    ctx.source.zone = "stage"
                    p.stage[pos] = ctx.source
                    break
        return
    if op == "MoveSelfToAnyEmpty":
        # 此卡→任意舞台空位（前/后列均可，first_free）
        if ctx.source is not None:
            pos = g.first_free_stage(p)
            if pos >= 0:
                g.move_to(ctx.source, "stage", pos)
                ctx.source.state = "stand"
        return
    if op == "ClearOpponentFrontLevelLte":
        # 相手の前列のレベルN以下のキャラすべてを、控え室に置く（OVL/S62-T17 等）
        opp = g.other(p)
        lvl = int(args[0]) if args and args[0].isdigit() else 0
        for pos in (0, 1, 2):
            ci = opp.stage.get(pos)
            if ci is not None and ci.card.level <= lvl:
                opp.stage[pos] = None
                g._remove_from_zone(ci)
                ci.zone = "waitingroom"
                opp.waiting_room.append(ci)
                g.log(f"[效果] 对方前列 {ci.card.name} 送入休息室（等级 {ci.card.level} ≤ {lvl}）")
        return
    if op == "SelfSlotReplaceFromWRToMarker":
        # 控室「名」1枚選びこのカードがいる枠にレストで置き、このカードをそのキャラの下に
        # マーカーとして表向きに置く（チェンジ，SBY/W136-047 等）
        if ctx.source is None:
            return
        pos = -1
        for x, c in p.stage.items():
            if c is ctx.source:
                pos = x
                break
        pool = [c for c in p.waiting_room
                if _nm(c.card.name) == _nm(" ").join(args) or " ".join(args) == re.sub(r"\s+", "", c.card.name or "")]
        if pos < 0 or not pool:
            return
        newc = _choose_cards(ctx, pool, 1, 1, prompt="选择要放到此格的休息室角色")[0]
        p.stage[pos] = newc
        newc.zone = "stage"
        newc.state = "rest"
        g._remove_from_zone(newc)
        g._remove_from_zone(ctx.source)
        ctx.source.zone = "marker"
        newc.markers.append(ctx.source)
        # チェンジ放台（控室→舞台）：补来源区句（非プレイ，不触发 OnPlay 登场句）
        _fire_placed_on_stage(ctx, newc, "waitingroom")
        g.log(f"[チェンジ] {ctx.source.card.name} → {newc.card.name} 的标记")
        return
    if op == "SwapSelfWithWRName":
        # 控え室の「名」1枚とこのカードを選び、入れ替える（自身→控室、名卡→自身格；SBY/W136-003）
        if ctx.source is None:
            return
        pos = -1
        for x, c in p.stage.items():
            if c is ctx.source:
                pos = x
                break
        nm = re.sub(r"\s+", "", " ".join(args))
        pool = [c for c in p.waiting_room
                if re.sub(r"\s+", "", c.card.name or "") == nm]
        if pos < 0 or not pool:
            return
        newc = _choose_cards(ctx, pool, 1, 1, prompt="选择要交换的休息室角色")[0]
        g._remove_from_zone(newc)   # 先在 WR 列表移除再放台（原写在放台后被 stage 查找撤下；
        # 2026-09-10 顺序修复）
        p.stage[pos] = newc
        newc.zone = "stage"
        newc.state = "stand"
        g._remove_from_zone(ctx.source)
        ctx.source.zone = "waitingroom"
        p.waiting_room.append(ctx.source)
        _queue_swap_retire_events(g, ctx.source)
        # 入れ替え放台统一触发（与 SwapSelfWithWR 一致：OnPlay + OnPlayedFromWR + OnPlayVia）
        _fire_placed_on_stage(ctx, newc, "waitingroom", fire_play=True)
        return
    if op == "GuessHandCX":
        # 好きな数を宣言、相手の手札のCX枚数 == 宣言数なら效果执行（近似：询问宣言数；SBY/W136-026/030）
        opp = g.other(p)
        declared = 0
        ask = getattr(ctx.controller, "ask_number", None)
        if ask is not None:
            try:
                declared = ask("宣言一个数字（对方手牌中高潮卡的张数？）：", 0, len(opp.hand))
            except Exception:
                declared = 0
        cx = sum(1 for c in opp.hand if c.card.is_climax)
        if cx == declared and st.children:
            execute(ctx, st.children, depth + 1)
        return
    if op == "MoveSelfStockBottom":
        # このカードをストック置場の下に置く（OVL/SE54-23 等：公开判等级后自身入库存底）
        if ctx.source is not None and ctx.source.zone == "stage":
            g._remove_from_zone(ctx.source)
            ctx.source.zone = "stock"
            p.stock.insert(0, ctx.source)
        return
    if op == "MoveTargetToBackEmpty":
        # 目標→後列空格
        for ci in list(ctx.targets):
            for pos in (3, 4):
                if p.stage.get(pos) is None:
                    g._remove_from_zone(ci)
                    ci.zone = "stage"
                    p.stage[pos] = ci
                    break
        ctx.targets = []
        return
    if op == "OpponentChoosesRevealedCharOrEventToHand":
        # 批 AUD-4：自分の山札の上からN枚を公開し、相手はそれらのカードのキャラかイベントを
        #   1枚選び、あなたの手札に加え、残りのカードを控え室に置く（×18 张卡）。
        #   原先此处是裸 return ⇒ 既不选也不加手牌（公开的卡全被 PutTheRest 送休息室）。
        #   公开集在 ctx.peeked（RevealDeckTop / RevealUpTo 已填），由对手 controller 选；
        #   选中卡移入我方手牌后 zone 变化，后续 PutTheRestIntoTheWaitingRoom 自动跳过它。
        opp = ctx.game.other(ctx.player)
        opp_ctrl = (getattr(ctx.game, "controller_p2", None) if opp is ctx.game.players[1]
                    else getattr(ctx.game, "controller_p1", None))
        # [JP542] 可选**特征限定**（`jp_cluster.py:412` 族：卡面「それらのカードの《A》か《B》の
        #   キャラかイベント」）—— 原先完全忽略 args ⇒ 任意角色/事件都能被选（卡面只允许指定特征）。
        #   兼容：无 args 时行为与原先逐字相同。
        _ocond = " ".join(str(a) for a in (getattr(st, "args", None) or [])).strip()

        def _oc_ok(c):
            if not (c.is_character or getattr(c.card, "is_event", False)):
                return False
            if not _ocond:
                return True
            try:
                return bool(_eval(ctx, _ocond, that=c))
            except Exception:
                return True

        pool = [c for c in (getattr(ctx, "peeked", None) or []) if _oc_ok(c)]
        if not pool:
            pool = [c for c in (ctx.targets or []) if _oc_ok(c)]
        picked = []
        if pool:
            if opp_ctrl is not None:
                picked = opp_ctrl.choose_cards(ctx, pool, 0, 1, prompt="对方选择公开的卡牌")
            else:
                picked = pool[:1]
        if picked:
            ci = picked[0]
            _move(ctx, ci, "hand")
            pk = getattr(ctx, "peeked", None)
            if pk and ci in pk:
                ctx.peeked = [c for c in pk if c is not ci]
        return
    if op == "OpponentClockToLevelThenWR":
        # 『相手は自分のクロックを1枚選び、レベル置場に置き、残りのクロックを
        # 控え室に置く』（UMA/W119-056 効果1 等）——相手玩家选择自己时钟 1 张
        # 上等级区，其余时钟全部送入控室。选择者为对方（其 controller 决策）。
        opp = g.other(p)
        if not opp.clock:
            return
        opp_ctrl = (g.controller_p2 if opp is g.players[1]
                    else getattr(g, "controller_p1", None))
        sub = EffectContext(g, opp, ctx.source, opp_ctrl)
        picked = _choose_cards(sub, list(opp.clock), 1, 1,
                               prompt="选择1张时钟卡放入等级区（其余时钟卡全部送入休息室）")
        if not picked:
            return   # 对方未选（异常/取消）：整段中止，不做清场
        ci = picked[0]
        g._remove_from_zone(ci)
        ci.zone = "level"
        opp.level.append(ci)
        for rest in list(opp.clock):
            g._remove_from_zone(rest)
            rest.zone = "waitingroom"
            opp.waiting_room.append(rest)
        return
    if op == "OpponentDeckTopRevealPickToHand":
        # 卡文：「相手は自分の山札を**上からN枚まで公開**し、<cond>を1枚まで選び、手札に加え、
        # 残りのカードを控え室に置く」。⇒ 是「**公开卡组顶 N 张**，在这些里挑 1 张」——
        # **不是检索**（项目里 `Search*` 指"从整副卡组任意找"，故本 op 不叫 Search）。
        # 主语是**相手**：公开、选择、入手、其余入休息室，全部发生在**对手**一侧。
        opp = g.other(p)
        n = _num(ctx, args[0]) if args else 1
        cond = " ".join(a for a in args if a not in ("0", "1", str(n)))
        if not cond:
            cond = "Any"
        # 「上から**N枚まで**」= 至多 N 张：卡组不足时**只公开现有的**，不因效果刷新卡组
        #（同族 `RevealDeckTop1` 也是 `if p.deck:` 不刷新；刷新只发生在伤害判定/抽牌抽空卡组时）。
        take = min(n, len(opp.deck))
        flipped = [opp.deck.pop() for _ in range(take)]
        if not flipped:
            return
        # 文本要求「公開」（双方可见）——同族 `OpponentPeekTopKeep` 的做法：交给控制器展示；
        # 再记一条日志兜底（AI 对局 / 无 UI 时也留痕）。顺序按「顶→底」给人看。
        _show = (getattr(ctx.controller, "show_flipped", None)
                 or getattr(ctx.controller, "confirm_flipped", None))
        if _show is not None:
            try:
                _show("对方公开的卡组顶 %d 张" % len(flipped), list(flipped))
            except Exception:
                pass
        try:
            g.log("    [公开] %s 的卡组顶：%s"
                  % (opp.name,
                     "、".join(str(getattr(getattr(c, "card", None), "name", "?"))
                              for c in flipped)))
        except Exception:
            pass
        matched = [c for c in flipped if _eval(ctx, cond, that=c)]
        picked = []
        if matched:
            _opp_ctrl = (getattr(g, "controller_p2", None) if opp is g.players[1]
                         else getattr(g, "controller_p1", None))
            if _opp_ctrl is not None:
                picked = _opp_ctrl.choose_cards(ctx, list(matched), 0, 1,
                                                prompt="对方选择要加入手牌的卡（至多1张）")
            else:
                picked = matched[:1]
        for ci in picked:
            opp.hand.append(ci)
            ci.zone = "hand"
        for ci in flipped:
            if ci not in picked:
                opp.waiting_room.append(ci)
                ci.zone = "waitingroom"
        return
    if op == "OpponentSlotMarkersToWR":
        # 相手の枠のマーカー→控え室
        opp = g.other(p)
        for pos in (0, 1, 2, 3, 4):
            ci = opp.stage.get(pos)
            if ci is not None:
                for mk in list(ci.markers or []):
                    ci.markers.remove(mk)
                    mk.zone = "waitingroom"
                    opp.waiting_room.append(mk)
        return
    if op == "ChooseOpponentMarkerToWR":
        # 相手のマーカー置場のカードを1枚選び、控え室に置いてよい（OVL/S62-015 登场）
        opp = g.other(p)
        pool = []
        for pos in (0, 1, 2, 3, 4):
            ci = opp.stage.get(pos)
            if ci is not None:
                pool.extend(ci.markers or [])
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 1, 1,
                               prompt="选择对手标记区要送入休息室的卡")
        for mk in picked:
            for pos in (0, 1, 2, 3, 4):
                ci2 = opp.stage.get(pos)
                if ci2 is not None and mk in (ci2.markers or []):
                    ci2.markers.remove(mk)
                    break
            mk.zone = "waitingroom"
            opp.waiting_room.append(mk)
        return
    if op == "MemoryTallyFaceDown":
        # OVL/S62-072 記憶：山札1→思い出(裏向き)；思い出裏向き≥4 → 思い出全部→控室；送控室数≥5 → 相手2ダメ
        if not p.deck:
            g.do_refresh(p)
        if p.deck:
            ci = p.deck.pop()
            ci.zone = "memory"
            ci.face_down = True
            p.memory.append(ci)
            g.log(f"    [移动] {ci.card.name}: deck -> memory(裏向き)")
        fd = [c for c in p.memory if getattr(c, "face_down", False)]
        if len(fd) >= 4:
            n_sent = len(p.memory)
            for c in list(p.memory):
                p.memory.remove(c)
                c.zone = "waitingroom"
                p.waiting_room.append(c)
            g.log(f"    [效果] 思い出{len(fd)}枚裏向き → 全部送休息室（{n_sent}张）")
            if n_sent >= 5:
                g.deal_damage(g.other(p), 2, ctx.source, effect=True, cancel_need=_dmg_cancel_need(ctx))   # [P4d]
        return
    if op == "OpponentStockBottomToMemory":
        # 相手のストック底→思い出
        opp = g.other(p)
        if opp.stock:
            ci = opp.stock.pop(0)
            ci.zone = "memory"
            opp.memory.append(ci)
        return
    if op == "ClimaxSwapDeclare":
        # 山札か控え室を宣言→その領域の「A」か「B」CX1枚 と CX置場の「C」か「D」
        # CX1枚を選び、カード名が異なるなら入れ替え；山札宣言ならシャッフル。
        # args = [区A名, 区B名, CX区C名, CX区D名]
        a1 = args[0] if args else ""
        b1 = args[1] if len(args) > 1 else ""
        c1 = args[2] if len(args) > 2 else ""
        d1 = args[3] if len(args) > 3 else ""
        # [NM-3] 此处原有与模块级 `_nm` **同名**的嵌套 def，使 `_nm` 变成
        # `_execute_step` 的局部变量 ⇒ 本函数内该 def 之前的所有 `_nm(...)` 调用
        # 全部 UnboundLocalError（用户报 AN-94 的 OnPlay→Bond 即此）。语义与模块级
        # 实现逐字相同，故直接删除、改用模块级实现。
        # 1) 宣言区域
        use_deck = True
        if getattr(ctx.controller, "is_human", False) and getattr(ctx.controller, "choose_option", None):
            try:
                ch = ctx.controller.choose_option(ctx, "宣言检索区域：", ["山札", "控え室"])
                use_deck = (ch != 1)
            except Exception:
                pass
        # 2) 区 CX 候选（名 A/B）
        pool = p.deck if use_deck else p.waiting_room
        want1 = {_nm(a1), _nm(b1)}
        cands = [ci for ci in pool
                 if getattr(ci.card, "is_climax", False)
                 and _nm(ci.card.name) in want1]
        # 3) CX 区 CX 候选（名 C/D）
        want2 = {_nm(c1), _nm(d1)}
        zone_cands = [ci for ci in p.climax_area
                      if getattr(ci.card, "is_climax", False)
                      and _nm(ci.card.name) in want2]
        if not cands or not zone_cands:
            return
        d = _choose_cards(ctx, cands, 1, 1, prompt="选择要换入的 CX（区）") if cands else []
        z = _choose_cards(ctx, zone_cands, 1, 1, prompt="选择要换出的 CX（高潮区）") if zone_cands else []
        if not d or not z:
            return
        dc, zc = d[0], z[0]
        if _nm(dc.card.name) == _nm(zc.card.name):
            return    # 卡名相同：不换
        # 交换
        if dc in pool:
            pool.remove(dc)
        if zc in p.climax_area:
            p.climax_area.remove(zc)
        dc.zone = "climaxarea"
        p.climax_area.append(dc)
        try:
            from .abilities import refresh_continuous as _rc_climax
            _rc_climax(p)
        except Exception:
            pass
        zc.zone = "deck" if use_deck else "waitingroom"
        (p.deck if use_deck else p.waiting_room).append(zc)
        g.log(f"    [CX入れ替え] {zc.card.name}({('山札' if use_deck else '控え室')}) <-> {dc.card.name}")
        if use_deck:
            g.shuffle(p)
        return
    if op == "OpponentSwapWRLevelOrLess":
        # 相手の控え室レベルX以下のキャラ1枚と、选中的对方舞台角色交换
        # （选中角色→控え室，控室卡→其位置）；X=ctx.x_value
        # 选卡主体=对方（『相手は自分の控え室の…を1枚選び』）
        if not ctx.targets:
            return
        opp = g.other(p)
        sel = ctx.targets[0]
        x = ctx.x_value
        pos = next((pos for pos, ci in opp.stage.items() if ci is sel), None)
        if pos is None:
            return
        wr_pool = [c for c in opp.waiting_room
                   if getattr(c.card, "is_character", False) and c.card.level <= x]
        if not wr_pool:
            return
        opp_ctrl = (getattr(g, "controller_p2", None) if opp is g.players[1]
                    else getattr(g, "controller_p1", None))
        picked = []
        if opp_ctrl is not None and getattr(opp_ctrl, "choose_cards", None):
            try:
                picked = opp_ctrl.choose_cards(
                    EffectContext(g, opp, sel, opp_ctrl), wr_pool, 1, 1,
                    f"对方选择控え室中要换入的角色（レベル%d以下）" % x)
            except Exception:
                picked = []
        else:
            picked = wr_pool[:1]
        if not picked:
            return
        wr = picked[0]
        # 选中舞台角色 → 控え室；控室卡 → 其原位置
        g._remove_from_zone(sel)
        sel.zone = "waitingroom"
        opp.waiting_room.append(sel)
        _queue_swap_retire_events(g, sel)
        g._remove_from_zone(wr)
        opp.stage[pos] = wr
        wr.zone = "stage"
        ctx.targets = []
        g.log(f"    [入れ替え] 对方 {sel.card.name} -> 控え室；{wr.card.name} -> 舞台")
        try:
            _fctx2 = EffectContext(g, opp, wr, opp_ctrl)
            _fire_placed_on_stage(_fctx2, wr, "waitingroom", fire_play=True)
        except Exception:
            pass
        return
    if op == "PerOtherBackRowTrait":
        # 他のあなたの後列の《A》か《B》のキャラ1枚につき、このカードのパワーを+N
        # （cont：计入 cont_power 随 refresh 重算；一次性：power_bonus）
        cond = args[0] if args else ""
        n = _num(ctx, args[1]) if len(args) > 1 else 0
        cnt = 0
        for pos in (3, 4):
            c = p.stage.get(pos)
            if c is None or (ctx.source is not None and c is ctx.source):
                continue
            if not cond or _eval(ctx, cond, that=c):
                cnt += 1
        if cnt and ctx.source is not None:
            if ctx.cont_mode:
                ctx.source.cont_power += cnt * n
            else:
                ctx.source.power_bonus += cnt * n
        return
    if op == "MoveRestToStockBottom":
        return
    # ---------------- 引擎缺失实现补丁：时钟/库存/手牌移位与翻顶 ----------------
    if op == "ClockTopToWR":
        # 自分のクロックの上からN枚を、控え室に置く（N 默认 1）
        n = _num(ctx, args[0]) if args else 1
        moved = 0
        while moved < n and p.clock:
            ci = p.clock.pop()
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            _notify_clock_to_wr(ctx, p)
            moved += 1
        return
    if op == "ClockTopToWRUpTo1":
        # 自分のクロックの上から1枚までを、控え室に置いてよい（可不选）
        if not p.clock:
            return
        picked = _choose_cards(ctx, [p.clock[-1]], 0, 1,
                               prompt="是否将时钟顶1张放入休息室（可不选）")
        for ci in picked:
            p.clock.remove(ci)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
        return
    if op == "ClockTopToWRUpTo":
        # 自分のクロックの上からN枚までを、控え室に置く（UMA/W134-096 カウンター等；可不选）
        n = _num(ctx, args[0]) if args else 1
        pool = list(reversed(p.clock[-n:])) if len(p.clock) >= n else list(reversed(p.clock))
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 0, n,
                               prompt=f"选择时钟顶要放入休息室的卡（至多{n}张，可不选）")
        for ci in picked:
            p.clock.remove(ci)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
        return
    if op == "HandToClock":
        # 自分の手札を1枚選び、クロック置場に置く
        if not p.hand:
            return
        picked = _choose_cards(ctx, list(p.hand), 1, 1, prompt="选择要放入时钟区的手牌卡")
        for ci in picked:
            g.move_to(ci, "clock")
            g.check_level_up(p)
        return
    if op == "StockTopToWR":
        # 自分のストックの上からN枚を、控え室に置く（默认1枚）
        n = _num(ctx, args[0]) if args else 1
        for _ in range(n):
            if not p.stock:
                break
            ci = p.stock.pop()
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            ctx.game.log(f"    [移动] {ci.card.name}: stock -> waitingroom（支付费用）")
        return
    if op == "LoseLevelAllHand":
        # [JP602] 『あなたの手札の**すべてのカード**のレベルを−N』（`STS/W140-003`）：
        #   遍历手牌每一张，减 cont 样式级修正（`cont_level`；`CardInstance.level` 会读，refresh 每轮重算）。
        _n = abs(_num(ctx, args[0])) if args else 1
        for _ci in list(getattr(p, "hand", None) or []):
            try:
                _ci.cont_level -= _n
            except Exception:
                pass
        return
    if op == "LoseLevelInHand":
        # あなたの手札のこのカードのレベルを-N（cont 样式级：直接减 level_bonus，
        # can_play_card 经 CardInstance.level 属性读取）
        n = _num(ctx, args[0]) if args else 1
        if ctx.source is not None:
            ctx.source.cont_level -= n      # [NIK-101] cont 样式级：每轮由 refresh 重算
        return
    if op == "PeekTopPickCondToHandRestWR":
        # [NIK-93] 『自分の山札を上からN枚まで見て、<cond>をM枚まで選んで相手に見せ、手札に加え、
        #   残りのカードを控え室に置く』（黄CX检索；IMS/S93-P04、KGL/S95-P04）
        #   与 PeekTopKeep2ToHand 的区别：有**条件筛选**、目标张数可配、并记录入手数供后续分支。
        _pn = int(args[0]) if args and str(args[0]).isdigit() else 4
        _pmx = int(args[1]) if len(args) > 1 and str(args[1]).isdigit() else 1
        _pcond = " ".join(str(a) for a in args[2:])
        _ptop = _deck_top_cards(p, _pn)
        if not _ptop:
            setattr(ctx, "peek_picked", 0)
            return
        _reveal_cards_ui(ctx, "查看山札上 %d 张" % len(_ptop), list(reversed(_ptop)))
        _ppool = [c for c in _ptop if (not _pcond or _eval(ctx, _pcond, that=c))]
        _ppick = []
        if _ppool:
            if getattr(ctx.controller, "is_human", False):
                _ppick = _choose_cards(ctx, _ppool, 0, _pmx,
                                       prompt="选择要加入手牌的卡（至多 %d 张）" % _pmx)
            else:
                _ppick = _ppool[:_pmx]
        for _ci in _ppick:
            if _ci in p.deck:
                p.deck.remove(_ci)
            g.move_to(_ci, "hand")
        for _ci in _ptop:
            if _ci not in _ppick and _ci in p.deck:
                p.deck.remove(_ci)
                g.move_to(_ci, "waitingroom")
        setattr(ctx, "peek_picked", len(_ppick))
        return
    if op == "AllWaitingRoomToDeck":
        # [NIK-93] 自己控え室全部回卡组（ID/W13-123、PI/SE31-P03；随后由模板 ShuffleDeck）
        for _ci in list(p.waiting_room or []):
            p.waiting_room.remove(_ci)
            g.move_to(_ci, "deck")
        return
        # 山札上X枚見て、カードを2枚まで選び手札に加え、残りを控え室に置く
        n = _num(ctx, args[0]) if args else 1
        top = _deck_top_cards(p, n)
        if not top:
            return
        g.log(f"    [查看] {p.name} 查看牌库顶 {len(top)} 张")
        _show_flipped(ctx, f"查看牌库顶 {len(top)} 张（选至多2张入手）", top)
        keep = _choose_cards(ctx, top, 0, min(2, len(top)),
                             prompt="选择要加入手牌的卡（至多2张）")
        for ci in keep:
            if ci in p.deck:
                p.deck.remove(ci)
            g.move_to(ci, "hand")
        for ci in top:
            if ci not in keep and ci in p.deck:
                p.deck.remove(ci)
                g.move_to(ci, "waitingroom")
        return
    if op == "PeekTopRearrange":
        # 山札上N枚まで見て、山札の上に好きな順番で置く（玩家重排放回己方顶）
        n = _num(ctx, args[0]) if args else 1
        _own_top_arange(ctx, n)
        return
    if op == "SwapNamedAndSelf":
        # 自分の前列の「名」を1枚とこのカードを選び、それぞれを入れ替える
        name = re.sub(r"\s+", "", " ".join(args))
        if ctx.source is None:
            return
        pool = [p.stage[pos] for pos in (0, 1, 2)
                if p.stage.get(pos) is not None and p.stage[pos] is not ctx.source
                and re.sub(r"\s+", "", (p.stage[pos].card.name or "")) == name]
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 1, 1, prompt="选择要交换的己方前列角色")
        if not picked:
            return
        other = picked[0]
        a_slot = next((pos for pos in (0, 1, 2) if p.stage.get(pos) is ctx.source), None)
        b_slot = next((pos for pos in (0, 1, 2) if p.stage.get(pos) is other), None)
        if a_slot is None or b_slot is None:
            return
        p.stage[a_slot] = other
        p.stage[b_slot] = ctx.source
        g.log(f"    [入れ替え] 前列 {other.card.name} <-> {ctx.source.card.name}")
        return
    if op == "StockTopToMarkerUnderSelf":
        # 自分のストックの上から1枚を、このカードの下にマーカーとして置く（RZ/S46-016 等）
        if ctx.source is not None and p.stock:
            ci = p.stock.pop()
            ci.zone = "marker"
            ci.face_down = False
            ctx.source.markers.append(ci)
            g.log(f"    [マーカー] {ctx.source.card.name} の下に {ci.card.name}（ストックから）")
        return
    if op == "AddAliasToTargets":
        # カード名は「X」としても扱う（改名：目标卡 alias 追加，NameEquals/名判定生效；RZ/S46-034）
        from .abilities import _opp_lose_all_names_on
        alias = " ".join(args).strip()
        if alias:
            for ci in list(ctx.targets):
                if _opp_lose_all_names_on(g, ci):
                    continue
                card = getattr(ci, "card", None) or ci
                cur = list(getattr(card, "aliases", None) or [])
                if alias not in cur:
                    cur.append(alias)
                    card.aliases = cur
        ctx.targets = []
        return
    if op == "OpponentChooseOwnCharToWR":
        # 相手は自分のキャラを1枚選び、控え室に置く（RZ/S46-045：由对方 controller 自选）
        # [JP499] 支持**张数**参数（卡面「相手は自分のキャラを**Ｘ枚**選び、控え室に置く」⇒ 传 `X`）。
        _n_opp = _num(ctx, args[0]) if args else 1
        opp = g.other(p)
        opp_ctrl = (g.controller_p2 if opp is g.players[1]
                    else getattr(g, "controller_p1", None))
        pool = [c for c in opp.all_stage_chars() if c.zone == "stage"]
        if not pool:
            return
        picked = []
        if opp_ctrl is not None and getattr(opp_ctrl, "choose_cards", None):
            try:
                picked = list(opp_ctrl.choose_cards(
                    EffectContext(g, opp, ctx.source, opp_ctrl), pool, _n_opp, _n_opp,
                    prompt="选择自己舞台要送入休息室的角色") or [])
            except Exception:
                picked = []
        if not picked:
            picked = pool[:_n_opp]
        for ci in picked:
            if ci.zone == "stage":
                _move(ctx, ci, "waitingroom")
        return
    if op == "MarkerFromHand":
        # 手札の「名」を1枚このカードの下にマーカーとして表向きに置く（费用）
        name = re.sub(r"\s+", "", " ".join(args))
        if ctx.source is None:
            return
        cands = [ci for ci in p.hand
                 if not name or re.sub(r"\s+", "", (ci.card.name or "")) == name
                 or any(re.sub(r"\s+", "", a or "") == name
                        for a in getattr(ci.card, "aliases", []))]
        if not cands:
            return
        picked = _choose_cards(ctx, cands, 1, 1, prompt="选择要作为标记的手牌卡")
        if not picked:
            return
        ci = picked[0]
        if ci in p.hand:
            p.hand.remove(ci)
        ci.zone = "marker"
        ci.face_down = False
        ctx.source.markers.append(ci)
        g.log(f"    [标记] {ci.card.name} -> {ctx.source.card.name} 的标记")
        return
    if op == "CantMove":
        # 『このカードは他の枠に動かせない』（样式级）
        # [P4a] 原实现只设 `ctx.source.cant_move` 属性，而**全引擎无人读取**（死标实测）
        #   ⇒ 统一为 CantMove 标记挂 extra_abilities（去重），由 `_move` 消费；
        #   生命周期随 cont 重算/回合清理（照 GainSpecialEffect 同族）。
        if ctx.source is not None:
            _append_extra_unique(ctx.source, Step("GainSpecialEffect", ["CantMove"]))
        return
    if op == "ChooseCardFromTargets_SameNameAsStage":
        # 控え室の、自分の舞台にいるキャラと同じカード名のキャラを1枚選ぶ
        stage_names = set()
        for ci in p.all_stage_chars():
            stage_names.add(re.sub(r"\s+", "", ci.card.name or ""))
            for a in getattr(ci.card, "aliases", []):
                stage_names.add(re.sub(r"\s+", "", a or ""))
        pool = [ci for ci in ctx.targets
                if re.sub(r"\s+", "", (ci.card.name or "")) in stage_names]
        if not pool:
            ctx.targets = []
            return
        picked = _choose_cards(ctx, pool, 1, 1, prompt="选择与己方舞台同名的角色")
        ctx.targets = picked if picked else []
        return
    if op == "ExpandTargetsToSameName":
        # 自分のキャラ1枚選んだ後：そのキャラと同じカード名の己方舞台キャラすべてを目标
        # （ISC/S110-110 アラーム：選んだキャラと同名すべてに能力付与）
        if ctx.targets:
            sel = ctx.targets[0]
            want = re.sub(r"\s+", "", sel.card.name or "")
            aliases = [re.sub(r"\s+", "", a or "") for a in getattr(sel.card, "aliases", [])]
            ctx.targets = [ci for ci in p.all_stage_chars()
                           if re.sub(r"\s+", "", (ci.card.name or "")) in [want] + aliases]
        return
    if op == "GainMarkerColors":
        # このカードはこのカードの下の表向きのマーカーすべての色を得る（永）
        if ctx.source is None:
            return
        cols = set(getattr(ctx.source, "extra_colors", None) or [])
        for mk in (ctx.source.markers or []):
            c = getattr(mk.card, "color", "") or ""
            if c:
                cols.add(c)
        ctx.source.extra_colors = list(cols)
        return
    if op == "IncShotDamage":
        # 此卡获得「射击伤害+N」标记（[[shot.gif]]効果伤害加成，battle 射击结算时
        # 读取 extra_abilities 中 op==IncShotDamage 的数量作为加成）
        if ctx.source is not None and not any(
                getattr(e, "op", None) == "IncShotDamage"
                for e in ctx.source.extra_abilities):
            ctx.source.extra_abilities.append(Step("IncShotDamage", list(args)))
        return
    if op == "OppDeclareAndMarkersToWR":
        # 相手は好きな数を宣言し、あなたはこのカードの下のマーカーすべてを、控え室に置き、
        # それらのカードに相手の宣言したレベルのカードがないなら、…（Srd/W123-103/103S/103SP）
        # 一体 op（同 OpponentDeclareRevealPlace 风格）：宣言 → 搬标记 → 算条件。
        # 之所以不拆三段：MarkersToWR **不记录**被搬走的卡，拆开就得加跨 op 状态管道。
        opp = g.other(p)
        declared = 0
        ch = getattr(getattr(opp, "controller", None), "choose_number", None)
        if ch is not None:
            try:
                declared = int(ch(0, 3))
            except Exception:
                declared = 0
        if not (0 <= declared <= 3):
            declared = 0
        ctx.opp_declared = declared
        levels = []
        if ctx.source is not None:
            for mk in list(ctx.source.markers or []):
                ctx.source.markers.remove(mk)
                mk.zone = "waitingroom"
                p.waiting_room.append(mk)
                # 卡文规则说明「CXのレベルは0として扱う」⇒ 高潮按 0 计
                levels.append(0 if getattr(mk.card, "is_climax", False)
                              else (mk.card.level or 0))
        ctx.declared_level_missing = all(lv != declared for lv in levels)
        return
    if op == "MarkersToWR":
        # このカードの下のマーカーすべてを、控え室に置く
        if ctx.source is None:
            return
        for mk in list(ctx.source.markers or []):
            ctx.source.markers.remove(mk)
            mk.zone = "waitingroom"
            p.waiting_room.append(mk)
            # 「マーカー置場から控え室に置かれた時」（050 等）
            try:
                from .abilities import trigger_auto as _ta_mk2
                _ta_mk2(g, p, "OnMarkerZoneToWR", source=mk,
                        controller=ctx.controller, include_memory=True)
            except Exception:
                pass
        return
    if op == "MarkersToMemory":
        # このカードの下のマーカーすべてを、思い出にし、枚数记录（OVL/S99-028 等 X=思い出にした枚数）
        if ctx.source is None:
            return
        n = 0
        for mk in list(ctx.source.markers or []):
            ctx.source.markers.remove(mk)
            mk.zone = "memory"
            p.memory.append(mk)
            n += 1
        ctx.marker_memory_count = n
        return
    if op == "DeclareZoneSearchNameToStage":
        # 山札か控え室を宣言し、宣言した領域から指定名1枚まで選び舞台好きな枠に置く（OVL/SE54-74；
        # 宣言用 choose_option 弹窗，样式级近似）
        name = re.sub(r"\s+", "", " ".join(args))
        deck = True
        if ctx.controller is not None and getattr(ctx.controller, "choose_option", None):
            try:
                ch = ctx.controller.choose_option(ctx, "宣言区域：", ["山札", "控え室"])
                deck = (ch == 0)
            except Exception:
                pass
        def _nm_ok2(ci):
            return re.sub(r"\s+", "", getattr(ci.card, "name", "") or "") == name
        pool = ([c for c in p.deck if _nm_ok2(c)]
                if deck else
                [c for c in p.waiting_room if _nm_ok2(c)])
        if not pool:
            return
        picked = _choose_cards(ctx, pool, 0, 1, prompt="选择要放置到舞台的角色") if pool else []
        for ci in picked:
            if deck:
                p.deck.remove(ci)
            else:
                p.waiting_room.remove(ci)
                ci._encore_offer = False
            _move(ctx, ci, "stage")
        if deck and picked:
            g.shuffle(p)
        return
    if op == "DeclareZoneSearchNameToHand":
        # 山札か控え室を宣言し、宣言した領域から指定名1枚まで選び手札に加える
        # （山札を宣言したなら洗牌；KJ8/S123-069）
        name = re.sub(r"\s+", "", " ".join(args))
        deck = True
        if ctx.controller is not None and getattr(ctx.controller, "choose_option", None):
            try:
                ch = ctx.controller.choose_option(ctx, "宣言区域：", ["山札", "控え室"])
                deck = (ch == 0)
            except Exception:
                pass

        def _nm_ok3(ci):
            return re.sub(r"\s+", "", getattr(ci.card, "name", "") or "") == name

        pool = ([c for c in p.deck if _nm_ok3(c)]
                if deck else
                [c for c in p.waiting_room if _nm_ok3(c)])
        if not pool:
            g.log("    [宣言检索] 宣言区域内没有指定名的卡")
            return
        picked = _choose_cards(ctx, pool, 0, 1, prompt="选择要加入手牌的角色") if pool else []
        for ci in picked:
            if not deck:
                ci._encore_offer = False
            _move(ctx, ci, "hand")
        if deck and picked:
            g.shuffle(p)
        return
    if op == "MillOrOpponentMillX":
        # 自分か相手の、山札の上からX枚を、控え室に置く（X = ctx.x_value）
        x = ctx.x_value
        target = p
        if getattr(ctx.controller, "is_human", False) and getattr(ctx.controller, "choose_option", None):
            try:
                ch = ctx.controller.choose_option(ctx, "选择磨牌方：", ["自己", "对方"])
                if ch == 1:
                    target = g.other(p)
            except Exception:
                pass
        for _ in range(x):
            if not target.deck:
                g.do_refresh(target)
            if target.deck:
                ci = target.deck.pop()
                ci.zone = "waitingroom"
                target.waiting_room.append(ci)
        return
    if op == "MoveOpponentCharToEmptySide":
        # 相手のキャラを1枚選び、このカードの正面の枠に動かす（正面空时）
        if not ctx.targets:
            return
        opp = g.other(p)
        ci = ctx.targets[0]
        src_pos = next((pos for pos in range(5) if opp.stage.get(pos) is ci), None)
        if src_pos is None:
            return
        if ctx.source is not None:
            face = next((pos for pos in (0, 1, 2) if p.stage.get(pos) is ctx.source), None)
            if face is not None and opp.stage.get(face) is None:
                opp.stage[src_pos] = None
                opp.stage[face] = ci
                g.log(f"    [移动] 对方 {ci.card.name} -> 正面 {face}")
                return
        for pos in range(5):
            if opp.stage.get(pos) is None:
                opp.stage[src_pos] = None
                opp.stage[pos] = ci
                g.log(f"    [移动] 对方 {ci.card.name} -> 空位 {pos}")
                return
        return
    if op == "OpponentStockTopToWR":
        # 相手は自分のストックの上からN枚を、控え室に置いてよい
        n = _num(ctx, args[0]) if args else 1
        opp = g.other(p)
        for _ in range(n):
            if opp.stock:
                ci = opp.stock.pop()
                ci.zone = "waitingroom"
                opp.waiting_room.append(ci)
                ctx.game.log(f"    [移动] {ci.card.name}: stock -> waitingroom（支付费用）")
        return
    if op == "OpponentDeckPeekTopOrBottom":
        # 相手の山札を上か下から1枚見る（見たカードは元に戻す，GA12/S131-008）：
        # 纯查看——展示对方牌库顶或底 1 张后放回原处（不改变牌库）
        opp = g.other(p)
        _ensure_deck(opp, 1)          # [JP351] 牌库不足先刷新（用户规则）
        if not opp.deck:
            return
        want_top = True
        if getattr(ctx.controller, "is_human", False) and getattr(ctx.controller, "choose_option", None):
            try:
                ch = ctx.controller.choose_option(ctx, "查看对方牌库的哪一端：", ["顶部1张", "底部1张"])
                want_top = (ch != 1)
            except Exception:
                pass
        if want_top:
            card = _deck_top_cards(opp, 1)[-1]
            g.log(f"    [查看] {p.name} 查看对方牌库顶 1 张")
            _show_flipped(ctx, f"查看对方牌库顶：{card.card.name}", [card])
        else:
            card = opp.deck[0]
            g.log(f"    [查看] {p.name} 查看对方牌库底 1 张")
            _show_flipped(ctx, f"查看对方牌库底：{card.card.name}", [card])
        return
    if op == "PerAssistChar":
        # 他のあなたの後列の『応援』を持つキャラ1枚につき、このカードのパワーを+N
        n = _num(ctx, args[0]) if args else 0
        if ctx.source is not None:
            cnt = sum(1 for pos in (3, 4)
                      if p.stage.get(pos) is not None and p.stage[pos] is not ctx.source
                      and "応援" in (getattr(p.stage[pos].card, "text", "") or ""))
            ctx.source.cont_power += cnt * n
        return
    if op == "PlaceClimaxFromHand":
        # 自分の手札の「名」をクライマックス置場に置く
        if not ctx.targets:
            return
        ci = ctx.targets[0]
        if ci in p.hand:
            p.hand.remove(ci)
        ci.zone = "climaxarea"
        p.climax_area.append(ci)
        try:
            from .abilities import refresh_continuous as _rc_climax
            _rc_climax(p)
        except Exception:
            pass
        g.log(f"    [高潮] {ci.card.name} 放入高潮区")
        return
    if op == "MilledLastToStockBottom":
        # この効果で控え室に置かれた（最後の）カードをストック置場の下に置く
        # （KMS/W133-T09/T09R 内層「…ならストック置場の下に置く」）
        cards = list(getattr(ctx, "milled_cards", None) or [])
        if not cards:
            return
        ci = cards[-1]
        if getattr(ci, "zone", None) != "waitingroom":
            return
        g._remove_from_zone(ci)
        ci.zone = "stock"
        p.stock.insert(0, ci)
        g.log(f"    [移动] {ci.card.name}: waitingroom -> stock(bottom)")
        ctx.targets = [ci]
        return
    if op == "ReturnMemoryNextTurn":
        # 次のあなたのターンの始めに、思い出置場のそのキャラを手札に戻す
        # MoveCard 末尾会清空 ctx.targets ⇒ 回退 last_moved_targets（批 KMS-3 修复）
        mem = [ci for ci in (ctx.targets or []) if ci.zone == "memory"]
        if not mem:
            mem = [ci for ci in (getattr(ctx, "last_moved_targets", None) or [])
                   if ci.zone == "memory"]
        if mem:
            body = [Step("MoveCard", ["Hand"])]
            g.custom_events.setdefault((id(p), "StartMyDrawPhase"), []).append(
                (mem, body, ctx))
        return
    if op == "ScheduleMarkerToStageNextDraw":
        # マーカー延迟登场（次のドローフェイズ始め）：把刚放的 marker 卡排程放舞台
        if ctx.source is None or not (ctx.source.markers or []):
            return
        ci = ctx.source.markers[-1]
        body = [Step("MarkerCardToStageDirect", [])]
        g.custom_events.setdefault((id(p), "StartMyDrawPhase"), []).append(
            ([ci], body, ctx))
        return
    if op == "MarkerCardToStageDirect":
        # 延迟调度执行体：把 marker 状态的卡放到舞台任意空位（stand）
        if ctx.targets:
            ci = ctx.targets[0]
            if ci.zone == "marker":
                for _src in p.all_stage_chars():
                    if ci in (_src.markers or []):
                        _src.markers.remove(ci)
                        break
                pos = g.first_free_stage(p)
                if pos >= 0:
                    g.move_to(ci, "stage", pos)
                    ci.state = "stand"
        ctx.targets = []
        return
    if op == "RevealedCardToHand":
        # 公開したカードを手札に加える
        lr = getattr(ctx, "last_revealed", None)
        if lr is None:
            return
        if lr in p.deck:
            p.deck.remove(lr)
        g.move_to(lr, "hand")
        return
    if op == "SendBattleOpponentToClock":
        # そのバトル相手をクロック置場に置く
        src = ctx.source
        if src is None or src.battle_opponent is None:
            return
        opp = g.other(p)
        bo = src.battle_opponent
        for pos, ci in list(opp.stage.items()):
            if ci is bo:
                opp.stage[pos] = None
                break
        bo.zone = "clock"
        opp.clock.append(bo)
        g.check_level_up(opp)
        return
    if op == "SwapDeckWRClimax":
        # 山札のCXと**控え室**の指定名CXを1枚ずつ入れ替える（BAV/W112-088/088SP）。
        # 逐行镜像 SwapDeckHandClimax（下面那块），只改两处：
        #   ① 第二来源 hand → waiting_room；② 控室侧按卡名过滤（两侧都去空格，与 NameEquals 同约定）。
        # [FIX-2] 卡名取自 args（模板 Step("SwapDeckWRClimax", [m.group(1)])）；
        # 原写法读 rest，而 rest 的赋值全在别的 op 分支 ⇒ UnboundLocalError。
        name = re.sub(r"\s+", "", " ".join(args))
        deck_cx = [ci for ci in p.deck if getattr(ci.card, "is_climax", False)]
        wr_cx = [ci for ci in p.waiting_room
                 if getattr(ci.card, "is_climax", False)
                 and (not name
                      or re.sub(r"\s+", "", ci.card.name or "") == name)]
        if not deck_cx or not wr_cx:
            return
        d = _choose_cards(ctx, deck_cx, 1, 1, prompt="选择卡组中要交换的高潮") if deck_cx else []
        h = _choose_cards(ctx, wr_cx, 1, 1, prompt="选择休息室中要交换的高潮") if wr_cx else []
        if d and h:
            di, hi = d[0], h[0]
            if di in p.deck:
                p.deck.remove(di)
            if hi in p.waiting_room:
                p.waiting_room.remove(hi)
            g.move_to(di, "waitingroom")
            g.move_to(hi, "deck")
        return
    if op == "SwapDeckHandClimax":
        # 山札のCXと手札のCXを1枚ずつ入れ替える
        deck_cx = [ci for ci in p.deck if getattr(ci.card, "is_climax", False)]
        hand_cx = [ci for ci in p.hand if getattr(ci.card, "is_climax", False)]
        if not deck_cx or not hand_cx:
            return
        d = _choose_cards(ctx, deck_cx, 1, 1, prompt="选择卡组中要交换的高潮") if deck_cx else []
        h = _choose_cards(ctx, hand_cx, 1, 1, prompt="选择手牌中要交换的高潮") if hand_cx else []
        if d and h:
            di, hi = d[0], h[0]
            if di in p.deck:
                p.deck.remove(di)
            if hi in p.hand:
                p.hand.remove(hi)
            g.move_to(di, "hand")
            g.move_to(hi, "deck")
            # [R342e] 原文紧跟「その山札をシャッフルする」：全池 9 张用该算子的卡都写着
            #   （`_diag_shuffle_ops.py`：SwapDeckHandClimax 9 张、无シャッフル 0 张）。
            #   放在引擎侧是因为模板表在该调用链上必须返回**单步**（返回列表会被
            #   当作单步塞进 children ⇒ 嵌套列表、静默失效）。
            g.shuffle(p)
        return
    if op == "SwapTwoMyChars":
        # 自分のキャラを2枚選び、入れ替える
        chars = p.all_stage_chars()
        if len(chars) < 2:
            return
        picked = _choose_cards(ctx, chars, 2, 2, prompt="选择要交换的两个己方角色")
        if len(picked) < 2:
            return
        a, b = picked[0], picked[1]
        pa = next((pos for pos, ci in p.stage.items() if ci is a), None)
        pb = next((pos for pos, ci in p.stage.items() if ci is b), None)
        if pa is None or pb is None:
            return
        p.stage[pa], p.stage[pb] = p.stage[pb], p.stage[pa]
        g.log(f"    [入れ替え] {a.card.name} <-> {b.card.name}")
        return
    if op == "SwapFacingWithOppCharStand":
        # このカードの正面のキャラ1枚と、それ以外の相手の<cond>キャラ1枚を選び、
        #   それぞれを【スタンド】して入れ替える（SW/SE39-P02；args[0]=第二张的条件）
        if ctx.source is None:
            return
        _fcond = " ".join(args).strip()
        _fpos = next((k for k, v in p.stage.items() if v is ctx.source), None)
        _f1 = opp.stage.get(_fpos) if (_fpos is not None and _fpos in (0, 1, 2)) else None
        if _f1 is None:
            g.log("    [入れ替え] 正面没有对手角色 ⇒ 不执行")
            return
        _fpool = [c for c in opp.all_stage_chars()
                  if c is not _f1 and (not _fcond or _eval(ctx, _fcond, that=c))]
        if not _fpool:
            return
        _fpicked = _choose_cards(ctx, _fpool, 1, 1,
                                 prompt="选择要与正面角色互换的对手角色")
        if not _fpicked:
            return
        _f2 = _fpicked[0]
        _f2pos = next((k for k, v in opp.stage.items() if v is _f2), None)
        if _f2pos is None:
            return
        opp.stage[_fpos], opp.stage[_f2pos] = _f2, _f1
        _f1.state = "stand"
        _f2.state = "stand"
        g.log(f"    [入れ替え] {_f1.card.name} <-> {_f2.card.name}（各自【スタンド】）")
        return
    if op == "EventPlayerStockToWROrClock":
        # 「そのプレイヤーは自分のストックの上からN枚を、控え室に置いてよい。そうしないなら、
        #   そのプレイヤーは自分の山札の上からM枚を、クロック置場に置く」（VR/W22-P06・GG/S23-P03）
        #   「そのプレイヤー」＝时钟被送入休息室的那一方（由 _notify_clock_to_wr 记录）。
        who = getattr(g, "_last_clock_to_wr_player", None) or p
        n_stock = int(args[0]) if args and str(args[0]).isdigit() else 2
        n_clock = int(args[1]) if len(args) > 1 and str(args[1]).isdigit() else 1
        _ctrl_w = (getattr(g, "controller_p1", None) if who is g.players[0]
                   else getattr(g, "controller_p2", None))
        pay = True
        if len(who.stock or []) < n_stock:
            pay = False
        else:
            _aq = getattr(_ctrl_w, "ask_yes_no", None)
            if _aq is not None:
                try:
                    pay = bool(_aq(ctx, "%s：把库存顶 %d 张送入休息室？（否则卡组顶 %d 张进时钟）"
                                   % (who.name, n_stock, n_clock)))
                except Exception:
                    pay = True
        if pay and len(who.stock or []) >= n_stock:
            g.pay_stock(who, n_stock)
            g.log("    [时钟] %s 支付库存 %d 张（回避时钟）" % (who.name, n_stock))
        else:
            for _ in range(max(0, n_clock)):
                if not who.deck:
                    g.do_refresh(who)
                if not who.deck:
                    break
                _ci2 = list.pop(who.deck)
                _ci2.zone = "clock"
                who.clock.append(_ci2)
                g.log("    [移动] %s: deck(top) -> clock（%s）" % (_ci2.card.name, who.name))
                g._arbitrate_clock_level_refresh(who)
        return
    if op == "SwapFrontBackRest":
        # 前列の条件キャラ1枚と後列の条件キャラ1枚を選び、それぞれをレストして入れ替える
        # （UMA/W106-095 型：複数位置制約対象の交換。args[0]=前列条件 args[1]=後列条件、
        #   省略時は前列条件を後列にも適用）
        fc = " ".join(args) if args else ""
        bc = " ".join(args[1:]) if len(args) > 1 else fc
        front = [c for pos in (0, 1, 2)
                 if (c := p.stage.get(pos)) is not None
                 and (not fc or _eval(ctx, fc, that=c))]
        back = [c for pos in (3, 4)
                if (c := p.stage.get(pos)) is not None
                and (not bc or _eval(ctx, bc, that=c))]
        if not front or not back:
            return
        fa = _choose_cards(ctx, front, 1, 1, prompt="前列の対象キャラを1枚選んでください")
        if not fa:
            return
        ba = _choose_cards(ctx, back, 1, 1, prompt="後列の対象キャラを1枚選んでください")
        if not ba:
            return
        a, b = fa[0], ba[0]
        pa = next((pos for pos, ci in p.stage.items() if ci is a), None)
        pb = next((pos for pos, ci in p.stage.items() if ci is b), None)
        if pa is None or pb is None:
            return
        p.stage[pa], p.stage[pb] = p.stage[pb], p.stage[pa]
        a.state = "rest"
        b.state = "rest"
        g.log(f"    [入れ替え] 前列 {a.card.name} <-> 後列 {b.card.name}（レスト）")
        return
    if op == "GrantNestedAbilityToTarget":
        # 他の自分のキャラを1枚選び、そのターン中、この能力を与える（506 BD/W125-030）：
        # 把「正在触发的嵌套 GainAbility」deepcopy 到选中目标的 extra_abilities
        # （abilities.py 触发嵌套能力时已把容器 Step 记到 ctx.grant_step）。
        # deepcopy 保证目标拿到独立实例（新 id → 独立每回合一次计数）；
        # extra_abilities 在回合结束统一清空，即「そのターン中」。
        gst = getattr(ctx, "grant_step", None)
        if gst is None or not ctx.targets:
            return
        holder = ctx.targets[0]
        if holder is ctx.source:
            return
        import copy
        try:
            new_st = copy.deepcopy(gst)
        except Exception:
            return
        holder.extra_abilities.append(new_st)
        g.log(f"    [赋予] 伤害取消能力 → {holder.card.name}（本回合）")
        return
    if op == "GainActFromTraitChars":
        # 自分の、《A》か《B》のキャラの【起】を1つ選び、そのターン中、このカードはその【起】を得る
        # （Smi/W62-018）。候选 = 己方舞台、特征匹配、且持有【起】(kind == "act") 的角色能力。
        # 授予：选中 Ability 的 **deepcopy** 挂到源卡 extra_abilities（独立实例、独立计数），
        # 由既有回合清理统一清空 ⇒ 天然实现「そのターン中」。
        if ctx.source is None:
            return
        traits = [x for x in " ".join(args).split("|") if x]
        cands = []
        for ci in p.all_stage_chars():
            if traits and not any(_trait_has(ci, t) for t in traits):
                continue
            for ab in (getattr(ci.card, "abilities", None) or []):
                if getattr(ab, "kind", "") == "act":
                    cands.append((ci, ab))
        if not cands:
            g.log("    [获得起能力] 己方舞台无符合特征的【起】持有角色")
            return
        idx = 0
        if len(cands) > 1:
            opts = ["%s：%s" % (ci.card.name, (getattr(ab, "text", "") or "【起】")[:40])
                    for ci, ab in cands]
            co = getattr(ctx.controller, "choose_option", None)
            if co is not None:
                try:
                    idx = int(co(ctx, "选择要获得的【起】能力", opts))
                except Exception:
                    idx = 0
            if not (0 <= idx < len(cands)):
                idx = 0
        src_ci, src_ab = cands[idx]
        import copy
        try:
            new_ab = copy.deepcopy(src_ab)
        except Exception:
            return
        ctx.source.extra_abilities.append(new_ab)
        g.log("    [获得起能力] %s 获得 %s 的【起】：%s"
              % (ctx.source.card.name, src_ci.card.name, (getattr(src_ab, "text", "") or "")[:40]))
        return
    if op == "ChooseEachNameFromLocation":
        # 「控え室/思い出の「A」を1枚までと「B」を1枚まで…選び」：按卡名分组，
        # **每种卡名各自至多选 1 张**（同名不可重复）；某卡名无候选则少选（跳过）；
        # 选中的卡（≤ 名数，不同名）放入 ctx.targets，供 MoveToOpenPosition /
        # MoveTargetsToMarkerUnder 等消费（如 GBF/S134-064 放舞台別々の枠）。
        zone = args[0] if args else "WaitingRoom"
        names = args[1:]
        # [JP243] 支持手牌版（LRC/WE47-P01EX 段2「自分の手札の「A」を1枚までと「B」を1枚まで選び」）：
        #   原先只认 waiting_room / memory，传 "Hand" 会**静默落到 memory** ⇒ 无候选、两名角色不上舞台
        #   （＝解析成功但效果全无：实测踩到）。
        _zl = zone.lower()
        if _zl.startswith("waiting"):
            src_pool = p.waiting_room
        elif _zl.startswith("hand"):
            src_pool = p.hand
        else:
            src_pool = p.memory
        picked = []
        for nt in names:
            name = re.sub(r"\s+", "", nt or "")
            if not name:
                continue
            cands = [c for c in src_pool
                     if re.sub(r"\s+", "", (c.card.name or "")) == name
                     or any(re.sub(r"\s+", "", a or "") == name
                            for a in getattr(c.card, "aliases", []))]
            if not cands:
                continue    # 该卡名没有目标：少选
            sel = _choose_cards(ctx, cands, 0, 1,
                                prompt="选择「%s」（每种卡名至多1张，可不选）" % nt) if cands else []
            if sel:
                picked.append(sel[0])
        ctx.targets = picked
        return
    if op == "ReorderClock":
        # 自分のクロックすべてを好きな順番で並べ直す（ISC/S110-088 起）：
        # 引擎无 UI 重排入口 → 样式级：提示玩家任意顺序（AI 视为保持原序）
        if getattr(ctx.controller, "is_human", False):
            g.log("[样式级] 请玩家将时钟区按喜欢顺序重新排列（引擎不改顺序）")
        return
    if op == "SendAllMarkersToWR":
        # このカードの下のマーカーすべてを控え室に置く（ISC/S81-066）
        # 并计入 effect_wr_count（供后续 X=置かれた枚数 读取）
        if ctx.source is not None:
            marks = list(ctx.source.markers or [])
            for mk in marks:
                if mk in ctx.source.markers:
                    ctx.source.markers.remove(mk)
                g._remove_from_zone(mk)
                mk.zone = "waitingroom"
                p.waiting_room.append(mk)
            ctx.effect_wr_count = getattr(ctx, "effect_wr_count", 0) + len(marks)
        return
    if op == "AllMill3CompareLevelsThenDrawOrStock":
        # ISC/S81-108 事件：双方磨3；己方磨入中 level≤1 角色数 > 对方 level≤0 角色数
        # → 抽1；然后此卡→库存（样式级：先磨入再比较抽卡；比较数=双方磨入列表）
        opp = g.other(p)
        for _ in range(3):
            _ensure_deck(p, 1)          # [JP352] 牌库不足先刷新（用户规则）
            if p.deck:
                ci = p.deck.pop()
                ci.zone = "waitingroom"
                p.waiting_room.append(ci)
        for _ in range(3):
            _ensure_deck(opp, 1)        # [JP352] 牌库不足先刷新（用户规则）
            if opp.deck:
                ci = opp.deck.pop()
                ci.zone = "waitingroom"
                opp.waiting_room.append(ci)
        my_lv = sum(1 for c in p.waiting_room[-3:]
                    if c.is_character and (getattr(c, "level", 0) or 0) <= 1)
        opp_lv = sum(1 for c in opp.waiting_room[-3:]
                     if c.is_character and (getattr(c, "level", 0) or 0) <= 0)
        if my_lv > opp_lv:
            _ensure_deck(p, 1)          # [JP352] 牌库不足先刷新（用户规则）
            if p.deck:
                ci = p.deck.pop()
                ci.zone = "hand"
                p.hand.append(ci)
        if ctx.source is not None:
            g._remove_from_zone(ctx.source)
            ctx.source.zone = "stock"
            p.stock.append(ctx.source)
        return
    if op == "SendAllClockToDeck":
        # 自分のクロックすべてを山札に戻し、その山札をシャッフルする（ISC/S110-093）：
        # 时钟全卡→牌库并洗牌（注意此时钟卡不入休息室、不触发 refresh）
        for ci in list(p.clock or []):
            g._remove_from_zone(ci)
            ci.zone = "deck"
            p.deck.append(ci)
        p.deck = g.shuffle_deck(p.deck)
        g.log("[效果] 时钟区全部返回牌库并洗牌")
        return
    # ---------------- unknown ----------------
    if op not in UNSUPPORTED:
        UNSUPPORTED[op] = UNSUPPORTED.get(op, 0) + 1
        g.log(f"    [警告] 未实现效果命令: {op} {' '.join(args)}")
    return


# ---------------------------------------------------------------------------
# cost helpers
# ---------------------------------------------------------------------------

# `RestOtherStanding`：jp 文本翻译把「他のあなたの【スタンド】している…をN枚【レスト】」
# 折叠成的算子（`ws/jp_effect.py`）。它一度不在表里，于是分段时被前一段（Discard）吞进
# 条件串，预检永远判「额外费用无法满足」—— CSM/S96-095 的效果因此在 160 场里 0 次发动。
_COST_OPS = ("SendSelf", "SendStandingSelf", "SendStandingSelfDeckBottom",
             "Discard", "DiscardOneEachName",
             # [NIK-40] DiscardOneEachName：手札の「A」と「B」…を1枚ずつ控え室に置く
             "Rest", "RestSelf", "Clock",
             "RestOtherStanding",
             "SendFromWaitingRoomToBottom", "SendClimax", "Send", "PayStock",
             "RevealHandNamed", "RevealHandNamedToStock", "SendStageChar", "SendStageCharToStock", "SendHandToStock",
             "SendHandToClock", "RemoveMarkers", "FlipSelfFaceDown", "FlipLevelFaceDown",
             # [JP361] 回忆区表向き卡翻裏向き（WSR `OS12/R12-002` 费）；与 FlipLevelFaceDown 同构
             "FlipMemoryFaceDown",
             "StockTopToClock", "StockBottomToWR",
             "LevelZoneCharToWR", "RestNamedAndSelf", "RestOtherAndSelf",
             "SendNamedAndSelfMemory", "SendFromWRBottomAndRestSelf",
             "WRCharToLevel", "SendStageStandingNamedToMemory",
             "HandNamedToMemory", "SendAllStageChars", "SelfUnderNamedMarker",
             # [JP402] 控え室のCX→思い出（`OS08/R08-047` 费用）——必须登记，否则分段时会被
             #   前一段吞进条件串、预检永判「无法满足」（同 `_COST_OPS` 顶部注释的教训）
             "WRCXToMemory",
             # [JP403] 他のあなたの舞台のキャラ→クロック（`OS08/R08-010` 费用）
             "SendStageCharToClock",
             # [JP409] 他のあなたの舞台の《X》のキャラ→このカードの下に裏向きマーカー
             #   （`OS12/R12-089`／`-089S` 费用）
             "OtherCharUnderSelfMarker",
             "HandTraitCharToMemory", "SendStageStandingTraitCharToWR",
             "SendStageOtherToHandTrait", "CXZoneNamedToWR",
             "DeckTopMillTrackLevel", "Declare", "DrawSelf")   # [JP242] Declare＝『…』と宣言する（VA/WPR-P06）；[JP249] DrawSelf＝抽牌作费用（LS/W05-106）
# ops whose argument at this 1-based position is a zone NAME (which may collide
# with a cost op name like 'Clock'); the segment splitter must skip that token
_ZONE_ARG_POS = {"SendSelf": 1, "SendClimax": 1,
                 "SendFromWaitingRoomToBottom": 2, "Send": 2}

# 解析完备性标注：引擎中「样式级无动作」的效果命令（实现缺失/占位）——
# 解析产物若含这些 op，说明该效果未真正实现（但仍算 0 unknown）。
# 用于 parse 完备性评估（assess_completeness）与卡详情「部分实现」徽标。
# 注意：标记类 op（GainSpecialEffect/CanSendMarkers*/OverrideTriggerIconEffect 等）
# 通过 extra_abilities 存在性生效，不在列；元数据/查看/时机提前类（EffectNote/
# PeekTop 族/Until*）是近似而非缺失，也不在列。
# 2026-09-05：全部占位 op 已真实现（AttackBackRowInstead 后列狙击接入 battle 攻击
# 宣言）→ 集合清空，保留结构防新增占位时遗漏检查。
PARTIAL_OPS = frozenset({
    # 2026-09-10：MoveSelfToOpenPosition / MoveToOpenFront 已真实现（自身→舞台空位/前列空位），
    # 集合清空——保留结构防新增占位时遗漏检查。
})




def _pay_extra_feasible(ctx: EffectContext, rem: List[str]) -> bool:
    """只读预检：数字库存费之后的额外费用段是否可行（手牌/舞台/时钟池检查），
    不实际支付。PayCost 询问前调用——避免「先扣库存后才发现额外费用付不起」
    （如 IMC/WE51-65 リプレイ费用 (1)+手札青3枚弃：蓝卡不足时不应先扣库存再失败）。"""
    g = ctx.game
    p = ctx.player
    while rem:
        op = rem[0]
        end = len(rem)
        zone_pos = _ZONE_ARG_POS.get(op, -1)
        for i in range(1, len(rem)):
            if rem[i] in _COST_OPS and i != zone_pos:
                end = i
                break
        rest = rem[1:end]
        rem = rem[end:]
        if op == "Rest":
            # 费用：己方舞台角色 N 张レスト（含条件筛选）——预检池是否够
            # （否则会「先扣库存、再发现横置费用付不起」，Sak/W123-074 费用为 (1)+横置）
            # [P4rest] 池收紧为**竖置**角色：规则上【レスト】费用只能以竖置角色支付
            #   （把已横置的卡"再横置"不构成支付）；池仍含源卡（「あなたのキャラ」含自身，
            #   「他の」形走 RestOtherStanding，其池本就是竖置）。与实付侧严格同口径。
            n = int(rest[0]) if rest and rest[0].isdigit() else 1
            cond = " ".join(_cost_filters(rest[1:]))
            pool = [c for c in p.all_stage_chars()
                    if getattr(c, "state", "") == "stand"
                    and (not cond or _eval(ctx, cond, that=c))]
            if len(pool) < n:
                return False
        elif op == "RestOtherStanding":
            # 折叠算子（jp 翻译产物，语义同「他のあなたの【スタンド】しているキャラ N 枚を
            # 【レスト】」）：池 = 除源卡外的**竖置**角色，可带特征条件。
            n = int(rest[0]) if rest and rest[0].isdigit() else 1
            cond = (" ".join(_cost_filters(rest[1:])) if (rest and rest[0].isdigit())
                    else " ".join(_cost_filters(rest)))
            pool = [c for c in p.all_stage_chars()
                    if c is not ctx.source and getattr(c, "state", "") == "stand"
                    and (not cond or _eval(ctx, cond, that=c))]
            if len(pool) < n:
                return False
        elif op == "Discard":
            n = int(rest[0]) if rest and rest[0].isdigit() else 1
            cond = " ".join(_cost_filters(rest[1:]))
            have = sum(1 for c in p.hand if not cond or _eval(ctx, cond, that=c))
            if have < n:
                # 費用代用（IMC/WE51-50 型）：場の効果カード+手札同名があれば不足を補える
                mcol = re.match(r"^IsColor\s+([A-Z])$", cond)
                if mcol and n >= 2 and ctx.source is not None:
                    sub = _find_cost_substitute(
                        p, re.sub(r"\s+", "", ctx.source.card.name or ""),
                        mcol.group(1).upper())
                    if sub is not None and have + sub[1] >= n:
                        continue   # 代用で足りる → 次の费用段へ
                return False
        elif op in ("SendStageChar", "SendStageOtherChar", "SendStageCharToStock"):
            n = int(rest[0]) if rest and rest[0].isdigit() else 1
            cond = " ".join(_cost_filters(rest[1:]))
            pool = [c for c in p.all_stage_chars() if c is not ctx.source
                    and (not cond or _eval(ctx, cond, that=c))]
            if len(pool) < n:
                return False
            if len(pool) < n:
                return False
        elif op == "SendAllStageChars":
            if not any(c is not None for c in p.stage.values()):
                return False
        elif op == "SelfUnderNamedMarker":
            want = re.sub(r"\s+", "", " ".join(rest))
            pool = [c for c in p.all_stage_chars()
                    if c is not ctx.source
                    and want and re.sub(r"\s+", "", (c.card.name or "")).find(want) >= 0]
            if not pool:
                return False
        elif op == "StageCharToOwnMarker":
            want = re.sub(r"\s+", "", " ".join(rest))
            pool = [c for c in p.all_stage_chars() if c is not ctx.source and want
                    and re.sub(r"\s+", "", (c.card.name or "")) == want]
            if not pool:
                return False
        elif op in ("SendStageOtherToHand", "SendStageNamedToHand",
                    "SendStageStandingNamedToMemory",
                    "SendStageNamedToMemoryFaceDown"):
            pool = [c for c in p.all_stage_chars() if c is not ctx.source]
            if op == "SendStageNamedToHand":
                name = re.sub(r"\s+", "", " ".join(rest))
                pool = [c for c in pool if name
                        and re.sub(r"\s+", "", (c.card.name or "")) == name]
            elif op == "SendStageStandingNamedToMemory":
                name = re.sub(r"\s+", "", " ".join(rest))
                pool = [c for c in pool if c.state == "stand" and name
                        and re.sub(r"\s+", "", (c.card.name or "")) == name]
            elif op == "SendStageNamedToMemoryFaceDown":
                # 与站姿版的唯一差别：**不要求【スタンド】**
                name = re.sub(r"\s+", "", " ".join(rest))
                pool = [c for c in pool if name
                        and re.sub(r"\s+", "", (c.card.name or "")) == name]
            if not pool:
                return False
        elif op == "Clock":
            if not p.deck:
                g.do_refresh(p)
            if not p.deck:
                return False
        elif op == "RestSelf":
            # 【レスト】支付段：源卡不在舞台/已横置则无法支付——预检拦截，
            # 避免先扣库存后才失败（THP/S130-064 集中等 RestSelf 费用）
            if (ctx.source is None or ctx.source.zone != "stage"
                    or getattr(ctx.source, "state", "") != "stand"):
                return False
        elif op == "SendStandingSelf":
            # 站姿自身送 WR 费用（TAL/S126-045 等）：源不在舞台/非站姿不可付
            if (ctx.source is None or ctx.source.zone != "stage"
                    or getattr(ctx.source, "state", "") != "stand"):
                return False
        elif op == "SendStandingSelfDeckBottom":
            # [JP348c] 站姿自身→牌库底：非站姿时不弹窗询问（同 [JP348] 口径）
            if (ctx.source is None or ctx.source.zone != "stage"
                    or getattr(ctx.source, "state", "") != "stand"):
                return False
        elif op == "SendSelf":
            # [JP348] 带筛选的 `SendSelf`（站姿自身送走）：非站姿时不弹窗询问（第 ⑯ 条）
            _cnd = _cost_self_filters(rest)
            if _cnd and (ctx.source is None or not _eval(ctx, _cnd, that=ctx.source)):
                return False
        # 其余段（SendSelf/送手牌等）无池约束或由执行期兜底，视为可行
    return True


def _apply_until_end_of(ctx: EffectContext, when: str, st) -> None:
    """[NIK-71]「…の終わりまで」限时授予：**立即**执行内层，到 when 时点撤销。

    与 `_schedule_timed_children` 的区别：后者是「到该时点**才**执行」
    （`ScheduleEffectForTargets` 的延迟语义，如 ST AR-15 的临时除外归还）；
    本函数用于「直到对方回合结束**为止**获得能力」——授予必须马上生效，
    到期再把挂上去的条目撤掉。GFL/SZ11-016 原先因用错机制而在对方回合内全无效果。
    """
    g = ctx.game
    holder = ctx.source
    before = list(getattr(holder, "extra_abilities", None) or []) \
        if holder is not None else []
    execute(ctx, list(getattr(st, "children", None) or []), 1)
    after = list(getattr(holder, "extra_abilities", None) or []) \
        if holder is not None else []
    added = [x for x in after if all(x is not b for b in before)]
    if not added or holder is None:
        return
    # [NIK-72] 到期撤销的登记放在 game 上（Step 未必支持任意属性）——
    #   `ClearExpiredGrants` 按 (when, holder) 查表移除。
    _reg = getattr(g, "_expiring_grants", None)
    if _reg is None:
        _reg = {}
        g._expiring_grants = _reg
    _reg.setdefault((when, id(holder)), []).extend(added)
    g.custom_events.setdefault((id(ctx.player), when), []).append(
        ([holder], [Step("ClearExpiredGrants", [when])], ctx))


def _schedule_timed_children(ctx: EffectContext, when: str, st: Step):
    """把 st.children 注册到 (player, when) 时点执行——Until*/ScheduleEffectForTargets
    共用（battle 在对应时点调 _fire_scheduled 触发：StartMyDrawPhase/StartMyEncorePhase/
    EndOfMyTurn/EndOfOpponentsTurn）。"""
    g = ctx.game
    p = ctx.player
    targets = list(ctx.targets) or []
    body = []
    for ch in (st.children or []):
        if getattr(ch, "op", "") == "GainAbility" and not getattr(ch, "args", None):
            body.extend(ch.children or [])
        else:
            body.append(ch)
    if body:
        if "EndOf" in when:
            for ci in targets:
                ci._temp_exile = True
        g.custom_events.setdefault((id(p), when), []).append((targets, body, ctx))
    ctx.targets = []


_JA_COL = {"赤": "R", "青": "B", "黄": "Y", "緑": "G"}


def _find_cost_substitute(p, src_name, col_code):
    """コスト代用（IMC/WE51-50 北条加蓮 等）：「あなたが自分の『X』の【CXコンボ】で
    得た【自】のコストを払う時、手札のこのカードを、手札の<色>カードM枚のかわりに
    控え室に置いてよい」——效果提供卡须在己方场上，且手牌另有一张同名卡可弃。
    返回 (可弃的手牌效果卡实例, 替代张数) 或 None。"""
    pat = re.compile(
        r"自分の「([^」]+)」の(?:【CXコンボ】|CXコンボ)で得た【自】のコストを払う時、"
        r"手札のこのカードを、手札の([赤青黄緑])のカード(\d+)枚のかわりに控え室に置いてよい")
    eff_name = None
    for src_ci in (list(p.all_stage_chars())):
        for ab in getattr(src_ci.card, "abilities", None) or []:
            t = getattr(ab, "text", "") or ""
            m = pat.search(t)
            if m and re.sub(r"\s+", "", m.group(1)) == src_name \
                    and _JA_COL.get(m.group(2)) == col_code:
                eff_name = src_ci.card.name
                sub_n = int(m.group(3))
                break
        if eff_name:
            break
    if not eff_name:
        return None
    want = re.sub(r"\s+", "", eff_name)
    for hc in p.hand:
        if re.sub(r"\s+", "", hc.card.name or "") == want:
            return hc, sub_n

def _hand_discard_sub(p, src_name: str, n: int):
    """コスト代用 2（CostSubstituteHandN 族，2026-09）：扫己方手牌找『自分の「X」の
    【CXコンボ】のコストを払う時、手札のこのカードを、手札 N 枚のかわりに控え室に置いて
    よい』句式卡（SBY/W114-035 / DDD/S118-090 等）。费用源名（去空格）== X 时返回该手牌卡。"""
    _pat = re.compile(
        r"自分の「([^」]+)」の(?:【CXコンボ】|CXコンボ)のコストを払う時、"
        r"手札のこのカードを、手札(\d+)枚のかわりに控え室に置いてよい")
    for hc in p.hand:
        for ab in getattr(hc.card, "abilities", None) or []:
            t = getattr(ab, "text", "") or ""
            m = _pat.search(t)
            if m and re.sub(r"\s+", "", m.group(1)) == src_name and int(m.group(2)) == n:
                return hc
    return None


def _hand_stock_sub(p, src_name: str, n: int):
    """コスト代用 3（CostSubstitute1to2 族，2026-09）：『自分の「X」の【自】のコストを払う時、
    手札のこのカードを、ストック1枚かストック2枚のかわりに控え室に置いてよい』
    （RZ/S132-073 キリタカ 等）——费用源名==X 且本次库存费用 1..2 时手牌该卡可替代。"""
    _pat = re.compile(
        r"自分の「([^」]+)」の【自】のコストを払う時、"
        r"手札のこのカードを、ストック1枚かストック2枚のかわりに控え室に置いてよい")
    if n < 1 or n > 2:
        return None
    for hc in p.hand:
        for ab in getattr(hc.card, "abilities", None) or []:
            t = getattr(ab, "text", "") or ""
            m = _pat.search(t)
            if m and re.sub(r"\s+", "", m.group(1)) == src_name:
                return hc
    return None

_TRIGGER_SHORT_CN = {
    "soul": "魂", "doublesoul": "魂+2", "return": "风", "wind": "风",
    "lonewind": "风", "shot": "射", "treasure": "宝", "bag": "袋",
    "gate": "门", "standby": "待机", "draw": "抽", "book": "书",
    "choice": "选", "pool": "袋",
}


def _discard_cond_text(cond):
    """把弃牌/费用选择条件翻译成中文短语，供选择弹窗说明需要丢弃的手牌类型；
    无法翻译的复杂条件返回 ''（沿用原提示）。"""
    s = (cond or "").strip()
    if not s or s == "Any":
        return ""
    _COLOR_CN = {"R": "红", "B": "蓝", "Y": "黄", "G": "绿", "W": "白"}
    _TYPE_CN = {"Character": "角色卡", "Event": "事件卡", "Climax": "高潮卡",
                "Extra": "特色卡"}
    _PLAIN_CN = {"IsClimax": "高潮卡", "IsCharacter": "角色卡",
                 "IsEvent": "事件卡", "IsExtra": "特色卡"}

    def _pred(part):
        part = part.strip()
        if not part:
            return None
        m = re.match(r"^NameEquals\s+(.+)$", part)
        if m:
            return "名《%s》" % m.group(1).strip()
        m = re.match(r"^NameContains\s+(.+)$", part)
        if m:
            return "名含「%s」" % m.group(1).strip()
        m = re.match(r"^HasTrait\s+(.+)$", part)
        if m:
            ts = [x.strip() for x in m.group(1).split("|") if x.strip()]
            if ts:
                return "或".join("【%s】" % x for x in ts)
            return None
        m = re.match(r"^IsColor\s+(\w+)$", part)
        if m:
            c = m.group(1).upper()
            return "%s色" % _COLOR_CN.get(c, c)
        m = re.match(r"^CardType\s+(\w+)$", part)
        if m:
            return _TYPE_CN.get(m.group(1), m.group(1) + "卡")
        m = re.match(r"^HasLink\s+(.+)$", part)
        if m:
            return "关联《%s》" % m.group(1).strip()
        m = re.match(r"^(?:Has)?TriggerIcon\s+(\w+)$", part)
        if m:
            ic = m.group(1).lower()
            return "触发图标%s" % _TRIGGER_SHORT_CN.get(ic, ic)
        return _PLAIN_CN.get(part)

    def _and_group(grp):
        grp = grp.strip()
        if not grp:
            return None
        if grp.startswith("Not "):
            inner = _and_group(grp[4:].strip())
            return None if inner is None else "非%s" % inner
        if grp.startswith("!"):
            inner = _and_group(grp[1:].strip())
            return None if inner is None else "非%s" % inner
        if grp.startswith("If(") and grp.endswith(")"):
            grp = grp[3:-1].strip()
        while grp.startswith("(") and grp.endswith(")"):
            grp = grp[1:-1].strip()
        or_parts = [p for p in re.split(r"\s*\|\|\s*", grp) if p.strip()]
        if len(or_parts) > 1:
            subs = [_and_group(p) for p in or_parts]
            if any(x is None for x in subs):
                return None
            return "或".join(subs)
        subs = []
        for p in [p for p in re.split(r"\s*&{2,}\s*", grp) if p.strip()]:
            x = _pred(p)
            if x is None:
                return None
            subs.append(x)
        return "且".join(subs)

    alts = [p for p in re.split(r"\s*\|\|\s*", s) if p.strip()]
    if not alts:
        alts = [s]
    texts = []
    for a in alts:
        x = _and_group(a)
        if x is None:
            return ""
        texts.append(x)
    return "或".join(texts)


def _filter_level_gt_opp_level(ctx: EffectContext, cards: list):
    """「レベルが相手のレベルより高いキャラ」語境兜底：部分固化産物（如
    THP/S130-005 慧音 相手の後列選択）的解析模板漏了等级过滤——按卡面文本推定，
    只保留 目标卡等级 > 对方玩家等级 的候选。模板已带同条件过滤时结果不变。"""
    try:
        _t0 = getattr(getattr(ctx, "current_ab", None), "text", "") or ""
        if "レベルが相手のレベルより高いキャラ" not in _t0:
            return cards
        _olv = ctx.game.other(ctx.player).level_number
    except Exception:
        return cards
    return [c for c in cards
            if (getattr(c, "level", 0) or 0) > _olv]


def _cost_wr_note(ctx: EffectContext, cards) -> None:
    """[JP240] 记录**本次费用**中被放入休息室的卡（逐张），供 `_x_value` 求值：
      · `CostDiscardColorCount`＝『この能力のコストで控え室に置かれたカードの持つ色の合計』
      · `CostDiscardedCharCount`＝『この能力のコストで控え室に置かれたキャラの枚数』
    原先只有 `ctx.cost_wr_discards`（**数量**，供 `CostWRGte` 条件），颜色/角色判定无从取值，
    `CostDiscardColorCount` 只好硬编码 0 ⇒ BD/W73-006 等 8 张「解析成功但 X 恒 0」＝语义错。
    只追加记录、不改任何费用的实际行为（记录失败也不影响费用成立）。"""
    try:
        lst = getattr(ctx, "cost_wr_cards", None)
        if lst is None:
            lst = []
            ctx.cost_wr_cards = lst
        for _c in cards or []:
            if _c is not None:
                lst.append(_c)
    except Exception:                                                        # noqa: BLE001
        pass


def _opp_ttl_of(ctx: EffectContext) -> int:
    """「次の相手のターンの終わりまで/次の相手のターン中」語境推定：
    能力段文本含该句时，其中授予/获得的能力需保留到对方回合结束
    （_until_opp_ttl=2，回合结束清理递减 2→1→0）。模板侧標記经 json 固化
    会丢失（_step_to_dict 不序列化 ttl）——执行期按卡面文本推定。"""
    try:
        _atxt = getattr(getattr(ctx, "current_ab", None), "text", "") or ""
        if "次の相手のターンの終わりまで" in _atxt or "次の相手のターン中" in _atxt:
            return 2
    except Exception:
        pass
    return 0


def _mark_opp_ttl(step_l, ttl: int):
    """递归给授予/获得能力 Step 树补 _until_opp_ttl（已有标记不覆盖）。"""
    if not ttl:
        return
    for _s in step_l:
        if getattr(_s, "_until_opp_ttl", 0) <= 0:
            _s._until_opp_ttl = ttl
        for _cc in (getattr(_s, "children", None) or []):
            _mark_opp_ttl([_cc], ttl)


def _struct_gain_ability_text(text: str, ttl: int = 0) -> Optional[Step]:
    """把 GainAbility 收到的内层能力日文全文（『【自】…』/『【起】…』，可能已被
    模板剥去前导【）解析为结构化的 (trigger key, body) Step。

    旧式固化産物直接把日文 trigger 文本塞给 GainAbility（THP/S130-061 等）——
    直接挂载时 trigger_auto 按文本匹配事件永远失败（文本是日文不是事件 key），
    效果永不触发。此处补齐：parse_jp_ability 产出 trigger key + body。
    ttl：外部期限已知时沿用（_until_opp_ttl=2 = 次の相手のターンの終わりまで）；
    未知（0）时按旧固化産物的语义统一推定为 2（此类産物全部诞生于
    「次の相手のターンの終わりまで…能力を得る」句式）。
    """
    txt = (text or "").strip()
    if not txt:
        return None
    if txt.startswith(("自】", "起】", "永】")):
        txt = "【" + txt
    if not txt.startswith("【"):
        return None
    try:
        from .jp_effect import parse_jp_ability as _pja
        ab = _pja(txt)
    except Exception:
        ab = None
    if ab is None:
        return None
    key = getattr(ab, "trigger", "") or ""
    body = list(getattr(ab, "body", None) or [])
    if not key or not body:
        return None
    if str(key).startswith("Encore") or getattr(ab, "kind", "") == "encore":
        nx = Step("EncoreAbility", [])
        nx._until_opp_ttl = ttl or 2
        return nx
    nx = Step("GainAbility", [key], children=body)
    nx._until_opp_ttl = ttl or 2
    nx._from_jp_text = txt   # 调试/展示用
    return nx



def _queue_swap_retire_events(g, ci) -> None:
    """入れ替え等手动把场上卡送入休息室后：按普通退场处理——入队再演 offer（用户裁定：
    入れ替え退场侧可普通再演，2026-09-10）+ 广播「舞台から控え室に置かれた時」auto 事件
    （等价 move_to 的 _on_stage_leaves 完整流程；不弹退场理由——入れ替え非パワー0/效果退场）。"""
    try:
        if g.game_over():
            return
        owner = getattr(ci, "owner", None)
        if owner is None:
            return
        ci._encore_offer = True
        g.event_queue.append(("encore", owner, ci))
        from .abilities import _collect_pending as _cp
        for (c2, ab, key) in _cp(g, owner, "OnSentFromStageToWaitingRoom",
                                  source=ci, extra=None, include_memory=False):
            g.event_queue.append(("trigger", owner, c2, ab, key,
                                   "OnSentFromStageToWaitingRoom"))
        # [AUD1] 同 battle.py：`OnOtherLeavesStage`（他の…が舞台から控え室に置かれた時）
        for (c2, ab, key) in _cp(g, owner, "OnOtherLeavesStage",
                                 source=ci, extra=None, include_memory=False):
            g.event_queue.append(("trigger", owner, c2, ab, key,
                                  "OnOtherLeavesStage"))
    except Exception:
        pass


def _pay_cost_segment(ctx: EffectContext, tokens: List[str]):
    """Consume ONE extra-cost segment from tokens; return (remaining, ok).
    A segment is '<Op> <args...>' where args run until the next known op."""
    # 费用执行者校正：cost 段（送自身/送角色入 WR 等）是「自己支付」，
    # 不是对手效果——先清/设 _effect_actor，避免前一个效果（对方）残留导致
    # 退场弹窗误报「对方的效果」（THP/S130 实测：我方费用送角色进 WR 弹了对方效果）
    try:
        if ctx.player is not None:
            ctx.game._effect_actor = ctx.player
    except Exception:
        pass
    g = ctx.game
    p = ctx.player
    op = _normalize_op(tokens[0])     # 批 LANG-1：费用段此前未归一化（中文卡池变体名会漏）
    # find where this segment's args end (next known cost op), skipping the
    # zone-name argument of ops like 'Send ... Clock ...'
    end = len(tokens)
    zone_pos = _ZONE_ARG_POS.get(op, -1)
    for i in range(1, len(tokens)):
        if tokens[i] in _COST_OPS and i != zone_pos:
            end = i
            break
    rest = tokens[1:end]
    rem = tokens[end:]
    if op == "SendSelf":
        zone = rest[0] if rest else "WaitingRoom"
        if ctx.source is None:
            return rem, False
        # [JP348] 筛选参数（`CardPosition stand`）：原文「【スタンド】しているこのカードを…」
        #   ⇒ 源卡须在舞台且为竖置，横置时这一费用段不可付（第 ⑯ 条，52 卡）。
        _cnd = _cost_self_filters(rest)
        if _cnd and not _eval(ctx, _cnd, that=ctx.source):
            return rem, False
        _move(ctx, ctx.source, zone)
        return rem, True
    if op == "SendStandingSelf":
        # 费用【スタンド】しているこのカードを控え室に置く（TAL/S126-045 等）：非站姿/离场不可付
        zone = rest[0] if rest else "WaitingRoom"
        if ctx.source is None or ctx.source.zone != "stage" \
                or getattr(ctx.source, "state", "") != "stand":
            return rem, False
        _move(ctx, ctx.source, zone)
        return rem, True
    if op == "DrawSelf":
        # 費用：あなたはN枚引く（LS/W05-106【起】）。抽牌作为费用 ⇒ 直接抽 N 张
        #   （Game.draw 内部处理牌库空时的刷新；抽牌本身总可支付）。
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        try:
            g.draw(p, n)
            g.log(f"    [费用] {p.name} 抽 {n} 张（费用）")
        except Exception:
            pass
        return rem, True
    if op == "Discard":
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        cond = " ".join(_cost_filters(rest[1:]))
        # コスト代用（IMC/WE51-50 北条加蓮 等）：费用源名匹配其【CXコンボ】所得【自】
        # 的替代表述且费用弃<色>卡时，可询问用手牌该效果卡替代 M 张<色>卡（其送休息室）
        if n >= 2 and ctx.source is not None:
            mcol = re.match(r"^IsColor\s+([A-Z])$", cond)
            if mcol:
                sub = _find_cost_substitute(p, re.sub(r"\s+", "", ctx.source.card.name or ""),
                                            mcol.group(1).upper())
                if sub is not None:
                    hc, sub_n = sub
                    use = False
                    ctrl = ctx.controller
                    if ctrl is not None and getattr(ctrl, "is_human", False):
                        aq = getattr(ctrl, "ask_yes_no", None)
                        if aq is not None:
                            try:
                                use = aq(ctx,
                                         f"支付费用：用手牌的 {hc.card.name} 代替 {sub_n} 张"
                                         f"{'蓝' if mcol.group(1).upper() == 'B' else mcol.group(1).upper()}手牌"
                                         f"（{hc.card.name} 送入休息室）？")
                            except Exception:
                                use = False
                    if use:
                        g._remove_from_zone(hc)
                        hc.zone = "waitingroom"
                        p.waiting_room.append(hc)
                        g.log(f"    [费用替代] {hc.card.name} 代替 {sub_n} 张手牌弃置")
                        n -= sub_n
        # コスト代用 2（CostSubstituteHandN 族，2026-09）：『あなたが自分の「X」の
        # 【CXコンボ】のコストを払う時、手札のこのカードを、手札N枚のかわりに控え室に
        # 置いてよい』（SBY/W114-035 ランドセルガール / DDD/S118-090 オカルン 等）——
        # 費用=无条件弃 N 张手牌（Any）且费用源名匹配 X 时，手牌该卡可整弃替代。
        if n >= 1 and ctx.source is not None and (not cond or cond == "Any"):
            _hn = _hand_discard_sub(p, re.sub(r"\s+", "", ctx.source.card.name or ""), n)
            if _hn is not None:
                _use = False
                _aq2 = getattr(ctx.controller, "ask_yes_no", None) \
                    if ctx.controller is not None and getattr(ctx.controller, "is_human", False) else None
                if _aq2 is not None:
                    try:
                        _use = _aq2(ctx, f"支付费用：用手牌的 {_hn.card.name} 代替弃 {n} 张手牌"
                                       f"（{_hn.card.name} 送入休息室）？")
                    except Exception:
                        _use = False
                if _use:
                    g._remove_from_zone(_hn)
                    _hn.zone = "waitingroom"
                    p.waiting_room.append(_hn)
                    g.log(f"    [费用替代] {_hn.card.name} 代替弃 {n} 张手牌")
                    n = 0
        desc = _discard_cond_text(cond)
        # `cond` 恰好是 `Any`（或空）＝任意手牌 —— **不能交给 `_eval`**：它不认识 `Any`，
        # 会把手牌全滤掉 ⇒ `len(cards) < n` ⇒ 整个费用段支付失败。实测
        # `GFL/SZ11-004 AN-94` 的费用 `Discard ['1','Any','SendSelf','BottomOfDeck']`
        # 就是被这里拦死的（任何库存/等级都付不出 ⇒ 这条 act 完全不可用）。
        cards = [c for c in p.hand
                 if (not cond) or str(cond).strip() == "Any" or _eval(ctx, cond, that=c)]
        if len(cards) < n:
            return rem, False
        chosen = _choose_cards(
            ctx, cards, n, n,
            prompt=("支付费用：丢弃" + desc + "手牌") if desc else "支付费用：选择要丢弃的卡牌")
        if len(chosen) < n:
            return rem, False
        _cost_wr_note(ctx, chosen)
        for ci in chosen:
            g.move_to(ci, "waitingroom")
        return rem, True
    if op == "DiscardOneEachName":
        # [NIK-40] 每个指定名各弃 1 张（NIK/S135-023）。
        #   与 Discard N <filter> 的区别：不是"任选 N 张匹配者"，而是**逐名各 1 张**。
        _names = [v for v in (rest[0] if rest else "").split("|") if v]
        if not _names:
            return rem, False
        for _nmx in _names:
            _pool = [c for c in p.hand
                     if _nm(c.card.name) == _nm(_nmx)]
            if not _pool:
                return rem, False
            _pick = _choose_cards(ctx, _pool, 1, 1,
                                  prompt="支付费用：丢弃「%s」1 张" % _nmx)
            if not _pick:
                return rem, False
            g.move_to(_pick[0], "waitingroom")
        return rem, True
    if op == "RestSelf":
        # コスト「このカードをレストする」：既にレスト/非舞台なら支払不能 → 発動不可
        # （THP/S130-064 集中等；WS: レストがコストの起動はスタンド時のみ）
        if not rest:
            if ctx.source is None or ctx.source.zone != "stage" \
                    or getattr(ctx.source, "state", "") != "stand":
                return rem, False
            ctx.source.state = "rest"
            return rem, True
        # [P4b3] 带 N/条件形：费用层内联 + 全或无（原为委托 `_es`，同样存在
        #   "玩家取消 ⇒ 一张未横置却算付清"的漏洞）。池口径照效果层
        #   （`RestSelf N <cond>`：己方**竖置**角色，含源卡；`_num` 支持 X）。
        #   分派判定亦照效果层：单数字/单 token（如费用 `RestSelf 1`）＝**裸形**（源卡横置）。
        if not (len(rest) > 1 or (rest and not str(rest[0]).isdigit()
                                  and str(rest[0]) not in ("X", ""))):
            if ctx.source is None or ctx.source.zone != "stage" \
                    or getattr(ctx.source, "state", "") != "stand":
                return rem, False
            ctx.source.state = "rest"
            return rem, True
        _n_rs = _num(ctx, rest[0]) if rest and (str(rest[0]).isdigit()
                                                or str(rest[0]) == "X") else 1
        _cond_rs = " ".join(str(a) for a in rest[1:])
        _pool_rs = [c for c in p.all_stage_chars()
                    if getattr(c, "state", "") == "stand"
                    and (not _cond_rs or _eval(ctx, _cond_rs, that=c))]
        if len(_pool_rs) < _n_rs:
            return rem, False
        _picked_rs = _choose_cards(ctx, _pool_rs, _n_rs, _n_rs,
                                   prompt="支付费用：选择要レスト的站姿角色")
        if len(_picked_rs) < _n_rs:
            return rem, False
        for _ci_rs in _picked_rs:
            _ci_rs.state = "rest"
        return rem, True
    if op == "Rest":
        # 費用：己方舞台角色 N 张レスト（含条件筛选）
        # [P4b3] 改为**费用层内联**（池预检 → 选择 → 数量校验 → 再横置，**全或无**）。
        #   此前委托效果执行器后靠"ctx.cost_rested 是否换成新对象"旁证实付枚数
        #   （R116 遗留②：语义耦合、且控制器少给时已横置的卡不会回退、费用却判失败）。
        #   记录口径保持与效果层一致：`ctx.cost_rested = list(chosen)`
        #   （『Ｘはこの効果のコストでレストしたキャラのソウル』求值用，Sak/W123-074）。
        # [P4rest] 池收紧为**竖置**角色（与预检 `_pay_extra_feasible` 严格同口径）：
        #   规则上【レスト】费用只能以竖置角色支付；池含源卡（「あなたのキャラ」含自身）。
        _n_rest = int(rest[0]) if rest and rest[0].isdigit() else 1
        _cond_rest = " ".join(rest[1:])
        _pool_rest = [c for c in p.all_stage_chars()
                      if getattr(c, "state", "") == "stand"
                      and (not _cond_rest or _eval(ctx, _cond_rest, that=c))]
        if len(_pool_rest) < _n_rest:
            return rem, False
        _chosen_rest = _choose_cards(ctx, _pool_rest, _n_rest, _n_rest,
                                     prompt="选择要横置的角色")
        if len(_chosen_rest) < _n_rest:
            return rem, False
        for _ci_rest in _chosen_rest:
            _ci_rest.state = "rest"
        ctx.cost_rested = list(_chosen_rest)
        return rem, True
    if op == "RestOtherStanding":
        # 折叠算子（jp 翻译产物）：与 `Rest` 同路——真正横置交给效果执行器，并标记
        # 「本次横置属于费用」。**必须实现**：未知算子会被分段器静默跳过，
        # 那就变成「不付费用白拿效果」（本卡是 (1)+弃1+横置1 的复合费用）。
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        cond = (" ".join(_cost_filters(rest[1:])) if (rest and rest[0].isdigit())
                    else " ".join(_cost_filters(rest)))
        pool = [c for c in p.all_stage_chars()
                if c is not ctx.source and getattr(c, "state", "") == "stand"
                and (not cond or _eval(ctx, cond, that=c))]
        if len(pool) < n:
            return rem, False
        # [P4b3] 同 Rest：费用层内联 + 全或无（此前委托 `_es2`，玩家取消时
        #   "一张未横置也算付清"）。记录口径与效果层一致。
        _picked_ros = _choose_cards(ctx, pool, n, n, prompt="选择要横置的其他己方角色（费用）")
        if len(_picked_ros) < n:
            return rem, False
        for _ci_ros in _picked_ros:
            _ci_ros.state = "rest"
        ctx.cost_rested = list(_picked_ros)
        return rem, True
    if op == "Clock":
        if not p.deck:
            g.do_refresh(p)
        if p.deck:
            ci = list.pop(p.deck)      # 绕过归零 hook：时钟进卡后仲裁 升级×刷新 顺序
            ci.zone = "clock"
            p.clock.append(ci)
            g._arbitrate_clock_level_refresh(p)   # 时计区 7 张先升级（含仲裁）
            return rem, True
        return rem, False
    if op == "SendStageChar":
        # 费用：己方舞台角色 N 张送休息室（他のあなたの舞台のキャラをN枚控え室に置く）
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        cond = " ".join(_cost_filters(rest[1:]))
        pool = [c for c in p.all_stage_chars() if c is not ctx.source
                and (not cond or _eval(ctx, cond, that=c))]
        if len(pool) < n:
            return rem, False
        chosen = _choose_cards(ctx, pool, n, n, prompt="支付费用：选择要送入休息室的舞台角色") if pool else []
        if len(chosen) < n:
            return rem, False
        for ci in chosen:
            g.move_to(ci, "waitingroom")
        return rem, True
    if op == "SendStageCharToStock":
        # 费用：己方舞台其他角色 N 张送库存顶（他のあなたの舞台のキャラをN枚ストック置場に
        # 置く；DDD/S118-051 等）
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        cond = " ".join(_cost_filters(rest[1:]))
        pool = [c for c in p.all_stage_chars() if c is not ctx.source
                and (not cond or _eval(ctx, cond, that=c))]
        if len(pool) < n:
            return rem, False
        chosen = _choose_cards(ctx, pool, n, n, prompt="支付费用：选择要送入库存的舞台角色") if pool else []
        if len(chosen) < n:
            return rem, False
        for ci in chosen:
            g.move_to(ci, "stock")
        return rem, True
    if op == "SendOtherStageCharsTrait":
        # [JP240] 费用：他のあなたの舞台の《X》のキャラすべてを控え室に置く（VA/WPR-P03）
        #   与 `SendAllStageChars` 的区别：①排除 source 自身 ②特征/颜色限定（cond 由费用短语给）。
        #   「すべて」型费用：没有可送控的角色时费用不成立（返回 False，与 SendStageCharToStock 同构）。
        cond = " ".join(rest)
        pool = [c for c in p.all_stage_chars()
                if c is not ctx.source and (not cond or _eval(ctx, cond, that=c))]
        if not pool:
            return rem, False
        _cost_wr_note(ctx, pool)
        for ci in pool:
            if ci.position is not None and p.stage.get(ci.position) is ci:
                p.stage[ci.position] = None
            g.move_to(ci, "waitingroom")
        return rem, True
    if op == "StageCharToOwnMarker":
        # 合体宣言费：己方舞台指定名角色 1 张 → 自身下 marker（表向き）
        # （RZ/S68-036、DDD/S118-006/027/T07）
        if ctx.source is None:
            return rem, False
        want = re.sub(r"\s+", "", " ".join(rest))
        pool = [c for c in p.all_stage_chars()
                if c is not ctx.source and want
                and re.sub(r"\s+", "", (c.card.name or "")) == want]
        if not pool:
            return rem, False
        chosen = pool[0]
        if len(pool) > 1:
            try:
                chosen = _choose_cards(ctx, pool, 1, 1,
                                       prompt="支付费用：选择要作为此卡表向きマーカー的舞台角色")[0]
            except Exception:
                chosen = pool[0]
        g._remove_from_zone(chosen)
        chosen.zone = "marker"
        chosen.face_down = False
        ctx.source.markers.append(chosen)
        return rem, True
    if op == "SendAllStageChars":
        _cost_wr_note(ctx, list(p.all_stage_chars()))
        # 费用：あなたの舞台のキャラすべてを控え室に置く（RZ/S55-009，含 source 自身）
        for pos in list(p.stage.keys()):
            ci = p.stage[pos]
            if ci is not None:
                p.stage[pos] = None
                g.move_to(ci, "waitingroom")
        return rem, True
    if op == "SelfUnderNamedMarker":
        # 费用：このカードを「名」カードの下にマーカーとして裏向きに置く（RZ/S68-061/061S）
        want = re.sub(r"\s+", "", " ".join(rest))
        pool = [c for c in p.all_stage_chars()
                if c is not ctx.source and want
                and re.sub(r"\s+", "", (c.card.name or "")).find(want) >= 0]
        if not pool:
            return rem, False
        if ctx.source is None:
            return rem, False
        chosen = pool[0]
        if len(pool) > 1:
            try:
                chosen = _choose_cards(ctx, pool, 1, 1,
                                       prompt="支付费用：选择此卡要作为裏向きマーカー置于其下的角色")[0]
            except Exception:
                chosen = pool[0]
        g._remove_from_zone(ctx.source)
        ctx.source.zone = "marker"
        ctx.source.face_down = True
        chosen.markers.append(ctx.source)
        return rem, True
    if op == "OtherCharUnderSelfMarker":
        # [JP409] 费用：他のあなたの舞台の《X》のキャラを1枚このカードの下にマーカーとして
        #   裏向きに置く（`OS12/R12-089`／`-089S`）—— 与既有 `SelfUnderNamedMarker` **方向相反**
        #   （那条是把**源卡**放到「名」角色下；这条是把**其他角色**放到**源卡**下）⇒ 故新建 token。
        #   落点写法照 `SelfUnderNamedMarker`（移除原区域 → `zone="marker"` → `face_down=True`）。
        _tr = re.sub(r"\s+", "", " ".join(rest)).strip()
        pool = [c for c in p.all_stage_chars() if c is not ctx.source
                and (not _tr or any(re.sub(r"\s+", "", t or "") == _tr
                                    for t in (getattr(c.card, "traits", None) or [])))]
        if not pool:
            return rem, False
        chosen = _choose_cards(ctx, pool, 1, 1,
                               prompt="支付费用：选择要置于此卡下方的裏向きマーカー角色") \
            if len(pool) > 1 else pool[:1]
        if not chosen:
            return rem, False
        _mk = chosen[0]
        g._remove_from_zone(_mk)
        _mk.zone = "marker"
        _mk.face_down = True
        ctx.source.markers.append(_mk)
        return rem, True
    if op == "SendStageOtherToHand":
        # 费用：他のあなたの舞台のキャラを1枚手札に戻す（238 W60-009）
        pool = [c for c in p.all_stage_chars() if c is not ctx.source]
        if not pool:
            return rem, False
        chosen = _choose_cards(ctx, pool, 1, 1,
                               prompt="支付费用：选择要送回手牌的其他己方舞台角色") if pool else []
        if not chosen:
            return rem, False
        for ci in chosen:
            _move(ctx, ci, "hand")
        return rem, True
    if op == "SendStageOtherToHandTrait":
        # 費用：他のあなたの舞台の《X》のキャラを1枚手札に戻す（UMA/W119-090 等 特徴付き版）
        cond = " ".join(rest)
        pool = [c for c in p.all_stage_chars()
                if c is not ctx.source and (not cond or _eval(ctx, cond, that=c))]
        if not pool:
            return rem, False
        chosen = _choose_cards(ctx, pool, 1, 1,
                               prompt="支付费用：选择要送回手牌的其他己方舞台角色") if pool else []
        if not chosen:
            return rem, False
        for ci in chosen:
            _move(ctx, ci, "hand")
        return rem, True
    if op == "SendStageNamedToHand":
        # 费用：あなたの舞台の「名」を1枚手札に戻す（554 GA10-105）
        name = re.sub(r"\s+", "", " ".join(rest))
        pool = [c for c in p.all_stage_chars()
                if c is not ctx.source
                and name and re.sub(r"\s+", "", (c.card.name or "")) == name]
        if not pool:
            return rem, False
        chosen = _choose_cards(ctx, pool, 1, 1,
                               prompt="支付费用：选择要送回手牌的指定名舞台角色") if pool else []
        if not chosen:
            return rem, False
        for ci in chosen:
            _move(ctx, ci, "hand")
        return rem, True
    if op == "SendStageStandingNamedToMemory":
        # 费用：あなたの舞台の【スタンド】している「名」を1枚思い出にする（舞台站姿指定名→回忆，SBY/W114-098）
        name = re.sub(r"\s+", "", " ".join(rest))
        pool = [c for c in p.all_stage_chars()
                if c is not ctx.source and c.state == "stand"
                and name and re.sub(r"\s+", "", (c.card.name or "")) == name]
        if not pool:
            return rem, False
        chosen = _choose_cards(ctx, pool, 1, 1,
                               prompt="支付费用：选择要送入回忆区的站姿指定名舞台角色") if pool else []
        if not chosen:
            return rem, False
        for ci in chosen:
            _move(ctx, ci, "memory")
        return rem, True
    if op == "SendStageNamedToMemoryFaceDown":
        # 费用：あなたの舞台の「名」を1枚裏向きで思い出にする（Ssy/W62-077/077S）
        # 镜像 SendStageStandingNamedToMemory，只改两点：不要求站姿、置为裏向き。
        name = re.sub(r"\s+", "", " ".join(rest))
        pool = [c for c in p.all_stage_chars()
                if c is not ctx.source
                and name and re.sub(r"\s+", "", (c.card.name or "")) == name]
        if not pool:
            return rem, False
        chosen = _choose_cards(
            ctx, pool, 1, 1,
            prompt="支付费用：选择要裏向き送入回忆区的指定名舞台角色") if pool else []
        if not chosen:
            return rem, False
        for ci in chosen:
            _move(ctx, ci, "memory")
            ci.facedown = True
        return rem, True
    if op == "SendStageOtherChar":
        # 费用：他のあなたの舞台の《X》のキャラをN枚控え室に置く（554 GA06-050）
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        cond = " ".join(_cost_filters(rest[1:]))
        pool = [c for c in p.all_stage_chars()
                if c is not ctx.source and (not cond or _eval(ctx, cond, that=c))]
        if len(pool) < n:
            return rem, False
        chosen = _choose_cards(ctx, pool, n, n,
                               prompt="支付费用：选择要送入休息室的其他己方舞台角色") if pool else []
        if len(chosen) < n:
            return rem, False
        for ci in chosen:
            g.move_to(ci, "waitingroom")
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "HandAllToWaitingRoom":
        _cost_wr_note(ctx, list(p.hand))
        # 费用：手札すべてを控え室に置く（554 GA18-075）
        n = 0
        for ci in list(p.hand):
            g.move_to(ci, "waitingroom")
            n += 1
        ctx.cost_wr_discards = getattr(ctx, "cost_wr_discards", 0) + n
        return rem, True
    if op == "StockAllToWaitingRoom":
        _cost_wr_note(ctx, list(p.stock))
        # 费用：ストックすべてを控え室に置く（554 GA18-075）
        n = 0
        for ci in list(p.stock):
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            n += 1
        ctx.cost_wr_discards = getattr(ctx, "cost_wr_discards", 0) + n
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "RestStandingSelf":
        # 费用：【スタンド】しているこのカードを【レスト】する（554 GA18-075）
        if ctx.source is not None and ctx.source.state == "stand":
            ctx.source.state = "rest"
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "MemoryMarkerUnderSelf":
        # 费用：思い出置場の指定名1枚をこのカードの下にマーカーとして表向きに置く（238 W60-051）
        nm = " ".join(rest)
        cards = [c for c in p.memory
                 if not nm or nm == c.card.name or nm in c.card.name]
        if not cards:
            return rem, False
        chosen = _choose_cards(ctx, cards, 1, 1,
                               prompt="支付费用：选择回忆区卡作为此卡标记") if cards else []
        if not chosen:
            return rem, False
        ci = chosen[0]
        g._remove_from_zone(ci)
        ci.zone = "marker"
        if ctx.source is not None:
            ctx.source.markers.append(ci)
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "MemoryNamedToWR":
        # 费用：思い出置場の指定名1枚を控え室に置く（311 W82-034）
        nm = " ".join(rest)
        # [JP226] 多名字费（`A|B|C`，KGL/S95-P07）：任一命中即可；单名时与旧行为完全等价
        _names = [x for x in str(nm).split("|") if x]
        cards = [c for c in p.memory
                 if not _names or any(x == c.card.name or x in c.card.name for x in _names)]
        if not cards:
            return rem, False
        chosen = _choose_cards(ctx, cards, 1, 1,
                               prompt="支付费用：选择回忆区卡送入休息室") if cards else []
        if not chosen:
            return rem, False
        g.move_to(chosen[0], "waitingroom")
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "MemoryNamedToWRN":
        # 費用：思い出置場の指定名 N 枚を控え室へ（記憶【起】宣言費，UMA/W106-035）
        nm = rest[0] if rest else ""
        n = int(rest[1]) if len(rest) > 1 and str(rest[1]).isdigit() else 1
        cards = [c for c in p.memory
                 if not nm or nm == c.card.name or nm in c.card.name]
        if len(cards) < n:
            return rem, False
        chosen = _choose_cards(ctx, cards, n, n,
                               prompt="支付费用：选择回忆区卡送入休息室") if cards else []
        if len(chosen) < n:
            return rem, False
        for ci in chosen:
            g.move_to(ci, "waitingroom")
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "SelfToWR":
        # 費用：このカード（source・思い出にいる）を控え室へ（記憶【起】宣言費，UMA/W106-035）
        if ctx.source is None:
            return rem, False
        g.move_to(ctx.source, "waitingroom")
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "MemoryNamedToHand":
        # 费用：思い出置場の指定名1枚を手札に戻す（311 W82-088）
        nm = " ".join(rest)
        cards = [c for c in p.memory
                 if not nm or nm == c.card.name or nm in c.card.name]
        if not cards:
            return rem, False
        chosen = _choose_cards(ctx, cards, 1, 1,
                               prompt="支付费用：选择回忆区卡返回手牌") if cards else []
        if not chosen:
            return rem, False
        g.move_to(chosen[0], "hand")
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "MarkerToWR":
        # 费用：このカードの下のマーカーをN枚控え室に置く（311 W82-094 / 556 GBF/S134-065）
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        if ctx.source is None or len(ctx.source.markers or []) < n:
            return rem, False
        for _ in range(n):
            ci = ctx.source.markers.pop(0)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "SendClimaxTriggerIcon":
        # 费用：CX置場のトリガーアイコンが<icon>のCXを1枚控え室に置く（556 GBF/S134-031）
        icon = rest[0] if rest else ""
        pool = [c for c in p.climax_area if icon in (getattr(c.card, "triggers", None) or [])]
        if not pool:
            return rem, False
        ci = pool[0]
        g._remove_from_zone(ci)
        ci.zone = "waitingroom"
        p.waiting_room.append(ci)
        return rem, True
    if op == "RestSelf":
        # 费用：このカードをレストする（506 BD/W125-010 等；_execute_step 已有效果层实现，
        # 此处为 PayCost 前置费用路径）
        if ctx.source is not None:
            ctx.source.state = "rest"
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "SendClimaxNamedMemory":
        # 费用：CX置場の「指定名」を1枚思い出にする（506 BD/W125-078）
        name = " ".join(rest)
        pool = [c for c in p.climax_area
                if name and (name == c.card.name or name in (c.card.name or ""))]
        if not pool:
            return rem, False
        ci = pool[0]
        g._remove_from_zone(ci)
        ci.zone = "memory"
        p.memory.append(ci)
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "RevealHandNamedLevelMatch":
        # 费用：手札のレベル置場のキャラと同じカード名のキャラを1枚公開する（506 BD/W125-071/074/095）
        lv_names = {re.sub(r"\s+", "", c.card.name or "") for c in p.level}
        pool = [c for c in p.hand
                if re.sub(r"\s+", "", c.card.name or "") in lv_names]
        if not pool:
            return rem, False
        ci = pool[0]
        g.log(f"    [展示] {p.name} 展示手牌：{ci.card.name}（共鳴）")
        _show_flipped(ctx, f"{p.name} 展示 {ci.card.name}（共鳴）", [ci])
        return rem, True
    if op == "RevealHandTraitToDeckBottom":
        # 费用：手札の《X》のキャラを1枚公開し、山札の下に置く（556 GBF/S134-046）
        trait = rest[0] if rest else ""
        pool = [c for c in p.hand if _trait_has(c, trait)]
        if not pool:
            return rem, False
        ci = pool[0]
        g.log(f"    [展示] {p.name} 展示手牌：{ci.card.name}（{trait}）")
        _show_flipped(ctx, f"{p.name} 展示 {ci.card.name}", [ci])
        g._remove_from_zone(ci)
        ci.zone = "deck"
        p.deck.insert(0, ci)
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "WRTraitsToDeck":
        # 费用：控え室の《A》か《B》のキャラをN枚山札に戻し、シャッフル（382 BD/W95-020）
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        cond = " ".join(_cost_filters(rest[1:]))
        pool = [c for c in p.waiting_room if not cond or _eval(ctx, cond, that=c)]
        if len(pool) < n:
            return rem, False
        chosen = _choose_cards(ctx, pool, n, n, prompt="支付费用：选择要洗回卡组的休息室卡")
        if len(chosen) < n:
            return rem, False
        for ci in chosen:
            p.waiting_room.remove(ci)
            ci._encore_offer = False
            ci.zone = "deck"
            p.deck.append(ci)
        g.shuffle(p)
        return rem, True
    if op == "DeckTopToClock":
        # 费用：山札の上から1枚をクロック置場に置く（440 BD/WE42-006 等）
        # 绕过归零即刷 hook：时钟进卡后统一仲裁「升级（时钟7张）×刷新」顺序
        _ensure_deck(p, 1)            # [JP351] 牌库空先刷新（罚血卡照旧由 do_refresh 处理）
        if not p.deck:
            return rem, False
        ci = list.pop(p.deck)
        ci.zone = "clock"
        p.clock.append(ci)
        g._arbitrate_clock_level_refresh(p)
        return rem, True
    if op == "DeckTopToClockBottom":
        # 费用：山札の上から1枚をクロック置場の下に置く（440 BD/WE42-051b）
        _ensure_deck(p, 1)            # [JP351] 牌库空先刷新（同 DeckTopToClock）
        if not p.deck:
            return rem, False
        ci = list.pop(p.deck)      # 绕过归零 hook：时钟进卡后仲裁 升级×刷新 顺序
        ci.zone = "clock"
        p.clock.insert(0, ci)
        g._arbitrate_clock_level_refresh(p)
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "WRNamedToClock":
        # 费用：控え室の「名」を1枚クロック置場に置く（440 BD/WE42-043）
        name = re.sub(r"\s+", "", " ".join(rest))
        pool = [c for c in p.waiting_room
                if name and (re.sub(r"\s+", "", c.card.name or "") == name)]
        if not pool:
            return rem, False
        ci = pool[0]
        p.waiting_room.remove(ci)
        ci._encore_offer = False
        ci.zone = "clock"
        p.clock.append(ci)
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "WRTraitsToClockBottom":
        # 费用：控え室の《A》か《B》のキャラをN枚クロック置場の下に置く（440 BD/WE42-050 加速）
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        cond = " ".join(_cost_filters(rest[1:]))
        pool = [c for c in p.waiting_room if not cond or _eval(ctx, cond, that=c)]
        if len(pool) < n:
            return rem, False
        chosen = _choose_cards(ctx, pool, n, n, prompt="支付费用：选择要放到时钟底部的休息室卡")
        if len(chosen) < n:
            return rem, False
        for ci in chosen:
            p.waiting_room.remove(ci)
            ci._encore_offer = False
            ci.zone = "clock"
            p.clock.insert(0, ci)
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "RestNamedStanding":
        # 费用：他のあなたのスタンドしているカード名に「A」か「B」か「C」を含むキャラを1枚レストする（311 W82-081）
        names = " ".join(rest).split("|")
        pool = [c for c in p.all_stage_chars()
                if c is not ctx.source and c.state == "stand"
                and any(nm and nm in (c.card.name or "") for nm in names)]
        if not pool:
            return rem, False
        chosen = _choose_cards(ctx, pool, 1, 1,
                               prompt="支付费用：选择要横置的其他己方角色") if pool else []
        if not chosen:
            return rem, False
        chosen[0].state = "rest"
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "RestTrait":
        # 费用：あなたの《X》のキャラをN枚レストする（548 W137-009）
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        cond = " ".join(_cost_filters(rest[1:]))
        pool = [c for c in p.all_stage_chars()
                if c is not ctx.source and (not cond or _eval(ctx, cond, that=c))]
        if len(pool) < n:
            return rem, False
        chosen = _choose_cards(ctx, pool, n, n,
                               prompt="支付费用：选择要横置的己方角色") if pool else []
        if len(chosen) < n:
            return rem, False
        for ci in chosen:
            ci.state = "rest"
        return rem, True
    if op in ("SendSelfDeckBottom", "SendStandingSelfDeckBottom"):
        # 费用：このカードを山札の下に置く（548 W137-057）
        #   [JP348c] `SendStandingSelfDeckBottom`＝原文带「【スタンド】しているこのカードを
        #   山札の下に置く」的 4 卡（NIK/S135-056 等）⇒ 非站姿/离场不可付。
        if ctx.source is None:
            return rem, False
        if op == "SendStandingSelfDeckBottom" and (
                ctx.source.zone != "stage"
                or getattr(ctx.source, "state", "") != "stand"):
            return rem, False
        g._remove_from_zone(ctx.source)
        ctx.source.zone = "deck"
        p.deck.insert(0, ctx.source)
        return rem, True
    if op == "ClimaxZoneToWR":
        # 费用：あなたのCX置場のCXを1枚控え室に置く（548 W137-080/082）
        if not p.climax_area:
            return rem, False
        chosen = _choose_cards(ctx, list(p.climax_area), 1, 1,
                               prompt="支付费用：选择CX区要送入休息室的CX") if p.climax_area else []
        if not chosen:
            return rem, False
        ci = chosen[0]
        p.climax_area.remove(ci)
        ci.zone = "waitingroom"
        p.waiting_room.append(ci)
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "SelfToMarkerNamedFront":
        # 费用：このカードを表向きで他のあなたの前列の「名」のマーカーにする（541 ALL/S127-031 等）
        nm = " ".join(rest)
        if ctx.source is None:
            return rem, False
        tgt = None
        for pos in (0, 1, 2):
            c = p.stage.get(pos)
            if c is not None and c is not ctx.source and _nm(c.card.name) == _nm(nm):
                tgt = c
                break
        if tgt is None:
            return rem, False
        g._remove_from_zone(ctx.source)
        ctx.source.zone = "marker"
        tgt.markers.append(ctx.source)
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "SendStageCharDeckBottom":
        # 费用：他のあなたの舞台のキャラを1枚山札の下に置く（541 ALL/S127-012）
        pool = [c for c in p.all_stage_chars() if c is not ctx.source]
        if not pool:
            return rem, False
        chosen = _choose_cards(ctx, pool, 1, 1,
                               prompt="支付费用：选择要送入牌库底的己方舞台角色") if pool else []
        if not chosen:
            return rem, False
        ci = chosen[0]
        g._remove_from_zone(ci)
        ci.zone = "deck"
        p.deck.insert(0, ci)
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "MoveMarkersFromNamedToSelf":
        # 费用：他の前列のマーカーを持つ「名」1枚とそのマーカーすべてをこのカードの下に表向きで移す（541 ALL/S127-079）
        nm = " ".join(rest)
        if ctx.source is None:
            return rem, False
        tgt = None
        for pos in (0, 1, 2):
            c = p.stage.get(pos)
            if c is not None and c is not ctx.source and _nm(c.card.name) == _nm(nm) and c.markers:
                tgt = c
                break
        if tgt is None:
            return rem, False
        for mk in list(tgt.markers):
            tgt.markers.remove(mk)
            mk.zone = "marker"
            mk.face_down = False
            ctx.source.markers.append(mk)
        return rem, True
    if op == "SendHandToClock":
        # 费用：手牌中符合条件 N 张放时钟区（手札の<特征>のキャラをN枚クロック置場に置く）
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        cond = " ".join(_cost_filters(rest[1:]))
        cards = [c for c in p.hand if not cond or _eval(ctx, cond, that=c)]
        if len(cards) < n:
            return rem, False
        chosen = _choose_cards(ctx, cards, n, n, prompt="支付费用：选择要放入时钟区的手牌") if cards else []
        if len(chosen) < n:
            return rem, False
        for ci in chosen:
            g.move_to(ci, "clock")
        g.check_level_up(p)
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "SelfAsMarkerUnderNameContains":
        # 費用：このカードをカード名に「X」を含むキャラの下にマーカーとして表向きに置く
        # （KJ8/S123-048；source 自身离开舞台成为该角色的表向标记）
        name = " ".join(rest).strip()
        if ctx.source is None:
            return rem, False
        pool = [c for c in p.all_stage_chars()
                if name and name in (c.card.name or "") and c is not ctx.source]
        if not pool:
            return rem, False
        host = pool[0]
        if len(pool) > 1 and ctx.controller is not None:
            picked = _choose_cards(ctx, pool, 1, 1,
                                   prompt="支付费用：选择放置标记的角色")
            if picked:
                host = picked[0]
        g._remove_from_zone(ctx.source)
        ctx.source.zone = "marker"
        ctx.source.face_down = False
        host.markers.append(ctx.source)
        g.log(f"    [费用] {ctx.source.card.name} 成为 {host.card.name} 的表向标记")
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "SendHandToClockBottom":
        # 費用：手札を1枚クロック置場の下に置く（AMG/W121-060；clock index 0 = 底部）
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        cards = [c for c in p.hand]
        if len(cards) < n:
            return rem, False
        chosen = _choose_cards(ctx, cards, n, n,
                               prompt="支付费用：选择要放入时钟区底部的手牌") if cards else []
        if len(chosen) < n:
            return rem, False
        for ci in chosen:
            g._remove_from_zone(ci)
            ci.zone = "clock"
            p.clock.insert(0, ci)      # 底部（最早放入端）
        g.check_level_up(p)
        return rem, True
    if op == "HandClock":
        # 费用：手牌 1 张放时钟区（EN 卡 "PayCost HandClock Any" 等）
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        cond = " ".join(rest)
        if cond == "Any" or (rest and rest[0].isdigit()):
            cond = ""
        cards = [c for c in p.hand if not cond or _eval(ctx, cond, that=c)]
        if len(cards) < n:
            return rem, False
        chosen = _choose_cards(ctx, cards, n, n,
                               prompt="支付费用：选择要放入时钟区的手牌") if cards else []
        if len(chosen) < n:
            return rem, False
        for ci in chosen:
            g.move_to(ci, "clock")
        g.check_level_up(p)
        # 注意：OnClockFromHand（あなたのクロックフェイズ中…置かれた時）只由规则
        # 时钟操作触发（battle._clock_phase 广播）；效果/费用把卡放时钟不触发。
        return rem, True
    if op == "HandNamedToMemory":
        # 费用：手札の「名」を1枚思い出にする（OVL/S99-091 等）
        nm = re.sub(r"\s+", "", " ".join(rest))
        cards = [c for c in p.hand
                 if nm and (re.sub(r"\s+", "", c.card.name or "") == nm
                            or any(re.sub(r"\s+", "", a or "") == nm
                                   for a in getattr(c.card, "aliases", [])))]
        if not cards:
            return rem, False
        chosen = _choose_cards(ctx, cards, 1, 1,
                               prompt="支付费用：选择要送入回忆区的手牌指定名卡") if cards else []
        if not chosen:
            return rem, False
        g.move_to(chosen[0], "memory")
        return rem, True
    if op == "WRCXToMemory":
        # [JP402/JP408] 费用：自分の控え室のCXを N 枚思い出にする
        #   （N 缺省 1：`OS08/R08-047`／`-047S`；`OS10/R10-096`／`-096S` 为 2 枚，由
        #   JP408 的复合费用规则传入 `["WRCXToMemory", "2"]`）。
        #   与同族一致**不加** `_pay_extra_feasible` 预检（该族本就靠此处返回 False 兜底）。
        _n = int(rest[0]) if rest and str(rest[0]).isdigit() else 1
        cards = [c for c in p.waiting_room if getattr(c.card, "is_climax", False)]
        if len(cards) < _n:
            return rem, False
        chosen = _choose_cards(ctx, cards, _n, _n,
                               prompt="支付费用：选择要送入回忆区的控室 CX") if cards else []
        if len(chosen) < _n:
            return rem, False
        for _ci in chosen:
            g.move_to(_ci, "memory")
        return rem, True
    if op == "SendStageCharToClock":
        # [JP403] 费用：他のあなたの舞台のキャラを1枚クロックにする（OS08/R08-010/-010S）
        #   选池照同族 `SendStageChar`（排除源卡 + `_cost_filters` 条件），
        #   落点照 `SendHandToClock`（`g.move_to(ci, "clock")` + 时钟增加后 `g.check_level_up(p)`）。
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        cond = " ".join(_cost_filters(rest[1:]))
        pool = [c for c in p.all_stage_chars() if c is not ctx.source
                and (not cond or _eval(ctx, cond, that=c))]
        if len(pool) < n:
            return rem, False
        chosen = _choose_cards(ctx, pool, n, n,
                               prompt="支付费用：选择要放入时钟区的舞台角色") if pool else []
        if len(chosen) < n:
            return rem, False
        for ci in chosen:
            g.move_to(ci, "clock")
        g.check_level_up(p)
        return rem, True
    if op == "HandTraitCharToMemory":
        # 费用：手札の《X》のキャラを1枚思い出にする（KMS/W133-043/043S/063/063S）
        tr = " ".join(rest).strip()
        cards = [c for c in p.hand
                 if tr and getattr(c.card, "is_character", False)
                 and _trait_has(c, tr)]
        if not cards:
            return rem, False
        chosen = _choose_cards(ctx, cards, 1, 1,
                               prompt="支付费用：选择要送入回忆区的手牌特征角色") if cards else []
        if not chosen:
            return rem, False
        g.move_to(chosen[0], "memory")
        return rem, True
    if op == "SendOppStageAbilityCharToMemory":
        # [JP588b] 费用：他のあなたの舞台の『回想』を持つキャラを1枚思い出にする
        _sub = " ".join(rest).strip() or "HasAbility 回想"
        _pool = [c for c in p.all_stage_chars()
                 if c is not ctx.source and _eval(ctx, _sub, that=c)]
        if not _pool:
            return rem, False
        _chosen = _choose_cards(ctx, _pool, 1, 1,
                                prompt="支付费用：选择要送入回忆区的『回想』持有角色")
        if not _chosen:
            return rem, False
        for _ci in _chosen:
            _move(ctx, _ci, "memory")
        return rem, True
    if op == "SendOppStageStandingTraitCharToMemory":
        # [NIK-31] 费用：他のあなたの舞台の【スタンド】している《X》のキャラを1枚思い出にする
        # （NIK/S135-067；镜像 SendStageStandingTraitCharToWR，只改目的地 waitingroom -> memory）
        tr = " ".join(rest).strip()
        pool = [c for c in p.all_stage_chars()
                if c is not ctx.source and c.state == "stand"
                and tr and _trait_has(c, tr)]
        if not pool:
            return rem, False
        chosen = _choose_cards(ctx, pool, 1, 1,
                               prompt="支付费用：选择要送入回忆区的站姿特征舞台角色") if pool else []
        if not chosen:
            return rem, False
        for ci in chosen:
            _move(ctx, ci, "memory")
        return rem, True
    if op == "SendStageStandingTraitCharToWR":
        # 费用：他のあなたの舞台の【スタンド】している《X》のキャラを1枚控え室に置く
        # （KMS/W133-067/067S）
        tr = " ".join(rest).strip()
        pool = [c for c in p.all_stage_chars()
                if c is not ctx.source and c.state == "stand"
                and tr and _trait_has(c, tr)]
        if not pool:
            return rem, False
        chosen = _choose_cards(ctx, pool, 1, 1,
                               prompt="支付费用：选择要送入休息室的站姿特征舞台角色") if pool else []
        if not chosen:
            return rem, False
        for ci in chosen:
            _move(ctx, ci, "waitingroom")
        return rem, True
    if op == "FlipSelfFaceDown":
        # 费用：表向きのこのカードを裏向きにする
        if ctx.source is not None:
            ctx.source.face_down = True
        return rem, True
    if op == "FlipLevelFaceDown":
        # 费用：あなたのレベル置場の表向きのカードをN枚裏向きにする（ISC/S110-073/109、UMA/W134-056 等经验系）
        nn = int(rest[0]) if rest and str(rest[0]).isdigit() else 1
        pool = [ci for ci in getattr(p, "level", []) or []
                if not getattr(ci, "face_down", False)]
        if len(pool) < nn:
            return rem, False
        chosen = _choose_cards(ctx, pool, nn, nn, prompt="支付费用：选择等级区表向き卡翻为裏向き")
        if len(chosen) < nn:
            return rem, False
        for c in chosen:
            c.face_down = True
        return rem, True
    if op == "FlipMemoryFaceDown":
        # [JP361] 費用：あなたの思い出置場の表向きの《X》のキャラを1枚裏向きにする（`OS12/R12-002`
        #   族 3 段）——与上行 `FlipLevelFaceDown` 同构，只是 zone 换成**回忆区**、且带**特征筛选**
        #   （tokens = ["FlipMemoryFaceDown", <trait>]；无特征时收全部表向き卡）。
        _tr = " ".join(str(x) for x in (rest or [])).strip()
        pool = [ci for ci in (getattr(p, "memory", []) or [])
                if not getattr(ci, "face_down", False)
                and (not _tr or _tr in (getattr(ci.card, "traits", None) or []))]
        if not pool:
            return rem, False
        chosen = _choose_cards(ctx, pool, 1, 1, prompt="支付费用：选择回忆区表向き卡翻为裏向き")
        if len(chosen) < 1:
            return rem, False
        chosen[0].face_down = True
        return rem, True
    if op == "RemoveMarkers":
        # 费用：あなたの「名」1枚の下のマーカーをN枚控え室に置く
        # （__self__ = 效果源卡自身：このカードの下のマーカーをN枚控え室に置く）
        # [P3f] 名称可含空格（「冒険者（最弱職） カズマ」等）：末位为数字时视为枚数，
        #   其余 tokens 合并为名（旧形 <name> <n> / <name> 完全兼容）
        if len(rest) > 1 and rest[-1].isdigit():
            name = " ".join(rest[:-1])
            n = int(rest[-1])
        else:
            name = rest[0] if rest else ""
            n = int(rest[1]) if len(rest) > 1 and rest[1].isdigit() else 1
        if name == "__self__":
            holders = [ctx.source] if ctx.source is not None else []
        else:
            holders = [ci for ci in p.all_stage_chars()
                       if _nm(ci.card.name) == _nm(name) or name in getattr(ci.card, "aliases", [])]
        removed = 0
        for h in holders:
            while h.markers and removed < n:
                mk = h.markers.pop(0)
                g._remove_from_zone(mk)
                mk.zone = "waitingroom"
                p.waiting_room.append(mk)
                removed += 1
        if removed < n:
            return rem, False
        return rem, True
    if op == "SendHandToStock":
        # 费用：手牌 N 张放库存（手札をN枚ストック置場に置く）
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        if len(p.hand) < n:
            return rem, False
        chosen = _choose_cards(ctx, list(p.hand), n, n, prompt="支付费用：选择要放入库存的手牌") if p.hand else []
        if len(chosen) < n:
            return rem, False
        for ci in chosen:
            g.move_to(ci, "stock")
        return rem, True
    # [AUD-7] 无任何卡池产出（日文 16466 / 中文 50360 张均未用）且引擎其它处无引用 —— 预留实现或候选清理；详见 ENGINE_REDUNDANT.md
    if op == "ReturnFromWRToDeck":
        # 費用：あなたの控え室の(《X》の)キャラをN枚山札に戻し、その山札をシャッフルする
        # args: <n> [<cond>] [Shuffle]（特征限定/洗牌为可选尾参，BD/W73-071 等）
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        cond = ""
        shuffle = False
        for tok in rest[1:]:
            if tok == "Shuffle":
                shuffle = True
            elif not cond:
                cond = tok
            else:
                cond = cond + " " + tok
        pool = [c for c in p.waiting_room
                if not cond or _eval(ctx, cond, that=c)]
        if len(pool) < n:
            return rem, False
        chosen = _choose_cards(ctx, pool, n, n, prompt="支付费用：选择要放回卡组的休息室卡牌")
        if len(chosen) < n:
            return rem, False
        for ci in chosen:
            g._remove_from_zone(ci)
            ci.zone = "deck"
            p.deck.append(ci)
        if shuffle:
            g.shuffle(p)
        return rem, True
    if op == "RevealHandNamed":
        # 共鳴等：展示手牌中指定名的卡（公开后返回手牌，不移动）
        # 双名公开（"A||B"：任一命中即可，KJ8/S123-T10）
        name = " ".join(rest)
        names = [n for n in name.split("||") if n] or [name]
        cards = [c for c in p.hand
                 if any(_nm(c.card.name) == _nm(n) or n in getattr(c.card, "aliases", [])
                        for n in names)]
        if not cards:
            return rem, False
        ci = cards[0]
        g.log(f"    [展示] {p.name} 展示手牌：{ci.card.name}（共鳴）")
        _show_flipped(ctx, f"{p.name} 展示 {ci.card.name}（共鳴）", [ci])
        # 共鳴を使った時：展示指定名卡 = 共鳴费用支付成功 → 广播（场上己方
        # OnUseResonance 响应能力触发；事件型/能力费用型共鳴都经此费用段）
        try:
            from .abilities import trigger_auto as _ta_res
            _ta_res(g, p, "OnUseResonance")
        except Exception:
            pass
        return rem, True
    if op == "RevealHandNamedToStock":
        # 費用：手札の「指定名」を1枚公開し、ストック置場に置く（BD/WE35-02 CXコンボ）
        name = " ".join(rest)
        cards = [c for c in p.hand
                 if _nm(c.card.name) == _nm(name) or name in getattr(c.card, "aliases", [])]
        if not cards:
            return rem, False
        ci = cards[0]
        g.log(f"    [展示] {p.name} 展示手牌 {ci.card.name} 并放入库存")
        _show_flipped(ctx, f"{p.name} 展示 {ci.card.name}（放库存）", [ci])
        g.move_to(ci, "stock")
        return rem, True
    if op == "SendFromWaitingRoomToBottom":
        # SendFromWaitingRoomToBottom <n> <zone> <cond>
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        zone = rest[1] if len(rest) > 1 else "Clock"
        cond = " ".join(rest[2:])
        cards = [c for c in p.waiting_room if not cond or _eval(ctx, cond, that=c)]
        if len(cards) < n:
            return rem, False
        chosen = _choose_cards(ctx, cards, n, n, prompt="支付费用：从等待室选择卡牌")
        if len(chosen) < n:
            return rem, False
        zl = zone.lower()
        for ci in chosen:
            g._remove_from_zone(ci)
            ci.zone = zl
            # "bottom" = insert at index 0 of the zone list
            getattr(p, "waiting_room" if zl == "waitingroom" else zl).insert(0, ci)
        # inserting into the clock can push it to 7 -> rule level-up check
        # (e.g. First Taste, Makima's cost puts a waiting-room card on the
        # bottom of the clock)
        if zl == "clock":
            g.check_level_up(p)
        return rem, True
    if op == "SendClimax":
        # SendClimax <zone>: send the climax from the climax area to a zone (cost)
        zone = rest[0] if rest else "WaitingRoom"
        if p.climax_area:
            ci = p.climax_area[-1]
            _move(ctx, ci, zone)
            return rem, True
        return rem, False
    if op == "SendClimaxNamedWR":
        # [NIK135b] 费用：CX置場の「名」を1枚控え室に置く（按名匹配）。
        #   原先费用短语抓了卡名却只生成 `SendClimax WaitingRoom`（送 CX 区最后一张）
        #   ⇒ **任何 CX 都能付这笔费用**：解析成功但语义错（池内 127 处费用句、55 个不同卡名，
        #   如 NIK/S135-032 的「ICE DRAGON SAGA」）。
        #   args 由 `_pay_cost_segment` 按「下一个已知费用 op」切分 ⇒ rest 只含卡名。
        name = re.sub(r"\s+", "", " ".join(rest))
        if not name:
            return rem, False
        for ci in list(p.climax_area or []):
            if re.sub(r"\s+", "", (ci.card.name or "")) == name:
                _move(ctx, ci, "WaitingRoom")
                return rem, True
        return rem, False
    if op == "Declare":
        # [JP242] 費用：『…』と宣言する（VA/WPR-P06）。宣言本身**不消耗任何资源**，
        #   只需记录（日志 + `ctx.declared_text`）⇒ 费用恒成立。
        #   注意：效果句『…』と宣言してよい 由 `EffectNote` 处理（另一路径），此处只服务费用段。
        _txt = " ".join(rest)
        try:
            ctx.declared_text = _txt
            g.log(f"    [宣言] {p.name}：『{_txt}』")
        except Exception:                                                    # noqa: BLE001
            pass
        return rem, True
    if op == "CXZoneNamedToWR":
        # 費用：あなたのCX置場の「名」を1枚控え室に置く（UMA/W119-090 等）
        name = re.sub(r"\s+", "", " ".join(rest))
        if p.climax_area:
            ci = p.climax_area[-1]
            nm = re.sub(r"\s+", "", (ci.card.name or ""))
            if name and nm == name:
                _move(ctx, ci, "WaitingRoom")
                return rem, True
        return rem, False
    if op == "DeckTopMillTrackLevel":
        # 費用：山札上1枚→控え室、そのレベルを ctx.cost_mill_level に記録（UMA/W119-018 等）
        if not p.deck:
            g.do_refresh(p)
        if p.deck:
            ci = p.deck.pop()
            ctx.cost_mill_level = effective_card_level(ci.card)
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
            return rem, True
        return rem, False
    if op == "Send":
        # Send <n> <zone> <cond>  (characters from own stage to a zone)
        n = int(rest[0]) if rest and rest[0].isdigit() else 1
        zone = rest[1] if len(rest) > 1 else "WaitingRoom"
        cond = " ".join(rest[2:])
        pool = [c for c in p.all_stage_chars() if c is not ctx.source
                and (not cond or _eval(ctx, cond, that=c))]
        if len(pool) < n:
            return rem, False
        chosen = _choose_cards(ctx, pool, n, n, prompt="支付费用：选择要送入目标区的角色")
        if len(chosen) < n:
            return rem, False
        for ci in chosen:
            _move(ctx, ci, zone)
        return rem, True
    if op == "StockTopToClock":
        # 費用：ストックの上から1枚をクロック置場に置く（库存顶1张→时钟）
        if not p.stock:
            return rem, False
        ci = p.stock.pop()
        ci.zone = "clock"
        p.clock.append(ci)
        g.check_level_up(p)          # 时钟区 7 张先升级
        return rem, True
    if op == "StockBottomToWR":
        # 費用：ストックの下から1枚を、控え室に置く（库存底1张→休息室）
        if not p.stock:
            return rem, False
        ci = p.stock.pop(0)
        ci.zone = "waitingroom"
        p.waiting_room.append(ci)
        ctx.game.log(f"    [移动] {ci.card.name}: stock -> waitingroom（支付费用）")
        return rem, True
    if op in ("LevelZoneCharToWR", "RestNamedAndSelf", "RestOtherAndSelf",
              "SendNamedAndSelfMemory"):
        # 費用：主分发已实现的复合费用 op，直接转发执行（若无法执行则视为未支付）
        if op == "LevelZoneCharToWR" and not p.level:
            return rem, False
        if op == "RestNamedAndSelf" and ctx.source is None:
            return rem, False
        if op == "RestOtherAndSelf" and ctx.source is None:
            return rem, False
        if op == "SendNamedAndSelfMemory" and ctx.source is None:
            return rem, False
        from .effects import _execute_step as _es
        _es(ctx, Step(op, rest), 0)
        return rem, True
    if op == "SendFromWRBottomAndRestSelf":
        # 費用：あなたの控え室の《X》のキャラを1枚クロック置場の下に置き、このカードをレストする
        cond = " ".join(rest)
        cands = [ci for ci in p.waiting_room if not cond or _eval(ctx, cond, that=ci)]
        if not cands or ctx.source is None:
            return rem, False
        picked = _choose_cards(ctx, cands, 1, 1, prompt="选择要放入时钟底的休息室角色")
        if not picked:
            return rem, False
        ci = picked[0]
        p.waiting_room.remove(ci)
        ci._encore_offer = False
        ci.zone = "clock"
        p.clock.insert(0, ci)      # 时钟底
        g.check_level_up(p)
        ctx.source.state = "rest"
        return rem, True
    if op == "WRNameToDeckBottomRestSelf":
        # 費用：あなたの控え室の「名」を1枚山札の下に置き、このカードをレストする（BD/W54-071 等）
        name = " ".join(rest)
        cands = [ci for ci in p.waiting_room
                 if (ci.card.name or "") == name
                 or any((a or "") == name for a in getattr(ci.card, "aliases", []))]
        if not cands or ctx.source is None:
            return rem, False
        picked = _choose_cards(ctx, cands, 1, 1, prompt="选择要放回牌库底的休息室卡")
        if not picked:
            return rem, False
        ci = picked[0]
        p.waiting_room.remove(ci)
        ci._encore_offer = False
        ci.zone = "deck"
        p.deck.insert(0, ci)       # 牌库底
        ctx.source.state = "rest"
        return rem, True
    if op == "WRCharToLevel":
        # 費用：あなたの控え室の《X》のキャラを1枚レベル置場に置く（SBY/W114-028 経験費用）
        cond = " ".join(rest)
        cands = [ci for ci in p.waiting_room
                 if ci is not ctx.source and (not cond or _eval(ctx, cond, that=ci))]
        if not cands:
            return rem, False
        picked = _choose_cards(ctx, cands, 1, 1,
                               prompt="选择要放入等级区的休息室角色") if cands else []
        if not picked:
            return rem, False
        g.move_to(picked[0], "level")
        return rem, True
    # unknown extra cost: skip body (cannot confirm)
    return rem, False


def _pay_done_go(ctx: EffectContext, st: Step, depth: int):
    """PayCost 全部费用支付成功后的统一出口：加速费用（能力 tag Accel）支付完成 →
    广播 OnUseAccel（あなたが『加速』を使った時 响应）；随后执行效果体。
    （主分支与 _pay_cost_special 的成功路径都经此）"""
    _ab = getattr(ctx, "current_ab", None)
    if _ab is not None and "Accel" in (getattr(_ab, "tags", None) or []):
        try:
            from .abilities import trigger_auto as _ta_acc
            _ta_acc(ctx.game, ctx.player, "OnUseAccel")
        except Exception:
            pass
    # チェンジ（【自】チェンジ CX フェイズ换装）费用付清 → 广播 OnUseChange
    # （「あなたが『チェンジ』を使った時」响应：ISC/S110-055/085、RZ/S55-029）
    if _ab is not None and "Change" in (getattr(_ab, "tags", None) or []):
        try:
            from .abilities import trigger_auto as _ta_chg
            _ta_chg(ctx.game, ctx.player, "OnUseChange")
        except Exception:
            pass
    execute(ctx, st.children, depth + 1)


def _pay_cost_special(ctx: EffectContext, st: Step, args: List[str], depth: int):
    g = ctx.game
    p = ctx.player
    ctrl = ctx.controller
    kind = args[0]
    rest = args[1:]

    def done():
        """费用段全部支付成功后的统一出口：加速 tag 判定与执行收归 _pay_done_go，
        并置 cost_paid（供 use_mode（ターンN）计数与后续门控）。"""
        ctx.cost_paid = True
        _pay_done_go(ctx, st, depth)
    # split extra segments: 'Discard 1 IsClimax &&& Send 1 WaitingRoom Other' etc.
    def split_segments(toks):
        segs = [[]]
        for t in toks:
            if t in ("&&&", "&&", "||"):
                segs.append([])
            else:
                segs[-1].append(t)
        return [s for s in segs if s]

    if kind == "Discard":
        segs = split_segments(rest)
        seg0 = segs[0] if segs else []
        n = int(seg0[0]) if seg0 and seg0[0].isdigit() else 1
        # 平铺组合费用（['Discard','2','HasTrait X','SendSelf'] 等，TAL/S126-045）：
        # 后续费用 op（SendSelf/SendStandingSelf/RestSelf/Clock…）不得并入弃牌条件
        cond_end = len(seg0)
        for _i in range(1, len(seg0)):
            if seg0[_i] in _COST_OPS:
                cond_end = _i
                break
        cond = " ".join(_cost_filters(seg0[1:cond_end]))
        if cond_end < len(seg0):
            segs = [seg0[:cond_end], seg0[cond_end:]] + segs[1:]
        # 費用代用（IMC/WE51-50 北条加蓮 型）——special ルートにも実装（segment 版と同型）
        if n >= 2 and ctx.source is not None:
            mcol = re.match(r"^IsColor\s+([A-Z])$", cond)
            if mcol:
                sub = _find_cost_substitute(
                    p, re.sub(r"\s+", "", ctx.source.card.name or ""),
                    mcol.group(1).upper())
                if sub is not None:
                    use = False
                    ctrl2 = ctrl
                    if ctrl2 is not None and getattr(ctrl2, "is_human", False):
                        aq = getattr(ctrl2, "ask_yes_no", None)
                        if aq is not None:
                            try:
                                use = aq(ctx,
                                         f"支付费用：用手牌的 {sub[0].card.name} 代替 {sub[1]} 张"
                                         f"{'蓝' if mcol.group(1).upper() == 'B' else mcol.group(1).upper()}手牌"
                                         f"（{sub[0].card.name} 送入休息室）？")
                            except Exception:
                                use = False
                    if use:
                        hc = sub[0]
                        g._remove_from_zone(hc)
                        hc.zone = "waitingroom"
                        p.waiting_room.append(hc)
                        g.log(f"    [费用替代] {hc.card.name} 代替 {sub[1]} 张手牌弃置")
                        n -= sub[1]
        desc = _discard_cond_text(cond)
        cards = [c for c in p.hand if not cond or _eval(ctx, cond, that=c)]
        if len(cards) < n:
            return
        # 后续费用段先行预检（站姿送自身 SendStandingSelf 等），避免弃牌后才失败白扣（TAL/S126-045）
        for _seg in segs[1:]:
            if not _pay_extra_feasible(ctx, list(_seg)):
                g.log(f"    [效果] {p.name} 后续费用无法满足（先弃后失败防白扣），效果不发动")
                return
        if n > 0 and getattr(ctrl, "is_human", False) and not _ask(ctx, f"确认丢弃 {n} 张{desc}手牌以支付费用？"):
            g.log(f"    [效果] {p.name} 拒绝支付费用，效果不发动")
            return
        chosen = _choose_cards(
            ctx, cards, n, n,
            prompt=("支付费用：丢弃" + desc + "手牌") if desc else "支付费用：选择要丢弃的卡牌")
        if len(chosen) < n:
            g.log(f"    [效果] {p.name} 未选足费用卡牌，效果不发动")
            return
        _cost_wr_note(ctx, chosen)   # [JP240] 费用送控逐张记录（Discard 走 special 路由，非 _pay_cost_segment）
        for ci in chosen:
            g.move_to(ci, "waitingroom")
        # process any following cost segments (e.g. Send 1 WaitingRoom Other);
        # a segment may itself carry trailing ops (FlipLevelFaceDown RestSelf) -
        # keep consuming rem until empty (ISC/S110-109 etc.)
        if len(segs) > 1:
            for seg in segs[1:]:
                rem, ok = _pay_cost_segment(ctx, seg)
                while rem and ok:
                    rem, ok = _pay_cost_segment(ctx, rem)
                if not ok:
                    g.log(f"    [效果] {p.name} 后续费用无法支付，效果不发动")
                    return
        done()
    elif kind == "Clock":
        # put top of deck into clock as cost
        if getattr(ctrl, "is_human", False) and not _ask(ctx, "确认将牌库顶1张放入时钟以支付费用？"):
            g.log(f"    [效果] {p.name} 拒绝支付费用，效果不发动")
            return
        if not p.deck:
            g.do_refresh(p)
        if p.deck:
            ci = p.deck.pop()
            ci.zone = "clock"
            p.clock.append(ci)
            g.check_level_up(p)          # 时计区 7 张先升级
            done()
    elif kind == "Send":
        # Send <n> <zone> <cond>: send n own stage characters to a zone
        rem, ok = _pay_cost_segment(ctx, args)
        if ok:
            done()
    elif kind == "SendClimax":
        # SendClimax <zone>: send the climax from the climax area to a zone (cost)
        zone = rest[0] if rest else "WaitingRoom"
        if getattr(ctrl, "is_human", False) and not _ask(ctx, f"确认将高潮区的高潮送入{zone}以支付费用？"):
            g.log(f"    [效果] {p.name} 拒绝支付费用，效果不发动")
            return
        if p.climax_area:
            ci = p.climax_area[-1]
            _move(ctx, ci, zone)
            done()
    elif kind == "MarkerFromHand":
        # 手札の「名」を1枚このカードの下にマーカーとして表向きに置く（手牌指定名→标记费用）
        name = " ".join(rest)
        cands = [c for c in p.hand if name in (c.card.name, "")]
        if not cands:
            g.log(f"    [效果] {p.name} 手牌没有指定名卡，效果不发动")
            return
        picked = _choose_cards(ctx, cands, 1, 1, prompt="选择要放置为标记的手牌") if cands else []
        if not picked:
            return
        mk = picked[0]
        g._remove_from_zone(mk)
        mk.zone = "marker"
        mk.face_down = False
        if ctx.source is not None:
            ctx.source.markers.append(mk)
        done()
    elif kind == "SendFromWaitingRoomToBottom":
        # handled via segment parser (zone-aware); delegate to it
        rem, ok = _pay_cost_segment(ctx, args)
        if ok:
            done()
    elif kind == "HandClock":
        # 费用：手牌 1 张放时钟区（EN 卡 "PayCost HandClock Any" 等）
        n = 1
        cond = " ".join(rest)
        if cond == "Any" or not cond:
            cond = ""
        cands = [c for c in p.hand if not cond or _eval(ctx, cond, that=c)]
        if len(cands) < n:
            g.log(f"    [效果] {p.name} 手牌不足无法支付费用，效果不发动")
            return
        picked = _choose_cards(ctx, cands, n, n,
                               prompt="支付费用：选择要放入时钟区的手牌") if cands else []
        if len(picked) < n:
            g.log(f"    [效果] {p.name} 未选足费用卡牌，效果不发动")
            return
        for ci in picked:
            g.move_to(ci, "clock")
        g.check_level_up(p)
        done()
    else:
        done()


# ---------------------------------------------------------------------------
# zone helpers
# ---------------------------------------------------------------------------

# 枠位显示名（触发队列弹窗用于区分同名卡；用户裁定写法：前列中央/前列左/后列右…）
SLOT_NAMES = {0: "前列左", 1: "前列中央", 2: "前列右", 3: "后列左", 4: "后列右"}


def slot_label_of(ci) -> str:
    """卡当前枠位的显示名；不在舞台（已退场/再演队列）时用退场前枠位回退。
    求不出返回 ""。"""
    if ci is None:
        return ""
    owner = getattr(ci, "owner", None)
    if owner is not None and getattr(ci, "zone", "") == "stage":
        for pos, c in owner.stage.items():
            if c is ci:
                return SLOT_NAMES.get(pos, "")
    for attr in ("retired_from", "_last_stage_pos"):
        pos = getattr(ci, attr, None)
        if isinstance(pos, int) and pos in SLOT_NAMES:
            return SLOT_NAMES[pos]
    return ""


def _stage_pos_of(player: PlayerState, ci: CardInstance) -> int:
    for pos, c in player.stage.items():
        if c is ci:
            return pos
    return -1


def _all_cards_of(player: PlayerState) -> List[CardInstance]:
    """Every card a player owns in any zone (hand/stage/wr/clock/stock/level/memory/climax)."""
    out = list(player.hand) + list(player.all_stage_chars()) + list(player.waiting_room) \
        + list(player.clock) + list(player.stock) + list(player.level) \
        + list(player.memory) + list(player.climax_area)
    return out


def _move_targets_to_backstage(ctx: EffectContext):
    """RestAndMoveToBackstage：把目标角色移到后排空位（OpenPositionOfBackstage）。"""
    p = ctx.player
    g = ctx.game
    for ci in list(ctx.targets):
        if ci.zone != "stage" or not ci.is_character:
            continue
        open_pos = next((pos for pos in BACK_STAGE if p.stage[pos] is None), None)
        if open_pos is None:
            continue
        for pos, c in list(p.stage.items()):
            if c is ci:
                p.stage[pos] = None
                break
        p.stage[open_pos] = ci
        g.log(f"    [移动] {ci.card.name}: 移到后排位置 {open_pos}")


def _zone_cards(ctx: EffectContext, zone: str) -> List[CardInstance]:
    p = ctx.player
    opp = ctx.game.other(p)
    z = zone.lower()
    if z in ("deck", "hand", "waitingroom", "waiting_room", "clock", "stock", "memory", "level"):
        return list(getattr(p, "waiting_room" if z == "waiting_room" else z.replace("waitingroom", "waiting_room")))
    if z in ("climaxarea", "climax"):
        return list(p.climax_area)
    if z in ("opponentclimax", "opponentclimaxarea"):
        return list(opp.climax_area)
    if z in ("stage", "centerstage", "frontstage", "backstage"):   # 批 FS-2：frontstage ≡ centerstage
        if z == "stage":
            return p.all_stage_chars()
        if z in ("centerstage", "frontstage"):   # 批 FS-2
            return p.center_chars()
        return p.back_chars()
    if z in ("opponentdeck", "opponenthand", "opponentwaitingroom", "opponentclock", "opponentstock", "opponentmemory", "opponentlevel"):
        return list(getattr(opp, "waiting_room" if z == "opponentwaitingroom" else z.replace("opponent", "").replace("waitingroom", "waiting_room")))
    if z == "opponentstage":
        return opp.all_stage_chars()
    if z in ("opponentcenterstage", "opponentcenter"):
        return opp.center_chars()
    if z == "opponentbackstage":
        return opp.back_chars()
    if z == "marker":
        # markers under the source card (e.g. Future Demon under Career Aki)
        return list(ctx.source.markers) if ctx.source is not None else []
    if z in ("scryarea", "scry"):
        # 预知/检视区：当前翻开的卡（peeked）
        return list(getattr(ctx, "peeked", []))
    if z == "opponentscryarea":
        return list(getattr(ctx, "peeked", []))
    if z in ("revealed", "opponentrevealed"):
        return list(getattr(ctx, "peeked", []))
    if z == "middlcenterstage" or z == "middlecenterstage":
        return [p.stage[1]] if p.stage[1] is not None else []
    if z == "opponentmiddlecenterstage":
        return [opp.stage[1]] if opp.stage[1] is not None else []
    if z in ("leftcenterstage", "rightcenterstage"):
        idx = 0 if z == "leftcenterstage" else 2
        return [p.stage[idx]] if p.stage[idx] is not None else []
    if z == "facing":
        # 面对源卡位的对方角色
        if ctx.source is not None and ctx.source.zone == "stage":
            pos = _stage_pos_of(p, ctx.source)
            if pos in (0, 1, 2):
                f = opp.stage[FACING[pos]]
                return [f] if f is not None else []
        return []
    if z == "anystage":
        return p.all_stage_chars() + opp.all_stage_chars()
    if z in ("bottomofstock", "bottomstock"):
        return list(p.stock)
    if z == "allmarkers":
        out = []
        for c in p.all_stage_chars():
            out.extend(c.markers)
        return out
    if z in ("inbattle", "anyinbattle"):
        out = []
        for c in (p.all_stage_chars() + opp.all_stage_chars()):
            if c.battle_opponent is not None:
                out.append(c)
        return out
    return []


def _all_player_cards(p) -> list:
    """玩家全部区域（牌库/手牌/休息室/时钟/回忆/等级/库存/高潮区/舞台）的卡实例——
    「すべての領域」类效果（icon 授予等）的目标池。"""
    out = []
    for lst in (getattr(p, "deck", None) or [], getattr(p, "hand", None) or [],
                getattr(p, "waiting_room", None) or [], getattr(p, "clock", None) or [],
                getattr(p, "memory", None) or [], getattr(p, "level", None) or [],
                getattr(p, "stock", None) or [], getattr(p, "climax_area", None) or []):
        out.extend(lst)
    out.extend(c for c in (getattr(p, "stage", None) or {}).values() if c is not None)
    return out


def _icons_of(ci) -> list:
    """卡当前拥有的触发图标：卡面 triggers + 效果授予（extra_triggers）+ cont 区域授予
    （_cont_icons——refresh_continuous 每回合按 AllZones* 源重算）。所有读取点统一走此。"""
    base = list(getattr(ci.card, "triggers", None) or [])
    ext = list(getattr(ci, "extra_triggers", None) or [])
    cicons = list(getattr(ci, "_cont_icons", None) or [])
    return base + ext + cicons


_ICON_TOKENS = ("treasure", "salvage", "standby", "choice", "gate", "soul", "wind")

def _split_icon_str(s: str) -> list:
    """[[a.gif]][[b.gif]] 前処理後は 'ab' 連結になる（例 salvagestandby）→ 既知 icon 名で前方分割。"""
    out = []
    while s:
        for t in _ICON_TOKENS:
            if s.startswith(t):
                out.append(t)
                s = s[len(t):]
                break
        else:
            out.append(s)
            break
    return out or [s]


def _place_any_slot(ctx: EffectContext, ci, rest: bool = False) -> Optional[int]:
    """效果放台：舞台の好きな枠（5 枠均可选；已占枠选择后覆盖，旧卡 move_to 送控室——
    完整退场事件，同 standby/076 裁定；2026-09-10 用户裁定大族整体转选枠可覆盖）。
    选枠接口 choose_any_slot / choose_standby_slot（人类弹窗）；AI/无接口 = 空位优先、
    全满兜底 0 枠。落位状态：rest=True → rest；否则 stand（效果放台默认 stand 裁定）。"""
    p = ctx.player
    g = ctx.game
    prev_zone = ci.zone
    pos = None
    for _mk in ("choose_any_slot", "choose_standby_slot"):
        _pick = getattr(ctx.controller, _mk, None)
        if _pick is None:
            continue
        try:
            pos = _pick(EffectContext(g, p, ci, ctx.controller), p, ci)
        except Exception:
            pos = None
        if pos is not None and isinstance(pos, int) and 0 <= pos <= 4:
            break
        pos = None
    if pos is None or not isinstance(pos, int) or not (0 <= pos <= 4):
        pos = g.first_free_stage(p)
        if pos == -1:
            pos = 0
    old = p.stage.get(pos)
    if old is not None and old is not ci:
        g.move_to(old, "waitingroom")
        # [NIK-56] 旧卡走的就是退场（上面 move_to 已入队再演/退场事件）⇒
        #   日志与「退场」同款（标签 [退场] 已在着色表内），不再用未着色的 [覆盖]。
        g.log(f"    [退场] {old.card.name} 进入休息室（被 {ci.card.name} 替换，枠 {pos}）")
    g._remove_from_zone(ci)
    ci.zone = "stage"
    p.stage[pos] = ci
    ci.state = "rest" if rest else "stand"
    if prev_zone != "stage":
        _fire_placed_on_stage(ctx, ci, prev_zone)
    return pos


def _place_open_slot(ctx: EffectContext, ci, prompt: str = "选择要放置到的舞台空位",
                     rest: bool = False) -> Optional[int]:
    """把 ci 放到己方舞台的一个空位（人类 controller 弹窗选位——choose_open_position；
    AI/无该接口取第一个空位）。无空位返回 None（卡留在原区，效果按失败处理）。
    落位状态：rest=True → rest；否则 stand（用户裁定 2026-09-10：效果放台默认 stand）。"""
    p = ctx.player
    opens = [pos for pos in (0, 1, 2, 3, 4) if p.stage.get(pos) is None]
    if not opens:
        return None
    pos = opens[0]
    ctrl = ctx.controller
    if ctrl is not None:
        cp = getattr(ctrl, "choose_open_position", None)
        if cp is not None:
            try:
                r = cp(ctx, p, opens, ci)
                if isinstance(r, int) and r in opens:
                    pos = r
            except Exception:
                pass
    g = ctx.game
    prev_zone = ci.zone
    g._remove_from_zone(ci)
    ci.zone = "stage"
    p.stage[pos] = ci
    ci.state = "rest" if rest else "stand"
    if prev_zone != "stage":
        _fire_placed_on_stage(ctx, ci, prev_zone)
    return pos


def _reveal_cards_ui(ctx: EffectContext, title: str, cards_top_down) -> bool:
    """弹窗展示卡列表（顶→底视觉序）；无 UI（AI/联机无弹窗）时逐张 log。
    返回是否成功弹窗。"""
    if ctx.controller is not None and cards_top_down:
        sf = getattr(ctx.controller, "show_flipped", None) \
            or getattr(ctx.controller, "confirm_flipped", None)
        if sf is not None:
            try:
                sf(title, list(cards_top_down))
                return True
            except Exception:
                pass
    ctx.game.log("    [查看] %s（%d 张）" % (title, len(cards_top_down)))
    return False


def _player_reorder(ctx: EffectContext, cards_top_down) -> list:
    """human 重排弹窗（顶→底视觉序）；返回新序或原序（AI/放弃保持原序）。"""
    ctrl = ctx.controller
    if ctrl is None or not getattr(ctrl, "is_human", False):
        return list(cards_top_down)
    rp = getattr(ctrl, "reorder_cards", None)
    if rp is None:
        return list(cards_top_down)
    try:
        order = rp(list(cards_top_down))
        if order is not None and len(order) == len(cards_top_down):
            return list(order)
    except Exception:
        pass
    return list(cards_top_down)


def _own_top_arange(ctx: EffectContext, n):
    """自己的山札顶 n 张按玩家喜欢顺序放回顶（n<=0 时对 ctx.peeked 当前检视集排序）。
    句式：自分の山札を上からN枚まで見て、山札の上に好きな順番で置く。"""
    g = ctx.game
    p = ctx.player
    if n and int(n) > 0:
        top_inner = _deck_top_cards(p, int(n))   # 内→顶
    else:
        top_inner = list(getattr(ctx, "peeked", None) or [])
    if not top_inner:
        ctx.peeked = []
        ctx.targets = []
        return
    top_down = list(reversed(top_inner))
    # 用户规格（2026-09-26）：「自分の山札を上からN枚見て、山札の上に好きな順番で置く」是
    # **不公开信息** —— 只有发动方能看到内容，对手不该看到卡名（原先标题里没有「查看/检视」，
    # `_show_flipped` 会按公开类广播给双方）。日志按 NIK-60 口径只留张数、不记卡名。
    _show_flipped(ctx, "查看己方牌库顶 %d 张（重排）" % len(top_down), top_down, log=True)
    new_down = _player_reorder(ctx, top_down)
    for ci in reversed(new_down):     # 底→顶 append：new_down[0]（视觉顶）最后 append 成顶
        g._remove_from_zone(ci)
        ci.zone = "deck"
        p.deck.append(ci)
    ctx.peeked = []
    ctx.targets = []


def _own_keep_top(ctx: EffectContext, see_n, keep_max):
    """己方版『山札上N枚まで見て、カードをM枚まで選び、山札の上に好きな順番で置き、
    残りのカードを控え室に置く』：翻顶 see_n（<=0 用 ctx.peeked 已检视集）→ 选 0..keep_max
    排序放回己方顶 → 其余送己方休息室。AI/默认保留顶侧前 keep_max 张。"""
    g = ctx.game
    p = ctx.player
    if see_n and int(see_n) > 0:
        pool_inner = _deck_top_cards(p, int(see_n))
    else:
        pool_inner = list(getattr(ctx, "peeked", None) or [])
    if not pool_inner:
        ctx.peeked = []
        ctx.targets = []
        return
    top_down = list(reversed(pool_inner))
    _reveal_cards_ui(ctx, "检视并选卡（放回顶，其余入休息室）", top_down)
    ctrl = ctx.controller
    if ctrl is not None and getattr(ctrl, "is_human", False):
        chosen = _choose_cards(ctx, list(top_down), 0, int(keep_max),
                               prompt="选择放回牌库顶的卡（至多 %d 张，可 0 张；其余送入休息室）" % int(keep_max))
        if chosen and len(chosen) > 1:
            chosen = _player_reorder(ctx, chosen)
    else:
        chosen = list(top_down[:int(keep_max)])
    keep_ids = set(id(c) for c in chosen)
    for ci in reversed(chosen):     # chosen 视觉顶→底 → append 序 底→顶 → chosen[0] 成顶
        g._remove_from_zone(ci)
        ci.zone = "deck"
        ci.moved_to_deck_top = True
        p.deck.append(ci)
    for ci in top_down:
        if id(ci) not in keep_ids:
            g._remove_from_zone(ci)
            ci.zone = "waitingroom"
            p.waiting_room.append(ci)
    ctx.peeked = []
    ctx.targets = []

def _own_top_to_wr_keep_top(ctx: EffectContext, see_n, wr_max):
    """己方版『山札上N枚まで見て、カードをM枚まで選び、控え室に置き、残りのカードを
    山札の上に好きな順番で置く』：翻顶 see_n → 选 0..wr_max 张送休息室 → 其余按喜欢顺序
    放回己方顶。AI/默认送顶侧前 wr_max 张入休息室（PeekTopKeep の逆選択，VRG/WE52-59）。"""
    g = ctx.game
    p = ctx.player
    if see_n and int(see_n) > 0:
        pool_inner = _deck_top_cards(p, int(see_n))
    else:
        pool_inner = list(getattr(ctx, "peeked", None) or [])
    if not pool_inner:
        ctx.peeked = []
        ctx.targets = []
        return
    top_down = list(reversed(pool_inner))
    _reveal_cards_ui(ctx, "检视并选卡（选入休息室，其余放回顶）", top_down)
    ctrl = ctx.controller
    if ctrl is not None and getattr(ctrl, "is_human", False):
        chosen = _choose_cards(ctx, list(top_down), 0, int(wr_max),
                               prompt="选择送入休息室的卡（至多 %d 张，可 0 张；其余放回牌库顶）" % int(wr_max))
        if chosen and len(chosen) > 1:
            chosen = _player_reorder(ctx, chosen)
    else:
        chosen = list(top_down[:int(wr_max)])
    chosen_ids = set(id(c) for c in chosen)
    for ci in chosen:
        g._remove_from_zone(ci)
        ci.zone = "waitingroom"
        p.waiting_room.append(ci)
    rest = [c for c in top_down if id(c) not in chosen_ids]
    for ci in reversed(rest):     # rest 视觉顶→底 → append 序 底→顶 → rest[0] 成顶
        g._remove_from_zone(ci)
        ci.zone = "deck"
        ci.moved_to_deck_top = True
        p.deck.append(ci)
    ctx.peeked = []
    ctx.targets = []


def _eff_color(ci) -> str:
    """[JP255] 该卡的**有效主色**（空串＝无色）。

    尊重「このカードは色をすべて失い、色を得ない」标记（`_no_colors`，由 `LoseAllColors` 在
    连续效果重算时设置、`refresh_continuous` 每轮清除）—— CGS/WS01-P29。
    颜色判定/统计点应改用本函数，而不是直接读 `ci.card.color`。
    """
    if ci is None or getattr(ci, "_no_colors", False):
        return ""
    return (getattr(getattr(ci, "card", None), "color", "") or "")


def _notify_clock_to_wr(ctx: EffectContext, owner):
    """[JP251]「あなたか相手のクロックが、自分のカードの効果で控え室に置かれた時」の广播。

    时钟卡因**效果**进入休息室时调用（各时钟操作 op）。语义：向**双方**玩家收集该 trigger
    （「あなたか相手」⇒ 两个方向都算；`include_memory=True` ⇒ 收集思念区的記憶能力），
    并把「时钟主人」记到 game 上供 `EventPlayerStockToWROrClock`（效果作用于「そのプレイヤー」）读取。
    ★ 覆盖的 op：`ClockTopToWR` / `ClockTopToWaitingRoom` / `OpponentClockTopToWaitingRoom` /
      `BothClockTopToWR`（时钟顶→休息室）。其它冷门时钟 op 与作为**费用**的时钟移动不广播
      （原文限定「自分のカードの効果で」，费用本不触发）。
    """
    g = ctx.game
    try:
        g._last_clock_to_wr_player = owner
    except Exception:
        pass
    try:
        from .abilities import trigger_auto as _ta
    except Exception:
        return
    for _pl in (ctx.player, g.other(ctx.player)):
        try:
            _ta(g, _pl, "OnClockToWaitingRoomByEffect", source=None, extra=None,
                controller=getattr(g, "_current_controller", None), include_memory=True)
        except Exception:
            pass


def _zone_top(ctx: EffectContext, zone: str, n: int, up_to: bool = True) -> List[CardInstance]:
    """Top n cards of a zone（`BottomOfDeck*` 返回底部 n 张）。

    [JP352] 牌库不足**一律先刷新**（用户规则「任何情况牌库不足时都刷新」）——
    取顶走 `_deck_top_cards`（内部 `_ensure_deck`），取底同样先 `_ensure_deck`。
    `up_to` 保留仅为调用点兼容：它原先的「True=不强行刷新」语义已被统一刷新取代。
    """
    p = ctx.player
    z = zone.lower()
    if z == "deck":
        return _deck_top_cards(p, n)
    if z == "opponentdeck":
        return _deck_top_cards(ctx.game.other(p), n)
    if z in ("bottomofdeck", "bottomdeck"):
        _ensure_deck(p, n)
        return list(p.deck[:n]) if p.deck else []
    if z in ("bottomofopponentdeck", "opponentdeckbottom"):
        opp = ctx.game.other(p)
        _ensure_deck(opp, n)
        return list(opp.deck[:n]) if opp.deck else []
    return []


# 来源区 → 舞台 限定触发词（「XXから舞台に置かれた時」；プレイ打出另有 OnPlayHand 主路径）
_PLACED_FROM_EVT = {"hand": "OnPlayHand",
                    "waitingroom": "OnPlayedFromWR",
                    "waiting_room": "OnPlayedFromWR",
                    "wr": "OnPlayedFromWR",      # GattaiOnSlot wr 型（控え室合体同型）
                    "memory": "OnPlayFromMemory",
                    "deck": "OnPlayFromDeck",
                    "gattai": "OnPlayGattai",   # 合体専用（『合体』で舞台に置かれた時；チェンジ族 OnPlayChange と同口径）
                    "marker": "OnPlayFromMarker",
                    "level": "OnPlayFromLevel"}


def _fire_placed_on_stage(ctx: EffectContext, ci: CardInstance, prev_zone: str,
                          fire_play: bool = False):
    """效果把卡放到舞台后的统一触发（只考虑被放卡 ci 自身能力，source=ci）：
    - 来源区限定句：手札→OnPlayHand / 控え室→OnPlayedFromWR / 思い出→OnPlayFromMemory /
      山札→OnPlayFromDeck / マーカー→OnPlayFromMarker / レベル置場→OnPlayFromLevel
      （效果放台与プレイ同规则触发「XXから舞台に置かれた時」，用户口径；
      プレイ主路径在 abilities.fire_cover_and_play 另广播 OnPlay/OnPlayHand）
    - 指定名效果句：OnPlayVia <执行效果卡名>（「このカードが『名』の(自/起)効果で舞台に置かれた時」）
    - fire_play=True（入れ替え等旧设计）：另触发「登場した時/舞台に置かれた時」(OnPlay)
    由调用方保证 ci 落位后只调一次（防双广播）。"""
    g = ctx.game
    # [JP538] `RZ/S116-010`：卡面限制句是「このカードが**手札から**舞台に置かれた**か**
    #   「X」の【自】の効果で舞台に置かれた**ターン中**」—— 双源。既有 `played_this_turn`
    #   只在**手牌打出**时置位（`game.py:987`）⇒ **效果登场不满足**。这里给**效果放台**补一个
    #   独立标记（不污染 `played_this_turn` 的「手牌」语义；`battle.py` 回合切换同处清零）。
    try:
        ci.entered_by_effect_this_turn = True
    except Exception:
        pass
    try:
        from .abilities import trigger_auto as _ta
        if fire_play:
            # 非プレイ放台（入れ替え/チェンジ 等效果放台）：絆（Bond）は
            # 手牌プレイ時のみ誘発とするため、フラグを置いて広播（collect 侧で Bond skip）
            g._placing_by_effect = True
            try:
                _ta(g, ctx.player, "OnPlay", source=ci, controller=ctx.controller)
            finally:
                g._placing_by_effect = False
        ev = _PLACED_FROM_EVT.get(prev_zone or "")
        if ev:
            _ta(g, ctx.player, ev, source=ci, controller=ctx.controller)
        if ctx.source is not None:
            nm = re.sub(r"\s+", "", getattr(ctx.source.card, "name", "") or "")
            if nm:
                _ta(g, ctx.player, "OnPlayVia " + nm, source=ci,
                     controller=ctx.controller)
        # [JP565] 「回想」（`STS/W140`，26 张）：『あなたのキャラが**舞台以外から**舞台に置かれた時、
        #   その下にマーカーがないなら、これを表でその下のマーカーにしてよい』。
        #   同函数是**所有**放台的统一入口（效果放台与プレイ同规则）⇒ 只要 `prev_zone` 不是舞台，
        #   就在这里广播一个**观察型**事件（全场『回想』持有者都能响应；extra["target"] = 刚上场的卡）。
        #   与既有 `OnPlacedFromWREffect`（下方）同模式。
        if (prev_zone or "") and (prev_zone or "") != "stage":
            try:
                # [JP595] 改为**观察型**广播：`source=None` ⇒ 收集集合=己方全员；
                #   `include_memory=True` ⇒ 再把**回忆区**的『回想』持有者纳入
                #   （它们才是真正要响应的一方；此前 `source=ci` ⇒ 只查刚上场的卡自己 ⇒ 永不触发）。
                _ta(g, ctx.player, "OnMyCharPlacedFromNonStage", source=None,
                    controller=ctx.controller, extra={"target": ci},
                    include_memory=True)
            except Exception:
                pass
        if prev_zone in ("waitingroom", "waiting_room"):
            # 観測型（RZ/S68-060 等）：効果で控え室→舞台にカードが置かれた時、效果使用者侧
            # 全场卡的 OnPlacedFromWREffect 能力を誘発（extra.target=置かれた卡）；
            # 「自分のカードの効果で」「あなたか相手のキャラ」は广播側が保証
            try:
                _ta(g, ctx.player, "OnPlacedFromWREffect", source=None,
                    extra={"target": ci}, controller=ctx.controller)
            except Exception:
                pass
        # [AUD1] 「あなたのキャラが控え室から舞台に置かれた時」＝ `OnOtherPlayedFromWR`
        #   （観測型，全池 9 张；此前无广播 ⇒ 永不触发）。与上方同一时点：
        #   source=None ⇒ 收集集合自动扩到己方全员，被放置的卡放 extra.target。
        if prev_zone in ("waitingroom", "waiting_room", "wr"):
            try:
                _ta(g, ctx.player, "OnOtherPlayedFromWR", source=None,
                    extra={"target": ci}, controller=ctx.controller)
            except Exception:
                pass
    except Exception:
        pass


def _dmg_cancel_need(ctx) -> int:
    """[P4d] 本次伤害的取消规则：『このダメージはCXをN枚めくらないとキャンセルされない』
    （SetDamageCancelNeed 写入 ctx；缺省 1 = 普通规则）。"""
    try:
        return max(1, int(getattr(ctx, "damage_cancel_need", 1) or 1))
    except Exception:
        return 1


def _has_marker(ci, name: str) -> bool:
    """[P4a] extra_abilities 上是否挂有 GainSpecialEffect 标记 <name>（**精确**匹配参数，
    避免 "FacingCharCantMove" 之类的子串误判）。"""
    return any(getattr(e, "op", None) == "GainSpecialEffect"
               and name in (getattr(e, "args", None) or [])
               for e in getattr(ci, "extra_abilities", None) or [])


def _move(ctx: EffectContext, ci: CardInstance, zone: str):
    g = ctx.game
    z = zone.lower()
    # 批 LANG-7：CannotMoveOrReturn ——「このカードは他の枠に動かせず、手札に戻せない」
    #   持标记的卡：不能进手牌，也不能在舞台内换枠（stage→stage）
    if ci is not None and z in ("hand", "stage") and (z == "hand" or getattr(ci, "zone", "") == "stage"):
        if any(getattr(_e, "op", None) == "GainSpecialEffect"
               and "CannotMoveOrReturn" in (getattr(_e, "args", None) or [])
               for _e in getattr(ci, "extra_abilities", None) or []):
            g.log(f"    [封禁] {ci.card.name} 不能移动到其它枠/手牌（效果）")
            return
    # [P4a] CantMove：「このカードは他の枠に動かせない」——带标记的卡不能在舞台内换枠
    #   （jp 侧 64 张产出该标记，此前引擎无消费者 ⇒ 限制完全不生效）
    if ci is not None and z == "stage" and getattr(ci, "zone", "") == "stage" \
            and _has_marker(ci, "CantMove"):
        g.log(f"    [封禁] {ci.card.name} 不能移动到其它枠（效果）")
        return
    # [P4a] LockedInPlace：「このカードは手札に戻せず、…思い出にできない」——
    #   不能进手牌、不能进思い出（枠移動侧由同族 CantMove 承担；三段形模板同时挂两标记）
    if ci is not None and z in ("hand", "memory") and _has_marker(ci, "LockedInPlace"):
        g.log(f"    [封禁] {ci.card.name} 不能移动到该区域（手札/思い出，效果）")
        return
    # [P3d] FacingCharCantMemory：「このカードの正面のキャラは…思い出にできない」
    #   （NIK/S135-086 授予的【永】限制）——目标对其对面同列卡持该标记时封禁
    if ci is not None and z == "memory" and _facing_memory_blocked(ctx, ci):
        g.log(f"    [封禁] {ci.card.name} 因其正面的卡不能被送入思い出（效果）")
        return
    # [JP220] FacingCharCantReturn：「このカードの正面のキャラは手札に戻せず」
    #   ——目标在其 owner 舞台时，对面同列的卡持该标记 ⇒ 不能被送回手牌
    if ci is not None and z == "hand" and _facing_return_blocked(ctx, ci):
        g.log(f"    [封禁] {ci.card.name} 因其正面的卡不能被送回手牌（效果）")
        return
    # 'BottomOfDeck' (send self to deck bottom) == 'deckbottom'
    if z == "bottomofdeck":
        z = "deckbottom"
    # 'DeckTop'（選び、山札の上に置く）== deck（牌库顶=列表尾 append）
    if z in ("decktop", "topofdeck"):
        z = "deck"
    if z == "marker":
        # 目标卡→源卡下标记（このカードの下にマーカーとして，151 アイマス W41）
        if ctx.source is not None:
            g._remove_from_zone(ci)
            ci.zone = "marker"
            ci.face_down = False
            ctx.source.markers.append(ci)
        return
    # 己方 debuff：アタックフェイズ中、自分のカードの効果で自分の控え室のキャラを手札に
    # 戻せない（BD/W54-084 あこ / IMC/W115-117 加蓮 等 CannotReturnFromWRToHandDuringAttack；
    # 2026-09 由纯标记补消费）。仅拦己方效果把己方 WR 卡回 hand。
    if (z == "hand" and ci.owner is ctx.player
            and getattr(ci, "zone", "") == "waitingroom"
            and getattr(g, "phase", "") == "attack"):
        from .abilities import _has_special_effect as _hse
        if _hse(ctx.player, "CannotReturnFromWRToHandDuringAttack"):
            g.log(f"    [封禁] アタックフェイズ中己方效果不能把控室卡回手（{ci.card.name}）")
            return
    if z in ("hand", "stock", "stockbottom", "waitingroom", "waiting_room", "clock", "memory", "deck", "deckbottom", "level", "stage", "climaxarea", "opponentwaitingroom", "opponentclock", "opponentstock", "opponentmemory", "opponentdeck", "opponentlevel", "opponentstage", "opponenthand"):
        if z.startswith("opponent"):
            # FIX-1：原先缺 `real` 的初始化 ⇒ 任何 `Opponent*` 区域都会
            #   UnboundLocalError（effects.py:12131，效果链整条中断）。
            real = z[len("opponent"):]
            if real == "waitingroom":
                real = "waiting_room"
            # FIX-1b：`Opponent*` 的语义是「**对手**的区域」（不是卡的持有者）——
            #   原行用 `ci.owner` 属语义错误（且因必然 UnboundLocalError 从未被执行）。
            _opp = g.other(ctx.player)
            if real == "stage":
                # PlayerState.stage 是 dict（槽位→卡），不能 append ⇒ 找空位直写。
                _free = next((k for k in ALL_STAGE if _opp.stage.get(k) is None), -1)
                if _free == -1:
                    g.log(f"    [放置] {_opp.name} 舞台无空位，{ci.card.name} 留在原区")
                    return
                _from = ci.zone
                g._remove_from_zone(ci)
                ci.owner = _opp
                ci.zone = "stage"
                _opp.stage[_free] = ci
                # [NIK-63] 直写分支原先无日志（绕过 move_to）
                g.log(f"    [移动] {ci.card.name}: {_from} -> {_opp.name} 的舞台 {_free}（效果）")
                return
            _from = ci.zone
            g._remove_from_zone(ci)
            ci.owner = _opp
            ci.zone = real
            getattr(_opp, real).append(ci)
            # [NIK-63] 直写分支原先无日志（推牌「送对方休息室」走这里）
            g.log(f"    [移动] {ci.card.name}: {_from} -> {_opp.name} 的 {real}（效果）")
        else:
            real = "waitingroom" if z in ("waitingroom", "waiting_room") else z
            if real == "deckbottom":
                _from = ci.zone
                g._remove_from_zone(ci)
                ci.zone = "deck"
                # 「山札の下に置く」：入持有者牌库底（对方卡→对方牌库底；自身卡→己方牌库底）
                _own = ci.owner if ci.owner is not None else ctx.player
                _own.deck.insert(0, ci)
                # [NIK-63] 直写分支原先无日志
                g.log(f"    [移动] {ci.card.name}: {_from} -> {_own.name} 的牌库底（效果）")
            elif real == "stockbottom":
                _from = ci.zone
                g._remove_from_zone(ci)
                ci.zone = "stock"
                ctx.player.stock.insert(0, ci)
                # [NIK-63] 直写分支原先无日志
                g.log(f"    [移动] {ci.card.name}: {_from} -> 库存区下方")
            elif real == "stage":
                prev_zone = ci.zone
                pos = g.first_free_stage(ctx.player)
                if pos == -1:
                    # 满场：效果失败（卡留在原区）——修复旧 stage_count()→5 号越界 ghost
                    g.log("    [放置] 舞台无空位，放台失败（卡留在原区）")
                    return
                # 舞台内换枠（stage→stage）不清指示物；非 stage 来源放台无指示物
                g._remove_from_zone(ci, send_markers=(prev_zone != "stage"))
                g.move_to(ci, "stage", pos)
                # 效果放台统一触发：来源区限定（手札/控え室/思い出/山札/マーカー/
                # レベル置場 →「XXから舞台に置かれた時」）+ OnPlayVia 执行卡名
                # （プレイ打出主路径在 abilities.fire_cover_and_play 广播 OnPlay/OnPlayHand）
                _fire_placed_on_stage(ctx, ci, prev_zone)
            else:
                # [NIK-54] 该卡若还在检视区（ctx.peeked），移出时同步移除，
                #   否则 `TargetLocation(ScryArea)` 会把已搬走的卡再算一次。
                if getattr(ctx, "peeked", None) and ci in ctx.peeked:
                    ctx.peeked.remove(ci)
                # 普通 zone：目标卡进入"其 owner"的区域（g.move_to 按 ci.owner）。
                # 对方的卡因效果进回忆区时进入对方的回忆区（如 OpponentMemory
                # 明确指定对方区）；只有目标本身属于控制者时才进控制者的区。
                if real == "deck":
                    # 「選び、山札の上に置き」：放回牌库顶的卡标记——供
                    # PutTheRestIntoTheWaitingRoom 排除（否则被误送休息室）
                    ci.moved_to_deck_top = True
                g.move_to(ci, real)
        return
    # [NIK-53] 检视区（ScryArea）= `ctx.peeked`，与 `_zone_cards` 的定义一致。
    #   英文链用它把检索出的卡暂存后再逐个取用（CSM/S96-074）；
    #   原实现白名单缺该区 ⇒ 走「未知区域 → 改为等待室」兜底，卡全进休息室。
    if z in ("scryarea", "scry"):
        g._remove_from_zone(ci)
        ci.zone = "resolution"          # 非正式区域（暂存，等待后续取用）
        if getattr(ctx, "peeked", None) is None:
            ctx.peeked = []
        if ci not in ctx.peeked:
            ctx.peeked.append(ci)
        return
    # custom zone names
    if z == "opponentdeckbottom":
        g._remove_from_zone(ci)
        ci.zone = "deck"
        ctx.game.other(ctx.player).deck.insert(0, ci)
        return
    # [NIK-96] marker 区别名：`MarkerFaceDown` / `MarkerFaceUp` **不是 zone**，
    #   历史模板却写过 `MoveCard ["MarkerFaceDown"]`（jp 池 4 处、EN/CN 池亦有）⇒ 落到
    #   下面的"未知区域"分支被丢进等待室（实机日志 `[警告] 未知移动目标区域: MarkerFaceDown，
    #   改为等待室`，DCT/S86-076 気付いた感情 える）。此处统一接成"作为标记贴到源卡下"：
    #   `marker`(=里向) / `markerfaceup`(=表向) 均可，大小写不敏感。
    _mz = z.replace("_", "").replace(" ", "")
    if _mz in ("marker", "markerfacedown", "markerfaceup"):
        # 同时兼容 EN 池解析器产出的下划线写法 `Marker_FaceDown`
        if ctx.source is None:
            return
        g._remove_from_zone(ci)
        ci.zone = "marker"
        ci.face_down = (_mz != "markerfaceup")
        ctx.source.markers.append(ci)
        return
    # unknown target zone: fall back to waiting room
    g.log(f"    [警告] 未知移动目标区域: {zone}，改为等待室")
    g.move_to(ci, "waitingroom")


def _trait_has(card_or_traits, want) -> bool:
    """特征匹配：忽略空格（模板 normalize 去空格 vs 卡面特征原样，
    如 'RAISE A SUILEN' → 'RAISEASUILEN'，526 BD/WE49 等）。
    实例卡会扣除本回合临时失去的特征（_lost_traits，ChooseTargetLoseTrait）。"""
    if hasattr(card_or_traits, "card"):
        traits = list(card_or_traits.card.traits or [])
        lost = getattr(card_or_traits, "_lost_traits", None) or []
        if lost:
            traits = [t for t in traits if t not in lost]
        gained = getattr(card_or_traits, "_gained_traits", None) or []
        if gained:
            traits = traits + [gt for gt in gained if gt not in traits]
    else:
        traits = card_or_traits or []
    w = re.sub(r"\s+", "", want or "")
    return any(re.sub(r"\s+", "", tr or "") == w for tr in traits)


# ---------------------------------------------------------------------------
# conditions
# ---------------------------------------------------------------------------

_SUB_COND_PREFIXES = ("StageContains ", "LocationContains ", "HandContains ",
                      "WRContains ", "AllYourCharacters ", "AnyYourCharacters ",
                      "OpponentStageContains ", "OpponentLocationContains ",
                      "AllMyCharsHaveTrait ", "MyStageContains ")


def _starts_subcond(cond: str) -> bool:
    """True when the condition begins with a sub-condition command whose
    remaining text is its inner condition (possibly containing || / &&)."""
    return any(cond.startswith(p) for p in _SUB_COND_PREFIXES)


def _split_outside_parens(cond: str, sep_rx) -> list:
    """[ENG-2] 按**括号外**的分隔符切分（括号内的同型分隔符不切）。

    历史实现直接 `re.split` ⇒ `X && (A || B)` 会在括号内被切开、片段无法识别 ⇒ 恒假
    （实测 12 处 NarrowTargets 静默失效）。仅跟踪 ASCII 括号：全角（）视作普通字符，
    以免误伤卡名/条件里出现的全角括号。"""
    out, depth, last, i = [], 0, 0, 0
    while i < len(cond):
        ch = cond[i]
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif depth == 0:
            m = sep_rx.match(cond, i)
            if m:
                out.append(cond[last:i])
                last = m.end()
                i = last
                continue
        i += 1
    out.append(cond[last:])
    return out


def _wrapped_in_parens(cond: str) -> bool:
    """[ENG-2] 整串是否被**一对**括号完全包裹（`(A || B)`）。"""
    if not (cond.startswith("(") and cond.endswith(")")):
        return False
    d = 0
    for i, ch in enumerate(cond):
        if ch == "(":
            d += 1
        elif ch == ")":
            d -= 1
            if d == 0:
                return i == len(cond) - 1
    return False


_RX_TOP_OR = re.compile(r"\s*\|\|\s*")
_RX_TOP_AND = re.compile(r"\s*&{2,}\s*")


def _eval(ctx: EffectContext, cond: str, that: Optional[CardInstance] = None) -> bool:
    """Evaluate a CyberWS condition string."""
    cond = cond.strip()
    cond = _normalize_cond(cond)      # 批 LANG-1：条件头拼写变体归一化
    # [FIX-DCT] 单竖线拼接的条件（`NameEquals A|NameEquals B`，jp_effect 多处旧写法）：
    #   只把「`|` 后紧跟条件头」视为 OR 分隔 ⇒ `HasTrait A|B` 的 trait 内部 OR 不受影响。
    if "|" in cond and "||" not in cond:
        cond = re.sub(r"\s*\|\s*(?=(?:NameEquals|NameContains|HasTrait|IsColor|CardType"
                      r"|Compare|HasTriggerIcon|IsClimax|IsCharacter|IsEvent)\b)", " || ", cond)
    if not cond:
        return True
    # [ENG-2] 括号型复合条件：仅在含 "(" 时启用，按"括号外"切分（无括号路径完全不变）
    if "(" in cond and not _starts_subcond(cond):
        _ps = _split_outside_parens(cond, _RX_TOP_OR)
        if len(_ps) > 1:
            return any(_eval(ctx, p.strip(), that) for p in _ps if p.strip())
        _ps = _split_outside_parens(cond, _RX_TOP_AND)
        if len(_ps) > 1:
            return all(_eval(ctx, p.strip(), that) for p in _ps if p.strip())
        if _wrapped_in_parens(cond):
            return _eval(ctx, cond[1:-1].strip(), that)
    # split on || and &&
    # handle Not
    if cond.startswith("Not "):
        return not _eval(ctx, cond[4:].strip(), that)
    if cond.startswith("!"):
        return not _eval(ctx, cond[1:].strip(), that)
    # Sub-condition commands (StageContains N <cond> / AllYourCharacters <cond>
    # etc.) swallow the REST of the string as their inner condition -- the inner
    # condition may itself contain ||/&& (e.g. 可露凯: 'StageContains 4 IsColor
    # Red || HasTrait 人形' = 4 chars that are red OR 人形). Such commands must
    # NOT be split at the top level.
    # [ENG-3] `&&` 之后的 sub-condition 命令（AllYourCharacters / StageContains …）
    #   吞掉其后**全部**内容（含 `||`）⇒ 当某个 `&&` 分片以 subcond 命令开头时，
    #   必须先按 `&&` 切分，再由该命令自行处理内层 `||`。
    #   否则 `MyTurn &&& AllYourCharacters IsColor Red || HasTrait 人形`（可露凯
    #   GFL/SZ11-037）会先被 `||` 拆开 ⇒ 变成 `(MyTurn && …) || HasTrait 人形`
    #   ⇒ 只要场上有《人形》就成立，**回合限制失效**（实测对方回合也 +4000）。
    if ("&&" in cond) and (not _starts_subcond(cond)):
        _and_parts = re.split(r"\s*&{2,}\s*", cond)
        if len(_and_parts) > 1 and any(_starts_subcond(x.strip())
                                       for x in _and_parts[1:]):
            return all(_eval(ctx, x.strip(), that) for x in _and_parts if x.strip())
    if " || " in cond or "||" in cond:
        if not _starts_subcond(cond):
            # [AUD1] 必须**括号感知**切分：`AllMyCharsMatch (A || B)` 的 `||` 在括号内，
            #   朴素的 `re.split` 会把它切成 `AllMyCharsMatch (A` / `B)` 两个碎片
            #   ⇒ 碎片认不出条件头 ⇒ 整条 `If` 恒假（DG/SE17-P02 实测）。
            #   只切出 >1 段才返回，否则继续往下走（避免自递归）。
            parts = _split_outside_parens(cond, _RX_TOP_OR)
            if len(parts) > 1:
                return any(_eval(ctx, pt.strip(), that) for pt in parts if pt.strip())
    # normalize '&&&' / '&&' (CyberWS often writes three ampersands).
    # 只拆「2 个及以上 &」：卡名里的单 &（如「一緒に練習 ルビー&アイ」）
    # 不能被拆断（OSK/S107-T19）。
    if " && " in cond or "&&" in cond:
        if not _starts_subcond(cond):
            # [AUD1] 同 `||`：括号内的 `&&` 不能在这里被切开
            parts = _split_outside_parens(cond, _RX_TOP_AND)
            if len(parts) > 1:
                return all(_eval(ctx, pt.strip(), that) for pt in parts if pt.strip())

    cond = cond.strip()
    # parenthesized If(...) form: If(cond)
    m = re.match(r"^If\s*\((.*)\)$", cond)
    if m:
        return _eval(ctx, m.group(1).strip(), that)
    if cond.startswith("If "):
        return _eval(ctx, cond[3:].strip(), that)

    t = that if that is not None else (ctx.targets[0] if ctx.targets else None)
    if t is None:
        # [NIK-47b] 自指条件的默认被检卡：卡面条件（OnStage / IsCharacter / CardPosition …）
        #   在未给 that、也无 targets 时默认指**能力所属卡**（ctx.source）——与
        #   `InBattle` 既有的 `t if t is not None else ctx.source` 同一约定。
        #   否则能力 body 首个 If（如 GFL/SZ11-024 `If InBattle && OnStage`）恒假。
        t = ctx.source
    if that is not None:
        ctx.eval_that = that
    g = ctx.game
    p = ctx.player
    opp = g.other(p)

    # ---- 554 GA文库 批次补充谓词 ----
    if cond == "AlwaysTrue":
        return True
    # TriggerIconCXInZone <icon>: 己方高潮区有指定触发图标的 CX
    m = re.match(r"^TriggerIconCXInZone\s+([a-z]+)$", cond)
    if m:
        want = m.group(1)
        for ci in p.climax_area:
            for ic in (getattr(ci.card, "trigger_icons", None) or []):
                if str(ic).lower() == want:
                    return True
        return False
    # InCenterFrontSelf: 源卡在前列中央（pos 2）
    if cond == "InCenterFrontSelf":
        return (ctx.source is not None and p.stage.get(2) is ctx.source)
    # Compare EventsInWaitingRoom <n> OrMore: 己方休息室事件卡数 >= n
    m = re.match(r"^Compare EventsInWaitingRoom (\d+) OrMore$", cond)
    if m:
        n = int(m.group(1))
        return sum(1 for c in p.waiting_room if c.card.is_event) >= n
    # MemoryNameContains <sub>: 己方回忆区有卡名包含子串的卡
    m = re.match(r"^MemoryNameContains\s+(.+)$", cond)
    if m:
        sub = re.sub(r"\s+", "", m.group(1).strip())
        return any(sub in re.sub(r"\s+", "", (c.card.name or ""))
                   for c in p.memory)
    # LastRevealedLevel <n> OrMore: 最近公开的卡等级 >= n（554 GA10-083）
    m = re.match(r"^LastRevealedLevel\s+(\d+)\s+OrMore$", cond)
    if m:
        lr = getattr(ctx, "last_revealed", None)
        return lr is not None and lr.card.level >= int(m.group(1))

    # 'AllYourCharacters <cond>': every one of my stage characters satisfies it
    if cond.startswith("AllYourCharacters "):
        sub = cond[len("AllYourCharacters "):].strip()
        chars = p.all_stage_chars()
        if not chars:
            return False
        return all(_eval(ctx, sub, that=c) for c in chars)
    # 'AllMyCharsHaveTrait <inner-cond>': every one of my stage characters
    # satisfies the trait/color condition (e.g. あなたのキャラすべてが《冒険者》か《魔法》なら)
    m = re.match(r"^AllMyCharsHaveTrait\s+(.+)$", cond)
    if m:
        chars = p.all_stage_chars()
        if not chars:
            return False
        return all(_eval(ctx, m.group(1).strip(), that=c) for c in chars)
    # MyStageContains <n> <名>: 己方场上指定名的卡 >= n 张
    m = re.match(r"^MyStageContains\s+(\d+)\s+(.+)$", cond)
    if m:
        n = int(m.group(1))
        name = re.sub(r"\s+", "", m.group(2).strip())   # 忽略空格（normalize vs 卡名原样）
        cnt = sum(1 for c in p.all_stage_chars()
                  if re.sub(r"\s+", "", c.card.name or "") == name
                  or any(re.sub(r"\s+", "", a or "") == name
                         for a in getattr(c.card, "aliases", [])))
        return cnt >= n
    # OtherFrontStageContainsName <名>: 其他己方前列有指定名的卡
    m = re.match(r"^OtherFrontStageContainsName\s+(.+)$", cond)
    if m:
        name = re.sub(r"\s+", "", m.group(1).strip())   # 忽略空格（normalize vs 卡名原样）
        return any(p.stage[pos] is not None and p.stage[pos] is not ctx.source
                   and (re.sub(r"\s+", "", p.stage[pos].card.name or "") == name
                        or any(re.sub(r"\s+", "", a or "") == name
                               for a in getattr(p.stage[pos].card, "aliases", [])))
                   for pos in (0, 1, 2))
    # MyFrontStageContainsName <名>: 己方前列（含自身）有指定名的卡（DDD/S129-051 等）
    m = re.match(r"^MyFrontStageContainsName\s+(.+)$", cond)
    if m:
        name = re.sub(r"\s+", "", m.group(1).strip())
        return any(re.sub(r"\s+", "", p.stage[pos].card.name or "") == name
                   or any(re.sub(r"\s+", "", a or "") == name
                          for a in getattr(p.stage[pos].card, "aliases", []))
                   for pos in (0, 1, 2) if p.stage.get(pos) is not None)
    # OtherStageContainsName <名>: 其他己方（任意位置）有指定名的卡
    m = re.match(r"^OtherStageContainsName\s+(.+)$", cond)
    if m:
        name = re.sub(r"\s+", "", m.group(1).strip())   # 忽略空格（normalize vs 卡名原样）
        return any(c is not ctx.source
                   and (re.sub(r"\s+", "", c.card.name or "") == name
                        or any(re.sub(r"\s+", "", a or "") == name
                               for a in getattr(c.card, "aliases", [])))
                   for c in p.all_stage_chars())
    # OtherStageNamedCount <n> OrMore <名>: 其他己方舞台（不含 source）指定名卡数 >= n
    # （名等于、忽略空格、含别名；DDD/S118-097 等「他のあなたの「名」がN枚以上」）
    m = re.match(r"^OtherStageNamedCount\s+(\d+)\s+OrMore\s+(.+)$", cond)
    if m:
        n = int(m.group(1))
        name = re.sub(r"\s+", "", m.group(2).strip())
        cnt = 0
        for c in p.all_stage_chars():
            if c is ctx.source:
                continue
            if (re.sub(r"\s+", "", c.card.name or "") == name
                    or any(re.sub(r"\s+", "", a or "") == name
                           for a in getattr(c.card, "aliases", []))):
                cnt += 1
        return cnt >= n
    # MyStageContainsName <名>: 己方舞台（任意位置，含自身）有指定名的卡
    m = re.match(r"^MyStageContainsName\s+(.+)$", cond)
    if m:
        name = re.sub(r"\s+", "", m.group(1).strip())   # 忽略空格（normalize vs 卡名原样）
        return any(re.sub(r"\s+", "", c.card.name or "") == name
                   or any(re.sub(r"\s+", "", a or "") == name
                          for a in getattr(c.card, "aliases", []))
                   for c in p.all_stage_chars())
    # OtherFrontStageNameContains <sub>: 其他己方前列有卡名包含子串的卡
    m = re.match(r"^OtherFrontStageNameContains\s+(.+)$", cond)
    if m:
        sub = m.group(1).strip()
        for pos in (0, 1, 2):
            ci = p.stage.get(pos)
            if ci is not None and ci is not ctx.source:
                if sub in ci.card.name or any(sub in a for a in getattr(ci.card, "aliases", [])):
                    return True
        return False
    # 'AnyYourCharacters <cond>': at least one of my stage characters satisfies it
    if cond.startswith("AnyYourCharacters "):
        sub = cond[len("AnyYourCharacters "):].strip()
        return any(_eval(ctx, sub, that=c) for c in p.all_stage_chars())

    if cond == "Yes":
        return True
    if cond == "No":
        return False
    # 'Answer N': the previously chosen MultipleChoiceQuestion answer == N
    m = re.match(r"^Answer\s+(\d+)$", cond)
    if m:
        return ctx.x_value == int(m.group(1))
    if cond in ("Any", "AnyCard", "AnyCharacter", "All", "AllCards"):
        return True  # unconditional match
    if cond == "Other":
        # a character on own stage that is not the source
        return t is not None and t is not ctx.source and t.zone == "stage" and t.owner is p
    if cond == "HasTarget":
        return bool(ctx.targets) or getattr(ctx, "any_targets_moved", False)
    if cond == "ChosenAny":
        # 与 HasTarget 同义（模板曾用 ChosenAny 表示"选中过目标"）
        return bool(ctx.targets) or getattr(ctx, "any_targets_moved", False)
    m = re.match(r"^TargetsContain\s+(\d+)\s+(.+)$", cond)
    if m:
        # 目标中满足条件的数量 >= N（如黛烟: TargetsContain 1 IsClimax）
        n = int(m.group(1))
        sub = m.group(2).strip()
        return sum(1 for c in ctx.targets if _eval(ctx, sub, that=c)) >= n
    if cond == "IsAI":
        return False
    if cond == "DeclaredDeck":
        return bool(getattr(ctx, "declared_deck", False))
    if cond == "RevealedAny":
        # 1枚以上公開したなら（公開してよい…1枚以上公開したなら）
        return bool(getattr(ctx, "peeked", []))
    if cond == "MyTurn":
        return g.turn_player is p
    if cond.startswith("AllPlayersLevelGte "):
        nn = int(cond[len("AllPlayersLevelGte "):].strip() or 0)
        return p.level_number >= nn and g.other(p).level_number >= nn
    m = re.match(r"^ClimaxIconInWRGte\s+(\d+)\s+([a-z]+)$", cond)
    if m:
        n_need = int(m.group(1))
        icon = m.group(2)
        cnt = sum(1 for c in p.waiting_room if c.card.is_climax and icon in (c.card.triggers or []))
        return cnt >= n_need
    if cond == "OpponentTurn":
        return g.turn_player is not p
    if cond.startswith("CardRow "):
        # CardRow front|back：候选卡所在行（0/1/2=前列，3/4=後列；行映射同 ai.py 的 FrontStage）
        # （Sak/W123-074 费用「前列の…キャラ」）
        if t is None:
            return False
        _want = cond[len("CardRow "):].strip().lower()
        _stage = getattr(getattr(t, "owner", None), "stage", None) or {}
        _pos = None
        for _k, _v in _stage.items():
            if _v is t:
                _pos = _k
                break
        if _pos is None:
            return False
        _front = _pos in (0, 1, 2)
        return _front if _want == "front" else (not _front)
    if cond.startswith("CardPosition "):
        return t is not None and t.state == cond[len("CardPosition "):].strip().lower()
    if cond == "OnStage":
        return t is not None and t.zone == "stage"
    if cond == "CardInLevelZone":
        return t is not None and t.zone == "level"
    if cond == "IsCharacter":
        return t is not None and t.card.is_character
    if cond in ("MyCard", "MyCharacter", "OwnCharacter", "My"):
        return t is not None and t.owner is p
    if cond in ("OpponentCard", "OpponentCharacter", "Opponent"):
        return t is not None and t.owner is opp
    if cond.startswith("My "):
        return _eval(ctx, cond[3:].strip(), that)
    if cond.startswith("Opponent "):
        return _eval(ctx, cond[9:].strip(), that)
    if cond == "IsEvent":
        base = getattr(t, "card", t)
        return t is not None and base.is_event
    if cond == "IsSource":
        # 手札のこのカード（费用丢弃源卡自身）
        return t is not None and ctx.source is not None and t is ctx.source
    if cond == "IsClimax":
        base = getattr(t, "card", t)
        return t is not None and base.is_climax
    # HasTriggerIcon <icon>: そのカードのトリガーアイコンに X がある（費用 Discard 選択条件等，UMA/W134-093）
    m = re.match(r"^HasTriggerIcon\s+([a-z]+)$", cond)
    if m:
        return t is not None and m.group(1) in (_icons_of(t) if t is not None else [])
    if cond == "InMemory":
        return t is not None and t.zone == "memory"
    if cond == "InWaitingRoom":
        return t is not None and t.zone == "waitingroom"
    if cond == "InHandZone":
        return t is not None and t.zone == "hand"
    if cond == "Alarm":
        return t is not None and t.zone == "clock"
    # 批 AUD-2：このカードがクロックの1番上にあり（アラーム条件；clock[-1] 即时钟最上面，
    #   与 battle._alarm_phase / ClockTopHasAlarm 取法一致）。
    #   解析器由「このカードがクロックの1番上にあり、」产出该条件，而 _eval 原先无分支
    #   ⇒ 落到末尾兜底 return False ⇒ BD/W63-039、GA17/S131-119(+S)、ISC/S110-082(+WIR)、
    #   OVL/S99-088 这 6 张卡的条件恒假，阿兰姆/永续效果永不执行。
    if cond == "AlarmClockTop":
        src = t if t is not None else ctx.source
        if src is None or getattr(src, "zone", None) != "clock":
            return False
        clk = getattr(getattr(src, "owner", None), "clock", None) or []
        return bool(clk) and clk[-1] is src
    if cond == "OpponentHasEarlyPlay":
        return any(c.extra_abilities for c in opp.all_stage_chars())
    if cond == "FacingSourceChar":
        # 目标即 source 正面的对方卡（同列；DDD/S118-091 全场サイド不可授予用）
        if ctx.source is None:
            return False
        sp = getattr(ctx.source, "position", None)
        if sp is None:
            return False
        opp = g.other(p)
        return opp.stage.get(sp % 3) is t
    if cond == "CannotSideAttack":
        return False

    m = re.match(r"^HasTrait\s+(.+)$", cond)
    if m:
        traits = [x.strip() for x in m.group(1).split("|") if x.strip()]
        if "Any" in traits:            # 'HasTrait Any': the card has at least one trait
            return (any(c.traits for c in p.all_stage_chars()) if t is None
                    else bool(t.traits))
        if t is None:
            # standalone: any of your stage characters has one of the traits
            return any(any(_trait_has(c, tr) for tr in traits) for c in p.all_stage_chars())
        return any(_trait_has(t, tr) for tr in traits)
    if cond == "DeclaredLevelMissingAmongMarkers":
        # 「それらのカードに相手の宣言したレベルのカードがないなら」
        # （由 OppDeclareAndMarkersToWR 在搬运时算好；高潮按等级 0 计）
        return bool(getattr(ctx, "declared_level_missing", False))
    m = re.match(r"^NameEquals\s+(.+)$", cond)
    if m:
        if t is None:
            return False
        from .abilities import _opp_lose_all_names_on
        if _opp_lose_all_names_on(g, t):
            return False
        want = _name_key(m.group(1))     # 忽略空格 + 引号归一（卡文直引号 vs 卡面弯引号）
        # [JP372] 「カード名の「X」を**すべて失い**」：原卡名不再参与匹配
        #   （`aliases`／`extra_names`／`_link_as_names` 仍可命中——后两者是「として扱う」的载体）
        _lost = [_name_key(x) for x in (getattr(t, "_lost_names", None) or [])]
        nm = "" if _name_key(t.card.name) in _lost else _name_key(t.card.name)
        if nm == want or any(_name_key(a) == want
                             for a in getattr(t.card, "aliases", [])):
            return True
        if any(_name_key(x) == want
               for x in getattr(t, "extra_names", [])):
            return True
        return any(_name_key(x) == want
                   for x in getattr(t, "_link_as_names", None) or [])
    # NameContains <sub>: 卡名包含指定子串（カード名に「名」を含む）
    m = re.match(r"^NameContains\s+(.+)$", cond)
    if m:
        if t is None:
            return False
        from .abilities import _opp_lose_all_names_on
        if _opp_lose_all_names_on(g, t):
            return False
        sub = _name_key(m.group(1))
        # [JP372] 「カード名の「X」を**すべて失い**」：原卡名不再参与子串匹配
        #   （`aliases` 仍可命中；标记由 `refresh_continuous` 周期清空 ⇒ 条件消失自动失效）
        _lost = [_name_key(x) for x in (getattr(t, "_lost_names", None) or [])]
        _own = "" if _name_key(t.card.name) in _lost else _name_key(t.card.name)
        # [JP372] 「カード名は「Y」として扱う」也应对**子串**查询生效（`NameEquals` 早已检查
        #   `_link_as_names`／`extra_names`，此处补齐，否则「名に「Y」を含む」类效果看不到别名）
        return sub in _own \
            or any(sub in _name_key(a) for a in getattr(t.card, "aliases", [])) \
            or any(sub in _name_key(x)
                   for x in (getattr(t, "_link_as_names", None) or [])) \
            or any(sub in _name_key(x)
                   for x in (getattr(t, "extra_names", None) or []))
    # HasAlarm：『アラーム』を持つキャラ（442 BD/WE42-P14；按卡文本含"アラーム"判定）
    if cond == "HasAlarm":
        return t is not None and "アラーム" in (getattr(t.card, "text", "") or "")
    # TargetsFirstHasAlarm：当前选中目标卡带『アラーム』（BD/W73-021 かわりに加攻）
    if cond == "TargetsFirstHasAlarm":
        t0 = ctx.targets[0] if ctx.targets else None
        return t0 is not None and "アラーム" in (getattr(t0.card, "text", "") or "")
    # MyCharsWithColors A B：己方场上同时存在颜色 A 与 B 的角色（BD/W54-053 黄と緑）
    m = re.match(r"^MyCharsWithColors ([RGBYW]) ([RGBYW])$", cond)
    if m:
        cols = {m.group(1), m.group(2)}
        seen = set()
        for ci in ctx.player.all_stage_chars():
            c = getattr(ci.card, "color", "") or ""
            if c in cols:
                seen.add(c)
        return len(seen) >= 2 or (len(cols) == 1 and len(seen) >= 1)
    # LevelOrClockColorCount <色>：レベル置場かクロック置場に该色卡片的张数（ALL/S127-068 プレイ不能）
    m = re.match(r"^LevelOrClockColorCount ([RGBYW])$", cond)
    if m:
        want = m.group(1)
        cnt = 0
        for ci in list(getattr(ctx.player, "level", None) or []) + list(getattr(ctx.player, "clock", None) or []):
            if (getattr(ci.card, "color", "") or "") == want:
                cnt += 1
        return cnt
    # HasXpOrResonance：『経験』か『共鳴』を持つキャラ（506 BD/W125-080；按卡文本判定）
    if cond == "HasXpOrResonance":
        return t is not None and ("経験" in (getattr(t.card, "text", "") or "")
                                  or "共鳴" in (getattr(t.card, "text", "") or ""))
    m = re.match(r"^ClimaxInZone\s+(.+)$", cond)
    if m:
        # 高潮区（CX置場）有指定名的高潮卡（含 link 同名扱い：_link_as_names）
        want = _name_key(m.group(1))
        for c in p.climax_area:
            nm = _name_key(c.card.name)
            if nm == want or any(_name_key(a) == want
                                 for a in getattr(c.card, "aliases", [])):
                return True
            if any(_name_key(x) == want
                   for x in getattr(c, "_link_as_names", None) or []):
                return True
        return False
    m = re.match(r"^NameContains\s+(.+)$", cond)
    if m:
        if t is None:
            return False
        from .abilities import _opp_lose_all_names_on
        if _opp_lose_all_names_on(g, t):
            return False
        want = _name_key(m.group(1))
        return want in _name_key(t.card.name) \
            or any(want in _name_key(a) for a in getattr(t.card, "aliases", []))
    m = re.match(r"^IsColor\s+(\w+)$", cond)
    if m:
        if t is None:
            return False
        want = m.group(1).lower()
        c = _eff_color(t).lower()   # [JP255] 无色标记生效
        if c == want or c[:1] == want or want[:1] == c:
            return True
        for ec in (list(getattr(t, "extra_colors", None) or [])
                   + list(getattr(t, "_cont_colors", None) or [])):
            ec2 = (ec or "").lower()
            if ec2 == want or ec2[:1] == want or want[:1] == ec2:
                return True
        return False
    # このカードの正面のキャラが[色]か[色]（内層【永】正面色条件，ISC/S110-054/087）
    m = re.match(r"^FacingCharColorIn\s+(.+)$", cond)
    if m:
        want = {x.strip().lower() for x in m.group(1).split("|") if x.strip()}
        src = ctx.source
        if src is None or getattr(src, "position", None) is None:
            return False
        fc = ctx.game.other(ctx.player).stage.get(src.position % 3)
        if fc is None:
            return False
        cols = set()
        c0 = _eff_color(fc).lower()   # [JP255] 无色标记生效
        if c0:
            cols.add(c0)
            cols.add(c0[:1])
        for ec in (list(getattr(fc, "extra_colors", None) or [])
                   + list(getattr(fc, "_cont_colors", None) or [])):
            ec2 = (ec or "").lower()
            if ec2:
                cols.add(ec2)
                cols.add(ec2[:1])
        return bool(cols & want)
    # クライマックスフェイズ中かアタックフェイズ中（RZ/S68-060 観測デバフ フェイズ限定）
    if cond == "MyPhaseClimaxOrAttack":
        return ctx.game.phase in ("climax", "attack")
    # LevelOrLess/CostOrLess <N|X|MyLevel…>：jp 産物大量使用（检索/選卡/窄化条件），
    # 如「レベルＸ以下の《X》のキャラ」→ "HasTrait X && LevelOrLess X"
    m = re.match(r"^LevelOrLess\s+(\w+)$", cond)
    if m:
        if t is None:
            return False
        v = m.group(1)
        return _cmp(t.level, "<=", _x_value(ctx, v) if not v.isdigit() else int(v))
    m = re.match(r"^CostOrLess\s+(\w+)$", cond)
    if m:
        if t is None:
            return False
        v = m.group(1)
        return _cmp(t.card.cost, "<=", _x_value(ctx, v) if not v.isdigit() else int(v))
    # [JP238] PowerOrLess <v>：候选卡**力量** ≤ v（CL/WE04-19「他のあなたのパワーN以下のキャラすべてに」；
    #   与 LevelOrLess/CostOrLess 对称）
    m = re.match(r"^PowerOrLess\s+(\w+)$", cond)
    if m:
        if t is None:
            return False
        _v_pw = m.group(1)
        return _cmp(getattr(t.card, "power", 0) or 0, "<=",
                    _x_value(ctx, _v_pw) if not _v_pw.isdigit() else int(_v_pw))
    m = re.match(r"^CardLevel\s*(==|>=|<=|!=|<|>)\s*(\d+|\w+)$", cond)
    if m:
        if t is None:
            return False
        op, v = m.group(1), m.group(2)
        if v.isdigit():
            return _cmp(t.level, op, int(v))
        return _cmp(t.level, op, _x_value(ctx, v))
    # Cost == N（卡费用比较，如 コスト0以下）
    m = re.match(r"^Cost\s*(==|>=|<=|!=|<|>)\s*(\d+)$", cond)
    if m:
        return t is not None and _cmp(t.card.cost, m.group(1), int(m.group(2)))
    m = re.match(r"^InLocation(Self)?\s+(\w+)$", cond)
    if m:
        zone = m.group(2).lower()
        if m.group(1):
            # [JP249] `InLocationSelf <zone>`：「前/後列に**このカード**がいる」自指条件。
            #   主体恒为能力所属卡（显式 that 优先，供 NarrowTargets 等候选卡场景），
            #   **不**回落到 ctx.targets[0]：事件型 trigger（OnOtherSentFromStageToWR 等）
            #   会把事件主体（离场角色）放进 targets ⇒ 旧写法 `InLocation backstage` 会去
            #   检查「离场角色是否在后列」，与原文「後列に**このカード**がいるなら」相反
            #   （P3/S01-108 实测：src 在后列仍判 False ⇒ 整段被跳过）。
            t = that if that is not None else ctx.source
        elif t is None:
            t = ctx.source   # position checks default to the ability source card
        if t is None:
            return False
        if zone in ("centerstage", "frontstage"):   # 批 FS-2
            return t.zone == "stage" and t in [p.stage[x] for x in (0, 1, 2)]
        if zone == "backstage":
            return t.zone == "stage" and t in [p.stage[x] for x in (3, 4)]
        if cond == "InOpponentCenterStage":
            return t.zone == "stage" and t in [g.other(p).stage[x] for x in (0, 1, 2)]
        if zone == "middlecenterstage":
            # front-center slot (C1) -- 前列中央
            return t.zone == "stage" and t is p.stage[1]
        if zone == "backstage":
            return t.zone == "stage" and t in [p.stage[x] for x in (3, 4)]
        return t.zone == zone
    # 前列中央（对候选卡 t 求值；t.owner 决定所属舞台——对手卡用对手舞台，556 GBF/S134-057 等）
    if cond == "InCenterStage":
        if t is None:
            return False
        owner = getattr(t, "owner", None) or p
        return t.zone == "stage" and t in [owner.stage[x] for x in (0, 1, 2)]
    # 前列にこのカードがいる（己方前列有自身，条件短语映射；历史遗漏补实现）
    if cond == "FrontRowSelf":
        src = that if that is not None else ctx.source   # [JP249] 自指条件：不回落到 targets[0]
        if src is None:
            return False
        owner = getattr(src, "owner", None) or p
        return src.zone == "stage" and src in [owner.stage[x] for x in (0, 1, 2)]
    # LeftOfThis / RightOfThis: 目标卡位于源卡的左/右相邻枞（舞台 5 枞环形编号）
    if cond in ("LeftOfThis", "RightOfThis"):
        src = ctx.source
        tt = t
        if src is None or tt is None or tt.zone != "stage" or src.zone != "stage":
            return False
        owner = getattr(src, "owner", None) or p
        sp = next((k for k, v in owner.stage.items() if v is src), None)
        tp = next((k for k, v in owner.stage.items() if v is tt), None)
        if sp is None or tp is None:
            return False
        if cond == "LeftOfThis":
            return tp == (sp - 1) % 5
        return tp == (sp + 1) % 5
    # 前列の右/左の枠にこのカードがいる（506 BD/W125-050/084）
    if cond in ("FrontRightSelf", "FrontLeftSelf"):
        src = that if that is not None else ctx.source   # [JP249] 自指条件：不回落到 targets[0]
        if src is None:
            return False
        owner = getattr(src, "owner", None) or p
        idx = 2 if cond == "FrontRightSelf" else 0
        return src.zone == "stage" and src is owner.stage[idx]
    # このカードの下に<色>のマーカーがある（506 BD/W125-009 緑マーカー）
    m = re.match(r"^MarkerColorExists\s+(\w+)$", cond)
    if m:
        src = that if that is not None else ctx.source   # [JP249] 自指条件：不回落到 targets[0]
        if src is None:
            return False
        want = m.group(1).lower()
        for mk in (src.markers or []):
            col = (getattr(mk.card, "color", "") or "").lower()
            if col == want or col[:1] == want or want[:1] == col:
                return True
        return False
    # あなたのクロックの1番上に『アラーム』を持つカードがある（382 BD/W95-036 等）
    if cond == "ClockTopHasAlarm":
        return bool(p.clock) and "アラーム" in (getattr(p.clock[-1].card, "text", "") or "")
    # このカードがスタンドしていて（382 BD/W95-112）
    if cond == "SelfStanding":
        src = that if that is not None else ctx.source   # [JP249] 自指条件：不回落到 targets[0]
        return src is not None and getattr(src, "state", "") == "stand"
    # 他のあなたの前列のキャラすべてがスタンドしている（RZ/S46-026；不含自身）
    if cond == "MyFrontOtherAllStanding":
        others = [p.stage[pos] for pos in (0, 1, 2, 3, 4)
                  if p.stage.get(pos) is not None and p.stage[pos] is not ctx.source]
        return bool(others) and all(getattr(c, "state", "") == "stand" for c in others)
    # あなたの手札が相手の手札より少ない（RZ/S55-092）
    if cond == "MyHandLtOpponent":
        return len(p.hand or []) < len((ctx.game.other(p).hand) or [])
    # 己方/对方ストック N 张以上（可选弃牌效果的可执行预检，SE35-37/SE35-27 等）
    m = re.match(r"^MyStockCountGte\s+(\d+)$", cond)
    if m:
        return len(p.stock or []) >= int(m.group(1))
    m = re.match(r"^OpponentStockCountGte\s+(\d+)$", cond)
    if m:
        return len((ctx.game.other(p).stock) or []) >= int(m.group(1))
    # 相手の手札にクライマックスがある（RZ/S46-017 等）
    if cond == "OpponentHandHasClimax":
        opp = ctx.game.other(p)
        return any(getattr(c.card, "is_climax", False) for c in (opp.hand or []))
    if cond == "SelfHandHasClimax":
        # [JP357] WSR：「あなたは自分の手札を公開してよい。そうしたら、それらのカードにCXがあるなら…」
        #   （`OS08/R08-060` 族 2 段；与上行 `OpponentHandHasClimax` 只差对象玩家）
        return any(getattr(c.card, "is_climax", False) for c in (p.hand or []))
    m = re.match(r"^NamedCharInFrontAndBack\s+(.+)$", cond)
    if m:
        # [JP362] WSR：「あなたの、**前列と後列に**「名」がいる」（`OS10/R10-006` 族 3 段；WS 池 0 例）
        #   ——前排（0/1/2）与后排（3/4）**各**至少有一张同名卡。
        # ⚠ 变量名**不能**用 `_nm`：`_nm` 是 effects.py 的模块级函数，在 `_eval` 内赋值会把它
        #   变成整个函数的局部变量 ⇒ 其它分支在赋值前调用 `_nm(...)` 时 UnboundLocalError
        #   （`Climax <名>` 分支曾因此崩：test_state_trans.py）。
        _nm_want = re.sub(r"\s+", "", m.group(1))
        _f = _b = False
        for _i in (0, 1, 2, 3, 4):      # `p.stage` 是 Dict[int, Optional[CardInstance]]
            _c = p.stage.get(_i)            #   （`enumerate(p.stage)` 只会拿到键）
            if _c is None:
                continue
            if re.sub(r"\s+", "", (_c.card.name or "")) != _nm_want:
                continue
            if _i <= 2:
                _f = True
            else:
                _b = True
        return _f and _b
    m = re.match(r"^SelfHandNoCharLevelLte\s+(\d+)$", cond)
    if m:
        # [JP357] 同族另一条件：「それらのカードにレベルN以下のキャラが**ない**なら」
        #   （`OS08/R08-085` 族 2 段）：手牌里**没有**任何 level ≤ N 的角色。
        _lim = int(m.group(1))
        for _c in (p.hand or []):
            _cd = getattr(_c, "card", None)
            if _cd is None or not getattr(_cd, "is_character", False):
                continue
            if (getattr(_cd, "level", 0) or 0) <= _lim:
                return False
        return True
    if cond == "LevelZoneHasCard":
        # [JP357] WSR 経験 变体：「あなたのレベル置場にカードがあり、…」——「有卡」是**独立**
        #   必要条件（等级区为空时 `SumLevelInLevelZone` 为 0，只判 `Compare … OrLess` 会误成立）。
        return bool(getattr(p, "level", None))
    # 己方手牌或舞台有带助太刀能力的角色卡（DDD/S129-042/046 手札自授助太刀条件）
    if cond == "CounterCharInZones":
        for _c in list(p.hand) + list(p.all_stage_chars()):
            if getattr(getattr(_c, "card", None), "backup", None) is not None:
                return True
        return False
    if cond == "HasBackupCard":
        # 卡带助太刀能力（公开/检索判定【カウンター】助太刀卡；DDD/S129-059/077 等）
        _c = t if t is not None else (getattr(ctx, "eval_that", None)
                                       or (ctx.targets[0] if ctx.targets else None))
        return _c is not None and getattr(getattr(_c, "card", None), "backup", None) is not None
    # 手札にこのカードがある（382 BD/W95-083a）
    if cond == "InHandSelf":
        src = that if that is not None else ctx.source   # [JP249] 自指条件：不回落到 targets[0]
        return src is not None and src in (p.hand or [])
    # このターン中イベントをプレイしている（382 BD/W95-073；样式级恒真）
    if cond == "PlayedEventThisTurn":
        # 本回合己方是否打过事件（play_event_ability/play_counter_event 成功时记录，
        # 回合开始清空——game 级 per-player flag）
        g = ctx.game
        played = getattr(g, "_played_event_this_turn", {}) or {}
        return bool(played.get(id(ctx.player), False))
    # このターン中、あなたが「名」をプレイしていない（SMP/W137-095 天善 等减费
    # 条件；记录在 game._played_names_turn，角色登场/事件使用成功时登记）
    m = re.match(r"^PlayedThisTurnName\s+(.+)$", cond)
    if m:
        want = re.sub(r"\s+", "", m.group(1).strip())
        g = ctx.game
        names = getattr(g, "_played_names_turn", {}) or {}
        return any(re.sub(r"\s+", "", nm or "") == want
                   for nm in (names.get(id(ctx.player)) or set()))
    # この効果で相手の控え室に置かれたカードがクライマックス（382 BD/W95-103b）
    if cond == "OpponentMilledClimax":
        return any(c.card.is_climax for c in getattr(ctx, "milled_cards", []) or [])
    # この効果で控え室に置かれたカードの持つ色の合計がN色以上（382 BD/W95-033）
    m = re.match(r"^MilledColorCountGte\s+(\d+)$", cond)
    if m:
        cols = set()
        for c in getattr(ctx, "milled_cards", []) or []:
            col = (getattr(c.card, "color", "") or "").lower()
            if col:
                cols.add(col[:1])
        return len(cols) >= int(m.group(1))
    # あなたの舞台のキャラの持つ色の合計がN色以上（440 BD/WE42 等）
    m = re.match(r"^StageColorCountGte\s+(\d+)$", cond)
    if m:
        cols = set()
        for ci in p.all_stage_chars():
            col = (getattr(ci.card, "color", "") or "").lower()
            if col:
                cols.add(col[:1])
        return len(cols) >= int(m.group(1))
    # 後列の左/右の枠にこのカードがいて（自身位置条件，238 SMP/W60-014/015）
    if cond in ("BackLeftSelf", "BackRightSelf"):
        t0 = that if that is not None else ctx.source    # [JP249] 自指条件：不回落到 targets[0]
        idx = 3 if cond == "BackLeftSelf" else 4
        return (t0 is not None and t0.zone == "stage"
                and t0.owner is p and t0 is p.stage[idx])
    # このカードが手札から舞台に置かれたターン中（238 SMP/W60-083）
    if cond == "PlayedThisTurn":
        t0 = that if that is not None else ctx.source    # [JP249] 自指条件：不回落到 targets[0]
        return t0 is not None and getattr(t0, "played_this_turn", False)
    # 他の《X》のキャラがいる/いない（场上其他角色含特征，双方，238 SMP/W60-090）
    # [NIK-105] 只收**无前缀**的旧形式（`OtherTraitPresent <特征>`，遍历双方）。
    #   带 `HasTrait ` 前缀的形式（jp_effect 现产：`OtherTraitPresent HasTrait ノッカーアップ`）
    #   必须落到下方专用分支（只查己方）；否则整段被当特征名 ⇒ 恒 False
    #   （DCT/S86-084 的 StartAttackPhase 因此「未执行（条件不满足）」）。
    m = re.match(r"^OtherTrait(Present|Absent)\s+(?!HasTrait\s)(.+)$", cond)
    if m:
        t0 = t if t is not None else ctx.source
        want = m.group(2)
        for pl in (p, g.other(p)):
            for ci in pl.all_stage_chars():
                if t0 is not None and ci is t0:
                    continue
                if _trait_has(ci, want):
                    return m.group(1) == "Present"
        return m.group(1) == "Absent"
    # 相手が『集中』を使った時、その効果でCXが控え室に置かれた（238 SMP/W60-060）
    m = re.match(r"^OpponentBrainstormClimaxGte\s+(\d+)$", cond)
    if m:
        return getattr(ctx, "opponent_brainstorm_climax", 0) >= int(m.group(1))
    # 集中めくりでCXが出た（自分の集中，238 SMP/W60-045）
    if cond == "BrainstormedClimaxGte 1":
        return getattr(ctx, "brainstormed_climax", 0) >= 1
    m = re.match(r"^BrainstormedClimaxGte\s+(\d+)$", cond)
    if m:
        return getattr(ctx, "brainstormed_climax", 0) >= int(m.group(1))
    # HasAbility <Assist|記憶…>：卡有对应能力（応援/記憶检索，238 W60-039/084）
    m = re.match(r"^HasAbility\s+(.+)$", cond)
    if m:
        if t is None:
            return False
        want = m.group(1).strip()
        def _has(abl):
            tr = (getattr(abl, "trigger", None) or "")
            if want == "記憶":
                return bool(getattr(abl, "memory_only", False))
            if want == "回想":
                # [JP577] 「回想」不是 trigger，而是**解析时产出的标记**（`Tag ['Recall']`，
                #   落在该卡『回想』能力的 body 顶层）⇒ 直接扫 body。
                for _s in (getattr(abl, "body", None) or []):
                    if getattr(_s, "op", "") == "Tag" and (_s.args or []) and _s.args[0] == "Recall":
                        return True
                return False
            return tr == want or tr.startswith(want + " ") or tr.startswith(want + "_")
        return (any(_has(a) for a in getattr(t, "card", None).abilities if getattr(t, "card", None))
                or any(_has(a) for a in getattr(t, "extra_abilities", []) or []))
    # あなたの前列の中央の枠にカード名に「名」を含むキャラがいる（311 W82-083）
    m = re.match(r"^CenterFrontNameContains\s+(.+)$", cond)
    if m:
        t0 = p.stage.get(1)
        return t0 is not None and m.group(1) in (t0.card.name or "")
    # 他のあなたのカード名に「名」を含むキャラがN枚以上（己方卡名包含角色数，311 W82-051）
    # [JP554] ⚠ 卡面写「**他の**」⇒ 应**排除源卡**。原先它与无「他の」版（`あなたのカード名に…`）
    #   共用同一条件 ⇒ 计数**多了自己这一张**。现拆为两条：本批新增 `…Other`（排除源卡），
    #   无「他の」版（8 张）继续走 `MyNameContainsCount`（含自身是对的）。
    m = re.match(r"^MyNameContainsCountOther\s+(\d+)\s+OrMore\s+(.+)$", cond)
    if m:
        _n = int(m.group(1))
        _sub = m.group(2).strip()
        _src = getattr(ctx, "source", None)
        _c = sum(1 for ci in p.all_stage_chars()
                 if ci is not _src and _sub in (ci.card.name or ""))
        return _c >= _n
    m = re.match(r"^MyNameContainsCount\s+(\d+)\s+OrMore\s+(.+)$", cond)
    if m:
        n = int(m.group(1))
        sub = m.group(2).strip()
        cnt = sum(1 for ci in p.all_stage_chars() if sub in (ci.card.name or ""))
        return cnt >= n
    # 他のあなたの《X》かカード名に「A」…を含むキャラがN枚以上（特征OR名包含混合池计数，
    # BD W47-069 等）；[JP554] 「他の」版同样应**排除源卡** ⇒ 走 `MyTraitOrNameCountOther`。
    m = re.match(r"^MyTraitOrNameCountOther\s+(\d+)\s+OrMore\s+(.+)$", cond)
    if m:
        _n = int(m.group(1))
        _toks = [t for t in m.group(2).split("|") if t]
        _src = getattr(ctx, "source", None)
        _c = sum(1 for c in p.all_stage_chars()
                 if c is not _src
                 and any(t in (c.card.traits or []) or t in (c.card.name or "")
                         for t in _toks))
        return _c >= _n
    m = re.match(r"^MyTraitOrNameCount\s+(\d+)\s+OrMore\s+(.+)$", cond)
    if m:
        n = int(m.group(1))
        toks = [t for t in m.group(2).split("|") if t]
        cnt = sum(1 for c in p.all_stage_chars()
                  if any(t in (c.card.traits or []) or t in (c.card.name or "")
                         for t in toks))
        return cnt >= n
    # あなたの、カード名に「A」を含むキャラと「B」…が別々に1枚ずついるなら
    # （多名各至少1张在场，224 BD/W54-T54/95）
    m = re.match(r"^MyNameContainsAll\s+(.+)$", cond)
    if m:
        want = m.group(1).strip().split()
        names = [ci.card.name or "" for ci in p.all_stage_chars()]
        return all(any(w in nm for nm in names) for w in want)
    m = re.match(r"^WRNameContainsAll\s+(.+)$", cond)
    if m:
        # 控え室にカード名にA〜Dを含むキャラが別々に1枚ずつある（BD/W73-052）
        want = m.group(1).strip().split()
        names = [ci.card.name or "" for ci in p.waiting_room]
        return all(any(w in nm for nm in names) for w in want)
    # このカードのマーカーにカード名に「名」を含むキャラがある（548 W137-040/048）
    m = re.match(r"^MarkerNameContains\s+(.+)$", cond)
    if m:
        if ctx.source is None:
            return False
        sub = m.group(1).strip()
        return any(sub in (mk.card.name or "") for mk in ctx.source.markers)
    # このカードのマーカーが1枚以上ある（548 W137-038 内層 else 分支样式级）
    if cond == "MarkerNameAny":
        return ctx.source is not None and bool(ctx.source.markers)
    # 他のあなたの後列の「名」がN枚以上（548 W137-028）
    m = re.match(r"^OtherBackNameCountGte\s+(\d+)\s+(.+)$", cond)
    if m:
        n = int(m.group(1))
        sub = m.group(2).strip()
        cnt = sum(1 for c in p.back_chars()
                  if c is not ctx.source and sub in (c.card.name or ""))
        return cnt >= n
    # 継承：そのキャラ（刚登场的卡）の下にマーカーがない（548 W137-041/045）
    if cond == "PlayedCardNoMarker":
        tgt = ctx.extra_target
        return tgt is not None and not tgt.markers
    # カードに『継承』タグを持つ能力がある（548 W137-054）
    m = re.match(r"^HasTag\s+(.+)$", cond)
    if m:
        if t is None:
            return False
        want = m.group(1).strip()
        return any(want in getattr(a, "tags", [])
                   for a in list(getattr(t.card, "abilities", None) or []))
    # 公開したカードのレベルがN以上（548 W137-056）
    m = re.match(r"^RevealedCardLevelGte\s+(\d+)$", cond)
    if m:
        lr = getattr(ctx, "last_revealed", None)
        return lr is not None and lr.card.level >= int(m.group(1))
    # 公開したカードのレベルがN以下（556 GBF/S134-020 选项2）
    m = re.match(r"^RevealedCardLevelLte\s+(\d+)$", cond)
    if m:
        lr = getattr(ctx, "last_revealed", None)
        return lr is not None and lr.card.level <= int(m.group(1))
    # 公開したカードが「名」かレベルN以下のキャラ（514 学マス GIM/W124-080/090 等；
    # ≤ 方向须带キャラ性检查，避免 CX/事件 level0 被误判为キャラ）
    m = re.match(r"^RevealedCardNameOrLevelLte\s+(\S+)\s+(\d+)$", cond)
    if m:
        lr = getattr(ctx, "last_revealed", None)
        if lr is None:
            return False
        # [P9c] ① `aliases` 在 CardInstance 上不存在 ⇒ 须 `lr.card.aliases`（否则该支恒假）；
        #   ② `_nm(m).group(1)` 对字符串调 .group ⇒ **必然 AttributeError**（效果链中断）。
        _want = _nm(m.group(1))
        return (any(_nm(a) == _want for a in (getattr(lr.card, "aliases", None) or []))
                or _nm(lr.card.name) == _want
                or (lr.card.is_character and lr.card.level <= int(m.group(2))))
    # 磨入的卡中有レベルN以下の卡（548 W137-021）
    # 磨入的卡中有レベルN以下的卡（548 W137-021）；
    #   [JP424] 增加**可选**卡类型限定 `MilledLevelLte N CardType Character` ——
    #   让「そのカードがレベル0以下の**キャラ**なら」在产物里可见（显示层第 29 条 ②）。
    #   不带后缀时行为与原先**逐字相同**（其它调用点不受影响）。
    m = re.match(r"^MilledLevelLte\s+(\d+)(?:\s+CardType\s+(\w+))?$", cond)
    if m:
        mc = getattr(ctx, "milled_cards", None) or []
        _lvl = int(m.group(1))
        _want_type = (m.group(2) or "").lower()
        return any(c.card.level <= _lvl
                   and (not _want_type
                        or (_want_type == "character" and c.card.is_character))
                   for c in mc)
    # 磨入的卡中有レベルN以上の卡（541 ALL/S127-086）
    m = re.match(r"^MilledLevelGte\s+(\d+)$", cond)
    if m:
        mc = getattr(ctx, "milled_cards", None) or []
        return any(c.card.level >= int(m.group(1)) for c in mc)
    # 控え室にこのカードがあり（此卡在休息室起效果，541 ALL/S127-021/042）
    if cond == "InWaitingRoomSelf":
        return ctx.source is not None and ctx.source.zone == "waitingroom"
    # あなたの前列の中央の枠に他の《X》のキャラがいる（541 ALL/S127-056）
    m = re.match(r"^CenterFrontTraitPresent\s+(.+)$", cond)
    if m:
        t0 = p.stage.get(1)
        return t0 is not None and t0 is not ctx.source and _trait_has(t0, m.group(1))
    # 前列の中央の枠に他のあなたのキャラがいる（UMA/W106-128 等；特徴なし版）
    if cond == "CenterFrontOtherPresent":
        t0 = p.stage.get(1)
        return t0 is not None and t0 is not ctx.source
    # このカードの正面のキャラのレベルがN（541 ALL/S127-057）
    m = re.match(r"^FacingCardLevel\s+([<>=!]+)\s*(\d+)$", cond)
    if m:
        if ctx.source is None:
            return False
        pos = getattr(ctx.source, "position", None)
        if pos is None or pos < 0:
            return False
        fpos = pos % 3
        fc = g.other(p).stage.get(fpos)
        if fc is None:
            return False
        lv = fc.level
        op = m.group(1)
        v = int(m.group(2))
        return {"==": lv == v, "=": lv == v, ">=": lv >= v, "<=": lv <= v,
                ">": lv > v, "<": lv < v, "!=": lv != v}.get(op, False)
    # [JP238] このカードの正面のキャラが特徴を持たない（SY/W08-104；取正面卡方式同 FacingCardLevel，
    #   `pos % 3` 即同列对面；无正面角色 ⇒ False）
    if cond == "FacingHasNoTraits":
        if ctx.source is None:
            return False
        _fpos_o = getattr(ctx.source, "position", None)
        if _fpos_o is None or _fpos_o < 0:
            return False
        _fc_o = g.other(p).stage.get(_fpos_o % 3)
        if _fc_o is None:
            return False
        return not (getattr(_fc_o.card, "traits", None) or [])
    # 己方有マーカーを持つ指定名角色（自分のマーカーを持つ「名」を1枚選び，541 ALL/S127-031/034）
    m = re.match(r"^OwnMarkerNamedChar\s+(.+)$", cond)
    if m:
        nm = m.group(1).strip()
        return any(ci is not ctx.source and _nm(ci.card.name) == _nm(nm) and ci.markers
                   for ci in p.all_stage_chars())
    # この効果で控え室に置かれたカードにCXがある（541 ALL/S127-053）
    if cond == "EffectWRHasClimax":
        mc = getattr(ctx, "milled_cards", None) or []
        return any(c.card.is_climax for c in mc)
    # レベルが相手のレベルより高いキャラ（337 ALL/S76-024）
    if cond == "ThatLevelGtOpponentLevel":
        return t is not None and t.level > g.other(p).level_number
    # 他のあなたのカード名に「A」か「B」…を含むキャラがN枚以上（371 ALL/S90-015/023/099）
    # [JP556] 原注释只提「他の」版，但该条件**也被「無他の」版共用**（`あなたのカード名に「A」か「B」
    #   を含むキャラがいないなら`，6 处）。原实现**固定排除源卡** ⇒ 「他の」版正确，但「無他の」版
    #   （源卡自己就是那两个名字之一时）会**漏算自己**。现拆名：本条件继续服务「他の」版，
    #   新增 `MyNameContainsEitherSelf`（**含**源卡）供「無他の」版。
    m = re.match(r"^MyNameContainsEitherSelf\s+(\d+)\s+OrMore\s+(.+)$", cond)
    if m:
        _n = int(m.group(1))
        _subs = [s for s in m.group(2).split() if s]
        _c = sum(1 for ci in p.all_stage_chars()
                 if any(s in (ci.card.name or "") for s in _subs))
        return _c >= _n
    m = re.match(r"^MyNameContainsEither\s+(\d+)\s+OrMore\s+(.+)$", cond)
    if m:
        n = int(m.group(1))
        subs = [s for s in m.group(2).split() if s]
        cnt = sum(1 for ci in p.all_stage_chars()
                  if ci is not ctx.source and any(s in (ci.card.name or "") for s in subs))
        return cnt >= n
    # クライマックス置場に<色>のクライマックスがある（371 ALL/S90-102）
    m = re.match(r"^ClimaxZoneColor\s+(\w+)$", cond)
    if m:
        want = m.group(1).lower()
        for c in p.climax_area:
            col = (c.card.color or "").lower()
            if col == want or col[:1] == want or want[:1] == col:
                return True
        return False
    # あなたのレベル置場に「A」か「B」がある（371 ALL/S90-094）
    m = re.match(r"^LevelZoneNameEither\s+(.+?)\s+(\S+)$", cond)
    if m:
        a, b = m.group(1), m.group(2)
        return any((a in (c.card.name or "") or b in (c.card.name or ""))
                   for c in p.level)
    # あなたのCX置場に「A」か「B」がある（556 GBF/S134-091）
    m = re.match(r"^ClimaxZoneNameEither\s+(.+?)\s+(\S+)$", cond)
    if m:
        a, b = m.group(1), m.group(2)
        return any((a in (c.card.name or "") or b in (c.card.name or ""))
                   for c in p.climax_area)
    # 他のあなたの「A」と「B」と「C」がいる（556 GBF/S134-108/109：三名各至少1张在场，排除自身）
    m = re.match(r"^MyStageName3\s+(.+?)\s+(\S+)\s+(\S+)$", cond)
    if m:
        want = [m.group(1), m.group(2), m.group(3)]
        have = {n: False for n in want}
        for ci in p.all_stage_chars():
            if ci is ctx.source:
                continue
            nm = ci.card.name or ""
            for n in want:
                if n == nm or n in nm:
                    have[n] = True
        return all(have.values())
    m = re.match(r"^MyStageName4\s+(.+)$", cond)
    if m:
        # 他のあなたの「A」〜「D」4名各至少1在场（BD/W47-036；| 分隔防名字空格）
        want = [x for x in m.group(1).split("|") if x]
        have = {n: False for n in want}
        for ci in p.all_stage_chars():
            if ci is ctx.source:
                continue
            nm = ci.card.name or ""
            for n in want:
                if n == nm or n in nm:
                    have[n] = True
        return all(have.values())
    # あなたの「A」と「B」と「C」と「D」と「E」がいる（187 BD/W47-T11：五名各至少1张在场，含自身）
    m = re.match(r"^MyStageName5\s+(.+?)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)$", cond)
    if m:
        want = [m.group(1), m.group(2), m.group(3), m.group(4), m.group(5)]
        have = {n: False for n in want}
        for ci in p.all_stage_chars():
            nm = ci.card.name or ""
            for n in want:
                if n == nm or n in nm:
                    have[n] = True
        return all(have.values())
    # 公開したカードが《X》のキャラか「名」なら（371 ALL/S90-013/034）
    m = re.match(r"^RevealedTraitOrName\s+(.+)$", cond)
    if m:
        lr = getattr(ctx, "last_revealed", None)
        if lr is None:
            return False
        toks = m.group(1).strip().split()
        nm = re.sub(r"\s+", "", lr.card.name or "")
        if any(re.sub(r"\s+", "", tk) == nm for tk in toks):
            return True
        return any(_trait_has(lr, tk) for tk in toks)
    # 公開したカードがカード名に「名」を含むキャラなら（371 ALL/S90-020）
    m = re.match(r"^RevealedNameContains\s+(.+)$", cond)
    if m:
        lr = getattr(ctx, "last_revealed", None)
        return lr is not None and m.group(1) in (lr.card.name or "")
    m = re.match(r"^ThatCardsLevel\s+([\wX]+)\s+(OrMore|OrLess|Exactly|OrHigher|OrLower)$", cond)
    if m:
        if t is None:
            return False
        v = (_x_value(ctx, m.group(1)) if not m.group(1).isdigit()
             else int(m.group(1)))   # 数字/X/MyLevel 等 token（556 GBF/S134-057 等：レベルＸ以下）
        comp = m.group(2)
        if comp in ("OrMore", "OrHigher"):
            return t.level >= v
        if comp in ("OrLess", "OrLower"):
            return t.level <= v
        return t.level == v
    # LastChosenLevel <N> (OrMore|OrLess): 本效果刚选中的卡等级（选卡后 targets 被
    # MoveCard 清空时仍可判断，526 BD/WE49-50 "選んだキャラのレベルがN以上なら"）
    m = re.match(r"^LastChosenLevel\s+(\d+)\s+(OrMore|OrLess)$", cond)
    if m:
        lv = getattr(ctx, "last_chosen_level", 0)
        if m.group(2) == "OrMore":
            return lv >= int(m.group(1))
        return lv <= int(m.group(1))
    # [NIK-42] TargetsAllSamePower：当前 targets 的角色 power 全相同（NIK/S135-049 选项2
    #   「それらのキャラすべてのパワーが同じなら」）。空/单张视为真。
    if cond == "TargetsAllSamePower":
        _ts = list(ctx.targets or [])
        if len(_ts) <= 1:
            return True
        _pw = [getattr(c, "power", 0) for c in _ts]
        return all(x == _pw[0] for x in _pw)
    # TargetCountGte <N>：当前已选目标数 ≥ N（可选前置动作“选0则后续不执行”，RZ/S68-094 等）
    m = re.match(r"^TargetCountGte\s+(\d+)$", cond)
    if m:
        return len(ctx.targets or []) >= int(m.group(1))
    # CardLevelEqLastChosen: そのキャラと同じレベル（本效果刚选中的卡；RZ/S55-022 段2）
    if cond == "CardLevelEqLastChosen":
        if t is None:
            return False
        return (t.level or 0) == getattr(ctx, "last_chosen_level", -1)
    m = re.match(r"^ThatCardsCost\s+([\wX]+)\s+(OrMore|OrLess|Exactly|OrHigher|OrLower)$", cond)
    if m:
        if t is None:
            return False
        v = (_x_value(ctx, m.group(1)) if not m.group(1).isdigit()
             else int(m.group(1)))   # 数字/X/EffectWRCount 等 token（RZ/S116-021 コストＸ以下）
        comp = m.group(2)
        if comp in ("OrMore", "OrHigher"):
            return t.cost >= v
        if comp in ("OrLess", "OrLower"):
            return t.cost <= v
        return t.cost == v
    # LevelLteMyLevel / CostLteN：该卡等级 ≤ 己方玩家等级 / 费用 ≤ N（492 山札登場等）
    if cond == "LevelLteMyLevel":
        return t is not None and t.level <= p.level
    m = re.match(r"^CostLte(\d+)$", cond)
    if m:
        return t is not None and t.cost <= int(m.group(1))
    # OtherCharsWithTrait <n> <OrMore|OrLess> <inner-cond>: 己方其他角色中满足条件的数量
    m = re.match(r"^OtherCharsWithTrait\s+(\d+)\s+(OrMore|OrLess|Exactly|OrHigher|OrLower)\s+(.+)$", cond)
    if m:
        others = [c for c in p.all_stage_chars() if c is not ctx.source]
        cnt = sum(1 for c in others if _eval(ctx, m.group(3).strip(), that=c))
        comp = m.group(2)
        v = int(m.group(1))
        if comp in ("OrMore", "OrHigher"):
            return cnt >= v
        if comp in ("OrLess", "OrLower"):
            return cnt <= v
        return cnt == v
    # MyCharsWithTrait <n> <OrMore|OrLess> <inner-cond>: 己方全部角色中满足条件的数量
    m = re.match(r"^MyCharsWithTrait\s+(\d+)\s+(OrMore|OrLess|Exactly|OrHigher|OrLower)\s+(.+)$", cond)
    if m:
        cnt = sum(1 for c in p.all_stage_chars() if _eval(ctx, m.group(3).strip(), that=c))
        comp = m.group(2)
        v = int(m.group(1))
        if comp in ("OrMore", "OrHigher"):
            return cnt >= v
        if comp in ("OrLess", "OrLower"):
            return cnt <= v
        return cnt == v
    m = re.match(r"^Compare\s+(\w+)\s+(\d+)\s+(OrMore|OrLess|Exactly|OrHigher|OrLower)$", cond)
    if m:
        what = m.group(1)
        v = int(m.group(2))
        comp = m.group(3)
        if what == "ThatCardsLevel":
            # level of the candidate card being tested (the `that` parameter)
            val = t.level if t is not None else 0
        else:
            val = _x_value(ctx, what)
        if comp in ("OrMore", "OrHigher"):
            return val >= v
        if comp in ("OrLess", "OrLower"):
            return val <= v
        return val == v
    m = re.match(r"^Compare\s+(\w+)\s+(==|>=|<=|!=|<|>)\s+(\d+)$", cond)
    if m:
        val = _x_value(ctx, m.group(1))
        return _cmp(val, m.group(2), int(m.group(3)))
    # Compare <what> X|XValue (OrMore|OrLess|...) -> compare against the X value
    m = re.match(r"^Compare\s+(\w+)\s+([A-Za-z]+)\s+(OrMore|OrLess|Exactly|OrHigher|OrLower)$", cond)
    if m:
        what = m.group(1)
        comp = m.group(3)
        if what == "ThatCardsLevel":
            val = t.level if t is not None else 0
        else:
            val = _x_value(ctx, what)
        x = _num(ctx, m.group(2))
        if comp in ("OrMore", "OrHigher"):
            return val >= x
        if comp in ("OrLess", "OrLower"):
            return val <= x
        return val == x
    m = re.match(r"^(\w+)\s*==\s*(\d+)$", cond)
    if m:
        return _x_value(ctx, m.group(1)) == int(m.group(2))
    # Climax <Name>
    m = re.match(r"^TriggerIcon\s+([a-z]+)$", cond)
    if m:
        if t is None:
            return False
        return m.group(1) in _icons_of(t)
    # TriggerIconCXInWaitingRoom <icon> <n> OrMore|OrLess: 控え室中触发图标CX的数量
    m = re.match(r"^TriggerIconCXInWaitingRoom\s+([a-z]+)\s+(\d+)\s+(OrMore|OrLess)$", cond)
    if m:
        icon = m.group(1)
        cnt = sum(1 for ci in p.waiting_room
                  if ci.card.is_climax and icon in _icons_of(ci))
        v = int(m.group(2))
        return cnt >= v if m.group(3) == "OrMore" else cnt <= v
    # MilledHasTriggerIcon <icon>: 本效果刚磨入的卡中有该触发图标的CX
    m = re.match(r"^MilledHasTriggerIcon\s+([a-z]+)$", cond)
    if m:
        return any(ci.card.is_climax and m.group(1) in _icons_of(ci)
                   for ci in getattr(ctx, "milled_cards", []) or [])
    # DamageRevealedNthIsClimax <N>: 最近一次伤害翻开的第 N 张是高潮卡
    # （KMS/W133-068 第2段「このダメージで山札から公開された4枚目のカードがCXなら…」；
    #  数据来自 Game._deal_damage_impl 暴露的 last_damage_flipped —— 只读，不改结算流程）
    m = re.match(r"^DamageRevealedNthIsClimax\s+(\d+)$", cond)
    if m:
        n = int(m.group(1))
        cards = list(getattr(getattr(ctx, "game", None), "last_damage_flipped", None) or [])
        if len(cards) < n or n < 1:
            return False
        return bool(getattr(cards[n - 1].card, "is_climax", False))
    # MilledLastIsName <名1>|<名2>: 本效果刚移动的最后一张卡的卡名（去空格）匹配其一
    # （KMS/W133-T09 内層「この効果で控え室に置かれたカードが「A」か「B」なら…」）
    m = re.match(r"^MilledLastIsName\s+(.+)$", cond)
    if m:
        wants = [re.sub(r"\s+", "", x) for x in m.group(1).split("|") if x]
        cards = list(getattr(ctx, "milled_cards", None) or [])
        if not cards or not wants:
            return False
        card = getattr(cards[-1], "card", None)
        if card is None:
            return False
        return re.sub(r"\s+", "", card.name or "") in wants
    # MilledLastIsCharOrEventLevelGte <N>: 本效果刚移动的最后一张卡是「角色或事件」且等级 >= N
    # （BAV/W129-042 内层「そのカードがレベル1以上の、キャラかイベントなら…」）
    m = re.match(r"^MilledLastIsCharOrEventLevelGte\s+(\d+)$", cond)
    if m:
        n = int(m.group(1))
        cards = list(getattr(ctx, "milled_cards", None) or [])
        if not cards:
            return False
        card = getattr(cards[-1], "card", None)
        if card is None:
            return False
        # CX 的等级按 0 计（规则），且 CX 既非角色也非事件 ⇒ 种类判断本身已排除
        if not (getattr(card, "is_character", False) or getattr(card, "is_event", False)):
            return False
        return int(getattr(card, "level", 0) or 0) >= n
    # MilledHasName <名>: 本效果刚磨入的卡中有指定名的卡
    m = re.match(r"^MilledHasName\s+(.+)$", cond)
    if m:
        name = m.group(1).strip()
        return any(_nm(ci.card.name) == _nm(name) or name in getattr(ci.card, "aliases", [])
                   for ci in getattr(ctx, "milled_cards", []) or [])
    # MilledHasTrait <X>: 本效果刚磨入的卡中有指定特征的卡
    m = re.match(r"^MilledHasTrait\s+(.+)$", cond)
    if m:
        traits = [x.strip() for x in m.group(1).split("|") if x.strip()]
        return any(any(_trait_has(ci, tr) for tr in traits)
                   for ci in getattr(ctx, "milled_cards", []) or [])
    # MilledHasEvent: 本效果刚磨入的卡中有事件卡
    if cond == "MilledHasEvent":
        return any(ci.card.is_event for ci in getattr(ctx, "milled_cards", []) or [])
    # MilledHasClimax: 本效果刚磨入/翻出的卡中有高潮卡
    if cond == "MilledHasClimax":
        return any(ci.card.is_climax for ci in getattr(ctx, "milled_cards", []) or [])
    # MilledColorPresent <色>: 刚磨入的卡中有指定颜色（151 アイマス W41）
    m = re.match(r"^MilledColorPresent\s+(\w+)$", cond)
    if m:
        want = m.group(1).lower()
        for ci in getattr(ctx, "milled_cards", []) or []:
            col = (ci.card.color or "").lower()
            if col == want or col[:1] == want or want[:1] == col:
                return True
        return False
    # OpponentCharCount <N> OrMore/OrLess（Compare 形式在下方数字比较处理前补：直接支持 "Compare OpponentCharCount N OrMore"）
    m = re.match(r"^Compare\s+OpponentCharCount\s+(\d+)\s+(OrMore|OrLess|Exactly)$", cond)
    if m:
        n = int(m.group(1))
        opp = g.other(p)
        cnt = sum(1 for c in opp.all_stage_chars())
        if m.group(2) == "OrMore":
            return cnt >= n
        if m.group(2) == "OrLess":
            return cnt <= n
        return cnt == n
    # Compare OpponentWRClimaxCount <N> OrMore/OrLess: 对方休息室高潮卡数量（167 アイマス W43）
    m = re.match(r"^Compare\s+OpponentWRClimaxCount\s+(\d+)\s+(OrMore|OrLess|Exactly)$", cond)
    if m:
        n = int(m.group(1))
        cnt = sum(1 for c in g.other(p).waiting_room if c.card.is_climax)
        if m.group(2) == "OrMore":
            return cnt >= n
        if m.group(2) == "OrLess":
            return cnt <= n
        return cnt == n
    # Compare OpponentWRCards <N> OrLess: 对方休息室卡总数（OVL/S99-079）
    m = re.match(r"^Compare\s+OpponentWRCards\s+(\d+)\s+(OrMore|OrLess)$", cond)
    if m:
        cnt = len(g.other(p).waiting_room)
        return cnt >= int(m.group(1)) if m.group(2) == "OrMore" else cnt <= int(m.group(1))
    # Compare MyWRCharsLevelGte <lvl> <N> OrMore|OrLess: 己方休息室中
    # レベル>=lvl 的角色卡数（GIM/W124-004/054 学マス：控室レベルN以上キャラ计数）
    m = re.match(r"^Compare\s+MyWRCharsLevelGte\s+(\d+)\s+(\d+)\s+(OrMore|OrLess)$", cond)
    if m:
        lvl, n = int(m.group(1)), int(m.group(2))
        cnt = sum(1 for c in p.waiting_room if c.is_character and c.level >= lvl)
        return cnt >= n if m.group(3) == "OrMore" else cnt <= n
    # Compare MemoryColorCount <N> OrMore|OrLess: 思い出置場不同颜色种类数
    # （514 学マス GIM/W124-042 起 記憶：思い出の持つ色の合計がN色以上）
    m = re.match(r"^Compare\s+MemoryColorCount\s+(\d+)\s+(OrMore|OrLess)$", cond)
    if m:
        cols = set()
        for ci in getattr(p, "memory", []) or []:
            col = (getattr(ci.card, "color", "") or "").lower()
            if col:
                cols.add(col[:1])
        cnt = len(cols)
        return cnt >= int(m.group(1)) if m.group(2) == "OrMore" else cnt <= int(m.group(1))
    # Compare LevelZoneColorCount <N> OrMore|OrLess: 等级区不同颜色种类数
    # （ISC/S81-015/037 等：レベル置場のカードの持つ色の合計がN色以上）
    m = re.match(r"^Compare\s+LevelZoneColorCount\s+(\d+)\s+(OrMore|OrLess)$", cond)
    if m:
        cols = set()
        for ci in getattr(p, "level", []) or []:
            col = (getattr(ci.card, "color", "") or "").lower()
            if col:
                cols.add(col[:1])
        cnt = len(cols)
        return cnt >= int(m.group(1)) if m.group(2) == "OrMore" else cnt <= int(m.group(1))
    # Compare CardsInClock <N> OrMore|OrLess|OrEqual: 己方时钟区卡数（ISC/S81-T073 等）
    m = re.match(r"^Compare\s+CardsInClock\s+(\d+)\s+(OrMore|OrLess|OrEqual)$", cond)
    if m:
        cnt = len(getattr(p, "clock", []) or [])
        n = int(m.group(1))
        if m.group(2) == "OrMore":
            return cnt >= n
        if m.group(2) == "OrLess":
            return cnt <= n
        return cnt == n
    # Compare LevelZoneFacedownCount <N> OrMore: 己方等级区里向き卡数（ISC/S110-003 経験）
    m = re.match(r"^Compare\s+LevelZoneFacedownCount\s+(\d+)\s+OrMore$", cond)
    if m:
        cnt = sum(1 for ci in getattr(p, "level", []) or []
                  if getattr(ci, "facedown", False))
        return cnt >= int(m.group(1))
    # ThatCardsSoul <N> OrMore/OrLess: 目标（ctx.targets[0] 或 that）的魂力比较
    # （514 学マス GIM/W124-049：そのキャラのソウルが2以上なら）
    m = re.match(r"^ThatCardsSoul\s+(\d+)\s+(OrMore|OrLess)$", cond)
    if m:
        tt = t if t is not None else (ctx.targets[0] if ctx.targets else None)
        if tt is None:
            return False
        soul = int(getattr(tt, "soul", 0) or 0) + int(getattr(tt, "soul_bonus", 0) or 0)
        return soul >= int(m.group(1)) if m.group(2) == "OrMore" else soul <= int(m.group(1))
    # [JP469] MemoryCharsLevelLteGte <等级> <数量>：**思い出置場**里「等级 ≤ L 的**角色**」张数 ≥ M
    #   （`OS12/R12-021`／`-021S`：「あなたの思い出置場のレベル0以下のキャラが500枚以上なら」）
    m = re.match(r"^MemoryCharsLevelLteGte\s+(\d+)\s+(\d+)$", cond)
    if m:
        _lvl = int(m.group(1))
        _need = int(m.group(2))
        _n = 0
        for _ci in p.memory:
            _c = getattr(_ci, "card", None)
            if _c is not None and getattr(_c, "is_character", False) \
                    and int(getattr(_c, "level", 0) or 0) <= _lvl:
                _n += 1
        return _n >= _need
    # HasMarkers: 目标卡持有指示物（ISC/S110-075 マーカーを持つキャラ）
    if cond == "HasMarkers":
        tt = t if t is not None else (ctx.targets[0] if ctx.targets else None)
        return tt is not None and bool(getattr(tt, "markers", None))
    # ClimaxColorInZone <色>: 高潮区有指定颜色CX（167 アイマス W43）
    m = re.match(r"^ClimaxColorInZone\s+(\w+)$", cond)
    if m:
        want = m.group(1).lower()
        for c in p.climax_area:
            col = (c.card.color or "").lower()
            if col == want or col[:1] == want or want[:1] == col:
                return True
        return False
    # HasExperience: 目标卡持有『経験』标记（文本含"経験"）
    if cond == "HasExperience":
        if t is None:
            return False
        txt = (t.card.text or "") + (t.card.name or "")
        return "経験" in txt
    # HasAlarmOrShift: 目标卡持有『アラーム』或『シフト』能力（文本含关键字）
    if cond == "HasAlarmOrShift":
        if t is None:
            return False
        txt = (t.card.text or "") + (t.card.name or "")
        return "アラーム" in txt or "シフト" in txt
    # LevelZoneHasColor <R|B|Y|G>: 己方等级区有该颜色卡（ISC/S81-015/038 等）
    m = re.match(r"^LevelZoneHasColor\s+([A-Z])$", cond)
    if m:
        want = m.group(1).lower()
        return any(((getattr(ci.card, "color", "") or "").lower() or "")[:1] == want
                   for ci in getattr(p, "level", []) or [])
    # OtherRestTraitCharExists <trait>: 其他己方横置《trait》角色在场（ISC/S81-038 等）
    m = re.match(r"^OtherRestTraitCharExists\s+(.+)$", cond)
    if m:
        want = m.group(1).replace(" ", "")
        for ci in p.all_stage_chars():
            if ci is ctx.source:
                continue
            if getattr(ci, "state", "") != "rest":
                continue
            if any((tr or "").replace(" ", "") == want for tr in (ci.traits or [])):
                return True
        return False    # [AUD1] 显式返回：此前无匹配时会**穿透**到尾部兜底（计数污染 +
                        #   有命中后续分支的风险；功能上同为 False）
    # Compare BackRowRestActGte <N>: 己方後列横置且持有【起】能力的角色数 ≥ N
    # （ISC/SE53-42 応援：後列の【レスト】している【起】を持つキャラがN枚以上）
    m = re.match(r"^Compare\s+BackRowRestActGte\s+(\d+)$", cond)
    if m:
        n = int(m.group(1))
        cnt = 0
        for ci in p.back_chars():
            if ci is ctx.source:
                continue
            if getattr(ci, "state", "") != "rest":
                continue
            txt = (getattr(ci.card, "text", "") or "") + "".join(
                (getattr(e, "op", "") or "") for e in (getattr(ci, "extra_abilities", None) or []))
            if "【起】" in txt or "起能力" in txt:
                cnt += 1
        return cnt >= n
        return False
    # OtherCharHasMarkers: 其他己方舞台角色持有标记（ISC/S110-T13 等）
    if cond == "OtherCharHasMarkers":
        for ci in p.all_stage_chars():
            if ci is ctx.source:
                continue
            if getattr(ci, "markers", None):
                return True
        return False
    # OtherHasAlarmShiftChar: 其他己方持有『アラーム』/『シフト』的角色在场
    if cond == "OtherHasAlarmShiftChar":
        for ci in p.all_stage_chars():
            if ci is ctx.source:
                continue
            txt = (getattr(ci, "card", None) and
                   ((ci.card.text or "") + (ci.card.name or ""))) or ""
            if "アラーム" in txt or "シフト" in txt:
                return True
        return False
    # LastDiscarded: 本效果中玩家刚丢弃了手牌（1枚置いたなら 等）
    if cond == "LastDiscarded":
        return bool(getattr(ctx, "discarded_this_effect", False))
    # LastDamageCanceled: 本效果上一次造成的伤害被取消（このダメージがキャンセルされたなら）
    if cond == "LastDamageCanceled":
        return bool(getattr(g, "last_damage_canceled", False))
    # FacingOpponentChar: このカードの正面に相手のキャラがいる
    if cond == "FacingOpponentChar":
        if ctx.source is None:
            return False
        pos = ctx.source.position if getattr(ctx.source, "position", None) is not None else -1
        if pos < 0:
            return False
        fpos = pos % 3
        return g.other(p).stage.get(fpos) is not None
    # FacingCharReversed: このカードの正面のキャラが【リバース】している
    if cond == "FacingCharReversed":
        if ctx.source is None:
            return False
        pos = ctx.source.position if getattr(ctx.source, "position", None) is not None else -1
        if pos < 0:
            return False
        fc = g.other(p).stage.get(pos % 3)
        return fc is not None and fc.state == "reverse"
    # InOpponentCenterStage: 候选/目标卡在对方前列（0/1/2）
    if cond == "InOpponentCenterStage":
        return t is not None and t.zone == "stage" and t in [g.other(p).stage[x] for x in (0, 1, 2)]
    # TargetCharTrait <X>: 候选/目标卡（that）具有特征 X
    m = re.match(r"^TargetCharTrait\s+(.+)$", cond)
    if m:
        return t is not None and any(_trait_has(t, tr) for tr in
                                     [x.strip() for x in m.group(1).split("|") if x.strip()])
    # OtherTraitPresent HasTrait <X>: 他の己方场上有该特征角色
    m = re.match(r"^OtherTraitPresent\s+HasTrait\s+(\S+)$", cond)
    if m:
        # [NIK-105] 支持 `A|B` 多特征（`_trait_has` 自身不拆 `|`）
        _trs = [x for x in m.group(1).split("|") if x]
        return any(c is not ctx.source and any(_trait_has(c, _tr) for _tr in _trs)
                   for c in p.all_stage_chars())
    # OtherTraitCountGte <N> HasTrait <X>: 他の己方场上该特征角色 >= N
    m = re.match(r"^OtherTraitCountGte\s+(\d+)\s+HasTrait\s+(\S+)$", cond)
    if m:
        n = int(m.group(1))
        tr = m.group(2)
        cnt = sum(1 for c in p.all_stage_chars()
                  if c is not ctx.source and _trait_has(c, tr))
        return cnt >= n
    # MemoryTraitCountGte <N> HasTrait <X>: 思い出置場该特征卡 >= N
    m = re.match(r"^MemoryTraitCountGte\s+(\d+)\s+HasTrait\s+(\S+)$", cond)
    if m:
        n = int(m.group(1))
        tr = m.group(2)
        cnt = sum(1 for c in p.memory if _trait_has(c, tr))
        return cnt >= n
    # MemoryColorCountGte <N> <色>: 思い出置場该颜色卡 >= N（色=R/B/Y/G，539 アイマス）
    m = re.match(r"^MemoryColorCountGte\s+(\d+)\s+(\w+)$", cond)
    if m:
        n = int(m.group(1))
        want = m.group(2).lower()
        cnt = 0
        for c in p.memory:
            col = (c.card.color or "").lower()
            if col == want or col[:1] == want or want[:1] == col:
                cnt += 1
        return cnt >= n
    # MemoryNameCountGte <N> <名>: 思い出置場指定名卡 >= N（忽略空格；DDD/S118-082 等）
    m = re.match(r"^MemoryNameCountGte\s+(\d+)\s+(.+)$", cond)
    if m:
        n = int(m.group(1))
        want = re.sub(r"\s+", "", m.group(2).strip())
        cnt = sum(1 for c in p.memory
                  if want and re.sub(r"\s+", "", (c.card.name or "")) == want)
        return cnt >= n
    # Compare MarkerTotal <n> OrLess: 己方所有舞台角色下マーカー总数 <= n（SBY/W114-072）
    m = re.match(r"^Compare MarkerTotal (\d+) OrLess$", cond)
    if m:
        total = sum(len(getattr(ci, "markers", None) or [])
                    for ci in p.all_stage_chars())
        return total <= int(m.group(1))
    # WRClimaxColorCount <N> <色>: 控え室该颜色CX >= N（色=R/B/Y/G，477 アイマス）
    m = re.match(r"^WRClimaxColorCount\s+(\d+)\s+(\w+)$", cond)
    if m:
        n = int(m.group(1))
        want = m.group(2).lower()
        cnt = 0
        for c in p.waiting_room:
            if not c.card.is_climax:
                continue
            col = (c.card.color or "").lower()
            if col == want or col[:1] == want or want[:1] == col:
                cnt += 1
        return cnt >= n
    # MilledAllHasTrait <X>: 刚磨入的卡全部有特征 X（477 アイマス）
    m = re.match(r"^MilledAllHasTrait\s+(.+)$", cond)
    if m:
        milled = getattr(ctx, "milled_cards", None)
        if not milled:
            return False
        wants = [x for x in re.split(r"\s*\|\s*", m.group(1).strip()) if x]
        return all(any(_trait_has(c, w) for w in wants) for c in milled)
    # WRContainsNameAtLeast <N> <名>: 控え室指定名卡 >= N
    m = re.match(r"^WRContainsNameAtLeast\s+(\d+)\s+(.+)$", cond)
    if m:
        n = int(m.group(1))
        name = m.group(2).strip()
        cnt = sum(1 for c in p.waiting_room
                  if _nm(c.card.name) == _nm(name) or name in getattr(c.card, "aliases", []))
        return cnt >= n
    # PlayedThisTurn: このカードが手札から舞台に置かれたターン中
    # PlayedThisTurn: このカードが手札から舞台に置かれたターン中
    if cond == "PlayedThisTurn":
        return ctx.source is not None and getattr(ctx.source, "played_this_turn", False)
    # [JP538] EnteredByEffectThisTurn: **効果で**舞台に置かれたターン中（`RZ/S116-010` 的双源限制句）
    if cond == "EnteredByEffectThisTurn":
        return ctx.source is not None and getattr(ctx.source, "entered_by_effect_this_turn", False)
    # [JP538] PlayedOrEffectThisTurn: 手牌登场 **或** 效果登场（双源条件的合取式）
    if cond == "PlayedOrEffectThisTurn":
        if ctx.source is None:
            return False
        return bool(getattr(ctx.source, "played_this_turn", False)
                    or getattr(ctx.source, "entered_by_effect_this_turn", False))
    # [JP539] DuringClimaxPhase: **当前处于高潮阶段**（`BD/WE35-08` 等：「あなたのクライマックスフェイズ中、
    #   このカードが「X」の効果で舞台に置かれた時」——原先把整句简化成 `OnClimaxPlay`，语义错）。
    #   引擎已有 `game.phase`（`battle.py:134` 置 "climax"），同 `effects.py:15237` 的既有先例。
    if cond == "DuringClimaxPhase":
        return getattr(ctx.game, "phase", "") == "climax"
    # CardType <Character|Event|Climax>: 目标卡的类型
    m = re.match(r"^CardType\s+(\w+)$", cond)
    if m:
        ctype = m.group(1).lower()
        if t is None:
            return False
        if ctype == "event":
            return t.card.is_event
        if ctype == "climax":
            return t.card.is_climax
        if ctype == "character":
            return t.card.is_character
        return False
    if cond == "ClimaxAnyInZone":
        return len(p.climax_area) > 0
    # ClimaxAnyInZoneTriggerIcon <icon>: CX置場有指定触发图标的CX
    m = re.match(r"^ClimaxAnyInZoneTriggerIcon\s+([a-z]+)$", cond)
    if m:
        icon = m.group(1)
        return any(icon in _icons_of(ci)
                   for ci in p.climax_area)
    if cond == "OpponentClimaxAnyInZone":
        return len(opp.climax_area) > 0
    # LevelZoneHasName <名>: 己方等级区有指定名的卡（名忽略空格，与 NameEquals 归一一致）
    m = re.match(r"^LevelZoneHasName\s+(.+)$", cond)
    if m:
        want = re.sub(r"\s+", "", m.group(1).strip())
        return any(re.sub(r"\s+", "", ci.card.name or "") == want
                   or any(re.sub(r"\s+", "", a or "") == want
                          for a in getattr(ci.card, "aliases", []))
                   for ci in p.level)
    # [NIK-33c] LevelZoneHasOtherName <名>: 己方等级区有指定名、且**不是源卡**的卡
    #   経験「レベル置場にこのカードがあり、**他の**あなたのレベル置場に「X」があるなら」用
    #   （LevelZoneHasName 不排除源卡 ⇒ 与 CardInLevelZone 组合会退化为恒真）
    m = re.match(r"^LevelZoneHasOtherName\s+(.+)$", cond)
    if m:
        want = re.sub(r"\s+", "", m.group(1).strip())
        return any(ci is not ctx.source
                   and re.sub(r"\s+", "", ci.card.name or "") == want
                   for ci in p.level)
    # LevelZoneHasTrait <trait>: 己方等级区有《trait》特征的角色卡（514 学マス
    # GIM/W124-069a 等：レベル置場に《音楽》のキャラがあり）
    m = re.match(r"^LevelZoneHasTrait\s+(.+)$", cond)
    if m:
        want = re.sub(r"\s+", "", m.group(1).strip())
        return any(want in [(t or "").replace(" ", "") for t in (ci.traits or [])]
                   for ci in p.level if ci.is_character)
    # MilledHasLevelGte <n>: 磨入的卡中有等级 >= n 的卡（CX 等级按 0 算）
    m = re.match(r"^MilledHasLevelGte\s+(\d+)$", cond)
    if m:
        n = int(m.group(1))
        for ci in getattr(ctx, "milled_cards", []) or []:
            lv = effective_card_level(ci.card)
            if lv >= n:
                return True
        return False
    # Compare MyMilledLevelGtOppMilled: 双方各磨1张时，我方磨入卡等级 > 对方磨入卡等级
    if cond == "Compare MyMilledLevelGtOppMilled":
        my = getattr(ctx, "milled_cards", []) or []
        opp = getattr(ctx, "opp_milled_cards", []) or []
        if not my or not opp:
            return False
        my_lv = max(effective_card_level(ci.card) for ci in my)
        opp_lv = max(effective_card_level(ci.card) for ci in opp)
        return my_lv > opp_lv
    # LastMovedToStock: 上一个移动步骤把目标放入了库存（手札かストック二选一后）
    if cond == "LastMovedToStock":
        lm = getattr(ctx, "last_moved_targets", None)
        return bool(lm) and all(ci.zone == "stock" for ci in lm)
    # [JP249] LastMovedToClock [inner]: 上一步把卡放进了**时钟区**（LS/W05-121
    #   「あなたの山札の上から1枚をクロック置場に置く。そのカードが《双子》のキャラなら…」）
    if cond == "LastMovedToClock":
        lm = getattr(ctx, "last_moved_targets", None)
        return bool(lm) and all(ci.zone == "clock" for ci in lm)
    m = re.match(r"^LastMovedToClock\s+(.+)$", cond)
    if m:
        lm = [ci for ci in (getattr(ctx, "last_moved_targets", None) or [])
              if ci.zone == "clock"]
        return bool(lm) and all(_eval(ctx, m.group(1), ci) for ci in lm)
    # [JP249] この効果で公開した自分のカードのレベル ≥ 相手が公開したカードのレベル
    #   （Fsi/W65-P01「すべてのプレイヤーは山札の上から1枚を公開する」；CX はレベル0扱い）
    # [JP252] 相手が公開した手札に、自分の宣言したレベル（ctx.declared_number）のカードがある
    #   （BF/SPR-P01「それらのカードにあなたの宣言したレベルのカードがあるなら」；CX はレベル0扱い）
    m = re.match(r"^HasAbilityLike\s+(.+)$", cond)
    if m:
        # [JP254] 目标角色持有「文本含该片段」的能力（ZM/W03-103 応援
        #   「…の前のあなたの『【自】アンコール[手札のキャラを1枚控え室に置く]』を持つキャラすべてに」）
        _need = re.sub(r"\s+", "", m.group(1)).replace("［", "[").replace("］", "]")
        if t is None or not _need:
            return False
        try:
            from .abilities import _all_abilities as _aa3
            _abs = _aa3(t) or []
        except Exception:
            _abs = list(getattr(getattr(t, "card", None), "abilities", None) or [])
        for _ab in _abs:
            _txt = (re.sub(r"\s+", "", str(getattr(_ab, "text", "") or ""))
                    .replace("［", "[").replace("］", "]"))
            if _need in _txt:
                return True
        return False
    if cond == "OppRevealedHandHasDeclaredLevel":
        _pool = getattr(ctx, "opp_revealed_hand", None) or []
        _want = getattr(ctx, "declared_number", None)
        if _want is None:
            return False
        _want = int(_want)
        return any((0 if getattr(_ci.card, "is_climax", False)
                    else int(getattr(_ci.card, "level", 0) or 0)) == _want for _ci in _pool)
    if cond == "MyRevealedLevelGteOppRevealed":
        _a = getattr(ctx, "my_revealed", None)
        _b = getattr(ctx, "opp_revealed", None)
        if _a is None or _b is None:
            return False
        _lv = (lambda ci: 0 if getattr(ci.card, "is_climax", False)
               else int(getattr(ci.card, "level", 0) or 0))
        return _lv(_a) >= _lv(_b)
    if cond == "BattleOpponentLevelGtOpponentLevel":
        # バトル相手のレベルが相手のレベルより高い（バトル相手等级 > 对方玩家等级）
        if ctx.source is None or ctx.source.battle_opponent is None:
            return False
        return ctx.source.battle_opponent.level > g.other(p).level_number
    m = re.match(r"^BattleOpponentLevelLte (\d+)$", cond)
    if m:
        # バトル相手のレベルが N 以下（BD/W63-055 等）
        if ctx.source is None or ctx.source.battle_opponent is None:
            return False
        return ctx.source.battle_opponent.level <= int(m.group(1))
    m = re.match(r"^BattleOpponentLevelGte (\d+)$", cond)
    if m:
        # [NIK-87b] バトル相手のレベルが N 以上（助太刀使用后的相手战斗角色条件，
        #   RZ/S46-P04、RZ/S55-P06）。与上一条对称；NIK-86b 曾加过但因同批条件短语
        #   回滚被一并删掉，而 NIK-87 的模板仍在产出该条件 ⇒ 此处补回。
        if ctx.source is None or ctx.source.battle_opponent is None:
            return False
        return ctx.source.battle_opponent.level >= int(m.group(1))
    if cond == "OpponentLevelGteMyLevel":
        # [NIK-89] 相手のレベルがあなたのレベル以上（LB/W06-105）
        return g.other(p).level_number >= p.level_number
    m = re.match(r"^OpponentLevelGte\s+(\d+)$", cond)
    if m:
        # [JP572] 『相手のレベルが N 以上なら』（`STS/W140-037` 的选项 1）
        return _cmp(g.other(p).level_number, ">=", int(m.group(1)))
    m = re.match(r"^OpponentLevelEq\s+(\d+)$", cond)
    if m:
        # [JP572] 『相手のレベルが N なら』（同卡选项 2）
        return _cmp(g.other(p).level_number, "==", int(m.group(1)))
    if cond == "MyHandGtOppHand":
        # [NIK-89] 自分の手札が相手の手札より多い（MK/S11-119）
        return len(p.hand) > len(g.other(p).hand)
    m = re.match(r"^PeekPickedGte (\d+)$", cond)
    if m:
        # [NIK-93] 上一次「看牌顶选牌入手」实际入手数 ≥N（供"手札に加えたなら"分支）
        return int(getattr(ctx, "peek_picked", 0)) >= int(m.group(1))
    m = re.match(r"^CardsInDeckLte (\d+)$", cond)
    if m:
        # [NIK-93] 自己卡组张数 ≤N（ID/W13-123 等）
        return len(p.deck) <= int(m.group(1))
    if cond.startswith("AllMyCharsMatch "):
        # [NIK-90] 自己舞台角色**全部**满足条件（DG/SE17-P02）
        _amc = cond[len("AllMyCharsMatch "):].strip()
        _mc = list(p.all_stage_chars())
        return bool(_mc) and all(_eval(ctx, _amc, that=c) for c in _mc)
    m = re.match(r"^LevelZoneTraitCountGte (\d+) (.+)$", cond)
    if m:
        # [NIK-90] 等级区中指定特征的卡数 ≥N（MK/S33-P11）
        _lzt = m.group(2).strip()
        _lzc = sum(1 for _ci in (p.level or [])
                   if _lzt in (getattr(_ci.card, "traits", None) or []))
        return _lzc >= int(m.group(1))
    # 費用で山札上→控え室に置かれたカードのレベル比較（UMA/W119-018 等）
    m = re.match(r"^CostMillLevel(Gte|Lte)\s+(\d+)$", cond)
    if m:
        lv = getattr(ctx, "cost_mill_level", 0)
        return (lv >= int(m.group(2))) if m.group(1) == "Gte" else (lv <= int(m.group(2)))
    m = re.match(r"^ClockCountGte (\d+)$", cond)
    if m:
        # あなたのクロックが N 枚以上（BD/W73-031 等）
        return len(p.clock) >= int(m.group(1))
    if cond == "ClockTopHasAlarm":
        # あなたのクロックの1番上に『アラーム』を持つカードがある（BD/W73-039 等）
        if not p.clock:
            return False
        return "アラーム" in (getattr(p.clock[0].card, "text", "") or "")
    if cond == "ClockTopHasAlarmShift":
        # あなたのクロックの1番上に『アラーム』か『シフト』を持つカードがある
        # （ISC/S81-101、ISC/S110-108 等）
        if not p.clock:
            return False
        txt = getattr(p.clock[0].card, "text", "") or ""
        return "アラーム" in txt or "シフト" in txt
    if cond == "WRHasEvent":
        # あなたの控え室にイベントがある（BD/W73-060 等）
        return any(getattr(ci.card, "card_type", "") == "event" for ci in p.waiting_room)
    # OpponentStageContainsLevelGte <n>: 对方场上有等级 >= n 的角色
    m = re.match(r"^OpponentStageContainsLevelGte\s+(\d+)$", cond)
    if m:
        n = int(m.group(1))
        return any(c.level >= n for c in opp.all_stage_chars())
    if cond == "InOpponentBackStage":
        # 对方后列（3/4）
        return t is not None and t.zone == "stage" and t in [opp.stage[x] for x in (3, 4)]
    if cond == "InBackStage":
        # 通用「後列」：目标卡位于其 owner 的后列 3/4（对方卡=对方后列）
        # （THP/S130-005 等固化产物用此词；旧版 _eval 缺失导致 targets 被全滤空）
        if t is None or t.zone != "stage":
            return False
        _st = (t.owner.stage if t.owner is not None else {})
        return t in (_st.get(3), _st.get(4))
    if cond == "NoBackstageChars":
        # 己方后列（3/4）无角色
        return p.stage[3] is None and p.stage[4] is None
    if cond == "NoOtherFrontRestChars":
        # 他のあなたの前列のレストしているキャラがいないなら
        for pos in (0, 1, 2):
            ci = p.stage.get(pos)
            if ci is not None and ci is not ctx.source and ci.state == "rest":
                return False
        return True
    if cond == "NoOtherFrontChars":
        # 他のあなたの前列のキャラがいないなら（552/553 東方）
        for pos in (0, 1, 2):
            ci = p.stage.get(pos)
            if ci is not None and ci is not ctx.source:
                return False
        return True
    if cond == "OtherFrontCharsExist":
        # 他のあなたの前列のキャラがいるなら（552/553 東方）
        for pos in (0, 1, 2):
            ci = p.stage.get(pos)
            if ci is not None and ci is not ctx.source:
                return True
        return False
    if cond == "SelfInFront":
        # 前列にこのカードがいる（此卡在前列，552/553 東方）
        return ctx.source is not None and ctx.source in \
            [p.stage.get(pos) for pos in (0, 1, 2)]
    m = re.match(r"^AnyPlayerHasLevel\s+(\d+)$", cond)
    if m:
        # あなたか相手の、レベルN以上のキャラがいて（552/553 東方）
        n = int(m.group(1))
        return (any(c.level >= n for c in p.all_stage_chars())
                or any(c.level >= n for c in opp.all_stage_chars()))
    m = re.match(r"^OtherNamedCharExists\s+(.+)$", cond)
    if m:
        # 他のあなたの「名」がいて（552/553 東方）
        name = m.group(1)
        return any(ci is not ctx.source and _nm(ci.card.name) == _nm(name)
                   for ci in p.all_stage_chars())
    if cond == "TargetHasNoMarker":
        # 対象キャラの下にマーカーがないなら（KJ8/S123-020；样式级→真实条件）
        _tgt = t if t is not None else (ctx.targets[0] if ctx.targets else None)
        return _tgt is not None and not (getattr(_tgt, "markers", None) or [])
    if cond == "MarkersUnderThis":
        # このカードの下にマーカーがあるなら（If 条件包裹在 TargetSelf 之外时回退 source）
        src = that if that is not None else ctx.source   # [JP249] 自指条件：不回落到 targets[0]
        return src is not None and bool(src.markers)
    m = re.match(r"^RevealedHasTrait\s+(.+)$", cond)
    if m:
        # 公开的卡满足特征（552/553 東方）
        rev = getattr(ctx, "last_revealed", None)
        return rev is not None and _trait_has(rev, m.group(1))
    m = re.match(r"^RevealedTraitOrEvent\s+(.+)$", cond)
    if m:
        # 公开的卡满足特征或是事件（552/553 東方）
        rev = getattr(ctx, "last_revealed", None)
        # [P9b] last_revealed 是 CardInstance（L6712/7775/8197）⇒ 须 .card.is_event；
        #   原先直写 rev.is_event ⇒ or 左侧先求值 ⇒ 必然 AttributeError（效果链中断）。
        return rev is not None and (rev.card.is_event or _trait_has(rev, m.group(1)))
    m = re.match(r"^RevealedCardNameOrLevel\s+(\S+)\s+(\d+)$", cond)
    if m:
        # 公开的卡名匹配或等级 >= N（552/553 東方）
        rev = getattr(ctx, "last_revealed", None)
        if rev is None:
            return False
        # [P9c] 同 RevealedCardNameOrLevelLte：别名须取 `rev.card.aliases`；`_nm(m).group(1)` 必然崩。
        _want = _nm(m.group(1))
        return (any(_nm(a) == _want for a in (getattr(rev.card, "aliases", None) or []))
                or _nm(rev.card.name) == _want
                or rev.card.level >= int(m.group(2)))
    if cond.startswith("RevealedHasClimax"):
        # 公开的卡中有高潮（552/553 東方 T06）
        return bool(getattr(ctx, "last_revealed_has_climax", False))
    # MarkerHasName <持有者名> <标记名>: 己方有指定名角色且其下有指定名标记
    m = re.match(r"^MarkerHasName\s+(.+?)\s+(\S+)$", cond)
    if m:
        holder_n, mk_n = m.group(1).strip(), m.group(2).strip()
        for ci in p.all_stage_chars():
            if _nm(ci.card.name) == _nm(holder_n) or holder_n in getattr(ci.card, "aliases", []):
                for mk in ci.markers:
                    if _nm(mk.card.name) == _nm(mk_n) or mk_n in getattr(mk.card, "aliases", []):
                        return True
        return False
    # ClockInZone <名>: 时钟置场中有指定名的卡
    m = re.match(r"^ClockInZone\s+(.+)$", cond)
    if m:
        name = m.group(1).strip()
        return any(_nm(ci.card.name) == _nm(name) or name in getattr(ci.card, "aliases", [])
                   for ci in p.clock)
    # MemoryHasName <名>: 己方回忆区有指定名的卡（名忽略空格，与 NameEquals 归一一致）
    m = re.match(r"^MemoryHasName\s+(.+)$", cond)
    if m:
        want = re.sub(r"\s+", "", m.group(1).strip())
        return any(re.sub(r"\s+", "", ci.card.name or "") == want
                   or any(re.sub(r"\s+", "", a or "") == want
                          for a in getattr(ci.card, "aliases", []))
                   for ci in p.memory)
    # MemoryHasNameAtLeast <n> <名>: 己方回忆区指定名卡 >= n 张（名忽略空格）
    m = re.match(r"^MemoryHasNameAtLeast\s+(\d+)\s+(.+)$", cond)
    if m:
        n = int(m.group(1))
        want = re.sub(r"\s+", "", m.group(2).strip())
        cnt = sum(1 for ci in p.memory
                  if re.sub(r"\s+", "", ci.card.name or "") == want
                  or any(re.sub(r"\s+", "", a or "") == want
                         for a in getattr(ci.card, "aliases", [])))
        return cnt >= n
    # WaitingRoomHasName <名>: 己方休息室有指定名的卡（名忽略空格；OVL/S62-018 等）
    m = re.match(r"^WaitingRoomHasName\s+(.+)$", cond)
    if m:
        want = re.sub(r"\s+", "", m.group(1).strip())
        return any(re.sub(r"\s+", "", ci.card.name or "") == want
                   or any(re.sub(r"\s+", "", a or "") == want
                          for a in getattr(ci.card, "aliases", []))
                   for ci in p.waiting_room)
    # OpponentStockLte <n>: 对手库存 <= n（OVL/S62-061 等）
    m = re.match(r"^OpponentStockLte\s+(\d+)$", cond)
    if m:
        return len(g.other(p).stock) <= int(m.group(1))
    m = re.match(r"^Climax\s+(.+)$", cond)
    if m:
        name = m.group(1).strip()
        for c in p.climax_area:
            if _nm(c.card.name) == _nm(name) or name in getattr(c.card, "aliases", []):
                return True
        return False
    # StageContains N <cond>
    m = re.match(r"^StageContains\s+(\d+)\s+(.+)$", cond)
    if m:
        n = int(m.group(1))
        sub = m.group(2).strip()
        if sub == "Other":
            return sum(1 for c in p.all_stage_chars() if c is not ctx.source) >= n
        if sub == "Any":
            return p.stage_count() >= n
        return sum(1 for c in p.all_stage_chars() if _eval(ctx, sub, that=c)) >= n
    # HandContains N <cond>
    m = re.match(r"^HandContains\s+(\d+)\s+(.+)$", cond)
    if m:
        n = int(m.group(1))
        sub = m.group(2).strip()
        if sub == "Any":
            return len(p.hand) >= n
        return sum(1 for c in p.hand if _eval(ctx, sub, that=c)) >= n
    # WRContains N <cond>
    m = re.match(r"^WRContains\s+(\d+)\s+(.+)$", cond)
    if m:
        n = int(m.group(1))
        sub = m.group(2).strip()
        if sub == "Any":
            return len(p.waiting_room) >= n
        return sum(1 for c in p.waiting_room if _eval(ctx, sub, that=c)) >= n
    # LocationContains <zone> <N> <cond>
    m = re.match(r"^LocationContains\s+(\w+)\s+(\d+)\s+(.+)$", cond)
    if m:
        zone = m.group(1)
        n = int(m.group(2))
        sub = m.group(3).strip()
        pool = _zone_cards(ctx, zone)
        if sub == "Any":
            return len(pool) >= n
        return sum(1 for c in pool if _eval(ctx, sub, that=c)) >= n
    # ---- 批 LANG-4：中文卡池（CyberWS 方言）的高频条件 ----
    # LocationContainsOrLess <zone> <N> <cond>：zone 内满足 cond 的卡 <= N
    #   （「あなたのストックが3枚以下なら」「相手の前列のキャラが2枚以下なら」）
    m = re.match(r"^LocationContainsOrLess\s+(\w+)\s+(\d+)\s+(.+)$", cond)
    if m:
        zone = m.group(1)
        n = int(m.group(2))
        sub = m.group(3).strip()
        pool = _zone_cards(ctx, zone)
        if sub == "Any":
            return len(pool) <= n
        return sum(1 for c in pool if _eval(ctx, sub, that=c)) <= n
    # FaceDown：该卡（that）是里向（指示物「正面朝上のマーカー」判定用）
    if cond == "FaceDown":
        return t is not None and bool(getattr(t, "face_down", False))
    # HasMarker：「このカードの下にマーカーがある」⇒ 自身（source/that）下方指示物非空
    if cond == "HasMarker":
        src = t if t is not None else ctx.source
        return src is not None and bool(getattr(src, "markers", None))
    # HasMarkerWhere <inner>：下方指示物中**存在**满足 inner 的
    #   （「下に黄のマーカーがある」「表向きのマーカーがある」）
    m = re.match(r"^HasMarkerWhere\s+(.+)$", cond)
    if m:
        src = t if t is not None else ctx.source
        if src is None:
            return False
        sub = m.group(1).strip()
        return any(_eval(ctx, sub, that=mk) for mk in (getattr(src, "markers", None) or []))
    # InBattle：「このカードのバトル中」⇒ 正在战斗（battle_opponent 已设）
    if cond == "InBattle":
        src = t if t is not None else ctx.source
        return src is not None and getattr(src, "battle_opponent", None) is not None
    # Phase <Attack|Climax|...>：当前阶段
    m = re.match(r"^Phase\s+(\w+)$", cond)
    if m:
        return str(getattr(ctx.game, "phase", "")).lower() == m.group(1).lower()
    # ---- 批 LANG-13：`True`（恒真；由 `True //注释` 归一化而来） ----
    if cond == "True":
        return True
    # ---- 批 LANG-11：中文池剩余低频条件 ----
    if cond == "InClock":
        _ci = t if t is not None else ctx.source
        return _ci is not None and getattr(_ci, "zone", "") == "clock"
    m = re.match(r"^ThatCardTriggerIconCount\s+([a-z]+)\s+(\d+)$", cond)
    if m:
        # [JP570] 『トリガーアイコンが [[soul.gif]][[soul.gif]] のCX』—— 判定 `that=` 目标卡的
        #   指定图标**出现次数**（`card.triggers` 里同值可重复出现 ⇒ 直接计数）。
        #   ⚠ 顺便清掉此处重复的 `FirstTurnOfGame`（正式定义在其后的 JP568 块，带注释）。
        if t is None:
            return False
        _trs = list(getattr(t.card, "triggers", None) or [])
        return _trs.count(m.group(1)) >= int(m.group(2))
    if cond == "HasTargets":
        return bool(ctx.targets)
    if cond == "CanBeChosen":
        _ci = t if t is not None else ctx.source
        if _ci is None:
            return False
        return not any(getattr(e, "op", None) == "GainSpecialEffect"
                       and "CannotBeTargeted" in (getattr(e, "args", None) or [])
                       for e in getattr(_ci, "extra_abilities", None) or [])
    if cond == "FacingIsReversed":
        _src = t if t is not None else ctx.source
        if _src is None:
            return False
        _pos = next((k for k, c in p.stage.items() if c is _src), None)
        if _pos is None:
            return False
        _foe = ctx.game.front_facing(p, _pos)
        return _foe is not None and getattr(_foe, "state", "") == "reverse"
    m = re.match(r"^InPosition\s+(\w+)$", cond)
    if m:
        _src = t if t is not None else ctx.source
        _pos = next((k for k, c in p.stage.items() if c is _src), None) if _src else None
        if _pos is None:
            return False
        _want = m.group(1).lower()
        if "front" in _want or "centerstage" in _want:
            return _pos in CENTER_STAGE
        if "back" in _want:
            return _pos in BACK_STAGE
        return False
    m = re.match(r"^(CardsInStock|CardsInHand)\s+(\d+)\s+(OrMore|OrLess|OrEqual)$", cond)
    if m:
        _n = len(p.stock) if m.group(1) == "CardsInStock" else len(p.hand)
        _v = int(m.group(2))
        return {"OrMore": _n >= _v, "OrLess": _n <= _v, "OrEqual": _n == _v}[m.group(3)]
    m = re.match(r"^TargetCardsLevel\s+(\d+)\s+(OrLess|OrMore|OrEqual)$", cond)
    if m:
        # 批 LANG-12c：局部名加 `_l11_` 前缀——原先用 `_cmp` 会遮蔽模块级比较函数 `_cmp`
        #   （函数内赋值 ⇒ 变局部 ⇒ `CardLevel >= 3` 判定抛 UnboundLocalError）。
        _l11_v, _l11_rel = int(m.group(1)), m.group(2)
        _l11_pool = [c for c in ctx.targets if c is not None]
        if not _l11_pool:
            return False
        _l11_lv = lambda _c: 0 if _c.card.is_climax else int(getattr(_c.card, "level", 0) or 0)
        if _l11_rel == "OrLess":
            return any(_l11_lv(c) <= _l11_v for c in _l11_pool)
        if _l11_rel == "OrMore":
            return any(_l11_lv(c) >= _l11_v for c in _l11_pool)
        return any(_l11_lv(c) == _l11_v for c in _l11_pool)
    m = re.match(r"^MemoryContainsOrLess\s+(\d+)\s+(.+)$", cond)
    if m:
        _n, _sub = int(m.group(1)), m.group(2).strip()
        _pool = _zone_cards(ctx, "Memory")
        if _sub == "Any":
            return len(_pool) <= _n
        return sum(1 for c in _pool if _eval(ctx, _sub, that=c)) <= _n
    m = re.match(r"^TargetsContainOrLess\s+(\d+)\s+(.+)$", cond)
    if m:
        _n, _sub = int(m.group(1)), m.group(2).strip()
        _pool = [c for c in ctx.targets if c is not None]
        if _sub == "Any":
            return len(_pool) <= _n
        return sum(1 for c in _pool if _eval(ctx, _sub, that=c)) <= _n
    if cond == "HasNoTraits":
        _ci = t if t is not None else ctx.source
        return _ci is not None and not (getattr(_ci.card, "traits", None) or [])
    if cond == "SameNameAsSavedTarget":
        _ci = t if t is not None else ctx.source
        if _ci is None or not ctx.saved_targets:
            return False
        return _nm(getattr(ctx.saved_targets[0].card, "name", "") or "") == \
            _nm(getattr(_ci.card, "name", "") or "")
    if cond == "Attacking":
        # [JP257] 该（候选）卡**正在攻击**：battle.py:512 攻击宣言时置 `attacking=True`，
        #   战斗结束/中止时复位。用于「アタック中のキャラ」的目标筛选 —— direct 攻击时
        #   `battle_opponent` 为空 ⇒ `InBattle` 会把攻击者误排除（GA17/S131-014）。
        _ac = t if t is not None else ctx.source
        return _ac is not None and bool(getattr(_ac, "attacking", False))
    if cond == "DirectAttacking":
        return str(getattr(ctx.game, "current_attack_type", "")) == "direct"
    # ---- 批 LANG-10：HasTempLabel <name> —— 本回合贴上的临时标签 ----
    m = re.match(r"^HasTempLabel\s+(\S+)$", cond)
    if m:
        _ci = t if t is not None else ctx.source
        if _ci is None:
            return False
        _d = getattr(_ci, "_temp_labels", None) or {}
        return _d.get(m.group(1)) == int(getattr(ctx.game, "turn_count", 0) or 0)
    # ---- 批 LANG-9：With <能力描述> ——「擁有該能力的角色」（×35） ----
    m = re.match(r"^With\s+(.+)$", cond)
    if m:
        _src = t if t is not None else ctx.source
        return _char_has_ability(_src, m.group(1).strip())
    # ---- 批 LANG-8：中文方言条件（第二批） ----
    # LocationContainsWithDifferentNames <zone> <N> <cond>：zone 内满足 cond 的**不同卡名**
    #   数 >= N（「レベル置場のカード名が異なる「A」か「B」が2枚以上」；×18）
    m = re.match(r"^LocationContainsWithDifferentNames\s+(\w+)\s+(\d+)\s+(.+)$", cond)
    if m:
        _z, _n, _sub = m.group(1), int(m.group(2)), m.group(3).strip()
        _names = set()
        for _c in _zone_cards(ctx, _z):
            if _sub == "Any" or _eval(ctx, _sub, that=_c):
                _names.add(_nm(getattr(_c.card, "name", "") or ""))
        return len(_names) >= _n
    # StageContains_Other <N> <inner>：除自身外、己方舞台满足 inner 的卡 >= N
    #   （「他の…キャラがいる」；×3）
    m = re.match(r"^StageContains_Other\s+(\d+)\s+(.+)$", cond)
    if m:
        _n, _sub = int(m.group(1)), m.group(2).strip()
        return sum(1 for _c in p.all_stage_chars()
                   if _c is not ctx.source and _eval(ctx, _sub, that=_c)) >= _n
    # FacingIsEmptyOrReversed：正面的角色不存在或已【リバース】（×10）
    if cond == "FacingIsEmptyOrReversed":
        _src = t if t is not None else ctx.source
        if _src is None:
            return False
        _pos = next((k for k, c in p.stage.items() if c is _src), None)
        if _pos is None:
            return False
        _foe = ctx.game.front_facing(p, _pos)
        return _foe is None or getattr(_foe, "state", "") == "reverse"
    # Brainstormed IsClimax：集中翻出的卡中有高潮（= 引擎已有的 BrainstormedClimaxGte 1；×10）
    if cond == "Brainstormed IsClimax":
        return int(getattr(ctx, "brainstormed_climax", 0) or 0) >= 1
    # HasSpecificMarker <名>：此卡下方存在**卡名匹配**的指示物（×4）
    m = re.match(r"^HasSpecificMarker\s+(.+)$", cond)
    if m:
        _src = t if t is not None else ctx.source
        if _src is None:
            return False
        _want = _nm(m.group(1))
        return any(_want in _nm(getattr(mk.card, "name", "") or "")
                   for mk in (getattr(_src, "markers", None) or []))
    # CanMove：「前列の空いている枠に移動できる」⇒ 己方**前列**存在空位
    #   （不要用 game.first_free_stage —— 它的语义是「任意空位/首个空位」，
    #     与卡文「前列の空いている枠」不一致，实测在舞台为空时也返回 -1）
    if cond == "CanMove":
        return any(p.stage.get(pos) is None for pos in CENTER_STAGE)
    # HasTrigger <icon>: the card (t) carries the given trigger icon
    m = re.match(r"^HasTrigger\s+(\w+)$", cond)
    if m:
        if t is None:
            return False
        want = m.group(1)
        inner = TRIGGER_MAP.get(want, TRIGGER_MAP.get(want.title(), want.lower()))
        return inner in _icons_of(t)
    m = re.match(r"^Have\((\d+),?(.*)\)$", cond)
    if m:
        n = int(m.group(1))
        sub = m.group(2).strip()
        return sum(1 for c in p.hand if _eval(ctx, sub, that=c)) + \
               sum(1 for c in p.all_stage_chars() if _eval(ctx, sub, that=c)) >= n
    m = re.match(r"^Have\s+(\d+)\s+(.+)$", cond)
    if m:
        n = int(m.group(1))
        sub = m.group(2).strip()
        return sum(1 for c in p.hand if _eval(ctx, sub, that=c)) + \
               sum(1 for c in p.all_stage_chars() if _eval(ctx, sub, that=c)) >= n
    if cond.startswith("Facing(") and cond.endswith(")"):
        if ctx.source is None:
            return False
        facing = ctx.source.battle_opponent
        if facing is None:
            return False
        return _eval(ctx, cond[7:-1], that=facing)
    if cond.startswith("If(") and cond.endswith(")"):
        return _eval(ctx, cond[3:-1], that)
    if cond == "WRHasEventDiffNameFromSelf":
        # 控室有事件且其卡名与效果源卡不同（あなたの控え室にそのカードと異なる
        # カード名のイベントがあるなら）；source 无卡名时退化为控室有事件
        src_name = re.sub(r"\s+", "", getattr(getattr(ctx, "source", None), "card", None) and
                          (getattr(ctx.source.card, "name", None) or "") or "")
        for ci in p.waiting_room:
            if ci.card.is_event:
                if not src_name or re.sub(r"\s+", "", ci.card.name or "") != src_name:
                    return True
        return False
    m = re.match(r"^CostWRGte\s+(\d+)$", cond)
    if m:
        # この能力のコストで控え室に置かれたカード数（费用段累计）
        return getattr(ctx, "cost_wr_discards", 0) >= int(m.group(1))
    m = re.match(r"^MilledNameContains\s+(.+)$", cond)
    if m:
        # 磨入卡中有卡名包含指定子串（「…にカード名に「X」を含むキャラが…ある」条件）
        sub = re.sub(r"\s+", "", m.group(1).strip())
        if not sub:
            return False
        return any(sub in re.sub(r"\s+", "", c.card.name or "")
                   for c in getattr(ctx, "milled_cards", None) or [])
    # number compare fallback
    m = re.match(r"^(\d+)\s*(==|>=|<=|!=|<|>)\s*(\d+)$", cond)
    if m:
        return _cmp(int(m.group(1)), m.group(2), int(m.group(3)))
    # ---- 补全缺失谓词 ----
    if cond == "AddedToHand":
        # [JP553] `このカードを手札に加えた時` / 卡面「**手札に加えたなら**」（检索/回收后触发）
        #   ⚠ 原先直接 `return True`（注释自称「近似：恒真」）⇒ 玩家**一张都没选到**时
        #     也会照样触发后续（如强制弃 1 张）—— 与卡面「加えたなら」不符。
        #   现改为真判定：读本次检索/回收写入的 `ctx.targets`，其中**确有已入手牌**的卡才为真
        #   （`SearchDeckForTargets` 等算子会把选中卡 `_move` 进 hand 并写 `ctx.targets`）。
        _t = getattr(ctx, "targets", None) or []
        if _t and any(getattr(_c, "zone", "") == "hand" for _c in _t):
            return True
        _pk = getattr(ctx, "peeked", None) or []
        return bool(_pk) and any(getattr(_c, "zone", "") == "hand" for _c in _pk)
    if cond == "AnotherDamageCanceledThisTurn":
        # 其他卡伤害本回合被取消过（简化：最近一次伤害被取消）
        return bool(getattr(ctx.game, "last_damage_canceled", False))
    m = re.match(r"^MyCharDamageCanceledGte\s+(\d+)$", cond)
    if m:
        # [JP502] `OS08/R08-022`／`-022S`：「そのターン中、**あなたのキャラの与えたダメージがN回以上**
        #   キャンセルされたなら」—— 读 `battle.py` 在取消时写入的 `(turn_count, 次数)`；
        #   若记录的回合不是当前回合则视为 0（无需每回合清零）。
        _rec = (getattr(ctx.game, "_dmg_cancel_turn", None) or {}).get(id(p))
        if not _rec or _rec[0] != getattr(ctx.game, "turn_count", 0):
            return False
        return _rec[1] >= int(m.group(1))
    if cond == "SameColumnBackRow":
        # [JP510] `OS12/R12-085`／`-085S`：「このカードの**後列**のキャラを1枚選び、…」
        #   —— **用户裁定**：「同列后列，根据前排位置决定，0对应3，1对应3、4，2对应4」
        #   ⇒ 舞台 3 列：前列 0/1/2、后列 3/4；同列后列 = {0:{3}, 1:{3,4}, 2:{4}}。
        _src = ctx.source
        _t = t if t is not None else (ctx.targets[0] if ctx.targets else None)
        if _src is None or _t is None:
            return False
        _sp = getattr(_src, "position", None)
        _tp = getattr(_t, "position", None)
        if _sp is None or _tp is None:
            return False
        _map = {0: (3,), 1: (3, 4), 2: (4,)}
        return _tp in _map.get(_sp % 3, ())
    if cond == "BattleOpponentLevelLteSelfLevel":
        # バトル相手のレベルがこのカードのレベル以下
        src = ctx.source
        if src is None or src.battle_opponent is None:
            return False
        return src.battle_opponent.card.level <= src.card.level
    m = re.match(r"^BattleOpponentTrait\s+(.+)$", cond)
    if m:
        # バトル相手具有特征
        src = ctx.source
        if src is None or src.battle_opponent is None:
            return False
        return _trait_has(src.battle_opponent, m.group(1))
    if cond == "CenterFrontSelf":
        # 前列中央にこのカードがいる
        src = ctx.source
        if src is None:
            return False
        return p.stage.get(1) is src
    # ---- 引擎缺失实现补丁：条件谓词 ----
    if cond == "LastMovedToHand":
        lm = getattr(ctx, "last_moved_targets", None)
        return bool(lm) and all(ci.zone == "hand" for ci in lm)
    m = re.match(r"^LastMovedCardName\s+(.+)$", cond)
    if m:
        lm = getattr(ctx, "last_moved_targets", None) or []
        if not lm:
            return False
        want = re.sub(r"\s+", "", m.group(1).strip())
        return any(re.sub(r"\s+", "", (ci.card.name or "")) == want
                   or any(re.sub(r"\s+", "", a or "") == want
                          for a in getattr(ci.card, "aliases", []))
                   for ci in lm)
    if cond == "SameNameAsLastMoved":
        # 候选卡名与上一张回手卡相同（DDD/S129-065 同名连锁检索）
        lm = getattr(ctx, "last_moved_targets", None) or []
        if not lm:
            return False
        _c = t if t is not None else (getattr(ctx, "eval_that", None)
                                       or (ctx.targets[0] if ctx.targets else None))
        if _c is None:
            return False
        base = re.sub(r"\s+", "", (getattr(getattr(lm[0], "card", None), "name", None) or ""))
        cand = re.sub(r"\s+", "", (getattr(getattr(_c, "card", None), "name", None) or ""))
        return bool(base) and cand == base
    if cond == "MilledLastSoulOrTreasure":
        # 磨入的最后一张卡带 Soul 图标或为 treasure CX（DDD/S118-023 判定烧）
        mc = getattr(ctx, "milled_cards", None) or []
        if not mc:
            return False
        tg = getattr(getattr(mc[-1], "card", None), "triggers", None) or []
        return "Soul" in tg or "Treasure" in tg
    m = re.match(r"^MilledHasLevelLte\s+(\d+)$", cond)
    if m:
        n = int(m.group(1))
        for ci in getattr(ctx, "milled_cards", []) or []:
            if ci.card.is_character and ci.card.level <= n:
                return True
        return False
    m = re.match(r"^MilledColorCount\s*(>=|<=|==|>|<|!=)\s*(\d+)$", cond)
    if m:
        colors = set()
        for ci in getattr(ctx, "milled_cards", []) or []:
            if ci.card.color:
                colors.add(ci.card.color)
        return _cmp(len(colors), m.group(1), int(m.group(2)))
    m = re.match(r"^MarkerCount\s*(>=|<=|==|>|<|!=)\s*(\d+)$", cond)
    if m:
        src = t if t is not None else ctx.source
        if src is None:
            return False
        return _cmp(len(getattr(src, "markers", None) or []), m.group(1), int(m.group(2)))
    if cond == "TargetHasNoMarker":
        # [JP565] 『その下にマーカーがないなら』（回想）：判定**刚上场的那个角色**（事件主体
        #   = `ctx.extra_target`，无则 `ctx.targets[0]`）其下是否已无 marker。
        _h = getattr(ctx, "extra_target", None) \
            if getattr(ctx, "extra_target", None) is not None \
            else (ctx.targets[0] if getattr(ctx, "targets", None) else None)
        if _h is None:
            return False
        return not (getattr(_h, "markers", None) or [])
    m = re.match(r"^SelfIsMarkerUnderStage(?:\s+(.+))?$", cond)
    if m:
        # [JP566] 「回想」：『マーカー置場にこのカードがあるなら、…このマーカーを持つ舞台の、
        #   《A》か《B》のキャラ…』—— 本卡作为 marker 附在某个（**符合给定特征/名条件的**）
        #   己方舞台角色下。第 2 段（可选）= 对**宿主**的额外筛选（如 `HasTrait 巡遊者|魔王`）。
        _mk2 = ctx.source
        if _mk2 is None or getattr(_mk2, "zone", "") != "marker":
            return False
        _sub2 = (m.group(1) or "").strip()
        _own2 = getattr(_mk2, "owner", None)
        _st2 = getattr(_own2, "stage", None)
        if not hasattr(_st2, "get"):
            return False
        for _p3 in (0, 1, 2, 3, 4):
            _c3 = _st2.get(_p3)
            if _c3 is None or _mk2 not in (getattr(_c3, "markers", None) or []):
                continue
            if not _sub2:
                return True
            try:
                return bool(_eval(ctx, _sub2, that=_c3))
            except Exception:
                return True
        return False
    m = re.match(r"^MemoryPlusMarkerCount\s*(>=|<=|==|>|<|!=)\s*(\d+)$", cond)
    if m:
        # [JP566] 「回想」族：『あなたの、**思い出とマーカー置場**のカードの合計が N 枚以下なら』。
        #   思い出 = `p.memory`；マーカー置場 = 己方**舞台角色**名下、`zone == "marker"` 的卡
        #   （即作为『回想』被放到角色下的那些卡）。
        _mm = len(getattr(p, "memory", None) or [])
        for _c4 in p.all_stage_chars():
            for _mk4 in (getattr(_c4, "markers", None) or []):
                if getattr(_mk4, "zone", "") == "marker":
                    _mm += 1
        return _cmp(_mm, m.group(1), int(m.group(2)))
    m = re.match(r"^AttackerHasSelfAsMarker(?:\s+(.+))?$", cond)
    if m:
        # [JP567] 「回想」族：『このマーカーを持つ舞台の《A》か《B》のキャラが**アタックした時**』。
        #   事件主体（`extra["target"]`）就是**攻击者**（见 `battle.py:656` 的 OnOtherAttacks 广播）
        #   ⇒ 判「攻击者名下持有本卡」；第 2 段（可选）= 对攻击者的额外筛选。
        _atk = getattr(ctx, "extra_target", None)
        if _atk is None :
            _ts = getattr(ctx, "targets", None) or []
            _atk = _ts[0] if _ts else None
        _src3 = ctx.source
        if _atk is None or _src3 is None:
            return False
        if getattr(_src3, "zone", "") != "marker":
            return False
        if _src3 not in (getattr(_atk, "markers", None) or []):
            return False
        _sub3 = (m.group(1) or "").strip()
        if not _sub3:
            return True
        try:
            return bool(_eval(ctx, _sub3, that=_atk))
        except Exception:
            return True
    if cond == "FirstTurnOfGame":
        # [JP568] 『先攻プレイヤーの第1ターンなら』—— 引擎在开局置 `is_first_turn_of_game`
        #   （`game.py:602`），并在先手第一个回合结束后清除。
        return bool(getattr(ctx.game, "is_first_turn_of_game", False))
    if cond == "DrewAny":
        return bool(getattr(ctx, "drew_any", False))
    m = re.match(r"^MyOrOpponentStageLevelGte\s+(\d+)$", cond)
    if m:
        n = int(m.group(1))
        if any(c.card.level >= n for c in p.all_stage_chars()):
            return True
        opp = g.other(p)
        return any(c.card.level >= n for c in opp.all_stage_chars())
    if cond == "NoFacingOpponent":
        src = ctx.source
        if src is None:
            return False
        pos = next((pos for pos in (0, 1, 2) if p.stage.get(pos) is src), None)
        if pos is None:
            return False
        opp = g.other(p)
        return opp.stage.get(pos) is None
    m = re.match(r"^OpponentFrontCount\s*(<=|>=|==|<|>|!=)\s*(\d+)$", cond)
    if m:
        opp = g.other(p)
        cnt = sum(1 for pos in (0, 1, 2) if opp.stage.get(pos) is not None)
        return _cmp(cnt, m.group(1), int(m.group(2)))
    if cond == "AllOppFrontReversed":
        opp = g.other(p)
        front = [opp.stage[pos] for pos in (0, 1, 2) if opp.stage.get(pos) is not None]
        return bool(front) and all(getattr(c, "state", "") == "reverse" for c in front)
    if cond == "PayCostChosen":
        return bool(getattr(ctx, "cost_paid", False))
    m = re.match(r"^RevealedCardTrait\s+(.+)$", cond)
    if m:
        lr = getattr(ctx, "last_revealed", None)
        if lr is None:
            return False
        traits = [x.strip() for x in m.group(1).split("|") if x.strip()]
        return any(_trait_has(lr, tr) for tr in traits)
    m = re.match(r"^RevealedTriggerIcon\s+([a-z]+)$", cond)
    if m:
        lr = getattr(ctx, "last_revealed", None)
        if lr is None:
            return False
        return m.group(1) in (lr.card.triggers or [])
    m = re.match(r"^TriggerIcon\s+([a-z]+)$", cond)
    if m:
        if t is None:
            return False
        return m.group(1) in (getattr(t.card, "triggers", None) or [])
    if cond == "RevealedCardIsEvent":
        lr = getattr(ctx, "last_revealed", None)
        return lr is not None and getattr(lr.card, "is_event", False)
    m = re.match(r"^RevealedCardName\s+(.+)$", cond)
    if m:
        lr = getattr(ctx, "last_revealed", None)
        if lr is None:
            return False
        want = re.sub(r"\s+", "", m.group(1).strip())
        nm = re.sub(r"\s+", "", lr.card.name or "")
        return nm == want or any(re.sub(r"\s+", "", a or "") == want
                                 for a in getattr(lr.card, "aliases", []))
    if cond == "RevealedIsClimax":
        lr = getattr(ctx, "last_revealed", None)
        return lr is not None and getattr(lr.card, "is_climax", False)
    m = re.match(r"^OtherBackRowContainsName\s+(.+)$", cond)
    if m:
        name = re.sub(r"\s+", "", m.group(1).strip())
        for pos in (3, 4):
            ci = p.stage.get(pos)
            if ci is not None and ci is not ctx.source:
                if re.sub(r"\s+", "", (ci.card.name or "")) == name \
                   or any(re.sub(r"\s+", "", a or "") == name
                          for a in getattr(ci.card, "aliases", [])):
                    return True
        return False
    m = re.match(r"^EventsNameContainsInWR\s+(\d+)\s+(.+)$", cond)
    if m:
        n = int(m.group(1))
        sub = re.sub(r"\s+", "", m.group(2).strip())
        cnt = sum(1 for c in p.waiting_room
                  if getattr(c.card, "is_event", False)
                  and sub in re.sub(r"\s+", "", (c.card.name or "")))
        return cnt >= n
    m = re.match(r"^MyNameContainsCount\s+(\d+)\s+OrMore\s+(.+)$", cond)
    if m:
        n = int(m.group(1))
        sub = re.sub(r"\s+", "", m.group(2).strip())
        cnt = sum(1 for c in p.all_stage_chars()
                  if sub in re.sub(r"\s+", "", (c.card.name or "")))
        return cnt >= n
    m = re.match(r"^ClimaxInZoneOrWR\s+(.+)$", cond)
    if m:
        name = m.group(1).strip()
        for ci in list(p.climax_area) + list(p.waiting_room):
            if _nm(ci.card.name) == _nm(name) or name in getattr(ci.card, "aliases", []):
                return True
        return False
    m = re.match(r"^OpponentCharsLte\s+(\d+)$", cond)
    if m:
        opp = g.other(p)
        return len(opp.all_stage_chars()) <= int(m.group(1))
    m = re.match(r"^MyCharsLte\s+(\d+)$", cond)
    if m:
        # あなたのキャラがN枚以下（己方舞台角色数 ≤ N）
        return len(p.all_stage_chars()) <= int(m.group(1))
    m = re.match(r"^OtherMyCharsGte\s+(\d+)$", cond)
    if m:
        cnt = len(p.all_stage_chars())
        if ctx.source is not None and any(c is ctx.source for c in p.all_stage_chars()):
            cnt -= 1
        return cnt >= int(m.group(1))
    m = re.match(r"^OtherMyCharsLte\s+(\d+)$", cond)
    if m:
        # 他のあなたのキャラがN枚以下（己方舞台角色数 - 自身 ≤ N；永效果条件，
        # 556 IMC/W41-101 等——源卡在舞台时不计自身）
        cnt = len(p.all_stage_chars())
        if ctx.source is not None and any(c is ctx.source for c in p.all_stage_chars()):
            cnt -= 1
        return cnt <= int(m.group(1))
    m = re.match(r"^OtherCharLevelGte\s+(\d+)$", cond)
    if m:
        n = int(m.group(1))
        return any(c is not ctx.source and c.card.level >= n
                   for c in p.all_stage_chars())
    # HasBond: 絆を持つキャラ（任一能力 tags 以 Bond 开头；与 abilities.py 絆触发判定同款）
    # HasBond: 絆を持つキャラ（任一能力 tags 以 Bond 开头；与 abilities.py 絆触发判定同款）
    if cond == "HasBond":
        if t is None:
            return False
        def _has_bond_tag(holder) -> bool:
            for _ab in getattr(holder, "abilities", None) or []:
                for _tg in getattr(_ab, "tags", None) or []:
                    if str(_tg).startswith("Bond"):
                        return True
            return False
        if _has_bond_tag(t.card):
            return True
        # 授予/额外能力上的絆标记（絆付与等极罕见，保守覆盖）
        for _ab in getattr(t, "extra_abilities", None) or []:
            for _tg in getattr(_ab, "tags", None) or []:
                if str(_tg).startswith("Bond"):
                    return True
        return False
    # 未知条件：与 `UNSUPPORTED`（未实现 op）对称地计数，便于**动态**审计
    #   （静态扫字面量会漏判「合并正则」实现，如 `^CostMillLevel(Gte|Lte)`、
    #    `^OtherTrait(Present|Absent)` —— 见 `_audit_cond_runtime.py`）。
    _uc = cond.split()[0] if cond.split() else cond
    UNKNOWN_COND[_uc] = UNKNOWN_COND.get(_uc, 0) + 1
    return False


def _cmp(a, op, b) -> bool:
    return {"==": a == b, ">=": a >= b, "<=": a <= b, "!=": a != b, "<": a < b, ">": a > b}.get(op, False)


def _eval_x_set_expr(ctx: EffectContext, expr: str) -> int:
    """[P3f] SetXValue 的表达式求值（* N / - N / + N，原有三条正则原样搬入）。
    抽出的原因：『Ｘはこの能力のコストを払った回数＋N』须在重复支付**之后**重算，
    即 RepeatAbilityCostAnyNumber 需复用同一求值口径。"""
    v = _x_value(ctx, expr)
    # 支持 'expr * N'（如 控え室指定名枚数×1000）
    m = re.match(r"^(.*)\s*\*\s*(\d+)$", expr)
    if m:
        v = _x_value(ctx, m.group(1).strip()) * int(m.group(2))
    # 支持 'expr - N'（如 选中的卡等级 - 1）
    m = re.match(r"^(.*)\s*-\s*(\d+)$", expr)
    if m:
        v = _x_value(ctx, m.group(1).strip()) - int(m.group(2))
    # 支持 'expr + N'（如 公开卡的等级 + 1）
    m = re.match(r"^(.*)\s*\+\s*(\d+)$", expr)
    if m:
        v = _x_value(ctx, m.group(1).strip()) + int(m.group(2))
    return v


def _x_value(ctx: EffectContext, what: str) -> int:
    w = what.strip()
    p = ctx.player
    g = ctx.game
    if w.startswith("PerTarget:ThatCardLevel*"):
        # 『Ｘはそのキャラのレベル×Nに等しい』per-target 等级倍率（AMG/W121-009 等）
        try:
            _mult = int(w[len("PerTarget:ThatCardLevel*"):])
        except ValueError:
            _mult = 0
        _tgt = ctx.eval_that if getattr(ctx, "eval_that", None) is not None else (
            ctx.targets[0] if ctx.targets else None)
        return (_tgt.level if _tgt is not None else 0) * _mult
    if w == "CostRestedSoul":
        # 『Ｘはこの効果のコストでレストしたキャラのソウルに等しい』（Sak/W123-074）
        # 费用横置在 PayCost 阶段完成 ⇒ 效果求值时 ctx.cost_rested 已记录（_execute_step 的 Rest 分支）。
        # 取 CardInstance.soul（property，已含 soul_bonus/cont_soul ⇒ 不再叠加 soul_bonus，避免重复计算）。
        for _ci in (getattr(ctx, "cost_rested", None) or []):
            return int(getattr(_ci, "soul", 0) or 0)
        return 0
    if w == "MyLevel":
        return ctx.player.level_number
    if w == "DeclaredNumber":
        # [JP228] 宣言数：AskDeclaredNumber / OppDeclareMillDraw 均写入 ctx.x_value
        return int(getattr(ctx, "x_value", 0) or 0)
    if w == "SumLevelInLevelZone":
        # あなたのレベル置場のカードのレベルの合計（経験条件）
        return sum(ci.card.level for ci in ctx.player.level)
    if w == "BattleOpponentLevel":
        # 『そのキャラのレベル』（バトル相手卡等级；无则返回 0）
        if ctx.source is not None and ctx.source.battle_opponent is not None:
            return ctx.source.battle_opponent.level
        return 0
    if w == "ThatLevel":
        # 『そのキャラのレベル』（当前选中的目标卡等级；238 SMP/W60-056）
        if ctx.targets:
            return ctx.targets[0].level
        return 0
    if w == "MyAssistCharCount":
        # 『あなたの『応援』を持つキャラの枚数』（己方有応援能力的角色数，238 W60-036）
        return sum(1 for ci in ctx.player.all_stage_chars()
                   if any((getattr(a, "trigger", "") or "") == "Assist"
                          for a in list(getattr(ci.card, "abilities", []) or [])
                          + list(getattr(ci, "extra_abilities", []) or [])))
    if w.startswith("MemoryNameCount ") or w.startswith("MemoryNameCountSum "):
        # 『あなたの思い出置場の「名」の枚数』（238 W60-078）
        # [JP371] `|` 多值：**任一名**匹配即计数（ANM/W138-032 的「「A」**と**「B」の枚数」
        #   合计）；单值时不进 `any` 的分支行为与原实现完全一致（零影响）。
        # [JP450] `MemoryNameCountSum …`（原文写作「**と**」）与 `MemoryNameCount …`（「か」）
        #   **语义相同**（都是合计），拆成两个 token 只为让显示层能区分措辞。
        _pref = ("MemoryNameCountSum " if w.startswith("MemoryNameCountSum ")
                 else "MemoryNameCount ")
        _mnames = [x.strip() for x in w[len(_pref):].split("|") if x.strip()]
        return sum(1 for ci in ctx.player.memory
                   if any(nm == ci.card.name or nm in ci.card.name for nm in _mnames))
    if w.startswith("MemoryLinkDistinctNameCount "):
        # [JP373] あなたの思い出置場の『【リンク】 X』を持つ**異なるカード名**のキャラの枚数
        #   （ANM/W138-033）——按 link 组筛选（卡文含「リンク」且含该组名），再按去空白卡名**去重**。
        _grp = w[len("MemoryLinkDistinctNameCount "):].strip()
        _seen = set()
        for ci in ctx.player.memory:
            _c = ci.card
            if not getattr(_c, "is_character", False):
                continue
            _t = getattr(_c, "text", "") or ""
            if "リンク" not in _t or _grp not in _t:
                continue
            _seen.add(_nm(_c.name))
        return len(_seen)
    if w.startswith("MarkerName2Else1"):
        # 『このカードのマーカーにカード名に「A」か「B」を含むキャラがあるなら2、ないなら1』（548 W137-038）
        parts = w.split()
        a, b = (parts[1] if len(parts) > 1 else ""), (parts[2] if len(parts) > 2 else "")
        if ctx.source is not None:
            for mk in ctx.source.markers:
                nm = mk.card.name or ""
                if a in nm or b in nm:
                    return 2
        return 1
    if w == "MarkersUnder2Else1":
        # 『このカードの下にマーカーがあるなら2、ないなら1』（UMA/W106-T30 ジンクスに挑むお嬢様）
        if ctx.source is not None and getattr(ctx.source, "markers", None):
            return 2
        return 1
    if w == "CostPaidTimes":
        # 『この能力のコストを払った回数』（UMA/W106-108；RepeatCostUpToN が記録）
        return getattr(ctx, "repeat_cost_paid", 0)
    if w.startswith("MarkerCountTierRange"):
        # [NIK-39] 『このカードの下のマーカーの枚数がN1枚以下ならV1、N2枚かN3枚ならV2、N4枚以上ならV3』
        parts = w.split()
        lo_n, lo_v, md_lo, md_hi, md_v, hi_n, hi_v = (int(parts[i]) for i in range(1, 8))
        n = len(getattr(ctx.source, "markers", None) or []) if ctx.source is not None else 0
        if n <= lo_n:
            return lo_v
        if md_lo <= n <= md_hi:
            return md_v
        if n >= hi_n:
            return hi_v
        return md_v
    if w.startswith("MarkerCountTier"):
        # 『このカードの下のマーカーがN1枚以下ならV1、N2枚ならV2、N3枚以上ならV3』（UMA/W119-003）
        parts = w.split()
        lo_n, lo_v, eq_n, eq_v, hi_n, hi_v = (int(parts[i]) for i in range(1, 7))
        n = len(getattr(ctx.source, "markers", None) or []) if ctx.source is not None else 0
        if n <= lo_n:
            return lo_v
        if n == eq_n:
            return eq_v
        if n >= hi_n:
            return hi_v
        return lo_v
    if w == "RevealedLevelSumParity2_1":
        # 『この効果で公開されたカードのレベルの合計が偶数なら2、奇数なら1』（548 W137-020）
        pk = getattr(ctx, "peeked", None) or getattr(ctx, "brainstormed_cards", None) or []
        s = sum(c.card.level for c in pk)
        return 2 if s % 2 == 0 else 1
    if w.startswith("MyTraitCount "):
        # 『あなたの《X》のキャラの枚数』（541 ALL/S127-053；支持 A|B 双特征，382 BD/W95-102）
        tr = w[len("MyTraitCount "):]
        want = [x for x in tr.split("|") if x]
        return sum(1 for ci in ctx.player.all_stage_chars()
                   if any(_trait_has(ci, x) for x in want))
    if w == "StockCount":
        # 『あなたのストックの枚数』（BD/W63-023 等）
        return len(p.stock)
    if w == "EffectWRCount":
        # 『この効果で控え室に置かれたカードの枚数』（RZ/S116-021 记忆宣言 X；
        # StockToWRByDeclared 弃库存后记录的实际枚数）
        return getattr(ctx, "effect_wr_count", 0) or 0
    if w == "MilledCardPower":
        # 『この効果で控え室に置かれたキャラのパワー』（BD/WE35-41：磨入卡パワー）
        mc = getattr(ctx, "milled_cards", None) or []
        if mc:
            return getattr(mc[0].card, "power", 0) or 0
        return 0
    if w.startswith("WRNameCount "):
        # 『あなたの控え室の「名」の枚数』（BD/W54-052 蔵の中にあったもの）
        nm = w[len("WRNameCount "):]
        return sum(1 for ci in p.waiting_room
                   if nm == (ci.card.name or "") or nm in (ci.card.name or "")
                   or any(nm in (a or "") for a in getattr(ci.card, "aliases", [])))
    if w == "WRClimaxCount":
        # 『あなたの控え室のクライマックスの枚数』
        return sum(1 for ci in p.waiting_room if getattr(ci.card, "is_climax", False))
    if w == "AlarmClockStageCount":
        # 『あなたの、クロック置場か舞台の、『アラーム』を持つキャラの枚数』
        pool = list(p.clock) + list(p.all_stage_chars())
        return sum(1 for ci in pool
                   if "アラーム" in (getattr(ci.card, "text", "") or ""))
    if w == "MilledSoulTriggerCount":
        # 『それらのカードのトリガーアイコンのsoulの合計』（541 ALL/S127-097；
        # 公开语境（W73-076 等）磨入为空时回退检视集 ctx.peeked）
        mc = getattr(ctx, "milled_cards", None) or []
        if not mc:
            mc = list(getattr(ctx, "peeked", None) or [])
        return sum(1 for c in mc for t in (c.card.triggers or []) if str(t).lower() == "soul")
    if w.startswith("OtherBackRowTraitCount "):
        # 『他のあなたの後列の《X》のキャラの枚数』（337 ALL/S76-092）
        tr = w[len("OtherBackRowTraitCount "):]
        return sum(1 for ci in ctx.player.back_chars()
                   if ci is not ctx.source and _trait_has(ci, tr))
    if w == "ThisCardLevel":
        # 『このカードのレベル』（371 ALL/S90-082 内層）
        if ctx.source is None:
            return 0
        return ctx.source.level
    if w == "FacingCardCost":
        # 『このカードの正面のキャラのコスト』（正前方角色费用）
        if ctx.source is None:
            return 0
        pos = ctx.source.position if getattr(ctx.source, "position", None) is not None else -1
        if pos < 0:
            return 0
        opp = g.other(p)
        fpos = pos % 3
        fc = opp.stage.get(fpos)
        return fc.card.cost if fc is not None else 0
    if w == "FacingCardLevel":
        # 『このカードの正面のキャラのレベル』（正前方角色等级）
        if ctx.source is None:
            return 0
        pos = ctx.source.position if getattr(ctx.source, "position", None) is not None else -1
        if pos < 0:
            return 0
        opp = g.other(p)
        fpos = pos % 3
        fc = opp.stage.get(fpos)
        return fc.level if fc is not None else 0
    if w == "StockVsOpponent":
        # あなたのストック枚数 - 相手のストック枚数（比較用）
        return len(ctx.player.stock) - len(g.other(ctx.player).stock)
    if w == "BattleOpponentCost":
        # 『このカードのバトル相手のコスト』
        if ctx.source is not None and ctx.source.battle_opponent is not None:
            return ctx.source.battle_opponent.card.cost
        return 0
    if w == "MilledCountClimaxOrLevel0":
        # 『それらのカードの、CXかレベル0以下のカードの枚数』（AMG/W121-T04；+1 由 SetXValue 加数）
        _mc = getattr(ctx, "milled_cards", []) or []
        return sum(1 for ci in _mc if effective_card_level(ci.card) <= 0)
    if w.startswith("OtherTraitCount "):
        # 『他のあなたの《X》のキャラの枚数』（AMG/W121-060）
        _tr = w[len("OtherTraitCount "):].strip()
        return sum(1 for ci in p.all_stage_chars()
                   if ci is not ctx.source and _tr in (ci.card.traits or []))
    if w == "MilledCountClimax":
        # 『それらのカードのCXの枚数』：刚磨入休息室的高潮卡数
        return sum(1 for ci in getattr(ctx, "milled_cards", []) or [] if ci.card.is_climax)
    if w == "MarkersUnderThis":
        # 『このカードの下のマーカーの枚数』（151 アイマス W41）
        if ctx.source is None:
            return 0
        return len(ctx.source.markers)
    if w == "MilledLastLevel":
        # 『そのカードのレベル』（最后磨入的卡等级，CX 按 0 算；
        # 无磨入卡时回退最近公开的卡（公開したカードのレベル条件））
        mc = getattr(ctx, "milled_cards", []) or []
        if not mc:
            pk = getattr(ctx, "peeked", None) or []
            if pk:
                last = pk[0]
                return last.effective_level
            return 0
        last = mc[-1]
        return last.effective_level
        # バトル相手のレベル（能力持有者的对战对手）
        src = ctx.source
        if src is not None and src.battle_opponent is not None:
            return src.battle_opponent.level
        return 0
    if w.startswith("LevelCond "):
        # LevelCond <n> <a> <m> <b>: レベルが n 以上なら a、m 以下なら b（Ｘはあなたのレベルが2以上なら1、1以下なら2）
        parts = w.split()
        try:
            lv = ctx.player.level_number
            n, a, m, b = int(parts[1]), int(parts[2]), int(parts[3]), int(parts[4])
            if lv >= n:
                return a
            if lv <= m:
                return b
        except (ValueError, IndexError):
            return 0
        return 0
    if w == "OpponentLevel" or w == "OpponentsLevel":
        return ctx.game.other(ctx.player).level_number
    if w in ("X", "XValue"):
        return ctx.x_value
    if w == "MyLevel":
        return ctx.player.level_number
    if w == "BrainstormedClimax":
        return ctx.brainstormed_climax
    if w == "TargetCount":
        return len(ctx.targets)
    if w == "CardsInClock":
        return len(ctx.player.clock)
    if w == "CardsInStock":
        return len(ctx.player.stock)
    if w == "CardsInDeck":
        return len(ctx.player.deck)
    if w == "CardsInHand":
        return len(ctx.player.hand)
    if w == "CardsInWaitingRoom":
        return len(ctx.player.waiting_room)
    if w == "ClimaxesInWaitingRoom":
        # 控え室のCX枚数（手札レベル調整等条件用）
        return sum(1 for ci in ctx.player.waiting_room if ci.card.is_climax)
    if w == "OppClimaxesInWaitingRoom":
        # [JP414] **相手**の控え室のCX枚数（`OS08/R08-066`／`-066S`、`OS10/R10-071`／`-071S`
        #   の「相手の控え室のCXがN枚以上/以下なら」手札レベル調整条件）。
        #   与 `ClimaxesInWaitingRoom`（己方）对称；`BothPlayersClimaxesInWR` 是**双方合计**，语义不同。
        _opp_wr = ctx.game.other(ctx.player)
        return sum(1 for ci in _opp_wr.waiting_room if ci.card.is_climax)
    if w == "DistinctClimaxesInWaitingRoom":
        # 控え室の異なるカード名のCX数（手札レベル調整条件用）
        return len({ci.card.name for ci in ctx.player.waiting_room if ci.card.is_climax})
    if w == "BothPlayersClimaxesInWR":
        # あなたか相手の、控え室のCX（双方休息室CX总数）
        opp2 = ctx.game.other(ctx.player)
        return (sum(1 for ci in ctx.player.waiting_room if ci.card.is_climax)
                + sum(1 for ci in opp2.waiting_room if ci.card.is_climax))
    if w == "MyCharsWithTraitCount":
        # あなたの《X》のキャラの枚数（X 变量）
        return 0
    if w.startswith("MyCharsWithTraitCount "):
        # あなたの《X》のキャラの枚数（特征条件）
        cond = w[len("MyCharsWithTraitCount "):].strip()
        return sum(1 for c in ctx.player.all_stage_chars() if _eval(ctx, cond, that=c))
    if w.startswith("MilledCountLevelGte "):
        n2 = int(w[len("MilledCountLevelGte "):].strip() or 0)
        return sum(1 for c in (getattr(ctx, "milled_cards", None) or [])
                   if effective_card_level(c.card) >= n2)
    if w.startswith("MyBackRowTraitCount "):
        tr = w[len("MyBackRowTraitCount "):].strip()
        return sum(1 for pos in (3, 4)
                   if ctx.player.stage.get(pos) is not None
                   and _eval(ctx, "HasTrait " + tr, that=ctx.player.stage[pos]))
    if w.startswith("OtherCharsWithTraitCount "):
        # 他のあなたの《X》のキャラの枚数（特征条件）
        cond = w[len("OtherCharsWithTraitCount "):].strip()
        return sum(1 for c in ctx.player.all_stage_chars()
                   if c is not ctx.source and _eval(ctx, cond, that=c))
    if w.startswith("FrontRowOtherNameCount "):
        # 『他のあなたの前列の「名」の枚数』（OVL/S99-080 等；前排格数=3）
        nm = w[len("FrontRowOtherNameCount "):].strip()
        return sum(1 for pos in CENTER_STAGE
                   if ctx.player.stage.get(pos) is not None
                   and ctx.source is not None
                   and ctx.player.stage[pos] is not ctx.source
                   and (getattr(ctx.player.stage[pos].card, "name", "") or "").strip() == nm)
    if w == "CardsInMemory":
        return len(ctx.player.memory)
    if w == "OpponentWRClimaxCount":
        # 『相手の控え室のクライマックスの枚数』（OVL/S62-076 等）
        opp = g.other(p)
        return sum(1 for c in opp.waiting_room if getattr(c.card, "is_climax", False))
    if w == "MarkerMemorySentCount":
        # 『この効果で思い出にしたカードの枚数』（OVL/S99-028：MarkersToMemory 后记录）
        return getattr(ctx, "marker_memory_count", 0)
    if w.startswith("MemoryDistinctNamesStep "):
        parts = w.split()[1:]
        try:
            n1, a, n2, b = (int(x) for x in parts)
        except ValueError:
            return 0
        names = {(getattr(ci, "card", None) or getattr(ci, "name", "")).name
                 if hasattr(getattr(ci, "card", None), "name") else None
                 for ci in p.memory}
        names.discard(None)
        return a if len(names) <= n1 else b
    if w.startswith("MyStockStep "):
        # 自分のストックがN枚以下ならA、M枚以上ならB（镜像 MemoryDistinctNamesStep；
        # BAV/W129-074/074S/074SP。n2 与镜像对象一样不参与判定，仅保留参数形态一致）
        parts = w.split()[1:]
        try:
            n1, a, n2, b = (int(x) for x in parts)
        except ValueError:
            return 0
        return a if len(p.stock) <= n1 else b
    if w == "DistinctNamesInMemory":
        # 思い出置場の異なるカード名のカードの枚数（记忆区不同卡名数）
        names = {ci.card.name for ci in ctx.player.memory}
        return len(names)
    if w == "OpponentCardsInClock":
        return len(ctx.game.other(ctx.player).clock)
    if w == "MemoryPlusMarkers":
        # 思い出置場とマーカー置場のカードの合計（マーカー=己方舞台角色下的指示物）
        n = len(ctx.player.memory)
        for ci in ctx.player.all_stage_chars():
            n += len(ci.markers)
        return n
    if w == "OpponentCardsInMemory":
        return len(ctx.game.other(ctx.player).memory)
    if w == "TotalSoulTriggers":
        # 本效果中磨入休息室的卡的【灵魂】触发标记合计（丹德莱等）
        return sum(1 for c in ctx.milled_cards if "soul" in c.card.triggers)
    if w.startswith("MilledCountWithoutIcon "):
        # 磨入的卡中，触发图标不含指定图标的张数
        icon = w[len("MilledCountWithoutIcon "):].strip()
        return sum(1 for c in getattr(ctx, "milled_cards", []) or []
                   if icon not in _icons_of(c))
    if w == "Answer":
        # MultipleChoiceQuestion 的选择结果（BD 型卡 'SetXValue Answer' 无操作）
        return ctx.x_value
    if w == "DeclaredNumber":
        # あなたの宣言した数（AskDeclaredNumber 已写入 ctx.x_value）
        return ctx.x_value
    if w == "MarkersUnderThis":
        # the card the condition is being evaluated against (that), falling back
        # to the source when no candidate is in scope
        t = ctx.eval_that if getattr(ctx, "eval_that", None) is not None else ctx.source
        return len(t.markers) if t is not None else 0
    if w == "TotalLevel":
        return ctx.total_level
    if w == "MyCharacters":
        return len(p.all_stage_chars())
    if w == "OpponentStandingCount":
        # 对方站姿角色数（X 用；BD W47-037 相手のスタンドしているキャラの枚数）
        return sum(1 for c in ctx.game.other(p).all_stage_chars()
                   if getattr(c, "state", "") == "stand")
    if w == "OpponentReversedCount":
        # 对方【リバース】角色数（X 用；Sst/W62-051/051SP 相手の【リバース】しているキャラの枚数）
        # 逐行镜像 OpponentStandingCount（`stand`→`reverse`）
        return sum(1 for c in ctx.game.other(p).all_stage_chars()
                   if getattr(c, "state", "") == "reverse")
    if w == "MyNameContainsCount":
        # 己方卡名包含指定子串的角色数（167 アイマス W43）
        name = args[0] if args else ""
        return sum(1 for c in p.all_stage_chars() if name in c.card.name)
    if w == "MyColorCount":
        # 己方舞台指定色角色数（X 用；BD W47-017 緑のキャラの枚数）
        col = (args[0] if args else "").lower()
        return sum(1 for c in p.all_stage_chars()
                   if ((c.card.color or "").lower() == col
                       or (c.card.color or "").lower()[:1] == col
                       or col[:1] == (c.card.color or "").lower()))
    if w == "MyTraitOrNameCount":
        # 己方舞台「特征 或 卡名包含」任一匹配的角色数（X 用；BD W47-050 等
        # 《音楽》かカード名に「明日香」を含むキャラの枚数；tokens 以 | 分隔，
        # 每项：在特征列表则精确、否则按卡名包含子串判定）
        toks = (args[0] if args else "").split("|")
        return sum(1 for c in p.all_stage_chars()
                   if any(t in (c.card.traits or []) or t in (c.card.name or "")
                          for t in toks))
    if w == "OtherNameContainsCount":
        # 己方其他（除源）卡名包含指定子串的角色数（| 分隔多子串，167 アイマス W43）
        name = args[0] if args else ""
        parts = name.split("|")
        return sum(1 for c in p.all_stage_chars()
                   if c is not ctx.source and any(n in c.card.name for n in parts))
    if w == "OtherCharacters":
        # 己方场上"其他"角色（除效果源自身）
        n = len(p.all_stage_chars())
        if ctx.source is not None and ctx.source.zone == "stage":
            n -= 1
        return max(0, n)
    if w == "OpponentCharacters":
        # [JP346] 「相手のキャラの枚数」×N（X 表达式）。解析侧原先误编成 `OtherCharacters`
        #   （＝**己方**场上其他角色）⇒ 原文含该句的 119 张卡求值/卡面都错（`NIK/S135-050`）。
        return len(g.other(p).all_stage_chars())
    if w == "MyFrontCharacters":
        return len(p.center_chars())
    if w == "LinkClimaxInWaitingRoom":
        # 控え室中拥有【リンク】标记的 CX 的"不同卡名"数量
        names = set()
        for ci in p.waiting_room:
            if ci.card.is_climax:
                for ab in ci.card.abilities:
                    if "Link" in getattr(ab, "tags", []):
                        names.add(ci.card.name)
                        break
        return len(names)
    m = re.match(r"^CountInWaitingRoom\s+(.+)$", w)
    if m:
        # 控え室中满足条件的卡数（变量 X 用，如 控え室の「名」の枚数）
        cond = m.group(1).strip()
        return sum(1 for ci in p.waiting_room if _eval(ctx, cond, that=ci))
    m = re.match(r"^MilledCountInWaitingRoom\s+(.+)$", w)
    if m:
        # 『それらのカードの…のキャラの枚数』：本效果刚磨入休息室的卡中满足条件的数量
        cond = m.group(1).strip()
        return sum(1 for ci in getattr(ctx, "milled_cards", []) or [] if _eval(ctx, cond, that=ci))
    if w == "MilledCountLevel0OrLess":
        # 『それらのカードのレベル0以下のカードの枚数』：刚磨入卡中等级0以下的数量
        return sum(1 for ci in getattr(ctx, "milled_cards", []) or []
                   if effective_card_level(ci.card) <= 0)
    if w == "OtherFrontRowCount":
        # 他のあなたの前列のキャラ数（不含此卡）
        return sum(1 for pos in (0, 1, 2)
                   if p.stage.get(pos) is not None and p.stage[pos] is not ctx.source)
    if w == "OpponentFrontRowCount":
        # 相手の前列のキャラ数
        opp = g.other(ctx.player)
        return sum(1 for pos in (0, 1, 2) if opp.stage.get(pos) is not None)
    if w == "ThatCardsLevel":
        t = ctx.eval_that if getattr(ctx, "eval_that", None) is not None else (ctx.targets[0] if ctx.targets else None)
        return t.level if t is not None else 0
    if w == "ThatCardLevel":
        # 与 ThatCardsLevel 同义（X 定义句『そのキャラのレベル』）
        t = ctx.eval_that if getattr(ctx, "eval_that", None) is not None else (ctx.targets[0] if ctx.targets else None)
        return t.level if t is not None else 0
    if w == "ThatCardSoul":
        # 『そのキャラのソウル』（选中的卡 / eval_that 的魂）
        t = ctx.eval_that if getattr(ctx, "eval_that", None) is not None else (ctx.targets[0] if ctx.targets else None)
        return t.soul if t is not None else 0
    if w == "SelfSoul":
        # 『このカードのソウル』（源卡魂）
        return ctx.source.soul if ctx.source is not None else 0
    if w == "SumLevelOfMilled":
        # 『それらのカードのレベルの合計』（本效果刚磨入休息室的卡等级合计）
        return sum(c.level for c in getattr(ctx, "milled_cards", []) or [])
    if w == "SumLevelOfTargets":
        # [JP249] 『それらのキャラのレベルの合計』＝当前 `ctx.targets`（刚选中的角色）等级合计
        #   （DG/SE17-P01：「自分のキャラを2枚選び【レスト】する…Ｘはそれらのキャラのレベルの合計」）
        return sum(int(getattr(c, "level", 0) or 0) for c in (ctx.targets or []))
    if w.startswith("MilledTraitCount "):
        # 『この効果で控え室に置かれた《X》のキャラの枚数』（556 GBF/S134-057；支持 ×N 乘数，506 BD/W125-055；
        # 双特征《A》か《B》用 A|B 分隔，OVL/S99-058 等）
        expr = w[len("MilledTraitCount "):].strip()
        mult = 1
        mm = re.search(r"\*(\d+)$", expr)
        if mm:
            mult = int(mm.group(1))
            expr = expr[:mm.start()].strip()
        traits = [x for x in re.split(r"\|", expr) if x]
        return sum(1 for c in getattr(ctx, "milled_cards", []) or []
                   if any(_trait_has(c, t) for t in traits)) * mult
    if w.startswith("MilledColorCharCount "):
        # [JP248] 『この効果で控え室に置かれた<色>のキャラの枚数』（RSL/SE38-P02）
        #   颜色口径与 `MilledColorCount` 条件一致（首字母比对，兼容 Blue/Blue 全称与单字母）。
        _col = w[len("MilledColorCharCount "):].strip().lower()
        return sum(1 for c in getattr(ctx, "milled_cards", []) or []
                   if getattr(c.card, "is_character", False)
                   and (getattr(c.card, "color", "") or "").lower()[:1] == _col[:1])
    if w == "DistinctMarkerNames":
        # 『このカードの下の異なるカード名のマーカーの枚数』（556 GBF/S134-002）
        if ctx.source is None:
            return 0
        return len({m.card.name for m in (ctx.source.markers or []) if m is not None})
    if w == "StageColorCount":
        # 『あなたの舞台のキャラの持つ色の合計』（382 BD/W95-024/056/089/090：不同颜色种类数）
        cols = set()
        for ci in p.all_stage_chars():
            col = (getattr(ci.card, "color", "") or "").lower()
            if col:
                cols.add(col[:1])
        return len(cols)
    if w == "MemoryColorCount":
        # 『あなたの思い出（置場）のカードの持つ色の合計』（514 学マス GIM/W124-085 等：
        # 思い出置場卡片的不同颜色种类数）
        cols = set()
        for ci in getattr(p, "memory", []) or []:
            col = (getattr(ci.card, "color", "") or "").lower()
            if col:
                cols.add(col[:1])
        return len(cols)
    if w.startswith("MemoryTraitCount "):
        # 『あなたの思い出置場の《X》のキャラの枚数』（514 学マス GIM/W124-071a 等）
        want = (w[len("MemoryTraitCount "):] or "").replace(" ", "")
        return sum(1 for ci in getattr(p, "memory", []) or []
                   if any((t or "").replace(" ", "") == want for t in (ci.traits or [])))
    if w == "MilledAlarmCount":
        # 『それらのカードの『アラーム』を持つカードの枚数』（440 BD/WE42-051）
        return sum(1 for c in getattr(ctx, "milled_cards", []) or []
                   if "アラーム" in (getattr(c.card, "text", "") or ""))
    if w == "MilledAlarmShiftCount":
        # 『それらのカードの『アラーム』か『シフト』を持つカードの合計』
        # （ISC/S81-088 等：磨入卡中持有任一能力标记的张数）
        return sum(1 for c in getattr(ctx, "milled_cards", []) or []
                   if "アラーム" in (getattr(c.card, "text", "") or "")
                   or "シフト" in (getattr(c.card, "text", "") or ""))
    if w == "PeekedAlarmShiftCount":
        # 『それらのカード（公開したカード）の『アラーム』か『シフト』を持つカードの合計』
        # （ISC/S81-088 山札上6枚公開→シャッフル→Xダメージ；公开卡放 ctx.peeked）
        return sum(1 for c in getattr(ctx, "peeked", []) or []
                   if "アラーム" in (getattr(c.card, "text", "") or "")
                   or "シフト" in (getattr(c.card, "text", "") or ""))
    if w.startswith("PeekedNamedCount:"):
        # 『それらのカード（公開したカード）の、「A」か「B」か「C」の合計』
        # （KMS/W133-T17：山札上9枚公開→シャッフル→Xダメージ；公开卡在 ctx.peeked）
        wants = [re.sub(r"\s+", "", x) for x in w.split(":", 1)[1].split("|") if x]
        return sum(1 for c in getattr(ctx, "peeked", []) or []
                   if re.sub(r"\s+", "", c.card.name or "") in wants)
    if w == "OppMilledCountClimax":
        # 『それらのカードのCXの枚数』（相手磨入版；KMS/W133-067）
        return sum(1 for ci in getattr(ctx, "opp_milled_cards", []) or []
                   if ci.card.is_climax)
    if w == "LevelZoneColorCount":
        # 『あなたのレベル置場のカードの持つ色の合計』（ISC/S81-085 等：等级区不同颜色种类数）
        cols = set()
        for ci in getattr(p, "level", []) or []:
            col = (getattr(ci.card, "color", "") or "").lower()
            if col:
                cols.add(col[:1])
        return len(cols)
    if w == "CostDiscardColorCount":
        # 『この能力のコストで控え室に置かれたカードの持つ色の合計』（BD/W73-006、BD/WE42-025 等 8 张）
        #   [JP240] 原为**硬编码 0**（样式级占位）⇒ X 恒 0、`Burn ['X']` 一点伤害都不打：
        #   解析成功但语义错。现按费用实际送控的卡（`_cost_wr_note` 记录）求颜色合计
        #   ——「持つ色の合計」＝各卡拥有颜色数的和；WS 卡基本单色 ⇒ 等价于「有色的卡数」。
        return sum(1 for ci in (getattr(ctx, "cost_wr_cards", None) or [])
                   if (getattr(getattr(ci, "card", None), "color", "") or ""))
    if w == "CostDiscardedCharCount":
        # 『この能力のコストで控え室に置かれたキャラの枚数』（VA/WPR-P03；×N 乘数由 SetXValue 第三参给）
        return sum(1 for ci in (getattr(ctx, "cost_wr_cards", None) or [])
                   if getattr(getattr(ci, "card", None), "is_character", False))
    if w.startswith("MyNamedCount "):
        # 『あなたの「名」の枚数』（样式级：舞台+手札+控室全领域，440 BD/WE42-103）
        name = re.sub(r"\s+", "", w[len("MyNamedCount "):])
        cnt = 0
        for zone in (p.all_stage_chars(), p.hand, p.waiting_room):
            for ci in zone:
                if re.sub(r"\s+", "", ci.card.name or "") == name:
                    cnt += 1
        return cnt
    if w == "RevealedCardLevel":
        # 『公開されたカードのレベル』（最近公开的卡组顶卡）
        # [JP246] 优先取 `ctx.last_revealed`（`RevealDeckTop1` / `OpponentRevealDeckTop1` 写入的
        #   「公开的卡组顶」）—— 原先只看 `ctx.peeked`（`RevealUpTo`/`RevealExactly` 的翻出牌），
        #   导致「相手は山札の上から1枚を公開する。そのカードのレベルが…」类卡读到 0（＝条件恒假）。
        _lr = getattr(ctx, "last_revealed", None)
        if _lr is not None:
            return _lr.level
        pk = getattr(ctx, "peeked", None) or []
        return pk[0].level if pk else 0
    if w == "RevealedSoulTotal":
        # 『そのカードのトリガーアイコンのsoulの合計』（最近公开顶卡的 soul 图标数；RZ/S68-026）
        pk = getattr(ctx, "peeked", None) or []
        if not pk:
            return 0
        icons = getattr(pk[0].card, "trigger_icons", None) or getattr(pk[0].card, "triggers", None) or []
        return sum(1 for ic in icons if str(ic).lower() == "soul")
    if w == "LastPlacedCardCost":
        # 『その舞台に置かれたキャラのコスト』（最近被效果放置舞台的角色费用；RZ/S68-060）
        lp = getattr(ctx, "last_placed", None)
        return (getattr(lp.card, "cost", 0) or 0) if lp is not None else 0
    if w == "EffectWRDiscardCount":
        # 『この効果で控え室に置かれたカードの枚数』（492 宣言效果）
        return getattr(ctx, "effect_wr_count", 0)
    if w in ("TargetCardsLevel", "TargetsLevel"):
        t = ctx.targets[0] if ctx.targets else None
        return t.level if t is not None else 0
    if w.isdigit() or (w.startswith("-") and w[1:].isdigit()):
        return int(w)
    # ---- 引擎缺失实现补丁：X token ----
    if w == "ThisCardSoul":
        src = ctx.source
        if src is None:
            return 0
        return getattr(src, "soul", None) if getattr(src, "soul", None) is not None \
            else (getattr(src.card, "soul", 0) or 0)
    if w.startswith("ClimaxZonePlusWRIcon "):
        # 『CX置場と控え室の、トリガーアイコンがXのCXと「名」の枚数の合計』
        rest = w[len("ClimaxZonePlusWRIcon "):].strip()
        parts = rest.split(" ", 1)
        icon = parts[0].lower()
        name = parts[1] if len(parts) > 1 else ""
        name_norm = re.sub(r"\s+", "", name) if name else ""
        cnt = 0
        for ci in list(p.climax_area) + list(p.waiting_room):
            icons = getattr(ci.card, "trigger_icons", None) or getattr(ci.card, "triggers", None) or []
            has_icon = any(str(ic).lower() == icon for ic in icons)
            has_name = bool(name_norm) and re.sub(r"\s+", "", (ci.card.name or "")) == name_norm
            if has_icon or has_name:
                cnt += 1
        return cnt
    if w == "MilledCountWithBond":
        # 『磨入卡中带絆的枚数』
        return sum(1 for ci in getattr(ctx, "milled_cards", []) or []
                   if "絆" in (getattr(ci.card, "text", "") or ""))
    m = re.match(r"^MilledTriggerIconTotal\s+(\w+)$", w)
    if m:
        icon = m.group(1).lower()
        cnt = 0
        for ci in getattr(ctx, "milled_cards", []) or []:
            icons = getattr(ci.card, "trigger_icons", None) or getattr(ci.card, "triggers", None) or []
            cnt += sum(1 for ic in icons if str(ic).lower() == icon)
        return cnt
    if w.startswith("MyNameContainsCount "):
        # 『あなたのカード名に「X」を含むキャラの枚数』（舞台全域；X 支持 | 多词）
        subs = [re.sub(r"\s+", "", x) for x in
                w[len("MyNameContainsCount "):].strip().split("|") if x]
        return sum(1 for c in p.all_stage_chars()
                   if any(s in re.sub(r"\s+", "", (c.card.name or "")) for s in subs))
    if w.startswith("OtherNameContainsCount "):
        # 『他のあなたのカード名に「X」を含むキャラの枚数』（X 支持 | 多词）
        subs = [re.sub(r"\s+", "", x) for x in
                w[len("OtherNameContainsCount "):].strip().split("|") if x.strip()]
        cnt = 0
        for c in p.all_stage_chars():
            if c is ctx.source:
                continue
            nm = re.sub(r"\s+", "", (c.card.name or ""))
            if any(s in nm for s in subs):
                cnt += 1
        return cnt
    if w == "RevealedCXCount":
        # 『公開されたカードのクライマックスの枚数』（最近公开的卡组顶卡）
        pk = getattr(ctx, "peeked", None) or []
        return sum(1 for ci in pk if getattr(ci.card, "is_climax", False))
    m = re.match(r"^TriggerIconCXInWR\s+([a-z]+)$", w)
    if m:
        icon = m.group(1).lower()
        return sum(1 for ci in p.waiting_room
                   if getattr(ci.card, "is_climax", False)
                   and any(str(ic).lower() == icon
                           for ic in (getattr(ci.card, "trigger_icons", None)
                                      or getattr(ci.card, "triggers", None) or [])))
    return 0


def _num(ctx: EffectContext, tok: str) -> int:
    if tok in ("X", "XValue"):
        return ctx.x_value
    try:
        return int(tok)
    except ValueError:
        pass
    # [JP239] `-X` / `+X`：`_x_value` 只认识**裸** `X`，`-X` 会一路落到函数末尾 `return 0`
    #   ⇒「そのターン中、パワーを－Ｘし」（SAO/S80-P04 等）实际加成 **0**：解析成功但语义错。
    #   在此统一处理前导正负号（半角/全角），模板可放心写 `GainPower ['-X']`。
    t = (tok or "").strip()
    if len(t) > 1 and t[0] in "+-－＋" and t[1:].strip() in ("X", "XValue"):
        return -ctx.x_value if t[0] in "-－" else ctx.x_value
    return _x_value(ctx, tok)

# ---------------------------------------------------------------------------
# decision helpers (delegated to controller)
# ---------------------------------------------------------------------------

def _ask(ctx: EffectContext, text: str) -> bool:
    # 批 LANG-14：controller 兜底 —— 原先 `ctx.controller is None` 时**直接视为同意**，
    #   任何漏传 controller 的路径都会让「…してよい」型效果静默自动执行（人类看不到询问）。
    ctrl = ctx.controller
    if ctrl is None:
        g = ctx.game
        try:
            ctrl = (getattr(g, "controller_p2", None) if ctx.player is g.players[1]
                    else getattr(g, "controller_p1", None))
        except Exception:
            ctrl = None
        if ctrl is not None:
            ctx.controller = ctrl      # 兜底成功：后续子步骤也用同一 controller
    if ctrl is None:
        try:
            ctx.game.log(f"    [询问] 无 controller，自动视为同意：{str(text)[:40]}")
        except Exception:
            pass
        return True   # 真无 controller（自动推演上下文）
    try:
        ctx.game.log(f"    [询问] {str(text)[:60]}")
    except Exception:
        pass
    return ctrl.ask_yes_no(ctx, text)


def _reverse_immune_by_opp_effect(ctx, ci) -> bool:
    """『相手のキャラの【自】の効果によって【リバース】されない』：
    效果方是目标卡的对手（=对方效果）且目标带免疫标记 → 不倒置。
    （CantBeReversedByOpponentAuto，IMC/W41-045 / RZ/S46-007 内层1；CantReverse 全免同涵）"""
    if ci is None or ci.owner is None or ci.owner is ctx.player:
        return False
    from .abilities import _card_has_any_special as _chas
    return _chas(ci, ("CantBeReversedByOpponentAuto", "CantReverse"))


def _untargetable_by(ci: CardInstance, player: PlayerState) -> bool:
    """『相手の効果に選ばれない』：卡带 CannotBeTargeted 标记且效果方是它的对手。
    （己方效果/费用仍可选中；标记经 extra_abilities 挂载，回合结束清空=「そのターン中」）"""
    if ci.owner is None or ci.owner is player:
        return False
    return any(getattr(e, "op", None) == "GainSpecialEffect"
               and "CannotBeTargeted" in (getattr(e, "args", None) or [])
               for e in getattr(ci, "extra_abilities", None) or [])


def _facing_move_blocked(ctx, ci: CardInstance) -> bool:
    """『このカードの正面のキャラは他の枠に動かせない』：目标 ci 在其 owner 舞台时，
    效果方同列（镜像 pos）卡带 FacingCharCantMove 标记 → 不能被移动/回手等枠变更。
    （FacingCharCantMove 挂在我方卡上，挡的是我方把它正面的对方卡移走；同时
    挡对方把带标记卡正面的我方卡移走——按目标卡的 owner 与效果方关系判定）"""
    if ci.zone != "stage":
        return False
    opp_side = ci.owner          # 目标卡所在方
    eff_side = ctx.player        # 效果方
    if opp_side is eff_side:
        return False             # 移动己方卡：不受正面阻挡（敌方阻挡卡不在己方）
    pos = next((_p for _p, _c in opp_side.stage.items() if _c is ci), None)
    if pos is None or pos not in (0, 1, 2):
        return False
    blocker = eff_side.stage.get(pos)   # 镜像同列（FACING 为同列映射）
    if blocker is None:
        return False
    return any(getattr(e, "op", None) == "GainSpecialEffect"
               and "FacingCharCantMove" in (getattr(e, "args", None) or [])
               for e in getattr(blocker, "extra_abilities", None) or [])


def _facing_memory_blocked(ctx, ci: CardInstance) -> bool:
    """[P3d] 『このカードの正面のキャラは…思い出にできない』（NIK/S135-086 系）：
    目标 ci 在其 owner 舞台时，对面（同列）的卡带 FacingCharCantMemory 标记 →
    不能被送入思い出。不限效果方：被限制的正是标记持有者的正面角色，谁执行都拦
    （与卡文一致；移动侧同族见 _facing_move_blocked，标记同经 extra_abilities 挂载）。"""
    if ci is None or getattr(ci, "zone", "") != "stage" or ci.owner is None:
        return False
    pos = next((_p for _p, _c in ci.owner.stage.items() if _c is ci), None)
    if pos is None:
        return False
    blocker = ctx.game.other(ci.owner).stage.get(pos)
    if blocker is None:
        return False
    return any(getattr(e, "op", None) == "GainSpecialEffect"
               and "FacingCharCantMemory" in (getattr(e, "args", None) or [])
               for e in getattr(blocker, "extra_abilities", None) or [])


def _facing_return_blocked(ctx, ci: CardInstance) -> bool:
    """[JP220] 『このカードの正面のキャラは手札に戻せず』：
    目标 ci 在其 owner 舞台时，对面（同列）的卡带 FacingCharCantReturn 标记 →
    不能被送回手牌。不限效果方（与 _facing_memory_blocked 同构）。"""
    if ci is None or getattr(ci, "zone", "") != "stage" or ci.owner is None:
        return False
    pos = next((_p for _p, _c in ci.owner.stage.items() if _c is ci), None)
    if pos is None:
        return False
    blocker = ctx.game.other(ci.owner).stage.get(pos)
    if blocker is None:
        return False
    return any(getattr(e, "op", None) == "GainSpecialEffect"
               and "FacingCharCantReturn" in (getattr(e, "args", None) or [])
               for e in getattr(blocker, "extra_abilities", None) or [])


def _choose_cards(ctx: EffectContext, cards: List[CardInstance], nmin: int, nmax: int, prompt: str) -> List[CardInstance]:
    # 「相手の効果に選ばれない」：效果方选择对手卡为目标时排除带标记的卡
    pool = [c for c in cards if not _untargetable_by(c, ctx.player)]
    if ctx.controller is None:
        res = pool[:nmax] if pool else []
    else:
        try:
            res = ctx.controller.choose_cards(ctx, pool, nmin, nmax, prompt)
        except Exception:
            res = None
    # controller 异常/取消返回 None → 归一为空选择（绝不抛/绝不卡：调用方按
    # 「未选择」失败处理；空池必选也走同一路径优雅返回）
    if not res:
        return []
    # 记录本次效果内玩家累计选中的卡（供 MoveRestToStock(Bottom) 等处理
    # 「选中但未入手」的剩余：控え室 N 枚まで選び 1 枚手札 + 残りストック下，
    # 未选中的候选必须留在原区）。EffectContext 按能力创建 → 生命周期安全。
    prev = getattr(ctx, "_chosen", None) or []
    merged = prev + [c for c in res if c not in prev]
    ctx._chosen = merged
    return res


def _choose_seq_order(ctx: EffectContext, titles: List[str], n: int) -> List[int]:
    """『好きな順番で1回ずつ行う』：玩家自选执行顺序（返回索引列表，先=先执行）。
    controller 无 choose_order（AI/自动化）时按默认顺序（0..n-1）。"""
    ctrl = ctx.controller
    co = getattr(ctrl, "choose_order", None)
    if co is not None:
        try:
            r = co(ctx, titles, n)
            if (isinstance(r, (list, tuple)) and len(r) == n
                    and set(r) == set(range(n))):
                return list(r)
        except Exception:
            pass
    return list(range(n))


def _show_flipped(ctx: EffectContext, title: str, cards: List[CardInstance],
                  log: bool = False):
    """[NIK-58] 展示翻出的卡：公开类双方可见、检视类仅发动方，且都写日志留痕。

    · **公开类**（翻开 / 展示 / 公开 / 磨 / 推 …）：双方 controller 各发一次；
    · **检视类**（「查看 …」「检视 …」= 只看后放回，如查看牌库顶 N 张）：
      只发发动方 controller，对手不应看到；
        · 卡名明细日志由**调用点**逐卡写（每个调用点都有 `g.log(...)`），本函数默认不再
          另写汇总行 —— 否则同一批卡会出现「明细 + 汇总」两遍（NIK-59 去重）；
          只有显式 `log=True` 时才补一条 `    [展示]/[查看] <标题>：<卡名…>` 汇总留痕。
    仍走非阻塞的 show_flipped（不是需要确认的 confirm_flipped），按对象去重、异常吞掉。
    """
    if not cards:
        return
    _title = str(title or "")
    _private = any(k in _title for k in ("查看", "检视"))
    if log:
        try:
            _gg = getattr(ctx, "game", None)
            if _gg is not None:
                if _private:
                    # 检视（只看后放回）不记卡名，只记张数（NIK-60）
                    _gg.log("    [查看] %s" % _title.split("：")[0])
                else:
                    _gg.log("    [展示] %s：%s"
                            % (_title, "、".join(getattr(c.card, "name", "?") for c in cards)))
        except Exception:
            pass
    g = getattr(ctx, "game", None)
    ctrls = [ctx.controller]
    if not _private:          # 检视类（查看/检视）只给发动方看
        try:
            if g is not None:
                for _p in (g.players[0], g.players[1]):
                    _c = (getattr(g, "controller_p2", None) if _p is g.players[1]
                          else getattr(g, "controller_p1", None))
                    if _c is not None:
                        ctrls.append(_c)
                _cur = getattr(g, "_current_controller", None)
                if _cur is not None:
                    ctrls.append(_cur)
        except Exception:
            pass
    _sent = set()
    for _c in ctrls:
        if _c is None or id(_c) in _sent:
            continue
        _sent.add(id(_c))
        show = getattr(_c, "show_flipped", None)
        if show is None:
            continue
        try:
            show(title, cards)
        except Exception:
            pass


def _choose_option(ctx: EffectContext, text: str, options: List[str], allow_cancel: bool = True) -> int:
    if ctx.controller is None:
        return 0
    co = getattr(ctx.controller, "choose_option", None)
    if co is None:
        return 0
    try:
        return co(ctx, text, options, allow_cancel=allow_cancel)
    except TypeError:
        return co(ctx, text, options)
