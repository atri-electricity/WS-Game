# -*- coding: utf-8 -*-
"""复原分歧率（用户 2026-09-26 要求）：

> 「记录层最好记录对局的完整信息……方便具体还原场景，**改进后再用 AI 复原策略分歧率
>   能不能下降**」

做法：读 `train_data/ai_shadow.jsonl`（每行含 `full_state` 完整局面）⇒ 用**当前** AI 代码
在**同一局面**上重跑该决策点 ⇒ 与记录里的玩家选择对比 ⇒ 给出

  * **旧分歧率**（记录当时的 AI vs 玩家）
  * **新分歧率**（当前代码 vs 玩家）
  * **变化**（下降了多少）＋ 按决策类型分解 ＋ 仍未收敛的样例

覆盖范围（诚实标注）：`choose_cards`（用重建局面 + 记录里的提示与候选重跑）与
`main`（用重建局面的手牌 × 5 位置重算最优出牌）。`ask_yes_no` / `choose_option` /
`declare_attack` 需要当时的 `ctx`（效果上下文）或战斗上下文，记录里没有 ⇒ **不覆盖**，
在报告里单独列出条数，不混入分歧率。
"""
import argparse
import io
import json
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DEFAULT_PATH = os.path.join(ROOT, "train_data", "ai_shadow.jsonl")
POOL = "full"
DECK = "8风少钱.txt"


def _load_rows(path):
    rows = []
    if not os.path.exists(path):
        return rows
    for ln in io.open(path, "r", encoding="utf-8", errors="replace"):
        ln = ln.strip()
        if ln:
            try:
                rows.append(json.loads(ln))
            except Exception:
                pass
    return rows


