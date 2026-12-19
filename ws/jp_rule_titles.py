# -*- coding: utf-8 -*-
"""官网デッキ構築ルール 5.1「タイトルに対応する作品番号の組み合わせ」数据。

来源：https://ws-tcg.com/rules/deck_rule/ デッキ構築ルール ver1.137（2026-07）。
作品番号 = 卡牌编号前缀（如 SFN/S136-001 的 SFN）。同一タイトル下的多个作品番号
的卡可以互相混组（ネオスタンダード構築/タイトル構築）。

修正说明（以官网 filter-options 的 expansion 名/卡前缀为准）：
- 规则表 PDF 存在笔误/简写，用官网 filter 正式名修正：
  * 「ラブライブ！」(LNJ,LSF,SIN) 行 → 「ラブライブ！虹ヶ咲学園スクールアイドル同好会」
    （LNJ 前缀卡 id 315/338/390 的官网 expansion 名；LL 行与 LNJ 行是两个独立 title，
    不可合并）
  * 「ラブライブ！サンシャイン!!」番号 LLS 为规则表笔误，实际卡前缀 LSS → 两个都收录
- 名称补全副标题（プロジェクトセカイ/PSYCHO-PASS/艦これ/無職転生/かぐや様 等）

RULE_CN：多作品番号组的常用中文名（组内各番号 CN 名不一致时作显示汉化）。
手动改名：jp_data/series_rename.json（{原名: 新名}），load 时优先。
"""
from __future__ import annotations
import json
import os
from functools import lru_cache
from typing import Dict, List, Tuple

