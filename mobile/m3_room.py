# -*- coding: utf-8 -*-
"""[M3] 手机端对战：把联机的「远程 UI 协议」搬进进程内。

## 为什么这么做

引擎的每个决策都交给 controller（`ws/ai.py` 的 `AIController` 接口）。联机时
`ws/proxy.py::ProxyController` 已经把这套接口**全部**翻译成了「请求 → 等回答」：

    yesno / choose_cards / option / trait / reorder / open_pos / number / flipped /
    confirm_flipped / damage / mulligan / clock / levelup / discard / ask_number /
    encore_event / exchange / order / reveal / climax / attack / encore / counter

主阶段还有一条 op 流（`{"kind": "play"|"event"|"act"|"move"|"end"}`）。
它需要的东西只有 `room` 的 8 个方法（`request/deliver_resp/begin_main/wait_op/
deliver_op/end_main/next_seq/send_to/broadcast_snaps/_notify_waiting`）。

所以 M3 **不另造协议**：复用 `ProxyController`，只把「网络房间」换成
`LocalRoom`（本文件）——消息不出进程，UI 轮询 `state()`、用 `answer()/op()` 回话。
好处是手机端与桌面/网页端**语义完全一致**，且不需要改任何既有文件。

## 分工

* `LocalRoom`：进程内房间（`PvpRoom` 的无网络替身）。
* `M3Session`：一局对战的生命周期（装载卡组 → 线程跑 `play_turn` 循环 → 收尾）。
* `AutoAnswer` / `M3Session.auto_step()`：全自动回答器 + 托管出牌，
  用于**桌面自测**与**真机无头验收**（M3 的验收不依赖手点）。

## 数据流

    引擎线程 ──ProxyController──▶ LocalRoom.request() ──▶ state()["req"]
                                                              │  Kotlin UI 渲染
    引擎线程 ◀──返回值──────────── LocalRoom.answer()  ◀──────┘ {"yes":true} …

数据根/卡池与 M0/M2 一致：只用 JP 池，卡图路径由 `jp_img/<image>` 拼。
"""
from __future__ import annotations

import collections
import json
import random
import threading
import time
from typing import Any, Dict, List, Optional

from ws import wsproto as P
from ws.ai import AIController

__all__ = ["LocalRoom", "M3Session", "AutoAnswer", "CARD_IMG"]

# 卡号 → 官网相对卡图路径（`jp_img/<img>`）；由 `M3Session.set_pool()` 填充。
# 用途：投影/请求里只有 cid，UI 要靠它显示卡图。
CARD_IMG: Dict[str, str] = {}


def _ctype(card) -> str:
    if getattr(card, "is_climax", False):
        return "cx"
    if getattr(card, "is_event", False):
        return "ev"
    return "ch"


def stamp_images(obj: Any) -> None:
    """递归给带 `cid` 的 dict 补 `img`（官网相对路径，可能为空串）。就地修改。"""
    if isinstance(obj, dict):
        cid = obj.get("cid")
        if isinstance(cid, str) and cid and not obj.get("img"):
            p = CARD_IMG.get(cid)
            if p:
                obj["img"] = p
        for v in obj.values():
            stamp_images(v)
    elif isinstance(obj, list):
        for v in obj:
            stamp_images(v)


