# -*- coding: utf-8 -*-
"""Tkinter desktop client: UI rendering + human controller bridging."""
from __future__ import annotations
import json
import os
import queue
import re
import threading
import time
from typing import Any, Dict, List, Optional

# stage slot 0..4 display names (C0,C1,C2,B0,B1)
_POS_NAMES = {0: "前排左", 1: "前排中", 2: "前排右", 3: "后排左", 4: "后排右"}

# ---------------------------------------------------------------------------
# 分辨率自适应缩放：
#   _BASE_W   = 1922  基准棋盘内容宽度（scale=1 实测）
#   _BASE_H   = 2030  小屏有效基准高：含字体缩放下限/固定间距影响，scale<1 时
#                    内容实际缩放比 < scale，用保守值保证小屏内容完整
#   _BASE_H_FULL = 1431  scale=1 时棋盘内容实际高度（实测）：大屏按它放大，
#                    充分利用屏幕（4K 内容只占约 66% 高度，可放大到 ~1.44 倍，
#                    卡牌/字体与 1080p 拉开差距，不再"看起来一样大"）
# 缩放因子：
#   s1 = min((sh-100)/1431, (sw-80)/1922)   —— 按原样内容高
#   s1 >= 1（大屏）→ 直接用 s1（放大，上限 1.5）
#   s1 < 1（小屏）→ 改用保守基准 2030 缩小，保证内容完整
# ---------------------------------------------------------------------------
UI_SCALE = 1.0
DPI_FACTOR = 1.0    # Windows 显示缩放因子（DPI/96）：4K 150% → 1.5。
                    # DPI-aware 后坐标是物理像素，基准设计值是逻辑像素——
                    # SZ/窗口尺寸乘 DPI_FACTOR 保持 DPI-aware 前的物理外观。
_BASE_W = 1922
_BASE_H = 2030
_BASE_H_FULL = 1394    # scale=1 时棋盘内容总高（实测：双方面板 1354 + divider 20
                       # + 边距 20）——用它算 scale：内容高度精确贴合窗口，无留白无裁切


def SZ(v) -> int:
    """把基准设计尺寸换算为当前屏幕下的实际尺寸（最小 1，防止 0 尺寸崩溃）。
    UI_SCALE=逻辑缩放档位；DPI_FACTOR=系统显示缩放（物理/逻辑）。"""
    return max(1, round(v * UI_SCALE * DPI_FACTOR))


def _style_optionmenu(om):
    """统一下拉框（OptionMenu）样式：按钮框（边框/内边距）与按钮/菜单项字体
    随缩放档位缩放（4K 放大、小屏缩小一致缩放；默认样式不随 UI_SCALE 会
    导致 4K 下文字大而框小）。"""
    f = ("Microsoft YaHei", max(SZ(11), 7))
    om.config(font=f, bg="#2d3342", fg="#e8e8ea",
              activebackground="#3a4152", activeforeground="#e8e8ea",
              highlightthickness=0, bd=max(1, SZ(1)), relief="flat",
              padx=max(2, SZ(5)), pady=max(1, SZ(2)))
    try:
        om["menu"].config(font=f, bg="#2d3342", fg="#e8e8ea",
                          activebackground="#39415a", activeforeground="#e8c35a",
                          borderwidth=max(1, SZ(1)))
    except Exception:
        pass
    return om


def compute_ui_scale(screen_w: int, screen_h: int) -> float:
    """按屏幕分辨率计算界面缩放因子（"自动"档位，逻辑 scale）：
    内容高度恰好填满工作区（上下不留白）：scale = 可用高/内容基准高。
    输入为物理分辨率；基准为逻辑设计值（×DPI_FACTOR 转物理）。"""
    if not screen_w or not screen_h:
        return 1.0
    df = max(DPI_FACTOR, 1.0)
    # 内容填满工作区高度：余量 40px（留标题栏/安全边距，尽量不留白）
    s = min((screen_h - 40) / (_BASE_H_FULL * df),
            (screen_w - 80) / (_BASE_W * df))
    return max(0.33, min(s, 2.0))

# 卡牌罕贵度定义（官方 ws-tcg.com rare 代码）：
# 普通罕度 = RR R U C CC CR PR TD（预组）；其余（SR RRR OFR SP SSP SEC AGR PR+ 等）皆为高罕度
NORMAL_RARITIES = {"RR", "R", "U", "C", "CC", "CR", "PR", "TD"}
# 无官方 rare 字段（EN/CN 卡）时，按 card_id 后缀回退映射
_SUFFIX_RARITY = {"S": "SR", "SP": "SP", "SSP": "SSP", "R": "R",
                  "P": "PR", "PS": "PS", "A": "AGR", "SA": "SA",
                  "SB": "SB", "EX": "EX"}
# 官方罕贵度下拉展示顺序（低→高；未列出的排其后按字母序）
_RARITY_ORDER = ["C", "U", "R", "RR", "RRR", "SR", "SP", "SSP", "CC",
                 "CR", "PR", "PX", "TD", "EX", "OFR", "SEC", "AGR", "PS"]


def _norm_rare_code(r: str) -> str:
    """官方 rare 代码归一化：SR⁂/SR⁑/SR＊/SR1/2/3 → SR（去掉尾部变体符号
    与序号数字，保留 '+'，故 PR+ 与 PR 区分）。"""
    return re.sub(r"[^A-Z+]+$", "", (r or "").strip().upper())

import tkinter as tk
from tkinter import ttk
from tkinter import font as _tkfont

from .game import PlayerState, CardInstance, ALL_STAGE, CENTER_STAGE, BACK_STAGE
from .cardimg import CardImageIndex
from . import gdi_image


class SessionStopped(Exception):
    """Raised inside a human controller's _wait when the match was stopped
    (menu / restart pressed) so the worker thread can exit cleanly instead of
    blocking forever on a dialog that will never be answered."""


class TkHumanController:
    """Human controller whose decisions are answered by the tkinter UI."""

    is_human = True

    def __init__(self, app: "TkApp", player: PlayerState):
        self.app = app
        self.player = player
        self.game = None
        self._session = None   # owning TkSession (set by the session)

    def _stopped(self) -> bool:
        if getattr(self.app, "_session_stopped", False):
            return True
        sess = getattr(self, "_session", None)
        return sess is not None and bool(getattr(sess, "_stopped", False))

    def _wait(self, pending: Dict[str, Any]) -> Any:
        if self._stopped():
            raise SessionStopped()
        # ask the UI thread to redraw the board before showing this decision,
        # so moves/plays are reflected even when the engine version didn't change
        self.app._redraw_requested = True
        # drain stale results (double-clicks, dialog close events) so this
        # decision can never read an old answer
        while True:
            try:
                self.app.result_q.get_nowait()
            except queue.Empty:
                break
        # 记录未决 pending 供窗口缩放重建后恢复（重建销毁弹窗/棋盘后，
        # Client 会把它重新投递回 pending_q，本线程继续在 result_q 等待）
        self._last_pending = pending
        self._waiting = True
        self.app.pending_q.put(pending)
        # wait for the UI answer; poll so a session stop always unblocks us even
        # if the global stop flag was already reset for a fresh session
        while True:
            try:
                result = self.app.result_q.get(timeout=0.25)
                break
            except queue.Empty:
                if self._stopped():
                    raise SessionStopped()
        self._waiting = False
        if self._stopped():
            # the session was stopped while we waited; the answer (if any) is
            # stale, so bail out instead of letting a dead session consume it
            raise SessionStopped()
        return result

    def _record(self, action: dict):
        """Combo 操作录制钩子（AIProfileEditor 录制对局时设置 _record_hook）。"""
        hook = getattr(self, "_record_hook", None)
        if hook is not None:
            try:
                hook(action)
            except Exception:
                pass

    # ---- engine decision points ----
    _TRIGGER_CN = {
        "OnPlay": "登场时", "OnAttack": "攻击时", "OnReverseOpponent": "击倒时",
        "OnReversed": "被击倒时", "OnSentFromStageToWaitingRoom": "进入休息室时",
        "OnClimaxPlay": "高潮登场时", "StartMyEncorePhase": "再演阶段开始",
        "OnDamageCancel": "伤害取消时", "OnOtherAttacks": "其他角色攻击时",
        "OnTriggerCheck": "触发判定时", "OnTriggerCheckClimax": "触发高潮时",
        "OnEndOfAttack": "攻击结束时", "OnReversedInBattle": "战斗被击倒时",
        "OnUseThisCardsBackup": "助太刀使用时", "StartOpponentDrawPhase": "对手抽牌时",
        "OnSpecificClimaxPlay": "指定高潮登场时", "OnOtherFrontalAttacked": "其他角色被正面攻击时",
        "OnFrontalAttacked": "被正面攻击时", "OnOtherCharacterAttacks": "其他角色攻击时",
        "StartClockPhase": "时钟阶段开始", "Alarm": "闹钟", "起能力": "起能力",
        "事件效果": "事件效果", "换装Shift": "换装", "OnReversedOpponent": "击倒时",
        "OnOpponentReverse": "击倒对方时", "OnOpponentClimaxPlay": "对方高潮登场时",
        "OnOtherSentFromStageToWaitingRoom": "其他角色进入休息室时",
        "StartOpponentAttackPhase": "对手攻击阶段开始", "OnEndOfOtherCharactersAttack": "其他角色攻击结束时",
        "OnAttackDeclaration": "攻击宣言时",
    }

    def _src_title(self, ctx, default: str) -> str:
        """弹窗标题：触发来源（卡名）+ 触发原因（中文触发词）。"""
        src = getattr(ctx, "source", None)
        trig = (getattr(ctx, "trigger", "") or "").strip()
        if src is not None:
            cn = self._TRIGGER_CN.get(trig, trig)
            return (src.card.name + " " + cn).strip()
        return default

    def choose_cards(self, ctx, cards, nmin, nmax, prompt):
        infos = []
        for c in cards:
            info = self.app.card_info(c)
            # stage characters get a position label so the player can tell which
            # board slot the card corresponds to (e.g. UMP9's pick-a-character)
            if c.zone == "stage" and c.owner is not None:
                side = "我方" if c.owner is self.player else "对方"
                pos = next((p for p, x in c.owner.stage.items() if x is c), -1)
                if pos >= 0:
                    info["pos_label"] = f"{side}{_POS_NAMES.get(pos, '')}"
            infos.append(info)
        r = self._wait({"type": "choose", "prompt": prompt,
                        "src_title": self._src_title(ctx, "选择卡牌"),
                        "cards": infos, "min": nmin, "max": nmax})
        if not r or not isinstance(r, (list, tuple)):
            return []
        return [cards[i] for i in r if isinstance(i, int) and 0 <= i < len(cards)]

    # [UI-TRIG-2] 只有「触发检查」类事件才在询问窗里展示翻出的卡：其它触发
    # （OnPlay/OnAttack/Activate…）与触发检查无关，展示 last_trigger_info 会把上一轮
    # 攻击翻出的卡（甚至对方的）显示到无关窗口里。
    _TRIG_CHECK_EVENTS = ("OnTriggerCheck", "OnTriggerCheckClimax", "OnThisTriggerCheck")

    def _trigger_display_cards(self, ctx):
        """[UI-TRIG-1/2] 触发效果询问窗口要一并展示的卡图。

        仅当本次询问来自「触发检查」类事件、且触发检查记录属于**当前玩家自己**时，
        展示那一次翻出的卡（标签带玩家名）。对方那一次由反击确认窗口在自己的时机展示
        —— 双方各按各自触发时机显示，不混在同一窗口。
        返回 (infos, label)；不满足条件时返回 ([], "")。
        """
        trig = (getattr(ctx, "trigger", "") or "").strip()
        src = getattr(ctx, "source", None)
        if src is None or not trig:
            return [], ""
        base = trig.split()[0].split("|")[0]      # 兼容 'OnTriggerCheck RevealedLevel …'
        if base not in self._TRIG_CHECK_EVENTS:
            return [], ""
        ti = getattr(getattr(ctx, "game", None), "last_trigger_info", None) or {}
        who = (ti.get("player") or "").strip()
        me = getattr(getattr(ctx, "player", None), "name", "")
        if not who or (me and who != me):
            # 无记录，或记录属于对方 ⇒ 不在本窗口展示（对方时机另有窗口）
            return [], ""
        cards = []
        for ci in (ti.get("cards") or []):
            try:
                cards.append(self.app.card_info(ci))
            except Exception:
                pass
        if cards:
            return cards, "触发检查 · %s" % who
        try:
            return [self.app.card_info(src)], ""   # 只有记录没有卡时的兜底
        except Exception:
            return [], ""

    def ask_yes_no(self, ctx, prompt):
        # 标题用通用「执行效果」，触发来源（卡名+中文触发词）作为金色强调行放进框内
        src = getattr(ctx, "source", None)
        trig = (getattr(ctx, "trigger", "") or "").strip()
        if src is not None and trig:
            cn = self._TRIGGER_CN.get(trig, trig)
            prompt = "【%s · %s】\n%s" % (src.card.name, cn, prompt)
            title = "执行效果"
        else:
            title = "确认"
        # [UI-TRIG-1] 同一窗口内展示卡图：触发检查翻出的卡 + 发动效果的来源卡
        cards, clabel = self._trigger_display_cards(ctx)
        return bool(self._wait({"type": "yesno", "prompt": prompt,
                                "src_title": title, "cards": cards,
                                "card_label": clabel}))

    def choose_option(self, ctx, prompt, options, allow_cancel: bool = True):
        return self._wait({"type": "option", "prompt": prompt, "options": options,
                           "allow_cancel": allow_cancel,
                           "src_title": self._src_title(ctx, "选择")})

    def choose_order(self, ctx, titles, n):
        """自选顺序（『好きな順番で1回ずつ行う』）：弹窗列出选项，玩家按
        执行顺序依次点击（先点=先执行），全部选完交付顺序索引列表。"""
        return self._wait({"type": "seqorder", "titles": list(titles), "n": n,
                           "src_title": self._src_title(ctx, "选择执行顺序")})

    def choose_open_position(self, ctx, player, positions, ci):
        """Pick which open stage slot a character is dragged to (拖后)."""
        infos = [{"pos": pos, "label": _POS_NAMES.get(pos, str(pos))} for pos in positions]
        r = self._wait({"type": "pospick",
                        "prompt": f"选择 {ci.card.name} 要移动到的空位",
                        "src_title": self._src_title(ctx, "选择位置"),
                        "positions": infos,
                        "card": self.app.card_info(ci)})
        if isinstance(r, int) and r in positions:
            return r
        return positions[0]

    def choose_standby_slot(self, ctx, player, ci):
        """standby 效果放置选枞：5 枞均可选，已占枞选择后覆盖（旧卡送入控室）。
        返回 0..4 枞位。"""
        infos = []
        for pos in (0, 1, 2, 3, 4):
            occ = player.stage.get(pos)
            nm = occ.card.name if occ is not None else "空"
            infos.append({"pos": pos, "label": f"{_POS_NAMES.get(pos, str(pos))}·{nm}"})
        r = self._wait({"type": "pospick",
                        "prompt": f"选择 {ci.card.name} 横置放置的舞台枞"
                                  f"（已占枞将覆盖，旧卡送控室）",
                        "src_title": self._src_title(ctx, "选择位置"),
                        "positions": infos,
                        "card": self.app.card_info(ci)})
        if isinstance(r, int) and 0 <= r <= 4:
            return r
        return 0

    def choose_any_slot(self, ctx, player, ci):
        """效果「舞台の好きな枠に置く」（TAL/S126-076 等）：5 枞均可选，
        已占枞选择后覆盖（旧卡送控室）；与 standby 同裁定。返回 0..4。"""
        infos = []
        for pos in (0, 1, 2, 3, 4):
            occ = player.stage.get(pos)
            nm = occ.card.name if occ is not None else "空"
            infos.append({"pos": pos, "label": f"{_POS_NAMES.get(pos, str(pos))}·{nm}"})
        r = self._wait({"type": "pospick",
                        "prompt": f"选择 {ci.card.name} 放置的舞台枞"
                                  f"（已占枞将覆盖，旧卡送控室）",
                        "src_title": self._src_title(ctx, "选择位置"),
                        "positions": infos,
                        "card": self.app.card_info(ci)})
        if isinstance(r, int) and 0 <= r <= 4:
            return r
        return 0

    def choose_level_up_card(self, bottom7):
        infos = [self.app.card_info(c) for c in bottom7]
        # 升级后仍留在时计区的卡（第 8+ 张）一并展示，供玩家决定选哪张进等级区
        rem = getattr(self.game, "_levelup_remaining", None) or []
        r = self._wait({"type": "levelup", "src_title": "升级",
                        "cards": infos,
                        "remaining": [self.app.card_info(c) for c in rem]})
        # dialog delivers a list like [i]; normalize to an int index
        if isinstance(r, (list, tuple)) and len(r) == 1:
            r = r[0]
        if not isinstance(r, int) or not (0 <= r < len(bottom7)):
            return bottom7[0]
        return bottom7[r]

    def choose_discard(self, player, need: int):
        """结束阶段手牌超限：弹窗多选要弃掉的卡（返回 CardInstance 列表）。"""
        r = self._wait({"type": "choose", "src_title": "结束阶段",
                        "prompt": f"手牌超出上限（{player.max_hand_size}），请选择要弃掉的 {need} 张",
                        "cards": [self.app.card_info(c) for c in player.hand],
                        "min": need, "max": need})
        if isinstance(r, (list, tuple)):
            return [player.hand[i] for i in r
                    if isinstance(i, int) and 0 <= i < len(player.hand)]
        return []

    def decide_mulligan(self, game, player):
        # flag who goes first (game.turn_player is the first player)
        is_first = game.turn_player is player
        r = self._wait({"type": "mulligan", "src_title": "置换",
                        "is_first": is_first,
                        "cards": [self.app.card_info(c) for c in player.hand]})
        if not r:
            return []
        return [player.hand[i] for i in r if isinstance(i, int) and 0 <= i < len(player.hand)]

    def decide_clock(self, game, player):
        r = self._wait({"type": "clock", "src_title": "时钟阶段",
                        "cards": [self.app.card_info(c) for c in player.hand],
                        "clock_count": len(player.clock)})
        # 协议：手牌选择弹窗统一交付下标列表（[i] 单选；[]=未选=跳过）；
        # 个别路径直接交付 int —— 两者都静默归一；仅多元素（真正歧义）才告警
        if isinstance(r, (list, tuple)):
            if len(r) > 1:
                game.log(f"[警告] 时钟阶段收到多元素列表答案 {r!r}（单选应 ≤1）")
            r = r[0] if r else None
        self._clock_pick = r
        if isinstance(r, int) and 0 <= r < len(player.hand):
            self._record({"op": "clock", "card": player.hand[r].card_id})
        return r is not None

    def choose_clock_card(self, game, player):
        idx = getattr(self, "_clock_pick", None)
        if isinstance(idx, (list, tuple)):
            idx = idx[0] if idx else None
        if not isinstance(idx, int):
            return None
        if 0 <= idx < len(player.hand):
            return player.hand[idx]
        return None

    def decide_encore(self, game, player, ci):
        return bool(self._wait({"type": "encore", "src_title": "再演",
                                "card": self.app.card_info(ci),
                                "stock": len(player.stock)}))

    def notify(self, ctx, title: str, message: str):
        """退場理由などの説明通知（OK のみの弹窗）。"""
        try:
            self._wait({"type": "notice", "title": title, "message": message})
        except Exception:
            pass

    def do_main_phase(self, game, player):
        self.game = game
        player._end_main_phase = False   # 每回合主阶开始重置（效果可结束主阶）
        from .abilities import refresh_continuous, trigger_auto, play_event_ability, use_act_ability
        from .battle import _flush_event_queue
        while not game.game_over():
            # 效果结束主阶（EndMainPhase：あなたのメインフェイズを終了しアンコールへ）
            if getattr(player, "_end_main_phase", False):
                break
            # 玩家上一步操作产生的再演/退场事件即时处理（不推迟到阶段结束）
            _flush_event_queue(game)
            refresh_continuous(player)
            refresh_continuous(game.other(player))
            hand = [self.app.card_info(c) for c in player.hand]
            stage = self.app.stage_info(player)
            acts = []
            for pos in ALL_STAGE:
                ci = player.stage[pos]
                if ci is not None:
                    act_idx = 0
                    for ai, ab in enumerate(ci.card.abilities):
                        if ab.kind == "act":
                            cost_txt = ""
                            if ab.cost:
                                parts = []
                                for st in ab.cost:
                                    if st.op == "PayStock":
                                        parts.append(f"{st.args[0] if st.args else 1}费")
                                    else:
                                        parts.append(st.op)
                                cost_txt = "[" + " ".join(parts) + "] "
                            acts.append({"pos": pos, "idx": act_idx, "name": ci.card.name,
                                         "text": (cost_txt + (ab.text or ab.trigger or ""))[:120]})
                            act_idx += 1
            r = self._wait({"type": "main", "hand": hand, "stage": stage, "acts": acts})
            if not isinstance(r, dict):
                continue   # stray result (e.g. dialog residue): ignore this turn
            a = r.get("action")
            if a == "play":
                hidx, pos = r["hand"], r["pos"]
                if 0 <= hidx < len(player.hand) and 0 <= pos <= 4:
                    ci = player.hand[hidx]
                    if ci.card.is_character and game.play_character(player, ci, pos):
                        self._record({"op": "play", "card": ci.card_id, "pos": pos})
                        # 覆盖退场效果与新卡登场效果同时触发（可自排顺序）
                        old = getattr(game, "last_covered", None)
                        game.last_covered = None
                        from .abilities import fire_cover_and_play
                        fire_cover_and_play(game, player, old, ci, self)
                        # other stage characters react to a card being played
                        # from hand (e.g. The Future Demon markers Career Aki)
        # 批 NP-3：此处原有一次显式广播 `trigger_auto(..., "OnOtherPlayedNormally",
        # source=None)`，但上面的 fire_cover_and_play 已用**正确参数**
        # （source=new_ci, extra={"target": new_ci}）广播过该事件 ⇒ 那次既重复
        # 又因 source=None 使 PlayedCardNoMarker 等条件恒假（日志表现为同一条能力
        # 连打两条「未执行（条件不满足）」）。故删除。
                        continue
            elif a == "event":
                hidx = r["hand"]
                if 0 <= hidx < len(player.hand):
                    ci = player.hand[hidx]
                    if ci.card.is_event:
                        if play_event_ability(game, player, ci, self):
                            self._record({"op": "event", "card": ci.card_id})
                            continue
                        # engine already logged the exact reason; surface a
                        # visible hint on the UI thread as well
                        try:
                            self.app.root.after(
                                0, lambda name=ci.card.name: self.app.hint.configure(
                                    text=f"无法使用 {name}：条件不满足，原因见日志"))
                        except Exception:
                            pass
                        continue
            elif a == "act":
                pos, abi = r["pos"], r["idx"]
                ci = player.stage[pos]
                if ci is not None:
                    acts_now = [ab for ab in ci.card.abilities if ab.kind == "act"]
                    if 0 <= abi < len(acts_now) and use_act_ability(game, player, ci, self, abi):
                        self._record({"op": "act", "pos": pos, "idx": abi,
                                      "card": ci.card_id})
                        continue
                    # engine already logged the exact reason; surface a visible
                    # hint (esp. conditional act: レベルN以上で得る【起】条件不满足)
                    try:
                        self.app.root.after(
                            0, lambda name=ci.card.name: self.app.hint.configure(
                                text=f"无法使用 {name} 的起能力：条件不满足或费用不足，原因见日志"))
                    except Exception:
                        pass
                    continue
            elif a == "move":
                frm, to = r["from"], r["to"]
                if 0 <= frm <= 4 and 0 <= to <= 4 and player.stage[frm] is not None:
                    if player.stage[to] is not None:
                        other = player.stage[to]
                        player.stage[to] = player.stage[frm]
                        player.stage[frm] = other
                    else:
                        player.stage[to] = player.stage[frm]
                        player.stage[frm] = None
                    self._record({"op": "move", "from": frm, "to": to})
            elif a == "end":
                self._record({"op": "end"})
                return

    def do_climax_phase(self, game, player):
        from .abilities import trigger_auto
        # CX 阶段开始效果（StartClimaxPhase）：无需发动高潮卡也触发
        # （THP/S130-060 等「あなたのCXフェイズの始めに」）
        try:
            trigger_auto(game, player, "StartClimaxPhase", controller=self)
        except Exception:
            pass
        # 然后让玩家选择是否打 CX（StartClimaxPhase 的弹窗已先结算，不嵌套）
        hand = [self.app.card_info(c) for c in player.hand]
        # 颜色条件不满足的高潮卡：弹窗置灰不可选（色条件：等级区或时钟区有同色卡）
        disabled = {c.card_id for c in player.hand
                    if c.card.is_climax and not player.can_play_card(c)}
        r = self._wait({"type": "climax", "src_title": "高潮阶段", "cards": hand,
                        "disabled_ids": disabled})
        if isinstance(r, (list, tuple)):
            r = r[0] if r else None
        if isinstance(r, int) and 0 <= r < len(player.hand):
            ci = player.hand[r]
            if ci.card.is_climax:
                game.move_to(ci, "climaxarea")
                try:
                    from .abilities import refresh_continuous  # noqa: WPS433
                    refresh_continuous(player)
                    refresh_continuous(game.other(player))
                except Exception:
                    pass
                self._record({"op": "climax", "card": ci.card_id})
                trigger_auto(game, player, "OnClimaxPlay", source=ci,
                             extra={"target": ci}, controller=self,
                             include_memory=True)   # 记忆区能力（如 IDW）

    def declare_attack(self, game, player):
        from .abilities import refresh_continuous
        refresh_continuous(player)
        refresh_continuous(game.other(player))
        attackers = []
        for pos in CENTER_STAGE:
            ci = player.stage[pos]
            if ci is not None and ci.state == "stand":
                facing = game.front_facing(player, pos)
                info = self.app.card_info(ci)
                info["pos"] = pos
                info["facing"] = self.app.card_info(facing) if facing else None
                attackers.append(info)
        # 後列直接攻击（BackRowDirectAttack 授予，BD/W125-085）：后列站立且带标记的
        # 卡也可被选作攻击者；后列无正对角色 → 攻击按直接攻击结算（无 facing）
        for pos in BACK_STAGE:
            ci = player.stage[pos]
            if ci is not None and ci.state == "stand" \
                    and getattr(ci, "_backrow_direct_ok", False):
                info = self.app.card_info(ci)
                info["pos"] = pos
                info["facing"] = None
                attackers.append(info)
        r = self._wait({"type": "attack", "src_title": "攻击阶段", "attackers": attackers})
        if not isinstance(r, dict):
            return None
        pos = r["pos"]
        atype = r.get("type")
        ci = player.stage[pos]
        if ci is None:
            return None
        if game.front_facing(player, pos) is None:
            self._record({"op": "attack", "pos": pos, "type": "direct"})
            return (ci, "direct")
        self._record({"op": "attack", "pos": pos, "type": atype})
        return (ci, atype)

    def choose_encore_event(self, ctx, events: list) -> int:
        """处理队列（同时触发的自效果/再演）自选顺序：显示各事件对应卡的
        卡图，点击选择。events: [{"card": CardInstance, "label": str}, ...]；
        返回选中索引，len(events) 表示"全部按默认顺序"。"""
        infos = [{"id": e["card"].card_id, "name": e["card"].name,
                  "label": e.get("label", "")} for e in events]
        r = self._wait({"type": "encore_order", "events": infos,
                        "src_title": "处理队列：选择处理顺序"})
        if isinstance(r, int) and 0 <= r <= len(events):
            return r
        return len(events)

    def show_damage(self, info: dict):
        """伤害序列确认窗口：伤害数、来源（名称+攻击/效果）、翻牌与结果。"""
        self._wait({"type": "damage", "info": info, "src_title": "伤害序列"})

    def choose_exchange(self, deck_cards: list, hand_cards: list):
        """风潮交换（如维克托）：玩家分别选择卡组侧与手牌侧要交换的卡。
        返回 (deck_pick列表, hand_pick列表)；无可用交换/点结束返回 None。"""
        if not deck_cards and not hand_cards:
            return None
        r = self._wait({"type": "exchange",
                        "src_title": "风潮交换",
                        "deck": [self.app.card_info(c) for c in deck_cards],
                        "hand": [self.app.card_info(c) for c in hand_cards]})
        if not isinstance(r, dict):
            return None
        dp = [deck_cards[i] for i in r.get("deck", []) if isinstance(i, int) and 0 <= i < len(deck_cards)]
        hp = [hand_cards[i] for i in r.get("hand", []) if isinstance(i, int) and 0 <= i < len(hand_cards)]
        if not dp and not hp:
            return None
        return dp, hp

    def use_counter(self, game, player, attacker, defender):
        from .abilities import _has_special_effect, backup_of, _card_has_any_special, _ATT_BACKUP_BLOCK_MARKS
        if _has_special_effect(player, "CannotUseBackup"):
            game.log(f"[反击] {player.name} 因场上的限制效果无法使用助太刀")
            return False
        if attacker is not None and _card_has_any_special(attacker, _ATT_BACKUP_BLOCK_MARKS):
            # 攻击方（被反擊對象）带阻止标记（相手は助太刀/事件+助太刀をプレイできない）
            game.log(f"[反击] {player.name} 被 {attacker.card.name} 的场上效果限制无法使用助太刀")
            return False
        if "BlockOpponentBackup" in getattr(game, "block_opp", set()) \
                and player is not game.turn_player:
            game.log(f"[反击] {player.name} 本回合被限制无法使用助太刀")
            return False
        backups = []
        for i, c in enumerate(player.hand):
            b = backup_of(game, player, c)
            if b is not None:
                backups.append({"hand": i, "card": self.app.card_info(c),
                                "power": b[0]})
        # always ask (counter step); "不使用" if no backup available
        # 附上对方（攻击方）本次触发检查信息：翻到的卡 + 触发结果，随反击确认显示
        trig = getattr(game, "last_trigger_info", None)
        trig_cards = []
        if trig and trig.get("cards"):
            for ci in trig["cards"]:
                trig_cards.append(self.app.card_info(ci))
        r = self._wait({"type": "counter", "src_title": "反击步骤",
                        "attacker": self.app.card_info(attacker),
                        "attacker_soul": getattr(attacker, "soul", 0),
                        "defender": self.app.card_info(defender), "backups": backups,
                        "attack_trigger": {"cards": trig_cards,
                                           "results": (trig or {}).get("results", []),
                                           "outcomes": (trig or {}).get("outcomes", [])},
                        "cards": [self.app.card_info(c) for c in player.hand]})
        if isinstance(r, (list, tuple)):
            r = r[0] if r else None
        if isinstance(r, int) and 0 <= r < len(player.hand):
            ci = player.hand[r]
            b = backup_of(game, player, ci)
            if b is not None:
                bx, blv, bcost = b
                if game.pay_stock(player, bcost or 0):
                    player.hand.remove(ci)
                    ci.zone = "waitingroom"
                    player.waiting_room.append(ci)
                    defender.power_bonus += bx
                    from .abilities import refresh_continuous, trigger_auto
                    trigger_auto(game, player, "OnUseThisCardsBackup", source=ci,
                                 controller=self, extra={"target": defender})
                    # OnUseAnyBackup = 任意助太刀使用：source=None 全池收集
                    trigger_auto(game, player, "OnUseAnyBackup", source=None,
                                 controller=self, extra={"target": defender})
                    refresh_continuous(player)
                    # 使用助太刀：攻击方（对方）确认
                    from .effects import EffectContext as _EC
                    atk_ctrl = (game.controller_p2 if attacker.owner is game.players[1]
                                else getattr(game, "controller_p1", None))
                    if atk_ctrl is not None:
                        try:
                            atk_ctrl.ask_yes_no(
                                _EC(game, game.other(player), attacker, atk_ctrl),
                                f"对方使用助太刀 {ci.card.name}（+{bx}）")
                        except Exception:
                            pass
                    return True
        return False

    def show_flipped(self, title: str, cards: list):
        """Show revealed/flipped cards in a popup (auto_pick skips it). The
        popup auto-closes when the next decision dialog is rendered."""
        app = self.app
        if app.auto_pick or not cards:
            return
        win = app._popup(title)
        frame = tk.Frame(win, bg="#1a1d24", padx=12, pady=8)
        frame.pack(fill="both", expand=True)
        tk.Label(frame, text=f"{title}（{len(cards)} 张）", bg="#1a1d24", fg="#ffffff",
                 font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(pady=(0, 6))
        grid = tk.Frame(frame, bg="#1a1d24")
        grid.pack()
        per_row, size = app._grid_metrics(len(cards))
        for i, ci in enumerate(cards):
            cell = tk.Frame(grid, bg="#2d3342", bd=1, relief="groove")
            cell.grid(row=i // per_row, column=i % per_row, padx=4, pady=4, sticky="n")
            photo = app._photo(ci.card_id, size)
            if photo:
                lbl = tk.Label(cell, image=photo, bg="#2d3342")
                cell.image = photo
                app._keep(photo)
            else:
                lbl = tk.Label(cell, text=ci.card.name[:8], bg="#2d3342", fg="#e8e8ea",
                               width=max(9, size // 8), height=max(6, size // 14))
            lbl.pack()
            tk.Label(cell, text=ci.card.name, bg="#2d3342", fg="#9aa0ad",
                     font=("Microsoft YaHei", max(SZ(11), 7)), wraplength=size).pack()
            for w in (cell, lbl):
                w.bind("<Button-3>",
                       lambda e, c=ci: app._show_card_detail(c, return_to=(e.x_root, e.y_root)))
        tk.Button(frame, text="关闭", command=win.destroy, bg="#39415a", fg="#e8e8ea",
                  bd=0, padx=22, pady=6, font=("Microsoft YaHei", max(SZ(11), 7))).pack(pady=10)
        # register for auto-close when the next decision dialog renders
        app._display_windows.append(win)
        app._show_popup(win)

    def confirm_flipped(self, title: str, cards: list):
        """Show the revealed trigger-check card and WAIT for the player to
        confirm before the attack flow continues (cards without trigger icons)."""
        infos = [self.app.card_info(c) for c in cards]
        r = self._wait({"type": "confirm_flipped", "title": title, "cards": infos,
                        "src_title": "触发检查"})
        if not r:
            return
        if isinstance(r, list):
            return [cards[i] for i in r if isinstance(i, int) and 0 <= i < len(cards)]
        return None

    def reveal_up_to(self, cards: list, max_n: int, prompt: str) -> int:
        """Interactive 'reveal up to N' dialog: the player flips cards one by
        one (翻开) and stops with 结束; returns how many were revealed."""
        infos = [self.app.card_info(c) for c in cards]
        r = self._wait({"type": "reveal", "max": max_n, "prompt": prompt,
                        "src_title": "检视卡组", "cards": infos})
        if isinstance(r, int) and 0 <= r <= max_n:
            return r
        return max_n

    def reorder_cards(self, cards: list):
        """Let the player reorder the revealed cards on top of the deck (from
        top to bottom). Returns the reordered list; original order if declined."""
        infos = [self.app.card_info(c) for c in cards]
        r = self._wait({"type": "reorder", "src_title": "重排卡组顶", "cards": infos})
        if isinstance(r, (list, tuple)) and len(r) == len(cards) \
                and all(isinstance(i, int) and 0 <= i < len(cards) for i in r):
            return [cards[i] for i in r]
        return list(cards)

    def choose_number(self, max_n: int) -> int:
        """Ask the player for a number in 0..max_n (ChooseNumber / marker split)."""
        r = self._wait({"type": "choose_number", "src_title": "选择数字", "max": max_n})
        if isinstance(r, int) and 0 <= r <= max_n:
            return r
        return 0

    def ask_number(self, prompt, nmin=0, nmax=99):
        """宣言数字（AskDeclaredNumber「0か1か2を宣言」/ GuessHandCX 等决策点）：
        弹窗在 nmin..nmax 之间选一个数（本地 GUI 桥接；引擎调用处未传 ctx，
        标题用通用文案）。"""
        r = self._wait({"type": "choose_number", "src_title": "宣言数字",
                        "prompt": str(prompt), "min": int(nmin), "max": int(nmax)})
        if isinstance(r, int) and nmin <= r <= nmax:
            return r
        return int(nmin)


# ===========================================================================
# TkApp
# ===========================================================================
def _detail_scope_note(ab, ctx=None, ci=None):
    """卡牌详情「引擎命令流」视图的**生效条件标记**（批 UI-1）＋**当前是否生效**（批 UI-2）。

    - 结构层推导（总是）：body 内所有 `If` 条件串 + `memory_only` + 卡文 `CXコンボ` ⇒ 中文标签。
    - 运行时判定（传入 ctx 时）：对该能力**顶层** `If` 条件逐个 `_eval`，全真 ⇒ `✔ 当前生效`，
      否则 ⇒ `✘ 当前未生效`。纯展示，不参与引擎判定；无标记时返回空串（详情框不显示该行）。
    """
    def _g(x, k, d=None):
        if isinstance(x, dict):
            return x.get(k, d)
        return getattr(x, k, d)

    tops = [s for s in (_g(ab, "body", []) or [])
            if (_g(s, "op", "") or "") == "If"]
    conds = []
    stack = list(_g(ab, "body", []) or [])
    while stack:
        st = stack.pop()
        if (_g(st, "op", "") or "") == "If":
            conds.extend(str(a) for a in (_g(st, "args", []) or []))
        stack.extend(_g(st, "children", []) or [])
    j = " && ".join(conds)
    txt = _g(ab, "text", "") or ""
    tags = []
    if _g(ab, "memory_only", False):
        tags.append("仅此卡在思出区时生效")
    if "PlayedThisTurn" in j:
        tags.append("仅登场回合")
    if "MyTurn" in j:
        tags.append("仅我方回合")
    elif "OpponentTurn" in j:
        tags.append("仅对方回合")
    if "InLocation memory" in j:
        tags.append("此卡需在思出区")
    if any(k in j for k in ("MemoryHasName", "CardsInMemory", "DistinctNamesInMemory",
                            "OpponentCardsInMemory")):
        tags.append("思出区条件")
    # 批 UI-9：联动附加条件改由状态框显示在「能力X」处（见 _render_effect），不再进 tags。
    if any(k in j for k in ("OtherCharsWithTrait", "MyCharsWithTrait", "AllMyCharsHaveTrait")):
        tags.append("己方配置条件")
    if "Compare MyLevel" in j:
        tags.append("等级条件")

    # 运行时：顶层条件是否全部满足
    live = None
    if ctx is not None and tops:
        try:
            from .effects import _eval
            live = True
            for s in tops:
                c = " ".join(str(a) for a in (_g(s, "args", []) or []))
                if not c:
                    continue
                if not _eval(ctx, c, that=ci):
                    live = False
                    break
        except Exception:
            live = None

    parts = []
    if live is True:
        parts.append(u"\u2714 当前生效")
    elif live is False:
        parts.append(u"\u2718 当前未生效")
    if tags:
        parts.append(u"生效条件(" + u"、".join(tags) + u")")
    if not parts:
        return ""
    return u" ｜ ".join(parts)


class TkApp:
    # sizes (frames hug the card art; enlarged to fill the window height)
    SLOT_W, SLOT_H = 148, 206        # front/back slots (full art, WS ratio 0.718)
    LAND_W, LAND_H = 122, 84         # landscape slots (climax)
    # memory zone: same width as a front slot; the rotated (landscape) art uses
    # the same displayed width as a rested front-row card (SLOT_W-8), so its
    # height follows the card ratio
    MEMORY_W = SLOT_W
    MEMORY_H = max(84, round((SLOT_W - 8) * (SLOT_W / SLOT_H))) + 18
    DECK_W, DECK_H = 148, 206        # deck / waiting room (full card art)
    LEVEL_W, LEVEL_H = 120, 120      # level zone: vertical stack of rotated (landscape) cards
    CLOCK_W, CLOCK_H = 460, 92       # clock zone: up to 7 portrait cards in a row
    STOCK_W, STOCK_H = 110, 170      # stock zone (left column): stacked horizontal card backs
    HAND_W = 110                     # hand card width in the left column

    def __init__(self, cards: dict, decks: dict, img_index: CardImageIndex, root=None):
        global UI_SCALE
        self.cards = cards
        self.decks = decks
        self.img_index = img_index
        self.pending_q: queue.Queue = queue.Queue()
        self.result_q: queue.Queue = queue.Queue()
        self._pending_handler = None
        self._selecting_hand = {}
        self._main_sel_hand = None
        self._move_from = None
        self._selected_slot = None     # (key, i) currently highlighted
        self._redraw_requested = False
        self.auto_pick = False         # auto-answer dialogs (used by automated tests)
        self._question_windows: list = []   # open modal question dialogs
        self._open_windows: list = []   # all live popups, in opening order (side-by-side layout)
        self._display_windows: list = []   # auto-closing reveal popups (show_flipped)
        self._session_stopped = False   # set when a match stops (menu/restart)

        # 复用外部 root（启动进度窗已创建 Tk 实例时传入，避免二次 Tk()）
        self.root = root if root is not None else tk.Tk()
        self.root.title("黑白双翼 · 桌面对战")
        # 窗口可自由缩放（放大/缩小）；窗口大小变化（拖动/最大化/还原）时
        # 按新高度重算 scale。一次性设置：不能在 _apply_scale 里重复调用——
        # 窗口处于最大化状态时调用 wm resizable 会把系统还原矩形重置为当前
        # （最大化）尺寸，导致点还原后窗口无法回到原大小（"最大化→还原失败"）
        try:
            self.root.resizable(True, True)
        except Exception:
            pass
        try:
            self.root.bind("<Configure>", self._on_win_configure, add="+")
        except Exception:
            pass
        # 注意：不能对 root 调用 pack_propagate/grid_propagate(False)——顶层
        # 窗口的 propagate 会锁死 winfo_reqheight（内容请求尺寸失真），破坏
        # 缩放二次修正；窗口尺寸由 _on_scale_rebuild 的重建后 geometry 恢复
        # 控制（Toplevel 会自动跟随内容请求调整窗口，重建后重新固定即可）
        # DPI 感知：必须在第一个窗口创建后立即设置——否则 4K 主屏开启显示缩放
        # （如 150%）时 tkinter 按逻辑分辨率工作，winfo_screenheight 返回逻辑高
        # （1440），窗口被限制 1430 高，棋盘内容（1431+）底部信息栏被窗口裁掉。
        try:
            import ctypes
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_DPI_AWARE
            except Exception:
                try:
                    ctypes.windll.user32.SetProcessDPIAware()
                except Exception:
                    pass
        except Exception:
            pass
        # DPI 因子：系统显示缩放（物理/逻辑），SZ/窗口尺寸用它保持物理观感
        global DPI_FACTOR
        try:
            DPI_FACTOR = self.root.winfo_fpixels("1i") / 96.0
            if DPI_FACTOR < 1.0 or DPI_FACTOR > 4.0:
                DPI_FACTOR = 1.0
        except Exception:
            DPI_FACTOR = 1.0
        # 分辨率自适应：计算缩放因子并写入全局（供 SZ() 与各页面共用）。
        # 高度用工作区（不含任务栏），与窗口几何保持一致
        try:
            vsh = self.root.winfo_vrootheight() or self.root.winfo_screenheight()
        except Exception:
            vsh = self.root.winfo_screenheight()
        try:
            self.scale = compute_ui_scale(self.root.winfo_screenwidth(), vsh)
        except Exception:
            self.scale = 1.0
        self._apply_scale()
        self.root.configure(bg="#1a1d24")
        self.opp_slots = {}
        self.my_slots = {}
        self.opp_frames = {}
        self.my_frames = {}
        self.opp_slot_info = {}
        self.my_slot_info = {}
        self._slot_chars = {}            # 舞台格子当前卡（标识物金框恢复用）
        self.hand_photos = []
        self.layout_built = False
        self.root.after(60, self._process_pending)
        # 初始位置：屏幕正中（其后尺寸变化不再重置位置）
        self.center_root()

    def center_root(self, w: Optional[int] = None, h: Optional[int] = None) -> None:
        """把主窗口移到屏幕正中（初始位置；2026-09-10 用户裁定）。
        窗口尚未映射时用请求尺寸估算；最大化状态下不设置（避免改写系统还原矩形）。
        之后运行时改变尺寸（缩放/高度贴合）只给 WxH，不会重置位置。"""
        r = self.root
        try:
            r.update_idletasks()
            # 只取当前窗口尺寸用于算位置，**不设置尺寸**（尺寸由既有布局/缩放逻辑决定；
            # 这里若参与设尺寸会把窗口拉成异常大小，且随后布局收缩会让位置失真）
            rw = int(w or 0) or int(r.winfo_width() or 0)
            rh = int(h or 0) or int(r.winfo_height() or 0)
            if rw < 200 or rh < 200:
                rw = int(r.winfo_reqwidth() or 0) or rw
                rh = int(r.winfo_reqheight() or 0) or rh
            # 主屏尺寸：用**物理**像素（Tk 的 winfo_screen* 在 150% 缩放下返回逻辑值
            # 2560x1440，而窗口坐标是物理 3840x2160——按逻辑值算居中会落到左上角）
            try:
                from .screenutil import physical_screen_size
                sw, sh = physical_screen_size(r)
            except Exception:
                sw, sh = 0, 0
            if sw <= 0 or sh <= 0:
                sw = r.winfo_screenwidth()
                sh = r.winfo_screenheight()
            try:
                if str(r.state()) == "zoomed":
                    return
            except Exception:
                pass
            # 尺寸不可信（未布局）：退化为屏幕 60%；超出屏幕：clamp 进屏幕
            # （否则窗口比屏幕大时"居中"会把内容顶出屏幕外，视觉上偏下）
            if rw < 200:
                rw = int(sw * 0.6)
            if rh < 200:
                rh = int(sh * 0.6)
            max_w = max(200, sw - 20)
            max_h = max(200, sh - 60)     # 留出任务栏空间
            if rw > max_w or rh > max_h:
                rw = min(rw, max_w)
                rh = min(rh, max_h)
                r.geometry("%dx%d" % (rw, rh))
                try:
                    r.update_idletasks()
                except Exception:
                    pass
            x = max(0, (sw - rw) // 2)
            y = max(0, (sh - rh) // 2)
            # 装饰尺寸探测：Tk 的 "+x+y" 定位的是框架窗口（实测与 GetWindowRect 同语义），
            # 因此按整窗（含标题栏/边框）尺寸居中即可，不再叠加装饰偏移。
            try:
                import ctypes
                import ctypes.wintypes as _wt
                _u = ctypes.windll.user32
                _hwnd = int(r.winfo_id())
                # winfo_id 是客户区句柄：先试父窗口（带标题栏/边框的框架）
                _cands = []
                try:
                    _par = _u.GetParent(_hwnd)
                    if _par:
                        _cands.append(_par)
                except Exception:
                    pass
                _cands.append(_hwnd)
                _fw = _fh = 0
                for _h in _cands:
                    _r2 = _wt.RECT()
                    if not _u.GetWindowRect(_h, ctypes.byref(_r2)):
                        continue
                    _w2 = int(_r2.right - _r2.left)
                    _h2 = int(_r2.bottom - _r2.top)
                    # 取装饰尺寸最完整者（框架窗口尺寸 > 客户区）
                    if _w2 * _h2 > _fw * _fh:
                        _fw, _fh = _w2, _h2
                # Tk 的 "+x+y" 定位的是框架窗口（与 GetWindowRect 同语义），按整窗尺寸居中
                if _fw >= rw and _fh >= rh:
                    x = max(0, (sw - _fw) // 2)
                    y = max(0, (sh - _fh) // 2)
            except Exception:
                pass
            r.geometry("+%d+%d" % (x, y))
        except Exception:
            pass


    def center_popup(self, win) -> None:
        """[CONSOLE-2] 把独立工具窗摆到屏幕正中（与 center_root 同一套物理像素口径）。

        Tk 的 `winfo_screenwidth/height` 在 150% 缩放下返回**逻辑**值，而窗口坐标是**物理**
        像素 ⇒ 直接用它会偏左上；这里优先用 `screenutil.physical_screen_size`，与主窗口一致。
        """
        try:
            win.update_idletasks()
            w = int(win.winfo_width() or 0) or int(win.winfo_reqwidth() or 0)
            h = int(win.winfo_height() or 0) or int(win.winfo_reqheight() or 0)
            try:
                from .screenutil import physical_screen_size
                sw, sh = physical_screen_size(win)
            except Exception:
                sw, sh = 0, 0
            if sw <= 0 or sh <= 0:
                sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
            x = max(0, (sw - w) // 2)
            y = max(0, (sh - h) // 2)
            win.geometry("+%d+%d" % (x, y))
        except Exception:
            pass


    def _apply_scale(self, scale: Optional[float] = None):
        """应用缩放因子：更新全局 UI_SCALE、棋盘/手牌/区域实例尺寸与窗口几何。
        scale 缺省时沿用 self.scale（供启动与运行中切换档位共用）。"""
        global UI_SCALE
        old_scale = self.scale
        if scale is not None:
            self.scale = scale
        UI_SCALE = self.scale
        # 缩放因子实际变化：旧尺寸的卡图缓存全部失效（避免残留/错乱/卡顿）。
        # 仅在值变化时清空——窗口拖动停止但 scale 未变（阈值内）不应清缓存，
        # 否则下次渲染全部未命中→同步重解码→卡顿（"切换系列/翻页突然卡"）。
        if abs(self.scale - old_scale) > 1e-9:
            try:
                if getattr(self, "_photo_cache", None):
                    self._photo_cache = {}
            except Exception:
                pass
        # 覆盖类常量：基准设计尺寸 × 缩放因子（棋盘/手牌/区域布局用）
        self.SLOT_W, self.SLOT_H = SZ(148), SZ(206)
        self.LAND_W, self.LAND_H = SZ(122), SZ(84)
        self.MEMORY_W = self.SLOT_W
        self.MEMORY_H = max(SZ(84), round((self.SLOT_W - SZ(8)) * (self.SLOT_W / self.SLOT_H))) + SZ(18)
        self.DECK_W, self.DECK_H = self.SLOT_W, self.SLOT_H
        self.LEVEL_W, self.LEVEL_H = SZ(120), SZ(120)
        self.CLOCK_W, self.CLOCK_H = SZ(460), SZ(92)
        self.STOCK_W, self.STOCK_H = SZ(110), SZ(170)
        self.HAND_W = SZ(110)
        self.HAND_ART_W, self.HAND_ART_H = SZ(110), SZ(153)
        # 注意：resizable/bind 只应在初始化时设置一次，不能放这里每次调用——
        # 窗口处于最大化状态时调用 wm resizable 会把系统还原矩形重置为当前
        # （最大化）尺寸，导致点还原后窗口无法回到原大小（"最大化→还原失败"）。
        # 二者已移到 TkApp.__init__（root 创建后一次性设置）。

    def _on_win_configure(self, e):
        """窗口大小/位置变化：仅尺寸变化才重算 scale（拖动中频繁触发——
        取消上次定时，停止 250ms 后才重算/重建，防抖避免连续重建抖动）。
        仅移动（跨屏拖动、挪位置）不触发——内容不随窗口位置跳变。"""
        try:
            if getattr(e, "widget", None) is not self.root:
                return
            now = (e.width, e.height)
            prev = getattr(self, "_win_cfg_size", None)
            if prev is not None and prev == now:
                return   # 尺寸未变（窗口移动/跨屏）→ 内容不缩放
            self._win_cfg_size = now
            prev_after = getattr(self, "_win_cfg_after", None)
            if prev_after is not None:
                try:
                    self.root.after_cancel(prev_after)
                except Exception:
                    pass
            self._win_cfg_after = self.root.after(250, self._fit_scale_to_window)
        except Exception:
            pass

    def _retry_rebuild(self):
        """缩放重建被未决决策弹窗挡住时延后重试（弹窗关闭后自动补做缩放）。"""
        self._retry_fit = getattr(self, "_retry_fit", 0) + 1
        if self._retry_fit <= 8:
            self.root.after(400, self._fit_scale_to_window)

    def _fit_scale_to_window(self):
        """按窗口当前高度重算缩放因子：内容恰好填满窗口（放大窗口→内容放大，
        缩小→内容缩小）。用比例自适应（不依赖固定基准）：目标 scale =
        当前 scale × 窗口高度 / 当前内容实际高度——任何字体/DPI/布局都精确贴合，
        无留白无裁切。必要时重建棋盘布局。"""
        global DPI_FACTOR
        try:
            if not getattr(self, "layout_built", False):
                # 开始页/编辑器/联机设置页等非棋盘界面：仍按窗口高度更新
                # scale（最大化/还原时内容档位跟随），并重建当前界面——
                # 独立缩放，不必等进入棋盘后 scale 才生效
                h = self.root.winfo_height()
                if h < 300:
                    return
                base_h = getattr(self, "_fit_base_h", _BASE_H_FULL)
                target = max(0.33, min(h / (base_h * DPI_FACTOR), 2.0))
                if abs(target - self.scale) > 0.001:
                    self._apply_scale(target)
                    rebuild = getattr(self, "_on_scale_rebuild", None)
                    if rebuild is not None:
                        try:
                            rebuild()
                        except Exception:
                            pass
                return
            if not getattr(self, "my_panel", None):
                return
            # 未决模态弹窗时延后重试（弹窗销毁会卡流程；关闭后自动补做缩放）
            if getattr(self, "_question_windows", None):
                self._retry_rebuild()
                return
            # 客户端可扩展的"能否重建"检查（联机非主阶段决策弹窗 → 延后）
            checker = getattr(self, "_check_rebuild_ok", None)
            if checker is not None:
                try:
                    if not checker():
                        self._retry_rebuild()
                        return
                except Exception:
                    pass
            # 动态 DPI：窗口跨屏（不同 DPI 的显示器）时更新全局因子——
            # 用 MonitorFromWindow + GetDpiForMonitor 获取窗口所在显示器 DPI
            # （winfo_fpixels 在 Tk 中可能总返回主屏 DPI，跨屏不准确）
            try:
                import ctypes
                hwnd = int(self.root.winfo_id())
                hmon = ctypes.windll.user32.MonitorFromWindow(hwnd, 2)  # NEAREST
                dpi_x = ctypes.c_uint()
                dpi_y = ctypes.c_uint()
                st = ctypes.windll.shcore.GetDpiForMonitor(
                    hmon, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))  # EFFECTIVE
                if st == 0 and dpi_x.value > 0:
                    ndpi = dpi_x.value / 96.0
                    if 0.5 < ndpi < 4.0:
                        if abs(ndpi - DPI_FACTOR) > 0.05:
                            DPI_FACTOR = ndpi
            except Exception:
                try:
                    ndpi = self.root.winfo_fpixels("1i") / 96.0
                    if 0.5 < ndpi < 4.0:
                        if abs(ndpi - DPI_FACTOR) > 0.05:
                            DPI_FACTOR = ndpi
                except Exception:
                    pass
            h = self.root.winfo_height()
            if h < 300:
                return
            # 目标 scale：内容（基准总高 × scale × DPI）恰好等于窗口高度——
            # 直接反推，不依赖面板测量。基准优先用二次修正实测出的实际内容
            # 基准高（_fit_base_h，见下），避免每次窗口变化都先按 1394 估算
            # 再修正（两次重建 = 闪动/不稳定）
            base_h = getattr(self, "_fit_base_h", _BASE_H_FULL)
            target = h / (base_h * DPI_FACTOR)
            target = max(0.33, min(target, 2.0))
            # 重建频率限制：距上次重建 < 0.6s 不重复重建（减少拖动/连发闪动）。
            # 阈值用 0.001（≈1.4px）：0.01 会挡掉最大化↔还原等小幅窗口变化
            now = time.time()
            last_rb = getattr(self, "_last_rebuild_time", 0.0)
            if abs(target - self.scale) > 0.001 and now - last_rb > 0.6:
                self._apply_scale(target)
                self._retry_fit = 0
                rebuild = getattr(self, "_on_scale_rebuild", None)
                if rebuild is not None:
                    try:
                        rebuild()
                    except Exception:
                        pass
                self._last_rebuild_time = time.time()
            rebuild = getattr(self, "_on_scale_rebuild", None)
            # 二次修正（独立于主 if，即使 target≈scale 也执行）：_BASE_H_FULL
            # 是开发环境实测值，用户环境字体/布局可能有差异 → 测量内容实际
            # 请求高度，与窗口高度不符（留白/溢出）时按实测比例修正 scale。
            # 需要 update_idletasks：重建后新布局的 reqheight 尚未计算（=1），
            # 直接读会误判为"无偏差"而跳过修正
            try:
                self.root.update_idletasks()
                req = self.root.winfo_reqheight()
                hh = self.root.winfo_height()
                if req > 100 and abs(req - hh) > 5:
                    target2 = self.scale * hh / req
                    target2 = max(0.33, min(target2, 2.0))
                    # 幅度保护：仅在修正 <15% 时应用——req 测量异常
                    # （如布局未完成）时 target2 会爆表，必须忽略。
                    # 冷却 0.6s（与主 if 一致）：req/窗口尺寸在重建/异步布局
                    # 期间测量值会抖动，无冷却会导致 scale 来回微调、棋盘反复
                    # 整体重建（视觉上下抖动）；冷却让测量稳定后一次收敛
                    if (abs(target2 - self.scale) > 0.001
                            and target2 < self.scale * 1.15
                            and target2 > self.scale * 0.85
                            and now - last_rb > 0.6):
                        self._apply_scale(target2)
                        if rebuild is not None:
                            try:
                                rebuild()
                            except Exception:
                                pass
                        self._last_rebuild_time = time.time()
                    # 无论是否二次重建，都记住实测内容基准高：
                    # 内容高 = scale×基准×DPI = 窗口高 → 基准 = 窗口高/(scale×DPI)
                    # 下次 _fit 直接用，避免每次先估算再修正的两次重建
                    self._fit_base_h = hh / (self.scale * DPI_FACTOR)
            except Exception:
                pass
        except Exception:
            pass

    def _clear_layout(self):
        for w in self.root.winfo_children():
            # 独立工具窗（如 AI 模拟控制台）不属于对局布局，清布局时必须保留；
            # 主界面自己的弹窗不带 _persistent_tool 标记，仍随布局一起销毁。
            if getattr(w, "_persistent_tool", False):
                continue
            w.destroy()
        self.opp_slots = {}
        self.my_slots = {}
        self.opp_frames = {}
        self.my_frames = {}
        self.opp_slot_info = {}
        self.my_slot_info = {}
        self._slot_chars = {}            # 舞台格子当前卡（标识物金框恢复用）
        self.hand_photos = []
        self._hand_cells = []          # 手牌增量渲染的格子缓存（布局重建后失效）
        self.layout_built = False
        self._open_windows = []       # popups are destroyed with the layout
        self._question_windows = []

    # ------------------------------------------------------------------ info helpers
    def card_info(self, ci: CardInstance) -> dict:
        c = ci.card
        return {"id": c.card_id, "name": c.name, "type": c.card_type, "level": c.level,
                "cost": c.cost, "power": ci.power, "soul": ci.soul, "color": c.color,
                "traits": c.traits, "triggers": c.triggers, "combo": c.combo,
                "text": c.text[:400], "state": ci.state if ci.zone == "stage" else None}

    def stage_info(self, player: PlayerState) -> List[Optional[dict]]:
        out = []
        for pos in ALL_STAGE:
            ci = player.stage[pos]
            out.append(self.card_info(ci) if ci else None)
        return out

    def _grid_photo_width(self, aw: int) -> int:
        """网格卡图最终渲染宽度：SZ 缩放后量化到 8px——与 _photo 缓存 key
        完全一致（异步解码/渲染共用，避免 key 不匹配导致卡图永远占位）。
        aw 是物理像素（canvas 派生），_photo 内部 SZ(width)=width×UI_SCALE×
        DPI——须反除 UI_SCALE 与 DPI_FACTOR，否则渲染宽被放大、网格溢出。"""
        try:
            return max(1, round(SZ(round(aw / UI_SCALE / DPI_FACTOR)) / 8) * 8)
        except Exception:
            return max(1, round(aw / UI_SCALE / DPI_FACTOR))

    def _photo(self, card_id: str, width: int, rotate: int = 0,
               cached_only: bool = False) -> Optional[tk.PhotoImage]:
        width = SZ(width)   # 卡图宽度按屏幕分辨率缩放（弹窗/棋盘统一）
        # 量化到 8px 粒度：窗口/缩放微调（aw ±几px）不触发重新解码——
        # 否则重建网格时 40+ 张卡图全部重新解码，UI 卡顿（"操作非常卡"）
        width = max(1, round(width / 8) * 8)
        key = (card_id, width, rotate)
        if getattr(self, "_photo_cache", None) is None:
            self._photo_cache = {}
        ph = self._photo_cache.get(key)
        if ph is not None:
            return ph
        if cached_only:
            # 网格渲染只查缓存：未命中显示占位，由 _async_decode_page
            # 后台解码后重绘——避免同步解码阻塞 UI 线程（最大化/重建卡死）
            return None
        # 缓存上限：翻页/缩放会累积大量尺寸组合，超限清理最旧的——
        # 否则卡池几万张全翻后缓存膨胀导致逐步卡顿
        if len(self._photo_cache) > 2000:
            try:
                keys = list(self._photo_cache)[:len(self._photo_cache) // 2]
                for _k in keys:
                    self._photo_cache.pop(_k, None)
            except Exception:
                pass
        path = self.img_index.get_image(card_id)
        if not path:
            return None
        try:
            ph = gdi_image.get_photoimage(self.root, path, width, rotate=rotate)
            if ph is None:
                # 解码偶发失败：安排一次后台重试（成功后重绘，卡图自动恢复）
                self._schedule_photo_retry(card_id, width, rotate)
            else:
                self._photo_cache[key] = ph
            return ph
        except Exception:
            self._schedule_photo_retry(card_id, width, rotate)
            return None

    def _schedule_photo_retry(self, card_id: str, width: int, rotate: int = 0):
        """图片加载失败后延迟重试（防抖动：同一 key 只调度一次）。"""
        key = (card_id, width, rotate)
        if getattr(self, "_photo_retries", None) is None:
            self._photo_retries = set()
            self._photo_retry_times = {}
        if key in self._photo_retries:
            return
        self._photo_retries.add(key)
        self.root.after(400, lambda: self._retry_photo(key))

    def _retry_photo(self, key: tuple):
        card_id, width, rotate = key
        try:
            if key in getattr(self, "_photo_retries", set()):
                self._photo_retries.discard(key)
            path = self.img_index.get_image(card_id)
            if path:
                data = gdi_image.load_image_png_cached(
                    path, max_dim=900, rotate=rotate, target_width=width)
                if data is None:
                    # 解码仍失败（0 字节/损坏文件，已被失败缓存标记）：
                    # 不触发重绘——否则每张坏卡重试都白做一次全棋盘重绘
                    # （"brd 前 3 张 0 字节卡图"每次切系列/翻页都卡一下）
                    return
            # 重绘：手牌/棋盘重新拉取卡图
            try:
                if getattr(self, "_last_hand", None) is not None:
                    self._render_hand(self._last_hand)
            except Exception:
                pass
            try:
                self._redraw()
            except Exception:
                pass
        except Exception:
            pass

    # ------------------------------------------------------------------ layout
    def _build_layout(self):
        """构建棋盘布局。窗口尺寸由 _place_window_initial 统一设置（基准公式），
        本方法只建布局、不重设窗口、不 update() 强制中间绘制。"""
        if self.layout_built:
            return
        self.layout_built = True
        r = self.root
        main = tk.Frame(r, bg="#1a1d24")
        main.pack(fill="both", expand=True)
        # left: hand column（宽留 highlight 边框余量，2 列手牌格子不溢出）
        hand_side = tk.Frame(main, bg="#1d212b", width=SZ(256))
        hand_side.pack(side="left", fill="y", padx=(4, 4), pady=6)
        hand_side.pack_propagate(False)
        self.hand_side = hand_side
        self._hand_view = 0   # AI vs AI 手牌显示切换（0=AI-1, 1=AI-2）
        hand_head = tk.Frame(hand_side, bg="#1d212b")
        hand_head.pack(pady=(4, 2))
        self.hand_title = tk.Label(hand_head, text="🂠 手牌", bg="#1d212b", fg="#9aa0ad",
                                   font=("Microsoft YaHei", max(SZ(11), 6), "bold"))
        self.hand_title.pack(side="left")
        self._hand_switch_btn = tk.Button(hand_head, text="⇄", command=self._hand_switch_clicked,
                                          bg="#39415a", fg="#e8e8ea", bd=0, padx=8, pady=1,
                                          font=("Microsoft YaHei", max(SZ(11), 7)))
        self._hand_switch_btn.pack(side="left", padx=(6, 0))
        self.hand_grid = tk.Frame(hand_side, bg="#1d212b")
        self.hand_grid.pack(fill="both", expand=True, pady=(0, 4))
        # hint + actions below the hand column (inside the hand side area)
        self.hint = tk.Label(hand_side, text="", bg="#1d212b", fg="#e8c35a",
                             font=("Microsoft YaHei", max(SZ(11), 7)), wraplength=SZ(230), justify="left")
        self.hint.pack(pady=(2, 4))
        self.actions = tk.Frame(hand_side, bg="#1d212b")
        self.actions.pack(pady=(0, 4))

        left = tk.Frame(main, bg="#1a1d24")
        left.pack(side="left", fill="both", expand=True)
        # 棋盘区域填满左列：仅中间行/列扩展（不再三行均分——那会让棋盘
        # 被限制在中间 1/3 高度、上下大片留白）
        left.grid_rowconfigure(1, weight=1)
        left.grid_columnconfigure(1, weight=1)
        board = tk.Frame(left, bg="#1a1d24")
        board.grid(row=1, column=1, sticky="nsew")

        # opponent panel (top; order: info -> sub -> back -> front, front faces
        # the center line; the info bar sits directly ABOVE the clock zone,
        # inside the main column so it mirrors the player's info bar exactly)
        self.opp_panel = tk.Frame(board, bg="#242936", padx=12, pady=10)
        # 面板宽度=内容（格子+侧列紧凑），board 内水平居中；面板不拉伸
        # （front 行贴面板底 = 紧贴分隔条，不会因拉伸产生面板内空白）
        self.opp_panel.pack(anchor="center", padx=14, pady=5)
        self.opp_col = self._player_col(self.opp_panel, side="left")
        self.opp_title = tk.Label(self.opp_col, text="对手", bg="#242936", fg="#e8c35a",
                                  font=("Microsoft YaHei", max(SZ(11), 6), "bold"),
                                  wraplength=SZ(560), justify="left")
        self.opp_title.pack(pady=(0, 0))
        self.opp_stats = tk.Label(self.opp_col, text="", bg="#242936", fg="#e8e8ea",
                                  font=("Microsoft YaHei", max(SZ(11), 7)),
                                  wraplength=SZ(560), justify="left")
        self.opp_stats.pack(pady=(0, 4))
        self._build_sub_row(self.opp_col, "opp")
        self._build_back_row(self.opp_col, "opp")
        self._build_front_row(self.opp_col, "opp")
        self._build_side_col(self.opp_panel, "opp")

        # center divider：固定小间隔（不 expand 无限吸收）——中间不再留大空隙
        tk.Frame(board, bg="#1a1d24", height=SZ(20)).pack(fill="x")

        # my panel (bottom; mirrored: front -> back -> sub -> title, front faces the center line)
        self.my_panel = tk.Frame(board, bg="#242936", padx=12, pady=10)
        # 面板不拉伸：my 的 front 行贴面板顶 = 紧贴分隔条
        self.my_panel.pack(anchor="center", padx=14, pady=5)
        self.my_col = self._player_col(self.my_panel, side="left")
        self._build_front_row(self.my_col, "my")
        self._build_back_row(self.my_col, "my")
        self._build_sub_row(self.my_col, "my")
        # info bar directly below the clock zone, inside the main column so it
        # stays on the far side (away from the center line), mirroring the
        # opponent's info bar above its clock zone
        self.my_title = tk.Label(self.my_col, text="我方", bg="#242936", fg="#e8c35a",
                                 font=("Microsoft YaHei", max(SZ(11), 6), "bold"),
                                 wraplength=SZ(560), justify="left")
        self.my_title.pack(pady=(4, 0))
        self.my_stats = tk.Label(self.my_col, text="", bg="#242936", fg="#e8e8ea",
                                 font=("Microsoft YaHei", max(SZ(11), 7)),
                                 wraplength=SZ(560), justify="left")
        self.my_stats.pack()
        self._build_side_col(self.my_panel, "my")

        # right: log panel (control buttons on top, then the log)
        right = tk.Frame(main, bg="#1d212b", width=SZ(440))
        right.pack(side="right", fill="y", padx=(8, 4), pady=6)
        right.pack_propagate(False)
        ctrl = tk.Frame(right, bg="#1d212b")
        ctrl.pack(fill="x", pady=(4, 2))
        # [CONSOLE-1] 对战操作与 AI 训练入口都收进「⚙ 对战控制台」弹窗，日志上方只留一个入口
        self._console_open_btn = tk.Button(ctrl, text="⚙ 对战控制台",
                                           command=self._battle_console_clicked,
                                           bg="#39415a", fg="#e8e8ea", bd=0, padx=10, pady=4,
                                           font=("Microsoft YaHei", max(SZ(11), 7)))
        self._console_open_btn.pack(side="left", padx=(4, 4))
        self._paused = False                 # 暂停状态（弹窗内的 ⏸暂停 按钮读写它）
        self._build_battle_console()         # 弹窗与控件一次性建好（初始隐藏）
        tk.Label(right, text="📜 日志", bg="#1d212b", fg="#9aa0ad",
                 font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(pady=(4, 2))
        sb = ttk.Scrollbar(right, orient="vertical")
        sb.pack(side="right", fill="y")
        self.log_text = tk.Text(right, bg="#16181f", fg="#9aa0ad",
                                font=("Microsoft YaHei", max(SZ(11), 7)), state="disabled", wrap="char",
                                yscrollcommand=sb.set)
        self.log_text.pack(fill="both", expand=True)
        sb.configure(command=self.log_text.yview)
        # color tags for key log lines
        lt = self.log_text
        lt.tag_configure("turn", foreground="#ffffff", font=("Microsoft YaHei", max(SZ(11), 7), "bold"))
        lt.tag_configure("dmg", foreground="#ff6b6b")
        lt.tag_configure("battle", foreground="#ffa94d")
        lt.tag_configure("trig", foreground="#ffd43b")
        lt.tag_configure("refresh", foreground="#66d9e8")
        lt.tag_configure("warn", foreground="#ff8787", font=("Microsoft YaHei", max(SZ(11), 7), "bold"))
        lt.tag_configure("move", foreground="#8a94a8")
        # [NIK-55] 角色出场（[登场]/[放置]/[出场]）—— 原先无色
        lt.tag_configure("enter", foreground="#63e6be")
        # [NIK-58] 展示/查看（翻开卡组、看手牌等）在日志留痕并着色
        lt.tag_configure("reveal", foreground="#e5c07b")
        lt.tag_configure("encore", foreground="#da77f2")
        lt.tag_configure("phase", foreground="#69db7c", font=("Microsoft YaHei", max(SZ(11), 7), "bold"))
        lt.tag_configure("clock", foreground="#4dabf7")
        lt.tag_configure("info", foreground="#9aa0ad")
        # 窗口尺寸统一由 _place_window_initial（基准公式：内容=基准×scale×DPI）
        # 在进对局时设置；缩放重建/最大化/还原时窗口由用户与系统管理，布局
        # 构建不再重设窗口、也不 update() 强制中间绘制（否则内容清空的中间帧
        # 会被绘制——"窗口消失一瞬间"，且重设窗口会污染还原尺寸/引起二次重建）

    def _player_col(self, parent, align: str = "center", side: Optional[str] = None):
        """Column holding a player's zone rows. Width auto-fits the widest row;
        rows are left-aligned inside so the back-row stagger stays aligned.
        `align` controls the column placement in its parent ('center'/'w').
        With `side` given the column packs on that side (side-by-side layout
        with the memory/deck/waiting column)."""
        col = tk.Frame(parent, bg="#242936")
        if side:
            col.pack(side=side, anchor="n", pady=0)
        else:
            col.pack(pady=2, anchor=align)
        return col

    def _build_front_row(self, parent, side):
        """Front row (near center line): [stock][spacer][C0][C1][C2] + right col with
        memory/deck/waiting live in the side column (_build_side_col), so this
        row keeps the front slots at full height and the back row hugs it.
        The stock zone (card backs) sits at the left of the front row. Left-aligned
        inside the player column so stagger stays aligned."""
        row = tk.Frame(parent, bg="#242936")
        row.pack(anchor="w")
        # stock zone: stacked card backs at the front row's left
        st_frame = tk.Frame(row, width=self.STOCK_W, height=self.STOCK_H, bg="#1d212b",
                            relief="groove", bd=1, highlightthickness=1,
                            highlightbackground="#3a4152")
        st_frame.pack_propagate(False)
        st_frame.pack(side="left", anchor="n")
        st_canvas = tk.Canvas(st_frame, width=self.STOCK_W, height=self.STOCK_H,
                              bg="#1d212b", highlightthickness=0)
        st_canvas.pack(fill="both", expand=True)
        setattr(self, f"{side}_stock_canvas", st_canvas)
        # no spacer: stock hugs C0 (stagger handled by the back row's spacer)
        self._slot_row(row, 3, f"{side}_front")

    def _build_side_col(self, parent, side):
        """Side column (right edge of each player panel, hugging the main column):
        memory, deck and waiting room stacked vertically with a clear gap.
        The column anchors on the far side from the center line (top for the
        opponent, bottom for the player) so both sides mirror each other."""
        col = tk.Frame(parent, bg="#242936")
        col.pack(side="right", anchor="s" if side == "my" else "n", padx=(4, 0))
        if side == "my":
            zones = [("回忆区", f"{side}_memory", self.MEMORY_W, self.MEMORY_H),
                     ("牌组区", f"{side}_deck", self.DECK_W, self.DECK_H),
                     ("休息区", f"{side}_wait", self.DECK_W, self.DECK_H)]
        else:
            zones = [("休息区", f"{side}_wait", self.DECK_W, self.DECK_H),
                     ("牌组区", f"{side}_deck", self.DECK_W, self.DECK_H),
                     ("回忆区", f"{side}_memory", self.MEMORY_W, self.MEMORY_H)]
        for label, attr, w, h in zones:
            frame = self._land_frame(col, label, attr, w, h)
            frame.pack(pady=12)   # clear gap between memory / deck / waiting room

    def _build_back_row(self, parent, side):
        """Back row (behind front row): climax left, B0/B1 staggered between front slots.
        Packed with symmetric vertical padding so it sits centered between the
        front row and the sub (clock) row. The spacer makes the back row's
        center line coincide with the front row's center line (front C1 center
        = stock 110 + 2*slot(160) + slot center 80 = 350; back center = climax
        148 + spacer + 2 slots(320) / 2 -> spacer 42)."""
        row = tk.Frame(parent, bg="#242936")
        row.pack(anchor="w", pady=10)
        # climax now shares the memory zone's size / landscape style, nudged
        # down slightly so its baseline sits below the back slots
        climax_frame = self._land_frame(row, "高潮区", f"{side}_climax",
                                        self.MEMORY_W, self.MEMORY_H)
        climax_frame.pack(side="left", padx=(0, 0), pady=(6, 0), anchor="n")
        # spacer centers the back row between the front row's C0 and C1
        spacer = tk.Frame(row, width=SZ(42), height=1, bg="#242936")
        spacer.pack(side="left")
        self._slot_row(row, 2, f"{side}_back")

    def _build_sub_row(self, parent, side):
        """Sub row (behind back row): level zone (vertical stack), clock zone (horizontal)."""
        row = tk.Frame(parent, bg="#242936")
        row.pack(anchor="w")
        # level zone: vertical canvas (stacked landscape cards, click to inspect)
        lv_frame = tk.Frame(row, width=self.LEVEL_W, height=self.LEVEL_H + 14, bg="#1d212b",
                            relief="groove", bd=1, highlightthickness=1,
                            highlightbackground="#3a4152")
        lv_frame.pack_propagate(False)
        lv_frame.pack(side="left", padx=(0, 12), anchor="n")
        lv_canvas = tk.Canvas(lv_frame, width=self.LEVEL_W, height=self.LEVEL_H,
                              bg="#1d212b", highlightthickness=0)
        lv_canvas.pack(anchor="n")
        setattr(self, f"{side}_level_canvas", lv_canvas)
        setattr(self, f"{side}_level_slot", lv_canvas)
        # clock zone: horizontal canvas
        ck_frame = tk.Frame(row, width=self.CLOCK_W, height=self.CLOCK_H + 14, bg="#1d212b",
                            relief="groove", bd=1, highlightthickness=1,
                            highlightbackground="#3a4152")
        ck_frame.pack_propagate(False)
        ck_frame.pack(side="left", anchor="n")
        ck_canvas = tk.Canvas(ck_frame, width=self.CLOCK_W, height=self.CLOCK_H + 14,
                              bg="#1d212b", highlightthickness=0)
        ck_canvas.pack(fill="both", expand=True)
        setattr(self, f"{side}_clock_canvas", ck_canvas)
        setattr(self, f"{side}_clock_slot", ck_canvas)

    def _slot_row(self, parent, n, key):
        row = tk.Frame(parent, bg="#242936")
        row.pack(side="left", anchor="n")   # top-align slots so the front row
                                            # cards hug the center line
        slots, frames, infos = [], [], []
        # 信息条行高近似（随缩放）；卡图容器固定高度 = 格子高 - 两行信息条预留，
        # 顶部对齐 pack —— 信息条 1/2 行切换时卡图位置恒定（防上下抖动）
        row_h = int(max(SZ(10), 8) * 2.2)
        art_h = max(60, self.SLOT_H + 34 - 2 * row_h - 8)
        for i in range(n):
            frame = tk.Frame(row, width=self.SLOT_W, height=self.SLOT_H + 34, bg="#2d3342",
                             relief="groove", bd=2, highlightthickness=2,
                             highlightbackground="#3a4152")
            frame.pack_propagate(False)
            frame.pack(side="left", padx=6)
            # 信息条：结构固定（预建标签），刷新只改文本不重建——
            # 避免 destroy/重建造成的瞬时空状态导致卡图区高度跳变（上下抖动）。
            # 默认 1 行；攻击中/指示物存在时第二行 pack 显示
            info = tk.Frame(frame, bg="#232936")
            info.pack(side="bottom", fill="x")
            _fsz = ("Microsoft YaHei", max(SZ(10), 8))
            r1 = tk.Frame(info, bg="#232936")
            r1.pack(fill="x")
            r2 = tk.Frame(info, bg="#232936")
            r2.pack(fill="x")
            r2.pack_forget()   # 默认隐藏第二行（超长才显示）
            lbs = {
                "atk": tk.Label(r1, text="", bg="#232936", fg="#9aa0ad", font=_fsz),
                "soul": tk.Label(r1, text="", bg="#232936", fg="#9aa0ad", font=_fsz),
                "lv": tk.Label(r1, text="", bg="#232936", fg="#9aa0ad", font=_fsz),
                "cost": tk.Label(r1, text="", bg="#232936", fg="#9aa0ad", font=_fsz),
                "atk2": tk.Label(r2, text="", bg="#232936", fg="#ff8c42", font=_fsz),
                "mk": tk.Label(r2, text="", bg="#232936", fg="#a78bfa", font=_fsz),
            }
            for lb in lbs.values():
                lb.pack(side="left", padx=1)
            info._lbs = lbs
            # 卡图容器：固定高度、顶部对齐——信息条行数变化不影响卡图位置
            art = tk.Frame(frame, bg="#2d3342", width=self.SLOT_W, height=art_h)
            art.pack_propagate(False)
            art.pack(side="top", fill="x")
            lbl = tk.Label(art, bg="#2d3342", fg="#5a6072",
                           font=("Microsoft YaHei", max(SZ(8), 6)))
            lbl.pack(fill="both", expand=True)
            for w in (frame, lbl, info):
                w.bind("<Button-1>", lambda e, k=key, i=i: self._slot_clicked(k, i))
                w.bind("<Button-3>",
                       lambda e, k=key, i=i: self._slot_right_clicked(k, i,
                                                                      e.x_root, e.y_root))
            slots.append(lbl)
            infos.append(info)
            frames.append(frame)
        if key.startswith("my"):
            self.my_slots[key] = slots
            self.my_frames[key] = frames
            self.my_slot_info[key] = infos
        else:
            self.opp_slots[key] = slots
            self.opp_frames[key] = frames
            self.opp_slot_info[key] = infos
        return row

    def _land_frame(self, parent, label, attr, w, h):
        """A landscape (horizontal) slot for a zone; stores Label under <side>_<zone>_slot."""
        frame = tk.Frame(parent, width=w, height=h, bg="#1d212b", relief="groove", bd=1,
                         highlightthickness=1, highlightbackground="#3a4152")
        frame.pack_propagate(False)
        lbl = tk.Label(frame, bg="#1d212b", fg="#9aa0ad", font=("Microsoft YaHei", max(SZ(8), 6)))
        lbl.pack(fill="both", expand=True)
        lbl.configure(text=label)
        setattr(self, f"{attr}_slot", lbl)
        return frame

    # ------------------------------------------------------------------ rendering
    def render(self, game, me, opp, logs, turn_name, done, winner):
        self._last_game = game
        self._last_me = me
        self._last_opp = opp
        self._last_logs = logs
        self._last_turn_name = turn_name
        self._last_done = done
        self._last_winner = winner
        p1, p2 = game.players[0], game.players[1]
        my_side = me if me is not None else p1
        op_side = opp if me is not None else p2
        self.my_title.configure(text=f"我方 · {my_side.name}" + ("  ◆当前回合" if turn_name == my_side.name else ""))
        self.my_stats.configure(text=self._stat_text(my_side))
        self.opp_title.configure(text=f"对手 · {op_side.name}" + ("  ◆当前回合" if turn_name == op_side.name else ""))
        self.opp_stats.configure(text=self._stat_text(op_side))
        self._render_zones("my", my_side)
        self._render_zones("opp", op_side)
        # AI vs AI 模式：手牌区可切换显示 AI-1 / AI-2 的手牌
        if me is not None:
            self._render_hand(me.hand)
        else:
            hv = getattr(self, "_hand_view", 0)
            self._render_hand((p1 if hv == 0 else p2).hand)
        # 日志增量更新：只追加新行，避免每帧全删重插造成卡顿
        # 日志全量刷新（动作粒度渲染，上限行内开销可接受）。
        # 曾用“窗口切片+长度增量”：上游传入的是固定大小滚动窗口（net_logs[-N:]），
        # 窗口写满后长度恒定 → len>shown 永不成立 → 日志面板停止追加
        # （用户实测“记到一段时间就不再记”）。全量重写彻底消除该冻结。
        new_logs = logs[-1200:]
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self._render_log_lines(new_logs)
        self.log_text.configure(state="disabled")
        self.log_text.see("end")
        if done:
            self._show_actions_buttons([("返回主菜单", getattr(self, "_on_menu", lambda: None))])
            self.hint.configure(text=f"🎉 {winner} 获胜！" if winner else "平局")

    def _fit_window_height(self):
        """窗口高度贴合棋盘内容底部（render 后布局稳定再校正，动态消除下方留白）。"""
        try:
            if not getattr(self, "my_panel", None) or not getattr(self, "layout_built", False):
                return
            if not self.my_panel.winfo_exists():
                return
            try:
                sh = self.root.winfo_vrootheight() or self.root.winfo_screenheight()
            except Exception:
                sh = self.root.winfo_screenheight()
            h = min(self.my_panel.winfo_rooty() + self.my_panel.winfo_height()
                    - self.root.winfo_rooty() + 12, sh - 10)
            if h <= 200:
                return
            cur = self.root.winfo_height()
            if abs(cur - h) > 4:
                w = self.root.winfo_width()
                self.root.geometry(f"{w}x{h}")
        except Exception:
            pass

    def _render_log_lines(self, lines: list):
        """Insert log lines into the colored log widget."""
        lt = self.log_text
        for ln in lines:
            tag = "info"
            # [NIK-55] 引擎的移动/退场等日志带 4 空格缩进（"    [移动] …"）⇒
            #   判断前先剥离，否则全部落回 info（原本一直无色）。
            _l = ln.lstrip()
            if _l.startswith("====="):
                tag = "turn"
            elif _l.startswith("[伤害]") or _l.startswith("[胜负]"):
                tag = "dmg"
            elif _l.startswith("[战斗]"):
                tag = "battle"
            elif _l.startswith("[触发]"):
                tag = "trig"
            elif _l.startswith("[刷新]"):
                tag = "refresh"
            elif _l.startswith(("[警告]", "[异常]", "[未实现]")):
                tag = "warn"
            elif _l.startswith(("[登场]", "[放置]", "[出场]")):
                tag = "enter"
            elif _l.startswith(("[展示]", "[查看]")):
                tag = "reveal"
            elif _l.startswith("[移动]"):
                tag = "move"
            elif _l.startswith(("[再演]", "[退场]")):
                tag = "encore"
            elif ln.startswith(("[回合", "[时钟", "[升级", "[置换")):
                tag = "clock"
            elif ln.startswith(("[结束", "[攻击阶段", "[主要阶段", "[高潮阶段", "[竖立阶段", "[抽牌")):
                tag = "phase"
            lt.insert("end", ln + "\n", tag)

    def _menu_clicked(self):
        """Back to the start screen (stops the running session)."""
        cb = getattr(self, "_on_menu", None)
        if cb is not None:
            cb()

    def _restart_clicked(self):
        """Restart the current match with the same decks/mode."""
        cb = getattr(self, "_on_restart", None)
        if cb is not None:
            cb()

    def _restart_program_clicked(self):
        """重启整个程序（刷新代码改动）。"""
        cb = getattr(self, "_on_restart_program", None)
        if cb is not None:
            cb()

    def _stage_pos_of(self, p, ci):
        """返回 CardInstance 在玩家舞台的位置（0-4），不在则 None。"""
        if ci is None:
            return None
        for pos in range(5):
            if p.stage.get(pos) is ci:
                return pos
        return None

    def _highlight_attack(self, attacker, defender, atype):
        """攻击宣言：高亮战斗双方的前排格子（正面金/侧击蓝/直接红）；
        attacker=None 时恢复原色（攻击解决后）。"""
        if attacker is None:
            self._clear_slot_highlight()
            return
        g = getattr(self, "_last_game", None)
        if g is None:
            return
        color = {"frontal": "#e8c35a", "side": "#66d9e8", "direct": "#ff6b6b"}.get(atype, "#e8c35a")
        p1, p2 = g.players[0], g.players[1]
        me = getattr(self, "_last_me", None)
        my_p = me if me is not None else p1
        for p, fm, side in ((my_p, self.my_frames, "my"), (p2, self.opp_frames, "opp")):
            pos = self._stage_pos_of(p, attacker)
            if pos is None:
                pos = self._stage_pos_of(p, defender)
            if pos is not None and pos < 3:
                fl = fm.get(f"{side}_front", [])
                if 0 <= pos < len(fl):
                    fl[pos].configure(highlightbackground=color, highlightcolor=color)

    def _hand_switch_clicked(self):
        """AI vs AI：切换手牌区显示的 AI 手牌（AI-1 <-> AI-2）。"""
        self._hand_view = 1 - getattr(self, "_hand_view", 0)
        cb = getattr(self, "_on_hand_switch", None)
        if cb is not None:
            try:
                cb()
            except Exception:
                pass
        g = getattr(self, "_last_game", None)
        if g is not None:
            self._redraw()

    def _slow_toggled(self):
        """慢速 AI 开关切换（对局中实时生效）。"""
        cb = getattr(self, "_on_slow_toggle", None)
        if cb is not None:
            try:
                cb(bool(self._slow_var.get()))
            except Exception:
                pass

    def _build_battle_console(self):
        """[CONSOLE-1] 对战控制台弹窗（对战控制 + AI 训练两区）。

        控件**一次性创建**、弹窗初始 `withdraw`：这样 `_menu_btn` / `_restart_btn` /
        `_restart_prog_btn` / `_pause_btn` / `_console_btn` / `_slow_var` 等属性在布局完成后
        即可用，外部既有的 configure/get/set 调用（对局结束启用「重开」、暂停按钮改文案、
        慢速开关读写）都不受影响。
        """
        win = tk.Toplevel(self.root)
        win.title("对战控制台")
        win.configure(bg="#1a1d24")
        win.withdraw()
        win.protocol("WM_DELETE_WINDOW", win.withdraw)
        win.bind("<Escape>", lambda e: win.withdraw())
        self._battle_console_win = win

        wrap = tk.Frame(win, bg="#1a1d24", padx=18, pady=14)
        wrap.pack(fill="both", expand=True)
        _F = ("Microsoft YaHei", max(SZ(11), 7))
        _FB = ("Microsoft YaHei", max(SZ(12), 7), "bold")

        # ---- 对战控制 ----
        tk.Label(wrap, text="对战控制", bg="#1a1d24", fg="#e8c35a",
                 font=_FB).pack(anchor="w")
        row = tk.Frame(wrap, bg="#1a1d24")
        row.pack(fill="x", pady=(6, 12))
        self._menu_btn = tk.Button(row, text="返回", command=self._menu_clicked,
                                   bg="#39415a", fg="#e8e8ea", bd=0, padx=12, pady=5, font=_F)
        self._menu_btn.pack(side="left", padx=(0, 6))
        self._restart_btn = tk.Button(row, text="重开", command=self._restart_clicked,
                                      bg="#39415a", fg="#e8e8ea", bd=0, padx=12, pady=5, font=_F)
        self._restart_btn.pack(side="left", padx=6)
        # 重开：本地模式随时可用；联机模式仅对局结束（双方确认）后可用
        if getattr(self, "hide_slow", False):
            self._restart_btn.configure(state="disabled")
        self._restart_prog_btn = tk.Button(row, text="重启", command=self._restart_program_clicked,
                                           bg="#39415a", fg="#e8e8ea", bd=0, padx=12, pady=5,
                                           font=_F)
        self._restart_prog_btn.pack(side="left", padx=6)
        # 慢速 AI 开关（对局中可随时切换；联机模式不显示开关，但变量仍创建以防 .get() 踩空）
        self._slow_var = tk.BooleanVar(value=False)
        if not getattr(self, "hide_slow", False):
            tk.Checkbutton(row, text="🐢慢速", variable=self._slow_var,
                           command=self._slow_toggled, bg="#1a1d24", fg="#e8e8ea",
                           selectcolor="#2d3342", activebackground="#1a1d24",
                           activeforeground="#e8c35a", font=_F).pack(side="left", padx=6)
        self._pause_btn = tk.Button(row, text="⏸暂停", command=self._pause_toggled,
                                    bg="#39415a", fg="#e8e8ea", bd=0, padx=12, pady=5, font=_F)
        self._pause_btn.pack(side="left", padx=6)

        # ---- 对战控制 · 第二行：AI 模拟策略（用户需求：分析当前局面 + 推演后续几步）----
        row_s = tk.Frame(wrap, bg="#1a1d24")
        row_s.pack(fill="x", pady=(0, 12))
        self._strategy_btn = tk.Button(row_s, text="🧠 AI 模拟策略", command=self._strategy_clicked,
                                       bg="#5a6b8f", fg="#ffffff", bd=0, padx=12, pady=5, font=_F)
        self._strategy_btn.pack(side="left")
        tk.Label(row_s, text="（分析当前局面并推演后续几步，可给 ✅/❌ 反馈）", bg="#1a1d24",
                 fg="#8a94a8", font=("Microsoft YaHei", max(SZ(10), 7))).pack(side="left", padx=8)

        # ---- 玩家纠正（AI 会遵守 ❌ 反馈；用户要求「纠正能对 AI 产生正面影响」）----
        row_c = tk.Frame(wrap, bg="#1a1d24")
        row_c.pack(fill="x", pady=(0, 12))
        self._corr_var = tk.BooleanVar(value=True)
        tk.Checkbutton(row_c, text="🧠 应用玩家纠正", variable=self._corr_var,
                       command=self._corr_toggled, bg="#1a1d24", fg="#e8e8ea",
                       selectcolor="#2d3342", activebackground="#1a1d24",
                       activeforeground="#e8c35a", font=_F).pack(side="left")
        self._corr_label = tk.Label(row_c, text="", bg="#1a1d24", fg="#8a94a8", font=_F)
        self._corr_label.pack(side="left", padx=8)
        tk.Button(row_c, text="📋 查看纠正规则", command=self._open_rules_win, bg="#39415a",
                  fg="#e8e8ea", bd=0, padx=10, pady=4, font=_F).pack(side="left", padx=6)
        tk.Button(row_c, text="清空纠正", command=self._corr_clear, bg="#39415a", fg="#e8e8ea",
                  bd=0, padx=10, pady=4, font=_F).pack(side="left", padx=6)
        try:
            self._corr_refresh_label()
        except Exception:
            pass

        # ---- AI 训练 ----
        tk.Label(wrap, text="AI 训练", bg="#1a1d24", fg="#66d9e8",
                 font=_FB).pack(anchor="w")
        row2 = tk.Frame(wrap, bg="#1a1d24")
        row2.pack(fill="x", pady=(6, 2))
        # AI 模拟控制台入口（对局中也可打开；回调由 ws_client 注入 _on_console）
        self._console_btn = tk.Button(row2, text="🧪 AI 训练控制台", command=self._console_clicked,
                                      bg="#6f8f5f", fg="#ffffff", bd=0, padx=12, pady=5, font=_F)
        self._console_btn.pack(side="left")
        tk.Label(wrap, text="（连跑统计 / 停靠 / 教练范围等训练工具）", bg="#1a1d24",
                 fg="#8a94a8", font=("Microsoft YaHei", max(SZ(10), 7))).pack(anchor="w",
                                                                             pady=(2, 10))

        tk.Button(wrap, text="关闭", command=win.withdraw, bg="#39415a", fg="#e8e8ea",
                  bd=0, padx=20, pady=5, font=_F).pack(pady=(4, 0))

    # ------------------------------------------------------------------
    # 🧠 AI 模拟策略（对战控制台）——用户需求：
    #   点击 → 弹窗展示 AI 对当前场上信息的分析 + 后续几步推演（出人/效果/攻击选择…）；
    #   可给 ✅正确 / ❌错误 反馈（落盘 train_data/ai_feedback.jsonl）；可「🔄 再次分析」。
    # ------------------------------------------------------------------
    def _build_strategy_win(self):
        """策略弹窗（控件一次性创建，初始隐藏）。"""
        win = tk.Toplevel(self.root)
        win.title("AI 模拟策略")
        win.configure(bg="#1a1d24")
        win.withdraw()
        win.protocol("WM_DELETE_WINDOW", win.withdraw)
        win.bind("<Escape>", lambda e: win.withdraw())
        self._strategy_win = win

        wrap = tk.Frame(win, bg="#1a1d24", padx=14, pady=12)
        wrap.pack(fill="both", expand=True)
        _F = ("Microsoft YaHei", max(SZ(11), 7))
        _FB = ("Microsoft YaHei", max(SZ(12), 7), "bold")

        head = tk.Frame(wrap, bg="#1a1d24")
        head.pack(fill="x")
        tk.Label(head, text="🧠 AI 模拟策略", bg="#1a1d24", fg="#e8c35a",
                 font=_FB).pack(side="left")
        self._strategy_status = tk.Label(head, text="", bg="#1a1d24", fg="#8a94a8", font=_F)
        self._strategy_status.pack(side="right")

        body = tk.Frame(wrap, bg="#1a1d24")
        body.pack(fill="both", expand=True, pady=(8, 8))
        self._strategy_text = tk.Text(body, width=100, height=26, bg="#12141a", fg="#dfe3ea",
                                      bd=0, wrap="word", insertbackground="#dfe3ea",
                                      font=("Consolas", max(SZ(10), 8)))
        _sb = tk.Scrollbar(body, command=self._strategy_text.yview)
        self._strategy_text.configure(yscrollcommand=_sb.set)
        self._strategy_text.pack(side="left", fill="both", expand=True)
        _sb.pack(side="right", fill="y")
        # 与日志同一套配色：分析文本也按内容分色（用户要求：像日志一样做内容区分）
        for _tag, _fg, _bold in (("turn", "#ffffff", True), ("phase", "#69db7c", True),
                                 ("trig", "#ffd43b", False), ("dmg", "#ff6b6b", False),
                                 ("battle", "#ffa94d", False), ("clock", "#4dabf7", False),
                                 ("refresh", "#66d9e8", False), ("encore", "#da77f2", False),
                                 ("move", "#8a94a8", False), ("warn", "#ff8787", True),
                                 ("info", "#9aa0ad", False)):
            _font = ("Microsoft YaHei", max(SZ(11), 7), "bold") if _bold \
                else ("Consolas", max(SZ(10), 8))
            self._strategy_text.tag_configure(_tag, foreground=_fg, font=_font)
        self._strategy_text.configure(state="disabled")

        btns = tk.Frame(wrap, bg="#1a1d24")
        btns.pack(fill="x")
        tk.Button(btns, text="✅ 正确", command=lambda: self._strategy_feedback("correct"),
                  bg="#3f7a4f", fg="#ffffff", bd=0, padx=14, pady=5,
                  font=_F).pack(side="left", padx=(0, 6))
        tk.Button(btns, text="❌ 错误", command=lambda: self._strategy_feedback("wrong"),
                  bg="#8a4a4a", fg="#ffffff", bd=0, padx=14, pady=5,
                  font=_F).pack(side="left", padx=6)
        tk.Button(btns, text="🔄 再次分析", command=self._strategy_run,
                  bg="#5a6b8f", fg="#ffffff", bd=0, padx=14, pady=5,
                  font=_F).pack(side="left", padx=6)
        tk.Button(btns, text="关闭", command=win.withdraw, bg="#39415a", fg="#e8e8ea",
                  bd=0, padx=18, pady=5, font=_F).pack(side="right")

    @staticmethod
    def _strategy_line_tag(ln: str) -> str:
        """给分析文本的一行选颜色标签（与日志同一套配色，见 `_render_log_lines`）。"""
        s = (ln or "").strip()
        if s.startswith("═══"):
            return "phase"                      # 大标题：绿粗体
        if s.startswith("【"):
            return "trig"                       # 【局面】【斩杀】…：黄
        if s.startswith("我方") or "我方：" in s or s.startswith("（本回合已攻击"):
            return "refresh"                    # 我方信息：青
        if s.startswith("对手") or "对手：" in s:
            return "battle"                     # 对手信息：橙
        if s.startswith("[我方回合") or s.startswith("[对手回合"):
            return "turn"                       # 推演回合标题：白粗体
        if "[伤害]" in s or "[胜负]" in s:
            return "dmg"
        if "[战斗]" in s or "[攻击]" in s:
            return "battle"
        if "[触发]" in s:
            return "trig"
        if "[出场]" in s:
            return "phase"
        if "[事件]" in s or "[起动]" in s or "[效果]" in s or "[能力]" in s:
            return "clock"
        if ("[反击]" in s or "[助太刀]" in s or "[再演]" in s or "[退场]" in s
                or "[移动]" in s):
            return "move" if "[移动]" in s else "encore"
        if "[警告]" in s or "推演中断" in s or "分析失败" in s or "（还没有" in s:
            return "warn"
        if s.startswith("【等级区调色】"):
            return "refresh"                    # 等级区调色：与「我方信息」同色系
        return "info"

    def _strategy_set_text(self, text: str):
        """写入分析文本，**按内容分色**（用户要求：像日志一样做内容区分）。"""
        tw = getattr(self, "_strategy_text", None)
        if tw is None:
            return
        try:
            tw.configure(state="normal")
            tw.delete("1.0", "end")
            for ln in str(text or "").split("\n"):
                tw.insert("end", ln + "\n", self._strategy_line_tag(ln))
            tw.configure(state="disabled")
        except Exception:
            pass

    def _strategy_status_set(self, text: str):
        try:
            self._strategy_status.configure(text=text)
        except Exception:
            pass

    def _strategy_clicked(self):
        """打开（或前置）策略弹窗，并立刻跑一次分析。"""
        win = getattr(self, "_strategy_win", None)
        if win is None or not win.winfo_exists():
            self._build_strategy_win()
            win = self._strategy_win
        win.deiconify()
        try:
            self.center_popup(win)
            win.lift()
            win.focus_force()
        except Exception:
            pass
        self._strategy_run()
    # ---- 玩家纠正（❌ 反馈 → 规则 → AI 遵守）----------------------------------
    def _corr_refresh_label(self):
        """刷新「已记录 N 条修正规则」标签与勾选状态。"""
        try:
            from . import ai_corrections as _ac
            n = len(_ac.load_rules())
            on = bool(_ac.GLOBAL_ENABLED)
            self._corr_label.configure(text="已记录 %d 条修正规则（%s）"
                                            % (n, "生效中" if on else "已停用"))
            try:
                self._corr_var.set(on)
            except Exception:
                pass
        except Exception:
            pass

    def _corr_toggled(self):
        try:
            from . import ai_corrections as _ac
            _ac.set_enabled(bool(self._corr_var.get()))
        except Exception:
            pass
        self._corr_refresh_label()

    def _corr_clear(self):
        """清空所有纠正规则（一键撤销玩家的 ❌ 反馈）。"""
        try:
            from . import ai_corrections as _ac
            _ac.clear_rules()
        except Exception:
            pass
        self._corr_refresh_label()
        self._strategy_status_set("已清空纠正规则")

    # ---- 纠正规则列表（查看 / 单条清除；用户要求）------------------------------
    def _rules_name_of(self):
        """卡号 → 卡名（用当前卡库；查不到就只显示卡号）。"""
        def _f(cid):
            try:
                _c = (getattr(self, "cards", None) or {}).get(str(cid))
                if _c is not None:
                    return str(getattr(_c, "name", "") or "")
            except Exception:
                pass
            return ""
        return _f

    def _open_rules_win(self):
        """查看已记录的纠正规则，并可**选中某一条清除**（用户要求）。

        改了哪条规则 ⇒ 立刻写回文件 ⇒ `AIController` 的缓存（mtime+size）热更新，
        下一次「🔄 再次分析」就用新规则。
        """
        try:
            from . import ai_corrections as _ac
        except Exception:
            return None
        win = tk.Toplevel(self.root)
        win.title("已记录的纠正规则")
        win.configure(bg="#1a1d24")
        win.bind("<Escape>", lambda e: win.destroy())
        _F = ("Microsoft YaHei", max(SZ(11), 7))
        _FB = ("Microsoft YaHei", max(SZ(12), 7), "bold")
        wrap = tk.Frame(win, bg="#1a1d24")
        wrap.pack(fill="both", expand=True, padx=14, pady=12)
        head = tk.Label(wrap, text="", bg="#1a1d24", fg="#e8c35a", font=_FB,
                        anchor="w", justify="left")
        head.pack(fill="x", anchor="w")
        tk.Label(wrap, text="勾选（可多选）→ 点「🗑 删除选中」；删除后 AI 立刻不再遵守该条。",
                 bg="#1a1d24", fg="#8a94a8", font=_F, anchor="w").pack(fill="x", anchor="w",
                                                                        pady=(2, 6))
        _body = tk.Frame(wrap, bg="#1a1d24")
        _body.pack(fill="both", expand=True)
        _canvas = tk.Canvas(_body, bg="#1a1d24", height=SZ(300), highlightthickness=0)
        _vsb = tk.Scrollbar(_body, orient="vertical", command=_canvas.yview)
        _canvas.configure(yscrollcommand=_vsb.set)
        _canvas.pack(side="left", fill="both", expand=True)
        _vsb.pack(side="right", fill="y")
        _box = tk.Frame(_canvas, bg="#1a1d24")
        _win_id = _canvas.create_window((0, 0), window=_box, anchor="nw")
        _rows: list = []      # [(行 Frame, 勾选框, 文本 Label)] —— 自适应宽度/换行都靠它

        def _on_cfg(_e=None):
            try:
                # 手动缩放窗口时，换行宽度跟着可用宽度走（否则文本会溢出/留白）
                _aw = int(_canvas.winfo_width())
                if _aw > 1:
                    _wrap = max(SZ(200), _aw - SZ(96))
                    for _r0, _cb0, _lb0 in _rows:
                        try:
                            if int(_lb0.cget("wraplength")) != _wrap:
                                _lb0.configure(wraplength=_wrap)
                                _lb0.update_idletasks()
                        except Exception:
                            pass
                _canvas.configure(scrollregion=_canvas.bbox("all"))
                _canvas.itemconfigure(_win_id, width=_canvas.winfo_width())
            except Exception:
                pass

        def _on_wheel(e):
            try:
                _canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
            except Exception:
                pass

        _box.bind("<Configure>", _on_cfg)
        _canvas.bind("<Configure>", _on_cfg)
        _canvas.bind("<MouseWheel>", _on_wheel, add="+")
        _box.bind("<MouseWheel>", _on_wheel, add="+")
        _vars = []
        import tkinter.font as _tkfont
        _font_obj = _tkfont.Font(font=_F)

        def _fit():
            """按内容**自适应**窗口大小（用户要求）：宽度照最长那条规则的文本量出来，
            高度按内容总高算；两者都夹在屏幕范围内，装不下就由滚动条接管。"""
            try:
                _box.update_idletasks()
                _need = 0
                for _r0, _cb0, _lb0 in _rows:
                    try:
                        _need = max(_need, int(_font_obj.measure(str(_lb0.cget("text")))))
                    except Exception:
                        pass
                _sw = int(win.winfo_screenwidth() or 1280)
                _sh = int(win.winfo_screenheight() or 800)
                _w = max(SZ(460),
                         min(_need + SZ(96) + int(_vsb.winfo_reqwidth()), int(_sw * 0.8)))
                _wrap = max(SZ(240), _w - SZ(96))
                for _r0, _cb0, _lb0 in _rows:
                    try:
                        _lb0.configure(wraplength=_wrap)
                    except Exception:
                        pass
                _box.update_idletasks()
                _h = max(SZ(240), min(_box.winfo_reqheight() + SZ(150), int(_sh * 0.75)))
                _canvas.configure(width=_w, height=max(SZ(140), _h - SZ(140)))
                _on_cfg()
                win.geometry("%dx%d" % (_w, _h))
            except Exception:
                pass

        def _reload():
            for _w in _box.winfo_children():
                _w.destroy()
            _vars.clear()
            _rows.clear()
            rules = _ac.load_rules()
            head.configure(text="已记录 %d 条纠正规则（%s）"
                                % (len(rules), "生效中" if _ac.GLOBAL_ENABLED else "已停用"))
            if not rules:
                _lb0 = tk.Label(_box,
                                text="（还没有规则：在「🧠 AI 模拟策略」里对某个决策点 ❌ 就会记一条）",
                                bg="#1a1d24", fg="#8a94a8", font=_F, anchor="w", justify="left")
                _lb0.pack(fill="x", anchor="w")
                _rows.append((_box, None, _lb0))
                _fit()
                return
            _nm = self._rules_name_of()
            for _i, _r in enumerate(rules):
                _v = tk.BooleanVar(value=False)
                _vars.append((_i, _v))
                _row = tk.Frame(_box, bg="#1a1d24")
                _row.pack(fill="x", anchor="w", pady=1)
                _cb = tk.Checkbutton(_row, text="", variable=_v, bg="#1a1d24", fg="#dfe3ea",
                                     selectcolor="#2d3342", activebackground="#1a1d24",
                                     activeforeground="#e8c35a")
                _cb.pack(side="left")
                _lb = tk.Label(_row, text=_ac.rule_summary(_r, idx=_i + 1, name_of=_nm),
                               bg="#1a1d24", fg="#dfe3ea", font=_F, anchor="w", justify="left",
                               wraplength=SZ(720))
                _lb.pack(side="left", fill="x", expand=True)
                _rows.append((_row, _cb, _lb))
            _fit()

        def _del_selected():
            _idx = [_i for (_i, _v) in _vars if bool(_v.get())]
            if not _idx:
                self._strategy_status_set("请先勾选要清除的规则")
                return
            _n = _ac.delete_rules(_idx)
            self._strategy_status_set("已清除 %d 条纠正规则" % _n)
            self._corr_refresh_label()
            _reload()

        def _del_all():
            _ac.clear_rules()
            self._strategy_status_set("已清空纠正规则")
            self._corr_refresh_label()
            _reload()

        _btns = tk.Frame(wrap, bg="#1a1d24")
        _btns.pack(fill="x", pady=(10, 0))
        tk.Button(_btns, text="🗑 删除选中", command=_del_selected, bg="#8a4a4a", fg="#ffffff",
                  bd=0, padx=14, pady=5, font=_F).pack(side="left")
        tk.Button(_btns, text="🗑 全部清空", command=_del_all, bg="#39415a", fg="#e8e8ea",
                  bd=0, padx=14, pady=5, font=_F).pack(side="left", padx=8)
        tk.Button(_btns, text="关闭", command=win.destroy, bg="#39415a", fg="#e8e8ea",
                  bd=0, padx=14, pady=5, font=_F).pack(side="right")
        _reload()
        try:
            self.center_popup(win)
            win.lift()
        except Exception:
            pass
        try:
            win._rules_reload = _reload
            win._rules_vars = _vars
            win._rules_del_selected = _del_selected
        except Exception:
            pass
        return win
    def _open_correction_picker(self, plan):
        """❌ 反馈：让玩家指明**哪个决策**错了，存成可复用规则。"""
        decisions = list((plan or {}).get("decisions") or [])
        win = tk.Toplevel(self.root)
        win.title("告诉 AI：哪个决策错了")
        win.configure(bg="#1a1d24")
        win.bind("<Escape>", lambda e: win.destroy())
        _F = ("Microsoft YaHei", max(SZ(11), 7))
        wrap = tk.Frame(win, bg="#1a1d24", padx=14, pady=12)
        wrap.pack(fill="both", expand=True)
        tk.Label(wrap, text="选择被否掉的决策（AI 之后在**同一局面**不再选它）",
                 bg="#1a1d24", fg="#e8c35a", font=("Microsoft YaHei", max(SZ(12), 7), "bold")).pack(anchor="w")
        if not decisions:
            tk.Label(wrap, text="这次推演没有记录到可选决策（可能本回合没有需要选择的事件）",
                     bg="#1a1d24", fg="#8a94a8", font=_F).pack(anchor="w", pady=(8, 4))
            tk.Button(wrap, text="关闭", command=win.destroy, bg="#39415a", fg="#e8e8ea",
                      bd=0, padx=16, pady=5, font=_F).pack(pady=(8, 0))
            self.center_popup(win)
            return
        var = tk.IntVar(value=0)
        pref_var = tk.StringVar(value="")

        def _fmt(o):
            try:
                o = tuple(o)
                _name = o[1]
                try:
                    _c = (getattr(self, "cards", None) or {}).get(o[1])
                    if _c is not None:
                        _name = getattr(_c, "name", "") or o[1]
                except Exception:
                    pass
                if o[0] == "move_none":
                    return "不换位"
                if o[0] == "move":
                    return "换位：位置 %s → 位置 %s" % (o[1], o[2])
                if o[0] == "play_none":
                    return "不出人（结束出人）"
                if o[0] == "play":
                    return "出人：%s → 位置 %s" % (_name, o[2])
                if o[0] == "attack":
                    # 动作键是 `方式@位置`（同名卡靠位置区分）⇒ 显示成人话
                    _at_u, _, _p_u = str(o[2]).partition("@")
                    _way_u = {"frontal": "正面攻击", "side": "侧面攻击",
                              "direct": "直击"}.get(_at_u, _at_u)
                    return "攻击：%s%s → %s" % (_name,
                                             ("（位置 %s）" % _p_u) if _p_u else "",
                                             _way_u)
                if o[0] == "mulligan_swap":
                    return "置换：换掉 %s" % _name
                if o[0] == "mulligan_keep":
                    return "置换：保留 %s" % _name
                if o[0] == "clock":
                    return "时计：放入 %s" % _name
                return "%s：%s %s" % (o[0], _name, o[2])
            except Exception:
                return str(o)

        for i, d in enumerate(decisions):
            tk.Radiobutton(wrap, text="%d. %s" % (i + 1, d.get("label", "?")),
                           variable=var, value=i, bg="#1a1d24", fg="#dfe3ea",
                           selectcolor="#2d3342", activebackground="#1a1d24",
                           activeforeground="#e8c35a", font=_F,
                           anchor="w", justify="left").pack(fill="x", anchor="w")

        tk.Label(wrap, text="AI 应该做什么？（置换可**多选**；其他单选）", bg="#1a1d24",
                 fg="#e8c35a", font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(anchor="w", pady=(8, 2))
        # 选项区**可滚动**（用户报：选项多了窗口太高）—— Canvas + 内框 + 滚轮
        _wrap_c = tk.Frame(wrap, bg="#1a1d24")
        _wrap_c.pack(fill="both", expand=True)
        _canvas = tk.Canvas(_wrap_c, bg="#1a1d24", height=SZ(240), highlightthickness=0)
        _vsb = tk.Scrollbar(_wrap_c, orient="vertical", command=_canvas.yview)
        _canvas.configure(yscrollcommand=_vsb.set)
        _canvas.pack(side="left", fill="both", expand=True)
        _vsb.pack(side="right", fill="y")
        _opt_box = tk.Frame(_canvas, bg="#1a1d24")
        _win_id = _canvas.create_window((0, 0), window=_opt_box, anchor="nw")

        def _on_opt_config(_e=None):
            try:
                _canvas.configure(scrollregion=_canvas.bbox("all"))
                _canvas.itemconfigure(_win_id, width=_canvas.winfo_width())
            except Exception:
                pass

        def _on_wheel(e):
            try:
                _canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
            except Exception:
                pass

        _opt_box.bind("<Configure>", _on_opt_config)
        _canvas.bind("<Configure>", _on_opt_config)
        _canvas.bind("<MouseWheel>", _on_wheel, add="+")
        _opt_box.bind("<MouseWheel>", _on_wheel, add="+")
        _mul_vars = {}          # 置换多选：{卡号: BooleanVar}

        def _cur_decision():
            try:
                return decisions[max(0, min(int(var.get()), len(decisions) - 1))]
            except Exception:
                return None

        def _rebuild_options(*_a):
            for _w in _opt_box.winfo_children():
                _w.destroy()
            _mul_vars.clear()
            _d = _cur_decision()
            if _d is None:
                return
            if str(_d.get("kind", "")) == "mulligan":
                # 置换：**多选**，每张手牌一个勾选框，默认按 AI 的计划预勾。
                # **同名卡不合并**（用户要求）：键用「手牌序号」，两张同名卡各自一个勾选框；
                # 同名时勾选框上标出「手牌第 N 张」以免分不清。
                _swaps = set(str(x) for x in (_d.get("swaps") or []))
                tk.Label(_opt_box, text="勾选 = 换掉这张（取消勾选 = 保留）", bg="#1a1d24",
                         fg="#8a94a8", font=_F).pack(anchor="w")
                _items = []
                for _o in (_d.get("options") or []):
                    if str(_o[0]) != "mulligan_swap":
                        continue
                    _items.append((str(_o[1]), str(_o[2]) if len(_o) > 2 else "-"))
                _dup = {}
                for _cid0, _ix0 in _items:
                    _dup[_cid0] = _dup.get(_cid0, 0) + 1
                _seen = set()
                for _cid, _ix in _items:
                    if (_cid, _ix) in _seen:
                        continue
                    _seen.add((_cid, _ix))
                    _name = _cid
                    try:
                        _c = (getattr(self, "cards", None) or {}).get(_cid)
                        if _c is not None:
                            _name = getattr(_c, "name", "") or _cid
                    except Exception:
                        pass
                    _label = "换掉 %s" % _name
                    if _dup.get(_cid, 0) > 1 and _ix.isdigit():
                        _label += "（手牌第 %d 张）" % (int(_ix) + 1)
                    _v = tk.BooleanVar(value=(_ix in _swaps))
                    _mul_vars[_ix] = (_cid, _v)
                    tk.Checkbutton(_opt_box, text=_label, variable=_v,
                                   bg="#1a1d24", fg="#dfe3ea", selectcolor="#2d3342",
                                   activebackground="#1a1d24", activeforeground="#e8c35a",
                                   font=_F, anchor="w").pack(fill="x", anchor="w")
                return
            tk.Radiobutton(_opt_box, text="不指定（让 AI 自己改选次优）", variable=pref_var,
                           value="", bg="#1a1d24", fg="#dfe3ea", selectcolor="#2d3342",
                           activebackground="#1a1d24", activeforeground="#e8c35a",
                           font=_F, anchor="w").pack(fill="x", anchor="w")
            for _o in (_d.get("options") or [])[:24]:
                tk.Radiobutton(_opt_box, text=_fmt(_o), variable=pref_var,
                               value=repr(tuple(str(x) for x in _o)), bg="#1a1d24",
                               fg="#dfe3ea", selectcolor="#2d3342",
                               activebackground="#1a1d24", activeforeground="#e8c35a",
                               font=_F, anchor="w").pack(fill="x", anchor="w")

        try:
            var.trace_add("write", _rebuild_options)
        except Exception:
            pass
        _rebuild_options()

        def _record():
            try:
                idx = int(var.get())
                d = decisions[max(0, min(idx, len(decisions) - 1))]
                from . import ai_corrections as _ac
                import ast as _ast
                _ctx_d = {"phase": d.get("phase", ""), "label": d.get("label", "")}
                _sfp = d.get("fp", "")
                _chosen = d.get("chosen")
                # 偏好对里除了「否掉什么 / 改成什么」，再存一份**局面快照** ——
                # 用户问「AI 能不能从纠正里推理出差异」：要学就得有可训练的特征，
                # 而光有局面指纹（不可逆哈希）是**训不出来**的。这里开始攒特征。
                _state_d = {"phase": d.get("phase", ""), "label": d.get("label", "")}
                try:
                    _g_snap = getattr(self, "_last_game", None)
                    _me_snap = getattr(self, "_last_me", None)
                    if _g_snap is not None and _me_snap is not None:
                        _opp_snap = _g_snap.other(_me_snap)
                        # 局面快照的**唯一定义**在 `ws/l3_feats.py`（训练侧、模拟侧、
                        # 对局记录共用同一份）。这里以前手抄了一遍同样的字段 —— 抄写一旦
                        # 漂移，训练数据会**静默**变成「字段读不到 ⇒ 特征全 0」，不报错、
                        # 只是越训越笨，所以改成调用。
                        from . import l3_feats as _LF
                        _state_d.update(_LF.state_from_players(
                            _me_snap, _opp_snap, getattr(_g_snap, "turn_count", 0)))
                        # 候选打分表：回答「AI 是**缺特征**还是**差权重**」的关键数据 ——
                        # 出人决策 = 每张可出的牌 × 5 个位置 的现有打分（`_cand_score`）。
                        # 实测（50 个决策点）：46% 的局面里「同一张牌放不同位置」**完全同分**，
                        # 也就是位置维度根本没被建模 —— 玩家的纠正正好落在这里。
                        try:
                            from . import ai as _ai_mod
                            _ai_s = _ai_mod.AIController(_g_snap, _me_snap)
                            _vw_s = _ai_s.view
                            _tbl_s = []
                            for _i_s, _ci_s in enumerate(list(_me_snap.hand or [])):
                                try:
                                    if not bool(_me_snap.can_play_card(_ci_s)):
                                        continue
                                except Exception:
                                    continue
                                for _pz_s in (0, 1, 2, 3, 4):
                                    try:
                                        _tbl_s.append([str(getattr(_ci_s.card, "card_id", "")),
                                                       _pz_s,
                                                       round(float(_ai_s._cand_score(
                                                           _i_s, _pz_s, _vw_s)), 2)])
                                    except Exception:
                                        pass
                            if _tbl_s:
                                _state_d["cand_scores"] = _tbl_s
                        except Exception:
                            pass
                except Exception:
                    pass
                if _mul_vars:
                    # 置换**多选**：按玩家的**实际改动逐张**落规则。
                    # 用户报过：以前不管玩家改的是哪张，所有规则一律拿 AI 的 `chosen` 当
                    # 「被否决动作」—— 于是 ① 规则里显示的不是玩家动过的那张卡（"没有原来选的卡"）；
                    # ② 玩家仍然勾着要换的那张反被写进否决集，重推时真的不换了。
                    _was_swaps = set(str(x) for x in (d.get("swaps") or []))
                    _plist = []      # 玩家改动的每一张（逐条交给 AI 应用）
                    _vlist = []      # 玩家真正否决的每一条（逐张改动的反向）
                    _final = []      # 玩家最终勾选「要换掉」的**完整清单**（用于显示）
                    for _ix, _pair in sorted(_mul_vars.items(),
                                             key=lambda _kv: (int(_kv[0])
                                                              if str(_kv[0]).isdigit() else 0)):
                        # 键 = 手牌序号；值 = (卡号, 勾选变量) —— 同名卡各自一条
                        try:
                            _cid, _v = _pair
                        except Exception:
                            continue
                        _cid, _ix = str(_cid), str(_ix)
                        _on, _was = bool(_v.get()), (_ix in _was_swaps)
                        if _on:
                            _final.append([_cid, _ix])   # 最终要换的（含 AI 原本就要换的）
                        if _on == _was:
                            continue                         # 勾选没动 ⇒ 不为它落规则
                        if _was:        # 取消勾选：AI 想换 → 玩家要留
                            _rej = ("mulligan_swap", _cid, _ix)
                            _want = ("mulligan_keep", _cid, _ix)
                            _note = "玩家判定该决策错误：这张要保留"
                        else:           # 新勾上：玩家要换
                            _rej = ("mulligan_keep", _cid, _ix)
                            _want = ("mulligan_swap", _cid, _ix)
                            _note = "玩家判定该决策错误：这张要换掉"
                        _plist.append(_want)
                        _vlist.append(_rej)
                        _ac.save_preference_pair(_sfp, _rej, _want, state=_state_d)
                    if _plist:
                        # 一次纠正落**一条**规则（用户要求）：`action` = AI 的原决策（记录用，
                        # **不拿它去否决** —— 否则玩家仍想换的卡会被一起干掉），
                        # `veto_list` = 玩家真正否决的每一条（逐张改动的反向），
                        # `preferred_list` = 玩家改动的每一张（AI 逐条应用），
                        # `final_swaps` = 玩家最终要换的整份清单 ⇒ 描述写成「改为换掉 A 与 B」。
                        path = _ac.save_rule(_sfp, _chosen, ctx=_ctx_d,
                                             note="玩家判定该决策错误",
                                             preferred=_plist[0],
                                             preferred_list=_plist,
                                             final_swaps=_final,
                                             veto_list=_vlist)
                    else:
                        # 勾选与 AI 计划一致 ⇒ 仍记「AI 这个决策是错的」，让它自己改选
                        path = _ac.save_rule(_sfp, _chosen, ctx=_ctx_d,
                                             note="玩家判定该决策错误")
                else:
                    _prefs = []                              # 玩家指定的正确动作（单选）
                    import ast as _ast
                    try:
                        if pref_var.get():
                            _prefs = [tuple(_ast.literal_eval(pref_var.get()))]
                    except Exception:
                        _prefs = []
                    path = _ac.save_rule(_sfp, _chosen, ctx=_ctx_d,
                                         note="玩家判定该决策错误",
                                         preferred=(_prefs[0] if _prefs else None))
                    for _p1 in _prefs:
                        if _p1 is not _prefs[0]:
                            _ac.save_rule(_sfp, _chosen, ctx=_ctx_d,
                                          note="玩家判定该决策错误", preferred=_p1)
                        _ac.save_preference_pair(_sfp, _chosen, _p1, state=_state_d)
                self._strategy_status_set(
                    "已记录纠正：%s —— 点「🔄 再次分析」看纠正后的计划" % d.get("label", ""))
                self._strategy_feedback_note(d, path)
                self._corr_refresh_label()
            except Exception as exc:
                self._strategy_status_set("纠正保存失败：%s" % type(exc).__name__)
            win.destroy()

        btns = tk.Frame(wrap, bg="#1a1d24")
        btns.pack(fill="x", pady=(10, 0))
        tk.Button(btns, text="记录为错误", command=_record, bg="#8a4a4a", fg="#ffffff",
                  bd=0, padx=16, pady=5, font=_F).pack(side="left")
        tk.Button(btns, text="取消", command=win.destroy, bg="#39415a", fg="#e8e8ea",
                  bd=0, padx=16, pady=5, font=_F).pack(side="right")
        try:
            self.center_popup(win)
            win.lift()
        except Exception:
            pass

    def _strategy_feedback_note(self, decision, path):
        """把这条纠正同时记进反馈日志（保留原来的 JSONL 记录）。"""
        try:
            from .ai_plan import save_feedback
            save_feedback({"verdict": "wrong", "kind": "decision",
                           "decision": decision.get("label", ""),
                           "action": list(decision.get("chosen") or []),
                           "rules_path": path})
        except Exception:
            pass

    def _strategy_run(self):
        """（再次）分析：读当前局面 + 推演后续几步。"""
        g = getattr(self, "_last_game", None)
        me = getattr(self, "_last_me", None)
        # 用户报「置换显示了对方的操作」——根因是这里原来直接退回 players[0]，
        # 在「玩家 vs AI」里那是 AI 自己。改为优先认**人类控制器**那一方。
        if me is None and g is not None:
            for _i, _pl in enumerate(getattr(g, "players", None) or []):
                _ctrl = getattr(g, "controller_p%d" % (_i + 1), None)
                if _ctrl is not None and getattr(_ctrl, "is_human", False):
                    me = _pl
                    break
        if me is None and g is not None:
            try:
                me = g.turn_player
            except Exception:
                me = None
        if g is None:
            self._strategy_set_text("（还没有进行中的对局：先开一局，再点「🧠 AI 模拟策略」）")
            return
        if me is None:
            try:
                me = g.players[0]
            except Exception:
                me = None
        if me is None:
            self._strategy_set_text("（拿不到我方玩家对象，无法分析）")
            return
        self._strategy_set_text("分析中…（读局面 + 在克隆局面上推演后续几步）")
        self._strategy_status_set("分析中…")
        try:
            self.root.update_idletasks()
        except Exception:
            pass
        try:
            from .ai_plan import build_plan
            plan = build_plan(g, me, max_steps=260)   # 输出行预算：一回合的主阶段+攻击阶段远超旧值 18
        except Exception as exc:
            self._strategy_set_text("分析失败：%s: %s" % (type(exc).__name__, exc))
            self._strategy_status_set("分析失败")
            return
        self._strategy_plan = plan
        self._strategy_ctx = {
            "me": getattr(me, "name", ""),
            "opp": getattr(getattr(me, "opponent", None), "name", ""),
            "turn": int(getattr(g, "turn_count", 0) or 0),
            "phase": str(getattr(g, "phase", "") or ""),
        }
        self._strategy_set_text(plan["text"])
        self._strategy_status_set("分析完成（%s）—— 可以给 ✅/❌ 反馈" % plan["stamp"][11:])

    def _strategy_feedback(self, verdict: str):
        """把玩家的 ✅/❌ 反馈连同这次分析与推演一起落盘。"""
        plan = getattr(self, "_strategy_plan", None)
        if not plan:
            self._strategy_status_set("还没有分析结果，先点「🔄 再次分析」")
            return
        if verdict == "wrong":
            # ❌：让玩家指明**哪个决策**错了 → 存成规则 → AI 之后遵守（用户要求闭环）
            self._open_correction_picker(plan)
            return
        ctx = getattr(self, "_strategy_ctx", {}) or {}
        try:
            from .ai_plan import save_feedback
            rec = {"verdict": verdict, "stamp": plan.get("stamp", ""),
                   "me": ctx.get("me", ""), "opp": ctx.get("opp", ""),
                   "turn": ctx.get("turn", 0), "phase": ctx.get("phase", ""),
                   "analysis": plan.get("analysis", []), "steps": plan.get("steps", [])}
            path = save_feedback(rec)
        except Exception as exc:
            self._strategy_status_set("反馈保存失败：%s" % type(exc).__name__)
            return
        label = "✅ 正确" if verdict == "correct" else "❌ 错误"
        self._strategy_status_set("已记录 %s%s" % (label, "（%s）" % os.path.basename(path) if path else "（保存失败）"))

    def _battle_console_clicked(self):
        """[CONSOLE-1] 打开（或前置）对战控制台弹窗。"""
        win = getattr(self, "_battle_console_win", None)
        if win is None or not win.winfo_exists():
            self._build_battle_console()
            win = self._battle_console_win
        win.deiconify()
        # [CONSOLE-2] 每次打开都摆到屏幕正中（DPI 感知，与主窗口 center_root 同口径）
        self.center_popup(win)
        win.lift()
        try:
            win.focus_force()
        except Exception:
            pass

    def _console_clicked(self):
        """对局中打开 AI 模拟控制台（回调由 ws_client 注入 _on_console）。"""
        cb = getattr(self, "_on_console", None)
        if cb is None:
            return
        try:
            cb()
        except Exception:
            pass

    def _pause_toggled(self):
        """暂停/继续 AI（暂停后 AI 停在当前操作，便于观察局面）。"""
        self._paused = not self._paused
        try:
            self._pause_btn.configure(text="▶继续" if self._paused else "⏸暂停")
        except Exception:
            pass
        cb = getattr(self, "_on_pause_toggle", None)
        if cb is not None:
            try:
                cb(self._paused)
            except Exception:
                pass

    def _redraw(self):
        """Re-render zones + hand from the last known game state (board-only)."""
        g = getattr(self, "_last_game", None)
        if g is None:
            return
        me = getattr(self, "_last_me", None)
        p1, p2 = g.players[0], g.players[1]
        my_side = me if me is not None else p1
        op_side = getattr(self, "_last_opp", None) if me is not None else p2
        turn_name = getattr(self, "_last_turn_name", "") or ""
        self.my_title.configure(text=f"我方 · {my_side.name}" + ("  ◆当前回合" if turn_name == my_side.name else ""))
        self.my_stats.configure(text=self._stat_text(my_side))
        self.opp_title.configure(text=f"对手 · {op_side.name}" + ("  ◆当前回合" if turn_name == op_side.name else ""))
        self.opp_stats.configure(text=self._stat_text(op_side))
        self._render_zones("my", my_side)
        self._render_zones("opp", op_side)
        if me is not None:
            self._render_hand(me.hand)
        else:
            hv = getattr(self, "_hand_view", 0)
            self._render_hand((p1 if hv == 0 else p2).hand)

    def _render_zones(self, side, p: PlayerState):
        # stage slots
        self._render_stage_row(self.my_slots if side == "my" else self.opp_slots,
                               self.my_frames if side == "my" else self.opp_frames,
                               self.my_slot_info if side == "my" else self.opp_slot_info,
                               f"{side}_front", [p.stage[x] for x in (0, 1, 2)])
        self._render_stage_row(self.my_slots if side == "my" else self.opp_slots,
                               self.my_frames if side == "my" else self.opp_frames,
                               self.my_slot_info if side == "my" else self.opp_slot_info,
                               f"{side}_back", [p.stage[x] for x in (3, 4)])
        # landscape zones: climax is smaller to hug its frame and rotated 180°
        # (reversed landscape); memory shares the front-row rested-card width
        # and is also rotated 180° (level/memory/climax all face the same way)
        # art_width 必须用**类常量**（基准逻辑尺寸）：_photo 内部会再乘 UI_SCALE；
        # 实例的 self.LAND_W/self.SLOT_W 已被 _apply_scale 换成缩放后像素值，
        # 再传进去会二次放大（回忆区卡图曾因此 240×172 撑破 187×149 的框）
        # 高潮区框与回忆区框同尺寸（_build_back_row 用的是 MEMORY_W/H），art_width
        # 也用同一基准值，两区卡图大小一致、各自填满自己的框
        self._render_land(getattr(self, f"{side}_climax_slot"), p.climax_area, "高潮区",
                          clickable=True, art_width=TkApp.SLOT_W - 8, rotate=270)
        self._render_land(getattr(self, f"{side}_memory_slot"), p.memory, "回忆区",
                          clickable=True, art_width=TkApp.SLOT_W - 8, rotate=270)
        self._render_level(getattr(self, f"{side}_level_canvas"), p.level)
        self._render_clock(getattr(self, f"{side}_clock_canvas"), p.clock)
        self._render_stock(getattr(self, f"{side}_stock_canvas"), p.stock, side)
        # deck (card back) + waiting room (top card, clickable to inspect)
        self._render_deck(getattr(self, f"{side}_deck_slot"), p.deck)
        self._render_waiting(getattr(self, f"{side}_wait_slot"), p.waiting_room)

    def _render_stage_row(self, slots_map, frames_map, infos_map, key, chars):
        slots = slots_map[key]
        frames = frames_map[key]
        infos = infos_map[key]
        # 记录本行当前卡（供 _clear_slot_highlight 恢复边框时区分有无标识物）
        self._slot_chars[key] = list(chars)
        for i, s in enumerate(slots):
            ci = chars[i] if i < len(chars) else None
            if ci is None:
                s.configure(image="", text="空", fg="#5a6072")
                try:
                    frames[i].configure(highlightbackground="#3a4152")
                except Exception:
                    pass
                # 信息条固定结构保留：清空文本并隐藏第二行（不 destroy——
                # destroy 会破坏预建标签引用，之后该格子上卡信息条永不显示）
                lbs = getattr(infos[i], "_lbs", None)
                if lbs is not None:
                    for lb in lbs.values():
                        try:
                            lb.configure(text="")
                        except Exception:
                            pass
                    try:
                        lbs["atk2"].master.pack_forget()
                    except Exception:
                        pass
                continue
            # 有标识物（マーカー）的角色：格子边框紫色高亮（与选中金框区分），
            # 有无标识物据此区分
            has_markers = bool(getattr(ci, "markers", None))
            try:
                frames[i].configure(
                    highlightbackground="#a78bfa" if has_markers else "#3a4152")
            except Exception:
                pass
            # rest -> rotated landscape: my side clockwise, opponent mirrored
            # counter-clockwise (per user's visual calibration rotate=270 is the
            # clockwise-looking one); reverse -> rotated 180
            my_side = key.startswith("my")
            rot = (270 if my_side else 90) if ci.state == "rest" \
                else (180 if ci.state == "reverse" else 0)
            # shrink the art slightly so it always fits fully inside the slot
            # frame; when rotated the original is loaded narrower so the
            # rotated width matches the slot
            if rot in (90, 270):
                # rested cards: rotated width = slot inner width, so the card's
                # top and bottom (left/right after rotation) touch the frame's
                # left and right edges; height follows the card ratio
                photo = self._photo(ci.card_id, TkApp.SLOT_W - 8, rotate=rot)
                align = "center"
            else:
                # upright cards: keep a margin so the border never clips them
                photo = self._photo(ci.card_id, TkApp.SLOT_W - 14, rotate=rot)
                align = "center"
            mark = {"stand": "", "rest": "〔横〕", "reverse": "〔倒〕"}.get(ci.state, "")
            txt = f"{ci.card.name[:7]}\n{mark}"
            if photo:
                s.configure(image=photo, text="", anchor=align)
                s.image = photo
                self._keep(photo)
            else:
                s.configure(image="", text=txt, fg="#e8e8ea")
            # live stat bar: 固定结构预建标签，只更新文本/颜色（不重建——
            # 防 destroy 瞬时状态导致的卡图区高度跳变/上下抖动）
            info_f = infos[i]
            lbs = getattr(info_f, "_lbs", None)
            if lbs is not None:
                def _set(lb, text, changed, base_fg="#9aa0ad"):
                    try:
                        lb.configure(text=text,
                                     fg="#ff6b6b" if changed else base_fg,
                                     font=("Microsoft YaHei", max(SZ(10), 8), "bold")
                                     if changed else ("Microsoft YaHei", max(SZ(10), 8)))
                    except Exception:
                        pass   # 布局重建竞态：Label 已被销毁，下次 _slot_row 重建结构
                _set(lbs["atk"], f"攻{ci.power}", ci.power != ci.card.power)
                _set(lbs["soul"], f"魂{ci.soul}", ci.soul != ci.card.soul)
                if ci.is_character:
                    _set(lbs["lv"], f"L{ci.level}", ci.level != ci.card.level)
                    _set(lbs["cost"], f"费{ci.cost}", ci.cost != ci.card.cost)
                else:
                    lbs["lv"].configure(text="")
                    lbs["cost"].configure(text="")
                attacking = bool(getattr(ci, "attacking", False))
                markers = list(getattr(ci, "markers", None) or [])
                try:
                    lbs["atk2"].configure(text="⚔攻击中" if attacking else "")
                    lbs["mk"].configure(text=f"◆{len(markers)}" if markers else "")
                    # 第二行：默认 1 行，攻击中/指示物存在时显示（超长才 2 行）
                    if attacking or markers:
                        lbs["atk2"].master.pack(fill="x")
                    else:
                        lbs["atk2"].master.pack_forget()
                except Exception:
                    pass

    def _prop_label(self, parent, text: str, changed: bool, base_fg: str = "#9aa0ad",
                    red: str = "#ff6b6b", font: tuple = None) -> tk.Label:
        """A small stat label; red when the value differs from the printed card.
        字号随窗口缩放（SZ(10) 起步，缩小窗口同步缩小避免信息条被裁剪）。"""
        if font is None:
            font = ("Microsoft YaHei", max(SZ(10), 8))
        lb = tk.Label(parent, text=text, bg="#232936",
                      fg=red if changed else base_fg,
                      font=("Microsoft YaHei", max(SZ(10), 8), "bold") if changed else font)
        lb.pack(side="left", padx=1)
        return lb

    def _render_level(self, canvas: tk.Canvas, level_list: list):
        """Level zone: rotated (landscape) cards stacked top-down; newest on top,
        older cards peek out below so the count is visible. Click to inspect all."""
        canvas.delete("all")
        w, h = self.LEVEL_W, self.LEVEL_H
        n = len(level_list)
        if n == 0:
            canvas.create_text(w / 2, h / 2, text="等级区", fill="#5a6072")
            canvas.bind("<Button-1>", lambda e: None)
            return
        card_w, card_h = 112, 76           # rotated (landscape) art
        peek = 12                          # visible strip of each covered card
        total = card_h + (n - 1) * peek
        top = max(0, (h - total) // 2)
        for i, ci in enumerate(level_list):
            y = top + i * peek             # oldest at top-most stack position
            photo = self._photo(ci.card_id, card_w, rotate=270)
            if photo:
                canvas.create_image(0, y, anchor="nw", image=photo)
                self._keep(photo)
            else:
                canvas.create_rectangle(0, y, card_w, y + card_h, outline="#3a4152")
                canvas.create_text(card_w / 2, y + card_h / 2, text=ci.card.name[:4],
                                   fill="#e8e8ea", width=card_w)
        canvas.create_text(w - 2, 2, anchor="ne", text=f"×{n}",
                           fill="#e8c35a", font=("Microsoft YaHei", max(SZ(8), 6)))
        canvas.bind("<Button-1>",
                    lambda e, lst=level_list: self._show_zone_dialog("等级区", lst))

    def _render_stock(self, canvas: tk.Canvas, stock_list: list, side: str = "my"):
        """Stock zone: horizontal (rotated) card backs stacked top-down.
        My side rotates clockwise (top toward the right edge), the opponent's
        counter-clockwise (mirrored)."""
        canvas.delete("all")
        w, h = self.STOCK_W, self.STOCK_H
        n = len(stock_list)
        if n == 0:
            canvas.create_text(w / 2, h / 2, text="费用区\n空", fill="#5a6072")
            return
        cb = self._card_back_photo(rotate=270 if side == "my" else 90, width=self.STOCK_W)
        if cb is not None:
            cw, chh = cb.width(), cb.height()
            # keep the topmost card fully visible: shrink the peek if the stack
            # would exceed the frame height
            peek = 8
            if n > 1 and chh + (n - 1) * peek > h:
                peek = max(1, (h - chh) // (n - 1))
            total = chh + (n - 1) * peek
            top = max(0, (h - total) // 2)
            for i in range(n):
                y = top + i * peek
                # right-aligned: the card's top (after rotation) hugs the frame's right edge
                canvas.create_image(w - cw - 2, y, anchor="nw", image=cb)
            canvas.create_text(w - 2, 2, anchor="ne", text=f"×{n}",
                               fill="#e8c35a", font=("Microsoft YaHei", max(SZ(11), 7), "bold"))
            self._keep(cb)
            return
        card_w, card_h = 56, 40         # landscape card back
        peek = 8                            # visible strip of each covered card
        total = card_h + (n - 1) * peek
        top = max(0, (h - total) // 2)
        for i in range(n):
            y = top + i * peek
            canvas.create_rectangle(1, y, card_w - 1, y + card_h - 1,
                                    outline="#e8c35a", width=2, fill="#2a1f3d")
            canvas.create_oval(6, y + 6, card_w - 6, y + card_h - 6,
                               outline="#e8c35a", width=1)
        canvas.create_text(w - 2, 2, anchor="ne", text=f"×{n}",
                           fill="#e8c35a", font=("Microsoft YaHei", max(SZ(11), 7), "bold"))

    def _render_clock(self, canvas: tk.Canvas, clock_list: list):
        """Clock zone: cards laid out left to right (no stacking). Left/right
        click opens the zone dialog (right-click a card there for details)."""
        canvas.delete("all")
        w, h = self.CLOCK_W, self.CLOCK_H
        n = len(clock_list)
        if n > 0:
            canvas.bind("<Button-1>", lambda e: self._show_zone_dialog("时计区", clock_list))
            canvas.bind("<Button-3>", lambda e: self._show_zone_dialog("时计区", clock_list))
        if n == 0:
            canvas.create_text(w / 2, h / 2, text="时计区（点击查看）", fill="#5a6072")
            return
        card_w_base = 62
        card_w, card_h = SZ(62), SZ(86)
        for i, ci in enumerate(clock_list):
            x = SZ(4) + i * (card_w + SZ(2))
            photo = self._photo(ci.card_id, card_w_base)
            # 时计区的高潮卡不要横置：官方 jp 卡图的高潮原画绝大多数是**横版**
            # （实测 jp 池 2034/2089 张、EN/CN 池 644 张在 rot=0 时是 80×57 的
            # 横置小图），按竖格宽度直接摆就成了「躺着」的卡。检测到横版原画时
            # 旋转 90° 竖直摆放——旋转后宽度=目标宽、高度按原宽等比（80×112），
            # 与同排竖卡完全对齐。
            if (photo is not None
                    and getattr(ci.card, "is_climax", False)
                    and photo.width() > photo.height()):
                # 批 UI-6b：竖置方向修正 —— 用户反馈原来反了，改 90（等效再转 180°）
                rotated = self._photo(ci.card_id, card_w_base, rotate=90)
                if rotated is not None:
                    photo = rotated
            if photo:
                canvas.create_image(x, (h - card_h) // 2, anchor="nw", image=photo)
                self._keep(photo)
            else:
                canvas.create_text(x + card_w / 2, h / 2, text=ci.card.name[:4],
                                   fill="#e8e8ea", width=card_w)
        if n > 1:
            canvas.create_text(w - 2, h - 2, anchor="se", text=f"×{n}",
                               fill="#e8c35a", font=("Microsoft YaHei", max(SZ(11), 7), "bold"))

    def _render_land(self, lbl: tk.Label, cards: list, title: str, clickable: bool = False,
                     art_width: Optional[int] = None, rotate: int = 0):
        # bind click-to-inspect for clickable zones (memory / climax)
        lbl.bind("<Button-1>", lambda e: self._show_zone_dialog(title, cards))
        if not cards:
            lbl.configure(image="", text=title, fg="#5a6072")
            return
        ci = cards[-1]  # topmost (newest)
        is_cx = bool(getattr(ci.card, "is_climax", False))
        # 高潮区/回忆区都是**横版框**，高潮卡应横置摆放（与实卡一致）。原画方向
        # 因系列而异：官方 jp 池 2034/2089 张是横版原画（rot=0 正好），但 EN/CN 池
        # 有 2288 张、jp 池有 55 张是**竖版**原画——不旋转就会竖着撑破横版框
        # （实测 opp_climax_slot 图 176×246 vs 框 187×149）。故按原画实际方向
        # 自适应：竖版原画转 90°、横版原画保持不动。
        # （宽度用类常量的基准值：_photo 内部会乘 UI_SCALE）
        w = art_width if art_width is not None else TkApp.LAND_W
        if is_cx and rotate:
            _base = self._photo(ci.card_id, w)
            rot = rotate if (_base is not None
                             and _base.width() <= _base.height()) else 0
        else:
            rot = 0 if is_cx else (rotate if rotate else True)
        count = f"×{len(cards)}" if len(cards) > 1 else ""
        # 回忆区里侧（face_down）卡：显示卡背，不泄露卡面（点开列表弹窗
        # 同样由 _show_zone_dialog 区分）
        if getattr(ci, "face_down", False):
            cb = self._card_back_photo(rotate=rot, width=w)
            if cb:
                lbl.configure(image=cb, text=f"裏 {count}", fg="#e8c35a",
                              compound="bottom", font=("Microsoft YaHei", max(SZ(8), 6)))
                lbl.image = cb
                self._keep(cb)
            else:
                lbl.configure(image="", text=f"裏向き {title} {count}", fg="#8a94a8")
            return
        photo = self._photo(ci.card_id, w, rotate=rot)
        if photo:
            lbl.configure(image=photo, text=count, fg="#e8c35a",
                          compound="bottom", font=("Microsoft YaHei", max(SZ(8), 6)))
            lbl.image = photo
            self._keep(photo)
        else:
            lbl.configure(image="", text=f"{title} {count}", fg="#e8e8ea")

    def _render_deck(self, lbl: tk.Label, deck: list):
        n = len(deck)
        # clear previous canvas in this frame (keep the label itself)
        for w in lbl.master.winfo_children():
            if w is not lbl:
                w.destroy()
        if n == 0:
            lbl.configure(image="", text="牌组区\n空", fg="#5a6072")
            return
        # use a real card-back image if provided (assets/cardback.png), else the
        # drawn pattern below; size by HEIGHT so it fits the frame with room for
        # the count label
        cb = self._card_back_photo(width=max(1, int((self.DECK_H - 24) * 0.674)))
        if cb is not None:
            lbl.configure(image=cb, text=f"×{n}", fg="#e8c35a",
                          compound="bottom", font=("Microsoft YaHei", max(SZ(8), 6)))
            lbl.image = cb
            self._keep(cb)
            return
        # draw a card-back pattern on a canvas
        canvas = tk.Canvas(lbl.master, width=self.DECK_W - 4, height=self.DECK_H - 4,
                           bg="#2a1f3d", highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        canvas.create_rectangle(4, 4, self.DECK_W - 4, self.DECK_H - 4, outline="#e8c35a", width=2)
        canvas.create_oval(8, 8, self.DECK_W - 8, self.DECK_H - 8, outline="#e8c35a", width=1)
        canvas.create_text(self.DECK_W / 2, self.DECK_H / 2 - 6, text="WS", fill="#e8c35a",
                           font=("Microsoft YaHei", max(SZ(11), 7), "bold"))
        canvas.create_text(self.DECK_W / 2, self.DECK_H / 2 + 10, text=f"×{n}", fill="#e8e8ea",
                           font=("Microsoft YaHei", max(SZ(7), 6)))
        self._keep(canvas)

    _card_back_cache = {}
    _card_back_path = None

    def _card_back_path_of(self):
        if self._card_back_path is None:
            from . import app_path
            p = app_path("assets", "cardback.png")
            self._card_back_path = os.path.normpath(p) if os.path.isfile(os.path.normpath(p)) else None
        return self._card_back_path

    def _card_back_photo(self, rotate: int = 0, width: int = 0):
        """Load the official card-back image (assets/cardback.png) once per
        rotation, if present."""
        path = self._card_back_path_of()
        if path is None:
            return None
        key = (rotate, width)
        if key in self._card_back_cache:
            return self._card_back_cache[key]
        try:
            photo = gdi_image.get_photoimage(self.root, path, width or self.DECK_W, rotate=rotate)
            self._card_back_cache[key] = photo
            return photo
        except Exception:
            self._card_back_cache[key] = None
            return None

    def _render_waiting(self, lbl: tk.Label, waiting: list):
        if not waiting:
            lbl.configure(image="", text="休息区\n空", fg="#5a6072")
            return
        ci = waiting[-1]  # topmost
        photo = self._photo(ci.card_id, TkApp.DECK_W - 8)
        # 休息区是竖版框：横版原画的高潮卡躺着显示会与框不齐（用户要求与时计区
        # 一致地竖置）——检测到横版原画时旋转 90°；旋转后宽度=目标宽、高度按
        # 原宽等比，与同栏竖卡完全相同。
        if (photo is not None
                and getattr(ci.card, "is_climax", False)
                and photo.width() > photo.height()):
            rotated = self._photo(ci.card_id, TkApp.DECK_W - 8, rotate=270)
            if rotated is not None:
                photo = rotated
        if photo:
            lbl.configure(image=photo, text=f"休息区 ×{len(waiting)}", fg="#e8c35a",
                          compound="bottom", font=("Microsoft YaHei", max(SZ(7), 6)))
            lbl.image = photo
            self._keep(photo)
        else:
            lbl.configure(image="", text=f"休息区 ×{len(waiting)}", fg="#e8e8ea")
        lbl.bind("<Button-1>", lambda e: self._show_zone_dialog("休息区", waiting))

    def _stat_text(self, p: PlayerState) -> str:
        wr_climax = sum(1 for c in p.waiting_room if c.card.is_climax)
        return (f"等级{p.level_number} 时钟{len(p.clock)}/7 费{len(p.stock)} "
                f"手牌{len(p.hand)} 牌库{len(p.deck)} "
                f"等待室{len(p.waiting_room)}(高{wr_climax}) 记忆{len(p.memory)}")

    # ------------------------------------------------------------------ hand
    HAND_ART_W = 110
    HAND_ART_H = 153   # 110 * 206/148（卡图比例），固定格子尺寸防"框缩小"

    def _render_hand(self, hand: List[CardInstance]):
        """Render the hand as a grid in the left column (2 per row).
        增量更新：复用已有格子，固定格子尺寸（卡图失败也不缩小），
        避免整区重建导致的刷新闪动。"""
        self._last_hand = hand
        # 「新入」标识：渲染对比上次手牌实例集合——两次渲染之间新进手牌的卡亮「新」。
        # 最新语义（用户）：每当有新卡入手，旧卡的标立即消失——fresh 替换而非累积；
        # 回合切换（turn_count 变化）/离场同样清除（兜底，不依赖回合为唯一刷新点）。
        _tc = getattr(getattr(self, "_last_game", None), "turn_count", None)
        cur_ids = {id(ci) for ci in hand}
        prev_ids = getattr(self, "_hand_ids", None)
        if prev_ids is None or _tc != getattr(self, "_hand_turn", None):
            self._hand_new_ids = set()
            self._hand_turn = _tc
        if not getattr(self, "_hand_new_ids", None):
            self._hand_new_ids = set()
        if prev_ids is not None:
            fresh = cur_ids - prev_ids
            if fresh:
                self._hand_new_ids = fresh   # 替换：只有最近一次入手的卡带标，旧标自动消失
        self._hand_ids = cur_ids
        self._hand_new_ids = (self._hand_new_ids or set()) & cur_ids
        if not hasattr(self, "_hand_cells"):
            self._hand_cells = []
        cells = self._hand_cells
        aw, ah = self.HAND_ART_W, self.HAND_ART_H
        if not hand:
            for w in cells:
                try:
                    w.destroy()
                except Exception:
                    pass
            self._hand_cells = []
            tk.Label(self.hand_grid, text="（空）", bg="#1d212b", fg="#5a6072",
                     font=("Microsoft YaHei", max(SZ(11), 7))).pack(pady=10)
            return
        self.hand_title.configure(text=f"🂠 手牌（{len(hand)}）")
        # 清理非格子的残留控件（如"（空）"标签）
        for w in list(self.hand_grid.winfo_children()):
            if w not in cells:
                try:
                    w.destroy()
                except Exception:
                    pass
        # 1) 补齐/裁减格子数量（固定尺寸）
        while len(cells) < len(hand):
            i = len(cells)
            row = i // 2
            col = i % 2
            cell = tk.Frame(self.hand_grid, bg="#2d3342", bd=1, relief="groove",
                            highlightthickness=2, highlightbackground="#3a4152",
                            width=aw + SZ(12), height=ah + SZ(40))
            cell.pack_propagate(False)
            cell.grid(row=row, column=col, padx=3, pady=3, sticky="n")
            photo_lbl = tk.Label(cell, bg="#2d3342")
            photo_lbl.place(x=SZ(5), y=SZ(2), width=aw, height=ah)
            stat_row = tk.Frame(cell, bg="#2d3342")
            # 信息栏高度随缩放放大（固定 28px 在 DPI 放大/大字号时会把
            # L/费 文字上下裁切——用户实测「手牌信息栏显示不全」）
            stat_row.place(x=SZ(4), y=ah + SZ(5), width=aw + SZ(2), height=SZ(28))
            lv_lb = tk.Label(stat_row, text="", bg="#2d3342", fg="#e8c35a",
                             font=("Microsoft YaHei", max(SZ(11), 8)))
            lv_lb.pack(side="left", padx=(SZ(2), 0), pady=SZ(2))
            cost_lb = tk.Label(stat_row, text="", bg="#2d3342", fg="#e8c35a",
                               font=("Microsoft YaHei", max(SZ(11), 8)))
            cost_lb.pack(side="left", padx=(SZ(6), 0), pady=SZ(2))
            cell._photo_lbl = photo_lbl
            cell._lv_lb = lv_lb
            cell._cost_lb = cost_lb
            # 「新入」角标：本回合新加入手牌的卡右上角金色「新」标识
            new_lbl = tk.Label(cell, text="新", bg="#e8c35a", fg="#1a1d24",
                               font=("Microsoft YaHei", max(SZ(8), 6), "bold"))
            new_lbl.place_forget()
            cell._new_lbl = new_lbl
            cell._cid = None
            cell._photo = None
            cells.append(cell)
        for extra in cells[len(hand):]:
            try:
                extra.destroy()
            except Exception:
                pass
        del cells[len(hand):]
        # 2) 更新每张卡内容（卡变化或卡图缺失时重建卡图；文字直接改）
        for i, ci in enumerate(hand):
            cell = cells[i]
            if cell._cid != ci.card_id or cell._photo is None:
                cell._cid = ci.card_id
                if cell._photo is not None:
                    try:
                        self._keep_list.remove(cell._photo)
                    except Exception:
                        pass
                photo = self._photo(ci.card_id, TkApp.HAND_ART_W)
                cell._photo = photo
                if photo:
                    cell._photo_lbl.configure(image=photo, text="", bg="#2d3342")
                    self._keep(photo)
                else:
                    # 卡图加载失败：同尺寸占位（格子不缩小），后台自动重试
                    cell._photo_lbl.configure(image="", text=ci.card.name[:6],
                                              bg="#2d3342", fg="#e8e8ea",
                                              font=("Microsoft YaHei", max(SZ(11), 7)))
            lvl = ci.level
            lvl_changed = lvl != ci.card.level
            # 等级字体固定较大（等级变化只变红警示，不再放大加粗）
            cell._lv_lb.configure(text=f"L{lvl}",
                                  fg="#ff6b6b" if lvl_changed else "#e8c35a",
                                  font=("Microsoft YaHei", max(SZ(11), 8)))
            cell._cost_lb.configure(text=f"费{ci.cost}",
                                    fg="#ff6b6b" if ci.cost != ci.card.cost else "#e8c35a",
                                    font=("Microsoft YaHei", max(SZ(11), 8)))
            # 新入手牌标识：只标最近一次渲染帧间新入手的卡（旧标已被替换清除）
            _nl = getattr(cell, "_new_lbl", None)
            _in_new = id(ci) in (getattr(self, "_hand_new_ids", None) or set())
            if _nl is not None:
                if ci.zone == "hand" and _in_new:
                    _nl.place(x=aw - SZ(22), y=SZ(1), width=SZ(22), height=SZ(16))
                else:
                    _nl.place_forget()
            for w in (cell, cell._photo_lbl):
                w.bind("<Button-1>", lambda e, idx=i: self._hand_clicked(idx))
                w.bind("<Button-3>",
                       lambda e, idx=i: self._hand_right_clicked(idx, e.x_root, e.y_root))
            cell.configure(highlightbackground=(
                "#e8c35a" if (i in self._selecting_hand or i == self._main_sel_hand)
                else "#3a4152"))

    # ------------------------------------------------------------------ pending flow
    def _process_pending(self):
        try:
            pending = self.pending_q.get_nowait()
            if getattr(self, "_redraw_requested", False):
                self._redraw_requested = False
                self._redraw()
            self._render_pending(pending)
        except queue.Empty:
            pass
        except Exception as _e:
            # 弹窗渲染异常绝不能杀死本循环：打印 traceback 并继续调度，
            # 否则后续所有 pending（含网络请求弹窗）永不处理 -> 联机/本地卡死
            try:
                import traceback as _tb
                _tb.print_exc()
                print(f"[pending] 渲染弹窗异常: {_e}", flush=True)
            except Exception:
                pass
        self.root.after(60, self._process_pending)

    def _render_pending(self, pending: dict):
        self._selecting_hand = {}
        self._main_sel_hand = None
        self._move_from = None
        self._clear_slot_highlight()
        self._clear_actions()
        p = pending
        t = p["type"]
        if t == "mulligan":
            self._pending_data = p
            who = "我方为先手（先出牌）" if p.get("is_first") else "我方为后手"
            self._show_hand_pick_dialog(f"置换：点击要换掉的手牌（可多选）\n{who}",
                                        p["cards"],
                                        multi=True, allow_none=True, confirm_text="确认置换",
                                        cancel_text="不置换")
        elif t == "clock":
            self._pending_data = p
            self._show_hand_pick_dialog(
                f"时钟阶段（时钟 {p['clock_count']}/7）：选择 1 张手牌放入时钟并抽 2 张",
                p["cards"], multi=False, allow_none=True, confirm_text="放入时钟",
                cancel_text="跳过")
        elif t == "main":
            # 玩家正在交互（已选手牌/移动模式/点出能力按钮）时，队列里新到
            # 的 main 弹窗（如联机 snap 刷新重投）直接丢弃——渲染会清空选中
            # 与能力按钮、打断玩家操作；本次操作完成后再由引擎重建最新面板
            if ((self._main_sel_hand is not None or self._move_from is not None)
                    and self._pending_data is not None
                    and self._pending_data.get("type") == "main"):
                return
            self.hint.configure(text="主要阶段：点手牌出牌 / 点己方角色换位或使用能力 / 结束主阶段")
            self._pending_data = p
            self._buttons([("结束主阶段", "primary", lambda: self._deliver({"action": "end"}))])
            self._main_hand = p["hand"]
            self._main_acts = {}
            for a in p.get("acts", []):
                self._main_acts.setdefault(a["pos"], []).append(a)
        elif t == "climax":
            self._pending_data = p
            self._show_hand_pick_dialog("高潮阶段：选择 1 张高潮放入高潮区（或跳过）",
                                        p["cards"], multi=False, allow_none=True,
                                        confirm_text="放入高潮区", cancel_text="跳过",
                                        only_climax=True,
                                        disabled_ids=p.get("disabled_ids"))
        elif t == "attack":
            self.hint.configure(text="攻击阶段：点前排角色攻击（只能攻击正对位，无对位则直接攻击）")
            self._pending_data = p
            self._attackers = p["attackers"]
            self._buttons([("结束攻击", None, lambda: self._deliver(None))])
        elif t == "counter":
            self._pending_data = p
            self._show_counter_dialog(p)
        elif t == "encore":
            self._pending_data = p
            if self.auto_pick:
                self._deliver(False)   # automated tests decline encore
                return
            self._show_encore_dialog(p)
        elif t == "notice":
            self._pending_data = p
            if self.auto_pick:
                self._deliver(True)   # automated tests auto-ack
                return
            self._show_notice_dialog(p.get("title") or "提示", p.get("message") or "")
        elif t == "yesno":
            self._pending_data = p
            if self.auto_pick:
                self._deliver(True)   # automated tests auto-accept prompts
                return
            self._show_yesno_dialog(p["prompt"], cards=p.get("cards") or [],
                                    card_label=p.get("card_label") or "")
        elif t == "choose":
            self._pending_data = p
            self._show_card_dialog(p["prompt"], p["cards"], p["min"], p["max"],
                                   allow_none=(p["min"] == 0))
        elif t == "confirm_flipped":
            self._pending_data = p
            self._show_confirm_flipped(p)
        elif t == "reveal":
            self._pending_data = p
            self._show_reveal_dialog(p)
        elif t == "reorder":
            self._pending_data = p
            self._show_reorder_dialog(p)
        elif t == "choose_number":
            self._pending_data = p
            self._show_choose_number_dialog(p)
        elif t == "option":
            self._pending_data = p
            self._show_option_dialog(p["prompt"], p["options"])
        elif t == "seqorder":
            self._pending_data = p
            self._show_seq_order_dialog(p)
        elif t == "encore_order":
            self._pending_data = p
            self._show_encore_order_dialog(p)
        elif t == "damage":
            self._pending_data = p
            self._show_damage_dialog(p)
        elif t == "exchange":
            self._pending_data = p
            self._show_exchange_dialog(p)
        elif t == "openpos":
            self._pending_data = p
            self._show_open_pos_dialog(p)
        elif t == "pospick":
            # [R819] 位置选择：**直接点击场上枞位**（取代原 `openpos` 弹窗）
            self._pending_data = p
            self._render_pos_pick(p)
        elif t == "levelup":
            self._pending_data = p
            self._show_card_dialog(
                f"升级：选择 1 张进等级区（决定颜色）",
                p["cards"], 1, 1, allow_none=False, single=True,
                extra_title=f"升级后时计区剩余 {len(p.get('remaining', []))} 张（参考）",
                extra_infos=p.get("remaining", []))

    def _render_level_card(self):
        p = self._pending_data
        c = p["cards"][self._level_idx]
        self.hint.configure(text=f"升级！选择进等级区的卡（决定颜色）：{c['name']}（{c['color']}色）")

    def _level_n(self, d):
        p = self._pending_data
        self._level_idx = (self._level_idx + d) % len(p["cards"])
        self._render_level_card()

    def _show_encore_dialog(self, p: dict):
        """再演确认弹窗：显示角色卡图 + 库存，点「再演（3费）」或「不演」。"""
        card = p.get("card") or {}
        stock = p.get("stock", 0)
        win = self._popup("再演")
        frame = tk.Frame(win, bg="#1a1d24", padx=20, pady=14)
        frame.pack(fill="both", expand=True)
        photo = self._photo(card.get("id", ""), 140)
        if photo:
            lbl = tk.Label(frame, image=photo, bg="#1a1d24")
            lbl.image = photo
            self._keep(photo)
        else:
            lbl = tk.Label(frame, text=card.get("name", "")[:6], bg="#1a1d24",
                           fg="#e8e8ea", width=18, height=10)
        lbl.pack()
        tk.Label(frame, text=card.get("name", ""), bg="#1a1d24", fg="#e8c35a",
                 font=("Microsoft YaHei", max(SZ(12), 6), "bold")).pack(pady=(6, 2))
        tk.Label(frame, text=f"库存：{stock}  ——  支付 3 费以横置状态回到舞台？",
                 bg="#1a1d24", fg="#9aa0ad", font=("Microsoft YaHei", max(SZ(11), 7))).pack(pady=(0, 10))
        btns = tk.Frame(frame, bg="#1a1d24")
        btns.pack()
        tk.Button(btns, text="再演（3费）", command=lambda: self._finish_dialog(win, True),
                  bg="#e8c35a", fg="#1a1d24", bd=0, padx=24, pady=6,
                  font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(side="left", padx=8)
        tk.Button(btns, text="不演", command=lambda: self._finish_dialog(win, False),
                  bg="#39415a", fg="#e8e8ea", bd=0, padx=24, pady=6,
                  font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left", padx=8)
        win.protocol("WM_DELETE_WINDOW", lambda: self._finish_dialog(win, False))
        win.bind("<Escape>", lambda e: self._finish_dialog(win, False))
        self._show_popup(win)

    def _show_notice_dialog(self, title: str, message: str):
        """説明専用のモーダル弹窗（OK のみ）：退場理由などの通知。"""
        if self.auto_pick:
            self._deliver(True)
            return
        win = self._popup(title or "提示")
        frame = tk.Frame(win, bg="#1a1d24", padx=24, pady=18)
        frame.pack(fill="both", expand=True)
        tk.Label(frame, text=message, bg="#1a1d24", fg="#e8e8ea",
                 font=("Microsoft YaHei", max(SZ(11), 7)), wraplength=460,
                 justify="center").pack(pady=(0, 16))
        btns = tk.Frame(frame, bg="#1a1d24")
        btns.pack()

        def ok():
            win.destroy()
            self._deliver(True)

        win.protocol("WM_DELETE_WINDOW", ok)
        tk.Button(btns, text="知道了", command=ok, bg="#e8c35a", fg="#1a1d24", bd=0,
                  padx=28, pady=6,
                  font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(side="left", padx=8)
        win.bind("<Return>", lambda e: ok())
        win.bind("<Escape>", lambda e: ok())
        self._show_popup(win)

    def _show_yesno_dialog(self, prompt: str, title: str = "确认",
                           yes_text: str = "是", no_text: str = "否",
                           yes_value: Any = True, no_value: Any = False,
                           cards: list = None, card_label: str = ""):
        """Modal yes/no confirmation as a popup window."""
        if self.auto_pick:
            self._deliver(yes_value)
            return
        win = self._popup((self._pending_data or {}).get("src_title") or title)
        # 非模态：弹窗期间仍可点击主界面查看其他区域（时计区/休息区等）
        frame = tk.Frame(win, bg="#1a1d24", padx=24, pady=18)
        frame.pack(fill="both", expand=True)
        # 【来源 · 触发词】首行作金色强调，正文（是否执行等）置灰正文
        _p = str(prompt)
        _emph = None
        if _p.startswith("【"):
            _i = _p.find("\n")
            if _i > 0:
                _emph, _p = _p[:_i], _p[_i + 1:]
            else:
                _emph, _p = _p, ""
        if _emph:
            tk.Label(frame, text=_emph, bg="#1a1d24", fg="#e8c35a",
                     font=("Microsoft YaHei", max(SZ(13), 7), "bold"),
                     wraplength=720, justify="center").pack(pady=(0, 12))
        # [UI-TRIG-1] 触发效果询问：展示「触发检查翻出的卡 + 发动效果的来源卡」卡图，
        # 否则玩家只看到一行文字，不知道这次触发的是什么卡（对方触发也一并展示）。
        if cards:
            if card_label:
                tk.Label(frame, text=card_label, bg="#1a1d24", fg="#66d9e8",
                         font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(pady=(0, 3))
            row = tk.Frame(frame, bg="#1a1d24")
            row.pack(pady=(0, 12))
            for info in cards:
                cell = tk.Frame(row, bg="#2d3342", bd=1, relief="groove")
                cell.pack(side="left", padx=4)
                photo = self._photo(info["id"], 124)
                if photo:
                    lbl = tk.Label(cell, image=photo, bg="#2d3342")
                    cell.image = photo
                    self._keep(photo)
                else:
                    lbl = tk.Label(cell, text=info["name"][:8], bg="#2d3342",
                                   fg="#e8e8ea", width=15, height=9)
                lbl.pack()
                _nf, _ns, _nsh = self._fit_name_font(info["name"], 124)
                tk.Label(cell, text=_nsh or info["name"], bg="#2d3342", fg="#9aa0ad",
                         font=(_nf, _ns)).pack()
                for w in (cell, lbl):
                    w.bind("<Button-3>",
                           lambda e, cid=info["id"], nm=info["name"]:
                           self._show_card_detail_by(cid, nm,
                                                     return_to=(e.x_root, e.y_root)))
        if _p:
            tk.Label(frame, text=_p, bg="#1a1d24", fg="#e8e8ea",
                     font=("Microsoft YaHei", max(SZ(11), 6)), wraplength=700,
                     justify="center").pack(pady=(0, 16))
        btns = tk.Frame(frame, bg="#1a1d24")
        btns.pack()

        def yes():
            win.destroy()
            self._deliver(yes_value)

        def no():
            win.destroy()
            self._deliver(no_value)

        # closing via the window's X button = answering "no" (never deadlock)
        win.protocol("WM_DELETE_WINDOW", no)

        tk.Button(btns, text=yes_text, command=yes, bg="#e8c35a", fg="#1a1d24", bd=0,
                  padx=28, pady=6, font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(side="left", padx=8)
        tk.Button(btns, text=no_text, command=no, bg="#39415a", fg="#e8e8ea", bd=0,
                  padx=28, pady=6, font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left", padx=8)
        # allow Enter=yes, Esc=no
        win.bind("<Return>", lambda e: yes())
        win.bind("<Escape>", lambda e: no())
        self._show_popup(win)

    def _show_option_dialog(self, prompt: str, options: list):
        """Modal option chooser as a popup window. Options are stacked top to
        bottom; clicking one highlights it (not yet confirmed) so the player can
        go back to the list, then confirm the highlighted choice."""
        if self.auto_pick:
            self._deliver(0)
            return
        win = self._popup((self._pending_data or {}).get("src_title") or "选择")
        # 非模态：弹窗期间仍可点击主界面查看其他区域（时计区/休息区等）
        frame = tk.Frame(win, bg="#1a1d24", padx=24, pady=18)
        frame.pack(fill="both", expand=True)
        tk.Label(frame, text=prompt, bg="#1a1d24", fg="#e8e8ea",
                 font=("Microsoft YaHei", max(SZ(11), 6)), wraplength=620, justify="center").pack(pady=(0, 16))
        list_box = tk.Frame(frame, bg="#1a1d24")
        list_box.pack(fill="both", expand=True)
        sel = {"idx": None}
        opt_btns = []

        def wrap_option(o, width=30):
            """长选项（效果文本）按行断行，避免单行按钮把弹窗撑得过宽。"""
            s = str(o)
            if len(s) <= width:
                return s
            out = []
            while len(s) > width:
                cut = width
                out.append(s[:cut])
                s = s[cut:]
            out.append(s)
            return "\n".join(out)

        def paint():
            for i, b in enumerate(opt_btns):
                if i == sel["idx"]:
                    b.configure(bg="#e8c35a", fg="#1a1d24",
                                font=("Microsoft YaHei", max(SZ(11), 6), "bold"))
                else:
                    b.configure(bg="#39415a", fg="#e8e8ea",
                                font=("Microsoft YaHei", max(SZ(11), 6)))

        def click(i):
            sel["idx"] = i
            paint()

        def confirm():
            if sel["idx"] is None:
                win.bell()
                return
            win.destroy()
            self._deliver(sel["idx"])

        def back():
            # return to the list without confirming
            sel["idx"] = None
            paint()

        def pick_first():
            win.destroy()
            self._deliver(0)

        def cancel_all():
            # 取消整个选择（如事件 MultipleChoiceQuestion：事件返回手牌）
            win.destroy()
            self._deliver(-1)

        for i, o in enumerate(options):
            b = tk.Button(list_box, text=wrap_option(o), command=lambda i=i: click(i),
                          bg="#39415a", fg="#e8e8ea", bd=0, padx=20, pady=7,
                          font=("Microsoft YaHei", max(SZ(11), 6)), anchor="w", justify="left")
            b.pack(side="top", fill="x", padx=6, pady=4)
            opt_btns.append(b)
        btns = tk.Frame(frame, bg="#1a1d24")
        btns.pack(pady=(14, 0))
        allow_cancel = bool((self._pending_data or {}).get("allow_cancel", True))
        tk.Button(btns, text="确认", command=confirm, bg="#e8c35a", fg="#1a1d24", bd=0,
                  padx=28, pady=6, font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(side="left", padx=8)
        if allow_cancel:
            tk.Button(btns, text="取消", command=cancel_all, bg="#39415a", fg="#e8e8ea", bd=0,
                      padx=28, pady=6, font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left", padx=8)
            tk.Button(btns, text="返回", command=back, bg="#39415a", fg="#e8e8ea", bd=0,
                      padx=28, pady=6, font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left", padx=8)
        # closing via X = picking the first option (never deadlock)
        win.protocol("WM_DELETE_WINDOW", lambda: pick_first())
        win.bind("<Escape>", lambda e: back())
        self._show_popup(win)

    def _show_encore_order_dialog(self, p: dict):
        """处理队列（同时触发的自效果/再演）自选顺序：每个待处理事件以卡图
        展示。同一角色多个效果时，卡图下直接写「能力N」（引擎 label 已按
        卡面能力顺序编号）。点击卡图 = 选中（黄框标识），可再点取消；
        点「确认」后才执行所选（其余按默认顺序）；也可直接「全部按默认顺序」。"""
        if self.auto_pick:
            self._deliver(len(p["events"]))
            return
        events = p.get("events") or []
        win = self._popup(p.get("src_title") or "处理队列：选择处理顺序")
        frame = tk.Frame(win, bg="#1a1d24", padx=16, pady=12)
        frame.pack(fill="both", expand=True)
        hint_lbl = tk.Label(frame, text="", bg="#1a1d24", fg="#e8e8ea",
                            font=("Microsoft YaHei", max(SZ(11), 6)), wraplength=560)
        hint_lbl.pack(pady=(0, 8))
        grid = tk.Frame(frame, bg="#1a1d24")
        grid.pack()
        st = {"sel": None}
        cells = []

        def paint():
            if st["sel"] is None:
                hint_lbl.configure(text="处理队列：点击卡图选中要先处理的（黄框），再按确认执行；\n卡图下蓝字为该卡枠位（同名卡据此区分），同一角色的多个效果按卡面顺序标为 能力1/能力2…（右键可查看卡牌）")
            else:
                hint_lbl.configure(text=f"已选 {events[st['sel']].get('name', '')}（{events[st['sel']].get('label', '')}）：确认后先执行它，其余按默认顺序")
            for i, cell in enumerate(cells):
                on = (st["sel"] == i)
                cell.configure(highlightbackground="#e8c35a" if on else "#3a4152",
                               highlightthickness=3 if on else 2)
            confirm_btn.configure(state="normal" if st["sel"] is not None else "disabled")

        for i, ev in enumerate(events):
            cell = tk.Frame(grid, bg="#2d3342", bd=1, relief="groove", padx=6, pady=6,
                            highlightthickness=2, highlightbackground="#3a4152")
            cell.grid(row=0, column=i, padx=5, pady=4, sticky="n")
            photo = self._photo(ev.get("id", ""), 104)
            if photo:
                lbl = tk.Label(cell, image=photo, bg="#2d3342", cursor="hand2")
                cell.image = photo
                self._keep(photo)
            else:
                lbl = tk.Label(cell, text=ev.get("name", "?")[:6], bg="#2d3342",
                               fg="#e8e8ea", width=14, height=8, cursor="hand2")
            lbl.pack()
            nm = ev.get("name", "")
            tag = ev.get("label", "")
            slot = ev.get("slot", "")
            if slot:
                # 枠位行：同名卡同时触发时用于区分是哪一张（前列中央/后列左…）
                tk.Label(cell, text=slot, bg="#2d3342", fg="#7fb4e8",
                         font=("Microsoft YaHei", max(SZ(9), 5), "bold")).pack()
            # 同一角色多条 pending 时卡图下直接写「能力N」；不同卡则以卡名区分
            desc = tag or nm
            _df, _ds, _dsh = self._fit_name_font(desc, 104)
            tk.Label(cell, text=_dsh or desc, bg="#2d3342",
                     fg="#e8c35a" if tag else "#9aa0ad",
                     font=(_df, _ds, "bold") if tag else (_df, _ds),
                     justify="center").pack()
            if tag and nm:
                _nf2, _ns2, _nsh2 = self._fit_name_font(nm, 104)
                tk.Label(cell, text=_nsh2 or nm, bg="#2d3342", fg="#5a6072",
                         font=(_nf2, _ns2), justify="center").pack()
            for w in (cell, lbl):
                w.bind("<Button-1>", lambda e, idx=i: (st.__setitem__("sel", None if st["sel"] == idx else idx), paint()))
                w.bind("<Button-3>", lambda e, cid=ev.get("id", ""),
                       nm2=nm: self._show_card_detail_by(cid, nm2,
                                                         return_to=(e.x_root, e.y_root)))
            cells.append(cell)

        def confirm():
            win.destroy()
            self._deliver(st["sel"] if st["sel"] is not None else len(events))

        btns = tk.Frame(frame, bg="#1a1d24")
        btns.pack(pady=(12, 0))
        confirm_btn = tk.Button(btns, text="确认（先处理所选）", command=confirm,
                                bg="#e8c35a", fg="#1a1d24", bd=0, padx=24, pady=6,
                                font=("Microsoft YaHei", max(SZ(11), 6), "bold"))
        confirm_btn.pack(side="left", padx=8)
        tk.Button(btns, text="全部按默认顺序",
                  command=lambda: self._finish_dialog(win, len(events)),
                  bg="#39415a", fg="#e8e8ea", bd=0, padx=24, pady=6,
                  font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left", padx=8)
        win.protocol("WM_DELETE_WINDOW", lambda: self._finish_dialog(win, len(events)))
        win.bind("<Escape>", lambda e: self._finish_dialog(win, len(events)))
        paint()
        self._show_popup(win)

    def _show_damage_dialog(self, p: dict):
        """伤害序列确认窗口：标题写伤害序列，内容含伤害数、伤害来源
        （名称+攻击/自·起效果）与结果信息，翻牌以卡图展示。"""
        if self.auto_pick:
            self._deliver([0])
            return
        info = p.get("info") or {}
        seq = info.get("seq")
        title_txt = f"伤害序列 #{seq}" if seq else "伤害序列"
        win = self._popup(title_txt)
        frame = tk.Frame(win, bg="#1a1d24", padx=16, pady=12)
        frame.pack(fill="both", expand=True)
        cards = info.get("cards") or []
        seq = info.get("seq")
        head = tk.Frame(frame, bg="#1a1d24")
        head.pack(pady=(0, 2))
        tk.Label(head, text="伤害序列", bg="#1a1d24", fg="#ffffff",
                 font=("Microsoft YaHei", max(SZ(13), 6), "bold")).pack(side="left")
        if seq:
            tk.Label(head, text=f" #{seq}", bg="#1a1d24", fg="#e8c35a",
                     font=("Microsoft YaHei", max(SZ(13), 6), "bold")).pack(side="left")
        tk.Label(head, text=f"：{info.get('victim_name', '')} 受到 ", bg="#1a1d24",
                 fg="#ffffff", font=("Microsoft YaHei", max(SZ(12), 6))).pack(side="left")
        tk.Label(head, text=str(info.get("n", 0)), bg="#1a1d24", fg="#ff8c42",
                 font=("Microsoft YaHei", max(SZ(14), 6), "bold")).pack(side="left")
        tk.Label(head, text=" 点伤害", bg="#1a1d24", fg="#ffffff",
                 font=("Microsoft YaHei", max(SZ(12), 6))).pack(side="left")
        src = tk.Frame(frame, bg="#1a1d24")
        src.pack(pady=(0, 8))
        tk.Label(src, text="来源：", bg="#1a1d24", fg="#9aa0ad",
                 font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left")
        tk.Label(src, text=info.get("source_name", "？"), bg="#1a1d24", fg="#e8c35a",
                 font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(side="left")
        tk.Label(src, text=f"（{info.get('source_kind', '攻击')}）", bg="#1a1d24",
                 fg="#7fb3e8", font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left")
        grid = tk.Frame(frame, bg="#1a1d24")
        grid.pack()
        for i, card in enumerate(cards):
            cid = getattr(card, "card_id", "")
            nm = getattr(card, "name", "")
            cell = tk.Frame(grid, bg="#2d3342", bd=1, relief="groove")
            cell.grid(row=0, column=i, padx=4, pady=4, sticky="n")
            photo = self._photo(cid, 110)
            if photo:
                lbl = tk.Label(cell, image=photo, bg="#2d3342")
                cell.image = photo
                self._keep(photo)
            else:
                lbl = tk.Label(cell, text=nm[:6], bg="#2d3342", fg="#e8e8ea",
                               width=14, height=9)
            lbl.pack()
            _nf3, _ns3, _nsh3 = self._fit_name_font(nm, 110)
            tk.Label(cell, text=_nsh3 or nm, bg="#2d3342", fg="#9aa0ad",
                     font=(_nf3, _ns3)).pack()
            for w in (cell, lbl):
                w.bind("<Button-3>", lambda e, cid=cid, nm=nm: self._show_card_detail_by(
                                   cid, nm, return_to=(e.x_root, e.y_root)))
        if info.get("canceled"):
            result_txt = "结果：翻到高潮 —— 伤害取消！"
            result_color = "#66d9e8"
        else:
            result_txt = "结果：翻牌进入时计区"
            if info.get("level_up"):
                result_txt += "（升级！）"
            result_color = "#e8c35a"
        tk.Label(frame, text=result_txt, bg="#1a1d24", fg=result_color,
                 font=("Microsoft YaHei", max(SZ(11), 6))).pack(pady=(8, 0))
        tk.Button(frame, text="确认", command=lambda: self._finish_dialog(win, [0]),
                  bg="#e8c35a", fg="#1a1d24", bd=0, padx=28, pady=6,
                  font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(pady=10)
        win.protocol("WM_DELETE_WINDOW", lambda: self._finish_dialog(win, [0]))
        win.bind("<Escape>", lambda e: self._finish_dialog(win, [0]))
        self._show_popup(win)

    def _show_exchange_dialog(self, p: dict):
        """风潮交换（维克托等）：两排候选（卡组检视出的 / 手牌的），点选后
        确认交换；无可交换时点「结束」跳过。"""
        if self.auto_pick:
            self._deliver({"deck": [], "hand": []})
            return
        deck = p.get("deck") or []
        hand = p.get("hand") or []
        sel = {"deck": set(), "hand": set()}
        win = self._popup(p.get("src_title") or "风潮交换")
        frame = tk.Frame(win, bg="#1a1d24", padx=16, pady=12)
        frame.pack(fill="both", expand=True)
        tk.Label(frame, text="风潮交换：选择卡组与手牌中要互换位置的风高潮\n（各自可选至多 1 张；无可交换时点「结束」）",
                 bg="#1a1d24", fg="#e8e8ea", font=("Microsoft YaHei", max(SZ(11), 7)),
                 justify="center").pack(pady=(0, 8))

        def _row(label_txt, items, key):
            box = tk.Frame(frame, bg="#242936", bd=1, relief="groove", padx=8, pady=6)
            box.pack(fill="x", pady=3)
            tk.Label(box, text=label_txt, bg="#242936", fg="#e8c35a",
                     font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(anchor="w")
            row = tk.Frame(box, bg="#242936")
            row.pack(fill="x")
            if not items:
                tk.Label(row, text="（无可选）", bg="#242936", fg="#5a6072",
                         font=("Microsoft YaHei", max(SZ(11), 7))).pack(pady=4)
                return
            for i, info in enumerate(items):
                cell = tk.Frame(row, bg="#2d3342", bd=1, relief="groove",
                                highlightthickness=2, highlightbackground="#3a4152")
                cell.pack(side="left", padx=4, pady=2)
                ph = self._photo(info["id"], 92)
                if ph:
                    lbl = tk.Label(cell, image=ph, bg="#2d3342", cursor="hand2")
                    cell.image = ph
                    self._keep(ph)
                else:
                    lbl = tk.Label(cell, text=info["name"][:6], bg="#2d3342",
                                   fg="#e8e8ea", width=12, height=7, cursor="hand2")
                lbl.pack()
                tk.Label(cell, text=info["name"][:8], bg="#2d3342", fg="#9aa0ad",
                         font=("Microsoft YaHei", max(SZ(8), 6))).pack()

                def paint():
                    on = i in sel[key]
                    cell.configure(highlightbackground="#e8c35a" if on else "#3a4152")

                def click(_e=None):
                    sel[key] = {i}   # 每侧单选
                    paint()

                for w in (cell, lbl):
                    w.bind("<Button-1>", click)
                    w.bind("<Button-3>", lambda e, cid=info["id"],
                           nm=info["name"]: self._show_card_detail_by(cid, nm,
                                                                      return_to=(e.x_root, e.y_root)))

        _row("卡组检视出的风高潮：", deck, "deck")
        _row("手牌中的风高潮：", hand, "hand")
        btns = tk.Frame(frame, bg="#1a1d24")
        btns.pack(pady=(10, 0))

        def confirm():
            r = {"deck": list(sel["deck"]), "hand": list(sel["hand"])}
            if not r["deck"] and not r["hand"]:
                win.bell()
                return
            win.destroy()
            self._deliver(r)

        tk.Button(btns, text="确认交换", command=confirm, bg="#e8c35a", fg="#1a1d24",
                  bd=0, padx=26, pady=6, font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(side="left", padx=8)
        tk.Button(btns, text="结束", command=lambda: self._finish_dialog(win, None),
                  bg="#39415a", fg="#e8e8ea", bd=0, padx=26, pady=6,
                  font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left", padx=8)
        win.protocol("WM_DELETE_WINDOW", lambda: self._finish_dialog(win, None))
        win.bind("<Escape>", lambda e: self._finish_dialog(win, None))
        self._show_popup(win)

    def _show_confirm_flipped(self, p: dict):
        """Modal popup showing the trigger-check reveal; the player confirms to
        continue the attack flow (used when the revealed card has no trigger icon
        interaction). Any open reveal popup closes here -- only the confirm
        window stays."""
        # only the confirm window remains: close any earlier reveal popup
        for w in list(getattr(self, "_display_windows", [])):
            try:
                if w.winfo_exists():
                    w.destroy()
            except Exception:
                pass
        self._display_windows = []
        if self.auto_pick:
            self._deliver([0])
            return
        win = self._popup((self._pending_data or {}).get("src_title") or "触发检查")
        # 非模态：弹窗期间仍可点击主界面查看其他区域（时计区/休息区等）
        frame = tk.Frame(win, bg="#1a1d24", padx=16, pady=12)
        frame.pack(fill="both", expand=True)
        tk.Label(frame, text=p["title"], bg="#1a1d24", fg="#ffffff",
                 font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(pady=(0, 8))
        grid = tk.Frame(frame, bg="#1a1d24")
        grid.pack()
        for i, info in enumerate(p["cards"]):
            cell = tk.Frame(grid, bg="#2d3342", bd=1, relief="groove")
            cell.grid(row=0, column=i, padx=4, pady=4, sticky="n")
            photo = self._photo(info["id"], 124)
            if photo:
                lbl = tk.Label(cell, image=photo, bg="#2d3342")
                cell.image = photo
                self._keep(photo)
            else:
                lbl = tk.Label(cell, text=info["name"][:8], bg="#2d3342", fg="#e8e8ea",
                               width=15, height=9)
            lbl.pack()
            _nf6, _ns6, _nsh6 = self._fit_name_font(info["name"], 124)
            tk.Label(cell, text=_nsh6 or info["name"], bg="#2d3342", fg="#9aa0ad",
                     font=(_nf6, _ns6)).pack()
            for w in (cell, lbl):
                w.bind("<Button-3>",
                       lambda e, cid=info["id"], nm=info["name"]: self._show_card_detail_by(
                           cid, nm, return_to=(e.x_root, e.y_root)))
        tk.Button(frame, text="确认", command=lambda: (win.destroy(), self._deliver([0])),
                  bg="#e8c35a", fg="#1a1d24", bd=0, padx=28, pady=6,
                  font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(pady=10)
        win.protocol("WM_DELETE_WINDOW", lambda: (win.destroy(), self._deliver([0])))
        self._show_popup(win)

    def _show_card_detail_by(self, card_id: str, name: str, return_to=None):
        """Show card detail popup for a card not backed by a CardInstance.
        return_to=(x, y)：详情关闭后鼠标移回该全局坐标（如来源卡图中心）。"""
        from ws_client import _cards
        card = _cards.get(card_id)
        if card is not None:
            from ws.game import CardInstance
            me = getattr(self, "_last_me", None)
            ci = CardInstance(card, me if me is not None else None)
            self._show_card_detail(ci, return_to=return_to)

    def _show_reveal_dialog(self, p: dict):
        """Interactive reveal: the player flips deck cards one at a time (翻开),
        up to `max`; 结束 stops and confirms how many were revealed."""
        if self.auto_pick:
            self._deliver(p["max"])
            return
        win = self._popup((self._pending_data or {}).get("src_title") or "检视卡组")
        # 非模态：弹窗期间仍可点击主界面查看其他区域（时计区/休息区等）
        frame = tk.Frame(win, bg="#1a1d24", padx=16, pady=12)
        frame.pack(fill="both", expand=True)
        st = {"n": 0}
        title_lbl = tk.Label(frame, text="", bg="#1a1d24", fg="#ffffff",
                             font=("Microsoft YaHei", max(SZ(11), 6), "bold"), wraplength=460)
        title_lbl.pack(pady=(0, 8))
        grid = tk.Frame(frame, bg="#1a1d24")
        grid.pack()
        infos = p["cards"]
        mx = p["max"]

        def paint():
            for w in grid.winfo_children():
                w.destroy()
            title_lbl.configure(text=f"{p['prompt']}（已翻 {st['n']} / 最多 {mx} 张）")
            for i in range(st["n"]):
                info = infos[i]
                cell = tk.Frame(grid, bg="#2d3342", bd=1, relief="groove")
                cell.grid(row=0, column=i, padx=4, pady=4, sticky="n")
                photo = self._photo(info["id"], 114)
                if photo:
                    lbl = tk.Label(cell, image=photo, bg="#2d3342")
                    cell.image = photo
                    self._keep(photo)
                else:
                    lbl = tk.Label(cell, text=info["name"][:8], bg="#2d3342",
                                   fg="#e8e8ea", width=14, height=8)
                lbl.pack()
                _nf4, _ns4, _nsh4 = self._fit_name_font(info["name"], 114)
                tk.Label(cell, text=_nsh4 or info["name"], bg="#2d3342", fg="#9aa0ad",
                         font=(_nf4, _ns4)).pack()
                for w in (cell, lbl):
                    w.bind("<Button-3>",
                           lambda e, info=info: self._show_card_detail_by(
                               info["id"], info["name"], return_to=(e.x_root, e.y_root)))
            btns.pack_forget()
            btns.pack(pady=10)

        btns = tk.Frame(frame, bg="#1a1d24")

        def flip():
            if st["n"] < mx:
                st["n"] += 1
                paint()

        def stop():
            win.destroy()
            self._deliver(st["n"])

        tk.Button(btns, text="翻开", command=flip, bg="#e8c35a", fg="#1a1d24", bd=0,
                  padx=26, pady=6, font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(side="left", padx=8)
        tk.Button(btns, text="结束", command=stop, bg="#39415a", fg="#e8e8ea", bd=0,
                  padx=26, pady=6, font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left", padx=8)
        paint()
        win.protocol("WM_DELETE_WINDOW", stop)
        self._show_popup(win)

    def _show_reorder_dialog(self, p: dict):
        """Reorder the revealed cards on top of the deck: click cards in the
        new top-to-bottom order, then confirm."""
        if self.auto_pick:
            self._deliver(list(range(len(p["cards"]))))
            return
        win = self._popup((self._pending_data or {}).get("src_title") or "重排卡组顶")
        frame = tk.Frame(win, bg="#1a1d24", padx=16, pady=12)
        frame.pack(fill="both", expand=True)
        st = {"order": []}
        infos = p["cards"]
        title_lbl = tk.Label(frame, text="", bg="#1a1d24", fg="#ffffff",
                             font=("Microsoft YaHei", max(SZ(11), 6), "bold"), wraplength=520)
        title_lbl.pack(pady=(0, 8))
        grid = tk.Frame(frame, bg="#1a1d24")
        grid.pack()
        cells = []

        def paint():
            for w in grid.winfo_children():
                w.destroy()
            title_lbl.configure(
                text=f"按点击顺序放回卡组顶（已选 {len(st['order'])}/{len(infos)}，先点=卡组顶）")
            for i, info in enumerate(infos):
                cell = tk.Frame(grid, bg="#2d3342", bd=1, relief="groove",
                                highlightthickness=2, highlightbackground="#3a4152")
                cell.grid(row=0, column=i, padx=4, pady=4, sticky="n")
                photo = self._photo(info["id"], 112)
                if photo:
                    lbl = tk.Label(cell, image=photo, bg="#2d3342")
                    cell.image = photo
                    self._keep(photo)
                else:
                    lbl = tk.Label(cell, text=info["name"][:8], bg="#2d3342",
                                   fg="#e8e8ea", width=14, height=8)
                lbl.pack()
                _nf5, _ns5, _nsh5 = self._fit_name_font(info["name"], 112)
                tk.Label(cell, text=_nsh5 or info["name"], bg="#2d3342", fg="#9aa0ad",
                         font=(_nf5, _ns5)).pack()
                if i in st["order"]:
                    cell.configure(highlightbackground="#e8c35a",
                                   highlightthickness=3)
                cells.append((cell, lbl, i))
                # 绑定点选必须在 cell 创建处（paint 每次重建 grid——旧绑定点随
                # destroy 消失，只绑一次会导致点选后不能再点取消）
                for w in (cell, lbl):
                    w.bind("<Button-1>", lambda e, i=i: click(i))
                    w.bind("<Button-3>",
                           lambda e, i=i: self._show_card_detail_by(infos[i]["id"], infos[i]["name"],
                                                                    return_to=(e.x_root, e.y_root)))

        def click(i):
            if i in st["order"]:
                st["order"].remove(i)   # click again to unselect
            elif len(st["order"]) < len(infos):
                st["order"].append(i)
            paint()

        paint()

        def done():
            win.destroy()
            self._deliver(st["order"])

        def original():
            win.destroy()
            self._deliver(list(range(len(infos))))

        paint()

        btns = tk.Frame(frame, bg="#1a1d24")
        btns.pack(pady=10)
        tk.Button(btns, text="确认", command=done, bg="#e8c35a", fg="#1a1d24", bd=0,
                  padx=26, pady=6, font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(side="left", padx=8)
        tk.Button(btns, text="原顺序", command=original, bg="#39415a", fg="#e8e8ea", bd=0,
                  padx=26, pady=6, font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left", padx=8)
        win.protocol("WM_DELETE_WINDOW", original)
        self._show_popup(win)

    def _show_seq_order_dialog(self, p: dict):
        """自选顺序弹窗（『次のNつの効果を好きな順番で1回ずつ行う』）：
        列出各选项，玩家按想执行的顺序依次点击（先点=先执行）；再点已选
        选项取消选择；全部选完后「确认顺序」交付顺序列表（列表弹窗不遮挡
        其他内容：标题/按钮固定，选项区超高时滚动）。"""
        titles = p.get("titles") or []
        n = p.get("n", len(titles))
        if n <= 1 or not titles:
            self._deliver(list(range(n)))
            return
        win = self._popup((p.get("src_title") or "选择执行顺序"))
        frame = tk.Frame(win, bg="#1a1d24", padx=16, pady=12)
        frame.pack(fill="both", expand=True)
        title_lbl = tk.Label(frame, text="", bg="#1a1d24", fg="#e8c35a",
                             font=("Microsoft YaHei", max(SZ(11), 6), "bold"),
                             wraplength=520)
        title_lbl.pack(pady=(0, 8))
        order: list = []
        cells = []
        # 选项区滚动（选项多时不遮挡标题/按钮）
        opt_canvas = tk.Canvas(frame, bg="#1a1d24", highlightthickness=0, height=min(60 + n * 46, 360))
        opt_vsb = ttk.Scrollbar(frame, orient="vertical", command=opt_canvas.yview)
        opt_canvas.configure(yscrollcommand=opt_vsb.set)
        opt_vsb.pack(side="right", fill="y")
        opt_canvas.pack(side="left", fill="both", expand=True)
        grid = tk.Frame(opt_canvas, bg="#1a1d24")
        win_id = opt_canvas.create_window((0, 0), window=grid, anchor="nw")
        grid.bind("<Configure>", lambda e: opt_canvas.configure(
            scrollregion=opt_canvas.bbox("all")))
        opt_canvas.bind("<Configure>", lambda e: opt_canvas.itemconfigure(
            win_id, width=e.width))

        def _wheel(e):
            try:
                opt_canvas.yview_scroll(-1 * (e.delta // 120), "units")
                return "break"
            except Exception:
                return None
        opt_canvas.bind("<MouseWheel>", _wheel, add="+")

        def paint():
            title_lbl.configure(
                text=f"按执行顺序点击选项（已选 {len(order)}/{n}，先点=先执行）")
            for i, (cell, lbl) in enumerate(cells):
                if i in order:
                    cell.configure(highlightbackground="#e8c35a",
                                   highlightthickness=2)
                    lbl.configure(text=f"{order.index(i) + 1}. {titles[i]}",
                                  fg="#e8c35a")
                else:
                    cell.configure(highlightbackground="#3a4152",
                                   highlightthickness=2)
                    lbl.configure(text=titles[i], fg="#e8e8ea")
            done_btn.configure(state="normal" if len(order) == n else "disabled")

        def click(i):
            if i in order:
                order.remove(i)
            elif len(order) < n:
                order.append(i)
            paint()

        for i, t in enumerate(titles):
            cell = tk.Frame(grid, bg="#2d3342", highlightthickness=2,
                            highlightbackground="#3a4152")
            cell.grid(row=i, column=0, padx=4, pady=3, sticky="ew")
            lbl = tk.Label(cell, text=t, bg="#2d3342", fg="#e8e8ea",
                           font=("Microsoft YaHei", max(SZ(11), 7)),
                           wraplength=520, justify="left", padx=8, pady=4)
            lbl.pack(fill="x")
            for w in (cell, lbl):
                w.bind("<Button-1>", lambda e, i=i: click(i))
            cells.append((cell, lbl))

        btns = tk.Frame(frame, bg="#1a1d24")
        btns.pack(pady=10)
        done_btn = tk.Button(btns, text="确认顺序",
                             command=lambda: (win.destroy(), self._deliver(list(order))),
                             bg="#e8c35a", fg="#1a1d24", bd=0, padx=26, pady=6,
                             font=("Microsoft YaHei", max(SZ(11), 6), "bold"))
        done_btn.pack(side="left", padx=8)
        tk.Button(btns, text="按默认顺序",
                  command=lambda: (win.destroy(), self._deliver(list(range(n)))),
                  bg="#39415a", fg="#e8e8ea", bd=0, padx=26, pady=6,
                  font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left", padx=8)

        def close():
            # 未选完的选项补默认顺序交付，避免流程卡死
            rest = [i for i in range(n) if i not in order]
            win.destroy()
            self._deliver(list(order) + rest)
        win.protocol("WM_DELETE_WINDOW", close)
        paint()
        self._show_popup(win)

    def _show_choose_number_dialog(self, p: dict):
        """Ask the player to pick a number in min..max（宣言数字弹窗：范围 ≤12 用
        按钮逐值选择，宽范围回退 Spinbox 输入）。"""
        mn = int(p.get("min", 0))
        mx = int(p.get("max", 0))
        if mx < mn:
            mx = mn
        if self.auto_pick:
            self._deliver(mn)
            return
        win = self._popup((self._pending_data or {}).get("src_title") or "宣言数字")
        frame = tk.Frame(win, bg="#1a1d24", padx=20, pady=14)
        frame.pack(fill="both", expand=True)
        prompt = (self._pending_data or {}).get("prompt") or f"选择一个数字（{mn} - {mx}）"
        tk.Label(frame, text=prompt, bg="#1a1d24", fg="#e8c35a",
                 font=("Microsoft YaHei", max(SZ(11), 6), "bold"),
                 wraplength=460, justify="center").pack(pady=(0, 12))
        btns = tk.Frame(frame, bg="#1a1d24")
        btns.pack()
        if mx - mn <= 12:
            for v in range(mn, mx + 1):
                tk.Button(btns, text=str(v), command=lambda v=v: (win.destroy(), self._deliver(v)),
                          bg="#39415a", fg="#e8e8ea", bd=0, padx=18, pady=7,
                          font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left", padx=5)
        else:
            # 宽范围（如 猜测对方手牌高潮张数 0..N）：Spinbox + 确定
            var = tk.StringVar(value=str(mn))
            tk.Spinbox(btns, from_=mn, to=mx, textvariable=var, width=8,
                       font=("Microsoft YaHei", max(SZ(11), 6)),
                       bg="#232834", fg="#e8e8ea", buttonbackground="#39415a",
                       justify="center").pack(side="left", padx=5)

            def _ok():
                try:
                    v = int(var.get())
                except ValueError:
                    v = mn
                win.destroy()
                self._deliver(max(mn, min(mx, v)))

            tk.Button(btns, text="确定", command=_ok, bg="#39415a", fg="#e8e8ea",
                      bd=0, padx=22, pady=7,
                      font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left", padx=5)
        win.protocol("WM_DELETE_WINDOW", lambda: (win.destroy(), self._deliver(mn)))
        self._show_popup(win)

    def _show_open_pos_dialog(self, p: dict):
        """Ask which open stage slot a dragged character moves to."""
        if self.auto_pick:
            self._deliver(p["positions"][0]["pos"])
            return
        win = self._popup((self._pending_data or {}).get("src_title") or "选择位置")
        # 非模态：弹窗期间仍可点击主界面查看其他区域（时计区/休息区等）
        frame = tk.Frame(win, bg="#1a1d24", padx=24, pady=18)
        frame.pack(fill="both", expand=True)
        tk.Label(frame, text=p["prompt"], bg="#1a1d24", fg="#e8c35a",
                 font=("Microsoft YaHei", max(SZ(11), 6), "bold"), wraplength=420,
                 justify="center").pack(pady=(0, 14))
        btns = tk.Frame(frame, bg="#1a1d24")
        btns.pack()
        for info in p["positions"]:
            tk.Button(btns, text=info["label"], command=lambda pos=info["pos"]: (
                win.destroy(), self._deliver(pos)),
                bg="#39415a", fg="#e8e8ea", bd=0, padx=24, pady=7,
                font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left", padx=8)
        win.protocol("WM_DELETE_WINDOW", lambda: (
            win.destroy(), self._deliver(p["positions"][0]["pos"])))
        self._show_popup(win)

    def _show_hand_pick_dialog(self, title: str, cards: list, multi: bool = False,
                               allow_none: bool = True, confirm_text: str = "确认",
                               cancel_text: str = "取消", only_climax: bool = False,
                               disabled_ids: set = None):
        """Centered modal dialog: click hand cards to select, then confirm.
        Delivers a list of indices ([] = none), or None on cancel.
        disabled_ids: 这些卡显示为置灰不可选（如颜色条件不满足的高潮卡）。"""
        if self.auto_pick:
            n = 1
            if disabled_ids:
                picks = [i for i, info in enumerate(cards)
                         if info.get("id") not in disabled_ids]
            else:
                picks = list(range(min(n, len(cards))))
            self._deliver(picks[:1] if picks else [])
            return
        win = self._popup((self._pending_data or {}).get("src_title") or title)
        # 非模态：弹窗期间仍可点击主界面查看其他区域（时计区/休息区等）
        frame = tk.Frame(win, bg="#1a1d24", padx=14, pady=12)
        frame.pack(fill="both", expand=True)
        st = (self._pending_data or {}).get("src_title") or ""
        if st:
            tk.Label(frame, text=st, bg="#1a1d24", fg="#ffffff",
                     font=("Microsoft YaHei", max(SZ(14), 6), "bold"), justify="center").pack(pady=(0, 4))
            tk.Label(frame, text=title, bg="#1a1d24", fg="#9aa0ad",
                     font=("Microsoft YaHei", max(SZ(11), 7)), wraplength=460, justify="center").pack(pady=(0, 10))
        else:
            tk.Label(frame, text=title, bg="#1a1d24", fg="#ffffff",
                     font=("Microsoft YaHei", max(SZ(12), 6), "bold"), wraplength=460, justify="center").pack(pady=(0, 10))
        grid = tk.Frame(frame, bg="#1a1d24")
        grid.pack()
        selected: set = set()
        cells = []
        # 卡数多时增加每行张数并缩小卡图，避免窗口过高
        per_row, size = self._grid_metrics(len(cards))
        for i, info in enumerate(cards):
            eligible = ((not only_climax or info.get("type") == "climax")
                        and (not disabled_ids or info.get("id") not in disabled_ids))
            cell = tk.Frame(grid, bg="#2d3342", highlightthickness=2,
                            highlightbackground="#3a4152")
            cell.grid(row=i // per_row, column=i % per_row, padx=4, pady=4, sticky="n")
            photo = self._photo(info["id"], size)
            if photo:
                lbl = tk.Label(cell, image=photo, bg="#2d3342")
                cell.image = photo
                self._keep(photo)
            else:
                lbl = tk.Label(cell, text=info["name"][:6], bg="#2d3342", fg="#e8e8ea",
                               width=13, height=8)
            lbl.pack()
            sub = f"L{info['level']}费{info['cost']}" + ("（高潮）" if info.get("type") == "climax" else "")
            if disabled_ids and info.get("id") in disabled_ids:
                sub += " ·色不足"
            sub_lbl = tk.Label(cell, text=sub, bg="#2d3342", fg="#e8c35a",
                               font=("Microsoft YaHei", max(SZ(11), 7)))
            sub_lbl.pack()
            if not eligible:
                for w in (cell, lbl, sub_lbl):
                    w.configure(highlightbackground="#3a4152", bg="#262b36")
            cells.append(cell)

            def toggle(i=i, cell=cell, eligible=eligible):
                if not eligible:
                    self.root.bell()
                    return
                if multi:
                    if i in selected:
                        selected.discard(i)
                        cell.configure(highlightbackground="#3a4152")
                    else:
                        selected.add(i)
                        cell.configure(highlightbackground="#e8c35a")
                else:
                    selected.clear()
                    for j, c in enumerate(cells):
                        c.configure(highlightbackground="#3a4152")
                    selected.add(i)
                    cell.configure(highlightbackground="#e8c35a")

            for w in (cell, lbl, sub_lbl):
                w.bind("<Button-1>", lambda e, t=toggle: t())
                w.bind("<Button-3>",
                       lambda e, i=i: self._show_card_detail_by(cards[i]["id"], cards[i]["name"],
                                                                return_to=(e.x_root, e.y_root)))
        btns = tk.Frame(frame, bg="#1a1d24")
        btns.pack(pady=(10, 0))

        def confirm():
            if not selected and not allow_none:
                self.root.bell()
                return
            win.destroy()
            self._deliver(sorted(selected))

        def cancel():
            win.destroy()
            self._deliver(None if not multi else [])

        tk.Button(btns, text=confirm_text, command=confirm, bg="#e8c35a", fg="#1a1d24", bd=0,
                  padx=22, pady=6, font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(side="left", padx=8)
        tk.Button(btns, text=cancel_text, command=cancel, bg="#39415a", fg="#e8e8ea", bd=0,
                  padx=22, pady=6, font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left", padx=8)
        # closing via X = cancel (never deadlock)
        win.protocol("WM_DELETE_WINDOW", cancel)
        win.bind("<Return>", lambda e: confirm())
        win.bind("<Escape>", lambda e: cancel())
        self._show_popup(win)

    def _popup(self, title: str) -> tk.Toplevel:
        """创建弹窗：构建期间隐藏（withdraw），避免闪屏/白底闪现/位置跳动；
        内容构建完成后由 _show_popup 一次性定位显示。"""
        win = tk.Toplevel(self.root, bg="#1a1d24")
        win.withdraw()
        win.title(title)
        win.attributes("-topmost", self._topmost_val())
        win.transient(self.root)
        return win

    def _detail_style(self):
        """[R630] 标签按钮的配色（沿用弹窗深色，不依赖 ttk 主题）。"""
        return None

    def _detail_colors(self, key):
        """当前标签用亮色、其余用暗色。"""
        _cur = getattr(self, "_detail_cur", None)
        if key == _cur:
            return ("#1a1d24", "#ffffff")
        return ("#252a34", "#c8ccd6")

    def _detail_show(self, key):
        """[R630] 切换到指定标签（内容区 `tkraise`，并刷新按钮配色）。"""
        _tabs = getattr(self, "_detail_tabs", {})
        _v = _tabs.get(key)
        if not _v:
            return
        self._detail_cur = key
        try:
            _v["fr"].tkraise()
        except Exception:
            pass
        for _k, _vv in _tabs.items():
            _bg, _fg = self._detail_colors(_k)
            try:
                _vv["btn"].configure(bg=_bg, fg=_fg, relief=("sunken" if _k == key else "flat"))
            except Exception:
                pass

    def _detail_bar_debounced(self, *_a):
        """[R637] `<Configure>` 的**防抖**入口 —— 打断"改布局再触发 Configure"的自触发循环。

        用户报告「标签开多了打开/关闭时卡顿」：原绑定是
        `_top.bind("<Configure>", lambda _e: self._detail_apply_bar())`，
        而 `_detail_apply_bar` 内部 `place` 按钮 + `configure(height=…)` 会**再次**触发
        `<Configure>` ⇒ 循环；标签越多每轮代价越大。
        本方法：① 宽度未变直接返回（打断循环）② 60ms 内的事件合并为一次重排。
        （同本项目 L6587 的网格重建防抖做法。）
        """
        try:
            _top = getattr(self, "_detail_win", None)
            if _top is None or not _top.winfo_exists():
                return
            _w = _top.winfo_width()
            if _w == getattr(self, "_detail_last_w", None):
                return                      # 宽度没变（多半是高度变化引起的）⇒ 无需重排
            _job = getattr(self, "_detail_bar_job", None)
            if _job is not None:
                try:
                    self.root.after_cancel(_job)
                except Exception:
                    pass
            self._detail_bar_job = self.root.after(60, self._detail_apply_bar)
        except Exception:
            pass

    def _detail_apply_bar(self, key=None):
        """[R630] 按**窗口宽度**把标签按钮排成多行（★ 换行在这里）。

        每个标签按钮按约 150px 估算，一行放不下就换到下一行；窗口 `<Configure>`
        时会再次调用本函数重排。
        """
        if getattr(self, "_detail_in_bar", False):
            return                              # [R637] 防重入
        self._detail_in_bar = True
        try:
            _bar = getattr(self, "_detail_bar", None)
            _top = getattr(self, "_detail_win", None)
            if _bar is None or _top is None or not _top.winfo_exists():
                return
            # [R632] 与窗口 `maxsize` 用同一上限：窗口宽度被标签栏撑大时也不会"永不换行"。
            _cap = getattr(self, "_detail_maxw", 900)
            _w = _top.winfo_width()
            if _w <= 1:
                _w = 760                      # 窗口尚未映射 ⇒ 用默认估算
            _w = min(_w, _cap)
            # [R633] 改用**实际按钮宽度**累计换行：标签名最长 28 字，实际宽度常 200px+，
            #   固定按 150px 估算会导致放不下（裁切/重叠）而非换行。
            # [R634] 改用 **place 精确像素定位** —— `grid` 的列宽取"该列最宽的控件"，
            #   长标签会把整列撑宽 ⇒ 列间空隙、右缘裁切（用户报告"没有紧密排布/边缘有切断"）。
            _bx = _by = _rowh = 0
            for _k in list(getattr(self, "_detail_tabs", {})):
                _v = self._detail_tabs[_k]
                _b = _v["btn"]
                try:
                    _bw = max(60, int(_b.winfo_reqwidth()))
                    _bh = max(16, int(_b.winfo_reqheight()))
                except Exception:
                    _bw, _bh = 150, 24
                if _bx > 0 and (_bx + _bw) > _w:    # 本行放不下 ⇒ 换到下一行
                    _bx = 0
                    _by += _rowh + 2
                    _rowh = 0
                _b.place(x=_bx, y=_by)
                _bx += _bw + 2                      # 只留 2px 间隙 ⇒ 紧凑
                _rowh = max(_rowh, _bh)
            _bar.configure(height=(_by + _rowh))
            try:
                _bar.pack_propagate(False)          # 高度由我们显式控制，避免末行被裁
            except Exception:
                pass
            self._detail_last_w = _w                # [R637] 记下本次宽度（供防抖判断）
            if key is not None:
                self._detail_show(key)
        except Exception:
            pass
        finally:
            self._detail_in_bar = False

    def _detail_tab(self, key: str, name: str = ""):
        """[R630] 自建**多行**标签栏：返回该标签的**内容 Frame**。

        接口与 R623/R625 版一致（`win` 依旧是内容 Frame、`win._top` 是窗口）
        ⇒ `_show_card_detail` 的主体代码无需改动。
        """
        _top = getattr(self, "_detail_win", None)
        if _top is None or not _top.winfo_exists():
            _top = self._popup("卡牌详情")
            _wrap = tk.Frame(_top, bg="#1a1d24")
            _wrap.pack(fill="both", expand=True)
            _bar = tk.Frame(_wrap, bg="#1a1d24")
            _bar.pack(fill="x", side="top")
            _body = tk.Frame(_wrap, bg="#1a1d24")
            _body.pack(fill="both", expand=True)
            # [R631] 内容区用 **grid 同格叠放**：`place` 不参与几何传播 ⇒ 请求尺寸为 0
            #   ⇒ 窗口"没展开"（用户报告）。grid 会参与尺寸计算。
            _body.grid_rowconfigure(0, weight=1)
            _body.grid_columnconfigure(0, weight=1)
            self._detail_win = _top
            self._detail_bar = _bar
            self._detail_body = _body
            self._detail_tabs = {}
            self._detail_cur = None
            self._detail_shown = False
            # [R639] ⚠️ 复位"关闭期标志" —— R638 在 `_on_wm_close` 里把它们置 True 用于
            #   关闭过程，但**从不清零** ⇒ 下次打开时 `_detail_apply_bar` 被 `_detail_in_bar`
            #   一直挡掉 ⇒ **新标签按钮不被摆放（不可见）** ⇒ 用户报告"关闭后不能再次建立标签"。
            self._detail_in_bar = False
            self._detail_warp_cancel = False
            self._detail_last_w = None      # 宽度缓存失效（新窗口尺寸不同）
            self._detail_bar_job = None     # 旧任务句柄已取消，清掉
            # [R632] ⚠️ 给窗口设**最大宽度**：否则标签栏（pack fill=x）会把窗口一路撑宽，
            #   而换行判据又用"窗口宽度"⇒ 自指循环 ⇒ **永远不换行**（用户报告）。
            try:
                _sw = _top.winfo_screenwidth()
                # [R657] 上限放宽：R632 为「标签换行」设的是 `min(900, 屏幕×0.8)`，
                #   而详情窗口现在要**加宽**（用户要求「变长」）⇒ 撞上限就白加了。
                _maxw = max(360, min(1500, int(_sw * 0.9)))
                self._detail_maxw = _maxw
                _top.maxsize(_maxw, 10000)
            except Exception:
                self._detail_maxw = 900
            # 窗口缩放时重排标签（实现"超长换行"的动态部分）
            try:
                # [R637] 绑**防抖**入口：直接绑 `_detail_apply_bar` 会因它自身改布局
                #   而反复触发 `<Configure>`（自触发循环 ⇒ 标签多时卡顿）。
                _top.bind("<Configure>",
                          lambda _e: self._detail_bar_debounced(), add="+")
            except Exception:
                pass
            # [R636] 标题栏 ✕（系统关闭按钮）**不经过 `_close_win`** ⇒
            #   `_close_return` 保持默认 True ⇒ `<Destroy>` 回调把鼠标拉回来源卡图。
            #   用户指明「我指的是右上这个关闭」⇒ 挂 WM_DELETE_WINDOW 先置 False 再销毁。
            def _on_wm_close():
                try:
                    _top._close_return = False
                except Exception:
                    pass
                # [R638] ① 取消**所有**挂起的定时任务（warp + R637 的防抖重排）：
                #   否则销毁过程中重排仍会触发，遍历正在销毁的控件 ⇒ 又慢又可能报错。
                self._detail_warp_cancel = True
                for _attr in ("_detail_warp_after", "_detail_bar_job"):
                    _job = getattr(self, _attr, None)
                    if _job is not None:
                        try:
                            self.root.after_cancel(_job)
                        except Exception:
                            pass
                        setattr(self, _attr, None)
                # [R638] ② 关闭期间禁止重排（遍历半销毁控件没有意义）
                self._detail_in_bar = True
                # [R638] ③ **先隐藏再销毁**：窗口立刻消失（视觉即时应答），
                #   耗时的控件销毁（N 个标签 × 数十个 widget）在隐藏后进行
                #   ⇒ 用户报告「大量标签时卡顿」的可感知部分消失。
                try:
                    _top.withdraw()
                except Exception:
                    pass
                try:
                    _top.update_idletasks()
                except Exception:
                    pass
                try:
                    _top.destroy()
                except Exception:
                    pass
            try:
                _top.protocol("WM_DELETE_WINDOW", _on_wm_close)
            except Exception:
                pass
        _old = getattr(self, "_detail_tabs", {}).get(key)
        if _old is not None and _old["fr"].winfo_exists():
            # 同一张卡已在标签里 ⇒ 清空旧内容后激活（R627）
            try:
                for _w in _old["fr"].winfo_children():
                    _w.destroy()
            except Exception:
                pass
            self._detail_show(key)
            return _old["fr"]
        _fr = tk.Frame(self._detail_body, bg="#1a1d24")
        # [R631] 用 grid **同格叠放**（取代 place）：place 的子控件不计入父容器尺寸 ⇒
        #   窗口会缩成最小（"标签显示异常、窗口没展开"）。grid 参与几何传播。
        _fr.grid(row=0, column=0, sticky="nsew")
        _fr._top = _top
        _fr._first_open = (len(self._detail_tabs) == 0)
        _fr._detail_key = key
        _btn = tk.Button(self._detail_bar, text=(name or "卡牌")[:28], bd=0,
                         padx=10, pady=4, font=("Microsoft YaHei", max(SZ(9), 6)),
                         bg="#252a34", fg="#c8ccd6",
                         command=lambda _k=key: self._detail_show(_k))
        self._detail_tabs[key] = {"btn": _btn, "fr": _fr}
        self._detail_apply_bar(key)
        return _fr

    def _show_popup(self, win: tk.Toplevel, mode: str = "question"):
        """弹窗内容构建完成：计算尺寸、排布位置后一次性显示（防闪烁）。
        显示后再精调一次位置：窗口映射后坐标更可靠，副屏（多显示器）跟随更稳。"""
        try:
            win.update_idletasks()
            self._center_window(win, mode=mode)
        except Exception:
            pass
        try:
            win.deiconify()
            win.lift()
        except Exception:
            pass
        try:
            # 二次精调句柄存到 win 上：若用户随后主动操作弹窗（如详情里点
            # 查看代码），可取消这次延迟居中——主线程繁忙时 after(80) 可能
            # 延迟到用户操作后才执行，弹窗突然移动导致鼠标悬空/错位
            win._center_job = self.root.after(
                80, lambda: self._center_window(win, mode=mode))
        except Exception:
            pass

    def _topmost_val(self):
        """Popups follow the main window's always-on-top state: if the game
        window is not topmost, popups are not topmost either (unless the main
        window is not visible/queryable, fall back to False)."""
        try:
            return bool(self.root.attributes("-topmost"))
        except Exception:
            return False


    def _show_counter_dialog(self, p: dict):
        """Centered modal dialog for the counter step: list usable backups."""
        if self.auto_pick:
            self._deliver(None)
            return
        win = self._popup((self._pending_data or {}).get("src_title") or "反击")
        # 非模态：弹窗期间仍可点击主界面查看其他区域（时计区/休息区等）
        frame = tk.Frame(win, bg="#1a1d24", padx=24, pady=16)
        frame.pack(fill="both", expand=True)
        soul = p.get("attacker_soul", 0)
        # 头部：攻击者/防守者（攻 X 魂 Y）——数字用橙色区分
        def _char_line(parent, name, power, soul=None):
            row = tk.Frame(parent, bg="#1a1d24")
            row.pack(pady=(1, 1))
            tk.Label(row, text=name, bg="#1a1d24", fg="#e8c35a",
                     font=("Microsoft YaHei", max(SZ(12), 6), "bold")).pack(side="left")
            tk.Label(row, text="（攻 ", bg="#1a1d24", fg="#9aa0ad",
                     font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left")
            tk.Label(row, text=str(power), bg="#1a1d24", fg="#ff8c42",
                     font=("Microsoft YaHei", max(SZ(12), 6), "bold")).pack(side="left")
            if soul is not None:
                tk.Label(row, text=" 魂 ", bg="#1a1d24", fg="#9aa0ad",
                         font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left")
                tk.Label(row, text=str(soul), bg="#1a1d24", fg="#66d9e8",
                         font=("Microsoft YaHei", max(SZ(12), 6), "bold")).pack(side="left")
            tk.Label(row, text="）", bg="#1a1d24", fg="#9aa0ad",
                     font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left")

        _char_line(frame, "反击：" + p["attacker"]["name"], p["attacker"]["power"], soul)
        tk.Label(frame, text="攻击", bg="#1a1d24", fg="#ffffff",
                 font=("Microsoft YaHei", max(SZ(11), 6))).pack(pady=(2, 2))
        _char_line(frame, p["defender"]["name"], p["defender"]["power"])
        # 对方本次触发检查：翻到的卡 + 触发结果（随反击确认一同关闭）
        at = p.get("attack_trigger") or {}
        trig_cards = at.get("cards") or []
        trig_results = at.get("results") or []
        trig_outcomes = at.get("outcomes") or []
        if trig_cards or trig_results:
            tf = tk.Frame(frame, bg="#2d3342", bd=1, relief="groove", padx=8, pady=6)
            tf.pack(fill="x", pady=(2, 6))
            tk.Label(tf, text="对方触发检查：", bg="#2d3342", fg="#66d9e8",
                     font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(side="left")
            for info in trig_cards:
                ph = self._photo(info["id"], 52)
                if ph:
                    lbl = tk.Label(tf, image=ph, bg="#2d3342")
                    lbl.image = ph
                    self._keep(ph)
                else:
                    lbl = tk.Label(tf, text=info["name"][:6], bg="#2d3342",
                                   fg="#e8e8ea", font=("Microsoft YaHei", max(SZ(7), 6)))
                lbl.pack(side="left", padx=3)
                lbl.bind("<Button-3>",
                         lambda e, cid=info["id"], nm=info["name"]: self._show_card_detail_by(
                             cid, nm, return_to=(e.x_root, e.y_root)))
                tk.Label(tf, text=info["name"][:8], bg="#2d3342", fg="#9aa0ad",
                         font=("Microsoft YaHei", max(SZ(7), 6))).pack(side="left", padx=(0, 6))
            # 触发效果执行状态（执行/未执行）单独一行显示
            for oc in trig_outcomes:
                color = "#8a94a8" if "未执行" in oc else "#e8c35a"
                tk.Label(tf, text="触发：" + oc, bg="#2d3342", fg=color,
                         font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left", padx=6)
            if trig_outcomes and not any("：" in o for o in trig_outcomes):
                pass
            if not trig_outcomes and trig_results:
                tk.Label(tf, text="触发：" + "、".join(trig_results), bg="#2d3342",
                         fg="#e8c35a", font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left", padx=6)
        tk.Label(frame, text="可点击手牌中的助太刀，或选择不使用", bg="#1a1d24", fg="#9aa0ad",
                 font=("Microsoft YaHei", max(SZ(11), 7))).pack(pady=(0, 12))
        btns = tk.Frame(frame, bg="#1a1d24")
        btns.pack()
        for b in p.get("backups", []):
            # 助太刀选项：可点击行，加成数字用橙色
            brow = tk.Frame(btns, bg="#39415a", cursor="hand2")
            brow.pack(side="top", pady=3, fill="x")
            tk.Label(brow, text="使用 ", bg="#39415a", fg="#e8e8ea",
                     font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left", padx=(16, 0))
            tk.Label(brow, text=b["card"]["name"], bg="#39415a", fg="#e8c35a",
                     font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(side="left")
            tk.Label(brow, text="（+", bg="#39415a", fg="#e8e8ea",
                     font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left")
            tk.Label(brow, text=str(b["power"]), bg="#39415a", fg="#ff8c42",
                     font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(side="left")
            tk.Label(brow, text="）", bg="#39415a", fg="#e8e8ea",
                     font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left", padx=(0, 16))
            for w in (brow,) + tuple(brow.winfo_children()):
                w.bind("<Button-1>", lambda e, i=b["hand"]: self._finish_dialog(win, i))
        tk.Button(btns, text="不使用", command=lambda: self._finish_dialog(win, None),
                  bg="#e8c35a", fg="#1a1d24", bd=0, padx=16, pady=6,
                  font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(side="top", pady=(8, 0), fill="x")
        # closing via X = not using any backup (never deadlock)
        win.protocol("WM_DELETE_WINDOW", lambda: self._finish_dialog(win, None))
        win.bind("<Escape>", lambda e: self._finish_dialog(win, None))
        # 反击弹窗位于前排右侧、垂直居中（避免遮挡双方前排战斗区域）
        def _place_counter(win, w, h):
            try:
                self.root.update_idletasks()
                rx = self.root.winfo_rootx()
                ry = self.root.winfo_rooty()
                rw = max(self.root.winfo_width(), self.root.winfo_reqwidth())
                rh = max(self.root.winfo_height(), self.root.winfo_reqheight())
                # 前排右侧：以我方前排最右格的真实右边缘定位（精确贴靠）
                front_right = rx + int(rw * 0.66)
                try:
                    rows = self.my_frames.get("my_front", [])
                    if rows:
                        f = rows[-1]
                        fr = f.winfo_rootx() + f.winfo_width()
                        if fr > rx:
                            front_right = fr
                except Exception:
                    pass
                x = front_right + 10
                y = ry + max(0, (rh - h) // 2)     # 垂直居中
                # 限制在主窗口范围内（跟随窗口到副屏；不能用主屏 winfo_screenwidth
                # ——副屏坐标会被拉回主屏）
                x = max(rx + 8, min(x, rx + rw - w - 8))
                y = max(ry + 8, min(y, ry + rh - h - 8))
                win.geometry(f"+{x}+{y}")
            except Exception:
                self._center_window(win)

        try:
            w = max(win.winfo_width(), win.winfo_reqwidth())
            h = max(win.winfo_height(), win.winfo_reqheight())
        except Exception:
            w, h = 300, 200
        _place_counter(win, w, h)
        # 布局稳定后（约 60ms）精调一次，确保贴靠前排
        self.root.after(60, lambda: _place_counter(win, w, h))
        try:
            win.deiconify()
            win.lift()
        except Exception:
            pass

    def _show_attack_confirm_dialog(self, atk: dict, pos: int):
        """Centered modal dialog confirming the attack type after clicking a
        stage character."""
        win = self._popup((self._pending_data or {}).get("src_title") or "攻击")
        # 非模态：弹窗期间仍可点击主界面查看其他区域（时计区/休息区等）
        frame = tk.Frame(win, bg="#1a1d24", padx=24, pady=16)
        frame.pack(fill="both", expand=True)
        facing = atk.get("facing") or {}
        tk.Label(frame,
                 text=f"{atk['name']}（攻{atk['power']} 魂{atk['soul']}）\n→ 对位 {facing.get('name', '（无对位）')}（攻{facing.get('power', '-')}）",
                 bg="#1a1d24", fg="#e8e8ea", font=("Microsoft YaHei", max(SZ(12), 6)),
                 justify="center").pack(pady=(0, 12))
        btns = tk.Frame(frame, bg="#1a1d24")
        btns.pack()

        def pick(t):
            win.destroy()
            self._deliver({"pos": pos, "type": t})

        tk.Button(btns, text="正面攻击", command=lambda: pick("frontal"),
                  bg="#e8c35a", fg="#1a1d24", bd=0, padx=20, pady=6,
                  font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(side="left", padx=6)
        tk.Button(btns, text=f"侧击（魂-{facing.get('level', 0)}）", command=lambda: pick("side"),
                  bg="#39415a", fg="#e8e8ea", bd=0, padx=20, pady=6,
                  font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left", padx=6)
        tk.Button(btns, text="取消", command=lambda: self._finish_dialog(win, "cancel"),
                  bg="#39415a", fg="#e8e8ea", bd=0, padx=20, pady=6,
                  font=("Microsoft YaHei", max(SZ(11), 6))).pack(side="left", padx=6)
        # closing via X = cancel attack selection (never deadlock)
        win.protocol("WM_DELETE_WINDOW", lambda: self._finish_dialog(win, "cancel"))
        win.bind("<Escape>", lambda e: self._finish_dialog(win, "cancel"))
        self._show_popup(win)

    def _finish_dialog(self, win, value):
        if value == "cancel":
            # restore the underlying decision (e.g. re-enter attack selection)
            try:
                win.destroy()
            except Exception:
                pass
            self._render_pending(self._pending_data)
            return
        try:
            win.destroy()
        except Exception:
            pass
        self._deliver(value)

    def _show_card_detail(self, ci: CardInstance, return_to=None):
        """Popup: full-size card art + full effect text + stats.
        return_to=(x, y)：弹窗关闭后鼠标移回该全局坐标（来源卡图中心等）。"""
        c = ci.card
        # [R564] 步骤 3a/3c：记录"当前正在看的卡"（供关联卡跳转的返回栈用）。
        #   ⚠️ 本步**只写数据、不加任何控件** —— R559 的回归最可疑的就是本函数，
        #   故先把"记录"这一步单独交给用户验（界面上看不出变化）。
        # [R566] ⚠️ 只有**关联卡跳转**才保留返回栈；从卡池/搜索直接打开视为"新开一页"
        #   ⇒ 清空栈，避免在不相关的卡上冒出「← 返回上一张」（用户实测反馈）。
        if not hasattr(self, "_detail_stack"):
            self._detail_stack = []
        if getattr(self, "_jumping", False):
            self._jumping = False          # 本次是跳转 ⇒ 保留栈，标志复位
        else:
            self._detail_stack = []        # 直接打开 ⇒ 新开一页
        self._cur_detail = (getattr(c, "card_id", "") or "", getattr(c, "name", "") or "")
        # [R623] 详情改为**单窗口多标签**：`win` 现在是「标签页的 Frame」（不再每次开新窗）。
        # [R625] 去重键用 **card_id**（卡名会重复/被截断）；标签文本仍用卡名。
        win = self._detail_tab(getattr(c, "card_id", "") or "", (c.name or "")[:30])
        outer = tk.Frame(win, bg="#1a1d24")
        outer.pack(fill="both", expand=True, padx=12, pady=10)
        body = tk.Frame(outer, bg="#1a1d24")
        # [R658] 内容自适应宽度：原先 `pack()` 不 fill ⇒ body 只有内容宽，
        #   窗口加宽后内容仍挤在左侧、右侧大片空白（用户报告）。
        body.pack(fill="both", expand=True)
        # full art (right-click opens a larger view)
        art = tk.Frame(body, bg="#1d212b", bd=1, relief="groove")
        art.pack(side="left", padx=(0, 12))
        photo = self._photo(c.card_id, 260)
        if photo:
            lbl = tk.Label(art, image=photo, bg="#1d212b")
            lbl.image = photo
            self._keep(photo)
        else:
            lbl = tk.Label(art, text=c.name, bg="#1d212b", fg="#e8e8ea", width=30, height=20)
        lbl.pack()

        def zoom(_e=None):
            big = self._photo(c.card_id, 540)
            if big is None:
                self.root.bell()
                return
            zw = self._popup(f"{c.name}（放大）")
            tk.Label(zw, image=big, bg="#1a1d24").pack(padx=8, pady=8)
            zw.image = big
            self._keep(big)
            self._show_popup(zw)

        lbl.bind("<Button-3>", zoom)
        art.bind("<Button-3>", zoom)
        # info column
        info = tk.Frame(body, bg="#1a1d24")
        # [R658] `fill="both", expand=True` ⇒ info 随窗口变宽（原 `fill="y"` 只纵向）。
        info.pack(side="left", fill="both", expand=True)

        # [R658] **动态 wraplength**：原先把 380 硬编码在若干 Label 上 ⇒ 窗口变宽后
        #   文本仍在 380px 处换行。这里在 info 尺寸变化时，把**本来就设了 wraplength**
        #   的 Label（`cget` 返回 >1）统一改为「info 宽 - 16」；未设的不动。
        def _fit_wrap(_e=None):
            try:
                _w = max(220, int(info.winfo_width()) - 16)
                for _x in info.winfo_children():
                    try:
                        if int(_x.cget("wraplength")) > 1:
                            _x.configure(wraplength=_w)
                    except Exception:
                        pass
            except Exception:
                pass
        try:
            info.bind("<Configure>", _fit_wrap, add="+")
        except Exception:
            pass

        def copy_name(_e=None):
            self.root.clipboard_clear()
            self.root.clipboard_append(c.name)
            self.hint.configure(text=f"已复制卡名：{c.name}")

        _nff, _nfs, _nfsh = self._fit_name_font(c.name or "", 380)
        name_lbl = tk.Label(info, text=_nfsh or c.name, bg="#1a1d24", fg="#e8c35a",
                            font=(_nff, _nfs, "bold"), justify="left",
                            cursor="hand2")
        name_lbl.pack(anchor="w", pady=(0, 0))
        name_lbl.bind("<Button-1>", copy_name)
        tk.Label(info, text="（点击卡名可复制）", bg="#1a1d24", fg="#6a7180",
                 font=("Microsoft YaHei", max(SZ(8), 6))).pack(anchor="w", pady=(0, 6))
        type_txt = {"character": "角色", "event": "事件", "climax": "高潮"}.get(c.card_type, c.card_type)
        head = f"{type_txt}"
        if c.card_type == "character":
            # [JP600] 等级要用**实例**（含 `level_bonus` 等修正），与本行 攻/魂 的写法一致。
            #   原先用 `c.level`（卡的**基础**等级）⇒ 效果把角色等级+1 后信息栏仍显示旧等级。
            head += f"  等级{ci.level}  费用{c.cost}  攻{ci.power}  魂{ci.soul}"
        elif c.card_type == "event":
            head += f"  等级{ci.level}  费用{c.cost}"   # [JP600] 同上级：用实例等级（含修正）
        tk.Label(info, text=head, bg="#1a1d24", fg="#e8e8ea",
                 font=("Microsoft YaHei", max(SZ(11), 7))).pack(anchor="w", pady=(0, 2))
        # card id (clickable to copy, like the name)
        id_lbl = tk.Label(info, text=f"编号：{c.card_id}", bg="#1a1d24", fg="#8a94a8",
                          font=("Microsoft YaHei", max(SZ(11), 7)), cursor="hand2")
        id_lbl.pack(anchor="w", pady=(0, 2))
        id_lbl.bind("<Button-1>", lambda _e: (self.root.clipboard_clear(),
                                              self.root.clipboard_append(c.card_id),
                                              self.hint.configure(text=f"已复制编号：{c.card_id}")))
        # [NIK-78] PR 卡获取途径 / 使用开始（官方 /manage/pr-card/searchJson，
        #   由 ws_client.load_pr_info() 挂到卡对象；非 PR 卡无该属性）
        _pr_way = getattr(c, "pr_dist_way", "") or ""
        _pr_date = getattr(c, "pr_use_date", "") or ""
        if _pr_way or _pr_date:
            _pr_txt = "获取途径：" + (_pr_way or "—")
            if _pr_date:
                _pr_txt += f"　｜　使用开始：{_pr_date}"
            tk.Label(info, text=_pr_txt, bg="#1a1d24", fg="#9aa0ad",
                     font=("Microsoft YaHei", max(SZ(11), 7)), wraplength=380,
                     justify="left").pack(anchor="w", pady=(0, 2))
        if c.traits:
            tk.Label(info, text="特征：" + " / ".join(c.traits), bg="#1a1d24", fg="#9aa0ad",
                     font=("Microsoft YaHei", max(SZ(11), 7)), wraplength=380, justify="left").pack(anchor="w", pady=(0, 2))
        if c.triggers:
            tk.Label(info, text="触发：" + "、".join(c.triggers), bg="#1a1d24", fg="#9aa0ad",
                     font=("Microsoft YaHei", max(SZ(11), 7))).pack(anchor="w", pady=(0, 2))
        if c.combo:
            tk.Label(info, text=f"组合技：{c.combo}", bg="#1a1d24", fg="#9aa0ad",
                     font=("Microsoft YaHei", max(SZ(11), 7)), wraplength=380, justify="left").pack(anchor="w", pady=(0, 2))
        # 解析完备性标注：unknown=0 不代表效果完整——含样式级占位/未解析动作
        # 的卡显示橙色徽标（数据来自 json 的 completeness 字段，jp_import 评估生成）
        comp = getattr(c, "completeness", "") or ""
        if comp:
            tk.Label(info, text="⚠ 部分实现", bg="#1a1d24", fg="#e8a33d",
                     font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(anchor="w", pady=(2, 0))
            tk.Label(info, text=comp, bg="#1a1d24", fg="#c98a2e",
                     font=("Microsoft YaHei", max(SZ(9), 6)), wraplength=380,
                     justify="left").pack(anchor="w", pady=(0, 4))
        # effect text: rendered per ability as colored runs inside ONE Text
        # widget (the prefix is gold, the cost bracket blue, the body light
        # grey); each ability starts on its own line -- the cost is NOT laid
        # out as a separate control, only colored differently
        import re as _re    # [R365] helper 也用它，提到 `_add_effect_lines` 之前
        # [R365] 触发图标的内联图片缓存（`PhotoImage`，缩到约 1.2em）
        _ICON_PHOTOS = {}

        def _icon_photo(name):
            """有素材返回 `PhotoImage`，否则 None（调用方回退成文字）。"""
            if name in _ICON_PHOTOS:
                return _ICON_PHOTOS[name]
            ph = None
            try:
                import os as _os
                from . import app_path as _app_path
                # [R465] 图标随客户端携带 —— 与 `assets/cardback.png` 同一数据根。
                #   原先按 `__file__` 上溯两级，打包后指向 `_internal/static`，图标会找不到。
                _p = _app_path("static", "icons", "%s.png" % name)
                if _os.path.isfile(_p):
                    _ph = tk.PhotoImage(file=_p)
                    # `subsample` 只支持整数倍：源图约 40×46，按正文高度取倍数
                    _k = max(1, int(round(_ph.height() / max(SZ(11), 7) / 1.3)))
                    ph = _ph.subsample(_k, _k) if _k > 1 else _ph
            except Exception:
                ph = None
            _ICON_PHOTOS[name] = ph
            return ph

        def _ins_rich(tb, text, tag):
            """把 `[[x]]` 渲染成内联图标（无素材则回退中文文字），其余按 `tag` 原样插入。"""
            from .zh_desc import _TRIG_ICON_TXT as _ICON_TXT
            for _part in _re.split(r"(\[\[[a-z0-9_]+\]\])", text or ""):
                if not _part:
                    continue
                _m = _re.fullmatch(r"\[\[([a-z0-9_]+)\]\]", _part)
                if _m:
                    # [R464] `soulsoul`（双魂）不单独做素材 ⇒ 放**两个 `soul` 图标**（用户口径）
                    _names = (["soul", "soul"] if _m.group(1) == "soulsoul"
                              else [_m.group(1)])
                    _placed = False
                    for _n in _names:
                        _ph = _icon_photo(_n)
                        if _ph is not None:
                            tb.image_create("end", image=_ph, padx=1, pady=0)
                            _placed = True
                    if not _placed:
                        tb.insert("end", _ICON_TXT.get(_m.group(1), _m.group(1)), tag)
                else:
                    # [R560] 步骤 1/3：`「卡名」` 用 `nmref` tag 插入 —— **只改样式**，
                    #   不建索引、不绑点击（R554 一次交付四项导致 R559 回归，此后分步）。
                    # [R688] 费用括号 `［…］` 染 `cost`（橙色）：`cost` tag 早已在
                    #   `_add_effect_lines` 里 `tag_configure` 过，但**全文件没有任何
                    #   `insert(..., "cost")`** ⇒ 从加进来起就没生效过（用户报告
                    #   `OS08/R08-038` 的 `［弃 1 张手牌］`／`［公开手牌中名为…］` 未染色）。
                    #   原文用**全角** `［］`（U+FF3B/U+FF3D，实测该卡各 2 处、无半角形态）。
                    # [R697] 半角 `[...]` 也是费用括号（`AW/S18-E103` 实测：
                    #   `[你卡组顶1张卡放置到时计区]`），与全角 `［…］` 一并挂 `cost`。
                    # [R698] `\[` / `\]` 双反斜杠转义，消除 SyntaxWarning（字面匹配半角方括号）。
                    # [R730] ⚠️ 回退 R697 的过度放宽：这里**只认全角** ［…］（_ins_rich
                    #   拿不到上下文，无法区分「费用块」与「行动块」；半角费用由行级逻辑认）。
                    for _seg in _re.split("(" + "「[^」]+」" + "|" + "［[^］]+］" + ")", _part):
                        if not _seg:
                            continue
                        if len(_seg) > 2 and _seg.startswith("「") and _seg.endswith("」"):
                            tb.insert("end", _seg, "nmref")
                        elif (len(_seg) > 2
                              and _seg[0] in "［[" and _seg[-1] in "］]"):
                            # [R691] ⚠️ `［…］` 内部可能含**卡名**（`［公开手牌中名为「X」的卡］`）：
                            #   整段挂 `cost` 会把卡名的淡青色（`nmref`）一起染橙
                            #   （用户要求：「cost 着色不要把蓝色字给染了」）。
                            #   ⇒ 内部再按 `「卡名」` 切一次，卡名保留 `nmref`。
                            for _s2 in _re.split("(" + "「[^」]+」" + ")", _seg):
                                if not _s2:
                                    continue
                                if len(_s2) > 2 and _s2.startswith("「") and _s2.endswith("」"):
                                    tb.insert("end", _s2, "nmref")
                                    try:
                                        tb.tag_raise("nmref")     # 保证不被外层 cost 压掉
                                    except Exception:
                                        pass
                                else:
                                    tb.insert("end", _s2, "cost")
                        else:
                            tb.insert("end", _seg, tag)

        def _add_effect_lines(parent, text, gap=6):
            import re as _re
            if not text:
                return
            tb = tk.Text(parent, bg="#16181f", fg="#c6ccd8", font=("Microsoft YaHei", max(SZ(11), 7)),
                         wrap="char", width=46, height=1, bd=0, highlightthickness=0)
            # [R666] 段间距改为**显式固定值**：原先各段之间的视觉间距完全来自
            #   "高度估算余量"（`est` 偏大时才有），导致**间隔不均匀** ——
            #   `OS08/R08-020` 的「【永】大活跃」（6 字，est=1 行 = 实际）紧贴下一段，
            #   完全没有间隔；而长段落因高估反而有间隔。
            # [R695] 段间距 6 → **12**：R694 把 `est` 余量收到 0~1px 后，段间只剩这 6px，
            #   肉眼几乎看不出（用户报 `OS08/R08-004`「没有行间隔」）。
            #   12px ≈ 半行 ⇒ 段落清晰可分，又不像整行那样空。
            tb.pack(fill="x", pady=(0, 12))
            # [NIK-166] 行距与边距：`spacing2` = **自动换行的行距**（长段落折行后不再紧贴），
            #   `lmargin1/2` = 左右缩进，读起来更松快。`default` 是正文 tag，也要配。
            tb.tag_configure("pre", foreground="#e8c35a",
                             font=("Microsoft YaHei", max(SZ(11), 7), "bold"),
                             spacing2=0, lmargin1=2, lmargin2=2)
            # [R568] 用户口径：费用统一**橙色**（原为蓝 `#7fb3e8`）。
            tb.tag_configure("cost", foreground="#e8a33d",
                             font=("Microsoft YaHei", max(SZ(11), 7)),
                             spacing2=0, lmargin1=2, lmargin2=2)
            tb.tag_configure("default", spacing2=0, spacing3=2, lmargin1=2, lmargin2=2)
            # [NIK-170] 能力段之间的留白（用户口径：多条能力之间的行间距也要考虑）：
            #   段间换行符挂 `gap` tag，`spacing3` = 该行下方的额外间距
            # [R661] 段间距改成**参数**（默认 6 = NIK-170 原值）：
            #   用户要放大的是**翻译文本**，而效果原文共用本函数 ⇒ 只给翻译那一处传大值。
            tb.tag_configure("gap", spacing3=gap)
            # [R560] 步骤 1/3：仅样式（淡青 + 下划线）。
            tb.tag_configure("nmref", foreground="#7fd4ff", underline=True)
            # [R561] 步骤 2/3：加**点击跳转**。索引**点击时才建**（首次点击一次性建好并缓存）
            #   ⇒ 渲染路径与步骤 1 完全一致，不因遍历卡池而卡渲染。
            #   ❌ 本步仍**不碰** `_show_card_detail`（返回栈留待步骤 3）。
            def _pool():
                # [R562] 卡池来源：优先 `self.cards`；为空则回退 `ws_client._cards`
                #   （与 `_show_card_detail_by` L3883 同源），避免实例不同导致索引为空。
                _p = getattr(self, "cards", None)
                if not _p:
                    try:
                        from ws_client import _cards as _p2
                        _p = _p2
                    except Exception:                                            # noqa: BLE001
                        _p = {}
                return _p or {}

            def _cur_prefix():
                # [R569] 当前卡的作品前缀（`ANM/W138-022` ⇒ `ANM`）—— 关联卡只在同作品内找。
                _cur = getattr(self, "_cur_detail", None)
                _cid = (_cur[0] if _cur else "") or ""
                return _cid.split("/")[0] if "/" in _cid else ""

            def _name_index():
                # [R569] 用户口径：「关联卡跳转限制只在本系列有效」→ 选定**同作品**。
                #   索引按作品前缀**分桶缓存**（切换作品不串味）；前缀取当前卡的 `AA/…` 段。
                _cache = getattr(self, "_name_idx", None)
                if not isinstance(_cache, dict):
                    _cache = {}
                    self._name_idx = _cache
                _p = _cur_prefix()
                if _p not in _cache:
                    _ix = {}
                    for _cid, _c in _pool().items():
                        if _p and _cid.split("/")[0] != _p:
                            continue
                        _nm = str(getattr(_c, "name", "") or "").replace(" ", "").replace("\u3000", "")
                        if _nm:
                            _ix.setdefault(_nm, []).append(_cid)
                    # [R702] 同名去重**只针对罕度差异**（用户澄清：「同卡名但编号不同不过滤」）。
                    #   判据 = **基础编号**：剥掉数字后的字母后缀 ⇒ `P02aSP`→`P02`、`P17`→`P17`。
                    #   * 同 base ⇒ 罕度差异（`P02`/`P02aSP`/`P02bSP`）⇒ 只留字典序最小的 `P02`；
                    #   * 不同 base ⇒ 不同卡（`P17` vs `P21`）⇒ **全部保留**。
                    #   R701 用 `sorted(_v2)[:1]` 会误合并后者，故本步收窄。
                    for _k2, _v2 in list(_ix.items()):
                        _byb = {}
                        for _cid2 in _v2:
                            _b2 = _re.sub(r"([0-9]+)[A-Za-z].*$", r"\1", _cid2)
                            if _b2 not in _byb or _cid2 < _byb[_b2]:
                                _byb[_b2] = _cid2
                        _ix[_k2] = sorted(_byb.values())
                    _cache[_p] = _ix
                return _cache[_p]

            def _link_index():
                # [R620] **Link 组名索引**（用户要求：点击 link 名称应连到**所有**相关卡）。
                #   产物里链接以 `tags` 的 `Link:<组名>` 表示（如 `Link:７つのかくご`）。
                #   与卡名索引不同：它是**组名**（`_name_index()` 查不到，故需单独建）。
                # [R621] **按作品分桶**（用户裁定「限同作品」，与 R569 的卡名引用口径一致）。
                _cache = getattr(self, "_link_idx", None)
                if not isinstance(_cache, dict):
                    _cache = {}
                    self._link_idx = _cache
                _p = _cur_prefix()
                if _p not in _cache:
                    _ix = {}
                    for _cid, _c in _pool().items():
                        if _p and _cid.split("/")[0] != _p:
                            continue
                        for _ab in (getattr(_c, "abilities", None) or []):
                            for _tg in (getattr(_ab, "tags", None) or []):
                                _s = str(_tg)
                                if _s.startswith("Link:"):
                                    _g = _s[5:].replace(" ", "").replace("\u3000", "")
                                    if _g:
                                        _ix.setdefault(_g, []).append(_cid)
                    # [R703] Link 组名索引**同样做同编号去重**（R701/R702 只改了卡名索引）。
                    #   用户报 ANM/W138-037 / ANM/W138-037S 未过滤 —— 他点的是 Link 组名
                    #   （７つのかくご），走本函数而非 _name_index()。判据同 R702。
                    for _k3, _v3 in list(_ix.items()):
                        _byb3 = {}
                        for _cid3 in _v3:
                            # [R725] ⚠️ R703 写入时 \1 被 Python 当成**八进制转义**
                            #   ⇒ 文件里变成**控制字符 chr(1)**，所有卡的 base 都算成它。修回引用组。
                            _b3 = _re.sub(r"([0-9]+)[A-Za-z].*$", r"\1", _cid3)
                            if _b3 not in _byb3 or _cid3 < _byb3[_b3]:
                                _byb3[_b3] = _cid3
                        _ix[_k3] = sorted(_byb3.values())
                    _cache[_p] = _ix
                return _cache[_p]

            def _nm_at(_x, _y):
                # [R562] ⚠️ 原先用「从点击处到行尾」取名 ⇒ **点在卡名中间**时取到的文本
                #   开头不是「⇒ 正则失败 ⇒ 静默返回（用户报告「点击没反应」）。
                #   改为：在 `nmref` 的所有片段里找**包含点击位置**的那一段，取**整段**。
                _i = tb.index("@%d,%d" % (_x, _y))
                _rng = tb.tag_ranges("nmref")
                for _k in range(0, len(_rng) - 1, 2):
                    if tb.compare(_rng[_k], "<=", _i) and tb.compare(_i, "<", _rng[_k + 1]):
                        _seg = tb.get(_rng[_k], _rng[_k + 1])
                        if len(_seg) > 2 and _seg.startswith("「") and _seg.endswith("」"):
                            return _seg[1:-1]
                        return ""
                return ""

            def _on_nmref(_e):
                _nm = _nm_at(_e.x, _e.y)
                if not _nm:
                    return
                # [R566] 标记"本次是关联卡跳转" ⇒ `_show_card_detail` 据此**保留**栈。
                self._jumping = True
                # [R564] 跳转前把"当前卡"压栈（供 3b 的「← 返回上一张」用）。
                _cur = getattr(self, "_cur_detail", None)
                if _cur:
                    if not hasattr(self, "_detail_stack"):
                        self._detail_stack = []
                    self._detail_stack.append(_cur)
                _key = _nm.replace(" ", "").replace("\u3000", "")
                _ids = _name_index().get(_key) or []
                if not _ids:
                    # [R567] 非完整卡名（如「愛乃」，原文「カード名に「愛乃」を含む」）
                    #   ⇒ 回退为**子串匹配**，列出所有"卡名含它"的卡（用户口径）。
                    #   精确命中有更高优先级（上面已查过），故不会淹没完整卡名。
                    if _key:
                        _all = _name_index()
                        _ids = [c for k, v in _all.items() if _key in k for c in v]
                if not _ids:
                    # [R620] 最后补一轮 **Link 组名** 查找 —— 卡名两轮都落空时才走这里。
                    #   例：渲染「【链接】「７つのかくご」」，而它是**链接组的组名**、
                    #   不是任何卡的卡名（实测卡名含它的 0 张）⇒ 原先点了没反应。
                    _ids = _link_index().get(_key) or []
                if not _ids:
                    return
                if len(_ids) == 1:
                    # [R563] ⚠️ 原为 `_m.group(1)` —— R562 已把取名改成 `_nm`，
                    #   此处是残留 ⇒ 点下去抛 NameError（用户报告「弹窗显示卡名但跳转不了」）。
                    self._show_card_detail_by(_ids[0], _nm)
                    return
                _menu = tk.Menu(tb, tearoff=0)
                for _cid in _ids[:30]:
                    _c = (getattr(self, "cards", None) or {}).get(_cid)
                    _menu.add_command(
                        label="%s  %s" % (_cid, str(getattr(_c, "name", "") or "")[:26]),
                        command=lambda c=_cid: self._show_card_detail_by(c, _nm))   # [R563]
                try:
                    _menu.tk_popup(tb.winfo_pointerx(), tb.winfo_pointery())
                finally:
                    _menu.grab_release()

            tb.tag_bind("nmref", "<Button-1>", _on_nmref)
            segs = _re.split(r"(【[^】]*】)", text)
            cur_prefix = ""
            first = True
            in_quote = False   # 批 UI-9：『…』内不断行
            _br = 0            # [NIK-170] `[…]` 嵌套块深度
            _bol = True        # [NIK-170] 当前是否已在行首（决定补不补换行）
            for s in segs:
                if not s:
                    continue
                if s.startswith("【") and s.endswith("】"):
                    # 批 UI-9：**所有**【…】统一黄色（恢复原配色，含【集中】【リバース】等）；
                    # 只有能力类型标记、且**不在『』内**时才换行。
                    # [R263] 嵌套块 `[…]` 内的能力标记不触发换行（整块连写，见下面的断行说明）
                    # [R683] ⚠️ 仅有"不在引号/嵌套块内"还不够：正文里**引用的**标记
                    #   （`AW/S43-E037` 的「你使用【起】效果时」）也会满足条件而被硬插换行，
                    #   把一句话从中间断开。故叠加**位置条件** —— 只有出现在
                    #   文本开头 / 已换行处 / 句末标点之后 / 空格之后，才算"新能力的起点"。
                    _prev = tb.get("end-2c", "end-1c") if not first else ""
                    if ((s in ("【永】", "【自】", "【起】")) and not in_quote and _br == 0
                            and (first or _bol or _prev in "。！？!?；;\n" or _prev == " ")):
                        if not first and not _bol:
                            tb.insert("end", "\n", "gap")
                        _bol = True
                    _ins_rich(tb, s, "pre")
                    _bol = False
                    cur_prefix = s
                    first = False
                    continue
                # 批 UI-9：维护『…』引用深度（『…』内的【自】/【永】… 不换行）
                # [NIK-149] 官方中文（A 路线）用**弯引号 `“ ”`** 表示内嵌能力
                #   （如 `获得以下能力“【永】…”`）⇒ 只数 `『』` 会把内嵌 `【永】` 当成新能力段换行，
                #   把引号内容拆成两行（用户报告 `OS08/R08-033`）
                # [R682] ⚠️ 原先**漏了 `「」`**（只数 `『』`/`“”`）⇒ `「【自】…」` 内的 `【自】`
                #   被当成新能力 ⇒ 多插一个 `gap` 换行 ⇒ 实际显示行数比 `est` 多 ⇒ 裁字
                #   （R681 补齐 `_split_abilities` 后，`OS08/R08-030` 段数 4→2 却裁字，
                #    根因就在这里）。
                in_quote = (in_quote + s.count("『") - s.count("』")
                            + s.count("“") - s.count("”")
                            + s.count("「") - s.count("」")) > 0
                # [R265] 能力标记后的**全角空格**要保留（卡面写 `【自】　正文`）——
                #   `.strip()` 会把嵌套块里 `[【自】　再演…]` 的空格吃掉，与顶层写法不一致
                # [R268] 关键字标记（【警铃】/【回合1】/【记忆】…）后同样保留空格
                _lead = "　" if (s[:1] == "　"
                                 and str(cur_prefix).endswith("】")) else ""
                body = s.strip()
                if not body:
                    continue
                # [R263] 用户口径：`[【…]` **不要**在 `[` 前断行 —— R260 试过「把断行提前到
                #   `[` 之前」，用户报告「[【反而在 [ 之前换行了」。现在嵌套块整块跟在前文后面，
                #   由控件按宽度自动折行；块内的能力标记也不触发断行（`_br == 0` 条件）。
                # color the leading [ cost ] blue, keep the rest grey
                # [R568] ⚠️ 原先只认**半角** `[ ]`，而中文渲染产出的是**全角**
                #   `［(2)弃 1 张《風》角色］` ⇒ 落到 else 分支 ⇒ 费用不着色（用户报告"不统一"）。
                m = _re.match(r"^([\[［][^\]］]*[\]］])(.*)$", body, _re.S)
                if m:
                    _ins_rich(tb, _lead + m.group(1), "cost")
                    rest = m.group(2)
                    _ins_rich(tb, rest, "default")
                else:
                    # [R570] ⚠️ 费用**不在行首**时也要着色 —— 中文渲染里常见
                    #   「…可以支付费用［(2)弃 2 张手牌］。若如此做…」，而上面的正则要求 `^`。
                    #   只认**紧跟在「费用」之后**的括号：`获得能力［【起】…］` 那种能力块
                    #   也是方括号，不能一并染橙。找不到就整段按正文灰（保守）。
                    # [R572] 锚点扩展为「费用**或再演**」—— R571 已把再演统一成方括号。
                    _m2 = _re.search("(?:费用|再演|加速|集中)" + "\\s*" + "([\\[［][^\\]］]*[\\]］])", body)   # [R730] 标记列表扩到加速/集中
                    if _m2:
                        _ins_rich(tb, _lead + body[:_m2.start(1)], "default")
                        _ins_rich(tb, _m2.group(1), "cost")
                        _ins_rich(tb, body[_m2.end(1):], "default")
                    else:
                        _ins_rich(tb, _lead + body, "default")
                # [R271] 全角费用括号 `［］` 同样算嵌套（否则 `获得能力［【起】…` 会在 `［` 后断行）
                _br = max(0, _br + body.count("[") - body.count("]")
                          + body.count("［") - body.count("］"))
                _bol = False
                first = False
            tb.configure(state="disabled")
            # 高度自适应：按内容估算显示行数（含自动换行，width=46 约 42 半角
            # 字符/行）。CJK 全角字符占 2 个半角宽——按 len() 计会低估行数
            # 导致底部截断需滚动；按等效宽度估算并加 2 行余量（详情一次看全）
            try:
                nlog = int(float(tb.index("end-1c").split(".")[0]))
                est = 0
                # [R690] 记下每个逻辑行的**等效半角宽**，供"按实际宽度重算"使用
                _ws = []
                for i in range(1, nlog + 1):
                    ln = tb.get(f"{i}.0", f"{i}.end")
                    w = len(ln) + sum(1 for ch in ln if ord(ch) > 0x2E80)
                    _ws.append(ln)
                    # [R673] 每行容量 42 → **64**：42 源自 `Text(width=46)` 的**请求宽度**，
                    #   但 `Text` 被 `pack(fill="x")` 拉伸到 info 实际宽度（R658 后约 720px）
                    #   ⇒ 每行实际约容纳 85 个等效半角 ⇒ 42 严重偏保守、`est` 系统性高估
                    #   （实测：`w=59` 的段落只占 1 行、`w=82` 的占 2 行 ⇒ 真实容量 59~82）。
                    #   取 64 ≈ 实际容量的 75% ⇒ 仍偏保守，不会把 2 行算成 1 行。
                    est += max(1, (w + 63) // 64)
                # 批 UI-6b/UI-10：est 已按 42 宽保守估算；但完全不留余量时偶发估算偏小，
                # Text 固定高度会裁掉最后一行（表现为"下一条的框挡住上一条"）。
                # 折中：留 1 行余量 —— 不像 +2 那样每个能力都空一行，也不会截断。
                # [R665] 段间距偏大：其来源就是这里 `est + 1` 的 **1 行余量**（≈26px）。
                #   R664（`count("displaylines")` 返回值异常）与 R664b（`dlineinfo` 数到的是
                #   **逻辑行** ⇒ height=1 裁字）都已回滚 ⇒ 改为**直接去掉这 1 行**。
                #   `est` 本身按等效宽度（全角算 2）保守估算，通常够；
                #   ⚠️ 若偶发裁掉最后一行，用 `--rollback` 还原。
                #   （R662 给 gap 补的那 1 行也一并撤掉 —— 既然整体要收紧。）
                # [R671] ⚠️ **折行的段落需要 +1 行**：`spacing2=4`（折行间距）使折行后的内容
                #   比 `行数 × 基础行高` 更高（实测 2 行 = 2×26 + 4 = 57px，而 `height=2`
                #   只给 52px ⇒ 裁掉底部，`OS08/R08-020 [2]` 就是这样被裁的）。
                #   R665 把 `est + 1` 改成 `est` 时没区分单行/折行：单行段落去掉那 1 行是对的
                #   （那是多余空白，也是段间距显大的原因），但折行段落的那 1 行是 `spacing2`
                #   真正占用的 ⇒ 必须保留。
                # [R672] 用户反馈「间隔太大了」：R671 的 `+1`（为容纳 `spacing2`）在
                #   `est` 本身已高估时形成**双重高估**（内容 1 行 ⇒ 估 2 行 ⇒ 加 1 = 3 行，
                #   78px 控件装 26px 内容）⇒ 底部空 2 行。
                #   现 `spacing2` 已归零（见三个 `tag_configure`）⇒ 折行不再产生额外像素
                #   ⇒ `height = est` 即够，不必再 +1。
                #   `est` 是**向上取整**的保守估算（"42 等效半角宽/行"偏小）⇒ 只会高估、
                #   不会低估 ⇒ 零裁字风险，且余量从 1~2 行降到最多 1 行。
                tb.configure(height=max(1, est))
                # [R690] 等**真正映射**后（R668 教训：`after_idle` 时窗口还没 deiconify，
                #   几何查询无效），用**实际像素宽度**重算每行容量与行数。
                #   `est` 原先只能取一个常数（42/64/76 都试过：偏保守则长段落多 1 行空白、
                #   偏激进则裁字），而实际容量 = 控件宽度 ÷ 半角字符宽。
                def _fit_h(_tb=tb, _try=0):
                    try:
                        if not _tb.winfo_exists():
                            return
                        if not _tb.winfo_ismapped():
                            if _try < 20:
                                _tb.after(60, lambda: _fit_h(_tb, _try + 1))
                            return
                        import tkinter.font as _tkf
                        # [R692] 量**小写字母**而不是数字 "0"：数字的宽度偏大（≈11px），
                        #   算出每行 64 与旧常数相同 ⇒ R690 看起来"没生效"。
                        #   `measure("a")` 更接近正文平均半角宽；即便仍偏大，
                        #   下面"保证装得下"的循环会把行数补回来（不裁字）。
                        # [R693] 直接**用字体量像素**算行数，绕开"等效半角"中间量：
                        #   `w` 把全角按"2 个半角"计，而雅黑实际是 全角15px / 半角11px
                        #   ≈1.36 倍 ⇒ 等效宽高估 ⇒ 每行容量偏小 ⇒ 行数偏多
                        #   （实测 `OS08/R08-038` 段[1] 算出 3 行、实际 2 行，余量 24px）。
                        _f = _tkf.Font(font=_tb.cget("font"))
                        _avail = max(40, int(_tb.winfo_width()) - 10)     # 扣掉 lmargin
                        _rows = 0
                        for _ln_txt in _ws:
                            _px = 0
                            for _ch in _ln_txt:
                                _px += _f.measure(_ch)
                            _rows += max(1, -(-_px // _avail))            # ceil
                        _rows = max(1, min(20, _rows))                    # 上限兜底
                        _hpx = int(_tb.winfo_height())
                        _cur = int(_tb.cget("height"))
                        if _cur > 0 and _hpx > 0:
                            _rowpx = _hpx / float(_cur)
                            # [R694] 加 3px 容差：`_rowpx`（控件高/行数）与真实行高之间有取整误差
                            #   （实测 25.7 vs 26.5）⇒ 会把"刚好 2 行"误判成"装不下"并回加 1 行，
                            #   使 R693 的像素级计算白做（`OS08/R08-038` 段[1] 就是如此）。
                            while _rows * _rowpx < _tb.count("1.0", "end", "ypixels")[0] - 3:
                                _rows += 1                                # 保证装得下（防裁字）
                                if _rows > 20:
                                    break
                        if _rows != _cur:
                            _tb.configure(height=_rows)
                    except Exception:
                        pass
                try:
                    tb._fit_ws = _ws
                    tb.bind("<Configure>",
                            lambda _e, _t=tb: (_t.after(60, _fit_h)
                                               if getattr(_t, "_lastw", None) != _t.winfo_width()
                                               else None), add="+")
                    tb.after(1, _fit_h)
                except Exception:
                    pass
            except Exception:
                pass

        # ── 「查看代码」切换：效果框在「效果原文」与「引擎命令流（解析产物）」间切换 ──
        def _step_tree_text() -> str:
            """把卡的能力结构序列化为缩进树：op + 参数，children 逐层缩进。"""
            def _get(st, name, default=None):
                if hasattr(st, name):
                    return getattr(st, name)
                if isinstance(st, dict):
                    return st.get(name, default)
                return default

            _TOK_CN = {
                "SendStandingSelf": "（站姿自身送休息室）",
                "RestSelf": "（自身横置）",
                "SendSelf": "（自身送）",
                "Rest": "（横置）",
                "Clock": "（顶卡入时钟）",
                "StockBottomToWR": "（费用区底→休息室）",
                "SendClockBottomToWaitingRoom": "（时钟底→休息室）",
                "SendClimax": "（高潮送）",
                # [JP243] 按名送控（JP240 新增）：详情「代码」面板也标出是否指定了卡名
                "SendClimaxNamedWR": "（高潮送：指定名）",
                "SendStageChar": "（舞台角色送）",
            }
            def _fmt_args(args):
                parts = []
                for a in args:
                    t = str(a)
                    if t in _TOK_CN:
                        t = t + _TOK_CN[t]
                    parts.append(t)
                return "  ".join(parts)

            _NUM_OPS = ("GainPower", "LosePower", "GainSoul", "LoseSoul",
                        "GainLevel", "LoseLevel", "GainPowerTargeted")

            # 次数限制文案（用户要求：代码框里直接看到该能力的触发次数限制）
            _TURN_LIMIT_TXT = "この能力は1ターンにつき"

            def _limit_note(ab, txt):
                _unl = bool(_get(ab, "unlimited", False))
                try:
                    _tpt = int(_get(ab, "times_per_turn", 1) or 1)
                except Exception:
                    _tpt = 1
                _mode = _get(ab, "tpt_mode", "trigger") or "trigger"
                if _unl:
                    return ""      # 无限制 ⇒ 不标注（用户要求：只写有限制的）
                if _mode == "use":
                    return ("限制：【ターン%d】每回合 %d 次（只算真正使用；"
                            "条件不满足/拒绝/费用失败不占次数）" % (_tpt, _tpt))
                if _tpt > 1:
                    return ("限制：1ターンにつき%d回まで発動する"
                            "（触发即占 —— 即使不发动也消耗）" % _tpt)
                if _TURN_LIMIT_TXT in (txt or ""):
                    return "限制：1ターンにつき1回まで発動する（触发即占 —— 即使不发动也消耗）"
                return ""          # 未见限制文本（引擎保守默认）⇒ 同样不标注

            def _walk(steps, depth, out, opp_ctx=False):
                note_done = False
                for st in steps or []:
                    op = _get(st, "op", "") or ""
                    args = _get(st, "args", []) or []
                    children = _get(st, "children", []) or []
                    # 跨回时限标在生效数值效果行之前（同一容器只插一次；
                    # 嵌套容器各自可标——如 GainEffect 授予内的数值效果）
                    if opp_ctx and op in _NUM_OPS and not note_done:
                        out.append("  " * depth + "  ⤷ 时限：至下个对手回合结束")
                        note_done = True
                    line = "  " * depth + op
                    if args:
                        line += "  " + _fmt_args(args)
                    out.append(line)
                    if children:
                        _walk(children, depth + 1, out, opp_ctx)

            out = []
            abs_ = getattr(c, "abilities", None)
            if abs_ is None and isinstance(c, dict):
                abs_ = c.get("abilities") or []
            for i, ab in enumerate(abs_ or []):
                kind = _get(ab, "kind", "") or ""
                trig = _get(ab, "trigger", "") or ""
                cost = _get(ab, "cost", []) or []
                body = _get(ab, "body", []) or []
                _bonds = [str(t)[len("Bond:"):] for t in (_get(ab, "tags", []) or [])
                          if str(t).startswith("Bond:")]
                _txt = _get(ab, "text", "") or ""
                out.append(f"── 能力{i + 1}  [{kind}] 触发: {trig or '—'}")
                _ln = _limit_note(ab, _txt)
                if _ln:
                    out.append("  " + _ln)
                _ctx = None
                try:
                    from .effects import EffectContext as _EC
                    _gm = getattr(self, "game", None)
                    _own = getattr(ci, "owner", None)
                    if _gm is not None and _own is not None:
                        _ctrl = (getattr(_gm, "controller_p2", None)
                                 if _own is _gm.players[1]
                                 else getattr(_gm, "controller_p1", None))
                        _ctx = _EC(_gm, _own, ci, _ctrl)
                except Exception:
                    _ctx = None
                _sn = _detail_scope_note(ab, _ctx, ci)
                if _sn:
                    out.append("  " + _sn)
                # 执行期语义註记（结构层不含）：跨回数值加成标在生效效果行前（_walk 内插）
                _opp_ctx = ("次の相手のターンの終わりまで" in _txt or "次の相手のターン中" in _txt)
                _dtd = [s for s in body if _get(s, "op", "") == "DrawThenDiscard"]
                if _dtd and "枚まで引き" in _txt:
                    _n = (_get(_dtd[0], "args", []) or ["?"])
                    out.append(f"  抽卡：至多 {_n[0] if _n else '?'} 张，逐张决定是否继续（停后弃已抽张数）")
                if _bonds:
                    # 絆：仅在【手牌使用(プレイ)上场】时触发，效果登场不触发（与 OnPlay 区分）
                    out.append(f"  絆「{(' / '.join(_bonds))}」—— 仅手牌使用上场时触发")
                _pc = _get(ab, "play_condition", None)
                if _pc:
                    out.append(f"  使用条件(play): {_pc}（不能使用的场合）")
                if cost:
                    out.append("  cost:")
                    _walk(cost, 2, out, _opp_ctx)
                if body:
                    out.append("  body:")
                    _walk(body, 2, out, _opp_ctx)
            return "\n".join(out)

        self._detail_warp_after = None    # 详情弹窗 warp 定时器句柄（用户交互后取消）
        self._detail_warp_cancel = False  # 用户已主动操作弹窗：不再 warp 鼠标
        code_btn = tk.Button(info, text="查看代码",
                             font=("Microsoft YaHei", max(SZ(10), 7)),
                             bg="#2d3342", fg="#9fd8a8", bd=0, padx=10, pady=3,
                             cursor="hand2")
        code_btn.pack(anchor="w", pady=(6, 0))

        def _toggle_code():
            # 用户主动点击按钮：取消弹窗打开时排队的定时任务——主线程繁忙时
            # after(80) 二次居中 / after(120) warp 可能延迟到点击后才执行，
            # 导致弹窗突然移动、鼠标被拉回关闭按钮
            self._detail_warp_cancel = True
            try:
                if self._detail_warp_after is not None:
                    self.root.after_cancel(self._detail_warp_after)
                    self._detail_warp_after = None
            except Exception:
                pass
            try:
                cj = getattr(win, "_center_job", None)
                if cj is not None:
                    self.root.after_cancel(cj)
                    win._center_job = None
            except Exception:
                pass
            if code_btn.cget("text") == "查看代码":
                # 效果框内容切换为引擎命令流（等宽字体，横向+垂直滚动）
                for w in box.winfo_children():
                    w.destroy()
                tb = tk.Text(box, bg="#16181f", fg="#9fd8a8",
                             font=("Consolas", max(SZ(10), 6)),
                             wrap="none", width=52, height=18, bd=0,
                             highlightthickness=0)
                # 只保留横向滚动条；纵向用鼠标滚轮滑动（Text 默认绑定）
                hsb = tk.Scrollbar(box, orient="horizontal", command=tb.xview)
                tb.configure(xscrollcommand=hsb.set)
                hsb.pack(side="bottom", fill="x")
                tb.pack(side="left", fill="both", expand=True)
                code = _step_tree_text()
                tb.insert("1.0", code if code else "（无解析结果）")
                tb.configure(state="disabled")
                try:
                    # 高度自适应：行数多时按弹窗可用高度（上限 30 行），
                    # 超出部分由垂直滚动条查看
                    nlog = int(float(tb.index("end-1c").split(".")[0]))
                    tb.configure(height=min(max(nlog, 2), 30))
                except Exception:
                    pass
                code_btn.configure(text="查看效果")
            else:
                # 切回效果原文
                for w in box.winfo_children():
                    w.destroy()
                _render_effect(box)   # 批 UI-4：逐能力渲染（框紧贴能力）
                code_btn.configure(text="查看代码")

        code_btn.configure(command=_toggle_code)
        def _mk_note(ab):
            """批 UI-5：单个能力的状态标注（ctx 取自 ci.owner.game；异常退回纯静态）。"""
            try:
                from .effects import EffectContext as _EC2
                _own2 = getattr(ci, "owner", None)
                _gm2 = getattr(_own2, "game", None)
                if _gm2 is not None and _own2 is not None:
                    _c2 = (getattr(_gm2, "controller_p2", None)
                           if _own2 is _gm2.players[1]
                           else getattr(_gm2, "controller_p1", None))
                    return _detail_scope_note(ab, _EC2(_gm2, _own2, ci, _c2), ci)
            except Exception:
                pass
            return _detail_scope_note(ab)

        def _add_status_box(parent, idx, ab, note=None, tail=""):
            """批 UI-5：给**单个能力**画带边框的状态框（紧贴该能力文本上方）。

            判定收紧：**只有拿到运行时结论才画框** —— 含 ✔ ⇒ 已生效，含 ✘ ⇒ 未生效，
            两者都没有（无 ctx / 求值失败）⇒ **不画框**，绝不误标"已生效"。
            """
            _note = _mk_note(ab) if note is None else note
            if u"\u2714" in _note:
                _live = True
            elif u"\u2718" in _note:
                _live = False
            else:
                return
            _col = "#6fcf7f" if _live else "#8a94a8"
            _fr = tk.Frame(parent, bg=_col)
            _fr.pack(fill="x", anchor="w", pady=(1, 0))
            _in = tk.Frame(_fr, bg="#16181f")
            _in.pack(fill="x", padx=2, pady=1)
            _label = (u"\u2714 能力%d 已生效" if _live else u"\u2718 能力%d 未生效") % idx
            if tail:
                _label = _label[:-3] + u"  " + tail + u" 已生效" if _live else _label + u"（" + tail + u"）"
            tk.Label(_in, text=_label, bg="#16181f", fg=_col,
                     font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(
                side="left", padx=6, pady=0)
            _sp = _note.split(u"｜", 1)
            if len(_sp) > 1 and _sp[1].strip():
                tk.Label(_in, text=_sp[1].strip(), bg="#16181f", fg="#9aa0ad",
                         font=("Microsoft YaHei", max(SZ(10), 7))).pack(
                    side="left", padx=(0, 6), pady=0)

        # [NIK-110] 中文效果文本（A 现成中文 → C 引擎语义）与「中文/原文」切换状态
        _zh_txt = ""
        _zh_src = None
        try:
            from .zh_text import (zh_text_for as _zh_for,
                                  zh_text_source as _zh_src_of)
            _cid = getattr(c, "card_id", "")
            # [R365] 取**标记**形式（`[[treasure]]`），由 `_add_effect_lines` 渲染成内联图标
            _zh_txt = (_zh_for(_cid, icons="tag") or "").strip()
            if _zh_txt:
                _zh_src = _zh_src_of(_cid)
        except Exception:
            _zh_txt, _zh_src = "", None
        _zh_view = {"zh": bool(_zh_txt)}

        def _render_effect(parent):
            """批 UI-4：效果栏按能力**逐段**渲染；**只给有条件的能力**画状态框（紧贴其上方）。

            [NIK-110] 有中文效果文本时默认显示中文整段（不加任何前缀标注）；
            点「显示原文」切回逐条能力的引擎视角渲染。
            """
            if _zh_view["zh"] and _zh_txt:
                # [R663] **按能力拆成多个 Text** —— 与「原文视图」同构。
                #   实测：原文是逐能力渲染（每条一个 Text，高度 est+1 行 ⇒ 底部约 1 行余量），
                #   所以段间很宽；而翻译原先整段一个 Text，段间只有 `gap` 的 spacing3（10px）
                #   ⇒ 无论怎么调那个值都远小于"一行余量"（R660/R661/R662 都在调错量级的参数）。
                # [R674] ⚠️ 拆分必须**跳过引号内的**能力标记：`OS08/R08-036` 的内嵌能力写作
                #   「给予以下三个能力："【永】…""【永】…""【自】…"」—— 直引号内的
                #   `【永】/【自】` 不是新能力的起点，按 `re.split` 直切会把它切成 6~7 段
                #   （用户报告「为什么换行这么多」）。`_ins_rich` 的 `in_quote` 只统计
                #   `『』`/`“”`，未覆盖直引号 `"`，故这里自行统计全部三种引号。
                def _split_abilities(_t):
                    _dep, _out, _start, _i = 0, [], 0, 0
                    while _i < len(_t):
                        _c = _t[_i]
                        # [R681] ⚠️ 引号集合原先**漏了 `「」`**（只有 `『』`/`“”`）
                        #   ⇒ `「【自】…」` 这类内嵌块不计深度 ⇒ 块内的 `【自】` 被当成
                        #   新能力起点 ⇒ 一段被切成多段（用户报「为什么换行这么多」，
                        #   实测 `OS08/R08-030` 被切成 4 段，补齐后应为 2 段）。
                        #   本步**不动任何字符** ⇒ 宽度估算不受影响、无裁字风险
                        #   （R678–R680 换符号就是因为弯引号码位低于 0x2E80 而裁字）。
                        # [R696] ⚠️ 弯引号**方向不可信**：官方中文里有 `”秘密のファーストキス“
                        #   这种**倒序**写法（先闭后开）。按方向计深度会让深度卡在 1
                        #   ⇒ 之后的能力标记全被当成"在引号内" ⇒ **不再切段**
                        #   （`OS08/R08-004` 三段挤成一段，用户报「没有行间隔」）。
                        #   ⇒ `“”` 不分方向、成对翻转；`『』`/`「」` 方向稳定，仍按方向计。
                        if _c in "『「":
                            _dep += 1
                        elif _c in "』」":
                            _dep = max(0, _dep - 1)
                        elif _c in "“”":
                            _dep = 0 if _dep else 1
                        elif _c == '"':
                            _dep = 0 if _dep else 1        # 直引号成对翻转
                        # [R684] 切分处同样需要**位置条件**（R683 的姊妹修复）：
                        #   正文里引用的标记（「你使用【起】效果时」）前面是普通汉字，
                        #   不该作为新段的起点。要求前面为 开头/句末标点/空格/换行。
                        _prev_ch = _t[_i - 1] if _i > 0 else ""
                        if (_c == "【" and _i > _start and _dep == 0
                                and _t[_i:_i + 3] in ("【永】", "【自】", "【起】")
                                and (_i == 0 or _prev_ch in "。！？!?；;\n" or _prev_ch == " ")):
                            _out.append(_t[_start:_i])
                            _start = _i
                            _i += 3
                            continue
                        _i += 1
                    if _start < len(_t):
                        _out.append(_t[_start:])
                    return [_p for _p in _out if _p.strip()]
                _parts = _split_abilities(_zh_txt)
                if len(_parts) > 1:
                    for _p in _parts:
                        _add_effect_lines(parent, _p)
                else:
                    _add_effect_lines(parent, _zh_txt, 10)
                return
            _abs = getattr(c, "abilities", None) or []
            _shown = False
            for _i, _ab in enumerate(_abs):
                _tops = [s for s in (getattr(_ab, "body", None) or [])
                         if getattr(s, "op", "") == "If"]
                _txt = (getattr(_ab, "text", None) or "").strip()
                # 批 UI-10：解析器会剥掉【起】（如「【起】 集中 ［…］」→「集中［…］」），
                # 逐能力渲染时补回，避免「集中能力之前的【起】被吞掉」。
                if getattr(_ab, "kind", "") == "act" and not _txt.startswith("【起】"):
                    _txt = u"【起】" + _txt
                if not _txt:
                    continue
                if _tops:
                    # 批 UI-9：联动能力 —— 除 CX 条件外还有别的条件才画框（附加条件标在「能力N」处）；
                    # 纯联动（无附加条件）不显示生效。
                    _cds = []
                    _stk = list(getattr(_ab, "body", None) or [])
                    while _stk:
                        _s2 = _stk.pop()
                        if getattr(_s2, "op", "") == "If":
                            _cds.extend(str(_x) for _x in (getattr(_s2, "args", None) or []))
                        _stk.extend(getattr(_s2, "children", None) or [])
                    _jj = " && ".join(_cds)
                    _cxk = ("ClimaxInZone", "CxCombo", "CX")
                    _has_cx = ("ClimaxInZone" in _jj) or (u"CXコンボ" in (getattr(_ab, "text", "") or ""))
                    _other = [_x for _x in _cds if not any(_k in _x for _k in _cxk)]
                    if _has_cx and not _other:
                        _add_effect_lines(parent, _txt)
                        _shown = True
                        continue
                    _add_status_box(parent, _i + 1, _ab,
                                    tail=(u"联动附加条件" if _has_cx else ""))
                _add_effect_lines(parent, _txt)
                _shown = True
            if not _shown:
                if (c.text or "").strip():
                    _add_effect_lines(parent, c.text)
                else:
                    _add_effect_lines(parent, "（无效果文本）")


        if not (getattr(c, "abilities", None) or []):
            code_btn.configure(state="disabled", text="查看代码（无）")

        box = tk.Frame(info, bg="#16181f")
        box.pack(anchor="w", fill="x", pady=(6, 0))
        # 批 UI-5：此处原「整段原文」分支已删除（UI-4 误留 `if False: … else: …`，
        # 而 else 照常执行 ⇒ 效果被渲染两遍）。效果栏统一走 _render_effect。
        _render_effect(box)
        # [NIK-110] 「显示原文 / 显示中文」切换（仅当该卡有中文效果文本时提供）
        if _zh_txt:
            _zbar = tk.Frame(info, bg="#16181f")
            _zbar.pack(anchor="w", fill="x", pady=(2, 0))
            _zbtn = tk.Button(_zbar, text=(u"显示原文" if _zh_view["zh"] else u"显示中文"),
                              bg="#232733", fg="#c9d1e0", activebackground="#2c3242",
                              activeforeground="#ffffff", relief="flat", cursor="hand2",
                              font=("Microsoft YaHei", max(SZ(10), 7)))

            def _toggle_zh_view():
                _zh_view["zh"] = not _zh_view["zh"]
                for _w in list(box.winfo_children()):
                    _w.destroy()
                _render_effect(box)
                try:
                    _zbtn.configure(text=(u"显示原文" if _zh_view["zh"] else u"显示中文"))
                except Exception:
                    pass

            _zbtn.configure(command=_toggle_zh_view)
            _zbtn.pack(side="left")
        # 被赋予效果（extra abilities）：其他卡赋予/临时附加的能力
        # （如 UMP9 赋予的击倒拉后、触发图标覆盖等）
        extras = list(getattr(ci, "extra_abilities", []) or [])
        if extras:

            def _extra_text(ex) -> str:
                op = getattr(ex, "op", "")
                args = getattr(ex, "args", []) or []
                if op == "Text":
                    return " ".join(str(a) for a in args)
                for ch in (getattr(ex, "children", []) or []):
                    if getattr(ch, "op", "") == "Text":
                        return " ".join(str(a) for a in (getattr(ch, "args", []) or []))
                trig_cn = {"OnReverseOpponent": "击倒对手时", "OnAttack": "攻击时",
                           "OnPlay": "登场时", "OnReversed": "被击倒时",
                           "OnTriggerCheck": "触发检查时", "OnAttackEnd": "攻击结束时",
                           "OnOtherAttacks": "其他角色攻击时", "OnDamageCancel": "伤害取消时",
                           "OnSentFromStageToWaitingRoom": "进入休息室时"}
                if op == "GainAbility" and args:
                    # trigger 串可能带修饰 token（如 OnTriggerCheck RevealedLevel 2 OrMore）
                    _t0 = str(args[0]).split("|")[0].strip().split(" ", 1)[0]
                    return "获得能力：" + trig_cn.get(_t0, args[0])
                if op == "EncoreAbility":
                    return "获得再演能力"
                if op == "GainSpecialEffect":
                    return "获得特殊效果：" + " ".join(str(a) for a in args)
                if op == "OverrideTriggerIconEffect":
                    return "触发图标被覆盖"
                return (op + " " + " ".join(str(a) for a in args)).strip()

            ex_box = tk.Frame(info, bg="#16181f", bd=1, relief="groove")
            ex_box.pack(anchor="w", fill="x", pady=(6, 0))
            tk.Label(ex_box, text=f"被赋予效果（{len(extras)}）", bg="#16181f",
                     fg="#da77f2", font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(anchor="w", padx=6, pady=(4, 2))
            for ex in extras:
                _add_effect_lines(ex_box, _extra_text(ex))
        # markers under this card (e.g. Future Demon under Career Consultation
        # Aki): click the zone to inspect each marker
        markers = list(getattr(ci, "markers", []) or [])
        if markers:
            mk_box = tk.Frame(info, bg="#16181f", bd=1, relief="groove")
            mk_box.pack(anchor="w", fill="x", pady=(6, 0))
            head = tk.Label(mk_box, text=f"指示物（{len(markers)}）· 点击查看", bg="#16181f",
                            fg="#e8c35a", font=("Microsoft YaHei", max(SZ(11), 7), "bold"), cursor="hand2")
            head.pack(anchor="w", padx=6, pady=(4, 2))
            head.bind("<Button-1>", lambda e: self._show_zone_dialog("指示物", markers))
            # small thumbs: one per marker, clickable to view its detail;
            # 裏向き（face_down）标识物只显示卡背，不泄露卡面；
            # 超过 _MARKER_THUMB_MAX 张时行尾提示「…+N 更多」
            mk_row = tk.Frame(mk_box, bg="#16181f")
            mk_row.pack(anchor="w", padx=4, pady=(0, 4))
            _MARKER_THUMB_MAX = 12
            shown = markers[:_MARKER_THUMB_MAX]
            more_n = len(markers) - len(shown)
            for m in shown:
                cell = tk.Frame(mk_row, bg="#2d3342", bd=1, relief="groove")
                cell.pack(side="left", padx=2, pady=2)
                if getattr(m, "face_down", False):
                    # 里侧标识物：卡背图（有 assets/cardback.png 时），否则「裏向き」占位；
                    # 卡面保密：点击不打开详情
                    m_photo = self._card_back_photo(width=56)
                    if m_photo:
                        ml = tk.Label(cell, image=m_photo, bg="#2d3342")
                        cell.image = m_photo
                        self._keep(m_photo)
                    else:
                        ml = tk.Label(cell, text="裏向き", bg="#2d3342", fg="#8a94a8",
                                      width=7, height=4)
                    ml.pack()
                    tk.Label(cell, text="裏向き", bg="#2d3342", fg="#8a94a8",
                             font=("Microsoft YaHei", max(SZ(7), 6))).pack()
                else:
                    m_photo = self._photo(m.card_id, 56)
                    if m_photo:
                        ml = tk.Label(cell, image=m_photo, bg="#2d3342")
                        cell.image = m_photo
                        self._keep(m_photo)
                    else:
                        ml = tk.Label(cell, text=m.card.name[:5], bg="#2d3342", fg="#e8e8ea",
                                      width=7, height=4)
                    ml.pack()
                    ml.bind("<Button-1>", lambda e, mm=m: self._show_card_detail(mm))
            if more_n > 0:
                more_lbl = tk.Label(mk_row, text=f"…+{more_n} 更多", bg="#16181f",
                                    fg="#e8c35a", cursor="hand2",
                                    font=("Microsoft YaHei", max(SZ(8), 6)))
                more_lbl.pack(side="left", padx=(4, 2))
                more_lbl.bind("<Button-1>",
                              lambda e: self._show_zone_dialog("指示物", markers))
        def _close_win(do_return):
            # [R635] ⚠️ 必须先取消"把鼠标移到关闭按钮"的延迟任务 —— 原取消逻辑**只在
            #   `_toggle_code()`（查看代码）里**，点「关闭」时没做 ⇒ 主线程稍忙时
            #   `after(120)` 会延迟到窗口关闭后才执行 ⇒ **鼠标被移到已不存在的位置**
            #   （用户报告「点击关闭标签页跳转鼠标」）。
            try:
                self._detail_warp_cancel = True
                if getattr(self, "_detail_warp_after", None) is not None:
                    self.root.after_cancel(self._detail_warp_after)
                    self._detail_warp_after = None
            except Exception:
                pass
            # [R623] 关**当前标签**；若是**最后一个**标签才关整个窗口。
            #   `_close_return` 存到**窗口**上（`<Destroy>` 回调从窗口取）。
            # [R630] 标签结构改为「按钮 + 内容 Frame」⇒ 关闭逻辑随之更新。
            _top = getattr(win, "_top", win)
            try:
                _top._close_return = do_return
            except Exception:
                pass
            try:
                _tabs = getattr(self, "_detail_tabs", None)
                _k = getattr(win, "_detail_key", None)
                if isinstance(_tabs, dict) and _k in _tabs:
                    _v = _tabs.pop(_k, None)
                    try:
                        _v["btn"].destroy()
                    except Exception:
                        pass
                    try:
                        win.destroy()
                    except Exception:
                        pass
                    if _tabs:
                        self._detail_apply_bar(next(iter(_tabs)))
                        return
            except Exception:
                pass
            _top.destroy()
        close_btn = tk.Button(outer, text="关闭", command=lambda: _close_win(False),
                              bg="#39415a", fg="#e8e8ea",
                              bd=0, padx=28, pady=9,
                              font=("Microsoft YaHei", max(SZ(12), 8), "bold"))
        close_btn.pack(pady=(8, 2))
        close_btn.bind("<Button-3>", lambda e: _close_win(True))   # 右键：返回来源
        # [R623] 只有**首次建窗**才做“计算尺寸+定位显示”；之后新增标签只刷新布局，
        #   避免每跳一次窗口就重新居中跳动。
        if not getattr(self, "_detail_shown", False):
            self._detail_shown = True
            # [R657] 详情窗口**变长**＝**加宽**（用户纠正：「让你变长没让你变高」——
            #   R656 把下限设在了高度上，是搞反了方向）。这里只设**宽度**下限；
            #   高度仍由内容决定（`minsize` 第二参 0 ⇒ 不限制）。
            #   在内容建好之后取值（建窗时取会得到 1px）。
            try:
                _t = getattr(win, "_top", win)
                _t.update_idletasks()
                _rw = int(_t.winfo_reqwidth())
                if _rw > 100:
                    _t.minsize(int(_rw * 1.15) + 80, 0)
            except Exception:
                pass
            # [R624] ⚠️ 必须传**窗口**：`_show_popup` 内部调用 `deiconify()`／`lift()`
            #   （Toplevel 专有方法）；传标签 Frame 会抛 `AttributeError`，而那里是
            #   `except Exception: pass` ⇒ **静默吞掉** ⇒ 窗口永远保持 withdraw 不显示
            #   （用户报告「点击窗口未出现」）。
            self._show_popup(getattr(win, "_top", win))
        else:
            try:
                win.update_idletasks()
            except Exception:
                pass
        # 弹窗显示后立即把鼠标移到关闭按钮中心（看完详情可直接点关闭）——
        # 同步执行零延迟；_center_window 的 after(80) 二次精调会移动弹窗，
        # 故精调后再次跟随一次，避免鼠标滞后
        def _warp():
            if self._detail_warp_cancel:
                return    # 用户已主动操作（点击查看代码等）：不再移动鼠标
            try:
                _wtop = getattr(win, "_top", win)      # [R623] 窗口级操作走 `_top`
                _wtop.update_idletasks()
                gx = close_btn.winfo_rootx() + close_btn.winfo_width() // 2
                gy = close_btn.winfo_rooty() + close_btn.winfo_height() // 2
                try:
                    import ctypes
                    ctypes.windll.user32.SetCursorPos(int(gx), int(gy))
                except Exception:
                    _wtop.warp_pointer(gx - _wtop.winfo_rootx(),
                                       gy - _wtop.winfo_rooty())
            except Exception:
                pass
        # [R629] 只有**首个标签**打开时才把鼠标移到「关闭」按钮；
        #   已有标签窗口时追加新卡 ⇒ **鼠标原地不动**（用户要求）。
        if getattr(win, "_first_open", False):
            _warp()
            self._detail_warp_after = self.root.after(120, _warp)
        # 关闭弹窗后：若来源是选择卡图弹窗（return_to 传了卡图中心），
        # 鼠标移回该卡图——继续操作选卡弹窗
        if return_to is not None:
            def _return_pointer(_e=None):
                # 只在本弹窗（win）本体销毁时返回来源——Tk 的 <Destroy> 事件
                # 会从子控件冒泡到父窗口，切换「查看代码」等重建效果框控件时
                # 若不检查 event.widget，鼠标会被误拉回来源卡图
                # [R628] ⚠️ 必须**统一取窗口** `_top`：`_close_return` 由 `_close_win`
                #   写在**窗口**上、`<Destroy>` 也绑在**窗口**上，而这里原先把 `win`
                #   （标签 Frame）当比较/读取对象 ⇒ 两个判断全部失效 ⇒
                #   **左键关闭也会把鼠标拉回来源**（用户报告）。
                _top = getattr(win, "_top", win)
                if _e is not None and getattr(_e, "widget", None) is not _top:
                    return
                # 左键关闭（_close_win(False)）：鼠标保存原位，不返回
                if not getattr(_top, "_close_return", True):
                    return
                try:
                    import ctypes
                    ctypes.windll.user32.SetCursorPos(int(return_to[0]),
                                                      int(return_to[1]))
                except Exception:
                    pass
            # [R623] 绑到**窗口**：标签销毁不该触发“鼠标返回来源”。
            getattr(win, "_top", win).bind("<Destroy>", _return_pointer, add="+")

    def _layout_popups(self, popups: list):
        """Arrange popups side by side, centered on the MAIN WINDOW's position
        (not the primary screen) so popups follow the game window onto a second
        monitor. The newest (last) sits at the window center; older ones shift
        to its left; wrapping to a new row below when running off the left edge."""
        if not popups:
            return
        try:
            # 主窗口中心（可能位于副屏）：弹窗跟随窗口所在显示器。
            # 宽度用 reqwidth 兜底（winfo_width 在窗口未映射时为 1）。
            # 注意：副屏在主屏左侧时 rootx 为负，坐标必须允许负值——
            # max(0, ...) 会把弹窗拉回主屏左缘。
            rx = self.root.winfo_rootx()
            ry = self.root.winfo_rooty()
            rw = max(self.root.winfo_width(), self.root.winfo_reqwidth())
            rh = max(self.root.winfo_height(), self.root.winfo_reqheight())
            cx = rx + rw // 2
            cy = ry + rh // 2
            gap = 12
            newest = popups[-1]
            newest.update_idletasks()
            # [R659] 并入 `wm_minsize()`：窗口未映射时 `winfo_width` 为 1 ⇒ 只取 `reqwidth`，
            #   而映射后 `minsize`（R657 加的 内容宽×1.15+80）生效 ⇒ 两次尺寸不一致
            #   ⇒ `after(80)` 的二次定位会移动窗口 ⇒ 用户看到「打开新窗口时弹一下」。
            _wmin, _hmin = 1, 1
            try:
                _ms = newest.wm_minsize()
                _wmin = int(_ms[0]) or 1
                _hmin = int(_ms[1]) or 1
            except Exception:
                pass
            w = max(newest.winfo_width(), newest.winfo_reqwidth(), _wmin)
            h = max(newest.winfo_height(), newest.winfo_reqheight(), _hmin)
            nx = cx - w // 2
            ny = cy - h // 2
            newest.geometry(f"+{nx}+{ny}")
            cur_right = nx - gap
            row_y = ny
            for old in reversed(popups[:-1]):
                old.update_idletasks()
                # [R659] 同上：旧弹窗也要并入 `minsize`，否则它们也会跳一次。
                _owmin, _ohmin = 1, 1
                try:
                    _oms = old.wm_minsize()
                    _owmin = int(_oms[0]) or 1
                    _ohmin = int(_oms[1]) or 1
                except Exception:
                    pass
                ow = max(old.winfo_width(), old.winfo_reqwidth(), _owmin)
                oh = max(old.winfo_height(), old.winfo_reqheight(), _ohmin)
                ox = cur_right - ow
                if ox < rx - gap:
                    row_y = ny + h + gap
                    cur_right = nx + w + gap
                    ox = cur_right - ow
                old.geometry(f"+{ox}+{row_y}")
                cur_right = ox - gap
        except Exception:
            pass

    def _relayout_popups(self):
        """Re-arrange the surviving popups after one is closed: the newest one
        slides into the center, the rest follow to its left."""
        alive = []
        for w in getattr(self, "_open_windows", []):
            try:
                if w.winfo_exists():
                    alive.append(w)
            except Exception:
                pass
        if not alive:
            self._open_windows = []
            return
        self._open_windows = alive
        self._layout_popups(alive)

    def _place_centered(self, top, w: int, h: int):
        """把独立 Toplevel 定位到主窗口中心（跟随窗口所在显示器，
        副屏时弹窗不落回主屏）。副屏在主屏左侧时坐标可为负——不能钳制到 0。"""
        try:
            rx = self.root.winfo_rootx()
            ry = self.root.winfo_rooty()
            rw = max(self.root.winfo_width(), self.root.winfo_reqwidth())
            rh = max(self.root.winfo_height(), self.root.winfo_reqheight())
            x = rx + (rw - w) // 2
            y = ry + (rh - h) // 2
            top.geometry(f"{w}x{h}+{x}+{y}")
        except Exception:
            pass

    def _center_window(self, win: tk.Toplevel, mode: str = "question"):
        """Position a popup. The newly triggered popup sits dead center of the
        screen; previously open popups are shifted to its left, right edge
        hugging the newest one, oldest furthest away. When a popup would run
        off the left edge it wraps to a new row below the newest popup (right
        edge of the screen), so popups never overlap.
        `mode` is kept for compatibility ('question'/'display' behave the same)."""
        try:
            win.update_idletasks()
            # live tracked popups, excluding this one and duplicates
            alive = []
            for x in getattr(self, "_open_windows", []):
                if x is win:
                    continue
                try:
                    if x.winfo_exists():
                        alive.append(x)
                except Exception:
                    pass
            self._open_windows = alive + [win]
            self._layout_popups(self._open_windows)
            # when this popup is closed (any way: buttons, X, destroy), the
            # survivors slide back to center. <Destroy> 冒泡：子控件销毁
            # （如详情切换「查看代码」重建效果框）不触发重排，只认 win 本体
            def _on_destroy(_e=None):
                if _e is not None and getattr(_e, "widget", None) is not win:
                    return
                self.root.after(10, self._relayout_popups)
            win.bind("<Destroy>", _on_destroy, add="+")
        except Exception:
            pass

    def _show_zone_dialog(self, title: str, cards: list):
        """Popup showing all cards in a zone (e.g. waiting room) as images.
        网格直接排布、弹窗按内容自适应高度——不设固定高度/滚动条，
        全部内容完整显示，关闭按钮在网格下方居中。
        裏向き（face_down）标识物显示卡背/「裏向き」占位，不显示卡面与卡名。"""
        if not cards:
            return
        win = self._popup(title)
        frame = tk.Frame(win, bg="#1a1d24")
        frame.pack(fill="both", expand=True, padx=10, pady=8)
        tk.Label(frame, text=f"{title}（{len(cards)} 张，从上到下为堆叠顺序）", bg="#1a1d24",
                 fg="#e8c35a", font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(pady=(0, 6))
        per_row, size = self._grid_metrics(len(cards))
        grid = tk.Frame(frame, bg="#1a1d24")
        grid.pack(fill="both", expand=True)
        for i, ci in enumerate(cards):
            cell = tk.Frame(grid, bg="#2d3342", bd=1, relief="groove")
            cell.grid(row=i // per_row, column=i % per_row, padx=4, pady=4, sticky="n")
            if getattr(ci, "face_down", False):
                # 里侧卡：卡背图（有 assets/cardback.png 时），否则「裏向き」占位；
                # 不显示卡面/卡名，右键不打开详情（信息保密）
                cb = self._card_back_photo(width=size)
                if cb:
                    lbl = tk.Label(cell, image=cb, bg="#2d3342")
                    cell.image = cb
                    self._keep(cb)
                else:
                    lbl = tk.Label(cell, text="裏向き", bg="#2d3342", fg="#8a94a8",
                                   width=max(9, size // 8), height=max(6, size // 14))
                lbl.pack()
                tk.Label(cell, text="裏向き", bg="#2d3342", fg="#8a94a8",
                         font=("Microsoft YaHei", max(SZ(8), 6))).pack()
            else:
                photo = self._photo(ci.card_id, size)
                if photo:
                    lbl = tk.Label(cell, image=photo, bg="#2d3342")
                    cell.image = photo
                    self._keep(photo)
                else:
                    lbl = tk.Label(cell, text=ci.card.name[:8], bg="#2d3342", fg="#e8e8ea",
                                   width=max(9, size // 8), height=max(6, size // 14))
                lbl.pack()
                # 卡名自适应字号：size 宽内单行放下（长名缩字号，过小省略）
                fam_, fsz_, short_ = self._fit_name_font(ci.card.name, size)
                tk.Label(cell, text=short_ or ci.card.name, bg="#2d3342", fg="#9aa0ad",
                         font=(fam_, fsz_), justify="left", anchor="w").pack(fill="x")
                # right-click a card in the zone dialog to view its full detail
                for w in (cell, lbl):
                    w.bind("<Button-3>",
                           lambda e, c=ci: self._show_card_detail(c,
                                                                  return_to=(e.x_root, e.y_root)))
        close_btn = tk.Button(frame, text="关闭", command=win.destroy, bg="#39415a", fg="#e8e8ea",
                              bd=0, padx=22, pady=6,
                              font=("Microsoft YaHei", max(SZ(11), 7)))
        close_btn.pack(pady=8)
        self._show_popup(win)
        # 左键点击区域打开弹窗：把鼠标移到关闭按钮（看完可直接关闭）
        def _warp_zone():
            try:
                win.update_idletasks()
                gx = close_btn.winfo_rootx() + close_btn.winfo_width() // 2
                gy = close_btn.winfo_rooty() + close_btn.winfo_height() // 2
                try:
                    import ctypes
                    ctypes.windll.user32.SetCursorPos(int(gx), int(gy))
                except Exception:
                    win.warp_pointer(gx - win.winfo_rootx(),
                                     gy - win.winfo_rooty())
            except Exception:
                pass
        _warp_zone()
        self.root.after(120, _warp_zone)

    def _show_card_dialog(self, title: str, infos: list, min_sel: int, max_sel: int,
                          allow_none: bool = True, single: bool = False,
                          extra_title: str = "", extra_infos: list = None):
        """Popup dialog showing all candidate cards as images for selection.
        `extra_infos` renders a read-only strip below the candidates (e.g. the
        clock cards that stay after a level-up) so the player can decide with
        full information."""
        if not infos:
            self._deliver([])
            return
        if self.auto_pick:
            # automated test mode: pick the first N required cards
            n = min(max_sel, max(min_sel, 1))
            self._deliver(list(range(min(n, len(infos)))))
            return
        win = self._popup((self._pending_data or {}).get("src_title") or "选择卡牌")
        # 非模态：弹窗期间仍可点击主界面查看其他区域（时计区/休息区等）
        frame = tk.Frame(win, bg="#1a1d24")
        frame.pack(fill="both", expand=True, padx=10, pady=8)
        tk.Label(frame, text=title, bg="#1a1d24", fg="#ffffff",
                 font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(pady=(0, 6))
        grid = tk.Frame(frame, bg="#1a1d24")
        grid.pack()
        selected: set = set()
        cells = []
        per_row, size = self._grid_metrics(len(infos))
        for i, info in enumerate(infos):
            cell = tk.Frame(grid, bg="#2d3342", highlightthickness=2,
                            highlightbackground="#3a4152")
            cell.grid(row=i // per_row, column=i % per_row, padx=4, pady=4, sticky="n")
            photo = self._photo(info["id"], size)
            if photo:
                lbl = tk.Label(cell, image=photo, bg="#2d3342")
                cell.image = photo
                self._keep(photo)
            else:
                lbl = tk.Label(cell, text=info["name"][:8], bg="#2d3342", fg="#e8e8ea",
                               width=max(9, size // 8), height=max(6, size // 14))
            lbl.pack()
            fam_, fsz_, short_ = self._fit_name_font(info["name"], size)
            nm_lbl = tk.Label(cell, text=short_ or info["name"], bg="#2d3342", fg="#9aa0ad",
                              font=(fam_, fsz_), justify="left", anchor="w")
            nm_lbl.pack(fill="x")
            pos_lbl = None
            if info.get("pos_label"):
                pos_lbl = tk.Label(cell, text=info["pos_label"], bg="#2d3342", fg="#e8c35a",
                                   font=("Microsoft YaHei", max(SZ(11), 7), "bold"))
                pos_lbl.pack()
            cells.append(cell)

            def toggle(i=i, cell=cell):
                if i in selected:
                    selected.discard(i)
                    cell.configure(highlightbackground="#3a4152")
                elif len(selected) < max_sel:
                    if single:
                        selected.clear()
                        for j, c in enumerate(cells):
                            if j != i:
                                c.configure(highlightbackground="#3a4152")
                    selected.add(i)
                    cell.configure(highlightbackground="#e8c35a")
                else:
                    self.root.bell()

            for w in (cell, lbl, nm_lbl, pos_lbl):
                if w is None:
                    continue
                w.bind("<Button-1>", lambda e, t=toggle: t())
                w.bind("<Button-3>",
                       lambda e, info=info, cell=cell: self._show_card_detail_by(
                           info["id"], info["name"], return_to=(
                               cell.winfo_rootx() + cell.winfo_width() // 2,
                               cell.winfo_rooty() + cell.winfo_height() // 2)))
        if extra_infos:
            tk.Label(frame, text=extra_title, bg="#1a1d24", fg="#9aa0ad",
                     font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(pady=(10, 2))
            xgrid = tk.Frame(frame, bg="#1a1d24")
            xgrid.pack()
            for xi, info in enumerate(extra_infos):
                xcell = tk.Frame(xgrid, bg="#262b36", bd=1, relief="groove")
                xcell.grid(row=0, column=xi, padx=3, pady=3, sticky="n")
                xphoto = self._photo(info["id"], 88)
                if xphoto:
                    xl = tk.Label(xcell, image=xphoto, bg="#262b36")
                    xcell.image = xphoto
                    self._keep(xphoto)
                else:
                    xl = tk.Label(xcell, text=info["name"][:8], bg="#262b36",
                                  fg="#9aa0ad", width=11, height=6)
                xl.pack()
                _nf7, _ns7, _nsh7 = self._fit_name_font(info["name"], 88)
                tk.Label(xcell, text=_nsh7 or info["name"], bg="#262b36", fg="#7a8090",
                         font=(_nf7, _ns7)).pack()
                for w in (xcell, xl):
                    w.bind("<Button-3>",
                           lambda e, info=info: self._show_card_detail_by(
                               info["id"], info["name"], return_to=(e.x_root, e.y_root)))
        btns = tk.Frame(frame, bg="#1a1d24")
        btns.pack(pady=8)

        def confirm():
            if len(selected) < min_sel:
                self.root.bell()
                return
            win.destroy()
            self._deliver(sorted(selected))

        def cancel():
            win.destroy()
            self._deliver([])

        tk.Button(btns, text=f"确认（选 {min_sel}-{max_sel} 张）", command=confirm,
                  bg="#e8c35a", fg="#1a1d24", bd=0, padx=16, pady=6,
                  font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(side="left", padx=8)
        if allow_none:
            tk.Button(btns, text="不选/取消", command=cancel, bg="#39415a", fg="#e8e8ea",
                      bd=0, padx=16, pady=6).pack(side="left", padx=8)
        # closing via X = cancel selection (never deadlock)
        win.protocol("WM_DELETE_WINDOW", cancel)
        self._show_popup(win)

    # ------------------------------------------------------------------ interaction
    def _grid_metrics(self, n: int):
        """按卡牌数量动态决定 每行张数 与 卡图宽度，避免窗口过高、按钮出屏。"""
        if n <= 5:
            return 5, 112
        if n <= 10:
            return 5, 96
        if n <= 18:
            return 6, 84
        return 8, 72

    def _slot_clicked(self, key: str, i: int):
        if not hasattr(self, "_pending_data"):
            return
        p = self._pending_data
        t = p["type"]
        # [R819] 位置选择：点高亮的枞位即确认（无弹窗）
        if t == "pospick":
            _pos = {"my_front": i, "my_back": i + 3}.get(key)
            if _pos is None:
                return
            _allow = [x.get("pos") for x in (p.get("positions") or [])]
            if _pos not in _allow:
                self.hint.configure(text=f"{_POS_NAMES.get(_pos, _pos)}：不可选（请点高亮枞位）")
                return
            self._clear_slot_highlight()
            self._deliver(_pos)
            return
        if t == "main":
            pos = {"my_front": i, "my_back": i + 3}.get(key)
            if pos is None:
                return
            if self._main_sel_hand is not None:
                if p["stage"][pos] is not None:
                    # target occupied: confirm before overwriting
                    self._flash_slot(key, i)
                    self.hint.configure(text="该位置已有角色：")
                    self._clear_actions()
                    self._buttons([("覆盖放置", "primary",
                                    lambda: self._deliver({"action": "play", "hand": self._main_sel_hand, "pos": pos})),
                                   ("取消", None, lambda: self._render_pending(self._pending_data))])
                    return
                self._deliver({"action": "play", "hand": self._main_sel_hand, "pos": pos})
                return
            if self._move_from is not None:
                if self._move_from == pos:
                    # click the same slot again cancels move mode
                    self._move_from = None
                    self._clear_slot_highlight()
                    self.hint.configure(text="已取消移动")
                    self._render_pending(self._pending_data)
                    return
                self._deliver({"action": "move", "from": self._move_from, "to": pos})
                return
            # 快照兜底：弹窗快照（pending 的 stage/acts）可能落后于已渲染
            # 棋盘——联机时 play/act 后本地旧快照里刚上场的角色缺失，点击
            # 会误判为空位/无能力。用最近一次渲染的镜像 _last_me 补齐，
            # 保证点击选中框与起效果按钮始终可用
            stage_pos = p["stage"][pos]
            acts = self._main_acts.get(pos)
            if (stage_pos is None or not acts) and self._last_me is not None:
                ci = self._last_me.stage.get(pos)
                if ci is not None:
                    if stage_pos is None:
                        stage_pos = self.card_info(ci)
                    if not acts:
                        acts = []
                        for idx, ab in enumerate(ci.card.abilities):
                            if ab.kind == "act":
                                acts.append({"pos": pos, "idx": idx,
                                             "name": ci.card.name,
                                             "text": (ab.text or ab.trigger or "")[:120]})
            # clicking an empty slot with nothing selected: ignore (no move source)
            if stage_pos is None:
                self.hint.configure(text="空位：请先点击手牌放置角色，或点击场上角色进行移动")
                return
            # clicking a stage character: enter move mode; act abilities (if any)
            # are shown as buttons beside it (no separate 移动 button)
            if acts:
                self._flash_slot(key, i)
                self.hint.configure(text=f"{stage_pos['name']} 的能力（点击使用，再点本格取消移动）：")
                self._clear_actions()
                shown = acts[:6]
                for n, a in enumerate(shown, 1):
                    # 按钮文本剥【起】标记与费用段（同卡多条起效果费用常相同，
                    # 显示正文开头才能区分是哪一条）
                    try:
                        from .abilities import _choice_text as _ctxt
                        label = _ctxt(a.get("text") or "使用能力", 26)
                    except Exception:
                        label = (a.get("text") or "使用能力")[:24]
                    self._buttons([(f"{n}. {label}", "primary",
                                    lambda a=a: self._deliver({"action": "act", "pos": pos, "idx": a["idx"]}))],
                                  vertical=True)
                if len(acts) > 6:
                    self._buttons([(f"…另有 {len(acts) - 6} 个能力（右键查看）", None, lambda: None)],
                                  vertical=True)
                self._buttons([("取消", None, lambda: self._render_pending(self._pending_data))],
                              vertical=True)
            self._enter_move(key, i)
            return
        if t == "attack":
            # 攻击 UI 只允许出现在「本玩家攻击阶段」。本玩家结束攻击或回合
            # 切到对方后，旧的 attack pending 与 _attackers 仍留在 UI（新 snap
            # /新请求不会清除它们），否则在等待/对方回合点击己方站立前排会把
            # 过期攻击者当成「可以攻击」再次弹出确认或直接攻击（Bug B）。
            # 权威状态取最近一次渲染：本地 _last_game 是同一 game 对象（实时），
            # 联机是服务器最新 snap 的镜像（phase/turn_player 由服务器下发）。
            _g = getattr(self, "_last_game", None)
            _me = getattr(self, "_last_me", None)
            if _g is not None and _me is not None:
                try:
                    if (getattr(_g, "phase", "") != "attack"
                            or getattr(_g, "turn_player", None) is not _me):
                        return
                except Exception:
                    pass
            pos = {"my_front": i, "my_back": i + 3}.get(key)
            atk = next((a for a in self._attackers if a["pos"] == pos), None)
            if not atk:
                return
            self._flash_slot(key, i)
            if not atk["facing"]:
                # 直接攻击：无对位
                self._deliver({"pos": pos, "type": "direct"})
            else:
                self._show_attack_confirm_dialog(atk, pos)

    def _slot_right_clicked(self, key: str, i: int, rx: int = None, ry: int = None):
        """Right-click a stage slot: show the card's full art + effect text.
        rx/ry = 点击位置（关闭详情后鼠标返回该处）。"""
        g = getattr(self, "_last_game", None)
        if g is None:
            return
        pos = {"my_front": i, "my_back": i + 3, "opp_front": i, "opp_back": i + 3}.get(key)
        if pos is None:
            return
        # 用渲染时的 me/opp（联机时我可能是 players[1]），不能固定取 players[0]
        me = getattr(self, "_last_me", None)
        opp = getattr(self, "_last_opp", None)
        if me is None:
            me = g.players[0]
        if opp is None:
            opp = g.players[1]
        p = me if key.startswith("my") else opp
        ci = p.stage[pos]
        if ci is not None:
            self._show_card_detail(ci,
                                   return_to=(rx, ry) if rx is not None else None)

    def _enter_move(self, key, i):
        pos = {"my_front": i, "my_back": i + 3}.get(key)
        self._move_from = pos
        self._flash_slot(key, i)
        self.hint.configure(text="移动模式：点击其他格子自动换位/移动，再点本格取消")

    def _flash_slot(self, key, i):
        # 单选语义：每次点选先清掉所有旧黄框，再亮当前格
        # （旧实现只加亮——多次点不同角色/有能力的角色时场上黄框叠加不消）
        self._clear_slot_highlight()
        frames = self.my_frames if key.startswith("my") else self.opp_frames
        f = frames.get(key, [])
        if 0 <= i < len(f):
            f[i].configure(highlightbackground="#e8c35a", highlightcolor="#e8c35a")
    def _clear_slot_highlight(self):
        """攻击高亮清除：恢复默认边框色；有标识物（マーカー）的角色格子
        保持紫色边框（与 _render_stage_row 的标记一致）。"""
        for frames in (self.my_frames, self.opp_frames):
            for key, fl in frames.items():
                chars = getattr(self, "_slot_chars", {}).get(key) or []
                for i, f in enumerate(fl):
                    ci = chars[i] if i < len(chars) else None
                    if ci is not None and getattr(ci, "markers", None):
                        f.configure(highlightbackground="#a78bfa")
                    else:
                        f.configure(highlightbackground="#3a4152")

    def _render_pos_pick(self, p: dict):
        # [R819] 位置选择：提示 + **多格高亮**（`_flash_slot` 是单选语义，不能直接用）。
        self.hint.configure(text=p.get("prompt") or "请点击舞台枞位")
        self._clear_actions()
        self._clear_slot_highlight()
        _allow = {x.get("pos") for x in (p.get("positions") or [])}
        for _pz in _allow:
            if _pz is None or not (0 <= _pz <= 4):
                continue
            _k, _i = ("my_front", _pz) if _pz < 3 else ("my_back", _pz - 3)
            _fl = (self.my_frames.get(_k) or [])
            if 0 <= _i < len(_fl):
                try:
                    _fl[_i].configure(highlightbackground="#e8c35a",
                                      highlightcolor="#e8c35a")
                except Exception:
                    pass

    def _hand_right_clicked(self, idx: int, rx: int = None, ry: int = None):
        """Right-click a hand card: show full art + effect.
        rx/ry = 点击位置（关闭详情后鼠标返回该处）。"""
        g = getattr(self, "_last_game", None)
        if g is None:
            return
        me = getattr(self, "_last_me", None)
        p = me if me is not None else g.players[0]
        if 0 <= idx < len(p.hand):
            self._show_card_detail(p.hand[idx],
                                   return_to=(rx, ry) if rx is not None else None)

    def _hand_clicked(self, idx: int):
        if not hasattr(self, "_pending_data"):
            return
        p = self._pending_data
        t = p["type"]
        if t == "main":
            hand = self._main_hand
            if idx >= len(hand):
                return
            c = hand[idx]
            if c["type"] == "event":
                self._move_from = None
                self._clear_slot_highlight()
                self._deliver({"action": "event", "hand": idx})
            elif c["type"] == "character":
                self._move_from = None
                self._clear_slot_highlight()
                if self._main_sel_hand == idx:
                    self._main_sel_hand = None   # click again to cancel
                    self.hint.configure(text="已取消选择")
                else:
                    self._main_sel_hand = idx
                    self.hint.configure(text=f"已选 {c['name']}：点击场上位置放置（可覆盖）")
                self._render_hand_pending()
            return
        if t == "climax":
            # single selection: only climax cards may be picked
            if 0 <= idx < len(p["cards"]) and p["cards"][idx]["type"] == "climax":
                self._selecting_hand = {idx: p["cards"][idx]}
            else:
                self._selecting_hand = {}
        elif t in ("clock", "counter"):
            # single selection: reset then pick
            self._selecting_hand = {idx: p["cards"][idx]} if 0 <= idx < len(p["cards"]) else {}
        elif t in ("mulligan", "main"):
            # multi-select toggle
            if idx in self._selecting_hand:
                del self._selecting_hand[idx]
            elif "cards" in p and 0 <= idx < len(p["cards"]):
                self._selecting_hand[idx] = p["cards"][idx]
        else:
            # phases without hand selection (attack/encore/etc.): ignore clicks
            return
        self._render_hand_pending()

    def _render_hand_pending(self):
        # re-render hand to show selection highlight
        # 联机时 _last_game 是投影镜像（无 is_ai 标记），用 _last_game 找“非AI玩家”
        # 会取到对手镜像（手牌为空）导致手牌卡图全部消失；手牌内容未变，直接
        # 重渲染最近一次的手牌列表即可（本地/联机均正确）。
        if getattr(self, "_last_hand", None) is not None:
            self._render_hand(self._last_hand)

    def _sel(self):
        return list(self._selecting_hand.keys())

    def _first_sel(self):
        s = self._sel()
        return s[0] if s else None

    # ------------------------------------------------------------------ actions & deliver
    def _clear_actions(self):
        actions = getattr(self, "actions", None)
        if actions is None:
            return
        for w in actions.winfo_children():
            w.destroy()

    def set_restart_enabled(self, enabled: bool):
        """对局结束后启用「重开」按钮（对局中禁用防误触）。"""
        try:
            self._restart_btn.configure(state="normal" if enabled else "disabled")
        except Exception:
            pass

    def _fit_name_font(self, text: str, width_px: int):
        """弹窗カード名の自适应：width_px 内に 1 行で収まるようフォントを縮小
        （折り返しはせず、最小 5pt まで。それでも収まらなければ末尾省略）。"""
        fam = "Microsoft YaHei"
        base = max(SZ(11), 7)
        w = max(int(width_px), 40)
        if _tkfont.Font(family=fam, size=base).measure(text or "") <= w:
            return fam, base, None
        lo, hi = 5, base
        best = 5
        while lo <= hi:
            mid = (lo + hi) // 2
            if _tkfont.Font(family=fam, size=mid).measure(text or "") <= w:
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1
        if _tkfont.Font(family=fam, size=best).measure(text or "") <= w:
            return fam, best, None
        # 5pt でも収まらない長名：末尾省略（アンカー left 表示）
        t = text or ""
        while t and _tkfont.Font(family=fam, size=5).measure(t + "…") > w:
            t = t[:-1]
        return fam, 5, (t + "…") if t else (text or "")[:1]

    def _buttons(self, specs, vertical: bool = False):
        if vertical:
            # stack top-to-bottom, full width, so many ability buttons fit in place
            for spec in specs:
                if len(spec) == 2:
                    text, cb = spec
                    cls = None
                else:
                    text, cls, cb = spec
                b = tk.Button(self.actions, text=text, command=cb, bg="#39415a", fg="#e8e8ea",
                              activebackground="#485174", bd=0, padx=10, pady=4,
                              font=("Microsoft YaHei", max(SZ(11), 7)),
                              wraplength=max(SZ(230), 120), justify="left", anchor="w")
                if cls == "primary":
                    b.configure(bg="#e8c35a", fg="#1a1d24", activebackground="#f0d070")
                b.pack(fill="x", pady=1)
                self._keep(b)
            return
        for spec in specs:
            if len(spec) == 2:
                text, cb = spec
                cls = None
            else:
                text, cls, cb = spec
            b = tk.Button(self.actions, text=text, command=cb, bg="#39415a", fg="#e8e8ea",
                          activebackground="#485174", bd=0, padx=12, pady=5,
                          font=("Microsoft YaHei", max(SZ(11), 7)))
            if cls == "primary":
                b.configure(bg="#e8c35a", fg="#1a1d24", activebackground="#f0d070")
            b.pack(side="left", padx=4)
            self._keep(b)

    def _show_actions_buttons(self, specs):
        self._clear_actions()
        self._buttons(specs)

    def _deliver(self, result):
        # a decision was submitted: any reveal popups close together with the
        # dialog that produced the answer (效果处理窗一同关闭)
        for w in list(getattr(self, "_display_windows", [])):
            try:
                if w.winfo_exists():
                    w.destroy()
            except Exception:
                pass
        self._display_windows = []
        self._clear_actions()
        self._clear_slot_highlight()
        # diagnostic: an answer whose type does not match the pending decision
        # means a stale dialog/button raced ahead of the engine's current _wait
        p = getattr(self, "_pending_data", None)
        if p is not None:
            t = p["type"]
            ok = (result is None
                  or (t in ("mulligan", "choose", "levelup", "confirm_flipped")
                      and isinstance(result, (list, tuple)))
                  or (t in ("clock", "climax", "counter", "openpos", "pospick", "choose_number")
                      and isinstance(result, (int, list, tuple)))
                  or (t in ("main", "attack") and isinstance(result, dict))
                  or (t in ("encore", "yesno") and isinstance(result, bool))
                  or (t in ("option", "encore_order") and isinstance(result, int))
                  or (t == "exchange" and (result is None or isinstance(result, dict)))
                  or (t == "damage" and isinstance(result, (list, tuple)))
                  or (t in ("reveal", "reorder") and isinstance(result, int))
            or (t == "seqorder" and isinstance(result, (list, tuple))))
            if not ok:
                print(f"[RACE] pending={t} deliver={result!r}")
                try:
                    import traceback
                    traceback.print_stack(limit=8)
                except Exception:
                    pass
        # 主阶段提交（play/move/act/event/end）后立即复位进行中的交互选择
        # （_move_from / _main_sel_hand）：引擎会在每次操作后重建新的 main
        # pending；若这两个状态残留，_render_pending 会把新 main 弹窗当作
        # 「玩家正在交互」直接丢弃（见其 skip 分支）—— 面板/提示/能力按钮
        # 停留在操作前的旧快照（移动/换位后旧槽的占位信息、选中框、按钮区
        # 残留；act 的选目标子决策弹窗也会被一并丢弃导致引擎等待永不返回）。
        # 复位后引擎重建的 main pending 能正常渲染，旧面板随之被清空重建。
        if isinstance(result, dict) and p is not None and p.get("type") == "main":
            self._move_from = None
            self._main_sel_hand = None
        self.result_q.put(result)

    def _keep(self, obj):
        if not hasattr(self, "_keep_list"):
            self._keep_list = []
        self._keep_list.append(obj)
        if len(self._keep_list) > 500:
            self._keep_list = self._keep_list[-350:]


# ===========================================================================
# Deck editor
# ===========================================================================
class _ParseInfoBox(tk.Frame):
    """卡牌库解析信息栏：只读 Text 框，内容超出框高时鼠标滚轮滑动查看
    （与卡牌详情效果框同风格，无滚动条）；configure(text=...)/cget("text")
    兼容原 tk.Label 接口，调用方（_update_jp_parse_label/_update_ban_label）
    无需改动。固定框高 _MAX_H 行：系列卡盒多时（如 BanG Dream 6+ 行）
    不再截断。"""

    _MAX_H = 3

    def __init__(self, parent, **kw):
        kw.setdefault("bg", "#242936")
        super().__init__(parent, **kw)
        self._txt = tk.Text(self, bg="#242936", fg="#9aa0ad",
                            font=("Microsoft YaHei", max(SZ(8), 6)),
                            wrap="char", bd=0, highlightthickness=0,
                            height=self._MAX_H, cursor="arrow",
                            state="disabled", takefocus=0)
        self._txt.pack(side="left", fill="both", expand=True)

    def configure(self, **kw):
        if "text" in kw:
            t = kw.pop("text")
            self._txt.configure(state="normal")
            self._txt.delete("1.0", "end")
            if t:
                self._txt.insert("1.0", t)
            self._txt.configure(state="disabled")
            self._txt.yview_moveto(0)   # 新内容回到顶部
        if kw:
            super().configure(**kw)

    def apply_scale(self):
        """缩放档位变化后更新字体（卡组编辑器不整体重建，SZ() 构建值不会
        自动跟随 UI_SCALE 变化——窗口缩放后组件保持旧档位）。"""
        try:
            self._txt.configure(font=("Microsoft YaHei", max(SZ(8), 6)))
        except Exception:
            pass

    def cget(self, key):
        if key == "text":
            return self._txt.get("1.0", "end-1c")
        return super().cget(key)


class DeckEditor:
    """Graphical deck builder: browse the card pool as card images (click to
    add, right-click for detail), the deck area shows 50 slots; limits:
    50 cards total, 8 climaxes, 4 copies of the same card (禁限表「限制X」
    可收窄；本地 DeckLimit 信息不处理)."""

    # 卡 id → 官网系列 eid 映射缓存（jp_data/*.json 文件集签名失效）：
    # 同 set 前缀的多个预组（TD+）卡盒按 eid 分开显示与过滤
    _card_eid_cache = None
    _card_eid_sig = None

    @classmethod
    def _card_eid_map(cls) -> Dict[str, int]:
        """jp_data/*.json → {card_id: eid}；下载新系列后（文件集变化）自动重建。

        [JP345] 加**磁盘缓存** `jp_data/.card_eid_map.json`：原实现每次冷启动都要把
        136 个 json 全读一遍（实测 **998ms**），而这份映射只在「新增/重写 json」时变化
        ⇒ 用 `(文件名, mtime, size)` 签名落盘，命中时只读一个小 json（实测 ~20ms）。
        签名含 mtime/size：`_fix_stale_json.py` 回写同名文件时会自动失效。
        """
        try:
            from ws.jp_import import _JP_DATA_DIR as _d
            files = sorted(f for f in os.listdir(_d)
                           if f.endswith(".json") and f[:-5].isdigit())
        except Exception:
            return {}
        sig = []
        for fn in files:
            try:
                _st = os.stat(os.path.join(_d, fn))
                sig.append([fn, int(_st.st_mtime), int(_st.st_size)])
            except Exception:
                sig.append([fn, 0, 0])
        _cache_path = os.path.join(_d, ".card_eid_map.json")
        if cls._card_eid_cache is not None and cls._card_eid_sig == sig:
            return cls._card_eid_cache
        # 磁盘缓存命中（签名一致）⇒ 直接复用
        try:
            if os.path.isfile(_cache_path):
                with open(_cache_path, encoding="utf-8") as fh:
                    _blob = json.load(fh)
                if _blob.get("sig") == sig and isinstance(_blob.get("map"), dict):
                    cls._card_eid_cache = {k: int(v) for k, v in _blob["map"].items()}
                    cls._card_eid_sig = sig
                    return cls._card_eid_cache
        except Exception:
            pass
        m: Dict[str, int] = {}
        for fn in files:
            eid = int(fn[:-5])
            try:
                data = json.load(open(os.path.join(_d, fn), encoding="utf-8"))
            except Exception:
                continue
            for d in data:
                cid = (d.get("card_id") or "").strip()
                if cid:
                    m[cid] = eid
        cls._card_eid_cache, cls._card_eid_sig = m, sig
        # 落盘（失败不影响功能）
        try:
            with open(_cache_path, "w", encoding="utf-8") as fh:
                json.dump({"sig": sig, "map": m}, fh, ensure_ascii=False)
        except Exception:
            pass
        return m

    @classmethod
    def _official_set_name(cls, sk: str, kd: str) -> str:
        """(set_key, kind) → 官网 expansion 名（原样，含 [TD+]/[ID] 前缀），
        与卡盒下拉选项一致；无映射返回空（调用方回退 CN 名/编号）。
        main 主系列多 eid 时取实际主盒名（卡数最多者）。"""
        try:
            from ws.jp_import import load_series_prefix_map, load_jp_expansion_names
            pm = load_series_prefix_map()
            exn = load_jp_expansion_names()
            es = (pm.get(sk.upper()) or {}).get(kd) or []
            if kd == "main" and len(es) > 1:
                return cls._main_box_name(sk, es, exn)
            for e in es:
                nm = (exn.get(str(e)) or {}).get("name")
                if nm:
                    return nm
        except Exception:
            pass
        return ""

    # PR 卡盒（跨系列全集）：官网 eid 11/12/13 = PRカード【WS/W/Sサイド】
    _PR_BOX_EIDS = (11, 12, 13)

    _pr_box_cache = None      # [R726] 缓存字段
    @classmethod
    def _pr_box_eids(cls) -> List[int]:
        """官网 PR 卡盒 eid：以官网项目名（PRカード【…】开头）为准，索引缺失时
        回退常量 11/12/13。PR 卡盒**含全部系列**（共 4042 张，量大），现抓取改走
        `import_pr_series` 按系列精拉；此函数保留供全集统计/核对。"""
        if cls._pr_box_cache is not None:      # [R726] 命中缓存直接返回（避免反复读盘）
            return cls._pr_box_cache
        try:
            from ws.jp_import import load_jp_expansion_names
            en = load_jp_expansion_names() or {}
            ids = sorted(int(k) for k, v in en.items()
                         if str(k).isdigit()
                         and str((v or {}).get("name") or "").startswith("PRカード"))
            if ids:
                cls._pr_box_cache = ids
                return ids
        except Exception:
            pass
        cls._pr_box_cache = list(cls._PR_BOX_EIDS)
        return cls._pr_box_cache

    _pr_pfx_cache = None
    _pr_pfx_sig = None

    def _pr_prefixes(self) -> set:
        """有 PR 卡的系列番号集合（大写）。两处并集：
        ① 本地卡池中含 `-P<数字>` 编号的卡（已下载的 PR）；
        ② 官网 PR 名单（pr_cards.json → ws_client._pr_info）——即使该系列 PR 尚未
        下载也列出「PRカード」项，否则用户没有抓取入口。
        随卡池版本 + PR 名单长度缓存（切换系列时频繁调用）。"""
        try:
            import ws_client as _W
            sig = (getattr(_W, "_cards_version", -1),
                   len(getattr(_W, "_pr_numbers", None) or ()), id(self.cards))
        except Exception:
            sig = (-1, 0, 0)
        if self._pr_pfx_cache is not None and self._pr_pfx_sig == sig:
            return self._pr_pfx_cache
        pfx: set = set()
        try:
            import ws_client as _W
            for num in (getattr(_W, "_pr_numbers", None) or ()):
                if "/" in str(num):
                    pfx.add(str(num).split("/")[0].upper())
        except Exception:
            pass
        try:
            for cid in self.cards:
                if "/" in cid and re.search(r"-P\d", cid):
                    pfx.add(cid.split("/")[0].upper())
        except Exception:
            pass
        self._pr_pfx_cache = pfx
        self._pr_pfx_sig = sig
        return pfx

    @classmethod
    def _main_box_name(cls, sk: str, mains: list, exn: dict) -> str:
        """主系列多 eid（mains）时的官网名：取该前缀下卡数最多的 eid（实际
        主盒）。避免先导/纪念套装等小盒名顶替——GIM/W124 main=[496,514]：
        496=EXPO開催記念セット(5张) vs 514=学園アイドルマスター主盒(272张)。"""
        try:
            em = cls._card_eid_map()
            cnt: dict = {}
            # 卡 id 形如 'GIM/W124-001a'：set key 'GIM/W124' 后接 '-'（非 '/'）
            pre = sk.upper() + "-"
            for cid, e in em.items():
                if cid.startswith(pre):
                    cnt[e] = cnt.get(e, 0) + 1
            best = max(mains, key=lambda e: cnt.get(e, 0))
        except Exception:
            best = mains[0]
        return (exn.get(str(best)) or {}).get("name") or ""

    @staticmethod
    def _ui_busy(seconds: float = 1.5) -> None:
        """UI 关键渲染期：让后台卡图解码线程让路（见 ws.gdi_image.set_ui_busy）。

        卡图预取用 4 个后台线程并行解码，解码路径里的 PNG 打包/缩放长时间持
        GIL；主线程一构建编辑器（40 格卡图 + 系列名扫描 + 卡组槽）就被反复
        抢占——实测本进程首次点「卡组编辑」界面 7~11s 才出来（无竞争约 0.5s）。
        渲染期间置位让路标志，渲染结束（deadline 到期）后台继续解码。
        """
        try:
            from ws.gdi_image import set_ui_busy
            set_ui_busy(seconds)
        except Exception:
            pass

    MAX_CARDS = 50
    MAX_CLIMAX = 8
    MAX_SAME = 4
    POOL_COLS = 8           # card images per row in the pool grid
    POOL_ROWS = 5           # rows per page (8x5 = 40 per page)
    SLOT_COLS = 10          # deck area grid columns (10 per row, 5 rows = 50)
    SLOT_ROWS = 5
    ART_W = 88              # card image width in the pool
    SLOT_ART_W = 72         # art width inside a fixed-size deck slot (larger)

    def __init__(self, app: TkApp, cards: dict, deck_dir: str, on_close=None):
        # 构造期是纯 UI 渲染（40 格卡图 + 系列名扫描 + 卡组槽）：让后台卡图
        # 解码线程让路，避免 GIL 争抢把首次点击拖到 7~11s。窗口只需覆盖构造
        # （_build/_refresh_pool/_refresh_current 各自还会置位）；设太长会把
        # 卡图出现推迟到构造结束后数秒（实测 3.0s → idle 3s 仍是 0 张）
        self._ui_busy(1.0)
        self.app = app
        self.cards = cards
        self.deck_dir = deck_dir
        # [R481] 延迟预热中文效果缓存（「搜索」要按效果文本匹配时用）。
        #   全池冷建实测 3.64 s ⇒ **不能**放在构造期（构造期已 `_ui_busy(1.0)` 让路给
        #   卡图解码），也**不能**放后台线程（`ws/zh_desc.py` 的 `_CTX_*` 是模块级全局态，
        #   并发渲染会串味）⇒ 构造结束后由主循环 `after` 分块推进。
        try:
            self.app.root.after(2500, self._warm_zh_effect_cache)
        except Exception:
            pass
        self.on_close = on_close
        # 禁限表（本地 banlist.json，可点「更新禁限表」从日文官网同步；
        # 只考虑 ネオスタンダード構築 格式：使用不可=禁止 / X種選抜=选拔 /
        # X枚まで使用可=限制）
        try:
            from ws.banlist import load_banlist, build_ban_map
            self._banlist = load_banlist()
            self._ban_fmt = (self._banlist.get("formats") or {}).get("neo") or {}
            self._ban_version = self._banlist.get("version", "无")
            self._ban_map = build_ban_map(self._banlist, "neo")
        except Exception:
            self._banlist = {}
            self._ban_fmt = {}
            self._ban_version = "无"
            self._ban_map = {}
        self._ban_check = True   # 禁限检查开关（默认开启；点击可关闭）
        self.current: List[str] = []
        self.pool_page = 0
        self.pool_filtered: List[str] = []     # card ids matching current filters
        # 后台抓取线程 → 主线程消息队列（Python 3.14 tkinter 禁止后台线程
        # 直接调 after，进度/完成回调统一经队列由 _ui_poll 主线程处理）
        import queue as _queue
        self._ui_q: "_queue.Queue" = _queue.Queue()
        self._poll_after = None
        self._prefetch_pages = 1   # 相邻页预加载页数（翻页前后台解码+预构建
        # PhotoImage → 翻页 0ms 显示；默认 1 页——预取过多会与当前页解码
        # 竞争 GDI+ 串行锁导致翻页卡顿（4 万卡大池下尤为明显）
        self.search_var = tk.StringVar()
        self.series_var = tk.StringVar(value="全部")
        self.type_var = tk.StringVar(value="全部")
        self.color_var = tk.StringVar(value="全部")
        self.level_var = tk.StringVar(value="全部")
        self.rarity_var = tk.StringVar(value="全部")
        self.parse_var = tk.StringVar(value="全部")   # 解析状态：全部 / 未完全解析（jp 卡）
        self.hide_rare_var = tk.BooleanVar(value=False)
        self.name_var = tk.StringVar()
        self._build()
        self._pool_rows = self.POOL_ROWS   # 池动态行数（窗口拉高时增多填满高度）
        self._refresh_filters()
        self._refresh_pool()
        self._refresh_current()
        self.app.root.after(80, self._update_jp_parse_label)
        self.app.root.after(80, self._update_jp_source_btn)
        self.app.root.after(100, self._update_ban_label)
        # size the deck slots + pool cells to fill their areas once layout
        # settles, and re-fit on window resize
        self.app.root.after(60, self._resize_deck_grid)
        self.app.root.after(60, self._resize_pool_grid)
        try:
            # 窗口大小/位置变化（最大化/拖动期间高频触发）：仅尺寸变化才
            # 重建（移动/跨屏不触发——内容不随位置跳变），且防抖合并——
            # 停止变化 120ms 后只重建一次网格。之前每次 <Configure> 都
            # after(80) 两个 _resize，最大化瞬间的 Configure 风暴会连续
            # 重建/调用几百次（每次含 update_idletasks 布局计算），UI 冻结
            self._cfg_after = None
            self._cfg_size = None

            def _on_cfg(e):
                if getattr(e, "widget", None) is not self.app.root:
                    return
                # 最小化/隐藏时不重建（还原后尺寸恢复原值，收敛检测不会重建，
                # 卡图缓存命中 → 无"切回卡顿加载"）
                try:
                    if self.app.root.state() in ("iconic", "withdrawn"):
                        return
                except Exception:
                    pass
                now = (e.width, e.height)
                prev = self._cfg_size
                if prev is not None and prev == now:
                    return   # 仅位置变化（移动/跨屏）→ 不重建
                self._cfg_size = now
                if self._cfg_after is not None:
                    try:
                        self.app.root.after_cancel(self._cfg_after)
                    except Exception:
                        pass
                self._cfg_after = self.app.root.after(120, self._do_resize)

            # [R645] 保存闭包本身：`_close` 会 `unbind`，而复用（R642）后需要重新绑定
            #   —— 否则 `<Configure>` 监听永久失效（用户复现：返回一次后再进编辑器，
            #   改窗口/最大化完全不响应）。
            self._cfg_func = _on_cfg
            self._cfg_bind = self.app.root.bind("<Configure>", _on_cfg, add="+")
        except Exception:
            self._cfg_bind = None
        # 后台抓取消息轮询（主线程处理进度/完成回调）
        self._poll_after = self.app.root.after(150, self._ui_poll)

    def _do_resize(self):
        """防抖后的网格重算（一次完成池+卡组区）。"""
        self._cfg_after = None
        try:
            self._resize_deck_grid()
        except Exception:
            pass
        try:
            self._resize_pool_grid()
        except Exception:
            pass
        # 缩放适配：窗口 resize 后 TkApp._fit_scale_to_window（250ms 防抖）
        # 会更新 UI_SCALE，但卡组编辑器不整体重建（_on_scale_rebuild 对
        # editor 直接 pass）——延时重设 jp 行组件字体/尺寸，覆盖 250ms
        # 之后的 scale 更新（否则缩放后该行组件保持旧档位）
        try:
            self.app.root.after(320, self._apply_jp_row_scale)
        except Exception:
            pass

    def _apply_jp_row_scale(self):
        """缩放后更新"日文新卡"行（解析信息栏+数据源/抓取/更新/禁限表按钮）
        与翻页行按钮的字体/尺寸。编辑器不整体重建，SZ() 构建值不会自动
        跟随 UI_SCALE 变化——窗口缩放后组件保持旧档位，这里统一重设。"""
        try:
            try:
                self.jp_parse_label.apply_scale()
            except Exception:
                pass
            f = ("Microsoft YaHei", max(SZ(11), 7))
            for btn in (self.jp_source_btn, self.jp_fetch_btn,
                        self.jp_update_btn, self.ban_update_btn):
                try:
                    btn.configure(font=f, padx=SZ(14), pady=SZ(5))
                except Exception:
                    pass
            try:
                self.jp_progress_label.configure(
                    font=("Microsoft YaHei", max(SZ(8), 6)))
            except Exception:
                pass
            for btn in getattr(self, "_nav_btns", []) or []:
                try:
                    btn.configure(font=f, padx=SZ(10), pady=SZ(3))
                except Exception:
                    pass
        except Exception:
            pass

    # ------------------------------------------------------------------ series list
    _series_name_cache = None   # (cn_map, en_map, group_map, setnames) from disk

    @classmethod
    def _load_series_names(cls):
        """Self-contained series-name resolution: scan the CN data directory's
        SingleSetData.txt files directly. Independent of ws_client's import
        timing/global state, so the dropdown always shows Chinese names.
        group_map: display name -> set of card-id prefixes (same series may
        span several set codes, e.g. Angel Beats AB/W31 + Kab/W78 + Kab/W102).
        setnames: full prefix ('AB/W31') -> CN set name ('Re:Edit (W31)')."""
        if cls._series_name_cache is not None:
            return cls._series_name_cache
        cn: Dict[str, str] = {}
        en: Dict[str, str] = {}
        groups: Dict[str, set] = {}     # display name -> {prefix, ...}
        setnames: Dict[str, str] = {}   # 'AB/W31' -> 'Re:Edit (W31)'
        # 数据路径跟随 data_paths.json 配置（不内置默认路径；不区分 CN/EN，
        # 本地数据统一为一个目录；未配置则跳过目录扫描，系列名回退官网/编号）
        from ws import load_data_paths
        _dp = load_data_paths()
        en_root = _dp.get("en_cards") or _dp.get("cn_cards") or ""
        cn_root = en_root   # 本地数据统一：CN 系列名读同一目录
        # 1) English names from the EN folder structure
        if os.path.isdir(en_root):
            for dirpath, _d, names in os.walk(en_root):
                if "CardData.txt" not in names:
                    continue
                rel = os.path.relpath(os.path.dirname(dirpath), en_root)
                parts = rel.split(os.sep)
                if not parts:
                    continue
                en_name = parts[0]
                try:
                    head = open(os.path.join(dirpath, "CardData.txt"),
                                encoding="utf-8-sig", errors="replace").read(1024)
                    import re as _re
                    m = _re.search(r"^(?:Character|Event|Climax):\s*([A-Za-z0-9]+)/", head, _re.M)
                    if m:
                        en.setdefault(m.group(1).upper(), en_name)
                except Exception:
                    pass
        # 2) Chinese names + set names from SingleSetData.txt
        if os.path.isdir(cn_root):
            for dirpath, _d, names in os.walk(cn_root):
                if "SingleSetData.txt" not in names:
                    continue
                try:
                    txt = open(os.path.join(dirpath, "SingleSetData.txt"),
                               encoding="utf-8-sig", errors="replace").read()
                except Exception:
                    continue
                series_cn = None
                prefixes = []
                pending_setnames: Dict[str, str] = {}   # prefix -> name to assign
                last_prefixes: List[str] = []           # prefixes awaiting a SetName
                for ln in txt.splitlines():
                    ln = ln.strip()
                    if ln.startswith("Series:"):
                        series_cn = ln[len("Series:"):].strip()
                    elif ln.startswith("Prefix:") and series_cn:
                        full = ln[len("Prefix:"):].strip()
                        key = full.split("/")[0]
                        cn.setdefault(key.upper(), series_cn)
                        cn.setdefault(key, series_cn)
                        prefixes.append(key)
                        last_prefixes.append(full)
                    elif ln.startswith("SetName:"):
                        sn = ln[len("SetName:"):].strip()
                        for p in last_prefixes:
                            pending_setnames.setdefault(p, sn)
                        last_prefixes = []
                # every prefix that had no following SetName keeps an empty one
                for p in prefixes:
                    pass
                for full, sn in pending_setnames.items():
                    setnames.setdefault(full, sn)
                if series_cn and prefixes:
                    groups.setdefault(series_cn, set()).update(prefixes)
        # hard-coded edge cases missing from both data sets
        cn.setdefault(": SMP", "Summer Pockets")
        cn.setdefault("ETW", "ティアーズ・トゥ・ティアラ")
        en.setdefault("ETW", "Tears to Tiara")
        cn.setdefault("KK", "Kaginado")
        cn.setdefault("NTA", "魔法少女奈叶")
        en.setdefault("NTA", "Magical Girl Lyrical Nanoha")
        # 日文官网系列/卡盒名（fallback：本地无 CN/EN 数据的新系列/新卡盒）
        # jp_series: {前缀: 系列名}（同官网 title 归并，如 IMC→偶像大师 灰姑娘女孩）
        # jp_sets:   {set code: 卡盒名}（如 IMC/WE51→…シンデレラガール総選挙2026）
        jp_series, jp_sets = {}, {}
        try:
            from ws.jp_import import load_jp_expansion_names, build_jp_name_index
            _en = load_jp_expansion_names()
            if _en:
                jp_series, jp_sets, _t = build_jp_name_index(_en)
        except Exception:
            pass
        cls._series_name_cache = (cn, en, groups, setnames, jp_series, jp_sets)
        return cls._series_name_cache

    def _series_display(self, key: str) -> str:
        cn, en, _g, _s, jp_series, _js = self._load_series_names()
        c = cn.get(key, cn.get(key.upper(), ""))
        e = en.get(key, en.get(key.upper(), ""))
        # 中文名优先：有中文名直接显示中文（不带英文括号）
        if c:
            return c
        if e:
            return e
        jp = jp_series.get(key, jp_series.get(key.upper(), ""))
        if jp:
            try:
                from ws.jp_rule_titles import series_display_name
                return series_display_name(jp)
            except Exception:
                return jp
        # 官网规则 title（デッキ構築ルール 5.1：作品番号 → 可混组 title 名）
        try:
            from ws.jp_rule_titles import load_rule_titles, series_display_name
            r = load_rule_titles()[1].get(key.upper(), [])
            if r:
                return series_display_name(r[0])
        except Exception:
            pass
        return key

    def _set_display(self, set_key: str) -> str:
        """'AB/W31' -> 卡盒名。jp 卡盒（有官网 expansion 名）以官网信息为准
        （如 SFN/S136 -> 葬送のフリーレン Vol.2）；其余用 CN set 名，兜底编号。"""
        _, _, _, setnames, _js, jp_sets = self._load_series_names()
        code = set_key.split("/")[-1]
        jp = jp_sets.get(set_key, jp_sets.get(set_key.upper(), ""))
        # [NIK-82] PR 卡盒名不是系列卡盒名（PR 卡盒含全部系列）：回退 CN 名/编号
        if jp and not jp.startswith("PRカード"):
            return jp
        sn = setnames.get(set_key, "")
        return sn or code

    def _sets_of_series(self, series_disp: str) -> List[str]:
        """All set codes (full prefixes, e.g. 'AB/W31') belonging to a merged
        series display name, derived from the actual card pool.
        卡池为空时（新用户）：返回官网规则组的前缀（作品番号），供「抓取
        当前系列」按番号匹配官网系列下载。"""
        cn, en, groups, setnames, _js, _js2 = self._load_series_names()
        # which card prefixes belong to this series?
        prefixes: set = set()
        for name, pfx in self._series_groups().items():
            if name == series_disp:
                prefixes = set(pfx)
                break
        if not prefixes:
            return []
        if not self.cards:
            # 无卡池数据：直接返回规则组前缀（番号），走官网抓取匹配
            return sorted(prefixes)
        sets: set = set()
        for cid in self.cards:
            if "/" not in cid:
                continue
            key = cid.split("/")[0]
            if key in prefixes:
                # 'AB/W31-106' -> 'AB/W31'
                rest = cid.split("/", 1)[1]
                code = rest.split("-", 1)[0]
                sets.add(f"{key}/{code}")
        return sorted(sets)

    def _set_groups(self, series_disp: str) -> Dict[str, list]:
        """{set name: [set keys]} for the chosen series. Set codes sharing the
        same CN set name (e.g. Angel Beats PR with AB/W11+AB/WE10+AB/WE14) are
        merged into ONE pack option -- the dropdown distinguishes packs by name,
        not by their individual set codes.
        官网卡盒（expansion）粒度：同一编号前缀的**多个预组（TD+）各自独立
        选项**（如 BD/W54 = Roselia/Pastel＊Palettes/Afterglow/ハロハピ/
        Poppin'Party 五个预组分开显示），选项名 = 官网 expansion 名**原样**
        （含 [TD+]/[ID] 前缀，与官网一致）；主系列多个 eid 合并为一个选项。
        无官网映射的卡盒回退 CN set 名/编号。
        值 = [(set_key, kind, eid|None)]——eid 供 _filtered_ids 精确过滤。"""
        # PR 卡盒（11/12/13）是**跨系列全集**，不属于任何单一系列：其官网名
        # （PRカード【WS/W/Sサイド】）绝不能出现在某系列的卡盒下拉里（用户口径）。
        # PR 卡本身由本函数末尾的「PRカード」项承载。
        try:
            _pr_eids = set(self._pr_box_eids())
        except Exception:
            _pr_eids = {11, 12, 13}
        sets = self._sets_of_series(series_disp)
        out: Dict[str, list] = {}
        try:
            from ws.jp_import import load_series_prefix_map, load_jp_expansion_names
            pm = load_series_prefix_map()
            exn = load_jp_expansion_names()
        except Exception:
            pm, exn = {}, {}
        for sk in sets:
            m = (pm.get(sk.upper()) or {})
            tds = [e for e in (m.get("td") or []) if isinstance(e, int)
                   and e not in _pr_eids]        # PR 卡盒跨系列 ⇒ 不是任何系列的卡盒
            mains = [e for e in (m.get("main") or []) if isinstance(e, int)
                     and e not in tds and e not in _pr_eids]
            if not tds and not mains:
                # 无官网映射：CN 名/编号，主系列
                out.setdefault(self._set_display(sk), []).append((sk, "main", None))
                continue
            # 每个预组 eid 独立选项，官网名原样（含 [TD+]/[ID]）
            for eid in tds:
                name = (exn.get(str(eid)) or {}).get("name")
                if not name:
                    name = f"{self._set_display(sk)} [预组]"
                out.setdefault(name, []).append((sk, "td", eid))
            # 主系列合并为一个选项（官网名优先，回退 CN 名）
            if mains:
                # 主盒名 = 卡数最多的 main eid（非首 eid——GIM/W124 首 eid 496
                # 是 EXPO 纪念套装 5 张，真主盒 514 有 272 张）
                name = self._main_box_name(sk, mains, exn) or self._set_display(sk)
                # 多 eid 每条都登记：过滤端 eids 集合>1 → set_eid=None 回退前缀
                # 过滤，主盒与同前缀套装（纪念/先行）全部可见；单 eid 保持原
                # eid 精确过滤语义（同前缀多盒独立时不被误并）
                for eid in mains:
                    out.setdefault(name, []).append((sk, "main", eid))
        # ---- 追加：同一「系列键」下的全部官网卡盒（含本地未下载的旧弹/补充包）----
        # 系列键 = 官网名去掉 [TD]/[TD+]/[ID] 标记与 "Vol.N" 卷号后缀。
        # 例：'[TD]スニーカー文庫 Vol.2' 与 'スニーカー文庫 Vol.2' 同键 ⇒ 预组+补充包都列出；
        # 而 '涼宮ハルピの憂鬱'、'この素晴らしい世界に祝福を！' 键不同 ⇒ 自然排除。
        # 注意：不能用官网 title 归并 —— 旧弹 title 为 '89,9,32'（跨作品预组）会牵连其它作品。
        def _series_key(nm: str) -> str:
            s = re.sub(r"^\s*\[(?:TD\+?|ID)\]\s*", "", nm or "")
            s = re.sub(r"\s*Vol\.?\s*\d+\s*$", "", s)
            return s.strip()

        want = {_series_key(nm) for nm in out}
        em2 = self._card_eid_map()
        if sets and self.cards:
            sset = set(sets)
            for cid in self.cards:
                if "/" not in cid:
                    continue
                rest = cid.split("/", 1)[1]
                if f"{cid.split('/')[0]}/{rest.split('-', 1)[0]}" in sset:
                    e = em2.get(cid)
                    if isinstance(e, int) and e not in _pr_eids:
                        nm = (exn.get(str(e)) or {}).get("name")
                        if nm:
                            want.add(_series_key(nm))
        if want:
            have = set()
            for vs in out.values():
                for _s, _k, e in vs:
                    if isinstance(e, int):
                        have.add(e)
            for k, v in sorted(exn.items(),
                               key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0):
                if not str(k).isdigit():
                    continue
                nm = (v or {}).get("name") or ""
                if not nm or _series_key(nm) not in want:
                    continue
                eid = int(k)
                if eid in have:
                    continue                       # 原逻辑已登记
                if eid in _pr_eids:
                    continue                       # PR 卡盒跨系列 ⇒ 由「PRカード」项承载
                pfx = [sk for sk, m in pm.items()
                       for kd in ("td", "main") for e in (m.get(kd) or [])
                       if e == eid]
                sk0 = pfx[0] if pfx else ""
                kind0 = "td" if nm.startswith("[TD") else "main"
                out.setdefault(nm, []).append((sk0, kind0, eid))
        # ---- 追加：PR 分类（该系列有 PR 卡 或 官网 PR 名单含该系列时）----
        # PR 卡按**编号前缀**归属系列（CSM/S96-P01 → CSM），与卡盒 eid 无关
        # （官网 PR 卡盒 11/12/13 是跨系列全集）⇒ 单独一项，过滤只看 -P 编号。
        _prp = self._pr_prefixes()
        _prsk = [sk for sk in sets if sk.split("/")[0].upper() in _prp]
        if _prsk:
            out.setdefault("PRカード", []).extend((sk, "pr", None) for sk in _prsk)
        return out

    # 系列分组缓存：随卡池版本失效（_series_groups 较慢，切换系列频繁调用）
    _sg_cache_version = -1
    _sg_cache = None

    def _series_groups(self) -> Dict[str, list]:
        """Return {display_name: [prefixes]} for every series present in the
        card pool. Prefixes without a known series name become their own group.
        Prefixes that share a Chinese series name (from SingleSetData) are
        merged into ONE group even if their EN names differ.
        官网规则 title（デッキ構築ルール 5.1 作品番号组合）优先作为归并键：
        同一 title 的多作品番号（如 Fate=FS/FU/FH/FZ、ペルソナ=P3/P4/PQ/P5、
        電撃文庫=G 系列）合并为一组（可混组）；CN 中文名仅作单番号组的显示名。
        结果按卡池版本缓存，卡池未变时直接复用（显著加快切换系列/卡盒）。"""
        try:
            import ws_client as _W
            ver = _W._cards_version
        except Exception:
            ver = -1
        if self._sg_cache is not None and self._sg_cache_version == ver:
            return self._sg_cache
        cn, en, groups, setnames, _js, _js2 = self._load_series_names()
        try:
            from ws.jp_rule_titles import load_rule_titles
            _rpfx = load_rule_titles()[1]
        except Exception:
            _rpfx = {}
        out: Dict[str, list] = {}
        # first: 官网规则 title（作品番号组合 = 可混组单位）优先归并；
        # 多归属番号（如 KW 属リトバス+AB、LSF 属多个ラブライブ title）每个 title 都放置
        for cid in self.cards:
            if "/" not in cid:
                continue
            key = cid.split("/")[0]
            rules = _rpfx.get(key.upper())
            if rules:
                for t in rules:
                    out.setdefault(t, set()).add(key)
            else:
                cname = cn.get(key, cn.get(key.upper(), ""))
                out.setdefault(cname or self._series_display(key), set()).add(key)
        # merge SingleSetData groups（CN-only 卡）：每个前缀按规则 title 归并，
        # 无规则归属时用 CN 系列名（避免 CN 名与规则名并存导致同系列拆成两项）
        for sname, prefixes in groups.items():
            for p in prefixes:
                rules = _rpfx.get(p.upper())
                if rules:
                    for t in rules:
                        out.setdefault(t, set()).add(p)
                else:
                    out.setdefault(sname, set()).add(p)
        # final display：规则 title 为多番号可混组 → 汉化表/手动改名
        # （series_display_name，键=规则名）；单番号组 → CN 名（可手动改名，键=显示名）
        final: Dict[str, list] = {}
        try:
            from ws.jp_rule_titles import load_rule_titles, series_display_name
            from ws.jp_rule_titles import load_series_rename
            _rt_all = load_rule_titles()[0]
            _renames = load_series_rename()
        except Exception:
            _rt_all, _renames = {}, {}
        for group_key, prefixes in out.items():
            disp = group_key
            if len(_rt_all.get(group_key, [])) > 1:
                disp = series_display_name(group_key)
            else:
                cnames = {cn.get(p, cn.get(p.upper(), "")) for p in prefixes
                          if cn.get(p, cn.get(p.upper(), ""))}
                if len(cnames) == 1:
                    disp = self._series_display(next(iter(sorted(prefixes))))
                disp = _renames.get(disp, disp)
            final.setdefault(disp, set()).update(prefixes)
        result = {k: sorted(v) for k, v in final.items()}
        if not result:
            # 卡池为空（新用户无任何卡牌数据）：列出官网可下载系列供选择——
            # 优先用官网系列前缀映射（series_prefix_map.json，发布包已带，
            # 以官网实际收录为准）；映射缺失时回退规则 title 表。
            try:
                from ws.jp_import import load_series_prefix_map
                from ws.jp_rule_titles import load_rule_titles, series_display_name
                _pm = load_series_prefix_map()
                if _pm:
                    try:
                        _rpfx2 = load_rule_titles()[1]
                    except Exception:
                        _rpfx2 = {}
                    for _pfx in sorted(_pm.keys()):
                        _key = _pfx.split("/", 1)[0].upper()
                        _rules = _rpfx2.get(_key)
                        if _rules:
                            for _t in _rules:
                                cur = result.setdefault(series_display_name(_t), [])
                                if _pfx not in cur:
                                    cur.append(_pfx)
                        else:
                            disp = self._series_display(_pfx)
                            cur = result.setdefault(disp, [])
                            if _pfx not in cur:
                                cur.append(_pfx)
            except Exception:
                pass
            if not result:
                try:
                    from ws.jp_rule_titles import load_rule_titles, series_display_name
                    _rt_names, _rt_pfx = load_rule_titles()
                    for _t, _pfx in _rt_names.items():
                        disp = series_display_name(_t)
                        cur = result.setdefault(disp, [])
                        for _p in _pfx:
                            if _p not in cur:
                                cur.append(_p)
                        cur.sort()
                except Exception:
                    pass
        # 兜底/最终：各组前缀统一排序
        result = {k: sorted(set(v)) for k, v in result.items()}
        self._sg_cache = result
        self._sg_cache_version = ver
        return result

    def _collect_series(self) -> List[str]:
        """Sorted series display names (merged across set codes)."""
        # [R706] 用户要求：把「WS 通用PR」与「卡牌游戏同好会」**置顶**（原先纯字典序，
        #   这两项散落在几百个系列中间）。置顶表内的按表内顺序，其余仍按字典序、
        #   相对顺序不变。名字用**显示名**（`WS 通用PR` 是 R704/R705 改过的名字）。
        # [R708] ⚠️ 实际系列名与预期的**空格**不一致（截图实测为 `WSR 通用PR`，
        #   而 R707 写的是 `WSR 通用PR`）⇒ 改为**忽略空格**比较，两种写法都能命中。
        #   用户口径：通用PR、卡牌游戏同好会置顶；后追加「WSR 通用PR 也置顶」。
        _TOP = ("WSR 通用PR", "WS 通用PR", "卡牌游戏同好会")

        def _key(_n):
            _s = _n.replace(" ", "").replace("\u3000", "")
            for _i, _t in enumerate(_TOP):
                if _s == _t.replace(" ", "").replace("\u3000", ""):
                    return (_i, _n)
            return (len(_TOP), _n)

        return sorted(self._series_groups().keys(), key=_key)

    def _rename_series(self):
        """手动编辑系列显示名 → jp_data/series_rename.json（原名→新名）。
        新名留空 = 恢复原名。改名后立即刷新系列/卡盒下拉。"""
        from ws.jp_rule_titles import load_series_rename, save_series_rename
        opts = self._collect_series()
        if not opts:
            return
        renames = dict(load_series_rename())
        top = tk.Toplevel(self.app.root)
        top.title("编辑系列名")
        top.configure(bg="#242936")
        try:
            top.attributes("-topmost", self.app._topmost_val())
        except Exception:
            pass
        top.resizable(False, False)
        _fnt = ("Microsoft YaHei", max(SZ(11), 9))
        f = tk.Frame(top, bg="#242936", padx=SZ(20), pady=SZ(16))
        f.pack(fill="both", expand=True)
        f.columnconfigure(1, weight=1)
        tk.Label(f, text="系列：", bg="#242936", fg="#9aa0ad",
                 font=_fnt).grid(row=0, column=0, sticky="w", pady=SZ(6), padx=(0, 8))
        var = tk.StringVar(value=opts[0])
        om = tk.OptionMenu(f, var, *opts)
        om.configure(bg="#39415a", fg="#e8e8ea", bd=0, font=_fnt, width=38,
                     highlightthickness=0)
        om["menu"].configure(bg="#2d3342", fg="#e8e8ea", font=_fnt)
        om.grid(row=0, column=1, sticky="we", pady=SZ(6))
        tk.Label(f, text="新名（留空=恢复原名）：", bg="#242936", fg="#9aa0ad",
                 font=_fnt).grid(row=1, column=0, sticky="w", pady=SZ(6), padx=(0, 8))
        ent = tk.Entry(f, bg="#2d3342", fg="#e8e8ea",
                       insertbackground="#e8e8ea", font=_fnt)
        ent.grid(row=1, column=1, sticky="we", pady=SZ(6))

        def _on_sel(*_a):
            try:
                ent.delete(0, "end")
                ent.insert(0, renames.get(var.get(), ""))
            except Exception:
                pass
        var.trace_add("write", _on_sel)
        _on_sel()

        def _save():
            disp = var.get().strip()
            if not disp:
                return
            new = ent.get().strip()
            key = self._disp_to_rule(disp)
            if new:
                renames[key] = new
            else:
                renames.pop(key, None)
                renames.pop(disp, None)   # 兼容旧键（显示名）
            try:
                save_series_rename(renames)
            except Exception as e:
                from tkinter import messagebox
                messagebox.showerror("保存失败", repr(e))
                return
            top.destroy()
            self._after_rename()

        btns = tk.Frame(f, bg="#242936")
        btns.grid(row=2, column=0, columnspan=2, pady=(SZ(14), 0))
        tk.Button(btns, text="保存", command=_save, bg="#4a6a5a", fg="#e8e8ea",
                  bd=0, padx=SZ(18), pady=SZ(5), font=_fnt).pack(side="left", padx=SZ(6))
        tk.Button(btns, text="恢复原名", command=lambda: ent.delete(0, "end"),
                  bg="#39415a", fg="#e8e8ea", bd=0, padx=SZ(12), pady=SZ(5),
                  font=_fnt).pack(side="left", padx=SZ(6))
        tk.Button(btns, text="取消", command=top.destroy, bg="#39415a", fg="#e8e8ea",
                  bd=0, padx=SZ(12), pady=SZ(5), font=_fnt).pack(side="left", padx=SZ(6))
        # 内容布局完成后按实际请求尺寸，相对于主窗口居中：
        # - 与主窗口同屏（多显示器虚拟屏下 winfo_screenwidth 是所有屏总宽，
        #   按屏幕中心会落到错误位置）；主窗口最大化/全屏时即屏幕中央
        # - geometry 的 +x+y 是外框位置，客户区会偏移装饰（边框+标题栏）→ 补偿
        try:
            top.update_idletasks()
            _w = top.winfo_reqwidth()
            _h = top.winfo_reqheight()
            _dx = top.winfo_rootx() - top.winfo_x()   # 装饰偏移（与主窗口位置无关）
            _dy = top.winfo_rooty() - top.winfo_y()
            _rx = self.app.root.winfo_rootx()
            _ry = self.app.root.winfo_rooty()
            _rw = self.app.root.winfo_width()
            _rh = self.app.root.winfo_height()
            _x = max(_rx + (_rw - _w) // 2 - _dx, 0)
            _y = max(_ry + (_rh - _h) // 2 - _dy, 0)
            top.geometry(f"{_w}x{_h}+{_x}+{_y}")
        except Exception:
            pass

    def _disp_to_rule(self, disp: str) -> str:
        """系列显示名 → 规则 title 名（作 series_rename 的键）。
        不在规则表（CN-only 组）则原样返回。"""
        try:
            from ws.jp_rule_titles import load_rule_titles, series_display_name
            for t in load_rule_titles()[0]:
                if series_display_name(t) == disp:
                    return t
        except Exception:
            pass
        return disp

    def _after_rename(self):
        """改名后刷新系列/卡盒下拉与卡池显示。"""
        try:
            from ws.tkui import DeckEditor
            DeckEditor._series_name_cache = None
        except Exception:
            pass
        self._sg_cache = None
        self._sg_cache_version = -1
        try:
            self.series_list = self._collect_series()
            self.series_opts = ["全部"] + list(self.series_list)
            self._refresh_set_opts()
            self._apply_filters()
        except Exception:
            pass

    # ------------------------------------------------------------------ build UI
    def _build(self):
        self._ui_busy(1.0)
        r = self.app.root
        self.app._clear_layout()
        # widen the window for the larger 10-per-row deck grid（宽度随缩放档位，
        # 4K 大屏下布局同样放大；高度保持当前窗口）
        try:
            # 最大化/全屏中不设置 geometry：否则会把系统还原矩形改写为当前
            # （最大化）尺寸，点还原后窗口无法回到原大小
            if r.state() != "zoomed":
                sh = r.winfo_screenheight()
                sw = r.winfo_screenwidth()
                cur_w = r.winfo_width()
                new_w = max(cur_w, min(SZ(1560), sw - 20))
                cur_h = r.winfo_height()
                if cur_h < 200:   # window not yet mapped
                    cur_h = sh - 80
                r.geometry(f"{new_w}x{cur_h}")
        except Exception:
            pass
        self.series_list = self._collect_series()
        main = tk.Frame(r, bg="#1a1d24")
        # [R642] 标记"清布局时保留"（`TkApp._clear_layout` 会跳过 `_persistent_tool`），
        #   并记到 self 上供 `_close`/`_resume` 复用 —— 避免每次返回都销毁重建
        #   （实测 `_clear_layout` 0.482s，占返回路径 76%）。
        main._persistent_tool = True
        self._main = main
        main.pack(fill="both", expand=True, padx=10, pady=8)
        head = tk.Frame(main, bg="#1a1d24")
        head.pack(fill="x", pady=4)
        tk.Label(head, text="🃏 卡组编辑", bg="#1a1d24", fg="#e8c35a",
                 font=("Microsoft YaHei", max(SZ(16), 6), "bold")).pack(side="left")
        tk.Label(head, text="牌组名:", bg="#1a1d24", fg="#9aa0ad").pack(side="left", padx=(30, 4))
        tk.Entry(head, textvariable=self.name_var, bg="#2d3342", fg="#e8e8ea",
                 insertbackground="#e8e8ea", width=26, font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left")
        # 与保存同一行的按钮统一尺寸（相同 padx/font）——按钮视觉一致
        _hb = dict(bd=0, padx=SZ(12), pady=SZ(4),
                   font=("Microsoft YaHei", max(SZ(11), 7)))
        tk.Button(head, text="新卡组", command=self._new_deck, bg="#39415a", fg="#e8e8ea",
                  **_hb).pack(side="left", padx=6)
        tk.Button(head, text="加载", command=self._load, bg="#39415a", fg="#e8e8ea",
                  **_hb).pack(side="left", padx=6)
        tk.Button(head, text="保存", command=self._save, bg="#e8c35a", fg="#1a1d24",
                  **_hb).pack(side="left", padx=6)
        tk.Button(head, text="一键导入", command=self._import_root, bg="#4a5a7a", fg="#e8e8ea",
                  **_hb).pack(side="left", padx=6)
        tk.Button(head, text="返回", command=self._close, bg="#7a3b3b", fg="#e8e8ea",
                  **_hb).pack(side="left", padx=6)

        body = tk.Frame(main, bg="#1a1d24")
        body.pack(fill="both", expand=True, pady=6)
        # 卡牌库与卡组区宽度按固定比例分配（760:780≈1:1）。用 place 而非
        # grid：grid 的 cell 最小尺寸=子内容请求宽（卡图网格内容会随窗口撑大
        # cell），weight 只分配多余空间 → 比例被内容驱动漂移；place 的
        # relwidth 严格按比例分配，窗口任意宽都保持 760:780
        _frac = 760 / (760 + 780)
        # ---------------- pool (left, narrower) ----------------
        left = tk.Frame(body, bg="#242936", padx=8, pady=6)
        left.place(x=0, y=0, relwidth=_frac, relheight=1)
        left.grid_propagate(False)
        tk.Label(left, text="卡牌库（点卡图加入，右键看详情）", bg="#242936", fg="#e8c35a",
                 font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(anchor="w")
        # [R481] 搜索范围提示。**不**用 Entry 占位文本：占位串会进 `search_var`，
        #   被 `_filtered_ids` 当成真实筛选条件（输入框清空时它还在）。
        tk.Label(left, text="搜索：卡名 / 卡号 / 中文效果关键字", bg="#242936", fg="#8a93a6",
                 font=("Microsoft YaHei", max(SZ(9), 6))).pack(anchor="w")
        f1 = tk.Frame(left, bg="#242936")
        f1.pack(fill="x", pady=3)
        search_entry = tk.Entry(f1, textvariable=self.search_var, bg="#2d3342", fg="#e8e8ea",
                                insertbackground="#e8e8ea", width=12, font=("Microsoft YaHei", max(SZ(11), 7)))
        search_entry.pack(side="left")
        search_entry.bind("<Return>", lambda _e: self._apply_filters())
        tk.Button(f1, text="搜索", command=self._apply_filters, bg="#39415a", fg="#e8e8ea",
                  bd=0, padx=8).pack(side="left", padx=3)
        # series: custom dropdown (tk.Entry + button + popup list) so the items
        # always render with the Chinese font -- ttk's popdown mis-renders CJK.
        # Each item is one MERGED series (a series may span several set codes,
        # e.g. Angel Beats AB/W31 + Kab/W78 + Kab/W102 -> one 'Angel Beats!').
        self.series_opts = ["全部"] + list(self.series_list)
        series_entry = tk.Entry(f1, textvariable=self.series_var, bg="#2d3342",
                                fg="#e8e8ea", insertbackground="#e8e8ea",
                                width=34, font=("Microsoft YaHei", max(SZ(11), 7)))
        series_entry.pack(side="left", padx=3)
        series_entry.bind("<Return>", lambda _e: self._apply_filters())
        tk.Button(f1, text="▾", command=lambda: self._toggle_series_popup(series_entry),
                  bg="#39415a", fg="#e8e8ea", bd=0, padx=max(4, SZ(7)), pady=max(1, SZ(2)),
                  font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left")
        # 手动编辑系列显示名（写 jp_data/series_rename.json）
        tk.Button(f1, text="✎", command=self._rename_series,
                  bg="#39415a", fg="#9ad0e8", bd=0, padx=max(4, SZ(6)), pady=max(1, SZ(2)),
                  font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left", padx=1)
        # set (card pack) filter: narrows a chosen series to one of its set codes
        self.set_var = tk.StringVar(value="全部")
        self.set_opts = ["全部"]
        set_entry = tk.Entry(f1, textvariable=self.set_var, bg="#2d3342",
                             fg="#e8e8ea", insertbackground="#e8e8ea",
                             width=20, font=("Microsoft YaHei", max(SZ(11), 7)))
        set_entry.pack(side="left", padx=(6, 0))
        set_entry.bind("<Return>", lambda _e: self._apply_filters())
        tk.Button(f1, text="▾", command=lambda: self._toggle_set_popup(set_entry),
                  bg="#39415a", fg="#e8e8ea", bd=0, padx=max(4, SZ(7)), pady=max(1, SZ(2)),
                  font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left")
        self.set_entry = set_entry
        # 罕贵度筛选行：类型/颜色/等级 + 罕贵度下拉 + 隐藏高罕贵开关 + 一键复原
        # （属性类筛选独立一行，避免第一行超宽导致右侧下拉被遮挡）
        f2 = tk.Frame(left, bg="#242936")
        f2.pack(fill="x", pady=2)
        self._mk_optionmenu(f2, self.type_var, "全部", "角色", "事件", "高潮",
                            command=lambda _v: self._apply_filters()).pack(side="left", padx=3)
        self._mk_optionmenu(f2, self.color_var, "全部", "黄", "绿", "红", "蓝",
                            command=lambda _v: self._apply_filters()).pack(side="left", padx=3)
        self._mk_optionmenu(f2, self.level_var, "全部", "0", "1", "2", "3",
                            command=lambda _v: self._apply_filters()).pack(side="left", padx=3)
        tk.Label(f2, text="罕贵度", bg="#242936", fg="#9aa0ad",
                 font=("Microsoft YaHei", max(SZ(8), 6))).pack(side="left")
        self.rarity_menu = self._mk_optionmenu(
            f2, self.rarity_var, *self._rarity_options(),
            command=lambda _v: self._apply_filters())
        self.rarity_menu.pack(side="left", padx=3)
        tk.Label(f2, text="解析", bg="#242936", fg="#9aa0ad",
                 font=("Microsoft YaHei", max(SZ(8), 6))).pack(side="left")
        self._mk_optionmenu(f2, self.parse_var, "全部", "未完全解析",
                            command=lambda _v: self._apply_filters()).pack(side="left", padx=3)
        tk.Checkbutton(f2, text="隐藏高罕贵（只显示普通卡）", variable=self.hide_rare_var,
                       command=self._apply_filters, bg="#242936", fg="#e8c35a",
                       selectcolor="#242936", activebackground="#242936",
                       activeforeground="#e8c35a",
                       font=("Microsoft YaHei", max(SZ(8), 6))).pack(side="left", padx=8)
        tk.Button(f2, text="⟲ 一键复原", command=self._reset_filters,
                  bg="#3a5a6a", fg="#e8e8ea", bd=0, padx=SZ(12), pady=SZ(4),
                  font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left", padx=6)
        # pool grid inside a canvas with a scrollbar
        self.pool_frame = tk.Frame(left, bg="#242936")
        self.pool_frame.pack(fill="both", expand=True, pady=4)
        canvas_wrap = tk.Frame(self.pool_frame, bg="#242936")
        canvas_wrap.pack(fill="both", expand=True)
        self.pool_canvas = tk.Canvas(canvas_wrap, bg="#242936", highlightthickness=0)
        vsb = ttk.Scrollbar(canvas_wrap, orient="vertical", command=self.pool_canvas.yview)
        self.pool_canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.pool_canvas.pack(side="left", fill="both", expand=True)
        self.pool_grid = tk.Frame(self.pool_canvas, bg="#242936")
        self._pool_window = self.pool_canvas.create_window((0, 0), window=self.pool_grid, anchor="nw")
        self.pool_grid.bind("<Configure>",
                            lambda e: self.pool_canvas.configure(scrollregion=self.pool_canvas.bbox("all")))
        self.pool_canvas.bind("<Configure>", lambda e: self.pool_canvas.itemconfigure(
            self._pool_window, width=e.width))
        # 鼠标滚轮滚动卡牌库：绑定到整个应用（bind_all）但只在指针位于
        # 池区域时滚动，这样鼠标放在卡图上/滚动条上都能滚，无需悬停滚动条
        def _on_wheel(event):
            try:
                # 指针是否在池 canvas 区域内（含子控件）
                if not self.pool_canvas.winfo_exists():
                    return
                x = self.pool_canvas.winfo_rootx()
                y = self.pool_canvas.winfo_rooty()
                w = self.pool_canvas.winfo_width()
                h = self.pool_canvas.winfo_height()
                if not (x <= event.x_root <= x + w and y <= event.y_root <= y + h):
                    return
                if event.num == 4:
                    self.pool_canvas.yview_scroll(-3, "units")
                elif event.num == 5:
                    self.pool_canvas.yview_scroll(3, "units")
                else:
                    self.pool_canvas.yview_scroll(-1 * (event.delta // 120) * 3,
                                                  "units")
                return "break"
            except Exception:
                return None
        for _ev in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            try:
                # 不带 add：重建 UI 时替换旧 handler，避免累积多个绑定
                self.pool_canvas.bind_all(_ev, _on_wheel)
            except Exception:
                pass
        # 翻页按钮放到面板底部（jp 信息行之后），避免紧贴/遮挡最后一行卡图
        nav = tk.Frame(left, bg="#242936")
        _navf = ("Microsoft YaHei", max(SZ(11), 7))
        _nav_b1 = tk.Button(nav, text="◀ 上一页", command=self._pool_prev,
                            bg="#39415a", fg="#e8e8ea", bd=0,
                            padx=SZ(10), pady=SZ(3), font=_navf)
        _nav_b1.pack(side="left", padx=3)
        self.pool_page_lbl = tk.Label(nav, text="", bg="#242936", fg="#e8c35a",
                                      font=("Microsoft YaHei", max(SZ(11), 7), "bold"))
        self.pool_page_lbl.pack(side="left", padx=8)
        _nav_b2 = tk.Button(nav, text="下一页 ▶", command=self._pool_next,
                            bg="#39415a", fg="#e8e8ea", bd=0,
                            padx=SZ(10), pady=SZ(3), font=_navf)
        _nav_b2.pack(side="left", padx=3)
        self._nav_btns = [_nav_b1, _nav_b2]   # 缩放后更新字体/尺寸用
        # 日文新卡：解析情况显示 + 更新最新系列/抓取当前系列 + 数据源切换
        jp_row = tk.Frame(left, bg="#242936")
        jp_row.pack(fill="x", pady=2)
        # 解析信息栏：只读滚动框（内容多时可滚轮滑动，与详情效果框同风格）
        self.jp_parse_label = _ParseInfoBox(jp_row)
        self.jp_parse_label.pack(side="left", fill="x", expand=True, padx=(3, 0))
        # 抓取系列一行按钮统一放大（SZ(11) 字体 + 大内边距，便于点击）
        _jp = dict(bd=0, padx=SZ(14), pady=SZ(5),
                   font=("Microsoft YaHei", max(SZ(11), 7)))
        # 数据源切换：官网jp数据 ↔ 本地EN/CN数据（当前卡盒/系列）
        self.jp_source_btn = tk.Button(jp_row, text="数据源：-",
                                       command=self._jp_toggle_source,
                                       bg="#39415a", fg="#9ad0e8", **_jp)
        self.jp_source_btn.pack(side="right", padx=3)
        # 从官网抓取/选取系列：默认文本「选取官网系列」；点击后按功能进入
        # 抓取（临时显示「抓取中…」等），结束恢复到操作前文本
        self.jp_fetch_btn = tk.Button(jp_row, text="选取官网系列",
                                      command=self._jp_fetch_current_series,
                                      bg="#4a6a5a", fg="#e8e8ea", **_jp)
        self.jp_fetch_btn.pack(side="right", padx=3)
        # 更新最新系列（newest_flg==1 的官网最新系列）
        self.jp_update_btn = tk.Button(jp_row, text="更新最新系列",
                                       command=self._jp_manual_update,
                                       bg="#39415a", fg="#e8c35a", **_jp)
        self.jp_update_btn.pack(side="right", padx=3)
        # 同步官网禁限表（日文官网 deck_rule 页面；与同行按钮一致大小）
        self.ban_update_btn = tk.Button(
            jp_row, text="更新禁限表", command=self._update_banlist,
            bg="#5a4a7a", fg="#e8e8ea", **_jp)
        self.ban_update_btn.pack(side="right", padx=3)
        # 抓取进度独立一行，避免被右侧按钮遮挡
        jp_prog_row = tk.Frame(left, bg="#242936")
        jp_prog_row.pack(fill="x", pady=(0, 2))
        self.jp_progress_label = tk.Label(jp_prog_row, text="", bg="#242936",
                                          fg="#7fd0a0", font=("Microsoft YaHei", max(SZ(8), 6)),
                                          anchor="w", justify="left",
                                          wraplength=700)
        self.jp_progress_label.pack(side="left", padx=6)
        self.pool_status = tk.Label(left, text="", bg="#242936", fg="#9aa0ad",
                                    font=("Microsoft YaHei", max(SZ(11), 7)))
        self.pool_status.pack(anchor="w")
        # 翻页按钮放最底部（jp 信息行与状态行之后），避免紧贴/遮挡卡图
        nav.pack(fill="x", pady=(6, 2))

        # ---------------- deck area (right; slots fill it) ----------------
        right = tk.Frame(body, bg="#242936", padx=8, pady=6)
        right.place(relx=_frac, y=0, relwidth=1 - _frac, relheight=1)
        right.grid_propagate(False)
        tk.Label(right, text="当前卡组（点卡图移除，右键看详情）", bg="#242936", fg="#e8c35a",
                 font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(anchor="w")
        self.deck_status = tk.Label(right, text="", bg="#242936", fg="#9aa0ad",
                                    font=("Microsoft YaHei", max(SZ(12), 6), "bold"))
        self.deck_status.pack(anchor="w")
        self.deck_grid = tk.Frame(right, bg="#242936")
        self.deck_grid.pack(fill="both", expand=True, pady=4)
        br = tk.Frame(right, bg="#242936")
        br.pack(fill="x", pady=4)
        # 与「一键整理」同行的按钮统一尺寸（同 head 行的 _hb 参数）
        _hb2 = dict(bd=0, padx=SZ(12), pady=SZ(4),
                    font=("Microsoft YaHei", max(SZ(11), 7)))
        tk.Button(br, text="一键整理", command=self._sort_deck, bg="#e8c35a", fg="#1a1d24",
                  **_hb2).pack(side="left", padx=3)
        tk.Button(br, text="清空卡组", command=self._clear_deck, bg="#7a3b3b", fg="#e8e8ea",
                  **_hb2).pack(side="left", padx=3)
        # 禁限检查开关（默认开启；开启后按官网 Neo-Standard 禁限表检查）
        self.ban_check_btn = tk.Button(br, text="禁限检查：开",
                                       command=self._toggle_ban_check,
                                       bg="#7a6a5a", fg="#e8e8ea", **_hb2)
        self.ban_check_btn.pack(side="left", padx=3)

    # ------------------------------------------------------------------ filters
    def _refresh_filters(self):
        # keep series OptionMenu in sync (display CN names) - rebuilt on demand
        pass

    def _apply_filters(self):
        self._ui_busy(1.0)
        self.pool_page = 0
        self._sync_fetch_btn_text()
        # 每步独立防护：某一步遇到已销毁组件（窗口 resize/网格重建后的旧
        # 引用）失败时，不阻断核心的 _refresh_pool——否则下载/导入后卡牌库
        # 刷新中断不显示（TclError bad window path name）
        for _step in (self._refresh_rarity_menu, self._refresh_set_opts,
                      self._refresh_pool, self._update_jp_parse_label,
                      self._update_jp_source_btn):
            try:
                _step()
            except Exception:
                import traceback
                try:
                    import datetime as _dt, os as _os2
                    from ws.jp_import import _JP_DATA_DIR as _JPD
                    with open(_os2.path.join(_JPD, "update_log.txt"),
                              "a", encoding="utf-8") as _f:
                        _f.write(_dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S ")
                                 + "筛选刷新步骤 %s 失败:\n%s\n"
                                 % (_step.__name__, traceback.format_exc()))
                except Exception:
                    pass

    def _mk_optionmenu(self, parent, var, *opts, command=None, width=None):
        """下拉菜单：按钮框（边框/内边距）与按钮/菜单项字体随缩放档位缩放。"""
        m = tk.OptionMenu(parent, var, *opts, command=command)
        _style_optionmenu(m)
        if width:
            m.config(width=width)
        return m

    def _toggle_ban_check(self):
        """禁限检查开关：默认关闭；开启后添加/加载卡组按 Neo-Standard 禁限
        表检查（禁止卡 / 选拔组唯一 / 限制组合计上限）。"""
        self._ban_check = not self._ban_check
        try:
            self.ban_check_btn.configure(
                text="禁限检查：开" if self._ban_check else "禁限检查：关",
                bg="#7a6a5a" if self._ban_check else "#5a5a7a")
        except Exception:
            pass
        if self._ban_check:
            try:
                from ws.banlist import check_deck
                viol = check_deck(self.current, fmt=self._ban_fmt,
                                  banlist=self._banlist)
                if viol:
                    self.deck_status.configure(
                        text=f"当前卡组 {len(viol)} 项禁限违规：" + viol[0],
                        fg="#e07070")
                else:
                    self.deck_status.configure(text="当前卡组合规（禁限检查已开启）",
                                               fg="#7fd0a0")
            except Exception:
                pass

    def _update_banlist(self):
        """从日文官网（ws-tcg.com/rules/deck_rule/）同步禁限表 → banlist.json，
        并立即用新表重查当前卡组。"""
        from tkinter import messagebox
        try:
            from ws.banlist import (fetch_official_banlist, save_banlist,
                                    load_banlist, build_ban_map)
            data = fetch_official_banlist()
            if data is None:
                messagebox.showwarning("更新禁限表", "抓取官网禁限表失败（网络或官网改版）")
                return
            save_banlist(data)
            self._banlist = load_banlist()
            self._ban_fmt = (self._banlist.get("formats") or {}).get("neo") or {}
            self._ban_version = self._banlist.get("version", "无")
            self._ban_map = build_ban_map(self._banlist, "neo")
            self._refresh_pool(recompute=False)
            self._refresh_current()
            # 用新表重查当前卡组
            try:
                from ws.banlist import check_deck
                viol = check_deck(self.current, fmt=self._ban_fmt,
                                  banlist=self._banlist)
                if viol:
                    self.deck_status.configure(
                        text=f"禁限表已更新（{self._ban_version}）：当前卡组有 {len(viol)} 项违规",
                        fg="#e07070")
                else:
                    self.deck_status.configure(
                        text=f"禁限表已更新（{self._ban_version}）：当前卡组合规",
                        fg="#7fd0a0")
            except Exception:
                pass
            self._update_ban_label()
            messagebox.showinfo("更新禁限表",
                                f"已同步官网禁限表（{self._ban_version}）")
        except Exception as e:
            messagebox.showwarning("更新禁限表", f"失败：{e}")

    def _update_ban_label(self):
        """jp 信息行追加禁限表版本。"""
        try:
            cur = self.jp_parse_label.cget("text") or ""
            base = cur.split(" | 禁限表")[0]
            self.jp_parse_label.configure(text=f"{base} | 禁限表：{self._ban_version}")
        except Exception:
            pass

    def _reset_filters(self):
        """一键复原：清空/重置所有筛选条件与高罕隐藏开关，恢复显示全部卡牌。"""
        self.search_var.set("")
        self.series_var.set("全部")
        self.set_var.set("全部")
        self.type_var.set("全部")
        self.color_var.set("全部")
        self.level_var.set("全部")
        self.rarity_var.set("全部")
        self.parse_var.set("全部")
        self.hide_rare_var.set(False)
        self._apply_filters()

    _ro_cache_version = -1
    _ro_cache = {}    # series_disp -> options（按卡池版本失效）

    def _rarity_options(self, series_disp: Optional[str] = None) -> List[str]:
        """下拉选项：收集（指定系列内）卡池实际出现的官方罕贵度代码（归一化
        后），按 _RARITY_ORDER 排序，前置 '全部'。没有出现的罕度不提供选项。
        series_disp 为 None/'全部' 时收集全部卡。结果按卡池版本缓存。"""
        try:
            import ws_client as _W
            ver = _W._cards_version
        except Exception:
            ver = -1
        key = series_disp or "全部"
        if self._ro_cache_version == ver and key in self._ro_cache:
            return self._ro_cache[key]
        seen = set()
        prefixes = None
        if series_disp and series_disp != "全部":
            for name, pfx in self._series_groups().items():
                if name == series_disp:
                    prefixes = {p.upper() for p in pfx}
                    break
        for cid, card in self.cards.items():
            if prefixes is not None:
                if "/" not in cid or cid.split("/")[0].upper() not in prefixes:
                    continue
            r = (getattr(card, "rare", "") or "").strip().upper()
            if not r:
                m = re.search(r"-(\d+)([A-Za-z]+)$", cid)
                if m:
                    r = _SUFFIX_RARITY.get(m.group(2).upper(), "")
                    if not r:
                        r = m.group(2).upper()
                elif re.search(r"-T\d+$", cid):
                    r = "TD"    # 预组编号（-T01）→ TD
            if r:
                seen.add(_norm_rare_code(r))
        order = {v: i for i, v in enumerate(_RARITY_ORDER)}
        ranked = sorted(seen, key=lambda v: (order.get(v, len(order)), v))
        opts = ["全部"] + ranked
        self._ro_cache[key] = opts
        self._ro_cache_version = ver
        return opts

    def _refresh_rarity_menu(self):
        """按当前系列重建罕贵度下拉选项（只显示该系列实际存在的罕度）；
        当前选中值若已不在选项中则重置为 '全部'。"""
        menu = getattr(self, "rarity_menu", None)
        if menu is None:
            return
        series_disp = (self.series_var.get() or "").strip()
        opts = self._rarity_options(series_disp)
        cur = (self.rarity_var.get() or "").strip()
        if cur != "全部" and cur not in opts:
            self.rarity_var.set("全部")
        m = menu["menu"]
        if m is None:
            return   # 菜单已被销毁（界面重建/关闭中）：跳过，避免阻断 _apply_filters
        m.delete(0, "end")
        for o in opts:
            # tk._setit 回调会收到选中值参数，故用 *_ 包装 _apply_filters
            m.add_command(label=o,
                          command=tk._setit(self.rarity_var, o,
                                            lambda *_a: self._apply_filters()))

    # ---------------- 日文新卡：解析情况 + 手动更新 ----------------
    _jp_series_cache = None

    def _jp_series_map(self) -> Dict[str, list]:
        """{卡前缀: [jp系列id,...]}：扫描 jp_data/*.json 建立。
        同前缀的预组与主系列是不同 expansion，全部收集（如
        OSK/S107 → [453(预组), 454(主)]）。"""
        if self._jp_series_cache is not None:
            return self._jp_series_cache
        import glob
        from ws.jp_import import _JP_DATA_DIR
        m: Dict[str, list] = {}
        for fp in glob.glob(os.path.join(_JP_DATA_DIR, "*.json")):
            base = os.path.basename(fp)
            if not base[:-5].isdigit():
                continue
            eid = int(base[:-5])
            try:
                with open(fp, encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                continue
            for d in data:
                cid = str(d.get("card_id", ""))
                if "/" in cid and "-" in cid:
                    key = cid.split("-", 1)[0]
                    if eid not in m.setdefault(key, []):
                        m[key].append(eid)
        self._jp_series_cache = m
        return m

    def _jp_ids_for_series(self, series_disp: str) -> List[tuple]:
        """当前系列显示名 → [(eid, kind)] 列表（kind='td' 预组/'main' 主系列）。
        按 jp_data 中该系列各卡盒前缀匹配；非日文系列返回空。"""
        if not series_disp or series_disp == "全部":
            return []
        sets = self._sets_of_series(series_disp)
        if not sets:
            return []
        m = self._jp_series_map()
        import re as _re
        by_eid: Dict[int, list] = {}
        kind_of: Dict[int, str] = {}
        for sk in sets:
            for eid in m.get(sk, []):
                _ks = by_eid.setdefault(eid, [])
                if sk not in _ks:
                    _ks.append(sk)
                if eid in kind_of:
                    continue
                # 判断该 eid 是否为预组：看文件首卡编号是否含 -T
                kind = "main"
                try:
                    from ws.jp_import import _JP_DATA_DIR
                    with open(os.path.join(_JP_DATA_DIR, f"{eid}.json"),
                              encoding="utf-8") as f:
                        data = json.load(f)
                    if data and _re.search(r"-T\d+", str(data[0].get("card_id", ""))):
                        kind = "td"
                except Exception:
                    pass
                kind_of[eid] = kind
        # [UI-fix] 第三项＝该 eid 里**属于本系列**的集合码 ⇒ 统计时只算这些集合的卡
        #   （12.json/13.json 等跨系列大文件若不过滤，会把别的系列的卡一起算进来）
        return [(eid, kind_of.get(eid, "main"), tuple(by_eid[eid])) for eid in by_eid]

    _jp_stats_cache = {}          # eid -> stats（抓取/更新后清空）

    def _jp_parse_stats(self, eid: int, keys=None) -> tuple:
        """解析统计 (full, partial_impl, failed, unknown_segs, total)，按 eid 缓存
        （数据文件不变时避免每次切换系列都重新解析全部卡）。
        full = 完全解析（无 unknown 且无样式级占位）；partial_impl = 「部分实现」
        （json completeness 非空：样式级占位/未解析动作——不完全解析不算已解析）。"""
        _ck = (eid, keys)
        if _ck in self._jp_stats_cache:
            return self._jp_stats_cache[_ck]
        from ws.jp_import import _JP_DATA_DIR
        from ws.jp_effect import parse_jp_card
        fp = os.path.join(_JP_DATA_DIR, f"{eid}.json")
        try:
            with open(fp, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return (0, 0, 0, 0, 0)
        full = partial_impl = failed = unknown = 0
        counted = 0
        for d in data:
            txt = d.get("text") or ""
            if not txt:
                continue
            if keys:
                # [UI-fix] 跨系列大文件：只统计本系列的集合码
                _cid = str(d.get("card_id") or "")
                if _cid.split("-", 1)[0] not in keys:
                    continue
            counted += 1
            if (d.get("completeness") or "").strip():
                partial_impl += 1    # 样式级占位/未解析动作：不算已解析
                continue
            abilities, _bk, unk = parse_jp_card(txt)
            if not unk:
                full += 1
            elif abilities:
                partial_impl += 1    # 有 unknown 段但能力部分解析（旧数据兜底）
            else:
                failed += 1
            unknown += len(unk)
        stats = (full, partial_impl, failed, unknown, counted)
        self._jp_stats_cache[_ck] = stats
        return stats

    def _update_jp_parse_label(self):
        """按当前系列刷新解析情况显示（预组与主系列分行，预组标注 [预组]）。"""
        try:
            series = (self.series_var.get() or "").strip()
            entries = self._jp_ids_for_series(series)
            if not entries:
                self.jp_parse_label.configure(text="日文新卡解析：-（当前系列无日文数据）")
                return
            parts = []
            for eid, kind, keys in entries:
                full, partial_impl, failed, unknown, total = self._jp_parse_stats(eid, keys)
                wt = total or 1
                tag = "[预组] " if kind == "td" else ""
                parts.append("%s系列%d：%d/%d 完全(%.0f%%) · 部分%d · 失败%d · unknown %d段"
                             % (tag, eid, full, total, 100.0 * full / wt,
                                partial_impl, failed, unknown))
            # 按卡盒（系列）逐行显示
            self.jp_parse_label.configure(text="日文新卡解析：" + "\n".join(parts))
        except Exception:
            pass

    def _set_jp_progress(self, text: str):
        """后台线程安全地更新抓取进度 label：消息入队，主线程 _ui_poll 轮询
        更新（Python 3.14 tkinter 禁止后台线程直接调 after/createcommand——
        直接 root.after 会 RuntimeError，done/进度均经队列由主线程处理）。
        防抖：同文本不重复投递；后台线程高频调用时合并为最后一次。"""
        try:
            if getattr(self, "_jp_progress_last", None) == text:
                return
            self._jp_progress_last = text
            q = getattr(self, "_ui_q", None)
            if q is not None:
                q.put(("progress", text))
        except Exception:
            pass

    def _decode_current_page_missing(self, idx: int = 0, batch: int = 16):
        """主线程分批同步解码当前页缺失卡图（异步预取链失效时的可靠兜底）：
        每批 16 张（每张 gdi 解码 ~5ms），批间让出事件循环；全部完成后
        整池重绘——保证当前页卡图最终全部显示（不依赖异步链是否推进）。"""
        try:
            aw = getattr(self, "_pool_art_w", None) or self.ART_W
            pw = self.app._grid_photo_width(aw)
            per_page = self.POOL_COLS * getattr(self, "_pool_rows", self.POOL_ROWS)
            page = self.pool_filtered[self.pool_page * per_page:
                                      (self.pool_page + 1) * per_page]
            missing = [cid for cid in page
                       if self.app._photo(cid, pw, cached_only=True) is None]
            if not missing:
                return
            for cid in missing[idx:idx + batch]:
                try:
                    self.app._photo(cid, max(1, round(aw / UI_SCALE / DPI_FACTOR)))
                except Exception:
                    pass
            if idx + batch < len(missing):
                self.app.root.after(30, lambda: self._decode_current_page_missing(
                    idx + batch, batch))
            else:
                self._refresh_pool()   # 全部同步解码完成：整池重绘（卡图显示）
        except Exception:
            pass

    def _log_page_state(self):
        """诊断：记录当前页每张卡的 索引命中/photo缓存 状态到 update_log
        （定位"部分卡图不显示"：idx=True ph=False = 解码/构建失败）。"""
        try:
            aw = getattr(self, "_pool_art_w", None) or self.ART_W
            pw = self.app._grid_photo_width(aw)
            per_page = self.POOL_COLS * getattr(self, "_pool_rows", self.POOL_ROWS)
            page = self.pool_filtered[self.pool_page * per_page:
                                      (self.pool_page + 1) * per_page]
            parts = []
            for cid in page[:12]:
                p = self.app.img_index.get_image(cid)
                ph = self.app._photo(cid, pw, cached_only=True) is not None
                parts.append("%s(idx=%s,ph=%s)" % (cid, bool(p), ph))
            self._diag_log("页面卡图状态: " + " ".join(parts))
        except Exception:
            pass

    def _ui_poll(self):
        """主线程轮询后台抓取消息：进度 label 更新 / 任务完成回调（done）。
        所有 tkinter 调用都在主线程执行。"""
        try:
            while True:
                kind, payload = self._ui_q.get_nowait()
                if kind == "progress":
                    try:
                        self.jp_progress_label.configure(text=payload)
                    except Exception:
                        pass
                elif kind == "done":
                    done_fn, args = payload
                    try:
                        done_fn(*args)
                    except Exception:
                        import traceback
                        traceback.print_exc()
                elif kind == "img_reloaded":
                    try:
                        self._diag_log("img_reloaded 处理，开始构建卡图")
                        payload()   # 卡图索引重建完成：重渲染（新卡图显示）
                        # 立即构建当前页卡图（索引已就绪，get_image 命中）
                        self._build_page_ready()
                        self._diag_log("img_reloaded 构建完成")
                    except Exception:
                        import traceback
                        traceback.print_exc()
        except Exception:
            pass   # queue.Empty（无消息）→ 继续轮询
        # 自动重试缺失卡图：每 10s 检查当前页——有图路径但缓存未命中
        # （首次解码失败/失败缓存 TTL 到期）→ 重绘触发重新解码，自动恢复
        try:
            now = time.time()
            if now - getattr(self, "_last_img_retry", 0.0) >= 10.0:
                self._last_img_retry = now
                need = False
                aw = getattr(self, "_pool_art_w", None) or self.ART_W
                for cid in getattr(self, "pool_filtered", [])[
                        :self.POOL_COLS * getattr(self, "_pool_rows", self.POOL_ROWS)]:
                    try:
                        if cid and self.app.img_index.get_image(cid):
                            if self.app._photo(cid, max(1, round(aw / UI_SCALE / DPI_FACTOR)),
                                               cached_only=True) is None:
                                need = True
                                break
                    except Exception:
                        pass
                if need:
                    self._refresh_pool()
        except Exception:
            pass
        try:
            self._poll_after = self.app.root.after(150, self._ui_poll)
        except Exception:
            pass

    def _diag_log(self, msg: str):
        """诊断日志（update_log.txt 追加一行）。"""
        try:
            import datetime as _dt, os as _os2
            from ws.jp_import import _JP_DATA_DIR as _JPD
            with open(_os2.path.join(_JPD, "update_log.txt"),
                      "a", encoding="utf-8") as _f:
                _f.write("%s %s\n"
                         % (_dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))
        except Exception:
            pass

    def _stop_ui_poll(self):
        try:
            if getattr(self, "_poll_after", None) is not None:
                self.app.root.after_cancel(self._poll_after)
                self._poll_after = None
        except Exception:
            pass

    def _jp_manual_update(self):
        """更新最新系列：抓取官网 newest_flg==1 的系列 → 解析入库 → 下载卡图
        → 附官网发售情报（即将发售清单）与每日新卡跟踪（上次以来新增卡号）
        → 刷新卡池与解析显示（与当前系列选择无关）。"""
        from tkinter import messagebox
        btn = self.jp_update_btn
        btn.configure(state="disabled", text="更新中…")
        self._set_jp_progress("正在获取官网最新系列列表…")

        def worker():
            import datetime
            import os as _os
            import time as _time
            from ws.jp_fetch import (fetch_expansions, fetch_new_releases,
                                     fetch_cards, track_card_releases)
            from ws.jp_import import (import_expansion_fast,
                                      save_jp_expansion_names)
            from ws.jp_import import _JP_DATA_DIR as _JP_DATA, _JP_IMG_ROOT as _JP_IMG
            # 诊断日志：每次更新写 jp_data/update_log.txt（网络/抓取失败时
            # 把该文件发给开发者即可定位原因）
            _log_path = _os.path.join(_JP_DATA, "update_log.txt")

            def _log(msg: str):
                try:
                    with open(_log_path, "a", encoding="utf-8") as f:
                        f.write(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
                except Exception:
                    pass

            lines = []
            ok = True
            _log("== 更新最新系列 开始 ==")
            _t0 = _time.time()
            try:
                exps = fetch_expansions()
                _log("fetch_expansions: %d 个系列, %.1fs" % (len(exps), _time.time() - _t0))
            except Exception as e:
                _log("fetch_expansions 失败: %r" % (e,))
                return [f"获取官网系列列表失败：{e!r}"], False
            try:
                # 落盘官网系列/卡盒名（title 作品归属）→ 新系列/新卡盒显示官网名
                save_jp_expansion_names(exps)
            except Exception:
                pass
            ids = [e["id"] for e in exps if e.get("newest_flg") == 1]
            if not ids:
                return ["官网暂无标记为最新（newest_flg）的系列。"], False
            names = {e["id"]: e["name"] for e in exps}
            lines.append("最新系列：" + "、".join(f"{i}({names.get(i,'')})" for i in ids))
            # 官网发售情报（products 页：即将发售/已发售产品清单，独立于 newest_flg）
            try:
                self._set_jp_progress("正在获取官网发售情报…")
                rel = fetch_new_releases(pages=2)
                today = datetime.date.today().isoformat()
                upcoming = [r for r in rel if r.get("release_date") and
                            r["release_date"] >= today]
                lines.append("官网发售情报：共 %d 个系列（即将发售 %d 个）"
                             % (len(rel), len(upcoming)))
                for r in upcoming[:8]:
                    lines.append("  %s %s（%s）" % (r["release_date"], r["name"],
                                                   r["type"] or "类型未识别"))
                if len(upcoming) > 8:
                    lines.append("  …另有 %d 个即将发售系列" % (len(upcoming) - 8))
            except Exception as e:
                lines.append("获取发售情报失败：%r" % e)
            n_total = len(ids)
            for idx, eid in enumerate(ids, 1):
                _t1 = _time.time()
                try:
                    self._set_jp_progress(f"更新最新系列 {idx}/{n_total}：抓取数据…")
                    items = fetch_cards(eid)   # 只抓一次官网，导入/跟踪/校验共用
                    _log("系列%d（%s）抓取 %d 张, %.1fs"
                         % (eid, names.get(eid, ""), len(items), _time.time() - _t1))
                    # 新系列进入系列前缀映射（下次系列下拉即可选择）
                    try:
                        from ws.jp_fetch import update_prefix_map_from_items
                        update_prefix_map_from_items(eid, items)
                    except Exception:
                        pass
                    # 每日新卡跟踪（快照对比）
                    track = track_card_releases(eid, items=items)
                    # 已导入（已发售）系列：官网卡图与本地逐一比对；齐全且
                    # 无每日新卡 → 不重新解析、不重新下载
                    local_json = _os.path.join(_JP_DATA, f"{eid}.json")
                    pics = list(dict.fromkeys(
                        (i.get("picture") or "").strip() for i in items
                        if (i.get("picture") or "").strip()))
                    missing = [p for p in pics
                               if not _os.path.isfile(
                                   _os.path.join(_JP_IMG, p.replace("/", _os.sep)))]
                    if (_os.path.isfile(local_json) and not missing
                            and not track["new"]):
                        lines.append(
                            "系列%d（%s）：官网卡图 %d 张本地齐全，每日新卡 0 张 → 跳过更新"
                            % (eid, names.get(eid, ""), len(pics)))
                        continue
                    # 并行：解析卡数据 + 线程池并发下载卡图
                    stats = import_expansion_fast(
                        eid, items=items,
                        progress=lambda t, i=idx, n=n_total, e=eid:
                            self._set_jp_progress(f"更新最新系列 {i}/{n}：{t}"),
                        img_progress=lambda d, tt, i=idx, n=n_total, e=eid:
                            self._set_jp_progress(
                                f"更新最新系列 {i}/{n}：下载卡图 {d}/{tt}"))
                    wt = max(stats["with_text"], 1)
                    full_n = stats["full"]
                    impl_n = stats.get("partial_impl", 0)
                    lines.append("系列%d（%s）：%d 卡，完全解析 %d (%.1f%%)，部分实现 %d，unknown %d 段"
                                 % (eid, names.get(eid, ""), stats["total"],
                                    full_n, 100.0 * full_n / wt,
                                    impl_n, stats["unknown_segs"]))
                    lines.append("  下载卡图 %d 张" % stats["downloaded"])
                    _mimg = stats.get("images_total", 0) - stats["downloaded"]
                    if _mimg > 0:
                        lines.append("  卡图缺失 %d 张（网络波动，可再次抓取补齐）"
                                     % _mimg)
                    if missing:
                        lines.append("  官网卡图缺失 %d 张，已补下载" % len(missing))
                    if track["baseline"]:
                        lines.append("  已建立每日新卡跟踪基线（官网当前收录 %d 张）"
                                     % track["total"])
                    else:
                        newn = track["new"]
                        lines.append("  每日新卡：自上次更新新增 %d 张" % len(newn))
                        for c in newn[:10]:
                            lines.append("    %s %s" % (c["number"], c["name"]))
                        if len(newn) > 10:
                            lines.append("    …另有 %d 张" % (len(newn) - 10))
                except Exception as e:
                    _log("系列%d（%s）抓取失败: %r (%.1fs)"
                         % (eid, names.get(eid, ""), e, _time.time() - _t1))
                    lines.append("系列%d 失败：%r" % (eid, e))
                    ok = False
                if idx < n_total:
                    _time.sleep(1.0)   # 系列间间隔：降低官网限流（429/超时）概率
            _log("== 更新最新系列 结束（ok=%s）==" % ok)
            # 诊断：成功/失败均记录卡池状态（定位"下载后看不到卡"）
            try:
                import ws_client as _W2
                import datetime as _dt2, os as _os3
                from ws.jp_import import _JP_DATA_DIR as _JPD2
                with open(_os3.path.join(_JPD2, "update_log.txt"),
                          "a", encoding="utf-8") as _f2:
                    _f2.write("%s 抓取完成(ok=%s): _cards=%d _cards_jp=%d\n"
                              % (_dt2.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                 ok, len(_W2._cards), len(_W2._cards_jp)))
            except Exception:
                pass
            return lines, ok

        def done(lines, ok):
            self._diag_log("done 开始（更新最新系列, ok=%s）" % ok)
            try:
                btn.configure(state="normal", text="更新最新系列")
            except Exception:
                pass
            self._set_jp_progress("")
            # 强制同步 self.cards 到全局 _cards（引用断裂时刷新后 pool 空）
            try:
                import ws_client as _W3
                if self.cards is not _W3._cards:
                    self.cards = _W3._cards
            except Exception:
                pass
            # 重新加载 jp 卡并刷新
            try:
                from ws_client import _cards_jp
                from ws.jp_import import load_jp_cards
                _cards_jp.clear()
                _cards_jp.update(load_jp_cards())
                import ws_client as _W
                _W.rebuild_cards()
                added = len(_cards_jp)
                self._jp_stats_cache.clear()   # 数据可能更新，解析统计缓存失效
                self._jp_series_cache = None      # 前缀映射可能变化
                # 官网系列/卡盒名索引缓存失效（新导入系列/卡盒显示官网名）
                try:
                    from ws.tkui import DeckEditor
                    DeckEditor._series_name_cache = None
                except Exception:
                    pass
                # 重置筛选为"全部"：下载的卡立即可见
                try:
                    self.series_var.set("全部")
                    self.set_var.set("全部")
                except Exception:
                    pass
                self.series_list = self._collect_series()
                self.series_opts = ["全部"] + list(self.series_list)
                self._apply_filters()
                self._update_jp_parse_label()
                self._update_jp_source_btn()
                self._reload_img_index(on_done=self._refresh_pool)   # 后台重建索引 + 完成后重渲染（新卡图显示，不卡主线程）
                lines.append("日文卡数据源共 %d 张" % added)
                if added == 0:
                    lines.append("")
                    lines.append("提示：本次未抓到任何日文卡。")
                    lines.append("请检查到 ws-tcg.com 的网络连通性；慢网络下每个系列")
                    lines.append("抓取会自动重试，但仍可能超时失败，可稍后重试，")
                    lines.append("或改用「抓取当前系列」单独抓某一个系列。")
                    lines.append("详细日志：jp_data/update_log.txt（发送给开发者可定位原因）")
            except Exception as e:
                lines.append("刷新卡池失败：%r" % e)
            self._diag_log("done 完成（更新最新系列）: pool_filtered=%d"
                           % len(getattr(self, "pool_filtered", [])))
            messagebox.showinfo("更新最新系列完成" if ok else "更新最新系列（部分失败）",
                                "\n".join(lines))

        def _run():
            lines, ok = worker()
            # 后台线程完成 → 消息入队，主线程 _ui_poll 调 done
            # （Python 3.14 tkinter 禁止后台线程直接 root.after）
            try:
                self._ui_q.put(("done", (done, (lines, ok))))
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True).start()

    # ---------------- 从官网抓取当前系列 + 数据源切换 ----------------
    def _pick_official_series(self):
        """弹官网全部系列选择框（实时 fetch_expansions，含本地未导入的 ✦新
        系列），选中一个系列（卡盒）直接抓取。用于：系列栏为'全部'/空、或
        目标系列不在本地映射/最新列表时（onboarding 与发现新系列）。"""
        from tkinter import messagebox
        from threading import Thread
        top = tk.Toplevel(self.app.root)
        top.title("选择要下载的官网系列")
        top.configure(bg="#242936")
        try:
            top.attributes("-topmost", self.app._topmost_val())
        except Exception:
            pass
        f = tk.Frame(top, bg="#242936", padx=SZ(12), pady=SZ(10))
        f.pack(fill="both", expand=True)
        # [R492] **WS / WSR 类型切换**：两个官网是独立站点（ws-tcg.com / ws-rose.com）、
        #   商品编号体系也不同（WS 用数字 eid，WSR 用 R01–R12 / PR）⇒ 单选切换数据源。
        kind_var = tk.StringVar(value="WS")
        _kf = tk.Frame(f, bg="#242936")
        _kf.pack(fill="x", pady=(0, 6))
        for _v, _t in (("WS", "WS 原版（ws-tcg.com）"),
                       ("WSR", "WSR 玫瑰（ws-rose.com）")):
            tk.Radiobutton(_kf, text=_t, value=_v, variable=kind_var,
                           bg="#242936", fg="#e8e8ea", selectcolor="#2d3342",
                           activebackground="#242936", activeforeground="#e8c35a",
                           font=("Microsoft YaHei", max(SZ(10), 7)),
                           command=lambda: _reload()).pack(side="left", padx=(0, 14))
        search_var = tk.StringVar()
        tk.Entry(f, textvariable=search_var, bg="#2d3342", fg="#e8e8ea",
                 insertbackground="#e8e8ea", width=52,
                 font=("Microsoft YaHei", max(SZ(11), 7))).pack(fill="x", pady=(0, 6))
        lb = tk.Listbox(f, bg="#2d3342", fg="#e8e8ea",
                        font=("Microsoft YaHei", max(SZ(11), 7)),
                        selectbackground="#e8c35a", selectforeground="#1a1d24",
                        activestyle="none", bd=0, highlightthickness=0,
                        exportselection=False, width=64, height=16)
        lb.pack(fill="both", expand=True)
        status = tk.Label(f, text="正在获取官网系列列表…", bg="#242936", fg="#9aa0ad",
                          font=("Microsoft YaHei", max(SZ(10), 7)))
        status.pack(fill="x", pady=(4, 0))
        # [R492] `gen` = 加载代号（切换类型时自增，旧线程的结果作废）；
        #   `kind` = 当前数据源，**只由主线程写入** —— 后台 `_load` 绝不能读 Tk 变量
        #   （tkinter 禁止跨线程碰 Tk：子线程 `kind_var.get()` 会抛
        #   RuntimeError('main thread is not in main loop')，列表永远空）。
        state = {"all": [], "exps": None, "err": None, "gen": 0, "kind": "WS"}

        def _refresh(*_a):
            kw = search_var.get().strip().lower()
            lb.delete(0, "end")
            for it in state["all"]:
                if not kw or kw in it.lower():
                    lb.insert("end", it)

        search_var.trace_add("write", _refresh)

        # 后台线程获取官网系列列表，主线程 after 轮询填充（点击立即弹窗，
        # 不阻塞 UI；加载完成前显示"正在获取…"）
        def _load(gen):
            # 本函数在**后台线程**运行：只读 state["kind"]，不碰任何 Tk 对象
            try:
                if state["kind"] == "WSR":
                    from ws import wsr_fetch as _wf
                    exps = _wf.fetch_expansions()
                else:
                    from ws.jp_fetch import fetch_expansions
                    exps = fetch_expansions()
            except Exception as e:                                               # noqa: BLE001
                if gen == state["gen"]:
                    state["err"] = e
                return
            # 只有当前代的结果才写回（切换类型后旧线程返回的列表直接丢弃）
            if gen == state["gen"]:
                state["exps"] = exps

        def _reload():
            """首次加载 / 切换 WS-WSR：换代号并重抓（旧代结果丢弃）。"""
            state["gen"] += 1
            state["kind"] = kind_var.get()      # 只在此处（主线程）读 Tk 变量
            state["all"] = []
            state["exps"] = None
            state["err"] = None
            try:
                lb.delete(0, "end")
            except Exception:
                pass
            status.configure(text="正在获取%s列表…"
                             % ("WSR 商品" if state["kind"] == "WSR" else "官网系列"))
            Thread(target=_load, args=(state["gen"],), daemon=True).start()
            # `_poll` 在本行之后才定义 ⇒ 必须用 lambda 延迟解析名称
            self.app.root.after(100, lambda: _poll())

        _reload()

        def _fill():
            exps = state["exps"]
            if state["kind"] == "WSR":
                # WSR 用商品代号（R01–R12 / PR）。[R497] 与 WS 模式同口径：
                # 用 `jp_data/<eid>.json` 是否存在判断「已下载」，未下载的标 ✦新
                # （R492 时写死「本地一律未导入」，R495 合并后该前提已不成立）。
                _imported = set()
                try:
                    import os as _os
                    from ws.jp_import import _JP_DATA_DIR
                    _imported = {int(fn[:-5]) for fn in _os.listdir(_JP_DATA_DIR)
                                 if fn.endswith(".json") and fn[:-5].isdigit()}
                except Exception:
                    pass
                from ws import wsr_fetch as _wf
                all_items = []
                # [R501] **不再 reversed**：WSR 官网的 `cardlist` 本身按「新→旧」返回
                #   （R12…R01），与 WS 官网相反（WS 是旧→新，故那边需要 reversed）。
                #   照抄 reversed 会把最新的商品压到最底下 —— 这里直接用官网顺序，
                #   最新的排在最上面，与 WS 的观感一致。
                for e in exps:
                    _mark = ""
                    try:
                        if _wf.wsr_eid(e["id"]) not in _imported:
                            _mark = " ✦新"
                    except Exception:
                        _mark = " ✦新"       # 认不出代号 ⇒ 当作未下载
                    all_items.append("%s（%s）%s" % (e.get("title", ""), e["id"], _mark))
                state["all"] = all_items
                _refresh()
                status.configure(text="共 %d 个 WSR 商品（%d 个未下载 = ✦新）"
                                 % (len(all_items),
                                    sum(1 for x in all_items if "✦新" in x)))
                return
            imported = set()
            eid_prefixes: dict = {}
            try:
                import os as _os
                from ws.jp_import import _JP_DATA_DIR, load_series_prefix_map
                imported = {int(fn[:-5]) for fn in _os.listdir(_JP_DATA_DIR)
                            if fn.endswith(".json") and fn[:-5].isdigit()}
                _pm = load_series_prefix_map()
                for _p, _v in _pm.items():
                    for _k in ("td", "main"):
                        for _i in _v.get(_k, []):
                            eid_prefixes.setdefault(_i, []).append(_p)
            except Exception:
                pass
            all_items = []
            # 官网 API 按发售日倒序（新在上）；列表改为旧→新（最早系列在上）
            for e in reversed(exps):
                mark = "" if e["id"] in imported else " ✦新"
                pfx = "/".join(sorted(set(eid_prefixes.get(e["id"], []))))
                pfx_txt = ("[%s] " % pfx) if pfx else ""
                # 标注本地系列归属（与本地下拉一致）：有前缀 → 本地系列显示名；
                # 新系列（无前缀）→ 直接官网名。官网选择框是卡盒粒度、本地
                # 下拉是系列粒度，加归属标注避免"对不上"。
                local_series = ""
                if pfx:
                    try:
                        local_series = self._series_display(pfx.split("/")[0])
                    except Exception:
                        local_series = ""
                if local_series and local_series != pfx.split("/")[0]:
                    all_items.append("%s | %s（%s）%s%s"
                                     % (local_series, e.get("name", ""), e["id"],
                                        pfx_txt, mark))
                else:
                    all_items.append("%s（%s）%s%s" % (e.get("name", ""), e["id"],
                                                       pfx_txt, mark))
            state["all"] = all_items
            _refresh()
            status.configure(text="共 %d 个系列（新 = 系列未下载；可搜作品名/前缀）"
                             % len(all_items))

        def _poll():
            if state["err"] is not None:
                status.configure(text="获取官网系列列表失败：%r" % (state["err"],))
                try:
                    self.jp_fetch_btn.configure(
                        text=getattr(self, "_jp_btn_prev", "选取官网系列"))
                except Exception:
                    pass
                self.app.root.after(1800, top.destroy)
                return
            if state["exps"] is None:
                self.app.root.after(100, _poll)
                return
            try:
                _fill()
            except Exception:
                pass

        self.app.root.after(100, _poll)
        # 弹窗创建后立即相对主窗口居中（初始即居中，避免生成后再转移的跳动；
        # 只定位不固定尺寸——内容自适应高度，底部按钮不被裁）
        try:
            top.update_idletasks()
            rx = self.app.root.winfo_rootx()
            ry = self.app.root.winfo_rooty()
            rw = max(self.app.root.winfo_width(),
                     self.app.root.winfo_reqwidth())
            rh = max(self.app.root.winfo_height(),
                     self.app.root.winfo_reqheight())
            w = top.winfo_reqwidth()
            h = top.winfo_reqheight()
            top.geometry(f"+{rx + (rw - w) // 2}+{ry + (rh - h) // 2}")
        except Exception:
            pass

        def _pick(_e=None):
            sel = lb.curselection()
            if not sel:
                return
            txt = lb.get(sel[0])
            # 列表项格式：名（eid）[前缀] ✦新 —— 用正则提取 eid（前缀/标记
            # 会出现在 eid 之后，rsplit 方式会解析失败导致点击无反应）
            import re as _re
            if state["kind"] == "WSR":
                # WSR 列表项格式：商品名（R12）[ ✦新]。
                # [R497b] **取最后一个 `（…）`**：商品名自身可能带括号（如「（再版）」），
                # 未下载项行尾还有「 ✦新」标记 —— 原来锚定行尾的写法遇到标记就解析失败，
                # 点击后静默无反应（R497 引入的回归，本步修掉）。
                _m2 = None
                for _m in _re.finditer(r"（([A-Za-z0-9\-]+)）", txt):
                    _m2 = _m
                if not _m2:
                    return
                _exp = _m2.group(1)
                try:
                    top.destroy()
                except Exception:
                    pass
                self._wsr_fetch_expansion(_exp)
                return
            m = _re.search(r"（(\d+)）", txt)
            if not m:
                return
            eid = int(m.group(1))
            try:
                top.destroy()
            except Exception:
                pass
            self._jp_fetch_eid(eid)

        def _cancel(_e=None):
            try:
                self.jp_fetch_btn.configure(
                    text=getattr(self, "_jp_btn_prev", "选取官网系列"))
            except Exception:
                pass
            try:
                top.destroy()
            except Exception:
                pass

        btns = tk.Frame(f, bg="#242936")
        btns.pack(pady=(6, 0))
        tk.Button(btns, text="下载选中系列", command=_pick, bg="#4a6a5a", fg="#e8e8ea",
                  bd=0, padx=14, pady=4,
                  font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(side="left", padx=6)
        tk.Button(btns, text="取消", command=_cancel, bg="#39415a", fg="#e8e8ea",
                  bd=0, padx=14, pady=4,
                  font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left", padx=6)
        lb.bind("<Double-1>", _pick)
        lb.bind("<Return>", _pick)
        lb.bind("<Escape>", _cancel)
        # 右上角 X 关闭：同样恢复按钮文本（与取消一致）
        try:
            top.protocol("WM_DELETE_WINDOW", _cancel)
        except Exception:
            pass

    def _wsr_fetch_expansion(self, expansion: str):
        """[R492] 抓一个 **WSR** 商品（ws-rose.com）并落 `wsr_data/wsr_cards.json`。

        【R496 口径变更】R491 的「先隔离，保全 A 类清零」已被用户裁决取代
        （R495「先直接合并」，R12 已并入 `jp_data/`）⇒ 不再有「不能进 `jp_data/`」的限制。
        """
        import threading as _th
        from . import app_path as _app_path

        def _work():
            lines, ok = [], True
            try:
                from ws import wsr_fetch as _wf
                self._set_jp_progress("WSR %s：抓取商品数据…" % expansion)
                # [R508] 用 `fetch_jp_items()` —— 它内部走 `_fetch_details()` 的**原始日文
                #   键名**形态；早先手写 `fetch_cards()`（返回 `normalize_card()` 的**英文
                #   键名**）+ `to_jp_item()`，会让 color/power/soul/rare 全部读不到 ⇒
                #   卡片基础字段全空（R08/R10 就是这么坏的，解析侧已报备）。
                items = _wf.fetch_jp_items(
                    expansion,
                    progress=lambda _e, _i, _n, _g=None: self._set_jp_progress(
                        "WSR %s：%d/%d" % (_e, _i, _n)))
                # 原始快照（保留，供将来对比/重放）
                import io as _io
                import json as _json
                out = _app_path("wsr_data", "wsr_cards.json")
                _dd = os.path.dirname(out)
                if _dd:
                    os.makedirs(_dd, exist_ok=True)
                old = {}
                if os.path.isfile(out):
                    try:
                        with _io.open(out, encoding="utf-8") as _fh:
                            old = _json.load(_fh) or {}
                    except Exception:
                        old = {}
                merged = {x.get("card_number"): x for x in (old.get("items") or [])}
                for x in items:
                    if x.get("card_number"):
                        merged[x["card_number"]] = x
                exps = sorted(set((old.get("expansions") or []) + [expansion]))
                with _io.open(out, "w", encoding="utf-8", newline="\n") as _fh:
                    _json.dump({"source": _wf.CARDLIST_URL,
                                "expansions": exps,
                                "count": len(merged),
                                "items": list(merged.values())},
                               _fh, ensure_ascii=False, indent=1)
                # [R496e] 完整入库：解析进 jp_data、卡图进 jp_img、登记官网系列名
                eid = _wf.wsr_eid(expansion)
                _prod = _ser = ""
                for x in items:
                    if not _prod:
                        _prod = str(x.get("product") or "").strip()
                    if not _ser:
                        _ser = str(x.get("series") or "").strip()
                    if _prod and _ser:
                        break
                from ws.jp_import import (import_expansion as _imp,
                                          register_jp_expansion_name as _reg)
                _jp_items = items        # [R508] fetch_jp_items 已是 jp item 形态
                # [R502] 卡图下载与解析**并行**（对齐 WS 的 import_expansion_fast：
                #   「线程池并发下载；主线程同步解析」）。两者互不依赖——下图的输入
                #   来自 `picture`，不需要解析结果，所以先起下载线程再跑解析。
                import threading as _th2
                _img_st = {}

                def _dl_imgs():
                    try:
                        _img_st.update(_wf.download_card_images(
                            _jp_items, out_dir=_app_path("jp_img"), layout="jp_img",
                            progress=lambda _d, _t: self._set_jp_progress(
                                "WSR %s：下载卡图 %d/%d" % (expansion, _d, _t))))
                    except Exception as _e:                                  # noqa: BLE001
                        _img_st["error"] = repr(_e)

                _dl_th = _th2.Thread(target=_dl_imgs, daemon=True)
                _dl_th.start()
                self._set_jp_progress("WSR %s：解析入库 jp_data/%d.json（卡图并行下载中）…"
                                      % (expansion, eid))
                _st = _imp(eid, items=_jp_items,
                           progress=lambda t: self._set_jp_progress(
                               "WSR %s：%s" % (expansion, t)))
                _dl_th.join()          # 等下载收尾（解析已在上面并行跑完）
                _imgs = _img_st or {"total": 0, "downloaded": 0, "skipped": 0,
                                    "failed": 0}
                _reg(eid, _prod or expansion, _ser)
                # [R500] 把 image 改成 jp_img 下的实际路径 ⇒ CardImageIndex 的
                #   「精确映射」直接命中，不依赖文件名后缀规则（高罕变体尤其需要）。
                #   ⚠ 必须在卡图下载**之后**：它要确认文件确实存在。
                try:
                    _fixed = _wf.fix_jp_image_paths(eid)
                    if _fixed:
                        lines.append("image 路径已修正 %d 张（精确映射）" % _fixed)
                except Exception:                                            # noqa: BLE001
                    pass
                # [R504] 顺带拉本系列的 **PR 卡**（对齐 WS 的 import_pr_series：
                #   官网 PR 卡盒是跨系列全集 ⇒ 按前缀精拉，不整盒下载）。
                #   官网 AJAX 不支持按作品筛选，fetch_pr_items 内部走
                #   「列表页拿卡号 → 按前缀过滤 → 只抓命中卡的详情」。
                try:
                    _pfx = ""
                    for _it in items:
                        _cn = str(_it.get("card_number") or "")
                        if "/" in _cn and "-" in _cn:
                            _pfx = _cn.split("-", 1)[0].strip().upper()
                            break
                    if _pfx:
                        self._set_jp_progress("WSR %s：抓取本系列 PR 卡…" % expansion)
                        _pr = _wf.fetch_pr_items(_pfx)
                        if _pr:
                            _pr_eid = _wf.wsr_eid("PR")
                            _pp = _app_path("jp_data", "%d.json" % _pr_eid)
                            _old_pr = []
                            if os.path.isfile(_pp):
                                try:
                                    with _io.open(_pp, encoding="utf-8") as _f:
                                        _old_pr = _json.load(_f) or []
                                except Exception:                            # noqa: BLE001
                                    _old_pr = []
                            _prst = _imp(_pr_eid, items=_pr)
                            # 合并写回：import_expansion 是整文件覆盖，而 9099
                            # 要跨多个系列累积 ⇒ 把原有卡按 card_id 去重补回。
                            if _old_pr:
                                try:
                                    with _io.open(_pp, encoding="utf-8") as _f:
                                        _new_pr = _json.load(_f) or []
                                    _nid = {c.get("card_id") for c in _new_pr}
                                    _merged = list(_new_pr) + [
                                        c for c in _old_pr
                                        if c.get("card_id") not in _nid]
                                    with _io.open(_pp, "w", encoding="utf-8",
                                                  newline="\n") as _f:
                                        _json.dump(_merged, _f, ensure_ascii=False,
                                                   indent=1)
                                except Exception:                            # noqa: BLE001
                                    pass
                            _wf.download_card_images(_pr, out_dir=_app_path("jp_img"),
                                                     layout="jp_img")
                            _wf.fix_jp_image_paths(_pr_eid)
                            lines.append(
                                "PR 卡：本系列 %s 共 %d 张 → jp_data/%d.json"
                                % (_pfx, _prst.get("total", len(_pr)), _pr_eid))
                        else:
                            lines.append("PR 卡：%s 在官网没有命中的 PR" % _pfx)
                        # [R506] 通用 PR（OS00/RPR、WSR/RPR）单独归入「WSR 通用PR」
                        #   系列 ⇒ 独立 eid，登记一次名字只作用于这两个前缀，
                        #   不污染 R01–R12 各自的系列名。内容恒定（3 张）⇒ 无需合并写回。
                        try:
                            _cpr = _wf.fetch_common_pr_items()
                            if _cpr:
                                _c_eid = _wf.COMMON_PR_EID
                                _cst = _imp(_c_eid, items=_cpr)
                                _wf.download_card_images(
                                    _cpr, out_dir=_app_path("jp_img"), layout="jp_img")
                                _wf.fix_jp_image_paths(_c_eid)
                                _reg(_c_eid, "WSR 通用PR", "WSR 通用PR")
                                lines.append(
                                    "PR 卡（通用）：%d 张 → jp_data/%d.json（系列「WSR 通用PR」）"
                                    % (_cst.get("total", len(_cpr)), _c_eid))
                        except Exception as _ce:                              # noqa: BLE001
                            lines.append("PR 卡（通用）抓取失败：%r" % _ce)
                except Exception as _pe:                                     # noqa: BLE001
                    lines.append("PR 卡抓取失败：%r" % _pe)
                lines.append(
                    "WSR %s：入库 %d 张（全解析 %d ｜ 未解析段 %d）→ jp_data/%d.json；"
                    "卡图 %d/%d 张 → jp_img/"
                    % (expansion, _st.get("total", 0), _st.get("full", 0),
                       _st.get("unknown_segs", 0), eid,
                       _imgs["downloaded"] + _imgs["skipped"], _imgs["total"]))
            except Exception as e:                                               # noqa: BLE001
                lines.append("WSR %s 失败：%r" % (expansion, e))
                ok = False
            # 刷新桌面卡池（与 _jp_fetch_eid 的 worker 同做法：后台线程改数据，
            # UI 刷新经 _ui_q 交主线程——后台线程绝不直接碰 Tk）
            try:
                import ws_client as _W
                # [R503] `load_jp_cards` 是 **ws.jp_import** 的（ws_client 里没有这个名字，
                #   写成 `_W.load_jp_cards()` 会 AttributeError → 被吞成「刷新卡池失败」）。
                #   与 `_jp_fetch_eid` 的 worker 同写法：局部导入后直接用。
                from ws.jp_import import load_jp_cards as _load_jp
                _W._cards_jp = _load_jp()
                _W.rebuild_cards()
                lines.append("卡池已刷新：jp %d 张 ｜ 合并池 %d 张"
                             % (len(_W._cards_jp), len(_W._cards)))
            except Exception as e:                                               # noqa: BLE001
                lines.append("刷新卡池失败：%r" % e)
                ok = False
            # [R498a] 交主线程收尾（恢复按钮 / 清缓存 / 重建系列列表 / 刷新卡池视图）——
            # 复用 _jp_fetch_eid 的既有队列机制，缺了这步就会出现「一直显示抓取中」
            # 且「看不到下载的卡」。
            try:
                self._ui_q.put(("done", (on_done, (lines, ok))))
            except Exception:                                                    # noqa: BLE001
                pass

        def on_done(lines, ok):
            """主线程收尾（与 `_jp_fetch_eid.done()` 同口径）。"""
            try:
                self.jp_fetch_btn.configure(
                    state="normal",
                    text=getattr(self, "_jp_btn_prev", "选取官网系列"))
            except Exception:                                                    # noqa: BLE001
                pass
            try:
                import ws_client as _W3
                if self.cards is not _W3._cards:
                    self.cards = _W3._cards
                try:
                    self.set_var.set("全部")
                except Exception:                                                # noqa: BLE001
                    pass
                self._jp_stats_cache.clear()
                self._jp_series_cache = None
                try:
                    from ws.tkui import DeckEditor as _DE
                    _DE._series_name_cache = None
                except Exception:                                                # noqa: BLE001
                    pass
                self.series_list = self._collect_series()
                self.series_opts = ["全部"] + list(self.series_list)
                # [R505] 先**重建卡图索引**再重渲染：索引是启动时扫盘建的，本次会话
                #   新下载的卡图（尤其 PR）不在里面 ⇒ 不重建就取不到路径、表现为
                #   「卡下了但没图」。_reload_img_index 自身后台跑 + 队列回调 on_done。
                self._reload_img_index(on_done=self._refresh_pool)
            except Exception:                                                    # noqa: BLE001
                try:
                    self._refresh_pool()
                except Exception:                                                # noqa: BLE001
                    pass
            self._set_jp_progress(" ｜ ".join(lines) if lines else "")

        _th.Thread(target=_work, daemon=True).start()

    def _jp_fetch_eid(self, eid: int):
        """按官网系列 id 抓取：抓取 → 更新前缀映射 → 导入解析 → 下载卡图 → 刷新。"""
        from tkinter import messagebox
        from threading import Thread
        btn = self.jp_fetch_btn
        btn.configure(state="disabled", text="抓取中…")
        self._set_jp_progress(f"系列{eid}：抓取数据…")

        def worker():
            from ws.jp_fetch import fetch_cards, update_prefix_map_from_items
            from ws.jp_import import import_expansion_fast, load_jp_cards
            import ws_client as W
            lines = []
            ok = True
            try:
                items = fetch_cards(
                    eid,
                    progress=lambda pg, pc, e=eid: self._set_jp_progress(
                        f"系列{e}：抓取数据 第 {pg}/{pc} 页…"))
                update_prefix_map_from_items(eid, items)
                stats = import_expansion_fast(
                    eid, items=items,
                    progress=lambda t: self._set_jp_progress(f"系列{eid}：{t}"),
                    img_progress=lambda d, tt: self._set_jp_progress(
                        f"系列{eid}：下载卡图 {d}/{tt}"))
                wt = max(stats["with_text"], 1)
                lines.append("系列%d：%d 卡，完全解析 %d (%.1f%%)，部分实现 %d，unknown %d 段"
                             % (eid, stats["total"], stats["full"],
                                100.0 * stats["full"] / wt,
                                stats.get("partial_impl", 0), stats["unknown_segs"]))
                lines.append("  下载卡图 %d 张" % stats["downloaded"])
            except Exception as e:
                lines.append("系列%d 失败：%r" % (eid, e))
                ok = False
            try:
                W._cards_jp = load_jp_cards()
                W.rebuild_cards()
            except Exception as e:
                lines.append("刷新卡池失败：%r" % e)
            # 诊断：成功/失败均记录卡池状态（定位"下载后看不到卡"）
            try:
                import ws_client as _W2
                import datetime as _dt2, os as _os3
                from ws.jp_import import _JP_DATA_DIR as _JPD2
                with open(_os3.path.join(_JPD2, "update_log.txt"),
                          "a", encoding="utf-8") as _f2:
                    _f2.write("%s 抓取完成(ok=%s): _cards=%d _cards_jp=%d\n"
                              % (_dt2.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                 ok, len(_W2._cards), len(_W2._cards_jp)))
            except Exception:
                pass
            return lines, ok

        def done(lines, ok):
            self._diag_log("done 开始（_jp_fetch_eid eid=%d, ok=%s）" % (eid, ok))
            try:
                btn.configure(state="normal",
                              text=getattr(self, "_jp_btn_prev", "选取官网系列"))
            except Exception:
                pass
            self._set_jp_progress("")
            try:
                # 强制同步 self.cards 到全局 _cards（下载/导入后 _cards 内容
                # 更新；若引用断裂（self.cards 仍是旧空 dict）会导致刷新后
                # pool_filtered=0 —— 卡牌库不显示）
                import ws_client as _W3
                _same = self.cards is _W3._cards
                if not _same:
                    self.cards = _W3._cards
                self._diag_log("done 引用: self.cards=%d 同一对象=%s"
                               % (len(self.cards), _same))
                # 重置筛选为"全部"后，把系列下拉同步到刚下载的系列
                # （官网选取文本 ↔ 本地下拉文本一致，用户可确认下载位置）
                try:
                    self.set_var.set("全部")
                except Exception:
                    pass
                self._jp_stats_cache.clear()
                self._jp_series_cache = None
                try:
                    from ws.tkui import DeckEditor
                    DeckEditor._series_name_cache = None
                except Exception:
                    pass
                self.series_list = self._collect_series()
                self.series_opts = ["全部"] + list(self.series_list)
                # 同步：定位刚下载系列在本地系列下拉中的显示名
                try:
                    from ws.jp_import import load_series_prefix_map as _lspm
                    _pm = _lspm()
                    _pfx = ""
                    for _p, _v in _pm.items():
                        for _k in ("td", "main"):
                            if eid in _v.get(_k, []):
                                _pfx = _p.split("/")[0]
                                break
                        if _pfx:
                            break
                    if _pfx:
                        for _name, _prefixes in self._series_groups().items():
                            if _pfx.upper() in {str(x).upper() for x in _prefixes}:
                                self.series_var.set(_name)
                                break
                except Exception:
                    pass
                self._apply_filters()
                self._update_jp_parse_label()
                self._update_jp_source_btn()
                self._reload_img_index(on_done=self._refresh_pool)   # 后台重建索引 + 完成后重渲染（新卡图显示，不卡主线程）
            except Exception as e:
                lines.append("卡牌库刷新失败：%r" % (e,))
                try:
                    import datetime as _dt, os as _os2, traceback as _tb
                    from ws.jp_import import _JP_DATA_DIR as _JPD
                    with open(_os2.path.join(_JPD, "update_log.txt"),
                              "a", encoding="utf-8") as _f:
                        _f.write(_dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S ")
                                 + "卡牌库刷新失败:\n%s\n" % _tb.format_exc())
                except Exception:
                    pass
            self._diag_log("done 完成: pool_filtered=%d series_var=%s"
                           % (len(getattr(self, "pool_filtered", [])),
                              self.series_var.get()))
            messagebox.showinfo("抓取完成" if ok else "抓取（部分失败）",
                                "\n".join(lines))

        def _run():
            lines, ok = worker()
            try:
                self._ui_q.put(("done", (done, (lines, ok))))
            except Exception:
                pass

        Thread(target=_run, daemon=True).start()

    def _current_series_prefixes(self) -> List[str]:
        """当前系列显示名 → 该系列所有 set 前缀（如 'CSM/S96'）；无/全部返回空。"""
        series = (self.series_var.get() or "").strip()
        if not series or series == "全部":
            return []
        return self._sets_of_series(series)

    @staticmethod
    def _wsr_exp_for_prefixes(prefixes) -> str:
        """[R496c] 前缀属于 **WSR** 卡号体系时返回其官网商品号，否则返回 ""。

        WSR 卡号形如 `OS12/R12-001`（`<作品号>/<商品号>-<编号>`）⇒ 商品号取 `/` 后半段
        （`OS12/R12` ⇒ `R12`）。单段前缀（`OS01`）原样当商品号试。
        ⚠ `OSK` 开头的**不是** WSR（用户口径），直接跳过。
        """
        for p in (prefixes or []):
            parts = str(p).split("/")
            head = parts[0].strip().upper()
            if not head.startswith("OS") or head.startswith("OSK"):
                continue
            tail = parts[-1].strip().upper()
            if tail and tail != head:
                return tail
            if head.startswith("OS") and len(parts) == 1:
                return head
        return ""

    def _sync_fetch_btn_text(self):
        """抓取/选取按钮文本按当前功能实时同步：
        - 系列栏已选具体系列 → 「抓取当前系列」（抓当前系列/卡盒）
        - 系列栏为「全部」/空 → 「选取官网系列」（弹官网全部系列列表选择）
        仅当按钮不在抓取中（文本不是「抓取中…」等临时态）时更新。"""
        try:
            if self.jp_fetch_btn.cget("text") in ("抓取中…",):
                return
            series = (self.series_var.get() or "").strip()
            want = "抓取当前系列" if series and series != "全部" else "选取官网系列"
            if self.jp_fetch_btn.cget("text") != want:
                self.jp_fetch_btn.configure(text=want)
        except Exception:
            pass

    def _jp_fetch_current_series(self):
        """从官网抓取当前系列（细分到卡盒/编号组 set，预组与主系列分开）：
        建/查 前缀→系列id 映射 → 抓取解析入库 → 下载卡图 → 刷新卡池。
        系列含多个卡盒时先弹选择框让用户挑要抓的卡盒。
        系列栏为 '全部'/空（或无当前系列）时：弹出官网全部系列选择框
        （实时 fetch_expansions，含本地未导入的 ✦新 系列），选系列直接下载。"""
        from tkinter import messagebox
        # 记录操作前按钮文本：抓取完成/取消/弹窗关闭/获取失败后恢复原样
        self._jp_btn_prev = self.jp_fetch_btn.cget("text")
        prefixes = self._current_series_prefixes()
        if not prefixes:
            # 系列栏为'全部'/空：按钮实际功能是「选取官网系列」
            # （弹官网全部系列列表选一个抓取），按钮文本同步切换
            try:
                self.jp_fetch_btn.configure(text="选取官网系列")
            except Exception:
                pass
            self._pick_official_series()
            return
        # [R496c] 当前系列属于 WSR 卡号体系（OS…，排除 OSK）⇒ 走 WSR 抓取途径
        _wsr_exp = self._wsr_exp_for_prefixes(prefixes)
        if _wsr_exp:
            try:
                self.jp_fetch_btn.configure(text="抓取中…")
            except Exception:
                pass
            self._wsr_fetch_expansion(_wsr_exp)
            return
        # 若 set 下拉已选具体卡盒（含预组项），只抓该卡盒
        set_val = (self.set_var.get() or "").strip()
        if set_val and set_val != "全部":
            keys = getattr(self, "_set_name_keys", {}).get(set_val) or []
            chosen = [(k, kd) for (k, kd, *_e) in keys if k in prefixes]
            if chosen:
                self._jp_fetch_sets(chosen)
                return
        # 多卡盒/多官网系列：弹选择框（选项含预组/主系列区分）
        scope = self._current_scope_sets()
        # 估算各前缀匹配的官网 eid 总数（本地映射，无网络）——
        # >1 时弹官网卡盒选择框（eid 粒度），避免"前缀匹配多个官网卡盒
        # 却直接全部下载"（如卡池空时番号兜底 IMC→8 个卡盒）
        try:
            from ws.jp_import import load_series_prefix_map
            _pm = load_series_prefix_map()
            _est = sum(
                len((_pm.get(p.upper()) or _pm.get(p) or {}).get(kd, []))
                for (p, kd) in scope)
        except Exception:
            _est = 0
        if len(scope) > 1 or _est > 1:
            self._pick_scope_eids(scope)
            return
        self._jp_fetch_sets(scope)

    def _pick_scope_eids(self, scope: List[tuple]):
        """弹该系列官网卡盒选择框（eid 粒度）：列出 scope 各前缀匹配的官网
        系列卡盒（本地映射 + 官网名），用户选一个下载——避免前缀匹配多个
        官网卡盒时不询问直接全部下载。本地映射缺失（新系列）时回退按前缀
        全部下载。"""
        from tkinter import messagebox
        try:
            from ws.jp_import import load_series_prefix_map, load_jp_expansion_names
            _pm = load_series_prefix_map()
            _en = load_jp_expansion_names() or {}
        except Exception:
            _pm, _en = {}, {}
        items: List[tuple] = []   # [(eid, 显示名)]
        for (p, kd) in scope:
            _slot = _pm.get(p.upper()) or _pm.get(p) or {}
            for eid in _slot.get(kd, []):
                name = (_en.get(str(eid)) or {}).get("name") or f"系列{eid}"
                tag = " [预组]" if kd == "td" else ""
                items.append((eid, f"{name}{tag}（{eid}）"))
        if not items:
            # 本地映射缺失（官网新系列等）：按前缀全部下载
            self._jp_fetch_sets(scope)
            return
        top = tk.Toplevel(self.app.root)
        top.title("选择要抓取的官网卡盒")
        top.configure(bg="#242936")
        try:
            top.attributes("-topmost", self.app._topmost_val())
        except Exception:
            pass
        f = tk.Frame(top, bg="#242936", padx=SZ(12), pady=SZ(10))
        f.pack(fill="both", expand=True)
        tk.Label(f, text="该系列匹配多个官网卡盒，选择要抓取的一个：",
                 bg="#242936", fg="#e8e8ea",
                 font=("Microsoft YaHei", max(SZ(11), 7))).pack(pady=(0, 6))
        lb = tk.Listbox(f, bg="#2d3342", fg="#e8e8ea",
                        font=("Microsoft YaHei", max(SZ(11), 7)),
                        selectbackground="#e8c35a", selectforeground="#1a1d24",
                        activestyle="none", bd=0, highlightthickness=0,
                        exportselection=False, height=min(12, len(items)),
                        width=56)
        lb.pack(fill="both", expand=True)
        for (_eid, disp) in items:
            lb.insert("end", disp)

        def _pick(_e=None):
            sel = lb.curselection()
            if not sel:
                return
            eid = items[sel[0]][0]
            try:
                top.destroy()
            except Exception:
                pass
            self._jp_fetch_eid(eid)

        def _cancel(_e=None):
            try:
                top.destroy()
            except Exception:
                pass

        btns = tk.Frame(f, bg="#242936")
        btns.pack(pady=(6, 0))
        tk.Button(btns, text="下载选中卡盒", command=_pick, bg="#4a6a5a",
                  fg="#e8e8ea", bd=0, padx=14, pady=4,
                  font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(side="left", padx=6)
        tk.Button(btns, text="取消", command=_cancel, bg="#39415a", fg="#e8e8ea",
                  bd=0, padx=14, pady=4,
                  font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left", padx=6)
        lb.bind("<Double-1>", _pick)
        lb.bind("<Return>", _pick)
        lb.bind("<Escape>", _cancel)
        # 弹窗相对主窗口居中（只定位，不固定尺寸）
        try:
            top.update_idletasks()
            rx = self.app.root.winfo_rootx()
            ry = self.app.root.winfo_rooty()
            rw = max(self.app.root.winfo_width(),
                     self.app.root.winfo_reqwidth())
            rh = max(self.app.root.winfo_height(),
                     self.app.root.winfo_reqheight())
            w = top.winfo_reqwidth()
            h = top.winfo_reqheight()
            top.geometry(f"+{rx + (rw - w) // 2}+{ry + (rh - h) // 2}")
        except Exception:
            pass

    def _pick_set(self, scope: List[tuple], title: str, prompt: str,
                  action_label: str, on_pick):
        """通用 Toplevel 卡盒选择框：scope=[(set前缀, kind)]，
        列出各卡盒（预组项标注 [预组]），用户点选后回调 on_pick((prefix, kind))。"""
        pop = tk.Toplevel(self.app.root)
        pop.title(title)
        pop.configure(bg="#242936")
        try:
            pop.attributes("-topmost", self.app._topmost_val())
        except Exception:
            pass
        tk.Label(pop, text=prompt, bg="#242936", fg="#e8e8ea",
                 font=("Microsoft YaHei", max(SZ(11), 7))).pack(padx=10, pady=6)
        lb = tk.Listbox(pop, bg="#2d3342", fg="#e8e8ea",
                        font=("Microsoft YaHei", max(SZ(11), 7)),
                        selectbackground="#e8c35a", selectforeground="#1a1d24",
                        activestyle="none", bd=0, highlightthickness=0,
                        exportselection=False, height=min(12, len(scope)),
                        width=46)
        lb.pack(padx=10, pady=4)
        for (p, kd) in scope:
            # 与卡盒下拉一致：优先官网 expansion 名（含 [TD+]/[ID] 前缀）
            disp = self._official_set_name(p, kd) or self._set_display(p)
            suffix = ""
            if kd == "td" and not disp.startswith("["):
                suffix = " [预组]"
            lb.insert("end", f"{disp}{suffix}  ({p})")
        lb.selection_set(0)
        # 定位到主窗口中心（跟随窗口所在显示器，副屏不落回主屏）
        try:
            pop.update_idletasks()
            self.app._place_centered(pop, pop.winfo_reqwidth(), pop.winfo_reqheight())
        except Exception:
            pass

        def confirm(_e=None):
            try:
                sel = lb.curselection()
                if sel:
                    item = scope[sel[0]]
                    pop.destroy()
                    on_pick(item)
            except Exception:
                import traceback
                traceback.print_exc()
                try:
                    pop.destroy()
                except Exception:
                    pass

        tk.Button(pop, text=action_label, command=confirm, bg="#4a6a5a",
                  fg="#e8e8ea", bd=0, padx=14, pady=4,
                  font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(pady=6)
        lb.bind("<Double-1>", confirm)
        lb.bind("<Return>", confirm)

    def _current_scope_sets(self) -> List[tuple]:
        """当前生效范围：[(set前缀, kind)]，kind ∈ {'main','td','pr'}。
        若 set 下拉已选具体卡盒（含预组项）则只含该卡盒；否则为该系列
        全部 set 前缀——**每个前缀若官网有预组（TD）系列则同时列出预组
        选项**（kind='td'），供卡盒选择弹窗选择预组下载。"""
        prefixes = self._current_series_prefixes()
        set_val = (self.set_var.get() or "").strip()
        if set_val and set_val != "全部":
            keys = getattr(self, "_set_name_keys", {}).get(set_val) or []
            # 值可能为 (set_key, kind[, eid]) 3 元组（官网卡盒粒度）——向下兼容
            chosen = [(k, kd) for (k, kd, *_e) in keys if k in prefixes]
            if chosen:
                return chosen
        # 每个前缀：主系列 + （官网有预组时）预组选项
        out: List[tuple] = []
        try:
            from ws.jp_import import load_series_prefix_map
            _pm = load_series_prefix_map()
        except Exception:
            _pm = {}
        for p in prefixes:
            out.append((p, "main"))
            if _pm:
                slot = _pm.get(p.upper()) or _pm.get(p) or {}
                if slot.get("td"):
                    out.append((p, "td"))
        return out

    def _current_scope_prefixes(self) -> List[str]:
        """当前生效范围前缀（仅前缀，不区分 td/main）。"""
        return [p for (p, _kd) in self._current_scope_sets()]

    def _jp_fetch_sets(self, scope: List[tuple]):
        """后台抓取指定卡盒：scope=[(set前缀, kind)]，kind='td' 只抓官网预组
        系列、'main' 只抓主系列。建/查映射 → 导入 → 卡图 → 刷新。"""
        from tkinter import messagebox
        btn = self.jp_fetch_btn
        btn.configure(state="disabled", text="抓取中…")

        def worker():
            from ws.jp_import import find_series_ids, import_expansion_fast, \
                import_pr_series, load_jp_cards, load_series_prefix_map
            import ws_client as W
            lines = []
            ok = True
            # 需要系列前缀映射：先查缓存，未命中则抓全部系列首卡建立（一次）
            if not load_series_prefix_map():
                lines.append("首次使用：正在扫描官网全部系列以建立编号索引…")
            eids: List[int] = []
            n_pre = len(scope)
            pr_scope = [p for (p, kd) in scope if kd == "pr"]
            for pi, (p, kd) in enumerate(scope, 1):
                if kd == "pr":
                    continue          # PR 卡盒为跨系列全集，下方单独一次抓取
                try:
                    lbl = f"{p}（预组）" if kd == "td" else p
                    self._set_jp_progress(f"抓取当前系列 {pi}/{n_pre}：匹配前缀 {lbl}")
                    ids = find_series_ids(
                        p, fetch_missing=True, kind=kd,
                        progress=lambda i, n, l=lbl: self._set_jp_progress(
                            f"抓取当前系列 {pi}/{n_pre}：扫描官网系列 {i}/{n}（{l}）"))
                    if ids:
                        eids.extend(ids)
                        lines.append(f"前缀 {lbl} → 官网系列 {ids}")
                except Exception as e:
                    lines.append(f"前缀 {p} 匹配失败：{e!r}")
                    ok = False
            if not eids and not pr_scope:
                self._set_jp_progress("")
                return lines + ["未在官网找到该系列（前缀匹配失败）。"], False
            n_total = len(set(eids))
            for ei, eid in enumerate(sorted(set(eids)), 1):
                try:
                    # 只抓一次官网：抓取 → 更新前缀映射（新系列进系列下拉）→ 并行解析+下载
                    from ws.jp_fetch import fetch_cards, update_prefix_map_from_items
                    self._set_jp_progress(f"抓取当前系列 {ei}/{n_total}：抓取数据…")
                    items = fetch_cards(
                        eid,
                        progress=lambda pg, pc, i=ei, n=n_total, e=eid:
                            self._set_jp_progress(
                                f"抓取当前系列 {i}/{n}：系列{e} 抓取数据 第 {pg}/{pc} 页…"))
                    update_prefix_map_from_items(eid, items)
                    stats = import_expansion_fast(
                        eid, items=items,
                        progress=lambda t, i=ei, n=n_total, e=eid:
                            self._set_jp_progress(f"抓取当前系列 {i}/{n}：{t}"),
                        img_progress=lambda d, tt, i=ei, n=n_total, e=eid:
                            self._set_jp_progress(
                                f"抓取当前系列 {i}/{n}：下载卡图 {d}/{tt}"))
                    wt = max(stats["with_text"], 1)
                    lines.append("系列%d：%d 卡，完全解析 %d (%.1f%%)，部分实现 %d，unknown %d 段"
                                 % (eid, stats["total"], stats["full"],
                                     100.0 * stats["full"] / wt,
                                     stats.get("partial_impl", 0),
                                     stats["unknown_segs"]))
                    lines.append("  下载卡图 %d 张" % stats["downloaded"])
                    _mimg = stats.get("images_total", 0) - stats["downloaded"]
                    if _mimg > 0:
                        lines.append("  卡图缺失 %d 张（网络波动，可再次抓取补齐）"
                                     % _mimg)
                except Exception as e:
                    lines.append("系列%d 失败：%r" % (eid, e))
                    ok = False
            # ---- PR 分类：按系列精拉（只下该系列命中的 PR 卡，不整盒下载）----
            # 数据源 = 普通卡接口 `title_number=<番号>`（与 expansion 互斥；实测
            # CSM⇒198 张含 4 张 PR）；只保留 PR 编号/官网 PR 名单命中的卡，并按 item
            # 的 expansion 合并进 jp_data/{eid}.json（保留其它系列，不整盒覆盖）。
            if pr_scope:
                _pfxs: List[str] = []
                for (_p, _kd) in scope:
                    if _kd == "pr":
                        _x = _p.split("/")[0]
                        if _x not in _pfxs:
                            _pfxs.append(_x)
                lines.append("PR 分类：按系列抓取 %s 的 PR 卡（只落该系列，不整盒下载）"
                             % "、".join(_pfxs))
                for bi, pfx in enumerate(_pfxs, 1):
                    try:
                        self._set_jp_progress(f"抓取 PR {bi}/{len(_pfxs)}：{pfx} 抓取数据…")
                        _st = import_pr_series(
                            pfx,
                            progress=lambda t, i=bi, n=len(_pfxs):
                                self._set_jp_progress(f"抓取 PR {i}/{n}：{t}"),
                            img_progress=lambda d, tt, i=bi, n=len(_pfxs):
                                self._set_jp_progress(f"抓取 PR {i}/{n}：下载卡图 {d}/{tt}"))
                        _boxes = sorted((_st.get("boxes") or {}).keys())
                        lines.append(
                            "PR %s：系列共 %d 卡 ｜ 命中 PR %d 张 ｜ 卡盒 %s ｜ 完全解析 %d ｜ "
                            "unknown %d 段 ｜ 卡图 %d"
                            % (pfx, _st.get("total", 0), _st.get("pr", 0),
                               ",".join(_boxes) or "-", _st.get("full", 0),
                               _st.get("unknown_segs", 0), _st.get("downloaded", 0)))
                        if not _st.get("pr"):
                            lines.append("  （%s 在官网没有命中的 PR 卡）" % pfx)
                    except Exception as e:
                        lines.append("PR %s 失败：%r" % (pfx, e))
                        ok = False
            # 重新加载 jp 卡（新系列默认数据源 jp 优先）
            try:
                W._cards_jp = load_jp_cards()
                W.rebuild_cards()
            except Exception as e:
                lines.append("刷新卡池失败：%r" % e)
            self._set_jp_progress("")
            # 诊断：成功/失败均记录卡池状态（定位"下载后看不到卡"）
            try:
                import ws_client as _W2
                import datetime as _dt2, os as _os3
                from ws.jp_import import _JP_DATA_DIR as _JPD2
                with open(_os3.path.join(_JPD2, "update_log.txt"),
                          "a", encoding="utf-8") as _f2:
                    _f2.write("%s 抓取完成(ok=%s): _cards=%d _cards_jp=%d\n"
                              % (_dt2.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                 ok, len(_W2._cards), len(_W2._cards_jp)))
            except Exception:
                pass
            return lines, ok

        def done(lines, ok):
            self._diag_log("done 开始（抓取当前系列, ok=%s）" % ok)
            try:
                btn.configure(state="normal",
                              text=getattr(self, "_jp_btn_prev", "选取官网系列"))
            except Exception:
                pass
            try:
                # 强制同步 self.cards 到全局 _cards（引用断裂时刷新后 pool 空）
                import ws_client as _W3
                _same = self.cards is _W3._cards
                if not _same:
                    self.cards = _W3._cards
                self._diag_log("done 引用: self.cards=%d 同一对象=%s"
                               % (len(self.cards), _same))
                # 重置筛选为"全部"后，把系列下拉同步到刚下载的系列
                try:
                    self.set_var.set("全部")
                except Exception:
                    pass
                self._jp_stats_cache.clear()   # 数据可能更新，解析统计缓存失效
                self._jp_series_cache = None
                # 官网系列/卡盒名索引缓存失效（新抓卡盒显示官网名）
                try:
                    from ws.tkui import DeckEditor
                    DeckEditor._series_name_cache = None
                except Exception:
                    pass
                self.series_list = self._collect_series()
                self.series_opts = ["全部"] + list(self.series_list)
                # 同步：定位首个已抓前缀在本地系列下拉中的显示名
                try:
                    _first = ""
                    for (_p, _kd) in scope:
                        _first = _p.split("/")[0]
                        break
                    if _first:
                        for _name, _prefixes in self._series_groups().items():
                            if _first.upper() in {str(x).upper() for x in _prefixes}:
                                self.series_var.set(_name)
                                break
                except Exception:
                    pass
                self._apply_filters()
                self._update_jp_parse_label()
                self._update_jp_source_btn()
                self._reload_img_index(on_done=self._refresh_pool)   # 后台重建索引 + 完成后重渲染（新卡图显示，不卡主线程）
            except Exception as e:
                lines.append("卡牌库刷新失败：%r" % (e,))
                try:
                    import datetime as _dt, os as _os2, traceback as _tb
                    from ws.jp_import import _JP_DATA_DIR as _JPD
                    with open(_os2.path.join(_JPD, "update_log.txt"),
                              "a", encoding="utf-8") as _f:
                        _f.write(_dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S ")
                                 + "卡牌库刷新失败:\n%s\n" % _tb.format_exc())
                except Exception:
                    pass
            self._diag_log("done 完成: pool_filtered=%d series_var=%s"
                           % (len(getattr(self, "pool_filtered", [])),
                              self.series_var.get()))
            messagebox.showinfo("抓取完成" if ok else "抓取（部分失败）",
                                "\n".join(lines))

        def _run():
            lines, ok = worker()
            try:
                self._ui_q.put(("done", (done, (lines, ok))))
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True).start()

    def _reload_img_index(self, on_done=None):
        """后台重建卡图索引（抓取/更新后调用，主线程不卡顿——全量扫描
        大目录会冻结 UI）；完成后经消息队列由主线程回调 on_done
        （如重渲染卡牌库，让新下载的 jp_img 立即显示）。"""
        import threading as _th

        def _work():
            try:
                import ws_client as W
                idx = W._client_img_index
                if idx is None:
                    try:
                        self._diag_log(
                            "img_index reload: _client_img_index is None"
                            "（Client 未初始化 img_index？）")
                    except Exception:
                        pass
                else:
                    roots = list(getattr(idx, "_roots", []) or [])
                    idx.load(roots=roots)
                    try:
                        self._diag_log(
                            "img_index reloaded: entries=%d roots=%s"
                            % (len(getattr(idx, "index", {})),
                               [os.path.basename(r) or r for r in roots]))
                    except Exception:
                        pass
            except Exception as e:
                try:
                    self._diag_log("img_index reload 失败: %r" % (e,))
                except Exception:
                    pass
            if on_done is not None:
                try:
                    self._ui_q.put(("img_reloaded", on_done))
                except Exception:
                    pass

        _th.Thread(target=_work, daemon=True).start()

    def _scope_has_any_card(self, p: str, kd: str) -> bool:
        """卡盒 (前缀, kind) 是否非空：本地（EN/CN）或官网 jp 任一有卡。"""
        try:
            import ws_client as W
            if any(cid.split("-", 1)[0].upper() == p.upper()
                   and W._card_kind(cid) == kd
                   for cid in W._cards_en):
                return True
            return any(cid.split("-", 1)[0].upper() == p.upper()
                       and W._card_kind(cid) == kd
                       for cid in W._cards_jp)
        except Exception:
            return True   # 判定失败时保守按非空处理（不影响原有显示）

    def _update_jp_source_btn(self):
        """刷新数据源切换按钮：显示当前卡盒/系列的数据源类型。
        按 (前缀, kind) 判断——预组卡盒与主系列卡盒各自检查对应 jp 数据。
        卡盒内容为空（本地与官网均无该卡盒任何卡）时显示「无数据」。
        「混用」仅表示本地与 jp 共同使用（同一范围内卡池实际同时含有
        本地 EN/CN 卡与官网 jp 卡）；只有一种数据源时显示对应类型。"""
        try:
            import ws_client as W
            scope = self._current_scope_sets()
            btn = self.jp_source_btn
            if not scope:
                btn.configure(text="数据源：-", state="disabled")
                return

            # 当前范围所有卡盒都无卡（如选了官网已收录但未抓取的卡盒，
            # 或本地/官网数据均缺失）→ 显示无数据（不再显示"数据源：本地"）
            if not any(self._scope_has_any_card(p, kd) for (p, kd) in scope):
                btn.configure(text="无数据", state="disabled")
                return
            # 自愈：jp 数据为空时尝试重新加载（防止启动时序/异常导致未加载）
            if not W._cards_jp:
                try:
                    from ws.jp_import import load_jp_cards
                    W._cards_jp = load_jp_cards()
                    W.rebuild_cards()
                except Exception:
                    import traceback
                    traceback.print_exc()
            # 有 jp 数据的前缀+种类才有切换能力（当前为 en 也应可切换回 jp）
            jp_scope = [(p, kd) for (p, kd) in scope
                        if any(cid.split("-", 1)[0].upper() == p.upper()
                               and W._card_kind(cid) == kd
                               for cid in W._cards_jp)]
            # 显示判断按**数据源设置**（series_source_of：每 (前缀, kind) 卡盒二元 en/jp）：
            # 单卡盒 → 「本地」或「官网jp」；多卡盒范围（set 筛选为全部）内各卡盒源
            # 不一致 → 「混用」。
            # （不再按卡池内容判断——那会把"官网 jp 数据不完整、卡池残留本地卡"的
            # 单卡盒误标为混用；卡盒级数据源是二元切换，混用只在多卡盒范围出现）
            srcs = {W.series_source_of(p, kd) for (p, kd) in scope}
            if len(srcs) == 1:
                txt = "数据源：本地" if next(iter(srcs)) == "en" else "数据源：官网jp"
            else:
                txt = "数据源：混用"
            btn.configure(text=txt, state="normal" if jp_scope else "disabled")
        except Exception:
            import traceback
            traceback.print_exc()

    def _jp_toggle_source(self):
        """切换当前卡盒/系列数据源：官网jp ↔ 本地数据。
        系列含多个卡盒且未在 set 下拉锁定具体卡盒时，先弹选择框选卡盒。"""
        try:
            from tkinter import messagebox
            import ws_client as W
            scope = self._current_scope_sets()
            if not scope:
                messagebox.showinfo("提示", "请先选择系列/卡盒，再切换数据源。")
                return
            # 空卡盒（本地与官网均无卡）→ 提示无数据，不误导为"只有本地数据"
            if not any(self._scope_has_any_card(p, kd) for (p, kd) in scope):
                messagebox.showinfo(
                    "提示",
                    "该卡盒当前没有数据（本地与官网均无此卡盒的卡），\n"
                    "可先用「抓取当前系列」从官网导入该卡盒。")
                return
            # 有 jp 数据的 (前缀, kind) 才能切换（含当前为 en 需切回的情况）
            jp_scope = [(p, kd) for (p, kd) in scope
                        if any(cid.split("-", 1)[0].upper() == p.upper()
                               and W._card_kind(cid) == kd
                               for cid in W._cards_jp)]
            if not jp_scope:
                # 自愈：jp 数据为空时先尝试重新加载
                if not W._cards_jp:
                    try:
                        from ws.jp_import import load_jp_cards
                        W._cards_jp = load_jp_cards()
                        W.rebuild_cards()
                        jp_scope = [(p, kd) for (p, kd) in scope
                                    if any(cid.split("-", 1)[0].upper() == p.upper()
                                           and W._card_kind(cid) == kd
                                           for cid in W._cards_jp)]
                    except Exception:
                        import traceback
                        traceback.print_exc()
                if not jp_scope:
                    messagebox.showinfo(
                        "提示",
                        "该卡盒没有官网（jp）数据，只有本地数据，无法切换。\n"
                        "可先用「抓取当前系列」从官网导入该卡盒。")
                    return
            # 范围含多个卡盒且 set 下拉是"全部"：先让用户选卡盒
            set_val = (self.set_var.get() or "").strip()
            if len(jp_scope) > 1 and (not set_val or set_val == "全部"):
                self._pick_set(jp_scope, "切换数据源",
                               "该系列包含多个卡盒，选择要切换数据源的一个：",
                               "切换该卡盒",
                               lambda item: self._switch_source([item]))
                return
            self._switch_source(jp_scope)
        except Exception:
            import traceback
            traceback.print_exc()

    def _switch_source(self, scope: List[tuple]):
        """对指定卡盒 (前缀, kind) 列表执行数据源切换并刷新。
        切到 en 前检查本地 EN/CN 是否有该粒度的卡：没有则提示并中止，
        避免整个卡盒因 en 源无数据而从卡池/下拉凭空消失。"""
        try:
            import ws_client as W
            from tkinter import messagebox
            if not scope:
                return
            cur = W.series_source_of(scope[0][0], scope[0][1])
            new = "en" if cur == "jp" else "jp"
            if new == "en":
                missing = [f"{p}（{kd}）" for (p, kd) in scope
                           if not any(cid.split("-", 1)[0].upper() == p.upper()
                                      and W._card_kind(cid) == kd
                                      for cid in W._cards_en)]
                if missing:
                    messagebox.showwarning(
                        "无法切换",
                        "本地没有以下卡盒的 EN/CN 数据，切换到本地数据源后\n"
                        "这些卡盒会从卡池消失（已自动保持官网 jp 数据）：\n"
                        + "\n".join(missing))
                    return
            for (p, kd) in scope:
                W.set_series_source(p, new, kind=kd)
            self._update_jp_source_btn()
            self._apply_filters()
        except Exception:
            import traceback
            traceback.print_exc()

    # ---------------- series dropdown popup ----------------
    def _popup_width(self, opts: List[str], minw: int = 34) -> int:
        """下拉弹出列表宽度：按最长项估算（CJK 全角字符按 2 单位计）。"""
        try:
            m = max((len(o) for o in opts), default=0)
        except Exception:
            m = 0
        return max(minw, min(m * 2, 64))

    def _toggle_series_popup(self, entry):
        pop = getattr(self, "_series_popup", None)
        if pop is not None and pop.winfo_exists():
            pop.destroy()
            self._series_popup = None
            return
        self._show_series_popup(entry)

    def _show_series_popup(self, entry):
        pop = getattr(self, "_series_popup", None)
        if pop is not None and pop.winfo_exists():
            pop.destroy()
        pop = tk.Toplevel(self.app.root)
        pop.overrideredirect(True)
        pop.configure(bg="#2d3342")
        pop.attributes("-topmost", self.app._topmost_val())
        frame = tk.Frame(pop, bg="#2d3342", bd=1, relief="solid")
        frame.pack(fill="both", expand=True)
        lb = tk.Listbox(frame, bg="#2d3342", fg="#e8e8ea",
                        font=("Microsoft YaHei", max(SZ(11), 7)), selectbackground="#e8c35a",
                        selectforeground="#1a1d24", activestyle="none", bd=0,
                        highlightthickness=0, exportselection=False,
                        width=self._popup_width(self.series_opts),
                        height=min(12, len(self.series_opts)))
        sb = ttk.Scrollbar(frame, orient="vertical", command=lb.yview)
        lb.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        lb.pack(side="left", fill="both", expand=True)
        for opt in self.series_opts:
            lb.insert("end", opt)
        # select the currently chosen series, if any (entry may hold the bare
        # display name or the 'key  display' form)
        cur = self.series_var.get()
        for i, opt in enumerate(self.series_opts):
            base = opt.split("  ", 1)[1].strip() if "  " in opt else opt
            if opt == cur or base == cur:
                lb.selection_set(i)
                lb.see(i)
                break
        # position below the entry
        entry.update_idletasks()
        x = entry.winfo_rootx()
        y = entry.winfo_rooty() + entry.winfo_height() + 2
        pop.geometry(f"+{x}+{y}")

        def pick(_e=None):
            sel = lb.curselection()
            if sel:
                val = lb.get(sel[0])
                # strip the 'key  ' prefix so the entry shows a clean name
                if "  " in val:
                    val = val.split("  ", 1)[1].strip()
                self.series_var.set(val)
                self._apply_filters()
            pop.destroy()
            self._series_popup = None

        def cancel(_e=None):
            try:
                if pop.winfo_exists():
                    pop.destroy()
            except Exception:
                pass
            self._series_popup = None

        lb.bind("<Double-1>", pick)
        lb.bind("<Return>", pick)
        lb.bind("<Escape>", cancel)
        lb.bind("<ButtonRelease-1>", pick)
        # close when the user clicks anywhere outside the popup (no focus race)

        def _close_if_outside(e):
            if getattr(self, "_series_popup", None) is not pop:
                return
            try:
                if not pop.winfo_exists():
                    return
                wx, wy = pop.winfo_rootx(), pop.winfo_rooty()
                ww, wh = pop.winfo_width(), pop.winfo_height()
                if not (wx <= e.x_root <= wx + ww and wy <= e.y_root <= wy + wh):
                    cancel()
            except Exception:
                pass

        self.app.root.bind("<Button-1>", _close_if_outside, add="+")
        # also close on the next frame after the listbox loses focus (but give
        # the click on an item time to register first)
        pop.bind("<FocusOut>", lambda _e: self.app.root.after(200, cancel))
        try:
            lb.focus_set()
        except Exception:
            pass
        self._series_popup = pop

    # ---------------- set (card pack) dropdown popup ----------------
    def _refresh_set_opts(self):
        """Rebuild the pack options for the currently chosen series: one option
        per pack NAME (set codes sharing a name are merged)."""
        series_disp = (self.series_var.get() or "").strip()
        self.set_opts = ["全部"]
        self._set_name_keys: Dict[str, list] = {}
        if series_disp and series_disp != "全部":
            groups = self._set_groups(series_disp)
            for name in sorted(groups):
                self.set_opts.append(name)
                self._set_name_keys[name] = groups[name]
        # keep the current value if it still exists, else reset
        cur = self.set_var.get()
        if cur != "全部" and cur not in self.set_opts:
            self.set_var.set("全部")

    def _toggle_set_popup(self, entry):
        pop = getattr(self, "_set_popup", None)
        if pop is not None and pop.winfo_exists():
            pop.destroy()
            self._set_popup = None
            return
        self._show_set_popup(entry)

    def _show_set_popup(self, entry):
        pop = getattr(self, "_set_popup", None)
        if pop is not None and pop.winfo_exists():
            pop.destroy()
        self._refresh_set_opts()
        pop = tk.Toplevel(self.app.root)
        pop.overrideredirect(True)
        pop.configure(bg="#2d3342")
        pop.attributes("-topmost", self.app._topmost_val())
        frame = tk.Frame(pop, bg="#2d3342", bd=1, relief="solid")
        frame.pack(fill="both", expand=True)
        lb = tk.Listbox(frame, bg="#2d3342", fg="#e8e8ea",
                        font=("Microsoft YaHei", max(SZ(11), 7)), selectbackground="#e8c35a",
                        selectforeground="#1a1d24", activestyle="none", bd=0,
                        highlightthickness=0, exportselection=False,
                        width=self._popup_width(self.set_opts),
                        height=min(12, len(self.set_opts)))
        sb = ttk.Scrollbar(frame, orient="vertical", command=lb.yview)
        lb.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        lb.pack(side="left", fill="both", expand=True)
        for opt in self.set_opts:
            lb.insert("end", opt)
        cur = self.set_var.get()
        for i, opt in enumerate(self.set_opts):
            if opt == cur or (cur and cur in opt):
                lb.selection_set(i)
                lb.see(i)
                break
        entry.update_idletasks()
        x = entry.winfo_rootx()
        y = entry.winfo_rooty() + entry.winfo_height() + 2
        pop.geometry(f"+{x}+{y}")

        def pick(_e=None):
            sel = lb.curselection()
            if sel:
                # store the pack name directly (set codes merged under it)
                self.set_var.set(lb.get(sel[0]))
                self._apply_filters()
            pop.destroy()
            self._set_popup = None

        def cancel(_e=None):
            try:
                if pop.winfo_exists():
                    pop.destroy()
            except Exception:
                pass
            self._set_popup = None

        lb.bind("<Double-1>", pick)
        lb.bind("<Return>", pick)
        lb.bind("<Escape>", cancel)
        lb.bind("<ButtonRelease-1>", pick)

        def _close_if_outside(e):
            if getattr(self, "_set_popup", None) is not pop:
                return
            try:
                if not pop.winfo_exists():
                    return
                wx, wy = pop.winfo_rootx(), pop.winfo_rooty()
                ww, wh = pop.winfo_width(), pop.winfo_height()
                if not (wx <= e.x_root <= wx + ww and wy <= e.y_root <= wy + wh):
                    cancel()
            except Exception:
                pass

        self.app.root.bind("<Button-1>", _close_if_outside, add="+")
        pop.bind("<FocusOut>", lambda _e: self.app.root.after(200, cancel))
        try:
            lb.focus_set()
        except Exception:
            pass
        self._set_popup = pop

    # [NIK-99] 「全部」视图的卡号缓存（排除 PR）：PR 已按系列独立归类到
    #   「PRカード」项，快速路径若直接返回全池就会混入 222 个番号的跨系列 PR。
    _all_ids_cache: Optional[List[str]] = None
    _all_ids_cache_key = None

    def _all_ids_excluding_pr(self) -> List[str]:
        """「全部」视图卡号（排除 PR）。结果按卡池对象+张数缓存，保持快速路径 O(1)。"""
        _key = (id(self.cards), len(self.cards))
        if self._all_ids_cache is None or self._all_ids_cache_key != _key:
            self._all_ids_cache = [cid for cid in self.cards
                                   if not re.search(r"-P\d", cid)]
            self._all_ids_cache_key = _key
        return list(self._all_ids_cache)

    # [R810] 中文效果文本的**落盘缓存**（仿 `ws_client._EN_CACHE_V` 那套）。
    #   冷填充要真渲染 53738 张（实测 14～22 s）；落盘后第二次启动首搜就是 0.02 s。
    #   签名含 `zh_text.py`/`zh_desc.py` 的 mtime ⇒ 译文改了缓存自动作废，不会固化旧译。
    def _zh_lc_dir(self):
        try:
            base = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ws_data', '.zh_lc')
            os.makedirs(base, exist_ok=True)
            return base
        except Exception:
            return ''
    
    def _zh_lc_signature(self) -> str:
        import hashlib
        h = hashlib.md5()
        try:
            h.update(str(len(self.cards)).encode())
        except Exception:
            pass
        for fn in ('zh_text.py', 'zh_desc.py', 'ws_client.py'):
            try:
                p = os.path.join(os.path.dirname(os.path.abspath(__file__)), fn)
                h.update(str(os.stat(p).st_mtime_ns).encode())
            except Exception:
                h.update(b'?')
        return h.hexdigest()
    
    def _zh_lc_load(self) -> bool:
        d = self._zh_lc_dir()
        if not d:
            return False
        path = os.path.join(d, 'effect_lc.pkl')
        if not os.path.isfile(path):
            return False
        try:
            import pickle
            with open(path, 'rb') as fh:
                blob = pickle.load(fh)
            if not isinstance(blob, dict) or blob.get('sig') != self._zh_lc_signature():
                return False
            data = blob.get('data')
            if not isinstance(data, dict) or not data:
                return False
            self.__dict__.setdefault('_zh_lc_cache', {}).update(data)
            return True
        except Exception:
            return False
    
    def _zh_lc_save(self) -> None:
        d = self._zh_lc_dir()
        if not d:
            return
        data = self.__dict__.get('_zh_lc_cache') or {}
        if not data:
            return
        try:
            import pickle
            tmp = os.path.join(d, 'effect_lc.tmp')
            with open(tmp, 'wb') as fh:
                pickle.dump({'sig': self._zh_lc_signature(), 'data': data}, fh, protocol=4)
            os.replace(tmp, os.path.join(d, 'effect_lc.pkl'))
        except Exception:
            pass
    
    def _warm_zh_effect_cache(self, _ids=None, _i=0, _n=200):
        """[R481] 分块预热中文效果缓存（「搜索」按效果文本匹配时要用）。

        全池 20778 张冷建实测 **3.64 s**、缓存命中后 **0.002 ms/张** ⇒ 建一次即可，无需落盘。

        刻意**不用后台线程**：`ws/zh_desc.py` 的 `_CTX_AB_TEXT` / `_CTX_CARD_TEXT` /
        `_CTX_GAIN_TRAIT` / `_CTX_HAS_SHUFFLE` 都是**模块级全局态**，主线程与后台线程同时
        渲染会互相污染（卡面出现别张卡的措辞）。改在主循环里分块跑，每块 200 张 ≈ 36 ms。
        """
        try:
            from .zh_text import zh_text_for as _zh_eff
        except Exception:
            return
        if _ids is None:
            try:
                _ids = list(self.cards.keys())
            except Exception:
                return
        # [R809] 预热时**同时填写** _zh_lc_cache（搜索用的小写效果文本）。
        #   否则首次搜索仍要现场建一遍（实测 53738 张 = 14.49 s）；
        #   预热完成后搜索只是 dict 查找（实测 0.020 s）。
        _zlc = self.__dict__.setdefault("_zh_lc_cache", {})
        for _cid in _ids[_i:_i + _n]:
            try:
                _zlc[_cid] = (_zh_eff(_cid) or "").lower()
                _zlc.setdefault(_cid, "")
            except Exception:
                pass
        # [R811] 预热**全部跑完**时落盘 ⇒ 下次启动首搜直接 0.02 s。
        else:
            try:
                self._zh_lc_save()
            except Exception:
                pass
        if _i + _n < len(_ids):
            try:
                self.app.root.after(20,
                                    lambda: self._warm_zh_effect_cache(_ids, _i + _n, _n))
            except Exception:
                pass

    def _filtered_ids(self) -> List[str]:
        # [R810] 首次需要中文匹配时，先试落盘缓存（命中则首搜也是 0.02 s）
        if self.__dict__.get('_zh_lc_disk_tried') is None:
            self.__dict__['_zh_lc_disk_tried'] = True
            try:
                self._zh_lc_load()
            except Exception:
                pass
        # [R808] import 提到循环外（原先在每张卡的匹配分支里执行，53738 次）
        from .zh_text import zh_text_for
        kw = self.search_var.get().strip().lower()
        series_disp = (self.series_var.get() or "").strip()
        typ = self.type_var.get()
        color = self.color_var.get()
        level = self.level_var.get()
        # 快速路径：无任何筛选条件时直接返回全部（避免遍历 4 万+ 张逐卡检查）
        if (not kw
                and series_disp in ("", "全部")
                and typ == "全部" and color == "全部" and level == "全部"
                and not self.hide_rare_var.get()
                and (self.rarity_var.get() or "").strip() in ("", "全部")
                and (self.parse_var.get() or "").strip() in ("", "全部")
                and (self.set_var.get() or "").strip() in ("", "全部")):
            # [NIK-99] 「全部」也排除 PR（口径与 main/td/PRカード 三项一致）
            return self._all_ids_excluding_pr()
        series_prefixes: Optional[List[str]] = None
        if series_disp and series_disp != "全部":
            # the entry may hold 'key  display' (from older picks), a bare key
            # ('CSM'), or a bare display name ('电锯人...') -- resolve to the
            # merged group of prefixes (one series may span several set codes)
            disp = series_disp
            if "  " in disp:
                disp = disp.split("  ", 1)[1].strip()
            groups = self._series_groups()
            # exact group match first
            for name, prefixes in groups.items():
                if name == disp or name == series_disp:
                    series_prefixes = prefixes
                    break
            if series_prefixes is None:
                # bare key match: find the group containing that prefix
                for name, prefixes in groups.items():
                    if disp.upper() in {p.upper() for p in prefixes}:
                        series_prefixes = prefixes
                        break
            if series_prefixes is None:
                # substring match against group display names
                low = disp.lower()
                for name, prefixes in groups.items():
                    if low in name.lower():
                        series_prefixes = prefixes
                        break
        color_map = {"黄": "Y", "绿": "G", "红": "R", "蓝": "B"}
        want_color = color_map.get(color)
        set_val = (self.set_var.get() or "").strip()
        set_keys: Optional[List[str]] = None
        set_kind: Optional[str] = None   # 'td' 预组 / 'main' 主系列 / None 不限
        set_eid: Optional[int] = None    # 官网卡盒 eid 粒度（多预组分开时精确过滤）
        if set_val and set_val != "全部":
            # the pack name maps to one or more set codes (merged packs);
            # 预组项的值是 (set_key, kind[, eid]) 元组——eid 为官网卡盒粒度
            # （同前缀多预组分开显示时按 eid 精确过滤）
            raw = getattr(self, "_set_name_keys", {}).get(set_val)
            if raw:
                set_keys = [k for (k, _kd, *_e) in raw]
                kinds = {kd for (_k, kd, *_e) in raw}
                if len(kinds) == 1:
                    set_kind = kinds.pop()
                eids = {e for (_k, _kd, e) in raw if e is not None}
                set_eid = eids.pop() if len(eids) == 1 else None
            else:
                set_keys = [set_val]
                set_eid = None
        # 「系列已选、但卡盒=全部」时，按该系列涉及的**官网卡盒 eid 集合**过滤：
        # 一个卡盒的卡可跨多个编号前缀（角川 W123 的 40 张分布在 11 个前缀下），
        # 若按短前缀过滤（cid.startswith("Sks/")）就只会显示其中一部分。
        series_eids = None
        if series_prefixes and set_eid is None and set_keys is None:
            _em = self._card_eid_map()
            _pset = {p.upper() for p in series_prefixes}
            # [NIK-99] PR 卡盒（11/12/13）是**跨系列全集**：该系列自己的 PR 卡也带这些
            #   eid，若混进 series_eids，本系列视图会把**全池**同 eid 的 PR（他系列）
            #   一起纳入（实测「アクセル・ワールド」+卡盒=全部 ⇒ 1195 张 / 111 个番号）。
            _pr_eids = set(self._pr_box_eids())
            _acc = set()
            for _cid in self.cards:
                if "/" not in _cid:
                    continue
                if _cid.split("/")[0].upper() in _pset:
                    _e = _em.get(_cid)
                    if isinstance(_e, int) and _e not in _pr_eids:
                        _acc.add(_e)
            if _acc:
                series_eids = _acc
        out = []
        eid_map = self._card_eid_map() if (set_eid is not None or series_eids) else None
        # PR 卡（-P 编号）独立归类「PRカード」项：kind='pr' 只收 PR，主系列/预组项
        # 不收 PR。与是否按官网 eid 精确过滤无关——PR 卡可能与主盒同 eid，且 PR
        # 卡盒（11/12/13）是跨系列全集，故在循环开头统一判定（kind 混合时不干预）。
        _pr_only = set_kind == "pr"
        # [NIK-99] 无系列、无卡盒限制的「全部」视图同样排除 PR（原来只有 main/td 排除
        #   ⇒「全部」会混入 3161 张跨系列 PR）。官网盒项（含 set_eid 精确过滤）同样排除
        #   PR：P 编号卡统一由该系列的「PRカード」项承载，避免同一张卡两个入口重复。
        # [R579] ⚠️ 有关键词时**不排除 PR** —— 原式只看筛选条件，当"没有任何筛选"时
        #   恒为 True ⇒ 即便用户输入了**完整卡号**（如 `NIK/S117-P07`），PR 卡也在下面的
        #   `continue` 处被丢弃，**关键词比较根本执行不到**（用户报告「在没有任何筛选的
        #   情况下，搜索编号没有显示」）。搜索是明确指名意图，此时不该再按"默认隐藏 PR"拦。
        #   无关键词时行为完全不变（与快速路径只在 `not kw` 时排除 PR 的既有口径一致）。
        _pr_excl = (set_kind in ("main", "td") or (
            set_kind is None and set_eid is None
            and series_prefixes is None and series_eids is None)) and not kw
        for cid, card in self.cards.items():
            if _pr_only or _pr_excl:
                if bool(re.search(r"-P\d", cid)) != _pr_only:
                    continue
            if set_eid is not None:
                # 官网卡盒（eid）是权威归属：一个卡盒的卡可能跨多个编号前缀
                # （如 eid=509 下 Scn/Sde/Sks/Srd/Ssy 共用同一卡盒），
                # 此时若仍按系列/set 前缀过滤，同盒的卡只会显示一部分。
                if eid_map.get(cid) != set_eid:
                    continue
            elif series_eids is not None:
                # [R712] ⚠️ `_card_eid_map()` 只覆盖 **jp 卡池**（21683 张）；CN 渠道的卡
                #   （全池 53738 张）**没有 eid** ⇒ 原先 `eid_map.get(cid) not in series_eids`
                #   会把它们**整体丢弃**（实测 66 个前缀共丢 3059 张，`IMS` 242→1、
                #   `IAS` 79→1）。用户报告「卡盒=全部时应看到所有卡盒的卡」。
                #   ⇒ 无 eid 的卡**退回按系列前缀判定**；有 eid 的仍按卡盒精确过滤
                #   （保留 `series_eids` 解决"一个卡盒的卡跨多个编号前缀"的本意）。
                _e2 = eid_map.get(cid)
                # [R713] 用户口径「包括 PR，仅限本系列」：PR 卡的 eid 是**跨系列全集**
                #   （官网 PR 卡盒 11/12/13），不能用于判定归属 ⇒ `-P` 编号的卡
                #   一律按**系列前缀**判定（本系列 PR 显示、他系列 PR 仍被过滤）。
                # [R724] ⚠️ 判定只认 -P<num> 会漏掉 SI/WPR-001 这种编号
                #   （它们确实是 PR：eid=12 属 PR 盒）⇒ 合并编号形态与**官网 PR 盒 eid** 两个判据。
                #   否则「卡牌游戏同好会」的全部选项里 SI/WPR-* 会被 eid 过滤丢掉（用户报告）。
                # [R726] ⚠️ 必须用**循环外已算好**的 _pr_eids：_pr_box_eids() 每次调用都会
                #   读 load_jp_expansion_names() 文件 ⇒ 放在本循环内会让切换系列**卡死**（R724 引入）。
                _is_pr2 = bool(re.search(r"-P\d", cid)) or (_e2 in _pr_eids)
                if _e2 is None or _is_pr2:
                    if (series_prefixes is None
                            or not any(cid.startswith(p + "/") for p in series_prefixes)):
                        continue
                elif _e2 not in series_eids:
                    continue
            else:
                if series_prefixes is not None:
                    if not any(cid.startswith(p + "/") for p in series_prefixes):
                        continue
                if set_keys is not None:
                    rest = cid.split("/", 1)[1] if "/" in cid else ""
                    code = rest.split("-", 1)[0] if rest else ""
                    if f"{cid.split('/')[0]}/{code}" not in set_keys:
                        continue
                    # 预组项只显示 -T 编号卡；主系列项排除 -T 卡
                    # （eid 精确过滤时无需 -T 区分——同一官网卡盒的卡（含 PR 的
                    # P 编号，如 BD/W54-P06）都属于该卡盒）
                    if set_kind == "td" and not re.search(r"-T\d+", cid):
                        continue
                    if set_kind == "main" and re.search(r"-T\d+", cid):
                        continue
            # 解析状态：仅显示 jp 数据中「未完全解析」的卡（completeness 非空 =
            # 有未解析段/引擎未实现触发/样式级占位等；EN/CN 卡无 completeness 不纳入）
            parse = (self.parse_var.get() or "").strip()
            if parse == "未完全解析" and not (getattr(card, "completeness", "") or ""):
                continue
            # [R481] 关键字先比「卡名 / 卡号」（便宜）；**没命中时留到循环末尾**再比中文效果
            #   —— 效果文本要解缓存，放在其它便宜条件之后，避免给每张卡都取一次。
            _kw_hit = (not kw) or (kw in card.name.lower()) or (kw in cid.lower())
            if typ == "角色" and not card.is_character:
                continue
            if typ == "事件" and not card.is_event:
                continue
            if typ == "高潮" and not card.is_climax:
                continue
            if want_color and (card.color or "").upper()[:1] != want_color:
                continue
            if level != "全部" and card.level != int(level):
                continue
            # 罕贵度（官方 rare 字段优先；EN/CN 非解析卡无该字段时回退
            # card_id 后缀；预组编号 -T01 视为 TD；无后缀基础卡视为普通罕度）
            rar = (self.rarity_var.get() or "").strip()
            if self.hide_rare_var.get():
                rar = "普通"
            if rar and rar != "全部":
                c_rare = (getattr(card, "rare", "") or "").strip().upper()
                if not c_rare:
                    m = re.search(r"-(\d+)([A-Za-z]+)$", cid)
                    if m:
                        c_rare = _SUFFIX_RARITY.get(m.group(2).upper(), "")
                        if not c_rare:
                            c_rare = m.group(2).upper()   # 未知后缀原样保留（视为高罕）
                    elif re.search(r"-T\d+$", cid):
                        c_rare = "TD"                    # 预组编号（-T01）→ TD
                c_rare = _norm_rare_code(c_rare)
                if rar == "普通":
                    # 普通 = 官方普通集合 + 无后缀基础卡（EN/CN 非解析卡）
                    if c_rare and c_rare not in NORMAL_RARITIES:
                        continue
                elif c_rare != rar:
                    continue
            # [R481] 卡名/卡号没命中 ⇒ 再比**中文效果**（A 路线 EN/CN 池 → C 路线引擎语义，
            #   已做繁→简与图标词中文化，故「宝藏」「回到手牌」这类词也能命中）。
            #   缓存热后全池仅 0.05 s；预热未完成时首搜会现场补齐（`_warm_zh_effect_cache`）。
            # [R808] 中文关键字：结果**缓存到实例 dict**（带 .lower()）。
            #   实测：每张都调 `zh_text_for(cid)` + `.lower()` 在 53738 张上要 6.5 s；
            #   改成 dict 查找后热路径降到 ~0.1 s 量级。
            if not _kw_hit:
                _zlc = self.__dict__.setdefault('_zh_lc_cache', {})
                _txt = _zlc.get(cid)
                if _txt is None:
                    try:
                        _txt = (zh_text_for(cid) or '').lower()
                    except Exception:
                        _txt = ''
                    _zlc[cid] = _txt
                if kw not in _txt:
                    continue
            out.append(cid)
        return out

    def _pool_slot_size(self) -> int:
        """池格子卡图宽度：由宽度约束主导（8 列恰好填满，卡图尽量大）；
        行数按高度向上取整——高度只能放 4.7 行时显示 5 行，最后一行部分
        超出可视区，用滚动条滚动查看（高度余量不再留白）。"""
        try:
            self.pool_canvas.update_idletasks()
            w = self.pool_canvas.winfo_width()
            h = self.pool_canvas.winfo_height()
        except Exception:
            w = h = 0
        if w < 200:
            w = 700   # fallback before layout settles
        if h < 200:
            h = 560   # fallback height for 5 rows
        # per cell: art(aw) + 8 (frame bd) + 4 (grid padx) = aw + 12;
        # round UP so the 8 columns fill the visible width
        aw = max(40, (w - self.POOL_COLS * 12 + self.POOL_COLS - 1) // self.POOL_COLS)
        # 实际槽宽按 _grid_photo_width 量化（可能上取整 > aw，8 列总宽超出
        # 可用宽 → 最右列被裁切）——逐次下调，保证 8*(pw+12) ≤ w
        for _ in range(8):
            if aw <= 40:
                break
            pw = self.app._grid_photo_width(aw)
            if self.POOL_COLS * (pw + 12) <= w:
                break
            aw -= 1
        ratio = self.app.SLOT_H / self.app.SLOT_W
        # 行数按高度计算：小数部分 > 0.6 时才多显示一行（否则保持整数行，
        # 余量留白）——避免只露出一小条的第 N+1 行；至少 5 行（默认 POOL_ROWS，
        # 高度不足时最后一行超出可视区，用右侧滚动条滚动查看），最多 10
        pitch = int(aw * ratio) + SZ(24) + 4
        frac = (h - 20) / pitch
        rows = int(frac)
        if frac - rows > 0.6:
            rows += 1
        rows = max(self.POOL_ROWS, min(10, rows))
        self._pool_rows = rows
        return aw

    def _pool_rows_for(self, h: int, aw: int) -> int:
        """高度可容纳的池行数（至少 5=默认 POOL_ROWS，最多 10）：窗口拉高 → 行数增多，
        卡图库填满可见高度；高度不足时行数仍不低于默认 5（超出部分滚动查看）。"""
        try:
            ratio = self.app.SLOT_H / self.app.SLOT_W
            pitch = int(aw * ratio) + 24   # 卡图高 + 信息条 + 格子边距
            rows = max(self.POOL_ROWS, min(10, (h - 20) // pitch))
            return rows
        except Exception:
            return self.POOL_ROWS

    def _resize_pool_grid(self):
        self._ui_busy(0.5)
        """Rebuild pool cells at a size that fills the visible canvas width,
        with row count following the canvas height (no bottom whitespace)."""
        if not getattr(self, "_pool_cells", None):
            return
        try:
            if not self.pool_canvas.winfo_exists():
                return
        except Exception:
            return
        aw = self._pool_slot_size()   # 内部已更新 self._pool_rows（联合求解）
        cur = getattr(self, "_pool_art_w", 0)
        try:
            h = self.pool_canvas.winfo_height()
        except Exception:
            h = 0
        # 宽度/行数/高度任一明显变化都重建
        if (cur and abs(aw - cur) < 2
                and getattr(self, "_pool_rows", self.POOL_ROWS)
                    == getattr(self, "_prev_pool_rows", -1)
                and abs(h - getattr(self, "_pool_grid_h", 0)) < 20):
            return
        self._pool_art_w = aw
        self._prev_pool_rows = getattr(self, "_pool_rows", self.POOL_ROWS)
        self._pool_grid_h = h
        for cell in self._pool_cells:
            try:
                cell.destroy()
            except Exception:
                pass
        self._pool_cells = []
        self._refresh_pool()

    def _ensure_pool_cells(self):
        """Create the fixed 8x5 pool grid once; cells are reused across pages.
        Each cell has a FIXED size so the grid never resizes when a page has
        fewer than 40 cards (empty cells look identical to filled ones)."""
        if getattr(self, "_pool_cells", None):
            return
        aw = getattr(self, "_pool_art_w", None) or self._pool_slot_size()
        self._pool_art_w = aw
        # 卡图实际渲染宽：_photo 内部经 SZ+8px 量化（可能 > aw 数像素——
        # 固定 aw 的 Label 会裁切卡图边缘，显示不全），用 _grid_photo_width
        # 精确推算与 _photo 缓存一致的宽度
        pw = self.app._grid_photo_width(aw)
        ph = int(pw * (self.app.SLOT_H / self.app.SLOT_W))   # card ratio height
        self._pool_cells = []
        rows = getattr(self, "_pool_rows", self.POOL_ROWS)
        # 格子高 = 卡图比例高 + 信息条（随缩放，4K 大字号下信息栏不被裁切）
        cell_h = ph + SZ(24)
        for idx in range(self.POOL_COLS * rows):
            row, col = divmod(idx, self.POOL_COLS)
            cell = tk.Frame(self.pool_grid, bg="#2d3342", bd=1, relief="groove",
                            highlightthickness=1, highlightbackground="#3a4152",
                            width=pw + 8, height=cell_h)
            cell.pack_propagate(False)
            cell.grid(row=row, column=col, padx=2, pady=2, sticky="n")
            self.pool_grid.grid_columnconfigure(col, uniform="poolcol", weight=0)
            photo_lbl = tk.Label(cell, bg="#2d3342")
            photo_lbl.place(x=4, y=2, width=pw, height=ph)
            info_lbl = tk.Label(cell, bg="#2d3342", fg="#e8c35a",
                                font=("Microsoft YaHei", max(SZ(8), 6)))
            # 高度占满信息条（背景铺满 + 文字完整显示）；右侧留出解析状态
            # 标签宽度（「◐部分解析」最长 5 字符）
            st_w = max(SZ(56), 48)
            info_lbl.place(x=0, y=ph + 4, width=pw + 8 - st_w,
                           height=cell_h - ph - 4)
            status_lbl = tk.Label(cell, bg="#2d3342", fg="#e8c35a",
                                  font=("Microsoft YaHei", max(SZ(8), 6)))
            status_lbl.place(x=pw + 8 - st_w, y=ph + 4, width=st_w,
                             height=cell_h - ph - 4)
            cell._photo_lbl = photo_lbl
            cell._info_lbl = info_lbl
            cell._status_lbl = status_lbl
            cell._photo = None
            self._pool_cells.append(cell)

    def _gdi_hot(self, cid: str, aw: int) -> bool:
        """gdi 字节缓存是否已含该卡目标尺寸的图（预取/之前解码过）——
        命中则主线程构建 PhotoImage 秒出，无需等异步解码线程。
        锁等待限时：后台解码线程可能正在持锁，主线程不无限等待（防偶发卡死）。"""
        try:
            import ws.gdi_image as gi
            pw = self.app._grid_photo_width(aw)
            path = self.app.img_index.get_image(cid)
            if not path:
                return False
            got = gi._bytes_lock.acquire(timeout=2.0)
            try:
                return got and (path, pw, 0) in gi._bytes_cache
            finally:
                if got:
                    gi._bytes_lock.release()
        except Exception:
            return False

    def _update_pool_cell(self, cell, cid: Optional[str], deferred: bool = False):
        # 已销毁的格子（窗口 resize/网格重建后旧引用）直接跳过——否则
        # TclError('bad window path name') 会中断整次刷新（下载后卡牌库不显示）
        try:
            if not cell.winfo_exists():
                return
        except Exception:
            return
        photo_lbl = cell._photo_lbl
        info_lbl = cell._info_lbl
        status_lbl = cell._status_lbl
        for w in (cell, photo_lbl, info_lbl, status_lbl):
            w.unbind("<Button-1>")
            w.unbind("<Button-3>")
        if cid is None:
            cell.configure(bg="#232936")
            photo_lbl.configure(image="", bg="#232936", text="")
            info_lbl.configure(text="")
            status_lbl.configure(text="")
            return
        card = self.cards[cid]
        cell.configure(bg="#2d3342")
        aw = getattr(self, "_pool_art_w", None) or self.ART_W
        # 当前页必须全显示：缓存 miss 时同步解码（gdi 预取热的秒建；冷的
        # 每张 ~14ms）——不留未显示卡图。异步/预取只负责相邻页与后台预热。
        # deferred=True（分帧填充的占位阶段）：只查缓存，未命中留文字占位，
        # 由后续分帧 _update_pool_cell 逐个同步解码填充——冷缓存 40+ 张
        # 一口气同步解码会冻结界面 0.4-0.7s（"搜索 brd 切换系列卡住"）
        photo = self.app._photo(cid, max(1, round(aw / UI_SCALE / DPI_FACTOR)), cached_only=True)
        if photo is None and not deferred:
            try:
                photo = self.app._photo(cid, max(1, round(aw / UI_SCALE / DPI_FACTOR)))
            except Exception:
                photo = None
        if photo:
            photo_lbl.configure(image=photo, bg="#2d3342", text="")
            cell._photo = photo
            self.app._keep(photo)
        else:
            photo_lbl.configure(image="", bg="#2d3342", text=card.name[:6],
                                fg="#e8e8ea")
        sub = f"{card.level}/{card.cost}"
        if card.is_climax:
            sub += " 高潮"
        elif card.is_event:
            sub += " 事件"
        # 禁限标记：禁止=红、选拔/限制X=橙（DeckLimit 信息不处理，
        # 官方同名限制以禁限表为准，不显示本地数据的"限X"）
        ban = self._ban_map.get(cid)
        if ban:
            if ban["kind"] == "banned":
                sub += "  禁止"
                fg = "#ff6b6b"
            else:
                sub += f"  {ban['mark']}"
                fg = "#ffa94d"
        else:
            fg = "#e8c35a"
        # 官网 jp 源卡：信息栏右侧独立标签显示解析状态（✓已解析=绿 /
        # ◐部分解析=橙 / ✗不可用=红），不覆盖 info_lbl 自身的禁限色。
        # 判定用对象同一性：当前显示的卡对象即 _cards_jp 中实例时才是
        # jp 源（en 源下 _cards[cid] 指向 EN/CN 对象，不显示）。
        try:
            import ws_client as _W
            is_jp = (cid in _W._cards_jp
                     and _W._cards.get(cid) is _W._cards_jp.get(cid))
        except Exception:
            is_jp = False
        st_txt = ""
        st_fg = "#e8c35a"
        if is_jp:
            try:
                st = _W.jp_parse_status_of(cid)
            except Exception:
                st = None
            if st == "partial":
                st_txt, st_fg = "◐部分解析", "#ffa94d"
            elif st == "failed":
                st_txt, st_fg = "✗不可用", "#ff6b6b"
            elif st == "full":
                st_txt, st_fg = "✓已解析", "#7dd87d"
        info_lbl.configure(text=sub, fg=fg)
        status_lbl.configure(text=st_txt, fg=st_fg)
        for w in (cell, photo_lbl, info_lbl, status_lbl):
            w.bind("<Button-1>", lambda e, c=cid: self._pool_click(c))
            w.bind("<Button-3>", lambda e, c=cid: self._show_detail(
                c, return_to=(e.x_root, e.y_root)))

    def _pool_click(self, cid: str):
        """点击卡牌库卡片：加入牌组 + 自动跳转到该卡所属系列（系列输入框
        同步；set 卡盒下拉保持不动）。"""
        self._add_card(cid)
        self._jump_to_series(cid)

    def _jump_to_series(self, cid: str):
        """把系列筛选切到该卡所属系列（合并组显示名），系列输入框同步；
        编号（set）下拉不跟随跳转。点击的卡若**属于当前已选系列**
        （卡盒前缀在系列组内）则不跳转——保持当前筛选，避免无谓跳转。"""
        if "/" not in cid:
            return
        prefix = cid.split("/")[0].upper()
        # 当前系列已选：点击卡的卡盒前缀属于当前系列 → 不跳转
        cur = (self.series_var.get() or "").strip()
        if cur and cur != "全部":
            for name, prefixes in self._series_groups().items():
                if name == cur and prefix in {p.upper() for p in prefixes}:
                    return
        disp = None
        for name, prefixes in self._series_groups().items():
            if prefix in {p.upper() for p in prefixes}:
                disp = name
                break
        if not disp:
            return
        if cur == disp:
            return
        self.series_var.set(disp)
        self._apply_filters()
        # 视野定位到被点击的卡所在页
        try:
            idx = self.pool_filtered.index(cid)
        except ValueError:
            return
        per_page = self.POOL_COLS * getattr(self, "_pool_rows", self.POOL_ROWS)
        page = idx // per_page
        if page != self.pool_page:
            self.pool_page = page
            self._refresh_pool(recompute=False)

    def _refresh_pool(self, recompute: bool = True):
        self._ui_busy(0.4)
        if recompute:
            self.pool_filtered = self._filtered_ids()
        total = len(self.pool_filtered)
        per_page = self.POOL_COLS * getattr(self, "_pool_rows", self.POOL_ROWS)
        pages = max(1, (total + per_page - 1) // per_page)
        if self.pool_page >= pages:
            self.pool_page = pages - 1
        if self.pool_page < 0:
            self.pool_page = 0
        self._ensure_pool_cells()
        start = self.pool_page * per_page
        page_ids = self.pool_filtered[start:start + per_page]
        # 渲染代次：只允许最新一次渲染的异步解码完成后重绘
        self._pool_render_gen = getattr(self, "_pool_render_gen", 0) + 1
        gen = self._pool_render_gen
        # 先全部渲染：热缓存立即显示卡图，冷缓存显示文字占位（deferred，
        # 不阻塞）。随后分帧填充：每帧同步解码 8 张并让出事件循环——
        # 冷缓存 40+ 张一口气同步解码会冻结界面 0.4-0.7s（"搜索 brd 切换
        # 系列卡住"），分帧后卡图 ~0.5s 内渐进出现且窗口全程响应。
        for idx, cell in enumerate(self._pool_cells):
            cid = page_ids[idx] if idx < len(page_ids) else None
            self._update_pool_cell(cell, cid, deferred=True)
        self.pool_page_lbl.configure(text=f"第 {self.pool_page + 1}/{pages} 页")
        self.pool_status.configure(text=f"共 {total} 张（过滤结果）")
        self.pool_canvas.yview_moveto(0)
        # 当前页 + 相邻页统一后台预取：占位已渲染，后台 4 线程并行解码，
        # 主线程轮询构建时当前页卡图渐进出现（首屏更快，翻页 0ms）
        self._prefetch_pool_pages(page_ids, pages, current_ids=page_ids, gen=gen)
        # 立即构建当前页卡图：已就绪的 0ms 显示，未就绪的分帧同步解码
        # （后台 gdi 解码部分环境不可靠——主线程分帧保证最终全部显示）
        self._build_page_ready()

    def _fill_pool_frames(self, gen: int, cells: list, page_ids: list, idx: int,
                          batch: int = 16):
        """分帧填充卡池当前页：每帧同步解码 batch 张并让出事件循环（after 1ms），
        冷缓存卡图渐进出现且界面不冻结（40 张约 3 帧 ~0.4s 全出）；渲染代次
        变化（翻页/切系列）立即停止旧帧链。热缓存卡本帧直接命中，零延迟。"""
        try:
            if gen != getattr(self, "_pool_render_gen", -1):
                return   # 已翻页/切系列：丢弃旧帧链
            n = len(page_ids)
            if idx >= n:
                return
            for j in range(batch):
                k = idx + j
                if k >= n:
                    break
                cell = cells[k] if k < len(cells) else None
                cid = page_ids[k]
                if cell is not None and cid is not None:
                    self._update_pool_cell(cell, cid)   # 冷缓存同步解码
            if idx + batch < n:
                self.app.root.after(1, lambda: self._fill_pool_frames(
                    gen, cells, page_ids, idx + batch, batch))
        except Exception:
            pass

    def _async_decode_page(self, gen: int, page_ids: list):
        """后台并发解码当前页卡图（只解码 photo 缓存未命中的），每张完成
        立即上报进度，主线程轮询时逐批构建 PhotoImage 并重绘——卡图渐进
        出现。解码进行中不重复启动（渐进显示循环会反复调用本方法，去重
        防止线程/轮询堆积导致逐步卡顿）。"""
        import threading
        from concurrent.futures import ThreadPoolExecutor
        import ws.gdi_image as gi
        # 去重只针对同一渲染代次的重复触发（渐进重绘循环）；翻页/重渲染是
        # 新代次（gen 不同），即使上一页解码未完也必须重启解码——否则新页
        # 卡图永远占位（"后面的要刷一两次才能显示"）
        if (getattr(self, "_decode_busy", False)
                and gen == getattr(self, "_decode_pending_gen", -1)):
            return   # 已有同代次解码进行中
        aw = getattr(self, "_pool_art_w", None) or self.ART_W
        pw = self.app._grid_photo_width(aw)   # 与 _photo 缓存 key 完全一致
        cache = getattr(self.app, "_photo_cache", None) or {}
        missing = [cid for cid in page_ids if (cid, pw, 0) not in cache]
        if not missing:
            return
        self._decode_busy = True
        self._decode_pending_gen = gen
        self._decode_missing = list(missing)
        self._decode_done_gen = None
        self._decode_progress = []

        def _work():
            def _one(cid):
                try:
                    path = self.app.img_index.get_image(cid)
                    if path:
                        gi.load_image_png_cached(path, max_dim=900, rotate=0,
                                                 target_width=pw)
                    # GIL 原子追加：主线程轮询时逐张补图（渐进显示）
                    self._decode_progress.append(cid)
                except Exception:
                    pass
            try:
                with ThreadPoolExecutor(max_workers=4) as ex:
                    list(ex.map(_one, missing))
            except Exception:
                for cid in missing:
                    try:
                        _one(cid)
                    except Exception:
                        pass
            self._decode_done_gen = gen

        threading.Thread(target=_work, daemon=True).start()
        self._schedule_decode_poll()

    def _schedule_decode_poll(self):
        try:
            self.app.root.after(80, self._check_decode_done)
        except Exception:
            pass

    def _check_decode_done(self):
        """主线程轮询：已解码的卡图逐批构建 PhotoImage 写缓存并重绘
        （渐进出现）；全部完成后收尾。重绘节流：连续批次（4 worker 并行
        解码常 <120ms 一批）只写缓存，距上次重绘 ≥120ms 或解码全部完成时
        才整池重绘一次——避免每 80ms 全池重建（40+ cell）导致 CPU 高/卡顿。"""
        try:
            prog = getattr(self, "_decode_progress", None)
            if prog:
                self._decode_progress = []
                aw = getattr(self, "_pool_art_w", None) or self.ART_W
                for cid in prog:
                    try:
                        self.app._photo(cid, max(1, round(aw / UI_SCALE / DPI_FACTOR)))
                    except Exception:
                        pass
                done_all = (getattr(self, "_decode_done_gen", None)
                            == getattr(self, "_decode_pending_gen", None)
                            and self._decode_done_gen is not None)
                now = time.time()
                last = getattr(self, "_last_pool_redraw", 0.0)
                if done_all or now - last >= 0.12:
                    self._last_pool_redraw = now
                    self._refresh_pool()
            if (getattr(self, "_decode_done_gen", None)
                    == getattr(self, "_decode_pending_gen", None)
                    and self._decode_done_gen is not None):
                gen = self._decode_done_gen
                self._decode_done_gen = None
                self._decode_busy = False   # 完成解锁（下次可再启动解码）
                self._on_decode_done(gen, getattr(self, "_decode_missing", None))
            else:
                self._schedule_decode_poll()
        except Exception:
            pass

    def _on_decode_done(self, gen: int, missing=None):
        """异步解码全部完成（主线程）：确保剩余卡图构建进缓存并重绘。"""
        try:
            if getattr(self, "_pool_render_gen", -1) != gen:
                return
            if missing:
                aw = getattr(self, "_pool_art_w", None) or self.ART_W
                for cid in missing:
                    try:
                        self.app._photo(cid, max(1, round(aw / UI_SCALE / DPI_FACTOR)))
                    except Exception:
                        pass
            self._refresh_pool()
        except Exception:
            pass

    def _prefetch_pool_pages(self, current_page_ids: list, pages: int,
                             current_ids: Optional[list] = None,
                             gen: Optional[int] = None):
        """后台预取当前页 + 相邻 N 页卡图 bytes（4 线程并行，不阻塞 UI）：
        当前页优先入队——主线程 _check_prefetch_build 轮询构建 PhotoImage 时
        当前页卡图渐进出现（首屏更快），相邻页翻页时 photo 缓存直接命中
        （0ms 显示）。用与渲染一致的池格宽度解码，保证缓存 key 命中。"""
        per_page = self.POOL_COLS * getattr(self, "_pool_rows", self.POOL_ROWS)
        to_warm = []
        # 当前页优先（首屏渐进显示）
        if current_ids:
            to_warm.extend(current_ids)
        # 相邻 N 页（self._prefetch_pages 可配置；默认 2 页）
        prefetch_n = max(1, min(int(getattr(self, "_prefetch_pages", 2)), 4))
        for p in range(self.pool_page + 1, self.pool_page + 1 + prefetch_n):
            if 0 <= p < pages:
                start = p * per_page
                to_warm.extend(self.pool_filtered[start:start + per_page])
        if not to_warm:
            return
        ids = to_warm[:per_page * (1 + prefetch_n)]
        import threading
        from concurrent.futures import ThreadPoolExecutor
        aw = getattr(self, "_pool_art_w", None) or self.ART_W
        # 与 _photo 缓存 key 完全一致的最终宽度（SZ+量化）——否则预取解码
        # 的尺寸和渲染请求不一致，gdi 缓存 miss，翻页时全部重新解码（慢）
        pw = self.app._grid_photo_width(aw)
        self._prefetch_ids = list(ids)
        # 预解析卡图路径：轮询阶段不再逐张查索引——与后台解码线程并发时
        # get_image 被 GIL 争抢放大到 ~10ms/次，80 张 = 0.8s/轮 × 十几轮，
        # 表现为「界面出来了但随后又卡住十几秒」
        try:
            self._prefetch_paths = {c: self.app.img_index.get_image(c)
                                    for c in ids}
        except Exception:
            self._prefetch_paths = {}
        self._prefetch_pw = pw
        self._prefetch_done = False
        self._prefetch_gen = gen
        self._prefetch_page_ids = list(current_ids or [])
        self._prefetch_current = set(current_ids or [])

        def _warm():
            # decode PNG bytes ONLY (no Tkinter objects in a worker thread);
            # the UI thread then builds the PhotoImage from the warm byte cache
            import ws.gdi_image as gi
            my_gen = gen
            pmap = getattr(self, "_prefetch_paths", None) or {}

            def _one(cid):
                # 代次过期：只放弃「相邻页预取」的卡，最新当前页的卡照旧解码
                # ——否则连续翻页时每一代都在开工瞬间被淘汰，卡图永远不出
                # （实测连翻 12 页只显示 4 张）；重复解码由 bytes 缓存兜住。
                if (my_gen is not None
                        and my_gen != getattr(self, "_prefetch_gen", None)
                        and cid not in (getattr(self, "_prefetch_current", None)
                                        or ())):
                    return
                try:
                    path = (pmap.get(cid) if pmap
                            else self.app.img_index.get_image(cid))
                    if path:
                        gi.load_image_png_cached(path, max_dim=900, rotate=0,
                                                 target_width=pw)
                except Exception:
                    pass
            try:
                with ThreadPoolExecutor(max_workers=4) as ex:
                    list(ex.map(_one, ids))
            except Exception:
                for cid in ids:
                    try:
                        _one(cid)
                    except Exception:
                        pass
            self._prefetch_done = True

        threading.Thread(target=_warm, daemon=True).start()
        try:
            self.app.root.after(40, self._check_prefetch_build)
        except Exception:
            pass

    def _check_prefetch_build(self):
        """预取轮询：取队首"bytes 已就绪"的卡（当前页优先）分批构建
        PhotoImage 写缓存——当前页卡图渐进出现、相邻页翻页 0ms 命中。
        不等全部解码完成（边解码边构建）；构建当前页卡后同步刷新对应
        池格（热命中，快）。"""
        try:
            # 渲染代次检查：翻页/重渲染会启动新的预取链（新 gen）——
            # 旧链直接丢弃（否则旧 after 链读到被覆盖的新 _prefetch_ids
            # 重复处理，构建混乱导致部分卡图不显示/卡顿）
            gen = getattr(self, "_prefetch_gen", None)
            if gen is not None and gen != getattr(self, "_pool_render_gen", -1):
                return
            ids = getattr(self, "_prefetch_ids", None)
            if not ids:
                return
            import ws.gdi_image as gi
            # 这里**不**因 UI 关键渲染期停摆：轮询与 PhotoImage 构建都在
            # 主线程，是用户要看的卡图本身；早前「进入后卡 11s」的真因是
            # 每轮对 80 张卡逐张 get_image 被后台解码抢 GIL（已改为查
            # _prefetch_paths 表）。若在此让路，连续翻页/首屏渲染期间卡图
            # 会一直不出现（实测连翻 12 页只显示 4 张）。
            pw = getattr(self, "_prefetch_pw", 0)
            cur = getattr(self, "_prefetch_current", set()) or set()
            page_ids = getattr(self, "_prefetch_page_ids", None) or []
            cid_to_cell = {c: i for i, c in enumerate(page_ids)}
            # 取队首最多 8 张"就绪"（bytes 已缓存或已知失败）的卡
            batch = []
            rest = []
            pmap = getattr(self, "_prefetch_paths", None) or {}
            for cid in ids:
                path = pmap.get(cid) if pmap else \
                    self.app.img_index.get_image(cid)
                ready = path is None or gi.has_cached_bytes(path, pw)
                if ready and len(batch) < 8:
                    batch.append(cid)
                else:
                    rest.append(cid)
            if not batch:
                # 后台解码未完成且还有未就绪：稍后重试
                if not getattr(self, "_prefetch_done", False):
                    try:
                        self.app.root.after(40, self._check_prefetch_build)
                    except Exception:
                        pass
                    return
                # 后台解码已全部结束但仍未就绪（异步链被反复 _refresh_pool
                # 重置/覆盖而中断——bytes 其实已就绪）：主线程同步串行兜底
                # 构建，保证最终全部卡图显示（不再依赖异步轮询链）
                aw = getattr(self, "_pool_art_w", None) or self.ART_W
                for cid in list(ids)[:8]:
                    try:
                        self.app._photo(cid, max(1, round(aw / UI_SCALE / DPI_FACTOR)))
                    except Exception:
                        pass
                    if cid in cur and gen == getattr(self, "_pool_render_gen", -1):
                        ci = cid_to_cell.get(cid)
                        if ci is not None and ci < len(self._pool_cells):
                            try:
                                self._update_pool_cell(self._pool_cells[ci], cid)
                            except Exception:
                                pass
                self._prefetch_ids = list(ids)[8:]
                if self._prefetch_ids:
                    try:
                        self.app.root.after(40, self._check_prefetch_build)
                    except Exception:
                        pass
                return
            self._prefetch_ids = rest   # 未就绪的保留在原顺序（当前页优先）
            aw = getattr(self, "_pool_art_w", None) or self.ART_W
            for cid in batch:
                try:
                    self.app._photo(cid, max(1, round(aw / UI_SCALE / DPI_FACTOR)))
                except Exception:
                    pass
                # 当前页卡图构建完成 → 更新对应池格（渐进显示；代次变化跳过）
                if cid in cur and gen == getattr(self, "_pool_render_gen", -1):
                    ci = cid_to_cell.get(cid)
                    if ci is not None and ci < len(self._pool_cells):
                        try:
                            self._update_pool_cell(self._pool_cells[ci], cid)
                        except Exception:
                            pass
            if getattr(self, "_prefetch_ids", None):
                try:
                    self.app.root.after(40, self._check_prefetch_build)
                except Exception:
                    pass
        except Exception:
            pass

    # ------------------------------------------------------------------ deck area (50 slots)
    def _refresh_current(self):
        self._ui_busy(0.4)
        from collections import Counter
        cnt = Counter(self.current)
        # build the 50 slots once, then only update their content (no jitter)
        if not hasattr(self, "_deck_cells") or not self._deck_cells:
            self._deck_cells = []
            for idx in range(self.MAX_CARDS):
                row, col = divmod(idx, self.SLOT_COLS)
                self._deck_cells.append(self._make_deck_slot(None, row, col))
        for idx, cell in enumerate(self._deck_cells):
            cid = self.current[idx] if idx < len(self.current) else None
            self._update_deck_slot(cell, cid)
        total = len(self.current)
        climax = sum(1 for cid in self.current if self.cards[cid].is_climax)
        # color counts + count of cards carrying a TRIGGER soul mark (Soul or
        # DoubleSoul both count as 1 mark each -- the printed trigger icon)
        from collections import Counter
        color_cnt = Counter()
        trigger_soul = 0
        for cid in self.current:
            card = self.cards.get(cid)
            if card is None:
                continue
            color_cnt[(card.color or "?").upper()[:1]] += 1
            icons = getattr(card, "trigger_icons", None) or []
            if icons:
                if any(ic.lower() in ("soul", "doublesoul") for ic in icons):
                    trigger_soul += 1
            else:
                # fallback for cards parsed before trigger_icons existed
                if "soul" in card.triggers:
                    trigger_soul += 1
        color_map = {"Y": "黄", "G": "绿", "R": "红", "B": "蓝"}
        color_txt = "  ".join(f"{color_map.get(k, k)} {v}" for k, v in sorted(color_cnt.items()))
        over = []
        for cid, n in cnt.items():
            cnm = self._norm_name(getattr(self.cards.get(cid), "name", None) or "")
            nl = self._name_limit(cid)   # unlimited / max:N（同名按名计数）
            if nl is not None:
                if cnm:
                    n_nm = sum(1 for c in self.current
                               if self._norm_name(getattr(self.cards.get(c), "name", None) or "") == cnm)
                    if n_nm > nl:
                        over.append(cid)
                continue
            rule = self._deck_rule(cid)
            if rule and rule[0] == "sameplus":
                if cnm:
                    named = self._norm_name(rule[1])
                    n_grp = sum(1 for c in self.current
                                if (cnm and self._norm_name(getattr(self.cards.get(c), "name", None) or "") == cnm)
                                or (named and self._norm_name(getattr(self.cards.get(c), "name", None) or "") == named))
                    if n_grp > 4:
                        over.append(cid)
                continue
            limit = self._same_card_limit(cid)
            if n > limit:
                over.append(cid)
        status = f"总数 {total}/50   高潮 {climax}/8   魂标 {trigger_soul}   颜色：{color_txt or '无'}"
        if over:
            status += f"   同名超限: {', '.join(over[:3])}"
        color = "#e07070" if (total > 50 or climax > 8 or over) else "#e8c35a" if total == 50 else "#9aa0ad"
        self.deck_status.configure(text=status, fg=color)
        # 卡组区卡图异步解码（与池一致：cached_only 占位 → 后台补图）
        self._deck_render_gen = getattr(self, "_deck_render_gen", 0) + 1
        gen = self._deck_render_gen
        cids = [c for c in self.current if c]
        try:
            self._async_decode_deck(gen, cids)
        except Exception:
            pass

    def _async_decode_deck(self, gen: int, cids: list):
        """后台并发解码卡组区卡图（只解码 photo 缓存未命中的），主线程轮询
        到进度时逐批补图（渐进显示）。解码进行中不重复启动（防线程堆积）。"""
        import threading
        from concurrent.futures import ThreadPoolExecutor
        import ws.gdi_image as gi
        # 去重只针对同一渲染代次；新代次（卡组变化）重启解码
        if (getattr(self, "_deck_busy", False)
                and gen == getattr(self, "_deck_pending_gen", -1)):
            return
        aw = getattr(self, "_deck_art_w", None) or self.SLOT_ART_W
        pw = self.app._grid_photo_width(aw)   # 与 _photo 缓存 key 一致
        cache = getattr(self.app, "_photo_cache", None) or {}
        missing = [cid for cid in cids if (cid, pw, 0) not in cache]
        if not missing:
            return
        self._deck_busy = True
        self._deck_pending_gen = gen
        self._deck_missing = list(missing)
        self._deck_done_gen = None
        self._deck_progress = []

        def _work():
            def _one(cid):
                try:
                    path = self.app.img_index.get_image(cid)
                    if path:
                        gi.load_image_png_cached(path, max_dim=900, rotate=0,
                                                 target_width=pw)
                    self._deck_progress.append(cid)
                except Exception:
                    pass
            try:
                with ThreadPoolExecutor(max_workers=4) as ex:
                    list(ex.map(_one, missing))
            except Exception:
                for cid in missing:
                    try:
                        _one(cid)
                    except Exception:
                        pass
            self._deck_done_gen = gen

        threading.Thread(target=_work, daemon=True).start()
        try:
            self.app.root.after(80, self._check_deck_done)
        except Exception:
            pass

    def _check_deck_done(self):
        try:
            prog = getattr(self, "_deck_progress", None)
            if prog:
                self._deck_progress = []
                aw = getattr(self, "_deck_art_w", None) or self.SLOT_ART_W
                for cid in prog:
                    try:
                        self.app._photo(cid, max(1, round(aw / UI_SCALE / DPI_FACTOR)))
                    except Exception:
                        pass
                self._refresh_current()
            if (getattr(self, "_deck_done_gen", None)
                    == getattr(self, "_deck_pending_gen", None)
                    and self._deck_done_gen is not None):
                gen = self._deck_done_gen
                self._deck_done_gen = None
                self._deck_busy = False   # 完成解锁
                self._on_deck_decode_done(gen, getattr(self, "_deck_missing", None))
            else:
                try:
                    self.app.root.after(80, self._check_deck_done)
                except Exception:
                    pass
        except Exception:
            pass

    def _on_deck_decode_done(self, gen: int, missing=None):
        """卡组区异步解码全部完成（主线程）：确保剩余卡图构建进缓存并重绘。"""
        try:
            if getattr(self, "_deck_render_gen", -1) != gen:
                return
            if missing:
                aw = getattr(self, "_deck_art_w", None) or self.SLOT_ART_W
                for cid in missing:
                    try:
                        self.app._photo(cid, max(1, round(aw / UI_SCALE / DPI_FACTOR)))
                    except Exception:
                        pass
            self._refresh_current()
        except Exception:
            pass

    def _deck_slot_size(self) -> int:
        """Compute the slot art width so 10 slots exactly fill the deck grid
        width (the 10th slot's right edge reaches the panel's right border)
        AND 5 rows fill the visible height (no bottom whitespace when the
        window is tall). Take the smaller constraint so nothing is clipped."""
        try:
            self.deck_grid.update_idletasks()
            w = self.deck_grid.winfo_width()
            h = self.deck_grid.winfo_height()
        except Exception:
            w = h = 0
        if w < 200:
            w = 780   # fallback before layout settles
        if h < 200:
            h = 560   # fallback height for 5 rows
        # measured pitch per cell = art(aw) + 8 (frame bd) + 2 (grid padx);
        # 10 cells should sum to w
        aw_w = max(40, w // self.SLOT_COLS - 10)
        # 实际槽宽按 _grid_photo_width 量化（8px 取整，可能上取整 > aw_w，
        # 10 列总宽超出可用宽 → 最右列被裁切）——逐次下调，保证不溢出
        for _ in range(8):
            if aw_w <= 40:
                break
            pw = self.app._grid_photo_width(aw_w)
            if self.SLOT_COLS * (pw + 10) <= w:
                break
            aw_w -= 1
        # height constraint: cell = art(aw*ratio) + info strip (SZ(24)) + pady
        ratio = self.app.SLOT_H / self.app.SLOT_W
        info_h = SZ(24) + 2
        aw_h = max(40, int((h - self.SLOT_ROWS * info_h) / (self.SLOT_ROWS * ratio)))
        # 量化后卡图高可能超高度预算（第 5 行被裁）——逐次下调
        for _ in range(8):
            if aw_h <= 40:
                break
            pw2 = self.app._grid_photo_width(aw_h)
            ah2 = int(pw2 * ratio)
            if self.SLOT_ROWS * (ah2 + info_h) <= h:
                break
            aw_h -= 1
        return min(aw_w, aw_h)

    def _resize_deck_grid(self):
        self._ui_busy(0.5)
        """Rebuild the deck slots at a size that fills the deck area width."""
        if not getattr(self, "_deck_cells", None):
            return
        try:
            if not self.deck_grid.winfo_exists():
                return
        except Exception:
            return
        aw = self._deck_slot_size()
        cur = getattr(self, "_deck_art_w", 0)
        # 格子高已固定（与卡牌库一致，不贴底）→ 仅宽度变化才重建
        if cur and abs(aw - cur) < 2:
            return   # no meaningful change
        self._deck_art_w = aw
        for cell in self._deck_cells:
            try:
                cell.destroy()
            except Exception:
                pass
        self._deck_cells = []
        self._refresh_current()

    def _make_deck_slot(self, cid: Optional[str], row: int, col: int):
        """Create one deck slot widget with a FIXED size so the deck area never
        changes size when cards are added/removed (no jitter)."""
        aw = getattr(self, "_deck_art_w", None) or self._deck_slot_size()
        self._deck_art_w = aw
        # 卡图区宽与 _photo 缓存 key 完全一致（量化 8px）——否则 photo 比槽小
        # 最多 7px（高 DPI 下明显），加载/加入卡时卡图显示缩放异常
        aw = self.app._grid_photo_width(aw)
        ah = int(aw * (self.app.SLOT_H / self.app.SLOT_W))   # card ratio height
        # 格子高 = 卡图比例高 + 信息条（随缩放，4K 大字号下信息栏不被裁切）
        cell_h = ah + SZ(24)
        cell = tk.Frame(self.deck_grid, bg="#232936", bd=1, relief="groove",
                        highlightthickness=1, highlightbackground="#3a4152",
                        width=aw + 8, height=cell_h)
        cell.pack_propagate(False)
        cell.grid(row=row, column=col, padx=1, pady=1)
        photo_lbl = tk.Label(cell, bg="#232936")
        photo_lbl.place(x=(aw + 8 - aw) // 2, y=2, width=aw, height=ah)
        info_lbl = tk.Label(cell, bg="#232936", fg="#9aa0ad",
                            font=("Microsoft YaHei", max(SZ(7), 6)))
        # 高度占满信息条（背景铺满 + 文字完整显示）
        info_lbl.place(x=0, y=ah + 4, width=aw + 8,
                       height=cell_h - ah - 4)
        cell._photo_lbl = photo_lbl
        cell._info_lbl = info_lbl
        cell._photo = None
        return cell

    def _update_deck_slot(self, cell, cid: Optional[str]):
        # 已销毁的槽（窗口 resize/网格重建后旧引用）直接跳过，避免 TclError
        try:
            if not cell.winfo_exists():
                return
        except Exception:
            return
        photo_lbl = cell._photo_lbl
        info_lbl = cell._info_lbl
        for w in (cell, photo_lbl, info_lbl):
            w.unbind("<Button-1>")
            w.unbind("<Button-3>")
        if cid is None:
            cell.configure(bg="#232936")
            photo_lbl.configure(image="", bg="#232936", text="空", fg="#5a6072",
                                font=("Microsoft YaHei", max(SZ(8), 6)))
            info_lbl.configure(text="")
            return
        card = self.cards[cid]
        cell.configure(bg="#2d3342")
        aw = getattr(self, "_deck_art_w", None) or self.SLOT_ART_W
        # 当前卡组必须全显示：缓存 miss 时同步解码（不留未显示卡图）
        photo = self.app._photo(cid, max(1, round(aw / UI_SCALE / DPI_FACTOR)), cached_only=True)
        if photo is None:
            try:
                photo = self.app._photo(cid, max(1, round(aw / UI_SCALE / DPI_FACTOR)))
            except Exception:
                photo = None
        if photo:
            photo_lbl.configure(image=photo, bg="#2d3342", text="")
            cell._photo = photo
            self.app._keep(photo)
        else:
            photo_lbl.configure(image="", bg="#2d3342", text=card.name[:5],
                                fg="#e8e8ea", font=("Microsoft YaHei", max(SZ(8), 6)))
        # 禁限标记：禁止=红、选拔/限制X=橙（DeckLimit 信息不处理）
        ban = self._ban_map.get(cid)
        if ban:
            if ban["kind"] == "banned":
                info_txt = card.name[:8] + " 禁止"
                fg = "#ff6b6b"
            else:
                info_txt = card.name[:8] + f" {ban['mark']}"
                fg = "#ffa94d"
        else:
            info_txt = card.name[:8]
            fg = "#9aa0ad"
        info_lbl.configure(text=info_txt, fg=fg)
        for w in (cell, photo_lbl, info_lbl):
            w.bind("<Button-1>", lambda e, c=cid: self._remove_card(c))
            w.bind("<Button-3>", lambda e, c=cid: self._show_detail(
                c, return_to=(e.x_root, e.y_root)))

    # ------------------------------------------------------------------ actions
    def _same_card_limit(self, cid: str) -> int:
        """同名上限：默认 MAX_SAME（4）。卡在禁限表「限制X」条目内时，
        该卡的限制由官网禁限表管理（本地数据里的 DeckLimit 信息不再
        处理——官方同名限制以禁限表为准）：
          - 禁限检查开启 → 禁限表上限（限制X）
          - 禁限检查关闭 → 默认上限（MAX_SAME，完全放开）"""
        ban = self._ban_map.get(cid)
        if ban and ban.get("kind") == "limited" and ban.get("max"):
            if self._ban_check:
                return int(ban["max"])
            return self.MAX_SAME
        return self.MAX_SAME

    @staticmethod
    def _norm_name(name: str) -> str:
        import re as _re
        return _re.sub(r"\s+", "", name or "")

    def _deck_rule(self, cid: str):
        """组卡特殊规则（读该卡 abilities 的专用产出 op）：
        ('unlimited', None)=同名可无限张；('sameplus', 名)=同名+指定名合计≤4；
        ('max', N)=同名上限 N 张（デッキにN枚まで，OVL/S99-047 带 5 张等）；None=默认"""
        card = self.cards.get(cid)
        if not card:
            return None
        for ab in getattr(card, "abilities", None) or []:
            for st in getattr(ab, "body", None) or []:
                a = list(getattr(st, "args", None) or [])
                if getattr(st, "op", None) == "EffectNoteDeckRule" and a:
                    if a[0] == "unlimited":
                        return ("unlimited", None)
                    if a[0].startswith("sameplus:"):
                        return ("sameplus", a[0][len("sameplus:"):])
                    if a[0].startswith("max:"):
                        try:
                            return ("max", int(a[0][len("max:"):]))
                        except Exception:
                            return None
                if getattr(st, "op", None) == "GainSpecialEffect" and "UnlimitedSameName" in a:
                    return ("unlimited", None)
        return None

    def _name_limit(self, cid: str):
        """同名上限特殊规则（按卡名计数，跨同编号/异编号）：EffectNoteDeckRule
        max:N（デッキにN枚まで）或 unlimited（同名任意张）。返回 None=默认
        （按同编号计数，_same_card_limit）。"""
        rule = self._deck_rule(cid)
        if not rule:
            return None
        if rule[0] == "unlimited":
            return 10 ** 9
        if rule[0] == "max":
            return int(rule[1])
        return None

    def _add_card(self, cid: str):
        card = self.cards[cid]
        if len(self.current) >= self.MAX_CARDS:
            self.app.root.bell()
            return
        if card.is_climax and sum(1 for c in self.current if self.cards[c].is_climax) >= self.MAX_CLIMAX:
            self.app.root.bell()
            return
        rule = self._deck_rule(cid)
        if rule and rule[0] == "sameplus":
            # 同名+指定名合计≤4：按「与添加卡同名」∪「指定名」的组计数
            named = self._norm_name(rule[1])
            myname = self._norm_name(getattr(card, "name", None))
            n_grp = sum(1 for c in self.current
                        if (myname and self._norm_name(getattr(self.cards[c], "name", None)) == myname)
                        or (named and self._norm_name(getattr(self.cards[c], "name", None)) == named))
            if n_grp >= 4:
                self.app.root.bell()
                return
            limit = 10 ** 9
        else:
            nl = self._name_limit(cid)   # unlimited / EffectNoteDeckRule max:N（按同名计数）
            if nl is not None:
                myname = self._norm_name(getattr(card, "name", None))
                n_same = sum(1 for c in self.current
                             if myname and self._norm_name(getattr(self.cards[c], "name", None)) == myname)
                if n_same >= nl:
                    self.app.root.bell()
                    return
                limit = 10 ** 9
            else:
                limit = self._same_card_limit(cid)
        if self.current.count(cid) >= limit:
            self.app.root.bell()
            return
        # 禁限表检查（Neo-Standard，开关开启时）：禁止卡 / 选拔组唯一 /
        # 限制组合计上限
        if self._ban_check:
            try:
                from ws.banlist import check_add
                ok, reason = check_add(cid, self.current, fmt=self._ban_fmt,
                                       banlist=self._banlist)
                if not ok:
                    self.app.root.bell()
                    self.deck_status.configure(text=reason, fg="#e07070")
                    return
            except Exception:
                pass
        self.current.append(cid)
        self._refresh_current()
        # 刚加入的卡同步解码（单张 ~14ms 无感）→ 卡图立即显示，不必等
        # 异步补图（_async_decode_deck 的轮询间隔）；其余卡走缓存/异步
        try:
            aw = getattr(self, "_deck_art_w", None) or self.SLOT_ART_W
            if self.app._photo(cid, max(1, round(aw / UI_SCALE / DPI_FACTOR))):
                self._refresh_current()
        except Exception:
            pass

    def _remove_card(self, cid: str):
        if cid in self.current:
            self.current.remove(cid)
            self._refresh_current()

    def _show_detail(self, cid: str, return_to=None):
        card = self.cards.get(cid)
        if card is None:
            return
        from ws.game import CardInstance, PlayerState
        ci = CardInstance(card, PlayerState("查看", []))
        self.app._show_card_detail(ci, return_to=return_to)

    def _clear_deck(self):
        self.current = []
        self._refresh_current()

    def _sort_deck(self):
        """Sort the deck: characters by level (0-3) then card id, events and
        climaxes last (events first among them, then climaxes, both by id)."""
        def key(cid):
            card = self.cards.get(cid)
            if card is None:
                return (9, 0, cid)
            if card.is_character:
                return (0, card.level, cid)
            if card.is_event:
                return (1, card.level, cid)
            return (2, card.level, cid)   # climax
        self.current.sort(key=key)
        self._refresh_current()

    def _import_root(self):
        """One-click import of card data + images from a WS data directory."""
        from tkinter import filedialog, messagebox
        root = filedialog.askdirectory(title="选择要导入的卡牌数据目录（含 CardData.txt / 图片）",
                                       initialdir=os.path.expanduser("~"))
        if not root:
            return
        try:
            from ws_client import import_card_root
            added, imgs, parsed, existed = import_card_root(root)
        except Exception as e:
            messagebox.showerror("导入失败", str(e))
            return
        if added == 0:
            if parsed == 0:
                messagebox.showinfo(
                    "导入",
                    "该目录未解析到任何卡牌：\n\n"
                    "未找到 CardData.txt，或数据格式无法识别。\n"
                    "请确认选择的是含 CardData.txt 的数据目录\n"
                    "（如 ...\\StreamingAssets\\Cards）。")
            else:
                messagebox.showinfo(
                    "导入",
                    f"该目录 {parsed} 张卡牌已全部存在（其中 {existed} 张已在卡池中）：\n\n"
                    "EN/CN 数据在程序启动时已自动加载，无需重复导入；\n"
                    "中文卡名/文本已生效，可在卡组编辑中查看。")
            return
        # refresh the pool (new cards + series list)
        # 重置筛选为"全部"：导入的卡立即可见（避免残留旧系列过滤）
        try:
            self.series_var.set("全部")
            self.set_var.set("全部")
        except Exception:
            pass
        self.series_list = self._collect_series()
        self.series_opts = ["全部"] + list(self.series_list)
        self._apply_filters()
        # 后台重建卡图索引（导入目录已登记进 roots）——不阻塞主线程，
        # 完成后自动重渲染当前页（新导入卡图显示）
        self._reload_img_index(on_done=self._refresh_pool)
        messagebox.showinfo("导入完成", f"已导入 {added} 张卡牌（含卡图）")

    def _build_page_ready(self):
        """翻页/刷新后立即构建当前页 **bytes 已就绪** 的卡图（1ms/张，
        不占 GDI+ 锁、不阻塞主线程）——未就绪的由后台预取解码 +
        _check_prefetch_build 轮询构建（渐出）。**主线程绝不 gdi 解码**：
        后台预取持 GDI+ 串行锁解码时，主线程同步解码会等锁导致界面卡死
        （"导入后浏览卡住"的根因）。"""
        try:
            aw = getattr(self, "_pool_art_w", None) or self.ART_W
            pw = self.app._grid_photo_width(aw)
            per_page = self.POOL_COLS * getattr(self, "_pool_rows", self.POOL_ROWS)
            page = self.pool_filtered[self.pool_page * per_page:
                                      (self.pool_page + 1) * per_page]
            import ws.gdi_image as gi
            # 冷启动短路：本进程还没有任何已解码卡图 bytes 时，整页必然全部
            # 未就绪——逐张查询会走「索引 miss → 备用卡图目录 listdir」的磁盘
            # 回退（每张 ~10ms），40 张白等 ~2.5s。直接交给预取线程渐进构建。
            if not gi._bytes_cache and not gi._failed_cache:
                return
            cid_to_cell = {c: i for i, c in enumerate(page)}
            for cid in page:
                path = self.app.img_index.get_image(cid)
                if path and gi.has_cached_bytes(path, pw):
                    try:
                        self.app._photo(cid, max(1, round(aw / UI_SCALE / DPI_FACTOR)))
                        ci = cid_to_cell.get(cid)
                        if ci is not None and ci < len(self._pool_cells):
                            self._update_pool_cell(self._pool_cells[ci], cid)
                    except Exception:
                        pass
        except Exception:
            pass

    def _pool_prev(self):
        if self.pool_page > 0:
            self.pool_page -= 1
            self._refresh_pool(recompute=False)   # 过滤结果未变，只重渲染
            self._build_page_ready()   # 立即显示预取命中的卡图

    def _pool_next(self):
        per_page = self.POOL_COLS * getattr(self, "_pool_rows", self.POOL_ROWS)
        if (self.pool_page + 1) * per_page < len(self.pool_filtered):
            self.pool_page += 1
            self._refresh_pool(recompute=False)   # 过滤结果未变，只重渲染
            self._build_page_ready()   # 立即显示预取命中的卡图

    def _save(self):
        name = self.name_var.get().strip()
        if not name:
            from tkinter import messagebox
            messagebox.showinfo("提示", "请先输入牌组名")
            return
        if len(self.current) < 40:
            from tkinter import messagebox
            messagebox.showinfo("提示", f"卡组只有 {len(self.current)} 张（至少 40 张才能对战）")
            return
        os.makedirs(self.deck_dir, exist_ok=True)
        safe = "".join(c for c in name if c not in '\\/:*?"<>|').strip() or "自定义卡组"
        path = os.path.join(self.deck_dir, f"{safe}.txt")
        with open(path, "w", encoding="utf-8") as f:
            for cid in self.current:
                f.write(cid + "\n")
        from tkinter import messagebox
        messagebox.showinfo("保存成功", f"已保存到 {path}\n（共 {len(self.current)} 张）")

    def _load(self):
        """Open a deck by picking a local .txt file (file dialog). After
        loading, the pool auto-switches to the deck's dominant series."""
        from tkinter import filedialog, messagebox
        start = self.deck_dir if os.path.isdir(self.deck_dir) else os.path.expanduser("~")
        path = filedialog.askopenfilename(
            title="选择要打开的卡组文件",
            initialdir=start,
            filetypes=[("黑白双翼卡组", "*.txt"), ("所有文件", "*.*")])
        if not path:
            return
        if not os.path.isfile(path):
            messagebox.showwarning("错误", "未找到该牌组文件")
            return
        ids = []
        with open(path, "r", encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if ln in self.cards:
                    ids.append(ln)
        if not ids:
            messagebox.showwarning("错误", "该文件不包含可识别的卡牌")
            return
        self.current = ids
        self.name_var.set(os.path.splitext(os.path.basename(path))[0])
        self._refresh_current()
        # 加载后按禁限表检查（Neo-Standard，开关开启时），违规在状态栏提示
        if self._ban_check:
            try:
                from ws.banlist import check_deck
                viol = check_deck(self.current, fmt=self._ban_fmt, banlist=self._banlist)
                if viol:
                    self.deck_status.configure(
                        text=f"卡组含 {len(viol)} 项禁限违规：" + viol[0],
                        fg="#e07070")
            except Exception:
                pass
        # auto-switch the pool to the deck's dominant series
        groups = self._series_groups()
        from collections import Counter
        cnt = Counter()
        for cid in self.current:
            if "/" not in cid:
                continue
            key = cid.split("/")[0]
            for name, prefixes in groups.items():
                if key in prefixes:
                    cnt[name] += 1
                    break
        if cnt:
            top = cnt.most_common(1)[0][0]
            self.series_var.set(top)
            self.set_var.set("全部")
            self._apply_filters()

    def _new_deck(self):
        self.current = []
        self.name_var.set("")
        self._refresh_current()

    def _resume(self):
        """[R642] 复用已隐藏的编辑器：`pack()` 回来并刷新（卡组可能已被外部改动）。

        返回 True 表示复用成功；False 表示调用方应改为新建。
        """
        _m = getattr(self, "_main", None)
        if _m is None:
            return False
        try:
            if not _m.winfo_exists():
                return False
            self._ui_busy(0.5)
            _m.pack(fill="both", expand=True, padx=10, pady=8)
            # 卡组/卡池可能已过期（用户关掉后又改过）⇒ 重新读盘并刷新
            self._refresh_current()
            self._refresh_pool()
            # [R645] ⚠️ **重新绑定 `<Configure>`**：`_close()` 里 `unbind` 过它，
            #   而本函数（复用路径）原先没有重绑 ⇒ 之后窗口缩放/最大化全部无响应。
            try:
                _fn = getattr(self, "_cfg_func", None)
                if _fn is not None:
                    self._cfg_bind = self.app.root.bind("<Configure>", _fn, add="+")
            except Exception:
                pass
            # [R644] ⚠️ `pack()` 之后**必须补一次网格重排**：编辑器隐藏期间
            #   （`_close` 的 `pack_forget`）控件不在布局中，窗口若被改过大小，
            #   `_on_cfg` 那时算出的 canvas 尺寸没变 ⇒ `_resize_*` 判定"无变化"直接 return；
            #   而这里 `pack()` 回来时已经没人再触发重排了 ⇒ 网格停留在旧尺寸
            #   （用户报告「改变窗口大小不能自适应」）。
            #   延时 80ms：等 pack 生效、Tk 完成尺寸计算后再算。
            try:
                self.app.root.after(80, self._do_resize)
            except Exception:
                pass
            return True
        except Exception:
            return False

    def _close(self):
        # 解绑窗口级 <Configure> 回调：编辑器关闭后窗口调整/全屏切换不再触发
        # [R640] 返回主界面同样要让后台卡图解码线程让路 —— 本编辑器**构建/刷新**时
        #   都调了 `_ui_busy`，但"关闭回主界面"这条路径漏了：主界面重建（卡池网格等）
        #   期间仍与 4 个后台解码线程抢 GIL ⇒ 用户报告「点返回时卡顿」。
        self._ui_busy(1.0)
        if getattr(self, "_cfg_bind", None):
            try:
                self.app.root.unbind("<Configure>", self._cfg_bind)
            except Exception:
                pass
        # [R642] **隐藏而不销毁**：`_clear_layout()` 因 `_persistent_tool` 会跳过它，
        #   下次进编辑器只需 `_resume()`（pack 回来 + 刷新），省掉整轮重建。
        try:
            self._main.pack_forget()
        except Exception:
            pass
        if self.on_close:
            self.on_close()


# ---------------------------------------------------------------------------
# AI 策略编辑（AIProfileEditor）
# ---------------------------------------------------------------------------

class AIProfileEditor:
    """AI 策略编辑器（重构版）：
    - 左侧：卡组卡图网格（可放大至贴滚动条），点击/拖拽卡图加入当前策略
    - 右侧：下拉选择策略（等级 0-3 / 各阶段 / 战斗步骤 / 固定Combo / 推牌），
      策略框内为使用卡牌的优先级排列（可拖入/移除/调优先级）+ 策略文本；
      策略上方为只读预览（当前策略卡牌卡图与优先级）。
    """

    PRIORITY_KEYS = ["play", "attack", "keep", "back", "act", "clock", "encore"]
    PRIORITY_LABELS = {"play": "出牌", "attack": "攻击", "keep": "保留", "back": "后排",
                       "act": "起效果", "clock": "时计", "encore": "再演"}
    GRID_COLS = 3

    def __init__(self, app: TkApp, cards: dict, decks: dict, on_close=None,
                 recorder=None, replayer=None):
        from .ai_profile import (AIProfile, profile_dir, list_profiles)
        self.app = app
        self.cards = cards
        self.decks = decks
        self.on_close = on_close
        self._recorder = recorder     # combo 录制回调（ws_client 提供）
        self._replayer = replayer     # combo AI 复现回调（ws_client 提供）
        self.profile = AIProfile()
        self.deck_key = ""
        self.deck_ids: List[str] = []
        self._photo_refs = []
        self._drag_cid: Optional[str] = None
        self._combo_mode = False               # 当前是否在 COMBO 编辑模式
        self._cur_combo: Optional[int] = None  # combo 模式下当前组合索引
        self._grid_cells = []                  # 左侧卡图格子缓存
        r = self.app.root
        self.app._clear_layout()
        try:
            sh = r.winfo_screenheight()
            r.geometry(f"1500x{max(900, sh - 60)}")
        except Exception:
            pass
        main = tk.Frame(r, bg="#1a1d24")
        main.pack(fill="both", expand=True, padx=10, pady=8)
        self._build_head(main)
        body = tk.Frame(main, bg="#1a1d24")
        body.pack(fill="both", expand=True, pady=6)
        self._build_left(body)
        self._build_right(body)
        # 默认载入第一个卡组
        if decks:
            self.deck_var.set(list(decks.keys())[0])
            self._load_deck()
        self._refresh_strategy_view()

    # ------------------------------------------------------------------ head
    def _build_head(self, main):
        head = tk.Frame(main, bg="#1a1d24")
        head.pack(fill="x", pady=4)
        tk.Label(head, text="🤖 AI 策略编辑", bg="#1a1d24", fg="#e8c35a",
                 font=("Microsoft YaHei", max(SZ(16), 6), "bold")).pack(side="left")
        tk.Label(head, text="AI 名称:", bg="#1a1d24", fg="#9aa0ad").pack(side="left", padx=(26, 4))
        self.name_var = tk.StringVar(value="AI-1")
        tk.Entry(head, textvariable=self.name_var, bg="#2d3342", fg="#e8e8ea",
                 insertbackground="#e8e8ea", width=14, font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left")
        tk.Label(head, text="卡组:", bg="#1a1d24", fg="#9aa0ad").pack(side="left", padx=(16, 4))
        names = list(self.decks.keys())
        opts = names or ["（无牌组）"]
        self.deck_var = tk.StringVar(value=opts[0])
        _df = ("Microsoft YaHei", max(SZ(11), 7))
        om = tk.OptionMenu(head, self.deck_var, *opts)
        om.config(font=_df, bg="#2d3342", fg="#e8e8ea", activebackground="#3a4152",
                  activeforeground="#e8e8ea", highlightthickness=0,
                  bd=max(1, SZ(1)), relief="flat", padx=max(2, SZ(5)),
                  pady=max(1, SZ(2)))
        try:
            om["menu"].config(font=_df, bg="#2d3342", fg="#e8e8ea",
                              activebackground="#39415a", activeforeground="#e8c35a")
        except Exception:
            pass
        om.pack(side="left", padx=4)
        tk.Button(head, text="载入卡组", command=self._load_deck, bg="#39415a", fg="#e8e8ea",
                  bd=0, padx=10, pady=4).pack(side="left", padx=6)
        tk.Button(head, text="＋ 新建配置", command=self._new_profile, bg="#3b7a4a", fg="#e8e8ea",
                  bd=0, padx=10, pady=4).pack(side="left", padx=6)
        tk.Button(head, text="加载配置", command=self._load_profile, bg="#39415a", fg="#e8e8ea",
                  bd=0, padx=10, pady=4).pack(side="left", padx=6)
        tk.Button(head, text="保存配置", command=self._save_profile, bg="#e8c35a", fg="#1a1d24",
                  bd=0, padx=16, pady=4, font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(side="left", padx=6)
        tk.Button(head, text="🗑 删除配置", command=self._del_profile, bg="#8a3b3b", fg="#e8e8ea",
                  bd=0, padx=10, pady=4).pack(side="left", padx=6)
        tk.Button(head, text="返回", command=self._close, bg="#7a3b3b", fg="#e8e8ea",
                  bd=0, padx=10, pady=4).pack(side="left", padx=6)
        self._status = tk.Label(head, text="", bg="#1a1d24", fg="#e8c35a",
                                font=("Microsoft YaHei", max(SZ(11), 7)))
        self._status.pack(side="left", padx=10)

    # ------------------------------------------------------------------ left: card grid
    def _build_left(self, body):
        left = tk.Frame(body, bg="#242936", padx=8, pady=6)
        left.pack(side="left", fill="y", padx=(0, 6))
        tk.Label(left, text="卡组卡牌（点击/拖入右侧策略框，右键看详情）",
                 bg="#242936", fg="#e8c35a", font=("Microsoft YaHei", max(SZ(11), 6), "bold")).pack(anchor="w")
        self._deck_label = tk.Label(left, text="", bg="#242936", fg="#9aa0ad",
                                    font=("Microsoft YaHei", max(SZ(11), 7)))
        self._deck_label.pack(anchor="w", pady=(2, 4))
        # 滚动条先 pack（占据右侧列），canvas 再填充剩余空间，避免被覆盖
        vsb = tk.Scrollbar(left, orient="vertical")
        vsb.pack(side="right", fill="y")
        self.grid_canvas = tk.Canvas(left, bg="#242936", highlightthickness=0)
        self.grid_canvas.pack(fill="both", expand=True)
        vsb.configure(command=self.grid_canvas.yview)
        self.grid_canvas.configure(yscrollcommand=vsb.set)
        self.grid_frame = tk.Frame(self.grid_canvas, bg="#242936")
        self.grid_canvas.create_window((0, 0), window=self.grid_frame, anchor="nw")
        self.grid_frame.bind("<Configure>",
                             lambda _e: self.grid_canvas.configure(scrollregion=self.grid_canvas.bbox("all")))
        # 鼠标滚轮滚动卡图网格（指针在 canvas 区域内即滚动，无需点击滚动条）
        def _grid_wheel(e):
            try:
                self.grid_canvas.yview_scroll(-1 * (e.delta // 120), "units")
                return "break"
            except Exception:
                return None
        try:
            self.grid_canvas.bind("<MouseWheel>", _grid_wheel, add="+")
        except Exception:
            pass
        try:
            left.bind("<Configure>", lambda _e: self._resize_grid())
            self.grid_canvas.bind("<Configure>", lambda _e: self._resize_grid())
        except Exception:
            pass

    def _grid_width(self) -> int:
        """卡图网格可用宽度：canvas 可视宽度（贴滚动条）。"""
        try:
            w = self.grid_canvas.winfo_width()
            if w > 60:
                return w - 12
        except Exception:
            pass
        return 420

    def _resize_grid(self):
        if not getattr(self, "_grid_built", False):
            return
        aw = self._grid_width() // self.GRID_COLS - 10
        if aw < 60:
            aw = 60
        if getattr(self, "_grid_art_w", 0) and abs(aw - self._grid_art_w) < 3:
            return
        self._grid_art_w = aw
        for cell in self._grid_cells:
            try:
                cell.destroy()
            except Exception:
                pass
        self._grid_cells = []
        self._refresh_card_grid()

    def _refresh_card_grid(self):
        for w in self.grid_frame.winfo_children():
            w.destroy()
        self._photo_refs = []
        self._grid_built = True
        aw = getattr(self, "_grid_art_w", 0) or (self._grid_width() // self.GRID_COLS - 10)
        if aw < 60:
            aw = 60
        self._grid_art_w = aw
        ah = int(aw * (self.app.SLOT_H / self.app.SLOT_W))
        seen = []
        for cid in self.deck_ids:
            if cid not in seen:
                seen.append(cid)
        # 网格总宽按实际列宽（photo 渲染宽 + 边框/边距）——用逻辑 aw 会
        # 比实际列窄，第三列溢出 canvas 被裁（"只显示两列"）
        pw = self.app._grid_photo_width(aw)
        col_w = pw + 10
        self.grid_frame.configure(width=col_w * self.GRID_COLS + 24)
        self._grid_cells = []
        for idx, cid in enumerate(seen):
            row, col = divmod(idx, self.GRID_COLS)
            card = self.cards.get(cid)
            if card is None:
                continue
            # 卡图按实际渲染尺寸放置（_photo 宽度经 SZ+8px 量化，与 aw 存在
            # 数像素差异——固定 Label 尺寸会裁切卡图边缘，显示不完整）
            photo = self.app._photo(cid, max(1, round(aw / UI_SCALE / DPI_FACTOR)))
            if photo:
                pw2, ph = photo.width(), photo.height()
            else:
                pw2, ph = pw, ah
            cell = tk.Frame(self.grid_frame, bg="#232936", bd=1, relief="groove",
                            highlightthickness=1, highlightbackground="#3a4152",
                            width=pw2 + 10, height=ph + 36)
            cell.pack_propagate(False)
            cell.grid(row=row, column=col, padx=3, pady=3)
            photo_lbl = tk.Label(cell, bg="#232936")
            photo_lbl.place(x=5, y=2, width=pw2, height=ph)
            if photo:
                photo_lbl.configure(image=photo, text="", bg="#232936")
                self._photo_refs.append(photo)
                self.app._keep(photo)
            else:
                photo_lbl.configure(text=card.name[:4], fg="#e8e8ea",
                                    font=("Microsoft YaHei", max(SZ(8), 6)))
            nm = tk.Label(cell, bg="#232936", fg="#9aa0ad", text=card.name[:10],
                          font=("Microsoft YaHei", max(SZ(7), 6)))
            nm.place(x=2, y=ph + 3, width=pw2 + 6)
            pr = tk.Label(cell, bg="#232936", fg="#5a6072", text="点击/拖入策略框",
                          font=("Microsoft YaHei", max(SZ(7), 6)))
            pr.place(x=2, y=ph + 18, width=pw2 + 6)
            for w in (cell, photo_lbl, nm, pr):
                w.bind("<Button-1>", lambda e, c=cid: self._drag_start(c))
                w.bind("<ButtonRelease-1>", lambda e, c=cid: self._drag_release(c))
                w.bind("<Button-3>", lambda e, c=cid: self._show_card_detail(
                    c, return_to=(e.x_root, e.y_root)))
            self._grid_cells.append(cell)
        # 网格总宽按实际列宽（含边框/边距的请求宽）——确保全部列完整显示
        try:
            self.grid_frame.update_idletasks()
            req = max(c.winfo_reqwidth() for c in self._grid_cells)
            self.grid_frame.configure(width=req * self.GRID_COLS + 24)
        except Exception:
            pass
        self.grid_canvas.configure(scrollregion=self.grid_canvas.bbox("all"))
        self.grid_canvas.yview_moveto(0)

    # ------------------------------------------------------------------ drag & drop
    def _show_card_detail(self, cid: str, return_to=None):
        """右键卡组卡牌查看详情（构造临时实例走 TkApp 详情弹窗）。
        return_to=(x, y)：详情关闭后鼠标移回该全局坐标（来源卡图中心）。"""
        from ws.game import CardInstance, PlayerState
        card = self.cards.get(cid)
        if card is None:
            return
        ci = CardInstance(card, PlayerState("查看", []))
        self.app._show_card_detail(ci, return_to=return_to)

    def _drag_start(self, cid: str):
        self._drag_cid = cid
        try:
            self.grid_canvas.configure(cursor="crosshair")
        except Exception:
            pass
        self._status.configure(text=f"拖拽 {self.cards[cid].name} 到右侧策略框（点击释放即加入）")

    def _drag_release(self, cid: str):
        """左侧卡点击释放：加入当前策略（等效拖入）。"""
        self._drag_cid = None
        try:
            self.grid_canvas.configure(cursor="")
        except Exception:
            pass
        self._drop_card(cid)

    def _drop_card(self, cid: str):
        k = self._cur_key()
        if not k:
            return
        card = self.cards.get(cid)
        if card is None:
            return
        if k == "combo":
            self._combo_add_card(cid)
        elif k.startswith("op"):
            # 操作类型维度：写入全局卡操作优先级
            op = k[len("op"):]
            d = self.profile.card_prios.setdefault(cid, {})
            d[op] = self.profile.strategy_default.get(k, 50)
        else:
            d = self.profile.strategy_cards.setdefault(k, {})
            d.setdefault(cid, 50)
        self._refresh_strategy_view()

    # ------------------------------------------------------------------ right: strategy editor
    _PHASE_OPTS = {   # 阶段 -> 操作类型下拉选项（key 前缀）
        "any": [("通用", "keep")],
        "draw": [("通用", "keep")],
        "clock": [("时计放置", "clock")],
        "main": [("出牌", "play"), ("攻击", "attack"), ("起效果", "act"),
                 ("放置前排", "front"), ("放置后排", "back"), ("前列中央", "center")],
        "climax": [("通用", "keep")],
        "attack": [("攻击宣言", "battle_declaration"), ("触发检查", "battle_trigger"),
                   ("反击", "battle_counter"), ("伤害", "battle_damage"),
                   ("战斗解决", "battle_battle"), ("攻击顺序", "battle_order")],
        "encore": [("再演", "encore")],
        "end": [("通用", "keep")],
    }

    def _build_right(self, body):
        right = tk.Frame(body, bg="#242936", padx=10, pady=6)
        right.pack(side="left", fill="both", expand=True)
        # 只读预览：当前策略卡牌卡图 + 优先级
        tk.Label(right, text="策略卡牌预览（只读，随策略变化）", bg="#242936", fg="#9aa0ad",
                 font=("Microsoft YaHei", max(SZ(11), 7))).pack(anchor="w")
        self.preview_frame = tk.Frame(right, bg="#242936", height=112)
        self.preview_frame.pack(fill="x", pady=(2, 6))
        self.preview_frame.pack_propagate(False)
        # 四级下拉：等级 -> 阶段 -> 操作类型 -> COMBO
        sel = tk.Frame(right, bg="#242936")
        sel.pack(fill="x", pady=(0, 4))
        # 下拉栏：等级 -> 回合条件(仅0级) -> 阶段 -> 操作类型 -> COMBO
        sel = tk.Frame(right, bg="#242936")
        sel.pack(fill="x", pady=(0, 4))
        tk.Label(sel, text="等级:", bg="#242936", fg="#e8c35a",
                 font=("Microsoft YaHei", max(SZ(11), 7), "bold")).grid(row=0, column=0, sticky="w")
        self.lv_var = tk.StringVar(value="0")
        self.lv_menu = _style_optionmenu(tk.OptionMenu(
            sel, self.lv_var, "0", "1", "2", "3",
            command=lambda _v: self._on_level_pick()))
        self.lv_menu.grid(row=0, column=1, padx=(2, 14))
        # 回合条件下拉：仅等级 0 显示（第一回合先手/后手/其他回合）；grid_remove 保持原位
        self.round_lbl = tk.Label(sel, text="回合:", bg="#242936", fg="#e8c35a",
                                  font=("Microsoft YaHei", max(SZ(11), 7), "bold"))
        self.round_lbl.grid(row=0, column=2, sticky="w")
        self.round_var = tk.StringVar(value="其他回合")
        self.round_menu = _style_optionmenu(tk.OptionMenu(
            sel, self.round_var, "第一回合先手", "第一回合后手", "其他回合",
            command=lambda _v: self._on_round_pick()))
        self.round_menu.grid(row=0, column=3, padx=(2, 14))
        self._set_round_visible(self.lv_var.get() == "0")
        tk.Label(sel, text="阶段:", bg="#242936", fg="#e8c35a",
                 font=("Microsoft YaHei", max(SZ(11), 7), "bold")).grid(row=0, column=4, sticky="w")
        self.phase_var = tk.StringVar(value="整级通用")
        self.phase_menu = _style_optionmenu(tk.OptionMenu(
            sel, self.phase_var, *["整级通用", "抽牌", "时钟", "主要", "高潮", "攻击", "再演", "结束"],
            command=lambda _v: self._on_phase_pick()))
        self.phase_menu.grid(row=0, column=5, padx=(2, 14))
        tk.Label(sel, text="操作类型:", bg="#242936", fg="#e8c35a",
                 font=("Microsoft YaHei", max(SZ(11), 7), "bold")).grid(row=0, column=6, sticky="w")
        self.op_var = tk.StringVar(value="通用")
        self.op_menu = _style_optionmenu(tk.OptionMenu(
            sel, self.op_var, "通用",
            command=lambda _v: self._on_op_pick()))
        self.op_menu.grid(row=0, column=7, padx=(2, 14))
        tk.Label(sel, text="COMBO:", bg="#242936", fg="#e8c35a",
                 font=("Microsoft YaHei", max(SZ(11), 7), "bold")).grid(row=0, column=8, sticky="w")
        self.combo_btn = tk.Button(sel, text="固定 Combo 编辑",
                                   command=lambda: self._switch_combo_mode(True),
                                   bg="#39415a", fg="#e8e8ea", bd=0, padx=10, pady=2)
        self.combo_btn.grid(row=0, column=9, padx=2)
        # 策略编辑框（卡牌优先级排列 + 文本 / combo / 推牌）
        self.editor = tk.Frame(right, bg="#1d212b", bd=1, relief="groove")
        self.editor.pack(fill="both", expand=True, pady=(0, 0))
        self._build_editor_parts()

    def _strategy_defs(self):
        from .ai_profile import LEVEL_KEYS, PHASE_KEYS, PHASE_LABELS, BATTLE_KEYS, BATTLE_LABELS
        defs = []
        for lv in LEVEL_KEYS:
            defs.append((f"等级 {lv}", f"level{lv}"))
        defs.append(("等级 0（第一回合先手）", "level0_first"))
        defs.append(("等级 0（第一回合后手）", "level0_second"))
        for k in PHASE_KEYS:
            defs.append((f"{PHASE_LABELS.get(k, k)}阶段", f"phase{k}"))
        for k in BATTLE_KEYS:
            defs.append((f"战斗·{BATTLE_LABELS.get(k, k)}", f"battle{k}"))
        defs.append(("固定 Combo", "combo"))
        defs.append(("推牌策略", "clock"))
        return defs

    def _key_label(self, key: str) -> str:
        for label, k in self._strategy_defs():
            if k == key:
                return label
        return key

    def _build_editor_parts(self):
        tk.Label(self.editor, text="使用卡牌优先级排列（从左侧点击/拖入卡图；卡上 +/- 调优先级，右键移除）",
                 bg="#1d212b", fg="#e8c35a", font=("Microsoft YaHei", max(SZ(11), 7))).pack(anchor="w", padx=8, pady=(6, 2))
        self.cards_frame = tk.Frame(self.editor, bg="#1d212b", height=196)
        self.cards_frame.pack(fill="x", padx=8)
        self.cards_frame.pack_propagate(False)
        tk.Label(self.editor, text="策略描述：", bg="#1d212b", fg="#9aa0ad",
                 font=("Microsoft YaHei", max(SZ(11), 7))).pack(anchor="w", padx=8, pady=(4, 0))
        self.strategy_text = tk.Text(self.editor, bg="#16181f", fg="#c6ccd8",
                                     insertbackground="#e8e8ea", font=("Microsoft YaHei", max(SZ(11), 7)),
                                     wrap="char", bd=0, height=6)
        self.strategy_text.pack(fill="both", expand=True, padx=8, pady=(0, 6))
        tk.Label(self.editor, text="可执行参数（每行一项：参数名 = 数值，引擎会按它改变 AI 行为）",
                 bg="#1d212b", fg="#7fd6a0",
                 font=("Microsoft YaHei", max(SZ(11), 7))).pack(anchor="w", padx=8)
        self.params_text = tk.Text(self.editor, bg="#16181f", fg="#9fe8bb",
                                   insertbackground="#e8e8ea",
                                   font=("Consolas", max(SZ(11), 7)),
                                   wrap="none", bd=0, height=3)
        self.params_text.pack(fill="x", padx=8, pady=(0, 2))
        self.params_hint = tk.Label(self.editor, text="", bg="#1d212b", fg="#6c7486",
                                    font=("Microsoft YaHei", max(SZ(11), 7)),
                                    anchor="w", justify="left", wraplength=560)
        self.params_hint.pack(fill="x", padx=8, pady=(0, 6))

    # ------------------------------------------------------------------ strategy switching (4-level)
    _PHASE_KEY = {"整级通用": "any", "抽牌": "draw", "时钟": "clock", "主要": "main",
                  "高潮": "climax", "攻击": "attack", "再演": "encore", "结束": "end"}

    def _on_level_pick(self):
        self._set_round_visible(self.lv_var.get() == "0")
        self._refresh_opts()
        self._sync_and_refresh()

    def _set_round_visible(self, visible: bool):
        """回合条件下拉仅在等级 0 时显示；grid_remove/grid 恢复原位，位置不跳动。"""
        try:
            if visible:
                self.round_lbl.grid()
                self.round_menu.grid()
            else:
                self.round_lbl.grid_remove()
                self.round_menu.grid_remove()
        except Exception:
            pass

    def _on_round_pick(self):
        self._sync_and_refresh()

    def _on_phase_pick(self):
        self._refresh_opts()
        self._sync_and_refresh()

    def _on_op_pick(self):
        self._sync_and_refresh()

    def _refresh_opts(self):
        """阶段/操作类型下拉按包含关系刷新。"""
        phase = self.phase_var.get()
        pk = self._PHASE_KEY.get(phase, "any")
        opts = self._PHASE_OPTS.get(pk, [("通用", "keep")])
        menu = self.op_menu["menu"]
        menu.delete(0, "end")
        for label, _k in opts:
            menu.add_command(label=label,
                             command=lambda v=label: self.op_var.set(v))
        if not self.op_var.get() or self.op_var.get() not in [o[0] for o in opts]:
            self.op_var.set(opts[0][0])

    def _cur_key(self) -> Optional[str]:
        """根据 等级/阶段/操作类型 计算当前编辑目标 key。"""
        lv = self.lv_var.get()
        phase = self.phase_var.get()
        pk = self._PHASE_KEY.get(phase, "any")
        op = self.op_var.get()
        op_key = None
        for label, k in self._PHASE_OPTS.get(pk, [("通用", "keep")]):
            if label == op:
                op_key = k
                break
        if self._combo_mode:
            return "combo"
        if pk == "any":
            if lv == "0":
                rc = self.round_var.get()
                if rc == "第一回合先手":
                    return "level0_first"
                if rc == "第一回合后手":
                    return "level0_second"
            return f"level{lv}"
        if op_key and op_key.startswith("battle_"):
            return op_key   # battle<step>
        if op_key and op_key != "keep":
            return f"op{op_key}"
        return f"phase{pk}"

    def _cur_strategy_text_key(self):
        k = self._cur_key()
        if k and k.startswith("level"):
            return ("level", k[len("level"):])
        if k and k.startswith("phase"):
            return ("phase", k[len("phase"):])
        if k and k.startswith("battle"):
            return ("battle", k[len("battle"):])
        return None

    def _sync_strategy_text(self):
        """把当前策略文本与可执行参数写回 profile（切换前调用）。"""
        try:
            self._sync_params_text()
        except Exception:
            pass
        tk = self._cur_strategy_text_key()
        if tk is None:
            return
        kind, idx = tk
        val = self.strategy_text.get("1.0", "end").strip()
        store = {"level": self.profile.level_strategy,
                 "phase": self.profile.phase_strategy,
                 "battle": self.profile.battle_strategy}[kind]
        if val:
            store[idx] = val
        else:
            store.pop(idx, None)

    def _sync_and_refresh(self):
        self._sync_strategy_text()
        self._refresh_strategy_view()

    def _switch_combo_mode(self, on: bool):
        self._sync_strategy_text()
        if on and self._combo_mode:
            # 已在 combo 模式：再次点击按钮退出
            self._combo_mode = False
            self.combo_btn.configure(bg="#39415a", fg="#e8e8ea", text="固定 Combo 编辑")
            self._refresh_strategy_view()
            return
        self._combo_mode = on
        self._cur_combo = 0 if self.profile.combos else None
        if on:
            self.combo_btn.configure(bg="#e8c35a", fg="#1a1d24", text="退出 Combo 编辑")
        else:
            self.combo_btn.configure(bg="#39415a", fg="#e8e8ea", text="固定 Combo 编辑")
        self._refresh_strategy_view()

    # ------------------------------------------------------------------ strategy view
    def _refresh_strategy_view(self):
        # combo 模式：组合区延伸到编辑框底部（隐藏策略文本区）
        is_combo = (self._cur_key() == "combo")
        try:
            if is_combo:
                self.cards_frame.pack_forget()
                self.cards_frame.configure(height=1)
                self.cards_frame.pack_propagate(True)
                self.cards_frame.pack(fill="both", expand=True, padx=8)
                self.strategy_text.pack_forget()
            else:
                self.cards_frame.pack_forget()
                self.cards_frame.configure(height=196)
                self.cards_frame.pack_propagate(False)
                self.cards_frame.pack(fill="x", padx=8)
                if not self.strategy_text.winfo_ismapped():
                    self.strategy_text.pack(fill="both", expand=True, padx=8, pady=(0, 6))
        except Exception:
            pass
        self._render_preview()
        self._render_cards_area()
        self._render_text_area()

    def _strategy_cards(self) -> dict:
        k = self._cur_key()
        if not k or k == "combo":
            return {}
        if k.startswith("op"):
            # 操作类型维度：读取全局卡操作优先级
            op = k[len("op"):]
            return {cid: d.get(op, 50) for cid, d in self.profile.card_prios.items() if op in d}
        return self.profile.strategy_cards.get(k, {})

    def _render_preview(self):
        """只读预览：当前策略卡牌卡图 + 优先级。"""
        for w in self.preview_frame.winfo_children():
            w.destroy()
        cards = self._strategy_cards()
        if not cards:
            tk.Label(self.preview_frame, text="（当前策略未设置卡牌）", bg="#242936",
                     fg="#5a6072", font=("Microsoft YaHei", max(SZ(11), 7))).pack(pady=22)
            return
        for cid, prio in cards.items():
            cell = tk.Frame(self.preview_frame, bg="#2d3342", bd=1, relief="groove", padx=3, pady=2)
            cell.pack(side="left", padx=3)
            ph = self.app._photo(cid, 60)
            if ph:
                lbl = tk.Label(cell, image=ph, bg="#2d3342")
                cell.image = ph
                self._photo_refs.append(ph)
                self.app._keep(ph)
            else:
                lbl = tk.Label(cell, text=(self.cards.get(cid).name if cid in self.cards else "?")[:5],
                               bg="#2d3342", fg="#e8e8ea", font=("Microsoft YaHei", max(SZ(7), 6)))
            lbl.pack()
            tk.Label(cell, text=f"优先级 {prio}", bg="#2d3342", fg="#e8c35a",
                     font=("Microsoft YaHei", max(SZ(8), 6))).pack()

    def _render_cards_area(self):
        """策略框：卡牌优先级排列（可编辑）/ combo 组合。"""
        for w in self.cards_frame.winfo_children():
            w.destroy()
        k = self._cur_key()
        if k == "combo":
            self._render_combo_area()
            return
        # 默认优先级（未加入策略的卡视为相同，可统一调整）
        dflt = self.profile.strategy_default.get(k, 50)
        drow = tk.Frame(self.cards_frame, bg="#1d212b")
        drow.pack(anchor="w", pady=(0, 4))
        tk.Label(drow, text="未加入卡默认优先级：", bg="#1d212b", fg="#9aa0ad",
                 font=("Microsoft YaHei", max(SZ(11), 7))).pack(side="left")
        sv = tk.IntVar(value=dflt)
        sc = tk.Scale(drow, from_=0, to=100, orient="horizontal", variable=sv,
                      length=160, bg="#1d212b", fg="#e8e8ea", troughcolor="#39415a",
                      highlightthickness=0, bd=0, font=("Microsoft YaHei", max(SZ(7), 6)))
        sc.pack(side="left")
        sc.configure(command=lambda v: self._set_default(int(float(v))))
        tk.Label(drow, text="（策略中未加入的卡使用该值）", bg="#1d212b", fg="#5a6072",
                 font=("Microsoft YaHei", max(SZ(8), 6))).pack(side="left", padx=6)
        cards = self._strategy_cards()
        if not cards:
            tk.Label(self.cards_frame, text="← 从左侧卡组点击/拖入卡图，设置本策略的卡牌优先级",
                     bg="#1d212b", fg="#5a6072", font=("Microsoft YaHei", max(SZ(11), 7))).pack(pady=30)
            return
        for cid, prio in cards.items():
            cell = tk.Frame(self.cards_frame, bg="#2d3342", bd=1, relief="groove", padx=3, pady=2)
            cell.pack(side="left", padx=4, pady=4)
            ph = self.app._photo(cid, 78)
            if ph:
                lbl = tk.Label(cell, image=ph, bg="#2d3342")
                cell.image = ph
                self._photo_refs.append(ph)
                self.app._keep(ph)
            else:
                lbl = tk.Label(cell, text=(self.cards.get(cid).name if cid in self.cards else "?")[:6],
                               bg="#2d3342", fg="#e8e8ea", width=10, height=6)
            lbl.pack()
            name = self.cards.get(cid).name if cid in self.cards else cid
            tk.Label(cell, text=name[:8], bg="#2d3342", fg="#9aa0ad",
                     font=("Microsoft YaHei", max(SZ(7), 6))).pack()
            row = tk.Frame(cell, bg="#2d3342")
            row.pack()
            tk.Button(row, text="−", command=lambda c=cid: self._prio_step(c, -10),
                      bg="#39415a", fg="#e8e8ea", bd=0, width=2,
                      font=("Microsoft YaHei", max(SZ(8), 6))).pack(side="left", padx=1)
            tk.Label(row, text=str(prio), bg="#2d3342", fg="#e8c35a",
                     font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(side="left", padx=2)
            tk.Button(row, text="＋", command=lambda c=cid: self._prio_step(c, 10),
                      bg="#39415a", fg="#e8e8ea", bd=0, width=2,
                      font=("Microsoft YaHei", max(SZ(8), 6))).pack(side="left", padx=1)
            for w in (cell, lbl):
                w.bind("<Button-3>", lambda e, c=cid: self._prio_remove(c))
                w.bind("<ButtonRelease-1>", lambda e, c=cid: self._drop_card(c))

    def _set_default(self, val: int):
        k = self._cur_key()
        if not k or k == "combo":
            return
        self.profile.strategy_default[k] = val

    def _prio_step(self, cid: str, delta: int):
        k = self._cur_key()
        if not k:
            return
        if k.startswith("op"):
            op = k[len("op"):]
            d = self.profile.card_prios.setdefault(cid, {})
            d[op] = max(0, min(100, d.get(op, 50) + delta))
        else:
            d = self.profile.strategy_cards.setdefault(k, {})
            d[cid] = max(0, min(100, d.get(cid, 50) + delta))
        self._refresh_strategy_view()

    def _prio_remove(self, cid: str):
        k = self._cur_key()
        if not k:
            return
        if k.startswith("op"):
            op = k[len("op"):]
            d = self.profile.card_prios.get(cid)
            if d and op in d:
                del d[op]
        else:
            d = self.profile.strategy_cards.get(k)
            if d and cid in d:
                del d[cid]
        self._refresh_strategy_view()

    # ------------------------------------------------------------------ combo
    def _combo_num(self, i: int) -> int:
        """组合稳定编号（创建时分配、删除不重排；缺失时回退索引+1）。"""
        if i < len(self.profile.combo_nums) and self.profile.combo_nums[i]:
            return self.profile.combo_nums[i]
        return i + 1

    def _next_combo_num(self) -> int:
        """下一个组合编号：最小未使用编号（删除后空缺优先复用）。"""
        used = set(self.profile.combo_nums)
        n = 1
        while n in used:
            n += 1
        return n

    def _combo_label(self, i: int) -> str:
        """组合下拉标签（仅非等效组合；等效组合显示在原组合下方）。"""
        n_ops = len(self.profile.combo_ops[i]) if i < len(self.profile.combo_ops) else 0
        num = self._combo_num(i)
        return f"组合{num}·已录制{n_ops}步" if n_ops else f"组合{num}·未录制"

    def _combo_root(self, i: int) -> int:
        """组合 i 的源头：沿等效链向上追溯到非等效组合。"""
        src = self.profile.combo_sources[i] if i < len(self.profile.combo_sources) else None
        while src is not None and src < len(self.profile.combos) and src != i:
            i = src
            src = self.profile.combo_sources[i] if i < len(self.profile.combo_sources) else None
        return i

    def _equiv_indices(self, root: int) -> List[int]:
        """源组合 root 下的等效组合索引（排除自身）。"""
        return [j for j in range(len(self.profile.combos))
                if j != root and self._combo_root(j) == root]

    def _current_cond_snapshot(self) -> dict:
        """当前下拉条件的快照（等级/阶段/操作类型/回合条件）。"""
        return {"lv": self.lv_var.get(), "phase": self.phase_var.get(),
                "op": self.op_var.get(), "round": self.round_var.get()}

    def _bind_cond_if_missing(self, idx: int):
        """组合尚无绑定条件时，绑定当前下拉条件（首次新建/编辑/录制时记录）。"""
        while len(self.profile.combo_conds) <= idx:
            self.profile.combo_conds.append(None)
        if not self.profile.combo_conds[idx]:
            self.profile.combo_conds[idx] = self._current_cond_snapshot()

    def _combo_cond_matches(self, idx: int) -> bool:
        """当前下拉条件是否匹配组合记录的条件；未记录条件的组合始终显示。
        等效组合跟随其源组合（源隐藏则等效隐藏）。
        例外：选择具体回合条件（第一回合先手/后手）时，未记录回合条件的组合不显示，
        以保证切换回合下拉时组合区能区分。"""
        if idx < len(self.profile.combo_sources) \
                and self.profile.combo_sources[idx] is not None:
            idx = self._combo_root(idx)
        cond = self.profile.combo_conds[idx] \
            if idx < len(self.profile.combo_conds) else None
        if not cond:
            return True
        cur = self._current_cond_snapshot()
        if cur["lv"] != "0":
            cur.pop("round", None)   # 非 0 级不比较回合条件
        for k, v in cur.items():
            cv = cond.get(k)
            if cv is None:
                # 组合未记录该维度条件：默认不筛，但具体回合条件除外
                if k == "round" and v != "其他回合":
                    return False
                continue
            if cv != v:
                return False
        return True

    def _render_combo_area(self):
        """组合区：下拉只列非等效组合；所有组合框一次渲染（原组合+等效依次排列），
        切换组合只更新高亮/操作栏/滚动位置（零重建，无闪动），并自动恢复该组合记录时的下拉条件。"""
        bar = tk.Frame(self.cards_frame, bg="#1d212b")
        bar.pack(fill="x", pady=(2, 4))
        self._combo_bar = bar
        tk.Button(bar, text="＋ 新建组合", command=self._combo_new, bg="#39415a",
                  fg="#e8e8ea", bd=0, padx=8, pady=3).pack(side="left", padx=4)
        if not self.profile.combos:
            tk.Label(self.cards_frame, text="← 从左侧拖入卡牌组建固定组合（如 卡A + 卡B + 任意）",
                     bg="#1d212b", fg="#5a6072", font=("Microsoft YaHei", max(SZ(11), 7))).pack(pady=24)
            return
        if self._cur_combo is None or self._cur_combo >= len(self.profile.combos):
            self._cur_combo = 0
        # ---- 按当前下拉条件筛选可见组合（条件不符的不显示） ----
        visible = [i for i in range(len(self.profile.combos))
                   if self._combo_cond_matches(i)]
        if self._cur_combo not in visible:
            self._cur_combo = visible[0] if visible else 0
        # ---- 下拉栏：只列可见的非等效组合 ----
        self._combo_label_map = {}
        labels = []
        for i in visible:
            if i < len(self.profile.combo_sources) \
                    and self.profile.combo_sources[i] is not None:
                continue   # 等效组合不进下拉栏
            lab = self._combo_label(i)
            self._combo_label_map[lab] = i
            labels.append(lab)
        self.combo_var = tk.StringVar(value="")
        if labels:
            lab = self._combo_label(self._combo_root(self._cur_combo))
            if lab in self._combo_label_map:
                self.combo_var.set(lab)
            else:
                self.combo_var.set(labels[0])
        if not visible or not labels:
            self._combo_box_data = {}
            tk.Label(self.cards_frame, text="当前条件下没有组合（切换下拉条件查看其他组合）",
                     bg="#1d212b", fg="#5a6072", font=("Microsoft YaHei", max(SZ(11), 7))).pack(pady=24)
            return
        tk.Label(bar, text="组合:", bg="#1d212b", fg="#e8c35a",
                 font=("Microsoft YaHei", max(SZ(11), 7), "bold")).pack(side="left", padx=(10, 2))
        _style_optionmenu(tk.OptionMenu(bar, self.combo_var, *labels,
                         command=lambda _v: self._on_combo_pick())).pack(side="left", padx=2)
        tk.Button(bar, text="删除当前组合", command=self._combo_del_cur, bg="#7a3b3b",
                  fg="#e8e8ea", bd=0, padx=8, pady=3).pack(side="left", padx=6)
        # ---- 操作栏（固定占位，切换只重建其内容） ----
        self._ops_bar = tk.Frame(self.cards_frame, bg="#1d212b")
        self._ops_bar.pack(fill="x", pady=(0, 4))
        # ---- 滚动区：所有组合框纵向排列 ----
        vsb = tk.Scrollbar(self.cards_frame, orient="vertical")
        vsb.pack(side="right", fill="y")
        canvas = tk.Canvas(self.cards_frame, bg="#1d212b", highlightthickness=0)
        canvas.pack(side="left", fill="both", expand=True)
        vsb.configure(command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        inner = tk.Frame(canvas, bg="#1d212b")
        canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        self._combo_canvas = canvas
        self._combo_inner = inner
        self._render_all_boxes()
        self._rebuild_ops_bar()
        self._refresh_selection()
        self._scroll_to_box(self._cur_combo)

    def _render_all_boxes(self):
        """一次渲染当前条件下可见的组合框：非等效组合 + 其等效组合（依次排列）。"""
        inner = self._combo_inner
        for w in list(inner.winfo_children()):
            w.destroy()
        self._combo_box_data = {}
        shown = 0
        for i in range(len(self.profile.combos)):
            if i < len(self.profile.combo_sources) \
                    and self.profile.combo_sources[i] is not None:
                continue   # 等效框紧随源组合之后渲染
            if not self._combo_cond_matches(i):
                continue   # 条件不符：不显示
            self._render_combo_box_in(inner, i, is_equiv=False)
            shown += 1
            for j in self._equiv_indices(i):
                self._render_combo_box_in(inner, j, is_equiv=True)
        if not shown:
            tk.Label(inner, text="当前条件下没有组合（切换下拉条件查看其他组合）",
                     bg="#1d212b", fg="#5a6072", font=("Microsoft YaHei", max(SZ(11), 7))).pack(pady=24)
        tk.Label(inner,
                 text="点击组合框选中（金色高亮）；从左侧拖入卡图加入当前组合，右键移除卡牌；"
                      "等效组合不可录制/再建等效，可 AI 复现",
                 bg="#1d212b", fg="#5a6072", font=("Microsoft YaHei", max(SZ(8), 6))).pack(anchor="w", padx=6, pady=(4, 0))
        inner.update_idletasks()
        self._combo_canvas.configure(scrollregion=self._combo_canvas.bbox("all"))

    def _render_combo_box_in(self, parent, idx: int, is_equiv: bool):
        """组合框（原组合与等效组合同款样式）：标题 + 卡牌；点击选中，右键移除卡。"""
        combo = self.profile.combos[idx]
        bg = "#2d3342"
        if is_equiv:
            src = self.profile.combo_sources[idx] \
                if idx < len(self.profile.combo_sources) else None
            title = f"等效组合 {self._combo_num(idx)}（基于组合 {self._combo_num(src)}）"
        else:
            n_ops = len(self.profile.combo_ops[idx]) \
                if idx < len(self.profile.combo_ops) else 0
            title = f"组合 {self._combo_num(idx)}（{'已录制 '+str(n_ops)+' 步' if n_ops else '未录制'}）"
        box = tk.Frame(parent, bg=bg, bd=1, relief="groove", highlightthickness=2,
                       highlightbackground="#39415a", cursor="hand2")
        box.pack(fill="x", padx=4, pady=3)
        t_lbl = tk.Label(box, text=title, bg=bg, fg="#e8c35a",
                         font=("Microsoft YaHei", max(SZ(11), 7), "bold"))
        t_lbl.pack(anchor="w", padx=8, pady=(6, 2))
        row = tk.Frame(box, bg=bg)
        row.pack(anchor="w", padx=8, pady=(0, 6))
        items = []
        for nm in combo:
            cid = self._cid_of_name(nm)
            cell = tk.Frame(row, bg=bg, bd=1, relief="groove", padx=2, pady=2)
            cell.pack(side="left", padx=3)
            if cid:
                ph = self.app._photo(cid, 66)
                if ph:
                    lbl = tk.Label(cell, image=ph, bg=bg)
                    cell.image = ph
                    self._photo_refs.append(ph)
                    self.app._keep(ph)
                else:
                    lbl = tk.Label(cell, text=nm[:5], bg=bg, fg="#e8e8ea",
                                   font=("Microsoft YaHei", max(SZ(7), 6)))
            else:
                lbl = tk.Label(cell, text=nm[:5], bg=bg, fg="#e8e8ea",
                               font=("Microsoft YaHei", max(SZ(7), 6)))
            lbl.pack()
            nm_lbl = tk.Label(cell, text=nm[:8], bg=bg, fg="#9aa0ad",
                              font=("Microsoft YaHei", max(SZ(7), 6)))
            nm_lbl.pack()
            for w in (cell, lbl, nm_lbl):
                w.bind("<Button-1>", lambda _e, i=idx: self._combo_pick_box(i))
                w.bind("<Button-3>", lambda _e, i=idx, n=nm: self._combo_remove_card(n, i))
            items += [cell, lbl, nm_lbl]
        if not combo:
            e_lbl = tk.Label(row, text="（空组合，从左侧拖入卡牌）", bg=bg, fg="#9aa0ad",
                             font=("Microsoft YaHei", max(SZ(8), 6)))
            e_lbl.pack(side="left", padx=6)
            items.append(e_lbl)
        add_lbl = tk.Label(row, text="+ 任意", bg=bg, fg="#e8c35a",
                           font=("Microsoft YaHei", max(SZ(11), 7), "bold"))
        add_lbl.pack(side="left", padx=6)
        items.append(add_lbl)
        for w in (box, t_lbl, row) + tuple(items):
            w.bind("<Button-1>", lambda _e, i=idx: self._combo_pick_box(i))
        self._combo_box_data[idx] = {"box": box, "title": t_lbl, "add": add_lbl,
                                     "items": items}

    def _apply_box_style(self, idx: int, sel: bool):
        """按选中状态设置组合框配色（选中金色 / 未选中暗色）。"""
        d = self._combo_box_data.get(idx)
        if not d:
            return
        bg = "#e8c35a" if sel else "#2d3342"
        try:
            d["box"].configure(bg=bg, highlightbackground="#e8c35a" if sel else "#39415a")
            d["title"].configure(bg=bg, fg="#1a1d24" if sel else "#e8c35a")
            d["add"].configure(bg=bg, fg="#1a1d24" if sel else "#e8c35a")
            for w in d["items"]:
                try:
                    w.configure(bg=bg)
                    if isinstance(w, tk.Label):
                        w.configure(fg="#1a1d24" if sel else "#9aa0ad")
                except Exception:
                    pass
        except Exception:
            pass

    def _refresh_selection(self):
        """统一应用所有组合框的高亮状态。"""
        for idx in list(self._combo_box_data):
            self._apply_box_style(idx, idx == self._cur_combo)

    def _rebuild_ops_bar(self):
        """重建当前选中组合的操作栏（等效/录制/复现；等效组合不可录制/再建等效）。"""
        bar = getattr(self, "_ops_bar", None)
        if bar is None:
            return
        for w in list(bar.winfo_children()):
            w.destroy()
        cur_src = self.profile.combo_sources[self._cur_combo] \
            if self._cur_combo < len(self.profile.combo_sources) else None
        if cur_src is None:
            tk.Button(bar, text="⇄ 新建等效组合", command=self._combo_new_equiv, bg="#4a5a7a",
                      fg="#e8e8ea", bd=0, padx=8, pady=3).pack(side="left", padx=4)
            tk.Button(bar, text="▶ 录制操作", command=self._start_recording,
                      bg="#4a7a4a", fg="#e8e8ea", bd=0, padx=8, pady=3).pack(side="left", padx=4)
        else:
            tk.Label(bar, text="等效组合：不可录制、不可再建等效（可替换卡牌或删除）",
                     bg="#1d212b", fg="#8a94a8", font=("Microsoft YaHei", max(SZ(8), 6))).pack(side="left", padx=4)
        ops = []
        try:
            ops = self.profile.materialize_ops(self._cur_combo, self.cards)
        except Exception:
            pass
        if ops:
            tk.Button(bar, text="🤖 AI 复现", command=self._start_replay,
                      bg="#7a4a8a", fg="#e8e8ea", bd=0, padx=8, pady=3).pack(side="left", padx=4)

    def _scroll_to_box(self, idx: int):
        """滚动到指定组合框（组合多时自动定位）。"""
        d = self._combo_box_data.get(idx)
        if not d:
            return
        try:
            y = d["box"].winfo_y()
            total = self._combo_canvas.bbox("all")[3]
            view_h = self._combo_canvas.winfo_height()
            if total > view_h:
                frac = max(0.0, min(1.0, y / max(total - view_h, 1)))
                self._combo_canvas.yview_moveto(frac)
        except Exception:
            pass

    def _apply_combo_conds(self, idx: int):
        """恢复组合记录时的下拉条件（等级/阶段/操作类型）。"""
        cond = self.profile.combo_conds[idx] \
            if idx < len(self.profile.combo_conds) else None
        if not cond:
            return
        try:
            self.lv_var.set(str(cond.get("lv", "0")))
            self._set_round_visible(self.lv_var.get() == "0")
            self.round_var.set(cond.get("round", "其他回合"))
            self.phase_var.set(cond.get("phase", "整级通用"))
            self._refresh_opts()
            op = cond.get("op", "")
            opts = [o[0] for o in self._PHASE_OPTS.get(
                self._PHASE_KEY.get(self.phase_var.get(), "any"), [("通用", "keep")])]
            self.op_var.set(op if op in opts else (opts[0] if opts else "通用"))
        except Exception:
            pass

    def _set_selection(self, idx: int):
        """切换选中组合：恢复下拉条件、更新高亮与操作栏、滚动定位（不重建组合框，无闪动）。"""
        if not (0 <= idx < len(self.profile.combos)):
            return
        self._cur_combo = idx
        if self._combo_label_map:
            self.combo_var.set(self._combo_label(self._combo_root(idx)))
        self._apply_combo_conds(idx)
        self._rebuild_ops_bar()
        self._refresh_selection()
        self._scroll_to_box(idx)

    def _combo_pick_box(self, idx: int):
        """点击组合框选中（原组合或等效组合统一处理）。"""
        self._set_selection(idx)

    def _on_combo_pick(self):
        """下拉切换组合：同样走轻量切换（不重建组合框）。"""
        lab = self.combo_var.get()
        i = self._combo_label_map.get(lab)
        if i is None:
            return
        self._set_selection(i)

    def _cid_of_name(self, nm: str) -> Optional[str]:
        for cid, card in self.cards.items():
            if getattr(card, "name", "") == nm:
                return cid
        return None

    def _combo_new(self):
        self.profile.combos.append([])
        self.profile.combo_sources.append(None)
        self.profile.combo_ops.append([])
        self.profile.combo_conds.append(self._current_cond_snapshot())
        self.profile.combo_nums.append(self._next_combo_num())
        self._cur_combo = len(self.profile.combos) - 1
        self._refresh_strategy_view()

    def _combo_new_equiv(self):
        """新建等效组合：复制当前组合的卡牌，复用其录制逻辑（操作按位置替换）。
        等效组合不能作为模板再建等效。"""
        if self._cur_combo is None or not self.profile.combos:
            return
        src_of = self.profile.combo_sources[self._cur_combo] \
            if self._cur_combo < len(self.profile.combo_sources) else None
        if src_of is not None:
            self._status.configure(text="等效组合不能再新建等效组合")
            return
        tpl = self._cur_combo
        self.profile.combos.append(list(self.profile.combos[tpl]))
        self.profile.combo_sources.append(tpl)
        self.profile.combo_ops.append([])
        self.profile.combo_conds.append(None)
        self.profile.combo_nums.append(self._next_combo_num())
        self._cur_combo = len(self.profile.combos) - 1
        self._status.configure(
            text=f"已创建等效组合 {self._combo_num(self._cur_combo)}"
                 f"（复用组合 {self._combo_num(tpl)} 的录制逻辑）"
                 f"：右键移除卡牌，再从左侧拖入等效卡（如 A1/B1/C1），保存时自动替换操作中的卡")
        self._refresh_strategy_view()

    def _combo_del_cur(self):
        if self.profile.combos and self._cur_combo is not None \
                and 0 <= self._cur_combo < len(self.profile.combos):
            del self.profile.combos[self._cur_combo]
            if self._cur_combo < len(self.profile.combo_sources):
                del self.profile.combo_sources[self._cur_combo]
            if self._cur_combo < len(self.profile.combo_ops):
                del self.profile.combo_ops[self._cur_combo]
            if self._cur_combo < len(self.profile.combo_conds):
                del self.profile.combo_conds[self._cur_combo]
            if self._cur_combo < len(self.profile.combo_nums):
                del self.profile.combo_nums[self._cur_combo]
            # 等效来源修正：直接依赖被删组合的等效 -> 独立（不再等效）；
            # 位于被删组合之后的来源索引前移
            for i, s in enumerate(self.profile.combo_sources):
                if s is None:
                    continue
                if s == self._cur_combo:
                    self.profile.combo_sources[i] = None
                elif s > self._cur_combo:
                    self.profile.combo_sources[i] = s - 1
            self._cur_combo = 0 if self.profile.combos else None
        self._refresh_strategy_view()

    def _combo_add_card(self, cid: str):
        if not self.profile.combos:
            self.profile.combos.append([])
            self.profile.combo_sources.append(None)
            self.profile.combo_ops.append([])
            self.profile.combo_conds.append(None)
            self.profile.combo_nums.append(self._next_combo_num())
            self._cur_combo = 0
        card = self.cards.get(cid)
        if card is None:
            return
        combo = self.profile.combos[self._cur_combo]
        if card.name not in combo:
            combo.append(card.name)
            self._bind_cond_if_missing(self._cur_combo)

    def _combo_remove_card(self, nm: str, idx: Optional[int] = None):
        """从指定组合移除卡牌（右键哪个框移除哪个框的卡，并选中该框）。"""
        if idx is None:
            idx = self._cur_combo
        if self.profile.combos and idx is not None and 0 <= idx < len(self.profile.combos):
            combo = self.profile.combos[idx]
            if nm in combo:
                combo.remove(nm)
                self._bind_cond_if_missing(idx)
            if idx != self._cur_combo:
                self._cur_combo = idx
        self._refresh_strategy_view()

    def _start_recording(self):
        """录制当前组合的操作：打开对局界面，玩家操作完毕后记录操作顺序。
        等效组合不可录制。"""
        if self._recorder is None:
            self._status.configure(text="录制不可用（未接入对局启动）")
            return
        if self._cur_combo is None or not self.profile.combos:
            self._status.configure(text="请先新建组合并拖入卡牌")
            return
        src_of = self.profile.combo_sources[self._cur_combo] \
            if self._cur_combo < len(self.profile.combo_sources) else None
        if src_of is not None:
            self._status.configure(text="等效组合不可录制（复用原组合的录制逻辑）")
            return
        self._recorder(self, self._cur_combo)

    def _start_replay(self):
        """AI 复现当前组合的操作（按录制序列慢速执行）。"""
        if self._replayer is None:
            self._status.configure(text="复现不可用（未接入对局启动）")
            return
        if self._cur_combo is None or not self.profile.combos:
            return
        self._replayer(self, self._cur_combo)

    # ------------------------------------------------------------------ executable params
    def _cur_param_scope(self):
        """当前编辑维度对应的可执行参数作用域（None = 该维度没有参数）。"""
        tk = self._cur_strategy_text_key()
        if tk is None:
            return None
        from .ai_params import scope_of_section
        kind, idx = tk          # ("level","2") / ("phase","main") / ("battle","_order")
        return scope_of_section("%s %s" % (kind, str(idx).lstrip("_")))

    def _render_params_area(self):
        """把当前作用域已设置的可执行参数渲染到编辑框。"""
        from .ai_params import params_for_scope, SC_LABELS
        w = getattr(self, "params_text", None)
        if w is None:
            return
        w.configure(state="normal")
        w.delete("1.0", "end")
        sc = self._cur_param_scope()
        self._params_scope = sc      # 记录本次渲染的作用域，供切走时写回
        if sc is None:
            w.insert("1.0", "（当前维度没有可执行参数）")
            w.configure(fg="#5a6070")
            if hasattr(self, "params_hint"):
                self.params_hint.configure(text="")
            return
        w.configure(fg="#9fe8bb")
        cur = self.profile.params.raw(sc)
        lines = []
        for name in params_for_scope(sc):
            if name in cur:
                v = cur[name]
                lines.append("%s = %s" % (name, int(v) if float(v) == int(v) else v))
        w.insert("1.0", "\n".join(lines))
        if hasattr(self, "params_hint"):
            self.params_hint.configure(
                text="作用域 %s｜可写：%s"
                     % (SC_LABELS.get(sc, sc), "、".join(params_for_scope(sc))))

    def _sync_params_text(self):
        """把参数编辑框写回 profile（切换维度/保存前调用）。"""
        from .ai_params import PARAMS
        w = getattr(self, "params_text", None)
        if w is None:
            return
        # 用「渲染时」的作用域写回，而不是重新计算——切换维度时 combo/下拉变量
        # 已经变了，重新计算会把旧维度的内容写进新维度。
        sc = getattr(self, "_params_scope", None)
        if sc is None:
            return
        self.profile.params.data.pop(sc, None)
        bad = []
        for ln in w.get("1.0", "end").splitlines():
            ln = ln.strip()
            if not ln or ln.startswith("#") or "=" not in ln:
                continue
            name, _, val = ln.partition("=")
            name, val = name.strip(), val.strip()
            p = PARAMS.get(name)
            if p is None or not p.allows(sc):
                bad.append(name)
                continue
            try:
                fv = float(val)
            except Exception:
                bad.append("%s（非数值）" % name)
                continue
            self.profile.params.set(sc, name, fv)
        if bad and hasattr(self, "_status"):
            self._status.configure(text="已忽略无效参数：%s" % "、".join(bad[:4]))

    # ------------------------------------------------------------------ text area
    def _render_text_area(self):
        try:
            self._render_params_area()
        except Exception:
            pass
        tk_ = self.strategy_text
        tk_.configure(state="normal")   # disabled 状态下 delete/insert 无效
        tk_.delete("1.0", "end")
        k = self._cur_key()
        if k == "combo":
            tk_.insert("1.0", "固定 Combo：组合角色在场时 AI 必开对应潮。\n"
                              "从左侧拖入卡牌组建组合（显示 卡A+卡B+任意），可建多个组合；\n"
                              "点「录制操作」打开对局演示并记录操作顺序，AI 可复现。")
            tk_.configure(state="disabled")
            return
        if k == "opclock":
            # 推牌（时计放置）策略文本
            tk_.insert("1.0", self.profile.clock_strategy)
            return
        if k is None:
            return
        kt = self._cur_strategy_text_key()
        val = ""
        if kt:
            kind, idx = kt
            val = {"level": self.profile.level_strategy,
                   "phase": self.profile.phase_strategy,
                   "battle": self.profile.battle_strategy}[kind].get(idx, "")
        tk_.insert("1.0", val)

    # ------------------------------------------------------------------ deck / io
    def _load_deck(self):
        self._sync_strategy_text()
        key = self.deck_var.get()
        if key not in self.decks:
            return
        self.deck_key = key
        self.deck_ids = list(self.decks[key])
        self.profile.deck_name = key
        if not self.name_var.get() or self.name_var.get() == "AI-1":
            self.name_var.set(key)
        self._deck_label.configure(text=f"{key}（{len(self.deck_ids)} 张）")
        self._resize_grid()
        self._refresh_card_grid()
        self._status.configure(text=f"已载入卡组：{key}")

    def _save_profile(self):
        from .ai_profile import profile_dir
        self._sync_strategy_text()
        if self._cur_key() == "opclock":
            self.profile.clock_strategy = self.strategy_text.get("1.0", "end").strip()
        # 等效组合：物化操作序列（按位置替换卡牌后写入 combo_ops）
        try:
            for i in range(len(self.profile.combos)):
                if i < len(self.profile.combo_sources) \
                        and self.profile.combo_sources[i] is not None:
                    ops = self.profile.materialize_ops(i, self.cards)
                    while len(self.profile.combo_ops) <= i:
                        self.profile.combo_ops.append([])
                    self.profile.combo_ops[i] = ops
        except Exception:
            pass
        self.profile.name = self.name_var.get().strip() or self.deck_key or "AI-1"
        if not self.profile.deck_name:
            self.profile.deck_name = self.deck_key
        path = self.profile.save()
        self._status.configure(text=f"已保存：{path}")

    def _load_profile(self):
        from .ai_profile import list_profiles, AIProfile
        names = list_profiles()
        if not names:
            self._status.configure(text="无已保存的配置")
            return

        def pick(sel):
            if not sel:
                return
            from . import app_path
            path = app_path("ai_profiles", f"{sel}.txt")
            try:
                prof = AIProfile.load(path)
            except Exception as e:
                self._status.configure(text=f"加载失败：{e}")
                return
            self.profile = prof
            self.name_var.set(prof.name)
            if prof.deck_name and prof.deck_name in self.decks:
                self.deck_var.set(prof.deck_name)
                self._load_deck()
            self._cur_combo = 0 if self.profile.combos else None
            self._refresh_strategy_view()
            # 恢复当前组合记录时的下拉条件（等级/阶段/操作类型）
            if self._cur_combo is not None:
                self._apply_combo_conds(self._cur_combo)
            self._status.configure(text=f"已加载：{sel}")

        top = tk.Toplevel(self.app.root)
        top.title("加载 AI 配置")
        top.configure(bg="#1a1d24")
        self.app._place_centered(top, 360, 360)
        lb = tk.Listbox(top, bg="#2d3342", fg="#e8e8ea", font=("Microsoft YaHei", max(SZ(11), 7)),
                        bd=0, highlightthickness=0)
        lb.pack(fill="both", expand=True, padx=10, pady=10)
        for n in names:
            lb.insert("end", n)

        def ok():
            sel = lb.get("anchor") if lb.curselection() else None
            pick(sel)
            top.destroy()
        tk.Button(top, text="加载", command=ok, bg="#e8c35a", fg="#1a1d24",
                  bd=0, padx=20, pady=6).pack(pady=6)
        lb.bind("<Double-Button-1>", lambda _e: ok())

    def _new_profile(self):
        """新建空白配置：弹窗输入名称，重置当前编辑内容（保留卡组选择）。"""
        top = tk.Toplevel(self.app.root)
        top.title("新建 AI 配置")
        top.configure(bg="#1a1d24")
        self.app._place_centered(top, 340, 150)
        tk.Label(top, text="配置名称：", bg="#1a1d24", fg="#e8c35a",
                 font=("Microsoft YaHei", max(SZ(11), 7))).pack(pady=(18, 4))
        var = tk.StringVar(value="AI-新")
        tk.Entry(top, textvariable=var, bg="#2d3342", fg="#e8e8ea",
                 insertbackground="#e8e8ea", width=24, font=("Microsoft YaHei", max(SZ(11), 7))).pack(pady=4)

        def ok():
            name = var.get().strip() or "AI-新"
            from .ai_profile import AIProfile
            deck = self.deck_key or (list(self.decks.keys())[0] if self.decks else "")
            self.profile = AIProfile(name=name, deck_name=deck)
            self.name_var.set(name)
            self._cur_combo = None
            self._combo_mode = False
            self.combo_btn.configure(bg="#39415a", fg="#e8e8ea", text="固定 Combo 编辑")
            self._refresh_strategy_view()
            self._status.configure(text=f"已新建空白配置：{name}（编辑后请保存）")
            top.destroy()

        tk.Button(top, text="新建", command=ok, bg="#3b7a4a", fg="#e8e8ea",
                  bd=0, padx=20, pady=5).pack(pady=8)
        top.bind("<Return>", lambda _e: ok())

    def _del_profile(self):
        """删除已保存的 AI 配置文件（弹窗选择 + 二次确认）。"""
        from .ai_profile import list_profiles
        names = list_profiles()
        if not names:
            self._status.configure(text="无已保存的配置")
            return

        top = tk.Toplevel(self.app.root)
        top.title("删除 AI 配置")
        top.configure(bg="#1a1d24")
        self.app._place_centered(top, 360, 360)
        lb = tk.Listbox(top, bg="#2d3342", fg="#e8e8ea", font=("Microsoft YaHei", max(SZ(11), 7)),
                        bd=0, highlightthickness=0)
        lb.pack(fill="both", expand=True, padx=10, pady=10)
        for n in names:
            lb.insert("end", n)

        def do_del():
            sel = lb.get("anchor") if lb.curselection() else None
            if not sel:
                return
            from tkinter import messagebox
            if not messagebox.askyesno("确认删除",
                                       f"确定删除配置「{sel}」吗？\n该操作不可恢复。",
                                       parent=top):
                return
            from . import app_path
            path = app_path("ai_profiles", f"{sel}.txt")
            try:
                os.remove(path)
            except Exception as e:
                self._status.configure(text=f"删除失败：{e}")
                return
            self._status.configure(text=f"已删除配置：{sel}")
            top.destroy()

        tk.Button(top, text="🗑 删除", command=do_del, bg="#7a3b3b", fg="#e8e8ea",
                  bd=0, padx=20, pady=6).pack(pady=6)
        lb.bind("<Double-Button-1>", lambda _e: do_del())

    def _close(self):
        # 解绑窗口级 <Configure> 回调：编辑器关闭后窗口调整/全屏切换不再触发
        if getattr(self, "_cfg_bind", None):
            try:
                self.app.root.unbind("<Configure>", self._cfg_bind)
            except Exception:
                pass
        if self.on_close:
            self.on_close()
