# -*- coding: utf-8 -*-
"""M1 联机协议：消息构造/解析 + 投影生成。

消息均为 JSON dict，顶层字段 't'（类型）。客户端→服务器：
  hello   {v, name}
  watch   {room}            加入观战（服务器托管 AI 对局）
  ping
服务器→客户端：
  welcome {v, name, room, you}     you=None 表示观战
  start   {room}
  log     {msg}
  snap    {projection}            每步全量投影
  over    {winner, log_tail}
  pong
"""
import json
from typing import Optional, List, Dict, Any

PROTO_VERSION = 1


# ---------------------------------------------------------------- 消息构造
def msg_hello(name: str) -> dict:
    return {"t": "hello", "v": PROTO_VERSION, "name": name}


def msg_watch(room: str) -> dict:
    return {"t": "watch", "room": room}


def msg_ping() -> dict:
    return {"t": "ping"}


def msg_create_pvp(name: str, deck: Optional[str] = None,
                   ban_check: bool = False,
                   deck_ids: Optional[list] = None) -> dict:
    return {"t": "createpvp", "name": name, "deck": deck or "",
            "ban_check": bool(ban_check), "deck_ids": list(deck_ids or [])}


def msg_join_pvp(room: str, name: str, deck: Optional[str] = None,
                 deck_ids: Optional[list] = None) -> dict:
    return {"t": "joinpvp", "room": room, "name": name, "deck": deck or "",
            "deck_ids": list(deck_ids or [])}


def msg_join_fail(reason: str) -> dict:
    """加入房间被拒绝（卡组禁限违规 / 卡组数据与本地不一致）。"""
    return {"t": "join_fail", "reason": reason}


def msg_req(seq: int, kind: str, payload: dict) -> dict:
    return {"t": "req", "seq": seq, "kind": kind, "p": payload}


def msg_resp(seq: int, payload: dict) -> dict:
    return {"t": "resp", "seq": seq, "p": payload}


def msg_op(room: str, action: dict) -> dict:
    """客户端主阶段操作指令（op 流，无 seq）。"""
    return {"t": "op", "room": room, "a": action}


def msg_welcome(name: str, room: str, you: Optional[int]) -> dict:
    return {"t": "welcome", "v": PROTO_VERSION, "name": name, "room": room,
            "you": you}


def msg_created(room: str, seat: int, name: str) -> dict:
    return {"t": "created", "room": room, "seat": seat, "name": name}


def msg_joined(room: str, seat: int, name: str) -> dict:
    return {"t": "joined", "room": room, "seat": seat, "name": name}


def msg_start(room: str, seat: Optional[int] = None,
              side: Optional[int] = None) -> dict:
    return {"t": "start", "room": room, "seat": seat, "side": side}


def msg_log(text: str) -> dict:
    return {"t": "log", "msg": text}


def msg_eq(events: list, turn_name: str, done: int, total: int) -> dict:
    """事件处理队列快照（联机）：双方效果详情 + 处理进度。
    events: [{player, card, label, side, state}]；state 目前为 pending。"""
    return {"t": "eq", "events": events, "turn": turn_name,
            "done": done, "total": total}


def msg_opp_left(msg: str = "对手已离开游戏") -> dict:
    """对手离开对局（断线/退出/返回主界面）通知。"""
    return {"t": "opp_left", "msg": msg}


def msg_timeout_notice(kind: str = "") -> dict:
    """服务器等待该客户端操作超时提醒（不结束流程，仅提示继续操作）。"""
    return {"t": "timeout_notice", "kind": kind or ""}


def msg_waiting(txt: str = "") -> dict:
    """对方正在处理决策：广播给等待方（显示「等待中」提示）。"""
    return {"t": "waiting", "txt": txt or ""}


def msg_snap(projection: dict) -> dict:
    return {"t": "snap", "p": projection}


