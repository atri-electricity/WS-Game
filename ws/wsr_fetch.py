# -*- coding: utf-8 -*-
"""WSR（ヴァイスシュヴァルツロゼ / ws-rose.com）卡抓取 —— 与 `ws/jp_fetch.py` **对等**的独立链路。

两个官网没有共用接口，所以是两套实现、互不依赖：

| | WS 原版（`ws/jp_fetch.py`） | WSR（本模块） |
|---|---|---|
| 站点 | `ws-tcg.com` | `ws-rose.com` |
| 取数方式 | **JSON API**（`/manage/CardListUser/searchJson`） | **HTML 解析**（同路径 404，无同构 API） |
| 列表 | 一次一页 JSON | AJAX 片段 `/cardlist/cardsearch_ex?expansion=Rxx&view=image&page=N`（3.6KB/页，整页 34KB） |
| 详情 | 同 JSON 内 | 逐卡 `/cardlist/?cardno=XXX` 的 `<dl>` 字段 |
| 每页条数 | `limit` 可调 | **固定 15** |

HTML 结构（实测 `R12`）：

    <div class="ex-item imageList-Item card-Item">
      <a href="https://ws-rose.com/cardlist/?cardno=OS12/R12-007&expansion=R12&view=image&page=2">
        <img src="/wordpress/wp-content/images/cardlist/os12/r12/os12_r12_007.png" alt="無二の妹 麻沙音">
      </a>
    </div>

单卡页字段全在 `<dl>` 的 `dt`/`dd` 里：カード番号 / 商品名 / ネオスタンダード区分 / 作品番号 /
レアリティ / 種類 / 色 / レベル / コスト / パワー / ソウル / トリガー / 特徴 / テキスト /
フレーバー / 使用可能日，卡名与假名在 `<p class="item-Heading">卡名<span>假名</span></p>`。
"""
import html as _html
import re
import time
import urllib.error
import urllib.request
import http.client
import os
import ssl
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional

BASE = "https://ws-rose.com"
CARDLIST_URL = BASE + "/cardlist/"
SEARCH_URL = BASE + "/cardlist/searchresults/"
AJAX_URL = BASE + "/cardlist/cardsearch_ex"
DETAIL_URL = BASE + "/cardlist/"

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")
_TIMEOUT = 20
PER_PAGE = 15                 # 站点默认 15 条/页（AJAX 与整页一致，勿删：文档/兼容）
MAX_LIMIT = 100               # `&limit=N` 实测可用，**上限 100**（再大仍只给 100 条）
DETAIL_WORKERS = 6            # 详情页并发数（实测 6 并发无 429，较串行快 5.1x）

# 列表项：<a href="...cardno=XXX&..."><img src="..." alt="卡名"></a>
_ITEM_RX = re.compile(
    r'<a\s+href="[^"]*?cardno=([A-Za-z0-9/\-]+)[^"]*"\s*>\s*'
    r'<img\s+src="([^"]+)"\s+alt="([^"]*)"', re.S)
_HITS_RX = re.compile(r"検索結果\s*<span>\s*(\d+)\s*</span>\s*件")
# `<dd>` 的内容有三种形态：纯 `<p>文字</p>`、带 `alt` 的 `<img>`（色 / 触发「ソウル」）、
# 以及**无 alt 的 `<img>` 计数**（ソウル：两张 soul.png ＝ 魂 2）
_DL_RX = re.compile(r'<dt>\s*<span>([^<]+)</span>\s*</dt>\s*<dd>(.*?)</dd>', re.S)
_IMG_ALT_RX = re.compile(r'<img[^>]*alt="([^"]*)"', re.S)
_HEAD_RX = re.compile(
    r'<p\s+class="item-Heading">\s*(.*?)\s*<span>(.*?)</span>\s*</p>', re.S)
_IMG_RX = re.compile(r'<img\s+src="([^"]+)"\s+alt="([^"]*)"', re.S)
# [R493b] `view=text` 列表视图：每张卡一个 `<div class="ex-item …">` 块，
# 块内结构与详情页同构（`item-Heading` + `dl-Item/dt/dd`）⇒ 现有正则可直接复用。
_TEXT_BLOCK_RX = re.compile(r'<div class="ex-item [^"]*">')
# 商品列表（`/cardlist/` 页里的 `searchresults/?expansion=Rxx` 链接 + 标题）
_EXP_RX = re.compile(
    r'href="[^"]*searchresults/\?expansion=([A-Za-z0-9\-]+)"[^>]*>(.*?)</a>', re.S)
# 单卡页 `カード種類` 的中文映射（与 WS 的 is_character/is_event/is_climax 对齐用）
KIND_ZH = {"キャラ": "character", "イベント": "event", "クライマックス": "climax"}
COLOR_ZH = {"黄": "Y", "緑": "G", "赤": "R", "青": "B"}


def _dd_value(inner: str) -> str:
    """`<dd>` 内容 ⇒ 文本值。

    实测三种形态（`OS12/R12-001` 等）：
      * `<p>RR</p>`        ⇒ 文字（编号 / 罕贵 / 种类 / 特征 …）
      * `<img alt="黄">`   ⇒ 取 alt（色、触发「ソウル」）
      * `<img alt="">` × N ⇒ 无 alt ⇒ **返回个数**（ソウル：两张 soul.png ＝ 魂 2）
    """
    m = re.search(r"<p>(.*?)</p>", inner, re.S)
    if m:
        return _strip_tags(m.group(1))
    alts = [_html.unescape(a).strip() for a in _IMG_ALT_RX.findall(inner)]
    nz = [a for a in alts if a]
    if nz:
        return "・".join(nz)
    n = len(re.findall(r"<img", inner))
    if n:
        return str(n)
    # 无 `<p>` 也无 `<img>` 的裸文本（无触发时站点写 `<dd>-</dd>`）
    return _strip_tags(inner)


