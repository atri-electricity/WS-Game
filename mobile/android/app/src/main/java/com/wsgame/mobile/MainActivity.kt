package com.wsgame.mobile

import android.os.Bundle
import android.util.Log
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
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
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray

/**
 * 手机端自检界面（M0 自检 + M2 系列下载）。
 *
 * * **M0**：检查数据 / 跑一局（无头 AI 对战，结果打日志）；
 * * **M2**：官网系列列表 → 选中 → 抓取卡数据 + 卡图 / 删除（腾空间）/ 磁盘占用。
 *
 * 自动验收入口（无需手点，结果打 logcat tag=WSM0）：
 *   adb shell am start -n com.wsgame.mobile/.MainActivity --ez autorun  true [--ei games 3]
 *   adb shell am start -n com.wsgame.mobile/.MainActivity --ez m2list   true
 *   adb shell am start -n com.wsgame.mobile/.MainActivity --ez m2fetch  true --ei eid 559 [--ez noimages true]
 * 注意：Activity 已在运行时 am start 只投递 intent，需先 `am force-stop com.wsgame.mobile`。
 *
 * 数据根用「应用外部私有目录」（无需存储权限，可 adb push）。包内不携带任何卡数据/卡图。
 */
class MainActivity : ComponentActivity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (!Python.isStarted()) {
            Python.start(AndroidPlatform(this))
        }
        val dataRoot = (getExternalFilesDir(null) ?: filesDir).absolutePath

        // Python 侧初始化（设 WS_DATA_ROOT、建 jp_data/jp_img/decks）
        Thread { py("m2_main", "init", dataRoot) }.start()

        val it = intent
        if (it?.getBooleanExtra("autorun", false) == true) {
            val games = it.getIntExtra("games", 1)
            Thread {
                Log.i(TAG, "INFO " + oneLine(py("m0_main", "info", dataRoot)))
                Log.i(TAG, "RUN " + oneLine(py("m0_main", "run", dataRoot, games)))
                Log.i(TAG, "DONE")
            }.start()
        }
        if (it?.getBooleanExtra("m2list", false) == true) {
            Thread {
                val js = py("m2_main", "list", false)
                Log.i(TAG, "M2LIST n=" + countItems(js) + " " + oneLine(js).take(600))
                Log.i(TAG, "DONE")
            }.start()
        }
        if (it?.getBooleanExtra("m2fetch", false) == true) {
            val eid = it.getIntExtra("eid", 0)
            val images = !it.getBooleanExtra("noimages", false)
            Thread {
                Log.i(TAG, "M2FETCH start eid=$eid images=$images")
                val t0 = System.currentTimeMillis()
                val res = py("m2_main", "fetch", eid, images)
                Log.i(TAG, "M2FETCH result ${System.currentTimeMillis() - t0}ms " + oneLine(res))
                Log.i(TAG, "M2USAGE " + oneLine(py("m2_main", "usage")))
                Log.i(TAG, "DONE")
            }.start()
        }
        if (it?.getBooleanExtra("m2delete", false) == true) {
            val eid = it.getIntExtra("eid", 0)
            Thread {
                Log.i(TAG, "M2DELETE " + oneLine(py("m2_main", "delete", eid)))
                Log.i(TAG, "M2USAGE " + oneLine(py("m2_main", "usage")))
                Log.i(TAG, "DONE")
            }.start()
        }
        if (it?.getBooleanExtra("m3auto", false) == true) {
            // M3 真机无头验收：托管连打 N 局（不经过 UI），结果打 logcat M3RESULT
            val games = it.getIntExtra("games", 1)
            val seed = it.getIntExtra("seed", 0)
            Thread {
                Log.i(TAG, "M3INIT " + oneLine(py("m3_main", "init", dataRoot)))
                val t0 = System.currentTimeMillis()
                val res = py("m3_main", "selftest", games, seed)
                Log.i(TAG, "M3RESULT ${System.currentTimeMillis() - t0}ms " + oneLine(res))
                Log.i(TAG, "DONE")
            }.start()
        }
        if (it?.getBooleanExtra("m3demo", false) == true) {
            // M3 界面演示：起一局并托管（UI 侧进入「对战 (M3)」会自动接管显示）
            val auto = !it.getBooleanExtra("manual", false)
            Thread {
                py("m3_main", "init", dataRoot)
                Log.i(TAG, "M3DEMO " + oneLine(py("m3_main", "start", "", "", 0, auto)))
            }.start()
        }

        setContent {
            // 暗色主题：Material3 默认是**浅色**（弹窗白底），而全 App 页面底色是 #1A1D24，
            // 浅底 + 浅字会导致弹窗里什么都看不见（用户实测反馈）。
            MaterialTheme(colorScheme = darkColorScheme()) {
                // 主界面 → 功能页（各带返回），见 M3Home.kt 的 AppRoot
                AppRoot(dataRoot)
            }
        }
    }
}