RULE_TITLES: Dict[str, List[str]] = {
    # ---------------- ヴァイスサイド ----------------
    "ダ・カーポ＆Dal Segno": ["DC", "DC3", "DC4", "DS", "DC5"],
    "リトルバスターズ！": ["LB", "KW", "Klb", "Kkw"],
    "ゼロの使い魔": ["ZM"],
    "魔法少女リリカルなのは": ["NS", "N1", "NV", "NA", "N2", "NR", "ND", "NTA"],
    "らき☆すた": ["LS"],
    "CLANNAD": ["CL", "Kcl", "Kta"],
    "宇宙をかける少女／舞-HiME＆舞-乙HiME": ["SK", "MH"],
    "Phantom -Requiem for the Phantom-": ["PT"],
    "涼宮ハルヒの憂鬱": ["SY", "Ssy"],
    "とある魔術の禁書目録／とある科学の超電磁砲": ["ID", "RG", "Gid"],
    "Angel Beats!／クドわふたー": ["AB", "KW", "Kab", "Hab", "Kkw"],
    "灼眼のシャナ": ["SS"],
    "Rewrite": ["RW", "Krw"],
    "ロボティクス・ノーツ": ["RN"],
    "日常": ["NJ"],
    "DOG DAYS": ["DD"],
    "魔法少女まどか☆マギカ": ["MM", "MR"],
    "戦姫絶唱シンフォギア": ["SG"],
    "ビジュアルアーツ": ["VA"],
    "ビビッドレッド・オペレーション": ["VR"],
    "ラブライブ！": ["LL", "LSF", "SIL"],
    "幻影ヲ駆ケル太陽": ["GT"],
    "ニセコイ": ["NK"],
    "ガールフレンド（仮）": ["GF"],
    "To LOVEる": ["TL"],
    "Charlotte": ["CHA", "Kch"],
    "アイドルマスター シンデレラガールズ": ["IMC"],
    "ご注文はうさぎですか？？": ["GU"],
    "ラブライブ！サンシャイン!!": ["LLS", "LSS", "LSF", "SIS"],
    "カードゲームしよ子": ["CGS", "SI"],
    "BanG Dream!": ["BD", "BDY"],
    "この素晴らしい世界に祝福を！": ["KS", "Sks"],
    "ViVid Strike!": ["VS"],
    "けものフレンズ": ["KMN"],
    "ひなろじ ～from Luck ＆ Logic～": ["HLL"],
    "冴えない彼女の育てかた": ["SHS", "Fsh"],
    "Summer Pockets": ["SMP", "Ksm"],
    "ゆらぎ荘の幽奈さん": ["YSS"],
    "角川スニーカー文庫": ["Snk", "Sks", "Sst", "Ssy", "Snw", "Ssw", "Shh", "Smi",
                           "Sls", "Seo", "Sky", "Ssk", "Ssh", "Shg", "Sfl", "Smc",
                           "Smu", "Sle", "Srm"],
    "「青春ブタ野郎」シリーズ": ["SBY", "Gby"],
    "富士見ファンタジア文庫": ["F35", "Fab", "Fcr", "Fdd", "Fdl", "Fdy", "Ffp",
                               "Fgc", "Fgi", "Fgm", "Fhc", "Fii", "Fil", "Fjk",
                               "Fkd", "Fkk", "Fkm", "Fkn", "Fks", "Fkz", "Fma",
                               "Fmr", "Foo", "Fos", "Foy", "Fra", "Fsa", "Fsh",
                               "Fsi", "Fsl", "Fsp", "Fsr", "Ftr", "Ftt", "Fvd"],
    "カードキャプターさくら": ["CCS"],
    "Key": ["Kab", "Kai", "Kch", "Kcl", "Kdb", "Key", "Khb", "Kka", "Kkw",
            "Klb", "Krw", "Ksm", "Kta"],
    "五等分の花嫁": ["5HY"],
    "ラブライブ！虹ヶ咲学園スクールアイドル同好会": ["LNJ", "LSF", "SIN"],
    # ---------------- シュヴァルツサイド ----------------
    "ペルソナ": ["P3", "P4", "PQ", "P5"],
    "魔界戦記ディスガイア": ["DG"],
    "Fate": ["FS", "FU", "FH", "FZ"],
    "シャイニングシリーズ": ["SE", "SF", "SR"],
    "THE KING OF FIGHTERS": ["KF"],
    "戦国BASARA": ["SB"],
    "アイドルマスター": ["IM", "IAS"],
    "CANAAN": ["CN"],
    "FAIRY TAIL": ["FT"],
    "MELTY BLOOD／空の境界": ["MB", "KK"],
    "探偵オペラ ミルキィホームズ": ["MK", "MK2"],
    "ヱヴァンゲリヲン新劇場版": ["EV"],
    "ブラック★ロックシューター": ["BR"],
    "マクロスシリーズ": ["MF", "MDE"],
    "刀語": ["KG"],
    "物語シリーズ（化物語・偽物語）": ["BM", "NM", "MG"],
    "ギルティクラウン": ["GC"],
    "アクセル・ワールド": ["AW", "Gaw"],
    "ソードアート・オンライン": ["SAO", "Gso"],
    "初音ミク –Project DIVA-": ["PD"],
    "PSYCHO-PASS サイコパス": ["PP"],
    "翠星のガルガンティア": ["GG"],
    "TVアニメ「デビルサバイバー2」": ["DS2"],
    "プリズマ☆イリヤ": ["PI"],
    "うーさーのその日暮らし": ["Woo"],
    "キルラキル": ["KLK"],
    "ログ・ホライズン": ["LH"],
    "艦隊これくしょん –艦これ-": ["KC"],
    "クレヨンしんちゃん": ["CS"],
    "超爆裂異次元メンコバトル ギガントシューター つかさ": ["GST"],
    "テラフォーマーズ": ["TF"],
    "進撃の巨人": ["AOT"],
    "スクールガールストライカーズ": ["SGS"],
    "ぷよぷよ": ["PY"],
    "おそ松さん": ["OMS"],
    "境界のRINNE": ["KR"],
    "キズナイーバー": ["KI"],
    "Re:ゼロから始める異世界生活": ["RZ"],
    "チェインクロニクル ～ヘクセイタスの閃～": ["CC"],
    "STAR WARS": ["SW", "Dsw"],
    "天元突破グレンラガン": ["GL"],
    "Fate/Apocrypha": ["APO"],
    "ダーリン・イン・ザ・フランキス": ["FXX"],
    "アニメーション映画『GODZILLA』": ["GZL"],
    "ソードアート・オンライン オルタナティブ ガンゲイル・オンライン": ["GGO", "Ggg"],
    "少女☆歌劇 レヴュースタァライト": ["RSL"],
    "ノーゲーム・ノーライフ": ["NGL"],
    "アイドルマスター ミリオンライブ！": ["IMS", "IAS"],
    "STEINS;GATE": ["STG"],
    "オーバーロード": ["OVL"],
    "ゴブリンスレイヤー": ["GBS", "GA04"],
    "ジョジョの奇妙な冒険": ["JJ"],
    "転生したらスライムだった件": ["TSK"],
    "Fate/Grand Order（アニメ）": ["FGO"],
    "グリザイアシリーズ": ["GRI"],
    "新サクラ大戦": ["SKR"],
    "痛いのは嫌なので防御力に極振りしたいと思います。": ["BFR"],
    "かぐや様は告らせたい ~天才たちの恋愛頭脳戦~": ["KGL"],
    "無職転生 ～異世界行ったら本気だす～": ["MTI"],
    "D_CIDE TRAUMEREI": ["DCT"],
    "ダンジョンに出会いを求めるのは間違っているだろうか": ["DDM", "GA10"],
    "MARVEL": ["MAR", "Dmv"],
    "プロジェクトセカイ カラフルステージ！ feat. 初音ミク": ["PJS"],
    "東京リベンジャーズ": ["TRV"],
    "PIXAR": ["PXR", "Dpx", "MRp"],
    "アズールレーン": ["AZL"],
    "チェンソーマン": ["CSM"],
    "ありふれた職業で世界最強": ["ARI"],
    "D4DJ": ["DJ"],
    "Disney100": ["Dmv", "Dsw", "Dpx", "Dds"],
    "パズル＆ドラゴンズ": ["PAD"],
    "SPY×FAMILY": ["SPY"],
    "電撃文庫": ["G86", "Gas", "Gaw", "Gbb", "Gbc", "Gbd", "Gbl", "Gby", "Gc3",
                "Gdc", "Gdr", "Gds", "Gdy", "Gem", "Gfq", "Gga", "Ggh", "Ggg",
                "Ggu", "Ghh", "Ghm", "Gid", "Giy", "Gkb", "Gkl", "Gkm", "Glt",
                "Gmf", "Gmm", "Gmr", "Gms", "Gnh", "Gnm", "Gns", "Gny", "Goi",
                "Gok", "Gom", "Gos", "Grk", "Gsb", "Gsc", "Gsd", "Gsk", "Gso",
                "Gsp", "Gsr", "Gss", "Gtd", "Gyf"],
    "【推しの子】": ["OSK"],
    "リアセカイ": ["RSK"],
    "葬送のフリーレン": ["SFN"],
    "Disney": ["Dds", "MRd"],
    "ミラー・ウォリアーズ": ["MRd", "MRp"],
    # ---------------- ノイエサイド ----------------
    "神様になった日": ["DBG", "Kdb"],
    "ラブライブ！スーパースター!!": ["LSP", "LSF", "SIP"],
    "ホロライブプロダクション": ["HOL"],
    "ゾンビランドサガ": ["ZLS"],
    "小林さんちのメイドラゴン": ["KMD"],
    "ヘブンバーンズレッド": ["HBR", "Khb", "Hab"],
    "リコリス・リコイル": ["LRC"],
    "ウマ娘 プリティーダービー": ["UMA"],
    "ぼっち・ざ・ろっく！": ["BTR"],
    "幻日のヨハネ -SUNSHINE in the MIRROR-": ["YHN"],
    "アリス・ギア・アイギス": ["AGS"],
    "ラブライブ！スクールアイドルフェスティバル2": ["SIL", "SIS", "SIN", "SIP", "LSF"],
    "あやかしトライアングル": ["AYT"],
    "ブルーアーカイブ": ["BAV"],
    "ゆるキャン△": ["YRC"],
    "キャプテン翼": ["CTB"],
    "ラブライブ！蓮ノ空女学院スクールアイドルクラブ": ["LHS"],
    "甘神さんちの縁結び": ["AMG"],
    "学園アイドルマスター": ["GIM"],
    "あおぎり高校": ["AOH"],
    "負けヒロインが多すぎる！": ["MKI"],
    "きんいろモザイク": ["KMS"],
    "VIRTUAL GIRL": ["VRG", "BDY"],
    "anemoi": ["ANM"],
    "ブラウンダスト2": ["BRD"],
    "るろうに剣心 －明治剣客浪漫譚－": ["RKN"],
    "勝利の女神：NIKKE": ["NIK"],
    "ダンダダン": ["DDD"],
    "ガールズバンドクライ": ["GCR"],
    "怪獣８号": ["KJ8"],
    "『テイルズ オブ』シリーズ": ["TAL"],
    "東方Project": ["THP"],
    "GA文庫": ["GA%02d" % i for i in range(1, 20)],
    "グランブルーファンタジー": ["GBF"],
    "魔法少女ノ魔女裁判": ["MJS"],
}

