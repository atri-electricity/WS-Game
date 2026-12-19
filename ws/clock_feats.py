# -*- coding: utf-8 -*-
"""时计决策（`_clock_phase`，即「抽卡后、时计前」）专用的特征。

用户的指正（2026-09）：输入点应该在**抽卡后、时计前**；并且**时计还承担调色策略**。
本模块把这两点都编码进去。

**为什么颜色必须进特征**：`game.PlayerState.has_color` 的判定是

    def has_color(self, color):
        \"\"\"Color check: level zone or clock zone contains a card of this color.\"\"\"

⇒ 登场资格看的是**时钟区 + 等级区**的颜色。而「上时钟」正好是
**把手牌里的一张卡移进时钟区** ⇒ 它可能在**本回合就解锁**某个颜色的角色登场。
所以调色不是跨回合的账，而是当回合收益的一部分（`unlock_n` 直接量化它）。

另外两个相邻的调色决策也在同一套口径里：
  * `choose_clock_card`   —— 上哪张（决定时钟区颜色）
  * `choose_level_up_card` —— 时钟 ≥7 升级时，从底部 7 张里挑 1 张进等级区
    （决定**等级区**颜色，同样影响 `has_color`）

特征分两段，拼接顺序 = `global + candidate`：
  * `CLOCK_GLOBAL_NAMES`   —— 局面级（颜色覆盖、颜色瓶颈、时钟压力、基本盘）
  * `CLOCK_CAND_NAMES`     —— 候选级（不上时钟 / 上第 i 张手牌）
"""
from typing import List, Optional

_COLORS = ("Y", "G", "R", "B")


def _b(v) -> float:
    return 1.0 if v else 0.0


def _f(v, d: float) -> float:
    try:
        return max(-3.0, min(3.0, float(v) / float(d)))
    except Exception:
        return 0.0


def _card(x):
    return getattr(x, "card", x)


def _col(x) -> str:
    c = str(getattr(_card(x), "color", "") or "")
    return c if c in _COLORS else ""


def _cnt(cards) -> dict:
    return {c: sum(1 for x in cards if _col(x) == c) for c in _COLORS}


CLOCK_GLOBAL_NAMES = (
    # 时钟区颜色计数（5）
    "ck_col_y", "ck_col_g", "ck_col_r", "ck_col_b", "ck_col_none",
    # 等级区颜色计数（5）
    "lz_col_y", "lz_col_g", "lz_col_r", "lz_col_b", "lz_col_none",
    # 颜色覆盖（4）：has_color —— 直接决定登场资格
    "has_col_y", "has_col_g", "has_col_r", "has_col_b",
    # 手牌颜色计数（5）
    "h_col_y", "h_col_g", "h_col_r", "h_col_b", "h_col_none",
    # 颜色瓶颈（4）
    "n_col_blk",        # 手牌里**仅因缺色**而无法登场的角色数
    "n_ok_play",        # 手牌里当前可登场的角色数
    "n_missing_col",    # 手牌需要、但时钟+等级区都没有的颜色种数
    "n_char_hand",      # 手牌里的角色数
    # 时钟压力（4）
    "my_clock_n",       # 时钟数 / 7
    "clock_left",       # 距离升级还差几张
    "lv_up_now",        # 现在是否已到升级线
    "lz_n",             # 等级（等级区张数）
    # 基本盘（4）
    "my_hand_n", "my_stock_n", "my_front_n", "my_deck_n",
)

CLOCK_CAND_NAMES = (
    "is_skip",                                      # 不上时钟
    # 候选牌属性（8）
    "c_lv", "c_cost", "c_power", "c_soul",
    "c_is_cx", "c_is_ev", "c_is_ch", "c_hand_dup",
    # 候选颜色（5）
    "c_col_y", "c_col_g", "c_col_r", "c_col_b", "c_col_none",
    # 上这张后**新增**的颜色（4）：时钟区原本没有该色
    "new_col_y", "new_col_g", "new_col_r", "new_col_b",
    # 颜色价值（2）
    "matches_need",     # 该牌的颜色正是手牌所缺的颜色
    "unlock_n",         # 上这张后，手上可登场角色增加数（颜色解锁的直接收益）
    # 升级（3）
    "trig_lv_up",       # 上这张后是否达到升级线
    "clock_after",      # 上时钟后的时钟数 / 7
    "lv_after",         # 上时钟并升级后的等级 / 3
    # 启发式（1）
    "heur_is_choice",
)

