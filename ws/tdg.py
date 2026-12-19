# -*- coding: utf-8 -*-
"""TDG（Target-Descriptor Grammar）语义解析 —— 区域泛化版。

覆盖区域（同构语序「の《X》のキャラ/カードをN枚(まで)?選び」）：
  自分の/あなたの × {控え室|手札|クロック置場|レベル置場|思い出置場}
  相手の × 同上（opponent 前缀区）
动作词典：回手 / 加手 / 置库存 / 控え室に置く(弃) / 思い出にする
山札（見て检索）与舞台（直接选）语序不同，留后续波次。
"""
import re

_COLOR = {"赤": "R", "青": "B", "黄": "Y", "緑": "G", "綠": "G"}
_ZONE_JA = {"控え室": "waitingroom", "手札": "hand", "クロック置場": "clock",
            "レベル置場": "level", "思い出置場": "memory"}


def _count_any():
    """数量组解析辅助：好きな枚数/枚まで → any（玩家自选任意张）。"""
    return {"n": "any", "mode": "any"}

# 头部：区域词本身（不消费后续 の/を/に）
_HEAD_RX = re.compile(r"(自分の|あなたの|相手の)(控え室|手札|クロック置場|レベル置場|思い出置場)")


def _zone_of(owner_ja, zone_ja):
    z = _ZONE_JA[zone_ja]
    if owner_ja == "相手の":
        return "opponent" + z
    return z


def _parse_target_mods(rest):
    """目标修饰链（同前）。"""
    m = re.match(r"(?:([赤青黄緑綠])か)?《([^》]+)》(?:か《([^》]+)》)?(?:か《([^》]+)》)?", rest)
    if m:
        spec0 = {"color": _COLOR.get(m.group(1)),
                 "traits": [x for x in (m.group(2), m.group(3), m.group(4)) if x],
                 "names": []}
        r2 = rest[m.end():]
        # 混合池：《X》かカード名に「A」(か「B」…)を含むキャラ（BD 音楽+明日香 等）
        m3 = re.match(r"^かカード名に(「([^」]+)」(?:か「([^」]+)」)*)を含むキャラ", r2)
        if m3:
            spec0["name_contains"] = re.findall(r'「([^」]+)」', m3.group(1))
            return spec0, r2[m3.end():]
        m2 = re.match(r"のキャラか「([^」]+)」", r2)
        if m2:
            spec0["names"] = [m2.group(1)]
            return spec0, r2[m2.end():]
        return spec0, r2
    m = re.match(r"《([^》]+)》のキャラか「([^」]+)」", rest)
    if m:
        return {"color": None, "traits": [m.group(1)], "names": [m.group(2)]}, rest[m.end():]
    for nnames in (5, 4, 3, 2, 1):
        names = "か「([^」]+)」" * (nnames - 1)
        m = re.match(r"カード名に「([^」]+)」" + names + r"を含むキャラ", rest)
        if m:
            return {"color": None, "traits": [], "names": [],
                    "name_contains": [x for x in m.groups() if x]}, rest[m.end():]
    m = re.match(r"トリガーアイコンに([a-z]+)がある", rest)
    if m:
        return {"color": None, "traits": [], "names": [],
                "trigger_icon": m.group(1)}, rest[m.end():]
    m = re.match(r"トリガーアイコンが([a-z]+)の", rest)
    if m:
        return {"color": None, "traits": [], "names": [],
                "trigger_icon": m.group(1)}, rest[m.end():]
    m = re.match(r"(?:([赤青黄緑綠])か)?「([^」]+)」か「([^」]+)」か「([^」]+)」", rest)
    if m:
        return {"color": _COLOR.get(m.group(1)),
                "traits": [], "names": [m.group(2), m.group(3), m.group(4)]}, rest[m.end():]
    m = re.match(r"(?:([赤青黄緑綠])か)?「([^」]+)」か「([^」]+)」", rest)
    if m:
        return {"color": _COLOR.get(m.group(1)),
                "traits": [], "names": [m.group(2), m.group(3)]}, rest[m.end():]
    m = re.match(r"「([^」]+)」", rest)
    if m:
        return {"color": None, "traits": [], "names": [m.group(1)]}, rest[m.end():]
    m = re.match(r"([赤青黄緑綠])", rest)
    if m:
        return {"color": _COLOR.get(m.group(1)), "traits": [], "names": []}, rest[m.end():]
    return {"color": None, "traits": [], "names": []}, rest


