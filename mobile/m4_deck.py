# -*- coding: utf-8 -*-
"""[M4c] 组卡规则层：加卡闸门 / 牌组状态 / 一键整理 / 禁限标记。

与桌面 `ws/tkui.py::DeckEditor` **同源**，但只依赖无 UI 的 `ws/` 模块（手机端要能 import）：
  * 总数 `MAX_CARDS`=50、高潮 `MAX_CLIMAX`=8；
  * 同名 `MAX_SAME`=4，卡在禁限表「限制X」时按表收窄（禁限检查开启时）；
  * 卡自带规则 `EffectNoteDeckRule`：`unlimited`（同名无限）/ `max:N`（同名 N 张）/
    `sameplus:名`（与指定名合计 ≤4），桌面 `_deck_rule` / `_name_limit` 的复刻；
  * 逐张禁限拦截用引擎 `ws.banlist.check_add()`（禁止卡 / 选拔组唯一 / 限制组合计上限）。

入口（`m4_main` 同名函数直接转发）：
    ban_map()                           {cid: {kind, mark, max}} —— 卡池/卡组标记用
    can_add(ids, cid, ban_check)        -> {ok, reason}（原因给文字，比桌面响铃清楚）
    deck_status(ids)                    -> 总数/高潮/魂标/颜色/同名超限 + 一行 text
    sort_ids(ids)                       一键整理（角色(等级,卡号) → 事件 → 高潮）
"""
from __future__ import annotations

from collections import Counter
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
_S: Dict[str, Any] = {"ban": None, "fmt": None, "banmap": None}


def _m4():
    if _HERE not in sys.path:
        sys.path.insert(0, _HERE)
    import m4_pool
    return m4_pool


def _cards() -> Dict[str, Any]:
    return getattr(_m4()._pool(), "cards", None) or {}


def _banlist() -> Dict[str, Any]:
    if _S["ban"] is None:
        try:
            from ws.banlist import load_banlist, build_ban_map
            bl = load_banlist()
            _S["ban"] = bl
            _S["fmt"] = (bl.get("formats") or {}).get("neo") or {}
            _S["banmap"] = build_ban_map(bl, "neo")
        except Exception:                                                      # noqa: BLE001
            _S["ban"], _S["fmt"], _S["banmap"] = {}, {}, {}
    return _S["ban"]


def ban_map() -> Dict[str, Any]:
    """{cid: {"kind": "banned"/"limited"/..., "mark": "限制1", "max": 1}}。"""
    _banlist()
    return _S["banmap"] or {}


def ban_version() -> str:
    _banlist()
    return str((_S["ban"] or {}).get("version") or "")


# ---------------------------------------------------------------- 卡自带规则
def deck_rule(cid: str) -> Optional[Tuple[str, Any]]:
    """该卡 abilities 里的组卡规则：('unlimited',None) / ('max',N) / ('sameplus',名)。"""
    c = _cards().get(cid)
    if c is None:
        return None
    for ab in getattr(c, "abilities", None) or []:
        for st in getattr(ab, "body", None) or []:
            a = list(getattr(st, "args", None) or [])
            op = getattr(st, "op", None)
            if op == "EffectNoteDeckRule" and a:
                s = str(a[0])
                if s == "unlimited":
                    return ("unlimited", None)
                if s.startswith("sameplus:"):
                    return ("sameplus", s[len("sameplus:"):])
                if s.startswith("max:"):
                    try:
                        return ("max", int(s[len("max:"):]))
                    except Exception:                                          # noqa: BLE001
                        return None
            if op == "GainSpecialEffect" and "UnlimitedSameName" in a:
                return ("unlimited", None)
    return None


def _norm_name(name: Optional[str]) -> str:
    return re.sub(r"\s+", "", name or "")


def name_limit(cid: str) -> Optional[int]:
    """按**卡名**计的同类上限（None = 按同编号计，走 same_limit）。"""
    rule = deck_rule(cid)
    if not rule:
        return None
    if rule[0] == "unlimited":
        return 10 ** 9
    if rule[0] == "max":
        return int(rule[1])
    return None


