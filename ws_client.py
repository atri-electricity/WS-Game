# -*- coding: utf-8 -*-
"""Weiss Schwarz desktop client (tkinter, zero-dependency).
Run: python ws_client.py
"""
from __future__ import annotations
import hashlib
import json
import os
import sys
import random
import threading
import time
import queue
import asyncio
import re
import tkinter as tk
from tkinter import messagebox
from typing import Dict, List, Optional

# ---- 模块身份统一（PyInstaller 主脚本关键）----
# ws_client.py 作为主脚本时以 __main__ 运行；tkui 等模块 `import ws_client`
# 会得到**独立副本**（模块级全局如 _client_img_index 不共享——下载后卡图
# 索引重建拿不到对象 → 卡图不显示）。这里把 __main__（当它确实是
# ws_client.py 时）注册为 ws_client 模块，使两者共享同一全局。
if (__name__ != "ws_client"
        and sys.modules.get("__main__") is not None
        and str(getattr(sys.modules["__main__"], "__file__", "") or "")
        .replace("\\", "/").endswith("ws_client.py")):
    sys.modules["ws_client"] = sys.modules["__main__"]

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ws import app_path, load_data_paths
from ws import pool as _pool   # [M1] 无头卡池层（手机端与桌面端共用同一份实现）
from ws.parser import MacroLibrary, parse_card_data, parse_deck_file
from ws.game import Game, PlayerState
from ws.battle import play_turn
from ws.ai import AIController
from ws.cardimg import CardImageIndex
from ws.tkui import TkApp, TkHumanController, SZ, UI_SCALE, compute_ui_scale
from ws import wsproto as P
from ws_human_client import (CardChoicePopup, YesNoPopup, OptionPopup,
                             TraitPopup, ReorderPopup, PositionPopup,
                             NumberPopup, ShowFlippedPopup, MulliganPopup,
                             ClockPopup, ClimaxPopup, AttackPopup,
                             PlayPosPopup, ActPopup, MovePopup)

# ---- 外部数据路径：仅来自 data_paths.json（en_cards=本地数据目录 / macro_lib /
# csm_deck）。不区分 CN/EN——本地数据统一为一个目录（不再有独立的 CN 路径；
# 旧配置的 cn_cards 兼容读取）。不内置默认路径——新机器上数据只能来自：
# ①「数据目录…」配置的路径；② 一键导入（导入成功后自动把目录保存到
# en_cards）；③ 官网抓取 jp_data。DefaultDecks 与 Cards 同级，由目录推导。
_DATA_PATHS = load_data_paths()
CARDS_ROOT = _DATA_PATHS.get("en_cards") or _DATA_PATHS.get("cn_cards") or ""
if CARDS_ROOT:
    CARDS_ROOT = os.path.normpath(CARDS_ROOT)
GAME_ROOT = (os.path.dirname(CARDS_ROOT)
             if CARDS_ROOT and os.path.basename(CARDS_ROOT).lower() == "cards"
             else "")
DECK_DIR = os.path.join(GAME_ROOT, "DefaultDecks") if GAME_ROOT else ""
MACRO_LIB = _DATA_PATHS.get("macro_lib") or ""
CSM_DECK = _DATA_PATHS.get("csm_deck") or ""
# 本地数据统一：CN 覆盖（系列名/中文名索引）读同一目录，无独立 CN 路径
CN_CARDS_ROOT = CARDS_ROOT
# 一键导入的持久化目录：导入的 CardData.txt/SingleSetData.txt 复制于此，重启自动加载
IMPORTED_DIR = app_path("ws_data")
CUSTOM_DECK_DIR = app_path("decks")

_cards: Dict = {}
_cards_en: Dict = {}              # EN/CN 数据源（快照）
_cards_jp: Dict = {}              # 官网 jp 数据源（load_jp_cards）
_jp_parse_status: Dict[str, str] = {}  # cid -> 'full'/'partial'/'none'/'failed'（官网解析状态，仅 jp 源卡）
_jp_parse_breaks: Dict[str, list] = {}  # cid -> 断点诊断行列表（partial/failed 卡；解析失败定位维护用）
_series_source: Dict[str, str] = {}  # '{前缀}|{kind}' -> 'jp' | 'en'（数据源选择）
_cards_version = 0                # 卡池内容版本号：rebuild 后 +1，供 UI 缓存失效
_SOURCE_STATE_PATH = app_path("jp_data", "series_source.json")
# 界面缩放档位持久化（开始页可切换，下次启动沿用）
_UI_SCALE_PATH = app_path("ui_scale.json")
# 界面缩放档位：自动=按屏幕自适应（默认）；1.0× 为最大（放大由自适应/大屏
# 档位承担），其余为缩小倍数（适应 1080p 等小屏）
_UI_SCALE_OPTIONS = ["自动", "0.5×", "0.6×", "0.65×", "0.7×", "0.8×", "0.9×", "1.0×"]
_UI_SCALE_FACTORS = {"自动": 1.0, "0.5×": 0.5, "0.6×": 0.6, "0.65×": 0.65,
                     "0.7×": 0.7, "0.8×": 0.8, "0.9×": 0.9, "1.0×": 1.0}


def _load_ui_scale_option() -> str:
    try:
        with open(_UI_SCALE_PATH, encoding="utf-8") as f:
            v = json.load(f).get("option", "自动")
        return v if v in _UI_SCALE_OPTIONS else "自动"
    except Exception:
        return "自动"


def _save_ui_scale_option(option: str):
    try:
        with open(_UI_SCALE_PATH, "w", encoding="utf-8") as f:
            json.dump({"option": option}, f, ensure_ascii=False)
    except Exception:
        pass
_decks: Dict[str, List[str]] = {}
_series_cn: Dict[str, str] = {}          # series key (e.g. 'CSM') -> CN series name
_series_en: Dict[str, str] = {}          # series key -> EN series name (folder name)
_setnames_cn: Dict[str, str] = {}        # prefix (e.g. 'CSM/S96') -> CN set name
_cn_loaded = False
_client_img_index = None                 # running CardImageIndex (for imports)
# hard-coded fallbacks for edge series missing from both CN and EN metadata
_EDGE_SERIES = {
    ": SMP": ("Summer Pockets", "Summer Pockets"),
    "ETW": ("ティアーズ・トゥ・ティアラ", "Tears to Tiara"),
    "KK": ("Kaginado", "Kaginado"),
    "NTA": ("魔法少女奈叶", "Magical Girl Lyrical Nanoha"),
}


def _en_cache_signature() -> str:
    """CyberWS/EN 源 + 解析器/宏库的变更指纹：任一 CardData/SingleSetData
    文件内容变化、ws/parser.py 或宏库变化都会使缓存失效重解析。"""
    import hashlib as _hs
    try:
        import ws.parser as _par
        parser_mt = str(os.path.getmtime(_par.__file__))
    except Exception:
        parser_mt = "?"
    h = _hs.sha1()
    h.update(parser_mt.encode())
    # [NIK-75c] 解析器模板/宏库同样决定产物：任一改动都应让 EN/CN 池缓存失效。
    #   否则「改了模板但实机产物不变」（CSM/S96-011 的尾段修复即被此掩盖）。
    for _mod_name in ("ws.jp_effect", "ws.jp_cluster", "ws.ttg", "ws.tdg"):
        try:
            _m = __import__(_mod_name, fromlist=["x"])
            h.update(str(os.path.getmtime(_m.__file__)).encode())
        except Exception:
            h.update(b"0")
    try:
        h.update(str(os.path.getmtime(MACRO_LIB)).encode()
                 if os.path.isfile(MACRO_LIB) else b"0")
    except Exception:
        pass
    for root in (CARDS_ROOT, IMPORTED_DIR):
        if not root or not os.path.isdir(root):
            continue
        for dp, _d, names in os.walk(root):
            for n in names:
                if n.lower() not in ("carddata.txt", "singlesetdata.txt"):
                    continue
                p = os.path.join(dp, n)
                try:
                    st = os.stat(p)
                    h.update(os.path.relpath(p, root).encode())
                    h.update(str(st.st_size).encode())
                    h.update(str(st.st_mtime_ns).encode())
                except Exception:
                    pass
    return h.hexdigest()


def _en_files_collect() -> list:
    """收集本地（CARDS_ROOT + IMPORTED_DIR）全部 CardData.txt。
    返回 [(abs_path, rel_key)]；rel_key 含数据根路径（防不同源目录同名文件碰撞）。"""
    out = []
    for root in (CARDS_ROOT, IMPORTED_DIR):
        if not root or not os.path.isdir(root):
            continue
        for dirpath, _d, names in os.walk(root):
            for n in names:
                if n.lower() != "carddata.txt":
                    continue
                p = os.path.join(dirpath, n)
                try:
                    rel = os.path.relpath(dirpath, root).replace(os.sep, "/")
                except Exception:
                    rel = dirpath
                out.append((p, root + "|" + rel))
    return out


_EN_SHARD_SIZE = 32          # 单分片缓存含的 CardData.txt 数（平衡增量粒度与小文件 IO 开销）
# [M1-bugfix] EN/CN 整池快照的**缓存格式版本**：v1 之前的分片判据不含解析器指纹，
#   于是「解析器改了 → 快照重建（读旧分片）→ 新签名配旧产物」会把错误固化。
#   提升版本即让旧快照失效、强制走（已按签名判据修好的）分片路径重建一次。
_EN_CACHE_V = 2


def _en_shard_path(shard_i: int) -> str:
    """分片缓存路径：ws_data/.en_parts/shard_NNN.pkl；目录不可建返回 ""。"""
    d = os.path.join(IMPORTED_DIR, ".en_parts")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        return ""
    return os.path.join(d, f"shard_{shard_i:03d}.pkl")


