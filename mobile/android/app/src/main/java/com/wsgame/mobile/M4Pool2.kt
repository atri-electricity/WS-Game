@file:OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)

package com.wsgame.mobile

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.chaquo.python.Python
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

/**
 * [M4] 卡池浏览（对齐桌面 `ws/tkui.py::DeckEditor` 左侧「卡牌库」）。
 *
 * **筛选 = 下拉栏**（与桌面 f1/f2 行同构）：桌面是「系列 Entry+▾ / 卡盒 Entry+▾ / 类型·颜色·等级·
 * 罕贵度·解析 OptionMenu / ☑隐藏高罕贵 / ⟲一键复原」；手机竖屏放不下，改成同序的**下拉按钮**
 * （每个按钮点开一个选项弹窗，选中即筛选）—— 语义与桌面逐一对应，只是控件形态不同。
 *
 * 数据走 `m4_main`（Chaquopy 调 `mobile/m4_pool.py` / `m4_deck.py`）：
 *  * 卡池 = 引擎 JP 池的内存索引（首次 0.3–1.3s；手机上复用 M3 已装的池 ⇒ 0.08s）；
 *  * **系列 = 作品组**（官网规则 title 归并，如「BanG Dream!」含 BD/BDY 等前缀）；
 *  * 格子标记与桌面同源：禁限（禁止=红 / 限制X=橙）、解析（✓已解析 / ◐部分解析 / ✗不可用）。
 *
 * 卡牌详情在 `M4Detail.kt`（含「查看代码」「关联卡跳转」「← 返回上一张」）。
 */

// ---------------------------------------------------------------- 数据层

/** 卡池里的一张卡（`m4_main.search` / `resolve` 的字段）。 */
internal data class M4Card(
    val cid: String = "",
    val name: String = "",
    val sid: String = "",
    val img: String = "",
    val color: String = "",
    val ctype: String = "",
    val lv: Int = 0,
    val cost: Int = 0,
    val pw: Int = 0,
    val sl: Int = 0,
    val rare: String = "",
    val pst: String = "",
    val missing: Boolean = false,
)

internal fun m4card(o: JSONObject) = M4Card(
    cid = o.optString("cid"), name = o.optString("name"), sid = o.optString("sid"),
    img = o.optString("img"), color = o.optString("color"), ctype = o.optString("ctype"),
    lv = o.optInt("lv"), cost = o.optInt("cost"), pw = o.optInt("pw"), sl = o.optInt("sl"),
    rare = o.optString("rare"), pst = o.optString("pst"),
    missing = o.optBoolean("missing", false),
)

internal fun m4cards(a: JSONArray?): List<M4Card> =
    if (a == null) emptyList() else (0 until a.length()).map { m4card(a.getJSONObject(it)) }

internal fun m4strings(a: JSONArray?): List<String> =
    if (a == null) emptyList() else (0 until a.length()).map { a.optString(it) }

internal val M4_COLORS = listOf("" to "全部", "Y" to "黄", "R" to "红", "G" to "绿", "B" to "蓝")
internal val M4_CTYPES = listOf("" to "全部", "ch" to "角色", "ev" to "事件", "cx" to "高潮")
internal val M4_LEVELS = listOf(-1 to "全部", 0 to "0", 1 to "1", 2 to "2", 3 to "3")
internal val M4_PARSE = listOf("" to "全部", "partial" to "未完全解析")

internal fun m4color(c: String): String = when (c) {
    "Y" -> "黄"; "R" -> "红"; "G" -> "绿"; "B" -> "蓝"; "P" -> "紫"; else -> c
}

internal fun m4ctype(c: String): String = when (c) {
    "ch" -> "角色"; "ev" -> "事件"; "cx" -> "高潮"; else -> c
}

/** 与桌面舞台格同一行的字段顺序：`攻N 魂N LN 費N`。 */
internal fun m4stat(c: M4Card): String = "攻${c.pw} 魂${c.sl} L${c.lv} 費${c.cost}"

/** 解析状态短标（桌面 `_update_pool_cell`：✓已解析 / ◐部分解析 / ✗不可用）。 */
internal fun m4parse(c: M4Card): String = when (c.pst) {
    "partial" -> "◐"
    "failed" -> "✗"
    "full" -> "✓"
    else -> ""
}

