"""玩家纠正规则 —— 让弹窗里的 ✅/❌ 真的能改变 AI 的决策（纯标准库）。

用户提问：「现在玩家对推演结果的反馈有意义吗，能不能通过纠正 AI 的某个策略来对 AI
产生正面的影响与重新推演的结果」。原先反馈只追加到 `train_data/ai_feedback.jsonl`，
对 AI 行为与「🔄 再次分析」都没有影响 —— 就是个日志。本模块补上闭环的后两环：

  ① **定位**：反馈不再是"整份计划对/错"，而是"**这个决策**选错了"（动作键见下）；
  ② **存规则**：`train_data/ai_corrections.jsonl`，每条 = 局面指纹 + 被否掉的动作键；
  ③ **生效**：`AIController` 在 `declare_attack` / `do_main_phase` 里查规则——
     局面指纹命中时**跳过被否决的动作**，于是重新推演给出的就是纠正后的计划。

局面指纹刻意"同局面才命中"：`(回合数, 阶段, 我方手牌指纹, 我方场面指纹, 资源)`。
所以「在同一个局面点再来一次」一定命中，而别的局面不会被误伤。

动作键：
  * 攻击 `("attack", 卡号, 攻击方式)`   —— 攻击方式 ∈ frontal / side / direct
  * 出牌 `("play", 卡号, 位置序号)`      —— 位置 0..4
  * 其它 `("act", 卡号, 能力序号)` / `("event", 卡号)`
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Dict, List, Optional, Tuple

ActionKey = Tuple

# 总开关：对战控制台的「🧠 应用玩家纠正」勾选框翻它。关掉后 AI 完全不看纠正规则。
GLOBAL_ENABLED = True


def set_enabled(on: bool) -> bool:
    global GLOBAL_ENABLED
    GLOBAL_ENABLED = bool(on)
    return GLOBAL_ENABLED


def store_path() -> str:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "train_data", "ai_corrections.jsonl")


# ---------------------------------------------------------------------------
# 局面指纹
# ---------------------------------------------------------------------------

def _card_id(ci) -> str:
    return str(getattr(getattr(ci, "card", None), "card_id", "") or "")


def fingerprint(game, player) -> str:
    """同一「决策局面」的指纹：回合数 / 阶段 / 我方手牌 / 我方场面 / 资源。"""
    try:
        hand = sorted(_card_id(c) for c in (getattr(player, "hand", None) or []))
        stage = []
        for pos in sorted((getattr(player, "stage", None) or {}).keys()):
            ci = player.stage.get(pos)
            stage.append("%s:%s:%s" % (pos, _card_id(ci) if ci is not None else "-",
                                       getattr(ci, "state", "") if ci is not None else "-"))
        res = (int(getattr(player, "level_number", 0) or 0),
               len(getattr(player, "clock", None) or []),
               len(getattr(player, "stock", None) or []))
        raw = "|".join([
            str(int(getattr(game, "turn_count", 0) or 0)),
            str(getattr(game, "phase", "") or ""),
            str(getattr(player, "name", "") or ""),
            ",".join(hand),
            ";".join(stage),
            "%d/%d/%d" % res,
        ])
    except Exception:
        raw = "unknown"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# 规则存取
# ---------------------------------------------------------------------------

def load_rules(path: str = "") -> List[dict]:
    p = path or store_path()
    out: List[dict] = []
    try:
        with open(p, encoding="utf-8") as fh:
            for ln in fh:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    rec = json.loads(ln)
                except Exception:
                    continue
                if isinstance(rec, dict) and rec.get("fingerprint") and rec.get("action"):
                    out.append(rec)
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return out


def save_rule(fp: str, action, ctx: Optional[dict] = None, note: str = "",
              preferred=None, preferred_list=None, final_swaps=None,
              veto_list=None) -> str:
    """追加一条纠正规则。

    `action` = 被玩家判定为错误的动作；`preferred` = 玩家指定的正确动作（可空）。
    有 `preferred` 时 AI 会在同一局面**优先执行它**；没有则只是屏蔽错误动作、让 AI 自己改选。

    `preferred_list`：一次纠正里玩家改动的**每一张**（逐条交给 AI 应用）；
    `final_swaps`：玩家最终勾选「要换掉」的**完整清单** `[(卡号, 手牌序号), …]` —— 只用于显示
    （用户要求：规则描述写成「改为换掉 A 与 B」）。

    `veto_list`：**真正要否决**的动作（玩家逐张改动的反向）。新格式里 `action` 只用来记录
    「这次纠正针对 AI 的哪个原决策」（显示用），拿它去否决会把玩家仍想换的卡一起干掉 ——
    所以否决项必须单独给（踩过：AI 原计划换 [2,4]、玩家多勾 0 ⇒ 变成只换 [0,4]）。
    """
    path = store_path()
    rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "fingerprint": fp,
           "action": list(action) if isinstance(action, (list, tuple)) else action,
           "note": note}
    if veto_list:
        rec["veto_list"] = [list(_x) if isinstance(_x, (list, tuple)) else _x
                            for _x in veto_list]
    if preferred:
        rec["preferred"] = list(preferred) if isinstance(preferred, (list, tuple)) else preferred
    if preferred_list:
        rec["preferred_list"] = [list(_x) if isinstance(_x, (list, tuple)) else _x
                                 for _x in preferred_list]
    if final_swaps:
        rec["final_swaps"] = [list(_x) if isinstance(_x, (list, tuple)) else _x
                              for _x in final_swaps]
    if ctx:
        rec["ctx"] = ctx
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return path
    except Exception:
        return ""


def prefer_map(path: str = "") -> Dict[str, list]:
    """{局面指纹: [玩家指定的正确动作…]}——有指定时 AI 优先执行。"""
    out: Dict[str, list] = {}
    for rec in load_rules(path):
        fp = rec.get("fingerprint")
        if not fp:
            continue
        _pl = rec.get("preferred_list")
        if isinstance(_pl, (list, tuple)) and _pl:
            # 一次纠正里改动的每一张（新格式）⇒ 逐条都交给 AI
            for _one in _pl:
                if isinstance(_one, (list, tuple)) and _one:
                    out.setdefault(fp, []).append(tuple(str(x) for x in _one))
            continue
        p = rec.get("preferred")
        if isinstance(p, (list, tuple)) and p:
            out.setdefault(fp, []).append(tuple(str(x) for x in p))
    return out


def save_preference_pair(fp: str, rejected, preferred, state: Optional[dict] = None) -> str:
    """把「错了 A / 该做 B」存成**偏好对**，供以后做偏好学习（本轮不做训练）。"""
    p = os.path.join(os.path.dirname(store_path()), "ai_preferences.jsonl")
    rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "fingerprint": fp,
           "rejected": list(rejected) if isinstance(rejected, (list, tuple)) else rejected,
           "preferred": list(preferred) if isinstance(preferred, (list, tuple)) else preferred}
    if state:
        rec["state"] = state
    try:
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return p
    except Exception:
        return ""


def _vetoes_of(rec: dict) -> list:
    """一条规则里**真正被否决的动作**。

    新格式用 `veto_list`（玩家逐张改动的反向动作）；老格式没有它，才退回 `action`。
    为什么必须分开：新格式的 `action` 只是「这次纠正针对 AI 的哪个原决策」（用于显示），
    拿它去 veto 会把**玩家仍想换的卡**一起干掉（踩过：AI 原计划换 [2,4]、玩家多勾 0，
    结果变成只换 [0,4]，序号 2 被误否决）。
    """
    _v = rec.get("veto_list")
    _items = _v if isinstance(_v, (list, tuple)) and _v else [rec.get("action")]
    out = []
    for _one in _items:
        if isinstance(_one, (list, tuple)) and _one:
            out.append(tuple(str(x) for x in _one))
    return out


def veto_set(fp: str, rules: Optional[List[dict]] = None) -> set:
    """这个局面指纹下，被玩家否决的动作键集合。"""
    out = set()
    for rec in (rules if rules is not None else load_rules()):
        if rec.get("fingerprint") != fp:
            continue
        out.update(_vetoes_of(rec))
    return out


def action_key(kind: str, card_id: str, extra) -> Tuple[str, str, str]:
    return (str(kind), str(card_id), str(extra))


def rules_for_ai(ai) -> Dict[str, set]:
    """给 `AIController` 用的查表：{局面指纹: {被否决的动作键…}}（懒加载 + 可热更新）。"""
    rules = load_rules()
    out: Dict[str, set] = {}
    for rec in rules:
        fp = rec.get("fingerprint")
        if fp:
            out.setdefault(fp, set()).update(_vetoes_of(rec))
    return out


# ---------------------------------------------------------------------------
def delete_rules(indices, path: str = "") -> int:
    """按 `load_rules()` 的序号删除若干条规则（其余**原样保留**），返回实际删除条数。

    用户要求：「对战控制台应该有入口可以查看设置的纠正规则，并选择其中的某一条清除」。
    删除后立即写回文件 ⇒ `AIController` 的 mtime 缓存热更新，下一条决策就不再遵守它。
    """
    p = path or store_path()
    rules = load_rules(p)
    try:
        drop = set(int(i) for i in (indices or []))
    except Exception:
        return 0
    keep = [r for i, r in enumerate(rules) if i not in drop]
    n = len(rules) - len(keep)
    if n <= 0:
        return 0
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            for r in keep:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    except Exception:
        return 0
    return n


def clear_rules(path: str = "") -> bool:
    """删掉整个规则文件（等价于「清空纠正」）。"""
    p = path or store_path()
    try:
        if p and os.path.exists(p):
            os.remove(p)
        return True
    except Exception:
        return False


def _card_txt(cid, name_of=None) -> str:
    """卡号 → `卡名（卡号）`；没有卡名就只给卡号。"""
    c = str(cid or "")
    if not c or c == "-":
        return "-"
    n = ""
    if name_of is not None:
        try:
            n = str(name_of(c) or "")
        except Exception:
            n = ""
    return ("%s（%s）" % (n, c)) if n and n != c else c


def describe_action(action, name_of=None) -> str:
    """把动作键翻译成人话；`name_of(卡号)` 可给出卡名（没有就只显示卡号）。"""
    try:
        a = [str(x) for x in (action or [])]
    except Exception:
        return str(action)
    if not a:
        return "?"

    def _nm(c: str) -> str:
        return _card_txt(c, name_of)

    kind = a[0]
    cid = a[1] if len(a) > 1 else ""
    extra = a[2] if len(a) > 2 else ""
    if kind == "move_none":
        return "不换位"
    if kind == "move":
        # 换位的动作键是 `("move", 起始位置, 目标位置)`
        return "换位：位置 %s → 位置 %s" % (cid, extra)
    if kind == "play_none":
        return "不出人（结束出人阶段）"
    if kind == "play":
        return "出人：%s → 位置 %s" % (_nm(cid), extra)
    if kind == "attack":
        # extra 形如 `frontal@3`（方式 + **场上位置**，同名卡靠位置区分）；旧规则是纯方式
        _at_k, _, _p_k = str(extra).partition("@")
        _way = {"frontal": "正面攻击", "side": "侧面攻击", "direct": "直击"}.get(_at_k, _at_k)
        _tail_k = ("（位置 %s）" % _p_k) if _p_k else ""
        return "攻击：%s%s → %s" % (_nm(cid), _tail_k, _way)
    if kind in ("mulligan_swap", "mulligan_keep"):
        # `extra` 是**手牌序号**（同名卡靠它区分；旧规则是 "-"）
        _verb = "换掉" if kind == "mulligan_swap" else "保留"
        _tail = ("（手牌第 %d 张）" % (int(extra) + 1)) if str(extra).isdigit() else ""
        return "置换：%s %s%s" % (_verb, _nm(cid), _tail)
    if kind == "clock":
        return "时计：放入 %s" % _nm(cid)
    if kind == "act":
        return "发动能力：%s（第 %s 项）" % (_nm(cid), extra)
    if kind == "event":
        return "使用事件：%s" % _nm(cid)
    return "%s：%s %s" % (kind, _nm(cid), extra)


def _same_target(a, b) -> bool:
    """两个动作键是否指向**同一张卡**（置换里的「否决 / 指定」是一件事的两面）。"""
    try:
        if not a or not b or len(a) < 3 or len(b) < 3:
            return False
        if not (str(a[0]).startswith("mulligan") and str(b[0]).startswith("mulligan")):
            return False
        return str(a[1]) == str(b[1]) and str(a[2]) == str(b[2])
    except Exception:
        return False


def rule_summary(rec: dict, idx: Optional[int] = None, name_of=None) -> str:
    """一条规则的人类可读摘要：几号 / 哪个局面点 / 否决了什么 / 指定了什么 / 何时记的。

    置换里对**同一张卡**的「否决 + 指定」是同一次操作的两面 ⇒ 合并成「✏️ 改为：…」，
    不再把同一个卡名写两遍（用户反馈：规则描述写了两次「覚悟の抜刀」）。
    """
    try:
        ctx = rec.get("ctx") or {}
        _lbl = str(ctx.get("label") or "").strip()
        _ph = str(ctx.get("phase") or "").strip()
        _head = _lbl or ("（%s 阶段）" % _ph if _ph else "（未记局面说明）")
        _act = rec.get("action")
        _p = rec.get("preferred")
        _fs = rec.get("final_swaps")
        if isinstance(_fs, (list, tuple)) and _fs:
            # 用户要求的格式：直接写玩家**最终要换掉的那份清单**
            #   「置换：换掉 A　✏️ 改为换掉 A 与 B」
            _pairs = []
            for _x in _fs:
                if isinstance(_x, (list, tuple)) and len(_x) >= 1:
                    _pairs.append((str(_x[0]), str(_x[1]) if len(_x) > 1 else "-"))
            _cnt = {}
            for _cid0, _ix0 in _pairs:
                _cnt[_cid0] = _cnt.get(_cid0, 0) + 1
            _parts = []
            for _cid0, _ix0 in _pairs:
                _t = _card_txt(_cid0, name_of)
                if _cnt.get(_cid0, 0) > 1 and _ix0.isdigit():
                    _t += "（手牌第 %d 张）" % (int(_ix0) + 1)
                _parts.append(_t)
            _txt = "%s%s　✏️ 改为换掉 %s" % (("%d. " % idx) if idx else "", _head,
                                            " 与 ".join(_parts))
        elif isinstance(_p, (list, tuple)) and _p and _same_target(_act, _p):
            # 同一张卡：头部 label 里往往已经写了卡名 ⇒ 这里只补「第几张 → 改成什么」，
            # 让同一个卡名在一行里只出现一次（用户反馈：描述写了两次「覚悟の抜刀」）。
            _cid_k = str(_p[1]) if len(_p) > 1 else ""
            _ix_k = str(_p[2]) if len(_p) > 2 else "-"
            _nm_k = ""
            if name_of is not None:
                try:
                    _nm_k = str(name_of(_cid_k) or "")
                except Exception:
                    _nm_k = ""
            _verb_to = "换掉" if str(_p[0]).endswith("swap") else "保留"
            _ix_txt = ("手牌第 %d 张" % (int(_ix_k) + 1)) if _ix_k.isdigit() else ""
            _nm_only = _nm_k or _cid_k
            _base_txt = ""
            # 旧格式（没有 final_swaps）里「新勾上一张」的规则：label 就是 AI 原计划的清单
            # ⇒ 把它和这张并起来，写成用户要的「改为换掉 A 与 B」。
            if _verb_to == "换掉" and _head.startswith("置换：换掉 "):
                _items = [x.strip() for x in _head[len("置换：换掉 "):].split("、")
                          if x.strip() and x.strip() != "全部保留"]
                if _nm_only and _nm_only not in _items:
                    _items.append(_nm_only)
                if len(_items) > 1:
                    _base_txt = "%s%s　✏️ 改为换掉 %s" % (("%d. " % idx) if idx else "", _head,
                                                         " 与 ".join(_items))
            if _base_txt:
                _txt = _base_txt
            elif _nm_k and _nm_k in _head:
                _what = _ix_txt or "这张"
                _txt = "%s%s　✏️ %s → 改为%s" % (("%d. " % idx) if idx else "", _head,
                                                _what, _verb_to)
            else:
                _what = " ".join(_x for _x in (_card_txt(_cid_k, name_of), _ix_txt) if _x)
                _txt = "%s%s　✏️ %s → 改为%s" % (("%d. " % idx) if idx else "", _head,
                                                _what, _verb_to)
        else:
            _txt = "%s%s　❌ 否决：%s" % (("%d. " % idx) if idx else "", _head,
                                          describe_action(_act, name_of))
            if isinstance(_p, (list, tuple)) and _p:
                _txt += "　✅ 指定：%s" % describe_action(_p, name_of)
        _ts = str(rec.get("ts") or "")
        if _ts:
            _txt += "　[%s]" % _ts
        return _txt
    except Exception:
        return str(rec)
