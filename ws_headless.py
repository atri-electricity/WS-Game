# -*- coding: utf-8 -*-
"""M1 无头观战客户端：连接服务器，实时打印对局日志与每回合投影。

用法：python ws_headless.py [房间名] [--host 127.0.0.1] [--port 57321] [--name 观战者]
"""
import argparse
import asyncio
import sys

import websockets

from ws import wsproto as P


def _fmt_stage(pl):
    chars = pl.get("stage", [])
    if not chars:
        return "（空）"
    cells = {c["pos"]: c for c in chars}
    out = []
    for pos in range(5):
        c = cells.get(pos)
        if c is None:
            out.append("·")
        else:
            mark = "横" if c.get("state") == "rest" else "站"
            out.append(f"{pos}:{mark}{c['name']}({c.get('pw', 0)})")
    return " ".join(out)


def _fmt_projection(p: dict):
    lines = []
    lines.append(f"——— 回合 {p['turn']} · 阶段 {p['phase']} · 行动方 P{p['turn_player']} ———")
    for i, pl in enumerate(p["players"]):
        lines.append(
            f"  P{i} {pl['name']}: 手牌{pl['hand_count']} 山札{pl['deck']} "
            f"库存{pl['stock']} 等级{len(pl['level'])} 时钟{len(pl['clock'])} "
            f"控室{len(pl['wr'])} 回忆{len(pl['memory'])} CX{len(pl['cx'])}")
        lines.append(f"    舞台: {_fmt_stage(pl)}")
    return "\n".join(lines)


async def watch(room: str, host: str, port: int, name: str):
    uri = f"ws://{host}:{port}"
    print(f"[客户端] 连接 {uri}，观战房间 {room}…")
    async with websockets.connect(uri) as ws:
        await ws.send(P.encode(P.msg_hello(name)))
        await ws.send(P.encode(P.msg_watch(room)))
        print("[客户端] 已连接，等待对局广播…")
        while True:
            raw = await ws.recv()
            m = P.decode(raw)
            t = m.get("t")
            if t == "welcome":
                print(f"[房间] 加入 {m.get('room')}（{m.get('name')}）")
            elif t == "start":
                print(f"[对局] 开始 —— 房间 {m.get('room')}")
            elif t == "log":
                print(m["msg"], flush=True)
            elif t == "snap":
                print(_fmt_projection(m["p"]), flush=True)
            elif t == "over":
                print(f"\n[对局结束] 胜者：{m.get('winner') or '平局'}")
                print("—— 日志尾部 ——")
                for line in m.get("log_tail", [])[-15:]:
                    print(line)
                return
            elif t == "pong":
                pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("room", nargs="?", default="R1")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=57321)
    ap.add_argument("--name", default="观战者")
    a = ap.parse_args()
    try:
        asyncio.run(watch(a.room, a.host, a.port, a.name))
    except (KeyboardInterrupt, ConnectionError) as e:
        print(f"\n[客户端] 断开：{e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
