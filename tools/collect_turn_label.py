# -*- coding: utf-8 -*-
"""B 路线采集器：把「当回合资源收益最大」蒸馏成标签，供线性打分器学习。

用户方案（2026-09）：固定 seed ⇒ 消掉洗牌方差；以「当回合资源收益最大化」为评价标准；
只跑一个回合。这是可行的，但必须按下面的口径实现，否则学到的是错的：

  1. **固定 seed 不够** —— AI 是确定性的，同 seed 同局面重复跑逐位相同、零新信息。
     所以把随机性来源从「洗牌」换成「**动作选择**」：固定 seed、每个局面枚举候选、
     各强制一次。`probe_turn_reward.py` 已实测该口径可用（局内配对 64-66% 高收益方胜）。
  2. **只跑一个回合** —— 标签不用打到终局，成本比终局标签低约一个量级。这是本方案
     最大的实际收益。
  3. **时计符号必须修正**（`resources.clock_as_cost(True)`）：原口径把「时钟增加」算成
     收益、血线告急时还 ×2.0，会把「主动吃伤害」标成最优（实测 +8.58 分）。
  4. **必须在「该回合 play_turn 尚未被调用」时 clone** —— `battle.play_turn` 无条件从头
     执行 stand/draw/clock/main/…，没有阶段跳入；在主阶段中途 clone 出来再跑会重复领牌。

标签：`best = argmax (本回合攻击次数, 当回合资源收益)` ——**字典序**。攻击次数放主键是
用户的策略前提（「每回合尽量满足最大攻击次数」）。注意 `probe_attack_fullness.py` 实测
默认 AI 漏打率 **0.00%**，所以这一项在多数局面是常量，它的作用更像护栏而非学习目标 ——
保留它只是保证「学出来的东西不会为了省资源而牺牲攻击」。

特征口径与推理端**完全一致**（`ai_distill.DistilledAI._encode`）：
`global_features(60) + main_candidate_features(54) = 114`。

用法：
  python tools/collect_turn_label.py --games 300 --turns 2,3,4
"""
import argparse
import gzip
import io
import json
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (ROOT, os.path.join(ROOT, "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

import selfplay as SP                                            # noqa: E402
import ws.ai as AI                                               # noqa: E402
from ws import features, legal, resources as R                   # noqa: E402
import collections                                               # noqa: E402
import ws.battle as B                                            # noqa: E402
from ws.battle import play_turn                                  # noqa: E402
from ws.game import CENTER_STAGE, Game, PlayerState              # noqa: E402
from ws.game_view import GameView                                # noqa: E402
from ws.legal import KIND_PLAY, KIND_EVENT, KIND_ACT, KIND_MOVE  # noqa: E402
from ws.simulate import clone_game, resource_snapshot            # noqa: E402

MAX_ROUNDS = 150


def _to_engine_action(p, a):
    """`legal.Action` → 引擎动作元组（分派与 `do_main_phase` 一致）。"""
    try:
        if a.kind == KIND_PLAY:
            return ("char", p.hand[a.hand_idx], a.pos)
        if a.kind == KIND_EVENT:
            return ("event", p.hand[a.hand_idx])
        if a.kind == KIND_ACT:
            ci = p.stage.get(a.pos)
            return ("act", ci, a.ab_idx) if ci is not None else None
        if a.kind == KIND_MOVE:
            return ("move", a.frm, a.to)
    except Exception:
        return None
    return None


class _ForceFirst(AI.AIController):
    """本回合第一个主阶段动作强制为指定候选，之后照常走启发式。"""

    def __init__(self, game, player, forced):
        super().__init__(game, player)
        self._forced = forced
        self._used = False

    def _pick_main_action(self):
        if not self._used and self._forced is not None:
            self._used = True
            return self._forced
        return super()._pick_main_action()


def _snap(p):
    """六资源快照（沿用 `resources` 的口径；power 折算成「场面单位」）。"""
    s = resource_snapshot(p)[:12]
    return {"clock": s[0], "level": s[1], "field": s[2] + s[3] + s[4] / 2500.0,
            "hand": s[6], "stock": s[7], "deck": s[8]}


def _gaincost(before, after):
    gains, costs = {}, {}
    for k in before:
        v = after[k] - before[k]
        key = {"clock": R.CLOCK, "level": R.LEVEL, "field": R.FIELD,
               "hand": R.HAND, "stock": R.STOCK, "deck": R.DECK}[k]
        if v > 0:
            gains[key] = gains.get(key, 0.0) + v
        elif v < 0:
            costs[key] = costs.get(key, 0.0) + (-v)
    return gains, costs


# 主阶段结束 / 攻击阶段开始那一刻的前排情况 —— 用户前提「前排尽量站满人」的测量点。
# `battle.play_turn` 在模块内直接调用 `_attack_phase`，patch 模块属性即可生效。
DIAG = collections.Counter()
_CTX = {"on": False, "n": None, "stand": None}
_ORIG_ATK = B._attack_phase


def _patched_attack_phase(game, p, controller):
    if _CTX["on"]:
        _CTX["n"] = sum(1 for pos in CENTER_STAGE if p.stage[pos] is not None)
        _CTX["stand"] = sum(1 for pos in CENTER_STAGE
                            if p.stage[pos] is not None and p.stage[pos].state == "stand")
    return _ORIG_ATK(game, p, controller)


B._attack_phase = _patched_attack_phase


def _new_game(cfg, gid, first):
    rng = random.Random((int(cfg["seed"]) * 1000003 + int(gid) * 7919) & 0x7FFFFFFF)
    g = Game(PlayerState("A", list(SP._CTX["deck_a"])), PlayerState("B", list(SP._CTX["deck_b"])),
             first_player=first, log=lambda m: None,
             rng=random.Random(rng.getrandbits(30)))
    g.shuffle(g.players[0])
    g.shuffle(g.players[1])
    g.controller_p1 = AI.AIController(g, g.players[0])
    g.controller_p2 = AI.AIController(g, g.players[1])
    for pl in g.players:
        g.draw(pl, 5)
    return g


def _sample(g, me, maxc, gid, first, sink):
    """在「我方该回合主阶段入口」枚举候选，各强制一次，采当回合资源收益。"""
    try:
        acts = legal.enumerate_main(g, me)
    except Exception:
        return 0
    if len(acts) < 2:
        return 0
    acts = acts[:maxc]
    heur_ai = AI.AIController(g, me)
    gvec = [round(float(x), 6) for x in features.global_features(g, me)]
    rec = {"g": gvec, "cands": [], "v": [], "atk": [], "kind": [],
           "front": [], "fstand": [],
           "gid": gid, "first": first, "turn": int(getattr(g, "turn_count", 0))}
    for act in acts:
        try:
            rec["cands"].append(
                [round(float(x), 6)
                 for x in features.main_candidate_features(g, me, act, ai=heur_ai,
                                                           heur_key=None)])
        except Exception:
            return 0
        rec["kind"].append(str(act.kind))
        g2 = clone_game(g)
        g2.controller_p1 = AI.AIController(g2, g2.players[0])
        g2.controller_p2 = AI.AIController(g2, g2.players[1])
        m2 = g2.players[0] if g2.players[0].name == me.name else g2.players[1]
        fc = _ForceFirst(g2, m2, _to_engine_action(m2, act))
        g2._current_controller = fc
        if g2.turn_player is g2.players[0]:
            g2.controller_p1 = fc
        else:
            g2.controller_p2 = fc
        _CTX["on"], _CTX["n"], _CTX["stand"] = True, None, None
        before = _snap(m2)
        try:
            play_turn(g2, fc)
        except Exception:
            rec["cands"].pop()
            rec["kind"].pop()
            continue
        gains, costs = _gaincost(before, _snap(m2))
        v = R.action_value(gains, costs, GameView(g2, m2), is_conversion=True)
        rec["v"].append(round(float(v), 4))
        rec["atk"].append(int(getattr(m2, "_attacks_this_turn", 0) or 0))
        _CTX["on"] = False
        rec["front"].append(int(_CTX["n"]) if _CTX["n"] is not None else -1)
        rec["fstand"].append(int(_CTX["stand"]) if _CTX["stand"] is not None else -1)
    if len(rec["v"]) < 2:
        return 0
    # 标签 = 字典序：先「主阶段结束时前排人数」（用户前提：前排尽量站满），再「当回合资源收益」。
    # -1（该候选在攻击阶段前就结束了对局）天然最小，不会中标。
    rec["best"] = max(range(len(rec["v"])),
                      key=lambda i: (rec["front"][i], rec["v"][i]))
    # 启发式在同一局面会选什么（离线一致率诊断用；在 clone 上算，不动原局面）
    try:
        gh = clone_game(g)
        ha = AI.AIController(gh, gh.players[0] if gh.players[0].name == me.name
                             else gh.players[1])
        hk = SP.RecordingAI._key_of_main(ha.player, ha._pick_main_action())
        rec["heur"] = next((i for i, a in enumerate(acts) if a.key == hk), -1)
    except Exception:
        rec["heur"] = -1
    if rec.get("heur", -1) >= 0:
        DIAG["决策点"] += 1
        DIAG["与资源最优一致"] += 1 if rec["heur"] == rec["best"] else 0
        _mf = max(rec["front"])
        _hf = rec["front"][rec["heur"]]
        if _hf < _mf:
            DIAG["启发式前排不满"] += 1
            DIAG["  └ 差 %d 人" % min(2, _mf - _hf)] += 1
        else:
            DIAG["启发式前排已满/并列最优"] += 1
    DIAG["候选前排人数合计"] += sum(x for x in rec["front"] if x >= 0)
    DIAG["候选数"] += len(rec["front"])
    DIAG["前排满(3)的候选"] += sum(1 for x in rec["front"] if x == 3)
    sink.write((json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8"))
    return 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--games", type=int, default=300)
    ap.add_argument("--turns", default="2,3,4", help="在我方第几回合采样（逗号分隔）")
    ap.add_argument("--max-cands", type=int, default=6)
    ap.add_argument("--seed", type=int, default=20260910)
    ap.add_argument("--out", default="train_data/turn_v1/shard_00.jsonl.gz")
    a = ap.parse_args()
    turns = set(int(x) for x in str(a.turns).split(",") if x.strip())

    class _A:
        pass

    c = _A()
    c.a = c.b = "ai"
    c.data, c.deck, c.a_deck, c.b_deck = "csm", "", "", ""
    c.seed, c.max_rounds = a.seed, MAX_ROUNDS
    c.balanced_start, c.record_rate, c.record_side = True, 1.0, "both"
    cfg = SP._build_cfg(c)
    SP._init_worker(cfg)

    R.clock_as_cost(True)          # 标签口径：时计 = 代价
    R.deck_as_compression(True)    # 卡组：取消张数计分，改按 CX 压缩率
    out_path = os.path.join(ROOT, a.out)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    n_pt = 0
    with gzip.open(out_path, "wb", compresslevel=6) as sink:
        for gid in range(a.games):
            first = gid % 2
            try:
                g = _new_game(cfg, gid, first)
                me = g.players[0]
                guard = 0
                while not g.game_over() and guard < MAX_ROUNDS:
                    guard += 1
                    tc = int(getattr(g, "turn_count", 0))
                    if g.turn_player is me and tc in turns:
                        n_pt += _sample(g, me, a.max_cands, gid, first, sink)
                    ctrl = AI.AIController(g, g.turn_player)
                    g._current_controller = ctrl
                    play_turn(g, ctrl)
            except Exception as e:
                print("  gid %d 异常：%s: %s" % (gid, type(e).__name__, e), flush=True)
            if (gid + 1) % 25 == 0:
                sink.flush()          # 让文件可观测（gzip 默认积到 8KB 才落盘）
                print("  %d/%d 局，决策点 %d（%.1f KB）"
                      % (gid + 1, a.games, n_pt, os.path.getsize(out_path) / 1024.0),
                      flush=True)
    kb = os.path.getsize(out_path) / 1024.0
    print("\n完成：%d 个决策点 → %s（%.1f KB）" % (n_pt, a.out, kb))
    print("口径：时计=代价；标签 = argmax(前排人数, 当回合资源收益)；特征 60+54=114")
    n = DIAG["决策点"]
    if n:
        print("\n=== 诊断：启发式 vs 「前排站满 + 资源收益」 ===")
        print("  与资源最优一致：%d/%d = %.1f%%"
              % (DIAG["与资源最优一致"], n, 100.0 * DIAG["与资源最优一致"] / n))
        print("  启发式让前排少站人：%d/%d = %.1f%%"
              % (DIAG["启发式前排不满"], n, 100.0 * DIAG["启发式前排不满"] / n))
        for i in (1, 2):
            if DIAG["  └ 差 %d 人" % i]:
                print("    └ 少站 %d 人：%d" % (i, DIAG["  └ 差 %d 人" % i]))
        if DIAG["候选数"]:
            print("  候选平均前排人数：%.2f｜前排满(3) 的候选占比：%.1f%%"
                  % (DIAG["候选前排人数合计"] / DIAG["候选数"],
                     100.0 * DIAG["前排满(3)的候选"] / DIAG["候选数"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
