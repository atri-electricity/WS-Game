package com.wsgame.mobile

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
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
import androidx.compose.foundation.shape.RoundedCornerShape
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject

/**
 * [M4c] 卡组编辑（对齐桌面 `ws/tkui.py::DeckEditor` 的**规则与操作**）。
 *
 * 与桌面一一对应的部分：
 *  * 顶部：牌组名 + 「新卡组 / 载入 / 保存 / ＋加卡 / 一键整理 / 清空卡组 / 禁限检查开关 / 删除」；
 *  * **牌组状态行**：`总数 N/50  高潮 M/8  魂标 K  颜色：…`，超限追加 `同名超限:`（桌面 9671-9730 口径）；
 *  * **卡组区 = 固定 50 槽**（桌面 10 列，手机竖屏 6 列）：**点卡图移除**、**长按看详情**
 *    （桌面是左键移除 / 右键详情）；
 *  * **加卡闸门**（桌面 `_add_card` 的顺序）：50 张 → 8 高潮 → 同名（含禁限表「限制X」与卡自带
 *    `EffectNoteDeckRule`）→ 逐张 `check_add`。桌面超限只 `bell()` 响铃，手机这里给**文字原因**；
 *  * 保存前 40 张校验（桌面 `_save` 会拒绝保存，手机同样拒绝并说明）。
 */

/** 卡组槽列数（桌面 `SLOT_COLS = 10`；手机竖屏 6 列一屏约 8 行）。 */
private const val DECK_SLOT_COLS = 6

/** 禁限标记表里的一条（`m4_main.ban_map()`）。 */
internal data class M4Ban(val kind: String, val mark: String, val max: Int)

