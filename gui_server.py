# -*- coding: utf-8 -*-
"""Weiss Schwarz Web GUI server: human vs AI with card images.
Run: python gui_server.py  ->  open http://127.0.0.1:8730
"""
from __future__ import annotations
import json
import os
import sys
import threading
import time
import webbrowser
import random
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ws.parser import MacroLibrary, parse_card_data, parse_deck_file
from ws.game import Game, PlayerState, CardInstance, ALL_STAGE, CENTER_STAGE, BACK_STAGE
from ws.battle import play_turn
from ws.ai import AIController
from ws.cardimg import CardImageIndex
from ws import app_path                                                      # [R465]
from ws.abilities import refresh_continuous

# ---------------------------------------------------------------------------
# data paths
# ---------------------------------------------------------------------------
# 数据装载统一走 ws.pool（jp_data + ws_data / data_paths.json）；不内置任何本机路径。
# 旧版 Web 界面为保留功能：完整交互与卡组编辑请使用桌面客户端 ws_client.py。
from ws import pool as _pool

# [R465] 与 `assets/cardback.png` 同一数据根（打包后 = exe 同级目录）——
#   原先按 `__file__` 定位，打包后会去 `_internal/static` 找，图标与 index.html 都会缺。
STATIC_DIR = app_path("static")
PORT = 8730

# ---------------------------------------------------------------------------
# global data (loaded once)
# ---------------------------------------------------------------------------
_POOL = None
_CARDS_LOCK = threading.Lock()


def _get_pool():
    """惰性装载一次无头卡池（与桌面客户端 / 手机端同一实现）。"""
    global _POOL
    with _CARDS_LOCK:
        if _POOL is None:
            _POOL = _pool.load(jp=True, local=True, with_decks=True)
    return _POOL


def load_global_data() -> Dict[str, Any]:
    return _get_pool().cards


def list_decks() -> Dict[str, List[str]]:
    return _get_pool().decks




# ---------------------------------------------------------------------------
# card serialization
# ---------------------------------------------------------------------------
def _zh_text(card_id: str) -> str:
    """[NIK-108/109] 该卡号的中文效果文本（A 路线现成中文 → C 路线引擎语义），无则空串。"""
    try:
        from ws.zh_text import zh_text_for
        # [R364/R464] Web 端保留 `[[x]]` 图标标记，由前端 `_iconify` 渲染成
        #   `static/icons/<x>.png`（Tk 端不动，`zh_text_for` 默认仍换回文字）。
        return (zh_text_for(card_id, icons="tag") or "")[:400]
    except Exception:
        return ""


def _zh_text_src(card_id: str) -> str:
    """[NIK-109] 中文来源：'official'（EN/CN 现成中文）/ 'engine'（引擎语义生成）/ ''。"""
    try:
        from ws.zh_text import zh_text_source
        return zh_text_source(card_id) or ""
    except Exception:
        return ""


def card_info(ci: CardInstance) -> Dict[str, Any]:
    c = ci.card
    info = {
        "id": c.card_id,
        "name": c.name,
        "type": c.card_type,
        "level": c.level,
        "cost": c.cost,
        "power": ci.power,
        "soul": ci.soul,
        "color": c.color,
        "traits": c.traits,
        "triggers": c.triggers,
        "combo": c.combo,
        "text": c.text[:400],
        # [NIK-108] 中文效果文本（复用 EN/CN 池同卡号的现成中文；无则空串）
        "text_zh": _zh_text(c.card_id),
        # [NIK-109] 中文来源标注：'official'＝EN/CN 现成中文；'engine'＝引擎语义生成
        "text_zh_src": _zh_text_src(c.card_id),
        "state": ci.state if ci.zone == "stage" else None,
        "img": f"/img/{c.card_id}",
    }
    return info


def stage_state(player: PlayerState) -> List[Optional[Dict]]:
    out = []
    for pos in ALL_STAGE:
        ci = player.stage[pos]
        if ci is None:
            out.append(None)
        else:
            info = card_info(ci)
            info["pos"] = pos
            out.append(info)
    return out


def player_state(player: PlayerState) -> Dict[str, Any]:
    return {
        "name": player.name,
        "level": player.level_number,
        "level_colors": [c.card.color for c in player.level],
        "clock": len(player.clock),
        "stock": len(player.stock),
        "hand": len(player.hand),
        "deck": len(player.deck),
        "waiting": len(player.waiting_room),
        "memory": len(player.memory),
        "climax": [card_info(c) for c in player.climax_area],
        "is_ai": player.is_ai,
    }


