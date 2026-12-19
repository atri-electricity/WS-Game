# -*- coding: utf-8 -*-
"""Decode card images (JPG/PNG) to PNG bytes using Windows GDI+ via ctypes.
Zero-dependency: works on Windows with the standard library only.
Strategy: GdipBitmapLockBits -> raw BGRA pixels -> hand-written PNG encoder (zlib).
"""
from __future__ import annotations
import ctypes
import ctypes.wintypes as wt
import struct
import zlib
from typing import Optional

# ---------------------------------------------------------------------------
# GDI+ bindings
# ---------------------------------------------------------------------------
_gdiplus = ctypes.WinDLL("gdiplus")
_kernel32 = ctypes.WinDLL("kernel32")


class GdiplusStartupInput(ctypes.Structure):
    _fields_ = [
        ("GdiplusVersion", wt.UINT),
        ("DebugEventCallback", ctypes.c_void_p),
        ("SuppressBackgroundThread", wt.BOOL),
        ("SuppressExternalCodecs", wt.BOOL),
    ]


class GdiplusStartupOutput(ctypes.Structure):
    _fields_ = [
        ("NotificationHook", ctypes.c_void_p),
        ("NotificationUnhook", ctypes.c_void_p),
    ]


class BitmapData(ctypes.Structure):
    _fields_ = [
        ("Width", wt.UINT),
        ("Height", wt.UINT),
        ("Stride", ctypes.c_int),
        ("PixelFormat", ctypes.c_int),
        ("Scan0", ctypes.c_void_p),
        ("Reserved", ctypes.c_void_p),
    ]


class Rect(ctypes.Structure):
    _fields_ = [
        ("X", ctypes.c_int),
        ("Y", ctypes.c_int),
        ("Width", ctypes.c_int),
        ("Height", ctypes.c_int),
    ]


PixelFormat32bppARGB = 0x0026200A
ImageLockModeRead = 0x00000001

# ---- argtypes for GDI+ calls (REAL params must be c_float) ----
_P = ctypes.c_void_p
_gdiplus.GdiplusStartup.argtypes = [_P, _P, _P]
_gdiplus.GdipCreateBitmapFromFile.argtypes = [ctypes.c_wchar_p, _P]
_gdiplus.GdipGetImageWidth.argtypes = [_P, _P]
_gdiplus.GdipGetImageHeight.argtypes = [_P, _P]
_gdiplus.GdipCreateBitmapFromScan0.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, _P, _P]
_gdiplus.GdipGetImageGraphicsContext.argtypes = [_P, _P]
_gdiplus.GdipSetInterpolationMode.argtypes = [_P, ctypes.c_int]
_gdiplus.GdipDrawImageRect.argtypes = [_P, _P, ctypes.c_float, ctypes.c_float, ctypes.c_float, ctypes.c_float]
_gdiplus.GdipDeleteGraphics.argtypes = [_P]
_gdiplus.GdipBitmapLockBits.argtypes = [_P, _P, ctypes.c_int, ctypes.c_int, _P]
_gdiplus.GdipBitmapUnlockBits.argtypes = [_P, _P]
_gdiplus.GdipDisposeImage.argtypes = [_P]
_gdiplus.GdipTranslateWorldTransform.argtypes = [_P, ctypes.c_float, ctypes.c_float, ctypes.c_int]
_gdiplus.GdipRotateWorldTransform.argtypes = [_P, ctypes.c_float, ctypes.c_int]

_stat = {"started": False, "token": ctypes.c_ulong()}


def ensure_gdiplus():
    if _stat["started"]:
        return
    # 注意：不能 SuppressBackgroundThread=TRUE——实测该参数下
    # GdipCreateBitmapFromFile 返回 18(FileNotFound)，所有卡图解码失败
    # （WIC/PNG 解码器依赖 GDI+ 后台线程；2026-08-31 实测回退）。
    # 曾误以为后台线程是 access violation 崩溃源而禁用，导致"不显示卡图"，
    # 已回退；坏图/截断文件由 _precheck_image_file 预检拦截，崩溃由
    # ws_client._install_crash_guard 的 faulthandler 留痕。
    si = GdiplusStartupInput(1, None, 0, 0)
    _gdiplus.GdiplusStartup(ctypes.byref(_stat["token"]), ctypes.byref(si), None)
    _stat["started"] = True


# ---------------------------------------------------------------------------
# minimal PNG encoder (8-bit RGBA, no filter)
# ---------------------------------------------------------------------------
def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)


def encode_png_rgba(width: int, height: int, rgba_rows: bytes) -> bytes:
    """rgba_rows: height * (1 filter byte + width*4 RGBA bytes)."""
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    out = sig + _png_chunk(b"IHDR", ihdr)
    out += _png_chunk(b"IDAT", zlib.compress(rgba_rows, 6))
    out += _png_chunk(b"IEND", b"")
    return out