@Composable
internal fun DeckSection(dataRoot: String) {
    val scope = rememberCoroutineScope()
    var imgDir by remember { mutableStateOf("") }
    var decks by remember { mutableStateOf(listOf<Pair<String, Int>>()) }
    var name by remember { mutableStateOf("") }
    var cards by remember { mutableStateOf(listOf<String>()) }
    var info by remember { mutableStateOf(mapOf<String, M4Card>()) }
    var banMap by remember { mutableStateOf(mapOf<String, M4Ban>()) }
    var banVersion by remember { mutableStateOf("") }
    var dstat by remember { mutableStateOf<JSONObject?>(null) }
    var status by remember { mutableStateOf("正在装载卡池…") }
    var bad by remember { mutableStateOf(false) }
    var banOn by remember { mutableStateOf(true) }
    var adding by remember { mutableStateOf(false) }
    var picking by remember { mutableStateOf(false) }
    var naming by remember { mutableStateOf(false) }
    var newName by remember { mutableStateOf("") }
    var detail by remember { mutableStateOf<M4Card?>(null) }
    var stack by remember { mutableStateOf(listOf<M4Card>()) }          // 详情跳转返回栈

    fun say(t: String, isBad: Boolean = false) {
        status = t
        bad = isBad
    }

    fun loadBanMap() {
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
            banVersion = o?.optString("version") ?: ""
        }
    }

    fun refreshDecks(after: ((List<Pair<String, Int>>) -> Unit)? = null) {
        scope.launch {
            val o = m4json(m4("decks"))
            val a = o?.optJSONArray("decks")
            val list = if (a == null) emptyList() else (0 until a.length()).map {
                val d = a.getJSONObject(it)
                d.optString("name") to d.optInt("n")
            }
            decks = list
            after?.invoke(list)
        }
    }

    fun openDeck(fn: String) {
        say("载入 $fn …")
        scope.launch {
            val o = m4json(m4("load", fn))
            if (o?.optBoolean("ok") != true) {
                say("载入失败：${o?.optString("error")}", true)
                return@launch
            }
            val ids = m4strings(o.optJSONArray("ids"))
            name = o.optString("name").removeSuffix(".txt")
            // 载入后把卡池切到卡组主系列（桌面 `_load_deck` 尾部：Counter 取最多组 → series_var.set）
            runCatching { m4("set_pending_group", o.optString("group")) }
            cards = ids
            val unk = m4strings(o.optJSONArray("unknown")).size
            val r = m4json(m4("resolve", JSONArray(ids).toString()))
            info = m4cards(r?.optJSONArray("cards")).associateBy { it.cid }
            say("已载入 ${ids.size} 张" + (if (unk > 0) "｜未知卡号 $unk" else ""), unk > 0)
        }
    }

    fun addCard(c: M4Card) {
        scope.launch {
            val o = m4json(m4("can_add", JSONArray(cards).toString(), c.cid, banOn))
            if (o?.optBoolean("ok") == true) {
                cards = cards + c.cid
                info = info + (c.cid to c)
                say("已加入 ${c.cid}（${c.name}）｜共 ${cards.size} 张")
            } else {
                say("加不了：${o?.optString("reason")}", true)
            }
        }
    }

    LaunchedEffect(Unit) {
        val (dir, err) = m4init(dataRoot)
        imgDir = dir
        if (err.isNotEmpty()) {
            say("初始化失败：$err", true)
            return@LaunchedEffect
        }
        say("卡池就绪")
        loadBanMap()
        refreshDecks { list -> if (list.isNotEmpty()) openDeck(list[0].first) }
    }

    // 牌组状态随卡组变化自动刷新（桌面每次增删都会重算状态行）
    LaunchedEffect(cards) {
        dstat = m4json(m4("deck_status", JSONArray(cards).toString()))
    }

    // ---- 加卡模式：整页换成卡池（点一张加一张，被闸门拒绝时顶栏给原因）
    if (adding) {
        Column(Modifier.fillMaxSize()) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("加卡到「${name.ifEmpty { "未命名" }}」｜${cards.size} 张",
                    fontSize = 12.sp, fontWeight = FontWeight.Bold, maxLines = 1,
                    modifier = Modifier.weight(1f))
                Button(onClick = { adding = false }, modifier = Modifier.height(36.dp)) {
                    Text("完成", fontSize = 12.sp)
                }
            }
            Text(status, fontSize = 10.sp, maxLines = 2,
                color = if (bad) Color(0xFFFF6B6B) else Color(0xFFB0B8C4))
            Spacer(Modifier.height(4.dp))
            Box(Modifier.weight(1f)) {
                PoolSection(dataRoot, onAdd = { c -> addCard(c) }, quickAdd = true)
            }
        }
        return
    }

    Column(Modifier.fillMaxSize()) {
        // 牌组名 + 保存（与桌面 head 行同构）
        Row(verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(value = name, onValueChange = { name = it },
                label = { Text("牌组名", fontSize = 11.sp) },
                singleLine = true, modifier = Modifier.weight(1f))
            Spacer(Modifier.width(6.dp))
            Button(onClick = {
                when {
                    name.isBlank() -> say("请先输入牌组名", true)
                    cards.size < 40 -> say("卡组只有 ${cards.size} 张（至少 40 张才能对战）" +
                            " —— 桌面版同样拒绝保存", true)
                    else -> scope.launch {
                        val o = m4json(m4("save", name, JSONArray(cards).toString()))
                        if (o?.optBoolean("ok") == true) {
                            say("已保存 ${o.optString("name")}（${o.optInt("n")} 张）" +
                                    m4banText(o.optJSONObject("ban")))
                            refreshDecks()
                        } else {
                            say("保存失败：${o?.optString("error")}", true)
                        }
                    }
                }
            }, modifier = Modifier.height(48.dp)) { Text("保存", fontSize = 12.sp) }
        }

        Spacer(Modifier.height(4.dp))
        // 操作行（横向滚动：不挤压、不换行）
        Row(Modifier.fillMaxWidth().horizontalScroll(rememberScrollState())) {
            Button(onClick = { adding = true }, modifier = Modifier.height(34.dp)) {
                Text("＋ 加卡", fontSize = 11.sp)
            }
            Spacer(Modifier.width(4.dp))
            OutlinedButton(onClick = { picking = true }, modifier = Modifier.height(34.dp)) {
                Text("载入", fontSize = 11.sp)
            }
            Spacer(Modifier.width(4.dp))
            OutlinedButton(onClick = { naming = true; newName = "" },
                modifier = Modifier.height(34.dp)) { Text("新卡组", fontSize = 11.sp) }
            Spacer(Modifier.width(4.dp))
            OutlinedButton(enabled = cards.isNotEmpty(), onClick = {
                scope.launch {
                    val o = m4json(m4("sort_ids", JSONArray(cards).toString()))
                    val out = m4strings(o?.optJSONArray("ids"))
                    if (out.isNotEmpty()) {
                        cards = out
                        say("已一键整理 ${out.size} 张（角色→事件→高潮，按等级）")
                    }
                }
            }, modifier = Modifier.height(34.dp)) { Text("一键整理", fontSize = 11.sp) }
            Spacer(Modifier.width(4.dp))
            OutlinedButton(enabled = cards.isNotEmpty(), onClick = {
                cards = emptyList()
                say("已清空卡组")
            }, modifier = Modifier.height(34.dp)) { Text("清空卡组", fontSize = 11.sp) }
            Spacer(Modifier.width(4.dp))
            // 禁限检查开关（桌面默认开；关掉后同名按 4 张放开、加卡不拦禁限）
            OutlinedButton(onClick = {
                banOn = !banOn
                say(if (banOn) "禁限检查：开（禁止卡 / 选拔唯一 / 限制组合计上限都会拦）"
                    else "禁限检查：关（同名按 4 张放开，离线试组用）")
            }, modifier = Modifier.height(34.dp)) {
                Text(if (banOn) "禁限检查：开" else "禁限检查：关", fontSize = 11.sp)
            }
            Spacer(Modifier.width(4.dp))
            OutlinedButton(enabled = cards.isNotEmpty(), onClick = {
                scope.launch {
                    val o = m4json(m4("ban", JSONArray(cards).toString()))
                    if (o?.optBoolean("pass") == true) {
                        say("禁限检查：通过（表 $banVersion）")
                    } else {
                        val v = m4strings(o?.optJSONArray("violations"))
                        say("禁限违规 ${v.size} 条｜" + v.take(3).joinToString("；"), true)
                    }
                }
            }, modifier = Modifier.height(34.dp)) { Text("检查", fontSize = 11.sp) }
            Spacer(Modifier.width(4.dp))
            // 联网更新禁限表（桌面「更新禁限表」按钮：fetch_official_banlist → save → 重建 map）
            OutlinedButton(onClick = {
                scope.launch {
                    say("正在从官网同步禁限表…")
                    val o = m4json(m4("update_banlist"))
                    if (o?.optBoolean("ok") == true) {
                        val v = o.optString("version")
                        if (v.isNotEmpty()) banVersion = v
                        say("禁限表已更新（$banVersion）")
                    } else {
                        say("更新失败：${o?.optString("error")}", true)
                    }
                }
            }, modifier = Modifier.height(34.dp)) { Text("⟳ 更新禁限表", fontSize = 11.sp) }
            Spacer(Modifier.width(4.dp))
            OutlinedButton(enabled = name.isNotBlank(), onClick = {
                scope.launch {
                    val o = m4json(m4("delete", name))
                    say(if (o?.optBoolean("ok") == true) "已删除 ${o.optString("removed")}"
                        else "删除失败：${o?.optString("error")}",
                        o?.optBoolean("ok") != true)
                    cards = emptyList()
                    info = emptyMap()
                    refreshDecks()
                }
            }, modifier = Modifier.height(34.dp)) { Text("删除", fontSize = 11.sp) }
        }

        Spacer(Modifier.height(4.dp))
        // 牌组状态行（桌面口径）
        Text(dstat?.optString("text") ?: "（空卡组）", fontSize = 11.sp,
            fontWeight = FontWeight.Bold, maxLines = 2,
            color = if (dstat?.optBoolean("bad") == true) Color(0xFFFF6B6B)
            else if (dstat?.optInt("total") == 50) Color(0xFF7DD87D) else Color(0xFFA8B0BE))
        Text(status, fontSize = 10.sp, maxLines = 2,
            color = if (bad) Color(0xFFFF6B6B) else Color(0xFFB0B8C4))
        Spacer(Modifier.height(4.dp))

        // 50 个固定槽：点=移除一张、长按=详情（桌面对应左键/右键）
        DeckSlotGrid(
            ids = cards,
            info = info,
            banMap = banMap,
            imgDir = imgDir,
            onRemoveAt = { i ->
                if (i in cards.indices) {
                    val cid = cards[i]
                    cards = cards.toMutableList().also { it.removeAt(i) }
                    say("已移除一张 $cid｜共 ${cards.size} 张")
                }
            },
            onDetail = { cid -> detail = info[cid] ?: M4Card(cid = cid, name = cid) },
        )
    }

    detail?.let { c ->
        CardDetailDialog(
            cid = c.cid,
            initial = c,
            imgDir = imgDir,
            onAdd = null,
            onClose = { detail = null; stack = emptyList() },
            onAdded = { detail = null; stack = emptyList() },
            nav = M4DetailNav(
                canBack = stack.isNotEmpty(),
                onJump = { id ->
                    if (detail != null) stack = stack + detail!!
                    detail = M4Card(cid = id)
                },
                onBack = if (stack.isNotEmpty()) {
                    {
                        detail = stack.last()
                        stack = stack.dropLast(1)
                    }
                } else null,
            ),
        )
    }
    if (picking) {
        DeckPickDialog(decks, { picking = false }) { fn -> picking = false; openDeck(fn) }
    }
    if (naming) {
        AlertDialog(
            onDismissRequest = { naming = false },
            confirmButton = {
                TextButton(onClick = {
                    val n = newName.trim()
                    naming = false
                    if (n.isEmpty()) {
                        say("名字不能为空", true)
                    } else {
                        name = n.removeSuffix(".txt")
                        cards = emptyList()
                        info = emptyMap()
                        say("新卡组「$name」：点「＋ 加卡」开始加卡（记得「保存」）")
                    }
                }) { Text("新卡组") }
            },
            dismissButton = { TextButton(onClick = { naming = false }) { Text("取消") } },
            title = { Text("新卡组", fontSize = 14.sp) },
            text = {
                OutlinedTextField(value = newName, onValueChange = { newName = it },
                    label = { Text("牌组名", fontSize = 11.sp) }, singleLine = true,
                    modifier = Modifier.fillMaxWidth())
            },
        )
    }
}

