# 手机端（全离线 Android App）—— M0 / M1

> 📌 **开源整理版说明**：本文件是开发过程的完整纪事（含里程碑验收、排障与开发机环境记录，文中出现的 `E:\Android` 等路径是本机示例）。部分一次性的探针 / 补丁脚本（下划线开头）未随本仓库提供；Android 端用到的 `ws/` 副本由 `python mobile/sync_engine.py` 生成，不入库。


> 目标：把 WS-Game 做成**离线可玩**的 Android App。技术栈 **Chaquopy（内嵌 CPython）+ Kotlin/Compose**，
> 引擎 `ws/` 当库跑、**零改动**；UI 全新写。
>
> **范围（用户 2026-09-27 口径）**
> * 卡池**只用 JP**：卡数据与卡图在 App 内走**官网下载**路径（`ws.jp_fetch` + `ws.jp_import.download_images`），
>   **不做 EN/CN 导入**；
> * **不含** AI 编辑 / AI 模拟控制台（那是桌面开发工具：`ws_lab.py`、`tools/llm_*`、`ai_profiles`）；
>   对战用引擎自带启发式 `ws.ai.AIController`；
> * **App 包内不携带任何卡数据/卡图**（与 `build.bat` 的既有打包政策一致）。

---

## 一、当前进度

| 阶段 | 内容 | 状态 |
|---|---|---|
| **M1** | 无头数据层 `ws/pool.py`（不 import tkinter）；桌面端四处 helper 转调同一实现 | ✅ 完成，等价性校验通过（`python _m0_pool_parity.py`） |
| **M0** | 无头入口 `mobile/headless_game.py`：JP 池 → 建卡组 → 引擎+AI 打完一局 | ✅ 桌面预演 + **真机通过**（荣耀 Magic5 Pro / Android 16：装载 **1.01s**、一局 **1.46 / 2.11 / 2.20s**、`tkinter_imported=false`） |
| **M2** | App 内「抓取系列 + 下载卡图」+ 删除/占用统计 | ✅ **真机通过**（列表 560 系列；抓新系列 198 = 23 卡+23 图 **2.6s**，池子 20778→**20801**；删除后回落 20778） |
| **M3a** | 对战界面：棋盘/手牌/操作 + **全部 24 种决策弹窗** + 日志（复用联机 `ProxyController`） | ✅ **真机通过**（出牌/结束回合/点弹窗全走通；托管 2 局 5.56/4.37s、13 种 kind、op 46 次/局；桌面 4 局 806 帧 0 stale） |
| **M3b** | 卡图显示（`BitmapFactory`+24MB LRU）、区域查看（等级/时计/休息室/回忆/高潮） | ✅ **真机通过**（手牌/舞台/弹窗/区域网格全部出图；`cache=7.4MB failed=2` 自动降级）；⚠️ 附「adb push 的图 App 读不到」的属主坑 |
| **M3c** | 逐张翻牌演出、非阻塞翻牌提示条、排序拖拽 | ✅ **真机通过**（截图证据：`翻出 2 张（已揭示 1）` + 背面「?」+「全部翻开」）；`reorder_cards` 未在真机触发到 |
| **M4** | 卡池浏览（搜索/筛选/卡图网格/卡详情）+ 卡组编辑（新建/加卡/保存/禁限检查） | ✅ **M4a / M4b 真机通过**（M4a：`THP/S130` ⇒ 396 张、60 张一屏卡图正常、详情弹窗字段齐全；M4b：自动载入 50 张/24 种 ⇒ 新建 ⇒ 加卡×3 ⇒ 保存（文件一行一卡号、属主是 App）⇒ 禁限通过 ⇒ 增减 ⇒ 载入 5 副 ⇒ 删除） |
| M5 | 打包分发（签名 APK/AAB、首启引导） | 未开始 |
| — | iOS | 另列一期（BeeWare/Briefcase） |

---

## 二、目录结构

```
mobile/
├── headless_game.py          # 无头对局（M0 验收 + Android 引擎入口），可独立跑
├── m2_download.py            # [M2] 系列抓取/卡图下载/删除/占用（无头，桌面手机通用）
├── m3_room.py                # [M3] 进程内房间 + 对局会话（复用 ws/proxy.py 的 ProxyController）
├── M3_webui_reference.md     # [M3] kind ↔ payload ↔ 响应键 对照表（写 UI 时查）
├── sync_engine.py            # 把 <repo>/ws 同步进 Android 工程（Chaquopy 只打包 .py）
├── setup_android_toolchain.ps1   # 一键装 JDK17/SDK34/adb/Gradle（免管理员，默认装到 E:/Android）
├── verify_on_device.ps1          # 一键真机验收（安装 → push 数据 → autorun → 收 logcat）
├── README.md                 # 本文件
└── android/                  # Android Studio 工程（Chaquopy + Compose）
    ├── settings.gradle.kts / build.gradle.kts / gradle.properties
    └── app/
        ├── build.gradle.kts                 # Chaquopy 17.0 + Python 3.14
        └── src/main/
            ├── AndroidManifest.xml
            ├── java/com/wsgame/mobile/MainActivity.kt   # 两个按钮 + 日志（M0 自检）
            └── python/
                ├── m0_main.py               # Kotlin 调用的入口：info() / run()
                ├── headless_game.py         # ← sync_engine.py 复制
                └── ws/                      # ← sync_engine.py 复制（引擎整包）
```

数据根在手机上＝**应用外部私有目录**：`/sdcard/Android/data/com.wsgame.mobile/files/`
（`getExternalFilesDir(null)`）。**不需要任何存储权限**，而且可以直接 `adb push` 灌数据。
App 启动时把它设进环境变量 `WS_DATA_ROOT`，`ws.app_root()`/`app_path()` 全跟着走。

---

## 三、工具链（**已装好**：`E:\Android`，免管理员）

一键脚本（幂等，装完自动写 `local.properties` 并生成 wrapper）：

```powershell
powershell -ExecutionPolicy Bypass -File mobile\setup_android_toolchain.ps1
# 换目录：-Root D:\Android    （默认 E:\Android）
```

| 组件 | 路径 | 版本 |
|---|---|---|
| JDK | `E:\Android\jdk-17` | Temurin 17.0.20.1 |
| cmdline-tools | `E:\Android\cmdline-tools\latest` | **经典版 13114758**（不要用 16111833：它把 sdkmanager 换成还在测试期的 `android` CLI，`sdk list` 会直接崩） |
| platform-tools (adb) | `E:\Android\platform-tools` | 37.0.1 |
| SDK 平台 / 构建工具 | `E:\Android\platforms\android-34`、`build-tools\34.0.0` | — |
| Gradle | `E:\Android\gradle-8.7` | 8.7（AGP 8.5.2 要求 ≥8.7） |

