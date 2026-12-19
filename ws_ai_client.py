# -*- coding: utf-8 -*-
"""M2 无头 AI 联机玩家：连服务器 pvp 房间，效果决策（选卡/是非/选项…）本地完成并回传。

用法（两个终端，其一为房主）：
  python ws_ai_client.py --host 127.0.0.1 --port 57321 --name AI-甲        # 建房
  python ws_ai_client.py --host 127.0.0.1 --port 57321 --name AI-乙 --join P1
"""
import argparse
import asyncio
import sys

import websockets

from ws import wsproto as P


class RemoteDecider:
    """轻量远程决策：基于候选卡元数据与 prompt 文本的启发式（无需本地卡库/状态镜像）。"""

    def decide(self, kind: str, p: dict) -> dict:
        fn = getattr(self, "_" + kind, None)
        if fn is None:
            return {}
        return fn(p)

    # ---- 选卡：丢弃→低价值优先；加攻→前排站立优先；否则高价值 ----
    def _choose_cards(self, p):
        cards = p.get("cards", []) or []
        nmin, nmax = int(p.get("nmin", 0)), int(p.get("nmax", 1))
        prompt = p.get("prompt", "")
        if not cards:
            return {"nids": []}
        is_discard = any(k in prompt for k in ("丢弃", "舍弃", "弃", "费用", "送"))
        is_power = ("力量" in prompt) or ("攻击力" in prompt)

        def val(c):
            if c.get("ctype") == "cx":
                return 200
            if c.get("ctype") == "ev":
                return 150
            return c.get("pw", 0) - c.get("cost", 0) * 500

        ranked = sorted(cards, key=val, reverse=not is_discard)
        if not is_discard and is_power:
            front = [c for c in cards if c.get("zone") == "stage"
                     and c.get("state") == "stand"]
            if front:
                ranked = [c for c in cards if c in front] + \
                         [c for c in cards if c not in front]
        n = max(nmin, min(nmax, len(ranked)))
        return {"nids": [c["nid"] for c in ranked[:n]]}

    def _ask_yes_no(self, p):
        # 默认愿意支付/发动，保证对局推进
        return {"yes": True}

    def _choose_option(self, p):
        return {"idx": 0}

    def _choose_trait(self, p):
        traits = p.get("traits", []) or []
        return {"trait": traits[0] if traits else ""}

    def _reorder_cards(self, p):
        return {"nids": p.get("cards", []) or []}

    def _choose_open_position(self, p):
        cands = p.get("cands", []) or []
        return {"pos": cands[0] if cands else -1}

    def _choose_number(self, p):
        return {"n": int(p.get("max", 0))}

    def _show_flipped(self, p):
        return {}

    # ---- 阶段决策（M3：服务器把阶段决策也发给客户端） ----
    def _mulligan(self, p):
        # 简化：全保留
        return {"swap": []}

    def _clock(self, p):
        # 放一张到时钟：选等级最高的手牌（简化：最后一张）
        hand = p.get("hand", []) or []
        idx = max(range(len(hand)), key=lambda i: hand[i].get("lv", 0),
                  default=0) if hand else 0
        return {"yes": True, "idx": idx}

    def _climax(self, p):
        hand = p.get("hand", []) or []
        return {"idx": 0 if hand else -1}

    def _attack(self, p):
        ats = p.get("attackers", []) or []
        if not ats:
            return {"pos": -1, "type": "direct"}
        a = ats[0]
        return {"pos": a["pos"], "type": a["types"][0]}

    def _encore(self, p):
        return {"yes": False}

    def _counter(self, p):
        return {"yes": False}

    def _main_ops(self, snap: dict, my_side: int, tried: set = None):
        """基于最新己方视角快照，计算下一步主阶段操作；无可做操作返回 None。

        tried：已尝试但失败（出牌未生效）的卡 cid 集合，跳过避免死循环。
        """
        tried = tried or set()
        if not snap:
            return None
        pl = snap.get("players", [])[my_side] if len(snap.get("players", [])) > my_side else {}
        if not pl:
            return None
        my_level = len(pl.get("level", []))
        hand = pl.get("hand", []) or []
        stage = pl.get("stage", []) or []
        occ = {c["pos"] for c in stage}
        stock = pl.get("stock", 0)
        for i, c in enumerate(hand):
            if c.get("cid") in tried:
                continue
            if c.get("ctype") != "ch":
                continue
            if c.get("lv", 0) > my_level:
                continue
            if c.get("cost", 0) > stock:
                continue
            for pos in (3, 4, 0, 1, 2):
                if pos not in occ:
                    return {"kind": "play", "hand_idx": i, "pos": pos,
                            "cid": c.get("cid")}
        return None


def _fmt_snap(p: dict):
    lines = [f"——— 回合 {p.get('turn')} · 阶段 {p.get('phase')} · 行动方 P{p.get('turn_player')} ———"]
    for i, pl in enumerate(p.get("players", [])):
        stage = pl.get("stage", [])
        cells = {c["pos"]: c for c in stage}
        s = []
        for pos in range(5):
            c = cells.get(pos)
            s.append("·" if c is None else f"{pos}:{'横' if c.get('state')=='rest' else '站'}{c['name']}")
        lines.append(
            f"  P{i} {pl['name']}: 手牌{pl['hand_count']} 山札{pl['deck']} 库存{pl['stock']} "
            f"等级{len(pl['level'])} 时钟{len(pl['clock'])} 控室{len(pl['wr'])} "
            f"回忆{len(pl['memory'])} CX{len(pl['cx'])}")
        lines.append(f"    舞台: {' '.join(s)}")
    return "\n".join(lines)


