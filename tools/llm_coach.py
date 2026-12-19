# -*- coding: utf-8 -*-
"""LLM 教练：让 DeepSeek 读实战对局日志，给出 ai_profiles 的具体数值调整，
并自动跑 A/B 对照实验验证「改完是不是真的更强」。

闭环：
  1. 用当前 profile 跑 N 局自对弈，收集可读对局日志（Game 的 log 回调）；
  2. 组 prompt（卡表 + 当前 profile + 关键日志）→ DeepSeek（JSON 输出）；
  3. 解析修改 → 写出新 profile（不覆盖原文件）；
  4. 调 tools/selfplay.py 跑 A/B：新 profile vs 原 profile（交替先手）；
  5. 报告胜率与 95% 置信区间，给出是否采纳的建议。

用法：
  # 只看 prompt（不花 token，便于检查素材质量）
  python tools/llm_coach.py --deck 8风少钱.txt --profile 8风少钱.txt --dry-run

  # 完整回路：分析 4 局 → 改 profile → 跑 300 局对照
  python tools/llm_coach.py --deck 8风少钱.txt --profile 8风少钱.txt \
      --games 4 --matches 300 --workers 8

  # 用 LLM 修正已有 profile 并评估（不改原文件）
  python tools/llm_coach.py --profile 测试.txt --games 3 --matches 200
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import random
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from ws.parser import (MacroLibrary, parse_card_data, parse_deck_file,
                       load_all_card_data)
from ws.game import Game, PlayerState
from ws.battle import play_turn
from ws.ai import AIController
from ws.ai_profile import AIProfile, profile_dir, PRIORITY_KEYS, PRIORITY_LABELS
from ws.ai_params import param_table_text
from ws.ai_rules import make_rule

from llm_client import LLMClient, LLMError, key_source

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

# 日志只保留有决策意义的行（去掉逐张移动等噪音，控制 prompt 体积）
_LOG_KEYS = ("[出场]", "[攻击]", "[高潮]", "[伤害]", "[反击]", "[效果]", "[能力]",
             "[再演]", "[触发]", "[移动]", "[升级]", "[刷新]", "[胜负]", "[通知]")


# ---------------------------------------------------------------- 素材
def load_cards(data: str = "all") -> dict:
    """卡池：csm=CSM 单系列；full=CyberWS 全卡池；jp=官网日文池；all=全部（默认）。

    coach 默认 all —— 用户的卡组（如 decks/8风少钱.txt 的 GFL 系列）只存在于 jp 卡池。
    """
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


def resolve_deck(name: str) -> Tuple[List[str], str]:
    """卡组名 -> (卡 ID 列表, 显示名)。默认用内置 CSM 卡组。"""
    if not name:
        ids = parse_deck_file(CSM_DECK) if os.path.isfile(CSM_DECK) else []
        return ids, "AI_CSM.txt（内置）"
    for cand in (name, os.path.join(_ROOT, "decks", name),
                 os.path.join(_ROOT, "decks", name + ".txt")):
        if os.path.isfile(cand):
            return parse_deck_file(cand), os.path.basename(cand)
    raise FileNotFoundError("找不到卡组：%s" % name)


def load_profile(name: str) -> Tuple[AIProfile, str]:
    path = name if os.path.isfile(name) else os.path.join(profile_dir(), name)
    if not os.path.isfile(path) and not path.endswith(".txt"):
        path += ".txt"
    if not os.path.isfile(path):
        raise FileNotFoundError("找不到 AI 配置：%s" % name)
    if hasattr(AIProfile, "load"):
        prof = AIProfile.load(path)
    else:
        with open(path, "r", encoding="utf-8") as fp:
            prof = AIProfile.from_txt(fp.read())
    return prof, path


def collect_games(cards: dict, deck_ids: List[str], profile: AIProfile,
                  n_games: int, max_rounds: int = 150,
                  seed: int = 20260910) -> Tuple[List[List[str]], dict]:
    """用给定 profile 跑自对弈，返回（每局的关键日志行, 统计）。"""
    deck = [cards[i] for i in deck_ids if i in cards]
    logs: List[List[str]] = []
    stat = {"a": 0, "b": 0, "draw": 0, "rounds": 0}

    for i in range(n_games):
        lines: List[str] = []
        g = Game(PlayerState("A", list(deck)), PlayerState("B", list(deck)),
                 first_player=i % 2, log=lines.append)
        ca = AIController(g, g.players[0])
        cb = AIController(g, g.players[1])
        try:
            ca.load_profile(profile, cards)
            cb.load_profile(profile, cards)
        except Exception:
            pass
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
        key_lines = [ln for ln in lines if any(k in ln for k in _LOG_KEYS)]
        logs.append(key_lines)
    return logs, stat


def deck_table(cards: dict, deck_ids: List[str]) -> str:
    """卡组卡表（紧凑文本，供 LLM 阅读）。"""
    seen: Dict[str, int] = {}
    for cid in deck_ids:
        seen[cid] = seen.get(cid, 0) + 1
    rows = []
    for cid, n in sorted(seen.items()):
        c = cards.get(cid)
        if c is None:
            rows.append("%-16s x%d  （本地无卡数据）" % (cid, n))
            continue
        kind = "角色" if c.is_character else ("事件" if c.is_event else "高潮")
        stats = "L%d C%d P%d S%d" % (c.level, c.cost, c.power, c.soul) \
            if c.is_character else "L%d C%d" % (c.level, c.cost)
        txt = (c.text or "").replace("\n", " ")[:110]
        rows.append("%-16s x%d %s %s %s%s%s"
                    % (cid, n, kind, stats, c.name,
                       (" 连携[%s]" % c.combo) if c.combo else "",
                       ("  " + txt) if txt else ""))
    return "\n".join(rows)


# ---------------------------------------------------------------- prompt
SYSTEM_PROMPT = """你是《黑白双翼（Weiss Schwarz）》卡牌对战的 AI 策略教练。

