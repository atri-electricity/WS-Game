# 策略清单：做了 / 没做

> **汇报约定**（用户 2026-09-26 要求）：以后每次汇报末尾都要给出两段 ——
> **「本轮做了」**（规格 → 开关/消融 → 套件 → 实测数据）与 **「还没做」**（清单 +
> 需要你定口径的点）。本文件是这两段的唯一事实来源，做完一条就把它从 B 挪到 A。
>
> **「已做」的判定**（四项缺一不算）：① 代码落地；② 默认开开关 `use_*`；
> ③ `+no*` 消融已注册进 `tools/selfplay.py`；④ 有 verify 套件且能给出**可观测的行为差异**
> （不是只断言函数存在）。

---

## A. 已落地

### A1. 2026-09-26 收尾批次（最新）

| 规格（你的原话要点） | 开关 | 消融 | 套件 | 实测 |
|---|---|---|---|---|
| 卡组没有**前排的资源型联动**时，资源型打手（`CSM/S96-095` 那类）的检索/回收优先于同级前排打手 | `use_res_fighter_pick` | `+noresfighter` | `_verify_resfighter.py` | 15/15；一级时 095（45）压过同级纯打手（65）；消融后反转 |
| 后排型角色：**手牌还有别的角色能出**时才压低前排意愿（不要轻易推上去打） | `use_backrow_alt_gate` | `+nobackrowaltgate` | `_verify_backrow_guide.py` | 19/19 |
| 「用一次就把自己送走」的起动效果（`GFL/SZ11-004`）不要当做后排卡 | `use_one_shot_act_not_back` | `+nooneshotact` | 同上 | jp 池命中例 `RZ/S46-035` |
| `CSM/S96-095` 那类要横置自己场上人的：必须有竖直后排，没有就从手牌补一个 | `use_rest_target_guard` | `+norestarttarget` | 同上 | 补人 +120 |
| 手牌有 029、休息室没有 029、时计顶是 029 ⇒ 先 083 回血，再登场 029 回收 | `use_heal_before_recover` | `+nohealbeforecover` | `_verify_heal_recover.py` | 19/19；回血卡 +200 / 回收人 −150，顺序翻转 |
| **设计常量护栏**：防止加分常量漏定义被 `except` 静默吞掉 | — | — | `_verify_design_consts.py` | 2/2 |
| `GFL/SZ11-086` 这类「**自身位置型**中央效果」（`If(InLocation MiddleCenterStage)`）登场后要挪到中央 —— 原判据把「站到中央」这个**目标**当成否决前提 ⇒ 永远 False | `use_center_effect_prio`（既有） | `+nocenterfx` | `_verify_center_selfloc.py` | 10/10；修复前判据 False、修复后换位 (0,1) |
| 卡组有「**登场绊**资源型联动人」（`GFL/SZ11-004` 1 效果那类）时，置换**优先丢一张「绊的回收目标」**（进休息室正好被绊拿回、还多过一张牌）；手牌没有目标时退回「博一张资源型联动人」（最多一张） | `use_mulligan_res_target` | `+nomullrestarget` | `_verify_mulligan_res_target.py` | 17/17；丢的是 AK-12 且只丢一张 |
| **策略推演看不到攻击阶段**（弹窗输出行预算 18 被主阶段细节吃光；推演其实已跑完，只是显示截断） | 弹窗 `max_steps` 18 → 260；`ai_plan` 默认 16 → 260 | — | `_verify_plan_steps.py` | 5/5；同一局面从 4 行（截断）到 39 行（完整） |
| 0 级资源型联动潮的门槛：**手牌 0 级角色 ≥3 张**时从「资源潮 ≥2 张就丢」改成「>2 张才丢」（并把不足门槛的资源潮**摘出候选池**留手） | `use_clock_res_count_gate` | `+noclockrescount` | `_verify_clock_res_gate.py` | 11/11；[2 资源潮 + 3 角色] 改选角色 |
| **斩杀高潮联动人的任务没做完**时，2/3 级的**检索/回收**目标优先选「凑任务条件」的卡；**并且出场发动相关效果也优先**（同一权重被出场评分 `_char_value` 使用） | `use_kill_task_by_level` | `+nokilltaskfetch` | `_verify_task_by_level.py` 10/10 ＋ `_verify_task_level_rank.py` 8/8 | **实测校准**：2 级 +200 ⇒ 检索名次 **1**/50（需跨越的 gap = 155）、出场 +150；3 级 +160 ⇒ 名次 1 且 < 斩杀人的 500；0/1 级不进前列（名次 32）。`combo_task_bonus` 3.0 → **5.0**；3 级系数 0.5 → **0.8**（0.5 时名次掉到 12 ⇒ 规格在 3 级失效） |
| **任务卡判据失配（真 bug）**：`_select_value` 用朴素子串匹配 `_nm`，而 `_nm` 是**原始条件文本**（`NameEquals Devil Hunter, Himeno`）⇒ 检索/回收路径的任务加分**从未命中过** —— 这才是「这类卡在检索池出现 48 次只被拿走 4 次」的真因（不是卡面价值低） | 同上 | 同上 | 同上 | 改为与出场/效果路径统一的 `_task_target_matches`；修后同场景加分 0 → 200 |
| **AI 不使用 3 费再演**（用户确认：另外三支同样花 3 费也要关）—— 闸门从「最后一支」改为按**实际代价**统一拦在最前面 | `use_three_cost_encore`（默认 False） | `+allow3costencore` | `_verify_no_3cost_encore.py` | 16/16；`_encore_costs_three_stock` 判据表 6 档；lv≥2 支也被拦；丢手牌 / `Encore 2` / 免费不受影响 |
| **效果发动这条线的校准**：登场效果（OnPlay）与起动能力的机会成本不同 —— OnPlay 只发动一次（错过永失），起动每回合可再发 | 门槛 `paycost_skip_loss_onplay`=500 ／ `paycost_skip_loss`=200 | `+p:<参数>=<值>` | `_verify_act_calib.py` 7/7 | 实测（12 局）：OnPlay 132 次支付决策**跳过 0.0%**、起动侧 48 次跳过 50% ⇒ 符合设计；`effect_value_min` 门槛 **6 保持不变**（A/B：4/5/6 等价、10 ⇒ 0 次发动；2.5 ⇒ 4 倍发动但平均收益降到 3.72，而两个既有 SPSA 都以胜率为目标把门槛往上调 6.31/7.25 ⇒ 真正欠账是 `_effect_value` 未计「横置角色一次行动」的机会成本） |
| **效果从休息室选卡进费用区底部**时，优先选 **0 级打手**当费用材料 | `use_wr_stock_bottom_lv0` | `+nowrstocklv0` | `_verify_wr_stock_lv0.py` | 13/13；闸门 = prompt「库存底部」**且**候选全为 `waitingroom`（排除回忆区版与「库存区同数换回」）。**实测校准**：0 级打手面值 10、池内最高面值角色 185 ⇒ gap **175**，原定 150 不够（断言①实测失败）⇒ 定为 **250** |
| **对局中的分歧录制闭环**（你提的「边打边预测→对比分歧→分析→改进」）：对局进行时影子 AI **自动**预测每一个决策点，与你的实际操作**并排**落盘，离线聚合出「哪一类决策上你与 AI 分歧最多」 | 随对局自动开启（`ws/shadow.py`，无消融：它不影响 AI 决策） | — | `_verify_shadow.py` 14/14 | 覆盖 5 类决策（选牌 / 是否发动 / 多选一 / 攻击 / 主阶段出牌与发动效果）；预测**只读**（攻击类走 `simulate.clone_game`，实测局面零污染）；落盘 `train_data/ai_shadow.jsonl`（含每个候选的 AI 评分）；`tools/analyze_shadow.py` → `AI_DIVERGENCE.md`（分类分歧率 ＋「你选的那张在 AI 评分里排第几」的最可疑清单） |
| **修回归：`GFL/SZ11-004` 休息室无目标时玩家收不到询问** —— 「空转的能力不发动」这条规格**只约束 AI**，人类保留「空发」操作（代价照付、由玩家决定） | 无开关（引擎层条件区分 `is_human`） | — | `_verify_fizzle_human.py` 13/13 | AI + 无目标 ⇒ 拦掉且不付代价、不弹窗；**人类 + 无目标 ⇒ 照常执行、代价照付**；人类拒绝支付 ⇒ 不付；有目标 ⇒ AI 也执行 |
| **引擎层闸门普查**（同类 bug 的系统排查 + 长期护栏）：AST 扫描四个引擎文件，找「由 **AI 判据**驱动的提前 return」却没带 `is_human` 保护的 ⇒ 潜在误伤 | 无开关（护栏套件） | — | `_verify_gate_audit.py` 6/6 | 扫 **2298 处**提前 return（abilities 146 / effects 1994 / battle 102 / game 56）⇒ **疑似误伤 0 处**；并含**自检**：覆盖量 >0 ＋ 故意植入违规必须被抓到（证明不是假绿）。清单 `tools/_gate_audit.txt` 可人工核对 |
| **AI 侧闸门一致性普查**（AI 自己判据互相打架 / 分支不可达）：① 阈值区间不相交 ② 早返回遮蔽 ③ **重复定义（死代码）** | 无开关（护栏套件） | — | `_verify_ai_gate_consistency.py` 3/3 | 抓到并删除 **1 处死代码**：`AIController._is_back_support` 定义两次（旧版把 cont 应援也算后排型，被新版覆盖且**语义相反**）；阈值矛盾 0、遮蔽 0；收集 14 处阈值比较列进报告供人工核对（`_param` 默认值已折算成具体数字）|
| **首轮影子数据分析（你打 2 局）**：修记录层两处**假分歧** + 费底措辞漏洞，并提纯真实缺口候选 | — | — | `_verify_shadow.py` 16/16、`_verify_wr_stock_lv0.py` 14/14 | ① 假分歧：act 用索引 vs 卡名、AI 从不预测「不出」⇒ `main` 78% 的分歧里 22 条是假的（已修）② 费底闸门漏认「库存**区下方**」措辞 ⇒ 3 次决策 100% 未生效（已修）③ 真实缺口：攻击 `frontal→direct` **12 次全同向**、`OnTriggerCheck` 6 次里 AI 全同意/你只 1 次、检索上你拿了而 AI 从不拿的 6 张卡（AI 评 5~15 分）|
| **`OnTriggerCheck` 与风触发（返）同一口径**（你的口径：什么时候用返的条件一致）—— 原先 `_should_pay` 对该类触发**一律同意** | `use_removal_like_wind` | `+noremovallikewind` | `_verify_removal_like_wind.py` 11/11 | 新增 `_ab_is_opp_removal`（判定「移走对方角色」类）+ `_opp_removal_worth`（复用返的口径）：我方前列全打得过 ⇒ 只有能拔对方后排应援才做；否则做。其余 OnTriggerCheck（看顶/抽/回收）仍默认执行 |
| **检索 7 项之①：条件加力计入选牌评分** —— `_select_value` 原先只看卡面力量，M16A1（实战 9500 力）在检索里只值 5 分 | `use_self_gain_in_pick` | `+noselfgainpick` | `_verify_pick_self_gain.py` 7/7 | 用 `_gain_of_full` 递归估算 `GiveSelf` 常驻加力（取各位置最大）：M16A1 估出 **+8000**、AK-12 的 +4500 也计入（150→195）。**遗留**：M16A1 含加力仍 -5 ⇒ `- c.cost * 40` 对 lv2 罚 80 分过重（检索拿到 ≠ 立刻付），下一轮按 gap/名次法校准 |
| **方向修正：费用惩罚不是瓶颈**（实测否证）—— 校准探针 `_calib_pick_cost.py` 把 K 从 40 降到 0，那批卡中位名次只从 33 升到 24，且 M16A1 的 cost 其实是 1 | — | — | `_calib_pick_cost.py` | 真因是**加分项整体缺失**：`M4A1` −185、`洛托` −60、`可露凯` −50、`ST AR-15` −40 全为负分，而 AK-12=195、联动潮=110 ⇒ 先补加分，费用惩罚留到最后复评 |
| **检索 7 项之③：覆盖触发图标**（ST AR-15 把全队触发图标改成「风」，你卡组 `8风少钱` 的核心件） | `use_icon_override_pick` | `+noiconoverride` | `_verify_icon_override_pick.py` 6/6 | −40 → **160 分**，名次 **41 → 5**；常量 200（依据：进 top 5 必须压过联动潮 110 档）|
| **检索 7 项之②：手牌减费**（可露凯 `cont InHand` + `LoseLevel`） | `use_hand_level_down_pick` | `+nohandleveldown` | `_verify_hand_level_down_pick.py` 6/6 | 两轮校准：+150 ⇒ 100 分/名次 11（拿不到）⇒ 取 **200**（总分 150，与 AK-12 同档）⇒ 名次 **38 → 5** |
| **统一校准标准**（新口径）：用户点名的卡都要进检索 **top 5**（检索实际只拿 1~3 张，top 8 等于拿不到）| — | — | 各选牌套件的名次断言 | 该标准让 `_verify_icon_override_pick.py` 的旧断言（top 8）**收紧**为 top 5 |
| **检索 7 项之④：自带终结能力（`Burn`）3 级优先** —— M4A1（lv3 8500 ＋ Encore 阶段 Burn 2）原本 −185 分 | `use_burn_finisher_pick`（**默认关**，`+allowburnfinisher` 可开） | `+noburnfinisher` | `_verify_burn_finisher_pick.py` 9/9 | 打开时：3 级 −95 → **255 分/名次 1**；0~2 级不加分（避免 lv3 卡卡手）。**默认关的原因**：三种「是否联动人」判据（`_is_kill_combo`/`_combo_climax_names`/`_has_combo_ability`）对 M4A1 全为 True ⇒ 无法与 029/074 分开；放开会挤掉任务卡（名次 1→7）并改变 `_verify_074_line` 检索线 ⇒ **待用户定「3 级时 M4A1 该不该压过联动斩杀」** |
| **③ 补卡组前提**：覆盖触发图标只在**风触发卡组**里加分（`_deck_has_wind_trigger()`）| 同上 | 同上 | `_verify_icon_override_pick.py` 6/6 | csm 场景不再被误抬，`8风少钱` 实测不变（名次 41 → 5）|
| **④ 按「卡组构筑」口径重做**（用户指正）：029(CSM) 与 M4A1(GFL) **不可能同卡组**，「谁压过谁」是伪问题；真正该分的是**高潮联动斩杀** vs 非高潮联动斩杀 | `use_kill_window_lv3_pick`（默认开；旧 Burn 判据默认关保留对照） | `+nokillwindowlv3` | `_verify_kill_window_lv3.py` 7/7 | 判据 = `_kill_window()` ＋ `_is_kill_combo` ＋ 有联动潮，常量 200。实测：非窗口差 **0**（不挤任务卡）、**窗口+斩杀人 5 → 205**、时计 3 无斩杀人差 0 |
| **记录层补完整局面**（用户要求：双方各区域卡具体是哪些 + 随机种子，便于还原） | `record_full_state`（默认开） | — | `_verify_shadow.py` 19/19 | `full_state` = 双方 `hand/stage(含横置)/waiting_room/clock/level/stock/memory/climax_area/deck` 卡号 + `turn`/`seed`/`rng_state` |
| **复原分歧率工具**（用户要求：改进后用 AI 复原同一局面，看分歧率能否下降） | — | — | `tools/replay_divergence.py`（样本管线已跑通） | 读 `full_state` 重建局面 → 当前代码重跑 → 旧/新分歧率对照 ＋ 未收敛样例；**诚实标注不覆盖** `ask_yes_no`/`choose_option`/`declare_attack`（缺当时的 `ctx`）|
| **检索 7 项之⑤：调度能力提成通用选牌加分** —— `_fetch_effect_tier` 早就分级，但加分只写在 `_lv3_set_ready` 分支里 ⇒ 0~2 级检索时 IDW 那类 act 检索型与普通卡同为 10 分 | `use_fetch_tier_pick` | `+nofetchtier` | `_verify_fetch_tier_pick.py` 7/7 | 常量 tier2=150 / tier1=80；**排除**资源型打手与斩杀联动人（各有专用加分）。实测：候选 IDW(tier2) + UMP9(tier0,30) ⇒ 开选 IDW、关选 UMP9（有区分度）|
| **检索 7 项之⑥：换潮人选牌加分**（维克托）—— 尝试后在回归 **109/125** 下**撤销**；前提已确认（`_is_climax_swapper`=True、`_select_value`=5 分/名次 39），但插入破坏了 `_select_value` 结构（默认关也无法恢复） | `use_swap_fetch_base`（默认关，占位） | `+noswapfetchbase` | —（套件已删） | 下轮先 read 清插入点块结构再重做；优先避开高频重算 view 的判据（`_climax_swap_needed`）|
| **检索 7 项之⑦：AK-12 过度偏好** —— 真因是**同名够用惩罚只写在 `_lv3_set_ready` 分支里**（手上 4 张 AK-12 仍拿第 5 张）；修法尝试（通用同名惩罚）让回归 109/125 ⇒ **撤销** | `use_same_name_pick`（默认关，占位） | `+nosamenamepick` | — | **共性根因（⑥⑦ 两次同症状）**：往嵌套函数 `_pick_key` 里插入引用闭包变量 `_lv3_set_ready` 的代码块 ⇒ NameError 冒到 `sorted(key=...)` ⇒ 选牌全崩。下轮改为在 `_pick_key` 定义前**预计算局部变量**或用**默认参数** |
| **检索 7 项之⑥换潮人 + ⑦同名够用：已落地**（⑥ 维克托按 `_is_climax_swapper and _climax_swap_needed` +170；⑦ 同名 ≥3 张 −120，实测 4 张时改拿别的、关开关则仍拿 AK-12） | `use_swap_fetch_base` / `use_same_name_pick` | `+noswapfetchbase` / `+nosamenamepick` | `_verify_swap_samename.py` | **插入点教训**：往嵌套函数 `_pick_key` 里插代码块会让 15~16 个套件红（三次尝试，根因未定位）；改插 `_select_value` 只 1 红且是预期叠加 ⇒ **选牌判据一律插 `_select_value`** |
| **replay 可信化 + 逐项 A/B**（你选 a）：`main` 候选补齐「发动效果/结束」、`ask_yes_no` 用 `ctx` 摘要可复原（近似）、修 `[True]==['True']` 的假 100% 分歧、新增 `--off` 逐项消融 | — | — | `tools/replay_divergence.py` | **结论：29 条样本下所有差异都只 1~2 条 ⇒ 不可区分**；「全关 7 项」与全开同为 41.4% ⇒ 这批局面上无净影响。**需再打 5~10 局**才能判效果 |

