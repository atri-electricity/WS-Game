# -*- coding: utf-8 -*-
"""M3 人类 tkinter 联机客户端：连服务器 pvp 房间，弹窗决策 + 主阶段操作面板。

用法（房主）：
  python ws_human_client.py --port 57321 --name 玩家甲
（加入者）：
  python ws_human_client.py --port 57321 --name 玩家乙 --join P1
"""
import argparse
import asyncio
import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox

import websockets

from ws import wsproto as P


class HumanClient:
    def __init__(self, host, port, name, join_room):
        self.host = host
        self.port = port
        self.name = name
        self.join_room = join_room
        self.ui_q: queue.Queue = queue.Queue()     # 网络线程 -> UI
        self.net_q: queue.Queue = queue.Queue()    # UI -> 网络线程
        self.my_side = None
        self.room = ""
        self.last_snap = None
        self.main_active = False
        self.main_seq = None
        self._pending_resp = None      # (seq, kind) 当前等待用户操作的请求
        self._popup = None

    # ---------------- 网络线程 ----------------
    def net_thread(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(self._net())

    async def _net(self):
        if str(self.host).startswith(("ws://", "wss://")):
            # cloudflared 等隧道：host 参数直接给完整 URI（wss://xxx.trycloudflare.com）
            uri = self.host
        else:
            uri = f"ws://{self.host}:{self.port}"
        async with websockets.connect(uri) as ws:
            await ws.send(P.encode(P.msg_hello(self.name)))
            if self.join_room:
                await ws.send(P.encode(P.msg_join_pvp(self.join_room, self.name)))
            else:
                await ws.send(P.encode(P.msg_create_pvp(self.name)))

            async def sender():
                while True:
                    try:
                        msg = await asyncio.to_thread(self.net_q.get)
                    except Exception:
                        break
                    if msg is None:
                        break
                    await ws.send(P.encode(msg))
            send_task = asyncio.create_task(sender())
            async for raw in ws:
                try:
                    m = P.decode(raw)
                except Exception:
                    continue
                self.ui_q.put(m)
            await send_task

    # ---------------- UI 主循环 ----------------
    def run(self):
        self.root = tk.Tk()
        self.root.title(f"WS 联机 · {self.name}")
        self.root.geometry("980x640")
        self._build_ui()
        threading.Thread(target=self.net_thread, daemon=True).start()
        self.root.after(50, self._poll)
        self.root.mainloop()

    def _build_ui(self):
        paned = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True)
        # 左：状态 + 操作
        left = ttk.Frame(paned)
        paned.add(left, weight=3)
        self.status_text = tk.Text(left, height=16, font=("Microsoft YaHei", 10))
        self.status_text.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
        self.op_frame = ttk.LabelFrame(left, text="操作")
        self.op_frame.pack(fill=tk.X, padx=4, pady=4)
        ttk.Label(self.op_frame, text="（等待对局…）").pack(pady=6)
        # 右：日志
        right = ttk.Frame(paned)
        paned.add(right, weight=2)
        ttk.Label(right, text="对局日志").pack()
        self.log_text = tk.Text(right, state=tk.DISABLED, font=("Microsoft YaHei", 9))
        self.log_text.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

    # ---------------- 轮询：网络消息 -> UI ----------------
    def _poll(self):
        try:
            while True:
                m = self.ui_q.get_nowait()
                self._handle(m)
        except queue.Empty:
            pass
        self.root.after(50, self._poll)

    def _handle(self, m):
        t = m.get("t")
        if t == "created":
            self.room = m["room"]
            self._append_log(f"[房间] 已创建 {m['room']}（座位 {m['seat']}），等待对手…")
        elif t == "joined":
            self.room = m["room"]
            self._append_log(f"[房间] 已加入 {m['room']}（座位 {m['seat']}）")
        elif t == "start":
            self.my_side = m.get("side")
            self._append_log(f"[对局] 开始！我方为 P{m['side']}")
        elif t == "req":
            self._handle_req(m)
        elif t == "resp":
            if m.get("seq") == self.main_seq:
                self._leave_main()
        elif t == "snap":
            self.last_snap = m["p"]
            self._render_status(m["p"])
        elif t == "log":
            self._append_log(m["msg"])
        elif t == "over":
            w = m.get("winner")
            self._append_log(f"\n=== 对局结束：{'平局' if w is None else w + ' 获胜'} ===")
            messagebox.showinfo("对局结束", f"胜者：{w or '平局'}")

    # ---------------- 请求处理 ----------------
    def _handle_req(self, m):
        kind = m.get("kind")
        p = m.get("p") or {}
        seq = m.get("seq")
        if kind == "choose_cards":
            self._popup = CardChoicePopup(self.root, p, seq, self._send_resp,
                                          multi=True)
        elif kind == "ask_yes_no":
            self._popup = YesNoPopup(self.root, p.get("prompt", ""), seq,
                                     self._send_resp)
        elif kind == "choose_option":
            self._popup = OptionPopup(self.root, p.get("text", ""),
                                      p.get("options", []), seq, self._send_resp)
        elif kind == "choose_trait":
            self._popup = TraitPopup(self.root, p.get("traits", []), seq,
                                     self._send_resp)
        elif kind == "reorder_cards":
            self._popup = ReorderPopup(self.root, p.get("cards", []), seq,
                                       self._send_resp)
        elif kind == "choose_open_position":
            self._popup = PositionPopup(self.root, p.get("cands", []), seq,
                                        self._send_resp)
        elif kind == "choose_number":
            self._popup = NumberPopup(self.root, p.get("max", 0), seq,
                                      self._send_resp)
        elif kind == "show_flipped":
            self._popup = ShowFlippedPopup(self.root, p.get("title", ""),
                                           p.get("cards", []))
        elif kind == "mulligan":
            self._popup = MulliganPopup(self.root, p.get("hand", []), seq,
                                        self._send_resp)
        elif kind == "clock":
            self._popup = ClockPopup(self.root, p.get("hand", []), seq,
                                     self._send_resp)
        elif kind == "climax":
            self._popup = ClimaxPopup(self.root, p.get("hand", []), seq,
                                      self._send_resp)
        elif kind == "main":
            self._enter_main(seq)
        elif kind == "attack":
            self._popup = AttackPopup(self.root, p.get("attackers", []), seq,
                                      self._send_resp)
        elif kind == "encore":
            self._popup = YesNoPopup(self.root,
                                     f"是否再演「{p.get('name','')}」？（库存 {p.get('stock',0)}）",
                                     seq, self._send_resp)
        elif kind == "counter":
            self._popup = YesNoPopup(self.root,
                                     f"是否使用助太刀？（攻击方 {p.get('attacker','')}）",
                                     seq, self._send_resp)

    def _send_resp(self, seq, payload):
        self.net_q.put(P.msg_resp(seq, payload))

    def _send_op(self, action):
        self.net_q.put(P.msg_op(self.room, action))

    # ---------------- 主阶段面板 ----------------
    def _enter_main(self, seq):
        self.main_active = True
        self.main_seq = seq
        for w in self.op_frame.winfo_children():
            w.destroy()
        ttk.Label(self.op_frame, text="【主阶段】选择操作：").pack(anchor=tk.W, pady=2)
        self.hand_box = tk.Listbox(self.op_frame, height=6, font=("Microsoft YaHei", 9))
        self.hand_box.pack(fill=tk.X, padx=4)
        ttk.Button(self.op_frame, text="打出角色 / 事件", command=self._op_play).pack(fill=tk.X, pady=1)
        ttk.Button(self.op_frame, text="使用场卡能力", command=self._op_act).pack(fill=tk.X, pady=1)
        ttk.Button(self.op_frame, text="移动场卡", command=self._op_move).pack(fill=tk.X, pady=1)
        ttk.Button(self.op_frame, text="结束主阶段", command=self._op_end).pack(fill=tk.X, pady=3)
        self._refresh_hand()

    def _leave_main(self):
        self.main_active = False
        self.main_seq = None
        for w in self.op_frame.winfo_children():
            w.destroy()
        ttk.Label(self.op_frame, text="（等待指令…）").pack(pady=6)

    def _refresh_hand(self):
        if not self.main_active:
            return
        snap = self.last_snap
        if not snap:
            return
        pl = snap["players"][self.my_side] if len(snap["players"]) > self.my_side else {}
        hand = pl.get("hand", []) or []
        self.hand_box.delete(0, tk.END)
        for c in hand:
            tag = {"ch": "角", "ev": "事", "cx": "CX"}.get(c.get("ctype"), "?")
            self.hand_box.insert(tk.END, f"[{tag}] Lv{c.get('lv')}费{c.get('cost')} {c.get('name')}")

    def _op_play(self):
        sel = self.hand_box.curselection()
        if not sel:
            messagebox.showwarning("提示", "请先选择一张手牌")
            return
        idx = sel[0]
        snap = self.last_snap or {}
        pl = snap.get("players", [{}])[self.my_side] if len(snap.get("players", [])) > self.my_side else {}
        hand = pl.get("hand", []) or []
        if idx >= len(hand):
            return
        card = hand[idx]
        if card.get("ctype") == "ev":
            self._send_op({"kind": "event", "hand_idx": idx})
        elif card.get("ctype") == "ch":
            self._popup = PlayPosPopup(self.root, card, idx, self._send_op)
        else:
            messagebox.showwarning("提示", "高潮卡请在【高潮阶段】打出")
        self._refresh_hand()

    def _op_act(self):
        self._popup = ActPopup(self.root, self.last_snap, self.my_side,
                               self._send_op)
        self._refresh_hand()

    def _op_move(self):
        self._popup = MovePopup(self.root, self.last_snap, self.my_side,
                                self._send_op)
        self._refresh_hand()

    def _op_end(self):
        self._send_op({"kind": "end"})

    # ---------------- 渲染 ----------------
    def _render_status(self, p):
        lines = []
        lines.append(f"回合 {p.get('turn')} · 阶段 {p.get('phase')} · 行动方 P{p.get('turn_player')}")
        for i, pl in enumerate(p.get("players", [])):
            mark = " ← 我" if i == self.my_side else ""
            lines.append(
                f"P{i}{mark} {pl.get('name')}: 手牌{pl.get('hand_count')} "
                f"山札{pl.get('deck')} 库存{pl.get('stock')} 等级{len(pl.get('level', []))} "
                f"时钟{len(pl.get('clock', []))} 控室{len(pl.get('wr', []))} "
                f"回忆{len(pl.get('memory', []))} CX{len(pl.get('cx', []))}")
            stage = pl.get("stage", [])
            cells = {c["pos"]: c for c in stage}
            s = []
            for pos in range(5):
                c = cells.get(pos)
                s.append("·" if c is None
                         else f"{pos}:{'横' if c.get('state')=='rest' else '站'}{c.get('name')}({c.get('pw',0)})")
            lines.append("  舞台: " + "  ".join(s))
        self.status_text.delete("1.0", tk.END)
        self.status_text.insert("1.0", "\n".join(lines))

    def _append_log(self, msg):
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, str(msg) + "\n")
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)


