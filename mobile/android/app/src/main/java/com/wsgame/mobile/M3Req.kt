package com.wsgame.mobile

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.Checkbox
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONArray
import org.json.JSONObject

/**
 * [M3] 通用决策弹窗：把引擎经 `ProxyController` 发来的每一种 `kind` 都渲染成可点的 UI。
 *
 * 设计原则：**任何一种 kind 都必须有出口**（最差也有「确认」兜底），
 * 否则引擎线程会永远等下去（本地房间无超时兜底）。kind ↔ payload ↔ 响应字段
 * 与 `ws/proxy.py::ProxyController` 一一对应，见 `mobile/README.md` 的 M3 章节。
 */
@Composable
fun ReqPanel(req: JSONObject, imgDir: String, onAnswer: (String) -> Unit,
             onPickAttacker: ((Int) -> Unit)? = null) {
    val seq = req.optInt("seq", -1)
    val kind = req.optString("kind")
    val p = req.optJSONObject("payload") ?: JSONObject()
    val prompt = p.optString("prompt").ifEmpty { p.optString("text") }
    val cards = p.optJSONArray("cards")

    var sel by remember(seq) { mutableStateOf(setOf<Int>()) }
    var pick by remember(seq) { mutableStateOf(-1) }
    var order by remember(seq) { mutableStateOf(listOf<Int>()) }
    var num by remember(seq) { mutableStateOf(0) }

    fun toggle(k: Int) {
        sel = if (sel.contains(k)) sel - k else sel + k
    }

    Card(Modifier.fillMaxWidth().padding(4.dp)) {
        Column(Modifier.padding(10.dp)) {
            Text("请求：$kind", fontSize = 12.sp, color = Color(0xFFB0B8C4))
            if (prompt.isNotEmpty()) {
                Spacer(Modifier.height(4.dp))
                Text(prompt, fontSize = 15.sp)
            }
            Spacer(Modifier.height(8.dp))

            when (kind) {
                "ask_yes_no" -> Row {
                    Button(onClick = { onAnswer("""{"yes":true}""") }) { Text("是") }
                    Spacer(Modifier.width(8.dp))
                    OutlinedButton(onClick = { onAnswer("""{"yes":false}""") }) { Text("否") }
                }

                "choose_cards" -> {
                    val nmin = p.optInt("nmin", 0)
                    val nmax = p.optInt("nmax", 0)
                    Text("选 $nmin${if (nmax > 0) "–$nmax" else "+"} 张（已选 ${sel.size}）",
                        fontSize = 12.sp)
                    CardList(cards, sel, imgDir) { toggle(it) }
                    Spacer(Modifier.height(6.dp))
                    Row {
                        Button(enabled = sel.size >= nmin && (nmax <= 0 || sel.size <= nmax),
                            onClick = {
                                val ids = sel.sorted().joinToString(",")
                                onAnswer("""{"nids":[$ids]}""")
                            }) { Text("确定") }
                        Spacer(Modifier.width(8.dp))
                        OutlinedButton(onClick = { sel = setOf() }) { Text("清空") }
                    }
                }

                "choose_option" -> {
                    val opts = p.optJSONArray("options") ?: JSONArray()
                    Column {
                        for (i in 0 until opts.length()) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                RadioButton(selected = pick == i, onClick = { pick = i })
                                Text(opts.optString(i), fontSize = 14.sp)
                            }
                        }
                    }
                    Button(enabled = pick >= 0, onClick = { onAnswer("""{"idx":$pick}""") }) {
                        Text("确定")
                    }
                }

                "choose_trait" -> {
                    val tr = p.optJSONArray("traits") ?: JSONArray()
                    Column {
                        for (i in 0 until tr.length()) {
                            val name = tr.optString(i)
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                RadioButton(selected = pick == i, onClick = { pick = i })
                                Text(name, fontSize = 14.sp)
                            }
                        }
                    }
                    Button(enabled = pick >= 0, onClick = {
                        onAnswer(JSONObject().put("trait", tr.optString(pick)).toString())
                    }) { Text("确定") }
                }

                "choose_open_position" -> {
                    val cands = p.optJSONArray("cands") ?: JSONArray()
                    Text(p.optString("cid"), fontSize = 12.sp)
                    Row {
                        for (i in 0 until cands.length()) {
                            val pos = cands.optInt(i)
                            Button(onClick = { onAnswer("""{"pos":$pos}""") },
                                modifier = Modifier.padding(end = 6.dp)) { Text("位置 $pos") }
                        }
                    }
                }

                "reveal_up_to" -> RevealUpTo(seq, p, imgDir, onAnswer)

                "choose_number", "ask_number" -> {
                    val max = if (kind == "choose_number") p.optInt("max", 0) else p.optInt("max", 99)
                    val min = p.optInt("min", 0)
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        OutlinedButton(onClick = { if (num > min) num-- }) { Text("−") }
                        Text("  $num  ", fontSize = 18.sp)
                        OutlinedButton(onClick = { if (num < max) num++ }) { Text("+") }
                        Spacer(Modifier.width(10.dp))
                        Text("范围 $min–$max", fontSize = 12.sp)
                    }
                    Spacer(Modifier.height(6.dp))
                    Button(onClick = {
                        onAnswer(JSONObject().put("n", num).toString())
                    }) { Text("确定") }
                }

                "reorder_cards" -> {
                    val base = remember(seq) { nids(cards) }
                    var ord by remember(seq) { mutableStateOf(base) }
                    Text("长按一行可拖动排序；也可用 ↑↓ 微调", fontSize = 12.sp)
                    ReorderDragList(cards, ord, imgDir) { ord = it }
                    Spacer(Modifier.height(6.dp))
                    Row {
                        Button(onClick = {
                            onAnswer("""{"nids":[${ord.joinToString(",")}]}""")
                        }) { Text("确定") }
                        Spacer(Modifier.width(8.dp))
                        OutlinedButton(onClick = { ord = base }) { Text("重置") }
                    }
                }

                "choose_order" -> {
                    val titles = p.optJSONArray("titles") ?: JSONArray()
                    val n = p.optInt("n", titles.length())
                    Text("按执行顺序点击（已选 ${order.size}/$n）", fontSize = 12.sp)
                    Column {
                        for (i in 0 until minOf(titles.length(), n)) {
                            val idx = order.indexOf(i)
                            OutlinedButton(onClick = {
                                order = if (idx >= 0) order - i else order + i
                            }, modifier = Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
                                Text((if (idx >= 0) "${idx + 1}. " else "") + titles.optString(i),
                                    fontSize = 13.sp)
                            }
                        }
                    }
                    Button(enabled = order.size == n,
                        onClick = { onAnswer("""{"order":[${order.joinToString(",")}]}""") }) {
                        Text("确定")
                    }
                }

                "mulligan" -> {
                    Text("选要换掉的手牌（已选 ${sel.size}）", fontSize = 12.sp)
                    HandList(p.optJSONArray("hand"), sel, imgDir) { toggle(it) }
                    Spacer(Modifier.height(6.dp))
                    Row {
                        Button(onClick = {
                            onAnswer("""{"swap":[${sel.sorted().joinToString(",")}]}""")
                        }) { Text(if (sel.isEmpty()) "不换" else "换这 ${sel.size} 张") }
                    }
                }

                "clock" -> {
                    Text("是否使用时计（选 1 张手牌放入时计区）", fontSize = 13.sp)
                    HandList(p.optJSONArray("hand"), setOf(pick), imgDir) { pick = it }
                    Spacer(Modifier.height(6.dp))
                    Row {
                        Button(enabled = pick >= 0, onClick = {
                            onAnswer("""{"yes":true,"idx":$pick}""")
                        }) { Text("使用") }
                        Spacer(Modifier.width(8.dp))
                        OutlinedButton(onClick = { onAnswer("""{"yes":false,"idx":0}""") }) {
                            Text("不用")
                        }
                    }
                }

                "levelup", "climax", "choose_encore_event" -> {
                    if (kind == "levelup") Text("升级：从时计区选 1 张进等级区", fontSize = 13.sp)
                    if (kind == "climax") Text("是否把高潮卡放入高潮区", fontSize = 13.sp)
                    CardList(cards, setOf(pick), imgDir) { pick = it }
                    val labels = p.optJSONArray("labels")
                    if (labels != null) {
                        Column {
                            for (i in 0 until labels.length()) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    RadioButton(selected = pick == i, onClick = { pick = i })
                                    Text(labels.optString(i).take(60), fontSize = 13.sp)
                                }
                            }
                        }
                    }
                    Spacer(Modifier.height(6.dp))
                    Row {
                        Button(enabled = pick >= 0, onClick = { onAnswer("""{"idx":$pick}""") }) {
                            Text("确定")
                        }
                        if (kind != "levelup") {
                            Spacer(Modifier.width(8.dp))
                            OutlinedButton(onClick = {
                                // climax：-1 = 不开潮；choose_encore_event：idx == len(events) = 都不处理
                                val skip = if (kind == "choose_encore_event") {
                                    val lb = p.optJSONArray("labels")
                                    if (lb != null) lb.length() else (cards?.length() ?: 0)
                                } else -1
                                onAnswer("""{"idx":$skip}""")
                            }) { Text("跳过") }
                        }
                    }
                }

                "discard" -> {
                    val need = p.optInt("n", 0)
                    Text("手牌超限：选 $need 张丢弃（已选 ${sel.size}）", fontSize = 13.sp)
                    HandList(cards, sel, imgDir) { toggle(it) }
                    Spacer(Modifier.height(6.dp))
                    Button(enabled = sel.size == need, onClick = {
                        onAnswer("""{"idxs":[${sel.sorted().joinToString(",")}]}""")
                    }) { Text("确定") }
                }

                "attack" -> {
                    // ⚠️ 这里**不再列攻击者的方式按钮**：攻击方式统一走「点场上角色 → 弹窗」
                    //   （M3Section.slotTap + 攻击确认窗）。原先两边都弹，用户看到的是旧的列表弹窗
                    //   （他反馈「还是和原来一致」）。本分支只做提示 + 保留协议要求的「不攻击」出口。
                    val arr = p.optJSONArray("attackers") ?: JSONArray()
                    Column {
                        Text("攻击阶段：点击己方前排角色（或下面列出的角色）选择攻击方式",
                            fontSize = 13.sp)
                        // 与「点场上角色」等价的通路：点这里同样进入攻击确认窗
                        // （点场上的路径若被其它手势吃掉，至少还有这条，不会卡住）。
                        for (i in 0 until arr.length()) {
                            val a = arr.optJSONObject(i) ?: continue
                            val pos = a.optInt("pos", -1)
                            val f = a.optString("facing")
                            val noF = f.isEmpty() || f == "null"
                            OutlinedButton(
                                onClick = { onPickAttacker?.invoke(pos) },
                                modifier = Modifier.fillMaxWidth().padding(vertical = 2.dp),
                            ) {
                                Text("${a.optString("name")}  力量 ${a.optInt("pw")} / 魂 ${a.optInt("sl")}"
                                        + (if (noF) "  → 无对位（直击）" else "  → 对位：$f"),
                                    fontSize = 12.sp)
                            }
                        }
                        Text("可攻击角色 ${arr.length()} 张", fontSize = 11.sp, color = Color(0xFF9AA0AD))
                        Spacer(Modifier.height(6.dp))
                        OutlinedButton(onClick = { onAnswer("""{"pos":-1,"type":"direct"}""") }) {
                            Text("不攻击")
                        }
                    }
                }

                "counter" -> {
                    val a = p.optJSONObject("attacker") ?: JSONObject()
                    val d = p.optJSONObject("defender") ?: JSONObject()
                    Text("${a.optString("name")}（${a.optInt("pw")}）攻击 "
                            + "${d.optString("name")}（${d.optInt("pw")}）", fontSize = 13.sp)
                    val backs = p.optJSONArray("backups") ?: JSONArray()
                    if (backs.length() == 0) {
                        Text("没有可用助太刀", fontSize = 12.sp)
                    } else {
                        Column {
                            for (i in 0 until backs.length()) {
                                val b = backs.optJSONObject(i) ?: continue
                                val c = b.optJSONObject("card") ?: JSONObject()
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    RadioButton(selected = pick == i, onClick = { pick = i })
                                    Text("${c.optString("name")}  +${b.optInt("power")}"
                                            + "（费 ${b.optInt("cost")}）", fontSize = 13.sp)
                                }
                            }
                        }
                    }
                    Spacer(Modifier.height(6.dp))
                    Row {
                        Button(enabled = pick >= 0, onClick = {
                            val h = backs.optJSONObject(pick)?.optInt("hand", -1) ?: -1
                            onAnswer(JSONObject().put("yes", true).put("hand", h).toString())
                        }) { Text("使用助太刀") }
                        Spacer(Modifier.width(8.dp))
                        OutlinedButton(onClick = { onAnswer("""{"yes":false}""") }) { Text("不用") }
                    }
                }

                "encore" -> {
                    Text("${p.optString("name")} 将要离场（力量 ${p.optInt("pw")}，"
                            + "库存 ${p.optInt("stock")}）", fontSize = 13.sp)
                    Row {
                        Button(onClick = { onAnswer("""{"yes":true}""") }) { Text("再演（3 费）") }
                        Spacer(Modifier.width(8.dp))
                        OutlinedButton(onClick = { onAnswer("""{"yes":false}""") }) { Text("不") }
                    }
                }

                "exchange" -> {
                    Text("风潮交换：从卡组与手牌各选至多 1 张", fontSize = 13.sp)
                    val deck = p.optJSONArray("deck") ?: JSONArray()
                    val hand = p.optJSONArray("hand") ?: JSONArray()
                    var dPick by remember(seq) { mutableStateOf(-1) }
                    var hPick by remember(seq) { mutableStateOf(-1) }
                    Text("卡组侧", fontSize = 12.sp)
                    CardList(deck, setOf(dPick), imgDir) { dPick = it }
                    Text("手牌侧", fontSize = 12.sp)
                    CardList(hand, setOf(hPick), imgDir) { hPick = it }
                    Spacer(Modifier.height(6.dp))
                    Row {
                        Button(onClick = {
                            val dj = if (dPick >= 0) "[$dPick]" else "[]"
                            val hj = if (hPick >= 0) "[$hPick]" else "[]"
                            onAnswer("""{"deck":$dj,"hand":$hj}""")
                        }) { Text("交换") }
                        Spacer(Modifier.width(8.dp))
                        OutlinedButton(onClick = { onAnswer("""{"deck":[],"hand":[]}""") }) {
                            Text("不换")
                        }
                    }
                }

                // 触发检查：直接确认；伤害：逐张翻（含末尾一张卡背）
                "confirm_flipped" -> RevealDirect(seq, p, imgDir, onAnswer)
                "damage" -> DamageReveal(seq, p, imgDir, onAnswer)

                else -> {
                    // 兜底：未知 kind 也要能过去（否则引擎线程永远等待）
                    Text("未知请求（请截图反馈）", fontSize = 12.sp, color = Color(0xFFFF6B6B))
                    Text(p.toString().take(500), fontSize = 10.sp,
                        fontFamily = FontFamily.Monospace)
                    Spacer(Modifier.height(6.dp))
                    Button(onClick = { onAnswer("{}") }) { Text("确认（跳过）") }
                }
            }
        }
    }
}

