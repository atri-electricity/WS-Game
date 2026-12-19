package com.wsgame.mobile

import android.content.res.Configuration
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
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
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.chaquo.python.Python
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

/**
 * [M3] 对战页 —— **一屏棋盘**（竖屏紧凑 / 横屏自动切换）。
 *
 * 由 `AppRoot` 从主界面进入（卡组在**主界面**选好，作为参数传进来）。
 * 操作逻辑对齐桌面单机（`ws/tkui.py`，差异见 `mobile/desktop_board_reference.md`）：
 * 出牌 = **点手牌 → 点舞台格**（两步），**再点同一张手牌 = 取消**；桌面没有拖拽/右键菜单，这里也不做。
 *
 * 布局纪律（踩过两次，别再犯）：
 * 1. 顶栏**只放「返回 + 状态」**，并且状态文字 `maxLines = 2` —— 一行塞太多中文按钮会让
 *    `weight(1f)` 的文字被挤成极窄、换行几十行，整行撑到几百 dp，把棋盘顶出屏幕；
 * 2. 高度预算（屏幕 1312×2848 @3.5 ⇒ ≈375×813dp）：竖屏 顶栏44 + 棋盘 2×(15+2×60) +
 *    手牌104 + 操作40 ≈ 440dp；横屏 813×375：顶栏36 + 棋盘 2×(14+76) + 手牌84 + 操作36 ≈ 336dp。
 */
