package com.wsgame.mobile

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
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
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject

/**
 * [M3d] 应用导航：**主界面 → 功能页（各带返回）**，与桌面端一致
 * （桌面 `ws/tkui.py` 的对战页/卡组编辑/卡池/AI 配置都是「独立页 + 返回」，由 `ws_client.py` 的主菜单进入）。
 *
 * 布局要点（踩过两次的教训，别再犯）：
 * 1. 根容器必须 `Box(Modifier.fillMaxSize())` —— 否则子页的 `fillMaxSize()` 拿不到有效约束，
 *    内容会被当成 wrap-content **在屏幕中间居中**；
 * 2. **一行里不要塞太多中文按钮** —— 剩下的 `weight(1f)` 文字会被挤成极窄并换行几十行，
 *    把整行撑到几百 dp，后续内容全被顶出屏幕。所以**卡组选择放在主界面**（进入对战前选好），
 *    对战页顶栏只留「◀ 返回 + 状态」。
 *
 * 页面：`home` 主界面 / `battle` 对战 / `series` 系列下载(M2) / `selftest` 自检(M0) /
 * `pool`、`deck` 卡池浏览与卡组编辑（M4，见 `M4Screens.kt`）。
 */
@Composable
fun AppRoot(dataRoot: String) {
    var page by remember { mutableStateOf("home") }
    var deckA by remember { mutableStateOf("") }
    var deckB by remember { mutableStateOf("") }
    // 整页底色统一为桌面同款深蓝灰（Material 默认近黑，配合卡图偏闷）
    Box(Modifier.fillMaxSize().background(Color(0xFF1A1D24))) {
        when (page) {
            "battle" -> BattleScreen(dataRoot, deckA, deckB) { page = "home" }
            "series" -> PageScaffold("系列下载（M2）", { page = "home" }) { M2Section(dataRoot) }
            "selftest" -> PageScaffold("无头自检（M0）", { page = "home" }) { M0Section(dataRoot) }
            // M4：卡池浏览 / 卡组编辑（同一份 m4_main：卡池索引 + 卡组文件 + 禁限检查）
            "pool" -> PageScaffold("卡池浏览（M4）", { page = "home" }) { PoolSection(dataRoot) }
            "deck" -> PageScaffold("卡组编辑（M4）", { page = "home" }) { DeckSection(dataRoot) }
            else -> HomeScreen(
                dataRoot = dataRoot,
                deckA = deckA, deckB = deckB,
                onPickA = { deckA = it }, onPickB = { deckB = it },
                onOpen = { page = it },
            )
        }
    }
}

/** 通用功能页外壳：一行「◀ 返回 + 标题」，下面是内容（占满剩余高度）。 */
@Composable
private fun PageScaffold(
    title: String,
    onBack: () -> Unit,
    content: @Composable () -> Unit,
) {
    Column(Modifier.fillMaxSize().padding(10.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            OutlinedButton(onClick = onBack, modifier = Modifier.height(36.dp)) {
                Text("◀ 返回", fontSize = 12.sp)
            }
            Spacer(Modifier.width(10.dp))
            Text(title, fontSize = 16.sp, fontWeight = FontWeight.Bold)
        }
        Spacer(Modifier.height(8.dp))
        Box(Modifier.weight(1f).fillMaxWidth()) { content() }
    }
}