def _clean_exp_title(raw: str) -> str:
    """商品块的 `<a>` 里除商品名还混着类型标签与「発売日 / 日期」⇒ 取最长的有效行。"""
    cand = []
    for x in (y.strip() for y in _strip_tags(raw).split("\n")):
        if not x or "発売日" in x:
            continue
        if re.fullmatch(r"\d{4}[./]\d{1,2}[./]\d{1,2}", x):
            continue
        cand.append(x)
    return max(cand, key=len) if cand else ""


def _strip_tags(s: str) -> str:
    t = re.sub(r"<br\s*/?>", "\n", str(s or ""))
    t = re.sub(r"<[^>]+>", "", t)
    t = _html.unescape(t)
    return t.strip()


_HEADERS = {"User-Agent": _UA, "Accept-Language": "ja,en;q=0.8",
            "Accept-Encoding": "identity", "Connection": "keep-alive"}
_CTX = ssl.create_default_context()
_local = threading.local()


def _pool_conn(host: str):
    """每线程一条 keep-alive 连接（对等 `jp_fetch._pool_conn`）。"""
    pool = getattr(_local, "pool", None)
    if pool is None:
        pool = {}
        _local.pool = pool
    conn = pool.get(host)
    if conn is None:
        conn = http.client.HTTPSConnection(host, timeout=_TIMEOUT, context=_CTX)
        pool[host] = conn
    return conn


def _drop_conn(host: str):
    try:
        pool = getattr(_local, "pool", None)
        if pool:
            c = pool.pop(host, None)
            if c is not None:
                c.close()
    except Exception:                                                         # noqa: BLE001
        pass


def _http_get(url: str, retries: int = 3) -> str:
    """GET ⇒ 文本（**keep-alive 连接复用** + 退避重试）。

    [R493] 原实现走 `urllib.request.urlopen`，**每次请求都新建 TCP+TLS**（实测 416ms/次）；
    连接池后 269ms/次，223 次请求省约 30 秒。连接被服务端关闭时静默重建再试。
    """
    u = urllib.parse.urlsplit(url)
    host = u.hostname or "ws-rose.com"
    path = u.path + (("?" + u.query) if u.query else "")
    last: Optional[Exception] = None
    for i in range(max(1, retries)):
        conn = _pool_conn(host)
        try:
            conn.request("GET", path, headers=_HEADERS)
            r = conn.getresponse()
            data = r.read()
            if r.status >= 400:
                raise OSError("HTTP %d" % r.status)
            return data.decode("utf-8", "replace")
        except Exception as e:                                                # noqa: BLE001
            last = e
            _drop_conn(host)          # 长连接被关闭 / 出错 ⇒ 重建后重试
            if i + 1 < retries:
                time.sleep(0.6 * (i + 1))
    raise OSError("WSR 抓取失败 %s：%s" % (url, last))


def _http_get_bytes(url: str, retries: int = 3) -> bytes:
    """二进制 GET（图片）：与 `_http_get` **共用同一个 keep-alive 连接池**。

    `_http_get` 会把响应 `.decode("utf-8")`，不能用于 PNG，故单列此函数。
    """
    u = urllib.parse.urlsplit(url)
    host = u.hostname or "ws-rose.com"
    path = u.path + (("?" + u.query) if u.query else "")
    last: Optional[Exception] = None
    for i in range(max(1, retries)):
        conn = _pool_conn(host)
        try:
            conn.request("GET", path, headers=_HEADERS)
            r = conn.getresponse()
            data = r.read()
            if r.status >= 400:
                raise OSError("HTTP %d" % r.status)
            return data
        except Exception as e:                                                # noqa: BLE001
            last = e
            _drop_conn(host)
            if i + 1 < retries:
                time.sleep(0.5 + i * 0.5)
    raise OSError("WSR 图片下载失败 %s：%s" % (url, last))


# 商品代号 ⇒ 数字 eid（`load_jp_cards` 只认纯数字命名的系列文件）。
# 卡号本身是 `OS12/R12-001`（与 EN 池一致），eid 只决定**落哪个文件**。
WSR_EID = {"R01": 9001, "R02": 9002, "R03": 9003, "R04": 9004, "R05": 9005,
           "R06": 9006, "R07": 9007, "R08": 9008, "R09": 9009, "R10": 9010,
           "R11": 9011, "R12": 9012, "R01-T": 9101, "R02-T": 9102, "PR": 9099}


def wsr_eid(expansion: str) -> int:
    """商品代号 ⇒ 数字 eid（[R496e] 从 `_fetch_wsr_cards.py` 搬来，供 UI 复用）。"""
    if expansion in WSR_EID:
        return WSR_EID[expansion]
    m = re.match(r"^R(\d+)$", expansion or "")
    if m:
        return 9000 + int(m.group(1))
    raise ValueError("未知的 WSR 商品代号：%s（可用 %s）"
                     % (expansion, ", ".join(sorted(WSR_EID))))