def _rebuild(fs, cards, Game, PlayerState, CI):
    """用 `full_state` 重建一局（只填能填的：区域卡 + 等级计数 + 回合数）。"""
    g = Game(PlayerState("玩家", []), PlayerState("AI-1", []), first_player=0,
             log=lambda m: None, rng=random.Random(1))
    me, opp = g.players[0], g.players[1]
    for tag, pl in (("my", me), ("opp", opp)):
        d = fs.get(tag) or {}
        for zone in ("hand", "waiting_room", "clock", "level", "stock",
                     "memory", "climax_area", "deck"):
            out = []
            for cid in (d.get(zone) or []):
                if cid in cards:
                    ci = CI(cards[cid], pl)
                    ci.zone = zone
                    out.append(ci)
            setattr(pl, zone, out)
        pl.stage = {k: None for k in range(5)}
        for pos_s, val in (d.get("stage") or {}).items():
            try:
                pos = int(pos_s)
            except Exception:
                continue
            cid = val[0] if isinstance(val, list) and val else None
            if cid in cards:
                ci = CI(cards[cid], pl)
                ci.zone = "stage"
                ci.state = (val[1] if isinstance(val, list) and len(val) > 1 else "stand")
                pl.stage[pos] = ci
    try:
        g.turn_count = int(fs.get("turn", 0) or 0)
    except Exception:
        pass
    return g, me


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="用完整局面复原分歧率（改进前后对比）")
    ap.add_argument("--path", default=DEFAULT_PATH)
    ap.add_argument("--out", default=os.path.join(ROOT, "AI_DIVERGENCE_REPLAY.md"))
    ap.add_argument("--top", type=int, default=12)
    ap.add_argument("--off", default="",
                    help="逗号分隔的开关名，用于逐项关掉的 A/B 诊断")
    ap.add_argument("--quiet", action="store_true", help="只打印对照表")
    args = ap.parse_args(argv)

    rows = _load_rows(args.path)
    with_fs = [r for r in rows if r.get("full_state")]
    if not getattr(args, "quiet", False):
        print("读了 %d 条记录：%s" % (len(rows), args.path))
        print("其中含完整局面（可复原）：%d 条" % len(with_fs))
    if not with_fs:
        print("（还没有带完整局面的记录 —— 重启用新版客户端打一局即可积累）")
        return 0

    import selfplay as SP
    cfg = SP._build_cfg(type("C", (), {
        "a": "ai", "b": "ai", "data": POOL, "deck": DECK,
        "a_deck": DECK, "b_deck": DECK, "seed": 1,
        "max_rounds": 6, "balanced_start": True, "record_rate": 1.0,
        "record_side": "both"})())
    SP._init_worker(cfg)
    cards = SP._CTX["cards"]
    from ws.game import Game, PlayerState, CardInstance as _CI

    # 名字 → 卡号（候选兜底用；同名取第一张）
    _NAME2ID = {}
    for _cid, _cc in cards.items():
        _nmx = str(getattr(_cc, "name", "") or "")
        if _nmx and _nmx not in _NAME2ID:
            _NAME2ID[_nmx] = _cid

    covered = {"choose_cards": [0, 0, 0], "main": [0, 0, 0],
               "ask_yes_no": [0, 0, 0]}   # [n, old_diff, new_diff]
    skipped = {}
    samples = []
    for r in with_fs:
        kind = r.get("kind")
        if kind not in covered:
            skipped[kind] = skipped.get(kind, 0) + 1
            continue
        fs = r["full_state"]
        try:
            g, me = _rebuild(fs, cards, Game, PlayerState, _CI)
        except Exception:
            skipped[kind] = skipped.get(kind, 0) + 1
            continue
        ai = SP._make_controller("ai", g, me, random.Random(1), None, cards, False)
        ai.game, ai.player = g, me
        for _sw in [x.strip() for x in str(args.off or "").split(",") if x.strip()]:
            try:
                setattr(ai, _sw, False)
            except Exception:
                pass
        old_diff = (not r.get("agree"))
        new_pick = None
        try:
            if kind == "choose_cards":
                names = set(r.get("cands") or [])
                # **候选要从所有区域找**：检索/回收的来源是牌库或休息室，不是手牌
                # （原先只查手牌 ⇒ 候选池错位 ⇒ 分歧率被凭空推高）。
                _all = []
                opp = g.players[1] if me is g.players[0] else g.players[0]
                for _pl in (me, opp):
                    for _z in ("hand", "deck", "waiting_room", "clock", "level",
                               "stock", "memory", "climax_area"):
                        _all.extend(list(getattr(_pl, _z, None) or []))
                    _all.extend([x for x in (getattr(_pl, "stage", None) or {}).values()
                                 if x is not None])
                pool = [x for x in _all if getattr(getattr(x, "card", x), "name", "") in names]
                if not pool:
                    # 兜底：按卡名直接造实例（zone 记 `deck`）—— 区域重建对不上时用
                    for _nmx in names:
                        _cid = _NAME2ID.get(_nmx)
                        if _cid:
                            _ci = _CI(cards[_cid], me)
                            _ci.zone = "deck"
                            pool.append(_ci)
                if not pool:
                    skipped[kind] = skipped.get(kind, 0) + 1
                    continue
                ctx = type("Ctx", (), {})()
                ctx.game, ctx.player = g, me
                ctx.current_ab = None
                ctx.trigger = ""
                got = ai.choose_cards(ctx, pool, int(r.get("nmin", 1) or 1),
                                      int(r.get("nmax", 1) or 1), str(r.get("prompt") or ""))
                new_pick = [getattr(c, "card", c).name for c in (got or [])]
            elif kind == "ask_yes_no":               # 用 ctx 摘要重建最小上下文（近似）
                _cs = r.get("ctx") or {}
                _ctx = type("Ctx", (), {})()
                _ctx.game, _ctx.player = g, me
                _ctx.current_ab = None
                _ctx.trigger = str(_cs.get("trigger") or "")
                _src = _cs.get("source")
                if _src and _src in cards:
                    _s = _CI(cards[_src], me)
                    _s.zone = "stage"
                    _ctx.source = _s
                else:
                    _ctx.source = None
                new_pick = [bool(ai.ask_yes_no(_ctx, str(r.get("prompt") or "")))]
            else:
                # main：候选空间 = 出牌 × 5 位置 **＋ 发动场内效果 ＋ 结束主阶段**
                # （原先只枚举出牌 ⇒ 玩家「发动效果/结束」一律被记为分歧，是工具偏差）
                best = None                          # (score, label)
                view = ai.view
                for i, ci in enumerate(list(me.hand or [])):
                    try:
                        if not me.can_play_card(ci):
                            continue
                    except Exception:
                        continue
                    for pos in (0, 1, 2, 3, 4):
                        try:
                            v = float(ai._cand_score(i, pos, view))
                        except Exception:
                            continue
                        if best is None or v > best[0]:
                            best = (v, "出 %s 到 %d 号位"
                                    % (getattr(ci, "card", ci).name, pos))
                for _pos, _ci in list((me.stage or {}).items()):
                    if _ci is None:
                        continue
                    for _ab in (getattr(getattr(_ci, "card", _ci), "abilities", None) or []):
                        if str(getattr(_ab, "kind", "") or "") != "act":
                            continue
                        try:
                            if ai._act_worth(_ci, _ab) and (best is None or best[0] < 1.0):
                                best = (1.0, "发动 %s 的效果"
                                        % getattr(getattr(_ci, "card", _ci), "name", ""))
                        except Exception:
                            pass
                new_pick = [best[1] if (best and best[0] >= 0) else "不出（结束主阶段）"]
        except Exception as _e:
            skipped[kind] = skipped.get(kind, 0) + 1
            if skipped[kind] <= 5:                     # 只打前 5 条，避免刷屏
                print("  [skip] %s: %r" % (kind, _e))
            continue
        human = r.get("human")
        human_l = human if isinstance(human, list) else [human]
        # 比较要兼容类型：`ask_yes_no` 两侧是 bool，字符串化后比会永不相等
        # （原先 `[True] == ['True']` ⇒ 假报 100% 分歧）。
        new_agree = (list(new_pick) == list(human_l)) or \
            ([str(x) for x in new_pick] == [str(x) for x in human_l])
        c = covered[kind]
        c[0] += 1
        c[1] += 1 if old_diff else 0
        c[2] += 0 if new_agree else 1
        if not new_agree and len(samples) < max(1, args.top):
            samples.append((kind, r.get("prompt"), new_pick, human))

    md = ["# 分歧率复原报告（改进前后对照）\n",
          "数据源：`%s`（%d 条记录，其中带完整局面 %d 条）\n"
          % (os.path.relpath(args.path, ROOT), len(rows), len(with_fs)),
          "\n> 覆盖 `choose_cards` / `main` / `ask_yes_no`。**近似声明**：`main` 的候选空间"
          "为「出牌×5位置＋发动效果＋结束」；`ask_yes_no` 用 `ctx` 摘要重建（`current_ab=None`"
          "⇒ 依赖能力体的分支退化）⇒ 这两个数字**偏乐观/偏保守都可能**，只作趋势看。"
          "`ask_yes_no`/`choose_option`/`declare_attack` 需要当时的 `ctx`/战斗上下文，"
          "记录里没有 ⇒ 不覆盖，条数见下表。\n",
          "\n## 一、分歧率对照\n",
          "| 决策类型 | 可复原 | 旧分歧率 | **新分歧率** | 变化 |\n|---|---|---|---|---|\n"]
    print("\n== 分歧率对照（旧 = 记录当时 ｜ 新 = 当前代码在同一局面重跑）==")
    for kind, (n, od, nd) in covered.items():
        if not n:
            continue
        op, np_ = 100.0 * od / n, 100.0 * nd / n
        md.append("| `%s` | %d | %.1f%% | **%.1f%%** | %+.1f%% |\n"
                  % (kind, n, op, np_, np_ - op))
        print("  %-14s 可复原 %-4d 旧 %.1f%% → 新 %.1f%%（%+.1f%%）" % (kind, n, op, np_, np_ - op))
    if skipped:
        md.append("\n不覆盖的条目：%s\n"
                  % "、".join("`%s`×%d" % (k, v) for k, v in sorted(skipped.items())))
        print("  不覆盖：%s" % "、".join("%s×%d" % (k, v) for k, v in sorted(skipped.items())))
    md.append("\n## 二、仍未收敛的样例（当前代码仍与你的选择不同）\n")
    for kind, prompt, new_pick, human in samples:
        md.append("* `%s` ｜ %s\n  * 当前 AI：%s\n  * 你当时：%s\n"
                  % (kind, str(prompt)[:60], new_pick, human))
    if not samples:
        md.append("（无）\n")
    with io.open(args.out, "w", encoding="utf-8", newline="") as fh:
        fh.write("".join(md))
    print("\n报告已写入：%s" % args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
