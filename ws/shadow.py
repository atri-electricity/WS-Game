# -*- coding: utf-8 -*-
"""影子录制器：**对局进行时**让 AI 同步按自己的判断走一遍，与玩家的实际操作并排记录。

与既有「🧠 AI 模拟策略」窗口的区别（两者互补，不重复）：

| | 🧠 AI 模拟策略（tkui，已有） | 本模块（影子） |
|---|---|---|
| 触发 | 玩家**手动点开** | **每个决策点自动** |
| 内容 | 推演后续几步 + 决策点清单 | AI 对**当前这一步**的选择 |
| 反馈 | 玩家给 ✅/❌，落成 `ai_corrections` 规则 | 无需玩家操作，落盘等离线聚合 |
| 用途 | 单点纠正 | 找出「哪一类决策上你与 AI 分歧最多」 |

设计要点：
* **只读**：影子 AI 是**独立实例**，只回答问题、不执行动作；攻击类预测在
  `simulate.clone_game` 的克隆局面上跑，绝不碰真局面。
* **零打扰**：包装人类控制器的方法时「先预测 → 再等玩家 → 再记录」，玩家体验不变。
* **可分析**：每行记录带上 AI 对**每个候选**的评分，于是离线能算
  「玩家选的那张在 AI 评分里排第几」——这是定位规则缺口最直接的指标。
"""
import io
import json
import os
import time


def _nm(ci) -> str:
    try:
        return str(getattr(getattr(ci, "card", ci), "name", "") or "")
    except Exception:
        return ""


def _cid(ci) -> str:
    try:
        return str(getattr(getattr(ci, "card", ci), "card_id", "") or "")
    except Exception:
        return ""


def _ctx_summary(ctx) -> dict:
    """决策上下文的**关键字段摘要**（2026-09-26，用户选 a：让 replay 可信）。

    `ask_yes_no` / `choose_option` 原先因为「缺当时的 ctx」完全无法复原。这里把可序列化的
    关键字段记下来：`trigger`、来源卡号、当前能力体的 op 列表、选项文本。
    注意：能力体（Step 树）**不序列化** ⇒ 复原时 `current_ab=None`，依赖它的分支会退化，
    因此这类复原要按「近似」看待。
    """
    d = {}
    try:
        d["trigger"] = str(getattr(ctx, "trigger", "") or "")
    except Exception:
        pass
    try:
        src = getattr(ctx, "source", None)
        d["source"] = str(getattr(getattr(src, "card", src), "card_id", "") or "")
    except Exception:
        pass
    try:
        ab = getattr(ctx, "current_ab", None)
        ops = []
        stk = list(getattr(ab, "body", None) or [])
        while stk:
            st = stk.pop()
            o = str(getattr(st, "op", "") or "")
            if o:
                ops.append(o)
            stk.extend(getattr(st, "children", None) or [])
        d["ab_ops"] = ops[:24]
        d["ab_trigger"] = str(getattr(ab, "trigger", "") or "")
    except Exception:
        pass
    try:
        d["is_human_ctx"] = bool(getattr(ctx, "player", None) is not None)
    except Exception:
        pass
    return d


def _default_path() -> str:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = os.path.join(root, "train_data")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return os.path.join(d, "ai_shadow.jsonl")