# 多作品番号组（组内各番号 CN 名不一致）的常用中文显示名；单番号组自动用 CN 名。
RULE_CN: Dict[str, str] = {
    "ラブライブ！": "Love Live!",
    "ラブライブ！サンシャイン!!": "Love Live! Sunshine!!",
    "ラブライブ！虹ヶ咲学園スクールアイドル同好会": "Love Live! 虹咲学园",
    "ラブライブ！スーパースター!!": "Love Live! SuperStar!!",
    "ラブライブ！スクールアイドルフェスティバル2": "Love Live! 学园偶像祭2",
    "ラブライブ！蓮ノ空女学院スクールアイドルクラブ": "Love Live! 莲之空",
    "電撃文庫": "电击文库",
    "GA文庫": "GA文库",
    "富士見ファンタジア文庫": "富士见文库",
    "角川スニーカー文庫": "角川Sneaker文库",
    "ペルソナ": "女神异闻录",
    "マクロスシリーズ": "超时空要塞系列",
    "物語シリーズ（化物語・偽物語）": "物语系列",
    "ソードアート・オンライン": "刀剑神域",
    "ソードアート・オンライン オルタナティブ ガンゲイル・オンライン": "刀剑神域外传 GGO",
    "シャイニングシリーズ": "光明系列",
    "ゴブリンスレイヤー": "哥布林杀手",
    "ダンジョンに出会いを求めるのは間違っているだろうか": "在地下城寻求邂逅是否搞错了什么",
    "Angel Beats!／クドわふたー": "Angel Beats!/Kud Wafter",
    "リトルバスターズ！": "Little Busters!",
    "魔法少女まどか☆マギカ": "魔法少女小圆",
    "涼宮ハルヒの憂鬱": "凉宫春日的忧郁",
    "とある魔術の禁書目録／とある科学の超電磁砲": "魔法禁书目录／某科学的超电磁炮",
    "MELTY BLOOD／空の境界": "MELTY BLOOD／空之境界",
    "探偵オペラ ミルキィホームズ": "侦探歌剧 少女福尔摩斯",
    "この素晴らしい世界に祝福を！": "为美好的世界献上祝福！",
    "冴えない彼女の育てかた": "路人女主的养成方法",
    "ヘブンバーンズレッド": "绯染天空",
    "神様になった日": "成神之日",
    "カードゲームしよ子": "卡牌游戏同好会",
    "ダ・カーポ＆Dal Segno": "初音岛＆Dal Segno",
    "魔法少女リリカルなのは": "魔法少女奈叶",
    "宇宙をかける少女／舞-HiME＆舞-乙HiME": "穿越宇宙的少女／舞-HiME＆舞-乙HiME",
    "アイドルマスター": "偶像大师",
    "アイドルマスター ミリオンライブ！": "偶像大师 百万现场",
    "アイドルマスター シンデレラガールズ": "偶像大师 灰姑娘女孩",
    "学園アイドルマスター": "学园偶像大师",
    "VIRTUAL GIRL": "Virtual Girl",
    "Disney100": "Disney100",
    "Disney": "Disney",
    "ミラー・ウォリアーズ": "Mirror Warriors",
}