# ---------------------------------------------------------------------------
# Web human controller: decisions resolved over HTTP
# ---------------------------------------------------------------------------
class WebHumanController:
    def __init__(self, session: "Session", player: PlayerState):
        self.session = session
        self.player = player
        self.game = None

    def _wait(self, pending: Dict[str, Any]):
        return self.session.wait_decision(pending)

    # ---- decision points used by engine/effects ----
    def choose_cards(self, ctx, cards, nmin, nmax, prompt):
        return self._wait({"type": "choose", "prompt": prompt,
                           "cards": [card_info(c) for c in cards],
                           "min": nmin, "max": nmax})

    def ask_yes_no(self, ctx, prompt):
        return bool(self._wait({"type": "yesno", "prompt": prompt}))

    def choose_option(self, ctx, prompt, options):
        return self._wait({"type": "option", "prompt": prompt, "options": options})

    def choose_level_up_card(self, bottom7):
        return self._wait({"type": "levelup",
                           "cards": [card_info(c) for c in bottom7]})

    # ---- turn decisions ----
    def decide_mulligan(self, game, player):
        r = self._wait({"type": "mulligan",
                        "cards": [card_info(c) for c in player.hand]})
        return [player.hand[i] for i in r]

    def decide_clock(self, game, player):
        r = self._wait({"type": "clock",
                        "cards": [card_info(c) for c in player.hand],
                        "clock_count": len(player.clock)})
        return r is not None

    def choose_clock_card(self, game, player):
        # resolved together with decide_clock
        return None

    def decide_encore(self, game, player, ci):
        return bool(self._wait({"type": "encore", "card": card_info(ci),
                                "stock": len(player.stock)}))

    # ---- main phase ----
    def do_main_phase(self, game, player):
        self.game = game
        while not game.game_over():
            refresh_continuous(player)
            refresh_continuous(game.other(player))
            hand = [card_info(c) for c in player.hand]
            stage = stage_state(player)
            acts = []
            for pos in ALL_STAGE:
                ci = player.stage[pos]
                if ci is not None:
                    for ai, ab in enumerate(ci.card.abilities):
                        if ab.kind == "act":
                            acts.append({"pos": pos, "idx": ai,
                                         "name": ci.card.name,
                                         "text": (ab.text or ab.trigger)[:120]})
            r = self._wait({"type": "main", "hand": hand, "stage": stage,
                            "acts": acts})
            a = r.get("action")
            if a == "play":
                hidx, pos = r["hand"], r["pos"]
                if 0 <= hidx < len(player.hand) and 0 <= pos <= 4:
                    ci = player.hand[hidx]
                    if ci.card.is_character and game.play_character(player, ci, pos):
                        old = getattr(game, "last_covered", None)
                        game.last_covered = None
                        from ws.abilities import fire_cover_and_play
                        fire_cover_and_play(game, player, old, ci, self)
                        continue
            elif a == "event":
                hidx = r["hand"]
                if 0 <= hidx < len(player.hand):
                    ci = player.hand[hidx]
                    if ci.card.is_event:
                        from ws.abilities import play_event_ability
                        if play_event_ability(game, player, ci, self):
                            continue
            elif a == "act":
                pos, abi = r["pos"], r["idx"]
                ci = player.stage[pos]
                if ci is not None:
                    from ws.abilities import use_act_ability
                    acts_now = [ab for ab in ci.card.abilities if ab.kind == "act"]
                    if 0 <= abi < len(acts_now):
                        if use_act_ability(game, player, ci, self, abi):
                            continue
            elif a == "move":
                frm, to = r["from"], r["to"]
                if 0 <= frm <= 4 and 0 <= to <= 4 and player.stage[frm] is not None:
                    if player.stage[to] is not None:
                        other = player.stage[to]
                        player.stage[to] = player.stage[frm]
                        player.stage[frm] = other
                    else:
                        player.stage[to] = player.stage[frm]
                        player.stage[frm] = None
            elif a == "end":
                return

    def do_climax_phase(self, game, player):
        from ws.abilities import trigger_auto
        trigger_auto(game, player, "StartClimaxPhase", controller=self)
        climaxes = [card_info(c) for c in player.hand if c.card.is_climax]
        r = self._wait({"type": "climax", "cards": climaxes})
        if r is not None and 0 <= r < len(player.hand):
            ci = player.hand[r]
            if ci.card.is_climax:
                game.move_to(ci, "climaxarea")
                trigger_auto(game, player, "OnClimaxPlay", source=ci,
                             extra={"target": ci}, controller=self,
                             include_memory=True)

    def declare_attack(self, game, player):
        refresh_continuous(player)
        refresh_continuous(game.other(player))
        attackers = []
        for pos in CENTER_STAGE:
            ci = player.stage[pos]
            if ci is not None and ci.state == "stand":
                facing = game.front_facing(player, pos)
                info = card_info(ci)
                info["pos"] = pos
                info["facing"] = card_info(facing) if facing else None
                attackers.append(info)
        r = self._wait({"type": "attack", "attackers": attackers})
        if r is None:
            return None
        pos = r["pos"]
        atype = r.get("type")
        ci = player.stage[pos]
        if ci is None:
            return None
        facing = game.front_facing(player, pos)
        if facing is None:
            return (ci, "direct")
        return (ci, atype)

    def use_counter(self, game, player, attacker, defender):
        backups = []
        for i, c in enumerate(player.hand):
            if c.card.backup is not None and player.level_number >= c.card.backup[1]:
                from ws.abilities import backup_power as _bp     # [P8c] 变量力量
                backups.append({"hand": i, "card": card_info(c),
                                "power": _bp(game, player, c.card.backup)})
        if not backups:
            return
        r = self._wait({"type": "counter",
                        "attacker": card_info(attacker),
                        "defender": card_info(defender),
                        "backups": backups})
        if r is not None and 0 <= r < len(player.hand):
            ci = player.hand[r]
            if ci.card.backup is not None:
                from ws.abilities import backup_power as _bp     # [P8c] 变量力量
                bx = _bp(game, player, ci.card.backup)
                player.hand.remove(ci)
                player.waiting_room.append(ci)
                defender.power_bonus += bx
                refresh_continuous(player)


