# -*- coding: utf-8 -*-
"""屏幕尺寸工具：DPI 感知进程里 Win32 `GetSystemMetrics` 返回**物理**像素，
而 Tk 的 `winfo_screenwidth/height` 在 150% 缩放环境下返回**逻辑**值（2560x1440），
与窗口坐标（物理）口径不一致——按逻辑值算"居中"会让窗口落到物理屏左上角。

本模块统一提供物理尺寸（取不到时回退 Tk 值），供启动进度窗与主窗口居中/尺寸判断使用。
"""
from __future__ import annotations

from typing import Tuple

_DPI_FIXED = False


def physical_screen_size(root=None) -> Tuple[int, int]:
    """返回主屏**物理**像素 (w, h)。取不到时回退 Tk 的逻辑值。"""
    global _DPI_FIXED
    try:
        import ctypes
        u = ctypes.windll.user32
        if not _DPI_FIXED:
            # 已由 TkApp 设置过则无害；未设置时补设，保证度量与窗口坐标同口径
            try:
                u.SetProcessDPIAware()
            except Exception:
                pass
            _DPI_FIXED = True
        w = int(u.GetSystemMetrics(0))
        h = int(u.GetSystemMetrics(1))
        if w > 0 and h > 0:
            return w, h
    except Exception:
        pass
    if root is not None:
        try:
            return int(root.winfo_screenwidth()), int(root.winfo_screenheight())
        except Exception:
            pass
    return 0, 0