async def play(host: str, port: int, name: str, room: str, join: bool,
               verbose: bool, deck: str = ""):
    if str(host).startswith(("ws://", "wss://")):
        # cloudflared 等隧道：host 参数直接给完整 URI（wss://xxx.trycloudflare.com）
        uri = host
    else:
        uri = f"ws://{host}:{port}"
    print(f"[{name}] 连接 {uri}…", flush=True)
    async with websockets.connect(uri) as ws:
        await ws.send(P.encode(P.msg_hello(name)))
        if join:
            await ws.send(P.encode(P.msg_join_pvp(room, name, deck)))
        else:
            await ws.send(P.encode(P.msg_create_pvp(name, deck)))
        decider = RemoteDecider()
        my_side = None
        last_snap = None
        while True:
            raw = await ws.recv()
            m = P.decode(raw)
            t = m.get("t")
            if t == "created":
                print(f"[{name}] 创建房间 {m['room']}（座位 {m['seat']}），等待对手加入…", flush=True)
            elif t == "joined":
                print(f"[{name}] 加入房间 {m['room']}（座位 {m['seat']}）", flush=True)
            elif t == "start":
                my_side = m.get("side")
                print(f"[{name}] 对局开始！我方为 P{m['side']}", flush=True)
            elif t == "req":
                kind = m.get("kind")
                if kind == "main":
                    # 主阶段 op 流：发 op 后等 snap（服务器每步广播），再算下一步
                    tried = set()
                    prev_hand = None
                    while True:
                        op = decider._main_ops(last_snap, my_side, tried)
                        if op is None:
                            await ws.send(P.encode(P.msg_op(m.get("room", ""),
                                                            {"kind": "end"})))
                            break
                        await ws.send(P.encode(P.msg_op(m.get("room", ""), op)))
                        # 等下一个 snap（服务器执行 op 后广播）；期间的效果请求照常响应
                        while True:
                            raw2 = await ws.recv()
                            m2 = P.decode(raw2)
                            t2 = m2.get("t")
                            if t2 == "snap":
                                last_snap = m2["p"]
                                pl2 = last_snap.get("players", [])[my_side] \
                                    if my_side is not None and len(last_snap.get("players", [])) > my_side else {}
                                new_hand = {c["cid"] for c in pl2.get("hand", []) or []}
                                if new_hand == prev_hand:
                                    # 出牌未生效（失败）：记录该卡不再尝试
                                    tried.add(op.get("cid", ""))
                                else:
                                    tried.clear()
                                prev_hand = new_hand
                                break
                            elif t2 == "req":
                                resp = decider.decide(m2.get("kind"), m2.get("p") or {})
                                await ws.send(P.encode(P.msg_resp(m2["seq"], resp)))
                            elif t2 == "log":
                                if verbose:
                                    print(f"  {m2['msg']}", flush=True)
                            elif t2 == "over":
                                w = m2.get("winner")
                                print(f"\n[{name}] 对局结束：{'平局' if w is None else w + ' 获胜'}", flush=True)
                                return
                else:
                    resp = decider.decide(kind, m.get("p") or {})
                    await ws.send(P.encode(P.msg_resp(m["seq"], resp)))
            elif t == "log":
                msg = m.get("msg", "")
                if msg.startswith("[错误]"):
                    # 加入失败（房间未建/已满）：提示；若是"房间不存在"则自动重试
                    print(f"[{name}] {msg}", flush=True)
                    if "不存在" in msg and join and room:
                        await asyncio.sleep(2)
                        await ws.send(P.encode(P.msg_join_pvp(room, name)))
                elif verbose:
                    print(f"  {msg}", flush=True)
            elif t == "snap":
                last_snap = m["p"]
                if verbose:
                    print(_fmt_snap(m["p"]), flush=True)
            elif t == "over":
                w = m.get("winner")
                print(f"\n[{name}] 对局结束：{'平局' if w is None else w + ' 获胜'}", flush=True)
                if not verbose:
                    print("—— 日志尾部 ——", flush=True)
                    for line in (m.get("log_tail") or [])[-12:]:
                        print("  " + line, flush=True)
                return


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1",
                    help="服务器地址；cloudflared 隧道联机可直接填完整 wss://xxx.trycloudflare.com（此时 --port 忽略）")
    ap.add_argument("--port", type=int, default=57321)
    ap.add_argument("--name", default="AI-玩家")
    ap.add_argument("--join", default=None, help="加入的房间名（缺省=创建房间）")
    ap.add_argument("--deck", default="", help="使用的卡组名（缺省=服务器默认）")
    ap.add_argument("--verbose", action="store_true", help="打印完整日志与快照")
    a = ap.parse_args()
    try:
        asyncio.run(play(a.host, a.port, a.name, a.join, a.join is not None,
                         a.verbose, a.deck))
    except (KeyboardInterrupt, ConnectionError) as e:
        print(f"\n[{a.name}] 断开：{e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
