# 网页客户端决策 UI 契约参考（M3 · Android Compose 对照稿）

## 0. 数据来源与效力声明

**这是参考，不是权威契约。** 本文所有结论均从下列文件的实际源码读出并标注行号；行号对应本次调研时的仓库状态，源码一旦改动行号会漂移，请以符号名（函数名 / kind 名）为准。

| 来源文件 | 读到的内容 | 关键行号 |
| --- | --- | --- |
| `static/index.html` | 网页前端全部渲染与弹窗逻辑（单文件，560 行） | 见各节 |
| `gui_server.py` | 网页端 HTTP 服务：`/api/state`、`/api/action`、`/img/<cid>`，以及网页端 pending 类型的**构造点** | 122-171、178-345、455-485、512-560 |
| `ws/proxy.py` | 服务器侧 `ProxyController`：联机时把引擎决策发成 `msg_req`，收集 `msg_resp` | 60-70、515-535、630-652、665-725 |
| `ws/wsproto.py` | 联机协议消息构造 + 棋盘投影 | 53-107、131-217 |
| `ws_client.py`（对照） | **联机客户端真正的 UI 实现**（Tk 桌面端），kind → 弹窗 → 响应 的完整映射 | 3353-3560、3677-3800、3806-3861 |
| `ws/tkui.py`（对照） | 各弹窗的实际中文按钮文案与控件形态 | 3366-4400、5409-5500 |

未修改任何被调研文件；本文档是本次唯一写入。

---

## 1. 必须先纠正的前提：网页端不是联机对端

任务描述里的「网页端渲染弹窗后回 `msg_resp(seq, payload)`」**在源码中不成立**。实际情况是三套并存的通道：

1. **网页端 = 单机（人 vs AI / AI vs AI）**
   `static/index.html` 用 HTTP 轮询 `GET /api/state`（`gui_server.py:512`）拿整盘 JSON，用 `POST /api/action`（`gui_server.py:555`）提交决策。全文没有任何 WebSocket、没有 `msg_req` / `msg_resp` 字样（grep `msg_req|msg_resp|kind` 在 `static/index.html` 无命中）。它的弹窗类型是 `state.pending.type`（`static/index.html:294`），共 **11 种**：`mulligan` / `clock` / `main` / `climax` / `attack` / `counter` / `encore` / `yesno` / `choose` / `option` / `levelup`。
   这 11 种的名字由服务端 `WebHumanController` 决定（`gui_server.py:188-207`、`220`、`240`、`287`、`308`、`330`）。

2. **联机（玩家 vs 玩家）= `ws_server.py` + `ws/proxy.py` + `ws_client.py`**
   `ProxyController._req(kind, payload)`（`ws/proxy.py:60`）→ `PvpRoom.request`（`ws/proxy.py:630`）→ `msg_req(seq, kind, payload)`（`ws/wsproto.py:53`）。**响应方是 `ws_client.py`**（Tk 桌面端）：它把 kind 映射成本地弹窗（`ws_client.py:3353-3560`），用户点完由 `_net_consume_result` 转成 `msg_resp`（`ws_client.py:3677-3800`、`3857-3859`），主阶段则走 op 流（`ws_client.py:3806-3856`）。
   `static/index.html` 对这条通道**没有任何实现**。

3. **桌面单机 = `ws/tkui.py`**
   `TkHumanController._wait(pending)`（`ws/tkui.py:123`）走进程内 `pending_q`/`result_q`。它的 pending 类型集比网页端大得多（`ws/tkui.py:3318-3350` 起的分发链），包含 `confirm_flipped`/`reveal`/`reorder`/`choose_number`/`seqorder`/`encore_order`/`damage`/`exchange`/`openpos` 等网页端没有的类型。

### 1.1 对 M3 的直接影响

写 Android Compose 版**联机**对战界面时：

- **不要**照抄 `static/index.html` 的弹窗类型名与 `{cards:[...]}` 形式——那是 HTTP 单机契约，服务端换成了 `WebHumanController`，与 `ProxyController` 的 kind 名、字段名、响应键名**三处都不同**。
- 应当照抄的是 **`ws/proxy.py` 的 kind + payload/响应键**（第 3 节），UI 形态参考 **`ws_client.py` 的 kind → 弹窗映射**（第 3 节每条的「联机 Tk 映射」），按钮文案参考 **`ws/tkui.py`**。
- 网页端唯一值得直接照抄的是「主阶段操作面板」的交互手势与若干中文提示（第 4 节）。

### 1.2 名称对照速查

| 语义 | 网页端 pending.type（单机） | 联机 kind（`ws/proxy.py`） | 桌面 pending.type |
| --- | --- | --- | --- |
| 是/否 | `yesno` | `ask_yes_no` | `yesno` |
| 多选卡 | `choose` | `choose_cards` | `choose` |
| 选项 | `option` | `choose_option` | `option` |
| 特征 | — | `choose_trait` | `option`（复用） |
| 数字 | — | `choose_number` / `ask_number` | `choose_number` |
| 重排 | — | `reorder_cards` | `reorder` |
| 空位 | — | `choose_open_position` | `openpos` |
| 顺序 | — | `choose_order` | `seqorder` |
| 队列顺序 | — | `choose_encore_event` | `encore_order` |
| 逐张翻开 | — | `reveal_up_to` | `reveal` |
| 交换 | — | `exchange` | `exchange` |
| 翻牌展示 | — | `show_flipped` | （`show_flipped` 直调） |
| 翻牌确认 | — | `confirm_flipped` | `confirm_flipped` |
| 伤害确认 | — | `damage` | `damage` |
| 弃牌 | — | `discard` | `choose`（复用） |

---

## 2. 网页端实际实现的 11 种 pending 契约

分发总入口：`renderActions()`（`static/index.html:290`），从 `state.pending` 取当前决策（`:294`）。提交入口：`submit(decision)` → `POST /api/action`（`:474-478`）。轮询间隔 600ms（`:553`），每次轮询顺序为 `renderActions(); renderStage(); renderHand(); renderLog();`（`:547-551`）——**先建 UI 钩子再渲染棋盘**，这一点在 Compose 里对应「先写 pending 状态，再渲染棋盘」的顺序。

