# -*- coding: utf-8 -*-
"""自对弈批量驱动 + 决策数据集采集（纯标准库）。

用途：
  1. 采集蒸馏数据集：让启发式 AI 自对弈，把每个决策点记录成
     (全局特征, 候选集, 实际选择) 供 tools/train_policy.py 训练打分模型；
  2. A/B 对照评估：任意两种 AI（启发式 / profile / 随机 / 蒸馏模型）对战，
     输出胜率与 95% 置信区间，用于验证「新 AI 是否真的更强」。

用法：
  # 采集数据集（1000 局，8 进程）
  python tools/selfplay.py --matches 1000 --workers 8 --record --out train_data/self_v1

  # 对照评估：蒸馏模型 vs 启发式基线（交替先手消除先手偏差）
  python tools/selfplay.py --matches 400 --a distill:ws/policy_main.json --b ai --balanced-start

  # 最弱基线（验证评估管线分辨力）
  python tools/selfplay.py --matches 200 --a ai --b random --balanced-start

AI 规格（--a/--b）：
  ai                 启发式 AIController
  random             均匀随机合法动作（最弱基线）
  profile:<名>       ai_profiles/<名>.txt 策略配置 + 启发式
  distill:<权重路径>  蒸馏打分模型（ws/ai_distill.py，需先用 train_policy.py 训练）
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import random
import sys
import time
import traceback
from concurrent.futures import ProcessPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from ws.parser import (MacroLibrary, parse_card_data, parse_deck_file,
                       load_all_card_data)
from ws.game import Game, PlayerState, ALL_STAGE
from ws.battle import play_turn
from ws.ai import AIController
from ws.ai_profile import AIProfile, profile_dir
from ws import legal, features

# ---------------------------------------------------------------- 默认数据路径
def _env_data_paths():
    """数据路径：环境变量优先，其次 data_paths.json，再退到仓库相对位置。

    可用环境变量：WS_MACRO_LIB / WS_CSM_DATA / WS_CSM_DECK / WS_FULL_ROOT。
    也可在程序「数据目录…」里配置 en_cards（CardData.txt 所在的 Cards 目录），
    full_root 会自动取其上一级（StreamingAssets）。
    """
    from ws import app_path, load_data_paths
    dp = load_data_paths()
    cards_dir = dp.get("en_cards") or dp.get("cn_cards") or ""
    full_root = (os.environ.get("WS_FULL_ROOT")
                 or (os.path.dirname(cards_dir) if cards_dir else "")
                 or app_path("ws_data"))
    return {
        "macro_lib": os.environ.get("WS_MACRO_LIB") or dp.get("macro_lib") or "",
        "csm_data": os.environ.get("WS_CSM_DATA") or "",
        "csm_deck": os.environ.get("WS_CSM_DECK") or "",
        "full_root": full_root,
    }


_DP = _env_data_paths()
MACRO_LIB = _DP["macro_lib"]
CSM_DATA = _DP["csm_data"]
CSM_DECK = _DP["csm_deck"]
FULL_ROOT = _DP["full_root"]
DEFAULT_DECKS = os.path.join(FULL_ROOT, "DefaultDecks")
MIN_DECK_SIZE = 40

_CTX: Dict[str, Any] = {}


# ---------------------------------------------------------------- 数据加载
def _load_cards(cfg: dict) -> dict:
    """按 cfg["data"] 组装卡池：

      csm  内置 CSM 单系列（127 张，最快）
      full CyberWS 全卡池（31 系列 ~3400 张）
      jp   官网日文卡池（jp_data/.jp_cards.pkl；decks/*.txt 用的就是这些卡号）
      all  full + csm + jp（自定义卡组请用这个）
    """
    lib = MacroLibrary()
    if os.path.isfile(cfg["macro_lib"]):
        lib.load_file(cfg["macro_lib"])
    cards: dict = {}
    mode = cfg.get("data", "csm")
    if mode in ("full", "all"):
        root = os.path.join(cfg["full_root"], "Cards")
        dirs = []
        if os.path.isdir(root):
            for d in sorted(os.listdir(root)):
                p = os.path.join(root, d)
                if not os.path.isdir(p):
                    continue
                if os.path.isfile(os.path.join(p, "CardData.txt")):
                    dirs.append(p)
                    continue
                # 二级：Cards/<系列>/<子系列>/CardData.txt
                # （如 "Girls Frontline Series/SZ11"；GFL 等系列在二级，只扫一级会整系列漏掉）
                for sub in sorted(os.listdir(p)):
                    q = os.path.join(p, sub)
                    if os.path.isfile(os.path.join(q, "CardData.txt")):
                        dirs.append(q)
        if dirs:
            cards.update(load_all_card_data(dirs, lib))
    if mode in ("csm", "full", "all") and os.path.isfile(cfg["csm_data"]):
        try:
            cards.update(parse_card_data(cfg["csm_data"], lib))
        except Exception:
            pass
    if mode in ("jp", "all"):
        try:
            from ws.jp_import import load_jp_cards
            cards.update(load_jp_cards())
        except Exception as e:
            print("[警告] jp 卡池加载失败：%s" % e)
    return cards


def _resolve_deck_path(name: str) -> Optional[str]:
    """卡组名 -> 文件路径：绝对路径 > decks/ > DefaultDecks > 直接文件名。

    注意：ws_client 的卡组表会给名字加来源前缀（【自定义】/【官方库】），
    而磁盘上的文件名没有前缀；两种写法都要试，否则自定义卡组永远找不到。
    """
    if not name:
        return None
    names = [name]
    for pre in ("【自定义·不足】", "【自定义】", "【官方库】"):
        if name.startswith(pre):
            names.append(name[len(pre):])
    roots = (os.path.join(_ROOT, "decks"), DEFAULT_DECKS, _ROOT, "")
    for nm in names:
        for root in roots:
            for cand in ((os.path.join(root, nm), os.path.join(root, nm + ".txt"))
                         if root else (nm, nm + ".txt")):
                if os.path.isfile(cand):
                    return cand
    return None


def _load_deck(cfg: dict, name: str) -> List:
    cards = _CTX["cards"]
    if not name:
        ids = parse_deck_file(cfg["csm_deck"]) if os.path.isfile(cfg["csm_deck"]) else []
    else:
        path = _resolve_deck_path(name)
        if path is None:
            raise FileNotFoundError("找不到卡组：%s" % name)
        ids = parse_deck_file(path)
    deck = [cards[i] for i in ids if i in cards]
    if len(deck) < MIN_DECK_SIZE:
        raise ValueError("卡组可用卡不足（%d/%d）：%s" % (len(deck), MIN_DECK_SIZE, name))
    return deck


_PROFILE_CACHE: dict = {}


def _resolve_profile(spec: str) -> Optional[AIProfile]:
    """'profile:<名>' -> AIProfile 对象（带缓存）。

    为什么要缓存：`AIProfile.load` 内部会做一次卡池级预处理
    （扫全卡找联动高潮名，cProfile 实测 **0.306 秒/次**，占单局 21%）。
    以前每局都重新加载 → 配对检验这种逐局跑几千次的场景被它拖死。
    同一进程内每局拿到的 profile 内容一致，缓存起来是安全的
    （实测单局从 1.17 秒降到 ~0.5 秒）。
    """
    name = spec.split(":", 1)[1].strip()
    if name in _PROFILE_CACHE:
        return _PROFILE_CACHE[name]
    path = name if os.path.isfile(name) else os.path.join(profile_dir(), name)
    if not os.path.isfile(path) and not path.endswith(".txt"):
        path += ".txt"
    if not os.path.isfile(path):
        raise FileNotFoundError("找不到 AI 配置：%s" % name)
    if hasattr(AIProfile, "load"):
        prof = AIProfile.load(path)
    else:
        with open(path, "r", encoding="utf-8") as fp:
            prof = AIProfile.from_txt(fp.read())
    _PROFILE_CACHE[name] = prof
    return prof

# ---------------------------------------------------------------- 控制器
class RandomAI(AIController):
    """最弱基线：在合法动作里均匀随机（用于检验评估管线是否有分辨力）。"""

    def __init__(self, game, player, rng, quit_prob: float = 0.15):
        super().__init__(game, player)
        self.rng = rng
        self.quit_prob = quit_prob

    def _pick_main_action(self):
        try:
            acts = legal.enumerate_main(self.game, self.player)
        except Exception:
            return None
        if not acts:
            return None
        if self.rng.random() < self.quit_prob:
            return None
        a = self.rng.choice(acts)
        return legal.resolve_main(self.game, self.player, a)

    def declare_attack(self, game, player):
        try:
            opts = legal.enumerate_attack(game, player)
        except Exception:
            return None
        if not opts or self.rng.random() < self.quit_prob:
            return None
        o = self.rng.choice(opts)
        ci = player.stage.get(o.pos)
        return (ci, o.atype) if ci is not None else None


class RecordingAI(AIController):
    """启发式 AI + 决策记录（蒸馏数据采集）。

    记录时机：在启发式给出选择之后、真正执行之前，因此记录的是「决策」而非「结果」。
    只记录候选数 >= 2 的决策点（候选唯一时无学习价值）。
    """

    def __init__(self, game, player, sink: List[dict], min_cands: int = 2):
        super().__init__(game, player)
        self.sink = sink
        self.min_cands = int(min_cands)

    # ---- 把启发式返回值反查成候选索引 ----
    @staticmethod
    def _key_of_main(player, act) -> Optional[str]:
        if act is None:
            return "end"
        kind = act[0]
        try:
            if kind == "char":
                _, ci, pos = act
                return "play:%d:%d" % (player.hand.index(ci), pos)
            if kind == "event":
                _, ci = act
                return "event:%d" % player.hand.index(ci)
            if kind == "act":
                _, ci, ab = act
                pos = next((p for p in ALL_STAGE if player.stage.get(p) is ci), -1)
                return "act:%d:%d" % (pos, ab)
            if kind == "move":
                return "move:%d:%d" % (act[1], act[2])
        except Exception:
            return None
        return None

    def _pick_main_action(self):
        try:
            acts = legal.enumerate_main(self.game, self.player)
        except Exception:
            acts = None
        act = super()._pick_main_action()

        if acts is not None and len(acts) >= self.min_cands:
            k = self._key_of_main(self.player, act)
            if k is not None:
                idx = next((i for i, a in enumerate(acts) if a.key == k), -1)
                if idx >= 0:
                    try:
                        rec = features.record_main_decision(
                            self.game, self.player, acts, idx, ai=self,
                            heur_key=k)
                        self.sink.append(rec)
                    except Exception:
                        pass
        return act

    def declare_attack(self, game, player):
        try:
            opts = legal.enumerate_attack(game, player)
        except Exception:
            opts = None
        r = super().declare_attack(game, player)
        if opts is not None and len(opts) >= self.min_cands and r is not None:
            ci, atype = r
            pos = next((p for p in ALL_STAGE if player.stage.get(p) is ci), -1)
            idx = next((i for i, o in enumerate(opts)
                        if o.pos == pos and o.atype == atype), -1)
            if idx >= 0:
                try:
                    rec = features.record_attack_decision(
                        game, player, opts, idx, ai=self, heur_key=opts[idx].key)
                    self.sink.append(rec)
                except Exception:
                    pass
        return r


def _make_controller(spec: str, game, player, rng, sink: Optional[List[dict]],
                     cards: dict, record: bool):
    """按规格字符串构造控制器。"""
    # **模块级开关先归零**：`simulate.*` 那几个（OLD_CLONE / PUBLIC_INFO_ONLY / OLD_DMG /
    # 是模块全局量，同一进程里先跑 B 再跑 A 会串味 ⇒ 镜像配对失效。
    # 这里在**每次构造控制器**时重置，再由下面的 spec 分支按需打开。
    try:
        from ws import simulate as _simr
        _simr.OLD_CLONE = False
        _simr.PUBLIC_INFO_ONLY = False
        _simr.OLD_DMG = False
    except Exception:
        pass
    spec = (spec or "ai").strip()
    if spec == "random":
        return RandomAI(game, player, rng)
    if spec.startswith("profile:") or spec.startswith("ai+"):
        if spec.startswith("profile:"):
            name, _, flags = spec.split(":", 1)[1].strip().partition("+")
        else:
            # ai+<开关>：不加载 profile，只应用决策开关——用于「纯启发式 + 单个
            # 开关」的对照（否则每个开关都要先建一个 profile 文件）。
            name, flags = None, spec.split("+", 1)[1]
        ctrl = RecordingAI(game, player, sink) if (record and sink is not None) \
            else AIController(game, player)
        if name is not None:
            try:
                ctrl.load_profile(_resolve_profile("profile:" + name), cards)
            except Exception as e:
                print("[警告] profile 加载失败（%s），回退纯启发式：%s" % (spec, e))
        # 规格：profile:<名>[+v2][+front]——用于在同一配置下开关单个决策开关，
        # 这是「先证明两套逻辑真的不同，再跑 A/B」里「不同」那一半的实现。
        for f in flags.split("+"):
            f = f.strip().lower()
            if f == "v2":
                ctrl.use_v2_main = True
            elif f == "front":
                ctrl.use_front_first = True
            elif f == "nofront":
                ctrl.use_front_first = False
            elif f == "beat":
                ctrl.use_beat = True          # 旧分支也按「对位能不能打赢」选位
            elif f == "nores":
                ctrl.use_res_advice = False   # 关掉四道资源避错的加减分
            elif f == "nocons":
                ctrl.use_hand_conserve = False  # 关掉手牌枯竭的门槛抬升
            elif f == "noev":
                ctrl.force_bool = True          # 只用旧布尔判断（对称对照）
            elif f.startswith("evmin"):
                # evmin<数值>：设置起效果收益门槛（标定用），如 +evmin1.5
                try:
                    ctrl.effect_value_min = float(f[5:])
                except ValueError:
                    raise ValueError("evmin 需要数值，如 +evmin1.5")
            elif f == "playfx":
                ctrl.use_play_effect = True      # 开登场收益（默认关）
            elif f == "playfx2":
                ctrl.use_play_effect = True      # 开登场收益 + 更高权重
                ctrl.play_effect_weight = 0.8
            elif f == "dispatchprio":
                # 复现旧行为：调度事件插队到所有出人规则之前（用户 2026-09-26 已要求关闭）
                ctrl.use_dispatch_prio = True
            elif f.startswith("frontfx"):
                # 前排口径的效果折算权重（×100）：`+frontfx100` 恢复「后排型也按效果价值算前排分」
                ctrl.use_first_turn_one = ctrl.use_first_turn_one
                ctrl.front_effect_w = float(f[7:] or 0)
            elif f == "sim":
                ctrl.use_sim_score = True        # 主角分改用反事实模拟
                ctrl.sim_weight = 1.0             # 1.0 = 完全不用手工评分
            elif f == "simatk":
                # 攻击决策走**纯模拟评分**（选谁攻击 + 正面/侧面/直接）。
                # 与 +sim（出角色评分）完全独立，可以只开一边做对照。
                ctrl.use_sim_attack = True
            elif f == "simact":
                # 起能力选择走纯模拟评分：多个 act 能力逐个试算取最优，
                # 全部低于阈值时一个都不用（手工路径是「第一个值得用的就返回」）。
                # 同样与 +sim / +simatk 独立，可单开做对照。
                ctrl.use_sim_act = True
            elif f == "simopt":
                # 互斥选项（choose_option）：纯伤害按收益、资源 vs 伤害按斩杀率、
                # 血量告急时优先伤害。默认关，打开才接管。
                ctrl.use_sim_option = True
            elif f == "noclk":
                ctrl.no_clock_cost_adj = True   # 关掉「cost 时计按等级调权」
            elif f == "side":
                # 开启「打不过且侧击仍有伤害时改侧击」。默认关：正面打输的代价不在
                # 伤害上（伤害照结算），而「侧击保人」也换不到攻击次数——它下回合
                # 照样会被同一个对位打掉。仅用于对照实验。
                ctrl.side_when_losing = 1
            elif f == "simmove":
                ctrl.use_sim_move = True        # 换位走纯模拟评分
            elif f == "simevt":
                ctrl.use_sim_event = True       # 事件卡走纯模拟评分
            elif f == "simmove0":
                # 对照：换位试算门槛归零（ΔV > 0 就换）——实测会用满熔断配额并挤掉出牌
                ctrl.sim_move_min = 0.0
            elif f == "simall":
                # 一键全开：攻击 / 起能力 / 互斥选项 / 事件卡 / 换位 都走纯模拟评分
                ctrl.use_sim_attack = True
                ctrl.use_sim_act = True
                ctrl.use_sim_option = True
                ctrl.use_sim_event = True
                ctrl.use_sim_move = True

            elif f.startswith("w_"):
                # 实例级区间权重（前缀用 w_ 以免与 +sims<步数> 冲突）：
                #   +w_hand<手牌> +w_life<血线> +w_pow<力量分母> +w_comp<压缩> +w_stock<费用>
                key = envk = None
                for pre, envk2 in (("w_hand", "WS_W_HAND"), ("w_life", "WS_W_LIFE"),
                                   ("w_pow", "WS_W_POWER"), ("w_comp", "WS_W_COMP"),
                                   ("w_stock", "WS_W_STOCK"),
                                   ("w_lethal", "WS_W_LETHAL"),
                                   ("w_atk", "WS_W_ATK"),
                                   ("w_othreat", "WS_W_OTHREAT")):
                    if f.startswith(pre):
                        envk = envk2
                        val = f[len(pre):]
                        break
                if envk is None:
                    raise ValueError("未知的权重开关：%s" % f)
                w = getattr(ctrl, "sim_weights", None) or {}
                try:
                    w[envk] = float(val)
                except ValueError:
                    raise ValueError("%s 需要数值，如 +w_hand3.0" % f)
                ctrl.sim_weights = w
            elif f.startswith("simw"):
                ctrl.use_sim_score = True
                try:
                    ctrl.sim_weight = float(f[4:])
                except ValueError:
                    raise ValueError("simw 需要数值，如 +simw0.5")
            elif f.startswith("prio") and f != "prior":
                ctrl.prio_scale = float(f[4:]) if f[4:] else 50.0
            elif f == "adv":
                ctrl.use_sim_score = True
                ctrl.sim_adv = True               # 对抗版前瞻（含对手最优回应）
            elif f.startswith("sims"):
                ctrl.sim_steps = int(f[4:])      # 前瞻步数（配对用 sim 时生效）
            elif f == "noplay":
                ctrl.use_play_effect = False     # 关掉登场/离场效果收益
            elif f == "noalarmhold":
                # 关掉「带 OnPlay 的 Alarm 卡留手」（对照用；默认开）
                ctrl.alarm_keep_onplay = False
            elif f == "noefflethal":
                # 对照开关：关掉「效果伤害参与攻击阶段的斩杀判定」（默认开）
                ctrl.eff_lethal = False
            elif f == "noselfharmorder":
                # 对照开关：关掉「自伤型攻击者的次序约束」（默认开，用户第 7 条）。
                # 依据 AI_EVALUATION.md §14.5：会让**自己前排角色横置/离场**的攻击者
                # （如 CSM/S96-067 Why so Delicate? Power：攻击时把自己一个角色送费用区）
                # 不能早于它的效果目标——目标是「还没出手的前排同伴」。
                ctrl.selfharm_order = False
            elif f == "strictmoveoff":
                # 标定开关：可选「把己方角色送离场」类成本只在**已被打倒**（反正要离场）时
                # 才接受，已横置的前排不再接受。用于量 §13.4 的 ②留场价值 到底有多大。
                ctrl.move_off_accept_idle = False
            elif f == "loosemoveoff":
                # 对照开关（旧行为）：可选「送离场」成本也接受**已横置的前排**。
                # 实测差 6.6 个百分点（53.3% vs 46.7%，配对 p≈0.03），默认已改成严格。
                ctrl.move_off_accept_idle = True
            elif f == "norestrang":
                # 对照开关：横置类费用退回旧行为（优先选**站立前排**），
                # 用于标定「横置本回合不攻击的后排」这条用户策略值多少。
                ctrl.rest_cost_idle_first = False
            elif f == "nokillbonus":
                # 对照开关：关掉「击倒外部性加分」（§14.2，默认 60）——用于量
                # 「打倒对位 = 下回合该列直击 + 对手条件失效」这项到底值多少分。
                ctrl.no_kill_bonus = True
            elif f == "legacyatk":
                # 对照开关：攻击侧**整组差分项**回到旧行为——击倒时点效果给固定 150、
                # 不算我方倒置时点收益、加攻目标按价值而非"能否翻盘"排。
                ctrl.legacy_attack_value = True
            elif f == "nolowstay":
                # 对照开关：可选「送离场」成本**不**接受"低留场价值的横置前排"，
                # 只接受已被打倒的人（= 本批改动前的严格版）。
                ctrl.move_off_low_stay_ok = False
            elif f == "lowstay":
                # 打开用户 09-15 的修正语义：**低留场价值**（白板 0-1 级/力量 ≤3000）的
                # 横置前排也可以被送离场换 +1 费。实测在 csm 上为负（48.8%/47.7%），
                # 故默认关；换真实卡组时可再标定。
                ctrl.move_off_low_stay_ok = True
            elif f == "aggmull":
                # 标定开关：置换时把「等级打不出」的阈值从 等级 > 当前+1 收紧成 等级 > 当前。
                # 开局平均换牌数 1.25 → 2.33 张（`tools/probe_mulligan_stats.py`）。
                # 默认关：是否更优必须由配对 A/B（`tools/ab_pair.py`）判定。
                ctrl.mulligan_aggressive = True
            elif f == "cancelexp":
                # §4.8 第 2 项：攻击评分改用**期望伤害** = soul ×(1−取消概率)，
                # 取消概率由**对手卡组潮密度**导出（`GameView.cancel_prob`）。
                # 默认关：要配对 A/B 判定（`tools/ab_pair.py`）。
                ctrl.use_cancel_exp = True
            elif f.startswith("centerprio"):
                # §L3 归因：手工评分与反事实 ΔV 对「同一张牌放 0 还是 1」的方向相反
                # （模拟器 62% 偏好中央位 1，平均优势 3.55）。默认 +3.5 对齐这个差距，
                # 但**必须配对 A/B 判定**才谈得上落地。
                ctrl.center_bonus = float(f[10:]) if f[10:] else 3.5
            elif f == "resgate":
                # §4.8 资源特征接到**门槛**上：手牌保留数还看牌库非潮数 / 费用区质量。
                # 门槛是二元决策边界 ⇒ 有差分（不同于把常数加进候选评分）。
                ctrl.use_res_gate = True
            elif f.startswith("l3rank"):
                # §L3 蒸馏：把 `train_data/l3_ranker.json`（用反事实 ΔV 当标签学出的排序
                # 修正项 α·Σwᵢfᵢ）加进 `_score_play` 末尾。默认关。
                # `+l3rank` → α 取权重文件里记录的值；`+l3rank0.5` → 指定 α。
                ctrl.l3_rank_alpha = float(f[6:]) if f[6:] else None
            elif f.startswith("l3path"):
                # 指定权重文件（对照实验用）：`+l3path19` → train_data/l3_ranker19.json
                ctrl.l3_rank_path = os.path.join(_ROOT, "train_data",
                                                 "l3_ranker%s.json" % f[6:])
            elif f == "refcomp":
                # §4.8 最后一项接口：推牌估值里**会刷新的那一支**不再返回常数
                # BASE_COMPRESSION(8/50)，改用 `GameView.refresh_compression`（休息室潮占比）。
                # 「把局面级常数换成有差分的量」——默认关，先 probe 分歧率再谈 A/B。
                ctrl.use_refresh_comp = True
            elif f == "bsev":
                # 普通集中（「有 CX 执行 A / 无 CX 执行 B」型）的期望估值：
                # 把兜底那条与压缩率**无关**的硬布尔「牌库 > 8 就推」，换成
                # P(翻到 CX) × A 分支价值（P 由压缩率决定，超几何）。
                # 默认关：先 probe 分歧率，有分歧才配对 A/B。
                ctrl.use_brainstorm_ev = True
            elif f in ("nobsev", "nonextcombo", "nolevelupedge", "nopowerest",
                       "nolevelcolor", "nolevelsoft", "noreposition", "noassistalign",
                       "nofinisherfront", "noclimaxgate", "nomoveoffstruct",
                       "nofrontlanefill", "nobrainstormhold",
                       "nobackroworder", "nodispatchprio",
                       "noclimaxcomboone", "nobackdupguard", "noassistfrontguard",
                       "nobacktofrontlast", "noeventwithacts",
                       "nosimmove", "nosimevt", "nosimact",
                       "nomulliganplan", "nofirstturnone", "nopoweratscore",
                       "nopullbackexc", "noclockrescx",
                       "noclockkillhold", "noclockkillfetch",
                       "nokillfetchtarget",
                       "noclimaxpartner", "noswappaironce",
                       "nolocgainorder", "nolaneassist",
                       "nofrontopenfirst", "nofetchpersontrait",
                       "nokillwindowpick", "nokillreadyhandclimax",
                       "nosearchpick", "nodiscardkeepclimax",
                       "nohandcostfirst", "nostockavoidkey", "nokillreadybrainyield",
                       "noclimaxinhandfirst", "nokillsparebackrow", "nofrontalignclimaxonly",
                       "noencorediscardfront", "nooppencorediscard", "nokillstockreserve", "nokillcoverwhenfull", "nokillpersonvalue", "noplancovertarget", "nocombopersoncap", "noclimaxcontrefresh", "nocombocapbyname", "nocombolaneclass", "nosinglelanedup",
                       "noclimaxcostrule", "noclimaxswaplvup", "noanydiscarddump", "nolv3fetchpick", "noalignleast", "nopeekbottomwr", "nopeeklastlane", "nomcqcostplan",
                       "noonplayorder",
                       "nobacktypeswap", "nobackrowtypeonly", "nolaneplan"):
                # 这些预测/规划开关**默认已打开**，这里用于消融对照（关掉）。
                _off = {"nobsev": "use_brainstorm_ev",
                        "nonextcombo": "use_next_combo_plan",
                        "nolevelupedge": "use_levelup_edge",
                        "nopowerest": "use_power_est_full",
                        "nolevelcolor": "use_level_color_plan",
                        "nolevelsoft": "use_level_soft_protect",
                        "noreposition": "use_reposition",
                        "noassistalign": "use_assist_align",
                        "nofinisherfront": "use_finisher_front",
                        "noclimaxgate": "use_climax_gate",
                        "nomoveoffstruct": "use_moveoff_struct",
                        "nofrontlanefill": "use_front_lane_fill",
                        "nobrainstormhold": "use_brainstorm_hold",
                        "nobackroworder": "use_backrow_order",
                        "nodispatchprio": "use_dispatch_prio",
                        "noclimaxcomboone": "use_climax_combo_one",
                        "nobackdupguard": "use_back_dup_guard",
                        "noassistfrontguard": "use_assist_front_guard",
                        "nobacktofrontlast": "use_back_to_front_last",
                        "noeventwithacts": "use_event_with_acts",
                        "nosimmove": "use_sim_move",
                        "nosimevt": "use_sim_event",
                        "nosimact": "use_sim_act",
                        "nomulliganplan": "use_mulligan_plan",
                        "nofirstturnone": "use_first_turn_one",
                        "nopoweratscore": "use_power_at_score",
                        "nopullbackexc": "use_pull_back_exception",
                        "noclockrescx": "use_clock_res_climax",
                        "noclockrescount": "use_clock_res_count_gate",
                        "noclockkillhold": "use_clock_kill_hold_lv2",
                        "noclockkillfetch": "use_clock_kill_fetch_pick",
                        "noswapanymix": "use_swap_any_climax",
                        "noswapkillfirst": "use_swap_kill_first",
                        "nokillfetchtarget": "use_kill_fetch_target",
                        "noclimaxpartner": "use_climax_partner_priority",
                        "noswappaironce": "use_swap_pair_once",
                        "nolocgainorder": "use_loc_gain_order",
                        "nolaneassist": "use_lane_assist_recalc",
                        "nofrontopenfirst": "use_front_open_first",
                        "nofetchpersontrait": "use_fetch_person_trait",
                        "nokillwindowpick": "use_kill_window_pick", "nokillreadyhandclimax": "use_kill_ready_hand_climax",
                        "nosearchpick": "use_search_pick",
                        "nodiscardkeepclimax": "use_discard_keep_climax",
                        "nohandcostfirst": "use_handcost_first",
                        "nostockavoidkey": "use_stock_avoid_key",
                        "nokillreadybrainyield": "use_kill_ready_brain_yield",
                        "noclimaxinhandfirst": "use_climax_in_hand_first",
                        "nokillsparebackrow": "use_kill_spare_backrow",
                        "nofrontalignclimaxonly": "use_front_align_climax_only",
                        "noencorediscardfront": "use_encore_discard_front",
                        "nooppencorediscard": "use_opp_encore_discard",
                        "nokillstockreserve": "use_kill_stock_reserve",
                        "nokillcoverwhenfull": "use_kill_cover_when_full",
                        "nokillpersonvalue": "use_kill_person_value",
                        "noplancovertarget": "use_plan_cover_target",
                                                "nocombopersoncap": "use_combo_person_cap",
                        "noclimaxcontrefresh": "use_climax_cont_refresh",
                        "nocombocapbyname": "use_combo_cap_byname",
                        "nocombolaneclass": "use_combo_lane_class",
                        "nosinglelanedup": "use_single_lane_dup_value",
                        "noclimaxcostrule": "use_climax_cost_rule",
                        "noclimaxswaplvup": "use_climax_swap_lv_up",
                        "noanydiscarddump": "use_any_discard_cx_dump",
                        "nolv3fetchpick": "use_lv3_fetch_over_front",
                        "noalignleast": "use_align_least_loss",
                        "nopeekbottomwr": "use_peek_bottom_to_wr",
                        "nopeeklastlane": "use_peek_last_lane_rule",
                        "nocenterfx": "use_center_effect_prio",
                        "nowindlive": "use_wind_live_power",
                        "nowindskipfront": "use_wind_skip_front",
                        "nowindcost": "use_wind_cost_tiebreak",
                        "notreasurestock": "use_treasure_stock",
                        "nolowdeckheal": "use_low_deck_heal",
                        "nockguard": "use_clock_cost_guard",
                        "nofetchfirst": "use_fetch_before_front",
                        "noswapperlvl": "use_swapper_keep_out_level",
                        "noclockavoidcx": "use_clock_avoid_climax",
                        "nosinglelanefetch": "use_single_lane_fetch",
                        "noeventlock": "use_event_lock_order",
                        "noresfighter": "use_res_fighter_pick",
                        "nooneshotact": "use_one_shot_act_not_back",
                        "nobackrowaltgate": "use_backrow_alt_gate",
                        "norestarttarget": "use_rest_target_guard",
                        "noselfleaveact": "use_self_leave_act_guard",
                        "noattackbuildup": "use_attack_buildup_order",
                        "nolv0uselessonplay": "use_lv0_useless_onplay_guard",
                        "noemptylane": "use_empty_lane_retreat",
                        "nocoverlevelup": "use_cover_levelup",
                        "noplacestagepick": "use_place_stage_pick",
                        "noswapdeploy": "use_swap_deploy_bonus",
                        "noswappairguard": "use_swap_pair_guard",
                        "allow3costencore": "use_three_cost_encore",
                        "nostagetargetpick": "use_stage_target_pick",
                        "nocomboColor": "use_combo_color_first",
                        "nohealbeforecover": "use_heal_before_recover",
                        "nokilltaskfetch": "use_kill_task_by_level",
                        "nowrstocklv0": "use_wr_stock_bottom_lv0",
                        "noremovallikewind": "use_removal_like_wind",
                        "noselfgainpick": "use_self_gain_in_pick",
                        "noiconoverride": "use_icon_override_pick",
                        "nohandleveldown": "use_hand_level_down_pick",
                        "noburnfinisher": "use_burn_finisher_pick",
                        "allowburnfinisher": "use_burn_finisher_pick",
                        "nokillwindowlv3": "use_kill_window_lv3_pick",
                        "nofetchtier": "use_fetch_tier_pick",
                        "noswapfetchbase": "use_swap_fetch_base",
                        "nosamenamepick": "use_same_name_pick",
                        "nofetchtierbase": "use_fetch_tier_pick_base",
                        "nomullrestarget": "use_mulligan_res_target",
                        "noclockkillhold": "use_clock_kill_hold_lv2",
                        "nomcqcostplan": "use_mcq_cost_plan",
                        "noonplayorder": "use_onplay_order",
                        "nobacktypeswap": "use_backtype_swap",
                        "nobackrowtypeonly": "use_backrow_type_only",
                        "nolaneplan": "use_lane_plan"}[f]
                setattr(ctrl, _off, False)
            elif f == "levelupedge":
                # 踩线升级（用户策略）：时计 cost 若会把时钟推过 7 ⇒ 升级会清零
                # （`check_level_up`）⇒ 这笔代价归零。典型线：N-5 →放 1 张→ N-6
                # →时计 cost 效果→ N-7 ⇒ 升级 ⇒ (N+1)-0。默认关，先 probe 分歧率。
                ctrl.use_levelup_edge = True
            elif f == "nextcombo":
                # 下回合联动计划（决策点 1+2）：
                # ① `_need_climax_swap` 改判「手里的潮没有一张是联动人要的」才算缺潮；
                # ② `choose_cards` 触发·潮 ② 级内部优先挑「计划缺的那张联动潮」。
                # 默认关：先 probe 分歧率，有分歧才配对 A/B。
                ctrl.use_next_combo_plan = True
            elif f.startswith("ovcost"):
                # 覆盖代价：把「被换下的角色力量」照实扣分（旧写法只在现有角色更强时扣）。
                # 依据：`tools/probe_dv_terms.py` 的同分位置对归因 —— csm 上 27/27 个
                # 真有 ΔV 差异的同分对都涉及覆盖，差异 100% 来自力量项。
                # 默认关：先 probe 分歧率，有分歧才配对 A/B。
                ctrl.overwrite_cost_w = float(f[6:]) if f[6:] else 1.0
            elif f.startswith("assistlane"):
                # 后排应援按「落在哪一列」估值（旧写法只看目标等级 ⇒ 3/4 同分）。
                # 依据：THP 真卡组上 44 个真有 ΔV 差异的同分位置对里 14 个是「3 vs 4」。
                # 默认关：先 probe 分歧率，有分歧才配对 A/B。
                ctrl.assist_lane_w = float(f[10:]) if f[10:] else 1.0
            elif f == "oldclone":
                # 对照开关：`clone_game` 不复制卡实例的容器属性（旧行为）。
                # 用于量「前瞻把授予能力写进真卡」这个泄漏修掉之后的影响。
                from ws import simulate as _sim2
                _sim2.OLD_CLONE = True
            elif f == "olddmg":
                # 对照开关：效果伤害的 DamageRepeat 回到旧口径（N·M、无取消折算）。
                # 依据 AI_EVALUATION.md §12.6：新口径按「N 个 M 点独立实例」折算取消率。
                from ws import simulate as _sim
                _sim.OLD_DMG = True
            elif f == "learned":
                # 局面价值改用 ws/value_model.json（自对弈胜负回归出来的），
                # 而不是手写权重。配合 +sim / +simatk / +simall 使用。
                ctrl.use_learned_value = True
            elif f.startswith("lw"):
                # 学到的价值在混合里的权重（默认 0.5）：`+lw0.2` / `+lw0`（纯手工）/ `+lw1`（纯 learned）
                ctrl.use_learned_value = True
                ctrl.learned_value_blend = True
                ctrl.learned_blend_w = float(f[2:])
            elif f == "learnedblend":
                # 学到版 + 人工版各占一半（人工版含精确斩杀概率等学到版没有的东西）
                ctrl.use_learned_value = True
                ctrl.learned_value_blend = True
            elif f.startswith("lpath"):
                # 指定学到版价值模型（对照实验用）：+lpath<name> → ws/value_<name>.json
                # 存在的意义是**在同一次 A/B 里两侧各用一个模型**（缓存以路径为键）。
                # 否则两侧共用 value_model.json，就做不了「新增特征到底有没有用」
                # 这种「同一批数据、只差维度」的对照。
                import os as _os
                _nm = f[5:].strip()
                ctrl.use_learned_value = True
                ctrl.learned_value_path = (
                    _nm if (_os.path.isabs(_nm) or "/" in _nm or "\\" in _nm)
                    else _os.path.join(_ROOT, "ws", "value_%s.json" % _nm))
            elif f == "comboplan":
                # 联动路线优先：缺人时优先让联动人登场，缺潮时给检索类能力加分。
                # 依据 tools/probe_combo_plan.py 测得的盲区（缺人时仅 23.2% 出联动人、
                # 缺潮时仅 17.3% 发动检索，且行为分布与「无联动」时几乎一致）。
                ctrl.combo_plan_first = True
            elif f.startswith("combobonus"):
                ctrl.combo_plan_first = True
                ctrl.combo_climax_search_bonus = float(f[10:])
            elif f == "levelplan":
                # 升级规划：手里有「本回合想出的角色」但等级不够时，把升级当作冲刺动机
                # （原来只认斩杀联动）。依据 probe_config_plan：28.7% 的联动配置卡在等级上。
                ctrl.level_plan = True
            elif f == "nosearchfirst":
                # 关掉「检索/回收/调度类起动能力先于出角色」（对照用；默认开）
                ctrl.search_before_play = False
            elif f == "nocolorfill":
                # 关掉「时计/升级时按缺色补色」（对照用；默认开）
                ctrl.clock_fill_color = False
                ctrl.levelup_fill_color = False
            elif f == "nodiscardcurve":
                # 关掉弃牌的「等级价值曲线」，回到纯 _select_value（对照用；默认开）
                ctrl.discard_level_curve = False
            elif f == "nomoveoff":
                # 关掉「移出场上类效果优先挑打不了的角色」（对照用；默认开）
                ctrl.move_off_prefer_idle = False
            elif f == "noready":
                # 关掉「联动人自身条件不满足时不算匹配潮」这道门（对照用；默认开）
                ctrl.combo_ready_gate = False
            elif f == "nodupback":
                # 关掉「后排不放重复同名集中」这条过滤（对照用；默认开）
                ctrl.dup_back_gate = False
            elif f == "nofailcont":
                # 关掉「动作被引擎拒后屏蔽该动作继续」：恢复旧的「失败即结束主阶段」
                # （对照用；默认开）。旧行为实测让 123/300 个主阶段变成零出人回合。
                ctrl.cont_on_fail = False
            elif f == "noevguard":
                # 关掉「引擎侧玩家级事件禁用预检」（对照用；默认开）。
                ctrl.guard_event_blocks = False
            elif f == "noactguard":
                # 关掉「起动能力费用/条件预检」（对照用；默认开）。
                ctrl.act_guard = False
            elif f.startswith("mctsarbd"):
                # MCTS 仲裁：margin 按本局面候选 Q 的离散度自适应（`+mctsarbd[z]`，默认 z=2）。
                # 依据：bootstrap 每候选只评一次、迭代数又常小于候选数 ⇒ 搜索答案是
                # 「K 个单样本的最大值」，向上偏，改判率虚高（实测 63% ⇒ A/B 44.4%）。
                ctrl.use_mcts_arb = True
                ctrl.mcts_arb_z = float(f[9:]) if f[9:] else 2.0
            elif f.startswith("optev"):
                # 第 ③ 步：多选一按克隆局面上的 ΔV 选（结构性评估）。`+optev` → 余量 0。
                ctrl.use_option_ev = True
                # 余量显式初始化（`None` 会让「默认严格取最大」变成隐式约定，不好核对）
                ctrl.option_ev_margin = float(f[5:]) if f[5:] else 0.0
            elif f.startswith("p:"):
                # 通用参数覆盖（可组合）：`+p:clock_max=5,clock_hand_stop=3`
                _d = dict(getattr(ctrl, "param_override", None) or {})
                for _kv in f[2:].split(","):
                    _k, _sep, _v = _kv.partition("=")
                    if not _sep:
                        raise ValueError("p: 需要 name=value 形式：%s" % _kv)
                    _d[_k.strip()] = float(_v)
                ctrl.param_override = _d
            elif f.startswith("mullev"):
                # 切片 3：置换按「留着的价值 < 换的期望」判定（含自己牌库的期望值）。
                # `+mullev` → 余量 0；`+mullev50` → 余量 50 分。默认关。
                ctrl.use_mulligan_ev = True
                if f[6:]:
                    ctrl.mulligan_ev_margin = float(f[6:])
            elif f.startswith("counterev"):
                # 切片 2：反击按净收益（保住角色价值 − 卡与费用）判定，含「不用」候选。
                # `+counterev` → 门槛 0；`+counterev100` → 门槛 100 分。默认关。
                ctrl.use_counter_ev = True
                if f[9:]:
                    ctrl.counter_ev_min = float(f[9:])
            elif f.startswith("trigev"):
                # 切片 1／6：自效果 yes/no 按期望收益（`_effect_value`）判定，替代文本关键词。
                # `+trigev` → 阈值 0；`+trigev2.5` → 阈值 2.5。默认关。
                ctrl.use_trigger_ev = True
                ctrl.trigger_ev_min = float(f[6:]) if f[6:] else 0.0
            elif f.startswith("mctsarbi"):
                # 仲裁 + 指定迭代数（`+mctsarbi120`）。默认 24 迭代在候选 15~35 时
                # 每个候选只有 1 次评估（bootstrap），实质不是搜索；这里给足预算再看。
                ctrl.use_mcts_arb = True
                ctrl.mcts_iters = int(f[9:])
            elif f == "mctsarbv":
                # MCTS 仲裁的**严格版**：只有搜索真的访问过手工答案（`_mk in _st`）才允许改判。
                # 依据：`_st.get(_mk, (0, 0.0))` 把「没访问」当 Q=0 ⇒ 浅搜索下改判率虚高。
                ctrl.use_mcts_arb = True
                ctrl.mcts_arb_require_visit = True
            elif f == "mctsarb":
                # MCTS 只做仲裁：手工先给答案，搜索明显看衰时才改判。
                ctrl.use_mcts_arb = True
            elif f.startswith("mctsm"):
                ctrl.use_mcts_arb = True
                ctrl.mcts_margin = float(f[5:])   # 改判所需的最小 Q 差
            elif f == "mcts":
                # 出角色改用 MCTS（显式搜索 + PUCT）。默认 24 次迭代 / 深度 2。
                ctrl.use_mcts = True
            elif f.startswith("mctsi"):
                ctrl.use_mcts = True
                ctrl.mcts_iters = int(f[5:])     # 每次决策的模拟次数
            elif f.startswith("mctsd"):
                ctrl.use_mcts = True
                ctrl.mcts_depth = int(f[5:])     # 每次模拟向前的步数
            elif f == "onlycalc":
                ctrl.force_calc = True          # 只用计算器，不回退布尔
            elif f:
                raise ValueError("未知开关：%s" % f)
        return ctrl
    if spec.startswith("distill:"):
        from ws.ai_distill import DistilledAI          # 延迟导入，避免循环依赖
        # 规格：distill:<权重路径>[@<profile 名>]
        # @profile 用于「用教练改良后的配置作为老师」蒸馏：模型必须与老师看到同样的
        # profile 优先级特征（heur_prio），否则特征分布不一致。
        body = spec.split(":", 1)[1].strip()
        wpath, _, pname = body.partition("@")
        ctrl = DistilledAI(game, player, weights_path=wpath.strip(),
                           records=sink if record else None)
        if pname.strip().startswith("gate"):
            # 顾问模式：`distill:<路径>@gate=play` —— 模型只排「出角色」候选，
            # 种类选择（事件/起动/换位/结束）交回规则（见 ws/ai_distill 的注释）。
            ctrl.gate_kind = pname.split("=", 1)[1].strip() if "=" in pname else "play"
            return ctrl
        if pname.strip():
            try:
                ctrl.load_profile(_resolve_profile("profile:" + pname.strip()), cards)
            except Exception as e:
                print("[警告] distill 附加 profile 加载失败（%s）：%s" % (pname, e))
        return ctrl
    if spec == "ai" or spec.startswith("params:"):
        ctrl = RecordingAI(game, player, sink) if (record and sink is not None) \
            else AIController(game, player)
        if spec.startswith("params:"):
            # 内存 profile：**只**放这几个参数，卡优先级 / 联动 / 规则全部保持为空，
            # 这样 A/B 之间唯一的差异就是这些参数，不会混入 profile 的其它通道。
            # 规格：params:keep_hand=2,cover_gain=150
            from ws.ai_params import SC_GLOBAL
            body = spec.split(":", 1)[1]
            prof = AIProfile("tune")
            for _kv in body.split(","):
                _kv = _kv.strip()
                if not _kv:
                    continue
                _k, _sep, _v = _kv.partition("=")
                if not _sep:
                    raise ValueError("params: 需要 name=value 形式：%s" % _kv)
                if not prof.params.set(SC_GLOBAL, _k.strip(), float(_v)):
                    raise ValueError("参数不存在或不允许 global 作用域：%s" % _k)
            ctrl.load_profile(prof, cards)
        return ctrl
    raise ValueError("未知 AI 规格：%s" % spec)


# ---------------------------------------------------------------- 单局
def play_match(cfg: dict, a_spec: str, b_spec: str, first: int,
               record: bool = False, gid: int = 0) -> Tuple[Optional[str], int, int, List[dict]]:
    """跑一局，返回 (胜者标签 'A'/'B'/None, 回合数, 记录条数, 记录列表)。

    随机种子只由 (seed, gid) 决定，与进程划分和先手无关：同一 gid 在任何
    workers 配置、任何先手设置下都是**同一副牌序**，保证实验可复现。

    这里刻意不含 first：若种子里混入 first，同一 gid 的镜像两局（交换座位与先手）
    会各自洗出完全不同的牌，配对设计就退化成两个独立样本 —— 实测 1:1 分裂率
    49%，AA/AB/BA/BB 各约 25%，配对方差收益为零。去掉 first 之后，同一 gid 的
    镜像两局共享牌序，配对才真正抵消洗牌方差。
    """
    rng = random.Random((int(cfg["seed"]) * 1000003 + int(gid) * 7919) & 0x7FFFFFFF)
    deck_a = _CTX["deck_a"]
    deck_b = _CTX["deck_b"]
    sink: List[dict] = []

    # Game 自己的 rng 也必须由上面那个已播种的 rng 派生。漏传时 Game 会用
    # `random.Random()`（系统熵播种）→ 每局洗牌都不同，实验完全不可复现：
    # 实测同一 gid 连跑两次，40 组里 38 组的胜负/回合数不一样，所有 A/B 对照作废。
    g = Game(PlayerState("A", list(deck_a)), PlayerState("B", list(deck_b)),
             first_player=first, log=lambda m: None,
             rng=random.Random(rng.getrandbits(30)))
    g.shuffle(g.players[0])
    g.shuffle(g.players[1])

    ca = _make_controller(a_spec, g, g.players[0], rng, sink, _CTX["cards"],
                          record and cfg.get("record_a", True))
    cb = _make_controller(b_spec, g, g.players[1], rng, sink, _CTX["cards"],
                          record and cfg.get("record_b", True))
    g.controller_p1 = ca
    g.controller_p2 = cb

    for pl in g.players:
        g.draw(pl, 5)
    # 调度（换牌）
    for pl, ctrl in ((g.players[0], ca), (g.players[1], cb)):
        try:
            swap = ctrl.decide_mulligan(g, pl)
        except Exception:
            swap = []
        for ci in swap or []:
            g.move_to(ci, "waitingroom")
        if swap:
            g.draw(pl, len(swap))

    rounds = 0
    for rounds in range(1, cfg["max_rounds"] + 1):
        if g.game_over():
            break
        ctrl = ca if g.turn_player is g.players[0] else cb
        g._current_controller = ctrl
        play_turn(g, ctrl)

    w = g.final_result()
    if w is None:
        tag = None
    else:
        tag = "A" if w is g.players[0] else "B"
    for rec in sink:
        rec["winner"] = tag
    return tag, rounds, len(sink), sink


# ---------------------------------------------------------------- worker
def _init_worker(cfg: dict):
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)
    _CTX["cfg"] = cfg
    _CTX["cards"] = _load_cards(cfg)
    _CTX["deck_a"] = _load_deck(cfg, cfg["deck_a"])
    _CTX["deck_b"] = _load_deck(cfg, cfg["deck_b"])


def _run_chunk(job) -> dict:
    wid, gids, cfg, out_path = job
    stats = {"a": 0, "b": 0, "draw": 0, "rounds": 0, "decisions": 0,
             "records": 0, "errors": 0, "seconds": 0.0}
    err_samples: List[str] = []
    t0 = time.time()
    fh = gzip.open(out_path, "wt", encoding="utf-8") if out_path else None
    try:
        rng_local = random.Random(int(cfg["seed"]) + wid * 104729)
        for gid in gids:
            first = (gid % 2) if cfg["balanced_start"] else rng_local.randint(0, 1)
            rec_on = bool(out_path) and (rng_local.random() < cfg["record_rate"])
            try:
                tag, rounds, ndec, sink = play_match(cfg, cfg["a"], cfg["b"], first,
                                                     record=rec_on, gid=gid)
            except Exception:
                stats["errors"] += 1
                if len(err_samples) < 5:
                    err_samples.append(traceback.format_exc()[-800:])
                continue
            if tag is None:
                stats["draw"] += 1
            elif tag == "A":
                stats["a"] += 1
            else:
                stats["b"] += 1
            stats["rounds"] += rounds
            stats["decisions"] += ndec
            if fh is not None:
                fh.write(json.dumps({"type": "match", "gid": gid, "winner": tag,
                                     "rounds": rounds, "first": first},
                                    ensure_ascii=False) + "\n")
                for rec in sink:
                    rec["gid"] = gid
                    rec["first"] = first
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                stats["records"] += len(sink)
    finally:
        if fh is not None:
            fh.close()
    stats["seconds"] = time.time() - t0
    stats["errors_samples"] = err_samples
    stats["worker"] = wid
    return stats


# ---------------------------------------------------------------- 统计
def wilson_ci(k: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    """Wilson 得分区间（小样本下比正态近似更稳）。"""
    if n <= 0:
        return (0.0, 0.0)
    p = k / n
    d = 1.0 + z * z / n
    center = p + z * z / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((center - margin) / d, (center + margin) / d)


def _fmt_pct(x: float) -> str:
    return "%.1f%%" % (100.0 * x)


# ---------------------------------------------------------------- 主流程
def _build_cfg(a) -> dict:
    return {
        "a": a.a, "b": a.b,
        "data": a.data, "macro_lib": MACRO_LIB, "csm_data": CSM_DATA,
        "csm_deck": CSM_DECK, "full_root": FULL_ROOT,
        "deck_a": a.a_deck or a.deck or "", "deck_b": a.b_deck or a.deck or "",
        "seed": int(a.seed), "max_rounds": int(a.max_rounds),
        "balanced_start": bool(a.balanced_start),
        "record_rate": float(a.record_rate),
        "record_a": a.record_side in ("both", "a"),
        "record_b": a.record_side in ("both", "b"),
    }


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description="WS 自对弈批量驱动 / 数据集采集")
    ap.add_argument("--matches", type=int, default=100, help="总对局数")
    ap.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 4))
    ap.add_argument("--a", default="ai", help="A 方 AI 规格")
    ap.add_argument("--b", default="ai", help="B 方 AI 规格")
    ap.add_argument("--deck", default="", help="双方卡组（默认 CSM 内置卡组）")
    ap.add_argument("--a-deck", default="", help="A 方卡组（覆盖 --deck）")
    ap.add_argument("--b-deck", default="", help="B 方卡组（覆盖 --deck）")
    ap.add_argument("--data", default="csm", choices=["csm", "full", "jp", "all"],
                    help="卡池：csm=单系列(快，默认) full=全卡池 jp=官网日文池 "
                         "all=全部（自定义卡组请用 all）")
    ap.add_argument("--record", action="store_true", help="记录决策数据集")
    ap.add_argument("--record-rate", type=float, default=1.0, help="记录对局比例")
    ap.add_argument("--record-side", default="both", choices=["both", "a", "b"],
                    help="记录哪一方的决策（用强配置当老师蒸馏时选 a，避免混入弱方标签）")
    ap.add_argument("--out", default="", help="数据集输出目录（--record 时必填）")
    ap.add_argument("--balanced-start", action="store_true", help="先手交替（降低方差）")
    ap.add_argument("--seed", type=int, default=20260910)
    ap.add_argument("--max-rounds", type=int, default=150)
    ap.add_argument("--chunk", type=int, default=0, help="每个任务的对局数（0=自动）")
    ap.add_argument("--list-decks", action="store_true",
                    help="列出可用卡组（各来源 + 当前卡池下的可用张数）后退出")
    args = ap.parse_args(argv)

    cfg = _build_cfg(args)

    if args.list_decks:
        cards = _load_cards(cfg)
        print("=== 卡池（--data %s）：%d 张卡 ===" % (cfg["data"], len(cards)))
        rows = []
        for d in (os.path.join(_ROOT, "decks"), DEFAULT_DECKS):
            if not os.path.isdir(d):
                continue
            for f in sorted(os.listdir(d)):
                if not f.endswith(".txt"):
                    continue
                try:
                    ids = parse_deck_file(os.path.join(d, f))
                except Exception:
                    continue
                ok = sum(1 for i in ids if i in cards)
                rows.append((ok >= MIN_DECK_SIZE, os.path.basename(d), f, ok, len(ids)))
        for good, src, f, ok, tot in rows:
            print("  [%s] %-13s %-34s %d/%d" % ("OK " if good else "不足", src, f, ok, tot))
        usable = [r for r in rows if r[0]]
        print("可用卡组（>=%d 张）：%d 个" % (MIN_DECK_SIZE, len(usable)))
        if usable:
            print("示例：--deck \"%s\"" % usable[0][2])
        return 0
    out_dir = ""
    if args.record:
        out_dir = args.out or os.path.join(_ROOT, "train_data",
                                           time.strftime("self_%Y%m%d_%H%M%S"))
        os.makedirs(out_dir, exist_ok=True)
    elif args.out:
        # 不采集数据时，--out 仅用于指定摘要输出目录（供 llm_coach 等外层脚本读取）
        out_dir = args.out
        os.makedirs(out_dir, exist_ok=True)

    chunk = args.chunk or max(1, min(200, args.matches // max(1, args.workers) + 1))
    jobs = []
    wid = 0
    for start in range(0, args.matches, chunk):
        gids = list(range(start, min(start + chunk, args.matches)))
        out_path = (os.path.join(out_dir, "shard_%02d.jsonl.gz" % wid)
                    if (out_dir and args.record) else None)
        jobs.append((wid, gids, cfg, out_path))
        wid += 1

    print("=== WS 自对弈 ===")
    print("对局 %d | 进程 %d | A=%s B=%s | 卡池=%s | 先手=%s"
          % (args.matches, args.workers, cfg["a"], cfg["b"], cfg["data"],
             "交替" if cfg["balanced_start"] else "随机"))
    if out_dir:
        print("数据集输出：%s（记录比例 %.0f%%）" % (out_dir, cfg["record_rate"] * 100))
    t0 = time.time()
    agg = {"a": 0, "b": 0, "draw": 0, "rounds": 0, "decisions": 0,
           "records": 0, "errors": 0}
    err_samples: List[str] = []
    with ProcessPoolExecutor(max_workers=max(1, args.workers),
                             initializer=_init_worker, initargs=(cfg,)) as ex:
        for i, st in enumerate(ex.map(_run_chunk, jobs), 1):
            for k in agg:
                agg[k] += st.get(k, 0)
            err_samples.extend(st.get("errors_samples") or [])
            done = agg["a"] + agg["b"] + agg["draw"] + agg["errors"]
            print("  [%d/%d] 已完成 %d 局（A %d : B %d，平 %d，异常 %d）"
                  % (i, len(jobs), done, agg["a"], agg["b"], agg["draw"], agg["errors"]),
                  flush=True)
    dt = time.time() - t0

    total = agg["a"] + agg["b"] + agg["draw"]
    print("\n=== 结果 ===")
    print("总耗时 %.1fs（%.1f 局/秒），有效对局 %d，异常 %d"
          % (dt, (agg["a"] + agg["b"] + agg["draw"] + agg["errors"]) / max(dt, 1e-9),
             total, agg["errors"]))
    if total:
        a_pct = agg["a"] / total
        lo, hi = wilson_ci(agg["a"], total)
        print("A 胜 %d（%s）  B 胜 %d（%s）  平 %d（%s）"
              % (agg["a"], _fmt_pct(a_pct), agg["b"], _fmt_pct(agg["b"] / total),
                 agg["draw"], _fmt_pct(agg["draw"] / total)))
        print("A 胜率 95%% CI：[%s, %s]" % (_fmt_pct(lo), _fmt_pct(hi)))
        print("平均回合 %.1f | 平均决策 %.1f 次/局 | 决策记录 %d 条"
              % (agg["rounds"] / total, agg["decisions"] / total, agg["records"]))
    for s in err_samples[:3]:
        print("\n--- 异常样例 ---\n%s" % s)

    summary = {"config": {k: v for k, v in cfg.items()},
               "matches": args.matches, "seconds": round(dt, 2),
               "a_wins": agg["a"], "b_wins": agg["b"], "draws": agg["draw"],
               "errors": agg["errors"], "records": agg["records"],
               "avg_rounds": round(agg["rounds"] / total, 2) if total else 0,
               "avg_decisions": round(agg["decisions"] / total, 2) if total else 0}
    if err_samples:
        # 评估全 0 时这是唯一能定位原因的线索；stdout 常被调用方吞掉，必须落盘
        summary["error_samples"] = err_samples[:3]
    if total:
        lo, hi = wilson_ci(agg["a"], total)
        summary["a_winrate"] = round(agg["a"] / total, 4)
        summary["a_winrate_ci95"] = [round(lo, 4), round(hi, 4)]
    out_json = os.path.join(out_dir, "summary.json") if out_dir else \
        os.path.join(_ROOT, "train_data", "last_summary.json")
    os.makedirs(os.path.dirname(out_json), exist_ok=True)
    with open(out_json, "w", encoding="utf-8") as fp:
        json.dump(summary, fp, ensure_ascii=False, indent=2)
    print("摘要写入：%s" % out_json)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