@Composable
fun BattleScreen(dataRoot: String, deckA: String, deckB: String, onBack: () -> Unit) {
    val scope = rememberCoroutineScope()
    val landscape = LocalConfiguration.current.orientation == Configuration.ORIENTATION_LANDSCAPE
    var frame by remember { mutableStateOf<JSONObject?>(null) }
    var running by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var autoOn by remember { mutableStateOf(false) }
    var pendingPlay by remember { mutableStateOf(-1) }     // 待放置的手牌索引（-1 = 没有）
    var attackPos by remember { mutableStateOf(-1) }       // 攻击确认窗选中的我方格子（-1 = 关）
    var moveFrom by remember { mutableStateOf(-1) }        // 换位：已选中的己方角色位置（-1 = 没有）
    var note by remember { mutableStateOf("未开局") }
    var tick by remember { mutableStateOf(0) }
    var imgDir by remember { mutableStateOf("") }
    var zoneView by remember { mutableStateOf<Pair<Int, String>?>(null) }
    var logOpen by remember { mutableStateOf(false) }

    fun call(fn: String, vararg args: Any?): String = py3(fn, *args)

    LaunchedEffect(Unit) {
        val js = withContext(Dispatchers.IO) {
            runCatching { call("init", dataRoot) }.getOrDefault("{}")
        }
        if (JSONObject(js).optBoolean("ok")) {
            val inf = withContext(Dispatchers.IO) {
                runCatching { call("info") }.getOrDefault("{}")
            }
            val io = runCatching { JSONObject(inf) }.getOrNull()
            imgDir = io?.optString("img_dir") ?: ""
            note = "卡池 ${io?.optInt("cards") ?: 0} 张"
            val st = withContext(Dispatchers.IO) {
                runCatching { call("state", 20) }.getOrDefault("{}")
            }
            val so = runCatching { JSONObject(st) }.getOrNull()
            if (so?.optBoolean("running") == true) {
                frame = so
                running = true
                note = "接管进行中的对局"
            }
        } else {
            note = "初始化失败：$js"
        }
    }

    LaunchedEffect(running) {
        while (running) {
            val js = withContext(Dispatchers.IO) {
                runCatching { call("state", 60) }.getOrDefault("{}")
            }
            val o = runCatching { JSONObject(js) }.getOrNull()
            if (o != null) {
                tick += 1
                frame = o
                autoOn = o.optBoolean("auto", autoOn)
                val err = o.optString("error")
                if (err.isNotEmpty()) note = "错误：$err"
                if (o.optJSONObject("over") != null) {
                    val w = (o.optJSONObject("over") ?: JSONObject()).optString("winner")
                    note = if (w.isEmpty() || w == "null") "对局结束：平局" else "对局结束：$w 获胜"
                    running = false
                }
            }
            delay(if (o?.optJSONObject("req") != null) 250 else 550)
        }
    }

    LaunchedEffect(running) {
        while (!running) {
            delay(2000)
            val st = withContext(Dispatchers.IO) {
                runCatching { call("state", 20) }.getOrDefault("{}")
            }
            val so = runCatching { JSONObject(st) }.getOrNull() ?: continue
            if (so.optBoolean("running") == true) {
                frame = so
                running = true
                note = "接管进行中的对局"
            }
        }
    }

    fun sendOp(obj: JSONObject) {
        pendingPlay = -1
        scope.launch {
            withContext(Dispatchers.IO) { runCatching { call("op", obj.toString()) } }
        }
    }

    fun startGame() {
        busy = true
        note = "开局中…"
        scope.launch {
            val r = withContext(Dispatchers.IO) {
                runCatching { call("start", deckA, deckB, 0, false) }.getOrDefault("{}")
            }
            val o = runCatching { JSONObject(r) }.getOrNull()
            busy = false
            if (o?.optBoolean("ok") == true) {
                note = "开局：${o.optString("deck_a")} vs ${o.optString("deck_b")}"
                running = true
            } else {
                note = "开局失败：${o?.optString("error")}"
            }
        }
    }

    val req = frame?.optJSONObject("req")
    val over = frame?.optJSONObject("over")
    val snap = frame?.optJSONObject("snap")
    val me = snap?.optJSONObject("me")
    val you = snap?.optJSONObject("you")
    val actions = frame?.optJSONObject("actions")
    val main = frame?.optBoolean("main") == true
    val logs = frame?.optJSONArray("logs")
    val slotH = if (landscape) 62.dp else 60.dp

    /** 舞台格点击：桌面同款三态 —— 放牌 / 点己方角色进入移动 / 点目标格完成（再点自己取消）。 */
    fun slotTap(pos: Int, occupied: Boolean) {
        when {
            // ★ 攻击：引擎发来 `attack` 请求时点**己方已占位**角色 → 按该角色的合法 types 弹窗，
            //   选完用 `answer` 应答（手机端引擎的 op 流没有 attack，见 `m3_room.py:13/450`）。
            req?.optString("kind") == "attack" && occupied -> {
                // 诊断：点角色时把关键信息写到状态行，便于定位「点了没反应」。
                val n = req.optJSONObject("payload")?.optJSONArray("attackers")?.length() ?: -1
                note = "点角色 pos=$pos（请求 attack，可攻击 $n 张）"
                attackPos = pos
            }
            pendingPlay >= 0 -> {
                if (occupied) note = "该位置已有角色"
                else sendOp(JSONObject().put("kind", "play")
                    .put("hand_idx", pendingPlay).put("pos", pos))
            }
            moveFrom < 0 -> {
                if (occupied) {
                    moveFrom = pos
                    note = "点目标格换位／移动（再点它取消）"
                }
            }
            moveFrom == pos -> {
                moveFrom = -1
                note = "已取消"
            }
            else -> {
                // 目标已占 = 交换、空位 = 移动（引擎判定；桌面注释同款）
                sendOp(JSONObject().put("kind", "move").put("frm", moveFrom).put("to", pos))
                moveFrom = -1
            }
        }
    }

    Column(Modifier.fillMaxSize()) {
        // ---------------------------------------------------------- 顶栏（返回 + 状态，状态限 2 行）
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            OutlinedButton(onClick = onBack, modifier = Modifier.height(36.dp)) {
                Text("◀", fontSize = 13.sp)
            }
            Spacer(Modifier.width(8.dp))
            Text(
                note + "｜帧" + tick + "｜阶段 " + (frame?.optString("phase") ?: "-")
                        + "｜请求 " + (req?.optString("kind") ?: "-"),
                fontSize = 10.sp, color = Color(0xFF9AA0AD),
                maxLines = 2, modifier = Modifier.weight(1f),
            )
            if (main) {
                OutlinedButton(enabled = running && !busy, onClick = {
                    autoOn = !autoOn
                    scope.launch {
                        withContext(Dispatchers.IO) { runCatching { call("auto", autoOn) } }
                    }
                }, modifier = Modifier.height(32.dp)) {
                    Text(if (autoOn) "托管中" else "托管", fontSize = 10.sp)
                }
            }
        }

        FlashBar(frame?.optJSONArray("flash"), imgDir)

        // ---------------------------------------------------------- 未开局：一个明确的开始入口
        if (!running) {
            Card(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
                Column(Modifier.padding(12.dp)) {
                    Text(if (over != null) note else "选好卡组后开始对局",
                        fontSize = 13.sp, fontWeight = FontWeight.Bold)
                    Spacer(Modifier.height(4.dp))
                    Text("我方：" + shortName(deckA) + "　对手：" + shortName(deckB),
                        fontSize = 11.sp, color = Color(0xFFB0B8C4))
                    Spacer(Modifier.height(8.dp))
                    Button(enabled = !busy, onClick = { startGame() },
                        modifier = Modifier.fillMaxWidth().height(44.dp)) {
                        Text(if (busy) "开局中…" else "▶ 开始对局", fontSize = 15.sp)
                    }
                }
            }
        }

    /** 按 `pos` 字段从舞台数组里取该格（**stage 数组不按位置索引**，同 `BoardSide.byPos`）。 */
    fun stageCell(side: JSONObject?, pos: Int): JSONObject? {
        val arr = side?.optJSONArray("stage") ?: return null
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            if (o.optInt("pos", -1) == pos) return o
        }
        return null
    }

    /** 应答当前决策请求（攻击选择等）；`seq` 取自最新帧，与 `onAns` 同一条链路。 */
    fun answerReq(payload: JSONObject) {
        val seq = req?.optInt("seq", -1) ?: -1
        scope.launch {
            withContext(Dispatchers.IO) {
                runCatching { call("answer", seq, payload.toString()) }
            }
        }
    }

        // ---------------------------------------------------------- 攻击确认（应答 `attack` 请求）
        if (attackPos >= 0 && req?.optString("kind") == "attack") {
            // 从请求 payload 里取该格的合法选项（有对位 = frontal/side；无对位 = direct）——
            // 上一版写死三个按钮，有对位时点「直接攻击」会被引擎拒绝（表现为"没反应"）。
            val arr = req.optJSONObject("payload")?.optJSONArray("attackers") ?: JSONArray()
            var info: JSONObject? = null
            for (i in 0 until arr.length()) {
                val a = arr.optJSONObject(i) ?: continue
                if (a.optInt("pos") == attackPos) {
                    info = a
                    break
                }
            }
            var pick = info
            // ⚠️ 实测引擎给的 `attackers` 可能为空（有对位时也只显示「不攻击」）⇒ 用**帧数据兜底**：
            //    该格有对位 ⇒ frontal/side；无对位 ⇒ direct。UI 不依赖 attackers 是否为空。
            if (pick == null) {
                val meCell = stageCell(me, attackPos)
                if (meCell != null) {
                    val foeName = stageCell(you, attackPos)?.optString("name") ?: ""
                    val noF = foeName.isEmpty() || foeName == "null"
                    pick = JSONObject()
                        .put("pos", attackPos)
                        .put("name", meCell.optString("name"))
                        .put("pw", meCell.optInt("pw"))
                        .put("sl", meCell.optInt("soul"))
                        .put("facing", if (noF) JSONObject.NULL else foeName)
                        .put("types", if (noF) JSONArray().put("direct")
                        else JSONArray().put("frontal").put("side"))
                }
            }
            if (pick != null) {
                val f = pick.optString("facing")
                val noFacing = f.isEmpty() || f == "null"
                val types0 = pick.optJSONArray("types") ?: JSONArray()
                // 引擎给的 `types` 可能为空数组 ⇒ 按对位自己补，免得确认窗里一个方式按钮都没有。
                val types = if (types0.length() > 0) {
                    types0
                } else if (noFacing) {
                    JSONArray().put("direct")
                } else {
                    JSONArray().put("frontal").put("side")
                }
                AlertDialog(
                    onDismissRequest = { attackPos = -1 },
                    confirmButton = {},
                    title = { Text("攻击") },
                    text = {
                        Column {
                            Text("${pick.optString("name")}（攻${pick.optInt("pw")} 魂${pick.optInt("sl")}）",
                                fontSize = 14.sp)
                            Text(if (noFacing) "→ 对位：（无对位）" else "→ 对位 $f",
                                fontSize = 12.sp, color = Color(0xFF9AA0AD))
                            Spacer(Modifier.height(6.dp))
                            Row {
                                for (j in 0 until types.length()) {
                                    val t = types.optString(j)
                                    val zh = when (t) {
                                        "frontal" -> "正面攻击"
                                        "side" -> "侧击"
                                        else -> "直接攻击"
                                    }
                                    OutlinedButton(onClick = {
                                        answerReq(JSONObject().put("pos", attackPos).put("type", t))
                                        attackPos = -1
                                    }, modifier = Modifier.padding(end = 6.dp)) { Text(zh) }
                                }
                                OutlinedButton(onClick = { attackPos = -1 }) { Text("取消") }
                            }
                        }
                    },
                )
            }
        }

        // ---------------------------------------------------------- 请求（一律弹窗）
        // 桌面端每个决策都是**独立弹窗**（Tk `Toplevel`：再演/伤害/检视/选择…），这里也统一用弹窗：
        // 浮层不占布局高度 ⇒ 棋盘不被挤（竖屏横屏都能保持一屏棋盘）。
        // 已点角色进入攻击确认时，**不再渲染请求提示面板**（否则两个 AlertDialog 叠加，
        // 用户看到的是提示面板 —— 实测「对位有弹窗了，显示不攻击」就是这个）。
        if (req != null && attackPos < 0) {
            val onAns: (String) -> Unit = { payload ->
                val seq = req.optInt("seq", -1)
                scope.launch {
                    // ⚠️ 不能静默吞：`deliver_resp` 找不到该 seq（请求已换/过时）只回 {"ok": false}，
                    //   而异常原先被 runCatching 丢掉 —— 两者都会表现为「点了没反应＝卡死」。
                    val r = withContext(Dispatchers.IO) {
                        runCatching { call("answer", seq, payload) }
                            .getOrElse { e -> "异常 ${e.javaClass.simpleName}: ${e.message}" }
                    }
                    if (r.isNotEmpty() && !r.contains("\"ok\": true")) {
                        note = "应答未送达（seq=$seq）：$r"
                    }
                }
            }
            AlertDialog(
                onDismissRequest = { },                        // 引擎在等，不允许点外面关掉
                confirmButton = { },                           // 按钮在 ReqPanel 里
                title = null,                                  // ReqPanel 自己显示「请求：xxx」
                text = {
                    Column(Modifier.heightIn(max = if (landscape) 260.dp else 440.dp)
                        .verticalScroll(rememberScrollState())) {
                        ReqPanel(req, imgDir, onAns, onPickAttacker = { attackPos = it })
                    }
                },
            )
        }

        // ---------------------------------------------------------- 棋盘（一屏内）
        BoardSide(
            title = "对手", side = you, imgDir = imgDir, landscape = landscape,
            slotH = slotH, placeable = false, reverse = true,
            onSlotTap = { _, _ -> }, moveFrom = -1,
            onZone = { z -> zoneView = 1 to z },
        )
        BoardSide(
            title = "我", side = me, imgDir = imgDir, landscape = landscape,
            slotH = slotH, placeable = main && pendingPlay >= 0, reverse = false,
            onSlotTap = { pos, occupied -> slotTap(pos, occupied) }, moveFrom = moveFrom,
            onZone = { z -> zoneView = 0 to z },
        )

        // 剩余高度给日志（诊断信息，压缩它换棋盘一屏可见）
        val logRows = if (landscape) 1 else 4
        Column(Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState())) {
            Card(Modifier.fillMaxWidth().clickable { logOpen = true }) {
                Column(Modifier.padding(horizontal = 6.dp, vertical = 3.dp)) {
                    Text("日志（点开看全部）", fontSize = 9.sp, color = Color(0xFF9AA0AD))
                    val n = logs?.length() ?: 0
                    val from = if (n > logRows) n - logRows else 0
                    for (i in from until n) {
                        Text(logs?.optString(i) ?: "", fontSize = 9.sp, maxLines = 1,
                            fontFamily = FontFamily.Monospace)
                    }
                }
            }
            Spacer(Modifier.height(4.dp))
        }

        // ---------------------------------------------------------- 手牌 + 操作（固定底部）
        if (main) {
            Text(
                when {
                    pendingPlay >= 0 -> "点自己舞台的空格放下（再点同一张牌取消）"
                    moveFrom >= 0 -> "点目标格换位／移动（再点它取消）"
                    else -> "手牌：点一下选中，再点舞台格放下｜场上角色：点它再点目标格可换位"
                },
                fontSize = 9.sp, color = Color(0xFF9AA0AD), maxLines = 1,
            )
            HandRow(actions?.optJSONArray("hand"), imgDir,
                if (landscape) 72.dp else 104.dp) { c ->
                val idx = c.optInt("idx", -1)
                val ctype = c.optString("ctype")
                when {
                    !c.optBoolean("can_play") ->
                        note = "${c.optString("name")} 现在不能打出（${c.optString("why")}）"
                    ctype == "ev" -> sendOp(JSONObject().put("kind", "event").put("hand_idx", idx))
                    ctype == "cx" -> note = "高潮卡在该回合的高潮阶段由系统询问"
                    idx == pendingPlay -> {
                        pendingPlay = -1
                        note = "已取消"
                    }
                    else -> {
                        pendingPlay = idx
                        note = "点舞台空格放下「${c.optString("name")}」"
                    }
                }
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                val acts = actions?.optJSONArray("acts") ?: JSONArray()
                if (acts.length() > 0) {
                    LazyRow(Modifier.weight(1f).height(36.dp)) {
                        items((0 until acts.length()).map { acts.optJSONObject(it) ?: JSONObject() }) { a ->
                            OutlinedButton(onClick = {
                                sendOp(JSONObject().put("kind", "act")
                                    .put("pos", a.optInt("pos")).put("ab", a.optInt("ab")))
                            }, modifier = Modifier.padding(end = 3.dp).height(32.dp)) {
                                Text("${a.optString("name").take(6)}：${a.optString("text").take(10)}",
                                    fontSize = 9.sp, maxLines = 1)
                            }
                        }
                    }
                } else {
                    Spacer(Modifier.weight(1f))
                }
                OutlinedButton(onClick = {
                    scope.launch {
                        withContext(Dispatchers.IO) { runCatching { call("quit") } }
                        running = false
                        note = "已结束对局"
                    }
                }, modifier = Modifier.height(36.dp)) { Text("结束", fontSize = 11.sp) }
                Spacer(Modifier.width(4.dp))
                Button(onClick = { sendOp(JSONObject().put("kind", "end")) },
                    modifier = Modifier.height(36.dp)) { Text("结束回合", fontSize = 12.sp) }
            }
        } else if (running && over == null) {
            Text(if (frame?.optBoolean("my_turn") == true) "等待你的操作…" else "对手回合…",
                fontSize = 11.sp, color = Color(0xFFB0B8C4), maxLines = 1)
        }
    }

    if (logOpen) {
        AlertDialog(
            onDismissRequest = { logOpen = false },
            confirmButton = { TextButton(onClick = { logOpen = false }) { Text("关闭") } },
            title = { Text("日志（${logs?.length() ?: 0} 行）") },
            text = {
                val n = logs?.length() ?: 0
                LazyColumn(Modifier.heightIn(max = 420.dp)) {
                    items((0 until n).map { logs?.optString(it) ?: "" }) { line ->
                        Text(line, fontSize = 11.sp, fontFamily = FontFamily.Monospace)
                    }
                }
            })
    }
    zoneView?.let { (seat, zone) -> ZoneDialog(imgDir, seat, zone) { zoneView = null } }
}

