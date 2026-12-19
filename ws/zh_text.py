# -*- coding: utf-8 -*-
"""卡牌效果文本的中文显示支持（NIK-108）。

## 背景
日文卡（jp 池 `jp_data/*.json`）的 `text` 是日文原文；而**同一个卡号**往往在 EN/CN 池
（`_cards_en`，39990 张）里带着现成的中文效果文本。实测：jp 池 20778 张中，
**同卡号交集 7733 张（37.2%）**，其中**确实是中文的 5401 张（占 jp 池 26.0%）**
（其余 30% 交集文本是英文，英文版卡池的文本不能当中文用）。

本模块提供 A 路线：**复用现成中文原文**（零翻译成本、零语义风险）。

## 对外接口
* `zh_text_for(card_id)` —— 该卡号的中文效果文本（无则 None）。结果带缓存。
* `is_chinese(text)` —— 判定是否"中文效果文本"（汉字够多且假名占比极低）。
* `to_simplified(text)` —— 繁体→简体。优先 `zhconv`（若环境安装），否则用内置
  WS 术语表 + 常用简繁字表（免安装、离线可用）。
* `coverage_stats()` —— 覆盖率统计（供探针/自检使用）。

## 字形策略
EN/CN 池文本**简繁混杂**（同一批卡里两种都有）⇒ 默认统一转简体；
`to_simplified` 在没装 `zhconv` 时用内置表，转换质量对**游戏文本**足够
（术语高度重复，且内置表已含全部 WS 术语）。
"""
import re
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# 中文判定
# ---------------------------------------------------------------------------
_KANA = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
_CJK = re.compile(r"[\u4e00-\u9fff]")


def is_chinese(text: str) -> bool:
    """是否「中文」效果文本：汉字 >= 4 且假名占比极低。

    EN/CN 池同时含**英文卡**（英文版文本）与中文卡 —— 英文文本若只看"有无汉字"
    会被误判（卡名保留日文时会带少量汉字），故同时看假名比例。
    """
    if not text or not text.strip():
        return False
    kana = len(_KANA.findall(text))
    cjk = len(_CJK.findall(text))
    return cjk >= 4 and kana <= max(2, int(cjk * 0.15))


# ---------------------------------------------------------------------------
# 繁→简：WS 术语表（优先整词替换，避免逐字转换把术语拆坏）
# ---------------------------------------------------------------------------
_TERMS: Tuple[Tuple[str, str], ...] = (
    ("回憶區", "回忆区"), ("回憶", "回忆"),
    ("休息室", "休息室"), ("控え室", "休息室"),
    ("能量區", "能量区"), ("能量", "能量"),
    ("時計區", "时钟区"), ("時計", "时钟"),
    ("等級區", "等级区"), ("等級", "等级"),
    ("高潮區", "高潮区"), ("高潮卡", "高潮卡"),
    ("名場面", "名场面"), ("觸發標記", "触发标记"), ("觸發", "触发"),
    ("戰鬥力", "战斗力"), ("力量", "力量"),
    ("戰鬥對手", "战斗对手"), ("戰鬥中", "战斗中"), ("戰鬥", "战斗"),
    ("倒置", "倒置"), ("橫置", "横置"), ("縱置", "竖置"), ("重置", "重置"),
    ("回合中", "回合中"), ("那個回合", "那个回合"), ("這個回合", "这个回合"),
    ("對手", "对手"), ("對方", "对方"), ("自己", "自己"), ("玩家", "玩家"),
    ("角色", "角色"), ("卡片", "卡片"), ("這張卡", "这张卡"), ("那張卡", "那张卡"),
    ("手牌", "手牌"), ("牌組", "牌组"), ("牌庫", "牌库"),
    ("舞台", "舞台"), ("前列", "前列"), ("後列", "后排"), ("後排", "后排"),
    ("選擇", "选择"), ("放置", "放置"), ("加入", "加入"), ("回到", "回到"),
    ("休息室的", "休息室的"), ("作為", "作为"), ("視為", "视为"),
    ("獲得", "获得"), ("失去", "失去"), ("給予", "给予"),
    ("複數", "复数"), ("每", "每"), ("張", "张"), ("枚", "张"),
    ("記憶", "记忆"), ("經驗", "经验"), ("應援", "应援"), ("助太刀", "助太刀"),
    ("再演", "再演"), ("安可", "安可"), ("聯動", "联动"), ("集中", "集中"),
    ("如果", "如果"), ("的話", "的话"), ("並且", "并且"), ("然後", "然后"),
    ("此時", "此时"), ("直到", "直到"), ("為止", "为止"),
    ("可以", "可以"), ("必須", "必须"), ("不能", "不能"), ("不會", "不会"),
    ("已經", "已经"), ("全部", "全部"), ("其他", "其他"), ("各自", "各自"),
    ("與", "与"), ("或", "或"), ("和", "和"), ("的", "的"),
)