# ---------------------------------------------------------------------------
# decode image file -> png bytes
# ---------------------------------------------------------------------------
# GDI+ is not thread-safe: every decode is serialized under one lock so worker
# (prefetch) threads and the Tk main thread never decode concurrently.
_decode_lock = __import__("threading").Lock()


def _precheck_image_file(path: str) -> bool:
    """GDI+ 解码前预检：PNG 签名 / IHDR 宽高 / IEND 尾部完整。

    GDI+ 解码损坏或截断的图片文件可能触发原生访问违规（access violation），
    直接杀死整个进程且无 Python traceback（2026-08-31 crash_log 实证）。
    预检把可疑文件挡在 GDI+ 之外（返回 None → 占位显示，不影响其他卡）。
    非 PNG（jpg 等）只做非空检查，交 GDI+ 尝试。"""
    try:
        with open(path, "rb") as f:
            hdr = f.read(24)
        if not hdr:
            return False
        if hdr[:8] != b"\x89PNG\r\n\x1a\n":
            # 非 PNG：仅非空检查（jpg/gif/webp 交 GDI+；0 字节文件早已拒绝）
            return len(hdr) > 0
        if len(hdr) < 24:
            return False   # 头部不足：截断
        # IHDR 宽高（PNG: 8 签名 + 4 长度 + 4 'IHDR' + 宽[4] + 高[4]）
        w = struct.unpack(">I", hdr[16:20])[0]
        h = struct.unpack(">I", hdr[20:24])[0]
        if w == 0 or h == 0 or w > 20000 or h > 20000:
            return False   # 尺寸异常（官方卡图 ~600x840；防 GDI+ 内存异常）
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
        if size < 33:
            return False   # 至少 8 签名 + 25 IHDR + 8 IEND
        with open(path, "rb") as f:
            f.seek(size - 8)
            tail = f.read(8)
        # IEND chunk 尾部 = b'IEND' + CRC(0xAE426082)；截断文件缺失
        return tail == b"IEND\xaeB\x60\x82"
    except Exception:
        return False


def load_image_png(path: str, max_dim: int = 900, rotate: int = 0, target_width: int = 0) -> Optional[bytes]:
    """Decode an image file into PNG bytes (thread-safe: serialized).
    With `target_width` the result is scaled so its displayed width (after the
    optional rotation) equals target_width; otherwise downscaled to max_dim
    (longest edge). rotate: 0/90/180."""
    with _decode_lock:
        if not _precheck_image_file(path):
            return None
        return _load_image_png_unlocked(path, max_dim, rotate, target_width)


