# -*- coding: utf-8 -*-
"""LLM API 设置弹窗（tkinter，供 AI 控制台与独立客户端复用）。

让用户自行填写 API Key / Base URL / 模型，保存到**项目根目录的 llm_config.json**：
整个项目目录拷走就带上了配置，便于环境移植（不再依赖 DSH 凭证）。

凭证解析优先级（见 tools/llm_client.py::resolve_api_key）：
    显式传入 > 环境变量 > 本地 llm_config.json > DSH 凭证

用法：
    from llm_settings import open_settings
    open_settings(parent_window, on_saved=lambda cfg: ...)
"""
from __future__ import annotations

import os
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from llm_client import (LLMClient, LLMError, config_path, key_source,  # noqa: E402
                        load_config, save_config, DEFAULT_BASE_URL, DEFAULT_MODEL)

BG = "#1a1d24"
BG2 = "#232833"
FG = "#e8e8ea"
DIM = "#9aa0ad"
GOLD = "#e8c35a"
GREEN = "#6f8f5f"
BLUE = "#39415a"
RED = "#8f5f5f"

MODEL_PRESETS = ["deepseek-reasoner", "deepseek-v4-pro", "deepseek-flash",
                 "deepseek-chat"]

try:
    from ws.tkui import SZ
except Exception:
    def SZ(v):
        return max(1, int(v))


