# 架构（ARCHITECTURE）

> 本文是代码结构的地图。规则语义以 [RULES.md](RULES.md) 与源码为准；op / 条件清单见 [ENGINE_REFERENCE.md](ENGINE_REFERENCE.md)。

## 1. 总览

WS-Game 是一个**纯 Python 标准库**实现的卡牌对战项目（仅联机链路依赖 `websockets`）。
核心原则：**规则状态机与表现层解耦**——同一套 `ws/` 引擎被桌面 tkinter、终端、Web、Android、服务器
以及自对弈/训练工具共同复用。

```text
                    表现层（消费状态、发出决策）
   ┌──────────────┬───────────────┬──────────────┬───────────────┐
   │ ws_client.py │ main.py       │ gui_server.py│ mobile/android │
   │ + ws/tkui.py │ + ws/ui.py    │ + static/    │ (Kotlin UI)    │
   └──────┬───────┴───────┬───────┴──────┬───────┴───────┬───────┘
          │ 本地直连        │ 本地直连       │ 本地直连        │ Chaquopy 调用 m3_main / m4_main
          ▼                ▼               ▼               ▼
   ┌──────────────────────────────────────────────────────────────────┐
   │                      ws/ 核心包                                   │
   │  game.py  battle.py  abilities.py  effects.py  legal.py           │
   │  card.py  parser.py  jp_effect.py  jp_import.py  zh_desc.py       │
   │  ai.py  ai_*.py  simulate.py  features.py  mcts.py  shadow.py     │
   │  pool.py  cardimg.py  gdi_image.py  banlist.py  jp_fetch.py ...   │
   └──────────────────────────────────────────────────────────────────┘
          ▲                                           ▲
          │ 投影协议（dict）                            │ 自对弈 / 训练
   ┌──────┴────────────────────────┐      ┌───────────┴──────────────┐
   │ ws_server.py  ws/proxy.py     │      │ tools/                   │
   │ wsproto.py  netmirror.py      │      │ selfplay* train_* eval_* │
   │ ws_ai_client.py ws_headless.py│      │ llm_*                    │
   └───────────────────────────────┘      └──────────────────────────┘
```

## 2. 核心包 `ws/` 模块地图

### 数据模型与输入
| 文件 | 职责 |
|---|---|
| `card.py` | `Card`（静态卡面：ID、名、等级、费用、力量、灵魂、颜色、特征、触发、能力块）与 `CardInstance`（对局实例：区域、竖/横/倒、加成、标记、附加能力） |
| `parser.py` | CyberWS 格式 `CardData.txt` 解析、`CommonEffects` 宏库展开、卡组文件解析 |
| `jp_effect.py` | 日文效果文本 → `Step` 能力树（模板 + 后处理 + 分桶剪枝；约 2 MB） |
| `jp_import.py` | 官网抓取结果 → `Card`；写 `jp_data/*.json`、下载卡图、报告未解析段 |
| `jp_fetch.py` / `wsr_fetch.py` | 官网 `ws-tcg.com` / `ws-rose.com` 数据抓取 |
| `jp_cluster.py` / `tdg.py` / `ttg.py` | 簇式解析、目标描述文法、触发文法（解析器的实验/辅助路径） |
| `zh_desc.py` / `zh_text.py` | 中文显示层：用解析语义渲染中文描述 / 提供中文文本与来源标注 |
| `jp_rule_titles.py` | 官网构筑规则「作品番号组合」表（系列归并） |
| `pool.py` | 无头卡池层：不 import tkinter 的装载 / 合并 / 卡组扫描（桌面与手机共用） |
| `banlist.py` | 禁限表抓取与卡组合规检查 |
| `cardimg.py` / `gdi_image.py` | 卡图索引（jp 映射优先、文件名猜卡号、缓存）与 Windows GDI+ 解码缩放 |

### 规则引擎
| 文件 | 职责 |
|---|---|
| `game.py` | `Game` / `PlayerState`：区域、抽牌/伤害/取消/升级/刷新、`move_to`、阶段离开钩子、事件队列 |
| `battle.py` | 回合流程 `play_turn`、攻击与战斗、触发检查、反击、再演、事件队列刷新 |
| `abilities.py` | 能力收集与触发（含记忆区 / 标记区规则）、覆盖登场、可选询问、持续效果刷新 |
| `effects.py` | Step 树解释器：`execute(ctx, steps)`、条件求值、目标筛选、费用支付、延迟效果、附加能力 |
| `legal.py` | 合法动作枚举（供 AI / 规划使用） |
| `resources.py` / `compression.py` | 资源价值尺度、压缩/推牌分析的领域常量 |

