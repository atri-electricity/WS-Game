# -*- coding: utf-8 -*-
"""M1 联机服务器：托管权威 WS 对局（服务器跑引擎 + AI），向订阅者广播投影/日志。

用法：python ws_server.py [--host 127.0.0.1] [--port 57321]
"""
import asyncio
import json
import os
import random
import sys
import threading
import time
from typing import Dict, List, Optional

import websockets

# ---- 数据根解析：服务器直接访问客户端数据路径（无需复制数据）----
# 优先级：--data 参数 > 同级 WSGame 客户端目录（默认部署 dist\WSGame）> 自身目录
def _resolve_data_root() -> Optional[str]:
    argv = sys.argv[1:]
    for i, a in enumerate(argv):
        if a == "--data" and i + 1 < len(argv):
            return os.path.abspath(argv[i + 1])
        if a.startswith("--data="):
            return os.path.abspath(a.split("=", 1)[1])
    exe_dir = os.path.dirname(os.path.abspath(
        sys.executable if getattr(sys, "frozen", False) else __file__))
    cand = os.path.abspath(os.path.join(exe_dir, "..", "WSGame"))
    if os.path.isdir(os.path.join(cand, "jp_data")):
        return cand
    return None


_DATA_ROOT = _resolve_data_root()
if _DATA_ROOT:
    os.environ["WS_DATA_ROOT"] = _DATA_ROOT

import ws_client as C
from ws.game import Game, PlayerState
from ws.ai import AIController
from ws.battle import play_turn
from ws import wsproto as P
from ws.proxy import PvpRoom


class Room:
    """一局权威对局：后台线程跑引擎 + 两个服务器托管 AI，广播投影与日志。"""

    def __init__(self, room_id: str, deck1: str, deck2: str,
                 on_broadcast, loop: asyncio.AbstractEventLoop):
        self.room_id = room_id
        self.deck1 = deck1
        self.deck2 = deck2
        self.on_broadcast = on_broadcast          # (msg_dict) -> None，线程安全
        self.loop = loop
        self.subscribers: set = set()             # 客户端 id 集合
        self.logs: List[str] = []
        self.done = False
        self.winner: Optional[str] = None
        self._thread: Optional[threading.Thread] = None
        self.game = None

    # ---------------- 游戏构建（照抄本地 Session 的组局方式） ----------------
    def _setup_game(self):
        d1 = [C._cards[i] for i in C._decks[self.deck1] if i in C._cards]
        d2 = [C._cards[i] for i in C._decks[self.deck2] if i in C._cards]
        first = random.choice([0, 1])
        g = Game(PlayerState("AI-1", d1), PlayerState("AI-2", d2),
                 first_player=first, log=self._log)
        self.game = g
        self.c1 = AIController(g, g.players[0])
        self.c2 = AIController(g, g.players[1])
        try:
            self.c1.load_profile(C.profile_for(self.deck1), C._cards)
        except Exception:
            pass
        try:
            self.c2.load_profile(C.profile_for(self.deck2), C._cards)
        except Exception:
            pass
        g.controller_p1 = self.c1
        g.controller_p2 = self.c2
        g.shuffle(g.players[0])
        g.shuffle(g.players[1])
        for pl in g.players:
            g.draw(pl, 5)
        self._log(f"先手：{g.turn_player.name}")

    def _log(self, msg):
        self.logs.append(str(msg))
        if len(self.logs) > 600:
            self.logs = self.logs[-600:]
        self.on_broadcast(P.msg_log(str(msg)))

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def status(self) -> dict:
        """对局状态快照（服务器监控用）。"""
        g = self.game
        players = []
        if g is not None:
            for pl in g.players:
                players.append({
                    "name": pl.name,
                    "hand": len(pl.hand),
                    "deck": len(pl.deck),
                    "stock": len(pl.stock),
                    "level": pl.level_number,
                    "clock": len(pl.clock),
                    "wr": len(pl.waiting_room),
                    "chars": len(pl.all_stage_chars()),
                })
        return {
            "room": self.room_id,
            "mode": "AI托管",
            "done": self.done,
            "winner": self.winner,
            "turn": getattr(g, "turn_count", 0) if g else 0,
            "phase": getattr(g, "phase", "") if g else "",
            "turn_player": g.turn_player.name if g and g.turn_player else "",
            "players": players,
        }

    # ---------------- 对局循环（同步，与本地 AI vs AI 一致） ----------------
    def _run(self):
        from ws.tkui import SessionStopped
        self._setup_game()
        g = self.game
        for pl in g.players:
            ctrl = self.c1 if pl is g.players[0] else self.c2
            try:
                to_swap = ctrl.decide_mulligan(g, pl)
            except SessionStopped:
                to_swap = []
            for ci in to_swap:
                g.move_to(ci, "waitingroom")
            if to_swap:
                g.draw(pl, len(to_swap))
                self._log(f"[置换] {pl.name} 换掉 {len(to_swap)} 张手牌")
        guard = 0
        while not g.game_over() and guard < 300:
            guard += 1
            ctrl = self.c1 if g.turn_player is g.players[0] else self.c2
            g._current_controller = ctrl
            try:
                play_turn(g, ctrl)
            except SessionStopped:
                break
            except Exception as e:
                self._log(f"[异常] {type(e).__name__}: {e}")
                break
            # 每回合广播一次全量投影
            self.on_broadcast(P.msg_snap(P.projection_for(g)))
            time.sleep(0.05)   # 防止广播过快压垮订阅端
        if not g.game_over():
            # 打到回合上限也算结束
            w = g.final_result()
        else:
            w = g.final_result()
        self.winner = w.name if w else None
        if self.winner is None:
            self._log("=== 平局 ===")
        else:
            self._log(f"=== {self.winner} 获胜！===")
        self.done = True
        self.on_broadcast(P.msg_over(self.winner, list(self.logs[-80:])))


