# 桌面端单机对战棋盘参考（Tk UI）

> 目的：把桌面**单机**（`ws/tkui.py::TkHumanController`，tkui.py:106 起）的棋盘布局与玩家操作流整理成规格，供安卓版（Kotlin/Compose）对齐。
>
> 证据范围：`ws/tkui.py`（主要）、`ws_client.py`（联机客户端，用于对比）、`ws/proxy.py`（服务器端 ProxyController，op 流）、`ws/wsproto.py`（消息种类）。**未修改任何文件**；本文只写代码中确证的内容，找不到实现的一律标注「未找到」。
>
> 关键前提：桌面**单机**与桌面**联机**共用同一套 Tk 棋盘渲染代码（联机侧 `ws_client.py` 也调用 `TkApp`）；只有「决策来源」不同——单机由 `TkHumanController._wait` 直接弹窗，联机由服务器 `req` 反向下发。安卓端只有 op 流 + req/resp（见第 4 节）。

---

## 1. 棋盘布局

### 1.1 顶层三列（`_build_layout`，tkui.py:1355-1484）

`main` 帧内按 pack 顺序排三列：

| 位置 | 组件 | 宽度/说明 | 行号 |
|---|---|---|---|
| 左 | `hand_side` 手牌列 | 固定宽 `SZ(256)` | tkui.py:1361-1366 |
| 中 | `left`→`board` 对战区 | `expand=True` 占满剩余 | tkui.py:1389-1394 |
| 右 | `right` 日志列 | 固定宽 `SZ(440)` | tkui.py:1439-1441 |

**手牌列**（tkui.py:1367-1385）自上而下：
- `hand_title`「🂠 手牌（N）」+ `⇄` 切换按钮（仅 AI vs AI 时切显示哪一方手牌，`_hand_switch_clicked`，tkui.py:1803-1814）
- `hand_grid`：**2 列**网格（`row = i//2, col = i%2`，tkui.py:3113-3114）
- `hint`：金色提示条（`wraplength=SZ(230)`，tkui.py:1380-1383）
- `actions`：动态按钮区，**所有操作按钮都出现在这里**（tkui.py:1384-1385、5808-5842）

**日志列**（tkui.py:1443-1476）：顶部「⚙ 对战控制台」按钮（打开独立 Toplevel）+「📜 日志」标题 + `Text`（`wrap="char"`）+ `ttk.Scrollbar`（日志独立滚动）。日志按行着色：turn/dmg/battle/trig/refresh/warn/move/enter/reveal/encore/phase/clock/info（tkui.py:1463-1476），只保留最后 1200 行（tkui.py:1688-1694）。

### 1.2 双方棋盘面板（镜像结构）

对手面板 `opp_panel`（tkui.py:1401-1418）：`_player_col(side="left")` 内自上而下是
`opp_title` → `opp_stats` → **等级/时计行**（`_build_sub_row`）→ **后排 + 高潮区**（`_build_back_row`）→ **库存 + 前排**（`_build_front_row`）；面板右侧另起一列 `_build_side_col`（休息区/牌组区/回忆区）。

我方面板 `my_panel`（tkui.py:1422-1438）完全镜像：**前排 → 后排 → 等级/时计 → title/stats**，side_col 顺序反向（回忆区/牌组区/休息区）。两块面板都 `anchor="center"`、`padx=14 pady=5` 且不拉伸，中间是固定 `SZ(20)` 高的分隔条（tkui.py:1419）。

行内构成：

| 行 | 内容（从左到右） | 行号 |
|---|---|---|
| front 行 | **库存区**（`STOCK_W×STOCK_H`=110×170 基准）贴住 C0，无 spacer + 前排格 C0/C1/C2 | tkui.py:1500-1519 |
| back 行 | **高潮区**（横版框）+ `SZ(42)` spacer + 后排格 B0/B1（错位对齐前排中心线） | tkui.py:1540-1557 |
| sub 行 | **等级区**竖版 canvas（120×120，框高 +14）+ 12px 间距 + **时计区**横版 canvas（460×92，框高 +14） | tkui.py:1559-1584 |
| side 列 | 回忆区 / 牌组区 / 休息区，每块 `pady=12`；框尺寸：回忆=高潮=`MEMORY_W×MEMORY_H`，牌组=休息=`DECK_W×DECK_H` | tkui.py:1521-1538 |

**舞台格结构**（`_slot_row`，tkui.py:1586-1646）：格子 `SLOT_W×SLOT_H`=148×206（基准），实际 frame 高 `SLOT_H+34`；底部是**预建的两行信息条**，上部是固定高度卡图容器 `art_h = max(60, SLOT_H+34-2*row_h-8)`（tkui.py:1588-1590、1626-1630）。格子 `padx=6`（tkui.py:1602）。frame/label/info 三者都绑定输入事件：

```python
w.bind("<Button-1>", lambda e, k=key, i=i: self._slot_clicked(k, i))          # tkui.py:1631
w.bind("<Button-3>", lambda e, k=key, i=i: self._slot_right_clicked(...))    # tkui.py:1632-1634
```

### 1.3 各区域显示什么