def _parse_lvl(rest):
    m = re.match(r"(?:レベル(Ｘ|\d+)以下(?:の)?)?(?:レベル(Ｘ|\d+)以上(?:の)?)?", rest)
    if m and (m.group(1) or m.group(2)):
        return (m.group(1), m.group(2)), rest[m.end():]
    return (None, None), rest


def parse_target(rest: str):
    """泛化区域目标解析：'自分の手札の…のキャラを<N>枚(まで)?選び' 等。
    返回 (spec, after) 或 (None, None)。"""
    head = _HEAD_RX.match(rest)
    if not head:
        return None, None
    zone = _zone_of(head.group(1), head.group(2))
    r = rest[head.end():]
    # 語序分流前：連鎖選（黄のキャラを1枚までと赤のキャラを1枚までと…選び）与 好きな枚数
    mc = re.match(
        r"の、?(?:([赤青黄緑綠])のキャラを(\d+)枚までと)+([赤青黄緑綠])のキャラを(\d+)枚まで選び", r)
    if mc:
        pairs = re.findall(r"([赤青黄緑綠])のキャラを(\d+)枚まで", r[:mc.end()])
        return {"zone": zone, "owner": "opp" if zone.startswith("opponent") else "my",
                "chain": [{"color": _COLOR.get(c), "n": n} for c, n in pairs],
                "ctype": "character"}, r[mc.end():]
    mf = re.match(r"の、?(?:キャラ|カード)を好きな枚数選び", r)
    if mf:
        return {"zone": zone, "owner": "opp" if zone.startswith("opponent") else "my",
                "ctype": "any", "color": None, "traits": [], "names": [],
                "name_contains": [], "trigger_icon": None,
                "level_lte": None, "level_gte": None,
                "count": _count_any()}, r[mf.end():]
    # 语序分流：区域+「を」=无修饰直接选（Any）；区域+「の」=修饰链检索；
    # 区域+「に…がある/がN枚以上」=条件句（非句式）
    if re.match(r"を", r):
        m = re.match(r"を(?:(\d+|Ｘ)枚まで|(\d+|Ｘ)枚|1枚)選び", r)
        if not m:
            return None, None
        spec = {"zone": zone, "owner": "opp" if zone.startswith("opponent") else "my",
                "ctype": "any", "color": None, "traits": [], "names": [],
                "name_contains": [], "trigger_icon": None,
                "level_lte": None, "level_gte": None}
        if m.group(1):
            spec["count"] = {"n": m.group(1), "mode": "up_to"}
        elif m.group(2):
            spec["count"] = {"n": m.group(2), "mode": "exact"}
        else:
            spec["count"] = {"n": "1", "mode": "up_to"}
        return spec, r[m.end():]
    r = re.sub(r"^の、?", "", r)
    r = re.sub(r"^、", "", r)
    if not r or r.startswith(("に", "が")):
        return None, None
    (lvl_lte, lvl_gte), r = _parse_lvl(r)
    mod, r = _parse_target_mods(r)
    r = re.sub(r"^、", "", r)
    if lvl_lte is None and lvl_gte is None:
        (lvl_lte, lvl_gte), r2 = _parse_lvl(r)
        if lvl_lte is not None or lvl_gte is not None:
            r = re.sub(r"^、", "", r2)
    # 类型/数量
    if mod["names"] or mod.get("name_contains"):
        m = re.match(r"を(?:(\d+|Ｘ)枚まで|(\d+|Ｘ)枚|1枚)選び", r)
        ctype = None
    else:
        # 无修饰直接「をN枚選び」（自分の手札を1枚選び 等 → Any 全类型）
        m0 = re.match(r"を(?:(\d+|Ｘ)枚まで|(\d+|Ｘ)枚|1枚)選び", r)
        if m0:
            m = m0
            ctype = "any"
        else:
            m2 = re.match(r"キャラか「([^」]+)」を(?:(\d+|Ｘ)枚まで|(\d+|Ｘ)枚|1枚)選び", r)
            if m2:
                cnt = {"n": m2.group(2) or m2.group(3) or "1",
                       "mode": "up_to" if m2.group(2) else ("exact" if m2.group(3) else "up_to")}
                return {"zone": zone, "owner": "opp" if zone.startswith("opponent") else "my",
                        "ctype": "character", "color": mod["color"], "traits": mod["traits"],
                        "names": [m2.group(1)], "name_contains": [],
                        "trigger_icon": None, "level_lte": lvl_lte, "level_gte": lvl_gte,
                        "count": cnt}, r[m2.end():]
            m = re.match(r"(?:の)?(キャラ|カード|クライマックス|CX|イベント)を"
                         r"(?:(\d+|Ｘ)枚まで|(\d+|Ｘ)枚|1枚)選び", r)
            ctype = m.group(1) if m else None
    if not m:
        return None, None
    if ctype == "any":
        n_up, n_ex = m.group(1), m.group(2)
    else:
        n_up = m.group(1) if (mod["names"] or mod.get("name_contains")) else m.group(2)
        n_ex = m.group(2) if (mod["names"] or mod.get("name_contains")) else m.group(3)
    spec = {"zone": zone, "owner": "opp" if zone.startswith("opponent") else "my",
            "ctype": ctype, "color": mod["color"], "traits": mod["traits"],
            "names": mod["names"], "name_contains": mod.get("name_contains", []),
            "trigger_icon": mod.get("trigger_icon"),
            "level_lte": lvl_lte, "level_gte": lvl_gte}
    if n_up:
        spec["count"] = {"n": n_up, "mode": "up_to"}
    elif n_ex:
        spec["count"] = {"n": n_ex, "mode": "exact"}
    else:
        spec["count"] = {"n": "1", "mode": "up_to"}
    return spec, r[m.end():]