# ---------------------------------------------------------------------------
# session
# ---------------------------------------------------------------------------
class Session:
    def __init__(self, mode: str, deck1_ids: List[str], deck2_ids: List[str], cards: Dict):
        self.mode = mode
        self.cards = cards
        self.lock = threading.Lock()
        self.event = threading.Event()
        self.pending: Optional[Dict] = None
        self.decision: Any = None
        self.game: Optional[Game] = None
        self.c1 = None
        self.c2 = None
        self.logs: List[str] = []
        self.done = False
        self.phase = ""
        self.busy = False
        self.thread: Optional[threading.Thread] = None
        self._setup(deck1_ids, deck2_ids)

    def _setup(self, deck1_ids, deck2_ids):
        d1 = [self.cards[i] for i in deck1_ids if i in self.cards]
        d2 = [self.cards[i] for i in deck2_ids if i in self.cards]
        first = random.choice([0, 1])
        g = Game(PlayerState("玩家" if self.mode == "1" else "AI-1", d1),
                 PlayerState("AI-2", d2), first_player=first, log=self._log)
        self.game = g
        if self.mode == "1":
            self.c1 = WebHumanController(self, g.players[0])
        else:
            self.c1 = AIController(g, g.players[0])
        self.c2 = AIController(g, g.players[1])
        g.controller_p1 = self.c1
        g.controller_p2 = self.c2
        g.shuffle(g.players[0])
        g.shuffle(g.players[1])
        for pl in g.players:
            g.draw(pl, 5)
        self._log(f"先手：{g.turn_player.name}")

    def _log(self, msg):
        with self.lock:
            self.logs.append(str(msg))
            if len(self.logs) > 200:
                self.logs = self.logs[-200:]

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        g = self.game
        # mulligan for both players
        for pl in g.players:
            ctrl = self.c1 if pl is g.players[0] else self.c2
            if hasattr(ctrl, "decide_mulligan"):
                to_swap = ctrl.decide_mulligan(g, pl)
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
            with self.lock:
                self.phase = "进行中"
            play_turn(g, ctrl)
        w = g.final_result()
        if w is None:
            self._log("=== 平局 ===")
        else:
            self._log(f"=== {w.name} 获胜！===")
        with self.lock:
            self.done = True
            self.pending = None
            self.phase = "结束"

    # ---- decision mechanism ----
    def wait_decision(self, pending: Dict) -> Any:
        with self.lock:
            if self.game is None:
                return None
            self.pending = pending
            self.event.clear()
        # wait for frontend to submit
        deadline = time.time() + 3600
        while time.time() < deadline:
            if self.event.wait(timeout=1.0):
                break
            with self.lock:
                if self.done:
                    break
        with self.lock:
            r = self.decision
            self.decision = None
            self.pending = None
        return r

    def submit(self, decision: Any) -> bool:
        with self.lock:
            if self.pending is None:
                return False
            self.decision = decision
            self.event.set()
            return True

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            g = self.game
            if g is None:
                return {"phase": "初始化"}
            p0, p1 = g.players[0], g.players[1]
            me = self.c1.player if isinstance(self.c1, WebHumanController) else None
            s = {
                "mode": self.mode,
                "turn": g.turn_count,
                "turn_player": g.turn_player.name,
                "phase": self.phase,
                "done": self.done,
                "winner": g.final_result().name if g.final_result() else None,
                "players": {
                    p0.name: player_state(p0),
                    p1.name: player_state(p1),
                },
                "stages": {
                    p0.name: stage_state(p0),
                    p1.name: stage_state(p1),
                },
                "hand": [card_info(c) for c in (me.hand if me else [])] if me else [],
                "logs": list(self.logs[-60:]),
                "pending": self.pending,
                "is_human_turn": me is not None and g.turn_player is me and not self.done,
            }
            return s


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server: "GuiServer"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/" or path == "/index.html":
            html = os.path.join(STATIC_DIR, "index.html")
            if os.path.isfile(html):
                with open(html, "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            else:
                self._send(404, b"index.html missing")
            return
        if path == "/api/state":
            self._send(200, json.dumps(self.server.session.snapshot(), ensure_ascii=False).encode("utf-8"))
            return
        if path == "/api/decks":
            decks = {k: len(v) for k, v in list_decks().items()}
            self._send(200, json.dumps(decks, ensure_ascii=False).encode("utf-8"))
            return
        if path.startswith("/img/"):
            cid = path[len("/img/"):]
            img = self.server.img_index.get_image(cid)
            if img and os.path.isfile(img):
                ext = os.path.splitext(img)[1].lower()
                ctype = "image/png" if ext == ".png" else "image/jpeg"
                with open(img, "rb") as f:
                    data = f.read()
                self._send(200, data, ctype)
            else:
                self._send(404, b"no image")
            return
        self._send(404, b"not found")

    def do_POST(self):
        path = self.path.split("?")[0]
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            data = {}
        if path == "/api/newgame":
            mode = str(data.get("mode", "1"))
            p1 = data.get("p1")
            p2 = data.get("p2")
            decks = list_decks()
            if p1 not in decks or p2 not in decks:
                self._send(400, json.dumps({"error": "deck not found"}).encode("utf-8"))
                return
            cards = load_global_data()
            sess = Session(mode, decks[p1], decks[p2], cards)
            self.server.session = sess
            sess.start()
            self._send(200, json.dumps({"ok": True}).encode("utf-8"))
            return
        if path == "/api/action":
            sess = self.server.session
            ok = sess.submit(data)
            self._send(200, json.dumps({"ok": ok}).encode("utf-8"))
            return
        self._send(404, b"not found")


class GuiServer(ThreadingHTTPServer):
    def __init__(self, addr, handler):
        super().__init__(addr, handler)
        self.session: Optional[Session] = None
        self.img_index = CardImageIndex()


def main():
    print("=" * 60)
    print("  黑白双翼（Weiß Schwarz）图形对战 - Web 版")
    print("=" * 60)
    t0 = time.time()
    cards = load_global_data()
    print(f"[数据] 卡牌 {len(cards)} 张，耗时 {time.time() - t0:.1f}s")
    decks = list_decks()
    print(f"[数据] 可用牌组 {len(decks)} 个")
    server = GuiServer(("127.0.0.1", PORT), Handler)
    server.img_index.load()
    print(f"[服务] http://127.0.0.1:{PORT}")
    try:
        webbrowser.open(f"http://127.0.0.1:{PORT}")
    except Exception:
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