class ShadowRecorder:
    """一个对局一个实例；`predict_*` 只读、`record_*` 落盘。"""

    def __init__(self, app, player, path: str = None, enabled: bool = True):
        self.app = app
        self.player = player
        self.path = path or _default_path()
        self.enabled = bool(enabled)
        self._ai = None
        self.rows = []                 # 内存副本（供测试与即时查看）
        self._fh = None

    # ---------------------------------------------------------------- 影子 AI
    def _shadow(self, game=None):
        """独立 AIController（只读）。惰性构造；关掉开关时不构造。"""
        if not self.enabled:
            return None
        if self._ai is None:
            try:
                from .ai import AIController
                self._ai = AIController(game or getattr(self, "game", None), self.player)
                # 尽量沿用玩家客户端里的 AI 配置（profile / 参数），没有就用默认
                prof = getattr(self.app, "ai_profile", None) or getattr(self.app, "_ai_profile", None)
                if prof is not None:
                    try:
                        self._ai.profile = prof
                    except Exception:
                        pass
            except Exception:
                self._ai = None
        return self._ai

    # ---------------------------------------------------------------- 预测
    def predict_cards(self, ctx, cards, nmin, nmax, prompt):
        """AI 会怎么选（选牌 / 选人 / 弃牌）。返回 (AI 选中的卡名, 各候选 AI 评分)。"""
        ai = self._shadow(getattr(ctx, "game", None))
        scores = []
        for c in list(cards or []):
            try:
                scores.append([_nm(c), round(float(ai._select_value(c)), 2)])
            except Exception:
                scores.append([_nm(c), None])
        pick = []
        if ai is not None:
            try:
                pick = [_nm(c) for c in (ai.choose_cards(ctx, cards, nmin, nmax, prompt) or [])]
            except Exception:
                pick = []
        return pick, scores

    def predict_yesno(self, ctx, prompt):
        """AI 会不会选「是」（发动 / 支付 / 执行）。返回 bool 或 None。"""
        ai = self._shadow(getattr(ctx, "game", None))
        if ai is None:
            return None
        try:
            return bool(ai.ask_yes_no(ctx, prompt))
        except Exception:
            return None

    def predict_option(self, ctx, prompt, options):
        ai = self._shadow(getattr(ctx, "game", None))
        if ai is None:
            return None
        try:
            return ai.choose_option(ctx, prompt, options)
        except Exception:
            return None

    def predict_main(self, player, game):
        """主阶段：AI 会「出哪张到哪个位置」或「发动哪个起动效果」。

        返回 dict：``{"kind": "play"/"act"/"none", "label": ..., "scores": [...]}``
        """
        out = {"kind": "none", "label": "", "scores": []}
        ai = self._shadow(game)
        if ai is None or player is None or game is None:
            return out
        try:
            view = ai.view
        except Exception:
            return out
        best = None
        try:
            for i, ci in enumerate(list(player.hand or [])):
                try:
                    if not player.can_play_card(ci):
                        continue
                except Exception:
                    continue
                for pos in (0, 1, 2, 3, 4):
                    try:
                        v = float(ai._cand_score(i, pos, view))
                    except Exception:
                        continue
                    out["scores"].append(["play:%s@%d" % (_nm(ci), pos), round(v, 2)])
                    if best is None or v > best[0]:
                        best = (v, "play", "出 %s 到 %d 号位" % (_nm(ci), pos))
        except Exception:
            pass
        try:
            acts = []
            for pos, ci in list((player.stage or {}).items()):
                if ci is None:
                    continue
                for ab in list(getattr(ci.card, "abilities", None) or []):
                    if str(getattr(ab, "kind", "") or "") != "act":
                        continue
                    acts.append((pos, ci, ab))
            for pos, ci, ab in acts:
                try:
                    ok = bool(ai._act_worth(ci, ab))
                except Exception:
                    ok = False
                txt = str(getattr(ab, "text", "") or getattr(ab, "trigger", "") or "")[:40]
                out["scores"].append(["act:%s@%d:%s" % (_nm(ci), pos, txt), 1.0 if ok else 0.0])
                if ok and (best is None or best[0] < 1.0):
                    best = (1.0, "act", "发动 %s 的效果" % _nm(ci))
        except Exception:
            pass
        if best is not None and best[0] < 0:
            # 所有候选都不划算 ⇒ AI 也会什么都不做（主阶段的"及格线"语义），
            # 这样才与玩家的"结束主阶段"可比 —— 否则 end 一律被记成假分歧。
            best = None
        if best is not None:
            out["kind"], out["label"] = best[1], best[2]
        else:
            out["kind"], out["label"] = "end", "不出（结束主阶段）"
        return out

    def predict_attack(self, game, player):
        """AI 的攻击选择。在**克隆局面**上跑，绝不碰真局面。"""
        ai = self._shadow(game)
        if ai is None or game is None or player is None:
            return None
        try:
            from .simulate import clone_game
            g2 = clone_game(game)
            me2 = g2.players[0] if game.players[0] is player else g2.players[1]
            ai2 = type(ai)(g2, me2)
            info = ai2.declare_attack(g2, me2)
            if isinstance(info, dict):
                a = info.get("attacker")
                t = info.get("target")
                kind = info.get("type") or info.get("kind") or ""
                return "%s→%s%s" % (_nm(a) if a is not None else "—",
                                    _nm(t) if t is not None else "—",
                                    ("(%s)" % kind) if kind else "")
            return str(info)
        except Exception:
            return None

    def attack_detail(self, game, player, result) -> dict:
        """攻击记录的局面明细 —— 判断「该 frontal 还是 direct」的依据。

        用户 2026-09-26：「只说个次数判断不了」⇒ 必须把**对手对位是谁、双方多少力量、
        前后列布阵**一并记下来，否则分歧无法复盘。
        """
        d = {}
        try:
            ci = None
            if isinstance(result, (list, tuple)) and result:
                ci = result[0]
            elif isinstance(result, dict):
                ci = result.get("attacker")
            d["atk"] = _nm(ci)
            d["atk_pow"] = int(getattr(ci, "power", 0) or 0)
            pos = next((p for p, x in (player.stage or {}).items() if x is ci), -1)
            d["atk_pos"] = pos
            face = game.front_facing(player, pos) if pos >= 0 else None
            d["face"] = _nm(face)
            d["face_pow"] = int(getattr(face, "power", 0) or 0) if face is not None else 0
            opp = game.other(player)

            def _row(pl):
                out = []
                for i in range(5):
                    x = (pl.stage or {}).get(i)
                    if x is not None:
                        out.append("%s@%d:%d%s" % (_nm(x), i, int(getattr(x, "power", 0) or 0),
                                                   "(rest)" if str(getattr(x, "state", "")) == "rest" else ""))
                return out

            d["my_stage"] = _row(player)
            d["opp_stage"] = _row(opp)
            d["opp_stock"] = len(getattr(opp, "stock", None) or [])
            d["opp_clock"] = len(getattr(opp, "clock", None) or [])
            d["opp_hand"] = len(getattr(opp, "hand", None) or [])
        except Exception:
            pass
        return d

    def _full_state(self, game, player) -> dict:
        """**完整局面快照**（用户 2026-09-26）：双方各区域的卡号 + 随机种子，供离线复原。

        为什么需要：光有「AI 选了什么 / 你选了什么」无法复盘，也无法在改进后**重跑**
        同一局面来验证分歧率是否下降。这里把重建所需的最小充分信息都存下来：
          * 双方 `hand / stage(5) / waiting_room / clock / level / stock / memory /
            climax_area / deck` 的**卡号列表**（含场上每个位置的横置状态）；
          * `turn_count` 与 RNG 状态（能拿到就存，拿不到存 None）。
        """
        out = {}
        try:
            opp = game.other(player)
        except Exception:
            opp = None
        for tag, pl in (("my", player), ("opp", opp)):
            if pl is None:
                continue
            d = {}
            try:
                d["hand"] = [_cid(x) for x in (getattr(pl, "hand", None) or [])]
                d["waiting_room"] = [_cid(x) for x in (getattr(pl, "waiting_room", None) or [])]
                d["clock"] = [_cid(x) for x in (getattr(pl, "clock", None) or [])]
                d["level"] = [_cid(x) for x in (getattr(pl, "level", None) or [])]
                d["stock"] = [_cid(x) for x in (getattr(pl, "stock", None) or [])]
                d["memory"] = [_cid(x) for x in (getattr(pl, "memory", None) or [])]
                d["climax_area"] = [_cid(x) for x in (getattr(pl, "climax_area", None) or [])]
                d["deck"] = [_cid(x) for x in (getattr(pl, "deck", None) or [])]
                st = {}
                for pos in range(5):
                    x = (getattr(pl, "stage", None) or {}).get(pos)
                    if x is not None:
                        st[str(pos)] = [_cid(x), str(getattr(x, "state", "") or "")]
                d["stage"] = st
                d["level_number"] = int(getattr(pl, "level_number", 0) or 0)
            except Exception:
                pass
            out[tag] = d
        try:
            out["turn"] = int(getattr(game, "turn_count", 0) or 0)
        except Exception:
            pass
        try:
            out["seed"] = getattr(game, "seed", None) or getattr(game, "rng_seed", None)
        except Exception:
            pass
        try:
            rng = getattr(game, "rng", None)
            out["rng_state"] = None if rng is None else str(rng.getstate())
        except Exception:
            out["rng_state"] = None
        return out

    # ---------------------------------------------------------------- 记录
    def _snapshot(self, game, player):
        snap = {}
        try:
            snap["turn"] = int(getattr(game, "turn_count", 0) or 0)
            snap["level"] = int(getattr(player, "level_number", 0) or 0)
            snap["hand"] = len(list(getattr(player, "hand", None) or []))
            snap["stock"] = len(list(getattr(player, "stock", None) or []))
            snap["clock"] = len(list(getattr(player, "clock", None) or []))
            snap["deck"] = len(list(getattr(player, "deck", None) or []))
            snap["front"] = [_nm(x) for x in (list((getattr(player, "stage", None) or {}).values()))]
        except Exception:
            pass
        return snap

    def record(self, kind: str, prompt: str, ai_pick, human_pick,
               scores=None, extra=None, game=None, player=None):
        """并排记录一个决策点。`ai_pick` / `human_pick` 可以是 str / list / bool。"""
        if not self.enabled:
            return None
        game = game or getattr(self, "game", None)
        player = player or self.player
        try:
            agree = (ai_pick == human_pick)
        except Exception:
            agree = False
        row = {
            "ts": time.time(),
            "kind": kind,
            "prompt": str(prompt or "")[:200],
            "ai": ai_pick,
            "human": human_pick,
            "agree": bool(agree),
            "scores": (scores or [])[:40],
            "state": self._snapshot(game, player),
            # 完整局面（双方各区域卡号 + 种子）：供 `tools/replay_divergence.py` 复原场景
            "full_state": self._full_state(game, player) if getattr(
                self, "record_full_state", True) else {},
        }
        if extra:
            row.update(extra)
        self.rows.append(row)
        try:
            if self._fh is None:
                self._fh = io.open(self.path, "a", encoding="utf-8", newline="")
            self._fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            self._fh.flush()
        except Exception:
            pass
        return row

    def close(self):
        try:
            if self._fh is not None:
                self._fh.close()
        except Exception:
            pass
        self._fh = None

    # ---------------------------------------------------------------- 统计
    def summary(self) -> dict:
        by = {}
        for r in self.rows:
            k = r.get("kind", "?")
            d = by.setdefault(k, {"n": 0, "diff": 0})
            d["n"] += 1
            if not r.get("agree"):
                d["diff"] += 1
        return by


