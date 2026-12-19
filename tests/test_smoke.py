# -*- coding: utf-8 -*-
"""无卡牌数据也能运行的冒烟测试（CI 用）。

覆盖：
  1. ws/ 包所有模块可导入（纯标准库；tkinter 仅在 Windows CI 上可用）
  2. 无头卡池装载在空数据下不崩溃（有本地数据时也能通过）
  3. 卡组文件解析
  4. 卡图索引在空数据下的构建
  5. 用合成卡组成的两副卡组完成一局 AI 自对弈（验证规则引擎与 AI 不依赖真实卡池）

运行：python tests/test_smoke.py
"""
from __future__ import annotations

import importlib
import os
import pkgutil
import random
import sys
import tempfile

try:  # CI 的 Windows runner 默认 cp1252 控制台，需要显式 UTF-8 输出
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {detail}")


def test_imports():
    print("== 1. import ws.* ==")
    import ws
    errors = []
    count = 0
    for m in pkgutil.iter_modules(ws.__path__):
        count += 1
        try:
            importlib.import_module("ws." + m.name)
        except Exception as e:  # pragma: no cover - 报错信息用于 CI 定位
            errors.append((m.name, type(e).__name__, str(e)[:200]))
    check(f"imported {count} ws modules", not errors, str(errors[:3]))


def test_pool_empty_safe():
    print("== 2. pool.load without data ==")
    from ws import pool
    p = pool.load(jp=True, local=True, with_decks=True)
    check("pool.load returns a Pool", isinstance(p, pool.Pool))
    check("pool.cards is a dict", isinstance(p.cards, dict))
    check("pool.decks is a dict", isinstance(p.decks, dict))
    print(f"       (cards={len(p.cards)}, decks={len(p.decks)}; 0 on a clean clone is expected)")


def test_deck_parse():
    print("== 3. parse_deck_file ==")
    from ws.parser import parse_deck_file
    fd, path = tempfile.mkstemp(suffix=".txt", text=True)
    try:
        os.close(fd)
        with open(path, "w", encoding="utf-8") as f:
            f.write("TEST/W01-001\n\n  TEST/W01-002  \nTEST/W01-001\n")
        ids = parse_deck_file(path)
        check("deck ids parsed", ids == ["TEST/W01-001", "TEST/W01-002", "TEST/W01-001"], str(ids))
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def test_image_index_no_data():
    print("== 4. CardImageIndex on empty roots ==")
    from ws.cardimg import CardImageIndex
    idx = CardImageIndex()
    idx.load(roots=[])
    check("image index loaded", idx.loaded)
    check("unknown card -> None", idx.get_image("NOPE/W00-001") is None)


def _mk_card(cid: str, name: str, power: int) -> object:
    from ws.card import Card, TYPE_CHARACTER, COLOR_YELLOW, TRIGGER_SOUL
    c = Card()
    c.card_id = cid
    c.name = name
    c.card_type = TYPE_CHARACTER
    c.color = COLOR_YELLOW
    c.level = 0
    c.cost = 0
    c.power = power
    c.soul = 1
    c.traits = ["Test"]
    c.triggers = [TRIGGER_SOUL]
    return c


def test_synthetic_game():
    print("== 5. synthetic vanilla AI vs AI ==")
    from ws.game import Game, PlayerState
    from ws.battle import play_turn
    from ws.ai import AIController
    cards = [_mk_card("TEST/W01-%03d" % (i % 10 + 1), "TestChar%d" % (i % 10 + 1),
                      1000 + (i % 5) * 500) for i in range(50)]
    p1 = PlayerState("AI-1", cards)
    p2 = PlayerState("AI-2", cards)
    rng = random.Random(0)
    g = Game(p1, p2, first_player=0, rng=rng, log=lambda m: None)
    c1 = AIController(g, p1)
    c2 = AIController(g, p2)
    g.controller_p1 = c1
    g.controller_p2 = c2
    g.shuffle(p1)
    g.shuffle(p2)
    g.draw(p1, 5)
    g.draw(p2, 5)
    check("draw 5", len(p1.hand) == 5 and len(p2.hand) == 5,
          f"{len(p1.hand)}/{len(p2.hand)}")
    rounds = 0
    while not g.game_over() and rounds < 100:
        rounds += 1
        ctrl = c1 if g.turn_player is p1 else c2
        g._current_controller = ctrl
        play_turn(g, ctrl)
    check("game finishes within guard", g.game_over(), f"rounds={rounds}")
    check("has a result or draw", g.game_over())
    print(f"       rounds={rounds}, winner={getattr(g.final_result(), 'name', None)}")


def main():
    test_imports()
    test_pool_empty_safe()
    test_deck_parse()
    test_image_index_no_data()
    test_synthetic_game()
    print(f"\n{'SMOKE OK' if FAIL == 0 else 'SMOKE FAILED'}  ({PASS} passed, {FAIL} failed)")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