### AI 与学习
| 文件 | 职责 |
|---|---|
| `ai.py` | `AIController`：启发式主控制器（出场、攻击、开潮、时钟、再演、选卡、换位…） |
| `ai_profile.py` / `ai_rules.py` / `ai_params.py` | 卡组级策略文件（INI 风格）解析、通用卡属性规则、文本→可执行参数 |
| `ai_plan.py` / `ai_planlayer.py` | 策略分析/推演弹窗数据层、回合最大收益规划层（实验） |
| `ai_clock.py` / `clock_feats.py` / `clock_policy.json` | 时钟阶段线性打分策略 |
| `ai_distill.py` | 蒸馏 AI：在关键决策点用打分模型替代启发式选择 |
| `decision.py` / `features.py` / `l3_feats.py` | 决策接口层、特征提取（纯标准库）、L3 排序特征 |
| `simulate.py` | 反事实价值：模拟候选动作并用局面价值差评分 |
| `game_view.py` / `archetype.py` / `mcts.py` | 只读局面快照、卡组原型识别、MCTS(PUCT)（实验） |
| `shadow.py` | 影子录制：对局时让 AI 同步判断并记录与玩家操作的分歧 |
| `ai_corrections.py` | 玩家 ✅/❌ 纠正规则的存储与读取（`train_data/`） |

### 联机与镜像
| 文件 | 职责 |
|---|---|
| `wsproto.py` | 联机消息构造 / 解析、投影生成（`dict`） |
| `proxy.py` | `PvpRoom`、`ProxyController`：服务器端玩家代理与对局会话 |
| `netmirror.py` | 投影 → 本地 `Game`/`PlayerState` 重建（联机渲染与手机端复用） |
| `ws_server.py` | WebSocket 服务器、房间 / 大厅、权威执行、广播 |
| `ws_ai_client.py` / `ws_headless.py` | 无头客户端（协议测试 / 观战） |

### 桌面表现层
| 文件 | 职责 |
|---|---|
| `tkui.py` | tkinter 战场渲染、手牌区、弹窗系统、决策弹窗、卡组/AI 编辑器等（约 660 KB） |
| `ws_client.py` | 桌面入口 + 对局线程调度 + 数据装载 + 缓存 + 开始页 + 联机大厅 |
| `ws_human_client.py` | 各种人类决策弹窗组件 |
| `ws_lab.py` | 「AI 模拟控制台」面板（模拟控制 / LLM 教练） |
| `startup_progress.py` / `screenutil.py` | 启动进度窗、DPI / 屏尺寸工具 |

> 注：`tkui.py`、`ws_client.py` 目前体量较大（历史演进 + 中文注释），后续可继续拆分；
> 它们只在桌面运行路径使用，`ws/pool.py` 与引擎核心不依赖 tkinter。

## 3. 一局对战的流程

```
ws_client / main / server
  └─ 装载卡池与卡组 → Game(PlayerState A, PlayerState B, first_player)
       ├─ 洗牌、抽 5、mulligan（置换）
       └─ while not game_over: play_turn(game, controller)
            ├─ 竖立 Stand → 抽牌 Draw（1 张）
            ├─ 时钟 Clock（可选放 1 手牌进时钟，抽 2）
            ├─ 主要 Main：出角色 / 事件 / 起动能力 / 移动换位（反复直到结束）
            ├─ 高潮 Climax：至多放 1 张高潮到手高潮区
            ├─ 攻击 Attack（至多 3 次；先手首回合 1 次）
            │     宣言 → OnAttack触发 → 触发检查（翻牌→图标效果→进费用）
            │     → 反击（助太刀）→ 伤害（翻时钟，遇高潮取消）→ 战斗结算
            ├─ 再演 Encore：倒置角色进等待室，可付 3 费回原格（横置）
            └─ 结束 End：手牌弃到 7，高潮区清空，回合效果失效
```

### 决策回调（Controller 接口）

引擎不直接操作界面：所有需要选择的地方调用 `controller.choose_cards / ask_yes_no / choose_option /
decide_clock / declare_attack / use_counter / decide_encore / ...`。
不同实现：`TkHumanController`（弹窗）、`HumanController`（终端输入）、`AIController`（自动）、
`WebHumanController`（HTTP 等待）、`ProxyController`（服务器代理）、`netmirror`（投影镜像）。

### 事件队列

角色从舞台进入休息室（任何时机）→ 「再演」+「进入休息室时」效果入队；同时触发的自效果 / 退场 / 登场
同样入队。`_flush_event_queue` 在效果链 / 阶段切换时处理；**人类玩家以卡图自选顺序**，AI 按序自动。

### 能力执行

`abilities._collect_pending` / `trigger_auto`：按触发器名从场上 / 记忆区等收集匹配能力 →
可选询问（`ask_yes_no`）→ 支付费用 → `effects.execute(ctx, steps)` 递归执行 `Step` 树 → 刷新持续效果。

`effects` 中常用机制：`TargetLocation` / `TargetOther` / `IfTarget` 目标系统；
`_pay_cost_segment` 费用；`SearchLocationForTargets` + `MoveCard`（保留候选池）；
`ScheduleEffectForTargets` 延迟效果；`GainEffect` 附加能力（去重）；Brainstorm（集中）；风潮交换（`Exchange`）等。

