# 数据目录与配置（DATA）

本文说明卡牌数据、卡图、卡组、AI 配置放在哪里、程序如何找到它们，以及常见问题。
**仓库不附带任何卡牌数据 / 卡图 / 训练数据**；这些内容都在 `.gitignore` 中，需要你在本地准备。

## 1. 数据根（data root）

`ws.app_root()` 返回数据根，优先级：

1. 环境变量 **`WS_DATA_ROOT`**（服务器 / 手机 / 测试使用）
2. PyInstaller 打包运行时：exe 所在目录
3. 源码运行：仓库根目录

`ws.app_path("jp_data")` 等即数据根下的子路径。桌面端所有程序资源（`assets/`、`static/`）也按这个根定位。

### 数据根下的目录

| 路径 | 内容 | 产生方式 |
|---|---|---|
| `jp_data/` | 官网日文数据：`<eid>.json`（卡牌数组）、`<eid>.unknown.jsonl`（未解析段）、系列 / 卡盒索引、`series_source.json`、`update_log.txt` 等 | 桌面客户端「抓取当前系列 / 更新最新系列」 |
| `jp_img/` | 日文卡图（按官网 `image` 字段的相对路径存放） | 同上，抓取时下载 |
| `ws_data/` | 「一键导入」持久化的本地 `CardData.txt` / `SingleSetData.txt`（保持目录结构） | 卡组编辑「一键导入」 |
| `decks/` | 自定义卡组 `.txt`（每行一个卡号，如 `GFL/SZ11-002`） | 你保存 / 手写；仓库带 2 份示例 |
| `ai_profiles/` | 卡组级 AI 策略 `.txt`（见 `ai_profiles/README.md`） | 桌面「AI 编辑」或手工编辑 |
| `data_paths.json` | 本机配置：`en_cards`（Cards 目录）、`macro_lib`、可选 `csm_deck` | 开始页「数据目录…」写入；**不入库** |
| `banlist.json` | 禁限表（Neo-Standard 等） | 随仓库带一份种子；「更新禁限表」在线刷新 |
| `ui_scale.json` | 桌面界面缩放档位（运行期状态） | 自动生成，不入库 |
| `img_index_cache.json` | 卡图索引缓存（在 `jp_data/` 下） | 自动生成，可删，不入库 |
| `parse_status_cache.json` | 官网卡解析状态缓存 | 自动生成，不入库 |
| `train_data/` | 自对弈数据、训练产物、AI 反馈/纠正日志 | `tools/` 训练流程生成，不入库 |

## 2. 本地 EN / CN 数据目录（`data_paths.json`）

```json
{
  "en_cards": "D:/WS/StreamingAssets/Cards",
  "macro_lib": "D:/WS/StreamingAssets/CommonEffects.txt",
  "csm_deck": "D:/WS/SomeDeck.txt"
}
```

- `en_cards`（兼容旧键 `cn_cards`）：**必须指到 `Cards` 这一层**——即里面是各系列目录、
  其下才是 `CardData.txt`（也可能有 `Cards/<系列>/<子系列>/CardData.txt` 二级结构）。
  选到 `StreamingAssets` 上层或选进某个具体系列子目录都不对。
- `macro_lib`：可选宏库文件路径（`CommonEffects*.txt`）；没有宏库也能解析不含宏的卡。
- `csm_deck`：可选，单个额外卡组文件。
- 不区分 CN / EN 两套路径（同一套官方卡号，中文覆盖来自同目录数据）。
- 开始页「数据目录…」可配置 / 修改；留空 = 不加载本地数据。

`data_paths.json` 里的路径是**客户端本机的绝对路径**。如果联机服务器运行在另一台机器，
请在那台机器上重新配置或统一抓取 `jp_data/`（服务器直接复用其加载的卡数据做权威判定）。

## 3. 数据装载流程（无头层 `ws/pool.py`，桌面 / 手机共用）

```
load(jp=True, local=True, with_decks=True)
  ├─ load_jp()      jp_data/<eid>.json → Card（经 ws.jp_import）
  ├─ load_local()   data_paths.en_cards 下的 CardData.txt + ws_data/ 下的副本
  ├─ merge()        先铺本地 EN/CN，再按 (前缀, kind) 用 jp 覆盖；默认 jp 优先
  │                 数据源选择存于 jp_data/series_source.json（如 "GFL/SZ11|main": "en"）
  │                 若某 (前缀, kind) 标明 en 但本地完全没有 → 回退 jp
  └─ collect_decks() 官方 DefaultDecks（本地目录同级）+ decks/（自定义，≥40 张标正常，否则标「不足」）
```

