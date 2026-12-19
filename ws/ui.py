# -*- coding: utf-8 -*-
"""Human terminal controller for Weiss Schwarz."""
from __future__ import annotations
from typing import List, Optional, Tuple

from .game import Game, PlayerState, CardInstance, ALL_STAGE, CENTER_STAGE, BACK_STAGE
from .card import TYPE_CHARACTER, TYPE_EVENT, TYPE_CLIMAX
from .abilities import (act_abilities_of, play_event_ability, use_act_ability, trigger_auto,
                        refresh_continuous)
from .effects import EffectContext


def _pos_of(player: PlayerState, ci: CardInstance) -> int:
    for p, c in player.stage.items():
        if c is ci:
            return p
    return -1


def _zone_label(c: CardInstance) -> str:
    if c.card.is_character:
        return f"角色 L{c.card.level} C{c.card.cost} P{c.card.power}"
    if c.card.is_event:
        return f"事件 L{c.card.level} C{c.card.cost}"
    return "高潮"


class HumanController:
    def __init__(self, game: Game, player: PlayerState):
        self.game = game
        self.player = player
        self.is_human = True

    # ------------------------------------------------------------------ display
    def show_state(self):
        g = self.game
        p = self.player
        opp = g.other(p)
        print()
        print("=" * 64)
        print(f"你：{p.name}  等级{p.level_number}  时钟{len(p.clock)}  费用{len(p.stock)}  "
              f"手牌{len(p.hand)}  牌库{len(p.deck)}  等待室{len(p.waiting_room)}")
        if p.level:
            print("  等级区: " + ", ".join(f"{c.card.name}({c.card.color})" for c in p.level))
        if p.climax_area:
            print("  我方高潮区: " + ", ".join(f"{c.card.name}" for c in p.climax_area))
        print(f"对手：{opp.name}  等级{opp.level_number}  时钟{len(opp.clock)}  费用{len(opp.stock)}  "
              f"手牌{len(opp.hand)}  牌库{len(opp.deck)}  等待室{len(opp.waiting_room)}")
        if opp.climax_area:
            print("  对方高潮区: " + ", ".join(f"{c.card.name}" for c in opp.climax_area))
        self._show_stage(opp, "对方")
        self._show_stage(p, "我方")
        print("=" * 64)

    def _show_stage(self, player: PlayerState, tag: str):
        def cell(pos):
            ci = player.stage[pos]
            if ci is None:
                return " [   空位   ] "
            mark = {"stand": "竖", "rest": "横", "reverse": "倒"}[ci.state]
            return f"[{ci.card.name[:6]:<6} {ci.power:>5}魂{ci.soul} {mark}]"
        print(f"{tag}前排: " + " ".join(cell(pos) for pos in CENTER_STAGE))
        print(f"{tag}后排: " + " ".join(cell(pos) for pos in BACK_STAGE))

    def show_hand(self):
        print("手牌：")
        for i, ci in enumerate(self.player.hand):
            c = ci.card
            extra = ""
            if c.is_character:
                extra = f" L{c.level} 费{c.cost} 攻{c.power} 魂{c.soul}"
                if c.traits:
                    extra += " 《" + "/".join(c.traits) + "》"
            elif c.is_event:
                extra = f" L{c.level} 费{c.cost}"
            elif c.is_climax:
                extra = " 高潮"
            print(f"  [{i}] {c.name} ({c.card_id}){extra}")

    # ------------------------------------------------------------------ input helpers
    def _input(self, prompt: str) -> str:
        try:
            return input(prompt).strip()
        except EOFError:
            raise SystemExit(0)
        except KeyboardInterrupt:
            raise SystemExit(0)

    def _ask_int(self, prompt: str, lo: int, hi: int, default: int = -1) -> int:
        while True:
            s = self._input(prompt)
            if s == "" and default >= 0:
                return default
            if s.isdigit():
                v = int(s)
                if lo <= v <= hi:
                    return v
            if s.lower() in ("q", "quit"):
                return -2
            print(f"请输入 {lo}-{hi} 的数字")

    # ------------------------------------------------------------------ controller protocol
    def choose_cards(self, ctx: EffectContext, cards: List[CardInstance], nmin: int, nmax: int, prompt: str) -> List[CardInstance]:
        if not cards:
            return []
        print(f"\n{prompt}")
        for i, c in enumerate(cards):
            print(f"  [{i}] {c.card.name} {_zone_label(c)}")
        chosen = []
        while len(chosen) < nmax:
            remaining = nmax - len(chosen)
            need_min = max(0, nmin - len(chosen))
            s = self._input(f"选择（最多 {remaining} 张，直接回车停止）: ")
            if s == "":
                break
            if s.lower() == "all":
                chosen = list(cards[:nmax])
                break
            if s.isdigit():
                idx = int(s)
                if 0 <= idx < len(cards) and cards[idx] not in chosen:
                    chosen.append(cards[idx])
                    continue
            print("无效选择")
        if len(chosen) < nmin:
            # must pick min: take first nmin
            for c in cards:
                if len(chosen) >= nmin:
                    break
                if c not in chosen:
                    chosen.append(c)
        return chosen

    def ask_yes_no(self, ctx: EffectContext, prompt: str) -> bool:
        while True:
            s = self._input(f"{prompt} (y/n): ").lower()
            if s in ("y", "yes"):
                return True
            if s in ("n", "no"):
                return False

    def choose_option(self, ctx: EffectContext, prompt: str, options: List[str]) -> int:
        print(prompt)
        for i, o in enumerate(options):
            print(f"  [{i}] {o}")
        return self._ask_int("选择: ", 0, len(options) - 1, 0)

    def choose_level_up_card(self, bottom7: List[CardInstance]) -> CardInstance:
        print("\n升级！从时钟底部 7 张中选择 1 张进入等级区（颜色将决定你的主色）：")
        for i, c in enumerate(bottom7):
            print(f"  [{i}] {c.card.name} ({c.card.color})")
        idx = self._ask_int("选择: ", 0, len(bottom7) - 1, 0)
        return bottom7[idx] if idx >= 0 else bottom7[0]

    def decide_mulligan(self, game: Game, player: PlayerState) -> List[CardInstance]:
        print("\n== 置换阶段 ==")
        self.show_hand()
        s = self._input("要换掉哪些手牌？（输入编号，空格分隔；回车跳过）: ")
        if not s.strip():
            return []
        idxs = [int(x) for x in s.split() if x.isdigit()]
        return [player.hand[i] for i in idxs if 0 <= i < len(player.hand)]

    def decide_clock(self, game: Game, player: PlayerState) -> bool:
        if len(player.clock) >= 6:
            print("（时钟区已 6 张，不再时钟以免升级）")
            return False
        return self.ask_yes_no(EffectContext(game, player, None, self), "时钟阶段：要放 1 张手牌进时钟并抽 2 张吗？")

    def choose_clock_card(self, game: Game, player: PlayerState) -> Optional[CardInstance]:
        self.show_hand()
        idx = self._ask_int("选择放入时钟的手牌: ", 0, len(player.hand) - 1, 0)
        return player.hand[idx] if 0 <= idx < len(player.hand) else None

    def decide_encore(self, game: Game, player: PlayerState, ci: CardInstance) -> bool:
        return self.ask_yes_no(EffectContext(game, player, None, self),
                               f"再演 {ci.card.name}？（付 3 费放回场上）")

    def notify(self, ctx, title: str, message: str):
        """退場理由などの説明通知（コンソール表示）。"""
        try:
            print(f"[通知] {title}: {message}")
        except Exception:
            pass

    # ------------------------------------------------------------------ main phase
    def do_main_phase(self, game: Game, player: PlayerState):
        self.game = game
        self.player = player
        while not game.game_over():
            self.show_state()
            self.show_hand()
            print("\n主要阶段菜单：")
            print("  1. 出角色    2. 出事件    3. 使用角色能力    4. 移动角色    5. 结束主阶段")
            s = self._input("选择: ")
            if s == "1":
                self._play_character()
            elif s == "2":
                self._play_event()
            elif s == "3":
                self._use_act()
            elif s == "4":
                self._move_char()
            elif s in ("5", "q", ""):
                break
            else:
                print("无效选择")

    def _play_character(self):
        p = self.player
        playable = []
        for i, ci in enumerate(p.hand):
            if ci.card.is_character:
                legal = p.can_play_card(ci) and len(p.stock) >= ci.card.cost
                playable.append((i, ci, legal))
        if not playable:
            print("（没有可出的角色）")
            return
        print("可出的角色：")
        for i, ci, legal in playable:
            c = ci.card
            mark = "" if legal else "（不满足条件）"
            print(f"  [{i}] {c.name} L{c.level} 费{c.cost} 攻{c.power} {mark}")
        idx = self._ask_int("选择手牌编号（-1 取消）: ", 0, len(p.hand) - 1)
        if idx < 0:
            return
        ci = p.hand[idx]
        if not ci.card.is_character:
            print("这不是角色")
            return
        if not p.can_play_card(ci):
            print("等级/颜色条件不满足")
            return
        # choose position
        print("选择位置：")
        pos_names = {0: "前左", 1: "前中", 2: "前右", 3: "后左", 4: "后右"}
        for pos in ALL_STAGE:
            occ = p.stage[pos]
            occ_txt = f"（{occ.card.name}）" if occ else "空"
            print(f"  [{pos}] {pos_names[pos]} {occ_txt}")
        pos = self._ask_int("选择位置: ", 0, 4)
        if pos < 0:
            return
        if self.game.play_character(p, ci, pos):
            trigger_auto(self.game, p, "OnPlay", source=ci, controller=self)
            # 手札から限定登场（手札か控室か…双源句的手牌打出源；与 OnPlay 分开，
            # 效果放台不误触发——主 UI 走 abilities.fire_cover_and_play 已补）
            trigger_auto(self.game, p, "OnPlayHand", source=ci, controller=self)
            # other stage characters react to a card played from hand
            # (477 アイマス：他のあなたの…が手札から舞台に置かれた時 → 其キャラ=刚放置的卡)
            trigger_auto(self.game, p, "OnOtherPlayedNormally", source=ci,
                         extra={"target": ci}, controller=self)
            # [JP476] `OS12/R12-066`／`-066S`：「**相手の**キャラが手札から舞台に置かれた時」
            #   —— 与上一行**对偶**：把同一事件广播给**对手**玩家（`OnOpponentPlayedNormally`）。
            #   （`abilities._collect_pending` 的「己方全员响应」名单同批加入该键；
            #     `source` 仍是**刚登场的卡**。）
            trigger_auto(self.game, self.game.other(p), "OnOpponentPlayedNormally", source=ci,
                         extra={"target": ci}, controller=self)
            refresh_continuous(p)

    def _play_event(self):
        p = self.player
        events = [(i, ci) for i, ci in enumerate(p.hand) if ci.card.is_event]
        if not events:
            print("（没有事件）")
            return
        print("可出的事件：")
        for i, ci in events:
            print(f"  [{i}] {ci.card.name} L{ci.card.level} 费{ci.card.cost}")
        idx = self._ask_int("选择手牌编号（-1 取消）: ", 0, len(p.hand) - 1)
        if idx < 0:
            return
        ci = p.hand[idx]
        if play_event_ability(self.game, p, ci, self):
            pass

    def _use_act(self):
        p = self.player
        options = []
        for ci in p.all_stage_chars():
            for ab in act_abilities_of(ci):
                options.append((ci, ab))
        if not options:
            print("（没有可用的启动能力）")
            return
        print("可用的启动能力：")
        for i, (ci, ab) in enumerate(options):
            print(f"  [{i}] {ci.card.name}: {ab.text or ab.trigger}")
        idx = self._ask_int("选择（-1 取消）: ", 0, len(options) - 1)
        if idx < 0:
            return
        ci, ab = options[idx]
        # find ability index in card
        ab_idx = act_abilities_of(ci).index(ab)
        if use_act_ability(self.game, p, ci, self, ab_idx):
            pass

    def _move_char(self):
        p = self.player
        chars = [(pos, ci) for pos in ALL_STAGE if p.stage[pos] is not None]
        if not chars:
            print("（场上没有角色）")
            return
        print("场上的角色：")
        pos_names = {0: "前左", 1: "前中", 2: "前右", 3: "后左", 4: "后右"}
        for i, (pos, ci) in enumerate(chars):
            print(f"  [{i}] 位置{pos_names[pos]} {ci.card.name}")
        idx = self._ask_int("选择要移动的角色（-1 取消）: ", 0, len(chars) - 1)
        if idx < 0:
            return
        _, ci = chars[idx]
        print("移动到：")
        for pos in ALL_STAGE:
            occ = p.stage[pos]
            occ_txt = f"（{occ.card.name}）" if occ else "空"
            print(f"  [{pos}] {pos_names[pos]} {occ_txt}")
        pos = self._ask_int("选择位置: ", 0, 4)
        if pos < 0:
            return
        if p.stage[pos] is not None:
            other = p.stage[pos]
            p.stage[pos] = ci
            p.stage[_pos_of(p, ci)] = other
        else:
            p.stage[_pos_of(p, ci)] = None
            p.stage[pos] = ci
        print("已移动")

    # ------------------------------------------------------------------ climax phase
    def do_climax_phase(self, game: Game, player: PlayerState):
        self.game = game
        self.player = player
        trigger_auto(game, player, "StartClimaxPhase", controller=self)
        # [JP483] 同事件对**对手**广播：「相手のCXフェイズの始めに」（与 `## JP476` 的
        #   `OnOpponentPlayedNormally` 同一手法）。source 保持 None（阶段事件无主体卡）。
        trigger_auto(game, game.other(player), "StartOpponentClimaxPhase", controller=self)
        climaxes = [(i, ci) for i, ci in enumerate(player.hand)
                    if ci.card.is_climax and player.can_play_card(ci)]
        if not climaxes:
            return
        self.show_state()
        print("高潮阶段（颜色条件不满足的高潮不可放入高潮区）：")
        for i, ci in climaxes:
            print(f"  [{i}] {ci.card.name}")
        idx = self._ask_int("选择要放入高潮区的高潮（-1 跳过）: ", 0, len(player.hand) - 1)
        if idx < 0:
            return
        ci = player.hand[idx]
        if ci.card.is_climax:
            if not player.can_play_card(ci):
                print(f"该高潮卡颜色条件不满足，无法放入高潮区")
                return
            game.move_to(ci, "climaxarea")
            try:
                refresh_continuous(player)
                refresh_continuous(game.other(player))
            except Exception:
                pass
            print(f"放入高潮区：{ci.card.name}")
            trigger_auto(game, player, "OnClimaxPlay", source=ci, controller=self)

    # ------------------------------------------------------------------ attack phase
    def declare_attack(self, game: Game, player: PlayerState) -> Optional[Tuple[CardInstance, str]]:
        self.game = game
        self.player = player
        self.show_state()
        attackers = [(pos, ci) for pos in CENTER_STAGE if player.stage[pos] is not None
                     and player.stage[pos].state == "stand"]
        if not attackers:
            print("（没有可攻击的前排角色）")
            return None
        print("可攻击的角色：")
        pos_names = {0: "前左", 1: "前中", 2: "前右"}
        for i, (pos, ci) in enumerate(attackers):
            facing = game.front_facing(player, pos)
            facing_txt = f"对手: {facing.card.name}({facing.power})" if facing else "正面无对手→直接攻击"
            print(f"  [{i}] {pos_names[pos]} {ci.card.name} 攻{ci.power} 魂{ci.soul} | {facing_txt}")
        idx = self._ask_int("选择攻击者（-1 结束攻击）: ", 0, len(attackers) - 1)
        if idx < 0:
            return None
        pos, ci = attackers[idx]
        facing = game.front_facing(player, pos)
        if facing is None:
            return (ci, "direct")
        s = self._input(f"攻击类型？正面(f)/侧击(s): ").lower()
        if s == "s":
            return (ci, "side")
        return (ci, "frontal")

    def use_counter(self, game: Game, player: PlayerState, attacker: CardInstance, defender: CardInstance):
        self.game = game
        self.player = player
        from .abilities import (_has_special_effect, _card_has_any_special,
                                counter_events_in_hand, play_counter_event, backup_of,
                                _ATT_BACKUP_BLOCK_MARKS)
        if attacker.power <= defender.power:
            return False
        # 助太刀候选（被 CannotUseBackup / attacker 侧阻止标记（含复合名）限制）
        backups = []
        if not _has_special_effect(player, "CannotUseBackup") \
                and not _card_has_any_special(attacker, _ATT_BACKUP_BLOCK_MARKS):
            backups = [(i, c) for i, c in enumerate(player.hand)
                       if backup_of(game, player, c) is not None]
        # カウンター事件候选（事件类受 CannotUseEvents 限制；不受 CannotUseBackup 影响）
        events = [] if _has_special_effect(player, "CannotUseEvents") \
            else counter_events_in_hand(player)
        if not backups and not events:
            return False
        print(f"\n[反击] 对手攻击 {defender.card.name}（攻 {attacker.power} vs {defender.power}）")
        items = [("backup", hidx, c) for hidx, c in backups] \
            + [("event", player.hand.index(c), c) for c in events]
        for i, (kind, hidx, c) in enumerate(items):
            if kind == "backup":
                bx = backup_of(game, player, c)[0]
                print(f"  [{i}] 助太刀 手牌[{hidx}] {c.card.name} +{bx} 力量")
            else:
                print(f"  [{i}] 反击事件 手牌[{hidx}] {c.card.name}（等级{c.card.level} 费{c.card.cost}）")
        s = self._input("使用？（编号/回车跳过）: ")
        if s.isdigit():
            i = int(s)
            if 0 <= i < len(items):
                kind, hidx, c = items[i]
                if kind == "backup":
                    bx = backup_of(game, player, c)[0]
                    if game.pay_stock(player, 0):
                        player.hand.remove(c)
                        player.waiting_room.append(c)
                        defender.power_bonus += bx
                        print(f"使用 {c.card.name}，{defender.card.name} +{bx} 力量")
                        refresh_continuous(player)
                        return True
                else:
                    play_counter_event(game, player, c, self, attacker, defender)
                    return True
        return False
