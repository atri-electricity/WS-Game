# -*- coding: utf-8 -*-
"""AI 策略配置（AIProfile）：绑定卡组，为每种卡设置操作优先级，
并记录 0-3 级 / 各阶段 / 战斗步骤的策略文本、固定 combo、推牌策略。
数据以标准 txt（INI 风格）保存/导入，方便手工阅读与编辑。"""
from __future__ import annotations
import os
import copy
from typing import Dict, List, Optional, Set

# 卡操作优先级键（取值 0-100，默认 50 = 中性）
PRIORITY_KEYS: List[str] = ["play", "attack", "keep", "back", "front", "center",
                            "act", "clock", "encore"]
PRIORITY_LABELS = {
    "play": "出牌", "attack": "攻击", "keep": "保留", "back": "后排",
    "front": "放置前排", "center": "前列中央",
    "act": "起效果", "clock": "时计", "encore": "再演",
}
# 等级策略（0-3 级）
LEVEL_KEYS: List[str] = ["0", "1", "2", "3"]
# 阶段策略（不含竖立阶段）
PHASE_KEYS: List[str] = ["draw", "clock", "main", "climax", "attack", "encore", "end"]
PHASE_LABELS = {
    "draw": "抽牌", "clock": "时钟", "main": "主要",
    "climax": "高潮", "attack": "攻击", "encore": "再演", "end": "结束",
}
# 战斗步骤策略
BATTLE_KEYS: List[str] = ["declaration", "trigger", "counter", "damage", "battle", "order"]
BATTLE_LABELS = {
    "declaration": "攻击宣言", "trigger": "触发检查", "counter": "反击",
    "damage": "伤害", "battle": "战斗解决", "order": "攻击顺序",
}

from . import app_path
from .ai_params import (PARAMS, ParamSet, SC_CLOCK, SC_GLOBAL, canonical_phase,
                        params_for_scope, scope_of_section)
from .ai_rules import CardRule, RuleSet, make_rule

_PROFILE_DIR = app_path("ai_profiles")


def profile_dir() -> str:
    d = os.path.abspath(_PROFILE_DIR)
    os.makedirs(d, exist_ok=True)
    return d