> ⚠️ 本批次暴露过大坑：六个加分常量（同名够用 / 调度可否兑现 / 单路联动 / 事件锁 /
> 0 级时计费 / 资源型打手）**只写了引用没写定义**，`NameError` 被 `except Exception: pass`
> 吞掉 ⇒ 这些规格此前**全部没生效**而 verify 全绿。已补齐并加护栏。详见 `AI_EVALUATION.md` §79.3。

### A2. 之前批次（细节见 `AI_EVALUATION.md` 对应章节）

| 主题 | 开关 | 消融 |
|---|---|---|
| 大活跃 / 前列中央型效果优先占中央、摆错主动换位 | `use_center_effect_prio` | `+nocenterfx` |
| 换位（含「最不亏」对齐） | `use_reposition` / `use_align_least_loss` | — |
| 风（伤害分配）：含持续加攻 / 已全胜则跳过对方前列 / 费用 tie-break | `use_wind_live_power` / `use_wind_skip_front` / `use_wind_cost_tiebreak` | `+nowindlive` / `+nowindskipfront` / `+nowindcost` |
| 3 级且时计 ≥6 不付时计费 | `use_clock_cost_guard` | `+nockguard` |
| 回血优先级（2–5 血+对方压缩率高+4 费 / 3 级无斩杀计划 / 3 级 6 血牌库≤5） | `use_low_deck_heal` / `use_heal_b_lane` | `+nolowdeckheal` |
| 先用完调度效果再出前排打手 | `use_fetch_before_front` | `+nofetchfirst` |
| 宝 / 袋「牌库顶 1 张进费用区」默认执行 | `use_treasure_stock` | `+notreasurestock` |
| 时计选卡避开高潮（斩杀回合例外） | `use_clock_avoid_climax` | `+noclockavoidcx` |
| 时计区斩杀联动人留手（等级条件化 + 同名多张时放一张） | `use_clock_kill_hold_lv2` / `use_clock_kill_fetch_pick` | `+noclockkillhold` / `+noclockkillfetch` |
| 换潮人禁止放入等级区 | `use_swapper_keep_out_level` | `+noswapperlvl` |
| 换潮：手里只有错潮时按区域需要选换潮人；斩杀优先 | `use_swap_any_climax` / `use_swap_kill_first` | `+noswapanymix` / `+noswapkillfirst` |
| 0 级时计费检索角色不硬出（付不起就不浪费登场效果） | `use_lv0_clock_fetch_guard` | — |
| 同名够用（手牌+场上 ≥3）不再拿 / 能立刻兑现的调度优先出场 / 集中型降档 | `use_same_name_enough` / `use_fetch_ready_play` / `use_fetch_excl_cx` | — |
| 单路联动人缺同名时优先拿 / 事件锁角色先打事件 | `use_single_lane_fetch` / `use_event_lock_order` | `+nosinglelanefetch` / `+noeventlock` |
| 多选一：按**付得起的费用**规划、精确斩杀率 | `use_mcq_cost_plan` | `+nomcqcostplan` |
| 下回合计划缺的潮优先拿 | `use_next_combo_plan` | — |
| 登场顺序 / 后排类型置换 / 后排只放类型卡 | `use_onplay_order` / `use_backtype_swap` / `use_backrow_type_only` | `+noonplayorder` / `+nobacktypeswap` / `+nobackrowtypeonly` |
| 自家牌库检视「私密化」（日志不暴露卡名） | — | — |