# ================================================================ 弹窗组件
class _PopupBase:
    """模态弹窗基类：after 轮询等用户选择。"""

    def __init__(self, root, title, on_done=None):
        self.root = root
        self.on_done = on_done
        self.win = tk.Toplevel(root)
        self.win.title(title)
        self.win.grab_set()
        self.win.protocol("WM_DELETE_WINDOW", self._cancel)
        self.done = False

    def _cancel(self):
        if not self.done:
            self.done = True
            if self.on_done:
                self.on_done(None, None)
        self.win.destroy()

    def _finish(self, payload):
        if not self.done:
            self.done = True
            if self.on_done:
                self.on_done(self.seq, payload)
        self.win.destroy()


class CardChoicePopup(_PopupBase):
    """选卡弹窗（多选）。"""

    def __init__(self, root, p, seq, on_done):
        super().__init__(root, "选择卡牌", on_done)
        self.seq = seq
        self.cards = p.get("cards", []) or []
        self.nmin, self.nmax = int(p.get("nmin", 0)), int(p.get("nmax", 1))
        ttk.Label(self.win, text=p.get("prompt", "")).pack(padx=6, pady=4)
        ttk.Label(self.win, text=f"选择 {self.nmin}~{self.nmax} 张").pack()
        self.box = tk.Listbox(self.win, selectmode=tk.EXTENDED, width=52, height=10,
                              font=("Microsoft YaHei", 9))
        for c in self.cards:
            tag = {"ch": "角", "ev": "事", "cx": "CX"}.get(c.get("ctype"), "?")
            self.box.insert(tk.END, f"[{tag}] {c.get('name')} (Lv{c.get('lv')}费{c.get('cost')})")
        self.box.pack(padx=6, pady=4)
        ttk.Button(self.win, text="确定", command=self._ok).pack(pady=4)

    def _ok(self):
        sel = self.box.curselection()
        if not (self.nmin <= len(sel) <= self.nmax):
            messagebox.showwarning("提示", f"请选择 {self.nmin}~{self.nmax} 张")
            return
        nids = [self.cards[i]["nid"] for i in sel]
        self._finish({"nids": nids})


