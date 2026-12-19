package com.wsgame.mobile

import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectDragGesturesAfterLongPress
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.zIndex
import kotlinx.coroutines.delay
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.roundToInt

/**
 * [M3c] 演出与交互增强：
 *
 * * [DamageReveal] —— 伤害/触发检查的**逐张翻牌**演出（自动播放，可跳过；随时可确认）；
 * * [ReorderDragList] —— 卡牌顺序的**长按拖动**排序（另有 ↑↓ 兜底，手抖也能用）；
 * * [FlashBar] —— 非阻塞提示（`show_flipped` 等 `seq=-1` 的消息）的展示条。
 *
 * 原则：**任何演出都不能拖住引擎** —— 引擎线程在等 `answer()`，
 * 所以「确认」按钮永远立即可用，动画只是陪伴。
 */

/** 逐张翻牌演出。[seq] 用请求序号做 key（payload 每次重组都是新对象，不能当 remember key）。 */
@Composable
fun DamageReveal(seq: Int, p: JSONObject, imgDir: String, onAnswer: (String) -> Unit) {
    val cards = p.optJSONArray("cards")
    val total = cards?.length() ?: 0
    val n = p.optInt("n", 0)
    val src = p.optString("source_name")
    val title = p.optString("title")
    val canceled = p.optBoolean("canceled")
    val levelUp = p.optBoolean("level_up")
    val victim = p.optString("victim_name")

    var revealed by remember(seq) { mutableStateOf(0) }
    LaunchedEffect(seq) {
        // 首张前留白 1.5s：看得见「还没翻」（也让玩家有时间反应），之后每 0.7s 一张
        revealed = 0
        delay(2500)
        var i = 1
        revealed = 1
        while (i < total) {
            delay(700)
            i += 1
            revealed = i
        }
    }

    // 一切**结算结果**都等这组牌翻完再显示（用户口径：红字伤害、取消、升级都不能提前）——
    // 否则「没翻就知道结果」，翻牌同样失去意义。翻牌期间只显示牌本身（+ 中性 title）。
    val done = revealed >= total
    Column(Modifier.fillMaxWidth()) {
        if (title.isNotEmpty()) Text(title, fontSize = 13.sp)
        if (done && n > 0) {
            Text(
                "$src 造成 $n 点伤害" + (if (victim.isNotEmpty()) " → $victim" else ""),
                fontSize = 16.sp, fontWeight = FontWeight.Bold,
                color = if (canceled) Color(0xFF9AA0AD) else Color(0xFFFF6B6B),
            )
        }
        if (done) {
            if (canceled) Text("（伤害已取消）", fontSize = 12.sp, color = Color(0xFF7DD87D))
            if (levelUp) {
                Text("★ 升级！", fontSize = 14.sp, fontWeight = FontWeight.Bold,
                    color = Color(0xFFEF6C00))
            }
        }
        if (total > 0) {
            // 不预告总数（用户口径：一张一张来，别先把「翻几张」摆出来）
            Spacer(Modifier.height(4.dp))
            RevealGrid(cards, revealed, imgDir)
        }
        Spacer(Modifier.height(6.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Button(onClick = { onAnswer("""{"ok":true}""") }) { Text("确认") }
            Spacer(Modifier.width(8.dp))
            if (revealed < total) {
                OutlinedButton(onClick = { revealed = total }) { Text("全部翻开") }
            }
        }
    }
}

/**
 * 「翻开至多 N 张」（kind `reveal_up_to`）—— 与桌面 `_show_reveal_dialog`（tkui.py:3891）一致：
 * **点一次「翻开」翻一张**（不是先选数量再一次性全翻），点「结束」把**已翻张数** k 回传。
 */
@Composable
fun RevealUpTo(seq: Int, p: JSONObject, imgDir: String, onAnswer: (String) -> Unit) {
    val cards = p.optJSONArray("cards")
    val max = p.optInt("n", 0)
    val prompt = p.optString("prompt")
    var flipped by remember(seq) { mutableStateOf(0) }
    Column(Modifier.fillMaxWidth()) {
        if (prompt.isNotEmpty()) Text(prompt, fontSize = 13.sp)
        Text("最多可翻 " + max + " 张｜已翻 " + flipped, fontSize = 11.sp, color = Color(0xFFB0B8C4))
        Spacer(Modifier.height(4.dp))
        RevealGrid(cards, flipped, imgDir)          // 已翻的显示卡面、未翻的显示卡背
        Spacer(Modifier.height(6.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Button(enabled = flipped < max, onClick = { flipped += 1 }) { Text("翻开") }
            Spacer(Modifier.width(8.dp))
            OutlinedButton(onClick = { onAnswer("""{"k":$flipped}""") }) { Text("结束") }
        }
    }
}

/**
 * 触发检查（kind `confirm_flipped`）：**不演出、不摆卡背** —— 直接把翻出的卡列出来 + 「确认」。
 *
 * 用户口径（2026-09-27）：触发检查只是确认「翻出了什么」，没有逐张翻的必要；
 * 逐张翻（含末尾那张卡背）只留给**伤害判定**（`damage`）。
 */
@Composable
fun RevealDirect(seq: Int, p: JSONObject, imgDir: String, onAnswer: (String) -> Unit) {
    val cards = p.optJSONArray("cards")
    val title = p.optString("title")
    Column(Modifier.fillMaxWidth()) {
        if (title.isNotEmpty()) Text(title, fontSize = 13.sp)
        Spacer(Modifier.height(4.dp))
        RevealAll(cards, imgDir)
        Spacer(Modifier.height(6.dp))
        Button(onClick = { onAnswer("""{"ok":true}""") }) { Text("确认") }
    }
}

/** 直接把全部卡列出来（不逐张、不卡背）。 */
@Composable
private fun RevealAll(cards: JSONArray?, imgDir: String) {
    if (cards == null) return
    val list = (0 until cards.length()).map { cards.optJSONObject(it) ?: JSONObject() }
    Column {
        for (row in list.chunked(5)) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                for (c in row) {
                    CardFace(
                        dir = imgDir, rel = c.optString("img"),
                        line1 = c.optString("name").take(10),
                        line2 = "Lv${c.optInt("lv")} ${c.optInt("pw")}",
                        modifier = Modifier.weight(1f).height(104.dp), reqW = 220,
                    )
                }
                for (i in row.size until 5) Spacer(Modifier.weight(1f))
            }
            Spacer(Modifier.height(3.dp))
        }
    }
}