## 4. 数据装载与持久化

- 无头装载见 [DATA.md](DATA.md) §3，代码入口 `ws/pool.py`。
- 桌面端 `ws_client.py` 的 `load_data(progress)` 做缓存分片、jp 解析状态缓存（`jp_data/parse_status_cache.json`）、
  `CardImageIndex` 索引缓存（`jp_data/img_index_cache.json`）。删除这些缓存是安全的，会自动重建。
- 运行期写入：`data_paths.json`（数据目录配置）、`ui_scale.json`（缩放）、`ai_profiles/*.txt`（保存的 AI 策略）、
  `train_data/ai_feedback.jsonl` / `ai_preferences.jsonl` / `ai_corrections.jsonl`（AI 反馈）。
- 卡池 JSON（`jp_data/*.json`）同时是「解析产物缓存」；引擎启动时加载这些产物，而不是每次重解析日文文本。
  因此**改了解析器模板后需要重新解析 / 回写**（见 PARSER_PLAYBOOK）。

## 5. 联机

- 服务器 `ws_server.py` 加载客户端数据（`--data` 或同级 `../WSGame`），建立房间（房主创建 → 房号加入）。
- 对局由服务器线程运行引擎（`PvpRoom`），效果判定只在服务器；客户端通过 `ProxyController` 接收投影。
- `wsproto.py` 定义消息；`netmirror.py` 把投影重建为本地只读局面用于显示；手机端复用同一套协议与镜像。
- 房间支持观战（`ws_headless.py`）；禁限检查可由房主开启；`--tunnel` 使用本机 `cloudflared` 做临时公网隧道。

## 6. Android（`mobile/`）

- 技术栈：Kotlin + Jetpack Compose + **Chaquopy**（内嵌 CPython 3.14）。`ws/` 不改代码当库跑。
- 数据根由 `MainActivity` 传给 Python 入口（外部私有目录 `/sdcard/Android/data/com.wsgame.mobile/files/`），
  以 `WS_DATA_ROOT` 生效；只用 JP 池，App 内从官网下载（`m2_download.py`），不打包任何数据 / 卡图。
- Python 入口（Kotlin 调用，返回 JSON 字符串）：`m0_main.py`（无头自检）、`m2_main.py`（抓取/下载）、
  `m3_main.py`（对战会话，复用 `ws/proxy.py` 的 `ProxyController`）、`m4_main.py`（卡池浏览 / 卡组编辑）。
- `mobile/sync_engine.py` 把根仓库 `ws/**.py` 与 `headless_game.py`、`m2_download.py`、`m3_room.py`、
  `m4_pool.py`、`m4_deck.py`、`m4_reparse.py` 复制进 `mobile/android/app/src/main/python/`（生成物不入库）；
  同时同步 `assets/cardback.png` 与 `static/icons/*.png`。`--check` 只校验是否同步。
- 四个 `*_main.py` 适配器是手写源码，入库；其余为生成副本，被 `mobile/android/.gitignore` 忽略。
- 里程碑：M0 无头对局 / M1 无头卡池 / M2 下载 / M3 对战 UI 与演出 / M4 卡池与卡组编辑均完成并真机通过；
  **M5 打包分发未开始**。详见 `mobile/README.md`。

## 7. 性能与规模（开发机实测，仅作参考）

- 日文效果解析：约 1.5 万张卡全量解析 ≈ 14 秒（2026-09 的快照：正则预编译缓存 + 必需前缀分桶后从 58s 降下来）。
  模板表约 1800+ 条；具体数字随版本变化。
- 单局 AI 自对弈约 0.5–1.5 秒（CPython 3.14，开发机）；核心模块（`ws/effects.py` 约 890 KB、`ws/jp_effect.py` 约 2 MB、
  `ws/ai.py` 约 690 KB、`ws/tkui.py` 约 660 KB）体量偏大，是项目演进/规则长尾的客观现状。
- 卡图索引使用签名缓存避免每次启动扫描数万文件。

## 8. 扩展指引

- **新增引擎 op / 条件**：在 `ws/effects.py` 实现分支 → 在 `jp_effect.py` 模板/后处理产出该 Step → 更新 `docs/ENGINE_REFERENCE.md` → 用目标卡构造探针验证（无本地卡池时可用硬编码卡面文本）。
- **补日文模板**：按 `docs/PARSER_PLAYBOOK.md` 的量化收益 → 落盘 → 两道闸门（全池幂等 + `tests/test_jp_effect.py`）。
- **新增数据源**：在 `ws/pool.py` 的装载/合并层接入；不要绕过 `app_path()` 写死路径。
- **新 UI 平台**：只依赖 `ws/proxy.py` / `ws/netmirror.py` 的投影协议与 `ws/pool.py` 的无头装载，不要把 tkinter 引到无头层。