`state` 顶层结构见 `gui_server.py:455-483`：`mode` / `turn` / `turn_player` / `phase` / `done` / `winner` / `players{name→player_state}` / `stages{name→[5]}` / `hand[]` / `logs[]` / `pending` / `is_human_turn`。

### 2.1 `mulligan` — 调度重抽

- **触发**：开局手牌置换（`gui_server.py:204-208`）。
- **payload**：`cards: [card_info]`（手牌全量）。
- **文案（原文）**：提示 `置换：选择要换掉的手牌（可多选）`（`static/index.html:310`）；按钮 `确认置换（换掉选中）`、`不置换`（`:315-316`）。
- **交互**：点手牌切换选中（`.selected`），**多选、无上限**；提交 `{cards:[…]}`，`不置换` 提交 `{cards:[]}`。
- **响应（单机通道）**：`{"cards":[int]}`，整数是**手牌索引**。
- **联机对应**：kind `mulligan`，payload `{"hand":[card_info]}`，响应 `{"swap":[int]}`（`ws/proxy.py:196-199`）；Tk 端 `ws_client.py:3420-3423` / `3717-3721`。

### 2.2 `clock` — 时钟阶段

- **触发**：抽牌阶段后选择是否放时钟（`gui_server.py:209-213`）。
- **payload**：`cards: [card_info]`、`clock_count: int`（`gui_server.py:212`）。
- **文案（原文）**：提示 `时钟阶段：选择 1 张手牌放入时钟并抽 2 张`（`:320`）；按钮 `放入时钟`、`跳过`（`:323`）。
- **交互**：**单选**手牌；`放入时钟` 需先选，`跳过` 直接提交 `null`。
- **响应（单机通道）**：选中卡对象 / `null`。服务端 `decide_clock` 返回 `r is not None`（`gui_server.py:213`）。
- **联机对应**：kind `clock`，payload `{"hand":[card_info]}`，响应 `{"yes":bool,"idx":int}`（`ws/proxy.py:205-207`）；Tk 端 `ws_client.py:3482-3486` / `3756-3763`。
- **注意**：联机响应**必须同时给 `yes` 和 `idx`**；`yes=false` 时 `idx` 回 0。

### 2.3 `main` — 主阶段

见第 4 节（单独展开）。

### 2.4 `climax` — 高潮阶段

- **触发**：高潮阶段开潮（`gui_server.py:287`）。
- **payload**：`cards: [card_info]`，**只含手牌中的高潮卡**（`gui_server.py:286`）。
- **文案（原文）**：提示 `高潮阶段：选择手牌中的高潮放入高潮区`（`:372`）；按钮 `放入高潮区`、`跳过`（`:377`）。
- **交互**：单选；非高潮卡被置灰（`d.classList.add("disabled")`，`:373`）。
- **响应（单机通道）**：选中卡对象 / `null`。
- **联机对应**：kind `climax`，payload `{"hand":[card_info]}`，响应 `{"idx":int}`，**`idx < 0` 或越界表示不开潮**（`ws/proxy.py:310-312`）；Tk 端 `ws_client.py:3487-3490` / `3764-3768`。

### 2.5 `attack` — 攻击宣言

- **触发**：攻击阶段选择攻击者（`gui_server.py:308`）。
- **payload**：`attackers: [card_info + {pos, facing: card_info|null}]`（`gui_server.py:298-307`）。**注意联机 payload 的 `facing` 是卡名字符串而不是对象**（`ws/proxy.py:411`），且额外给 `types: ["frontal","side"] | ["direct"]`（`ws/proxy.py:415`）。
- **文案（原文）**：提示 `攻击阶段：选择攻击者（最多 3 次）`（`:382`）；选中有对位的角色后，输入行 `${atk.name}（攻${atk.power} 魂${atk.soul}） 攻击 ${atk.facing.name}（攻${atk.facing.power}）`（`:392`），按钮 `正面攻击`、`侧击（魂-" + atk.facing.level + "）`、`取消`（`:394-396`）；无对位时直接提交 `{pos, type:"direct"}`（`:388`）；`结束攻击` 提交 `null`（`:400`）。
- **交互**：两段式——点自己舞台上的攻击者 → 若有对位再选攻击类型 → `取消` 回到攻击者列表（重新 `renderActions()`）。最多 3 次由服务端逐次请求（每次一个 pending）。
- **响应（单机通道）**：`null`（结束攻击）或 `{pos:int, type:"direct"|"frontal"|"side"}`。
- **联机对应**：kind `attack`，payload `{"attackers":[{"pos","name","pw","sl","facing":str|null,"types":[…]}]}`，响应 `{"pos":int,"type":str}`；`pos` 不在 0..2 或该位无角色 → 服务端 `return None`（本次不攻击）（`ws/proxy.py:419-428`）。结束攻击由客户端回 `{"pos":-1,"type":"direct"}`（`ws_client.py:3773-3775`）。
- **坑**：网页端侧击按钮用 `atk.facing.level` 计算「魂-N」，而联机 payload 里没有 `facing.level`——Compose 版必须改从 `types` 判断可选项，魂减数值需自行从对位投影取（投影 `stage` 项有 `lv`，`ws/wsproto.py:154-183`）。

### 2.6 `counter` — 反击（助太刀）

- **触发**：被攻击方的反击步骤（`gui_server.py:330`）。
- **payload**：`attacker: card_info`、`defender: card_info`、`backups: [{hand:int, card:card_info, power:int}]`（`gui_server.py:322-329`）。联机多给 `level` / `cost`（`ws/proxy.py:455-457`），且 `attacker`/`defender` 是精简对象 `{name,pw,sl,cid}`（`ws/proxy.py:452-458`）。
- **文案（原文）**：提示 `反击步骤：可用 1 张助太刀`（`:405`）；信息行 `${p.attacker.name}(${p.attacker.power}) 攻击 ${p.defender.name}(${p.defender.power})`（`:411`）；按钮 `使用助太刀`、`不使用`（`:413`）。
- **交互**：**只有 `backups` 里的手牌可点**，其余置灰（`:408-409`）；单选。
- **响应（单机通道）**：`{hand 索引}` 或 `null`。
- **联机对应**：kind `counter`，响应 `{"yes":bool, "hand":int(可选)}`（`ws/proxy.py:459-480`）。
- **坑（重要）**：`ws_client.py:3779-3781` 只回 `{"yes": r is not None}`，**从不回 `hand`**；`ws/proxy.py:472-479` 在缺 `hand` 时回退为「自动选加成最大的一张」。Compose 版应当回 `{"yes":true,"hand":i}` 才能让玩家真正选到想要的那张。