def fix_jp_image_paths(eid=None) -> int:
    """把 `jp_data/<eid>.json` 的 `image` 改成 `jp_img` 下的**实际相对路径**（[R500]）。

    `CardImageIndex.load()` 第 1 步把 `image` 当作 `jp_img/<image>` 直接映射
    card_id → 文件（「精确映射」，注释说明就是为了避开文件名后缀的大小写猜测）。
    WSR 的 `image` 原本是官网原始路径（`/wordpress/...`），与 `layout="jp_img"`
    的落盘位置对不上 ⇒ 精确映射失效、只能退回文件名规则；而单字母大写变体
    （如 `OS08/R08-023A`）在规则里无解。

    本函数按卡号算出实际路径写回。**仅在目标文件确实存在时才改** ⇒ 对 WS 的老数据
    无副作用（WS 的图不在 `jp_img_subdir()` 算出的目录里）。
    `eid=None` 时扫描全部纯数字命名的系列文件。返回改动的卡数。
    """
    import json as _json
    from . import app_path as _app
    jp_dir = _app("jp_data")
    img_root = _app("jp_img")
    if eid is None:
        eids = [fn[:-5] for fn in sorted(os.listdir(jp_dir))
                if fn.endswith(".json") and fn[:-5].isdigit()]
    else:
        eids = [str(eid)]
    n = 0
    for e in eids:
        p = os.path.join(jp_dir, "%s.json" % e)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, encoding="utf-8") as f:
                data = _json.load(f)
        except Exception:                                                     # noqa: BLE001
            continue
        changed = False
        for d in data:
            cid = str(d.get("card_id") or "").strip()
            if not cid or "/" not in cid:
                continue
            stem = cid.lower().replace("/", "_").replace("-", "_")
            rel = "%s/%s.png" % (jp_img_subdir(stem + ".png"), stem)
            if os.path.isfile(os.path.join(img_root, rel.replace("/", os.sep))):
                if d.get("image") != rel:
                    d["image"] = rel
                    changed = True
                    n += 1
        if changed:
            with open(p, "w", encoding="utf-8") as f:
                _json.dump(data, f, ensure_ascii=False, indent=1)
    return n


def jp_img_subdir(picture: str) -> str:
    """由卡图文件名反推 `jp_img` 既有子目录：`<首字符>/<prefix>`（[R495]）。

    `jp_img` 的约定是 `jp_img/a/all_s127/os12_r12_001.png` 这种两层结构，
    prefix = 文件名去掉最后的 `_<编号><稀有度后缀>`
    （`os12_r12_001` / `os12_r12_001ofr` ⇒ 都是 `os12_r12`）。
    """
    stem = os.path.basename(str(picture or "")).rsplit(".", 1)[0].lower()
    prefix = stem.rsplit("_", 1)[0] if "_" in stem else stem
    return "%s/%s" % (prefix[:1], prefix)


def download_card_images(items: List[dict], out_dir: Optional[str] = None,
                         workers: int = 8, progress=None,
                         layout: str = "raw") -> dict:
    """下载卡图 ⇒ `{'total','downloaded','skipped','failed','dir'}`（[R494]）。

    对等 `jp_import.download_images` / `_download_one`：**保留官网相对路径与原文件名**
    （`.../cardlist/os12/r12/os12_r12_001.png`）、已存在跳过、失败重试、线程池并发、
    进度节流（每 5 张回调一次，避免高频刷 UI）。

    默认落 `wsr_data/img/`（原始快照归档用）。

    `layout`：
    * `raw`（默认）＝ 保留官网相对路径 ⇒ 归档用；
    * `jp_img` ＝ `<out_dir>/<首字符>/<prefix>/<文件名>` ⇒ **合并进 `jp_data/` 时用**
      （配合 `out_dir = app_path("jp_img")`，`CardImageIndex` 走 `_stem_to_card_id()`
      即可把 `os12_r12_001.png` 认成 `OS12/R12-001`）。

    ⚠ 官网 `picture` **带前导 `/`**（`/wordpress/wp-content/...`），必须先剥掉，
    否则 `os.path.join` 会按绝对路径处理，把图片写到盘根去。
    """
    if out_dir is None:
        from . import app_path
        out_dir = app_path("wsr_data", "img")
    jobs = []
    for it in items:
        pic = str(it.get("picture") or "").strip()
        if pic:
            jobs.append((pic, str(it.get("card_number") or "").strip()))
    stat = {"total": len(jobs), "downloaded": 0, "skipped": 0, "failed": 0,
            "dir": out_dir}
    if not jobs:
        return stat
    os.makedirs(out_dir, exist_ok=True)
    lock = threading.Lock()
    done = [0]

    def _one(job):
        pic, cn = job
        if layout == "jp_img":
            # 按 jp_img 既有约定：<首字符>/<prefix>/<文件名>（CardImageIndex 直接可认）。
            # [R499a/R499b] **目录与文件名都按卡号规范化**：官网图名有偏差
            #   （`052_1`、`079s2`、`023a` 等），照抄会让 `_stem_to_card_id()`
            #   还原不出卡号；更糟的是带 `_1` 的图名会把目录也算错
            #   （`os08_r08_052_1` ⇒ prefix `os08_r08_052`）⇒ 图下到错误目录、
            #   索引扫不到，表现为「高罕卡图缺失」。
            _stem = (cn.lower().replace("/", "_").replace("-", "_")
                     if cn else os.path.basename(pic).rsplit(".", 1)[0].lower())
            rel = os.path.join(jp_img_subdir(_stem + ".png").replace("/", os.sep),
                               _stem + ".png")
        else:
            rel = pic.lstrip("/\\").replace("/", os.sep)
        dest = os.path.join(out_dir, rel)
        if os.path.exists(dest):
            return "skipped"
        url = pic if pic.startswith("http") else card_image_url(pic)
        try:
            _dd = os.path.dirname(dest)
            if _dd:
                os.makedirs(_dd, exist_ok=True)
            data = _http_get_bytes(url)
            if not data:
                raise ValueError("empty image data")
            with open(dest, "wb") as f:
                f.write(data)
            return "downloaded"
        except Exception:                                                     # noqa: BLE001
            return "failed"

    with ThreadPoolExecutor(max_workers=max(1, int(workers or 1))) as ex:
        for r in ex.map(_one, jobs):
            with lock:
                stat[r] += 1
                done[0] += 1
                if progress and (done[0] == len(jobs) or done[0] % 5 == 0):
                    progress(done[0], len(jobs))
    return stat


