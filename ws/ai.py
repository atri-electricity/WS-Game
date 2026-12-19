# -*- coding: utf-8 -*-
"""Heuristic AI controller for Weiss Schwarz."""
from __future__ import annotations
import math
import re
from typing import List, Optional, Tuple

from .game import Game, PlayerState, CardInstance, ALL_STAGE, CENTER_STAGE, BACK_STAGE, BACKSTAGE_FRONT, FACING
from .card import TYPE_CHARACTER, TYPE_EVENT, TYPE_CLIMAX, Step
from .abilities import (act_abilities_of, play_event_ability, use_act_ability, refresh_continuous,
                        trigger_auto, has_attack_self_harm)
from .effects import EffectContext
from .ai_params import (PARAMS, SC_ATTACK, SC_CLIMAX, SC_CLOCK, SC_COUNTER,
                        SC_DECLARE, SC_ENCORE, SC_GLOBAL, SC_MAIN)
from .game_view import GameView
from .decision import (MODE_BALANCE, MODE_LETHAL, MODE_SURVIVE, Directive,
                       decide_priority, evaluate_game_state)
from .compression import (PUSH_OPS, brainstorm_climax_prob, brainstorm_expected,
                         estimate_compression_after, push_value, refresh_risk,
                         should_push)
from . import resources as R

# ---------------------------------------------------------------- 普通集中的期望估值
# 「有 CX 执行 A / 无 CX 执行 B」型集中的估值参数（开关 `+bsev` 时生效）。
BRAINSTORM_REST_COST = 1.0     # 横置自己一次的机会成本（1 次/回合的资源）
BRAINSTORM_EV_MIN = 1.0        # 期望门槛：低于「确实赚到一点」就不起
HAND_UNIT_VALUE = 6.6          # 1 张手牌的单位价值（沿用 resources.COMPRESSION_VMAX
                              # 注释的口径：「标准局面下手牌单位价值 6.6」；
                              # 也正好等于 _op_effect("MoveCard", ["Hand"]) 的 6.60）
STOCK_UNIT_VALUE = 1.5         # 1 点费用(库存)的单位价值（沿用 C 版 _perclimax_value
                              # 的「1 点 ≈ 1.5 分」）
NEXT_COMBO_PICK_BONUS = 40.0   # 拿牌时「下回合计划缺的那张潮」的加成
KILL_FETCH_PICK_BONUS = 500.0  # 拿牌时「来源是登场检索/回收角色的斩杀联动人」⇒
                               # 目标优先斩杀联动人（用户 2026-09-19）
KILL_WINDOW_PICK_BONUS = 500.0  # 拿牌时「斩杀准备期」（`_kill_window()`）⇒ 无论来源，
                                # 优先取斩杀联动人（用户 2026-09-19 选 C）
                              # （`_select_value` 是百分级尺度：In a Break ≈160）
NEXT_COMBO_KEEP_BONUS = 60.0   # 弃牌/时计选卡时「计划要用的卡」的保护分
DISCARD_KEEP_CLIMAX_BONUS = 1e6     # 弃牌代价里「联动潮」的保护分（用户 2026-09-26：
                                    #   074 先出场，把潮以外的手牌当代价）。量级取 1e6 =
                                    #   **事实上的硬排除**：只要还有非潮候选，潮永远排最后
                                    #   （200 分不够 —— 实测 002 的 `_discard_loss` 更大，
                                    #   051 加了 200 仍被弃）；候选全是潮时照旧得弃。
HANDCOST_FIRST_BONUS = 60.0         # OnPlay 代价是弃手牌 ⇒ 优先出它（免得后出把代价
                                    #   变贵：手牌被别的出牌吃掉）
STOCK_AVOID_KEY_BONUS = 800.0
WR_STOCK_LV0_PICK_BONUS = 250.0
ICON_OVERRIDE_PICK_BONUS = 200.0
# 【2026-09-26 二轮】+150 ⇒ 110 分、名次 10（仍拿不到：池内 4 张 AK-12=195、
# 4 张联动潮=110 压着）⇒ 统一标准「点名的卡都进 top 5」故取 200（总分 160）。
FETCH_TIER_PICK_BASE_BONUS = 60.0   # 基础分里的「有调度能力」加成（防被当废牌丢掉）
# 【2026-09-26 复盘】⑤ 的 +150 加在 `_pick_key`（检索路径）；而**弃牌**等路径用
# `_select_value` ⇒ 调度型卡（IDW）仍会被当废牌丢（实测样例：AI 丢 IDW、你丢洛托）。
# 这里在基础分里也认一次，用较小值 60，避免与检索路径的 +150 叠加过猛。
SAME_NAME_PICK_PENALTY = 120.0      # 通用版「同名够用就不拿」（≥3 张同名）
# 【校准 2026-09-26，检索 7 项之⑦】AK-12 在 `8风少钱` 里 195 分（150 低级联动 + 45 条件加力），
# 实测手牌已有 3~4 张时检索**仍拿它** ⇒ 扣 120 后 75 < ST AR-15 的 160，会改拿别的。
SWAP_FETCH_BASE_BONUS = 170.0        # 需要换潮时，换潮人的选牌加分
# 【校准 2026-09-26，检索 7 项之⑥】`GFL/SZ11-012 维克托` 原为 5 分、名次 39/50；
# 你的卡组 top5 门槛是 ST AR-15 的 160 ⇒ 取 170（5 + 170 = 175 > 160）才能进 top 5。
FETCH_TIER2_PICK_BONUS = 150.0       # 有**稳定调度能力**（`_fetch_effect_tier >= 2`）的选牌加分
FETCH_TIER1_PICK_BONUS = 80.0        # 集中/看顶型调度（tier 1）
# 【校准 2026-09-26，检索 7 项之⑤】`GFL/SZ11-007 IDW`（act 看顶 3 选 1 进手，tier 已 = 2）
# 原与普通卡同为 10 分、实测检索选了 RO635；+150 ⇒ 160，与 ST AR-15 同档、可被拿到。
KILL_WINDOW_LV3_PICK_BONUS = 200.0   # 斩杀窗口内「**高潮联动斩杀人**」的选牌加分
# 【口径 2026-09-26】用户：①按卡组构筑看问题（不同作品的卡不同卡组，不存在互压）；
# ②高潮联动斩杀人的优先级高于非高潮联动的斩杀人。
# 复核（`tools/_calib_burn_window.py`）：`GFL/SZ11-003 M4A1` 本就是高潮联动斩杀
# （联动潮「向下一个前线」），而既有机制在斩杀窗口内只是「不倒扣 100」、没有正向加分。
BURN_FINISHER_PICK_BONUS = 350.0    # 旧判据（Burn），已废弃；保留供对照
# 【校准 2026-09-26】`GFL/SZ11-003 M4A1`（lv3 8500 力 ＋ Encore 阶段 Burn 2）
# 原为 -185 分、名次 47/50；只在 `my_level >= 2` 加分（早期拿到会卡手）。
HAND_LEVEL_DOWN_PICK_BONUS = 200.0   # 「手牌减费」（cont InHand + LoseLevel）的选牌加分
# 【校准 2026-09-26，两轮】`GFL/SZ11-037 可露凯` 原为 -50 分、名次 38/50。
# +150 ⇒ 100 分、名次 11（仍拿不到：池内压着它的是 4 张 AK-12=195、
# 2 张 ST AR-15=110、4 张联动潮「零电荷」=110）⇒ 要进可拿名次必须**压过联动潮那一档**，
# 故取 200（总分 150，与 AK-12 的 195 同一档）。     # 「把触发图标改成风/其他」类卡（ST AR-15）的选牌加分
# 【校准 2026-09-26】实测（`tools/_calib_pick_cost.py`，`decks/8风少钱.txt`）：
# ST AR-15 原为 -40 分、名次 36/50；+150 ⇒ 110 分，与联动潮同级、可被检索拿到。      # 休息室→费底：优先选 0 级打手当费用材料
# 【校准 2026-09-26】0 级打手的选牌面值近 0，而池内最高面值角色实测 185
# （`BD/W63-041`）⇒ 150 不足以排到第一（套件断言①实测失败）；250 覆盖 gap 并留余量。       # 「选 1 张放进费用区」时不挑斩杀人/联动潮
CLIMAX_IN_HAND_FIRST_BONUS = 60.0   # 出场：联动潮在手的联动人优先级提升（用户 2026-09-26 选 A）。
# 用户规格（2026-09-26）：场上或手牌已有**单路联动人**时，它的同名卡
#   检索/回收目标优先级**大幅下降**（叠加在 `_duplicate_penalty` 上）、
#   丢弃优先级**提升**（`choose_cards` 弃牌分支减分）。
MCQ_KEEP_COLOR_BONUS = 1e6        # 多选一：为「贵效果需要的颜色」保留手牌（用户 2026-09-26）

SINGLE_LANE_DUP_FETCH_PENALTY = 400.0   # 检索/回收：同名追加价值暴跌
SINGLE_LANE_DUP_DISCARD_BONUS = 150.0   # 弃牌：冗余副本优先丢
# 用户规格（2026-09-26）：弃潮费用 / 换潮人 / ANY 弃牌处理废潮
CLIMAX_COST_TARGET_PRIORITY = 1000.0   # 弃潮费用的目标潮绝对优先
#   （3 级前以**斩杀联动潮**为目标、3 级后以**资源联动潮**为目标）
CLIMAX_SWAP_LV_BONUS = 120.0           # 换潮人：能换到合适潮时登场优先级提升
SWAP_FETCH_BONUS = 1000.0
FRONT_AFTER_FETCH_PENALTY = 150.0      # 先走完调度效果再出前排打手（用户规格 2026-09-26）               # 换潮人：手里全是错潮时的「主动去找」——按**绝对优先**处理
# 用户规格（2026-09-26）：3 级、斩杀联动已齐时的调度目标优先级
FETCH_PERSON_PICK_BONUS = 180.0        # 调度机会优先给「有调度效果的角色」
ASSIST_PICK_BONUS = 120.0              # 其次补一个应援
LOW_FRONTER_PICK_PENALTY = 150.0
# 用户规格（2026-09-26）后续批次：下面这些加分/惩罚**只写了引用、没写定义**，
# 于是 `except Exception: pass` 把它们全吞掉 ⇒ 策略「写了但从未生效」。统一补在这里，
# 并由 `tools/_verify_design_consts.py` 守住（任何被引用的设计常量必须先定义）。
SAME_NAME_ENOUGH_PENALTY = 200.0        # 同名够用（手牌+场上 ≥3）就不再拿
FETCH_READY_PLAY_BONUS = 140.0          # 能立刻兑现的调度优先出场
SINGLE_LANE_FETCH_BONUS = 160.0         # 单路联动人缺同名时优先拿
EVENT_LOCK_PLAY_PENALTY = 200.0         # 限制使用事件的角色：先打事件再出它
LV0_CLOCK_FETCH_PENALTY = 180.0         # 0 级时不硬出「时计费检索」角色
RES_FIGHTER_PICK_BONUS = 150.0          # 卡组无前排资源型联动时，资源型打手优先
REST_TARGET_FILL_BONUS = 6.0            # 需要横置对象时先补一个人（≈6000 力）
REST_TARGET_MISSING_PENALTY = 8.0       # 自己就是那个打手、却还没对象 ⇒ 先别出它
LV0_USELESS_ONPLAY_PENALTY = 2.0        # 0 级前排已满：登场效果发不出的角色降权
COVER_LEVELUP_BONUS = 2.0               # 覆盖「离场进时计」的角色 ⇒ 踩线升级
SWAP_DEPLOY_BONUS = 2.0                 # 换潮人：手里有错潮时该主动登场去换
HEAL_BEFORE_RECOVER_BONUS = 3.0         # 回血能解锁「登场回收」时先打回血卡（要压过基线差）
HEAL_BEFORE_RECOVER_PENALTY = 3.0       # 同场景下，等回收的那张先压后
FETCH_BRAINSTORM_PICK_BONUS = 90.0     # 集中/看顶型调度：算调度但低于稳定检索       # 低级前排打手：不该占调度机会
ANY_DISCARD_CX_SKIP_SCALE = 0.5        # 手牌潮 > 2：ANY 弃牌效果的发动门槛放宽
                                    #   量级标定（2026-09-26 整局探针复核，原 50 不够）：
                                    #   029 的基础 `_char_value(for_front)` 实测 **195**
                                    #   ⇒ 195+60 = 255 才压得过高分的非斩杀人
                                    #   （083/003 都是 250），同时仍低于
                                    #   「先出 074」的 200+60 = 260（那个代价窗口更窄）。
LEVELUP_EDGE_BONUS = 6.0       # 踩线升级的奖励（刷新罚血那条也能踩线）


# 「依赖本次翻牌结果」的条件关键词：含这些 token 的 `If` 在估 A 分支时按成立算。
_FLIP_COND_TOKENS = ("BrainstormedClimax", "Milled", "TargetCount")


def _flat_steps(steps):
    for st in steps or []:
        yield st
        for x in _flat_steps(getattr(st, "children", None)):
            yield x


_TAKE_OPS = ("SearchLocationForTargets", "SearchDeck", "SearchWaitingRoom",
             "SearchMemory", "Salvage", "DrawCard")


def _has_discard(steps):
    """效果里（含 children）是否要弃掉手牌 —— `Discard` / `PayCost … Discard …`。"""
    for st in _flat_steps(steps):
        op = getattr(st, "op", "")
        if op in ("Discard", "DiscardCard"):
            return True
        if op == "PayCost":
            blob = " ".join(str(a) for a in (getattr(st, "args", None) or []))
            if "Discard" in blob:
                return True
    return False


def _cost_rests_self(ab):
    """cost 里是否有「横置自己」—— `RestSelf` / `SendSelf`（送回忆区也是不能再用）。"""
    for st in (getattr(ab, "cost", None) or []):
        if getattr(st, "op", "") in ("RestSelf", "SendSelf"):
            return True
    return False


def _would_level_up(view, clk_cost: float) -> bool:
    """本次支付 `clk_cost` 张时计会不会把时钟推过 7 ⇒ 触发**升级**。

    引擎 `game.check_level_up` 是 `while len(clock) >= 7`，升级后时钟的那些卡进等级区、
    时钟清空。用户策略：「当回合开始在 N-5 血线时，使用时计阶段放置到 N-6，再使用时计
    cost 效果即可升到 (N+1)-0」—— 即这次"代价"实际不付（下一句就清零了）。
    """
    try:
        return int(getattr(view, "my_clock_count", 0) or 0) + float(clk_cost) >= 7
    except Exception:
        return False


def _fixed_take_count(steps):
    """A 分支里「固定拿几张」的最大值；读不到（或只写 X/Ｘ）返回 0。

    `SearchLocationForTargets` 的第 3 个参数就是张数（写 `X` 时交给
    `_find_x_count_pattern` 那条路）；其余拿牌 op 的第 1 个参数是张数。
    """
    best = 0
    for st in _flat_steps(steps):
        op = getattr(st, "op", "")
        if op not in _TAKE_OPS:
            continue
        args = [str(a) for a in (getattr(st, "args", None) or [])]
        i = 2 if op == "SearchLocationForTargets" else 0
        if len(args) <= i:
            continue
        tok = args[i].strip()
        if tok.isdigit():
            best = max(best, int(tok))
    return best


def _find_x_count_pattern(steps):
    """识别「按翻到的张数拿牌」型分支：返回 `(kind, filter, zone, cond)` 或 None。

    两种真实写法（都要有 `拿 X 张` 那一环，缺了就返回 None，绝不猜）：

    * `kind = "target_count"` —— `NarrowTargets <filter>` + `SetXValue TargetCount`
      ⇒ X = 翻到的 n 张里**满足 filter** 的张数（RO635 GFL/SZ11-005：风潮）
    * `kind = "brainstormed_climax"` —— `SetXValue BrainstormedClimax`
      ⇒ X = 翻到的 n 张里**高潮**的张数（Devil Hunter CSM/S96-028）
      卡面：「クライマックス1枚につき…1枚まで選び」= 每张 CX 拿 1 张。

    （初版只认前者，把后者漏掉了 —— 而后者更直接、也更常见。）
    """
    filt = None
    kind = None
    search = None
    for st in _flat_steps(steps):
        op = getattr(st, "op", "")
        args = [str(a) for a in (getattr(st, "args", None) or [])]
        if op == "NarrowTargets" and filt is None and args:
            filt = " ".join(args)
        elif op == "SetXValue" and args:
            if args[0] == "TargetCount":
                kind = "target_count"
            elif args[0] == "BrainstormedClimax":
                kind = "brainstormed_climax"
        elif op == "SearchLocationForTargets" and search is None and len(args) >= 3:
            if "X" in args[2] or "Ｘ" in args[2]:       # 第 3 个参数是「拿几张」
                search = (args[0], " ".join(args[3:]) if len(args) > 3 else "")
    if not kind or search is None:
        return None
    if kind == "target_count" and not filt:
        return None
    return kind, filt, search[0], search[1]


def _hyper_pmf(k_success, n_draw, k_total):
    """超几何 pmf 表：返回 `[P(X=0), …, P(X=min(n_draw,k_success))]`（总体 = k_total）。"""
    out = []
    denom = math.comb(k_total, n_draw) if k_total >= n_draw > 0 else 0
    if not denom:
        return [1.0]
    for x in range(0, min(n_draw, k_success) + 1):
        if n_draw - x > k_total - k_success:
            out.append(0.0)
            continue
        out.append(math.comb(k_success, x) * math.comb(k_total - k_success, n_draw - x)
                   / float(denom))
    return out


def _optimistic_steps(steps):
    """把「依赖本次翻牌结果」的 `If` 视为成立（用它的 children 替换它自己）。

    为什么必须做：A 分支的前提就是"翻到了 CX"，而分支内部的条件往往在问
    "翻到的牌里有几张符合 X"（`TargetCount`、`MilledCountInWaitingRoom` …）。
    估值时牌还没翻 ⇒ 这些条件一律判假 ⇒ `_effect_value` 的 `walk` 跳过 children
    ⇒ 分支收益被整个吞掉（实测 RO635 从 6.60 掉到 0.00），开关退化成"一律不起"。

    保留判定的：与翻牌无关的真门槛（`MyLevel>=2`、`CardsInClock>=3` 等）。
    """
    has_x = False
    try:
        has_x = any(getattr(st, "op", "") == "SetXValue" for st in _flat_steps(steps))
    except Exception:
        has_x = False
    out = []
    for st in steps or []:
        op = getattr(st, "op", "")
        if op == "Else":
            continue                      # Else 属于另一分支（B），此处不并入
        ch = list(getattr(st, "children", None) or [])
        if op == "If":
            cond = " ".join(str(a) for a in (getattr(st, "args", None) or []))
            flip = any(t in cond for t in _FLIP_COND_TOKENS) or \
                (has_x and re.search(r"(?<![A-Za-z])X(?![A-Za-z])", cond) is not None)
            if flip:
                out.extend(_optimistic_steps(ch))     # 条件按成立：并入 children
                continue
        out.append(Step(op, list(getattr(st, "args", None) or []),
                        children=_optimistic_steps(ch) if ch else []))
    return out


# ── 条件串取值（**与语言 / 卡池无关**）────────────────────────────────────────
# 为什么不能按空白切分取参数：
#   特征名与卡名**可以含空格**（英文池 `Devil Hunter` / `Alice Gear`），
#   `split()[0]` 只拿到第一个词 ⇒ 实测 EN 池 107 张有特征的卡里 101 张（94.4%）
#   的 `HasTrait` 自匹配失败；CN 池 7.1%（英文系列），JP 池 0.1%。
# 为什么必须拆 `|`：
#   引擎（`effects.py:13215`、`abilities.py:711`）把 `HasTrait A|B` 当**并列候选**，
#   任一命中即可；日文池大量使用（`HasTrait デビルハンター|悪魔`）。
#   拿整段与 traits 逐项相等比较 ⇒ JP 池 13052/13984（93.3%）、
#   CN 池 26470/32466（81.5%）的 `X|Y` 条件失配。
# 为什么在 `&&` / `||` 处截断：条件会拼接（`HasTrait A && BackRow`、
#   `HasTrait A || HasTrait B`），不截断会把后面的条件当成特征名的一部分。
_COND_LOGIC = ("&&", "||")
# `NameEquals <名…>` 的收集终止词：多词卡名会被拆成多个 args，
# 连续收集到这些词为止（否则会把后续条件吞进卡名里）。
# 「联动人效果里点名某张卡」的 op 表（各池写法不同，见 tools/probe_helper_forms.py）：
#   EN 池：`NameEquals <名>`（独立 token，名字被拆成多个 args）
#   jp 池：`NameEquals 名` / `MemoryHasName 名` / `CXZoneNamedToWR 名` …
#           （op 与名字写在**同一个 arg** 里，`NameEquals` 从不作为独立 token 出现）
def _norm_name(s) -> str:
    """卡名规范化：**只保留字母/数字**（空格与所有标点都去掉）、转小写。

    用于「名字相等」判定。为什么不用「双向包含」：那太宽松 —— 短名字会成为任意
    长串的子串，于是「最长可匹配前缀」永远取到整段垃圾（实测 jp `IMC/W41-008`
    的 `OtherFrontStageContainsName newgenerations卯月 && …` 整段被当名字）。
    规范化后完全相等则边界自然正确：
        `new generations 卯月` == `newgenerations卯月`
        `Devil Hunter, Himeno` == `Devil Hunter, Himeno`
    """
    return "".join(ch for ch in str(s or "").lower() if ch.isalnum())


_NAME_REF_OPS = (
    "NameEquals", "NameContains", "MemoryHasName", "MemoryNameCountGte",
    "CXZoneNamedToWR", "LevelZoneHasName", "MarkerNameContains",
    "RevealHandNamed", "RevealHandNamedToStock", "RevealHandNamedLevelMatch",
    "MyNamedCount", "MyNameContainsCount", "MyNameContainsEither",
    "OtherStageContainsName", "OtherFrontStageContainsName",
    "MyStageContainsName", "RevealedTraitOrName", "DistinctNamesInMemory",
    "DistinctMarkerNames", "SendClimaxNamedMemory", "MemoryNamedToWR",
    "MoveMarkersFromNamedToSelf", "SelfToMarkerNamedFront",
    "SameNameAsLastMoved",
)
_NE_STOP = ("&&", "&&&", "||", "|||", "|", "IsCharacter", "IsEvent",
            "IsClimax", "Compare", "HasTrait", "LocationContains",
            "LocationContainsOrLess", "Not", "Other", "Self", "My",
            "CardType", "CardLevel", "TargetCount", "FrontRow", "BackRow")


def _cond_values(cond: str, key: str) -> list:
    """取出 `key` 条件的候选值（与引擎同口径）。

    `HasTrait A|B`          ⇒ ["A", "B"]（并列，任一命中即可）
    `HasTrait Devil Hunter` ⇒ ["Devil Hunter"]（含空格，**不截断**）
    `HasTrait A && BackRow` ⇒ ["A"]（在逻辑连接符处结束）
    `HasTrait A || HasTrait B` ⇒ ["A"]（`||` 分支由 `_cond_match` 处理）
    不是独立关键字（如 `MilledAllHasTrait`）⇒ `[]`
    """
    if not cond or key not in cond:
        return []
    m = re.search(r"(?<![A-Za-z0-9_])" + re.escape(key) + r"(?![A-Za-z0-9_])", cond)
    if not m:
        return []
    seg = cond[m.end():]
    cut = len(seg)
    for tok in _COND_LOGIC:
        p = seg.find(tok)
        if 0 <= p < cut:
            cut = p
    seg = _clean_cond_value(seg[:cut])
    if not seg:
        return []
    out = []
    for part in re.split(r"(?<!\|)\|(?!\|)", seg):
        part = _clean_cond_value(part)
        if part and part not in out:
            out.append(part)
    return out


def _clean_cond_value(v: str) -> str:
    """去掉条件值两侧的引号 / 列表字面量残留，**但不吃掉方括号特征名**。

    `'Devil Hunter'` ⇒ `Devil Hunter`（引号）
    `['Any']`        ⇒ `Any`（Python 列表字面量残留）
    `[Link] Groovy Mix` ⇒ **原样保留**——CN 池真有这种特征名，早先的
    `strip("'\",[]()")` 会把前导 `[` 削掉 ⇒ 5 张卡失配（probe_cond_lang 实测）。
    """
    v = (v or "").strip()
    for _ in range(2):
        v = v.strip().strip("'\"")
        if len(v) >= 2 and v[0] == "[" and v[-1] == "]":
            v = v[1:-1].strip()
        else:
            break
    return v.strip()


# ── JP 池「压缩式」前置条件 → 任务板条目 ────────────────────────────────────
# EN/CN 卡表写 `LocationContains <zone> <N> NameEquals <名>`，
# JP 池用 jp_effect.py 生成的单 token 写法（probe_task_pools.py 实测：JP 池
# LocationContains 只有 13 处且都不带 NameEquals ⇒ 任务板为空；
# 而 MemoryTraitCountGte 涉及 41 张、OtherTraitPresent 26 张、LevelZoneHasTrait 5 张）。
# 这些条件同样**可以主动去凑**，所以按同一语义收进任务板。
# 不收 `ClimaxInZone`：潮只能抽到、凑不出来，与既有注释口径一致。
_JP_TASK_PATTERNS = (
    # (正则, zone, 条件模板, 张数捕获组；None = 固定 1 张)
    (r"MemoryTraitCountGte\s+(\d+)\s+HasTrait\s+([^&|]+(?:\|[^&|]+)*)",
     "memory", "HasTrait {v}", 1),
    (r"OtherTraitCountGte\s+(\d+)\s+HasTrait\s+([^&|]+(?:\|[^&|]+)*)",
     "stage", "HasTrait {v}", 1),
    (r"OtherTraitPresent\s+HasTrait\s+([^&|]+(?:\|[^&|]+)*)",
     "stage", "HasTrait {v}", None),
    # 「己方 / 其它角色中该特征 >= N」类（jp_effect.py:768 / :812 / :944 等）。
    # 只收 `OrMore` / `AtLeast` / `Exactly`（=「要凑够」）；`OrLess` / `OrFewer`
    # 是「别超过」，把它当任务会指使 AI 去多铺卡，反而破坏条件。
    (r"MyCharsWithTrait\s+(\d+)\s+(?:OrMore|AtLeast|Exactly)\s+HasTrait\s+([^&|]+(?:\|[^&|]+)*)",
     "stage", "HasTrait {v}", 1),
    (r"OtherCharsWithTrait\s+(\d+)\s+(?:OrMore|AtLeast|Exactly)\s+HasTrait\s+([^&|]+(?:\|[^&|]+)*)",
     "stage", "HasTrait {v}", 1),
    # `AllMyCharsHaveTrait <X>`；effects.py:64 的归一化会写成
    # `AllMyCharsHaveTrait HasTrait <X>`，所以 `HasTrait ` 前缀是可选的。
    (r"AllMyCharsHaveTrait\s+(?:HasTrait\s+)?([^&|]+(?:\|[^&|]+)*)",
     "stage", "HasTrait {v}", None),
    (r"LevelZoneHasTrait\s+([^&|]+(?:\|[^&|]+)*)",
     "level", "HasTrait {v}", None),
)


def _jp_task_from_text(txt: str):
    """从 JP 压缩式条件串里抽一条可主动凑的任务 `(zone, cond, need)`。

    条件串直接交给 `_task_target_matches` 判断候选卡是否符合——它按
    `NameEquals / IsColor / HasTrait / IsCharacter …` 解析，且是**子串双向**
    匹配，所以日文特征名、`A|B` 并列、含空格的特征名都能用。
    """
    for pat, zone, tmpl, gnum in _JP_TASK_PATTERNS:
        m = re.search(pat, txt or "")
        if not m:
            continue
        if gnum is None:
            need, traits = 1, m.group(1)
        else:
            need, traits = int(m.group(1)), m.group(2)
        traits = (traits or "").strip()
        if not traits:
            continue
        return (zone, tmpl.format(v=traits), need)
    return None


def _cond_or_branches(cond: str) -> list:
    """按 `||` 拆「或」分支（`||` 优先级最低）。"""
    return [b.strip() for b in (cond or "").split("||") if b.strip()]


def _cond_and_parts(cond: str) -> list:
    """按 `&&` 拆「与」片段。"""
    return [b.strip() for b in (cond or "").split("&&") if b.strip()]


class _CView:
    """只回答压缩率的伪视图 —— `resources.compression_value` 只读这一个量。"""
    __slots__ = ("_c",)

    def __init__(self, c):
        self._c = float(c)

    def compression(self, mine: bool = True) -> float:
        return self._c


class _BranchAb:
    """伪能力对象：只为了把「集中的某一个分支」交给 `_effect_value` 估值。

    `_effect_value` 只读 `body` / `cost`（其余字段 getattr 兜底），所以这里给最小
    字段即可。`cost` 留空是刻意的：分支 body 里的 PayCost 由 `_effect_value`
    自己扫 body 时收进 costs，能力的费用在调用方另外算 —— 不重复计费。
    """
    __slots__ = ("body", "cost", "trigger", "text", "condition_args")

    def __init__(self, body):
        self.body = list(body or [])
        self.cost = []
        self.trigger = "act"
        self.text = ""
        self.condition_args = []
# 触发图标别名：卡池与引擎用不同写法，估值/检索必须归一。
# 「风」在卡池里的标记是 `return`（中文界面写「返」），引擎条件写 HasTrigger Wind。
# 用户确认：「卡组的风潮别名是返」。（archetype.py 里已有一份同样的归一，
# 这里再写一份是因为那个是模块级函数、且只用于卡组分类。）
TRIGGER_ALIASES = {
    "wind": ("wind", "return", "返"),
    "return": ("wind", "return", "返"),
    "fire": ("fire", "flame", "炎"),
    "water": ("water", "aqua", "水"),
    "light": ("light", "光"),
    "dark": ("dark", "闇", "暗"),
}




def _trig_has(trigger: str, name: str) -> bool:
    """能力触发串是否含指定事件（容忍 'OnX Modifier ...' 与 'A|B' 形态）。"""
    for raw in (trigger or "").split("|"):
        t = raw.strip()
        if t == name or t.startswith(name + " ") or t.startswith(name + "_"):
            return True
    return False


def _has_special_mark(ci, name: str) -> bool:
    """卡是否持有指定 GainSpecialEffect 标记（与 battle._has_special 同语义）。"""
    return any(getattr(e, "op", None) == "GainSpecialEffect"
               and name in (getattr(e, "args", None) or [])
               for e in getattr(ci, "extra_abilities", None) or [])


def _has_great_performance_mark(ci) -> bool:
    """[NIK-70]「大活躍」：extra_abilities 的 GreatPerformance 标记，或卡面 cont（【永】）
    里的 `Tag 大活躍`（获得型在 auto 体内，未结算不算）。与 battle._has_great_performance 同义。"""
    if _has_special_mark(ci, "GreatPerformance"):
        return True
    # [NIK-72] extra_abilities 的 GainAbility 包装里嵌的 GainSpecialEffect
    for _e in (getattr(ci, "extra_abilities", None) or []):
        _stk = [getattr(_e, "children", None)]
        while _stk:
            _c2 = _stk.pop()
            if _c2 is None:
                continue
            if isinstance(_c2, (list, tuple, set)):
                _stk.extend(_c2)
                continue
            if getattr(_c2, "op", None) == "GainSpecialEffect" \
                    and any("GreatPerformance" in str(a)
                            for a in (getattr(_c2, "args", None) or [])):
                return True
            if getattr(_c2, "children", None):
                _stk.append(_c2.children)
    _card = getattr(ci, "card", ci)
    for ab in (getattr(_card, "abilities", None) or []):
        if getattr(ab, "kind", "") != "cont":
            continue
        _stack = [getattr(ab, "body", None)]
        while _stack:
            _cur = _stack.pop()
            if _cur is None:
                continue
            if isinstance(_cur, (list, tuple, set)):
                _stack.extend(_cur)
                continue
            if getattr(_cur, "op", None) == "Tag" \
                    and any("大活躍" in str(a) for a in (getattr(_cur, "args", None) or [])):
                return True
            # [NIK-70b] cont 内联的 GainSpecialEffect GreatPerformance
            if getattr(_cur, "op", None) == "GainSpecialEffect" \
                    and any("GreatPerformance" in str(a)
                            for a in (getattr(_cur, "args", None) or [])):
                return True
            _ch = getattr(_cur, "children", None)
            if _ch:
                _stack.append(_ch)
    return False


def _side_attack_ok(attacker, facing) -> bool:
    """侧击是否可用：自身/被侧击方没有禁止侧击标记，且对位不是「大活躍」。"""
    if _has_special_mark(attacker, "CantSideAttack"):
        return False
    if facing is not None and _has_special_mark(facing, "FacingCantSideAttack"):
        return False
    # [NIK-70] 大活躍：与它侧击会被战斗流程强制改为正面（这里直接不选）
    if facing is not None and _has_great_performance_mark(facing):
        return False
    return True

# 「把己方角色移出场上」类效果的 prompt 关键词（送费用区 / 送回忆区 / 回手牌…）。
# 这类效果与「给角色加 buff」的选人方向正好相反，必须分开处理。
_MOVE_OFF_WORDS = (
    "put it into your stock", "put them into your stock",
    "费用区", "費用區",
    "put it into your memory", "回忆区", "回憶區",
)


def _prompt_moves_off_stage(prompt) -> bool:
    """这段 prompt 是不是「把己方角色移出场上」（而不是给它加点什么）。

    注意：这只是**辅助信号**。各池 prompt 措辞差异很大（jp 池 756 条这类能力里 0 条命中，
    prompt 多为「执行本效果？（选否则跳过）」或空），所以主判据是结构化的
    `AIController._effect_moves_off_stage`。
    """
    p = (prompt or "").lower()
    return any(w.lower() in p for w in _MOVE_OFF_WORDS)


# ── 「把自己的舞台角色移出场上」的结构化判据 ──────────────────────────────────
# 落点：非舞台区域（损失/离场）。含手牌与回忆区 —— 用户此前明确把这几种都算「移出场上」。
_MOVE_OFF_ZONES = ("stock", "费用区", "費用區", "clock", "时钟区", "時鐘區",
                   "waitingroom", "waiting_room", "休息室", "控え室",
                   "memory", "回忆区", "回憶區", "思い出",
                   "hand", "手牌", "手札",
                   "deck", "deckbottom", "decktop", "牌库", "牌库底", "牌库顶", "山札")
# 「选**对方**角色」类算子：那是挑对方最值钱的，不适用本规则
_OPP_TARGET_OPS = ("TargetOpponentCharacters", "TargetOpponentStage", "TargetOpponentFront",
                   "TargetOpponentBackstage", "OpponentCharacters", "OpponentFrontStage")
# 「限定己方舞台角色」类算子（**不含** `ChooseCharacterFromTargets*` —— 那只是"弹出角色选择"，
# 候选可能是牌库/时钟/休息室的卡，实测 `BD/W54-T26` 的检索与 `BD/WE31-008` 的时钟互动都带它）
# 注：**不含** TargetSelf（= 源卡自己离场，不需要选人）与 ChooseCharacterFromTargets*
# （纯选择器，候选可能是牌库/时钟/休息室）。
_OWN_STAGE_TARGET_OPS = ("TargetLocation", "TargetCharacters", "TargetOther",
                         "NarrowTargets")
# 会**弹出「选自己的舞台角色」**的算子（费用或效果）—— 只有这些才需要本规则。
# 注意：`SendSelf` / `SendStandingSelf` / `SendSelfAtMyEncore` 是**这张卡自己**离场
# （源卡固定、不需要 AI 选人），列进来会误判（实测 `CSM/S96-028` 的起动能力）。
_SEND_STAGE_OPS = ("SendStageChar", "SendStageCharToStock", "SendStageCharDeckBottom",
                   "SendStageOtherToHand", "SendStageOtherToHandTrait",
                   "SendStageNamedToHand", "SendStageStandingNamedToMemory",
                   "SendStageNamedToMemoryFaceDown", "SendStageOtherChar",
                   "SendStageStandingTraitCharToWR")
# 加 buff / 赋予能力类算子：这类即使之后会离场（`AW/S18-E051` 型），主效果也是加攻
# ⇒ 要挑**能打的前排**，不能按「离场」排序。费用侧送人不受此限。
_BUFF_OPS = ("GainPower", "GainSoul", "GainAbility", "GainEffect",
             "GainSpecialEffect", "GainKeyword", "GainMarker")
# 拿牌类算子：出现就说明这不是「把人送走」的效果
_MOVE_OFF_EXCLUDE_OPS = ("SearchLocationForTargets", "SearchDeck", "SearchWaitingRoom",
                         "SearchWaitingRoomForTarget", "Salvage", "Peek", "Reveal",
                         "RevealUpTo", "RevealExactly", "DrawCard", "PlaceOnStage",
                         "Brainstorm", "MillOpponent", "MillOpponentBottom")


# 「横置己方角色」类费用的 prompt 关键词（费用、起动能力都走同一批措辞）：
#   `选择要横置的角色` / `选择要横置的其他己方角色（费用）` / `支付费用：选择要横置的站姿己方角色` …
_REST_WORDS = ("横置", "rest")


def _prompt_rests_stage(prompt) -> bool:
    """这段 prompt 是不是「横置己方角色」（费用/起动），而不是给它加 buff。"""
    p = (prompt or "").lower()
    return any(w.lower() in p for w in _REST_WORDS)


# 横置费用的选人开关：True=按「后排优先（本回合不攻击的人）」排（默认，用户策略）；
# False=旧的通用分支（优先站立前排）。仅用于对照标定。
def _rest_cost_idle_first(ctrl) -> bool:
    return bool(getattr(ctrl, "rest_cost_idle_first", True))


class AIController:
    is_human = False

    def __init__(self, game: Game, player: PlayerState, difficulty: float = 1.0):
        self.game = game


        self.player = player
        self.difficulty = difficulty
        self.slow = False   # 慢速模式：每步操作后暂停，便于观察
        self.profile = None   # AIProfile 策略配置（可选）
        player.is_ai = True
        # 阶段 1：本回合基调。每回合算一次，当前只记录、不参与决策；
        # observer 是可选的观察回调（None = 不收集）。
        self.directive = Directive(MODE_BALANCE)
        self.observer = None
        # 资源避错接线开关（《基础策略4》四·五）。两个都可独立消融：
        #   use_hand_conserve —— 手牌枯竭时提高手牌价值（出牌门槛变高）
        #   use_res_advice    —— 囤费/枯竭/空场的加减分
        # 默认开启，但必须能用等效指纹证明它们没影响到不该影响的路径。
        # 门槛抬升默认关闭：消融实测它为**负作用**（1500 局：开 49.5% vs 关 50.5%）。
        # 原因：手牌枯竭时手牌已经通过 resource_value（≤2 时 ×1.8）、边际收益项、
        # 「第 N 人」扣分三重抬高门槛了，再乘 1.6 就变成过度保守、该铺场也不铺。
        self.use_hand_conserve = False
        self.use_res_advice = True
        # ---- 预测/规划三开关：**默认打开**（用户 2026-09 决定）----
        #   use_brainstorm_ev   —— 集中的期望按压缩率算（超几何 + 赚牌数折算 + 弃牌闸门）
        #   use_next_combo_plan —— 下回合联动计划（缺的潮 → 保留/获取/拿牌加成/升级选卡）
        #   use_levelup_edge   —— 踩线升级（时计 cost / 刷新罚血把时钟推过 7 ⇒ 代价归零）
        # 关掉做对照：selfplay 的 `+nobsev` / `+nonextcombo` / `+nolevelupedge`。
        self.use_brainstorm_ev = True
        self.use_next_combo_plan = True
        self.use_levelup_edge = True
        #   use_power_est_full  —— 力量加值递归整个能力体，并认
        #       `PerOtherCharCond [cond,N]`（JP 压缩式）与
        #       `SetXValue`+`MultiplyXValue N`+`GainPower X`（EN/CN 展开式），
        #       两者按下限 1 份计。关掉则只认顶层/`If` 直接子节点的纯数字加值。
        self.use_power_est_full = True
        #   use_level_color_plan —— 等级区调色：按卡组颜色占比依次铺开
        #       （第 1 张填占比最高的颜色、第 2 张次高…），同色内优先等级低的
        #       角色卡；合格颜色需卡组有「助太刀外的 1 级以上卡」；
        #       都不合格时退化为已选过的同色。
        self.use_level_color_plan = True
        #   use_level_soft_protect —— 升级建池软保护：联动配合卡（`_next_combo_keep`）
        #       与「卡组构成只下 1 张」的卡在候选里排到末尾（软：只剩它们时仍要选一张）。
        self.use_level_soft_protect = True
        #   use_reposition —— 主阶段末换位：前排横置角色移回后排；后排尽量不放
        #       同名应援与非赚牌集中（用户规格）。
        self.use_reposition = True
        #   use_assist_align —— 应援对齐：后排应援按**两列合计**的加攻收益摆到
        #   收益最大的那个后排格（打分口径 + 主阶段末的对齐换位）。
        #   关掉 ⇒ 回到旧的单列口径（`_BACK_TO_FRONT` 一对一 + `assist_lane_w`）。
        self.use_assist_align = True
        #   use_finisher_front —— 斩杀联动人优先占**前排攻击位**（用户规格）：
        #   出牌/选位时前排攻击位留给它，攻击触发的破坏效果角色例外（只允许一路），
        #   其他角色上来做调度只扣一点分；主阶段末把后排竖立的斩杀人换到前排。
        self.use_finisher_front = True
        #   use_climax_gate —— 开潮准入白名单（用户规格）：场上没有对应联动人时，
        #   只有「加魂型斩杀潮 + 对方压缩率极低」「standby + 休息室质量」
        #   「双魂 + 开潮自效果抽卡/回收 + 前排 ≥N」这几类能开；资源型联动潮必须有联动人。
        #   关掉 ⇒ 回到「门槛说话」的旧行为（`climax_min_value=0` 时等于有角色就开）。
        self.use_climax_gate = True
        #   use_climax_partner_priority —— 开潮并列时优先「对应联动人在前排且站立」的潮
        #                                 （用户 2026-09-19）。
        self.use_climax_partner_priority = True
        #   use_moveoff_struct —— 「把己方舞台角色移出场上」的取目标用**结构化**判据
        #   （能力体/费用里判定，不看 prompt 措辞）。关掉 ⇒ 只认 prompt 关键词
        #   （jp 池 756 条这类能力将全部识别不到）。
        self.use_moveoff_struct = True
        #   use_front_lane_fill —— 前排还有空位时，把后排竖立、能打的角色补进去
        #   （只搬非应援/非后排型联动；用户报告「前排被移到后排后就不再推到前排攻击」）。
        self.use_front_lane_fill = True
        #   use_brainstorm_hold —— 集中卡「本回合不用就不提前拍后排」（同一张卡另有
        #       需要在后排的效果时例外：应援 / 后排型联动）。
        #   use_backrow_order —— 后排放置优先级 高潮联动 > 集中 > 应援，且不放两张应援。
        #   use_dispatch_prio —— 手牌里的调度事件（检索/回收/抽牌/回血）优先使用。
        self.use_brainstorm_hold = True
        self.use_backrow_order = True
        #   use_dispatch_prio —— 「手牌里的调度事件优先使用」（规则 0.4 插队）。
        #     用户 2026-09-26：「那条先关闭，改为调度事件作为与其他效果相同的检索/回收
        #     能力使用」⇒ 默认 False；`+dispatchprio` 可复现旧行为。
        self.use_dispatch_prio = False
        #   use_event_with_acts —— 调度事件与起动能力在效果层同尺比较（取代插队与垫底）。
        self.use_event_with_acts = True
        #   use_sim_move / use_sim_event / use_sim_act —— 换位 / 事件 / 起动能力三套**试算**
        #     （对每个候选克隆局面推演一遍，取最优）。用户 2026-09-26：「打开」⇒ 默认 True；
        #     消融 `+nosimmove` / `+nosimevt` / `+nosimact`。
        #     用户未点名的 `use_sim_score`（出角色主分）、`use_sim_attack`、`use_sim_option`
        #     保持默认关。
        #   `use_sim_move` **默认关**（用户 2026-09-26 决定）：实测它会把换位次数从 221
        #     推到 182~457（熔断+门槛之后仍如此），并挤占出牌机会，收益不明；
        #     `+simmove` 可临时打开做对照。事件/起动能力两套试算保持默认开。
        self.use_sim_move = False
        #   `use_sim_event` / `use_sim_act` 也在 2026-09-26 关闭：实测它们是**空转** ——
        #   6 局 543 个决策点逐点 0 差异（`simulate_act` 179 次调用里 156 次返回 None，
        #   `simulate_event` 一次都没被调用）⇒ 只增加代码路径，不改变任何决策。
        #   `+simevt` / `+simact` 可临时打开。
        self.use_sim_event = False
        self.use_sim_act = False
        #   use_climax_combo_one —— cost 要送高潮的联动，后排只放一张。
        #   use_onplay_order —— 登场效果要求「场上 N 个角色」时，先铺条件再出它。
        #   use_backtype_swap —— 前排后排型 / 后排非后排型 ⇒ 交换。
        self.use_climax_combo_one = True
        self.use_onplay_order = True
        self.use_backtype_swap = True
        #   use_backrow_type_only —— 后排只放「后排型」（联动/集中/应援/检索型），
        #   普通角色不再靠兜底占后排（用户：UMP9 只给自己加攻，不该占后排）。
        self.use_backrow_type_only = True
        #   use_assist_front_guard —— 应援（cont Assist/GiveAll）上前排的前后两处修正：
        #     ① `_char_value(for_front=True)` 按打手评估（补力量项、不折算应援价值）；
        #     ② 前排填位候选里，只要还有非应援角色可出就不放应援。
        self.use_assist_front_guard = True
        #   use_back_to_front_last —— 手牌还有能上前排的角色时，不从后排搬人上前排
        #                             （用户规格：后排角色上前排的优先级最低）。
        self.use_back_to_front_last = True
        #   use_mulligan_plan —— 置换规格（用户 2026-09-26）：非资源型联动潮换掉、
        #                        资源型联动潮最多留 2 张、非资源型联动人的 1 级+ 角色换掉。
        self.use_mulligan_plan = True
        #   use_first_turn_one —— 先手第一回合只出 1 个角色（攻击上限 1 次），且出到前排。
        self.use_first_turn_one = True
        #   use_power_at_score —— 出场评分的力量用 `_power_at`（含自身 cont 加攻；位置不匹配不算）。
        self.use_power_at_score = True
        #   use_pull_back_exception —— 场上有「拉回后排 / 让同伴回手」的角色时，
        #                             允许后排角色上前排攻击（用户 2026-09-19）。
        self.use_pull_back_exception = True
        #   use_clock_res_climax —— 时计选卡第 4 条按「资源型联动潮」判（用户 2026-09-19）。
        self.use_clock_res_climax = True
        self.use_clock_res_count_gate = True   # 手牌 0 级角色 ≥3 张时，资源潮门槛 2 → 3
        #   use_clock_kill_hold_lv2 —— 斩杀联动人留手只在玩家等级 ≥2 时生效（用户 2026-09-19）。
        self.use_clock_kill_hold_lv2 = True
        #   use_clock_kill_fetch_pick —— 2 级时「登场会回收角色」的斩杀联动人可优先进时计区
        #                                （手牌至少留一张）。
        self.use_clock_kill_fetch_pick = True
        #   use_swap_any_climax —— 识别「卡组↔手牌潮互换」型换潮人（维克托）
        self.use_swap_any_climax = True
        #   use_swap_kill_first —— 3 级 + 有斩杀人时，换潮只认斩杀联动潮
        self.use_swap_kill_first = True
        #   use_fetch_excl_cx —— 「调度效果」不含高潮联动（CX コンボ）
        self.use_fetch_excl_cx = True
        self.use_single_lane_fetch = True
        self.use_fetch_ready_play = True
        self.use_same_name_enough = True
        self.use_lv0_clock_fetch_guard = True
        self.use_res_fighter_pick = True       # 资源型打手优先拿（有条件）
        self.use_one_shot_act_not_back = True  # 用一次就自离场的起动效果不算后排型
        self.use_backrow_alt_gate = True       # 后排型：手牌还有别的角色才压低前排意愿
        self.use_rest_target_guard = True      # 需要横置对象时先补一个人
        self.use_self_leave_act_guard = True   # 自离场+丢手的起动能力：目标不值就不发
        self.use_attack_buildup_order = True   # 攒加攻型攻击者：先让同伴打（011 那类）
        self.use_empty_lane_retreat = True     # 对位打不过 ⇒ 挪到对位是空地的位置
        self.use_cover_levelup = True          # 覆盖「离场进时计」的角色 ⇒ 踩线升级
        self.use_place_stage_pick = True       # 从手牌放置到舞台：优先斩杀联动人/高费
        self.use_swap_deploy_bonus = True      # 换潮人：手里有错潮时该主动登场
        self.use_swap_pair_guard = True        # 同一对位置本回合只换一次（防振荡）
        self.use_three_cost_encore = False     # 用户规格：不使用 3 费再演
        self.use_stage_target_pick = True      # 赋予类效果：按「能打倒对手」选目标
        self.use_combo_color_first = True      # 等级 1/2 配色：优先联动人的颜色
        self.use_lv0_useless_onplay_guard = True  # 0 级前排已满：发不出登场效果的不出
        self.lv0_front_ready_min = 2              # 前排「已满足」的定义（张数）
        self.use_heal_before_recover = True    # 先回血再登场回收人（029/083 那类）
        self.use_kill_task_by_level = True     # 任务卡加分按等级分级（2 满额/3 减半/0-1 四分之一）
        self.use_wr_stock_bottom_lv0 = True    # 休息室→费底：优先选 0 级打手
        self.use_removal_like_wind = True      # 移走对方角色类触发（含 OnTriggerCheck）与「返」同口径
        self.use_self_gain_in_pick = True      # 检索/回收：把「条件加力」计入卡的价值
        self.use_icon_override_pick = True     # 检索/回收：「覆盖触发图标」类卡加分
        self.use_hand_level_down_pick = True   # 检索/回收：「手牌减费」类卡加分
        # ④ Burn 终结加分**默认关**（2026-09-26）：三种判据都对 M4A1 误伤，且放开会与
        # 既有 029 检索线冲突 ⇒ 等用户定口径；`+allowburnfinisher` 可开。
        self.use_kill_window_lv3_pick = True   # 斩杀窗口内的高潮联动斩杀人加分（口径②）
        self.use_fetch_tier_pick = True        # 检索：有调度能力（tier≥1）的卡普遍加分
        # ⑥ 换潮人选牌加分：**默认关**（2026-09-26）—— 打开后实测回归 109/125
        # （16 个套件红），首要嫌疑是 `_climax_swap_needed(c)` 在 `_select_value` 里
        # 高频调用时出问题（疑似内部又走 `_select_value`）。诊断后再开。
        # ⑦ 通用同名惩罚：**默认关**（2026-09-26）—— 打开后回归 109/125。
        # 根因推断：`_pick_key` 是嵌套函数，`_lv3_set_ready` 是闭包变量，插入点若在
        # 「该变量已绑定」的路径之外就会抛 NameError（在 `if` 条件里、不在 try 内）
        # ⇒ 冒到 `sorted(key=...)` ⇒ 选牌全崩。下轮改为**预计算局部变量/默认参数**。
        # ⑦ 通用同名惩罚：**默认关**（2026-09-26）—— 三次尝试（含去掉闭包变量的写法）
        # 都让回归 109/125，根因**未定位**（不是闭包变量）。下轮**不要在 `_pick_key`
        # 里插入**，改在非嵌套函数（如 `_select_value` / `_cand_score`）里实现。
        self.use_same_name_pick = True         # 检索：同名 ≥3 张时通用扣分（⑦）
        # ⑤ 的「基础分补充」（`FETCH_TIER_PICK_BASE_BONUS`）：**默认关**（2026-09-26）——
        # 实测未改善 replay 对照，却破坏了 `_verify_fetch_tier_pick.py` 与
        # `_verify_wr_stock_lv0.py` 两个套件（面值分布/gap 被推高）⇒ 撤销。
        self.use_fetch_tier_pick_base = False
        self.use_swap_fetch_base = True        # 检索：需要换潮时，换潮人加分（⑥）
        self.use_burn_finisher_pick = False    # 旧判据（Burn），已废弃
        self.use_mulligan_res_target = True    # 置换时博一张资源型联动人（最多一张）  # 0 级时不硬出时计费检索卡       # 同名够用就不再拿       # 能立刻兑现的调度优先出场      # 单路联动人缺同名时优先拿
        self.use_event_lock_order = True       # 限制使用事件的角色压后
        #   use_kill_fetch_target —— 「登场检索/回收角色」的斩杀联动人发动该效果时，
        #                            拿牌目标优先选斩杀联动人（用户 2026-09-19）。
        self.use_kill_fetch_target = True
        #   换位熔断计数（`do_main_phase` 每回合重置）。放在这里是为了让**不跑主阶段**的
        #   调用路径（验证脚本直接调 `_pick_main_action`）也能安全读取。
        self._repose_moves = 0
        self._swap_pairs = set()
        #   use_swap_pair_once —— 同一主阶段内同一对位置只交换一次（换位振荡护栏，
        #                        用户日志 2026-09-19）。
        self.use_swap_pair_once = True
        #   use_loc_gain_order —— 站位优化的第三判据：把有「自身位置加成/位置条件」的卡
        #                        挪到它的最佳位置（用户 2026-09-19）。
        self.use_loc_gain_order = True
        #   use_lane_assist_recalc —— `_lane_power` 把「别人给的应援」也按目标列重算
        #                            （根治换位振荡，用户 2026-09-19）。
        self.use_lane_assist_recalc = True
        #   use_front_open_first —— 前排只要还有空位就先出前排（用户 2026-09-19 选 A）。
        self.use_front_open_first = True
        #   use_fetch_person_trait —— `HasTrait` 形式的「检索角色」也算 fetch 型斩杀联动人
        #                            （用户 2026-09-19；`CSM/S96-029` 就是这种）。
        self.use_fetch_person_trait = True
        #   use_kill_window_pick —— 斩杀准备期（`_kill_window()`）拿牌优先取斩杀联动人
        #                           （用户 2026-09-19 选 C）。
        self.use_kill_window_pick = True
        #   use_kill_ready_hand_climax —— 斩杀准备期的第三判据（用户 2026-09-19 二次确认）：
        #                           **联动潮捏在手牌**，而牌库/休息室里取得到那个斩杀人
        #                           （口径只认手牌：潮在休息室/费用区/场上不算）。
        self.use_kill_ready_hand_climax = True
        #   use_search_pick —— 检索「最多 N 张」时由 AI 从完整匹配池里挑（引擎侧的
        #                     MoveCard 消费该开关；原实现只给人类弹窗，AI 取牌库顺序前 N 张）。
        self.use_search_pick = True
        #   use_discard_keep_climax —— 弃牌代价里保护「联动潮」（`_discard_keep_climax`）。
        self.use_discard_keep_climax = True
        #   use_handcost_first —— OnPlay 代价是弃手牌时优先出它（`_onplay_hand_cost_first_bonus`）。
        self.use_handcost_first = True
        #   use_stock_avoid_key —— 「选 1 张放进费用区」时不挑斩杀人/联动潮。
        self.use_stock_avoid_key = True
        #   use_kill_ready_brain_yield —— 斩杀准备期让位给「集中卡硬重排」（否则集中卡
        #                     会被顶到候选最前，把拿了 +500 的斩杀人挤出上限之外）。
        self.use_kill_ready_brain_yield = True
        #   use_climax_in_hand_first —— 联动潮在手 ⇒ 该联动人出场优先级提升。
        self.use_climax_in_hand_first = True
        #   use_kill_spare_backrow —— 溢出的斩杀联动人优先去空位（含后排），不覆盖替换前排大件。
        self.use_kill_spare_backrow = True
        #   use_front_align_climax_only —— 只把「联动潮已就位」的斩杀人换到前排攻击位
        #                      （用户 2026-09-26：没潮的斩杀人该保留，不拿上去打）。
        self.use_front_align_climax_only = True
        #   use_encore_discard_front —— 潮未就位、但带「丢手牌再演」且力量更大的斩杀人，
        #                     允许换上前排打（用户 2026-09-26 追加规格）。
        self.use_encore_discard_front = True
        #   use_opp_encore_discard —— **对方的再演阶段**，我方带「丢手牌再演」的角色
        #                     一般都执行再演（用户 2026-09-26）。
        self.use_opp_encore_discard = True
        #   use_kill_stock_reserve —— 为「潮已就位的斩杀人」预留费用，别被前置调度能力吃掉
        #                     （用户 2026-09-26 核对：费用刚好 2 时 029 会因此打不出）。
        self.use_kill_stock_reserve = True
        #   use_kill_cover_when_full —— 舞台满时，潮已就位的斩杀人只要力量更强就允许覆盖
        #                      （用户 2026-09-26：舞台满也要能靠覆盖拿到最大收益场面）。
        self.use_kill_cover_when_full = True
        #   use_kill_person_value —— 斩杀型联动人的出场评分加成（用户 2026-09-26：
        #                      「增大斩杀联动的评分」，量 = `kill_person_value_bonus`）。
        self.use_kill_person_value = True
        self.kill_person_value_bonus = 100.0
        #   use_plan_cover_target —— 覆盖目标按**计划**选（`_cover_target_key`），
        #                      而不是按卡面价值/力量。
        self.use_plan_cover_target = True
        #   use_combo_person_cap —— 场上有 N 张联动人时不再出新的联动人（用户 2026-09-26：
        #                      「场上有 3 张联动的情况下，不要出第四张」）。
        self.use_combo_person_cap = True
        self.combo_person_cap = 3
        #   use_combo_cap_byname —— 上限按**同名卡**算（用户 2026-09-26 澄清）：
        #   这张联动人在场 N 张就不再出第 N+1 张；别的联动人（哪怕合计已 ≥ cap）不受牵连。
        #   关掉（消融 `+nocombocapbyname`）回到「按联动人总数」的旧口径。
        self.use_combo_cap_byname = True
        #   use_combo_lane_class / single_lane_combo_cap —— 联动人分「多路 / 单路」
        #   （用户 2026-09-26）：单路（联动费把潮送休息室 / 前列无其他角色）铺第二张
        #   没有第二路可打 ⇒ 同名上限默认 1；多路沿用 `combo_person_cap`。
        #   消融 `+nocombolaneclass` 回到不分档。
        self.use_combo_lane_class = True
        self.single_lane_combo_cap = 1
        #   use_single_lane_dup_value —— 单路联动人的**同名卡**降权/弃牌优先
        #   （用户 2026-09-26）：检索/回收目标优先级大幅下降、丢弃优先级提升。
        #   消融 `+nosinglelanedup`。
        self.use_single_lane_dup_value = True
        #   use_climax_cost_rule —— 弃潮费用（候选全是潮）：手牌潮 ≤ 1 不发动；
        #   ≥ 2 发动，且 3 级前弃斩杀潮、3 级后弃资源潮（用户 2026-09-26）。
        #   use_climax_swap_lv_up —— 换潮人（OnPlay 弃潮 + 回收休息室的潮）在
        #   「手里潮全不合适 + 休息室有合适的潮」时登场优先级提升。
        #   use_any_discard_cx_dump —— ANY 弃牌效果在手牌潮 > 2 时发动门槛放宽。
        #   消融：`+noclimaxcostrule` / `+noclimaxswaplvup` / `+noanydiscarddump`。
        self.use_climax_cost_rule = True
        self.use_climax_swap_lv_up = True
        self.use_any_discard_cx_dump = True
        #   use_lv3_fetch_over_front —— 3 级、斩杀联动已齐时的调度优先级：
        #   优先「有调度效果的角色」→ 其次「应援」→ 低级前排打手降权（用户 2026-09-26）。
        #   消融 `+nolv3fetchpick`。
        self.use_lv3_fetch_over_front = True
        #   use_align_least_loss —— 主阶段末换位时，**前排价值最低的先让位**
        #   （牺牲最小）。消融 `+noalignleast` 回到旧的「价值高的先让位」。
        self.use_align_least_loss = True
        #   use_peek_bottom_to_wr —— 097「Easy revenge!」配合 029 的推底决策
        #   （用户规格 2026-09-26，CSM 特化）：有斩杀联动潮时「看到非潮就推、看到潮停」，
        #   没有斩杀联动潮时「看到什么都推」。消融 `+nopeekbottomwr`。
        self.use_peek_bottom_to_wr = True
        #   use_peek_last_lane_rule —— 097 的顺序规则（用户 2026-09-26）：
        #   **最后一路 029** 攻击时，097 的推底不再留潮（全部推掉）。
        #   消融 `+nopeeklastlane`。
        #   2026-09-26 复核：它与用户规格冲突 —— 规格要求「**任意**一条 097 看到潮都停下、
        #   让 029 先磨」，与是不是最后一路无关；「最后一路」只决定 **029 磨完之后** 的 097
        #   怎么办，而那已由 effects 置的 `_peek_after_mill`（磨过 ⇒ 一律推）覆盖。
        #   ⇒ 默认关闭；需要旧行为时 `+peeklastlane`。
        self.use_peek_last_lane_rule = False
        #   use_center_effect_prio —— 拥有**正在生效的「前列中央」型效果**的角色
        #   优先放到前列中央（用户规格 2026-09-26）／消融 `+nocenterfx`
        self.use_center_effect_prio = True
        #   use_wind_live_power —— 「返」的目标比较用**实时力量**（含本回合临时加攻）
        self.use_wind_live_power = True
        #   use_fetch_before_front —— 先用完**当回合计划内**的调度效果，再出前排打手
        #     （调度也要比收益，不是无脑优先；调度后没有更合适的打手就回到原来那张）
        self.use_fetch_before_front = True
        #   use_heal_b_lane —— 回复卡优先的 B 段（3 级以上、手里没有斩杀人+联动潮）
        self.use_heal_b_lane = True
        #   use_swapper_keep_out_level —— 换潮人禁止放入等级区（软保护）
        self.use_swapper_keep_out_level = True
        #   use_clock_avoid_climax —— 非 0 级时潮不当时计材料（潮是要用的）
        self.use_clock_avoid_climax = True
        #   use_clock_kill_keep —— 等级 >= 2 时斩杀联动人/联动潮留手
        self.use_clock_kill_hold_lv2 = True    # 规格①：**玩家等级** >= 2 时斩杀联动人/潮留手
        self.use_clock_kill_hold = True        # 兼容别名
        #   use_clock_kill_fetch —— lv>=2 且两张 fetch 型斩杀联动人时放一张
        self.use_clock_kill_fetch_pick = True    #（斩杀回合例外，见 `choose_clock_card`）
        #   use_wind_skip_front —— 「返」：我方前列全打得过时不选对方前列为目标
        self.use_wind_skip_front = True
        #   use_wind_cost_tiebreak —— 「返」：多张打不过时优先费用最高的那张
        self.use_wind_cost_tiebreak = True
        #   use_mcq_cost_plan —— 联动「多选一」按成本 + 真实伤害决策（用户 2026-09-26）：
        #   非最后一路选便宜的效果、最后一路选贵而伤害大的那个；X 会展开成真实点数。
        #   消融 `+nomcqcostplan`。
        self.use_mcq_cost_plan = True
        #   use_back_dup_guard —— 换位到后排前检查「后排已有同名」（见 `_back_dup_ok`；
        #                        后排两张同名卡的真正来源是换位，不是放置）。
        self.use_back_dup_guard = True
        #   use_lane_plan —— 前排站位按**收益最大**选（击倒 > 直击空位 > 五五开 > 打不过，
        #   位置加攻计入比较）。关掉 ⇒ 回到旧的「数能压制几路」。
        self.use_lane_plan = True
        # 登场/离场效果收益：默认**关闭**（证据不足，宁可不改默认）。
        #
        # 实测（均为 2500-3000 局，同种子对照）：
        #   权重 1.0（全量）ON 47.9% vs OFF 52.1%   —— 明显负作用
        #   权重 0.35       ON 49.3% vs OFF 50.7%   —— 仍偏负
        #   权重 0.80       ON 51.7% vs OFF 48.3%   —— 本批正
        #   权重 0.80（同种子 171717）ON 48.0% vs OFF 52.0% —— 本批反
        #   权重 0.80（同种子 191919）ON 50.6% vs OFF 49.4% —— 本批正
        # 两批 3000 局结论相反 → **无可靠收益**，不开。
        # 权重扫描非单调（1.0 最差、0.8 最好）说明这不是单纯尺度问题，
        # 而是“效果大的卡”与“力量高的卡”之间的排序本身还没标定好。
        # 变量：play_effect_weight 已就绪，标定后用 +playfx2 开关验证再开。
        self.use_play_effect = False
        self.play_effect_weight = 0.8
    def _correction_veto(self, game, player) -> set:
        """玩家纠正：当前**局面指纹**下被否决的动作键集合（懒加载 + 按 mtime 热更新）。

        规则来自 `train_data/ai_corrections.jsonl`（`ws/ai_corrections.py`），由「AI 模拟策略」
        弹窗里的 ❌ 反馈写入。指纹 = 回合数/阶段/我方手牌/我方场面/资源 ⇒ 只有**同一个局面点**
        才命中，别的局面不会被误伤。关掉：`self.use_corrections = False`（spec `+nocorr`）。
        """
        if not getattr(self, "use_corrections", True):
            return set()
        try:
            from . import ai_corrections as _ac0
            if not _ac0.GLOBAL_ENABLED:
                return set()
        except Exception:
            pass
        try:
            import os as _os
            from .ai_corrections import fingerprint, rules_for_ai, store_path
        except Exception:
            return set()
        cache = getattr(self, "_corr_cache", None)
        if cache is None:
            cache = self._corr_cache = {"path": "", "mtime": -1.0, "rules": {}}
        try:
            p = store_path()
            # 缓存键带上**文件大小**：单条删除后 mtime / size 双保险，规则立刻生效
            _st = _os.stat(p) if _os.path.exists(p) else None
            mt = (float(_st.st_mtime), int(_st.st_size)) if _st is not None else (0.0, 0)
            if cache["path"] != p or cache["mtime"] != mt:
                cache.update({"path": p, "mtime": mt, "rules": rules_for_ai(self)})
        except Exception:
            pass
        try:
            return cache["rules"].get(fingerprint(game, player), set())
        except Exception:
            return set()

    def _correction_prefer(self, game, player) -> list:
        """玩家在同局面**指定的正确动作**（可能是多个，尤其置换可多选）。没有就返回 []。"""
        if not getattr(self, "use_corrections", True):
            return []
        try:
            from . import ai_corrections as _ac1
            if not _ac1.GLOBAL_ENABLED:
                return []
            from .ai_corrections import fingerprint, prefer_map
            return list(prefer_map().get(fingerprint(game, player)) or [])
        except Exception:
            return []

    @property
    def view(self) -> GameView:
        """当前局面的只读快照（GameView）。

        决策函数一律通过它读局面，不直接碰 self.player / self.game——
        GameView 只返回 tuple 和数字，写不回去。执行路径仍用 self.game。

        每次访问都重建：游戏状态一直在变，缓存会过期。构造开销约 1µs，
        相对一局 130ms 可忽略。
        """
        return GameView(self.game, self.player)

    def begin_turn(self):
        """回合开始：定一次基调（《基础策略》二·六）。

        阶段 1 只计算并记录，不改变任何决策——先用它验证判定准不准，
        阶段 2 才把权重接进评分。
        """
        # 本回合出角色计数（_score_play 用它评估「手牌是在被烧掉」）
        self._plays_this_turn = 0
        # 开关：用于 A/B（一侧有基调、一侧无）
        if not getattr(self, "use_directive", True):
            self.directive = Directive(MODE_BALANCE)
            return self.directive
        try:
            self.directive = decide_priority(self.view)
        except Exception:
            self.directive = Directive(MODE_BALANCE)
        obs = getattr(self, "observer", None)
        if obs is not None:
            try:
                obs("directive", self.directive)
            except Exception:
                pass
        return self.directive

    def load_profile(self, profile, cards=None):
        """加载 AI 策略配置；cards 提供时把 combo 卡名解析为卡 ID。"""
        self.profile = profile
        if profile is not None and cards is not None:
            try:
                profile.combo_id_sets = profile.combo_ids(cards)
            except Exception:
                profile.combo_id_sets = []

    def _prio_scale(self) -> float:
        """profile 卡优先级在 **v2 评分路径**里的缩放分母。默认 50.0。

        为什么需要这个开关（本轮修的核心缺陷）：
        `_prio(ci, key)` 返回 `(值-50)//2`，范围 **±25**，但两条路径用法差 50 倍：
          * 旧分支 `_char_value`：`v += self._prio(ci,"play")`     → **±15~25 分**
          * v2 路径 `_score_play`：`s += _prio(...) / 50.0`          → **±0.3~0.5 分**
        而评分表总量级是 ±10，所以 **v2 路径下 profile 的 17 条卡优先级等于没生效**
        （已实测：`profile:8风少钱_llm` 对纯启发式 p=0.873，完全无差异）。

        调小这个分母 = 放大 profile 的影响；50.0 是历史行为（便于回退对照）。
        """
        try:
            return float(getattr(self, "prio_scale", 50.0) or 50.0)
        except Exception:
            return 50.0

    def _prio(self, ci: CardInstance, key: str, default: int = 0) -> int:
        """卡配置的操作优先级加成：0-100 → -25..+25（默认 50 → 0）。

        优先级来源：card_prios（逐卡 ID）> 通用卡规则（按卡属性）> 默认值。
        """
        prof = getattr(self, "profile", None)
        if prof is None:
            return default
        try:
            d = prof.card_prios.get(ci.card.card_id)
        except Exception:
            d = None
        if d and key in d:
            return (d[key] - 50) // 2
        try:
            rv = prof.rule_prio(ci.card, key)
        except Exception:
            rv = None
        if rv is not None:
            return (rv - 50) // 2
        return default

    def _level_key(self) -> str:
        """当前等级策略 key：等级0 时按第一回合先手/后手细分（其余为 level<lv>）。"""
        lv = self.view.my_level
        if lv == 0 and getattr(self.game, "is_first_turn_of_game", False):
            try:
                if self.view.is_first_player:
                    return "level0_first"
                return "level0_second"
            except Exception:
                return "level0"
        return f"level{lv}"

    def _level_prio(self, ci: CardInstance) -> int:
        """等级/回合条件策略的卡优先级加成（strategy_cards[level<key>]）。"""
        if getattr(self, "profile", None) is None:
            return 0
        try:
            k = self._level_key()
            d = self.profile.strategy_cards.get(k) or {}
            default = self.profile.strategy_default.get(k, 50)
            prio = d.get(ci.card.card_id, default)
            return (prio - 50) // 2
        except Exception:
            return 0

    def _battle_prio(self, ci: CardInstance, key: str) -> int:
        """战斗步骤策略的卡优先级加成（strategy_cards[battle_<key>]），
        如攻击顺序（battle_order）等。"""
        if getattr(self, "profile", None) is None:
            return 0
        try:
            d = self.profile.strategy_cards.get(key) or {}
            default = self.profile.strategy_default.get(key, 50)
            prio = d.get(ci.card.card_id, default)
            return (prio - 50) // 2
        except Exception:
            return 0

    def _param(self, name: str, scope: str = ""):
        """读取可执行策略参数。

        作用域链：当前等级 -> 阶段/战斗步骤 -> 全局 -> 参数默认值。
        profile 未加载或没有参数时返回参数表默认值，与加参数前的行为完全一致。
        """
        # 通用参数覆盖（spec `+p:名字=值`）：只影响本函数，其余通道不动。
        # 用于参数扫描 —— 同一基线上只改一个参数（`params:` 规格无法与 `+v2` 组合）。
        _ov = getattr(self, "param_override", None)
        if _ov:
            try:
                if name in _ov:
                    return float(_ov[name])
            except Exception:
                pass
        prof = getattr(self, "profile", None)
        ps = getattr(prof, "params", None) if prof is not None else None
        p = PARAMS.get(name)
        if ps is None or p is None:
            return p.default if p is not None else None
        scopes = []
        if self.player is not None:
            try:
                scopes.append(self._level_key())
            except Exception:
                pass
        if scope:
            scopes.append(scope)
        scopes.append(SC_GLOBAL)
        for sc in scopes:
            d = ps.data.get(sc)
            if d and name in d:
                return d[name]
        # 兜底：该参数允许的其它作用域。用户在 [phase attack] 与
        # [battle declaration] 这类等价段里写，都能读到。
        for sc in p.scopes:
            d = ps.data.get(sc)
            if d and name in d:
                return d[name]
        return p.default

    def _phase_prio(self, ci: CardInstance, key: str) -> int:
        """阶段策略的卡优先级加成（strategy_cards[phase_<key>]）。

        兼容两种历史键写法："phase_main"（新）与 "phasemain"（from_txt 与
        策略编辑器一直在用的写法），避免旧 profile 里的配置失效。
        """
        if getattr(self, "profile", None) is None:
            return 0
        try:
            sc = self.profile.strategy_cards
            d = sc.get("phase_" + key) or sc.get("phase" + key) or {}
            default = self.profile.strategy_default.get(
                "phase_" + key,
                self.profile.strategy_default.get("phase" + key, 50))
            prio = d.get(ci.card.card_id, default)
            return (prio - 50) // 2
        except Exception:
            return 0

    def _maybe_slow(self):
        """慢速模式下在关键动作后暂停；暂停模式下持续等待（便于观察）。"""
        import time
        self._check_pause()
        if self.slow:
            time.sleep(0.8)

    def _check_pause(self):
        """暂停检查：暂停时持续等待直到恢复（在决策/动作点调用，保证即时生效）。"""
        if getattr(self, "paused", False):
            import time
            while getattr(self, "paused", False):
                time.sleep(0.2)

    # ------------------------------------------------------------------ misc decisions
    def _ab_ops(self, ab):
        """一个能力（含 cost 与 body、递归 children）里的 `(op, args)` 列表。"""
        out = []
        stack = list(getattr(ab, "cost", None) or []) + list(getattr(ab, "body", None) or [])
        while stack:
            st = stack.pop()
            out.append((str(getattr(st, "op", "") or ""),
                        [str(x) for x in (getattr(st, "args", None) or [])]))
            stack.extend(getattr(st, "children", None) or [])
        return out

    def _ability_moves_my_char_off(self, ab) -> bool:
        """这个能力是不是「（费用或效果）把**己方**舞台角色移出场上」（结构化，不看 prompt）。

        判据见模块头 `_MOVE_OFF_ZONES` 附近的注释。要点：
          * 费用侧：`SendStageChar` / `SendStageCharToStock` / `SendSelf` …
          * 效果侧：限定己方舞台角色的目标算子 + `MoveCard` 到非舞台区，且无拿牌类算子；
          * **排除**目标是对方角色的能力（`TargetOpponentCharacters` 等）。
        """
        try:
            ops = self._ab_ops(ab)
        except Exception:
            return False
        names = [o for o, _a in ops]
        if any(n in _SEND_STAGE_OPS for n in names):
            return True
        if any(n in _MOVE_OFF_EXCLUDE_OPS for n in names):
            return False
        if any(n in _BUFF_OPS for n in names):
            return False
        if any(n in _OPP_TARGET_OPS for n in names):
            return False
        if not any(n in _OWN_STAGE_TARGET_OPS for n in names):
            return False
        for o, a in ops:
            if o in ("MoveCard", "MoveCards") and a:
                dst = a[0].strip().lower()
                if dst in _MOVE_OFF_ZONES:
                    return True
        return False

    def _effect_moves_off_stage(self, ctx, cards, prompt) -> bool:
        """当前这次选牌是不是「把己方舞台角色移出场上」。

        主判据 = 结构化（`ctx.source` 的能力体/费用）；prompt 关键词只作为补充信号。
        结构化识别是必需的：jp 池 756 条这类能力里 prompt 关键词 0 条命中，未识别就会掉到
        通用分支按 `_select_value` 降序挑人 ⇒ 优先挑到高价值的后排集中/支援（实测 160 分）。
        """
        if _prompt_moves_off_stage(prompt):
            return True
        if not getattr(self, "use_moveoff_struct", True):
            return False
        try:
            src = getattr(ctx, "source", None)
            if src is None:
                return False
            abs_ = list(getattr(getattr(src, "card", None), "abilities", None) or []) \
                + list(getattr(src, "extra_abilities", None) or [])
            for ab in abs_:
                if self._ability_moves_my_char_off(ab):
                    return True
        except Exception:
            pass
        return False

    def choose_cards(self, ctx: EffectContext, cards: List[CardInstance], nmin: int, nmax: int, prompt: str) -> List[CardInstance]:
        if not cards:
            return []
        # 风触发（触发·返）：对方 3 级人/联动空地才选，其他一般不执行
        # 触发回收高潮卡（用户 09-15 修正）：引擎里是「触发·门/选」——prompt 带「触发·」
        # 且候选全是高潮卡。按用户给的优先级：
        #   ① 卡组快更新（剩没几张）→ **不拿**：拿了会把潮带进下一副卡组，压低下一副的压缩率；
        #   ② 默认拿**资源型联动**的潮（检索/回收/抽/回血型，平时就赚）；
        #   ③ 快到斩杀回合（斩杀窗口）才拿**斩杀型**潮；
        #   ④ 其余：**手里没有潮就拿一张**（保底捏一张，不占位子也不亏）；手里已有潮 → 不拿。
        if ("触发·" in (prompt or "")) and cards \
                and all(getattr(c.card, "is_climax", False) for c in cards):
            try:
                if int(self.view.my_deck_count) <= 5:
                    return []                     # 快刷新：别把潮带进下一副卡组
            except Exception:
                pass
            # 前提条件（用户 09-15）：**手里高潮不超过 `climax_hand_max`（默认 2）张**才拿。
            # 潮压在手里 = 不在牌库 ⇒ 自己压缩率上不去，还挤掉本该出人的手牌位。
            try:
                _cvmax = int(self._param("climax_hand_max", SC_MAIN))
            except Exception:
                _cvmax = 2
            try:
                _hand_cx = sum(1 for _c in self.view.my_hand
                               if getattr(_c.card, "is_climax", False))
                if _hand_cx >= _cvmax:
                    return []
            except Exception:
                pass
            _res = []
            for c in cards:
                try:
                    if self._climax_kind(c) == "res":
                        _res.append(c)
                except Exception:
                    pass
            if _res:
                # ② 之内：`+nextcombo` 时优先挑「下回合计划缺的那张联动潮」，
                # 四级优先级本身不动（快刷新/斩杀窗口仍在各自位置生效）。
                if getattr(self, "use_next_combo_plan", False):
                    _want = self._next_combo_want_names()
                    for c in _res:
                        if self._is_planned_climax(c, _want):
                            return [c]
                return [_res[0]]
            _lethal = False
            try:
                _fn = getattr(self, "_is_kill_turn", None)
                _lethal = bool(_fn()) if callable(_fn) else False
            except Exception:
                _lethal = False
            if _lethal:
                for c in cards:
                    try:
                        if self._climax_kind(c) == "kill":
                            return [c]
                    except Exception:
                        pass
            # ④ 其余：手上**一张潮都没有**时拿一张（保底）；已经有潮就不再拿，免得卡手。
            try:
                if not any(getattr(_c.card, "is_climax", False) for _c in self.view.my_hand):
                    return [cards[0]]
            except Exception:
                pass
            return []
        if "触发·返" in (prompt or "") or ("风" in (prompt or "") and "选择" in (prompt or "")):
            # 风触发（触发·返）：对方 3 级人/联动空地才选，其他一般不执行
            return self._wind_choice(cards, nmin, nmax)
        # 用户规格（2026-09-26）：`GFL/SZ11-021` 那类「从**手牌**把角色**放置到舞台**」
        # 的效果 ⇒ 目标优先选**斩杀联动人**，其次**费用高**的（该角色本回合还会 +2000）。
        # 开关 `use_place_stage_pick`；prompt 形如「选手牌最多1张自己等级以下的角色放置到舞台」。
        if getattr(self, "use_place_stage_pick", True) \
                and ("放置" in (prompt or "")) and ("舞台" in (prompt or "")) \
                and not ("丢弃" in (prompt or "") or "舍弃" in (prompt or "")
                         or "弃" in (prompt or "")):
            try:
                def _place_key(c):
                    _v = 0.0
                    _cd = getattr(c, "card", c)
                    if self._is_kill_combo(c):
                        _v -= 1000.0                     # 斩杀联动人：绝对优先
                    elif self._has_combo_ability(c):
                        _v -= 500.0                      # 其他联动人：次之
                    _v -= float(getattr(_cd, "cost", 0) or 0) * 10.0
                    _v -= float(getattr(_cd, "power", 0) or 0) / 100.0
                    return _v
                _ranked = sorted(cards, key=_place_key)
                return list(_ranked[:max(1, int(nmax))])
            except Exception:
                pass
        # 丢弃场景：选低价值卡丢；选卡场景：优先低级联动 / 高攻低费。
        is_discard = ("丢弃" in (prompt or "") or "舍弃" in (prompt or "")
                      or "弃" in (prompt or ""))
        if is_discard and getattr(self, "discard_level_curve", True):
            # 弃牌看「等级价值曲线」（见 `_discard_value`）：不能简单「等级低优先」，
            # 早期手里积压的高级牌同样打不出去，也是负担。
            _cur = min(int(getattr(self.player, "level_number", 0) or 0), 3)
            # 用户规格（2026-09-26）：候选**全是高潮卡**时（045 / 096 的费用就要求弃潮），
            # 没有"别弃潮"的余地 ⇒ 保护分让位；否则门槛（100 / 500）永远过不去，
            # 引擎拿到空列表 ⇒ 这类效果一次都不会发动。
            try:
                _all_climax = all(getattr(getattr(x, "card", x), "is_climax", False)
                                  for x in cards)
            except Exception:
                _all_climax = False

            # 用户规格（2026-09-26）：弃潮费用（候选全是潮）在**手牌潮 ≤ 1 张**时
            # 不该发动 —— 弃掉就没潮了；≥ 2 张才发动。
            try:
                _hand_cx = sum(1 for _c in (self.player.hand or [])
                               if getattr(getattr(_c, "card", _c), "is_climax", False))
                # `level_number` 就是等级（等级区 1 张 = 1 级，最多 3 张）
                _my_lv = int(getattr(self.player, "level_number", 0) or 0)
                _cx_rule = bool(getattr(self, "use_climax_cost_rule", True))
                _any_rule = bool(getattr(self, "use_any_discard_cx_dump", True))
                # ANY（无限制）弃牌的候选 = 全部手牌
                _all_hand = len(cards) >= max(1, len(self.player.hand or []))
            except Exception:
                _hand_cx, _my_lv = 99, 0
                _cx_rule = _any_rule = _all_hand = False
            if _all_climax and _cx_rule and _hand_cx <= 1:
                return []

            def _dl(c):
                d = self._discard_loss(c, _cur)
                if _all_climax and _cx_rule:
                    # 用户规格：3 级前**以斩杀联动潮为目标**、3 级后**以资源联动潮为目标**
                    # ⇒ 用绝对优先（大额负分），保证目标潮确实排在首位。
                    try:
                        _k = self._climax_kind(c)
                        if (_my_lv < 3 and _k == "kill") or (_my_lv >= 3 and _k == "res"):
                            d -= CLIMAX_COST_TARGET_PRIORITY
                    except Exception:
                        pass
                # 用户规格（2026-09-26）：单路联动人的冗余同名卡优先丢
                # （留着没有第二路可打）。
                try:
                    if self._single_lane_dup(c):
                        d -= SINGLE_LANE_DUP_DISCARD_BONUS
                except Exception:
                    pass
                # `+nextcombo`：下回合计划要用的卡（联动人 / 联动潮）别丢
                if getattr(self, "use_next_combo_plan", False):
                    try:
                        if self._next_combo_keep(c):
                            d += NEXT_COMBO_KEEP_BONUS
                    except Exception:
                        pass
                if getattr(self, "use_discard_keep_climax", True):
                    # 用户规格（2026-09-26）：弃牌代价**别丢联动潮** —— 074 的标准线是
                    #   「把潮以外的手牌当代价」；潮没了，斩杀人拿到手也打不出联动。
                    try:
                        if self._discard_keep_climax(c) and not _all_climax:
                            d += DISCARD_KEEP_CLIMAX_BONUS
                    except Exception:
                        pass
                return d

            ranked = sorted(cards, key=_dl)
            # 支付费用是**可选**的：连「损失最小」的那张都还很值钱时，就宁可不用这个
            # 效果。用户实测：为了检索一张 Easy Revenge! 而弃掉 Why so Delicate?
            # Power（现在就能出、值 315 分）是亏的 —— 引擎侧 `PayCost` 拿到空列表
            # 会判定支付失败，整个效果不执行。
            try:
                if (prompt or "").startswith("支付费用") and ranked:
                    # OnPlay 用**独立的、更宽松的**门槛：登场效果只在那一刻发动一次，
                    # 错过就永远没了；而起动能力每回合都能再发、错过几乎没有代价。
                    # 原先把两者混在一个 `paycost_skip_loss` 里，于是「省手牌」在 act 上
                    # 赚到的便宜，被 OnPlay 上错过的场面优势抵掉了 —— 单局审查实测：
                    # Forming an Alliance, Himeno 的 OnPlay 被整个跳过（手上有 5 张可弃牌），
                    # 而用户判断那一步「应该丢弃发动」。
                    _trig = str(getattr(ctx, "trigger", "") or "")
                    _key = ("paycost_skip_loss_onplay"
                            if _trig.startswith("OnPlay") else "paycost_skip_loss")
                    _skip = float(self._param(_key, SC_MAIN))
                    if _any_rule and _all_hand and _hand_cx > 2:
                        # 用户规格：手牌潮 > 2 张时，ANY 弃牌效果优先级提升
                        # （顺手把用不掉的潮当费用处理掉）。
                        _skip *= ANY_DISCARD_CX_SKIP_SCALE
                    if _skip > 0 and self._discard_loss(ranked[0], _cur) > _skip:
                        return []
            except Exception:
                pass
        elif is_discard:
            ranked = sorted(cards, key=lambda c: self._select_value(c))
        else:
            # 用户规格（2026-09-26）：**赋予类效果**（`GainAbility`/`GainEffect`，如
            # `GFL/SZ11-006 UMP9` 的「打倒对手时…」）选**自己场上的角色**为目标时，应按
            # 「谁最可能**打倒对手**」来选 —— 实测原逻辑按 `_select_value` 取最高，把能力
            # 赋给了后排型集中卡（1000 力），而能打倒对手的 6500 力打手被排到最后。
            try:
                _grant = False
                _ab0 = getattr(ctx, "current_ab", None)
                if _ab0 is not None:
                    _blob0 = self._steps_flat(getattr(_ab0, "body", None) or [])
                    _grant = ("GainAbility" in _blob0) or ("GainEffect" in _blob0)
                if _grant and getattr(self, "use_stage_target_pick", True) and cards \
                        and all(str(getattr(c, "zone", "") or "") == "stage" for c in cards):
                    _game = getattr(self, "game", None)
                    _p = self.player

                    def _target_key(c):
                        _v = 0.0
                        if str(getattr(c, "state", "") or "") != "stand":
                            _v += 500.0                 # 横置 ⇒ 打不了
                        if self._is_back_support(c):
                            _v += 400.0                 # 后排型 ⇒ 基本打不倒人
                        _pos = None
                        for _pp in CENTER_STAGE:
                            if _p.stage.get(_pp) is c:
                                _pos = _pp
                                break
                        if _pos is not None and _game is not None:
                            try:
                                _f = _game.front_facing(_p, _pos)
                            except Exception:
                                _f = None
                            if _f is not None:
                                if int(getattr(c, "power", 0) or 0) < int(getattr(_f, "power", 0) or 0):
                                    _v += 300.0         # 打不过对位
                                else:
                                    _v -= 200.0         # 能打倒 ⇒ 最优先
                        _v -= float(getattr(c, "power", 0) or 0) / 100.0
                        return _v

                    return list(sorted(cards, key=_target_key)[:max(1, int(nmax))])
            except Exception:
                pass
            # 用户规格（2026-09-26 选 A）：手里全是错潮时，检索/回收直接拿换潮人（死局唯一解）。
            try:
                if getattr(self, "use_climax_swap_lv_up", True):
                    _sw_need = [c for c in cards
                                if self._is_climax_swapper(c) and self._climax_swap_needed(c)]
                    if _sw_need:
                        return _sw_need[:1]
            except Exception:
                pass
            # 拿卡（检索 / 回收）：在价值上叠加「同名重复惩罚」—— 场上已经有一张
            # 同名牌时，再拿一张的边际收益远低于面值（用户实测：场上已有 In a Break，
            # 检索又拿一张，等于白拿）。`_duplicate_penalty` 正是这个语义。
            _want = set()
            if getattr(self, "use_next_combo_plan", False):
                try:
                    _want = self._next_combo_want_names()
                except Exception:
                    _want = set()
            # 用户规格（2026-09-19）：**拥有「登场检索/回收角色」效果的斩杀联动人**发动该
            # 效果时，选择的目标**也应该是斩杀联动人**。"出场费用允许" = 它确实登场了
            # （`zone == "stage"`、费用已付）⇒ 这条规格才算数；从休息室/回忆区等非登场
            # 路径发动时不适用。
            # 用户规格（2026-09-19 选 C）：**斩杀准备期**（`_kill_window()`）拿牌时，
            # 无论来源是哪个效果，都优先取斩杀联动人 —— 起因是 028 的起动能力
            # （`SearchDeck 等级≥2 角色`）会拿 10000 力量的 `CSM/S96-074` 而不是
            # 6500 的斩杀联动人 029（后者被「非斩杀回合 −100」压住）。
            _kill_ready = False
            if getattr(self, "use_kill_window_pick", True):
                try:
                    _kill_ready = bool(self._kill_window())
                    if not _kill_ready:
                        # `_kill_window()` 的 lv3 分支只看**手牌**有没有斩杀人；但斩杀人已经
                        # **在场上**同样是「斩杀准备期」（推演⑥：029 全在场、手里只剩潮 ⇒
                        # 判据 False ⇒ 结果拿了 10000 力量的 074 而不是 029）。这里补上。
                        _p = self.player
                        _lvl = int(getattr(_p, "level_number", 0) or 0)
                        _have = (any(self._is_kill_combo(c) for c in _p.hand)
                                 or any(self._is_kill_combo(c)
                                        for c in _p.all_stage_chars()))
                        _kill_ready = bool(_lvl >= 2 and _have)
                    if not _kill_ready and getattr(
                            self, "use_kill_ready_hand_climax", True):
                        # 用户规格（2026-09-19 二次确认，口径＝**联动潮在手牌**）：手上
                        #   捏着某个斩杀联动人的联动潮，而牌库/休息室里取得到那个人 ⇒
                        #   同属斩杀准备期（"潮在手，等人来"）。潮在休息室/费用区/场上
                        #   **不算**：那不保证拿得回来，会把所有拿牌无差别倾斜到斩杀人身上。
                        try:
                            _kill_ready = bool(
                                int(getattr(self.player, "level_number", 0) or 0) >= 2
                                and self._kill_hand_climax_partner_reachable())
                        except Exception:
                            _kill_ready = False
                except Exception:
                    _kill_ready = False

            # 用户规格（2026-09-26）：3 级、斩杀联动已齐 ⇒ 调度目标换优先级
            try:
                _lv3_set_ready = bool(
                    getattr(self, "use_lv3_fetch_over_front", True)
                    and self._kill_set_ready())
            except Exception:
                _lv3_set_ready = False
            _src_kill_fetch = False
            if getattr(self, "use_kill_fetch_target", True):
                try:
                    _src = getattr(ctx, "source", None)
                    _src_kill_fetch = bool(
                        _src is not None
                        and str(getattr(_src, "zone", "") or "") == "stage"
                        and self._is_kill_combo_fetch_person(_src))
                except Exception:
                    _src_kill_fetch = False

            # 「选 1 张放进费用区」（074 的 `ChooseCardsFromTargets` → `MoveCard Stock`，
            #   prompt 形如「Any：放入Stock；放入Hand」）：斩杀人 / 联动潮不该进费用区。
            _avoid_stock = bool(getattr(self, "use_stock_avoid_key", True)) and \
                ("stock" in (prompt or "").lower()
                 and "hand" in (prompt or "").lower())
            # 用户规格（2026-09-26）：**从休息室选卡进费用区底部**（prompt
            # 「选择要放入库存底部的卡」）时，优先选 0 级打手当费用材料。
            # 只在候选**全部来自休息室**时生效 —— 回忆区版本（`MemoryToStockBottom`
            # 的「选择要放入库存底部的回忆区卡」）不适用。
            _wr_stock_bottom = False
            if getattr(self, "use_wr_stock_bottom_lv0", True) \
                    and ("库存底部" in (prompt or "") or "库存区下方" in (prompt or "")):
                try:
                    _wr_stock_bottom = all(
                        str(getattr(c, "zone", "") or "") == "waitingroom" for c in cards)
                except Exception:
                    _wr_stock_bottom = False

            def _pick_key(c):
                v = self._select_value(c)
                try:
                    v -= float(self._duplicate_penalty(c, self.view))
                except Exception:
                    pass
                # `+nextcombo`：下回合计划缺的那张潮 ⇒ 加成。**这个出口覆盖所有来源**：
                # 触发效果 / 高潮联动 / 非高潮联动拿到的选牌都走这里（用户第 3 条）。
                if _want:
                    try:
                        if self._is_planned_climax(c, _want):
                            v += NEXT_COMBO_PICK_BONUS
                    except Exception:
                        pass
                if _src_kill_fetch:
                    # 多一张斩杀联动人 = 多一路斩杀 / 联动资源。量级要压过等级与费用差
                    # （3 级 2 费的人天然比 0 级人低 200+ 分）以及 `_duplicate_penalty`
                    # 的同名惩罚（用户规格是"目标也应该是斩杀联动人"，不留余地）。
                    # 用户 2026-09-19 二次确认：**被拿的那张费用付得起才拿** ⇒
                    # 付不起的候选（哪怕也是斩杀联动人）照旧按面值排。
                    try:
                        if self._is_kill_combo(c) and self._kill_fetch_payable(c):
                            v += KILL_FETCH_PICK_BONUS
                    except Exception:
                        pass
                if _kill_ready:
                    # 多一张斩杀联动人 = 多一路斩杀（与 §四十二 同一取向，但**不看来源**）。
                    try:
                        if self._is_kill_combo(c):
                            v += KILL_WINDOW_PICK_BONUS
                    except Exception:
                        pass
                if _wr_stock_bottom:
                    try:
                        if self._is_lv0_fighter(c):
                            v += WR_STOCK_LV0_PICK_BONUS
                    except Exception:
                        pass
                if _avoid_stock:
                    # 「放进费用区」= 换 1 点费用资源；斩杀人/联动潮进费用区是纯浪费
                    #   （否则检索拿到 029 也会在这一步被塞进费用区）。
                    try:
                        _is_cx = bool(getattr(getattr(c, "card", None), "is_climax", False))
                        if self._is_kill_combo(c) or (_is_cx and self._discard_keep_climax(c)):
                            v -= STOCK_AVOID_KEY_BONUS
                    except Exception:
                        pass
                # 用户规格（2026-09-26）：卡组构成**没有前排的资源型联动**时，资源型打手
                # （CSM/S96-095 那类：能打 + 自带回收/检索）的检索/回收优先级优于其他同级
                # 前排打手。前置条件由 `_deck_has_front_res_combo()` 判定（与等级无关，
                # 早期找 095 也要优先，所以放在 lv3 分支之外）。
                if getattr(self, "use_res_fighter_pick", True):
                    try:
                        if (not self._deck_has_front_res_combo()
                                and self._is_res_fighter(c)):
                            v += RES_FIGHTER_PICK_BONUS
                    except Exception:
                        pass
                # 用户规格（2026-09-26）：3 级且**斩杀联动已拿齐**时，剩下的调度机会
                # 不该花在「低级前排打手」上 ——
                #   ① 优先**有调度效果的角色**（继续滚资源）；② 其次**应援**；
                #   ③ 纯低级打手降权。
                # 用户规格（2026-09-26，检索 7 项之⑤）：**有调度能力的卡**在检索时普遍加分。
                # `_fetch_effect_tier` 早就分了级，但加分原先只写在下面的 `_lv3_set_ready`
                # 分支里 ⇒ 0~2 级检索时调度型卡（IDW 那类 act 看顶检索）完全没体现。
                # 这里加**通用**加分，且只在 `not _lv3_set_ready` 时生效，避免与 3 级分支叠加。
                if not _lv3_set_ready and getattr(self, "use_fetch_tier_pick", True):
                    try:
                        # 排除已有**专用加分**的两类，避免双重加分：
                        # 资源型打手（`RES_FIGHTER_PICK_BONUS`）与斩杀联动人（`KILL_*`）。
                        # 实测：095 若叠上本项会破坏 `_verify_resfighter.py` 的面值对照。
                        _ft = 0 if (self._is_res_fighter(c) or self._is_kill_combo(c)) \
                            else self._fetch_effect_tier(c)
                        if _ft >= 2:
                            v += FETCH_TIER2_PICK_BONUS
                        elif _ft == 1:
                            v += FETCH_TIER1_PICK_BONUS
                    except Exception:
                        pass

                if _lv3_set_ready:
                    try:
                        _cc = getattr(c, "card", c)
                        if getattr(_cc, "is_character", False):
                            _tier = self._fetch_effect_tier(c)
                            if _tier >= 2:
                                v += FETCH_PERSON_PICK_BONUS          # 稳定检索/回收
                            # 用户规格（2026-09-26）：玩家 0 级时的「0 级 + 时计 cost + 检索」角色 ——
                            # 不值得为多打一次付时计费出场（手牌没有第二张时宁可少打一次）。
                            if getattr(self, "use_lv0_clock_fetch_guard", True):
                                try:
                                    if (int(getattr(self.player, "level_number", 0) or 0) == 0
                                            and self._is_lv0_clock_fetch(c)
                                            # 用户口径：付不起费（出场也拿不到检索 =白浪费登场效果），
                                            # 且手牌没有第二张同名卡 ⇒ 不为多打一次而硬出。
                                            and not self._can_pay_lv0_fetch(c)
                                            and self._same_name_in_hand(c) <= 1):
                                        v -= LV0_CLOCK_FETCH_PENALTY
                                except Exception:
                                    pass
                            # 用户规格（2026-09-26）：**同名已够用就不再拿**（手牌+场上已有 3 张同名 ⇒
                            # 第 4 张没有边际价值；029 这类回收经常撞上这个）。
                            if getattr(self, "use_same_name_enough", True):
                                try:
                                    _nmc = str(getattr(getattr(c, "card", c), "name", "") or "")
                                    _have = sum(1 for _x in (list(getattr(self.player, "hand", None) or [])
                                                             + list(self.player.all_stage_chars()))
                                                if str(getattr(getattr(_x, "card", _x), "name", "") or "") == _nmc)
                                    if _nmc and _have >= 3:
                                        v -= SAME_NAME_ENOUGH_PENALTY
                                except Exception:
                                    pass
                            # 用户规格（2026-09-26）：调度效果**现在能兑现**（牌库/休息室有货）⇒ 出场优先
                            if getattr(self, "use_fetch_ready_play", True):
                                try:
                                    if self._fetch_target_available(c):
                                        v += FETCH_READY_PLAY_BONUS
                                except Exception:
                                    pass
                                # 用户规格（2026-09-26）：单路联动人且手上/后排没有同名 ⇒ 优先拿
                                if getattr(self, "use_single_lane_fetch", True):
                                    try:
                                        if (self._combo_lane_single(c)
                                                and not self._single_lane_present(c)):
                                            v += SINGLE_LANE_FETCH_BONUS
                                    except Exception:
                                        pass
                                # 用户规格（2026-09-26）：会限制我方使用事件的角色 —— 手里还有事件时把它压后
                                if getattr(self, "use_event_lock_order", True):
                                    try:
                                        if self._grants_event_lock(c) and self._hand_has_event():
                                            v -= EVENT_LOCK_PLAY_PENALTY
                                    except Exception:
                                        pass
                            elif _tier == 1:
                                v += FETCH_BRAINSTORM_PICK_BONUS      # 集中/看顶：算调度但优先级低
                            elif self._cx_assist(c):
                                v += ASSIST_PICK_BONUS
                            elif int(getattr(_cc, "level", 0) or 0) <= 1 \
                                    and not self._has_combo_ability(c):
                                v -= LOW_FRONTER_PICK_PENALTY
                    except Exception:
                        pass
                # 用户规格（2026-09-26）：**主动寻找换潮人** —— 手里潮全不合适、而它自己的
                # 目标区域（045 休息室 / 005 卡组）里有能换的潮时，检索/回收优先拿它。
                # 与登场加分共用 `use_climax_swap_lv_up` 开关（消融 `+noclmaxswap`）。
                if getattr(self, "use_climax_swap_lv_up", True):
                    try:
                        if self._is_climax_swapper(c) and self._climax_swap_needed(c):
                            v += SWAP_FETCH_BONUS
                    except Exception:
                        pass
                return v
            ranked = sorted(cards, key=_pick_key, reverse=True)
        # 「支付费用：从等待室选择卡牌」类（S96-054 的 OnPlay 把休息室 1 张送牌库底）：
        # 不能用 `_select_value` 挑最低 —— 它给「等级高、暂时出不了」的主战卡打最低分
        # （实测 lv3 主战 Aki = -175，而 lv1 的 In a Break = 160），于是埋掉的正是将来
        # 要用的主力。改按「等级低优先，同级价值低优先」：低等级卡到了高等级阶段本来
        # 就是被淘汰的那批。
        _pc = prompt or ""
        if _pc.startswith("支付费用") and (
                "等待室" in _pc or "waiting room" in _pc.lower()
                or "bottom" in _pc.lower()):
            # 这个成本是把休息室的卡放进**时钟区**（调色），不是丢到牌库底 ——
            # 选卡规则见 `_color_pick_order`：优先补缺颜色的角色卡，其次补缺颜色的卡，
            # 斩杀联动人 / 高潮卡 / 事件卡留着用，不挑同色重复的角色卡。
            ranked = self._color_pick_order(cards)
        # 加攻 / 赋予效果选目标（用户 09-15 00:31）：不是"谁力量高就给谁"，而是**边际价值**——
        # 这一点力量能把某个对位从"打不过"翻成"打得过"、或从"被打倒"翻成"不倒"时最值钱；
        # 缺口大得翻不动时，加给谁都是白给（差分信号，见 §15.6 的教训）。
        if ("攻击力" in (prompt or "") or "power" in (prompt or "").lower()
                or "力量" in (prompt or "") or "魂" in (prompt or "")):
            front = [c for c in cards if c.zone == "stage" and c in self.view.my_front]
            if front:
                _band = float(self._param("buff_swing_band", SC_ATTACK))

                def _buff_key(c):
                    swing = 0.0
                    try:
                        _foe = self.game.front_facing(self.player, _pos(self.player, c))
                        if _foe is not None:
                            _gap = abs(int(getattr(c, "power", 0) or 0)
                                       - int(getattr(_foe, "power", 0) or 0))
                            if _gap <= _band:
                                swing = _band - _gap      # 缺口越小，这一点加成越可能翻盘
                            if int(getattr(c, "power", 0) or 0) > int(getattr(_foe, "power", 0) or 0):
                                swing += 1.0              # 已经打得过：加攻只买保险
                    except Exception:
                        pass
                    return (swing, self._select_value(c))

                _ordered = sorted(front, key=_buff_key, reverse=True) \
                    if not getattr(self, "legacy_attack_value", False) \
                    else sorted(front, key=self._select_value, reverse=True)
                ranked = _ordered + [c for c in ranked if c not in front]
        # 选择"己方场上角色"为目标（如拉后/加攻/赋予能力）：优先站立的前排角色——
        # 这些效果通常给攻击者，站立前排本回合能攻击，收益最大（UMP9 拉后等）
        # 「把己方角色移出场上」类效果（送进费用区 / 送回忆区 / 回手牌…）：
        # 与加 buff **语义相反** —— 应该优先挑本回合已经不能攻击的角色。把站立前排
        # 送走等于白丢一次攻击，以及那一次攻击能赚到的费用与触发。实测
        # CSM/S96-067（Why so Delicate? Power）的 OnAttack 触发 43 次里，28 次把
        # 站立前排送进了费用区（含 7 次主战 Aki），而候选里本来就有 42 个已横置/
        # 后排/已被打倒的人可选。用户策略：不送后排、不送还没打过攻击的人，
        # 在剩下的人里挑价值最低的。
        elif (not is_discard and cards
              and all(getattr(c, "zone", "") == "stage" for c in cards)
              and all(c in self.view.my_chars for c in cards)
              and getattr(self, "move_off_prefer_idle", True)
              and self._effect_moves_off_stage(ctx, cards, prompt)):
            def _gone_rank(c):
                st = getattr(c, "state", "")
                if c not in self.view.my_front:
                    return 2                  # 后排一律不送（哪怕已横置）—— 用户策略
                if st == "reverse":
                    return 0                  # 已被打倒，反正要离场
                if st == "rest":
                    # 用户 09-15（第二次修正）：能留场的只有**常驻力量 ≥ 7000**的角色——
                    # 低于这个数，下回合大概率被对位击倒，留着也留不住。
                    # 没有这种角色时，就送"攻击力最低、且没有倒置效果的已横置前排"
                    # （排序键见下面的 ranked：同 rank 内按「无倒置效果 → 力量低」优先）。
                    # 对照开关 spec `+nolowstay`（退回"只送已被打倒的"）。
                    if not getattr(self, "move_off_low_stay_ok", True):
                        return 2              # 对照：只送已被打倒的
                    return 2 if self._stays_alive(c) else 1
                # 前排站立：还没打第一次攻击 → 不送。
                return 2
            if all(_gone_rank(c) >= 2 for c in cards):
                # 全是「还能打」的人（站立前排 / 后排 / 横置但留得住）。
                if nmin and int(nmin) > 0:
                    # **强制费用（nmin>0）不能弃权**：引擎侧 `SendStageChar` 等费用算子是
                    # `if len(chosen) < n: return rem, False` —— 弃权 = 费用没付成 =
                    # 整个效果失败。所以这里必须挑人：先前排、再后排，各自
                    # 「已被打倒 → 没有倒置效果 → 常驻力量低」。
                    def _forced_key(c):
                        _front = 0 if c in self.view.my_front else 1     # 后排放最后（用户策略）
                        _rev = 1 if self._has_reverse_effect(c) else 0
                        return (_front, _rev, self._persistent_power(c))
                    ranked = sorted(cards, key=_forced_key)
                else:
                    return []                 # 可选（nmin=0）：全是还能打的人 → 宁可不执行
            def _gone_key(c):
                # 同 rank 内：**没有倒置效果**的优先（有倒置效果的送走就白丢那个效果），
                # 其次**攻击力最低**（用户口径：常驻力量低的先送）。
                _rev = 1 if self._has_reverse_effect(c) else 0
                return (_gone_rank(c), _rev, self._persistent_power(c))
            ranked = sorted(cards, key=_gone_key)
        # 「横置己方角色」类费用（prompt 里带「横置」且候选全是自己舞台上的角色）：
        # 方向与加 buff **相反** —— 用户策略：横置「这回合本来不会攻击的人」才划算。
        #   后排站立：本来不攻击（除非带 BackRowDirectAttack），下回合自动恢复 → 首选；
        #   前排站立：横置它 = 少一次攻击（而每次攻击自带 +1 费 + 伤害 + 触发）→ 最次选。
        # 实测反例：这条分支之前落到下面「优先站立前排」的通用分支，等于专挑要打的人横置。
        # 对照开关：`rest_cost_idle_first=False`（spec `+norestrang`）退回旧行为。
        elif (not is_discard and cards
              and all(getattr(c, "zone", "") == "stage" for c in cards)
              and all(c in self.view.my_chars for c in cards)
              and _prompt_rests_stage(prompt)):
            _idle_first = _rest_cost_idle_first(self)

            def _rest_rank(c):
                st = getattr(c, "state", "")
                if st in ("rest", "reverse"):
                    return 0                      # 反正攻击不了（引擎通常已把它排除）
                if not _idle_first:
                    return 0                      # 对照：退回旧的「站立前排优先」
                if c not in self.view.my_front:
                    return 1                      # 后排：本来不攻击，横置零损失
                return 2                          # 站立前排：横置 = 少一次攻击
            ranked = sorted(cards, key=lambda c: (_rest_rank(c), self._select_value(c)))
        elif (not is_discard and cards
              and all(getattr(c, "zone", "") == "stage" for c in cards)
              and all(c in self.view.my_chars for c in cards)):
            stand_front = [c for c in cards
                           if c in self.view.my_front and c.state == "stand"]
            if stand_front:
                ranked = sorted(stand_front, key=self._select_value, reverse=True) + \
                         [c for c in ranked if c not in stand_front]
        # 选卡场景：场上/手牌没有集中（Brainstorm）角色时，优先选集中卡。
        #
        # 例外（用户 2026-09-19）：**来源是「登场检索/回收角色」的斩杀联动人**时让位 ——
                pass
        # 这条是**硬重排**（直接替换 ranked），会压过 `_pick_key` 里 +500 的「优先取斩杀
        # 联动人」加成。推演实测（`_diag_aki_lv3_scenario.py` ⑤）：休息室 `[029, 028]` 时
        # AI 拿了集中卡 028，把真正的斩杀联动人 029 留在休息室。
        _skip_brain_prio = False
        if getattr(self, "use_kill_fetch_target", True):
            try:
                _s = getattr(ctx, "source", None)
                _skip_brain_prio = bool(
                    _s is not None
                    and str(getattr(_s, "zone", "") or "") == "stage"
                    and self._is_kill_combo_fetch_person(_s))
            except Exception:
                _skip_brain_prio = False
        # 斩杀准备期同样让位（实测：074 的检索里 029 拿了 +500 仍是全场最高分，
        #   却被集中卡硬重排挤出前 4）。用 `locals()` 取，避开分支作用域。
        if not _skip_brain_prio and locals().get("_kill_ready") \
                and getattr(self, "use_kill_ready_brain_yield", True):
            _skip_brain_prio = True
        if not is_discard and not _skip_brain_prio and not any(
                self._is_brainstorm(c) for c in
                list(self.view.my_chars) + list(self.view.my_hand)):
            brain = [c for c in cards if self._is_brainstorm(c)]
            if brain:
                ranked = sorted(brain, key=self._select_value, reverse=True) + \
                         [c for c in ranked if c not in brain]
        n = min(nmax, len(ranked))
        if n < nmin:
            n = nmin
        return ranked[:n] if n > 0 else []

    def _persistent_power(self, ci) -> int:
        """**常驻**力量——判断"留着能不能活"用的力量（用户 09-15 第三次修正）。

        力量有三个栏位（`ws/game.py:119` 的 `ci.power` 构成，`ws/effects.py::GainPower` 决定
        进哪个栏位）：

        | 栏位 | 含义 | 算不算常驻 |
        |---|---|---|
        | `card.power` | 卡面 | ✅ |
        | `cont_power` | **永效果 / 应援 / 光环**（`ctx.cont_mode`，含只在自回合或只在对方回合生效的永效果）| ✅ |
        | `power_opp_bonus` | **跨回句**（跨到对方回合结束，`_opp_ttl_of` → `_opp_bonus_ttl`）|
        | `power_bonus` | **只到本回合结束**的临时加攻（集中 / 事件 / 攻击时 buff）| ❌ |

        用户口径原文：「攻击常驻应该包括其他的效果永久加攻，比如说自身的永效果加攻、直到对方
        回合结束还在生效的加攻、只在对方回合生效的加攻、应援或光环的加攻」。
        所以常驻 = `card.power + cont_power + power_opp_bonus`，**只排除** `power_bonus`。
        """
        _c = getattr(ci, "card", None)
        return (int(getattr(_c, "power", 0) or 0)
                + int(getattr(ci, "cont_power", 0) or 0)
                + int(getattr(ci, "power_opp_bonus", 0) or 0))

    def _stays_alive(self, ci) -> bool:
        """下回合大概率能存活吗（用户 09-15 第二次修正：常驻力量 ≥ 7000）。

        低于这个数，下回合几乎一定被对位击倒 ⇒ 留着也留不住 ⇒ 可以拿去换 +1 费。
        """
        return self._persistent_power(ci) >= 7000

    def _has_reverse_effect(self, ci) -> bool:
        """这个角色有"被倒置时触发"的效果吗（送走它就白丢这个效果，故选目标时排后）。"""
        try:
            return any(self._has_trigger(ci, t)
                       for t in ("OnReversed", "OnReversedInBattle", "OnBattleReverse"))
        except Exception:
            return False

    def _stay_value_low(self, ci) -> bool:
        """兼容旧名："留不住"= 常驻力量 < 7000（见 `_stays_alive`）。"""
        return not self._stays_alive(ci)

    def _wind_choice(self, cards: List[CardInstance], nmin: int, nmax: int) -> List[CardInstance]:
        """风触发（触发·返：让对方 1 个角色回手牌）决策——用户 09-15 修正：

        **一般不执行**（把对方角色拿回手牌等于送他资源，且我方的 `触发·返` 通常另有用法）；
        只有对方场上有**高费 / 高攻击**角色（我方同列打不过）时才执行——那是解场。
        目标直接选：① 我方打不过的**前排**威胁；② 对方的**后排应援**（拔掉支援）。
        """
        opp = self.game.other(self.player)
        candidates = [c for c in cards if c.zone == "stage" and c.owner is opp]
        # 用户规格（2026-09-26）：我方前列**全部打得过** ⇒ 不把对方**前列**当目标
        # （没有威胁可解，返前排纯属送对手资源）；后排应援/集中仍可拔。
        if getattr(self, "use_wind_skip_front", True):
            try:
                if self._all_front_covered():
                    candidates = [c for c in candidates if _pos(opp, c) in BACK_STAGE]
            except Exception:
                pass
        if not candidates:
            return []
        # 用户规格（2026-09-26）：前排若存在**多张打不过**的角色 ⇒ 优先返**费用最高**的那张。
        # 用极小权重（0.01 × 费用）只作**同分决胜**，不干扰既有档位（相邻档差 ≥ 0.5）。
        _unbeaten = []
        if getattr(self, "use_wind_cost_tiebreak", True):
            for _ci in candidates:
                try:
                    _pp = _pos(opp, _ci)
                    if _pp in BACK_STAGE:
                        continue
                    _mn = self.view.stage_at(_pp)
                    if _mn is None or self._live_power(_mn) < self._live_power(_ci):
                        _unbeaten.append(_ci)
                except Exception:
                    continue
        _multi_unbeaten = len(_unbeaten) >= 2
        best, best_score = None, 0.0
        for ci in candidates:
            sc = 0.0
            try:
                pos = _pos(opp, ci)
                cl = getattr(ci.card, "cost", 0) or 0
                if cl >= 2:
                    sc += 2.0                       # 高费角色：打掉/回手都不亏
                if not (pos in BACK_STAGE):
                    _mine = self.view.stage_at(pos)
                    if _mine is None or self._live_power(_mine) < self._live_power(ci):
                        sc += 3.0                   # 我方同列打不过 → 解除威胁
                if self._is_support(ci) or self._is_back_support(ci):
                    sc += 2.5                       # 对方后排应援/集中：拔掉最值
                if self._live_power(ci) >= 7000:
                    sc += 2.0
                if _multi_unbeaten and ci in _unbeaten:
                    sc += 0.01 * int(getattr(ci.card, "cost", 0) or 0)   # 同分决胜：费用最高者优先
            except Exception:
                continue
            if sc > best_score:
                best, best_score = ci, sc
        return [best] if best is not None else []

    def _select_value(self, ci: CardInstance) -> int:
        """选卡偏好：非斩杀回合优先低级联动卡 / 高攻低费卡。"""
        c = ci.card
        v = 0
        if c.is_character:
            # 手牌等级曲线：等级高于自己的卡现在打不出来，只占手牌位。自己等级越低，
            # 囤高等级卡越亏——弃牌 / 换牌时应该优先处理它们（实测卡组 20% 是 lv3 卡，
            # lv0-2 阶段全积压在手里，能出的角色不到 1 张）。
            try:
                _my_lv = int(self.view.my_level)
                if c.level > _my_lv:
                    v -= 30 * min(c.level - _my_lv, 3)
            except Exception:
                pass
            # 任务目标卡：联动人的前置条件正需要它（如「回忆区有 Devil Hunter, Himeno」），
            # 弃牌 / 换牌时应当保住 —— 实测这类卡被弃 11 次，是它离开手牌的最大去向，
            # 而它的卡面价值（lv0 低力量）根本挡不住那条「丢弃 Devil Hunter|Demon 手牌」。
            try:
                for _z, _nm, _need, _owner in self._combo_task_board(self.view):
                    # 判据必须与出场/效果路径一致：`_nm` 是**原始条件文本**
                    # （`NameEquals Devil Hunter, Himeno` / `HasTrait …` / 颜色 / 等级），
                    # 朴素子串匹配对真实条件永远失配 —— 实测「这类卡在检索池里出现 48 次
                    # 只被拿走 4 次」的真因就在这里，不是卡面价值拼不过强卡。
                    if _nm and self._task_target_matches(c, _nm) \
                            and self._task_owner_usable(_owner, self.view, _z, _nm):
                        v += float(self._param("combo_task_bonus", SC_MAIN)) * 40 \
                            * self._task_level_scale(self.view)
                        break
            except Exception:
                pass
            v += c.power // 100 - c.cost * 40
            # 用户规格（2026-09-26，检索 7 项之⑥）：**换潮人**在需要换潮时计入选牌价值。
            # `_is_climax_swapper` 早已识别（实测维克托 = True），但权重原先只在**出场**加分
            # （`SWAP_DEPLOY_BONUS`）里 ⇒ 检索里只有 5 分、名次 39/50。
            if getattr(self, "use_swap_fetch_base", True):
                try:
                    if self._is_climax_swapper(c) and self._climax_swap_needed(c):
                        v += SWAP_FETCH_BASE_BONUS
                except Exception:
                    pass

            # 用户规格（2026-09-26，检索 7 项之⑦）：**同名够用就不再拿**（通用版）。
            # 既有的 `use_same_name_enough` 只写在 `_lv3_set_ready` 分支里 ⇒ 0~2 级检索时
            # 同名卡可以无限拿（实测手上 4 张 AK-12 仍拿第 5 张）。
            if getattr(self, "use_same_name_pick", True):
                try:
                    _nm7 = str(getattr(getattr(c, "card", c), "name", "") or "")
                    if _nm7:
                        _hv7 = 0
                        for _x7 in (list(getattr(self.player, "hand", None) or [])
                                    + list(self.player.all_stage_chars())):
                            if str(getattr(getattr(_x7, "card", _x7), "name", "") or "") == _nm7:
                                _hv7 += 1
                        if _hv7 >= 3:
                            v -= SAME_NAME_PICK_PENALTY
                except Exception:
                    pass
            # 用户规格（2026-09-26，检索 7 项之①）：**条件加力要计入选牌价值** ——
            # `_select_value` 原先只看卡面 `c.power`，于是 `GFL/SZ11-016 M16A1`
            # （cont/GiveSelf：场上≥2 其他人形 ⇒ +8000，实战 9500 力）在检索里只值 5 分。
            # 用 `_gain_of_full` 递归估算常驻自加力（与出场评分同一把尺），取各位置最大值
            # （= 放对位置时的力量）；只认 `GiveSelf`，`GiveAll` 是给别人的光环不算。
            # 用户规格（2026-09-26，检索 7 项之④）：**自带终结能力**的卡
            # （`GFL/SZ11-003 M4A1`：Encore 阶段 `Burn(2)`）在 2~3 级优先拿。
            # 早期（0~1 级）拿到 lv3 终结卡会卡手 ⇒ 只在 `my_level >= 2` 加分。
            # 用户规格（2026-09-26，检索 7 项之④，**按口径重做**）：
            # 口径②「**高潮联动斩杀人**的优先级高于非高潮联动的斩杀人」。
            # 判据 = 斩杀窗口 ＋ 斩杀人 ＋ 有联动潮；**非窗口不加分**，
            # 所以不影响任务卡（2 级优先凑条件）等既有层次。
            # 复核依据：`tools/_calib_burn_window.py` —— M4A1 本就是高潮联动斩杀
            # （联动潮「向下一个前线」），而既有机制在窗口内只是「不倒扣 100」。
            if getattr(self, "use_kill_window_lv3_pick", True):
                try:
                    if self._kill_window() and self._is_kill_combo(c) \
                            and self._combo_climax_names(c):
                        v += KILL_WINDOW_LV3_PICK_BONUS
                except Exception:
                    pass

            if getattr(self, "use_burn_finisher_pick", False):  # 旧判据（Burn），已废弃
                try:
                    # **只在 3 级**加分（用户规格的层次：2 级优先凑任务条件，3 级终结优先）。
                    # 早先试过 `>= 2`：实测会把 2 级的任务卡从名次 1 挤到 7
                    # （`_verify_task_level_rank.py` 两个断言红）。
                    # 也试过排除 `_is_kill_combo` 的卡：不行 —— 该判据把自带 Burn 的 M4A1
                    # 也算作斩杀联动人（它靠 Encore Burn，不是靠联动潮），会把它一起排除。
                    # 判据：**没有联动能力** ⇒ 才是「自带终结技」。
                    # 前两版都误伤：`not _is_kill_combo` 与 `not _combo_climax_names`
                    # 都把自带 Burn 的 M4A1 一起排除（`CSM/S96-029`/`074` 那类联动人
                    # 靠联动潮斩杀、已有专用加分，本项不该叠加）。
                    if int(getattr(self.view, "my_level", 0) or 0) >= 3 \
                            and self._has_burn_op(c):
                        v += BURN_FINISHER_PICK_BONUS
                except Exception:
                    pass

            # 用户规格（2026-09-26，检索 7 项之②）：**手牌减费**类卡
            # （`cont InHand` + `LoseLevel`，如 `GFL/SZ11-037 可露凯`）——
            # 它在手牌里自我减级，等于比卡面更容易出，而原先只有 -50 分。
            if getattr(self, "use_hand_level_down_pick", True):
                try:
                    _lvd = False
                    for _ab in (getattr(getattr(c, "card", c), "abilities", None) or []):
                        if str(getattr(_ab, "kind", "") or "") != "cont":
                            continue
                        if str(getattr(_ab, "trigger", "") or "") != "InHand":
                            continue
                        _stk2 = list(getattr(_ab, "body", None) or [])
                        while _stk2:
                            _s3 = _stk2.pop()
                            if str(getattr(_s3, "op", "") or "") == "LoseLevel":
                                _lvd = True
                                break
                            _stk2.extend(getattr(_s3, "children", None) or [])
                        if _lvd:
                            break
                    if _lvd:
                        v += HAND_LEVEL_DOWN_PICK_BONUS
                except Exception:
                    pass

            # 用户规格（2026-09-26，检索 7 项之③）：**覆盖触发图标**类卡。
            # `GFL/SZ11-010 ST AR-15` 的 cont/GiveAll 把全队触发图标改成「风」——
            # 在风触发卡组里是核心件，而它在检索里原本只有 -40 分（AI 从不拿）。
            if getattr(self, "use_icon_override_pick", True):
                try:
                    _icon_ov = False
                    for _ab in (getattr(getattr(c, "card", c), "abilities", None) or []):
                        _stk = list(getattr(_ab, "body", None) or [])
                        while _stk:
                            _s2 = _stk.pop()
                            if str(getattr(_s2, "op", "") or "") == "OverrideTriggerIconEffect":
                                _icon_ov = True
                                break
                            _stk.extend(getattr(_s2, "children", None) or [])
                        if _icon_ov:
                            break
                    if _icon_ov and self._deck_has_wind_trigger():
                        v += ICON_OVERRIDE_PICK_BONUS
                except Exception:
                    pass

            if getattr(self, "use_self_gain_in_pick", True):
                try:
                    _cc = getattr(c, "card", c)
                    if getattr(_cc, "is_character", False):
                        _best_gain = 0
                        for _ab in (getattr(_cc, "abilities", None) or []):
                            if str(getattr(_ab, "kind", "") or "") != "cont":
                                continue
                            if str(getattr(_ab, "trigger", "") or "") not in (
                                    "GiveSelf", "GiveSelfEverywhere", "GiveSelfAnywhere"):
                                continue
                            for _p in (0, 1, 2, 3, 4):
                                try:
                                    _best_gain = max(_best_gain,
                                                     int(self._gain_of_full(_ab, _p)))
                                except Exception:
                                    pass
                        if _best_gain > 0:
                            v += _best_gain // 100
                except Exception:
                    pass
            # 低级联动（L0/L1 OnClimaxCombo）：优先选
            if c.level <= 1 and self._has_combo_ability(ci):
                v += 150
            # 斩杀卡：非斩杀回合不优先
            if self._is_kill_combo(ci) and not self._kill_turn():
                v -= 100
            # 用户规格（2026-09-26）：**换潮人** —— 手牌潮全不合适、休息室里有合适的潮时，
            # 它出场就能把废潮换成能用的潮 ⇒ 登场优先级提升。
            try:
                _swap_ok = (getattr(self, "use_climax_swap_lv_up", True)
                            and self._is_climax_swapper(ci)
                            and self._climax_swap_needed(ci))
                if _swap_ok:
                    v += CLIMAX_SWAP_LV_BONUS
            except Exception:
                pass
        elif c.is_climax:
            # 潮的持有价值（用户策略：区分斩杀联动潮与资源联动潮）——
            #   * 斩杀潮只在斩杀窗口（斩杀回合 / 接近 3 级）捏 1 张，其余时刻不留：
            #     它现在打不出去，占着手牌位还压低卡组压缩率。
            #   * 资源联动潮随时能用（检索/回收/抽牌），长期保留。
            #   * 手牌潮数超过上限就整体贬值，让弃牌/换牌优先清潮过来。
            v += 40
            _kind = self._climax_kind(ci)
            if _kind == "kill":
                if self._kill_window():
                    v += 60
                elif not self._kill_combo_self_fetch(ci):
                    # 非斩杀期不留斩杀潮（占手牌位、压低牌库高潮密度）。
                    # 但配套斩杀人自带找卡/回收/检索时不必捏——它能把潮自己找回来。
                    v -= 20
            elif _kind == "res":
                v += 40
            if self._combo_partner(c):
                v += 60          # 场上/手牌已有联动人：配套潮必留
            elif self._combo_partner(c, deep=True):
                v += 30          # 联动人还在牌库：也留，但不如已上手的确定
            try:
                _n_cl = sum(1 for x in self.view.my_hand
                            if getattr(getattr(x, "card", None), "is_climax", False))
                _cap = int(self._param("climax_hand_max", SC_MAIN) or 2)
                if _n_cl > _cap:
                    v -= 25 * (_n_cl - _cap)
            except Exception:
                pass
        elif c.is_event:
            v += 60
        v += self._prio(ci, "play") + self._prio(ci, "keep") // 2   # 配置：选卡偏好
        v += self._level_prio(ci)   # 配置：等级/回合条件（0级分先手/后手）策略卡优先级
        return v

    _CLIMAX_LOGIC = ("&&", "&&&", "||", "|||", "|")
    # 「潮名文本」的**条件**连接符（到此为止）。注意**不含单竖线 `|`**：
    # `A|B` 是「A 或 B 两张潮」的并列（`OnClimaxPlay Name A|B`），要拆开而不是丢弃。
    _CLIMAX_STOP = ("&&", "&&&", "||", "|||")
    # 需要自己在前排参与战斗才能触发的触发器（联动能力是这些时，角色不能放后排）
    _FRONT_TRIGGERS = ("OnAttack", "OnAttackEnd", "OnReverseOpponent", "OnReversed",
                       "OnCancel", "OnOpponentReverse", "OnTriggerCheck", "OnThisAttackCanceled")

    # 注意：`_ab_combo_climax_names` 里的 `walk` 是嵌套函数，向 `names` 累积
    # **只能用 `names.update(...)` / `names.add(...)`**（方法调用），不能用
    # `names |= ...`：增强赋值会把它变成 walk 的局部变量 ⇒ UnboundLocalError，
    # 而外层的 try/except 会把它吞成"这张卡没有联动"（实测漏判数暴涨 5 倍）。
    def _climax_names_from_text(self, s) -> set:
        """从一段潮名文本里取出名字集合（`|` 并列拆开，`&&`/`||` 截断）。

        原先把单竖线 `|` 也当逻辑符 ⇒ `OnClimaxPlay Name A|B` 整段被丢弃，
        jp 池一整类真联动漏判。这里与 `_cond_values` 的 `|` 语义对齐。
        """
        s = str(s or "")
        for tok in self._CLIMAX_STOP:
            p = s.find(tok)
            if p >= 0:
                s = s[:p]
        out = set()
        for part in re.split(r"(?<!\|)\|(?!\|)", s):
            part = part.strip()
            if part:
                out.add(part)
        return out

    def _ab_combo_climax_names(self, ab, own_names=None) -> set:
        """单个能力块中指定的具体高潮卡名（真联动条件）。检测：
        1) OnSpecificClimaxPlay trigger 内嵌的高潮名（如 与『○○』联动）
        2) body 中 If ['Climax', '<高潮名>']（高潮区放置指定高潮，主流写法）
        3) LocationContains Climax + NameEquals（高潮区存在指定名高潮）
        仅按潮的种类（HasTrigger）触发或无条件触发的不算联动。"""
        names = set()
        t = ab.trigger or ""
        # `OnOther*`（如 `OnOtherAttacks`）= **别的卡**攻击/登场时的响应 ⇒ 它里面的
        # `If ['Climax', <名>]` 说的是「别人联动时高潮区有 X 才做某事」，那是**支援**，
        # 不是本卡自己的 CX 联动。反例：EN 卡表 `CSM/S96-097`「Easy Revenge!」——
        # 它是对 `S96-029`（Aki）攻击的支援效果，被判成「要 Unseathed Sword of
        # Determination」而误报成联动人（用户指出它没有【CXコンボ】标识）。
        # 真联动的触发一定是本卡自己的时机：自身攻击（OnAttack）或指定潮登场。
        # **不按 trigger 判**「别人的时机」—— 实测反例 `RZ/S55-011`：
        #   trigger='OnOtherAttacks' + `If ['ClimaxInZone 剣撃']` + `If ['FrontRowSelf']`
        #   卡原文「あなたのキャラがアタックした時、クライマックス置場に「剣撃」があり、
        #   前列にこのカードがいるなら…」⇒ 条件要求**本卡在前列**，是本卡自己的 CX 联动，
        #   按 trigger 排会误伤。真正的判据是**作用域**（见 walk 里的 under_other）：
        #   潮名条件被 `IfOther/IfTarget + NameEquals <别的卡>` 包住时，才是帮别的卡。
        if "OnSpecificClimaxPlay" in t:
            names |= self._climax_names_from_text(
                t.split("OnSpecificClimaxPlay", 1)[-1])
        # jp 解析把「指定潮名」写在 **trigger 修饰词**里的另一种写法：
        # `trigger = "OnClimaxPlay Name 私たちのステージ！"`（`If ['Climax', …]`
        # 之外的形式）。不认它 ⇒ jp 池 **955 张**真联动被漏判 —— 它们的卡原文
        # 明写 `【自】【CXコンボ】 …「私たちのステージ！」が置かれた時…`，
        # 于是联动保护 / 潮保留 / 任务板在这一大批卡上全部失效。
        if "OnClimaxPlay" in t:
            _rest = t.split("OnClimaxPlay", 1)[-1].strip()
            _rest = re.sub(r"^Name\s+", "", _rest).strip()
            names |= self._climax_names_from_text(_rest)
        # `PlacedBy <名>` = 「通过 <名> 的效果被放置到舞台时」。名字是潮名时，
        # 这张卡的效果就挂在那张潮上（联动）。实测一批 `BD/W95-005`、
        # `GU/W88-042`、`HBR/W103-069`、`LSP/W92-053` 等因此漏判。
        # 不过滤「名字是不是潮」：AI 侧拿不到全池潮卡表；多收一个卡名的副作用是
        # `_combo_partner` 无匹配（无害）、必要时多保护一次（保守方向）。
        for _m in re.finditer(r"PlacedBy\s+(.+?)(?=\s*(?:&&|\|\||$))", t):
            names |= self._climax_names_from_text(_m.group(1))

        # 复用引擎的 op 归一表：解析产物里存在小写/变体写法（`if`、`Sendself`…），
        # 引擎求值时已归一，但 AI 直接读 `st.op` 会失配 ⇒ 这里也归一。
        # （实例：`LSP/W92-034` 的 `if ['Climax', …]` 小写 ⇒ 整卡漏判。）
        try:
            from .effects import _normalize_op
        except Exception:
            def _normalize_op(x):
                return x

        # 注：曾试过「出现高潮区相关操作（TargetLocation Climax / SendClimax /
        # TargetBrainstormed）就把同段 `NameEquals` 都收作潮名」，能修
        # `SAO/S51-E078`、`GBF/S134-091`，但**过收**：csm 池真联动人 13→15，
        # 多出的 `CSM/S96-042` 要的 `Dreamlike` 池里根本没有那张潮。
        # 该判据已回退（只修 2-3 张，却会污染 `_combo_climax_names` 的语义，
        # 而它被 `_next_combo_keep` / `_combo_partner` 消费）。
        def walk(steps, under_other=False):
            nonlocal names          # `names |= …` 是赋值，必须声明外层变量
            for st in steps:
                args = st.args
                _opn = _normalize_op(str(getattr(st, "op", "") or ""))
                _uo = under_other
                # `IfOther/IfTarget + NameEquals <别的卡>` ⇒ 这一段是「针对某张别的卡」
                # 的支援，里面的潮名不是本卡的联动对象。
                if _opn in ("IfOther", "IfTarget") \
                        and any(str(a) == "NameEquals" for a in args):
                    # `IfOther NameEquals <自己的名字/别名>` = 「自己（以别名）…时」，
                    # 是本卡自身的条件（实测 `SHS/W98-040`：别名「理想の女の子 恵」
                    # 由本卡 `GainName` 授予）⇒ 不能当成「别的卡」。
                    _otherish = True
                    if own_names:
                        _hit_own = False
                        for _ai2, _av2 in enumerate(args):
                            if str(_av2) != "NameEquals" or _ai2 + 1 >= len(args):
                                continue
                            _want2 = str(args[_ai2 + 1])
                            if any(_want2 in _o or _o in _want2 for _o in own_names):
                                _hit_own = True
                        _otherish = not _hit_own
                    if _otherish:
                        _uo = True
                _op = _opn
                # 潮名出现在**费用操作**的参数里：`PayCost ['1','CXZoneNamedToWR',
                # 'ドキドキ星']` —— 「把高潮区的『ドキドキ星』送休息室」是联动的
                # 费用，同样指定了潮名（实测 `BD/W47-082` 因此漏判）。
                # 注意 `CXZoneNamedToWR` 是 **args 的元素**（不是操作名）：
                # `PayCost ['1','CXZoneNamedToWR','ドキドキ星']` ⇒ 要扫 args，
                # 取它**下一个**元素作为潮名。
                for _k, _v in enumerate(args):
                    if (not _uo) and str(_v).startswith("CXZoneNamed") \
                            and _k + 1 < len(args):
                        names |= self._climax_names_from_text(str(args[_k + 1]))
                if _opn in ("If", "IfTarget", "IfOther", "IfTargetAll"):
                    joined = " ".join(str(a) for a in args)
                    # JP 池的**压缩式**写法：`If ['ClimaxInZone 魔人の日常']`
                    # （jp_effect.py:790 / :1074 等；EN/CN 池写成 `If ['Climax', <名…>]`）。
                    # 不认它 ⇒ JP 池 1642 张联动卡的「联动潮名」全为空 ⇒
                    # 「留联动潮 / 把联动人算进配合」的策略在 JP 池完全失效。
                    # 名可含空格（`魔人の日常`），到 `|` / `&` 复合分隔符为止。
                    for _a in args:
                        for _m in re.finditer(r"ClimaxInZone(?:OrWR)?\s+([^|&]+)",
                                              str(_a)):
                            _nm = _m.group(1).strip()
                            if _nm:
                                names.add(_nm)
                    # `If ['Climax', <名…>]`；潮名条件也可能内联在**复合条件串中间**：
                    #   `If ['Compare','CardsInClock','5','OrLess','&&','If','Climax',"Devil's",'Rampage']`
                    #   （csm `CSM/S96-016`，卡原文带 CxCombo 标识却漏判）
                    # 只接受「args[0] 就是 Climax」或「Climax 前一个是 If」两种位置，
                    # 以免把 `LocationContains Climax 5 NameEquals X` 里的区域参数误当潮名。
                    # `If [<潮名>]` 单参数形态（省略 `Climax` 关键字）：只收含非 ASCII
                    # 字符的名字，避免把 `MyTurn` / `Other` 这类纯 ASCII 条件关键字
                    # 当成潮名（实测 `LSS/W53-086`：`If ['繋がっている3人']`）。
                    if len(args) == 1 and not _uo:
                        _only = str(args[0])
                        # 必须**不含空格**：含空格的单参数是「op + 参数」形式
                        # （`MemoryHasName デビルハンター姫野`、`ClimaxInZone 覚悟の抜刀`），
                        # 那是别的条件、不是潮名 —— 不加这一层会过收（实测
                        # `CSM/S96-029` 的潮名从 1 个变 3 个）。
                        if _only and " " not in _only and not _only.isascii():
                            names |= self._climax_names_from_text(_only)
                    for _ci, _a in enumerate(args):
                        if str(_a) != "Climax" or _uo:
                            continue
                        _prev = str(args[_ci - 1]) if _ci else ""
                        # 潮名可以出现在复合条件中间：`… && Climax <名>`（前一个是
                        # `&&`/`||`）或内联 If（前一个是 `If`）。排除 `LocationContains*`
                        # 那种「区域参数」位置。
                        if _ci and _prev not in ("If", "&&", "&&&", "||", "|||"):
                            continue
                        parts = []
                        for _b in args[_ci + 1:]:
                            s = str(_b)
                            if s in self._CLIMAX_STOP:
                                break
                            parts.append(s)
                        if parts:
                            names |= self._climax_names_from_text(" ".join(parts))
                    # 形态③：`LocationContains <区域=Climax> … NameEquals <潮名>`。
                    # **必须确认 LocationContains 的区域参数就是 Climax**：
                    # 否则 `If Climax X && LocationContains Memory 2 NameEquals Y`
                    # 会把回忆区里的卡名 Y 当成潮名（实测 `CSM/S96-084` 就把事件卡
                    # 「Easy Revenge!」收成了潮名 —— 它其实只是联动的前置任务卡）。
                    _lc_i = args.index("LocationContains") if "LocationContains" in args else -1
                    _lc_zone = str(args[_lc_i + 1]).strip().lower() \
                        if 0 <= _lc_i < len(args) - 1 else ""
                    if _lc_zone == "climax" and not _uo \
                            and any(str(a) == "NameEquals" for a in args[_lc_i + 1:]):
                        i = args.index("NameEquals", _lc_i + 1)
                        parts = []
                        for a in args[i + 1:]:
                            s = str(a)
                            if s in self._CLIMAX_STOP:
                                break
                            parts.append(s)
                        if parts:
                            names |= self._climax_names_from_text(" ".join(parts))
                if getattr(st, "children", None):
                    walk(st.children, _uo)

        walk(ab.body)
        return names

    def _combo_climax_names(self, ci) -> set:
        """该角色所有能力中指定的具体高潮卡名（真联动条件）。

        入参**卡片实例或卡对象都接受**：内部统一取 `base = getattr(ci, "card", ci)`
        （与 `_next_combo_keep` / `_combo_partner` / `_climax_aliases` 同款写法）。
        原先直接写 `ci.card.abilities`，传卡池的 `Card` 会抛 AttributeError，而外层
        `except` 静默吞掉 ⇒ 表现为「这张卡没有联动」而不是报错（`probe_combo_list.py`
        第一版就因此误报四个卡组联动人全为 0）。
        """
        names = set()
        base = getattr(ci, "card", ci)
        _own = {str(getattr(base, "name", "") or "")}
        for _a0 in (getattr(base, "aliases", None) or []):
            _own.add(str(_a0))
        _own.discard("")
        for ab in (getattr(base, "abilities", None) or []):
            names |= self._ab_combo_climax_names(ab, _own)
        return names

    def _card_wants_center(self, ci) -> bool:
        """这张卡是否有**正在生效**的「前列中央」型效果（用户规格 2026-09-26）。

        判据 = 卡的能力体里出现 `InLocation …MiddleCenterStage/CenterStage`
        （`_ab_requires_center`，与「选打击手」共用同一判据），且该能力的前置 `If`
        条件当前成立 —— 即用户说的**正在生效**（不是纸面上写着的条件）。

        这类效果（例如 CSM/S96-091 的「前列中央 +2000」）只有站到中央才吃得到，
        所以放位时应当优先占中央。开关 `use_center_effect_prio`（默认开）。
        """
        if not getattr(self, "use_center_effect_prio", True):
            return False
        try:
            # 「大活躍」：对手攻击时若此卡在**前列中央**则改为正面攻击
            #   jp 池解析为 `Tag 大活躍`（jp_effect.py:10845/16939），
            #   其它池可能写成 `GainSpecialEffect GreatPerformance`。
            #   它只有站到中央才生效 ⇒ 拥有它就优先占中央。
            _cd0 = getattr(ci, "card", ci)
            for _ab0 in (getattr(_cd0, "abilities", None) or []):
                _stack0 = [getattr(_ab0, "body", None), getattr(_ab0, "cost", None),
                           getattr(_ab0, "text", None)]
                while _stack0:
                    _st0 = _stack0.pop()
                    if _st0 is None:
                        continue
                    if isinstance(_st0, (list, tuple, set)):
                        _stack0.extend(_st0)
                        continue
                    if isinstance(_st0, str):
                        if "大活躍" in _st0 or "GreatPerformance" in _st0:
                            return True
                        continue
                    _op0 = str(getattr(_st0, "op", ""))
                    _ar0 = [str(x) for x in (getattr(_st0, "args", None) or [])]
                    if _op0 == "Tag" and any("大活躍" in _a for _a in _ar0):
                        return True
                    if _op0 in ("GainSpecialEffect", "GainKeyword", "GainMarker") \
                            and any("GreatPerformance" in _a for _a in _ar0):
                        return True
                    _ch0 = getattr(_st0, "children", None)
                    if _ch0:
                        _stack0.append(_ch0)
            ctx = None
            for ab in (getattr(getattr(ci, "card", ci), "abilities", None) or []):
                if not self._ab_requires_center(ab):
                    continue
                if ctx is None:
                    try:
                        from .effects import EffectContext as _EC
                        ctx = _EC(self.game, self.player, ci, self)
                    except Exception:
                        ctx = False
                if ctx:
                    _ok = True
                    try:
                        from .effects import _eval as _fx_eval
                        for st in (getattr(ab, "body", None) or []):
                            if str(getattr(st, "op", "")) not in ("If", "IfTarget", "IfOther"):
                                continue
                            _args = [str(x) for x in (getattr(st, "args", None) or [])]
                            # 「站到中央才生效」正是这条判据要达成的**目标**，不是前提：
                            # `If(InLocation MiddleCenterStage)` 在自己还没站到中央时恒为假，
                            # 拿它当否决条件会让判据**永远 False**。实测 `GFL/SZ11-086
                            # 陨炎苏尔`：`cont/GiveSelf: If(InLocation MiddleCenterStage)
                            # → GainPower(3000)` ⇒ 之前 `_card_wants_center` 一直 False，
                            # 登场后从不挪到前列中央（用户 2026-09-26 报告）。
                            _blob = " ".join(_args)
                            if ("InLocation" in _blob or "CenterStage" in _blob
                                    or "FrontStage" in _blob):
                                continue
                            if _args and not _fx_eval(ctx, _blob):
                                break
                    except Exception:
                        _ok = True          # 求值不了 ⇒ 保守当作生效（有位置效果就占中央）
                    if _ok:
                        return True
                else:
                    return True             # 拿不到上下文也保守当作生效
            return False
        except Exception:
            return False

    def _ab_requires_center(self, ab) -> bool:
        """能力体是否要求自己位于前排（InLocation CenterStage/MiddleCenterStage），
        如 M4A1 的『高潮区有『向下一个前线』且此卡位于前列』。"""
        front_loc = ("CenterStage", "MiddleCenterStage", "FrontStage")

        def walk(steps):
            for st in steps:
                args = st.args or []
                for i, a in enumerate(args):
                    if str(a) != "InLocation":
                        continue
                    if i > 0 and str(args[i - 1]) == "Not":
                        continue          # "不在前排" 条件
                    if i + 1 < len(args) and str(args[i + 1]) in front_loc:
                        return True
                if getattr(st, "children", None):
                    if walk(st.children):
                        return True
            return False

        return walk(ab.body)

    def _combo_needs_front(self, ci: CardInstance) -> bool:
        """该角色的联动能力是否要求自己在前排：① 触发器是战斗类
        （OnAttack 等）；② 联动条件含 InLocation CenterStage 位置限定
        （如 M4A1）。两者都没有 = 效果在后排也能触发，可保护性放后排且
        开潮照常。"""
        for ab in ci.card.abilities:
            if not self._ab_combo_climax_names(ab):
                continue
            trig = ab.trigger or ""
            if any(ft in trig for ft in self._FRONT_TRIGGERS):
                return True
            if self._ab_requires_center(ab):
                return True
        return False

    def _front_unsafe(self, ci: CardInstance) -> bool:
        """放前排是否会被打：存在空前排位且同位对面角色攻击力 ≥ 自己（保守，
        不计应援）。"""
        opp = self.game.other(self.player)
        my_power = ci.power + (getattr(ci, "power_bonus", 0) or 0)
        for pos in CENTER_STAGE:
            if self.view.stage_at(pos) is not None:
                continue
            foe = opp.stage[pos]
            if foe is not None and foe.power + (getattr(foe, "power_bonus", 0) or 0) >= my_power:
                return True
        return False

    def _is_back_combo(self, ci: CardInstance) -> bool:
        """后排型联动人：联动效果不要求在前排触发（可安全放后排）。"""
        return (self._has_combo_ability(ci)
                and not self._combo_needs_front(ci))

    def _pick_beat_char(self, pool, center_open, first_turn: bool):
        """在可选角色 × 可放位置里，挑「对位打得赢」的组合。

        只在 use_beat 开关打开时由旧分支调用（用于 A/B 对照：验证收益到底来自
        「对位能不能打赢」这一条知识，还是来自枚举架构本身）。
        打分 = _char_value（保留旧启发式的卡面价值）+ 对位余量奖励，
        所以不会把旧逻辑的判断整体推翻，只是补上「位」这个维度。
        """
        if first_turn and center_open:
            poss = [CENTER_STAGE[0]]
        else:
            poss = list(center_open)
        if not poss or not pool:
            return None
        best, best_s = None, None
        for c in pool:
            base = float(self._char_value(c))
            for pos in poss:
                s = base + self._beat_value(c, pos, self.view) * 30.0
                if best_s is None or s > best_s:
                    best, best_s = (c, pos), s
        if best is None:
            return None
        return ("char", best[0], best[1])

    def _beat_value(self, ci, pos: int, view) -> float:
        """把 ci 放到 pos 后，对位能不能打赢——打不赢的前排位是浪费。

        用户的规则：「UMP9 的击倒拉后效果要给能击倒的对象」。UMP9 登场给同伴
        一个 `OnReverseOpponent → Rest + MoveToOpenPosition`（打倒对手后把前排
        同伴拉回后排），这个效果只有在**真的打赢**时才触发。所以前排站位不是
        有力量就行，必须对得上对面那个角色。

        用余量而不是裸值比：WS 的战斗里双方都可能吃到高潮/助太刀/应援加成，
        500 以内的优势太容易翻盘（下面分档）。不负责算那些加成——保守估计。
        """
        foe = view.facing(pos)
        if foe is None:
            # 对位空着 = **直击**（伤害照发、自己不会被倒）—— 用户规格：把打不过的角色
            # 移到对方有空位的地方。旧写法返回 0（「不加不减」）等于看不见这份收益。
            if getattr(self, "use_lane_plan", True):
                return float(self._param("lane_w_direct", SC_MAIN) or 0) / 100.0
            return 0.0
        mine = self._power_at(ci, pos)
        theirs = int(getattr(foe, "power", 0) or 0)
        margin = mine - theirs
        if margin >= 2000:
            return 1.2                    # 稳赢
        if margin >= 500:
            return 0.7                    # 能赢但有翻盘风险
        if margin >= 0:
            return 0.2                    # 五五开
        if self._kill_combo_needs_win(ci) or self._has_pull_back_ally():
            return -1.2                   # 打不赢又指望靠胜战吃饭：白站
        return -0.9                       # 打不赢

    def _kill_combo_needs_win(self, ci) -> bool:
        """这张卡的收益靠「打倒对手」触发（倒置联动 / 倒置时收益）。"""
        for ab in getattr(ci.card, "abilities", None) or []:
            if (_trig_has(getattr(ab, "trigger", ""), "OnReverseOpponent")
                    or _trig_has(getattr(ab, "trigger", ""), "OnBattleWin")):
                return True
            for st in getattr(ab, "body", None) or []:
                if getattr(st, "op", "") == "OnReverseOpponent":
                    return True
        return self._has_op(ci, "OnReverseOpponent")

    def _assist_synergy(self, ci, pos: int, view) -> float:
        """同列后排有应援卡时，这个前排角色额外值多少。

        应援是「后列 → 同列前列」（引擎 BACKSTAGE_FRONT），所以前排角色的
        实际力量要算上背后那张应援——用户说的「应援是给前面的角色加攻击」。
        早先 _power_at 看不到这部分，会把「背后有应援的 3000 力角色」
        当成普通 3000 力（实际是 3000+1500）。
        """
        if pos not in CENTER_STAGE:
            return 0.0
        bpos = {0: 3, 2: 4}.get(pos)
        if bpos is None:
            return 0.0
        sup = self.player.stage.get(bpos)
        if sup is None:
            return 0.0
        gain = 0
        for ab in getattr(sup.card, "abilities", None) or []:
            if getattr(ab, "kind", "") != "cont" \
                    or getattr(ab, "trigger", "") != "Assist":
                continue
            if not self._aura_hits(ab, ci):
                continue
            base = self._gain_of(ab, -1) or 500
            gain = max(gain, base * max(1, int(getattr(ci.card, "level", 0) or 0)))
        return min(2.0, gain / 1000.0)

    def _has_combo_ability(self, ci: CardInstance) -> bool:
        """联动角色：效果里指定了具体高潮卡名称（OnSpecificClimaxPlay /
        If ['Climax', 高潮名] / LocationContains Climax NameEquals）。
        仅按潮的种类（HasTrigger）触发或无条件触发的不算联动角色。"""
        return bool(self._combo_climax_names(ci))

    def _combo_cap_blocks(self, ci, p=None) -> bool:
        """用户规格（2026-09-26）：「场上有 3 张**同名**联动人时，不要出第四张」。

        澄清（同日）：「我指的是同名卡，不是指联动人种类」⇒ 只拦
        「这张卡自己是联动人 **且** 它的同名卡已在场上达到 `combo_person_cap`」；
        非联动人、以及**别的**联动人（哪怕场上联动人合计已 ≥ cap）一律不拦。

        口径开关 `use_combo_cap_byname`（默认开）；关掉回到「按联动人总数」的旧口径，
        仅用于消融对照。判据独立成方法是为了让 verify 能直接断言它，
        而不必依赖「AI 愿不愿意出人」（那条路径还有 `keep_hand` 等门槛）。
        """
        if not getattr(self, "use_combo_person_cap", True):
            return False
        try:
            _p = p if p is not None else self.player
            _cap = int(getattr(self, "combo_person_cap", 3) or 3)
            # 用户 2026-09-26：单路联动人铺第二张没有第二路可打 ⇒ 上限降到
            # `single_lane_combo_cap`（默认 1）；多路沿用 `combo_person_cap`。
            if self._combo_lane_single(ci):
                _cap = int(getattr(self, "single_lane_combo_cap", 1) or 1)
            if not getattr(self, "use_combo_cap_byname", True):
                # 旧口径（消融对照）：联动人合计达上限 ⇒ 所有联动人都拦
                _n = sum(1 for _c in _p.all_stage_chars()
                         if self._has_combo_ability(_c))
                return bool(_n >= _cap and self._has_combo_ability(ci))
            if not self._has_combo_ability(ci):
                return False
            _cid = str(getattr(ci.card, "card_id", ""))
            _same = sum(1 for _c in _p.all_stage_chars()
                        if str(getattr(_c.card, "card_id", "")) == _cid
                        and self._has_combo_ability(_c))
            return bool(_same >= _cap)
        except Exception:
            return False

    # ---------------------------------------------------------------- 联动人「路数」
    # 用户规格（2026-09-26）：高潮联动人分**多路**与**单路**。单路联动人 = 联动效果
    # 只够打一路，满足其一：
    #   A) 联动效果的**费用**把高潮区的潮送入休息室（多选一效果分支里出现的不算）；
    #   B) 联动能力带「前列没有其他角色」类条件（铺第二张就互相失效）。
    # 解析层对应：A = `SendClimax` / `CXZoneNamedToWR`（多选一 = `MultipleChoiceQuestion`
    # 子树）；B = `NoOtherFrontChars` / `OtherFrontRowCount 0`。
    _SINGLE_LANE_CX_OPS = ("SendClimax", "SendClimaxZoneToWR", "CXZoneNamedToWR")
    _SINGLE_LANE_FRONT_CONDS = ("NoOtherFrontChars", "OtherFrontRowCount 0")
    _MULTI_CHOICE_OPS = ("MultipleChoiceQuestion",)

    @staticmethod
    def _steps_flat(steps) -> str:
        """把步骤树摊平成一行文本（供关键词判据使用）。"""
        out = []

        def walk(nodes):
            for st in nodes or []:
                out.append(str(getattr(st, "op", "")))
                for a in (getattr(st, "args", None) or []):
                    out.append(str(a))
                kids = getattr(st, "children", None)
                if kids:
                    walk(kids)

        try:
            walk(steps)
        except Exception:
            pass
        return " ".join(out)

    def _combo_ability_bodies(self, ci):
        """该卡的**联动能力**步骤树：提到自己联动潮名、或带 Climax 条件的能力。"""
        out = []
        try:
            # 兼容 Card 与 CardInstance（探针/体检工具常直接传 card）
            _card = getattr(ci, "card", ci)
            names = [n for n in (self._combo_climax_names(ci) or []) if n]
            for ab in (getattr(_card, "abilities", None) or []):
                body = getattr(ab, "body", None) or []
                txt = self._steps_flat(body)
                if not txt:
                    continue
                if any(n[:6] in txt for n in names) or "ClimaxInZone" in txt \
                        or "Climax" in txt:
                    out.append(body)
        except Exception:
            pass
        return out

    def _combo_lane_single(self, ci) -> bool:
        """单路联动人？（用户规格 2026-09-26；开关 `use_combo_lane_class`）"""
        if not getattr(self, "use_combo_lane_class", True):
            return False
        try:
            for body in self._combo_ability_bodies(ci):
                state = {"cx": False, "front": False}

                def walk(nodes, in_mc=False):
                    for st in nodes or []:
                        op = str(getattr(st, "op", ""))
                        args = [str(x) for x in (getattr(st, "args", None) or [])]
                        joined = " ".join([op] + args)
                        kids = getattr(st, "children", None)
                        if op in self._MULTI_CHOICE_OPS:
                            # 多选一的分支：按用户规格，分支内的潮-cost 不计
                            walk(kids, True)
                            continue
                        if not in_mc and (op in self._SINGLE_LANE_CX_OPS
                                          or any(o in args
                                                 for o in self._SINGLE_LANE_CX_OPS)):
                            state["cx"] = True
                        if any(c in joined for c in self._SINGLE_LANE_FRONT_CONDS):
                            state["front"] = True
                        if kids:
                            walk(kids, in_mc)

                walk(body)
                if state["cx"] or state["front"]:
                    return True
        except Exception:
            pass
        return False

    def _single_lane_present(self, ci) -> bool:
        """手牌 / 后排里有没有**同名的单路联动人**（用户规格 2026-09-26）。"""
        try:
            _nm = str(getattr(getattr(ci, "card", ci), "name", "") or "")
            if not _nm:
                return False
            p = self.player
            pool = list(getattr(p, "hand", None) or [])
            for pos in BACK_STAGE:
                c = (getattr(p, "stage", None) or {}).get(pos)
                if c is not None:
                    pool.append(c)
            for c in pool:
                if c is ci:
                    continue
                if str(getattr(getattr(c, "card", c), "name", "") or "") == _nm:
                    return True
            return False
        except Exception:
            return False

    def _grants_event_lock(self, ci) -> bool:
        """这张卡是否会限制我方使用事件（授予 CannotUseEvents，用户规格 2026-09-26）。"""
        try:
            card = getattr(ci, "card", ci)
            for ab in (getattr(card, "abilities", None) or []):
                blob = (self._steps_flat(getattr(ab, "body", None) or [])
                        + " " + self._steps_flat(getattr(ab, "cost", None) or []))
                if "CannotUseEvents" in blob or "BlockSelfEvents" in blob:
                    return True
            return False
        except Exception:
            return False

    def _hand_has_event(self) -> bool:
        """手里有没有可用的事件卡。"""
        try:
            for c in (getattr(self.player, "hand", None) or []):
                if getattr(getattr(c, "card", c), "is_event", False):
                    return True
            return False
        except Exception:
            return False

    def _single_lane_dup(self, ci) -> bool:
        """用户规格（2026-09-26）：这是「**单路联动人**」且它的**同名卡已在场或手牌**？

        命中后：检索/回收目标优先级大幅下降（`_duplicate_penalty` 加
        `SINGLE_LANE_DUP_FETCH_PENALTY`）、丢弃优先级提升（弃牌分支减
        `SINGLE_LANE_DUP_DISCARD_BONUS`）。理由：单路联动人铺/留第二张没有第二路可打
        —— 联动费会把潮送休息室，或条件要求前排没有其他角色。
        开关 `use_single_lane_dup_value`（默认开）／消融 `+nosinglelanedup`。
        """
        if not getattr(self, "use_single_lane_dup_value", True):
            return False
        try:
            if not self._combo_lane_single(ci):
                return False
            _cid = str(getattr(getattr(ci, "card", ci), "card_id", "") or "")
            if not _cid:
                return False
            p = self.player
            for _c in p.all_stage_chars():
                if str(getattr(getattr(_c, "card", _c), "card_id", "")) == _cid:
                    return True
            for _c in (getattr(p, "hand", None) or []):
                if _c is ci:
                    continue
                if str(getattr(getattr(_c, "card", _c), "card_id", "")) == _cid:
                    return True
            return False
        except Exception:
            return False

    def _climax_swap_zones(self, ci) -> tuple:
        """「换潮人」的目标区域（用户规格 2026-09-26）。

        换潮人 = 登场时把自己手里的**废潮**换成**能用的潮**，按目标区域分两种：

        * `CSM/S96-045 日常の一幕 早川アキ`（**休息室**换潮）：
          `OnPlayHand → PayCost [SendStageChar 1, Discard 1 IsClimax]`
          `→ SearchLocationForTargets [WaitingRoom, 1, 1, IsClimax] → MoveCard Hand`
        * `CSM/S96-005 特異4課のリーダー マキマ`（**卡组**换潮，用户 2026-09-26 补充）：
          `OnPlayHand → PayCost ['1'] → SwapDeckHandClimax`

        返回 `("wr",)` / `("deck",)` / `("deck", "wr")`；不是换潮人则返回 `()`。
        """
        zones = []
        try:
            card = getattr(ci, "card", ci)
            for ab in (getattr(card, "abilities", None) or []):
                if str(getattr(ab, "kind", "")) != "auto":
                    continue
                if "OnPlay" not in str(getattr(ab, "trigger", "") or ""):
                    continue
                # 深度收集（`_steps_flat` **不递归 children**，而 `Question` 的后续 op
                # 都在 children 里 ⇒ 换潮的检索/互换步骤会被漏掉）。
                _parts = []
                _stack = [getattr(ab, "body", None), getattr(ab, "cost", None)]
                _seen = set()
                while _stack:
                    _o = _stack.pop()
                    if _o is None or id(_o) in _seen:
                        continue
                    _seen.add(id(_o))
                    if isinstance(_o, (list, tuple, set)):
                        _stack.extend(_o)
                        continue
                    _opn = str(getattr(_o, "op", "") or "")
                    _arg = " ".join(str(x) for x in (getattr(_o, "args", None) or []))
                    if _opn:
                        _parts.append(_opn)
                        _parts.extend(str(x) for x in (getattr(_o, 'args', None) or []))
                    _dd = getattr(_o, "__dict__", None)
                    if isinstance(_dd, dict):
                        _stack.append(_dd)
                    _ch = getattr(_o, "children", None)
                    if _ch:
                        _stack.append(_ch)
                flat = " ".join(_parts)
                if "SwapDeckHandClimax" in flat:
                    zones.append("deck")
                elif getattr(self, "use_swap_any_climax", True) and \
                        "IsClimax" in flat and \
                        "Deck" in flat and \
                        "Hand" in flat and \
                        "SearchLocationForTargets" in flat:
                    # 用户规格（2026-09-26）：**卡组 ↔ 手牌的潮互换**（GFL/SZ11-012 维克托
                    # 『检视卡组选 1 张风潮、手牌选 1 张风潮，将那些高潮卡互换位置』）——
                    # 结构特征：同一能力里对 Deck 与 Hand 各做一次 IsClimax 检索。
                    zones.append("deck")
                elif "Discard" in flat and "IsClimax" in flat \
                        and "WaitingRoom" in flat and "MoveCard Hand" in flat:
                    zones.append("wr")
        except Exception:
            return ()
        return tuple(sorted(set(zones)))

    def _is_climax_swapper(self, ci) -> bool:
        """这是「换潮人」吗（休息室换潮 045 / 卡组换潮 005）。"""
        return bool(self._climax_swap_zones(ci))

    def _climax_swap_needed(self, ci=None) -> bool:
        """现在正好需要换潮？

        口径：手牌里的潮**都不匹配**己方联动人，而**该卡自己的目标区域**里有**匹配**的潮。
        （045 只能从休息室拿 ⇒ 不会因为「卡组里有合适的潮」被误判成需要换。）
        """
        try:
            p = self.player
            zones = self._climax_swap_zones(ci) if ci is not None else ("wr", "deck")
            if not zones:
                return False
            cx_hand = [c for c in (getattr(p, "hand", None) or [])
                       if getattr(getattr(c, "card", c), "is_climax", False)]
            if not cx_hand:
                return False
            # 用户规格（2026-09-26）：**手里已有"当前等级要用的"潮 ⇒ 不拿换潮人**。
            #   * 3 级 ⇒ 要用的斩杀联动潮（`_climax_kind == "kill"`）；
            #   * 3 级以下 ⇒ 要用的资源联动潮（`res`）。
            # 只有"手上全是**这个等级用不上**的潮"时，换潮需求才成立。
            _lv_need = 0
            try:
                _lv_need = int(getattr(p, "level_number", 0) or 0)
            except Exception:
                _lv_need = 0
            _want_kind = "kill" if _lv_need >= 3 else "res"
            for c in cx_hand:
                if not self._combo_partner(c):
                    continue
                if self._climax_kind(c) == _want_kind:
                    return False          # 已经有要用的潮 ⇒ 不换
                if not self._climax_kind(c):
                    return False          # 分类判不出时保守：当作能用，不换
            pools = []
            if "wr" in zones:
                pools.append(getattr(p, "waiting_room", None) or [])
            if "deck" in zones:
                pools.append(getattr(p, "deck", None) or [])
            # 用户规格（2026-09-26）：**3 级 + 场上有斩杀联动人** ⇒ 换潮的目标必须是
            # **配套的斩杀联动潮**（为斩杀线服务）；否则随便一张能用的潮都算。
            _kill_want = False
            try:
                _lv_now = int(getattr(p, "level_number", 0) or 0)
                _has_killer = any(self._is_kill_combo(c) for c in p.all_stage_chars())
                _kill_want = bool(_lv_now >= 3 and _has_killer)
            except Exception:
                _kill_want = False
            for pool in pools:
                for c in pool:
                    if not getattr(getattr(c, "card", c), "is_climax", False):
                        continue
                    if _kill_want and self._climax_kind(c) != "kill":
                        continue          # 3 级有斩杀人 ⇒ 只要斩杀联动潮
                    if self._combo_partner(c):
                        return True
            return False
        except Exception:
            return False

    def _kill_turn(self) -> bool:
        """当前是否斩杀回合/预备斩杀：有斩杀联动卡且时计 2-6（接近升级窗口）。"""
        p = self.player
        if p.level_number < 2:
            return False
        return any(self._is_kill_combo(c) for c in p.hand) and 2 <= len(p.clock) <= 6

    def ask_yes_no(self, ctx: EffectContext, prompt: str) -> bool:
        # 用户规格（2026-09-26）：**宝 / 袋的「将牌库顶 1 张加入费用区」**（堆费）默认**执行** ——
        # 那张牌是背面、看不到内容，而堆费本身是纯赚（+1 费 + 牌库压缩）。
        # 原先落回 `_should_pay` 的保守默认 ⇒ 一律不堆（日志：「宝：不将牌库顶加入费用区」）。
        # 开关 `use_treasure_stock`（默认开）／消融 `+notreasurestock`。
        try:
            if getattr(self, "use_treasure_stock", True) and "加入费用区" in str(prompt or ""):
                return True
        except Exception:
            pass
        return self._should_pay(ctx, prompt)

    # 选项文本里的关键词。引擎给 AI 的是**中文简称**（实测样例：
    # 「烧X个1」= 造成 1 点伤害、「控顶抽牌」/「回血」= 资源、「什么都不做」= 空操作）。
    _OPT_DAMAGE_KW = ("烧", "伤害", "ダメージ")
    _OPT_RES_KW = ("抽", "控顶", "回血", "检索", "回收", "加魂", "看自己卡组")

    @staticmethod
    def _opt_damage(t: str) -> float:
        """选项文本里的伤害点数（取末尾数字，如「烧X个1」→ 1）。"""
        if not any(k in t for k in AIController._OPT_DAMAGE_KW):
            return 0.0
        nums = re.findall(r"\d+", t)
        return float(nums[-1]) if nums else 1.0

    @staticmethod
    def _opt_resource(t: str) -> float:
        """选项文本里的资源收益（抽/检索/回收/回血，按命中的关键词个数粗略计）。"""
        if "什么都不做" in t or "不选" in t:
            return 0.0
        return float(sum(1 for k in AIController._OPT_RES_KW if k in t))

    def _expected_soul(self, soul: int, view=None) -> float:
        """把 n 点伤害按**对手卡组潮密度**折算成期望伤害（`AI_EVALUATION.md` §4.8 第 2 项）。

        为什么现在才接：斩杀判定里早就用了取消概率（`_current_kill_prob` 的 `oc = compression(False)`），
        但**常规攻击评分**一直拿原始 `soul` 当伤害价值 —— 对手卡组潮多的时候，
        soul 高的攻击并不真的更值钱（多出来的那点大概率被取消）。
        开关：`ctrl.use_cancel_exp`（spec `+cancelexp`，默认关，要配对 A/B 判定）。
        """
        if not getattr(self, "use_cancel_exp", False):
            return float(soul)
        try:
            _v = view if view is not None else self.view
            p = float(_v.cancel_prob(int(soul), mine=True))   # 我方造成伤害 ⇒ 用对手卡组密度
            return float(soul) * (1.0 - p)
        except Exception:
            return float(soul)

    def _current_kill_prob(self, view) -> float:
        """当前局面的击杀概率（对手未到 lv3 时无意义 → 0）。"""
        try:
            from .simulate import (_attack_plan_options, _best_kill_prob,
                                   _trigger_density, _effect_damage,
                                   _refresh_compression, _opp_counter_profile)
            # 对手**不是 lv3 也有斩杀率**，只是需要的伤害更多：时计满 7 就升级，
            # 从 lv4（败北）倒推 need = 7×(4−等级) − 时计。
            # 旧写法 `7 − 时计` 只在 lv3 成立，非 lv3 时干脆返回 0（错）。
            need = 7.0 * max(0, 4 - view.opp_level) - view.opp_clock_count \
                - _effect_damage(view, True)
            opts = _attack_plan_options(view, True)
            # 顾问模式（PUBLIC_INFO_ONLY）：对手压缩率只能用**公开信息**估计
            try:
                from .simulate import PUBLIC_INFO_ONLY as _PIO, public_opp_compression as _poc
                oc = _poc(view) if _PIO else view.compression(False)
            except Exception:
                oc = view.compression(False)
            prof = _opp_counter_profile(view)
            return _best_kill_prob(need, opts, oc,
                                   _trigger_density(view, True).get("shot", 0.0),
                                   view.count_of("deck", False),
                                   _refresh_compression(view, True, oc),
                                   view.count_of("waiting_room", False),
                                   prof.get("shuffle", 0) > 0)
        except Exception:
            return 0.0

    def _pick_option_ev(self, ctx, options):
        """`+optev`：逐选项在**克隆局面**上执行 → `state_value` → 取最大。

        数据来自引擎放在 ctx 上的 `mcq_children`（每个选项自己的步骤链）——
        也就是「结合具体效果（步骤链）+ 局面（克隆上执行后的价值）」。
        任一步骤链模拟失败、或结构对不上 ⇒ 返回 None（调用方回退旧路径，不冒险）。
        """
        steps_list = getattr(ctx, "mcq_children", None)
        if not steps_list or len(steps_list) != len(options):
            return None
        try:
            from .simulate import clone_game, clone_ctx, state_value, _ai_for
            from .effects import execute
        except Exception:
            return None
        depth = int(getattr(ctx, "mcq_depth", 1) or 1)
        vals = []
        for sts in steps_list:
            try:
                gm = clone_game(self.game)
                cctx = clone_ctx(ctx, gm, None)
                me = getattr(cctx, "player", None)
                if me is None:
                    return None
                ctrl = _ai_for(gm, me, self)
                if ctrl is None:
                    return None  # 造不出隔离控制器就放弃，绝不在真局面上执行
                cctx.controller = ctrl
                before = float(state_value(GameView(gm, me), self))
                if sts:
                    execute(cctx, list(sts), depth)
                after = float(state_value(GameView(gm, me), self))
                vals.append(after - before)
            except Exception:
                return None
        if not vals:
            return None
        best = max(range(len(vals)), key=lambda i: vals[i])
        try:
            margin = float(getattr(self, "option_ev_margin", 0.0) or 0.0)
        except Exception:
            margin = 0.0
        # 余量：只有当最优**明显**优于第一个选项时才偏离它（默认 0 ⇒ 严格取最大）
        if vals[best] - vals[0] <= margin:
            return 0
        return best

    @staticmethod
    def _mcq_flat(steps):
        """把步骤树摊平成列表（多选一的选项求值用）。"""
        out = []

        def walk(nodes):
            for st in nodes or []:
                out.append(st)
                walk(getattr(st, "children", None))

        walk(steps)
        return out

    # 颜色编码归一：解析里是英文名（IsColor Yellow），卡上是单字母（'Y'）
    _MCQ_COLOR_ALIAS = {"yellow": "Y", "green": "G", "red": "R", "blue": "B",
                        "purple": "P", "orange": "O", "white": "W", "black": "K"}

    @classmethod
    def _mcq_norm_color(cls, c) -> str:
        s = str(c or "").strip()
        if not s:
            return ""
        return cls._MCQ_COLOR_ALIAS.get(s.lower(), s[:1].upper())

    def _mcq_res_vector(self) -> dict:
        """当前可用资源（**按类型**，不折算权重）：费用区 / 手牌（含各色张数）/ 高潮区的潮。"""
        try:
            p = self.player
            hand = list(getattr(p, "hand", None) or [])
            colors = {}
            for c in hand:
                col = self._mcq_norm_color(getattr(getattr(c, "card", c), "color", ""))
                colors[col] = colors.get(col, 0) + 1
            return {
                "stock": len(getattr(p, "stock", None) or []),
                "hand": len(hand),
                "colors": colors,
                "climax": len([c for c in (getattr(p, "climax_area", None) or [])
                               if getattr(getattr(c, "card", c), "is_climax", False)]),
            }
        except Exception:
            return {"stock": 0, "hand": 0, "colors": {}, "climax": 0}

    def _mcq_option_need(self, ctx, i) -> dict:
        """第 i 个选项的**成本需求**（按类型，不做任何加权）：

        `{'stock': 费用数, 'hand': 弃手牌数, 'color': 颜色或 None, 'color_n': 该色张数,
           'climax': 送潮数}`

        卡例 `GFL/SZ11-003 M4A1`：选项① = 弃 1 手；选项② = 4 费 + 2 张**黄色**手牌 + 1 张潮。
        """
        need = {"stock": 0, "hand": 0, "color": None, "color_n": 0, "climax": 0}
        try:
            steps_list = getattr(ctx, "mcq_children", None) or []
            if i >= len(steps_list):
                return need
            for st in self._mcq_flat(steps_list[i]):
                if str(getattr(st, "op", "")) != "PayCost":
                    continue
                args = [str(x) for x in (getattr(st, "args", None) or [])]
                for j, a in enumerate(args):
                    _prev = args[j - 1] if j else ""
                    if a.isdigit():
                        if _prev != "Discard":
                            need["stock"] += int(a)
                    elif a == "Discard" and j + 1 < len(args) and args[j + 1].isdigit():
                        _n = int(args[j + 1])
                        need["hand"] += _n
                        if j + 2 < len(args) and args[j + 2] == "IsColor" and j + 3 < len(args):
                            need["color"] = self._mcq_norm_color(args[j + 3])
                            need["color_n"] = _n
                    elif a in ("SendClimax", "CXZoneNamedToWR"):
                        need["climax"] += 1
        except Exception:
            pass
        return need

    @staticmethod
    def _mcq_can_pay(need, res) -> bool:
        """按类型逐项比较（无权重）：费用 / 手牌总数 / 指定色手牌 / 潮。"""
        try:
            if need.get("stock", 0) > res.get("stock", 0):
                return False
            if need.get("hand", 0) > res.get("hand", 0):
                return False
            _col = need.get("color")
            if _col and need.get("color_n", 0) > (res.get("colors", {}) or {}).get(_col, 0):
                return False
            if need.get("climax", 0) > res.get("climax", 0):
                return False
            return True
        except Exception:
            return False

    @staticmethod
    def _mcq_pay(need, res) -> dict:
        """扣掉一份成本后的资源（按类型）。"""
        out = {"stock": res.get("stock", 0) - need.get("stock", 0),
               "hand": res.get("hand", 0) - need.get("hand", 0),
               "colors": dict(res.get("colors", {}) or {}),
               "climax": res.get("climax", 0) - need.get("climax", 0)}
        _col = need.get("color")
        if _col:
            out["colors"][_col] = out["colors"].get(_col, 0) - need.get("color_n", 0)
        return out

    def _mcq_option_hits(self, ctx, i) -> list:
        """选项的伤害**分组** `[(次数, 每次点数)]`（用户规格：按斩杀率比较时必需）。

        `GFL/SZ11-003`：选项① = `[(1, 2)]`（一次 2 点）；选项② = `[(X, 1)]`（**X 次 1 点**）。
        """
        try:
            steps_list = getattr(ctx, "mcq_children", None) or []
            if i >= len(steps_list):
                return []
            flat = self._mcq_flat(steps_list[i])
            groups = []
            rep = 0
            rep_x = False
            for st in flat:
                op = str(getattr(st, "op", ""))
                args = [str(a) for a in (getattr(st, "args", None) or [])]
                if op == "Repeat" and args:
                    try:
                        rep = int(float(args[0]))
                        rep_x = False
                    except Exception:
                        rep = 0            # 'X' ⇒ 稍后按伤害反推
                        rep_x = True
                elif op in ("Burn", "Damage") and args:
                    try:
                        per = int(float(args[0]))
                    except Exception:
                        per = 0
                    if per > 0:
                        # 只有「Repeat X ⇒ Burn 1」才按 X 反推**次数**；
                        # 固定伤害（Burn 2）恒为**一次**，否则被算成「2 次 2 点」。
                        if rep_x and rep <= 0:
                            _x = self._mcq_option_damage(ctx, i)
                            groups.append((int(_x) if _x > 0 else 1, per))
                        elif rep > 0:
                            groups.append((rep, per))
                        else:
                            groups.append((1, per))
                    rep = 0
                    rep_x = False
            return groups
        except Exception:
            return []

    def _mcq_kill_need(self) -> int:
        """打出「有效推进 / 斩杀」所需的伤害点数（用户规格 2026-09-26 修正）：

        败北等级 = 4，每升 1 级要 7 点 ⇒ `need = (4 − 对手等级) × 7 − 对手时计`：
        3 级 ⇒ `7 − 时计`；**2 级 ⇒ 14 − 时计**；1 级 ⇒ 21 − 时计；0 级 ⇒ 28 − 时计。
        """
        try:
            opp = self.game.other(self.player)
            _lv = int(getattr(opp, "level_number", 0) or 0)
            return max(1, (4 - _lv) * 7 - len(getattr(opp, "clock", None) or []))
        except Exception:
            return 1

    def _mcq_deck_state(self) -> tuple:
        """对手 `(牌库张数, 其中潮数, 休息室张数, 其中潮数)` —— 逐张翻牌斩杀率用。"""
        try:
            opp = self.game.other(self.player)

            def _stat(lst):
                n = cx = 0
                for c in (lst or []):
                    if c is None:
                        continue
                    n += 1
                    if getattr(getattr(c, "card", c), "is_climax", False):
                        cx += 1
                return n, cx

            dn, dc = _stat(getattr(opp, "deck", None))
            wn, wc = _stat(getattr(opp, "waiting_room", None))
            return dn, dc, wn, wc
        except Exception:
            return 0, 0, 0, 0

    @staticmethod
    def _kill_prob_exact(total_flips: int, need: int, deck) -> float:
        """**逐张翻牌 + 刷新**的精确斩杀率（通用版；`deck` 必须显式给出）。

        `deck = (牌库张数, 其中潮数, 休息室张数, 其中潮数)`。

        每一次 1 点伤害 = 翻一张：非潮 ⇒ 命中 1 点（卡进休息室）；潮 ⇒ 该点取消
        （潮进休息室）。牌库翻空 ⇒ **刷新**：休息室洗回牌库，按休息室的潮密度继续。
        因为每张翻牌独立判定「命中 / 取消」，**命中总数只取决于总翻牌数**，
        与伤害怎么分组（X 次 1 点 vs N 次 2 点）无关 —— 分组只影响总翻牌数。
        """
        dn, dc, wn, wc = deck
        left0 = int(total_flips)
        need = int(need)
        if left0 <= 0:
            return 0.0
        if dn + wn <= 0:
            return 0.0

        from functools import lru_cache

        @lru_cache(maxsize=None)
        def step(dn_, dc_, wn_, wc_, hits, left):
            if hits >= need:
                return 1.0
            if left <= 0:
                return 0.0
            if dn_ <= 0:
                if wn_ <= 0:
                    return 0.0
                return step(wn_, wc_, 0, 0, hits, left)      # 刷新：休息室洗回牌库
            p_cx = float(dc_) / float(dn_)
            # 潮 ⇒ 该点取消（潮进休息室）
            q_cx = step(dn_ - 1, max(0, dc_ - 1), wn_ + 1, wc_ + 1, hits, left - 1)
            # 非潮 ⇒ 命中 1 点（卡进休息室）
            q_nc = step(dn_ - 1, dc_, wn_ + 1, wc_, hits + 1, left - 1)
            return p_cx * q_cx + (1.0 - p_cx) * q_nc

        return float(step(dn, dc, wn, wc, 0, left0))


    def _mcq_kill_prob(self, total_flips: int, need: int, deck=None) -> float:
        """多选一入口：不传 `deck` 时读当前对手局面。"""
        if deck is None:
            deck = self._mcq_deck_state()
        return AIController._kill_prob_exact(total_flips, need, deck)

    def _milled_kill_prob(self, n: int, need: int, deck=None) -> float:
        """「磨对手牌库 N 张、伤害 = 其中潮数」的收尾概率（如 `CSM/S96-029` 的 4 张）。

        引擎事实：`Burn` 走 `deal_damage(effect=True)` ⇒ **效果伤害照样翻牌取消**。
        所以两段精确模型：

          1. 磨 N 张：伤害点数 `k` ~ 超几何（从牌库 `dn` 张含 `dc` 张潮里不放回抽 n 张）；
          2. 这 `k` 点伤害各自走取消判定 ⇒ 复用 `_kill_prob_exact`，
             牌库基数是磨完剩下的牌（`dn-n` 张、潮 `dc-k`），磨掉的进了休息室。

        `n=4` 用于 029；`need` 取 `_mcq_kill_need()` 的口径。
        """
        dn, dc, wn, wc = deck if deck is not None else self._mcq_deck_state()
        if need <= 0:
            return 1.0
        if dn + wn <= 0:
            return 0.0
        from math import comb
        if dn < n:
            # 牌库不足 N 张（引擎会先刷新）：按「牌库+休息室」的合并密度近似
            dn, dc, wn, wc = dn + wn, dc + wc, 0, 0
        total = 0.0
        _den = float(comb(dn, n)) if dn >= n else 0.0
        if _den <= 0.0:
            return 0.0
        for k in range(1, min(n, dc) + 1):
            if (n - k) > (dn - dc):
                continue
            pk = comb(dc, k) * comb(dn - dc, n - k) / _den
            if pk <= 0.0:
                continue
            total += pk * self._kill_prob_exact(k, need, (dn - n, max(0, dc - k), wn + n, wc + k))
        return float(total)

    def _mcq_pending_lanes(self) -> int:
        """本回合还会在同一时点触发联动的**其它**路数（用户规格：伤害收益比较用）。

        近似：我方场上「站立 + 有联动能力」的角色数 − 1（当前这一路）。
        """
        try:
            n = sum(1 for c in self.player.all_stage_chars()
                    if str(getattr(c, "state", "")) == "stand"
                    and self._has_combo_ability(c))
            return max(0, int(n) - 1)
        except Exception:
            return 0

    def _mcq_pending_same_name(self, ctx):
        """本路之后还能发**同一张卡**这个效果的路数（用户规格 2026-09-26）。

        只数：我方场上 **站立**、**本回合未攻击**、且与效果来源**同卡名**的角色 ——
        别的角色、已横置、已攻击过都不算一路（它们不会用这个效果造成伤害）。
        判不出来源卡名时返回 **None**（调用方退化为旧口径）。
        """
        try:
            src = getattr(ctx, "source", None)
            if src is None:
                return None

            def _key(x):
                """同名判据用**卡名**（用户规格 2026-09-26「按卡名」），
                卡名取不到时退回 card_id。"""
                cd = getattr(x, "card", x)
                return (getattr(cd, "name", None) or getattr(cd, "card_name", None)
                        or getattr(cd, "card_id", None))

            cid = _key(src)
            if not cid:
                return None
            n = 0
            for c in self.player.all_stage_chars():
                if c is src:
                    continue
                if _key(c) != cid:
                    continue
                if str(getattr(c, "state", "")) != "stand":
                    continue
                if getattr(c, "attacked", False):
                    continue
                n += 1
            return n
        except Exception:
            return None

    def _mcq_is_last_lane(self, ctx, needs, target: int = -1) -> bool:
        """用户规格（2026-09-26）：联动多选一的「最后一路」——**按 cost 类型**判定，不做权重。

        口径：取"贵的那个"（默认 = 伤害最大的选项 `target`；付得起它）——
        若付掉它之后，剩下的资源**付不起其它任何一个选项**，那这一路就是最后一路
        （该把贵的用掉）；否则把贵的留给后面的路，这一路用便宜的。
        """
        try:
            needs = list(needs or [])
            if not needs:
                return False
            # 用户规格（2026-09-26）：是否「最后一路」由**场上还有没有能发同一个效果的
            # 同卡名联动人**决定（后续路必须是同卡名），与手上有多少资源无关。
            _same = self._mcq_pending_same_name(ctx)
            if _same is not None:
                return bool(_same <= 0)
            if self._mcq_pending_lanes() <= 0:
                return True
            res = self._mcq_res_vector()
            _tgt = target if 0 <= target < len(needs) else 0
            if not self._mcq_can_pay(needs[_tgt], res):
                return False                     # 连贵的都付不起 ⇒ 谈不上"留到最后打"
            after = self._mcq_pay(needs[_tgt], res)
            for j, nd in enumerate(needs):
                if j == _tgt:
                    continue
                if not any((nd.get("stock"), nd.get("hand"), nd.get("climax"))):
                    continue                     # 「什么都不做」类空需求选项不算"后续一路"
                if self._mcq_can_pay(nd, after):
                    return False                 # 付完贵的还能再发一路 ⇒ 不是最后一路
            return True
        except Exception:
            return False


    def _mcq_option_damage(self, ctx, i) -> float:
        """第 i 个选项的**真实伤害点数**：把 `Repeat ['X'] Burn ['1']` 的 X 展开。

        X 的求值用**两阶段扫描**（先认出模式、再按对手场面算），不去跟踪运行时候选池：
          * `SetXValue <常数>` ⇒ 基数；
          * `TargetLocation OpponentStage` + `SubtractFromXValue TargetCount` ⇒ 减去对手舞台角色数；
          * `NarrowTargets …Reverse` + `AddtoXValue TargetCount` ⇒ 加上对手倒置角色数。
        （卡例 `GFL/SZ11-003 M4A1`：X = 5 − 对手舞台数 + 倒置数 = 对手空位数 + 倒置数。）
        """
        try:
            steps_list = getattr(ctx, "mcq_children", None) or []
            if i >= len(steps_list):
                return 0.0
            g = getattr(self, "game", None)
            opp = g.other(self.player) if g is not None else None

            def _opp_chars():
                try:
                    return [c for c in (opp.all_stage_chars() if opp is not None else [])
                            if c is not None]
                except Exception:
                    return []

            flat = self._mcq_flat(steps_list[i])
            base = None
            seen_opp_stage = seen_reverse = False
            sub_opp = add_rev = False
            reps = []
            burns = []
            for st in flat:
                op = str(getattr(st, "op", ""))
                args = [str(a) for a in (getattr(st, "args", None) or [])]
                if not args:
                    continue
                if op == "TargetLocation" and "opponent" in args[0].lower():
                    seen_opp_stage = True
                elif op == "NarrowTargets" and any("Reverse" in a for a in args):
                    seen_reverse = True
                elif op == "SetXValue" and args[0].isdigit():
                    base = float(args[0])
                elif op in ("SubtractFromXValue", "SubtractXValue") and args[0] == "TargetCount":
                    sub_opp = seen_opp_stage
                elif op in ("AddtoXValue", "AddToXValue") and args[0] == "TargetCount":
                    add_rev = seen_reverse
                elif op == "Repeat":
                    reps.append(args[0])
                elif op in ("Burn", "Damage"):
                    burns.append(float(args[0]) if args[0].isdigit() else 0.0)
            x = float(base) if base is not None else 0.0
            if sub_opp:
                x -= float(len(_opp_chars()))
            if add_rev:
                x += float(len([c for c in _opp_chars()
                                if str(getattr(c, "state", "")) == "reverse"]))
            x = max(0.0, x)
            if not burns:
                return 0.0
            rep_n = x if "X" in reps else (
                float(reps[0]) if reps and reps[0].isdigit() else 1.0)
            rep_n = max(1.0, rep_n) if reps else 1.0
            return float(sum(burns)) * rep_n
        except Exception:
            return 0.0

    def choose_option(self, ctx: EffectContext, prompt: str, options: List[str],
                      allow_cancel: bool = True) -> int:
        """多选一（**互斥**效果）：选最值得用的那个（开关：+simopt）。

        规则（用户策略）：
          * **纯伤害**选项 → 按伤害点数取最大；
          * **资源 vs 伤害** → 看斩杀率：斩杀率低时优先资源（先把牌攒着），
            但我方**血量告急**（lv3 且时计 ≥4）时仍然优先伤害；
          * 判不出收益、或只有一个实质选项 → 维持原来的「选第一个」不乱动。
        默认关闭：开关不打开时行为与原来完全一致（`return 0`）。
        """
        # `+optev[余量]`（默认关）：按**结构化选项在克隆局面上的 ΔV** 选（见 `_pick_option_ev`）。
        # 这是唯一不依赖选项文本关键词、也不需要手写常数的路径。
        # 用户规格（2026-09-26）：联动多选一按「成本 + 真实伤害」决策 ——
        #   非最后一路 ⇒ 用**便宜**的效果（每路只丢 1 手，把资源留给后面）；
        #   **最后一路** ⇒ 用**贵而伤害大**的那个。
        if options and (getattr(ctx, "mcq_children", None) or []) \
                and getattr(self, "use_mcq_cost_plan", True):
            try:
                _n = len(options)
                _needs = [self._mcq_option_need(ctx, i) for i in range(_n)]
                _dmg = [self._mcq_option_damage(ctx, i) for i in range(_n)]
                # 用户规格（2026-09-26）：**付不起的选项不参与比较** —— 原先只看伤害，
                # 于是"4 费效果"在只有 3 费时也会被选中，引擎随后判"费用不足 ⇒ 不发动"，
                # 结果连便宜的那个也没用上（日志：「费用不足（3/4），选择不发动」）。
                _res_now = self._mcq_res_vector()
                _valid = [i for i in range(_n)
                          if _dmg[i] > 0 and self._mcq_can_pay(_needs[i], _res_now)]
                if _valid:
                    # 贵的那个 = 伤害最大的选项（用户："无论如何 2 效果都是最后一路打"）
                    _tgt = max(_valid, key=lambda i: _dmg[i])
                    _rest = [i for i in _valid if i != _tgt]
                    _cheap = (min(_rest, key=lambda i: (_needs[i]["stock"],
                                                        _needs[i]["hand"],
                                                        _needs[i]["climax"]))
                              if _rest else None)
                    if self._mcq_is_last_lane(ctx, _needs, _tgt):
                        # 用户规格（2026-09-26）：最后一路也要**比伤害收益** ——
                        #   贵的伤害  vs  便宜的伤害 ×（本路 + 后续还能发的路数）。
                        if _cheap is not None:
                            _k = int(self._mcq_pending_lanes())
                            # 用户规格（2026-09-26）：伤害是「X 次 1 点」与「N 次 2 点」，
                            # 翻牌数相同但**分布不同** ⇒ 必须比**斩杀率**，不能只加点数。
                            _need = self._mcq_kill_need()
                            _deck = self._mcq_deck_state()
                            _plan_big = self._mcq_option_hits(ctx, _tgt) or [(1, int(_dmg[_tgt]))]
                            # 用户规格（2026-09-26）：后面每多打一路都要**再付一次**便宜效果的
                            # cost —— 付不起的次数不能拿来比斩杀率（例：手牌 2 张却按 3 路算）。
                            _keep_need = _needs[_cheap]
                            _keep_res = self._mcq_pay(_keep_need, self._mcq_res_vector())
                            _plan_keep = (self._mcq_option_hits(ctx, _cheap)
                                          or [(1, int(_dmg[_cheap]))])
                            _keep_rounds = 1
                            # 后续路还必须是**同卡名**的站立联动人（用户规格 2026-09-26）。
                            _same_lane = self._mcq_pending_same_name(ctx)
                            if _same_lane is None:
                                _same_lane = max(0, _k)
                            for _ in range(min(max(0, _k), max(0, _same_lane))):
                                if not self._mcq_can_pay(_keep_need, _keep_res):
                                    break
                                _keep_res = self._mcq_pay(_keep_need, _keep_res)
                                _plan_keep += (self._mcq_option_hits(ctx, _cheap)
                                               or [(1, int(_dmg[_cheap]))])
                                _keep_rounds += 1
                            _flips_big = sum(int(t) * int(p_) for t, p_ in _plan_big)
                            _flips_keep = sum(int(t) * int(p_) for t, p_ in _plan_keep)
                            _pk_big = self._mcq_kill_prob(_flips_big, _need, _deck)
                            _pk_keep = self._mcq_kill_prob(_flips_keep, _need, _deck)
                            self._mcq_last_debug = {"need": _need, "deck": _deck,
                                                    "p_big": round(_pk_big, 3),
                                                    "p_keep": round(_pk_keep, 3),
                                                    "flips_big": _flips_big,
                                                    "flips_keep": _flips_keep,
                                                    "keep_rounds": _keep_rounds}
                            # 两者斩杀率相同（都打不死 / 都稳杀）⇒ 退回比**点数收益**
                            if abs(_pk_big - _pk_keep) <= 1e-9:
                                _big_better = (float(_dmg[_tgt])
                                               > float(_dmg[_cheap]) * _keep_rounds)
                            else:
                                _big_better = bool(_pk_big > _pk_keep)
                            if not _big_better:
                                _keep_col = _needs[_tgt].get("color")
                                if _keep_col:
                                    self._mcq_keep_color = _keep_col
                                return int(_cheap)
                        self._mcq_keep_color = None
                        return int(_tgt)
                    # 非最后一路：用便宜的，并**为贵效果需要的颜色保留手牌**
                    if _cheap is not None:
                        _keep_col = _needs[_tgt].get("color")
                        self._mcq_keep_color = _keep_col or None
                        return int(_cheap)
                    # 否则：在**付得起**的选项里挑「需求最轻」的（按类型比较，无权重）
                    _res = self._mcq_res_vector()
                    _pay_ok = [i for i in _valid
                               if any((_needs[i]["stock"], _needs[i]["hand"],
                                       _needs[i]["climax"]))
                               and self._mcq_can_pay(_needs[i], _res)]
                    if _pay_ok:
                        return int(min(_pay_ok, key=lambda i: (_needs[i]["stock"],
                                                              _needs[i]["hand"],
                                                              _needs[i]["climax"],
                                                              -_dmg[i])))

            except Exception:
                pass

        if options and getattr(self, "use_option_ev", False):
            _oev = self._pick_option_ev(ctx, options)
            if _oev is not None:
                return int(_oev)
        if not options or not getattr(self, "use_sim_option", False):
            return 0
        try:
            view = GameView(ctx.game, ctx.player)
            p_kill = self._current_kill_prob(view)
            urgent = bool(view.my_level >= 3 and view.my_clock_count >= 4)
            best_i, best_s = 0, None
            for i, opt in enumerate(options):
                t = str(opt)
                dmg = self._opt_damage(t)
                res = self._opt_resource(t)
                # 三类选项（纯伤害 / 纯资源 / 混合）走**同一套口径**，只是权重不同：
                # 伤害按点数、资源按命中项数，再由**斩杀率**决定哪边加权——
                # 斩杀率高（或我方血量告急）→ 伤害优先；否则先攒资源。
                # 「纯伤害 vs 纯资源」也必须过斩杀率这一关：早先把它们分开打分，
                # 低斩杀率下会去选伤害（实测 [烧X个1, 控顶抽牌] 选错）。
                if urgent or p_kill >= 0.35:
                    s = dmg * 2.0 + res * 0.5
                else:
                    s = res * 1.5 + dmg * 0.5
                if best_s is None or s > best_s:
                    best_i, best_s = i, s
            return best_i
        except Exception:
            # 静默失败曾让这个功能看起来「没生效」（返回 0 与「选第一个」无法区分）——
            # 留一个调试出口，把真实异常打出来。
            if getattr(self, "sim_debug", False):
                import traceback
                traceback.print_exc()
            return 0

    def choose_open_position(self, ctx, player, positions, ci):
        # 效果放置选枠（AI）：默认第一空位；有正面对手可打时优先中央前列
        if not positions:
            return -1
        from .game import CENTER_STAGE
        for pos in positions:
            if pos in CENTER_STAGE and player.stage.get(pos) is None:
                return pos
        return positions[0]

    def choose_standby_slot(self, ctx, player, ci):
        # standby 放置选枞（AI）：优先空位（中央前列优先）；舞台全满时覆盖
        # 战力最低的角色（近似保留高战力）。返回 0..4。
        from .game import CENTER_STAGE
        for pos in CENTER_STAGE:
            if player.stage.get(pos) is None:
                return pos
        for pos in (0, 1, 2, 3, 4):
            if player.stage.get(pos) is None:
                return pos
        best = None
        for pos in (0, 1, 2, 3, 4):
            occ = player.stage.get(pos)
            if occ is None:
                continue
            if best is None or occ.power < player.stage[best].power:
                best = pos
        return best if best is not None else 0

    def choose_level_up_card(self, bottom7: List[CardInstance]) -> CardInstance:
        # 优先选非高潮、非联动角色进等级区（高潮/联动卡要留手使用）
        pool = [c for c in bottom7 if not c.card.is_climax] or bottom7
        pool = [c for c in pool if not self._has_combo_ability(c)] or pool
        # 用户规格（2026-09-26）：**换潮人禁止放入等级区** —— 045（休息室换潮）/ 005（卡组换潮）
        # 的价值在"把废潮换成能用的潮"，进了等级区就废了。同样是**软**保护：包里只剩
        # 换潮人时照样要选一张（否则无法升级）。
        if getattr(self, "use_swapper_keep_out_level", True):
            try:
                pool = [c for c in pool if not self._is_climax_swapper(c)] or pool
            except Exception:
                pass
        # ── 软保护（用户规格）──────────────────────────────────────────────
        # 「高潮联动人的配合卡」与「卡组构成只下 1 张的卡」尽量不进等级区。
        # 用**稳定排序**把它们挪到末尾：既有的调色分支、`+nextcombo` 等级区任务
        # 分支、主色分支、兜底分支因此全部自动尊重它，不必逐个改。
        # 软的含义：包里只剩这类卡时照样要选一张（否则无法升级）。
        if getattr(self, "use_level_soft_protect", True):
            try:
                _cnt = {}
                for _x in self._level_deck_cards():
                    _k = str(getattr(getattr(_x, "card", _x), "card_id", "") or "")
                    if _k:
                        _cnt[_k] = _cnt.get(_k, 0) + 1
                pool.sort(key=lambda c: 1 if self._level_up_soft_protect(c, _cnt) else 0)
            except Exception:
                pass
        # 补色优先：升级会把时钟区清空，之后能提供颜色的只有等级区。用户要求
        # 「3 级之前等级区就该满足卡组需要的颜色」，所以这里先把缺的颜色补进等级区。
        # ── 等级区调色（用户规格）──────────────────────────────────────────
        # 「第一次优先选择卡组颜色占比最高的种类，第二次选次高，第三次再次，优先选
        #   等级低的角色卡，被选颜色需要卡组有助太刀外的 1 级及以上卡，如果实在没有
        #   符合条件的颜色可选之前选过的同色」——见 `_level_color_target()`。
        # 放在最前是刻意的：与既有「3 级前等级区要满足卡组颜色」同向，且不被凑任务挤掉。
        # 受保护卡不参与：`pool` 建池时已排除高潮与联动人。
        if getattr(self, "use_level_color_plan", True):
            try:
                _tgt = self._level_color_target()
            except Exception:
                _tgt = ""
            if _tgt:
                _tw = [c for c in pool
                       if (getattr(c.card, "color", "") or "") == _tgt]
                if _tw:
                    # 同色内优先**等级低**的角色卡（用户明确要求）
                    _tw.sort(key=lambda c: (
                        int(getattr(c.card, "level", 0) or 0),
                        0 if getattr(c.card, "is_character", False) else 1))
                    return _tw[0]
        # 兜底：原有的「缺什么颜色补什么颜色」（调色目标不在翻开的这几张里时走这里）
        _need, _have, _want = self._color_state(include_clock=False)
        if _want and getattr(self, "levelup_fill_color", True):
            _w = [c for c in pool
                  if (getattr(c.card, "color", "") or "") in _want]
            if _w:
                return _w[0]
        # `+nextcombo`：**等级区类任务**优先（用户：「等级区任务一般是升级选卡选择对应
        # 的卡进等级区就行」）—— 翻开的卡里有任务目标卡名时，优先放进等级区，为下回合
        # 联动凑条件。放在补色之后是刻意的：补色是「3 级前等级区要满足卡组颜色」的既有
        # 要求，不因凑条件被挤掉。
        if getattr(self, "use_next_combo_plan", False):
            try:
                for _z, _nm, _need, _owner in self._combo_task_board(self.view):
                    if _z != "level" or not _nm:
                        continue
                    for c in pool:
                        # 条件可能是卡名、颜色或特征（用户：等级区任务除卡名外
                        # 还有等级/颜色需求，具体看卡效果）
                        if self._task_target_matches(c, _nm):
                            return c
            except Exception:
                pass
        # prefer the color of the deck's main color
        main = self._main_color()
        for c in pool:
            if c.card.color == main:
                return c
        return pool[0]

    # ------------------------------------------------------------------ turn decisions
    def decide_mulligan(self, game: Game, player: PlayerState) -> List[CardInstance]:
        # swap high-level cards we cannot play soon and excess climaxes
        # `+aggmull`（标定开关，默认关）：把「打不出」的阈值从 等级 > 当前+1 收紧成
        # 等级 > 当前。Lv0 开局前者平均只换 1.13 张、后者 2.33 张
        # （`tools/probe_mulligan_stats.py`）；哪个更好要靠配对 A/B（`tools/ab_pair.py`）。
        _lv_gap = 0 if bool(getattr(self, "mulligan_aggressive", False)) else 1
        # `+mullev[余量]`（默认关）：把「等级 > 当前+gap 就换」的硬规则换成**期望收益比较** ——
        #   留着的价值 = `_select_value(c)` − level_gap_penalty × max(0, 等级 − (当前+1))
        #   换的期望   = 剩余牌库里各卡 `_select_value` 的平均（**自己牌库已知 ⇒ 可算期望**）
        #   换成 ⟺ 留着的价值 < 期望 + 余量
        # 潮的规则与玩家纠正保持原样（用户 09-15 策略优先）。
        _mev = bool(getattr(self, "use_mulligan_ev", False))
        _mexp = None
        if _mev:
            try:
                _vals = [float(self._select_value(x)) for x in list(player.deck or [])]
                _mexp = (sum(_vals) / len(_vals)) if _vals else None
            except Exception:
                _mexp = None
            if _mexp is None:
                _mev = False
        try:
            _mpen = float(getattr(self, "mulligan_level_penalty", 60.0) or 60.0)
            _mmargin = float(getattr(self, "mulligan_ev_margin", 0.0) or 0.0)
        except Exception:
            _mpen, _mmargin = 60.0, 0.0
        out = []
        # 用户规格（2026-09-26）：非资源型联动潮换掉、资源型联动潮最多留 2 张；
        # 1 级及以上且不是资源型联动人的角色换掉（资源型联动人留着）。
        # 开关 `use_mulligan_plan`；关掉 ⇒ 回到旧的「潮 >2 全换 / 等级 > 当前+gap 才换」。
        _plan = bool(getattr(self, "use_mulligan_plan", True))
        _keep_cx = 0
        for ci in player.hand:
            c = ci.card
            if _plan and not _mev:
                if c.is_climax:
                    try:
                        _res_cx = (self._climax_kind(ci) == "res")
                    except Exception:
                        _res_cx = False
                    if not _res_cx:
                        out.append(ci)          # 非资源型联动潮 ⇒ 换
                    elif _keep_cx < 2:
                        _keep_cx += 1           # 资源型联动潮：留前 2 张
                    else:
                        out.append(ci)
                    continue
                if c.is_event:
                    # 资源型事件（检索/回收/抽牌/回血/Bond）⇒ 留着（用户 2026-09-26 补充规格）。
                    # 非资源型事件继续走下面的等级阈值。
                    try:
                        if self._is_res_event(ci):
                            continue
                    except Exception:
                        pass
                try:
                    _lv_i = int(getattr(c, "level", 0) or 0)
                except Exception:
                    _lv_i = 0
                if _lv_i >= 1 and not self._is_res_combo_person(ci):
                    out.append(ci)
                continue
            if c.is_climax:
                # keep at most 2 climaxes
                if sum(1 for x in player.hand if x.card.is_climax) > 2 and ci not in out:
                    out.append(ci)
                continue
            if _mev:
                try:
                    _keep = float(self._select_value(ci)) - _mpen * max(
                        0, int(getattr(c, "level", 0) or 0) - (int(player.level_number or 0) + 1))
                except Exception:
                    _keep = 0.0
                if _keep < _mexp + _mmargin:
                    out.append(ci)
                continue
            if c.level > player.level_number + _lv_gap:
                out.append(ci)
        # 玩家纠正（`ai_corrections`）：
        #   * `("mulligan_swap", 卡号, 手牌序号)` 被 ❌ ⇒ **这一张**不换；
        #   * 同键被**指定** ⇒ 强制换掉这一张；`("mulligan_keep", 卡号, 手牌序号)` 被指定 ⇒ 强制保留。
        #   * 序号是 `"-"` 的旧规则按**卡号**匹配（兼容玩家以前录下的规则）。
        #   用「卡号 + 手牌序号」而不是只按卡号：手牌里两张同名卡要能分别决定（用户要求）。
        _hand = list(getattr(player, "hand", None) or [])
        _pos_of = {}
        for _i, _ci in enumerate(_hand):
            _pos_of[id(_ci)] = _i

        def _mkeys(_kind: str, _i: int) -> tuple:
            _cid_i = str(getattr(_hand[_i].card, "card_id", "") or "")
            return (_kind, _cid_i, str(_i)), (_kind, _cid_i, "-")

        # 用户规格（2026-09-26）：卡组构成里有「登场绊资源型联动人」（`GFL/SZ11-004`
        # 1 效果那类）时，置换阶段可以**以一张资源型联动人为置换目标** —— 最多一张：
        # 把手牌里最不值钱的那张 0 级非资源型联动人换出去博它。
        # 手牌已有资源型联动人 ⇒ 目标已达成，不再弃牌。
        # 放在玩家否决（`_veto_m`）之前 ⇒ 玩家标记不换的卡照样能拦住这一张。
        if _plan and not _mev and getattr(self, "use_mulligan_res_target", True):
            try:
                if self._deck_has_onplay_bond_res():
                    # ① 优先丢「绊的回收目标」（用户 2026-09-26）：引擎的 `Bond` 从休息室
                    #    按卡名取牌、没有目标就白发动 ⇒ 把目标丢进休息室**不亏**，
                    #    而且置换本身让你多过一张牌。这一支**不看**手牌是否已有资源型
                    #    联动人 —— 目标自己可能就是资源型联动人（实测 `GFL/SZ11-002`
                    #    的卡名正是 AN-94 要的 `AK-12`）。
                    _bond_t = [c for c in self._hand_bond_targets()
                               if c in _hand and c not in out
                               and not getattr(c.card, "is_climax", False)]
                    if _bond_t:
                        out.append(min(_bond_t, key=lambda x: float(self._select_value(x))))
                    elif not any(self._is_res_combo_person(c) for c in _hand):
                        # ② 手牌既没有绊目标、也没有资源型联动人 ⇒ 退回「博一张」：
                        #    丢最不值钱的 0 级非资源型联动人
                        _cand = [c for c in _hand
                                 if getattr(c.card, "is_character", False)
                                 and not self._is_res_combo_person(c)
                                 and int(getattr(c.card, "level", 0) or 0) == 0
                                 and c not in out]
                        if _cand:
                            out.append(min(_cand, key=lambda x: float(self._select_value(x))))
            except Exception:
                pass
        _veto_m = self._correction_veto(game, player)
        if _veto_m:
            _keep_out = []
            for _ci in out:
                _i = _pos_of.get(id(_ci), -1)
                if _i >= 0:
                    _k1, _k2 = _mkeys("mulligan_swap", _i)
                    if _k1 in _veto_m or _k2 in _veto_m:
                        continue
                _keep_out.append(_ci)
            out = _keep_out
        for _pm in self._correction_prefer(game, player):
            if not _pm:
                continue
            _kind_m = str(_pm[0])
            _cid_m = str(_pm[1])
            _extra_m = str(_pm[2]) if len(_pm) > 2 else "-"
            _target = None
            if _extra_m not in ("", "-"):
                try:
                    _j = int(_extra_m)
                    if 0 <= _j < len(_hand) \
                            and str(getattr(_hand[_j].card, "card_id", "")) == _cid_m:
                        _target = _hand[_j]
                except Exception:
                    _target = None
            if _target is None:                 # 旧规则 / 序号已失效 ⇒ 退回按卡号
                for _ci in _hand:
                    if str(getattr(_ci.card, "card_id", "")) == _cid_m:
                        _target = _ci
                        break
            if _target is None:
                continue
            if _kind_m == "mulligan_swap" and _target not in out:
                out.append(_target)
            elif _kind_m == "mulligan_keep" and _target in out:
                out.remove(_target)
        return out

    def decide_clock(self, game: Game, player: PlayerState) -> bool:
        self._check_pause()
        """时计阶段决策：补手牌 / 保血量 / 警铃 / 升级斩杀。"""
        cl = len(player.clock)
        has_alarm = any(any(getattr(ab, "trigger", "") == "Alarm" for ab in ci.card.abilities)
                        for ci in player.hand)
        # 时计 2-6 且费用充足：放时计区升级（出 3 级斩杀）
        upgrade_shot = 2 <= cl <= 6 and len(player.stock) >= 3 and player.level_number < 3 \
            and any(self._is_kill_combo(c) for c in player.hand)
        # 升级规划（`+levelplan`）：把「为斩杀冲刺」扩成「为本回合计划要出的角色冲刺」。
        # 依据：探针 probe_config_plan 测得本卡组的联动配置里 **28.7% 卡在「等级不够」**
        # （联动人在手、却出不来），而原来的 upgrade_shot 只认 `_is_kill_combo` ——
        # 「为了把资源型联动人升到能出的等级」这个动机完全缺失。
        # 这里同时要求 **费用够出它**：升级本身不花钱，但要出那个人要钱。
        if getattr(self, "level_plan", False) and not upgrade_shot \
                and 2 <= cl <= 6 and player.level_number < 3:
            try:
                upgrade_shot = any(
                    getattr(c.card, "is_character", False)
                    and self._effective_level(c) > player.level_number
                    and (c.card.level == 0 or player.has_color(c.card.color))
                    and len(player.stock) >= int(getattr(c.card, "cost", 0) or 0)
                    and (self._has_combo_ability(c)
                         or int(getattr(c.card, "level", 0) or 0) >= 2)
                    for c in player.hand)
            except Exception:
                pass
        # 关键规则（battle._clock_phase）：放时计 = 放 1 张 + **抽 2 张**，所以每次
        # 都是净赚 1 张手牌 + 1 点升级进度，代价只是时钟 +1。据此分等级：
        #   * 0-1 级：升级是纯收益（解锁高等级卡、时钟清空、6 张进休息室喂回收），
        #     而放时计本身就净赚 1 张 —— 只要手里有卡、时钟没到 7 就放，接近 100%。
        #     原来那条「手牌 ≤ clock_hand_stop 就不放」把时计当纯消耗算，与规则不符。
        #   * 2 级：升级不再是纯收益——要留 2-4 的时计（血线）去吃对方斩杀，
        #     所以到 clock_lv2_max(4) 就停；未到上限时照放（仍净赚 1 张）。
        #   * 3 级：升级 = 败北，只有警铃卡 / 斩杀冲刺才放。
        _lv = int(player.level_number or 0)
        if has_alarm and cl < 6:
            return True                       # 警铃卡放入时计区利用效果
        if upgrade_shot:
            return True                       # 升级窗口期冲刺
        if _lv <= 1:
            # 0-1 级：放到 7 就升级，正是想要的，所以上限放到 clock_max+1
            return bool(player.hand) and cl < self._param("clock_max", SC_CLOCK) + 1
        if _lv >= 3:
            return False
        if cl >= self._param("clock_max", SC_CLOCK):
            return False
        if cl >= self._param("clock_lv2_max", SC_CLOCK):
            # 踩线例外（`+levelupedge`，用户第 2 条）：2 级、时钟 5 —— 放这第 6 张后
            # 只要再有一个"时计 cost / 刷新罚血 +1"就踩到 7 升级 ⇒ 允许突破 lv2 上限。
            if not (getattr(self, "use_levelup_edge", False) and cl == 5
                    and self._levelup_edge_ok(self.view)):
                return False
        return bool(player.hand)

    def _clock_keep_in_hand(self, c) -> bool:
        """时计材料里要**留手**的卡（用户规格①）：斩杀联动人 / 斩杀联动潮。

        0-1 级它们本来也出不来，可以当时计材料 ⇒ 过滤只在**等级 >= 2** 时生效。
        """
        try:
            # 判据要**不受临时降级影响**（套件用 `_kill_level` 把卡面临时降级来观测行为）：
            #   ① 下回合计划要用的卡（`_next_combo_keep`，无条件）；
            #   ② 卡面**原始等级 >= 3** 的联动人（斩杀联动人）——不用 `_is_kill_combo`，
            #      后者会被"降级"改变结论。
            if self._next_combo_keep(c):
                return True
            cd = getattr(c, "card", c)
            if getattr(cd, "is_climax", False):
                return self._climax_kind(c) == "kill"
            return (bool(self._has_combo_ability(c))
                    and int(getattr(cd, "level", 0) or 0) >= 3)
        except Exception:
            return False

    def choose_clock_card(self, game: Game, player: PlayerState) -> Optional[CardInstance]:
        # 用户规格①（本次复核恢复）：**等级 >= 2 时斩杀联动人 / 斩杀联动潮留手** ——
        # 外层先把它们从候选集里剔除（`_choose_clock_card_inner` 只读 `player.hand`，
        # 因此用"临时替换手牌"实现外层过滤；套件的可观测点正是这个候选集）。
        # 规格①②（本会话恢复）：**外层过滤** —— 套件的可观测点是进入 inner 前的候选集，
        # 所以在这里把手牌换成过滤后的列表（`player.hand` 可写，已实测）。
        #   ① **玩家等级 >= 2** 且该卡要留手（斩杀联动人 / 斩杀联动潮）⇒ 不进候选集；
        #   ② 同名 >= 2 张时放一张进时计；消融 `+noclockkillhold` ⇒ 无条件留手。
        _keep = None
        try:
            _lv_now = int(getattr(player, 'level_number', 0) or 0)
            _hold_uncond = not getattr(self, 'use_clock_kill_hold_lv2', True)
            _src = list(getattr(player, 'hand', None) or [])
            _filt = []
            for _c in _src:
                if not self._clock_keep_in_hand(_c):
                    _filt.append(_c)
                    continue
                if _hold_uncond:
                    continue
                if _lv_now < 2:
                    _filt.append(_c)
                    continue
                _nm = str(getattr(getattr(_c, 'card', _c), 'name', ''))
                _same = sum(1 for _x in _src if str(getattr(getattr(_x, 'card', _x), 'name', '')) == _nm)
                if (_same >= 2 and _lv_now == 2
                        and getattr(self, 'use_clock_kill_fetch_pick', True)
                        and self._is_kill_combo_fetch_person(_c)):
                    _filt.append(_c)
            if _filt and len(_filt) != len(_src):
                _keep = _src
                player.hand = _filt
        except Exception:
            _keep = None
        try:
            _r = self._choose_clock_card_inner(game, player)
        finally:
            if _keep is not None:
                try:
                    player.hand = _keep
                except Exception:
                    pass
        # 用户规格（2026-09-26）：非 0 级时潮不当时计材料（潮是要用的）；**斩杀回合例外**。
        try:
            _kill_turn = bool(self._kill_turn())
        except Exception:
            _kill_turn = False
        try:
            if (_r is not None and getattr(getattr(_r, "card", _r), "is_climax", False)
                    and int(getattr(player, "level_number", 0) or 0) > 0
                    and not _kill_turn
                    and getattr(self, "use_clock_avoid_climax", True)):
                _nocx = [c for c in (getattr(player, "hand", None) or [])
                         if not getattr(getattr(c, "card", c), "is_climax", False)]
                if _nocx:
                    return min(_nocx, key=lambda c: self._card_value(c))
        except Exception:
            pass
        return _r

    def _choose_clock_card_inner(self, game: Game, player: PlayerState) -> Optional[CardInstance]:
        # 用户规格①（本会话恢复）：**等级 >= 2 时斩杀联动人 / 斩杀联动潮留手** ——
        # 直接在候选来源上过滤（包装层替换 `player.hand` 无效：该属性不可写，赋值被吞）。
        # 消融 `+noclockkillhold` ⇒ 回到**旧行为：无条件留手**。
        try:
            _lv_now = int(getattr(player, "level_number", 0) or 0)
            _hold_uncond = not getattr(self, "use_clock_kill_hold", True)
            _src_hand = list(player.hand or [])
            _hand = []
            for _c in _src_hand:
                if not self._clock_keep_in_hand(_c):
                    _hand.append(_c)
                    continue
                # 要留手的卡（斩杀联动人 / 斩杀联动潮）：
                if _hold_uncond:            # 消融 `+noclockkillhold` ⇒ 旧行为：无条件留手
                    continue
                if _lv_now < 2:             # 规格①：<2 级不留手（本来也出不来）
                    _hand.append(_c)
                    continue
                _nm = str(getattr(getattr(_c, "card", _c), "name", ""))
                _same = sum(1 for _x in _src_hand
                            if str(getattr(getattr(_x, "card", _x), "name", "")) == _nm)
                if _same >= 2:              # 规格②：同名 >= 2 张 ⇒ 放一张进时计
                    _hand.append(_c)
            if not _hand:
                _hand = _src_hand
        except Exception:
            _hand = list(player.hand or [])
        # 1) 警铃（Alarm）卡优先放时计区 —— 但**带 OnPlay 效果**的 Alarm 卡要留手：
        #    它的价值在登场那一刻（如 CSM/S96-054 登场检索 1 张 lv<=1 角色，顺带把
        #    休息室的卡放进时钟区调色），时计阶段把它拿走就再也发动不了。
        #    用户策略：这类卡优先用来发动检索，而不是当时计区的 Alarm 载体。
        alarm = [c for c in _hand
                 if any(getattr(ab, "trigger", "") == "Alarm" for ab in c.card.abilities)]
        if alarm:
            if getattr(self, "alarm_keep_onplay", True):
                stay = [c for c in alarm
                        if not any("OnPlay" in (getattr(ab, "trigger", "") or "")
                                   for ab in c.card.abilities)]
            else:
                stay = list(alarm)
            if stay:
                return min(stay, key=lambda c: self._card_value(c))
            # 手里所有 Alarm 卡都带 OnPlay 效果（如 S96-054 的登场检索 + 调色）：
            # 不在这一步消耗它们 —— 交给下面的分支去挑别的卡，实在没有才兜底。
            # 它的闪光点是登场那一刻，时计阶段拿走就永远发动不了（用户策略：
            # 优先用来发动检索，而不是当时计区的 Alarm 载体）。
        lvl = player.level_number
        climaxes = [c for c in _hand if c.card.is_climax]
        # 2) 0 级：**非资源型联动潮**，或 ≥2 张**资源型联动潮** -> 最高优先级
        #    用户 2026-09-19：「4 的低级联动潮，改为资源型联动潮」—— 资源型联动（检索/回收/
        #    抽牌/回血）平时就赚、值得留手；斩杀型与「没有指定潮名」的潮在 0 级用不上，
        #    优先当时计材料。判据与置换规格同一把尺：`_climax_kind(ci) == "res"`。
        if lvl == 0 and climaxes:
            if getattr(self, "use_clock_res_climax", True):
                _res = [c for c in climaxes if self._is_res_climax(c)]
                _non = [c for c in climaxes if not self._is_res_climax(c)]
                if _non:
                    return _non[0]
                # 用户规格（2026-09-26）：门槛随**手牌里 0 级角色的张数**变 ——
                # 0 级角色 ≥3 张（手牌不紧、资源潮更该留）⇒ 从「资源潮 ≥2 张」
                # 收紧成「>2 张（≥3 张）」；角色不足时保持 ≥2（靠它过牌）。
                _need = 2
                _gate_hit = False
                if getattr(self, "use_clock_res_count_gate", True):
                    _lv0_chars = 0
                    for _c in _hand:
                        _cd = getattr(_c, "card", _c)
                        if (getattr(_cd, "is_character", False)
                                and int(getattr(_cd, "level", 0) or 0) == 0):
                            _lv0_chars += 1
                    if _lv0_chars >= 3:
                        _need = 3
                        _gate_hit = True
                if len(_res) >= _need:
                    return _res[0]
                # 门槛命中但资源潮没超过 2 张 ⇒ 明确**留手**：必须把它们从后面的候选池
                # 里摘掉。只抬高门槛是不够的 —— 第 4 分支按 `_ckey`（含
                # `_prio(c,"clock")`）排序，潮的时计定价本来就高，实测
                # [2 资源潮 + 3 个 0 级角色] 光「不无条件返回」仍然会选中潮。
                if _gate_hit and _res:
                    _hand = [c for c in _hand if c not in _res] or _hand
            else:
                non_low = [c for c in climaxes if not self._is_low_combo(c)]
                if non_low:
                    return non_low[0]
                low = [c for c in climaxes if self._is_low_combo(c)]
                if len(low) >= 2:
                    return low[0]
        # 3) 其次：当前不能使用的 2 级以上角色
        unusable = [c for c in _hand if c.card.is_character
                    and c.card.level >= 2
                    and self._effective_level(c) > player.level_number]
        if unusable:
            return min(unusable, key=lambda c: self._card_value(c))
        # 4) 1 级及以上：尽量不选高潮卡
        if lvl >= 1:
            pool = [c for c in _hand if not c.card.is_climax] or _hand
        else:
            pool = _hand
        # 斩杀联动卡留手 —— **只在玩家等级 ≥2 时生效**（用户 2026-09-19：0-1 级时它本来
        # 也出不来，留手没意义，可以当时计材料）。
        # 注：外层 `choose_clock_card` 的 `_keep` 过滤已按同一规格条件化（含 fetch 型的
        # "≥2 张才放一张"）；这一层保留，用于外层 `_keep` 为空、回退成全手牌的情形
        # （手里只剩斩杀联动人时仍按旧口径留手）。
        if lvl >= 2 or not getattr(self, "use_clock_kill_hold_lv2", True):
            non_kill = [c for c in pool if not self._is_kill_combo(c)]
            pool2 = non_kill or pool
        else:
            pool2 = pool
        # 特殊情况（用户 2026-09-19）：2 级时，「斩杀联动人且登场会**回收角色**」的卡
        # **可以优先进时计区**（推进升级），但手牌里**至少保留一张** ⇒ 这类卡 ≥2 张时
        # 才放其中 `_card_value` 最低的那张；只有 1 张就留着（以后登场发动回收）。
        if lvl == 2 and getattr(self, "use_clock_kill_fetch_pick", True):
            try:
                _fetch = [c for c in pool if self._is_kill_combo_fetch_person(c)]
                if len(_fetch) >= 2:
                    return min(_fetch, key=lambda c: self._card_value(c))
            except Exception:
                pass
        # 补色：缺的颜色优先放进时钟区。时钟区的卡**当下就提供颜色条件**
        # （`has_color` 查等级区 + 时钟区），而且升级时它是等级区的唯一来源，
        # 所以这是「3 级前把颜色凑齐」的第一道关口。
        _want = set()
        try:
            if getattr(self, "clock_fill_color", True):
                _want = self._color_state(include_clock=True)[2]
        except Exception:
            _want = set()
        _cb = float(self._param("clock_color_bonus", SC_MAIN)) if _want else 0.0

        _keep_search = (float(self._param("clock_keep_search", SC_MAIN))
                        if getattr(self, "clock_keep_search_on", True) else 0.0)

        def _ckey(c):
            col = getattr(c.card, "color", "") or ""
            v = (self._card_value(c) - self._prio(c, "clock")
                 - self._phase_prio(c, "clock")
                 - (_cb if col in _want else 0.0))
            if _keep_search and self._card_has_search(c):
                # 带**稳定检索**的卡留手：时计区会把它消耗掉（升级时或进等级区、
                # 或进休息室），而它的价值在打出去发动检索。用户实测
                # Forming an Alliance, Himeno（卡组检索事件）被当时计材料是浪费。
                v += _keep_search
            return v

        # 配置：时计优先级高的卡更容易被放入时计区
        return min(pool2, key=_ckey)

    def _color_pick_order(self, cards) -> list:
        """从休息室挑卡放进**时钟区**（调色）时的顺序。

        `SendFromWaitingRoomToBottom <n> <zone> <cond>` 这个成本实际是把休息室的卡
        放进 `<zone>`（S96-054 是 Clock），不是真的丢到牌库底 —— 主要用途是**调色**：
        可用颜色由等级区 + 时钟区决定，等级区是蓝色而卡组要用绿色时，把一张绿色卡
        放进时钟区就能把绿色条件补出来。

        用户策略排序：
          1. 优先补「卡组需要、但等级区/时钟区还没有」的颜色；
          2. 同样缺色时优先**角色卡** —— 升级时它能进等级区，颜色条件留得更久；
          3. 斩杀联动人 / 高潮卡 / 事件卡一般不动（都是要留着用的牌）；
          4. 不挑与已有颜色重复的角色卡，除非卡组几乎没有需要颜色的 1 级以上角色。
        """
        try:
            p = self.player
            have = set()
            for c in list(p.level) + list(p.clock):
                have.add(getattr(c.card, "color", "") or "")
            need = set()
            zones = [list(p.hand), list(p.deck), list(p.waiting_room),
                     list(p.clock), list(p.level)]
            _mem = getattr(p, "memory", None)
            if isinstance(_mem, dict):
                zones.append(list(_mem.values()))
            elif isinstance(_mem, (list, tuple)):
                zones.append(list(_mem))
            for z in zones:
                for c in z:
                    if c.card.is_character and c.card.level >= 1:
                        need.add(getattr(c.card, "color", "") or "")
            for c in p.all_stage_chars():
                if c.card.is_character and c.card.level >= 1:
                    need.add(getattr(c.card, "color", "") or "")
            want = need - have
            # 卡组几乎没有「需要颜色的 1 级以上角色」时，同色重复就不再是缺点
            strict = bool(want) and len(need) > 1

            def _key(c):
                card = c.card
                col = getattr(card, "color", "") or ""
                hole = col in want
                char = bool(card.is_character)
                keep = bool(card.is_climax or card.is_event)
                if not keep:
                    try:
                        keep = bool(self._is_kill_combo(c))
                    except Exception:
                        keep = False
                rank = 0 if (hole and char) else (1 if hole else (2 if char else 3))
                if char and not hole and col in have and strict:
                    rank += 1                 # 同色重复的角色卡降一档
                # 同档内先比**等级**：补色用 lv0/lv1 的角色卡就够（S96-067
                # 「Why so Delicate? Power」同样是红色 lv0），不该拿 lv3 的主力
                # （S96-074「A Moment on the Way Home, Power」）去当时钟材料。
                return (1 if keep else 0, rank,
                        int(getattr(card, "level", 0) or 0),
                        self._card_value(c))

            return sorted(cards, key=_key)
        except Exception:
            return sorted(cards, key=lambda c: self._select_value(c))

    def _discard_loss(self, ci, cur: int, view=None) -> float:
        """丢这张卡的**最终损失**（越小越该丢）：基础损失 + 用户规格的弃牌优先修正。

        用户规格（2026-09-26）：场上或手牌已有**单路联动人**时，它的**同名卡**丢弃优先级
        提升（减 `SINGLE_LANE_DUP_DISCARD_BONUS`）。修正放在这里而不是调用方，
        是为了让所有读「该不该丢」的地方口径一致。
        """
        try:
            loss = float(self._discard_loss_base(ci, cur, view))
        except Exception:
            loss = 0.0
        try:
            if self._single_lane_dup(ci):
                loss -= SINGLE_LANE_DUP_DISCARD_BONUS
        except Exception:
            pass
        # 用户规格（2026-09-26）：多选一里「贵效果需要的颜色」要留给后面的路 ⇒
        # 现在付**弃手牌**成本时优先丢**非**该颜色的卡（放在本体里，任何读取点都一致）。
        try:
            _kc = getattr(self, "_mcq_keep_color", None)
            if _kc and self._mcq_norm_color(
                    getattr(getattr(ci, "card", ci), "color", "")) == _kc:
                loss += MCQ_KEEP_COLOR_BONUS
        except Exception:
            pass
        return max(0.0, loss)

    def _discard_loss_base(self, ci, cur: int, view=None) -> float:
        """丢掉这张卡的**损失**（越小越该丢）—— 按「行动收益最大化」动态算。

        不再用固定档位，而是把两件事相加：

            loss = max(0, _select_value) + 上场加成(卡等级 - 当前等级)

          * `_select_value` 是「这张卡能带来多少收益」，已经把联动潮留手（场上
            有联动人 +60 / 联动人在牌库 +30）、非斩杀期不留斩杀潮、卡组需求、
            手牌高潮超上限每张 -25 都算进去了。负分表示「现在根本用不上」，
            不参与加分（clamp 到 0）。
          * 上场加成只奖励「现在 / 下一级就能打出去」的卡；还打不出去的和
            等级已经跟不上的都不加分。

        这样就不需要「集中/检索/应援豁免」这类特例：靠能力吃饭的卡
        `_select_value` 本来就高（In a Break = 160），即使等级差是 -3 也排在
        低价值前排杂鱼（5 分）前面；而 lv3 主力在 0 级时 `_select_value` 是负的
        （打不出去），不会因为「等级高」被误留。

        用户观点：弃牌不能简单「等级低优先」—— 手里一堆高级牌也打不出去，
        早期积压的高等级卡同样是负担。
        """
        try:
            v = float(self._select_value(ci))
        except Exception:
            v = 0.0
        if v < 0:
            v = 0.0
        if getattr(ci.card, "is_climax", False):
            # 潮没有等级曲线，但「配套联动人在不在场」决定它**现在**有没有用：
            # 场上和手牌都没有对应联动人时它就是废牌（用户策略：现在用不到的
            # 斩杀高潮卡该优先丢，而不是去丢一张还能用的角色卡）。
            try:
                if self._combo_partner(ci):
                    return v
                return v - float(self._param("discard_dead_climax", SC_MAIN))
            except Exception:
                return v
        try:
            gap = int(getattr(ci.card, "level", 0) or 0) - int(cur)
        except Exception:
            return v
        if gap >= 2:
            return v                                  # 还打不出去
        if gap == 1:
            return v + float(self._param("discard_bonus_next", SC_MAIN))
        if gap == 0:
            return v + float(self._param("discard_bonus_now", SC_MAIN))
        if gap == -1:
            return v + float(self._param("discard_bonus_prev", SC_MAIN))
        return v                                      # 差 <= -2：等级跟不上了

    def _is_low_combo(self, climax_ci: CardInstance) -> bool:
        """该高潮卡是否与低级（L0/L1）角色联动（低级联动高潮卡）。
        仅限指定具体高潮名的真联动；按潮的种类触发的不算。"""
        base = getattr(climax_ci, "card", climax_ci)
        names = self._climax_aliases(base)
        for c2 in list(self.view.my_hand) + list(self.view.my_chars):
            if c2.card.level <= 1:
                cnames = self._combo_climax_names(c2)
                if any(n in cnames for n in names):
                    return True
        return False

    # 「破坏」= 把对手牌库的牌移出牌库 / 降低其压缩率的效果（用户定义，见
    # `AI_EVALUATION.md` §4.3/§十二）。词汇表沿用 `tools/probe_damage_instances.py`
    # 的 `_MILL_OPS`，并补上 jp 解析产物的 `...ToWaitingRoom` 拼写（同义，另一处生成）。
    # 注：**我方**推牌（`Mill`）不算破坏对方，所以不列进来。
    _DESTROY_OPS = ("MillOpponent", "MillOpponentBottom", "OpponentMill",
                    "OpponentDeckToWR", "OpponentDeckBottomToWR", "OpponentDeckTopToWR",
                    "OpponentDeckBottomToWaitingRoom", "OpponentDeckTopToWaitingRoom",
                    "OpponentDeckTopPickToWR", "OpponentDeckBottomPeekCXToClock",
                    "MilledCountClimax")

    def _destroy_ops(self, ci):
        """这张卡的破坏效果出现在哪些触发时机（返回 `[(trigger, op)]`）。"""
        out = []
        for ab in (getattr(getattr(ci, "card", ci), "abilities", None) or []):
            trig = str(getattr(ab, "trigger", "") or "")
            stack = list(getattr(ab, "body", None) or [])
            while stack:
                st = stack.pop()
                op = str(getattr(st, "op", "") or "")
                if op in self._DESTROY_OPS:
                    out.append((trig, op))
                stack.extend(getattr(st, "children", None) or [])
        return out

    def _is_destroy_attacker(self, ci) -> bool:
        """**攻击触发**的破坏效果角色（用户规格里的「例外」）。

        破坏要落到对手牌库，必须真的攻击出去 ⇒ 这类卡有资格占一路前排。实测 csm 池
        2 张（`CSM/S96-029` 复合型=破坏即斩杀、`CSM/S96-043`），jp 池 93 张。
        """
        try:
            return any("OnAttack" in trig or "OnAttackEnd" in trig
                       for trig, _op in self._destroy_ops(ci))
        except Exception:
            return False

    def _destroyers_in_front(self) -> int:
        """我方前排（0/1/2）里「攻击触发的破坏效果角色」张数（用来实现「只允许一路」）。"""
        try:
            p = self.player
            return sum(1 for i in CENTER_STAGE
                       if p.stage.get(i) is not None
                       and self._is_destroy_attacker(p.stage[i]))
        except Exception:
            return 0

    def _has_finisher(self) -> bool:
        """手牌 / 场上（竖立）是否有斩杀联动人 —— 前排攻击位该留给它。"""
        try:
            p = self.player
            for c in list(p.hand):
                if not self._is_kill_combo(c):
                    continue
                # **打不出来**的斩杀人（等级/颜色不够）不该占着前排攻击位：
                # 例：lv0 时手握 3 级 `CSM/S96-029`，整个前中期都压着其他人不上前排是错的。
                # 判定走引擎同一套 `can_play_card`（等级 + 颜色 + 禁 play 标记）。
                try:
                    if p.can_play_card(c):
                        return True
                except Exception:
                    return True
            for i in CENTER_STAGE + BACK_STAGE:
                c = p.stage.get(i)
                if c is not None and str(getattr(c, "state", "")) == "stand" \
                        and self._is_kill_combo(c):
                    return True
        except Exception:
            pass
        return False

    def _front_prio_bonus(self, ci, pos: int, view) -> float:
        """前排攻击位的优先级（用户规格，`use_finisher_front` 开关）。

        「出牌与前排角色选择都优先于其他角色」的范围收窄为**最终用于前排攻击的角色**：
        中间可以让功能效果角色上来做调度，所以这里对它们只给一个小扣分，不禁止出牌；
        主阶段末由 `_front_attack_align_move` 把前排攻击位换给斩杀人。
        破坏效果角色（= 降低对方压缩率，攻击触发）例外，允许一路。
        """
        if pos not in CENTER_STAGE:
            return 0.0
        if not getattr(self, "use_finisher_front", True):
            return 0.0
        try:
            if self._is_kill_combo(ci):
                return float(self._param("finisher_front", SC_MAIN) or 0) / 50.0
            if self._is_destroy_attacker(ci):
                if self._destroyers_in_front() == 0:
                    return float(self._param("destroy_front", SC_MAIN) or 0) / 50.0
                return 0.0                      # 只允许一路
            if self._has_finisher():
                return -float(self._param("utility_front_pen", SC_MAIN) or 0) / 50.0
        except Exception:
            pass
        return 0.0

    def _is_kill_combo(self, ci: CardInstance) -> bool:
        """斩杀型联动：效果里指定了具体高潮名（联动条件）且效果含伤害/加魂/燃烧。
        不限于 OnClimaxPlay——如 M4A1（再演阶段高潮区有『向下一个前线』时燃烧）。"""

        def has_damage(steps):
            for st in steps:
                # 卡池实测（tools/scan_damage_ops.py，49362 张）：真正的伤害 op 是 Burn（2752）、
                # 真正的加魂 op 是 GainSoul（3718）；而 SoulIncrease / ExtraSoul / AddSoul /
                # Damage **一次都没出现**（保留只为兼容旧解析产物）。漏掉 GainSoul 会把
                # 「加魂型斩杀联动」判成非斩杀卡——卡池里有 107 张这样的卡
                # （tools/probe_kill_combo.py；对当前测试卡组「8风少钱」实测零影响：
                # 10437 次调用零漏判，所以这是一次行为等价修复）。
                _opn = str(getattr(st, "op", "") or "")
                # jp 侧的伤害 op 名与 EN 不同（`DamageRepeat` / `BurnPerMilledEventOrSoul` /
                # `DamageOpponent` …）—— 只列精确名会漏掉整批日文斩杀联动（实测 029 日文版）。
                # 自伤 `DamageSelf` 不算斩杀手段，排除。
                if _opn in ("Burn", "GainSoul", "SoulIncrease", "ExtraSoul",
                            "AddSoul", "Damage") \
                        or _opn.startswith("Burn") \
                        or (_opn.startswith("Damage") and "Self" not in _opn):
                    return True
                if getattr(st, "children", None) and has_damage(st.children):
                    return True
            return False

        if not self._combo_climax_names(ci):
            return False
        # 入参兼容**卡片实例或卡面对象**（`_is_res_combo_person` 文档承诺支持卡池的 Card；
        # 原先直接写 `ci.card.abilities` 会抛 AttributeError 并被外层吞掉 ⇒ 静默判成「非斩杀联动」）。
        for ab in getattr(getattr(ci, "card", ci), "abilities", None) or []:
            if has_damage(ab.body):
                return True
        return False

    def _kill_window(self) -> bool:
        """现在是「斩杀窗口」吗（用户判据）：

          * lv 2 且 clock 2-6       → 接近 3 级，先开始留斩杀潮
            （此刻斩杀联动卡可能还没上手，但等它上手时潮必须还在手里）
          * lv 3 且手里有斩杀联动卡 → 已经可以斩，留潮等卡

        与 `_kill_turn` 的区别：那个是「这回合就要斩」的判据（要求手里的斩杀卡
        且 clock 在升级窗口内）；这里是「该不该把斩杀潮捏在手里」的准备判据，
        所以 lv2 阶段不要求斩杀卡已经上手。
        """
        p = self.player
        try:
            lv = int(p.level_number or 0)
            n_clk = len(p.clock)
        except Exception:
            return False
        if lv == 2:
            return 2 <= n_clk <= 6
        if lv >= 3:
            try:
                return any(self._is_kill_combo(c) for c in p.hand)
            except Exception:
                return False
        return False

    def _onplay_stock_gain(self, ci) -> int:
        """这张卡**登场（OnPlay）效果**会把多少张卡放进费用区（用户 2026-09-19 补充）。

        用户：「联动人登场有放置卡到费用区的效果，计算时也要纳入」—— 这类效果等于给
        后续操作回血，所以判断"被拿的那张付得起吗"时要把这份产费算进可用费用。

        口径（**上限估计**）：OnPlay 能力体（含 children）里所有把卡移入费用区的步
        （`MoveCard` / `MoveCards` / `MoveCardStock` / `MoveCardToStock`，首个 arg 以
        `Stock` 开头）各计 1 张。不计步里的张数参数、不扣减同一能力里同时发生的付费
        步骤、也不看是否带条件 —— 宁可算进去（用户要的是"别漏算"）。
        `SendSelf Stock`（自己进费用区）与 `SearchLocationForTargets ["Stock", …]`
        （从费用区取卡）都**不算**产费。
        """
        total = 0
        try:
            for ab in (getattr(getattr(ci, "card", ci), "abilities", None) or []):
                if "OnPlay" not in str(getattr(ab, "trigger", "") or ""):
                    continue
                stack = list(getattr(ab, "body", None) or [])
                while stack:
                    st = stack.pop()
                    op = str(getattr(st, "op", "") or "")
                    args = [str(x) for x in (getattr(st, "args", None) or [])]
                    if op in ("MoveCard", "MoveCards", "MoveCardStock",
                              "MoveCardToStock") \
                            and args and args[0].lower().startswith("stock"):
                        total += 1
                    stack.extend(getattr(st, "children", None) or [])
        except Exception:
            pass
        return total

    def _kill_fetch_payable(self, ci) -> bool:
        """被拿的那张斩杀联动人「出场费用付得起」吗（用户 2026-09-19，含两次补充）。

        用户原话：「拥有登场检索/回收角色效果的斩杀联动人，在出场费用允许的情况下，
        所选择的目标应该也是斩杀联动人」，后续两次明确：
          ① 「**被拿的那张**斩杀联动人的费用付得起才拿」（不是来源卡的登场）；
          ② 减费效果要纳入 ⇒ 用引擎的 `effective_hand_cost`
             （`max(0, ci.cost + _hand_cost_adjust(...))`，含场上 `LoseCost` 类 cont 减费）；
          ③ 登场「把卡放进费用区」的效果也要纳入 ⇒ 加上 `_onplay_stock_gain`。

        判据：`费用区张数 + 登场产费 ≥ 实际登场费用`。
        不要求等级够（用户只提费用；等级不够时囤牌是另一回事）。
        """
        try:
            game = getattr(self, "game", None)
            if game is not None and hasattr(game, "effective_hand_cost"):
                cost = int(game.effective_hand_cost(self.player, ci))
            else:
                cost = int(getattr(ci, "cost", 0) or 0)
            avail = len(self.player.stock) + int(self._onplay_stock_gain(ci))
            return avail >= max(0, cost)
        except Exception:
            return False

    def _reserve_stock_for_kill(self) -> int:
        """必须为「潮已就位的斩杀人」预留的费用（用户 2026-09-26 核对结论）。

        返回手牌里这类卡的 `effective_hand_cost` **最小值**（没有则 0）。用途：主阶段开头的
        调度类起动能力不能把这笔费用吃掉 —— 否则「费用刚好够 029」时会变成打不出 029。
        """
        try:
            p = self.player
        except Exception:
            return 0
        need = []
        for c in (getattr(p, "hand", None) or []):
            try:
                if not self._is_kill_combo(c):
                    continue
                if not self._kill_person_climax_ready(c):
                    continue
                need.append(int(self.game.effective_hand_cost(p, c)))
            except Exception:
                continue
        return min(need) if need else 0

    def _ability_stock_need(self, ab) -> int:
        """起动能力要花多少点费用（`PayStock N` 合计；0 = 不花费用）。"""
        total = 0
        try:
            for st in _flat_steps(getattr(ab, "cost", None) or []):
                if str(getattr(st, "op", "") or "") not in ("PayStock", "PayStockBottom"):
                    continue
                args = getattr(st, "args", None) or []
                try:
                    total += int(args[0]) if args else 1
                except Exception:
                    total += 1
        except Exception:
            return 0
        return total

    def _kill_reserve_ok(self, ab) -> bool:
        """用这个能力**之后**，是否仍留得住「潮已就位的斩杀人」的费用。"""
        if not getattr(self, "use_kill_stock_reserve", True):
            return True
        try:
            rsv = self._reserve_stock_for_kill()
            if rsv <= 0:
                return True
            return len(self.player.stock) - self._ability_stock_need(ab) >= rsv
        except Exception:
            return True

    def _encore_costs_three_stock(self, ci) -> bool:
        """这次再演是不是要花 **3 个库存**（用户规格：AI 不使用 3 费再演）。

        与 `battle._pay_encore_cost` 同口径：
          * `_encore_specs` 为空 ⇒ 引擎走默认代价，就是 **3 stock** ⇒ 是；
          * `Encore 3` ⇒ 显式 3 费 ⇒ 是；
          * `Encore 2` / `Encore Discard 1 Any` / `Encore Clock` /
            `Encore SendStageChar 1` / `Encore`（免费）⇒ **不是** 3 费，不受限。
        """
        try:
            specs = self._encore_specs(ci)
            if not specs:
                return True
            rest = str(specs[0])[len("Encore"):].strip()
            if not rest:
                return False                      # 免费再演
            parts = rest.split()
            return bool(parts and parts[0].isdigit() and int(parts[0]) == 3)
        except Exception:
            return False

    def _encore_specs(self, ci) -> list:
        """这张卡的**自定义再演代价**串（与 `battle._encore_ability_triggers` 同口径）。

        形如 `Encore Discard 1 Any` / `Encore Clock` / `Encore 2`；空列表 = 用默认 3 费再演。
        """
        out = []
        try:
            base = getattr(ci, "card", ci)
            for ab in (getattr(base, "abilities", None) or []):
                trig = str(getattr(ab, "trigger", "") or "")
                if str(getattr(ab, "kind", "") or "") == "auto" and trig.startswith("Encore"):
                    out.append(trig)
            for st in (getattr(ci, "extra_abilities", None) or []):
                if str(getattr(st, "op", "") or "") == "EncoreAbility" \
                        and getattr(st, "args", None):
                    out.append(" ".join(str(a) for a in st.args))
        except Exception:
            pass
        return out

    def _encore_discard_ok(self, ci, player) -> bool:
        """带「**丢手牌为代价的再演**」且这笔代价**付得起**（`Encore Discard N [cond]`）。

        用户规格（2026-09-26）：对方的再演阶段，我方这类角色「一般都执行」——
        代价只是手牌，而再演能把它留在场上，通常划算。
        """
        try:
            for spec in self._encore_specs(ci):
                rest = str(spec)[len("Encore"):].strip()
                if not rest:
                    continue
                parts = rest.split()
                if not parts or parts[0] != "Discard":
                    continue
                n = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
                cond = " ".join(parts[2:]) if len(parts) > 2 else ""
                hand = list(getattr(player, "hand", None) or [])
                if not cond:
                    if len(hand) >= n:
                        return True
                    continue
                try:
                    from .effects import EffectContext, _eval
                    ctx = EffectContext(self.game, player, ci, self)
                    pool = [c for c in hand if _eval(ctx, cond, that=c)]
                except Exception:
                    pool = ([c for c in hand
                             if getattr(getattr(c, "card", c), "is_character", False)]
                            if "IsCharacter" in cond else hand)
                if len(pool) >= n:
                    return True
        except Exception:
            pass
        return False

    def _kill_person_encore_discard(self, ci) -> bool:
        """这张卡有「**丢手牌为代价的再演**」吗（`Encore Discard …`）。

        用户规格（2026-09-26）：潮没到位的斩杀人，若自身带这种再演、且**力量更大**，
        也可以放上前排打 —— 被打倒还能再演回来，风险被这笔再演兜住。
        引擎口径与 `battle._encore_ability_triggers` 一致：`ab.trigger.startswith("Encore")`
        （代价写在 trigger 串里，如 `Encore Discard 1 Any` / `Encore 2` / `Encore Clock`）。
        """
        try:
            base = getattr(ci, "card", ci)
            for ab in (getattr(base, "abilities", None) or []):
                trig = str(getattr(ab, "trigger", "") or "")
                if trig.startswith("Encore") and "Discard" in trig:
                    return True
            for e in (getattr(ci, "extra_abilities", None) or []):
                if str(getattr(e, "op", "") or "") != "EncoreAbility":
                    continue
                if "Discard" in " ".join(str(x) for x in (getattr(e, "args", None) or [])):
                    return True
            return False
        except Exception:
            return False

    def _kill_person_climax_ready(self, ci) -> bool:
        """这个斩杀联动人的联动潮**已就位**吗（在手牌 / 或已放进高潮区）。

        用户规格（2026-09-26）：「**没有对应潮的斩杀人更应该保留**，而不是拿上去打」——
        `_front_attack_align_move` 只换「潮已到位」的斩杀人上前排；拿不到潮的留在后排等潮，
        免得它（白板）把前排的大件挤走。
        """
        try:
            names = set(self._combo_climax_names(ci) or [])
            if not names:
                return False
            p = self.player
            for c in (getattr(p, "hand", None) or []):
                base = getattr(c, "card", c)
                if getattr(base, "is_climax", False) \
                        and (set(self._climax_aliases(base) or []) & names):
                    return True
            for c in (getattr(p, "climax_area", None) or []):
                base = getattr(c, "card", c)
                if set(self._climax_aliases(base) or []) & names:
                    return True
            return False
        except Exception:
            return False

    def _kill_set_ready(self) -> bool:
        """3 级、且**斩杀联动已拿齐**？（用户规格 2026-09-26）

        口径：等级 3（`level_number >= 3`；等级区 1 张 = 1 级，最多 3 张），
        手上或场上已有斩杀联动人，**且其联动潮已就位**（在手牌或高潮区 —— 复用
        `_kill_person_climax_ready`）。拿齐之后再拿「低级前排打手」没有意义。
        """
        try:
            p = self.player
            if int(getattr(p, "level_number", 0) or 0) < 3:
                return False
            people = [c for c in (list(getattr(p, "hand", None) or [])
                                  + list(p.all_stage_chars()))
                      if self._is_kill_combo(c)]
            if not people:
                return False
            return any(self._kill_person_climax_ready(c) for c in people)
        except Exception:
            return False

    def _is_res_fighter(self, ci) -> bool:
        """**资源型打手**（用户规格 2026-09-26）：前排能打 + 自带资源效果。

        卡例 CSM/S96-095：cont 加攻 + 登场授予效果 —— 能打又带资源；与纯后排型
        （应援 / 集中）区分：后者不上前排。
        """
        try:
            card = getattr(ci, "card", ci)
            if not getattr(card, "is_character", False):
                return False
            if int(getattr(card, "level", 0) or 0) < 1:
                return False
            if self._is_back_support(ci):
                return False
            return bool(self._fetch_effect_tier(ci) >= 1 or self._is_res_combo_person(ci))
        except Exception:
            return False

    def _deck_has_front_res_combo(self) -> bool:
        """卡组构成里有没有**前排的资源型联动**（前置条件）。

        没有 ⇒ 资源型打手（095 那类）的检索/回收优先级优于其他同级前排打手。
        """
        try:
            p = self.player
            pools = (list(getattr(p, "deck", None) or [])
                     + list(getattr(p, "waiting_room", None) or []))
            for c in pools:
                if self._is_res_combo_person(c) and not self._is_back_support(c):
                    return True
            return False
        except Exception:
            return False

    def _has_onplay_bond(self, ci) -> bool:
        """这张卡是否带「**登场绊**」：`auto/OnPlay*` 触发 + body 里 `Bond(...)`。

        实测 `GFL/SZ11-004 AN-94`（用户称「1 效果」）：
        `auto/OnPlay: PayCost(Discard 1 IsCharacter) → Bond(AK-12)`；
        它另有一条 `act: Discard[1, Any, SendSelf, BottomOfDeck] → SearchDeck 人形`。
        full 池里带登场绊的角色共 **681 张**。
        """
        try:
            card = getattr(ci, "card", ci)
            for ab in (getattr(card, "abilities", None) or []):
                if "OnPlay" not in str(getattr(ab, "trigger", "") or ""):
                    continue
                stack = list(getattr(ab, "body", None) or [])
                while stack:
                    st = stack.pop()
                    if str(getattr(st, "op", "")) == "Bond":
                        return True
                    stack.extend(getattr(st, "children", None) or [])
            return False
        except Exception:
            return False

    def _deck_has_onplay_bond_res(self) -> bool:
        """卡组构成里有没有「登场绊**资源型联动人**」（用户规格 2026-09-26）。

        实测：池里带登场绊的角色 681 张，其中同时是资源型联动人
        （`_is_res_combo_person`）的只有 **7 张** ⇒ 这是很窄的一条前提。
        """
        try:
            for c in (getattr(self.player, "deck", None) or []):
                base = getattr(c, "card", c)
                if not getattr(base, "is_character", False):
                    continue
                if not self._has_onplay_bond(c):
                    continue
                if self._is_res_combo_person(c):
                    return True
            return False
        except Exception:
            return False

    def _bond_target_names(self, ci) -> set:
        """这张卡「绊（Bond）」要回收的**目标卡名**（用户规格 2026-09-26）。

        引擎侧 `ws/effects.py::6242`：`Bond <name1>|<name2>` 从**休息室**按卡名把
        1 张加入手牌；休息室没有目标 ⇒ 效果直接 return（代价照付、白发动）。
        实测 `GFL/SZ11-004 AN-94`：`Bond(['AK-12'])`，而 `GFL/SZ11-002` 的卡名就是
        `AK-12` ⇒ 丢它进休息室正好给绊当目标。
        """
        try:
            out = set()
            card = getattr(ci, "card", ci)
            for ab in (getattr(card, "abilities", None) or []):
                if "OnPlay" not in str(getattr(ab, "trigger", "") or ""):
                    continue
                stack = list(getattr(ab, "body", None) or [])
                while stack:
                    st = stack.pop()
                    if str(getattr(st, "op", "")) == "Bond":
                        raw = " ".join(str(x) for x in (getattr(st, "args", None) or []))
                        for part in raw.replace("\\|", "|").split("|"):
                            part = part.strip()
                            if part:
                                out.add(part)
                    stack.extend(getattr(st, "children", None) or [])
            return out
        except Exception:
            return set()

    def _deck_bond_target_names(self) -> set:
        """卡组里所有「登场绊」卡要回收的目标名（不限资源型联动人）。"""
        out = set()
        try:
            for c in (getattr(self.player, "deck", None) or []):
                base = getattr(c, "card", c)
                if getattr(base, "is_character", False):
                    out |= self._bond_target_names(c)
        except Exception:
            pass
        return out

    def _hand_bond_targets(self) -> list:
        """手牌里能当「卡组绊目标」的卡（名字规范化口径与引擎一致，取不到就宽松匹配）。"""
        try:
            names = self._deck_bond_target_names()
            if not names:
                return []
            try:
                from .effects import _nm as _fx_nm
            except Exception:
                _fx_nm = None
            _norm = _fx_nm if callable(_fx_nm) else (lambda s: str(s or "").strip())
            want = {_norm(n) for n in names}
            out = []
            for c in (getattr(self.player, "hand", None) or []):
                base = getattr(c, "card", c)
                nm = str(getattr(base, "name", "") or "")
                key = _norm(nm)
                if key in want or any(k and (k in key or key in k) for k in want):
                    out.append(c)
            return out
        except Exception:
            return []

    def _same_name_in_hand(self, ci) -> int:
        """手牌里与该卡**同名**的张数（用户规格 2026-09-26）。"""
        try:
            _nm = str(getattr(getattr(ci, "card", ci), "name", "") or "")
            if not _nm:
                return 0
            return sum(1 for c in (getattr(self.player, "hand", None) or [])
                       if str(getattr(getattr(c, "card", c), "name", "") or "") == _nm)
        except Exception:
            return 0

    def _can_pay_lv0_fetch(self, ci) -> bool:
        """该卡登场效果的费用**付得起**吗（用户规格 2026-09-26）。

        判据：OnPlay 的显式费用（`PayCost` 里的纯数字）不超过现有费用区；
        另外时计区已 6 张时，任何"再进时计"的支付都会引发升级/逼近败北 ⇒ 视为付不起。
        """
        try:
            p = self.player
            _stock = len(getattr(p, "stock", None) or [])
            _clock = len(getattr(p, "clock", None) or [])
            card = getattr(ci, "card", ci)
            for ab in (getattr(card, "abilities", None) or []):
                if "OnPlay" not in str(getattr(ab, "trigger", "") or ""):
                    continue
                blob = (self._steps_flat(getattr(ab, "body", None) or [])
                        + " " + self._steps_flat(getattr(ab, "cost", None) or []))
                if "Clock" in blob and _clock >= 6:
                    return False                   # 再推时计会出事 ⇒ 付不起
                _need = 0
                for tok in blob.split():
                    if tok.isdigit():
                        _need = max(_need, int(tok))
                if "PayCost" in blob and _need > _stock:
                    return False
            return True
        except Exception:
            return True

    def _is_lv0_clock_fetch(self, ci) -> bool:
        """0 级角色，登场效果带**时计 cost** 且**从卡组检索**（用户规格 2026-09-26）。

        这类卡在**玩家 0 级**时不值得为了"多打一次"而付时计费出场 —— 手牌没有第二张
        可出角色时，宁可不从手牌出场攻击（少打一次）。
        """
        try:
            card = getattr(ci, "card", ci)
            if int(getattr(card, "level", 0) or 0) != 0:
                return False
            for ab in (getattr(card, "abilities", None) or []):
                if "OnPlay" not in str(getattr(ab, "trigger", "") or ""):
                    continue
                blob = (self._steps_flat(getattr(ab, "body", None) or [])
                        + " " + self._steps_flat(getattr(ab, "cost", None) or []))
                if "Clock" in blob and ("SearchDeck" in blob
                                        or "SearchLocationForTargets" in blob):
                    return True
            return False
        except Exception:
            return False

    def _fetch_target_available(self, ci) -> bool:
        """这张卡的调度效果**现在能兑现**吗（用户规格 2026-09-26）。

        判据：它有调度效果（`_fetch_effect_tier >= 1`），且**牌库或休息室里确有可拿的卡**
        （角色卡；若效果文本里点了特征，则要有该特征的卡）。用于出场加分 ——
        「回收/上手之后能立刻打出来继续检索」这条链要靠它。
        """
        try:
            if self._fetch_effect_tier(ci) < 1:
                return False
            p = self.player
            pools = list(getattr(p, "deck", None) or []) + list(getattr(p, "waiting_room", None) or [])
            chars = [c for c in pools if getattr(getattr(c, "card", c), "is_character", False)]
            if not chars:
                return False
            _txt = ""
            try:
                for ab in (getattr(getattr(ci, "card", ci), "abilities", None) or []):
                    _txt += self._steps_flat(getattr(ab, "body", None) or []) + " "
            except Exception:
                _txt = ""
            if "HasTrait" in _txt:
                for tok in _txt.split("HasTrait")[1:]:
                    _tr = tok.strip().split()[0] if tok.strip() else ""
                    if not _tr:
                        continue
                    for cand in chars:
                        if _tr in [str(t) for t in (getattr(cand.card, "traits", None) or [])]:
                            return True
                return False
            return True
        except Exception:
            return False

    def _fetch_effect_tier(self, ci) -> int:
        """调度效果的**分档**（用户规格 2026-09-26）：

          * **2 = 稳定检索/回收** —— 登场/起动就能拿牌：`SearchLocationForTargets` + `MoveCard Hand`、
            或 `RevealUpTo … MoveCard Hand`；
          * **1 = 集中 / 看顶** —— `Brainstorm` / `PeekTop`（算调度，但优先级低于稳定检索）；
          * **0 = 无**。

        **复合型**（同时具备两者）取**高档** ⇒ 不受降级影响。
        """
        try:
            card = getattr(ci, "card", ci)
            if not getattr(card, "is_character", False):
                return 0
            best = 0
            for ab in (getattr(card, "abilities", None) or []):
                if getattr(self, "use_fetch_excl_cx", True):
                    _trig = str(getattr(ab, "trigger", "") or "")
                    _blob = (self._steps_flat(getattr(ab, "body", None) or [])
                             + " " + self._steps_flat(getattr(ab, "cost", None) or []))
                    if ("Climax" in _trig or "ClimaxInZone" in _blob
                            or "SendClimax" in _blob or "CXZone" in _blob
                            or "SwapDeckHandClimax" in _blob):
                        continue
                flat = self._steps_flat(getattr(ab, "body", None) or [])
                if not flat:
                    continue
                if "SearchLocationForTargets" in flat and "MoveCard Hand" in flat:
                    return 2                     # **稳定检索/回收**（指定区域取牌）⇒ 最高档
                if "RevealUpTo" in flat and "MoveCard Hand" in flat:
                    # 用户规格（2026-09-26）：**带集中的效果本身就不够稳定**（看顶几张里能不能
                    # 挑到好牌取决于翻牌）⇒ 归档 1，不按稳定检索算。复合型（另有一条
                    # `SearchLocationForTargets` 取牌）仍走上面的 return 2，不受影响。
                    best = max(best, 1)
                if "SearchLocationForTargets" in flat and "Deck" in flat:
                    best = max(best, 2)
                elif "SearchLocationForTargets" in flat and "WaitingRoom" in flat:
                    best = max(best, 2)
                elif "PeekTop" in flat or "Brainstorm" in flat:
                    best = max(best, 1)
            return best
        except Exception:
            return 0

    def _has_fetch_effect(self, ci) -> bool:
        """这张角色卡自己有**调度（检索 / 回收 / 看牌）**效果吗（用户规格 2026-09-26）。"""
        try:
            card = getattr(ci, "card", ci)
            if not getattr(card, "is_character", False):
                return False
            for ab in (getattr(card, "abilities", None) or []):
                # 用户规格（2026-09-26）：**调度效果不包括高潮联动（CX コンボ）** ——
                # 那类检索/回收要靠"高潮区有对应潮"才发动，不是随时可用的调度。
                # 判据：trigger 含 Climax，或 body/cost 里出现 CX 相关条件/费用。
                if getattr(self, "use_fetch_excl_cx", True):
                    _trig = str(getattr(ab, "trigger", "") or "")
                    _blob = (self._steps_flat(getattr(ab, "body", None) or [])
                             + " " + self._steps_flat(getattr(ab, "cost", None) or []))
                    if ("Climax" in _trig or "ClimaxInZone" in _blob
                            or "SendClimax" in _blob or "CXZone" in _blob
                            or "SwapDeckHandClimax" in _blob):
                        continue
                flat = self._steps_flat(getattr(ab, "body", None) or [])
                if not flat:
                    continue
                if "SearchLocationForTargets" in flat and "Deck" in flat:
                    return True                     # 卡组检索
                if "SearchLocationForTargets" in flat and "WaitingRoom" in flat:
                    return True                     # 休息室回收
                if "RevealUpTo" in flat and "MoveCard Hand" in flat:
                    return True                     # 看 N 张拿 1
                if "PeekTop" in flat or "Brainstorm" in flat:
                    return True                     # 看顶 / 集中
            return False
        except Exception:
            return False

    def _has_kill_climax_in_hand(self) -> bool:
        """我方手牌或高潮区里有「斩杀联动潮」吗（用户规格 2026-09-26：097 推底决策的前提）。"""
        try:
            p = self.player
            people = [c for c in (list(getattr(p, "hand", None) or [])
                                  + list(p.all_stage_chars()))
                      if self._is_kill_combo(c)]
            if not people:
                return False
            names = set()
            for c in people:
                names |= set(self._combo_climax_names(c) or [])
            if not names:
                return False
            for pool in (list(getattr(p, "hand", None) or []),
                         list(getattr(p, "climax_area", None) or [])):
                for c in pool:
                    base = getattr(c, "card", c)
                    if getattr(base, "is_climax", False) \
                            and (set(self._climax_aliases(base) or []) & names):
                        return True
            return False
        except Exception:
            return False

    def _is_last_kill_lane(self, attacker) -> bool:
        """当前这次攻击是不是**我方本回合最后一路斩杀联动人**（用户规格 2026-09-26）。

        097 的触发（`OnOtherAttacks`）带 `source = attacker`；若攻击者是斩杀人，且场上
        **没有其它站立**的斩杀人，则这次就是最后一路 —— 之后不会再有 029 来磨牌库底，
        因此 097 的推底不再需要"留潮"，一律推掉（压对手牌库）。

        消融：`use_peek_last_lane_rule`（默认开）／`+nopeeklastlane`。
        """
        # 注：原先的 `use_peek_last_lane_rule`（最后一路 ⇒ 连磨底前也全推）与规格冲突，已废弃。
        try:
            if attacker is None or not self._is_kill_combo(attacker):
                return False
            p = self.player
            for c in p.all_stage_chars():
                if c is attacker:
                    continue
                if self._is_kill_combo(c) and str(getattr(c, "state", "")) == "stand":
                    return False          # 还有别的站立斩杀人 ⇒ 不是最后一路
            return True
        except Exception:
            return False

    def decide_trigger_order(self, ctx, info, trigger):
        """[NIK-65] 多个自效果同时触发时，由 AI 决定结算顺序（规则：该玩家自选）。

        `info` = [{'index', 'card', 'ability', 'key', 'name', 'ops'}]，返回 index 的排列。
        启发式（保守、可复现；开关 `use_trigger_order`，消融 `+notriggerorder`）：
          ① 需要支付费用的**靠后**（避免先付费后条件失效）；
          ② 信息/铺场类（看牌库、检索、抽牌）**靠前**（让后续决策掌握更多信息）；
          ③ 改变对手牌库 / 给伤害类（磨牌、烧伤害、送休息室）**靠后**（不可逆）；
          ④ 同级保持原顺序（稳定排序，同局面可复现）。
        """
        order = [it.get("index", i) for i, it in enumerate(info or [])]
        if not getattr(self, "use_trigger_order", True) or len(order) < 2:
            return order

        _pay_ops = ("PayCost", "PayCostSpecial", "PayExtra", "PayStock",
                    "DiscardOneAfterSearch", "Discard")
        _info_ops = ("Peek", "View", "PeekTopKeep2ToHand",
                     "OpponentPeekBottomPlaceBottomOrWR",
                     "SearchLocationForTargets", "SearchWaitingRoom",
                     "SearchWaitingRoomForTarget", "SearchDeckForTarget",
                     "ChooseCharacterFromTargets", "DrawCard")
        _hurt_ops = ("Burn", "Damage", "DamageRepeat", "Mill", "MillUpTo",
                     "MillSelfOrOpponent", "MillOpponentBottom", "MillOpponentTop",
                     "OpponentDeckBottomToWR", "OpponentDeckBottomToWaitingRoom",
                     "DeckTopToWR", "DeckTopToWRReveal")

        def _rank(it):
            ops = list(it.get("ops") or [])
            pay = 1 if any(o in _pay_ops or o.startswith("Pay") for o in ops) else 0
            gain = 0 if any(o in _info_ops or o.startswith(("Search", "Draw", "Peek", "View"))
                            for o in ops) else 1
            hurt = 1 if any(o in _hurt_ops
                            or o.startswith(("Mill", "OpponentDeck", "DeckTopToWR"))
                            for o in ops) else 0
            return (pay, gain, hurt, it.get("index", 0))

        return [it.get("index", 0) for it in sorted(info, key=_rank)]

    def decide_bottom_to_wr(self, ctx, ci) -> bool:
        """097「Easy revenge!」配合 029 的推底决策（用户规格 2026-09-26，CSM 卡组特化）。

        机制：029 的联动会 `OpponentDeckBottomToWR ['4']` —— 磨对手**牌库底 4 张**，
        伤害次数 = 其中**潮的张数**。097 在回忆区时，029 每次攻击触发
        「看对手牌库底 1 张 ⇒ 放底 or 送休息室」，于是：

          * **有斩杀联动潮** ⇒ 目标是把牌库底换成潮：看到**非潮就推掉**（送休息室），
            **看到潮就停**（放回底部，留着让 029 磨到）；
          * **没有斩杀联动潮** ⇒ 看到**什么都推掉**（压对手牌库／加速其刷新）。

        返回 True = 送进休息室（推掉），False = 放回卡组底（保留）。
        开关 `use_peek_bottom_to_wr`（默认开）／消融 `+nopeekbottomwr`。
        """
        if not getattr(self, "use_peek_bottom_to_wr", True):
            return False
        try:
            is_cx = bool(getattr(getattr(ci, "card", ci), "is_climax", False))
        except Exception:
            is_cx = False
        # 引擎时序：097（`OnOtherAttacks`，`source=attacker`）**先于** 029 的 `OnAttack`（磨底）。
        # 用户规格（2026-09-26）：**最后一路 029** 时那张潮不会再被磨 ⇒ 全部推掉。
        # 用户规格（2026-09-26 确认）：
        #   * **任何一路**：097 看到潮都先停下，让 029 的磨底先结算；
        #   * **最后一路 + 磨底之后**：剩余未执行的 097 **一律推掉**（牌库底已是磨过的新牌，
        #     留着潮也没有下一路 029 来磨了）；
        #   * **不是最后一路**：磨完之后仍按原规则继续（看到潮停、看到非潮推），
        #     把潮留给下一路 029 去磨。
        _last = False
        try:
            _last = bool(self._is_last_kill_lane(getattr(ctx, "source", None)))
        except Exception:
            _last = False
        if getattr(self, "_peek_after_mill", False) and _last:
            return True
        try:
            has_kill_cx = bool(self._has_kill_climax_in_hand())
        except Exception:
            has_kill_cx = False
        if not has_kill_cx:
            return True              # 没有斩杀联动潮 ⇒ 看到什么都推
        if is_cx:
            # 用户规格（2026-09-26）：看到潮 ⇒ **停下**，让 029 的磨底先结算，
            # 尚未执行的 097 推迟到那之后再继续（由 battle._run_event_queue 执行推迟）。
            self._peek_pending_hold = True
            return False
        return True                  # 非潮 ⇒ 推掉（把牌库底换成潮，等 029 磨）

    def _combo_climax_in_hand_bonus(self, ci) -> float:
        """这个联动人的联动潮**就在手牌**里 ⇒ 出场优先级提升（用户规格 2026-09-26 选 A）。

        口径与 `_discard_keep_climax` 一致：只认「潮在手」—— 潮在休息室/费用区不保证拿得回来。
        潮不在手的联动人**不动**（照旧按打手评分），以免把手牌里的斩杀人整体压低。
        """
        if not getattr(self, "use_climax_in_hand_first", True):
            return 0.0
        try:
            names = set(self._combo_climax_names(ci) or [])
            if not names:
                return 0.0
            for c in (getattr(self.player, "hand", None) or []):
                base = getattr(c, "card", c)
                if not getattr(base, "is_climax", False):
                    continue
                if set(self._climax_aliases(base) or []) & names:
                    return float(CLIMAX_IN_HAND_FIRST_BONUS)
            # 「潮已在高潮区」同样算就位（2026-09-26 整局探针：只认手牌时，已开潮的局面里
            #   029(245) 会被 083(250) 压过 ⇒ 首个动作变成先出 083）。与 `_kill_person_climax_ready`
            #   统一口径：潮在手 或 已开出，都说明联动能发动，就该优先上这个联动人。
            for c in (getattr(self.player, "climax_area", None) or []):
                base = getattr(c, "card", c)
                if set(self._climax_aliases(base) or []) & names:
                    return float(CLIMAX_IN_HAND_FIRST_BONUS)
            return 0.0
        except Exception:
            return 0.0

    def _discard_keep_climax(self, ci) -> bool:
        """这张潮是「某个斩杀联动人」的联动对象，而那个人还在己方可见区 ⇒ 弃牌时保护它。

        用户规格（2026-09-26）：074 的登场代价是「弃 3 张手牌」，标准线是**先把潮以外的手牌
        当代价**；潮被弃掉 ⇒ 联动打不出来，斩杀人拿到手也没用。
        """
        try:
            base = getattr(ci, "card", ci)
            if not getattr(base, "is_climax", False):
                return False
            names = set(self._climax_aliases(base) or [])
            if not names:
                return False
            p = self.player
            _zones = (list(getattr(p, "hand", None) or []),
                      list(p.all_stage_chars()),
                      list(getattr(p, "deck", None) or []),
                      list(getattr(p, "waiting_room", None) or []),
                      list(getattr(p, "memory", None) or []))
            for zone in _zones:
                for c in zone:
                    try:
                        # 用户实战（2026-09-26）：潮是联动的前提，**任何联动人**（斩杀型 / 资源型）
                        #   的潮都不该被当弃牌代价丢掉。原先只认 `_is_kill_combo`，于是 jp 侧
                        #   `公安対魔特異4課 早川アキ`（029 日文版，`_is_kill_combo = False`）
                        #   保不住自己的潮 `覚悟の抜刀` ⇒ 手牌 8 张时两张潮被弃。
                        if self._combo_climax_names(c) & names:
                            return True
                    except Exception:
                        continue
            return False
        except Exception:
            return False

    def _onplay_hand_cost_need(self, ci) -> int:
        """OnPlay 的代价是「弃 N 张手牌」⇒ 返回 N，否则 0（`PayCost ['Discard', N, …]`）。"""
        try:
            for ab in (getattr(getattr(ci, "card", ci), "abilities", None) or []):
                if "OnPlay" not in str(getattr(ab, "trigger", "") or ""):
                    continue
                stack = list(getattr(ab, "body", None) or [])
                while stack:
                    st = stack.pop()
                    if str(getattr(st, "op", "") or "") == "PayCost":
                        args = [str(x) for x in (getattr(st, "args", None) or [])]
                        if args and args[0].strip().lower().startswith("discard"):
                            try:
                                return int(args[1])
                            except Exception:
                                return 1
                    stack.extend(getattr(st, "children", None) or [])
            return 0
        except Exception:
            return 0

    def _onplay_hand_cost_first_bonus(self, ci) -> float:
        """OnPlay 代价是弃手牌 ⇒ **先出它**（后出会让代价变贵：手牌被别的出牌吃掉了）。

        用户规格（2026-09-26，场景⑦）：手牌 [074, 潮 051, 002, 004, 005] 时先出 002 ⇒ 手牌只剩 3 张，
        074 的「弃 3」就变成唯一选择（只能弃潮）；先出 074 才有「潮以外的手牌」可弃。
        """
        if not getattr(self, "use_handcost_first", True):
            return 0.0
        try:
            n = self._onplay_hand_cost_need(ci)
            if n <= 0:
                return 0.0
            p = self.player
            others = [c for c in (getattr(p, "hand", None) or []) if c is not ci]
            if len(others) < n:
                return 0.0
            # 「还有别的卡会被后续出牌消耗」的近似：别的**角色卡**里等级够出的张数。
            # 不用 `game.can_play_card()` —— 它对 CardInstance 取 `c.level`（实例字段），
            # 实例上没有该属性时抛 AttributeError，被外层 except 吞成 0
            # （实测：handcost=3 但 first_bonus 恒为 0.0，就是这个坑）。
            _lvl = int(getattr(p, "level_number", 0) or 0)
            _playable = 0
            for c in others:
                try:
                    _b = getattr(c, "card", c)
                    if getattr(_b, "is_climax", False):
                        continue
                    if int(getattr(_b, "level", 0) or 0) <= _lvl:
                        _playable += 1
                except Exception:
                    continue
            if _playable <= 0:
                return 0.0
            try:
                _keep = any(self._is_kill_combo(c) for c in others) or any(
                    getattr(getattr(c, "card", None), "is_climax", False)
                    and self._discard_keep_climax(c) for c in others)
            except Exception:
                _keep = False
            if not _keep:
                return 0.0
            return float(HANDCOST_FIRST_BONUS)
        except Exception:
            return 0.0

    def _kill_hand_climax_partner_reachable(self) -> bool:
        """手牌里有「某斩杀联动人的联动潮」，且那个斩杀人就在牌库或休息室（拿得到）。

        用户规格（2026-09-19，口径由用户二次收窄）：斩杀准备期只认**联动潮在手牌**
        ——潮在休息室/费用区/场上不算，因为那不保证拿得回来。等级门槛（≥2）由调用方把关。
        """
        try:
            p = self.player
        except Exception:
            return False
        names = set()
        for c in (getattr(p, "hand", None) or []):
            base = getattr(c, "card", c)
            if not getattr(base, "is_climax", False):
                continue
            for nm in (self._climax_aliases(base) or []):
                if nm:
                    names.add(str(nm))
        if not names:
            return False
        for zone in (getattr(p, "deck", None) or [],
                     getattr(p, "waiting_room", None) or []):
            for c in zone:
                try:
                    if self._is_kill_combo(c) and (self._combo_climax_names(c) & names):
                        return True
                except Exception:
                    continue
        return False

    def _is_kill_combo_fetch_person(self, ci) -> bool:
        """斩杀联动人，且**登场（OnPlay）效果会回收/检索角色**（用户 2026-09-19 特殊情况）。

        用途：2 级时这类卡可以优先进时计区推进升级（但手牌至少留一张）。
        """
        try:
            if not self._is_kill_combo(ci):
                return False
            for ab in (getattr(getattr(ci, "card", ci), "abilities", None) or []):
                if "OnPlay" not in str(getattr(ab, "trigger", "") or ""):
                    continue
                stack = list(getattr(ab, "body", None) or [])
                while stack:
                    st = stack.pop()
                    op = str(getattr(st, "op", "") or "")
                    args = " ".join(str(x) for x in (getattr(st, "args", None) or []))
                    blob = op + " " + args
                    if op in ("SearchWaitingRoom", "Salvage", "SearchDeck",
                              "SearchLocationForTargets", "SearchMemory"):
                        # 用户 2026-09-19：`HasTrait` 也是「检索角色」——
                        # `CSM/S96-029` 的 OnPlay 就是 `SearchWaitingRoom ['HasTrait', …]`，
                        # 原来的判据只找 `Character`/`IsCharacter`/`角色` ⇒ 它被判成非 fetch 型，
                        # 于是这条规格（拿牌优先取斩杀联动人 / 2 级可进时计区）在它身上全部失效。
                        _trait_ok = ("HasTrait" in blob
                                     and getattr(self, "use_fetch_person_trait", True))
                        if ("Character" in blob or "IsCharacter" in blob or "角色" in blob
                                or _trait_ok):
                            return True
                    if op in ("MoveCard", "MoveCards") and "Hand" in args \
                            and ("Character" in blob or "stage" in blob.lower()):
                        return True
                    stack.extend(getattr(st, "children", None) or [])
        except Exception:
            pass
        return False

    def _is_res_climax(self, climax) -> bool:
        """这张潮是不是「资源型联动潮」（配套联动人是检索/回收/抽牌/回血那一类）。

        与置换规格（§三十四）同一把尺：`_climax_kind(ci) == "res"`。
        用户 2026-09-19：时计选卡第 4 条的「低级联动潮」判据换成它。
        """
        try:
            return self._climax_kind(climax) == "res"
        except Exception:
            return False

    def _is_res_combo_person(self, ci) -> bool:
        """这张角色是不是「资源型联动人」（联动效果是检索/回收/抽牌/回血那一类）。

        与 `_climax_kind` 的二分法一致：有配套潮名 ⇒ 是联动人；不是斩杀型 ⇒ 资源型。
        用途：置换时这类人值得留手（用户 2026-09-26 规格）。
        """
        try:
            if not self._combo_climax_names(ci):
                return False
            return not self._is_kill_combo(ci)
        except Exception:
            return False

    def _climax_kind(self, climax) -> str:
        """这张潮配套的联动人属于哪一类（含牌库里的联动人）：

          "kill" = 斩杀型联动（Burn / GainSoul 等伤害效果）
          "res"  = 资源型联动（检索 / 回收 / 抽牌 / 回血等）
          ""     = 没有指定具体潮名的真联动
        """
        base = getattr(climax, "card", climax)
        names = self._climax_aliases(base)
        pool = list(self.view.my_chars) + list(self.view.my_hand)
        try:
            pool += list(self.view.cards_of("deck"))
        except Exception:
            pass
        kill = res = False
        for ci in pool:
            cnames = self._combo_climax_names(ci)
            if not cnames or not any(n in cnames for n in names):
                continue
            try:
                if self._is_kill_combo(ci):
                    kill = True
                else:
                    res = True
            except Exception:
                res = True
        return "kill" if kill else ("res" if res else "")

    def _combo_cost_uses_climax(self, ci) -> bool:
        """这张联动人的代价里是否要消耗一张高潮（送休息室）。

        这种联动一张潮只能打一次，也就是用户说的「只能出一路」。
        """
        for ab in getattr(ci.card, "abilities", None) or []:
            for st in getattr(ab, "cost", None) or []:
                op = getattr(st, "op", "") or ""
                blob = " ".join(str(x) for x in (getattr(st, "args", None) or []))
                if op in ("MoveCard", "MoveCards", "PayCost", "Discard") \
                        and "Climax" in blob:
                    return True
            stack = list(getattr(ab, "body", None) or [])
            while stack:
                st = stack.pop()
                op = getattr(st, "op", "") or ""
                blob = " ".join(str(x) for x in (getattr(st, "args", None) or []))
                if op in ("MoveCard", "MoveCards", "PayCost", "Discard") \
                        and "Climax" in blob:
                    return True
                stack.extend(getattr(st, "children", None) or [])
        return False

    def _kill_combo_self_fetch(self, climax) -> bool:
        """配套的斩杀联动人是否自带找卡 / 回收 / 检索（能把潮自己找回来）。

        自带的就不必在非斩杀期占着手牌位捏着那张潮（用户策略）。
        """
        base = getattr(climax, "card", climax)
        names = self._climax_aliases(base)
        pool = list(self.view.my_chars) + list(self.view.my_hand)
        try:
            pool += list(self.view.cards_of("deck"))
        except Exception:
            pass
        for ci in pool:
            cnames = self._combo_climax_names(ci)
            if not cnames or not any(n in cnames for n in names):
                continue
            try:
                if not self._is_kill_combo(ci):
                    continue
            except Exception:
                continue
            for ab in getattr(ci.card, "abilities", None) or []:
                stack = list(getattr(ab, "body", None) or [])
                while stack:
                    st = stack.pop()
                    op = getattr(st, "op", "") or ""
                    if op.startswith(("Search", "Bond", "Salvage", "Peek", "Reveal")):
                        return True
                    stack.extend(getattr(st, "children", None) or [])
        return False

    def decide_encore(self, game: Game, player: PlayerState, ci: CardInstance) -> bool:
        # [ENC-1] 有**自定义再演代价**（`Encore Discard/Clock/…`）时不看库存 —— 代价不是费用
        #   （引擎 `battle._pay_encore_cost` 只在 `Encore <数字>` 时收 stock）。原实现无条件
        #   要求 stock 门槛，会把「丢手牌再演」整类挡掉。
        _specs = self._encore_specs(ci)
        # 用户规格（2026-09-26）：**AI 不使用 3 费再演**。
        # 闸门必须按**实际代价**拦在最前面 —— 原来只挂在最后一支（手牌 <3）上，
        # 于是「优先级 ≥25」「高价值 / lv≥2」「对方回合丢手」三支照样会付 3 费。
        # 丢手牌 / 进时计 / `Encore 2` 这类不是 3 费，不受影响。
        if not getattr(self, "use_three_cost_encore", False) \
                and self._encore_costs_three_stock(ci):
            return False
        if not _specs and len(player.stock) < self._param("encore_stock", SC_ENCORE):
            return False
        hand = len(player.hand)
        # 用户规格（2026-09-26）：**对方的再演阶段**，我方带「丢手牌再演」的角色一般都执行。
        if getattr(self, "use_opp_encore_discard", True) \
                and player is not getattr(game, "turn_player", None) \
                and self._encore_discard_ok(ci, player):
            return True
        # 配置：再演优先级 ≥ 25 时始终再演
        if self._prio(ci, "encore") + self._phase_prio(ci, "encore") >= 25:
            return True
        # 高价值/高等级角色始终保（与选卡偏好一致：低级联动/高攻低费）
        if self._select_value(ci) >= self._param("encore_value", SC_ENCORE) or ci.level >= 2:
            return True
        # 手牌 < 3（对方回合结束手牌紧缺）才考虑 3 费再演
        # 用户规格（2026-09-26）：**AI 不要使用 3 费再演** ⇒ 这一支默认关闭
        # （开关默认 False；`+allow3costencore` 可恢复旧行为）。
        if getattr(self, "use_three_cost_encore", False) \
                and hand < self._param("encore_hand_max", SC_ENCORE) \
                and (ci.level >= 1 or self._card_value(ci) >= 150):
            # 同一回合不重复进行 3 费再演（除非高价值）
            if getattr(self, "_encore_used", False):
                return False
            self._encore_used = True
            return True
        return False

    def notify(self, ctx, title: str, message: str):
        """退場理由などの説明通知（AI はログのみ）。"""
        try:
            ctx.game.log(f"[通知] {title}: {message}")
        except Exception:
            pass

    # ------------------------------------------------------------------ main phase
    def do_main_phase(self, game: Game, player: PlayerState):
        self.game = game
        self.player = player
        # 阶段 1：每回合开始定一次基调（只记录，不参与决策）
        self.begin_turn()
        self._encore_used = False   # 每回合重置：3 费再演一回合最多一次
        player._end_main_phase = False   # 每回合主阶开始重置（效果可结束主阶）
        # 本回合已被引擎拒过的动作（键见 `_action_key`）：每次主阶段重置。
        self._rejected = set()
        # 本次主阶段已执行的换位次数（熔断用，见 `_repose_max`）
        self._repose_moves = 0
        self._last_swap_pair = None   # 每回合重置：立即回摆护栏（防来回振荡）
        self._swap_seen = set()       # 每回合重置：前排局面指纹（等效不重复）
        self._swap_pairs = set()      # 本回合已交换过的位置对（换位振荡护栏）
        self._last_swap_pair = None   # 上一次换的位置对（只拦立即回摆）
        self._swap_seen = set()       # 本回合出现过的**前排局面指纹**（等效不重复）
        # 玩家纠正（`ai_corrections`）：这个局面指纹下被 ❌ 否掉的动作，屏蔽后重选
        _veto = self._correction_veto(game, player)
        # 玩家**指定**的正确动作在 `_pick_main_action` 里优先返回（见那里），
        # 这样它走的是同一条决策/执行/记录路径。
        _pref = None
        steps = 0
        while steps < 40 and not game.game_over():
            if getattr(player, "_end_main_phase", False):
                break   # 效果结束主阶（EndMainPhase）
            steps += 1
            action = self._pick_main_action()
            if action is None:
                # 主阶段**结束前**的换位（用户规格）：前排若还有横置角色，把它移回后排。
                # 转成正常的 move 动作 ⇒ 走下面既有的 `elif kind == "move"` 分支，
                # 复用同一条执行 / 记录 / 慢速路径。移完 `continue`，下一轮再检查
                # （还有横置就继续移，没有则 `_repose_move()` 返回 None ⇒ 正常 break）。
                if getattr(self, "use_reposition", True) \
                        and self._repose_moves < self._repose_max():
                    try:
                        _rp = self._repose_move()
                        if _rp is not None and not self._back_dup_ok(_rp[0], _rp[1]):
                            _rp = None      # 会让后排出现同名 ⇒ 这次换位不做
                    except Exception:
                        _rp = None
                    if _rp is None and getattr(self, "use_assist_align", True):
                        # 没有横置角色要移了 ⇒ 检查后排应援有没有摆错格（对齐收益最大的列）
                        try:
                            _rp = self._assist_align_move()
                            if _rp is not None and not self._back_dup_ok(_rp[0], _rp[1]):
                                _rp = None
                        except Exception:
                            _rp = None
                    if _rp is not None:
                        action = ("move", int(_rp[0]), int(_rp[1]))
                        self._repose_moves += 1
                if action is None and getattr(self, "use_finisher_front", True) \
                        and self._repose_moves < self._repose_max():
                    # 用户规格：**最终用于前排攻击的角色**优先是斩杀联动人。
                    # 破坏效果角色例外（只允许一路）；功能角色照常出牌做调度。
                    try:
                        _rp = self._front_attack_align_move()
                        if _rp is not None and not self._back_dup_ok(_rp[0], _rp[1]):
                            _rp = None
                    except Exception:
                        _rp = None
                    if _rp is not None:
                        action = ("move", int(_rp[0]), int(_rp[1]))
                        self._repose_moves += 1
                if action is None and getattr(self, "use_reposition", True) \
                        and self._repose_moves < self._repose_max():
                    # 用户规格③：前排是「后排型」、后排是「非后排型」⇒ 交换
                    try:
                        _rp = self._backtype_swap_move()
                        if _rp is not None and not self._back_dup_ok(_rp[0], _rp[1]):
                            _rp = None
                    except Exception:
                        _rp = None
                    if _rp is not None:
                        action = ("move", int(_rp[0]), int(_rp[1]))
                        self._repose_moves += 1
                if action is None:
                    if self._repose_moves >= self._repose_max():
                        game.log("[换位] 本回合换位次数已达上限 %d，停止换位（防振荡）"
                                 % self._repose_moves)
                    break
            # 玩家纠正：被否掉的动作直接屏蔽（复用下面的「屏蔽 + 继续」机制）
            if _veto and self._corr_key(action) in _veto:
                self._rejected.add(self._action_key(action))
                continue
            kind = action[0]
            if kind == "char":
                _, hand_ci, pos = action
                if game.play_character(player, hand_ci, pos):
                    self._after_play(hand_ci)
                    self._maybe_slow()   # 慢速：出牌后暂停便于观察
                    continue
            elif kind == "event":
                _, hand_ci = action
                if play_event_ability(game, player, hand_ci, self):
                    self._maybe_slow()
                    continue
            elif kind == "act":
                _, ci, ab_idx = action
                if use_act_ability(game, player, ci, self, ab_idx):
                    self._note_perclimax_use(game, ci, ab_idx)
                    self._maybe_slow()
                    continue
            elif kind == "move":
                frm, to = action[1], action[2]
                if 0 <= frm <= 4 and 0 <= to <= 4 and player.stage[frm] is not None:
                    # 用户规格（2026-09-26）：**等效就不该重复换位** —— 这里只拦
                    # 「**立即回摆**」：上一次换的就是同一对位置（A↔B 之后马上 B↔A）。
                    # 实测这就是来回振荡的形态；链式换位（不同位置对）不受影响。
                    if getattr(self, "use_swap_pair_guard", True):
                        try:
                            _p = self._swap_pair_key(frm, to)
                            if _p == getattr(self, "_last_swap_pair", None):
                                self._rejected.add(self._action_key(action))
                                continue
                            self._last_swap_pair = _p
                        except Exception:
                            pass
                    # 用户规格（2026-09-26）：**等效局面不重复换位** —— 同一对位置本回合只
                    # 换一次。护栏集合 `_swap_pairs` 原先从未被写入（`_note_swap_pair` 没人
                    # 调用）⇒ 实测在 1↔2 之间来回 5 次、直到熔断配额用完。
                    # 用户规格（2026-09-26）「等效就不该重复换位」：本会话试过两版护栏
                    # （位置对去重 / 前排局面指纹去重），都会被**合法**换位误伤
                    # （`_verify_assist_align` / `_verify_finisher_front` /
                    # `_verify_front_align_climax_only` / `_verify_three_rules` 变红）
                    # ⇒ 先撤掉，待更精细的判据（例如只拦「A→B→A 的连续回摆」）。
                    # 相关 API（`_swap_pairs` / `_note_swap_pair` / `_front_lane_fp`）保留。
                    _nm_f = str(getattr(getattr(player.stage[frm], "card", None), "name", "") or "?")
                    if player.stage[to] is not None:
                        _nm_t = str(getattr(getattr(player.stage[to], "card", None), "name", "") or "?")
                        player.stage[frm], player.stage[to] = player.stage[to], player.stage[frm]
                        game.log(f"[换位] {player.name}：位置 {frm} 的 {_nm_f} 与位置 {to} 的 {_nm_t} 交换")
                    else:
                        player.stage[to] = player.stage[frm]
                        player.stage[frm] = None
                        game.log(f"[换位] {player.name}：把位置 {frm} 的 {_nm_f} 移到位置 {to}")
                    self._maybe_slow()
                    continue
            # action failed -> 屏蔽这一个动作、继续选下一个，**不要**结束整个主阶段。
            #
            # 为什么必须继续（`tools/probe_main_trace.py`，300 局实测）：引擎拒绝的理由
            # 很多是 AI 侧看不到的（自己的岸辺授予 CannotUseEvents 时事件不可用、起动
            # 能力费用/条件不满足、卡面 play 条件不满足…）。旧代码在这里 `break`，一次
            # 被拒的事件/起动就把**整回合剩下的出人机会**全部丢掉：753 次拒绝里有 123 个
            # 回合因此「前排一个人都没出」（占零输出回合的 85.5%），而手里正握着 0 费
            # 6000 力的岸辺。屏蔽 + 继续后，下一次选择自然落到别的分支（出人）。
            if not getattr(self, "cont_on_fail", True):
                break        # 对照开关（spec `+nofailcont`）：恢复旧行为
            self._rejected.add(self._action_key(action))

    def _after_play(self, ci: CardInstance):
        # 覆盖退场效果与新卡登场效果同时触发（可自排顺序）
        old = getattr(self.game, "last_covered", None)
        self.game.last_covered = None
        from .abilities import fire_cover_and_play
        fire_cover_and_play(self.game, self.player, old, ci, self)
        # other stage characters react to a card being played from hand
        # (e.g. The Future Demon markers Career Consultation Aki)
        # 批 NP-3：此处原有一次显式广播 `trigger_auto(..., "OnOtherPlayedNormally",
        # source=None)`，但上面的 fire_cover_and_play 已用**正确参数**
        # （source=new_ci, extra={"target": new_ci}）广播过该事件 ⇒ 那次既重复
        # 又因 source=None 使 PlayedCardNoMarker 等条件恒假（日志表现为同一条能力
        # 连打两条「未执行（条件不满足）」）。故删除。
        refresh_continuous(self.player)

    def _plays_as_backup(self, ci) -> bool:
        """这张手牌是不是「打出去当助太刀」的那种卡。

        除了卡面静态 backup，还要问引擎——有些卡的助太刀是场上光环授出的
        （abilities.effective_backup 会反扫）。包一层 try，出任何意外就一律
        当作「不是 backup」，不影响主流程。
        """
        try:
            from .abilities import backup_of
            return backup_of(self.game, self.player, ci) is not None
        except Exception:
            return getattr(getattr(ci, "card", None), "backup", None) is not None

    def _play_card_value(self, ci, view, pos: int = -1) -> float:
        """一张角色放在指定位置的场面价值（资源尺度，独立于旧评分）。

        必须按「放到该位置之后」的力量算——很多卡有位置相关的持续加成：
        例如陨炎苏尔基础 500、[cont] If InLocation MiddleCenterStage
        → GainPower 3000，放中央就是 3500。

        尺度校准（对齐旧启发式 _char_value）：那里是
            v = power/100 - cost*40 + 等级加成
        即 1 费 ≈ 400 力量、1 级 ≈ 60~180 分。本函数的「力量：1000 点 ≈ 1 分」
        与之同构，但价买不来力量这层必须自己扣。分歧分析实测：v2 会拿
        雷电（L3 C3 P12000）去覆盖场上已有的 7500 力 AK-12——因为
        「+4500 力量」在评分里比「多花 3 费」大，而旧逻辑那里 3 费 ≈ −1200 力。
        """
        c = ci.card
        v = 0.0
        # 用户规格（2026-09-26）：手里有「发动时要横置自己场上角色」的打手
        # （CSM/S96-095 那类）而场上没有竖直角色可横置时，优先补一个人站场
        # —— 哪怕它不是打手，否则那张打手的效果根本发不出来。
        if getattr(self, "use_rest_target_guard", True):
            try:
                if self._needs_own_rest_target(ci) and not self._my_standing_chars():
                    # 用户规格（2026-09-26）：**自己就是那个「需要横置对象」的打手**
                    # （CSM/S96-095 那类）而现在没有竖直后排 ⇒ 出了也发不出效果，
                    # 先降权、让别的角色（补位那个）先上场。
                    v -= REST_TARGET_MISSING_PENALTY
                elif self._needs_fill_rest_target():
                    v += REST_TARGET_FILL_BONUS
            except Exception:
                pass
        # 用户规格（2026-09-26）：0 级且前排已满足时，**登场回合发不出效果**的角色
        # 不要登场（费用不够 / 效果不值得）—— 应援型例外（站后排照样生效）。
        # 用户规格（2026-09-26）：手牌里的**换潮人**在「手里有潮但不对」时应主动登场去换潮。
        # 原来这条加分只加在 `_select_value`（选牌路径）⇒ 出场决策看不到它、换潮人从不登场。
        if getattr(self, "use_swap_deploy_bonus", True):
            try:
                if self._is_climax_swapper(ci) and self._climax_swap_needed(ci):
                    v += SWAP_DEPLOY_BONUS
            except Exception:
                pass
        if getattr(self, "use_lv0_useless_onplay_guard", True):
            try:
                if (int(getattr(self.player, "level_number", 0) or 0) == 0
                        and self._front_ready()
                        and not self._is_support(ci)
                        and self._onplay_unusable_now(ci)):
                    v -= LV0_USELESS_ONPLAY_PENALTY
            except Exception:
                pass
        # 用户规格（2026-09-26）**覆盖式踩线升级**：用手牌角色覆盖场上「被送去休息室时
        # 触发、且 cost 把卡放进时计区」的角色 ⇒ 触发它 + 时钟推过 7 ⇒ 升级。
        # 时机沿用 `_levelup_edge_ok`（0 级 / 2 级允许、1 级不做、3 级看斩杀窗口）。
        if getattr(self, "use_cover_levelup", True):
            try:
                if isinstance(pos, int) and pos >= 0:
                    _occ = self.player.stage.get(pos)
                    if (_occ is not None and self._leave_clock_actor(_occ)
                            and self._levelup_edge_ok(self.view)):
                        v += COVER_LEVELUP_BONUS
            except Exception:
                pass
        # 用户规格（2026-09-26）：手牌有 029、休息室没有 029、时计区顶是 029 时 ——
        # 先用 083 那类「登场回血」（时计顶 1 张进休息室）把 029 送进休息室，
        # 再登场 029 回收它；所以回血卡要**排在前面**，等回收的那张要排在后面。
        if getattr(self, "use_heal_before_recover", True):
            try:
                if self._heal_unlocks_recover():
                    if self._is_heal_card(ci):
                        v += HEAL_BEFORE_RECOVER_BONUS
                    elif self._recover_target_in_clock(ci):
                        v -= HEAL_BEFORE_RECOVER_PENALTY
            except Exception:
                pass
        v += self._power_at(ci, pos) / 1000.0         # 力量：1000 点 ≈ 1 分
        v += (getattr(c, "soul", 0) or 0) * 0.8     # 魂：直接伤害
        v += (getattr(c, "level", 0) or 0) * 0.4    # 等级：能站住，但不主导
        # 费用是真金白银（也是手牌换来的），必须按同样的尺度扣。
        # 用实际支付额（effective_hand_cost）而不是卡面 cost，减费效果算在内。
        #
        # 但「值不值」随阶段变（用户判定：「前期不值、终盘值」）：
        # 前期费用稀缺、要留给展开与反击；终盘（等级 2-3）力量差就是生死差，
        # 多花几费换 +3000 力完全值得。所以费用惩罚随等级递减：
        # 等级 0 全额 0.6/费，等级 3 降到 0.36/费。
        try:
            cost = self.game.effective_hand_cost(self.player, ci)
        except Exception:
            cost = getattr(c, "cost", 0) or 0
        _cscale = max(0.4, 1.0 - 0.2 * (view.my_level or 0))
        v -= (cost or 0) * 0.6 * _cscale
        if self._has_combo_ability(ci):
            v += 1.0
        if self._is_kill_combo(ci):
            v += 1.5
        if self._is_heal_card(ci) and (view.my_clock_count >= 3
                                                or self._heal_priority()):
            v += 1.2
        for ab in c.abilities:
            if ab.kind == "auto" and (_trig_has(ab.trigger, "OnReverseOpponent")
                                     or _trig_has(ab.trigger, "OnAttack")):
                v += 0.6
        return v

    # 注意：`_is_back_support` **只在文件后段定义一次**（约 L10483）——这里原先还有一份
    # 旧实现（把 cont 应援 `Assist/GiveAll` 也算作后排型），被后定义覆盖成**死代码**，
    # 已于 2026-09-26 删除。两份的语义是**相反**的：
    #   * 旧版：应援型 + 检索型都算后排型；
    #   * 现行版：只认**起动能力**（`kind == "act"`）—— 应援是 cont 持续效果，
    #     站前排并不损失任何东西（实测 ST AR-15 每次上前排都被白扣 2.5 分）。
    # 删除死代码不改变任何行为（Python 只有后定义生效）。护栏：
    # `tools/_verify_ai_gate_consistency.py` 的「重复定义」检测。
    #
    # 顺带记一笔口径史：两版的 docstring 说法相反（旧版引用户「应援一般放置后排」，
    # 新版依据机制「应援只影响同列前列，站前排不亏」）。现行版按机制走 —— 与
    # `_is_back_support` 的调用方（前排意愿、后排放置）取的正是「站前排会不会亏」。


    def _char_has_pull_back(self, ci) -> bool:
        """这张（在场的）卡是否具备「把其他我方角色送回后排 / 回手牌」的效果。

        用户 2026-09-19 规格的两类（任一即可）：

          A) **击倒横置拉后**（UMP9 型）：能力体含 `Rest` + 移到舞台空位
             （`MoveToOpenPosition` / `MoveSelfToAnyEmpty` / 移到 `stage`）；
          B) **让其他我方角色回到手牌**：`MoveCard` / `MoveCards` / `Bounce` 且区域是 `Hand`
             （这类不需要 Rest）。

        「持续一回合、过期了不算」：卡面能力永久有效；而**本回合临时获得**的能力挂在
        卡实例的 `extra_abilities` 上，由引擎在回合结束统一清理
        （`ws/battle.py` 的回合结束清理 + `_until_opp_ttl` 变体）⇒ 直接读实例字段
        就只会看到尚未过期的那些，无需自己判过期。
        """
        try:
            _card = getattr(ci, "card", ci)
            abs_ = (list(getattr(_card, "abilities", None) or [])
                    + list(getattr(ci, "extra_abilities", None) or []))
        except Exception:
            return False
        for ab in abs_:
            found = {"rest": False, "back": False, "hand": False, "pick_other": False}

            def walk(steps):
                for st in steps or []:
                    op = str(getattr(st, "op", "") or "")
                    args = " ".join(str(x) for x in (getattr(st, "args", None) or []))
                    if op == "Rest":
                        found["rest"] = True
                    elif op in ("TargetOther", "ChooseCharacterFromTargets", "TargetCharacters",
                                "TargetMyCharacters", "ChooseOwnCharacter", "ChooseCharacter"):
                        found["pick_other"] = True
                    elif op in ("MoveToOpenPosition", "MoveSelfToAnyEmpty",
                                "MoveToOpenPositionWithOpponent"):
                        found["back"] = True
                    elif op in ("MoveCard", "MoveCards", "Bounce"):
                        if "Hand" in args:
                            found["hand"] = True
                        elif "stage" in args.lower() or "OpenPosition" in args:
                            found["back"] = True
                    ch = getattr(st, "children", None)
                    if ch:
                        walk(ch)

            # 能力体可能在 ody（卡面 Ability），也可能在 children
            # （extra_abilities 里挂的是 Step("GainAbility", [...], body)）
            walk(getattr(ab, "body", None) or getattr(ab, "children", None))
            # B) 送回手牌：必须是「选中**其他我方角色**再回手」——只认 MoveCard Hand 会把
            #    检索「把卡加入手牌」也算进来（实测 IDW 的检索就被误判成拉回角色）。
            if found["hand"] and found["pick_other"]:
                return True
            # A) 击倒横置拉后：横置自己 + 把角色移到舞台空位
            if found["rest"] and found["back"]:
                return True
        return False

    def _has_pull_back_ally(self) -> bool:
        """场上是否有能把**其他我方角色**送回后排 / 回手牌的角色（用户 2026-09-19）。

        有它时，后排支援/检索卡可以放心上前排攻击 —— 打完被拉回后排或回手，不亏；
        因此「后排角色上前排」的许可判断（`_back_to_front_allowed`）要给它开例外。
        """
        try:
            for ci in self.view.my_chars:
                if self._char_has_pull_back(ci):
                    return True
        except Exception:
            pass
        return False

    # 位置名 -> 舞台位置（引擎用 C0/C1/C2 + B0/B1）
    _LOC_POS = {
        "MiddleCenterStage": (1,),
        "LeftCenterStage": (0,),
        "RightCenterStage": (2,),
        "CenterStage": (0, 1, 2),
        "FrontStage": (0, 1, 2),
        "BackStage": (3, 4),
    }

    def _power_at(self, ci, pos: int) -> int:
        """这张卡放到 pos 位置后的有效力量——手牌里读不到的都算进来。

        三个来源：
          1. 位置相关的持续加成：陨炎苏尔放前列中央 GainPower 3000
          2. 登场时的自我强化：OnPlay → GainPower（登场后才有力量，很常见）
          3. 场上其他角色给的 GiveAll 持续光环（多种卡配合）

        为什么用 card.power 而不是 ci.power：手牌里的卡实例可能带着引擎遗留的
        cont_power（实测一张手牌 UMP9 挂着 102000 的残留持续光环，一夜之间把
        出牌评分全带偏）——手牌卡还没上场，它的运行时加成字段一律不可信。

        注：本函数只算「自己给自己的加成」，不算「到了那个位置会有多强」——
        引擎里换位后 cont 光环会重新计算（refresh_continuous）。做换位决策时
        应该直接读定位后那张卡的 power，而不是拿手牌算。
        """
        base = int(getattr(ci.card, "power", 0) or 0)
        for ab in getattr(ci.card, "abilities", None) or []:
            kind = getattr(ab, "kind", "")
            trig = getattr(ab, "trigger", "")
            if kind == "cont":
                base += self._gain_of(ab, pos)                    # 位置加成
            elif kind == "auto" and trig == "OnPlay":
                base += self._gain_of(ab, pos, ignore_loc=True)   # 登场自我强化
        # 这里只认 GiveAll：GiveSelf 是「这张卡给自己加力量」，对别人一点用都
        # 没有。早先版本把它也算进来（_aura_hits 只看 HasTrait），结果手里每张
        # 卡都把场上每张 GiveSelf 卡的力量吃了一遍——UMP9 被算成 11 万力量，
        # 整套出牌评分因此失真（why_v2 实测：旧逻辑选中的卡平均只排第 5.8）。
        # 另外力量是「互斥取大」而不是「累加」，所以这里同样只取最大值。
        aura = 0
        for other in self.view.my_chars:
            if other is ci:
                continue
            for ab in getattr(other.card, "abilities", None) or []:
                if getattr(ab, "kind", "") != "cont":
                    continue
                if getattr(ab, "trigger", "") != "GiveAll":
                    continue
                if not self._aura_hits(ab, ci):
                    continue
                g = self._gain_of(ab, -1)
                if g > aura:
                    aura = g
        base += aura
        return base

    def _gain_of(self, ab, pos: int, ignore_loc: bool = False) -> int:
        """能力体里力量加值的合计；pos<0 表示不限位置。

        `use_power_est_full` 打开时走 `_gain_of_full`（递归整个能力体，
        并认「按条件加值」的两种跨池写法）；关闭时保持原逻辑。
        """
        if getattr(self, "use_power_est_full", True):
            return self._gain_of_full(ab, pos, ignore_loc)
        total = 0
        for st in getattr(ab, "body", None) or []:
            op = getattr(st, "op", "")
            if op == "GainPower":
                try:
                    total += int(str((st.args or ["0"])[0]))
                except Exception:
                    pass
                continue
            if op == "If":
                args = [str(a) for a in (st.args or [])]
                if "InLocation" in args and not ignore_loc and pos >= 0:
                    idx = args.index("InLocation")
                    spots = set()
                    for nm in args[idx + 1:]:
                        spots.update(self._LOC_POS.get(nm.strip(), ()))
                    if pos not in spots:
                        continue
                for ch in getattr(st, "children", None) or []:
                    if getattr(ch, "op", "") == "GainPower":
                        try:
                            total += int(str((ch.args or ["0"])[0]))
                        except Exception:
                            pass
        return total

    def _gain_of_full(self, ab, pos: int, ignore_loc: bool = False) -> int:
        """`_gain_of` 的完整版：递归整个能力体，认三种加值写法。

        为什么需要（tools/probe_gainof_gap.py 三池实测，原先 100% 记 0）：
          * `GainPower X`（配 `SetXValue TargetCount` + `MultiplyXValue N`）
            —— EN/CN 卡表的展开式「其他每张符合条件的卡 +N」：CN 2480 张、JP 419、EN 10；
          * 嵌套更深的 `GainPower`（原来只看顶层与 `If` 的直接子节点）—— JP 1376、CN 366；
          * `PerOtherCharCond [<cond>, <数>]` —— JP 压缩式，474 张。
        这些一律记 0，于是这类卡在出牌/站场评分时被系统性低估。

        后两种「按条件加值」按**下限 1 份**计：X 只乘一次（不按实际张数放大，
        宁可低估，不要高估——张数要 view 才能算，本函数是纯静态估算）。
        `If` 的 `InLocation` 位置限定照旧生效（不匹配就不进这棵子树）。
        """
        body = getattr(ab, "body", None) or []

        def _iter(steps):
            for st in steps or []:
                yield st
                for c in _iter(getattr(st, "children", None)):
                    yield c

        # X 的乘数：`SetXValue <来源>` 之后通常跟 `MultiplyXValue <数>` + `GainPower X`
        x_mult = 0
        for st in _iter(body):
            if str(getattr(st, "op", "")) == "MultiplyXValue":
                try:
                    x_mult = int(str((getattr(st, "args", None) or ["0"])[-1]))
                except Exception:
                    pass

        total = 0
        x_used = False

        def walk(steps):
            nonlocal total, x_used
            for st in steps or []:
                op = str(getattr(st, "op", ""))
                args = [str(a) for a in (getattr(st, "args", None) or [])]
                if op == "If" and "InLocation" in args and not ignore_loc and pos >= 0:
                    idx = args.index("InLocation")
                    spots = set()
                    for nm in args[idx + 1:]:
                        spots.update(self._LOC_POS.get(nm.strip(), ()))
                    if pos not in spots:
                        continue
                if op == "PerOtherCharCond" and len(args) >= 2:
                    # `[<cond>, <数>]`；`PerOtherCharCond` 也可能是「按其他卡数量加攻」
                    # 的三参写法（等级+攻，DDD/S118-029），末参仍是加值。
                    try:
                        total += int(args[-1])
                    except Exception:
                        pass
                elif op == "GainPower" and args:
                    a0 = args[0].strip()
                    if a0.lstrip("+-").isdigit():
                        total += int(a0)
                    elif a0[:1].upper() == "X" and x_mult and not x_used:
                        x_used = True          # X 只按 1 份计一次
                        total += x_mult
                walk(getattr(st, "children", None))

        walk(body)
        return total

    def _aura_hits(self, ab, ci) -> bool:
        """这个持续光环是否作用于 ci（只看「你的人形 / 你的角色」这类条件）。"""
        # 拼条件串时**跳过纯数值参数**：`PerOtherCharCond ['HasTrait X|Y', '500']`
        # （jp_cluster.py:328 / jp_effect.py:3706 等）的第二个参数是加值，原先拼进去
        # 会把 `500` 粘到特征名尾部（`Y 500`）⇒ 取候选特征失败 ⇒ 这个光环被判成
        # **不作用**（JP 池实测 474 张里有 180 张），该卡力量被低估。
        _parts = []
        for _st in (getattr(ab, "body", None) or []):
            for _a in (getattr(_st, "args", None) or []):
                _s = str(_a)
                if _s.lstrip("+-").replace(".", "", 1).isdigit():
                    continue
                _parts.append(_s)
        args = " ".join(_parts)
        if "HasTrait" in args:
            # 取候选特征走 `_cond_values`：允许含空格的特征名（英文池 `Devil Hunter`），
            # 并按 `|` 拆并列（日文池 `デビルハンター|悪魔`）。原先按空白切分只取到
            # 第一个词 ⇒ 英文池里「你的人形 +500」这类光环被判成**不作用**，
            # 该卡力量被低估、站场决策偏差。
            _av = [v for v in _cond_values(args, "HasTrait") if v != "Any"]
            traits = [str(t) for t in (getattr(ci.card, "traits", None) or [])]
            if _av and not any(v in traits for v in _av):
                return False
        return True

    def _is_profitable_brainstorm(self, ci) -> bool:
        """这个集中命中后是否**净赚手牌**（用户定义）。

        用户澄清：「非赚牌集中指的是集中中了，拿了牌然后要弃牌的类型」⇒ 判据是
        **净手牌**，不是"有没有拿牌"：

            赚牌   = 有把牌加入手牌 **且**同一能力体内没有要求弃牌 ⇒ 净 +1
            非赚牌 = 拿了牌但还要弃牌 ⇒ 净 +0

        示例（`CSM/S96-028` 资源型集中）：`Brainstorm` + `SearchLocationForTargets`
        + `MoveCard ['Hand']`，全程没有弃牌 ⇒ 赚牌。
        反例：同样的检索入手之后跟一个 `Discard ['1','Any']`（或 `PayCost` 里带
        `'Discard'` 的弃牌费用）⇒ 拿了又弃 ⇒ 非赚牌。

        弃牌的两种形态都认：独立 `Discard` 操作，以及 `PayCost [..., 'Discard', ...]`。
        """
        base = getattr(ci, "card", ci)
        try:
            from .effects import _normalize_op
        except Exception:
            def _normalize_op(x):
                return x
        for ab in (getattr(base, "abilities", None) or []):
            stack = list(getattr(ab, "body", None) or [])
            _has_bs = False
            _take = False
            _disc = False
            while stack:
                st = stack.pop()
                # 与引擎一致地归一化 op：AI 直接读 `st.op` 会失配（同名方法 `_ab_combo_climax_names`
                # 踩过同一个坑），而 `tools/probe_brainstorm_net.py` 是按归一化名统计的，
                # 两边必须同一口径，否则探针与实现会给出不同的张数。
                _op = _normalize_op(str(getattr(st, "op", "") or ""))
                _args = [str(a) for a in (getattr(st, "args", None) or [])]
                if _op == "Brainstorm":
                    _has_bs = True
                if _op in ("MoveCard", "MoveCards", "MoveCardToHand", "MoveCardHand") \
                        and _args and _args[0].strip().lower() in ("hand", "手牌", "手札"):
                    _take = True
                elif _op in ("SearchLocationForTargets", "Salvage") \
                        and any("hand" in a.lower() for a in _args):
                    _take = True
                elif _op == "Discard":
                    _disc = True
                elif _op == "PayCost" and any(a == "Discard" for a in _args):
                    _disc = True
                stack.extend(getattr(st, "children", None) or [])
            if not _has_bs:
                continue
            if _take and not _disc:
                return True
        return False

    def _same_card_name_in_back(self, ci) -> int:
        """后排（3/4）已有的**同名**实例数（不含自己）。

        用户规格「后排尽量不放**同名**应援与非赚牌集中」的共用判据。
        用户澄清：「按卡名来」⇒ 比**卡名**而不是卡号 —— 实测 jp 全池 79.1% 的卡名有多个
        印刷版本（`SPa`/`SPb`/`SSR`/`OLR`…），同一张卡混印时卡号不同、卡名相同，
        按卡号会比不出「同名」。（两套测试卡组里同名异号 0 组，故对现有卡组无差别。）
        名字为空（解析异常）时退回卡号比较。
        """
        try:
            _card = getattr(ci, "card", ci)
            _nm = str(getattr(_card, "name", "") or "").strip()
            _cid = str(getattr(_card, "card_id", "") or "")
            if not _nm and not _cid:
                return 0
            _n = 0
            for _k, _x in (getattr(self.player, "stage", None) or {}).items():
                if _x is None or _x is ci or _k not in (3, 4):
                    continue
                _xc = getattr(_x, "card", None)
                if _nm:
                    if str(getattr(_xc, "name", "") or "").strip() == _nm:
                        _n += 1
                elif str(getattr(_xc, "card_id", "") or "") == _cid:
                    _n += 1
            return _n
        except Exception:
            return 0

    # 旧名保留：探针/验证脚本里有历史调用（语义已换成按卡名）
    _same_card_id_in_back = _same_card_name_in_back

    def _back_dup_ok(self, frm, to) -> bool:
        """把 `frm` 的卡移到 `to` 之后，**后排**会不会出现同名卡。

        为什么需要（用户 2026-09-26 实测）：后排只放一张的规则只管「放置」，
        而**换位**同样能把同名卡送进后排 —— 典型链路是「横置型集中」在前排用完横置，
        主阶段末 `_repose_move()` 把它移回后排空位，而另一格已有同名。
        `to` 不在后排 ⇒ 恒 True（换到前排永远安全）；`frm` 空 ⇒ True。
        """
        if not getattr(self, "use_back_dup_guard", True):
            return True
        try:
            frm, to = int(frm), int(to)
        except Exception:
            return True
        if to not in BACK_STAGE:
            return True
        try:
            p = self.player
            ci = p.stage.get(frm)
            if ci is None:
                return True
            nm = str(getattr(getattr(ci, "card", ci), "name", "") or "")
            if not nm:
                return True
            for _pos in BACK_STAGE:
                if int(_pos) == to:
                    continue
                oc = p.stage.get(_pos)
                if oc is None or oc is ci:
                    continue
                if str(getattr(getattr(oc, "card", oc), "name", "") or "") == nm:
                    return False
        except Exception:
            return True
        return True

    def _repose_max(self) -> int:
        """一次主阶段内换位动作的上限（防振荡熔断）。

        实测过一次真振荡：单个**横置**角色 + 手牌打不出来时，规则 2.6（后排→前排）与
        主阶段末的 `_repose_move`（横置前排→后排）互相踢，来回换位 40 次直到步数上限。
        规则本身已修（2.6 只看竖立角色），这里再加一道熔断，避免将来别的规则再对踢时
        又是"烧满 40 步"却看不出问题。
        """
        try:
            return int(self._param("repose_max_moves", SC_MAIN) or 6)
        except Exception:
            return 6

    def _center_effect_move(self):
        """把「拥有正在生效的前列中央型效果」（大活躍 等）的角色挪到**前列中央**。

        用户规格（2026-09-26）：摆错位置时**主动换位到中央**；且**不影响击倒收益**
        （与既有站位规格一致）—— 用 `_lane_payoff` 逐列比较移前/移后，收益下降就不动。
        中央位空着就直接移过去，有人就与之交换。返回 `(frm, to)`（与 `_repose_move` 同格式）。
        """
        try:
            if not getattr(self, "use_center_effect_prio", True):
                return None
            p = self.player
            _mid = 1 if 1 in CENTER_STAGE else CENTER_STAGE[len(CENTER_STAGE) // 2]
            base = {pos: p.stage.get(pos) for pos in CENTER_STAGE}
            _need = [pos for pos in CENTER_STAGE
                     if base[pos] is not None and pos != _mid
                     and self._card_wants_center(base[pos])]
            if not _need:
                return None
            _cur = sum(self._lane_payoff(base[t], t) for t in CENTER_STAGE)
            for frm in _need:
                sim = dict(base)
                sim[frm], sim[_mid] = base[_mid], base[frm]
                if sum(self._lane_payoff(sim[t], t) for t in CENTER_STAGE) >= _cur - 1e-9:
                    return (frm, _mid)
            return None
        except Exception:
            return None

    def _repose_move(self):
        _ce = self._center_effect_move()      # 大活躍等：摆错位置时先挪到前列中央
        if _ce is not None:
            return _ce
        # 用户规格（2026-09-26）：对位有**打不过**的对手 ⇒ 优先挪到「对位是空地」的位置
        # （直击 `soul + 1` 比硬碰 `soul − 对方等级` 划算）。开关 `use_empty_lane_retreat`。
        if getattr(self, "use_empty_lane_retreat", True):
            try:
                _el = self._empty_lane_retreat()
                if _el is not None:
                    return _el
            except Exception:
                pass
        """主阶段末换位（用户规格）：把**前排横置**的角色移回后排。

        返回 `(frm, to)` 或 None。后排空格按 `_back_card_value` 挑**最不值钱**的
        那个（挑位逻辑与后排放置评分同一把尺，避免"把应援塞到空列"这类浪费）。
        """
        p = self.player
        _front = self._LOC_POS.get("FrontStage", (0, 1, 2))
        _back = self._LOC_POS.get("BackStage", (3, 4))
        try:
            _rest = [i for i in _front
                     if p.stage.get(i) is not None
                     and str(getattr(p.stage[i], "state", "")) == "rest"]
        except Exception:
            return None
        if not _rest:
            return None
        _open = [i for i in _back if p.stage.get(i) is None]
        if not _open:
            return None
        frm = _rest[0]
        _ci = p.stage.get(frm)
        # 会让后排出现同名的空位不可用（用户规格「后排尽量不放同名」）：后排只有 3/4 两格，
        # 另一格已有同名时移过去就是制造两张同名 —— 这是「后排两张同名」实测的形成路径。
        _open = [i for i in _open if self._back_dup_ok(frm, i)]
        if not _open:
            return None

        def _lane(pos):
            try:
                return self._back_card_value(_ci, pos)
            except Exception:
                return 0.0
        return (frm, min(_open, key=_lane))

    def _empty_lane_retreat(self):
        """对位打不过的角色 → 挪到「**对位是空地**」的位置（用户规格 2026-09-26）。

        对位有更强的对手时，正面硬碰只按 `soul − 对方等级` 结算；而对位空地是**直击**
        （`soul + 1`，且不进战斗、吃不到反击）⇒ 优先把打不过的人挪过去。
        只挪到**空位**，不做交换：交换会把另一张卡的对位一起弄坏。
        返回 `(frm, to)` 或 None。
        """
        try:
            p = self.player
            game = getattr(self, "game", None)
            if game is None:
                return None
            _front = self._LOC_POS.get("FrontStage", (0, 1, 2))
            for frm in _front:
                a = p.stage.get(frm)
                if a is None or str(getattr(a, "state", "")) != "stand":
                    continue
                fa = game.front_facing(p, frm)
                if fa is None:
                    continue                      # 本列对位已经空着 ⇒ 无需挪
                if int(getattr(a, "power", 0) or 0) >= int(getattr(fa, "power", 0) or 0):
                    continue                      # 打得过 ⇒ 不动
                for to in _front:
                    if to == frm or p.stage.get(to) is not None:
                        continue                  # 只挪到空位
                    if game.front_facing(p, to) is not None:
                        continue                  # 目标列对位有人 ⇒ 不是「对位是空地」
                    return (frm, to)
            return None
        except Exception:
            return None

    def _front_attack_align_move(self):
        """主阶段末：把后排**竖立**的斩杀联动人挪到前排攻击位（用户规格）。

        「优先于其他角色」收窄后的语义 = **最终用于前排攻击的角色**优先是它：
        中间允许功能效果角色上来做调度（照常出牌），但主阶段结束时前排攻击位要归斩杀人。

        让位顺序（`to` 有人时 `("move", frm, to)` 走**交换**语义，两张都留在场上）：
          ① 第 2 张及以后的攻击触发破坏角色（用户规格：破坏角色**只允许一路**）
          ② 普通角色（其中**横置**的优先 —— 它本来这回合也打不了）
          ③ 第一张破坏角色（例外的那一路，尽量不夺）
        斩杀人之间不互相换；前排有空位时直接过去，不用挤人。
        """
        if not getattr(self, "use_finisher_front", True):
            return None
        try:
            p = self.player
            front = [i for i in CENTER_STAGE if p.stage.get(i) is not None]
            empty_front = [i for i in CENTER_STAGE if p.stage.get(i) is None]
            # 用户规格（2026-09-26）：**没有对应潮的斩杀人保留在后方**（不拿上去打）——
            #   否则无潮的 9000 白板会把前排的 10000 挤到后排。
            _cx_only = bool(getattr(self, "use_front_align_climax_only", True))
            _pool = [i for i in BACK_STAGE
                     if p.stage.get(i) is not None
                     and str(getattr(p.stage[i], "state", "")) == "stand"
                     and self._is_kill_combo(p.stage[i])]
            if not _cx_only:
                fin = list(_pool)
                _enc = []
            else:
                fin = [i for i in _pool if self._kill_person_climax_ready(p.stage[i])]
                # 第二条通道（用户 2026-09-26）：潮没到位、但带「丢手牌为代价的再演」
                #   ⇒ 力量更大时可以换上前排打（被打倒还能再演回来）。
                _enc = [i for i in _pool if i not in fin
                        and getattr(self, "use_encore_discard_front", True)
                        and self._kill_person_encore_discard(p.stage[i])]
            if not fin and not _enc:
                return None
            frm = fin[0] if fin else _enc[0]
            if empty_front:
                # 前排有空位 ⇒ 直接去空位（`fin` 与第二条通道都适用：空位没有损失，
                #   也不必挤掉别人；第二条通道的力量比较只在「替换」时才需要）。
                return (int(frm), int(empty_front[0]))
            if not front:
                return None
            # 「只允许一路」要排除**斩杀人自己**那一列：`CSM/S96-029` 这类复合型（破坏即斩杀）
            # 本身就是斩杀人，它占的那一路不算在破坏角色的限额里（实测见
            # `tools/_verify_finisher_front.py` G4c）。
            _n_brk = sum(1 for i in CENTER_STAGE
                         if p.stage.get(i) is not None
                         and self._is_destroy_attacker(p.stage[i])
                         and not self._is_kill_combo(p.stage[i]))

            def _rank(i):
                c = p.stage[i]
                try:
                    brk = self._is_destroy_attacker(c)
                except Exception:
                    brk = False
                if self._is_kill_combo(c):
                    return (9, 9, 0.0)          # 不动别的斩杀人
                if brk:
                    tier = 0 if _n_brk >= 2 else 2
                else:
                    tier = 1
                rested = 0 if str(getattr(c, "state", "")) == "rest" else 1
                # 用户规格（2026-09-26，实测日志）：让位要**牺牲最小** —— 前排价值**低**的先让位。
                #   原先写成 `-value`（价值高的先让位），于是 10000 的 `074` 被换下去、
                #   6000 的 `岸辺` 留在前排。`_play_card_value` 是正面价值（力量/1000 + 魂 +
                #   等级 − 费用 + 联动/斩杀加成），所以要**取正**。
                try:
                    _val = float(self._play_card_value(c, self.view, i))
                except Exception:
                    _val = 0.0
                if not getattr(self, "use_align_least_loss", True):
                    _val = -_val
                return (tier, rested, _val)

            to = sorted(front, key=_rank)[0]
            if _rank(to)[0] >= 9:
                return None
            if not fin:
                # 只走第二条通道的候选：**必须力量更大**才换（用户规格「攻击力更大的情况下」）。
                try:
                    if self._score_power(p.stage[frm], True) \
                            <= self._score_power(p.stage[to], True):
                        return None
                except Exception:
                    return None
                frm = _enc[0]
            return (int(frm), int(to))
        except Exception:
            return None

    def _back_card_value(self, ci, pos: int = -1) -> float:
        """一张角色放在后排的支援价值（资源尺度）。

        应援（cont + Assist）的收益是真金白银算得出来的：引擎里它作用于
        「同列前列」的角色（BACKSTAGE_FRONT[pos]）。所以：
          * 同列前排有人 → 按那个人的等级算出实际加值（如 ST AR-15：
            500 × 目标等级），换算成力量分（/1000）；
          * 同列前排没人 → 这个应援当回合一点用都没有，只给很低的底分。
        这样「把应援卡垫到一个空列后面」就不会再被高估。
        """
        c = ci.card
        v = 0.6
        # 用户规格「后排尽量不放**同名**应援与**同名**的非赚牌集中」
        # （用户澄清：「非赚牌集中指的也是同名」）⇒ 两条规则都以**同名重复**为核心：
        #   * 同名应援：后排已有同卡号应援 ⇒ 不再放第二张（不论收益高低）；
        #   * 同名的非赚牌集中：后排已有同卡号的**非赚牌**集中 ⇒ 不再放第二张
        #     （赚牌的集中即使同名也允许 —— 用户只点名了"非赚牌"）。
        # 一张**单独**的非赚牌集中本来没问题，所以不无条件降权（上一版那样做过度收紧了）。
        # 「后排尽量不放同名应援与非赚牌集中」这一族打分同样受 `use_reposition` 管辖：
        # 关掉开关时 `_dup_back` 直接当 0 ⇒ 两条同名惩罚都不生效，消融才干净
        # （`_is_brainstorm` 的 `+1.5` 属于集中期望值那条线，不受此开关影响）。
        _dup_back = (self._same_card_name_in_back(ci)
                     if getattr(self, "use_reposition", True) else 0)
        if self._is_brainstorm(ci):
            v += 1.5
            if _dup_back and not self._is_profitable_brainstorm(ci):
                v -= 3.0
        try:
            _is_assist = any(getattr(ab, "kind", "") == "cont"
                             and getattr(ab, "trigger", "") in ("Assist", "GiveAll")
                             for ab in (getattr(c, "abilities", None) or []))
            if _is_assist and _dup_back:
                v -= 1.2 * _dup_back
        except Exception:
            pass
        # 位置相关的应援价值（用户规格「后排应援自动对齐前排加攻收益最大的位置」）：
        # 按**两列合计**算（`_ASSIST_FRONTS`），3 与 4 自然分开。
        # `+noassistalign` ⇒ `_ALIGN=False` ⇒ 下面完全是旧算法，逐位一致。
        _ALIGN = bool(getattr(self, "use_assist_align", True))
        if _ALIGN and pos >= 0:
            try:
                v += self._assist_lane_gain(ci, pos)
            except Exception:
                pass
        for ab in c.abilities:
            if ab.kind == "cont" and ab.trigger in ("Assist", "GiveAll"):
                if _ALIGN and ab.trigger == "Assist":
                    continue      # 已由 `_assist_lane_gain` 计入（含目标等级那一项）
                target = self._assist_target(pos) if pos >= 0 else None
                gain = self._gain_of(ab, -1) or 500
                if target is None or (pos >= 0 and not self._assist_hits(ab, target)):
                    v += 0.3          # 空列：这回合白站
                else:
                    lvl = max(1, int(getattr(target.card, "level", 0) or 0))
                    v += min(3.0, gain * lvl / 1000.0)
                    # `+assistlane[权重]`：应援的**真实**价值取决于它落在哪一列。
                    # 旧写法只看「目标等级」⇒ 两列前排等级相同时垫 3 与垫 4 **完全同分**；
                    # 而引擎里应援加的是**同列前列角色**的力量 ⇒ 这一列本来打不过时能**翻盘**
                    # （`state_value` 的逐列对位项会记 +1），本来稳赢时只是锦上添花。
                    # 实测（`tools/probe_dv_terms.py`，THP 真卡组 140 局）：44 个真有 ΔV 差异的
                    # 同分位置对里 **「后排 3 vs 4」占 14 个**，差异全在对位列项。
                    # 默认 0 ⇒ 行为与历史逐位一致。
                    _alw = float(getattr(self, "assist_lane_w", 0.0) or 0.0)
                    if _alw:
                        try:
                            _vp = self.view
                            _fpos = self._BACK_TO_FRONT.get(pos, -1)
                            _foe = _vp.facing(_fpos)
                            _now = int(_vp.power_of(target))
                            _eff = int(gain) * lvl
                            if _foe is None:
                                # 对面这一列空着 ⇒ 加成直接变成伤害/防守余量
                                v += _alw * _eff / 1000.0 * 0.5
                            else:
                                _fp = int(_vp.power_of(_foe))
                                _win_now = _now > _fp
                                _win_after = (_now + _eff) > _fp
                                if _win_after and not _win_now:
                                    v += _alw * 1.2      # 这一列被翻盘 ⇒ 真价值
                                elif _win_after and _win_now:
                                    v += _alw * 0.3      # 更稳（防对手反击翻盘）
                        except Exception:
                            pass
        if (getattr(c, "level", 0) or 0) > 1:
            v -= 0.8
        return v

    # 后排位置 -> 同列前排位置（旧口径的单列表，只给 `_assist_target` 兼容用）
    _BACK_TO_FRONT = {3: 0, 4: 2}
    # 引擎真值（`ws/abilities.py` Assist 分支）：应援作用于这个元组里的**所有**
    # 非空前列格，每格都吃满加值 ⇒ 后排 3 覆盖前列 0/1，后排 4 覆盖前列 1/2。
    _ASSIST_FRONTS = {3: (0, 1), 4: (1, 2)}

    def _assist_lane_gain(self, ci, pos: int) -> float:
        """这张卡放在 `pos`（后排 3/4）时，应援加攻带来的**两列合计**收益（资源尺度）。

        用户规格「后排应援自动对齐前排加攻收益最大的位置」的唯一口径，打分与换位共用：

          * 逐列算（`_ASSIST_FRONTS[pos]` 覆盖的每一列各自比较它对面的角色）：
            基础项 = `加值 × 该列角色等级`，换算成力量分（/1000，单项封顶 3.0）；
          * 翻盘项（真价值）：这一列加了之后**从打不过变成打得过** ⇒ +1.2；
            本来就已经打得过 ⇒ 只是更稳 ⇒ +0.3；对面那一列空着 ⇒ 加值直接变成
            伤害/防守余量 ⇒ +0.5 × 加值 / 1000。

        非应援卡恒为 0（不参与对齐）；`GiveAll` 是全场 buff、与位置无关，这里不算
        （它在 `_back_card_value` 里沿用旧算法）。
        """
        fronts = self._ASSIST_FRONTS.get(pos)
        if not fronts:
            return 0.0
        try:
            abs_ = [ab for ab in (getattr(getattr(ci, "card", ci), "abilities", None) or [])
                    if getattr(ab, "kind", "") == "cont"
                    and getattr(ab, "trigger", "") == "Assist"]
        except Exception:
            abs_ = []
        if not abs_:
            return 0.0
        try:
            _vp = self.view
        except Exception:
            _vp = None
        total = 0.0
        for fpos in fronts:
            t = self.player.stage.get(fpos)
            if t is None:
                continue                      # 这一列没人 ⇒ 应援对它没有收益
            for ab in abs_:
                try:
                    if not self._assist_hits(ab, t):
                        continue
                    gain = self._gain_of(ab, -1) or 500
                    lvl = max(1, int(getattr(getattr(t, "card", t), "level", 0) or 0))
                    eff = int(gain) * lvl
                    total += min(3.0, eff / 1000.0)
                    if _vp is None:
                        continue
                    foe = _vp.facing(fpos)
                    if foe is None:
                        total += eff / 1000.0 * 0.5
                    else:
                        now = int(_vp.power_of(t))
                        fp = int(_vp.power_of(foe))
                        if now + eff > fp:
                            total += 1.2 if now <= fp else 0.3
                except Exception:
                    continue
        return total

    def _assist_align_move(self):
        """后排应援对齐（用户规格）：把应援移到「前排加攻收益最大」的那个后排格。

        两个后排格覆盖的前列不同（`_ASSIST_FRONTS`）⇒ 收益不同。这里对后排两张卡做一次
        两格指派枚举（收益口径 `_assist_lane_gain`，非应援卡恒 0 ⇒ 只有应援会推动换位），
        **只有总和严格变好 ≥ 0.5 才动手** ⇒ 换过去之后总和反而变小，不可能来回摆。
        `to` 有人时 `("move", frm, to)` 走的是**交换**语义（`do_main_phase` 已支持），
        两张卡都留在后排，不改变任何规则状态（应援即使横置也照常生效）。
        """
        try:
            p = self.player
            a, b = p.stage.get(3), p.stage.get(4)
            if a is None and b is None:
                return None

            def _g(x, pos):
                if x is None:
                    return 0.0
                try:
                    return self._assist_lane_gain(x, pos)
                except Exception:
                    return 0.0

            cur = _g(a, 3) + _g(b, 4)
            alt = _g(a, 4) + _g(b, 3)
            if alt - cur < 0.5:
                return None
            cand = []
            if a is not None and _g(a, 4) - _g(a, 3) > 0:
                cand.append((_g(a, 4) - _g(a, 3), 3, 4))
            if b is not None and _g(b, 3) - _g(b, 4) > 0:
                cand.append((_g(b, 3) - _g(b, 4), 4, 3))
            if not cand:
                return None
            cand.sort(reverse=True)
            return (int(cand[0][1]), int(cand[0][2]))
        except Exception:
            return None

    def _assist_target(self, pos: int):
        """pos 这个后排格子的应援对象（同列前排角色），没人则 None。"""
        fpos = self._BACK_TO_FRONT.get(pos)
        if fpos is None:
            return None
        return self.player.stage.get(fpos)

    def _assist_hits(self, ab, target) -> bool:
        """应援的属性条件是否命中目标（如「你的人形」）。"""
        try:
            return self._aura_hits(ab, target)
        except Exception:
            return True

    def _score_play(self, hand_idx: int, pos: int, view) -> float:
        """给「把某张手牌打到某个位置」打分——用统一的资源价值尺度。

        这是把 _pick_main_action 从「按分支顺序撞上哪个做哪个」改成
        「枚举候选后比较」的第一步：同一张卡放前排还是后排、要不要覆盖
        场上的弱角色，现在真的能比较了。
        """
        try:
            ci = self.player.hand[hand_idx]
        except Exception:
            return -1e9
        card = ci.card
        try:
            cost = self.game.effective_hand_cost(self.player, ci)
        except Exception:
            cost = getattr(card, "cost", 0) or 0

        # 资源账：付出 1 手牌（+ cost 费），得到 1 张场面
        gains = {R.FIELD: 1.0}
        costs = {R.HAND: 1.0}
        if cost:
            costs[R.STOCK] = float(cost)
        s = R.action_value(gains, costs, view)

        # 场面质量：用资源尺度的卡价值。
        # 不再折算旧评分——_char_value 里 +180 的等级加成除以 40 后是 +4.5，
        # 和整个资源账（±10）同量级，会压过所有其他因素（分歧分析实测）。
        if pos in BACK_STAGE:
            s += self._back_card_value(ci, pos)   # pos 要传：应援只看同列前排
            s += self._prio(ci, "back") / self._prio_scale()
        else:
            s += self._play_card_value(ci, view, pos)
            if pos == 1:
                s += self._prio(ci, "center") / self._prio_scale()
                # §L3 实测（120 组「同一张牌放位置0 vs 位置1」）：手工评分 96% 能区分这两个位置，
                # 但**方向与反事实 ΔV 相反** —— 模拟器 62% 偏好位置 1（平均优势 3.55）。
                # 这里给一个**可调的中央加成**（默认 0 = 现状不变），由 `+centerprio[val]` 打开；
                # 它是不是真的更好，必须由配对 A/B 判定，不能因为「模拟器这么说」就上线。
                s += float(getattr(self, "center_bonus", 0.0) or 0.0)
            # 后排型支援卡（集中/检索）放前排会浪费起动能力——除非场上有
            # UMP9 这类「击倒对手后拉回后排」的同伴，那时可以先上前排攻击。
            # （用户经验；卡面数据确认：UMP9 = OnPlay + Rest + MoveToOpenPosition）
            if (self._is_back_support(ci) and not self._has_pull_back_ally()
                    and (not getattr(self, "use_backrow_alt_gate", True)
                         or self._has_front_hand_alt(ci))):
                s -= 2.5
            # 对位能不能打赢——这是整局最硬的一条：WS 里前排站位几乎只为一个目的
            # ——开战、把对位打倒。打倒才有伤害、才有各种「倒置对手时」的联动，
            # 也才有 UMP9 这类「击倒后把同伴拉回后排」的效果可发。
            # 用户规则：陨炎苏尔放中央，但 **UMP9 的拉后效果要给能击倒的对象**。
            s += self._beat_value(ci, pos, view)
            s += self._assist_synergy(ci, pos, view)
            # 用户规格：前排攻击位优先给斩杀联动人；攻击触发的破坏效果角色
            # 例外（只允许一路）；其他角色上来做调度只扣一点分（不禁止）。
            s += self._front_prio_bonus(ci, pos, view)
            if self._front_unsafe(ci):
                s -= 1.5          # 放前排会被倒
            if self._is_back_combo(ci) and self._front_unsafe(ci):
                s -= 2.5          # 后排型联动人更该待在后排
        s += self._prio(ci, "play") / self._prio_scale()
        s += self._phase_prio(ci, "main") / 50.0

        # 覆盖已有角色的代价：不要用弱卡换掉强卡。
        #
        # 两边都用 _power_at（位置加成后的真实力量）而不是 _play_card_value
        # 的默认调用——默认 pos=-1 会把已有的陨炎苏尔当成 500 的废卡，
        # 于是「用 AK-12 覆盖掉中央的陨炎苏尔」看起来是白赚（why_v2 实测：
        # 同一张卡的两个不同位置得分一样，说明位置没进比较）。
        existing = self.player.stage.get(pos)
        if existing is not None:
            gap = (self._play_card_value(existing, view, pos)
                   - self._play_card_value(ci, view, pos))
            # 被覆盖的角色已经付出过手牌与费用，换掉它等于再花一次资源，
            # 所以只有明显更强时才值得（额外 +1.0 是这个门槛）。
            if gap > 0:
                s -= gap * 1.2 + 1.0
            # `+ovcost[权重]`：覆盖的**真实代价**与「新卡是不是更强」无关 ——
            # 被换下的角色连同它的力量一起离开场面，而 `state_value` 的力量差项照实扣。
            # 实测（`tools/probe_dv_terms.py`，csm 140 局）：346 个「手工分完全并列」的位置对里
            # 27 个真有 ΔV 差异，**27/27 都涉及覆盖**（占/占 15、占/空 12），
            # 差异 **100% 来自力量项**，且 `_power_at` 与引擎实际力量完全对得上。
            # 旧写法只在 `gap > 0` 时扣分 ⇒ 新卡更强时覆盖是**免费**的，与价值函数口径不符。
            # 默认 0 ⇒ 行为与历史逐位一致。
            _ocw = float(getattr(self, "overwrite_cost_w", 0.0) or 0.0)
            if _ocw:
                try:
                    s -= view.power_of(existing) / 1000.0 * _ocw
                except Exception:
                    pass
        elif pos in CENTER_STAGE:
            s += 1.5              # 填满前排才能攻击

        # 多打一张牌的边际收益：手牌是可以拿去反击的防御资源，而场上角色
        # 只在「比原来更强」时才有边际价值——已经站着一个 3500 时，再上一个
        # 3500 不等于场面 +3500，而是白花一张手牌。
        #
        # v2_stats 实测：v2 每回合出 2.36 人、回合结束手牌 3.49；旧逻辑出
        # 1.85 人、留 5.01——差别全在「把中孱卡也铺上去」这几张上，反击牌因此
        # 变少，胜率 −13.6%。这里用 R.HAND 的当前估值做门槛，手牌值钱时
        # （时钟区/等级危险时 resource_value 会自行上调）就自动变挑。
        _cf = self._hand_conserve_factor(view) if self.use_hand_conserve else 1.0
        hand_worth = R.resource_value(R.HAND, view) * _cf
        room = 3 - len(view.my_front)          # 前排还剩几个空位
        if existing is not None:
            marginal = max(0.0, self._play_card_value(ci, view, pos)
                           - self._play_card_value(existing, view, pos))
        elif pos in BACK_STAGE:
            marginal = 0.0                     # 后排是长线投资，不按边际压制算
        else:
            marginal = self._play_card_value(ci, view, pos) * 0.35
        # 空位很多时放宽（先站满人再说），空位紧张时要求真提升抵过多花的手牌
        s -= max(0.0, hand_worth * (1.0 - 0.3 * room) - marginal)

        # 四道资源避错检查（《基础策略4》四·五），把 resources.py 里的建议真正
        # 变成分数。早先这四个函数只写不接，等于没实现：
        #   费用囤积 → 有费不花就在贬值，鼓励花出去
        #   手牌窋竭 → 手牌是反击资源，薄手牌时加打分
        #   场面空 → 空场会被直接攻击，尽快铺场
        if self.use_res_advice:
            s += self._resource_advice_score(view)

        # 登场/离场效果的收益（用户的 AN-94 例子）：
        # 「丢 1 手回收 1 张 AK-12」这类效果必须在「出这张卡」的评分里算，
        # 否则这类卡只能按卡面力量（AN-94 = 500）被当成废卡。
        # 休息室没 AK-12 时它算出来是负值，卡就会被正确地留下不出。
        if getattr(self, "use_play_effect", False):
            # 权重：资源尺度与 _play_card_value 的尺度并不完全可比，
            # 直接全量相加会让「效果大」的卡盖过「力量高」的卡。
            s += self.hand_effect_value(ci, view) * self.play_effect_weight

        # 本回合已经出过几个人：手牌是反击资源，一回合连出三四张会把防御力
        # 先挑后紧（《基础策略》四「手牌消耗与保留」）。
        # v2_stats 实测：v2 每回合 2.26 人、末手牌 4.02；旧逻辑 1.85 人、5.01。
        # 每多出一人遞增扣分，手牌越薄扣得越狠。
        already = getattr(self, "_plays_this_turn", 0)
        if already >= 1:
            s -= already * 0.6 + max(0.0, (6 - view.my_hand_count)) * 0.4
        # 先手第一回合只能攻击 1 次：多放角色纯属浪费手牌（原分支的硬规则）
        if view.is_first_turn and view.is_my_turn:
            on_stage = len([c for c in self.player.stage.values() if c is not None])
            if on_stage >= 1:
                s -= 50.0
        # 后排价值门槛（原分支：_back_value <= back_min_value 就不往后排放）
        if pos in BACK_STAGE and view.my_stage_count >= 2 \
                and self._back_value(ci) <= self._param("back_min_value", SC_MAIN):
            s -= 6.0
        # ---- L3 排序修正项（默认关；`+l3rank[α]`，权重由 `tools/train_l3_ranker.py` 蒸馏）
        # α·Σwᵢfᵢ 叠在**其它所有项之后**：训练时特征里的 `score` 维取的就是此刻的 s，
        # 所以这里也必须用「加修正项之前」的分（口径只差这一点，错了不报错、只会静默走偏）。
        _a = getattr(self, "l3_rank_alpha", 0.0)
        if _a is None:                       # `+l3rank`（不带数字）⇒ 用权重文件里的 α
            _m = self._l3_rank_model()
            _a = _m[2] if _m else 0.0
        _a = float(_a or 0.0)
        if _a:
            s += self._l3_rank_adj(hand_idx, pos, view, s, _a)
        return s

    def _use_refresh_comp(self) -> bool:
        """§4.8 最后一项接口：推牌估值要不要按**休息室构成**估刷新后的密度（开关 `+refcomp`）。

        默认为假 ⇒ 走旧口径（刷新一支返回常数 8/50），行为与历史逐位一致。
        """
        return bool(getattr(self, "use_refresh_comp", False))

    # ---------------------------------------------------------------- L3 排序修正项
    def _l3_rank_model(self):
        """惰性读离线权重（`train_data/l3_ranker.json`）；读不到 / 维度不对 → None。

        19 维版含 `same_card_*`（那两维要看候选表）——在 `_score_play` 里取会递归调用自己，
        所以这里直接拒绝，宁可完全不改行为也不能用错口径。
        """
        if getattr(self, "_l3_model_cache", "unset") != "unset":
            return self._l3_model_cache
        from . import l3_feats as LF
        path = str(getattr(self, "l3_rank_path", "") or LF.DEFAULT_MODEL)
        m = LF.load_model(path)
        if m and any(n in LF.PAIR_NAMES for n in m[0]):
            m = None
        self._l3_model_cache = m
        return m

    def _l3_rank_adj(self, hand_idx, pos, view, base, alpha):
        """`α · Σ wᵢ fᵢ`：用反事实 ΔV 蒸馏出来的手工分修正项。

        为什么放在 `_score_play` 末尾：训练时特征里的 `score` 维取的就是这个函数的返回值，
        所以推理侧必须用「加修正项之前」的分数，口径才对得上；特征定义只有一份
        （`ws/l3_feats.py`，训练与推理共用）。
        """
        m = self._l3_rank_model()
        if not m:
            return 0.0
        names, w, _trained_alpha = m
        from . import l3_feats as LF
        try:
            ci = self.player.hand[hand_idx]
        except Exception:
            return 0.0
        try:
            opp = self.game.other(self.player)
        except Exception:
            opp = None
        st = LF.state_from_players(self.player, opp, getattr(view, "turn", 0))
        cand = [str(getattr(ci.card, "card_id", "")), int(pos), float(base)]
        try:
            return alpha * sum(wi * fi for wi, fi in
                               zip(w, LF.vec(LF.feats(cand, st, None), names)))
        except Exception:
            return 0.0

    # 资源避错：把 resources.py 的四个 advice 转成实际分数（《基础策略4》四·五）
    def _hand_conserve_factor(self, view) -> float:
        """手牌保留系数：手牌薄时手牌更值钱，出牌门槛相应变高。"""
        adv = R.hand_depletion_advice(view)
        if adv == "CONSERVE_HAND":
            return 1.6
        if adv == "CAUTIOUS_PLAY":
            return 1.25
        return 1.0

    def _resource_advice_score(self, view) -> float:
        """四个避错检查的分值化。

        为什么需要：resources.py 里 `hoarding_advice` / `hand_depletion_advice` /
        `leveling_advice` / `refresh_advice` 四个函数早就写了，但调用点一直是 0——
        只写不接 = 没实现。这里把它们变成出牌评分里的加减分。

        量级参考：整个 `_score_play` 大概 ±10 分，所以单条 ±0.3~1.2。
        """
        s = 0.0
        # 费用囤积：溢出时每一费都在贬值，推着 AI 花出去
        hoard = R.hoarding_advice(view)
        if hoard == "SPEND_NOW":
            s += 0.8 * self._phase_prio_scale(view)
        elif hoard == "SPEND_ON_FIELD":
            s += 1.2 * self._phase_prio_scale(view)   # 有费没场面：优先铺场
        # 手牌枯竭：手牌 ≤3 时手牌比场面贵
        hand = R.hand_depletion_advice(view)
        if hand == "CONSERVE_HAND":
            s -= 1.2
        # 场面空：空场会被直接攻击，铺场优先级抬高
        if view.my_stage_count == 0:
            s += 1.0
        return s

    def _phase_prio_scale(self, view) -> float:
        """阶段系数：斩杀/保命窗口里资源换算更激进（resources.phase_multiplier）。"""
        try:
            return float(R.phase_multiplier(view))
        except Exception:
            return 1.0

    # 原逻辑的「要不要出人」结构门槛。v2 只接管「出谁、放哪里」，
    # 「这个时机该不该再出人」仍然沿用原逻辑——因为它是基于攻击次数
    # 与手牌价值的长线判断，而枚举评分看不到「手牌是反击资源」这层。
    # 与 _pick_main_action 的 0)~2.5) 分支保持同构，改一边要改两边。
    def _play_gate(self, view) -> bool:
        """现在允许出角色吗（含第一回合、前排满、覆盖换人四种情形）。"""
        if view.is_first_turn and view.is_my_turn:
            return len(view.my_front) < 1        # 先手第一回合只能攻击 1 次
        if len(view.my_front) < len(CENTER_STAGE):
            return True                           # 前排还有空位
        if len(view.my_back) < len(BACK_STAGE):
            return True                           # 后排还有空位（补支援/集中）
        if not self._param("front_fill", SC_MAIN):
            return False
        # 场上站满时仅允许「用更强的高等级卡覆盖弱角色」
        better = [c for c in self.player.hand
                  if c.card.is_character and c.card.level >= 1
                  and self.player.can_play_card(c)]
        if not better:
            return False
        centers = [self.player.stage.get(pp) for pp in CENTER_STAGE]
        centers = [c for c in centers if c is not None]
        if not centers:
            return False
        weak = min(centers, key=lambda c: self._char_value(c))
        # 覆盖门槛：除卡面价值差外，还要算联动需求 / 主动退场 / 登场效果。
        # 必须遍历 candidates 取最大收益——若先按卡面价值挑出一个人再算收益，
        # 联动人 / 带登场效果的卡永远轮不到被选中，那两项加分就是死代码。
        for _c in better:
            if self._cover_value(weak, _c, view) > self._param("cover_gain", SC_MAIN):
                return True
        return False

    def _pick_play_v2(self, view):
        """枚举所有「出角色」候选，按资源价值打分取最优（阶段 4 第一步）。"""
        from .legal import KIND_PLAY, enumerate_main
        try:
            cands = [a for a in enumerate_main(self.game, self.player,
                                               include_event=False,
                                               include_move=False,
                                               include_end=False)
                     if getattr(a, "kind", "") == KIND_PLAY]
        except Exception:
            return None
        if not self._play_gate(view):
            return None
        # 助太刀（backup）卡留在手里用于反击更有价值：反击是防御端最硬的一张牌，
        # 而手牌变成场上角色后这张牌就再也当不了 backup 了。原分支一直有这条规则
        # （"助太刀卡尽量留手，只有无其他可出角色时才打出"），v2 之前漏了它——
        # why_v2 实测：旧逻辑 75 次出角色里有相当一部分是「宁可出别的弱卡，
        # 也要把 backup 留在手里」。只有手里全是 backup 时才允许打出去。
        if cands:
            keep = [a for a in cands
                    if not self._plays_as_backup(self.player.hand[a.hand_idx])]
            if keep:
                cands = keep
        # 后排不放「重复的同类集中」：同名第二张集中放后排没有意义 —— 它的能力每回合
        # 本来就只起得了 1 次，多一张纯粹占格。用户策略：In a Break 放两张完全没意义。
        # 唯一例外是手牌溢出（>= 7）时的泄牌。前排不受限：不横置型集中（In a Break）
        # 能上前排攻击 + 起能力，上前排反而是好事。
        # 兜底：过滤后一个候选都不剩时保留原样（宁可不放，交给后面的分支决定）。
        _hc = int(getattr(view, "my_hand_count", 0) or 0)
        if _hc < 7 and getattr(self, "dup_back_gate", True):
            _ok = []
            for _a in cands:
                if _a.pos in BACK_STAGE:
                    try:
                        if self._duplicate_penalty(
                                self.player.hand[_a.hand_idx], view) > 0:
                            continue
                    except Exception:
                        pass
                _ok.append(_a)
            if _ok:
                cands = _ok
        # 前排空着就没人能攻击——这条硬规则优先于任何评分（原分支也有）。
        # 分歧分析实测：全场空时 v2 会去补后排（_back_card_value 给检索卡的分
        # 高于「弱角色放前排」的分），等于整回合零输出。
        if len(view.my_front) == 0:
            front_only = [a for a in cands if a.pos in CENTER_STAGE]
            fb, fbs = None, -1e9
            for a in front_only:
                s = self._cand_score(a.hand_idx, a.pos, view)
                if s > fbs:
                    fb, fbs = a, s
            if fb is not None:
                try:
                    self._plays_this_turn = getattr(self, "_plays_this_turn", 0) + 1
                    return ("char", self.player.hand[fb.hand_idx], fb.pos)
                except Exception:
                    pass
        # 换位：必须纳入候选——否则「场上满员时调整对位」这条路完全看不到。
        # 分歧分析实测：原逻辑有 3 次选了 move，而 v2 只能硬塞一个新人上场。
        # 换位不消耗资源，只调整对位，固定记 2.0 分（约等于多压制一个对位）。
        swap = None
        try:
            swap = self._optimize_front_swap()
        except Exception:
            swap = None

        best, best_s = None, -1e9
        for a in cands:
            s = self._cand_score(a.hand_idx, a.pos, view)
            if s > best_s:
                best, best_s = a, s

        if swap is not None and 2.0 > best_s:
            return ("move", swap[0], swap[1])
        if best is None:
            if swap is not None:
                return ("move", swap[0], swap[1])
            return None
        # 及格线：枚举评分最大的价值就是「所有选项都不划算时可以什么都不做」。
        # 早先版本没有这条线，于是 -11 分的「拿 RO635 去填一个满员前排」照样
        # 打出去（v2_stats 实测：每回合出 2.31 人、末手牌 3.67，而旧逻辑是
        # 1.77 人 / 5.57）——手牌就是这么被烧光、反击牌就是这么没的。
        # 前排空着时不设底线：没人可攻击比手牌少更亏。
        if best_s < 0 and len(view.my_front) > 0:
            if swap is not None:
                return ("move", swap[0], swap[1])
            return None
        try:
            # 记一笔「本回合又出了一人」——_score_play 靠它判断手牌是不是在
            # 被提前烧光（出得越多，再出下一个人的扣分越重）。
            self._plays_this_turn = getattr(self, "_plays_this_turn", 0) + 1
            return ("char", self.player.hand[best.hand_idx], best.pos)
        except Exception:
            return None

    def _needs_other_char(self, ci) -> bool:
        """这张卡的 auto 效果是否要求「场上有**其他**角色」。

        例：`Why so Delicate? Power` 的 OnAttack 是「把你的**另一个**角色送进费用区」
        （`NarrowTargets Other`）—— 自己刚下场、场上没有同伴时效果没有目标，等于白板。
        这类卡不该在没人时第一个出。
        """
        def _walk(steps, depth=0):
            if depth > 3:
                return False
            for st in steps or []:
                op = getattr(st, "op", "") or ""
                args = [str(x) for x in (getattr(st, "args", None) or [])]
                if op == "NarrowTargets" and "Other" in args:
                    return True
                for attr in ("body", "children", "steps", "ops", "actions"):
                    sub = getattr(st, attr, None)
                    if isinstance(sub, (list, tuple)) and sub \
                            and _walk(sub, depth + 1):
                        return True
            return False

        for ab in getattr(ci.card, "abilities", None) or []:
            if getattr(ab, "kind", "") != "auto":
                continue
            try:
                if _walk(getattr(ab, "body", None)):
                    return True
            except Exception:
                pass
        return False

    def _card_has_search(self, ci) -> bool:
        """这张卡有没有**现在还能兑现**的稳定检索（登场 / 起动 / 事件）。

        用户策略：检索对象在卡组里基本没有了的时候，这张卡的使用价值下降 ——
        检索会白付 cost、白丢一张手牌，这时它反而适合被当时计材料。
        所以这里额外用 `_effect_has_targets` 预检目标区域还有没有货。
        """
        for ab in getattr(ci.card, "abilities", None) or []:
            try:
                if not self._is_search_ability(ab):
                    continue
                if self._effect_has_targets(ci, ab):
                    return True
            except Exception:
                continue
        return False

    def _is_search_ability(self, ab) -> bool:
        """起动能力是否属于**稳定检索**（无前置条件地把卡拿进手）。

        用户区分：`SearchDeck` / `SearchWaitingRoom` / `Salvage` 这种是「稳定获取
        角色」；而 `Brainstorm 4 → 翻到高潮才 Search…` 属于**概率获取** —— 没有把握
        翻到高潮时收益可能是负的（先付了 cost 却什么都没拿到）。所以碰到
        `Brainstorm` 就跳过它的子体，不把它后面的 Search 当成检索。
        """
        _STABLE = ("SearchDeck", "SearchWaitingRoom", "SearchMemory",
                   "SearchLocationForTargets", "Salvage", "Bond")

        def _walk(steps, depth=0):
            if depth > 3:
                return False
            for st in steps or []:
                op = getattr(st, "op", "") or ""
                if op == "Brainstorm":
                    continue          # 概率型：它子体里的 Search 不算稳定检索
                if op in _STABLE:
                    return True
                for attr in ("body", "children", "steps", "ops", "actions"):
                    sub = getattr(st, attr, None)
                    if isinstance(sub, (list, tuple)) and sub \
                            and _walk(sub, depth + 1):
                        return True
            return False

        return _walk(getattr(ab, "body", None))

    def _can_pay_ability(self, ci, ab) -> bool:
        """粗判这个起动能力现在付得起吗（只看 stock 与自身横置）。"""
        try:
            p = self.player
        except Exception:
            return False
        need = {"stock": 0, "self": False}

        def _walk(steps, depth=0):
            if depth > 3:
                return
            for st in steps or []:
                op = getattr(st, "op", "") or ""
                args = [str(x) for x in (getattr(st, "args", None) or [])]
                if op == "PayStock":
                    n = 1
                    for tok in args:
                        if tok.isdigit():
                            n = int(tok)
                            break
                    need["stock"] += n
                elif op in ("RestSelf", "RestThisCard"):
                    need["self"] = True
                for attr in ("body", "children", "steps", "ops", "actions"):
                    sub = getattr(st, attr, None)
                    if isinstance(sub, (list, tuple)) and sub:
                        _walk(sub, depth + 1)

        try:
            _walk(getattr(ab, "cost", None))
            _walk(getattr(ab, "body", None))
        except Exception:
            return False
        if need["stock"] and len(p.stock) < need["stock"]:
            return False
        if need["self"] and getattr(ci, "state", "") != "stand":
            return False
        return True

    # ---- 引擎侧可行性 / 本回合已被拒的动作 --------------------------------------
    def _events_blocked(self) -> bool:
        """现在「玩家级」事件禁用是否生效（提议了必被引擎拒）。

        真源是 `abilities.event_play_block_reason`（`hand_ci=None` 只查玩家级限制）：
        自己场上的「公安対魔特異4課隊長 岸辺」会授予 `CannotUseEvents`，此外还有
        对方场上的阻止标记。AI 原来只查 `can_play_card`（等级/颜色/费用），
        于是每回合都在提议打不了的事件 —— 探针实测被拒 536 次。
        卡面级条件（requirement / プレイ条件）仍由引擎在出牌时判，那种情况由
        `_rejected` 兜住，不会中断主阶段。
        """
        if not getattr(self, "guard_event_blocks", True):
            return False
        try:
            from .abilities import event_play_block_reason
            return bool(event_play_block_reason(self.game, self.player, None, self))
        except Exception:
            return False

    def _event_blocked(self, ci) -> bool:
        """**这一张**事件现在打不出来（费用 / 限制 / 条件，与引擎同一真源）。

        `_events_blocked()` 只问玩家级限制（便宜，可当快速预筛）；这里连卡面条件
        一起问，用于候选枚举——候选就这么几张，代价可以忽略，但能彻底避免
        「提议 → 被引擎拒」，那正是把整回合出人机会丢掉的源头。
        """
        if not getattr(self, "guard_event_blocks", True):
            return False
        try:
            from .abilities import event_play_block_reason
            return bool(event_play_block_reason(self.game, self.player, ci, self))
        except Exception:
            return False

    def _act_payable(self, ci, ab) -> bool:
        """这个起动能力现在引擎会不会直接拒（费用付不起 / `condition_args` 不满足）。

        `_act_worth` 的数值路径（`_effect_value >= effect_value_min` → True）原来
        **不做任何费用检查**，费用只在旧布尔回退里查，于是「0 库存还想付 1 费」的
        起动被反复提议（探针实测 姫野的集中起动被拒 217 次）。这里对齐
        `abilities.use_act_ability` 的前置检查，把不可用的能力提前挡掉。
        """
        if not getattr(self, "act_guard", True):
            return True
        try:
            if not self._can_pay_ability(ci, ab):
                return False
        except Exception:
            pass
        try:
            cond = getattr(ab, "condition_args", None)
            if cond:
                from .effects import _eval as _ev
                ctx = EffectContext(self.game, self.player, ci, self)
                if not _ev(ctx, " ".join(str(x) for x in cond)):
                    return False
        except Exception:
            pass
        return True

    @staticmethod
    def _corr_key(action) -> tuple:
        """玩家纠正用的**稳定**动作键（跨对局/克隆可复用）：卡号 + 位置/方式。

        与 `_action_key`（实例 id，仅本回合去重）分开：纠正规则要存盘、要在别的克隆里命中，
        所以只能用卡号这种稳定标识。
        """
        try:
            k = action[0]
            if k == "char":
                return ("play", str(action[1].card.card_id), str(action[2]))
            if k == "event":
                return ("event", str(action[1].card.card_id), "-")
            if k == "act":
                return ("act", str(action[1].card.card_id), str(action[2]))
            if k == "move":
                return ("move", str(action[1]), str(action[2]))
            if k == "attack":
                return ("attack", str(action[1]), str(action[2]))
            return (str(k), str(action[1]), "-")
        except Exception:
            return ("?", str(action), "-")

    @staticmethod
    def _action_key(action):
        """动作唯一键：卡实例 id + 起动能力序号。

        用实例 id 而不是卡名/卡号：同名卡是各自独立的实例，被拒一张不等于另一张
        也打不出；起动能力带上序号，因为同一张卡的不同【起】可支付性不同。
        """
        try:
            k = action[0]
            if k in ("char", "event"):
                return (id(action[1]), -1)
            if k == "act":
                return (id(action[1]), int(action[2]))
            return (str(k), str(action[1:]))
        except Exception:
            return ("?", str(action))

    def _rejected_card(self, ci) -> bool:
        """这张手牌本回合已被引擎拒过 → 不再提议。"""
        r = getattr(self, "_rejected", None)
        return bool(r) and (id(ci), -1) in r

    def _rejected_act(self, ci, idx) -> bool:
        """这张卡的这个起动能力本回合已被引擎拒过 → 不再提议。"""
        r = getattr(self, "_rejected", None)
        return bool(r) and (id(ci), int(idx)) in r

    def _combo_plan_play(self):
        """联动路线优先：手上同有「潮」与「该潮的联动人」时，优先让联动人登场。

        为什么单独成一支：主阶段现在是一串早退分支（前排优先 / 后排集中 / 助太刀保留），
        联动人只作为普通候选参与其中，经常输给「更强的前排」。而探针测得「缺人」状态
        占主阶段决策点的 30.3%，AI 在其中出角色时却只有 23.2% 是联动人 —— 且它的动作
        分布与「无联动」时几乎一致，说明它没有「为联动铺路」的概念。

        只在**空位**上登场，不做覆盖：覆盖要权衡旧卡退场效果与新卡登场效果，那是现成
        `_cover_value` 的职责，这里不去动它。
        """
        try:
            p = self.player
            cxs = [c for c in p.hand if getattr(c.card, "is_climax", False)]
            if not cxs:
                return None
            for ci in list(p.hand):
                try:
                    if not getattr(ci.card, "is_character", False):
                        continue
                    if not self._has_combo_ability(ci):
                        continue
                    if self._effective_level(ci) > p.level_number:
                        continue
                    if ci.card.level and not p.has_color(ci.card.color):
                        continue
                    if len(p.stock) < int(getattr(ci.card, "cost", 0) or 0):
                        continue
                    cnames = self._combo_climax_names(ci)
                    hit = False
                    for cx in cxs:
                        names = self._climax_aliases(getattr(cx, "card", cx))
                        if not any(n in cnames for n in names):
                            continue
                        # 区分资源型 / 斩杀型（用户策略）：**非斩杀窗口不为斩杀联动铺路**。
                        # 斩杀型联动（Burn / GainSoul）只在要斩的那一回合才有意义，
                        # 平时把它的人推上场只是浪费一个出场位。`_climax_kind` 现成可得
                        # （"kill" / "res" / ""），`_kill_window()` 也已有。
                        try:
                            if self._climax_kind(cx) == "kill" \
                                    and not self._kill_window():
                                continue
                        except Exception:
                            pass
                        hit = True
                        break
                    if not hit:
                        continue
                except Exception:
                    continue
                for pos in CENTER_STAGE:
                    if p.stage.get(pos) is None:
                        return ("char", ci, pos)
                for pos in BACK_STAGE:
                    if p.stage.get(pos) is None:
                        return ("char", ci, pos)
            return None
        except Exception:
            return None

    def _pre_search_action(self):
        """主阶段开头先执行**检索 / 回收 / 调度**类起动能力（用户策略）。

        这些效果的结果决定接下来出谁（拿到关键卡 / 补色 / 凑联动），所以要在铺
        角色之前跑完。收益仍用 `_effect_value` 判断 —— 不划算就不做。
        """
        best, best_v = None, 1.0
        # 联动缺潮加成（`+comboplan`）：场上有联动人、手牌/潮区却没有配套潮时，给检索
        # 类能力加分。依据：探针测得这种状态占主阶段决策点的 29.9%，而 AI 只有 17.3%
        # 发动了检索 —— 场上那个联动人没有潮就整体失效，找潮的优先级应当高于普通检索。
        # 注意这是加在**比较值**上而不是 `_effect_value` 内部：估值本身没变，只是排序变。
        _bonus = 0.0
        if getattr(self, "combo_plan_first", False):
            try:
                if not any(getattr(c.card, "is_climax", False)
                           for c in self.player.hand) \
                        and any(self._has_combo_ability(c)
                                for c in self.player.all_stage_chars()):
                    _bonus = float(getattr(self, "combo_climax_search_bonus", 3.0))
            except Exception:
                _bonus = 0.0
        for ci in self.player.all_stage_chars():
            if getattr(ci, "state", "") != "stand":
                continue
            try:
                abs_ = act_abilities_of(ci)
            except Exception:
                continue
            for i, ab in enumerate(abs_):
                try:
                    if not self._is_search_ability(ab):
                        continue
                    if not self._can_pay_ability(ci, ab):
                        continue
                    if self._rejected_act(ci, i):
                        continue
                    # 与引擎侧 `use_act_ability` 的前置检查对齐（费用 + condition_args）：
                    # 否则「0 库存 / 条件不满足也提议」→ 被引擎拒 → 主阶段被中断。
                    if not self._act_payable(ci, ab):
                        continue
                    # 费用预留：别把「潮已就位的斩杀人」的费用吃掉（用户 2026-09-26）。
                    if not self._kill_reserve_ok(ab):
                        continue
                    v = float(self._effect_value(ci, ab, self.view))
                except Exception:
                    continue
                if v + _bonus > best_v:
                    best_v, best = v + _bonus, ("act", ci, i)
        # 手牌里的**资源型事件**（`Mill → SearchWaitingRoom` 这类回收牌）也算
        # 检索型 —— 用户指出：它们同样「先拿到资源，再决定出谁」。事件从手牌打出，
        # 不像起动能力那样要横置自己，所以没有「少一次攻击」的副作用。
        for ci in list(self.player.hand):
            try:
                if not ci.card.is_event or not self.player.can_play_card(ci):
                    continue
                if self._rejected_card(ci) or self._event_blocked(ci):
                    continue
                for ab in ci.card.abilities or []:
                    if not self._is_search_ability(ab):
                        continue
                    if not self._effect_has_targets(ci, ab):
                        continue
                    v = float(self._effect_value(ci, ab, self.view))
                    if v + _bonus > best_v:
                        best_v, best = v + _bonus, ("event", ci)
            except Exception:
                continue
        return best

    def _pick_main_action(self):
        # 玩家纠正（`ai_corrections`）：同局面下玩家**指定**的正确动作优先返回。
        # 放在这里（而不是 do_main_phase 里直接执行）是为了让它走同一条决策→执行→记录路径，
        # 失败时也会被 `_rejected` 屏蔽、正常流程继续。
        for _pref in self._correction_prefer(self.game, self.player):
            if _pref and str(_pref[0]) == "play_none":
                return None                 # 玩家指定「这个局面不出人」
            if _pref and str(_pref[0]) == "move_none":
                return None                 # 玩家指定「这个局面不换位」
            if _pref and str(_pref[0]) == "move":
                try:
                    _f_m, _t_m = int(_pref[1]), int(_pref[2])
                    if 0 <= _f_m <= 4 and 0 <= _t_m <= 4 \
                            and self.player.stage.get(_f_m) is not None \
                            and _f_m != _t_m:
                        return ("move", _f_m, _t_m)   # 玩家指定的换位
                except Exception:
                    continue
            if _pref and str(_pref[0]) == "play":
                try:
                    _cid, _pp = str(_pref[1]), int(_pref[2])
                    # 位置可以是**任意格子**（含已有角色的格子：引擎支持替换出场）
                    for _hc in list(self.player.hand):
                        if str(getattr(_hc.card, "card_id", "")) == _cid:
                            return ("char", _hc, _pp)
                except Exception:
                    continue
        self._check_pause()
        p = self.player
        # 配置：手牌保留数（0 = 不限制）。想攒手牌打 combo 时调高。
        #
        # §4.8 资源特征接入（开关 `+resgate`）：门槛不只看**手牌数**，还看**牌库质量** ——
        #   * 牌库非潮数少（有效牌快抽完）⇒ 手牌是最后的资源 ⇒ 门槛抬升（更舍不得出）；
        #   * 费用区里潮占多数（`stock_compression ≤ 0`）⇒ 资源形势差 ⇒ 同样抬升。
        # 这两项是**局面级常数**，但门槛是**二元决策的边界** ⇒ 有差分。
        # （对比：把常数平铺加进候选评分不会改变 argmax —— `+cancelexp` 实测分歧率 0/60。）
        _keep = int(self._param("keep_hand", SC_MAIN))
        if getattr(self, "use_res_gate", False):
            try:
                _v = self.view
                _nonclimax = int(_v.deck_nonclimax(True))
                if _nonclimax <= 5:
                    _keep += 2                 # 牌库快空了：几乎不能再补牌
                elif _nonclimax <= 10:
                    _keep += 1
                if int(_v.count_of("stock", True)) >= 2 and int(_v.stock_compression(True)) <= 0:
                    _keep += 1                 # 费用区躺着废牌（潮）
            except Exception:
                pass
        if len(p.hand) <= _keep:
            return None
        # MCTS 仲裁（`+mctsarb`）：不替代手工，只在「手工答案被搜索明显看衰」时改判。
        # 为什么不做替代：实测 `+mcts` 完全接管出角色只有 42.0%（手工 58.0%），且
        # 迭代 4× 只涨 1.2% —— 用 24 次浅采样换掉手工在出角色上的全部精细判断
        # （检索优先 / 联动门 / 颜色填补 / 弃牌曲线 / 重复后排过滤）是净亏。
        # 仲裁只在手工可能出错处引入搜索信息，其余一律信手工。
        # `+mctsm<val>`：改判阈值（Q 之差，默认 0.5）。阈值越大越信手工。
        if getattr(self, "use_mcts_arb", False):
            # 递归保护：内部这次调用必须**同时**关掉 arb，否则 `_pick_main_action`
            # 会在同一层再进一次仲裁分支（无限递归）。
            _saved_mcts = getattr(self, "use_mcts", False)
            self.use_mcts = False
            self.use_mcts_arb = False
            try:
                _manual = self._pick_main_action()
            finally:
                self.use_mcts = _saved_mcts
                self.use_mcts_arb = True
            try:
                if _manual is not None and _manual[0] == "char":
                    from .legal import KIND_PLAY, enumerate_main
                    from .mcts import mcts_choose
                    _acts = [a for a in enumerate_main(
                        self.game, self.player, include_event=False,
                        include_move=False, include_end=False)
                        if getattr(a, "kind", "") == KIND_PLAY]
                    if len(_acts) >= 2:
                        _st: dict = {}
                        _pick = mcts_choose(
                            self, self.game, self.player, _acts,
                            iters=int(getattr(self, "mcts_iters", 24)),
                            depth=int(getattr(self, "mcts_depth", 2)),
                            stats_out=_st)
                        # 手工答案在手牌里的 (hand_idx, pos) —— 用来取它的 Q
                        _mk = None
                        for _i, _c in enumerate(self.player.hand):
                            if _c is _manual[1]:
                                _mk = (_i, _manual[2])
                                break
                        _qm = _st.get(_mk, (0, 0.0))[1]
                        _qb = _st.get((getattr(_pick, "hand_idx", -1),
                                       getattr(_pick, "pos", -1)), (0, 0.0))[1]
                        _margin = float(getattr(self, "mcts_margin", 0.5))
                        # `+mctsarbv`：手工答案**没被搜索访问过**时不许改判。
                        # `_st.get(_mk, (0, 0.0))` 会把「没访问」当成 Q=0 ⇒ 浅搜索下
                        # 只要搜索自己的最优 > margin 就改判，等于拿虚构的 0 作比较，
                        # 与该分支的意图（「只在手工可能出错处引入搜索信息」）不符。
                        # 默认 False ⇒ 行为与历史逐位一致。
                        _qm_seen = _mk in _st
                        # `+mctsarbd`：margin 按**本局面候选 Q 的离散度**自适应。
                        # 依据：bootstrap 给每个候选各一次评估（N=1），而 `iters`（默认 24）
                        # 通常 < 候选数（15~35）⇒ 后续循环 `range(max(0, iters - len(children)))`
                        # 一次都不跑，「搜索答案」就是十几个**单样本**里的最大值 ⇒ 天然向上偏，
                        # 而手工答案那一个样本不偏，两者不可比（实测改判率虚高到 63%）。
                        _z = float(getattr(self, "mcts_arb_z", 0.0) or 0.0)
                        _noise = 0.0
                        if _z:
                            try:
                                _qs = sorted(float(_v[1]) for _v in _st.values())
                                if len(_qs) >= 4:
                                    _med = _qs[len(_qs) // 2]
                                    _dev = sorted(abs(_q - _med) for _q in _qs)
                                    _noise = 1.4826 * _dev[len(_dev) // 2]   # MAD → σ 估计
                            except Exception:
                                _noise = 0.0
                        _margin_eff = _margin + _z * _noise
                        if getattr(self, "mcts_arb_require_visit", False) and not _qm_seen:
                            _flip = False
                        else:
                            _flip = bool(_pick is not None and _qb > _qm + _margin_eff)
                        # 探针钩子（`tools/probe_mcts_arb.py`）：只在实例上挂了
                        # `mcts_arb_log` 时才记录，正式对局零开销。
                        _log = getattr(self, "mcts_arb_log", None)
                        if _log is not None:
                            _log.append({
                                "n": len(_acts), "qm": _qm, "qb": _qb,
                                "margin": _margin, "flip": _flip,
                                "same": _mk == (getattr(_pick, "hand_idx", -1),
                                                getattr(_pick, "pos", -1)),
                                "qm_visited": _qm_seen,
                                "noise": _noise, "margin_eff": _margin_eff,
                            })
                        if _flip:
                            return ("char", self.player.hand[_pick.hand_idx],
                                    _pick.pos)
            except Exception:
                pass
            return _manual
        # 阶段 4 第一步：先把「出角色」这一类做成「枚举 → 打分 → 取最优」。
        # 其余类别（起效果/事件/换位）仍走下面的分支，风险可控。
        if getattr(self, "use_v2_main", False):
            _act2 = self._pick_play_v2(self.view)
            if _act2 is not None:
                return _act2
        # 先把**稳定检索**型起动能力跑完，再出角色 —— 用户策略。
        # 注意只认稳定检索（`SearchDeck` / `SearchWaitingRoom` / `Salvage` …）：
        # 集中（Brainstorm）是**概率**获取角色，没翻到高潮时先付的 cost 收不回来，
        # 第一版把集中也算进来，240 局配对 A/B 只有 40.0%（CI [34.0, 46.3]）。
        if getattr(self, "search_before_play", True):
            _pre = self._pre_search_action()
            if _pre is not None:
                return _pre
        # 联动路线优先（`+comboplan`）：手上同有「潮」与「该潮的联动人」、而人还没
        # 登场时，优先让联动人上场。依据：探针测得 75.2% 的主阶段决策点处于联动相关
        # 状态（可打 15.0% / 缺人 30.3% / 缺潮 29.9%），而 AI 在「缺人」状态下出角色
        # 时只有 23.2% 是联动人，且其动作分布与「无联动」时几乎一致 —— 它根本没有
        # 「为联动铺路」的概念。而联动打不出来时，那张潮和那个人都只是普通牌。
        if getattr(self, "combo_plan_first", False):
            _cp = self._combo_plan_play()
            if _cp is not None:
                return _cp
        # MCTS（`+mcts`）：显式搜索树 + PUCT，在「出角色」这一类里选。
        # 实测成本 ~20ms/次（候选 15 个以内）、与手工的分歧率 85% —— 它选的跟手工
        # 大不相同，说明带来了手工评分里没有的信息（而不像 simulate_play_deep 那样
        # 只是把手工程序又跑一遍）。迭代数/深度可配：`+mctsi<N>` / `+mctsd<N>`。
        if getattr(self, "use_mcts", False):
            try:
                from .legal import KIND_PLAY, enumerate_main
                from .mcts import mcts_choose
                _acts = [a for a in enumerate_main(
                    self.game, self.player, include_event=False,
                    include_move=False, include_end=False)
                    if getattr(a, "kind", "") == KIND_PLAY]
                if len(_acts) >= 2:
                    _pick = mcts_choose(
                        self, self.game, self.player, _acts,
                        iters=int(getattr(self, "mcts_iters", 24)),
                        depth=int(getattr(self, "mcts_depth", 2)))
                    if _pick is not None:
                        return ("char", self.player.hand[_pick.hand_idx],
                                _pick.pos)
            except Exception:
                pass
        hand_chars = [c for c in p.hand if c.card.is_character
                      and not self._rejected_card(c)
                      and self._effective_level(c) <= p.level_number
                      and (c.card.level == 0 or p.has_color(c.card.color))
                      and len(p.stock) >= c.card.cost]
        # 助太刀（backup）卡尽量留手用于反击；只有无其他可出角色时才打出
        no_backup = [c for c in hand_chars if c.card.backup is None]
        use_chars = no_backup if no_backup else hand_chars
        # 用户规格（2026-09-26）：「**场上有 3 张联动的情况下，不要出第四张**」——
        #   前列只有 3 个联动攻击位，第 4 张只是白占位、白花费用（实战日志：连出 4 张 029）。
        #   用户澄清（同日）：「我指的是**同名卡**，不是指联动人种类」⇒ 判据见
        #   `_combo_cap_blocks()`（同名卡计数），不再按联动人总数一锅端。
        #   剔除后若一张不剩则保留（总比这回合不出人强）。
        if getattr(self, "use_combo_person_cap", True):
            try:
                _kept = [c for c in use_chars
                         if not self._combo_cap_blocks(c, p)]
                if _kept:
                    use_chars = _kept
            except Exception:
                pass
        # 0.05) **先手第一回合只出 1 个角色**（用户 2026-09-19 报告：攻击上限只有 1 次，
        #       却一次出了 3 个 —— 后两张纯属浪费手牌；而且那条"只放 1 个前排"的判断原先排在
        #       规则 1（后排放置）之后，于是第 1、2 张先被塞进后排、第 3 张才上前排）。
        #       `use_first_turn_one`（默认开）／消融 `+nofirstturnone`。
        if getattr(self, "use_first_turn_one", True):
            try:
                _ft1 = bool(self.view.is_first_turn and self.view.is_my_turn)
            except Exception:
                _ft1 = False
            if _ft1:
                _mine_on_stage = sum(1 for _sp in ALL_STAGE
                                     if p.stage.get(_sp) is not None)
                if _mine_on_stage >= 1:
                    # 已有攻击者 ⇒ 不再出普通角色；但**应援仍可登场**（用户 2026-09-19 补充：
                    # 它不参与攻击，却能把这一列的力量立刻抬起来）。应援只能进后排 ⇒
                    # 后排没空位时本回合就不再出人。
                    # 注意：这里**直接返回**，不走规则 1 —— 规则 1 的最后一道门槛
                    # `_back_value > back_min_value` 对"空列应援"过不去（实测应援 0 次登场）。
                    _back_open_ft = [x for x in BACK_STAGE if p.stage.get(x) is None]
                    _as_ft = ([c for c in use_chars if self._cx_assist(c)]
                              if _back_open_ft else [])
                    if _as_ft:
                        try:
                            _as_best = max(_as_ft, key=lambda c: self._back_value(c))
                        except Exception:
                            _as_best = _as_ft[0]
                        return ("char", _as_best, _back_open_ft[0])
                    use_chars = []
                elif use_chars:
                    _non_assist_ft = self._front_ok(use_chars)   # 池里只剩应援时返回原池
                    if _non_assist_ft and not all(self._cx_assist(c) for c in _non_assist_ft):
                        _first_best = max(_non_assist_ft,
                                          key=lambda c: self._char_value(c, for_front=True) + self._front_fetch_order_bonus(c)
                                          + self._onplay_order_bonus(c))
                        return ("char", _first_best, CENTER_STAGE[0])
                    # 手牌只有应援 ⇒ 不在这里出，交给规则 1 放到后排
        # 0.4) **手牌里的调度事件优先使用**（用户规格 2026-09-26）：
        #      检索 / 回收 / 抽牌 / 回血型事件（`_resource_event`）先打出去 —— 它不占角色位、
        #      不横置自己，先把这一回合要用的卡调进手牌，再用它们。
        #      （原逻辑把它放在「没有高价值角色可出」之后，用户要求改成优先使用。）
        if getattr(self, "use_dispatch_prio", True):
            try:
                _dev = self._resource_event(
                    p, min_value=self._param("dispatch_min", SC_MAIN))
            except Exception:
                _dev = None
            if _dev is not None:
                return ("event", _dev)
        # 0) 前排空着就没人能攻击——先把最能打的放上去，再谈后排支援。
        #    原逻辑：后排分支排在前排之前，前排空时会先去补后排，
        #    结果整回合无人可攻击（零输出、也不推进卡组消耗）。
        front_cnt0 = sum(1 for pos in CENTER_STAGE if p.stage[pos] is not None)
        _center_open0 = [pos for pos in CENTER_STAGE if p.stage[pos] is None]
        first_turn0 = self.view.is_first_turn and self.view.is_my_turn
        # 用户规格（2026-09-19，选 A）：**前排只要还有空位就先出前排**。
        # 原来这里的条件是 `front_cnt0 == 0`（整排全空）⇒ 前排还有 1 人时不生效，于是紧接着
        # 的规则 1（后排放置）先把 `_act`/`_brain`/`_assist` 档的卡放后排，前排空位留空。
        # 量化（probe_placement_front_vs_back，20 局）：出牌 18% 是「前排仍有空位却放后排」，
        # 占后排出牌的 97%；其中 49 次前排空位对面也空（白丢一次直击）。
        # `_front_ok` 仍把应援挡在前排之外 ⇒ 手牌只剩应援时照旧走后排规则。
        _front_gate = (front_cnt0 == 0) if not getattr(self, "use_front_open_first", True) \
            else bool(_center_open0)
        if (getattr(self, "use_front_first", True)
                and _front_gate and use_chars and not first_turn0):
            _fo = self._front_ok(use_chars)
            if _fo:
                best = max(_fo, key=lambda c: self._char_value(c, for_front=True) + self._front_fetch_order_bonus(c)
                           + self._onplay_order_bonus(c)
                           + self._onplay_hand_cost_first_bonus(c)
                           + self._combo_climax_in_hand_bonus(c))
                _pos0 = CENTER_STAGE[0] if front_cnt0 == 0 else _center_open0[0]
                # 与规则 2 一致：配置了「前列中央」优先级的卡尽量占中央；
                # 另外（用户规格 2026-09-26）**拥有正在生效的前列中央型效果**的角色也优先中央。
                if (self._prio(best, "center") >= 5 or self._card_wants_center(best)) \
                        and 1 in _center_open0 and _pos0 != 1:
                    _pos0 = 1
                return ("char", best, _pos0)
        # 1) 后排放置（用户规格 2026-09-26）：
        #      · 优先级 **高潮联动 > 集中 > 应援**（严格分档取最高非空档）；
        #      · **不放第二张应援**（后排已有应援时，应援卡不再进候选）；
        #      · **集中卡本回合不用就不提前拍后排**（除非同一张卡另有需要在后排的效果：
        #        应援 / 后排型联动）—— 判据见 `_brainstorm_back_ok`。
        back_open = [pos for pos in BACK_STAGE if p.stage[pos] is None]
        if back_open and use_chars:
            back_occupied = [p.stage[pos] for pos in BACK_STAGE if p.stage[pos] is not None]
            _ordered = bool(getattr(self, "use_backrow_order", True))
            _hold = bool(getattr(self, "use_brainstorm_hold", True))
            _n_assist_back = sum(1 for c in back_occupied if self._cx_assist(c))
            # 应援优选（用户 2026-09-26 第三次）：「后排如果已经有应援了，那就对比应援的等级，
            # 等级高的优先」⇒ 后排已有应援时，只有候选**更强**（`_assist_rank`：助益 → 卡面等级）
            # 才允许再放；否则该应援卡从**每一档**里去掉（`CSM/S96-009` 这种「应援+集中」
            # 否则会从「集中」档绕过去）。
            _best_assist_back = self._backrow_best_assist() if _ordered else None
            _block_assist = _ordered and _best_assist_back is not None
            def _ok(c):
                if not _block_assist:
                    return True
                try:
                    if not self._cx_assist(c):
                        return True
                except Exception:
                    return True
                try:
                    return self._assist_rank(c) > self._assist_rank(_best_assist_back)
                except Exception:
                    return False
            # 用户规格①：cost 要送高潮的联动，后排只放一张（第二张的联动打不出来）
            _climax_combo_used = bool(getattr(self, "use_climax_combo_one", True)) \
                and self._climax_cost_combo_in_back() >= 1

            def _ok2(c):
                if not _ok(c):
                    return False
                if _climax_combo_used:
                    try:
                        if self._combo_cost_uses_climax(c):
                            return False
                    except Exception:
                        pass
                return True

            _combo = [c for c in use_chars if self._is_back_combo(c) and _ok2(c)]
            _brain = [c for c in use_chars
                      if self._is_brainstorm(c) and self._brainstorm_back_ok(c) and _ok(c)]
            _assist = [c for c in use_chars if self._cx_assist(c)]
            if _block_assist:
                _assist = []                       # 后排不放第二张应援
            # 集中卡若「本回合不用、也没别的后排效果」，既不进 _brain 候选，
            # 也不该靠「铺满后排」的兜底混进去（`_hold=False` 时回到旧行为）
            # **后排只放后排型**（用户 2026-09-26 第三次）：普通角色（如只给自己加攻的 UMP9）
            # 不再靠兜底占后排 —— 它们走前排规则。开关 `use_backrow_type_only`。
            _type_only = bool(getattr(self, "use_backrow_type_only", True))
            _act = [c for c in use_chars if _ok2(c) and self._is_act_support(c)
                    and not self._is_brainstorm(c) and not self._cx_assist(c)]
            _plain = [] if _type_only else [c for c in use_chars
                                            if _ok2(c) and ((not _hold)
                                                            or (not self._is_brainstorm(c))
                                                            or self._brainstorm_back_ok(c))]
            # 分档全空时**不占后排**（继续走后面的规则）——旧代码这里会退回 `max(use_chars)`，
            # 于是「本回合用不了的集中卡」（规则①要挡的）又被塞进后排。
            _place = None
            if _ordered:
                for _pool in (_combo, _brain, _assist, _act, _plain):
                    if _pool:
                        _place = max(_pool, key=lambda c: self._back_value(c)
                                     + self._onplay_order_bonus(c))
                        break
                best = _place
            else:
                best = max(use_chars, key=lambda c: self._back_value(c))
            # 「场上不足 2 张就无条件铺后排」这条兜底不能给重复的同类卡用：
            # 否则第二张集中会绕过评分直接进后排（实测残留 16% 的回合后排有两张，
            # 全都来自这个兜底）。重复的同类必须凭 _back_value 过门槛。
            _dup = 0.0
            try:
                _dup = float(self._duplicate_penalty(best, self.view))
            except Exception:
                _dup = 0.0
            # 「手里实在没别的后排可放」时宁可不放第二张同类，除非手牌溢出要泄牌。
            try:
                _overflow = int(self.view.my_hand_count) >= 7
            except Exception:
                _overflow = False
            # 注：这里原先写 len(p.stage) < 2 —— 但 p.stage 是**定长 dict（5 个键）**，
            # 那个条件恒为假 ⇒ 注释里「场上不足 2 张就无条件铺后排」的兜底从来没生效过。
            # 改成数**实际在场的角色数**（2026-09-26 修）。
            _n_stage = sum(1 for _sp in ALL_STAGE if p.stage.get(_sp) is not None)
            if best is not None \
                    and (self._back_value(best) > self._param("back_min_value", SC_MAIN)
                         or (_n_stage < 2 and (_dup <= 0 or _overflow))):
                return ("char", best, back_open[0])
        # 1.5) 后排型联动人保护：联动效果不要求在前排触发（如 StartAttackPhase /
        #      StartMyEncorePhase 型的姫野/M4A1），且攻击力比同位对面小（放前排
        #      会被倒）→ 优先放后排保护，高潮照常开（后排联动人仍算场上联动人）
        if back_open and use_chars:
            protected = [c for c in use_chars
                         if self._is_back_combo(c) and self._front_unsafe(c)
                         and not (getattr(self, "use_climax_combo_one", True)
                                  and self._climax_cost_combo_in_back() >= 1
                                  and self._combo_cost_uses_climax(c))]
            # 后排保护也要给「重复同名集中」让路：这个联动只能发动一次，第二张放
            # 后排没有任何额外收益（用户策略：In a Break 放两张完全没意义）。
            # 手牌溢出（>= 7）时例外——那是为了泄牌。
            # 滤掉后如果一张都不剩，就把它从 use_chars 里摘掉（否则后面的
            # fill center stage 会把它塞上前排送死）。
            if protected and getattr(self, "dup_back_gate", True) \
                    and int(getattr(self.view, "my_hand_count", 0) or 0) < 7:
                _keep = []
                for _c in protected:
                    try:
                        if self._duplicate_penalty(_c, self.view) > 0:
                            continue
                    except Exception:
                        pass
                    _keep.append(_c)
                if _keep:
                    protected = _keep
                else:
                    use_chars = [c for c in use_chars if c not in protected]
                    protected = []
            if protected:
                best = max(protected, key=lambda c: self._char_value(c))
                return ("char", best, back_open[0])
        # 2) fill center stage
        center_open = [pos for pos in CENTER_STAGE if p.stage[pos] is None]
        first_turn = self.view.is_first_turn and self.view.is_my_turn
        front_cnt = sum(1 for pos in CENTER_STAGE if p.stage[pos] is not None)
        # 开关：旧分支也按「对位能不能打赢」选位（A/B 用：区分「对位判断」与
        # 「枚举架构」哪个带来了收益）。
        if getattr(self, "use_beat", False) and not (first_turn and front_cnt == 0):
            _b = self._pick_beat_char(use_chars, center_open, first_turn)
            if _b is not None:
                return _b
        # 先手第一回合只能攻击 1 次：只放 1 个前排角色，避免浪费手牌；
        # 但必须确保至少 1 个前排（否则只放后排导致无人攻击）
        if first_turn and front_cnt == 0 and use_chars:
            best = max(self._front_ok(use_chars),
                       key=lambda c: self._char_value(c, for_front=True) + self._front_fetch_order_bonus(c)
                       + self._onplay_order_bonus(c))
            return ("char", best, CENTER_STAGE[0])
        if first_turn and front_cnt >= 1:
            center_open = []
        # 配置：填满前排（0 = 只在前排为空时出人）
        if not self._param("front_fill", SC_MAIN) and front_cnt >= 1:
            center_open = []
        if center_open and use_chars:
            # 有可出角色就填满前排（不设价值阈值：有攻击者总比空位好）；
            # 配置了"放置前排"优先级的卡优先上前排
            pool = [c for c in use_chars
                    if self._char_value(c) >= self._param("play_min_value", SC_MAIN)]
            # 应援上前排 ⇒ 它的加值整场消失（引擎里只对「其正前方」生效）。
            # 用户 2026-09-26 实测：手牌有别的 0 级、后排还空着，却拿 ST AR-15 上前排。
            # ⇒ **有替代时**应援不进前排候选；手牌只剩应援时才让它上（不阻断出牌）。
            pool = self._front_ok(pool)
            if pool:
                best = max(pool,
                           key=lambda c: self._char_value(c, for_front=True) + self._front_fetch_order_bonus(c)
                           + self._prio(c, "front")
                           + self._phase_prio(c, "main")
                           + self._onplay_order_bonus(c))
                pos = center_open[0]
                # 配置了"前列中央"优先级的卡优先放前排中央格（C1）
                if self._prio(best, "center") >= 5 and 1 in center_open and pos != 1:
                    pos = 1
                return ("char", best, pos)
        # 2.6) 前排空时：后排角色移到前排（支援/集中型与后排型联动人尽量留在
        #      后排，只有没有其他可攻击角色时才移；优先移非支援/非联动型）
        #
        # **只考虑竖立的角色**（2026-09-26 修）：横置角色本回合不能攻击，搬到前排既打不了人、
        # 又把自己暴露出去；而 WS 里横置角色本来就不能被正面攻击 ⇒ 它待在后排不承担防守功能，
        # 搬过去没有任何收益。更关键的是：主阶段末的 `_repose_move()` 会把**横置前排**移回
        # 后排，两条规则互相踢 ⇒ 实测"一个横置角色 + 手牌打不出来"时来回换位 40 次
        # （`tools/_diag_repose_loop.py` 可复现）。
        if front_cnt == 0 and self._back_to_front_allowed(use_chars):
            candidates = [(pos, p.stage[pos]) for pos in BACK_STAGE
                          if p.stage[pos] is not None
                          and str(getattr(p.stage[pos], "state", "")) == "stand"]
            if candidates:
                movable = [pc for pc in candidates
                           if not self._is_support(pc[1]) and not self._is_back_combo(pc[1])]
                if not movable:
                    movable = [pc for pc in candidates if not self._is_support(pc[1])]
                if not movable:
                    movable = candidates   # 全是支援/联动型也移（否则无人攻击）
                frm, _ = movable[0]
                return ("move", frm, CENTER_STAGE[0])
        # 2.7) 前排还有空位时：把后排**竖立、能打**的角色补进空位（用户报告：
        #      「前排被移到后排之后就不会再推到前排攻击」）。
        #      原逻辑只在**整个前排为空**时才从后排搬人（2.6），于是"前排 2 人 + 1 空位 +
        #      后排站着能打的人"这种局面永远不补位 —— 实测占 csm 20 局 57/246 个主阶段
        #      （23%）、jp 26/279（9%），且换位开/关几乎一样（53 → 57）⇒ 不是换位造成的。
        #      只搬**非应援 / 非后排型联动**的角色：应援与集中放前排会浪费起动能力与收益。
        if getattr(self, "use_front_lane_fill", True) and front_cnt < 3 \
                and self._back_to_front_allowed(use_chars):
            try:
                _vacant = [pos for pos in CENTER_STAGE if p.stage[pos] is None]
                _cands = []
                for _bp in BACK_STAGE:
                    _bc = p.stage[_bp]
                    if _bc is None:
                        continue
                    if str(getattr(_bc, "state", "")) != "stand":
                        continue
                    if self._is_support(_bc) or self._is_back_combo(_bc):
                        continue
                    _cands.append((_bp, _bc))
                if _vacant and _cands:
                    _thr = float(self._param("front_lane_min", SC_MAIN) or 0) / 100.0
                    _best = None
                    for _to in _vacant:
                        for _bp, _bc in _cands:
                            _s = self._beat_value(_bc, _to, self.view)
                            if self.view.facing(_to) is None:
                                _s += 1.0        # 空对位 ⇒ 直击，伤害照发
                            if _s > _thr and (_best is None or _s > _best[0]):
                                _best = (_s, _bp, _to)
                    if _best is not None:
                        return ("move", _best[1], _best[2])
            except Exception:
                pass
        # 2.4) **溢出的斩杀联动人优先去空位**（含后排），不去覆盖替换前排大件
        #      （用户规格 2026-09-26 选 B：第三张 029 不该把场上的 074(10000) 换掉，
        #      位置 3 当时空着；后排的斩杀人后续会被 `_front_attack_align_move` 换到前排）。
        if getattr(self, "use_kill_spare_backrow", True) and not center_open \
                and back_open:
            _spare = [c for c in use_chars if self._is_kill_combo(c)]
            if _spare:
                _sp = max(_spare, key=lambda c: self._char_value(c))
                return ("char", _sp, back_open[0])
        # 2.45) 舞台已满时，**潮已就位的斩杀人按计划覆盖最不重要的前排**（用户 2026-09-26）。
        #   候选必须从**手牌独立重算**：舞台满时 AI 会先尝试把新角色打到已占位置、被引擎拒绝，
        #   那张卡就会被 `_rejected_card` 永久记下，而 `use_chars`（line ~5190）会把它过滤掉 ⇒
        #   写在这里之前的话，覆盖通道永远看不到它（实测：029 从未被覆盖上场）。
        if getattr(self, "use_kill_cover_when_full", True) and not center_open:
            try:
                _cand = [c for c in p.hand
                         if getattr(c.card, "is_character", False)
                         and not getattr(c.card, "is_climax", False)
                         and len(p.stock) >= c.card.cost
                         and (c.card.level == 0 or p.has_color(c.card.color))
                         and self._effective_level(c) <= p.level_number]
                _fr = [(pos, p.stage[pos]) for pos in CENTER_STAGE
                       if p.stage.get(pos) is not None]
                _kills = [c for c in self._front_ok(_cand)
                          if self._is_kill_combo(c) and self._kill_person_climax_ready(c)]
                if _fr and _kills:
                    _k = max(_kills, key=lambda c: self._char_value(c, for_front=True) + self._front_fetch_order_bonus(c))
                    _wp, _wc = min(
                        _fr,
                        key=lambda pc: (self._cover_target_key(pc[1])
                                        if getattr(self, "use_plan_cover_target", True)
                                        else self._score_power(pc[1], True)))
                    if any(self._score_power(_k, True) > self._score_power(x, True)
                           for _pos, x in _fr):
                        return ("char", _k, _wp)
            except Exception:
                pass
        # 2.5) 场上已满时，用更强的高等级卡覆盖替换弱角色
        if not center_open and use_chars:
            better = self._front_ok([c for c in use_chars if c.card.level >= 1])
            if better:
                center_chars = [(pos, p.stage[pos]) for pos in CENTER_STAGE if p.stage[pos] is not None]
                if center_chars:
                    # 用户规格（2026-09-26）：覆盖目标按**计划**选（要打三路联动时，
                    #   非联动的那张才最不重要），不再按卡面价值挑「最弱」。
                    if getattr(self, "use_plan_cover_target", True):
                        weak_pos, weak_ci = min(
                            center_chars, key=lambda pc: self._cover_target_key(pc[1]))
                    else:
                        weak_pos, weak_ci = min(
                            center_chars, key=lambda pc: self._char_value(pc[1]))
                    # 按「覆盖收益」而不是卡面价值挑新人：先选人再评分的话，
                    # 联动人 / 带登场效果的卡永远选不上，那两项加分就是死代码。
                    _best, _gain = None, -1e9
                    for _c in better:
                        _g = self._cover_value(weak_ci, _c, self.view)
                        if _g > _gain:
                            _best, _gain = _c, _g
                    if _best is not None \
                            and _gain > self._param("cover_gain", SC_MAIN):
                        return ("char", _best, weak_pos)
        # 3) use act abilities
        # 模拟路径（+simact）：起能力之间**不互斥**，所以逐个试算、取最值的那个；
        # 全部低于阈值时一个都不用。下面那段手工路径保持原样，两者互不影响。
        if getattr(self, "use_sim_act", False):
            _sim_act = self._pick_act_sim(p)
            if _sim_act is not None:
                return _sim_act
        # 3) 效果层：**调度事件与起动能力同等**（用户 2026-09-26 修正）。
        #    原先两头错位：规则 0.4 让调度事件插队到所有出人规则之前（`use_dispatch_prio`，
        #    现已默认关），而分支 4 又把它排在最后。现在在这一层用**同一把尺**
        #    （`_effect_value`）把「能打的调度事件」与「场上值得起的起动能力」一起比较，
        #    取价值更高者。开关 `use_event_with_acts`；消融 `+noeventwithacts` 回到旧顺序。
        if getattr(self, "use_event_with_acts", True):
            _bv, _bkind, _bpl = None, None, None
            try:
                _ce = self._resource_event(p, min_value=self._param("dispatch_min", SC_MAIN))
            except Exception:
                _ce = None
            if _ce is not None:
                _bv, _bkind, _bpl = self._event_effect_value(_ce), "event", _ce
            for _ci in p.all_stage_chars():
                for _idx, _ab in enumerate(act_abilities_of(_ci)):
                    if self._rejected_act(_ci, _idx):
                        continue
                    try:
                        if not self._act_worth(_ci, _ab):
                            continue
                    except Exception:
                        continue
                    if not self._kill_reserve_ok(_ab):
                        continue
                    try:
                        _v = float(self._effect_value(_ci, _ab, self.view))
                    except Exception:
                        continue
                    if _bv is None or _v > _bv:
                        _bv, _bkind, _bpl = _v, "act", (_ci, _idx)
            if _bkind == "event":
                return ("event", _bpl)
            if _bkind == "act":
                _ac, _ai = _bpl
                return ("act", _ac, _ai)
        # 手牌没有高价值可出角色时，优先用调度型手段换牌：

        #   ① 调度型事件（检索/回收/抽牌/回血）—— 不占角色位、不横置自己，比起动能力便宜；
        #   ② 集中 / 检索型起动能力。
        # 注意它们**不增加手牌**（自己占 1 张、换回 1 张，净 0，还要付 cost），
        # 收益在把「用完即走的事件」换成「能上场的角色」——即可出性结构。
        # 此前只有 ②，而事件排在分支 4（最后），只要有角色能出就永远轮不到它。
        if not any(self._char_value(c) > 100 for c in use_chars):
            _res_ev = self._resource_event(p)
            if _res_ev is not None:
                return ("event", _res_ev)
            for ci in p.all_stage_chars():
                for idx, ab in enumerate(act_abilities_of(ci)):
                    if self._rejected_act(ci, idx):
                        continue
                    if self._act_worth(ci, ab) and (self._is_brainstorm(ci)
                                                    or any(st.op.startswith("Search") for st in ab.body)):
                        return ("act", ci, idx)
        for ci in p.all_stage_chars():
            acts = act_abilities_of(ci)
            for idx, ab in enumerate(acts):
                if self._rejected_act(ci, idx):
                    continue
                if self._act_worth(ci, ab):
                    return ("act", ci, idx)
        # 3.5) 换位 —— 模拟路径（+simmove）：试算每个前排对调，取 ΔV 最大。
        # 手工路径只看「对位压制数量」，模拟能一并看到被反打、支援落点、后续展开。
        if getattr(self, "use_sim_move", False) \
                and int(getattr(self, "_repose_moves", 0)) < self._repose_max():
            # 换位熔断：试算换位与末段换位**共用**同一配额（`repose_max_moves`，默认 6）。
            # 实测（`tools/probe_sim_effect.py`，6 局）：不加熔断时换位动作从 221 涨到 **1942**，
            # 而 char 231→201、act 79→67 —— 试算的 ΔV 对「前排内部对调」有系统性正偏
            # （§8.3b 记过同类 tie-break 伪影），于是把主阶段 40 步刷满换位、挤掉出牌。
            _sim_mv = self._pick_move_sim(p)
            if _sim_mv is not None:
                self._repose_moves = int(getattr(self, "_repose_moves", 0)) + 1
                return _sim_mv
        # 3.5) 换位优化：评估对位 power（含加攻效果），交换自己前排角色
        #      尽量让攻击者面对能击倒的对手
        #
        # 两道护栏（用户日志 2026-09-19 的换位振荡）：
        # ① 同一主阶段内**同一对位置只交换一次**（`use_swap_pair_once`）——
        #    `_lane_power` 不重算「别人给的应援」，而引擎在交换后会重算 ⇒ 评估每次都
        #    "发现"还能涨 500 margin，把 40 步上限烧光（实测 38 次同一对）；
        # ② 这条路径与试算换位**共用** `_repose_moves` 熔断配额。
        if int(getattr(self, "_repose_moves", 0)) < self._repose_max():
            swap = self._optimize_front_swap(
                skip_pairs=(getattr(self, "_swap_pairs", None)
                            if getattr(self, "use_swap_pair_once", True) else None))
            if swap is not None:
                if getattr(self, "use_swap_pair_once", True):
                    self._note_swap_pair(swap[0], swap[1])
                self._repose_moves = int(getattr(self, "_repose_moves", 0)) + 1
                return ("move", swap[0], swap[1])
        # 4) play events —— 模拟路径（+simevt）：逐个试算取最优，全低则不打。
        # 下面那段手工路径（`_event_value`）保持原样，两者互不影响。
        if getattr(self, "use_sim_event", False):
            _sim_ev = self._pick_event_sim(p)
            if _sim_ev is not None:
                return _sim_ev
        # 4) play events
        hand_events = [c for c in p.hand if c.card.is_event and p.can_play_card(c)
                       and not self._rejected_card(c) and not self._event_blocked(c)
                       and len(p.stock) >= c.card.cost]
        if hand_events:
            best = max(hand_events, key=lambda c: self._event_value(c)
                       + self._phase_prio(c, "main"))
            if self._event_value(best) > self._param("event_min_value", SC_MAIN):
                return ("event", best)
        return None

    # ------------------------------------------------------------------ climax phase
    # 高潮卡的触发图标（各池命名不同，见 `ws/card.py::TRIGGER_MAP` 与 jp 解析产物）：
    #   `doublesoul` / raw `DoubleSoul` = 双魂；`standby` = 能从休息室登场「≤ 我的等级+1」。
    # 实测：csm 池 15 张潮的 `card.soul` 全是 1，"双魂"只写在 raw `trigger_icons`；
    #       jp 池 `card.soul` 全是 0，"双魂"写在归一化 `triggers` 的 `doublesoul`。
    _CX_DOUBLE_SOUL = ("doublesoul",)
    _CX_STANDBY_ICONS = ("standby",)
    _SOUL_OPS = ("GainSoul", "SoulIncrease", "ExtraSoul", "AddSoul")

    def _cx_icons(self, climax) -> set:
        """这张潮的全部触发图标（归一化 + raw，都小写）。"""
        base = getattr(climax, "card", climax)
        out = set()
        for attr in ("triggers", "trigger_icons"):
            for t in (getattr(base, attr, None) or []):
                out.add(str(t).strip().lower())
        return out

    def _cx_is_double_soul(self, climax) -> bool:
        """双魂高潮卡（`card.soul >= 2`，或 `DoubleSoul` / `doublesoul` 图标）。"""
        base = getattr(climax, "card", climax)
        if int(getattr(base, "soul", 0) or 0) >= 2:
            return True
        return bool(self._cx_icons(climax) & set(self._CX_DOUBLE_SOUL))

    def _cx_self_ops(self, climax):
        """潮卡**自身能力**里的 `(op, args)` 列表 —— 开潮自效果（放上高潮区时发动）。

        用户纠正：规则④说的「开潮可以抽卡 / 从休息室回收」是**这张潮自己的效果**，
        不是触发图标 ⇒ 必须看 abilities 的 body。
        """
        try:
            from .effects import _normalize_op
        except Exception:
            def _normalize_op(x):
                return x
        out = []
        for ab in (getattr(getattr(climax, "card", climax), "abilities", None) or []):
            stack = list(getattr(ab, "body", None) or [])
            while stack:
                st = stack.pop()
                out.append((_normalize_op(str(getattr(st, "op", "") or "")),
                            [str(x) for x in (getattr(st, "args", None) or [])]))
                stack.extend(getattr(st, "children", None) or [])
        return out

    def _cx_self_neutral(self, climax) -> bool:
        """开潮自效果是否「抽卡 / 从休息室回收」⇒ 这张潮本身不亏手牌（用户规则④）。

        实测形态：
          * `DrawCard` —— 抽卡；
          * `SearchLocationForTargets ['WaitingRoom', …]` / `Salvage` / `SearchWaitingRoom*`
            且把牌移到**手牌**（`MoveCard ['Hand']`）。
        用户第二次纠正：「**回收特指手牌不是费用**」⇒ 往费用区的不算 ——
        `CSM/S96-100` 是 `MoveCard ['Stock']`（WR→费用区），**不**满足本条。
        同时也**排除** standby 的「从休息室登场到舞台」（`PlaceOnStage`）—— 那是规则③。
        """
        ops = self._cx_self_ops(climax)
        names = [o for o, _a in ops]
        if "DrawCard" in names:
            return True
        if "PlaceOnStage" in names:
            return False
        wr = any(o in ("Salvage", "SearchWaitingRoom", "SearchWaitingRoomForTarget")
                 or (o == "SearchLocationForTargets"
                     and any("waiting" in x.lower() or "休" in x for x in a))
                 for o, a in ops)
        if not wr:
            return False
        # 落点只认**手牌**（用户：「回收特指手牌不是费用」）
        return any(o in ("MoveCard", "MoveCards") and a
                   and a[0].strip().lower() in ("hand", "手牌", "手札")
                   for o, a in ops)

    def _cx_places_from_wr(self, climax) -> bool:
        """开潮自效果是否「从休息室把角色登场到舞台」（standby 型，用户规则③）。"""
        ops = self._cx_self_ops(climax)
        names = [o for o, _a in ops]
        if "PlaceOnStage" not in names:
            return False
        return any(o in ("SearchLocationForTargets", "SearchWaitingRoom",
                         "SearchWaitingRoomForTarget", "Salvage")
                   and (not a or any("waiting" in x.lower() or "休" in x for x in a)
                        or o != "SearchLocationForTargets")
                   for o, a in ops)

    def _body_has_ops(self, steps, ops) -> bool:
        """能力体（递归）里是否含指定算子。"""
        stack = list(steps or [])
        while stack:
            st = stack.pop()
            if str(getattr(st, "op", "") or "") in ops:
                return True
            stack.extend(getattr(st, "children", None) or [])
        return False

    def _climax_is_soul_combo(self, climax) -> bool:
        """这张潮配套的联动是不是**加魂型**斩杀（GainSoul 系，而不是燃烧系）。

        用户规格：「斩杀联动潮如果是加魂的类型，可以在对方压缩率极低的情况下开，否则必须
        对应联动人」⇒ 先分清斩杀联动靠加魂还是靠 Burn 打伤害。
        """
        base = getattr(climax, "card", climax)
        names = self._climax_aliases(base)
        pool = list(self.view.my_chars) + list(self.view.my_hand)
        try:
            pool += list(self.view.cards_of("deck"))
        except Exception:
            pass
        for ci in pool:
            cnames = self._combo_climax_names(ci)
            if not cnames or not any(n in cnames for n in names):
                continue
            for ab in (getattr(ci.card, "abilities", None) or []):
                if self._body_has_ops(getattr(ab, "body", None), self._SOUL_OPS):
                    return True
        return False

    def _standby_wr_ok(self) -> bool:
        """standby 潮该不该开：看休息室里有没有**值得拉出来**的角色。

        用户：「standby 效果能从休息室登场最大等于玩家等级+1 的等级的角色卡，需要按休息室
        角色质量来开（比如说常用的跨级角色，**后面再讨论**）」⇒ 引擎侧对应
        `SetXValue MyLevel` + `AddToXValue 1`（`CSM/S96-078` 实测），所以门槛就是
        「等级 ≤ 我的等级+1」。这里先落**保守占位**：该等级段里休息室最好的角色卡面价值
        ≥ `climax_standby_min` 才开；以后讨论细则时改这里。
        """
        try:
            lv = int(self.player.level_number or 0)
            best = 0.0
            for ci in list(getattr(self.player, "waiting_room", None) or []):
                card = getattr(ci, "card", None)
                if not getattr(card, "is_character", False):
                    continue
                if int(getattr(card, "level", 0) or 0) > lv + 1:
                    continue
                try:
                    best = max(best, float(self._char_value(ci)))
                except Exception:
                    best = max(best, 1.0)
            return best >= float(self._param("climax_standby_min", SC_CLIMAX) or 0)
        except Exception:
            return False

    def _climax_open_without_partner(self, climax) -> bool:
        """**场上没有对应联动人**时这张潮能不能开（用户规格的准入白名单）。

        用户 2026-09-26：
          ① 资源型联动潮 —— 只有对应联动人才开 ⇒ 一律 False；
          ② 斩杀联动潮 —— **加魂型**在「对方压缩率极低」时可开；非加魂的（燃烧型等）仍须联动人；
          ③ standby 潮 —— 自效果从休息室登场 ≤ 我的等级+1 的角色 ⇒ 按休息室角色质量开；
          ④ 双魂 + **开潮自效果**能抽卡 / 从休息室回收（不亏手牌）⇒ 前排 ≥
             `climax_neutral_front` 人时可以接受。
        不在以上四条的一律不开 —— 这正是 `climax_min_value=0` 放开的那一大片
        （实测 20 局里 21.8% 的开潮属于「场上完全没有联动人」）。
        """
        if not getattr(self, "use_climax_gate", True):
            return True                      # 消融：回到「只看门槛」的旧行为
        try:
            kind = self._climax_kind(climax)
        except Exception:
            kind = ""
        if kind == "res":
            return False
        icons = self._cx_icons(climax)
        if (icons & set(self._CX_STANDBY_ICONS)) and self._cx_places_from_wr(climax):
            if self._standby_wr_ok():
                return True
        if self._cx_is_double_soul(climax) and self._cx_self_neutral(climax):
            try:
                n_front = sum(1 for x in list(self.view.my_front) if x is not None)
            except Exception:
                n_front = 0
            if n_front >= int(self._param("climax_neutral_front", SC_CLIMAX) or 2):
                return True
        if kind == "kill" and self._climax_is_soul_combo(climax):
            try:
                comp = float(self.view.compression(False)) * 100.0
            except Exception:
                comp = 100.0
            if comp <= float(self._param("climax_open_opp_comp", SC_CLIMAX) or 0):
                return True
        return False

    def _climax_partner_can_attack(self, climax) -> bool:
        """这张潮对应的联动人**本回合能攻击**吗（在前排且站立；用户 2026-09-19）。

        检查 `CSM/S96-029` 时实测：029（前排攻击手）的潮与 086（在后排打不了）的潮
        `_climax_value` 并列 200.0，`max` 按手牌顺序取第一个 ⇒ 2/33 次开到后者的潮。
        攻击型联动人的潮才有联动收益，所以并列时先看"对应的联动人能不能打"。

        判据只看**引擎状态**（`player.stage` + `CENTER_STAGE` + `state == "stand"`），
        不依赖 `view` 缓存；攻击过的角色会变 rest ⇒ 自动排除。
        """
        try:
            names = set(self._climax_aliases(getattr(climax, "card", climax)) or [])
            if not names:
                return False
            for pos in CENTER_STAGE:
                ci = (getattr(self.player, "stage", None) or {}).get(pos)
                if ci is None or str(getattr(ci, "state", "")) != "stand":
                    continue
                try:
                    if not self._has_combo_ability(ci):
                        continue
                    if names & set(self._combo_climax_names(ci) or []):
                        return True
                except Exception:
                    continue
        except Exception:
            pass
        return False

    def do_climax_phase(self, game: Game, player: PlayerState):
        self._check_pause()
        self.game = game
        self.player = player
        trigger_auto(game, player, "StartClimaxPhase", controller=self)
        # 颜色条件不满足的高潮卡不可使用（等级区或时钟区有同色卡）
        climaxes = [c for c in player.hand
                    if c.card.is_climax and player.can_play_card(c)]
        if not climaxes or player.stage_count() == 0:
            return
        # 优先：场上有联动人（效果指定了具体高潮名）且手牌有对应潮 → 必开对应潮
        matched = [c for c in climaxes if self._climax_matches_field(c)]
        if matched:
            # 用户规格（2026-09-19）：并列时**优先开「对应联动人在前排且站立」的那张潮** ——
            # `_climax_value` 并列（实测 051 与 100 都是 200.0）时 `max` 会取手牌顺序靠前的
            # 那张，可能开到"联动人在后排、本回合打不了"的潮（实测 2/33 次）。
            best = max(matched, key=lambda c: (
                1 if (getattr(self, "use_climax_partner_priority", True)
                      and self._climax_partner_can_attack(c)) else 0,
                self._climax_value(c) + self._phase_prio(c, "climax")))
            # 联动潮默认必开；只有用户显式调过门槛时才用门槛拦截
            thr = self._param("climax_min_value", SC_CLIMAX)
            if thr != PARAMS["climax_min_value"].default \
                    and self._climax_value(best) < thr:
                return
        else:
            # 场上没有联动人指定任何潮 ⇒ 走**准入白名单**（用户 2026-09-26）：
            # 资源型联动潮不开；加魂型斩杀潮只在对方压缩率极低时开；standby 按休息室质量；
            # 双魂 + 开潮自效果能抽卡/回收的潮在前排 ≥N 人时可接受。其余一律不开。
            # （在那之前 `climax_min_value` 默认 0 + 非匹配潮 50 分 ⇒ 等于「有角色就开」。）
            allowed = [c for c in climaxes if self._climax_open_without_partner(c)]
            if not allowed:
                return
            best = max(allowed, key=lambda c: self._climax_value(c)
                       + self._phase_prio(c, "climax"))
            if self._climax_value(best) < self._param("climax_min_value", SC_CLIMAX):
                return
        game.move_to(best, "climaxarea")
        # 用户 2026-09-26：潮卡进入高潮区的那一刻，连续效果（051「覚悟の抜刀」
        # 的 cont:GiveAll = 全角色 +1000/+1魂）必须立刻生效 —— 它只写
        # `cont_power/cont_soul`，只有 refresh_continuous 会重算。此前开潮不刷新，
        # 高潮阶段到宣言攻击之间前排 `ci.soul` 仍是卡面值（界面「放了潮不加魂」），
        # 直到 declare_attack 的刷新才补上 ⇒ 中间所有读数都是陈旧值。
        if getattr(self, "use_climax_cont_refresh", True):
            refresh_continuous(player)
            refresh_continuous(game.other(player))
        game.log(f"[高潮] {player.name} 将 {best.card.name} 放入高潮区")
        trigger_auto(game, player, "OnClimaxPlay", source=best,
                     extra={"target": best}, controller=self,
                     include_memory=True)   # 记忆区能力（如 IDW）
        self._maybe_slow()

    # ------------------------------------------------------------------ attack phase
    def _opp_damage_value(self, ci, opp) -> float:
        """这一次攻击对对手造成的伤害价值多少（《基础策略》一·六 / 四）。

        对手时计区（clock）同时是**血量**和**升级资源**，同一批伤害在不同阶段价值完全不同：
          * 对手等级 3：时计 ≥5 时每点未取消伤害直接致死；≥3 就该积极抢伤害。
          * 对手等级 2：伤害会推他们升级，但也把他们推向败北。时计接近 6 时
            推升级反而帮对手解锁 3 级卡，只给很小的分。
          * 对手等级 0/1：伤害主要是帮对手升级与刷新——中期无斩杀手段时
            不应该无脑打，给小幅负分。
        多刀收益：多个高魂攻击者才能在对手时计 3-4 时一波打死，所以这里不按
        「最后一刀」算，而是看「这一刀能不能出得了」。

        注：刷新惩罚（卡组耗尽强制时计 +1、不可取消）不在这里算——那是
        `compression.refresh_risk` 的活。
        """
        try:
            lvl = int(getattr(opp, "level_number", 0) or 0)
            clk = len(getattr(opp, "clock", None) or [])
        except Exception:
            return 0.0
        soul = int(getattr(ci, "soul", 1) or 1)
        if lvl >= 3:
            if clk >= 5:
                return 260.0 * soul          # 斩杀窗口：每点伤害都是致命的
            if clk >= 3:
                return 120.0 * soul          # 抢血线
            return 40.0 * soul               # 对手刚上 3 级：稳步推进
        if lvl == 2:
            # 时计接近 6 时这波伤害会把对手送升级：升级本身给他解锁能力，
            # 但也是把他推向败北的必经路——小幅正向。
            return 25.0 * soul if clk >= 4 else 10.0 * soul
        if lvl == 1:
            # 1 级：**要尽量打**——攻击次数本身就是收益（伤害 ＋ 触发检查翻出的费用）。
            # 只有 0 级才容许每回合不足 3 次（那时伤害主要是在帮对手升级）。
            return 10.0 * soul
        return -15.0 * soul                    # 0 级：帮他升级，容许少打

    def _pick_move_sim(self, p):
        """用反事实试算选换位（开关：+simmove）。

        手工路径 `_optimize_front_swap` 只数「能让多少个对位形成力量压制」，
        而换位还会改变谁能被对方打倒、后排支援的落点、以及后续展开——
        那些只有把局面走一步才看得到。全部低于阈值时不换（返回 None）。
        """
        from .simulate import simulate_move
        # 换位只改对位关系、局面当场就变了 → steps=0（无需再推进）
        steps = int(getattr(self, "sim_steps_move", 0))
        front = [pos for pos in CENTER_STAGE if p.stage.get(pos) is not None]
        if len(front) < 2:
            return None
        best, best_v = None, None
        for i in front:
            for j in front:
                if i >= j:
                    continue
                v = simulate_move(self, i, j, steps)
                if v is None:
                    continue
                if best_v is None or v > best_v:
                    best, best_v = (i, j), v
        # 门槛：实例属性优先（探针/flag 用），否则读参数表 `sim_move_min`（×100）。
        # 实测（`tools/probe_sim_effect.py`）：门槛 0 时换位试算会用满熔断配额、把出牌挤掉；
        # 2.0 时出牌/起能力回到「关掉试算」的水平，换位只做真有收益的那几次。
        _attr = getattr(self, "sim_move_min", None)
        if _attr is not None:
            _thr = float(_attr)
        else:
            try:
                _thr = float(self._param("sim_move_min", SC_MAIN) or 0) / 100.0
            except Exception:
                _thr = 0.0
        if best is None or best_v < _thr:
            return None
        return ("move", best[0], best[1])

    def _pick_event_sim(self, p):
        """用反事实试算选事件卡（开关：+simevt）：逐个试算 ΔV 取最大，全低则不打。"""
        from .simulate import simulate_event
        # 事件效果同样当场结算 → steps=0
        steps = int(getattr(self, "sim_steps_event", 0))
        best, best_v = None, None
        for i, c in enumerate(p.hand or []):
            if not (getattr(c.card, "is_event", False) and p.can_play_card(c)):
                continue
            v = simulate_event(self, i, steps)
            if v is None:
                continue
            if best_v is None or v > best_v:
                best, best_v = c, v
        if best is None or best_v < float(getattr(self, "sim_event_min", 0.0)):
            return None
        return ("event", best)

    def _pick_act_sim(self, p):
        """用反事实试算在**所有可用的起能力**里选最值得用的一个（开关：+simact）。

        与手工路径的关键区别：手工路径遇到第一个 `_act_worth()` 为真的就返回
        （顺序 = 卡面顺序），而这里是逐个试算、取 ΔV 最大——所以：
          * 「多条效果都能用」时会选真正最值的那条，而不是卡面靠前的那条；
          * 所有候选 ΔV 都低于阈值时**一个都不用**（用户要求的「也可以都不用」）。
        
        能力可能的负面作用（付费用、弃手牌、磨牌库）都已包含在 ΔV 里——
        `simulate_act` 跑的是引擎的真实执行路径，而 `after - before` 会把这些
        资源代价与伤害收益一起体现出来。
        """
        from .simulate import simulate_act
        # 起能力的效果在 `simulate_act` 里**当场结算完**，所以 steps=0（不再推进局面）
        # 就够——省掉的 `_drive` 占单次模拟成本的 85%。
        steps = int(getattr(self, "sim_steps_act", 0))
        best, best_v = None, None
        for ci in p.all_stage_chars():
            try:
                pos = _pos(p, ci)
            except Exception:
                pos = None
            if pos is None:
                continue
            try:
                n_act = len(act_abilities_of(ci))
            except Exception:
                n_act = 0
            for idx in range(n_act):
                v = simulate_act(self, pos, idx, steps)
                if v is None:
                    continue
                if best_v is None or v > best_v:
                    best, best_v = (ci, idx), v
        if best is None or best_v < float(getattr(self, "sim_act_min", 0.0)):
            return None
        return ("act", best[0], best[1])

    def _declare_attack_sim(self, game, player, attackers):
        """用反事实试算选「谁攻击 + 怎么攻击」——**纯模拟路径**，不碰手工评分。

        攻击方式的取舍因此自动包含手工评分里没有的东西：取消机制（soul 越小越
        容易命中）、四类反击读牌、洗牌罚血、以及「打输只有被倒置的代价、伤害照发」。
        `simulate_attack` 自带合法性校验（direct 需对位空、frontal/side 需有对位），
        非法组合返回 None 被跳过；全部非法时返回 None（即这个回合不攻击）。
        """
        from .simulate import simulate_attack
        steps = int(getattr(self, "sim_steps", 1))
        best, best_v = None, None
        for ci in attackers:
            pos = _pos(player, ci)
            if pos is None:
                continue
            for atype in ("frontal", "side", "direct"):
                v = simulate_attack(self, pos, atype, steps)
                if v is None:
                    continue
                if best_v is None or v > best_v:
                    best, best_v = (ci, atype), v
        # 「该不该出手」的门槛：全部候选的 ΔV 都低于阈值时不出手。
        # 手工评分那条路有 `attack_min_power` / directive threshold 干这件事，
        # 模拟路径必须有等价物——不加门槛时实测攻击宣言从 28 次涨到 48 次，
        # 其中一部分是负收益的硬打。阈值用模拟自己的口径（默认 0 = 只打正收益）。
        if best_v is None or best_v < float(getattr(self, "sim_attack_min", 0.0)):
            return None
        return best

    def declare_attack(self, game: Game, player: PlayerState) -> Optional[Tuple[CardInstance, str]]:
        # 纯模拟评分路径（开关：+simatk）。完全绕开下面那段手工评分，互不影响。
        if getattr(self, "use_sim_attack", False):
            self.game = game
            self.player = player
            refresh_continuous(player)
            refresh_continuous(game.other(player))
            _atk = [player.stage[pos] for pos in CENTER_STAGE
                    if player.stage[pos] is not None
                    and player.stage[pos].state == "stand"]
            for _bp in BACK_STAGE:
                _bc = player.stage[_bp]
                if _bc is not None and _bc.state == "stand" \
                        and getattr(_bc, "_backrow_direct_ok", False):
                    _atk.append(_bc)
            if not _atk:
                return None
            return self._declare_attack_sim(game, player, _atk)
        self._check_pause()
        self.game = game
        self.player = player
        opp = game.other(player)
        refresh_continuous(player)
        refresh_continuous(opp)
        attackers = [player.stage[pos] for pos in CENTER_STAGE
                     if player.stage[pos] is not None and player.stage[pos].state == "stand"]
        # 後列直接攻击（BackRowDirectAttack 授予）：后列站立且带标记的卡也可攻击（direct）
        for pos in BACK_STAGE:
            ci = player.stage[pos]
            if ci is not None and ci.state == "stand" \
                    and getattr(ci, "_backrow_direct_ok", False):
                attackers.append(ci)
        if not attackers:
            return None
        best = None
        best_score = -1e9
        aggr = self._param("aggression", SC_ATTACK)             # 配置：全局激进度
        min_power = self._param("attack_min_power", SC_ATTACK)   # 配置：最低出击攻击力

        # 效果伤害参与斩杀判定（AI_EVALUATION.md §12）：
        # 纯灵魂不够、但加上「可支付的效果伤害」就够的窗口里，把出击门槛降到 0——
        # 那些窗口占攻击阶段 2.7%（≈0.65 次/局），放过一次通常就是一局。
        # 只在 B 窗口生效，其他情况一行都不动（对照开关：spec `+noefflethal`）。
        if getattr(self, "eff_lethal", True):
            try:
                from .simulate import _effect_damage as _ed
                _v = self.view
                _need = 7.0 * max(0, 4 - _v.opp_level) - _v.opp_clock_count
                _souls = float(sum(int(getattr(_c, "soul", 0) or 0) for _c in attackers))
                _eff = float(_ed(_v, True) or 0.0)
                if _need > 0 and _souls < _need <= _souls + _eff:
                    min_power = 0
                    self._lethal_eff_used = int(getattr(self, "_lethal_eff_used", 0)) + 1
            except Exception:
                pass
        # 次序约束总开关（默认开）；对照实验用 spec `+noselfharmorder` 关掉。
        _sh_order = bool(getattr(self, "selfharm_order", True))
        # 玩家纠正（`ai_corrections`）：这个局面指纹下被 ❌ 否掉的攻击，跳过
        _veto_atk = self._correction_veto(game, player)
        for _pa in self._correction_prefer(game, player):
            if not _pa or str(_pa[0]) != "attack":
                continue
            for _ci in attackers:
                if str(getattr(getattr(_ci, "card", None), "card_id", "")) != str(_pa[1]):
                    continue
                _pos0 = _pos(player, _ci)
                _foe0 = game.front_facing(player, _pos0)
                _extra0 = str(_pa[2])
                _at0, _, _want_pos = _extra0.partition("@")
                if _want_pos and str(_pos0) != _want_pos:
                    continue          # 指定了位置 ⇒ 必须是**那一张**（同名卡靠位置区分）
                if (_at0 == "direct" and _foe0 is None) or \
                        (_at0 in ("frontal", "side") and _foe0 is not None
                         and (_at0 == "frontal" or _side_attack_ok(_ci, _foe0))):
                    self._maybe_slow()
                    return (_ci, _at0)
                break
        _sh_hold = None      # 被次序约束压住的最高分候选（保底用，见循环末尾）
        for ci in attackers:
            # 用户规格（2026-09-26）：带「其他角色攻击时自己加攻」的卡（如 CSM/S96-011），
            # 若现在打不过对位、但攒够同伴的攻击就能打过 ⇒ 本回合**先让同伴打**。
            if getattr(self, "use_attack_buildup_order", True):
                try:
                    if self._should_delay_buildup(ci, player, game):
                        continue
                except Exception:
                    pass
            if ci.power < min_power:
                continue        # 配置：最低出击攻击力
            pos = _pos(player, ci)
            facing = game.front_facing(player, pos)
            if facing is None:
                atype = "direct"
                score = self._expected_soul(ci.soul) + 1 + self._param("direct_bonus", SC_ATTACK)  # direct attack
            else:
                if ci.power >= facing.power:
                    atype = "frontal"
                    score = self._expected_soul(ci.soul) + self._param("frontal_bonus", SC_ATTACK) \
                        + (200 if ci.power > facing.power else 0)
                    if ci.power > facing.power:
                        # §14.2：击倒的**外部性**——这一列下回合可以直击（魂 +1，且不进战斗、
                        # 吃不到反击），外加对手「其他角色 N 个以上」类条件失效。
                        # 但击倒可能被助太刀推翻：对手库存越多，越可能加力量救下来，
                        # 所以按 (1 − 救回概率) 折算，而不是给一个固定分。
                        _opp_stock = int(getattr(self.view, "opp_stock_count", 0) or 0)
                        _save_p = min(0.8, 0.16 * _opp_stock)
                        _kdb = self._param("kill_direct_bonus", SC_ATTACK)
                        if getattr(self, "no_kill_bonus", False):
                            _kdb = 0.0     # 对照开关 spec `+nokillbonus`
                        score += _kdb * (1.0 - _save_p)
                    # 能击倒且有击倒触发效果（OnReverseOpponent）：优先攻击
                    if ci.power > facing.power and self._has_trigger(ci, "OnReverseOpponent"):
                        # 击倒**时点**的收益（用户 09-15 00:31）：这一拳打倒对方会触发我方的
                        # OnReverseOpponent 效果（拉人/检索/加力量），但同样可能被助太刀救下来，
                        # 所以按 (1 − 救回概率) 折算——这是**差分**项（只有能打倒的候选才有）。
                        _ktb = 0.0 if getattr(self, "legacy_attack_value", False) \
                            else self._param("kill_trigger_bonus", SC_ATTACK)
                        score += _ktb * (1.0 - _save_p)
                    # 击倒拉后效果：有其他前排角色时，不作为第一次攻击
                    # （拉后会打乱阵型/支援布局）
                    if self._is_reverse_pull(ci) and len(attackers) > 1:
                        score -= 100
                else:
                    # 正面打不过：伤害照样结算（伤害步骤只取 attacker.soul，不看胜负），
                    # 被倒置的角色当回合仍在场上、下回合才离场——而它下回合本来就会
                    # 被同一个对位角色打掉，所以「侧击保人」换不到攻击次数，只是把伤害
                    # 从 soul 降成 soul − 对面等级。侧击真正的价值是规避「只在战斗中
                    # 生效」的反击（减 soul / 横置攻击者 / 洗牌型），这一点交给模拟路径
                    # （_attack_plan_options 逐个比较击杀率），手工路径默认不做。
                    # 例外：自身/对面效果禁止侧击时只能正面攻击。
                    _side_dmg = ci.soul - facing.level
                    # 开关优先级：实例属性（selfplay 的 +noside）> 参数表。
                    _swl = getattr(self, "side_when_losing", None)
                    if _swl is None:
                        _swl = self._param("side_when_losing", SC_ATTACK)
                    _side_ok = _side_attack_ok(ci, facing)
                    # 对面 0 级时侧击**不减魂**（伤害 = soul − 0 = soul），而且自己不会
                    # 被 reverse —— 严格优于正面打输，直接优先。用户策略。
                    _free_side = _side_ok and _side_dmg >= ci.soul
                    if _free_side:
                        atype = "side"
                        score = self._expected_soul(ci.soul) + self._param("side_bonus", SC_ATTACK) + 60
                    elif _swl and _side_dmg > 0 and _side_ok:
                        atype = "side"
                        score = _side_dmg + self._param("side_bonus", SC_ATTACK)
                    else:
                        atype = "frontal"
                        score = self._expected_soul(ci.soul) + 100
                        # 我方**倒置时点**的收益（用户 09-15 00:31）：有时**主动吃一次倒置**
                        # 是赚的（被倒置时触发回手/检索/加力量/离场效果），这时打不过也该上。
                        # 必须放在 score 算完之后；没有这类效果就不加，避免鼓励白白送人。
                        if not getattr(self, "legacy_attack_value", False) \
                                and self._has_trigger(ci, "OnReversed"):
                            score += self._param("self_reverse_trigger", SC_ATTACK)
                            self._self_rev_seen = int(getattr(self, "_self_rev_seen", 0)) + 1
            # value of keeping attacker alive
            if atype == "frontal" and ci.power < facing.power:
                score -= self._param("keep_attacker", SC_ATTACK)
            # 伤害价值：**小幅直加**（260/120/40/−15 按魂计）。
            #
            # 三种写法都实测过（2500 局/次，同一批种子）：
            #   ① 小幅直加（本式）：+2.0%，CI [47.1,51.0] 跨 50 —— 方向对但弱
            #   ② 放大到 500/200（全局抬高攻击评分）：−1.9%，显著变差
            #   ③ 按攻击力归一（* 2.0 / max(500, power)）：0.0%，完全无效果
            # ② 变差的原因：攻击评分是**绝对门槛**（best_score < threshold 就整个
            # 回合不攻击），整体抬高会让 AI 该守的时候也硬打。
            # ③ 无效的原因：归一后差异只有 0.1-0.5 分，而旧评分各项都是 100/300 量级。
            # 结论：这条知识的作用空间很小——「该不该出手」靠 directive 调 threshold，
            # 伤害价值只能轻微影响「选哪个攻击者」。
            score += self._opp_damage_value(ci, opp)
            # 攻击次数本身就是收益：每次攻击的触发检查都会翻 1 张牌进库存区
            # （费用来源），所以「有攻击次数才有伤害和费用」。手工评分原先只按
            # 伤害算分，这份费用收益是漏的；模拟路径因为真跑 `_attack_subphase`
            # （含翻牌），天然就把它算进去了。
            score += float(self._param("attack_stock_value", SC_ATTACK))
            score += self._prio(ci, "attack")   # 配置：攻击优先级
            score += self._battle_prio(ci, "battle_order")   # 配置：攻击顺序优先级
            score += self._battle_prio(ci, "declaration")    # 配置：攻击宣言策略
            score += self._phase_prio(ci, "attack")          # 配置：攻击阶段策略
            # 次序约束（用户第 7 条，AI_EVALUATION.md §14.5）：会让**自己前排角色横置/
            # 离场**的攻击者不能早于它的效果目标——目标是「还没出手的前排同伴」。
            # 放在**算完 score 之后**：它要把这一拳的评分存进 `_sh_hold` 做保底。
            # 对照开关：spec `+noselfharmorder`。
            if _sh_order and self._is_self_harm_attacker(ci) \
                    and self._selfharm_should_defer(ci, attackers, player):
                self._sh_defer = int(getattr(self, "_sh_defer", 0)) + 1
                if _sh_hold is None or score > _sh_hold[0]:
                    _sh_hold = (score, (ci, atype))
                continue
            if _veto_atk:
                _cid = str(getattr(getattr(ci, "card", None), "card_id", "") or "")
                _key_pos = ("attack", _cid, "%s@%s" % (atype, _pos(player, ci)))
                if _key_pos in _veto_atk or ("attack", _cid, str(atype)) in _veto_atk:
                    continue
            if best_score < score:
                best_score = score
                best = (ci, atype)
        # 配置：攻击评分门槛；全局激进度越高门槛越低（100 = 原行为，门槛 0）
        thr = self._param("attack_threshold", SC_DECLARE) + (100 - aggr) * 2
        # 阶段 2：基调介入评分权重（《基础策略》二·六）——
        # 斩杀窗口下调门槛（更愿意出手），保命时上调（更惜命）。
        _d = getattr(self, "directive", None)
        if _d is not None:
            if _d.mode == MODE_LETHAL:
                thr -= 120
            elif _d.mode == MODE_SURVIVE:
                thr += 120
        # 保底（用户第 7 条的正确实现）：次序约束只该改变**谁先出手**，不该让整回合
        # 白丢这一拳。实测把约束写成硬 `continue` 后配对 A/B 掉到 46.0%
        # （CI [41.2,50.9]，2:0 15 组 / 0:2 31 组，符号检验 p≈0.02）——因为
        # 「其他人都没过门槛」时，被压住的那张卡本来是唯一愿意出手的。
        if _sh_hold is not None and best_score < thr and _sh_hold[0] >= thr:
            best_score, best = _sh_hold
            self._sh_rescue = int(getattr(self, "_sh_rescue", 0)) + 1
        if best_score < thr:
            return None
        self._maybe_slow()   # 慢速：攻击宣言后暂停
        return best

    def use_counter(self, game: Game, player: PlayerState, attacker: CardInstance, defender: CardInstance):
        self.game = game
        self.player = player
        from .abilities import (_card_has_any_special, _has_special_effect,
                                counter_events_in_hand, play_counter_event, backup_of,
                                _ATT_BACKUP_BLOCK_MARKS)
        if attacker.power <= defender.power + self._param("counter_margin", SC_COUNTER):
            return False   # 不会被打倒，不需要反击
        # `+counterev[门槛]`（默认关）：反击也走「枚举候选（含**不用**）→ 净收益 → 取最大」。
        #   净收益 = `_card_value(defender)` −（这张反击卡的 `_select_value` + 费用 × counter_stock_pts）
        # 口径：保住角色 ⇒ 省下它的价值；代价 ⇒ 交出这张反击卡 + 费用。
        # 旧路径没有这个比较：助太刀取「力量+prio」最大（不看救的是谁），
        # 反击事件取**第一张可用**（注释自称「简单启发」）。
        _cev_on = bool(getattr(self, "use_counter_ev", False))
        try:
            _cev_min = float(getattr(self, "counter_ev_min", 0.0) or 0.0)
            _cev_pts = float(getattr(self, "counter_stock_pts", 75.0) or 75.0)
        except Exception:
            _cev_min, _cev_pts = 0.0, 75.0
        played = False
        # 优先助太刀（被 CannotUseBackup / attacker 侧阻止标记（含复合名）限制时跳过）
        if not _card_has_any_special(attacker, _ATT_BACKUP_BLOCK_MARKS) \
                and not _has_special_effect(player, "CannotUseBackup"):
            backups = [c for c in player.hand if backup_of(game, player, c) is not None]
            if backups and _cev_on:
                # 净收益排序（并丢掉负收益的候选）：一张都不值 ⇒ 这次不反击
                _cv = float(self._card_value(defender))
                _ranked = []
                for _c in backups:
                    try:
                        _bx, _blv, _bc = backup_of(game, player, _c)
                    except Exception:
                        continue
                    _net = _cv - (float(self._select_value(_c)) + float(_bc or 0) * _cev_pts)
                    if _net > _cev_min:
                        _ranked.append((_net, _c))
                backups = [max(_ranked)[1]] if _ranked else []
            if backups:
                best = max(backups, key=lambda c: backup_of(game, player, c)[0]
                           + self._phase_prio(c, "counter"))
                bx, blv, bcost = backup_of(game, player, best)
                cost = bcost if bcost else 0
                if cost <= self._param("counter_max_cost", SC_COUNTER) \
                        and game.pay_stock(player, cost):
                    player.hand.remove(best)
                    best.zone = "waitingroom"
                    player.waiting_room.append(best)
                    defender.power_bonus += bx
                    game.log(f"[反击] {player.name} 使用 backup {best.card.name}，{defender.card.name} +{bx} 力量")
                    self._maybe_slow()   # 慢速：反击后暂停
                    from .abilities import trigger_auto
                    trigger_auto(game, player, "OnUseThisCardsBackup", source=best,
                                 controller=self, extra={"target": defender})
                    # OnUseAnyBackup = 任意助太刀使用（白金燐子等）：source=None
                    # 全池收集，避免 source 限定只查该助太刀卡自身
                    trigger_auto(game, player, "OnUseAnyBackup", source=None,
                                 controller=self, extra={"target": defender})
                    refresh_continuous(player)
                    played = True
        # 助太刀不可用时尝试カウンター事件（事件类受 CannotUseEvents 限制）
        if not played and not _has_special_effect(player, "CannotUseEvents"):
            evs = counter_events_in_hand(player)
            if evs and _cev_on:
                _cv = float(self._card_value(defender))
                _ranked = [( - (float(self._select_value(_c))), _c) for _c in evs]
                _ranked = [(v, _c) for v, _c in _ranked if _cv + v > _cev_min]
                evs = [max(_ranked)[1]] if _ranked else []
            if evs:
                # 简单启发：选第一张可用反击事件（MultipleChoiceQuestion 由 AI 自动选首项）
                play_counter_event(game, player, evs[0], self, attacker, defender)
                played = True
        return played

    # ------------------------------------------------------------------ evaluation helpers
    def _main_color(self) -> str:
        counts = {}
        for ci in self.view.cards_of("deck") + self.view.my_hand:
            c = ci.card.color
            counts[c] = counts.get(c, 0) + 1
        if not counts:
            return "Y"
        return max(counts, key=counts.get)

    def _color_state(self, include_clock: bool = True):
        """(卡组需要哪些颜色, 现在已有哪几种, 还缺哪些)。

        对应用户要求：**3 级之前等级区就该满足卡组需要的颜色**。
        等级 0 的卡不受颜色限制，所以「需要」只统计 1 级以上的角色卡；
        「已有」= 等级区（可选含时钟区）—— 引擎 `has_color` 查的就是这两处。

        `include_clock=False` 用于**升级选卡**：升级会把时钟区清空（只留 1 张进
        等级区），所以那一瞬间「还能提供颜色」的只有等级区已有的部分。
        """
        try:
            p = self.player
        except Exception:
            return set(), set(), set()
        have = set()
        try:
            for c in list(p.level):
                have.add(getattr(c.card, "color", "") or "")
        except Exception:
            pass
        if include_clock:
            try:
                for c in list(p.clock):
                    have.add(getattr(c.card, "color", "") or "")
            except Exception:
                pass
        need = set()
        try:
            for z in (list(p.hand), list(p.deck), list(p.waiting_room)):
                for c in z:
                    if c.card.is_character and c.card.level >= 1:
                        need.add(getattr(c.card, "color", "") or "")
            for c in p.all_stage_chars():
                if c.card.is_character and c.card.level >= 1:
                    need.add(getattr(c.card, "color", "") or "")
        except Exception:
            pass
        need.discard("")
        return need, have, need - have

    def _combo_helper_names(self) -> set:
        """「高潮联动人的配合卡」的**卡名**集合（用户规格）。

        用户澄清：「高潮联动人效果里包含的卡名的卡也算是高潮联动人的配合卡」。
        例：`CSM/S96-029`（Aki）的联动写「回忆区有 2 张【Easy Revenge!】」⇒
        `CSM/S96-097`「Easy Revenge!」就是它的配合卡（它既不是联动人也不是潮，
        原来的 `_next_combo_keep` 抓不到）。

        各池写法不同（见 `tools/probe_helper_forms.py`）：
          * EN 池：`NameEquals <名>`，op 与名字分成多个 args，且**多词名被拆开**
            （`['NameEquals','Devil','Hunter,','Himeno']`）；
          * jp 池：op 与名字写在**同一个 arg** 里，而且常把整段复合条件塞进一个 arg
            （`'OtherFrontStageContainsName X && …'`）⇒ 边界只能靠数据定。

        因此：从 op 之后逐词扩展，取**最长的、能在卡组里找到对应卡名**的前缀。
        既不用维护无穷尽的关键字表，也天然排除 `Stage`/`Hand`/`Rest` 这类非卡名词。
        结果缓存到实例属性。
        """
        cached = getattr(self, "_combo_helper_cache", None)
        if cached is not None:
            return cached
        # 先取卡组内所有卡名与别名（既是过滤集，也是边界判定依据）
        names_in_deck = set()
        try:
            for ci in self._level_deck_cards():
                _b = getattr(ci, "card", ci)
                _n = str(getattr(_b, "name", "") or "")
                if _n:
                    names_in_deck.add(_n)
                for _a in (getattr(_b, "aliases", None) or []):
                    if _a:
                        names_in_deck.add(str(_a))
        except Exception:
            pass
        out = set()
        if names_in_deck:
            try:
                for ci in self._level_deck_cards():
                    try:
                        if not self._combo_climax_names(ci):
                            continue
                    except Exception:
                        continue
                    base = getattr(ci, "card", ci)
                    for ab in (getattr(base, "abilities", None) or []):
                        stack = list(getattr(ab, "body", None) or [])
                        while stack:
                            st = stack.pop()
                            args = [str(a) for a in (getattr(st, "args", None) or [])]
                            for _k, _v in enumerate(args):
                                # 两种排布：独立 token（EN） / op+名同 token（jp）
                                _op, _tail = "", ""
                                if _v in _NAME_REF_OPS:
                                    _op = _v
                                else:
                                    _sp = _v.find(" ")
                                    if _sp > 0 and _v[:_sp] in _NAME_REF_OPS:
                                        _op = _v[:_sp]
                                        _tail = _v[_sp + 1:].strip()
                                if not _op:
                                    continue
                                _norm_deck = {_norm_name(_x) for _x in names_in_deck}
                                _norm_deck.discard("")
                                _words = _tail.split() if _tail else []
                                for _w in args[_k + 1:]:
                                    if _w in _NE_STOP or _w.startswith("'"):
                                        break
                                    _words.extend(_w.split())
                                # **最长可匹配前缀** ← 边界由数据决定
                                for _n in range(len(_words), 0, -1):
                                    _cand = " ".join(_words[:_n])
                                    if _norm_name(_cand) in _norm_deck:
                                        out.add(_cand)
                                        break
                            stack.extend(getattr(st, "children", None) or [])
            except Exception:
                pass
        try:
            self._combo_helper_cache = out
        except Exception:
            pass
        return out

    def _level_up_soft_protect(self, c, counts=None) -> bool:
        """升级建池的**软保护**：这张卡尽量不放进等级区（有别的选择就不选它）。

        用户规格：「高潮联动人的配合卡、卡组构成只下 1 张的卡」。
          ① 联动配合卡 —— 复用 `_next_combo_keep`：联动人本身、已到手的联动潮、
             下回合计划要留的牌（不为升级建池另造一套判据）；
          ② 只下 1 张 —— 整卡组（各区域合并，= 卡组构成）里该 card_id 只出现 1 次，
             属于关键单卡，进等级区（＝离开卡组）代价大。
        `counts` 可传入预计算的 {card_id: 张数}，避免每张卡都遍历全卡组。
        "软"：只在排序上退后，包里只剩这类卡时仍会被选中。
        """
        try:
            if self._next_combo_keep(c):
                return True
        except Exception:
            pass
        # ② 联动人效果里**点名的卡**（用户澄清的扩展）：名字命中配合卡名集合。
        #    用双向包含匹配，兼容卡表里名字带/不带标点或后缀的写法。
        try:
            _nm = _norm_name(getattr(getattr(c, "card", c), "name", ""))
            if _nm:
                for _w in self._combo_helper_names():
                    if _w and _norm_name(_w) == _nm:
                        return True
        except Exception:
            pass
        try:
            _cid = str(getattr(getattr(c, "card", c), "card_id", "") or "")
            if not _cid:
                return False
            if counts is None:
                counts = {}
                for _x in self._level_deck_cards():
                    _k = str(getattr(getattr(_x, "card", _x), "card_id", "") or "")
                    if _k:
                        counts[_k] = counts.get(_k, 0) + 1
            if counts.get(_cid, 0) <= 1:
                return True
        except Exception:
            pass
        return False

    def _level_deck_cards(self) -> list:
        """整个卡组的所有卡实例（各区域合并）。

        统计「卡组颜色占比」必须用全卡组：只数牌库在中后期会失真——大量卡已经
        在休息室/场上/等级区/时钟区。回忆区也算（那些卡仍在构组里）。
        """
        p = self.player
        out = []
        for z in (getattr(p, "deck", None), getattr(p, "hand", None),
                  getattr(p, "waiting_room", None), getattr(p, "clock", None),
                  getattr(p, "level", None), getattr(p, "memory", None)):
            try:
                out.extend(list(z or []))
            except Exception:
                pass
        try:
            out.extend(list(p.all_stage_chars()))
        except Exception:
            pass
        return out

    def _level_color_order(self) -> list:
        """等级区调色的颜色优先序：占比高 → 低，且只保留**合格**颜色。

        合格（用户规格「卡组有助太刀外的 1 级及以上卡」）= 卡组里存在该颜色的、
        `level >= 1` 且不是助太刀（`_plays_as_backup`）的卡。
        不合格的颜色不该占等级区位置：等级区颜色是为了解锁该色 1 级以上的卡，
        该色若只剩助太刀，就没有解锁价值。
        """
        cnt, ok, _lv_any = self._level_color_stats()
        # 用户规格（2026-09-26）：等级 1、2 时，等级区的颜色**优先满足卡组里高潮联动人
        # 所对应的颜色** —— 资源型联动人的颜色最优先；已满足的颜色不再重复。
        # 3 级沿用原来的「占比高 → 低」次序。
        if getattr(self, "use_combo_color_first", True):
            try:
                if int(getattr(self.view, "my_level", 0) or 0) <= 2:
                    _res_c, _combo_c = self._combo_color_priority()
                    _have = set()
                    for _c in (getattr(self.player, "level", None) or []):
                        _have.add(str(getattr(getattr(_c, "card", _c), "color", "") or ""))

                    def _ck(x):
                        _p = 0 if x in _res_c else (1 if x in _combo_c else 2)
                        if x in _have:
                            _p += 10          # 已满足：不重复，排到最后
                        return (_p, -cnt.get(x, 0), x)

                    # 用户规格（2026-09-26）：**联动色即使「不合格」也保留** —— 资源型
                    # 联动人常是 lv0，但「开潮」需要该色条件 ⇒ 它的颜色必须进配色。
                    # 非联动色仍按原规则过滤（只有助太刀/没有 1 级以上的色不占位置）。
                    return [c for c in sorted(cnt, key=_ck)
                            if (c in ok or c in _combo_c)]
            except Exception:
                pass
        return [c for c in sorted(cnt, key=lambda x: (-cnt[x], x)) if c in ok]

    def _combo_color_priority(self):
        """卡组里**高潮联动人**的颜色：(资源型联动人的颜色集, 全部联动人的颜色集)。

        用户规格（2026-09-26）：等级 1、2 的等级区配色优先满足联动人的颜色，
        资源型联动人（`_is_res_combo_person`）的最优先。
        """
        res, combo = set(), set()
        try:
            deck = list(self._level_deck_cards())
        except Exception:
            deck = []
        for ci in deck:
            base = getattr(ci, "card", ci)
            col = str(getattr(base, "color", "") or "")
            if not col:
                continue
            try:
                if not self._combo_climax_names(ci):
                    continue
            except Exception:
                continue
            combo.add(col)
            try:
                if self._is_res_combo_person(ci):
                    res.add(col)
            except Exception:
                pass
        return res, combo

    def _level_color_stats(self):
        """(各色占比计数, 合格色集, 有过 1 级卡的色集)。

        决策路径（`_level_color_order`）与界面报告（`level_color_report`）共用这一份，
        避免两处各写一遍规则后走偏。
        """
        cnt, ok, lv_any = {}, set(), set()
        for ci in self._level_deck_cards():
            base = getattr(ci, "card", ci)
            col = getattr(base, "color", "") or ""
            if not col:
                continue
            cnt[col] = cnt.get(col, 0) + 1
            if int(getattr(base, "level", 0) or 0) >= 1:
                lv_any.add(col)
                if not self._plays_as_backup(ci):
                    ok.add(col)
        return cnt, ok, lv_any

    def level_color_report(self) -> dict:
        """等级区调色的**只读**报告（给「🧠 AI 模拟策略」弹窗渲染）。

        返回：
          counts   {颜色: 卡组占比张数}
          order    合格颜色的优先序（占比高 → 低），= 决策实际使用的次序
          skipped  {不合格颜色: 原因}（原因区分「没有 1 级以上的卡」/「只有助太刀」）
          have     等级区已有的颜色（按顺序，= 「第几次升级」的来历）
          target   本次会填进等级区的颜色
          fallback 目标色是否属于「退化」（不在优先序里 = 无合格颜色/次序用尽）
        """
        cnt, ok, lv_any = self._level_color_stats()
        # 与决策**同源**（用户规格 2026-09-26：等级 1/2 交互色优先）—— 原来这里是第二份
        # 独立实现，改决策时漏改它就会两边不一致（既有套件当场抓到）。
        order = self._level_color_order()
        skipped = {}
        for c in sorted(cnt, key=lambda x: (-cnt[x], x)):
            if c not in ok:
                skipped[c] = "1 级以上的卡只有助太刀" if c in lv_any else "没有 1 级以上的卡"
        have = []
        try:
            for c in list(getattr(self.player, "level", None) or []):
                col = getattr(getattr(c, "card", None), "color", "") or ""
                if col:
                    have.append(col)
        except Exception:
            pass
        target = ""
        try:
            target = self._level_color_target()
        except Exception:
            target = ""
        return {"counts": cnt, "order": order, "skipped": skipped, "have": have,
                "target": target, "fallback": bool(target) and target not in order}

    def _level_color_target(self) -> str:
        """本次升级该把哪个颜色放进等级区（用户调色规格）。

        次序 = **等级区里的第几张**（用户澄清：「批内第几张指选择进等级区的卡，
        第几次升级指等级区里的第几张」）——第 1 张填占比最高的颜色、第 2 张次高、
        第 3 张再次。注意「批内第几张」说的是**选择对象**本身（从一批 7 张里挑哪一张
        进等级区，正是本函数入参 `bottom7` 的语义），不是次序索引。
        没有合格颜色、或次序已超出合格颜色数时，退化为**已在等级区出现过的颜色**
        （同色）——用户：「如果实在没有符合条件的颜色可选之前选过的同色」。
        """
        order = self._level_color_order()
        have = []
        try:
            for c in list(getattr(self.player, "level", None) or []):
                col = getattr(getattr(c, "card", None), "color", "") or ""
                if col:
                    have.append(col)
        except Exception:
            pass
        # 用户规格（2026-09-26）：新排序已把「已满足的颜色」降级到末尾 ⇒ 不能再按
        # 「第 n 张」取（n = 已满足张数，会与降级冲突：等级区已有 R 时 order 变成
        # ['B','Y','R']，order[1] 是 Y 而不是该填的 B）。改成取**第一个尚未满足**的颜色。
        for _c in order:
            if _c not in have:
                return _c
        if have:
            hc = {}
            for col in have:
                hc[col] = hc.get(col, 0) + 1
            return max(hc, key=lambda x: (hc[x], x in order))
        return order[0] if order else ""

    def _has_trigger(self, ci: CardInstance, trig: str) -> bool:
        """卡片是否有指定自动触发（如 OnReverseOpponent）。"""
        return any(ab.kind == "auto" and trig in (ab.trigger or "")
                   for ab in ci.card.abilities)

    # 「自己在哪个前排位」类位置条件（只在自身加成随位置变化时才需要重算）
    _SELF_LOC_WORDS = ("InLocation", "CenterFrontSelf", "LeftFrontSelf", "RightFrontSelf",
                       "CenterStage", "FrontStage", "BackStage",
                       "LeftCenterStage", "MiddleCenterStage", "RightCenterStage")

    def _self_loc_gain(self, ci, pos: int) -> int:
        """这张卡**作用于自身**、且与位置有关的 cont 加值合计（在 `pos` 处的值）。

        只算「位置相关」这一部分：位置无关的加值（别人给的应援/光环、
        「其他同名卡每张 +N」这类按条件加值）**已经在运行时 `ci.power` 里**，
        引擎已按真实条件算过一遍；这里再估一遍只会两头失真
        （`tools/probe_lane_plan_trace.py --explain`：S96-040 被乐观估成 +2000，
        S96-095 的 500 应援被扣掉）。
        """
        tot = 0
        for ab in (getattr(getattr(ci, "card", ci), "abilities", None) or []):
            if getattr(ab, "kind", "") != "cont":
                continue
            trig = getattr(ab, "trigger", "") or ""
            if trig not in ("GiveSelf", "GiveSelfEverywhere", "GiveSelfAnywhere", ""):
                continue   # GiveAll / GiveOpponentAll / Assist / InHand… 加的是别人（或手牌）
            body = getattr(ab, "body", None) or []
            if not self._body_has_loc(body):
                continue   # 位置无关 ⇒ 已在 ci.power 里，不重算
            if not self._loc_ok_for_self(body, pos):
                continue
            try:
                tot += int(self._gain_of(ab, pos) or 0)
            except Exception:
                continue
        return tot

    def _body_has_loc(self, body) -> bool:
        """能力体里是否出现位置限定（递归）。"""
        stack = list(body or [])
        while stack:
            st = stack.pop()
            s = str(getattr(st, "op", "")) + " " + " ".join(
                str(a) for a in (getattr(st, "args", None) or []))
            for w in self._SELF_LOC_WORDS:
                if w in s:
                    return True
            stack.extend(getattr(st, "children", None) or [])
        return False

    def _loc_ok_for_self(self, body, pos: int) -> bool:
        """「自己在指定前排位」类条件在 `pos` 是否成立（CenterFrontSelf 等）。

        `InLocation` 的位置过滤由 `_gain_of` 自己负责；这里补 `If CenterFrontSelf`
        这类**自身位置**写法 —— 否则 S96-091（中央前列 +2000）会被算成「任何位置都加」。
        """
        stack = list(body or [])
        while stack:
            st = stack.pop()
            if str(getattr(st, "op", "")) == "If":
                s = " ".join(str(a) for a in (getattr(st, "args", None) or []))
                if "CenterFrontSelf" in s and pos != 1:
                    return False
                if "LeftFrontSelf" in s and pos != 0:
                    return False
                if "RightFrontSelf" in s and pos != 2:
                    return False
            stack.extend(getattr(st, "children", None) or [])
        return True

    def _cur_pos_of(self, ci):
        """`ci` 现在站在哪个位置（找不到 ⇒ None）。"""
        try:
            for t, o in (self.player.stage or {}).items():
                if o is ci:
                    return int(t)
        except Exception:
            pass
        return None

    def _assist_value_of(self, ab, target, pos: int) -> int:
        """这条应援对 `target` 的加值（认「X = 目标等级 × N」这类写法）。

        三种形式（`tools/_diag_assist_parse.py` 实测）：

        | 卡 | body | X |
        |---|---|---|
        | `GFL/SZ11-010` ST AR-15 | `SetXValue ['500']` + `MultiplyXValue ['ThatCardsLevel']` | 500 × 目标等级 |
        | `CSM/S96-023` / `S96-042` | `SetXValue ['ThatCardsLevel']` + `MultiplyXValue ['500']` | 目标等级 × 500 |
        | 普通加力应援 | `GainPower ['1500']` | 1500 |

        ⇒ 数字相乘、引用目标等级的一次方；都认不出时退回静态 `_gain_of`。
        """
        direct = None
        num = None
        use_level = False
        unparsed = False
        try:
            stack = list(getattr(ab, "body", None) or [])
            while stack:
                st = stack.pop()
                op = str(getattr(st, "op", "") or "")
                args = [str(x) for x in (getattr(st, "args", None) or [])]
                if op in ("SetXValue", "MultiplyXValue"):
                    for tok in args:
                        t = tok.strip()
                        if not t:
                            continue
                        try:
                            _n = int(t)
                            num = _n if num is None else num * _n
                        except Exception:
                            if ("ThatCardsLevel" in t or "TargetLevel" in t
                                    or "ThatLevel" in t):
                                use_level = True
                            else:
                                # 例如 ['MarkersUnderThis', '*', '1000']：静态算不出，
                                # 不能把其中的 1000 当成固定加值 ⇒ 标记为不可解析。
                                unparsed = True
                elif op == "GainPower" and args:
                    tok = str(args[0]).strip()
                    try:
                        direct = int(tok)
                    except Exception:
                        direct = None          # 'X' / 'PerTarget:…' ⇒ 走下面的解析
                        # jp 池写法：'PerTarget:ThatCardLevel*500'（= 目标等级 × 500）
                        _m = re.match(r"^PerTarget\s*:\s*ThatCardLevel\s*(?:\*\s*(\d+))?$",
                                      tok)
                        if _m:
                            _per = int(_m.group(1)) if _m.group(1) else 500
                            _lv = int(getattr(getattr(target, "card", target),
                                              "level", 0) or 0)
                            return _per * max(0, _lv)
                stack.extend(getattr(st, "children", None) or [])
        except Exception:
            pass
        if direct is not None:
            return direct
        if unparsed:
            return int(self._gain_of(ab, pos) or 0)
        if num is not None:
            lv = int(getattr(getattr(target, "card", target), "level", 0) or 0) \
                if use_level else 1
            return num * max(0, lv)
        return int(self._gain_of(ab, pos) or 0)

    def _assist_gain_for(self, ci, pos: int) -> int:
        """`ci` 站在**前列位** `pos` 时，能从后排应援拿到的力量加值合计（用户 2026-09-19）。

        引擎语义（`ws/abilities.py` 的 `Assist` 分支 + `ws/game.py::BACKSTAGE_FRONT`）：
        应援卡只有在**后排**才生效，且只作用于 `BACKSTAGE_FRONT[其后排位]` —— 一个后列管
        **两个**前列位（3→(0,1)、4→(1,2)）；目标还要过属性条件（`_assist_hits`）。

        为什么需要：`_lane_power` 原先只重算「作用于自身」的位置加成，**不重算应援** ⇒
        交换评估与引擎不一致 ⇒ 同一对位置反复交换（§四十四，实测 38 次）。

        **只累加引擎真正会施加的加值**（body 里的 `GainPower`，见 `ws/abilities.py` 的
        `_apply_cont_body(..., fixed=targets)`）；没有数值的应援（例如 `GFL/SZ11-010` 的
        body 只有 `If [HasTrait 人形]` 筛选、没有 `GainPower`）按 0 计 —— 与引擎保持一致，
        不要用 `_assist_lane_gain` 那类"资源尺度"的默认值兜底（那会让本函数比引擎多算）。
        """
        if pos not in CENTER_STAGE:
            return 0
        tot = 0
        try:
            for bpos in BACK_STAGE:
                if pos not in (BACKSTAGE_FRONT.get(bpos) or ()):
                    continue
                src = self.player.stage.get(bpos)
                if src is None or src is ci:
                    continue
                for ab in (getattr(getattr(src, "card", src), "abilities", None) or []):
                    if getattr(ab, "kind", "") != "cont" \
                            or getattr(ab, "trigger", "") != "Assist":
                        continue
                    try:
                        if not self._assist_hits(ab, ci):
                            continue
                        tot += self._assist_value_of(ab, ci, pos)
                    except Exception:
                        continue
        except Exception:
            pass
        return tot

    def _lane_power(self, ci, pos: int) -> int:
        """这张卡**移到 `pos` 后**的有效力量。

        基准是运行时 `ci.power`（已含卡面 + power_bonus + 应援/光环 cont_power +
        对手减益），只把「随位置变化的自身加成」从当前位置换成目标位置 ——
        于是 `_lane_power(ci, 当前位置) == ci.power`（L7 自洽性检查）。
        局限：别人给的位置相关加成（应援只作用于其正前方）不在这里重算，
        那部分由 §十「应援对齐」规则负责。
        """
        base = int(getattr(ci, "power", 0) or 0)
        cur = self._cur_pos_of(ci)
        _asst = bool(getattr(self, "use_lane_assist_recalc", True))
        if cur is None:
            return (base + self._self_loc_gain(ci, pos)
                    + (self._assist_gain_for(ci, pos) if _asst else 0))
        # 剥离「当前位置的自身位置加成」与「当前位置收到的应援」（应援只在前排才收得到），
        # 再加上目标位置的两项 ⇒ `_lane_power(ci, 当前位置) == ci.power` 仍然成立。
        _cur_asst = (self._assist_gain_for(ci, cur)
                     if (_asst and cur in CENTER_STAGE) else 0)
        _new_asst = self._assist_gain_for(ci, pos) if _asst else 0
        return (base - self._self_loc_gain(ci, cur) - _cur_asst
                + self._self_loc_gain(ci, pos) + _new_asst)

    def _lane_margin(self, ci, pos: int) -> int:
        """这一列的力量余量（对位空 ⇒ 用 lane_direct_margin 当代理值）。

        作为**次级**判据：收益（击倒/直击/打不过）相同时，余量大者更稳 ——
        用户规格「在不影响击倒对方收益的情况下尽量满足（位置加攻等）」。
        """
        try:
            foe = self.game.other(self.player).stage.get(pos)
        except Exception:
            foe = None
        if foe is None:
            return int(self._param("lane_direct_margin", SC_MAIN) or 5000)
        return self._lane_power(ci, pos) - int(getattr(foe, "power", 0) or 0)

    def _lane_payoff(self, ci, pos: int) -> float:
        """把一个角色放在 `pos` 这一列的收益（用户规格：击倒 > 直击空位 > 五五开 > 打不过）。"""
        try:
            foe = self.game.other(self.player).stage.get(pos)
        except Exception:
            foe = None
        if foe is None:
            return float(self._param("lane_w_direct", SC_MAIN) or 0) / 100.0
        margin = self._lane_power(ci, pos) - int(getattr(foe, "power", 0) or 0)
        # 用**结构档位**而不是力量差细分档：击倒 / 直击 / 五五开 / 打不过。
        # 力量差只在**次级判据** _lane_margin 里参与 —— 否则「力量差≥2000 的稳赢」会
        # 多赚一档，压过用户要的结构偏好（把打不过的角色移到对方空位直击）。
        if margin > 0:
            return float(self._param("lane_w_win", SC_MAIN) or 0) / 100.0
        if margin == 0:
            return float(self._param("lane_w_even", SC_MAIN) or 0) / 100.0
        return -float(self._param("lane_w_lose", SC_MAIN) or 0) / 100.0

    def _swap_pair_key(self, a, b):
        """无序的位置对（同一对位置无论方向都算一次）。"""
        return (min(int(a), int(b)), max(int(a), int(b)))

    def _note_swap_pair(self, a, b) -> None:
        """记下本主阶段已经交换过的位置对（防振荡，见 `_optimize_front_swap`）。"""
        try:
            _s = getattr(self, "_swap_pairs", None)
            if _s is None:
                _s = set()
                self._swap_pairs = _s
            _s.add(self._swap_pair_key(a, b))
        except Exception:
            pass

    def _front_lane_fp(self, player, swap=None):
        """前排局面的指纹（位置→卡号），可模拟一次交换之后的状态。

        用户规格（2026-09-26）「等效就应该不再重复换位」用它判重：换位后的指纹若已经
        出现过，就说明这一步在把局面绕回去（来回振荡）。
        """
        try:
            base = {pos: player.stage.get(pos) for pos in CENTER_STAGE}
            if swap is not None:
                a, b = int(swap[0]), int(swap[1])
                base[a], base[b] = base.get(b), base.get(a)
            out = []
            for pos in CENTER_STAGE:
                ci = base.get(pos)
                out.append(str(getattr(getattr(ci, "card", ci), "card_id", "") or "") if ci is not None else "")
            return tuple(out)
        except Exception:
            return None

    def _optimize_front_swap(self, skip_pairs=None):
        """换位优化：比较自己前排与对手对位的 power（含加攻/应援加成），
        模拟自己前排的两两交换，找出能让最多对位形成压制的那一组。

        用户规格（2026-09-26）：「比对场上双方角色攻击力选择**收益最大**的站位
        （可以击倒对方角色、将打不过的角色移动到对方有空位的地方），有些角色的攻击力与
        站位有关（比如说站中央加攻击），在不影响击倒对方收益的情况下尽量满足」
        ⇒ 现在按**每列收益之和**取最优（`_lane_payoff`：击倒 > 直击空位 > 五五开 > 打不过），
        且力量用 `_lane_power`（把位置加攻换成目标位置的）——旧的「数压制路数」看不见直击与位置加攻。
        纯计算：在局部字典上模拟，不修改真实站位（决策只读约定）。"""
        p = self.player
        opp = self.game.other(p)
        front = [pos for pos in CENTER_STAGE if p.stage[pos] is not None]
        if len(front) < 2:
            return None
        if getattr(self, "use_lane_plan", True):
            base_l = {pos: p.stage[pos] for pos in front}

            def _key(order):
                # 主判据 = 每列收益之和（击倒 > 直击空位 > 五五开 > 打不过）；
                # 次判据 = 每列力量余量之和（收益相同时更稳、也更贴「位置加攻尽量满足」）；
                # 第三判据（用户 2026-09-19）= 每列「自身位置加成」之和 —— 把有位置类
                # cont/条件的卡挪到它的最佳位置。对方前排全空时 payoff 与 margin 都是
                # 常数（2.5 / 5000），只有这一项能看出「站中央 +3000」的价值。
                _loc = (sum(self._self_loc_gain(order[t], t) for t in front)
                        if getattr(self, "use_loc_gain_order", True) else 0)
                return (sum(self._lane_payoff(order[t], t) for t in front),
                        sum(self._lane_margin(order[t], t) for t in front),
                        _loc)

            cur_k = _key(base_l)
            best_pair, best_k = None, cur_k
            for i in front:
                for j in front:
                    if i == j:
                        continue
                    if skip_pairs and self._swap_pair_key(i, j) in skip_pairs:
                        continue      # 本回合已经交换过这一对 ⇒ 不再考虑（防振荡）
                    sim_l = dict(base_l)
                    sim_l[i], sim_l[j] = base_l[j], base_l[i]
                    k = _key(sim_l)
                    # 收益不能变差（击倒优先）；收益相同则取余量更大者
                    if k[0] >= cur_k[0] - 1e-9 and k > best_k:
                        best_k, best_pair = k, (i, j)
            return best_pair if best_k > cur_k else None

        def power_at(ci):
            return (ci.power + getattr(ci, "power_bonus", 0)) if ci is not None else 0

        def beat_count(order):
            """在给定的局部站位上统计能压制对位的数量（只读，不改真实状态）。"""
            cnt = 0
            for pos in front:
                mine = order.get(pos)
                d = opp.stage.get(pos)
                if mine is not None and d is not None and power_at(mine) > power_at(d):
                    cnt += 1
            return cnt

        base = {pos: p.stage[pos] for pos in front}
        cur = beat_count(base)
        best_swap = None
        best_gain = 0
        for i in front:
            for j in front:
                if i == j:
                    continue
                if skip_pairs and self._swap_pair_key(i, j) in skip_pairs:
                    continue          # 本回合已经交换过这一对 ⇒ 不再考虑（防振荡）
                # 在局部字典上模拟换位——不碰真实站位（决策只读约定）
                sim = dict(base)
                sim[i], sim[j] = base[j], base[i]
                gain = beat_count(sim) - cur
                if gain > best_gain:
                    best_gain = gain
                    best_swap = (i, j)
        return best_swap if best_gain > 0 else None

    def _next_combo_want_names(self, view=None) -> set:
        """下回合联动计划：当前**缺**的联动潮名（联动人已在手/场，对应潮却不在）。

        用户口径（决策点 1）：「当这回合没有条件满足高潮联动要求时，是否需要提前
        获取或保留手里的联动人和高潮卡」。实测（`tools/probe_next_combo.py`，真卡组
        378 个观测点）：联动齐备仅 7%、**缺潮 93%**、等级相关 0% ⇒ 这一层只收
        「缺的潮名」，交给换潮判断与选牌去优先获取。
        """
        if view is None:
            try:
                view = self.view
            except Exception:
                return set()
        have = set()
        pool = []
        for attr in ("my_hand", "my_chars"):
            try:
                pool += list(getattr(view, attr) or [])
            except Exception:
                pass
        try:
            pool += list(view.cards_of("climax") or [])
        except Exception:
            pass
        for ci in pool:
            try:
                have |= set(self._climax_aliases(getattr(ci, "card", ci)))
            except Exception:
                continue
        want = set()
        for ci in pool:
            try:
                names = self._combo_climax_names(ci)
            except Exception:
                continue
            for n in (names or ()):
                if n and n not in have:
                    want.add(n)
        return want

    def _levelup_edge_ok(self, view) -> bool:
        """踩线升级现在值不值得做（`+levelupedge`）。

        用户策略：「一般在 **0 级**会做或者在 **2-5**，**斩杀率高的时候可以使用**」，
        以及第 3 条要的反向条件。分级：

          * `lv == 0` ⇒ True —— 用户点名的"一般在 0 级会做"：离败北最远，升级纯收益
            （解锁高等级卡、时钟清零、卡进等级区）
          * `lv == 1` ⇒ **False** —— 用户修正「1 级的时候一般不使用踩线升级」
          * `lv == 2` ⇒ True —— 用户点名的"2-5"：升到 3 级正是解锁斩杀
          * `lv >= 3` ⇒ **只在斩杀窗口**才做 —— 升级后离 lv4 败北只剩一级，
            时钟清零那点收益补不回来（这就是"不该踩线"的反向条件）
        """
        try:
            _lv = int(getattr(view, "my_level", 0) or 0)
        except Exception:
            _lv = 0
        if _lv == 1:
            return False                     # 1 级不踩线（用户修正）
        if _lv <= 2:
            return True
        try:
            _fn = getattr(self, "_is_kill_turn", None)
            return bool(_fn()) if callable(_fn) else False
        except Exception:
            return False

    def _task_target_matches(self, ci, cond) -> bool:
        """任务条件 ↔ 候选卡是否匹配（用户规格 2026-09-26）。

        条件形态（都由 `_combo_task_board` 从卡面抽出，不硬编码卡组）：

          * `HasTrait A|B` —— 卡的特征里含 A 或 B。CSM 卡组的
            「休憩中 姫野」要的就是 `HasTrait デビルハンター|悪魔`；
          * `NameEquals <卡名>` —— 去掉前缀后按卡名比；
          * 纯卡名 / `ClimaxInZone <潮名>` —— 卡名相等或互相包含。

        旧实现只做 `cond in name or name in cond` ⇒ 特征条件永远匹配不上，
        「主动凑联动条件」的下游通道（检索定价 / 弃牌保护 / 出场评分）全线为 0。
        """
        try:
            c = str(cond or "").strip()
            if not c:
                return False
            # 组合条件（用户补充：等级区/任务板的条件除卡名外还有**颜色**与**特征**）
            if "||" in c:
                return any(self._task_target_matches(ci, x) for x in c.split("||"))
            if "&&" in c:
                return all(self._task_target_matches(ci, x) for x in c.split("&&"))
            if c.startswith("Not "):
                return not self._task_target_matches(ci, c[4:].strip())
            cd = getattr(ci, "card", ci)
            nm = str(getattr(cd, "name", "") or "")
            if c.startswith("IsColor"):
                _sp = c.split(None, 1)
                want = _sp[1].strip() if len(_sp) > 1 else ""
                got = str(getattr(cd, "color", "") or "")
                _norm = getattr(self, "_mcq_norm_color", None)
                if want and got and _norm is not None:
                    try:
                        return _norm(want) == _norm(got)
                    except Exception:
                        pass
                return bool(want and got
                            and want.strip().lower()[:1] == got.strip().lower()[:1])
            if c.startswith("HasTrait"):
                traits = set(str(t) for t in (getattr(cd, "traits", None) or []))
                traits |= set(str(t) for t in (getattr(ci, "_gained_traits", None) or []))
                traits -= set(str(t) for t in (getattr(ci, "_lost_traits", None) or []))
                _rest = c.split(None, 1)
                if len(_rest) < 2:
                    return False
                for w in _rest[1].split("|"):
                    w = w.strip()
                    if w and any(w == t or w in t for t in traits):
                        return True
                return False
            if c.startswith("NameEquals"):
                c = c.split(None, 1)[1].strip()
            return bool(nm and c and (c in nm or nm in c))
        except Exception:
            return False

    def _zone_cond_count(self, p, zone, cond, owner=None) -> int:
        """`zone` 里满足任务条件的卡数（支持特征条件；旧的 `_zone_name_count` 只按卡名数）。

        用户规格（2026-09-26 核对 086）：卡面写「**他の**あなたの、《デビルハンター》か
        《悪魔》のキャラが2枚以上」时，**提出条件的这张卡自己不算**（086 自己也是
        デビルハンター）。否则舞台只有「086 + 1 张恶魔」会被算成 2 张、判成"已凑齐"。
        """
        try:
            z = str(zone or "").lower()
            m = {"memory": list(getattr(p, "memory", []) or []),
                 "level": list(getattr(p, "level", []) or []),
                 "stage": list(p.all_stage_chars()),
                 "hand": list(getattr(p, "hand", []) or []),
                 "waitingroom": list(getattr(p, "waiting_room", []) or []),
                 "wr": list(getattr(p, "waiting_room", []) or []),
                 "deck": list(getattr(p, "deck", []) or []),
                 "climax": list(getattr(p, "climax_area", []) or [])}
            _ex = None                 # 「他の/其他…」⇒ 排除提出条件的那张卡自己
            try:
                if owner is not None:
                    _ot = str(getattr(getattr(owner, "card", owner), "text", "") or "")
                    if "他の" in _ot or "其他" in _ot:
                        _ex = owner
            except Exception:
                _ex = None
            return sum(1 for c in m.get(z, [])
                       if c is not _ex and self._task_target_matches(c, cond))
        except Exception:
            return 0

    def _next_combo_keep(self, c) -> bool:
        """这张卡是不是「下回合联动计划」要留的：联动人本身，或是某个联动人要的潮。

        用于弃牌 / 时计选卡时的保护（用户第 2 条：「是否需要提前获取或**保留**手里
        的联动人和高潮卡」）。缺的那张潮不在手里，所以这里保护的是"人"与"已到手
        的那张对潮"。
        """
        try:
            if self._combo_climax_names(c):
                return True
            base = getattr(c, "card", c)
            if getattr(base, "is_climax", False):
                if self._combo_partner(c) or self._climax_matches_field(c):
                    return True
        except Exception:
            pass
        return False

    def _is_planned_climax(self, c, want) -> bool:
        """这张潮是不是「下回合计划」要的那张（按潮的别名匹配）。"""
        if not want:
            return False
        try:
            return any(n in want for n in self._climax_aliases(getattr(c, "card", c)))
        except Exception:
            return False

    def _need_climax_swap(self) -> bool:
        """是否需要换潮：手牌/场上有联动人，且手牌已有高潮卡（非对应联动潮时
        用换潮人把高潮换成对应潮）。

        `+nextcombo`（默认关）修正判据：旧版只判「有联动人 + 手里**有潮**」，不查那张潮
        **是否已经是联动人要的** —— 联动齐备时也会报"需要换潮"、白动用一次能力。
        新版：手里的潮**没有一张是联动人要的**（真缺潮）才换。开关关时逐位一致。
        """
        p = self.player
        has_combo = any(self._has_combo_ability(c)
                        for c in list(p.hand) + p.all_stage_chars())
        has_climax = any(c.card.is_climax for c in p.hand)
        if not (has_combo and has_climax):
            return False
        if not getattr(self, "use_next_combo_plan", False):
            return True                      # 旧行为
        for cl in p.hand:
            if not getattr(cl.card, "is_climax", False):
                continue
            if self._climax_matches_field(cl) or self._combo_partner(cl):
                return False                 # 已经握着对的那张潮，不必换
        return True                          # 手里全是"不对的潮"⇒ 真缺

    def _on_other_attacks_gain(self, ci) -> int:
        """「**其他**角色攻击时自己加攻」的单次加攻值（0 = 没有这种效果）。

        实测 `CSM/S96-011 昨日のお酒 マキマ`：`auto/OnOtherAttacks → GainPower(1000)`
        —— 其他《デビルハンター》/《悪魔》角色攻击时，本卡该回合 +1000（**可叠加**）。
        """
        try:
            card = getattr(ci, "card", ci)
            for ab in (getattr(card, "abilities", None) or []):
                if "OnOtherAttacks" not in str(getattr(ab, "trigger", "") or ""):
                    continue
                stack = list(getattr(ab, "body", None) or [])
                while stack:
                    st = stack.pop()
                    if str(getattr(st, "op", "")) == "GainPower":
                        try:
                            return int((getattr(st, "args", None) or [0])[0])
                        except Exception:
                            return 0
                    stack.extend(getattr(st, "children", None) or [])
            return 0
        except Exception:
            return 0

    def _should_delay_buildup(self, ci, player, game) -> bool:
        """这张卡现在打不过对位、但**攒够同伴攻击就能打过** ⇒ 本回合先让别人打。

        用户规格（2026-09-26）：带「其他角色攻击时自己加攻」的卡要**合理判断攻击顺序**
        —— 先让同伴攻击把加攻攒起来，它自己排在后面。判据：
          ① 有这种加攻效果（单次 > 0）；
          ② 对位存在（直击没有「打不过」的问题，不延后）；
          ③ 现在正面打不过（`ci.power < facing.power`）；
          ④ 场上**还有其他可攻击的同伴**（否则延后就等于不攻击）；
          ⑤ 加上「同伴数 × 单次加攻」后确实能打过。
        """
        try:
            gain = self._on_other_attacks_gain(ci)
            if gain <= 0:
                return False
            my_pos = None
            for _p in CENTER_STAGE:
                if player.stage.get(_p) is ci:
                    my_pos = _p
                    break
            if my_pos is None:
                return False
            facing = game.front_facing(player, my_pos)
            if facing is None:
                return False
            if int(getattr(ci, "power", 0) or 0) >= int(getattr(facing, "power", 0) or 0):
                return False
            others = 0
            for _p in CENTER_STAGE:
                _c = player.stage.get(_p)
                if _c is not None and _c is not ci \
                        and str(getattr(_c, "state", "") or "") == "stand":
                    others += 1
            if others <= 0:
                return False
            return (int(getattr(ci, "power", 0) or 0) + gain * others
                    > int(getattr(facing, "power", 0) or 0))
        except Exception:
            return False

    def _is_reverse_pull(self, ci: CardInstance) -> bool:
        """击倒拉后效果：OnReverseOpponent 且效果会把角色放到前排/舞台
        （拉后排/休息室角色上前），有此类效果的角色不宜作为第一次攻击。"""
        for ab in ci.card.abilities:
            if "OnReverseOpponent" in (ab.trigger or ""):
                for st in ab.body:
                    if st.op in ("PlaceOnStage", "MoveCard", "MoveCards") \
                            and "stage" in " ".join(st.args).lower():
                        return True
        return False

    def _is_self_harm_attacker(self, ci: CardInstance) -> bool:
        """这张卡攻击时会不会横置/送走**自己前排**的角色（用户第 7 条的次序约束对象）。

        判定走 `abilities.has_attack_self_harm`（OnAttack 能力 + 自伤算子/选自己舞台角色+移出），
        按卡号缓存——同一次对局里同一张卡的答案不会变。
        """
        cache = getattr(self, "_sh_cache", None)
        if cache is None:
            cache = self._sh_cache = {}
        key = getattr(getattr(ci, "card", None), "card_id", "") or id(ci)
        hit = cache.get(key)
        if hit is None:
            try:
                hit = bool(has_attack_self_harm(ci))
            except Exception:
                hit = False
            cache[key] = hit
        return hit

    def _selfharm_should_defer(self, ci: CardInstance, attackers: List[CardInstance],
                               player: PlayerState) -> bool:
        """自伤型攻击者现在该不该让别人先打。

        约束来源（用户原话）：「有会使自己前排角色离场或横置效果的攻击角色，攻击顺序不能
        早于效果目标的攻击顺序」。它的效果目标就是「还没出手的前排同伴」——先让别人打完，
        效果才只能挑到「已经打过的」人（损失最小）。

        死锁保护：只让「非自伤型」的待攻者构成等待理由；若剩下的人全是自伤型，就直接出手
        （否则整回合可能一次都不攻击）。
        """
        for other in attackers:
            if other is ci:
                continue
            if _pos(player, other) in BACK_STAGE:
                continue        # 后排（含 BackRowDirectAttack）不占前排次序
            if not self._is_self_harm_attacker(other):
                return True
        return False

    _ONPLAY_TRAIT_RE = None

    def _climax_cost_combo_in_back(self) -> int:
        """后排（3/4）已有几张「cost 要把高潮送休息室」的联动人（用户规格①）。"""
        n = 0
        for pos in BACK_STAGE:
            ci = self.player.stage.get(pos)
            if ci is None:
                continue
            try:
                if self._combo_cost_uses_climax(ci):
                    n += 1
            except Exception:
                pass
        return n

    def _onplay_stage_need(self, ci):
        """这张卡的**登场效果**要求「场上还有 N 个（带某特征的）角色」时返回
        `(need, trait, mode)`；没有这类条件返回 `(0, "", "")`。

        用户规格②（2026-09-26）：「如果卡牌登场效果中有场上有 N 个角色才能触发的效果，
        这张卡的出场顺序尽量满足条件要求」⇒ 先铺满足条件的人，再出它。
        实测形态：
          * jp：`OtherCharsWithTrait <N> OrMore HasTrait <trait>`（535 处）、
            `MyCharsWithTrait <N> OrMore HasTrait <trait>`（14 处）
          * csm：`StageContains <N> [Other] [&& HasTrait <trait>]`（`CSM/S96-T06` 4 个）
        不认 `AllMyCharsHaveTrait`（"所有角色都有某特征"没法靠数量凑，硬拖顺序没意义）。
        """
        import re as _re
        best = (0, "", "")
        try:
            abilities = (getattr(getattr(ci, "card", ci), "abilities", None) or []) \
                + list(getattr(ci, "extra_abilities", None) or [])
        except Exception:
            return best
        for ab in abilities:
            trig = str(getattr(ab, "trigger", "") or "")
            if "OnPlay" not in trig:
                continue
            stack = list(getattr(ab, "body", None) or [])
            while stack:
                st = stack.pop()
                blob = " ".join(str(x) for x in (getattr(st, "args", None) or []))
                for pat, mode in ((r"OtherCharsWithTrait\s+(\d+)\s+OrMore", "other"),
                                  (r"MyCharsWithTrait\s+(\d+)\s+OrMore", "mine"),
                                  (r"StageContains\s+(\d+)", "stage")):
                    m = _re.search(pat, blob)
                    if not m:
                        continue
                    need = int(m.group(1))
                    trait = ""
                    mt = _re.search(r"HasTrait\s+([^&|]+(?:\|[^&|]+)*)", blob)
                    if mt:
                        trait = mt.group(1).strip()
                    if need > best[0]:
                        best = (need, trait, mode)
                    break
                stack.extend(getattr(st, "children", None) or [])
        return best

    def _onplay_need_met(self, ci) -> bool:
        """登场效果的「场上 N 个角色」条件现在（算上这张卡上场后）满足了吗。"""
        need, trait, mode = self._onplay_stage_need(ci)
        if not need:
            return True
        try:
            mine = list(self.view.my_chars)
        except Exception:
            return True

        def _has(c):
            if not trait:
                return True
            try:
                return self._cond_match("HasTrait " + trait, card=getattr(c, "card", c))
            except Exception:
                return True

        others = [c for c in mine if c is not ci]
        if mode == "other":
            return sum(1 for c in others if _has(c)) >= need
        # mine / stage：把自己算进去（登场后自己就在场上）
        return sum(1 for c in mine if _has(c)) + (0 if ci in mine else 1) >= need

    def _onplay_order_bonus(self, ci) -> float:
        """登场条件已满足 ⇒ 加分（现在就出，吃效果）；未满足 ⇒ 扣分（先铺条件）。"""
        if not getattr(self, "use_onplay_order", True):
            return 0.0
        try:
            if not self._onplay_stage_need(ci)[0]:
                return 0.0
            if self._onplay_need_met(ci):
                return float(self._param("onplay_need_bonus", SC_MAIN) or 0)
            return -float(self._param("onplay_need_penalty", SC_MAIN) or 0)
        except Exception:
            return 0.0

    def _backtype_swap_move(self):
        """前排是「后排型」、后排是「非后排型」⇒ 交换（用户规格③，2026-09-26）。

        后排型 = **统一分类** `_backrow_class`（联动 / 集中 / 应援 / 检索型起动能力）——
        必须和后排落位用同一把尺：早先用 `_is_back_support or _is_back_combo` 时，
        **应援被当成「非后排型」**（那个 helper 刻意排除 cont 应援）⇒ 实测日志里
        「位置 2 的 雷电 与位置 4 的 ST AR-15 交换」把应援推到了前排。
        **排除斩杀联动人**：`_front_attack_align_move` 会刻意把竖立的斩杀人换到前排攻击位
        （用户规格），这里再换回去会振荡。
        只换**竖立**的非后排型角色（横置的搬上来也打不了）。
        返回 `(前排位置, 后排位置)`；`("move", frm, to)` 在 `to` 有人时是**交换**语义。
        """
        if not getattr(self, "use_backtype_swap", True):
            return None
        try:
            p = self.player
            for fp in CENTER_STAGE:
                fc = p.stage.get(fp)
                if fc is None:
                    continue
                if not self._backrow_class(fc):
                    continue
                if self._is_kill_combo(fc):
                    continue                     # 斩杀人优先占前排（另一条规格）
                for bp in BACK_STAGE:
                    bc = p.stage.get(bp)
                    if bc is None:
                        continue
                    if str(getattr(bc, "state", "")) != "stand":
                        continue
                    if self._backrow_class(bc):
                        continue                     # 后排型留在后排
                    return (int(fp), int(bp))
        except Exception:
            pass
        return None

    _ACT_SUPPORT_OPS = ("SearchDeck", "SearchWaitingRoom", "SearchLocationForTargets",
                        "Salvage", "SearchMemory")

    def _is_act_support(self, ci) -> bool:
        """检索/回收型**起动能力**角色（用户旧规格：这类也属于该待在后排的卡）。"""
        try:
            for ab in act_abilities_of(ci):
                stack = list(getattr(ab, "body", None) or [])
                while stack:
                    st = stack.pop()
                    if str(getattr(st, "op", "") or "").startswith(self._ACT_SUPPORT_OPS):
                        return True
                    stack.extend(getattr(st, "children", None) or [])
        except Exception:
            pass
        return False

    def _backrow_class(self, ci) -> str:
        """这张卡算哪一类「后排型」（用户规格 2026-09-26 的优先级）：

            "combo"   —— 后排型联动（高潮联动，最高优先）
            "brain"   —— 集中（受 `use_brainstorm_hold` 约束）
            "assist"  —— 应援（cont Assist/GiveAll）
            "act"     —— 检索/回收型起动能力（用户旧规格「集中/检索该在后排」）
            ""        —— **不是后排型** ⇒ 不该占后排（如只给自己加攻的 UMP9），走前排规则
        """
        try:
            if self._is_back_combo(ci):
                return "combo"
            if self._is_brainstorm(ci) and self._brainstorm_back_ok(ci):
                return "brain"
            if self._cx_assist(ci):
                return "assist"
            if self._is_act_support(ci):
                return "act"
        except Exception:
            pass
        return ""

    def _assist_rank(self, ci):
        """应援的择优键：`(同列前列的助益, 卡面等级)`。

        用户：「后排如果已经有应援了，那就对比应援的等级，等级高的优先」⇒ 比强度（AI 同一
        口径 `_assist_lane_gain`：加值 × 目标等级，含翻盘价值），同强度再比卡面等级。
        """
        try:
            pos = None
            for bp in BACK_STAGE:
                if self.player.stage.get(bp) is None:
                    pos = bp
                    break
            gain = self._assist_lane_gain(ci, pos if pos is not None else 3)
        except Exception:
            gain = 0.0
        try:
            lv = int(getattr(getattr(ci, "card", ci), "level", 0) or 0)
        except Exception:
            lv = 0
        return (float(gain), lv)

    def _backrow_best_assist(self):
        """后排已有的应援里最强的那张（用于「等级高的优先」的比较），没有则 None。"""
        best = None
        for bp in BACK_STAGE:
            c = self.player.stage.get(bp)
            if c is None:
                continue
            try:
                if not self._cx_assist(c):
                    continue
            except Exception:
                continue
            if best is None or self._assist_rank(c) > self._assist_rank(best):
                best = c
        return best

    def _cx_assist(self, ci) -> bool:
        """应援型（cont + Assist/GiveAll）—— 「这张卡另有需要在后排的效果」的判据之一。"""
        for ab in (getattr(getattr(ci, "card", ci), "abilities", None) or []):
            if getattr(ab, "kind", "") == "cont" \
                    and getattr(ab, "trigger", "") in ("Assist", "GiveAll"):
                return True
        return False

    def _brainstorm_back_ok(self, ci) -> bool:
        """集中（Brainstorm）卡现在能不能放进后排（用户规格 ①，2026-09-26）。

        用户原话：「如果本回合还不需要用集中效果（同一张卡的其他效果需要用的情况除外），
        那就不需要提前拍在后排」⇒ 满足任一条才进后排候选：

          (a) **本回合会用**它的集中 —— `_act_worth(ci, ab)`，与起能力分支同一套估值
              （费用 / 目标 / 收益门槛都算进去了）；
          (b) 同一张卡**另有需要在后排的效果** —— 应援（`_cx_assist`）或后排型联动
              （`_is_back_combo`）。

        关掉 `use_brainstorm_hold` ⇒ 直接 True（回到「集中优先铺后排」的旧行为）。
        """
        if not getattr(self, "use_brainstorm_hold", True):
            return True
        try:
            if self._cx_assist(ci) or self._is_back_combo(ci):
                return True
        except Exception:
            pass
        try:
            for ab in act_abilities_of(ci):
                try:
                    if self._act_worth(ci, ab):
                        return True
                except Exception:
                    continue
        except Exception:
            pass
        return False

    def _is_brainstorm(self, ci: CardInstance) -> bool:
        """集中（Brainstorm）：直接能力或通过效果获得集中能力的角色。"""
        for ab in ci.card.abilities:
            for st in ab.body:
                if st.op == "Brainstorm":
                    return True
                if st.op == "GainAbility" and "Brainstorm" in " ".join(st.args):
                    return True
        return False
    def _back_to_front_allowed(self, use_chars) -> bool:
        """允不允许「把后排角色弄上前排」。

        用户规格（2026-09-26）：「后排角色上前排的优先级应该小于其他所有前排角色」
        ⇒ 只要手牌里还有**能上前排的角色**（能出、非应援），就先用手牌补前排，
        不从后排搬人。诊断实测（`tools/_diag_back_to_front.py`）：先手第一回合会把
        `center_open` 清空（只放 1 个前排），而规则 2.7 不看 `center_open`，
        于是手牌还握着 `陨炎苏尔` 时却把后排的 AN-94 搬上前排。
        开关 `use_back_to_front_last`；关掉 ⇒ 回到旧行为。
        """
        if not getattr(self, "use_back_to_front_last", True):
            return True
        # 例外（用户 2026-09-19）：场上有「击倒横置拉后」或「把其他我方角色送回手牌」的角色时，
        # 后排角色**可以**上前排攻击 —— 打完能被拉回来/回手，不亏。
        if getattr(self, "use_pull_back_exception", True):
            try:
                if self._has_pull_back_ally():
                    return True
            except Exception:
                pass
        try:
            return not [c for c in (use_chars or []) if not self._cx_assist(c)]
        except Exception:
            return True

    def _front_ok(self, pool):
        """前排候选过滤：只要还有非应援角色，应援（cont Assist/GiveAll）就不上前排。

        应援的加值只作用于**其正前方**的前排角色（引擎里 `Assist` 只在 `pos in BACK_STAGE`
        时给 `BACKSTAGE_FRONT[pos]` 加力量）⇒ 把它放到前排，那份价值整场消失。
        用户 2026-09-26 实测：手牌有别的 0 级、后排还空着，却拿 `GFL/SZ11-010 ST AR-15`
        上前排（20 局 24 次）。开关 `use_assist_front_guard`；手牌只剩应援时照常返回，
        不阻断出牌。
        """
        if not getattr(self, "use_assist_front_guard", True):
            return pool
        try:
            _non = [c for c in pool if not self._cx_assist(c)]
            return _non if _non else pool
        except Exception:
            return pool

    def _clock_cost_blocked(self) -> bool:
        """**3 级 + 时计 6 张**（再吃 1 点就败北）⇒ **不使用以时计为 cost 的效果**
        （用户规格 2026-09-26：「3–6」= 3 级时计 6 张）。

        时计费会把时计推到 7 张 ⇒ 直接败北；此时宁可放弃这个效果。
        开关 `use_clock_cost_guard`（默认开）／消融 `+nockguard`。
        """
        try:
            if not getattr(self, "use_clock_cost_guard", True):
                return False
            p = self.player
            return (int(getattr(p, "level_number", 0) or 0) >= 3
                    and len(getattr(p, "clock", None) or []) >= 6)
        except Exception:
            return False

    def _is_heal_card(self, ci) -> bool:
        """这张卡是否有**回复**效果（用户规格 2026-09-26：「回血实际是指将时计区的卡
        移动到其他位置」）。

        jp 池把它解析成 `ClockTopToWaitingRoom`（例：`IMC/W41-005 城ヶ崎 美嘉`、
        `IMC/W41-080 神崎 蘭子`）；引擎侧另有等价的 `Heal` op。两种写法都认。
        （实测：全池 16736 张里 `Heal` 命中 **0** 张 ⇒ 只认 `Heal` 等于这条判据永不触发。）
        """
        try:
            seen = set()
            stack = [getattr(getattr(ci, "card", ci), "__dict__", None)]
            while stack:
                _o = stack.pop()
                if _o is None:
                    continue
                if isinstance(_o, (list, tuple, set)):
                    stack.extend(_o)
                    continue
                if isinstance(_o, dict):
                    stack.extend(_o.values())
                    continue
                if id(_o) in seen:
                    continue
                seen.add(id(_o))
                _op = str(getattr(_o, "op", ""))
                if _op == "Heal":
                    return True
                # 回复 = **把时计区的卡移到别处**（用户规格 2026-09-26）。jp 池实测变体：
                #   ClockTopToWaitingRoom / ClockTopToStock / ClockTopToWaitingRoomUpTo /
                #   ClockToHandSwap / SendClockBottomToWaitingRoom / ClockSelectToHand /
                #   ClockTopToHand / ClockBottomToStock / SendClockBottomToWaitingRoomUpTo /
                #   ClockBottomSwapWR / SwapClockTopWithWaitingRoom …
                # 排除：往时计里放（…ToClock / HandToClock / DeckTopToClock）、
                #       只重排（ReorderClock）、以及**对手**的时计（Opponent… / ChooseOpponent…）。
                if _op.startswith(("Opponent", "ChooseOpponent")) or _op == "ReorderClock":
                    continue
                if "Clock" in _op and "ToClock" not in _op \
                        and any(z in _op for z in ("WaitingRoom", "WR", "Stock", "Hand")):
                    return True
                _d = getattr(_o, "__dict__", None)
                if isinstance(_d, dict):
                    stack.append(_d)
                _ch = getattr(_o, "children", None)
                if _ch:
                    stack.append(_ch)
            return False
        except Exception:
            return False

    def _onstage_fetch_available(self) -> bool:
        """场上有没有**当回合能发动**的调度类**起动效果**（用户规格 2026-09-26：
        「调度也包括场上的起效果在内」）。

        判据：`act` 能力体（**深度遍历**，含 children）里含检索 / 回收 / 抽牌类 op，
        且该角色**站立**（起动效果要横置自己 ⇒ 已横置的当回合用不了）。
        """
        def _walk(obj, acc, depth=0, seen=None):
            seen = set() if seen is None else seen
            if depth > 8 or obj is None or id(obj) in seen:
                return
            seen.add(id(obj))
            if isinstance(obj, (list, tuple, set)):
                for x in obj:
                    _walk(x, acc, depth + 1, seen)
                return
            if isinstance(obj, dict):
                for x in obj.values():
                    _walk(x, acc, depth + 1, seen)
                return
            _op = str(getattr(obj, "op", "") or "")
            if _op:
                acc.append((_op, [str(a) for a in (getattr(obj, "args", None) or [])]))
            _d = getattr(obj, "__dict__", None)
            if isinstance(_d, dict):
                _walk(_d, acc, depth + 1, seen)
            _ch = getattr(obj, "children", None)
            if _ch:
                _walk(_ch, acc, depth + 1, seen)

        try:
            p = self.player
            _stk = len(getattr(p, "stock", None) or [])
            for c in p.all_stage_chars():
                if str(getattr(c, "state", "")) != "stand":
                    continue
                for ab in (getattr(getattr(c, "card", c), "abilities", None) or []):
                    if str(getattr(ab, "kind", "")) != "act":
                        continue
                    _cost, _body = [], []
                    _walk(getattr(ab, "cost", None) or [], _cost)
                    _walk(getattr(ab, "body", None) or [], _body)
                    _need = 0
                    for _op, _args in _cost:
                        if _op != "PayCost":
                            continue
                        for _a in _args:
                            if _a.isdigit():
                                _need = int(_a)
                                break
                        break
                    if _need > _stk:
                        continue
                    for _op, _args in _body:
                        if _op.startswith(("Search", "Salvage", "Draw", "Bond")):
                            return True
            return False
        except Exception:
            return False

    def _fetch_available(self) -> bool:
        """当回合还有**计划内可用的调度手段**吗（手牌登场调度 + 场上起效果）。"""
        try:
            return bool(self._fetch_card_in_hand() or self._onstage_fetch_available())
        except Exception:
            return False

    def _front_fetch_order_bonus(self, c) -> float:
        """用户规格（2026-09-26）：**使用完所有计划内的调度效果后，再从手牌出前排打手**。

        · 手牌里还有「登场检索 / 调度」卡没走 ⇒ 纯前排打手**降权**（让调度先走）；
        · **例外**：这张打手**自己就带调度效果** ⇒ 不降权（它既是打手也是调度）。
        开关 `use_fetch_before_front`（默认开）／消融 `+nofetchfirst`。
        """
        try:
            # 注（2026-09-26）：暂**默认关** —— 直接开启会让 `_verify_074_line`（074 的调度线）
            # 回归失败：该场景里 074 本身是调度卡，但手牌还有别的调度卡 ⇒ 打手降权改变了
            # 原定的"先出 074"顺序。要启用需先定收窄口径（例如只对本回合真能发动的调度卡降权）。
            if not getattr(self, "use_fetch_before_front", True):
                return 0.0
            if self._has_fetch_effect(c):
                return 0.0
            if self._fetch_available():
                return -FRONT_AFTER_FETCH_PENALTY
            return 0.0
        except Exception:
            return 0.0

    def _fetch_card_in_hand(self) -> bool:
        """手牌里有没有**当回合计划使用**的「登场检索 / 调度」卡（用户口径：计划 = 当回合）。

        只算**当回合真打得出来**的（等级不超自己、费用付得起）——发不动的调度卡不该挡住
        前排打手。用于：① 回复卡 B 段收窄；② 「先用完调度效果再出前排打手」的降权判据。
        """
        try:
            p = self.player
            _lv = int(getattr(p, "level_number", 0) or 0)
            _stk = len(getattr(p, "stock", None) or [])
            for c in (getattr(p, "hand", None) or []):
                if not self._has_fetch_effect(c):
                    continue
                cd = getattr(c, "card", c)
                if int(getattr(cd, "level", 0) or 0) > _lv:
                    continue
                if int(getattr(cd, "cost", 0) or 0) > _stk:
                    continue
                return True
            return False
        except Exception:
            return False

    def _heal_priority(self) -> bool:
        """手牌里的**回复卡**是否该优先使用（用户规格 2026-09-26 **重写**）。

        三个条件**任一**成立即优先（回复 = `_is_heal_card()` 认的那些「时计区 → 别处」）：

          A. **血线 2–5**（时计 2~5 张）且**对方压缩率高**且我方**费用 ≥ 4** ——
             局面拖住了、我方能续命；
          B. **3 级以上且本回合没有斩杀联动计划**（`not _kill_set_ready()`）——
             打不成斩杀，那就把资源投在回复上；
          C. **3 级且时计 ≥ 6**（败北线）且**牌库 ≤ 5**（见底）—— 不回血就没了。

        开关 `use_low_deck_heal`（默认开）／消融 `+nolowdeckheal`。
        """
        if not getattr(self, "use_low_deck_heal", True):
            return False
        try:
            p = self.player
            _lv = int(getattr(p, "level_number", 0) or 0)
            _clk = len(getattr(p, "clock", None) or [])
            _stk = len(getattr(p, "stock", None) or [])
            _dk = len(getattr(p, "deck", None) or [])
            # A —— 对方压缩率高（`view.compression(False)` 是对方的压缩率）
            try:
                _oc = float(self.view.compression(False))
            except Exception:
                _oc = 0.0
            if 2 <= _clk <= 5 and _oc >= float(getattr(self, "heal_opp_comp_min", 0.5)) \
                    and _stk >= 4:
                return True
            # B —— 3 级以上、本回合**没有打斩杀联动的计划**。
            # 判据用 `_kill_window()`（斩杀准备窗口）的反面：**不能**用 `_kill_set_ready()`
            # 的反面 —— 那在 3 级几乎恒为 True，会让所有回复卡在 3 级一律加分，
            # 打乱既有的出牌/检索优先顺序（实测：`_verify_074_line` 等套件立刻回归失败）。
            if _lv >= 3 and getattr(self, "use_heal_b_lane", True):
                # 用户口径（2026-09-26）：「当回合没有打斩杀联动的计划」= **手里没有
                # 「斩杀人 + 它的联动潮」这对组合**（`_has_kill_climax_in_hand`）。
                try:
                    if (not self._has_kill_climax_in_hand()
                            and not self._fetch_available()):
                        return True   # 收窄：手里还有调度卡时回复卡不抢位
                except Exception:
                    pass
            # C —— 败北线 + 牌库见底
            if _lv >= 3 and _clk >= 6 and _dk <= 5:
                return True
            return False
        except Exception:
            return False

    def _low_deck_heal(self) -> bool:
        """牌库 ≤ 9 张 ⇒ 手牌里的**回复（Heal）**卡优先使用（用户规格 2026-09-26）。

        牌库见底意味着很快要刷新、节奏吃紧；回复（把时计区顶 1 张送休息室）此时既能
        拉回血线又能延缓败北 ⇒ 和有「时计 ≥ 3」的老条件并列，任一成立就给该卡加分。
        开关 `use_low_deck_heal`（默认开）／消融 `+nolowdeckheal`。
        """
        try:
            if not getattr(self, "use_low_deck_heal", True):
                return False
            p = self.player
            # 用户规格（2026-09-26 追加）：**牌库 ≤ 9 张也只在 3–6 血线**（= 3 级、时计 6 张，
            # 再吃 1 点就败北）时才优先回血 —— 平时牌库薄只是"快刷新"，不该为此改变出牌顺序。
            return (len(getattr(p, "deck", None) or []) <= 9
                    and int(getattr(p, "level_number", 0) or 0) >= 3
                    and len(getattr(p, "clock", None) or []) >= 6)
        except Exception:
            return False

    def _all_front_covered(self) -> bool:
        """我方**前列**是否全部打得过对位（用户规格 2026-09-26）。

        用于「返」的目标筛选：都能打过 ⇒ 对方前排不构成威胁，把它拿回手牌只是送对手
        资源 ⇒ **不把前列当目标**（`_wind_choice` 只在存在打不过的对位时才考虑前排）。
        对方某列空着 = 该列无威胁；我方该列空着或力量不占优 = 存在威胁。
        """
        try:
            p = self.player
            opp = self.game.other(p)
            for pos in CENTER_STAGE:
                d = opp.stage.get(pos)
                if d is None:
                    continue
                mine = p.stage.get(pos)
                if mine is None or self._live_power(mine) <= self._live_power(d):
                    return False
            return True
        except Exception:
            return False

    def _live_power(self, ci) -> int:
        """**实时力量** = 常驻力量 + 只到本回合结束的临时加攻（`power_bonus`）。

        用户规格（2026-09-26）：「实时力量也要算只到本回合结束的临时加攻」——
        用于「返」的目标选择（`_wind_choice`）：对手这回合已经打出的集中/事件 buff
        必须算进来，否则会把「其实打不过」的威胁误判成打得过。
        `_persistent_power`（留场判断用）保持原口径不变。
        开关 `use_wind_live_power`（默认开）／消融 `+nowindlive`。
        """
        try:
            if not getattr(self, "use_wind_live_power", True):
                return self._persistent_power(ci)
            return self._persistent_power(ci) + int(getattr(ci, "power_bonus", 0) or 0)
        except Exception:
            return 0

    def _is_support(self, ci: CardInstance) -> bool:
        """后排支援型角色：应援（Assist/Cont）或集中（Brainstorm）。"""
        for ab in ci.card.abilities:
            if ab.kind == "cont" and ab.trigger in ("Assist", "GiveAll"):
                return True
        return self._is_brainstorm(ci)

    def _act_one_shot_self_leave(self, ab) -> bool:
        """这个起动能力「用一次就把自己送走」吗（用户规格 2026-09-26）。

        `GFL/SZ11-004 AN-94`：`act: Discard[1, Any, SendSelf, BottomOfDeck] → SearchDeck 人形`
        —— 效果是检索，但代价是自己离场；这类卡不该被当成「站在后排靠起动能力
        吃饭」的卡（用户口径：不要当做后排卡）。
        """
        try:
            blob = (self._steps_flat(getattr(ab, "body", None) or [])
                    + " " + self._steps_flat(getattr(ab, "cost", None) or []))
            return ("SendSelf" in blob) or ("SelfToBottom" in blob)
        except Exception:
            return False

    def _has_front_hand_alt(self, ci) -> bool:
        """手牌里还有**别的能上前排的角色**吗（用户规格 2026-09-26）。

        「后排型角色在手牌还可以出角色的情况下，不要轻易推上去打」：只有手牌另有
        可出场的**非后排型**角色时才压低这张卡的前排意愿；手牌没别的选择时，推它
        上去是唯一解，不该再扣分。同名卡与同为后排型的卡都不算「别的选择」。
        """
        try:
            base = getattr(ci, "card", ci)
            _id = str(getattr(base, "card_id", "") or "")
            for c in (getattr(self.player, "hand", None) or []):
                if c is ci:
                    continue
                cb = getattr(c, "card", c)
                if not getattr(cb, "is_character", False):
                    continue
                if str(getattr(cb, "card_id", "") or "") == _id:
                    continue
                if self._is_back_support(c):
                    continue
                try:
                    if not self.view.can_play(cb):
                        continue
                except Exception:
                    pass
                return True
            return False
        except Exception:
            return False

    def _needs_own_rest_target(self, ci) -> bool:
        """发动这张卡的效果是否需要**横置自己场上另一个竖直角色**（用户规格 2026-09-26）。

        `CSM/S96-095`：费用是「(1) 手牌 1 张进休息室 + 其他《デビルハンター》/《悪魔》
        的【スタンド】角色 1 张【レスト】」⇒ 场上没有可横置对象时效果发不出来。
        """
        try:
            card = getattr(ci, "card", ci)
            for ab in getattr(card, "abilities", None) or []:
                blob = (self._steps_flat(getattr(ab, "cost", None) or [])
                        + " " + self._steps_flat(getattr(ab, "body", None) or []))
                if "Rest" not in blob:
                    continue
                if ("Other" in blob) or ("Standing" in blob) or ("Self" in blob):
                    return True
            return False
        except Exception:
            return False

    def _my_standing_chars(self):
        """自己**后排**上竖直的角色（可作为横置对象；用户规格 2026-09-26）。

        095 那类费用的原话是「其他你的【スタンド】的《…》角色 1 张【レスト】」，而用户
        口径明确要「竖直**后排**」⇒ 只看 `BACK_STAGE` 两格（原来这里是场内任意位置，
        前排的竖直角色不算「已准备好横置对象」）。
        """
        out = []
        try:
            p = self.player
            for _pos in BACK_STAGE:
                ci = p.stage.get(_pos)
                if ci is not None and str(getattr(ci, "state", "") or "") == "stand":
                    out.append(ci)
        except Exception:
            pass
        return out

    def _onplay_wr_recover_cond(self, ci):
        """这张卡「**登场时从休息室回收**」的目标条件（用户规格 2026-09-26）。

        `CSM/S96-029`：`auto/OnPlayHand: Question → SearchWaitingRoomForTarget(
        HasTrait デビルハンター||悪魔) → ChooseCharacterFromTargets → MoveCard(Hand)`。
        注意实现在 `Question` 的 children 里 ⇒ 必须**深扫**（`_has_op` 只看顶层会漏，
        实测 `_has_op(029, "SearchWaitingRoomForTarget")` = False）。
        返回条件串（多个用 `||` 连接），没有这类效果则 None。
        """
        try:
            card = getattr(ci, "card", ci)
            for ab in getattr(card, "abilities", None) or []:
                if "OnPlay" not in str(getattr(ab, "trigger", "") or ""):
                    continue
                conds = []
                stack = list(getattr(ab, "body", None) or [])
                while stack:
                    st = stack.pop()
                    if str(getattr(st, "op", "")) in ("SearchWaitingRoomForTarget",
                                                      "SearchWaitingRoom"):
                        args = [str(a) for a in (getattr(st, "args", None) or [])]
                        if args:
                            conds.append(" ".join(args))
                    stack.extend(getattr(st, "children", None) or [])
                if conds:
                    return " || ".join(conds)
            return None
        except Exception:
            return None

    def _recover_target_in_clock(self, ci) -> bool:
        """这张「登场回收人」要回收的卡，现在是不是**卡在时计区顶**（用户规格 2026-09-26）。

        引擎口径：`clock[-1]` = 时计区**顶**（最后放入；`ws/battle.py::325`、
        `ws/effects.py::1176` 同款）。休息室已有同名卡时不需要为了回收而先回血。
        """
        try:
            cond = self._onplay_wr_recover_cond(ci)
            if not cond:
                return False
            p = self.player
            clock = list(getattr(p, "clock", None) or [])
            if not clock:
                return False
            top = getattr(clock[-1], "card", clock[-1])
            base = getattr(ci, "card", ci)
            my_id = str(getattr(base, "card_id", "") or "")
            top_id = str(getattr(top, "card_id", "") or "")
            # 用户口径的第三个前提：**休息室没有同名卡**（已经有了就不必为回收而回血）。
            wr = list(getattr(p, "waiting_room", None) or [])
            if my_id and any(str(getattr(getattr(c, "card", c), "card_id", "") or "") == my_id
                             for c in wr):
                return False
            if my_id and top_id == my_id:
                return True
            return bool(self._task_target_matches(top, cond))
        except Exception:
            return False

    def _heal_card_playable_in_hand(self):
        """手牌里当回合**真能打出**的回血卡。"""
        out = []
        try:
            for c in (getattr(self.player, "hand", None) or []):
                if not self._is_heal_card(c):
                    continue
                try:
                    if not self.view.can_play(getattr(c, "card", c)):
                        continue
                except Exception:
                    pass
                out.append(c)
        except Exception:
            pass
        return out

    def _heal_unlocks_recover(self) -> bool:
        """先回血能不能让手牌某张「登场回收人」的回收目标出现（用户规格 2026-09-26）。

        场景：手牌有 029、休息室没有 029、时计区**顶**是 029 ⇒ 先登场 083
        （`ClockTopToWaitingRoomUpTo`：时计顶 1 张进休息室）把那张 029 送进休息室，
        再登场 029 时 OnPlay 就能回收它 —— 一次动作同时拿到**回血**与**回收**。
        """
        try:
            if not self._heal_card_playable_in_hand():
                return False
            return any(self._recover_target_in_clock(c)
                       for c in (getattr(self.player, "hand", None) or []))
        except Exception:
            return False

    def _front_ready(self) -> bool:
        """前排是否已经站够（用户规格 2026-09-26）。

        0 级时前排一旦满足了，就不该再为「凑人数」而出那些**登场效果发不出来**的角色
        （费用不够 / 效果不值得）。阈值 `lv0_front_ready_min`（默认 2）。
        """
        try:
            n = 0
            for _p in CENTER_STAGE:
                if self.player.stage.get(_p) is not None:
                    n += 1
            return n >= int(getattr(self, "lv0_front_ready_min", 2) or 2)
        except Exception:
            return False

    def _onplay_unusable_now(self, ci) -> bool:
        """这张卡**登场回合发不出它的登场效果**吗（用户规格 2026-09-26）。

        两种情形（任一成立即算「发不出」）：
          ① 登场效果要付费（`PayCost` 或卡面费用）而当前库存不够；
          ② 登场效果没有可用目标（如检索但牌库里没目标）⇒ 不值得发动。
        没有任何 `OnPlay*` 能力的卡不算（纯站场打手登场本身就是它的用途）。
        """
        try:
            card = getattr(ci, "card", ci)
            for ab in (getattr(card, "abilities", None) or []):
                if "OnPlay" not in str(getattr(ab, "trigger", "") or ""):
                    continue
                pay = 0
                stack = list(getattr(ab, "body", None) or [])
                while stack:
                    st = stack.pop()
                    if str(getattr(st, "op", "")) == "PayCost":
                        for _a in (getattr(st, "args", None) or []):
                            try:
                                pay = max(pay, int(_a))
                            except Exception:
                                pass
                    stack.extend(getattr(st, "children", None) or [])
                try:
                    need = max(0, int(getattr(card, "cost", 0) or 0)) + pay
                except Exception:
                    need = pay
                if need > len(list(getattr(self.player, "stock", None) or [])):
                    return True
                if not self._effect_has_targets(ci, ab):
                    return True
            return False
        except Exception:
            return False

    def _leave_clock_actor(self, ci) -> bool:
        """这张卡是否「**被送去休息室时**触发、且会把卡放进**时计区**」的效果载体。

        用户规格（2026-09-26）：这类卡可以**被主动覆盖**（用手牌角色打到它的位置 ⇒ 它进
        休息室 ⇒ 触发该效果）⇒ cost 往时计区放卡 ⇒ 时钟被推过 7 ⇒ 触发升级（踩线）。
        判据：`OnSentFromStageToWaitingRoom` 触发 **且** cost/body 里含 `ToClock` 类 op。
        """
        try:
            card = getattr(ci, "card", ci)
            for ab in (getattr(card, "abilities", None) or []):
                if "OnSentFromStageToWaitingRoom" not in str(getattr(ab, "trigger", "") or ""):
                    continue
                _blob = (self._steps_flat(getattr(ab, "cost", None) or [])
                         + " " + self._steps_flat(getattr(ab, "body", None) or []))
                if "ToClock" in _blob or '["Clock"]' in _blob or " Clock" in _blob:
                    return True
            return False
        except Exception:
            return False

    def _needs_fill_rest_target(self) -> bool:
        """手牌有「需要横置对象」的打手，但场上一个竖直角色都没有 ⇒ 先补一个人。"""
        try:
            hand = list(getattr(self.player, "hand", None) or [])
            if not any(self._needs_own_rest_target(c) for c in hand):
                return False
            return not self._my_standing_chars()
        except Exception:
            return False

    def _is_lv0_fighter(self, ci) -> bool:
        """0 级打手：低等级前排角色，且不当联动件、不靠起动能力吃饭。

        用户规格（2026-09-26）：效果「从休息室选卡放进费用区**底部**」时优先选它 ——
        这类卡在休息室里是最合适的费用材料（把它变成 1 点费用，损失最小）。
        排除：非角色 / 等级非 0 / 后排支援型（`_is_back_support`）/ 联动人 /
        斩杀联动人 / 资源型打手（`_is_res_fighter`）。
        """
        try:
            base = getattr(ci, "card", ci)
            if not getattr(base, "is_character", False):
                return False
            if int(getattr(base, "level", 0) or 0) != 0:
                return False
            if self._is_back_support(ci):
                return False
            if self._has_combo_ability(ci) or self._is_kill_combo(ci):
                return False
            if self._is_res_fighter(ci):
                return False
            return True
        except Exception:
            return False

    def _is_back_support(self, ci) -> bool:
        """后排型支援卡：靠**起动能力**（集中/检索）吃饭的角色。

        只认起动能力。早先版本把 cont 的应援（Assist/GiveAll）也算进来，
        但那是「登场时给前排加力量」的持续效果——它在手牌里、在后排、
        在场上都成立，把这种卡放前排并不損失任何东西。why_v2 实测：
        ST AR-15（应援卡）每次上前排都被白扣 2.5 分，而它上前排本身没错。
        引擎里起动能力就是非 cont 的那些能力（act_abilities_of 只收非 cont）。
        """
        # **只认起动能力（act）**（2026-09-26 修）：这里原先遍历所有非 cont 能力，
        # 于是「OnPlay 检索」型角色（实测 `GFL/SZ11-021 雷电`：登场时从手牌拉人）也被当成
        # 「靠起动能力吃饭的后排型」⇒ 既被 −2.5 压低前排意愿，又被规格③换到后排。
        # 与 docstring 一致：起动能力 = `kind == "act"`（`ws/abilities.py::act_abilities_of`）。
        # 入参兼容**卡片实例或卡面对象**（卡池里的 `Card` 也能判；否则异常被吞 ⇒
        # 误判成「不是后排型」，遍历卡池的调用会静默走错分支）。
        for ab in getattr(getattr(ci, "card", ci), "abilities", None) or []:
            if getattr(ab, "kind", "") != "act":
                continue
            # 用户规格（2026-09-26）：用一次就把自己送走的起动效果（`GFL/SZ11-004`）
            # 不算「站在后排靠起动能力吃饭」—— 用完就走，不该被当成后排卡。
            if (getattr(self, "use_one_shot_act_not_back", True)
                    and self._act_one_shot_self_leave(ab)):
                continue
            if "Brainstorm" in str(ab.trigger):
                return True
            for st in getattr(ab, "body", None) or []:
                op = getattr(st, "op", "")
                if op == "Brainstorm":
                    return True
                if op.startswith("Search"):
                    return True
        return False
    def _has_op(self, ci: CardInstance, op: str) -> bool:
        """卡片能力体中是否包含指定操作（如 Brainstorm / SearchDeck / Heal）。"""
        for ab in ci.card.abilities:
            for st in ab.body:
                if st.op == op:
                    return True
        return False

    def _card_value(self, ci: CardInstance) -> int:
        c = ci.card
        view = self.view
        v = 0
        if c.is_character:
            v += c.power // 100
            v += c.level * 50
            if c.level > view.my_level:
                v -= 400
            if c.color and c.level > 0 and not view.has_color(c.color):
                v -= 300
            # 当前无法使用的角色（等级/颜色/费用不满足）：优先丢弃
            if not view.can_play(c):
                v -= 500
        elif c.is_climax:
            v += 40
            # 有联动角色在场/在手牌的高潮卡保留（丢弃时优先丢非联动高潮）
            if self._combo_partner(c):
                v += 60
        elif c.is_event:
            v += 60
        v += self._prio(ci, "keep")   # 配置：保留优先级（丢弃/时计排序）
        return v

    def _climax_aliases(self, base) -> list:
        """高潮卡候选名：当前名 + 别名（CN 覆盖时保留的 EN 原名——能力体里的
        If ['Climax', ...] 等条件可能按原语言书写，需双向匹配）。"""
        names = [getattr(base, "name", "")]
        for a in getattr(base, "aliases", []) or []:
            if a not in names:
                names.append(a)
        return names

    def _combo_partner(self, climax, deep: bool = False) -> bool:
        """是否有角色能联动这张高潮——仅限效果指定了具体高潮名的真联动
        （OnSpecificClimaxPlay / If ['Climax', 高潮名] 等）；按潮的种类触发的不算。

        `deep=True` 时把**牌库**里的联动人也算进来：搜卡/换牌时联动人往往还没上手，
        只认「场上+手牌」会把配套潮当成普通潮（40 分）先拿走或弃掉——实测「有联动人
        却无潮」占 21% 的回合，这是其中一条来源。
        """
        base = getattr(climax, "card", climax)   # 兼容 Card / CardInstance
        names = self._climax_aliases(base)
        pool = list(self.view.my_chars) + list(self.view.my_hand)
        if deep:
            try:
                pool += list(self.view.cards_of("deck"))
            except Exception:
                pass
        for ci in pool:
            cnames = self._combo_climax_names(ci)
            if any(n in cnames for n in names):
                return True
        return False

    def _climax_matches_field(self, climax) -> bool:
        """这张高潮是否有场上联动人（场上有角色指定了该高潮名，或配置 combo
        中该高潮与场上角色配对）。"""
        base = getattr(climax, "card", climax)
        names = self._climax_aliases(base)
        for ci in self.view.my_chars:
            cnames = self._combo_climax_names(ci)
            if any(n in cnames for n in names):
                if not getattr(self, "combo_ready_gate", True) \
                        or self._combo_ready_for_climax(ci, climax):
                    return True
        # 配置 combo：高潮卡与场上某角色同属一个 combo
        cid = getattr(base, "card_id", "")
        combos = getattr(getattr(self, "profile", None), "combo_id_sets", None)
        if combos and cid:
            field_ids = {ci.card.card_id for ci in self.view.my_chars}
            for s in combos:
                if cid in s and s & field_ids:
                    return True
        return False

    def _combo_ready_for_climax(self, ci, climax) -> bool:
        """场上的这张联动人「真的能用这张潮」吗。

        光看潮名匹配是不够的：联动能力自己还可能带其它条件，例如 In a Break, Himeno
        的 StartAttackPhase 除了要高潮区有 Top Secret Alliance，还要求
        `StageContains 2 Other && HasTrait …`（人数 + 特征）。只因为「有角色指定了
        该潮名」就开潮，在那些条件凑不齐时就是白开一张潮（实测那个联动 162 次
        触发全部不满足条件）。

        只检查与潮名无关的那些顶层 If；潮名条件本身（If [Climax, …]）跳过。
        解析不了的条件保守视为成立（宁可多开，不要因为解析失败就不开）。
        """
        base = getattr(climax, "card", climax)
        names = self._climax_aliases(base)
        try:
            from .effects import EffectContext, _eval
        except Exception:
            return True
        # 入参兼容**卡片实例或卡对象**（卡池里的 `Card` 也能判；否则异常被吞 ⇒ 误判成
        # 「不是后排型」，`_deck_has_front_res_combo` 这类遍历卡池的调用会静默走错分支）。
        for ab in getattr(getattr(ci, "card", ci), "abilities", None) or []:
            try:
                cnames = self._ab_combo_climax_names(ab)
            except Exception:
                cnames = set()
            if not cnames or not any(n in cnames for n in names):
                continue
            for st in (getattr(ab, "body", None) or []):
                if getattr(st, "op", "") not in ("If", "IfTarget", "IfOther",
                                                  "IfTargetAll"):
                    continue
                args = [str(x) for x in (getattr(st, "args", None) or [])]
                if not args:
                    continue
                cond = " ".join(args)
                if re.search(r"\bNot\s+Climax\b", cond):
                    continue          # 否定式潮名条件，摘掉会改变语义
                # 潮名子条件（`Climax <名>`，与其它条件用 && / || 相连）调用方已经
                # 匹配过了，这里摘掉它，只评估剩下的条件。
                # 用户实战（2026-09-26）：jp 把联动条件写成**连写**的 `ClimaxInZone 覚悟の抜刀`
                #   ⇒ 原先只认 `Climax\s+<名>` 的模式摘不掉它 ⇒ 它被当成前置条件求值
                #   「潮在不在高潮区」，而开潮之前当然不在 ⇒ 该潮永远开不出来（手牌有潮也不开）。
                rest = re.sub(
                    r"(?:^|&&|\|\|)\s*(?:Climax|ClimaxInZone)\s+[^&|]+?"
                    r"(?=\s*(?:&&|\|\||$))",
                    " ", cond)
                rest = re.sub(r"^\s*(?:&&|\|\|)\s*", "", rest.strip())
                rest = re.sub(r"\s*(?:&&|\|\|)\s*$", "", rest).strip()
                if not rest:
                    continue          # 整个条件就是潮名本身
                try:
                    ctx = EffectContext(self.game, self.player, ci, self)
                    if not _eval(ctx, rest, that=ci):
                        return False
                except Exception:
                    continue          # 解析不了 → 保守放行
        return True
    def _effective_level(self, ci: CardInstance) -> int:
        """等效等级：考虑 LoseLevel（减等级）效果——等级 2 时可出某些 3 级人。"""
        lvl = ci.card.level
        for ab in ci.card.abilities:
            for st in ab.body:
                if st.op == "LoseLevel" and st.args and st.args[0].isdigit():
                    lvl -= int(st.args[0])
        return max(0, lvl)

    def _is_back_card(self, ci) -> bool:
        """后排型**角色**卡：集中 / 应援 / 检索型起动能力驱动，不靠力量吃饭。

        必须同时是角色卡 —— 高潮、事件不该落进这个分类（``_is_support`` 本身不查
        ``is_character``，直接用它会把高潮卡也归成后排卡）。
        """
        c = getattr(ci, "card", None)
        if c is None or not getattr(c, "is_character", False):
            return False
        try:
            return bool(self._is_support(ci))
        except Exception:
            return False

    def _score_power(self, ci, for_front: bool) -> int:
        """出场评分用的力量：把**卡牌自身的持续加攻**算进来（条件可满足时）。

        用户 2026-09-19 规格：「力量评估要加上卡牌自身的效果加攻（条件可满足的情况下，
        比如场上已经有中央加攻角色，评估时就不会再算其他的中央加攻效果）」。
        ⇒ 用 `_power_at(ci, pos)`（卡面 + 位置限定 cont 加成 + 登场自我强化 + GiveAll 光环），
        位置取「**可用位置里最大的**」：优先空位，没空位才退化为全体位置取最大 ——
        于是"中央已被占"时，站中央才生效的加成**不会被算进来**（位置不匹配）。
        开关 `use_power_at_score`（默认开）／消融 `+nopoweratscore`。
        """
        try:
            _card = getattr(ci, "card", ci)
            _base = int(getattr(_card, "power", 0) or 0)
        except Exception:
            _base = 0
        if not getattr(self, "use_power_at_score", True):
            return _base
        try:
            p = self.player
            _all = list(CENTER_STAGE) if for_front else list(BACK_STAGE)
            _spots = [x for x in _all if p.stage.get(x) is None] or _all
            return max(int(self._power_at(ci, x) or 0) for x in _spots)
        except Exception:
            return _base

    def _char_value(self, ci: CardInstance, for_front: bool = False) -> int:
        c = ci.card
        view = self.view      # 只读快照（本函数内复用，避免重复构造）
        # 高等级卡的强度加成：等级 2/3 的角色通常更强（高 power / 强力效果），
        # 避免 cost 惩罚把高费高等级卡的价值算成负数导致 AI 永远不出 2/3 级卡
        # 前后排分类：后排卡（集中 / 应援 / 检索型）本来就不上前排打人，力量对它们
        # 是无关项 —— 按力量打分只会让它们系统性低估、永远被前排强卡挤掉。
        # 所以后排卡去掉力量项，改看它能提供什么效果（与 _back_value 同源）。
        _is_back = False
        try:
            _is_back = self._is_back_card(ci)
        except Exception:
            _is_back = False
        v = -(c.cost * 40)
        # 前排口径下「效果价值折算」的权重（×100）：用户 2026-09-19 选项 1
        # 「前排优先看力量」⇒ **默认 0**（不计折算）；设 100 恢复旧行为。
        _fw = 1.0
        if for_front:
            # 实例属性优先（探针 / +frontfx<N> 用），否则读参数表（×100）
            _fwa = getattr(self, "front_effect_w", None)
            if _fwa is not None:
                try:
                    _fw = float(_fwa) / 100.0
                except Exception:
                    _fw = 0.0
            else:
                try:
                    _fw = float(self._param("front_effect_w", SC_MAIN) or 0) / 100.0
                except Exception:
                    _fw = 0.0
        _pw = self._score_power(ci, for_front)   # 含自身 cont 加攻／登场自我强化／GiveAll 光环
        if _is_back:
            if for_front:
                # 前排口径：后排型也**按打手算力量**（它上前排就是去攻击/挡刀的），
                # 再按 _fw 叠加效果价值折算（默认 0 = 完全不加）。缺了这一步，
                # _fw=0 时后排型上前排会只剩等级加成（实测 RO635 掉到 100、被过度惩罚）。
                v += _pw // 100
            try:
                v += int(max(0, self._back_value(ci) - 30) // 2 * _fw)
            except Exception:
                pass
        else:
            v += _pw // 100
        if _is_back and for_front:
            # 后排型卡上前排时：力量项照算（它能攻击、能挡刀），但也带上它的效果
            # 价值 —— 用户策略：前排人数不足时后排型卡也可以上前排攻击。
            try:
                if getattr(self, "use_assist_front_guard", True) and self._cx_assist(ci):
                    # 应援是个例外：它的加值只作用于**其正前方**的前排角色
                    # （`ws/abilities.py`：只有 `pos in BACK_STAGE` 才给 BACKSTAGE_FRONT 加力），
                    # 放前排等于那份价值整场消失 ⇒ 上前排就按**打手**评估：补力量项，
                    # 不把应援价值折算成前排分。（此处原先连力量项都没有，与上面注释相反；
                    # 实测 `GFL/SZ11-010 ST AR-15`：应援卡 3000 力量、`_char_value` 只有 -330。）
                    # 应援上前排：力量项**已在上面**（_is_back and for_front）加过，
                    # 这里不再补 —— 早先两处都加，导致力量被算两遍（实测差 30 分）。
                    pass
                else:
                    v += int(max(0, self._back_value(ci) - 30) // 3 * _fw)
            except Exception:
                pass
        # 白板保护：效果要求「场上还有**其他**角色」，而现在场上一个人都没有
        # （出了它仍然没有对象）→ 效果空发。用户指出：`Why so Delicate? Power` 的
        # OnAttack 是「把你的另一个角色送进费用区」，没有同伴时等于白板。
        try:
            # 用户策略（跟后排有没有人无关）：
            #   有**其他前排**角色 → 效果有对象、送前排不亏 → 正常出；
            #   没有其他前排、但**手里也没有别的角色能出**（它是唯一的选择）
            #     → 也打出来，有个人站着能攻击总比空位强；
            #   没有其他前排、手里还有别的角色可出 → 才让它往后排。
            _other_front = False
            for _c in self.player.all_stage_chars():
                if _c is ci:
                    continue
                try:
                    if _pos(self.player, _c) in CENTER_STAGE:
                        _other_front = True
                        break
                except Exception:
                    continue
            _alt = []
            try:
                _alt = [c for c in self.player.hand
                        if c is not ci and c.card.is_character
                        and self.player.can_play_card(c)]
            except Exception:
                _alt = []
            if (not _other_front) and _alt and self._needs_other_char(ci):
                v -= float(self._param("blank_effect_penalty", SC_MAIN))
        except Exception:
            pass
        # 击倒触发（OnReverseOpponent 等）只有放前排才有机会打到人，价值更高。
        # 用户指出 `Forming an Alliance, Himeno` 的「战斗倒置把对面 0 级角色送卡组底」
        # 很适合 0 级战斗，这类卡该优先上前排。
        if for_front:
            try:
                if any(self._has_trigger(ci, _t) for _t in
                       ("OnReverseOpponent", "OnReversedInBattle",
                        "OnReversed", "OnBattleReverse")):
                    v += float(self._param("reverse_trigger_front", SC_MAIN))
            except Exception:
                pass
        # 用户规格（2026-09-26）：「**增大斩杀联动的评分**」—— 斩杀型联动人是本卡组的
        #   取胜手段，不该被高力量普通打手压过出牌顺序（实测 083=330 > 潮就位的 029=310）。
        try:
            # 只在**联动潮已就位**（在手牌或高潮区）时加 —— 无潮的斩杀人要保留在后方
            #   （§五十九 规格），不能因为这条加成被抬到前排去抢位。
            if getattr(self, "use_kill_person_value", True) \
                    and self._is_kill_combo(ci) \
                    and self._kill_person_climax_ready(ci):
                v += float(getattr(self, "kill_person_value_bonus", 100.0) or 0.0)
        except Exception:
            pass
        if c.level == 0:
            v += 100  # early game value
        elif c.level == 1:
            v += 60
        elif c.level == 2:
            v += 120  # 高等级强度加成
        elif c.level >= 3:
            v += 180
        if c.level > view.my_level:
            v -= 500  # 等级不足（can_play_card 已拦截，双保险）
        if c.level >= 2 and view.my_level >= c.level \
                and not view.has_color(c.color):
            v -= 300   # 颜色条件（双保险）
        for ab in c.abilities:
            if ab.kind == "auto" and (_trig_has(ab.trigger, "OnReverseOpponent")
                                     or _trig_has(ab.trigger, "OnAttack")):
                v += 40
        # 回血卡：时计区（血量）较多时价值高（保持血量 2-4）
        if self._is_heal_card(ci) and (view.my_clock_count >= 3
                                                or self._heal_priority()):
            v += 80
        # 任务目标卡（仅当它还在手牌时）：联动人的前置条件正需要它，出场优先级要抬
        # 高——否则保护链断在这一环（实测：检索拿到的 Himeno 翻倍，进回忆区的反而更
        # 少，因为它总被更强的卡挤出出场位）。
        # 已凑齐的任务不再重复加分（多出一张没有额外收益）。
        if getattr(ci, "zone", "") == "hand":
            try:
                v += int(float(self._param("combo_task_bonus", SC_MAIN)) * 30
                          * self._task_wants_card(ci, view))
            except Exception:
                pass
        # 重复放置惩罚（同类集中 / 只需一张的联动卡），前后排都适用
        try:
            v -= int(self._duplicate_penalty(ci, view))
        except Exception:
            pass
        v += self._prio(ci, "play")   # 配置：出牌优先级
        return v

    def _back_value(self, ci: CardInstance) -> int:
        """后排价值。**不看攻击力** —— 后排卡本来就不上前排打人，力量是无关项。

        后排卡的价值全在它能提供什么：
          * 应援（cont Assist/GiveAll）：给前排加力量
          * 集中（Brainstorm）：推牌 + 翻到高潮时的收益
          * 检索 / 回收型起动能力：找卡
        原来的实现只认应援（+150），于是集中型永远只有基础 30 分，被任何前排卡压过
        （实测 In a Break, Himeno 这类卡在出场竞争里总输，被迫压手里变资源）。
        """
        c = ci.card
        v = 30
        for ab in c.abilities:
            if ab.kind == "cont" and ab.trigger in ("Assist", "GiveAll"):
                v += 150
        try:
            if self._is_brainstorm(ci):
                v += 150                    # 集中：与应援同量级（推牌 + 高潮收益）
            elif any(self._has_op(ci, _o) for _o in
                     ("SearchDeck", "SearchWaitingRoom", "SearchLocationForTargets",
                      "SearchMemory", "Salvage", "Peek", "DrawCard")):
                v += 120                    # 检索/回收型起动能力
        except Exception:
            pass
        try:
            v -= int(self._duplicate_penalty(ci, self.view))
        except Exception:
            pass
        if c.level > 1:
            v -= 60
        v += self._prio(ci, "back")   # 配置：后排优先级
        return v

    def _duplicate_penalty(self, ci, view) -> float:
        """重复放置惩罚：同类无限集中 / 只需一张的联动卡，第二张没有意义。

        用户策略：
          * **同类集中**（Brainstorm）每张每回合本就能起 1 次，不是一次性资源，
            所以 1 张就够 —— 第 2 张的边际收益会被 perclimax_repeat_penalty 抹掉
            （实测 2 张在场时平均只起 0.61 次/回合、45% 的回合一次都不起）。
          * **只需要一张的联动卡**（任务 need == 1）同样不该重复 —— 条件只要求
            有 1 张，第二张不带来任何额外触发。
        """
        pen = 0.0
        # 用户规格（2026-09-26）：场上有/手里有单路联动人时，它的同名卡
        # 检索/回收价值暴跌（叠加在下面各档之上）。
        try:
            if self._single_lane_dup(ci):
                pen += SINGLE_LANE_DUP_FETCH_PENALTY
        except Exception:
            pass
        nm = getattr(getattr(ci, "card", None), "name", "") or ""
        try:
            # 「同类」只指**同名**的集中卡 —— 用户策略：换一种横置集中是允许的。
            # 不横置型（In a Break）能前排攻击 + 起能力，横置型（Devil Hunter B）
            # 放后排，两者功能互补、不冲突；只有同名副本才会争同一份收益。
            if self._is_brainstorm(ci):
                _same = sum(1 for x in view.my_chars
                            if x is not ci and self._is_brainstorm(x)
                            and nm and nm in
                            (getattr(getattr(x, "card", None), "name", "") or ""))
                pen += 150.0 * _same
        except Exception:
            pass
        try:
            for _z, _want, _need, _owner in self._combo_task_board(view):
                if _need != 1 or not _want:
                    continue
                if not (nm and (_want in nm or nm in _want)):
                    continue
                _same = sum(1 for x in view.my_chars
                            if x is not ci and _want in
                            (getattr(getattr(x, "card", None), "name", "") or ""))
                if _same:
                    pen += 150.0 * _same
                    break
        except Exception:
            pass
        return pen

    def _effect_has_targets(self, ci: CardInstance, ab) -> bool:
        """效果预检：搜索类操作的目标区域是否有匹配卡；完全没有目标时
        返回 False，避免 AI 白费资源执行无法完整生效的效果。"""
        from .effects import EffectContext, _zone_cards, _eval
        p = self.player
        ctx = EffectContext(self.game, p, ci, self)

        def check(steps):
            for st in steps:
                op = st.op
                args = st.args or []
                try:
                    if op == "If":
                        # If 条件不成立 → children 根本不执行，不能拿它当「有目标」的
                        # 依据。否则等级 < 2 的 Devil Hunter 会因为一个不会发生的检索
                        # 通过预检，AI 付 1 费 + 把自己送进回忆区却什么也拿不到。
                        if not _eval(ctx, " ".join(str(a) for a in args), that=ci):
                            continue
                    elif op == "SearchLocationForTargets":
                        zone = args[0] if args else "Deck"
                        cond = " ".join(args[3:])
                        pool = _zone_cards(ctx, zone)
                        if not pool:
                            return False   # 搜索区域为空：无目标
                        matched = [c for c in pool if not cond or _eval(ctx, cond, that=c)]
                        if not matched:
                            return False
                    elif op == "Bond":
                        # Bond <名>[|<名>]：只从**休息室**取卡（与引擎同口径）。
                        # 休息室里没有指定名的卡 ⇒ 这个效果什么都拿不到 ⇒ 返回 False，
                        # 免得 AI 白付代价（例：`GFL/SZ11-004` AN-94 弃 1 手 → Bond AK-12）。
                        names = [x.strip() for x in
                                 " ".join(args).replace("\\|", "|").split("|") if x.strip()]
                        pool_b = _zone_cards(ctx, "waitingroom")
                        if not pool_b:
                            return False
                        if names and not any(
                                any(n in str(getattr(getattr(c, "card", c), "name", "") or "")
                                    for n in names) for c in pool_b):
                            return False
                    elif op in ("SearchDeck", "SearchWaitingRoom", "SearchMemory"):
                        cond = " ".join(args)
                        zone = {"SearchDeck": "deck", "SearchWaitingRoom": "waitingroom",
                                "SearchMemory": "memory"}[op]
                        pool = _zone_cards(ctx, zone)
                        if not pool:
                            return False   # 搜索区域为空：无目标
                        matched = [c for c in pool if not cond or _eval(ctx, cond, that=c)]
                        if not matched:
                            return False
                except Exception:
                    pass
                if getattr(st, "children", None):
                    if not check(st.children):
                        return False
            return True

        return check(ab.body)

    # ------------------------------------------------------------------ 效果收益计算
    #
    # 用户提的核心需求：「AI 能不能算出某个操作的收益」。
    # 例子（AN-94）：
    #   登场「丢 1 手 → 回收 1 张 AK-12」：休息室没 AK-12 就是纯亏 1 手；
    #   回收到 AK-12 则配合联动至少赚 1 张卡、概率赚 1 费。
    #   起动「自己回卡组 + 丢 1 手 → 检索 1 张入手」：预先亏 1 手，
    #   但检索到 AK-12 就能补回来；斩杀回合检索 M4A1 回来输出也可以。
    # 所以收益 = 即时资源账 + 「有条件的收益 × 发生概率」。

    # 能力体 op -> 资源变动。只列能确定的；不确定的一律不算，
    # 宁可低估也不凭空编收益（算错的收益比不算更糟）。
    #
    # op 名单不是拍脑袋——`tools/scan_onplay_ops.py` 扫了全卡池的登场类效果，
    # 按真实频次排：PayCost 4134、MoveCard 3240、SearchLocationForTargets 2173、
    # SearchWaitingRoom 928、Mill 570、DrawCard 495、Discard 437、PlaceOnStage 429、
    # RevealUpTo 403、Peek 388。所以下面的映射优先覆盖这些。
    _OP_RES = {
        "SearchDeck": (R.HAND, 1),
        "SearchLocationForTargets": (R.HAND, 1),
        "SearchWaitingRoom": (R.HAND, 1),
        "SearchMemory": (R.HAND, 1),
        "Salvage": (R.HAND, 1),
        "DrawCard": (R.HAND, 1),
        "DrawUpTo": (R.HAND, 1),
        "MoveCardTopStock": (R.HAND, 1),
        "MoveCardToTop": (R.HAND, 1),
        "MoveCardHand": (R.HAND, 1),
        "MoveCardStock": (R.STOCK, 1),
        "MoveCardToStock": (R.STOCK, 1),
        "MoveCardToBottom": (R.DECK, 1),
        "MoveCardBottom": (R.DECK, 1),
        # 看牌类：只能「看」，不产生资源变动；能不能拿卡取决于后面的
        # ChooseCardsFromTargets（那一步在 _effect_value 里按「有没有值得拿的卡」估）
        "RevealUpTo": (R.DECK, 0),
        "Peek": (R.DECK, 0),
        "Reveal": (R.DECK, 0),
        "RevealTargets": (R.DECK, 0),
        # 磨牌换压缩：交给压缩策略判定（见 compress_ok）
        "Mill": (R.DECK, -1),
        "PutTheRestIntoTheWaitingRoom": (R.DECK, -1),
        "Brainstorm": (R.DECK, -1),
        "ClockUp": (R.CLOCK, 1),
        "Heal": (R.CLOCK, -1),
        "MoveCardWaitingRoom": (R.HAND, -1),
    }

    def _op_effect(self, op: str, args: List[str], view) -> float:
        """单个 op 的期望收益（资源尺度）。

        为什么不能只用 `_OP_RES` 的固定值：`MoveCard` 一个 op 就对应
        「入手 / 进费 / 对手回手 / 放置到卡组底」四种完全不同的结果，
        参数才是关键。所以这里优先看参数。
        """
        blob = " ".join(args)
        if op == "MoveCard":
            if "Hand" in blob:
                return R.resource_value(R.HAND, view)
            if "Stock" in blob:
                return R.resource_value(R.STOCK, view)
            if "Bottom" in blob or "Deck" in blob:
                return R.resource_value(R.DECK, view)
            if "Memory" in blob and "Opponent" in blob:
                return 1.5          # 把对手角色思出：相当于压制一个对位
            if "WaitingRoom" in blob:
                if "Opponent" in blob:
                    return -1.0     # 帮对手回休息室：负面
                return -R.resource_value(R.HAND, view)
            return 0.0
        if op in ("LosePower", "GainPower"):
            # 力量增减：500 点 ≈ 0.5 分（与 _play_card_value 的 1000→1 同尺度）
            try:
                n = float(args[0]) if args else 0.0
            except Exception:
                n = 0.0
            sign = -1.0 if op == "LosePower" else 1.0
            # GainPower 对自己算作场面价值，LosePower 打在对手身上算收益
            if "Opponent" in blob:
                sign = -sign
            return sign * n / 1000.0
        if op in ("PlaceOnStage", "MoveToStage"):
            return R.resource_value(R.FIELD, view)
        if op in ("ChooseCardsFromTargets", "ChooseCharacterFromTargets"):
            # 选卡本身不产生资源；目标价值交给 _search_expected 估
            return 0.0
        r, n = self._op_res(op)
        if r is None or not n:
            return 0.0
        return R.resource_value(r, view) * float(n)

    def _op_res(self, op: str):
        """op 对应的资源变动；未知返回 (None, 0)。"""
        return self._OP_RES.get(op, (None, 0))

    # ------------------------------------------------------------------ 候选评分
    def _cand_score(self, hand_idx: int, pos: int, view, manual: float = None) -> float:
        """一个「出这张牌到这个位置」候选的最终评分。

        `use_sim_score=True` 时用**反事实模拟**（多步前瞻）作为主分，
        手工评分（`_score_play`）作为兜底：

          * 模拟失败（引擎拒绝执行，如等级/颜色不够）→ 返回手工分（必为负）。
          * 模拟成功 → `sim_weight × ΔV_deep + (1 − sim_weight) × 手工分`。
            `sim_weight=1.0` 即完全不用手工评分（用户要求的那种「方便修正」模式）。

        为什么要多步（`steps>0`）：实测单步模拟与手工评分的一致率只有 **2%**
        （353 个决策点），而一跳前瞻（steps=1）就到 **95%**——
        位置加成、对位、后续展开都要靠局面继续走下去才体现出来。
        """
        if manual is None:
            manual = self._score_play(hand_idx, pos, view)
        if not getattr(self, "use_sim_score", False):
            return manual
        try:
            from .simulate import simulate_play_deep
            dv = simulate_play_deep(self, hand_idx, pos,
                                    steps=int(getattr(self, "sim_steps", 1)))
        except Exception:
            dv = None
        if dv is None:
            return manual
        w = float(getattr(self, "sim_weight", 1.0))
        return w * dv + (1.0 - w) * manual

    def _effect_value(self, ci, ab, view) -> float:
        """一个能力（起动/登场效果）的**期望收益**，单位同 `resources.action_value`。

        组成：
          1) 即时资源账：搜索/回收/抽牌 = +手牌；磨牌 = −卡组；伤血 = −时计；…
          2) 成本：PayStock/PayCost Discard/PayCost Clock 等（`ab.cost` + body 内）。
             成本无条件支付，收益却常常有条件 → 天然可能为负。
          3) 条件收益 × 概率：搜索/回收类按「目标区域里有多少张有价值的卡」估。
             收益越集中（整个牌库只有 1 张可拿）越不能按比例分摊（见 _search_expected）。

        为什么不用旧的布尔 `_act_worth`：那里只能回答「这个效果值不值得用」，
        回答不了「亏 1 手换一张可能回不来的卡，到底划不划算」——而那正是
        AN-94 这类卡的全部决策内容。
        """
        # 「付 N 费 + Brainstorm M + PerClimax(看顶 K 选 1)」型先走专用估值：
        # 通用 op 表把 Peek 记 0、PerClimax 根本不认识，只留下推牌 +2.0，于是这类
        # 效果靠推牌分混过门槛被反复滥用。
        _pc = self._perclimax_value(ci, ab, view)
        if _pc is not None:
            return _pc
        gains: Dict[str, float] = {}
        costs: Dict[str, float] = {}
        ops: List[str] = []
        vals: List[float] = []          # 每个 op 的单独估值（_op_effect）
        sops: List[tuple] = []          # 检索类 op：(zone, cond, matched)
        push = 0

        def collect_costs(steps):
            """成本类 op → costs。

            必须扫 body，不能只看 `ab.cost`：AN-94 的
            `PayCost Discard 1 IsCharacter` 是写在 **body 里**的
            （实测：`ab.cost` 是空的，所以早先版本把它的成本算成了 0，
            于是「丢 1 手换 1 张」被当成白赚）。
            """
            for st in steps or []:
                op = getattr(st, "op", "")
                blob = " ".join(str(a) for a in (getattr(st, "args", None) or []))
                if op == "PayStock":
                    costs[R.STOCK] = costs.get(R.STOCK, 0.0) + 1.0
                elif op == "PayCost" or op in ("Discard", "DiscardCard"):
                    if "Discard" in blob:
                        cnt = 1.0
                        for tok in blob.split():
                            if tok.isdigit():
                                cnt = float(tok)
                                break
                        costs[R.HAND] = costs.get(R.HAND, 0.0) + cnt
                    if "Clock" in blob:
                        costs[R.CLOCK] = costs.get(R.CLOCK, 0.0) + 1.0
                    if "Stock" in blob:
                        costs[R.STOCK] = costs.get(R.STOCK, 0.0) + 1.0
                collect_costs(getattr(st, "children", None))

        _SEARCH_ZONE = {
            "SearchDeck": "Deck", "SearchWaitingRoom": "WaitingRoom",
            "SearchMemory": "Memory", "Salvage": "WaitingRoom",
        }

        # If 条件评估需要 EffectContext（与 _effect_has_targets 同口径）。
        # 构造失败时退化为「条件视为成立」，即保持旧行为。
        _ctx = _eval = None
        try:
            from .effects import EffectContext as _EC
            from .effects import _eval as _eval_fn
            _ctx = _EC(self.game, self.player, ci, self)
            _eval = _eval_fn
        except Exception:
            _ctx = _eval = None

        def walk(steps, depth: int = 0):
            nonlocal push
            if depth > 6:
                return
            for st in steps or []:
                op = getattr(st, "op", "")
                args = [str(a) for a in (getattr(st, "args", None) or [])]
                if op == "If" and _ctx is not None and _eval is not None:
                    # 条件不成立 → children 根本不执行：既不该算收益，也不该算它的成本。
                    # （Devil Hunter 的检索挂在 If MyLevel>=2 下，等级 < 2 时原本仍被
                    # 按 SearchDeck 记成「赚 1 张手牌」，于是 AI 付 1 费 + 自己进回忆区
                    # 却什么也拿不到。）
                    try:
                        if not _eval(_ctx, " ".join(args), that=ci):
                            continue
                    except Exception:
                        pass
                if op:
                    ops.append(op)
                    if op in PUSH_OPS:
                        push += 1
                    # 检索类交给 _search_expected，这里不算值（避免双重计费）
                    if op not in _SEARCH_ZONE and op != "SearchLocationForTargets" \
                            and op != "Bond":
                        vals.append(self._op_effect(op, args, view))
                    if op in _SEARCH_ZONE:
                        sops.append((_SEARCH_ZONE[op], " ".join(args), None))
                    elif op == "SearchLocationForTargets":
                        zone = args[0] if args else "Deck"
                        cond = " ".join(args[3:]) if len(args) > 3 else ""
                        matched = None
                        try:
                            matched = int(args[2]) if len(args) > 2 and args[2].isdigit() else None
                        except Exception:
                            matched = None
                        sops.append((zone, cond, matched))
                    elif op == "Bond":
                        # Bond <名>：从休息室/牌库拿指定名的卡（AN-94 → AK-12）。
                        # 区域写 "Bond"，_search_expected 里两处都查（优先休息室）
                        sops.append(("Bond", "NameEquals " + " ".join(args), 1))
                walk(getattr(st, "children", None), depth + 1)

        try:
            walk(getattr(ab, "body", None))
            collect_costs(getattr(ab, "cost", None))
            collect_costs(getattr(ab, "body", None))   # body 里的 PayCost 也要算
        except Exception:
            pass

        # 磨牌收益：不在这里编值，交给压缩策略判定（与旧 `_act_worth` 同口径）
        compress_ok = False
        if push:
            try:
                compress_ok = bool(should_push(
                    view, push, 0, use_refresh_comp=self._use_refresh_comp()))
            except Exception:
                compress_ok = view.my_deck_count > 8

        gains = {k: v for k, v in gains.items() if v}
        costs = {k: v for k, v in costs.items() if v}
        # cost 时计：**0-1 级时便宜、2-3 级时贵**（用户策略）。
        # 理由就是「离败北还有多远」：0-1 级时把一张卡放进时计区几乎无风险，
        # 而 2-3 级时每张时计都在逼近 lv4 败北，同样的时计代价完全不同。
        # 开关：+noclk 关掉这条（便于 A/B）。
        if not getattr(self, "no_clock_cost_adj", False) and R.CLOCK in costs:
            try:
                _lv = int(view.my_level)
            except Exception:
                _lv = 0
            # **踩线升级**（用户策略，开关 `+levelupedge`）：本次动作会把时钟推过 7
            # ⇒ 立刻触发升级（`check_level_up`：时钟的卡进等级区、时钟清零）⇒
            # 这笔"代价"实际不付，归零。
            # 典型线：等级 N、时钟 5 →时计阶段放 1 张→ N-6 →时计 cost 效果→ N-7
            # ⇒ 升级 ⇒ (N+1)-0。一般在 0 级做，2 级也可，斩杀率高时同样可用。
            # 注意这与下面的等级折扣**方向相反**：折扣说"高等级时计贵 1.5 倍"，
            # 但踩线时它免费 —— 二者不冲突，踩线优先。
            if getattr(self, "use_levelup_edge", False) \
                    and self._levelup_edge_ok(view) \
                    and _would_level_up(view, costs[R.CLOCK]):
                costs[R.CLOCK] = 0.0
                try:
                    self._levelup_edge_hit = (
                        int(getattr(view, "my_clock_count", 0) or 0), _lv)
                except Exception:
                    pass
            else:
                costs[R.CLOCK] *= (0.5 if _lv <= 1 else 1.5)
        v = R.action_value(gains, costs, view)
        # 逐个 op 的估值。注意：**检索类 op 跳过**，它们的价值由
        # `_search_expected` 统一估——否则会算两次（实测维克托两个检索被
        # 双重计费，估值 13.20）；而且 `_op_res` 是看 op 名映射的，
        # 把 `PayCost Discard 1 IsCharacter` 这种参数里带关键词的 op
        # 误当成搜索（凭空造出 +1 手牌）。
        v += sum(vals)
        # 条件收益：搜索/回收能拿到「有价值的卡」才值钱
        if compress_ok:
            v += 2.0                     # 推牌换压缩：压缩策略说值就值
        # **刷新罚血也能踩线**（用户补充）：推牌触发刷新 ⇒ 新卡组顶 1 张进时计区
        # （`refresh_risk` 的 docstring 写明**不可取消**）⇒ 时钟 +1 ⇒ 与"时计 cost"
        # 一样能踩到 7 触发升级（时钟清零 + 等级区 +1）。
        if push and getattr(self, "use_levelup_edge", False) \
                and self._levelup_edge_ok(view):
            try:
                if refresh_risk(view, push,
                                use_refresh_comp=self._use_refresh_comp())["refreshes"] \
                        and _would_level_up(view, 1):
                    v += LEVELUP_EDGE_BONUS
                    self._levelup_edge_refresh = True
            except Exception:
                pass
        v += self._search_expected(sops, view)
        # 换潮（维克托）：净手牌不变，收益全在「换成联动潮」
        if any(str(z).lower() == "hand" for z, _c, _n in sops):
            v += self._hand_swap_value(ci, ab, view)
        # 任务制：联动人效果的前置条件（如「回忆区有 X」）被抽成任务，
        # 能凑条件的能力额外加分 —— 否则这些 combo 只能被动等，永远凑不齐。
        try:
            v += self._task_bonus(ci, ab, view)
        except Exception:
            pass
        # 集中型（「有 CX 执行 A / 无 CX 执行 B」）的**概率加权收益**（开关 `+bsev`）。
        # 通用 op 表看不见它：`If Compare BrainstormedClimax` 在估值时恒判假，
        # `walk` 把 A 分支整个跳过 ⇒ 只剩「横置自己 + 推 N 张」，估值必为负。
        # 这里只补**收益**项：费用已进 costs（`collect_costs`），只扣「横置自己」。
        # `_bs_in` 防递归：`_brainstorm_gain` 内部要调本函数估 A/B 分支。
        if getattr(self, "use_brainstorm_ev", False) and not getattr(self, "_bs_in", False):
            self._bs_in = True
            try:
                _rest = any(getattr(st, "op", "") in ("RestSelf", "SendSelf")
                            for st in (getattr(ab, "cost", None) or []))
                _bg = self._brainstorm_gain(
                    ci, ab, view, BRAINSTORM_REST_COST if _rest else 0.0,
                    include_compression=not compress_ok)   # +2.0 已计则不再叠加
                if _bg is not None:
                    v += _bg
            except Exception:
                pass
            finally:
                self._bs_in = False
        return v

    # 它就是「能把联动打出来的那张潮」。
    def _is_combo_climax(self, climax_ci, view) -> bool:
        c = getattr(climax_ci, "card", None)
        if c is None or not getattr(c, "is_climax", False):
            return False
        nm = str(getattr(c, "name", "") or "")
        if not nm:
            return False
        try:
            pool = list(view.my_chars) + list(getattr(self.player, "hand", None) or [])
        except Exception:
            pool = list(getattr(self.player, "hand", None) or [])
        for ci in pool:
            try:
                if nm in self._combo_climax_names(ci):
                    return True
            except Exception:
                continue
        return False

    def _hand_swap_value(self, ci, ab, view) -> float:
        """换潮类效果（维克托）的收益。

        用户说明：维克托登场是「从卡组更换高潮卡」，**本身执行不亏也不赚**；
        但如果把**手里的非联动潮换成联动潮**，就能产生较大收益。

        所以估值不应该按「检索一张卡」（净赚 1 手）算，而是：
          收益 = (换上来的联动潮价值 − 换出去的那张潮价值)
        其中非联动潮≈0.3（只是魂伤触发器），联动潮的价值用 `_climax_value`
        （那里已经算上了它能触发的联动效果 + 关键的魂伤）。
        换不出联动潮时收益接近 0，就不会为了「换潮」而白花一张手牌。
        """
        hand = list(getattr(self.player, "hand", None) or [])
        cur = [c for c in hand if getattr(getattr(c, "card", None), "is_climax", False)]
        if not cur:
            return 0.0                      # 手里没潮可换：无收益
        best_have = max((1.0 if self._is_combo_climax(c, view) else 0.3) for c in cur)
        deck = list(getattr(self.player, "deck", None) or [])
        best_combo = 0.0
        for c in deck:
            card = getattr(c, "card", None)
            if card is None or not getattr(card, "is_climax", False):
                continue
            if not self._is_combo_climax(c, view):
                continue
            try:
                best_combo = max(best_combo, float(self._climax_value(c)))
            except Exception:
                best_combo = max(best_combo, 4.0)
        if best_combo <= 0:
            return 0.0                      # 牌库拿不到联动潮：换也没意义
        # 牌库里确实有联动潮 → 收益接近于「确定换上」，不再按张数概率稀释
        return max(0.0, best_combo * 0.7 - best_have * 3.0)

    # 登场类效果：出这张卡时立即结算的效果。评估「出这张卡」的总价值时
    # 必须把它们算进去，否则 AN-94 这种「登场丢1手回收AK-12」的卡会被
    # 当成一个 500 力的废卡（用户举的第一个例子）。
    _ONPLAY_TRIGGERS = ("OnPlay", "OnThisCardPlayed", "OnOtherPlayedNormally")
    _LEAVE_TRIGGERS = ("OnSentFromStageToWaitingRoom", "OnLeaveStage", "OnStageToWaitingRoom")

    def hand_effect_value(self, ci, view, leave_weight: float = 0.6) -> float:
        """手牌里的一张卡，它的登场/离场效果值多少（资源尺度）。

        * 登场效果（OnPlay 等）：出它就结算，全额计入。
        * 离场效果（OnSentFromStageToWaitingRoom 等）：将来被打倒或换掉才结算，
          按 `leave_weight` 打折计入（不确定性 + 时间价值）。

        注意：**不能**把这个值加进 `_play_card_value`——那个函数也被用来评估
        「已经在场上的角色」（覆盖对比时），那些卡的效果早结算过了，
        再加一次就是重复计算。所以只在 `_score_play`（决策「出这张手牌」）里调。
        """
        total = 0.0
        for ab in getattr(ci.card, "abilities", None) or []:
            trig = getattr(ab, "trigger", "") or ""
            if trig in self._ONPLAY_TRIGGERS:
                total += self._effect_value(ci, ab, view)
            elif trig in self._LEAVE_TRIGGERS:
                total += self._effect_value(ci, ab, view) * leave_weight
        return total

    def _combo_on_stage(self, view=None) -> bool:
        """场上是否已有联动人（已有就不必为「打联动」再覆盖）。"""
        try:
            for ci in self.view.my_chars:
                if self._has_combo_ability(ci):
                    return True
        except Exception:
            pass
        return False

    def _leave_effect_value(self, ci, view) -> float:
        """这张卡「离开场上」时能结算的效果值多少（主动覆盖触发用）。"""
        total = 0.0
        for ab in getattr(ci.card, "abilities", None) or []:
            if (getattr(ab, "trigger", "") or "") in self._LEAVE_TRIGGERS:
                try:
                    total += self._effect_value(ci, ab, view)
                except Exception:
                    pass
        return total

    def _onplay_effect_value(self, ci, view) -> float:
        """这张卡「登场」时能结算的效果值多少（含解场 / 回血 / 检索）。"""
        total = 0.0
        for ab in getattr(ci.card, "abilities", None) or []:
            if (getattr(ab, "trigger", "") or "") in self._ONPLAY_TRIGGERS:
                try:
                    total += self._effect_value(ci, ab, view)
                except Exception:
                    pass
        return total

    def _cover_target_key(self, ci) -> float:
        """覆盖**目标**的重要性（越小越该被覆盖；用户规格 2026-09-26）。

        「覆盖标准不应该只按力量来算，而应该按计划来算 —— 比如要打三路联动，此时最不重要的
        卡是什么」。口径：越靠近本回合的联动计划越不该被换，其余同档里越弱越先换。

          · 潮已就位的斩杀联动人 ⇒ +200（计划核心）
          · 有潮配合的联动人     ⇒ +120
          · 破坏 / 退场型攻击手  ⇒ +40
          · 其余按力量（`_score_power`，量纲缩到 ~1-15 分）
        """
        s = 0.0
        try:
            if self._is_kill_combo(ci) and self._kill_person_climax_ready(ci):
                s += 200.0
            elif self._combo_climax_in_hand_bonus(ci) > 0:
                s += 120.0
            if self._is_destroy_attacker(ci):
                s += 40.0
            s += float(self._score_power(ci, True)) / 1000.0
        except Exception:
            pass
        return s

    def _cover_value(self, old_ci, new_ci, view) -> float:
        """把 old_ci 覆盖成 new_ci 的净收益（> 0 就该换）。

        在卡面价值差之外补三类需求：
          1) 联动需求：场上没有联动人、new 是联动人 → 加 cover_combo_bonus
             （打联动优先于保一张普通卡）
          2) 主动退场：old 带退场效果 → 覆盖它就是在主动触发它，收益计入
          3) 登场效果：new 的解场 / 回血 / 检索按 _effect_value 折扣计入
        """
        gain = float(self._char_value(new_ci)) - float(self._char_value(old_ci))
        try:
            if self._has_combo_ability(new_ci):
                _bonus = float(self._param("cover_combo_bonus", SC_MAIN))
                if not self._combo_on_stage(view):
                    gain += _bonus            # 场上没联动人：优先补一路
                elif not self._combo_cost_uses_climax(new_ci):
                    # 场上有联动人，但这张的代价不吃潮 → 还能再出一路，值半分
                    gain += _bonus * 0.5
        except Exception:
            pass
        try:
            gain += self._leave_effect_value(old_ci, view)
        except Exception:
            pass
        try:
            gain += self._onplay_effect_value(new_ci, view) \
                * float(self._param("cover_onplay_weight", SC_MAIN))
        except Exception:
            pass
        return gain

    def _perclimax_value(self, ci, ab, view):
        """「付 N 费 + Brainstorm M + PerClimax(看顶 K 选 1)」型能力的期望收益。

        用户策略：这类效果**不赚牌**——自己占 1 手牌、PerClimax 又只换回 1 张，
        本质是「N 费买一次调度 + 推 M 张」。所以不能按手牌/库存账面算（那永远是小亏，
        而且会被推牌分带着混过门槛、变成随便用）。收益全看 PerClimax 触发后
        「看顶 K 选 1」能拿到什么：
          * 场上有联动人却没有匹配潮时，牌库里的那张联动潮价值极高（直接解锁联动）
          * 其余时候按牌库的期望卡价值估
        返回 None 表示这不是该型能力（交给通用估值）。
        """
        cost_steps = getattr(ab, "cost", None) or []
        pay = 0
        for st in cost_steps:
            op = getattr(st, "op", "")
            if op == "PayStock":
                try:
                    pay += int((st.args or ["1"])[0])
                except Exception:
                    pay += 1
            elif op in ("RestSelf", "SendSelf"):
                return None      # 横置/自身离场型有天然闸门，不套这套
        if pay <= 0:
            return None
        body = getattr(ab, "body", None) or []
        m = 0
        peek_k = 0
        has_pc = False
        for st in body:
            op = getattr(st, "op", "")
            if op == "Brainstorm":
                try:
                    m = int((st.args or ["0"])[0])
                except Exception:
                    m = 0
            elif op == "PerClimax":
                has_pc = True
                stack = list(getattr(st, "children", None) or [])
                while stack:
                    s2 = stack.pop()
                    if getattr(s2, "op", "") == "Peek":
                        try:
                            peek_k = int((s2.args or ["0"])[0])
                        except Exception:
                            peek_k = 0
                    stack.extend(getattr(s2, "children", None) or [])
        if not has_pc or m <= 0:
            return None
        if peek_k <= 0:
            peek_k = 3

        try:
            c = float(view.compression(True))
        except Exception:
            c = 0.16
        c = min(max(c, 0.0), 0.9)
        p_one = 1.0 - (1.0 - c) ** m          # 至少翻到 1 张高潮
        if p_one <= 0:
            return 0.0 - pay * 1.5

        deck = []
        try:
            deck = list(view.cards_of("deck"))
        except Exception:
            deck = []
        n_deck = max(1, len(deck))
        pick = 0.0
        if deck:
            vals = []
            for x in deck:
                try:
                    vals.append(float(self._card_need_value(x, view)))
                except Exception:
                    pass
            if vals:
                pick = sum(vals) / len(vals)
        # 联动潮加成：场上有联动人、手牌却没有它的潮
        try:
            n_cc = sum(1 for x in deck
                       if getattr(getattr(x, "card", None), "is_climax", False)
                       and self._combo_partner(x))
            if n_cc and self._combo_on_stage(view):
                _lack = True
                try:
                    _lack = not any(
                        self._climax_matches_field(h) for h in view.my_hand
                        if getattr(getattr(h, "card", None), "is_climax", False))
                except Exception:
                    _lack = True
                if _lack:
                    p_cc = 1.0 - (1.0 - n_cc / n_deck) ** peek_k
                    pick += p_cc * float(
                        self._param("combo_climax_unlock_value", SC_MAIN))
        except Exception:
            pass

        v = p_one * pick
        try:
            if should_push(view, m, pay,
                           use_refresh_comp=self._use_refresh_comp()):
                v += 2.0                        # 推牌换压缩
        except Exception:
            pass
        v -= pay * 1.5                          # 库存成本（1 点 ≈ 1.5 分）
        # 累计递减：本回合已经起过 n 次的话，牌库变薄、高潮被抽走，翻到的边际
        # 价值下降，而费用是实打实累计的。引擎对这类能力**不计数**（limited 判定
        # 溢掉了「不横置型」），所以自己记（见 do_main_phase）。用户策略：不要随便用。
        try:
            _n = self._perclimax_uses_this_turn(getattr(self, "game", None))
            if _n > 0:
                v -= _n * float(self._param("perclimax_repeat_penalty", SC_MAIN))
        except Exception:
            pass
        return v

    def _is_perclimax_type(self, ab) -> bool:
        """是否「付 N 费 + Brainstorm M + PerClimax」型（不横置自己）。"""
        pay = 0
        for st in getattr(ab, "cost", None) or []:
            op = getattr(st, "op", "")
            if op == "PayStock":
                pay += 1
            elif op in ("RestSelf", "SendSelf"):
                return False
        if pay <= 0:
            return False
        ops = [getattr(st, "op", "") for st in (getattr(ab, "body", None) or [])]
        return "PerClimax" in ops and "Brainstorm" in ops

    def _perclimax_uses_this_turn(self, game) -> int:
        """本回合已起过几次 PerClimax 型能力（引擎不计数，自己记）。"""
        try:
            t = int(getattr(game, "turn_count", 0) or 0)
        except Exception:
            t = 0
        if getattr(self, "_pc_turn", None) != t:
            self._pc_turn = t
            self._pc_used = 0
        return int(getattr(self, "_pc_used", 0) or 0)

    def _note_perclimax_use(self, game, ci, ab_idx):
        """记一次 PerClimax 型能力的使用（供累计递减用）。"""
        try:
            acts = act_abilities_of(ci)
            ab = acts[ab_idx] if 0 <= ab_idx < len(acts) else None
            if ab is None or not self._is_perclimax_type(ab):
                return
            self._perclimax_uses_this_turn(game)          # 先对齐回合
            self._pc_used = int(getattr(self, "_pc_used", 0) or 0) + 1
        except Exception:
            pass

    def _card_combo_value(self, ci, view) -> float:
        """一张卡“被拿来用”值多少：场内价值 + 联动/回血/击杀的额外分量。

        和 `_play_card_value` 不同——这里是「已经在我方资源区里的卡，拿回来用」
        的价值，不以打出到场上为前提，所以直接用卡面力量估。
        """
        c = getattr(ci, "card", None)
        if c is None:
            return 0.0
        val = float(getattr(c, "power", 0) or 0) / 1000.0
        val += float(getattr(c, "soul", 0) or 0) * 0.8
        if self._has_combo_ability(ci):
            val += 1.5                 # 联动人：能配合高潮，价值高于卡面
        if self._is_kill_combo(ci):
            val += 1.0
        if self._is_heal_card(ci) and (view.my_clock_count >= 3
                                                or self._heal_priority()):
            val += 1.0
        return val

    def _card_need_value(self, ci, view) -> float:
        """一张卡在**当前局面**下值多少 —— 检索/回收的动态定价。

        `_card_combo_value` 给的是卡面价值（力量/魂/联动标记），等于假设「任何局面下
        最强的卡都最该拿」。但该拿哪张取决于局面，本函数在其上叠加：
          * 前排空：能站住的角色升值，缺口越大越值钱；能压过对位同列的再加分
          * 场上没有联动人：联动人升值（补一路联动）
          * 斩杀窗口：斩杀型联动人升值
          * 手牌已经很厚：再拿一张的边际价值下降
        """
        v = self._card_combo_value(ci, view)
        c = getattr(ci, "card", None)
        if c is None:
            return v
        try:
            if getattr(c, "is_character", False):
                front = list(view.my_front)
                n_front = sum(1 for x in front if x is not None)
                if n_front < 3:
                    v += (3 - n_front) * 0.6
                    try:
                        my_pow = float(getattr(c, "power", 0) or 0)
                        beat = sum(1 for x in list(view.opp_front)
                                   if x is not None
                                   and my_pow > float(getattr(x, "power", 0) or 0))
                        v += min(beat, 2) * 0.4
                    except Exception:
                        pass
        except Exception:
            pass
        try:
            if self._has_combo_ability(ci) and not self._combo_on_stage(view):
                v += 1.0                    # 场上没联动人：拿联动人补一路
        except Exception:
            pass
        try:
            if self._is_kill_combo(ci) and self._kill_window():
                v += 1.5                    # 斩杀窗口：斩杀型联动人升值
        except Exception:
            pass
        try:
            n_hand = int(view.my_hand_count)
            if n_hand >= 7:
                v *= 0.7                    # 手牌已经厚了：再拿一张的边际价值下降
            elif n_hand >= 6:
                v *= 0.85
        except Exception:
            pass
        # 任务目标卡：联动人效果正需要它（如「回忆区有 Devil Hunter, Himeno」）。
        # 检索 / 回收时应该优先拿它，否则任务永远凑不齐 —— 实测这类卡在检索池里
        # 出现 48 次却只被拿走 4 次（8%），因为卡面价值拼不过池里的强卡。
        try:
            _my_nm = getattr(c, "name", "") or ""
            for _z, _nm, _need, _owner in self._combo_task_board(view):
                if _nm and (_nm in _my_nm or _my_nm in _nm) \
                        and self._task_owner_usable(_owner, view, _z, _nm):
                    # 用户规格（2026-09-26）：2 级满额、3 级减半（低于斩杀联动人）、
                    # 0/1 级 1/4 —— lv<2 凑标记白亏资源（见 `_task_wants_card` 注释）。
                    v += float(self._param("combo_task_bonus", SC_MAIN)) \
                        * self._task_level_scale(view)
                    break
        except Exception:
            pass
        return v

    def _task_level_scale(self, view) -> float:
        """任务卡（联动人前置条件卡）加分的**等级系数**。

        用户规格（2026-09-26）：斩杀高潮联动人的任务没做完时，2/3 级的检索/回收
        目标可以优先选这类卡；但 **3 级时优先级低于斩杀高潮联动人** ⇒ 系数减半；
        0/1 级凑标记是白亏资源（见 `_task_wants_card` 内注释）⇒ 只留 1/4。
        关掉 `use_kill_task_by_level` 时恒为 1.0（消融回到旧行为）。
        """
        if not getattr(self, "use_kill_task_by_level", True):
            return 1.0
        try:
            _lv = int(getattr(view, "my_level", 0) or 0)
        except Exception:
            _lv = 0
        # 3 级 0.8（实测校准：0.5 会让任务卡掉到检索第 12 名 ⇒ 规格失效；而
        # 「低于斩杀联动人」只需 < 500 即成立，不需要减半）。
        return 1.0 if _lv == 2 else (0.8 if _lv >= 3 else 0.25)

    def _combo_task_board(self, view) -> list:
        """从联动人的能力描述里抽出「前置条件」当任务：[(区域, 卡名, 需要张数)]。

        联动人的收益几乎都挂在条件上（Public Safety...Aki 要「回忆区有
        Devil Hunter, Himeno」才有 +4000 与 Encore；Avenging Strike 要「回忆区有
        2 张 Easy Revenge!」才等级 −1）。这些条件被动等是凑不齐的，必须主动去满足。

        只从效果描述提取，不硬编码任何卡组。支持两种写法：
          * LocationContains <区域> <N> NameEquals <卡名...>
          * If [Climax, <高潮名...>]
        """
        out = []
        seen = set()
        try:
            pool = (list(view.my_chars) + list(view.my_hand)
                    + list(view.cards_of("deck"))
                    + list(view.cards_of("waitingroom")))
        except Exception:
            pool = []
        for ci in pool:
            try:
                if not self._has_combo_ability(ci):
                    continue
                for ab in getattr(ci.card, "abilities", None) or []:
                    stack = list(getattr(ab, "body", None) or [])
                    while stack:
                        st = stack.pop()
                        if getattr(st, "op", "") in ("If", "IfTarget", "IfOther",
                                                      "IfTargetAll"):
                            args = [str(x) for x in (getattr(st, "args", None) or [])]
                            # JP 池的压缩式前置条件（见 `_jp_task_from_text`）。
                            # 没有这一步，JP 池任务板恒为空 ⇒「主动凑联动条件」失效。
                            if (args and "LocationContains" not in args
                                    and getattr(self, "use_next_combo_plan", False)):
                                _jt = _jp_task_from_text(" ".join(args))
                                if _jt:
                                    _jz, _jc, _jn = _jt
                                    _jk = (_jz, _jc, _jn)
                                    if _jk not in seen:
                                        seen.add(_jk)
                                        out.append((_jz, _jc, _jn, ci))
                            if args and "LocationContains" in args:
                                try:
                                    zi = args.index("LocationContains") + 1
                                    zone = args[zi]
                                    # `LocationContains <zone> <N> <cond...>`
                                    need = 1
                                    _j = zi + 1
                                    if _j < len(args) and args[_j].isdigit():
                                        need = int(args[_j])
                                        _j += 1
                                    nm = " ".join(args[_j:]).strip()
                                    # 非 level 区域仍只认 NameEquals（不改变既有 memory
                                    # 任务行为）；level 区按用户要求收**任意条件**
                                    # （IsColor / NameEquals / HasTrait …），但**只在
                                    # `+nextcombo` 下**——本函数在默认路径上也会被调用，
                                    # 不挂开关就破坏"默认位级不变"。
                                    if "NameEquals" not in nm:
                                        if str(zone).lower() != "level" or not getattr(
                                                self, "use_next_combo_plan", False):
                                            nm = ""
                                    # 去重不带 owner：同一个条件会被牌库里多张同名联动人
                                    # 各报一次，带上 ci 会让任务板虚高十几倍（实测 lv0
                                    # 平均 12.84 个“任务”，其实只有 2-3 种）。
                                    key = (zone.lower(), nm, need)   # nm = 条件描述
                                    if nm and key not in seen:
                                        seen.add(key)
                                        out.append((zone.lower(), nm, need, ci))
                                except Exception:
                                    pass
                            # 注：`If [Climax, <名>]` **不算任务** —— 那是「开潮时机」的
                            # 判断，由 do_climax_phase / _climax_matches_field 负责，不是
                            # 可以主动去凑的标记（潮只能抽到，凑不出来）。任务只收
                            # 「回忆区 / 休息室有 X」这类需要主动铺的条件。
                        stack.extend(getattr(st, "children", None) or [])
            except Exception:
                continue
        return out

    def _task_bonus(self, ci, ab, view) -> float:
        """这个能力能否推进联动人的前置条件（任务）—— 能就加分。"""
        try:
            tasks = self._combo_task_board(view)
        except Exception:
            return 0.0
        if not tasks:
            return 0.0
        # 按区域分桶探测「把卡送进去」的手段：[送自己, 送别张]
        #   memory —— 回忆区（原有）
        #   level  —— **等级区**（用户补充：卡面前缀带「経験」的那类效果，
        #             引擎里就是 `SendSelf ["Level"]` / `MoveCard [… "Level" …]`）
        move = {"memory": [False, False], "level": [False, False]}
        stack = (list(getattr(ab, "body", None) or [])
                 + list(getattr(ab, "cost", None) or []))
        while stack:
            st = stack.pop()
            op = getattr(st, "op", "") or ""
            blob = " ".join(str(x) for x in (getattr(st, "args", None) or []))
            for _z, _key in (("Memory", "memory"), ("Level", "level")):
                if _z in blob:
                    if op == "SendSelf":
                        move[_key][0] = True
                    elif op in ("MoveCard", "MoveCards"):
                        move[_key][1] = True
            stack.extend(getattr(st, "children", None) or [])
        if not any(move["memory"]) and not any(move["level"]):
            return 0.0
        my_name = getattr(getattr(ci, "card", None), "name", "") or ""
        # 用户规格（2026-09-26）：2 级满额、3 级减半（低于斩杀联动人）、0/1 级 1/4。
        w = float(self._param("combo_task_bonus", SC_MAIN)) * self._task_level_scale(view)
        bonus = 0.0
        for zone, nm, need, owner in tasks:
            if zone not in ("memory", "level") or not nm:
                continue
            # 时机判断：提出这个条件的联动人现在用得上吗？用不上的话，凑标记只是
            # 白亏资源（用户策略：lv<2 时不该为了回忆区标记亏 1 费 + 一个场位）。
            # 判定放宽为「受益者能用」或「推进手段能用」——后者让 2 级也受保护，
            # 因为 A 版 Himeno 的起动效果 lv≥2 就能用（1 费 + 自己进回忆区 + 检索）。
            if not self._task_owner_usable(owner, view, zone, nm):
                continue
            _self, _any = move.get(zone, (False, False))
            if _self and self._task_target_matches(ci, nm):
                bonus += w * need          # 自己进该区域正好补上这个条件
            elif _any:
                bonus += w * 0.35 * need   # 送的是别张，不一定对得上，给小分
        return bonus

    def _ab_lv_ok(self, ab, p) -> bool:
        """能力的等级条件（`If [Compare, MyLevel, N, OrHigher]`）现在满足吗。"""
        need = 0
        stack = list(getattr(ab, "body", None) or [])
        while stack:
            st = stack.pop()
            args = [str(x) for x in (getattr(st, "args", None) or [])]
            if getattr(st, "op", "") in ("If", "IfTarget", "IfOther", "IfTargetAll") \
                    and len(args) >= 4 and args[0] == "Compare" and args[1] == "MyLevel":
                try:
                    if args[3] in ("OrHigher", "OrMore"):
                        need = max(need, int(args[2]))
                except Exception:
                    pass
            stack.extend(getattr(st, "children", None) or [])
        try:
            return int(p.level_number or 0) >= need
        except Exception:
            return False

    def _ab_sends_to_zone(self, ab, zone) -> bool:
        """这个能力是否会把卡送进指定区域（SendSelf / MoveCard → zone）。"""
        want = str(zone).strip().capitalize()      # memory → Memory
        stack = (list(getattr(ab, "body", None) or [])
                 + list(getattr(ab, "cost", None) or []))
        while stack:
            st = stack.pop()
            op = getattr(st, "op", "") or ""
            blob = " ".join(str(x) for x in (getattr(st, "args", None) or []))
            if want and want in blob and (op == "SendSelf" or op in ("MoveCard", "MoveCards")):
                return True
            stack.extend(getattr(st, "children", None) or [])
        return False

    def _task_owner_usable(self, owner, view, zone: str = "", target: str = "") -> bool:
        """现在值得为这个任务投入吗。两条路任一成立即可：

          1) 提出条件的联动人自己用得上（已在场上 / 现在就能出场）；
          2) **推进手段现在可用** —— 手里那张任务目标卡有个能力能把匹配的卡送进目标
             区域，且它的等级条件已经满足。例：Public Safety...Aki 是 lv3 出不来，
             但推进它的 Devil Hunter, Himeno 的起动效果在 **lv≥2** 就能用
             （付 1 费 + 自己进回忆区 + 检索）。用户策略：2 级就能用了，所以 2 级
             也该保护它，而不是只等到 3 级。
        """
        try:
            if any(owner is x for x in view.my_chars):
                return True
            p = self.player
            if p is None:
                return False
            if self._effective_level(owner) <= p.level_number and p.can_play_card(owner):
                return True
            if not zone or not target:
                return False
            for ci in list(view.my_hand):
                nm = getattr(getattr(ci, "card", None), "name", "") or ""
                if not (nm and (target in nm or nm in target)):
                    continue
                for ab in getattr(ci.card, "abilities", None) or []:
                    try:
                        if self._ab_sends_to_zone(ab, zone) and self._ab_lv_ok(ab, p):
                            return True
                    except Exception:
                        continue
        except Exception:
            return False
        return False

    def _zone_name_count(self, player, zone, name) -> int:
        """某个区域里叫这个名字的卡有几张（任务完成度用）。"""
        z = {
            "memory": getattr(player, "memory", None),
            "waitingroom": getattr(player, "waiting_room", None),
            "waiting_room": getattr(player, "waiting_room", None),
            "clock": getattr(player, "clock", None),
            "level": getattr(player, "level", None),     # 等级区（`move_to(ci, "level")`）
            "hand": getattr(player, "hand", None),
            "stock": getattr(player, "stock", None),
        }.get(str(zone).strip().lower())
        if z is None or not name:
            return 0
        n = 0
        try:
            for x in z:
                nm = getattr(getattr(x, "card", x), "name", "") or ""
                if nm and (name in nm or nm in name):
                    n += 1
        except Exception:
            return 0
        return n

    def _task_wants_card(self, ci, view) -> float:
        """这张卡是不是「某个还没凑齐、且现在值得推进的任务」的目标。

        返回值是**等级化权重**：2 级 1.0 / 3 级 0.5 / 0-1 级 0.25（`_task_level_scale`）。
        用户规格（2026-09-26）：斩杀高潮联动人的任务没做完时，**除了检索/回收，出场发动
        相关效果也要优先** —— 出场路径（`_char_value`）与检索路径共用本权重。

        统一遵守两条规则：
          * **任务已经凑齐的不再加分** —— 条件只要求「有 N 张」，多拿/多出一张
            没有额外收益，再抬价就是重复投资。
          * **时机闸门** —— 受益者（联动人）现在用得上，或推进手段（能把它送进
            目标区域的那个效果）现在可用。后者让 2 级也受保护。
        """
        try:
            nm = getattr(getattr(ci, "card", None), "name", "") or ""
            if not nm:
                return 0.0
            p = self.player
            if p is None:
                return 0.0
            for zone, want, need, owner in self._combo_task_board(view):
                if not want or not self._task_target_matches(ci, want):
                    continue
                if not self._task_owner_usable(owner, view, zone, want):
                    continue
                if self._zone_cond_count(p, zone, want, owner) >= need \
                        and not self._card_useful_beyond_marker(ci, view):
                    continue          # 纯标记卡凑齐就够，再抬价是重复投资
                return self._task_level_scale(view)     # 等级化权重（原为固定 1.0）
        except Exception:
            pass
        return 0.0

    def _card_useful_beyond_marker(self, ci, view) -> bool:
        """这张卡除了充当任务标记之外，本身还有用途吗。

        用户策略：任务的 need 是「下限」而不是「上限」，但只对真有用的卡成立。
          * Easy Revenge! —— need=2 是 Avenging Strike 的回忆区配合，而它自己的
            效果是从休息室回收角色（斩杀配合），多张都有价值 → 不受 need 限制；
          * Devil Hunter, Himeno —— 只是「回忆区有它」这个标记本身，第 2 张没有
            额外收益 → 凑齐就不再加分。
        判别：能力体里有实质 op（检索/回收/抽牌/回血/伤害/加魂）。
        """
        for ab in getattr(getattr(ci, "card", None), "abilities", None) or []:
            ops = []
            stack = list(getattr(ab, "body", None) or [])
            while stack:
                st = stack.pop()
                o = getattr(st, "op", "") or ""
                if o:
                    ops.append(o)
                stack.extend(getattr(st, "children", None) or [])
            if any(o.startswith(("Search", "Salvage", "Draw", "Heal", "Burn", "Bond",
                                 "Peek", "Reveal", "GainSoul", "MoveCardHand",
                                 "MoveCardStock", "LookAt")) for o in ops):
                return True
        return False
    @staticmethod
    def _cond_match(cond: str, card) -> bool:
        """粗略判断一张卡是否符合检索条件（只支持最常见几类）。

        为什么要过滤：维克托检索的是「风高潮卡」，如果按全卡池估值就会把
        牌库里高力量的角色也算进去，搜卡的价值被凭空放大。
        识别不了的条件就**不过滤**（宁可宽松，不要因为解析不了就全滤空）。

        **卡池无关**：`||` 是「或」（任一分支成立即可），`&&` 是「与」；取值一律
        走 `_cond_values`（允许空格、拆 `|` 并列），不再用 `split()`——英文/中文池
        的特征名含空格、日文池大量用 `A|B` 并列，两种写法原先都失配。
        """
        if not cond:
            return True
        try:
            for branch in _cond_or_branches(cond):
                if all(AIController._cond_match_single(p, card)
                       for p in _cond_and_parts(branch)):
                    return True
            return False
        except Exception:
            return True

    @staticmethod
    def _cond_match_single(cond: str, card) -> bool:
        """单个条件片段（已无 `&&` / `||`）是否成立。"""
        if not cond:
            return True
        try:
            if "IsClimax" in cond and not getattr(card, "is_climax", False):
                return False
            if "IsEvent" in cond and not getattr(card, "is_event", False):
                return False
            if "IsCharacter" in cond and not getattr(card, "is_character", False):
                return False
            traits = [str(t) for t in (getattr(card, "traits", None) or [])]
            _tv = [v for v in _cond_values(cond, "HasTrait") if v != "Any"]
            if _tv and not any(v in traits for v in _tv):
                return False
            _nv = _cond_values(cond, "NameEquals")
            if _nv:
                nm = str(getattr(card, "name", "") or "")
                al = [str(a) for a in (getattr(card, "aliases", None) or [])]
                if not any(w and (w in nm or nm in w or w in al) for w in _nv):
                    return False
            _gv = _cond_values(cond, "HasTrigger")
            if _gv:
                ic = [str(x).lower() for x in (getattr(card, "triggers", None) or [])]

                def _trig_ok(w):
                    w = w.strip("'\",[]()").lower()
                    if not w:
                        return True
                    # 触发图标别名归一——**必须归一**：
                    # 卡池里风触发的标记是 `return`，而引擎条件写 `HasTrigger Wind`；
                    # 用户确认「卡组的风潮别名是返」。不归一就永远匹配不上，
                    # 于是「检索风潮 / 换潮」类效果全被估成 0。
                    alias = TRIGGER_ALIASES.get(w, (w,))
                    return any(any(a in x for a in alias) for x in ic)

                if not any(_trig_ok(w) for w in _gv):
                    return False
            # 等级条件 Compare ThatCardsLevel N OrHigher/OrLess/Exactly。
            # 必须认它：识别不了就不过滤，于是 pool 变成全牌库角色，
            # `_search_expected` 按 1/len(pool) 分摊权重，一张 6 分的卡只值 0.2 分，
            # 「1 费检索一张 lv≥2 角色」这类效果会被凭空估成负分。
            _lv_m = re.search(
                r"ThatCardsLevel\s+(\d+)\s+(OrHigher|OrMore|OrLess|OrLower|Exactly)",
                cond)
            if _lv_m:
                _want_lv = int(_lv_m.group(1))
                _cmp = _lv_m.group(2)
                _card_lv = int(getattr(card, "level", 0) or 0)
                if _cmp in ("OrHigher", "OrMore") and _card_lv < _want_lv:
                    return False
                if _cmp in ("OrLess", "OrLower") and _card_lv > _want_lv:
                    return False
                if _cmp == "Exactly" and _card_lv != _want_lv:
                    return False
        except Exception:
            return True
        return True

    def _search_expected(self, sops, view, cap: float = 8.0) -> float:
        """搜索/回收类效果的期望收益。`sops` = [(区域, 条件, 拿几张), ...]。

        三个关键点：

        1) **区域决定收益**：从牌库/休息室拿 = 真赚一张手牌；
           从**手牌**里“检索”（如维克托换潮）不赚卡，只多一个选择——
           不计资源收益。早先版本把手牌检索也当成 +1 手，
           维克托两个 SearchLocationForTargets 被重复计费，估值翻倍（实测 20 分）。

        2) **条件要过滤**：维克托检索「风高潮」，就只能按高潮估；
           不过滤就会把牌库里的高力量角色算进去。见 `_cond_match`。

        3) **目标已存在时概率是 1**：用户说「休息室有 AK-12 就配合联动至少赚
           一张卡」。所以休息室里真有高价值目标时按“存在”计，不按张数稀释；
           牌库里的搜索才用概率估。休息室没有目标时回收就是纯亏。
        """
        if not sops:
            return 0.0
        p = self.player
        wr = list(getattr(p, "waiting_room", None) or [])
        deck = list(getattr(p, "deck", None) or [])
        exp = 0.0
        for zone, cond, _n in sops:
            zone_l = str(zone).lower()
            if zone_l == "hand":
                # 手牌换潮（维克托）：净手牌不变，不是赚卡。它的价值全在
                # 「把手里的非联动潮换成联动潮」，由 `_hand_swap_value` 单独算。
                continue
            if zone_l in ("waitingroom", "bond"):
                # Bond：先从休息室找指定名的卡（AN-94 → AK-12），找不到才看牌库
                pool = [c for c in wr if self._cond_match(cond, getattr(c, "card", None))]
                if pool:
                    best = max((self._card_need_value(c, view) for c in pool), default=0.0)
                    if best >= 1.0:
                        exp += min(best * 0.8, 5.0) * 0.9
                # 注意：**没有** bond → 牌库的回退。Bond 只从休息室取卡
                # （引擎 `ws/effects.py::op == "Bond"`：pool 取 `p.waiting_room`，
                # 空则直接 return）⇒ 休息室没目标时收益就是 0。早先版本在这里回退去看牌库，
                # 于是「弃 1 手 → 拿 AK-12」看起来能成 —— 实测就是 AN-94 白丢一手的根因
                # （用户 2026-09-19 报告）。
            elif zone_l in ("deck", "memory"):
                src = deck if zone_l == "deck" else list(getattr(p, "memory", None) or [])
                pool = [c for c in src if self._cond_match(cond, getattr(c, "card", None))]
                if pool:
                    vals = sorted((self._card_need_value(c, view) for c in pool), reverse=True)
                    total = float(len(pool))
                    # 检索是「定向挑选」而非随机抽：能拿到的是 pool 里最值的那张，
                    # 不该按 1/len(pool) 分摊（那等于把它当成随机抽——池子越大越不值，
                    # 与实际相反）。池子越大越能拿到最好的那张，所以权重向 1 靠。
                    # 保留一点折扣：池子极大时可能挑不完或有隐藏限制。
                    if vals[0] > 1.0:
                        exp += vals[0] * (0.6 + 0.4 * min(1.0, 4.0 / total))
        # 搜索动作本身的价值：选择权 + 牌库变薄
        if exp > 0 or any(str(z).lower() in ("deck", "waitingroom", "memory")
                          for z, _c, _n in sops):
            exp += 1.2
        return min(cap, exp)

    # ------------------------------------------------------------ 普通集中的期望估值
    def _brainstorm_branches(self, ab):
        """拆集中（Brainstorm）的两个分支：返回 `(n, steps_cx, steps_no)` 或 None。

        只认「翻到 / 没翻到 CX」型分支（`Compare BrainstormedClimax`、
        `BrainstormedClimaxGte`）—— 只有它们的收益是 CX 密度的函数。
        引擎里同一个 `Brainstorm` op 还覆盖**磨牌型**（`めくりN→控室`，条件是
        「全是《X》角色」「颜色合计 ≥ K」之类，见 jp_effect 的多条正则），
        那些效果的成败与 CX 密度无关：用压缩率算期望是错的，返回 None 交回旧布尔。
        """
        n = None
        branches = None

        def _scan(steps, depth=0):
            nonlocal n, branches
            if depth > 4:
                return
            for st in steps or []:
                op = getattr(st, "op", "")
                if op == "Brainstorm" and n is None:
                    try:
                        n = int((getattr(st, "args", None) or ["0"])[0])
                    except Exception:
                        return          # Ｘ 型（=PerClimax）等：不适用，交回调用方
                elif op == "If":
                    cond = " ".join(str(a) for a in (getattr(st, "args", None) or []))
                    if "BrainstormedClimax" in cond:
                        a_steps, b_steps = [], []
                        for ch in getattr(st, "children", None) or []:
                            if getattr(ch, "op", "") == "Else":
                                b_steps = list(getattr(ch, "children", None) or [])
                            else:
                                a_steps.append(ch)
                        branches = (a_steps, b_steps)
                _scan(getattr(st, "children", None), depth + 1)

        try:
            _scan(getattr(ab, "body", None) or [])
        except Exception:
            return None
        if n is None or n <= 0 or branches is None:
            return None
        return n, branches[0], branches[1]

    def _cards_expected(self, view, steps_cx, n_cards):
        """集中**能赚到几张牌**的期望（物理张数）；不是拿牌型则返回 None。

        用户口径：收益 = `E[赚牌数] × HAND_UNIT_VALUE`，与费用折算对称。

        * **A 型**「按翻到的张数拿」（`_find_x_count_pattern` 识别，如 RO635 的风潮、
          Devil Hunter 的高潮）⇒ `E[牌数] = E[X] = n · K_f / N`（超几何均值；X=0 时
          拿 0 张已含在内，所以**不需要**再按 P(X≥1) 加权）。
        * **B 型**「固定张数」（如「翻到 CX 就回收 1 张」）⇒
          `E[牌数] = P(X≥1) × 固定张数`（固定张数由 `_fixed_take_count` 读）。
        * 认不出「拿牌」的 A 分支（例如只是 Burn 伤害）⇒ None，交回 `_effect_value`。
        """
        deck = list(getattr(self.player, "deck", None) or [])
        N = len(deck)
        if N <= 0:
            return None
        n = min(int(n_cards), N)
        if n <= 0:
            return None

        pat = _find_x_count_pattern(steps_cx)
        if pat is not None:
            kind, filt, zone, cond = pat
            if str(zone).lower() not in ("waitingroom", "bond", "deck", "memory"):
                return None
            if kind == "brainstormed_climax":
                # X = 翻到的 CX 张数 ⇒ 成功总体 = 牌库里的高潮卡
                Kf = sum(1 for c in deck
                         if getattr(getattr(c, "card", None), "is_climax", False))
            else:
                Kf = sum(1 for c in deck
                         if self._cond_match(filt, getattr(c, "card", None)))
            if Kf <= 0:
                return None
            self._bs_cards_why = ("A", kind, N, Kf, n)
            return n * Kf / float(N)                  # = E[X]

        take = _fixed_take_count(steps_cx)
        if take > 0:
            self._bs_cards_why = ("B", N, take, n)
            return brainstorm_climax_prob(view, n) * take
        return None

    def _compression_gain(self, view, n_cards) -> float:
        """集中推 `n_cards` 张带来的**压缩评估价值**：`ΔV = V(c′) − V(c)`。

        * `c′` 用**项目既有口径** `compression.estimate_compression_after`
          （其 docstring：「粗估：假设推出的是非高潮卡」⇒ CX 数不变、张数减少）。
          这与 `push_value` 第 3 项 `(after − cur) × 30.0` 同源，所以不会和
          `should_push` 的判断打架。
          （曾试过"随机推"口径 `c′=(K−x)/(D−n), x~超几何`：数学上 `E[c′] = c`
          ⇒ 密度期望不变，只剩凹函数的 Jensen 损失，实测 ΔV = −0.0054，形同虚设。）
        * `V` 用 `resources.compression_value` 的指数曲线（Vmax·(1−exp(−k·c))）。
        """
        try:
            D = int(view.my_deck_count)
            n = int(n_cards)
        except Exception:
            return 0.0
        if D <= 0 or n <= 0 or D - n <= 0:
            return 0.0          # 推空牌库会触发刷新，密度语义不同，此处不估
        try:
            c2 = float(estimate_compression_after(
                view, n, use_refresh_comp=self._use_refresh_comp()))
        except Exception:
            return 0.0
        try:
            return R.compression_value(_CView(c2)) - R.compression_value(view)
        except Exception:
            return 0.0

    def _brainstorm_gain(self, ci, ab, view, cost: float = 0.0,
                         include_compression: bool = True):
        """普通集中（非 C 版）的**概率加权收益** − cost；不适用时返回 None。

        收益 = P(有 CX) × A 分支价值 + P(无 CX) × B 分支价值 − cost，
        其中 P 由压缩率决定（`compression.brainstorm_climax_prob`，无放回超几何）。
        分支价值复用通用计算器 `_effect_value`，口径与其它效果一致。

        **成本口径由调用方定**（避免双重计费）：
          * `_effect_value` 传「横置自己」—— 能力费用已由 `collect_costs` 进 costs；
          * `_act_worth` 的兜底传「费用 + 横置自己」—— 那里没有 costs 账。

        返回 None ⇒ 不是「有/无 CX 分支」型（磨牌型/Ｘ型），交回旧布尔。
        """
        br = self._brainstorm_branches(ab)
        if br is None:
            return None
        n, steps_cx, steps_no = br
        v_cx = v_no = 0.0
        try:
            # A 分支按「有 CX 的世界」估：翻牌产出的条件视为成立（见 _optimistic_steps）。
            # B 分支（没翻到）保持如实判定 —— 那时这些条件本来就拿不到东西。
            _cx_steps = _optimistic_steps(steps_cx)
            self._bs_steps = (_cx_steps, steps_cx)
            _cards = self._cards_expected(view, _cx_steps, n)
            # 闸门（用户规则）：**只要效果里有弃牌**就不按赚牌折算 —— 拿到的牌
            # 随后被弃掉 ⇒ 净手牌不增加 ⇒ 本质不赚牌。这类效果的重点是
            # **推牌与手牌调度**，按赚牌折算会高估 ⇒ 作废，交回 `_effect_value`
            # （那里 Discard 会扣手牌、推牌由 should_push 给红利，净账才诚实）。
            # 用户澄清：cost 是否横置只是这类卡的一个**特征**，不是判据。
            if _cards is not None and _has_discard(getattr(ab, "body", None)):
                self._bs_discard_gate = (_cards, "不赚牌：效果里有弃牌")
                _cards = None
            if _cards is not None:
                # **牌数折算**（用户口径）：收益 = E[赚牌数] × 手牌单位价值。
                # 不走 `_effect_value` 递归 —— 那会把 `MoveCard Hand`(6.60) 与
                # 检索项(≤4.50) 各算一次（同一动作两步 ⇒ 重复计费）。
                self._bs_cards = _cards
                v_cx = float(_cards) * HAND_UNIT_VALUE
                ev = v_cx - float(cost)
            else:
                v_cx = float(self._effect_value(ci, _BranchAb(_cx_steps), view))
                v_no = (float(self._effect_value(ci, _BranchAb(steps_no), view))
                        if steps_no else 0.0)
                ev = brainstorm_expected(view, n, v_cx, v_no, cost)
        except Exception:
            return None
        _cg = self._compression_gain(view, n) if include_compression else 0.0
        ev += _cg
        try:
            self._bs_ev = (float(view.compression(True)), n, v_cx, v_no, cost, ev)
            self._bs_cg = _cg
        except Exception:
            pass
        return ev

    def _brainstorm_worth(self, ci, ab, view, pay: float, rest_self: bool):
        """`+bsev` 的判定面：期望（含费用 + 横置成本）够门槛就起。"""
        ev = self._brainstorm_gain(
            ci, ab, view,
            float(pay) * STOCK_UNIT_VALUE
            + (BRAINSTORM_REST_COST if rest_self else 0.0))
        if ev is None:
            return None
        return ev >= BRAINSTORM_EV_MIN

    def _act_worth(self, ci: CardInstance, ab) -> bool:
        view = self.view          # 只读快照（函数内复用，避免重复构造）
        # 使用限制：已横置 / 本回合已用过的卡，任何效果都用不了
        if getattr(ci, "used_this_turn", False) or getattr(ci, "state", "") == "rest":
            return False
        # 目标预检：效果无可用目标/搜索无匹配时不用
        if not self._effect_has_targets(ci, ab):
            return False
        # 引擎侧可用性预检（费用 / `condition_args`）：必须在下面的数值路径**之前**。
        # 数值路径原来只看收益，`_effect_value >= effect_value_min` 就直接放行，
        # 费用检查只留在旧布尔回退里 —— 实测「0 库存还想付 1 费」的起动被引擎拒 217 次。
        if not self._act_payable(ci, ab):
            return False
        # 用户规格（2026-09-26）：**自离场 + 丢手**型的起动能力要额外把代价算进去 ——
        # 「丢 1 手 + 自己进牌库底」换 1 张检索，只有在牌库里确实有值得亏一手的目标时
        # 才发动（实测 AN-94 在休息室没有绊目标时仍被判值得，白亏一手）。
        if getattr(self, "use_self_leave_act_guard", True):
            try:
                if (self._act_one_shot_self_leave(ab)
                        and "Discard" in (self._steps_flat(getattr(ab, "cost", None) or [])
                                          + " " + self._steps_flat(getattr(ab, "body", None) or []))
                        and int(getattr(self.player, "level_number", 0) or 0) == 0):
                    return False            # 玩家 0 级：这种「丢 1 手 + 自己离场」白亏一手
            except Exception:
                pass
        # 新：数值化收益（单次效果尺度，阈值 2.5 ≈ 「至少确实赚到一张卡」）。
        # 旧布尔逻辑保留为消融对照组：use_effect_value=False 时走老路。
        # 开关（消融用，互斥）：force_bool=True 时无论哪种路径都只走布尔判断，
        # 这样「计算器 vs 布尔」的对照才是对称的（不受分子分支顺序影响）。
        if not getattr(self, "force_bool", False):
            try:
                # 实例属性优先（标定用：+evmin<数值>）
                need = float(getattr(self, "effect_value_min", None)
                             or self._param("effect_value_min", SC_MAIN))
            except Exception:
                need = 2.5
            if self._effect_value(ci, ab, view) >= need:
                return True
            # PerClimax 型（C 版：付 N 费 + Brainstorm + PerClimax）的专用估值已经给出
            # 可靠结论，不要再回退到「有 Brainstorm 就推」那条旧布尔——它会把它无条件
            # 放行（只要牌库 >8），于是同一回合被反复起（实测 12% 的回合起 4 次以上），
            # 而那正是「不要随便用」要避免的。
            if self._is_perclimax_type(ab):
                return False
        if getattr(self, "force_calc", False):
            return False          # 对照组：只用计算器，不再回退到布尔
        # ---- 以下为旧布尔逻辑（缓存/搜索/抽牌/伤血/优先级）----

        # ---- 以下为旧逻辑（对照组）----
        # 换潮：手牌有联动人 + 非对应高潮时，用高潮搜索/交换能力找对应潮
        body_args = " ".join(str(a) for st in ab.body for a in (st.args or []))
        if any(st.op in ("SearchDeck", "SearchLocationForTargets", "SearchWaitingRoom")
               for st in ab.body) and "IsClimax" in body_args:
            if self._need_climax_swap():
                return True
        # `+nextcombo`：**检索条件的发动接入下回合计划**（用户第 1 条）—— 计划缺的那张
        # 潮，只要这次能力能检索到潮（条件里显式 Climax，或不限卡种），就值得发动去找它。
        if getattr(self, "use_next_combo_plan", False):
            try:
                _want_cx = self._next_combo_want_names()
            except Exception:
                _want_cx = set()
            if _want_cx:
                for _st in ab.body:
                    if getattr(_st, "op", "") not in ("SearchDeck",
                                                      "SearchLocationForTargets",
                                                      "SearchWaitingRoom"):
                        continue
                    _a = " ".join(str(x) for x in (getattr(_st, "args", None) or []))
                    if "Climax" in _a:
                        return True
                    if not any(k in _a for k in ("IsCharacter", "IsEvent", "HasTrait",
                                                 "NameEquals", "IsClimax")):
                        return True          # 不限卡种 ⇒ 也能拿潮
        # cost roughly = number tokens
        stock_cost = sum(1 for st in (getattr(ab, "cost", None) or [])
                         if st.op == "PayStock" and st.args)
        if self.view.my_stock_count < stock_cost:
            return False
        if ci.used_this_turn:
            return False
        if ci.state == "rest":
            return False   # 已横置（起能力使用后横置）：本回合不能再使用
        # search/salvage/brainstorm worth it
        # 必须递归 children——推牌/检索等操作常嵌在 If 之类的条件里，
        # 只取顶层会漏掉（这正是压缩逻辑此前完全没生效的原因）。
        body_ops: List[str] = []

        # If 条件不成立时 children 根本不会执行，不能把它们算进「这个效果会做什么」。
        # 反例：Devil Hunter 的检索挂在 `If MyLevel>=2` 下——等级 < 2 时它要付 1 费 +
        # 把自己送进回忆区，却什么也拿不到；而只递归不判条件的旧写法会在 children 里
        # 看到 SearchDeck，就判成「有检索 → 值得用」（实测 lv0/lv1 白用 7 次）。
        # 计算器（_effect_value）算出的 −3.60 本是正确答案，却被这层兜底覆盖了。
        _ctx = _eval = None
        try:
            from .effects import EffectContext as _EC
            from .effects import _eval as _eval_fn
            _ctx = _EC(self.game, self.player, ci, self)
            _eval = _eval_fn
        except Exception:
            _ctx = _eval = None

        def _collect(steps):
            for st in steps or []:
                op = getattr(st, "op", "")
                if op == "If" and _ctx is not None and _eval is not None:
                    try:
                        if not _eval(_ctx, " ".join(str(x) for x in (st.args or [])), that=ci):
                            continue
                    except Exception:
                        pass
                if op:
                    body_ops.append(op)
                ch = getattr(st, "children", None)
                if ch:
                    _collect(ch)

        _collect(ab.body)
        # 推牌类效果（Mill/Brainstorm/Refresh）：交给压缩估值决定
        # （《基础策略》一·三 与 三）——推牌是手段，压缩是目的。
        if any(o in PUSH_OPS for o in body_ops):
            if not getattr(self, "use_compression", True):
                # A/B 对照组：旧逻辑（只有集中会推，卡组还厚就推）
                return "Brainstorm" in body_ops and view.my_deck_count > 8
            push_n = max(1, sum(1 for o in body_ops if o in PUSH_OPS))
            if refresh_risk(view, push_n)["fatal"]:
                return False      # 推了会触发刷新致死，绝不做
            if should_push(view, push_n, stock_cost,
                           use_refresh_comp=self._use_refresh_comp()):
                return True
            if "Brainstorm" in body_ops:
                # 开关：用压缩率算「翻到 CX」的期望，替代下面那条与压缩率无关的
                # 硬布尔（`+bsev`；默认关 ⇒ 行为与历史逐位一致）。
                if getattr(self, "use_brainstorm_ev", False):
                    _costs = list(getattr(ab, "cost", None) or [])
                    _pay = float(sum(1 for st in _costs
                                     if getattr(st, "op", "") == "PayStock"))
                    _rest = any(getattr(st, "op", "") in ("RestSelf", "SendSelf")
                                for st in _costs)
                    _bs = self._brainstorm_worth(ci, ab, view, _pay, _rest)
                    if _bs is not None:
                        return _bs
                return view.my_deck_count > 8   # 压缩需求不高：卡组还厚就继续推
        if "SearchDeck" in body_ops or "SearchLocationForTargets" in body_ops or "SearchWaitingRoom" in body_ops:
            return True
        if "DrawCard" in body_ops:
            return view.my_hand_count < 7   # 补手牌效果：手牌不满时优先用
        if "Burn" in body_ops:
            return True
        # 配置：起效果优先级 ≥ 20 时倾向使用（目标已通过预检）
        if self._prio(ci, "act") + self._param("act_eagerness", SC_MAIN) >= 20:
            return True
        return False

    def _is_res_event(self, ci) -> bool:
        """这张手牌是不是「资源型事件」（检索 / 回收 / 抽牌 / 回血 / Bond 那一类）。

        与 `_resource_event` 同源：遍历能力体所有 op，命中 `_RES_EVENT_OPS` 任一前缀即算。
        用途：置换时这类事件值得留手（用户 2026-09-26 补充规格，例 `GFL/SZ11-029`）。

        **混合型也算**：二选一里只要有一路是资源 op（例 `GFL/SZ11-029` = `SearchWaitingRoom`
        回收 + `Burn 3`），就按资源型处理 —— 用户 2026-09-26 确认「混合型也按资源型来留」。
        所以这里是「命中**任一**资源 op 即算」，不要改成"所有分支都必须资源型"。
        """
        try:
            card = getattr(ci, "card", ci)
            if not getattr(card, "is_event", False):
                return False
            stack = []
            for ab in (getattr(card, "abilities", None) or []):
                stack.extend(getattr(ab, "body", None) or [])
            while stack:
                st = stack.pop()
                op = getattr(st, "op", "") or ""
                if op and any(op.startswith(p) for p in self._RES_EVENT_OPS):
                    return True
                stack.extend(getattr(st, "children", None) or [])
        except Exception:
            pass
        return False

    def _event_effect_value(self, ci) -> float:
        """调度事件在 `_effect_value` 尺度下的价值（与起动能力同一把尺）。

        用户 2026-09-26：「调度事件作为与其他效果相同的检索/回收能力使用」——
        要与起动能力比较，就必须同一把尺。`_event_value` 是旧的百进制评分
        （50 + 每个资源 op 80），与 `_act_worth` 用的资源价值尺度不可比。
        """
        best = None
        for ab in (getattr(getattr(ci, "card", ci), "abilities", None) or []):
            try:
                v = float(self._effect_value(ci, ab, self.view))
            except Exception:
                continue
            if best is None or v > best:
                best = v
        return best if best is not None else 0.0

    def _event_value(self, ci: CardInstance) -> int:
        c = ci.card
        v = 50
        for ab in c.abilities:
            for st in ab.body:
                if st.op in ("SearchDeck", "SearchLocationForTargets", "SearchWaitingRoom", "Burn", "DrawCard", "Heal"):
                    v += 80
        return v

    # 资源型事件的判定 op（检索 / 回收 / 抽牌 / 回血 / Bond）
    _RES_EVENT_OPS = ("SearchDeck", "SearchLocationForTargets", "SearchWaitingRoom",
                      "SearchMemory", "Salvage", "DrawCard", "Heal", "Bond")

    def _resource_event(self, player, min_value=None):
        """手牌里可打出的「调度型事件」中价值最高的那张，没有则返回 None。

        措辞要点（别被「资源型」这个名字骗了）：这类事件**不增加手牌**——事件自己
        就是 1 手牌，检索/回收进来的又是 1 手牌（净 0），还要付 cost。它做的是一次
        **角色调度**：把「打出即离开手牌、只结算一次效果」的事件，换成「能上场、
        能持续参与」的角色。真正 +1 手牌的只有 DrawCard 一类。

        实测（改前 → 改后）：角色 3.50→3.72、事件 1.02→0.84、手牌 6.28→6.06、
        可出角色 2.12→2.33，而库存净变化≈0（事件花费被出人结构变化抵消）。
        所以收益在**手牌的可出性结构**，不在数量。

        为什么要单独挑出来：事件在 `_pick_main_action` 里排最后（分支 4），只要手里
        还有角色能出就永远轮不到它——实测 4 张 Easy Revenge! 在改前只打出 0.88 张/局。
        所以在「没有高价值角色可出」的时机把它提到集中/检索类起动能力**之前**
        （它不占角色位、不横置自己，比起动能力便宜）。
        """
        best, best_v = None, -1e9
        for c in list(player.hand):
            try:
                if not c.card.is_event:
                    continue
                if not player.can_play_card(c):
                    continue
                if len(player.stock) < c.card.cost:
                    continue
                # 本回合被拒过 / 引擎侧玩家级禁用（自己的岸辺 → CannotUseEvents）：
                # 提议了也只会被 `play_event_ability` 拒，白丢一次主阶段动作。
                if self._rejected_card(c) or self._event_blocked(c):
                    continue
                ops = []
                stack = []
                for ab in getattr(c.card, "abilities", None) or []:
                    stack.extend(getattr(ab, "body", None) or [])
                while stack:
                    st = stack.pop()
                    op = getattr(st, "op", "") or ""
                    if op:
                        ops.append(op)
                    stack.extend(getattr(st, "children", None) or [])
                if not any(o.startswith(self._RES_EVENT_OPS) for o in ops):
                    continue
                v = self._event_value(c) + self._phase_prio(c, "main")
                # 门槛可由调用方覆盖（规则 0.4 用 `dispatch_min`）：`_event_value` 只看**顶层**
                # ops，像 `CSM/S96-024`（SearchDeck 在 PayCost 子节点里）会被低估到 50 分。
                _need = float(min_value) if min_value is not None \
                    else float(self._param("event_min_value", SC_MAIN) or 0)
                if v < _need:
                    continue
                if v > best_v:
                    best, best_v = c, v
            except Exception:
                continue
        return best

    def _climax_value(self, ci: CardInstance) -> int:
        if self.view.my_stage_count == 0:
            return 0
        # 有联动角色在场上可触发：优先开（联动收益大）；
        # 无场上联动（即使手牌有联动人）：不开——高潮卡是资源，
        # 联动效果需要联动人在场，手牌联动人未上场时开潮没有收益
        if self._climax_matches_field(ci):
            return 200
        return 50

    def _trigger_effect_value(self, ctx):
        """这次触发提示对应的**期望收益**（`_effect_value` 口径）；算不出返回 None。

        `EffectContext` 只带 `.source`（卡实例）与 `.trigger`（触发词），没有能力对象 ——
        所以按触发词在 source 卡的能力里匹配（含 `extra_abilities` = 本回合获得的能力），
        取其中**最大**的期望收益（多能力挂同一触发词时，做哪个都行 ⇒ 取最好的那个）。
        """
        ci = getattr(ctx, "source", None)
        if ci is None or getattr(ci, "card", None) is None:
            return None
        trg = str(getattr(ctx, "trigger", "") or "")
        if not trg:
            return None
        best = None
        try:
            view = self.view
        except Exception:
            return None
        ab_list = list(getattr(ci.card, "abilities", None) or []) \
            + list(getattr(ci, "extra_abilities", None) or [])
        for ab in ab_list:
            try:
                if not _trig_has(getattr(ab, "trigger", "") or "", trg):
                    continue
            except Exception:
                continue
            try:
                v = float(self._effect_value(ci, ab, view))
            except Exception:
                continue
            best = v if best is None else max(best, v)
        return best

    def _deck_has_wind_trigger(self) -> bool:
        """牌库里有没有**风触发**的卡 —— 「覆盖触发图标」只在这种卡组里值钱。

        用户 2026-09-26 实测：`decks/8风少钱.txt`（风触发卡组）里 ST AR-15 是核心件；
        而 csm 那种卡组没有风体系 ⇒ 不该被同一条加分抬起来（否则会挤掉该卡组的检索线）。
        """
        try:
            for c in list(getattr(self.player, "deck", None) or []):
                for t in (getattr(getattr(c, "card", c), "triggers", None) or []):
                    s = str(t).lower()
                    if "wind" in s or "return" in s:
                        return True
        except Exception:
            pass
        return False

    def _has_burn_op(self, ci) -> bool:
        """这张卡的能力体（含 children）里有没有直接伤害（`Burn`）——「自带终结技」。"""
        try:
            for ab in (getattr(getattr(ci, "card", ci), "abilities", None) or []):
                stk = list(getattr(ab, "body", None) or [])
                while stk:
                    st = stk.pop()
                    if str(getattr(st, "op", "") or "") in ("Burn", "BurnOpponent"):
                        return True
                    stk.extend(getattr(st, "children", None) or [])
        except Exception:
            pass
        return False

    def _ab_is_opp_removal(self, ab) -> bool:
        """这个能力是不是「把对方的角色移出场面」（返 / 临时思出 / 送休息室 那类）。

        判据：能力体里出现 `TargetLocation` 指向对方舞台，或 `ChooseCharacterFromTargets`
        落在对方场面上。只用于把 `OnTriggerCheck` 交给「返」的口径判断，不做别的推断。
        """
        try:
            stack = list(getattr(ab, "body", None) or [])
            while stack:
                st = stack.pop()
                op = str(getattr(st, "op", "") or "")
                blob = " ".join(str(x) for x in (getattr(st, "args", None) or []))
                if op == "TargetLocation" and "OpponentStage" in blob:
                    return True
                if op in ("ChooseCharacterFromTargets", "ChooseCardsFromTargets") \
                        and ("OpponentStage" in blob or "Opponent" in blob):
                    return True
                stack.extend(getattr(st, "children", None) or [])
        except Exception:
            pass
        return False

    def _opp_removal_worth(self) -> bool:
        """把对方角色移出场面**值不值得** —— 与风触发（返）同一口径。

        用户 09-15 / 09-26 定的口径（见 `_wind_choice`）：
          * 我方前列**全部打得过** ⇒ 没有威胁可解，不碰对方**前排**；
            只有能拔掉对方**后排应援/集中**时才值得；
          * 否则（存在打不过的对手）⇒ 值得做。
        """
        try:
            opp = self.game.other(self.player)
        except Exception:
            return True
        try:
            back = [c for c in (opp.stage.get(3), opp.stage.get(4))
                    if c is not None and self._is_support(c)]
        except Exception:
            back = []
        try:
            covered = bool(self._all_front_covered())
        except Exception:
            covered = False
        if covered:
            return bool(back)
        try:
            front = [c for c in (opp.stage.get(0), opp.stage.get(1), opp.stage.get(2))
                     if c is not None]
        except Exception:
            front = []
        return bool(front) or bool(back)

    def _should_pay(self, ctx: EffectContext, prompt: str) -> bool:
        low = prompt.lower()
        # 用户规格（2026-09-26）：3 级、时计 6 张 ⇒ 时计费会推到时计 7 = **败北** ⇒ 不付。
        try:
            if ("时计" in low or "clock" in low) and self._clock_cost_blocked():
                return False
        except Exception:
            pass
        # 触发到高潮卡时的可选效果（用户 09-15）：**默认执行**——这类效果大多是赚资源的
        # （看顶 / 抽 / 回血 / 加魂 / 回收）。放在 cost 门之前，只有下面更具体的判据才会否决。
        try:
            _tg = str(getattr(ctx, "trigger", "") or "")
            if _tg.startswith(("OnTriggerCheck", "OnThisTriggerCheck")):
                # 用户 2026-09-26：**与风触发（返）同一口径** —— 移走对方角色是解场，
                # 只有「有打不过的威胁」或「能拔后排应援」才做；其余 OnTriggerCheck
                # （看顶/抽/回收等赚资源类）仍默认执行。
                if getattr(self, "use_removal_like_wind", True) \
                        and self._ab_is_opp_removal(getattr(ctx, "current_ab", None)):
                    return self._opp_removal_worth()
                return True
        except Exception:
            pass
        # 登场获得效果（GainAbility 等）：一般执行
        if "获得" in prompt or "得到" in prompt or "gain" in low:
            return True
        # `+trigev[阈值]`（默认关）：把余下的自效果 yes/no 从**提示文本关键词**
        # 换成**期望收益比较** —— `_effect_value` 早就有了（含成本与条件概率），
        # 但一直只接在主阶段起能力（`_act_worth`）上，触发通道完全没用它。
        # 算不出收益（无 source / 无匹配触发词的能力）时回退下面的旧文本判据。
        if getattr(self, "use_trigger_ev", False):
            _v = self._trigger_effect_value(ctx)
            if _v is not None:
                _need = getattr(self, "trigger_ev_min", None)
                if _need is None:
                    try:
                        _need = self._param("trigger_ev_min", SC_MAIN)
                    except Exception:
                        _need = 0.0
                return float(_v) >= float(_need)
        # free effect-activation prompts (Question / trigger asks with no cost
        # words) are beneficial by default -- only resource-gated prompts check
        # the stock
        cost_words = ("支付", "费用", "cost", "pay", "丢弃", "discard", "横置", "rest",
                      "时计", "clock", "stock")
        if not any(w in low for w in cost_words):
            return True
        # generic: pay costs when we have stock
        if self.view.my_stock_count < 1:
            return False
        if "search" in low or "look" in low:
            return True
        if "damage" in low or "burn" in low:
            return True
        return self.view.my_stock_count >= 3


def _pos(player: PlayerState, ci: CardInstance) -> int:
    for p, c in player.stage.items():
        if c is ci:
            return p
    return -1