class AIProfile:
    """一份 AI 策略配置。combos 保存为卡名（读入时由调用方解析为卡 ID）。"""

    def __init__(self, name: str = "AI-1", deck_name: str = ""):
        self.name = name
        self.deck_name = deck_name
        self.inherit = ""                  # [meta] inherit：基座 profile 名（分层策略）
        self.card_prios: Dict[str, Dict[str, int]] = {}   # cid -> {key: 0-100}
        self.level_strategy: Dict[str, str] = {}          # "0".."3" -> 文本
        self.phase_strategy: Dict[str, str] = {}          # PHASE_KEYS -> 文本
        self.battle_strategy: Dict[str, str] = {}         # BATTLE_KEYS -> 文本
        self.combos: List[List[str]] = []                 # [[卡名...], ...]（卡名，可读）
        self.clock_strategy: str = ""                     # 推牌（时钟放置）策略
        # Combo 操作录制：每个组合的操作序列 [[{"action":..., ...}, ...], ...]
        self.combo_ops: List[List[dict]] = []
        # 等效组合来源：combo_sources[j] = i 表示组合 j 等效于组合 i（复用其操作逻辑）
        self.combo_sources: List[Optional[int]] = []
        # 组合录制/编辑时的下拉条件（lv/phase/op 显示文本），切换组合或加载配置时恢复
        self.combo_conds: List[Optional[dict]] = []
        # 组合稳定显示编号（创建时分配、删除不重排；新建复用最小空缺编号）
        self.combo_nums: List[int] = []
        # 策略卡牌优先级排列：策略 key（"level0".."level3" / "phase<k>" /
        # "battle<k>" / "op<操作>"）-> {cid: 优先级 0-100}
        self.strategy_cards: Dict[str, Dict[str, int]] = {}
        # 策略默认优先级（未加入策略的卡视为相同，可统一调整）
        self.strategy_default: Dict[str, int] = {}
        # Combo 操作录制：每个组合的操作序列 [[{"action":..., ...}, ...], ...]
        self.combo_ops: List[List[dict]] = []
        # 可执行策略参数：把 [level x]/[phase x]/[battle x]/[clock] 段的策略
        # 真正接进引擎（数值参数行 + 策略文本里可解析的表达）
        self.params = ParamSet()
        # 通用卡规则：按卡属性（而非卡 ID）设置优先级，让基础层能沉淀卡组无关的常识；
        # 逐卡 ID 的 card_prios 优先于规则层。
        self.rules = RuleSet()
        self._rule_cache: Dict[str, Dict[str, int]] = {}

    # ---------------------------------------------------------------- txt
    def _params_txt(self, scope: str) -> List[str]:
        """该作用域内要写进 txt 的参数行（按参数表顺序，输出稳定）。"""
        d = self.params.raw(scope)
        if not d:
            return []
        out = []
        for name in params_for_scope(scope):
            if name in d:
                out.append("%s = %s" % (name, _fmt_num(d[name])))
        for name in sorted(d):
            if name not in PARAMS:
                out.append("%s = %s" % (name, _fmt_num(d[name])))
        return out

    def rule_prio(self, card, key: str) -> Optional[int]:
        """通用卡规则给出的优先级（无命中返回 None）。

        按卡缓存——规则要对每张卡求值一次，而 _prio 每局会被调用很多次。
        """
        if not self.rules:
            return None
        cid = getattr(card, "card_id", "") or id(card)
        d = self._rule_cache.get(cid)
        if d is None:
            try:
                d = self.rules.prio_for(card)
            except Exception:
                d = {}
            self._rule_cache[cid] = d
        return d.get(key)

    def to_txt(self) -> str:
        lines = ["# 黑白双翼 AI 策略配置", "# 格式：段标题 + key = value；卡优先级见 [card <卡ID>] 段",
                 "# 优先级 0-100（50 = 默认中性）", ""]
        lines.append("[meta]")
        lines.append(f"name = {self.name}")
        lines.append(f"deck = {self.deck_name}")
        if self.inherit:
            lines.append(f"inherit = {self.inherit}")
        lines.extend(self._params_txt(SC_GLOBAL))
        lines.append("")
        for _r in self.rules.rules:
            lines.append(f"[rule {_r.name}]")
            lines.append("when = " + ", ".join("%s%s%s" % c for c in _r.conds))
            lines.append("set = " + ", ".join("%s:%d" % (k, v)
                                               for k, v in _r.sets.items()))
            lines.append("")
        for cid in sorted(self.card_prios):
            d = self.card_prios[cid]
            if not d:
                continue
            lines.append(f"[card {cid}]")
            for k in PRIORITY_KEYS:
                if k in d:
                    lines.append(f"{k} = {d[k]}")
            lines.append("")
        lv_keys = list(LEVEL_KEYS)
        for k in self.level_strategy:
            if k not in lv_keys:
                lv_keys.append(k)   # 等级0 回合条件细分（0_first / 0_second）
        for lv in lv_keys:
            t = self.level_strategy.get(lv, "").strip()
            sc = self.strategy_cards.get(f"level{lv}")
            pp = self._params_txt(scope_of_section("level " + lv))
            if t or sc or pp:
                lines.append(f"[level {lv}]")
                if sc:
                    lines.append("cards = " + "、".join(
                        f"{cid}:{v}" for cid, v in sc.items()))
                if t:
                    lines.append(f"strategy = {t}")
                lines.extend(pp)
                lines.append("")
        for k in PHASE_KEYS:
            t = self.phase_strategy.get(k, "").strip()
            sc = self.strategy_cards.get(f"phase{k}")
            pp = self._params_txt(scope_of_section("phase " + k)) \
                if canonical_phase(k) == k else []
            if t or sc or pp:
                lines.append(f"[phase {k}]")
                if sc:
                    lines.append("cards = " + "、".join(
                        f"{cid}:{v}" for cid, v in sc.items()))
                if t:
                    lines.append(f"strategy = {t}")
                lines.extend(pp)
                lines.append("")
        for k in BATTLE_KEYS:
            t = self.battle_strategy.get(k, "").strip()
            sc = self.strategy_cards.get(f"battle_{k}")
            pp = self._params_txt(scope_of_section("battle " + k))
            if t or sc or pp:
                lines.append(f"[battle {k}]")
                if sc:
                    lines.append("cards = " + "、".join(
                        f"{cid}:{v}" for cid, v in sc.items()))
                if t:
                    lines.append(f"strategy = {t}")
                lines.extend(pp)
                lines.append("")
        # 组合按索引保存（空组合也写，避免加载后列表前移导致状态错位）
        for i, combo in enumerate(self.combos):
            lines.append(f"[combo {i}]")
            lines.append("cards = " + "、".join(combo))
        if self.combos:
            lines.append("")
        # 等效组合来源
        for i, src in enumerate(self.combo_sources):
            if src is not None:
                lines.append(f"[combo_source {i}]")
                lines.append(f"source = {src}")
        if any(s is not None for s in self.combo_sources):
            lines.append("")
        # 每策略默认优先级
        for key, v in sorted(self.strategy_default.items()):
            lines.append(f"[default {key}]")
            lines.append(f"prio = {v}")
        if self.strategy_default:
            lines.append("")
        # combo 操作录制
        for i, ops in enumerate(self.combo_ops):
            if not ops:
                continue
            lines.append(f"[combo_ops {i}]")
            for op in ops:
                lines.append("step = " + str(op))
        if self.combo_ops:
            lines.append("")
        # 组合稳定编号（删除不重排，新建复用最小空缺）
        for i, num in enumerate(self.combo_nums):
            if num:
                lines.append(f"[combo_num {i}]")
                lines.append(f"num = {num}")
        if self.combo_nums:
            lines.append("")
        # 组合记录/编辑时的下拉条件（等级/阶段/操作类型显示文本）
        for i, cond in enumerate(self.combo_conds):
            if not cond:
                continue
            lines.append(f"[combo_cond {i}]")
            lines.append(f"lv = {cond.get('lv', '0')}")
            lines.append(f"phase = {cond.get('phase', '整级通用')}")
            lines.append(f"op = {cond.get('op', '通用')}")
        if any(self.combo_conds):
            lines.append("")
        # [clock] 与 [phase clock] 归一到同一作用域，参数只在 [phase clock] 段输出一次
        if self.clock_strategy.strip():
            lines.append("[clock]")
            lines.append(f"strategy = {self.clock_strategy.strip()}")
            lines.append("")
        return "\n".join(lines)

    @classmethod
    def from_txt(cls, text: str) -> "AIProfile":
        p = cls()
        rule_pending: Dict[str, Dict[str, str]] = {}
        section = ""
        cur_card: Optional[str] = None
        cur_combo: Optional[List[str]] = None
        for raw in text.splitlines():
            ln = raw.strip()
            if not ln or ln.startswith("#"):
                continue
            if ln.startswith("[") and ln.endswith("]"):
                section = ln[1:-1].strip()
                if section.startswith("card "):
                    cur_card = section[len("card "):].strip()
                    p.card_prios.setdefault(cur_card, {})
                else:
                    cur_card = None
                if section == "combo":
                    cur_combo = []
                else:
                    cur_combo = None
                continue
            if "=" not in ln:
                continue
            key, _, val = ln.partition("=")
            key, val = key.strip(), val.strip()
            # ---- 可执行参数：key 在参数表里就直接生效（段名决定作用域）
            if key in PARAMS:
                p.params.set(scope_of_section(section), key, val)
                continue
            # ---- 策略文本里的可执行表达（「手牌保留 2 张」-> keep_hand=2）
            if key == "strategy":
                p.params.absorb_text(scope_of_section(section), val)
            if section == "meta":
                if key == "name":
                    p.name = val
                elif key == "deck":
                    p.deck_name = val
                elif key == "inherit":
                    p.inherit = val
            elif section.startswith("card ") and cur_card:
                if key in PRIORITY_KEYS and val.lstrip("-").isdigit():
                    p.card_prios[cur_card][key] = max(0, min(100, int(val)))
            elif section.startswith("level "):
                lv = section[len("level "):].strip()
                if key == "strategy":
                    p.level_strategy[lv] = val
                elif key == "cards":
                    p.strategy_cards[f"level{lv}"] = _parse_card_prios(val)
            elif section.startswith("phase "):
                k = section[len("phase "):].strip()
                if key == "strategy":
                    p.phase_strategy[k] = val
                elif key == "cards":
                    p.strategy_cards[f"phase{k}"] = _parse_card_prios(val)
            elif section.startswith("battle "):
                k = section[len("battle "):].strip()
                if key == "strategy":
                    p.battle_strategy[k] = val
                elif key == "cards":
                    p.strategy_cards[f"battle_{k}"] = _parse_card_prios(val)
            elif (section == "combo" or section.startswith("combo ")) and key == "cards":
                parts = [c.strip() for c in val.replace("+", "、").replace("，", "、")
                         .replace(",", "、").split("、") if c.strip()]
                if section == "combo":
                    # 旧格式：无索引，按顺序追加
                    p.combos.append(parts)
                else:
                    # 新格式：带索引，空组合（cards 为空）也按索引补齐
                    ci = int(section[len("combo "):].strip())
                    while len(p.combos) <= ci:
                        p.combos.append([])
                    p.combos[ci] = parts
            elif section.startswith("combo_source ") and key == "source":
                ci = int(section[len("combo_source "):].strip())
                while len(p.combo_sources) <= ci:
                    p.combo_sources.append(None)
                if val.lstrip("-").isdigit():
                    p.combo_sources[ci] = int(val)
            elif section.startswith("default ") and key == "prio":
                dk = section[len("default "):].strip()
                if val.lstrip("-").isdigit():
                    p.strategy_default[dk] = max(0, min(100, int(val)))
            elif section.startswith("combo_ops ") and key == "step":
                ci = int(section[len("combo_ops "):].strip())
                while len(p.combo_ops) <= ci:
                    p.combo_ops.append([])
                try:
                    p.combo_ops[ci].append(eval(val))
                except Exception:
                    pass
            elif section.startswith("combo_num ") and key == "num":
                ci = int(section[len("combo_num "):].strip())
                while len(p.combo_nums) <= ci:
                    p.combo_nums.append(0)
                if val.lstrip("-").isdigit():
                    p.combo_nums[ci] = int(val)
            elif section.startswith("combo_cond ") and key in ("lv", "phase", "op"):
                ci = int(section[len("combo_cond "):].strip())
                while len(p.combo_conds) <= ci:
                    p.combo_conds.append(None)
                if p.combo_conds[ci] is None:
                    p.combo_conds[ci] = {}
                p.combo_conds[ci][key] = val
            elif section == "clock" and key == "strategy":
                p.clock_strategy = val
            elif section.startswith("rule "):
                # 通用卡规则：[rule <名>] + when = 条件 / set = 优先级
                rule_pending.setdefault(section[len("rule "):].strip(), {})[key] = val
        # 通用卡规则：按出现顺序构造（后面的覆盖前面的）
        for _rname, _d in rule_pending.items():
            _r = make_rule(_rname, _d.get("when", ""),
                           _d.get("set", "") or _d.get("prio", ""))
            if _r is not None:
                p.rules.rules.append(_r)
        # 清理空段
        p.card_prios = {c: d for c, d in p.card_prios.items() if d}
        p.strategy_cards = {k: d for k, d in p.strategy_cards.items() if d}
        # 兜底：组合编号缺失（旧格式）时按顺序分配
        if len(p.combo_nums) < len(p.combos):
            used = set(n for n in p.combo_nums if n)
            nxt = 1
            for i in range(len(p.combos)):
                if i >= len(p.combo_nums):
                    while nxt in used:
                        nxt += 1
                    p.combo_nums.append(nxt)
                    used.add(nxt)
                    nxt += 1
        return p