> 脚本消息**故意全用 ASCII**：Windows PowerShell 5.1 在没有 BOM 时按 ANSI 读 `.ps1`，中文会把脚本解析搞崩（实测踩过）。
> WSL 也**不需要**（Chaquopy 这条路免 Linux；buildozer 那条才需要）。

---

## 四、构建与运行

```powershell
# 1) 同步引擎到 Android 工程（每次改过 ws/*.py 后都要做）
python mobile\sync_engine.py
python mobile\sync_engine.py --check      # 只检查是否已同步

```powershell
# 2) 环境变量（本机工具链在 E:\Android）
$env:JAVA_HOME="E:\Android\jdk-17"; $env:ANDROID_HOME="E:\Android"; $env:ANDROID_SDK_ROOT="E:\Android"
$env:PATH="E:\Android\jdk-17\bin;E:\Android\platform-tools;$env:PATH"

# 3) 构建
cd mobile\android
E:\Android\gradle-8.7\bin\gradle.bat assembleDebug
#   产物：app\build\outputs\apk\debug\app-debug.apk（实测 43.1 MB）
```

> ⚠️ 实测坑：`gradlew.bat` 首次会去 `services.gradle.org` 拉 Gradle 发行版并**超时失败**；
> 直接用本地 `gradle.bat`（上例）等价且更稳。wrapper 已生成，网络好时也能用。

### 装到手机 + 灌数据 + 跑验收（一条命令）

```powershell
powershell -ExecutionPolicy Bypass -File mobile\verify_on_device.ps1
#   -Games 3        连跑 3 局
#   -SkipPush       数据已推过，只重跑
#   -Adb <path>     指定 adb（例如荣耀助手自带的 hdbtransport.exe）
```

它做：`adb install -r` → `adb push jp_data decks` 到 `/sdcard/Android/data/com.wsgame.mobile/files/`
→ 带 `--ez autorun true` 启动 → 收 logcat（tag `WSM0`）。手动等价命令：

```powershell
adb install -r mobile\android\app\build\outputs\apk\debug\app-debug.apk
adb push jp_data /sdcard/Android/data/com.wsgame.mobile/files/
adb push decks   /sdcard/Android/data/com.wsgame.mobile/files/
adb shell am force-stop com.wsgame.mobile     # 已在运行时 am start 只投递 intent，必须先停
adb shell am start -n com.wsgame.mobile/.MainActivity --ez autorun true --ei games 3
adb logcat -s WSM0:I
```

**灌数据（M0 用；M2 会做成 App 内下载）**：

```powershell
# 先把手机连上（adb devices 能看到设备）
adb push jp_data  /sdcard/Android/data/com.wsgame.mobile/files/    # 只放你要玩的系列 json
adb push decks    /sdcard/Android/data/com.wsgame.mobile/files/    # 至少一副 ≥40 张的 .txt
```

> 手机端**只认 JP 池**：`jp_data/*.json` 用桌面端「抓取当前系列」得到的那份即可；
> 不需要 `ws_data`（EN/CN），也不需要 `_cards_en` 相关缓存。

---

## 五、M0 验收（**真机已通过**）

### 真机实测（荣耀 Magic5 Pro / PGT-AN10，Android 16 + MagicOS 10，arm64-v8a）

| 场景 | 卡池装载 | 一局（AI vs AI） |
|---|---|---|
| 首次（刚 push 完 94 MB 数据、机热） | 4.14s | 1.43s（10 回合） |
| 紧接着第二次（机热） | 19.60s | 42.46s（11 回合）← 异常值，疑降频/IO 争用 |
| **静置 60s 后连跑 3 局** | **1.01s** | **1.46 / 2.11 / 2.20s**（11/10/14 回合） |

三条日志都为 `"tkinter_imported": false`、`"cards": 20778`、`"cards_local": 0`（JP-only 生效）、`deck_sizes: [50,50]`、无异常；
设备上 `sys.version` = **3.14.0**（Chaquopy 17 与桌面端 3.14.7 对齐）。

### 桌面预演基线（同一份代码，Windows + Python 3.14.7）

```
python mobile\headless_game.py --games 1 --seed 7
  → 卡池 20778 张（JP）｜卡组 23 副｜装载 0.6–0.7s（jp 解析缓存命中）
  → 一局：13 回合｜0.46s｜日志 657 行｜tkinter 是否被导入：否 ✓
```

⇒ 手机端约 **2–4.5×** 桌面，完全可用（M3 做 UI 时再谈渲染开销）。

### 手动验收（不用脚本）

1. App 里点「**检查数据**」→ `jp_data` / `decks` 数字正确、`ready: true`；
2. 点「**跑一局**」→ 出现 `{"ok": true, "cards": …, "games": [{"winner": …, "turns": …, "seconds": …}], "tkinter_imported": false}`；
3. 或走自动入口（见上）：`am start … --ez autorun true [--ei games N]`，结果打在 logcat tag `WSM0`。
---

## 六、M2：App 内抓取系列 + 下载卡图（**真机已通过**）

### 界面（「系列下载 (M2)」标签页）

「刷新列表」从官网拉 560 个系列 → 点一个系列选中 → 「含卡图 ✓ / 仅卡数据」切换 →「抓取选中系列」；
下方每行显示本地状态（`✔ 卡图齐全` / `△ 有数据/卡图 n/m` / `—` + json 大小），另有「删除选中」「磁盘占用」。
抓取期间每 0.7s 轮询进度（`phase/done/total/note`）显示在底部。

> **补图**：本地已有 json 但缺卡图时，再点一次「抓取」只会补**缺失**的图
> （`_download_one` 跳过已存在文件；`force=False` 只在「json 在 + 图齐全」时才跳过整个系列）。

### 无头入口（不用手点，结果打 logcat tag `WSM0`）

```powershell
adb shell am force-stop com.wsgame.mobile
adb shell am start -n com.wsgame.mobile/.MainActivity --ez m2list  true                 # 系列列表
adb shell am start -n com.wsgame.mobile/.MainActivity --ez m2fetch true --ei eid 198   # 抓系列 198
adb shell am start -n com.wsgame.mobile/.MainActivity --ez m2fetch true --ei eid 198 --ez noimages true
adb shell am start -n com.wsgame.mobile/.MainActivity --ez m2delete true --ei eid 198   # 删除
adb logcat -s WSM0:I
```

桌面同一套 API（建议先指到临时数据根）：

```powershell
python mobile\m2_download.py --list
python mobile\m2_download.py --data-root $env:TEMP\ws_m2 --fetch 559
python mobile\m2_download.py --usage ;  python mobile\m2_download.py --delete 559
```

### 真机实测（荣耀 Magic5 Pro / Android 16）

| 动作 | 结果 |
|---|---|
| 列系列（手机自己联网拉官网） | **560 个**系列（Android 上 `urllib`+TLS 正常） |
| 抓**本地没有**的系列 `198 [TD]STAR WARS` | **23 卡 + 23 图，2.59s**；`jp_img` 38→61 文件、6.0→8.8MB |
| 抓完后的卡池 | `cards: 20778 → **20801**`（+23 ✓ 新系列进池），并能正常打完一局 |
| 抓已有系列 `559`（覆盖同内容） | 38 卡+38 图 3.37s，卡池不变（符合预期） |
| 删除 `198` | 删 `198.json`+`198.unknown.jsonl`+**23 张图（2.79MB）**；卡池回落 **20778** |
| 磁盘占用 `M2USAGE` | 抓取前 `jp_data 94.1MB/290 文件`、`jp_img 6.0MB/38 文件`、`series 136`；抓 `198` 后 `jp_data 292 文件`、`jp_img 61 文件`、`series 137` |

> 说明：桌面推过去的 150 个 json **没有带卡图**（只 `adb push jp_data`），所以列表里它们显示「△ 缺图」——
> 在手机上点一次「抓取」即可只补缺失的卡图（真机验证过 559/198 两条路径）。

---

## 七、M3：对战界面（**M3a / M3b 真机已通过**）

### 架构：复用联机协议，不另造一套

引擎的每个决策都交给 controller（`ws/ai.py::AIController` 接口）。联机时
`ws/proxy.py::ProxyController` 已经把这套接口**全部**翻译成「请求 → 等回答」，主阶段还有一条 op 流。
M3 只把它的「网络房间」换成**进程内房间**：

```
引擎线程 ──ProxyController──▶ LocalRoom.request()  ──▶ state()["req"]  ──▶ Compose 弹窗
引擎线程 ◀──返回值──────────  LocalRoom.answer()   ◀── {"yes":true} …
引擎线程 ◀──op 流────────────  LocalRoom.deliver_op()◀── {"kind":"play",…}
```

好处：手机端的语义与桌面/网页端**完全一致**，且**没有改任何既有文件**。

### 文件分工

| 文件 | 作用 |
|---|---|
| `mobile/m3_room.py` | `LocalRoom`（进程内房间）+ `M3Session`（对局生命周期）+ `AutoAnswer`/`auto_step`（托管） |
| `mobile/android/.../python/m3_main.py` | Kotlin 入口：`init/info/decks/start/state/answer/op/zone/auto/quit/selftest`（全部返回 JSON 串） |
| `mobile/android/.../M3Section.kt` | 对战界面：工具栏 / 请求面板 / 双方战场 / 日志 / 底部手牌与操作 |
| `mobile/android/.../M3Req.kt` | 通用决策弹窗：把 `ProxyController` 的**每一种 kind** 都渲染成可点 UI |
| `mobile/android/.../M3Images.kt` | 卡图加载：`BitmapFactory` + `inSampleSize` 采样 + 24MB LRU（**不需要 Pillow**） |
| `mobile/M3_webui_reference.md` | kind ↔ payload ↔ 响应键 的完整对照（从 `ws/proxy.py` + `ws_client.py` 反查，写给后来者） |

### 界面布局（卡牌游戏习惯）

```
┌ 工具栏：新对局 / 我方卡组 / 对手卡组 / 托管 / 结束 ＋ 状态行（帧数 + 当前 req）
├ 请求面板（**置顶**：引擎正等这个回答，不能被滚出屏幕；卡多时内部滚动）
├ 中段（可滚动）：对手战场 → 我的战场 → 日志
└ 底部（主阶段固定）：手牌行（横滑）→ 位置选择 → 起动能力 → 结束回合
```

* 手牌每张显示 `名字 / Lv·费·力量 / 可打出|原因`，能不能出由**引擎**算好（`actions.hand[].can_play`）——
  等级颜色不足、费用不足、**高潮卡（只能在高潮阶段用）**都会如实标注。
* 舞台 5 槽（前列 0/1/2、后列 3/4），横置/攻击中/里向都有标记。

### 支持的决策（全部 24 种，任何一种都有出口）

`ask_yes_no` / `choose_cards` / `choose_option` / `choose_trait` / `reorder_cards` / `choose_open_position` /
`choose_number` / `ask_number` / `reveal_up_to` / `show_flipped`(非阻塞) / `confirm_flipped` / `damage` /
`mulligan` / `clock` / `levelup` / `discard` / `choose_encore_event` / `exchange` / `choose_order` /
`climax` / `attack` / `encore` / `counter` / `main`

要点（都是踩过的坑）：

* `choose_cards` / `reorder_cards` 回的是**服务端 nid**，不是数组下标；
* `show_flipped` 的 `seq = -1` **不需要回答**；`main` 也不回 resp（主阶段走 op 流）；
* `counter` 必须回 `{"yes":true,"hand":i}`，只回 `yes` 会让服务端自动挑加成最大的一张；
* 未知 kind 有兜底「确认（跳过）」按钮——否则引擎线程会一直等下去。

### 无头入口（不用手点，结果打 logcat tag `WSM0`）

```powershell
adb shell am force-stop com.wsgame.mobile
adb shell am start -n com.wsgame.mobile/.MainActivity --ez m3auto true --ei games 2   # 托管连打 2 局（含统计）
adb shell am start -n com.wsgame.mobile/.MainActivity --ez m3demo true               # 起一局并托管（UI 显示棋盘）
adb shell am start -n com.wsgame.mobile/.MainActivity --ez m3demo true --ez manual true  # 起局但不托管（停在你操作）
adb logcat -s WSM0:I
```

桌面同一套逻辑（等价性 / 协议自测）：

```powershell
python _m3_selftest.py --games 4        # 进程内房间跑完整对局 + 20Hz 假 UI 轮询
python _m3_diag_state.py                # 单帧状态逐层诊断（快照/请求/可操作项）
python _m3_ui_probe.py auto 20          # 真机：自动点掉请求直到我的主阶段
python _m3_ui_probe.py play             # 真机：滑动手牌找「可打出」→ 出牌
```

### 真机实测（荣耀 Magic5 Pro / Android 16 / Python 3.14.0）

| 项目 | 结果 |
|---|---|
| 卡池装载（首次） | **2.209s**（20778 张） |
| 托管连打 2 局（`m3auto`） | **5.56s / 4.37s**，13/12 回合，13 种 kind 共 **149 次**请求、op **46 次/局** |
| 界面接管已有对局 | ✅（`帧 N｜req xxx` 状态行肉眼可查） |
| 弹窗渲染 | ✅ `mulligan`（5 张手牌带 Lv/费/魂/卡号）、`confirm_flipped`、`damage`、`levelup`、`clock`、`choose_encore_event` |
| 点击回答 → 引擎推进 | ✅ 点「不换」后对方展开攻击（卡组 45→37、时计 1、休息室 4，舞台出现「初めての味 マキマ 1500/4 横 攻」） |
| **主阶段出牌** | ✅ 点「古明地こいし」→ 选位置 0 → 卡上场并**触发登场能力**（app 立刻弹出能力 1/2 选择） |
| 结束回合 op | ✅ 回合结束 → 对手回合（日志出现 `[集中] AI 翻开：…`） |
| 可用性判断 | ✅ 等级不足的卡提示「现在不能打出（等级/颜色不足）」；高潮卡提示「高潮（高潮阶段使用）」 |
| 托管 / 接管 / 对局结束 | ✅（「对局结束：AI 获胜」） |
| 桌面协议自测（4 局） | op **542 次**、轮询 **806 帧**、快照非空 **797**、`stale 0` / `异常 0` |

### M3b：卡图 + 区域查看（**真机已通过**）

* **卡图**：`M3Images`（`BitmapFactory` + `inSampleSize` 采样 + 24MB LRU）解码 `<数据根>/jp_img/<img>`。
  手牌 / 舞台槽 / 弹窗候选 / 区域网格都画卡图，**无图时画浅色占位 + 文字**（不影响对局）。
  真机实测 `cache=7.4MB failed=2`（未下载的那两张自动降级），有图处全部正常。
* **区域查看**：点资源行的「等级 / 时计 / 休息室 / 回忆 / 高潮」数字 → 弹窗按 4 列卡图网格显示该区域
  （`m3_main.zone(seat, name)`）。实测「我 · 时计区（2）」正常。

> ⚠️ **手机端数据文件的属主坑（本轮最大教训）**
> `adb push` 新建的**子目录**属主是 `shell`，而 App 在 Android 11+ 的 app-specific 目录下
> **穿不过别人建的子目录**：`File(dir, rel).isFile()` 恒为 false ⇒ 卡图永远不显示（UI 上是浅色占位），
> `chmod -R 777` 也没用（FUSE 层 `Operation not permitted`）。
> **唯一可靠做法：让 App 自己下载**（M2「抓取系列」）——App 建的目录/文件属主是它自己
> （实测 `-rw-rw---- u0_a363`），卡图立刻显示。
> 另注意 `fetch_series` **跳过已存在的图**，所以先 `rm -rf jp_img/<该系列前缀>` 再让 App 重下。
> 因此 `_push_card_images.py` 只适合准备图集/桌面用途，真机请看上面这条。

### M3c：翻牌演出 + 排序交互（**真机已通过**）

* **逐张翻牌演出**（`damage` / `confirm_flipped`）：首张前留白 **2.5s**（看得见「还没翻」），
  之后每 **0.7s** 揭示一张；未揭示的画深色背面 + 「**?**」；随时可「确认」，「全部翻开」跳过等待。
  伤害标题（红字）、`（伤害已取消）`、`★ 升级！` 都在。真机截图证据：`翻出 2 张（已揭示 1）`
  —— 左边卡图、右边背面「?」、下方「全部翻开」按钮同时可见。
* **非阻塞翻牌提示**（`FlashBar`）：`show_flipped` 这类 `seq=-1` 的消息不再被丢弃，
  在请求面板上方显示「翻牌 · 标题 · 缩略图」。真机已见。
* **排序**（`reorder_cards`）：长按一行拖动排序（行高固定，按位移算目标位），
  另有 **↑↓** 兜底（手抖也能用）+「重置」；回传的永远是**全排列 nid**（服务端要求）。

> 场景验证脚本 `_m3_verify_m3c.py`：推进对局但**在伤害弹窗处停下**并连拍截图
> （只在自家 App 位于前台时截图）。它踩过的坑：`uiautomator dump` 要 ~1.2s，
> 等 dump 完演出早放完了 —— 所以要**在 dump 之前盲拍**、并给首张留足留白。

### M3d：主界面 + 功能页导航 + 一屏棋盘（**真机已通过**）

按桌面端的结构改成「**主界面 → 功能页（各带返回）**」：

```
主界面（HomeScreen）
├─ 卡池概况（卡池张数 / 卡组数 / 卡图目录 / 装载耗时）
├─ 对战设置：我方卡组 / 对手卡组（点开列表选）→ 【🎮 开始对战】
└─ 其它功能：系列下载(M2) / 无头自检(M0) / 卡池浏览(M4) / 卡组编辑(M4)
对战页（BattleScreen，独立整屏，◀ 返回）
├─ 顶栏：◀ + 状态（**限 2 行**）+ 托管
├─ 未开局时：一张卡显示「我方 vs 对手」+【▶ 开始对局】
├─ 请求面板（置顶、限高可滚）
├─ 棋盘：对手（资源一行 + 舞台）→ 我（舞台 + 资源一行）
├─ 日志（4 行折叠，点开看全部）
└─ 底部：手牌行 + 操作行（起动能力 / 结束 / 结束回合）
```

**这不是美工改动，而是修一个真实 bug**：原来对战页和顶部 tab 挤在同一个 `Column` 里，
顶栏一行塞了 6 个中文按钮（返回/新对局/我方卡组/对手卡组/托管/结束），末尾那个
`weight(1f)` 的状态文字被挤成极窄 → **换行成几十行**，把顶栏 Row 撑到 **~320dp**，
后续的棋盘/手牌全被顶出屏幕（真机表现为「工具栏跑到屏幕中间、棋盘消失」）。

**真机结果**：竖屏一屏内同时可见「顶栏 + 请求 + 双方棋盘（各 5 槽）+ 双资源 + 日志」；
横屏（2848×1312）舞台 5 槽横排成一行、卡图更大，且**请求在横屏改用浮层**盖在棋盘上
（横屏只有 ~375dp 高，内嵌会把棋盘挤没）。

两条**布局纪律**（血的教训，写进 `M3Home.kt`/`M3Section.kt` 的注释里）：

1. **根容器必须 `Box(Modifier.fillMaxSize())`** —— 否则子页的 `fillMaxSize()` 拿不到有效约束，
   内容会被当成 wrap-content **在屏幕中间居中**（假象：主界面看着正常，只是因为它内容超长）；
2. **一行里不要塞太多中文按钮**，并给所有可能换行的 `Text` 加 `maxLines`
   —— 否则 `weight(1f)` 的文字换行会把整行撑高几百 dp。

### M3e：按桌面版改卡面与棋盘（**真机已通过**）

用户口径：① 黑色信息框几乎挡住卡图；② 卡背桌面端就有、直接用；③ 对手棋盘应与我方上下对称。

对照桌面（`mobile/desktop_board_reference.md` §1.2/§1.3）逐条改：

| 项 | 桌面做法 | 手机端改法 |
|---|---|---|
| 卡面信息 | 舞台格**不显示卡名**，只有一行 `攻N 魂N LN 费N`（数值变了才变红）；手牌更简，只 `LN 費N` | `CardFace` 压成**底部一行**（9sp、60% 黑底），卡名不再渲染；「可打出/原因」挪到**右上角小角标**不占卡面 |
| 横置 | 卡图**旋转 270°（我方）/90°（对方）** | 横置卡 `rotateDeg = 90f`；**去掉原来的灰罩**（灰罩会把小卡压暗到看不清） |
| 里向卡 | 显示卡背 `assets/cardback.png` | `CardFace(faceDown = true)` → `CardBack` |
| 翻牌未揭示 | —（桌面是逐张翻开） | `RevealGrid` 未揭示的卡显示**卡背**（替换原来的深色「?」方块） |
| 牌组区 | 画**卡背图** + `×N` | 资源行里「卡组」位置画 16×24dp 卡背 + 数字（也顺带让卡背资源必然可见、便于验证） |
| 双方棋盘 | **镜像**：对手「后排 → 前排」、我方「前排 → 后排」（面对面） | `BoardSide(reverse = true)` 给对手，行序对调 |

卡背随 APK 打包（`app/src/main/assets/cardback.png`，取自桌面同一份 `assets/cardback.png`），
并在 `mobile/sync_engine.py` 里加了资源同步（`ASSETS`），以后跑同步不会漏。

**真机验证**：对手面板上排是后列 `3/4`、下排前排 `0/1/2`，我方面板反之（面对面镜像）；
舞台格只剩一行「攻1000 魂1 L0 横」、卡图完整可见；横置卡旋转 90°；资源行的卡背缩略图正常显示。

### M3f：翻牌语义 + 请求弹窗化 + 区域画法（**真机已通过**）

用户口径（2026-09-27）：

1. **所有决策都用弹窗**（与桌面一致：桌面每个决策都是独立 `Toplevel` 窗口）；
2. **翻牌不能预告张数**：受 3 点伤害却先摆出两个卡背，很容易猜出第二张是高潮卡（伤害会被取消），
   翻牌就失去意义 ⇒ **只显示「已翻出的卡 + 末尾最多 1 张卡背」**（当前待翻的那一张）；
3. **结果要等翻完再结算**：伤害红字、「（伤害已取消）」、「★ 升级！」都是结算结果，翻牌期间**都不显示**；
4. **`reveal_up_to`（翻开至多 N 张）也要一张一张翻**（桌面 `_show_reveal_dialog`：点一次「翻开」翻一张 +
   「结束」提交已翻张数），不是先选数量再一次性全翻；
5. **勾选点整行就行**，不用只按选框。

实现：

| 项 | 做法 |
|---|---|
| 请求 | 一律 `AlertDialog`（`onDismissRequest` 留空——引擎在等，不能点外面关掉；`title = null`，`ReqPanel` 自己显示「请求：xxx」）。弹窗是浮层 ⇒ **不再挤占棋盘高度**，竖屏横屏都能保持一屏棋盘 |
| 翻牌 | `RevealGrid` 只画**已翻出的卡**，末尾按需补**一张卡背**（`revealed < total` 时）——张数无从推断 |
| 结算 | `DamageReveal` 的伤害红字/取消/升级全部包在 `if (done)` 里，`done = revealed >= total` |
| 逐张翻 | 新增 `RevealUpTo`：`翻开`（+1，上限 max）/ `结束`（回传 `{"k": 已翻张数}`），卡的显示复用同一套（已翻卡面 + 1 张卡背） |
| 勾选 | 列表整行 `clickable`，`Checkbox(onCheckedChange = null)` 变哑组件（否则选框与整行会各触发一次 = 白点） |
| 区域 | 竖屏加**区域小条**：等级/时计/休息室/回忆/高潮各显示**最上面一张卡图 + `名称N`**（桌面 §1.3 同款），点开看全部；牌组位置画卡背 + 数字。数据由 `m3_room._slim_side` 补 `*_top` 下发 |

### M3g：触发检查直接确认 + 棋盘区域/朝向按桌面（**真机已通过**）

用户口径：① **触发检查**（`confirm_flipped`）**不要摆卡背再翻**，直接列出翻出的卡 + 确认；
逐张翻只留给**伤害判定**（`damage`）；② 棋盘**各区域分布**与**卡牌在区域里的放置方向**按桌面。

#### 请求的两条不同处理

| kind | 处理 |
|---|---|
| `confirm_flipped`（触发检查） | `RevealDirect`：一次列出全部翻出的卡 + 「确认」，**不演出、不卡背** |
| `damage`（伤害判定） | `DamageReveal`：逐张翻，末尾最多 1 张卡背；伤害/取消/升级等结果翻完才显示 |
| `reveal_up_to`（翻开至多 N 张） | `RevealUpTo`：点「翻开」翻一张 + 「结束」提交已翻张数（桌面 `_show_reveal_dialog` 同款） |

#### 区域分布（`desktop_board_reference.md` §1.2 的镜像结构）

桌面：**back 行 = 高潮区 + 后排(3/4)**、**front 行 = 库存区 + 前排(0/1/2)**、**sub 行 = 等级/时计**、
side 列 = 回忆/牌组/休息室；对手面板「后排在上」、我方完全镜像。手机端照做：

```
对手（reverse=true）：资源行 → 小条(等级|时计|回忆|牌组|休息室) → [高潮 + 后列 3 4] → [库存 + 前列 0 1 2]
我   （reverse=false）：资源行 → [库存 + 前列 0 1 2] → [高潮 + 后列 3 4] → 小条(…)
```

* **库存区**画**卡背**（桌面就是卡背堆叠，不显示卡面）；**牌组区**同样画卡背 + 数字；
* **高潮/休息室/时计/回忆/等级**显示**最上面一张**（桌面只画 `cards[-1]`）+ `名称N`；
* 小条在**竖屏**显示（横屏高度不够，仍可点资源行数字开弹窗）。

#### 卡牌朝向（桌面 §1.3）

| 状态 | 桌面 | 手机端 |
|---|---|---|
| 横置 `rest` | 卡图 **我方 rotate=270 / 对方 rotate=90** | 同款（按 `reverse` 区分方向） |
| 倒置 `reverse` | 卡图 **rotate=180** | 同款 |
| 等级区的卡 | `rotate=270`（横放） | 小条里的等级区卡同款 |

真机验证：对手面板「小条 → 高潮+后列 → 库存+前列」、我方面板镜像且小条在下；
库存/牌组显示卡背、时计/休息室显示最上面一张卡图；对手的横置卡图旋转 90°。

### M3h：库存横置 + 我方信息条镜像 + 点击换位（**真机已通过**）

按桌面三处对齐（依据 `desktop_board_reference.md` §1.2/§1.3、§2 的操作表）：

1. **库存区横置**：桌面库存是卡背 `rotate=270/90` 堆叠（横躺），手机端原来是竖的 ⇒
   改成「容器按竖版尺寸、绘制时转 90°」，视觉上横躺（真机已见）。
2. **我方信息条移到最下**：桌面 `my_panel` 是 `前排+库存 → 后排+高潮 → 等级/时计 → title/stats`
   （完全镜像 `opp_panel`）⇒ 手机端把我方的资源行（标题/stats）从小条**上方**移到了**下方**，
   对手保持在上 —— 两块面板现在真正「面对面」。
3. **点场上角色换位**：桌面是「左键点己方角色 → 左键点目标格」，目标已占=交换、空位=移动。
   手机端照做：`slotTap()` 三态（待放置时空格=放牌 / 点己方角色=进入移动并黄框高亮 /
   点目标格=发 `{"kind":"move","frm":..,"to":..}`；再点自己=取消）。
   真机验证：我方角色从位置 0 移到位置 1 ✓。

> **完整差异核对表见 `mobile/mobile_vs_desktop.md`** —— 逐项列出「已一致 / 简化 / 做不到」，
> 并给了按性价比排序的待补清单（信息条补「费」与变红、指示物紫框、卡详情弹窗…）。

### 已知限制（M4 前）

1. **`reorder_cards` / `choose_order` 的真机触发未验**：这两个 kind 由特定卡效果产生（历史统计里很少出现），
   `ReorderDragList` 只通过了编译与逻辑审查，**没有在真机遇到真实请求**。
2. `choose_order`（「N 个效果按顺序执行」）仍是「按点击顺序」，没做拖拽（`titles` 与 nid 不是一回事，单独处理）。
3. 卡组选择是列表点选，没有卡组编辑（M4）。

### M4a：卡池浏览（**真机已通过**）

* 数据层 `mobile/m4_pool.py`（桌面/手机共用）：20778 张卡的内存索引（首次 0.3–1.3s，**手机上 0.08s**——
  复用 M3 已装的池）、按卡名/卡号/颜色/类型/系列/等级查询、卡详情（卡文+特征+已解析能力）、
  系列列表（550）、卡组读写（`decks/<名字>.txt`，一行一个卡号，与桌面同格式）、禁限检查（引擎 `ws.banlist`）。
* 入口 `m4_main.py` 供 Kotlin 调：`init / search / detail / resolve / series / colors / decks / load / save / delete / ban`。
* 界面 `M4Screens.kt::PoolSection`：搜索框 + 两行横向滚动筛选条 + 4 列卡图网格（每格一行 `攻N 魂N LN 費N`）
  + 「加载更多」（每页 60）+ 卡详情弹窗（点「＋ 加入卡组」可直接加进当前卡组）。
* 真机实测：主界面 →「📚 卡池浏览」→ 系列 `THP/S130` ⇒ 396 张、首屏 60 张卡图正常；
  详情弹窗字段齐全（卡名／绿｜角色／攻4000 魂1 L2 費1／特征／已解析能力 3 条）。

### M4b：卡组编辑（**真机已通过**）

* `M4Screens.kt::DeckSection`：页内切「卡组列表 ←→ 加卡（卡池搜索，点一张加一张）」，
  因为桌面「左卡池右卡组」两栏在竖屏放不下；卡组按卡号聚合成行（卡图+名字+数值+`×N`+`[－]/[＋]`）。
* 顶部卡组名 + 保存（保存时顺带跑禁限检查），按钮行：＋加卡 / 载入 / 新建 / 禁限检查 / 删除。
* 真机流程：自动载入 `1.txt`（50 张/24 种）→ 新建 → ＋加卡（点一张加一张，顶部实时「3 张（2 种）」）
  → 完成 → 保存（`decks/—.txt`，一行一个卡号、属主是 App）→ 禁限检查「通过」→ `[－]/[＋]` 增减
  → 载入 `DCT.txt`（50 张/18 种）→ 删除（设备上文件消失）。
* ⚠️ 手机上的卡图只覆盖已下载的系列（实测设备上 364 张），其余格子在卡池里是浅色占位 ——
  要用「⬇ 系列下载」下卡图，**不要用 `adb push`**（属主坑见 §七 M3b）。
* 📋 **与桌面 `DeckEditor` 的逐步核对见 `mobile_vs_desktop.md` §八**：8.1 一致项 / 8.2 缺口 18 项
  （最要紧：同名 4 张、逐张 `check_add`、50 张与 8 高潮上限、卡自带 `EffectNoteDeckRule` 都没做成闸门）/ 
  8.3 交互简化 / 8.4 手机独有（能删卡组文件，桌面没有）/ 8.5 补齐清单。

### M4c：组卡规则对齐桌面（**真机已通过**；桌面探针 24 项全绿）

按 §八 核对表补齐「桌面有、手机没有」的前四类：

* **加卡闸门**（`mobile/m4_deck.py::can_add`）：50 张 → 8 高潮 → 同名（禁限表「限制X」按表收窄；
  卡自带 `EffectNoteDeckRule` 的 `unlimited` / `max:N` / `sameplus:名`）→ 引擎逐张 `check_add`；
  被拒时给**文字原因**（桌面只响铃）。开关「禁限检查」关掉后同名按 4 张放开，可离线试组。
* **牌组状态行**：`总数 N/50  高潮 M/8  魂标 K  颜色：黄 x 绿 y` + `同名超限: …`（超限变红）。
* **一键整理**：角色(等级,卡号) → 事件 → 高潮 —— 与桌面 `_sort_deck` 同序，会写进卡组文件行序。
* **卡组区 = 固定 50 槽**（手机 6 列）：点槽移除一张、长按看详情；禁限卡描边红/橙。
* **卡池筛选补齐**：罕贵度、解析（未完全解析）、隐藏高罕贵、⟲ 一键复原；系列改用**作品组**
  （官网规则 title 归并，与桌面同口径）；格子显示禁限（禁止/限制X）与解析（✓/◐/✗）标记。
* 保存前 40 张校验（与桌面一致地拒绝，并说明原因）。

入口：`m4_main` 新增 `groups / rarities / ban_map / deck_status / can_add / sort_ids`；
`search` 加 `rarity / parse_only / hide_rare / group` 参数。
文件：`M4Pool.kt`（卡池页 + 数据层 + 详情/作品组/罕贵度弹窗）、`M4Deck.kt`（卡组页，取代旧 `M4Screens.kt`）。

**真机实测**（荣耀 Magic5 Pro / Android 16）：状态行 `总数 50/50 高潮 8/8 魂标 17 颜色：蓝2 绿1 红35 黄12`、
点槽移除 / 长按详情 / 一键整理 / 满 50 拒绝（「加不了：卡组已满 50 张」）/ 0 张拒绝保存都通过；
卡池：作品组 `BanG Dream!` ⇒ 3141 张、罕贵度 SR ⇒ 3788 张、未完全解析 ⇒ 16 张、一键复原 ⇒ 20994 张，
格子解析标记与罕贵度正常（截图 `_shots/m4i_pool_marks.png`）。
坑：Compose 列表 item 要加 `key`（否则首次点击可能触发两次，实测 50→48），已修。

**M4d 剩余四项**（载入卡组自动切主系列 / 系列别名 ✎ / 点组名跳系列 / 联网更新禁限表）——
均按桌面实现照做：`dominant_group` 取卡数最多的作品组 + `pending_group` 跨页传递；
`rename_series` 写数据根 `jp_data/series_rename.json`（显示名 = 别名 > 汉化表 > 原名，筛选仍用原名）；
详情里**组名文字本身**可点（蓝色下划线，**不加按钮**）；`update_banlist` 联网抓官网禁限表并清缓存。
**M4r 攻击宣言选择照桌面重做**：桌面是「点角色 → 弹窗（显示对位）→ 正面攻击/侧击/取消」，
**取消只回攻击者列表、不发响应**（注释 *never deadlock*）；手机端改为「先选攻击者 → 再选方式 + 取消回列表」，
与桌面同构（协议无 `facing.level`，故文案写「侧击」而非「侧击（魂-N）」）。
另：`M3Section.onAns` 原先 `runCatching` 静默吞异常、`deliver_resp` 的 `ok=false` 也无提示 ——
现在都写进界面提示（`应答未送达（seq=N）：…`），下次卡死可直接看到原因。
**M4q**：①**PayCost 真因**（用户报桌面完好）—— 复现并打 traceback 后定位到 `ws/zh_desc.py:3559`
`_pay_tokens_zh` 里 `_zone` **局部变量与模块级函数同名** ⇒ `UnboundLocalError` 被 `except` 吞掉 ⇒
回退输出 op 名；影响 **642/21357 张（3.0%）**；修法：把 line 3397/3399 的局部变量改名（4 行）。本侧不改 `ws/`。
②删掉误解产物「▸ 看该组」。③**内联图标真因是少 import**（`appendInlineContent` 在
`androidx.compose.foundation.text`），补上后 `[[key]]` 直接画成图标（真机验证）。
④中文关键字搜索按桌面 R481 顺序实现，索引落盘 `.zh_cache.json`。
**M4o**：①删掉误解产物「▸ 看该组」；②**PayCost 核对** —— 注入 `ws_client._cards_jp` 模拟桌面 GUI 后，
`zh_text_for` 与直调 `describe_card_zh` **逐字相同**，`PayCost` 是 `ws/zh_desc.py` 缺模板（非手机端差异，
要看差异先对齐数据版本）；③**内联图标真因是少 import**：`appendInlineContent` 在
`androidx.compose.foundation.text`（扩展函数），补 import 后 `[[key]]` 直接画成图标（真机验证）；
④**中文关键字搜索**（桌面 R481 顺序：卡名/卡号先比 → 没命中才比中文），索引落盘 `jp_data/.zh_cache.json`，
全池生成 9.7s 一次、之后 0.04s。
**M4n**：①**关联卡第三轮 Link 组名**（用户澄清的「组连接」）—— 桌面 `_on_nmref` 是三轮回退：卡名索引 → 子串 →
**`Link:<组名>` 索引**（组名不是卡名，前两轮必然落空）；本侧补 `m4_pool._link_index`，数据层验证
`７つのかくご` ⇒ `kind=link, n=7`。②**中文效果文本里的 `[[key]]`** 桌面画成 `static/icons/*.png` 内联图，
手机因 Compose `appendInlineContent` 在本配置解析不到，**暂用带色中文名**（触发行仍是真图片）。
③「断在 paycost」真因是**中文里残留未翻译指令名**（`PayCost`），`zh_short` 判据已扩展。
**M4m 详情页三修**：①组名右侧加「▸ 看该组」——点它回卡池按该作品组筛选（原来那行是纯文本、点了没反应）；
②**触发图标**：`sync_engine` 把桌面 `static/icons/*.png`（14 个约 72KB）打进 APK assets，
`rememberIcon()` 解成 `ImageBitmap` 画在触发行（取不到素材只显示文字，同桌面回退）；
③**中文缺段提示**：C 路线偶尔整段丢失（`CGS/WS01-P04` 原文 3 段 / 中文 2 段），`card_detail` 用能力标记数
比对得出 `zh_short`，详情页给出「⚠ 引擎译文缺段」提示并引导「显示原文」。
**M4l**：系列搜索支持**卡编号** —— `m2_download._eid_prefixes()` 由 `series_prefix_map.json` 反查
`{eid: [卡号前缀]}` 并随系列列表返回，UI 过滤加上前缀匹配（`THP` / `S130` / `BD/W47` 都能搜到系列）。
**M4k**：系列下载页加「查找系列（名字 / 编号）」输入框（561 个系列纯前端过滤，名字与 eid 都能查），
列表上方显示 `显示 N / M 个系列`。
**M4j**：①**产物真刷新** —— 重解析/重抓后新增 `reload_pool()` 清掉内存里的池（否则磁盘 json 换了、
界面还是旧产物；另注意重解析只重算 abilities，拉新官网数据要用「⟳ 重抓数据」）；
②**卡盒（set）筛选**补齐（桌面 `_set_groups` 口径：set 代号粒度、预组独立、主系列合并、官网名原样、
PR 卡盒排除、只在选系列后出现）；③`m4_main.search` 漏加 `set_key` 导致 TypeError —— 改数据层签名必须同步改入口；
④Chaquopy 兜底不再吞 traceback；⑤eid 映射缓存签名改为只认文件名（重解析后不必重建）。
**M4h 解析产物刷新**：设备上的 `jp_data/*.json` 是**下载时的解析产物缓存**，`sync_engine.py` 只同步 `.py`
⇒ 引擎更新后产物仍是旧的（实测同一系列 256 张里 **74 张不同**，如新写法 `PerTarget HasTrait` vs 旧 `HasTrait`）。
「⬇ 系列下载」页新增两个按钮：**⟳ 重解析数据**（离线，`mobile/m4_reparse.py`；真机实测 74 → 46）与
**⟳ 重抓数据**（联网重抓官网数据、不下卡图，完全对齐）。中文效果与原文共用同一套染色与关联卡跳转。
**M4g 中文效果三改**：①中文也走同一套染色（`【永】【起】`金、`［费用］`橙、`「卡名」`淡青）；
②「显示原文 / 显示中文」切换按钮（桌面 NIK-110：有中文时默认显示中文）；
③效果文本按**能力分段**渲染 —— 移植桌面 `_split_abilities`（引号深度 + 位置条件，避免把正文里的
「你使用【起】效果时」误切）。另：编译前先跑 `python mobile/sync_engine.py` 同步引擎（当前 55 文件 0 差异）。

**M4f 三条反馈的修复**：

1. **弹窗文字看不见** —— `MainActivity.kt` 原是 `MaterialTheme { }` 空参数（Material3 **浅色**主题），
   AlertDialog 白底；M4e 提亮文字后成了白底白字。改为 `MaterialTheme(colorScheme = darkColorScheme())`，
   对话框/输入框/下拉一并转暗色。
2. **效果字太浅** —— 详情里效果原文/代码视图 `#C6CCD8` → `#EDEFF3`。
3. **中文翻译（C 路线）** —— `ws.zh_text.zh_text_for()` 在手机端整体返回 None（A 路线要 EN/CN 池，
   且内部 `_jp_pool()` 无 GUI 时取不到卡）；改为在 `m4_pool.card_detail` 里直接调
   `ws.zh_desc.describe_card_zh(card)`。抽样 400 张覆盖率 **0 → 395 张（98.75%）**，详情里新增
   「中文效果（引擎语义）」段。

**M4e 配色修复**（用户反馈「太黑了看不清」）：原来在深色底上用了浅色主题的深灰字（`#333333`/`#555555`/
`#666666`），批量提亮为暗底浅字（正文 `#E8E8EA`、次要 `#B0B8C4`、弱化 `#9AA0AD`、主题蓝 `#8AB4F8`、
成功 `#7DD87D`、失败 `#FF6B6B`），并把整页底色统一为桌面同款 `#1A1D24`；`M3*` 对战页一并修。
共 7 个文件 / 53 处（脚本 `mobile/_m4_palette.py`，可重跑）。

---

## 八、荣耀/华为手机连 adb（HDB）—— 实测记录

> 荣耀 Magic5 Pro（MagicOS 10 / Android 16）实测踩坑与结论，后来者照抄。

1. 开发者选项里要开 **USB 调试**，并打开「**允许 Honor Suite 通过 HDB 连接设备**」
   （荣耀助手连接向导的原文；旧版叫「允许 HiSuite 通过 HDB 连接」）。
   **把它关掉 = 手机一个调试接口都不暴露**（只剩 MTP + U 盘，两家的 adb 都看不到设备）。
2. 通知栏下拉 →「**USB 设置**」→ 选**传输文件**。
3. **装荣耀手机助手（HonorSuite 11.0.0.736）**后：`HDB Interface` 从 Error(28) 变 OK，
   并额外出现标准的 **`Android Composite ADB Interface`** ⇒ 此时 **Google platform-tools adb** 直接可用
   （手机上点一次「允许 USB 调试」授权：`adb devices -l` → `device … transport_id:1`）。
4. 荣耀助手自带的 `hwtools\hdbtransport.exe` **本身就是华为版 adb**（`Android Debug Bridge version 1.0.38`，
   内部路径 `hwusb/hdb/adb_client.cpp`），可直接 `devices/install/push/logcat`，是没有标准接口时的备胎；
   但它状态脆（实测报 `protocol fault (status 48 44 42 20?!)`＝对端回 `HDB `），且**与 Google adb 抢 5037 端口**
   —— 用 `-Adb <path>` 指定它时，先别让 Google adb 起服务端。**结论：优先 Google adb + 标准 ADB 接口。**
5. 荣耀/华为**没有**标准 Android 的「无线调试」选项（社区确认），`adb tcpip` 也仍需先有一次 USB adb。

---

## 九、已知注意点 / 待验证

1. **Python 版本已不是假设**：Chaquopy **17.0** 支持 3.10–3.14，本工程 `version = "3.14"`，
   真机实测 `sys.version` = **3.14.0**（与桌面 3.14.7 对齐）；`_m0_syntax_check.py` 仍按 3.13 语法兜底检查。
2. **Chaquopy DSL**：不同版本的 `chaquopy { }` 块写法略有差异；要调的就是 `version` 与 `pip { }` 两处。
3. **ABI**：默认 `arm64-v8a`（真机）+ `x86_64`（模拟器）。只发真机可删一个以减小包体。
4. **卡图解码**：桌面端用 Windows GDI+（`ws/gdi_image.py`），手机端**不参与**——图片由 UI 层解码。
   M3a **没有**加 Pillow（实测不需要）：卡图就是标准 PNG/JPG，Kotlin 侧 `BitmapFactory` 直接解码
   `jp_img/<img>` 即可（`img` 字段已随投影下发，M3b 落地）。
5. **App 包体**：只含引擎源码 + CPython 运行时（无卡数据/卡图）⇒ 预计几十 MB 量级。
6. **不含**的桌面功能（明确排除）：AI 编辑、AI 模拟控制台、EN/CN 一键导入、联机服务器内置。
7. **中文文案层（M3a 实测：未触发，M4 再说）**：M3a 界面显示的是**卡面日文原名**（投影自带）＋硬编码的
   中文 UI 文案，全程没有 import `ws/zh_text.py` / `ws/zh_desc.py`（那两个仍带 tkinter 依赖）。
   M4 卡池浏览若要中文卡面描述，再给 Chaquopy 加 `pip { install("zhconv") }` 并解决 `import ws_client` 依赖。

---

## 十、相关脚本（仓库根）

| 脚本 | 作用 |
|---|---|
| `mobile/setup_android_toolchain.ps1` | 一键装工具链（JDK17/SDK34/adb/Gradle，免管理员；幂等） |
| `mobile/verify_on_device.ps1` | 一键真机验收（安装→push 数据→autorun→收 `WSM0` logcat；`-Adb` 可换 adb） |
| `mobile/headless_game.py` | 无头对战（桌面/手机通用入口；`--local` 才加载 EN/CN） |
| `_m0_pool_parity.py` | 无头卡池 vs 桌面卡池**等价性**校验（M1 验收：三份池张数/卡组/抽样 200 张指纹/四处 helper） |
| `mobile/m2_download.py` | M2 抓取层（列系列/抓系列+卡图/删系列/磁盘占用；手机端 `m2_main.py` 直接复用它） |
| `mobile/m3_room.py` | M3 进程内房间 `LocalRoom` + `M3Session`（复用 `ws/proxy.py::ProxyController`，桌面手机同一份） |
| `_m3_selftest.py` | M3 协议自测：进程内房间跑完整对局 + 20Hz 假 UI 轮询（验 kind 覆盖 / 快照非空 / 无 stale） |
| `_m3_diag_state.py` | M3 单帧状态逐层诊断（投影 / 请求 / 可操作项；定位「UI 全 0」那类问题） |
| `_m3_ui_probe.py` | M3 **真机 UI 探针**：uiautomator dump 取 Compose 语义树，按文本点按钮（`texts`/`tap`/`auto`/`play`） |
| `_m3_verify_m3c.py` | M3c **演出验证**：推进对局到伤害弹窗就停下、连拍截图（只在自家 App 前台时截图） |
| `_m0_syntax_check.py` | 用 `ast` 按 **Python 3.13** 语法检查整个 `ws/` 包 + 列出三方依赖（Chaquopy 兼容性） |
| `_diag_m1_dup_source.py` | 同一卡号在多个 `CardData.txt` 里的解析对比（定位 EN 缓存问题时用） |
| `_diag_m1_en_cache.py` | EN/CN 缓存签名 / 分片索引自检 |
| `_diag_m1_star_ops.py` | 统计池里残留的 `*Xxx` 原始 token（未实现 op）影响面 |
| `_diag_m1_parity_diff.py` | 两张卡逐字段 diff（parity 失败时定位到具体字段） |
