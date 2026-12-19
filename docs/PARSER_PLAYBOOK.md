# 解析器模板补充 Playbook

> 适用场景：**新卡盒接入后**，把「解析不出的段」补成模板（必要时新增 engine op）。
> 本文件总结自 2026-09-13 会话的实战，所有命令与判据都实测过。**下次新卡一到，按本文件照跑即可。**

---

## 0. 心智模型（先读这段，能避免 80% 的弯路）

### 解析链路

```
parse_jp_card(text)                       → (abilities, backup, unk)
  └ _split_ability_segments(text)         # 按【永】【自】【起】【カウンター】切段
      └ parse_jp_ability(seg)             # ★只接受「单段」！剥标记 → 条件剥离 → trigger 提取
          └ _parse_effect_core(rest)      # ★模板表面对的就是这个 rest
              └ while rest: 每轮 strip("、。，, \t") + 剥引导词 + 扫模板表
```

**模板表看到的是 `rest`，不是段原文。** 进入 core 前已被剥掉：能力头 `【自】/【永】/【起】`、
`_CONDITION_PHRASES` 命中的条件短语、trigger 触发句、句尾 `。`。**所以用段原文写的模板永远匹配不上。**

### 匹配规则（决定新模板放哪、怎么写）

每轮扫全表取**最早开始**的匹配；同起点取**更长**的；完全相同取**先遇到**的（表内索引小者）。
⇒ **插在表末尾 ≠ 优先级低**：只要从位置 0 开始匹配，就能赢过那些从中间才匹配的模板。

### 「缺模板」之外的失败点

core 里还有若干**不经过模板循环**就 `return None` 的地方：`［…］` 费用分支、`_KNOWN_UNMAPPED_CONDITIONS`
拦截、`_parse_multiple_choice`、X 定义、`m_rep` 等。**命中这些的话，加模板毫无用处**——先用第 2 步定位。

---

## 1. 体检：找出**口径正确**的缺口

```powershell
# ① 先确认全池一致（起点干净）
python -u _fix_stale_json.py --dry        # 注意是 --dry！见陷阱 ①
python -u test_jp_effect.py               # 期望 JP EFFECT OK
python -u _check_all.py                   # 期望 9 项全 PASS

# ② 看当前有哪些「未匹配的 rest」（模板表真正看到的文本）
python -u _af2_rests.py --json-file 259   # 换成你的新卡盒号（259 是已知有缺口的样例）
#    ⚠ 输出含 **pre_loop** 与 **final** 两类记录：
#      · pre_loop = 每个能力块**进入模板循环前**的完整 body（**含解析成功的块**，因此条数偏多）
#      · final    = 最终失败时被前面几轮削过的**碎片**（如 `そうでないなら`），无语义
#    ⇒ **别直接把它的输出当目标列表**。要「确实失败的能力块 + 完整句」，用：
#      `python -c "import sys;sys.path.insert(0,'.');import _llm_autofix_prod as P;print(len(P.collect_targets()))"`
#      （`collect_targets()` 已实现正确过滤：pre_loop 与 final 按 seg 配对 + 该卡 unk 非空）

# ③ 看有哪些卡整卡解析不出东西
python -u _survey_cards.py                # 输出「有未知段的卡」「完全无 ability 的卡」
```

**判据**

- **有未知段的卡**（`unk` 非空）＝ 真缺口 ⇒ 进入第 2 步
- **完全无 ability 的卡** ＝ **多半是正常的**！必须排除：
  - text 是占位符 `-`/`－` ⇒ 无效果卡，正常
  - 含「助太刀」且 json 有 `backup` ⇒ 效果走 `backup` 字段（如 `[2000,1,1]`），**正常**
  - 只有剩下的才是真缺口（用 `_sample_unparsed.py` 过滤）

---

## 2. 定位：缺口属于哪一类

```powershell
python -u _diag_strip.py   --json-file 259   # 条件剥离是否切断了组合模板（对照实验）
python -u _diag_forms.py                     # 形态实验：《特征》↔「卡名」↔ 有无「のキャラ」
python -u _diag_cost.py                      # 费用型段：四个失败点定位（前缀/无］/费用/内层）
python -u _cost_inner_dump.py                # 费用型段的内层全文
python -u _af2_diag.py     --json-file 259   # 归类：条件未映射型 vs 缺模板型
```