/**
 * 翻牌网格：**已翻出的卡 + 末尾最多一张卡背**。
 *
 * 用户口径（2026-09-27）：不能预先把全部张数摆成卡背 —— 例如受 3 点伤害却先显示两张背面，
 * 很容易猜出第二张是高潮卡（伤害会被取消），翻牌就失去意义；**但当前待翻的那一张可以显示卡背**，
 * 这样既保留「翻牌」的观感，又不泄露后面还有几张。
 */
@Composable
private fun RevealGrid(cards: JSONArray?, revealed: Int, imgDir: String) {
    if (cards == null) return
    val all = (0 until cards.length()).map { cards.optJSONObject(it) ?: JSONObject() }
    val cells = ArrayList<JSONObject?>()
    all.take(revealed.coerceIn(0, all.size)).forEach { cells.add(it) }
    if (revealed < all.size) cells.add(null)          // 只有「下一张」画卡背
    Column {
        for (row in cells.chunked(5)) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                for (c in row) {
                    if (c == null) {
                        CardBack(Modifier.weight(1f).height(104.dp))
                    } else {
                        CardFace(
                            dir = imgDir, rel = c.optString("img"),
                            line1 = c.optString("name").take(10),
                            line2 = "Lv${c.optInt("lv")} ${c.optInt("pw")}",
                            modifier = Modifier.weight(1f).height(104.dp), reqW = 220,
                        )
                    }
                }
                for (i in row.size until 5) Spacer(Modifier.weight(1f))
            }
            Spacer(Modifier.height(3.dp))
        }
    }
}

/**
 * 长按拖动排序（卡数少，用普通 Column，行高固定便于算目标位）。
 *
 * [order] 是 nid 的有序列表（全排列）；拖动或点 ↑↓ 后通过 [onChange] 回传新顺序。
 */
