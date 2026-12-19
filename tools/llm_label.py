# -*- coding: utf-8 -*-
"""LLM 标注关键决策 → 蒸馏标签（让蒸馏模型学会「在启发式会错的地方偏离」）。

为什么需要它：tools/selfplay.py 采的标签是启发式自己的选择，模型最好也只能复现启发式
（实测蒸馏 AI 52.8%，置信区间跨 50%，等于打平）。要让蒸馏模型真正变强，标签必须来自
比启发式更强的老师 —— 这里用 DeepSeek 对关键决策点（默认：攻击宣言）重新裁决。

三阶段流程（避免 API 延迟拖死对局）：
  阶段1 跑对局：启发式双方自对弈，在关键决策点记录 (特征记录, prompt)；
        对局本身仍按启发式动作继续推进（保证状态分布稳定、可复现）。
  阶段2 并发调 LLM：批量把 prompt 送模型，取它给出的候选序号。
  阶段3 落盘：写成与 tools/selfplay.py 相同格式的 jsonl.gz，额外带
        llm_chosen / llm_reason 字段，供 tools/train_policy.py --label llm 使用。

用法：
  # 1) 标注（attack 决策，最多 400 条）
  python tools/llm_label.py --data all --deck "8风少钱.txt" \
      --games 12 --max-labels 400 --out train_data/llm_labels

  # 2) 以启发式模型为起点，用 LLM 标签微调攻击打分器
  python tools/train_policy.py --data train_data/llm_labels --label llm \
      --init-dir ws --points attack --epochs 25 --out-dir ws

  # 3) 对照评估
  python tools/selfplay.py --matches 400 --workers 8 --a distill:ws/policy_main.json \
      --b ai --balanced-start --deck "8风少钱.txt" --data all
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import random
import sys
import time
from typing import Dict, List, Optional, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for p in (_ROOT, _HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

from ws.parser import MacroLibrary, parse_card_data, parse_deck_file, load_all_card_data
from ws.game import Game, PlayerState, ALL_STAGE, CENTER_STAGE
from ws.battle import play_turn
from ws.ai import AIController
from ws import legal, features

from llm_client import LLMClient, LLMError, _extract_json, key_source

def _env_data_paths():
    """数据路径：环境变量优先，其次 data_paths.json，再退到仓库相对位置。"""
    from ws import app_path, load_data_paths
    dp = load_data_paths()
    cards_dir = dp.get("en_cards") or dp.get("cn_cards") or ""
    full_root = (os.environ.get("WS_FULL_ROOT")
                 or (os.path.dirname(cards_dir) if cards_dir else "")
                 or app_path("ws_data"))
    return {
        "macro_lib": os.environ.get("WS_MACRO_LIB") or dp.get("macro_lib") or "",
        "csm_data": os.environ.get("WS_CSM_DATA") or "",
        "csm_deck": os.environ.get("WS_CSM_DECK") or "",
        "full_root": full_root,
    }


_DP = _env_data_paths()
MACRO_LIB = _DP["macro_lib"]
CSM_DATA = _DP["csm_data"]
CSM_DECK = _DP["csm_deck"]
FULL_ROOT = _DP["full_root"]
DEFAULT_DECKS = os.path.join(FULL_ROOT, "DefaultDecks")
MIN_DECK_SIZE = 40

# ---------------------------------------------------------------- 卡池（与 selfplay 一致）
def load_cards(data: str = "all") -> dict:
    lib = MacroLibrary()
    if os.path.isfile(MACRO_LIB):
        lib.load_file(MACRO_LIB)
    cards: dict = {}
    if data in ("full", "all"):
        root = os.path.join(FULL_ROOT, "Cards")
        dirs = []
        if os.path.isdir(root):
            for d in sorted(os.listdir(root)):
                p = os.path.join(root, d)
                if not os.path.isdir(p):
                    continue
                if os.path.isfile(os.path.join(p, "CardData.txt")):
                    dirs.append(p)
                    continue
                # 二级：Cards/<系列>/<子系列>/CardData.txt（GFL 等系列在此）
                for sub in sorted(os.listdir(p)):
                    q = os.path.join(p, sub)
                    if os.path.isfile(os.path.join(q, "CardData.txt")):
                        dirs.append(q)
        if dirs:
            cards.update(load_all_card_data(dirs, lib))
    if data in ("csm", "full", "all") and os.path.isfile(CSM_DATA):
        try:
            cards.update(parse_card_data(CSM_DATA, lib))
        except Exception:
            pass
    if data in ("jp", "all"):
        try:
            from ws.jp_import import load_jp_cards
            cards.update(load_jp_cards())
        except Exception as e:
            print("[警告] jp 卡池加载失败：%s" % e)
    return cards


def resolve_deck(name: str) -> List[str]:
    if not name:
        return parse_deck_file(CSM_DECK) if os.path.isfile(CSM_DECK) else []
    for cand in (name, os.path.join(_ROOT, "decks", name),
                 os.path.join(_ROOT, "decks", name + ".txt"),
                 os.path.join(DEFAULT_DECKS, name),
                 os.path.join(DEFAULT_DECKS, name + ".txt")):
        if os.path.isfile(cand):
            return parse_deck_file(cand)
    raise FileNotFoundError("找不到卡组：%s" % name)


# ---------------------------------------------------------------- prompt
ATTACK_SYSTEM = """你是《黑白双翼（Weiss Schwarz）》的对战专家。给你一个攻击宣言局面，请选出最有利的攻击。