### 2.7 `encore` — 再演

- **触发**：角色退场时的再演宣言（`gui_server.py:219-221`）。
- **payload**：`card: card_info`、`stock: int`。
- **文案（原文）**：正文 `再演 ${p.card.name}？（费用 ${p.stock}）`（`:418`）；按钮 `再演（3费）`、`不演`（`:419`）。
- **交互**：二选一，无取消。
- **响应（单机通道）**：`true` / `false`。
- **联机对应**：kind `encore`，payload `{"name","cid","pw","pos","stock"}`（`ws/proxy.py:432-435`），响应 `{"yes":bool}`；Tk 端 `ws_client.py:3509-3514` / `3776-3778`。

### 2.8 `yesno` — 是/否确认

- **触发**：引擎效果回调 `ask_yes_no`（`gui_server.py:193-194`）。
- **payload**：`prompt: str`（**只有 prompt，没有任何卡图**）。
- **文案（原文）**：正文 = `prompt` 原文后接两个空格（`:423`）；按钮 `是`、`否`（`:424`）。
- **交互**：二选一，无取消。
- **响应（单机通道）**：`true` / `false`。
- **联机对应**：kind `ask_yes_no`，payload `{"prompt":str}`，响应 `{"yes":bool}`（`ws/proxy.py:71-73`）。
- **联机 Tk 增强（建议 Compose 照抄）**：弹窗除 prompt 外还展示卡图，并把以 `【` 开头的首行拆成金色强调行（来源·触发词），正文置灰；标题取 `src_title`，默认 `确认`；**关窗 = 答「否」**，避免死锁（`ws/tkui.py:3424-3497`；映射见 `ws_client.py:3389-3392`）。

### 2.9 `choose` — 多选卡

- **触发**：引擎效果回调 `choose_cards(cards, nmin, nmax, prompt)`（`gui_server.py:189-191`）。
- **payload**：`prompt: str`、`cards: [card_info]`、`min: int`、`max: int`。
- **文案（原文）**：提示 = `prompt` 原文（`:428`）；按钮 `确认（选 ${p.min}-${p.max} 张）`（`:436`）；**仅当 `min === 0`** 才出现 `不选`（`:437`）。
- **交互**：点手牌切换选中，**达到 `max` 后无法再选**（`:433`）；无取消（`min > 0` 时必须选）。
- **响应（单机通道）**：`[int]`（手牌索引数组）。
- **联机对应**：kind `choose_cards`，payload `{"nmin","nmax","prompt","cards":[card_info]}`，响应 `{"nids":[int]}`（`ws/proxy.py:76-88`）。
  **关键差异**：联机响应是 **`nid`（服务端为每个 CardInstance 分配的序号，`ws/proxy.py:36-45`）而不是数组下标**；服务端在少选时按 `nmin` 自动补齐、超出时截到 `nmax`（`ws/proxy.py:80-88`）。
  Tk 端做法：本地用下标操作，回传时映射回 `mapping[i]["nid"]`（`ws_client.py:3685-3690`）。
- **`card_info` 字段表**（联机版，`ws/proxy.py:47-60`，Compose 端要按这个解析）：
  `nid:int`（响应标识）、`cid:str`（卡号）、`zone:str`、`state:str`、`lv:int`、`pw:int`、`cost:int`、`sl:int`（魂）、`color:str`、`ctype:"ch"|"ev"|"cx"`、`traits:[str]`、`name:str`。

### 2.10 `option` — 选项列表

- **触发**：引擎效果回调 `choose_option(prompt, options)`（`gui_server.py:196-197`）。
- **payload**：`prompt: str`、`options: [str]`。
- **文案（原文）**：正文 = `prompt` 原文 + 两空格（`:441`）；每个选项直接做成按钮，**第一个选项用主色（primary），其余次色**（`:442`）。
- **交互**：点按钮即提交（无二次确认、无取消）。
- **响应（单机通道）**：`int`（选项下标）。
- **联机对应**：kind `choose_option`，payload `{"text":str,"options":[str]}`，响应 `{"idx":int}`（`ws/proxy.py:91-95`）。
- **坑**：引擎侧 `choose_option(..., allow_cancel=True)` 的 `allow_cancel` **在联机 payload 里被丢弃**（`ws/proxy.py:92` 只发 text/options），服务端越界回退 `idx=0`。所以「取消」语义在联机通道不存在——Compose 版不要自作主张加取消按钮。
  Tk 端是「先高亮、再确认」的两段式（`ws/tkui.py:3504-3523`），与网页端「点即提交」不同，二选一即可。

### 2.11 `levelup` — 升级选卡

- **触发**：升级时从时计区底部 7 张选 1 张进等级区（`gui_server.py:199-201`）。
- **payload**：`cards: [card_info]`。
- **文案（原文）**：提示 `升级！从时钟底部 7 张选 1 张进等级区（决定颜色）`（`:446`）；正文 `选择：${c.name}（${c.color}色）`（`:451`）；按钮 `上一个`、`下一个`、`确认`（`:452-454`）。
- **交互**：**轮播式单选**（不是网格选择）：上一个/下一个循环（`(sel + len - 1) % len`、`(sel + 1) % len`），`确认` 提交当前卡对象。
- **响应（单机通道）**：卡对象。
- **联机对应**：kind `levelup`，payload `{"cards":[card_info],"n":int}`，响应 `{"idx":int}`（`ws/proxy.py:213-227`）；越界回退 0。Tk 端 `ws_client.py:3424-3429` / `3722-3726`。

---

## 3. 联机 `ProxyController` 的 24 种 kind 全表

来源：`ws/proxy.py` 中所有 `_req(...)` 调用点 + `msg_req` 直发点。响应方为 `ws_client.py`。