def _cond_of(spec):
    parts = []
    if spec["color"]:
        parts.append("IsColor " + spec["color"])
    if spec["traits"]:
        parts.append("HasTrait " + "|".join(spec["traits"]))
    if spec["names"]:
        parts.append(" || ".join("NameEquals " + n for n in spec["names"]))
    if spec.get("name_contains"):
        parts.append(" || ".join("NameContains " + n for n in spec["name_contains"]))
    if spec.get("trigger_icon"):
        parts.append("TriggerIcon " + spec["trigger_icon"])
    if spec.get("ctype") in ("climax", "CX"):
        parts.append("IsClimax")
    return " || ".join(parts) if parts else "Any"


# ---------------------------------------------------------------- L3: 动作
_ACTIONS = (
    (re.compile(r"手札に戻(?:す|してよい|し)"), ("move", "Hand")),
    (re.compile(r"手札に加える"), ("move", "Hand")),
    (re.compile(r"ストック置場に好きな順番で置(?:く|いてよい|き)"), ("move", "Stock")),
    (re.compile(r"ストック置場に置(?:く|いてよい|き)"), ("move", "Stock")),
    (re.compile(r"控え室に置(?:く|いてよい|き)"), ("move", "WaitingRoom")),
    (re.compile(r"思い出にする"), ("move", "Memory")),
)


def match_action(after: str):
    for rx, act in _ACTIONS:
        m = rx.search(after)
        if m:
            return act, after[m.end():]
    return None, None


def build_steps(spec, action):
    zone = spec["zone"]
    dest = "Hand" if action[1] in ("Hand",) else action[1]
    if spec.get("chain"):
        steps = []
        for item in spec["chain"]:
            steps.append(("SearchLocationForTargets",
                          [zone, "0", item["n"], "IsColor " + item["color"]]))
            steps.append(("ChooseCardsFromTargets", ["0", item["n"], "Any"]))
        steps.append(("MoveCard", [dest]))
        return steps
    n = spec["count"]["n"]
    if spec["count"]["mode"] == "any" or n in ("Ｘ", "X"):
        nmin, nmax = "0", "999"
    elif spec["count"]["mode"] == "up_to":
        nmin, nmax = "0", n
    else:
        nmin = nmax = n
    lvl_conds = []
    if spec["level_lte"]:
        lvl_conds.append("Compare ThatCardsLevel %s OrLess" % spec["level_lte"])
    if spec["level_gte"]:
        lvl_conds.append("Compare ThatCardsLevel %s OrMore" % spec["level_gte"])
    steps = []
    if lvl_conds:
        steps.append(("SearchLocationForTargets",
                      [zone, nmin, nmax, " && ".join(lvl_conds)]))
        steps.append(("ChooseCardsFromTargets", [nmin, nmax, _cond_of(spec)]))
    else:
        steps.append(("SearchLocationForTargets", [zone, nmin, nmax, _cond_of(spec)]))
    steps.append(("MoveCard", [dest]))
    return steps


