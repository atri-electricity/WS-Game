# -*- coding: utf-8 -*-
"""AI 通用卡规则：按「卡的属性」而不是「卡 ID」设置优先级。

动机：`card_prios` 是逐卡 ID 的，只对某套卡组有效，没法沉淀「卡组无关的常识」
（L3 该留手、高潮卡别进时钟、带助太刀的留手反击…）。规则层让基础 profile 能写
这类通用逻辑，卡组层只写例外；`card_prios` 仍然优先于规则层。

txt 写法：

    [rule 高等级保留]
    when = type=character, level>=3
    set  = keep:85, clock:5

- `when`：一个或多个条件，逗号分隔，全部满足才命中（AND）。
  形式为 `属性 运算符 值`，运算符可省略（省略即 `=`）。
- `set`：命中后设置的优先级，`键:数值`，逗号分隔；键取 AIProfile.PRIORITY_KEYS。
- 规则按文件顺序生效，**后面的覆盖前面的**；之后 `[card <ID>]` 再覆盖规则层。

可用属性：
    level / cost / power / soul         数值
    type                                 character | climax | event
    color                                卡的颜色字符串
    backup / brainstorm / search / support / event   0 或 1
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

PRIORITY_KEYS = ["play", "attack", "keep", "back", "front", "center", "act",
                 "clock", "encore"]

# ---------------------------------------------------------------- 运算符
_OPS = {
    "=": lambda a, b: a == b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    ">=": lambda a, b: a >= b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    "<": lambda a, b: a < b,
}
_OP_ORDER = (">=", "<=", "!=", "==", "=", ">", "<")

_NUM_ATTRS = ("level", "cost", "power", "soul")
_FLAG_ATTRS = ("backup", "brainstorm", "search", "support", "event")

ATTR_HELP = ("level, cost, power, soul, type, color, "
             "backup, brainstorm, search, support, event")


# ---------------------------------------------------------------- 卡属性
def _ops_of(card) -> List[str]:
    out = []
    for ab in getattr(card, "abilities", None) or []:
        for st in getattr(ab, "body", None) or []:
            op = getattr(st, "op", "")
            if op:
                out.append(op)
    return out


def card_attr(card, name: str):
    """取卡的某个属性值（未知属性返回 None）。"""
    name = (name or "").strip().lower()
    if name in _NUM_ATTRS:
        return int(getattr(card, name, 0) or 0)
    if name == "type":
        if getattr(card, "is_climax", False):
            return "climax"
        if getattr(card, "is_event", False):
            return "event"
        if getattr(card, "is_character", False):
            return "character"
        return "other"
    if name == "color":
        return str(getattr(card, "color", "") or "")
    if name == "name":
        return str(getattr(card, "name", "") or "")
    if name in _FLAG_ATTRS:
        if name == "backup":
            return 1 if getattr(card, "backup", None) is not None else 0
        if name == "event":
            return 1 if getattr(card, "is_event", False) else 0
        ops = _ops_of(card)
        if name == "brainstorm":
            return 1 if "Brainstorm" in ops else 0
        if name == "search":
            return 1 if any(o in ("SearchDeck", "SearchWaitingRoom",
                                  "SearchLocationForTargets") for o in ops) else 0
        if name == "support":
            return 1 if any(o in ("PowerUp", "PowerPlus", "GivePower", "Support",
                                  "PowerUpAll", "PowerUpTarget") for o in ops) else 0
    return None


def _to_num(v) -> Optional[float]:
    try:
        return float(v)
    except Exception:
        return None


# ---------------------------------------------------------------- 规则
class CardRule:
    """一条「属性条件 -> 优先级」规则。"""

    __slots__ = ("name", "conds", "sets", "raw")

    def __init__(self, name: str, conds: List[Tuple[str, str, str]],
                 sets: Dict[str, int], raw: str = ""):
        self.name = name
        self.conds = conds          # [(attr, op, value_str), ...]
        self.sets = sets            # {priority_key: 0-100}
        self.raw = raw

    def match(self, card) -> bool:
        for attr, op, val in self.conds:
            actual = card_attr(card, attr)
            if actual is None:
                return False
            fn = _OPS.get(op)
            if fn is None:
                return False
            if attr in _NUM_ATTRS or attr in _FLAG_ATTRS:
                a, b = _to_num(actual), _to_num(val)
                if a is None or b is None or not fn(a, b):
                    return False
            else:
                a = str(actual)
                b = str(val)
                if op in ("=", "=="):
                    if a != b:
                        return False
                elif op == "!=":
                    if a == b:
                        return False
                else:
                    return False
        return True

    def describe(self) -> str:
        c = ", ".join("%s%s%s" % (a, o, v) for a, o, v in self.conds)
        s = ", ".join("%s:%d" % (k, v) for k, v in self.sets.items())
        return "%s  [%s] -> %s" % (self.name, c, s)


class RuleSet:
    """一组规则；按顺序应用，后面的覆盖前面的。"""

    def __init__(self, rules: Optional[List[CardRule]] = None):
        self.rules: List[CardRule] = list(rules or [])

    def __len__(self) -> int:
        return len(self.rules)

    def __iter__(self):
        return iter(self.rules)

    def __bool__(self) -> bool:
        return bool(self.rules)

    def prio_for(self, card) -> Dict[str, int]:
        """应用全部规则，返回 {priority_key: 0-100}（无命中则为空）。"""
        out: Dict[str, int] = {}
        for r in self.rules:
            try:
                if r.match(card):
                    out.update(r.sets)
            except Exception:
                continue
        return out

    def extend(self, other: "RuleSet"):
        """把另一组规则接在后面（继承时：父在前、子在后 => 子覆盖父）。"""
        self.rules.extend(other.rules)

    def copy(self) -> "RuleSet":
        return RuleSet([CardRule(r.name, list(r.conds), dict(r.sets), r.raw)
                        for r in self.rules])


# ---------------------------------------------------------------- 解析
def parse_conds(text: str) -> List[Tuple[str, str, str]]:
    """'level>=3, type=character' -> [('level','>=','3'), ('type','=','character')]"""
    out = []
    for part in (text or "").replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        for op in _OP_ORDER:
            idx = part.find(op)
            if idx > 0:
                attr = part[:idx].strip().lower()
                val = part[idx + len(op):].strip()
                if attr and val:
                    out.append((attr, op, val))
                break
        else:
            # 无运算符：`backup` 这类真值属性按 =1 处理，其余按 =value
            key = part.strip().lower()
            if key in _FLAG_ATTRS:
                out.append((key, "=", "1"))
            elif key:
                out.append((key, "=", ""))
    return out


def parse_sets(text: str) -> Dict[str, int]:
    """'keep:85, clock:5' -> {'keep': 85, 'clock': 5}"""
    out: Dict[str, int] = {}
    for part in (text or "").replace("，", ",").split(","):
        part = part.strip()
        if not part or ":" not in part:
            continue
        k, _, v = part.partition(":")
        k = k.strip().lower()
        if k not in PRIORITY_KEYS:
            continue
        try:
            out[k] = max(0, min(100, int(float(v.strip()))))
        except Exception:
            continue
    return out


def make_rule(name: str, when: str, sets: str) -> Optional[CardRule]:
    conds = parse_conds(when)
    sv = parse_sets(sets)
    if not conds or not sv:
        return None
    return CardRule(name, conds, sv, "%s | %s" % (when, sets))