**总览**：24 种 kind 中，网页端 **0 种**真正实现（网页端根本不接 `msg_req` 通道）；其中 11 种在网页端有**语义等价的单机 UI**（见第 2 节），**13 种在网页端与单机通道中都没有对应 UI**：`choose_trait`、`reorder_cards`、`choose_open_position`、`choose_number`、`show_flipped`、`confirm_flipped`、`damage`、`discard`、`ask_number`、`choose_encore_event`、`exchange`、`choose_order`、`reveal_up_to`。

> 另有 `_WAIT_LABELS` 中的 `"reorder"` 键（`ws/proxy.py:524`）在 `proxy.py` 内没有对应 `_req("reorder")` 调用点，属历史遗留，不要实现。

### 3.1 `ask_yes_no`
- **触发**：效果询问是/否（`ws/proxy.py:70-73`）。
- **payload**：`{"prompt": str}`。
- **网页端**：未实现。
- **联机 Tk 映射**：`{"type":"yesno","prompt":…,"src_title":"确认"}`（`ws_client.py:3389-3392`）→ 响应 `{"yes": bool}`（`:3691-3693`）。
- **交互**：二选一；关窗视为「否」。

### 3.2 `choose_cards`
- **触发**：效果选卡（`ws/proxy.py:75-88`）。
- **payload**：`{"nmin": int, "nmax": int, "prompt": str, "cards": [card_info]}`。
- **响应**：`{"nids": [int]}`。
- **网页端**：未实现（单机等价 `choose`，第 2.9 节）。
- **联机 Tk 映射**：`{"type":"choose", …, "min":nmin, "max":nmax}`（`ws_client.py:3383-3388`）→ `{"nids":[…]}`（`:3685-3690`）。
- **交互**：卡图网格多选，选满 `max` 后点击只响铃（`ws/tkui.py:5472`）。

### 3.3 `choose_option`
- **触发**：效果选项（`ws/proxy.py:90-95`）。
- **payload**：`{"text": str, "options": [str]}`；**`allow_cancel` 被丢弃**。
- **响应**：`{"idx": int}`。
- **网页端**：未实现（单机等价 `option`，第 2.10 节）。
- **联机 Tk 映射**：`{"type":"option","prompt":text,"options":[…],"src_title":"选择"}`（`ws_client.py:3393-3396`）→ `{"idx":int}`（`:3694-3696`）。

### 3.4 `choose_trait`
- **触发**：选择特征（`ws/proxy.py:96-99`）。
- **payload**：`{"traits": [str]}`。
- **响应**：`{"trait": str}`；服务端校验 `trait in traits`，否则回退 `traits[0]`。
- **网页端**：未实现（无任何对应 UI）。
- **联机 Tk 映射**：复用选项弹窗，`{"type":"option","prompt":"选择特征","options":traits,"src_title":"选择特征"}`（`ws_client.py:3397-3400`）→ `{"trait": traits[idx]}`（`:3697-3701`）。

### 3.5 `reorder_cards`
- **触发**：卡组顶/卡列表重排（`ws/proxy.py:101-110`）。
- **payload**：`{"cards": [card_info]}`。
- **响应**：`{"nids": [int]}`，**必须给出全部卡的有序 nid**；服务端要求 `len(out) == len(cards)` 否则判失败返回 `None`（`ws/proxy.py:110`）。
- **网页端**：未实现。
- **联机 Tk 映射**：`{"type":"reorder","src_title":"重排卡组顶","cards":…}`（`ws_client.py:3401-3404`）→ 客户端把未选中的 nid **按原序追加到末尾**再回传（`:3702-3710`）。

### 3.6 `choose_open_position`
- **触发**：选择放置空位（`ws/proxy.py:112-118`）。
- **payload**：`{"cands": [int], "cid": str}`（`cands` 是**可选位置编号**，如 `[0,2,4]`）。
- **响应**：`{"pos": int}`；不在 `cands` 内则回退 `cands[0]`。
- **网页端**：未实现。
- **联机 Tk 映射**：`{"type":"openpos","prompt":"选择空位","src_title":"选择位置","positions":[{"pos":i,"label":f"位置{i}"}],"card":…}`（`ws_client.py:3405-3413`）→ `{"pos":int}`（`:3711-3713`）。
- **Compose 建议**：直接在 5 格舞台上高亮 `cands` 可点，不必弹窗。

### 3.7 `choose_number`
- **触发**：选择数量（`ws/proxy.py:119-122`）。
- **payload**：`{"max": int}` —— **注意没有 `min`**，服务端约定范围是 `0..max`。
- **响应**：`{"n": int}`；越界回退 `max`。
- **网页端**：未实现。
- **联机 Tk 映射**：`{"type":"choose_number","min":p.get("min",0),"max":p.get("max",0),"src_title":"选择数字"}`（`ws_client.py:3414-3419`）→ `{"n":int}`（`:3714-3716`）。
- **坑**：`proxy.choose_number` 从不发 `min`，客户端读到的 `min` 恒为 0；而 `max` 若为 0 会得到一个只能选 0 的弹窗（引擎侧 `choose_number(0)` 的边界情况）。

### 3.8 `show_flipped`
- **触发**：展示翻开的卡（非阻塞）（`ws/proxy.py:124-133`）。
- **payload**：`{"title": str, "cards": [card_info]}`。
- **响应**：**无**。服务端用 `msg_req(-1, "show_flipped", …)` 直发（`ws/proxy.py:127`），`seq = -1`，没有 `RequestSlot`；**客户端不应回 `resp`**。
- **网页端**：未实现。
- **Compose 建议**：作为「阅后即焚」的浮层/横幅，**不得进入决策队列**，否则会与真正的 pending 抢焦点。

### 3.9 `confirm_flipped`
- **触发**：触发检查翻出的卡无触发图标时，攻击方确认翻牌再进入反击步骤（`ws/proxy.py:135-141`）。
- **payload**：`{"title": str, "cards": [{"cid": str, "name": str}]}` —— **这里不是完整 `card_info`**，只有 cid/name。
- **响应**：服务端忽略返回值，只等一个响应；Tk 端回 `{"ok": true}`（`ws_client.py:3782-3785`）。
- **网页端**：未实现。
- **Compose 建议**：单个「确认」按钮；卡片信息需自行用 cid 去本地卡池补全（Tk 端就是这么做的，`ws_client.py:3536-3543`）。

