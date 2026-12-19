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
import android.graphics.BitmapFactory
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.ClickableText
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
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
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.foundation.text.InlineTextContent
import androidx.compose.foundation.text.appendInlineContent
import androidx.compose.ui.text.Placeholder
import androidx.compose.ui.text.PlaceholderVerticalAlign
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import kotlinx.coroutines.launch
import org.json.JSONObject

/**
 * [M4d] 卡牌详情 —— 对齐桌面 `ws/tkui.py::TkApp._show_card_detail`（4758 行起）的全部要素：
 *
 *  * 卡图（**点击放大** —— 桌面是右键放大）；
 *  * **点击卡名 / 编号复制**（桌面 `copy_name` / `id_lbl` 绑 Button-1）+「（点击可复制）」提示；
 *  * 类型与数值行（角色：等级/费用/攻/魂；事件：等级/费用）、罕贵度、所属作品组；
 *  * **PR 卡获取途径 / 使用开始**（`pr_dist_way` / `pr_use_date`）；
 *  * 特征 / 触发 / **组合技**；
 *  * **解析完备性**（⚠ 部分实现 + completeness 原文）；
 *  * **效果原文**（卡名淡青下划线、`［费用］`橙、`【标记】`金 —— 桌面 `_ins_rich` 的配色）；
 *  * **中文效果**（桌面「翻译文本」，有则显示 —— 手机只有 JP 池，A 路线不适用）；
 *  * **「查看代码」**：在效果原文 / 引擎命令流之间切换（桌面 5329-5680）；
 *  * **关联卡跳转**：点效果里的「卡名」→ 同作品同名卡（精确优先、落空子串）→ 多张时选单 → 跳转；
 *  * **「← 返回上一张」**（桌面 `_detail_stack`）。
 *
 * 数据来自 `m4_main.detail` / `m4_main.name_refs`；跳转的返回栈由调用方（`M4DetailNav`）维护。
 */

/** 详情跳转的导航上下文（返回栈 + 跳转/返回回调，由调用方维护）。 */
internal data class M4DetailNav(
    val canBack: Boolean,
    val onJump: (String) -> Unit,
    val onBack: (() -> Unit)?,
)

private val _EFFECT_RX =
    Regex("「[^」]{1,60}」|［[^］]{1,80}］|【[^】]{1,24}】|\\[\\[[a-z0-9_]+\\]\\]")


/** `[[key]]` 的内联图标映射：有素材画图，无素材用 `iconTxt` 的中文名（同桌面回退）。 */
@Composable
private fun rememberIconMap(iconTxt: Map<String, String>): Map<String, InlineTextContent> {
    val out = LinkedHashMap<String, InlineTextContent>()
    for (k in iconTxt.keys) {
        val bmp = rememberIcon(k)
        val label = iconTxt[k] ?: k
        out["icon:$k"] = InlineTextContent(
            Placeholder(14.sp, 14.sp, PlaceholderVerticalAlign.Center),
        ) {
            if (bmp != null) {
                Image(bitmap = bmp, contentDescription = label, modifier = Modifier.fillMaxSize())
            } else {
                Text(label, fontSize = 9.sp)
            }
        }
    }
    return out
}

/** 触发图标位图（`assets/icons/<key>.png`，随 APK 打包）；取不到返回 null ⇒ 回退文字。 */
@Composable
private fun rememberIcon(name: String): ImageBitmap? {
    val ctx = LocalContext.current
    return remember(name) {
        runCatching {
            ctx.assets.open("icons/$name.png").use {
                BitmapFactory.decodeStream(it).asImageBitmap()
            }
        }.getOrNull()
    }
}

