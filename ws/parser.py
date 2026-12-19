# -*- coding: utf-8 -*-
"""Parser for CyberWS-format CardData.txt and CommonEffects macro library."""
from __future__ import annotations
import json
import os
import re
from typing import Dict, List, Optional, Tuple

from .card import (Card, Ability, Step, TYPE_CHARACTER, TYPE_EVENT, TYPE_CLIMAX,
                   TRIGGER_MAP, COLOR_YELLOW, COLOR_GREEN, COLOR_RED, COLOR_BLUE)
from . import app_path

# ---------------------------------------------------------------------------
# Macro library
# ---------------------------------------------------------------------------

MACRO_RE = re.compile(r"^\s*\*([A-Za-z0-9_]+)\s*(?:\(([^)]*)\))?\s*$")


def _parse_macro_args(argstr: str) -> List[str]:
    if not argstr:
        return []
    # simple comma split (no nested commas in our macros)
    return [a.strip() for a in argstr.split(",")]


class MacroLibrary:
    def __init__(self):
        self.defs: Dict[str, Tuple[List[str], List[str]]] = {}   # name -> (params, body lines)

    def load_file(self, path: str):
        with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
            lines = f.read().splitlines()
        cur_name = None
        cur_params: List[str] = []
        cur_body: List[str] = []
        for ln in lines:
            stripped = ln.strip()
            if stripped.startswith("Define: "):
                if cur_name:
                    self.defs[cur_name] = (cur_params, cur_body)
                head = stripped[len("Define: "):].strip()
                m = re.match(r"([A-Za-z0-9_]+)(?:\(([^)]*)\))?", head)
                cur_name = m.group(1) if m else None
                cur_params = _parse_macro_args(m.group(2)) if m and m.group(2) else []
                cur_body = []
            elif cur_name is not None:
                cur_body.append(ln)
        if cur_name:
            self.defs[cur_name] = (cur_params, cur_body)

    def get(self, name: str) -> Optional[Tuple[List[str], List[str]]]:
        return self.defs.get(name)

    def expand(self, name: str, args: List[str], depth: int = 0) -> Optional[List[str]]:
        """Return macro body lines with arguments substituted (macros inside expanded)."""
        if depth > 12:
            return None
        got = self.get(name)
        if got is None:
            return None
        params, body = got
        if len(args) != len(params):
            args = (args + [""] * len(params))[:len(params)]
        out: List[str] = []
        for ln in body:
            text = ln
            for pname, pval in zip(params, args):
                text = re.sub(r"(?<![\w])" + re.escape(pname) + r"(?![\w])", lambda m: pval, text)
            out.append(text)
        # recursively expand nested macros inside the body
        expanded: List[str] = []
        for ln in out:
            m = MACRO_RE.match(ln)
            if m:
                sub = self.expand(m.group(1), _parse_macro_args(m.group(2)), depth + 1)
                if sub is not None:
                    expanded.extend(sub)
                    continue
            expanded.append(ln)
        return expanded


# ---------------------------------------------------------------------------
# Command tree parsing
# ---------------------------------------------------------------------------

def _tokenize_command(line: str) -> Tuple[str, List[str]]:
    """Split 'Op arg1 arg2 ...' into (op, args)."""
    parts = line.strip().split()
    if not parts:
        return "", []
    op = parts[0]
    args = parts[1:]
    # strip trailing comment marker
    args = [a for a in args if a != "//"]
    # 数据文件中的字面 '\n'（两个字符）→ 真实换行：弹窗（询问/展示等）
    # 文本才能正确换行显示（如 GFL/SZ11-012 维克托 Question 文本）
    args = [a.replace("\\n", "\n") for a in args]
    return op, args