### 3.10 `damage`
- **触发**：伤害序列确认，双方都要各自确认（`ws/proxy.py:143-164`）。
- **payload**：`{"n": int, "source_name": str, "source_kind": str, "canceled": bool, "level_up": bool, "victim_name": str, "seq": int, "cards": [{"cid","name","lv","pw","color"}]}`。
  `source_kind` 默认 `"攻击"`（`ws/proxy.py:150`），`source_name` 默认 `"？"`。
- **响应**：`{"ok": true}`（`ws_client.py:3786-3789`），服务端不校验内容。
- **网页端**：未实现。
- **Compose 建议**：翻牌动画 + 显示 `victim_name` 受伤害者、`canceled` 时显示「取消」样式、`level_up` 时追加升级提示。

### 3.11 `mulligan`
- 见第 2.1 节；联机 payload 为 `{"hand":[card_info]}`（`ws/proxy.py:196-198`）。

### 3.12 `clock`
- 见第 2.2 节（`ws/proxy.py:200-207`）。

### 3.13 `levelup`
- 见第 2.11 节；联机 payload 额外带 `"n"`（`ws/proxy.py:220-221`）。

### 3.14 `discard`
- **触发**：结束阶段手牌超限弃牌（`ws/proxy.py:229-238`）。
- **payload**：`{"cards": [card_info], "n": int}`（`n` 为需弃张数）。
- **响应**：`{"idxs": [int]}`（**手牌索引**，`ws/proxy.py:235`）。
- **网页端**：未实现。
- **联机 Tk 映射**：复用 `choose` 弹窗，固定 `min = max = need`，提示 `手牌超出上限，请选择要弃掉的 {need} 张`，标题 `结束阶段`（`ws_client.py:3430-3437`）；响应 `{"idxs": idxs}`（`:3727-3731`）。
- **Compose 建议**：与 `choose_cards` 共用同一组件，只是 `min == max` 且响应键换成 `idxs`。

### 3.15 `ask_number`
- **触发**：宣言数字（如「好きな数を宣言し相手にＸダメージ」）（`ws/proxy.py:240-246`）。
- **payload**：`{"prompt": str, "min": int, "max": int}`（默认 `1..99`）。
- **响应**：`{"n": int}`。
- **网页端**：未实现。
- **联机 Tk 映射**：`{"type":"choose_number","prompt":…,"min":…,"max":…,"src_title":"宣言数字"}`，prompt 缺省时用 `宣言一个数字`（`ws_client.py:3438-3446`）→ `{"n":int}`（`:3732-3734`）。
- **坑**：与 `choose_number` 是**两个不同 kind、两个不同响应路径但同名弹窗**；Compose 侧建议内部统一成一个 `NumberDialog(min,max,title)`，仅响应键相同（都是 `{"n":int}`）所以可以完全合并。

### 3.16 `choose_encore_event`
- **触发**：同时触发的自效果/再演需要玩家自选处理顺序（`ws/proxy.py:248-264`）。
- **payload**：`{"cards": [card_info 或占位], "labels": [str], "slots": [str]}`。
  当事件没有卡实例时，占位为 `{"nid": -1, "cid": "", "name": label[:40]}`（`ws/proxy.py:259-260`）。
- **响应**：`{"idx": int}`；服务端接受 `0 <= idx <= len(events)`，**`idx == len(events)` 表示「都不处理/跳过」**（`ws/proxy.py:262-264`）。
- **网页端**：未实现。
- **联机 Tk 映射**：`{"type":"encore_order","events":[{"id","name","label","slot"}],"src_title":"处理队列：选择处理顺序"}`（`ws_client.py:3447-3460`）→ `{"idx":int}`（`:3735-3737`）。
- **Compose 建议**：单列可点列表，每项显示卡名 + `label`（如 `再演（3费）`）；末项追加「跳过」。

### 3.17 `exchange`
- **触发**：风潮交换（如维克托），卡组侧/手牌侧各至多 1 张互换（`ws/proxy.py:266-278`）。
- **payload**：`{"deck": [card_info], "hand": [card_info]}`。
- **响应**：`{"deck": [int], "hand": [int]}`（**各自列表内的索引**，各至多 1 张）；两侧都空则服务端返回 `None`（`ws/proxy.py:276-278`）。
- **网页端**：未实现。
- **联机 Tk 映射**：`{"type":"exchange","src_title":"风潮交换","deck":…,"hand":…}`（`ws_client.py:3461-3466`）→ `{"deck":[…],"hand":[…]}`（`:3738-3746`）。

### 3.18 `choose_order`
- **触发**：『次のNつの効果を好きな順番で1回ずつ行う』自选执行顺序（`ws/proxy.py:280-291`）。
- **payload**：`{"titles": [str], "n": int}`。
- **响应**：`{"order": [int]}`，**必须是 `0..n-1` 的一个排列**，否则服务端判失败返回 `None`（`ws/proxy.py:286-288`）。
- **网页端**：未实现。
- **联机 Tk 映射**：`{"type":"seqorder","titles":…,"n":…,"src_title":"选择执行顺序"}`（`ws_client.py:3467-3473`）→ `{"order":[…]}`（`:3747-3752`）。

### 3.19 `reveal_up_to`
- **触发**：交互式逐张翻开，玩家决定实际翻几张（`ws/proxy.py:293-300`）。
- **payload**：`{"cards": [card_info], "n": int, "prompt": str}`。
- **响应**：`{"k": int}`，服务端 clamp 到 `0..n`（`ws/proxy.py:298`）。
- **网页端**：未实现。
- **联机 Tk 映射**：`{"type":"reveal","cards":…,"max":n,"prompt":…（缺省"检视牌库顶"）,"src_title":"检视卡组"}`（`ws_client.py:3474-3481`）→ `{"k":int}`（`:3753-3755`）。

### 3.20 `climax`
- 见第 2.4 节（`ws/proxy.py:305-312`）。