| 区域 | 显示内容 | 行号 |
|---|---|---|
| 舞台格 | 卡图（无卡名文字，卡图缺失时退回 `卡名前7字 + 〔横〕/〔倒〕`）+ 信息条一：`攻N 魂N LN 费N`（数值与印刷值不同时**变红加粗**）；信息条二（仅攻击中或有指示物时显示）：`⚔攻击中`、`◆N` | tkui.py:2812-2833 |
| 横置/倒置 | `rest` → 卡图 `rotate=270`（我方）/`90`（对方）；`reverse` → `rotate=180`；`stand` → 0 | tkui.py:2797-2800 |
| 指示物（marker） | 有 marker 的格子边框**紫色** `#a78bfa`（区别于选中金框/默认 `#3a4152`）+ 信息条二 `◆N` | tkui.py:2771-2776、2826-2832 |
| 等级区 | 竖排堆叠、每张露 12px、卡图 `rotate=270` 宽 112、右上角 `×N`；空时显示「等级区」 | tkui.py:2850-2877 |
| 库存（费用）区 | 卡背图 `rotate=270/90` 堆叠、每张露 8px、右上角 `×N`；空显示「费用区\n空」；**无点击绑定** | tkui.py:2879-2918 |
| 时计区 | 横向一排、每张基准 62×86、间距 2px；横版原画的高潮卡自动 `rotate=90` 竖放；右下 `×N` | tkui.py:2920-2957 |
| 高潮区 / 回忆区 | 只显示**最上面一张**（`cards[-1]`）+ `×N`；回忆区 `face_down` 卡显示卡背 + 「裏」 | tkui.py:2959-3001 |
| 牌组区 | 卡背图（`assets/cardback.png`，缺失则画 WS 图案）+ `×N`；**无点击绑定** | tkui.py:3003-3035 |
| 休息区 | 最上面一张 + 「休息区 ×N」 | tkui.py:3061-3083 |
| title/stats | `我方 · {名}  ◆当前回合`；`等级N 时钟n/7 费N 手牌N 牌库N 等待室N(高X) 记忆N` | tkui.py:1666-1672、3085-3087 |
| 手牌格 | 卡图 110×153 + 下方仅 `LN` `费N`（**不显示攻/魂**）+ 右上角金色「新」角标（最近一次入手）+ 选中黄框 | tkui.py:3095-3222 |

> 注意：棋盘格与手牌格**都不显示卡名文字**（仅卡图）；名字只在卡图加载失败时作为兜底文本出现。区域弹窗里才同时显示卡图 + 卡名（tkui.py:5378-5385）。

### 1.4 尺寸、缩放与卡图适配

- **基准设计尺寸**（类常量 tkui.py:838-848；实例化并乘 `SZ()` tkui.py:1062-1070）：SLOT 148×206、MEMORY_H = `max(84, round((148-8)*(148/206)))+18` ≈ 119、DECK 148×206、LEVEL 120×120、CLOCK 460×92、STOCK 110×170、手牌图 110×153。
- **`SZ(v) = round(v * UI_SCALE * DPI_FACTOR)`**（tkui.py:38-40），DPI 因子取自 `winfo_fpixels("1i")/96`（tkui.py:909-913）。
- **窗口可自由缩放**：`root.resizable(True, True)`（tkui.py:878）；`<Configure>` 绑定一次（tkui.py:882）→ 250ms 防抖（tkui.py:1077-1100）→ `_fit_scale_to_window`：按窗口高度反推 `target = h/(base_h*DPI)` 并**整体重建棋盘布局**（tkui.py:1105-1190），重建间隔限制 0.6s，另有一次 ±15% 幅度保护的二次修正（tkui.py:1194-1221）。
- **初始窗口尺寸**：未找到显式 `geometry("WxH")`。尺寸由内容请求尺寸决定，而 `scale = compute_ui_scale(屏幕宽, 工作区高)` 保证 `1922×1394`（`_BASE_W`/`_BASE_H_FULL`，tkui.py:32-34）的基准内容能整屏放下（tkui.py:62-73），窗口只在超出屏幕时被 clamp（tkui.py:971-980），初始位置居中（`center_root`，tkui.py:936-1019）。
- **卡图**：`_photo(card_id, width, rotate)`（tkui.py:1276-1314）——宽度再乘 `SZ()` 并**量化到 8px**（防抖缓存命中）、缓存 key `(card_id,width,rotate)`、上限 2000 张清一半、解码失败 400ms 后自动重试（tkui.py:1316-1353）。旋转由 `gdi_image.get_photoimage(root, path, width, rotate=rotate)` 完成（tkui.py:1302）。横置时用 `SLOT_W-8` 宽（贴框），直立用 `SLOT_W-14`（留边）（tkui.py:2801-2811）。
- **未找到**手动卡图大小/缩放设置（无鼠标滚轮缩放、无设置项；`<MouseWheel>` 只出现在规则窗 tkui.py:2156-2157 与牌组编辑器 tkui.py:10432）。

---

## 2. 玩家操作清单（触发方式 → 结果）

总述：**桌面棋盘不使用拖拽，全部是「左键点选 + 再点目标」两步式 + 弹窗/按钮**。`<B1-Motion>`、`_drag_start/_drag_release` 只存在于牌组编辑器（tkui.py:10521-10557），对战棋盘**未找到任何拖拽**。右键**只用于查看卡详情**，不弹上下文菜单。