class YesNoPopup(_PopupBase):
    def __init__(self, root, prompt, seq, on_done):
        super().__init__(root, "确认", on_done)
        self.seq = seq
        ttk.Label(self.win, text=prompt, wraplength=360).pack(padx=10, pady=10)
        row = ttk.Frame(self.win)
        row.pack(pady=6)
        ttk.Button(row, text="是", width=8, command=lambda: self._finish({"yes": True})).pack(side=tk.LEFT, padx=6)
        ttk.Button(row, text="否", width=8, command=lambda: self._finish({"yes": False})).pack(side=tk.LEFT, padx=6)


class OptionPopup(_PopupBase):
    def __init__(self, root, text, options, seq, on_done):
        super().__init__(root, "选择", on_done)
        self.seq = seq
        ttk.Label(self.win, text=text, wraplength=360).pack(padx=10, pady=8)
        row = ttk.Frame(self.win)
        row.pack(pady=6)
        for i, opt in enumerate(options):
            ttk.Button(row, text=opt, width=12,
                       command=lambda i=i: self._finish({"idx": i})).pack(side=tk.LEFT, padx=4)


class TraitPopup(_PopupBase):
    def __init__(self, root, traits, seq, on_done):
        super().__init__(root, "选择特征", on_done)
        self.seq = seq
        ttk.Label(self.win, text="选择特征：").pack(padx=10, pady=8)
        row = ttk.Frame(self.win)
        row.pack(pady=6)
        for tr in traits:
            ttk.Button(row, text=tr, width=10,
                       command=lambda tr=tr: self._finish({"trait": tr})).pack(side=tk.LEFT, padx=4)