@Composable
private fun CardList(cards: JSONArray?, sel: Set<Int>, imgDir: String, onPick: (Int) -> Unit) {
    if (cards == null) return
    Column(Modifier.fillMaxWidth().heightIn(max = 260.dp).verticalScroll(rememberScrollState())) {
        for (i in 0 until cards.length()) {
            val c = cards.optJSONObject(i) ?: continue
            val key = if (c.has("nid") && c.optInt("nid", -1) >= 0) c.optInt("nid") else i
            Row(verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier.fillMaxWidth().clickable { onPick(key) }) {
                // onCheckedChange = null ⇒ 勾选框只是显示状态，点击交给整行（用户口径：
                // 「勾选应该点击选框所在行就行，不用只按选框」）
                Checkbox(checked = sel.contains(key), onCheckedChange = null)
                CardImage(imgDir, c.optString("img"), Modifier.width(48.dp).height(66.dp), 130)
                Text(cardLabel(c), fontSize = 13.sp)
            }
        }
    }
}

@Composable
private fun HandList(cards: JSONArray?, sel: Set<Int>, imgDir: String, onPick: (Int) -> Unit) {
    if (cards == null) return
    Column(Modifier.fillMaxWidth().heightIn(max = 260.dp).verticalScroll(rememberScrollState())) {
        for (i in 0 until cards.length()) {
            val c = cards.optJSONObject(i) ?: continue
            Row(verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier.fillMaxWidth().clickable { onPick(i) }) {
                Checkbox(checked = sel.contains(i), onCheckedChange = null)
                CardImage(imgDir, c.optString("img"), Modifier.width(48.dp).height(66.dp), 130)
                Text(cardLabel(c), fontSize = 13.sp)
            }
        }
    }
}

