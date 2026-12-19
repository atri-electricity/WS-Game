# WS-Game · 黑白双翼（Weiß Schwarz）桌面对战模拟器

一个非官方的《Weiß Schwarz（黑白双翼）》卡牌对战项目：包含 **规则引擎、桌面客户端、终端对战、联机服务器、AI 对手与离线 Android App**。
规则依据官方综合规则书 + 中文规则，卡牌**数据与卡图不随仓库分发**，由使用者从官方渠道获取或导入本地已有数据。

> ⚠️ 本项目是粉丝向的技术实验，与 Bushiroad 及其关联公司没有任何关系。
> 详见文末 [版权与免责声明](#版权与免责声明)。

---

## 目录

- [功能一览](#功能一览)
- [环境要求](#环境要求)
- [快速开始](#快速开始)
- [数据准备（重要）](#数据准备重要)
- [启动方式](#启动方式)
- [目录结构](#目录结构)
- [系统架构](#系统架构)
- [AI 对手](#ai-对手)
- [测试](#测试)
- [研发工具](#研发工具)
- [已知限制与路线](#已知限制与路线)
- [文档索引](#文档索引)
- [版权与免责声明](#版权与免责声明)

---

## 功能一览

| 模块 | 状态 | 说明 |
|---|---|---|
| 核心规则引擎 `ws/` | 可用，持续修卡 | 阶段流程、战斗、伤害/取消、升级、刷新、再演、触发、事件队列、记忆区、费用与条件系统 |
| 桌面客户端 `ws_client.py` | 推荐入口 | tkinter 图形界面；人机对战、AI 观战、卡组编辑、卡图浏览、中文效果显示 |
| 终端对战 `main.py` | 可用 | 控制台人机 / AI 互战，共用同一套卡池与引擎 |
| 日文新卡抓取 | 可用（需联网） | 官网系列 / 卡盒抓取、效果解析、卡图下载、发售跟踪、禁限表更新 |
| 联机服务器 `ws_server.py` | 可用（需 `websockets`） | 权威服务器：效果判定只在服务端，客户端接收投影显示；支持 IPv4 / IPv6 / tunnel |
| Web 界面 `gui_server.py` | **旧版 · 不再维护** | 早期浏览器界面，保留可运行；完整功能请用桌面客户端 |
| AI 对手 `ws/ai.py` | 启发式主力 | 规则+评分驱动的决策器，可加载 `ai_profiles/` 卡组级策略与离线权重模型 |
| AI 实验链路 `tools/` | 实验性 | 自对弈、特征、价值/策略蒸馏、A/B 配对检验、参数搜索；结论与踩坑记录在 `docs/ai/` |
| Android App `mobile/` | M0–M4 可用，**M5 未开始** | 离线 App（Kotlin + Compose + Chaquopy 内嵌 CPython）；卡池/卡组/对战/抓取/下载 |

### 规则引擎做了什么

- **回合流程**：竖立 → 抽牌 → 时钟 → 主要 → 高潮 → 攻击 → 再演 → 结束；首回合攻击次数限制。
- **战斗**：直接攻击 / 正面 / 侧击，触发检查、反击（助太刀）、伤害取消、伤害序列、力量结算。
- **卡牌效果**：解释执行 `Step` 树（上百种 op）；条件表达式、费用支付、目标筛选、延迟效果、持续效果刷新、卡名别名。
- **事件队列**：舞台退场、再演、登场/退场触发、同时触发排序（人类玩家可自选顺序）。
- **日文效果解析**：内置上千条模板 + 后处理，将官网日文文本转为 Step 树；未覆盖片段记录到 `unknown.jsonl` 便于补模板。
- **中文显示层**：`ws/zh_desc.py` / `ws/zh_text.py` 把解析后的效果渲染为中文；无解析时回退到原文。
- **自定义规则**：本引擎要求高潮卡从手牌打出也满足颜色条件（官方规则无此限制），已在 `docs/RULES.md` 标注；效果放置 / 助太刀不受限。

---

## 环境要求

| 项 | 要求 |
|---|---|
| 操作系统 | Windows 10/11（桌面 tkinter 界面；卡图解码使用 Windows GDI+） |
| Python | 3.10+，开发环境为 **3.14.7** |
| 第三方依赖 | 桌面单机 / 终端 / Web **无第三方依赖**；联机服务器与联机客户端需要 `websockets`（见 `requirements.txt`） |
| 打包（可选） | PyInstaller（`pip install pyinstaller`） |
| Android（可选） | JDK 17、Android SDK 34、Gradle 8.7（`mobile/setup_android_toolchain.ps1` 可一键准备） |
| 数据 | **不含任何卡牌数据 / 卡图**，见[数据准备](#数据准备重要) |

---

## 快速开始

```powershell
git clone https://github.com/atri-electricity/WS-Game.git
cd WS-Game

# 桌面客户端（首次启动卡池为空 → 按「数据准备」配置数据）
python ws_client.py

# 可选：仅联机功能（服务器 / 联机客户端）需要 websockets；桌面单机无需安装
pip install -r requirements.txt
```

首次启动没有数据是预期行为：程序不内置任何本机绝对路径，也不附带卡牌数据。

---

## 数据准备（重要）

仓库**干净的发布策略**：`jp_data/`、`jp_img/`、`ws_data/`、`decks/` 等数据全部由使用者在本地生成，不进入 Git。
卡牌文本、卡图、卡名的版权归原权利人所有。程序只提供解析与读取能力。

有三种数据来源，可单独使用也可混合：

### ① 日文官网数据（推荐新用户）

桌面客户端 → 打开「卡组编辑」→ 底部按钮：

- **更新最新系列**：抓取官网最新系列（含发售跟踪报告）
- **抓取当前系列 / 选取官网系列**：按系列 / 卡盒选择后下载
- **更新禁限表**：刷新 `banlist.json`
- **数据源切换**：在「官网 jp 数据」与「本地 EN/CN 数据」间切换

生成目录：`jp_data/`（系列 JSON 索引 + 卡牌数据）与 `jp_img/`（卡图）。需要联网访问 `ws-tcg.com`。

### ② 本地已有数据目录（EN / CN 客户端格式）

桌面客户端开始页 →「**数据目录…**」→ 选择到 **`Cards`** 文件夹（即含各系列子目录、其下才有 `CardData.txt` 的那一层，
例如 `.../StreamingAssets/Cards`）。配置保存到 `data_paths.json`（已被 `.gitignore` 忽略）。

也可在卡组编辑里用「**一键导入**」：把 `CardData.txt` / `SingleSetData.txt` 持久化复制到 `ws_data/`。

`data_paths.json` 示例（**不要提交自己的本地路径**）：

```json
{
  "en_cards": "D:/WS/StreamingAssets/Cards",
  "macro_lib": "D:/WS/StreamingAssets/CommonEffects.txt"
}
```

- `en_cards`：Cards 目录（也兼容旧键 `cn_cards`）
- `macro_lib`：可选，效果宏库文件
- `csm_deck`：可选，单个额外卡组文件

### ③ 自备卡组

`decks/*.txt`：纯文本，**每行一个卡号**（如 `GFL/SZ11-002`），50 行为标准构筑。
仓库自带两份示例：`decks/AI_CSM.txt`、`decks/8风少钱.txt`。

> 想放在其他位置？设置环境变量 `WS_DATA_ROOT` 指向数据根目录即可（优先级最高）。
> 带 `--data` 参数的服务器：`python ws_server.py --data D:\path\to\client`。

更详细的字段、优先级与故障排查见 [docs/DATA.md](docs/DATA.md)。

---

## 启动方式

```powershell
# ① 桌面客户端（推荐）
python ws_client.py

# ② 终端对战
python main.py

# ③ 旧版 Web 界面：http://127.0.0.1:8730
python gui_server.py

# ④ 联机服务器（先 pip install -r requirements.txt）
python ws_server.py --host 0.0.0.0 --port 57321
# IPv6 双栈：python ws_server.py --host ::
# 命令行带参数：--deck1 <卡组名> --deck2 <卡组名> --demo（AI 演示房）
```

客户端联机：开始页 →「联机对战」→ 填服务器地址 → 创建 / 加入房间。
服务器读取同级 `../WSGame` 数据目录，或用 `--data` 指定客户端目录；效果由服务器权威执行。

### Windows 可执行文件（可选）

```powershell
pip install pyinstaller
build.bat
```

生成 `dist/WSGame/WSGame.exe` 与 `dist/WSGServer/WSGServer.exe`；`build_deploy.py` 部署空数据目录占位与资源。
发布包同样不含任何卡牌数据 / 卡图。

### Android 离线 App（可选，开发态）

```powershell
powershell -ExecutionPolicy Bypass -File mobile\setup_android_toolchain.ps1
python mobile\sync_engine.py            # 把根目录 ws/ 同步进 Android 工程（不入库）
cd mobile\android
.\gradlew.bat assembleDebug             # 或使用已安装的 gradle 8.7
```

详见 [mobile/README.md](mobile/README.md)。M0–M4 已真机验证；**M5（签名打包 / 正式分发 / 首启引导）尚未开始**，
目前没有可直接安装的正式 APK 发布。

---

## 目录结构

```text
WS-Game/
├── README.md                  # 本文件
├── LICENSE                    # MIT（仅代码；第三方素材除外）
├── requirements.txt           # 仅联机需要的 websockets
├── ws_client.py               # 桌面客户端入口（tkinter）
├── ws_human_client.py         # 桌面决策弹窗组件
├── ws_ai_client.py            # 无头 AI 客户端（协议测试）
├── ws_headless.py             # 无头观战客户端
├── ws_lab.py                  # 「AI 模拟控制台」面板（LLM 教练）
├── ws_server.py               # 联机服务器（权威对局）
├── gui_server.py              # 旧版 Web 界面（保留，不再维护）
├── main.py                    # 终端对战入口
├── build.bat / build_deploy.py# PyInstaller 打包与发布目录部署
├── banlist.json               # 禁限表（客户端可在线更新）
├── ws/                        # ★ 核心包（纯标准库；仅依赖 tkinter 的模块延迟导入）
│   ├── card.py                # Card / CardInstance
│   ├── parser.py              # EN/CN CardData 解析、宏展开、卡组解析
│   ├── game.py                # 状态机、区域、伤害、升级、刷新
│   ├── battle.py              # 回合/战斗/触发/再演流程
│   ├── effects.py             # Step 树解释器（~890 KB）
│   ├── abilities.py           # 能力收集、触发、覆盖登场、排序
│   ├── ai.py                  # 启发式 AI 控制器（~690 KB）
│   ├── ai_profile.py / ai_rules.py / ai_params.py / ai_plan*.py
│   ├── ai_distill.py / features.py / simulate.py / shadow.py / mcts.py
│   ├── jp_effect.py           # 日文效果模板解析器（~2 MB）
│   ├── jp_fetch.py / jp_import.py / jp_cluster.py / wsr_fetch.py
│   ├── zh_desc.py / zh_text.py# 中文显示层
│   ├── tkui.py                # tkinter 战场界面与弹窗（~660 KB）
│   ├── gdi_image.py / cardimg.py # GDI+ 卡图解码与索引
│   ├── pool.py                # 无头卡池层（桌面 / 手机共用）
│   ├── proxy.py / wsproto.py  # 联机投影协议
│   └── clock_policy.json / value_model.json / policy_*.json  # 离线权重
├── static/                    # Web 页面 + 13 个触发图标
├── assets/cardback.png        # 卡背
├── decks/                     # 示例卡组（每行一个卡号）
├── ai_profiles/               # 卡组级 AI 策略示例（README 说明格式）
├── docs/                      # 规则、使用说明、架构、AI 实验记录
├── tools/                     # 研发工具：自对弈、训练、评估、LLM 教练
├── tests/                     # 冒烟测试 + 日文解析回归
├── mobile/                    # Android 工程（Kotlin + Compose + Chaquopy）与无头脚本
└── .github/workflows/ci.yml   # GitHub Actions：编译 + 无数据冒烟测试
```

**不入库的内容**（原开发工作区里存在、这里刻意排除）：卡牌数据库 `ws_data/`、`jp_data/` 与卡图 `jp_img/`/`wsr_data/`；
训练集 `train_data/` 与实验快照；`backups/`、`dist/`、`build/`、`version/`、`_shots/`；
`_probe_*` / `_apply_*` / `_tmp_*` / `_ab_tmp_*` 等一次性探针与临时文件；含密钥的 `llm_config.json`、本机 `data_paths.json`、
`cloudflared_url.txt` 及随附二进制 `cloudflared.exe`。

---

## 系统架构

```text
              ┌────────────────────────── 表现层 ──────────────────────────┐
              │ ws_client.py + ws/tkui.py    main.py + ws/ui.py             │
              │ gui_server.py + static/      mobile/ (Kotlin UI)            │
              └───────────────┬───────────────────────┬────────────────────┘
                              │                       │
              ┌───────────────▼───────────┐   ┌────────▼──────────────────┐
              │  ws/proxy.py · wsproto.py │   │ ws/pool.py（无头装载）     │
              │  联机投影协议 / 房间        │   │ jp_data + ws_data + decks │
              └───────────────┬───────────┘   └───────────────────────────┘
                              │
              ┌───────────────▼───────────────────────────────────────────┐
              │ ws/game.py · ws/battle.py · ws/abilities.py · ws/effects.py│
              │ 规则状态机 → 能力收集 → Step 树解释执行 → 事件队列           │
              └───────────────┬───────────────────────────┬───────────────┘
                              │                           │
              ┌───────────────▼───────────┐   ┌───────────▼───────────────┐
              │ ws/parser.py（EN/CN 文本） │   │ ws/jp_effect.py（日文 → Step）│
              │ ws/jp_import.py 卡池装载    │   │ ws/zh_desc.py 中文渲染       │
              └───────────────────────────┘   └───────────────────────────┘
```

- 更详细的模块职责与数据流见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。
- 引擎 op / 条件参考见 [docs/ENGINE_REFERENCE.md](docs/ENGINE_REFERENCE.md)；规则基准见 [docs/RULES.md](docs/RULES.md)。
- 日文解析的维护流程（模板、两道闸门、常见陷阱）见 [docs/PARSER_PLAYBOOK.md](docs/PARSER_PLAYBOOK.md)。

---

## AI 对手

- **默认对手**是 `ws/ai.py` 的启发式控制器：打分 + 规则决策（出场、攻击、换位、开潮、时钟、再演、选卡），可配合 `ai_profiles/*.txt` 做卡组级调优。
- **离线学习权重**：`ws/policy_main.json` / `policy_attack.json`（决策打分器）、`ws/value_model.json`（局面价值）、
  `ws/clock_policy.json`（时钟决策）等；由 `tools/train_*.py` 从自对弈 / 标注数据训练。
- **实验结论**：蒸馏策略在与启发式的配对测试中**未能稳定超过**；价值函数泛化与特征选择经历多轮迭代，
  记录在 [docs/ai/AI_EVALUATION.md](docs/ai/AI_EVALUATION.md) 与 [docs/ai/AI_STRATEGY_BACKLOG.md](docs/ai/AI_STRATEGY_BACKLOG.md)。
  这些是研发日志而非性能承诺。
- **LLM 教练（可选）**：`ws_lab.py` 的「AI 模拟控制台」可调用 DeepSeek 读对局日志并给出 profile 建议。
  需要自己提供 `DEEPSEEK_API_KEY` 环境变量或本地 `llm_config.json`（已被 `.gitignore` 忽略，切勿提交）。

```powershell
# 自对弈小试（先用官网抓取或本地数据准备好卡池；jp 池示例）
python tools/selfplay.py --matches 10 --data jp --deck "8风少钱.txt"
```

更多工具与数据环境变量见 [tools/README.md](tools/README.md) 与 [docs/ai/AI_EVALUATION.md](docs/ai/AI_EVALUATION.md)。

---

## 测试

```powershell
python tests/test_smoke.py      # 无卡牌数据也能跑：导入、无头卡池、规则/解析基础冒烟
python tests/test_jp_effect.py  # 日文效果解析回归（硬编码样例，不依赖 jp_data）
```

CI（GitHub Actions）会在 Windows 上执行上述测试与全仓 `compileall`。

> 原开发工作区还有约 140 个 `test_*.py` 与大量 `_probe_*` 回归探针，它们硬编码了开发机的
> `E:\Weiss Schwarz\...` 数据与卡组路径，未纳入本仓库；本仓库只保留不依赖本机数据的测试。

---

## 研发工具

`tools/` 收录了长期复用的脚本（约 30 个），分三类：

- **LLM**：`llm_client.py`、`llm_coach.py`、`llm_gui.py`、`llm_settings.py`、`llm_label.py`
- **训练**：`train_value.py`、`train_policy.py`、`train_qvalue.py`、`train_turn_policy.py`、`train_l3_ranker.py`、`train_pref_ranker.py`
- **评估 / 分析**：`selfplay.py`、`paired_test.py`、`ab_pair.py`、`eval_*.py`、`spsa_params.py`、`replay_divergence.py` 等

这些脚本依赖本地卡池 / 训练数据，默认从 `data_paths.json` 和环境变量读取路径（`WS_MACRO_LIB`、`WS_CSM_DATA`、
`WS_CSM_DECK`、`WS_FULL_ROOT`）。一次性补丁脚本（`apply_patch_*`）与探针（`probe_*` / `_diag_*`）属于开发者本地工作流，未纳入。

---

## 已知限制与路线

- **非官方、规则非 100% 完备**：效果解析与引擎对长尾卡仍可能出错或未实现；完整对局请以官方规则与裁判为准。
- **仅 Windows 桌面**：GUI 与卡图解码面向 Windows；纯逻辑层可跨平台（`ws/pool.py` 不依赖 tkinter）。
- **数据需自备**：官网抓取受官网可达性影响；不提供任何卡牌数据镜像或下载脚本的绕过手段。
- **联机**：依赖 `websockets`；目前服务器托管对局（AI/投影），完整双人联机体验仍在演进。
- **Web 旧界面**：仅保留基本人机对战与卡图显示，无卡组编辑等；文件已冻结，不建议继续投入。
- **Android**：M5（正式打包、签名、首启引导）未开始；当前只有开发态 Gradle 工程。
- **AI**：主力为启发式；学习型策略的收益不稳定（见 AI 文档），不保证棋力。

---

## 文档索引

| 文档 | 内容 |
|---|---|
| [docs/使用说明.md](docs/使用说明.md) | 面向使用者的完整手册（桌面客户端各页面、联机、抓取、FAQ） |
| [docs/RULES.md](docs/RULES.md) | 引擎实现的规则基准（含与官方的差异标注） |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | 模块职责、对局流程、事件队列与数据流 |
| [docs/ENGINE_REFERENCE.md](docs/ENGINE_REFERENCE.md) | 引擎全部 op / 条件 / 区域参考（自动汇总） |
| [docs/PARSER_PLAYBOOK.md](docs/PARSER_PLAYBOOK.md) | 日文效果模板补充工作流与坑位清单 |
| [docs/DATA.md](docs/DATA.md) | 数据目录、`data_paths.json`、环境变量与排障 |
| [docs/ai/AI_EVALUATION.md](docs/ai/AI_EVALUATION.md) | AI 评价体系与历轮实验记录（长文，中文） |
| [docs/ai/AI_STRATEGY_BACKLOG.md](docs/ai/AI_STRATEGY_BACKLOG.md) | 已做 / 未做策略清单 |
| [mobile/README.md](mobile/README.md) | Android 各里程碑、构建步骤、真机验收记录（长文，含开发机环境记录） |
| [tools/README.md](tools/README.md) | 收录工具清单与用法 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 参与开发、提交 PR 约定、模板修改闸门 |
| [SECURITY.md](SECURITY.md) | 凭证与安全问题报告方式 |

---

## 版权与免责声明

- **本项目是非官方粉丝项目**，与 Bushiroad、Weiß Schwarz 及相关作品的权利人没有任何关联、赞助或背书关系。
- 「Weiß Schwarz」「黑白双翼」及所有卡名、卡图、效果文本、动画/游戏角色的版权归各自权利人所有。
- 本仓库 **不包含任何卡牌数据库、卡图或官方文本数据集**。`jp_data`、`jp_img`、`ws_data`、`train_data` 等目录被忽略；
  官方数据由程序在你本地联网抓取，或由你导入自己已合法拥有的数据。
- `assets/cardback.png` 与 `static/icons/*.png` 仅作界面展示资源随程序附带；若相关权利人认为不适，请联系移除。
- 代码按 MIT 许可证提供（见 [LICENSE](LICENSE)），**不覆盖**上述第三方素材、商标或游戏内容。

## License

[MIT](LICENSE) © WS-Game contributors