### 3.21 `main`
- **触发**：进入主阶段（`ws/proxy.py:339-343`）。
- **payload**：`{}`（空；棋盘信息全部走投影与 op 流）。
- **响应**：**无**。服务端只发一次 `msg_req(seq,"main",{})` 然后 `begin_main(seat)` + `wait_op(seat)`（`ws/proxy.py:342-347`）。主阶段的所有操作走 **op 流**（第 4 节）。
- **网页端**：有单机等价实现（`static/index.html:326-369`），但不是 `msg_req` 通道。

### 3.22 `attack`
- 见第 2.5 节（`ws/proxy.py:412-428`）。

### 3.23 `encore`
- 见第 2.7 节（`ws/proxy.py:424-434`）。

### 3.24 `counter`
- 见第 2.6 节（`ws/proxy.py:436-480`）。

---

## 4. 主阶段操作面板

### 4.1 联机通道结构（Compose 版必须按这个来）

1. 服务端进入主阶段：广播双方投影（`ws/proxy.py:341`）→ 给当前玩家发 `msg_req(seq,"main",{})`（`:342`）→ 通知对方「等待中」（`:343`，标签 `主阶段操作`，`ws/proxy.py:531`）→ `begin_main(seat)`（`:344`、`ws/proxy.py:665-666`）。
2. 客户端**不回 `resp`**，改为反复发 `msg_op(room, action)`（`ws/wsproto.py:61-63`）。
3. 服务端 `wait_op(seat)` 逐条取 op（`ws/proxy.py:345`、`668-690`），**每 60 秒**给超时方发一次 `msg_timeout_notice("main_op")` 但**继续等待**（`ws/proxy.py:676-690`）——即「玩家走开不会被自动跳过」。
4. 退出：op 为 `{"kind":"end"}` 或客户端断开 → `end_main(seat, seq)`（`ws/proxy.py:346-347`、`718-725`）。

**op 字段（`ws/proxy.py:348-390` 的实际读取）**：

| op | 字段 | 含义 |
| --- | --- | --- |
| `{"kind":"play"}` | `hand_idx:int`、`pos:int` | 从手牌 i 出角色到位置 p；要求 `card.is_character` 且 `play_character` 成功 |
| `{"kind":"event"}` | `hand_idx:int` | 使用手牌中的事件卡；要求 `card.is_event` |
| `{"kind":"act"}` | `pos:int`、`ab:int` | 使用位置 p 上的**起动能力**，`ab` 是**该卡 `abilities` 中 `kind=="act"` 的第几个**（枚举序号，从 0 开始），`-1` 表示交给引擎默认 |
| `{"kind":"move"}` | `frm:int`、`to:int` | 位置互换：目标为空则搬过去，目标有卡则交换 |
| `{"kind":"end"}` | — | 结束主阶段 |

参考发送端：`ws_client.py:3812-3830`（`end`→`{"kind":"end"}`、`play`→`{"kind":"play","hand_idx":…,"pos":…}`、`act`→`{"kind":"act","pos":…,"ab":idx}`、`move`→`{"kind":"move","frm":…,"to":…}`）。

**每一步之后**服务端都会：刷新常驻效果（双方）、冲刷事件队列、广播双方投影（`ws/proxy.py:376-390`）。所以 Compose 端**不需要乐观更新也够用**（Tk 端为降延迟做了本地预演，见 `ws_client.py:3829-3845`，可选）。

### 4.2 网页端的交互手势（可直接照抄的部分）

- **提示语**：`主要阶段：点击手牌出牌，点击场上角色使用能力`（`static/index.html:327`）。
- **出牌流程**：点手牌（角色）→ 高亮选中 → 提示变为 `已选 ${c.name}，点击前排/后排空位或角色处放置（可覆盖）`（`:361`）→ 点自己舞台任意位置提交 `{action:"play", hand, pos}`（`:335`）。
- **事件卡**：点手牌即提交 `{action:"event", hand}`，不需要选位置（`:358`）。
- **非角色非事件**：卡片被置灰 `disabled`（`:356`）。
- **能力/移动切换**：单个按钮 `使用能力/移动` 在两种模式间切换（`:362-368`）；进入移动模式后提示 `选择要移动的角色（再点目标位置）`（`:364`），点自己角色 → 点目标位置 → `{action:"move", from, to}`（`:339`）。
- **结束**：按钮 `结束主阶段`（`:367`），提交 `{action:"end"}`。
- **联机版提示语（Tk）**：`【主阶段】点击手牌出牌；或使用场卡能力/移动；完成后点「结束主阶段」`（`ws_client.py:3343`）；等待对手时 `⏳ 等待对手操作…（可查看双方卡牌）`（`ws_client.py:3351`）。

### 4.3 网页端在「起动能力」上的实现缺陷（不要照抄）

网页端把手牌/舞台点击绑在一个 `ui.actsByPos` 表上（`:350`），点角色时**永远只取第一条**：`const ab = acts[0]; submit({action:"act", pos, idx: ab.idx})`（`:355-358`）。

- 数据侧其实**已经提供了索引**：`gui_server.py:236-239` 生成 `acts: [{"pos","idx","name","text"}]`，`idx` 是该卡 `kind=="act"` 能力的枚举序号。
- 但网页端没有「选择第几个能力」的 UI，**一张卡有 2 个以上起动能力时，玩家在网页端无法使用第 2 个**。
- Compose 版应补上：点角色后若该位有多个 act，弹出能力选择列表（显示 `text` 前 120 字），再把选中的 `idx` 作为 `ab` 发出去。

### 4.4 棋盘 / 手牌 / 资源 / 日志的展示口径

**网页端（单机 HTTP，字段来自 `gui_server.py`）**：

- 舞台：自己「前排」3 格 + 「后排」2 格，对手同样（`static/index.html:160-176` 的 DOM）；`renderStage()` 按 `stages[name][0..4]` 渲染（`:214-244`），空位显示文字 `空`（`:203`）。
- 卡片：`L{level} 攻{power}` 角标 + 名字浮层；`state === "rest"` 时 CSS 旋转 90°（`.rest img { transform: rotate(90deg) }`，`:20`）并显示 `↺ 名字`；`state === "reverse"` 旋转 180° 并显示 `↻ 名字`（`:189`、`22-23`）。
- 手牌：横向滚动条，每张显示 `L{level}费{cost}` 角标，`title` 提示 `名字 L… 费… 攻… 魂… 特征/特征`（`:261-275`）。
- 资源条：`statHtml` 输出 `等级 / 时钟 x/7 / 费用 / 手牌 / 牌库 / 等待室`（`:246-253`，对应 `gui_server.py:159-171` 的 `level/clock/stock/hand/deck/waiting`）。
- 高潮区：只显示第一张（`climaxHtml`，`:255-259`）。
- 日志：`renderLog()` 渲染 `state.logs` 并自动滚到底（`:277-281`）；服务端只给最近 60 条（`gui_server.py:478`）。