状态机：引擎线程 `_wait` 把 `pending` 放进 `pending_q`（tkui.py:123-155），UI 线程每 60ms 取一次（`_process_pending`，tkui.py:3224-3242）并渲染（`_render_pending`，tkui.py:3244-3352），玩家操作经 `_deliver` 回填 `result_q`（tkui.py:5844-5871）。

### 2.1 主阶段（pending `type="main"`）

主阶段面板渲染（tkui.py:3265-3281）：hint = 「主要阶段：点手牌出牌 / 点己方角色换位或使用能力 / 结束主阶段」，按钮区只有一个 **「结束主阶段」（金色 primary）→ `{"action":"end"}`**（tkui.py:3273-3275）。

| 操作 | 触发 | 结果 / 行号 |
|---|---|---|
| **从手牌打出角色** | 左键点手牌上的角色卡 → 卡框亮金（hint「已选 X：点击场上位置放置（可覆盖）」）→ 左键点目标格 | `{"action":"play","hand":idx,"pos":pos}`；pos = `my_front:i` 或 `my_back:i+3`（tkui.py:5708-5731、5542-5567） |
| 放到**已占**格 | 点已占格 | 该格闪一下 + 按钮「覆盖放置」（primary）/「取消」二选一，确认后才提交（tkui.py:5553-5566） |
| **取消选牌** | 再点同一张手牌 | 清除选中（tkui.py:5724-5726） |
| **使用事件卡** | 左键点手牌上事件卡 | **无二次确认**，立即 `{"action":"event","hand":idx}`（tkui.py:5714-5719）；引擎拒绝时 hint 显示「无法使用 X：条件不满足，原因见日志」（tkui.py:465-472） |
| **高潮卡** | 主阶段点高潮卡 | **无反应**（`_hand_clicked` 的 main 分支只处理 event/character，tkui.py:5712-5731）；高潮只能在**高潮阶段**的专用弹窗打 |
| **使用角色【起】能力** | 左键点己方舞台角色 → 若有【起】能力，按钮区**纵向**列出最多 6 个按钮，文本为去费用/去【起】标记后的正文（`_choice_text` 截 26 字） | 点按钮 → `{"action":"act","pos":pos,"idx":act序号}`；`idx` 是**该卡 act 类能力中的序号**，不是 abilities 总下标（tkui.py:5605-5621、399-431、473-496） |
| 能力多于 6 个 | 第 7 个起**只显示一行提示**「…另有 N 个能力（右键查看）」且按钮无回调 | 也就是说 >6 条【起】时多余能力**在当前 UI 上无法选择**（tkui.py:5620-5628，右键打开的是卡详情而非能力菜单） |
| **换位 / 移动到空位** | 左键点己方舞台角色（无能力按钮时等价于直接进入移动模式；有能力时点完按钮后同样已进入移动模式）→ 再左键点目标格 | `{"action":"move","from":frm,"to":to}`；目标已占 → 交换，空位 → 移动（tkui.py:5568-5577、5647-5651、497-508） |
| 取消移动 | 再点**本格** | 清除 `_move_from`（hint「已取消移动」，tkui.py:5569-5574） |
| 点空位 | 无选中且点在空格 | 仅 hint：「空位：请先点击手牌放置角色，或点击场上角色进行移动」（tkui.py:5601-5604） |
| **结束主阶段** | 按钮「结束主阶段」 | `{"action":"end"}`，`do_main_phase` 归档操作后 return（tkui.py:509-511）。**未找到「结束回合」按钮**——时钟/抽牌/高潮/攻击/结束阶段由引擎在返回后继续推进 |

### 2.2 高潮阶段（pending `type="climax"`）

`do_climax_phase`（tkui.py:506-537）先广播 `StartClimaxPhase`，再弹 `_show_hand_pick_dialog`（tkui.py:3282-3285）：
- 标题「高潮阶段：选择 1 张高潮放入高潮区（或跳过）」；
- 该弹窗**列出全部手牌**，但只有高潮可选（`only_climax=True`）；**颜色条件不满足**的高潮卡由 `disabled_ids` **置灰 + 副标题加「·色不足」+ 点击响铃**（tkui.py:515-518、4233-4272）；
- 按钮「放入高潮区」/「跳过」；确认后 `game.move_to(ci,"climaxarea")` + `OnClimaxPlay`（tkui.py:519-537）。

### 2.3 攻击阶段（pending `type="attack"`）

攻击者候选由 `declare_attack` 生成（tkui.py:538-573）：
- 前排（CENTER_STAGE 0/1/2）中 `state=="stand"` 者，附 `facing`（正对角色 info）；
- **后列（BACK_STAGE 3/4）中站立且带 `_backrow_direct_ok` 标记者也可入选**（后列直接攻击，BD/W125-085），其 `facing=None`（tkui.py:553-568）——这一点联机 op 流做不到，见第 4 节。

