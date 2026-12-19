package com.wsgame.mobile

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.util.LruCache
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File
import java.util.Collections

/**
 * [M3b] 卡图加载：内存 LRU + 按目标宽度采样解码；另加载**卡背**（`assets/cardback.png`）。
 *
 * 卡图是官网下载的 PNG（20724 张 / 3.2GB，中位 132KB，约 400×560），
 * 存在 `<数据根>/jp_img/<image>`；`image` 由投影/请求里的 `img` 字段给出（相对路径）。
 * **不需要 Pillow**：Kotlin 侧 BitmapFactory 直接解码即可。
 *
 * 卡背取自桌面同一份资源 `assets/cardback.png`（桌面 `ws/tkui.py:3037` 用它画里向卡/库存/牌组），
 * 已随 APK 打包（`app/src/main/assets/cardback.png`）。
 */
object M3Images {
    private const val MAX_BYTES = 24 * 1024 * 1024

    private val cache = object : LruCache<String, Bitmap>(MAX_BYTES) {
        override fun sizeOf(key: String, value: Bitmap): Int = value.byteCount
    }
    private val failed: MutableSet<String> = Collections.synchronizedSet(HashSet<String>())
    private val lastFail = java.util.concurrent.atomic.AtomicReference("")
    private var cardBack: Bitmap? = null
    private var cardBackTried = false

    /** 同步取缓存（命中则无需协程）。 */
    fun peek(dir: String, rel: String, reqW: Int): Bitmap? {
        if (dir.isEmpty() || rel.isEmpty()) return null
        return cache.get("$dir/$rel@$reqW")
    }

    suspend fun load(dir: String, rel: String, reqW: Int): Bitmap? {
        if (dir.isEmpty() || rel.isEmpty()) return null
        val key = "$dir/$rel@$reqW"
        cache.get(key)?.let { return it }
        if (failed.contains(key)) return null
        return withContext(Dispatchers.IO) {
            try {
                val f = File(dir, rel)
                if (!f.isFile) {
                    failed.add(key)
                    lastFail.set("缺文件 " + f.absolutePath)
                    return@withContext null
                }
                val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                BitmapFactory.decodeFile(f.absolutePath, bounds)
                var sample = 1
                val w = if (bounds.outWidth > 0) bounds.outWidth else reqW
                while (w / (sample * 2) >= reqW) sample *= 2
                val opts = BitmapFactory.Options().apply { inSampleSize = sample }
                val bm = BitmapFactory.decodeFile(f.absolutePath, opts)
                if (bm == null) {
                    failed.add(key)
                    lastFail.set("解码失败 " + f.absolutePath)
                    null
                } else {
                    cache.put(key, bm)
                    bm
                }
            } catch (e: Throwable) {
                failed.add(key)
                lastFail.set(e.javaClass.simpleName + ": " + e.message + " @ " + dir + "/" + rel)
                null
            }
        }
    }

    /** 卡背（APK 内置 `assets/cardback.png`）；读不到返回 null，调用方退回纯色占位。 */
    fun back(ctx: Context): Bitmap? {
        if (!cardBackTried) {
            cardBackTried = true
            cardBack = runCatching {
                ctx.assets.open("cardback.png").use { BitmapFactory.decodeStream(it) }
            }.getOrNull()
        }
        return cardBack
    }

    fun stats(): String = "cache=${cache.size()}/${MAX_BYTES / 1024 / 1024}MB failed=${failed.size}" +
            (if (lastFail.get().isEmpty()) "" else " 末次:" + lastFail.get().takeLast(70))
}

/**
 * 一张卡图。`rel` 为空或解码失败时画浅色占位（调用方自己放文字兜底）。
 *
 * @param reqW 期望宽度（px）：手牌 ~240、舞台 ~260、弹窗小图 ~96
 */
@Composable
fun CardImage(dir: String, rel: String?, modifier: Modifier = Modifier, reqW: Int = 280) {
    var bmp by remember(rel, dir) { mutableStateOf(M3Images.peek(dir, rel ?: "", reqW)) }
    LaunchedEffect(rel, dir, reqW) {
        if (rel.isNullOrEmpty()) {
            bmp = null
        } else if (bmp == null) {
            bmp = M3Images.load(dir, rel, reqW)
        }
    }
    val b = bmp
    if (b != null) {
        Image(bitmap = b.asImageBitmap(), contentDescription = null,
            modifier = modifier, contentScale = ContentScale.Fit)
    } else {
        Box(modifier.background(Color(0x3DFFFFFF)))
    }
}

/** 卡背（里向卡 / 未揭示的翻牌 / 牌组区）。 */
@Composable
fun CardBack(modifier: Modifier = Modifier, rotateDeg: Float = 0f) {
    val ctx = LocalContext.current
    val bm = remember { M3Images.back(ctx) }
    val b = bm
    if (b != null) {
        Image(bitmap = b.asImageBitmap(), contentDescription = null,
            modifier = modifier.rotate(rotateDeg), contentScale = ContentScale.Fit)
    } else {
        Box(modifier.rotate(rotateDeg).background(Color(0xFF37474F)), contentAlignment = Alignment.Center) {
            Text("裏", fontSize = 12.sp, color = Color(0xFFB0BEC5))
        }
    }
}

/**
 * 棋盘/手牌上的一张卡：**卡图为主**，底部只压**一行**小字信息条。
 *
 * 与桌面一致（`mobile/desktop_board_reference.md` §1.3）：桌面的舞台格**不显示卡名**
 * （卡图上本来就有名字），只有 `攻N 魂N LN 费N` 一行 +（攻击中/指示物时）第二行；
 * 手牌格更简，只有 `LN 費N`。此前手机端把卡名 2 行 + 数值 + 状态三行压在底部，
 * 小卡上几乎盖住了整张卡图 —— 现在压成一行、字号 9sp、底色 60% 黑。
 *
 * @param line1 卡名：**保留参数但不再渲染**（桌面不显示；卡图自带名字）
 * @param line2 数值行（底部那一行）
 * @param line3 角标（如「可打出」/原因）：画在**右上角**，不占卡面
 * @param rotateDeg 横置卡：桌面用旋转表示（我方 270°/对方 90°），这里传 90f
 */
@Composable
fun CardFace(
    dir: String,
    rel: String?,
    line1: String,
    line2: String,
    modifier: Modifier,
    reqW: Int = 300,
    tint: Color = Color(0x00000000),
    line3: String = "",
    line3Color: Color = Color(0xFFFFFFFF),
    rotateDeg: Float = 0f,
    faceDown: Boolean = false,
) {
    Box(modifier.background(tint)) {
        if (faceDown) {
            CardBack(Modifier.fillMaxSize(), rotateDeg)
        } else {
            CardImage(dir, rel, Modifier.fillMaxSize().rotate(rotateDeg), reqW)
        }
        if (line2.isNotEmpty()) {
            Text(line2, fontSize = 9.sp, color = Color(0xFFFFFFFF), maxLines = 1,
                modifier = Modifier.align(Alignment.BottomStart).fillMaxWidth()
                    .background(Color(0x99000000)).padding(horizontal = 2.dp))
        }
        if (line3.isNotEmpty()) {
            Text(line3, fontSize = 8.sp, color = line3Color, maxLines = 1,
                fontWeight = FontWeight.Bold,
                modifier = Modifier.align(Alignment.TopEnd)
                    .background(Color(0x99000000)).padding(horizontal = 2.dp))
        }
    }
}