def card_image_url(src: str) -> str:
    """图片路径 ⇒ 绝对 URL（列表页给的是 `/wordpress/...` 相对路径）。"""
    s = str(src or "").strip()
    if not s:
        return ""
    if s.startswith("http://") or s.startswith("https://"):
        return s
    return BASE + (s if s.startswith("/") else "/" + s)


def image_variant(src: str) -> str:
    """从图片文件名判断罕贵变体后缀（`os12_r12_001ofr.png` ⇒ `OFR`）。

    站点把变体写进**文件名小写**（`001` / `001ofr` / `001ssp` / `004s`），
    而卡号里是**大写**（`...-001OFR`）⇒ 卡号后缀才是权威，此函数仅作兜底/校验。
    """
    m = re.search(r"_(\d{3})([a-z]*)\.png$", str(src or ""), re.I)
    return (m.group(2) or "").upper() if m else ""


def fetch_expansions() -> List[dict]:
    """商品列表：`[{'id': 'R12', 'title': 'ブースターパック ぬきたし THE ANIMATION'}, ...]`。

    从卡表首页的 `searchresults/?expansion=...` 链接 + 邻近标题提取；
    同一 `expansion` 出现多次时取首次非空标题。
    """
    h = _http_get(CARDLIST_URL)
    out: Dict[str, str] = {}
    for m in _EXP_RX.finditer(h):
        eid = m.group(1)
        if not eid or eid in out:
            continue
        title = _clean_exp_title(m.group(2))
        if title:
            out[eid] = title
    return [{"id": k, "title": v} for k, v in out.items()]


def fetch_expansion_total(expansion: str) -> int:
    """该商品的「検索結果N件」总件数；取不到返回 0。"""
    h = _http_get("%s?expansion=%s" % (SEARCH_URL, expansion))
    m = _HITS_RX.search(h)
    return int(m.group(1)) if m else 0


def fetch_card_page(expansion: str, page: int, per_page: int = MAX_LIMIT) -> List[dict]:
    """抓一页卡号（AJAX 片段，`&limit=` 实测上限 100 条/页）。

    ⇒ `[{'card_number','card_name','picture','image_url','variant'}, ...]`
    """
    url = "%s?expansion=%s&view=image&page=%d&limit=%d" % (
        AJAX_URL, expansion, page, max(1, int(per_page or MAX_LIMIT)))
    h = _http_get(url)
    out, seen = [], set()
    for no, src, alt in _ITEM_RX.findall(h):
        if no in seen:
            continue
        seen.add(no)
        out.append({
            "card_number": no,
            "card_name": _html.unescape(alt or "").strip(),
            "picture": src,
            "image_url": card_image_url(src),
            "variant": image_variant(src),
        })
    return out


