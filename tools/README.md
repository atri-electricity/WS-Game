# 研发工具（tools/）

这里只收录**长期复用**的脚本；开发期间的一次性补丁（`apply_patch_*`）、探针（`probe_*` / `_diag_*`）、
批量修改脚本与临时备份未纳入。它们原本用于在本机卡池上验证具体修复，依赖开发机的私有数据路径。
需要的话可在你的 fork 中按同样思路重建。

## 数据环境

工具与主程序共用数据约定（详见 [docs/DATA.md](../docs/DATA.md)）：

- 卡池路径默认取根目录 `data_paths.json` / `WS_DATA_ROOT`；训练/评估脚本可用环境变量覆盖：
  `WS_MACRO_LIB`、`WS_CSM_DATA`、`WS_CSM_DECK`、`WS_FULL_ROOT`。
- `selfplay.py --data`：`csm`（默认；需 `WS_CSM_DATA` + `WS_CSM_DECK`）、`full`（本地 EN/CN 全卡池）、
  `jp`（`jp_data/` 官网日文池）、`all`。
- 训练数据 / 输出写到 `train_data/`（不入库）；权重默认写到 `ws/*.json`（已随仓库提供若干种子权重）。
- 工具需要本地卡池与数据，**不在 CI 中运行**；CI 只保证语法编译。

## 1. LLM（可选，需要你自己的 DeepSeek API key）

| 文件 | 作用 |
|---|---|
| `llm_client.py` | DeepSeek 官方 API 纯标准库客户端（`DEEPSEEK_API_KEY` 环境变量或本地 `llm_config.json`；`llm_config.json` 已忽略）。支持 `--selftest` / `--prompt` |
| `llm_coach.py` | 读对局日志 → 让 LLM 给出 `ai_profiles` 调整 → 跑 A/B（先 `--dry-run` 只看 prompt） |
| `llm_label.py` | 用 LLM 标注关键决策（默认攻击宣言），生成蒸馏标签 |
| `llm_gui.py` / `llm_settings.py` | tkinter 设置面板 / 独立客户端（供 `ws_lab.py` 的 AI 控制台复用） |

> ⚠️ 不要把 API key 写进代码或提交到 Git；`llm_config.json` 只在本地使用。
> LLM 教练的分析属于实验性辅助，不会自动改引擎规则。

## 2. 自对弈 / 训练

| 文件 | 作用 |
|---|---|
| `selfplay.py` | 自对弈批量驱动 + 决策数据集采集（多进程；`--record --out train_data/...`） |
| `collect_turn_label.py` | 采集「前排站满 + 当回合资源收益」标签，供 `train_turn_policy.py` |
| `train_value.py` | 价值函数回归（局面 → 胜率），输出 `ws/value_model.json` |
| `train_policy.py` | 主阶段 / 攻击行动的策略打分模型训练（纯 Python） |
| `train_qvalue.py` | 候选级 Q 模型：学「这个候选通向胜利的概率」 |
| `train_turn_policy.py` | 将 `collect_turn_label.py` 的标签蒸馏成线性打分器 |
| `train_l3_ranker.py` / `train_pref_ranker.py` | L3 排序修正项 / 偏好排序器（离线评估） |
| `spsa_params.py` | SPSA 参数搜索（随机方向爬山），输出如 `ws/spsa_best.json` |
| `calib_value.py` | 价值模型校准（概率压平修复；推理端零改动） |

## 3. 评估 / 对照 / 分析

| 文件 | 作用 |
|---|---|
| `paired_test.py` / `ab_pair.py` | 配对 A/B：同一批 gid 各跑两局（A 先手 / B 先手）抵消先手偏差，给胜率 + 置信区间 |
| `ablate.py` | 开关某个评分函数跑同一批种子看胜率差 |
| `tune_params.py` / `ab_dup_back.py` | 参数扫描 / 针对特定过滤规则的 A/B |
| `eval_value_models.py` / `eval_win_model.py` / `eval_clock_policy.py` / `eval_planlayer.py` | 价值模型（AUC/校准）、胜率模型、时钟策略、规划层评估 |
| `analyze_decisions.py` / `analyze_shadow.py` / `replay_divergence.py` | 决策变化归因、影子分歧分析、分歧率复原 |
| `training_status.py` / `deck_profile.py` / `plan_turn.py` | 训练产物摘要 / 按卡组生成初版 profile / 回合最大收益推演 |

## 4. 杂项

| 文件 | 作用 |
|---|---|
| `make_cardback.py` | 制作卡背 PNG 的小工具（tkinter 图片处理） |

## 常见用法

```powershell
# 看某个数据源下的可用卡组
python tools/selfplay.py --data jp --list-decks

# 让启发式与加载了策略的版本配对对战
python tools/selfplay.py --matches 200 --workers 8 --data jp --deck "8风少钱.txt" `
    --a "ai" --b "profile:8风少钱.txt" --balanced-start

# 采集决策数据
python tools/selfplay.py --matches 100 --workers 8 --data jp --deck "8风少钱.txt" `
    --record --out train_data/self_demo

# 便宜地看一眼 LLM 教练会收到什么 prompt（不花 token）
python tools/llm_coach.py --deck "8风少钱.txt" --profile "8风少钱.txt" --dry-run
```

> 实验背景、指标定义与历轮结论（包括**失败/被证伪**的方向）见 `docs/ai/AI_EVALUATION.md` 与
> `docs/ai/AI_STRATEGY_BACKLOG.md`。学习型策略没有稳定超过启发式的证据，不要把这些脚本当作棋力承诺。
