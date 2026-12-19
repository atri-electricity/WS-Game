# -*- coding: utf-8 -*-
"""[M4h] 用**当前引擎**重新解析本地 `jp_data/*.json` 的解析产物（不联网、不重新下载）。

## 为什么需要
`jp_data/<eid>.json` 不是原始数据，而是**解析产物缓存** —— 由「下载那一刻的引擎」把官网文本
解析成 abilities 树后写盘。`sync_engine.py` 只同步 `ws/*.py`（引擎代码），**不会重解析 json**，
所以引擎更新后设备上的产物仍是旧的。

实测（桌面 vs 设备同一份 `552.json`，256 张）：
  * 内容不同 **74 张**；
  * 典型差异：桌面 `If ["PerTarget HasTrait 幻想郷"]`（新）vs 设备 `If ["HasTrait 幻想郷"]`（旧）；
  * `soul` 等数值字段也有修正。
json 里**没有引擎版本标记**（16 个字段都是卡本身数据），因此只能靠「重跑一遍解析」来刷新。

## 做法
对每个 json 条目：`_dict_to_card` → `parse_jp_card(text)` → `_absorb_static_tags` →
`assess_completeness` → `card_to_dict` 写回。与 `import_expansion*` 的写盘结构完全一致，
所以桌面/手机的卡池装载（`load_jp_cards`）照旧能读。

入口：
    reparse_all(progress=None, dry=False)   整目录
    reparse_file(path, dry=False)           单个 json
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Callable, Dict, List, Optional

_S: Dict[str, Any] = {"dir": ""}


def _data_dir() -> str:
    from ws.jp_import import _JP_DATA_DIR
    return _JP_DATA_DIR


def _session():
    from ws.jp_import import (_dict_to_card, card_to_dict,      # noqa: PLC0415
                              _absorb_static_tags, assess_completeness)
    from ws.jp_effect import parse_jp_card
    return _dict_to_card, card_to_dict, _absorb_static_tags, assess_completeness, parse_jp_card


def reparse_entry(d: Dict[str, Any], fns=None) -> Dict[str, Any]:
    """一条 json 记录 → 用当前引擎重解析后的记录。"""
    _dict_to_card, card_to_dict, _absorb_static_tags, assess_completeness, parse_jp_card = \
        fns or _session()
    card = _dict_to_card(d)
    text = getattr(card, "text", "") or ""
    abilities, backup, unknown = parse_jp_card(text)
    card.abilities = abilities
    if backup is not None:
        card.backup = backup
    _absorb_static_tags(card)
    card.completeness = "; ".join(assess_completeness(abilities, unknown) or [])
    return card_to_dict(card)


def reparse_file(path: str, dry: bool = False,
                 progress: Optional[Callable[[str, int, int], None]] = None) -> Dict[str, Any]:
    """重解析一个 json（原地写回）；返回 {ok, file, cards, changed}。"""
    fns = _session()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:                                                     # noqa: BLE001
        return {"ok": False, "file": os.path.basename(path),
                "error": "%s: %s" % (type(e).__name__, e), "cards": 0, "changed": 0}
    if not isinstance(data, list):
        return {"ok": False, "file": os.path.basename(path), "error": "不是卡数组",
                "cards": 0, "changed": 0}
    out: List[Dict[str, Any]] = []
    changed = 0
    for i, d in enumerate(data):
        try:
            nd = reparse_entry(d, fns)
        except Exception:                                                      # noqa: BLE001
            nd = d                                   # 单张失败就保留原样
        if json.dumps(nd, sort_keys=True, ensure_ascii=False) != \
           json.dumps(d, sort_keys=True, ensure_ascii=False):
            changed += 1
        out.append(nd)
        if progress is not None and (i % 50 == 0):
            progress(os.path.basename(path), i, len(data))
    if not dry:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False)
        os.replace(tmp, path)
    return {"ok": True, "file": os.path.basename(path), "cards": len(data), "changed": changed}


def reparse_all(progress: Optional[Callable[[str, int, int], None]] = None,
                dry: bool = False, limit: int = 0) -> Dict[str, Any]:
    """重解析数据根下 `jp_data/*.json`（跳过缓存/索引类 json）。"""
    d = _data_dir()
    skip = {"series_prefix_map.json", "img_index_cache.json", "parse_status_cache.json",
            ".card_eid_map.json", "jp_expansion_names.json", "pr_cards.json"}
    files = sorted(f for f in os.listdir(d)
                   if f.endswith(".json") and f not in skip and re_isdigit(f[:-5]))
    if limit:
        files = files[:limit]
    t0 = time.perf_counter()
    total_cards = 0
    total_changed = 0
    failed: List[str] = []
    for k, fn in enumerate(files, 1):
        r = reparse_file(os.path.join(d, fn), dry=dry, progress=progress)
        if not r.get("ok"):
            failed.append("%s(%s)" % (fn, r.get("error")))
            continue
        total_cards += r["cards"]
        total_changed += r["changed"]
        if progress is not None:
            progress("文件 %d/%d %s" % (k, len(files), fn), k, len(files))
    out = {"ok": True, "dir": d, "files": len(files), "cards": total_cards,
           "changed": total_changed, "failed": failed[:8],
           "seconds": round(time.perf_counter() - t0, 2), "dry": dry}
    if not dry:
        out["reload"] = reload_pool()          # 否则 App 内存里还是旧产物
    return out


def re_isdigit(s: str) -> bool:
    return s.isdigit()


def local_eids() -> List[int]:
    """本地 jp_data 里已有的系列 id（数字名 json）。"""
    d = _data_dir()
    out = []
    for f in os.listdir(d):
        if f.endswith(".json") and f[:-5].isdigit():
            try:
                out.append(int(f[:-5]))
            except Exception:                                                  # noqa: BLE001
                pass
    return sorted(out)


def refetch_all(eids: Optional[List[int]] = None,
                progress: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """**重新从官网抓取并解析**这些系列（不下载卡图）—— 与当前官网 + 当前引擎完全对齐。

    `eids=None` 时刷新本地已有的全部系列。注意：需要联网；卡图不动
    （`import_expansion` 只负责抓数据 + 解析 + 写 `jp_data/<eid>.json`）。
    """
    from ws.jp_import import import_expansion                           # noqa: PLC0415
    ids = list(eids) if eids else local_eids()
    t0 = time.perf_counter()
    done, failed = [], []
    total_cards = 0
    for i, eid in enumerate(ids, 1):
        if progress:
            progress("系列 %d/%d（eid=%d）：正在重新抓取…" % (i, len(ids), eid))
        try:
            st = import_expansion(int(eid))
            total_cards += int((st or {}).get("total") or 0)
            done.append(int(eid))
        except Exception as e:                                                 # noqa: BLE001
            failed.append("%s(%s: %s)" % (eid, type(e).__name__, e))
    return {"ok": True, "series": len(ids), "done": done[:50], "failed": failed[:8],
            "cards": total_cards, "seconds": round(time.perf_counter() - t0, 2),
            "reload": reload_pool()}


def reload_pool() -> Dict[str, Any]:
    """清掉内存里的卡池与索引（含 M3 复用的那份）并删掉 jp 装载缓存。

    重解析/重抓改的是磁盘 json；App 内存里的池不会自己更新 —— 不调本函数的话，
    用户回到卡池看到的还是**旧产物**（实测踩过）。下次查询会重新装池（约 1-2s）。
    """
    cleared: List[str] = []
    try:
        import m4_pool                                                       # noqa: PLC0415
        for k in ("pool", "idx", "byid", "groups"):
            if k in m4_pool._S:
                m4_pool._S[k] = None
        cleared.append("m4_pool")
    except Exception:                                                          # noqa: BLE001
        pass
    try:
        import m3_main                                                       # noqa: PLC0415
        s = getattr(m3_main, "_S", None)
        if isinstance(s, dict):
            s["pool"] = None
            cleared.append("m3_main")
    except Exception:                                                          # noqa: BLE001
        pass
    pkl = os.path.join(_data_dir(), ".jp_cards.pkl")
    removed = False
    try:
        if os.path.isfile(pkl):
            os.remove(pkl)
            removed = True
    except Exception:                                                          # noqa: BLE001
        pass
    return {"ok": True, "cleared": cleared, "pkl_removed": removed}
