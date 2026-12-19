# 测试

本仓库只保留**不依赖本机数据**的测试，CI 与克隆后无需任何卡牌数据即可运行：

```powershell
python tests/test_smoke.py      # 导入 + 无头卡池 + 卡组解析 + 合成卡 AI 自对弈
python tests/test_jp_effect.py  # 日文效果解析回归（硬编码日文样例，约 700 段）
```

| 文件 | 依赖 | 说明 |
|---|---|---|
| `test_smoke.py` | 仅标准库 + tkinter | 导入 `ws/` 全部模块；空数据下 `pool.load` / `CardImageIndex`；卡组文件解析；用 50 张手写合成的 0 级角色跑完一局确定性 AI 自对弈 |
| `test_jp_effect.py` | 仅标准库 | 调用 `ws.jp_effect.parse_jp_abilities` 解析硬编码日文文本并打印能力树；末尾输出 `JP EFFECT OK` 即通过 |

CI：`.github/workflows/ci.yml` 在 `windows-latest` 上使用 Python 3.12 / 3.14，执行全仓 `compileall` 与以上测试。

原开发工作区约有 140 个 `test_*.py` 与大量 `_probe_*` 回归探针（规则场景、GUI 像素冒烟、特定卡号的对局复现等），
它们硬编码了开发机 `E:\Weiss Schwarz\...` 的卡池 / 宏库 / 卡组路径，没有纳入本仓库。
这些测试仍是有价值的验证资产；若你要贡献的改动涉及具体卡号或规则，建议在 issue/PR 中附上最小化复现脚本或合成卡用例。