| 操作 | 触发 | 结果 / 行号 |
|---|---|---|
| 选攻击者 | 左键点己方站立前排格 | 有对位 → 弹 `_show_attack_confirm_dialog`；**无对位 → 直接直击** `{"pos":pos,"type":"direct"}`（tkui.py:5634-5640） |
| 选攻击类型 | 弹窗三按钮：**「正面攻击」**（frontal）/ **「侧击（魂-{对位等级}）」**（side）/「取消」 | `{"pos","type"}`（tkui.py:4485-4512） |
| 放弃攻击 | 弹窗「取消」/ X / Esc | `_finish_dialog(win,"cancel")` → 重新渲染 attack pending，回到选攻击者（tkui.py:4518-4531） |
| 结束攻击 | 按钮「结束攻击」 | `_deliver(None)`（tkui.py:3291） |
| 提示 | hint = 「攻击阶段：点前排角色攻击（只能攻击正对位，无对位则直接攻击）」（tkui.py:3287） | |
| 过期攻击 UI 防护 | `_slot_clicked` 的 attack 分支先校验 `game.phase=="attack"` 且 `turn_player is me`，否则忽略点击（tkui.py:5616-5627） | |
| 攻击中显示 | 信息条二「⚔攻击中」（tkui.py:2825-2832）；点选时用 `_flash_slot` 亮金框。`_highlight_attack`（金色正面/蓝色侧击/红色直击）**定义在 tkui.py:1781-1801，但单机路径未找到调用点**——唯一调用在联机 `ws_client.py:1613` | |

### 2.4 反击步骤 / 助太刀（pending `type="counter"`）

`use_counter`（tkui.py:608-673）先做限制检查（`CannotUseBackup`、攻击方 `_ATT_BACKUP_BLOCK_MARKS`、`BlockOpponentBackup`，tkui.py:610-621），然后**总是弹窗**（无可用的则按钮区只有「不使用」）：
- `_show_counter_dialog`（tkui.py:4349-4482）：非模态，位置贴我方前排右侧、垂直居中（tkui.py:4446-4478）；
- 顶部显示「反击：{攻击者}（攻 X 魂 Y）」→「攻击」→ 防守者（攻 X）；
- 若对方本次触发检查有记录，附一块「对方触发检查：」卡图缩略 + 触发结果/是否执行（tkui.py:4377-4422）；
- 可点行「使用 {卡名}（+N）」（`cursor="hand2"`，tkui.py:4430-4435）+ 底部「不使用」（金色，tkui.py:4438-4440）；Esc / X = 不使用；
- 另外在 counter 状态下**左键点手牌中的助太刀也会被接受**（单选，tkui.py:5737-5739）；
- 使用成功后 `game.pay_stock` + 移入休息室 + `defender.power_bonus += N` + `OnUseThisCardsBackup`/`OnUseAnyBackup`，并**向攻击方控制器发确认 `ask_yes_no`**（tkui.py:632-661）。

### 2.5 再演（pending `type="encore"`）

`decide_encore`（tkui.py:387-390）→ `_show_encore_dialog`（tkui.py:3366-3396）：角色卡图 + 卡名 + 「库存：N —— 支付 3 费以横置状态回到舞台？」+ 按钮「再演（3费）」（金色）/「不演」；X / Esc = 不演。

### 2.6 处理队列顺序（同时触发的效果 / 再演）

`choose_encore_event`（tkui.py:575-585）→ `_show_encore_order_dialog`（tkui.py:3590-3677）：卡图横排；卡图下蓝字是**枠位**（同名卡区分）、金/灰字是「能力N」或卡名；点卡图选中（黄框，可再点取消）→「确认（先处理所选）」；或「全部按默认顺序」；返回值 `len(events)` 表示全默认。

### 2.7 查看区域 / 查看卡详情

| 想看的区域 | 操作 | 效果 / 行号 |
|---|---|---|
| 等级区 | 左键点等级区 | `_show_zone_dialog("等级区")`（tkui.py:2876-2877） |
| 时计区 | 左键**或右键**点时计区 | `_show_zone_dialog("时计区")`（tkui.py:2927-2928） |
| 回忆区 / 高潮区 | 左键点该横框 | `_show_zone_dialog(标题, cards)`（tkui.py:2962） |
| 休息室 | 左键点休息区 | `_show_zone_dialog("休息区")`（tkui.py:3083） |
| **卡组顶** | — | **未找到**：`_render_deck`（tkui.py:3003-3035）没有绑定任何鼠标事件，「看卡组顶」只作为**效果**出现（`reveal_up_to` → 弹窗，tkui.py:3891-3954） |
| 库存（费用） | — | **未找到**查看入口（`_render_stock` 无 bind，tkui.py:2879-2918） |
| 指示物 | 打开该角色详情 → 点「指示物（N）· 点击查看」或尾部「…+N 更多」 | `_show_zone_dialog("指示物", markers)`（tkui.py:5129-5185） |

`_show_zone_dialog`（tkui.py:5336-5408）：网格弹窗，标题「{区名}（N 张，从上到下为堆叠顺序）」，卡图 + 卡名（长名自适应缩字号 `_fit_name_font`，tkui.py:5783-5806）；`face_down` 卡显示卡背/「裏向き」且**右键不打开详情**（信息保密）；卡上右键 → 卡详情；「关闭」按钮，并把鼠标自动 warp 到关闭按钮（tkui.py:5391-5398）。

**查看某张卡详情**：
- 舞台格右键 → `_slot_right_clicked`（tkui.py:5647-5665，我方/对方格都可）
- 手牌右键 → `_hand_right_clicked`（tkui.py:5696-5705）
- 任何弹窗/区域弹窗里的卡右键 → `_show_card_detail_by`（tkui.py:3880-3889）

