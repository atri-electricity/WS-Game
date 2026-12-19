# -*- coding: utf-8 -*-
"""禁限表：抓取日文官网（ws-tcg.com/rules/deck_rule/）HTML 禁限表 → 本地
banlist.json；提供卡组检查（禁止卡 / 组内合计限制，如「3種選抜」= 组内合计
最多 1 张）。"""
import io, json, os, re, ssl, sys, time, urllib.request
from typing import Any, Dict, List, Optional, Tuple

from . import app_path

_BANLIST_PATH = app_path("banlist.json")
_SOURCE_URL = "https://ws-tcg.com/rules/deck_rule/"
_CTX = ssl.create_default_context()

# 限制方式解析（官网 Neo-Standard 实际出现的）：
#   使用不可        → 禁止（banned）
#   X種選抜         → 选拔（组内合计 ≤1）
#   X枚まで使用可   → 限制（组内合计 ≤X）
def _limit_info(lim: str) -> Optional[tuple]:
    """返回 (max, 描述, kind)；非限制方式返回 None。max=0 → banned。"""
    if not lim:
        return None
    if re.fullmatch(r"使用不可", lim):
        return (0, "禁止", "banned")
    m = re.fullmatch(r"(\d+)種選抜", lim)
    if m:
        return (1, "选拔", "limited")
    m = re.fullmatch(r"(\d+)枚まで使用可", lim)
    if m:
        return (int(m.group(1)), "限制", "limited")
    return None

# 支持预组编号（-T16）与稀有度后缀（P09S 等）
_CARD_RE = re.compile(r"[A-Za-z]{1,8}/[A-Za-z0-9]{1,6}-[A-Za-z0-9]*\d{2,3}[A-Za-z0-9]*")


def _http_get(url: str, timeout: int = 40) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as r:
        return r.read().decode("utf-8", errors="replace")


def _parse_section(lines: List[str], start: int, end: int) -> Dict[str, Any]:
    """解析 lines[start:end] 的禁限段。
    结构（去标签后的行序列）：
      系列名 / 格式名
      限制方式（3種選抜 / 使用不可 …）
      卡名
      卡号行（官网每卡号单独一行，"/" 为分隔行）
    → {banned:[...], groups:[{name, series, limit_type, max, ids}]}"""
    fmt = {"banned": [], "groups": []}
    i = start
    current_lim: Optional[str] = None     # 限制方式行持续生效
    current_group: Optional[dict] = None  # 当前限制方式段累积的组
    while i < end:
        line = lines[i]
        if not line:
            i += 1
            continue
        # 限制方式行（使用不可 / X種選抜 / X枚まで使用可）：持续到下一限制方式。
        # 同一限制方式段内的所有卡名+卡号合并为一个组（官网语义：
        # X種選抜 = 段内 X 种卡只能选一种，合计受上限约束）——不可按卡名拆组
        info = _limit_info(line)
        if info is not None:
            # 切换限制方式段：先把上一段累积的组写入
            if current_group is not None and current_group["ids"]:
                fmt["groups"].append(current_group)
                current_group = None
            current_lim = line
            i += 1
            continue
        # 当前行是卡号行 → 合并连续卡号（官网每卡号单独一行，"/" 为分隔行）
        if _CARD_RE.search(line):
            ids: List[str] = []
            k = i
            while k < end and (_CARD_RE.search(lines[k]) or lines[k] in ("/", "／")):
                m = _CARD_RE.search(lines[k])
                if m:
                    ids.append(m.group(0))
                k += 1
            # 卡名 = 卡号块前的行（跳过分隔行）
            j = i - 1
            while j >= 0 and (lines[j] in ("/", "／") or not lines[j]):
                j -= 1
            name = lines[j] if j >= 0 else ""
            series = lines[j - 2] if j >= 2 else ""
            info = _limit_info(current_lim) if current_lim else None
            if info is not None:
                max_n, desc, kind = info
                if kind == "banned":
                    fmt["banned"].extend(ids)
                else:
                    if current_group is None:
                        current_group = {"name": name, "series": series,
                                         "limit_type": current_lim,
                                         "max": max_n, "desc": desc, "ids": []}
                    current_group["ids"].extend(ids)
            i = k
            continue
        i += 1
    # 收尾：把累积的组写入（保留组内首个卡名）
    if current_group is not None and current_group["ids"]:
        fmt["groups"].append(current_group)
    return fmt