**结论怎么用**

| 定位结果 | 处理方向 |
|---|---|
| 「缺模板型」 | **进入第 3 步**（写模板） |
| 条件未映射（命中 `_KNOWN_UNMAPPED_CONDITIONS`）| 加模板**无效**，要改条件映射表 |
| 费用分支前缀阻断（如 `集中［…］`、`加速［…］`）| `rest` 不以 `［` 开头 ⇒ 费用分支不触发；需先解决前缀 |
| 费用块 `_cost_to_tokens` 返回 None | 要扩 `_cost_to_tokens`，不是加模板 |
| **内层**失败（费用 OK）| 对**内层文本**写模板（不是整段） |

---

## 3. 试装：**先量化收益，再决定写不写文件**

这是本 Playbook 最重要的一步：**不写任何文件就能知道"这条模板能修几段"**。

编辑 `_af2_try_templates.py` 里的 `NEW_TEMPLATES`（每条是 `(名字, regex 字符串, lambda)`），然后：

```powershell
python -u _af2_try_templates.py
```

它会把候选模板 append 到内存中的模板表 + `clear` 桶缓存，重测**全池**未知段，输出：

```
试装前可解析的未知段：0（应为 0）
试装后新增可解析未知段：N 条 ｜ 涉及卡 M 张
```

- **`N > 0` 才值得落盘**；`N == 0` 说明模板无效（别白写文件）
- 试装是**内存操作**，不会污染模板表

**写模板的硬性要求**（否则运行时静默失效或报错）：

1. **regex 必须与 `rest` 逐字符对应**（不是段原文）
2. **不要以 `。` 结尾**（core 每轮已 `strip` 掉句尾句号）
3. **需要 children 的 op 必须带 children**：`If`/`IfThatCard`/`RepeatEveryN`/`PayCost`/`Question`…
4. **需要 `ctx.targets` 的 op 之前必须先建立目标**：`NarrowTargets`/`ChooseCharacterFromTargets`/`GainTrait`…
   之前要有 `TargetCharacters`（或 `TargetOpponentCharacters`/检索类）
5. `RepeatEveryN` 的 `args[0]` 必须是**数字**，特征串放 `args[1:]` 且**不带** `HasTrait ` 前缀
6. `GainTrait` 只能给**特征**，不能给 `【起】` 等能力标记
7. lambda 只能用模块级名字：`Step` / `re` / `int` / `str` / `tight`
   （**不要引用外部 helper**，模板表的 lambda 是独立作用域 → 会 `NameError`）

---

## 4. 落盘

复制 `_add_two_templates.py` 的形状，写一个 `_add_XXX.py`，要求：

- **精确字符串替换**（`count(OLD) == 1` 才动手）
- **幂等**（已写入则跳过）
- **编译 + 导入双检查**，失败**自动回滚**
- 插到 `_EFFECT_TEMPLATES` **表末尾**：先定位定义行（`_EFFECT_TEMPLATES = [`），再找**它自己的**收尾 `]`
  （**不要**取"第一个以 `]` 开头的行"——那是别的列表，见陷阱 ③）

新增 engine op 时同理（参考 `_add_backrow_op.py`）：**纯新增分支**，不改已有逻辑；
新 op 用 `p.back_chars()` / `p.all_stage_chars()` 等既有 API。

---

## 5. 四项门禁（缺一不可）

```powershell
python -u _verify_af2_apply.py            # ① 全池对比：未知段须减少、退化 0、无 <EXC>
python -u _fix_stale_json.py              # ② 写回 json 快照（不带参数 = 写回）
python -u _fix_stale_json.py --dry        #    再确认 0/0（幂等）
python -u test_jp_effect.py               # ③ 期望 JP EFFECT OK
python -u _check_all.py                   # ④ 期望 9 项全 PASS
```

**① 的判据**：`退化 0 ｜ 新增未知卡 0 ｜ 无 <EXC>`，且未知段总数下降。
**注意**：`_verify_af2_apply.py` 的 `BACKUP` 常量要指向**本次改动前**的 `jp_effect.py` 备份。

### 语义闸门（与门禁并行，专治"能解析但语义错"）

```powershell
python -u _af2_semantic_check.py          # 对候选模板跑全部规则
python -u _check_new_two.py               # 打印新模板产出的**真实步骤**
```

