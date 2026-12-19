# -*- coding: utf-8 -*-
"""[M2] Android 端「系列下载」入口（Kotlin 通过 Chaquopy 调用）。

与 `m0_main.py` 同一套约定：函数返回 **JSON 字符串**，Kotlin 侧用 org.json 解析展示。

    init(data_root)                 一次调用：设 WS_DATA_ROOT + 让 ws/m2_download 可导入
    list(refresh=False)             官网系列表 + 本地状态（有数据/卡图齐全/大小）
    fetch(eid, images=True)         抓该系列（阻塞；Kotlin 放 IO 线程跑）
    status()                        进度快照（UI 轮询：phase/done/total/note/error）
    delete(eid)                     删除该系列的 json 与卡图
    usage()                         磁盘占用

范围：**只用 JP 池**；App 包内不携带任何卡数据/卡图，全部由用户在 App 内按需下载。
"""
from __future__ import annotations

import json
import os
import sys

_INIT: dict = {"root": "", "ok": False, "error": ""}


def _bootstrap() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)


def init(data_root: str = "") -> str:
    """设数据根 + 导入路径（幂等）。返回 JSON 状态。"""
    _bootstrap()
    root = os.path.abspath(data_root) if data_root else ""
    try:
        import m2_download
        m2_download.set_data_root(root)
        m2_download._ensure_import_path()
        if root:
            for sub in ("jp_data", "jp_img", "decks"):
                try:
                    os.makedirs(os.path.join(root, sub), exist_ok=True)
                except Exception:
                    pass
        _INIT.update(root=root, ok=True, error="")
    except Exception as e:                                                     # noqa: BLE001
        _INIT.update(root=root, ok=False, error="%s: %s" % (type(e).__name__, e))
    return json.dumps(dict(_INIT), ensure_ascii=False)


def _m2():
    _bootstrap()
    import m2_download
    return m2_download


def list(refresh: bool = False) -> str:                                        # noqa: A001
    """官网系列列表 + 本地状态（首次/强制刷新时联网，约 1-3s）。"""
    try:
        return json.dumps(_m2().list_series(refresh=bool(refresh)), ensure_ascii=False)
    except Exception as e:                                                     # noqa: BLE001
        return json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e),
                           "items": []}, ensure_ascii=False)


def fetch(eid: int, images: bool = True) -> str:
    """抓取并导入一个系列（含可选卡图下载）。阻塞；进度用 `status()` 轮询。"""
    try:
        res = _m2().fetch_series(int(eid), images=bool(images))
        if "stats" in res:
            res = dict(res)
            res["stats"] = {k: v for k, v in (res.get("stats") or {}).items()
                            if k not in ("path", "unknown_path")}
        return json.dumps(res, ensure_ascii=False)
    except Exception as e:                                                     # noqa: BLE001
        return json.dumps({"ok": False, "eid": int(eid),
                           "error": "%s: %s" % (type(e).__name__, e)},
                          ensure_ascii=False)


def status() -> str:
    """进度快照（UI 每 0.5-1s 轮询）。"""
    try:
        return json.dumps(_m2().status(), ensure_ascii=False)
    except Exception as e:                                                     # noqa: BLE001
        return json.dumps({"running": False, "error": "%s: %s" % (type(e).__name__, e)},
                          ensure_ascii=False)


def delete(eid: int) -> str:
    """删除该系列的本地数据与卡图（腾空间）。"""
    try:
        return json.dumps(_m2().delete_series(int(eid)), ensure_ascii=False)
    except Exception as e:                                                     # noqa: BLE001
        return json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)},
                          ensure_ascii=False)


def usage() -> str:
    """磁盘占用（jp_data / jp_img / 系列数）。"""
    try:
        return json.dumps(_m2().disk_usage(), ensure_ascii=False)
    except Exception as e:                                                     # noqa: BLE001
        return json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)},
                          ensure_ascii=False)