def fetch_official_banlist() -> Optional[Dict[str, Any]]:
    """抓取日文官网 deck_rule 页面并解析禁限表。解析以官网「タップで表示」
    折叠块为锚点：每个「YYYY年度(前期|後期) ネオスタンダード構築/スタンダード
    構築」标题 + 其后的「タップで表示」行构成一个块，块内「使用制限の対象
    カード」段即该格式的完整禁限表（不读取块外的「制限改定 変更点」区域）。
    失败返回 None。"""
    html = _http_get(_SOURCE_URL)
    text = re.sub(r"<script.*?</script>", " ", html, flags=re.S)
    text = re.sub(r"<style.*?</style>", " ", text, flags=re.S)
    text = re.sub(r"<[^>]+>", "\n", text)
    text = re.sub(r"\n+", "\n", text)
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    # 定位折叠块：标题行（年度+格式）+ 下一行「タップで表示」
    blocks: List[tuple] = []
    for i, l in enumerate(lines):
        m = re.search(r"(\d{4}年度(?:前期|後期))\s*(ネオスタンダード構築|スタンダード構築[^\s]*)", l)
        if m and i + 1 < len(lines) and "タップで表示" in lines[i + 1]:
            fmt_name = "neo" if "ネオスタンダード" in m.group(2) else "standard"
            blocks.append((i, m.group(1), fmt_name))
    if not blocks:
        return None
    # 块内找「対象カードです」起点 → 解析到下一块/页尾
    formats: Dict[str, Any] = {}
    ver = blocks[-1][1]   # 最新期版本
    for idx, (bi, _year, fmt_name) in enumerate(blocks):
        b_end = blocks[idx + 1][0] if idx + 1 < len(blocks) else len(lines)
        seg_lines = lines[bi:b_end]
        start = 0
        for k, l in enumerate(seg_lines):
            if "使用制限の対象カード" in l:
                start = k + 1
                break
        parsed = _parse_section(seg_lines, start, len(seg_lines))
        formats[fmt_name] = parsed
    return {"version": ver, "source": _SOURCE_URL,
            "updated": time.strftime("%Y-%m-%d"), "formats": formats}