`_af2_semantic_check` 的四条规则（都可 `import` 复用）：

| 函数 | 查什么 |
|---|---|
| `issues_of(steps)` | 空壳（需 children 却无）／缺前置（需 ctx.targets 而无建立步骤）／参数误用 |
| `op_keyword_issues(lam, target)` | lambda 里的 op 必须被**目标文本**支撑（`RestSelf`⇒「レスト」、`GainSoul`⇒「ソウル」…）⇒ 抓"候选残留的多余步骤" |
| `group_coverage_issues(lam, detail)` | 目标里每个 `《…》`/`「…」` 形态都必须被 lambda 引用 ⇒ 抓"漏用形态" |
| `cond_residue_issues(lam, target)` | lambda 里的条件关键字（`CardLevel`/`BackRow`/`rest`…）必须被目标支撑 ⇒ 抓"残留条件" |

> **铁律：「能解析」≠「语义正确」。** 试装通过只说明段不再报 unknown，不说明步骤对。
> 空壳模板（什么都不做）和错误模板（多横置一次自己、多一个错误条件）都会"试装通过"。

---

## 6. 陷阱清单（全是本会话真实踩过的）

| # | 陷阱 | 正解 |
|---|---|---|
| ① | `_fix_stale_json.py` 的参数是 **`--dry`**，不是 `--dry-run`（`'--dry' in sys.argv` 是列表成员检查） | 想看差异传 `--dry`；已改为兼容 `--dry-run`/`-n`，但**习惯用 `--dry`** |
| ② | `_UNMATCHED_LOG` 的 **`final`** 记录是被前面几轮模板削过的**碎片**（如 `そうでないなら`、`相手は。そうしたら、相手は`），没有可配模板的语义 | 用 **`stage == "pre_loop"`**（进入循环前的完整 body），并用 `final` 的 `seg` 配对筛出"确实失败的块" |
| ③ | 找 `_EFFECT_TEMPLATES` 的收尾 `]` 时，取"第一个以 `]` 开头的行"会抓到**别的列表**（`_KNOWN_UNMAPPED_CONDITIONS` 等）⇒ 模板**根本没进表**，而且闸门对空集恒真 ⇒ 假通过 | 先定位 `_EFFECT_TEMPLATES = [` 的定义行，再找**它自己的** `]` |
| ④ | 验证单段解析时把**整卡文本**喂给 `parse_jp_ability`（它只接受单段）⇒ 必然失败 ⇒ 误判"模板无效" | 核查解析状态一律用 **`parse_jp_card(整卡text)`**；只在明确要测单段时用 `parse_jp_ability(段)` |
| ⑤ | `abilities` 为空就当成缺口 | 先排除：text 是 `-` 占位符（无效果卡）、含「助太刀」且 json 有 `backup`（效果走 backup 字段） |
| ⑥ | 模板 lambda 引用外部 helper（如自定义 `_traits`） | 模板表 lambda 是独立作用域，只能用 `Step`/`re`/`int`/`str`/`tight`；helper 要么内联、要么补进 `jp_effect.py` |
| ⑦ | 以为"插在表末尾 = 最低优先级" | 实际是 **earliest start wins**：从位置 0 匹配就能赢 |
| ⑧ | 正则可选组写错：把"可选 `のキャラ`"写成 `の?キャラ?`（只让 `の`/`ラ` 可选，`キャ` 仍必需） | 整个短语可选要写 `(?:の?キャラ)?` |
| ⑨ | 用 `--dry-run` 当过闸门、或在同一轮里既写回又对比 | 写回会改变基线；**先备份、再写回、再确认 0/0** |
| ⑩ | `_backfill_x_defs` 的 `_uses_x` 只做**精确成员**判断（`"X" in args`）⇒ X 藏在 filter／条件串里（`'Compare ThatCardsLevel X OrLess'`）时判不出「这一步用了 X」⇒ **定义句已被模板吞掉却没回填**，产物带着未定义的 X 去比较（X=0：「Ｘが3以上なら」恒假、「レベルＸ以下」恒真）—— 典型「能解析但语义错」 | 判据看产物：出现 `Compare … X …` 却全树无 `SetXValue`。修法见 `_backfill_x_defs._uses_x`（JP364 放宽为「args 串里出现**独立 X token**」，全池命中 25 处）；改动前先跑 `_scan_x_backfill.py` 量化影响面 |
| ⑪ | **验证脚本自己没被验证**：`_dump_pool_products.py` 的序列化白名单原**漏了 `body`** ⇒ 「产物级零影响验证：变化 0」实际只覆盖能力级（`kind`/`trigger`/`text`/`cost`），**step 树从未进入比对**（JP355–JP363 的「变化 0」都要按此收窄；JP364 已补全字段） | dump 报「变化 0」而预期有变化时，先用 `_chk_x_pair.py` 打印两份 dump 里目标卡的 **op 序列**，确认两次真的跑了不同版本；任何「零影响」结论都要注明字段覆盖面 |
| ⑫ | 在 `ws/effects.py` 的 `_eval` 内用 **`_nm`** 当局部变量名 ⇒ 遮蔽模块级函数 `_nm()` ⇒ 同函数其它分支在赋值前调用即 `UnboundLocalError`（JP362 的 `NamedCharInFrontAndBack` 分支曾因此让 `Climax <名>` 分支崩，回归集长期红一项） | 该函数内一律改用 `_nm_want`／`_nmx` 等别名（`effects.py:8680` 早有同款警告）；门禁静态项 **⑩ 局部变量未赋值** 抓的就是它 |
| ⑬ | `abilities.py::_apply_cont_body` 的「逐目标条件」白名单**不含 `InLocation`** ⇒ 先按**源卡**求值：源卡满足即 `sub = list(fixed)`（**全体**生效）⇒「他のあなたの**後列**のキャラすべてに…」在源卡位于后排时退化成「全体光环」（JP365：`ANM/W138-021`／`PJS/S125-098`／`SFN/S136-059`） | **舞台位置类** `InLocation`（backstage/frontstage/centerstage）必须逐目标；`InLocation memory/clock/hand…` 是**源卡**位置条件（源卡在回忆区时对全体生效）⇒ 只按 zone 区分，别一刀切。判据：产物里同一形态既是「目标筛选」又是「源卡条件」，**只能靠原文**区分（`_scan_cont_loc.py` 扫描影响面） |
| ⑭ | **`GainPower` 在 `ctx.targets` 为空时会回落到 `ctx.source`**（＝该能力的持有者）⇒ 任何「先算落点、再执行数值 step」的新路径，落点为空的场景会把加成加到**持有者自己**身上（JP365 応援授予实测：本应 `C0=500`，实际 `C0=1000 / C1=500`） | 落点为空时 **`break`**（不执行 children）；**不要动 `GainPower` 的通用 fallback** —— 那是 `GiveSelf` 系「给自己加」赖以生效的机制。定位手法：减法实验（去掉某个角色看数值是否变化）＋ monkey-patch 包 `_apply_cont_body` 打印每层 `fixed`/`body`（`_dbg_jp365b.py`） |
| ⑮ | `GainAbility ["…"]` 若要**常驻**生效（而非等事件），必须登记在 `refresh_continuous` 的 `_cont_grant_triggers` 里；否则它被当**触发型**等一个不存在的事件 ⇒ **静默死代码**（JP365：`GiveAssist`＝応援の付与，全池 4 处从未生效）。同理，解析器里**提前 `return ab`** 的分支必须显式设 `ab.trigger`（函数尾部的 `ab.trigger = trig` 不会执行 —— `m_as` 分支因此产出 `trigger=''`） | 新增「赋予某能力」形态时，先 `grep _cont_grant_triggers` 确认落点；产出后用 `_scan_cont_loc.py` 式扫描确认全池命中数与预期一致 |
| ⑯ | **`Other` 条件限定 `t.owner is p`**（`effects.py` 的 `_eval`：`t is not ctx.source and t.zone == "stage" and t.owner is p`）⇒ 只能表达「**己方**其他角色」。想表达「**双方**的其他角色」（如 `他のキャラすべてに、《X》を与える`）时，在体里包 `If [Other]` 会把**对手角色误排除**（JP366 `ANM/W138-017` 实测：探针端到端抓到） | 让**新 trigger 的 targets 层**排除源卡（如 `GiveEveryone`：`targets = 己方舞台 + 对手舞台，if c is not src`），体里就不要再包 `If Other`；渲染侧见到 `If [Other]` 一律读作「己方其他角色」 |
| ⑰ | **否定条件的求值口径**：`_eval` 支持 `Not <cond>` 前缀（且传递 `that=`），但把 `Not` 笼统纳入「逐目标白名单」会改变**源级**否定的语义 —— 全池 cont 群体里另有 **50 处** `Not MyNameContainsCount`／`Not OtherStageContainsName`／`Not MarkersUnderThis`／`Not PlayedThisTurnName` 等**源级**否定（JP366 `_scan_cont_not.py` 实测） | 只把「**内层**属于逐目标白名单」的否定（`Not NameContains`／`Not HasTrait`／`Not Other` …）当目标筛选；新增任何白名单条目**先扫描全池命中的形态**（`_scan_cont_not.py`／`_scan_cont_loc.py`）再改 |
| ⑱ | 核心层/包装层的**引导词循环**在模板匹配**之前**就剥掉前缀（`^あなたは`／`^コストを払ってよい。?`／`^(そうしたら|そうした場合|そうしたなら)`，见 `_parse_effect_core` 的消费循环）⇒ 「…てよい。そうしたら、X」型模板**把引导语写进正则就永远匹配不到**（JP374 首版「追加の1ターンを得る」即因此静默失效，靠探针才抓到） | 模板只写**引导词之后**的残句（如 `追加の1ターンを得る。?$`）；段首 `［费用］` 由核心层的 `［` 分支用 `_cost_to_tokens` 转 `PayCost` 包裹（args 口径与池内一致）。判据：`_TEMPLATE_TRACE` 为空但返回非 None ⇒ 该段被**特例/引导词**吃掉，压根没进模板表 |
| ⑲ | `_parse_effect_core` 里用 `_rs`（search）**从句子中段起步**的整段特例会**丢弃段首**：`m_rep`（`次の行動をN回行う『…』`）把前缀「山札の上から1枚までを、ストック置場に置き、」整段扔掉（JP374 `-002` 实测：`Repeat` 里没有 `DeckTopToStockUpTo`）；同族既有记录见 `m_rep3` 的注释「このカードを思い出にし、」 | 新形态若「**段首动作** ＋ 『…』重复」并存，必须在 `m_rep` **之前**加整段特例（照抄 `m_rep3`／`m_rep_stk` 的写法，并保留 `$` 锚定 ⇒ 不误吃带后续句的卡） |
| ⑳ | 「零影响验证」有**覆盖边界**：Step 的**实例属性**（`_until_opp_ttl`、`_lost_names` 等）不在 `_dump_pool_products.py::ser()` 白名单里 ⇒ dump diff **看不到**这类修复（JP374 的 `-093` 期限修复在含 565 池的 3 处变化里完全不可见） | 属性类修复一律由 probe 断言覆盖，并设**判别性对照**（JP374 B 节：有期限句 ⇒ `ttl=2`；无期限句的「そのターン中、次の能力を得る」⇒ 必须保持 `None`） |
| ㉑ | 扫描器口径：按**整卡** `text` 预筛后再遍历**全部** ability ⇒ 同卡里别的能力（如「そのターン中、次の能力を得る」）被误报成缺口（JP374 `AGS/W108-P05` 实测：能力 1 被算入） | 判定必须用 **ability 自身**的 `a.text`；改口径后**要用同口径重测改前基线**（`_scan_ttl_gap_baseline.py` 还原备份跑一遍），否则「改前 446 → 改后 311」这类对比是口径混用（JP374 修正后真实为 **393 → 258**） |
| ㉒ | **追加回合（`ExtraTurn`）不是回合切换**：`play_turn` 尾部的回合清理若无条件 `_cleanup_turn_extra(ci, decrement=True)`，同一玩家的追加回合结束会把『次の相手のターンの終わりまで』（`_until_opp_ttl`）**提前一整个对方回合**吃掉（JP375 实测：授予回合 `2→1`、追加回合 `1→0` ⇒ 对方回合里限制已失效）。判据：`turn_player` 未变而清理照跑（`_dbg_jp374f.py` monkey-patch 可复现） | 回合末清理按**是否真正切换归属**决定：`_extra_turn_end = bool(game.extra_turn_pending)` ⇒ `decrement=not _extra_turn_end`（同块 `_opp_bonus_ttl` 同步）；但「そのターン中」的 `power_bonus`／`cont_power` **仍要清零**（追加回合是新回合）。新增/修改任何「回合末递减」的计时器时，先问一句「追加回合末该不该减」。`ExtraTurn` 可用性由 `_probe_jp374.py` E 节长期看守、期限交互由 F 节看守 |
| ㉓ | **Step 的实例属性有**三条链路**，漏一条就等于没修**：`_until_opp_ttl`（跨回合期限）这类属性 ① 不在 `_dump_pool_products.ser()` 白名单 ⇒ 零影响验证看不见；② 不在 `ws/jp_import.py` 的 `_step_to_dict`/`_dict_to_step` ⇒ json 往返丢弃，而卡池 load **不 reparse** ⇒ **实战（GUI／AI 对局）里引擎根本读不到**（JP376 实测：JP374 为 `-093` 补的 ttl 标记在实战中完全没生效，只有 probe 的解析路径可见）。另有 ③ `ws/wsproto._step_to_dict`（docstring 写明「客户端重建**显示**赋予效果」）⇒ 只喂 UI，**通常不需要**同步 | 新增／修改任何 Step 实例属性时四处一起过：① 生产者（`ws/jp_effect.py`）；② `ws/jp_import.py` 的 `_step_to_dict` + `_dict_to_step`（**成对**，键名一致）；③ `_dump_pool_products.ser()`（否则零影响验证漏检）；④ 判断 `ws/wsproto._step_to_dict` 要不要动。补 ③ 之后**必须用「同白名单 + 改前解析器」重取基线**（否则 diff 混入「字段首次出现」的噪声），并用「**剥离该键后逐卡全量比对**」证明变化只有它（`_chk_jp376_ttl_only.py` 是模板） |
| ㉔ | **牌库「顶/底」的项目口径只有一个，且与直觉相反**：`_deck_top_cards` = `deck[-n:]` ⇒ **牌库顶 = `deck` 末尾**、牌库底 = 索引 0（`OpponentDeckBottomClimaxToClock` 用 `deck[:n]` 取「牌库**下**N 张」印证同一约定）。因此 `insert(0, …)` = **放底**、`append(…)` = **放顶**。JP377 实测：`OpponentDeckPeekTopBottom` 的**实现与注释双双写反**（注释还写着「放回顶部／放到底部」），把卡面「カードを1枚まで選び、**山札の下**に置き、**残りのカードを山札の上**に」做成了完全相反的落点 | 新增／修改任何涉及牌库顶底的算子，**先写小夹具打印执行前后的 `deck` 序列再下结论**（`_dbg_jp377b.py` 是模板：给每张打 `_tag`、用 `_deck_top_cards` 做口径判定），不要靠 op 名或注释推断。多张时还要确认**相对顺序**：`reversed(...)`+`insert(0, …)` 才保序（直接顺序 `insert(0)` 会反转）；改前先跑影响面扫描（`_scan_opp_peek_bottom.py`：确认全部使用者的卡面语义一致才动算子） |
| ㉕ | **内存试装新模板必须先清 `_TP_CACHE`**：`_tp_candidates` 按 `_EFFECT_TEMPLATES` 建**前缀桶缓存**（`_TP_CACHE["bk"]`）⇒ 在同一进程里往表里插模板后不清缓存，新条目**根本不会被扫到** ⇒ 试装会报「模板无效」的**假阴性**（JP378 首版试装即差点因此误判；反之落盘后新进程重建缓存无此问题） | 试装脚本一律用 `J._EFFECT_TEMPLATES = NEW + J._EFFECT_TEMPLATES` 后紧跟 **`J._TP_CACHE.clear()`**（模板见 `_try_jp378.py`）。判断「模板是否真的进表」也可用 `_TEMPLATE_TRACE`（陷阱 ⑱ 的判据） |
| ㉖ | **「零影响验证：变化 0」可能只是验证范围错**：`_dump_pool_products.py --no9` 的含义是「**排除 9xxx**」，而 **WSR／OS 系列**（`OS08`／`OS10`／`OS12`）的数据就在 `jp_data/9008.json`／`9010.json`／`9012.json` ⇒ 用 `--no9` 池跑本批验证会得到**假象「变化 0」**（JP379 首轮实测：真改的 4 张卡全在 9xxx 里，换成「含 9xxx / 全池」后才显示 4 处变化） | 改**哪个卡盒**就用**含它的池**：`--no9` 只适合「WS 常规池」批次；OS/WSR 批次一律去掉 `--no9`（`_verify_jp379_zero_impact.py` 已改成「含 9xxx」＋「全池」两轮）。另：`_fix_stale_json.py` 的「跳过(仍有未知段)」计数也可用来交叉核对缺口数 |
| ㉗ | **Step 属性/新 op 的三处登记**（延续 ⑮/㉓）：① `LoseTrait` 未登记进 `abilities._cont_has_effect_marker` 的标记 op 元组 ⇒ `_apply_cont` 三项检测全否 ⇒ **直接 return、卡面效果静默失效**（JP379：`OS08/R08-028` 的失特征）；② 该 op 的**实现**若直接改 `ci.card.traits`（**Card 级共享数据**）⇒ 污染同名卡、回合结束不恢复（永久失特征），且与 `_trait_has`（扣 `_lost_traits`）口径不一致 | 新增/复用「状态标记型」op 时：① `grep _cont_has_effect_marker` 确认已登记（`LoseSelfNames`/`TreatSelfAsName`/`LoseTrait` 都在里面）；② 实现一律写**实例级**字段（`_lost_traits`/`_gained_traits`/`_lost_names`…），**不要**改 `ci.card.*`（共享）；③ 端到端要用 `refresh_continuous` 断言落点，而不是只看「步存在」（`_probe_jp379.py` B 节即此判据） |
| ㉘ | **`_execute_step` 开头的「无需额外动作」早退白名单会吃掉有实现的效果步**：`effects.py:2400` 那份 `if op in (...): return  # 已实现/低频简化` 里若误列了某个**其实有实现**的 op，函数开头就返回、后面几百行外的真实分支**永不可达** ⇒ 全池该 op 的效果步**静默失效**（JP381 实测：`"RestSelf"` 被列在 `:2411`，其效果实现 `:4874` 一直不可达；同一夹具下 `Rest` 生效、`RestSelf` 不生效）| 见到某 op「**有实现却不生效**」时，排查顺序：① `grep 'op == "X"'` 找到实现行；② **AST 定位该行属于哪个函数**（`_dbg_jp381.py` 是模板：`ast.walk` 取 `lineno/end_lineno`）—— 别靠人眼猜函数边界；③ 查该 op 是否被列进 `_execute_step` 开头的早退集合（`grep '"X"'`）。另：**费用路径与效果路径是两套实现**（`_pay_cost_segment` vs `_execute_step`），改一处要确认另一处不受影响 |