class SettingsDialog:
    """LLM API 设置窗。"""

    def __init__(self, parent, on_saved=None):
        self.parent = parent
        self.on_saved = on_saved
        self.q: list = []
        self.testing = False

        self.win = tk.Toplevel(parent)
        self.win.title("LLM API 设置")
        self.win.configure(bg=BG)
        self.win.transient(parent)
        self.win.resizable(True, False)

        cfg = load_config()
        self._build(cfg)
        self._center()

    # ---------------------------------------------------------------- 布局
    def _build(self, cfg: dict):
        pad = {"padx": SZ(12)}
        head = tk.Frame(self.win, bg=BG)
        head.pack(fill="x", pady=(SZ(10), SZ(4)), **pad)
        tk.Label(head, text="⚙ LLM API 设置", bg=BG, fg=GOLD,
                 font=("Microsoft YaHei", SZ(14), "bold")).pack(side="left")

        tk.Label(self.win, text="当前生效来源：%s" % key_source(), bg=BG, fg=DIM,
                 font=("Microsoft YaHei", SZ(9)), anchor="w").pack(fill="x", **pad)

        box = tk.Frame(self.win, bg=BG2, highlightbackground="#333a48",
                       highlightthickness=1)
        box.pack(fill="x", pady=SZ(6), **pad)
        inner = tk.Frame(box, bg=BG2)
        inner.pack(fill="x", padx=SZ(12), pady=SZ(10))

        # API Key
        r1 = tk.Frame(inner, bg=BG2)
        r1.pack(fill="x", pady=SZ(3))
        tk.Label(r1, text="API Key", bg=BG2, fg=FG, width=10, anchor="w",
                 font=("Microsoft YaHei", SZ(10))).pack(side="left")
        self.key_var = tk.StringVar(value=str(cfg.get("api_key") or ""))
        self.key_entry = tk.Entry(r1, textvariable=self.key_var, show="*", width=48,
                                  font=("Consolas", SZ(10)))
        self.key_entry.pack(side="left")
        self.show_var = tk.BooleanVar(value=False)
        tk.Checkbutton(r1, text="显示", variable=self.show_var, command=self._toggle_show,
                       bg=BG2, fg=DIM, selectcolor=BLUE, activebackground=BG2,
                       activeforeground=FG,
                       font=("Microsoft YaHei", SZ(9))).pack(side="left", padx=SZ(6))

        # Base URL
        r2 = tk.Frame(inner, bg=BG2)
        r2.pack(fill="x", pady=SZ(3))
        tk.Label(r2, text="Base URL", bg=BG2, fg=FG, width=10, anchor="w",
                 font=("Microsoft YaHei", SZ(10))).pack(side="left")
        self.url_var = tk.StringVar(value=str(cfg.get("base_url") or DEFAULT_BASE_URL))
        tk.Entry(r2, textvariable=self.url_var, width=48,
                 font=("Consolas", SZ(10))).pack(side="left")
        tk.Label(r2, text="（任何 OpenAI 兼容服务）", bg=BG2, fg=DIM,
                 font=("Microsoft YaHei", SZ(9))).pack(side="left", padx=SZ(6))

        # 模型
        r3 = tk.Frame(inner, bg=BG2)
        r3.pack(fill="x", pady=SZ(3))
        tk.Label(r3, text="模型", bg=BG2, fg=FG, width=10, anchor="w",
                 font=("Microsoft YaHei", SZ(10))).pack(side="left")
        self.model_var = tk.StringVar(value=str(cfg.get("model") or DEFAULT_MODEL))
        cb = ttk.Combobox(r3, textvariable=self.model_var, values=MODEL_PRESETS,
                          width=30, font=("Consolas", SZ(10)))
        cb.pack(side="left")
        tk.Label(r3, text="（可直接输入自定义模型名）", bg=BG2, fg=DIM,
                 font=("Microsoft YaHei", SZ(9))).pack(side="left", padx=SZ(6))

        # 说明
        tk.Label(self.win,
                 text="保存位置：%s\n"
                      "该文件含密钥，请勿提交到版本库（项目根 .gitignore 已忽略）。\n"
                      "优先级：显式传参 > 环境变量 > 本地配置 > DSH 凭证。"
                      % config_path(),
                 bg=BG, fg=DIM, justify="left", anchor="w",
                 font=("Microsoft YaHei", SZ(9))).pack(fill="x", **pad)

        # 按钮行
        btns = tk.Frame(self.win, bg=BG)
        btns.pack(fill="x", pady=(SZ(4), SZ(12)), **pad)
        self.test_btn = tk.Button(btns, text="🔌 测试连接", command=self._test,
                                  bg=BLUE, fg=FG, font=("Microsoft YaHei", SZ(10)),
                                  bd=0, padx=SZ(14), pady=SZ(6))
        self.test_btn.pack(side="left")
        tk.Button(btns, text="💾 保存", command=self._save, bg=GREEN, fg="#ffffff",
                  font=("Microsoft YaHei", SZ(10), "bold"), bd=0, padx=SZ(16),
                  pady=SZ(6)).pack(side="left", padx=SZ(6))
        tk.Button(btns, text="🗑 清除本地配置", command=self._clear, bg=RED,
                  fg="#ffffff", font=("Microsoft YaHei", SZ(9)), bd=0, padx=SZ(12),
                  pady=SZ(6)).pack(side="left")
        tk.Button(btns, text="关闭", command=self.win.destroy, bg=BLUE, fg=FG,
                  font=("Microsoft YaHei", SZ(10)), bd=0, padx=SZ(14),
                  pady=SZ(6)).pack(side="right")

        self.status = tk.Label(self.win, text="", bg=BG, fg=DIM, anchor="w",
                               font=("Microsoft YaHei", SZ(9)))
        self.status.pack(fill="x", padx=SZ(12), pady=(0, SZ(10)))

    def _center(self):
        self.win.update_idletasks()
        try:
            px = self.parent.winfo_rootx()
            py = self.parent.winfo_rooty()
            w = self.win.winfo_width() or SZ(720)
            self.win.geometry("+%d+%d" % (max(0, px + SZ(60)), max(0, py + SZ(80))))
            _ = w
        except Exception:
            pass

    # ---------------------------------------------------------------- 交互
    def _toggle_show(self):
        self.key_entry.configure(show="" if self.show_var.get() else "*")

    def _collect(self) -> dict:
        cfg = load_config()
        cfg["api_key"] = self.key_var.get().strip()
        cfg["base_url"] = self.url_var.get().strip() or DEFAULT_BASE_URL
        cfg["model"] = self.model_var.get().strip() or DEFAULT_MODEL
        return cfg

    def _status(self, txt: str, color=DIM):
        try:
            self.status.configure(text=txt, fg=color)
        except Exception:
            pass

    def _save(self):
        cfg = self._collect()
        if not cfg["api_key"]:
            if not messagebox.askyesno("未填 API Key",
                                       "API Key 为空，保存后仍会回退到环境变量/DSH 凭证。\n"
                                       "仍要保存吗？", parent=self.win):
                return
        try:
            path = save_config(cfg)
        except Exception as e:
            messagebox.showerror("保存失败", str(e), parent=self.win)
            return
        self._status("已保存到 %s" % path, GREEN)
        if self.on_saved:
            try:
                self.on_saved(cfg)
            except Exception:
                pass

    def _clear(self):
        if not messagebox.askyesno("清除本地配置",
                                   "删除 %s ？\n删除后将回退到环境变量 / DSH 凭证。"
                                   % config_path(), parent=self.win):
            return
        try:
            if os.path.isfile(config_path()):
                os.remove(config_path())
            self.key_var.set("")
            self.url_var.set(DEFAULT_BASE_URL)
            self.model_var.set(DEFAULT_MODEL)
            self._status("已删除本地配置；当前来源：%s" % key_source(), GOLD)
        except Exception as e:
            messagebox.showerror("删除失败", str(e), parent=self.win)

    def _test(self):
        if self.testing:
            return
        cfg = self._collect()
        if not cfg["api_key"]:
            self._status("测试需要先填 API Key", RED)
            return
        self.testing = True
        self.test_btn.configure(state="disabled")
        self._status("测试中…（%s @ %s）" % (cfg["model"], cfg["base_url"]))
        threading.Thread(target=self._test_worker, args=(cfg,), daemon=True).start()
        self.win.after(80, self._drain)

    def _test_worker(self, cfg: dict):
        try:
            c = LLMClient(api_key=cfg["api_key"], base_url=cfg["base_url"],
                          model=cfg["model"], max_retries=0, timeout=30)
            r = c.chat_ex("请只回复一个词：ok", max_tokens=16)
            self.q.append(("ok", "连接成功｜模型 %s｜返回 %r｜思考 %d 字"
                           % (r.get("model"), (r.get("content") or "").strip()[:20],
                              len(r.get("reasoning") or ""))))
        except LLMError as e:
            self.q.append(("err", "失败：%s" % str(e)[:220]))
        except Exception as e:
            self.q.append(("err", "异常：%s: %s" % (type(e).__name__, str(e)[:200])))

    def _drain(self):
        while self.q:
            kind, msg = self.q.pop(0)
            self._status(msg, GREEN if kind == "ok" else RED)
            self.testing = False
            try:
                self.test_btn.configure(state="normal")
            except Exception:
                pass
            return
        if self.testing:
            try:
                self.win.after(80, self._drain)
            except Exception:
                pass


def open_settings(parent, on_saved=None) -> SettingsDialog:
    """打开设置窗（返回对话框对象；窗口为 Toplevel，不阻塞）。"""
    return SettingsDialog(parent, on_saved=on_saved)