class ReorderPopup(_PopupBase):
    def __init__(self, root, cards, seq, on_done):
        super().__init__(root, "重排卡牌顺序", on_done)
        self.seq = seq
        self.cards = cards
        ttk.Label(self.win, text="调整顺序后点确定（放回牌库顶）").pack(padx=8, pady=4)
        self.box = tk.Listbox(self.win, width=52, height=8, font=("Microsoft YaHei", 9))
        for c in cards:
            self.box.insert(tk.END, f"{c.get('nid')} {c.get('name')}")
        self.box.pack(padx=8, pady=4)
        row = ttk.Frame(self.win)
        row.pack(pady=4)
        ttk.Button(row, text="上移", command=self._up).pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="下移", command=self._down).pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="确定", command=self._ok).pack(side=tk.LEFT, padx=4)

    def _up(self):
        i = self.box.curselection()
        if i and i[0] > 0:
            a, b = i[0], i[0] - 1
            self._swap(a, b)

    def _down(self):
        i = self.box.curselection()
        if i and i[0] < self.box.size() - 1:
            a, b = i[0], i[0] + 1
            self._swap(a, b)

    def _swap(self, a, b):
        va, vb = self.box.get(a), self.box.get(b)
        self.box.delete(a), self.box.insert(a, vb)
        self.box.delete(b), self.box.insert(b, va)

    def _ok(self):
        nids = []
        for i in range(self.box.size()):
            nids.append(int(self.box.get(i).split()[0]))
        self._finish({"nids": nids})


class PositionPopup(_PopupBase):
    def __init__(self, root, cands, seq, on_done):
        super().__init__(root, "选择位置", on_done)
        self.seq = seq
        ttk.Label(self.win, text="选择空位：").pack(padx=10, pady=8)
        row = ttk.Frame(self.win)
        row.pack(pady=6)
        for pos in cands:
            ttk.Button(row, text=f"位置{pos}", width=8,
                       command=lambda pos=pos: self._finish({"pos": pos})).pack(side=tk.LEFT, padx=4)


class NumberPopup(_PopupBase):
    def __init__(self, root, maximum, seq, on_done):
        super().__init__(root, "输入数字", on_done)
        self.seq = seq
        ttk.Label(self.win, text=f"输入 0~{maximum}：").pack(padx=10, pady=8)
        self.var = tk.IntVar(value=maximum)
        tk.Spinbox(self.win, from_=0, to=maximum, textvariable=self.var, width=8).pack(pady=4)
        ttk.Button(self.win, text="确定", command=lambda: self._finish({"n": self.var.get()})).pack(pady=6)


class ShowFlippedPopup(_PopupBase):
    def __init__(self, root, title, cards):
        super().__init__(root, title, None)
        box = tk.Listbox(self.win, width=52, height=8, font=("Microsoft YaHei", 9))
        for c in cards:
            box.insert(tk.END, f"{c.get('name')} (Lv{c.get('lv')}费{c.get('cost')})")
        box.pack(padx=8, pady=8)
        ttk.Button(self.win, text="关闭", command=self._cancel).pack(pady=4)


