# -*- coding: utf-8 -*-
"""Weiss Schwarz game engine.

app_root()：统一数据根目录——
- 开发/源码运行时：项目根（ws/ 的上一级）
- PyInstaller 打包后（sys.frozen）：可执行文件所在目录（数据外置、可写）

data_paths.json：可配置外部数据路径（EN/CN 卡牌数据目录等），
字段：en_cards / cn_cards / macro_lib / csm_deck。缺省回退内置默认路径。
"""
import json
import os
import sys

__all__ = ["app_root", "app_path", "load_data_paths", "save_data_paths"]

_DATA_PATHS_FILE = "data_paths.json"


def app_root() -> str:
    """数据根目录（decks/jp_data/jp_img/ai_profiles/banlist.json 等所在处）。
    优先级：环境变量 WS_DATA_ROOT（服务器指向客户端数据目录）> 打包 exe 目录 > 项目根。"""
    env = os.environ.get("WS_DATA_ROOT")
    if env:
        return env
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def app_path(*parts: str) -> str:
    """数据根下的子路径（如 app_path('jp_data')、app_path('assets', 'cardback.png')）。"""
    return os.path.join(app_root(), *parts)


def load_data_paths() -> dict:
    """读取 data_paths.json（数据根下）；无文件/解析失败返回 {}（调用方回退默认）。"""
    p = app_path(_DATA_PATHS_FILE)
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return {}


def save_data_paths(paths: dict) -> None:
    """写入 data_paths.json（数据根下）。"""
    p = app_path(_DATA_PATHS_FILE)
    try:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(paths, f, ensure_ascii=False, indent=2)
    except Exception:
        pass