# 交互项：全局量 × 候选属性。纯线性模型若只用 global+candidate 两段，全局段在同局内是
# 常数、权重会被 argmax 抵消（实测全为 0）⇒ 必须显式相乘，条件规则才可学。
CLOCK_INTER_NAMES = (
    # 「缺什么色 → 补什么色」（4）
    "x_need_y", "x_need_g", "x_need_r", "x_need_b",
    # 颜色瓶颈规模 × 该候选的解锁量（1）
    "x_blk_unlock",
    # 时钟压力 × 是否上时钟（2）
    "x_clock_skip", "x_clock_up",
    # 手牌数 × 候选费用（1）
    "x_hand_cost",
    # 距升级张数 × 是否触发升级（1）
    "x_lvup_trig",
    # 场面人数 × 是否上时钟（1）
    "x_front_skip",
)

CLOCK_GLOBAL_DIM = len(CLOCK_GLOBAL_NAMES)
CLOCK_CAND_BASE = len(CLOCK_CAND_NAMES)
CLOCK_CAND_DIM = CLOCK_CAND_BASE + len(CLOCK_INTER_NAMES)
CLOCK_DIM = CLOCK_GLOBAL_DIM + CLOCK_CAND_DIM


def _playable(game, player, ci) -> bool:
    card = _card(ci)
    if not getattr(card, "is_character", False) and not getattr(card, "is_event", False):
        return False
    try:
        return bool(player.can_play_card(card))
    except Exception:
        return False


def _counts(game, player):
    """返回 (能登场数, 仅因缺色不能登场数, 缺色集合)。"""
    has = {c: bool(player.has_color(c)) for c in _COLORS}
    ok = blk = 0
    missing = set()
    for ci in list(getattr(player, "hand", []) or []):
        card = _card(ci)
        if not getattr(card, "is_character", False):
            continue
        col = _col(ci)
        if col and not has[col]:
            # 颜色这一项不满足 ⇒ 单独统计（与等级/费用不足区分开）
            blk += 1
            missing.add(col)
        elif _playable(game, player, ci):
            ok += 1
    return ok, blk, missing


def clock_global_features(game, player) -> List[float]:
    clock = list(getattr(player, "clock", []) or [])
    lz = list(getattr(player, "level", []) or [])
    hand = list(getattr(player, "hand", []) or [])
    ck, lzc, hc = _cnt(clock), _cnt(lz), _cnt(hand)
    has = {c: bool(player.has_color(c)) for c in _COLORS}
    n_ok, n_blk, missing = _counts(game, player)
    n_clock = len(clock)
    return [
        # 时钟区颜色
        _f(ck["Y"], 3.0), _f(ck["G"], 3.0), _f(ck["R"], 3.0), _f(ck["B"], 3.0),
        _f(len(clock) - sum(ck.values()), 3.0),
        # 等级区颜色
        _f(lzc["Y"], 3.0), _f(lzc["G"], 3.0), _f(lzc["R"], 3.0), _f(lzc["B"], 3.0),
        _f(len(lz) - sum(lzc.values()), 3.0),
        # 颜色覆盖
        _b(has["Y"]), _b(has["G"]), _b(has["R"]), _b(has["B"]),
        # 手牌颜色
        _f(hc["Y"], 3.0), _f(hc["G"], 3.0), _f(hc["R"], 3.0), _f(hc["B"], 3.0),
        _f(len(hand) - sum(hc.values()), 3.0),
        # 颜色瓶颈
        _f(n_blk, 3.0), _f(n_ok, 3.0), _f(len(missing), 3.0),
        _f(sum(1 for ci in hand if getattr(_card(ci), "is_character", False)), 5.0),
        # 时钟压力
        _f(n_clock, 7.0), _f(7 - n_clock, 7.0), _b(n_clock >= 7), _f(len(lz), 3.0),
        # 基本盘
        _f(len(hand), 8.0), _f(len(getattr(player, "stock", []) or []), 8.0),
        _f(sum(1 for ci in (getattr(player, "stage", {}) or {}).values() if ci is not None), 5.0),
        _f(len(getattr(player, "deck", []) or []), 30.0),
    ]


def _counts_after_clock(game, player, ci):
    """临时把 ci 放进时钟区，重算颜色瓶颈（只在内存里做，立刻恢复）。"""
    clock = getattr(player, "clock", None)
    if clock is None:
        return None
    try:
        clock.append(ci)
        return _counts(game, player)
    except Exception:
        return None
    finally:
        try:
            clock.pop()
        except Exception:
            pass