class MulliganPopup(_PopupBase):
    def __init__(self, root, hand, seq, on_done):
        super().__init__(root, "调度（换手牌）", on_done)
        self.seq = seq
        self.hand = hand
        ttk.Label(self.win, text="勾选要换掉的手牌（不勾=全保留）：").pack(padx=8, pady=4)
        self.vars = []
        for i, c in enumerate(hand):
            v = tk.BooleanVar()
            self.vars.append(v)
            tk.Checkbutton(self.win, text=f"{c.get('name')} (Lv{c.get('lv')}费{c.get('cost')})",
                           variable=v, anchor=tk.W, width=40).pack(padx=8)
        ttk.Button(self.win, text="确定", command=self._ok).pack(pady=6)

    def _ok(self):
        swap = [i for i, v in enumerate(self.vars) if v.get()]
        self._finish({"swap": swap})


class ClockPopup(_PopupBase):
    def __init__(self, root, hand, seq, on_done):
        super().__init__(root, "时钟阶段", on_done)
        self.seq = seq
        self.hand = hand
        ttk.Label(self.win, text="是否将一张手牌放入时钟区（抽 2 张）？").pack(padx=8, pady=4)
        self.vars = []
        for i, c in enumerate(hand):
            v = tk.BooleanVar()
            self.vars.append(v)
            tk.Checkbutton(self.win, text=f"{c.get('name')} (Lv{c.get('lv')}费{c.get('cost')})",
                           variable=v, anchor=tk.W, width=40).pack(padx=8)
        row = ttk.Frame(self.win)
        row.pack(pady=6)
        ttk.Button(row, text="不放", width=8, command=lambda: self._finish({"yes": False, "idx": 0})).pack(side=tk.LEFT, padx=6)
        ttk.Button(row, text="放入", width=8, command=self._ok).pack(side=tk.LEFT, padx=6)

    def _ok(self):
        sel = [i for i, v in enumerate(self.vars) if v.get()]
        if len(sel) != 1:
            messagebox.showwarning("提示", "请恰好选择 1 张手牌")
            return
        self._finish({"yes": True, "idx": sel[0]})


class ClimaxPopup(_PopupBase):
    def __init__(self, root, hand, seq, on_done):
        super().__init__(root, "高潮阶段", on_done)
        self.seq = seq
        self.hand = hand
        ttk.Label(self.win, text="是否打出高潮？").pack(padx=8, pady=4)
        row = ttk.Frame(self.win)
        row.pack(pady=4)
        for i, c in enumerate(hand):
            ttk.Button(row, text=c.get("name"), width=14,
                       command=lambda i=i: self._finish({"idx": i})).pack(side=tk.LEFT, padx=4)
        ttk.Button(self.win, text="不打", command=lambda: self._finish({"idx": -1})).pack(pady=6)


class AttackPopup(_PopupBase):
    def __init__(self, root, attackers, seq, on_done):
        super().__init__(root, "攻击宣言", on_done)
        self.seq = seq
        self.attackers = attackers
        ttk.Label(self.win, text="选择攻击者与攻击类型：").pack(padx=8, pady=4)
        self.box = tk.Listbox(self.win, width=52, height=6, font=("Microsoft YaHei", 9))
        for a in attackers:
            self.box.insert(tk.END, f"位置{a['pos']} {a['name']} (力{a.get('pw')}魂{a.get('sl')})"
                            + (f" 对 {a.get('facing')}" if a.get("facing") else " 直接"))
        self.box.pack(padx=8, pady=4)
        ttk.Label(self.win, text="攻击类型：").pack()
        self.type_var = tk.StringVar(value="direct")
        row = ttk.Frame(self.win)
        row.pack(pady=4)
        for tname in ("direct", "frontal", "side"):
            ttk.Radiobutton(row, text=tname, value=tname,
                            variable=self.type_var).pack(side=tk.LEFT, padx=4)
        ttk.Button(self.win, text="攻击", command=self._ok).pack(pady=4)

    def _ok(self):
        sel = self.box.curselection()
        if not sel:
            messagebox.showwarning("提示", "请选择攻击者")
            return
        a = self.attackers[sel[0]]
        self._finish({"pos": a["pos"], "type": self.type_var.get()})


