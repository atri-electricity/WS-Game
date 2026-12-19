# -*- coding: utf-8 -*-
"""Card image index: map card_id -> image file path from the 0.5.1.0 game data."""
from __future__ import annotations
import json
import os
import re
from typing import Dict, List, Optional

def _default_roots() -> List[str]:
    """从 data_paths.json / 数据根推导卡图目录（不内置任何本机绝对路径）。"""
    out: List[str] = []
    try:
        from . import app_path, load_data_paths
        paths = load_data_paths()
        jp_img = app_path("jp_img")
        if os.path.isdir(jp_img):
            out.append(jp_img)
        for key in ("en_cards", "cn_cards"):
            p = paths.get(key) or ""
            if p and os.path.isdir(p) and p not in out:
                out.append(p)
    except Exception:
        pass
    return out


def _alt_root() -> str:
    """AlternateArtwork 目录（与 data_paths.json 里的 Cards 目录同级）；不存在返回空串。"""
    try:
        from . import load_data_paths
        paths = load_data_paths()
        cards = paths.get("en_cards") or paths.get("cn_cards") or ""
        if cards:
            alt = os.path.join(os.path.dirname(cards), "AlternateArtwork")
            if os.path.isdir(alt):
                return alt
    except Exception:
        pass
    return ""


def _tick(progress, frac: float, note: str = "") -> None:
    """进度上报（回调异常绝不影响加载）。frac: 0.0-1.0。"""
    if progress is None:
        return
    try:
        progress(max(0.0, min(1.0, frac)), note)
    except Exception:
        pass