# 常用简繁差异字（逐字兜底；覆盖 WS 文本高频字）
_CHAR_PAIRS = (
    "這这 個个 們们 來来 時时 後后 區区 場场 體体 麼么 樣样 對对 擊击 戰战 鬥斗 "
    "條条 約约 準准 種种 積积 稱称 競竞 導导 寶寶 夢梦 獎奖 夠够 塊块 壓压 屬属 島岛 "
    "歲岁 屆届 崗岗 嶺岭 幀帧 彈弹 癢痒 盡尽 奧奥 媽妈 娛娱 嬌娇 億亿 儀仪 儉俭 兒儿 "
    "黨党 內内 兩两 冊册 凍冻 凱凯 刪删 剛刚 創创 劃划 劍剑 勁劲 勞劳 勢势 勵励 勸劝 "
    "區区 匯汇 卻却 厭厌 厲厉 參参 叢丛 吳吴 吶呐 嗚呜 嚇吓 嚴严 囑嘱 團团 圖图 圓圆 "
    "壇坛 壞坏 壟垄 壯壮 壽寿 夢梦 夾夹 奪夺 奮奋 婦妇 嫗妪 孫孙 學学 實实 審审 寫写 "
    "寬宽 對对 導导 將将 專专 尋寻 對对 尷尴 屆届 層层 崗岗 巔巅 幣币 幫帮 幾几 廢废 "
    "廟庙 廠厂 廳厅 張张 彈弹 彙汇 徹彻 從从 復复 徵征 恆恒 戀恋 戶户 拋抛 掃扫 掛挂 "
    "採采 揀拣 換换 揚扬 損损 搖摇 搶抢 撲扑 擔担 據据 擠挤 擬拟 擴扩 攔拦 擇择 擊击 "
    "攜携 攝摄 攤摊 敗败 敵敌 數数 斃毙 斷断 無无 舊旧 時时 暢畅 曆历 書书 會会 東东 "
    "極极 構构 槍枪 標标 樣样 樞枢 橋桥 機机 橫横 檔档 檢检 櫃柜 欄栏 權权 歡欢 歐欧 "
    "歲岁 歷历 歸归 殘残 殺杀 毀毁 氣气 決决 沒没 沖冲 淨净 涼凉 淚泪 淺浅 測测 渾浑 "
    "溝沟 滅灭 滯滞 滿满 漁渔 漢汉 潔洁 澀涩 濁浊 濃浓 濕湿 濟济 濤涛 瀉泻 瀾澜 為为 "
    "無无 煙烟 熱热 營营 燦灿 爐炉 爭争 爺爷 爾尔 牆墙 犧牺 狀状 狹狭 獨独 獲获 獻献 "
    "現现 環环 產产 異异 疊叠 瘋疯 療疗 癡痴 發发 皺皱 監监 盤盘 眾众 矯矫 碼码 確确 "
    "礙碍 禮礼 稅税 穩稳 窮穷 竄窜 筆笔 節节 範范 築筑 簡简 簽签 籠笼 粵粤 糧粮 紀纪 "
    "級级 費费 張张 應应 當当 與与 為为 將将 無无 點点 選选 擇择 發发 動动 結结 "
    "數数 傷伤 憶忆 強强 於于 還还 觀观 會会 從从 們们 內内 兩两 並并 產产 親亲 "
    "語语 話话 說说 讀读 寫写 讓让 認认 為为 計计 記记 訓训 討讨 論论 議议 護护 "
    "規规 則则 範范 圍围 團团 圖图 國国 園园 圓圆 聖圣 聲声 聯联 聽听 職职 腦脑 "
    "腳脚 臉脸 舉举 舊旧 蓋盖 藝艺 藥药 處处 號号 裝装 複复 見见 觀观 覺觉 覽览 "
    "規规 視视 訊讯 註注 詞词 譯译 變变 貝贝 責责 買买 賣卖 質质 車车 軍军 較较 "
    "輛辆 輪轮 轉转 載载 輕轻 輩辈 邊边 過过 達达 遺遗 選选 遺遗 還还 部部 鄉乡 "
    "醫医 釋释 鐘钟 錢钱 長长 閉闭 開开 關关 陽阳 陰阴 陳陈 隨随 難难 電电 靜静 "
    "頁页 頂顶 順顺 須须 頭头 顏颜 願愿 類类 風风 飛飞 飯饭 餘余 館馆 馬马 驗验 "
    "體体 髮发 鬥斗 魯鲁 鮮鲜 鳥鸟 鹽盐 麗丽 黃黄 黨党 齊齐 齒齿 龍龙 龜龟 "
    "麼么 麼么 們们 妳你 牠它 藉借 佈布 僱雇 儘尽 兇凶 剋克 剷铲 勳勋 廁厕 廈厦 "
    "參参 叡睿 嘆叹 嚐尝 囑嘱 壩坝 妒妒 嫵妩 寢寝 實实 寧宁 寛宽 對对 峯峰 巔巅 "
    "帥帅 帶带 幾几 廬庐 廚厨 徹彻 恆恒 慚惭 慶庆 憐怜 戲戏 掛挂 揀拣 揚扬 搖摇 "
    "搗捣 損损 搶抢 摻掺 撐撑 撈捞 撫抚 撲扑 擔担 據据 擠挤 擬拟 擴扩 擺摆 攝摄 "
    "攤摊 敗败 敵敌 斃毙 斷断 旂旗 時时 暢畅 曆历 書书 樸朴 樓楼 標标 樞枢 樣样 "
    "樹树 橋桥 機机 橫横 檢检 檯台 櫃柜 權权 歡欢 歐欧 歲岁 歷历 殺杀 毀毁 氣气 "
    "決决 沒没 沖冲 溝沟 滅灭 滯滞 滿满 漁渔 漢汉 潔洁 澀涩 濁浊 濃浓 濕湿 濟济 "
    "濤涛 瀉泻 瀋沈 瀾澜 為为 烏乌 無无 煙烟 熱热 熾炽 營营 燦灿 爐炉 爭争 爺爷 "
    "爾尔 牆墙 犧牺 狀状 狹狭 獲获 獸兽 獻献 玨珏 現现 環环 產产 畢毕 異异 疊叠 "
    "瘋疯 療疗 癡痴 發发 皺皱 監监 蓋盖 盤盘 眾众 睏困 矯矫 硃朱 碼码 確确 礙碍 "
    "禮礼 稅税 穩稳 窮穷 竄窜 筆笔 節节 範范 築筑 簡简 簽签 籠笼 粵粤 糧粮 紀纪 "
    "紅红 純纯 紙纸 素素 索索 級级 納纳 紋纹 紐纽 純纯 絕绝 統统 絲丝 經经 綜综 "
    "綠绿 維维 綱纲 網网 綴缀 綻绽 緊紧 緒绪 線线 緣缘 編编 緩缓 練练 縛缚 縣县 "
    "縮缩 總总 績绩 繁繁 織织 繕缮 繞绕 繪绘 繼继 續续 纏缠 罰罚 罷罢 羅罗 聖圣 "
    "聞闻 聯联 聰聪 聲声 職职 聽听 肅肃 脅胁 脈脉 腳脚 脫脱 脹胀 臉脸 臨临 舉举 "
    "舊旧 艙舱 艦舰 艱艰 蓋盖 藝艺 藥药 蘇苏 號号 蟲虫 衝冲 補补 裝装 裡里 褲裤 "
    "襲袭 覆覆 見见 規规 視视 親亲 覺觉 觀观 計计 訂订 討讨 訓训 記记 訟讼 設设 "
    "許许 訴诉 診诊 註注 評评 詞词 試试 詩诗 話话 該该 詳详 認认 語语 誠诚 誤误 "
    "說说 誰谁 課课 調调 談谈 請请 論论 諒谅 諮咨 諾诺 謀谋 講讲 謝谢 謠谣 證证 "
    "識识 譜谱 警警 議议 護护 讀读 變变 讚赞 貝贝 負负 財财 責责 貨货 貧贫 購買 "
    "費费 資资 賓宾 賞赏 賠赔 賢贤 賣卖 質质 賬账 賭赌 購购 賽赛 贈赠 贊赞 贏赢 "
    "贛赣 赤赤 走zǒu 趕赶 趙赵 趨趋 跡迹 踐践 躍跃 車车 軌轨 軍军 軒轩 軟软 較较 "
    "載载 輔辅 輕轻 輛辆 輝辉 輩辈 輪轮 輯辑 輸输 轉转 轟轰 農农 迴回 連连 週周 "
    "進进 遊游 運运 過过 達达 違违 遠远 適适 選选 遺遗 邁迈 還还 邊边 邏逻 郵邮 "
    "鄉乡 鄭郑 醜丑 醫医 釀酿 釋释 里里 重zhòng 野野 量量 金金 針针 釘钉 釣钓 "
    "釦扣 鈴铃 銀银 銅铜 銷销 鋼钢 錄录 錘锤 錢钱 錦锦 錫锡 錯错 練练 鍋锅 鍵键 "
    "鍾钟 鎖锁 鏈链 鏡镜 鐘钟 鐵铁 鑄铸 鑑鉴 長长 門门 閉闭 開开 閏闰 閑闲 間间 "
    "閘闸 閣阁 閱阅 闆板 闊阔 關关 闡阐 隊队 階阶 隨随 險险 隱隐 雜杂 雞鸡 離离 "
    "難难 雲云 電电 需需 靜静 非非 面面 韓韩 音音 頁页 頂顶 項项 順顺 須须 預预 "
    "頑顽 領领 頻频 題题 額额 願愿 類类 顧顾 顯显 風风 飛飞 飯饭 飲饮 飾饰 飽饱 "
    "餅饼 養养 餐餐 館馆 首首 香香 馬马 駐驻 駕驾 騎骑 驚惊 驗验 骨骨 體体 高高 "
    "髮发 鬥斗 魚鱼 魯鲁 鮮鲜 鳴鸣 鴨鸭 鴻鸿 鵝鹅 鷹鹰 鹹咸 麗丽 麥麦 黃黄 點点 "
    "黨党 齊齐 齒齿 龍龙 龜龟 龐庞"
)

_CHAR_MAP: Dict[int, str] = {}
for _pair in _CHAR_PAIRS.split():
    if len(_pair) == 2:
        _CHAR_MAP[ord(_pair[0])] = _pair[1]