class PlayPosPopup(_PopupBase):
    """出牌位置选择（主阶段）。"""

    def __init__(self, root, card, hand_idx, send_op):
        super().__init__(root, "选择出场位置",
                         lambda _s, payload: send_op(payload))
        self.hand_idx = hand_idx
        ttk.Label(self.win, text=f"打出「{card.get('name')}」到哪个位置？").pack(padx=8, pady=6)
        row = ttk.Frame(self.win)
        row.pack(pady=6)
        for pos in range(5):
            ttk.Button(row, text=f"位置{pos}", width=7,
                       command=lambda pos=pos: self._send(pos)).pack(side=tk.LEFT, padx=3)

    def _send(self, pos):
        self._finish({"kind": "play", "hand_idx": self.hand_idx, "pos": pos})


class ActPopup(_PopupBase):
    """使用场卡能力：列出场上卡的【起】能力供选择（cards_db 提供能力文本）。"""

    def __init__(self, root, snap, my_side, send_op, cards_db=None):
        super().__init__(root, "使用能力",
                         lambda _s, payload: send_op(payload))
        pl = snap["players"][my_side] if snap and len(snap.get("players", [])) > my_side else {}
        stage = pl.get("stage", []) or []
        self.by_pos = {c["pos"]: c for c in stage}
        # 收集（位置, 能力索引, 显示文本）
        self.rows = []
        for pos in sorted(self.by_pos):
            c = self.by_pos[pos]
            acts = []
            if cards_db:
                card = cards_db.get(c.get("cid"))
                if card is not None:
                    acts = [ab for ab in card.abilities
                            if getattr(ab, "kind", "") == "act"]
            if acts:
                for n, ab in enumerate(acts):
                    txt = str(getattr(ab, "text", "") or getattr(ab, "trigger", "") or "")[:22]
                    self.rows.append((pos, n, f"位置{pos} {c.get('name')} · {txt}"))
            else:
                self.rows.append((pos, -1, f"位置{pos} {c.get('name')}（无【起】能力）"))
        if not self.rows:
            ttk.Label(self.win, text="场上没有角色").pack(padx=10, pady=10)
            return
        ttk.Label(self.win, text="选择要使用的能力：").pack(padx=8, pady=4)
        self.box = tk.Listbox(self.win, width=58, height=8, font=("Microsoft YaHei", 9))
        for r in self.rows:
            self.box.insert(tk.END, r[2])
        self.box.pack(padx=8, pady=4)
        ttk.Button(self.win, text="使用", command=self._ok).pack(pady=4)

    def _ok(self):
        sel = self.box.curselection()
        if not sel:
            return
        pos, ab, _ = self.rows[sel[0]]
        self._finish({"kind": "act", "pos": pos, "ab": ab})


class MovePopup(_PopupBase):
    def __init__(self, root, snap, my_side, send_op):
        super().__init__(root, "移动场卡",
                         lambda _s, payload: send_op(payload))
        pl = snap["players"][my_side] if snap and len(snap.get("players", [])) > my_side else {}
        stage = pl.get("stage", []) or []
        self.by_pos = {c["pos"]: c for c in stage}
        ttk.Label(self.win, text="选择要移动的卡：").pack(padx=8, pady=4)
        self.box = tk.Listbox(self.win, width=52, height=6, font=("Microsoft YaHei", 9))
        for pos in sorted(self.by_pos):
            self.box.insert(tk.END, f"位置{pos} {self.by_pos[pos].get('name')}")
        self.box.pack(padx=8, pady=4)
        ttk.Label(self.win, text="目标位置：").pack()
        self.to_var = tk.StringVar(value="4")
        row = ttk.Frame(self.win)
        row.pack(pady=4)
        for pos in range(5):
            ttk.Radiobutton(row, text=str(pos), value=str(pos),
                            variable=self.to_var).pack(side=tk.LEFT)
        ttk.Button(self.win, text="移动", command=self._ok).pack(pady=4)

    def _ok(self):
        sel = self.box.curselection()
        if not sel:
            return
        frm = sorted(self.by_pos)[sel[0]]
        to = int(self.to_var.get())
        self._finish({"kind": "move", "frm": frm, "to": to})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1",
                    help="服务器地址；cloudflared 隧道联机可直接填完整 wss://xxx.trycloudflare.com（此时 --port 忽略）")
    ap.add_argument("--port", type=int, default=57321)
    ap.add_argument("--name", default="玩家")
    ap.add_argument("--join", default=None, help="加入的房间名（缺省=创建）")
    a = ap.parse_args()
    HumanClient(a.host, a.port, a.name, a.join).run()


if __name__ == "__main__":
    main()