// ---------------------------------------------------------------- UI

@Composable
internal fun M0Section(dataRoot: String) {
    val scope = rememberCoroutineScope()
    var log by remember { mutableStateOf("数据根：\n$dataRoot") }
    var busy by remember { mutableStateOf(false) }
    Column(Modifier.fillMaxSize()) {
        Row {
            Button(enabled = !busy, onClick = {
                busy = true
                log = "读取中…"
                scope.launch { log = pretty(pyAsync("m0_main", "info", dataRoot)); busy = false }
            }) { Text("检查数据") }
            Spacer(Modifier.width(8.dp))
            Button(enabled = !busy, onClick = {
                busy = true
                log = "正在跑一局（首次较慢：要读卡池）…"
                scope.launch { log = pretty(pyAsync("m0_main", "run", dataRoot, 1)); busy = false }
            }) { Text("跑一局") }
        }
        Spacer(Modifier.height(8.dp))
        Text(log, fontFamily = FontFamily.Monospace, fontSize = 12.sp,
             modifier = Modifier.fillMaxWidth().verticalScroll(rememberScrollState()))
    }
}

@Composable
internal fun M2Section(dataRoot: String) {
    val scope = rememberCoroutineScope()
    val items = remember { mutableStateListOf<SeriesItem>() }
    var selected by remember { mutableStateOf<SeriesItem?>(null) }
    var status by remember { mutableStateOf("点「刷新列表」从官网拉取系列（约 1-3 秒）") }
    var busy by remember { mutableStateOf(false) }
    var withImages by remember { mutableStateOf(true) }
    var query by remember { mutableStateOf("") }        // 系列查找（名字 / eid 编号）

    fun refreshList(force: Boolean) {
        busy = true
        status = "正在读取系列列表…"
        scope.launch {
            val js = pyAsync("m2_main", "list", force)
            val parsed = parseSeries(js)
            items.clear()
            items.addAll(parsed)
            status = "共 ${parsed.size} 个系列；本地已有数据 ${parsed.count { s -> s.hasData }} 个"
            busy = false
        }
    }

    fun startFetch() {
        val sel = selected ?: return
        busy = true
        status = "开始抓取 ${sel.name} …"
        scope.launch {
            // 后台跑抓取 + 同时轮询进度
            var result = ""
            val job = launch(Dispatchers.IO) {
                result = py("m2_main", "fetch", sel.eid, withImages)
            }
            while (job.isActive) {
                status = pretty(pyAsync("m2_main", "status"))
                kotlinx.coroutines.delay(700)
            }
            job.join()
            status = pretty(pyAsync("m2_main", "status")) + "\n" + result
            refreshList(false)
            busy = false
        }
    }

    Column(Modifier.fillMaxSize()) {
        OutlinedTextField(
            value = query, onValueChange = { query = it },
            label = { Text("查找系列（名字 / 编号）", fontSize = 11.sp) },
            singleLine = true, modifier = Modifier.fillMaxWidth(),
        )
        Spacer(Modifier.height(6.dp))
        Row {
            OutlinedButton(enabled = !busy, onClick = { refreshList(true) }) { Text("刷新列表") }
            Spacer(Modifier.width(8.dp))
            OutlinedButton(enabled = !busy, onClick = {
                scope.launch { status = pretty(pyAsync("m2_main", "usage")) }
            }) { Text("磁盘占用") }
            Spacer(Modifier.width(8.dp))
            OutlinedButton(enabled = !busy && selected != null, onClick = {
                val sel = selected ?: return@OutlinedButton
                busy = true
                scope.launch {
                    status = pretty(pyAsync("m2_main", "delete", sel.eid))
                    refreshList(false)
                    busy = false
                }
            }) { Text("删除选中") }
        }
        Spacer(Modifier.height(8.dp))
        Row {
            OutlinedButton(enabled = !busy, onClick = { withImages = !withImages }) {
                Text(if (withImages) "含卡图 ✓" else "仅卡数据")
            }
            Spacer(Modifier.width(8.dp))
            Button(enabled = !busy && selected != null, onClick = { startFetch() }) {
                Text(if (selected == null) "先选一个系列" else "抓取选中系列")
            }
        }
        Spacer(Modifier.height(8.dp))
        // 解析产物刷新：`sync_engine.py` 只同步 .py，`jp_data/*.json` 是**下载时的产物**，
        // 引擎更新后必须重解析（离线）或重抓（联网、不含卡图）才能对齐桌面。
        Row {
            OutlinedButton(enabled = !busy, onClick = {
                busy = true
                status = "正在用当前引擎重新解析本地 jp_data…（不联网）"
                scope.launch {
                    pyAsync("m4_main", "init", dataRoot)
                    status = pretty(pyAsync("m4_main", "reparse", false, 0))
                    busy = false
                }
            }) { Text("⟳ 重解析数据") }
            Spacer(Modifier.width(8.dp))
            OutlinedButton(enabled = !busy, onClick = {
                busy = true
                status = "正在重新抓取全部已有系列（不含卡图）…"
                scope.launch {
                    pyAsync("m4_main", "init", dataRoot)
                    status = pretty(pyAsync("m4_main", "refetch", "[]"))
                    refreshList(false)
                    busy = false
                }
            }) { Text("⟳ 重抓数据") }
        }
        Spacer(Modifier.height(8.dp))
        // 系列搜索过滤：名字 / 编号都匹配（560 个系列光靠滚不现实）
        val q = query.trim()
        val shown = if (q.isEmpty()) {
            items
        } else {
            items.filter {
                it.name.contains(q, true) || it.eid.toString().contains(q) ||
                    it.prefixes.any { p -> p.contains(q, true) }
            }
        }
        Text("显示 ${shown.size} / ${items.size} 个系列", fontSize = 10.sp)
        Spacer(Modifier.height(4.dp))
        LazyColumn(Modifier.weight(1f).fillMaxWidth()) {
            items(shown) { s ->
                val mark = when {
                    s.imagesReady -> "✔ 卡图齐全"
                    s.hasData -> "△ 有数据/卡图 ${s.images}/${s.imagesTotal}"
                    else -> "—"
                }
                val sel = (selected?.eid == s.eid)
                OutlinedButton(
                    onClick = { selected = s },
                    modifier = Modifier.fillMaxWidth().padding(vertical = 2.dp)
                ) {
                    Text(
                        (if (sel) "▶ " else "") + "[${s.eid}] ${s.name}  $mark" +
                            (if (s.hasData) "  ${"%.2f".format(s.dataMb)}MB" else ""),
                        fontSize = 12.sp
                    )
                }
            }
        }
        Spacer(Modifier.height(8.dp))
        Text(status, fontFamily = FontFamily.Monospace, fontSize = 12.sp,
             modifier = Modifier.fillMaxWidth().heightIn(max = 220.dp)
                 .verticalScroll(rememberScrollState()))
    }
}

