# -*- coding: utf-8 -*-
"""ProxyController：服务器端玩家代理控制器。

阶段级决策（主要阶段出牌/攻击宣言/调度/再演/时钟选择）继承 AIController 在服务器
本地执行；效果级回调（选卡/是非/选项/特征/重排/空位/数字）转发给远端客户端，
由客户端（人类或远程 AI）决策后返回。
"""
import threading
from typing import List, Optional

from ws.ai import AIController
from ws.abilities import (play_event_ability, use_act_ability, trigger_auto,
                          refresh_continuous)
from ws import wsproto as P


class ProxyController(AIController):
    """is_human=True：触发引擎中 human-only 的效果询问路径（重排/空位/数字/确认）。"""

    def __init__(self, game, player, room, seat):
        super().__init__(game, player)
        self.room = room
        self.seat = seat
        self.is_human = True
        self._nid_map: dict = {}
        self._nid_rev: dict = {}
        self._clock_choice: Optional[int] = None

    # ---------------- 卡标识映射 ----------------
    def nid(self, ci) -> int:
        k = id(ci)
        n = self._nid_map.get(k)
        if n is None:
            n = len(self._nid_map) + 1
            self._nid_map[k] = n
            self._nid_rev[n] = ci
        return n

    def card_info(self, ci) -> dict:
        c = ci.card
        return {
            "nid": self.nid(ci),
            "cid": c.card_id,
            "zone": getattr(ci, "zone", ""),
            "state": getattr(ci, "state", ""),
            "lv": getattr(c, "level", 0),
            "pw": getattr(c, "power", 0),
            "cost": getattr(c, "cost", 0),
            "sl": getattr(c, "soul", 0),
            "color": getattr(c, "color", ""),
            "ctype": ("cx" if c.is_climax else "ev" if c.is_event else "ch"),
            "traits": list(getattr(c, "traits", []) or []),
            "name": c.name,
        }

    def resolve(self, nid: int):
        return self._nid_rev.get(nid)

    # ---------------- 网络请求 ----------------
    def _req(self, kind: str, payload: dict, timeout: Optional[float] = None):
        # 先广播双方最新投影：决策/效果弹窗前让客户端看到棋盘实时变化
        try:
            self.room.broadcast_snaps()
        except Exception:
            pass
        # 无超时：等待客户端操作（断线时由 PvpRoom.detach 唤醒返回）
        return self.room.request(self.seat, kind, payload, timeout)

    # ---------------- 效果回调（转发给客户端） ----------------
    def ask_yes_no(self, ctx, prompt: str) -> bool:
        r = self._req("ask_yes_no", {"prompt": str(prompt)})
        return bool(r.get("yes", False))

    def choose_cards(self, ctx, cards, nmin: int, nmax: int, prompt: str) -> List:
        p = {"nmin": nmin, "nmax": nmax, "prompt": str(prompt),
             "cards": [self.card_info(ci) for ci in cards]}
        r = self._req("choose_cards", p)
        nids = r.get("nids", []) or []
        by_id = {self.nid(ci): ci for ci in cards}
        out = [by_id[n] for n in nids if n in by_id]
        # 补齐数量（客户端少选时按 nmin 兜底）
        if len(out) < nmin:
            for ci in cards:
                if ci not in out:
                    out.append(ci)
                if len(out) >= nmin:
                    break
        return out[:nmax] if nmax > 0 else out

    def choose_option(self, ctx, text: str, options: List[str],
                      allow_cancel: bool = True) -> int:
        r = self._req("choose_option", {"text": str(text), "options": list(options)})
        idx = int(r.get("idx", 0))
        return idx if 0 <= idx < len(options) else 0

    def choose_trait(self, ctx, traits) -> Optional[str]:
        r = self._req("choose_trait", {"traits": list(traits)})
        tr = r.get("trait")
        return tr if tr in traits else (traits[0] if traits else None)

    def reorder_cards(self, cards) -> Optional[List]:
        p = {"cards": [self.card_info(ci) for ci in cards]}
        r = self._req("reorder_cards", p)
        nids = r.get("nids", []) or []
        by_id = {self.nid(ci): ci for ci in cards}
        out = [by_id[n] for n in nids if n in by_id]
        for ci in cards:
            if ci not in out:
                out.append(ci)
        return out if len(out) == len(cards) else None

    def choose_open_position(self, ctx, owner, cands, ci) -> int:
        r = self._req("choose_open_position",
                      {"cands": [int(x) for x in cands],
                       "cid": getattr(ci.card, "card_id", "")})
        pos = int(r.get("pos", -1))
        return pos if pos in cands else (cands[0] if cands else -1)

    def choose_number(self, maximum: int) -> int:
        r = self._req("choose_number", {"max": int(maximum)})
        v = int(r.get("n", maximum))
        return v if 0 <= v <= maximum else maximum

    def show_flipped(self, title: str, cards):
        """转发给客户端显示（不阻塞）。"""
        try:
            self.room.send_to(self.seat, P.msg_req(-1, "show_flipped",
                                                   {"title": str(title),
                                                    "cards": [self.card_info(ci) for ci in cards]}))
        except Exception:
            pass

    def confirm_flipped(self, title: str, cards):
        """触发检查翻牌确认：阻塞等待客户端确认后继续攻击流程
        （翻出的卡无触发图标交互时，攻击方需确认翻牌再进入反击步骤）。"""
        payload = {"title": str(title),
                   "cards": [{"cid": c.card_id, "name": c.name} for c in cards]}
        try:
            self._req("confirm_flipped", payload)
        except Exception:
            pass

    def show_damage(self, info: dict):
        """伤害序列确认：服务器阻塞等待本座位客户端确认翻牌。
        双方 controller 都会被调用，因此双方都需确认（符合实卡流程）。"""
        cards = info.get("cards") or []
        payload = {
            "n": info.get("n", 0),
            "source_name": info.get("source_name", "？"),
            "source_kind": info.get("source_kind", "攻击"),
            "canceled": bool(info.get("canceled")),
            "level_up": bool(info.get("level_up")),
            "victim_name": info.get("victim_name", ""),
            "seq": info.get("seq", 0),
            "cards": [{"cid": c.card_id, "name": c.name,
                       "lv": getattr(c, "level", 0),
                       "pw": getattr(c, "power", 0),
                       "color": getattr(c, "color", "")}
                      for c in cards if getattr(c, "card_id", None)],
        }
        try:
            self._req("damage", payload)
        except Exception:
            pass

    def broadcast_event_queue(self, game, events: list, done: int, total: int):
        """事件处理队列快照广播（非阻塞展示）：向双方发送当前队列，
        含双方效果详情；客户端把等待处理的项标记为「等待中」。
        回合玩家仍通过 choose_option 逐个选择自己的事件。"""
        from ws.battle import _ctrl_for
        evs = []
        for e in events:
            try:
                pl = e[1]
                ci = e[2]
                ctrl = _ctrl_for(game, pl)
                seat = getattr(ctrl, "seat", -1)
                if e[0] == "encore":
                    label = "再演（3费）"
                else:
                    ab = e[3]
                    label = (ab.text or ab.trigger or "")[:40]
                evs.append({"player": pl.name, "card": ci.card.name,
                            "label": label, "side": seat, "state": "pending"})
            except Exception:
                pass
        try:
            self.room.broadcast(P.msg_eq(evs, game.turn_player.name, done, total))
        except Exception:
            pass

    # ---------------- 阶段决策（网络化，人类客户端操作） ----------------
    def decide_mulligan(self, game, player):
        self.game = game
        self.player = player
        r = self._req("mulligan",
                      {"hand": [self.card_info(c) for c in player.hand]})
        idxs = r.get("swap", []) or []
        return [player.hand[i] for i in idxs if 0 <= i < len(player.hand)]

    def decide_clock(self, game, player):
        self.game = game
        self.player = player
        self._clock_choice = None
        r = self._req("clock",
                      {"hand": [self.card_info(c) for c in player.hand]})
        self._clock_choice = int(r.get("idx", 0))
        return bool(r.get("yes", False))

    def choose_clock_card(self, game, player):
        i = self._clock_choice if self._clock_choice is not None else 0
        if 0 <= i < len(player.hand):
            return player.hand[i]
        return None

    def choose_level_up_card(self, bottom7):
        """升级选卡：转发给客户端弹窗选择（升级时从时计区底部 7 张选 1 张进等级区）。"""
        p = self.player
        try:
            r = self._req("levelup", {"cards": [self.card_info(ci) for ci in bottom7],
                                      "n": len(bottom7)})
            idx = int(r.get("idx", 0) or 0)
        except Exception:
            idx = 0
        if 0 <= idx < len(bottom7):
            return bottom7[idx]
        return bottom7[0]

    def choose_discard(self, player, need: int):
        """结束阶段手牌超限弃牌：转发给客户端弹窗选择（本地/AI 兜底弃前几张）。"""
        try:
            r = self._req("discard", {"cards": [self.card_info(ci) for ci in player.hand],
                                      "n": int(need)})
            idxs = [int(x) for x in (r.get("idxs") or []) if isinstance(x, int)]
            return [player.hand[i] for i in idxs if 0 <= i < len(player.hand)]
        except Exception:
            return []

    def ask_number(self, prompt: str, nmin: int = 1, nmax: int = 99) -> int:
        """宣言数字（如 好きな数を宣言し相手にＸダメージ）：转发客户端输入。"""
        try:
            r = self._req("ask_number", {"prompt": str(prompt),
                                         "min": int(nmin), "max": int(nmax)})
            return int(r.get("n", 0) or 0)
        except Exception:
            return 0

    def choose_encore_event(self, ctx, events: list) -> int:
        """处理队列（同时触发的自效果/再演）自选顺序：转发客户端选首项。"""
        cards = []
        for e in events:
            ci = e.get("card")
            cards.append(self.card_info(ci) if ci is not None
                         else {"nid": -1, "cid": "", "name": str(e.get("label", ""))[:40]})
        try:
            r = self._req("choose_encore_event",
                          {"cards": cards,
                           "labels": [str(e.get("label", "")) for e in events],
                           "slots": [str(e.get("slot", "")) for e in events]})
            idx = int(r.get("idx", -1) or -1)
        except Exception:
            idx = -1
        if 0 <= idx <= len(events):
            return idx
        return len(events)

    def choose_exchange(self, deck_cards: list, hand_cards: list):
        """风潮交换：转发客户端分别选卡组侧/手牌侧（deck/hand 各至多 1 张）。"""
        try:
            r = self._req("exchange", {"deck": [self.card_info(c) for c in deck_cards],
                                       "hand": [self.card_info(c) for c in hand_cards]})
        except Exception:
            return None
        dp = [deck_cards[i] for i in (r.get("deck") or [])
              if isinstance(i, int) and 0 <= i < len(deck_cards)]
        hp = [hand_cards[i] for i in (r.get("hand") or [])
              if isinstance(i, int) and 0 <= i < len(hand_cards)]
        if not dp and not hp:
            return None
        return dp, hp

    def choose_order(self, ctx, titles: list, n: int) -> Optional[List[int]]:
        """『次のNつの効果を好きな順番で1回ずつ行う』：转发客户端自选执行顺序。"""
        try:
            r = self._req("choose_order", {"titles": list(titles), "n": int(n)})
            idxs = [int(x) for x in (r.get("order") or []) if isinstance(x, int)]
            if len(idxs) == n and set(idxs) == set(range(n)):
                return idxs
        except Exception:
            pass
        return None

    def reveal_up_to(self, cards: list, n: int, prompt: str = "") -> int:
        """交互式逐张翻开：转发客户端决定实际翻几张。"""
        try:
            r = self._req("reveal_up_to", {"cards": [self.card_info(c) for c in cards],
                                           "n": int(n), "prompt": str(prompt)})
            k = int(r.get("k", n) or n)
            return max(0, min(k, n))
        except Exception:
            return n

    def do_climax_phase(self, game, player):
        self.game = game
        self.player = player
        trigger_auto(game, player, "StartClimaxPhase", controller=self)
        climaxes = [c for c in player.hand if c.card.is_climax]
        if not climaxes or player.stage_count() == 0:
            return
        r = self._req("climax",
                      {"hand": [self.card_info(c) for c in climaxes]})
        idx = int(r.get("idx", -1))
        if 0 <= idx < len(climaxes):
            best = climaxes[idx]
            game.move_to(best, "climaxarea")
            try:
                from ws.abilities import refresh_continuous  # noqa: WPS433
                refresh_continuous(player)
                refresh_continuous(game.other(player))
            except Exception:
                pass
            game.log(f"[高潮] {player.name} 将 {best.card.name} 放入高潮区")
            trigger_auto(game, player, "OnClimaxPlay", source=best,
                         extra={"target": best}, controller=self,
                         include_memory=True)
            # 用户 2026-09-26：开潮后**必须重发快照** —— 联机客户端的棋盘只在收到
            # snap 时重绘（`ws_client.py::_net_render_board`），不广播则界面会一直停在
            # 旧数值上（051「覚悟の抜刀」的 cont:GiveAll 只写 `cont_soul`，
            # 快照 `sl` 取 `ci.soul` ⇒ 广播后才带上 +1 魂/力量）。
            try:
                self.room.broadcast_snaps()
            except Exception:
                pass

    def do_main_phase(self, game, player):
        self.game = game
        self.player = player
        self._encore_used = False   # 每回合重置
        # 主阶段开始：广播双方视角投影（对方也要看到我方主阶段前的最终状态）
        self.room.broadcast_snaps()
        seq = self.room.next_seq()
        self.room.send_to(self.seat, P.msg_req(seq, "main", {}))
        self.room._notify_waiting(self.seat, "main_op")
        self.room.begin_main(self.seat)
        guard = 0
        while not game.game_over() and guard < 200:
            guard += 1
            op = self.room.wait_op(self.seat)
            if op is None:
                break   # 超时/断开：结束主阶段
            kind = op.get("kind")
            if kind == "end":
                break
            elif kind == "play":
                idx, pos = op.get("hand_idx", -1), op.get("pos", -1)
                if 0 <= idx < len(player.hand) and 0 <= pos <= 4:
                    hand_ci = player.hand[idx]
                    if hand_ci.card.is_character:
                        if game.play_character(player, hand_ci, pos):
                            self._after_play(hand_ci)
            elif kind == "event":
                idx = op.get("hand_idx", -1)
                if 0 <= idx < len(player.hand):
                    hand_ci = player.hand[idx]
                    if hand_ci.card.is_event:
                        play_event_ability(game, player, hand_ci, self)
            elif kind == "act":
                pos = op.get("pos", -1)
                ci = player.stage.get(pos)
                if ci is not None:
                    use_act_ability(game, player, ci, self, int(op.get("ab", -1)))
            elif kind == "move":
                frm, to = op.get("frm", -1), op.get("to", -1)
                if 0 <= frm <= 4 and 0 <= to <= 4 and player.stage[frm] is not None:
                    if player.stage[to] is not None:
                        player.stage[frm], player.stage[to] = player.stage[to], player.stage[frm]
                    else:
                        player.stage[to] = player.stage[frm]
                        player.stage[frm] = None
                    game.log(f"[移动] {player.name} 换位：位置 {frm} <-> {to}")
            # 每步操作后刷新常驻效果（连续能力/位置条件力量加成即时生效，
            # 如陨炎苏尔「前列中央+3000」——本地主阶段每轮都刷新，联机必须同步）
            try:
                from ws.abilities import refresh_continuous
                refresh_continuous(player)
                refresh_continuous(game.other(player))
            except Exception:
                pass
            # 每步操作后即时处理事件队列（效果产生的再演/退场事件不推迟到阶段末）
            try:
                from ws.battle import _flush_event_queue
                _flush_event_queue(game)
            except Exception:
                pass
            # 每步操作后广播双方各自视角投影：对方也能实时看到力量/状态变化
            self.room.broadcast_snaps()
        self.room.end_main(self.seat, seq)

    def declare_attack(self, game, player):
        self.game = game
        self.player = player
        opp = game.other(player)
        attackers = []
        for pos in (0, 1, 2):
            ci = player.stage.get(pos)
            if ci is not None and ci.state == "stand":
                facing = game.front_facing(player, pos)
                attackers.append({
                    "pos": pos,
                    "name": ci.card.name,
                    "pw": ci.power,
                    "sl": ci.soul,
                    "facing": facing.card.name if facing else None,
                    # 规则：对位有角色时只能正面攻击/侧击；直击仅在对位无角色时可选
                    "types": (["frontal", "side"] if facing else ["direct"]),
                })
        if not attackers:
            return None
        r = self._req("attack", {"attackers": attackers})
        pos = int(r.get("pos", -1))
        atype = r.get("type", "direct")
        if pos not in (0, 1, 2) or player.stage.get(pos) is None:
            return None
        ci = player.stage[pos]
        if atype not in ("direct", "frontal", "side"):
            atype = "direct"
        return ci, atype

    def decide_encore(self, game, player, ci):
        self.game = game
        self.player = player
        r = self._req("encore", {"name": ci.card.name,
                                 "cid": getattr(ci.card, "card_id", ""),
                                 "pw": ci.power,
                                 "pos": getattr(ci, "retired_from", -1),
                                 "stock": len(player.stock)})
        return bool(r.get("yes", False))

    def notify(self, ctx, title: str, message: str):
        """退場理由などの説明通知（リモート側はログのみ——メッセージ送信は別途）。"""
        try:
            ctx.game.log(f"[通知] {title}: {message}")
        except Exception:
            pass

    def use_counter(self, game, player, attacker, defender):
        self.game = game
        self.player = player
        from .abilities import backup_of
        # 可用助太刀列表（客户端弹窗展示；用户点击行后回传 hand 索引）
        backups = []
        for i, c in enumerate(player.hand):
            b = backup_of(game, player, c)
            if b is not None:
                backups.append({"hand": i, "card": self.card_info(c),
                                "power": b[0],
                                "level": b[1] if len(b) > 1 else 0,
                                "cost": b[2] if len(b) > 2 else 0})
        r = self._req("counter", {
            "attacker": {"name": attacker.card.name, "pw": attacker.power,
                         "sl": attacker.soul,
                         "cid": getattr(attacker.card, "card_id", "")},
            "defender": {"name": defender.card.name if defender else "",
                         "pw": defender.power if defender else 0,
                         "sl": defender.soul if defender else 0,
                         "cid": getattr(defender.card, "card_id", "") if defender else ""},
            "backups": backups,
        })
        if not r.get("yes", False):
            return False
        # 执行助太刀（手牌 backup 打出）：优先用户选择的 hand，否则取最大加成
        backups = [c for c in player.hand if backup_of(game, player, c) is not None]
        if not backups:
            return False
        want = r.get("hand")
        if isinstance(want, int) and 0 <= want < len(player.hand):
            cand = player.hand[want]
            best = cand if backup_of(game, player, cand) is not None else None
            if best is None:
                best = max(backups, key=lambda c: backup_of(game, player, c)[0])
        else:
            best = max(backups, key=lambda c: backup_of(game, player, c)[0])
        bx, blv, bcost = backup_of(game, player, best)
        cost = bcost if bcost else 0
        if game.pay_stock(player, cost):
            player.hand.remove(best)
            best.zone = "waitingroom"
            player.waiting_room.append(best)
            defender.power_bonus += bx
            game.log(f"[反击] {player.name} 使用 backup {best.card.name}，"
                     f"{defender.card.name} +{bx} 力量")
            trigger_auto(game, player, "OnUseThisCardsBackup", source=best,
                         controller=self, extra={"target": defender})
            # OnUseAnyBackup = 任意助太刀使用：source=None 全池收集
            trigger_auto(game, player, "OnUseAnyBackup", source=None,
                         controller=self, extra={"target": defender})
            refresh_continuous(player)
            return True
        return False