def try_parse(rest: str):
    r = _parse_full(rest)
    return r[0] if r else None


def try_parse_c(rest: str):
    """返回 (steps, consumed_len) 或 None（供 core 兜底挂接）。"""
    return _parse_full(rest)


# ---------------------------------------------------------------- 舞台 buff 族（第二波）
def parse_stage_buff(rest: str):
    """(他の)?自分の<mods>キャラを1枚選び、そのターン中、パワー/ソウル/レベル+N。
    返回 (spec, after) 或 (None, None)。"""
    m = re.match(r"(他の)?自分の、?", rest)
    if not m:
        return None, None
    other = bool(m.group(1))
    r = rest[m.end():]
    # 修饰（色か特徴/名）——特徴须以のキャラ结尾形式，这里目标=キャラ
    mod, r = _parse_target_mods(r)
    if mod["names"] or mod.get("name_contains"):
        # 「自分の《X》のキャラ」/「自分の「名」を」形态由 mods 处理；舞台目标是キャラ
        pass
    r = re.sub(r"^、", "", r)
    m = re.match(r"(?:の)?キャラを1枚選び、そのターン中、", r)
    if not m:
        return None, None
    r2 = r[m.end():]
    spec = {"owner": "my", "other": other, "color": mod["color"],
            "traits": mod["traits"], "names": mod["names"],
            "name_contains": mod.get("name_contains", [])}
    # buff 动作：パワーを+N(し、ソウルを+M)?；或 レベルを+Nし、パワーを+M（BD W47-011 等）
    m = re.match(r"パワーを([+-]?\d+)", r2)
    if m:
        spec["power"] = int(m.group(1))
        spec["level"] = None
        r3 = r2[m.end():]
        spec["soul"] = None
        m2 = re.match(r"し、ソウルを([+-]?\d+)", r3)
        if m2:
            spec["soul"] = int(m2.group(1))
            r3 = r3[m2.end():]
        return spec, r3
    m = re.match(r"レベルを([+-]?\d+)し、パワーを([+-]?\d+)", r2)
    if m:
        spec["power"] = int(m.group(2))
        spec["level"] = int(m.group(1))
        spec["soul"] = None
        return spec, r2[m.end():]
    return None, None


def parse_stage_rest_move(rest: str):
    """(他の)?自分の<mods>キャラを1枚選び、【レスト】し、後列のキャラのいない枠に動かす
    （BD W47-007 等：目标横置并移到后排空位）。返回 (spec, after) 或 (None, None)。"""
    m = re.match(r"(他の)?自分の、?", rest)
    if not m:
        return None, None
    other = bool(m.group(1))
    r = rest[m.end():]
    mod, r = _parse_target_mods(r)
    r = re.sub(r"^、", "", r)
    m = re.match(r"(?:の)?キャラを1枚選び、(?:【レスト】|レスト)し、後列のキャラのいない枠に動かす", r)
    if not m:
        return None, None
    spec = {"owner": "my", "other": other, "color": mod["color"],
            "traits": mod["traits"], "names": mod["names"],
            "name_contains": mod.get("name_contains", [])}
    return spec, r[m.end():]


def build_stage_buff(spec):
    steps = [("TargetCharacters", [])]
    if spec["other"]:
        steps.append(("NarrowTargets", ["Other"]))
    cond = _cond_of(spec)
    if cond != "Any":
        steps.append(("NarrowTargets", [cond]))
    steps.append(("ChooseCharacterFromTargets", []))
    steps.append(("GainPower", [str(spec["power"])]))
    if spec.get("level") is not None:
        steps.append(("GainLevel", [str(spec["level"])]))
    if spec.get("soul") is not None:
        steps.append(("GainSoul", [str(spec["soul"])]))
    return steps