class CardImageIndex:
    def __init__(self):
        # card_id -> list of image paths (primary first)
        self.index: Dict[str, List[str]] = {}
        self._lower_to_path: Dict[str, str] = {}   # lowercase filename -> path
        self.loaded = False

    def _cache_path(self):
        try:
            from . import app_path
            return os.path.join(app_path("jp_data"), "img_index_cache.json")
        except Exception:
            return ""

    def _signature(self, roots: List[str]) -> str:
        """索引签名：roots 目录树 mtime + jp_data json 文件 mtime 摘要。

        文件增删会更新其父目录 mtime，遍历目录（不遍历文件）即可捕捉
        变化——比全量扫描文件快一个数量级（jp_img 6800+ 文件 vs ~200 目录）。
        下载新系列/导入卡图后签名变化 → 缓存自动失效重建。"""
        parts = [os.path.normpath(r) for r in roots if os.path.isdir(r)]
        sig = []
        try:
            from . import app_path
            jp_dir = app_path("jp_data")
            jp_files = sorted(f for f in os.listdir(jp_dir)
                              if f.endswith(".json") and f[:-5].isdigit())
            sig.append("jp:" + "|".join(
                "%s:%d" % (f, os.path.getmtime(os.path.join(jp_dir, f)))
                for f in jp_files))
        except Exception:
            pass
        for r in sorted(parts):
            dirs = []
            try:
                for dp, _d, _f in os.walk(r):
                    try:
                        dirs.append("%s:%d" % (dp, os.path.getmtime(dp)))
                    except Exception:
                        pass
            except Exception:
                pass
            sig.append(r + "|" + "|".join(sorted(dirs)))
        return "::".join(sig)

    def load(self, roots: Optional[List[str]] = None, progress=None):
        if roots is None:
            roots = _default_roots()
        # 0) 索引缓存：签名命中直接加载（冷启动免去 6800+ 文件扫描的磁盘 IO，
        #    启动耗时 ~6s → ~0.3s）；下载新系列/导入卡图后签名变化自动重建
        try:
            cp = self._cache_path()
            if cp:
                _tick(progress, 0.02, "校验卡图索引签名…")
                sig = self._signature(roots)
                if os.path.isfile(cp):
                    _tick(progress, 0.06, "读取卡图索引缓存…")
                    with open(cp, encoding="utf-8") as f:
                        cache = json.load(f)
                    if cache.get("sig") == sig:
                        self.index = {k: list(v) for k, v in
                                      (cache.get("index") or {}).items()}
                        self._lower_to_path = dict(cache.get("stems") or {})
                        self.loaded = True
                        _tick(progress, 1.0, "卡图索引缓存命中")
                        return
        except Exception:
            pass
        # 1) jp_data 精确映射优先：日文卡（ws-tcg 官方数据）的 image 字段即官方
        #    卡图路径，直接 card_id → jp_img 文件，避免文件名后缀（a/b/c 异画、
        #    T01R、OFR 等）大小写猜测错误导致索引未命中。
        try:
            from . import app_path
            jp_dir = app_path("jp_data")
            _jfiles = [fn for fn in sorted(os.listdir(jp_dir))
                       if fn.endswith(".json") and fn[:-5].isdigit()]
            for _ji, fn in enumerate(_jfiles, 1):
                _tick(progress, 0.08 + 0.30 * (_ji / max(1, len(_jfiles))),
                      "读取日文卡图路径 %d/%d" % (_ji, len(_jfiles)))
                with open(os.path.join(jp_dir, fn), encoding="utf-8") as f:
                    data = json.load(f)
                for d in data:
                    img = (d.get("image") or "").strip()
                    cid = str(d.get("card_id") or "").strip()
                    if not img or not cid:
                        continue
                    # jp_img/<相对路径>
                    p = os.path.join(os.path.dirname(jp_dir), "jp_img",
                                     img.replace("/", os.sep))
                    if os.path.isfile(p):
                        self.index.setdefault(cid, [])
                        if p not in self.index[cid]:
                            self.index[cid].append(p)
        except Exception:
            pass
        # 2) 文件 stem 扫描（EN/CN 及补充）
        files: List[str] = []
        for _ri, root in enumerate(roots, 1):
            if os.path.isdir(root):
                for dirpath, _dirs, names in os.walk(root):
                    for n in names:
                        if n.lower().endswith((".jpg", ".jpeg", ".png")):
                            files.append(os.path.join(dirpath, n))
            _tick(progress, 0.38 + 0.12 * (_ri / max(1, len(roots))),
                  "扫描卡图目录 %d/%d（已发现 %d 张）" % (_ri, len(roots), len(files)))
        for _fi, p in enumerate(files, 1):
            base = os.path.basename(p).lower()
            # strip extension
            stem = base[:base.rfind(".")]
            self._lower_to_path.setdefault(stem, p)
            if _fi % 1000 == 0:
                _tick(progress, 0.50 + 0.15 * (_fi / max(1, len(files))),
                      "整理卡图文件名 %d/%d" % (_fi, len(files)))
        # build card_id -> path by matching file stems
        _n_stems = max(1, len(self._lower_to_path))
        for _si, (stem, path) in enumerate(self._lower_to_path.items(), 1):
            cid = self._stem_to_card_id(stem)
            if cid:
                self.index.setdefault(cid, [])
                if path not in self.index[cid]:
                    self.index[cid].append(path)
            if _si % 1000 == 0:
                _tick(progress, 0.65 + 0.25 * (_si / _n_stems),
                      "建立卡图索引 %d/%d" % (_si, _n_stems))
        self.loaded = True
        # 3) 落盘缓存（供下次启动快速加载）
        try:
            cp = self._cache_path()
            if cp:
                _tick(progress, 0.92, "写入卡图索引缓存…")
                sig = self._signature(roots)
                with open(cp, "w", encoding="utf-8") as f:
                    json.dump({"sig": sig, "index": self.index,
                               "stems": self._lower_to_path}, f,
                              ensure_ascii=False)
        except Exception:
            pass
        _tick(progress, 1.0, "卡图索引就绪（%d 张卡）" % len(self.index))

    @staticmethod
    def _stem_to_card_id(stem: str) -> Optional[str]:
        """Try to convert an image file stem (e.g. 'csm_s96_001') to card id ('CSM/S96-001')."""
        # 稀有度后缀：rz_s132_001s -> RZ/S132-001S, rz_s132_001sp -> RZ/S132-001SP,
        # rz_s132_037sa -> RZ/S132-037Sa（S 稀有度 + a/b 事件版本，版本小写保留）
        # 异画版本后缀：osk_s107_016a -> OSK/S107-016a（a/b/c 单字母小写版本，保留小写）
        m = re.match(r"^(.*)_([A-Za-z0-9]*\d+)([a-z]+)$", stem)
        if m:
            prefix, num, rare = m.group(1), m.group(2), m.group(3)
            parts = prefix.rsplit("_", 1)
            if len(parts) < 2:
                return None
            series, setid = parts
            if not re.match(r"^[A-Za-z0-9]+$", setid):
                return None
            if rare in ("sa", "sb"):
                rare_suffix = "S" + rare[1:]   # 'sa' -> 'Sa', 'sb' -> 'Sb'（事件版本）
            elif len(rare) == 1 and rare == "s":
                rare_suffix = "S"              # 单字母 s = SR 稀有度（大写）
            elif len(rare) == 1:
                rare_suffix = rare             # 单字母 a/b/c 等：异画小写版本后缀，保留小写
            else:
                rare_suffix = rare.upper()     # 'sp'->'SP' 'ssp'->'SSP' 等
            return f"{series.upper()}/{setid.upper()}-{num.upper()}{rare_suffix}"
        # pattern: <prefix>_<set>_<num>  e.g. csm_s96_001, AW_S18_E101, AT_WX02_001
        m = re.match(r"^(.*)_([A-Za-z0-9]*\d+)$", stem)
        if not m:
            return None
        prefix = m.group(1)   # e.g. csm_s96 / AW_S18
        num = m.group(2)      # e.g. 001 / E101
        # prefix might itself contain underscores: series_set
        parts = prefix.rsplit("_", 1)
        if len(parts) < 2:
            return None
        series, setid = parts
        # handle 2-part set ids like 'WX02'
        if not re.match(r"^[A-Za-z0-9]+$", setid):
            return None
        cid = f"{series.upper()}/{setid.upper()}-{num.upper()}"
        return cid

    def get_image(self, card_id: str) -> Optional[str]:
        if not self.loaded:
            self.load()
        paths = self.index.get(card_id)
        if paths:
            return paths[0]
        # fallback: search alternate artwork by number
        m = re.match(r"^([^/]+)/([^-]+)-(.*)$", card_id)
        if m:
            series, setid, num = m.group(1), m.group(2), m.group(3)
            alt_dir = os.path.join(_alt_root(), setid.upper())
            if os.path.isdir(alt_dir):
                for f in sorted(os.listdir(alt_dir)):
                    low = f.lower()
                    if low.startswith(num.lower()) and len(low) > len(num):
                        return os.path.join(alt_dir, f)
        return None

    def lookup_by_stem(self, stem: str) -> Optional[str]:
        return self._lower_to_path.get(stem.lower())
