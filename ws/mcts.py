"""MCTS（PUCT + 评估函数），纯标准库。

与项目已有两条模拟路径的区别：

    simulate_play_deep   我走一步 + 自己再走一步（单边，对手全程不动）
    simulate_play_adv    我走一步 + 对手最优回应（1 层 minimax，宽度受限）
    mcts                 显式维护搜索树，PUCT 决定预算花在哪个分支，
                         支持任意深度与多分支，叶节点用 `state_value` 评估

为什么要它：前两条都被实测证明不优于纯手工（2 步前瞻 61.7%、对抗前瞻 61.7%
都是「手工赢」），根因是**评估函数只是把手工程量重写了一遍**。MCTS 的价值不在
评估而在**搜索本身** —— 即使评估粗糙，深搜也能找到评估看不见的局部更优走法，
再用这些走法生成的数据去改进评估（AlphaZero 的闭环）。

实现取舍（都为了在纯标准库 + 单机预算下能跑）：

  * **不用随机 rollout**，叶节点直接 `state_value` 评估。rollout 每次要 clone +
    推进一整回合，成本是评估的几十倍，而评估已经是瓶颈。
  * **对手用贪心策略**（出最值钱的角色），不做完整对抗搜索 —— 完整对抗会把
    分支数乘以对手的候选数，成本爆炸；先用贪心近似，宽度够时再升级。
  * **确定化**：`clone_game` 从真局面 rng 状态派生固定种子，同一局面同一预算
    必然给出同一决策，保证可复现（`tools/check_determinism.py`）。
  * **深度与迭代数都可配**，默认保守（成本优先），由 `+mcts` 开关启用。
"""
from __future__ import annotations

import math
from typing import Any, List, Optional, Sequence, Tuple

from .game_view import GameView
from .simulate import clone_game, state_value


class _Node:
    __slots__ = ("g", "p", "me", "ai", "parent", "children", "untried",
                 "N", "W", "depth", "action")

    def __init__(self, g, p, me, ai, parent, untried, depth, action=None):
        self.g = g
        self.p = p
        self.me = me
        self.ai = ai
        self.parent = parent
        self.children: List["_Node"] = []
        self.untried = list(untried)
        self.N = 0
        self.W = 0.0
        self.depth = depth
        self.action = action

    def q(self) -> float:
        return (self.W / self.N) if self.N else 0.0


def _enumerate(g, p, me_name: str) -> List[Any]:
    """当前局面上 p 的合法「出角色」动作（KIND_PLAY）。

    只取出角色：这是主阶段对局面影响最大的动作类，也是搜索树里分支最多的部分。
    事件/起动能力/换位先不进树 —— 它们的效果会经由 `state_value` 在评估里体现，
    但搜索不显式展开，成本可控。
    """
    try:
        from .legal import KIND_PLAY, enumerate_main
    except Exception:
        return []
    try:
        acts = enumerate_main(g, p, include_event=False, include_move=False,
                              include_end=False)
    except Exception:
        return []
    mine = (p.name == me_name)
    if not mine:
        # 对手只考虑出角色（贪心近似）
        return [a for a in acts if getattr(a, "kind", "") == KIND_PLAY]
    return [a for a in acts if getattr(a, "kind", "") == KIND_PLAY]


def _apply_action(g, p, action) -> bool:
    """把动作执行到（克隆的）局面上。"""
    try:
        if getattr(action, "kind", "") != "play":
            return False
        ci = p.hand[action.hand_idx]
        return bool(g.play_character(p, ci, action.pos))
    except Exception:
        return False


def _opponent_step(g, me_name: str, ai) -> bool:
    """对手走一步（贪心）：出价值最高的角色。不改动真 ai。"""
    try:
        opp = g.players[0] if g.players[0].name != me_name else g.players[1]
        acts = _enumerate(g, opp, me_name)
        if not acts:
            return False
        best, best_v = None, -1e18
        va = None
        for a in acts:
            try:
                ci = opp.hand[a.hand_idx]
                # 用「力量 + 费用」这种最朴素的贪心，避免为此再构造 controller
                v = float(getattr(ci, "power", 0) or 0) - 100.0 * float(
                    getattr(ci.card, "cost", 0) or 0)
            except Exception:
                v = 0.0
            if v > best_v:
                best, best_v = a, v
        if best is None:
            return False
        return _apply_action(g, opp, best)
    except Exception:
        return False