**联机（投影，字段来自 `ws/wsproto.py`）**：

- 顶层：`turn`（回合数）、`turn_player`（0/1）、`phase`、`players[0..1]`（`wsproto.py:202-217`）。
- 单玩家：`name`、`hand[]`（**只有自己的是全量，对手是空数组**）、`hand_count`、`deck`（数量）、`stock`（数量）、`stage[]`、`level[]`、`clock[]`、`wr[]`（等待室）、`memory[]`、`cx[]`（高潮区）（`wsproto.py:185-200`）。
- 舞台项：`pos`、`cid`、`name`、`state`(`stand`/`rest`/`reverse`)、`lv`、`pw`（**已含 power_bonus 与 cont_power**）、`sl`（已含 soul 加成）、`ctype`、`atk`(0/1)、`attacked`(0/1)、`facedown`(0/1)、`markers[{cid,name}]`、`extras[]`（被赋予效果，见 `:154-183`）。
- 日志：走 `msg_log`（`wsproto.py:82-84`）逐条推送，不是数组。
- 额外 UI 源：`msg_eq` 事件处理队列（`wsproto.py:88-93`，含 `events[{player,card,label,side,state}]`、`turn`、`done`、`total`）——Tk 端渲染成「效果处理队列」窗口，标题 `效果处理队列（已处理 {done}/{total}）· 回合玩家：{turn}`，每行 `[我方|对方] {player} - {card}：{label}` 加 `⏳等待中`（`ws_client.py:3612-3676`）。Compose 版值得照抄这个队列面板。

---

## 5. 卡图显示

### 5.1 网页端（单机 HTTP）

- **URL 来源**：服务端序列化时写死 `"img": f"/img/{c.card_id}"`（`gui_server.py:141`）——是**同源相对路径**，前端直接 `<img src>`，不做任何拼接。
- **端点实现**：`GET /img/<cid>`（`gui_server.py:519-533`）→ `CardImageIndex.get_image(cid)` 查本地文件 → 按扩展名给 `image/png` 或 `image/jpeg`；查不到返回 **404 文本 `no image`**（`gui_server.py:534-535`）。
- **索引逻辑**：`ws/cardimg.py` 把卡图根目录扫成 `card_id -> 文件路径列表`（主图优先），并对异画卡号做前缀回退匹配（`ws/cardimg.py:202-219`）。
- **缺失退化（三处一致）**：`<img src="${info.img}" onerror="this.style.visibility='hidden'">`（`static/index.html:187` 棋盘卡、`:258` 高潮区、`:268` 手牌）。
  即：**图片加载失败就隐藏图片元素，但保留 `L{level} 攻{power}` 数值角标与名字浮层**（`:188-189`），布局不塌。
- **悬停预览**：`showPreview(info)` 把 `info.img` 赋给浮层 `#pvImg`（`:530-537`），并渲染中文效果文本；带 `text_zh` 时出现「显示原文 / 显示中文」切换按钮（`:541-546`）。
- **效果文本里的触发图标**：`[[x]]` → `static/icons/<x>.png`（`:515`），素材缺失时 `onerror` 回退成中文词（`_ICON_TXT` 词表，`:506-508`）；文本也在 `static/` 同级，**同样是相对路径**。
- `card_info` 另外提供 `text`(原文,截 400 字)、`text_zh`(中文,截 400 字)、`text_zh_src`(`official`/`engine`)、`triggers`、`combo`、`traits`（`gui_server.py:122-143`）。

### 5.2 联机通道（重要差异）

- **投影里没有图片字段。** `_zone_cards`（`wsproto.py:131-152`）与 `_stage_view`（`:154-183`）只给 `cid/name/lv/pw/...`，**不含 `img`**；`card_info`（联机版，`ws/proxy.py:47-60`）同样没有 `img` 键。
- Tk 客户端因此**完全依赖本地卡图索引**：`CardImageIndex` 从 `jp_img` 等根目录建索引（`ws_client.py:1674-1690`），弹窗用 `self._photo(info["id"], size)` 取图。
- **取不到图时的退化**：文字占位 `info["name"][:8]`，字号按格位缩放（`ws/tkui.py:5445-5446`）。
- **Compose 版三种可行做法**：
  1. 由 `cid` 自行拼 `https://<host>/img/{cid}`（若服务端同时暴露该端点，注意 `ws_server.py` 是否提供，需另行确认）；
  2. 打包卡图资源进 APK，按 `cid` 查表（与 Tk 端同思路，离线可用）；
  3. 本地优先 + 远端兜底，失败再退化为「名字 + 数值」文字块（沿用 Tk/网页端两条退化路径）。
- **无论哪种，`ctype`/`lv`/`pw`/`sl`/`color` 都在投影里**，所以纯文字退化版棋盘在任何情况下都能渲染完整信息。

---

## 6. 给 Compose 版的建议

### 6.1 可以合并成通用组件的部分

24 种 kind 的实际控件需求只有 **5 类**，建议做成 5 个 Compose 组件 + 1 个调度器：