def fetch_card_numbers(expansion: str, max_pages: int = 0, pause: float = 0.3,
                       progress=None, per_page: int = MAX_LIMIT) -> List[dict]:
    """逐页收集该商品的全部卡号（`max_pages=0` ⇒ 抓到空页为止）。

    [R493] `per_page` 默认取 `MAX_LIMIT`（站点 `&limit=` 上限 100）：原实现用站点默认
    15 条/页，R12（209 张）要 14 次列表请求，现在 3 次。**页数估算必须同口径**，
    否则会按 15 条/页算成 14 页而白抓好几次。
    """
    out: List[dict] = []
    seen = set()
    page = 1
    total = fetch_expansion_total(expansion)
    per_page = max(1, int(per_page or MAX_LIMIT))
    pages = (max_pages or ((total + per_page - 1) // per_page if total else 0))
    while True:
        if max_pages and page > max_pages:
            break
        items = fetch_card_page(expansion, page, per_page)
        if not items:
            break
        for it in items:
            if it["card_number"] not in seen:
                seen.add(it["card_number"])
                out.append(it)
        if progress:
            progress(expansion, page, pages or page, len(out))
        if pages and page >= pages:
            break
        page += 1
        time.sleep(pause)
    return out


def fetch_card_detail(cardno: str, expansion: str = "") -> dict:
    """单卡页 ⇒ 全字段（`<dl>` 的 dt/dd + 卡名/假名 + 图片）。"""
    url = "%s?cardno=%s%s" % (DETAIL_URL, cardno,
                              ("&expansion=%s" % expansion) if expansion else "")
    h = _http_get(url)
    d: Dict[str, str] = {"card_number": cardno, "detail_url": url}
    mh = _HEAD_RX.search(h)
    if mh:
        d["card_name"] = _strip_tags(mh.group(1))
        d["card_name_kana"] = _strip_tags(mh.group(2))
    for k, v in _DL_RX.findall(h):
        d[_strip_tags(k)] = _dd_value(v)
    # 图片：优先取 alt 与卡名一致的那张
    for src, alt in _IMG_RX.findall(h):
        if src and "cardlist" in src:
            d["picture"] = src
            d["image_url"] = card_image_url(src)
            if _html.unescape(alt or "").strip() == d.get("card_name", ""):
                break
    return d


def normalize_card(d: dict) -> dict:
    """把日文字段名规范成稳定键（对等 `jp_fetch.normalize_item` 的职责）。

    保留一份 `raw` 便于将来站点改版时对比；数值字段给 int（取不到给 None）。
    """
    def _int(v):
        try:
            return int(str(v).strip())
        except Exception:                                                    # noqa: BLE001
            return None

    kind_jp = str(d.get("種類") or "").strip()
    d2 = {
        "card_number": str(d.get("card_number") or d.get("カード番号") or "").strip(),
        "card_name": str(d.get("card_name") or d.get("カード名") or "").strip(),
        "card_name_kana": str(d.get("card_name_kana") or "").strip(),
        "product": str(d.get("商品名") or "").strip(),
        "series": str(d.get("ネオスタンダード区分") or "").strip(),
        "work_no": str(d.get("作品番号") or "").strip(),
        "rarity": str(d.get("レアリティ") or "").strip(),
        "kind": str(d.get("種類") or "").strip(),
        "kind_en": KIND_ZH.get(kind_jp, ""),
        "color": str(d.get("色") or "").strip(),
        "color_code": COLOR_ZH.get(str(d.get("色") or "").strip(), ""),
        "level": _int(d.get("レベル")),
        "cost": _int(d.get("コスト")),
        "power": _int(d.get("パワー")),
        "soul": str(d.get("ソウル") or "").strip(),
        "trigger": str(d.get("トリガー") or "").strip(),
        "traits": [t.strip() for t in re.split(r"[・/、]", str(d.get("特徴") or "")) if t.strip()],
        "text": str(d.get("テキスト") or "").strip(),
        "flavor": str(d.get("フレーバー") or "").strip(),
        "available_date": str(d.get("使用可能日") or "").strip(),
        "image_url": str(d.get("image_url") or "").strip(),
        "picture": str(d.get("picture") or "").strip(),
        "detail_url": str(d.get("detail_url") or "").strip(),
    }
    return d2


def _parse_text_blocks(h: str, expansion: str) -> Dict[str, dict]:
    """把 `view=text` 页切块并解析成 `{card_number: dict}`（[R493b]，对齐详情页结构）。"""
    out: Dict[str, dict] = {}
    for blk in _TEXT_BLOCK_RX.split(h)[1:]:
        d: Dict[str, str] = {}
        mh = _HEAD_RX.search(blk)
        if mh:
            d["card_name"] = _strip_tags(mh.group(1))
            d["card_name_kana"] = _strip_tags(mh.group(2))
        for k, v in _DL_RX.findall(blk):
            d[_strip_tags(k)] = _dd_value(v)
        for src, alt in _IMG_RX.findall(blk):
            if src and "cardlist" in src:          # 排除 color/触发的小图标
                d["picture"] = src
                d["image_url"] = card_image_url(src)
                if _html.unescape(alt or "").strip() == d.get("card_name", ""):
                    break
        cn = str(d.get("カード番号") or "").strip()
        if not cn:
            continue
        d["card_number"] = cn
        d["detail_url"] = "%s?cardno=%s%s" % (
            DETAIL_URL, cn, ("&expansion=%s" % expansion) if expansion else "")
        out[cn] = d
    return out


def _fill_available_date(cards: Dict[str, dict], expansion: str) -> None:
    """补 `使用可能日`（→ `available_date`）——它只在详情页有，但**同商品同值**。

    抽样首/中/尾 3 张：取到**唯一值**才套用到全部卡；出现多值或全取不到就**留空不猜**。
    """
    cns = sorted(cards)
    probe = list(dict.fromkeys([cns[0], cns[len(cns) // 2], cns[-1]]))
    vals = set()
    for cn in probe:
        try:
            v = str(fetch_card_detail(cn, expansion).get("使用可能日") or "").strip()
        except Exception:                                                     # noqa: BLE001
            continue
        if v:
            vals.add(v)
    if len(vals) == 1:
        v = vals.pop()
        for d in cards.values():
            d["使用可能日"] = v


def _bulk_details(expansion: str, pages: int) -> Dict[str, dict]:
    """并发抓 `view=text` 的前 `pages` 页 ⇒ `{card_number: 全字段 dict}`（[R493b]）。"""
    pages = max(1, int(pages or 1))

    def _page(p):
        return _parse_text_blocks(
            _http_get("%s?expansion=%s&view=text&page=%d&limit=%d"
                      % (AJAX_URL, expansion, p, MAX_LIMIT)), expansion)

    out: Dict[str, dict] = {}
    if pages == 1:
        out.update(_page(1))
    else:
        with ThreadPoolExecutor(max_workers=min(pages, DETAIL_WORKERS)) as ex:
            for part in ex.map(_page, range(1, pages + 1)):
                out.update(part)
    if out:
        _fill_available_date(out, expansion)
    return out


def _fetch_details(items: List[dict], expansion: str, workers: int = DETAIL_WORKERS,
                   progress=None, fallback_keys=("card_name", "image_url", "picture"),
                   ) -> List[dict]:
    """取全部卡的详情字段：**先批量（`view=text`）、再补漏**，按输入顺序返回。

    [R493b] 卡数超过一页（`MAX_LIMIT`）时，先用 `view=text` 批量拿全字段 ——
    R12（209 张）从 209 次详情请求降到 3 次；批量没覆盖到的卡才走并发详情兜底。
    小商品仍走并发详情（一页 `view=text` 的服务端渲染开销不划算）。

    单卡失败不中断：退回列表页已有字段并记 `error`。
    `progress` 只在**主线程**调用，签名不变（`expansion, 已完成数, 总数, 已收集数`）。
    """
    if not items:
        return []
    w = max(1, int(workers or 1))
    got: Dict[str, dict] = {}
    if len(items) > MAX_LIMIT:
        try:
            got = _bulk_details(expansion,
                                (len(items) + MAX_LIMIT - 1) // MAX_LIMIT)
        except Exception:                                                     # noqa: BLE001
            got = {}                       # 批量失败 ⇒ 全部走下面的详情兜底

    def _one(it):
        try:
            d = fetch_card_detail(it["card_number"], expansion)
        except Exception as e:                                               # noqa: BLE001
            d = dict(it)
            d["error"] = str(e)
        return d

    missing = [it for it in items if it["card_number"] not in got]
    if missing:
        if w == 1 or len(missing) == 1:    # 单线程路径：需要限速时用
            for it in missing:
                d = _one(it)
                got[d.get("card_number") or it["card_number"]] = d
        else:
            with ThreadPoolExecutor(max_workers=w) as ex:
                for d in ex.map(_one, missing):
                    cn = d.get("card_number")
                    if cn:
                        got[cn] = d

    out: List[dict] = []
    for i, it in enumerate(items, 1):
        d = got.get(it["card_number"]) or dict(it)
        for k in fallback_keys:
            if not d.get(k) and it.get(k):
                d[k] = it[k]
        out.append(d)
        if progress:
            progress(expansion, i, len(items), len(out))
    return out


def fetch_cards(expansion: str, max_pages: int = 0, pause: float = 0.3,
                with_detail: bool = True, max_cards: int = 0,
                progress=None, workers: int = DETAIL_WORKERS) -> List[dict]:
    """主入口（对等 `jp_fetch.fetch_cards`）：抓某商品的全部卡。

    `with_detail=False` 时只返回列表页能给的字段（卡号/卡名/图片），速度极快；
    要费用/力量/效果文本就必须开 `with_detail`（逐卡一次请求，**并发**）。

    `pause` = **列表页之间**的间隔（`workers=1` 时也可用于给详情限速）。
    """
    items = fetch_card_numbers(expansion, max_pages=max_pages, pause=pause,
                               progress=progress)
    if max_cards:
        items = items[:max_cards]
    if not with_detail:
        return [normalize_card(it) for it in items]
    out = _fetch_details(items, expansion, workers=workers, progress=progress)
    return [normalize_card(d) for d in out]


# ------------------------------------------------------------------ 接入 WS 链路
# 官网 detail（日文字段）⇒ `ws/jp_fetch` 的 **item 形态**，这样 `ws/jp_import` 的
# `normalize_item` / `card_from_item` / `parse_jp_card` 可以**原样复用**（用户口径：
# 「效果解析器应该能直接用，描述语言都是相同的」）。
#
# `normalize_item` 期望的原始键与编码（对照 `ws/jp_fetch.py` 的 `_COLOR_ICON` /
# `_TRIGGER_ICON`）：颜色与触发都写成 `[[xxx.gif]]` token，特征拆成 feature1..3，
# 文本用官方字段名 `text`。
_COLOR_TOKEN = {"黄": "[[yellow.gif]]", "緑": "[[green.gif]]",
                "赤": "[[red.gif]]", "青": "[[blue.gif]]"}
# 官网「トリガー」列给的是日文图标名（`ソウル` / `ゲート` …），无为 `-`。
# 归一到 `jp_fetch._TRIGGER_ICON` 认识的 token；`ソウル＋2` 这种给两个 token（doublesoul）。
_TRIG_TOKEN = {"ソウル": "soul", "プール": "stock", "カムバック": "comeback",
               "リターン": "wind", "ドロー": "draw", "トレジャー": "treasure",
               "ショット": "shot", "ゲート": "gate", "チョイス": "choice",
               "スタンバイ": "standby", "フォーカス": "focus", "バウンス": "bounce",
               "ストック": "stock", "ドア": "door", "ブック": "book",
               "リターン風": "wind", "鏡": "discovery"}
_KIND_JP = {"キャラ": "character", "イベント": "event", "クライマックス": "climax"}


def _trig_tokens(raw: str) -> List[str]:
    """`ソウル＋2` / `ゲート` / `-` ⇒ `['[[soul.gif]]', '[[soul.gif]]']` / `['[[gate.gif]]']` / `[]`。"""
    txt = str(raw or "").strip()
    if not txt or txt in ("-", "ー", "なし"):
        return []
    out: List[str] = []
    for name, tok in _TRIG_TOKEN.items():
        if name in txt:
            n = 2 if ("＋2" in txt or "+2" in txt or "２" in txt) else 1
            out.extend(["[[%s.gif]]" % tok] * n)
            break
    return out


# [R488] WSR 文本与 WS 解析器的**唯一用词差异**：同一件事 WSR 写「登場した」、WS 一律写
#   「舞台に置かれた」。实测 R12：`登場した時` **76 处**、`舞台に置かれた時` **0 处**；
#   对照的 WS 系列（`jp_data/494` = GBF/S134）`舞台に置かれた時` **139 处**、`登場した時` **0 处**。
#   不归一会让 `jp_effect` 的触发短语整段落空 —— 实测单段
#   `【自】 このカードが手札から登場した時、…控え室に置いてよい。` 解析 abilities=0，
#   把「登場した」换成「舞台に置かれた」后 abilities=1、unknown=0。
#   其余术语（リバース / 【レスト】 / レベル置場 / 思い出置場 / ストック / クロック）两边一致
#   ⇒ **只归一这一处**，解析器（`ws/jp_effect.py`）一行都不用改。
#   覆盖 `登場した時` 与 `登場したターン中` 两种搭配。
# [R489] WSR 的**作品标记**写法：`〈同OS〉`（双尖括号 +「同OS」＝同一作品）。
#   实测 R12 **142 处**，而 WS 侧 `〈…〉` 为 **0 处** —— WS 一律**写出具体特征名**
#   （对照 `NIK/S117-038`：「応援 このカードの前のあなたの**《NIKKE》**のキャラすべてに、＋1500」）。
#
#   ⚠ `〈同OS〉` **不是 Trait1**：带它的 103 张卡里 Trait1 有 8 种
#   （`NLNS` 45 / `FS` 40 / `モブ` 6 / `動物` 2 / `SHO` 2 / `アナウンサー` 2 / `先生` 2 / 无 4）
#   ⇒ 它是「**同一作品**」这种**动态指代**，与卡自己的第一特征无关（`FS`、`モブ` 等是子特征，
#   作品仍是 `NLNS`）。
#
#   ⇒ 规则：`〈同OS〉` → `《<该商品的作品特征>》`，作品特征由 `guess_same_os_trait()` 推断
#   （该商品下**所有 traits 的频次众数**：R12 = `NLNS` 81 次，多于 `FS` 74）并在日志里打印，
#   供人工核对 —— 13 个商品量级，配错了肉眼可见。
_SAME_OS_RX = re.compile(r"〈\s*同\s*OS\s*〉")
# [R490] 又两处句式差异（对照 WS 全池计数）：
#   ① `クロックにし`（WSR 6）—— WS 一律写 `クロック置場に置き`（31 处，`クロックにし` **0**）。
#      ⚠ 必须**先长后短**：`クロックにした`（连体形，`…にしたなら`）要换 `クロック置場に置いた`，
#      否则先命中 `クロックにし` 会留下 `…置きたなら` 这种坏语法。
#   ② `…を1枚までサーチし手札に加える`（WSR 6 段）—— WS 里「サーチ」**一次都不出现**，
#      一律展开成 `山札を見て…を1枚まで選んで相手に見せ、手札に加え`。
#   ⚠ `CX置場に置かれた時` **两边都写**（WS 63 处 / WSR 17 处）⇒ 不能当差异处理，
#      那 3 条另有原因。
_TEXT_NORM = (("登場した", "舞台に置かれた"),
              ("クロックにした", "クロック置場に置いた"),
              ("クロックにし", "クロック置場に置き"))
_SEARCH_RX = re.compile(r"山札の(.{1,60}?)を(.{1,8}?)までサーチし手札に加え")


def _expand_search(m):
    """`自分の山札の《X》のキャラを1枚までサーチし手札に加える` ⇒ WS 的完整句式。"""
    return "山札を見て%sを%sまで選んで相手に見せ、手札に加え" % (m.group(1), m.group(2))


def guess_same_os_trait(items: List[dict]) -> str:
    """该商品下出现最多的**特征**＝「作品特征」（`〈同OS〉` 要展开成它）。

    只看带 `〈同OS〉` 的卡的特征频次更聚焦；若这些卡没有特征则退回全商品统计。
    """
    import collections as _c
    focus = _c.Counter()
    alltr = _c.Counter()
    for it in items or []:
        tr = it.get("traits")
        if not isinstance(tr, list):
            tr = [t.strip() for t in re.split(r"[・/、]", str(it.get("特徴") or "")) if t.strip()]
        for t in tr:
            alltr[t] += 1
        if _SAME_OS_RX.search(str(it.get("テキスト") or it.get("text") or "")):
            for t in tr:
                focus[t] += 1
    c = focus or alltr
    return c.most_common(1)[0][0] if c else ""


# [R489b] WSR 把**触发图标**写成 `【日文名】`，而 WS 一律写 `[[x.gif]]`
#   （实测 WS 侧 `[[x.gif]]` 102 处、**WSR 侧 0 处**；WSR 侧 `【ソウル】`20 / `【ゲート】`14 /
#    `【トレジャー】`6 / `【カムバック】`4 / `【チョイス】`2 …）。
#   ⚠ **只替换图标名** —— `【リバース】` / `【レスト】` / `【カウンター】` / `【スタンド】` /
#   `【CXコンボ】` / `【ターン1】` 两边写法一致（WS 侧也这么写），碰了会坏事。
_ICON_TAG_RX = re.compile(
    r"【(ソウル|プール|カムバック|リターン|ドロー|トレジャー|ショット|ゲート|"
    r"チョイス|スタンバイ|フォーカス|バウンス|ストック|ドア|ブック|鏡)】")


def _norm_wsr_text(s: str, same_os_trait: str = "") -> str:
    """WSR 日文文本 ⇒ WS 解析器认识的写法（用词差异见 `_TEXT_NORM` / `_SAME_OS_RX` / `_ICON_TAG_RX`）。"""
    for _a, _b in _TEXT_NORM:
        s = s.replace(_a, _b)
    s = _ICON_TAG_RX.sub(lambda m: "[[%s.gif]]" % _TRIG_TOKEN[m.group(1)], s)
    s = _SEARCH_RX.sub(_expand_search, s)
    if same_os_trait:
        s = _SAME_OS_RX.sub("《%s》" % same_os_trait, s)
    return s


def to_jp_item(d: dict, same_os_trait: str = "") -> dict:
    """官网 detail ⇒ `jp_fetch` item（供 `jp_import` 直接复用）。

    键名全部对齐 `normalize_item` 的读取点：`card_number` / `card_name` / `card_kind` /
    `color` / `level` / `cost` / `power` / `soul` / `card_trigger` / `text` / `flavor` /
    `feature1..3` / `rare` / `picture` / `expansion_rel`。
    """
    traits = d.get("traits")
    if not isinstance(traits, list):
        traits = [t.strip() for t in re.split(r"[・/、]", str(d.get("特徴") or "")) if t.strip()]
    pic = str(d.get("picture") or "")
    trig = _trig_tokens(d.get("トリガー") or d.get("trigger") or "")
    return {
        "card_number": str(d.get("card_number") or d.get("カード番号") or "").strip(),
        "card_name": str(d.get("card_name") or "").strip(),
        "card_kind": _KIND_JP.get(str(d.get("種類") or "").strip(), ""),
        "color": _COLOR_TOKEN.get(str(d.get("色") or "").strip(), ""),
        "level": str(d.get("レベル") or "0").strip(),
        "cost": str(d.get("コスト") or "0").strip(),
        "power": str(d.get("パワー") or "0").strip(),
        "soul": str(d.get("ソウル") or "0").strip(),
        "card_trigger": "".join(trig),
        "text": _norm_wsr_text(str(d.get("テキスト") or d.get("text") or "").strip(),
                               same_os_trait),
        "flavor": str(d.get("フレーバー") or "").strip(),
        "feature1": traits[0] if len(traits) > 0 else "",
        "feature2": traits[1] if len(traits) > 1 else "",
        "feature3": traits[2] if len(traits) > 2 else "",
        "rare": str(d.get("レアリティ") or "").strip(),
        # [R508] 供 WSR 侧登记系列名用：`fetch_jp_items()` 只返回 jp item，
        #   而弹窗要靠这两个值调 `register_jp_expansion_name()`。
        "product": str(d.get("商品名") or "").strip(),
        "series": str(d.get("ネオスタンダード区分") or "").strip(),
        "side": "",
        "picture": pic,
        "expansion_rel": {"name": str(d.get("商品名") or "").strip()},
    }


PR_EXPANSION = "PR"            # 官网的 PR 卡盒（跨系列全集，卡号 OS12/R12-P04S）
# [R506] 通用 PR：不属于任何商品的两组前缀（用户口径：「S00 为通用 PR」）
COMMON_PR_EID = 9098
COMMON_PR_PREFIXES = ("OS00/RPR", "WSR/RPR")
# [R506] 先行 PR：商品官网尚未上架（expansion=R13 ⇒ 0 张）⇒ 暂不抓不显示，
#   等该卡盒上架后再并入（用户口径：「S13 先行可以先不显示」）。
_PR_DEFER_PREFIXES = ("OS13/R13",)


def fetch_pr_items(prefix: str = "", max_pages: int = 0, pause: float = 0.3,
                   progress=None, workers: int = DETAIL_WORKERS) -> List[dict]:
    """抓 PR 卡并转成 jp item；`prefix` 非空时**只保留该前缀**（[R504]）。

    WSR 官网的 AJAX **不支持按作品/系列筛选**（实测 `work_no` / `title` / `series` /
    `keyword` 等参数全部无效），所以走「先抓列表页拿全部卡号 → 按前缀过滤 →
    只对命中的卡抓详情」，效果等价于 WS 的 `import_pr_series`（按系列精拉、
    不整盒下载详情与卡图）。

    PR 卡号形如 `OS12/R12-P04S`，前缀与商品一致 ⇒ 抓 R12 时传 `"OS12/R12"`。
    """
    items = fetch_card_numbers(PR_EXPANSION, max_pages=max_pages, pause=pause,
                               progress=progress)
    if prefix:
        _p = str(prefix).strip().upper()
        items = [it for it in items
                 if str(it.get("card_number") or "").upper().startswith(_p + "-")]
    # 先行商品的 PR 暂不处理（等其卡盒上架）
    items = [it for it in items
             if not any(str(it.get("card_number") or "").upper().startswith(d + "-")
                        for d in _PR_DEFER_PREFIXES)]
    if not items:
        return []
    details = _fetch_details(items, PR_EXPANSION, workers=workers,
                             fallback_keys=("card_name", "picture"))
    trait = guess_same_os_trait(details)
    return [to_jp_item(d, trait) for d in details]


def fetch_common_pr_items(max_pages: int = 0, pause: float = 0.3,
                          progress=None, workers: int = DETAIL_WORKERS) -> List[dict]:
    """抓**通用 PR**（`OS00/RPR-*` 与 `WSR/RPR-*`）—— 不属于任何商品（[R506]）。

    用户口径：「S00 为通用 PR，归到 WSR 通用 PR 系列」⇒ 它们单独落到
    `COMMON_PR_EID`（9098），与各商品的 PR（9099）分开，避免系列名互相污染。
    """
    items = fetch_card_numbers(PR_EXPANSION, max_pages=max_pages, pause=pause,
                               progress=progress)
    _pre = tuple(p + "-" for p in COMMON_PR_PREFIXES)
    items = [it for it in items
             if str(it.get("card_number") or "").upper().startswith(_pre)]
    if not items:
        return []
    details = _fetch_details(items, PR_EXPANSION, workers=workers,
                             fallback_keys=("card_name", "picture"))
    return [to_jp_item(d, guess_same_os_trait(details)) for d in details]


def fetch_jp_items(expansion: str, max_pages: int = 0, pause: float = 0.3,
                   max_cards: int = 0, progress=None,
                   workers: int = DETAIL_WORKERS) -> List[dict]:
    """抓一个商品并**转成 `jp_fetch` item**（供 `ws/jp_import.import_expansion` 消费）。

    **两阶段**：先把详情全抓下来（**并发**，`_fetch_details`），用
    `guess_same_os_trait()` 推断该商品的「作品特征」，再统一转 item —— `〈同OS〉`
    是**动态指代**（同一作品），必须先看全商品才能展开。

    `pause` = 列表页之间的间隔。
    """
    items = fetch_card_numbers(expansion, max_pages=max_pages, pause=pause,
                               progress=progress)
    if max_cards:
        items = items[:max_cards]
    details = _fetch_details(items, expansion, workers=workers, progress=progress,
                             fallback_keys=("card_name", "picture"))
    trait = guess_same_os_trait(details)
    if trait:
        print("   [作品特征] %s ⇒ 〈同OS〉 展开为 《%s》" % (expansion, trait), flush=True)
    return [to_jp_item(d, trait) for d in details]