/** 效果原文着色（与桌面 `_ins_rich` 同配色：卡名淡青下划线 / 费用橙 / 【标记】金）。 */
private fun effectAnnotated(text: String, iconTxt: Map<String, String> = emptyMap()): AnnotatedString = buildAnnotatedString {
    var last = 0
    for (m in _EFFECT_RX.findAll(text)) {
        if (m.range.first > last) append(text.substring(last, m.range.first))
        val s = m.value
        when {
            s.startsWith("「") -> {
                pushStringAnnotation("nm", s.trim('「', '」'))
                withStyle(SpanStyle(color = Color(0xFF7FD4FF),
                    textDecoration = TextDecoration.Underline)) { append(s) }
                pop()
            }
            s.startsWith("[[") -> {
                // 内联触发图标：桌面 `_ins_rich` 在此 `image_create` 画 `static/icons/<key>.png`，
                // 无素材才回退 `_TRIG_ICON_TXT` 的中文名 —— 手机同口径（内联内容由 `rememberIconMap` 提供）。
                val k = s.trim('[', ']')
                appendInlineContent("icon:$k", iconTxt[k] ?: k)
            }
            s.startsWith("［") -> withStyle(SpanStyle(color = Color(0xFFE8A33D))) { append(s) }
            else -> withStyle(SpanStyle(color = Color(0xFFE8C35A), fontWeight = FontWeight.Bold)) {
                append(s)
            }
        }
        last = m.range.last + 1
    }
    if (last < text.length) append(text.substring(last))
}