---

## 7. 工具索引

### 体检 / 勘查
| 文件 | 用途 |
|---|---|
| `_survey_cards.py` | 全池卡数、有未知段的卡、完全无 ability 的卡（按卡盒） |
| `_sample_unparsed.py` | 区分「占位符/助太刀（正常）」与「真缺口」 |
| `_survey_unknown_jsonl.py` | 统计 `jp_data/*.unknown.jsonl`（历史未知段导出，共 2471 条） |
| `_survey_unknown_remaining.py` | 历史未知段逐条测当前解析器（**注意陷阱 ④**） |
| `_verify_remaining.py` | **按卡号跑整卡解析**核对"是否真的未解析"（正确口径） |
| `_af2_rests.py` | 提取模板表真正看到的 rest（`pre_loop`/`final`） |
| `_diag_card_live.py` | **按卡号实解析**（`jp_data` 原文 → `parse_jp_card`，不经 json 缓存）—— 永远反映当前解析器；`--file 565` 限定商品。注意 `_dump_steps.py` 读的是**固化**产物，改动后须先 `_fix_stale_json.py` 才可见 |

### 定位
| 文件 | 用途 |
|---|---|
| `_diag_strip.py` | 条件剥离是否切断组合模板（未剥离 vs 剥离后对照） |
| `_diag_forms.py` | 形态替换实验（《特征》↔「卡名」↔ 有无「のキャラ」） |
| `_diag_cost.py` / `_cost_inner_dump.py` | 费用型段四失败点 + 内层全文 |
| `_af2_diag.py` | 条件未映射型 vs 缺模板型 |
| `_af2_semantic_check.py` | 四条语义规则（可 import） |
| `_scan_x_backfill.py` | 扫全池「有 X 定义句但树内无 `SetXValue`」的能力，并给出`_uses_x` 放宽后的**新增回填清单**（改回填逻辑前必跑） |
| `_chk_x_pair.py` | 对比两份 pool dump 里指定卡号的 **op 序列**（排查「验证脚本是否真跑了新版本」） |
| `_scan_ttl_gap.py` | 扫全池「能力文本含『次の相手のターンの終わりまで』但授予步无 `_until_opp_ttl`」的能力（⚠ 判定按 `a.text`，见陷阱 ㉑；改口径后须重测基线） |
| `_scan_ttl_gap_kind.py` | 同上，另按 `kind`（auto／act／cont／effect）与**授予步**两个口径计数，并输出样例与 op 分布 |
| `_scan_ttl_gap_baseline.py` | 临时还原 `backups/<批次>/jp_effect.py.before` 跑上述扫描器取**同口径改前基线**（try/finally 保证还原；会短暂改写工作区文件 ⇒ **不进连跑**） |
| `_dbg_jp374e.py` | 缺口授予步的**树深度分布**取证（深度 1 为 0 ⇒ 证明「只标 body 顶层」是剩余缺口的唯一成因） |