from . import app_path

_RENAME_PATH = app_path("jp_data", "series_rename.json")
_DEFAULT_PATH = app_path("jp_data", "jp_rule_titles.json")


def _prefix_index(titles: Dict[str, List[str]]) -> Dict[str, List[str]]:
    """作品番号(大写) -> [所属规则 title 名]（多归属番号列出全部）。"""
    idx: Dict[str, List[str]] = {}
    for t, pfs in titles.items():
        for p in pfs:
            idx.setdefault(p.upper(), []).append(t)
    return idx


@lru_cache(maxsize=4)
def load_rule_titles(path: str = "") -> Tuple[Dict[str, List[str]],
                                               Dict[str, List[str]]]:
    """读 jp_data/jp_rule_titles.json（可手动修正）；缺失/损坏回退内置数据。
    返回 (titles: {title: [作品番号]}, prefix2titles: {番号大写: [title名]})。
    结果带缓存（json 被手动修改后需重启进程生效）。"""
    if not path:
        path = _DEFAULT_PATH
    titles = None
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                titles = json.load(f).get("titles")
        except Exception:
            pass
    if not titles:
        titles = RULE_TITLES
    return titles, _prefix_index(titles)


def save_rule_titles(path: str = "") -> str:
    """把内置规则表落盘为 jp_data/jp_rule_titles.json（供手动修正/审计）。"""
    if not path:
        path = _DEFAULT_PATH
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"titles": RULE_TITLES}, f, ensure_ascii=False, indent=0)
    return path


