# -*- coding: utf-8 -*-
"""DeepSeek LLM 客户端 GUI（tkinter，纯标准库，无第三方依赖）。

特点：
  · 左栏对话，右栏「思考过程」（reasoning_content 流式实时滚动）
  · 模型切换（推理模型返回思维链，deepseek-chat 不返回）
  · 温度 / max_tokens / 系统提示 / 提示词模板
  · 流式输出、可随时中断（停止按钮）
  · 用量统计（tokens、耗时）、对话导出为 Markdown

用法：
    python tools/llm_gui.py
    python tools/llm_gui.py --model deepseek-v4-pro
    python tools/llm_gui.py --trace train_data/gui_trace.jsonl   # 记录每次调用

凭证复用 DSH 已配置的 DeepSeek key（见 tools/llm_client.py）。
"""
from __future__ import annotations

import argparse
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _p in (_ROOT, _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from llm_client import LLMClient, LLMError, key_source      # noqa: E402

MODELS = ["deepseek-reasoner", "deepseek-v4-pro", "deepseek-flash", "deepseek-chat"]

UI_FONT = ("Microsoft YaHei UI", 10)
MONO_FONT = ("Consolas", 10)
BOLD_FONT = ("Microsoft YaHei UI", 10, "bold")

TEMPLATES = {
    "自由对话": "",
    "WS 规则问答": "请解释《黑白双翼（Weiss Schwarz）》的以下规则，并给出对局中的实际影响：\n",
    "卡牌效果解读": "请解读这张卡的效果，并说明它在对局中的用法、配合与注意点：\n",
    "对局日志分析": "以下是一场《黑白双翼》对局的日志，请分析双方的策略问题并给出改进建议：\n",
    "策略配置评审": ("以下是《黑白双翼》AI 的策略配置（卡牌优先级 0-100，50 为中性）：\n\n"
                     "请指出其中明显不合理的条目并说明理由：\n"),
}


class LLMGui:
    """单窗口 LLM 客户端。所有网络调用在后台线程，UI 更新只走主线程队列。"""

    def __init__(self, root: tk.Tk, client: LLMClient, system_prompt: str = ""):
        self.root = root
        self.client = client
        self.q: "queue.Queue" = queue.Queue()
        self.history: list = []              # [{"role","content"}]
        self.busy = False
        self.stop_flag = False
        self.system_text = system_prompt
        self.last_out = None

        root.title("DeepSeek 客户端 · WS 对战 AI 工具")
        root.geometry("1180x760")
        root.minsize(900, 560)

        self._build_toolbar()
        self._build_panes()
        self._build_input()
        self._build_status()
        self._set_status("就绪｜key 来源：%s" % key_source())

    # ---------------------------------------------------------------- 布局
    def _build_toolbar(self):
        bar = ttk.Frame(self.root, padding=(10, 8, 10, 4))
        bar.pack(fill="x")

        ttk.Label(bar, text="模型").pack(side="left")
        self.model_var = tk.StringVar(value=self.client.model)
        cb = ttk.Combobox(bar, textvariable=self.model_var, values=MODELS,
                          width=19, state="readonly")
        cb.pack(side="left", padx=(4, 12))
        cb.bind("<<ComboboxSelected>>", lambda e: self._on_model_change())

        ttk.Label(bar, text="温度").pack(side="left")
        self.temp_var = tk.StringVar(value="0")
        ttk.Entry(bar, textvariable=self.temp_var, width=5).pack(side="left", padx=(4, 12))

        ttk.Label(bar, text="max_tokens").pack(side="left")
        self.max_var = tk.StringVar(value="2000")
        ttk.Entry(bar, textvariable=self.max_var, width=7).pack(side="left", padx=(4, 12))

        ttk.Label(bar, text="模板").pack(side="left")
        self.tpl_var = tk.StringVar(value="自由对话")
        tpl = ttk.Combobox(bar, textvariable=self.tpl_var, values=list(TEMPLATES.keys()),
                           width=14, state="readonly")
        tpl.pack(side="left", padx=(4, 12))
        tpl.bind("<<ComboboxSelected>>", self._apply_template)

        ttk.Button(bar, text="系统提示", command=self._edit_system).pack(side="left", padx=3)
        ttk.Button(bar, text="清空", command=self._clear).pack(side="left", padx=3)
        ttk.Button(bar, text="导出记录", command=self._save).pack(side="left", padx=3)
        ttk.Button(bar, text="⚙ API 设置", command=self._open_settings).pack(side="left",
                                                                              padx=3)

        self.show_reason_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="显示思考过程",
                        variable=self.show_reason_var).pack(side="right")

    def _build_panes(self):
        paned = ttk.PanedWindow(self.root, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=10, pady=4)

        # ---- 左：对话
        left = ttk.Frame(paned)
        paned.add(left, weight=3)
        ttk.Label(left, text="对话", font=BOLD_FONT).pack(anchor="w", padx=2)
        wrap_l = ttk.Frame(left)
        wrap_l.pack(fill="both", expand=True)
        self.chat = tk.Text(wrap_l, wrap="word", font=UI_FONT, state="disabled",
                            background="#ffffff", relief="flat", padx=8, pady=6)
        sb_l = ttk.Scrollbar(wrap_l, command=self.chat.yview)
        self.chat.configure(yscrollcommand=sb_l.set)
        sb_l.pack(side="right", fill="y")
        self.chat.pack(side="left", fill="both", expand=True)
        self.chat.tag_configure("me", foreground="#0b5fa5", font=BOLD_FONT)
        self.chat.tag_configure("ai", foreground="#1a7f37", font=BOLD_FONT)
        self.chat.tag_configure("meta", foreground="#888888")
        self.chat.tag_configure("body", font=UI_FONT)

        # ---- 右：思考过程
        right = ttk.Frame(paned)
        paned.add(right, weight=2)
        head = ttk.Frame(right)
        head.pack(fill="x")
        ttk.Label(head, text="思考过程（reasoning_content）", font=BOLD_FONT).pack(side="left", padx=2)
        ttk.Button(head, text="复制", width=6,
                   command=self._copy_reasoning).pack(side="right")
        wrap_r = ttk.Frame(right)
        wrap_r.pack(fill="both", expand=True)
        self.reason = tk.Text(wrap_r, wrap="word", font=MONO_FONT, state="disabled",
                              background="#fbfbf6", relief="flat", padx=8, pady=6)
        sb_r = ttk.Scrollbar(wrap_r, command=self.reason.yview)
        self.reason.configure(yscrollcommand=sb_r.set)
        sb_r.pack(side="right", fill="y")
        self.reason.pack(side="left", fill="both", expand=True)
        self.reason.tag_configure("hint", foreground="#999999", font=UI_FONT)

    def _build_input(self):
        box = ttk.Frame(self.root, padding=(10, 0, 10, 4))
        box.pack(fill="both")
        self.input = tk.Text(box, height=5, wrap="word", font=UI_FONT,
                             relief="solid", borderwidth=1)
        self.input.pack(fill="both", expand=True)
        self.input.bind("<Control-Return>", self._send)

        btns = ttk.Frame(box)
        btns.pack(fill="x", pady=(4, 0))
        ttk.Label(btns, text="Ctrl+Enter 发送", foreground="#888888").pack(side="left")
        self.send_btn = ttk.Button(btns, text="发送", command=self._send, width=12)
        self.send_btn.pack(side="right")
        self.stop_btn = ttk.Button(btns, text="停止", command=self._stop, width=8,
                                   state="disabled")
        self.stop_btn.pack(side="right", padx=6)

    def _build_status(self):
        self.status = ttk.Label(self.root, text="", anchor="w", padding=(10, 2),
                                foreground="#444444")
        self.status.pack(fill="x", side="bottom")

    def _set_status(self, text: str):
        self.status.configure(text=text)

    # ---------------------------------------------------------------- 交互
    def _on_model_change(self):
        m = self.model_var.get()
        if m == "deepseek-chat":
            self._set_status("deepseek-chat 走非推理模式：思考过程为空；"
                             "要思维链请用 deepseek-reasoner / deepseek-v4-pro")
        elif self.show_reason_var.get():
            self._set_status("%s：将返回思考过程" % m)

    def _apply_template(self, _evt=None):
        tpl = TEMPLATES.get(self.tpl_var.get(), "")
        if tpl:
            cur = self.input.get("1.0", tk.END).strip()
            self.input.delete("1.0", tk.END)
            self.input.insert("1.0", tpl + (("\n" + cur) if cur else ""))
        self.input.focus_set()

    def _open_settings(self):
        """LLM API 设置：自行填 key/base_url/模型，存项目根 llm_config.json。"""
        try:
            from llm_settings import open_settings
        except Exception as e:
            messagebox.showerror("无法载入设置模块", str(e), parent=self.root)
            return
        old = getattr(self, "_settings_win", None)
        if old is not None:
            try:
                old.win.deiconify()
                old.win.lift()
                return
            except Exception:
                self._settings_win = None
        try:
            self._settings_win = open_settings(self.root, on_saved=self._on_api_saved)
        except Exception as e:
            messagebox.showerror("无法打开设置", str(e), parent=self.root)

    def _on_api_saved(self, cfg: dict):
        """保存后重建客户端，新 key/base_url 立即生效。"""
        try:
            self.client = LLMClient(model=cfg.get("model") or self.client.model)
            self._set_status("API 设置已保存（模型 %s，来源 %s）"
                             % (cfg.get("model"), key_source()))
        except LLMError as e:
            self._set_status("设置已保存，但重建客户端失败：%s" % e)

    def _edit_system(self):
        s = simpledialog.askstring("系统提示", "留空表示不使用系统提示：",
                                   initialvalue=self.system_text, parent=self.root)
        if s is not None:
            self.system_text = s.strip()
            self._set_status("系统提示已%s（%d 字）"
                             % ("设置" if self.system_text else "清除", len(self.system_text)))

    def _clear(self):
        if self.busy:
            return
        self.history.clear()
        self._set_text(self.chat, "")
        self._set_text(self.reason, "")
        self.last_out = None
        self._set_status("已清空")

    def _copy_reasoning(self):
        txt = self.reason.get("1.0", tk.END).strip()
        if not txt:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(txt)
        self._set_status("思考过程已复制到剪贴板（%d 字）" % len(txt))

    def _save(self):
        if not self.history and not self.last_out:
            messagebox.showinfo("导出记录", "还没有对话内容。", parent=self.root)
            return
        path = filedialog.asksaveasfilename(
            parent=self.root, defaultextension=".md",
            initialfile="llm_chat_%s.md" % time.strftime("%Y%m%d_%H%M%S"),
            filetypes=[("Markdown", "*.md"), ("文本", "*.txt")])
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fp:
                fp.write("# DeepSeek 对话记录\n\n")
                fp.write("- 模型：%s\n- 时间：%s\n- 用量：%r\n\n"
                         % (self.model_var.get(), time.strftime("%Y-%m-%d %H:%M:%S"),
                            self.client.usage))
                if self.system_text:
                    fp.write("## 系统提示\n\n%s\n\n" % self.system_text)
                for m in self.history:
                    who = "我" if m["role"] == "user" else "DeepSeek"
                    fp.write("## %s\n\n%s\n\n" % (who, m["content"]))
                if self.last_out and self.last_out.get("reasoning"):
                    fp.write("## 思考过程（最后一次）\n\n%s\n\n"
                             % self.last_out["reasoning"])
            self._set_status("已导出：%s" % path)
        except Exception as e:
            messagebox.showerror("导出失败", str(e), parent=self.root)

    # ---------------------------------------------------------------- 发送
    def _send(self, _evt=None):
        if self.busy:
            return
        text = self.input.get("1.0", tk.END).strip()
        if not text:
            return
        try:
            temp = float(self.temp_var.get() or 0)
        except Exception:
            temp = 0.0
        try:
            mt = int(self.max_var.get() or 0)
        except Exception:
            mt = 0

        self.busy = True
        self.stop_flag = False
        self.send_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.input.delete("1.0", tk.END)

        self._append(self.chat, "\n我 ▸ ", "me")
        self._append(self.chat, text + "\n", "body")
        self._append(self.chat, "DeepSeek ▸ ", "ai")
        self._set_text(self.reason, "")
        self._append(self.reason, "（等待模型思考…）", "hint")

        self.history.append({"role": "user", "content": text})
        self._set_status("请求中… 模型 %s" % self.model_var.get())

        threading.Thread(
            target=self._worker,
            args=(list(self.history), self.model_var.get(), temp, mt or None),
            daemon=True).start()
        self.root.after(40, self._drain)

    def _stop(self):
        self.stop_flag = True
        try:
            self.client.stop()
        except Exception:
            pass
        self._set_status("已请求停止…")

    def _worker(self, msgs, model, temp, max_tokens):
        try:
            out = self.client.chat_stream(
                msgs, model=model, temperature=temp, max_tokens=max_tokens,
                system=self.system_text or None,
                on_reasoning=lambda t: self.q.put(("r", t)),
                on_content=lambda t: self.q.put(("c", t)),
                stop_flag=lambda: self.stop_flag)
            self.q.put(("done", out))
        except LLMError as e:
            self.q.put(("err", str(e)))
        except Exception as e:
            self.q.put(("err", "%s: %s" % (type(e).__name__, e)))

    def _drain(self):
        """主线程：批量消费队列并刷新界面（合并同类型块，避免频繁 insert）。"""
        buf_r: list = []
        buf_c: list = []
        done = None
        err = None
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "r":
                    buf_r.append(payload)
                elif kind == "c":
                    buf_c.append(payload)
                elif kind == "done":
                    done = payload
                    break
                elif kind == "err":
                    err = payload
                    break
        except queue.Empty:
            pass

        if buf_r and self.show_reason_var.get():
            self._replace_hint()
            self._append(self.reason, "".join(buf_r), None, autoscroll=True)
        if buf_c:
            self._append(self.chat, "".join(buf_c), "body", autoscroll=True)

        if err is not None:
            self._append(self.chat, "\n[错误] %s\n" % err, "meta")
            self._finish(None, err)
            return
        if done is not None:
            self._finish(done, None)
            return
        if self.busy:
            self.root.after(40, self._drain)

    def _finish(self, out, err):
        self.busy = False
        self.send_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        if out is not None:
            self.last_out = out
            content = out.get("content") or ""
            self.history.append({"role": "assistant", "content": content})
            if not content.strip():
                self._append(self.chat, "（无正文输出）", "meta")
            self._append(self.chat, "\n", None)
            u = out.get("usage") or {}
            tk_txt = ("tokens %s/%s" % (u.get("prompt_tokens", "?"),
                                        u.get("completion_tokens", "?"))
                      if u else "tokens 未返回")
            rlen = len(out.get("reasoning") or "")
            self._set_status(
                "%s｜%s｜耗时 %.1fs｜思考 %d 字｜输出 %d 字｜累计 %r"
                % ("已停止" if out.get("stopped") else "完成", tk_txt,
                   out.get("seconds", 0.0), rlen, len(content), self.client.usage))
        else:
            self._set_status("失败：%s" % (err or "未知错误"))

    # ---------------------------------------------------------------- 文本工具
    def _set_text(self, widget: tk.Text, s: str):
        widget.configure(state="normal")
        widget.delete("1.0", tk.END)
        if s:
            widget.insert(tk.END, s)
        widget.configure(state="disabled")

    def _append(self, widget: tk.Text, s: str, tag=None, autoscroll=True):
        widget.configure(state="normal")
        widget.insert(tk.END, s, tag or ())
        widget.configure(state="disabled")
        if autoscroll:
            widget.see(tk.END)

    def _replace_hint(self):
        """首次收到思考内容时，清掉「等待模型思考…」提示。"""
        cur = self.reason.get("1.0", tk.END).strip()
        if cur.startswith("（等待模型思考"):
            self._set_text(self.reason, "")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="DeepSeek LLM 客户端 GUI")
    ap.add_argument("--model", default="deepseek-reasoner", help="初始模型")
    ap.add_argument("--system", default="", help="初始系统提示")
    ap.add_argument("--trace", default="", help="把每次调用（含思考过程）追加写入该 jsonl")
    args = ap.parse_args(argv)

    try:
        client = LLMClient(model=args.model, trace_file=args.trace or None)
    except LLMError as e:
        # 没有 key 时也给出一个能看懂的窗口，而不是直接崩
        r = tk.Tk()
        r.withdraw()
        messagebox.showerror("无法启动", str(e))
        return 2

    root = tk.Tk()
    LLMGui(root, client, system_prompt=args.system)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