internal fun m4parseColor(c: M4Card): Color = when (c.pst) {
    "partial" -> Color(0xFFFFA94D)
    "failed" -> Color(0xFFFF6B6B)
    else -> Color(0xFF7DD87D)
}

/** 调 `m4_main`（Chaquopy）；任何异常都吃成 `{"ok":false}`，UI 只显示文字。 */
internal suspend fun m4(fn: String, vararg args: Any?): String = withContext(Dispatchers.IO) {
    runCatching {
        val mod = Python.getInstance().getModule("m4_main")
        val r = if (args.isEmpty()) mod.callAttr(fn) else mod.callAttr(fn, *args)
        r?.toString() ?: "{}"
    }.getOrElse { e ->
        // 别吞掉细节：Chaquopy 的 PyException message 里带着 Python 侧 traceback 尾巴
        val m = (e.message ?: "").replace("\n", " ").replace("\"", "'").take(400)
        "{\"ok\":false,\"error\":\"${e.javaClass.simpleName}: $m\"}"
    }
}

internal fun m4json(s: String): JSONObject? = runCatching { JSONObject(s) }.getOrNull()

/** 初始化（设数据根 + 拿卡图目录），返回 `(卡图目录, 错误)`。 */
internal suspend fun m4init(dataRoot: String): Pair<String, String> {
    val o = m4json(m4("init", dataRoot))
    return (o?.optString("img_dir") ?: "") to (o?.optString("error") ?: "")
}

/** 禁限结果 → 一行短文字。 */
internal fun m4banText(ban: JSONObject?): String = when {
    ban == null -> ""
    ban.optBoolean("pass") -> "｜禁限通过"
    else -> "｜禁限违规 ${m4strings(ban.optJSONArray("violations")).size} 条"
}

// ---------------------------------------------------------------- 下拉控件

/** 筛选按钮（实心=已选）。 */
@Composable
private fun M4Chip(label: String, on: Boolean, onClick: () -> Unit) {
    if (on) {
        Button(onClick = onClick, modifier = Modifier.height(32.dp)) { Text(label, fontSize = 11.sp) }
    } else {
        OutlinedButton(onClick = onClick, modifier = Modifier.height(32.dp)) {
            Text(label, fontSize = 11.sp)
        }
    }
}

/** 下拉按钮：显示 `标签：当前值`，点开选项弹窗（对应桌面 Entry+▾ / OptionMenu）。 */
@Composable
private fun DropChip(label: String, value: String, modifier: Modifier = Modifier, onClick: () -> Unit) {
    OutlinedButton(onClick = onClick, modifier = modifier.height(34.dp)) {
        Text("$label：$value", fontSize = 11.sp, maxLines = 1,
            overflow = TextOverflow.Ellipsis)
    }
}

/** 通用下拉弹窗：`options` = (值, 显示名)，选中即回调。 */
@Composable
private fun DropDialog(
    title: String,
    options: List<Pair<String, String>>,
    current: String,
    onPick: (String) -> Unit,
    onClose: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onClose,
        confirmButton = { TextButton(onClick = onClose) { Text("关闭") } },
        title = { Text(title, fontSize = 14.sp) },
        text = {
            LazyColumn(Modifier.heightIn(max = 360.dp)) {
                items(options) { (v, label) ->
                    Text(label, fontSize = 13.sp, maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        color = if (v == current) Color(0xFF8AB4F8) else Color(0xFFE8E8EA),
                        fontWeight = if (v == current) FontWeight.Bold else FontWeight.Normal,
                        modifier = Modifier.fillMaxWidth()
                            .clickable { onPick(v) }
                            .padding(vertical = 8.dp))
                }
            }
        },
    )
}

