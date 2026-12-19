# [M0] One-command on-device verification: install APK -> push data -> autorun -> read logcat.
#
# Prereqs:
#   * phone connected by USB with "USB debugging" enabled (accept the RSA prompt on the phone);
#   * `adb devices` lists it (this script checks that first and stops if empty).
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File mobile\verify_on_device.ps1
#   ... -Games 2                 # run 2 games instead of 1
#   ... -SkipPush                # data already pushed, just re-run
#   ... -SdkRoot D:\Android
#
# What it does:
#   1. adb devices (fails fast with a hint if no device)
#   2. adb install -r <apk>
#   3. adb push jp_data / decks  -> /sdcard/Android/data/com.wsgame.mobile/files/
#      (only if those folders exist next to this repo; the app itself downloads nothing yet)
#   4. adb shell am start -n com.wsgame.mobile/.MainActivity --ez autorun true --ei games N
#      -> MainActivity runs "info" + "run" on a background thread and logs lines tagged WSM0
#   5. prints every WSM0 line (INFO / RUN / DONE) - that is the M0 evidence:
#      cards / decks / games[{winner,turns,seconds}] / tkinter_imported=false
#
# ASCII-only messages on purpose: Windows PowerShell 5.1 reads .ps1 as ANSI without a BOM.

param(
    [string]$SdkRoot = "E:\Android",
    # 可选：指定 adb.exe（例如荣耀/华为助手自带的 adb，能认 HDB 接口）
    [string]$Adb = "",
    [string]$Repo = "",
    [int]$Games = 1,
    [int]$WaitSeconds = 90,
    [switch]$SkipPush
)

$ErrorActionPreference = "Continue"
$adb = if ($Adb) { $Adb } else { Join-Path $SdkRoot "platform-tools\adb.exe" }
if (-not (Test-Path $adb)) { throw "adb not found: $adb (run mobile\setup_android_toolchain.ps1 first, or pass -Adb <path>)" }

if (-not $Repo) {
    $here = Split-Path $PSScriptRoot -Parent
    if (Test-Path (Join-Path $here "mobile")) { $Repo = $here } else { $Repo = $PSScriptRoot }
}
$apk = Join-Path $Repo "mobile\android\app\build\outputs\apk\debug\app-debug.apk"
if (-not (Test-Path $apk)) { throw "APK not found: $apk (build it first: cd mobile\android; gradle assembleDebug)" }
$pkg = "com.wsgame.mobile"
$ext = "/sdcard/Android/data/$pkg/files"

Write-Host "[verify] repo : $Repo"
Write-Host "[verify] apk  : $apk"

# ---------------------------------------------------------------- 1) device
$devices = & $adb devices | Select-Object -Skip 1 | Where-Object { $_ -match "\tdevice$" }
if (-not $devices) {
    Write-Host ""
    Write-Host "NO DEVICE. Checklist:"
    Write-Host "  1) USB cable connected (data cable, not charge-only)"
    Write-Host "  2) phone: Settings -> Developer options -> USB debugging ON"
    Write-Host "  3) accept the 'Allow USB debugging?' prompt on the phone (tick 'always')"
    Write-Host "  4) if it still does not show: run  adb kill-server ; adb devices"
    Write-Host "     (Xiaomi/OPPO/vivo also need 'USB install' / 'USB debugging (security settings)')"
    & $adb devices -l
    exit 2
}
Write-Host "[verify] device:"; $devices | ForEach-Object { Write-Host "  $_" }

# ---------------------------------------------------------------- 2) install
Write-Host "[verify] installing..."
& $adb install -r $apk 2>&1 | Select-Object -Last 3

# ---------------------------------------------------------------- 3) push data
if (-not $SkipPush) {
    & $adb shell mkdir -p "$ext/jp_data" "$ext/decks" | Out-Null
    foreach ($sub in @("jp_data", "decks")) {
        $src = Join-Path $Repo $sub
        if (Test-Path $src) {
            Write-Host "[verify] push $sub ..."
            & $adb push $src "$ext/" 2>&1 | Select-Object -Last 2
        } else {
            Write-Host "[verify] (skip) $src not found"
        }
    }
    $cnt = (& $adb shell "ls $ext/jp_data | wc -l") -replace "\D", ""
    Write-Host "[verify] jp_data files on device: $cnt"
}

# ---------------------------------------------------------------- 4) autorun
& $adb logcat -c | Out-Null
Write-Host "[verify] launching with autorun (games=$Games) ..."
& $adb shell am start -n "$pkg/.MainActivity" --ez autorun true --ei games $Games 2>&1 |
    Select-Object -Last 2

# ---------------------------------------------------------------- 5) collect
Write-Host "[verify] waiting up to $WaitSeconds s for WSM0 log lines ..."
$deadline = (Get-Date).AddSeconds($WaitSeconds)
$lines = @()
while ((Get-Date) -lt $deadline) {
    $batch = & $adb logcat -d -s WSM0:I 2>$null
    if ($batch) {
        $lines = $batch
        if ($batch -match "WSM0.*DONE") { break }
    }
    Start-Sleep -Seconds 3
}

Write-Host ""
Write-Host "================ M0 evidence (logcat tag WSM0) ================"
if (-not $lines) {
    Write-Host "(no WSM0 lines - check: app crashed? run  adb logcat -d | Select-String -Pattern 'AndroidRuntime|python')"
} else {
    $lines | ForEach-Object { Write-Host $_ }
}
Write-Host "=============================================================="
if ($lines -match '"tkinter_imported": ?false') {
    Write-Host "[verify] RESULT: tkinter_imported=false -> headless engine confirmed on device"
}
if ($lines -match '"ok": ?true') { Write-Host "[verify] RESULT: a full game completed on device" }