### A3. 已查清的死通道 / 存疑项（2026-09-26）

| 项目 | 结论 | 证据 |
|---|---|---|
| `_need_climax_swap` 被调用 **0 次** | **不是死代码，是卡组缺卡**。唯一调用点在 `_act_worth` 的换潮布尔分支，外层前提是「**检索高潮型的起动能力**」（能力 body 里同时含检索 op 与 `IsClimax`）。jp 池 16736 张里这类卡只有 **12 张**，而 `decks/AI_CSM.txt` 50 张里 **0 张** ⇒ 30 局 × 12 回合自然 0 次。用池里真实卡（`SBY/W136-051`、`GBF/S134-106S`）构造「手牌有联动人 + 一张不对的潮」后，该判据被**真实调用 1 次并返回 True**（换潮能力被放行）；另外 5 张卡是被前一道闸门 `_effect_has_targets` 正常挡下的 | `tools/_verify_needswap_reach.py`（5/5）、`tools/_q_needswap.py` |

---

## B. 还没做

| # | 项目 | 现状 / 卡在哪 | 需要你定的口径 |
|---|---|---|---|
| 1 | **MCTS / 模拟器打分**（你最初的「让 AI 自己学」路线） | `use_sim_score` / `+v2` 默认**关**；`simulate_act` 有 **87% 返回 None**（大量 op 没实现推演）⇒ 现在打开只会噪声更大 | 是否继续补 op 覆盖率，还是先放弃模拟路线、把启发式做厚 |
| 2 | ~~换潮判据 `_need_climax_swap` 0 次调用~~ → **已查清，见 A3** | 不是死代码，是 CSM 卡组里没有这类卡 | — |
| 3 | 联动解析层漏识别 | 已知 **16 处**卡面联动没解析出来 ⇒ 这些卡的「凑联动」策略天然失效 | 是否逐个补（需要你给几张实际在用的卡号） |
| 4 | standby（应援待机）潮的细节 | 未接线 | 口径待你说明 |
| 5 | 压缩率 / 刷新罚血 | `use_compression` / `refresh_penalty` 参数存在但**没接线**到决策 | 你要它们影响哪一层（选牌 / 走位 / 是否刷新） |
| 6 | `clock_as_cost()` | 默认关（时计当费用的定价） | 何时该把时计费算成真成本 |
| 7 | 低频 jp-only op | 6 个 op 引擎里有、AI 完全没用 | 需要时再评估 |
| 8 | `_is_last_kill_lane`（097 全推那条） | 目前不看资源状态 | 是否要「磨底后全推」也考虑资源余量 |
| 9 | 时计费拦截覆盖面 | 只覆盖走到 `ask_yes_no` 的 prompt | 是否要扩到所有时计费入口 |
| 10 | **数值标定** | 现在都是**我定的代理值**：资源型打手 150、补横置对象 120、回血提前 200 / 回收压后 150、稳定检索 180、同级惩罚 200…（尺度：选牌面值 ≈ 力量/100 + 等级×50，095 = 45）。**任务卡线已完成实测校准**（gap/名次法，见 A1）；其余仍是估值 | 你说了算 —— 你给目标行为，我调数值并跑 A/B 给数据 |
| 12 | **`_effect_value` 未计入「横置角色一次行动」的机会成本**（本轮效果发动校准暴露） | 校准数据：门槛 2.5 时发动次数 4 倍、总收益 2.3 倍（178.7 vs 76.2），**但**两个既有 SPSA 都以**胜率**为目标把门槛往上调（6.31 / 7.25）⇒ 被放行的那批 2-4 分效果在胜率上是负的，即 `_effect_value` 高估了它们（横置 = 放弃一次攻击/一个行动位，没有扣分）。现保持门槛 6 不动 | 要不要把「横置机会成本」建成显式项（现成尺度参考：`BRAINSTORM_REST_COST = 1.0`），还是只对「横置自己」的起动能力扣 |
| 11 | `alarm_keep_onplay`（Alarm 卡留手：带 OnPlay 的 Alarm 卡不当时计材料） | 属性**没在 `__init__` 里登记**（靠 `getattr(self, …, True)` 兜底，实测 `getattr(ai,'alarm_keep_onplay',None) is None`），也不在 `ws/simulate.py` 的开关白名单里 ⇒ ① 没法用 `+no*` 消融；② 克隆/推演局面里该开关会被重置（`_verify_sim_on.py` 专查这类问题）。当前**行为正确**（默认 True） | 要不要补齐登记（会新增消融入口与推演一致性保障） |

