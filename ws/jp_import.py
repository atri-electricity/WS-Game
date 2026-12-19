# -*- coding: utf-8 -*-
"""日文新卡导入：抓取 → 解析 → 构建 Card → 入库 JSON + unknown 报告。

用法：
    from ws.jp_import import import_expansion, load_jp_cards
    stats = import_expansion(561)          # 抓取导入系列 561
    cards = load_jp_cards()                # 读回所有已导入日文卡 {cid: Card}
"""
from __future__ import annotations
import json
import os
import re
import ssl
import time
import urllib.request
from typing import Dict, List, Optional

from .card import (Card, Ability, Step, TYPE_CHARACTER, TYPE_EVENT, TYPE_CLIMAX)
from .jp_fetch import (fetch_cards, fetch_cards_by_title, normalize_item,
                        card_image_url)
from .jp_effect import parse_jp_card
from . import app_path

# card_kind -> 引擎卡类型（实测：2=角色 3=事件 4=高潮）
_KIND_MAP = {"1": TYPE_CHARACTER, "2": TYPE_CHARACTER,
             "3": TYPE_EVENT, "4": TYPE_CLIMAX}

_JP_DATA_DIR = app_path("jp_data")
_JP_IMG_ROOT = app_path("jp_img")
_CTX = ssl.create_default_context()
_PREFIX_MAP_PATH = os.path.join(_JP_DATA_DIR, "series_prefix_map.json")


def load_series_prefix_map() -> Dict[str, dict]:
    """读缓存 {卡号前缀: {'td':[ids], 'main':[ids]}}；无缓存返回空。
    兼容旧格式 {前缀: int}（自动升级）。"""
    if os.path.isfile(_PREFIX_MAP_PATH):
        try:
            with open(_PREFIX_MAP_PATH, encoding="utf-8") as f:
                data = json.load(f)
            out: Dict[str, dict] = {}
            for k, v in data.items():
                if isinstance(v, dict):
                    out[str(k)] = {"td": [int(x) for x in v.get("td", [])],
                                   "main": [int(x) for x in v.get("main", [])]}
                else:
                    # 旧格式：单 id，无法判断 td/main → 先按 main 处理
                    out[str(k)] = {"td": [], "main": [int(v)]}
            return out
        except Exception:
            pass
    return {}


def save_series_prefix_map(mapping: Dict[str, dict]) -> str:
    os.makedirs(_JP_DATA_DIR, exist_ok=True)
    with open(_PREFIX_MAP_PATH, "w", encoding="utf-8") as f:
        json.dump(mapping, f, ensure_ascii=False, indent=0)
    return _PREFIX_MAP_PATH


# ---------------------------------------------------------------- 官网系列/卡盒名索引
_EXP_NAMES_PATH = os.path.join(_JP_DATA_DIR, "jp_expansion_names.json")


def save_jp_expansion_names(expansions: List[dict]) -> str:
    """把官网系列列表（fetch_expansions 结果）落盘：
    jp_data/jp_expansion_names.json = {eid(str): {"name", "title"}}。
    title 是官网的作品标题 ID（可能逗号分隔多值，如 '21,29,107,114'——
    expansion 属于多个作品，卡可在多个 title 使用）；同 title 的多个 expansion
    （主系列/TD/Vol.N/総選挙等）归入同一作品。"""
    os.makedirs(_JP_DATA_DIR, exist_ok=True)
    out = {}
    for e in expansions:
        eid = e.get("id")
        if eid is None:
            continue
        title = (e.get("title_name") or "").strip()
        # 规范化：逗号分隔的多 title 拆分后重排（保证 filter title 键一致）
        ts = [t.strip() for t in title.split(",") if t.strip()]
        out[str(eid)] = {"name": (e.get("name") or "").strip(),
                         "title": ",".join(ts)}
    with open(_EXP_NAMES_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=0)
    return _EXP_NAMES_PATH


def register_jp_expansion_name(eid, name: str, title: str = "") -> str:
    """[R496] **增量**登记一个 expansion 的官网名（非 ws-tcg 来源用，如 WSR）。

    `save_jp_expansion_names()` 是全量覆盖、且只吃 ws-tcg 的 `fetch_expansions()`；
    WSR（ws-rose.com）的商品不在那份列表里 ⇒ 必须单独追加，否则
    `build_jp_name_index()` 建不出 `jp_series` / `jp_sets` 条目，
    **系列下拉栏里就看不到这个系列**（实测：合并了 OS12/R12 却查不到）。

    `title` 建议给该商品的作品名（WSR 卡面的 `ネオスタンダード区分`），
    供 `build_jp_name_index()` 做同作品归并。
    """
    os.makedirs(_JP_DATA_DIR, exist_ok=True)
    cur = load_jp_expansion_names()
    ts = [t.strip() for t in str(title or "").split(",") if t.strip()]
    cur[str(eid)] = {"name": str(name or "").strip(), "title": ",".join(ts)}
    with open(_EXP_NAMES_PATH, "w", encoding="utf-8") as f:
        json.dump(cur, f, ensure_ascii=False, indent=0)
    return _EXP_NAMES_PATH