`_show_card_detail`（tkui.py:4533-5230）内容：260px 卡图（**右键卡图再放大到 540**，tkui.py:4553-4566）｜卡名（左键复制）+ 编号（左键复制）+ 类型/等级/费/攻/魂 + 特征 + 触发 + 组合技 + 完整效果文本 + 「被赋予效果」块 + 指示物缩略图行 + PR 卡获取途径。关闭按钮：**左键关闭（鼠标留在原位）/ 右键关闭（鼠标返回来源卡）**（tkui.py:5188-5195）。

### 2.8 其它桌面棋盘上存在、容易被忽略的操作

| 操作 | 位置 / 行号 |
|---|---|
| 🔁 置换（mulligan）多选弹窗「确认置换 / 不置换」 | tkui.py:3254-3259 |
| ⏱ 时钟阶段：「选择 1 张手牌放入时钟并抽 2 张」，按钮「放入时钟 / 跳过」 | tkui.py:3267-3272 |
| ⬆ 升级：从时计区底部 7 张选 1 张进等级区，弹窗下方**只读展示**升级后仍留在时计区的卡（`remaining`） | tkui.py:3348-3352、327-339 |
| 🗑 结束阶段手牌超限弃牌（多选，正好 N 张） | tkui.py:341-350 |
| 🔄 风潮交换（卡组侧/手牌侧各选） | tkui.py:591-606、3752-3829 |
| 📖 「检视卡组」逐张翻开：按钮「翻开」/「结束」（返回实际翻了几张） | tkui.py:3891-3954 |
| 🔀 重排卡组顶：**按点击顺序**（先点=卡组顶），可再点取消 | tkui.py:3956-4033 |
| 🔢 宣言数字：范围 ≤12 用按钮逐个选，更宽范围回退 Spinbox | tkui.py:4130-4174 |
| ✅ 触发检查确认窗（翻出的卡 + 「确认」） | tkui.py:3831-3878 |
| 📢 伤害序列窗（伤害数/来源/翻牌/结果） | tkui.py:3678-3750 |
| ℹ️ 纯通知窗（退场理由等，「知道了」） | tkui.py:3398-3422 |
| 👁 非阻塞展示窗 `show_flipped`：下一个决策弹窗渲染时**自动关闭** | tkui.py:675-710、5846-5855 |
| 🎛 对战控制台（独立窗）：返回 / 重开 / 重启 / 🐢慢速 / ⏸暂停 / 🧠AI 模拟策略 / 应用玩家纠正 / 查看纠正规则 / 清空纠正 / 🧪AI 训练控制台 | tkui.py:1825-1923 |
| 🏁 对局结束时按钮区换成「返回主菜单」+ hint 显示胜者 | tkui.py:1690-1692 |

---

## 3. `TkHumanController` 的决策交互

### 3.1 决策线程模型（`_wait`，tkui.py:123-155）

1. 若会话已停止 → 抛 `SessionStopped`；
2. 置 `_redraw_requested = True`（让 UI 在弹窗前把棋盘刷新到最新）；
3. **清空 `result_q` 残留**（防双击/旧弹窗的陈旧答案被本次决策吃掉）；
4. 记录 `self._last_pending = pending`（供窗口缩放重建后恢复）；
5. `pending_q.put(pending)`；
6. 以 0.25s 轮询等 `result_q`，期间只要检测到停止就抛 `SessionStopped`。

UI 侧：`_process_pending` 每 60ms 取 pending（tkui.py:3224-3242，异常只打印不中断循环）→ `_render_pending`（tkui.py:3244-3352）。`_render_pending` **开头无条件清空**选中态/移动态/高亮/按钮区（tkui.py:3245-3250），即每次新决策都会重置交互中间态。

### 3.2 各决策点对应的界面

