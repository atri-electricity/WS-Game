# -*- coding: utf-8 -*-
"""[M2] App 内「抓取系列 + 下载卡图」的无头实现（桌面 / Android 通用）。

桌面端 tkui 里的「抓取当前系列 / 更新最新系列」用的是同一套接口，本模块把它包成
**无头、可被手机调用**的形态：

    exps  = fetch_expansions()              # 官网系列列表
    save_jp_expansion_names(exps)           # 持久化系列名（下拉/展示用）
    items = fetch_cards(eid)                # 只抓一次官网
    update_prefix_map_from_items(eid, items)  # 新系列的卡号前缀进映射
    stats = import_expansion_fast(eid, items=items, progress=…, img_progress=…)
                                            # 解析卡数据 + 线程池并发下载卡图

本模块在此之上加：
  * `list_series()`    系列列表 + **本地状态**（有没有 json / 卡图是否齐全 / 占用空间）；
  * `fetch_series()`   带**进度状态**（供 UI 轮询）与「已齐全则跳过」的下载入口；
  * `delete_series()`  删除某系列的 json 与卡图（腾空间）；
  * `disk_usage()`     数据/卡图占用统计；
  * `status()`         线程安全的状态快照（`phase/done/total/note/error`）。

数据根：一律走 `ws.app_path('jp_data')` / `app_path('jp_img')`（Android 上由
`WS_DATA_ROOT` 指向应用目录 ⇒ 不需要任何存储权限）。**App 包内不携带任何卡数据/卡图。**

用法（桌面自测，建议先指到临时目录以免动到正式数据）：
    python mobile/m2_download.py --list
    python mobile/m2_download.py --data-root %TEMP%\\ws_m2 --fetch 554
    python mobile/m2_download.py --usage
    python mobile/m2_download.py --delete 554
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from typing import Any, Dict, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_EXP_CACHE = ".m2_expansions.json"      # 系列列表缓存（放在 jp_data 下）
_EXP_TTL = 24 * 3600                    # 缓存有效期（秒）

_lock = threading.Lock()
_status: Dict[str, Any] = {
    "running": False, "phase": "", "eid": None, "name": "",
    "done": 0, "total": 0, "note": "", "error": "", "started": 0.0,
    "stats": None,
}


def _ensure_import_path() -> None:
    for cand in (os.path.dirname(_HERE), _HERE):
        if os.path.isdir(os.path.join(cand, "ws")) and cand not in sys.path:
            sys.path.insert(0, cand)


def set_data_root(path: Optional[str]) -> str:
    """在导入 ws 之前设置数据根（Android：应用目录）。返回生效值。"""
    if path:
        os.environ["WS_DATA_ROOT"] = os.path.abspath(path)
    return os.environ.get("WS_DATA_ROOT") or ""


def _set(**kw) -> None:
    with _lock:
        _status.update(kw)


def status() -> Dict[str, Any]:
    """线程安全的状态快照（UI 轮询用）。"""
    with _lock:
        return dict(_status)


def _dirs():
    """(jp_data 目录, jp_img 目录)——延迟取，保证 WS_DATA_ROOT 已生效。"""
    _ensure_import_path()
    from ws import app_path
    return app_path("jp_data"), app_path("jp_img")

# ---------------------------------------------------------------- 系列列表
def list_series(refresh: bool = False) -> List[Dict[str, Any]]:
    """官网系列列表 + 本地状态。

    每项：`{eid, name, side, newest, has_data, data_mb, images, images_total,
    images_ready, img_mb}`；`images`/`images_ready` 以「本地卡图文件是否齐全」判定
    （需要本地已有 json 才能算，未下载时为空）。
    列表本身缓存 24h（`jp_data/.m2_expansions.json`），`refresh=True` 强制重抓。
    """
    _ensure_import_path()
    from ws.jp_fetch import fetch_expansions
    from ws.jp_import import save_jp_expansion_names

    jp_data, jp_img = _dirs()
    os.makedirs(jp_data, exist_ok=True)
    cache = os.path.join(jp_data, _EXP_CACHE)
    exps: List[dict] = []
    if not refresh and os.path.isfile(cache):
        try:
            with open(cache, encoding="utf-8") as f:
                blob = json.load(f)
            if time.time() - float(blob.get("ts") or 0) < _EXP_TTL:
                exps = blob.get("exps") or []
        except Exception:
            exps = []
    if not exps:
        exps = fetch_expansions()
        try:
            with open(cache, "w", encoding="utf-8") as f:
                json.dump({"ts": time.time(), "exps": exps}, f, ensure_ascii=False)
        except Exception:
            pass
        try:
            save_jp_expansion_names(exps)      # 与桌面端一致：持久化系列名
        except Exception:
            pass

    _pfx = _eid_prefixes()          # {eid: [卡号前缀]} —— 供系列搜索按卡编号命中
    out: List[Dict[str, Any]] = []
    for e in exps:
        eid = int(e.get("id") or 0)
        if not eid:
            continue
        jpath = os.path.join(jp_data, "%d.json" % eid)
        item = {
            "eid": eid,
            "name": (e.get("name") or "").strip(),
            "side": (e.get("side") or "").strip(),
            "newest": int(e.get("newest_flg") or 0),
            "has_data": os.path.isfile(jpath),
            "data_mb": round(os.path.getsize(jpath) / 1048576.0, 2) if os.path.isfile(jpath) else 0.0,
            "images": 0, "images_total": 0, "images_ready": False, "img_mb": 0.0,
            "prefixes": _pfx.get(eid, []),      # 卡号前缀（按卡编号搜系列用）
        }
        if item["has_data"]:
            try:
                with open(jpath, encoding="utf-8") as f:
                    cards = json.load(f)
                pics = {(c.get("image") or "").strip() for c in cards
                        if isinstance(c, dict) and (c.get("image") or "").strip()}
                have = sum(1 for p in pics
                           if os.path.isfile(os.path.join(jp_img, p.replace("/", os.sep))))
                item["images"], item["images_total"] = have, len(pics)
                item["images_ready"] = bool(pics) and have >= len(pics)
            except Exception:
                pass
        out.append(item)
    out.sort(key=lambda r: (-r["newest"], -r["eid"]))
    return out


def series_card_count(eid: int) -> int:
    """本地已有该系列 json 时的卡数（没有则 0）。"""
    jp_data, _ = _dirs()
    p = os.path.join(jp_data, "%d.json" % eid)
    try:
        with open(p, encoding="utf-8") as f:
            return len(json.load(f))
    except Exception:
        return 0


def images_complete(eid: int) -> bool:
    """本地卡图是否齐全（无 json 视为不齐全）。"""
    jp_data, jp_img = _dirs()
    p = os.path.join(jp_data, "%d.json" % eid)
    try:
        with open(p, encoding="utf-8") as f:
            cards = json.load(f)
    except Exception:
        return False
    pics = [(c.get("image") or "").strip() for c in cards if isinstance(c, dict)]
    pics = [p2 for p2 in pics if p2]
    if not pics:
        return False
    return all(os.path.isfile(os.path.join(jp_img, p2.replace("/", os.sep))) for p2 in pics)


# ---------------------------------------------------------------- 抓取
def fetch_series(eid: int, images: bool = True, workers: int = 8,
                 force: bool = False, name: str = "") -> Dict[str, Any]:
    """抓取并导入一个系列（解析卡数据 + 可选并发下载卡图）。

    `force=False` 且本地「json 已在 + 卡图齐全」时直接跳过（返回 `skipped=True`）。
    跑的过程中 `status()` 会被持续更新（`phase` / `done` / `total` / `note`）。
    """
    _ensure_import_path()
    from ws.jp_fetch import fetch_cards, update_prefix_map_from_items
    from ws.jp_import import import_expansion_fast

    jp_data, jp_img = _dirs()
    os.makedirs(jp_data, exist_ok=True)
    os.makedirs(jp_img, exist_ok=True)
    if status().get("running"):
        return {"ok": False, "error": "已有下载在进行中", "eid": eid}

    t0 = time.perf_counter()
    _set(running=True, phase="fetch", eid=eid, name=name, done=0, total=0,
         note="正在从官网抓取卡表…", error="", started=t0, stats=None)
    try:
        if not force and os.path.isfile(os.path.join(jp_data, "%d.json" % eid)) \
                and (not images or images_complete(eid)):
            _set(running=False, phase="done", note="本地已齐全，跳过",
                 stats={"skipped": True}, error="")
            return {"ok": True, "skipped": True, "eid": eid,
                    "seconds": round(time.perf_counter() - t0, 2)}

        items = fetch_cards(eid, progress=lambda cur, tot: _set(
            phase="fetch", total=int(tot or 0), done=int(cur or 0),
            note="官网卡表 %d/%d 页" % (cur, tot)))
        if not items:
            raise RuntimeError("官网返回 0 张卡（系列 id 是否正确？）")
        try:
            update_prefix_map_from_items(eid, items)      # 新前缀进映射
        except Exception:
            pass
        _set(phase="parse", total=len(items), done=0,
             note="共 %d 张，开始解析/下载…" % len(items))

        if images:
            stats = import_expansion_fast(
                eid, items=items, workers=workers,
                progress=lambda t: _set(phase="parse",
                                        note=str(t).split("：")[-1][:60]),
                img_progress=lambda d, tt: _set(phase="images", done=int(d),
                                                total=int(tt),
                                                note="卡图 %d/%d" % (d, tt)))
        else:
            from ws.jp_import import import_expansion
            stats = import_expansion(
                eid, progress=lambda t: _set(phase="parse",
                                             note=str(t).split("：")[-1][:60]))
            stats = dict(stats)
            stats.setdefault("downloaded", 0)
            stats.setdefault("images_total", 0)
        secs = round(time.perf_counter() - t0, 2)
        stats = dict(stats)
        stats["seconds"] = secs
        _set(running=False, phase="done", done=stats.get("images_total", 0),
             total=stats.get("images_total", 0),
             note="完成：%d 卡，卡图 %d 张，%.1fs"
                  % (stats.get("total", 0), stats.get("downloaded", 0), secs),
             stats=stats, error="")
        return {"ok": True, "eid": eid, "stats": stats, "seconds": secs}
    except Exception as e:                                                     # noqa: BLE001
        msg = "%s: %s" % (type(e).__name__, e)
        _set(running=False, phase="error", error=msg, note="失败：" + msg)
        return {"ok": False, "eid": eid, "error": msg,
                "seconds": round(time.perf_counter() - t0, 2)}


def delete_series(eid: int, images: bool = True) -> Dict[str, Any]:
    """删除某系列：`{eid}.json`(+`.unknown.jsonl`) 与（可选）它自己的卡图。

    卡图按官网相对路径存放、**先读 json 里每张卡的 `image` 字段再删**（json 一删就无法判定归属）。
    只删该系列 json 里出现过的图，不碰别的系列；顺手清掉留下的空目录。
    """
    jp_data, jp_img = _dirs()
    removed: List[str] = []
    freed = 0
    img_removed = 0
    img_freed = 0
    jpath = os.path.join(jp_data, "%d.json" % eid)
    pics: List[str] = []
    if os.path.isfile(jpath):
        try:
            with open(jpath, encoding="utf-8") as f:
                cards = json.load(f)
            pics = [str((c or {}).get("image") or "").strip() for c in cards
                    if isinstance(c, dict)]
            pics = [p for p in pics if p]
        except Exception:
            pics = []
    if images and pics:
        dirs_touched = set()
        for p in sorted(set(pics)):
            rel = p.replace("/", os.sep)
            fp = os.path.join(jp_img, rel)
            dirs_touched.add(os.path.dirname(rel))
            if os.path.isfile(fp):
                try:
                    img_freed += os.path.getsize(fp)
                    os.remove(fp)
                    img_removed += 1
                except Exception:
                    pass
        for d in sorted(dirs_touched, key=len, reverse=True):
            dp = os.path.join(jp_img, d)
            try:
                if os.path.isdir(dp) and not os.listdir(dp):
                    os.rmdir(dp)
            except Exception:
                pass
    for suffix in (".json", ".unknown.jsonl"):
        p = os.path.join(jp_data, "%d%s" % (eid, suffix))
        if os.path.isfile(p):
            try:
                freed += os.path.getsize(p)
                os.remove(p)
                removed.append(os.path.basename(p))
            except Exception:
                pass
    return {"ok": True, "eid": eid, "removed": removed,
            "freed_mb": round(freed / 1048576.0, 2),
            "images_removed": img_removed,
            "images_freed_mb": round(img_freed / 1048576.0, 2)}


def disk_usage() -> Dict[str, Any]:
    """数据/卡图占用与系列计数。"""
    jp_data, jp_img = _dirs()

    def _size(root: str):
        total, files = 0, 0
        for dp, _d, names in os.walk(root):
            for n in names:
                try:
                    total += os.path.getsize(os.path.join(dp, n))
                    files += 1
                except Exception:
                    pass
        return total, files

    d_size, d_files = _size(jp_data)
    i_size, i_files = _size(jp_img)
    series = 0
    try:
        series = len([f for f in os.listdir(jp_data)
                      if f.endswith(".json") and f[:-5].isdigit()])
    except Exception:
        pass
    return {"jp_data_mb": round(d_size / 1048576.0, 1), "jp_data_files": d_files,
            "jp_img_mb": round(i_size / 1048576.0, 1), "jp_img_files": i_files,
            "series": series,
            "data_root": os.environ.get("WS_DATA_ROOT") or ""}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="M2 系列抓取 / 卡图下载（无头）")
    ap.add_argument("--data-root", default="", help="数据根（等价于先设 WS_DATA_ROOT）")
    ap.add_argument("--list", action="store_true", help="列出官网系列 + 本地状态")
    ap.add_argument("--refresh", action="store_true", help="强制重抓系列列表")
    ap.add_argument("--fetch", type=int, default=0, help="抓取指定 eid")
    ap.add_argument("--no-images", action="store_true", help="只抓卡数据，不下卡图")
    ap.add_argument("--force", action="store_true", help="本地已齐全也重抓")
    ap.add_argument("--delete", type=int, default=0, help="删除指定 eid 的本地数据")
    ap.add_argument("--usage", action="store_true", help="磁盘占用")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    a = ap.parse_args(argv)

    _ensure_import_path()

    set_data_root(a.data_root)
    if a.usage:
        print(json.dumps(disk_usage(), ensure_ascii=False))
        return 0
    if a.delete:
        print(json.dumps(delete_series(a.delete), ensure_ascii=False))
        return 0
    if a.fetch:
        def _p(st):
            if not a.json:
                print("  [%s] %s %s" % (st.get("phase"), st.get("note"),
                                        ("%d/%d" % (st.get("done"), st.get("total")))
                                        if st.get("total") else ""), flush=True)
        res = fetch_series(a.fetch, images=not a.no_images, force=a.force)
        if a.json:
            print(json.dumps(res, ensure_ascii=False))
        else:
            _p(status())
            print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    if a.list:
        rows = list_series(refresh=a.refresh)
        if a.json:
            print(json.dumps(rows, ensure_ascii=False))
            return 0
        print("=== 官网系列 %d 个（本地状态）===" % len(rows))
        local = [r for r in rows if r["has_data"]]
        print("本地已有数据：%d 个" % len(local))
        for r in local[:20]:
            print("  eid=%-6d %-38s 卡图 %4d/%-4d %-6s %5.2fMB"
                  % (r["eid"], r["name"][:36], r["images"], r["images_total"],
                     "齐全" if r["images_ready"] else "缺图", r["data_mb"]))
        print("--- 最新 10 个（★=官网最新标记）---")
        for r in rows[:10]:
            print("  %s eid=%-6d %s" % ("★" if r["newest"] else " ", r["eid"],
                                        r["name"][:50]))
        print(json.dumps(disk_usage(), ensure_ascii=False))
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


def _eid_prefixes() -> Dict[int, List[str]]:
    """`{eid: [卡号前缀]}` —— 由 `series_prefix_map.json` 反查。

    用途：系列下载页要能**按卡编号**（`THP`/`S130`/`BD/W54`）搜到系列。eid 与卡号前缀的
    对应关系只存在于这张表里（形如 `{"THP/S130": {"td": [...], "main": [552]}}`），
    而系列名本身（官网 expansion 名）未必含卡号。
    """
    try:
        from ws.jp_import import load_series_prefix_map
        pm = load_series_prefix_map() or {}
    except Exception:                                                          # noqa: BLE001
        return {}
    out: Dict[int, List[str]] = {}
    for p, m in pm.items():
        for kind in ("td", "main"):
            for e in (m or {}).get(kind) or []:
                if isinstance(e, int):
                    lst = out.setdefault(e, [])
                    if p not in lst:
                        lst.append(p)
    for v in out.values():
        v.sort()
    return out