def _inter_features(game, player, hand, clock, has, col, card, is_skip,
                    blk0, unlock, trig) -> List[float]:
    """交互项（关键修复）。

    全局特征在**同一决策点内是常数**，纯线性模型给它们的权重会在候选比较中被整体
    抵消 ⇒ 模型无法"看局面"，只能学一个固定偏好（实测全局 31 维权重**全为 0**）。
    乘上候选属性后，这些量在同一决策点内**会变化**，条件规则才可学：
      * 「缺哪个色 → 该补哪个色」；
      * 「颜色瓶颈越大 → 越该上能解锁的牌」；
      * 「时钟越高 → 越不该再上」；「手牌越多 → 越能承受上掉一张」；
      * 「场面够不够 → 要不要花手牌调色」。
    """
    stage = getattr(player, "stage", {}) or {}
    n_front = _f(sum(1 for x in stage.values() if x is not None), 5.0)
    n_clock = _f(len(clock), 7.0)
    n_hand = _f(len(hand), 8.0)
    left = _f(7 - len(clock), 7.0)
    miss = {c: (0.0 if has[c] else 1.0) for c in _COLORS}
    cost = _f(getattr(card, "cost", 0), 5.0) if card is not None else 0.0
    up = 0.0 if is_skip else 1.0
    sk = 1.0 if is_skip else 0.0
    return [
        miss["Y"] * _b(col == "Y"), miss["G"] * _b(col == "G"),
        miss["R"] * _b(col == "R"), miss["B"] * _b(col == "B"),
        _f(blk0, 3.0) * _f(unlock, 3.0),
        n_clock * sk, n_clock * up,
        n_hand * cost,
        left * trig,
        n_front * sk,
    ]


def clock_candidate_features(game, player, want: Optional[int],
                             heur_pick: Optional[int] = None) -> List[float]:
    """`want=None` ⇒ 不上时钟；`want=i` ⇒ 上 hand[i]。"""
    hand = list(getattr(player, "hand", []) or [])
    clock = list(getattr(player, "clock", []) or [])
    lz = list(getattr(player, "level", []) or [])
    has = {c: bool(player.has_color(c)) for c in _COLORS}
    is_skip = want is None
    ci = None if is_skip else (hand[want] if 0 <= want < len(hand) else None)
    card = _card(ci) if ci is not None else None
    col = _col(ci) if ci is not None else ""
    _ok0, blk0, missing0 = _counts(game, player)
    trig = 1.0 if (len(clock) + 1) >= 7 else 0.0
    unlock = 0.0
    if ci is not None:
        after = _counts_after_clock(game, player, ci)
        if after is not None:
            unlock = float(max(0, blk0 - after[1]))

    n_base = CLOCK_CAND_BASE - 1              # 除 is_skip 外的基础候选维数
    if card is None:
        base = [1.0] + [0.0] * n_base
        base[-1] = _b(heur_pick is None)      # heur_is_choice
    else:
        dup = sum(1 for x in hand
                  if getattr(_card(x), "card_id", None) == getattr(card, "card_id", None))
        newc = {c: (1.0 if (col == c and not has[c]) else 0.0) for c in _COLORS}
        lv_after = len(lz) + (1 if trig else 0)
        base = [
            0.0,
            _f(getattr(card, "level", 0), 3.0), _f(getattr(card, "cost", 0), 5.0),
            _f(getattr(ci, "power", 0), 10000.0), _f(getattr(ci, "soul", 0), 5.0),
            _b(getattr(card, "is_climax", False)), _b(getattr(card, "is_event", False)),
            _b(getattr(card, "is_character", False)), _f(max(0, dup - 1), 4.0),
            _b(col == "Y"), _b(col == "G"), _b(col == "R"), _b(col == "B"), _b(col == ""),
            newc["Y"], newc["G"], newc["R"], newc["B"],
            _b(bool(col) and col in missing0),
            _f(unlock, 3.0),
            trig, _f(len(clock) + 1, 7.0), _f(lv_after, 3.0),
            _b(heur_pick is not None and heur_pick == want),
        ]
    base += _inter_features(game, player, hand, clock, has, col, card, is_skip,
                            blk0, unlock, trig)
    assert len(base) == CLOCK_CAND_DIM, (len(base), CLOCK_CAND_DIM)
    return base


def clock_features(game, player, cands, heur_pick: Optional[int] = None):
    """编码一个时计决策点：返回 `[[global + cand], ...]`（与推理端顺序一致）。"""
    g = clock_global_features(game, player)
    return [g + clock_candidate_features(game, player, w, heur_pick) for w in cands]