---

## C. 每次汇报的模板

```
## 本轮做了
1. <规格原话> → 开关 `use_xxx` / 消融 `+noxxx` / 套件 `_verify_xxx.py`
   实测：<可观测差异，带数字>
...

## 还没做
1. <项目>：<卡在哪> —— 需要你定：<口径问题>
...
```

---

## D. 最新定位（2026-09-26 用户报告，待你定口径）

| # | 项目 | 现状 / 卡在哪 | 需要你定的口径 |
|---|---|---|---|
| 12 | **绊（Bond）无目标时仍付代价**（AN-94 的 OnPlay：休息室没有 AK-12 却照样丢了一张手牌） | **引擎层**行为：`ws/abilities.py::trigger_auto` 先付 cost 再跑 body，而 `ws/effects.py::6242` 的 `Bond` 在休息室没有目标时直接 `return` ⇒ 代价白付。AI 侧拦不住（`PayCost(Discard 1 IsCharacter)` 不是询问，没走 `ask_yes_no`） | 要不要在引擎加一道前置检查「body 会空转就不发动」（规则上也成立：效果不能产生变化时不必发动）；影响面较大，需要你点头 |
| 13 | 推演不显示**效果内的目标选择**（UMP9 的 OnPlay 只显示「→ 已执行」，看不到它选了谁） | `GFL/SZ11-006 UMP9` 的 OnPlay = `TargetLocation(Stage) + ChooseCharacterFromTargets + GainEffect→GainAbility(OnReverseOpponent)`；推演只记录 `_RecordingAI` 的「出人 / 攻击」两类决策点，效果内的选牌/选人**没有**写进推演文本 | 要不要把效果内目标选择也写进推演（输出会明显变长，建议单独一节或加开关） |