class LocalRoom:
    """进程内房间：实现 `ProxyController` 需要的那部分 `PvpRoom` 接口。

    线程模型：引擎线程调用 `request/wait_op`（阻塞等），Kotlin/UI 线程调用
    `state/answer/op`。所有共享字段都由 `self._lock` 保护。
    """

    #: `ProxyController` 会 `seat in room.seat_queues` 判断座位是否存在
    def __init__(self, human_seat: int = 0, log_tail: int = 1200):
        self.human = int(human_seat)
        self.seat_queues = {0: "local", 1: "local"}
        self.game = None
        self.logs: collections.deque = collections.deque(maxlen=int(log_tail))
        self.snaps: Dict[int, dict] = {}
        self.req: Optional[dict] = None            # 当前待回答的决策请求
        self.main_seq: Optional[int] = None        # 主阶段提示（不需要回答）
        self.main_open = False
        self.waiting = ""
        self.eq: Optional[dict] = None
        self.over: Optional[dict] = None
        self.flash: collections.deque = collections.deque(maxlen=12)
        self.stats = {"req": 0, "answer": 0, "op": 0, "kind": {}}
        self._seq = 0
        self._slots: Dict[int, dict] = {}
        self._op: dict = {"event": threading.Event(), "queue": []}
        self._closed = False
        self._lock = threading.RLock()
        self._on_log = None                        # 可选：桌面自测打印用
        self._last_state: Optional[dict] = None     # state() 异常时的上一帧兜底

    # ------------------------------------------------------------ 引擎侧
    def next_seq(self) -> int:
        with self._lock:
            self._seq += 1
            return self._seq

    def send_to(self, seat: int, msg: dict) -> None:
        cb = None
        text = ""
        t = msg.get("t")
        with self._lock:
            if t == "snap":
                # 注意：`msg_snap` 的键是 `"p"`（与 `msg_req` 同），不是 `"projection"`
                self.snaps[int(seat)] = msg.get("p") or msg.get("projection") or {}
            elif t == "log":
                text = str(msg.get("msg", ""))
                self.logs.append(text)
                cb = self._on_log
            elif t == "req":
                item = {"seq": int(msg.get("seq", -1)), "kind": str(msg.get("kind", "")),
                        "payload": msg.get("p") or {}}
                if item["seq"] < 0:
                    # 非阻塞提示（show_flipped 等）：UI 取走即弃
                    self.flash.append(item)
                elif item["kind"] == "main":
                    # 主阶段开始：不是「问题」，只是提示可以操作了
                    self.main_seq = item["seq"]
                else:
                    stamp_images(item["payload"])
                    self.req = item
                    self.stats["req"] += 1
                    k = item["kind"]
                    self.stats["kind"][k] = self.stats["kind"].get(k, 0) + 1
            elif t == "eq":
                self.eq = {"events": msg.get("events") or [], "turn": msg.get("turn", ""),
                           "done": msg.get("done", 0), "total": msg.get("total", 0)}
            elif t == "waiting":
                self.waiting = str(msg.get("txt", ""))
            elif t == "over":
                self.over = {"winner": msg.get("winner"), "log_tail": msg.get("log_tail") or []}
            elif t == "timeout_notice":
                self.logs.append("[提示] 等待你的操作…")
            elif t == "start":
                pass
            elif t == "resp":
                pass
        if cb and text:
            try:
                cb(text)
            except Exception:
                pass

    def broadcast(self, msg: dict) -> None:
        self.send_to(self.human, msg)

    def broadcast_snaps(self) -> None:
        g = self.game
        if g is None:
            return
        try:
            self.send_to(self.human, P.msg_snap(P.projection_for(g, viewer=self.human)))
        except Exception:
            pass          # 引擎线程正在改动状态：本次快照作废，UI 沿用上一帧

    def _notify_waiting(self, seat: int, kind: str) -> None:
        with self._lock:
            self.waiting = ""      # 本地版：请求就是本人的，不需要「等待对方」提示

    # 决策请求 → 等 UI 回答
    def request(self, seat: int, kind: str, payload: dict, timeout: Optional[float] = None) -> dict:
        seq = self.next_seq()
        slot = {"event": threading.Event(), "result": {}}
        with self._lock:
            self._slots[seq] = slot
        self.send_to(seat, P.msg_req(seq, kind, payload))
        while True:
            if slot["event"].wait(0.2):
                break
            with self._lock:
                if self._closed:
                    break
        with self._lock:
            self._slots.pop(seq, None)
            if self.req and self.req.get("seq") == seq:
                self.req = None
            return slot["result"] or {}

    def deliver_resp(self, seq: int, payload: dict) -> bool:
        try:
            seq = int(seq)
        except Exception:
            return False
        with self._lock:
            slot = self._slots.get(seq)
            if slot is None:
                return False
            slot["result"] = payload or {}
            ev = slot["event"]
            if self.req and self.req.get("seq") == seq:
                self.req = None
            self.stats["answer"] += 1
        ev.set()
        return True

    # 主阶段 op 流
    def begin_main(self, seat: int) -> None:
        with self._lock:
            self.main_open = True
            self.waiting = ""
            self._op = {"event": threading.Event(), "queue": []}

    def end_main(self, seat: int, seq: int) -> None:
        with self._lock:
            self.main_open = False
            self.main_seq = None

    def wait_op(self, seat: int, timeout: Optional[float] = None) -> Optional[dict]:
        with self._lock:
            slot = self._op
            if slot["queue"]:
                return slot["queue"].pop(0)
        while True:
            slot["event"].clear()
            slot["event"].wait(0.2)
            with self._lock:
                if self._closed:
                    return None
                if self._op is not slot:      # 主阶段已重开
                    return None
            if slot["queue"]:
                return slot["queue"].pop(0)

    def deliver_op(self, seat: int, action: dict) -> bool:
        with self._lock:
            if not self.main_open:
                return False
            self._op["queue"].append(action or {})
            ev = self._op["event"]
            self.stats["op"] += 1
        ev.set()
        return True

    def detach(self, seat: int = -1) -> None:
        """退出对局：唤醒所有等待，让引擎线程干净收尾。"""
        with self._lock:
            self._closed = True
            slots = list(self._slots.values())
            ev = self._op["event"]
        for s in slots:
            s["event"].set()
        ev.set()

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    # ------------------------------------------------------------ UI 侧
    def _slim_side(self, side: dict, mine: bool) -> dict:
        out = {"name": side.get("name", ""), "deck": int(side.get("deck", 0) or 0),
               "stock": int(side.get("stock", 0) or 0),
               "hand_count": int(side.get("hand_count", 0) or 0),
               "stage": [], "hand": []}
        for key in ("level", "clock", "wr", "memory", "cx"):
            arr = side.get(key) or []
            out[key + "_count"] = len(arr)
            # 桌面这些区域**只显示最上面一张**（`desktop_board_reference.md` §1.3：
            # 高潮/回忆/休息室都只画 cards[-1] + ×N）⇒ 这里也把最上面一张发下去，
            # 客户端就能像桌面那样画「小卡图 + ×N」，而不是只有一个数字。
            if arr:
                top = dict(arr[-1])
                stamp_images(top)
                out[key + "_top"] = top
        if mine:
            for c in side.get("hand") or []:
                d = dict(c)
                stamp_images(d)
                out["hand"].append(d)
        for c in side.get("stage") or []:
            d = dict(c)
            stamp_images(d)
            out["stage"].append(d)
        return out

    def _actions(self) -> Dict[str, list]:
        """主阶段可做的事（引擎侧算好，UI 直接列按钮）。"""
        out: Dict[str, list] = {"hand": [], "attackers": [], "acts": []}
        g = self.game
        if g is None or not self.main_open:
            return out
        pl = g.players[self.human]
        if g.turn_player is not pl:
            return out
        for i, ci in enumerate(list(pl.hand)):
            try:
                cost = int(g.effective_hand_cost(pl, ci))
            except Exception:
                cost = 0
            try:
                ok = bool(pl.can_play_card(ci))
            except Exception:
                ok = False
            why = ""
            # 高潮卡不能从主阶段打出（`ProxyController.do_main_phase` 的 play 分支只认角色；
            # 高潮卡在该回合的高潮阶段由引擎单独询问）——不拦的话界面会显示「可打出」但点了没反应。
            if ok and _ctype(ci.card) == "cx":
                ok, why = False, "高潮（高潮阶段使用）"
            if ok and len(pl.stock) < cost:
                ok, why = False, "费用不足"
            if not ok and not why:
                why = "等级/颜色不足"
            out["hand"].append({"idx": i, "cid": getattr(ci.card, "card_id", ""),
                                "name": ci.card.name, "ctype": _ctype(ci.card),
                                "lv": int(getattr(ci.card, "level", 0) or 0),
                                "cost": cost, "can_play": bool(ok), "why": why,
                                "img": CARD_IMG.get(getattr(ci.card, "card_id", ""), "")})
        try:
            from ws.abilities import act_abilities_of
        except Exception:
            act_abilities_of = None
        for pos in range(5):
            ci = pl.stage.get(pos)
            if ci is None:
                continue
            if pos in (0, 1, 2) and getattr(ci, "state", "") == "stand":
                try:
                    facing = g.front_facing(pl, pos)
                except Exception:
                    facing = None
                out["attackers"].append({
                    "pos": pos, "name": ci.card.name, "pw": int(ci.power),
                    "sl": int(ci.soul),
                    "facing": facing.card.name if facing is not None else None,
                    "types": (["frontal", "side"] if facing is not None else ["direct"]),
                    "cid": getattr(ci.card, "card_id", "")})
            if act_abilities_of is not None:
                try:
                    abss = act_abilities_of(ci)
                except Exception:
                    abss = []
                for k, ab in enumerate(abss):
                    txt = (getattr(ab, "text", "") or "").strip().replace("\n", " ")
                    out["acts"].append({"pos": pos, "ab": k, "name": ci.card.name,
                                        "text": txt[:70],
                                        "cost": [getattr(s, "op", "") for s in (getattr(ab, "cost", None) or [])]})
        return out

    def state(self, log_tail: int = 60) -> dict:
        """UI 轮询用：一帧完整状态（含当前请求 / 可操作项 / 棋盘投影 / 日志）。

        引擎线程可能正在改动 game（主循环不持本房间锁）⇒ 快照有撕裂风险，
        任何异常都退回上一帧并标记 `stale`，绝不把异常抛给 Kotlin 调用方。
        """
        try:
            with self._lock:
                g = self.game
                proj = self.snaps.get(self.human) or {}
                players = proj.get("players") or [{}, {}]
                mine = self._slim_side(players[0] or {}, True)
                theirs = self._slim_side(players[1] or {}, False)
                req = self.req
                st = {
                    "ok": g is not None,
                    "turn": int(proj.get("turn", 0) or 0),
                    "phase": str(proj.get("phase", "") or ""),
                    "turn_player": int(proj.get("turn_player", 0) or 0),
                    "my_turn": int(proj.get("turn_player", -1)) == self.human,
                    "main": bool(self.main_open),
                    "waiting": str(self.waiting or ""),
                    "req": dict(req) if req else None,
                    "flash": list(self.flash),
                    "eq": self.eq,
                    "over": self.over,
                    "logs": list(self.logs)[-int(log_tail):],
                    "snap": {"turn": int(proj.get("turn", 0) or 0),
                             "phase": str(proj.get("phase", "") or ""),
                             "turn_player": int(proj.get("turn_player", 0) or 0),
                             "me": mine, "you": theirs},
                    "actions": self._actions(),
                    "stats": dict(self.stats),
                }
        except Exception as e:
            last = self._last_state
            if last is not None:
                out = dict(last)
                out["stale"] = True
                return out
            return {"ok": False, "error": "%s: %s" % (type(e).__name__, e),
                    "logs": [], "snap": {}, "actions": {}, "req": None,
                    "main": False, "stats": {}}
        self._last_state = st
        return st

    def zone(self, seat: int, name: str) -> dict:
        """取某区域的**全量**卡列表（休息室/等级/时计/回忆/高潮区；M3b 的「查看区域」用）。"""
        seat = 0 if int(seat) not in (0, 1) else int(seat)
        if name not in ("level", "clock", "wr", "memory", "cx", "hand", "stock", "deck"):
            return {"ok": False, "error": "未知区域"}
        with self._lock:
            proj = self.snaps.get(self.human) or {}
            players = proj.get("players") or []
            side = (players[seat] if seat < len(players) else None) or {}
            if name in ("stock", "deck"):
                return {"ok": True, "count": int(side.get(name, 0) or 0), "cards": []}
            cards = side.get(name) or []
            if name == "hand" and seat != self.human:
                return {"ok": True, "count": int(side.get("hand_count", len(cards)) or 0),
                        "cards": []}
            out = []
            for c in cards:
                d = dict(c)
                stamp_images(d)
                out.append(d)
            return {"ok": True, "count": len(out), "cards": out}