| 组件 | 覆盖的 kind | 参数 | 备注 |
| --- | --- | --- | --- |
| `CardPickerDialog`（卡图网格 + 数量区间） | `choose_cards`、`discard`、`reorder_cards`(有序)、`levelup`(单选轮播)、`exchange`(双列表)、`reveal_up_to`(顺序翻) | `cards`、`min`、`max`、`ordered:Boolean`、`title` | 最大公约数组件，`min==max` 即弃牌；`ordered=true` 时显示序号并可拖拽；`single=true` 时点选即替换 |
| `ConfirmDialog`（是/否 + 可选卡图） | `ask_yes_no`、`encore`、`confirm_flipped`、`damage` | `prompt`、`cards`、`yesText`、`noText` | 关窗 = 否；`damage`/`confirm_flipped` 只有一个按钮时用 `yesText="确认"` 且禁用 dismiss |
| `OptionListDialog`（纵列选项） | `choose_option`、`choose_trait`、`choose_order`、`choose_encore_event` | `options/titles`、`ordered` | `choose_trait` 只是 prompt 固定为「选择特征」的 OptionList |
| `NumberInputDialog` | `choose_number`、`ask_number` | `min`、`max`、`prompt` | 两者响应键相同（`{"n":int}`），可完全合并；注意 `choose_number` 只给 `max` |
| `BoardPicker`（非弹窗，直接在棋盘上选） | `choose_open_position`、`attack`、`main` 的 `play`/`move` | `highlight:Set<Int>` | 比弹窗更贴近实卡手感；`choose_open_position` 的 `cands` 直接映射成可点格 |

### 6.2 每种 kind 需要的控件类型（清单）

| kind | 控件 | 单选/多选 | 可取消 | 响应 JSON |
| --- | --- | --- | --- | --- |
| `ask_yes_no` | 确认框 | 二选一 | 关窗=否 | `{"yes":bool}` |
| `choose_cards` | 卡图网格 | 多选 `[nmin,nmax]` | 仅 `nmin==0` | `{"nids":[int]}` |
| `choose_option` | 选项列表 | 单选 | 否 | `{"idx":int}` |
| `choose_trait` | 选项列表 | 单选 | 否 | `{"trait":str}` |
| `reorder_cards` | 卡图网格（有序） | 全排列 | 否 | `{"nids":[int]}`（全量） |
| `choose_open_position` | 舞台高亮 | 单选 | 否 | `{"pos":int}` |
| `choose_number` | 数字输入 | 单选 | 否 | `{"n":int}` |
| `ask_number` | 数字输入 | 单选 | 否 | `{"n":int}` |
| `show_flipped` | 浮层（非阻塞） | — | — | **无响应** |
| `confirm_flipped` | 确认框 | 单选 | 否 | `{"ok":true}` |
| `damage` | 确认框 + 翻牌动画 | 单选 | 否 | `{"ok":true}` |
| `mulligan` | 卡图网格 | 多选（无上限） | 可（空数组） | `{"swap":[int]}` |
| `clock` | 手牌单选 | 单选 | 可（`yes:false`） | `{"yes":bool,"idx":int}` |
| `levelup` | 轮播单选 | 单选 | 否 | `{"idx":int}` |
| `discard` | 卡图网格 | 多选（固定 n） | 否 | `{"idxs":[int]}` |
| `choose_encore_event` | 单列列表 | 单选（含跳过） | 可（`idx=len`） | `{"idx":int}` |
| `exchange` | 双列表 | 各选 ≤1 | 可（双空） | `{"deck":[int],"hand":[int]}` |
| `choose_order` | 有序列表 | 全排列 | 否 | `{"order":[int]}` |
| `reveal_up_to` | 顺序翻牌 | 单选张数 | 可（`k=0`） | `{"k":int}` |
| `climax` | 手牌单选 | 单选 | 可（`idx:-1`） | `{"idx":int}` |
| `main` | 棋盘交互 + op 流 | — | — | 发 `msg_op`，**不回 resp** |
| `attack` | 舞台选人 + 类型菜单 | 单选 | 可（结束） | `{"pos":int,"type":str}` |
| `encore` | 确认框 | 二选一 | 否 | `{"yes":bool}` |
| `counter` | 手牌单选（限备份） | 单选 | 可（不用） | `{"yes":bool,"hand":int}` |

### 6.3 实现时最容易踩的 6 个坑

1. **`choose_cards` / `reorder_cards` 回的是 `nid` 不是下标**（`ws/proxy.py:78-79`）。必须原样保存服务端下发的 `nid` 并回传，不能用 Compose 列表的 index。
2. **`show_flipped` 的 `seq = -1` 且不需要响应**（`ws/proxy.py:127`）；如果给它排进决策队列，会永久阻塞后续弹窗。
3. **`main` 没有 `resp`**：收到 `kind="main"` 后只能发 `msg_op`；同时服务端**不会**因超时结束主阶段（每 60 秒只提醒一次，`ws/proxy.py:676-690`），别在客户端做超时终止。
4. **`counter` 一定要回 `hand`**：只回 `{"yes":true}` 会让服务端自动选加成最大的一张（`ws/proxy.py:472-479`），玩家失去选择权。
5. **`choose_option` 没有取消语义**（`allow_cancel` 在 payload 里丢失，`ws/proxy.py:92`），越界回退第 0 项；UI 上不要给取消按钮，否则取消后的默认行为会「意外选中第 0 项」。
6. **`confirm_flipped` / `damage` 的 cards 不是完整 `card_info`**（只有 `cid`/`name`/`lv`/`pw`/`color`），卡图与特征需自行用 `cid` 补全（Tk 端就是查本地卡池，`ws_client.py:3536-3547`）。

### 6.4 其他可用但常被忽略的服务端消息

- `msg_waiting`（`ws/wsproto.py:105`）：通知等待方「对方正在处理决策」，文本来自 `_WAIT_LABELS`（`ws/proxy.py:515-535`，如 `调度重抽手牌`、`选择卡牌`、`确认效果`、`选择选项`、`选择特征`、`重排卡组`、`选择放置位置`、`选择数量`、`升级选卡`、`弃牌`、`高潮阶段选择`、`再演宣言`、`处理伤害`、`反击宣言`、`攻击宣言`、`主阶段操作`、`查看并选择卡牌`），缺失时回退 `操作处理中`（`ws/proxy.py:626`）。Compose 版应做成顶栏的「对手：调度重抽手牌…」提示。
- `msg_timeout_notice(kind)`（`ws/wsproto.py:100`）：每 60 秒一次的超时提醒，**不结束流程**（`ws/proxy.py:646-652`、`676-690`）。适合做「你已 60 秒未操作」的温和提示条。
- `msg_opp_left`（`ws/wsproto.py:95`）：对手离开，默认文案 `对手已离开游戏`。
- `msg_eq`（`ws/wsproto.py:88`）：事件处理队列快照，`state` 目前只有 `pending`。