def same_limit(cid: str, ban_check: bool = True) -> int:
    """同编号上限：默认 4；禁限表「限制X」时，检查开=表上限、关=4。"""
    m4 = _m4()
    ban = ban_map().get(cid)
    if ban and ban.get("kind") == "limited" and ban.get("max"):
        return int(ban["max"]) if ban_check else m4.MAX_SAME
    return m4.MAX_SAME


# ---------------------------------------------------------------- 加卡闸门
def can_add(ids: List[str], cid: str, ban_check: bool = True) -> Dict[str, Any]:
    """能不能把 `cid` 加进 `ids`；返回 {ok, reason}。**顺序与桌面 `_add_card` 一致**。"""
    m4 = _m4()
    cards = _cards()
    ids = [str(x) for x in (ids or [])]
    c = cards.get(cid)
    if c is None:
        return {"ok": False, "reason": "卡池里没有这张卡：%s" % cid}
    if len(ids) >= m4.MAX_CARDS:
        return {"ok": False, "reason": "卡组已满 %d 张" % m4.MAX_CARDS}
    if getattr(c, "is_climax", False):
        n_cx = sum(1 for x in ids if getattr(cards.get(x), "is_climax", False))
        if n_cx >= m4.MAX_CLIMAX:
            return {"ok": False, "reason": "高潮最多 %d 张" % m4.MAX_CLIMAX}
    myname = _norm_name(getattr(c, "name", "") or "")
    rule = deck_rule(cid)
    if rule and rule[0] == "sameplus":
        named = _norm_name(rule[1] or "")
        n_grp = 0
        for x in ids:
            xn = _norm_name(getattr(cards.get(x), "name", "") or "")
            if (myname and xn == myname) or (named and xn == named):
                n_grp += 1
        if n_grp >= 4:
            return {"ok": False,
                    "reason": "「%s」与「%s」合计最多 4 张" % (getattr(c, "name", ""), rule[1])}
        limit = 10 ** 9
    else:
        nl = name_limit(cid)
        if nl is not None:
            n_same = sum(1 for x in ids
                         if myname and _norm_name(getattr(cards.get(x), "name", "") or "") == myname)
            if n_same >= nl:
                return {"ok": False,
                        "reason": "「%s」同名最多 %d 张（卡自带规则）" % (getattr(c, "name", ""), nl)}
            limit = 10 ** 9
        else:
            limit = same_limit(cid, ban_check)
    if ids.count(cid) >= limit:
        return {"ok": False, "reason": "「%s」同名最多 %d 张" % (getattr(c, "name", ""), limit)}
    if ban_check:
        _banlist()
        try:
            from ws.banlist import check_add
            ok, reason = check_add(cid, ids, fmt=_S["fmt"], banlist=_S["ban"])
            if not ok:
                return {"ok": False, "reason": reason or "禁限检查未通过"}
        except Exception:                                                      # noqa: BLE001
            pass          # 禁限表不可用时不拦截（与桌面 try/except 同口径）
    return {"ok": True, "reason": ""}


# ---------------------------------------------------------------- 牌组状态
_COLOR_CN = {"Y": "黄", "G": "绿", "R": "红", "B": "蓝"}