def _en_shards_load(files: list, lib, progress=None, sig: str = "") -> dict:
    """分片增量解析：CardData.txt 按稳定顺序每 {_EN_SHARD_SIZE} 个一分片，
    各片解析结果缓存于 ws_data/.en_parts/shard_NNN.pkl + _index.json。
    整池快照失效时只重建内容变化的片（每片 ~32 文件 ≈0.5s），不重解析全量；
    分片粒度兼顾增量粒度与 Windows 小文件 IO/杀软开销。

    [M1-bugfix] `sig`＝整池签名（`_en_cache_signature()`，含 parser/模板/宏库 mtime）。
    原先分片判据**只看源文件 size:mtime_ns** ⇒ 改了模板/解析器但源文件没动时分片全被判
    「有效」，重建出来的「新」卡池仍是旧产物（`*OptionalBurn(1)` 这类英文原始 token
    会一直留着，而引擎无实现 ⇒ 效果静默失效）。现在签名作为索引全局键 `_sig` 参与判据。
    """
    import pickle as _pk
    if not IMPORTED_DIR or not os.path.isdir(IMPORTED_DIR):
        raise OSError("导入数据目录不可用")   # 外层回退全量解析
    parts_dir = os.path.join(IMPORTED_DIR, ".en_parts")
    try:
        os.makedirs(parts_dir, exist_ok=True)
    except Exception:
        raise OSError("parts 目录不可建")      # 外层回退全量解析
    idx_path = os.path.join(parts_dir, "_index.json")
    index = {}
    try:
        with open(idx_path, encoding="utf-8") as fh:
            index = json.load(fh)
        if not isinstance(index, dict):
            index = {}
    except Exception:
        index = {}
    # [M1-bugfix] 解析器/模板/宏库签名：与整池快照同源，变了就整批分片重建
    cur_sig = sig or _en_cache_signature()
    sig_ok = (index.get("_sig") == cur_sig)
    # 稳定排序后分片（遍历顺序无关）
    items = []
    for p, rel_key in files:
        try:
            st = os.stat(p)
        except Exception:
            continue
        items.append((p, rel_key, f"{st.st_size}:{st.st_mtime_ns}"))
    items.sort(key=lambda t: t[1])
    cards: dict = {}
    any_change = False
    _shard_total = max(1, (len(items) + _EN_SHARD_SIZE - 1) // _EN_SHARD_SIZE)
    for si in range(0, len(items), _EN_SHARD_SIZE):
        if progress is not None:
            try:
                _sn = si // _EN_SHARD_SIZE + 1
                progress(_sn / _shard_total, "分片 %d/%d" % (_sn, _shard_total))
            except Exception:
                pass
        shard = items[si:si + _EN_SHARD_SIZE]
        need = (not sig_ok) or any(index.get(f"{si}:{rk}") != key
                                   for _p, rk, key in shard)
        sp = _en_shard_path(si)
        if not sp:
            raise OSError("parts 不可写")
        if not need and os.path.isfile(sp):
            try:
                with open(sp, "rb") as fh:
                    part = _pk.load(fh)
                if isinstance(part, dict):
                    cards.update(part)
                    continue
            except Exception:
                pass
        # 片内容变化/缺失 → 只重建本片
        any_change = True
        shard_cards: dict = {}
        for p, rk, key in shard:
            try:
                parsed = parse_card_data(p, lib)
            except Exception:
                parsed = {}
            shard_cards.update(parsed)
            index[f"{si}:{rk}"] = key
        cards.update(shard_cards)
        try:
            with open(sp, "wb") as fh:
                _pk.dump(shard_cards, fh, protocol=4)
        except Exception:
            pass
    if any_change:
        index["_sig"] = cur_sig
        try:
            with open(idx_path, "w", encoding="utf-8") as fh:
                json.dump(index, fh, ensure_ascii=False)
        except Exception:
            pass
    if progress is not None:
        try:
            progress(1.0, "分片 %d/%d" % (_shard_total, _shard_total))
        except Exception:
            pass
    return cards


def _load_en_cards_cached(progress=None) -> dict:
    """解析本地（CyberWS/ws_data）全量卡，带两级 pickle 缓存：
    · .en_pool.pkl 整池快照：源未变时秒读（启动提速主要收益）；
    · .en_parts/ 单文件增量：快照失效时只重解析变化的 CardData.txt，
      不再每次全量文本解析（冷启动/缓存丢失路径提速）。
    源文件或解析器/宏库变化时签名不匹配自动重解析。失败回退解析不阻塞。"""
    import pickle as _pk
    cache_path = ""
    try:
        _cd = app_path("ws_data")
        os.makedirs(_cd, exist_ok=True)
        cache_path = os.path.join(_cd, ".en_pool.pkl")
    except Exception:
        pass
    sig = _en_cache_signature()
    if cache_path and os.path.isfile(cache_path):
        try:
            with open(cache_path, "rb") as fh:
                blob = _pk.load(fh)
            if isinstance(blob, dict) and blob.get("sig") == sig \
                    and blob.get("v") == _EN_CACHE_V \
                    and isinstance(blob.get("cards"), dict) and blob["cards"]:
                print(f"[卡池] 读取解析缓存 {len(blob['cards'])} 张"
                      "（源未变，跳过文本解析）", flush=True)
                return blob["cards"]
        except Exception:
            pass
    lib = MacroLibrary()
    if os.path.isfile(MACRO_LIB):
        lib.load_file(MACRO_LIB)
    files = _en_files_collect()
    cards: dict = {}
    try:
        cards = _en_shards_load(files, lib, progress=progress, sig=sig)  # 分片增量：只重建变化的分片
    except Exception:
        cards = {}
        _n_files = max(1, len(files))
        for _fi, (p, _rk) in enumerate(files, 1):  # 增量不可用 → 原全量解析兜底
            try:
                cards.update(parse_card_data(p, lib))
            except Exception:
                pass
            if progress is not None:
                try:
                    progress(_fi / _n_files, "文件 %d/%d" % (_fi, _n_files))
                except Exception:
                    pass
    if cache_path and cards:
        try:
            with open(cache_path, "wb") as fh:
                _pk.dump({"v": _EN_CACHE_V, "sig": sig, "cards": cards}, fh, protocol=4)
            print(f"[卡池] 解析缓存已写入 {len(cards)} 张（下次启动直接读取）", flush=True)
        except Exception:
            pass
    return cards


# ---- 启动关键路径让路门控（2026-09-11）----
# 背景：load_data() 末尾启动的后台「jp 解析状态」计算（缓存失效时全量 parse_jp_card
# 15086 张 ≈ 25-32s）是正则密集的纯 Python 计算，长时间持有 GIL。实测它把主线程的
# 卡图索引阶段（正常 0.78s）拖到 32s（慢 40 倍）——表现为启动进度条长时间卡住。
# 方案：启动关键路径（卡池加载 + 卡图索引）期间后台线程主动 sleep 让出 GIL；关键路径
# 结束后（main 的 _load_worker finally）放行。带最长时限兜底：即使忘记释放（异常或
# 非 GUI 入口）也不会让后台永久等待。
_startup_gate = threading.Event()
_startup_gate_deadline = 0.0
_STARTUP_GATE_MAX_HOLD = 90.0


def hold_startup_gate() -> None:
    """标记「启动关键路径进行中」：后台解析状态计算让路（最长 _STARTUP_GATE_MAX_HOLD 秒）。"""
    global _startup_gate_deadline
    _startup_gate_deadline = time.monotonic() + _STARTUP_GATE_MAX_HOLD
    _startup_gate.set()


def release_startup_gate() -> None:
    """标记「启动关键路径结束」：后台解析状态计算可继续。"""
    _startup_gate.clear()


def startup_gate_active() -> bool:
    """后台线程此刻是否应让路（门被置位且未超过时限）。"""
    return _startup_gate.is_set() and time.monotonic() < _startup_gate_deadline


def load_data(progress=None):
    """加载全部卡池数据。progress: 可选回调 (阶段说明, 进度 0.0-1.0, 附注)
    —— 供启动进度窗显示（2026-09-10）。"""
    global _cards, _cards_en, _cards_jp, _decks, _series_cn, _series_en, _setnames_cn, _cn_loaded

    # 启动关键路径开始：让后台 jp 解析状态计算让路（避免 GIL 竞争拖慢加载与卡图索引）
    hold_startup_gate()

    def _p(frac, stage, note=""):
        if progress is None:
            return
        try:
            progress(stage, frac, note)
        except Exception:
            pass

    # 早退条件：卡池已建且 CN 覆盖已加载，且 jp 数据已加载过
    # （若 _cards_jp 为空说明 jp 加载失败/未执行，需重新加载，否则数据源
    #   按钮会全部显示"本地EN/CN"且不可切换——表现为"每次启动要重新抓取"）
    if _cards and _cn_loaded and _cards_jp:
        _p(0.82, "卡池已就绪", "%d 张" % len(_cards))
        _apply_pr_info_quiet()   # [NIK-79c] 早退路径同样要挂 PR 信息
        return
    if not _cards:
        # 带缓存的本地全量解析（CyberWS + ws_data），二次启动跳过文本解析
        _p(0.02, "正在加载卡池（本地 EN/CN）…", "首次启动需解析文本，请稍候")
        def _en_prog(frac, note):
            _p(0.02 + 0.18 * max(0.0, min(1.0, frac)),
               "正在加载卡池（本地 EN/CN）…", note)

        cards = _load_en_cards_cached(progress=_en_prog)
        _cards = cards
        _decks = collect_decks(cards)
    _p(0.20, "正在加载卡池（本地 EN/CN）…", "%d 张" % len(_cards))
    # always (re)apply the CN overlay: even if _cards was already populated by
    # an earlier call, the series/set name maps must be filled
    _load_cn_meta_cached()      # CN overlay + 导入名称元数据（pickle 缓存命中免目录扫描）
    _p(0.28, "正在加载中文元数据…", "%d 个系列" % len(_series_cn or {}))
    _cards_en = dict(_cards)   # EN/CN 数据源快照（CN overlay 后）
    # 官网 jp 数据源：单独保留，按系列可切换（默认 jp 优先覆盖）
    try:
        from ws.jp_import import load_jp_cards

        def _jp_prog(cur, total):
            _p(0.30 + 0.42 * (cur / max(1, total)), "正在加载日文卡池…",
               "%d/%d 系列文件" % (cur, total))

        _p(0.30, "正在加载日文卡池…", "读取 json 系列文件")
        _cards_jp = load_jp_cards(progress=_jp_prog)
    except Exception:
        _cards_jp = {}
    _p(0.73, "正在恢复数据源设置…", "")
    _load_series_source()      # 恢复上次的数据源切换选择
    compute_jp_parse_status()  # 后台预计算 jp 卡解析状态（不阻塞启动；结果供卡牌库信息栏）
    _p(0.78, "正在整理卡池…", "jp %d 张" % len(_cards_jp or {}))
    rebuild_cards()
    _p(0.82, "卡池就绪", "%d 张（jp %d）" % (len(_cards), len(_cards_jp or {})))


def _jp_parse_status_cache_path():
    try:
        return os.path.join(app_path("jp_data"), "parse_status_cache.json")
    except Exception:
        return ""


def _collect_breaks(cid: str, text: str, ab, unknown: list, breaks: dict) -> None:
    """对 partial/failed 卡收集断点诊断行（每未知段 2-4 条）存入 breaks。"""
    try:
        from ws.jp_effect import diagnose_unknown_segment
    except Exception:
        return
    rows: List[str] = []
    for seg in unknown:
        rows.append("段: %s…" % seg.strip()[:36])
        try:
            for d in diagnose_unknown_segment(seg):
                rows.append("  " + d)
        except Exception as _e:
            rows.append("  诊断异常: %r" % (_e,))
    if rows:
        breaks[cid] = rows


def _jp_parse_status_signature():
    """jp json 文件 (名称, mtime) 摘要——下载新系列/重新入库后签名变化，
    缓存自动失效重建（避免每次启动全量解析 6800+ 张卡）。"""
    try:
        jp_dir = app_path("jp_data")
        files = sorted(f for f in os.listdir(jp_dir)
                       if f.endswith(".json") and f[:-5].isdigit())
        return "|".join("%s:%d" % (f, os.path.getmtime(os.path.join(jp_dir, f)))
                        for f in files)
    except Exception:
        return ""
# [JP347] 后台解析状态线程的**限速**（占空比）：每解析 `_JP_PARSE_BURST` 张睡
# `_JP_PARSE_YIELD` 秒。
#   实测（`_diag_consume.py`，6000 张当竞争源、故意关掉 `ui_busy` 协作 ⇒ **最坏情况**，
#   即「界面还没来得及置位 ui_busy」时；热基线构窗 0.38s）：
#     200 张/1ms（原实现）5.87s (15.6×) ｜ 25 张/1ms 5.91s (15.7×)
#     10 张/5ms  1.11s (2.9×) ｜ **10 张/20ms 0.54s (1.4×)** ｜ 25 张/50ms 0.52s (1.4×)
#   ⇒ 关键是 sleep 的**绝对时长**，不是分片大小；1ms 的 sleep 只是让出后立刻抢回 GIL。
#   代价：后台全量扫描从 47s 变成 ~2.8×（纯后台；且 [JP347] 的按卡缓存命中时根本不扫）。
#   界面关键期另有 `gdi_image.ui_busy()` 协作（**完全**让路，实测 1.06×），两者叠加。
_JP_PARSE_BURST = 10
_JP_PARSE_YIELD = 0.02



def _jp_parse_status_parser_token() -> str:
    """[JP347] 解析器指纹（`ws/jp_effect.py` + `ws/jp_cluster.py` 的 mtime:size）。

    解析状态是「跑解析器得到的结果」⇒ 解析器一改，旧状态可能就不对了。按卡缓存
    以「文本 + completeness」为键，那两样都在 json 里；解析器本身的变化不在键里，
    故头部再存这份指纹：不一致 ⇒ 整份按卡缓存作废（重算）。取不到文件时返回 ""，
    等价于永不命中（安全侧：多算一次，不会用错状态）。
    """
    try:
        base = os.path.dirname(os.path.abspath(__file__))
        tok = []
        for rel in ("ws/jp_effect.py", "ws/jp_cluster.py"):
            st = os.stat(os.path.join(base, rel))
            tok.append("%d:%d" % (int(st.st_mtime), int(st.st_size)))
        return "|".join(tok)
    except Exception:
        return ""


def compute_jp_parse_status(bg: bool = True):
    """预计算所有官网 jp 卡的解析状态（后台线程执行，不阻塞启动）：
    'full' 全部段解析成功 / 'partial' 存在未知段 / 'none' 无效果文本
    （CX 等，不显示标记）/ 'failed' 解析异常。存储的 abilities 不含
    unknown 信息，故需对 text 重新 parse_jp_card 判定。
    结果落盘缓存（parse_status_cache.json）——[JP347] 起为**按卡**粒度
    `{v:3, parser:解析器指纹, status:{cid:[文本哈希,状态]}, breaks:{...}}`：只有
    「文本+completeness」变了的卡才重解析，解析器（`ws/jp_effect.py`/`ws/jp_cluster.py`）
    一改才整份作废。全量解析实测 ~47s（20778 张），全命中 ~1.4s。"""
    def _run():
        try:
            from ws.jp_effect import parse_jp_card, diagnose_unknown_segment
        except Exception:
            return
        global _jp_parse_status
        # [JP347] 缓存改**按卡**粒度：status={cid:[文本+completeness 短哈希, 状态]}。
        #   键名刻意**不叫** `cards`：`jp_data/*.json` 会被 ~15 个工具/探针 glob 后当
        #   「卡 dict 列表」读（`data.get("cards", [])`），而这里是个 dict ⇒ 会炸
        #   （[JP347b]，见 `_diag_jpdata_json_shapes.py`）。
        #   原实现用「所有 jp json 的 (名, mtime) 摘要」当**整体**签名 ⇒ 只要有一个
        #   json 被回写（`_fix_stale_json.py` 一次改了 45 个），下次启动就要把全部
        #   20778 张重解析（后台 ~20s，期间主线程被 GIL 拖住 —— 用户报告的
        #   「启动重载时点卡组编辑卡几秒」就是这个窗口）。按卡签名后只有真正变化的
        #   卡会重算；头部 `parser` 指纹保证「解析器改了」时整份作废。
        _cache_cards: Dict[str, list] = {}
        _cache_breaks: Dict[str, list] = {}
        try:
            _cp0 = _jp_parse_status_cache_path()
            if _cp0 and os.path.isfile(_cp0):
                with open(_cp0, encoding="utf-8") as _f0:
                    _c0 = json.load(_f0)
                if (_c0.get("v") == 3
                        and _c0.get("parser") == _jp_parse_status_parser_token()
                        and isinstance(_c0.get("status"), dict)):
                    _cache_cards = _c0["status"]
                    _cache_breaks = _c0.get("breaks") or {}
        except Exception:
            _cache_cards, _cache_breaks = {}, {}
        status: Dict[str, str] = {}
        breaks: Dict[str, list] = {}   # cid → 断点诊断行（仅 partial/failed）
        _hashes: Dict[str, str] = {}
        _reused = 0
        _n_done = 0
        try:
            from ws.gdi_image import ui_busy as _ui_busy     # [JP347] 与卡图线程同一开关
        except Exception:
            _ui_busy = None
        for cid, c in _cards_jp.items():
            # 启动关键路径期间让路：parse_jp_card 是正则密集计算，长时间持有 GIL，
            # 与主线程的卡池加载/卡图索引并发时曾把索引阶段从 0.8s 拖到 32s。
            while startup_gate_active():
                time.sleep(0.05)
            text = (getattr(c, "text", None) or "").strip()
            # 解析完备性：completeness 非空 = 样式级占位/未解析动作的「部分实现」
            comp = (getattr(c, "completeness", None) or "").strip()
            _h = hashlib.sha1((text + "\x00" + comp).encode("utf-8")).hexdigest()[:12]
            _hashes[cid] = _h
            _hit = _cache_cards.get(cid)
            if isinstance(_hit, list) and len(_hit) == 2 and _hit[0] == _h:
                status[cid] = _hit[1]
                _bh = _cache_breaks.get(cid)
                if isinstance(_bh, list) and len(_bh) == 2 and _bh[0] == _h \
                        and isinstance(_bh[1], list):
                    breaks[cid] = _bh[1]
                _reused += 1
                _n_done += 1
                if _n_done % 25 == 0:
                    time.sleep(0.001)
                if _ui_busy is not None:
                    while _ui_busy():        # 界面关键渲染期（卡组编辑构造等）
                        time.sleep(0.02)
                continue
            if not text:
                status[cid] = "none"
                continue
            try:
                _ab, _bk, unknown = parse_jp_card(text)
            except Exception:
                status[cid] = "failed"
                try:
                    breaks[cid] = diagnose_unknown_segment(text) or ["解析抛异常"]
                except Exception:
                    breaks[cid] = ["解析抛异常"]
                continue
            if comp:
                # 不完全解析不算已解析（信息栏 ◐部分解析）
                status[cid] = "partial"
                if unknown:
                    _collect_breaks(cid, text, _ab, unknown, breaks)
                else:
                    # 样式级占位（completeness 非空但无 unknown 段）
                    breaks[cid] = ["样式级占位: %s" % comp[:80]]
            elif unknown:
                # 与解析信息栏（_jp_parse_stats）判定一致：有 unknown 且一个
                # 能力都没解析出 → failed（✗不可用）；至少解析出部分 → partial
                status[cid] = "partial" if _ab else "failed"
                _collect_breaks(cid, text, _ab, unknown, breaks)
            else:
                status[cid] = "full" if _ab else "none"
            # [JP347] 分片让出。原实现每 **200** 张才 `sleep(1ms)`（单次连续持 GIL ~1s），
            #   实测主线程真实构造 `DeckEditor` 从 2.3s 拖到 **17.9s**。只把 200 改成 25
            #   **没用**（实测仍 37.9s / 热基线 0.34s）：1ms 的 sleep 只是让出后立刻抢回 GIL，
            #   解析线程仍占 ~99% 的 GIL 时间片 —— 关键是**占空比**，不是分片大小。
            #   故这里按「解析 N 张 ‖ 睡 M 秒」限速（N/M 见模块常量，可运行时调）。
            _n_done += 1
            if _n_done % _JP_PARSE_BURST == 0:
                time.sleep(_JP_PARSE_YIELD)
            if _ui_busy is not None:
                while _ui_busy():            # 界面关键渲染期**完全**让路（最有效的一条）
                    time.sleep(0.02)
        _jp_parse_status = status
        _jp_parse_breaks = breaks
        # 落盘缓存（下次启动快速加载；按卡粒度，见上方说明）
        try:
            cp = _jp_parse_status_cache_path()
            if cp:
                with open(cp, "w", encoding="utf-8") as f:
                    json.dump({"v": 3,
                               "parser": _jp_parse_status_parser_token(),
                               "status": {_cid: [_hashes.get(_cid, ""), _st]
                                         for _cid, _st in status.items()},
                               "breaks": {_cid: [_hashes.get(_cid, ""), _bl]
                                          for _cid, _bl in breaks.items()}},
                              f, ensure_ascii=False)
        except Exception:
            pass

    if bg:
        import threading
        threading.Thread(target=_run, daemon=True).start()
    else:
        _run()


def jp_parse_status_of(cid: str) -> Optional[str]:
    """某卡的官网解析状态：'full'/'partial'/'none'/'failed'；非 jp 卡返回
    None。后台线程未算完时（如首帧）对该卡同步补算一次并缓存。"""
    st = _jp_parse_status.get(cid)
    if st is not None:
        return st
    if cid not in _cards_jp:
        return None
    try:
        from ws.jp_effect import parse_jp_card
        c = _cards_jp[cid]
        text = (getattr(c, "text", None) or "").strip()
        unknown = []
        if not text:
            st = "none"
        else:
            # 解析完备性：completeness 非空 = 样式级占位/未解析动作的
            # 「部分实现」——不算已解析（显示 ◐部分解析而非 ✓已解析）
            comp = (getattr(c, "completeness", None) or "").strip()
            if comp:
                st = "partial"
            else:
                _ab, _bk, unknown = parse_jp_card(text)
                if unknown:
                    # 与解析信息栏判定一致（见 compute_jp_parse_status）
                    st = "partial" if _ab else "failed"
                else:
                    st = "full" if _ab else "none"
    except Exception:
        st = "failed"
    _jp_parse_status[cid] = st
    if st in ("partial", "failed") and cid not in _jp_parse_breaks:
        try:
            if not unknown:
                unknown = [text]
            _collect_breaks(cid, text, None, unknown, _jp_parse_breaks)
        except Exception:
            pass
    return st


def jp_parse_breaks_of(cid: str) -> List[str]:
    """某卡的解析失败断点诊断行（partial/failed 卡）；无记录返回 []。"""
    if cid not in _jp_parse_breaks and cid in _cards_jp:
        # 兜底：单卡同步诊断（缓存未建或命中失败）
        try:
            jp_parse_status_of(cid)
        except Exception:
            pass
    return list(_jp_parse_breaks.get(cid) or [])


def _src_key(prefix: str, kind: str = "main") -> str:
    """[M1] 数据源选择键：'{前缀}|{kind}'（实现统一在 `ws/pool.py`）。"""
    return _pool.src_key(prefix, kind)


def _card_kind(cid: str) -> str:
    """[M1] 按卡号判断种类：-T 编号 → 预组 'td'（实现统一在 `ws/pool.py`）。"""
    return _pool.card_kind(cid)


def _en_has_kinds() -> set:
    """[M1] 本地 EN/CN 数据中实际存在的 (前缀, kind) 集合（实现统一在 `ws/pool.py`）。"""
    return _pool.en_has_kinds(_cards_en)


def rebuild_cards():
    """按 _series_source 数据源选择重建 _cards：
    先铺 EN/CN 全量，再按系列覆盖官网 jp 卡（默认 'jp' 优先）。
    数据源按 (前缀, kind) 粒度：预组卡（-T 编号）与主系列卡可分别切换。
    防消失回退：记录为 en 但本地 EN/CN 无该 (前缀, kind) 任何卡时回退 jp
    （否则整个卡盒从卡池与下拉凭空消失）。"""
    global _cards, _decks, _cards_version
    _cards.clear()
    _cards.update(_cards_en)
    en_kinds = _en_has_kinds()
    for cid, c in _cards_jp.items():
        prefix = cid.split("-", 1)[0].upper() if "-" in cid else ""
        kind = _card_kind(cid)
        use_jp = _series_source.get(_src_key(prefix, kind), "jp") == "jp"
        if not use_jp and (prefix, kind) not in en_kinds:
            use_jp = True   # en 源无本地卡 → 回退 jp（防卡盒凭空消失）
        if use_jp:
            _cards[cid] = c
    try:
        _decks = collect_decks(_cards)
    except Exception:
        pass
    _cards_version += 1
    _apply_pr_info_quiet(force=True)   # [NIK-79d] 池已重建 ⇒ 重新附着 PR 属性


def set_series_source(prefix: str, source: str, kind: str = "main"):
    """切换某系列前缀+种类（如 'CSM/S96' main）的数据源：'jp' 官网数据
    或 'en' EN/CN 数据。kind='td' 预组 / 'main' 主系列。"""
    global _series_source
    _series_source[_src_key(prefix, kind)] = source
    _save_series_source()
    rebuild_cards()


def _load_series_source():
    """重启后恢复上次的数据源切换选择（jp_data/series_source.json）。"""
    global _series_source
    _series_source = {}
    try:
        if os.path.isfile(_SOURCE_STATE_PATH):
            with open(_SOURCE_STATE_PATH, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                for k, v in data.items():
                    if v not in ("jp", "en"):
                        continue
                    k = str(k).upper()
                    # 兼容旧格式：只有前缀（如 'OSK/S133'）→ 归入 main
                    if "|" in k:
                        prefix, kind = k.split("|", 1)
                        k = f"{prefix}|{kind.lower()}"
                    else:
                        k = k + "|main"
                    _series_source[k] = v
    except Exception:
        _series_source = {}


def _save_series_source():
    try:
        os.makedirs(os.path.dirname(_SOURCE_STATE_PATH), exist_ok=True)
        with open(_SOURCE_STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(_series_source, f, ensure_ascii=False, indent=0)
    except Exception:
        pass


def series_source_of(prefix: str, kind: str = "main") -> str:
    """某前缀+种类当前生效的数据源（'jp'/'en'）；未显式选择时若 jp 有
    对应数据则 jp。kind='td' 预组 / 'main' 主系列。
    回退：记录为 en 但本地 EN/CN 无该粒度任何卡时返回 jp（与 rebuild_cards
    的防消失回退一致，保证按钮显示与实际卡池一致）。"""
    k = _src_key(prefix, kind)
    if k in _series_source:
        if _series_source[k] == "en":
            if any(cid.split("-", 1)[0].upper() == prefix.upper()
                   and _card_kind(cid) == kind for cid in _cards_en):
                return "en"
            return "jp"
        return _series_source[k]
    has_jp = any(cid.split("-", 1)[0].upper() == prefix.upper()
                 and _card_kind(cid) == kind for cid in _cards_jp)
    return "jp" if has_jp else "en"


def _load_cn_overlay():
    """Load Chinese (CyberWS-CN) card data: names/texts for cards that exist in
    English, PLUS whole cards/series that only exist in the CN directory, and
    series/set display names from SingleSetData.txt."""
    global _cards, _series_cn, _series_en, _setnames_cn, _cn_loaded
    if _cn_loaded or not os.path.isdir(CN_CARDS_ROOT):
        return
    _cn_loaded = True
    # 注：CyberWS-CN 目录的 CardData 全量解析已由 load_data（带缓存）完成——
    # 此处只收集系列/卡盒显示名，不再重复 parse 同一批文件（启动提速）
    # 0) English series names come from the EN folder structure (one level
    #    below 'Cards', e.g. 'Chainsaw Man/S96/CardData.txt' -> 'Chainsaw Man')
    for dirpath, _d, names in os.walk(CARDS_ROOT):
        for n in names:
            if n.lower() != "carddata.txt":
                continue
            rel = os.path.relpath(os.path.dirname(dirpath), CARDS_ROOT)
            parts = rel.split(os.sep)
            if parts:
                en_name = parts[0]
                try:
                    with open(os.path.join(dirpath, n), "r", encoding="utf-8-sig", errors="replace") as f:
                        head = f.read(2048)
                    import re as _re
                    m = _re.search(r"^(?:Character|Event|Climax):\s*([A-Za-z0-9]+)/", head, _re.M)
                    if m:
                        _series_en.setdefault(m.group(1), en_name)
                        _series_en.setdefault(m.group(1).upper(), en_name)
                except Exception:
                    pass
    # 1) SingleSetData.txt: series + set (folder/prefix) display names
    for dirpath, _d, names in os.walk(CN_CARDS_ROOT):
        for n in names:
            if n.lower() != "singlesetdata.txt":
                continue
            try:
                with open(os.path.join(dirpath, n), "r", encoding="utf-8-sig", errors="replace") as f:
                    txt = f.read()
                series_cn = None
                cur_prefix = None
                for ln in txt.splitlines():
                    ln = ln.strip()
                    if ln.startswith("Series:"):
                        series_cn = ln[len("Series:"):].strip()
                    elif ln.startswith("Prefix:"):
                        cur_prefix = ln[len("Prefix:"):].strip()
                        if series_cn and cur_prefix:
                            # normalize: the EN card ids use mixed-case series
                            # keys (e.g. 'Gaw/WS02') while the CN SingleSetData
                            # writes them uppercase ('GAW/WS02') -- match on the
                            # uppercase form in both directions
                            series_key = cur_prefix.split("/")[0].upper()
                            _series_cn.setdefault(series_key, series_cn)
                            _series_cn.setdefault(cur_prefix.split("/")[0], series_cn)
                    elif ln.startswith("SetName:"):
                        sn = ln[len("SetName:"):].strip()
                        if cur_prefix and sn:
                            _setnames_cn.setdefault(cur_prefix, sn)
            except Exception:
                pass
    # CN-only imports may need CN macro bodies; ensure the decks see them
    global _decks
    _decks = collect_decks(_cards)
    print(f"[中文覆盖] {len(_series_cn)} 个系列、{len(_setnames_cn)} 个编号组、卡池 {len(_cards)} 张")
    # [NIK-78] 挂载官方 PR 卡信息（获取途径 / 使用开始）——文件缺失时静默跳过
    _apply_pr_info_quiet()


def series_cn_name(series_key: str) -> str:
    if series_key in _EDGE_SERIES:
        return _EDGE_SERIES[series_key][0]
    return _series_cn.get(series_key, _series_cn.get(series_key.upper(), series_key))


def series_en_name(series_key: str) -> str:
    if series_key in _EDGE_SERIES:
        return _EDGE_SERIES[series_key][1]
    en = _series_en.get(series_key, _series_en.get(series_key.upper(), ""))
    # '.', '..', single dots from odd folder names are not real English names
    if en.strip(".") == "":
        return ""
    return en


def series_display(series_key: str) -> str:
    """'电锯人（Chainsaw Man）' when both names exist, else whichever is set.
    An empty English name is omitted (no dangling '（.）')."""
    cn = series_cn_name(series_key)
    en = series_en_name(series_key)
    if cn and en and cn != en:
        return f"{cn}（{en}）"
    if cn:
        return cn
    if en:
        return en
    return series_key


_pr_info = {}
_pr_loaded = False
_pr_numbers: set = set()   # [NIK-79c] 官方 PR 名单覆盖的卡号（UI 按番号分组用）
_pr_index: dict = {}       # [NIK-79c] {卡号: {"ways": [...], "use_date": "YYYY-MM-DD"}}
_pr_rows = None            # [NIK-79d] pr_cards.json 的 items 内存缓存（force 重挂免读盘）


def _clean_pr_text(s) -> str:
    """[NIK-78c] 清洗官方文本：个别 `dist_way` 带 HTML（如 `<a href="…">…</a>`）
    或实体 ⇒ 去标签、解常见实体、折叠空白（`pr_cards.json` 仍保留官方原文）。"""
    import re as _re
    t = _re.sub(r"<[^>]+>", "", str(s or ""))
    for _a, _b in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"),
                   ("&quot;", '"'), ("&#39;", "'"), ("&nbsp;", " ")):
        t = t.replace(_a, _b)
    return " ".join(t.split())


def load_pr_info(path: Optional[str] = None, force: bool = False) -> dict:
    """[NIK-78] 把官方 PR 卡信息（主な配布方法 / 使用開始日）挂到卡池对象上。

    数据来自 `_fetch_pr_cards.py` 落盘的 `pr_cards.json`
    （官方 `GET https://ws-tcg.com/manage/pr-card/searchJson`）。
    **不改解析快照 json**：只给运行时卡对象加属性——
      · `pr_dist_way`：配布途径（同一卡号多种时用「；」连接）
      · `pr_use_date`：使用开始日（YYYY-MM-DD，取最早非空；可能为空）
      · `pr_sources` ：官方原始条目列表（供需要多行展示的界面用）
    文件缺失 / 解析失败 ⇒ 静默跳过（不阻塞卡池加载）。
    """
    global _pr_info, _pr_loaded, _pr_numbers, _pr_index, _pr_rows
    if _pr_loaded and not force:
        return _pr_info
    fp = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "pr_cards.json")
    if _pr_rows is None:
        if not os.path.isfile(fp):
            return _pr_info
        try:
            # [NIK-78b] 本模块**未导入 io**（用内置 open；原先 io.open 抛 NameError 被
            #   except 吞掉 ⇒ 静默返回空，表现为「没有任何卡命中」）。
            with open(fp, encoding="utf-8") as _f:
                data = json.load(_f)
        except Exception:
            return _pr_info
        _pr_rows = data.get("items") or []
    _pr_loaded = True   # [NIK-78b] 成功读完才置位，失败后可重试
    rows = _pr_rows
    acc = {}
    for r in rows:
        no = str(r.get("card_number") or "").strip()
        if no:
            acc.setdefault(no, []).append(r)
    hit = 0
    multi = 0
    for no, group in acc.items():
        c = _cards.get(no)
        if c is None:
            continue
        ways, dates = [], []
        for r in group:
            w = _clean_pr_text(r.get("dist_way"))
            if w and w not in ways:
                ways.append(w)
            d = str(r.get("use_date") or "").strip()
            if d:
                dates.append(d)
        try:
            c.pr_sources = list(group)
            c.pr_dist_way = "；".join(ways)
            c.pr_use_date = min(dates) if dates else ""
        except Exception:
            continue
        hit += 1
        if len(ways) > 1:
            multi += 1
    _pr_numbers = set(acc)
    _pr_index = {}
    for _no, _group in acc.items():
        _ways, _dates = [], []
        for _r in _group:
            _w = _clean_pr_text(_r.get("dist_way"))
            if _w and _w not in _ways:
                _ways.append(_w)
            _d = str(_r.get("use_date") or "").strip()
            if _d:
                _dates.append(_d)
        _pr_index[_no] = {"ways": _ways, "use_date": min(_dates) if _dates else ""}
    _pr_info = {"total": len(rows), "card_numbers": len(acc), "matched": hit, "multi": multi}
    try:
        print("[PR信息] 官方 %d 条 ｜ 覆盖卡号 %d ｜ 命中卡池 %d 张（其中多途径 %d）"
              % (len(rows), len(acc), hit, multi))
    except Exception:
        pass
    return _pr_info


def _apply_pr_info_quiet(force: bool = False) -> dict:
    """[NIK-79c/79d] 挂载官方 PR 信息（文件缺失/解析失败静默跳过）。

    force=True ⇒ 重挂：`rebuild_cards()` 会 clear+update `_cards`，而 PR 属性
    长在运行时卡对象上，池一重建就必须重新附着（切换数据源也会触发）。"""
    try:
        return load_pr_info(force=force)
    except Exception:
        return _pr_info


def _overlay_cards(parsed: dict) -> tuple:
    """把解析出的卡合并进 _cards：新卡加入，已有卡做 CN 名/文本覆盖
    （保留英文名为 alias，能力体保留 EN 数据）。返回 (added, existed)。"""
    added = 0
    existed = 0
    for cid, card in parsed.items():
        if cid not in _cards:
            _cards[cid] = card
            added += 1
        else:
            existed += 1
            en = _cards[cid]
            if card.name and card.name != en.name:
                if en.name and en.name not in en.aliases:
                    en.aliases.append(en.name)
                en.name = card.name
            if card.text:
                en.text = card.text
    return (added, existed)


def import_card_root(src_root: str) -> tuple:
    """One-click import: scan a Weiss Schwarz data directory (default: the CN
    install) for CardData.txt + SingleSetData.txt + card images, merge them into
    the live pool, AND persist the data files into ws_data/ so they are
    re-loaded automatically on next start.
    Returns (added_cards, added_images, parsed_total, existed_total):
    parsed_total = 本目录提供的唯一卡数，existed_total = 其中已存在于卡池的卡数
    （added = parsed - existed）。"""
    global _cards, _decks, _series_cn, _series_en, _setnames_cn
    if not os.path.isdir(src_root):
        return (0, 0, 0, 0)
    added = 0
    existed = 0
    lib = MacroLibrary()
    if os.path.isfile(MACRO_LIB):
        lib.load_file(MACRO_LIB)
    # 0) 持久化：把 CardData.txt / SingleSetData.txt 复制到 ws_data/（重启自动加载）
    import shutil
    for dirpath, _d, names in os.walk(src_root):
        for want in ("CardData.txt", "SingleSetData.txt"):
            if want not in names:
                continue
            src = os.path.join(dirpath, want)
            rel = os.path.relpath(src, src_root)
            dst = os.path.join(IMPORTED_DIR, rel)
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(src, dst)
            except Exception:
                pass
    # 1) card data (new ids win; existing ids get CN name/text overlay)
    for dirpath, _d, names in os.walk(src_root):
        if "CardData.txt" not in names:
            continue
        try:
            parsed_cards = parse_card_data(os.path.join(dirpath, "CardData.txt"), lib)
        except Exception:
            continue
        a, e = _overlay_cards(parsed_cards)
        added += a
        existed += e
    # 2) SingleSetData series/set names
    for dirpath, _d, names in os.walk(src_root):
        if "SingleSetData.txt" not in names:
            continue
        try:
            txt = open(os.path.join(dirpath, "SingleSetData.txt"),
                       encoding="utf-8-sig", errors="replace").read()
        except Exception:
            continue
        series_cn_name_local = None
        cur_prefix = None
        for ln in txt.splitlines():
            ln = ln.strip()
            if ln.startswith("Series:"):
                series_cn_name_local = ln[len("Series:"):].strip()
            elif ln.startswith("Prefix:"):
                cur_prefix = ln[len("Prefix:"):].strip()
                if series_cn_name_local and cur_prefix:
                    k = cur_prefix.split("/")[0]
                    _series_cn.setdefault(k, series_cn_name_local)
                    _series_cn.setdefault(k.upper(), series_cn_name_local)
            elif ln.startswith("SetName:"):
                sn = ln[len("SetName:"):].strip()
                if cur_prefix and sn:
                    _setnames_cn.setdefault(cur_prefix, sn)
    # 3) 卡图索引：不在此处同步全量扫描（导入 4 万卡图目录会让主线程冻结
    #    数秒）——只把导入目录登记进 roots，由调用方（卡组编辑刷新流程）
    #    在后台线程 _reload_img_index 重建索引。
    idx = _client_img_index
    if idx is not None:
        roots = list(getattr(idx, "_roots", []) or [])
        if src_root not in roots:
            roots.append(src_root)
            idx._roots = roots
    # 同步 EN/CN 数据源快照并重建（保持 jp 覆盖/切换语义）
    global _cards_en
    _cards_en = dict(_cards)
    rebuild_cards()
    # 保存导入路径到 data_paths.json：下次启动自动从该目录加载
    # （不依赖内置默认路径；保留已有配置字段）
    if added or existed:
        try:
            from ws import load_data_paths as _ldp, save_data_paths as _sdp
            _dp2 = _ldp()
            _dp2["en_cards"] = src_root
            _sdp(_dp2)
        except Exception:
            pass
    return (added, 0, added + existed, existed)


def _load_imported_data():
    """加载 ws_data/ 下持久化的导入数据（CardData.txt / SingleSetData.txt），
    与 CN 覆盖同语义：新卡加入，已有卡做中文名/文本覆盖。"""
    global _cards, _decks, _series_cn, _setnames_cn
    if not os.path.isdir(IMPORTED_DIR):
        return
    lib = MacroLibrary()
    if os.path.isfile(MACRO_LIB):
        lib.load_file(MACRO_LIB)
    # SingleSetData.txt 系列/卡盒名
    for dirpath, _d, names in os.walk(IMPORTED_DIR):
        if "SingleSetData.txt" not in names:
            continue
        try:
            txt = open(os.path.join(dirpath, "SingleSetData.txt"),
                       encoding="utf-8-sig", errors="replace").read()
        except Exception:
            continue
        series_cn_local = None
        cur_prefix = None
        for ln in txt.splitlines():
            ln = ln.strip()
            if ln.startswith("Series:"):
                series_cn_local = ln[len("Series:"):].strip()
            elif ln.startswith("Prefix:"):
                cur_prefix = ln[len("Prefix:"):].strip()
                if series_cn_local and cur_prefix:
                    k = cur_prefix.split("/")[0]
                    _series_cn.setdefault(k, series_cn_local)
                    _series_cn.setdefault(k.upper(), series_cn_local)
            elif ln.startswith("SetName:"):
                sn = ln[len("SetName:"):].strip()
                if cur_prefix and sn:
                    _setnames_cn.setdefault(cur_prefix, sn)
    # CardData 全量解析已由 _load_en_cards_cached（带缓存）覆盖 ws_data ——
    # 此处只补系列/卡盒显示名，不再重复 parse
    _decks = collect_decks(_cards)


def _load_cn_meta_cached():
    """CN 覆盖 + 导入数据的系列/卡盒中文名元数据加载（带 pickle 缓存）。
    _load_cn_overlay/_load_imported_data 每启动都对 CARDS_ROOT 与 ws_data 两个数据
    目录做数百次文本读取收集 _series_cn/_series_en/_setnames_cn——把元数据连同与
    en 卡池一致的签名落盘 .cn_meta.pkl，命中直接载入。
    签名（_en_cache_signature）覆盖两目录全部 CardData/SingleSetData（与
    .en_pool.pkl 同源），导入新数据/换数据目录自然失效重建；失败回退全量扫描。"""
    import pickle as _pk
    global _series_cn, _series_en, _setnames_cn, _cn_loaded, _decks
    cache_path = os.path.join(IMPORTED_DIR, ".cn_meta.pkl")
    try:
        sig = _en_cache_signature()
    except Exception:
        sig = ""
    if sig and cache_path and os.path.isfile(cache_path):
        try:
            with open(cache_path, "rb") as fh:
                blob = _pk.load(fh)
            if (isinstance(blob, dict) and blob.get("sig") == sig
                    and isinstance(blob.get("series_cn"), dict)
                    and isinstance(blob.get("series_en"), dict)
                    and isinstance(blob.get("setnames_cn"), dict)):
                _series_cn = blob["series_cn"]
                _series_en = blob["series_en"]
                _setnames_cn = blob["setnames_cn"]
                _cn_loaded = True
                _decks = collect_decks(_cards)
                print(f"[中文覆盖] 读取元数据缓存 {len(_series_cn)} 个系列、"
                      f"{len(_setnames_cn)} 个编号组（源未变，跳过目录扫描）", flush=True)
                return
        except Exception:
            pass
    # 缓存未命中/失效：全量扫描（原逻辑），成功后落盘
    _load_cn_overlay()
    _load_imported_data()
    if sig:
        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path, "wb") as fh:
                _pk.dump({"sig": sig, "series_cn": _series_cn,
                          "series_en": _series_en,
                          "setnames_cn": _setnames_cn}, fh, protocol=4)
            print(f"[中文覆盖] 元数据缓存已写入（{len(_series_cn)} 个系列）", flush=True)
        except Exception:
            pass

