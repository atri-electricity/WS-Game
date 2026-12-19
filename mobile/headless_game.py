# -*- coding: utf-8 -*-
"""[M0] 无头对局：**不依赖 tkinter / 不依赖 ws_client** 的一局人机/机机对战。

用途三合一：

1. **桌面预演**（M0 的验收基线）：`python mobile/headless_game.py --games 1`
   —— 证明「无头装载 → 建卡组 → 引擎 + AI 打完一局」这条链在**不 import 任何 UI 模块**
   的前提下能跑通，并给出耗时基线；
2. **Android 入口的引擎部分**：`mobile/android/app/src/main/python/m0_main.py` 直接调用
   本模块的 `run_headless_game()`，Kotlin/Compose 只负责显示返回的日志文本；
3. 后续卡组/规则改造的无头回归。

数据根：默认 `ws.app_root()`；Android 上先设环境变量 `WS_DATA_ROOT=<应用目录>`
（`--data-root` 等价于在导入 ws 之前设该变量）。卡池/卡组都从数据根解析，包内不携带任何数据。

## 范围（用户 2026-09-27 口径）

* **只用 JP 池**：手机上卡数据/卡图都走官网下载（`ws.jp_fetch` + `ws.jp_import.download_images`），
  不导入 EN/CN ⇒ 默认 `local=False`（要桌面等价性校验时加 `--local`）。
* **不含** AI 编辑 / AI 模拟控制台；对战用引擎自带 `ws.ai.AIController`。
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from typing import Any, Dict, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))


def set_data_root(path: Optional[str]) -> str:
    """在导入 `ws` 之前设置数据根（Android：应用私有/外部私有目录）。返回生效值。"""
    if path:
        os.environ["WS_DATA_ROOT"] = os.path.abspath(path)
    return os.environ.get("WS_DATA_ROOT") or ""


def _ensure_import_path() -> None:
    """让 `import ws` 在两种布局下都能工作：
    * 桌面（本仓库）：`<repo>/ws`（`mobile/` 的上一级）；
    * Android：`app/src/main/python/ws`（与本文件同级或上一级）。
    """
    for cand in (os.path.dirname(_HERE), _HERE):
        if os.path.isdir(os.path.join(cand, "ws")) and cand not in sys.path:
            sys.path.insert(0, cand)


def run_headless_game(pool, deck_a: List[str], deck_b: List[str], seed: int = 0,
                      max_turns: int = 300, log_lines: int = 40,
                      names: tuple = ("玩家A", "玩家B")) -> Dict[str, Any]:
    """用两副卡组跑完一整局（AI vs AI，含重抽），返回结果摘要 + 日志尾部。

    `pool` 需提供 `deck_instances(ids) -> List[Card]`（见 `ws.pool.Pool`）。
    流程与 `gui_server.Session._run` 完全同构：洗牌 → 各抽 5 → 各自重抽 → 逐回合 play_turn。
    """
    from ws.game import Game, PlayerState
    from ws.battle import play_turn
    from ws.ai import AIController

    logs: List[str] = []

    def _log(msg: Any) -> None:
        logs.append(str(msg))
        if len(logs) > 4000:
            del logs[:2000]

    d1 = pool.deck_instances(deck_a)
    d2 = pool.deck_instances(deck_b)
    if len(d1) < 40 or len(d2) < 40:
        return {"ok": False, "error": "卡组有效卡不足（%d / %d，需 ≥40）" % (len(d1), len(d2)),
                "log": []}

    rng = random.Random(seed)
    first = rng.choice([0, 1])
    t0 = time.perf_counter()
    g = Game(PlayerState(names[0], d1), PlayerState(names[1], d2),
             first_player=first, log=_log)
    c1 = AIController(g, g.players[0])
    c2 = AIController(g, g.players[1])
    g.controller_p1, g.controller_p2 = c1, c2
    g.shuffle(g.players[0])
    g.shuffle(g.players[1])
    for pl in g.players:
        g.draw(pl, 5)
    _log("先手：%s" % g.turn_player.name)

    # 重抽（mulligan）——与 gui_server 同口径
    for pl in g.players:
        ctrl = c1 if pl is g.players[0] else c2
        dec = getattr(ctrl, "decide_mulligan", None)
        if dec is None:
            continue
        try:
            swap = dec(g, pl) or []
        except Exception:
            swap = []
        for ci in swap:
            g.move_to(ci, "waitingroom")
        if swap:
            g.draw(pl, len(swap))
            _log("[置换] %s 换掉 %d 张手牌" % (pl.name, len(swap)))

    turns = 0
    while not g.game_over() and turns < max_turns:
        turns += 1
        g._current_controller = c1 if g.turn_player is g.players[0] else c2
        play_turn(g, g._current_controller)
    secs = time.perf_counter() - t0
    try:
        winner = g.final_result()
    except Exception:
        winner = None
    return {
        "ok": True,
        "winner": (winner.name if winner is not None else None),
        "turns": turns,
        "seconds": secs,
        "over": bool(g.game_over()),
        "deck_sizes": [len(d1), len(d2)],
        "log_tail": logs[-log_lines:],
        "log_lines": len(logs),
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="无头对局（M0 验收 / Android 引擎入口）")
    ap.add_argument("--data-root", default="", help="数据根（等价于先设 WS_DATA_ROOT）")
    ap.add_argument("--deck-a", default="", help="卡组名（默认取扫到的前两副）")
    ap.add_argument("--deck-b", default="")
    ap.add_argument("--games", type=int, default=1)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--max-turns", type=int, default=300)
    ap.add_argument("--json", action="store_true", help="只输出 JSON（供 App 解析）")
    ap.add_argument("--local", action="store_true",
                    help="同时装载本地 EN/CN 卡池（手机端不需要；桌面等价性校验用）")
    a = ap.parse_args(argv)

    set_data_root(a.data_root)
    _ensure_import_path()
    from ws import pool as pool_mod

    t0 = time.perf_counter()
    pool = pool_mod.load(jp=True, local=bool(a.local), with_decks=True,
                         progress=None if a.json else (lambda st, fr, no: print(
                             "  [%3d%%] %s %s" % (int(fr * 100), st, no), flush=True)))
    load_s = time.perf_counter() - t0

    tk_loaded = "tkinter" in sys.modules
    if not pool.decks:
        out = {"ok": False, "error": "没有可用卡组：请把 .txt 卡组放进 %s"
               % os.path.join(os.environ.get("WS_DATA_ROOT") or "", "decks"),
               "cards": len(pool.cards), "tkinter_imported": tk_loaded}
        print(json.dumps(out, ensure_ascii=False) if a.json else out["error"])
        return 2

    names = sorted(pool.decks.keys())
    da = a.deck_a or names[0]
    db = a.deck_b or (names[1] if len(names) > 1 else names[0])
    if da not in pool.decks or db not in pool.decks:
        print("卡组名无效。可选：%s" % ", ".join(names))
        return 2

    results = []
    for i in range(max(1, a.games)):
        r = run_headless_game(pool, pool.decks[da], pool.decks[db], seed=a.seed + i,
                              max_turns=a.max_turns)
        results.append(r)
        if not a.json:
            print("局 %d：%s｜回合 %d｜%.2fs｜日志 %d 行"
                  % (i + 1, ("%s 获胜" % r["winner"]) if r.get("winner") else
                     ("平局" if r.get("ok") else r.get("error")),
                     r.get("turns", 0), r.get("seconds", 0.0), r.get("log_lines", 0)))
            for ln in (r.get("log_tail") or [])[-12:]:
                print("    " + ln)
    summary = {
        "ok": all(r.get("ok") for r in results),
        "cards": len(pool.cards),
        "cards_jp": len(pool.cards_jp),
        "cards_local": len(pool.cards_en),
        "decks": len(pool.decks),
        "deck_a": da, "deck_b": db,
        "pool_timing": {k: round(v, 3) for k, v in pool.timing.items()},
        "load_seconds": round(load_s, 3),
        "games": [{k: v for k, v in r.items() if k != "log_tail"} for r in results],
        "tkinter_imported": tk_loaded,
    }
    if a.json:
        print(json.dumps(summary, ensure_ascii=False))
    else:
        print("\n%s" % pool.summary())
        print("装载 %.2fs（jp %.2fs / 本地 %.2fs / 合并 %.2fs / 卡组 %.2fs）｜"
              "tkinter 是否被导入：%s" % (load_s, pool.timing.get("jp", 0),
                                          pool.timing.get("local", 0),
                                          pool.timing.get("merge", 0),
                                          pool.timing.get("decks", 0),
                                          "是（异常）" if tk_loaded else "否 ✓"))
    return 0 if summary["ok"] and not tk_loaded else 1


if __name__ == "__main__":
    raise SystemExit(main())