规则要点（判断依据，均与引擎结算一致）：
- 正面攻击(frontal)：与对位角色比力量。力量高 → 击倒对方角色（倒置）并造成等于我方魂值(S)的伤害；
  力量低 → 我方角色倒置（自己被击倒）且不造成伤害；力量相同时双方都不倒置。
- 直接攻击(direct)：**不进入战斗**（我方不会倒置），伤害 = 魂值 + 1。
  **仅在对位没有角色时可选**（对位有角色时只能正面攻击或侧击）。
- 侧击(side)：**不进入战斗**（我方不会倒置），伤害 = 魂值 - 对位角色等级（可能很低）。
- 伤害：对方翻牌库，翻到高潮卡则该次伤害被取消（打点有被取消的风险）。
- 时钟：伤害累积到对方时钟区，时钟满会触发升级，等级升到 4 即败北（持续推进伤害 = 接近胜利）。
- 库存(stock)：使用角色/事件/再演都要付库存；被击倒的角色可花 3 库存「再演」救回。
- 已横置或倒置的角色不能攻击；每个角色每回合只能攻击一次；横置角色力量照常参与战斗。

判断原则：权衡「击倒对方角色」与「安全打出更多伤害」。对方场面威胁大时优先击倒；
对位角色等级高时侧击伤害会被大幅削弱（此时 direct 往往更优）；
正面攻击会被反杀（力量差为负）时，除非必须换掉对方角色，否则应选 direct/side 保全自己；
对方时钟接近升级时优先锤高伤害。

