# -*- coding: utf-8 -*-
"""[M1] 无头卡池层：**不依赖 tkinter** 的装载 / 合并 / 卡组扫描。

## 为什么单独一层

桌面客户端入口 `ws_client.py` 顶部就 `import tkinter`（第 16-17 行），手机上**根本无法 import**；
可「读 `jp_data` → 建卡池 → 扫 `decks/`」这段是纯数据逻辑。本模块把它独立出来：

* **Android 端**（Chaquopy 内嵌 CPython）直接 `from ws import pool`，不碰任何 UI 模块；
* **桌面端**复用同一份实现（`ws_client.py` 里的 `_src_key`/`_card_kind`/`_en_has_kinds`/
  `collect_decks` 改成转调这里），避免两边语义漂移；
* 无头脚本（自对弈 / 回归 / M0 冒烟）可用。

## 依赖纪律（手机端硬要求）

只依赖 **标准库** 与 `ws` 包内纯数据模块（`ws.parser`）；`ws.jp_import`（官网数据装载）
**延迟 import**，这样本模块自身轻量且不会有循环依赖。数据根一律走
`ws.app_path()` / `ws.app_root()`（Android 上先设 `WS_DATA_ROOT=<应用目录>`，
见 `mobile/README.md`）。

## 范围（用户 2026-09-27 口径）

* 手机端**只用 JP 池**：卡数据与卡图都由用户在 App 内走**官网下载**路径获得
  （`ws.jp_fetch` + `ws.jp_import.download_images`），**不导入 EN/CN**。
* 因此 `load()` 默认 `local=False`；`load_local()`（EN/CN 扫描）保留仅供**桌面端等价性校验**，
  手机端不调用它。
* 手机端**不含** AI 编辑 / AI 模拟控制台（`ws_lab.py`、`tools/llm_*`、`ai_profiles` 那套是桌面开发工具）；
  对战只用引擎自带的启发式 `ws.ai.AIController`。
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from . import app_path, load_data_paths
from .parser import MacroLibrary, parse_card_data, parse_deck_file

__all__ = [
    "card_kind", "src_key", "en_has_kinds", "collect_decks", "load_series_source",
    "load_jp", "load_local", "merge", "load", "Pool",
]

_TD_RX = re.compile(r"-T\d+")
#: 卡组收录门槛（与桌面端 `ws_client.collect_decks` 完全一致）
DECK_MIN = 40


# ---------------------------------------------------------------- 纯函数
def card_kind(cid: str) -> str:
    """按卡号判断种类：`-T` 编号 → 预组 `'td'`，否则主系列 `'main'`。"""
    return "td" if _TD_RX.search(cid or "") else "main"


def src_key(prefix: str, kind: str = "main") -> str:
    """数据源选择键：`'{前缀}|{kind}'`（kind 统一小写）。"""
    return "%s|%s" % ((prefix or "").upper(), (kind or "main").strip().lower())


def en_has_kinds(cards_en) -> set:
    """本地 EN/CN 数据中实际存在的 `(前缀, kind)` 集合（供 en 源回退判定）。"""
    out = set()
    for cid in (cards_en or {}):
        if "-" in cid:
            out.add((cid.split("-", 1)[0].upper(), card_kind(cid)))
    return out


def collect_decks(cards, official_dir: str = "", custom_dir: Optional[str] = None,
                  csm_deck: str = "") -> Dict[str, List[str]]:
    """扫描卡组目录 → `{显示名: [卡号…]}`。

    与桌面端 `ws_client.collect_decks` 同口径（同一套前缀标签与门槛）：
    官方库 `DefaultDecks/*.txt`、`AI_CSM.txt`、以及自定义卡组目录
    （自定义目录默认 `app_path('decks')`；≥40 张算正常，不足但非空也收录并标注）。
    """
    if custom_dir is None:
        custom_dir = app_path("decks")
    decks: Dict[str, List[str]] = {}
    if official_dir and os.path.isdir(official_dir):
        for f in sorted(os.listdir(official_dir)):
            if f.endswith(".txt"):
                ids = parse_deck_file(os.path.join(official_dir, f))
                valid = [i for i in ids if i in cards]
                if len(valid) >= DECK_MIN:
                    decks["【官方库】" + f] = valid
    if csm_deck and os.path.isfile(csm_deck):
        ids = parse_deck_file(csm_deck)
        valid = [i for i in ids if i in cards]
        if len(valid) >= DECK_MIN:
            decks["【电锯人】AI_CSM.txt"] = valid
    if custom_dir and os.path.isdir(custom_dir):
        for f in sorted(os.listdir(custom_dir)):
            if f.endswith(".txt"):
                ids = parse_deck_file(os.path.join(custom_dir, f))
                valid = [i for i in ids if i in cards]
                if len(valid) >= DECK_MIN:
                    decks["【自定义】" + f] = valid
                elif valid:
                    decks["【自定义·不足】" + f] = valid
    return decks


# ---------------------------------------------------------------- 数据源 / 装载
def load_series_source() -> Dict[str, str]:
    """读 `jp_data/series_source.json`（系列→数据源选择，如 `IMC/W41|main: en`）。"""
    try:
        with open(app_path("jp_data", "series_source.json"), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def load_jp(progress: Optional[Callable[[int, int], None]] = None) -> Dict:
    """官网 jp 卡池（`jp_data/*.json` → `Card`）。延迟 import `ws.jp_import`。"""
    try:
        from .jp_import import load_jp_cards
    except Exception:
        return {}
    try:
        return load_jp_cards(progress=progress) or {}
    except Exception:
        return {}


def _carddata_files(root: str) -> List[str]:
    out: List[str] = []
    if not root or not os.path.isdir(root):
        return out
    for dirpath, _dirs, names in os.walk(root):
        for n in names:
            if n.lower() == "carddata.txt":
                out.append(os.path.join(dirpath, n))
    return sorted(out)


def load_local(progress: Optional[Callable[[float, str], None]] = None) -> Dict:
    """本地 EN/CN 卡池：`data_paths.json:en_cards` 目录 + `ws_data/`（一键导入落盘处）。

    只做「扫目录 + 解析」，**不做**桌面端那套 pickle 分片缓存
    （那套留在 `ws_client._load_en_cards_cached`，属桌面启动优化）；
    手机端默认只有 jp 数据，本地 EN/CN 走 M2 的导入流程。
    """
    paths = load_data_paths()
    roots = [paths.get("en_cards") or paths.get("cn_cards") or "", app_path("ws_data")]
    lib = MacroLibrary()
    macro = paths.get("macro_lib") or ""
    try:
        if macro and os.path.isfile(macro):
            lib.load_file(macro)
    except Exception:
        pass
    files: List[str] = []
    for r in roots:
        for p in _carddata_files(r):
            if p not in files:
                files.append(p)
    cards: Dict = {}
    for i, p in enumerate(files, 1):
        try:
            cards.update(parse_card_data(p, lib))
        except Exception:
            pass
        if progress is not None:
            try:
                progress(i / max(1, len(files)), os.path.basename(os.path.dirname(p)))
            except Exception:
                pass
    return cards


def merge(cards_en: Dict, cards_jp: Dict, series_source: Optional[Dict[str, str]] = None) -> Dict:
    """按数据源选择合并（与桌面 `ws_client.rebuild_cards` 同口径）：

    先铺 EN/CN 全量，再按 `(前缀, kind)` 粒度用 jp 覆盖（默认 jp 优先）；
    记录为 `en` 但本地 EN/CN 完全没有该 `(前缀, kind)` 时**回退 jp**，避免整个卡盒凭空消失。
    """
    src = dict(series_source or {})
    out: Dict = {}
    out.update(cards_en or {})
    en_kinds = en_has_kinds(cards_en)
    for cid, c in (cards_jp or {}).items():
        prefix = cid.split("-", 1)[0].upper() if "-" in cid else ""
        kind = card_kind(cid)
        use_jp = src.get(src_key(prefix, kind), "jp") == "jp"
        if not use_jp and (prefix, kind) not in en_kinds:
            use_jp = True
        if use_jp:
            out[cid] = c
    return out


@dataclass
class Pool:
    """一次装载的结果（无头；字段命名与桌面端 `_cards` / `_cards_jp` / `_decks` 对应）。"""

    cards: Dict = field(default_factory=dict)        # 合并后卡池（引擎/UI 用这个）
    cards_jp: Dict = field(default_factory=dict)     # 官网 jp 数据源
    cards_en: Dict = field(default_factory=dict)     # 本地 EN/CN 数据源快照
    decks: Dict[str, List[str]] = field(default_factory=dict)
    series_source: Dict[str, str] = field(default_factory=dict)
    timing: Dict[str, float] = field(default_factory=dict)

    def card(self, cid: str):
        return self.cards.get(cid)

    def deck_instances(self, deck_ids: List[str]):
        """卡号 → `Card` 列表（跳过不在池中的），供 `Game(PlayerState(name, deck))`。"""
        return [self.cards[i] for i in (deck_ids or []) if i in self.cards]

    def summary(self) -> str:
        return ("卡池 %d 张（jp %d / 本地 %d）｜卡组 %d 副｜枚举 %.2fs"
                % (len(self.cards), len(self.cards_jp), len(self.cards_en),
                   len(self.decks), self.timing.get("total", 0.0)))


def load(jp: bool = True, local: bool = False, with_decks: bool = True,
         progress: Optional[Callable[[str, float, str], None]] = None) -> Pool:
    """无头装载：jp（手机端唯一数据源）＋可选本地 EN/CN（桌面用）→ 合并 → 扫卡组。

    `progress(stage, frac, note)` 可选（与桌面端回调同形，便于复用到 UI）。
    """
    def _p(frac: float, stage: str, note: str = "") -> None:
        if progress is None:
            return
        try:
            progress(stage, frac, note)
        except Exception:
            pass

    t0 = time.perf_counter()
    pool = Pool()
    t = time.perf_counter()
    if jp:
        _p(0.05, "正在加载日文卡池…", "jp_data/*.json")
        pool.cards_jp = load_jp(progress=lambda cur, tot: _p(
            0.05 + 0.45 * (cur / max(1, tot)), "正在加载日文卡池…",
            "%d/%d 系列文件" % (cur, tot)))
    pool.timing["jp"] = time.perf_counter() - t
    t = time.perf_counter()
    if local:
        _p(0.55, "正在加载本地卡池…", "ws_data / data_paths.en_cards")
        pool.cards_en = load_local(progress=lambda frac, note: _p(
            0.55 + 0.25 * frac, "正在加载本地卡池…", note))
    pool.timing["local"] = time.perf_counter() - t
    t = time.perf_counter()
    pool.series_source = load_series_source()
    pool.cards = merge(pool.cards_en, pool.cards_jp, pool.series_source)
    pool.timing["merge"] = time.perf_counter() - t
    t = time.perf_counter()
    if with_decks:
        paths = load_data_paths()
        cards_root = paths.get("en_cards") or paths.get("cn_cards") or ""
        game_root = (os.path.dirname(cards_root)
                     if cards_root and os.path.basename(cards_root).lower() == "cards" else "")
        pool.decks = collect_decks(
            pool.cards,
            official_dir=os.path.join(game_root, "DefaultDecks") if game_root else "",
            custom_dir=app_path("decks"),
            csm_deck=paths.get("csm_deck") or "")
    pool.timing["decks"] = time.perf_counter() - t
    pool.timing["total"] = time.perf_counter() - t0
    _p(0.90, "卡池就绪", pool.summary())
    return pool