def parse_command_block(lines: List[str]) -> List[Step]:
    """Parse a list of command lines (with { } nesting) into Step tree."""
    steps: List[Step] = []
    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        stripped = ln.strip()
        if not stripped or stripped.startswith("//") or stripped in ("{", "}"):
            i += 1
            continue
        op, args = _tokenize_command(stripped)
        # [NIK-53] `*Xxx(N)`：英文数据用 `*` 前缀标注"可选"步骤（如 `*OptionalBurn(1)`
        #   ⇒ 可给对手 1 点伤害）。原样保留会变成未知 op 被静默跳过（CSM/S96-074 能力2）。
        if stripped.startswith("*") and "(" in stripped and stripped.endswith(")"):
            _opt_nm = stripped[1:stripped.index("(")]
            _opt_arg = stripped[stripped.index("(") + 1:-1]
            if _opt_nm == "OptionalBurn" and _opt_arg.isdigit():
                steps.append(Step("Question", ["执行本效果？（选否则跳过）"],
                                  children=[Step("Burn", [_opt_arg])]))
                i += 1
                continue
        lc = stripped.count("{")
        next_is_brace = i + 1 < n and lines[i + 1].strip().startswith("{")
        if op == "MultipleChoiceQuestion" and lc == 0 and not next_is_brace:
            # the following 'If Answer N {...}' sibling blocks are the options
            opt_steps = []
            k = i + 1
            while k < n:
                sl = lines[k].strip()
                if not sl or sl in ("{", "}"):
                    k += 1
                    continue
                sop, sargs = _tokenize_command(sl)
                skc = sl.count("{")
                snext = k + 1 < n and lines[k + 1].strip().startswith("{")
                if sop == "If" and len(sargs) >= 1 and sargs[0] == "Answer" and (skc > 0 or snext):
                    block_lines = [lines[k]]
                    depth = skc
                    j = k + 1
                    while True:
                        if j >= n:
                            break
                        bl = lines[j]
                        block_lines.append(bl)
                        depth += bl.count("{") - bl.count("}")
                        j += 1
                        if depth <= 0:
                            break
                    inner = _extract_block(block_lines)
                    opt_steps.append(Step("Option", sargs,
                                          parse_command_block(inner) if inner is not None else []))
                    k = j
                elif sop == "Else" and opt_steps and (skc > 0 or snext):
                    # [MCQ-3] 数据用「If Answer 0 {…} + Else {…}」表达二选一（英文池 208 条 /
                    #   207 张卡，如 AGS/W108-075「top / bottom」）⇒ Else 块即第
                    #   len(opt_steps) 个选项。原实现只收 If Answer N ⇒ 第 2 个分支不可达
                    #   （MCQ-2 前是索引越界无动作，MCQ-2 后是选项直接消失）。
                    block_lines = [lines[k]]
                    depth = skc
                    j = k + 1
                    while True:
                        if j >= n:
                            break
                        bl = lines[j]
                        block_lines.append(bl)
                        depth += bl.count("{") - bl.count("}")
                        j += 1
                        if depth <= 0:
                            break
                    inner = _extract_block(block_lines)
                    opt_steps.append(Step("Option", ["Answer", str(len(opt_steps))],
                                          parse_command_block(inner) if inner is not None else []))
                    k = j
                else:
                    break
            steps.append(Step(op, args, opt_steps))
            i = k if opt_steps else i + 1
            continue
        if op in ("Question", "Question_Obvious") and lc == 0 and not next_is_brace:
            # 'Question ...' followed by 'If Yes {...}' (+ optional 'Else {...}')
            # sibling blocks: the Yes block is the effect, Else is the decline
            # (e.g. AK-12 OnDamageCancel: If Yes -> move to stock, Else -> refund).
            # When the effect directly follows (no If Yes wrapper), the next line
            # stays a sibling command and the cursor must NOT skip it.
            q_children = []
            matched = False
            k = i + 1
            if k < n:
                sl = lines[k].strip()
                sop, sargs = _tokenize_command(sl)
                skc = sl.count("{")
                snext = k + 1 < n and lines[k + 1].strip().startswith("{")
                if sop == "If" and len(sargs) >= 1 and sargs[0] in ("Yes", "No") and (skc > 0 or snext):
                    matched = True
                    block_lines = [lines[k]]
                    depth = skc
                    j = k + 1
                    while True:
                        if j >= n:
                            break
                        bl = lines[j]
                        block_lines.append(bl)
                        depth += bl.count("{") - bl.count("}")
                        j += 1
                        if depth <= 0:
                            break
                    inner = _extract_block(block_lines)
                    q_children = parse_command_block(inner) if inner is not None else []
                    k = j
                    # optional 'Else {...}' sibling
                    if k < n:
                        el = lines[k].strip()
                        eop, _eargs = _tokenize_command(el)
                        ekc = el.count("{")
                        enext = k + 1 < n and lines[k + 1].strip().startswith("{")
                        if eop == "Else" and (ekc > 0 or enext):
                            eblock = [lines[k]]
                            edepth = ekc
                            ej = k + 1
                            while True:
                                if ej >= n:
                                    break
                                ebl = lines[ej]
                                eblock.append(ebl)
                                edepth += ebl.count("{") - ebl.count("}")
                                ej += 1
                                if edepth <= 0:
                                    break
                            einner = _extract_block(eblock)
                            q_children.append(Step("Else", [],
                                                   parse_command_block(einner) if einner is not None else []))
                            k = ej
            steps.append(Step(op, args, q_children))
            i = k if matched else i + 1
            continue
        if lc == 0 and not next_is_brace:
            steps.append(Step(op, args))
            i += 1
            continue
        # gather lines forming one balanced block
        block_lines = [ln]
        depth = lc
        j = i + 1
        while True:
            if j >= n:
                break
            bl = lines[j]
            block_lines.append(bl)
            depth += bl.count("{") - bl.count("}")
            j += 1
            if depth <= 0:
                break
        inner = _extract_block(block_lines)
        st = Step(op, args, parse_command_block(inner) if inner is not None else [])
        # nested ability header (e.g. 'Auto: OnReverseOpponent' inside a
        # GainEffect block) becomes a GainAbility command so the header does
        # not leak out of the block into the card level
        if op in ("Auto:", "Act:", "Cont:", "Effect:"):
            st.op = "GainAbility"
            st.args = [" ".join(args)] if args else []
        rem = _block_remainder(block_lines)
        if rem is not None:
            else_lines = _extract_block(rem)
            if else_lines is not None:
                st.children.append(Step("Else", [], parse_command_block(else_lines)))
        steps.append(st)
        i = j
    return steps