/** 系列（作品组）弹窗：支持按作品名/卡号前缀过滤（桌面系列下拉 + 手输同样可搜）。 */
@Composable
private fun GroupDialog(current: String, onPick: (String) -> Unit, onClose: () -> Unit,
                        onRename: (String) -> Unit = {}) {
    var list by remember { mutableStateOf(listOf<Triple<String, Int, List<String>>>()) }
    var filter by remember { mutableStateOf("") }
    LaunchedEffect(Unit) {
        val o = m4json(m4("groups"))
        val a = o?.optJSONArray("groups")
        list = if (a == null) emptyList() else (0 until a.length()).map {
            val g = a.getJSONObject(it)
            Triple(g.optString("name"), g.optInt("n"), m4strings(g.optJSONArray("prefixes")))
        }
    }
    val shown = if (filter.isEmpty()) list
    else list.filter {
        it.first.contains(filter, true) || it.third.any { p -> p.contains(filter, true) }
    }
    AlertDialog(
        onDismissRequest = onClose,
        confirmButton = { TextButton(onClick = onClose) { Text("关闭") } },
        dismissButton = { TextButton(onClick = { onPick("") }) { Text("不限系列") } },
        title = {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("系列 / 作品（${shown.size}）", fontSize = 14.sp)
                // ✎ 改别名（桌面系列下拉旁的 ✎；写 jp_data/series_rename.json，不碰 ws/）
                if (current.isNotEmpty()) {
                    Spacer(Modifier.width(8.dp))
                    TextButton(onClick = { onRename(current) }) { Text("✎ 重命名", fontSize = 11.sp) }
                }
            }
        },
        text = {
            Column {
                OutlinedTextField(value = filter, onValueChange = { filter = it },
                    label = { Text("作品名或卡号前缀", fontSize = 11.sp) },
                    singleLine = true, modifier = Modifier.fillMaxWidth())
                Spacer(Modifier.height(6.dp))
                LazyColumn(Modifier.heightIn(max = 340.dp)) {
                    items(shown.take(500)) { g ->
                        Column(Modifier.fillMaxWidth().clickable { onPick(g.first) }
                            .padding(vertical = 6.dp)) {
                            Text("${g.first}　${g.second} 张", fontSize = 12.sp, maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                color = if (g.first == current) Color(0xFF8AB4F8) else Color(0xFFE8E8EA))
                            Text(g.third.take(6).joinToString("/"), fontSize = 9.sp,
                                color = Color(0xFF9AA0AD), maxLines = 1)
                        }
                    }
                }
            }
        },
    )
}

// ---------------------------------------------------------------- 卡池浏览

/**
 * 卡池浏览页。
 *
 * @param onAdd 非空时卡详情弹窗出现「加入卡组」（卡组编辑页复用本页搜索）。
 * @param quickAdd 加卡模式：点卡**直接加**（不弹详情），用于边搜边加。
 */