def deck_status(ids: List[str]) -> Dict[str, Any]:
    """桌面 `_refresh_current` 的状态行口径：
    `总数 N/50   高潮 M/8   魂标 K   颜色：黄 x 绿 y`（超限再追加 `同名超限: …`）。"""
    m4 = _m4()
    cards = _cards()
    ids = [str(x) for x in (ids or [])]
    cnt = Counter(ids)
    total = len(ids)
    climax = 0
    soul = 0
    colors: Counter = Counter()
    for x in ids:
        c = cards.get(x)
        if c is None:
            continue
        if getattr(c, "is_climax", False):
            climax += 1
        if m4._soul_icon(c):
            soul += 1
        colors[(getattr(c, "color", "") or "?").upper()[:1]] += 1
    over: List[str] = []
    for cid, n in cnt.items():
        c = cards.get(cid)
        if c is None:
            continue
        cnm = _norm_name(getattr(c, "name", "") or "")
        nl = name_limit(cid)
        if nl is not None:
            if cnm:
                n_nm = sum(1 for x in ids
                           if _norm_name(getattr(cards.get(x), "name", "") or "") == cnm)
                if n_nm > nl:
                    over.append(cid)
            continue
        rule = deck_rule(cid)
        if rule and rule[0] == "sameplus":
            if cnm:
                named = _norm_name(rule[1] or "")
                n_grp = 0
                for x in ids:
                    xn = _norm_name(getattr(cards.get(x), "name", "") or "")
                    if (cnm and xn == cnm) or (named and xn == named):
                        n_grp += 1
                if n_grp > 4:
                    over.append(cid)
            continue
        if n > same_limit(cid, True):
            over.append(cid)
    color_txt = "  ".join("%s %d" % (_COLOR_CN.get(k, k), v)
                          for k, v in sorted(colors.items()))
    text = "总数 %d/%d   高潮 %d/%d   魂标 %d   颜色：%s" % (
        total, m4.MAX_CARDS, climax, m4.MAX_CLIMAX, soul, color_txt or "无")
    if over:
        text += "   同名超限: %s" % ", ".join(over[:3])
    bad = total > m4.MAX_CARDS or climax > m4.MAX_CLIMAX or bool(over)
    return {"ok": True, "total": total, "climax": climax, "soul": soul,
            "colors": [[k, v] for k, v in sorted(colors.items())],
            "over": over[:8], "bad": bad, "text": text}


# ---------------------------------------------------------------- 一键整理
def sort_ids(ids: List[str]) -> List[str]:
    """桌面 `_sort_deck`：角色(等级,卡号) → 事件(等级,卡号) → 高潮(等级,卡号)。"""
    cards = _cards()

    def key(cid: str):
        c = cards.get(cid)
        if c is None:
            return (9, 0, cid)
        lv = int(getattr(c, "level", 0) or 0)
        if getattr(c, "is_character", False):
            return (0, lv, cid)
        if getattr(c, "is_event", False):
            return (1, lv, cid)
        return (2, lv, cid)

    return sorted([str(x) for x in (ids or [])], key=key)


# ---------------------------------------------------------------- 卡池展示用
def marks_for(ids: List[str]) -> Dict[str, Any]:
    """批量取「禁限 + 解析」标记（卡池/卡组格子右上角/信息条用）。"""
    m4 = _m4()
    bm = ban_map()
    out: Dict[str, Any] = {}
    for cid in ids:
        cid = str(cid)
        ban = bm.get(cid)
        c = _cards().get(cid)
        out[cid] = {
            "ban": (ban.get("mark") or ("禁止" if ban.get("kind") == "banned" else "")) if ban else "",
            "kind": (ban.get("kind") or "") if ban else "",
            "pst": m4._parse_state(c) if c is not None else "",
        }
    return {"ok": True, "marks": out}


def update_banlist() -> Dict[str, Any]:
    """从官网同步禁限表并**清缓存**（桌面「更新禁限表」按钮口径，tkui 7853-7890）。

    `fetch_official_banlist()` → `save_banlist()` → 清 `_S["ban"/"fmt"/"banmap"]`
    ⇒ 下次 `ban_map()` / `can_add()` 自动用新表。
    """
    try:
        from ws.banlist import fetch_official_banlist, save_banlist                     # noqa: PLC0415
    except Exception as e:                                                     # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    try:
        data = fetch_official_banlist()
    except Exception as e:                                                     # noqa: BLE001
        return {"ok": False, "error": "抓取失败：%s: %s" % (type(e).__name__, e)}
    if not data:
        return {"ok": False, "error": "抓取官网禁限表失败（网络或官网改版）"}
    try:
        save_banlist(data)
    except Exception as e:                                                     # noqa: BLE001
        return {"ok": False, "error": "写入失败：%s: %s" % (type(e).__name__, e)}
    _S["ban"] = None                       # ★ 清缓存 ⇒ 新表立即生效
    _S["fmt"] = {}
    _S["banmap"] = None
    bl = _banlist()
    return {"ok": True, "version": str((bl or {}).get("version") or ""),
            "formats": sorted(((bl or {}).get("formats") or {}).keys())}