| 控制器方法（tkui.py 行） | pending `type` | 界面 | 渲染行 |
|---|---|---|---|
| `choose_cards` 194-216 | `choose` | 网格多选弹窗，`min..max`，「确认（选 a-b 张）」/「不选/取消」（仅 min==0 时给） | `_show_card_dialog` 5409-5530 |
| `ask_yes_no` 252-266 | `yesno` | 确认弹窗（标题「执行效果」，框内金行「【卡名 · 触发词】」+ 卡图） | `_show_yesno_dialog` 3424-3502 |
| `choose_option` 268-271 | `option` | 选项按钮/列表弹窗 | `_show_option_dialog` 3504-3588 |
| `choose_order` 273-277 | `seqorder` | 按执行顺序依次点击，「确认顺序」/「按默认顺序」 | `_show_seq_order_dialog` 4035-4128 |
| `choose_open_position` 279-289 | `openpos` | 一列位置按钮（标签 = `_POS_NAMES`） | `_show_open_pos_dialog` 4176-4197 |
| `choose_standby_slot` 291-307 / `choose_any_slot` 309-325 | `openpos` | 同弹窗，标签带**当前占用卡名**并提示「已占位将覆盖，旧卡送控室」，**可选已占格** | 同上 |
| `choose_level_up_card` 327-339 | `levelup` | 卡片单选弹窗 + 时计剩余只读条 | 3348-3352 |
| `choose_discard` 341-350 | `choose` | 多选（正好 need 张） | `_show_card_dialog` |
| `decide_mulligan` 352-360 | `mulligan` | 手牌多选，标题注明先后手 | `_show_hand_pick_dialog` 4199-4305 |
| `decide_clock` 362-375 | `clock` | 手牌单选 | 同上 |
| `choose_clock_card` 377-385 | — | 复用 `decide_clock` 存下的 `_clock_pick` | |
| `decide_encore` 387-390 | `encore` | 再演确认窗 | 3366-3396 |
| `notify` 392-397 | `notice` | 通知窗「知道了」 | 3398-3422 |
| `declare_attack` 538-573 | `attack` | 无弹窗；只点亮可选攻击者（点格子后弹类型确认） | 3286-3291、4485-4517 |
| `choose_encore_event` 575-585 | `encore_order` | 处理队列顺序窗 | 3590-3677 |
| `show_damage` 587-589 | `damage` | 伤害序列窗（确认后继续） | 3678-3750 |
| `choose_exchange` 591-606 | `exchange` | 卡组侧/手牌侧双选窗 | 3752-3829 |
| `use_counter` 608-673 | `counter` | 反击窗（贴前排右侧） | 4349-4482 |
| `show_flipped` 675-710 | — | 非阻塞展示窗，注册进 `_display_windows`，下个决策时自动关 | 675-710 |
| `confirm_flipped` 712-722 | `confirm_flipped` | 触发检查确认窗 | 3831-3878 |
| `reveal_up_to` 724-732 | `reveal` | 逐张「翻开」/「结束」 | 3891-3954 |
| `reorder_cards` 734-742 | `reorder` | 按点击顺序重排 | 3956-4033 |
| `choose_number` 744-749 / `ask_number` 751-762 | `choose_number` | 数字按钮（≤12）/Spinbox | 4130-4174 |

### 3.3 `do_main_phase` 主循环（tkui.py:399-504）——手机端最需要复刻的部分

```
while not game.game_over():                       # 399
    if player._end_main_phase: break              # 401-404  效果强制结束主阶段
    _flush_event_queue(game)                      # 405-406  上一步产生的再演/退场事件**立刻**处理
    refresh_continuous(player / 对方)             # 407-408  常驻效果即时刷新（力量/条件）
    构造 pending: hand / stage(5格) / acts        # 409-431
    r = self._wait({"type":"main", ...})          # 432      阻塞等玩家
    if not isinstance(r, dict): continue          # 433-435  脏结果丢弃
    按 r["action"] 分派 play/event/act/move/end   # 436-511
```

**「这一步能不能做」的校验方式**（关键语义）：UI **不预判合法性和费用**，只负责把意图装成 dict；合法性全部由引擎在 `do_main_phase` 内复核，失败就**不改变状态、继续下一轮循环**，并在 hint 给出理由：

- `play`：校验 `0<=hand<len(player.hand)`、`0<=pos<=4`、`card.is_character` 且 `game.play_character(...)` 返回真，才记 `_record` 并 `fire_cover_and_play`（覆盖退场 + 新卡登场同时触发，可自排顺序）（tkui.py:436-453）；失败**无提示**。
- `event`：`card.is_event` 且 `play_event_ability(...)` 成功；失败在 hint 写「无法使用 X：条件不满足，原因见日志」（tkui.py:455-472）。
- `act`：**重新取当前 act 列表**并按 `idx` 校验后 `use_act_ability(...)`；失败 hint「无法使用 X 的起能力：条件不满足或费用不足，原因见日志」（tkui.py:473-496）。
- `move`：校验 `from/to∈[0,4]` 且 `stage[from]` 非空；目标已占则**交换**，空位则移动（tkui.py:497-508）。
- `end`：`_record({"op":"end"})` 后 `return`（tkui.py:509-511）。

**取消 / 撤销**：
- 取消：再点一次手牌取消选牌（5724-5726）；再点本格取消移动（5569-5574）；「覆盖放置」确认里的「取消」与能力按钮区的「取消」都调用 `_render_pending(self._pending_data)` 重画回当前决策（5560-5561、5624）；攻击确认窗「取消」同样回退（4519-4528）；每个弹窗的 X / Esc 都有明确兜底值（再演=不演、反击=不使用、检视=结束、处理队列=全默认），保证**永不卡死**。
- **未找到撤销/悔棋**：没有任何"回退上一步"接口；`_record`（tkui.py:157-183）只是 AI 录制钩子。
- 提交时的竞态防护：`_deliver` 会检查返回值类型与当前 pending 是否匹配，不匹配打印 `[RACE]` 并附堆栈（tkui.py:5856-5864）；主阶段提交后立即复位 `_move_from`/`_main_sel_hand`，避免新的 main pending 被「玩家交互中」的保护逻辑丢弃（tkui.py:5861-5869、3266-3272）。

---

## 4. 单机 vs 联机 op 流的能力差异

**协议事实**：客户端→服务器只有一种操作消息 `msg_op`（`ws/wsproto.py:61`），服务器端 `ProxyController.do_main_phase` 只解析 5 种 op（`ws/proxy.py:335-397`）：

| op | 字段 | proxy 行 |
|---|---|---|
| `play` | `hand_idx`, `pos` | proxy.py:345-353 |
| `event` | `hand_idx` | proxy.py:354-359 |
| `act` | `pos`, `ab` | proxy.py:360-364 |
| `move` | `frm`, `to` | proxy.py:365-376 |
| `end` | — | proxy.py:343-344 |