/** 主界面：卡池概况 + **对战设置（选卡组）** + 功能入口。 */
@Composable
private fun HomeScreen(
    dataRoot: String,
    deckA: String,
    deckB: String,
    onPickA: (String) -> Unit,
    onPickB: (String) -> Unit,
    onOpen: (String) -> Unit,
) {
    var info by remember { mutableStateOf("读取中…") }
    var decks by remember { mutableStateOf(listOf<String>()) }
    var picking by remember { mutableStateOf(0) }        // 0=没在选 1=选我方 2=选对手

    LaunchedEffect(Unit) {
        val js = withContext(Dispatchers.IO) {
            runCatching { py3("init", dataRoot) }.getOrDefault("{}")
        }
        if (!JSONObject(js).optBoolean("ok")) {
            info = "初始化失败：$js"
            return@LaunchedEffect
        }
        val inf = withContext(Dispatchers.IO) {
            runCatching { py3("info") }.getOrDefault("{}")     // 会装载卡池（~1-2s）
        }
        val o = runCatching { JSONObject(inf) }.getOrNull()
        val arr = o?.optJSONArray("decks") ?: JSONArray()
        val list = (0 until arr.length()).map { arr.optString(it) }
        decks = list
        if (list.isNotEmpty() && deckA.isEmpty()) onPickA(list[0])
        if (list.size > 1 && deckB.isEmpty()) onPickB(list[1])
        val ok = o?.optBoolean("ok") == true
        val decksN = list.size
        val imgName = o?.optString("img_dir")?.substringAfterLast('/') ?: ""
        info = if (ok) {
            "卡池 " + o?.optInt("cards") + " 张（JP）｜卡组 " + decksN + " 副｜卡图目录 " +
                (if (imgName.isEmpty()) "-" else imgName) +
                "｜装载 " + o?.optDouble("load_seconds", 0.0) + "s"
        } else {
            "读取失败：" + o?.optString("error")
        }
    }

    Column(Modifier.fillMaxSize().padding(10.dp).verticalScroll(rememberScrollState())) {
        Text("黑白双翼 · 手机端", fontSize = 20.sp, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(4.dp))
        Text("全离线 · 只用 JP 池 · 卡数据与卡图在 App 内按需下载",
            fontSize = 11.sp, color = Color(0xFF9AA0AD))
        Spacer(Modifier.height(10.dp))
        Card(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(10.dp)) {
                Text("卡池概况", fontSize = 12.sp, fontWeight = FontWeight.Bold)
                Spacer(Modifier.height(4.dp))
                Text(info, fontSize = 11.sp, color = Color(0xFFB0B8C4))
            }
        }

        Spacer(Modifier.height(12.dp))
        Text("对战设置", fontSize = 12.sp, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(6.dp))
        Card(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(10.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("我的卡组", fontSize = 12.sp, modifier = Modifier.width(76.dp))
                    OutlinedButton(enabled = decks.isNotEmpty(), onClick = { picking = 1 },
                        modifier = Modifier.weight(1f)) {
                        Text(shortName(deckA), fontSize = 12.sp)
                    }
                }
                Spacer(Modifier.height(6.dp))
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("对手卡组", fontSize = 12.sp, modifier = Modifier.width(76.dp))
                    OutlinedButton(enabled = decks.isNotEmpty(), onClick = { picking = 2 },
                        modifier = Modifier.weight(1f)) {
                        Text(shortName(deckB), fontSize = 12.sp)
                    }
                }
                Spacer(Modifier.height(8.dp))
                Button(enabled = decks.isNotEmpty(), onClick = { onOpen("battle") },
                    modifier = Modifier.fillMaxWidth().height(44.dp)) {
                    Text("🎮 开始对战", fontSize = 15.sp)
                }
            }
        }

        Spacer(Modifier.height(12.dp))
        Text("其它功能", fontSize = 12.sp, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(6.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HomeButton("⬇ 系列下载", "官网抓卡数据 + 卡图", true, Modifier.weight(1f)) { onOpen("series") }
            HomeButton("🧪 无头自检", "AI 对 AI 跑一局", true, Modifier.weight(1f)) { onOpen("selftest") }
        }
        Spacer(Modifier.height(8.dp))
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            HomeButton("📚 卡池浏览", "搜索 / 筛选 / 详情", true, Modifier.weight(1f)) { onOpen("pool") }
            HomeButton("🃏 卡组编辑", "加卡 / 禁限检查 / 保存", true, Modifier.weight(1f)) { onOpen("deck") }
        }
        Spacer(Modifier.height(16.dp))
        Text("对照桌面端：主菜单选卡组 → 进对战（各页带返回）。对战页棋盘与操作对齐 `ws/tkui.py`，" +
                "差异见 mobile/desktop_board_reference.md。",
            fontSize = 10.sp, color = Color(0xFF9AA0AD))
    }

    if (picking != 0) {
        AlertDialog(
            onDismissRequest = { picking = 0 },
            confirmButton = { TextButton(onClick = { picking = 0 }) { Text("关闭") } },
            title = { Text(if (picking == 1) "选择我的卡组" else "选择对手卡组") },
            text = {
                LazyColumn(Modifier.heightIn(max = 320.dp)) {
                    items(decks) { d ->
                        Text(d, fontSize = 13.sp, modifier = Modifier.fillMaxWidth()
                            .clickable {
                                if (picking == 1) onPickA(d) else onPickB(d)
                                picking = 0
                            }
                            .padding(vertical = 6.dp))
                    }
                }
            })
    }
}

@Composable
private fun HomeButton(
    label: String,
    sub: String,
    enabled: Boolean,
    modifier: Modifier = Modifier,
    onClick: () -> Unit,
) {
    Card(
        modifier
            .height(84.dp)
            .then(if (enabled) Modifier.clickable { onClick() } else Modifier),
    ) {
        Column(
            Modifier.fillMaxSize().padding(10.dp)
                .then(if (enabled) Modifier else Modifier.background(Color(0x11000000))),
        ) {
            Text(label, fontSize = 14.sp, fontWeight = FontWeight.Bold,
                color = if (enabled) Color(0xFF8AB4F8) else Color(0xFF9AA0AD))
            Spacer(Modifier.height(4.dp))
            Text(sub, fontSize = 10.sp, color = Color(0xFF9AA0AD))
        }
    }
}