/**
 * 棋盘的一侧：资源一行 + 舞台。
 * 竖屏：舞台两行（前列 0/1/2、后列 3/4）；横屏：一行 5 槽（813dp/5≈160dp，卡图明显更大）。
 */
@Composable
private fun BoardSide(
    title: String,
    side: JSONObject?,
    imgDir: String,
    landscape: Boolean,
    slotH: Dp,
    placeable: Boolean,
    reverse: Boolean,
    onSlotTap: (Int, Boolean) -> Unit,
    moveFrom: Int,
    onZone: (String) -> Unit,
) {
    Card(Modifier.fillMaxWidth().padding(vertical = 2.dp)) {
        Column(Modifier.padding(horizontal = 6.dp, vertical = 3.dp)) {
            // 桌面的镜像结构（`desktop_board_reference.md` §1.2）：
            //   对手  opp_panel：title/stats → 等级/时计 → 后列+高潮 → 库存+前排
            //   我方  my_panel ：前排+库存 → 后列+高潮 → 等级/时计 → title/stats
            // 所以**我方信息条在最下**、对手在最上。
            if (reverse) ResourceRow(title, side, onZone)
            if (reverse && !landscape) ZoneStrip(side, imgDir, onZone)

            val stage = side?.optJSONArray("stage")
            val byPos = HashMap<Int, JSONObject>()
            if (stage != null) {
                for (i in 0 until stage.length()) {
                    val c = stage.optJSONObject(i) ?: continue
                    byPos[c.optInt("pos", i)] = c
                }
            }
            if (landscape) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                    for (p in 0..4) {
                        StageSlotCell(byPos[p], p, imgDir, slotH, placeable, reverse, moveFrom, onSlotTap)
                    }
                }
            } else {
                //   back 行  = 高潮区 + 后排(3/4)
                //   front 行 = 库存区 + 前排(0/1/2)
                val stageTop = if (reverse) listOf(3, 4) else listOf(0, 1, 2)
                val stageBottom = if (reverse) listOf(0, 1, 2) else listOf(3, 4)
                val zoneTop = if (reverse) "cx" else "stock"
                val zoneBottom = if (reverse) "stock" else "cx"
                Column {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                        InlineZone(side, zoneTop, imgDir, slotH, onZone)
                        for (p in stageTop) {
                            StageSlotCell(byPos[p], p, imgDir, slotH, placeable, reverse, moveFrom, onSlotTap)
                        }
                    }
                    Spacer(Modifier.height(2.dp))
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                        InlineZone(side, zoneBottom, imgDir, slotH, onZone)
                        for (p in stageBottom) {
                            StageSlotCell(byPos[p], p, imgDir, slotH, placeable, reverse, moveFrom, onSlotTap)
                        }
                    }
                }
            }
            if (!reverse && !landscape) ZoneStrip(side, imgDir, onZone)
            if (!reverse) ResourceRow(title, side, onZone)
        }
    }
}

