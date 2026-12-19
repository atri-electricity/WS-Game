# -*- coding: utf-8 -*-
"""[M4] Android 端「卡池浏览 / 卡组编辑」入口（Kotlin 通过 Chaquopy 调用）。

与 `m2_main.py` / `m3_main.py` 同一套约定：函数返回 **JSON 字符串**。

    init(data_root)                  设数据根 + 导入路径（不装载卡池）
    search(query,color,ctype,series,lv_min,lv_max,offset,limit)   查卡（分页）
    detail(cid)                      卡详情（文本 / 特征 / 能力 / 解析完备性）
    series()                         系列列表（含张数）
    colors()                         颜色分布
    decks()                          卡组列表（名字 + 张数）
    load(name)                       读一副卡组（一行一个卡号）
    save(name, ids_json)             保存卡组（JSON 数组字符串）
    delete(name)                     删除卡组
    ban(ids_json)                    禁限检查（引擎 `ws.banlist.check_deck`）
"""
from __future__ import annotations

import json
import os
import sys
import time

_S: dict = {"root": "", "ok": False, "error": "", "load_seconds": 0.0, "img": ""}


def _bootstrap() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)


def _j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def _m4():
    _bootstrap()
    import m4_pool
    return m4_pool


def init(data_root: str = "") -> str:
    _bootstrap()
    root = os.path.abspath(data_root) if data_root else ""
    try:
        from headless_game import set_data_root, _ensure_import_path
        set_data_root(root)
        _ensure_import_path()
        if root:
            for sub in ("jp_data", "jp_img", "decks"):
                try:
                    os.makedirs(os.path.join(root, sub), exist_ok=True)
                except Exception:
                    pass
        _S.update(root=root, ok=True, error="")
        try:
            from ws import app_path
            _S["img"] = app_path("jp_img")
        except Exception:                                                      # noqa: BLE001
            _S["img"] = os.path.join(root, "jp_img") if root else ""
    except Exception as e:                                                     # noqa: BLE001
        _S.update(root=root, ok=False, error="%s: %s" % (type(e).__name__, e))
    return _j({"ok": _S["ok"], "root": _S["root"], "img_dir": _S["img"],
               "error": _S["error"]})


def _warm() -> None:
    """第一次查询前建索引（20778 张，约 0.3-0.6s）。"""
    if _S["load_seconds"]:
        return
    t0 = time.perf_counter()
    _m4().index()
    _S["load_seconds"] = round(time.perf_counter() - t0, 3)


def search(query: str = "", color: str = "", ctype: str = "", series: str = "",
           lv_min: int = -1, lv_max: int = 99, offset: int = 0, limit: int = 60,
           rarity: str = "", parse_only: bool = False, hide_rare: bool = False,
           group: str = "", set_key: str = "") -> str:
    try:
        _warm()
        r = _m4().list_cards(query=query, color=color, ctype=ctype, series=series,
                             lv_min=int(lv_min), lv_max=int(lv_max),
                             offset=int(offset), limit=int(limit),
                             rarity=rarity, parse_only=bool(parse_only),
                             hide_rare=bool(hide_rare), group=group, set_key=set_key)
        r["idx_seconds"] = _S["load_seconds"]
        return _j(r)
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "cards": []})


def detail(cid: str = "") -> str:
    try:
        _warm()
        return _j(_m4().card_detail(str(cid)))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


def resolve(ids_json: str = "[]") -> str:
    """卡号列表 → 展示信息（卡组编辑页载入卡组后调用）。"""
    try:
        _warm()
        ids = json.loads(ids_json or "[]")
        if not isinstance(ids, list):
            ids = []
        return _j(_m4().resolve([str(x) for x in ids]))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "cards": []})


def series() -> str:
    try:
        _warm()
        return _j(_m4().series_list())
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "series": []})


def colors() -> str:
    try:
        _warm()
        return _j(_m4().colors())
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "colors": []})


def decks() -> str:
    try:
        return _j(_m4().list_decks())
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "decks": []})


def load(name: str = "") -> str:                                               # noqa: A001
    try:
        _warm()
        return _j(_m4().load_deck(str(name)))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "ids": []})


def save(name: str = "", ids_json: str = "[]") -> str:
    try:
        ids = json.loads(ids_json or "[]")
        if not isinstance(ids, list):
            ids = []
        r = _m4().save_deck(str(name), [str(x) for x in ids])
        r["ban"] = _m4().ban_check([str(x) for x in ids])
        return _j(r)
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


def delete(name: str = "") -> str:
    try:
        return _j(_m4().delete_deck(str(name)))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


def ban(ids_json: str = "[]") -> str:
    try:
        _warm()
        ids = json.loads(ids_json or "[]")
        if not isinstance(ids, list):
            ids = []
        return _j(_m4().ban_check([str(x) for x in ids]))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "violations": []})


# ------------------------------------------------------------------ M4c 组卡规则

def _m4d():
    _bootstrap()
    import m4_deck
    return m4_deck