def _load_image_png_unlocked(path, max_dim, rotate, target_width):
    ensure_gdiplus()
    bitmap = ctypes.c_void_p()
    st = _gdiplus.GdipCreateBitmapFromFile(ctypes.c_wchar_p(path), ctypes.byref(bitmap))
    if st != 0 or not bitmap:
        return None
    try:
        w = wt.UINT()
        h = wt.UINT()
        _gdiplus.GdipGetImageWidth(bitmap, ctypes.byref(w))
        _gdiplus.GdipGetImageHeight(bitmap, ctypes.byref(h))
        width, height = w.value, h.value
        if width == 0 or height == 0:
            return None
        if target_width > 0:
            if rotate in (90, 270):
                # rotated width == original height == target_width
                dw = max(1, round(width * target_width / height))
                dh = target_width
            else:
                dw = target_width
                dh = max(1, round(height * target_width / width))
        elif width > max_dim or height > max_dim:
            scale = min(max_dim / width, max_dim / height)
            dw = max(1, int(round(width * scale)))
            dh = max(1, int(round(height * scale)))
        else:
            dw, dh = width, height
        bmp = bitmap
        if dw != width or dh != height:
            thumb = ctypes.c_void_p()
            st = _gdiplus.GdipCreateBitmapFromScan0(dw, dh, 0, PixelFormat32bppARGB, None, ctypes.byref(thumb))
            if st == 0 and thumb:
                g = _gdiplus
                graphics = ctypes.c_void_p()
                g.GdipGetImageGraphicsContext(thumb, ctypes.byref(graphics))
                if graphics:
                    g.GdipSetInterpolationMode(graphics, 7)  # HighQualityBicubic
                    g.GdipDrawImageRect(graphics, bitmap, 0, 0, dw, dh)
                    g.GdipDeleteGraphics(graphics)
                    bmp = thumb
                else:
                    g.GdipDisposeImage(thumb)
        if rotate:
            # rotate 90/270 (clockwise/counter-clockwise) or 180 into a fresh canvas
            if rotate == 180:
                rw, rh = dw, dh
            else:
                rw, rh = dh, dw
            rbm = ctypes.c_void_p()
            st = _gdiplus.GdipCreateBitmapFromScan0(rw, rh, 0, PixelFormat32bppARGB, None, ctypes.byref(rbm))
            if st == 0 and rbm:
                g = _gdiplus
                graphics = ctypes.c_void_p()
                g.GdipGetImageGraphicsContext(rbm, ctypes.byref(graphics))
                if graphics:
                    if rotate == 180:
                        g.GdipTranslateWorldTransform(graphics, rw, rh, 0)  # MatrixOrderPrepend
                        g.GdipRotateWorldTransform(graphics, 180, 0)
                    elif rotate == 270:
                        # counter-clockwise 90: top goes left (mirror of the
                        # opponent's clockwise-rest card)
                        g.GdipTranslateWorldTransform(graphics, 0, rh, 0)
                        g.GdipRotateWorldTransform(graphics, 270, 0)
                    else:
                        g.GdipTranslateWorldTransform(graphics, rw, 0, 0)  # MatrixOrderPrepend
                        g.GdipRotateWorldTransform(graphics, 90, 0)
                    g.GdipSetInterpolationMode(graphics, 7)
                    g.GdipDrawImageRect(graphics, bmp, 0, 0, dw, dh)
                    g.GdipDeleteGraphics(graphics)
                    if bmp != bitmap:
                        g.GdipDisposeImage(bmp)
                    bmp = rbm
                else:
                    g.GdipDisposeImage(rbm)
        bd = BitmapData()
        rect = Rect(0, 0, rw if rotate else dw, rh if rotate else dh)
        st = _gdiplus.GdipBitmapLockBits(bmp, ctypes.byref(rect), ImageLockModeRead,
                                         PixelFormat32bppARGB, ctypes.byref(bd))
        if st != 0:
            if bmp != bitmap:
                _gdiplus.GdipDisposeImage(bmp)
            return None
        try:
            stride = abs(bd.Stride)
            pw, ph = rect.Width, rect.Height
            raw = ctypes.string_at(bd.Scan0, stride * ph)
            # convert BGRA -> RGBA rows with filter byte 0
            rows = bytearray()
            for y in range(ph):
                row = raw[y * stride:y * stride + pw * 4]
                rows.append(0)
                for i in range(0, len(row), 4):
                    rows.append(row[i + 2])
                    rows.append(row[i + 1])
                    rows.append(row[i])
                    rows.append(row[i + 3])
            return encode_png_rgba(pw, ph, bytes(rows))
        finally:
            _gdiplus.GdipBitmapUnlockBits(bmp, ctypes.byref(bd))
            if bmp != bitmap:
                _gdiplus.GdipDisposeImage(bmp)
    finally:
        _gdiplus.GdipDisposeImage(bitmap)


# ---------------------------------------------------------------------------
# caches for tkinter PhotoImage + decoded PNG bytes
# ---------------------------------------------------------------------------
# LRU 上限：卡池翻页/切系列会浏览海量卡，无上限缓存会持续累积 PNG bytes
# 与 PhotoImage，导致内存膨胀（数 GB）与 GC 压力（逐步卡顿）。超限按
# 最旧优先清理——同屏/近期浏览的尺寸必然命中，清掉的是早已翻过的页。
from collections import OrderedDict
_cache: "OrderedDict" = OrderedDict()     # (path, width, rotate) -> PhotoImage (UI thread only)
_bytes_cache: "OrderedDict" = OrderedDict()   # (path, width, rotate) -> PNG bytes (any thread)
_failed_cache: "OrderedDict" = OrderedDict()   # (path, target_width, rotate) -> 失败时间戳（解码失败，短时避免反复重试）
_bytes_lock = __import__("threading").Lock()
_CACHE_MAX = 600              # PhotoImage 缓存上限（约 2 屏棋盘/手牌/弹窗用量）
_BYTES_CACHE_MAX = 1200       # PNG bytes 缓存上限（约 10+ 页卡池浏览量）
_FAILED_CACHE_MAX = 2000      # 失败缓存上限（损坏/0 字节文件：标记后短时秒失败）
_FAILED_TTL = 15.0            # 失败缓存有效期（秒）：临时解码失败（GDI+ 时序/个别图
# 格式）到期后自动重试恢复——避免永久锁死导致"部分卡图不显示"；
# 15s 兼顾防重试风暴（持续失败的图不会高频重试）与较快自愈
# （配合卡组编辑每 10s 的缺失卡图自动重绘，最多 ~25s 恢复）


def _cache_get(d, key, lock=None):
    if lock is not None:
        with lock:
            if key in d:
                d.move_to_end(key)
                return d[key]
    else:
        if key in d:
            d.move_to_end(key)
            return d[key]
    return None


def _cache_set(d, key, value, cap, lock=None):
    if lock is not None:
        with lock:
            d[key] = value
            d.move_to_end(key)
            while len(d) > cap:
                d.popitem(last=False)
    else:
        d[key] = value
        d.move_to_end(key)
        while len(d) > cap:
            d.popitem(last=False)