### 试装 / 落盘
| 文件 | 用途 |
|---|---|
| `_af2_try_templates.py` | **内存试装**：改 `NEW_TEMPLATES` 后跑，量化收益 |
| `_add_two_templates.py` / `_add_t5.py` / `_add_backrow_op.py` | 落盘脚本的模板（照着写新的） |
| `_fix_insert_point.py` / `_fix_tight_helper.py` / `_fix_unmatched_hook.py(2)` / `_fix_dry_flag.py` | 一次性修复脚本（已生效，一般不用再跑） |

### 门禁
| 命令 | 判据 |
|---|---|
| `_verify_af2_apply.py` | 未知段下降、退化 0、新增未知卡 0、无 `<EXC>` |
| `_fix_stale_json.py` → `--dry` | 写回后 0/0（幂等） |
| `test_jp_effect.py` | `JP EFFECT OK` |
| `_check_all.py` | 9 项全 PASS |

### LLM 辅助（**有条件使用**，见下）
| 文件 | 用途 |
|---|---|
| `_llm_build_lib.py` | 用 AST 从 `jp_effect.py` 抽 1863 条模板的 (regex, lambda 源码) ⇒ `_tpl_lib.json` |
| `_llm_retrieval_trial.py` | 留一实验：检索 → 选候选 → 改写 → 判分 |
| `_llm_regexgen.py` | **从目标文本程序化生成 regex**（必然命中、不多抄不少抄） |
| `_llm_pipeline.py` | 端到端：检索 → 模型选候选 → 程序生成 regex → 模型改 lambda → G2c 纠正 |
| `_llm_autofix_prod.py` | 对真实缺口批量跑上述流水线，产出候选 JSON 供人工复核 |

