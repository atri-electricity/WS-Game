# -*- coding: utf-8 -*-
"""投影 -> 本地渲染镜像：把联机投影（dict）重建为 PlayerState/Game/CardInstance，
供 TkApp 的卡图棋盘渲染（render()）使用。

镜像只用于显示（不参与判定）；手牌为已方全量、对手仅数量（渲染不显示对手手牌）。
"""
from typing import Dict, List, Optional

from ws.card import Card
from ws.game import Game, PlayerState, CardInstance, _MarkerList


def mirror_card(cd: dict, owner: PlayerState, cards_db: Dict) -> Optional[CardInstance]:
    """投影卡 dict -> CardInstance（卡对象取自本地卡库）。
    本地缺该卡数据时返回**占位卡**（仅显示卡号/名称，无能力）——联机效果由
    服务器权威结算，客户端只负责显示与选择；若返回 None 会导致选卡弹窗
    崩溃、响应永不回发（服务器永久等待）。"""
    cid = cd.get("cid", "")
    card = cards_db.get(cid)
    if card is None:
        card = Card()
        card.card_id = cid
        card.name = cd.get("name") or cid or "未知卡"
        card.card_type = ("climax" if cd.get("ctype") == "cx"
                          else "event" if cd.get("ctype") == "ev" else "character")
        card.level = int(cd.get("lv", 0) or 0)
        card.cost = int(cd.get("cost", 0) or 0)
        card.power = int(cd.get("pw", 0) or 0)
        card.soul = int(cd.get("sl", 1) or 1)
        card.color = cd.get("color", "") or ""
        card.traits = list(cd.get("traits", []) or [])
        card.text = "[本地无此卡数据，效果以服务器为准]"
    ci = CardInstance(card, owner)
    ci.zone = cd.get("zone", "hand")
    ci.state = cd.get("state", "stand")
    # 投影 pw/sl 是即时值（含加成）：换算为 bonus，使渲染显示一致
    base_pw = getattr(card, "power", 0) or 0
    pw = cd.get("pw")
    if pw is not None:
        ci.power_bonus = int(pw) - base_pw
    base_sl = getattr(card, "soul", 0) or 0
    sl = cd.get("sl")
    if sl is not None:
        ci.soul_bonus = int(sl) - base_sl
    # 实时状态：攻击/已攻击/面朝下
    ci.attacking = bool(cd.get("atk", 0))
    ci.attacked = bool(cd.get("attacked", 0))
    ci.facedown = bool(cd.get("facedown", 0))
    # 指示物（详情弹窗展示）
    from ws.card import Step
    ci.markers = _MarkerList(ci)
    for m in (cd.get("markers", []) or []):
        mcard = cards_db.get(m.get("cid", ""))
        if mcard is not None:
            mci = CardInstance(mcard, owner)
            ci.markers.append(mci)
    # 被赋予效果（extra abilities）：重建 Step 树供详情弹窗展示
    def _rebuild(node: dict) -> Step:
        return Step(node.get("op", ""), list(node.get("args", []) or []),
                    [_rebuild(c) for c in (node.get("children", []) or [])])
    ci.extra_abilities = [_rebuild(n) for n in (cd.get("extras", []) or [])]
    return ci


def _mirror_list(items: List[dict], owner: PlayerState, cards_db: Dict) -> List[CardInstance]:
    out = []
    for cd in items:
        ci = mirror_card(cd, owner, cards_db)
        if ci is not None:
            out.append(ci)
    return out


def mirror_player(pp: dict, owner: PlayerState, cards_db: Dict) -> PlayerState:
    """投影单玩家 -> 镜像 PlayerState（渲染用）。"""
    pl = PlayerState(pp.get("name", "?"), [])
    pl.hand = _mirror_list(pp.get("hand", []) or [], owner, cards_db)
    pl.deck = [None] * int(pp.get("deck", 0))          # 渲染只用数量（卡背）
    pl.stock = [None] * int(pp.get("stock", 0))        # 渲染只用数量（卡背）
    pl.stage = {p: None for p in range(5)}
    for s in pp.get("stage", []) or []:
        ci = mirror_card(s, owner, cards_db)
        if ci is not None:
            pos = int(s.get("pos", -1))
            if 0 <= pos <= 4:
                ci.zone = "stage"
                pl.stage[pos] = ci
    pl.level = _mirror_list(pp.get("level", []) or [], owner, cards_db)
    pl.clock = _mirror_list(pp.get("clock", []) or [], owner, cards_db)
    pl.waiting_room = _mirror_list(pp.get("wr", []) or [], owner, cards_db)
    pl.memory = _mirror_list(pp.get("memory", []) or [], owner, cards_db)
    pl.climax_area = _mirror_list(pp.get("cx", []) or [], owner, cards_db)
    return pl


def mirror_game(snap: dict, my_side: Optional[int],
                cards_db: Dict) -> "tuple[Game, PlayerState, PlayerState]":
    """投影 -> (镜像 Game, 我方 PlayerState, 对方 PlayerState)。"""
    players = snap.get("players", []) or []
    p0 = mirror_player(players[0] if len(players) > 0 else {}, None, cards_db)
    p1 = mirror_player(players[1] if len(players) > 1 else {}, None, cards_db)
    g = Game(p0, p1, first_player=0, log=lambda m: None)
    g.turn_count = int(snap.get("turn", 1))
    g.phase = snap.get("phase", "?")
    tp = int(snap.get("turn_player", 0))
    g.turn_player = p0 if tp == 0 else p1
    me = p0 if my_side == 0 else p1
    opp = p1 if my_side == 0 else p0
    return g, me, opp