/** 固定 50 槽的卡组区（桌面 `_refresh_current` 建 50 个槽，加入/移除不跳布局）。 */
@Composable
private fun DeckSlotGrid(
    ids: List<String>,
    info: Map<String, M4Card>,
    banMap: Map<String, M4Ban>,
    imgDir: String,
    onRemoveAt: (Int) -> Unit,
    onDetail: (String) -> Unit,
) {
    val rows = (50 + DECK_SLOT_COLS - 1) / DECK_SLOT_COLS
    LazyColumn(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(3.dp)) {
        items(rows, key = { it }) { r ->
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                for (col in 0 until DECK_SLOT_COLS) {
                    val i = r * DECK_SLOT_COLS + col
                    val cid = ids.getOrNull(i)
                    DeckSlot(
                        cid = cid,
                        card = cid?.let { info[it] },
                        ban = cid?.let { banMap[it] },
                        imgDir = imgDir,
                        onRemove = { onRemoveAt(i) },
                        onDetail = { cid?.let(onDetail) },
                        modifier = Modifier.weight(1f),
                    )
                }
            }
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun DeckSlot(
    cid: String?,
    card: M4Card?,
    ban: M4Ban?,
    imgDir: String,
    onRemove: () -> Unit,
    onDetail: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val banTxt = when {
        ban == null -> ""
        ban.kind == "banned" -> "禁止"
        else -> ban.mark
    }
    val frame = when {
        cid == null -> Color(0xFF2A3040)
        banTxt == "禁止" -> Color(0xFFFF6B6B)
        banTxt.isNotEmpty() -> Color(0xFFFFA94D)
        else -> Color(0xFF4A5468)
    }
    Box(
        modifier
            .aspectRatio(0.674f)                      // 卡图 213:316
            .clip(RoundedCornerShape(3.dp))
            .background(Color(0xFF2A3040))
            .border(1.dp, frame, RoundedCornerShape(3.dp))
            .combinedClickable(onClick = onRemove, onLongClick = onDetail),
    ) {
        if (cid == null) {
            Text("空", fontSize = 9.sp, color = Color(0xFF7A8494),
                modifier = Modifier.align(Alignment.Center))
        } else {
            CardFace(
                dir = imgDir, rel = card?.img ?: "", line1 = "", line2 = "",
                modifier = Modifier.fillMaxSize(), reqW = 140,
            )
            if (banTxt.isNotEmpty()) {
                Text(banTxt, fontSize = 7.sp, color = Color(0xFFFFFFFF), maxLines = 1,
                    modifier = Modifier.align(Alignment.TopStart)
                        .background(if (banTxt == "禁止") Color(0xCCD32F2F) else Color(0xCCEF6C00))
                        .padding(horizontal = 2.dp))
            }
        }
    }
}

@Composable
private fun DeckPickDialog(
    decks: List<Pair<String, Int>>,
    onClose: () -> Unit,
    onPick: (String) -> Unit,
) {
    AlertDialog(
        onDismissRequest = onClose,
        confirmButton = { TextButton(onClick = onClose) { Text("关闭") } },
        title = { Text("载入卡组（${decks.size}）", fontSize = 14.sp) },
        text = {
            LazyColumn(Modifier.heightIn(max = 340.dp)) {
                items(decks) { (n, k) ->
                    Text("$n　$k 张", fontSize = 12.sp, maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.fillMaxWidth()
                            .clickable { onPick(n) }
                            .padding(vertical = 8.dp))
                }
            }
        },
    )
}