def _evaluate(g, p, me_name: str, ai) -> float:
    """叶节点评估：从**我**的视角算局面价值（学到版价值若开启则自动生效）。"""
    try:
        me = g.players[0] if g.players[0].name == me_name else g.players[1]
        return float(state_value(GameView(g, me), ai))
    except Exception:
        return 0.0


def mcts_choose(ai, game, player, actions: Sequence[Any],
                iters: int = 24, depth: int = 2,
                c_puct: float = 1.4, stats_out: dict = None) -> Optional[Any]:
    """在 `actions` 里用 MCTS 选一个。

    返回选中的 action（或 None）。`ai` 只用于评估（会被 `state_value` 读取开关），
    不会被写状态 —— 所有推进都在克隆局面上做。
    """
    acts = list(actions or [])
    if not acts:
        return None
    if len(acts) == 1:
        return acts[0]
    me_name = player.name

    root_g = clone_game(game)
    root_p = (root_g.players[0] if root_g.players[0].name == me_name
              else root_g.players[1])
    root = _Node(root_g, root_p, None, ai, None, acts, 0)

    def _eval_from(node) -> float:
        """让对手贪心回应一步 → 评估 → 沿路径回传到根。"""
        g3 = clone_game(node.g)
        _opponent_step(g3, me_name, ai)
        v = _evaluate(g3, None, me_name, ai)
        cur = node
        while cur is not None:
            cur.N += 1
            cur.W += v
            cur = cur.parent
        return v

    def _expand(node, action):
        g2 = clone_game(node.g)
        p2 = (g2.players[0] if g2.players[0].name == me_name
              else g2.players[1])
        if not _apply_action(g2, p2, action):
            return None
        nxt = _enumerate(g2, p2, me_name)
        child = _Node(g2, p2, None, ai, node, nxt, node.depth + 1, action)
        node.children.append(child)
        return child

    # ---- 0) Bootstrap：根节点的**所有**候选各公平评估一次 ----
    # 为什么必须单列这一步：迭代数常常远小于候选数（实测候选 5~40，默认 24 迭代）。
    # 老实现每次迭代只从 `untried` 里弹一个，于是**只有枚举顺序靠前的候选被访问
    # 过**，其余 Q 恒为 0 从未评估；而最终排序 `max(N, q)` 只在已展开的孩子里挑 ——
    # 那不是搜索，是「按枚举顺序的有偏贪心」。这也解释了为什么迭代加到 96 只涨
    # 1.2%：加预算只是让偏采样的候选变多，并没有让候选之间变得可比。
    for _a in list(root.untried):
        root.untried.remove(_a)
        _ch = _expand(root, _a)
        if _ch is not None:
            _eval_from(_ch)

    for _ in range(max(0, iters - len(root.children))):
        node = root
        # ---- 1) Selection（PUCT）----
        while not node.untried and node.children and node.depth < depth:
            total = sum(ch.N for ch in node.children) or 1
            best, best_s = None, -1e18
            for ch in node.children:
                u = c_puct * math.sqrt(total) / (1 + ch.N)
                s = ch.q() + u
                if s > best_s:
                    best, best_s = ch, s
            node = best
        # ---- 2) Expansion ----
        if node.untried and node.depth < depth:
            action = node.untried.pop(0)
            _child = _expand(node, action)
            if _child is None:
                continue
            node = _child
        # ---- 3/4) 对手回应 + 评估 + 回传 ----
        _eval_from(node)

    # 根节点统计（`stats_out`）：让调用方能拿手工答案与搜索答案的 Q 做仲裁。
    # 键用 (hand_idx, pos) 而不是 action 本身 —— Action 是 dataclass，
    # 默认 eq=True/frozen=False 时 __hash__ 为 None，不能直接当字典键。
    if stats_out is not None:
        for ch in root.children:
            _k = (getattr(ch.action, "hand_idx", -1), getattr(ch.action, "pos", -1))
            stats_out[_k] = (ch.N, ch.q())
    if not root.children:
        return acts[0]
    best = max(root.children, key=lambda ch: (ch.N, ch.q()))
    return best.action