class Hub:
    """房间注册表 + 客户端会话管理。"""

    def __init__(self):
        self.rooms: Dict[str, Room] = {}
        self._seq = 0

    def create_room(self, deck1: str, deck2: str, loop) -> Room:
        self._seq += 1
        rid = f"R{self._seq}"
        room = Room(rid, deck1, deck2, self._broadcast_to_room, loop)
        self.rooms[rid] = room
        room.start()
        return room

    def _broadcast_to_room(self, room: Room, msg: dict):
        for cid in list(room.subscribers):
            q = self._client_queues.get(cid)
            if q is not None:
                try:
                    # 房间线程跨线程入队：经事件循环线程安全投递
                    room.loop.call_soon_threadsafe(q.put_nowait, msg)
                except Exception:
                    pass


def make_hub():
    hub = Hub()
    hub._client_queues = {}
    hub._client_seq = 0

    def attach(room: Room, cid: int, q: asyncio.Queue):
        room.subscribers.add(cid)
        hub._client_queues[cid] = q
        q.put_nowait(P.msg_welcome("观战者", room.room_id, None))
        q.put_nowait(P.msg_start(room.room_id))
        for line in room.logs[-40:]:
            q.put_nowait(P.msg_log(line))
        if room.game is not None:
            q.put_nowait(P.msg_snap(P.projection_for(room.game)))
        if room.done:
            q.put_nowait(P.msg_over(room.winner, list(room.logs[-80:])))

    def detach(room: Room, cid: int):
        room.subscribers.discard(cid)
        hub._client_queues.pop(cid, None)

    hub._attach_fn = attach
    hub._detach_fn = detach
    hub._broadcast_fn = hub._broadcast_to_room
    hub.pvp_rooms = {}
    hub._pvp_seq = 0
    hub._pvp_free = set()   # 已销毁的空房间号：创建时优先复用（房主退出后再建不 +1）
    return hub


def _next_pvp_rid(hub) -> str:
    """分配房间号：优先复用已回收的空房间号，否则递增。"""
    if hub._pvp_free:
        return f"P{hub._pvp_free.pop()}"
    hub._pvp_seq += 1
    return f"P{hub._pvp_seq}"


def _recycle_pvp_rid(hub, rid: str):
    """回收房间号（房间已销毁/创建失败），下次创建复用。"""
    try:
        hub._pvp_free.add(int(rid[1:]))
    except Exception:
        pass


