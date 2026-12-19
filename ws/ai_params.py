# -*- coding: utf-8 -*-
"""AI 策略参数：把「策略文本」变成引擎真正会执行的决策参数。

背景：profile 里的 [level x] / [phase x] / [battle x] / [clock] 段原本只存
`strategy = 一段中文说明`，ai.py 从不读取——写成什么都不会改变 AI 行为（实测：
把所有策略文本改成极端反向指令，60 局逐局日志一字不差）。

本模块把这些段接入引擎，提供两条通道：

1) 结构化参数（精确、推荐）
       [phase main]
       strategy = 优先出高等级角色，手牌保留 2 张
       keep_hand = 2
       aggression = 120

2) 文本解析（尽力而为，让自然语言也能生效）
   从 strategy 文本里用高置信度规则提取数值，例如「手牌保留 2 张」→ keep_hand=2。
   显式写的参数行优先级高于文本解析结果。

作用域查找顺序：精确作用域 -> global -> 参数默认值。
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------- 作用域
SC_GLOBAL = "global"
SC_MAIN = "phase_main"
SC_CLOCK = "phase_clock"
SC_ATTACK = "phase_attack"
SC_CLIMAX = "phase_climax"
SC_ENCORE = "phase_encore"
SC_COUNTER = "battle_counter"
SC_DECLARE = "battle_declaration"

SC_LABELS = {
    SC_GLOBAL: "全局",
    SC_MAIN: "主要阶段",
    SC_CLOCK: "时钟阶段",
    SC_ATTACK: "攻击阶段",
    SC_CLIMAX: "高潮阶段",
    SC_ENCORE: "再演阶段",
    SC_COUNTER: "反击",
    SC_DECLARE: "攻击宣言",
}


class Param:
    """一个可执行参数：取值区间 + 说明 + 允许的作用域。"""

    __slots__ = ("name", "default", "lo", "hi", "label", "hint", "scopes")

    def __init__(self, name: str, default: float, lo: float, hi: float,
                 label: str, hint: str = "", scopes: Optional[Tuple[str, ...]] = None):
        self.name = name
        self.default = default
        self.lo = lo
        self.hi = hi
        self.label = label
        self.hint = hint
        self.scopes = tuple(scopes) if scopes else (SC_GLOBAL,)

    def clamp(self, v: float) -> float:
        try:
            v = float(v)
        except Exception:
            return float(self.default)
        return max(float(self.lo), min(float(self.hi), v))

    def allows(self, scope: str) -> bool:
        s = scope or ""
        # 等级段（level0..level3 / level0_first）与全局段对任何参数开放：
        # 等级是「什么时候用」，阶段是「在哪用」，两者正交。
        if s == SC_GLOBAL or s.startswith("level"):
            return True
        return s in self.scopes


PARAMS: Dict[str, Param] = {}


def _p(name, default, lo, hi, label, hint="", scopes=None):
    PARAMS[name] = Param(name, default, lo, hi, label, hint, scopes)
    return name


# ---------------------------------------------------------------- 参数表
# 全局
_p("aggression", 100, 0, 200, "全局激进度",
   "100=默认。>100 更积极进攻/出牌，<100 更保守（影响攻击评分与出击门槛）",
   (SC_GLOBAL, SC_MAIN, SC_ATTACK))

# 主要阶段
_p("keep_hand", 0, 0, 7, "手牌保留数",
   "手牌少于等于此数时停止出牌（0=不限制）。想攒手牌打 combo 就调高",
   (SC_MAIN,))
_p("effect_value_min", 6, -50, 50, "起效果收益门槛",
   "起动/登场效果的期望收益低于此值就不用。收益按 resources.action_value 的尺度算："
   "搜到/回收一张有价值的卡很值钱，「先亏 1 手、能不能补回来全靠抽」的操作为负。"
   "调高更挑剔，调低更舍得用。"
   "【标定】旧值 2.0 是用**代理指标**标的：以「计算器有效性」（onlycalc vs noev 的"
   "胜率差）扫 1.2/1.6/2.0/2.5 四档、2500 局/档，结论 2.0 最佳。但那四档**全部落在"
   "3.0 以下**，直接用胜率标定的结果与之相反 —— 双 seed 配对扫描："
   "0.5 → 50.1%、1.2 → 51.3%、2 → 50.0%、3.5 → 55.2%、6 → 56.8%（2 vs 6 配对"
   "n_eff=188 p=0.000）；600 gid 复核又定出 6 显著优于 3.5（54.3% vs 50.0%，"
   "n_eff=353 p=0.000，两个 seed 同向），故取 6。"
   "教训：代理指标（计算器有效性）与目标（胜率）不必同向，标定必须用胜率本身。",
   (SC_MAIN,))
_p("play_min_value", -999, -999, 999, "出牌价值门槛",
   "手牌价值低于此值不出（默认 -999 等于不限制）", (SC_MAIN,))
_p("discard_bonus_now", 300, 0, 999, "弃牌：当前等级可用的留手权重",
   "弃牌按「行动收益最大化」算损失：loss = max(0, _select_value) + 上场加成。"
   "差 0（现在就能打出去）加这一项。见 _discard_loss", (SC_MAIN,))
_p("discard_bonus_next", 200, 0, 999, "弃牌：下一级可用的留手权重",
   "等级差 +1（再升一级就能用）加这一项", (SC_MAIN,))
_p("discard_bonus_prev", 150, 0, 999, "弃牌：低一级仍可用的留手权重",
   "等级差 -1（还能出，只是略弱）加这一项", (SC_MAIN,))
_p("discard_dead_climax", 200, 0, 999, "弃牌：没有联动人的潮降分",
   "弃牌时，场上和手牌都没有配套联动人的高潮卡降这么多分（现在用不上的潮先丢）。"
   "见 _discard_loss / _combo_partner", (SC_MAIN,))
_p("paycost_skip_loss", 200, 0, 999, "支付费用：弃牌太贵就不付",
   "弃手牌类 cost 是**可选**的：连损失最小的那张都超过这个分数时，直接不支付（整个"
   "效果不执行）。"
   "【标定】原为 300 —— 「大致对应现在就能出、且价值不低的卡」的推理值。双 seed 配对"
   "扫描（2 seed × 250 gid = 2000 局）：100 → 52.9%、150 → 52.4%、300 → 50.0%；"
   "100 vs 300 配对 n_eff=155 p=0.025（跨 seed 同向），100 与 150 不可分（n_eff=29）。"
   "也就是原来的门槛偏高，让 AI 为发动效果弃掉了太多本该留着的手牌，故取 100。"
   "用户实测的那个例子（为检索 Easy Revenge! 弃掉 315 分的 Why so Delicate? Power"
   "是亏的）在新门槛下依然会被跳过。", (SC_MAIN,))
_p("paycost_skip_loss_onplay", 500, 0, 999, "支付费用：登场效果的弃牌门槛",
   "登场效果（OnPlay）的弃牌代价**用这个门槛**，而不是 `paycost_skip_loss` —— 两者的"
   "机会成本根本不同：OnPlay 只在登场那一刻发动**一次**，错过就永远没了；而起动能力"
   "每回合都能再发，错过这一次几乎没有代价。"
   "【标定】起因：单局审查（`tools/probe_game_log.py 3 0`）发现 Forming an Alliance, "
   "Himeno 的 OnPlay（送对面 0 级角色）因为 `paycost_skip_loss=100` 被整个跳过 —— "
   "当时手上有 5 张可弃牌，用户判断「应该丢弃发动」。而 100 那个值是在**以起动能力为主**"
   "的样本上标定出来的（100 vs 300 配对 n_eff=155 p=0.025），并不适用于一次性机会。"
   "默认 500 是「几乎总愿意付、但仍给极端高价值卡留一道闸」的起点。"
   "【已实测标定 2026-09-26】12 局 132 次 OnPlay 支付决策**跳过率 0.0%**"
   "（门槛从未成为瓶颈）；对照起动能力侧 48 次决策跳过 50%（门槛 100）。"
   "⇒ 500 不必上调（它已等价于「无门槛」）；若将来 OnPlay 出现跳过，"
   "应先查 `_discard_loss` 是否高估了卡的价值，而不是直接抬门槛。",
   (SC_MAIN,))
_p("blank_effect_penalty", 150, 0, 999, "白板效果扣分",
   "效果要求「场上还有其他角色」而场上一个人都没有时扣这么多分 —— 出了它效果也没对象。"
   "见 _needs_other_char（Why so Delicate? Power 的送费用区）", (SC_MAIN,))
_p("reverse_trigger_front", 80, 0, 999, "击倒触发卡上前排加分",
   "带 OnReverseOpponent 等击倒触发的卡放前排时加分（不打到人就触发不了）。"
   "用户指出 Forming an Alliance, Himeno 的送对面 0 级角色很适合 0 级战斗",
   (SC_MAIN,))
_p("finisher_front", 200, 0, 999, "斩杀联动人占前排攻击位加分",
   "用户规格：有斩杀联动人时，**最终用于前排攻击的角色**优先是它 —— 前排攻击位"
   "在队列里由它压过其他角色（打分除以 50 换算到资源尺度 ⇒ 默认 +4.0）。"
   "它排在 `destroy_front`(2.5) 与 `utility_front_pen`(1.5) 之上。",
   (SC_MAIN,))
_p("destroy_front", 125, 0, 999, "破坏效果角色上前排加分（例外一路）",
   "「破坏」= 降低对方卡组压缩率的效果（见 AI_EVALUATION.md §4.3/§十二，实测卡池里的"
   "形态是磨对手牌库）。**攻击触发**的破坏必须站前排攻击才生效，所以是斩杀人占位规则的"
   "例外；前排已经有同类破坏角色时不再给分 ⇒ 只允许一路。默认 125 ⇒ +2.5。",
   (SC_MAIN,))
_p("front_effect_w", 0, 0, 999, "前排口径下「后排型效果价值折算」的权重（×100）：0 = 前排只看力量",
   "用户 2026-09-19 选项 1。实测 0 级卡：RO635 225→100，于是 AK-15(115) 排到第一。", (SC_MAIN,))
_p("sim_move_min", 200, 0, 9999, "换位试算的 ΔV 门槛（×100）：门槛 0 会用满熔断配额并挤掉出牌",
   "实测 6 局：0.0 ⇒ move 457 / char 204；2.0 ⇒ move 182 / char 227（对照 char 231）。", (SC_MAIN,))
_p("lane_direct_margin", 5000, 0, 99999, "站位次级判据：直击空位的代理余量",
   "收益相同时用「每列力量余量之和」打破平局；对位空着没有余量可言，用这个代理值参与比较，"
   "使「打不过的角色移到对方空位」在平局时胜出。默认 5000。", (SC_MAIN,))
_p("lane_w_win", 300, -999, 999, "站位：稳赢对位（力量差≥2000）的收益",
   "用户规格：站位按收益最大选。稳赢（能击倒对方）给这么高的收益（÷100 落到 `_beat_value` 量纲）。",
   (SC_MAIN,))
_p("lane_w_even", 50, -999, 999, "站位：五五开（力量差 0~500）",
   "同上，力量差 0~500。", (SC_MAIN,))
_p("lane_w_lose", 150, -999, 999, "站位：打不过对位的代价",
   "力量差为负（打不过）⇒ 扣这么多（角色大概率被倒置）。用户规格：把打不过的角色移到对方有空位的地方。",
   (SC_MAIN,))
_p("lane_w_direct", 250, -999, 999, "站位：直击空位（对位没人）的收益",
   "对位空着时可以直击（伤害照发、自己不被倒）⇒ 给正收益，让「打不过的角色」往空位移。",
   (SC_MAIN,))
_p("onplay_need_bonus", 60, -999, 999, "登场条件已满足时的出场加分",
   "用户规格：登场效果要求「场上还有 N 个（带某特征的）角色」时，先把满足条件的人铺上去。"
   "条件**已满足** ⇒ 加这么多分（现在就出，吃登场效果）。", (SC_MAIN,))
_p("onplay_need_penalty", 100, -999, 999, "登场条件未满足时的出场扣分",
   "同上：条件**未满足** ⇒ 扣这么多分，让别的人先上场凑条件（值越大越倾向于等）。",
   (SC_MAIN,))
_p("dispatch_min", 50, -999, 999, "调度事件优先使用的最低价值",
   "用户规格：手牌里的**调度事件**（检索/回收/抽牌/回血型）优先使用。这里给它们单独的"
   "价值门槛（默认 50 = 基本不设限）：不能沿用 `event_min_value`(100)，因为 `_event_value` "
   "只看顶层 ops，像 `CSM/S96-024`（SearchDeck 在 PayCost 子节点里）会被低估到 50 分。",
   (SC_MAIN,))
_p("front_lane_min", 30, -999, 999, "补前排空位的最低价值（×0.01）",
   "规则 2.7：前排还有空位时，把后排竖立、能打的角色补进去 —— 按 `_beat_value`（对位胜负）"
   "＋空对位直击加成打分，低于此值就不补。默认 30（=0.3 分，几乎只要不是稳输就补）。",
   (SC_MAIN,))
_p("repose_max_moves", 6, 0, 99, "一次主阶段内的换位次数上限（防振荡）",
   "主阶段末的换位（横置前排收回后排 / 斩杀人上前排 / 应援对齐）合计上限。实测过一次真振荡："
   "单个横置角色 + 手牌都打不出来时，`_pick_main_action` 的「前排空则后排角色补前排」"
   "（当时不看横竖）与换位互相踢，来回换位 40 次直到步数上限；规则已修，这里再留熔断。"
   "默认 6。", (SC_MAIN,))
_p("utility_front_pen", 75, 0, 999, "功能角色占前排攻击位扣分",
   "手上有斩杀联动人时，其他角色放前排扣这么多分。只扣一点（默认 75 ⇒ −1.5）：用户明确"
   "「中间可以使用一些功能效果的角色进行调度操作」，所以不禁止出牌；主阶段末的"
   "`_front_attack_align_move` 会把前排攻击位换给斩杀人。", (SC_MAIN,))
_p("clock_keep_search", 200, 0, 999, "时计阶段：带检索的卡留手",
   "带稳定检索（SearchDeck / SearchWaitingRoom / Salvage）的卡放进时计区时加这么多分，"
   "让它更不容易被选中 —— 时计区会消耗掉它，而它的价值在打出去发动检索。"
   "用户实测 Forming an Alliance, Himeno 被当时计材料是浪费", (SC_MAIN,))
_p("clock_color_bonus", 150, 0, 999, "时计阶段补色加成",
   "等级区/时钟区缺少、而卡组 1 级以上角色需要的颜色，放进时钟区时加这么多分。"
   "时钟区的卡当下就提供颜色条件，也是升级时等级区的唯一来源 —— 见 _color_state",
   (SC_MAIN,))
_p("back_min_value", 50, 0, 999, "后排放置门槛",
   "往后排放卡所需的最低价值（默认 50）", (SC_MAIN,))
_p("cover_gain", 100, 0, 999, "覆盖换人优势",
   "用新卡覆盖场上角色所需的价值优势（默认 100，调高更难换人）。"
   "覆盖收益 = 卡面价值差 + 联动需求加分 + 旧卡退场效果 + 新卡登场效果，"
   "见 _cover_value", (SC_MAIN,))
_p("cover_combo_bonus", 250, 0, 999, "为打联动而覆盖的额外加分",
   "场上没有联动人时，把联动人换上场可少要这么多分（打联动优先于保普通卡）。"
   "默认 250：高于 cover_gain(100)，也就是「该打联动时必换」，否则覆盖几乎不发生"
   "（实测 150 时 16 局只换 4 次，且全部靠登场效果推动，卡面价值差一次都没够）。"
   "注意：部分联动人的 cost 要把高潮送休息室（只能用一次），这种只出一路。",
   (SC_MAIN,))
_p("cover_onplay_weight", 1.0, 0.0, 3.0, "覆盖时登场效果的权重",
   "换上场的新卡的登场效果（解场 / 回血 / 检索）按此权重计入覆盖收益。默认 1.0",
   (SC_MAIN,))
_p("perclimax_repeat_penalty", 5.0, 0.0, 50.0, "重复起 C 版型能力的递减惩罚",
   "同一回合内每多起一次（付 N 费 + Brainstorm + PerClimax 型），收益扣这么多："
   "牌库变薄、高潮被抽走，边际价值下降，而费用是累计实付的。引擎对这类能力不计数"
   "（limited 判定漏掉了不横置型），所以 AI 自己记。"
   "【标定】原为 3.0 —— 那是「3.0 > effect_value_min(2.0)，所以第二次就不划算」的"
   "推理值，不是测出来的。用 tools/tune_params.py 做双 seed 配对扫描"
   "（3 seed × 800 gid = 14400 局）：3 → 50.1%、5 → 51.3%、8 → 51.2%；"
   "3 vs 5 配对 n_eff=248 p=0.001，3 vs 8 n_eff=273 p=0.004，"
   "5 vs 8 无差异（n_eff=37 p=0.742）。三个 seed 各自的最优值都是 5，故取 5.0。"
   "注意 5 与 8 统计上不可分，是保守取小。", (SC_MAIN,))
_p("combo_climax_unlock_value", 6.0, 0.0, 50.0, "缺潮时翻到联动潮的价值",
   "C 版型（付 N 费 + Brainstorm + PerClimax 看顶 K 选 1）专用估值里，当「场上有联动人、"
   "手牌却没有匹配潮」时，牌库里那张联动潮被翻到就等于直接解锁联动，按此值计入。"
   "默认 6.0（远高于一张普通卡），用来把这种时机与平时区分开。", (SC_MAIN,))
_p("combo_task_bonus", 5.0, 0.0, 30.0, "推进联动人前置条件的加分",
   "联动人效果描述里的条件（如「回忆区有 X」「高潮区有 Y」）会被抽成任务；"
   "能把匹配的卡送进对应区域的能力按此值加分：SendSelf 送自己时全额，"
   "MoveCard 送别张时按 35%。默认 3.0", (SC_MAIN,))
_p("act_eagerness", 0, -50, 50, "起效果偏好",
   "正数更愿意起动效果，负数更少起动（默认 0）", (SC_MAIN,))
_p("event_min_value", 100, 0, 999, "事件卡门槛",
   "使用事件卡所需的最低价值（默认 100）", (SC_MAIN,))
_p("front_fill", 1, 0, 1, "填满前排",
   "1=有可出角色就填满前排（默认），0=只在前排为空时出人", (SC_MAIN,))
_p("climax_hand_max", 2, 0, 9, "手牌高潮数上限",
   "手牌高潮超过这个数就整体贬值，弃牌/换牌时优先清掉。潮压在手里＝不在牌库，"
   "自己牌库的高潮密度（压缩率）就上不去，反过来说也占着手牌位、挤掉本该出人的位置。"
   "默认 2", (SC_MAIN,))

# 攻击阶段
_p("attack_stock_value", 20, 0, 999, "每次攻击的库存收益加分",
   "攻击的触发检查会翻 1 张牌进库存区，所以打一次 = 伤害 ＋ 一份费用来源。"
   "手工评分原先只按伤害算，这份收益是漏的；默认 20", (SC_ATTACK,))
_p("attack_min_power", 0, 0, 99999, "最低出击攻击力",
   "攻击力低于此值的角色不出击（默认 0 = **不过滤**，任何站立角色都会出击）", (SC_ATTACK,))
_p("attack_threshold", 0, -999, 999, "攻击评分门槛",
   "最高评分低于此值则本回合不攻击（默认 0，调高则更挑）", (SC_ATTACK, SC_DECLARE))
_p("direct_bonus", 100, -999, 999, "直接攻击加分",
   "对面无人时直接攻击的评分加成（默认 100）", (SC_ATTACK,))
_p("kill_direct_bonus", 0, -999, 999, "击倒外部性加分（默认 0，实测中性）",
   "正面击倒对位角色的**外部收益**（§14.2）：这一列下回合可直击（魂 +1、不进战斗、吃不到"
   "反击），外加对手「其他角色 N 个以上」类条件失效。按 (1 − 对手助太刀救回概率) 折算，"
   "救回概率 ≈ min(0.8, 0.16 × 对手库存)。\n"
   "**为什么默认 0**：实测（两个 seed 各 600 局）60 与 0 **行为完全一致**（都 50.0%）。"
   "原因是它平坦：`_save_p` 只看对手库存，同一决策里对所有候选是同一个常数，加常数"
   "改不了 argmax（门槛默认 0，候选分都为正）。要让它起作用必须做成**差分**——"
   "例如「击倒后这一列下回合真的能直击」的概率（对手补位能力）、或击倒的是应援/条件角色。"
   "保留参数供 SPSA 试探，但没有差分信号时不该给非零默认值。",
   (SC_ATTACK,))
_p("kill_trigger_bonus", 150, -999, 999, "击倒时点效果加分",
   "这一拳打倒对方时，我方 OnReverseOpponent（击倒时）效果会发动（拉人/检索/加力量）。"
   "按 (1 − 对手助太刀救回概率) 折算，是**差分**项：只有能打倒的候选才拿得到。"
   "默认 150 = 旧硬编码值；对照开关 spec `+legacyatk`（整组攻击侧差分项回旧行为）。",
   (SC_ATTACK,))
_p("self_reverse_trigger", 60, -999, 999, "我方倒置时点加分（默认 60）",
   "我方角色**被倒置时**触发的效果（回手/检索/加力量/离场）——有些局面主动吃一次倒置"
   "是赚的，所以打不过时也给一点分。没有这类效果时不加，避免鼓励白白送人。",
   (SC_ATTACK,))
_p("buff_swing_band", 2000, 0, 99999, "加攻目标摇摆带宽",
   "加攻/赋予效果选目标时，只把这点力量当成\"能把对位翻盘\"来估值：与对位力量差在"
   "本带宽内才给分（差越小越值钱），差得翻不动的目标不加分。默认 2000。",
   (SC_ATTACK,))
_p("frontal_bonus", 300, -999, 999, "正面攻击加分",
   "能击倒对手时正面攻击的评分加成（默认 300）", (SC_ATTACK,))
_p("side_bonus", 60, -999, 999, "侧面攻击加分",
   "打不过时侧面攻击的评分加成（默认 60，调高更倾向回避战斗）", (SC_ATTACK,))
_p("keep_attacker", 0, 0, 999, "保留攻击者扣分",
   "攻击会打输时的评分扣分。默认 **0** —— 用户策略：力量不足也要出击，因为"
   "伤害照常结算（伤害步骤只取 attacker.soul），而且每次攻击的触发检查都会翻一张"
   "牌进库存区（费用来源）；而「保住这个人」换不到攻击次数：它下回合本来就会被"
   "同一个对位打掉。原默认 100 会把打不过的角色压到 attack_threshold 之下，"
   "导致**整个回合一次都不攻击**（实测 In a Break 1000 力对 2500 力被整场跳过）。",
   (SC_ATTACK,))
_p("side_when_losing", 0, 0, 1, "打不过时改侧击（默认关）",
   "默认 0=关闭。正面打输的代价**不在伤害上**：伤害照常结算（伤害步骤只取 "
   "attacker.soul，不检查胜负），被倒置的角色当回合仍在场上、下回合才离场——而它"
   "下回合本来就会被同一个对位角色打掉（它就是这个对位打不过的那个），所以"
   "「侧击保人」换不到额外的攻击次数，只是把本次伤害从 soul 降成 soul − 对面等级。"
   "侧击真正的战术价值是规避「只在战斗中生效」的反击（减 soul / 横置攻击者 / "
   "洗牌型），这一点由模拟路径 _attack_plan_options 逐个数击杀率来判断。"
   "**真正的判据是对位等级**（RULES.md §4：侧击伤害 = 魂 − 对位角色等级）：对位 0 级时"
   "侧击伤害 = 全魂且自己不被倒置，属无条件优先（`declare_attack` 的 `_free_side` 分支，"
   "与本开关无关）；对位等级 ≥ 魂 时侧击 0 伤害，只能正面打；中间档才需要权衡。"
   "1=开启（仅用于对照实验）", (SC_ATTACK,))

# 时钟阶段
_p("clock_lv2_max", 4, 0, 6, "2 级时的时计上限",
   "2 级升级不再是纯收益：要留 2-4 的时计（血线）应对对方斩杀，所以到 4 就停止放卡。"
   "0-1 级不设这条（升级纯收益：解锁高等级卡 + 时钟清空 + 6 张进休息室）；"
   "3 级升级即败北，更严。默认 4", (SC_CLOCK,))
_p("clock_max", 6, 0, 9, "时钟上限",
   "时钟区达到此数后不再放卡（默认 6；调低更保血量）", (SC_CLOCK, SC_GLOBAL))

# 再演阶段
_p("encore_stock", 3, 0, 20, "再演所需库存",
   "库存低于此值不进行 3 费再演（默认 3）", (SC_ENCORE, SC_GLOBAL))
_p("encore_value", 200, 0, 999, "再演价值门槛",
   "角色价值达到此值才再演（默认 200）", (SC_ENCORE,))
_p("encore_hand_max", 3, 0, 9, "再演手牌上限",
   "手牌低于此数才考虑 3 费再演（默认 3）", (SC_ENCORE,))

# 高潮阶段
_p("climax_open_opp_comp", 8, 0, 99, "加魂型斩杀潮的开潮压缩率上限（%）",
   "用户规格：斩杀联动潮里**加魂型**的那种，可以在「对方压缩率极低」时直接开（不必等联动人"
   "上场）——本质是赌对方取消不掉、加魂的伤害能落地。这里给上限：对方压缩率 ≤ 此值（百分数）"
   "才允许开。默认 8。", (SC_CLIMAX,))
_p("climax_standby_min", 200, 0, 999, "standby 潮开潮所需的休息室角色价值",
   "standby 的开潮自效果能从休息室登场等级 ≤ 我的等级+1 的角色（引擎侧 = SetXValue MyLevel "
   "+ AddToXValue 1，实测 CSM/S96-078）—— 开不开取决于**休息室角色质量**（用户：「后面再"
   "讨论」⇒ 先用保守占位：该等级段里休息室最好的角色卡面价值 ≥ 此值才开）。默认 200。",
   (SC_CLIMAX,))
_p("climax_neutral_front", 2, 0, 3, "不亏手牌的潮所需前排人数",
   "用户规格：**双魂** + 开潮**自效果**能抽卡（DrawCard）/ 从休息室**回收进手牌**"
   "（SearchLocationForTargets WaitingRoom + MoveCard Hand 等）的潮，本身使用不亏手牌，"
   "可以接受在**前排 ≥ 此值**人时使用（不必等联动人）。两点口径（用户两次纠正）：看的是"
   "**潮卡自己的效果**（不是触发图标）；**回收特指手牌**，进费用区不算。默认 2。",
   (SC_CLIMAX,))
_p("climax_min_value", 0, 0, 999, "开潮价值门槛",
   "高潮卡价值低于此值不开。"
   "【标定】原为 60，双 seed 配对扫描（2 seed × 400 gid = 3200 局）显示它明显过高："
   "0 → 59.4%、30 → 59.4%、60 → 53.3%、120 → 53.3%；0 vs 60 配对 n_eff=379"
   "p=0.000，两个 seed 同向 —— 胜率提升 6.1 个百分点，是本轮最大的单项改进。"
   "0 与 30 的净胜分逐 gid 相同（n_eff=0），说明实际高潮价值普遍 ≥30，是 60 这道"
   "门槛挡住了一部分本该开的潮，故取 0（= 不设门槛）。"
   "注意 `do_climax_phase` 里联动潮（场上有联动人且手牌有对应潮）本来就走"
   "「必开」路径，门槛只在**非联动潮**上生效；默认值改成 0 之后 `thr != default`"
   "不再成立，联动潮连检查都跳过，与实验口径一致。", (SC_CLIMAX,))

# 反击
_p("counter_margin", 2000, 0, 99999, "反击触发差额",
   "攻击力超出防御者多少才需要反击（默认 2000）", (SC_COUNTER,))
_p("counter_max_cost", 99, 0, 200, "反击最大花费",
   "反击（助太刀）最多花费的库存（默认 99=不限）", (SC_COUNTER,))


# ---------------------------------------------------------------- 段名 -> 作用域
_SECTION_SCOPE = {
    "main": SC_MAIN,
    "clock": SC_CLOCK,
    "attack": SC_ATTACK,
    "climax": SC_CLIMAX,
    "encore": SC_ENCORE,
    "draw": SC_MAIN,        # 抽牌阶段无独立 AI 决策，归入主要阶段口径
    "end": SC_MAIN,
    "declaration": SC_DECLARE,
    "counter": SC_COUNTER,
}


def scope_of_section(section: str) -> str:
    """把 txt 段标题映射为参数作用域。

    "phase main" -> phase_main / "battle counter" -> battle_counter /
    "level 2" -> level2 / "clock" -> clock / 其余 -> global
    """
    s = (section or "").strip()
    if s.startswith("phase "):
        k = s[len("phase "):].strip()
        return _SECTION_SCOPE.get(k, "phase_" + k)
    if s.startswith("battle "):
        k = s[len("battle "):].strip()
        return _SECTION_SCOPE.get(k, "battle_" + k)
    if s.startswith("level "):
        return "level" + s[len("level "):].strip()
    if s == "clock":
        return SC_CLOCK
    return SC_GLOBAL


# ---------------------------------------------------------------- 文本 -> 参数
# 高置信度中文/英文模板：只提取「关键词 + 数字」都齐备的表达，宁可漏也不误判。
_TEXT_RULES: List[Tuple[re.Pattern, str, str]] = [
    # 手牌保留
    (re.compile(r"(?:手牌|手卡|手札)[^,，。;；、\n]{0,10}?(?:保留|留存|留有|至少|不少于|保持|留下)"
                r"\s*(?:至少)?\s*(\d+)\s*[张枚]?"), "keep_hand", "set"),
    (re.compile(r"保留\s*(\d+)\s*[张枚](?:手牌|手卡)?"), "keep_hand", "set"),
    # 攻击力门槛
    (re.compile(r"(?:攻击力|力量|power)[^,，。;；、\n]{0,8}?(?:低于|小于|不足|不到|<|≤)\s*(\d+)"),
     "attack_min_power", "set"),
    # 时钟
    (re.compile(r"时钟[^,，。;；、\n]{0,8}?(?:上限|最多|不超过)\s*(\d+)"), "clock_max", "set"),
    (re.compile(r"时钟[^,，。;；、\n]{0,10}?(?:达到|超过|多于|>=|≥)\s*(\d+)[^,，。;；、\n]{0,6}?(?:不|停止|别再)"),
     "clock_max", "set"),
    # 再演 / 库存
    (re.compile(r"(?:库存|费用|stock)[^,，。;；、\n]{0,8}?(?:至少|不少于|保留|留有|>=|≥)\s*(\d+)"),
     "encore_stock", "set"),
    # 开潮门槛
    (re.compile(r"高潮[^,，。;；、\n]{0,8}?(?:价值|评分)[^,，。;；、\n]{0,6}?(\d+)"),
     "climax_min_value", "set"),
]

# 方向性关键词：只调整相对幅度，不设绝对值（避免误判成极端值）
_TEXT_HINTS: List[Tuple[re.Pattern, str, float]] = [
    (re.compile(r"(?:全力进攻|积极进攻|激进|猛攻|抢血|压制|aggressive)", re.I), "aggression", 40),
    (re.compile(r"(?:保守|龟缩|防守|稳一手|不要冒进|defensive)", re.I), "aggression", -40),
    (re.compile(r"(?:优先|尽量|多多)[^,，。;；、\n]{0,6}?(?:起效果|起动效果|使用效果|发动效果)"),
     "act_eagerness", 25),
    (re.compile(r"(?:少用|不要|避免)[^,，。;；、\n]{0,6}?(?:起效果|起动效果|发动效果)"),
     "act_eagerness", -25),
    (re.compile(r"(?:保留|攒|存)[^,，。;；、\n]{0,4}(?:库存|费用|stock)", re.I), "encore_stock", 2),
    # 只认「保护攻击者」这类明确语义；「保留 L3 角色」指的是别进时钟，不是惜命
    (re.compile(r"(?:珍惜|保护|留住|保住)[^,，。;；、\n]{0,6}?(?:攻击者|打手|攻击的角色|前线角色)"),
     "keep_attacker", 80),
]


def parse_text(scope: str, text: str) -> Dict[str, float]:
    """从一段策略文本里提取可执行参数（未命中的表达忽略，仅为说明文字）。"""
    out: Dict[str, float] = {}
    if not text:
        return out
    for rx, name, mode in _TEXT_RULES:
        p = PARAMS.get(name)
        if p is None or not p.allows(scope):
            continue
        m = rx.search(text)
        if m:
            out[name] = p.clamp(m.group(1))
    for rx, name, delta in _TEXT_HINTS:
        p = PARAMS.get(name)
        if p is None or not p.allows(scope):
            continue
        if rx.search(text):
            out[name] = p.clamp(p.default + delta)
    return out


# ---------------------------------------------------------------- 参数集合
class ParamSet:
    """{作用域: {参数名: 值}}；查找时按 精确作用域 -> global -> 默认值。"""

    def __init__(self, data: Optional[Dict[str, Dict[str, float]]] = None):
        self.data: Dict[str, Dict[str, float]] = {}
        if data:
            for sc, kv in data.items():
                for k, v in (kv or {}).items():
                    self.set(sc, k, v)

    # ---- 写
    def set(self, scope: str, name: str, value) -> bool:
        p = PARAMS.get(name)
        if p is None or not p.allows(scope):
            return False
        self.data.setdefault(scope, {})[name] = p.clamp(value)
        return True

    def absorb_text(self, scope: str, text: str) -> Dict[str, float]:
        """解析文本并写入（不覆盖本段已有的显式参数）。返回新增/更新的参数。"""
        got = parse_text(scope, text)
        cur = self.data.setdefault(scope, {})
        new = {}
        for k, v in got.items():
            if k not in cur:
                cur[k] = v
                new[k] = v
        if not cur:
            self.data.pop(scope, None)
        return new

    # ---- 读
    def get(self, name: str, scope: str = SC_GLOBAL, default=None):
        p = PARAMS.get(name)
        if p is None:
            return default
        for sc in (scope, SC_GLOBAL):
            d = self.data.get(sc)
            if d and name in d:
                return d[name]
        return p.default if default is None else default

    def raw(self, scope: str) -> Dict[str, float]:
        return dict(self.data.get(scope) or {})

    def scopes_used(self) -> List[str]:
        return sorted(self.data)

    def is_empty(self) -> bool:
        return not any(self.data.values())

    def copy(self) -> "ParamSet":
        ps = ParamSet()
        for sc, kv in self.data.items():
            ps.data[sc] = dict(kv)
        return ps


# ---------------------------------------------------------------- 给界面/LLM 的描述
def describe(name: str) -> str:
    p = PARAMS.get(name)
    if p is None:
        return name
    sc = "/".join(SC_LABELS.get(s, s) for s in p.scopes)
    return "%s（%s）：%s [%s..%s，默认 %s]" % (
        name, p.label, p.hint, _fmt(p.lo), _fmt(p.hi), _fmt(p.default))


def _fmt(v) -> str:
    try:
        f = float(v)
    except Exception:
        return str(v)
    return str(int(f)) if f == int(f) else ("%.2f" % f).rstrip("0").rstrip(".")


def param_table_text(scopes: Optional[Tuple[str, ...]] = None) -> str:
    """生成参数说明表（给 LLM prompt 用）。"""
    lines = []
    for name, p in PARAMS.items():
        if scopes and not any(p.allows(s) for s in scopes):
            continue
        lines.append("- %s（%s）默认 %s，范围 %s..%s：%s"
                     % (name, p.label, _fmt(p.default), _fmt(p.lo), _fmt(p.hi), p.hint))
    return "\n".join(lines)


def params_for_scope(scope: str) -> List[str]:
    """该作用域下允许出现的参数名（按参数表顺序）。"""
    return [n for n, p in PARAMS.items() if p.allows(scope)]


_PHASE_CANON = ("main", "clock", "attack", "climax", "encore")


def canonical_phase(k: str) -> str:
    """参数作用域的代表段名。

    draw / end 阶段没有独立的 AI 决策，scope_of_section 会把它们归一化到
    phase_main；写 txt 时只有代表段输出参数，避免同一份参数重复出现在
    [phase draw] / [phase main] / [phase end] 里。
    """
    sc = scope_of_section("phase " + k)
    for kk in _PHASE_CANON:
        if scope_of_section("phase " + kk) == sc:
            return kk
    return k