> **LLM 辅助的适用边界（实测结论）**：
> - ✅ **适用**：目标与某条已有模板**语义接近**（差一个词、少一个形态、卡名↔特征）
>   ⇒ 留一实验 3/3；**新卡盒接入时**同类句式重复度高，正是它的用武之地
> - ❌ **不适用**：真正的长尾缺口（"没有合适的模板"就是缺口的定义）
>   ⇒ 检索到的候选只是文本相似、语义不同，"照抄候选 lambda"必然错（实测 0/6）
> - **核心经验**：把模型的"变换"任务降级为"**选择**"或"**照抄程序给的写法**"，成功率立刻上去；
>   regex 交给程序生成（3/3），修正建议写成可直接照抄的代码片段（3/3）

---

## 8. 新卡盒接入的标准流程（照着顺序跑）

1. 抓取新卡数据 → `jp_data/` 更新
2. `python -u _check_all.py` 记下基线（9 项）
3. `python -u _fix_stale_json.py --dry` 看新卡是否带来差异；需要时写回
4. `python -u _survey_cards.py` + `_sample_unparsed.py` ⇒ 列出**真缺口**
5. **按模式聚类**（同一句式多条 ⇒ 一条模板修多条，优先做）
6. 对每一类：`_diag_*` 定位 → 设计模板 → `_af2_try_templates` **试装量化收益**
7. 收益 > 0 才 `_add_XXX.py` 落盘
8. 跑**四项门禁** + **语义闸门**；有任何一项不过就回滚
9. 备份到 `backups\<日期>_<主题>\`，把结论追加到 `WORK_STATUS.md`