def build_stage_rest_move(spec):
    steps = [("TargetCharacters", [])]
    if spec["other"]:
        steps.append(("NarrowTargets", ["Other"]))
    cond = _cond_of(spec)
    if cond != "Any":
        steps.append(("NarrowTargets", [cond]))
    steps.append(("ChooseCharacterFromTargets", []))
    steps.append(("RestTarget", []))
    steps.append(("MoveToEmptyBack", []))
    return steps


# ---------------------------------------------------------------- 山札检索族（第二波）
_DECK_ACTIONS = (
    (re.compile(r"選んで相手に見せ、手札に加え、?(?:その山札をシャッフルする|山札をシャッフルする)"),
     ("reveal_to_hand_shuffle",)),
    (re.compile(r"選んで相手に見せ、手札に加え、残りのカードを控え室に置く"),
     ("reveal_to_hand_rest_wr",)),
    (re.compile(r"選んで相手に見せ、手札に加える"), ("reveal_to_hand",)),
    (re.compile(r"選び、手札に加え、残りのカードを控え室に置く"), ("to_hand_rest_wr",)),
    (re.compile(r"選び、手札に加え、残りのカードを山札の上に好きな順番で置く"), ("to_hand_rest_deck",)),
)


def parse_deck_search(rest: str):
    """山札检索两语序：
      a. 自分の山札を見て<mods>をN枚まで選んで相手に見せ、手札に加え、…シャッフル
      b. 自分の山札を上からN枚まで見て、<mods>をN枚まで選び、手札に加え、残り…
    返回 (spec, action, after, head_kind) 或 None。
    """
    ma = re.match(r"自分の山札を見て、?", rest)
    if ma:
        r = rest[ma.end():]
        kind = "all"
    else:
        mb = re.match(r"自分の山札を上から(\d+|Ｘ)枚まで見て、?", rest)
        if not mb:
            return None
        r = rest[mb.end():]
        kind = "top"
    mod, r = _parse_target_mods(r)
    r = re.sub(r"^、", "", r)
    if mod["names"] or mod.get("name_contains"):
        m = re.match(r"を(\d+|Ｘ)枚まで", r)
        n = m.group(1) if m else None
    else:
        m = re.match(r"(?:の)?(キャラ|カード)を(\d+|Ｘ)枚まで", r)
        n = m.group(2) if m else None
    if m is None:
        return None
    r2 = r[m.end():]
    for rx, (act,) in _DECK_ACTIONS:
        mm = rx.match(r2)
        if mm:
            return {"kind": kind, "top": mb.group(1) if kind == "top" else None,
                    "color": mod["color"], "traits": mod["traits"],
                    "names": mod["names"], "n": n}, act, r2[mm.end():]
    return None


def build_deck_search(spec):
    if spec["kind"] == "top":
        steps = [("RevealUpTo", ["Deck", spec["top"]])]
    else:
        steps = [("SearchDeckForTargets", ["All", "0", spec["n"], _cond_of(spec)])]
    # 简化：统一用 检索+回手+（残り控室）近似——full 语序差异较大，先覆盖 a/b 主体
    return steps