def _convert(text: str) -> str:
    """真正的繁→简转换：优先 zhconv，否则内置术语表 + 字表。"""
    try:
        import zhconv                                        # type: ignore
        return zhconv.convert(text, "zh-cn")
    except Exception:
        pass
    out = text
    for trad, simp in _TERMS:
        if trad != simp and trad in out:
            out = out.replace(trad, simp)
    return out.translate(_CHAR_MAP)


_NAME_SET: Optional[set] = None
_QUOTE_RX = re.compile(r"[「『][^」』]{1,60}[」』]")
# [NIK-111] 引号字符保护：zhconv 会把 「」『』 转成弯引号（用户报告正文里多出 `'`）
_QUOTE_CHARS = (("「", "\x01"), ("」", "\x02"), ("『", "\x03"), ("』", "\x04"))
_BR_RX = re.compile(r"(?:<br\s*/?>)+", re.I)
_NL_RX = re.compile(r"\s*\n+\s*")
_SP_RX = re.compile(r"[ \t\u3000]{2,}")


def flatten_text(text: str) -> str:
    """把卡面文本压成**单段连续文本**（`\\n` / `<br>` → 空格）。

    用户口径：效果文本不要换行 —— 内嵌『…』的内层能力也应在同一段里。
    """
    if not text:
        return text
    out = _BR_RX.sub(" ", text)
    out = _NL_RX.sub(" ", out)
    out = _SP_RX.sub(" ", out)
    return out.strip()


# [NIK-112] 能力段切分与去重：EN/CN 池个别卡的 `text` 把**同一段能力写了两遍**
#   （实测 `DCT/S86-025`：jp 卡文与解析出的 abilities 都只有 2 条，但中文原文重复一次）
#   ⇒ 显示层按「【永】/【自】/【起】/【効果】」切段后保序去重。
_ABILITY_SPLIT = re.compile(r"(?=【[永自起効效]】)")


def dedup_ability_text(text: str) -> str:
    """去掉**完全重复**的能力段（保序，只留首次出现）。"""
    if not text:
        return text
    parts = [p for p in _ABILITY_SPLIT.split(text) if p and p.strip()]
    if len(parts) <= 1:
        return text
    seen, out = set(), []
    for _p in parts:
        _key = re.sub(r"\s+", "", _p)
        if _key in seen:
            continue
        seen.add(_key)
        out.append(_p)
    return "".join(out).strip()


def name_set() -> set:
    """卡池全部卡名（日文原名）——用于把引号内的卡名保护起来不被转换。"""
    global _NAME_SET
    if _NAME_SET is None:
        names = set()
        try:
            import ws_client as _C                          # type: ignore
            for pool in (getattr(_C, "_cards_jp", None) or {}, _en_pool()):
                for _c in pool.values():
                    _n = getattr(_c, "name", "") or ""
                    if _n:
                        names.add(_n)
        except Exception:
            pass
        _NAME_SET = names
    return _NAME_SET


# [NIK-169] 官方中文（EN 池导入）**源数据本身的错字**：`NIK/S117-040` 的卡面写成
#   「[横置竖置的这张卡，…]」（正确是「横置」）。全池仅此 1 张，这里做兜底纠错。
_OFFICIAL_FIXES = (
    ("横置竖置的", "横置"),
    ("竖置横置的", "竖置"),
    ("横置横置的", "横置"),
    ("竖置竖置的", "竖置"),
)


def _fix_official_typos(text: str) -> str:
    """修正官方中文源数据里的已知冗余（只替换明确写错的模式）。"""
    for _a, _b in _OFFICIAL_FIXES:
        text = text.replace(_a, _b)
    return text


def to_simplified(text: str, protect_names: bool = True) -> str:
    """繁体→简体（默认保护引号内的**日文卡名**）。

    优先 `zhconv`（若环境安装），否则内置 WS 术语表 + 常用简繁字表。
    卡名是专有名词、且卡池显示的是日文原名 ⇒ 转换前把引号内出现的卡名用占位符
    保护起来，转换后还原，避免出现「明日の约束 亚希」这类与卡池不一致的名字。
    """
    if not text:
        return text
    if not protect_names:
        return _convert(text)
    _names = name_set()
    saves: List[str] = []
    if _names:
        def _prot(mo):
            whole = mo.group(0)
            inner = whole[1:-1]
            if inner in _names or to_simplified_free(inner) in _names:
                saves.append(whole)      # 连引号一起保存，还原时才能原样显示
                return "\x00%d\x00" % (len(saves) - 1)
            return whole
        text = _QUOTE_RX.sub(_prot, text)
    # [NIK-111] 引号字符本身也保护：zhconv 会把 「」『』 换成弯引号（正文多出 `'`）
    for _ch, _ph in _QUOTE_CHARS:
        if _ch in text:
            text = text.replace(_ch, _ph)
    out = _convert(text)
    for _ch, _ph in _QUOTE_CHARS:
        out = out.replace(_ph, _ch)
    for i, orig in enumerate(saves):
        out = out.replace("\x00%d\x00" % i, orig)
    return out


def to_simplified_free(text: str) -> str:
    """不做卡名保护的转换（内部用）。"""
    return _convert(text)


# ---------------------------------------------------------------------------
# 中文文本查询（A 路线：复用 EN/CN 池现成中文原文）
# ---------------------------------------------------------------------------
_cache: Dict[str, Optional[str]] = {}          # A 路线（EN/CN 现成中文）
_engine_cache: Dict[str, Optional[str]] = {}   # C 路线（引擎语义生成）—— 与 A 独立
# 固定槽位：[0]=EN/CN 池，[1]=jp 池（惰性填充，避免 import 环）
_pools: List[Any] = [None, None]


def _en_pool() -> Dict[str, Any]:
    """EN/CN 池。"""
    if _pools[0] is None:
        try:
            import ws_client as _C                          # type: ignore
            _pools[0] = getattr(_C, "_cards_en", None) or {}
        except Exception:
            _pools[0] = {}
    return _pools[0]


def _jp_pool() -> Dict[str, Any]:
    """jp 池（C 路线需要它的解析产物）。"""
    if _pools[1] is None:
        try:
            import ws_client as _C                          # type: ignore
            _pools[1] = getattr(_C, "_cards_jp", None) or {}
        except Exception:
            _pools[1] = {}
    return _pools[1]


def reset_cache() -> None:
    """卡池重载后清缓存（`load_data()` 完成后调用）。"""
    global _sib_index
    _cache.clear()
    _engine_cache.clear()
    _pools[0] = _pools[1] = None
    _sib_index = None                    # [R470] 罕贵索引也要重建


def _official(card_id: str) -> Optional[str]:
    """A 路线：EN/CN 池现成中文（单独缓存，避免与 C 互相污染）。

    [NIK-111] 转换后再 `flatten_text` 压成单段：用户口径"效果文本不要换行"
    （原文里的 `\\n` / `<br>` 会让『…』的内层能力另起一行）。
    """
    if card_id in _cache:
        return _cache[card_id]
    src = _en_pool().get(card_id)
    raw = (getattr(src, "text", "") or "") if src is not None else ""
    # [NIK-111] 压成单段；[NIK-112] 再去掉完全重复的能力段（个别卡原文写了两遍）
    # [NIK-169] 官方中文源数据的已知错字兜底（如 `NIK/S117-040` 的「横置竖置的」）
    # [R307] EN 池的「禁用公告 + 英文效果」形态（`OVL/S99-032`）：
    #   `<color=red> * 此卡已被禁止使用。… </color> Cont: …` —— `is_chinese` 会因为公告里的中文
    #   把**整段**判成中文 ⇒ A 路线吐出「英文效果 + HTML 标签」。先把公告摘出来，
    #   剩余主体若不是中文，就只保留公告（效果交给 C 路线）。
    _ban = ""
    _m = re.search(r"<color=red>(.*?)</color>", raw, re.S | re.I)
    if _m:
        _ban = flatten_text(_m.group(1)).strip()
        raw = (raw[:_m.start()] + raw[_m.end():]).strip()
    val = (dedup_ability_text(flatten_text(_fix_official_typos(to_simplified(raw))))
           if is_chinese(raw) else None)
    if val is None and _ban:
        val = _ban
    _cache[card_id] = val
    return val