# ------------------------------------------------------------------ 自动回答
class AutoAnswer:
    """为每种 kind 生成**合法**响应的自动回答器。

    用途：① 桌面自测（`_m3_selftest.py` 跑完整一局，验证协议无死角）；
    ② 真机无头验收（`m3_main.selftest()`）；③ 将来做「托管」按钮。
    策略保守（能不做就不做），只为「不卡死 + 语义合法」。
    """

    def __init__(self, prefer_yes: bool = True):
        self.prefer_yes = bool(prefer_yes)

    def answer(self, kind: str, p: dict) -> dict:
        p = p or {}
        if kind == "ask_yes_no":
            return {"yes": self.prefer_yes}
        if kind == "choose_cards":
            nids = [c.get("nid") for c in (p.get("cards") or []) if c.get("nid")]
            nmin = int(p.get("nmin", 0) or 0)
            nmax = int(p.get("nmax", 0) or 0)
            n = max(nmin, 1) if nids else 0
            if nmax > 0:
                n = min(n, nmax)
            return {"nids": nids[:n]}
        if kind in ("choose_option", "choose_trait", "choose_open_position",
                    "choose_number", "reveal_up_to", "choose_order", "exchange",
                    "choose_encore_event", "climax", "levelup", "discard", "attack",
                    "encore", "counter", "mulligan", "clock", "ask_number"):
            return self._phase_answer(kind, p)
        if kind == "reorder_cards":
            return {"nids": [c.get("nid") for c in (p.get("cards") or []) if c.get("nid")]}
        if kind in ("confirm_flipped", "damage", "show_flipped"):
            return {}
        return {}

    def _phase_answer(self, kind: str, p: dict) -> dict:
        if kind == "choose_option":
            return {"idx": 0}
        if kind == "choose_trait":
            tr = p.get("traits") or []
            return {"trait": tr[0] if tr else None}
        if kind == "choose_open_position":
            cands = p.get("cands") or []
            return {"pos": int(cands[0]) if cands else -1}
        if kind == "choose_number":
            return {"n": 0}
        if kind == "reveal_up_to":
            return {"k": int(p.get("n", 0) or 0)}
        if kind == "choose_order":
            n = int(p.get("n", 0) or 0)
            return {"order": list(range(n))}
        if kind == "exchange":
            return {"deck": [], "hand": []}
        if kind == "choose_encore_event":
            return {"idx": 0}
        if kind == "climax":
            return {"idx": 0 if (p.get("hand") or []) else -1}
        if kind == "levelup":
            return {"idx": 0}
        if kind == "discard":
            return {"idxs": list(range(int(p.get("n", 0) or 0)))}
        if kind == "attack":
            atk = (p.get("attackers") or [{}])[0]
            types = atk.get("types") or ["direct"]
            return {"pos": int(atk.get("pos", 0)), "type": types[0]}
        if kind == "encore":
            return {"yes": False}
        if kind == "counter":
            return {"yes": False}
        if kind == "mulligan":
            return {"swap": []}
        if kind == "clock":
            return {"yes": False, "idx": 0}
        if kind == "ask_number":
            return {"n": int(p.get("min", 0) or 0)}
        return {}