只输出 JSON：{"choice": <候选序号整数>, "reason": "<一句话理由，不超过40字>"}"""


def _attack_econ(game, player, o) -> str:
    """该攻击选项的经济性摘要（伤害多少、会不会被反杀）——供 LLM 判断。

    与引擎结算一致（ws/battle.py::_attack_subphase）：
      frontal 伤害=魂            direct 伤害=魂+1（soul_bonus+=1）
      side    伤害=魂-对位等级    direct/side 不进入战斗，攻击方不会倒置
    """
    ci = player.stage.get(o.pos)
    if ci is None:
        return ""
    soul = getattr(ci, "soul", 0)
    try:
        facing = game.front_facing(player, o.pos)
    except Exception:
        facing = None
    if o.atype == legal.ATK_DIRECT:
        return "伤害%d（不战斗，魂+1）" % (soul + 1)
    if o.atype == legal.ATK_SIDE:
        lv = getattr(facing.card, "level", 0) if facing is not None else 0
        return "伤害%d（不战斗，魂%d-对位等级%d）" % (max(0, soul - lv), soul, lv)
    if facing is None:
        return "伤害%d" % soul
    diff = getattr(ci, "power", 0) - getattr(facing, "power", 0)
    res = "击倒对方" if diff > 0 else ("平手·双方不倒" if diff == 0 else "我方被击倒")
    return "伤害%d，力量差%+d→%s" % (soul, diff, res)


def _card_fx(ci) -> str:
    """卡的效果摘要（截断）——攻击决策高度依赖效果，必须给 LLM 看到。"""
    c = getattr(ci, "card", None)
    if c is None:
        return ""
    txt = (getattr(c, "text", "") or "").replace("\n", " ")
    return txt[:70] if txt else ""


def _zone_str(player) -> str:
    cells = []
    for pos in range(5):
        ci = player.stage.get(pos)
        if ci is None:
            cells.append("%d空" % pos)
        else:
            st = {"stand": "站", "rest": "横", "reverse": "倒"}.get(
                getattr(ci, "state", ""), "?")
            fx = _card_fx(ci)
            cells.append("%d[%s%s%s]" % (pos, legal.card_brief(ci), st,
                                          ("｜" + fx) if fx else ""))
    return " ".join(cells)


def build_attack_prompt(game, player, opts) -> str:
    opp = game.other(player)

    def lv(pl):
        try:
            return pl.level_number
        except Exception:
            return len(getattr(pl, "level", []) or [])

    lines = ["## 局面",
             "回合 %d" % int(getattr(game, "turn_count", 0)),
             "我方：等级%d 时钟%d 库存%d 手牌%d 牌库%d 控室%d"
             % (lv(player), len(player.clock), len(player.stock), len(player.hand),
                len(player.deck), len(player.waiting_room)),
             "对手：等级%d 时钟%d 库存%d 手牌%d 控室%d"
             % (lv(opp), len(opp.clock), len(opp.stock), len(opp.hand),
                len(opp.waiting_room)),
             "我方舞台：" + _zone_str(player),
             "对手舞台：" + _zone_str(opp),
             "",
             "## 可选的攻击"]
    for i, o in enumerate(opts):
        econ = _attack_econ(game, player, o)
        lines.append("[%d] %s%s" % (i, legal.describe_attack(game, player, o),
                                    ("（%s）" % econ) if econ else ""))
    lines.append("")
    lines.append("请选出最有利的攻击，只输出 JSON。")
    return "\n".join(lines)


# ---------------------------------------------------------------- 采集器
class LabelingAI(AIController):
    """在关键决策点收集待标注样本；对局推进始终使用启发式动作。"""

    def __init__(self, game, player, sink: List[dict], points=("attack",),
                 max_labels: int = 0, rng: Optional[random.Random] = None):
        super().__init__(game, player)
        self.sink = sink
        self.points = tuple(points)
        self.max_labels = int(max_labels or 0)
        self.rng = rng or random.Random(0)

    def _full(self) -> bool:
        return bool(self.max_labels) and len(self.sink) >= self.max_labels

    def declare_attack(self, game, player):
        # 先取启发式决策（既用于 heur 特征，也用于推进对局）
        heur = super().declare_attack(game, player)

        if "attack" in self.points and heur is not None and not self._full():
            try:
                opts = legal.enumerate_attack(game, player)
            except Exception:
                opts = []
            if len(opts) >= 2:
                hpos = next((p for p in ALL_STAGE if player.stage.get(p) is heur[0]), -1)
                heur_key = "attack:%d:%s" % (hpos, heur[1])
                idx = next((i for i, o in enumerate(opts) if o.key == heur_key), -1)
                if idx >= 0:
                    try:
                        rec = features.record_attack_decision(
                            game, player, opts, idx, ai=self, heur_key=heur_key)
                        self.sink.append({
                            "rec": rec,
                            "prompt": build_attack_prompt(game, player, opts),
                            "keys": [o.key for o in opts],
                            "heur_key": heur_key,
                            "heur_idx": idx,
                        })
                    except Exception:
                        pass
        return heur


def run_games(cards: dict, deck_ids: List[str], n_games: int, points, max_labels: int,
              max_rounds: int = 150, seed: int = 20260910) -> Tuple[List[dict], dict]:
    """阶段1：跑对局收集待标注样本。"""
    deck = [cards[i] for i in deck_ids if i in cards]
    sink: List[dict] = []
    stat = {"a": 0, "b": 0, "draw": 0, "rounds": 0}
    for i in range(n_games):
        if max_labels and len(sink) >= max_labels:
            break
        g = Game(PlayerState("A", list(deck)), PlayerState("B", list(deck)),
                 first_player=i % 2, log=lambda m: None)
        rng = random.Random(seed + i * 7919)
        ca = LabelingAI(g, g.players[0], sink, points, max_labels, rng)
        cb = LabelingAI(g, g.players[1], sink, points, max_labels, rng)
        g.controller_p1 = ca
        g.controller_p2 = cb
        g.shuffle(g.players[0])
        g.shuffle(g.players[1])
        for pl in g.players:
            g.draw(pl, 5)
        rounds = 0
        for rounds in range(1, max_rounds + 1):
            if g.game_over():
                break
            ctrl = ca if g.turn_player is g.players[0] else cb
            g._current_controller = ctrl
            play_turn(g, ctrl)
        w = g.final_result()
        stat["draw" if w is None else ("a" if w is g.players[0] else "b")] += 1
        stat["rounds"] += rounds
    return sink, stat


# ---------------------------------------------------------------- 阶段2/3
def label_batch(client: LLMClient, items: List[dict], model: str, workers: int,
                max_tokens: int = 300, show_reasoning: bool = False) -> dict:
    """并发调 LLM 给每条样本打标；就地写回 llm_chosen / llm_reason。"""
    stats = {"ok": 0, "bad_json": 0, "out_of_range": 0, "error": 0, "agree": 0,
             "disagree": 0, "no_reasoning": 0}

    def one(it):
        try:
            ex = client.chat_ex(it["prompt"], system=ATTACK_SYSTEM, model=model,
                                max_tokens=max_tokens, json_mode=True)
        except LLMError:
            stats["error"] += 1
            return None
        if show_reasoning and not ex.get("reasoning"):
            stats["no_reasoning"] += 1
        obj = _extract_json(ex.get("content") or "")
        if not isinstance(obj, dict):
            stats["bad_json"] += 1
            return None
        try:
            ch = int(obj.get("choice"))
        except Exception:
            stats["bad_json"] += 1
            return None
        if not (0 <= ch < len(it["keys"])):
            stats["out_of_range"] += 1
            return None
        it["llm_chosen"] = ch
        it["llm_reason"] = str(obj.get("reason") or "")[:200]
        it["llm_key"] = it["keys"][ch]
        stats["ok"] += 1
        if ch == it["heur_idx"]:
            stats["agree"] += 1
        else:
            stats["disagree"] += 1
        return True

    # 用线程池并发（client.chat_ex 是同步的）
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        list(pool.map(one, items))
    return stats


def write_dataset(items: List[dict], out_dir: str, cfg: dict) -> str:
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "llm_labels.jsonl.gz")
    n = 0
    with gzip.open(path, "wt", encoding="utf-8") as fp:
        fp.write(json.dumps({"type": "match", "gid": -1, "winner": None,
                             "source": "llm_label", "config": cfg},
                            ensure_ascii=False) + "\n")
        for it in items:
            rec = it["rec"]
            if "llm_chosen" not in it:
                continue                      # 只写标注成功的样本
            rec["llm_chosen"] = it["llm_chosen"]
            rec["llm_reason"] = it.get("llm_reason", "")
            rec["llm_key"] = it.get("llm_key", "")
            rec["gid"] = n
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n += 1
    return path


# ---------------------------------------------------------------- 主流程
def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description="用 LLM 标注关键决策，产出蒸馏标签")
    ap.add_argument("--deck", default="", help="卡组（默认内置 CSM）")
    ap.add_argument("--data", default="all", choices=["csm", "full", "jp", "all"])
    ap.add_argument("--games", type=int, default=12, help="用于采集的对局数")
    ap.add_argument("--max-labels", type=int, default=400, help="最多标注多少条")
    ap.add_argument("--points", default="attack", help="标注哪些决策点（目前支持 attack）")
    ap.add_argument("--out", default="", help="输出目录")
    ap.add_argument("--model", default="deepseek-chat",
                    help="标注用模型（默认 deepseek-chat：快且便宜；换 reasoner 会带思考过程但更贵）")
    ap.add_argument("--workers", type=int, default=6, help="并发请求数")
    ap.add_argument("--max-tokens", type=int, default=300,
                    help="单条标注的输出上限；推理模型会被思考过程吃满，脚本会自动放大")
    ap.add_argument("--seed", type=int, default=20260910)
    ap.add_argument("--dry-run", action="store_true", help="只采集与打印 prompt，不调 LLM")
    args = ap.parse_args(argv)

    cards = load_cards(args.data)
    deck_ids = [c for c in resolve_deck(args.deck) if c in cards]
    if len(deck_ids) < MIN_DECK_SIZE:
        print("[错误] 卡组可用卡不足：%d/%d（试试 --data all）" % (len(deck_ids), MIN_DECK_SIZE))
        return 2
    print("[label] 卡池 %d 张；卡组 %d 张" % (len(cards), len(deck_ids)))
    print("[label] key 来源：%s" % key_source())

    t0 = time.time()
    items, stat = run_games(cards, deck_ids, args.games, args.points.split(","),
                            args.max_labels, seed=args.seed)
    print("[label] 采集 %d 条待标注样本（%d 局，%.1fs；A %d / B %d / 平 %d）"
          % (len(items), args.games, time.time() - t0, stat["a"], stat["b"], stat["draw"]))
    if not items:
        print("[label] 没有采到样本（对局里没有出现候选数 >= 2 的攻击决策？）")
        return 1
    if args.dry_run:
        print("\n--- 样例 prompt（第 1 条）---\n%s" % items[0]["prompt"])
        return 0

    try:
        client = LLMClient(model=args.model, trace_file=os.path.join(
            args.out or os.path.join(_ROOT, "train_data"), "llm_label_trace.jsonl"))
    except LLMError as e:
        print("[错误] %s" % e)
        return 2

    mt = args.max_tokens
    if "reasoner" in args.model and mt < 4000:
        mt = 4000
        print("[label] 推理模型：max_tokens 自动放大到 %d（否则思考过程会吃满输出配额、"
              "导致 content 为空、JSON 解析全失败）" % mt)
    t0 = time.time()
    stats = label_batch(client, items, args.model, args.workers, mt)
    dt = time.time() - t0
    print("[label] 标注完成：成功 %d / JSON 失败 %d / 越界 %d / 调用失败 %d（%.1fs）"
          % (stats["ok"], stats["bad_json"], stats["out_of_range"], stats["error"], dt))
    if stats["ok"]:
        div = stats["disagree"] / float(stats["ok"])
        print("[label] LLM 与启发式分歧率：%.1f%%（分歧 %d / 一致 %d）"
              % (div * 100, stats["disagree"], stats["agree"]))
    print("[label] 用量：%r" % client.usage)

    out_dir = args.out or os.path.join(_ROOT, "train_data",
                                       "llm_labels_%s" % time.strftime("%Y%m%d_%H%M%S"))
    path = write_dataset(items, out_dir, {"model": args.model, "deck": args.deck,
                                          "data": args.data, "points": args.points})
    print("[label] 数据集写入 %s（%d 条）" % (path, stats["ok"]))
    print("\n下一步：")
    print("  python tools/train_policy.py --data \"%s\" --label llm --init-dir ws "
          "--points attack --epochs 25 --out-dir ws" % out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