@Composable
internal fun PoolSection(dataRoot: String, onAdd: ((M4Card) -> Unit)? = null, quickAdd: Boolean = false) {
    val scope = rememberCoroutineScope()
    var imgDir by remember { mutableStateOf("") }
    var query by remember { mutableStateOf("") }
    var color by remember { mutableStateOf("") }
    var ctype by remember { mutableStateOf("") }
    var lv by remember { mutableStateOf(-1) }
    var group by remember { mutableStateOf("") }          // 作品组（**原名**，筛选键）
    var groupDisp by remember { mutableStateOf("") }     // 系列显示名（别名 > 汉化表 > 原名）
    var renaming by remember { mutableStateOf("") }      // 正在改别名的系列（空 = 不显示对话框）
    var newName by remember { mutableStateOf("") }
    var rarity by remember { mutableStateOf("") }
    var parseV by remember { mutableStateOf("") }         // "" | "partial"
    var hideRare by remember { mutableStateOf(false) }
    var cards by remember { mutableStateOf(listOf<M4Card>()) }
    var total by remember { mutableStateOf(0) }
    var status by remember { mutableStateOf("正在装载卡池…") }
    var busy by remember { mutableStateOf(false) }
    var banMap by remember { mutableStateOf(mapOf<String, M4Ban>()) }
    var rarities by remember { mutableStateOf(listOf<String>()) }
    var setKey by remember { mutableStateOf("") }            // 卡盒（set）名
    var sets by remember { mutableStateOf(listOf<String>()) }
    var pickSet by remember { mutableStateOf(false) }
    // 下拉弹窗开关
    var pickGroup by remember { mutableStateOf(false) }
    var pickType by remember { mutableStateOf(false) }
    var pickColor by remember { mutableStateOf(false) }
    var pickLevel by remember { mutableStateOf(false) }
    var pickRarity by remember { mutableStateOf(false) }
    var pickParse by remember { mutableStateOf(false) }
    // 详情 + 关联卡跳转返回栈（桌面 `_detail_stack`）
    var detail by remember { mutableStateOf<M4Card?>(null) }
    var stack by remember { mutableStateOf(listOf<M4Card>()) }

    fun load(off: Int) {
        // 中文搜索索引**分块后台预热**（照桌面 `_warm_zh_effect_cache`：每块 ~200 张，块间让出主线程，
        // 连续跑到 done）。单块实测 0.077s（一次生成全池要 9.7s）⇒ 后台推完，用户搜索时已热。
        scope.launch {
            var guard = 0
            while (guard++ < 400) {
                val r = runCatching { m4("zh_warm", 300) }.getOrNull() ?: break
                if (r.contains("\"done\": true")) break
                kotlinx.coroutines.delay(1)
            }
        }
        busy = true
        if (off == 0) status = "查询中…"
        scope.launch {
            val o = m4json(m4("search", query, color, ctype, "", lv, 99, off, 60,
                rarity, parseV == "partial", hideRare, group, setKey))
            if (o?.optBoolean("ok") != true) {
                status = "查询失败：${o?.optString("error")}"
                busy = false
                return@launch
            }
            val got = m4cards(o.optJSONArray("cards"))
            cards = if (off == 0) got else cards + got
            total = o.optInt("total")
            val idx = o.optDouble("idx_seconds", 0.0)
            status = "命中 $total 张｜已显示 ${cards.size}" +
                (if (idx > 0.05) "｜索引 ${"%.2f".format(idx)}s" else "")
            busy = false
        }
    }

    fun resetFilters() {
        query = ""; color = ""; ctype = ""; lv = -1
        group = ""; rarity = ""; parseV = ""; hideRare = false; setKey = ""; sets = emptyList()
        load(0)
    }

    /** 拉某作品组的卡盒选项（选了系列才有；与桌面 `_refresh_set_opts` 同口径）。 */
    /** 系列显示名（别名 > 汉化表 > 原名）—— 桌面 `series_display_name` 同口径。 */
    suspend fun seriesDisp(g: String): String {
        if (g.isEmpty()) return ""
        return runCatching {
            val ra = m4json(m4("series_renames"))?.optJSONObject("renames")
            if (ra == null) g else (ra.optString(g).ifEmpty { g })
        }.getOrDefault(g)
    }

    fun refreshSets(g: String) {
        scope.launch {
            val o = m4json(m4("set_options", g))
            val a = o?.optJSONArray("sets")
            sets = if (a == null) emptyList() else (0 until a.length()).map {
                a.getJSONObject(it).optString("name")
            }
            setKey = ""
            load(0)
        }
    }

    fun openDetail(c: M4Card, push: Boolean) {
        if (push) {
            val cur = detail
            if (cur != null) stack = stack + cur
        } else {
            stack = emptyList()          // 从卡池直接打开 = 新开一页（桌面同为清栈）
        }
        detail = c
    }

    LaunchedEffect(Unit) {
        val (dir, err) = m4init(dataRoot)
        // 卡组页载入后要求切到的作品组（桌面 `_load_deck` 尾部自动切池；手机端两页分离 ⇒ 一次性 pending）
        runCatching {
            val pg = m4json(m4("take_pending_group"))?.optString("group") ?: ""
            if (pg.isNotEmpty()) {
                group = pg
                refreshSets(pg)
            }
        }
        imgDir = dir
        if (err.isNotEmpty()) {
            status = "初始化失败：$err"
            return@LaunchedEffect
        }
        scope.launch {
            val o = m4json(m4("ban_map"))
            val mm = o?.optJSONObject("marks")
            val out = HashMap<String, M4Ban>()
            if (mm != null) {
                for (k in mm.keys()) {
                    val v = mm.optJSONObject(k) ?: continue
                    out[k] = M4Ban(v.optString("kind"), v.optString("mark"), v.optInt("max"))
                }
            }
            banMap = out
            val ro = m4json(m4("rarities"))
            rarities = m4strings(ro?.optJSONArray("rarities"))
        }
        load(0)
    }

    Column(Modifier.fillMaxSize()) {
        // 第 1 行：搜索（桌面 f1 行的「搜索框 + 搜索」）
        Row(verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(
                value = query, onValueChange = { query = it },
                label = { Text("卡名 / 卡号", fontSize = 11.sp) },
                singleLine = true, modifier = Modifier.weight(1f),
            )
            Spacer(Modifier.width(6.dp))
            Button(enabled = !busy, onClick = { load(0) }, modifier = Modifier.height(48.dp)) {
                Text("搜索", fontSize = 12.sp)
            }
        }

        Spacer(Modifier.height(6.dp))
        // 第 2 行：系列（作品组）+ 类型  ← 桌面：系列 Entry+▾、类型 OptionMenu
        // 筛选 chip 流式布局：**按内容宽度**排、放不下自动换行 —— 长值（系列/卡盒）独占一行不截断，
        // 短 chip 并排 ⇒ 比原来的「Row + weight 硬分」既不挡文字、纵向还更省。
        FlowRow(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            DropChip("系列", groupDisp.ifEmpty { group.ifEmpty { "全部" } }) { pickGroup = true }
            // 卡盒（set）：**只在选了系列后才有选项** —— 与桌面 `_refresh_set_opts` 一致
            if (sets.isNotEmpty()) {
                DropChip("卡盒", setKey.ifEmpty { "全部" }) { pickSet = true }
            }
            DropChip("类型", M4_CTYPES.firstOrNull { it.first == ctype }?.second ?: "全部") {
                pickType = true
            }
            DropChip("颜色", M4_COLORS.firstOrNull { it.first == color }?.second ?: "全部") {
                pickColor = true
            }
            DropChip("等级", if (lv < 0) "全部" else lv.toString()) { pickLevel = true }
            DropChip("罕贵度", rarity.ifEmpty { "全部" }) { pickRarity = true }
            DropChip("解析", if (parseV == "partial") "未完全解析" else "全部") { pickParse = true }
        }
        Spacer(Modifier.height(4.dp))
        // 第 5 行：隐藏高罕贵（桌面 Checkbutton）+ 一键复原（桌面 ⟲ 按钮）
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            M4Chip("隐藏高罕贵", hideRare) { hideRare = !hideRare; load(0) }
            OutlinedButton(onClick = { resetFilters() }, modifier = Modifier.height(32.dp)) {
                Text("⟲ 一键复原", fontSize = 11.sp)
            }
        }

        Spacer(Modifier.height(4.dp))
        Text(status, fontSize = 10.sp, color = Color(0xFFB0B8C4), maxLines = 2)
        Spacer(Modifier.height(4.dp))

        LazyColumn(Modifier.weight(1f).fillMaxWidth(),
            verticalArrangement = Arrangement.spacedBy(6.dp)) {
            items(cards.chunked(4)) { row ->
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    for (c in row) {
                        PoolCell(c, imgDir, banMap[c.cid], Modifier.weight(1f)) {
                            if (quickAdd && onAdd != null) onAdd(c) else openDetail(c, false)
                        }
                    }
                    repeat(4 - row.size) { Spacer(Modifier.weight(1f)) }
                }
            }
            if (cards.size < total) {
                item {
                    OutlinedButton(enabled = !busy, onClick = { load(cards.size) },
                        modifier = Modifier.fillMaxWidth().height(40.dp)) {
                        Text("加载更多（还有 ${total - cards.size} 张）", fontSize = 12.sp)
                    }
                }
            }
        }
    }

    detail?.let { cur ->
        CardDetailDialog(
            cid = cur.cid,
            initial = cur,
            imgDir = imgDir,
            onAdd = onAdd,
            onClose = { detail = null; stack = emptyList() },
            onAdded = { detail = null; stack = emptyList() },
            // 详情里点「系列/作品组」文字 → 关详情 + 回卡池按该组筛选（**不是**按钮）
            onPickGroup = { g ->
                group = g; pickGroup = false
                detail = null; stack = emptyList()
                refreshSets(g)
                scope.launch { groupDisp = seriesDisp(g) }
            },
            nav = M4DetailNav(
                canBack = stack.isNotEmpty(),
                onJump = { id -> openDetail(M4Card(cid = id), true) },
                onBack = if (stack.isNotEmpty()) {
                    {
                        detail = stack.last()
                        stack = stack.dropLast(1)
                    }
                } else null,
            ),
        )
    }

    if (pickGroup) {
        GroupDialog(group, { g ->
            group = g; pickGroup = false; refreshSets(g)
            scope.launch { groupDisp = seriesDisp(g) }
        }, { pickGroup = false }, { g ->
            pickGroup = false
            renaming = g; newName = if (groupDisp != g) groupDisp else ""
        })
    }
    if (renaming.isNotEmpty()) {
        AlertDialog(
            onDismissRequest = { renaming = "" },
            title = { Text("重命名系列", fontSize = 14.sp) },
            text = {
                Column {
                    Text("原系列：$renaming", fontSize = 11.sp, color = Color(0xFF9AA0AD))
                    Text("别名优先于汉化表；留空 = 恢复原名（桌面 `series_display_name`）",
                        fontSize = 9.sp, color = Color(0xFF9AA0AD))
                    OutlinedTextField(value = newName, onValueChange = { newName = it },
                        label = { Text("别名", fontSize = 11.sp) },
                        singleLine = true, modifier = Modifier.fillMaxWidth())
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    val old = renaming
                    val nn = newName
                    renaming = ""
                    scope.launch {
                        val o = m4json(m4("rename_series", old, nn))
                        if (o?.optBoolean("ok") == true) {
                            groupDisp = seriesDisp(old)
                            status = if (nn.isBlank()) "已恢复原名：$old"
                            else "已改别名：$old → $nn"
                        } else {
                            status = "改名失败：${o?.optString("error")}"
                        }
                    }
                }) { Text("保存") }
            },
            dismissButton = { TextButton(onClick = { renaming = "" }) { Text("取消") } },
        )
    }
    if (pickType) {
        DropDialog("类型", M4_CTYPES, ctype, { ctype = it; pickType = false; load(0) }) { pickType = false }
    }
    if (pickColor) {
        DropDialog("颜色", M4_COLORS, color, { color = it; pickColor = false; load(0) }) { pickColor = false }
    }
    if (pickLevel) {
        DropDialog("等级", M4_LEVELS.map { it.first.toString() to it.second }, lv.toString(),
            { lv = it.toIntOrNull() ?: -1; pickLevel = false; load(0) }) { pickLevel = false }
    }
    if (pickRarity) {
        val opts = listOf("" to "全部") + rarities.map { it to it }
        DropDialog("罕贵度", opts, rarity, { rarity = it; pickRarity = false; load(0) }) { pickRarity = false }
    }
    if (pickParse) {
        DropDialog("解析", M4_PARSE, parseV, { parseV = it; pickParse = false; load(0) }) { pickParse = false }
    }
    if (pickSet) {
        val opts = listOf("" to "全部") + sets.map { it to it }
        DropDialog("卡盒", opts, setKey, { setKey = it; pickSet = false; load(0) }) { pickSet = false }
    }
}