@Composable
internal fun CardDetailDialog(
    cid: String,
    initial: M4Card?,
    imgDir: String,
    onAdd: ((M4Card) -> Unit)?,
    onClose: () -> Unit,
    onAdded: () -> Unit,
    nav: M4DetailNav? = null,
    onPickGroup: ((String) -> Unit)? = null,
) {
    val scope = rememberCoroutineScope()
    val clip = LocalClipboardManager.current
    var d by remember(cid) { mutableStateOf<JSONObject?>(null) }
    var showCode by remember(cid) { mutableStateOf(false) }
    var zoom by remember(cid) { mutableStateOf(false) }
    var hint by remember(cid) { mutableStateOf("") }
    var refPick by remember(cid) { mutableStateOf<List<String>?>(null) }
    var showZh by remember(cid) { mutableStateOf(true) }   // 有中文时默认显示中文（桌面 NIK-110）

    LaunchedEffect(cid) {
        d = m4json(m4("detail", cid))
        showCode = false
    }

    val name = d?.optString("name")?.ifEmpty { null } ?: initial?.name ?: cid
    val img = d?.optString("img")?.ifEmpty { null } ?: initial?.img ?: ""
    val cardType = d?.optString("card_type") ?: ""
    val typeTxt = when (cardType) {
        "event" -> "事件"
        "climax" -> "高潮"
        else -> "角色"
    }
    val stat = buildString {
        append(typeTxt)
        if (cardType != "climax") {
            append("  等级").append(d?.optInt("lv") ?: 0)
            append("  费用").append(d?.optInt("cost") ?: 0)
        }
        if (cardType == "character") {
            append("  攻").append(d?.optInt("pw") ?: 0)
            append("  魂").append(d?.optInt("sl") ?: 0)
        }
    }
    val banMark = d?.optString("ban_mark") ?: ""
    val banKind = d?.optString("ban_kind") ?: ""
    val comp = d?.optString("completeness") ?: ""
    val body = d?.optString("text") ?: ""
    val zh = d?.optString("zh") ?: ""
    val code = d?.optString("code") ?: ""
    val prWay = d?.optString("pr_way") ?: ""
    val prDate = d?.optString("pr_date") ?: ""
    val traits = m4strings(d?.optJSONArray("traits"))
    val triggers = m4strings(d?.optJSONArray("triggers"))
    // `triggers` 里的值**就是图标 key**（`salvage`/`soul`/`treasure`…，与 `static/icons/<k>.png` 同名）；
    // `trigger_icons` 字段目前恒空，故回退用它（取不到素材时 `rememberIcon` 返回 null，只显示文字）。
    val triggerIcons = m4strings(d?.optJSONArray("trigger_icons")).ifEmpty { triggers }
    val combo = d?.optString("combo") ?: ""
    val rare = d?.optString("rare") ?: (initial?.rare ?: "")
    val group = d?.optString("group") ?: ""

    fun copy(label: String, text: String) {
        clip.setText(AnnotatedString(text))
        hint = "已复制$label：$text"
    }

    fun askRefs(nm: String) {
        scope.launch {
            val o = m4json(m4("name_refs", cid, nm))
            val ids = m4strings(o?.optJSONArray("cards"))
            when {
                ids.isEmpty() -> hint = "没有找到「$nm」"
                ids.size == 1 -> {
                    hint = "跳到 $nm：${ids[0]}"
                    nav?.onJump?.invoke(ids[0])
                }
                else -> refPick = ids
            }
        }
    }

    AlertDialog(
        onDismissRequest = onClose,
        confirmButton = {
            TextButton(onClick = {
                if (onAdd != null && d != null) {
                    onAdd(initial ?: m4card(d!!)); onAdded()
                } else {
                    onClose()
                }
            }) { Text(if (onAdd != null) "＋ 加入卡组" else "关闭") }
        },
        dismissButton = {
            Row {
                val back = nav?.onBack
                if (nav?.canBack == true && back != null) {
                    TextButton(onClick = back) { Text("← 返回上一张") }
                }
                if (onAdd != null) TextButton(onClick = onClose) { Text("关闭") }
            }
        },
        title = {
            Column {
                Text(name, fontSize = 15.sp, maxLines = 2)
                Text("（点击卡名 / 编号可复制）", fontSize = 9.sp, color = Color(0xFF9AA0AD))
            }
        },
        text = {
            Column(Modifier.heightIn(max = 460.dp).verticalScroll(rememberScrollState())) {
                Row {
                    // 卡图：点击放大（桌面右键放大）
                    Box(Modifier.width(104.dp).height(154.dp).clickable { zoom = true }) {
                        CardImage(imgDir, img, Modifier.fillMaxSize(), 240)
                    }
                    Spacer(Modifier.width(8.dp))
                    Column {
                        Text(name, fontSize = 13.sp, fontWeight = FontWeight.Bold,
                            color = Color(0xFFE8C35A),
                            modifier = Modifier.clickable { copy("卡名", name) })
                        Text(stat, fontSize = 11.sp)
                        Text("编号：$cid", fontSize = 11.sp, color = Color(0xFF8A94A8),
                            modifier = Modifier.clickable { copy("编号", cid) })
                        if (rare.isNotEmpty() || group.isNotEmpty()) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                // 「系列/作品组」的**文字本身**可点（蓝色 + 下划线）→ 回卡池按该组筛选。
                                // ⚠️ 用户明确要求：**不要再加**「▸ 看该组」之类的按钮，就点文字。
                                if (rare.isNotEmpty()) {
                                    Text(rare + (if (group.isNotEmpty()) "｜" else ""),
                                        fontSize = 10.sp, color = Color(0xFF9AA0AD))
                                }
                                if (group.isNotEmpty()) {
                                    Text(group, fontSize = 10.sp, color = Color(0xFF8AB4F8),
                                        textDecoration = TextDecoration.Underline,
                                        modifier = Modifier.clickable(enabled = onPickGroup != null) {
                                            onPickGroup?.invoke(group)
                                        })
                                }
                            }
                        }
                        if (banMark.isNotEmpty()) {
                            Text(banMark, fontSize = 11.sp, fontWeight = FontWeight.Bold,
                                color = if (banKind == "banned") Color(0xFFFF6B6B) else Color(0xFFEF6C00))
                        }
                    }
                }
                if (hint.isNotEmpty()) {
                    Spacer(Modifier.height(4.dp))
                    Text(hint, fontSize = 10.sp, color = Color(0xFF7DD87D))
                }
                if (prWay.isNotEmpty() || prDate.isNotEmpty()) {
                    Spacer(Modifier.height(6.dp))
                    Text("获取途径：" + prWay.ifEmpty { "—" } +
                            (if (prDate.isNotEmpty()) "　｜　使用开始：$prDate" else ""),
                        fontSize = 10.sp, color = Color(0xFF9AA0AD))
                }
                if (traits.isNotEmpty()) {
                    Spacer(Modifier.height(4.dp))
                    Text("特征：" + traits.joinToString(" / "), fontSize = 11.sp,
                        color = Color(0xFF9AA0AD))
                }
                if (triggers.isNotEmpty()) {
                    // 触发图标 —— 桌面是**图片**（`static/icons/<key>.png`，已随 APK 打包）；
                    // 取不到素材就只显示文字名（与桌面 `_icon_photo` 的回退一致）。
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        for (ic in triggerIcons) {
                            val bmp = rememberIcon(ic)
                            if (bmp != null) {
                                Image(bitmap = bmp, contentDescription = ic,
                                    modifier = Modifier.height(16.dp).padding(end = 3.dp))
                            }
                        }
                        Text("触发：" + triggers.joinToString("、"), fontSize = 11.sp,
                            color = Color(0xFF9AA0AD))
                    }
                }
                if (combo.isNotEmpty()) {
                    Text("组合技：$combo", fontSize = 11.sp, color = Color(0xFF9AA0AD))
                }
                if (comp.isNotEmpty()) {
                    Spacer(Modifier.height(4.dp))
                    Text("⚠ 部分实现", fontSize = 11.sp, fontWeight = FontWeight.Bold,
                        color = Color(0xFFE8A33D))
                    Text(comp, fontSize = 9.sp, color = Color(0xFFC98A2E))
                }

                Spacer(Modifier.height(6.dp))
                Row(verticalAlignment = Alignment.CenterVertically) {
                    OutlinedButton(onClick = { showCode = !showCode },
                        modifier = Modifier.height(32.dp)) {
                        Text(if (showCode) "看效果" else "查看代码", fontSize = 11.sp)
                    }
                    // 「显示原文 / 显示中文」（桌面 NIK-110：仅当该卡有中文时才出现）
                    if (zh.isNotEmpty()) {
                        Spacer(Modifier.width(6.dp))
                        OutlinedButton(onClick = { showZh = !showZh },
                            modifier = Modifier.height(32.dp)) {
                            Text(if (showZh) "显示原文" else "显示中文", fontSize = 11.sp)
                        }
                    }
                    if (code.isEmpty()) {
                        Spacer(Modifier.width(6.dp))
                        Text("（无解析产物）", fontSize = 10.sp, color = Color(0xFF9AA0AD))
                    }
                }

                Spacer(Modifier.height(6.dp))
                if (showCode) {
                    Text(if (code.isEmpty()) "（这张卡没有解析出的引擎命令）" else code,
                        fontSize = 9.sp, fontFamily = FontFamily.Monospace,
                        color = Color(0xFFEDEFF3),
                        modifier = Modifier.fillMaxWidth()
                            .background(Color(0xFF16181F)).padding(6.dp))
                } else {
                    if (body.isEmpty()) {
                        Text("（无卡文）", fontSize = 11.sp)
                    } else {
                        // 效果文本：中文（默认）/ 原文 —— 两者都按**能力分段**渲染，
                        // 与桌面 `_split_abilities`（NIK-110 / R663-R696）同构；染色同一套。
                        // 中文缺段提示（C 路线偶尔整段丢失，Python 侧用能力标记数比对得出）
                        if (showZh && zh.isNotEmpty() && d?.optBoolean("zh_short") == true) {
                            Text("⚠ 引擎译文缺段（此卡中文不完整），可点「显示原文」对照",
                                fontSize = 10.sp, color = Color(0xFFFFB86B))
                            Spacer(Modifier.height(2.dp))
                        }
                        val effText = if (showZh && zh.isNotEmpty()) zh else body
                        val parts = remember(effText) { splitAbilities(effText) }
                        // `[[key]]` → 内联图标（桌面 `_ins_rich` 同口径：有素材画图，无素材用中文名）
                        val iconTxt = remember(d) {
                            val o = d?.optJSONObject("icon_txt")
                            if (o == null) emptyMap()
                            else o.keys().asSequence().associateWith { o.optString(it) }
                        }
                        val iconMap = rememberIconMap(iconTxt)
                        for (p in parts) {
                            val ann = remember(p, iconTxt) { effectAnnotated(p, iconTxt) }
                            var lay by remember(p) { mutableStateOf<TextLayoutResult?>(null) }
                            Text(
                                text = ann,
                                inlineContent = iconMap,
                                style = TextStyle(fontSize = 11.sp, color = Color(0xFFEDEFF3)),
                                onTextLayout = { lay = it },
                                modifier = Modifier.pointerInput(ann) {
                                    detectTapGestures { pos ->
                                        val off = lay?.getOffsetForPosition(pos)
                                            ?: return@detectTapGestures
                                        ann.getStringAnnotations("nm", off, off).firstOrNull()
                                            ?.let { askRefs(it.item) }
                                    }
                                },
                            )
                            Spacer(Modifier.height(6.dp))
                        }
                    }
                }
            }
        },
    )

    // 同名多张：选一张跳过去（桌面用 tk.Menu 列出最多 30 张）
    refPick?.let { ids ->
        AlertDialog(
            onDismissRequest = { refPick = null },
            confirmButton = { TextButton(onClick = { refPick = null }) { Text("取消") } },
            title = { Text("跳到哪一张？（${ids.size}）", fontSize = 14.sp) },
            text = {
                Column(Modifier.heightIn(max = 320.dp).verticalScroll(rememberScrollState())) {
                    for (id in ids) {
                        Text(id, fontSize = 12.sp, modifier = Modifier.fillMaxWidth()
                            .clickable {
                                refPick = null
                                nav?.onJump?.invoke(id)
                            }
                            .padding(vertical = 7.dp))
                    }
                }
            },
        )
    }

    // 卡图放大（桌面右键 → 540px 大图窗）
    if (zoom) {
        Dialog(onDismissRequest = { zoom = false },
            properties = DialogProperties(usePlatformDefaultWidth = false)) {
            Box(Modifier.fillMaxSize().background(Color(0xE6000000)).clickable { zoom = false },
                contentAlignment = Alignment.Center) {
                CardImage(imgDir, img, Modifier.fillMaxWidth().padding(10.dp), 900)
            }
        }
    }
}