def _engine(card_id: str) -> Optional[str]:
    """C 路线：解析产物 → 引擎语义中文（单独缓存）。"""
    if card_id in _engine_cache:
        return _engine_cache[card_id]
    val = None
    try:
        from .zh_desc import describe_card_zh
        card = _jp_pool().get(card_id)
        if card is not None:
            val = describe_card_zh(card) or None
    except Exception:
        val = None
    _engine_cache[card_id] = val
    return val


# [R463] **EN/CN 渠道中文**（A 路线）里的**图标占位符** —— 该渠道按**图形**起名，
#   与内部图标键不同名：砖=宝箱(`treasure`)、裤=鸟居(`gate`)、门=柜子(`salvage`)、
#   叉=Y 形(`choice`)、书=`draw`、火=`shot`、魂=`soul`、电=`standby`、袋=`pool`、
#   风=`return`、镜=`discovery`。
#   映射由「该渠道文本 vs 同卡 engine 版」的单图标样本对齐投票得出（127 样本）。
#   ⚠ **措辞纠正**（用户 2026-09-27）：这**不是「官方中文」**，只是 EN/CN 池的另一条渠道。
#     代码里的标识名 `official` 是历史命名（`zh_text_source()` / `gui_server.text_zh_src`
#     都在用），**保留不动**，只把注释改准。
_OFFICIAL_ICON = {
    "砖": "treasure", "宝物": "treasure", "宝": "treasure",
    "裤": "gate",
    "门": "salvage", "回归": "salvage",
    "叉": "choice", "选择": "choice", "Y": "choice",
    "魂": "soul", "灵魂": "soul", "魂魂": "soulsoul", "双魂": "soulsoul",
    # [R584] 官方用「**开机**」表示 `standby` 图标（`DCT/S86-057`：
    #   日文「トリガーアイコンに[[standby.gif]]を得る」⇒官方「获得**开机**的判定标志」）。
    "开机": "standby",
    "书": "draw", "抽取": "draw",
    "火": "shot",
    "风": "return",
    # [R471] `GA10/S131-012` 的 `<返回>` —— 日文对应
    #   「黄のCXのトリガーアイコンに[[bounce.gif]]を与える」⇒「返回」= `bounce`。
    "返回": "bounce",
    #   `CS/S114-025`/`T09` 的「触发标记有**爆点**的角色卡」—— 该卡 `trigger_icons=['DoubleSoul']`，
    #   CX 效果回收同图标的角色 ⇒「爆点」= doublesoul（既有记录：「『爆』指 doublesoul 触发」）
    #   ⇒ 内部键 `soulsoul`（渲染成两个 `soul` 图标，见 R464）。
    "爆点": "soulsoul",
    "镜": "discovery",
    # [R482] EN/CN 渠道直接用**英文图标名**、并用中文引号包住（`RZ/S116-084`、`RZ/S116-084S`）：
    #   「你的触发为『Gate』的CX卡被触发时…」；日文是 `トリガーアイコンが[[gate.gif]]のCX`。
    #   引号规则（`_sub`）查的正是**本表**，所以键写在这里即可命中；`_OFFICIAL_ICON_EN`
    #   那张只服务 `<b>X</b>` 形态，管不到引号写法。
    #   ⚠ 两点约束：
    #     ① `_sub()` 查表**不 lower** ⇒ 键必须写成卡面实际的大小写（`Gate`，不是 `gate`）；
    #     ② **只登记逐张核过的词** —— 全池扫描（`_chk_icon_en_all.py`）里裸英文图标词共 5 种，
    #        但 `CHANGE`(60 处) 是能力关键字「变身」、`STAR`/`Change`/`Star`(17 处) 是**卡名**
    #        的一部分，大小写不足以区分（`CHANGE` vs `Change`）⇒ 一律不进表。
    "Gate": "gate",
    "聚焦": "focus",
    "袋": "pool",
    "电": "standby",
    # [R471f] `LNJ/W85-021` 写的是「触发标记有**『待机』**的高潮卡」⇒「待机」= `standby`
    #   （表里原先只有「电」这一种写法）。
    "待机": "standby",
}

# [R471d] **英文图标名** —— EN/CN 文本有时直接用英文（且用 `<b>` 标出），
#   如 `AYT/W110-008`「你的 `<b> WIND </b>` 的效果不能让对手的角色返回手牌」、
#   `AYT/W110-015` 的 `<b> SOUL </b>`、`TSK/S101-E057` 的 `<b> DOOR </b>`。
#   全池 `<b>X</b>` 共 40 处，其中图标相关 13 处；`Backup`/`Encore`/`FUSION`/`ACT`
#   是**能力名**，不在表里 ⇒ 原样保留。
_OFFICIAL_ICON_EN = {
    "wind": "return", "soul": "soul", "door": "return",
    "choice": "choice", "shot": "shot",
}


# [R468] EN/CN 渠道中文**漏了图标词**的形态 —— 连接词后的「的」后面**直接是中文**：
#   `触发标记有的角色卡`（`OSK/S107-030`）、`触发标记是的高潮卡`（`SMP/W82-033`）。
#   负向断言排除图标词本身 —— 否则 `NIK/S117-030` 的「触发标记**是的砖**」
#   （砖在，只是多个「的」，R467b 已归一）会被误判成漏词。
_ICON_WORD_ALT = "|".join(re.escape(k) for k in
                          sorted(_OFFICIAL_ICON, key=len, reverse=True))
_ICON_GAP_RX = re.compile(
    r"触发标记[是为有着]的(?!(?:" + _ICON_WORD_ALT + r"))(?=[\u4e00-\u9fff])")