def install_shadow(controller, app=None):
    """给人类控制器装上影子录制（非侵入包装；失败时保持原样）。

    「先预测 → 再等玩家 → 再记录」——玩家的操作流程完全不变。
    """
    if controller is None or getattr(controller, "_shadow_installed", False):
        return None
    rec = ShadowRecorder(app if app is not None else getattr(controller, "app", None),
                         getattr(controller, "player", None))
    try:
        rec.game = getattr(controller, "game", None)
    except Exception:
        pass

    def _wrap(name, predict, build):
        orig = getattr(controller, name, None)
        if not callable(orig):
            return
        def wrapper(*a, **kw):
            try:
                rec.game = getattr(controller, "game", None) or rec.game
            except Exception:
                pass
            pred = None
            try:
                pred = predict(*a, **kw)
            except Exception:
                pred = None
            result = orig(*a, **kw)          # ← 玩家的实际操作（原本的 UI 等待）
            try:
                build(pred, result, *a, **kw)
            except Exception:
                pass
            return result
        wrapper.__name__ = name
        try:
            setattr(controller, name, wrapper)
        except Exception:
            pass

    # ① 选牌 / 选人 / 弃牌
    def _p_cards(ctx, cards, nmin, nmax, prompt):
        pick, scores = rec.predict_cards(ctx, cards, nmin, nmax, prompt)
        return {"pick": pick, "scores": scores, "prompt": prompt,
                "cands": [_nm(c) for c in list(cards or [])],
                "ctx": _ctx_summary(ctx),
                "game": getattr(ctx, "game", None)}

    def _b_cards(pred, result, ctx, cards, nmin, nmax, prompt):
        if pred is None:
            return
        rec.record("choose_cards", pred["prompt"], pred["pick"],
                   [_nm(c) for c in (result or [])], scores=pred["scores"],
                   extra={"cands": pred["cands"], "nmin": nmin, "nmax": nmax,
                          "ctx": pred.get("ctx")},
                   game=pred.get("game"))

    _wrap("choose_cards", _p_cards, _b_cards)

    # ② 是否发动 / 是否支付 / 是否执行
    def _p_yn(ctx, prompt):
        return {"v": rec.predict_yesno(ctx, prompt), "prompt": prompt,
                "ctx": _ctx_summary(ctx),
                "game": getattr(ctx, "game", None)}

    def _b_yn(pred, result, ctx, prompt):
        if pred is None:
            return
        rec.record("ask_yes_no", pred["prompt"], pred["v"], bool(result),
                   extra={"ctx": pred.get("ctx")}, game=pred.get("game"))

    _wrap("ask_yes_no", _p_yn, _b_yn)

    # ③ 多选一
    def _p_opt(ctx, prompt, options, allow_cancel=True):
        return {"v": rec.predict_option(ctx, prompt, options), "prompt": prompt,
                "game": getattr(ctx, "game", None)}

    def _b_opt(pred, result, ctx, prompt, options, allow_cancel=True):
        if pred is None:
            return
        rec.record("choose_option", pred["prompt"], pred["v"], result,
                   extra={"options": [str(o)[:60] for o in (options or [])][:20]},
                   game=pred.get("game"))

    _wrap("choose_option", _p_opt, _b_opt)

    # ④ 攻击选择（预测在克隆局面上跑）
    def _p_atk(game, player):
        return {"v": rec.predict_attack(game, player), "game": game}

    def _b_atk(pred, result, game, player):
        if pred is None:
            return
        info = result if isinstance(result, dict) else {}
        a = info.get("attacker")
        t = info.get("target")
        human = "%s→%s" % (_nm(a) if a is not None else "—",
                           _nm(t) if t is not None else "—") if info else str(result)
        rec.record("declare_attack", "攻击选择", pred["v"], human, game=game, player=player)

    _wrap("declare_attack", _p_atk, _b_atk)

    # ⑤ 主阶段：出牌 / 发动效果（决策点是 `_wait({"type": "main"})` 的返回值）
    orig_wait = getattr(controller, "_wait", None)
    if callable(orig_wait):
        def wait_wrapper(pending):
            is_main = isinstance(pending, dict) and pending.get("type") == "main"
            pred = None
            if is_main:
                try:
                    rec.game = getattr(controller, "game", None) or rec.game
                    pred = rec.predict_main(getattr(controller, "player", None),
                                            getattr(controller, "game", None))
                except Exception:
                    pred = None
            result = orig_wait(pending)
            if is_main and pred is not None:
                try:
                    human = ""
                    if isinstance(result, dict):
                        a = result.get("action")
                        if a == "play":
                            human = "出 %s 到 %s 号位" % (
                                _nm((getattr(controller, "player").hand or [])[result.get("hand", 0)])
                                if result.get("hand", 0) < len(getattr(controller, "player").hand or [])
                                else "?", result.get("pos"))
                        elif a == "event":
                            human = "打事件 %s" % (
                                _nm((getattr(controller, "player").hand or [])[result.get("hand", 0)])
                                if result.get("hand", 0) < len(getattr(controller, "player").hand or [])
                                else "?")
                        elif a == "act":
                            # 与 AI 侧**同格式**（卡名，而非"第 N 个"索引）——否则 act 类会被
                            # 记成 100% 假分歧（实测 2026-09-26：`main` 分歧率被它虚高）。
                            _idx = result.get("idx")
                            _an = ""
                            for _it in (pending.get("acts") or []):
                                if _it.get("idx") == _idx:
                                    _an = _it.get("name") or ""
                                    break
                            human = "发动 %s 的效果" % (_an or ("第 %s 个" % _idx))
                        elif a == "end":
                            human = "不出（结束主阶段）"
                        elif a:
                            human = "动作 %s" % a
                    rec.record("main", "主阶段", pred.get("label", ""), human,
                               scores=pred.get("scores"),
                               extra={"ai_kind": pred.get("kind")},
                               game=getattr(controller, "game", None))
                except Exception:
                    pass
            return result
        try:
            controller._wait = wait_wrapper
        except Exception:
            pass

    try:
        controller._shadow_installed = True
        controller._shadow = rec
    except Exception:
        pass
    return rec
