# -*- coding: utf-8 -*-
"""发布目录部署：复制程序资源/文档/系列索引，创建空数据目录占位。

发布包不含任何卡牌数据与卡图：
- 卡牌数据（jp_data/{数字}.json 等）与卡图（jp_img/）一律不打包，
  由用户从官网抓取生成或自行放置；
- 客户端携带「卡牌库目录」jp_data 的**索引元数据**（官网规则 title 表、
  expansion 名索引、前缀映射、卡号修正表、抓取跟踪），
  供抓取界面直接选择系列/卡盒，无需先抓一遍；
- 服务器不携带数据：启动时自动访问同级 WSGServer 旁的 WSGame 客户端
  数据目录（可用 --data 指定）。
"""
import os
import re
import shutil

ROOT = os.path.dirname(os.path.abspath(__file__))

# 卡牌数据文件（不打包）：纯数字系列文件 {eid}.json 与 {eid}.unknown.jsonl
_CARD_DATA_RE = re.compile(r"^\d+(\.unknown)?\.jsonl?$")
# 运行时生成文件（本机缓存/日志）：不随发布包分发（用户运行后自动重建）
_RUNTIME_FILES = {"crash_log.txt", "img_index_cache.json",
                  "parse_status_cache.json", "update_log.txt"}

# 服务器一键启动脚本（公网/ZeroTier 联机：监听所有网卡）。每次部署自动重建，
# 避免 PyInstaller 重建 dist 目录后丢失。提示文案用英文：bat 由 UTF-8 写出，
# cmd 默认按 GBK 解析，中文会乱码。
# 说明：
#   --host 0.0.0.0  → 仅 IPv4（端口映射/ZeroTier 场景）
#   --host ::       → IPv4+IPv6 双栈（公网 IPv6 直连场景，IPv4 客户端也可连）
#   --tunnel        → 内置 cloudflared quick tunnel：打印 wss://xxx.trycloudflare.com
#                     公网地址（对手填 wss:// 地址即可；需 cloudflared.exe 同目录/PATH）
_SERVER_BAT = """@echo off
cd /d "%~dp0"
echo ============================================
echo  WS Server (dual-stack 0.0.0.0 + [::] :57321)
echo  Keep this window open while playing.
echo  IPv6 direct: client fills [HOST-IPv6]:57321
echo  Public (no port-forward): run  WSGServer.exe --tunnel
echo    - it prints wss://xxx.trycloudflare.com for opponents
echo    - needs cloudflared.exe next to this exe or in PATH
echo ============================================
WSGServer.exe --host :: --port 57321
pause
"""


def ensure_empty_dir(p: str) -> None:
    if not os.path.isdir(p):
        os.makedirs(p)


def deploy_jp_index(src: str, dst: str) -> int:
    """复制 jp_data 索引元数据（跳过卡牌数据文件），返回复制数量。"""
    n = 0
    if not os.path.isdir(src):
        return 0
    dst_jp = os.path.join(dst, "jp_data")
    ensure_empty_dir(dst_jp)
    for fn in sorted(os.listdir(src)):
        if _CARD_DATA_RE.match(fn) or fn in _RUNTIME_FILES:
            continue  # 卡牌数据/运行时缓存日志：不打包
        sp = os.path.join(src, fn)
        if os.path.isfile(sp):
            shutil.copy2(sp, os.path.join(dst_jp, fn))
            n += 1
    return n


def main() -> None:
    dst = os.path.join(ROOT, "dist", "WSGame")
    sdst = os.path.join(ROOT, "dist", "WSGServer")
    for d in (dst, sdst):
        if not os.path.isdir(d):
            raise SystemExit(f"缺少目录：{d}（请先运行 PyInstaller 打包）")

    # 主程序：程序资源 assets
    src_assets = os.path.join(ROOT, "assets")
    if os.path.isdir(src_assets):
        dst_assets = os.path.join(dst, "assets")
        if os.path.isdir(dst_assets):
            shutil.rmtree(dst_assets)
        shutil.copytree(src_assets, dst_assets)

    # [R465] 程序资源 static：触发图标 + Web 界面（Tk 端要 icons，Web 卡详情要 icons + index.html）
    #   —— 与 `assets/` 同级的程序资源，两份发布包都带；`_sheet.png` 是拼版预览（开发用）不分发。
    src_static = os.path.join(ROOT, "static")
    if os.path.isdir(src_static):
        n_icon = 0
        for d in (dst, sdst):
            dst_static = os.path.join(d, "static")
            if os.path.isdir(dst_static):
                shutil.rmtree(dst_static)
            shutil.copytree(src_static, dst_static,
                            ignore=shutil.ignore_patterns("_sheet.png", "*.tmp"))
            if d == dst:
                n_icon = len([f for f in os.listdir(os.path.join(dst_static, "icons"))
                              if f.endswith(".png")]) if os.path.isdir(
                    os.path.join(dst_static, "icons")) else 0
        print(f"  [static] static/ 已随客户端与服务器分发（图标 {n_icon} 个 + index.html）")

    # 用户文档：两份都放
    manual = os.path.join(ROOT, "使用说明.md")
    if os.path.isfile(manual):
        for d in (dst, sdst):
            shutil.copy2(manual, os.path.join(d, "使用说明.md"))

    # 客户端：jp_data 索引元数据（系列/卡盒选择抓取用，非卡牌数据）
    n_idx = deploy_jp_index(os.path.join(ROOT, "jp_data"), dst)

    # 禁限表（官网抓取生成的规则文件，非卡牌数据；发布包携带，
    # 用户可在程序内点「更新禁限表」覆盖为最新）
    bl_src = os.path.join(ROOT, "banlist.json")
    if os.path.isfile(bl_src):
        shutil.copy2(bl_src, os.path.join(dst, "banlist.json"))

    # 空数据目录占位（用户自行放置数据 / 由程序生成）
    for sub in ("jp_img", "decks", "ai_profiles", "ws_data"):
        ensure_empty_dir(os.path.join(dst, sub))
    for sub in ("jp_data", "decks"):
        ensure_empty_dir(os.path.join(sdst, sub))

    # 服务器一键启动脚本（公网/ZeroTier 联机）——每次部署重建
    with open(os.path.join(sdst, "启动公网服务器.bat"), "w",
              encoding="utf-8") as _f:
        _f.write(_SERVER_BAT)

    # cloudflared 免安装便携版：根目录存在则随服务器包分发（WSGServer --tunnel 用）
    cf_src = os.path.join(ROOT, "cloudflared.exe")
    if os.path.isfile(cf_src):
        shutil.copy2(cf_src, os.path.join(sdst, "cloudflared.exe"))
        print("  [cloudflared] cloudflared.exe 已随服务器包分发（--tunnel 公网隧道用）")
    else:
        print("  [cloudflared] 未找到根目录 cloudflared.exe（跳过；--tunnel 需用户自备）")

    print(f"部署完成：发布包不含卡牌数据与卡图；客户端 jp_data 携带 {n_idx} 个索引元数据文件")


if __name__ == "__main__":
    main()