def set_options(group: str = "") -> str:
    """某作品组的卡盒（set）下拉 —— 桌面 `_set_groups` 口径。"""
    try:
        _warm()
        return _j(_m4().set_options(str(group)))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "sets": []})


def groups() -> str:
    """系列（作品组，官网规则 title 归并 —— 与桌面系列下拉同口径）。"""
    try:
        _warm()
        return _j(_m4().groups_list())
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "groups": []})


def rarities() -> str:
    """罕贵度下拉选项（池中实际出现过的，按官方顺序）。"""
    try:
        _warm()
        return _j(_m4().rarity_options())
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "rarities": []})


def ban_map() -> str:
    """禁限标记表 {cid: {kind, mark, max}} + 禁限表版本。"""
    try:
        _warm()
        d = _m4d()
        return _j({"ok": True, "version": d.ban_version(), "marks": d.ban_map()})
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "marks": {}})


def deck_status(ids_json: str = "[]") -> str:
    """牌组状态：总数/高潮/魂标/颜色/同名超限（桌面 `_refresh_current` 口径）。"""
    try:
        _warm()
        ids = json.loads(ids_json or "[]")
        if not isinstance(ids, list):
            ids = []
        return _j(_m4d().deck_status([str(x) for x in ids]))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


def can_add(ids_json: str = "[]", cid: str = "", ban_check: bool = True) -> str:
    """加卡闸门：50 张 / 8 高潮 / 同名 4（含禁限表与卡自带规则）/ 逐张禁限拦截。"""
    try:
        _warm()
        ids = json.loads(ids_json or "[]")
        if not isinstance(ids, list):
            ids = []
        return _j(_m4d().can_add([str(x) for x in ids], str(cid), bool(ban_check)))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "reason": "%s: %s" % (type(e).__name__, e)})


def sort_ids(ids_json: str = "[]") -> str:
    """一键整理：角色(等级,卡号) → 事件 → 高潮。"""
    try:
        _warm()
        ids = json.loads(ids_json or "[]")
        if not isinstance(ids, list):
            ids = []
        out = _m4d().sort_ids([str(x) for x in ids])
        return _j({"ok": True, "ids": out, "n": len(out)})
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "ids": []})


def name_refs(cid: str = "", name: str = "") -> str:
    """效果文本里的卡名 → 同作品卡号列表（详情弹窗的关联卡跳转）。"""
    try:
        _warm()
        return _j(_m4().name_refs(str(cid), str(name)))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "cards": []})


def reparse(dry: bool = False, limit: int = 0) -> str:
    """用当前引擎重新解析本地 jp_data/*.json（离线；不重新下载）。

    用途：`sync_engine.py` 只同步 .py，json 是下载时的产物 ⇒ 引擎更新后需要重解析一次。
    """
    try:
        _bootstrap()
        import m4_reparse
        r = m4_reparse.reparse_all(dry=bool(dry), limit=int(limit))
        return _j(r)
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


def refetch(eids_json: str = "[]") -> str:
    """重新从官网抓取 + 解析这些系列（**不下载卡图**）；空数组 = 刷新本地全部。"""
    try:
        _bootstrap()
        import m4_reparse
        eids = json.loads(eids_json or "[]")
        if not isinstance(eids, list):
            eids = []
        ids = [int(x) for x in eids if str(x).strip().isdigit()]
        r = m4_reparse.refetch_all(ids or None)
        return _j(r)
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


def zh_warm(step: int = 200) -> str:
    """分块预热中文搜索索引（每次最多 `step` 张，UI 反复调用直到 done）。"""
    try:
        _bootstrap()
        import m4_pool
        return _j(m4_pool.zh_warm(int(step)))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "done": True, "error": "%s: %s" % (type(e).__name__, e)})


def dominant_group(ids_json: str = "[]") -> str:
    """卡组主系列（作品组）—— 桌面载入后切池用。"""
    try:
        _warm()
        ids = json.loads(ids_json or "[]")
        if not isinstance(ids, list):
            ids = []
        return _j({"ok": True, "group": _m4().dominant_group([str(x) for x in ids])})
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "group": ""})


def rename_series(old: str = "", new: str = "") -> str:
    """给作品组起别名（空 new = 清除）；写数据根 `jp_data/series_rename.json`。"""
    try:
        _warm()
        return _j(_m4().rename_series(str(old), str(new)))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


def series_renames() -> str:
    try:
        _warm()
        return _j({"ok": True, "renames": _m4().series_renames()})
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "renames": {}})


def set_pending_group(name: str = "") -> str:
    """卡组页 → 卡池页的作品组切换请求（一次性）。"""
    try:
        _warm()
        return _j(_m4().set_pending_group(str(name)))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


def take_pending_group() -> str:
    try:
        _warm()
        return _j(_m4().take_pending_group())
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "group": ""})


def update_banlist() -> str:
    """从官网更新禁限表（联网）并清缓存。"""
    try:
        _warm()
        import m4_deck
        return _j(m4_deck.update_banlist())
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