def _official_icons_to_tag(s: str) -> str:
    """EN/CN 渠道中文里的**图标占位符** ⇒ `[[key]]` 标记（渲染端画成图标）。

    实测两种写法，都要认：

    * **尖括号**：`触发标记是<砖>的高潮卡`、`触发标记是<裤>的`（685 处里的绝大多数）；
    * **引号**：`获得触发标记「镜」`、`触发标记是『镜』的高潮卡`（`TAL/S126-009` 等）。

    两种都**只替换映射表内**的词 —— 表外原样保留，这样
    `<font color="crimson">`（长度 >6）、`<b>`/`</b>`（HTML 标签）、
    `<同OS>`（作品缩写）、以及引号里的真卡名（`「MIRACLE SNOW」`）都不会被误伤。
    """
    if not s:
        return s
    # 快速路径：三种形态各自的「引子」一个都不在就直接返回。
    #   ⚠ 必须带上「触发标记」—— 裸词形态（`触发标记是双魂的…`）没有尖括号也没有引号，
    #   漏了它就会在此处早退，第三条规则永远跑不到（R464b 踩过）。
    if ("<" not in s and "「" not in s and "『" not in s
            and "触发标记" not in s):
        return s

    def _sub(m):
        _k = _OFFICIAL_ICON.get(m.group(1).strip())
        return "[[%s]]" % _k if _k else m.group(0)

    s = re.sub(r"<([^<>]{1,6})>", _sub, s)                     # 尖括号形式
    s = re.sub(r"[「『]([^」』]{1,6})[」』]", _sub, s)            # 引号形式
    # 裸词形式（`UMA/W106-126`「触发标记**是双魂**的高潮卡」）——
    #   **必须带「触发标记…」前缀**才替换，否则会命中普通句子里的同形词
    #   （表里有「选择」「魂」这类常用字）。
    #
    # [R467] 用户报 `NIK/S117-030` 仍是「触发标记**是的砖**」，核对出四种写法：
    #   * 连接词后可能多一个「的」：`触发标记是**的**砖`（`NIK/S117-030`、`TAL/S126-003`）
    #   * 图标词可能被 `【】` 包着：`触发标记是**【裤】**的高潮卡`（`AGS/W108-092` 等 20 处）
    #   * 连接词可能是「含有」：`触发标记**含有裤**的高潮卡时`（`GU/WE46-42` 等 4 处）
    #   * `Y`（= choice 的图形名）要占一位，且后面不能再跟字母数字（`AZL/S119-013` 等 6 处）
    # [R471b] **从映射表动态生成** —— 原先硬编码，R471 新加的「返回」「爆点」进不来
    #   （`CS/S114-025` 的「触发标记有爆点的角色卡」因此没被替换）。
    #   `Y` 单独处理：后面不能再跟字母数字（避免命中 `Yellow` 之类）。
    _ICON_ALT = (r"Y(?![A-Za-z0-9])|" + "|".join(
        re.escape(k) for k in sorted(_OFFICIAL_ICON, key=len, reverse=True)))
    # [R467b] `的?` 放在捕获组**外** —— 官方原文有「触发标记**是的**砖」这种赘字（中文不通），
    #   归一成「触发标记是[[treasure]]」。只影响「的」后紧跟图标词的位置：
    #   `触发标记**有**的角色卡`（13 处，官方漏了图标词）不会被碰到。
    # [R471] 包裹符除了 `【】` 还要认 `《》` —— `GA06/S131-040` 写的是
    #   「触发标记是《灵魂》《灵魂》的高潮」（日文是 `[[soul.gif]][[soul.gif]]`）。
    # [R471b] **连续的多个图标词要一次吃完**：原先一次只换一个，第二个 `《灵魂》`
    #   前面已经没有「触发标记」前缀 ⇒ 永远轮不到。
    # [R471c] ⚠ **交替必须套 `(?:...)`** —— `_ICON_ALT` 是 `A|B|C|…`，直接拼进去
    #   会让 `|` 的作用域拉开：变成「`(?:【|《)?Y…`」「`宝物`」…「`电(?:】|》)?`」，
    #   中间那些词丢掉包裹符，主正则也被整条拆散 ⇒
    #   `GA06/S131-040` 的「触发标记是《灵魂》《灵魂》」零匹配。
    # [R471e] 包裹符再加 `『』`（`LNJ/W85-021` 写的是「触发标记有『待机』的高潮卡」）。
    _ONE = r"(?:【|《|『)?(?:" + _ICON_ALT + r")(?:】|》|』)?"


    def _sub_icons(m):
        _body = re.sub(_ONE,
                       lambda k: "[[%s]]" % _OFFICIAL_ICON.get(
                           re.sub(r"[【《》】『』]", "", k.group(0)), ""),
                       m.group(2))
        return m.group(1) + _body

    # [R471e] 连接词再加「获得」「得到」—— `NIK/S117-087` 写的是「触发标记**获得火**」
    #   （日文 `…トリガーアイコンに[[shot.gif]]を与える`）。
    s = re.sub(r"(触发标记(?:[是为有着]|含有|获得|得到)?)的?("
               + _ONE + r"(?:\s*" + _ONE + r")*)", _sub_icons, s)
    # [R584] ⚠️ 官方中文还有**第四种**写法：**「X的判定标志」**（**没有「触发标记」前缀**）——
    #   `ZLS/W93-P03`：「…「運命へのリベンジ」**魂的判定标志**」（日文 `[[soul.gif]]`）。
    #   上面三条规则都要求「尖括号 / 引号内是图标词 / 带『触发标记』前缀」⇒ 这种零匹配，
    #   图标退化成文字（用户报告「显示的是文字而不是图标的图片」）。
    #   ⚠️ 锚「**的判定标志**」足够独特，不会误伤「魂+1」这类**魂值**写法。
    s = re.sub(r"(" + _ONE + r")的判定标志",
               lambda m: "[[%s]]的判定标志" % _OFFICIAL_ICON.get(
                   re.sub(r"[【《》】『』]", "", m.group(1)), m.group(1)), s)
    # [R470] 用户口径「补它」：EN/CN 渠道中文在 **choice 的规则说明段**里漏了图标词
    #   （13 处：`OSK/S107-030~033`、`GRI/S112-020/021`、`SBY/W77-E077` 等）——
    #   「触发标记**有的**角色卡」。choice（选）的规则就是「从休息室回收 1 张
    #   **带魂图标的**角色」⇒ 补回 `[[soul]]`。片段足够独特，不会误伤。
    # [R471g] 片段**放宽**到「…返回手牌」为止 —— 同一句 choice 规则在不同渠道有两种收尾：
    #   `…返回手牌或放置到费用区`（`OSK/S107-030` 系）与 `…返回手牌，选择…`（`WTR/S85-079`）。
    s = s.replace("触发标记有的角色卡返回手牌",
                  "触发标记有[[soul]]的角色卡返回手牌")
    # [R471e] **倒装**形态「有 X 触发标记的」（`CSM/S96-025`：「选择1张有灵魂触发标记的角色卡」）
    #   —— 与 `OSK` 的「触发标记有的角色卡」是**同一句 choice 规则**的不同渠道措辞，
    #   日文都是 `…トリガーアイコンに[[soul.gif]]があるキャラ…`。
    #   要求「有/带有/持有」+ 图标词 + 「触发标记」，不碰别的。
    #   ⚠ 必须用**捕获组**取图标词 —— R471e 第一版拿整串 `m.group(0)`（`有灵魂触发标记`）
    #     去查表 ⇒ 查不到 ⇒ `.get(…, "")` 兜成空串 ⇒ 卡面出现 `有[[]]触发标记`。
    s = re.sub(r"(?:有|带有|持有)(?:【|《|『|「)?(" + _ICON_ALT + r")(?:】|》|』|」)?触发标记",
               lambda m: "有[[%s]]触发标记" % _OFFICIAL_ICON.get(m.group(1), m.group(1)), s)
    # [R471d] `<b>X</b>` 里的**英文图标名** ⇒ 标记；表外（能力名）原样保留。
    s = re.sub(r"<b>\s*([A-Za-z]{3,10})\s*</b>",
               lambda m: ("[[%s]]" % _OFFICIAL_ICON_EN[m.group(1).lower()]
                          if m.group(1).lower() in _OFFICIAL_ICON_EN else m.group(0)), s)
    # [R483] EN/CN 渠道的**渲染标记**不该上卡面（tag / text 两列各 291 张都带）：
    #   * `<b>` / `</b>`（加粗标记）—— 纯文本出口保不住加粗，留在卡面就是裸标签
    #     （`AB/W31-P01`「给予『【自】<b>再演</b> [手牌中1张角色卡放置到休息室]』的能力」、
    #      `ALL/S127-016`「【永】<b> ASSIST 应援 </b>你的回合中…」）；
    #   * `<1回合1次>`（`【ターン1】` 的英文渠道写法，13 处）⇒ 官方中文既有术语是
    #     **「【回合1】」**（`GFL/SZ11-002`「【自】【回合1】…」）。
    #   ⚠ 顺序要紧：英文图标名那条规则**靠 `<b>X</b>` 定位**，必须排在它后面。
    s = re.sub(r"</?b>", "", s, flags=re.I)
    s = s.replace("<1回合1次>", "【回合1】")
    # [R685] 用户口径：**所有【回合N】统一为 `【回合N】`**。官方中文里还有几种写法
    #   （全池扫描：`【一回合一次】`x16、`【每回合1次】`x8、`【1回合1次】`x6、
    #    `【回合 1】`x2 带空格），而引擎路线本来就是 `【回合N】`。
    #   本段**只匹配标记形式** `【…】`，不动正文里的「那个回合中」「你的回合中」。
    s = re.sub(r"【\s*(?:每|一|1)?\s*回合\s*(\d+)\s*次?】",
               lambda m: "【回合%s】" % m.group(1), s)
    s = s.replace("【一回合一次】", "【回合1】")
    s = re.sub(r"【\s*回合\s*(\d+)\s*】", lambda m: "【回合%s】" % m.group(1), s)
    # [R776] 显示层第 41 条：**官方中文原文**里 `【时计区】` 与显示层补的
    #   `【警铃】` 语义重叠（中文里「警铃」本身已含「时计区顶」）。
    #   ⚠️ R775 把它加在 `_norm_turn_marks`（`_fin` 内）了，而官方路线走的是
    #   `return _official_icons_to_tag(s)`，**不经过 `_fin`** ⇒ 那里永远不会执行。
    _s2 = s.replace("【时计区】【警铃】", "【警铃】")
    # [R777] 第二种形态：官方原文写的是 **【时计区】警铃**（「警铃」无方括号），
    #   而显示层的 Alarm 标记又补了一个 【警铃】 ⇒ 同一信息两次（且形态不统一）。
    #   统一为 **【警铃】**（与 R764/R776 同一口径）。
    for _a1, _b1 in (
            ("【时计区】警铃 【警铃】", "【警铃】"),
            ("【时计区】警铃【警铃】", "【警铃】"),
            ("【时计区】警铃", "【警铃】")):
        _s2 = _s2.replace(_a1, _b1)
    return _s2