/** 信息条（标题 + 库存/牌组/手牌/等级/时计…）：对手在最上、我方在最下（桌面镜像）。 */
@Composable
private fun ResourceRow(title: String, side: JSONObject?, onZone: (String) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text("$title ${side?.optString("name") ?: "-"}",
            fontSize = 11.sp, fontWeight = FontWeight.Bold, maxLines = 1)
        Spacer(Modifier.width(6.dp))
        Text("库存" + (side?.optInt("stock") ?: 0), fontSize = 9.sp,
            color = Color(0xFFB0B8C4), maxLines = 1)
        CardBack(Modifier.width(16.dp).height(24.dp))
        Text((side?.optInt("deck") ?: 0).toString() + " 手牌" + (side?.optInt("hand_count") ?: 0),
            fontSize = 9.sp, color = Color(0xFFB0B8C4), maxLines = 1)
        Spacer(Modifier.width(4.dp))
        ZoneChip("等级", side?.optInt("level_count") ?: 0) { onZone("level") }
        ZoneChip("时计", side?.optInt("clock_count") ?: 0) { onZone("clock") }
        ZoneChip("休息室", side?.optInt("wr_count") ?: 0) { onZone("wr") }
        ZoneChip("回忆", side?.optInt("memory_count") ?: 0) { onZone("memory") }
        ZoneChip("高潮", side?.optInt("cx_count") ?: 0) { onZone("cx") }
    }
}