@Composable
private fun ReorderList(cards: JSONArray?, order: List<Int>, imgDir: String, onPick: (Int) -> Unit) {
    if (cards == null) return
    Column(Modifier.fillMaxWidth().heightIn(max = 260.dp).verticalScroll(rememberScrollState())) {
        for (i in 0 until cards.length()) {
            val c = cards.optJSONObject(i) ?: continue
            val nid = c.optInt("nid", i)
            val at = order.indexOf(nid)
            Row(verticalAlignment = Alignment.CenterVertically) {
                CardImage(imgDir, c.optString("img"), Modifier.width(48.dp).height(66.dp), 130)
                OutlinedButton(onClick = { onPick(nid) },
                    modifier = Modifier.weight(1f).padding(start = 4.dp, top = 1.dp, bottom = 1.dp)) {
                    Text((if (at >= 0) "${at + 1}. " else "") + cardLabel(c), fontSize = 13.sp)
                }
            }
        }
    }
}

private fun cardLabel(c: JSONObject): String {
    val name = c.optString("name")
    val lv = c.optInt("lv", -1)
    val pw = c.optInt("pw", -1)
    val cost = c.optInt("cost", -1)
    val sl = c.optInt("sl", -1)
    val sb = StringBuilder(name)
    if (lv >= 0) sb.append("  Lv$lv")
    if (cost >= 0) sb.append(" 费$cost")
    if (pw > 0) sb.append(" ${pw}")
    if (sl >= 0) sb.append(" 魂$sl")
    val cid = c.optString("cid")
    if (cid.isNotEmpty()) sb.append("  $cid")
    return sb.toString()
}

private fun nids(cards: JSONArray?): List<Int> {
    if (cards == null) return emptyList()
    val out = ArrayList<Int>()
    for (i in 0 until cards.length()) {
        val c = cards.optJSONObject(i) ?: continue
        out.add(if (c.has("nid")) c.optInt("nid", i) else i)
    }
    return out
}