# [R470] **同一张卡的罕贵版本**索引 —— 用户口径：
#   「同一张卡的高罕与低罕，如果分别来自不同的池，以**更完整的路线翻译**为准统一」。
#   典型：`SMP/W60-083`（EN/CN 池有文本）vs `SMP/W60-083S`（没有 ⇒ 只能走 C 路线）
#   ⇒ `083S` 也借 `083` 的（取最长的一条）。
#   基准卡号 = 去掉末尾的**纯字母后缀**（`S`/`SP`/`R`/`SSP`/`BDR`/`M@P`…），
#   且剩余部分以**数字**结尾（`BD/W125-P37S` ⇒ `BD/W125-P37` 也认）。
_SIB_RX = re.compile(r"^(.*?)([A-Za-z@]+)$")
_sib_index = None


def _siblings(base: str):
    """基准卡号相同的全部罕贵版本（首次调用时建索引，`reset_cache()` 清空）。"""
    global _sib_index
    if _sib_index is None:
        _idx = {}
        for _cid in _en_pool():
            _m = _SIB_RX.match(_cid)
            # [R470b] **无边缀的基准号本身也要入索引** —— 第一版只收「带字母后缀」的，
            #   而 `SMP/W60-083` 末尾是数字（不匹配 `_SIB_RX`）⇒ 它自己没进索引
            #   ⇒ `083S` 借不到 `083` 的文本（实测 `_siblings('SMP/W60-083')` 为空）。
            _b = _m.group(1) if _m else _cid
            if re.search(r"\d$", _b):
                _idx.setdefault(_b, []).append(_cid)
        _sib_index = _idx
    return _sib_index.get(base, [])


def _sibling_official(card_id: str):
    """本卡在 EN/CN 池没有文本时，借**同卡面其它罕贵版本**的（取最长的一条）。"""
    _m = _SIB_RX.match(str(card_id or ""))
    if not _m or not re.search(r"\d$", _m.group(1)):
        return None
    _best = None
    for _other in _siblings(_m.group(1)):
        if _other == card_id:
            continue
        _v = _official(_other)
        if _v and (_best is None or len(_v) > len(_best)):
            _best = _v
    return _best


def _repair_icon_gap(val: str, card_id: str) -> str:
    """[R470c] EN/CN 文本漏了图标词时，**从同卡的 C 路线借图标**补上。

    用户口径「同一张卡……以更完整的路线翻译为准统一」—— 两条路线各有缺口时**互补**：
    EN/CN 文本常保留 C 路线丢掉的措辞（如「至多」），C 路线有正确的图标。

    只在**低风险**时补（否则返回原值，交给 R468 的切 C 逻辑）：

    * GAP 恰好 **1 处**；
    * C 路线的图标**去重后只有 1 种**（多于一种就不知道这个位置该补哪个）。
    """
    _gaps = list(_ICON_GAP_RX.finditer(val))
    if len(_gaps) != 1:
        return val
    _e = _engine(card_id)
    if not _e:
        return val
    _icons = {x for x in re.findall(r"\[\[([a-z0-9_]+)\]\]", _e)}
    if len(_icons) != 1:
        return val
    _icon = "[[%s]]" % _icons.pop()
    # GAP 匹配到的是「触发标记X的」—— 图标要补在**「的」之前**
    _pos = _gaps[0].end() - 1
    return val[:_pos] + _icon + val[_pos:]


# [R472] EN/CN 文本的**能力段标记**（只数能力类型；`【CX联动】`/`【高潮联动】` 是修饰，不算）
_AB_MARK_RX = re.compile(r"【(?:自|永|起|反击)】")


def _missing_abilities(val: str, card_id: str) -> bool:
    """EN/CN 文本是否**少整条能力** ⇒（用户口径）改用 C 路线。

    两道判据一起用，避免误报：

    * **段标记数 < 该卡的能力数**（`SMP/W60-084` 是 1 < 2）；
    * **C 路线长度 > EN/CN 的 1.3 倍** —— 排除「两条能力合并写成一段」的情况。

    实测：只满足第一条的 941 张，加上第二条后收敛到 **359 张**。
    """
    _c = _jp_pool().get(card_id)
    _n = len(getattr(_c, "abilities", None) or []) if _c is not None else 0
    if _n < 1 or len(_AB_MARK_RX.findall(val)) >= _n:
        return False
    _e = _engine(card_id)
    return bool(_e) and len(_e) > len(val) * 1.3


def _fold_alarm(_s: str) -> str:
    "[R779] 【时计区】警铃 / 【时计区】【警铃】 ⇒ 【警铃】（语义重叠）。"
    "⚠️ 必须放在 _to_text 之后：在 _official_icons_to_tag 里时，"
    "【警铃】 还是占位符 [[alarm]]，替换会落空。"
    if not _s:
        return _s
    for _a, _b in (("【时计区】警铃 【警铃】", "【警铃】"),
                   ("【时计区】警铃【警铃】", "【警铃】"),
                   ("【时计区】警铃", "【警铃】"),
                   ("【时计区】【警铃】", "【警铃】")):
        _s = _s.replace(_a, _b)
    return _s