> **更新（同日，用户定稿）**：
> - **D-12 已落地**：引擎加了 `_would_fizzle`（**深扫** `Bond` —— 它是 `PayCost` 的子节点，
>   只看顶层会漏，这个坑由套件当场抓出），插在 `_execute_entry` 的**计次数与付代价之前**
>   ⇒ 休息室没有目标时整个能力不发动、代价不付。
> - **AN-94 的 act 判据已按你的要求回退**：去掉「看牌库有没有值得亏一手的目标」，
>   改成「**玩家 0 级时不发动**」（1 级及以上照常）。
> - 套件 `tools/_verify_selfleave_act.py`（11/11）；开关 `use_self_leave_act_guard`、
>   消融 `+noselfleaveact`；回归 **97 个套件全绿**。
> - **D-13（推演不显示效果内目标选择）仍未做**，等你选「单独一节」还是「加开关」。

---

## E. 攻击顺序：攒加攻型攻击者（用户规格 2026-09-26，已完成）

| 规格 | 开关 | 消融 | 套件 | 实测 |
|---|---|---|---|---|
| `CSM/S96-011` 的 2 效果（`auto/OnOtherAttacks → GainPower(1000)`，**其他**《デビルハンター》/《悪魔》角色攻击时本卡 +1000、可叠加）：现在打不过对位、但**攒够同伴攻击就能打过** ⇒ 本回合先让同伴打（延后它自己） | `use_attack_buildup_order` | `+noattackbuildup` | `_verify_attack_buildup.py` | 10/10；011(1500) vs 对位 2000 + 1 个站立同伴 ⇒ 延后；无同伴可先打 / 现在就打得过 ⇒ 不延后 |

