# -*- coding: utf-8 -*-
"""卡组原型（archetype）自动推断。

《基础策略》三里的宏观策略选择需要知道「这套卡组是干什么的」：

    ("BURST", "AGGRESSIVE")      -> All-in Lethal
    ("COMPRESSION", "DEFENSIVE") -> Max Compression
    ("CONTROL", "NEUTRAL")       -> Grind and Control

本项目不让用户手工标注，而是从**卡组构成**推断出来。用到的信号：

  1. 斩杀组件     含 Burn / SoulIncrease / ExtraSoul / AddSoul / Damage 的角色
  2. 压缩组件     集中(Brainstorm) / 检索(Search*) / 磨牌(Mill) / 加速刷新(Refresh)
  3. 防守组件     助太刀(backup) / 反击事件
  4. 高潮触发分布 triggers: soul·doublesoul → 输出；treasure·draw → 压缩；
                            gate·salvage → 回收续航
  5. 等级曲线     高等级占比、平均费用
  6. 灵魂均值     直接伤害能力

输出原型（四选一）+ 证据明细，便于人工核对与调参。
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import Dict, List, Optional, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)

# ---------------------------------------------------------------- 原型
BURST = "BURST"                # 爆发：靠斩杀联动一波带走
COMPRESSION = "COMPRESSION"    # 压缩：运营卡组密度，赌取消
CONTROL = "CONTROL"            # 控制：靠反击/助太刀打资源消耗
BALANCED = "BALANCED"          # 均衡

ARCHETYPE_LABELS = {
    BURST: "爆发（斩杀组合）",
    COMPRESSION: "压缩（密度运营）",
    CONTROL: "控制（资源消耗）",
    BALANCED: "均衡",
}

# ---------------------------------------------------------------- op 分类
_DAMAGE_OPS = ("Burn", "SoulIncrease", "ExtraSoul", "AddSoul", "Damage")
_SEARCH_OPS = ("SearchDeck", "SearchWaitingRoom", "SearchLocationForTargets",
               "SearchMemory")
_COMPRESS_OPS = ("Brainstorm", "Mill", "Refresh", "ShuffleDeck")
_COUNTER_OPS = ("Counter", "Backup")

# 高潮触发 -> 倾向（辅助信号，权重刻意压低：高潮卡本身不决定卡组原型）
#
# 两条来自实战经验的约定：
#   · 「风」就是「返」——同一个触发，解析时归一化成 wind，绝不能算两次；
#   · standby（站场）大概率是靠攻击力压制的卡组，归 BURST 而不是均分。
_TRIGGER_SCORE = {
    "wind": ((CONTROL, 0.4),),          # 风/返：弹回对手角色，偏干扰
    "standby": ((BURST, 1.5),),         # 站场：靠攻击力压制的卡组
    "soul": ((BURST, 0.15),),
    "doublesoul": ((BURST, 0.8),),
    "shot": ((BURST, 0.6),),
    "bar": ((BURST, 0.4),),
    "comeback": ((BURST, 0.4),),
    "treasure": ((COMPRESSION, 0.6),),
    "pool": ((COMPRESSION, 0.4),),
    "lightbulb": ((COMPRESSION, 0.5),),
    "bag": ((COMPRESSION, 0.5),),
    "draw": ((COMPRESSION, 0.3), (CONTROL, 0.2)),
    "gate": ((CONTROL, 0.5),),
    "door": ((CONTROL, 0.5),),
    "book": ((CONTROL, 0.5),),
    "salvage": ((CONTROL, 0.4), (COMPRESSION, 0.3)),
    "bounce": ((CONTROL, 0.3),),
    "choice": ((BALANCED, 0.2),),
}


def _ops(card) -> List[str]:
    """卡片全部能力体的 op 名（递归 children——击杀/加魂常嵌在 If 里）。"""
    out: List[str] = []

    def walk(steps):
        for st in steps or []:
            op = getattr(st, "op", "")
            if op:
                out.append(op)
            ch = getattr(st, "children", None)
            if ch:
                walk(ch)

    for ab in getattr(card, "abilities", None) or []:
        walk(getattr(ab, "body", None))
    return out


def _trigger_names(card) -> List[str]:
    names = []
    for f in ("triggers", "trigger_icons"):
        v = getattr(card, f, None)
        if isinstance(v, (list, tuple, set)):
            names.extend(str(x).lower().replace(" ", "") for x in v)
        elif v:
            names.append(str(v).lower().replace(" ", ""))
    # 「风」就是「返」：归一化成一个键并去重
    # （同一张潮可能同时带 wind 与 return 两个字段，不去重会算两次）
    return sorted({"wind" if n == "return" else n for n in names})


# ---------------------------------------------------------------- 推断
def infer_archetype(cards: dict, deck_ids: List[str],
                    top: int = 4) -> Tuple[str, Dict]:
    """返回 (原型名, 证据字典)。证据里带各原型得分与关键计数，便于核对。"""
    deck = [cards[i] for i in deck_ids if i in cards]
    score = {BURST: 0.0, COMPRESSION: 0.0, CONTROL: 0.0, BALANCED: 0.0}
    ev: Dict[str, object] = {}

    if not deck:
        return BALANCED, {"reason": "空卡组", "score": score}

    chars = [c for c in deck if getattr(c, "is_character", False)]
    events = [c for c in deck if getattr(c, "is_event", False)]
    climaxes = [c for c in deck if getattr(c, "is_climax", False)]

    # 1) 关键效果的**出现次数**（而不是「有几张卡带这个效果」）——
    #    同一个效果出现多次才算「量」，「有检索」在现代卡组里太普遍，不足以区分。
    def _op_count(card, names) -> int:
        return sum(1 for o in _ops(card) if o in names)

    kill = sum(1 for c in chars if any(o in _DAMAGE_OPS for o in _ops(c)))
    counter = sum(1 for c in chars if getattr(c, "backup", None) is not None)
    counter += sum(1 for c in events if any(o in _COUNTER_OPS for o in _ops(c)))

    # 资源获取量：抽卡 / 检索 / 回收 的出现次数
    draw_ops = sum(_op_count(c, ("DrawCard",)) for c in chars)
    search_ops = sum(_op_count(c, _SEARCH_OPS) for c in chars)
    salvage_ops = sum(_op_count(c, ("Salvage", "SalvageCard")) for c in chars)
    resource_gain = draw_ops + search_ops + salvage_ops
    # 推牌效果量：真正的推牌操作出现次数
    push_ops = sum(_op_count(c, _COMPRESS_OPS) for c in chars)

    ev["kill_parts"] = kill
    ev["counter_parts"] = counter
    ev["draw_ops"] = draw_ops
    ev["search_ops"] = search_ops
    ev["salvage_ops"] = salvage_ops
    ev["resource_gain"] = resource_gain
    ev["push_ops"] = push_ops
    score[BURST] += kill * 2.0
    # 控制型 = 助太刀 + 反击事件（防守资源）
    score[CONTROL] += counter * 2.0
    # 压缩型 = 推牌效果量 + 资源获取量（下级低费在后面另计）
    score[COMPRESSION] += push_ops * 1.2 + resource_gain * 0.3

    # 2) 高潮触发分布
    trig_count: Dict[str, int] = {}
    for cx in climaxes:
        for t in _trigger_names(cx):
            trig_count[t] = trig_count.get(t, 0) + 1
    ev["triggers"] = dict(sorted(trig_count.items(), key=lambda kv: -kv[1]))
    for t, n in trig_count.items():
        for arch, w in _TRIGGER_SCORE.get(t, ()):
            score[arch] += n * w

    # 3) 等级曲线
    levels = [getattr(c, "level", 0) or 0 for c in chars]
    high = sum(1 for lv in levels if lv >= 2)
    ev["char_count"] = len(chars)
    ev["high_level"] = high
    if chars:
        ev["avg_level"] = round(sum(levels) / len(levels), 2)
        if high >= max(6, len(chars) * 0.25):
            score[BURST] += 1.5          # 高等级多 = 后期一波
        elif high <= max(2, len(chars) * 0.10):
            score[COMPRESSION] += 1.0    # 低等级为主 = 靠运营

    # 4) 费用结构。压缩型的关键是「下级低费」——低等级卡越便宜，
    #    一回合能铺开/循环的量越大，卡组转得越快；下级就贵的是靠高等级压制。
    costs = [getattr(c, "cost", 0) or 0 for c in chars]
    if costs:
        avg_cost = sum(costs) / len(costs)
        ev["avg_cost"] = round(avg_cost, 2)
        if avg_cost >= 1.0:
            score[BURST] += 1.0
    low = [c for c in chars if (getattr(c, "level", 0) or 0) <= 1]
    if low:
        low_costs = [getattr(c, "cost", 0) or 0 for c in low]
        avg_low_cost = sum(low_costs) / len(low_costs)
        ev["low_count"] = len(low)
        ev["avg_low_cost"] = round(avg_low_cost, 2)
        if avg_low_cost <= 0.30:
            score[COMPRESSION] += 3.5
        elif avg_low_cost <= 0.45:
            score[COMPRESSION] += 2.0
        elif avg_low_cost <= 0.60:
            score[COMPRESSION] += 0.8
        if avg_low_cost >= 0.85:
            score[BURST] += 0.8

    # 5) 灵魂均值（直接伤害能力）
    if chars:
        avg_soul = sum(getattr(c, "soul", 0) or 0 for c in chars) / len(chars)
        ev["avg_soul"] = round(avg_soul, 2)
        if avg_soul >= 1.5:
            score[BURST] += 1.0
        elif avg_soul <= 1.1:
            score[CONTROL] += 0.5

    # 6) 三线都弱就是均衡
    ev["score"] = {k: round(v, 1) for k, v in score.items()}
    best = max(score, key=score.get)
    second = sorted(score.values(), reverse=True)[1]
    # 三线都不强、或领先幅度太小，都算均衡——避免把「没什么特点」的卡组
    # 硬判成某一路（实测 Batman Ninja / AI_Emilia Book 这类只有 7-9 分）。
    if score[best] < 8.0 or (score[best] - second) < 2.0:
        ev["reason"] = "各线接近（%.1f vs %.1f），判为均衡" % (score[best], second)
        return BALANCED, ev
    ev["reason"] = "%s 得分 %.1f，领先次高 %.1f" % (best, score[best], score[best] - second)
    return best, ev


def summarize(cards: dict, deck_ids: List[str]) -> str:
    arch, ev = infer_archetype(cards, deck_ids)
    lines = ["卡组原型：%s（%s）" % (arch, ARCHETYPE_LABELS.get(arch, arch)),
             "  依据：%s" % ev.get("reason", "")]
    for k in ("char_count", "high_level", "avg_level", "avg_cost", "avg_soul",
              "kill_parts", "compress_parts", "counter_parts"):
        if k in ev:
            lines.append("  %-16s = %s" % (k, ev[k]))
    if ev.get("triggers"):
        lines.append("  高潮触发分布   = %s" % ev["triggers"])
    lines.append("  各原型得分     = %s" % ev.get("score"))
    return "\n".join(lines)


# ---------------------------------------------------------------- CLI
def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description="从卡组构成推断 AI 的宏观策略原型")
    ap.add_argument("--deck", default="", help="卡组文件名（含来源前缀即可）")
    ap.add_argument("--all", action="store_true", help="推断所有卡组")
    ap.add_argument("--data", default="all")
    args = ap.parse_args(argv[1:])

    import ws_client as WC
    WC.load_data()
    cards = WC._cards
    decks = getattr(WC, "_decks", {}) or {}

    if not args.deck and not args.all:
        print("请给 --deck <卡组名> 或 --all")
        return 1
    if args.all:
        rows = []
        for name, ids in sorted(decks.items()):
            arch, _ev = infer_archetype(cards, ids)
            rows.append((arch, name, len(ids)))
        for arch, name, n in sorted(rows):
            print("  %-12s %-46s %d 张" % (arch, name[:44], n))
        return 0

    ids = decks.get(args.deck)
    if ids is None:
        for k in decks:
            if args.deck in k:
                ids = decks[k]
                break
    if not ids:
        print("找不到卡组：%s" % args.deck)
        return 1
    print(summarize(cards, ids))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
