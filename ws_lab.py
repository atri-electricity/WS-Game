# -*- coding: utf-8 -*-
"""AI 模拟控制台 —— 集成在桌面对战客户端内的三合一面板。

打开方式：ws_client.py 开始页「🧪 AI 模拟控制台」按钮（Toplevel 窗口，不阻塞主界面）。

功能：
  ① 卡组配置：双方卡组下拉（官方库 / 电锯人 / 自定义）+ 张数·系列·已绑定策略预览
              + 一键交换双方卡组
  ② 模拟控制：开始 / 暂停 / 继续 / 停止 / 慢速 AI + 实时状态（回合·阶段·双方场面·日志尾部）
  ③ LLM 教练：读取当前对局日志 → DeepSeek 流式分析（思考过程实时滚动）
              → 生成新的 ai_profiles 配置 → 一键用于下一局

尺寸与缩放：
  · 窗口尺寸按屏幕比例自适应（并居中），大小可自由拖拽；
  · 布局用 grid 权重分配空间 —— 拖大窗口时状态区/日志区/思考过程区会跟着长高；
  · 字号取主界面当前缩放档位（ws.tkui.SZ），与棋盘界面保持一致。

设计约束：
  · 不改动引擎与既有客户端逻辑：对局仍由 ws_client.TkSession 驱动、主窗口渲染，
    本面板只做「配置 + 控制 + 教练」；
  · 所有网络调用在后台线程，UI 更新统一经 queue 回主线程（tkinter 非线程安全）；
  · 教练部分复用 tools/llm_coach.py 的 prompt 构建与 profile 应用逻辑。
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
import hashlib
import tkinter as tk
from tkinter import messagebox, ttk

_HERE = os.path.dirname(os.path.abspath(__file__))
_TOOLS = os.path.join(_HERE, "tools")
for _p in (_HERE, _TOOLS):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from llm_client import LLMClient, LLMError, key_source        # noqa: E402

try:                                                          # 跟随主界面缩放档位
    from ws.tkui import SZ
except Exception:                                             # 独立运行时退化为 1:1
    def SZ(v):
        return max(1, int(v))


# 配色与主界面一致
BG = "#1a1d24"
BG2 = "#232833"
FG = "#e8e8ea"
DIM = "#9aa0ad"
GOLD = "#e8c35a"
GREEN = "#6f8f5f"
BLUE = "#39415a"
RED = "#8f5f5f"

MODELS = ["deepseek-reasoner", "deepseek-v4-pro", "deepseek-flash", "deepseek-chat"]

# 策略下拉的两个特殊选项（其余为 ai_profiles/*.txt 文件名）
PROF_AUTO = "自动（按卡组匹配）"
PROF_NONE = "无策略（纯启发式）"

# 分析范围（下拉）；「上一轮连跑」的局数随每轮连跑动态变化
SCOPE_CUR = "当前局"
SCOPE_LAST_RUN = "上一轮连跑"
SCOPE_ALL = "全部历史"

# 历史日志保留上限（供跨局分析）。之前是 60——跑 100 局时「上一轮」只能分析到 60 局，
# 这是 bug；提高到 400 局，同时单局日志截断以控内存。
HISTORY_MAX = 400       # 最多保留多少局的日志
LOG_KEEP = 400          # 每局日志最多保留多少行

# 行高权重：拖大窗口时这几块按比例增长
ROW_WEIGHTS = {"head": 0, "decks": 0, "control": 1, "coach": 2, "status": 0}

# 无头连跑的 UI 节流。
# 之前 _drain 一次把队列排空，而且每局都重排一次日志文本框：worker 产出快于主线程消费时
# 队列积压，一次 _drain 要跑很久且中途无法重绘 —— 进度条就会「长时间不动、然后猛跳一截」。
# 现在限制单次处理的局数 + 日志按时间节流，保证主线程每 40ms 都能回到 Tk 事件循环重绘。
DRAIN_HL_MAX = 4        # 单次 _drain 最多处理几局无头结果，其余留给下一轮
LOG_RENDER_MIN = 1.5    # 无头连跑时「日志尾部」最快多久重绘一次（秒）
GIL_YIELD = 0.012       # 无头 worker 每跑完一局让出 GIL 的时间（秒），保证 UI 实时

def _deck_families(ids) -> str:
    """卡组里出现最多的系列前缀（用于下拉旁的信息预览）。"""
    from collections import Counter
    c = Counter()
    for cid in ids or []:
        pref = str(cid).split("/")[0] if "/" in str(cid) else str(cid)[:3]
        c[pref] += 1
    if not c:
        return "—"
    return "、".join("%s×%d" % (k, v) for k, v in c.most_common(3))


class SimulationConsole:
    """三合一控制台。client 为 ws_client.Client 实例。"""

    def __init__(self, client):
        self.client = client
        self.q: "queue.Queue" = queue.Queue()
        self._alive = True
        self.paused = False
        self.coach_stop = False
        self.coach_busy = False
        self.llm = None
        self.last_profile_path = ""
        self.rounds = 0
        # ---- 连跑与战绩统计 ----
        self.auto_left = 0                     # 连跑剩余局数（0 = 未在连跑）
        self.auto_total = 0
        self.tally = {"AI-1": 0, "AI-2": 0, "平": 0}
        self._counted = None                   # 已统计过的 session（防止重复计数）
        # ---- 教练素材：每局结束时存档日志，支持跨局分析 ----
        self.history_logs = []                 # [(局号, 胜者, [日志行]), ...]
        # ---- 无头连跑（不打开棋盘，直接跑引擎）----
        self.headless_stop = False
        self.headless_done = 0
        self.headless_rounds = 0
        self.headless_t0 = 0.0
        self.headless_running = False
        self._last_log_render = 0.0            # 日志尾部上次重绘时间（节流用）
        self.prof_desc = {}                    # 本局实际使用的策略描述（AI-1/AI-2）
        # ---- 连跑区间：供「上一轮连跑（N 局）」分析范围使用 ----
        # 用「累计局数」而不是 history_logs 下标——日志有保留上限，
        # 下标会被截断，导致大轮连跑（>上限）算出错误的局数。
        self.run_start_seq = 0                 # 本轮连跑开始时的累计局数
        self.last_run_n = 0                    # 上一轮连跑实际完成的对局数
        self.total_matches = 0                 # 累计完成的对局数（不受日志截断影响）

        # 字体按当前界面缩放档位生成（SZ 读运行时全局 UI_SCALE，故必须在这里算）
        self.F_TITLE = ("Microsoft YaHei", SZ(15), "bold")
        self.F_UI = ("Microsoft YaHei", SZ(11))
        self.F_BTN = ("Microsoft YaHei", SZ(11), "bold")
        self.F_T = ("Microsoft YaHei", SZ(11), "bold")
        self.F_S = ("Microsoft YaHei", SZ(9))
        self.F_MONO = ("Consolas", SZ(9))

        self.win = tk.Toplevel(client.app.root)
        self.win.title("AI 模拟控制台 · 卡组 / 对局 / LLM 教练")
        self.win.configure(bg=BG)
        # 保持在主窗口之上：进入对局界面后主窗口会变大并抢焦点，
        # 没有 transient 时控制台会被压到后面（用户会“看不见控制台”）。
        try:
            self.win.transient(client.app.root)
        except Exception:
            pass
        # 标记为「持久工具窗」：主界面 _clear_layout() 清布局时（进入/离开对局）
        # 会销毁 root 的所有子控件，没有这个标记控制台会被一并销毁。
        self.win._persistent_tool = True
        self._apply_geometry()
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self._build()
        self._tick()
        self._drain()

    # ================================================================ 尺寸
    def _apply_geometry(self):
        """按屏幕比例自适应尺寸并居中（比固定尺寸更适配 2K/4K 与小屏）。"""
        try:
            sw = self.win.winfo_screenwidth()
            sh = self.win.winfo_screenheight()
        except Exception:
            sw, sh = 1920, 1080
        # [CONSOLE-2] 与主窗口同口径：优先用**物理**屏幕尺寸（150% 缩放下 Tk 的
        # winfo_screen* 是逻辑值、窗口坐标是物理像素 ⇒ 按逻辑值算会偏左上）
        try:
            from ws.screenutil import physical_screen_size
            _psw, _psh = physical_screen_size(self.win)
            if _psw > 0 and _psh > 0:
                sw, sh = _psw, _psh
        except Exception:
            pass
        w = int(min(max(sw * 0.62, 1080), 1680))
        h = int(min(max(sh * 0.86, 820), 1400))
        # [CONSOLE-2] 屏幕正中（原先垂直 42% 偏上）
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2)
        self.win.geometry("%dx%d+%d+%d" % (w, h, x, y))
        self.win.minsize(min(SZ(980), int(sw * 0.82)), min(SZ(700), int(sh * 0.82)))

    # ================================================================ 布局
    def _build(self):
        self.win.columnconfigure(0, weight=1)
        for r, key in enumerate(("head", "decks", "control", "coach", "status")):
            self.win.rowconfigure(r, weight=ROW_WEIGHTS[key])

        # ---- 标题
        head = tk.Frame(self.win, bg=BG)
        head.grid(row=0, column=0, sticky="ew", padx=SZ(12), pady=(SZ(8), SZ(2)))
        tk.Label(head, text="🧪 AI 模拟控制台", bg=BG, fg=GOLD,
                 font=self.F_TITLE).pack(side="left")
        self.topmost_var = tk.BooleanVar(value=False)
        tk.Checkbutton(head, text="📌 置顶", variable=self.topmost_var,
                       command=self._toggle_topmost, bg=BG, fg=DIM, selectcolor=BG2,
                       activebackground=BG, activeforeground=FG,
                       font=self.F_S).pack(side="right", padx=SZ(6))
        tk.Button(head, text="↔ 靠右停靠", command=self._dock_right, bg=BLUE, fg=FG,
                  font=self.F_S, bd=0, padx=SZ(8), pady=SZ(2)).pack(side="right",
                                                                   padx=SZ(6))
        tk.Button(head, text="⚙ API", command=self._open_api_settings, bg=BLUE, fg=FG,
                  font=self.F_S, bd=0, padx=SZ(8), pady=SZ(2)).pack(side="right",
                                                                   padx=SZ(6))
        tk.Label(head, text="key: %s" % key_source(), bg=BG, fg=DIM,
                 font=self.F_S).pack(side="right", padx=SZ(8))

        self._section_decks(row=1, weight=ROW_WEIGHTS["decks"])
        self._section_control(row=2, weight=ROW_WEIGHTS["control"])
        self._section_coach(row=3, weight=ROW_WEIGHTS["coach"])

        self.status = tk.Label(self.win, text="就绪", bg=BG, fg=DIM, anchor="w",
                               font=self.F_S, padx=SZ(12), pady=SZ(3))
        self.status.grid(row=4, column=0, sticky="ew")

    def _panel(self, title: str, row: int, weight: int = 0) -> tk.Frame:
        """一个带标题的面板；返回内部容器（fill=both, expand=True）。"""
        self.win.rowconfigure(row, weight=weight)
        outer = tk.Frame(self.win, bg=BG2, highlightbackground="#333a48",
                         highlightthickness=1)
        outer.grid(row=row, column=0, sticky="nsew", padx=SZ(10), pady=(SZ(4), 0))
        tk.Label(outer, text=title, bg=BG2, fg=FG, font=self.F_T,
                 anchor="w").pack(fill="x", padx=SZ(10), pady=(SZ(6), 0))
        inner = tk.Frame(outer, bg=BG2)
        inner.pack(fill="both", expand=True, padx=SZ(10), pady=(SZ(4), SZ(8)))
        return inner

    # ---------------------------------------------------------------- ① 卡组
    def _section_decks(self, row: int, weight: int = 0):
        box = self._panel("① 对局卡组", row, weight)

        self.d1_var = tk.StringVar()
        self.d2_var = tk.StringVar()
        opts = self._deck_names()

        for idx, (label, var, gold) in enumerate((("AI-1", self.d1_var, GOLD),
                                                  ("AI-2", self.d2_var, GOLD))):
            r = tk.Frame(box, bg=BG2)
            r.pack(fill="x", pady=SZ(1))
            tk.Label(r, text=label, bg=BG2, fg=gold, font=self.F_UI, width=5,
                     anchor="w").pack(side="left")
            menu = tk.OptionMenu(r, var, *opts)
            menu.configure(bg=BLUE, fg=FG, font=self.F_UI, width=26, anchor="w",
                           highlightthickness=0, activebackground=BLUE,
                           padx=SZ(6), pady=SZ(2))
            menu["menu"].configure(font=self.F_UI)
            menu.pack(side="left")
            # 策略下拉：自动 / 无策略 / 各 ai_profiles/*.txt（显式指定，不靠文件名猜测）
            pvar = tk.StringVar(value=PROF_AUTO)
            pmenu = tk.OptionMenu(r, pvar, *self._profile_choices())
            pmenu.configure(bg=BLUE, fg=FG, font=self.F_S, width=22, anchor="w",
                            highlightthickness=0, activebackground=BLUE,
                            padx=SZ(4), pady=SZ(1))
            pmenu["menu"].configure(font=self.F_S)
            pmenu.pack(side="left", padx=SZ(4))
            info = tk.Label(r, text="", bg=BG2, fg=DIM, font=self.F_S, anchor="w")
            info.pack(side="left", padx=SZ(6))
            if idx == 0:
                self.m1, self.info1, self.p1_var = menu, info, pvar
                self.pm1 = pmenu
            else:
                self.m2, self.info2, self.p2_var = menu, info, pvar
                self.pm2 = pmenu

        r3 = tk.Frame(box, bg=BG2)
        r3.pack(fill="x", pady=(SZ(6), 0))
        tk.Button(r3, text="⇄ 交换双方卡组", command=self._swap_decks, bg=BLUE,
                  fg=FG, font=self.F_S, bd=0, padx=SZ(10), pady=SZ(3)).pack(side="left")
        tk.Button(r3, text="↻ 刷新卡组列表", command=self._reload_decks, bg=BLUE,
                  fg=FG, font=self.F_S, bd=0, padx=SZ(10), pady=SZ(3)).pack(side="left",
                                                                          padx=SZ(6))
        tk.Button(r3, text="🔍 校验策略", command=self._verify_profiles, bg=BLUE,
                  fg=FG, font=self.F_S, bd=0, padx=SZ(10), pady=SZ(3)).pack(side="left",
                                                                           padx=SZ(6))
        tk.Label(r3, text="策略选「自动」=按卡组名匹配；要指定具体配置就用卡组右边的下拉",
                 bg=BG2, fg=DIM, font=self.F_S).pack(side="left", padx=SZ(8))

        # 默认值：沿用主界面当前选择
        try:
            self.d1_var.set(self.client.deck1_var.get())
            self.d2_var.set(self.client.deck2_var.get())
        except Exception:
            if opts:
                self.d1_var.set(opts[0])
                self.d2_var.set(opts[-1] if len(opts) > 1 else opts[0])
        self.d1_var.trace_add("write", lambda *_: self._update_deck_info())
        self.d2_var.trace_add("write", lambda *_: self._update_deck_info())
        self.p1_var.trace_add("write", lambda *_: self._update_deck_info())
        self.p2_var.trace_add("write", lambda *_: self._update_deck_info())
        self._update_deck_info()

    # ---------------------------------------------------------------- 分析范围
    def _scope_choices(self):
        """分析范围下拉：有上一轮连跑时插入「上一轮连跑（N 局）」，N 为实际完成局数。"""
        opts = [SCOPE_CUR]
        if self.last_run_n > 0:
            opts.append("%s（%d 局）" % (SCOPE_LAST_RUN, self.last_run_n))
        opts += ["最近 3 局", "最近 5 局", SCOPE_ALL]
        return opts

    def _refresh_scope_options(self):
        """连跑结束后刷新下拉（局数变了）；若当前停在旧的那项则自动跟到新项。"""
        try:
            cur = self.scope_var.get()
            opts = self._scope_choices()
            self.scope_cb.configure(values=opts)
            if cur not in opts:
                if self.last_run_n > 0 and cur.startswith(SCOPE_LAST_RUN):
                    self.scope_var.set(opts[1])
                else:
                    self.scope_var.set(SCOPE_CUR)
        except Exception:
            pass

    # ---------------------------------------------------------------- 策略（ai_profiles）
    def _refresh_profile_options(self):
        """重建「策略」下拉选项。

        之前下拉只在窗口构建时读一次目录，LLM 新生成的配置选不到（需重启客户端），
        这是真 bug——生成完成后必须刷新一次。
        """
        try:
            opts = self._profile_choices()
            for var, menu in ((self.p1_var, self.pm1), (self.p2_var, self.pm2)):
                cur = var.get()
                m = menu["menu"]
                m.delete(0, "end")
                for o in opts:
                    m.add_command(label=o, command=lambda v=o, var=var: var.set(v))
                if cur not in opts:      # 当前选中的已不存在（被删/改名）→ 回退自动
                    var.set(PROF_AUTO)
            return opts
        except Exception:
            return []
    def _profile_choices(self):
        """策略下拉选项：自动 / 无策略 / ai_profiles 下所有 .txt。"""
        names = []
        try:
            from ws.ai_profile import profile_dir
            d = profile_dir()
            if os.path.isdir(d):
                names = sorted(f for f in os.listdir(d) if f.endswith(".txt"))
        except Exception:
            names = []
        return [PROF_AUTO, PROF_NONE] + names

    @staticmethod
    def _profile_summary(prof, path=None) -> str:
        """策略指纹：卡数/键数 + 文件修改时间 + 内容 md5 前 6 位。

        内容指纹用来确认「这一局用的到底是哪一版」——改了 profile 文件指纹就会变。
        """
        if prof is None:
            return ""
        prios = getattr(prof, "card_prios", {}) or {}
        ncards = len(prios)
        nkeys = sum(len(v or {}) for v in prios.values())
        extra = ""
        if path and os.path.isfile(path):
            try:
                mt = time.strftime("%m-%d %H:%M", time.localtime(os.path.getmtime(path)))
                with open(path, "rb") as fp:
                    h = hashlib.md5(fp.read()).hexdigest()[:6]
                extra = "·%s·#%s" % (mt, h)
            except Exception:
                pass
        return "（%d卡/%d键%s）" % (ncards, nkeys, extra)

    def _resolve_profile(self, choice: str, deck_display: str):
        """把策略下拉选择解析成 (profile 或 None, 描述文本)。"""
        try:
            import ws_client as WC
        except Exception as e:
            return None, "无法载入 ws_client：%s" % e
        if choice == PROF_NONE:
            return None, "无策略（纯启发式）"
        if (not choice) or choice == PROF_AUTO:
            try:
                p = WC.profile_for(deck_display)
            except Exception as e:
                return None, "自动匹配失败：%s" % e
            if p is None:
                return None, "自动→未匹配到配置（=纯启发式）"
            return p, "自动→%s" % self._profile_summary(p)
        try:
            from ws.ai_profile import AIProfile, profile_dir
            path = os.path.join(profile_dir(), choice)
            p = AIProfile.load(path)
            return p, "%s%s" % (choice, self._profile_summary(p, path))
        except Exception as e:
            return None, "%s 加载失败（%s）→ 退化为纯启发式" % (choice, e)

    def _verify_profiles(self):
        """校验策略：「当前选择 → 实际会加载什么」写入结论区（含路径/指纹，可核对）。"""
        lines = ["=== 策略校验（当前选择 → 实际生效）==="]
        for tag, deck_var, pvar in (("AI-1", self.d1_var, self.p1_var),
                                    ("AI-2", self.d2_var, self.p2_var)):
            prof, desc = self._resolve_profile(pvar.get(), deck_var.get())
            lines.append("[%s] 卡组: %s" % (tag, deck_var.get()))
            lines.append("     下拉: %s" % pvar.get())
            lines.append("     生效: %s" % desc)
            lines.append("     指纹: %s" % (self._profile_summary(prof) or "（无策略）"))
        lines.append("")
        lines.append("说明：开局/连跑时按上面结果显式加载（不再靠文件名猜测）；")
        lines.append("      显示「未匹配」或「退化」= 该卡组没绑定策略配置。")
        lines.append("")
        lines.append("ai_profiles 目录：")
        try:
            from ws.ai_profile import AIProfile, profile_dir
            d = profile_dir()
            for f in sorted(os.listdir(d)):
                if not f.endswith(".txt"):
                    continue
                fp = os.path.join(d, f)
                prof = None
                try:
                    prof = AIProfile.load(fp)
                except Exception:
                    pass
                dn = getattr(prof, "deck_name", "?") if prof is not None else "（读取失败）"
                lines.append("  %-28s deck=%-22s %s"
                             % (f, dn, self._profile_summary(prof, fp)))
        except Exception as e:
            lines.append("  读取目录失败：%s" % e)
        self._set_text(self.reason, "")
        self._set_text(self.advice, "\n".join(lines))
        self._set_status("策略校验完成（详见「教练结论」区）")

    def _deck_names(self):
        try:
            import ws_client as WC
            names = list(WC._decks.keys())
        except Exception:
            names = []
        return names or ["（无牌组）"]

    def _reload_decks(self):
        """重建卡组下拉（新增 decks/*.txt 后无需重启客户端）。"""
        try:
            import ws_client as WC
            WC.rebuild_cards()          # 会重新 collect_decks
            names = list(WC._decks.keys())
        except Exception as e:
            messagebox.showerror("刷新失败", str(e), parent=self.win)
            return
        for var, menu in ((self.d1_var, self.m1), (self.d2_var, self.m2)):
            m = menu["menu"]
            m.delete(0, "end")
            for n in names:
                m.add_command(label=n, command=lambda v=n, var=var: var.set(v))
            if names and var.get() not in names:   # 卡组列表为空时不要下标越界
                var.set(names[0])
        self._update_deck_info()
        self._refresh_profile_options()      # 手动放入的新策略文件也能立即选到
        self._set_status("卡组列表已刷新：%d 个" % len(names))

    def _deck_stat(self, name: str):
        """(张数, 系列摘要, 绑定的策略配置名)。"""
        try:
            import ws_client as WC
            ids = WC._decks.get(name) or []
            prof = WC.profile_for(name)
            pname = getattr(prof, "name", "") if prof is not None else ""
            return len(ids), _deck_families(ids), pname
        except Exception:
            return 0, "—", ""

    def _update_deck_info(self):
        for var, lbl, pvar in ((self.d1_var, self.info1, self.p1_var),
                               (self.d2_var, self.info2, self.p2_var)):
            n, fam, _prof = self._deck_stat(var.get())
            _p, desc = self._resolve_profile(pvar.get(), var.get())
            lbl.configure(text="%d 张 · %s ｜ 生效: %s" % (n, fam, desc))

    def _swap_decks(self):
        a, b = self.d1_var.get(), self.d2_var.get()
        self.d1_var.set(b)
        self.d2_var.set(a)

    # ---------------------------------------------------------------- ② 控制
    def _section_control(self, row: int, weight: int = 1):
        box = self._panel("② 模拟控制", row, weight)

        head = tk.Frame(box, bg=BG2)
        head.pack(fill="x")
        self.start_btn = tk.Button(head, text="▶ 开始 / 重开一局", command=self._start,
                                   bg=GREEN, fg="#ffffff", font=self.F_BTN, bd=0,
                                   padx=SZ(16), pady=SZ(5))
        self.start_btn.pack(side="left")
        self.pause_btn = tk.Button(head, text="⏸ 暂停", command=self._toggle_pause,
                                   bg=GOLD, fg="#1a1d24", font=self.F_BTN, bd=0,
                                   padx=SZ(16), pady=SZ(5), state="disabled")
        self.pause_btn.pack(side="left", padx=SZ(6))
        self.stop_btn = tk.Button(head, text="⏹ 停止", command=self._stop,
                                  bg=RED, fg="#ffffff", font=self.F_BTN, bd=0,
                                  padx=SZ(16), pady=SZ(5), state="disabled")
        self.stop_btn.pack(side="left", padx=SZ(6))

        # 连跑 N 局 + 胜率统计（批量验证 AI 强度）
        run_row = tk.Frame(box, bg=BG2)
        run_row.pack(fill="x", pady=(SZ(5), 0))
        tk.Label(run_row, text="连跑", bg=BG2, fg=FG, font=self.F_S).pack(side="left")
        self.auto_var = tk.StringVar(value="10")
        tk.Entry(run_row, textvariable=self.auto_var, width=5,
                 font=self.F_S).pack(side="left", padx=SZ(4))
        tk.Label(run_row, text="局", bg=BG2, fg=FG, font=self.F_S).pack(side="left")
        self.auto_btn = tk.Button(run_row, text="▶ 连跑", command=self._auto_run,
                                  bg=GREEN, fg="#ffffff", font=self.F_S, bd=0,
                                  padx=SZ(12), pady=SZ(3))
        self.auto_btn.pack(side="left", padx=SZ(6))
        self.tally_lbl = tk.Label(run_row, text="战绩：—", bg=BG2, fg=GOLD,
                                  font=self.F_S)
        self.tally_lbl.pack(side="left", padx=SZ(10))
        # 无头连跑：不切换棋盘界面、不做渲染，速度提升几十倍
        self.headless_var = tk.BooleanVar(value=True)
        tk.Checkbutton(run_row, text="无头（不显示棋盘）", variable=self.headless_var,
                       bg=BG2, fg=FG, selectcolor=BLUE, activebackground=BG2,
                       activeforeground=FG, font=self.F_S).pack(side="left", padx=SZ(6))

        # 连跑进度条（实时显示 N/M 与百分比）
        prog_row = tk.Frame(box, bg=BG2)
        prog_row.pack(fill="x", pady=(SZ(4), 0))
        self.prog = ttk.Progressbar(prog_row, orient="horizontal", mode="determinate",
                                    maximum=1, value=0)
        self.prog.pack(side="left", fill="x", expand=True)
        self.prog_lbl = tk.Label(prog_row, text="未开始连跑", bg=BG2, fg=DIM,
                                 font=self.F_S, width=46, anchor="w")
        self.prog_lbl.pack(side="left", padx=SZ(8))

        self.slow_var = tk.BooleanVar(value=False)
        tk.Checkbutton(head, text="🐢 慢速（每步 0.8s）", variable=self.slow_var,
                       command=self._toggle_slow, bg=BG2, fg=FG, selectcolor=BLUE,
                       activebackground=BG2, activeforeground=FG,
                       font=self.F_S).pack(side="left", padx=SZ(10))

        self.state_lbl = tk.Label(box, text="状态：未开始", bg=BG2, fg=FG,
                                  font=self.F_UI, anchor="w", justify="left")
        self.state_lbl.pack(fill="x", pady=(SZ(6), SZ(2)))

        self.stage_lbl = tk.Label(box, text="", bg=BG2, fg=DIM, font=self.F_MONO,
                                  anchor="w", justify="left")
        self.stage_lbl.pack(fill="x")

        tk.Label(box, text="日志尾部", bg=BG2, fg=DIM, font=self.F_S,
                 anchor="w").pack(fill="x", pady=(SZ(4), 0))
        wrap = tk.Frame(box, bg="#151820")
        wrap.pack(fill="both", expand=True, pady=(SZ(2), 0))
        wrap.columnconfigure(0, weight=1)
        wrap.rowconfigure(0, weight=1)
        self.log_box = tk.Text(wrap, height=4, bg="#151820", fg="#c8cdd6",
                               font=self.F_MONO, relief="flat", wrap="none")
        sb = ttk.Scrollbar(wrap, command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=sb.set)
        self.log_box.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        self.log_box.configure(state="disabled")

    def _start(self, quiet: bool = False) -> bool:
        d1, d2 = self.d1_var.get(), self.d2_var.get()
        if not d1 or not d2 or d1.startswith("（"):
            if not quiet:
                messagebox.showwarning("无法开始", "请先选择双方卡组。", parent=self.win)
            return False
        # 仅在「对局还在进行」时确认；已结束的直接重开（支持连续多局/连跑）
        s = self._session()
        if (not quiet) and s is not None and not getattr(s, "done", False):
            if not messagebox.askyesno("重新开始", "当前对局还在进行，重新开始？",
                                       parent=self.win):
                return False
        self._stop(quiet=True)
        # 同步到主界面变量并复用主界面启动逻辑（含布局切换）
        p1, d1desc = self._resolve_profile(self.p1_var.get(), d1)
        p2, d2desc = self._resolve_profile(self.p2_var.get(), d2)
        try:
            self.client.mode_var.set(2)          # AI vs AI
            self.client.deck1_var.set(d1)
            self.client.deck2_var.set(d2)
            # 显式注入策略：可视化对局与无头连跑用同一份选择（不再靠文件名猜测）
            self.client._profile_override = {0: p1, 1: p2}
            self.client._start()
        except Exception as e:
            if quiet:
                self._set_status("开始失败：%s" % e)
            else:
                messagebox.showerror("开始失败", str(e), parent=self.win)
            return False
        self.paused = False
        self.pause_btn.configure(text="⏸ 暂停", state="normal")
        self.stop_btn.configure(state="normal")
        self.rounds += 1
        if self.auto_total == 0:                 # 非连跑：进度条标记为单局模式
            self._progress_set(0, 1, " 单局模式（未连跑）")
        if not quiet:
            self._set_status("第 %d 局已开始：%s  vs  %s" % (self.rounds, d1, d2))
        # 主窗口切到对局界面后会把控制台压到后面，等布局稳定后重新抬到前面
        self._safe_after(350, self.focus)
        return True

    def _toggle_pause(self):
        self.paused = not self.paused
        try:
            self.client._toggle_pause(self.paused)
        except Exception as e:
            self._set_status("暂停切换失败：%s" % e)
            return
        self.pause_btn.configure(text="▶ 继续" if self.paused else "⏸ 暂停")
        self._set_status("已暂停（AI 停在当前操作）" if self.paused else "已继续")

    def _toggle_slow(self):
        try:
            self.client._toggle_slow(bool(self.slow_var.get()))
            self._set_status("慢速：%s" % ("开" if self.slow_var.get() else "关"))
        except Exception as e:
            self._set_status("慢速切换失败：%s" % e)

    def _stop(self, quiet: bool = False):
        try:
            self.client._stop_session()
        except Exception as e:
            if not quiet:
                self._set_status("停止失败：%s" % e)
        # 关键：清掉 session 引用。Client._stop_session() 不会置 None（只有 _show_start 会），
        # 不清的话第二次「开始模拟」会被误判为「已有对局」而反复弹确认框。
        try:
            self.client.session = None
        except Exception:
            pass
        self.paused = False
        self.pause_btn.configure(text="⏸ 暂停", state="disabled")
        self.headless_stop = True          # 无头连跑也一并停止
        self.stop_btn.configure(state="disabled")
        if not quiet:
            self._set_status("已停止")

    # ---------------------------------------------------------------- 连跑与战绩
    def _progress_set(self, done, total, extra=""):
        """更新连跑进度条与文本（done/total + 百分比）。"""
        try:
            total = max(1, int(total or 0))
            done = max(0, min(int(done or 0), total))
            self.prog.configure(maximum=total, value=done)
            self.prog_lbl.configure(
                text="%d/%d（%.0f%%）%s" % (done, total, 100.0 * done / total, extra),
                fg=GREEN if done >= total else GOLD)
        except Exception:
            pass

    def _tally_text(self) -> str:
        t = self.tally
        tot = t["AI-1"] + t["AI-2"] + t["平"]
        if not tot:
            return "战绩：—"
        return ("战绩：共 %d 局｜AI-1 胜 %d（%.0f%%）｜AI-2 胜 %d（%.0f%%）｜平 %d"
                % (tot, t["AI-1"], 100.0 * t["AI-1"] / tot,
                   t["AI-2"], 100.0 * t["AI-2"] / tot, t["平"]))

    def _on_match_done(self, s):
        """一局结束：统计胜负 + 存档日志（供教练跨局分析）+ 推进连跑。"""
        if getattr(self, "_counted", None) is s:
            return                       # 同一局只统计一次（_tick 会反复调到）
        self._counted = s
        winner = getattr(s, "winner", None)
        key = "平" if not winner else ("AI-1" if "1" in str(winner) else "AI-2")
        self.tally[key] += 1
        logs = list(getattr(s, "logs", []) or [])
        self.history_logs.append((self.total_matches + 1, winner or "平局",
                                  list(logs)[-LOG_KEEP:]))
        self.total_matches += 1
        if len(self.history_logs) > HISTORY_MAX:
            self.history_logs = self.history_logs[-HISTORY_MAX:]
        self.tally_lbl.configure(text=self._tally_text())
        if self.auto_total > 0:                      # 处于连跑流程
            self.auto_left -= 1
            self._progress_set(self.total_matches - self.run_start_seq,
                               self.auto_total, " 可视化连跑中")
            if self.auto_left > 0:
                self._set_status("连跑中…剩 %d 局｜%s"
                                 % (self.auto_left, self._tally_text()))
                self._safe_after(400, lambda: self._start(quiet=True))
            else:
                n = self.auto_total
                self.auto_total = 0
                self.auto_left = 0
                self.auto_btn.configure(text="▶ 连跑")
                # 可视化连跑同样固化局数并刷新分析范围下拉
                self.last_run_n = max(0, self.total_matches - self.run_start_seq)
                self._refresh_scope_options()
                self._progress_set(n, n, " 已完成")
                self._set_status("连跑结束（%d 局）｜%s" % (n, self._tally_text()))

    def _auto_run(self):
        """连跑 N 局：每局结束自动开下一局，并累计胜率（再点一次=停止）。"""
        if self.auto_total > 0:                      # 正在连跑 -> 点一下停止
            self.auto_total = 0
            self.auto_left = 0
            self.headless_stop = True                # 无头线程也一并停
            self.auto_btn.configure(text="▶ 连跑")
            self._set_status("已停止连跑｜%s" % self._tally_text())
            return
        try:
            n = max(1, min(200, int(self.auto_var.get())))
        except Exception:
            n = 10
        self.auto_var.set(str(n))
        s = self._session()
        if s is not None and getattr(s, "done", False):
            self._on_match_done(s)                   # 已结束的那局先计入战绩
        self.tally = {"AI-1": 0, "AI-2": 0, "平": 0}
        self.tally_lbl.configure(text=self._tally_text())
        self.run_start_seq = self.total_matches      # 记录本轮连跑起点（供分析范围）
        self._progress_set(0, n, " 连跑中…")
        self.auto_total = n
        self.auto_left = n
        self.auto_btn.configure(text="■ 停止连跑")
        if bool(self.headless_var.get()) and self._start_headless(n):
            self._set_status("无头连跑开始：共 %d 局（不显示棋盘，速度快）" % n)
            return
        if not self._start(quiet=True):
            self.auto_total = 0
            self.auto_left = 0
            self.auto_btn.configure(text="▶ 连跑")
            return
        self._set_status("连跑开始：共 %d 局（每局结束自动开下一局）" % n)

    # ---------------------------------------------------------------- 无头连跑
    def _start_headless(self, n: int) -> bool:
        """启动无头连跑：直接驱动引擎，不创建 TkSession、不渲染棋盘。"""
        try:
            import ws_client as WC
        except Exception as e:
            self._set_status("载入 ws_client 失败：%s" % e)
            return False
        cards = WC._cards
        deck1 = [cards[i] for i in (WC._decks.get(self.d1_var.get()) or []) if i in cards]
        deck2 = [cards[i] for i in (WC._decks.get(self.d2_var.get()) or []) if i in cards]
        if len(deck1) < 40 or len(deck2) < 40:
            self._set_status("卡组可用卡不足，无法无头连跑")
            return False
        try:
            self._stop(quiet=True)      # 停掉可视化对局，避免两套同时跑
        except Exception:
            pass
        self.headless_stop = False
        self.headless_done = 0
        self.headless_rounds = 0
        self.headless_t0 = time.time()
        self.headless_running = True
        # 用「策略」下拉的选择显式加载（不再靠 profile_for 猜——多份配置同一卡组时结果不定）
        p1, d1desc = self._resolve_profile(self.p1_var.get(), self.d1_var.get())
        p2, d2desc = self._resolve_profile(self.p2_var.get(), self.d2_var.get())
        self.prof_desc = {"AI-1": d1desc, "AI-2": d2desc}
        self.prof_lbl.configure(text="本局策略｜AI-1: %s｜AI-2: %s" % (d1desc, d2desc))
        threading.Thread(target=self._headless_worker,
                         args=(n, deck1, deck2, p1, p2, cards),
                         daemon=True).start()
        self._safe_after(40, self._drain)      # 唤醒消息泵（它空闲时会停止自调度）
        return True

    def _headless_worker(self, n, deck1, deck2, prof1, prof2, cards):
        """后台线程：连跑 n 局（无渲染）；结果经队列回主线程。"""
        try:
            from ws.game import Game, PlayerState
            from ws.battle import play_turn
            from ws.ai import AIController
        except Exception as e:
            self.q.put(("hl_err", str(e)))
            return
        for i in range(n):
            if self.headless_stop or not self._alive:
                break
            while self.paused and not self.headless_stop and self._alive:
                time.sleep(0.1)
            if self.headless_stop or not self._alive:
                break
            logs = []
            rounds = 0
            winner = None
            try:
                g = Game(PlayerState("AI-1", list(deck1)), PlayerState("AI-2", list(deck2)),
                         first_player=i % 2, log=logs.append)
                c1 = AIController(g, g.players[0])
                c2 = AIController(g, g.players[1])
                for ctrl, prof in ((c1, prof1), (c2, prof2)):
                    if prof is not None:
                        try:
                            ctrl.load_profile(prof, cards)
                        except Exception:
                            pass
                g.controller_p1 = c1
                g.controller_p2 = c2
                g.shuffle(g.players[0])
                g.shuffle(g.players[1])
                for pl in g.players:
                    g.draw(pl, 5)
                for pl, ctrl in ((g.players[0], c1), (g.players[1], c2)):
                    try:
                        swap = ctrl.decide_mulligan(g, pl)
                    except Exception:
                        swap = []
                    for ci in swap or []:
                        g.move_to(ci, "waitingroom")
                    if swap:
                        g.draw(pl, len(swap))
                for rounds in range(1, 200):
                    if g.game_over() or self.headless_stop or not self._alive:
                        break
                    while self.paused and not self.headless_stop and self._alive:
                        time.sleep(0.1)
                    ctrl = c1 if g.turn_player is g.players[0] else c2
                    g._current_controller = ctrl
                    try:
                        play_turn(g, ctrl)
                    except Exception as e:
                        logs.append("[异常] %s: %s" % (type(e).__name__, e))
                        break
                w = g.final_result()
                winner = w.name if w is not None else None
            except Exception as e:
                logs.append("[异常] %s: %s" % (type(e).__name__, e))
            self.q.put(("hl", (i + 1, winner, logs, rounds)))
            # 关键：主动让出 GIL。worker 是纯 Python 的 CPU 密集循环，会把主线程
            # （Tk 事件循环）饿死——实测主线程 3 秒内只跑了 3 次循环，进度条自然
            # 「长时间不动」。每局让出几毫秒，主线程就能稳定刷新进度与状态。
            time.sleep(GIL_YIELD)
        self.q.put(("hl_done", n))

    def _on_headless_match(self, idx, winner, logs, rounds):
        """主线程：处理一局无头对局的结果（统计 + 存档日志 + 刷状态）。"""
        self.headless_done = idx
        el0 = max(0.001, time.time() - self.headless_t0)
        eta = el0 * max(0, self.auto_total - idx) / max(1, idx)
        self._progress_set(idx, self.auto_total,
                           " 无头连跑中｜已用 %.1fs｜剩约 %.1fs" % (el0, eta))
        self.headless_rounds += rounds
        key = "平" if not winner else ("AI-1" if "1" in str(winner) else "AI-2")
        self.tally[key] += 1
        self.history_logs.append((self.total_matches + 1, winner or "平局",
                                  list(logs)[-LOG_KEEP:]))
        self.total_matches += 1
        if len(self.history_logs) > HISTORY_MAX:
            self.history_logs = self.history_logs[-HISTORY_MAX:]
        self.tally_lbl.configure(text=self._tally_text())
        self.rounds = idx
        now = time.time()
        if now - self._last_log_render >= LOG_RENDER_MIN or idx >= self.auto_total:
            self._last_log_render = now
            self._set_logs(logs[-60:])
        el = max(0.001, time.time() - self.headless_t0)
        self.state_lbl.configure(
            text="无头连跑：%d/%d 局｜%.1f 局/秒｜平均 %.1f 回合｜%s"
                 % (idx, self.auto_total, idx / el,
                    self.headless_rounds / max(1, idx), self._tally_text()))
        self.stage_lbl.configure(
            text="（无头模式：不打开棋盘、不做渲染，直接在引擎里跑完）")

    def _headless_active(self) -> bool:
        return bool(getattr(self, "headless_running", False))

    def _on_headless_done(self, n):
        """n = 请求的总局数；实际完成数看 self.headless_done（可能提前停止）。"""
        done = self.headless_done
        self.auto_total = 0
        self.auto_left = 0
        self.headless_running = False
        # 固化本轮连跑局数，并刷新「分析范围」下拉（出现/更新「上一轮连跑（N 局）」）
        self.last_run_n = max(0, self.total_matches - self.run_start_seq)
        self._refresh_scope_options()
        self._progress_set(done, max(n, done), " 已完成")
        self.auto_btn.configure(text="▶ 连跑")
        el = max(0.001, time.time() - self.headless_t0)
        extra = "" if done >= n else "（提前停止，请求 %d 局）" % n
        self.state_lbl.configure(
            text="无头连跑完成：%d 局｜%.1f 秒｜%.1f 局/秒 %s" % (done, el, done / el, extra))
        self._set_status("无头连跑结束（%d 局，%.1f 秒，%.1f 局/秒）%s｜%s"
                         % (done, el, done / el, extra, self._tally_text()))

    def _session(self):
        return getattr(self.client, "session", None)

    # ---------------------------------------------------------------- 状态刷新
    def _tick(self):
        if not self._alive:
            return
        try:
            s = self._session()
            g = getattr(s, "game", None) if s is not None else None
            if g is None:
                if not self._headless_active():     # 无头连跑中不要覆盖进度显示
                    self.state_lbl.configure(text="状态：未开始")
                    self.stage_lbl.configure(text="")
                    self._set_logs([])
            else:
                turn = getattr(g, "turn_count", 0)
                phase = getattr(g, "phase", "?")
                who = getattr(getattr(g, "turn_player", None), "name", "?")
                done = getattr(s, "done", False)
                winner = getattr(s, "winner", None)
                tag = "已结束 · 胜者 %s" % winner if (done and winner) else \
                      ("已结束 · 平局" if done else "进行中")
                self.state_lbl.configure(
                    text="状态：%s｜回合 %s · %s · %s 行动%s"
                         % (tag, turn, phase, who, "（已暂停）" if self.paused else ""))
                self.stage_lbl.configure(text=self._stage_text(g))
                self._set_logs(getattr(s, "logs", [])[-60:])
                # 与主界面控制栏的暂停按钮同步（两边共用一个状态）
                ctrl = getattr(s, "c1", None)
                actual = bool(getattr(ctrl, "paused", False)) \
                    if ctrl is not None else self.paused
                if actual != self.paused:
                    self.paused = actual
                    self.pause_btn.configure(text="▶ 继续" if actual else "⏸ 暂停")
                if done:
                    self.pause_btn.configure(state="disabled")
                    self._on_match_done(s)
        except Exception:
            pass
        self._safe_after(600, self._tick)

    @staticmethod
    def _stage_text(g) -> str:
        def side(pl):
            cells = []
            for pos in range(5):
                ci = pl.stage.get(pos)
                if ci is None:
                    cells.append("%d·" % pos)
                else:
                    st = {"stand": "站", "rest": "横", "reverse": "倒"}.get(
                        getattr(ci, "state", ""), "?")
                    cells.append("%d%s%s(%d)" % (pos, ci.card.name[:6], st,
                                                 getattr(ci, "power", 0)))
            return "%s L%d 手%d 库%d 时%d: %s" % (
                pl.name, len(pl.level), len(pl.hand), len(pl.stock),
                len(pl.clock), " ".join(cells))
        try:
            return side(g.players[0]) + "\n" + side(g.players[1])
        except Exception:
            return ""

    def _set_logs(self, lines):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", tk.END)
        if lines:
            self.log_box.insert(tk.END, "\n".join(lines))
            self.log_box.see(tk.END)
        self.log_box.configure(state="disabled")

    # ---------------------------------------------------------------- ③ 教练
    def _section_coach(self, row: int, weight: int = 2):
        box = self._panel("③ LLM 教练（读当前对局日志 → 改进策略配置）", row, weight)

        head = tk.Frame(box, bg=BG2)
        head.pack(fill="x")
        tk.Label(head, text="模型", bg=BG2, fg=FG, font=self.F_UI).pack(side="left")
        self.model_var = tk.StringVar(value="deepseek-reasoner")
        cb = ttk.Combobox(head, textvariable=self.model_var, values=MODELS,
                          width=19, state="readonly", font=self.F_S)
        cb.pack(side="left", padx=(SZ(4), SZ(10)))
        self.coach_btn = tk.Button(head, text="🧠 分析当前对局", command=self._coach,
                                   bg=GREEN, fg="#ffffff", font=self.F_BTN, bd=0,
                                   padx=SZ(14), pady=SZ(4))
        self.coach_btn.pack(side="left")
        self.coach_stop_btn = tk.Button(head, text="停止", command=self._coach_abort,
                                        bg=RED, fg="#ffffff", font=self.F_S,
                                        bd=0, padx=SZ(10), pady=SZ(4), state="disabled")
        self.coach_stop_btn.pack(side="left", padx=SZ(6))
        tk.Label(head, text="（消耗 tokens；推理模型思考过程较长）", bg=BG2, fg=DIM,
                 font=self.F_S).pack(side="left", padx=SZ(6))

        opt2 = tk.Frame(box, bg=BG2)
        opt2.pack(fill="x", pady=(SZ(3), 0))
        tk.Label(opt2, text="分析范围", bg=BG2, fg=FG, font=self.F_S).pack(side="left")
        self.scope_var = tk.StringVar(value=SCOPE_CUR)
        self.scope_cb = ttk.Combobox(opt2, textvariable=self.scope_var, width=20,
                                     state="readonly", font=self.F_S,
                                     values=self._scope_choices())
        self.scope_cb.pack(side="left", padx=(SZ(4), SZ(12)))
        tk.Label(opt2, text="max_tokens", bg=BG2, fg=FG, font=self.F_S).pack(side="left")
        self.maxtok_var = tk.StringVar(value="8000")
        tk.Entry(opt2, textvariable=self.maxtok_var, width=7, font=self.F_S).pack(
            side="left", padx=SZ(4))
        tk.Label(opt2, text="（思考过程会占用配额，不够就调大）", bg=BG2, fg=DIM,
                 font=self.F_S).pack(side="left", padx=SZ(4))
        self.scope_lbl = tk.Label(box, text="分析对象：—", bg=BG2, fg=GOLD,
                                  font=self.F_S, anchor="w")
        self.scope_lbl.pack(fill="x", pady=(SZ(2), 0))

        tk.Label(box, text="思考过程", bg=BG2, fg=DIM, font=self.F_S,
                 anchor="w").pack(fill="x", pady=(SZ(6), 0))
        w1 = tk.Frame(box, bg="#fbfbf6")
        w1.pack(fill="both", expand=True, pady=(SZ(2), 0))
        w1.columnconfigure(0, weight=1)
        w1.rowconfigure(0, weight=1)
        self.reason = tk.Text(w1, height=5, bg="#fbfbf6", fg="#333333",
                              font=self.F_MONO, relief="flat", wrap="word")
        sb1 = ttk.Scrollbar(w1, command=self.reason.yview)
        self.reason.configure(yscrollcommand=sb1.set)
        self.reason.grid(row=0, column=0, sticky="nsew")
        sb1.grid(row=0, column=1, sticky="ns")
        self.reason.configure(state="disabled")

        tk.Label(box, text="教练结论 / 生成的配置", bg=BG2, fg=DIM, font=self.F_S,
                 anchor="w").pack(fill="x", pady=(SZ(6), 0))
        w2 = tk.Frame(box, bg="#151820")
        w2.pack(fill="both", expand=True, pady=(SZ(2), 0))
        w2.columnconfigure(0, weight=1)
        w2.rowconfigure(0, weight=1)
        self.advice = tk.Text(w2, height=4, bg="#151820", fg="#c8cdd6",
                              font=self.F_S, relief="flat", wrap="word")
        sb2 = ttk.Scrollbar(w2, command=self.advice.yview)
        self.advice.configure(yscrollcommand=sb2.set)
        self.advice.grid(row=0, column=0, sticky="nsew")
        sb2.grid(row=0, column=1, sticky="ns")
        self.advice.configure(state="disabled")

        tail = tk.Frame(box, bg=BG2)
        tail.pack(fill="x", pady=(SZ(6), 0))
        self.apply_btn = tk.Button(tail, text="✔ 用新配置重开一局",
                                   command=self._apply_new_profile, bg=BLUE, fg=FG,
                                   font=self.F_S, bd=0, padx=SZ(12), pady=SZ(4),
                                   state="disabled")
        self.apply_btn.pack(side="left")
        self.prof_lbl = tk.Label(tail, text="", bg=BG2, fg=DIM, font=self.F_S)
        self.prof_lbl.pack(side="left", padx=SZ(8))

    def _coach_abort(self):
        self.coach_stop = True
        if self.llm is not None:
            try:
                self.llm.stop()
            except Exception:
                pass
        self._set_status("已请求停止教练分析…")

    def _coach(self):
        if self.coach_busy:
            return
        # ---- 按「分析范围」组装素材（解决「看不出思考针对哪一局」）----
        scope = self.scope_var.get()
        s = self._session()
        cur_logs = list(getattr(s, "logs", []) or []) if s is not None else []
        cur_pending = bool(cur_logs) and getattr(self, "_counted", None) is not s
        n_recent = {"最近 3 局": 3, "最近 5 局": 5}.get(scope, 0)
        is_last_run = scope.startswith(SCOPE_LAST_RUN)
        hist = [(g, w, lg) for g, w, lg in self.history_logs]
        if scope == SCOPE_CUR:
            groups = [("当前局（第 %d 局）" % max(1, self.rounds), cur_logs)] \
                if cur_logs else []
        elif is_last_run:
            # 上一轮连跑：取该轮实际跑完的全部对局（局数随每轮连跑变化）
            n_run = min(self.last_run_n, len(hist))
            groups = [("上一轮连跑 第 %d/%d 局·%s" % (i + 1, n_run, w), lg)
                      for i, (g, w, lg) in enumerate(hist[-n_run:])] if n_run else []
            if cur_pending:
                groups.append(("当前局（第 %d 局·进行中）" % max(1, self.rounds), cur_logs))
        elif n_recent:
            groups = [("历史第 %d 局·%s" % (g, w), lg) for g, w, lg in hist[-n_recent:]]
            if cur_pending:
                groups.append(("当前局（第 %d 局·进行中）" % max(1, self.rounds), cur_logs))
        else:
            groups = [("历史第 %d 局·%s" % (g, w), lg) for g, w, lg in hist]
            if cur_pending:
                groups.append(("当前局（第 %d 局·进行中）" % max(1, self.rounds), cur_logs))
        if not groups:
            messagebox.showinfo("LLM 教练",
                                "所选范围（%s）内没有可分析的日志。\n"
                                "先「开始模拟」跑一局，或用「连跑 N 局」积累若干局。" % scope,
                                parent=self.win)
            return
        try:
            import ws_client as WC
            from llm_coach import build_prompt, SYSTEM_PROMPT, _LOG_KEYS
        except Exception as e:
            messagebox.showerror("无法加载教练模块", str(e), parent=self.win)
            return

        deck_display = self.d1_var.get()
        deck_ids = list(WC._decks.get(deck_display) or [])
        if not deck_ids:
            messagebox.showwarning("LLM 教练", "AI-1 的卡组为空，无法分析。",
                                   parent=self.win)
            return
        prof = WC.profile_for(deck_display)
        if prof is None:
            from ws.ai_profile import AIProfile
            prof = AIProfile(name=deck_display, deck_name=deck_display)

        # 每局各自过滤关键行（build_prompt 按「一局一个列表」组织）
        log_groups = []
        for _title, lines in groups:
            kl = [ln for ln in lines if any(k in ln for k in _LOG_KEYS)] or lines
            log_groups.append(kl[-800:])        # 单局上限，避免 prompt 过大
        try:
            prompt = build_prompt(WC._cards, deck_ids, deck_display, prof,
                                  prof.to_txt(), log_groups, log_tail=400)
        except Exception as e:
            messagebox.showerror("构造 prompt 失败", str(e), parent=self.win)
            return

        if self.llm is None:
            try:
                self.llm = LLMClient(model=self.model_var.get(),
                                     trace_file=os.path.join(_HERE, "train_data",
                                                             "console_coach_trace.jsonl"))
            except LLMError as e:
                messagebox.showerror("无法创建 LLM 客户端",
                                     "%s\n\n请点右上角「⚙ API」自行填写 API Key。" % e,
                                     parent=self.win)
                return

        self.coach_busy = True
        self.coach_stop = False
        self.coach_btn.configure(state="disabled")
        self.coach_stop_btn.configure(state="normal")
        self.apply_btn.configure(state="disabled")
        self._set_text(self.reason, "")
        self._set_text(self.advice, "")
        desc = " ＋ ".join("%s(%d行)" % (t, len(g)) for t, g in groups)
        if is_last_run and self.last_run_n > len(hist):
            # 日志有保留上限（HISTORY_MAX）：本轮超过上限时告知实际可分析局数
            desc += "  ⚠ 本轮 %d 局，日志仅保留最近 %d 局" % (self.last_run_n, len(hist))
        self.scope_lbl.configure(text="分析对象：%s" % desc)
        self._set_status("教练分析中…范围=%s｜模型 %s｜prompt %d 字"
                         % (scope, self.model_var.get(), len(prompt)))

        threading.Thread(target=self._coach_worker,
                         args=(prompt, SYSTEM_PROMPT), daemon=True).start()
        self._safe_after(40, self._drain)

    def _coach_max_tokens(self) -> int:
        """用户可填的 max_tokens（思考过程会占用输出配额，不够就调大）。"""
        try:
            return max(256, min(64000, int(self.maxtok_var.get())))
        except Exception:
            return 8000

    @staticmethod
    def _next_profile_name(stem: str) -> str:
        """生成不覆盖旧版的配置名：<stem>_llm.txt → _llm2 / _llm3 …

        固定用 _llm.txt 会让第二代直接覆盖第一代（无法对比、无法回退）；
        逐代递增才能看出「继承自哪一代 → 改了什么 → 胜率变化」。
        """
        try:
            from ws.ai_profile import profile_dir
            d = profile_dir()
        except Exception:
            return "%s_llm" % stem
        base = "%s_llm" % stem
        if not os.path.isfile(os.path.join(d, base + ".txt")):
            return base
        n = 2
        while os.path.isfile(os.path.join(d, "%s%d.txt" % (base, n))):
            n += 1
            if n > 999:
                break
        return "%s%d" % (base, n)

    def _coach_worker(self, prompt, system):
        try:
            out = self.llm.chat_stream(
                prompt, system=system, model=self.model_var.get(),
                max_tokens=self._coach_max_tokens(),
                on_reasoning=lambda t: self.q.put(("r", t)),
                on_content=lambda t: self.q.put(("c", t)),
                stop_flag=lambda: self.coach_stop)
            self.q.put(("done", out))
        except LLMError as e:
            self.q.put(("err", str(e)))
        except Exception as e:
            self.q.put(("err", "%s: %s" % (type(e).__name__, e)))

    def _drain(self):
        if not self._alive:
            return
        buf_r, buf_c = [], []
        done = err = None
        n_hl = 0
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
                elif kind == "hl":
                    self._on_headless_match(*payload)
                    n_hl += 1
                    if n_hl >= DRAIN_HL_MAX:
                        break        # 先返回让 Tk 重绘进度条；剩余结果下一轮 _drain 继续
                elif kind == "hl_done":
                    self._on_headless_done(payload)
                elif kind == "hl_err":
                    self._set_status("无头连跑失败：%s" % payload)
                    self._on_headless_done(0)
                elif kind == "err":
                    err = payload
                    break
        except queue.Empty:
            pass

        if buf_r:
            self._append(self.reason, "".join(buf_r))
        if buf_c:
            self._append(self.advice, "".join(buf_c))

        if err is not None:
            self._append(self.advice, "\n[错误] %s" % err)
            self._finish_coach(None, err)
            return
        if done is not None:
            self._finish_coach(done, None)
            return
        if self.coach_busy or self._headless_active():
            self._safe_after(40, self._drain)

    def _finish_coach(self, out, err):
        self.coach_busy = False
        self.coach_btn.configure(state="normal")
        self.coach_stop_btn.configure(state="disabled")
        if out is None:
            self._set_status("教练分析失败：%s" % (err or "未知错误"))
            return

        u = out.get("usage") or {}
        self._set_status("教练完成｜%s｜tokens %s/%s｜耗时 %.1fs｜思考 %d 字"
                         % ("已停止" if out.get("stopped") else "完成",
                            u.get("prompt_tokens", "?"), u.get("completion_tokens", "?"),
                            out.get("seconds", 0.0), len(out.get("reasoning") or "")))

        text = (out.get("content") or "").strip()
        if not text:
            self._append(self.advice, "\n（模型未返回正文，无法生成配置）")
            return
        try:
            import ws_client as WC
            from llm_coach import apply_llm_edits, save_profile
            from llm_client import _extract_json
        except Exception as e:
            self._append(self.advice, "\n[错误] 载入教练模块失败：%s" % e)
            return
        obj = _extract_json(text)
        if not isinstance(obj, dict):
            self._append(self.advice, "\n（返回内容不是合法 JSON，未生成配置）")
            return

        from ws.ai_profile import AIProfile
        # 基准 = 「策略」下拉当前选中的那份（而不是自动匹配）：
        #   否则第 2 代教练可能又基于原始配置重来，迭代链会断。
        old, base_desc = self._resolve_profile(self.p1_var.get(), self.d1_var.get())
        if old is None:
            old = AIProfile(name=self.d1_var.get(), deck_name=self.d1_var.get())
            base_desc = "%s（空配置起底）" % base_desc
        stem = os.path.splitext(os.path.basename(self.d1_var.get()))[0]
        new_name = self._next_profile_name(stem)
        self._coach_base = base_desc
        try:
            newp = apply_llm_edits(old, obj, new_name)
            path = save_profile(newp, new_name)
            self.last_profile_path = path
            ap = getattr(newp, "_applied", {})
            self._append(self.advice,
                         "\n\n── 继承自：%s\n"
                         "── 本代修改：卡 %d 张 / 优先级键 %d 个 / 等级 %d / 阶段 %d / 时钟 %d\n"
                         "── 已生成：%s%s"
                         % (getattr(self, "_coach_base", "（未知）"),
                            ap.get("cards", 0), ap.get("keys", 0), ap.get("levels", 0),
                            ap.get("phases", 0), ap.get("clock", 0),
                            os.path.basename(path), self._profile_summary(newp, path)))
            for r in (obj.get("reasoning") or [])[:5]:
                self._append(self.advice, "\n   · %s" % str(r)[:150])
            # 刷新策略下拉，让刚生成的配置立即可选（否则要重启客户端才看得到）
            self._refresh_profile_options()
            self.prof_lbl.configure(text="新配置：%s" % os.path.basename(path))
            self.apply_btn.configure(state="normal")
            self._set_status("已生成 %s（点「用新配置重开一局」生效）"
                             % os.path.basename(path))
        except Exception as e:
            self._append(self.advice, "\n[错误] 生成配置失败：%s" % e)

    def _apply_new_profile(self):
        """把新生成的配置绑定到 AI-1 卡组并重开一局。"""
        if not self.last_profile_path:
            return
        try:
            from ws.ai_profile import AIProfile
            prof = AIProfile.load(self.last_profile_path) \
                if hasattr(AIProfile, "load") else None
            if prof is None:
                with open(self.last_profile_path, "r", encoding="utf-8") as fp:
                    prof = AIProfile.from_txt(fp.read())
            # 让配置按 deck 字段自动匹配到 AI-1 的卡组（profile_for 依赖 deck_name）
            prof.deck_name = self.d1_var.get()
            prof.name = os.path.splitext(os.path.basename(self.last_profile_path))[0]
            prof.save(self.last_profile_path)
            self._set_status("已更新 %s（deck 绑定：%s），重开一局生效"
                             % (os.path.basename(self.last_profile_path), prof.deck_name))
        except Exception as e:
            self._set_status("应用配置失败：%s" % e)
            return
        # 关键：把策略下拉切到刚生成的这份，否则下一轮教练又会以旧的为基准，
        # 迭代链就断了（第2代不是继承第1代）
        try:
            self.p1_var.set(os.path.basename(self.last_profile_path))
        except Exception:
            pass
        self._start()

    def _safe_after(self, ms: int, fn):
        """窗口可能已被销毁（主界面清布局会销毁子控件）——after 会抛 TclError。"""
        if not self._alive:
            return
        try:
            self.win.after(ms, fn)
        except Exception:
            self._alive = False

    # ================================================================ 工具
    def _set_text(self, widget: tk.Text, s: str):
        widget.configure(state="normal")
        widget.delete("1.0", tk.END)
        if s:
            widget.insert(tk.END, s)
        widget.configure(state="disabled")

    def _append(self, widget: tk.Text, s: str):
        widget.configure(state="normal")
        widget.insert(tk.END, s)
        widget.configure(state="disabled")
        widget.see(tk.END)

    def _set_status(self, text: str):
        try:
            self.status.configure(text=text)
        except Exception:
            pass

    def close(self):
        self._alive = False
        self.coach_stop = True
        if self.llm is not None:
            try:
                self.llm.stop()
            except Exception:
                pass
        try:
            self.win.destroy()
        except Exception:
            pass

    def _open_api_settings(self):
        """打开 LLM API 设置：自行填 key/base_url/模型，存项目根 llm_config.json
        （整个项目目录拷走即带配置，便于环境移植，不再依赖 DSH 凭证）。"""
        try:
            from llm_settings import open_settings
        except Exception as e:
            messagebox.showerror("无法载入设置模块", str(e), parent=self.win)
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
            self._settings_win = open_settings(self.win, on_saved=self._on_api_saved)
        except Exception as e:
            messagebox.showerror("无法打开设置", str(e), parent=self.win)

    def _on_api_saved(self, cfg: dict):
        """API 设置保存后：丢弃旧客户端，让新 key/base_url 立即生效。"""
        self.llm = None
        self._set_status("API 设置已保存（模型 %s，来源 %s）——下次分析即用新配置"
                         % (cfg.get("model"), key_source()))

    def _toggle_topmost(self):
        try:
            self.win.attributes("-topmost", bool(self.topmost_var.get()))
            self._set_status("窗口置顶：%s" % ("开" if self.topmost_var.get() else "关"))
        except Exception as e:
            self._set_status("置顶切换失败：%s" % e)
    def _dock_right(self):
        """停靠到屏幕右侧。用相对定位（-x）——绝对坐标在 4K + DPI 缩放下会算偏。"""
        try:
            sw = self.win.winfo_screenwidth()
            sh = self.win.winfo_screenheight()
            # 宽度不得小于 minsize，否则会被最小尺寸顶掉（状态栏与实际不一致）
            w = max(980, int(min(max(sw * 0.34, 900), 1500)))
            h = int(sh * 0.94)
            y = max(0, int(sh * 0.03))
            try:
                self.win.state("normal")      # 最大化状态下 geometry 会被忽略
            except Exception:
                pass
            # "-6" = 距屏幕右边缘 6px（相对定位，不依赖屏幕宽度的绝对值）
            self.win.geometry("%dx%d-6+%d" % (w, h, y))
            self.win.lift()
            self._set_status("已停靠右侧：窗口宽 %d，屏幕 %dx%d" % (w, sw, sh))
        except Exception as e:
            self._set_status("停靠失败：%s" % e)
            self._set_status("停靠失败：%s" % e)

    def focus(self):
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
        except Exception:
            pass