**效果级决策不是 op**：服务器用 `req(kind,payload)` 反向下发，客户端用 `resp` 回答（`ws/proxy.py:60-68` 的 `_req`；`ws/wsproto.py:53-58`）。桌面联机客户端把每个 kind 翻译成与单机**完全相同**的 Tk pending（`ws_client.py:3353-3568`），所以界面一致；但**协议本身携带的信息有缺口**。

### 4.1 桌面单机能做、op 流做不到 / 做不到位

| # | 能力 | 单机实现 | op 流 / 联机现状 | 手机端影响 |
|---|---|---|---|---|
| 1 | **后列直接攻击**（后列站立且带 `_backrow_direct_ok` 的卡可作为攻击者、按直击结算） | `declare_attack` 扫描 `BACK_STAGE` 并把 `facing=None` 的攻击者加入候选（tkui.py:553-568） | `proxy.declare_attack` 只 `for pos in (0,1,2)`（proxy.py:400-412）；联机客户端构造 attack pending 同样只扫 0..2（ws_client.py:3496-3508） | **完全不可用**：服务器根本不下发后列候选人，客户端也无从选择 |
| 2 | **高潮阶段颜色条件置灰** | `disabled_ids = {颜色不满足的高潮}` 随 pending 下发，弹窗置灰 + 「·色不足」+ 点选响铃（tkui.py:515-518、4233-4272） | `proxy.do_climax_phase` 只发 `hand`（proxy.py:315-317）；`ws_client` 也不带 `disabled_ids`（ws_client.py:3487-3490） | 手机端要**本地**按等级区/时计区颜色自行计算 `can_play_card`，否则玩家能选到不可用的高潮 |
| 3 | **选卡时标注舞台位置**（同名卡区分） | `choose_cards` 给舞台上每张卡加 `pos_label`（「我方前排左」…）（tkui.py:196-206 + `_POS_NAMES` tkui.py:13） | `proxy.card_info` 不含 `pos_label`（proxy.py:39-54） | 手机端若只显示卡图/卡名，**两张同名卡无法区分**；需要自己从投影的 `stage` 格位生成标签 |
| 4 | **可覆盖的槽位选择**（standby/任意枠放置，可选已占格并覆盖） | `choose_standby_slot`(291-307)、`choose_any_slot`(309-325) | `proxy.py` **未找到**这两个方法（`choose_open_position` 只接收服务器给的**空位**候选 `cands`，proxy.py:112-118） | 这类效果在联机/手机上**不会弹窗**，由服务器端默认逻辑决定位置 |
| 5 | **升级弹窗的参考信息**（升级后仍留在时计区的卡） | `choose_level_up_card` 传 `remaining`（tkui.py:327-339、3350-3352） | 联机 `levelup` 固定 `"remaining": []`（ws_client.py:3416-3421） | 手机端升级选择时少一份决策信息（可用 snap 里的 clock 自补） |
| 6 | **助太刀可用性的前置裁定**（`CannotUseBackup` / 攻击方阻止标记 / `BlockOpponentBackup`） | `use_counter` 开头三条检查并写日志（tkui.py:610-621） | `proxy.use_counter` **未找到**这些检查（proxy.py:446-500） | 桌面单机与联机可能对同一局面给出不同可选项；手机端如需一致，应在客户端复刻这三条 |
| 7 | **使用助太刀后通知攻击方确认** | 使用成功后向对方 controller `ask_yes_no`（tkui.py:655-661） | proxy 只写日志（proxy.py:490-497） | 联机无此"对方确认"步骤 |
| 8 | **主阶段面板的快照兜底** | `_slot_clicked` 发现 pending 快照落后时用最近渲染的 `_last_me` 补 stage/act（tkui.py:5578-5599） | 联机用 `_net_main_pending` 从投影重建 hand/stage/acts（ws_client.py:3575-3592） | 手机端必须自己实现该重建，且 **`act` 的 `ab` = 该卡 act 类能力的序号**（不是 abilities 总下标），与 proxy.py:360-364 的语义对齐 |
| 9 | **查看区域 / 卡详情 / 指示物 / 日志着色 / 卡组顶** 等 | 全部是本地 UI（tkui.py:5336-5408、4533-5230 等） | 协议里**没有**"查看某区域"这类消息（wsproto 只有 hello/join/req/resp/op/snap/eq/log/over 等，wsproto.py:23-118）；联机端靠自己缓存的 snap 渲染 | 手机端需自建全部查看交互（这是工作量主体，不是协议缺失） |

### 4.2 联机端是怎么绕过/替代的

- 桌面联机客户端**直接复用 tkui 的棋盘与全部弹窗**，把网络消息翻译成同样的 `pending`（ws_client.py:3353-3568），因此第 4.1 表中 1/2/3/4/5 的差异在桌面联机上也照样存在——**不是"绕过"，而是同源缺口**。
- 唯一称得上"替代"的：`move` 走**乐观预演**——本地先按镜像换位并重建主阶段面板，等服务器 snap 回来再对齐（ws_client.py:3825-3845）；以及服务器每步操作后广播双份投影 `broadcast_snaps()` 保证对方实时看到力量/状态（proxy.py:386-395）。
- 触发/翻牌类展示用服务器主动广播 `eq`（`_net_show_event_queue`，ws_client.py:3609+）与 `show_flipped` 请求。