@Composable
fun ReorderDragList(
    cards: JSONArray?,
    order: List<Int>,
    imgDir: String,
    onChange: (List<Int>) -> Unit,
) {
    if (cards == null) return
    val byNid = HashMap<Int, JSONObject>()
    for (i in 0 until cards.length()) {
        val c = cards.optJSONObject(i) ?: continue
        byNid[c.optInt("nid", i)] = c
    }
    val rowDp = 68.dp
    val rowPx = with(LocalDensity.current) { rowDp.toPx() }
    var dragIdx by remember { mutableStateOf(-1) }
    var dragDy by remember { mutableStateOf(0f) }

    fun move(from: Int, to: Int) {
        if (from == to || from !in order.indices || to !in order.indices) return
        val l = order.toMutableList()
        val v = l.removeAt(from)
        l.add(to, v)
        onChange(l)
    }

    Column(Modifier.fillMaxWidth()) {
        order.forEachIndexed { idx, nid ->
            val c = byNid[nid] ?: return@forEachIndexed
            val dragging = dragIdx == idx
            Row(
                Modifier.fillMaxWidth().height(rowDp)
                    .offset { if (dragging) IntOffset(0, dragDy.roundToInt()) else IntOffset.Zero }
                    .zIndex(if (dragging) 1f else 0f)
                    .background(
                        if (dragging) Color(0x33FF9800) else Color(0x11000000),
                        RoundedCornerShape(6.dp),
                    )
                    .padding(3.dp)
                    .pointerInput(nid, order) {
                        detectDragGesturesAfterLongPress(
                            onDragStart = { dragIdx = idx; dragDy = 0f },
                            onDragEnd = {
                                val target = (idx + (dragDy / rowPx).roundToInt())
                                    .coerceIn(0, order.size - 1)
                                dragIdx = -1; dragDy = 0f
                                move(idx, target)
                            },
                            onDragCancel = { dragIdx = -1; dragDy = 0f },
                            onDrag = { _, d -> dragDy += d.y },
                        )
                    },
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("${idx + 1}", fontSize = 11.sp, color = Color(0xFFB0B8C4),
                    modifier = Modifier.width(18.dp))
                CardImage(imgDir, c.optString("img"), Modifier.width(40.dp).height(56.dp), 120)
                Spacer(Modifier.width(4.dp))
                Text(cardLabelText(c), fontSize = 12.sp, modifier = Modifier.weight(1f))
                TextButton(onClick = { move(idx, idx - 1) }, enabled = idx > 0) { Text("↑") }
                TextButton(onClick = { move(idx, idx + 1) },
                    enabled = idx < order.size - 1) { Text("↓") }
            }
        }
    }
}

/** 非阻塞提示条（`show_flipped` 等）：显示最近一条，卡图 + 标题。 */
@Composable
fun FlashBar(flash: JSONArray?, imgDir: String) {
    if (flash == null || flash.length() == 0) return
    val last = flash.optJSONObject(flash.length() - 1) ?: return
    val pl = last.optJSONObject("payload") ?: return
    val title = pl.optString("title")
    val cards = pl.optJSONArray("cards")
    if (title.isEmpty() && (cards == null || cards.length() == 0)) return
    Card(Modifier.fillMaxWidth().padding(horizontal = 4.dp)) {
        Row(Modifier.padding(6.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("翻牌", fontSize = 10.sp, color = Color(0xFFB0B8C4))
            Spacer(Modifier.width(6.dp))
            if (title.isNotEmpty()) {
                Text(title, fontSize = 11.sp, modifier = Modifier.weight(1f))
            }
            if (cards != null) {
                for (i in 0 until minOf(cards.length(), 5)) {
                    val c = cards.optJSONObject(i) ?: continue
                    CardImage(imgDir, c.optString("img"),
                        Modifier.width(26.dp).height(36.dp).padding(end = 2.dp), 80)
                }
            }
        }
    }
}

/** 弹窗列表里那张卡的文本标签（与 M3Req.kt 的 `cardLabel` 同规则，供本文件的拖拽列表用）。 */
private fun cardLabelText(c: JSONObject): String {
    val sb = StringBuilder(c.optString("name"))
    val lv = c.optInt("lv", -1)
    val cost = c.optInt("cost", -1)
    val pw = c.optInt("pw", -1)
    if (lv >= 0) sb.append("  Lv$lv")
    if (cost >= 0) sb.append(" 费$cost")
    if (pw > 0) sb.append(" ${pw}")
    return sb.toString()
}
