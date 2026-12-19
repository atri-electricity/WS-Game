# [M0] One-shot Android command-line toolchain installer (NO admin needed).
#
# Installs into <Root> (default E:\Android):
#   <Root>\jdk-17                  Temurin JDK 17 (zip, no registry writes)
#   <Root>\cmdline-tools\latest    Android sdkmanager
#   <Root>\platform-tools          adb / fastboot
#   <Root>\platforms\android-34    Android 14 platform
#   <Root>\build-tools\34.0.0
#   <Root>\gradle-8.7              Gradle (also generates the project wrapper)
#
# Usage (PowerShell 5.1+; script must run with execution policy bypass):
#   powershell -ExecutionPolicy Bypass -File mobile\setup_android_toolchain.ps1
#   powershell -ExecutionPolicy Bypass -File mobile\setup_android_toolchain.ps1 -Root D:\Android
#
# NOTE: messages are ASCII on purpose - Windows PowerShell 5.1 reads .ps1 as
# ANSI unless the file has a UTF-8 BOM, so non-ASCII text here would corrupt parsing.
# Idempotent: existing components are skipped.

param(
    [string]$Root = "E:\Android",
    [int]$ApiLevel = 34,
    [string]$BuildTools = "34.0.0",
    [string]$GradleVersion = "8.7",
    [int]$JdkMajor = 17,
    # Classic cmdline-tools build. NOTE: 16111833 replaced sdkmanager with the new (still rough)
    # `android` CLI whose `sdk list` crashes here, so we pin a build that still ships real sdkmanager.
    [string]$CmdlineToolsVersion = "13114758",
    [switch]$SkipWrapper
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

function Info($m) { Write-Host "[setup] $m" }
function Have($p) { Test-Path -LiteralPath $p }

function Get-Zip($url, $dest) {
    Info "download $url"
    $sw = [Diagnostics.Stopwatch]::StartNew()
    Invoke-WebRequest -Uri $url -OutFile $dest -UseBasicParsing -TimeoutSec 1800
    $sw.Stop()
    $mb = [math]::Round((Get-Item $dest).Length / 1MB, 1)
    Info ("  done: {0} MB in {1:N0}s" -f $mb, $sw.Elapsed.TotalSeconds)
}

function Expand-Move($zip, $inner, $target) {
    $tmp = Join-Path $env:TEMP ("ax_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
    New-Item -ItemType Directory -Path $tmp | Out-Null
    Info "extract $zip"
    Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force
    $src = Join-Path $tmp $inner
    if (-not (Have $src)) {
        $names = (Get-ChildItem $tmp | Select-Object -ExpandProperty Name) -join ", "
        throw "cannot find '$inner' after extract (found: $names)"
    }
    if (Have $target) { Remove-Item -LiteralPath $target -Recurse -Force }
    New-Item -ItemType Directory -Path (Split-Path $target -Parent) -Force | Out-Null
    Move-Item -LiteralPath $src -Destination $target
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
}

New-Item -ItemType Directory -Path $Root -Force | Out-Null
Info "install root: $Root"

# ---------------------------------------------------------------- 1) JDK
$jdkHome = Join-Path $Root "jdk-$JdkMajor"
if (Have (Join-Path $jdkHome "bin\java.exe")) {
    Info "JDK already present: $jdkHome"
} else {
    $jdkZip = Join-Path $env:TEMP "temurin-jdk-$JdkMajor.zip"
    Get-Zip "https://api.adoptium.net/v3/binary/latest/$JdkMajor/ga/windows/x64/jdk/hotspot/normal/eclipse" $jdkZip
    Info "extract JDK"
    Expand-Archive -LiteralPath $jdkZip -DestinationPath $Root -Force
    $dir = Get-ChildItem -LiteralPath $Root -Directory |
        Where-Object { $_.Name -like "jdk-$JdkMajor*" -and $_.Name -ne "jdk-$JdkMajor" } |
        Select-Object -First 1
    if (-not $dir) { throw "no jdk-$JdkMajor* directory after extract" }
    if (Have $jdkHome) { Remove-Item -LiteralPath $jdkHome -Recurse -Force }
    Move-Item -LiteralPath $dir.FullName -Destination $jdkHome
    Remove-Item -LiteralPath $jdkZip -Force -ErrorAction SilentlyContinue
    Info "JDK ready: $jdkHome"
}

$env:JAVA_HOME = $jdkHome
$env:PATH = "$jdkHome\bin;$env:PATH"

# ---------------------------------------------------------------- 2) cmdline-tools
$sdkManager = Join-Path $Root "cmdline-tools\latest\bin\sdkmanager.bat"
if (Have $sdkManager) {
    Info "cmdline-tools already present"
} else {
    $clZip = Join-Path $env:TEMP "cmdline-tools.zip"
    Get-Zip "https://dl.google.com/android/repository/commandlinetools-win-$($CmdlineToolsVersion)_latest.zip" $clZip
    # 新版 CLI 会在 SDK 根写 .sdk/（XML v4）；经典 sdkmanager 只认 v3 ⇒ 先清掉，避免混用
    $stale = Join-Path $Root ".sdk"
    if (Have $stale) { Remove-Item -LiteralPath $stale -Recurse -Force -ErrorAction SilentlyContinue }
    Info "sdkmanager ready: $sdkManager"
}

$env:ANDROID_HOME = $Root
$env:ANDROID_SDK_ROOT = $Root

# ---------------------------------------------------------------- 3) SDK packages
Info "accept licenses and install platform-tools / platforms;android-$ApiLevel / build-tools;$BuildTools"
$sdkArgs = @("--sdk_root=$Root")
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"   # sdkmanager 往 stderr 打 warning 属正常，不能当异常
1..300 | ForEach-Object { "y" } | & $sdkManager @sdkArgs --licenses 2>&1 | Out-Null
1..50 | ForEach-Object { "y" } | & $sdkManager @sdkArgs "platform-tools" "platforms;android-$ApiLevel" "build-tools;$BuildTools" 2>&1 |
    Select-Object -Last 3
$ErrorActionPreference = $prevEap
if (-not (Have (Join-Path $Root "platform-tools\adb.exe"))) { throw "platform-tools install failed" }
if (-not (Have (Join-Path $Root "platforms\android-$ApiLevel"))) { throw "platforms;android-$ApiLevel install failed" }

# ---------------------------------------------------------------- 4) Gradle
$gradleHome = Join-Path $Root "gradle-$GradleVersion"
if (Have (Join-Path $gradleHome "bin\gradle.bat")) {
    Info "Gradle already present: $gradleHome"
} else {
    $gZip = Join-Path $env:TEMP "gradle-$GradleVersion-bin.zip"
    Get-Zip "https://services.gradle.org/distributions/gradle-$GradleVersion-bin.zip" $gZip
    Expand-Move $gZip "gradle-$GradleVersion" $gradleHome
    Remove-Item -LiteralPath $gZip -Force -ErrorAction SilentlyContinue
}
$gradleBat = Join-Path $gradleHome "bin\gradle.bat"

# ---------------------------------------------------------------- 5) project glue
$proj = Join-Path (Split-Path $PSScriptRoot -Parent) "mobile\android"
if (-not (Have $proj)) { $proj = Join-Path $PSScriptRoot "android" }
if (Have $proj) {
    $lp = Join-Path $proj "local.properties"
    $sdkEsc = $Root -replace '\\', '\\'
    Set-Content -LiteralPath $lp -Value "sdk.dir=$sdkEsc" -Encoding ASCII
    Info "wrote $lp"
    if (-not $SkipWrapper -and -not (Have (Join-Path $proj "gradlew.bat"))) {
        Info "generate Gradle wrapper (gradle wrapper --gradle-version $GradleVersion)"
        Push-Location $proj
        try { & $gradleBat wrapper --gradle-version $GradleVersion --distribution-type bin 2>&1 | Select-Object -Last 3 }
        finally { Pop-Location }
    }
} else {
    Info "WARNING: project dir not found, skipped local.properties/wrapper"
}

# ---------------------------------------------------------------- 6) summary
Info "all done."
Write-Host ""
Write-Host "Set these in a NEW terminal (or use the full paths):"
Write-Host "  `$env:JAVA_HOME    = $jdkHome"
Write-Host "  `$env:ANDROID_HOME = $Root"
Write-Host "  PATH += $jdkHome\bin;$Root\platform-tools;$gradleHome\bin"
Write-Host ""
& (Join-Path $jdkHome "bin\java.exe") -version 2>&1 | Select-Object -First 1
& (Join-Path $Root "platform-tools\adb.exe") version | Select-Object -First 1
& $gradleBat --version | Select-String "Gradle "