/** 一个舞台格：有卡画卡图，空格在「待放置」时可点（绿框 + `+位号`）。 */
/**
 * 区域小条的顺序与标题：桌面是「sub 行（等级/时计）+ side 列（回忆/牌组/休息室）」，这里压成一行。
 * （高潮区在桌面上属于 back 行，与后排同行 —— 见 `BoardSide` 的行内区域。）
 */
private val ZONES = listOf(
    "level" to "等级", "clock" to "时计", "memory" to "回忆", "deck" to "牌组", "wr" to "休息室",
)

/** 区域小条（等级/时计/回忆/牌组/休息室）——相当于桌面的 sub 行 + side 列。 */
@Composable
private fun ZoneStrip(side: JSONObject?, imgDir: String, onZone: (String) -> Unit) {
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(3.dp)) {
        for ((key, label) in ZONES) ZoneCell(side, key, label, imgDir, onZone)
    }
}

/**
 * 一个小区域：**最上面一张 + `名称N`**（桌面这些区域只画 `cards[-1]` + ×N）。
 * 牌组区桌面画**卡背**；等级区的卡桌面是 `rotate=270`（横放），这里照做。
 */
@Composable
private fun RowScope.ZoneCell(
    side: JSONObject?,
    key: String,
    label: String,
    imgDir: String,
    onZone: (String) -> Unit,
) {
    val n = if (key == "deck") (side?.optInt("deck") ?: 0) else (side?.optInt(key + "_count") ?: 0)
    val top = if (key == "deck") null else side?.optJSONObject(key + "_top")
    Column(Modifier.weight(1f).clickable(enabled = n > 0) { onZone(key) }) {
        when {
            key == "deck" -> Box(
                Modifier.fillMaxWidth().height(54.dp), contentAlignment = Alignment.Center,
            ) { CardBack(Modifier.height(54.dp)) }
            top != null -> CardFace(
                dir = imgDir, rel = top.optString("img"), line1 = "", line2 = "",
                modifier = Modifier.fillMaxWidth().height(54.dp), reqW = 130,
                rotateDeg = if (key == "level") 270f else 0f,
                faceDown = top.optInt("facedown") == 1,
            )
            else -> Box(
                Modifier.fillMaxWidth().height(54.dp).background(Color(0x11000000)),
                contentAlignment = Alignment.Center,
            ) { Text(label, fontSize = 9.sp, color = Color(0xFF9AA0AD), maxLines = 1) }
        }
        Text(label + n, fontSize = 8.sp, maxLines = 1, color = Color(0xFF8AB4F8))
    }
}

