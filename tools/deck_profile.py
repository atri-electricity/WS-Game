# -*- coding: utf-8 -*-
"""按卡组生成初版特化策略（继承 _base 的基础运行逻辑）。

思路：AI 的通用运行逻辑放在 ai_profiles/_base.txt，本工具只负责分析「这套卡组
有什么」，产出一份只写差异的 profile 草稿：

    python tools/deck_profile.py --deck "8风少钱.txt"
    python tools/deck_profile.py --list
    python tools/deck_profile.py --deck "X.txt" --name my_ai --no-inherit

生成的 profile 可直接在对局里选用，也可以再交给 LLM 教练迭代。
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ws.ai_profile import AIProfile, profile_dir          # noqa: E402


# ---------------------------------------------------------------- 卡面特征
def _ops(card) -> List[str]:
    out = []
    for ab in getattr(card, "abilities", None) or []:
        for st in getattr(ab, "body", None) or []:
            op = getattr(st, "op", "")
            if op:
                out.append(op)
    return out


def _has_op(card, *names) -> bool:
    ops = _ops(card)
    return any(o in names for o in ops)


def _has_search(card) -> bool:
    return _has_op(card, "SearchDeck", "SearchWaitingRoom", "SearchLocationForTargets")


def _is_brainstorm(card) -> bool:
    return _has_op(card, "Brainstorm")


def _is_backup(card) -> bool:
    return getattr(card, "backup", None) is not None


def _is_support(card) -> bool:
    """应援/支援类：给同伴加力量的持续效果。"""
    return _has_op(card, "PowerUp", "PowerPlus", "GivePower", "Support",
                   "PowerUpAll", "PowerUpTarget")


# ---------------------------------------------------------------- 单卡优先级
def card_priority(card) -> Dict[str, int]:
    """给一张卡建议优先级。取值口径与引擎 _prio 一致（50 = 中性）。"""
    p: Dict[str, int] = {}
    cid = getattr(card, "card_id", "")

    if getattr(card, "is_climax", False):
        # 高潮卡：绝不进时钟；留手等联动/斩杀
        return {"keep": 65, "clock": 5}

    if getattr(card, "is_event", False):
        return {"play": 55, "keep": 60, "clock": 25}

    lv = getattr(card, "level", 0) or 0
    cost = getattr(card, "cost", 0) or 0
    power = getattr(card, "power", 0) or 0

    # 与引擎 _char_value 同口径：power//100 - cost*40
    v = power // 100 - cost * 40
    play = 50 + v // 2
    keep, clock = 55, 40

    if lv >= 3:
        play += 15
        keep, clock = 85, 5
    elif lv == 2:
        play += 10
        keep, clock = 75, 10
    elif lv == 1:
        keep, clock = 60, 30
    else:
        keep, clock = 55, 45

    if _is_brainstorm(card):
        # 集中：后排常驻，靠起动效果找卡
        play = min(play, 60)
        p["back"] = 80
    if _has_search(card):
        p["back"] = max(p.get("back", 50), 75)
    if _is_support(card):
        p["back"] = max(p.get("back", 50), 72)
    if _is_backup(card):
        # 助太刀：留手用于反击，不进时钟
        keep = max(keep, 80)
        clock = min(clock, 10)

    # 低等级低攻的填充卡：更容易被当作时钟素材
    if lv == 0 and power < 3000 and not p.get("back"):
        clock = max(clock, 50)

    p["play"] = max(0, min(100, play))
    p["keep"] = max(0, min(100, keep))
    p["clock"] = max(0, min(100, clock))
    return p


# ---------------------------------------------------------------- 卡组级建议
def deck_params(cards_deck: List) -> Dict[str, int]:
    """按卡组构成给出参数建议（只写与 _base 不同的项）。"""
    out: Dict[str, int] = {}
    n = len(cards_deck) or 1
    chars = [c for c in cards_deck if getattr(c, "is_character", False)]
    climaxes = [c for c in cards_deck if getattr(c, "is_climax", False)]
    backups = [c for c in cards_deck if _is_backup(c)]
    high = [c for c in chars if (getattr(c, "level", 0) or 0) >= 2]

    if not backups:
        # 没有助太刀可交，反击窗口没有资源，放宽触发条件避免无谓停顿
        out["counter_margin"] = 2500
    if chars:
        avg_power = sum((getattr(c, "power", 0) or 0) for c in chars) / len(chars)
        if avg_power < 4000:
            # 卡组整体攻击力偏低：不挑，能打就打
            out["attack_threshold"] = -50
            out["side_bonus"] = 30
    if len(high) >= 8:
        # 高等级卡多：后期是主战场，保血优先
        # （原先还写 `out["clock_late_hand"] = 7`，但该参数没有读取端 ⇒ 空转，已随死参数一并清掉）
        out["encore_stock"] = 4
    if len(climaxes) >= 8:
        out["climax_min_value"] = 40
    return out


# ---------------------------------------------------------------- 生成 profile
def build_deck_profile(cards: dict, deck_ids: List[str], deck_name: str,
                       name: Optional[str] = None,
                       inherit: Optional[str] = "_base") -> AIProfile:
    """分析卡组并产出初版特化 profile（不含基座内容，只写差异）。"""
    prof = AIProfile(name=name or (os.path.splitext(deck_name)[0] + "_auto"),
                     deck_name=deck_name)
    prof.inherit = inherit or ""

    done = set()
    for cid in deck_ids:
        card = cards.get(cid)
        if card is None or cid in done:
            continue
        done.add(cid)
        pr = card_priority(card)
        if pr:
            prof.card_prios[cid] = pr

    for k, v in deck_params([cards[i] for i in deck_ids if i in cards]).items():
        scope = "phase_attack" if k in ("attack_threshold", "side_bonus") else "battle_counter"
        if k == "encore_stock":
            scope = "global"
        elif k == "climax_min_value":
            scope = "phase_climax"
        prof.params.set(scope, k, v)
    return prof


# ---------------------------------------------------------------- CLI
def _load_decks() -> dict:
    """列出可选卡组。

    复用 ws_client 的卡组收集逻辑（decks/ 目录 + 自定义卡组目录），
    而不是只扫 decks/——后者在只用自定义卡组时会是空的。
    """
    try:
        import ws_client as WC
        WC.load_data()
        d = getattr(WC, "_decks", None)
        if d:
            return {k: list(v) for k, v in d.items()}
    except Exception:
        pass
    return {}


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description="按卡组生成初版特化策略")
    ap.add_argument("--deck", help="卡组文件名（decks/ 下）")
    ap.add_argument("--name", help="输出的 profile 名（默认 <卡组>_auto）")
    ap.add_argument("--no-inherit", action="store_true", help="不继承 _base")
    ap.add_argument("--data", default="all", help="卡池范围 csm/full/jp/all")
    ap.add_argument("--list", action="store_true", help="列出所有卡组")
    args = ap.parse_args(argv[1:])

    decks = _load_decks()
    if args.list or not args.deck:
        for k, v in decks.items():
            print("  %-40s %d 张" % (k, len(v)))
        return 0

    if args.deck not in decks:
        print("找不到卡组 %s" % args.deck)
        return 1
    from tools.llm_coach import load_cards
    cards = load_cards(args.data)
    prof = build_deck_profile(cards, decks[args.deck], args.deck, args.name,
                              None if args.no_inherit else "_base")
    path = os.path.join(profile_dir(), prof.name + ".txt")
    prof.save(path)
    print("[deck] 已生成 %s" % path)
    print("       卡优先级 %d 张｜参数 %d 个｜继承 %s"
          % (len(prof.card_prios),
             sum(len(v) for v in prof.params.data.values()),
             prof.inherit or "（无）"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