- `kind`：卡号含 `-T\d+` 为预组 `td`，其余 `main`。
- 桌面客户端启动时还有分片缓存 / 进度条 / pickle 缓存等优化（见 `ws_client.py` 的 `load_data`），
  最终卡池语义与 `pool.py` 一致；手机端只用 JP 池（`jp_data` + `jp_img`）。
- 卡图查找：`CardImageIndex` 先读 `jp_data` 中 `image` 字段精确映射到 `jp_img/`，再扫描
  `data_paths.en_cards` 等目录按文件名 stem 猜卡号；可选 `AlternateArtwork/<setid>/` 异画回退。

## 4. 「抓取官网日文数据」做了什么

桌面 → 卡组编辑 → 底部按钮：

- **更新最新系列**：抓官网最新系列 → 解析入库 → 下载卡图 → 报告发售信息与解析统计 / 新卡跟踪快照。
- **抓取当前系列 / 选取官网系列**：按系列或卡盒抓取；系列归类遵循官网规则表（同作品可混组的编号组合并）。
- **更新禁限表**：从官网规则页更新 `banlist.json`。
- **数据源切换**：每个系列可单独选 jp 或 en 数据源（写入 `jp_data/series_source.json`）。

官网不可达时抓取会失败并提示；公式 X 每日新卡需等官网 searchJson 收录后才会被更新。
`ws/jp_fetch.py`、`ws/jp_import.py`、`ws/wsr_fetch.py`、`ws/banlist.py` 为对应模块。

## 5. 环境变量一览

| 变量 | 用于 | 说明 |
|---|---|---|
| `WS_DATA_ROOT` | 全部程序 | 覆盖数据根（最高优先级） |
| `WS_MACRO_LIB` | `tools/` 训练/评估脚本 | 宏库路径（默认取 `data_paths.json.macro_lib`） |
| `WS_CSM_DATA` | `tools/` | 单个 CSM `CardData.txt` 路径（可选） |
| `WS_CSM_DECK` | `tools/` | CSM 卡组路径（可选） |
| `WS_FULL_ROOT` | `tools/` | 本地 EN/CN 数据根（含 `Cards/`、`DefaultDecks/`；默认 `en_cards` 上一级） |
| `DEEPSEEK_API_KEY` / `WS_LLM_API_KEY` | LLM 教练 / 标注 | DeepSeek API key（也可写本地 `llm_config.json`） |

`tools/selfplay.py --data` 可选 `csm`（默认，需要 `WS_CSM_DATA` + `WS_CSM_DECK`）、`full`（本地全卡池）、
`jp`（官网日文池）、`all`（全合并）。用官网数据跑：

```powershell
python tools/selfplay.py --matches 20 --data jp --deck "8风少钱.txt"
python tools/selfplay.py --data jp --list-decks
```

## 6. 常见问题

**Q：启动后卡池为空 / 卡很少？**
程序不内置数据路径。到卡组编辑「一键导入」选到 `Cards` 那一层，或开始页「数据目录…」配置本地目录，
或直接抓取官网日文数据。配置后重启生效。

**Q：一键导入提示「该目录卡牌已全部存在」？**
说明该目录的卡牌已加载过（中文覆盖已生效）。提示「未解析到任何卡牌」通常是选错了目录层级。

**Q：卡图显示为占位 / 空白？**
本地数据缺卡图或官网 jp 卡图未下载。抓取对应系列，或确认 `jp_img/` / `Cards` 下的图片存在。
0 字节的坏图会被跳过。

**Q：日文新卡更新失败？**
需要能访问 `ws-tcg.com` 的网络；被屏蔽或官网改版时会失败。稍后重试或换网络。

**Q：联机服务器提示「卡组库为空，无法开局」？**
服务器默认复用同级 `../WSGame` 的数据（exe 目录）或 `--data <客户端目录>`。
确认该目录里有 `decks/`、`jp_data/` 或 `ws_data/`，并且卡组引用的卡都存在于卡池。
跨机时本地 `data_paths.json` 的绝对路径不可达 → 在那台机器重新配置，或统一用 `jp_data`。

**Q：可以把我的数据文件夹提交到 Git 吗？**
不可以。卡牌数据 / 卡图版权归原权利人，且体积巨大；`.gitignore` 已排除它们及你的 `data_paths.json`。