/**
 * 舞台行内的小区域：桌面 back 行是「**高潮区** + 后排」、front 行是「**库存区** + 前排」。
 * 库存区桌面画**横置**的卡背（`rotate=270/90` 堆叠）；高潮区画最上面一张 + ×N。
 */
@Composable
private fun RowScope.InlineZone(
    side: JSONObject?,
    key: String,
    imgDir: String,
    slotH: Dp,
    onZone: (String) -> Unit,
) {
    val label = if (key == "stock") "库存" else "高潮"
    val n = if (key == "stock") (side?.optInt("stock") ?: 0) else (side?.optInt("cx_count") ?: 0)
    val top = side?.optJSONObject("cx_top")
    Column(Modifier.width(44.dp).height(slotH).clickable(enabled = n > 0) { onZone(key) }) {
        when {
            key == "stock" -> Box(
                Modifier.fillMaxWidth().weight(1f), contentAlignment = Alignment.Center,
            ) {
                // 容器按竖版尺寸、绘制时转 90° ⇒ 视觉上横躺（桌面库存区就是横置卡背堆叠）
                CardBack(Modifier.width(30.dp).height(44.dp), rotateDeg = 90f)
            }
            top != null -> CardFace(
                dir = imgDir, rel = top.optString("img"), line1 = "", line2 = "",
                modifier = Modifier.fillMaxWidth().weight(1f), reqW = 110,
                faceDown = top.optInt("facedown") == 1,
            )
            else -> Box(
                Modifier.fillMaxWidth().weight(1f).background(Color(0x11000000)),
                contentAlignment = Alignment.Center,
            ) { Text(label, fontSize = 8.sp, color = Color(0xFF9AA0AD), maxLines = 1) }
        }
        Text(label + n, fontSize = 8.sp, maxLines = 1, color = Color(0xFF8AB4F8))
    }
}