def _extract_block(lines: List[str]) -> Optional[List[str]]:
    """Given lines containing one balanced {...}, return the inner lines."""
    text = "\n".join(lines)
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    for i in range(start, len(text)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1:i].splitlines()
    return None


def _block_remainder(lines: List[str]) -> Optional[List[str]]:
    """Return lines after the first balanced {...} block (e.g. Else part)."""
    text = "\n".join(lines)
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    for i in range(start, len(text)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[i + 1:].splitlines()
    return None


# ---------------------------------------------------------------------------
# Card parsing
# ---------------------------------------------------------------------------

ABILITY_HEAD_RE = re.compile(r"^(Auto|Act|Cont|Effect)(?:\s*:\s*|\s*$)(.*)$")
# [JP518] 原来只认「头 + 冒号」（`^(Auto|Act|Cont|Effect)\s*:\s*(.*)$`），而 CN 数据里有大量
#   **无冒号的裸头**（单独一行 `Effect` / `Auto`，下面跟着 `{ ... }` 块，如 `AOT/S35-082a`、
#   以及 `Clone` 目标卡本身）⇒ 不匹配就被当普通属性行，块体永不送进 `parse_command_block`，
#   于是 `abilities` 为空。⇒ 允许「有冒号」或「行尾即头」两种写法。
#   ⚠ 不能写成 `\s*:?\s*`——那样 `ActivationRequirement` 会被 `Act` 误吞；
#     本式要求头后要么是冒号，要么直接到行尾（可选空白）。


def _parse_ability(kind: str, head: str, body_lines: List[str], macro_lib: Optional[MacroLibrary],
                   card: Card) -> Optional[Ability]:
    kind = kind.lower()
    head = head.strip()
    if kind == "auto":
        # head is trigger; may include cost like 'Encore Discard 1 IsCharacter'
        ab = Ability("auto", head)
    elif kind == "act":
        ab = Ability("act", "Activate")
        # head is the cost spec: e.g. '1 SendSelf Memory', '1 Discard 1 NameEquals X', 'Rest 1 ...'
        ab.cost = _parse_act_cost(head)
    elif kind == "cont":
        ab = Ability("cont", head)  # GiveSelf / GiveAll / Assist / InHand / ...
    else:  # effect (events)
        ab = Ability("effect", "Play")
    ab.body = parse_command_block(body_lines)
    return ab


def _parse_act_cost(head: str) -> List[Step]:
    """Act cost head: e.g. '1 SendSelf Memory' | '1 Discard 1 NameEquals X' | 'Rest 1'. """
    # first token is a number -> PayCost N (from stock)
    parts = head.split()
    steps: List[Step] = []
    i = 0
    if parts and parts[0].isdigit():
        n = int(parts[0])
        if n > 0:
            steps.append(Step("PayStock", [n]))
        i = 1
    # remaining tokens describe additional cost actions
    if i < len(parts):
        rest = parts[i:]
        # e.g. ['SendSelf', 'Memory'] | ['Discard', '1', 'NameEquals', 'X']
        # treat as op + args
        steps.append(Step(rest[0], rest[1:]))
    return steps


def parse_card_block(header: str, lines: List[str], macro_lib: Optional[MacroLibrary]) -> Card:
    card = Card()
    if header.startswith("Character:"):
        card.card_type = TYPE_CHARACTER
        card.card_id = header[len("Character:"):].strip()
    elif header.startswith("Event:"):
        card.card_type = TYPE_EVENT
        card.card_id = header[len("Event:"):].strip()
    elif header.startswith("Climax:"):
        card.card_type = TYPE_CLIMAX
        card.card_id = header[len("Climax:"):].strip()

    # first expand macros in whole block
    if macro_lib is not None:
        lines = _expand_macro_lines(lines, macro_lib)

    i = 0
    n = len(lines)
    pending_ability_head = None
    ability_lines: List[str] = []
    current_kind = None
    last_ability: Optional[Ability] = None   # most recently flushed ability (for Alarm/InMemory markers)

    def flush_ability():
        nonlocal pending_ability_head, ability_lines, current_kind, last_ability
        if pending_ability_head is not None and ability_lines:
            ab = _parse_ability(current_kind, pending_ability_head, ability_lines, macro_lib, card)
            if ab is not None:
                card.abilities.append(ab)
                last_ability = ab
        pending_ability_head = None
        ability_lines = []

    while i < n:
        ln = lines[i]
        stripped = ln.strip()
        if not stripped or stripped.startswith("//"):
            i += 1
            continue

        if stripped == "Alarm":
            # Alarm marker AFTER an auto block: that effect fires ONLY while
            # this card is on top of the clock (replace the trigger)
            flush_ability()
            if last_ability is not None and last_ability.kind == "auto":
                last_ability.trigger = "Alarm"
            i += 1
            continue
        if stripped == "InMemory":
            # InMemory marker AFTER an auto block: that effect fires ONLY while
            # this card is in its owner's memory zone
            flush_ability()
            if last_ability is not None and last_ability.kind == "auto":
                last_ability.memory_only = True
            i += 1
            continue
        if stripped == "EndCard":
            flush_ability()
            break
        if (stripped.startswith("Text ") or stripped.startswith("Text:")) and ln[:1] not in ("\t", " "):
            flush_ability()
            parts = stripped.split(None, 1)
            _apply_attribute(card, "Text", parts[1] if len(parts) > 1 else "")
            i += 1
            continue
        if (stripped.startswith("ActivationRequirement") or stripped.startswith("Requirement")) \
                and ln[:1] not in ("\t", " "):
            flush_ability()
            parts = stripped.split(None, 1)
            _apply_attribute(card, parts[0], parts[1] if len(parts) > 1 else "")
            i += 1
            continue

        # ability headers
        m = ABILITY_HEAD_RE.match(stripped)
        if m:
            if ln[:1] in ("\t", " "):
                # indented ability header (e.g. 'Auto: OnReverseOpponent' nested
                # inside a GainEffect block): keep it inside the enclosing body
                if pending_ability_head is not None:
                    ability_lines.append(ln)
                i += 1
                continue
            flush_ability()
            kind = m.group(1)
            current_kind = kind
            pending_ability_head = m.group(2)
            i += 1
            continue

        # inside ability body?
        if pending_ability_head is not None:
            ability_lines.append(ln)
            i += 1
            continue

        # top-level attributes (space separated: "Name xxx", "Color Y", ...)
        if stripped == "Quick":
            card.is_quick = True
            card.tags.append("Quick")
            i += 1
            continue
        parts = stripped.split(None, 1)
        key = parts[0] if parts else ""
        value = parts[1] if len(parts) > 1 else ""
        # some data files write attributes with a trailing colon: 'Name: X'
        if key.endswith(":"):
            key = key[:-1]
        if key in ("Name", "Color", "Level", "Cost", "Power", "Soul", "Trigger",
                   "Trait1", "Trait2", "Trait3", "Trait4", "Combo", "Text", "Image",
                   "Requirement", "ActivationRequirement", "Backup"):
            _apply_attribute(card, key, value)
            i += 1
            continue
        # unknown top-level line: ignore
        i += 1

    flush_ability()
    return card


def _expand_macro_lines(lines: List[str], macro_lib: MacroLibrary) -> List[str]:
    out: List[str] = []
    for ln in lines:
        m = MACRO_RE.match(ln)
        if m:
            sub = macro_lib.expand(m.group(1), _parse_macro_args(m.group(2)))
            if sub is not None:
                if ln[:1] in ("\t", " ") and sub \
                        and re.match(r"^(Auto|Act|Cont|Effect)\s*:", sub[0].strip()):
                    # a macro whose body starts with an ability header (e.g.
                    # *HandEncoreTrait(...)) used INSIDE another block (GainEffect):
                    # rewrite it as a 'GainAbility <head>' command so the ability
                    # header does not break out of the enclosing block.
                    m2 = re.match(r"^(?:Auto|Act|Cont|Effect)\s*:\s*(.*)$", sub[0].strip())
                    trig = m2.group(1) if m2 else sub[0].strip()
                    out.append("\tGainAbility " + trig)
                    for s2 in sub[1:]:
                        s = s2.strip()
                        if s in ("{", "}"):
                            out.append("\t" + s)
                        # drop Text/Tag lines inside the block
                    continue
                if ln[:1] not in ("\t", " "):
                    # top-level macro: its body is written indented inside the
                    # macro library, strip one leading tab so ability headers
                    # (e.g. 'Cont: GiveSelf') are recognized as card-level
                    sub = [s[1:] if s.startswith("\t") else s for s in sub]
                out.extend(sub)
                continue
            # macro not found: keep tag line (will be ignored later or treated as tag)
        out.append(ln)
    return out


def _apply_attribute(card: Card, key: str, value: str):
    if key == "Name":
        card.name = value
    elif key == "Color":
        card.color = value.strip()
    elif key == "Level":
        card.level = int(value) if value.isdigit() else 0
    elif key == "Cost":
        card.cost = int(value) if value.isdigit() else 0
    elif key == "Power":
        card.power = int(value) if value.isdigit() else 0
    elif key == "Soul":
        card.soul = int(value) if value.isdigit() else 1
    elif key == "Trigger":
        for icon in re.split(r"[|,]", value):
            icon = icon.strip()
            mapped = TRIGGER_MAP.get(icon)
            if mapped:
                card.triggers.append(mapped)
            # keep the raw icon name so soul-mark counting can distinguish
            # 'Soul' (1) from 'DoubleSoul' (2)
            if icon and icon not in card.trigger_icons:
                card.trigger_icons.append(icon)
    elif key.startswith("Trait"):
        card.traits.append(value)
    elif key == "Combo":
        card.combo = value
    elif key == "Text":
        # 数据中的字面 '\n' → 真实换行（详情弹窗/卡面文本正确换行显示；
        # jp_effect 解析会剥除全部空白，不受影响）
        value = value.replace("\\n", "\n")
        if card.text:
            card.text += ("" if value.startswith("\n") else " ") + value
        else:
            card.text = value
    elif key == "Image":
        card.image = value
    elif key == "Requirement":
        card.requirement = value
    elif key == "ActivationRequirement":
        card.activation_requirement = value
    elif key == "Backup":
        # Backup X  OR  Backup X Level Y
        # WS rule: the backup's required player level is its printed level
        # (e.g. "Backup 3000" on a level-2 card needs player level >= 2).
        # English data omits the Level token, so fall back to the card's own
        # level when 'Backup X Level Y' is not given.
        parts = value.split()
        try:
            p = int(parts[0])
            if len(parts) >= 3 and parts[1] == "Level":
                lv = int(parts[2])
            else:
                lv = card.level
            card.backup = (p, lv, None)
        except (ValueError, IndexError):
            pass


def parse_card_data(path: str, macro_lib: Optional[MacroLibrary] = None) -> Dict[str, Card]:
    """Parse a CardData.txt file into {card_id: Card}."""
    cards: Dict[str, Card] = {}
    clones: Dict[str, str] = {}     # clone_id -> target_id
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        raw = f.read()
    # 容错：本地数据个别卡号行双冒号（如 'Event:: SMP/W60-096'）→ 归一为单冒号，
    # 否则 card_id 会带 ': ' 前缀（污染 set code/系列归类）
    raw = re.sub(r"(?m)^(Character|Event|Climax)::\s*", r"\1: ", raw)
    # split by card header lines
    blocks = re.split(r"(?m)^(Character:|Event:|Climax:)", raw)
    # blocks[0] is preamble; then header, body, header, body...
    for i in range(1, len(blocks) - 1, 2):
        header = blocks[i] + blocks[i + 1].splitlines()[0]
        body_start = blocks[i + 1].find("\n")
        body = blocks[i + 1][body_start:].splitlines() if body_start != -1 else []
        card = parse_card_block(header, body, macro_lib)
        # 'Clone <id>' / 'Copy <id>' cards have no Name/body: record the reference
        for ln in body:
            s = ln.strip()
            if s.startswith("Clone ") or s.startswith("Copy "):
                clones[card.card_id] = s.split(None, 1)[1].strip()
                break
        cards[card.card_id] = card
    # resolve clones: a clone is the full definition of its target card
    # (needed because clone cards appear in official decks and can be played)
    for cid, target in clones.items():
        src = cards.get(target)
        if src is None:
            continue
        dst = Card()
        dst.card_id = cid
        dst.card_type = src.card_type
        dst.name = src.name
        dst.color = src.color
        dst.level = src.level
        dst.cost = src.cost
        dst.power = src.power
        dst.soul = src.soul
        dst.traits = list(src.traits)
        dst.triggers = list(src.triggers)
        dst.combo = src.combo
        dst.abilities = src.abilities
        dst.text = src.text
        dst.tags = list(src.tags)
        dst.requirement = src.requirement
        dst.activation_requirement = src.activation_requirement
        dst.backup = src.backup
        dst.early_play = src.early_play
        dst.is_quick = src.is_quick
        dst.aliases = list(src.aliases)
        cards[cid] = dst
    return apply_card_id_fix(cards)


def load_all_card_data(data_dirs: List[str], macro_lib: Optional[MacroLibrary] = None) -> Dict[str, Card]:
    """Load CardData.txt from multiple directories. Later dirs override earlier ids."""
    all_cards: Dict[str, Card] = {}
    for d in data_dirs:
        path = os.path.join(d, "CardData.txt")
        if os.path.isfile(path):
            try:
                cards = parse_card_data(path, macro_lib)
                all_cards.update(cards)
            except Exception as e:
                print(f"[parser] failed {path}: {e}")
    return all_cards


# ---------------------------------------------------------------------------
# 卡号修正（EN/CN 本地数据前缀错误）
# ---------------------------------------------------------------------------
# 背景：本地「Love Live Miracle Live」W109 卡盒把整盒卡错误标成 LSF 前缀
# （官网正确编号是 SIL/SIS/SIN/SIP/W109-xxx，仅 048/048R 为真 LSF）。
# 映射 jp_data/card_id_fix.json 由官网数据构建（编号规则），加载时统一修正。
_FIX_CACHE = None


def load_card_id_fix() -> Dict[str, str]:
    """读 jp_data/card_id_fix.json：{错误卡号: 正确卡号}（带缓存）。"""
    global _FIX_CACHE
    if _FIX_CACHE is None:
        _FIX_CACHE = {}
        try:
            path = app_path("jp_data", "card_id_fix.json")
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as f:
                    _FIX_CACHE = json.load(f) or {}
        except Exception:
            pass
    return _FIX_CACHE


def apply_card_id_fix(cards: Dict[str, Card]) -> Dict[str, Card]:
    """按修正映射重命名解析出的卡号。目标编号已被同文件占用时：
    同名（本地重复收录同一张卡，如ミラクルライブ！同时在 068/139）→ 覆盖；
    不同名（真冲突）→ 放弃修正还原原键。"""
    fix = load_card_id_fix()
    if not fix:
        return cards
    for cid in list(cards):
        new = fix.get(cid)
        if new and new != cid:
            card = cards.pop(cid)
            card.card_id = new
            old = cards.get(new)
            if old is not None and old.name != card.name:
                cards[cid] = card
                continue
            cards[new] = card
    return cards


# ---------------------------------------------------------------------------
# Deck parsing
# ---------------------------------------------------------------------------

def parse_deck_file(path: str) -> List[str]:
    """Deck file: one card id per line (50 lines)."""
    ids = []
    with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
        for ln in f:
            sid = ln.strip()
            if sid:
                ids.append(sid)
    return ids