def _fmt_num(v) -> str:
    """参数值格式化：整数不带小数点。"""
    try:
        f = float(v)
    except Exception:
        return str(v)
    return str(int(f)) if f == int(f) else ("%.2f" % f).rstrip("0").rstrip(".")


def _parse_card_prios(val: str) -> Dict[str, int]:
    """解析 "CID:100、CID2:80" → {cid: 优先级}。"""
    out: Dict[str, int] = {}
    for part in val.replace("，", "、").replace(",", "、").split("、"):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            cid, _, prio = part.partition(":")
            try:
                out[cid.strip()] = max(0, min(100, int(prio.strip())))
            except Exception:
                out[cid.strip()] = 50
        else:
            out[part] = 50
    return out


# ---------------------------------------------------------------- io
def merge_profile(child: "AIProfile", parent: "AIProfile") -> "AIProfile":
    """profile 继承：把 parent 当基底、child 当覆盖，展平成一个新 profile。

    分层约定：
      _base.txt         卡组无关的运行逻辑（通用常识 + 全局参数）
      <卡组>_<版本>.txt  只写这套卡组的差异（卡优先级 / 特化参数 / 文本）
    """
    out = AIProfile(name=child.name, deck_name=child.deck_name or parent.deck_name)
    # 展平后的 profile 是一份「完整快照」，不再声明 inherit：
    # 否则保存出去再载入会重复继承（规则这类列表型内容会成倍累积）。
    out.inherit = ""

    out.card_prios = {c: dict(d) for c, d in parent.card_prios.items()}
    for cid, kv in child.card_prios.items():
        out.card_prios.setdefault(cid, {}).update(kv)

    out.strategy_cards = {k: dict(d) for k, d in parent.strategy_cards.items()}
    for k, kv in child.strategy_cards.items():
        out.strategy_cards.setdefault(k, {}).update(kv)

    out.strategy_default = dict(parent.strategy_default)
    out.strategy_default.update(child.strategy_default)

    out.params = parent.params.copy()
    for sc, kv in child.params.data.items():
        for k, v in kv.items():
            out.params.set(sc, k, v)

    for fld in ("level_strategy", "phase_strategy", "battle_strategy"):
        merged = dict(getattr(parent, fld))
        merged.update({k: v for k, v in getattr(child, fld).items() if v})
        setattr(out, fld, merged)
    out.clock_strategy = child.clock_strategy or parent.clock_strategy

    # combo 是卡组特有的：子层有就用子层，否则继承基座
    if child.combos:
        out.combos = copy.deepcopy(child.combos)
        out.combo_ops = copy.deepcopy(child.combo_ops)
        out.combo_sources = list(child.combo_sources)
        out.combo_nums = list(child.combo_nums)
        out.combo_conds = copy.deepcopy(child.combo_conds)
    else:
        out.combos = copy.deepcopy(parent.combos)
        out.combo_ops = copy.deepcopy(parent.combo_ops)
        out.combo_sources = list(parent.combo_sources)
        out.combo_nums = list(parent.combo_nums)
        out.combo_conds = copy.deepcopy(parent.combo_conds)
    # 通用卡规则：父在前、子在后（子层覆盖父层，与其它字段一致）
    out.rules = parent.rules.copy()
    out.rules.extend(child.rules)
    return out