def load_jp_expansion_names() -> Dict[str, dict]:
    """读 {eid(str): {"name", "title"}}；无缓存文件返回空。"""
    if os.path.isfile(_EXP_NAMES_PATH):
        try:
            with open(_EXP_NAMES_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def _jp_title_name(names: List[str]) -> str:
    """title 下多个 expansion 名 → 系列名：
    剥 [TD] 前缀与「 Vol.N」后缀后取最短者（主系列名通常最短）。"""
    cands = []
    for n in names:
        t = re.sub(r"^\[TD\+?\]\s*", "", n or "")
        t = re.sub(r"\s*Vol\.?\s*\d+$", "", t)
        t = t.strip()
        if t:
            cands.append(t)
    return min(cands, key=len) if cands else ""


def build_jp_name_index(exp_names: Dict[str, dict]) -> tuple:
    """jp_data 已导入卡 + 官网 expansion 名 → 名称索引。

    exp_names: load_jp_expansion_names() 结果（{eid: {"name","title"}}）。
    返回 (jp_series, jp_sets, jp_titles)：
      jp_series: {卡号前缀(如 'IMC'): 系列名}   —— 同 title 归并为同一系列名
      jp_sets:   {卡盒set code(如 'IMC/WE51'): 卡盒名} —— 优先主系列名（不带 [TD]）
      jp_titles: {title: 系列名}
    缺失映射的 key 不会出现（调用方 fallback 到原逻辑）。"""
    titles: Dict[str, List[str]] = {}
    for meta in exp_names.values():
        t, n = (meta or {}).get("title", ""), (meta or {}).get("name", "")
        if t and n:
            titles.setdefault(t, []).append(n)
    jp_titles = {t: _jp_title_name(ns) for t, ns in titles.items()}
    prefix_titles: Dict[str, set] = {}
    set_names: Dict[str, List[str]] = {}
    if os.path.isdir(_JP_DATA_DIR):
        for fn in sorted(os.listdir(_JP_DATA_DIR)):
            if not fn.endswith(".json") or not fn[:-5].isdigit():
                continue   # 只扫系列文件（跳过 release_track_*/jp_expansion_names 等）
            eid = fn[:-5]
            meta = exp_names.get(eid) or {}
            name, title = meta.get("name", ""), meta.get("title", "")
            tlist = [t for t in title.split(",") if t]   # filter title 可能多值
            try:
                with open(os.path.join(_JP_DATA_DIR, fn), encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                continue
            for d in data:
                cid = (d.get("card_id") or "").strip()
                if "/" not in cid:
                    continue
                code = cid.split("-", 1)[0].strip()
                prefix = code.split("/", 1)[0].strip()
                for t in tlist:
                    prefix_titles.setdefault(prefix, set()).add(t)
                if name:
                    set_names.setdefault(code, []).append(name)
    jp_series = {}
    try:
        from .jp_rule_titles import load_rule_titles
        _rtitles, _rpfx = load_rule_titles()
    except Exception:
        _rtitles, _rpfx = {}, {}
    for p, ts in prefix_titles.items():
        # 官网规则 title 优先（5.1 表：同一 title 的多作品番号可混组，
        # 如 Fate=FS/FU/FH/FZ、ペルソナ=P3/P4/PQ/P5）；未收录番号回退 filter title
        rule = _rpfx.get(p.upper())
        if rule:
            jp_series[p] = rule[0]
            continue
        t = next(iter(ts), "")
        if t:
            jp_series[p] = jp_titles.get(t, "")
    jp_sets = {}
    for code, ns in set_names.items():
        mains = [n for n in ns if not re.match(r"^\[TD", n or "")]
        jp_sets[code] = mains[0] if mains else \
            re.sub(r"^\[TD\+?\]\s*", "", (ns[0] or ""))
    return jp_series, jp_sets, jp_titles


def find_series_ids(prefix: str, fetch_missing: bool = False,
                    progress=None, kind: str = "") -> List[int]:
    """按卡号前缀（如 'CSM/S96' 或 'CSM'）查官网系列 id 列表。
    kind='td' 只返回预组系列，'main' 只返回主系列，'' 返回全部。
    fetch_missing=True 且本地映射未命中（官网新系列/映射过期）时重建
    全量前缀映射后重试（首次较慢：抓全部系列首卡）。"""

    def _collect(m: Dict[str, dict]) -> List[tuple]:
        pairs: List[tuple] = []
        if p in m:
            for k in ("td", "main"):
                pairs.extend((k, i) for i in m[p].get(k, []))
        else:
            base = p.split("/", 1)[0]
            for kk, v in m.items():
                if kk.startswith(base + "/"):
                    for k in ("td", "main"):
                        pairs.extend((k, i) for i in v.get(k, []))
        if kind in ("td", "main"):
            pairs = [pr for pr in pairs if pr[0] == kind]
        return pairs

    p = (prefix or "").strip().upper()
    if not p:
        return []
    m = load_series_prefix_map()
    if not m and fetch_missing:
        from .jp_fetch import build_series_prefix_map
        m = build_series_prefix_map(progress=progress)
        save_series_prefix_map(m)
    pairs = _collect(m)
    if not pairs and fetch_missing and m:
        # 本地映射未命中：官网可能有新系列/映射过期 → 增量重建（只抓新增
        # expansion 首卡，官网通常仅新增少量系列，比全量快很多）后重试
        from .jp_fetch import build_series_prefix_map
        full = build_series_prefix_map(progress=progress, existing=m)
        if full:
            m = full
            save_series_prefix_map(full)
            pairs = _collect(m)
    return sorted({i for _k, i in pairs})


def _absorb_static_tags(card: Card) -> None:
    """把「全领域永久」的静态卡名/特征规则并入卡实例。

    * `Tag ["CardNameAs A"]` —— 『すべての領域にあるこのカードのカード名は「A」としても扱う』
      ⇒ `card.aliases`（名字引用/同名判定按此匹配）
    * `Tag ["TraitAs A B"]` —— 『すべての領域にあるこのカードは《A》《B》を得る』（[NIK-83]）
      ⇒ `card.traits`

    **只扫 `body` 顶层**（与原官网导入路径一致）：`Tag` 一旦嵌在条件/期限结构内部就不再是
    「全领域永久」语义，吸收成常驻特征会改错语义。
    """
    for _ab in getattr(card, "abilities", None) or []:
        # 只有【永】(cont) 才是「全領域にある…としても扱う」语义：
        #   【起】/【自】里的同名 Tag 常带「そのターン中」（如 LB/W02-108 的
        #   【起】［(1)］そのターン中、このカードは「三枝 葉留佳」としても扱う）——
        #   吸收成**常驻**卡名/特征就是改错语义，必须排除（全池实测非 cont 仅此 1 处）。
        if getattr(_ab, "kind", "") != "cont":
            continue
        for _st in getattr(_ab, "body", None) or []:
            if getattr(_st, "op", None) != "Tag":
                continue
            for _a in getattr(_st, "args", None) or []:
                _s = str(_a)
                if _s.startswith("CardNameAs "):
                    _n = _s[len("CardNameAs "):]
                    if _n and _n not in card.aliases:
                        card.aliases.append(_n)
                elif _s.startswith("TraitAs "):
                    for _t in _s[len("TraitAs "):].split():
                        if _t and _t not in card.traits:
                            card.traits.append(_t)


def card_from_item(item: dict) -> Card:
    """原始 API item → Card（能力树用解析器生成；未知效果保留在 text 里）。"""
    n = normalize_item(item)
    card = Card()
    card.card_id = n["number"]
    card.name = n["name"]
    card.card_type = _KIND_MAP.get(n["kind"], TYPE_CHARACTER)
    card.color = n["color"]
    card.level = int(n["level"]) if (n["level"] or "").lstrip("-").isdigit() else 0
    card.cost = int(n["cost"]) if (n["cost"] or "").lstrip("-").isdigit() else 0
    card.power = int(n["power"]) if (n["power"] or "").lstrip("-").isdigit() else 0
    card.soul = n["soul"]
    card.triggers = list(n["triggers"])
    if not card.triggers and card.card_type == "climax":
        # 数据缺失兜底：官方 triggers 为空但文本带 [[icon.gif]]（THP/S130-083/085
        # salvage 等東方 CX）→ 从文本补触发图标（仅收已知图标名；只补高潮卡——
        # 角色卡文本也会引用 [[x.gif]]（集中等），不能给角色误加触发标记，
        # 如 THP/S130-064 集中卡曾误带 salvage 标记）
        _ti = re.findall(r"\[\[([A-Za-z]+)\.gif\]\]", n.get("text", "") or "")
        if _ti:
            _ok = {"soul", "doublesoul", "return", "wind", "lonewind", "shot",
                   "treasure", "bag", "gate", "standby", "draw", "book",
                   "salvage", "comeback", "choice", "pool",
                   "focus", "discovery", "chance"}
            # 特例 token 展开（与官方语义/现 json 值一致）：
            # bounce 自带魂+1（用户裁定）→ soul+bounce；stock 图标归一 pool
            card.triggers = []
            for _x in (y.lower() for y in _ti):
                if _x == "bounce":
                    card.triggers += ["soul", "bounce"]
                elif _x == "stock":
                    card.triggers.append("pool")
                elif _x in _ok:
                    card.triggers.append(_x)
    card.traits = list(n["traits"])
    card.text = n["text"]
    card.image = n["picture"]
    card.rare = n["rare"]          # 官方罕贵度代码（RR/SR/SP/SSP/CC…）
    card.aliases = []
    _uq = ((card.name or "").replace("「", "").replace("」", "")
           .replace("『", "").replace("』", ""))
    if _uq != (card.name or "") and _uq not in card.aliases:
        card.aliases.append(_uq)   # 去引号别名：命名味词、CX「夢想天生」等向引用匹配
    abilities, backup, _unknown = parse_jp_card(n["text"])
    card.abilities = abilities
    # 静态卡名/特征规则（『すべての領域にあるこのカードは…』）⇒ 见 `_absorb_static_tags`
    _absorb_static_tags(card)
    if backup is not None:
        card.backup = backup
    return card


# ---------------------------------------------------------------- 序列化
def _step_to_dict(st: Step) -> dict:
    d = {"op": st.op, "args": list(st.args),
         "children": [_step_to_dict(c) for c in st.children]}
    tp = getattr(st, "times_per_turn", 1)
    if tp != 1:
        d["times_per_turn"] = tp
    if getattr(st, "tpt_mode", "trigger") != "trigger":
        d["tpt_mode"] = st.tpt_mode
    if getattr(st, "unlimited", False):
        d["unlimited"] = True
    # [JP376] 跨回合期限（`_until_opp_ttl`）是**运行时语义**：json 若不落它，卡池 load
    #   （**不 reparse**）拿到的产物就没有期限 ⇒ 被授予的能力永久生效 —— 解析侧的 ttl 修复
    #   在实战里等于没修（`_fix_stale_json.py` 只回写本函数产出的结构）。
    #   与 `_dict_to_step` 成对，键名一致。
    _ttl = getattr(st, "_until_opp_ttl", 0)
    if _ttl:
        d["_until_opp_ttl"] = _ttl
    ac = getattr(st, "act_cost", None)
    if ac:
        d["act_cost"] = [_step_to_dict(s) for s in ac]
    return d


def _ability_to_dict(ab: Ability) -> dict:
    d = {"kind": ab.kind, "trigger": ab.trigger,
         "cost": [_step_to_dict(s) for s in ab.cost],
         "body": [_step_to_dict(s) for s in ab.body],
         "text": ab.text, "tags": list(ab.tags),
         "memory_only": ab.memory_only}
    if ab.requirement is not None:
        d["requirement"] = _step_to_dict(ab.requirement)
    if getattr(ab, "times_per_turn", 1) != 1:
        d["times_per_turn"] = ab.times_per_turn
    if getattr(ab, "tpt_mode", "trigger") != "trigger":
        d["tpt_mode"] = ab.tpt_mode
    if getattr(ab, "unlimited", False):
        d["unlimited"] = True
    if getattr(ab, "play_condition", None):
        d["play_condition"] = ab.play_condition
    if getattr(ab, "condition_args", None):
        d["condition_args"] = list(ab.condition_args)
    return d


# ---------------------------------------------------------------------------
# 样式级近似句式注册表（解析完备性标注扩展）
# 每条 (正则, 原因)：能力原文命中 → assess_completeness 标「样式级近似」。
# 来源：_completeness_audit.md 55 条模板经逐条核对判定为 approx/missing 的条目
# （2026-09-02）；正则取自审计清单，命中说明解析产物与官方卡面有实质行为差异
# （条件恒真/忽略、分支简化、对手操作近似为己方等）。文本级匹配（能力段原文），
# 引擎不区分具体命中模板——被标卡可在详情徽标查看原因。
# ---------------------------------------------------------------------------
APPROX_PATTERNS: List[tuple] = [
    (re.compile(r"相手のキャラを2枚選び、それぞれをスタンドして入れ替え(?:る)?(?:、|$)"),
     "对手双卡互换近似为对手卡与其控室交换（语义不同）"),
    (re.compile(r"そのカードのトリガーアイコンが([a-z]+)なら、あなたはコストを払ってよい。そうしたら、あなたは自分のクロックを1枚選び、手札に戻し、自分の山札の上から1枚"),
     "触发图标 treasure 条件忽略（任意CX都触发）"),
    (re.compile(r"あなたの、《([^》]+)》か《([^》]+)》のキャラ1枚につき、このカードのパワーを([+-]?\d+)"),
     "「己方《A》か《B》1枚につき」计数排除自身——官方含自身"),
    (re.compile(r"あなたは自分の([赤青黄緑])のキャラの『[^』]*』で始まる【自】を1つ選び、.+?。?$"),
     "リプレイ（选取发动他人【自】）无实体"),
]

# 无广播触发词清单：历史核对为空——OnUseResonance（共鳴費用展示成功）、
# OnUseAccel（加速费用支付完成）、OnUseAnyAct（【起】能力使用完成）、
# OnLevelUp（check_level_up 升级）均已补引擎广播点（2026-09-05），保留空集
# 结构以防未来新增未广播触发词时遗漏检查。
_NO_BROADCAST_TRIGGERS = frozenset()



def _struct_semantic_defects(abilities) -> list:
    """结构级语义缺陷（解析产物形状即错，unknown/近似覆盖不到）：
    R1 双/多名 or 条件并入单 token（args 含『」か「』残留）→ 检索永不命中/条件恒假
    R2 絆(Bond) 对象名引号未配平（嵌套引号名提取截断）
    R3 絆段有费用原文（絆／…［費用］）但 PayCost tokens 空 → 免费发动
    R6 抛弃费用语句限 CX（弹符）而条件 token 未含 IsClimax → 语汇近似剥除吞限定
    Ability 对象与 json dict 通用（导入时对象层 / json 回扫 dict 层两用）。"""
    KA = "\u300d\u304b\u300c"
    def _get(ab, name, dft):
        return (ab.get(name, dft) if isinstance(ab, dict)
                else getattr(ab, name, dft))
    def _body(ab):
        return _get(ab, "body", None) or []
    out = []
    try:
        from .effects import PARTIAL_OPS as _PO
    except Exception:
        _PO = frozenset()
    for ab in abilities or []:
        txt = _get(ab, "text", "") or ""
        tags = list(_get(ab, "tags", None) or [])
        # R1：递归扫条件/参数 token
        def scan(steps):
            for st in steps or []:
                if _get(st, "op", "") in _PO:
                    out.append("样式级占位（引擎无动作，%s 未实现）" % _get(st, "op", ""))
                elif _get(st, "op", "") == "AINote":
                    out.append("样式级占位（AINote 注记——该段能力/效果未实现）")
                for t in (_get(st, "args", None) or []):
                    ts = str(t)
                    if KA in ts:
                        out.append("多名称 or 条件残留合并（『」か「』未拆分，检索/条件恒假）: " + ts[:40])
                scan(_get(st, "children", None) or [])
        scan(_body(ab))
        scan(list(_get(ab, "cost", None) or []))
        _rq = _get(ab, "requirement", None)
        if _rq is not None:
            scan([_rq])
        # R2：絆对象名引号配平
        for t in tags:
            ts = str(t)
            if ts.startswith("Bond:"):
                nm = ts[len("Bond:"):]
                if ("\u300c" in nm or "\u300d" in nm) and nm.count("\u300c") != nm.count("\u300d"):
                    out.append("絆对象名引号未配平（嵌套名提取截断）: " + nm[:30])
        # R3：絆段费用原文存在但 PayCost tokens 空
        if any(str(t).startswith("Bond:") for t in tags):
            m3 = re.search(r"絆／.+?\uff3b(.+?)\uff3d", txt)
            if m3 and m3.group(1).strip():
                pay_empty = False
                for st in _body(ab):
                    if _get(st, "op", "") == "PayCost" and not (_get(st, "args", None) or []):
                        pay_empty = True
                        break
                if pay_empty:
                    out.append("絆费用「%s」未解析（免费发动）" % m3.group(1)[:16])
        # R6：弃牌费用语句 CX 限定丢失——原文『…トリガーアイコンがXのCX/クライマックスをN枚…
        # 控え室に置く』限定 CX，对应 Discard 条件须含 IsClimax（或走 SendClimaxTriggerIcon
        # 专 op）——语汇近似剥除吞掉限定即标（TAL/S126-096 全族 71 张教训）
        if re.search(r"トリガーアイコンが[a-z]+の(?:CX|クライマックス)を\d+枚控え室に置(?:く|き)", txt):
            cx_ok = False

            def _r6_scan(steps):
                nonlocal cx_ok
                for st in steps or []:
                    _a = _get(st, "args", None) or []
                    if _get(st, "op", "") == "PayCost" and _a and _a[0] == "Discard":
                        if any("IsClimax" in str(x) for x in _a):
                            cx_ok = True
                    if _get(st, "op", "") == "SendClimaxTriggerIcon":
                        cx_ok = True
                    if not cx_ok:
                        _r6_scan(_get(st, "children", None) or [])

            _r6_scan(_body(ab))
            _r6_scan(list(_get(ab, "cost", None) or []))
            if not cx_ok:
                out.append("弃牌费用 CX 限定丢失（原文限 CX，条件未含 IsClimax）")
    return out

def assess_completeness(abilities, unknown=None) -> List[str]:
    """解析完备性评估：完全解析 = 卡面全部能力段都被解析**且**每条语义都能
    对应引擎执行。以下任一情形 → 返回原因（部分解析）：
    - unknown 非空：存在未解析出的效果段（直接按段列出）
    - 效果树含引擎「样式级无动作」占位 op（effects.PARTIAL_OPS）
    - 能力触发词引擎从不广播（_NO_BROADCAST_TRIGGERS：解析能出结构，但引擎
      无对应事件 → 效果永不触发）
    - 能力有文本但 body 为空（效果段被解析成空，非 Encore/絆/Shift 等标记型能力）
    - 能力文本命中「样式级近似句式」注册表（APPROX_PATTERNS：解析产物与官方
      卡面有实质行为差异——条件恒真/忽略、分支简化、对手操作近似为己方等）
    - 效果树含「授予空壳」：『次の能力を与える/得る』的内层被空模板吞掉
      （GainEffect 无 children 且其后无同层平铺步骤——授予语义丢失）
    - GainAbilityTarget 内层文字二次解析失败/为空（引擎执行时挂不上任何能力）

    返回原因列表（空 = 完全解析：无 unknown、无占位/近似/无广播触发）。
    """
    from .effects import PARTIAL_OPS
    reasons = []
    if unknown:
        reasons.append("有 %d 段未解析" % len(unknown))

    def _tree_has_empty_gain_effect(steps) -> bool:
        """树中是否存在空壳 GainEffect（授予容器无任何内层步骤）——真正的占位；
        动作 op（CantAttack/GrantCantReverse 等即使无 args 无 children）不是空壳。"""
        for _st in steps:
            if getattr(_st, "op", "") == "GainEffect" \
                    and not (getattr(_st, "children", None) or []):
                return True
            if _tree_has_empty_gain_effect(getattr(_st, "children", None) or []):
                return True
        return False

    def scan(steps):
        n = len(steps)
        for i, st in enumerate(steps):
            op = getattr(st, "op", "")
            if op in PARTIAL_OPS:
                reasons.append("效果命令 %s 为样式级占位（未实现动作）" % op)
            elif op == "GainEffect" and not (getattr(st, "children", None) or []):
                # 空 GainEffect：其后无同层平铺步骤 = 授予内层被吞（纯文字/空占位）；
                # 有后续平铺步骤 = 语义在平铺步骤（如 L11171 GA16-068 平铺族）→ 不算
                if i == n - 1:
                    reasons.append("能力授予内层为空（『…』能力未解析/引擎无实现）")
            elif op == "GainAbilityTarget" and len(getattr(st, "args", None) or []) > 1:
                # 运行时二次解析验证：None 或空壳（内层被空模板吞）→ 文字占位（部分）；
                # 解析出实质 → 引擎 GainAbilityTarget 执行时二次解析挂载（完全），
                # 但内层若含 PARTIAL_OPS 占位 op → 递归 scan 由通用规则标出
                from .jp_effect import _parse_gain_ability as _pga
                inner = " ".join(st.args[1:])
                try:
                    _ga = _pga(inner)
                except Exception:
                    _ga = None
                if _ga is None or _tree_has_empty_gain_effect(_ga):
                    reasons.append("授予内层『%s…』未能解析为可执行效果" % inner[:14])
                else:
                    scan(_ga)
            scan(getattr(st, "children", None) or [])

    for ab in abilities or []:
        scan(getattr(ab, "body", None) or [])
        scan(getattr(ab, "cost", None) or [])
        body = getattr(ab, "body", None) or []
        text = getattr(ab, "text", "") or ""
        trig = getattr(ab, "trigger", "") or ""
        tags = getattr(ab, "tags", None) or []
        # [NIK-81] 官方恶搞卡/版本注记占位（tags 含 joke）：机制不可实现，显式标注。
        # 必须早于下面的 markerish 判定——否则「非空 tags + 空 body」会被当作
        # 标记型能力（再演/絆/助太刀那种正常结构）而显示为「完全解析」，
        # 等于把未实现伪装成已实现。
        if "joke" in tags:
            reasons.append("官方恶搞卡/版本注记（机制不可实现，已占位）")
            continue
        # 触发词引擎无广播（| 组合逐词查基础词；Name/TriggerIcons 等后缀剥离）
        if trig:
            base = trig.split(" ")[0]
            for t in base.split("|"):
                if t in _NO_BROADCAST_TRIGGERS:
                    reasons.append("触发「%s」引擎无对应事件广播（效果不触发）" % t)
        # 标记型能力（再演/换装/絆/助太刀等）body 为空是正常结构
        markerish = bool(tags) or trig.startswith("Encore") or trig.startswith("Shift") \
            or trig.startswith("Bond") or trig.startswith("Backup")
        # CX 触发图标效果说明（standby/soul 等）由触发机制处理，body 空正常
        icon_note = bool(re.search(r"\[\[[a-z]+\.gif\]\]の効果|トリガーした時、あなたは", text))
        if not body and text.strip() and not markerish and not icon_note:
            reasons.append("能力「%s…」未解析出动作" % text.strip()[:24])
        # 样式级近似句式（审计逐条核对后的注册表；命中说明产物与卡面有实质差异）
        for rx, why in APPROX_PATTERNS:
            try:
                if rx.search(text):
                    reasons.append("样式级近似：" + why)
            except Exception:
                continue
    # 结构级语义缺陷（R1-R3/R6 注册表：解析产物形状即错）
    reasons += _struct_semantic_defects(abilities)
    # 去重保序
    seen, out = set(), []
    for r in reasons:
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out


def card_to_dict(card: Card) -> dict:
    return {"card_id": card.card_id, "name": card.name,
            "card_type": card.card_type, "color": card.color,
            "level": card.level, "cost": card.cost, "power": card.power,
            "soul": card.soul, "triggers": list(card.triggers),
            "traits": list(card.traits), "text": card.text,
            "image": card.image, "rare": card.rare or "",
            "backup": card.backup,
            "completeness": card.completeness,
            "abilities": [_ability_to_dict(a) for a in card.abilities]}


def _dict_to_step(d: dict) -> Step:
    st = Step(d.get("op", ""), list(d.get("args", [])),
              [_dict_to_step(c) for c in d.get("children", [])])
    tp = d.get("times_per_turn")
    if tp:
        st.times_per_turn = int(tp)
    if d.get("tpt_mode"):
        st.tpt_mode = d["tpt_mode"]
    if d.get("unlimited"):
        st.unlimited = True
    ac = d.get("act_cost")
    if ac:
        st.act_cost = [_dict_to_step(s) for s in ac]
    # [JP376] 与 `_step_to_dict` 成对：把跨回合期限从 json 恢复回 Step（否则实战丢失）
    _ttl = d.get("_until_opp_ttl")
    if _ttl:
        st._until_opp_ttl = int(_ttl)
    return st


def _dict_to_ability(d: dict) -> Ability:
    ab = Ability(d.get("kind", "auto"), d.get("trigger", ""))
    ab.cost = [_dict_to_step(s) for s in d.get("cost", [])]
    ab.body = [_dict_to_step(s) for s in d.get("body", [])]
    ab.text = d.get("text", "")
    ab.tags = list(d.get("tags", []))
    ab.memory_only = bool(d.get("memory_only", False))
    req = d.get("requirement")
    if req:
        ab.requirement = _dict_to_step(req)
    tp = d.get("times_per_turn")
    if tp:
        ab.times_per_turn = int(tp)
    if d.get("tpt_mode"):
        ab.tpt_mode = d["tpt_mode"]
    if d.get("unlimited"):
        ab.unlimited = True
    pc = d.get("play_condition")
    if pc:
        ab.play_condition = pc
    ca = d.get("condition_args")
    if ca:
        ab.condition_args = list(ca)
    return ab


def _dict_to_card(d: dict) -> Card:
    card = Card()
    for k in ("card_id", "name", "card_type", "color", "level", "cost",
              "power", "soul", "text", "image", "rare", "backup", "completeness"):
        setattr(card, k, d.get(k))
    card.triggers = list(d.get("triggers", []))
    if not card.triggers and card.card_type == "climax":
        # 数据缺失兜底（同 card_from_item）：仅高潮卡从文本补触发图标
        _ti = re.findall(r"\[\[([A-Za-z]+)\.gif\]\]", d.get("text", "") or "")
        if _ti:
            _ok = {"soul", "doublesoul", "return", "wind", "lonewind", "shot",
                   "treasure", "bag", "gate", "standby", "draw", "book",
                   "salvage", "comeback", "choice", "pool",
                   "focus", "discovery", "chance"}
            # 特例 token 展开（与官方语义/现 json 值一致）：
            # bounce 自带魂+1（用户裁定）→ soul+bounce；stock 图标归一 pool
            card.triggers = []
            for _x in (y.lower() for y in _ti):
                if _x == "bounce":
                    card.triggers += ["soul", "bounce"]
                elif _x == "stock":
                    card.triggers.append("pool")
                elif _x in _ok:
                    card.triggers.append(_x)
    card.traits = list(d.get("traits", []))
    card.aliases = []
    _uq = ((card.name or "").replace("「", "").replace("」", "")
           .replace("『", "").replace("』", ""))
    if _uq != (card.name or "") and _uq not in card.aliases:
        card.aliases.append(_uq)   # 去引号别名：命名味词、CX「夢想天生」等向引用匹配
    card.abilities = [_dict_to_ability(a) for a in d.get("abilities", [])]
    # [JP265] 缓存路径必须与官网导入路径（`card_from_item`）一致地吸收静态卡名/特征规则：
    #   `card_to_dict` **不序列化 aliases**，`json.traits` 又是导入时的快照 ⇒
    #   不重建就会静默丢失（全池实测：7 张丢 `CardNameAs` 别名、21 张丢 `TraitAs` 特征）。
    _absorb_static_tags(card)
    return card


# ---------------------------------------------------------------- 导入
def import_expansion(exp_id: int, out_dir: Optional[str] = None,
                     progress=None, items: Optional[list] = None) -> dict:
    """抓取并导入一个系列到 jp_data/{exp_id}.json，返回统计。

    progress(text) 可选回调：抓取/解析进度文本。

    [R487] `items`：**已经是 `jp_fetch` item 形态**的数据（由调用方抓取），传了就
    跳过 `fetch_cards(exp_id)`。这是为 **WSR**（`ws/wsr_fetch.py`）接入准备的：
    两个官网的取数方式完全不同（WS 是 JSON API，WSR 只能 HTML 解析），但 **item 形态
    与后续的 `normalize_item` / `card_from_item` / `parse_jp_card` / 落盘完全一致**
    ⇒ 只需把「抓」这一步换掉，整条链原样复用（用户口径：效果解析器可直接用）。
    """
    out_dir = out_dir or _JP_DATA_DIR
    os.makedirs(out_dir, exist_ok=True)
    if items is None:
        if progress:
            progress(f"系列{exp_id}：正在从官网抓取…")
        items = fetch_cards(exp_id)
    cards: List[Card] = []
    stats = {"total": 0, "with_text": 0, "full": 0, "partial": 0,
             "failed": 0, "backup": 0, "unknown_segs": 0,
             "partial_impl": 0}
    unknown_rows = []
    total = len(items)
    for i, raw in enumerate(items):
        if progress and total and i % 10 == 0:
            progress(f"系列{exp_id}：解析卡牌 {i}/{total}")
        n = normalize_item(raw)
        stats["total"] += 1
        card = card_from_item(raw)
        if not n["text"]:
            cards.append(card)
            continue
        stats["with_text"] += 1
        abilities, backup, unknown = parse_jp_card(n["text"])
        card.abilities = abilities
        # 完备性评估：unknown=0 不代表效果完整——样式级占位/空 body/无广播触发/未解析段
        # 均标「部分实现」（完全解析 = 每条语义都对应引擎执行）
        card.completeness = "; ".join(assess_completeness(abilities, unknown))
        if card.completeness:
            stats["partial_impl"] += 1
        if backup is not None:
            card.backup = backup
            stats["backup"] += 1
        if not unknown:
            stats["full"] += 1
        elif abilities:
            stats["partial"] += 1
        else:
            stats["failed"] += 1
        stats["unknown_segs"] += len(unknown)
        for seg in unknown:
            unknown_rows.append({"number": n["number"], "name": n["name"],
                                 "seg": seg})
        cards.append(card)
    path = os.path.join(out_dir, f"{exp_id}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump([card_to_dict(c) for c in cards], f, ensure_ascii=False)
    unk_path = os.path.join(out_dir, f"{exp_id}.unknown.jsonl")
    with open(unk_path, "w", encoding="utf-8") as f:
        for row in unknown_rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    stats["path"] = path
    stats["unknown_path"] = unk_path
    return stats


def _jp_cards_signature() -> str:
    """jp 卡池缓存签名：系列 json 文件集 (mtime,size) + card/jp_import 代码版本。
    任一 json 内容变化或相关代码改动都会使缓存失效重建。"""
    import hashlib as _hs
    h = _hs.sha1()
    try:
        import ws
        # 解析期输入都要计入签名：`jp_effect` / `jp_cluster` 是日文文本→步骤的翻译层，
        # 漏掉它们会出现「改了翻译器但缓存还喂旧产物」的静默错配（CSM/S96-095 的费用
        # 算子修复就卡在这里，见 WORK_STATUS 里记过的同一个坑）。
        for _mod in ("card", "jp_import", "jp_effect", "jp_cluster"):
            try:
                p = os.path.join(os.path.dirname(ws.__file__), _mod + ".py")
                h.update(str(os.path.getmtime(p)).encode())
            except Exception:
                pass
    except Exception:
        pass
    try:
        for fn in sorted(os.listdir(_JP_DATA_DIR)):
            if not fn.endswith(".json") or not fn[:-5].isdigit():
                continue
            try:
                st = os.stat(os.path.join(_JP_DATA_DIR, fn))
            except Exception:
                continue
            h.update(fn.encode())
            h.update(str(st.st_size).encode())
            h.update(str(st.st_mtime_ns).encode())
    except Exception:
        pass
    return h.hexdigest()


_JP_CARDS_CACHE = os.path.join(_JP_DATA_DIR, ".jp_cards.pkl")


def load_jp_cards(progress=None) -> Dict[str, Card]:
    """读回 jp_data/ 下所有已导入日文卡：{card_id: Card}。
    只读纯数字命名的系列文件（{eid}.json），跳过 series_prefix_map.json 等辅助文件。
    带 pickle 缓存（.jp_cards.pkl）：签名=json 文件集 (mtime,size)+代码版本，命中
    直接读缓存（跳过每次启动 106 个 json 全量解析——启动提速主要收益）；
    源/代码变化自动重建，失败回退全量解析不阻塞。
    progress: 可选回调 (已完成文件数, 文件总数) —— 供启动进度条显示（缓存命中时不调用）。"""
    import pickle as _pk
    sig = _jp_cards_signature()
    if os.path.isfile(_JP_CARDS_CACHE):
        try:
            with open(_JP_CARDS_CACHE, "rb") as fh:
                blob = _pk.load(fh)
            if (isinstance(blob, dict) and blob.get("sig") == sig
                    and isinstance(blob.get("cards"), dict) and blob["cards"]):
                print(f"[卡池] 读取 jp 解析缓存 {len(blob['cards'])} 张"
                      "（源未变，跳过 json 解析）", flush=True)
                return blob["cards"]
        except Exception:
            pass
    cards: Dict[str, Card] = {}
    if not os.path.isdir(_JP_DATA_DIR):
        return cards
    _files = [fn for fn in sorted(os.listdir(_JP_DATA_DIR))
              if fn.endswith(".json") and fn[:-5].isdigit()]
    for _idx, fn in enumerate(_files, 1):
        if progress is not None:
            try:
                progress(_idx, len(_files))
            except Exception:
                pass
        base = fn[:-5]
        try:
            with open(os.path.join(_JP_DATA_DIR, fn), encoding="utf-8") as f:
                data = json.load(f)
            for d in data:
                try:
                    cards[d["card_id"]] = _dict_to_card(d)
                except Exception:
                    continue
        except Exception:
            continue
    if cards:
        try:
            with open(_JP_CARDS_CACHE, "wb") as fh:
                _pk.dump({"sig": sig, "cards": cards}, fh, protocol=4)
            print(f"[卡池] jp 解析缓存已写入 {len(cards)} 张（下次启动直接读取）", flush=True)
        except Exception:
            pass
    return cards


def _norm_pic_name(pic: str) -> str:
    """规范化卡图文件名：剥稀有度后缀（rz_s132_001s.png → rz_s132_001.png），
    使 img_index 的 stem→cid 转换可用。"""
    base = os.path.basename(pic)
    stem, ext = os.path.splitext(base)
    m = re.search(r"^(.+?)(\d+)([a-z]+)$", stem)
    if m:
        stem = m.group(1) + m.group(2)
    return stem + ext


def download_images(exp_id: int, out_dir: Optional[str] = None,
                    pause: float = 0.15, progress=None) -> int:
    """下载一个系列的卡图到 jp_img/（保留 ws-tcg 相对路径与原文件名，
    含稀有度后缀（001s/001sp 等）——img_index 的 stem→card_id 可精确还原）。
    progress(text) 可选回调：下载进度文本。"""
    out_dir = out_dir or _JP_IMG_ROOT
    os.makedirs(out_dir, exist_ok=True)
    items = fetch_cards(exp_id)
    n = 0
    total = len(items)
    for i, raw in enumerate(items):
        pic = (raw.get("picture") or "").strip()
        if not pic:
            continue
        # 保留原文件名（含稀有度后缀）：dest = jp_img/<相对路径>/<原名>
        dest = os.path.join(out_dir, pic.replace("/", os.sep))
        if os.path.exists(dest):
            continue
        if progress:
            progress(f"系列{exp_id}：下载卡图 {n}/{total}")
        url = card_image_url(pic)
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30, context=_CTX) as r:
                data = r.read()
            with open(dest, "wb") as f:
                f.write(data)
            n += 1
        except Exception:
            continue
        time.sleep(pause)
    return n


# ---------------------------------------------------------------- 并行导入（解析+下载）
def _download_one(pic: str, out_dir: str) -> bool:
    """下载单张卡图（线程池 worker）：保留原文件名，已存在跳过。
    网络波动/超时失败自动重试 2 次（退避 0.5s/1s），减少"部分卡图缺失"。"""
    if not pic:
        return False
    dest = os.path.join(out_dir, pic.replace("/", os.sep))
    if os.path.exists(dest):
        return True   # 已存在视为成功（缺失统计 = images_total - downloaded 准确）
    url = card_image_url(pic)
    for attempt in range(3):
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            # 走 jp_fetch 的 keep-alive 连接池（每线程一条长连接，避免每张图
            # 都重新 TCP+TLS 握手——官网线路握手慢时卡图下载提速明显）
            from .jp_fetch import _http_get as _fetch_get
            data = _fetch_get(url)
            if not data:
                raise ValueError("empty image data")
            with open(dest, "wb") as f:
                f.write(data)
            return True
        except Exception:
            if attempt >= 2:
                return False
            time.sleep(0.5 + attempt * 0.5)
    return False


def import_expansion_fast(exp_id: int, out_dir: Optional[str] = None,
                          img_dir: Optional[str] = None,
                          progress=None, img_progress=None,
                          workers: int = 10, items: Optional[List[dict]] = None) -> dict:
    """抓取一个系列 → 解析卡数据（主线程）与下载卡图（线程池并发）同时进行，
    只抓取一次官网数据。返回 stats（含 downloaded 下载张数）。
    progress(text) 解析进度；img_progress(done, total) 图片下载进度。
    items 可传调用方已抓取的原始 item 列表（避免重复抓官网）。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    out_dir = out_dir or _JP_DATA_DIR
    img_dir = img_dir or _JP_IMG_ROOT
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(img_dir, exist_ok=True)
    if items is None:
        if progress:
            progress(f"系列{exp_id}：正在从官网抓取…")
        items = fetch_cards(exp_id)
    cards: List[Card] = []
    stats = {"total": 0, "with_text": 0, "full": 0, "partial": 0,
             "failed": 0, "backup": 0, "unknown_segs": 0,
             "downloaded": 0, "images_total": 0, "partial_impl": 0}
    unknown_rows = []
    total = len(items)
    img_total = sum(1 for r in items if (r.get("picture") or "").strip())
    stats["images_total"] = img_total
    done_img = 0
    # 线程池并发下载；主线程同步解析；另起线程收集下载进度（实时回调）
    with ThreadPoolExecutor(max_workers=workers) as ex:
        fut_to_pic = {}
        for raw in items:
            pic = (raw.get("picture") or "").strip()
            if pic:
                fut = ex.submit(_download_one, pic, img_dir)
                fut_to_pic[fut] = pic

        def _collect():
            nonlocal done_img
            last_report = 0
            for fut in as_completed(fut_to_pic):
                try:
                    if fut.result():
                        stats["downloaded"] += 1
                except Exception:
                    pass
                done_img += 1
                # 节流进度回调（每 5 张或全部完成才汇报），避免高频 root.after
                # 堆积导致 GUI 主线程事件循环卡顿
                if img_progress and img_total:
                    if done_img == img_total or done_img - last_report >= 5:
                        last_report = done_img
                        img_progress(done_img, img_total)

        import threading as _th
        collector = _th.Thread(target=_collect, daemon=True)
        collector.start()
        # 解析卡数据（与下载并行）
        for i, raw in enumerate(items):
            if progress and total and i % 10 == 0:
                progress(f"系列{exp_id}：解析卡牌 {i}/{total}")
            n = normalize_item(raw)
            stats["total"] += 1
            card = card_from_item(raw)
            if not n["text"]:
                cards.append(card)
                continue
            stats["with_text"] += 1
            abilities, backup, unknown = parse_jp_card(n["text"])
            card.abilities = abilities
            # 完备性评估：与全量重生成路径一致（下载/更新新系列即标注「部分实现」；
            # 含未解析段与无广播触发）
            card.completeness = "; ".join(assess_completeness(abilities, unknown))
            if card.completeness:
                stats["partial_impl"] += 1
            if backup is not None:
                card.backup = backup
                stats["backup"] += 1
            if not unknown:
                stats["full"] += 1
            elif abilities:
                stats["partial"] += 1
            else:
                stats["failed"] += 1
            stats["unknown_segs"] += len(unknown)
            for seg in unknown:
                unknown_rows.append({"number": n["number"], "name": n["name"],
                                     "seg": seg})
            cards.append(card)
        collector.join()
    path = os.path.join(out_dir, f"{exp_id}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump([card_to_dict(c) for c in cards], f, ensure_ascii=False)
    unk_path = os.path.join(out_dir, f"{exp_id}.unknown.jsonl")
    with open(unk_path, "w", encoding="utf-8") as f:
        for row in unknown_rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    stats["path"] = path
    stats["unknown_path"] = unk_path
    return stats


def _load_pr_numbers() -> set:
    """官网 PR 名单的卡号集合（`pr_cards.json`，项目根）。

    名单含 BOX 封入特典等**无 -P 编号**的真 PR 卡（如 `AB/W11-106`）⇒ PR 判定 =
    `-P<数字>` 编号 ∪ 名单命中。文件缺失时返回空集（退化为只认 -P 编号）。"""
    fp = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "pr_cards.json")
    try:
        with open(fp, encoding="utf-8") as f:
            data = json.load(f)
        return {str(r.get("card_number") or "").strip()
                for r in (data.get("items") or []) if r.get("card_number")}
    except Exception:
        return set()


def import_pr_series(title_number: str, out_dir: Optional[str] = None,
                     img_dir: Optional[str] = None, progress=None,
                     img_progress=None, workers: int = 10,
                     pr_numbers: Optional[set] = None,
                     items: Optional[List[dict]] = None,
                     backup: bool = True) -> dict:
    """[NIK-80] 只抓**某系列**的 PR 卡，按卡盒**合并**写入 `jp_data/{eid}.json`。

    与 `import_expansion_fast`（整盒抓取并覆盖写盘）的区别：
      · 数据源 = `searchJson?title_number=<番号>`（该系列全部卡，PR 混在其中）；
      · 只保留 PR 卡（`-P<数字>` 或官网 PR 名单命中）⇒ 整盒 4042 张降为单系列
        几十~几百张（BD 539 / CSM 4）；
      · 按 item 的 `expansion`（PR 卡盒 11/12/13）**合并**落盘：读出现有文件，按
        `card_id` 更新/追加，保留文件中其它系列的卡；改动前首次备份；重复抓幂等。

    `items` 可传调用方已抓取的原始 item（免二次抓官网，亦便于离线测试）。
    返回 stats：total（系列卡数）/pr（命中 PR）/boxes{eid:{cards,added,updated}}/
    full/partial/failed/unknown_segs/downloaded/images_total/paths 等。
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    out_dir = out_dir or _JP_DATA_DIR
    img_dir = img_dir or _JP_IMG_ROOT
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(img_dir, exist_ok=True)
    pr_nums = pr_numbers if pr_numbers is not None else _load_pr_numbers()
    stats = {"title": title_number, "total": 0, "pr": 0, "full": 0, "partial": 0,
             "failed": 0, "unknown_segs": 0, "downloaded": 0, "images_total": 0,
             "partial_impl": 0, "boxes": {}, "paths": [], "unknown_paths": []}
    if items is None:
        if progress:
            progress(f"{title_number}：正在从官网抓取系列数据…")
        items = fetch_cards_by_title(
            title_number,
            progress=(lambda pg, pc: progress(f"{title_number}：抓取数据 第 {pg}/{pc} 页…"))
            if progress else None)
    stats["total"] = len(items)
    sel = []
    for raw in items:
        num = str(raw.get("card_number") or "").strip()
        if num and (re.search(r"-P\d", num) or num in pr_nums):
            sel.append(raw)
    stats["pr"] = len(sel)
    if not sel:
        return stats
    # 卡图并发下载（只下命中卡；无 picture 直接跳过）
    pics = [(r.get("picture") or "").strip() for r in sel]
    img_total = sum(1 for p in pics if p)
    stats["images_total"] = img_total
    if img_total:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(_download_one, p, img_dir) for p in pics if p]
            done = 0
            for fut in as_completed(futs):
                try:
                    if fut.result():
                        stats["downloaded"] += 1
                except Exception:
                    pass
                done += 1
                if img_progress and (done == img_total or done % 5 == 0):
                    img_progress(done, img_total)
    # 解析 + 分盒合并落盘
    by_box: Dict[int, List[dict]] = {}
    for raw in sel:
        try:
            eid = int(raw.get("expansion"))
        except Exception:
            eid = 0
        by_box.setdefault(eid, []).append(raw)
    unk_all: Dict[int, List[dict]] = {}
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for eid, rows in sorted(by_box.items()):
        cards = []
        unk_rows: List[dict] = []
        for i, raw in enumerate(rows):
            if progress and len(rows) > 20 and i % 10 == 0:
                progress(f"{title_number}：解析 PR 卡 {i}/{len(rows)}")
            n = normalize_item(raw)
            card = card_from_item(raw)
            txt = n.get("text") or ""
            if txt:
                abilities, backup, unknown = parse_jp_card(txt)
                card.abilities = abilities
                card.completeness = "; ".join(assess_completeness(abilities, unknown))
                if card.completeness:
                    stats["partial_impl"] += 1
                if backup is not None:
                    card.backup = backup
                if not unknown:
                    stats["full"] += 1
                elif abilities:
                    stats["partial"] += 1
                else:
                    stats["failed"] += 1
                stats["unknown_segs"] += len(unknown)
                for seg in unknown:
                    unk_rows.append({"number": n["number"], "name": n["name"],
                                     "seg": seg})
            cards.append(card)
        path = os.path.join(out_dir, f"{eid}.json")
        merged: Dict[str, dict] = {}
        order: List[str] = []
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as f:
                    for cd in json.load(f):
                        cid = cd.get("card_id")
                        if cid:
                            merged[cid] = cd
                            order.append(cid)
            except Exception:
                merged, order = {}, []
            if backup:
                try:  # 首次改动前备份（不覆盖既有备份）
                    bak_dir = os.path.join(root, "backups",
                                           time.strftime("%Y%m%d") + "_pr_series", "jp_data")
                    os.makedirs(bak_dir, exist_ok=True)
                    dst = os.path.join(bak_dir, "%d.json" % eid)
                    if not os.path.exists(dst):
                        import shutil as _sh
                        _sh.copy2(path, dst)
                except Exception:
                    pass
        added = updated = 0
        for card in cards:
            cd = card_to_dict(card)
            cid = cd.get("card_id")
            if cid in merged:
                merged[cid] = cd
                updated += 1
            else:
                merged[cid] = cd
                order.append(cid)
                added += 1
        with open(path, "w", encoding="utf-8") as f:
            json.dump([merged[c] for c in order], f, ensure_ascii=False)
        stats["boxes"][str(eid)] = {"cards": len(cards), "added": added,
                                    "updated": updated, "path": path}
        stats["paths"].append(path)
        unk_all[eid] = unk_rows
    for eid, unk_rows in unk_all.items():
        up = os.path.join(out_dir, f"{eid}.unknown.jsonl")
        with open(up, "a", encoding="utf-8") as f:
            for row in unk_rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        stats["unknown_paths"].append(up)
    return stats