def set_cn_name(prefix: str) -> str:
    return _setnames_cn.get(prefix, prefix)


def profile_for(deck_display: str):
    """按卡组显示名查找 AI 策略配置：优先 ai_profiles/<卡组名>.txt，
    否则扫描所有配置匹配 deck 字段。无配置返回 None。"""
    from ws.ai_profile import AIProfile, profile_dir
    import os as _os
    if not deck_display:
        return None
    try:
        d = profile_dir()
        p = _os.path.join(d, deck_display + ".txt")
        if _os.path.isfile(p):
            return AIProfile.load(p)
        for f in _os.listdir(d):
            if f.endswith(".txt"):
                try:
                    prof = AIProfile.load(_os.path.join(d, f))
                    if prof.deck_name == deck_display:
                        return prof
                except Exception:
                    continue
    except Exception:
        pass
    return None


def collect_decks(cards) -> Dict[str, List[str]]:
    """[M1] 扫描卡组目录 → `{显示名: [卡号…]}`（实现统一在 `ws/pool.py`）。"""
    return _pool.collect_decks(cards, official_dir=DECK_DIR,
                               custom_dir=CUSTOM_DECK_DIR, csm_deck=CSM_DECK)


class ReplayController:
    """按录制操作序列复现我方主要阶段操作（慢速演示，AI 复现用）。"""

    is_human = False

    def __init__(self, ops: list, step_delay: float = 1.0):
        self.ops = list(ops)
        self.step_delay = step_delay
        self._session = None

    def _check_pause(self):
        pass

    def _maybe_slow(self):
        pass

    # 效果决策自动应答（复现时不做交互选择）
    def choose_cards(self, ctx, cards, nmin, nmax, prompt):
        return []

    def ask_yes_no(self, ctx, prompt):
        return False

    def choose_option(self, ctx, prompt, options, allow_cancel=True):
        return 0

    def choose_encore_event(self, ctx, events):
        return len(events)

    def decide_encore(self, game, player, ci):
        return False

    def decide_clock(self, game, player):
        return False

    def choose_clock_card(self, game, player):
        return None

    def decide_mulligan(self, game, player):
        return []

    def do_main_phase(self, game, player):
        import time
        from ws.abilities import (trigger_auto, fire_cover_and_play,
                                  play_event_ability, use_act_ability, refresh_continuous)
        for op in self.ops:
            if game.game_over():
                return
            refresh_continuous(player)
            refresh_continuous(game.other(player))
            a = op.get("op")
            if a == "play":
                for ci in list(player.hand):
                    if ci.card.card_id == op.get("card"):
                        if game.play_character(player, ci, op.get("pos", 0)):
                            old = getattr(game, "last_covered", None)
                            game.last_covered = None
                            fire_cover_and_play(game, player, old, ci, self)
                            trigger_auto(game, player, "OnOtherPlayedNormally",
                                         source=None, controller=self)
                        break
            elif a == "event":
                for ci in list(player.hand):
                    if ci.card.card_id == op.get("card"):
                        if ci.card.is_event:
                            play_event_ability(game, player, ci, self)
                        break
            elif a == "act":
                pos = op.get("pos", 0)
                abi = op.get("idx", 0)
                ci = player.stage[pos]
                if ci is not None:
                    acts = [ab for ab in ci.card.abilities if ab.kind == "act"]
                    if 0 <= abi < len(acts):
                        use_act_ability(game, player, ci, self, abi)
            elif a == "move":
                frm, to = op.get("from", 0), op.get("to", 0)
                if 0 <= frm <= 4 and 0 <= to <= 4 and player.stage[frm] is not None:
                    if player.stage[to] is not None:
                        other = player.stage[to]
                        player.stage[to] = player.stage[frm]
                        player.stage[frm] = other
                    else:
                        player.stage[to] = player.stage[frm]
                        player.stage[frm] = None
            elif a == "end":
                break
            if self.step_delay:
                time.sleep(self.step_delay)


class NetSession:
    """联机会话：网络线程（asyncio WebSocket）收发消息，经两个队列与 UI 线程桥接。

    - ui_q：网络线程 -> UI（welcome/start/req/snap/log/over）
    - net_q：UI -> 网络线程（resp/op 指令）
    """

    def __init__(self, host: str, port: int, name: str, join_room: Optional[str],
                 deck: str = "", ban_check: bool = False,
                 deck_ids: Optional[list] = None):
        self.host = host
        self.port = port
        self.name = name
        self.join_room = join_room
        self.deck = deck or ""
        self.ban_check = bool(ban_check)
        # 卡组卡号列表：随建房/加入消息发给服务器，服务器无同名卡组文件时
        # 直接用该列表开局（临时卡组，不要求服务器 decks/ 有这份文件）
        self.deck_ids = list(deck_ids or [])
        self.ui_q: queue.Queue = queue.Queue()
        self.net_q: queue.Queue = queue.Queue()
        self._thread: Optional[threading.Thread] = None

    def start(self):
        self._thread = threading.Thread(target=self._net_thread, daemon=True)
        self._thread.start()

    def send(self, msg: dict):
        self.net_q.put(msg)

    def stop(self):
        try:
            self.net_q.put(None)
        except Exception:
            pass

    def _net_thread(self):
        import asyncio
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._net())
        except Exception as e:
            # 连接失败 / 运行中断：通知 UI（避免"创建/加入无反馈"卡死）
            try:
                self.ui_q.put({"t": "net_error", "msg": str(e)})
            except Exception:
                pass

    async def _net(self):
        import websockets
        import asyncio as _aio
        host = self.host
        if host.startswith(("ws://", "wss://")):
            # cloudflared 等隧道：地址已是完整 URI（wss://xxxx.trycloudflare.com），
            # 不再拼接端口（port 为 None）
            uri = host
        else:
            # IPv6 地址（含冒号）：URI 必须用方括号括起；链路本地 zone
            # （fe80::x%2）的 % 需百分号转义为 %25
            if ":" in host:
                host = "[" + host.replace("%", "%25") + "]"
            uri = f"ws://{host}:{self.port}"
        # 连接重试：wss 隧道域名（trycloudflare 随机子域）DNS 解析在部分网络
        # 不稳定，会间歇 getaddrinfo 失败——重试数次给 DNS/网络恢复时间
        ws = None
        last_err = None
        for attempt in range(4):
            try:
                ws = await websockets.connect(uri)
                break
            except Exception as e:
                last_err = e
                if attempt < 3:
                    await _aio.sleep(1.5)
        if ws is None:
            hint = ""
            if uri.startswith(("wss://", "https://")):
                hint = ("。wss 隧道域名解析失败/超时常见于网络对 trycloudflare "
                        "域名解析不稳——可稍后重试，或改用局域网 IP / IPv6 直连")
            self.ui_q.put({"t": "net_error",
                           "msg": f"{last_err}{hint}"})
            return
        async with ws:
            await ws.send(P.encode(P.msg_hello(self.name)))
            if self.join_room:
                await ws.send(P.encode(P.msg_join_pvp(self.join_room, self.name,
                                                      self.deck, self.deck_ids)))
            else:
                await ws.send(P.encode(P.msg_create_pvp(self.name, self.deck,
                                                        self.ban_check,
                                                        self.deck_ids)))

            async def sender():
                while True:
                    try:
                        msg = await asyncio.to_thread(self.net_q.get)
                    except Exception:
                        break
                    if msg is None:
                        break
                    await ws.send(P.encode(msg))
                # stop 信号：主动关闭连接（服务器据此触发 detach，
                # 对方才能收到"对手已离开"通知；不关连接服务器会一直等 recv）
                try:
                    await ws.close()
                except Exception:
                    pass
            send_task = asyncio.create_task(sender())
            try:
                async for raw in ws:
                    try:
                        m = P.decode(raw)
                    except Exception:
                        continue
                    self.ui_q.put(m)
            except Exception as e:
                self.ui_q.put({"t": "net_error", "msg": str(e)})
            await send_task


class TkSession:
    def __init__(self, mode: str, deck1: str, deck2: str, app: TkApp,
                 record_setup: Optional[dict] = None,
                 profile_override: Optional[dict] = None):
        self.mode = mode
        self.app = app
        self.game: Optional[Game] = None
        self.c1 = None
        self.c2 = None
        self.logs: List[str] = []
        self.done = False
        self.winner: Optional[str] = None
        self.lock = threading.Lock()
        self.version = 0
        self._stopped = False
        self._thread: Optional[threading.Thread] = None
        self.record_setup = record_setup
        d1 = [_cards[i] for i in _decks[deck1] if i in _cards]
        d2 = [_cards[i] for i in _decks[deck2] if i in _cards]
        first = random.choice([0, 1])
        g = Game(PlayerState("玩家" if mode == "1" else "AI-1", d1),
                 PlayerState("AI-2", d2), first_player=first, log=self._log)
        self.game = g
        if mode == "1":
            self.c1 = TkHumanController(app, g.players[0])
            # 影子录制（用户 2026-09-26）：对局进行时让 AI 同步预测每一个决策点，
            # 与玩家的实际操作**并排**落盘（`train_data/ai_shadow.jsonl`），供
            # `tools/analyze_shadow.py` 离线聚合出「哪一类决策上你与 AI 分歧最多」。
            # 只读预测（攻击类在克隆局面上跑），失败不影响对局。
            try:
                from ws.shadow import install_shadow as _install_shadow
                self.shadow = _install_shadow(self.c1, app)
            except Exception:
                self.shadow = None
        else:
            self.c1 = AIController(g, g.players[0])
        self.c2 = AIController(g, g.players[1])
        # 加载 AI 策略配置：优先用外部显式指定的策略（控制台的「策略」下拉），
        # 否则按卡组匹配 ai_profiles/<卡组名>.txt 或配置文件内 deck 字段。
        # ov[key] 为 None = 显式选择「无策略（纯启发式）」。
        self.loaded_profiles = {}   # 0/1 -> profile 对象或 None（供界面校验实际生效的策略）
        ov = profile_override or {}
        if mode == "1":
            self.loaded_profiles[0] = None
        else:
            p1 = ov[0] if 0 in ov else profile_for(deck1)
            self.c1.load_profile(p1, _cards)
            self.loaded_profiles[0] = p1
        p2 = ov[1] if 1 in ov else profile_for(deck2)
        self.c2.load_profile(p2, _cards)
        self.loaded_profiles[1] = p2
        # let the human controller see its owning session so a stop always
        # unblocks its _wait even after the global flag was reset
        if hasattr(self.c1, "_session"):
            self.c1._session = self
        g.controller_p1 = self.c1
        g.controller_p2 = self.c2
        g.shuffle(g.players[0])
        g.shuffle(g.players[1])
        if record_setup:
            self._apply_record_setup(record_setup)
            return
        for pl in g.players:
            g.draw(pl, 5)
        self._log(f"先手：{g.turn_player.name}")

    def _log(self, msg):
        with self.lock:
            self.logs.append(str(msg))
            if len(self.logs) > 2400:
                self.logs = self.logs[-2400:]
        self.version += 1
        # AI vs AI 模式：同时打印到控制台，便于观察 AI 对战全过程
        if self.mode == "2":
            print(str(msg), flush=True)

    def _apply_record_setup(self, setup: dict):
        """Combo 录制初始状态：按 等级/手牌（含 combo 卡）/阶段 构造对局。
        直接从我方主要阶段开始，主阶段结束（点结束主阶段）即录制完成。"""
        from ws.game import CardInstance
        g = self.game
        p1 = g.players[0]   # 我方（玩家）
        # 1) 等级：等级区放入 setup["level"] 张
        lv = int(setup.get("level", 0))
        for _ in range(lv):
            if p1.deck:
                ci = p1.deck.pop()
                ci.zone = "level"
                p1.level.append(ci)
        # 2) 手牌：combo 卡 + 补满
        combo_ids = setup.get("combo_ids", []) or []
        hand_ids = []
        for cid in combo_ids:
            # 从牌库找 combo 卡（可能多张同名，取一张）
            for ci in list(p1.deck):
                if ci.card.card_id == cid:
                    p1.deck.remove(ci)
                    hand_ids.append(ci)
                    break
        # 补手牌到 5 张
        while len(hand_ids) < 5 and p1.deck:
            hand_ids.append(p1.deck.pop())
        for ci in hand_ids:
            ci.zone = "hand"
            p1.hand.append(ci)
        # 3) 对手正常开局
        g.draw(g.players[1], 5)
        g.turn_player = p1
        g.is_first_turn_of_game = False
        g.turn_count = 1
        self._log(f"[录制] 等级 {lv} 主要阶段开始，手牌含 combo 卡："
                  + "、".join(c.card.name for c in hand_ids[:3]))

    def _run_record_session(self):
        """录制对局：直接跑我方主要阶段；点「结束主阶段」即结束录制。"""
        from ws.tkui import SessionStopped
        g = self.game
        p1 = g.players[0]
        g.phase = "main"
        g._current_controller = self.c1
        try:
            self.c1.do_main_phase(g, p1)
        except SessionStopped:
            return
        except Exception as e:
            self._log(f"[异常] {type(e).__name__}: {e}")
            import traceback
            traceback.print_exc()
        with self.lock:
            self.done = True
            self.version += 1
        self._log("=== 录制结束（主要阶段完成）===")

    def run(self):
        from ws.tkui import SessionStopped
        g = self.game
        if self.record_setup:
            self._run_record_session()
            return
        # 置换阶段进行中标记：顾问弹窗据此决定是否提「置换」（结束后不再提及）
        try:
            g._mulligan_pending = True
        except Exception:
            pass
        for pl in g.players:
            if self._stopped:
                return
            ctrl = self.c1 if pl is g.players[0] else self.c2
            if hasattr(ctrl, "decide_mulligan"):
                try:
                    to_swap = ctrl.decide_mulligan(g, pl)
                except SessionStopped:
                    return
                for ci in to_swap:
                    g.move_to(ci, "waitingroom")
                if to_swap:
                    g.draw(pl, len(to_swap))
                    self._log(f"[置换] {pl.name} 换掉 {len(to_swap)} 张手牌")
        # 置换阶段结束：清掉标记，推演不再提置换（用户要求）
        try:
            g._mulligan_pending = False
        except Exception:
            pass
        guard = 0
        while not g.game_over() and guard < 300:
            if self._stopped:
                return
            guard += 1
            ctrl = self.c1 if g.turn_player is g.players[0] else self.c2
            g._current_controller = ctrl
            # 攻击宣言高亮回调（UI 线程高亮战斗双方前排格子）
            g.ui_attack_cb = lambda atk, dfd, atype: (
                self.app.root.after(0, lambda: self.app._highlight_attack(atk, dfd, atype)))
            try:
                play_turn(g, ctrl)
            except SessionStopped:
                return
            except Exception as e:
                self._log(f"[异常] {type(e).__name__}: {e}")
                import traceback
                traceback.print_exc()
                break
            self.version += 1
        if self._stopped:
            return
        w = g.final_result()
        # 对局结束：返回所有待处理的临时效果（如 ST AR-15 的临时思出卡），
        # 避免终局回忆区残留"理论上不可能"的卡
        try:
            from ws.battle import _fire_scheduled
            for pl in g.players:
                for when in ("EndOfMyTurn", "EndOfOpponentsTurn"):
                    _fire_scheduled(g, pl, when)
            # 双保险：任何仍标记"临时思出"的卡强制返回手牌
            for pl in g.players:
                for ci in list(pl.memory):
                    if getattr(ci, "_temp_exile", False):
                        g.move_to(ci, "hand")
                        ci._temp_exile = False
        except Exception:
            pass
        with self.lock:
            self.done = True
            self.winner = w.name if w else None
            self.version += 1
        if w is None:
            self._log("=== 平局 ===")
        else:
            self._log(f"=== {w.name} 获胜！===")

    def stop(self):
        """Ask the run loop to stop (menu/restart pressed)."""
        self._stopped = True
        # wake up any blocked _wait so the old thread can exit
        try:
            self.app.result_q.put(None)
        except Exception:
            pass

    def snapshot(self):
        with self.lock:
            return {"version": self.version, "logs": list(self.logs[-1200:]),
                    "done": self.done, "winner": self.winner}