async def handler(ws, hub):
    cid = hub._client_seq
    hub._client_seq += 1
    q: asyncio.Queue = asyncio.Queue()
    room: Optional[Room] = None
    pvp: Optional[PvpRoom] = None
    pvp_seat: Optional[int] = None
    try:
        # 发送循环：从队列取消息发给客户端（房间线程 put_nowait，线程安全）
        async def pump():
            while True:
                m = await q.get()
                if m is None:
                    break
                await ws.send(P.encode(m))
        pump_task = asyncio.create_task(pump())
        async for raw in ws:
            try:
                m = P.decode(raw)
            except Exception:
                continue
            t = m.get("t")
            if t == "hello":
                await q.put(P.msg_welcome(m.get("name", "观战者"), "", None))
            elif t == "watch":
                rid = m.get("room", "")
                r = hub.rooms.get(rid)
                if r is None:
                    await q.put(P.msg_log(f"[错误] 房间 {rid} 不存在"))
                else:
                    room = r
                    hub._attach_fn(r, cid, q)
            elif t == "createpvp":
                rid = _next_pvp_rid(hub)
                pr = PvpRoom(rid, asyncio.get_running_loop())
                pr.ban_check = bool(m.get("ban_check", False))
                hub.pvp_rooms[rid] = pr
                pvp = pr
                pvp_seat = 0
                deck_ids = m.get("deck_ids") or []
                # 开启禁限检查时：房主自己的卡组也要通过检查（数据一致 + 禁限）
                if pr.ban_check:
                    ok, why = _check_join_deck(m.get("deck") or "", deck_ids)
                    if not ok:
                        await q.put(P.msg_join_fail(f"你的卡组未通过检查：{why}"))
                        hub.pvp_rooms.pop(rid, None)
                        _recycle_pvp_rid(hub, rid)
                        pvp = None
                        break
                pr.attach(0, q, m.get("name", "玩家1"), m.get("deck") or None,
                          deck_ids)
                await q.put(P.msg_created(rid, 0, m.get("name", "玩家1")))
            elif t == "joinpvp":
                rid = m.get("room", "")
                pr = hub.pvp_rooms.get(rid)
                if pr is None:
                    await q.put(P.msg_log(f"[错误] 房间 {rid} 不存在"))
                elif len(pr.seat_queues) >= 2:
                    await q.put(P.msg_log(f"[错误] 房间 {rid} 已满"))
                elif getattr(pr, "ban_check", False):
                    deck_ids = m.get("deck_ids") or []
                    ok, why = _check_join_deck(m.get("deck") or "", deck_ids)
                    if not ok:
                        await q.put(P.msg_join_fail(f"你的卡组未通过检查：{why}"))
                    else:
                        pvp = pr
                        pvp_seat = 1
                        pr.attach(1, q, m.get("name", "玩家2"), m.get("deck") or None,
                                  deck_ids)
                        await q.put(P.msg_joined(rid, 1, m.get("name", "玩家2")))
                else:
                    pvp = pr
                    pvp_seat = 1
                    pr.attach(1, q, m.get("name", "玩家2"), m.get("deck") or None,
                              m.get("deck_ids") or [])
                    await q.put(P.msg_joined(rid, 1, m.get("name", "玩家2")))
            elif t == "resp":
                if pvp is not None:
                    pvp.deliver_resp(int(m.get("seq", -1)), m.get("p", {}) or {})
            elif t == "op":
                if pvp is not None and pvp_seat is not None:
                    pvp.deliver_op(pvp_seat, m.get("a", {}) or {})
            elif t == "reopen":
                # 重开协商：双方确认后服务器重新开局
                if pvp is not None and pvp_seat is not None:
                    pvp.reopen(pvp_seat)
            elif t == "ping":
                await q.put(P.msg_pong())
        await q.put(None)
        await pump_task
    except Exception:
        pass
    finally:
        if room is not None:
            hub._detach_fn(room, cid)
        if pvp is not None and pvp_seat is not None:
            pvp.detach(pvp_seat)
            # 房间空（双方都已离开）：从 hub 移除并回收房间号，下次创建复用
            if getattr(pvp, "done", False):
                try:
                    if hub.pvp_rooms.get(pvp.room_id) is pvp:
                        hub.pvp_rooms.pop(pvp.room_id, None)
                        _recycle_pvp_rid(hub, pvp.room_id)
                except Exception:
                    pass