def zh_text_for(card_id: str, allow_engine: bool = True,
                icons: str = "text") -> Optional[str]:
    """该卡号的中文效果文本；拿不到时返回 None。

    * **A 路线**（优先）：EN/CN 池同卡号的 `text`（仅当它**确实是中文**时采用 ——
      英文版文本不算），并做繁→简转换与卡名保护；
    * **C 路线**（`allow_engine=True` 时回退）：用解析产物生成引擎语义中文
      （`ws.zh_desc`）—— 句式是"条件/目标/步骤"分段，与卡面原文不同但语义与执行一致。

    `allow_engine=False` 只走 A 路线（覆盖率统计用）—— **A/C 各自独立缓存**，
    因此 A-only 查询不会把 C 的结果判成"没有"，反之亦然。
    文本来源可用 `zh_text_source()` 查询，供显示层标注。
    """
    if not card_id:
        return None
    # [R363] 出口分流：`icons="tag"` 保留 `[[x]]` 图标标记（Web 端渲染成卡图），
    #   默认换回中文文字（Tk 端行为完全不变）。
    def _norm_turn_marks(_s):
        """[R686] 出口统一【回合N】：官方中文里还有 `【每回合1次】`／`【1回合1次】`／
        `【一回合一次】`／`【回合 1】`（带空格）等写法，引擎路线则是 `【回合N】`。
        用户口径：**全部统一为 `【回合N】`**。只匹配**标记形式**，不动正文。"""
        _s = re.sub(r"【\s*(?:每|一|1)?\s*回合\s*(\d+)\s*次?】",
                    lambda m: "【回合%s】" % m.group(1), _s)
        _s = _s.replace("【一回合一次】", "【回合1】")
        _s = re.sub(r"【\s*回合\s*(\d+)\s*】",
                    lambda m: "【回合%s】" % m.group(1), _s)
        # 整句被误包进标记（官方原文排版错漏，全池 1 处：`OS05/R05-004`）
        _s = _s.replace("【你的回合中，", "你的回合中，")
        # [R697] `ACCELERATE 加速` ⇒ `【加速】`（与既有的 `【集中】` 统一为标记字段）。
        #   全池 112 处「ACCELERATE 加速」，另有 3 处已是 `【加速】`。
        # [R698] **两种语序**都要覆盖：`ACCELERATE 加速`（`AW/S18-E103`）与
        #   `加速 ACCELERATE`（`BD/W73-029`）—— R697 只处理了前者，全池仍残留 64 张。
        _s = re.sub(r"ACCELERATE\s*加速|加速\s*ACCELERATE", "【加速】", _s, flags=re.I)
        # [R699] 同上，`继承 INHERITANCE`（55 处）也统一为标记字段。
        _s = re.sub(r"继承\s*INHERITANCE|INHERITANCE\s*继承", "【继承】", _s, flags=re.I)
        # [R699] **裸英文**（无中文对照）也要处理：实测裸 `INHERITANCE` 2 处、裸 `Accelerate` 10 处
        #   （`LNJ/W85-045` 等）。用词边界保护，避免误伤含该子串的普通词。
        _s = re.sub(r"(?<![A-Za-z])INHERITANCE(?![A-Za-z])", "【继承】", _s, flags=re.I)
        _s = re.sub(r"(?<![A-Za-z])ACCELERATE(?![A-Za-z])", "【加速】", _s, flags=re.I)
        # [R700] 用户口径「统一」：A 类英文机制关键词**全部**做标记字段。
        #   ⚠️ `《…》` 里是**作品名/特征**（《NIKKE》《PIXAR》《RAISE A SUILEN》…），
        #   绝不能改 ⇒ 先挖成占位符，末尾还原。
        #   `FEVER` 无中文配对（21 张），**不猜译名**，只加标记 ⇒ `【FEVER】`。
        _EN2MARK = (
            ("EXPERIENCE", "经验"), ("INHERITANCE", "继承"), ("ACCELERATE", "加速"),
            ("BRAINSTORM", "集中"), ("RESONATE", "共鸣"), ("ASSIST", "应援"),
            ("MEMORY", "记忆"), ("ENCORE", "再演"), ("CHANGE", "变身"),
            ("SHIFT", "替换"), ("ALARM", "警铃"), ("FEVER", "FEVER"),
        )
        _hold = []

        def _keep_mark(_m):
            _hold.append(_m.group(0))
            return "\x00%d\x00" % (len(_hold) - 1)

        _s = re.sub(r"《[^》]*》", _keep_mark, _s)
        for _en, _cn in _EN2MARK:
            if _cn != _en:
                # 先处理「英文 + 中文」配对形态
                _s = re.sub(_en + r"\s*" + _cn, "【" + _cn + "】", _s, flags=re.I)
            _s = re.sub(r"(?<![A-Za-z])" + _en + r"(?![A-Za-z])", "【" + _cn + "】", _s, flags=re.I)
        _s = re.sub(r"\x00(\d+)\x00", lambda _m: _hold[int(_m.group(1))], _s)
        # [R710] 「再演」的**规则费用固定为 3** ⇒ 后面再标 `［3］` / `［(3)］` 是冗余
        #   （全池：`(3)` 37 处、`3` 33 处，且两种写法不统一）。用户报告
        #   「【自】再演［3］：… 为什么多了个［3］」⇒ 去掉；其余真实费用（`(2)`、
        #   `弃 1 张角色卡` 等）一律不动。
        # [R711] 官方原文里是 再演</b> [(3)]（夹着 HTML 标签）
        #   ⇒ R710 的正则不匹配（漏了 14 张）。允许中间有 <...> 标签。
        _s = re.sub(r"再演(?:\s*<[^>]{0,8}>)*\s*[［\[]\s*\(?\s*3\s*\)?\s*[］\]]", "再演", _s)
        # [R728] 用户口径（④）：**统一用「力量」**。
        #   A 路线（官方中文）原文写繁体「戰鬥力」⇒ 转简后是「战斗力」，
        #   而引擎路线一直用「力量」（实测：渲染含「战斗力」的 12583 张**全部**来自 official）。
        _s = (_s.replace("战斗力", "力量")
              .replace("戰鬥力", "力量"))
        # [R729] 官方中文里有**自带中文括注**的卡名引用：
        #   `「取り戻すための戦い」（为了夺回的战斗）`（全池**仅 2 处、同一张卡**：`RZ/S132-013`）。
        #   日文卡名 + 中文括注并存显得多余，且与其他卡（卡名均显示中文）不一致
        #   ⇒ **保留中文、去掉日文**（用户报告：「翻译多余」）。
        #   判据用**假名区间**（引号内含假名、括注内不含）而不是"是不是中文"，避免误伤纯汉字卡名。
        _s = re.sub(
            r"「([^」]{1,30})」（([^）]{1,30})）",
            lambda _m: (
                "「%s」" % _m.group(2)
                if (re.search(r"[぀-ヿ]", _m.group(1))
                    and not re.search(r"[぀-ヿ]", _m.group(2)))
                else _m.group(0)),
            _s)
        # [R737] 日文原文的「共鳴」标记（RZ/S132-014 的
        #   【自】 共鳴 ［…］）—— 等同于英文渠道的 RESONATE，
        #   一律统一为 【共鸣】（与 R700 的 RESONATE 共鸣 同口径）。
        _s = _s.replace("共鳴", "【共鸣】")
        # [R775] 显示层第 41 条收尾：官方路线（A 路线）的 45 张卡面上
        #   **【时计区】是官方中文原文**，而【警铃】是显示层补的 ⇒ 语义重叠。
        #   R764 只改了 C 路线的 head，官方路线不经过那里 ⇒ 在最终文本后处理里折叠。
        _s = _s.replace("【时计区】【警铃】", "【警铃】")
        return _s

    def _fin(s):
        if s is None:
            return s
        # [R686] ⚠️ 必须放在**公共出口**：R685 加在 `_sub_icons`（图标替换）里，
        #   那只覆盖部分路径 ⇒ `OS08/R08-057`、`RZ/S132-054`、`RZ/S132-096` 未被统一。
        s = _norm_turn_marks(s)
        if icons == "tag":
            # [R463] 官方中文把图标写成**图形名**（`<砖>`/`<裤>`/`<门>`…）⇒ 换成 `[[key]]`
            #   标记，交给渲染端画成图标（与 C 路线的形态统一）。默认（纯文字）模式不变。
            return _fold_alarm(_official_icons_to_tag(s))
        # [R482b] text 出口也要先走一遍 `_official_icons_to_tag` —— 它是**新标记产生的
        #   唯一入口**（把 EN/CN 渠道的 `<砖>`、`『Gate』`、裸词「双魂」等占位符换成
        #   `[[key]]`）；不先跑它，`icons_to_text` 就无从转换，纯文本出口会漏出
        #   `『Gate』` 这类原文（`RZ/S116-084`）。原先只有 `icons="tag"` 分支调用它。
        #   生产端 Tk 与 Web 都走 tag，text 仅剩统计类调用 ⇒ 影响面可控、语义上应当归一。
        from .zh_desc import icons_to_text as _to_text
        return _fold_alarm(_to_text(_official_icons_to_tag(s)))

    # [R731] 用户口径：**优先 C 路线（引擎译文）**，A 路线（官方中文）降为兜底。
    #   起因：`RZ/S132-001` 的 A 路线有形态古怪的行动块
    #   （`…以下行动「你看自己卡组顶最多4张卡，…」。`），而 C 路线更顺。
    #   ⚠️ 这是**大范围**来源切换（A 路线覆盖 29470 张）；A 路线原有的全部逻辑
    #   （图标缺口修复、禁用公告补全、同罕借用…）都保留在下面作为兜底。
    if allow_engine:
        _e0 = _engine(card_id)
        if _e0 and str(_e0).strip():
            return _fin(_e0)
    val = _official(card_id)
    if val is None:
        # [R470] 用户口径：**同一张卡的高罕与低罕若分别来自不同的池，以更完整的路线翻译为准统一**
        #   ⇒ 本卡在 EN/CN 池没有文本时，借同卡面其它罕贵版本的（取最长的一条）。
        val = _sibling_official(card_id)
    if val is not None:
        # [R470c] **先补图标漏词**（借 C 路线的图标）—— 补完若不再有 GAP 就走 EN/CN 文本
        #   （它往往比 C 路线更全，如 `SMP/W60-083` 的「至多1张」）。
        #   这样 R468 的「切 C」只在**补不了**时才生效，两条口径互补而不打架。
        if _ICON_GAP_RX.search(val):
            val = _repair_icon_gap(val, card_id)
        # [R472] 用户口径：**翻译效果缺失**（EN/CN 少整条能力）⇒ 改用 C 路线。
        #   先于「禁用公告」与 R468 的 GAP 判断 —— 缺整条比缺一个图标词严重得多。
        if allow_engine and _missing_abilities(val, card_id):
            _e2 = _engine(card_id)
            if _e2:
                return _fin(_e2)
        # [R307] A 路线只拿到「禁用公告」（不含 `【…】` 效果标记）时，再补上 C 路线的中文效果，
        #   否则那张卡只剩公告、看不到效果。
        # [R348] 但「不含 `【`」这条判据太粗：**事件 / 反击事件的官方中文本来就不含 `【`**
        #   （没有【自】/【永】标记，正文是「你没有…的话，这张卡不能从手牌中使用。你选择…」）
        #   ⇒ 实测官方文本不含 `【` 的 135 张里**没有一张**是"只有公告"（90 张是 >60 字的
        #   完整效果文本），却全被追加了一段引擎译文、卡面两段重复（`NIK/S117-111`）。
        #   收紧成「**极短 + 明确禁止语**」。
        _BAN_WORDS = ("不能使用", "禁止使用", "不可使用", "无法使用")
        if (allow_engine and len(val.strip()) <= 20
                and any(_w in val for _w in _BAN_WORDS)):
            _e = _engine(card_id)
            if _e:
                return _fin("%s\n%s" % (val, _e))
        # [R468] 用户口径：**图标位置显示不全**的（官方中文漏了图标词）改走 C 路线。
        #   但加一道保护 —— `OSK/S107-030~033` 那 4 张的 C 路线只有「【永】力量+1000，魂+1」
        #   （图标规则说明段按 R268 约定有意省略），切了反而丢信息 ⇒ 只在 C 路线
        #   **不短于官方的 80%** 时才切。
        if allow_engine and _ICON_GAP_RX.search(val):
            _e = _engine(card_id)
            if _e and len(_e) >= len(val) * 0.8:
                return _fin(_e)
        return _fin(val)
    if not allow_engine:
        return None
    return _fin(_engine(card_id))


