# -*- coding: utf-8 -*-
"""ws-tcg.com 日文卡牌数据抓取（标准库）。

端点（来自社区 ws-scraper 逆向 + 实测）：
- filter-options : 系列列表（含 newest_flg 最新标记）
- searchJson     : 按系列分页查询卡牌（含日文效果文本 text）
- 卡图基址       : https://ws-tcg.com/wordpress/wp-content/images/cardlist/
"""
from __future__ import annotations
import http.client
import io
import json
import os
import re
import ssl
import threading
import time
import urllib.parse
from typing import Dict, List, Optional

_BASE = "https://ws-tcg.com/manage/CardListUser"
_SEARCH_URL = _BASE + "/searchJson"
_FILTER_URL = _BASE + "/filter-options"
# [NIK-77] PR 卡专用接口（站点 JS：API_BASE.replace('/CardListUser', '/pr-card')）
_PR_SEARCH_URL = _BASE.replace("/CardListUser", "/pr-card") + "/searchJson"
_IMG_BASE = "https://ws-tcg.com/wordpress/wp-content/images/cardlist/"
_PRODUCTS_BASE = "https://ws-tcg.com/products"
_CTX = ssl.create_default_context()
_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Accept": "application/json, */*",
            "X-Requested-With": "XMLHttpRequest"}

# 颜色图标 token -> 引擎颜色
_COLOR_ICON = {
    "[[yellow.gif]]": "Y",
    "[[green.gif]]": "G",
    "[[red.gif]]": "R",
    "[[blue.gif]]": "B",
}
# 触发图标 token -> 引擎触发名
_TRIGGER_ICON = {
    "[[soul.gif]]": "soul", "[[return.gif]]": "return", "[[bag.gif]]": "pool",
    "[[comeback.gif]]": "comeback", "[[draw.gif]]": "draw", "[[shot.gif]]": "shot",
    "[[treasure.gif]]": "treasure", "[[gate.gif]]": "gate",
    "[[standby.gif]]": "standby", "[[choice.gif]]": "choice",
    "[[stock.gif]]": "pool", "[[door.gif]]": "comeback", "[[wind.gif]]": "return",
}
_ICON_TOKEN = re.compile(r"\[\[[^\]]+\]\]")

# keep-alive 连接池：每线程每主机一条长连接（urllib 每次请求都新建 TCP+TLS
# 握手——官网线路握手慢/不稳时这是抓取慢的主要放大因素；http.client 复用连接
# 大幅减少握手次数）。线程池并发下载卡图时各线程持有自己的连接，互不阻塞。
_local = threading.local()
_HTTP_TIMEOUT = 10


class _HTTPStatusError(OSError):
    """服务端返回非 2xx（如 429 限流/5xx）——上层按网络失败退避重试。"""

    def __init__(self, url: str, status: int, body: bytes):
        super().__init__(f"HTTP {status} {url}")
        self.status = status
        self.body = body


def _pool_conn(host: str):
    pool = getattr(_local, "_pool", None)
    if pool is None:
        pool = {}
        _local._pool = pool
    conn = pool.get(host)
    if conn is None:
        conn = http.client.HTTPSConnection(host, timeout=_HTTP_TIMEOUT,
                                           context=_CTX)
        pool[host] = conn
    return conn


def _drop_conn(host: str):
    try:
        pool = getattr(_local, "_pool", None)
        if pool:
            c = pool.pop(host, None)
            if c is not None:
                c.close()
    except Exception:
        pass


def _http_get(url: str, timeout: int = _HTTP_TIMEOUT) -> bytes:
    """GET 全量 URL 返回字节（keep-alive 连接复用）。

    连接被服务端关闭（RemoteDisconnected 等）时静默重建并重试一次；
    非 2xx（429/5xx）抛 _HTTPStatusError，由调用方退避重试。
    """
    u = urllib.parse.urlsplit(url)
    host = u.hostname or "ws-tcg.com"
    path = u.path + (("?" + u.query) if u.query else "")
    for attempt in range(2):
        conn = _pool_conn(host)
        try:
            conn.request("GET", path, headers=_HEADERS)
            r = conn.getresponse()
            data = r.read()
            if r.status >= 400:
                raise _HTTPStatusError(url, r.status, data)
            return data
        except (http.client.RemoteDisconnected, ConnectionResetError,
                BrokenPipeError):
            _drop_conn(host)          # 长连接被服务端关闭 → 重建后重试一次
            if attempt == 0:
                continue
            raise
        except (http.client.HTTPException, ssl.SSLError, OSError) as e:
            if isinstance(e, _HTTPStatusError):
                raise
            _drop_conn(host)
            if attempt == 0 and not isinstance(e, (ssl.SSLError,)):
                continue
            raise
    raise ConnectionError(f"GET {url} 失败")


def fetch_expansions() -> List[dict]:
    """系列列表：{id, name, side, category, newest_flg, create_date}。"""
    data = json.loads(_http_get(_FILTER_URL))
    return data.get("expansions", [])


def fetch_cards(expansion_id: int, limit: int = 100, pause: float = 0.3,
                retries: int = 3, timeout: int = 10,
                progress=None) -> List[dict]:
    """按系列分页拉取全部卡牌（原始 item 字典）。

    慢网络/限流下每页自动重试 retries 次（退避间隔 0.5s/1s/1.5s，单次超时
    timeout 秒——连接已复用，超时收紧到 10s 让失败更快进入重试而非死等）；
    重试耗尽仍失败则抛出异常（上层按系列记录失败，不中断其他系列）。
    progress(当前页, 总页数) 可选回调（每页完成后调用）。
    """
    out: List[dict] = []
    page = 1
    while True:
        q = urllib.parse.urlencode({"expansion": expansion_id, "page": page,
                                    "limit": limit})
        obj = None
        for attempt in range(retries + 1):
            try:
                obj = json.loads(_http_get(_SEARCH_URL + "?" + q, timeout=timeout))
                break
            except Exception:
                if attempt >= retries:
                    raise
                time.sleep(0.5 * (attempt + 1))   # 退避：0.5s / 1s / 1.5s
        items = obj.get("items", [])
        out.extend(items)
        page_count = obj.get("page_count", 1)
        if progress:
            try:
                progress(page, page_count)
            except Exception:
                pass
        if page >= page_count or not items:
            break
        page += 1
        time.sleep(pause)
    return out


def fetch_cards_by_title(title_number: str, limit: int = 100, pause: float = 0.3,
                         retries: int = 3, timeout: int = 10,
                         progress=None) -> List[dict]:
    """[NIK-80] 按作品番号拉取该系列全部卡（`searchJson?title_number=<番号>`）。

    官网普通卡接口支持作品番号过滤，**PR 卡也在其中**（实测 `title_number=CSM`
    的 198 张含 4 张 `CSM/S96-P01/P02`）；与 `expansion` 参数**互斥**（同时给 ⇒ 0 条）。
    番号大小写敏感 ⇒ 首次为空时自动用大写再试一次。
    分页/重试/退避/pause 与 `fetch_cards` 同风格；`progress(当前页, 总页数)` 可选。
    """
    def _one(tn: str, page: int):
        q = urllib.parse.urlencode({"title_number": tn, "page": page, "limit": limit})
        obj = None
        for attempt in range(retries + 1):
            try:
                obj = json.loads(_http_get(_SEARCH_URL + "?" + q, timeout=timeout))
                break
            except Exception:
                if attempt >= retries:
                    raise
                time.sleep(0.5 * (attempt + 1))
        return obj

    out: List[dict] = []
    for tn in (title_number, str(title_number or "").upper()):
        if not tn:
            continue
        out = []
        page = 1
        while True:
            obj = _one(tn, page)
            items = obj.get("items", [])
            out.extend(items)
            page_count = obj.get("page_count", 1)
            if progress:
                try:
                    progress(page, page_count)
                except Exception:
                    pass
            if page >= page_count or not items:
                break
            page += 1
            time.sleep(pause)
        if out:
            return out
    return out


def _normalize_date_token(v) -> str:
    """[NIK-77] 把官方 `display_date` 归一成 `YYYY-MM-DD`。

    实测两种形态并存：`2026/10/21` 与 **Excel 日期序列号**（如 `46296`，
    纪元 1899-12-30）⇒ 后者按序列号换算；无法识别时原样返回（不丢信息）。
    """
    s = str(v or "").strip()
    if not s:
        return ""
    m = re.match(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})$", s)
    if m:
        return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    if s.isdigit() and 20000 < int(s) < 80000:      # Excel 序列号区间
        try:
            from datetime import date, timedelta
            return (date(1899, 12, 30) + timedelta(days=int(s))).isoformat()
        except Exception:
            return s
    return s


def fetch_pr_cards(limit: int = 100, pause: float = 0.3, retries: int = 3,
                   timeout: int = 10, progress=None) -> List[dict]:
    """[NIK-77] 抓官方 PR 卡列表（含「主な配布方法」`dist_way` 与「使用開始日」）。

    每条 item 原样保留官方字段，另补 `use_date` = 归一后的使用开始日（YYYY-MM-DD）。
    分页/重试/退避/pause 与 `fetch_cards` 同风格；`progress(当前页, 总页数)` 可选。
    """
    out: List[dict] = []
    page = 1
    page_count = 1
    while True:
        q = urllib.parse.urlencode({"page": page, "limit": limit})
        obj = None
        for attempt in range(retries + 1):
            try:
                obj = json.loads(_http_get(_PR_SEARCH_URL + "?" + q, timeout=timeout))
                break
            except Exception:
                if attempt >= retries:
                    raise
                time.sleep(0.5 * (attempt + 1))
        items = obj.get("items", []) or []
        for it in items:
            it["use_date"] = _normalize_date_token(it.get("display_date"))
            out.append(it)
        total = int(obj.get("total") or 0)
        page_count = (max(1, (total + limit - 1) // limit) if total
                      else int(obj.get("page_count") or 1))
        if progress:
            try:
                progress(page, page_count)
            except Exception:
                pass
        if page >= page_count or not items:
            break
        page += 1
        time.sleep(pause)
    return out


def fetch_first_card(expansion_id: int) -> dict:
    """只抓某系列第 1 页第 1 张卡（用于识别系列编号前缀，如 CSM/S96）。"""
    q = urllib.parse.urlencode({"expansion": expansion_id, "page": 1,
                                "limit": 100})
    obj = json.loads(_http_get(_SEARCH_URL + "?" + q))
    items = obj.get("items", [])
    return items[0] if items else {}


def build_series_prefix_map(progress=None, existing=None) -> Dict[str, dict]:
    """抓全部系列首卡，建立 {卡号前缀(如 'CSM/S96'): {'td': [ids], 'main': [ids]}}
    映射。预组（TD）系列与同编号主系列是官网的独立 expansion（如推子
    453=TD、454=主 Vol.1、504=Vol.2），按首卡编号是否含 '-T'（或系列名
    以 '[TD' 开头）区分。progress(当前序号, 总数) 可选回调。
    existing 传已有映射时只抓官网**新增** expansion 的首卡增量合并——
    （前缀未命中触发的重建用：官网通常只新增少量系列，避免全量 559 次请求）。"""
    exps = fetch_expansions()
    m: Dict[str, dict] = {}
    if existing:
        m = {k: {"td": list(v.get("td", [])), "main": list(v.get("main", []))}
             for k, v in existing.items()}
        known_ids = {i for v in m.values()
                     for _k in ("td", "main") for i in v.get(_k, [])}
        exps = [e for e in exps if e["id"] not in known_ids]
    total = len(exps)
    for i, e in enumerate(exps, 1):
        # 首卡抓取失败重试 1 次（网络波动会导致该系列静默缺失，映射不完整）
        it: dict = {}
        for attempt in range(2):
            try:
                it = fetch_first_card(e["id"])
                break
            except Exception:
                if attempt == 0:
                    time.sleep(0.5)
        try:
            num = (it.get("card_number") or "").strip()
            if "/" in num:
                prefix = num.split("-", 1)[0].strip().upper()
                if not prefix:
                    continue
                is_td = bool(re.search(r"-T\d+", num)) or \
                    (e.get("name") or "").startswith("[TD")
                kind = "td" if is_td else "main"
                m.setdefault(prefix, {"td": [], "main": []})
                if e["id"] not in m[prefix][kind]:
                    m[prefix][kind].append(e["id"])
        except Exception:
            pass
        if progress:
            progress(i, total)
    return m


# PR 卡盒（官网 eid 11/12/13 = PRカード【WS/W/Sサイド】）：跨系列全集，
# 不可作为任何一个系列的「官网卡盒」登记（否则卡盒下拉出现与系列无关的 PR 项）
_PR_BOX_EIDS = (11, 12, 13)


def update_prefix_map_from_items(expansion_id: int, items: List[dict]) -> None:
    """用已抓取的卡牌 items 增量更新 series_prefix_map.json（无网络请求）。
    官网新系列抓取后调用（如「更新最新系列」「抓取当前系列」），让新系列的
    卡号前缀进入系列映射——下次系列下拉/前缀匹配即可选择。

    [NIK-82] PR 卡盒（11/12/13）是**跨系列全集**：登记会把 PR 盒 eid 写成这些
    前缀的官网卡盒（实测 `AG/SPR → PRカード【Sサイド】`、`CGS/WS01 → 【WSサイド】`、
    `5HY/W101 → 【Wサイド】`），卡盒下拉随即出现与系列无关的 PR 项。PR 卡的系列
    归属由编号前缀本身表达，无需进前缀映射 ⇒ 直接返回。"""
    if expansion_id in _PR_BOX_EIDS:
        return
    try:
        from .jp_import import load_series_prefix_map, save_series_prefix_map
    except Exception:
        return
    m = load_series_prefix_map()
    changed = False
    for it in items:
        num = (it.get("card_number") or "").strip()
        if "/" not in num:
            continue
        prefix = num.split("-", 1)[0].strip().upper()
        if not prefix:
            continue
        is_td = bool(re.search(r"-T\d+", num))
        k = "td" if is_td else "main"
        slot = m.setdefault(prefix, {"td": [], "main": []})
        if expansion_id not in slot[k]:
            slot[k].append(expansion_id)
            changed = True
    if changed:
        try:
            save_series_prefix_map(m)
        except Exception:
            pass


def normalize_item(item: dict) -> dict:
    """把原始 item 归一化为项目字段（颜色/触发/文本清理）。"""
    def clean(s):
        if s is None:
            return ""
        return (s.replace("<br>", " ").replace("<BR>", " ").replace("&nbsp;", " ")
                .replace("\u3000", " ").strip())
    color = _COLOR_ICON.get((item.get("color") or "").strip(), "")
    # 用户 2026-09-26：魂数原先被当成**布尔量**（"有魂图标 = 1"）⇒ 所有「魂 2」的卡
    # 都读成 1（与 csm 池对照：共有 120 张里 40 张不一致，其中半数正是 1 vs 2）。
    # 官方 `soul` 字段形态可能是纯数字、也可能是一个/两个魂图标 ⇒ 两者取较大者。
    soul_txt = (item.get("soul") or "").strip()
    _soul_icons = len(re.findall(r"soul\.gif|\[\[soul\]\]", soul_txt))
    _soul_digit = re.search(r"\d+", soul_txt)
    soul = 0
    if _soul_digit is not None:
        soul = int(_soul_digit.group(0))
    if _soul_icons:
        soul = max(soul, _soul_icons)
    if not soul and "soul" in soul_txt:
        soul = 1
    # 双 [[soul.gif]] = 魂+2（doublesoul）：先计数，避免去重压成单 soul
    t2s = [t2 for t in _ICON_TOKEN.findall(item.get("card_trigger") or "")
           for t2 in [_TRIGGER_ICON.get(t.strip())] if t2]
    triggers = []
    if t2s.count("soul") >= 2:
        triggers.append("doublesoul")
    else:
        triggers.extend("soul" for _ in range(t2s.count("soul")))
    for t2 in t2s:
        if t2 != "soul" and t2 not in triggers:
            triggers.append(t2)
    return {
        "id": item.get("id"),
        "number": (item.get("card_number") or "").strip(),
        "name": (item.get("card_name") or "").strip(),
        "kind": (item.get("card_kind") or "").strip(),
        "color": color,
        "level": (item.get("level") or "").strip(),
        "cost": (item.get("cost") or "").strip(),
        "power": (item.get("power") or "").strip(),
        "soul": soul,
        "triggers": triggers,
        "text": clean(item.get("text")),
        "flavor": clean(item.get("flavor")),
        "traits": [t for t in ((item.get("feature1") or "").strip(),
                               (item.get("feature2") or "").strip(),
                               (item.get("feature3") or "").strip()) if t and t != "-"],
        "rare": (item.get("rare") or "").strip(),
        "side": (item.get("side") or "").strip(),
        "expansion_name": ((item.get("expansion_rel") or {}).get("name") or "").strip(),
        "picture": (item.get("picture") or "").strip(),
        "image_url": _IMG_BASE + (item.get("picture") or "").strip()
        if item.get("picture") else "",
    }


def card_image_url(picture: str) -> str:
    return _IMG_BASE + picture if picture else ""


# ---------------------------------------------------------------- 发售/新卡情报
_PRODUCTS_BASE = "https://ws-tcg.com/products/"
_PROD_RELEASE = re.compile(r"(20\d{2})年(\d{1,2})月(\d{1,2})日")
_PROD_TYPE = ("ブースターパック", "トライアルデッキ", "プレミアムブースター",
              "エクストラブースター", "スペシャルパック", "スターターデッキ")


def _product_slugs(pages: int = 2) -> List[str]:
    """products 列表页的产品 slug（第 1..N 页，去重）。"""
    slugs: List[str] = []
    for page in range(1, pages + 1):
        url = _PRODUCTS_BASE if page == 1 else _PRODUCTS_BASE + f"page/{page}/"
        html = _http_get(url).decode("utf-8", errors="replace")
        for m in re.finditer(r'href="(https://ws-tcg\.com/products/[a-z0-9_]+/)"', html):
            slug = m.group(1).rstrip("/").rsplit("/", 1)[-1]
            if slug and slug not in slugs:
                slugs.append(slug)
        if f"page/{page + 1}/" not in html:
            break
    return slugs


def fetch_new_releases(pages: int = 2, pause: float = 0.3,
                       max_items: int = 12, timeout: int = 12) -> List[dict]:
    """抓官网即将发售/已发售系列清单（并发抓产品详情页，最多 max_items 个，
    单页超时 timeout 秒——慢网络下避免长时间卡在发售情报）。

    返回按发售日排序的列表（发售后仍在 products 列表展示）：
      [{slug, name, type, release_date(YYYY-MM-DD 或 None)}]
    系列名/类型来自产品页 <title>，发售日来自产品页正文（20xx年x月x日）。
    """
    from concurrent.futures import ThreadPoolExecutor
    slugs = _product_slugs(pages)

    def _one(slug: str) -> Optional[dict]:
        try:
            html = _http_get(_PRODUCTS_BASE + slug + "/",
                             timeout=timeout).decode("utf-8", errors="replace")
            title = re.search(r"<title>(.*?)</title>", html, re.S)
            name = re.sub(r"\s+", " ", title.group(1)).strip() if title else slug
            # 去掉 " - 商品情報｜..." 后缀
            name = re.split(r"\s*-\s*商品情報", name)[0].strip()
            typ = ""
            for t in _PROD_TYPE:
                if name.startswith(t):
                    typ = t
                    break
            d = _PROD_RELEASE.search(html)
            date = ("%04d-%02d-%02d" % (int(d.group(1)), int(d.group(2)),
                                        int(d.group(3))) if d else None)
            return {"slug": slug, "name": name, "type": typ, "release_date": date}
        except Exception:
            return None

    out: List[dict] = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        for d in ex.map(_one, slugs[:max_items]):
            if d:
                out.append(d)
            else:
                time.sleep(pause)
    out.sort(key=lambda r: (r["release_date"] or "9999-99-99", r["name"]))
    return out


def _numbers_from_items(items: List[dict]) -> Dict[str, dict]:
    """从已抓取的原始 item 列表提取 {卡号: {name, rare}}。"""
    m: Dict[str, dict] = {}
    for item in items:
        num = (item.get("card_number") or "").strip()
        if num:
            m[num] = {"name": (item.get("card_name") or "").strip(),
                      "rare": (item.get("rare") or "").strip()}
    return m


def _fetch_numbers(expansion_id: int) -> Dict[str, dict]:
    """抓某系列全部卡的 {卡号: {name, rare}}。"""
    return _numbers_from_items(fetch_cards(expansion_id))


def track_card_releases(expansion_id: int, snapshot_path: Optional[str] = None,
                        items: Optional[List[dict]] = None) -> dict:
    """跟踪未发售系列的卡公开进度（每日新卡）。

    抓指定 expansion 的 searchJson 全部已收录卡，与本地快照对比：
      新增卡号 = 上次抓取以来官网公开的新卡。
    首次调用建立基线（new 为空）。快照文件默认
    jp_data/release_track_<expansion_id>.json（{number: {name, rare}}）。
    items 可传调用方已抓取的原始 item 列表（避免重复抓官网）。

    返回 {"expansion": id, "total": 当前收录数, "new": [{number, name, rare}], "baseline": 是否首次}
    """
    from . import app_path
    if snapshot_path is None:
        snapshot_path = app_path("jp_data", "release_track_%d.json" % expansion_id)
    current = _numbers_from_items(items) if items is not None \
        else _fetch_numbers(expansion_id)
    old: Dict[str, dict] = {}
    baseline = True
    if os.path.exists(snapshot_path):
        try:
            with open(snapshot_path, encoding="utf-8") as fh:
                old = json.load(fh)
            baseline = False
        except Exception:
            pass
    new = [] if baseline else [{"number": n, **current[n]}
                               for n in sorted(current) if n not in old]
    os.makedirs(os.path.dirname(snapshot_path) or ".", exist_ok=True)
    with open(snapshot_path, "w", encoding="utf-8") as fh:
        json.dump(current, fh, ensure_ascii=False, indent=1)
    return {"expansion": expansion_id, "total": len(current),
            "new": new, "baseline": baseline}


if __name__ == "__main__":
    exps = fetch_expansions()
    newest = [e for e in exps if e.get("newest_flg") == 1]
    print("系列总数:", len(exps), "最新:", [(e["id"], e["name"]) for e in newest[:5]])
    if newest:
        eid = newest[0]["id"]
        cards = fetch_cards(eid)
        print("系列 %s 卡数: %d" % (eid, len(cards)))
        for c in cards[:3]:
            n = normalize_item(c)
            print("  ", n["number"], n["name"], "kind=", n["kind"],
                  "lv=", n["level"], "cost=", n["cost"], "pow=", n["power"],
                  "color=", n["color"], "trig=", n["triggers"])