# ------------------------------------------------------------------ 会话
class M3Session:
    """一局「人对 AI」对战：引擎跑在后台线程，UI 轮询 `state()`。

    玩家固定坐 seat 0（投影里 `me`），AI 坐 seat 1。
    """

    def __init__(self, pool=None, log_tail: int = 1200):
        self.pool = pool
        self.room: Optional[LocalRoom] = None
        self.thread: Optional[threading.Thread] = None
        self.result: Optional[dict] = None
        self.error: str = ""
        self.decks: Dict[str, List[str]] = {}
        self.started_at = 0.0
        self._auto = False
        self._auto_thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._lock = threading.RLock()
        if pool is not None:
            self.set_pool(pool)

    # ------------------------------------------------------------ 卡池
    def set_pool(self, pool) -> None:
        self.pool = pool
        self.decks = dict(getattr(pool, "decks", {}) or {})
        CARD_IMG.clear()
        # 注意：`Pool.cards` 是 **dict（cid → Card）**，不是 list —— 直接 for 会遍历到卡号字符串，
        # 建成空映射（M3a 的卡图一直没出来就是这个）。dict/list 都兼容：
        _cards = getattr(pool, "cards", None) or {}
        _it = _cards.values() if hasattr(_cards, "values") else _cards
        for c in _it:
            cid = getattr(c, "card_id", "")
            # 官网上传的图路径可能带 `?ver=20231215` 查询串（46 张），拼本地路径前必须剥掉
            img = (getattr(c, "image", "") or "").split("?", 1)[0].strip()
            if cid and img and cid not in CARD_IMG:
                CARD_IMG[cid] = img

    # ------------------------------------------------------------ 开局
    def start(self, deck_a: str = "", deck_b: str = "", seed: int = 0,
              max_turns: int = 300, names: tuple = ("你", "AI"), auto: bool = False,
              first: Optional[int] = None) -> dict:
        """起一局。`deck_a` 是玩家卡组名（默认取扫到的第一副）。"""
        from ws.game import Game, PlayerState
        from ws.battle import play_turn
        from ws.proxy import ProxyController

        if self.pool is None:
            return {"ok": False, "error": "卡池未装载"}
        names_avail = sorted(self.decks.keys())
        if not names_avail:
            return {"ok": False, "error": "没有可用卡组"}
        da = deck_a or names_avail[0]
        db = deck_b or (names_avail[1] if len(names_avail) > 1 else names_avail[0])
        if da not in self.decks or db not in self.decks:
            return {"ok": False, "error": "卡组名无效", "decks": names_avail}
        cards_a = self.pool.deck_instances(self.decks[da])
        cards_b = self.pool.deck_instances(self.decks[db])
        if len(cards_a) < 40 or len(cards_b) < 40:
            return {"ok": False, "error": "卡组有效卡不足（%d/%d，需 ≥40）"
                    % (len(cards_a), len(cards_b))}

        self.quit()
        room = LocalRoom(human_seat=0, log_tail=2400)
        self.room = room
        self.result = None
        self.error = ""
        self._auto = bool(auto)
        self._stop.clear()

        rng = random.Random(seed)
        fp = rng.choice([0, 1]) if first is None else int(first)

        def _run() -> None:
            try:
                def _log_msg(m: Any) -> None:
                    room.broadcast(P.msg_log(str(m)))

                g = Game(PlayerState(names[0], cards_a), PlayerState(names[1], cards_b),
                         first_player=fp, log=_log_msg)
                room.game = g
                c0 = ProxyController(g, g.players[0], room, 0)
                c1 = AIController(g, g.players[1])
                c1.is_human = False
                g.controller_p1, g.controller_p2 = c0, c1
                room.broadcast(P.msg_start("local", 0, 0))
                g.shuffle(g.players[0])
                g.shuffle(g.players[1])
                for pl in g.players:
                    g.draw(pl, 5)
                room.broadcast(P.msg_log("先手：%s" % g.turn_player.name))
                ctrl_of = {0: c0, 1: c1}
                for idx, pl in enumerate(g.players):
                    ctrl = ctrl_of[0] if pl is g.players[0] else ctrl_of[1]
                    try:
                        swap = ctrl.decide_mulligan(g, pl) or []
                    except Exception:
                        swap = []
                    for ci in swap:
                        g.move_to(ci, "waitingroom")
                    if swap:
                        g.draw(pl, len(swap))
                        room.broadcast(P.msg_log("[置换] %s 换掉 %d 张手牌" % (pl.name, len(swap))))
                turns = 0
                while not g.game_over() and turns < int(max_turns) and not room.closed:
                    turns += 1
                    ctrl = ctrl_of[0] if g.turn_player is g.players[0] else ctrl_of[1]
                    g._current_controller = ctrl
                    try:
                        play_turn(g, ctrl)
                    except Exception as e:
                        import traceback
                        room.broadcast(P.msg_log("[异常] %s: %s" % (type(e).__name__, e)))
                        traceback.print_exc()
                        break
                    room.broadcast_snaps()
                try:
                    w = g.final_result()
                except Exception:
                    w = None
                name = w.name if w is not None else None
                room.broadcast(P.msg_log("=== %s ===" % (("%s 获胜！" % name) if name else "平局")))
                self.result = {"winner": name, "turns": turns, "over": bool(g.game_over()),
                               "seconds": round(time.perf_counter() - self.started_at, 2),
                               "deck_sizes": [len(cards_a), len(cards_b)],
                               "deck_a": da, "deck_b": db,
                               "stats": dict(room.stats)}
                room.broadcast(P.msg_over(name, list(room.logs)[-80:]))
            except Exception as e:
                import traceback
                self.error = "%s: %s" % (type(e).__name__, e)
                traceback.print_exc()
            finally:
                room.detach()

        self.started_at = time.perf_counter()
        self.thread = threading.Thread(target=_run, daemon=True, name="m3-game")
        self.thread.start()
        if auto:
            self.start_auto()
        return {"ok": True, "deck_a": da, "deck_b": db, "first": fp,
                "decks": names_avail, "auto": bool(auto)}

    # ------------------------------------------------------------ UI 接口
    def state(self, log_tail: int = 60) -> dict:
        room = self.room
        if room is None:
            return {"ok": False, "error": "未开局", "decks": sorted(self.decks.keys()),
                    "running": False}
        st = room.state(log_tail=log_tail)
        st["running"] = bool(self.thread is not None and self.thread.is_alive())
        st["result"] = self.result
        # 房间自己的 error（快照撕裂兜底等）不能被会话的 error 覆盖掉，否则 UI 看不到真因
        st["error"] = self.error or st.get("error", "")
        st["auto"] = bool(self._auto)
        st["decks"] = sorted(self.decks.keys())
        return st

    def answer(self, seq: int, payload: Any) -> dict:
        room = self.room
        if room is None:
            return {"ok": False, "error": "未开局"}
        if isinstance(payload, str):
            try:
                payload = json.loads(payload or "{}")
            except Exception:
                payload = {}
        ok = room.deliver_resp(int(seq), payload or {})
        return {"ok": ok}

    def op(self, action: Any) -> dict:
        room = self.room
        if room is None:
            return {"ok": False, "error": "未开局"}
        if isinstance(action, str):
            try:
                action = json.loads(action or "{}")
            except Exception:
                action = {}
        ok = room.deliver_op(0, action or {})
        return {"ok": ok}

    def quit(self) -> dict:
        self._stop.set()
        room = self.room
        if room is not None:
            try:
                room.detach()
            except Exception:
                pass
        t = self.thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)
        self.room = None
        self.thread = None
        return {"ok": True}

    # ------------------------------------------------------------ 托管/自动
    def start_auto(self, prefer_yes: bool = True) -> dict:
        """启动托管线程：自动回答问题 + 主阶段自动出牌/攻击/结束回合。"""
        if self.room is None:
            return {"ok": False, "error": "未开局"}
        if self._auto_thread is not None and self._auto_thread.is_alive():
            return {"ok": True, "already": True}
        self._auto = True
        self._auto_thread = threading.Thread(target=self._auto_loop, daemon=True,
                                            name="m3-auto", args=(prefer_yes,))
        self._auto_thread.start()
        return {"ok": True}

    def stop_auto(self) -> dict:
        self._auto = False
        th = self._auto_thread
        if th is not None and th.is_alive():
            th.join(timeout=2.0)
        self._auto_thread = None
        return {"ok": True}

    def _auto_loop(self, prefer_yes: bool = True) -> None:
        aa = AutoAnswer(prefer_yes=prefer_yes)
        ops_this_turn = 0
        last_turn = -1
        while not self._stop.is_set():
            room = self.room
            if room is None or room.closed:
                return
            st = room.state(log_tail=1)
            req = st.get("req")
            if req:
                room.deliver_resp(int(req["seq"]), aa.answer(req["kind"], req["payload"]))
                time.sleep(0.02)
                continue
            if st.get("main"):
                if st.get("turn") != last_turn:
                    last_turn = st.get("turn")
                    ops_this_turn = 0
                if ops_this_turn < 40:
                    act = self.auto_step(st)
                    if act is not None:
                        ops_this_turn += 1
                        room.deliver_op(0, act)
                        time.sleep(0.05)
                        continue
                room.deliver_op(0, {"kind": "end"})
                time.sleep(0.05)
                continue
            time.sleep(0.08)

    @staticmethod
    def auto_step(st: dict) -> Optional[dict]:
        """托管的一步主阶段操作（先出牌 → 再起动能力 → 再攻击）。返回 None 表示结束回合。"""
        acts = st.get("actions") or {}
        playable = [h for h in (acts.get("hand") or []) if h.get("can_play")]
        if playable:
            best = playable[0]
            # 角色放空位（0..4 里第一个空的；正面位优先 0..2）
            stage = (st.get("snap", {}).get("me", {}) or {}).get("stage") or []
            used = {int(c.get("pos", -1)) for c in stage}
            pos = next((p for p in (0, 1, 2, 3, 4) if p not in used), -1)
            if pos < 0:
                return {"kind": "end"}
            kind = "event" if best.get("ctype") == "ev" else "play"
            if kind == "play":
                return {"kind": "play", "hand_idx": int(best["idx"]), "pos": int(pos)}
            return {"kind": "event", "hand_idx": int(best["idx"])}
        act = (acts.get("acts") or [])
        if act:
            a = act[0]
            return {"kind": "act", "pos": int(a.get("pos", 0)), "ab": int(a.get("ab", 0))}
        return None

    def wait(self, timeout: float = 60.0) -> bool:
        t = self.thread
        if t is None:
            return True
        t.join(timeout=timeout)
        return not t.is_alive()