def _load_with_inherit(cls, path: str, _depth: int = 0) -> "AIProfile":
    """载入 profile；若 [meta] inherit 指向基座，先载入基座再叠加本文件。"""
    with open(path, "r", encoding="utf-8") as f:
        p = cls.from_txt(f.read())
    inc = (getattr(p, "inherit", "") or "").strip()
    if inc and _depth < 8:
        base_path = inc if os.path.isabs(inc) else os.path.join(
            profile_dir(), inc if inc.endswith(".txt") else inc + ".txt")
        if os.path.exists(base_path):
            p = merge_profile(p, _load_with_inherit(cls, base_path, _depth + 1))
            # 展平后不再保留 inherit：否则把这份 profile 存出去、下次再载入时
            # 会重复继承一次基座——规则是列表，会成倍累积。
        else:
            p._inherit_missing = inc
    return p


def _save_profile_method(self, path: Optional[str] = None) -> str:
    path = path or os.path.join(profile_dir(), f"{self.name}.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(self.to_txt())
    return path


AIProfile.save = _save_profile_method
AIProfile.load = classmethod(_load_with_inherit)


def _combo_ids_method(self, cards: dict) -> List[Set[str]]:
    """把 combo 卡名解析为卡 ID 集合（同名取第一张）。"""
    out = []
    for combo in self.combos:
        ids = set()
        for nm in combo:
            hit = None
            for cid, card in cards.items():
                if getattr(card, "name", "") == nm:
                    hit = cid
                    break
            if hit:
                ids.add(hit)
        if ids:
            out.append(ids)
    return out


AIProfile.combo_ids = _combo_ids_method


def _materialize_ops_method(self, idx: int, cards: dict) -> List[dict]:
    """取组合 idx 的操作序列；若是等效组合（combo_sources[j]=i），
    按卡牌位置映射把模板操作中的卡替换为等效卡（复用相同逻辑）。"""
    if idx < 0 or idx >= len(self.combos):
        return []
    src = self.combo_sources[idx] if idx < len(self.combo_sources) else None
    if src is None:
        if idx < len(self.combo_ops):
            return list(self.combo_ops[idx])
        return []
    base = self.materialize_ops(src, cards)
    mapping = {}
    tpl = self.combos[src]
    eqv = self.combos[idx]
    for a, b in zip(tpl, eqv):
        if a and b and a != b:
            mapping[a] = b
    name_to_id = {}
    if cards:
        for cid, card in cards.items():
            name_to_id.setdefault(getattr(card, "name", ""), cid)
    ops = []
    for op in base:
        o = dict(op)
        cid = o.get("card")
        if cid and cards:
            nm = None
            card = cards.get(cid)
            if card is not None:
                nm = getattr(card, "name", "")
            if nm and nm in mapping:
                o["card"] = name_to_id.get(mapping[nm], cid)
        ops.append(o)
    return ops


AIProfile.materialize_ops = _materialize_ops_method


def list_profiles() -> List[str]:
    """已保存的配置文件列表（不含扩展名）。"""
    d = profile_dir()
    try:
        return sorted(f[:-4] for f in os.listdir(d) if f.endswith(".txt"))
    except OSError:
        return []