数据与结论：

- 011 的效果 2 确认是 `auto/OnOtherAttacks → GainPower(1000)`（可叠加）。
- 「按加攻后的力量判断**对位目标**」这半边**本来就成立** —— 引擎在每次同伴攻击后真的加攻并刷新，
  AI 下一次决策看到的 `ci.power` 已含累积加攻。
- 缺的是**顺序意识**：`declare_attack` 是单步贪心，本来没有攻击次序逻辑
  （`_attack_order` / `_pick_attacker` ×0）。现在在候选循环开头做延后：
  `_on_other_attacks_gain(ci)` 认这种加攻，`_should_delay_buildup(ci, player, game)` 判
  「现在打不过 ∧ 有其他可攻击同伴 ∧ 加满后能打过」⇒ `continue` 跳过它，让同伴先攻击。

**待做**：推演为「效果内的目标选择」**单独开一节**（你已选「单独一节」）——
需要改 `ws/ai_plan.py` 两处：`_RecordingAI` 记录效果内选牌/选人 + 输出按新一节分组。

> **更新（同日）**：**D-13 已落地（按你选的「单独一节」）** ——
> `ws/ai_plan.py` 的 `_RecordingAI` 增加 `picks`（重写 `choose_cards`，记录效果内选牌/选人），
> `rollout_on` 输出末尾追加「**—— 效果内选择 ——**」一节（放在末尾而非插进动作流，
> 否则会切断既有的阶段分节）；最多 24 条 + 超出提示。
> 实测：`检索：选择要加入手牌的卡（可不选） → 仕事のご褒美 姫野`。
> 套件 `tools/_verify_plan_picks.py`（7/7）；回归 **99 个套件全绿**。
> 至此 D 节 12 / 13 两项都已完成。