@Composable
private fun RowScope.StageSlotCell(
    c: JSONObject?,
    pos: Int,
    imgDir: String,
    slotH: Dp,
    placeable: Boolean,
    reverse: Boolean,
    moveFrom: Int,
    onTap: (Int, Boolean) -> Unit,
) {
    val empty = c == null
    val mine = !reverse
    // 可点：待放置的空格 / 自己的角色（进入移动）/ 移动模式下任一己方格（目标）
    val canTap = (placeable && empty) || (mine && (!empty || moveFrom >= 0))
    val frame = when {
        moveFrom == pos -> Modifier.border(2.dp, Color(0xFFFFC107), RoundedCornerShape(6.dp))
        placeable && empty -> Modifier.border(2.dp, Color(0xFF66BB6A), RoundedCornerShape(6.dp))
        moveFrom >= 0 && mine -> Modifier.border(1.dp, Color(0x8866BB6A), RoundedCornerShape(6.dp))
        else -> Modifier
    }
    // 横置**不加灰罩**：桌面是靠「卡图旋转 90°」表示横置的（灰罩会把小卡上的卡图压暗到看不清）；
    // 攻击中给淡橙提示，里向由 CardFace 的 faceDown 画卡背。
    val tint = when {
        empty -> Color(0x11000000)
        c?.optInt("atk") == 1 -> Color(0x44FF9800)
        else -> Color(0x00000000)
    }
    val base = Modifier.weight(1f).height(slotH)
        .then(if (canTap) Modifier.clickable { onTap(pos, !empty) } else Modifier)
        .then(frame)
    if (empty) {
        Box(base, contentAlignment = Alignment.Center) {
            Text(if (placeable) "+$pos" else "$pos", fontSize = 10.sp, maxLines = 1,
                color = if (placeable) Color(0xFF7DD87D) else Color(0xFF9AA0AD))
        }
    } else {
        CardFace(
            dir = imgDir, rel = c?.optString("img"),
            line1 = c?.optString("name")?.take(12) ?: "",
            line2 = "攻" + (c?.optInt("pw") ?: 0) + " 魂" + (c?.optInt("sl") ?: 0) +
                    " L" + (c?.optInt("lv") ?: 0) +
                    (if (c?.optString("state") == "rest") " 横" else "") +
                    (if (c?.optInt("atk") == 1) " ⚔" else ""),
            modifier = base, reqW = 260, tint = tint,
            // 桌面：横置 → 我方 rotate=270、对方 rotate=90；倒置 → 180（卡图朝各自玩家）
            rotateDeg = when (c?.optString("state")) {
                "rest" -> if (reverse) 90f else 270f
                "reverse" -> 180f
                else -> 0f
            },
            faceDown = c?.optInt("facedown") == 1,
        )
    }
}