data class SeriesItem(
    val eid: Int, val name: String, val hasData: Boolean,
    val images: Int, val imagesTotal: Int, val imagesReady: Boolean, val dataMb: Double,
    val prefixes: List<String> = emptyList()      // 卡号前缀（按卡编号搜系列）
)

private fun parseSeries(js: String): List<SeriesItem> {
    val out = ArrayList<SeriesItem>()
    try {
        val arr = JSONArray(js)
        for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            out.add(
                SeriesItem(
                    eid = o.optInt("eid"),
                    name = o.optString("name"),
                    hasData = o.optBoolean("has_data"),
                    images = o.optInt("images"),
                    imagesTotal = o.optInt("images_total"),
                    imagesReady = o.optBoolean("images_ready"),
                    dataMb = o.optDouble("data_mb", 0.0),
                    // 卡号前缀（按卡编号搜系列，如 `THP`/`S130`/`BD/W54`）
                    prefixes = o.optJSONArray("prefixes")?.let { a ->
                        (0 until a.length()).map { i -> a.optString(i) }
                    } ?: emptyList()
                )
            )
        }
    } catch (t: Throwable) {
        Log.w(TAG, "parseSeries failed: ${t.message}")
    }
    return out
}

private fun countItems(js: String): Int = parseSeries(js).size

// ---------------------------------------------------------------- Python 桥

private const val TAG = "WSM0"

/** 同步调用 Python（只在后台线程调用）。 */
private fun py(module: String, fn: String, vararg args: Any?): String =
    try {
        val m = Python.getInstance().getModule(module)
        m.callAttr(fn, *args)?.toString() ?: ""
    } catch (t: Throwable) {
        Log.e(TAG, "python $module.$fn failed", t)
        """{"ok":false,"error":"${t.javaClass.simpleName}: ${t.message}"}"""
    }

/** IO 线程调用（Compose 里用）。 */
private suspend fun pyAsync(module: String, fn: String, vararg args: Any?): String =
    withContext(Dispatchers.IO) { py(module, fn, *args) }

private fun oneLine(s: String): String = s.lineSequence().joinToString(" ").take(4000)

/** 简易美化：JSON 串按逗号换行（失败时原样返回）。 */
private fun pretty(s: String): String =
    if (s.startsWith("{")) s.replace("\", \"", "\",\n\"") else s