def save_banlist(data: Dict[str, Any]) -> str:
    with open(_BANLIST_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    return _BANLIST_PATH


def load_banlist() -> Dict[str, Any]:
    if os.path.isfile(_BANLIST_PATH):
        try:
            with open(_BANLIST_PATH, encoding="utf-8") as f:
                data = json.load(f)
            # 自愈：banned 中同时在限制组内的卡 → 从 banned 移除（组优先，
            # 否则旧版/解析错位的脏数据会把限制卡当禁止卡，第一张也加不了）
            try:
                for _f in (data.get("formats") or {}).values():
                    gids = set()
                    for _g in _f.get("groups") or []:
                        ids = _g.get("ids") or []
                        if isinstance(ids, list):
                            gids.update(str(c) for c in ids)
                    _f["banned"] = [c for c in (_f.get("banned") or [])
                                    if c not in gids]
            except Exception:
                pass
            return data
        except Exception:
            pass
    return {"version": "无", "formats": {}}


def _fmt_ids(fmt: Dict[str, Any]) -> Tuple[set, List[dict]]:
    banned = set(fmt.get("banned") or [])
    groups = fmt.get("groups") or []
    return banned, groups


def build_ban_map(banlist: Optional[Dict[str, Any]] = None,
                  fmt_name: str = "neo") -> Dict[str, dict]:
    """构建 cid → 禁限信息映射（供卡图信息栏显示）：
    - 使用不可      → {"mark": "禁止", "kind": "banned"}
    - X種選抜       → {"mark": "选拔", "kind": "selected", "max": 1}
    - X枚まで使用可 → {"mark": "限制X", "kind": "limited", "max": X}"""
    bl = banlist if banlist is not None else load_banlist()
    fmt = (bl.get("formats") or {}).get(fmt_name) or {}
    out: Dict[str, dict] = {}
    for cid in fmt.get("banned") or []:
        out[str(cid)] = {"mark": "禁止", "kind": "banned"}
    for g in fmt.get("groups") or []:
        m = int(g.get("max", 1) or 1)
        desc = g.get("desc") or ""
        if desc == "选拔":
            mark, kind = "选拔", "selected"
        else:
            mark, kind = f"限制{m}", "limited"
        for cid in g.get("ids") or []:
            out[str(cid)] = {"mark": mark, "kind": kind,
                             "max": m, "name": g.get("name", "")}
    return out


def check_add(cid: str, current_ids: List[str],
              fmt: Optional[Dict[str, Any]] = None,
              banlist: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    """检查把 cid 加入卡组是否违规。返回 (ok, 原因)。fmt 为格式字典
    （如 banlist['formats']['neo']）；缺省用 neo（本地对局默认）。"""
    bl = banlist if banlist is not None else load_banlist()
    if fmt is None:
        fmt = (bl.get("formats") or {}).get("neo") or {}
    if not fmt:
        return True, ""
    banned, groups = _fmt_ids(fmt)
    if cid in banned:
        return False, f"使用不可（禁止）卡：{cid} 在官网禁限表中被禁止使用"
    for g in groups:
        if cid in g.get("ids", []):
            if "選抜" in (g.get("limit_type", "") or ""):
                # 选拔：组内只能选一种编号使用，同种数量不额外限制
                kinds = {c for c in current_ids if c in g["ids"]}
                if kinds and cid not in kinds:
                    return False, (f"选拔卡：{g.get('name','')}（{g.get('limit_type','')}）"
                                   f"组内只能选一种（已选 {'/'.join(sorted(kinds))}）")
            else:
                # 限制 X枚：组内合计最多 X 张
                n = sum(1 for c in current_ids if c in g["ids"])
                if n + 1 > g.get("max", 1):
                    return False, (f"限制卡：{g.get('name','')}（{g.get('limit_type','')}）"
                                   f"组内合计最多 {g.get('max',1)} 张（已放 {n} 张）")
    return True, ""


def check_deck(ids: List[str],
               fmt: Optional[Dict[str, Any]] = None,
               banlist: Optional[Dict[str, Any]] = None) -> List[str]:
    """整副卡组检查，返回违规说明列表。"""
    bl = banlist if banlist is not None else load_banlist()
    if fmt is None:
        fmt = (bl.get("formats") or {}).get("neo") or {}
    if not fmt:
        return []
    banned, groups = _fmt_ids(fmt)
    out = []
    for cid in set(ids):
        if cid in banned:
            out.append(f"禁止卡：{cid}")
    from collections import Counter
    cnt = Counter(ids)
    for g in groups:
        if "選抜" in (g.get("limit_type", "") or ""):
            kinds = {c for c in ids if c in g["ids"]}
            if len(kinds) > 1:
                out.append(f"选拔组冲突：{g.get('name','')}（{g.get('limit_type','')}）"
                           f"组内只能选一种（现有 {'/'.join(sorted(kinds))}）")
        else:
            total = sum(cnt[c] for c in g["ids"])
            if total > g.get("max", 1):
                out.append(f"限制组超限：{g.get('name','')}（{g.get('limit_type','')}）"
                           f"合计 {total} 张（上限 {g.get('max',1)}）")
    return out
