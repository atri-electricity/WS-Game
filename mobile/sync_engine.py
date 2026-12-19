# -*- coding: utf-8 -*-
"""[M0] 把仓库里的引擎同步进 Android 工程（Chaquopy 只打包 python 源目录里的 `.py`）。

同步内容：
  * `<repo>/ws/**.py`                    → `mobile/android/app/src/main/python/ws/`
  * `mobile/headless_game.py`            → `.../python/headless_game.py`

**不同步**卡数据/卡图（`jp_data`/`ws_data`/`jp_img`/`decks`）——按项目既有打包政策，
App 包内不携带任何数据，运行时由用户在 App 内下载或 `adb push` 到数据根
（见 `mobile/README.md`）。

用法：
  python mobile/sync_engine.py            # 同步（默认）
  python mobile/sync_engine.py --check    # 只检查是否已同步（CI/构建前用）
"""
from __future__ import annotations

import argparse
import filecmp
import os
import shutil
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(_HERE)
SRC_PKG = os.path.join(REPO, "ws")
DST_PY = os.path.join(_HERE, "android", "app", "src", "main", "python")
DST_PKG = os.path.join(DST_PY, "ws")
EXTRA = ("headless_game.py", "m2_download.py", "m3_room.py", "m4_pool.py",
         "m4_deck.py", "m4_reparse.py")

# 程序资源（不是 .py，但要随 APK 一起走）：桌面同一份卡背图
ASSETS = (("assets", "cardback.png"),)



def _py_files(root: str):
    for dirpath, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for n in sorted(names):
            if n.endswith(".py"):
                yield os.path.join(dirpath, n)


def sync(check_only: bool = False) -> int:
    pairs = [(p, os.path.join(DST_PKG, os.path.relpath(p, SRC_PKG)))
             for p in _py_files(SRC_PKG)]
    for n in EXTRA:
        pairs.append((os.path.join(_HERE, n), os.path.join(DST_PY, n)))
    missing, stale, same = [], [], 0
    for src, dst in pairs:
        if not os.path.isfile(dst):
            missing.append(dst)
        elif not filecmp.cmp(src, dst, shallow=False):
            stale.append(dst)
        else:
            same += 1
    print("引擎源文件 %d 个｜已同步 %d｜缺失 %d｜内容不同 %d"
          % (len(pairs), same, len(missing), len(stale)))
    if check_only:
        for p in (missing + stale)[:10]:
            print("   待同步：%s" % os.path.relpath(p, REPO))
        return 1 if (missing or stale) else 0
    os.makedirs(DST_PKG, exist_ok=True)
    # 卡背等程序资源：<repo>/assets/* -> app/src/main/assets/
    dst_assets = os.path.join(_HERE, "android", "app", "src", "main", "assets")
    os.makedirs(dst_assets, exist_ok=True)
    for rel in ASSETS:
        src = os.path.join(REPO, *rel)
        dst = os.path.join(dst_assets, rel[-1])
        if os.path.isfile(src):
            shutil.copy2(src, dst)
            print("资源 %s -> %s" % (rel[-1], os.path.relpath(dst, REPO)))

    # 触发图标（static/icons/*.png，14 个约 72KB）：详情页「触发」与卡面画真图标用
    src_icons = os.path.join(REPO, "static", "icons")
    dst_icons = os.path.join(dst_assets, "icons")
    if os.path.isdir(src_icons):
        os.makedirs(dst_icons, exist_ok=True)
        _n = 0
        for _fn in sorted(os.listdir(src_icons)):
            if _fn.endswith(".png"):
                shutil.copy2(os.path.join(src_icons, _fn), os.path.join(dst_icons, _fn))
                _n += 1
        print("资源 static/icons/*.png -> %s（%d 个）"
              % (os.path.relpath(dst_icons, REPO), _n))
    for src, dst in pairs:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
    print("已同步到 %s" % os.path.relpath(DST_PY, REPO))
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只检查，不写")
    a = ap.parse_args()
    raise SystemExit(sync(check_only=a.check))