def msg_over(winner: Optional[str], log_tail: List[str]) -> dict:
    return {"t": "over", "winner": winner, "log_tail": log_tail}


def msg_pong() -> dict:
    return {"t": "pong"}


def encode(m: dict) -> str:
    return json.dumps(m, ensure_ascii=False)


def decode(s: str) -> dict:
    return json.loads(s)


# ---------------------------------------------------------------- 投影
def _zone_cards(cards) -> List[dict]:
    out = []
    for ci in cards:
        c = ci.card
        out.append({
            "cid": c.card_id,
            "name": c.name,
            "lv": getattr(c, "level", 0),
            "pw": getattr(c, "power", 0),
            "cost": getattr(c, "cost", 0),
            "color": getattr(c, "color", ""),
            "ctype": ("cx" if c.is_climax else "ev" if c.is_event else "ch"),
        })
    return out


def _step_to_dict(st) -> dict:
    """Step 对象 -> dict（extra_abilities 序列化，客户端重建显示赋予效果）。"""
    return {"op": getattr(st, "op", ""),
            "args": list(getattr(st, "args", []) or []),
            "children": [_step_to_dict(c) for c in (getattr(st, "children", []) or [])]}


def _stage_view(stage) -> List[dict]:
    out = []
    for pos in range(5):
        ci = stage.get(pos)
        if ci is None:
            continue
        c = ci.card
        out.append({
            "pos": pos,
            "cid": c.card_id,
            "name": c.name,
            "state": getattr(ci, "state", "stand"),
            "lv": getattr(c, "level", 0),
            "pw": getattr(c, "power", 0) + getattr(ci, "power_bonus", 0)
                 + getattr(ci, "cont_power", 0),
            "sl": getattr(c, "soul", 0) + getattr(ci, "soul_bonus", 0)
                 + getattr(ci, "cont_soul", 0),
            "ctype": ("cx" if c.is_climax else "ev" if c.is_event else "ch"),
            # 实时状态：攻击/已攻击/面朝下（棋盘渲染与详情展示用）
            "atk": int(bool(getattr(ci, "attacking", False))),
            "attacked": int(bool(getattr(ci, "attacked", False))),
            "facedown": int(bool(getattr(ci, "facedown", False))),
            # 指示物（如 Future Demon 等）：cid+name 列表
            "markers": [{"cid": m.card_id, "name": m.name}
                        for m in (getattr(ci, "markers", []) or [])],
            # 被赋予效果（extra abilities）：序列化供详情弹窗展示
            "extras": [_step_to_dict(st) for st in (getattr(ci, "extra_abilities", []) or [])],
        })
    return out


def _player_projection(game, pl, reveal_hand: bool) -> dict:
    """单个玩家的视角投影。reveal_hand=True 时手牌给出全量（己方），否则仅数量。"""
    return {
        "name": pl.name,
        "hand": _zone_cards(pl.hand) if reveal_hand else [],
        "hand_count": len(pl.hand),
        "deck": len(pl.deck),
        "stock": len(pl.stock),
        "stage": _stage_view(pl.stage),
        "level": _zone_cards(pl.level),
        "clock": _zone_cards(pl.clock),
        "wr": _zone_cards(pl.waiting_room),
        "memory": _zone_cards(pl.memory),
        "cx": _zone_cards(pl.climax_area),
    }


def projection_for(game, viewer: Optional[int] = None) -> dict:
    """按观察者视角生成全量投影。

    viewer=None → 观战（双方手牌只给数量）
    viewer=0/1 → 己方手牌全量，对手仅数量
    """
    g = game
    p0, p1 = g.players[0], g.players[1]
    return {
        "turn": getattr(g, "turn_count", 1),
        "turn_player": 0 if g.turn_player is p0 else 1,
        "phase": getattr(g, "phase", "?"),
        "players": [
            _player_projection(g, p0, viewer == 0),
            _player_projection(g, p1, viewer == 1),
        ],
    }
