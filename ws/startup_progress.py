# -*- coding: utf-8 -*-
"""启动加载进度弹窗（splash）。

用途：主窗口出现前，卡池/元数据/卡图索引加载期间显示阶段说明 + 进度条。
线程模型：**窗口创建与绘制只在主线程**（tkinter 非线程安全）；
后台加载线程只调用 `update()` 写共享状态，主线程用 `pump()` 刷新。

DPI：进程 DPI 感知后窗口坐标是**物理**像素，而 Tk 的 `winfo_screen*` 仍是创建时
的逻辑值（150% 缩放下 2560x1440，物理 3840x2160）。本模块的尺寸常量是逻辑设计值，
运行时按 `_dpi_scale()`（物理/逻辑 ≈ 1.5）放大，保持与 DPI 感知前（由系统虚拟化
放大 1.5 倍）一致的视觉大小；定位仍用物理屏尺寸居中。

用法：
    root = tk.Tk(); root.withdraw()
    sp = StartupProgress(root)
    threading.Thread(target=lambda: load_data(progress=sp.update), daemon=True).start()
    def poll():
        sp.pump()
        if done: sp.close(); ...
        else: root.after(50, poll)
    root.after(50, poll)
    root.mainloop()
"""
from __future__ import annotations

import threading
import tkinter as tk
from typing import Optional

# 配色（与主界面深色主题一致）
_BG = "#15181f"
_BORDER = "#2d3342"
_TITLE_FG = "#e8c35a"
_STAGE_FG = "#7fb4e8"
_NOTE_FG = "#9aa0ad"
_HINT_FG = "#5a6072"
_BAR_BG = "#232833"
_BAR_FG = "#e8c35a"

# 逻辑设计尺寸（scale=1）；运行时按 _dpi_scale()（物理/逻辑）放大
_W = 560
_H = 186
_BAR_W = _W - 80
_BAR_H = 16


def _dpi_scale(win) -> float:
    """物理/逻辑像素比（150% 缩放 → 1.5）；取不到时 1.0。

    进程 DPI 感知后窗口坐标是物理像素，而 Tk 的 `winfo_screenwidth()` 仍是创建时的
    逻辑值——尺寸常量按该比值放大，才能保持 DPI 感知前（系统虚拟化放大）的视觉大小。"""
    try:
        from .screenutil import physical_screen_size
        sw, _sh = physical_screen_size(win)
        lw = int(win.winfo_screenwidth() or 0)
        if sw > 0 and lw > 0:
            s = float(sw) / float(lw)
            if 1.0 <= s <= 4.0:
                return s
    except Exception:
        pass
    return 1.0


