# -*- coding: utf-8 -*-
"""[M3] Android 端「对战」入口（Kotlin 通过 Chaquopy 调用）。

与 `m0_main.py` / `m2_main.py` 同一套约定：函数返回 **JSON 字符串**。

    init(data_root)                设数据根 + 导入路径（幂等；不装载卡池）
    info()                         卡池/卡组概况（首次调用会装载卡池，约 1s）
    decks()                        可用卡组名列表
    start(deck_a, deck_b, seed)    开一局（人 = seat 0，AI = seat 1）
    state(log_tail)                一帧完整状态（UI 每 0.3-0.7s 轮询）
    answer(seq, payload_json)      回答当前决策请求（字段随 kind 变，见 m3_room 文档）
    op(action_json)                主阶段操作：{"kind":"play","hand_idx":i,"pos":p} /
                                   {"kind":"event","hand_idx":i} / {"kind":"act","pos":p,"ab":k} /
                                   {"kind":"move","frm":a,"to":b} / {"kind":"end"}
    zone(seat, name)               取某区域全量卡列表（休息室/等级/时计/回忆/高潮区）
    auto(on)                       托管开关（自动回答 + 自动出牌；验收/演示用）
    quit()                         结束当前对局
    selftest(games, seed)          **无头托管跑 N 局**（真机验收用，不需要 UI）

范围：只用 JP 池；对战逻辑全部来自 `ws/`，本模块只做线程/JSON 包装。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

_LOCK = threading.RLock()          # 卡池/会话懒加载：UI 轮询线程与 autorun 线程可能同时进来
_S: dict = {"root": "", "ok": False, "error": "", "pool": None, "sess": None,
            "load_seconds": 0.0}


def _bootstrap() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)


def _j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


def init(data_root: str = "") -> str:
    """设数据根 + 让 `ws/`、`m3_room` 可导入（幂等）。"""
    _bootstrap()
    root = os.path.abspath(data_root) if data_root else ""
    try:
        from headless_game import set_data_root, _ensure_import_path
        set_data_root(root)
        _ensure_import_path()
        if root:
            for sub in ("jp_data", "jp_img", "decks"):
                try:
                    os.makedirs(os.path.join(root, sub), exist_ok=True)
                except Exception:
                    pass
        _S.update(root=root, ok=True, error="")
    except Exception as e:                                                     # noqa: BLE001
        _S.update(root=root, ok=False, error="%s: %s" % (type(e).__name__, e))
    return _j({"ok": _S["ok"], "root": _S["root"], "error": _S["error"]})


def _pool():
    """懒装载卡池（首次约 2s；之后复用）。多线程安全（RLock 可重入：`_sess` 内层还会调它）。"""
    if _S["pool"] is None:
        with _LOCK:
            if _S["pool"] is None:
                from ws import pool as pool_mod
                t0 = time.perf_counter()
                _S["pool"] = pool_mod.load(jp=True, local=False, with_decks=True)
                _S["load_seconds"] = round(time.perf_counter() - t0, 3)
    return _S["pool"]


def _sess():
    import m3_room
    with _LOCK:
        if _S["sess"] is None:
            _S["sess"] = m3_room.M3Session(_pool())
        return _S["sess"]


def info() -> str:
    """卡池/卡组概况（首次调用装载卡池）。"""
    try:
        pool = _pool()
        sess = _sess()
        import m3_room as _mr
        from ws import app_path
        img_dir = app_path("jp_img")            # Kotlin 侧拼 `<img_dir>/<img>` 解码
        n_img = len(_mr.CARD_IMG)
        return _j({"ok": True, "cards": len(pool.cards), "cards_jp": len(pool.cards_jp),
                   "decks": sorted(sess.decks.keys()), "load_seconds": _S["load_seconds"],
                   "img_dir": img_dir, "img_map": n_img})
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


def decks() -> str:
    try:
        sess = _sess()
        return _j({"ok": True, "decks": sorted(sess.decks.keys())})
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "decks": []})


def start(deck_a: str = "", deck_b: str = "", seed: int = 0, auto: bool = False) -> str:
    """开一局：人坐 seat 0（AI 对手坐 seat 1）。"""
    try:
        sess = _sess()
        r = sess.start(deck_a=str(deck_a or ""), deck_b=str(deck_b or ""),
                       seed=int(seed), auto=bool(auto))
        return _j(r)
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


def state(log_tail: int = 60) -> str:
    """一帧 UI 状态（含 req / actions / snap / logs）。"""
    try:
        sess = _S["sess"]
        if sess is None:
            return _j({"ok": False, "error": "未开局", "running": False,
                       "decks": sorted(_sess().decks.keys())})
        return _j(sess.state(log_tail=int(log_tail)))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "running": False})


def answer(seq: int, payload_json: str = "{}") -> str:
    try:
        return _j(_sess().answer(int(seq), payload_json or "{}"))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


def op(action_json: str = "{}") -> str:
    try:
        return _j(_sess().op(action_json or "{}"))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


def zone(seat: int = 0, name: str = "wr") -> str:
    try:
        sess = _S["sess"]
        if sess is None or sess.room is None:
            return _j({"ok": False, "error": "未开局", "cards": []})
        return _j(sess.room.zone(int(seat), str(name)))
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e), "cards": []})


def auto(on: bool = True) -> str:
    try:
        sess = _sess()
        r = sess.start_auto() if on else sess.stop_auto()
        return _j(r)
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


def quit() -> str:                                                             # noqa: A001
    try:
        r = {}
        if _S["sess"] is not None:
            r = _S["sess"].quit()
        return _j(r or {"ok": True})
    except Exception as e:                                                     # noqa: BLE001
        return _j({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})


def selftest(games: int = 1, seed: int = 0, timeout: float = 180.0) -> str:
    """**真机无头验收**：托管连打 N 局，返回每局结果 + 协议覆盖统计。

    与桌面 `_m3_selftest.py` 同一套逻辑（只是不跑假 UI 轮询线程），
    用途是证明「手机上这套房间/协议能自己跑完对局」。
    """
    import m3_room
    out = {"ok": True, "games": [], "kinds": {}, "load_seconds": 0.0}
    try:
        pool = _pool()
        out["load_seconds"] = _S["load_seconds"]
        out["cards"] = len(pool.cards)
        for i in range(max(1, int(games))):
            sess = m3_room.M3Session(pool)
            t0 = time.perf_counter()
            started = sess.start(seed=int(seed) + i, auto=True)
            if not started.get("ok"):
                out["games"].append({"ok": False, "error": started.get("error")})
                out["ok"] = False
                continue
            finished = sess.wait(timeout=float(timeout))
            room = sess.room
            kinds = dict(room.stats.get("kind", {})) if room is not None else {}
            for k, v in kinds.items():
                out["kinds"][k] = out["kinds"].get(k, 0) + v
            out["games"].append({
                "ok": bool(sess.result) and not sess.error,
                "finished": bool(finished),
                "error": sess.error,
                "result": sess.result,
                "ops": int(room.stats.get("op", 0)) if room is not None else 0,
                "answers": int(room.stats.get("answer", 0)) if room is not None else 0,
                "kinds": kinds,
                "log_lines": len(room.logs) if room is not None else 0,
                "log_tail": list(room.logs)[-6:] if room is not None else [],
                "seconds": round(time.perf_counter() - t0, 2),
            })
            if not out["games"][-1]["ok"]:
                out["ok"] = False
            sess.quit()
        out["kind_total"] = sum(out["kinds"].values())
        out["kind_count"] = len(out["kinds"])
    except Exception as e:                                                     # noqa: BLE001
        import traceback
        traceback.print_exc()
        out.update(ok=False, error="%s: %s" % (type(e).__name__, e))
    return _j(out)
