# -*- coding: utf-8 -*-
"""L3 排序特征：训练与推理**共用同一份定义**（`WORK_STATUS.md` STRAT-2 补充十九~二十）。

为什么单独一个模块：这套特征有两个消费者——
  * 训练侧 `tools/train_l3_ranker.py`（反事实 ΔV 当标签）/ `tools/train_pref_ranker.py`（玩家纠正当标签）；
  * 推理侧 `ws/ai.py::_score_play` 末尾的 `α · Σ wᵢfᵢ`（离线权重 `train_data/l3_ranker.json`）。
两份定义一旦漂移，训练出来的权重在推理侧就是**口径不对的常数**，而这种错误不会报错、
只会静默地把行为改坏——所以只留这一份。

17 维核心特征（推理侧只用这些）：
    score(手工分/5), is_front, is_back, pos_is_0..4, replaces_own,
    facing_enemy, facing_power, front_empty_facing,
    my_lv, my_stock, my_clock, my_stage_n, opp_stage_n, hand_n, turn

另有 2 维需要**候选表**（`PAIR_NAMES`）：`same_card_n` / `same_card_max` = 「同一张牌放到
别的位置时，手工分最好是多少」，用来学「这张牌放哪儿更值」。
⚠️ 这 2 维推理侧**用不了**：接线点 `_score_play` 自己就处在「枚举候选算分」的过程里，
在那里再要候选表会递归调用自己。所以 `feats` 只在显式传入 `cand_list` 时才产出它们，
训练也默认去掉（`tools/train_l3_ranker.py --with-pair` 可开回来做对照）。

口径纪律：这套特征是**模拟器价值（ΔV）**口径下的排序证据，不是真值。命中率提高只说明
更贴模拟器，落地仍须 `tools/probe_switch_gap.py` 测分歧率 + 配对 A/B。
"""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_MODEL = os.path.join(ROOT, "train_data", "l3_ranker.json")

FRONT = (0, 1, 2)          # 与 ws/game.py 的 CENTER_STAGE 一致
BACK = (3, 4)
PAIR_NAMES = ("same_card_n", "same_card_max")


# ---------------------------------------------------------------- 局面快照

def state_from_players(me, opp, turn=0):
    """局面快照：**特征口径以这个函数为准**（GUI 落的偏好对也是这个格式）。

    字段：turn / my_stage / opp_stage / my_hand / my_level / my_clock / my_stock /
    opp_level / opp_clock / opp_stock。
    `*_stage` 的每项是 `[位置, 卡号, 状态, 力量]` —— 力量取 `CardInstance.power`
    （卡面 + 已结算的加成），不是 `view.power_of()` 的位置加成口径。
    """
    def _stage(pl):
        out = []
        try:
            items = sorted((getattr(pl, "stage", None) or {}).items())
        except Exception:
            items = []
        for k, v in items:
            if v is None:
                continue
            out.append([str(k), str(getattr(v.card, "card_id", "")),
                        str(getattr(v, "state", "")), int(getattr(v, "power", 0) or 0)])
        return out

    return {
        "turn": int(turn or 0),
        "my_stage": _stage(me),
        "opp_stage": _stage(opp),
        "my_hand": [str(getattr(c.card, "card_id", ""))
                    for c in (getattr(me, "hand", None) or [])],
        "my_level": int(getattr(me, "level_number", 0) or 0),
        "my_clock": len(list(getattr(me, "clock", None) or [])),
        "my_stock": len(list(getattr(me, "stock", None) or [])),
        "opp_level": int(getattr(opp, "level_number", 0) or 0),
        "opp_clock": len(list(getattr(opp, "clock", None) or [])),
        "opp_stock": len(list(getattr(opp, "stock", None) or [])),
    }


def state_of_view(view):
    """从 `GameView` 取同一格式的快照（推理侧用）；取不到返回 None。"""
    try:
        me = view._side(True)
        opp = view._side(False)
    except Exception:
        return None
    if me is None or opp is None:
        return None
    return state_from_players(me, opp, getattr(view, "turn", 0))


# ---------------------------------------------------------------- 特征