def zh_text_source(card_id: str) -> Optional[str]:
    """中文文本来源：'official'（EN/CN 现成中文）｜ 'engine'（引擎语义生成）｜ None。

    [R468] 必须与 `zh_text_for` 的**实际取用**一致 —— official 文本若因「图标位置显示不全」
    被 C 路线顶替（`_ICON_GAP_RX` 命中且 C 路线不短于官方的 80%），这里也要报 `engine`，
    否则 `text_zh_src`（Web 接口 / 探测断言用的来源标注）与实际文本对不上。
    """
    if not card_id:
        return None
    # [R732] 与 R731 同步：`zh_text_for` 已改为**优先 C 路线**，本函数必须跟着一致 ——
    #   否则 `RZ/S132-001` 实际用的是引擎译文、来源却报 `official`
    #   （全池分布也会失真：`official` 报成 35697，而 A 路线实际只有 29470 张）。
    #   ⚠️ 本条与 R731 的插入位置**一一对应**，将来若再调顺序，两处都要改。
    if _engine(card_id) is not None:
        return "engine"
    # [R470] 与 `zh_text_for` 一致：本卡没有 EN/CN 文本时可能**借用了同罕贵族**的。
    _val = _official(card_id) or _sibling_official(card_id)
    if _val is not None:
        # [R470d] 顺序也要与 `zh_text_for` 一致：**先补图标漏词**，补完仍有 GAP 才考虑切 C。
        #   否则 `SMP/W60-083`/`083S` 实际返回 EN/CN 文本、来源却报 `engine`。
        if _ICON_GAP_RX.search(_val):
            _val = _repair_icon_gap(_val, card_id)
            if _ICON_GAP_RX.search(_val):
                _e = _engine(card_id)
                if _e and len(_e) >= len(_val) * 0.8:
                    return "engine"
        # [R472] 与 `zh_text_for` 一致：少整条能力时也算 `engine`。
        if _missing_abilities(_val, card_id):
            return "engine"
        return "official"
    if _engine(card_id) is not None:
        return "engine"
    return None


def coverage_stats(limit: int = 0) -> Dict[str, int]:
    """覆盖率统计：{jp 总数, 有 EN 对应, A 路线（现成中文）覆盖}。

    注意：这里统计的是 **A 路线**（`allow_engine=False`）—— C 路线是"全池兜底"，
    计进来就失去意义（`zh_desc.coverage()` 另测 C 的全汉化率）。
    """
    try:
        import ws_client as _C                              # type: ignore
        jp = getattr(_C, "_cards_jp", None) or {}
    except Exception:
        jp = {}
    en = _en_pool()
    ids = list(jp.keys())
    if limit:
        ids = ids[:limit]
    have_en = sum(1 for cid in ids if cid in en)
    have_zh = sum(1 for cid in ids if zh_text_for(cid, allow_engine=False))
    return {"jp": len(ids), "with_en": have_en, "with_zh": have_zh}
