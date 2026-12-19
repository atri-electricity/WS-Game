# -*- coding: utf-8 -*-
"""Weiss Schwarz (黑白双翼) 终端对战：玩家 vs AI / AI vs AI。

运行：python main.py

数据来自统一的无头卡池层 `ws.pool`（jp_data/ 官网日文数据 + ws_data/ 本地导入数据 +
data_paths.json），仓库本身不携带任何卡牌数据与卡图；没有数据时程序会打印提示并退出。
"""
from __future__ import annotations

import os
import random
import sys
from typing import Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ws import pool as _pool
from ws.game import Game, PlayerState
from ws.battle import play_turn
from ws.ai import AIController
from ws.ui import HumanController

MIN_DECK_SIZE = 40


def load_pool():
    print("[数据] 正在装载卡池（jp_data / ws_data / data_paths.json）…")
    pool = _pool.load(jp=True, local=True, with_decks=True)
    print(f"[数据] 卡牌总数：{len(pool.cards)}")
    return pool


def pick_deck(decks: Dict[str, List[str]], role: str) -> str:
    names = list(decks.keys())
    print(f"\n可用牌组（{role}）：")
    for i, d in enumerate(names):
        print(f"  [{i}] {d}（{len(decks[d])} 张可用）")
    while True:
        s = input("选择牌组编号: ").strip()
        if s.isdigit() and 0 <= int(s) < len(names):
            return names[int(s)]
        print("无效选择")


def build_deck(cards, ids: List[str]) -> List[object]:
    return [cards[i] for i in ids if i in cards]


def start_match(cards, deck1_ids, deck2_ids, mode: str):
    d1 = build_deck(cards, deck1_ids)
    d2 = build_deck(cards, deck2_ids)
    if len(d1) < MIN_DECK_SIZE or len(d2) < MIN_DECK_SIZE:
        print("[错误] 牌组可用卡牌不足，无法对战")
        return None

    first = random.choice([0, 1])
    name1 = "玩家" if mode == "1" else "AI-1"
    name2 = "AI-2"
    print(f"\n先手：{name1 if first == 0 else name2}")
    if mode == "1":
        game = Game(PlayerState(name1, d1), PlayerState(name2, d2), first_player=first, log=print)
    else:
        game = Game(PlayerState(name1, d1), PlayerState(name2, d2), first_player=first,
                    log=lambda m: None)
    c1 = HumanController(game, game.players[0]) if mode == "1" else AIController(game, game.players[0])
    c2 = AIController(game, game.players[1])
    game.controller_p1 = c1
    game.controller_p2 = c2

    game.shuffle(game.players[0])
    game.shuffle(game.players[1])
    for pl in game.players:
        game.draw(pl, 5)
    # mulligan
    for pl in game.players:
        ctrl = c1 if pl is game.players[0] else c2
        if hasattr(ctrl, "decide_mulligan"):
            to_swap = ctrl.decide_mulligan(game, pl)
            for ci in to_swap:
                game.move_to(ci, "waitingroom")
            if to_swap:
                game.draw(pl, len(to_swap))
                print(f"[置换] {pl.name} 换掉 {len(to_swap)} 张手牌")

    round_guard = 0
    while not game.game_over() and round_guard < 300:
        round_guard += 1
        ctrl = c1 if game.turn_player is game.players[0] else c2
        game._current_controller = ctrl
        if isinstance(ctrl, HumanController):
            ctrl.show_state()
        play_turn(game, ctrl)
        if game.game_over():
            break

    print("\n" + "=" * 60)
    winner = game.final_result()
    if winner is None:
        print("游戏结束：平局！")
    else:
        print(f"游戏结束：{winner.name} 获胜！")
    print(f"（总回合数：{game.turn_count}）")
    return winner


def main():
    print("=" * 60)
    print("  黑白双翼（Weiß Schwarz）终端对战")
    print("  数据源：jp_data（官网日文）+ ws_data / data_paths.json（本地数据）")
    print("=" * 60)
    pool = load_pool()
    cards = pool.cards
    decks = pool.decks
    if not cards:
        print("[提示] 尚无卡牌数据：请先按 README「数据准备」配置数据目录、一键导入，"
              "或在桌面客户端抓取日文新卡。")
        return
    if not decks:
        print("[提示] 没有可用卡组：请把卡组 .txt 放入 decks/（每行一个卡号，40 张以上）。")
        return

    print("\n对战模式：")
    print("  1. 玩家 vs AI（你来操控，AI 自动决策）")
    print("  2. AI vs AI（自动对战演示）")
    while True:
        mode = input("选择模式: ").strip()
        if mode in ("1", "2"):
            break
        print("请输入 1 或 2")

    if mode == "1":
        p1 = pick_deck(decks, "玩家")
        p2 = pick_deck(decks, "AI-2")
    else:
        p1 = pick_deck(decks, "AI-1")
        p2 = pick_deck(decks, "AI-2")

    start_match(cards, decks[p1], decks[p2], mode)


if __name__ == "__main__":
    main()
