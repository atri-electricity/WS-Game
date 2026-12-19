# AI 策略配置（ai_profiles/）

桌面客户端「AI 编辑」与 `ws/ai_profile.py` 读写的 INI 风格文本。对局时按卡组名自动加载对应配置
（`ai_profiles/<卡组名>.txt`），也可以用 `profile:<名称>` 在 `tools/selfplay.py` 等工具中指定。

## 文件示例

```ini
[meta]
name = 我的卡组 AI
deck = 我的卡组.txt
inherit = _base

[card GFL/SZ11-002]
play = 100
attack = 80
keep = 90

[level 0]
strategy = 前期铺低级联动人

[phase main]
strategy = 主阶段优先出集中

[combo 0]
cards = 某卡名A、某卡名B

[clock]
strategy = 手牌多时放时计补牌
```

- `[card <卡号>]`：优先级 0–100（50 = 默认中性）。常见键：`play` / `attack` / `keep` / `back` / `front` /
  `center` / `act` / `clock` / `encore`。
- `[level N]`（0–3）/ `[phase <阶段>]` / `[battle <步骤>]`：策略文本（部分由 `ws/ai_params.py` 解析为可执行参数）。
- `[combo N]`：`cards = 卡名A、卡名B`；组合角色在场且对应潮可用时 AI 会考虑开潮。
- `[rule 名字]`：通用卡规则（按卡属性而不是卡 ID）；详见示例文件 `_base.txt` 开头注释。
- `[battle declaration]` / `[battle order]`：攻击宣言 / 攻击顺序的卡号偏好。
- `[meta] inherit = _base`：继承基础层后的差异配置。

## 仓库自带的示例

| 文件 | 说明 |
|---|---|
| `_base.txt` | 通用基础层示例：用 `[rule ...]` 按卡属性设定优先级与可调参数（所有卡组可继承） |
| `8风少钱.txt` | 卡组级配置示例（配合 `decks/8风少钱.txt`） |

用户保存 / 微调的配置都属于本地数据：`.gitignore` 不包含本目录，但请勿提交包含个人笔记的配置。
