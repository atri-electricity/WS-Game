# 参与开发（Contributing）

感谢关注 WS-Game！这是一个持续演进的粉丝向项目，欢迎提交 issue 与 pull request。

## 开始之前

1. 读一遍 [README.md](README.md) 的「数据准备」—— **不要**把卡牌数据、卡图、训练集、API Key 提交进仓库。
2. 读 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) 了解模块边界；改规则前读 [docs/RULES.md](docs/RULES.md)。
3. 改日文效果解析前务必读 [docs/PARSER_PLAYBOOK.md](docs/PARSER_PLAYBOOK.md)。

## 本地开发

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt      # 仅联机需要；纯单机开发可跳过

# 无数据即可运行的检查
python tests/test_smoke.py
python tests/test_jp_effect.py
```

完整的规则/对局验证依赖本地卡池。推荐在桌面客户端的「卡组编辑」界面抓取官网日文数据，或导入自己的
`Cards` 数据目录；这些数据都在 `.gitignore` 里，不会也不应该被提交。

## 提交前自检

```powershell
# 1) 全仓语法编译（不产生 .pyc 入库；__pycache__ 已被忽略）
python -m compileall -q ws tools tests ws_client.py main.py gui_server.py ws_server.py

# 2) 不依赖本机数据的测试
python tests/test_smoke.py
python tests/test_jp_effect.py

# 3) 确认没有把私有文件带进暂存区
git status --short
```

- 不要提交：`llm_config.json`、`data_paths.json`、`cloudflared_url.txt`、任何凭证/日志/缓存；
  `jp_data/`、`jp_img/`、`ws_data/`、`train_data/`、`backups/`、`dist/`、`__pycache__/` 等。
- 不要提交 `_probe_*` / `_apply_*` / `_tmp_*` 这类一次性脚本；要长期保留的检查请整理进 `tests/` 并做到无数据可跳过或可运行。
- 改了 `ws/` 后如果影响 Android：运行 `python mobile/sync_engine.py --check` 查看；同步产物不入库，
  CI / 构建前运行 `python mobile/sync_engine.py` 重新生成即可。

## 改动约定

### 引擎 / 解析器 / 显示层

- **规则语义以 `docs/RULES.md` + 引擎实现为准**；与官方规则不同的地方必须在 `RULES.md` 与代码注释中写明。
- **解析器（`ws/jp_effect.py` 等）**：模板改动必须做「全池检查 + 回归」两类验证：
  - 全池幂等：重新解析后已生成 JSON 的差异只应是预期的那些卡；
  - 回归：`python tests/test_jp_effect.py` 必须打印 `JP EFFECT OK`。
  只看回归通过不够（全池可能出现新的未解析段）；只看全池幂等也不够（回归样本不在卡池里）。
- **不要为了让显示更"好看"而凭空生成产物里没有的步骤**；显示层只渲染解析产物/引擎语义。
- 新增 op / 条件时，同步更新 `docs/ENGINE_REFERENCE.md` 的说明（该文档为汇总参考，可手工维护）。
- 多文件、多处的改动引发回归时，先做单文件对照定位，再改；不要靠猜。

### AI

- AI 改动请用配对检验（`tools/ab_pair.py` / `tools/paired_test.py`）给出胜率 + 置信区间，不要只看单个种子或验证集准确率。
- 学习型权重（`ws/*.json`）若更新，请说明训练数据来源、样本量、与启发式的配对结果；不要宣称未复现的收益。
- 实验过程与负面结论记录到 `docs/ai/AI_EVALUATION.md`（可追加小节）。

### 桌面 / 移动 UI

- 资源定位用 `ws.app_path(...)`（打包后 = exe 同级目录），不要按 `__file__` 相对路径硬编码。
- 不要新增本机绝对路径默认值；数据路径应来自 `data_paths.json`、`WS_DATA_ROOT` 或环境变量。
- Kotlin / Python 之间的入口函数返回 JSON 字符串；新增入口需同步 `mobile/README.md`。

## Pull Request

- 标题简短说明改动；正文写清「为什么 / 改了什么 / 如何验证」。
- 尽量一个 PR 只做一件事；大改动拆分为可审查的小提交。
- 附上验证命令与输出摘要（CLI 文本 / 截图均可）。
- 不要提交格式化整个文件的无关 diff。

## 报告问题

- 用 GitHub Issues，附：复现步骤、期望/实际、Python 版本、数据来源（官网日文 / 本地 EN/CN）、卡号或卡组（可脱敏）。
- 规则争议请引用官方规则书或官方 FAQ 的条文。
- 安全问题请按 [SECURITY.md](SECURITY.md) 私下报告，不要公开 issue。