/**
 * 按能力把效果文本拆成多段 —— 桌面 `_split_abilities`（NIK-110 / R663-R696）的移植。
 *
 * 切分点：`【永】`/`【自】`/`【起】` 三标记，且 **不在引号内**（`『』「」` 按方向计深度；
 * `“”` 与直引号 `"` 方向不可信，按 **成对翻转**），且前面是 开头 / 句末标点 / 空格 / 换行。
 * 于是正文里引用的「你使用【起】效果时」不会被误切成新段，引号内的内嵌能力也不拆。
 * 中文与原文共用本函数（桌面两者都走同一套渲染）。
 */
private fun splitAbilities(text: String): List<String> {
    if (text.isEmpty()) return emptyList()
    val out = ArrayList<String>()
    var dep = 0
    var start = 0
    var i = 0
    while (i < text.length) {
        val c = text[i]
        when (c) {
            '『', '「' -> dep++
            '』', '」' -> if (dep > 0) dep--
            '“', '”', '"' -> dep = if (dep == 0) 1 else 0
        }
        val prev = if (i > 0) text[i - 1] else ' '
        val head = if (i + 3 <= text.length) text.substring(i, i + 3) else ""
        if (c == '【' && i > start && dep == 0 &&
            (head == "【永】" || head == "【自】" || head == "【起】") &&
            (i == 0 || prev in "。！？!?；;\n" || prev == ' ')
        ) {
            out.add(text.substring(start, i))
            start = i
            i += 3
            continue
        }
        i++
    }
    if (start < text.length) out.add(text.substring(start))
    val parts = out.filter { it.isNotBlank() }
    return parts.ifEmpty { listOf(text) }
}
