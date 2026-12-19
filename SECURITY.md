# 安全策略（Security）

## 报告漏洞

如果发现会影响用户的安全问题（例如联机服务器可被未授权操纵、任意文件读取、凭据泄露等），
请**不要**在公开 issue 中披露细节，优先使用 GitHub 仓库的 **Security → Report a vulnerability**
（私密漏洞报告），或在仓库主页找到维护者联系方式私下告知。

请包含：影响范围、复现步骤（最小化 PoC）、受影响版本/提交、可能的修复建议。

## 凭证与敏感文件

本项目按以下约定避免把密钥带进 Git：

- `llm_config.json`（含 DeepSeek API Key）、`*.credentials*`、`.env`、`data_paths.json`（本机路径）、
  `cloudflared_url.txt`（临时隧道地址）都在 `.gitignore` 中。
- LLM 相关代码只从 **显式参数 / 环境变量（`DEEPSEEK_API_KEY`、`WS_LLM_API_KEY`）/ 本地 `llm_config.json`** 取 key。
- 本仓库不包含 `cloudflared.exe` 等第三方二进制。
- `tools/llm_gui.py`、`tools/llm_settings.py` 写入的配置在项目根，若你 fork 后修改了忽略规则，请确认它仍被忽略。

**如果你误提交了密钥**：立刻到服务商处吊销 / 轮换该 key（只删除提交不够，历史中仍可恢复），
再清理历史（例如 `git filter-repo`）。同时也请检查 CI 日志 / 截图中是否包含 key。

## 联机提示

- `ws_server.py --host 0.0.0.0` 或 `--host ::` 会监听非本机网卡；请只在可信网络或做好防火墙/访问控制时使用。
- `--tunnel` 使用第三方 `cloudflared` quick tunnel，需要你自行安装并在本机运行；不要把带有私密房间号的地址公开。
- 服务器对局由服务器数据决定；不要连接来源不明的公共服务器。
- 本项目没有内置账号系统 / 匹配大厅 / 反作弊；不要把它当作官方对战平台使用。

## 第三方数据与抓取

- 抓取功能只访问公开的官网页面 / JSON（`ws-tcg.com` 等），受官网可用性影响；请合理设置抓取频率，不要滥用。
- 本仓库不包含也不托管任何卡牌数据 / 卡图。
