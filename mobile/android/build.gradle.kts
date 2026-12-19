// 顶层构建脚本：只声明插件版本（真正 apply 在 app/build.gradle.kts）。
// 版本组合：AGP 8.5.2 + Kotlin 1.9.24 + Chaquopy 17.0（Python 3.10–3.14）。
// 选 17.0 而不是 16.1 的原因：官方版本表里 **17.0 才支持 Python 3.14**，与仓库桌面端
// （本机 3.14.7）一致，省掉「手机端解释器比桌面旧」的兼容性风险。
// 若本机 JDK/AGP 不匹配，先改这三行；Chaquopy 版本以 chaquo.com 的 version summary 为准。
plugins {
    id("com.android.application") version "8.5.2" apply false
    id("org.jetbrains.kotlin.android") version "1.9.24" apply false
    id("com.chaquo.python") version "17.0.0" apply false
}