def feats(cand, state, cand_list=None):
    """一个候选 `(卡号, 位置, 手工分)` + 局面 → 特征 dict。

    `cand_list` 为 None 时**不产出** `PAIR_NAMES` 两维（推理侧就是这种情况）。
    """
    cid, pos, score = str(cand[0]), int(cand[1]), float(cand[2])
    my_stage = {int(p): (str(c), int(pw)) for p, c, _st, pw in (state.get("my_stage") or [])}
    opp_stage = {int(p): (str(c), int(pw)) for p, c, _st, pw in (state.get("opp_stage") or [])}
    f = {
        "score": score / 5.0,                        # 手工分（缩放）
        "is_front": 1.0 if pos in FRONT else 0.0,
        "pos_is_%d" % pos: 1.0,
        "replaces_own": 1.0 if pos in my_stage else 0.0,
        "facing_enemy": 1.0 if pos in opp_stage else 0.0,
        "facing_power": (opp_stage.get(pos, ("", 0))[1] / 1000.0),
        "front_empty_facing": 1.0 if (pos in FRONT and pos not in opp_stage) else 0.0,
        "is_back": 1.0 if pos in BACK else 0.0,
        "my_lv": float(state.get("my_level") or 0) / 3.0,
        "my_stock": float(state.get("my_stock") or 0) / 6.0,
        "my_clock": float(state.get("my_clock") or 0) / 6.0,
        "my_stage_n": float(len(my_stage)) / 5.0,
        "opp_stage_n": float(len(opp_stage)) / 5.0,
        "hand_n": float(len(state.get("my_hand") or [])) / 8.0,
        "turn": float(state.get("turn") or 0) / 10.0,
    }
    if cand_list is not None:
        # 同一张牌在**其它位置**的最好/最差分：帮模型学「这张牌放哪儿更值」
        same = [float(c[2]) for c in cand_list if str(c[0]) == cid]
        f["same_card_n"] = float(len(same)) / 5.0
        f["same_card_max"] = (max(same) / 5.0) if same else 0.0
    return f


def vec(fd, names):
    return [fd.get(n, 0.0) for n in names]


def all_names(rows, with_pair=True):
    """扫一遍数据，得到特征名列表（排序后）。行型兼容两种：
    `(cand, state, cands)` 与 `(pref, rej, state, cands)`。"""
    names = set()
    for r in rows:
        cand, state, cands = (r[0], r[2], r[3]) if len(r) == 4 else (r[0], r[1], r[2])
        names |= set(feats(cand, state, cands if with_pair else None).keys())
    if not with_pair:
        names -= set(PAIR_NAMES)
    return sorted(names)


def score_of(cand, w, names, state, cand_list=None, alpha=1.0):
    """`手工分 + α · Σ wᵢfᵢ`。

    `names` 里若含 `PAIR_NAMES` 就必须给 `cand_list` —— 否则那两维会静默变成 0，
    等于用错口径，所以这里**直接报错**（这条是给「推理侧误用 19 维权重」兜底的）。
    """
    if cand_list is None and any(n in PAIR_NAMES for n in names):
        raise ValueError("names 含 %s，但没有候选表：推理侧只能用 17 维核心特征" % (PAIR_NAMES,))
    return float(cand[2]) + alpha * sum(
        wi * fi for wi, fi in zip(w, vec(feats(cand, state, cand_list), names)))


def top1(cands, w, names, state, alpha=1.0, cand_list=None):
    cl = cands if cand_list is None else cand_list
    return max(cands, key=lambda c: score_of(c, w, names, state, cl, alpha))


# ---------------------------------------------------------------- 离线权重

def load_model(path=None):
    """读 `tools/train_l3_ranker.py` 导出的权重 json → `(names, weights, alpha)`。

    读不到 / 格式不对 / 维度对不上 → 返回 None（调用方按「不改行为」处理）。
    """
    path = path or DEFAULT_MODEL
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        names = [str(x) for x in d["feature_names"]]
        w = [float(x) for x in d["weights"]]
        if not names or len(names) != len(w):
            return None
        return names, w, float(d.get("alpha", 1.0) or 1.0)
    except Exception:
        return None