@lru_cache(maxsize=1)
def load_series_rename() -> Dict[str, str]:
    """读 jp_data/series_rename.json（{原名: 新名}，手动改名）；无返回空。"""
    if os.path.isfile(_RENAME_PATH):
        try:
            with open(_RENAME_PATH, encoding="utf-8") as f:
                return json.load(f) or {}
        except Exception:
            pass
    return {}


def save_series_rename(mapping: Dict[str, str], path: str = "") -> str:
    """写 jp_data/series_rename.json（清空时写 {}）。"""
    if not path:
        path = _RENAME_PATH
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(mapping, f, ensure_ascii=False, indent=1)
    load_series_rename.cache_clear()
    return path


def series_display_name(rule_name: str) -> str:
    """系列显示名：手动改名 > 汉化表 > 规则名原文。"""
    rn = load_series_rename().get(rule_name, "")
    if rn:
        return rn
    return RULE_CN.get(rule_name, rule_name)


if __name__ == "__main__":
    titles, idx = load_rule_titles()
    print("title 数:", len(titles), " 作品番号数:", len(idx))
    multi = [t for t, p in titles.items() if len(p) > 1]
    print("多番号（可混组）title:", len(multi))
    for p in ("LL", "LNJ", "LSS", "LLS", "LSF", "SIL", "FS", "FU", "P3", "Gso",
              "KW", "IMC", "LHS", "NIK", "RZ", "SFN"):
        print("  %-5s -> %s" % (p, idx.get(p.upper())))
    p = save_rule_titles()
    print("saved:", p)
