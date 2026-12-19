# -*- coding: utf-8 -*-
"""[M4] 卡池浏览 + 卡组编辑的数据层（桌面 / 手机共用，无 UI 依赖）。

设计要点：

* **卡池索引一次建、后续查询只扫内存**：20778 张卡各取一次字段（约 20-30ms/次全表扫描），
  避免每次搜索都去碰 `Card` 对象的 property（尤其 `traits` / `image`）。
* **卡组文件格式照抄桌面**：`decks/<名字>.txt`，**一行一个卡号**（重复行 = 多张）。
  这与 `ws_client.py` / `tkui.DeckEditor` 读写的是同一种文件，所以桌面能直接打开手机存的卡组。
* **禁限检查直接用引擎的 `ws.banlist.check_deck()`**，不自己重写规则。

    python mobile/m4_pool.py --search "霊夢" --limit 5
    python mobile/m4_pool.py --detail THP/S130-001
    python mobile/m4_pool.py --series | --decks
    python mobile/m4_pool.py --load 1.txt | --ban 1.txt
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_S: Dict[str, Any] = {"pool": None, "idx": None, "byid": None}


def set_data_root(path: Optional[str]) -> str:
    """在导入 `ws` 之前设置数据根（Android：应用外部私有目录）。"""
    if path:
        os.environ["WS_DATA_ROOT"] = os.path.abspath(path)
    return os.environ.get("WS_DATA_ROOT") or ""


def _ensure_import_path() -> None:
    for cand in (os.path.dirname(_HERE), _HERE):
        if os.path.isdir(os.path.join(cand, "ws")) and cand not in sys.path:
            sys.path.insert(0, cand)


def _ctype(card) -> str:
    if getattr(card, "is_climax", False):
        return "cx"
    if getattr(card, "is_event", False):
        return "ev"
    return "ch"


def _sid(cid: str) -> str:
    """系列号：`THP/S130-001` → `THP/S130`（卡号里最后一个 `-` 之前）。"""
    return cid.rsplit("-", 1)[0] if "-" in cid else cid


def _pool():
    if _S["pool"] is None:
        # 手机上 M3 对战页往往已经装过同一份卡池（~1-2s + 数百 MB），直接复用；
        # 桌面 CLI 里 m3_main 不在导入路径上，import 失败即回退到自行装载。
        try:
            import m3_main                                                        # noqa: PLC0415
            p = (getattr(m3_main, "_S", None) or {}).get("pool")
            if p is not None:
                _S["pool"] = p
                return p
        except Exception:                                                         # noqa: BLE001
            pass
        from ws import pool as pool_mod
        _S["pool"] = pool_mod.load(jp=True, local=False, with_decks=False)
    return _S["pool"]

# ------------------------------------------------------------------ 组卡规则
# 与桌面 `ws/tkui.py` 同源（那边 `import tkinter`，手机端不能直接用，故在此复刻）：
#   普通罕度 = RR R U C CC CR PR TD，其余皆为高罕度；无官方 rare 字段时按卡号后缀回退。
NORMAL_RARITIES = {"RR", "R", "U", "C", "CC", "CR", "PR", "TD"}
_SUFFIX_RARITY = {"S": "SR", "SP": "SP", "SSP": "SSP", "R": "R",
                  "P": "PR", "PS": "PS", "A": "AGR", "SA": "SA",
                  "SB": "SB", "EX": "EX"}
_RARITY_ORDER = ["C", "U", "R", "RR", "RRR", "SR", "SP", "SSP", "CC",
                 "CR", "PR", "PX", "TD", "EX", "OFR", "SEC", "AGR", "PS"]

MAX_CARDS = 50      # 一副 50 张（桌面 DeckEditor.MAX_CARDS）
MAX_CLIMAX = 8      # 高潮最多 8 张
MAX_SAME = 4        # 同名 4 张（禁限表「限制X」时按表收窄）


def _norm_rare(r: str) -> str:
    """官方 rare 代码归一化（SR⁂/SR1 → SR；保留 +，故 PR+ ≠ PR）。"""
    return re.sub(r"[^A-Z+]+$", "", (r or "").strip().upper())


def _rare_of(cid: str, card) -> str:
    """罕贵度：官方 `rare` 优先，缺失时按卡号后缀回退（预组 -T01 → TD）。"""
    r = (getattr(card, "rare", "") or "").strip().upper()
    if r:
        return _norm_rare(r)
    m = re.search(r"-(\d+)([A-Za-z]+)$", cid)
    if m:
        return _norm_rare(_SUFFIX_RARITY.get(m.group(2).upper(), m.group(2).upper()))
    if re.search(r"-T\d+$", cid):
        return "TD"
    return ""


def _soul_icon(card) -> int:
    """是否带灵魂触发标记（魂标；桌面 `_refresh_current` 的口径）。"""
    icons = getattr(card, "trigger_icons", None) or []
    if icons:
        return 1 if any(str(i).lower() in ("soul", "doublesoul") for i in icons) else 0
    return 1 if "soul" in (getattr(card, "triggers", None) or []) else 0


def _parse_state(card) -> str:
    """解析状态（廉价版）：只看 `card.completeness`（空=已解析 / 非空=部分解析）。
    桌面还会对 unknown 段再跑一次 parse_jp_card 细分 partial/failed，手机端为省时间不做
    （详情弹窗里能看到 completeness 原文）。"""
    if not (getattr(card, "text", "") or "").strip():
        return "none"
    return "partial" if (getattr(card, "completeness", "") or "").strip() else "full"


def _series_groups() -> Dict[str, List[str]]:
    """{作品组显示名: [卡号前缀]} —— 与桌面 `_series_groups` 同源：
    优先按官网规则 title（作品番号组合，可混组，如 Fate=FS/FU/FH/FZ）归并，
    无规则归属的前缀用汉化系列名（`series_display_name`）或前缀本身。
    结果按卡池缓存。"""
    if _S.get("groups") is not None:
        return _S["groups"]
    out: Dict[str, set] = {}
    try:
        from ws.jp_rule_titles import load_rule_titles, series_display_name
        _rpfx = load_rule_titles()[1]
    except Exception:                                                          # noqa: BLE001
        _rpfx, series_display_name = {}, (lambda s: s)
    for it in index():
        p = it["sid"].split("/")[0]
        if not p:
            continue
        rules = _rpfx.get(p.upper()) or []
        if rules:
            for t in rules:
                out.setdefault(t, set()).add(p)
        else:
            try:
                disp = series_display_name(p) or p
            except Exception:                                                  # noqa: BLE001
                disp = p
            out.setdefault(disp, set()).add(p)
    _S["groups"] = {k: sorted(v) for k, v in out.items()}
    return _S["groups"]


def groups_list() -> Dict[str, Any]:
    """系列（作品组）下拉：[(组名, 张数, [前缀])]，按张数降序。"""
    g = _series_groups()
    idx = index()
    cnt: Dict[str, int] = {}
    for it in idx:
        cnt[it["sid"].split("/")[0]] = cnt.get(it["sid"].split("/")[0], 0) + 1
    # `disp` = 显示名（别名 > 汉化表 > 原名，桌面 `series_display_name`）；
    # `name` 仍是原名 —— 筛选/回传一律用原名，只有显示才用 disp。
    arr = [{"name": k, "disp": _disp_name(k),
            "n": sum(cnt.get(p, 0) for p in v), "prefixes": v}
           for k, v in g.items()]
    arr.sort(key=lambda x: (-x["n"], x["name"]))
    return {"ok": True, "total": len(arr), "groups": arr}


def rarity_options() -> Dict[str, Any]:
    """罕贵度下拉：池中实际出现过的罕度，按官方顺序排。"""
    seen = {it["rare"] for it in index() if it["rare"]}
    order = {v: i for i, v in enumerate(_RARITY_ORDER)}
    arr = sorted(seen, key=lambda v: (order.get(v, len(order)), v))
    return {"ok": True, "rarities": arr}


def index(force: bool = False) -> List[Dict[str, Any]]:
    """卡池索引（首次约 0.3-0.6s，之后常驻）。"""
    if _S["idx"] is None or force:
        pool = _pool()
        items: List[Dict[str, Any]] = []
        cards = getattr(pool, "cards", None) or {}
        it = cards.values() if hasattr(cards, "values") else cards
        for c in it:
            cid = getattr(c, "card_id", "") or ""
            if not cid:
                continue
            items.append({
                "cid": cid,
                "name": getattr(c, "name", "") or "",
                "nl": (getattr(c, "name", "") or "").lower(),
                "lv": int(getattr(c, "level", 0) or 0),
                "cost": int(getattr(c, "cost", 0) or 0),
                "pw": int(getattr(c, "power", 0) or 0),
                "sl": int(getattr(c, "soul", 0) or 0),
                "color": getattr(c, "color", "") or "",
                "ctype": _ctype(c),
                "sid": _sid(cid),
                "img": (getattr(c, "image", "") or "").split("?", 1)[0],
                "rare": _rare_of(cid, c),
                "pst": _parse_state(c),
                "soul": _soul_icon(c),
            })
        items.sort(key=lambda x: x["cid"])
        _S["idx"] = items
        _S["byid"] = None
        _S["groups"] = None
    return _S["idx"]


# ------------------------------------------------------------------ 卡池浏览
def list_cards(query: str = "", color: str = "", ctype: str = "", series: str = "",
               lv_min: int = -1, lv_max: int = 99, offset: int = 0,
               limit: int = 60, rarity: str = "", parse_only: bool = False,
               hide_rare: bool = False, group: str = "", set_key: str = "") -> Dict[str, Any]:
    """按条件查卡（分页）。`query` 同时匹配卡名与卡号（都忽略大小写）。

    `series` = 卡号前缀（`THP/S130`，旧的单系列口径）；`group` = 作品组显示名
    （桌面口径，如「東方Project」，一组可含多个前缀），两者任选其一。
    `rarity` = 官方罕度代码（已归一化）；`hide_rare` = 只显示普通罕度；
    `parse_only` = 只显示「未完全解析」的卡。"""
    items = index()
    q = (query or "").strip().lower()
    off = max(0, int(offset))
    lim = max(1, min(200, int(limit)))

    grp_prefixes = None
    if group:
        grp_prefixes = {p.upper() for p in (_series_groups().get(group) or [])} or None
    want_rare = (rarity or "").strip().upper()
    if hide_rare:
        want_rare = "普通"
    _setopt = _resolve_set(group, set_key)
    _set_eids = set(_setopt.get("eids") or []) if _setopt else set()
    _set_pfs = set(_setopt.get("prefixes") or []) if _setopt else set()
    _eidmap = _eid_cids() if _set_eids else {}

    def hit(it: Dict[str, Any]) -> bool:
        if q:
            # [R481 同口径] 卡名 / 卡号先比（便宜）；**都没命中**才比中文效果
            #   （首次会建中文索引，之后走磁盘缓存）。
            if q in it["nl"] or q in it["cid"].lower():
                pass
            elif q not in _zh_of(it["cid"]).lower():
                return False
        if color and it["color"] != color:
            return False
        if ctype and it["ctype"] != ctype:
            return False
        if series and it["sid"] != series:
            return False
        if grp_prefixes is not None and it["sid"].split("/")[0].upper() not in grp_prefixes:
            return False
        if _setopt is not None:
            _pfx = it["sid"].split("/")[0]
            if _set_eids and _eidmap.get(it["cid"]) not in _set_eids:
                return False
            if _set_pfs and _pfx not in _set_pfs:
                return False
        if lv_min >= 0 and it["lv"] < lv_min:
            return False
        if lv_max < 99 and it["lv"] > lv_max:
            return False
        if parse_only and it["pst"] != "partial":
            return False
        if want_rare:
            r = it["rare"]
            if want_rare == "普通":
                if r and r not in NORMAL_RARITIES:
                    return False
            elif r != want_rare:
                return False
        return True

    hits = [it for it in items if hit(it)]
    return {"ok": True, "total": len(hits), "offset": off, "limit": lim,
            "cards": hits[off:off + lim]}


def card_detail(cid: str) -> Dict[str, Any]:
    """卡详情 —— 对齐桌面 `TkApp._show_card_detail` 的字段：
    卡图/卡名/编号/类型与数值/PR 获取途径与使用开始/特征/触发/组合技/解析完备性/
    效果原文/中文翻译/「查看代码」（引擎命令流）/禁限与罕贵度/所属作品组。"""
    pool = _pool()
    c = (getattr(pool, "cards", None) or {}).get(cid)
    if c is None:
        return {"ok": False, "error": "没有这张卡：%s" % cid}
    abs_ = []
    for ab in (getattr(c, "abilities", None) or [])[:10]:
        abs_.append({"kind": getattr(ab, "kind", ""),
                     "trigger": getattr(ab, "trigger", "") or "",
                     "text": (getattr(ab, "text", "") or "").strip()[:400]})
    # 中文效果：**直连 C 路线**（引擎语义中文 `ws.zh_desc.describe_card_zh`）。
    #   不用 `ws.zh_text.zh_text_for`：它的 A 路线要 EN/CN 池（手机只有 JP 池），且内部
    #   `_jp_pool()` 在无 GUI 环境下拿不到卡 ⇒ 手机端会整体返回 None。这里手上就有 card 对象。
    zh = ""
    try:
        from ws.zh_desc import describe_card_zh
        zh = (describe_card_zh(c) or "").strip()
        # ⚠️ 这里**不要**把 `[[key]]` 转成文字：桌面是把它们渲染成**内联图标图片**
        #   （`_ins_rich` → `_icon_photo`，无素材才回退 `_TRIG_ICON_TXT` 的中文名）。
        #   文本原样带回，由 UI 画图标；`icon_txt` 供 UI 在无素材时回退文字。
    except Exception:                                                          # noqa: BLE001
        zh = ""
    # 禁限标记（详情里也标出来）
    ban_kind, ban_mark = "", ""
    try:
        import m4_deck                                                          # noqa: PLC0415
        b = m4_deck.ban_map().get(cid) or {}
        ban_kind = b.get("kind") or ""
        ban_mark = "禁止" if ban_kind == "banned" else (b.get("mark") or "")
    except Exception:                                                          # noqa: BLE001
        pass
    ctype_en = ("climax" if getattr(c, "is_climax", False)
                else "event" if getattr(c, "is_event", False) else "character")
    return {
        "ok": True, "cid": cid, "name": getattr(c, "name", "") or "",
        "lv": int(getattr(c, "level", 0) or 0), "cost": int(getattr(c, "cost", 0) or 0),
        "pw": int(getattr(c, "power", 0) or 0), "sl": int(getattr(c, "soul", 0) or 0),
        "color": getattr(c, "color", "") or "", "ctype": _ctype(c),
        "card_type": ctype_en,
        "traits": list(getattr(c, "traits", None) or []),
        "triggers": [str(t) for t in (getattr(c, "triggers", None) or [])],
        "trigger_icons": [str(t) for t in (getattr(c, "trigger_icons", None) or [])],
        # 触发图标 key → 中文名（`[[key]]` 无素材时 UI 用它回退文字，与桌面 `_TRIG_ICON_TXT` 同源）
        "icon_txt": _icon_txt(),
        "combo": getattr(c, "combo", "") or "",
        "text": (getattr(c, "text", "") or "").strip(),
        "zh": zh,
        # 中文不完整的两种情形（详情页据此提示）：
        #   ① 能力段数比原文少（C 路线整段丢失，实测 `CGS/WS01-P04` 原文 3 段 / 中文 2 段）；
        #   ② 中文里**残留未翻译的指令名**（如 `PayCost` —— 用户报的「断在 paycost」就是这个，
        #      实测 `ANM/W138-037` 的中文以「…被击倒时，PayCost」结尾）。
        "zh_short": bool(zh) and (
            len(re.findall(r"【[自永起]】", zh))
            < len(re.findall(r"【[自永起]】", getattr(c, "text", "") or ""))
            or bool(re.search(r"\b(?:PayCost|RevealExactly|SearchLocationForTargets|GainPower|"
                              r"MoveCard|Shuffle|DrawCard|LoseLevel|IfTarget|TargetSelf)\b", zh))),
        "completeness": getattr(c, "completeness", "") or "",
        "rare": getattr(c, "rare", "") or "",
        "pr_way": getattr(c, "pr_dist_way", "") or "",
        "pr_date": getattr(c, "pr_use_date", "") or "",
        "img": (getattr(c, "image", "") or "").split("?", 1)[0],
        "group": _group_of(cid),
        "ban_kind": ban_kind, "ban_mark": ban_mark,
        "code": code_text(c),
        "abilities": abs_,
    }


def _byid() -> Dict[str, Dict[str, Any]]:
    if _S.get("byid") is None:
        _S["byid"] = {it["cid"]: it for it in index()}
    return _S["byid"]


def resolve(ids: List[str]) -> Dict[str, Any]:
    """把一串卡号补成可展示的卡片信息（卡组编辑页载入后一次调用拿全）。"""
    m = _byid()
    out: List[Dict[str, Any]] = []
    for raw in (ids or []):
        i = str(raw).strip()
        if not i:
            continue
        it = m.get(i)
        if it is None:
            out.append({"cid": i, "name": "", "img": "", "sid": _sid(i),
                        "color": "", "ctype": "", "lv": 0, "cost": 0, "pw": 0,
                        "sl": 0, "missing": True})
        else:
            out.append(dict(it, missing=False))
    return {"ok": True, "cards": out}


def series_list(limit: int = 400) -> Dict[str, Any]:
    cnt: Dict[str, int] = {}
    for it in index():
        cnt[it["sid"]] = cnt.get(it["sid"], 0) + 1
    arr = sorted(({"id": k, "n": v} for k, v in cnt.items()),
                 key=lambda x: (-x["n"], x["id"]))
    return {"ok": True, "total": len(arr), "series": arr[:int(limit)]}


def colors() -> Dict[str, Any]:
    cnt: Dict[str, int] = {}
    for it in index():
        if it["color"]:
            cnt[it["color"]] = cnt.get(it["color"], 0) + 1
    return {"ok": True, "colors": sorted(cnt.items())}


# ------------------------------------------------------------------ 卡组编辑
def _decks_dir() -> str:
    from ws import app_path
    d = app_path("decks")
    os.makedirs(d, exist_ok=True)
    return d


def _safe_name(name: str) -> str:
    n = (name or "").strip()
    n = re.sub(r'[\\/:*?"<>|]', "_", n)          # 去掉路径分隔符等
    if not n:
        n = "未命名"
    if not n.lower().endswith(".txt"):
        n += ".txt"
    return n[:60]


def list_decks() -> Dict[str, Any]:
    d = _decks_dir()
    out = []
    for n in sorted(os.listdir(d)):
        if not n.lower().endswith(".txt"):
            continue
        try:
            with open(os.path.join(d, n), encoding="utf-8", errors="replace") as f:
                ids = [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]
            out.append({"name": n, "n": len(ids)})
        except Exception:
            out.append({"name": n, "n": -1})
    return {"ok": True, "decks": out, "dir": d}


def load_deck(name: str) -> Dict[str, Any]:
    d = _decks_dir()
    fn = _safe_name(name)
    p = os.path.join(d, fn)
    if not os.path.isfile(p):
        return {"ok": False, "error": "卡组不存在：%s" % fn, "ids": []}
    with open(p, encoding="utf-8", errors="replace") as f:
        ids = [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]
    known = (getattr(_pool(), "cards", None) or {})
    return {"ok": True, "name": fn, "ids": ids, "n": len(ids),
            # 主系列（作品组）：桌面载入后据此把卡池切过去
            "group": dominant_group(ids),
            "unknown": sorted({i for i in ids if i not in known})}


def save_deck(name: str, ids: List[str]) -> Dict[str, Any]:
    d = _decks_dir()
    fn = _safe_name(name)
    ids = [str(i).strip() for i in (ids or []) if str(i).strip()]
    with open(os.path.join(d, fn), "w", encoding="utf-8") as f:
        f.write("\n".join(ids) + ("\n" if ids else ""))
    return {"ok": True, "name": fn, "n": len(ids), "path": os.path.join(d, fn)}


def delete_deck(name: str) -> Dict[str, Any]:
    d = _decks_dir()
    fn = _safe_name(name)
    p = os.path.join(d, fn)
    if os.path.isfile(p):
        os.remove(p)
        return {"ok": True, "removed": fn}
    return {"ok": False, "error": "卡组不存在：%s" % fn}


def ban_check(ids: List[str]) -> Dict[str, Any]:
    """禁限检查（用引擎的 `ws.banlist.check_deck`）。"""
    try:
        from ws.banlist import check_deck, load_banlist
        v = check_deck([str(i) for i in (ids or [])], banlist=load_banlist())
        return {"ok": True, "violations": list(v or []), "pass": not v}
    except Exception as e:                                                     # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e), "violations": []}


# ------------------------------------------------------------------ CLI
def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="M4 数据层自测（卡池浏览 / 卡组编辑）")
    ap.add_argument("--data-root", default="")
    ap.add_argument("--search", default="")
    ap.add_argument("--color", default="")
    ap.add_argument("--ctype", default="", help="ch / ev / cx")
    ap.add_argument("--series", default="")
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--limit", type=int, default=5)
    ap.add_argument("--detail", default="")
    ap.add_argument("--series-list", action="store_true")
    ap.add_argument("--decks", action="store_true")
    ap.add_argument("--load", default="")
    ap.add_argument("--ban", default="")
    ap.add_argument("--save", default="", help="卡组名")
    ap.add_argument("--ids", default="", help="逗号分隔卡号（配合 --save）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    set_data_root(a.data_root)
    _ensure_import_path()

    if a.detail:
        r = card_detail(a.detail)
    elif a.series_list:
        r = series_list()
    elif a.decks:
        r = list_decks()
    elif a.load:
        r = load_deck(a.load)
    elif a.ban:
        d = load_deck(a.ban)
        r = ban_check(d.get("ids") or [])
        r["deck"] = d.get("name")
        r["n"] = d.get("n")
    elif a.save:
        r = save_deck(a.save, [x for x in a.ids.split(",") if x.strip()])
        r["ban"] = ban_check([x for x in a.ids.split(",") if x.strip()])
    else:
        r = list_cards(query=a.search, color=a.color, ctype=a.ctype,
                       series=a.series, offset=a.offset, limit=a.limit)
    if a.json:
        print(json.dumps(r, ensure_ascii=False))
        return 0 if r.get("ok") else 1
    if not r.get("ok"):
        print("失败：%s" % r.get("error"))
        return 1
    if "cards" in r and "total" in r:
        print("共 %d 张（显示 %d）：" % (r["total"], len(r["cards"])))
        for c in r["cards"]:
            print("  %-18s %-30s L%s 费%s %s%s" % (
                c["cid"], c["name"][:28], c["lv"], c["cost"], c["color"], c["ctype"]))
    elif "series" in r:
        print("系列 %d 个：" % r["total"])
        for s in r["series"][:20]:
            print("  %-16s %d 张" % (s["id"], s["n"]))
    elif "decks" in r:
        print("卡组 %d 副（%s）：" % (len(r["decks"]), r["dir"]))
        for d in r["decks"]:
            print("  %-30s %d 张" % (d["name"], d["n"]))
    elif "violations" in r:
        print("禁限检查：%s" % ("通过 ✓" if r.get("pass") else "违规 %d 条" % len(r["violations"])))
        for v in r["violations"]:
            print("  - %s" % v)
    elif "ids" in r:
        print("%s：%d 张（未知卡号 %d）" % (r.get("name"), r.get("n", 0),
                                          len(r.get("unknown") or [])))
    elif "name" in r and "n" in r:
        print("已保存 %s（%d 张）" % (r["name"], r["n"]))
    elif "abilities" in r:
        print("%s %s  L%s 费%s %s  %s" % (r["cid"], r["name"], r["lv"], r["cost"],
                                          r["color"], r["completeness"]))
        print("  特征：%s" % "、".join(r["traits"]))
        print("  文本：%s" % (r["text"] or "（无）")[:220])
        for ab in r["abilities"]:
            print("  [%s/%s] %s" % (ab["kind"], ab["trigger"], ab["text"][:90]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


# ------------------------------------------------------------------ 详情用辅助

def _group_of(cid: str) -> str:
    """卡号前缀 → 作品组显示名（与系列下拉同口径）。"""
    p = cid.split("/")[0] if "/" in cid else ""
    if not p:
        return ""
    for name, prefixes in _series_groups().items():
        if p in prefixes:
            return name
    return p


# 参数 token 的中文注解（与桌面 `_step_tree_text` 的 `_TOK_CN` 同源）
_TOK_CN = {
    "SendStandingSelf": "（站姿自身送休息室）",
    "RestSelf": "（自身横置）",
    "SendSelf": "（自身送）",
    "Rest": "（横置）",
    "Clock": "（顶卡入时钟）",
    "StockBottomToWR": "（费用区底→休息室）",
    "SendClockBottomToWaitingRoom": "（时钟底→休息室）",
    "SendClimax": "（高潮送）",
    "SendClimaxNamedWR": "（高潮送：指定名）",
    "SendStageChar": "（舞台角色送）",
}
_NUM_OPS = ("GainPower", "LosePower", "GainSoul", "LoseSoul",
            "GainLevel", "LoseLevel", "GainPowerTargeted")
_TURN_LIMIT_TXT = "この能力は1ターンにつき"


def code_text(card) -> str:
    """引擎命令流文本（桌面详情「查看代码」= `_step_tree_text` 的移植）：
    每段能力一行头（`── 能力N  [kind]  触发: x`）+ 次数限制注记 + op 缩进树。
    桌面还会按对局上下文补「时限/作用域」注记，卡组编辑场景没有 game 上下文，此处不标（与桌面一致）。"""
    def _get(st, name, default=None):
        if hasattr(st, name):
            return getattr(st, name)
        if isinstance(st, dict):
            return st.get(name, default)
        return default

    def _fmt_args(args):
        parts = []
        for a in args:
            t = str(a)
            if t in _TOK_CN:
                t = t + _TOK_CN[t]
            parts.append(t)
        return "  ".join(parts)

    def _limit_note(ab, txt):
        unl = bool(_get(ab, "unlimited", False))
        try:
            tpt = int(_get(ab, "times_per_turn", 1) or 1)
        except Exception:                                                      # noqa: BLE001
            tpt = 1
        mode = _get(ab, "tpt_mode", "trigger") or "trigger"
        if unl:
            return ""
        if mode == "use":
            return ("限制：【ターン%d】每回合 %d 次（只算真正使用；条件不满足/拒绝/费用失败不占次数）"
                    % (tpt, tpt))
        if tpt > 1:
            return ("限制：1ターンにつき%d回まで発動する（触发即占 —— 即使不发动也消耗）" % tpt)
        if _TURN_LIMIT_TXT in (txt or ""):
            return "限制：1ターンにつき1回まで発動する（触发即占 —— 即使不发动也消耗）"
        return ""

    def _walk(steps, depth, out):
        for st in steps or []:
            op = _get(st, "op", "") or ""
            args = _get(st, "args", []) or []
            children = _get(st, "children", []) or []
            line = "  " * depth + op
            if args:
                line += "  " + _fmt_args(args)
            out.append(line)
            if children:
                _walk(children, depth + 1, out)

    out: List[str] = []
    for i, ab in enumerate(getattr(card, "abilities", None) or []):
        kind = _get(ab, "kind", "") or ""
        trig = _get(ab, "trigger", "") or ""
        txt = _get(ab, "text", "") or ""
        out.append("── 能力%d  [%s]  触发: %s" % (i + 1, kind, trig or "—"))
        note = _limit_note(ab, txt)
        if note:
            out.append("  " + note)
        _walk(_get(ab, "body", []) or [], 1, out)
    return "\n".join(out)


def name_refs(cid: str, name: str, limit: int = 30) -> Dict[str, Any]:
    """效果文本里引用的卡名 → 同作品内的卡号列表（桌面 `_name_index` 的口径）：
    按作品前缀分桶；**精确命中优先**，落空回退**子串**匹配；同 base 编号（`P02`/`P02aSP`）
    视为罕度差异，只留字典序最小的那个（不同 base 是不同卡，全保留）。"""
    pref = cid.split("/")[0] if "/" in cid else ""
    key = re.sub(r"[\s\u3000]", "", name or "")
    if not key:
        return {"ok": True, "cards": [], "exact": False}
    exact: List[str] = []
    sub: List[str] = []
    for it in index():
        if pref and it["sid"].split("/")[0] != pref:
            continue
        nm = re.sub(r"[\s\u3000]", "", it["name"] or "")
        if not nm:
            continue
        if nm == key:
            exact.append(it["cid"])
        elif key in nm:
            sub.append(it["cid"])
    use = exact or sub
    bybase: Dict[str, str] = {}
    for c in use:
        b = re.sub(r"([0-9]+)[A-Za-z].*$", r"\1", c)
        if b not in bybase or c < bybase[b]:
            bybase[b] = c
    out = sorted(bybase.values())[:max(1, int(limit))]
    kind = "name" if out else ""
    if not out:
        # [R620] 卡名两轮都落空 ⇒ 最后一轮查 **Link 组名**（例：「７つのかくご」不是卡名，
        #   而是链接组的组名 —— 原先点了没反应）。
        link = _link_index(pref).get(key) or []
        if link:
            out = sorted(link)[:max(1, int(limit))]
            kind = "link"
    return {"ok": True, "cards": out, "exact": bool(exact), "n": len(out), "kind": kind}


# ------------------------------------------------------------------ 卡盒（set）

def _pr_eids() -> set:
    """PR 卡盒 eid（官网名以「PRカード」开头）：**跨系列全集**，不能出现在某系列的卡盒下拉里。"""
    try:
        from ws.jp_import import load_jp_expansion_names
        en = load_jp_expansion_names() or {}
        ids = {int(k) for k, v in en.items()
               if str(k).isdigit()
               and str((v or {}).get("name") or "").startswith("PRカード")}
        if ids:
            return ids
    except Exception:                                                          # noqa: BLE001
        pass
    return {11, 12, 13}


def _eid_cids() -> Dict[str, int]:
    """{卡号: 官网卡盒 eid} —— 读 `jp_data/<eid>.json` 的卡号建表，带磁盘缓存
    `jp_data/.card_eid_map.json`（签名 = 文件名+mtime+size，与桌面 `_card_eid_map` 同机制）。"""
    if _S.get("eidmap") is not None:
        return _S["eidmap"]
    try:
        from ws.jp_import import _JP_DATA_DIR as d
    except Exception:                                                          # noqa: BLE001
        return {}
    try:
        files = sorted(f for f in os.listdir(d)
                       if f.endswith(".json") and f[:-5].isdigit())
    except Exception:                                                          # noqa: BLE001
        return {}
    # 签名**只认文件名集合**：重解析只改 abilities、**不改卡号集合**，所以不该让映射失效
    #（含 mtime/size 时每次重解析后首查都要重建 —— 手机上是 95MB 全读，实测几十秒）。
    # 新增/删除系列会换文件名 ⇒ 仍能正确失效。
    sig = list(files)
    cache = os.path.join(d, ".card_eid_map.json")
    try:
        if os.path.isfile(cache):
            with open(cache, encoding="utf-8") as fh:
                blob = json.load(fh)
            if blob.get("sig") == sig and isinstance(blob.get("map"), dict):
                _S["eidmap"] = {k: int(v) for k, v in blob["map"].items()}
                return _S["eidmap"]
    except Exception:                                                          # noqa: BLE001
        pass
    m: Dict[str, int] = {}
    for fn in files:
        eid = int(fn[:-5])
        try:
            with open(os.path.join(d, fn), encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:                                                      # noqa: BLE001
            continue
        for it in data:
            cid = (it.get("card_id") or "").strip()
            if cid:
                m[cid] = eid
    _S["eidmap"] = m
    try:
        with open(cache, "w", encoding="utf-8") as fh:
            json.dump({"sig": sig, "map": m}, fh, ensure_ascii=False)
    except Exception:                                                          # noqa: BLE001
        pass
    return m


def set_options(group: str) -> Dict[str, Any]:
    """某作品组的卡盒下拉（桌面 `_set_groups` 口径）。

    * 每个**预组**（td eid）独立一项，名字 = 官网 expansion 名原样（含 `[TD+]`/`[ID]` 前缀）；
    * **主系列**多个 eid 合并为一项（官网名优先，回退前缀名）；
    * 无官网映射 → 用卡号前缀当名字（按前缀过滤）；
    * PR 卡盒跨系列 ⇒ 不进任何系列的卡盒下拉；
    * **未选系列时没有卡盒选项**（与桌面 `_refresh_set_opts` 一致）。
    """
    if not group:
        return {"ok": True, "sets": []}
    prefixes = set(_series_groups().get(group) or [])
    if not prefixes:
        return {"ok": True, "sets": []}
    # 卡盒粒度是 **set 代号**（`BD/W54`），不是卡号前缀（`BD`）—— 与桌面 `_sets_of_series` 一致
    set_keys = sorted({it["sid"] for it in index()
                       if it["sid"].split("/")[0] in prefixes})
    try:
        from ws.jp_import import load_series_prefix_map, load_jp_expansion_names
        pm = load_series_prefix_map() or {}
        exn = load_jp_expansion_names() or {}
    except Exception:                                                          # noqa: BLE001
        pm, exn = {}, {}
    pr = _pr_eids()
    out: Dict[str, Dict[str, list]] = {}
    for sk in set_keys:
        m = pm.get(sk.upper()) or pm.get(sk) or {}
        tds = [e for e in (m.get("td") or []) if isinstance(e, int) and e not in pr]
        mains = [e for e in (m.get("main") or [])
                 if isinstance(e, int) and e not in tds and e not in pr]
        if not tds and not mains:
            slot = out.setdefault(sk, {"eids": [], "prefixes": []})
            slot["prefixes"].append(sk)
            continue
        for eid in tds:
            nm = (exn.get(str(eid)) or {}).get("name") or ("%s [预组]" % sk)
            slot = out.setdefault(nm, {"eids": [], "prefixes": []})
            slot["eids"].append(eid)
        if mains:
            nm = ""
            for eid in mains:
                nm = (exn.get(str(eid)) or {}).get("name") or ""
                if nm:
                    break
            slot = out.setdefault(nm or sk, {"eids": [], "prefixes": []})
            slot["eids"].extend(mains)
    arr = [{"name": k, "eids": sorted(set(v["eids"])),
            "prefixes": sorted(set(v["prefixes"]))} for k, v in out.items()]
    arr.sort(key=lambda x: x["name"])
    return {"ok": True, "group": group, "sets": arr}


def _resolve_set(group: str, set_key: str) -> Optional[Dict[str, Any]]:
    if not set_key:
        return None
    for opt in set_options(group).get("sets") or []:
        if opt["name"] == set_key:
            return opt
    return {"eids": [], "prefixes": []}          # 找不到 → 空（不显示任何卡）


def _link_index(pref: str) -> Dict[str, List[str]]:
    """`Link:<组名>` → 同作品内的卡号列表（桌面 `_link_index`，R620/R621/R703）。

    链接组的组名**不是任何卡的卡名**（如「７つのかくご」）⇒ 卡名索引查不到，必须单独建；
    与卡名索引一样**限同作品**、并做**同 base 编号去重**（`037`/`037S` 只留 `037`）。
    按作品前缀分桶缓存（`_S["linkidx"]`）。
    """
    cache = _S.get("linkidx")
    if not isinstance(cache, dict):
        cache = {}
        _S["linkidx"] = cache
    if pref in cache:
        return cache[pref]
    ix: Dict[str, List[str]] = {}
    for cid, c in _pool().cards.items():
        if pref and cid.split("/")[0] != pref:
            continue
        for ab in (getattr(c, "abilities", None) or []):
            for tg in (getattr(ab, "tags", None) or []):
                s = str(tg)
                if not s.startswith("Link:"):
                    continue
                g = re.sub(r"[\s\u3000]", "", s[5:])
                if g:
                    ix.setdefault(g, []).append(cid)
    for k, v in list(ix.items()):
        byb: Dict[str, str] = {}
        for c in v:
            b = re.sub(r"([0-9]+)[A-Za-z].*$", r"\1", c)
            if b not in byb or c < byb[b]:
                byb[b] = c
        ix[k] = sorted(byb.values())
    cache[pref] = ix
    return ix


def _icon_txt() -> Dict[str, str]:
    """`{图标 key: 中文名}`（桌面 `zh_desc._TRIG_ICON_TXT`，14 条）—— 无素材时的文字回退。"""
    try:
        from ws.zh_desc import _TRIG_ICON_TXT
        return {str(k): str(v) for k, v in _TRIG_ICON_TXT.items()}
    except Exception:                                                          # noqa: BLE001
        return {}


def _zh_index() -> Dict[str, str]:
    """`{卡号: 中文效果}`（磁盘缓存 `jp_data/.zh_cache.json`）—— 供**中文关键字搜索**。

    与桌面 R481 同口径（卡名/卡号先比、都没命中再比中文）；桌面靠内存缓存，手机端重启即失效
    ⇒ 落盘复用。签名只认 `jp_data` 的 json 文件名集合（重解析不改卡号集合）。
    """
    if _S.get("zh") is not None:
        return _S["zh"]
    try:
        from ws.jp_import import _JP_DATA_DIR as d
    except Exception:                                                          # noqa: BLE001
        return {}
    try:
        files = sorted(f for f in os.listdir(d)
                       if f.endswith(".json") and f[:-5].isdigit())
    except Exception:                                                          # noqa: BLE001
        return {}
    cache = os.path.join(d, ".zh_cache.json")
    try:
        if os.path.isfile(cache):
            with open(cache, encoding="utf-8") as fh:
                blob = json.load(fh)
            if blob.get("sig") == files and isinstance(blob.get("map"), dict):
                _S["zh"] = blob["map"]
                return _S["zh"]
    except Exception:                                                          # noqa: BLE001
        pass
    try:
        from ws.zh_desc import describe_card_zh
    except Exception:                                                          # noqa: BLE001
        return {}
    m: Dict[str, str] = {}
    for cid, c in _pool().cards.items():
        try:
            z = (describe_card_zh(c) or "").strip()
        except Exception:                                                      # noqa: BLE001
            z = ""
        if z:
            m[cid] = z
    _S["zh"] = m
    try:
        with open(cache, "w", encoding="utf-8") as fh:
            json.dump({"sig": files, "map": m}, fh, ensure_ascii=False)
    except Exception:                                                          # noqa: BLE001
        pass
    return m


def _zh_of(cid: str) -> str:
    """该卡的中文效果文本（没有则空串）。"""
    return _zh_index().get(cid) or ""


def zh_warm(step: int = 200) -> Dict[str, Any]:
    """**分块**推进中文索引（桌面 `_warm_zh_effect_cache`：每块 200 张、让出主线程）。

    单次调用最多解析 `step` 张卡 ⇒ 调用方（UI 协程）可反复调用而不卡界面；
    磁盘缓存命中则一次完成。返回 `{done, n, total}`。
    """
    if _S.get("zh") is not None:
        return {"ok": True, "done": True, "n": len(_S["zh"]), "total": len(_S["zh"])}
    try:
        from ws.jp_import import _JP_DATA_DIR as d
    except Exception:                                                          # noqa: BLE001
        return {"ok": False, "done": True, "n": 0, "total": 0}
    try:
        files = sorted(f for f in os.listdir(d)
                       if f.endswith(".json") and f[:-5].isdigit())
    except Exception:                                                          # noqa: BLE001
        return {"ok": False, "done": True, "n": 0, "total": 0}
    cache = os.path.join(d, ".zh_cache.json")
    try:
        if os.path.isfile(cache):
            with open(cache, encoding="utf-8") as fh:
                blob = json.load(fh)
            if blob.get("sig") == files and isinstance(blob.get("map"), dict):
                _S["zh"] = blob["map"]
                return {"ok": True, "done": True, "n": len(_S["zh"]), "total": len(_S["zh"])}
    except Exception:                                                          # noqa: BLE001
        pass
    try:
        from ws.zh_desc import describe_card_zh
    except Exception:                                                          # noqa: BLE001
        return {"ok": False, "done": True, "n": 0, "total": 0}
    st = _S.get("zh_warm")
    cards = list(_pool().cards.items())
    if not isinstance(st, dict):
        st = {"i": 0, "m": {}}
        _S["zh_warm"] = st
    end = min(len(cards), st["i"] + max(1, int(step)))
    for cid, c in cards[st["i"]:end]:
        try:
            z = (describe_card_zh(c) or "").strip()
        except Exception:                                                      # noqa: BLE001
            z = ""
        if z:
            st["m"][cid] = z
    st["i"] = end
    done = end >= len(cards)
    if done:
        _S["zh"] = st["m"]
        _S.pop("zh_warm", None)
        try:
            with open(cache, "w", encoding="utf-8") as fh:
                json.dump({"sig": files, "map": st["m"]}, fh, ensure_ascii=False)
        except Exception:                                                      # noqa: BLE001
            pass
    return {"ok": True, "done": done, "n": st["i"], "total": len(cards)}


# ---------------------------------------------------------------- M4d 数据层

def _disp_name(rule_name: str) -> str:
    """系列显示名（别名 > 汉化表 > 原名）—— 桌面 `series_display_name` 同口径。"""
    try:
        from ws.jp_rule_titles import series_display_name
        return str(series_display_name(rule_name) or rule_name)
    except Exception:                                                          # noqa: BLE001
        return rule_name


def dominant_group(ids: List[str]) -> str:
    """卡组的**主系列**（作品组）—— 桌面 `_load_deck` 尾部的自动切池口径：
    按卡号前缀归到作品组，取**卡数最多**者（并列取组名字典序最小，保证确定性）。"""
    g = _series_groups()
    cnt: Dict[str, int] = {}
    for cid in ids or []:
        if "/" not in cid:
            continue
        key = cid.split("/")[0]
        for name, prefixes in g.items():
            if key in prefixes:
                cnt[name] = cnt.get(name, 0) + 1
                break
    best, best_n = "", -1
    for name in sorted(cnt):
        if cnt[name] > best_n:
            best, best_n = name, cnt[name]
    return best


def series_renames() -> Dict[str, str]:
    """`{原名: 别名}` —— 桌面 `jp_rule_titles.load_series_rename`（数据根 `jp_data/series_rename.json`）。"""
    try:
        from ws.jp_rule_titles import load_series_rename
        return {str(k): str(v) for k, v in (load_series_rename() or {}).items() if v}
    except Exception:                                                          # noqa: BLE001
        return {}


def rename_series(old: str, new: str = "") -> Dict[str, Any]:
    """给作品组起别名（`new` 传空 ⇒ 清除）；写数据根，**不碰 `ws/`**。"""
    old = (old or "").strip()
    if not old:
        return {"ok": False, "error": "缺少原系列名"}
    m = dict(series_renames())
    if (new or "").strip():
        m[old] = (new or "").strip()
    else:
        m.pop(old, None)
    try:
        from ws.jp_rule_titles import save_series_rename
        path = save_series_rename(m)
        return {"ok": True, "path": path, "renames": m}
    except Exception as e:                                                     # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def set_pending_group(name: str) -> Dict[str, Any]:
    """记下「卡组页要求卡池切到的作品组」—— 手机端两页分离，桌面是同一窗口 `series_var.set`。"""
    _S["pending_group"] = str(name or "")
    return {"ok": True}


def take_pending_group() -> Dict[str, Any]:
    """取走并清空（一次性，避免每次进卡池都被重置）。"""
    v = _S.get("pending_group") or ""
    _S["pending_group"] = ""
    return {"ok": True, "group": v}