/** 网格里的一格：卡图 + 一行数值；右上角压禁限 / 解析标记（桌面是两个独立标签）。 */
@Composable
private fun PoolCell(c: M4Card, imgDir: String, ban: M4Ban?, modifier: Modifier, onTap: () -> Unit) {
    val banTxt = when {
        ban == null -> ""
        ban.kind == "banned" -> "禁止"
        else -> ban.mark
    }
    val mark = if (banTxt.isNotEmpty()) banTxt else m4parse(c)
    val markColor = if (banTxt.isNotEmpty()) {
        if (banTxt == "禁止") Color(0xFFFF6B6B) else Color(0xFFFFA94D)
    } else {
        m4parseColor(c)
    }
    Column(modifier.clickable { onTap() }) {
        CardFace(
            dir = imgDir, rel = c.img, line1 = "", line2 = m4stat(c),
            modifier = Modifier.fillMaxWidth().aspectRatio(213f / 316f),
            reqW = 200,
            tint = if (c.missing) Color(0x33FF0000) else Color(0x00000000),
            line3 = mark, line3Color = markColor,
        )
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text(c.cid, fontSize = 8.sp, maxLines = 1, overflow = TextOverflow.Ellipsis,
                color = Color(0xFFA8B0BE), modifier = Modifier.weight(1f))
            if (c.rare.isNotEmpty()) {
                Text(c.rare, fontSize = 8.sp, color = Color(0xFF9AA0AD))
            }
        }
    }
}