---

## 5. 一屏可见性、滚动条与缩放

- **默认即一屏**：`scale = compute_ui_scale(屏宽, 工作区高)` 取 `min((h-40)/(1394*DPI), (w-80)/(1922*DPI))` 并 clamp 到 `[0.33, 2.0]`（tkui.py:62-73、32-34）。也就是说内容总尺寸被主动缩到屏幕内，**双方舞台 + 双方资源 + 自己手牌 + 日志（宽 440 基准）默认同时可见**。例：1920×1080、DPI=1.0 → scale≈0.746 → 内容约 1434×1042。
- **能一屏看到的最小尺寸**由该公式决定：只要 `工作区高 ≥ 1394*0.33+40 ≈ 500` 且 `宽 ≥ 1922*0.33+80 ≈ 715`，就仍在一屏内，但此时 scale 触底 0.33，卡图会很小（基准 148×206 → 约 49×68）。低于该阈值才会被 `center_root` 的 clamp 裁到屏幕外（tkui.py:971-980）。
- **滚动条**：只有右侧**日志面板**有 `ttk.Scrollbar`（tkui.py:1454-1460）。棋盘、手牌列**没有滚动条**（内容不滚动，靠缩放适配）。
- **缩放设置**：只有**自动**档（屏幕自适应 + 窗口尺寸变化后的 250ms 防抖重算，tkui.py:1077-1100、1105-1230）。**未找到**手动卡图大小/倍率设置，也没有棋盘滚轮缩放。
- `_fit_window_height`（tkui.py:1698-1718）本意是 render 后把窗口高度收紧到 `my_panel` 底部 +12px，但**未找到调用点**（全仓库仅有定义；可能已废弃）。
- `<Configure>` 重建期间若有未决弹窗，会延后重试（`_retry_rebuild`，tkui.py:1099-1103），最多 8 次。

---

## 6. 明确「未找到」的清单

| 项 | 结论 |
|---|---|
| 棋盘拖拽出牌/拖拽换位 | **未找到**（`_drag_start/_drag_release` 属牌组编辑器 tkui.py:10536-10557；`choose_open_position` 注释里的 "dragged" 只是文案，tkui.py:280、4177） |
| 右键上下文菜单 | **未找到**（右键仅用于查看卡详情/放大） |
| 「结束回合」按钮 | **未找到**（只有「结束主阶段」「结束攻击」） |
| 撤销/悔棋 | **未找到** |
| 查看卡组顶（玩家主动） | **未找到**（仅效果驱动的 `reveal_up_to`/`reorder_cards`） |
| 查看库存（费用）内容 | **未找到** |
| 键盘快捷键（棋盘） | 只在弹窗内有 `<Return>`/`<Escape>`（如 tkui.py:3500-3501、4515）；棋盘无快捷键 |
| 舞台格 `face_down` 渲染 | **未找到**分支（`face_down` 只处理回忆区、指示物、区域弹窗，tkui.py:2982-2999、5148-5165、5354-5372）；舞台的"倒"是 `state=="reverse"` 的 180° 旋转 |
| 鼠标滚轮缩放卡图 | **未找到** |
| `proxy.py` 的 `choose_standby_slot` / `choose_any_slot` | **未找到**（联机这两个决策点不下发） |

---

## 7. 手机端对齐时最容易踩的 5 个点（基于以上证据）

1. **交互模型是"点选两步"，不是拖拽**：选牌 → 点目标格；再点一次 = 取消。且**类型确认（正面/侧击）是第二次点击后才弹**，无对位则**直接直击、不弹窗**（tkui.py:5634-5640）。Compose 若做拖拽，会与桌面语义（覆盖放置二次确认、再点取消）分叉。
2. **主阶段是"UI 不校验、引擎复核 + hint 提示"的循环**：客户端只需发出 `{action, ...}`，失败原因由引擎日志/提示兜底（tkui.py:433-496）。安卓端不要把合法性判断硬编码在前端，否则与桌面表现不一致；同时要实现「每次操作后 `refresh_continuous` + `_flush_event_queue` + 重发面板」的节奏（tkui.py:405-408、proxy.py:378-395）。
3. **`act` 的索引语义**：`idx`/`ab` 是**该卡 act 类能力中的序号**，不是 `card.abilities` 的总下标（tkui.py:415-431、473-496；proxy.py:360-364、ws_client.py:3822-3824）。用错索引会"看起来能点，点下去引擎拒绝"。
4. **弹窗可取消、永不卡死**：每个决策的 X/Esc 都必须映射到一个安全的默认值（再演=不演、反击=不使用、检视=结束、处理队列=全默认），桌面在每个弹窗都显式做了兜底（tkui.py:3395、4441、4515、3674、3952-3954 等）。
5. **桌面独有的信息增量要靠投影自补**：`pos_label`（tkui.py:196-206）、climax `disabled_ids`（tkui.py:515-518）、`openpos` 的占用卡名（tkui.py:291-325）都不在 req 载荷里，安卓端需从 snap 的 `stage`/`clock`/`level` 自行推导，否则同名卡不可区分、不可用高潮可选、覆盖放置无警告。
