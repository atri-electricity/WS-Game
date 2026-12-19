# -*- coding: utf-8 -*-
"""[M0] Android 端 Python 入口（Kotlin 通过 Chaquopy 调用这里的两个函数）。

只做三件事：
  1. 把 `WS_DATA_ROOT` 指到 Kotlin 传来的应用目录（外部私有目录，免权限且可 adb push）；
  2. `info()`：回报数据根现状 —— 手机上第一眼就能看出「数据有没有灌进去」；
  3. `run()`：调用 `headless_game.main()` 跑一局无头对战，返回 JSON 文本给 UI 显示。

范围（用户口径）：**只用 JP 池**（官网下载路径），不含 EN/CN 导入，不含 AI 编辑/模拟控制台。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys


def _prepare(data_root: str) -> str:
    """设数据根 + 让 `import ws` / `import headless_game` 可用。返回生效的数据根。"""
    root = os.path.abspath(data_root) if data_root else ""
    if root:
        os.environ["WS_DATA_ROOT"] = root
        try:
            os.makedirs(os.path.join(root, "jp_data"), exist_ok=True)
            os.makedirs(os.path.join(root, "jp_img"), exist_ok=True)
            os.makedirs(os.path.join(root, "decks"), exist_ok=True)
        except Exception:
            pass
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    return root


def info(data_root: str = "") -> str:
    """数据根自检：JP 系列文件数 / 卡图数 / 卡组数 + 是否已有可用卡组。"""
    root = _prepare(data_root)
    out = {"data_root": root, "python": sys.version.split()[0], "jp_data": 0,
           "jp_img": 0, "decks": 0, "deck_files": [], "ready": False}
    for key, sub, pat in (("jp_data", "jp_data", ".json"), ("jp_img", "jp_img", ""),
                          ("decks", "decks", ".txt")):
        d = os.path.join(root, sub) if root else ""
        if not d or not os.path.isdir(d):
            continue
        names = [n for n in os.listdir(d) if (not pat or n.endswith(pat))]
        out[key] = len(names)
        if key == "decks":
            out["deck_files"] = sorted(names)[:20]
    out["ready"] = out["jp_data"] > 0 and out["decks"] > 0
    if not out["ready"]:
        out["hint"] = ("把 jp_data/*.json 与 decks/*.txt 放进 %s（或用 M2 的 App 内下载）"
                       % (root or "<数据根>"))
    return json.dumps(out, ensure_ascii=False)


def run(data_root: str = "", games: int = 1) -> str:
    """跑一局无头对战（JP 池），返回 `headless_game` 的 JSON 摘要文本。"""
    root = _prepare(data_root)
    try:
        import headless_game  # noqa: WPS433  （同目录，Chaquopy python srcDir）
    except Exception as e:                                                     # noqa: BLE001
        return json.dumps({"ok": False, "error": "import headless_game 失败：%r" % (e,)},
                          ensure_ascii=False)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            rc = headless_game.main(["--json", "--data-root", root,
                                     "--games", str(max(1, int(games or 1)))])
        except SystemExit as e:                                                # argparse/退出码
            rc = int(getattr(e, "code", 1) or 0)
        except Exception as e:                                                 # noqa: BLE001
            return json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)},
                              ensure_ascii=False)
    # 引擎内部有 `print(..., flush=True)` 的进度行（如「[卡池] 读取 jp 解析缓存 …」）也会进
    # 这个 buffer ⇒ 从**最后一行往前**找第一条能解析成 JSON 的，才是 `headless_game --json` 的产物。
    lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
    for ln in reversed(lines):
        ln = ln.strip()
        if ln.startswith("{"):
            try:
                json.loads(ln)
                return ln
            except Exception:
                continue
    tail = "\n".join(lines[-8:])
    return json.dumps({"ok": rc == 0, "rc": rc, "note": "未捕获到 JSON 摘要",
                       "tail": tail}, ensure_ascii=False)