class Client:
    def __init__(self, root=None, preloaded=None, progress=None):
        """root: 复用外部 Tk 实例（启动进度窗所在 root，避免二次 Tk()）；
        preloaded: 已建好的 CardImageIndex（启动进度流程在后台线程加载完卡池/索引后传入）；
        progress: 传给 load_data 的进度回调 (阶段, 0-1, 附注)。"""
        global _client_img_index
        if preloaded is None:
            load_data(progress=progress)
            self.img_index = CardImageIndex()
            # 日文官网卡图优先：CN 目录存在同名文件但内容可能是高罕变体
            # （如 Oshi No Ko/S133/osk_s133_001.png 实为 SSP 图），jp_img 放最前可
            # 确保普通编号卡取到官网原图（ws-tcg 下载，与官网逐字节一致）。
            roots = []
            jp_img = app_path("jp_img")
            if os.path.isdir(jp_img):
                roots.append(jp_img)   # 日文新卡卡图（ws-tcg 下载）
            roots.append(CARDS_ROOT)
            if os.path.isdir(CN_CARDS_ROOT):
                roots.append(CN_CARDS_ROOT)
            self.img_index._roots = roots
            self.img_index.load(roots=roots)
            _client_img_index = self.img_index
        else:
            self.img_index = preloaded
            _client_img_index = preloaded
        self.app = TkApp(_cards, _decks, self.img_index, root=root)
        self.app._on_menu = self._show_start
        self.app._on_restart = self._restart
        self.app._on_restart_program = self.restart_program
        self.app._on_slow_toggle = self._toggle_slow
        self.app._on_pause_toggle = self._toggle_pause
        self.app._on_console = self._open_ai_console
        # 窗口缩放（放大/缩小）时按新 scale 重建棋盘布局
        self.app._on_scale_rebuild = self._on_scale_rebuild
        self.app._check_rebuild_ok = self._check_rebuild_ok
        # 窗口右上角 X：先主动断开联机（服务器通知对方），再退出
        try:
            self.app.root.protocol("WM_DELETE_WINDOW", self._on_window_close)
        except Exception:
            pass
        self.net: Optional[NetSession] = None          # 联机会话（无则为本地模式）
        self.net_side: Optional[int] = None            # 联机我方座位
        self.net_room: str = ""
        self.net_snap: Optional[dict] = None           # 最新投影
        self.net_main = False                          # 主阶段面板激活
        self._net_pend = None                          # 当前待响应的网络决策 (seq, kind, 映射)
        self.session: Optional[TkSession] = None
        self._last_version = -1
        self._ui_scale_option = _load_ui_scale_option()
        # 应用开始页保存的缩放档位：自动=填满；其余=自动（填满）的百分比
        if self._ui_scale_option != "自动":
            try:
                try:
                    vsh = (self.app.root.winfo_vrootheight()
                           or self.app.root.winfo_screenheight())
                except Exception:
                    vsh = self.app.root.winfo_screenheight()
                auto = compute_ui_scale(self.app.root.winfo_screenwidth(), vsh)
                factor = _UI_SCALE_FACTORS.get(self._ui_scale_option, 1.0)
                new_scale = max(0.33, auto * factor)
                self.app._apply_scale(new_scale)
            except Exception:
                pass
        self._show_start()
        # 开始页布局已定：主窗口初始位置居中（屏幕正中，与启动进度窗同位置）
        self.app.center_root()
        self.app.root.after(120, self._tick)

    def _check_rebuild_ok(self):
        """窗口缩放重建是否安全：联机非主阶段的决策弹窗中不允许重建
        （弹窗参数已渲染，销毁无法恢复）——返回 False 让调用方延后重试。
        卡组编辑器不允许更新 scale/重建（编辑器网格按 canvas 自适应，
        scale 变化会导致字体/卡图缓存 key 跳变——显示异常）。
        本地未决交互与联机主阶段允许重建（重建后自动恢复交互）。"""
        pend = getattr(self, "_net_pend", None)
        if pend is not None and len(pend) >= 2 and pend[1] != "main":
            return False
        if getattr(self, "_ui_state", "") == "editor":
            return False
        return True

    def _on_scale_rebuild(self):
        """窗口放大/缩小后按新 scale 重建棋盘布局（保留对局状态），
        并恢复重建前未决的交互（本地 pending / 联机主阶段面板）。
        非棋盘界面（开始页/联机设置页）：按新 scale 重建实现独立缩放
        （place=False：窗口保持用户尺寸，不重设）。"""
        try:
            # 用 layout_built 判断是否棋盘界面（my_title 在 _clear_layout 后
            # 仍指向已销毁对象——用它判断会让"退出对局后的非棋盘界面"误入
            # 棋盘重建，产生空棋盘）
            if not getattr(self.app, "layout_built", False):
                state = getattr(self, "_ui_state", "start")
                try:
                    if state == "net":
                        # 联机连接中不重建（避免干扰连接/输入，连接完成自然
                        # 跳转对局）；未连接时按新 scale 重建（独立缩放）
                        if self.net is None:
                            self._open_net(place=False)
                    elif state == "editor" or self._editor_open():
                        # 编辑器有自己的网格自适应；重建会把它销毁，故不整体重建
                        pass
                    else:
                        self._show_start(place=False)
                except Exception:
                    pass
                return
            try:
                self.app.root.config(cursor="watch")
            except Exception:
                pass
            self.app._clear_layout()
            # 重建不重设窗口（实验确认 Toplevel 的 geometry 固定后重建不会
            # 被内容请求撑走；重设 geometry 反而会污染 WM 记录的还原尺寸，
            # 导致最大化后点还原无法回到原大小）；也不 update() 强制中间
            # 绘制（避免内容清空的中间帧被绘制——"窗口消失一瞬间"）
            self.app._build_layout()
            self.app._log_shown = 0
            if self.net is not None and self.net_in_game and self.net_snap:
                self._net_render_board(self.net_snap)
                # 联机主阶段进行中：基于服务器最新快照恢复主阶段交互
                if getattr(self, "_net_pend", None) is not None:
                    try:
                        g, me, _opp = self._net_mirror()
                        self._net_main_pending(g, me)
                    except Exception:
                        pass
            elif self.session is not None:
                # 本地对局：重置版本号强制 tick 用新布局重新渲染（否则棋盘空白）
                self._last_version = -1
                # 未决 pending（主阶段/决策弹窗）：重建销毁后重新投递恢复
                ctrl = getattr(self.session, "c1", None)
                if ctrl is not None and getattr(ctrl, "_waiting", False):
                    last_p = getattr(ctrl, "_last_pending", None)
                    if last_p is not None:
                        self.app._redraw_requested = True
                        self.app.pending_q.put(last_p)
            try:
                self.app.root.config(cursor="")
            except Exception:
                pass
        except Exception:
            pass

    def _on_window_close(self):
        """窗口右上角 X 关闭：主动断开联机（服务器通知对方"对手已离开"）后退出；
        同时停止本 GUI 拉起的本地服务器（含 cloudflared 隧道）。"""
        try:
            self._net_stop()
        except Exception:
            pass
        try:
            self._stop_local_server()
        except Exception:
            pass
        try:
            self.app.root.destroy()
        except Exception:
            pass

    def _toggle_slow(self, val: bool):
        """对局中切换慢速 AI（实时生效）。"""
        s = getattr(self, "session", None)
        if s is None:
            return
        for ctrl in (getattr(s, "c1", None), getattr(s, "c2", None)):
            if ctrl is not None and hasattr(ctrl, "slow"):
                ctrl.slow = val

    def _toggle_pause(self, val: bool):
        """暂停/继续 AI（暂停后 AI 停在当前操作）。"""
        s = getattr(self, "session", None)
        if s is None:
            return
        g = getattr(s, "game", None)
        if g is not None:
            g.paused = val   # 对局级暂停（回合/阶段间即时生效）
        for ctrl in (getattr(s, "c1", None), getattr(s, "c2", None)):
            if ctrl is not None and hasattr(ctrl, "paused"):
                ctrl.paused = val

    def restart_program(self):
        """重启整个程序进程（刷新代码改动后生效）。"""
        try:
            self._stop_session()
        except Exception:
            pass
        try:
            self.app.root.destroy()
        except Exception:
            pass
        # 用 subprocess 列表参数重启（路径含空格时 os.execl 会被拆分失败）
        # 打包后（sys.frozen）：sys.executable 即 exe 本身，不带 __file__ 参数
        # （否则 exe 会把 ws_client.py 当作参数，重启无效）
        import subprocess, sys, os
        if getattr(sys, "frozen", False):
            subprocess.Popen([sys.executable])
        else:
            subprocess.Popen([sys.executable, os.path.abspath(__file__)])
        os._exit(0)

    def _restart(self):
        """Restart the current match (same decks & mode).
        联机模式：重开需对局结束且双方确认（发请求等对方，由服务器重开）。
        本地模式：随时可重开。"""
        if self.net is not None:
            self._net_request_reopen()
            return
        # 保留慢速选项状态（重建 UI 后恢复）
        slow_keep = False
        try:
            slow_keep = bool(self.app._slow_var.get())
        except Exception:
            pass
        self._stop_session()
        self.app._selecting_hand = {}
        self.app._main_sel_hand = None
        self.app._move_from = None
        self._start()
        # 恢复慢速勾选并应用到新对局的 AI
        if slow_keep:
            try:
                self.app._slow_var.set(True)
                self._toggle_slow(True)
            except Exception:
                pass

    def _net_request_reopen(self):
        """联机重开请求：发给服务器，双方都确认后由服务器重新开局。"""
        if self.net is None:
            return
        try:
            self.net.send({"t": "reopen"})
            self.app.set_restart_enabled(False)
            self.app.hint.configure(text="已发送重开请求，等待对方确认…")
        except Exception:
            pass

    def _stop_session(self):
        """Stop the running session: ask its worker thread to exit, wait for it,
        then drain stale queues so the next session starts clean."""
        if self.net is not None:
            self.net.stop()
            self.net = None
            self.net_main = False
        if self.session is not None:
            self.app._session_stopped = True
            self.session.stop()   # sets _stopped + wakes any blocked _wait
            # give the old worker a moment to observe the stop and exit
            for _ in range(100):
                if self.session._thread is None or not self.session._thread.is_alive():
                    break
                import time
                time.sleep(0.01)
        # drain stale pending/results so the fresh session starts clean
        for q in (self.app.pending_q, self.app.result_q):
            try:
                while True:
                    q.get_nowait()
            except Exception:
                pass
        self.app._session_stopped = False

    # ------------------------------------------------------------------ start screen
    def _show_start(self, place: bool = True):
        self._stop_session()
        self.session = None          # 离开对局：不再渲染旧 session
        self._net_stop()             # 停止联机会话（本地模式不应接收房间消息）
        self._last_version = -1
        self._ui_state = "start"
        # [R641] 计时打点（`WS_UI_TIMING=1`）—— 这两段都可能是"返回卡 1 秒"的来源
        import os as _os, sys as _sys, time as _t
        _dbg = _os.environ.get("WS_UI_TIMING") == "1"
        _tc = _t.perf_counter()
        self.app._clear_layout()
        if _dbg:
            print("[UI-TIMING] clear_layout      %.3fs" % (_t.perf_counter() - _tc),
                  file=_sys.stderr, flush=True)
            _tb = _t.perf_counter()
        # 开始界面按当前缩放档位构建（窗口缩放时随 _fit 重建 → 独立缩放，
        # 不必等进入棋盘后 scale 才生效）；place=False 为缩放重建（窗口保持）
        self._build_start_page()
        if _dbg:
            print("[UI-TIMING] build_start_page  %.3fs" % (_t.perf_counter() - _tb),
                  file=_sys.stderr, flush=True)
        if place:
            self._place_window_initial()

    def _place_window_initial(self):
        """初始窗口并屏幕居中。开始页（未构建棋盘）：按基准公式的内容尺寸；
        棋盘界面（布局已构建）：按内容实际请求尺寸（winfo_reqheight 构建后
        即可读，无需 update_idletasks——避免中间帧绘制），窗口 = 内容高，
        杜绝留白。最大化/全屏中不动窗口（由系统管理，避免干扰还原尺寸）。
        注意：Tk 的 geometry 尺寸不含标题栏装饰，无需加标题栏余量。"""
        try:
            # 最大化/全屏中：窗口由系统管理，不设置 geometry（否则可能
            # 干扰 WM 记录的还原尺寸，导致点还原后窗口无法回到原大小）
            try:
                if self.app.root.state() == "zoomed":
                    return
            except Exception:
                pass
            sw = self.app.root.winfo_screenwidth()
            vsh = (self.app.root.winfo_vrootheight()
                   or self.app.root.winfo_screenheight())
            from ws.tkui import _BASE_W, _BASE_H_FULL, DPI_FACTOR
            if not getattr(self.app, "layout_built", False):
                # 开始页/编辑器：基准公式（内容基准宽高）
                w = min(sw - 20,
                        round(_BASE_W * self.app.scale * DPI_FACTOR) + 40)
                h = min(vsh - 20,
                        round(_BASE_H_FULL * self.app.scale * DPI_FACTOR))
            else:
                # 棋盘界面：内容实际请求尺寸（布局已构建，请求高可直接读）
                try:
                    req = self.app.root.winfo_reqheight()
                    reqw = self.app.root.winfo_reqwidth()
                except Exception:
                    req = 0
                    reqw = 0
                if req > 100:
                    w = min(sw - 20, reqw + 40)
                    h = min(vsh - 20, req + 4)
                else:
                    w = min(sw - 20,
                            round(_BASE_W * self.app.scale * DPI_FACTOR) + 40)
                    h = min(vsh - 20,
                            round(_BASE_H_FULL * self.app.scale * DPI_FACTOR))
            x = max(0, (sw - w) // 2)
            y = max(0, (vsh - h) // 2)
            self.app.root.geometry(f"{w}x{h}+{x}+{y}")
        except Exception:
            pass

    def _build_start_page(self):
        f = tk.Frame(self.app.root, bg="#1a1d24")
        f.pack(fill="both", expand=True)
        # center content vertically & horizontally
        content = tk.Frame(f, bg="#1a1d24")
        content.place(relx=0.5, rely=0.5, anchor="center")
        tk.Label(content, text="🦋 黑白双翼 · 桌面对战", bg="#1a1d24", fg="#e8c35a",
                 font=("Microsoft YaHei", SZ(29), "bold")).pack(pady=SZ(34))
        self.mode_var = tk.IntVar(value=1)
        row = tk.Frame(content, bg="#1a1d24")
        row.pack(pady=SZ(12))
        tk.Radiobutton(row, text="玩家 vs AI", variable=self.mode_var, value=1,
                       bg="#1a1d24", fg="#e8e8ea", selectcolor="#2d3342",
                       font=("Microsoft YaHei", SZ(17))).pack(side="left", padx=SZ(17))
        tk.Radiobutton(row, text="AI vs AI", variable=self.mode_var, value=2,
                       bg="#1a1d24", fg="#e8e8ea", selectcolor="#2d3342",
                       font=("Microsoft YaHei", SZ(17))).pack(side="left", padx=SZ(17))
        names = list(_decks.keys())
        opts = names or ["（无牌组）"]
        # 重建时保留用户已选的卡组（值仍有效时不重置）——否则从联机/对局
        # 返回主界面后卡组下拉变回默认第一项
        if not hasattr(self, "deck1_var") or self.deck1_var.get() not in opts:
            self.deck1_var = tk.StringVar(value=opts[0])
        if not hasattr(self, "deck2_var") or self.deck2_var.get() not in opts:
            self.deck2_var = tk.StringVar(value=opts[1] if len(opts) > 1 else opts[0])
        row2 = tk.Frame(content, bg="#1a1d24")
        row2.pack(pady=SZ(12))
        tk.Label(row2, text="我方/AI-1 牌组:", bg="#1a1d24", fg="#9aa0ad",
                 font=("Microsoft YaHei", SZ(14))).pack(side="left")
        self.deck1_menu = tk.OptionMenu(row2, self.deck1_var, *opts)
        self.deck1_menu.configure(font=("Microsoft YaHei", SZ(14)))
        self.deck1_menu["menu"].configure(font=("Microsoft YaHei", SZ(14)))
        self.deck1_menu.pack(side="left", padx=SZ(9))
        tk.Label(row2, text="AI-2 牌组:", bg="#1a1d24", fg="#9aa0ad",
                 font=("Microsoft YaHei", SZ(14))).pack(side="left")
        self.deck2_menu = tk.OptionMenu(row2, self.deck2_var, *opts)
        self.deck2_menu.configure(font=("Microsoft YaHei", SZ(14)))
        self.deck2_menu["menu"].configure(font=("Microsoft YaHei", SZ(14)))
        self.deck2_menu.pack(side="left", padx=SZ(9))
        btn_row = tk.Frame(content, bg="#1a1d24")
        btn_row.pack(pady=SZ(25))
        tk.Button(btn_row, text="开始对战", command=self._start, bg="#e8c35a", fg="#1a1d24",
                  font=("Microsoft YaHei", SZ(18), "bold"), bd=0, padx=SZ(48), pady=SZ(14)).pack(side="left", padx=SZ(17))
        tk.Button(btn_row, text="联机对战", command=self._open_net, bg="#6f8f5f", fg="#e8e8ea",
                  font=("Microsoft YaHei", SZ(18), "bold"), bd=0, padx=SZ(44), pady=SZ(14)).pack(side="left", padx=SZ(17))
        tk.Button(btn_row, text="卡组编辑", command=self._open_editor, bg="#39415a", fg="#e8e8ea",
                  font=("Microsoft YaHei", SZ(18)), bd=0, padx=SZ(44), pady=SZ(14)).pack(side="left", padx=SZ(17))
        tk.Button(btn_row, text="AI 编辑", command=self._open_ai_editor, bg="#39415a", fg="#e8e8ea",
                  font=("Microsoft YaHei", SZ(18)), bd=0, padx=SZ(44), pady=SZ(14)).pack(side="left", padx=SZ(17))
        tk.Button(btn_row, text="重启程序", command=self.restart_program, bg="#39415a", fg="#e8e8ea",
                  font=("Microsoft YaHei", SZ(18)), bd=0, padx=SZ(44), pady=SZ(14)).pack(side="left", padx=SZ(17))
        # AI 模拟控制台：卡组配置 / 对局开始·暂停 / LLM 教练（三合一入口）
        ai_row = tk.Frame(content, bg="#1a1d24")
        ai_row.pack(pady=(0, SZ(4)))
        tk.Button(ai_row, text="🧪 AI 模拟控制台（LLM教练）",
                  command=self._open_ai_console, bg="#6f8f5f", fg="#ffffff",
                  font=("Microsoft YaHei", SZ(16), "bold"), bd=0,
                  padx=SZ(30), pady=SZ(11)).pack()
        tk.Label(content, text=f"已加载 {len(_cards)} 张卡牌，{len(_decks)} 个牌组",
                 bg="#1a1d24", fg="#9aa0ad").pack(pady=SZ(12))
        opt_row = tk.Frame(content, bg="#1a1d24")
        opt_row.pack(pady=(0, SZ(8)))
        tk.Button(opt_row, text="数据目录…", command=self._open_data_paths, bg="#39415a", fg="#9aa0ad",
                  font=("Microsoft YaHei", SZ(12)), bd=0, padx=SZ(20), pady=SZ(6)).pack(side="left")

    def _open_ai_console(self):
        """打开 AI 模拟控制台（卡组配置 / 对局开始·暂停 / LLM 教练）。"""
        try:
            import ws_lab
            # 便利：ws_lab.py 改动后「关掉控制台再打开」即生效，不必重启整个客户端。
            # 能走到这里说明当前没有存活的控制台实例（有的话上面已 focus 返回），reload 安全。
            try:
                import importlib
                ws_lab = importlib.reload(ws_lab)
            except Exception:
                pass
        except Exception as e:
            from tkinter import messagebox
            messagebox.showerror("无法载入控制台", str(e), parent=self.app.root)
            return
        con = getattr(self, "_ai_console", None)
        if con is not None and getattr(con, "_alive", False):
            con.focus()
            return
        try:
            self._ai_console = ws_lab.SimulationConsole(self)
        except Exception as e:
            from tkinter import messagebox
            messagebox.showerror("无法打开控制台", str(e), parent=self.app.root)

    def _open_data_paths(self):
        """数据目录设置：配置本地卡牌数据目录（data_paths.json 的 en_cards，
        不区分 CN/EN——统一为一个路径），重启生效。"""
        from tkinter import filedialog, messagebox
        from ws import load_data_paths, save_data_paths
        cur = load_data_paths()
        top = tk.Toplevel(self.app.root)
        top.title("数据目录设置")
        top.configure(bg="#242936")
        try:
            top.attributes("-topmost", self.app._topmost_val())
        except Exception:
            pass
        top.resizable(False, False)
        _fnt = ("Microsoft YaHei", max(SZ(11), 9))
        f = tk.Frame(top, bg="#242936", padx=SZ(20), pady=SZ(16))
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)

        tk.Label(f, text="数据目录：", bg="#242936", fg="#9aa0ad", font=_fnt).grid(
            row=0, column=0, sticky="w", pady=SZ(6), padx=(0, 8))
        path_var = tk.StringVar()
        ent = tk.Entry(f, textvariable=path_var, bg="#2d3342", fg="#e8e8ea",
                       insertbackground="#e8e8ea", width=52, font=_fnt)
        ent.grid(row=0, column=1, sticky="we", pady=SZ(6))
        path_var.set(cur.get("en_cards") or cur.get("cn_cards") or "")
        # 默认留空（=不加载本地数据目录，仅官网抓取数据）

        def _browse(_v=None):
            d = filedialog.askdirectory(initialdir=path_var.get() or os.path.expanduser("~"),
                                        title="选择含 CardData.txt 的 Cards 目录")
            if d:
                path_var.set(d)

        tk.Button(f, text="浏览…", command=_browse, bg="#39415a", fg="#e8e8ea",
                  bd=0, padx=SZ(10), pady=SZ(4), font=_fnt).grid(row=0, column=2, padx=(8, 0))
        tk.Label(f, text="选择包含 CardData.txt 的数据目录（如 …\\StreamingAssets\\Cards）。\n"
                         "目录最后必须选到 Cards 文件夹（含各系列子目录的那一层），\n"
                         "不要选到 StreamingAssets 上层，也不要选进某个系列子目录。\n"
                         "不区分 EN/CN——本地数据统一为一个目录。\n"
                         "留空 = 不加载本地数据（仅使用官网抓取的日文数据）。\n"
                         "保存后重启程序生效。",
                 bg="#242936", fg="#6a7080", font=_fnt, justify="left").grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(SZ(10), 0))

        def _save():
            paths = dict(cur)
            p = path_var.get().strip().strip('"')
            if p:
                paths["en_cards"] = p
                paths.pop("cn_cards", None)   # 统一为单一目录，移除旧 CN 字段
            else:
                paths.pop("en_cards", None)
                paths.pop("cn_cards", None)
            save_data_paths(paths)
            top.destroy()
            messagebox.showinfo("数据目录", "已保存。重启程序后生效。")

        btns = tk.Frame(f, bg="#242936")
        btns.grid(row=3, column=0, columnspan=3, pady=(SZ(14), 0))
        tk.Button(btns, text="保存", command=_save, bg="#4a6a5a", fg="#e8e8ea",
                  bd=0, padx=SZ(18), pady=SZ(5), font=_fnt).pack(side="left", padx=SZ(6))
        tk.Button(btns, text="取消", command=top.destroy, bg="#39415a", fg="#e8e8ea",
                  bd=0, padx=SZ(12), pady=SZ(5), font=_fnt).pack(side="left", padx=SZ(6))
        # 弹窗相对主窗口居中（只定位，不固定尺寸——内容自适应高度）
        try:
            top.update_idletasks()
            rx = self.app.root.winfo_rootx()
            ry = self.app.root.winfo_rooty()
            rw = max(self.app.root.winfo_width(),
                     self.app.root.winfo_reqwidth())
            rh = max(self.app.root.winfo_height(),
                     self.app.root.winfo_reqheight())
            w = top.winfo_reqwidth()
            h = top.winfo_reqheight()
            top.geometry(f"+{rx + (rw - w) // 2}+{ry + (rh - h) // 2}")
        except Exception:
            pass

    def _scale_option_changed(self, option: str):
        """开始页切换界面缩放档位：自动=内容填满屏幕高度（最大）；
        其余=自动（填满）的百分比——1.0× 即填满，0.5~0.9× 依次缩小。"""
        self._ui_scale_option = option
        _save_ui_scale_option(option)
        try:
            try:
                vsh = (self.app.root.winfo_vrootheight()
                       or self.app.root.winfo_screenheight())
            except Exception:
                vsh = self.app.root.winfo_screenheight()
            auto = compute_ui_scale(self.app.root.winfo_screenwidth(), vsh)
            if option == "自动":
                new_scale = auto
            else:
                factor = _UI_SCALE_FACTORS.get(option, 1.0)
                new_scale = max(0.33, auto * factor)
            self.app._apply_scale(new_scale)
        except Exception:
            pass
        self._show_start()

    def _build_game_layout(self):
        """进对局：构建棋盘布局 + 实测内容基准高 + 设置初始窗口 + 同步缩放
        适配——全部在同一回调内完成：
        - update_idletasks 让布局请求尺寸可用，实测内容基准高（_fit_base_h）
          供 _fit 主公式直接使用（一次收敛，避免进对局后被 <Configure> 触发
          二次重建的闪动/留白）；
        - 窗口 = 内容实际尺寸（_place_window_initial），杜绝留白；
        - 同步 _fit：target 用实测基准 → 与当前 scale 一致 → 不重建。"""
        self.app._clear_layout()
        self.app._build_layout()
        try:
            self.app.root.update_idletasks()
            req = self.app.root.winfo_reqheight()
            if req > 100:
                from ws.tkui import DPI_FACTOR
                self.app._fit_base_h = req / (self.app.scale * DPI_FACTOR)
        except Exception:
            pass
        self._place_window_initial()   # 窗口 = 内容尺寸（固定初始窗口）
        try:
            self.app._fit_scale_to_window()   # 同步缩放适配（内容填满窗口）
        except Exception:
            pass

    def _start(self):
        d1 = self.deck1_var.get()
        d2 = self.deck2_var.get()
        if not d1 or not d2 or d1 not in _decks or d2 not in _decks:
            if not _decks:
                messagebox.showinfo(
                    "提示",
                    "暂无可用牌组：\n\n"
                    "1. 把卡组文件（.txt）放到程序目录的 decks/ 下；\n"
                    "2. 或点「卡组编辑」从卡池创建牌组（卡池为空时请先用\n"
                    "   「抓取当前系列 / 更新最新系列」从官网下载，或放置\n"
                    "   卡牌数据到 jp_data/）。")
            return
        self._build_game_layout()
        self.app._log_shown = 0   # 强制新对局日志全量渲染（防止重启后日志不显示）
        self.session = TkSession(str(self.mode_var.get()), d1, d2, self.app,
                                 profile_override=getattr(self, "_profile_override", None))
        self.session._thread = threading.Thread(target=self.session.run, daemon=True)
        self.session._thread.start()
        self._last_version = -1

    # ============================ 联机对战（M3 体系整合） ============================
    def _open_net(self, place: bool = True):
        """联机设置页：服务器地址 / 房间名 / 建房或加入。place=False 为
        缩放重建（保留输入，窗口保持用户尺寸）。"""
        self._stop_session()
        self.session = None
        self._last_version = -1
        self._ui_state = "net"
        self.app._clear_layout()
        f = tk.Frame(self.app.root, bg="#1a1d24")
        f.pack(fill="both", expand=True)
        content = tk.Frame(f, bg="#1a1d24")
        content.place(relx=0.5, rely=0.5, anchor="center")
        tk.Label(content, text="🌐 联机对战", bg="#1a1d24", fg="#e8c35a",
                 font=("Microsoft YaHei", SZ(18), "bold")).pack(pady=SZ(18))
        # 重建时保留用户输入（StringVar 已存在则不重置）
        if not hasattr(self, "net_host_var"):
            self.net_host_var = tk.StringVar(value="127.0.0.1:57321")
        if not hasattr(self, "net_name_var"):
            self.net_name_var = tk.StringVar(value="玩家")
        if not hasattr(self, "net_room_var"):
            self.net_room_var = tk.StringVar(value="P1")
        if not hasattr(self, "net_ban_var"):
            self.net_ban_var = tk.BooleanVar(value=True)   # 禁限检查默认开启
        row = tk.Frame(content, bg="#1a1d24")
        row.pack(pady=SZ(6))
        _nf = ("Microsoft YaHei", SZ(12))   # 输入框/标签与按钮同大
        tk.Label(row, text="服务器:", bg="#1a1d24", fg="#9aa0ad",
                 font=_nf).pack(side="left")
        tk.Entry(row, textvariable=self.net_host_var, width=SZ(22),
                 bg="#2d3342", fg="#e8e8ea", insertbackground="#e8e8ea",
                 font=_nf).pack(side="left", padx=SZ(6))
        tk.Label(row, text="昵称:", bg="#1a1d24", fg="#9aa0ad",
                 font=_nf).pack(side="left", padx=(SZ(12), 0))
        tk.Entry(row, textvariable=self.net_name_var, width=SZ(12),
                 bg="#2d3342", fg="#e8e8ea", insertbackground="#e8e8ea",
                 font=_nf).pack(side="left", padx=SZ(6))
        row2 = tk.Frame(content, bg="#1a1d24")
        row2.pack(pady=SZ(6))
        tk.Label(row2, text="房间:", bg="#1a1d24", fg="#9aa0ad",
                 font=_nf).pack(side="left")
        tk.Entry(row2, textvariable=self.net_room_var, width=SZ(10),
                 bg="#2d3342", fg="#e8e8ea", insertbackground="#e8e8ea",
                 font=_nf).pack(side="left", padx=SZ(6))
        tk.Label(row2, text="（加入者填房主房间号；房主可留空自动分配）",
                 bg="#1a1d24", fg="#6f8f5f",
                 font=("Microsoft YaHei", SZ(10))).pack(side="left", padx=SZ(8))
        # 操作指引（房主 / 加入者两种身份，简明步骤）
        guide = tk.Frame(content, bg="#1a1d24")
        guide.pack(pady=(SZ(4), 0))
        tk.Label(guide, text="🏠 房主（本机开服务器）：勾选上方「公网隧道建房开关」或「IPv6 直连建房开关」"
                             "→ 创建房间 → 把自动复制的 wss:// 公网地址或 [IPv6] 直连地址与房间号发给对手"
                             "（再次建房自动复用同一服务器）",
                 bg="#1a1d24", fg="#6f8f5f", justify="left", anchor="w",
                 font=("Microsoft YaHei", SZ(10))).pack(fill="x")
        tk.Label(guide, text="👥 加入者（非服务器）：服务器栏填房主发来的 wss://…（或 IP:端口），"
                             "房间填房主房间号，点「加入房间」（不要勾公网隧道）",
                 bg="#1a1d24", fg="#6f8f5f", justify="left", anchor="w",
                 font=("Microsoft YaHei", SZ(10))).pack(fill="x")
        tk.Label(content, text="服务器地址支持：IP:端口 / [IPv6]:端口 / wss://…（cloudflared 隧道，无需端口）",
                 bg="#1a1d24", fg="#9aa0ad",
                 font=("Microsoft YaHei", SZ(10))).pack(pady=(SZ(1), 0))
        btn_row = tk.Frame(content, bg="#1a1d24")
        btn_row.pack(pady=SZ(16))
        tk.Button(btn_row, text="创建房间", command=lambda: self._net_join(False),
                  bg="#e8c35a", fg="#1a1d24", font=("Microsoft YaHei", SZ(12), "bold"),
                  bd=0, padx=SZ(26), pady=SZ(8)).pack(side="left", padx=SZ(10))
        tk.Button(btn_row, text="加入房间", command=lambda: self._net_join(True),
                  bg="#6f8f5f", fg="#e8e8ea", font=("Microsoft YaHei", SZ(12), "bold"),
                  bd=0, padx=SZ(26), pady=SZ(8)).pack(side="left", padx=SZ(10))
        tk.Button(btn_row, text="返回", command=self._show_start,
                  bg="#39415a", fg="#e8e8ea", font=("Microsoft YaHei", SZ(12)),
                  bd=0, padx=SZ(26), pady=SZ(8)).pack(side="left", padx=SZ(10))
        # 禁限检查开关：默认关闭；开启后创建房间时双方卡组都要通过检查
        # （数据一致 + Neo-Standard 禁限），检查失败无法加入
        ban_row = tk.Frame(content, bg="#1a1d24")
        ban_row.pack(pady=(SZ(2), SZ(2)))
        self.net_ban_var = tk.BooleanVar(value=True)   # 禁限检查默认开启
        self.net_ban_btn = tk.Button(
            ban_row, text="禁限检查：开（点击关闭）",
            command=self._toggle_net_ban,
            bg="#7a6a5a", fg="#e8e8ea", font=("Microsoft YaHei", SZ(12)),
            bd=0, padx=SZ(14), pady=SZ(4))
        self.net_ban_btn.pack(side="left", padx=SZ(4))
        tk.Label(ban_row, text="开启后：双方卡组需数据一致且符合官网 Neo-Standard 禁限表，否则无法加入",
                 bg="#1a1d24", fg="#6f8f5f",
                 font=("Microsoft YaHei", SZ(10))).pack(side="left", padx=SZ(6))
        self.net_status_lb = tk.Label(content, text="创建房间后请把房间号告诉对手；加入者填写房间号",
                                      bg="#1a1d24", fg="#9aa0ad",
                                      font=("Microsoft YaHei", SZ(11)))
        self.net_status_lb.pack(pady=SZ(6))
        # 公网隧道开关：建房时自动拉起本地服务器并开 cloudflared 隧道
        # （wss:// 地址自动复制；需 cloudflared.exe 在 ws_server 同目录或 PATH）
        tun_row = tk.Frame(content, bg="#1a1d24")
        tun_row.pack(pady=(SZ(2), SZ(2)))
        if not hasattr(self, "net_tunnel_var"):
            self.net_tunnel_var = tk.BooleanVar(value=False)
        self.net_tunnel_btn = tk.Checkbutton(
            tun_row, text="公网隧道建房开关", variable=self.net_tunnel_var,
            command=self._toggle_net_tunnel,
            bg="#1a1d24", fg="#e8c35a", selectcolor="#2d3342",
            activebackground="#1a1d24", activeforeground="#e8c35a",
            font=("Microsoft YaHei", SZ(11)), bd=0,
            highlightthickness=0, anchor="w")
        self.net_tunnel_btn.pack(side="left", padx=SZ(4))
        self.net_tunnel_lb = tk.Label(tun_row, text="关（局域网/直连）",
                                      bg="#1a1d24", fg="#9aa0ad",
                                      font=("Microsoft YaHei", SZ(10)))
        self.net_tunnel_lb.pack(side="left", padx=SZ(6))
        # IPv6 直连建房开关（与公网隧道互斥）：建房时以双栈 --host :: 拉起本地
        # 服务器，对手填 [IPv6]:57321 直连——双方有公网 IPv6 时零中转、延迟最低
        ip6_row = tk.Frame(content, bg="#1a1d24")
        ip6_row.pack(pady=(SZ(2), SZ(2)))
        if not hasattr(self, "net_ipv6_var"):
            self.net_ipv6_var = tk.BooleanVar(value=False)
        self.net_ipv6_btn = tk.Checkbutton(
            ip6_row, text="IPv6 直连建房开关", variable=self.net_ipv6_var,
            command=self._toggle_net_ipv6,
            bg="#1a1d24", fg="#7fd1a9", selectcolor="#2d3342",
            activebackground="#1a1d24", activeforeground="#7fd1a9",
            font=("Microsoft YaHei", SZ(11)), bd=0,
            highlightthickness=0, anchor="w")
        self.net_ipv6_btn.pack(side="left", padx=SZ(4))
        self.net_ipv6_lb = tk.Label(ip6_row, text="关（需本机有公网 IPv6）",
                                    bg="#1a1d24", fg="#9aa0ad",
                                    font=("Microsoft YaHei", SZ(10)))
        self.net_ipv6_lb.pack(side="left", padx=SZ(6))
        # 我的连接地址：IPv6 直连 / 端口映射时告知对手用（点击地址即可复制）
        addr_box = tk.Frame(content, bg="#1a1d24")
        addr_box.pack(pady=(SZ(2), SZ(2)))
        tk.Label(addr_box, text="我的连接地址（点击复制，发给对手）：",
                 bg="#1a1d24", fg="#9aa0ad",
                 font=("Microsoft YaHei", SZ(10))).pack()
        rows = self._my_net_addrs()
        self._net_addr_rows = []
        if not rows:
            tk.Label(addr_box, text="未检测到可用 IPv4/IPv6",
                     bg="#1a1d24", fg="#9aa0ad",
                     font=("Microsoft YaHei", SZ(10))).pack()
        for label, addr, is_addr in rows:
            if is_addr:
                row = tk.Frame(addr_box, bg="#1a1d24")
                row.pack()
                tk.Label(row, text=label + " ", bg="#1a1d24", fg="#9aa0ad",
                         font=("Microsoft YaHei", SZ(10))).pack(side="left")
                lb = tk.Label(row, text=addr, bg="#2d3342", fg="#e8c35a",
                              cursor="hand2", padx=SZ(6), pady=SZ(2),
                              font=("Microsoft YaHei", SZ(10), "bold"))
                lb.pack(side="left")
                lb.bind("<Button-1>", lambda e, a=addr, w=lb: self._copy_addr(a, w))
                self._net_addr_rows.append(lb)
            else:
                tk.Label(addr_box, text=addr, bg="#1a1d24", fg="#6f8f5f",
                         wraplength=SZ(430), justify="left",
                         font=("Microsoft YaHei", SZ(10))).pack()
        # 联机使用开始页面选择的卡组
        dv = getattr(self, "deck1_var", None)
        cur_deck = dv.get() if dv is not None else ""
        tk.Label(content, text=f"本局将使用开始页面选择的卡组：{cur_deck}",
                 bg="#1a1d24", fg="#6f8f5f",
                 font=("Microsoft YaHei", SZ(11))).pack(pady=(0, SZ(4)))
        if place:
            self._place_window_initial()

    def _copy_addr(self, addr: str, lb):
        """点击地址标签：复制到剪贴板并短暂提示。"""
        try:
            self.app.root.clipboard_clear()
            self.app.root.clipboard_append(addr)
        except Exception:
            return
        try:
            lb.configure(text="✓ 已复制  " + addr, fg="#6f8f5f")
            self.app.root.after(1500,
                                lambda: lb.configure(text=addr, fg="#e8c35a"))
        except Exception:
            pass

    def _copy_text(self, text: str):
        """复制文本到剪贴板。"""
        try:
            self.app.root.clipboard_clear()
            self.app.root.clipboard_append(text)
        except Exception:
            pass

    def _show_room_created_popup(self, room: str, url=None, lan_addr: str = ""):
        """建房成功信息窗：房间号 / 公网地址可手动选择复制，并提供一键复制
        按钮（messagebox 的文本无法选中复制——用户反馈点击复制不了）。
        lan_addr：本机 IPv4（双方同一网络时可用作更快更稳的直连备选）。"""
        from ws.tkui import SZ
        try:
            # 屏幕居中的独立信息窗（withdraw 构建 → 定位到屏幕正中央 → 显示，
            # 映射后再精调一次，保证多屏/标题栏尺寸下仍居中）
            win = tk.Toplevel(self.app.root)
            win.withdraw()
            win.title("房间已创建")
            win.configure(bg="#1a1d24")
            win.resizable(False, False)
            f = tk.Frame(win, bg="#1a1d24", padx=22, pady=16)
            f.pack()
            tk.Label(f, text="✅ 房间已创建", bg="#1a1d24", fg="#e8c35a",
                     font=("Microsoft YaHei", SZ(14), "bold")).pack(pady=(0, 10))

            def _row(label, value, wide=True):
                r = tk.Frame(f, bg="#1a1d24")
                r.pack(fill="x", pady=3)
                tk.Label(r, text=label, bg="#1a1d24", fg="#9aa0ad",
                         font=("Microsoft YaHei", SZ(11))).pack(side="left")
                e = tk.Entry(r, width=SZ(48 if wide else 14), bg="#2d3342",
                             fg="#e8c35a", readonlybackground="#2d3342",
                             font=("Microsoft YaHei", SZ(10)))
                e.insert(0, value)
                e.configure(state="readonly")
                e.pack(side="left", padx=SZ(8))
                e.bind("<Button-1>", lambda _ev, v=value: self._copy_text(v))
                return value

            _row("房间号：", room, wide=False)
            if url:
                if url.startswith(("https://", "wss://")):
                    _url_lab = "公网地址："
                elif url.startswith("["):
                    _url_lab = "IPv6 直连地址："
                else:
                    _url_lab = "直连地址："
                _row(_url_lab, url)
            tk.Label(f, text="把上面的信息发给对手：对方在「联机对战 → 服务器」栏填上方地址"
                             "（wss://公网 / [IPv6] 直连 / IP:端口 均可），\n房间填房间号后点"
                             "「加入房间」。点击文本框或下方按钮即可复制。",
                     bg="#1a1d24", fg="#9aa0ad", justify="left",
                     font=("Microsoft YaHei", SZ(10))).pack(pady=(10, 6))
            if lan_addr:
                tk.Label(f, text=f"💡 双方在同一网络（局域网）时，可让对手直接填 "
                                 f"{lan_addr} 更快更稳（wss 隧道域名解析可能受网络影响）",
                         bg="#1a1d24", fg="#6f8f5f", justify="left",
                         font=("Microsoft YaHei", SZ(10))).pack(pady=(0, 4))
            btns = tk.Frame(f, bg="#1a1d24")
            btns.pack()
            if url:
                tk.Button(btns, text="复制地址",
                          command=lambda: self._copy_text(url),
                          bg="#6f8f5f", fg="#e8e8ea", bd=0, padx=SZ(14), pady=SZ(4),
                          font=("Microsoft YaHei", SZ(11))).pack(side="left", padx=SZ(4))
            tk.Button(btns, text="复制房间号",
                      command=lambda: self._copy_text(room),
                      bg="#39415a", fg="#e8e8ea", bd=0, padx=SZ(14), pady=SZ(4),
                      font=("Microsoft YaHei", SZ(11))).pack(side="left", padx=SZ(4))
            tk.Button(btns, text="复制全部",
                      command=lambda: self._copy_text(
                          (f"{url}\n" if url else "") + f"房间号：{room}"),
                      bg="#39415a", fg="#e8e8ea", bd=0, padx=SZ(14), pady=SZ(4),
                      font=("Microsoft YaHei", SZ(11))).pack(side="left", padx=SZ(4))
            tk.Button(btns, text="关闭", command=win.destroy,
                      bg="#e8c35a", fg="#1a1d24", bd=0, padx=SZ(14), pady=SZ(4),
                      font=("Microsoft YaHei", SZ(11), "bold")).pack(side="left", padx=SZ(4))
            win.protocol("WM_DELETE_WINDOW", win.destroy)

            def _place_center():
                # 屏幕正中央（winfo_screen* 为窗口所在屏幕的尺寸）
                try:
                    win.update_idletasks()
                    sw = win.winfo_screenwidth()
                    sh = win.winfo_screenheight()
                    w = win.winfo_reqwidth()
                    h = win.winfo_reqheight()
                    x = max(0, (sw - w) // 2)
                    y = max(0, (sh - h) // 2)
                    win.geometry(f"+{x}+{y}")
                except Exception:
                    pass

            _place_center()
            try:
                win.deiconify()
                win.lift()
                win.focus_force()
            except Exception:
                pass
            try:
                win.after(80, _place_center)   # 映射后二次精调
            except Exception:
                pass
        except Exception:
            # 兜底：回退普通提示，不阻断建房流程
            try:
                messagebox.showinfo("房间已创建",
                                    (f"公网地址：{url}\n" if url else "")
                                    + f"房间号：{room}")
            except Exception:
                pass

    def _my_net_addrs(self) -> list:
        """本机可被对手连接的地址：[(说明, 文本, is_addr)]。
        IPv6 只取一个最优（公网全局地址优先、取最短），避免网卡多地址重复；
        ULA 私有（fc00::/7）与链路本地不对外展示。无公网 IPv6 时附灰字提示。"""
        import socket
        import ipaddress
        out = []
        # 出网 IPv4（UDP connect 不实际发包，返回本机默认路由地址）
        ipv4 = None
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(("8.8.8.8", 80))
                ipv4 = s.getsockname()[0]
            finally:
                s.close()
        except Exception:
            pass
        if ipv4 and not ipv4.startswith("127."):
            try:
                is_private = ipaddress.ip_address(ipv4).is_private
            except Exception:
                is_private = ipv4.startswith(("10.", "192.168.", "172."))
            label = "IPv4" + ("（内网；公网联机需路由器端口映射）" if is_private else "（公网）")
            out.append((label, f"{ipv4}:57321", True))
        # IPv6：只取公网全局地址（is_global，如 240e:/2408:/2409:/2001:），
        # 排除 ULA 私有（fc00::/7，如 fd27:）与链路本地；取最短者（通常为稳定地址）
        pub6 = []
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET6):
                ip = info[4][0].split("%")[0].lower()
                if ip == "::1" or ip in pub6:
                    continue
                try:
                    if ipaddress.ip_address(ip).is_global:
                        pub6.append(ip)
                except Exception:
                    pass
        except Exception:
            pass
        if pub6:
            pub6.sort(key=len)
            out.append(("IPv6（公网直连）", f"[{pub6[0]}]:57321", True))
        else:
            out.append(("提示", "未检测到公网 IPv6：需在路由器开启 IPv6（并升级固件）后重连网络；局域网联机可直接用上方 IPv4 地址", False))
        return out

    def _net_stop(self):
        """停止联机会话：断开连接并停消息泵——本地模式/回到主菜单后
        不应再接收房间广播（否则本地对局会混入联机房间的信息）。"""
        if self.net is not None:
            try:
                self.net.stop()
            except Exception:
                pass
            self.net = None
        self.net_in_game = False
        self.net_main = False
        self.net_snap = None
        self._net_pend = None
        # 本 GUI 拉起的本地服务器（含 cloudflared 隧道）**保留不杀**：返回主菜单/
        # 离开联机页后再次建房直接复用同一服务器（不再重复启动）；stdout 排空
        # reader 线程是 daemon 且持续运行，管道不会阻塞服务器。真正停止在
        # GUI 关闭时（_on_window_close → _stop_local_server）。

    def _stop_local_server(self):
        """终止本 GUI 拉起的本地服务器（GUI 关闭时调用；隧道子进程随之退出）。"""
        lsp = getattr(self, "_local_server", None)
        if lsp is not None:
            try:
                lsp.terminate()
            except Exception:
                pass
            self._local_server = None

    def _toggle_net_ban(self):
        """联机禁限检查开关（默认关闭）：开启后创建房间时双方卡组需通过
        数据核对与 Neo-Standard 禁限检查。"""
        v = not self.net_ban_var.get()
        self.net_ban_var.set(v)
        try:
            self.net_ban_btn.configure(
                text="禁限检查：开（点击关闭）" if v else "禁限检查：关（点击开启）",
                bg="#7a6a5a" if v else "#5a5a7a")
        except Exception:
            pass

    # ---------------- 公网隧道（cloudflared）：建房自动拉起本地服务器 ----------------
    def _toggle_net_tunnel(self):
        on = bool(self.net_tunnel_var.get())
        if on:
            # 与 IPv6 直连建房互斥
            try:
                self.net_ipv6_var.set(False)
                self.net_ipv6_lb.configure(text="关（需本机有公网 IPv6）")
            except Exception:
                pass
        try:
            self.net_tunnel_lb.configure(
                text="开：建房自动启动/复用本地服务器 + cloudflared 公网隧道" if on
                else "关：连接已有服务器（IP:端口 或 wss://）")
        except Exception:
            pass

    def _toggle_net_ipv6(self):
        on = bool(self.net_ipv6_var.get())
        if on:
            # 与公网隧道互斥
            try:
                self.net_tunnel_var.set(False)
                self.net_tunnel_lb.configure(text="关：连接已有服务器（IP:端口 或 wss://）")
            except Exception:
                pass
            # 检查本机是否有公网 IPv6（无则提示但仍允许——可能换网后生效）
            has6 = any(a.startswith("[") for _l, a, _i in self._my_net_addrs())
            try:
                self.net_ipv6_lb.configure(
                    text=("开：建房以双栈 :: 启动服务器，对手填 [IPv6]:57321 直连"
                          if has6 else
                          "开：未检测到公网 IPv6——需在路由器开启 IPv6 并重连网络后生效"))
            except Exception:
                pass
        else:
            try:
                self.net_ipv6_lb.configure(text="关（需本机有公网 IPv6）")
            except Exception:
                pass

    def _port_open(self, host, port, timeout=0.6):
        import socket
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except Exception:
            return False

    def _find_server_cmd(self, tunnel: bool, host: str = "127.0.0.1"):
        """定位本地 WS 服务器启动命令。探测目录（去重后）：
        GUI 所在目录向上 3 层、GUI 目录/上级目录下的 WSGServer 子目录；
        每处优先 WSGServer.exe（打包发行），其次 python 源码 ws_server.py。
        tunnel=True 追加 --tunnel（cloudflared）；host 为服务器监听地址
        （"::" 双栈 = IPv4+IPv6 公网直连）。返回命令列表或 None。"""
        import sys as _sys
        frozen = bool(getattr(_sys, "frozen", False))
        base = os.path.dirname(os.path.abspath(_sys.executable if frozen else __file__))
        dirs = []
        d = base
        for _ in range(3):
            if d and d not in dirs:
                dirs.append(d)
            d = os.path.dirname(d)
        for sub in (os.path.join(base, "WSGServer"),
                    os.path.join(os.path.dirname(base), "WSGServer"),
                    os.path.join(base, "dist", "WSGServer"),
                    os.path.join(os.path.dirname(base), "dist", "WSGServer")):
            if sub not in dirs:
                dirs.append(sub)
        cmd = None
        for dd in dirs:
            exe = os.path.join(dd, "WSGServer.exe")
            if os.path.isfile(exe):
                cmd = [exe]
                break
            if not frozen:
                # 仅源码运行（python 解释器）才能用 python 跑 ws_server.py；
                # 打包版 exe 没有解释器，用自身执行 .py 会把 .py 当参数 →
                # argparse 退出码 2（曾实测：WSGame.exe ws_server.py ...）
                py = os.path.join(dd, "ws_server.py")
                if os.path.isfile(py):
                    cmd = [_sys.executable, py]
                    break
        if cmd is None:
            return None
        cmd = list(cmd) + ["--host", host, "--port", "57321"]
        if tunnel:
            cmd.append("--tunnel")
        return cmd

    def _net_connect(self, host, port, name, room, join, deck, deck_ids):
        """创建/加入联机会话（服务器已就绪时调用；隧道场景由后台准备完成后回调）。"""
        self.net = NetSession(host, port, name, room, deck,
                              ban_check=not join and self.net_ban_var.get(),
                              deck_ids=deck_ids)
        self.net_in_game = False
        self.net.start()
        # 启动消息泵：created/joined/net_error 都经 _net_tick 分发（否则不跳转/无反馈）
        self.app.root.after(60, self._net_tick)
        try:
            self.net_status_lb.configure(
                text=f"连接 {host}:{port}…" + ("加入房间 " + room if room else "创建房间"),
                fg="#e8c35a")
        except Exception:
            pass

    def _exe_supports_tunnel(self, exe_path: str) -> bool:
        """探测打包服务器 exe 是否支持 --tunnel（--help 输出含该参数）。
        探测失败（超时/异常）时返回 True 不武断拒绝，交给实际启动报错。"""
        import subprocess as _sp
        try:
            flags = getattr(_sp, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            r = _sp.run([exe_path, "--help"], capture_output=True, timeout=10,
                        creationflags=flags)
            out = (r.stdout or b"") + (r.stderr or b"")
            return b"--tunnel" in out
        except Exception:
            return True

    def _net_tunnel_fail_log(self, cmd, rc, tail):
        """隧道建房失败详情落盘（jp_data/net_tunnel.log），便于诊断。"""
        try:
            from ws.jp_import import _JP_DATA_DIR as _d
            path = os.path.join(_d, "net_tunnel.log")
        except Exception:
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "net_tunnel.log")
        try:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write("\n[tunnel-fail] cmd: %s\nrc: %s\n" % (" ".join(cmd), rc))
                fh.write("\n".join(tail[-10:]) + "\n")
        except Exception:
            pass

    def _tunnel_prepare_and_host(self, host, port, name, room, join, deck, deck_ids):
        """公网隧道建房（**异步，不阻塞 UI**）：本地无服务器则拉起（带 --tunnel），
        后台线程等待端口就绪后回调 _net_connect 建房；期间状态行提示进度。
        服务器启动/卡库加载需数秒，绝不能在主线程同步等待（否则界面卡死）。
        本会话已拉起过且仍在运行的服务器**直接复用**（不重复启动）。"""
        import subprocess as _sp
        import threading as _th
        import time as _time
        # 复用：本 GUI 已拉起过服务器且仍在运行（返回主菜单再建房等场景）
        lsp = getattr(self, "_local_server", None)
        if lsp is not None:
            try:
                alive = lsp.poll() is None
            except Exception:
                alive = False
            if alive:
                url = getattr(self, "_tunnel_url", None)
                try:
                    self.net_status_lb.configure(
                        text=("复用本会话已启动的本地服务器（公网地址：%s，已复制）"
                              % url if url else
                              "复用本会话已启动的本地服务器（公网地址见上次建房提示）"),
                        fg="#6f8f5f")
                except Exception:
                    pass
                self._net_connect(host, port, name, room, join, deck, deck_ids)
                return
            self._local_server = None   # 已退出，走重新拉起
        if self._port_open(host, port):
            # 已有服务器在跑：GUI 无法为已运行进程补隧道 → 提示后直接连
            messagebox.showinfo(
                "公网隧道",
                "检测到本地服务器已在运行。\n如需公网地址，请用带隧道的方式启动它：\n"
                "  WSGServer.exe --tunnel\n然后关闭本开关直接建房。")
            self._net_connect(host, port, name, room, join, deck, deck_ids)
            return
        cmd = self._find_server_cmd(True)
        if cmd is None:
            messagebox.showwarning(
                "公网隧道",
                "未找到本地服务器程序（WSGServer.exe / ws_server.py）。\n"
                "请手动启动：WSGServer.exe --tunnel，然后关掉本开关建房。")
            return
        # 旧版本防御：打包的 WSGServer.exe 必须支持 --tunnel（argparse 不识别会
        # 启动即退出码 2）。用 --help 探测，不支持则明确提示换新版。
        # 注意：源码模式（cmd=[python, ws_server.py, ...]）跳过探测——python.exe
        # 的 --help 当然不含 --tunnel，会误报「版本过旧」。
        is_py_src = len(cmd) >= 2 and cmd[1].lower().endswith((".py", ".pyw"))
        if (not is_py_src) and cmd[0].lower().endswith(".exe") \
                and not self._exe_supports_tunnel(cmd[0]):
            try:
                self._net_tunnel_fail_log(cmd, "probe-unsupported", [])
            except Exception:
                pass
            messagebox.showwarning(
                "公网隧道",
                f"找到的服务器程序版本过旧，不支持 --tunnel（会启动即退出）。\n"
                f"当前找到：{cmd[0]}\n"
                "请使用最新版 WSGServer.exe（与客户端同级 WSGServer 目录内）。")
            return
        try:
            flags = getattr(_sp, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            proc = _sp.Popen(cmd, stdout=_sp.PIPE, stderr=_sp.STDOUT,
                             text=True, encoding="utf-8", errors="replace",
                             creationflags=flags, bufsize=1)
        except Exception as e:
            messagebox.showwarning("公网隧道", f"启动本地服务器失败：{e}")
            return
        self._local_server = proc
        self._local_server_cmd = " ".join(cmd)
        self._local_server_ipv6 = False     # 隧道模式：监听 127.0.0.1
        out_tail: list = []          # 服务器输出尾部（诊断用，线程安全近似）
        try:
            self.net_status_lb.configure(
                text="公网隧道：正在启动本地服务器（首次加载卡库需数秒）…", fg="#e8c35a")
        except Exception:
            pass

        def _stdout_reader():
            got = False
            try:
                # 持续读至 EOF 排空 stdout（防管道缓冲满阻塞服务器）
                for line in proc.stdout:
                    out_tail.append(line.rstrip())
                    if len(out_tail) > 10:
                        out_tail.pop(0)
                    if not got:
                        m = re.search(r"wss://[a-z0-9.-]+\.trycloudflare\.com", line)
                        if m:
                            got = True
                            url = m.group(0)

                            def _ui(u=url):
                                self._tunnel_url = u
                                try:
                                    self.app.root.clipboard_clear()
                                    self.app.root.clipboard_append(u)
                                except Exception:
                                    pass
                                try:
                                    self.net_status_lb.configure(
                                        text=f"公网隧道已开：{u}（已复制，发给对手）",
                                        fg="#6f8f5f")
                                except Exception:
                                    pass
                                # 若已进房（URL 生成晚于建房弹窗），补一次可复制信息窗，
                                # 确保房主拿到完整「房间号 + 公网地址」
                                if getattr(self, "net_in_game", False):
                                    try:
                                        self._show_room_created_popup(
                                            getattr(self, "net_room", "") or "P1", u)
                                    except Exception:
                                        pass

                            try:
                                self.app.root.after(0, _ui)
                            except Exception:
                                pass
            except Exception:
                pass

        _th.Thread(target=_stdout_reader, daemon=True).start()

        def _wait_ready():
            waited = 0
            while waited < 120:          # 最多 60 秒
                _time.sleep(0.5)
                waited += 1
                if proc.poll() is not None:
                    # 服务器提前退出（数据缺失/端口被占/参数不被识别等）；若用户已
                    # 离开联机页（_net_stop 清理了 _local_server）则静默，不弹窗打扰
                    if getattr(self, "_local_server", None) is not proc:
                        return

                    def _fail(rc=proc.returncode, tail=list(out_tail), cmdl=list(cmd)):
                        if getattr(self, "_local_server", None) is proc:
                            self._local_server = None
                        try:
                            self._net_tunnel_fail_log(cmdl, rc, tail)
                        except Exception:
                            pass
                        msg = (f"本地服务器启动失败（进程已退出，退出码 {rc}）。\n"
                               "常见原因：服务器程序版本过旧（缺 --tunnel 支持）、"
                               "端口被占用或数据不完整。")
                        if tail:
                            msg += "\n\n服务器输出（尾部）：\n" + "\n".join(tail[-6:])
                        messagebox.showwarning("公网隧道", msg)
                    try:
                        self.app.root.after(0, _fail)
                    except Exception:
                        pass
                    return
                if self._port_open(host, port):
                    if getattr(self, "_local_server", None) is not proc:
                        return          # 用户已离开联机页（_net_stop 清理）

                    def _ok():
                        try:
                            self.net_status_lb.configure(
                                text="公网隧道：服务器已就绪，正在建房…", fg="#e8c35a")
                        except Exception:
                            pass
                        self._net_connect(host, port, name, room, join, deck, deck_ids)
                    try:
                        self.app.root.after(0, _ok)
                    except Exception:
                        pass
                    return

            def _timeout():
                if getattr(self, "_local_server", None) is not proc:
                    return
                if getattr(self, "_local_server", None) is proc:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    self._local_server = None
                messagebox.showwarning(
                    "公网隧道",
                    "本地服务器启动超时（首次加载卡库较慢？）。\n"
                    "请稍候重试，或手动启动 WSGServer.exe --tunnel 后关掉本开关建房。")
            try:
                self.app.root.after(0, _timeout)
            except Exception:
                pass

        _th.Thread(target=_wait_ready, daemon=True).start()

    def _ipv6_prepare_and_host(self, host, port, name, room, join, deck, deck_ids):
        """IPv6 直连建房（**异步，不阻塞 UI**）：以双栈 --host :: 拉起本地服务器，
        对手填本机公网 IPv6 的 [IPv6]:57321 直连（双方需有公网 IPv6，零中转）。
        已在跑且为 :: 模式的服务器直接复用；隧道模式（监听 127.0.0.1）的存活
        服务器无法供 IPv6 对端连接 → 先终止再以 :: 重启。"""
        import subprocess as _sp
        import threading as _th
        import time as _time
        connect_host, connect_port = "127.0.0.1", 57321   # :: 双栈含 IPv4，本地建房走 v4
        lsp = getattr(self, "_local_server", None)
        if lsp is not None:
            try:
                alive = lsp.poll() is None
            except Exception:
                alive = False
            if alive and getattr(self, "_local_server_ipv6", False):
                # 已是双栈服务器：直接复用
                try:
                    self.net_status_lb.configure(
                        text="复用本会话已启动的 IPv6 双栈服务器（直连地址见上次建房提示）",
                        fg="#6f8f5f")
                except Exception:
                    pass
                self._net_connect(connect_host, connect_port,
                                  name, room, join, deck, deck_ids)
                return
            if alive:
                # 存活但不是 :: 模式：重启为双栈
                try:
                    lsp.terminate()
                except Exception:
                    pass
                _time.sleep(0.6)
            self._local_server = None
        cmd = self._find_server_cmd(False, "::")
        if cmd is None:
            messagebox.showwarning(
                "IPv6 直连",
                "未找到本地服务器程序（WSGServer.exe / ws_server.py）。\n"
                "请手动启动：WSGServer.exe --host :: --port 57321。")
            return
        try:
            flags = getattr(_sp, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            proc = _sp.Popen(cmd, stdout=_sp.PIPE, stderr=_sp.STDOUT,
                             text=True, encoding="utf-8", errors="replace",
                             creationflags=flags, bufsize=1)
        except Exception as e:
            messagebox.showwarning("IPv6 直连", f"启动本地服务器失败：{e}")
            return
        self._local_server = proc
        self._local_server_cmd = " ".join(cmd)
        self._local_server_ipv6 = True
        out_tail: list = []
        try:
            self.net_status_lb.configure(
                text="IPv6 直连：正在启动双栈服务器（首次加载卡库需数秒）…", fg="#e8c35a")
        except Exception:
            pass

        def _stdout_reader():
            try:
                # 持续排空 stdout（防管道缓冲满阻塞服务器）
                for line in proc.stdout:
                    out_tail.append(line.rstrip())
                    if len(out_tail) > 10:
                        out_tail.pop(0)
            except Exception:
                pass

        _th.Thread(target=_stdout_reader, daemon=True).start()

        def _wait_ready():
            waited = 0
            while waited < 120:          # 最多 60 秒
                _time.sleep(0.5)
                waited += 1
                if proc.poll() is not None:
                    if getattr(self, "_local_server", None) is not proc:
                        return          # 用户已离开联机页

                    def _fail(rc=proc.returncode, tail=list(out_tail)):
                        if getattr(self, "_local_server", None) is proc:
                            self._local_server = None
                        msg = f"本地服务器启动失败（进程已退出，退出码 {rc}）。"
                        if tail:
                            msg += "\n\n服务器输出（尾部）：\n" + "\n".join(tail[-6:])
                        messagebox.showwarning("IPv6 直连", msg)
                    try:
                        self.app.root.after(0, _fail)
                    except Exception:
                        pass
                    return
                if self._port_open(connect_host, connect_port):
                    if getattr(self, "_local_server", None) is not proc:
                        return

                    def _ok():
                        try:
                            self.net_status_lb.configure(
                                text="IPv6 直连：服务器已就绪，正在建房…", fg="#e8c35a")
                        except Exception:
                            pass
                        self._net_connect(connect_host, connect_port,
                                          name, room, join, deck, deck_ids)
                    try:
                        self.app.root.after(0, _ok)
                    except Exception:
                        pass
                    return

            def _timeout():
                if getattr(self, "_local_server", None) is proc:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    self._local_server = None
                messagebox.showwarning("IPv6 直连",
                                       "本地服务器启动超时（首次加载卡库较慢？）。\n"
                                       "请稍候重试，或手动启动 WSGServer.exe --host ::。")
            try:
                self.app.root.after(0, _timeout)
            except Exception:
                pass

        _th.Thread(target=_wait_ready, daemon=True).start()

    def _net_join(self, join: bool):
        """建立联机会话；确认 created/joined 后再进入对局界面。"""
        self._net_stop()   # 清理可能残留的旧会话（防重复连接/消息串扰）
        host_port = self.net_host_var.get().strip() or "127.0.0.1:57321"
        # 地址解析：支持完整隧道地址（wss://xxx.trycloudflare.com，cloudflared 联机，
        # 无端口）；IPv6 `[240e::1]:57321`（方括号内冒号不分割）；兼容原
        # `host:port` / 裸 host（默认 57321）
        if host_port.startswith(("ws://", "wss://")):
            host, port = host_port, None
        else:
            m = re.match(r"^\[([^\]]+)\](?::(\d+))?$", host_port)
            if m:
                host, port = m.group(1), int(m.group(2) or "57321")
            elif host_port.count(":") == 1:
                host, _, port_s = host_port.partition(":")
                port = int(port_s or "57321")
            else:
                host, port = host_port, 57321
        name = self.net_name_var.get().strip() or "玩家"
        room = self.net_room_var.get().strip() if join else None
        if join and not room:
            messagebox.showwarning("提示", "加入房间需要填写房间号（房主创建后显示的号码）")
            return
        deck = ""
        deck_ids: list = []
        dv = getattr(self, "deck1_var", None)
        if dv is not None:
            d = dv.get()
            if d in _decks:
                deck = d
                deck_ids = list(_decks[d] or [])
        # 建房连接方式：IPv6 直连 / 公网隧道（互斥）——异步准备本地服务器后建房
        ipv6_on = (not join) and bool(getattr(self, "net_ipv6_var", None)
                                      and self.net_ipv6_var.get())
        tunnel_on = (not join) and bool(getattr(self, "net_tunnel_var", None)
                                        and self.net_tunnel_var.get())
        self._ipv6_hosting = ipv6_on      # 供 created 弹窗选择展示的直连地址
        if ipv6_on:
            self._ipv6_prepare_and_host("127.0.0.1", 57321,
                                        name, room, join, deck, deck_ids)
            return
        if tunnel_on:
            self._tunnel_prepare_and_host("127.0.0.1", 57321,
                                          name, room, join, deck, deck_ids)
            return
        self._net_connect(host, port, name, room, join, deck, deck_ids)

    def _show_net_game(self):
        """联机对局页：复用本地对战的卡图棋盘布局与交互（TkApp._build_layout +
        本地 pending/弹窗机制），渲染与决策均来自服务器投影。"""
        # 联机模式：不显示「慢速」AI 开关（AI 在服务器端）
        self.app.hide_slow = True
        self._build_game_layout()
        # 交互完全沿用本地模式：手牌点击/槽位点击/结束主阶段按钮都由 TkApp
        # 的 main-pending 机制处理（不覆盖 _hand_clicked / _slot_clicked）
        self.app.hint.configure(text="等待对局开始…")
        self.net_main = False
        self._net_pend = None
        self.net_logs = []
        self.net_side = None
        self.net_snap = None
        self._snap_dirty = False
        self.app.set_restart_enabled(False)   # 联机重开需对局结束 + 双方确认
        self.app.root.after(60, self._net_tick)

    def _net_leave(self):
        if self.net is not None:
            self.net.stop()
            self.net = None
        self.net_main = False
        self._show_start()

    # ---------------- 联机消息泵 ----------------
    def _net_tick(self):
        net = self.net
        if net is None:
            return
        try:
            while True:
                m = net.ui_q.get_nowait()
                self._net_handle(m)
        except queue.Empty:
            pass
        except Exception as e:
            # 联机消息处理异常不能静默吞掉：记录到日志，便于定位（弹窗缺失等）
            import traceback
            try:
                self._net_log(f"[联机异常] {type(e).__name__}: {e}")
                traceback.print_exc()
            except Exception:
                pass
        # 消费本地游戏模式弹窗的结果（复用 TkApp._render_pending 的弹窗样式）
        if getattr(self, "_net_pend", None) is not None:
            try:
                r = self.app.result_q.get_nowait()
                self._net_consume_result(r)
            except queue.Empty:
                pass
        # 统一渲染本 tick 内最新的 snap（合并节流，降低高频全量渲染）
        self._net_flush_snap()
        self.app.root.after(60, self._net_tick)

    def _net_flush_snap(self):
        """渲染最新待处理的 snap（同一 60ms tick 内到达的多条 snap 只渲染
        最后一次——服务器效果链/攻击流程会连续广播多次，远端若每条都全量
        重建棋盘会明显增加操作延迟/卡顿感）。随后重建主阶段交互面板。"""
        if not getattr(self, "_snap_dirty", False):
            return
        self._snap_dirty = False
        snap = self.net_snap
        if snap is None:
            return
        self._net_render_board(snap)
        # 主阶段进行中：snap 是服务器权威状态。用最新镜像重建主阶段
        # 交互面板——否则 play/act/move 后本地旧快照里新上场的角色缺失
        # （点它 stage 为 None → 无选中框/无起效果按钮）。玩家正在交互
        # （已选手牌/移动模式/看能力按钮）时不打断，交由下一次操作刷新。
        if self.net_main and getattr(self, "_net_main_pend", None) is not None:
            if (getattr(self.app, "_main_sel_hand", None) is None
                    and getattr(self.app, "_move_from", None) is None):
                try:
                    g, me, _opp = self._net_mirror()
                    self._net_main_pending(g, me)
                except Exception:
                    pass

    def _net_handle(self, m):
        t = m.get("t")
        if t == "net_error":
            # 连接失败/中断：留在设置页显示错误
            err = m.get("msg", "连接失败")
            try:
                self.net_status_lb.configure(
                    text=f"⚠ 无法连接服务器：{err}\n请确认服务器已启动（python ws_server.py）且地址正确",
                    fg="#ff6b6b")
            except Exception:
                pass
            if self.net is not None:
                self.net.stop()
                self.net = None
            return
        if t == "created":
            self.net_room = m["room"]
            # 输入框显示实际房间号（房主告知对手用；退出后保持，不 +1 感）
            try:
                self.net_room_var.set(m["room"])
            except Exception:
                pass
            self.net_in_game = True
            self._show_net_game()
            self._net_log(f"[房间] 已创建 {m['room']}（座位 {m['seat']}），等待对手…")
            _tun = getattr(self, "_tunnel_url", None)
            # 本机 IPv4 直连备选（局域网对手用，更快更稳）
            _lan = ""
            _addr6 = ""
            try:
                for _lab, _a, _is in self._my_net_addrs():
                    if not _is:
                        continue
                    if _a.startswith("[") and not _addr6:
                        _addr6 = _a
                    elif not _a.startswith("[") and not _lan:
                        _lan = _a
            except Exception:
                pass
            # 建房方式决定弹窗主地址：IPv6 直连建房 → [IPv6]:57321；隧道 → wss
            if getattr(self, "_ipv6_hosting", False):
                self._ipv6_hosting = False
                self._show_room_created_popup(m["room"], _addr6 or None, _lan)
            else:
                self._show_room_created_popup(m["room"], _tun, _lan)
            if _tun:
                try:
                    self.app.root.clipboard_clear()
                    self.app.root.clipboard_append(_tun)
                except Exception:
                    pass
        elif t == "join_fail":
            # 加入/创建被拒绝（卡组禁限违规 / 卡组数据与本地不一致）→ 弹窗提示
            reason = m.get("reason", "未通过检查")
            self._net_stop()
            try:
                self.net_status_lb.configure(text=f"⚠ 未通过检查：{reason}", fg="#ff6b6b")
            except Exception:
                pass
            messagebox.showwarning("无法加入房间", f"你的卡组未通过检查，无法加入：\n{reason}")
        elif t == "joined":
            self.net_room = m["room"]
            self.net_in_game = True
            self._show_net_game()
            self._net_log(f"[房间] 已加入 {m['room']}（座位 {m['seat']}）")
        elif t == "start":
            self.net_side = m.get("side")
            # 新对局（含双方确认后的重开）：重置对局状态
            self._net_pend = None
            self.net_snap = None
            self.net_main = False
            try:
                self.app.set_restart_enabled(False)
                self.app.hint.configure(text=f"对局开始！我方为 P{m.get('side')}")
            except Exception:
                pass
            self._net_log(f"[对局] 开始！我方为 P{m['side']}")
        elif t == "resp":
            if self.net_main:
                self.net_main = False
                self.app.hint.configure(text="主阶段结束，等待…")
        elif t == "snap":
            # 合并节流：snap 只保留最新，由 _net_tick 每轮统一渲染一次
            # （_net_flush_snap）——服务器效果链/攻击流程会连续广播多次，
            # 逐条全量渲染会明显拖慢远端（非服务器玩家）的操作反馈
            self.net_snap = m["p"]
            self._snap_dirty = True
        elif t == "eq":
            self._net_show_event_queue(m)
        elif t == "opp_left":
            # 对手离开对局：提示并返回主界面（退出游戏/返回主菜单/断线）
            try:
                messagebox.showinfo(
                    "对手已离开",
                    (m.get("msg", "对手已离开游戏") or "对手已离开游戏")
                    + "\n\n本局已结束，即将返回主界面")
            except Exception:
                pass
            self._net_stop()
            self._show_start()
        elif t == "timeout_notice":
            # 服务器等待本端操作超时提醒（不结束流程，仅提示继续操作）：
            # 去抖（一段时间内只提示一次），避免多个请求同时超时弹窗轰炸
            import time as _t
            now = _t.time()
            if now - getattr(self, "_last_timeout_notice", 0.0) > 5.0:
                self._last_timeout_notice = now
                kind = m.get("kind", "")
                try:
                    messagebox.showwarning(
                        "操作超时提醒",
                        "服务器等待你的操作已超过 60 秒"
                        + (f"（{kind}）" if kind else "")
                        + "。\n对局仍在等待你：若界面正常请继续操作；"
                          "若界面卡住，请关闭客户端重开并重新加入房间。")
                except Exception:
                    pass
        elif t == "waiting":
            # 对方正在处理决策：本地无弹窗且非自己主阶段时，显示「等待中」提示
            # （让等待方知道对局仍在推进，不是卡死）。自己正在操作时忽略。
            if not getattr(self, "net_in_game", False):
                return
            if self._net_pend is None and not self.net_main:
                try:
                    self.app.hint.configure(
                        text=f"⏳ 等待对手：{m.get('txt') or '操作处理中'}…"
                             "（可查看双方卡牌）")
                except Exception:
                    pass
        elif t == "log":
            msg = m.get("msg", "")
            if msg.startswith("[错误]") and not getattr(self, "net_in_game", False):
                # 加入失败（房间不存在/已满等）：留在设置页并提示
                try:
                    self.net_status_lb.configure(text=msg, fg="#ff6b6b")
                except Exception:
                    pass
                if self.net is not None:
                    self.net.stop()
                    self.net = None
            else:
                self._net_log(msg)
        elif t == "req":
            self._net_req_local(m)
        elif t == "over":
            w = m.get("winner")
            self._net_log(f"\n=== 对局结束：{'平局' if w is None else w + ' 获胜'} ===")
            # 对局结束：启用「重开」（需双方都点击确认）
            try:
                self.app.set_restart_enabled(True)
                self.app.hint.configure(
                    text="对局结束。点「重开」请求重新开始（需对方确认）")
            except Exception:
                pass

    def _net_render_board(self, snap):
        """投影 -> 镜像 -> TkApp 卡图棋盘渲染。"""
        from ws import netmirror
        g, me, opp = netmirror.mirror_game(snap, self.net_side, _cards)
        turn_name = g.turn_player.name if g.turn_player else ""
        self.app.render(g, me, opp, self.net_logs[-1200:], turn_name,
                        False, None)
        if self.net_main:
            self.app.hint.configure(text="【主阶段】点击手牌出牌；或使用场卡能力/移动；完成后点「结束主阶段」")
        elif self._net_pend is None and turn_name and me is not None \
                and turn_name != me.name:
            # 本地无弹窗、非自己回合：等待对方处理（服务器每步操作会广播 snap；
            # 若对方在处理我方收到 snap 说明流程推进，显示等待提示防误以为卡死）
            try:
                self.app.hint.configure(text="⏳ 等待对手操作…（可查看双方卡牌）")
            except Exception:
                pass

    def _net_req_local(self, m):
        """网络决策请求 -> 本地游戏模式的 pending（TkApp 弹窗样式/交互），
        用户操作结果经 app.result_q 由 _net_consume_result 转回网络。"""
        from ws import netmirror
        kind = m.get("kind")
        p = m.get("p") or {}
        seq = m.get("seq")
        g, me, opp = self._net_mirror()
        me_pl = me

        def infos_of(cds):
            out = []
            for cd in cds:
                ci = netmirror.mirror_card(cd, me_pl, _cards)
                if ci is not None:
                    out.append(self.app.card_info(ci))
                else:
                    # 兜底：占位 info（镜像异常时弹窗仍可显示/选择，不崩溃）
                    out.append({"id": cd.get("cid", ""),
                                "name": cd.get("name") or cd.get("cid", "") or "未知卡",
                                "type": "character", "level": 0, "cost": 0,
                                "power": 0, "soul": 1, "traits": [], "triggers": [],
                                "combo": "", "text": "", "state": None})
            return out

        # 服务器各阶段 req 的卡列表字段：效果回调用 "cards"，
        # 置换/时钟/高潮阶段用 "hand"（见 ws/proxy.py 的 decide_mulligan 等）
        cards = p.get("cards") or p.get("hand") or []
        hand_infos = infos_of(cards)

        if kind == "choose_cards":
            self._net_pend = (seq, kind, cards)
            self.app.pending_q.put({"type": "choose", "prompt": p.get("prompt", "选择卡牌"),
                                    "src_title": "选择卡牌", "cards": hand_infos,
                                    "min": int(p.get("nmin", 0)),
                                    "max": int(p.get("nmax", 1))})
        elif kind == "ask_yes_no":
            self._net_pend = (seq, kind, None)
            self.app.pending_q.put({"type": "yesno", "prompt": p.get("prompt", ""),
                                    "src_title": "确认"})
        elif kind == "choose_option":
            self._net_pend = (seq, kind, None)
            self.app.pending_q.put({"type": "option", "prompt": p.get("text", "选择"),
                                    "options": p.get("options", []), "src_title": "选择"})
        elif kind == "choose_trait":
            self._net_pend = (seq, kind, p.get("traits") or [])
            self.app.pending_q.put({"type": "option", "prompt": "选择特征",
                                    "options": p.get("traits") or [], "src_title": "选择特征"})
        elif kind == "reorder_cards":
            self._net_pend = (seq, kind, cards)
            self.app.pending_q.put({"type": "reorder", "src_title": "重排卡组顶",
                                    "cards": hand_infos})
        elif kind == "choose_open_position":
            self._net_pend = (seq, kind, None)
            positions = [{"pos": int(x), "label": f"位置{x}"}
                         for x in (p.get("cands") or [])]
            card_info = infos_of([{"cid": p.get("cid", ""), "zone": "stage"}])[0] \
                if p.get("cid") else {}
            self.app.pending_q.put({"type": "openpos", "prompt": "选择空位",
                                    "src_title": "选择位置", "positions": positions,
                                    "card": card_info})
        elif kind == "choose_number":
            self._net_pend = (seq, kind, None)
            self.app.pending_q.put({"type": "choose_number",
                                    "min": int(p.get("min", 0)),
                                    "max": int(p.get("max", 0)),
                                    "src_title": "选择数字"})
        elif kind == "mulligan":
            self._net_pend = (seq, kind, None)
            self.app.pending_q.put({"type": "mulligan", "cards": hand_infos,
                                    "is_first": self.net_side == 0})
        elif kind == "levelup":
            # 升级选卡：从时计区底部 N 张选 1 张进等级区
            self._net_pend = (seq, kind, p.get("cards") or [])
            self.app.pending_q.put({"type": "levelup", "src_title": "升级",
                                    "cards": infos_of(p.get("cards") or []),
                                    "remaining": []})
        elif kind == "discard":
            # 结束阶段手牌超限弃牌：选 need 张弃掉
            need = int(p.get("n", 1) or 1)
            self._net_pend = (seq, kind, p.get("cards") or [])
            self.app.pending_q.put({"type": "choose", "src_title": "结束阶段",
                                    "prompt": f"手牌超出上限，请选择要弃掉的 {need} 张",
                                    "cards": infos_of(p.get("cards") or []),
                                    "min": need, "max": need})
        elif kind == "ask_number":
            # 宣言数字（好きな数を宣言…；范围 min..max 由服务端按效果给出，
            # 如「0か1か2を宣言」RZ/S116-021 为 0..2）
            self._net_pend = (seq, kind, None)
            self.app.pending_q.put({"type": "choose_number",
                                    "prompt": str(p.get("prompt") or "宣言一个数字"),
                                    "min": int(p.get("min", 0)),
                                    "max": int(p.get("max", 50)),
                                    "src_title": "宣言数字"})
        elif kind == "choose_encore_event":
            # 处理队列（同时触发的自效果/再演）自选顺序
            self._net_pend = (seq, kind, None)
            events = []
            labels = p.get("labels") or []
            slots = p.get("slots") or []
            for i, cd in enumerate(p.get("cards") or []):
                ci = netmirror.mirror_card(cd, me_pl, _cards)
                events.append({"id": ci.card.card_id if ci else (cd.get("cid") or ""),
                               "name": ci.card.name if ci else (cd.get("name") or ""),
                               "label": labels[i] if i < len(labels) else "",
                               "slot": slots[i] if i < len(slots) else ""})
            self.app.pending_q.put({"type": "encore_order", "events": events,
                                    "src_title": "处理队列：选择处理顺序"})
        elif kind == "exchange":
            # 风潮交换（如维克托）：卡组侧/手牌侧各选至多 1 张互换
            self._net_pend = (seq, kind, None)
            self.app.pending_q.put({"type": "exchange", "src_title": "风潮交换",
                                    "deck": infos_of(p.get("deck") or []),
                                    "hand": infos_of(p.get("hand") or [])})
        elif kind == "choose_order":
            # 『好きな順番で1回ずつ行う』：自选执行顺序
            self._net_pend = (seq, kind, None)
            self.app.pending_q.put({"type": "seqorder",
                                    "titles": p.get("titles") or [],
                                    "n": int(p.get("n", len(p.get("titles") or []))),
                                    "src_title": "选择执行顺序"})
        elif kind == "reveal_up_to":
            # 交互式逐张翻开（玩家决定实际翻几张）
            self._net_pend = (seq, kind, None)
            self.app.pending_q.put({"type": "reveal",
                                    "cards": infos_of(p.get("cards") or []),
                                    "max": int(p.get("n", 1)),
                                    "prompt": p.get("prompt", "检视牌库顶"),
                                    "src_title": "检视卡组"})
        elif kind == "clock":
            self._net_pend = (seq, kind, None)
            self.app.pending_q.put({"type": "clock",
                                    "clock_count": len(me_pl.clock),
                                    "cards": hand_infos})
        elif kind == "climax":
            self._net_pend = (seq, kind, None)
            self.app.pending_q.put({"type": "climax", "src_title": "高潮阶段",
                                    "cards": hand_infos})
        elif kind == "main":
            self.net_main = True
            self._net_pend = (seq, kind, None)
            self._net_main_pend = self._net_pend   # 主阶段 pend 存档（效果请求后恢复用）
            self._net_main_pending(g, me_pl)
        elif kind == "attack":
            self._net_pend = (seq, kind, None)
            attackers = []
            for pos in (0, 1, 2):
                ci = me_pl.stage.get(pos)
                if ci is not None and ci.state == "stand":
                    info = self.app.card_info(ci)
                    info["pos"] = pos
                    facing = g.front_facing(me_pl, pos)
                    info["facing"] = self.app.card_info(facing) if facing else None
                    attackers.append(info)
            self.app.pending_q.put({"type": "attack", "src_title": "攻击阶段",
                                    "attackers": attackers})
        elif kind == "encore":
            self._net_pend = (seq, kind, None)
            card_info = {"name": p.get("name", ""), "id": p.get("cid", ""),
                         "pw": p.get("pw", 0)}
            self.app.pending_q.put({"type": "encore", "card": card_info,
                                    "stock": int(p.get("stock", 0))})
        elif kind == "counter":
            self._net_pend = (seq, kind, None)
            atk = p.get("attacker") or {}
            dfd = p.get("defender") or {}
            # 弹窗读取 "power" 键（与本地 TkHumanController.use_counter 的
            # card_info 格式一致）；"pw" 会造成 KeyError 导致弹窗不渲染→反击卡死
            self.app.pending_q.put({"type": "counter",
                                    "attacker": {"name": atk.get("name", ""),
                                                 "power": atk.get("pw", 0),
                                                 "id": atk.get("cid", "")},
                                    "defender": {"name": dfd.get("name", ""),
                                                 "power": dfd.get("pw", 0),
                                                 "id": dfd.get("cid", "")},
                                    "attacker_soul": atk.get("sl", 0),
                                    "backups": p.get("backups", [])})
        elif kind == "show_flipped":
            self._net_show_flipped(p.get("title", ""), cards)
        elif kind == "confirm_flipped":
            # 触发检查翻牌确认（攻击方确认后继续触发/反击步骤）
            self._net_pend = (seq, kind, None)
            infos = []
            for cd in (p.get("cards") or []):
                c = _cards.get(cd.get("cid", ""))
                if c is not None:
                    infos.append({"id": c.card_id, "name": c.name,
                                  "type": c.card_type, "level": c.level,
                                  "cost": c.cost, "power": c.power,
                                  "soul": c.soul, "color": c.color,
                                  "traits": c.traits, "triggers": c.triggers,
                                  "combo": c.combo, "text": (c.text or "")[:400]})
            self.app.pending_q.put({"type": "confirm_flipped",
                                    "title": p.get("title", "触发检查"),
                                    "cards": infos, "src_title": "触发检查"})
        elif kind == "damage":
            # 伤害序列确认：翻牌卡转回本地 Card 对象（弹窗按 card_id 显示卡图）
            self._net_pend = (seq, kind, None)
            objs = []
            for cd in (p.get("cards") or []):
                c = _cards.get(cd.get("cid", ""))
                if c is not None:
                    objs.append(c)
            info = {"n": p.get("n", 0), "source_name": p.get("source_name", "？"),
                    "source_kind": p.get("source_kind", "攻击"),
                    "canceled": p.get("canceled", False),
                    "level_up": p.get("level_up", False),
                    "victim_name": p.get("victim_name", ""),
                    "seq": p.get("seq", 0),
                    "cards": objs}
            self.app.pending_q.put({"type": "damage", "info": info,
                                    "src_title": "伤害序列"})
        else:
            # 未知请求：记录日志并回空响应（防止服务器永久等待卡死）
            self._net_log(f"[联机异常] 收到未处理请求 kind={kind} seq={seq}")
            self._net_resp(seq, {})

    def _net_mirror(self):
        """最新投影 -> 镜像 (game, me, opp)。"""
        from ws import netmirror
        return netmirror.mirror_game(self.net_snap or {}, self.net_side, _cards)

    def _net_main_pending(self, g, me_pl):
        """构造本地主阶段 pending（点击手牌出牌 / 点己方角色移动或使用能力）。"""
        hand = [self.app.card_info(c) for c in me_pl.hand]
        stage = self.app.stage_info(me_pl)
        acts = []
        for pos in range(5):
            ci = me_pl.stage.get(pos)
            if ci is not None:
                act_idx = 0
                for ab in ci.card.abilities:
                    if ab.kind == "act":
                        acts.append({"pos": pos, "idx": act_idx,
                                     "name": ci.card.name,
                                     "text": (ab.text or ab.trigger or "")[:120]})
                        act_idx += 1
        self.app.pending_q.put({"type": "main", "hand": hand, "stage": stage,
                                "acts": acts})

    def _net_show_flipped(self, title, cards):
        """展示翻开卡（本地样式弹窗，不阻塞）。"""
        from ws import netmirror
        from ws.tkui import TkHumanController
        g, me, opp = self._net_mirror()
        cis = []
        for cd in cards:
            ci = netmirror.mirror_card(cd, me, _cards)
            if ci is not None:
                cis.append(ci)
        if cis:
            try:
                TkHumanController(self.app, me).show_flipped(title, cis)
            except Exception:
                pass

    def _net_show_event_queue(self, m):
        """联机事件处理队列弹窗（非阻塞展示）：显示双方效果详情，
        等待处理的项标记「等待中」；处理完自动关闭/刷新。"""
        evs = m.get("events") or []
        done = int(m.get("done", 0))
        total = int(m.get("total", 0))
        turn = m.get("turn", "")
        # 队列处理完毕：关闭弹窗
        if not evs and done >= total:
            try:
                if getattr(self, "_eq_win", None) is not None:
                    if self._eq_win.winfo_exists():
                        self._eq_win.destroy()
            except Exception:
                pass
            self._eq_win = None
            return
        try:
            from ws.tkui import SZ
        except Exception:
            SZ = lambda v: v
        if getattr(self, "_eq_win", None) is None:
            win = tk.Toplevel(self.app.root)
            win.title("效果处理队列")
            win.configure(bg="#1a1d24")
            try:
                win.attributes("-topmost", self.app._topmost_val())
                win.transient(self.app.root)
            except Exception:
                pass
            frame = tk.Frame(win, bg="#1a1d24", padx=12, pady=8)
            frame.pack(fill="both", expand=True)
            self._eq_title = tk.Label(frame, text="", bg="#1a1d24", fg="#e8c35a",
                                      font=("Microsoft YaHei", max(SZ(11), 7), "bold"))
            self._eq_title.pack(pady=(0, 4))
            self._eq_list = tk.Frame(frame, bg="#1a1d24")
            self._eq_list.pack(fill="both", expand=True)
            self._eq_win = win
        # 刷新列表
        for w in self._eq_list.winfo_children():
            w.destroy()
        self._eq_title.configure(
            text=f"效果处理队列（已处理 {done}/{total}）· 回合玩家：{turn}")
        if not evs:
            tk.Label(self._eq_list, text="（队列处理中…）", bg="#1a1d24",
                     fg="#9aa0ad", font=("Microsoft YaHei", max(SZ(9), 6))).pack(anchor="w")
        for ev in evs:
            side_txt = "我方" if ev.get("side") == self.net_side else "对方"
            color = "#e8c35a" if ev.get("side") == self.net_side else "#7fb3e8"
            row = tk.Frame(self._eq_list, bg="#1a1d24")
            row.pack(anchor="w", fill="x", pady=1)
            tk.Label(row, text=f"[{side_txt}] {ev.get('player', '')} - "
                               f"{ev.get('card', '')}", bg="#1a1d24", fg=color,
                     font=("Microsoft YaHei", max(SZ(10), 6), "bold")).pack(side="left")
            if ev.get("label"):
                tk.Label(row, text=f"：{ev.get('label', '')}", bg="#1a1d24",
                         fg="#9aa0ad", font=("Microsoft YaHei", max(SZ(9), 6))).pack(side="left")
            tk.Label(row, text="  ⏳等待中", bg="#1a1d24", fg="#ff8787",
                     font=("Microsoft YaHei", max(SZ(9), 6), "bold")).pack(side="left")
        # 定位到主窗口中心（跟随副屏）
        try:
            win = self._eq_win
            win.update_idletasks()
            self.app._place_centered(win, max(win.winfo_reqwidth(), 360),
                                     max(win.winfo_reqheight(), 120))
        except Exception:
            pass

    def _net_consume_result(self, r):
        """本地弹窗结果 -> 网络 resp / op。"""
        if self._net_pend is None:
            return
        seq, kind, mapping = self._net_pend
        if kind == "main":
            self._net_consume_main(r)
            return
        if kind == "choose_cards":
            idxs = [i for i in (r if isinstance(r, (list, tuple)) else [])
                    if isinstance(i, int)]
            nids = [mapping[i]["nid"] for i in idxs if 0 <= i < len(mapping)]
            self._net_pend = None
            self._net_resp(seq, {"nids": nids})
        elif kind == "ask_yes_no":
            self._net_pend = None
            self._net_resp(seq, {"yes": bool(r)})
        elif kind == "choose_option":
            self._net_pend = None
            self._net_resp(seq, {"idx": int(r) if isinstance(r, int) else 0})
        elif kind == "choose_trait":
            traits = mapping or []
            idx = int(r) if isinstance(r, int) and 0 <= int(r) < len(traits) else 0
            self._net_pend = None
            self._net_resp(seq, {"trait": traits[idx] if traits else ""})
        elif kind == "reorder_cards":
            idxs = [i for i in (r if isinstance(r, (list, tuple)) else [])
                    if isinstance(i, int)]
            nids = [mapping[i]["nid"] for i in idxs if 0 <= i < len(mapping)]
            for cd in mapping:
                if cd["nid"] not in nids:
                    nids.append(cd["nid"])
            self._net_pend = None
            self._net_resp(seq, {"nids": nids})
        elif kind == "choose_open_position":
            self._net_pend = None
            self._net_resp(seq, {"pos": int(r) if isinstance(r, int) else -1})
        elif kind == "choose_number":
            self._net_pend = None
            self._net_resp(seq, {"n": int(r) if isinstance(r, int) else 0})
        elif kind == "mulligan":
            idxs = [i for i in (r if isinstance(r, (list, tuple)) else [])
                    if isinstance(i, int)]
            self._net_pend = None
            self._net_resp(seq, {"swap": idxs})
        elif kind == "levelup":
            if isinstance(r, (list, tuple)):
                r = r[0] if r else None
            self._net_pend = None
            self._net_resp(seq, {"idx": int(r) if isinstance(r, int) else 0})
        elif kind == "discard":
            idxs = [i for i in (r if isinstance(r, (list, tuple)) else [])
                    if isinstance(i, int)]
            self._net_pend = None
            self._net_resp(seq, {"idxs": idxs})
        elif kind == "ask_number":
            self._net_pend = None
            self._net_resp(seq, {"n": int(r) if isinstance(r, int) else 0})
        elif kind == "choose_encore_event":
            self._net_pend = None
            self._net_resp(seq, {"idx": int(r) if isinstance(r, int) else -1})
        elif kind == "exchange":
            self._net_pend = None
            if isinstance(r, dict):
                self._net_resp(seq, {"deck": [int(x) for x in (r.get("deck") or [])
                                              if isinstance(x, int)],
                                      "hand": [int(x) for x in (r.get("hand") or [])
                                               if isinstance(x, int)]})
            else:
                self._net_resp(seq, {"deck": [], "hand": []})
        elif kind == "choose_order":
            self._net_pend = None
            if isinstance(r, (list, tuple)):
                self._net_resp(seq, {"order": [int(x) for x in r if isinstance(x, int)]})
            else:
                self._net_resp(seq, {"order": []})
        elif kind == "reveal_up_to":
            self._net_pend = None
            self._net_resp(seq, {"k": int(r) if isinstance(r, int) else -1})
        elif kind == "clock":
            if isinstance(r, (list, tuple)):
                r = r[0] if r else None
            self._net_pend = None
            if isinstance(r, int):
                self._net_resp(seq, {"yes": True, "idx": r})
            else:
                self._net_resp(seq, {"yes": False, "idx": 0})
        elif kind == "climax":
            if isinstance(r, (list, tuple)):
                r = r[0] if r else None
            self._net_pend = None
            self._net_resp(seq, {"idx": int(r) if isinstance(r, int) else -1})
        elif kind == "attack":
            self._net_pend = None
            if isinstance(r, dict):
                self._net_resp(seq, {"pos": int(r.get("pos", -1)),
                                     "type": r.get("type", "direct")})
            else:
                self._net_resp(seq, {"pos": -1, "type": "direct"})
        elif kind == "encore":
            self._net_pend = None
            self._net_resp(seq, {"yes": bool(r)})
        elif kind == "counter":
            self._net_pend = None
            self._net_resp(seq, {"yes": r is not None})
        elif kind == "confirm_flipped":
            # 触发检查翻牌确认（弹窗交付 [0]）
            self._net_pend = None
            self._net_resp(seq, {"ok": True})
        elif kind == "damage":
            # 伤害翻牌确认（弹窗交付 [0]）：确认即可，结果无实际用途
            self._net_pend = None
            self._net_resp(seq, {"ok": True})
        # 效果类请求完成：若主阶段仍在进行（op 流），恢复主阶段 pend——
        # 否则后续主阶段操作结果被「_net_pend is None」丢弃，op 永不发出，
        # 服务器 wait_op 无限等待（效果执行完毕后卡住）
        if kind != "main":
            mp = getattr(self, "_net_main_pend", None)
            if getattr(self, "net_main", False) and mp is not None:
                self._net_pend = mp
                # 同步恢复主阶段交互面板：效果弹窗刚被消费，pending 里没有
                # 新的 main 弹窗，玩家看不到主阶段 UI 也不会发 op -> 服务器
                # wait_op 卡死（真实双客户端卡死根因）
                try:
                    g, me, _opp = self._net_mirror()
                    self._net_main_pending(g, me)
                except Exception:
                    pass

    def _net_consume_main(self, r):
        """本地主阶段交互结果（action）-> op 指令；结束后重新进入主阶段。"""
        if not isinstance(r, dict):
            return
        a = r.get("action")
        seq, _kind, _m = self._net_pend
        if a == "end":
            self._net_pend = None
            self.net_main = False
            self._net_op({"kind": "end"})
            return
        if a == "play":
            self._net_op({"kind": "play", "hand_idx": int(r.get("hand", -1)),
                          "pos": int(r.get("pos", -1))})
        elif a == "event":
            self._net_op({"kind": "event", "hand_idx": int(r.get("hand", -1))})
        elif a == "act":
            self._net_op({"kind": "act", "pos": int(r.get("pos", -1)),
                          "ab": int(r.get("idx", -1))})
        elif a == "move":
            frm = int(r.get("from", -1))
            to = int(r.get("to", -1))
            self._net_op({"kind": "move", "frm": frm, "to": to})
            # 乐观预演：移动/换位是确定性操作（服务器端同样无条件交换），
            # 本地立即按镜像换位渲染并重建主阶面板——消除隧道往返的感知延迟
            # （否则每次移动要等 snap 返回才动，远端 RTT 下约 1s）。服务器
            # snap 到达后 _net_flush_snap 以权威状态渲染对齐。
            if 0 <= frm <= 4 and 0 <= to <= 4:
                try:
                    g, me, _opp = self._net_mirror()
                    if me.stage.get(frm) is not None:
                        me.stage[frm], me.stage[to] = me.stage[to], me.stage[frm]
                        self.app.render(
                            g, me, _opp, self.net_logs[-1200:],
                            (g.turn_player.name if g.turn_player else ""),
                            False, None)
                        self._net_main_pending(g, me)
                except Exception:
                    pass
            return
        # 操作发出后立即按最新快照刷新棋盘（不等服务器下一帧 snap，
        # 信息栏/舞台状态即时更新；服务器广播到达后再对齐权威状态）
        try:
            if self.net_snap:
                self._net_render_board(self.net_snap)
        except Exception:
            pass
        # 重新进入主阶段交互（基于服务器最新快照）
        g, me, _opp = self._net_mirror()
        self._net_main_pending(g, me)

    def _net_resp(self, seq, payload):
        if self.net is not None and seq is not None:
            self.net.send(P.msg_resp(seq, payload))

    def _net_op(self, action):
        if self.net is not None and self.net_room:
            self.net.send(P.msg_op(self.net_room, action))

    # ---------------- 联机日志 ----------------
    def _net_log(self, msg):
        self.net_logs.append(str(msg))
        if len(self.net_logs) > 2400:
            self.net_logs = self.net_logs[-2400:]

    def _open_ai_editor(self, resume_profile=None, resume_state=None):
        from ws.tkui import AIProfileEditor
        self._stop_session()
        self.session = None          # 离开对局界面
        self._last_version = -1
        self._ui_state = "editor"    # 缩放重建保护：与卡组编辑一致（最大化不重建/不跳主页）
        self.app._clear_layout()

        def on_close():
            self._show_start()

        def rec(editor, combo_idx):
            self._combo_recorder(editor, combo_idx)

        def repl(editor, combo_idx):
            self._ai_replay(editor, combo_idx)

        ed = AIProfileEditor(self.app, _cards, _decks, on_close=on_close,
                             recorder=rec, replayer=repl)
        # 供「缩放重建」判断：编辑器开着时不能重建主界面（会把它销毁）
        self._ai_editor = ed
        if resume_profile is not None:
            ed.profile = resume_profile
            ed.name_var.set(resume_profile.name)
            if resume_profile.deck_name in _decks:
                ed.deck_var.set(resume_profile.deck_name)
                ed._load_deck()
            ed._refresh_strategy_view()
        if resume_state is not None:
            # 恢复录制/复现前的下拉栏选择
            try:
                ed.lv_var.set(resume_state.get("lv", "0"))
                ed._on_level_pick()
                ed.round_var.set(resume_state.get("round", "其他回合"))
                ed.phase_var.set(resume_state.get("phase", "整级通用"))
                ed._on_phase_pick()
                ed.op_var.set(resume_state.get("op", "通用"))
                ed._on_op_pick()
                ed._switch_combo_mode(True)
                ed._cur_combo = resume_state.get("combo", 0)
                ed._refresh_strategy_view()
            except Exception:
                pass

    def _combo_recorder(self, editor, combo_idx):
        """录制 Combo 操作：按当前下拉条件（等级/阶段/操作类型/组合）构造对局，
        从我方主要阶段开始，手牌含组合卡；玩家操作，点「结束主阶段」结束录制。"""
        deck1 = editor.profile.deck_name
        if not deck1 or deck1 not in _decks:
            editor._status.configure(text="请先载入卡组")
            return
        names = list(_decks.keys())
        d2 = names[0] if names else deck1
        # 读取当前下拉条件
        try:
            lv = int(editor.lv_var.get())
        except Exception:
            lv = 0
        combo = editor.profile.combos[combo_idx] if editor.profile.combos else []
        combo_ids = []
        for nm in combo:
            for cid, card in _cards.items():
                if getattr(card, "name", "") == nm:
                    combo_ids.append(cid)
                    break
        # 记录编辑器下拉状态（录制结束返回时恢复）
        self._editor_state = {"lv": editor.lv_var.get(), "phase": editor.phase_var.get(),
                              "op": editor.op_var.get(), "round": editor.round_var.get(),
                              "combo": combo_idx}
        # 记录组合对应的下拉条件（切换组合/加载配置时自动恢复）
        try:
            while len(editor.profile.combo_conds) <= combo_idx:
                editor.profile.combo_conds.append(None)
            editor.profile.combo_conds[combo_idx] = {
                "lv": str(lv),
                "phase": editor.phase_var.get(),
                "op": editor.op_var.get(),
                "round": editor.round_var.get(),
            }
        except Exception:
            pass
        try:
            editor._status.configure(
                text=f"录制中（等级{lv}·主要阶段·手牌含组合卡）：请按演示操作，点「结束主阶段」完成录制")
        except Exception:
            pass
        self._build_game_layout()
        self.app._log_shown = 0   # 强制录制对局日志全量渲染
        setup = {"level": lv, "combo_ids": combo_ids}
        self.session = TkSession("1", deck1, d2, self.app, record_setup=setup)
        ops: list = []
        # 直接设置录制钩子（TkHumanController._record 会调用它；勿用 hasattr 判断，
        # 实例没有显式 _record_hook 属性）
        self.session.c1._record_hook = lambda op: self._on_record_op(editor, ops, op)
        self._recording = {"editor": editor, "combo_idx": combo_idx, "ops": ops}
        self.session._thread = threading.Thread(target=self.session.run, daemon=True)
        self.session._thread.start()
        self._last_version = -1

    def _on_record_op(self, editor, ops, op):
        ops.append(op)
        try:
            editor._status.configure(text=f"已记录 {len(ops)} 步：{op.get('op', '')}")
        except Exception:
            pass

    def _ai_replay(self, editor, combo_idx):
        """AI 复现：进入与录制时条件一致的对局，AI 按录制操作序列慢速执行，
        执行完毕后返回编辑器（保留下拉状态）。"""
        deck1 = editor.profile.deck_name
        if not deck1 or deck1 not in _decks:
            editor._status.configure(text="请先载入卡组")
            return
        ops = editor.profile.materialize_ops(combo_idx, _cards)
        if not ops:
            editor._status.configure(text="该组合无操作序列（请先录制，或等效组合需基于已录制的组合）")
            return
        names = list(_decks.keys())
        d2 = names[0] if names else deck1
        try:
            lv = int(editor.lv_var.get())
        except Exception:
            lv = 0
        combo = editor.profile.combos[combo_idx] if editor.profile.combos else []
        combo_ids = []
        for nm in combo:
            for cid, card in _cards.items():
                if getattr(card, "name", "") == nm:
                    combo_ids.append(cid)
                    break
        self._editor_state = {"lv": editor.lv_var.get(), "phase": editor.phase_var.get(),
                              "op": editor.op_var.get(), "round": editor.round_var.get(),
                              "combo": combo_idx}
        try:
            editor._status.configure(
                text=f"AI 复现中（等级{lv}·慢速执行 {len(ops)} 步操作），完成后自动返回")
        except Exception:
            pass
        self._build_game_layout()
        self.app._log_shown = 0
        setup = {"level": lv, "combo_ids": combo_ids}
        self.session = TkSession("2", deck1, d2, self.app, record_setup=setup)
        # 我方替换为复现控制器（按录制序列执行，慢速）
        rc = ReplayController(ops, step_delay=1.0)
        rc._session = self.session
        self.session.c1 = rc
        self.session.game.controller_p1 = rc
        self.session.game._current_controller = rc
        self.session.game._flush_events = lambda: None
        self._replaying = {"editor": editor, "combo_idx": combo_idx}
        self.session._thread = threading.Thread(target=self.session.run, daemon=True)
        self.session._thread.start()
        self._last_version = -1

    def _editor_open(self) -> bool:
        """卡组/策略编辑器是否还开着。

        缩放重建会走 _clear_layout() 销毁全部控件，把编辑器连同未保存的编辑一起
        干掉。_ui_state 之外再兜一层：即使别的路径改了 _ui_state，只要控件还活着
        就不重建。
        """
        for attr in ("_deck_editor", "_ai_editor"):
            ed = getattr(self, attr, None)
            if ed is None:
                continue
            for wattr in ("editor", "frame", "win"):
                w = getattr(ed, wattr, None)
                if w is None:
                    continue
                try:
                    if w.winfo_exists():
                        return True
                except Exception:
                    pass
        return False

    def _open_editor(self):
        from ws.tkui import DeckEditor
        self._stop_session()
        self.session = None          # 离开对局界面
        self._last_version = -1
        self._ui_state = "editor"   # 缩放重建保护：编辑器不整体重建
        self.app._clear_layout()
        global _decks

        def on_close():
            global _decks
            # [R641] 计时打点（`WS_UI_TIMING=1` 时开启）：定位"返回主界面约 1 秒"的具体来源。
            import os as _os, sys as _sys, time as _t
            _dbg = _os.environ.get("WS_UI_TIMING") == "1"
            _t0 = _t.perf_counter()
            _decks = collect_decks(_cards)
            if _dbg:
                _t1 = _t.perf_counter()
                print("[UI-TIMING] collect_decks     %.3fs" % (_t1 - _t0),
                      file=_sys.stderr, flush=True)
            else:
                _t1 = _t0
            self._show_start()
            if _dbg:
                print("[UI-TIMING] on_close total    %.3fs" % (_t.perf_counter() - _t0),
                      file=_sys.stderr, flush=True)

        # [R642] 优先**复用**上次隐藏的编辑器（返回时只是 `pack_forget`，未销毁）
        #   —— 省掉 `_clear_layout` 的 0.482s 与整轮重建/卡图解码。
        _old = getattr(self, "_deck_editor", None)
        if _old is not None:
            try:
                if _old._resume():
                    return
            except Exception:
                pass
            self._deck_editor = None
        self._deck_editor = DeckEditor(self.app, _cards, CUSTOM_DECK_DIR,
                                        on_close=on_close)

    # ------------------------------------------------------------------ tick (render loop)
    def _tick(self):
        try:
            done = self.session is not None and getattr(self.session, "done", False)
            if done:
                state = getattr(self, "_editor_state", None)
                rec = getattr(self, "_recording", None)
                rep = getattr(self, "_replaying", None)
                if rec is not None:
                    # 录制对局结束：保存操作序列并回到编辑器
                    self._recording = None
                    editor = rec["editor"]
                    combo_idx = rec["combo_idx"]
                    ops = rec["ops"]
                    while len(editor.profile.combo_ops) <= combo_idx:
                        editor.profile.combo_ops.append([])
                    editor.profile.combo_ops[combo_idx] = list(ops)
                    self._open_ai_editor(resume_profile=editor.profile,
                                         resume_state=state)
                    try:
                        cnum = editor.profile.combo_nums[combo_idx] \
                            if combo_idx < len(editor.profile.combo_nums) else combo_idx + 1
                        self.app._status.configure(
                            text=f"已保存 {len(ops)} 步操作到组合 {cnum}（已录制）")
                    except Exception:
                        pass
                    self.app.root.after(120, self._tick)
                    return
                if rep is not None:
                    # AI 复现结束：返回编辑器（保留下拉状态）
                    self._replaying = None
                    editor = rep["editor"]
                    combo_idx = rep["combo_idx"]
                    self._open_ai_editor(resume_profile=editor.profile,
                                         resume_state=state)
                    try:
                        cnum = editor.profile.combo_nums[combo_idx] \
                            if combo_idx < len(editor.profile.combo_nums) else combo_idx + 1
                        self.app._status.configure(
                            text=f"AI 复现完成（组合 {cnum}）")
                    except Exception:
                        pass
                    self.app.root.after(120, self._tick)
                    return
            if done:
                # 本地对局结束：启用「重开」（对局中禁用防误触）
                self.app.set_restart_enabled(True)
            if self.session is not None:
                snap = self.session.snapshot()
                if snap["version"] != self._last_version:
                    self._last_version = snap["version"]
                    # 仅在对局布局（my_title 存在）时渲染；主菜单/编辑器布局下
                    # 旧 session 已停止，跳过渲染避免引用已销毁的 widget
                    if getattr(self.app, "my_title", None) is not None:
                        self._render(snap)
        except Exception:
            import traceback
            traceback.print_exc()
        self.app.root.after(120, self._tick)

    def _render(self, snap):
        app = self.app
        g = self.session.game
        me = g.players[0] if self.session.mode == "1" else None
        opp = g.players[1]
        app.render(g, me, opp, snap["logs"], g.turn_player.name if g else "",
                   snap["done"], snap["winner"])

    def run(self):
        self.app.root.mainloop()


def main():
    # 防闪退加固：pythonw / 隐藏控制台（ShowWindow(GetConsoleWindow(), 0)）下
    # 未捕获异常的 traceback 不可见，用户看到的是"程序直接消失"。挂全局钩子
    # 把主线程/tkinter 回调/后台线程的异常写入 jp_data/crash_log.txt 留证据，
    # 且回调异常不再中断主循环。
    _install_crash_guard()
    # 启动后隐藏控制台窗口（仅保留 GUI 窗口；pythonw 启动时无控制台，调用无害）
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.ShowWindow(
                ctypes.windll.kernel32.GetConsoleWindow(), 0)
        except Exception:
            pass
    print("正在加载卡牌数据…")
    # 命令行直连联机：python ws_client.py --net [--host 127.0.0.1:57321] [--name 玩家] [--join P1]
    import argparse
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--net", action="store_true")
    ap.add_argument("--host", default="127.0.0.1:57321")
    ap.add_argument("--name", default="玩家")
    ap.add_argument("--join", default=None)
    a = ap.parse_args()

    # ---- 启动进度窗：卡池/元数据/卡图索引在后台线程加载，主线程刷新进度条 ----
    # （tkinter 只能在主线程建窗，故后台线程只做数据加载）
    from ws.startup_progress import StartupProgress

    root = tk.Tk()
    root.withdraw()          # 主窗口先隐藏，进度窗为独立 Toplevel
    sp = StartupProgress(root)
    state: dict = {"done": False, "err": None, "img": None}

    def _load_worker():
        try:
            load_data(progress=sp.update)
            idx = CardImageIndex()
            roots = []
            jp_img = app_path("jp_img")
            if os.path.isdir(jp_img):
                roots.append(jp_img)
            roots.append(CARDS_ROOT)
            if os.path.isdir(CN_CARDS_ROOT):
                roots.append(CN_CARDS_ROOT)
            idx._roots = roots

            def _ip(frac, note=""):
                sp.update("正在建立卡图索引…",
                          0.84 + 0.15 * max(0.0, min(1.0, frac)), note)

            sp.update("正在建立卡图索引…", 0.84, "扫描卡图目录（有缓存时很快）")
            idx.load(roots=roots, progress=_ip)
            state["img"] = idx
        except BaseException as e:      # 含 SystemExit/KeyboardInterrupt：也要关进度窗
            state["err"] = e
        finally:
            # 卡池 / 卡图索引关键路径结束：放行后台 jp 解析状态计算
            release_startup_gate()
            state["done"] = True
            sp.update("加载完成", 1.0, "")

    threading.Thread(target=_load_worker, daemon=True).start()

    def _poll():
        sp.pump()
        if not state["done"]:
            root.after(50, _poll)
            return
        sp.close()
        if state["err"] is not None:
            root.deiconify()
            try:
                messagebox.showerror("启动失败", "加载卡池数据时出错：\n%r" % (state["err"],))
            except Exception:
                pass
            try:
                root.destroy()
            except Exception:
                pass
            return
        # 显示主窗口后构造界面（窗口已映射，布局测量正常；不在此处设尺寸，
        # 保持既有布局/缩放行为）
        root.deiconify()
        client = Client(root=root, preloaded=state["img"])
        # 预热卡组编辑器的系列名缓存：首次点「卡组编辑」要扫本地数据目录
        # 构建 CN/EN 系列名映射（0.85s，纯磁盘+dict 构建）。放在开始页渲染
        # 完成后的后台线程里做，用户点击时零等待（扫描失败不影响主流程）。
        def _warm_editor_caches():
            try:
                from ws.tkui import DeckEditor
                DeckEditor._load_series_names()
            except Exception:
                pass

        def _start_warm():
            try:
                threading.Thread(target=_warm_editor_caches, daemon=True).start()
            except Exception:
                pass

        try:
            root.after(900, _start_warm)
        except Exception:
            _start_warm()
        # 布局稳定（开始页渲染完成）后再居中：按稳定尺寸定位到屏幕正中。
        # 多次调用（幂等）：尺寸可能随后续布局/缩放再变化，最后一次调用保证位置正确。
        try:
            for _delay in (200, 600, 1500, 3000):
                root.after(_delay, client.app.center_root)
        except Exception:
            pass
        if a.net:
            client._open_net()
            client.net_host_var.set(a.host)
            client.net_name_var.set(a.name)
            if a.join:
                client.net_room_var.set(a.join)
                client._net_join(True)
            else:
                client._net_join(False)
        client.run()

    root.after(50, _poll)
    root.mainloop()


def _install_crash_guard():
    """全局崩溃捕获 → jp_data/crash_log.txt。

    覆盖三类异常源：① 主线程未捕获（sys.excepthook）；② tkinter 回调
    （root.report_callback_exception，after/事件回调抛异常时 tk 只静默打印，
    无控制台时不可见）；③ 后台线程（threading.excepthook，Python 3.8+）。
    另启用 faulthandler：GDI+/Tcl 等原生层崩溃（闪退无 traceback 的另一大
    来源）也会 dump 调用栈到 crash_log。写入位置与 update_log.txt 相同
    目录（jp_data/）。"""
    import traceback as _tb
    import datetime as _dt
    import threading as _th
    try:
        from ws.jp_import import _JP_DATA_DIR as _d
        _crash_path = os.path.join(_d, "crash_log.txt")
    except Exception:
        _crash_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "crash_log.txt")
    try:   # 原生层崩溃（访问违规等）dump 调用栈
        import faulthandler
        faulthandler.enable(file=open(_crash_path, "a", encoding="utf-8",
                                      buffering=1))
    except Exception:
        pass

    def _log_crash(tp, val, tb):
        try:
            with open(_crash_path, "a", encoding="utf-8") as _f:
                _f.write("%s 未捕获异常(%s):\n%s\n" % (
                    _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    getattr(tp, "__name__", tp),
                    "".join(_tb.format_exception(tp, val, tb))))
        except Exception:
            pass

    try:   # 主线程未捕获异常（进程退出前留痕）
        _prev = sys.excepthook
        def _hook(tp, val, tb):
            _log_crash(tp, val, tb)
            try:
                _prev(tp, val, tb)
            except Exception:
                pass
        sys.excepthook = _hook
    except Exception:
        pass
    try:   # tkinter 回调异常（after/事件回调）：记录且不打断主循环
        import tkinter as _tk
        _tk.Tk.report_callback_exception = (
            lambda self, tp, val, tb: _log_crash(tp, val, tb))
    except Exception:
        pass
    try:   # 后台线程异常（Python 3.8+）
        _th.excepthook = lambda args: _log_crash(
            args.exc_type, args.exc_value, args.exc_traceback)
    except Exception:
        pass


if __name__ == "__main__":
    main()