def _check_join_deck(deck: str, deck_ids: Optional[list] = None) -> tuple:
    """检查联机卡组是否可通过（禁限检查开启时）：
    1) 数据核对：卡组内所有卡号都存在于服务器本地卡池（与本地数据一致）；
    2) 禁限检查：按 Neo-Standard 禁限表（使用不可=禁止 / X種選抜=选拔 /
       X枚まで使用可=限制）。
    deck_ids 非空时使用客户端传来的临时卡组（服务器无需同名卡组文件）。
    返回 (ok, 原因)。"""
    ids = list(deck_ids or [])
    if not C._cards:
        try:
            C.load_data()
        except Exception:
            pass
    if not ids:
        if not deck:
            return False, "未选择卡组"
        ids = list(C._decks.get(deck) or [])
        if not ids:
            return False, "卡组不存在或为空"
    # 1) 数据核对：卡号均在本地卡池
    unknown = [c for c in ids if c not in C._cards]
    if unknown:
        return False, f"卡组含本地不存在的卡（数据不一致）：{unknown[:3]}"
    # 2) 禁限检查
    try:
        import ws.banlist as BL
        viol = BL.check_deck(ids, fmt="neo")
        if viol:
            return False, "；".join(viol[:3])
    except Exception:
        pass
    return True, ""


def make_default_room(hub, loop, deck1: Optional[str] = None,
                      deck2: Optional[str] = None) -> Optional[Room]:
    """加载卡库并创建默认房间（服务器托管 AI 对局）。"""
    if not C._cards:
        C.load_data()
    if not C._decks:
        return None
    d1 = deck1 or list(C._decks.keys())[0]
    d2 = deck2 or (list(C._decks.keys())[1] if len(C._decks) > 1 else d1)
    rid = "R1"
    room = Room(rid, d1, d2,
                lambda m: hub._broadcast_fn(hub.rooms[rid], m), loop)
    hub.rooms[rid] = room
    room.start()
    return room


async def _setup_test_server(loop, hub, host: str, port: int,
                             deck1: Optional[str] = None,
                             deck2: Optional[str] = None):
    """测试辅助：在指定事件循环内创建默认房间并起 WebSocket 服务。"""
    room = make_default_room(hub, loop, deck1, deck2)
    server = await websockets.serve(lambda ws: handler(ws, hub), host, port)
    return server


async def _setup_pvp_server(loop, hub, host: str, port: int):
    """测试辅助：只起 WebSocket 服务（pvp 模式，不建默认 AI 房间）。"""
    if not C._cards:
        C.load_data()
    server = await websockets.serve(lambda ws: handler(ws, hub), host, port)
    return server


def _fmt_status(st: dict) -> str:
    """格式化一条房间状态（监控打印用）。"""
    pl = st.get("players", [])
    segs = []
    for p in pl:
        segs.append(f"{p.get('name')}(手{p.get('hand')}/牌{p.get('deck')}/费{p.get('stock')}"
                    f"/等{p.get('level')}/时{p.get('clock')}/场{p.get('chars')})")
    tail = f" · {st.get('winner')} 胜" if st.get("done") else \
        f" · 回合{st.get('turn')} {st.get('phase')} · 行动方 {st.get('turn_player')}"
    return f"[{st.get('room')} {st.get('mode')}] {' | '.join(segs)}{tail}"


# ---------------------------------------------------------------------------
# cloudflared 隧道（内置）：WSGServer --tunnel 时自动拉起 quick tunnel，
# 把本机 WebSocket 端口暴露为公网 wss://xxx.trycloudflare.com 地址
# ---------------------------------------------------------------------------