# ---- UI 关键渲染期：后台解码线程让路 ---------------------------------------
# 卡图预取用 4 个后台线程并行解码，解码路径里的 PNG 打包/缩放/缓存是纯 Python
# 代码，长时间持 GIL。主线程做「卡组编辑」首屏渲染（40 格卡图 + 系列名扫描）
# 时会反复被抢占：实测 get_image（无竞争 0.008ms/次）在竞争中涨到 29ms/次，
# _build_page_ready 从 ~0.05s 涨到 9s，点「卡组编辑」要等 7~11s 界面才出来。
# 故：主线程渲染关键期调用 set_ui_busy()，后台线程在 load_image_png_cached 入口
# 让路（sleep），把 GIL 让给界面。带 deadline 兜底——即使忘记清除也不会让后台
# 永久休眠（最长 _UI_BUSY_MAX 秒），单个后台调用最多让路 max_wait 秒。
_ui_busy_until = 0.0
_UI_BUSY_MAX = 5.0


def set_ui_busy(seconds: float = 1.5) -> None:
    """标记「UI 关键渲染期」（主线程调用）：其后 seconds 秒内后台解码线程让路。"""
    global _ui_busy_until
    import time as _t
    try:
        sec = min(max(float(seconds), 0.0), _UI_BUSY_MAX)
        until = _t.monotonic() + sec
        if until > _ui_busy_until:
            _ui_busy_until = until
    except Exception:
        pass


def ui_busy() -> bool:
    """此刻是否处于 UI 关键渲染期。"""
    import time as _t
    return _t.monotonic() < _ui_busy_until


def yield_to_ui(max_wait: float = 0.15) -> None:
    """后台线程让路：UI 关键期结束前 sleep（主线程调用直接返回）。

    max_wait 是**单次让路上限**：快速连续翻页/刷新时主线程会不断刷新
    UI 关键期，若让路线程一路等到关键期结束，大量预取任务会长期存活、
    堆积（实测 test_paging 来回翻页时内存涨到 2.3GB 并卡死）。限时让路
    既避开 GIL 争抢，又保证后台解码持续推进。
    """
    import threading as _th
    import time as _t
    if _th.current_thread() is _th.main_thread():
        return
    t0 = _t.monotonic()
    while _t.monotonic() < _ui_busy_until and _t.monotonic() - t0 < max_wait:
        _t.sleep(0.01)

def load_image_png_cached(path: str, max_dim: int = 900, rotate: int = 0,
                          target_width: int = 0) -> Optional[bytes]:
    """load_image_png with a byte-level cache; safe to call from worker
    threads (the GDI+ decode itself is serialized inside load_image_png).
    解码失败记入带时效的失败缓存（_FAILED_TTL 秒）：短时避免反复重试；
    到期后自动重试恢复（临时解码失败——GDI+ 时序/个别图格式——不会
    永久锁死导致"部分卡图不显示"）。"""
    import time as _time
    yield_to_ui()   # UI 关键渲染期：后台解码让路（主线程调用无操作）
    key = (path, target_width, rotate)
    t = _cache_get(_failed_cache, key, _bytes_lock)
    if t is not None:
        if _time.time() - t < _FAILED_TTL:
            return None
        # 超过有效期：清除失败标记，重新尝试解码
        with _bytes_lock:
            _failed_cache.pop(key, None)
    hit = _cache_get(_bytes_cache, key, _bytes_lock)
    if hit is not None:
        return hit
    data = load_image_png(path, max_dim=max_dim, rotate=rotate,
                          target_width=target_width)
    if data is not None:
        _cache_set(_bytes_cache, key, data, _BYTES_CACHE_MAX, _bytes_lock)
    else:
        _cache_set(_failed_cache, key, _time.time(), _FAILED_CACHE_MAX,
                   _bytes_lock)
    return data


def has_cached_bytes(path: str, target_width: int = 0, rotate: int = 0) -> bool:
    """bytes 解码缓存是否已就绪（后台预取边解码边构建用）：
    已缓存或已知失败（0 字节/损坏）都视为"就绪"——构建时秒回/秒失败。"""
    key = (path, target_width, rotate)
    with _bytes_lock:
        return key in _bytes_cache or key in _failed_cache




def get_photoimage(tk_root, path: str, width: int = 0, rotate: int = 0):
    import tkinter
    key = (path, width, rotate)
    hit = _cache_get(_cache, key)
    if hit is not None:
        return hit
    data = load_image_png_cached(path, max_dim=900, rotate=rotate,
                                 target_width=width)
    if data is None:
        return None
    photo = tkinter.PhotoImage(data=data)
    _cache_set(_cache, key, photo, _CACHE_MAX)
    return photo