你面前是一套启发式 AI 的策略配置文件（ai_profiles/*.txt），它通过「卡牌优先级」影响 AI 的出牌、攻击、保留、时计、再演等决策。你的任务：根据实战对局日志，找出配置中的问题，给出**具体的数值调整**。

配置格式（优先级键取值 0-100，50 = 中性）：
  play   出牌   attack 攻击   keep   保留（留在手里不轻易用）
  back   后排（放到后列）      front  放置前排    center 前列中央
  act    起效果  clock  时计（放到时钟区）          encore 再演

WS 规则要点（用于判断策略优劣）：
- 目标：先把对手等级推到 4 即获胜。伤害通过攻击时的魂（S）结算，翻到高潮卡则伤害取消。
- 费用来自库存（stock），攻击命中/触发可积累；库存是资源，不该无谓消耗。
- 高潮卡（CX）每回合高潮阶段可放 1 张，能触发「连携」角色效果；放错时机等于浪费。
- 后排（3/4 号位）角色通常用于应援/集中等起效果，不该占前排攻击位。
- 角色被击倒会进休息室，可用再演（3 费）救回，但费效比要权衡。
- 时钟阶段放牌到时钟区能换手牌，但时钟堆到 7 张会升级（等级越高越接近败北）。

输出要求：**只输出一个 JSON 对象**，不要任何解释文字。格式：
{
  "params": {
    "phase_main": {"keep_hand": 2, "play_min_value": 10},
    "phase_attack": {"aggression": 130},
    "battle_counter": {"counter_margin": 1500}
  },
  "card_prios": {"<卡ID>": {"play": 70, "attack": 80}},
  "phase_strategy": {"main": "文字说明（可选）"},
  "reasoning": ["针对日志中的具体现象说明为什么这样调"]
}

【最重要：params 是可执行参数】引擎会直接按 params 改变 AI 行为，这是最有效的杠杆。
作用域分组：global / phase_main / phase_clock / phase_attack / phase_climax /
phase_encore / battle_counter / battle_declaration，以及 level0..level3。
完整参数表（名称、默认值、取值范围、含义）见用户消息末尾的「可执行策略参数表」。
只写你要改的参数，没写的保持默认（默认值 = 当前 AI 行为）；写错名字的键会被忽略。

约束：
- 数值必须落在参数表标注的范围内；卡 ID 必须来自给定的卡表。
- card_prios 的优先级键取值 0-100（50 = 中性）。
- phase_strategy / level_strategy / clock_strategy 只是说明文字，引擎不读取；
  少数中文表达（如「手牌保留 2 张」）会被解析成参数，但请优先用 params 表达。
- reasoning 要引用日志里的具体现象（哪张卡、什么局面）。
- 请全程用**中文**思考与输出（包括 reasoning / 思考过程），不要用英文推理。"""


def build_prompt(cards: dict, deck_ids: List[str], deck_name: str,
                 profile: AIProfile, profile_txt: str,
                 logs: List[List[str]], log_tail: int = 260) -> str:
    parts = []
    parts.append("## 卡组（%s，共 %d 张）\n%s"
                 % (deck_name, len(deck_ids), deck_table(cards, deck_ids)))
    parts.append("## 当前策略配置（%s）\n%s" % (profile.name, profile_txt))

    parts.append("## 实战对局日志（%d 局，均为同一套配置的镜像对局）" % len(logs))
    for i, lines in enumerate(logs, 1):
        tail = lines[-log_tail:] if len(lines) > log_tail else lines
        parts.append("### 第 %d 局（共 %d 行，取末 %d 行）\n%s"
                     % (i, len(lines), len(tail), "\n".join(tail)))

    parts.append("## 可执行策略参数表（写在 params 里、名称正确的键会被引擎直接执行）\n"
                 "作用域分组：global / phase_main / phase_clock / phase_attack / "
                 "phase_climax / phase_encore / battle_counter / battle_declaration / "
                 "level0..level3\n" + param_table_text())
    parts.append("## 通用卡规则（写进 rules 里会被引擎执行）\n"
                 "规则按「卡的属性」命中卡牌；你追加的规则会接在现有规则**之后**，"
                 "因此优先级更高，可用来覆盖基础策略。\n"
                 "格式：[{\"name\": \"规则名\", \"when\": \"type=climax\", "
                 "\"set\": \"keep:85, clock:5\"}]\n"
                 "可用属性：level cost power soul type color backup brainstorm "
                 "search support；运算符 = == != >= <= > <\n"
                 "set 的键：play attack keep back front center act clock encore（0-100）")
    parts.append("请分析上述对局中暴露的策略问题，输出 JSON 调整建议。")
    return "\n\n".join(parts)


# ---------------------------------------------------------------- 应用修改
def apply_llm_edits(old: AIProfile, edits: dict, new_name: str) -> AIProfile:
    """把 LLM 的 JSON 修改应用到一个新 profile 上（不改动原对象）。"""
    new = AIProfile(name=new_name, deck_name=old.deck_name)
    new.card_prios = copy.deepcopy(old.card_prios)
    new.level_strategy = dict(old.level_strategy)
    new.phase_strategy = dict(old.phase_strategy)
    new.battle_strategy = dict(old.battle_strategy)
    new.combos = copy.deepcopy(old.combos)
    new.clock_strategy = old.clock_strategy
    if hasattr(old, "strategy_cards"):
        new.strategy_cards = copy.deepcopy(old.strategy_cards)
    if hasattr(old, "strategy_default"):
        new.strategy_default = dict(old.strategy_default)

    # 继承原配置的可执行参数与通用卡规则，再叠加这次 LLM 给出的调整
    new.params = old.params.copy()
    new.rules = old.rules.copy()
    applied = {"cards": 0, "keys": 0, "levels": 0, "phases": 0, "battles": 0,
               "clock": 0, "params": 0, "rules": 0, "skipped": []}

    # 可执行策略参数：引擎会真正执行，这是教练最有效的杠杆
    for scope, kv in (edits.get("params") or {}).items():
        if not isinstance(kv, dict):
            continue
        for k, v in kv.items():
            if new.params.set(str(scope), str(k), v):
                applied["params"] += 1
            else:
                applied["skipped"].append("无效参数 %s.%s" % (scope, k))

    # 通用卡规则：追加在现有规则之后 => 优先级最高，可覆盖基础层策略
    for item in (edits.get("rules") or []):
        if not isinstance(item, dict):
            continue
        r = make_rule(str(item.get("name", "llm_rule")),
                      str(item.get("when", "")), str(item.get("set", "")))
        if r is not None:
            new.rules.rules.append(r)
            applied["rules"] += 1
        else:
            applied["skipped"].append("无效规则 %s" % item.get("name"))

    for cid, kv in (edits.get("card_prios") or {}).items():
        if not isinstance(kv, dict):
            continue
        cur = new.card_prios.setdefault(str(cid), {})
        ok = False
        for k, v in kv.items():
            if k not in PRIORITY_KEYS:
                applied["skipped"].append("未知优先级键 %s" % k)
                continue
            try:
                iv = max(0, min(100, int(v)))
            except Exception:
                applied["skipped"].append("%s.%s 非整数" % (cid, k))
                continue
            cur[k] = iv
            applied["keys"] += 1
            ok = True
        if ok:
            applied["cards"] += 1

    for lv, txt in (edits.get("level_strategy") or {}).items():
        if isinstance(txt, str) and txt.strip():
            new.level_strategy[str(lv)] = txt.strip()
            applied["levels"] += 1
    for ph, txt in (edits.get("phase_strategy") or {}).items():
        if isinstance(txt, str) and txt.strip():
            new.phase_strategy[str(ph)] = txt.strip()
            applied["phases"] += 1
    for bt, txt in (edits.get("battle_strategy") or {}).items():
        if isinstance(txt, str) and txt.strip():
            new.battle_strategy[str(bt)] = txt.strip()
            applied["battles"] += 1
    if isinstance(edits.get("clock_strategy"), str) and edits["clock_strategy"].strip():
        new.clock_strategy = edits["clock_strategy"].strip()
        applied["clock"] = 1

    new._applied = applied
    return new


def save_profile(prof: AIProfile, name: str) -> str:
    path = os.path.join(profile_dir(), name if name.endswith(".txt") else name + ".txt")
    if hasattr(prof, "save"):
        prof.save(path)
    else:
        with open(path, "w", encoding="utf-8") as fp:
            fp.write(prof.to_txt())
    return path


# ---------------------------------------------------------------- 评估
def run_ab(a_spec: str, b_spec: str, matches: int, workers: int,
           deck: str, seed: int = 20260910, data: str = "all") -> Optional[dict]:
    """调用 tools/selfplay.py 跑 A/B 对照，返回 summary dict。"""
    out_dir = os.path.join(_ROOT, "train_data", "coach_eval_%s" % time.strftime("%H%M%S"))
    cmd = [sys.executable, os.path.join(_HERE, "selfplay.py"),
           "--matches", str(matches), "--workers", str(workers),
           "--a", a_spec, "--b", b_spec, "--balanced-start",
           "--data", data,
           "--seed", str(seed), "--out", out_dir]
    if deck:
        cmd += ["--deck", deck]
    print("[coach] 评估命令：%s" % " ".join(cmd[-8:]))
    r = subprocess.run(cmd, cwd=_ROOT, capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    if r.returncode != 0:
        print("[coach] 评估失败：\n%s" % (r.stderr or r.stdout or "")[-1500:])
        return None
    sp = os.path.join(out_dir, "summary.json")
    if not os.path.isfile(sp):
        print("[coach] 未找到 summary.json；stdout 尾部：\n%s" % (r.stdout or "")[-800:])
        return None
    with open(sp, "r", encoding="utf-8") as fp:
        return json.load(fp)


# ---------------------------------------------------------------- 主流程
def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description="LLM 教练：分析对局 → 调整 ai_profiles → A/B 验证")
    ap.add_argument("--profile", default="8风少钱.txt", help="ai_profiles 下的文件名")
    ap.add_argument("--deck", default="", help="卡组文件（默认内置 CSM）")
    ap.add_argument("--games", type=int, default=4, help="用于分析的对局数")
    ap.add_argument("--matches", type=int, default=300, help="A/B 评估对局数")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--model", default="deepseek-reasoner",
                    help="推理模型会返回思考过程(reasoning_content)；deepseek-chat 不返回")
    ap.add_argument("--max-tokens", type=int, default=8000,
                    help="思考过程会占用 completion tokens，故默认放宽到 8000")
    ap.add_argument("--dry-run", action="store_true", help="只生成 prompt，不调 LLM")
    ap.add_argument("--prompt-out", default="", help="prompt 落盘路径")
    ap.add_argument("--name", default="", help="新 profile 名（默认 <原名>_llm）")
    ap.add_argument("--no-eval", action="store_true", help="不跑 A/B 评估")
    ap.add_argument("--log-tail", type=int, default=260, help="每局日志保留尾部行数")
    ap.add_argument("--data", default="all", choices=["csm", "full", "jp", "all"],
                    help="卡池（默认 all：含官网日文池与二级系列如 GFL）")
    ap.add_argument("--seed", type=int, default=20260910)
    args = ap.parse_args(argv)

    cards = load_cards(args.data)
    deck_ids, deck_name = resolve_deck(args.deck)
    deck_ids = [c for c in deck_ids if c in cards]
    if len(deck_ids) < 40:
        print("[错误] 卡组可用卡不足：%d/50" % len(deck_ids))
        return 2
    prof, prof_path = load_profile(args.profile)
    print("[coach] 卡组 %s（%d 张）；配置 %s" % (deck_name, len(deck_ids), prof_path))
    print("[coach] key 来源：%s" % key_source())

    print("[coach] 跑 %d 局收集日志…" % args.games)
    logs, stat = collect_games(cards, deck_ids, prof, args.games, seed=args.seed)
    print("[coach] 对局统计：A 胜 %d / B 胜 %d / 平 %d，平均回合 %.1f"
          % (stat["a"], stat["b"], stat["draw"], stat["rounds"] / max(args.games, 1)))

    prompt = build_prompt(cards, deck_ids, deck_name, prof, prof.to_txt(), logs,
                          log_tail=args.log_tail)
    print("[coach] prompt 长度 %d 字符（约 %d tokens）" % (len(prompt), len(prompt) // 2))

    if args.dry_run or args.prompt_out:
        outp = args.prompt_out or os.path.join(_ROOT, "train_data", "coach_prompt.txt")
        os.makedirs(os.path.dirname(outp), exist_ok=True)
        with open(outp, "w", encoding="utf-8") as fp:
            fp.write(prompt)
        print("[coach] prompt 已写入 %s" % outp)
        if args.dry_run:
            return 0

    try:
        client = LLMClient(model=args.model)
    except LLMError as e:
        print("[错误] %s" % e)
        return 2

    print("[coach] 调用 %s…" % args.model)
    edits = client.chat_json(prompt, system=SYSTEM_PROMPT, max_tokens=args.max_tokens)
    reasoning = client.last_reasoning or ""
    # 思考过程（reasoning_content）：打印 + 落盘，便于审计教练的推理依据
    if reasoning:
        print("\n--- LLM 思考过程（前 1500 字，完整版见 trace 文件）---")
        print(reasoning[:1500])
        print("--- 思考过程结束 ---\n")
    else:
        print("[coach] 该模型未返回思考过程（reasoning_content 为空）；"
              "如需思考过程请用 --model deepseek-reasoner / deepseek-v4-pro")
    try:
        trace_path = os.path.join(_ROOT, "train_data",
                                  "coach_trace_%s.md" % time.strftime("%Y%m%d_%H%M%S"))
        os.makedirs(os.path.dirname(trace_path), exist_ok=True)
        with open(trace_path, "w", encoding="utf-8") as fp:
            fp.write("# LLM 教练思考过程\n\n")
            fp.write("- 模型：%s\n- 配置文件：%s\n- 卡组：%s（%d 张）\n- prompt：%d 字符\n- 用量：%s\n\n"
                     % (args.model, args.profile, deck_name, len(deck_ids),
                        len(prompt), client.usage))
            fp.write("## 思考过程（reasoning_content）\n\n%s\n\n"
                     % (reasoning or "（该模型未返回思考过程）"))
            fp.write("## 输出\n\n```json\n%s\n```\n"
                     % json.dumps(edits, ensure_ascii=False, indent=2))
        print("[coach] 思考过程与输出已写入 %s" % trace_path)
    except Exception as e:
        print("[coach] trace 落盘失败：%s" % e)
    if not isinstance(edits, dict):
        print("[coach] LLM 未返回可用 JSON，放弃本轮")
        return 1
    print("[coach] 用量：%r" % client.usage)

    new_name = args.name or (os.path.splitext(os.path.basename(prof_path))[0] + "_llm")
    new_prof = apply_llm_edits(prof, edits, new_name)
    applied = getattr(new_prof, "_applied", {})
    print("[coach] 应用修改：可执行参数 %d 个 / 卡 %d 张 / 键 %d 个 / 等级 %d / 阶段 %d / 战斗 %d / 时钟 %d"
          % (applied.get("params", 0), applied.get("cards", 0), applied.get("keys", 0),
             applied.get("levels", 0), applied.get("phases", 0),
             applied.get("battles", 0), applied.get("clock", 0)))
    for r in (edits.get("reasoning") or [])[:8]:
        print("   · %s" % str(r)[:160])
    if applied.get("skipped"):
        print("   （忽略 %d 项：%s）" % (len(applied["skipped"]),
                                        "; ".join(applied["skipped"][:4])))

    new_path = save_profile(new_prof, new_name)
    print("[coach] 新配置写入 %s" % new_path)

    if args.no_eval:
        return 0
    if applied.get("keys", 0) == 0 and applied.get("levels", 0) == 0 \
            and applied.get("phases", 0) == 0 and applied.get("clock", 0) == 0 \
            and applied.get("params", 0) == 0:
        print("[coach] 没有实际改动，跳过评估")
        return 0

    old_name = os.path.basename(prof_path)
    summary = run_ab("profile:%s" % new_name, "profile:%s" % old_name,
                     args.matches, args.workers, args.deck, seed=args.seed,
                     data=args.data)
    if not summary:
        return 1
    wr = summary.get("a_winrate", 0.0)
    lo, hi = (summary.get("a_winrate_ci95") or [0, 0])[:2]
    print("\n=== 教练效果（%d 局，交替先手）===" % summary.get("matches", 0))
    print("新配置 胜 %d（%.1f%%，95%% CI [%.1f%%, %.1f%%]）  "
          "原配置 胜 %d  平 %d  异常 %d"
          % (summary.get("a_wins", 0), wr * 100, lo * 100, hi * 100,
             summary.get("b_wins", 0), summary.get("draws", 0),
             summary.get("errors", 0)))
    verdict = ("建议采纳（显著优于原配置）" if lo > 0.5 else
               "不建议采纳（显著劣于原配置）" if hi < 0.5 else
               "无显著差异（置信区间跨 50%，需更多对局或换素材）")
    print("结论：%s" % verdict)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
