plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

android {
    namespace = "com.wsgame.mobile"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.wsgame.mobile"
        minSdk = 24
        targetSdk = 34
        versionCode = 1
        versionName = "0.1-m0"
        // 真机 arm64 + 模拟器 x86_64；只为减小包体时删掉一个
        ndk { abiFilters += listOf("arm64-v8a", "x86_64") }
    }

    buildFeatures { compose = true }
    composeOptions { kotlinCompilerExtensionVersion = "1.5.14" }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }

    packaging {
        resources.excludes += setOf("META-INF/*.kotlin_module")
    }
}

// Chaquopy：内嵌 CPython（引擎 ws/ 当库跑）。
// 若你的 Chaquopy 版本 DSL 不同，可调的两处就是 version 与 pip{}；其余照抄。
chaquopy {
    defaultConfig {
        // Chaquopy 17.0 支持 3.10–3.14 ⇒ 直接对齐仓库桌面端的 3.14（本机 3.14.7）。
        // 引擎纯标准库，`_m0_syntax_check.py` 另按 3.13 语法兜底检查（见 mobile/README.md）。
        version = "3.14"
        pip {
            // M0 不需要第三方包（引擎纯标准库）。
            // M3 渲染卡图时再加：install("Pillow")
        }
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2024.06.00")
    implementation(composeBom)
    implementation("androidx.activity:activity-compose:1.9.0")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.2")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
}