class StartupProgress:
    """启动进度弹窗。update() 线程安全；pump()/close() 必须在主线程调用。"""

    def __init__(self, root: tk.Misc, title: str = "黑白双翼 · 桌面对战",
                 hint: str = "首次启动需解析卡池与卡图索引，可能耗时较久…"):
        self._root = root
        self._lock = threading.Lock()
        self._stage = "准备中…"
        self._note = ""
        self._frac = 0.0
        self._dirty = True
        self._closed = False

        win = tk.Toplevel(root)
        self._win = win
        try:
            win.overrideredirect(True)          # 无标题栏
            win.configure(bg=_BORDER)
            win.attributes("-topmost", True)
        except Exception:
            pass

        # DPI 缩放：窗口尺寸/字号按物理像素比放大（详见 _dpi_scale）
        sc = _dpi_scale(win)
        self._sc = sc
        w = max(1, int(round(_W * sc)))
        h = max(1, int(round(_H * sc)))
        self._bar_w = max(1, int(round(_BAR_W * sc)))
        self._bar_h = max(1, int(round(_BAR_H * sc)))

        def _sz(v: int) -> int:
            return max(1, int(round(v * sc)))

        def _fs(v: int) -> int:
            return max(7, int(round(v * sc)))

        # 定位：屏幕正中（2026-09-10 用户裁定；用**物理**屏幕尺寸——Tk 的
        # winfo_screen* 在 150% 缩放下返回逻辑值，与窗口物理坐标口径不一致）
        try:
            from .screenutil import physical_screen_size
            sw, sh = physical_screen_size(root)
            if sw <= 0 or sh <= 0:
                sw = win.winfo_screenwidth()
                sh = win.winfo_screenheight()
            x = max(0, (sw - w) // 2)
            y = max(0, (sh - h) // 2)
            win.geometry("%dx%d+%d+%d" % (w, h, x, y))
        except Exception:
            win.geometry("%dx%d" % (w, h))

        frame = tk.Frame(win, bg=_BG, padx=_sz(22), pady=_sz(16))
        frame.pack(fill="both", expand=True, padx=1, pady=1)

        tk.Label(frame, text=title, bg=_BG, fg=_TITLE_FG,
                 font=("Microsoft YaHei", _fs(13), "bold")).pack(anchor="w")
        self._stage_lbl = tk.Label(frame, text=self._stage, bg=_BG, fg=_STAGE_FG,
                                   font=("Microsoft YaHei", _fs(11), "bold"),
                                   anchor="w", justify="left")
        self._stage_lbl.pack(anchor="w", pady=(_sz(8), _sz(6)))

        bar_row = tk.Frame(frame, bg=_BG)
        bar_row.pack(fill="x")
        self._cv = tk.Canvas(bar_row, width=self._bar_w, height=self._bar_h, bg=_BG,
                             highlightthickness=0, bd=0)
        self._cv.pack(side="left")
        self._pct_lbl = tk.Label(bar_row, text="0%", bg=_BG, fg=_NOTE_FG,
                                 font=("Consolas", _fs(10), "bold"),
                                 width=max(3, int(round(5 * sc))), anchor="e")
        self._pct_lbl.pack(side="left", padx=(_sz(8), 0))

        self._note_lbl = tk.Label(frame, text="", bg=_BG, fg=_NOTE_FG,
                                  font=("Microsoft YaHei", _fs(9)), anchor="w")
        self._note_lbl.pack(anchor="w", pady=(_sz(6), 0))
        tk.Label(frame, text=hint, bg=_BG, fg=_HINT_FG,
                 font=("Microsoft YaHei", _fs(8)), anchor="w").pack(
                     anchor="w", pady=(_sz(6), 0))

        self._draw_bar(0.0)
        try:
            win.update_idletasks()
        except Exception:
            pass

    # ---------------- 供后台线程调用 ----------------
    def update(self, stage: Optional[str] = None, frac: Optional[float] = None,
               note: Optional[str] = None) -> None:
        """更新进度（线程安全）。frac: 0.0–1.0。"""
        with self._lock:
            if stage is not None:
                self._stage = str(stage)
            if note is not None:
                self._note = str(note)
            if frac is not None:
                try:
                    f = float(frac)
                except Exception:
                    f = self._frac
                # 进度只增不减（阶段内细粒度回调可能回退，视觉上更稳）
                self._frac = max(self._frac, min(1.0, max(0.0, f)))
            self._dirty = True

    # ---------------- 主线程 ----------------
    def pump(self) -> None:
        """主线程刷新（无变化时零开销）。"""
        if self._closed:
            return
        with self._lock:
            if not self._dirty:
                return
            stage, note, frac = self._stage, self._note, self._frac
            self._dirty = False
        try:
            self._stage_lbl.configure(text=stage)
            self._note_lbl.configure(text=note)
            self._pct_lbl.configure(text="%d%%" % int(round(frac * 100)))
            self._draw_bar(frac)
        except Exception:
            pass

    def _draw_bar(self, frac: float) -> None:
        cv = self._cv
        bw, bh = self._bar_w, self._bar_h
        cv.delete("all")
        cv.create_rectangle(0, 0, bw, bh, fill=_BAR_BG, outline=_BORDER)
        w = int(bw * max(0.0, min(1.0, frac)))
        if w > 2:
            cv.create_rectangle(2, 2, w - 1, bh - 1, fill=_BAR_FG, outline="")

    def close(self) -> None:
        """销毁进度窗（主线程）。"""
        self._closed = True
        try:
            self._win.destroy()
        except Exception:
            pass