def _program_dir() -> str:
    """程序所在目录：打包（frozen）时为 exe 所在目录，源码运行为本文件目录。
    （PyInstaller 打包后 __file__ 指向 _internal 内嵌目录，需用 sys.executable
    定位真实目录——cloudflared.exe 与 cloudflared_url.txt 都在 exe 同目录）"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _find_cloudflared() -> Optional[str]:
    """定位 cloudflared：优先服务器同目录 cloudflared.exe（发行包可附带），
    其次 PATH。返回可执行路径或 None。"""
    import shutil
    cand = os.path.join(_program_dir(), "cloudflared.exe")
    if os.path.isfile(cand):
        return cand
    return shutil.which("cloudflared")


def start_cloudflared_tunnel(port: int, url_file: Optional[str] = None):
    """拉起 cloudflared quick tunnel 指向本地 http://localhost:<port>。

    quick tunnel 的公开 https://xxx.trycloudflare.com 打印在 stderr，后台线程
    解析后：打印到服务器控制台、写 url_file（供房主查看/转发）。WebSocket
    客户端用 wss:// 前缀连接该地址（无端口）。

    返回子进程 Popen（调用方负责 terminate）或 None（cloudflared 不可用）。
    """
    import re as _re
    import subprocess
    import threading
    bin_path = _find_cloudflared()
    if not bin_path:
        print("[隧道] 未找到 cloudflared：请把 cloudflared.exe 放到服务器同目录，"
              "或加入 PATH 后重试。下载："
              "https://developers.cloudflare.com/cloudflare-one/connections/"
              "connect-networks/downloads/", flush=True)
        return None
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            [bin_path, "tunnel", "--url", f"http://localhost:{port}",
             "--no-autoupdate"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            creationflags=flags)
    except Exception as e:
        print(f"[隧道] cloudflared 启动失败：{e}", flush=True)
        return None
    state = {"url": None}

    def _on_url(url: str):
        # url = 完整 https://xxx.trycloudflare.com；客户端需 wss:// 前缀
        state["url"] = url
        wss = url.replace("https://", "wss://", 1) if url.startswith("https://") \
            else f"wss://{url}"
        print(f"[隧道] 公网地址已就绪（对手在客户端『服务器』填）：{wss}", flush=True)
        if url_file:
            try:
                with open(url_file, "w", encoding="utf-8") as fh:
                    fh.write(f"{wss}\n")
                print(f"[隧道] 地址已写入 {url_file}", flush=True)
            except Exception:
                pass

    def _reader():
        try:
            for raw in iter(proc.stderr.readline, b""):
                line = raw.decode("utf-8", "replace")
                if state["url"] is None:
                    m = _re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
                    if m:
                        _on_url(m.group(0))
        except Exception:
            pass

    threading.Thread(target=_reader, daemon=True).start()

    # 服务器进程退出时清理隧道子进程（覆盖 KeyboardInterrupt / 异常退出路径）
    import atexit

    def _cleanup():
        try:
            if proc.poll() is None:
                proc.terminate()
        except Exception:
            pass

    atexit.register(_cleanup)
    print("[隧道] cloudflared 已启动，等待公网地址…（获取后发给对手）", flush=True)
    return proc


def _all_rooms(hub):
    out = []
    for r in hub.rooms.values():
        try:
            out.append(r.status())
        except Exception:
            pass
    for r in hub.pvp_rooms.values():
        try:
            out.append(r.status())
        except Exception:
            pass
    return out


async def monitor(hub, interval: float = 10.0):
    """服务器对局监控：周期打印所有房间状态 + stdin 命令。

    命令：list（概览）/ status [房间]（详情）/ log [房间]（日志尾部）/ quit
    """
    print("[监控] 命令：list / status [房间] / log [房间] / quit（每 10 秒自动打印一次概览）")

    async def periodic():
        while True:
            await asyncio.sleep(interval)
            try:
                rooms = _all_rooms(hub)
                print(f"\n[监控] 当前房间 {len(rooms)} 个：", flush=True)
                for st in rooms:
                    print("  " + _fmt_status(st), flush=True)
            except Exception as e:
                print(f"[监控] 周期打印异常：{e}", flush=True)

    asyncio.create_task(periodic())
    while True:
        try:
            line = await asyncio.to_thread(sys.stdin.readline)
        except Exception:
            await asyncio.sleep(1)
            continue
        if not line:
            await asyncio.sleep(1)
            continue
        cmd = line.strip()
        parts = cmd.split()
        if not parts:
            continue
        c = parts[0].lower()
        if c in ("quit", "exit", "q"):
            print("[监控] 退出", flush=True)
            return
        rooms = _all_rooms(hub)
        if c in ("list", "ls"):
            print(f"[监控] 当前房间 {len(rooms)} 个：", flush=True)
            for st in rooms:
                print("  " + _fmt_status(st), flush=True)
        elif c in ("status", "st"):
            rid = parts[1] if len(parts) > 1 else ""
            for st in rooms:
                if not rid or st.get("room") == rid:
                    print("  " + _fmt_status(st), flush=True)
        elif c in ("log", "l"):
            rid = parts[1] if len(parts) > 1 else ""
            found = False
            for room in list(hub.rooms.values()) + list(hub.pvp_rooms.values()):
                if not rid or room.room_id == rid:
                    found = True
                    for line2 in room.logs[-25:]:
                        print("   " + line2, flush=True)
            if not found:
                print(f"[监控] 房间 {rid} 不存在", flush=True)
        else:
            print("[监控] 未知命令（list / status [房间] / log [房间] / quit）", flush=True)


async def main(host: str = "127.0.0.1", port: int = 57321,
               deck1: Optional[str] = None, deck2: Optional[str] = None,
               demo: bool = False, tunnel: bool = False):
    try:
        sys.stdout.reconfigure(line_buffering=True)   # 监控输出实时可见
    except Exception:
        pass
    C.load_data()
    if _DATA_ROOT:
        print(f"[服务器] 数据根（客户端目录）：{_DATA_ROOT}", flush=True)
    else:
        print("[服务器] 数据根：自身目录（未找到同级 WSGame，可用 --data <客户端目录> 指定）", flush=True)
    if not C._decks:
        print("[错误] 卡组库为空，无法开局", flush=True)
        return
    hub = make_hub()
    if demo:
        d1 = deck1 or list(C._decks.keys())[0]
        d2 = deck2 or (list(C._decks.keys())[1] if len(C._decks) > 1 else d1)
        print(f"[服务器] 卡库 {len(C._cards)} 张，可用卡组 {len(C._decks)} 副", flush=True)
        room = make_default_room(hub, asyncio.get_running_loop(), d1, d2)
        if room is None:
            return
        print(f"[服务器] 演示对局（AI 托管）：{d1} vs {d2}（房间 {room.room_id}，可观战）", flush=True)
    else:
        print(f"[服务器] 卡库 {len(C._cards)} 张，可用卡组 {len(C._decks)} 副", flush=True)
        print("[服务器] 联机模式：等待玩家建房/加入（可用 --demo 开一局 AI 托管演示）", flush=True)
    # 双栈监听：`--host ::` 时同时监听 IPv4 与 IPv6（IPv6 直连/公网联机用）。
    # Windows 上 asyncio 对 host="::" 默认只开 IPv6（IPV6_V6ONLY=1），
    # 手动创建 socket 关掉 V6ONLY 即可双栈，IPv4 客户端照常可连
    url_file = os.path.join(_program_dir(), "cloudflared_url.txt")
    tunnel_proc = None
    if tunnel:
        # --tunnel：内置 cloudflared quick tunnel，把本地端口暴露为公网 wss 地址
        tunnel_proc = start_cloudflared_tunnel(port, url_file)
    if host == "::":
        import socket as _sock
        sock = _sock.socket(_sock.AF_INET6, _sock.SOCK_STREAM)
        try:
            sock.setsockopt(_sock.IPPROTO_IPV6, _sock.IPV6_V6ONLY, 0)
        except OSError:
            pass
        try:
            sock.setsockopt(_sock.SOL_SOCKET, _sock.SO_REUSEADDR, 1)
        except OSError:
            pass
        sock.bind(("::", port))
        sock.listen(128)
        listen_desc = "0.0.0.0 + [::] (IPv4+IPv6 双栈)"
        async with websockets.serve(lambda ws: handler(ws, hub), sock=sock):
            print(f"[服务器] 监听 {listen_desc}:{port} —— 联机：python ws_client.py --net --host {host}:{port} --name 玩家", flush=True)
            try:
                await monitor(hub)
            finally:
                if tunnel_proc is not None:
                    try:
                        tunnel_proc.terminate()
                    except Exception:
                        pass
        return
    async with websockets.serve(lambda ws: handler(ws, hub), host, port):
        print(f"[服务器] 监听 {host}:{port} —— 联机：python ws_client.py --net --host {host}:{port} --name 玩家", flush=True)
        try:
            await monitor(hub)
        finally:
            if tunnel_proc is not None:
                try:
                    tunnel_proc.terminate()
                except Exception:
                    pass


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=57321)
    ap.add_argument("--data", default=None,
                    help="数据根目录（jp_data/decks 所在处；默认自动使用同级 WSGame 客户端目录）")
    ap.add_argument("--deck1", default=None)
    ap.add_argument("--deck2", default=None)
    ap.add_argument("--demo", action="store_true",
                    help="启动时自动开一局 AI 托管对局（用于观战/演示）")
    ap.add_argument("--tunnel", action="store_true",
                    help="内置 cloudflared 隧道：把本地 57321 暴露为公网 wss://xxx."
                         "trycloudflare.com（需 cloudflared.exe 在服务器同目录或 PATH；"
                         "地址打印到控制台并写入 cloudflared_url.txt，对手填 wss:// 地址）")
    a = ap.parse_args()
    try:
        asyncio.run(main(a.host, a.port, a.deck1, a.deck2, a.demo, a.tunnel))
    except KeyboardInterrupt:
        print("\n[服务器] 已停止")