@Composable
private fun ZoneChip(name: String, n: Int, onClick: () -> Unit) {
    Text("$name$n", fontSize = 9.sp, color = Color(0xFF8AB4F8), maxLines = 1,
        modifier = Modifier.clickable(enabled = n > 0) { onClick() }.padding(horizontal = 3.dp))
}

/** 手牌：横滑小卡（卡图 + 数值 + 可打出/原因）。[h] = 卡高（竖屏 104dp / 横屏 84dp）。 */
@Composable
private fun HandRow(hand: JSONArray?, imgDir: String, h: Dp, onTap: (JSONObject) -> Unit) {
    if (hand == null || hand.length() == 0) {
        Text("（没有手牌）", fontSize = 11.sp)
        return
    }
    LazyRow(Modifier.fillMaxWidth().height(h)) {
        items((0 until hand.length()).map { hand.optJSONObject(it) ?: JSONObject() }) { c ->
            val ok = c.optBoolean("can_play")
            val ctype = c.optString("ctype")
            val tint = when {
                !ok -> Color(0x33808080)
                ctype == "cx" -> Color(0x44FFC107)
                ctype == "ev" -> Color(0x442196F3)
                else -> Color(0x334CAF50)
            }
            CardFace(
                dir = imgDir, rel = c.optString("img"),
                line1 = c.optString("name").take(12),
                line2 = "L${c.optInt("lv")} 费${c.optInt("cost")}",
                modifier = Modifier.width(h * 0.72f).height(h).padding(end = 4.dp)
                    .clickable { onTap(c) },
                reqW = 240, tint = tint,
                line3 = if (ok) "可打出" else c.optString("why"),
                line3Color = if (ok) Color(0xFF7CFF7C) else Color(0xFFFF8A80),
            )
        }
    }
}

/** 区域查看弹窗：休息室 / 等级 / 时计 / 回忆 / 高潮区（卡图网格）。 */
@Composable
private fun ZoneDialog(imgDir: String, seat: Int, zone: String, onClose: () -> Unit) {
    var cards by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }
    val zh = when (zone) {
        "wr" -> "休息室"
        "level" -> "等级区"
        "clock" -> "时计区"
        "memory" -> "回忆区"
        "cx" -> "高潮区"
        "hand" -> "手牌"
        else -> zone
    }
    LaunchedEffect(seat, zone) {
        val js = withContext(Dispatchers.IO) {
            runCatching { py3("zone", seat, zone) }.getOrDefault("{}")
        }
        val arr = runCatching { JSONObject(js).optJSONArray("cards") }.getOrNull() ?: JSONArray()
        cards = (0 until arr.length()).map { arr.optJSONObject(it) ?: JSONObject() }
        loading = false
    }
    AlertDialog(
        onDismissRequest = onClose,
        confirmButton = { TextButton(onClick = onClose) { Text("关闭") } },
        title = { Text("${if (seat == 0) "我" else "对手"} · $zh（${cards.size}）") },
        text = {
            if (loading) {
                Text("读取中…", fontSize = 13.sp)
            } else if (cards.isEmpty()) {
                Text("（空）", fontSize = 13.sp)
            } else {
                LazyColumn(Modifier.heightIn(max = 420.dp)) {
                    items(cards.chunked(4)) { row ->
                        Row(Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                            for (c in row) {
                                CardFace(
                                    dir = imgDir, rel = c.optString("img"),
                                    line1 = c.optString("name").take(10),
                                    line2 = "Lv${c.optInt("lv")} ${c.optInt("pw")}",
                                    modifier = Modifier.weight(1f).height(104.dp),
                                    reqW = 220,
                                )
                            }
                            for (i in row.size until 4) Spacer(Modifier.weight(1f))
                        }
                        Spacer(Modifier.height(3.dp))
                    }
                }
            }
        })
}

internal fun shortName(s: String): String =
    if (s.isEmpty()) "（未选）" else s.substringBefore('.').take(14)

/** 调 `m3_main` 里的函数；参数/返回都是 Python 友好类型（错误已在 Python 侧吃掉）。 */
internal fun py3(fn: String, vararg args: Any?): String {
    val mod = Python.getInstance().getModule("m3_main")
    val res = if (args.isEmpty()) mod.callAttr(fn) else mod.callAttr(fn, *args)
    return res?.toString() ?: "{}"
}