class RequestSlot:
    """一次未决的决策请求（房间线程等待客户端响应）。"""

    def __init__(self, seat: int, seq: int, kind: str, payload: dict):
        self.seat = seat
        self.seq = seq
        self.kind = kind
        self.payload = payload
        self.event = threading.Event()
        self.result: dict = {}


# 请求 kind → 等待提示中文（发给另一方显示「等待对手操作」用）
_WAIT_LABELS = {
    "mulligan": "调度重抽手牌",
    "choose_cards": "选择卡牌",
    "ask_yes_no": "确认效果",
    "choose_option": "选择选项",
    "choose_trait": "选择特征",
    "reorder_cards": "重排卡组",
    "reorder": "重排卡组",
    "choose_open_position": "选择放置位置",
    "choose_number": "选择数量",
    "levelup": "升级选卡",
    "discard": "弃牌",
    "climax": "高潮阶段选择",
    "encore": "再演宣言",
    "damage": "处理伤害",
    "counter": "反击宣言",
    "attack": "攻击宣言",
    "main": "主阶段操作",
    "main_op": "主阶段操作",
    "reveal_up_to": "查看并选择卡牌",
}


class PvpRoom:
    """双人权威对局：两个客户端席位，决策经 ProxyController 转发。"""

    def __init__(self, room_id: str, loop):
        self.room_id = room_id
        self.loop = loop
        self.seat_queues = {}                # seat -> asyncio.Queue
        self.seat_names = {}
        self.seat_decks = {}                 # seat -> 玩家指定的卡组名（建房/加入时上报）
        self.seat_deck_ids = {}              # seat -> 客户端传来的卡组卡号列表（临时卡组）
        self.pending = {}                    # seq -> RequestSlot
        self._op_slots = {}                  # seat -> {event, queue}
        self._seq = 0
        self.done = False
        self.winner = None
        self.reopen_yes = set()              # 已同意重开的座位
        self.logs = []
        self.game = None
        self.controllers = {}

    # ---------------- 客户端席位 ----------------
    def attach(self, seat: int, q, name: str, deck: Optional[str] = None,
               deck_ids: Optional[list] = None):
        self.seat_queues[seat] = q
        self.seat_names[seat] = name
        if deck:
            self.seat_decks[seat] = deck
        if deck_ids:
            self.seat_deck_ids[seat] = list(deck_ids)
        self.send_to(seat, P.msg_joined(self.room_id, seat, name))
        if len(self.seat_queues) == 2:
            self._start_game()

    def detach(self, seat: int):
        self.seat_queues.pop(seat, None)
        # 断线：唤醒该座位所有未决请求与主阶段 op（避免房间线程永久阻塞）
        for slot in list(self.pending.values()):
            if slot.seat == seat:
                slot.event.set()
        oslot = self._op_slots.get(seat)
        if oslot is not None:
            try:
                oslot["event"].set()
            except Exception:
                pass
        # 通知另一方：对手已离开（退出游戏/返回主界面/断线）——对方据此返回主界面
        other = 1 - seat
        if other in self.seat_queues:
            try:
                self.send_to(other, P.msg_opp_left())
            except Exception:
                pass
        # 双方都离开：对局线程退出
        if not self.seat_queues:
            self.done = True

    def send_to(self, seat: int, msg: dict):
        q = self.seat_queues.get(seat)
        if q is not None:
            try:
                # 房间线程（同步）跨线程入队：必须经事件循环线程安全投递
                self.loop.call_soon_threadsafe(q.put_nowait, msg)
            except Exception:
                pass

    def broadcast(self, msg: dict):
        for seat in list(self.seat_queues):
            self.send_to(seat, msg)

    def broadcast_snaps(self):
        """向双方广播各自视角的最新投影（决策/效果弹窗前调用，
        让客户端实时看到棋盘变化）。"""
        g = self.game
        if g is None:
            return
        for seat in list(self.seat_queues):
            try:
                self.send_to(seat, P.msg_snap(P.projection_for(g, viewer=seat)))
            except Exception:
                pass

    # ---------------- 决策请求 ----------------
    def _notify_waiting(self, seat: int, kind: str):
        """对方正在处理（seat 被请求决策）：通知另一座位显示「等待中」提示，
        让等待方知道对局仍在推进（不是卡死）。"""
        other = 1 - seat
        if other in self.seat_queues:
            try:
                self.send_to(other, P.msg_waiting(_WAIT_LABELS.get(kind, "操作处理中")))
            except Exception:
                pass

    def request(self, seat: int, kind: str, payload: dict,
                timeout: Optional[float] = None) -> dict:
        self._seq += 1
        slot = RequestSlot(seat, self._seq, kind, payload)
        self.pending[slot.seq] = slot
        self.send_to(seat, P.msg_req(slot.seq, kind, payload))
        self._notify_waiting(seat, kind)
        self._log(f"[请求] 座位{seat} {kind} seq{slot.seq}")
        # 客户端无响应兜底：每 60 秒向超时方发送一次提醒并继续等待——
        # **不再静默按未选择处理**（避免玩家只是走开/切窗就被自动跳过）。
        # 断线时由 detach 唤醒（slot.event 被 set）返回空结果，不会死锁。
        while True:
            slot.event.wait(timeout if timeout is not None else 60.0)
            if slot.event.is_set():
                break
            self._log(f"[超时] 座位{seat} 等待 {kind} seq{slot.seq} 超时"
                      "（客户端未响应），已发送提醒")
            try:
                self.send_to(seat, P.msg_timeout_notice(kind))
            except Exception:
                pass
        self.pending.pop(slot.seq, None)
        return slot.result

    def deliver_resp(self, seq: int, payload: dict):
        slot = self.pending.get(seq)
        if slot is not None:
            slot.result = payload or {}
            slot.event.set()

    # ---------------- 主阶段 op 流 ----------------
    def next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def begin_main(self, seat: int):
        self._op_slots[seat] = {"event": threading.Event(), "queue": []}

    def wait_op(self, seat: int, timeout: Optional[float] = None) -> Optional[dict]:
        slot = self._op_slots.get(seat)
        if slot is None:
            return None
        if slot["queue"]:
            return slot["queue"].pop(0)
        # 主阶段无操作兜底：每 60 秒向超时方发送提醒并**继续等待**——
        # 不再因超时结束主阶段/进入下一阶段（玩家只是走开/切窗也会被
        # 保持等待，回来后继续操作）。断线由 detach 唤醒返回 None。
        while True:
            slot["event"].clear()
            slot["event"].wait(timeout if timeout is not None else 60.0)
            if slot["event"].is_set() and slot["queue"]:
                return slot["queue"].pop(0)
            if not slot["event"].is_set():
                self._log(f"[超时] 座位{seat} 主阶段等待操作超时"
                          "（客户端未操作），已发送提醒")
                try:
                    self.send_to(seat, P.msg_timeout_notice("main_op"))
                except Exception:
                    pass
            if seat not in self.seat_queues:
                return None     # 已断开：结束主阶段由对局清理流程处理

    def deliver_op(self, seat: int, action: dict):
        slot = self._op_slots.setdefault(seat, {"event": threading.Event(), "queue": []})
        slot["queue"].append(action)
        slot["event"].set()

    def reopen(self, seat: int):
        """重开协商：双方都点击「重开」后，服务器重新开局（同卡组）。"""
        self.reopen_yes.add(seat)
        if len(self.reopen_yes) >= 2 and len(self.seat_queues) >= 2:
            self.reopen_yes = set()
            self.done = False
            self.winner = None
            self._log("[重开] 双方确认，重新开始对局")
            try:
                self._start_game()
            except Exception:
                pass
        else:
            other = 1 - seat
            if other in self.seat_queues:
                try:
                    self.send_to(other, P.msg_log(
                        "[重开] 对方请求重新开始对局，请点击「重开」确认"))
                except Exception:
                    pass

    def end_main(self, seat: int, seq: int):
        # 主阶段结束：向客户端回执（客户端据此退出主阶段面板）
        self.send_to(seat, P.msg_resp(seq, {}))

    # ---------------- 对局 ----------------
    def _start_game(self):
        import ws_client as C
        from ws.game import Game, PlayerState
        from ws.battle import play_turn
        if not C._cards:
            C.load_data()
        decks = list(C._decks.keys())

        def _seat_cards(seat: int):
            # 客户端传来的临时卡组（卡号列表）优先；否则按卡组名从服务器卡库取
            ids = self.seat_deck_ids.get(seat)
            if ids:
                return [C._cards[i] for i in ids if i in C._cards]
            d = self.seat_decks.get(seat)
            if d not in C._decks:
                d = decks[0] if decks else None
            if not d:
                return []
            return [C._cards[i] for i in C._decks[d] if i in C._cards]

        cards1 = _seat_cards(0)
        cards2 = _seat_cards(1)
        g = Game(PlayerState(self.seat_names.get(0, "玩家1"), cards1),
                 PlayerState(self.seat_names.get(1, "玩家2"), cards2),
                 first_player=0, log=self._log)
        self.game = g
        c0 = ProxyController(g, g.players[0], self, 0)
        c1 = ProxyController(g, g.players[1], self, 1)
        self.controllers = {0: c0, 1: c1}
        g.controller_p1 = c0
        g.controller_p2 = c1
        g.shuffle(g.players[0])
        g.shuffle(g.players[1])
        for pl in g.players:
            g.draw(pl, 5)
        self._log(f"先手：{g.turn_player.name}")
        for seat in (0, 1):
            self.send_to(seat, P.msg_start(self.room_id, seat, seat))
        import threading as _t
        t = _t.Thread(target=self._run, daemon=True)
        t.start()

    def _log(self, msg):
        self.logs.append(str(msg))
        if len(self.logs) > 2400:
            self.logs = self.logs[-2400:]
        self.broadcast(P.msg_log(str(msg)))

    def _run(self):
        from ws.battle import play_turn
        g = self.game
        # 攻击宣言/攻击结束时广播双方快照：客户端实时看到角色横置与战场变化
        g.ui_attack_cb = lambda a, d, t: self.broadcast_snaps()
        # 开局置换（调度）：双方各询问一次是否换手牌
        for pl in g.players:
            ctrl = self.controllers[0] if pl is g.players[0] else self.controllers[1]
            try:
                to_swap = ctrl.decide_mulligan(g, pl)
            except Exception:
                to_swap = []
            for ci in to_swap:
                g.move_to(ci, "waitingroom")
            if to_swap:
                g.draw(pl, len(to_swap))
                self._log(f"[置换] {pl.name} 换掉 {len(to_swap)} 张手牌")
        guard = 0
        while not g.game_over() and guard < 300 and not self.done:
            guard += 1
            ctrl = self.controllers[0] if g.turn_player is g.players[0] else self.controllers[1]
            g._current_controller = ctrl
            try:
                play_turn(g, ctrl)
            except Exception as e:
                import traceback
                self._log(f"[异常] {type(e).__name__}: {e}")
                traceback.print_exc()
                break
            # 每回合向双方广播各自的视角投影
            self.send_to(0, P.msg_snap(P.projection_for(g, viewer=0)))
            self.send_to(1, P.msg_snap(P.projection_for(g, viewer=1)))
        w = g.final_result()
        self.winner = w.name if w else None
        if self.winner is None:
            self._log("=== 平局 ===")
        else:
            self._log(f"=== {self.winner} 获胜！===")
        self.done = True
        over = P.msg_over(self.winner, list(self.logs[-80:]))
        self.broadcast(over)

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
                    "seat": 0 if pl is g.players[0] else 1,
                })
        return {
            "room": self.room_id,
            "mode": "PVP",
            "done": self.done,
            "winner": self.winner,
            "turn": getattr(g, "turn_count", 0) if g else 0,
            "phase": getattr(g, "phase", "") if g else "",
            "turn_player": g.turn_player.name if g and g.turn_player else "",
            "players": players,
        }