def _parse_full(rest: str):
    # 1) 区域检索（原有）
    r = _parse_zone_full(rest)
    if r is not None:
        return r
    # 2) 舞台 buff / レスト+後列移動（動作族）
    spec, after = parse_stage_rest_move(rest)
    if spec is not None:
        return build_stage_rest_move(spec), len(rest) - len(after)
    spec, after = parse_stage_buff(rest)
    if spec is not None:
        return build_stage_buff(spec), len(rest) - len(after)
    # 3) 山札检索（第二波主体：先做 全卡组/翻顶 的 检索+回手+洗/残り 组合）
    d = parse_deck_search(rest)
    if d is not None:
        spec2, act, after = d
        steps = []
        if spec2["kind"] == "all":
            steps.append(("SearchDeckForTargets",
                          ["All", "0", spec2["n"], _cond_of(spec2)]))
        else:
            steps.append(("RevealUpTo", ["Deck", spec2["top"]]))
        if act == "reveal_to_hand_shuffle":
            steps += [("RevealTargets", []), ("MoveCard", ["Hand"]),
                      ("ShuffleDeck", [])]
        elif act == "reveal_to_hand":
            steps += [("RevealTargets", []), ("MoveCard", ["Hand"])]
        elif act == "reveal_to_hand_rest_wr":
            steps += [("RevealTargets", []), ("MoveCard", ["Hand"]),
                      ("PutTheRestIntoTheWaitingRoom", [])]
        elif act == "to_hand_rest_wr":
            steps += [("MoveCard", ["Hand"]),
                      ("PutTheRestIntoTheWaitingRoom", [])]
        else:
            steps += [("MoveCard", ["Hand"]),
                      ("PutTheRestIntoTheWaitingRoom", [])]  # 置顶近似
        return steps, len(rest) - len(after)
    return None


def _parse_zone_full(rest: str):
    spec, after = parse_target(rest)
    if spec is None:
        return None
    after2 = re.sub(r"^、", "", after)
    act, rest_after = match_action(after2)
    if act is None:
        return None
    return build_steps(spec, act), len(rest) - len(rest_after)


# ---------------------------------------------------------------- X 复合管道
_X_DEFS = [
    (re.compile(r"この効果で控え室に置かれたカードのレベルの合計"), lambda m: "SumLevelOfMilled"),
    (re.compile(r"それらのカードのレベルの合計"), lambda m: "SumLevelOfMilled"),
    (re.compile(r"そのカードのレベル"), lambda m: "MilledLastLevel"),
    (re.compile(r"この効果で控え室に置かれた《([^》]+)》のキャラの枚数"),
     lambda m: "MilledTraitCount " + m.group(1)),
    (re.compile(r"この効果で控え室に置かれた、《([^》]+)》か《([^》]+)》のキャラの枚数"),
     lambda m: "MilledTraitCount %s|%s" % (m.group(1), m.group(2))),
    (re.compile(r"それらのカードの《([^》]+)》か《([^》]+)》のキャラの枚数"),
     lambda m: "MilledTraitCount %s|%s" % (m.group(1), m.group(2))),
    (re.compile(r"(?:この効果で控え室に置かれたカード|それらのカード)のトリガーアイコンの([a-z]+)の合計"),
     lambda m: "MilledTriggerIconTotal " + m.group(1)),
    (re.compile(r"(?:この効果で控え室に置かれたカード|それらのカード)のトリガーアイコンに([a-z]+)がないカードの枚数"),
     lambda m: "MilledCountWithoutIcon " + m.group(1)),
]


def parse_x_def(text: str):
    for rx, mk in _X_DEFS:
        m = rx.search(text)
        if m:
            return mk(m)
    return None


def try_parse_chain(rest: str):
    r = _chain_full(rest)
    return r[0] if r else None


def try_parse_chain_c(rest: str):
    """返回 (steps, consumed_len) 或 None（供 core 兜底挂接）。"""
    return _chain_full(rest)


def _chain_full(rest: str):
    """磨N→控室 前置 + [SetXValue] + TDG 检索段 + 动作（X 复合整句式）。"""
    m_pre = re.match(r"自分の山札の上から(\d+)枚を、控え室に置き、", rest)
    if not m_pre:
        return None
    body = rest[m_pre.end():]
    spec, after = parse_target(body)
    if spec is None:
        return None
    after2 = re.sub(r"^、", "", after)
    act, rest_after = match_action(after2)
    if act is None:
        return None
    x_tok = None
    m_x = re.match(r"。?Ｘは(.+?)に等しい。?$", rest_after)
    if m_x:
        x_tok = parse_x_def(m_x.group(1))
        if x_tok is None:
            return None
        rest_after = rest_after[m_x.end():]
    steps = [("Mill", [m_pre.group(1)])]
    if x_tok:
        steps.append(("SetXValue", [x_tok]))
    steps.extend(build_steps(spec, act))
    consumed = len(rest) - len(rest_after)
    return steps, consumed
