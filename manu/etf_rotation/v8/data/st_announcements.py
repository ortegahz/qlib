"""v8 ST 历史重建（沪 / 北）：**巨潮公告标题 → is_st 区间**（纯函数，无网络、无 IO）。

🔴 隔离纪律：本模块**不 import、不读、不写** `manu/etf_rotation/v5|v6` 的任何文件。

背景（2026-12-14 实测）：`st_status_pit.csv` 只有**深市**（深交所「简称变更」bulk 带日期）；
沪市 2,473 只 / 北交所 607 只的历史 ST 区间 akshare 无 bulk 源 ⇒ 用**巨潮公告标题**重建，
并**先用深市 ground truth 验精确率 / 召回率**，达标后才允许上沪 / 北（`rules.md §十四.199` 第 1 条 ②）。

🔴 **两档状态机（2026-12-14 实测修正）**：只跟一个布尔会被「撤销退市风险警示」误伤 ——
实测 000806：2019-03-29 其他风险警示（ST）→ 2020-06-01 退市风险警示（*ST）→ **2021-05-07 撤销退市风险警示**
（但**其他风险警示仍在** ⇒ 仍是 ST）→ 2021-06-22 名称 *ST→ST。所以必须分别跟踪：
  * `delist`  ＝ 退市风险警示（*ST）
  * `other`   ＝ 其他风险警示（ST；旧制度措辞「特别处理」也归这一档）
  * `period`  ＝ 退市整理期
  `is_st = delist or other or period`（与 `_is_st_name` 的「ST 或 退」一致）。

生效日口径（实测拟合深市 ground truth）：
  * 公告日**是交易日** ⇒ **下一个交易日**生效（公告盘后发布 / 当日停牌，次日复牌即生效）；
  * 公告日**不是交易日**（周末 / 节假日）⇒ **再下一个交易日**生效
    （实测 000972：2017-04-15 周六 → 04-18 周二；2025-03-29 周六 → 04-01 周二）；
  * 「进入退市整理期交易**首日**」⇒ **公告日当天**就是首个交易日。
区间约定与 `build_st_series` 一致：`[start_date, end_date)`，end 缺失 = 至今。
"""
from __future__ import annotations

import re
from typing import Iterable, Sequence

import numpy as np
import pandas as pd

__all__ = [
    "SOURCE",
    "clean_title",
    "classify_title",
    "flags_from_name",
    "parse_name_change_text",
    "next_trading_day",
    "effective_date",
    "events_from_announcements",
    "build_intervals",
    "day_level_metrics",
]

#: 落盘 `source` 标签（与深市 `szse_name_change_pit` 并列，**不覆盖**深市真值）
SOURCE = "cninfo_announcement_title_pit"

_TAG = re.compile(r"</?em>")
_WS = re.compile(r"[\s\u3000]+")
#: 风险警示关键词。`其他特别处理` 必须排在裸 `特别处理` 前面，否则会被后者截断。
#: 🔴 2026-12-14 实测补 `退市风险`（**必须排在最后**，否则会截断 `退市风险警示`）：
#: 000677 的 2016-03-24 公告标题是「关于公司撤销股票交易退市风险的公告」——
#: 不含「风险警示」四字，旧关键词表**整条漏抓**（实测 keyword 查询 total=1，只返回申请公告）。
_RISK = r"(退市风险警示|其他风险警示|其他特别处理|特别处理|退市风险)"
#: 实施类：被 / 实行 / 实施 / 将被 …（退市风险警示 | 其他风险警示 | 其他特别处理 | 特别处理），
#: 第二个捕获组处理「退市风险警示、其他风险警示」这种**一个动词带并列宾语**的写法。
_ON = re.compile(
    r"(被|实行|实施|将被)[^。；;]{0,16}?" + _RISK + r"(?:[、及和与，,]{1,2}" + _RISK + r")?"
)
#: 撤销类（同样支持并列宾语；深市历史公告同时存在「撤销 / 撤消」两种写法）。
#: 🔴 2026-12-14 实测补**后缀式**「风险词 + 撤销」：600703 的 2009-01-22
#: 「关于公司股票交易其他特别处理撤销的公告」——风险词在「撤销」**之前**，
#: 旧前缀式正则整条漏判 ⇒ 三安光电自 2006-05-08 起的 ST 区间永远关不掉（期末快照核对不符）。
_REVOKE = re.compile(
    r"(?:撤销|撤消)[^。；;]{0,20}?" + _RISK + r"(?:[、及和与，,]{1,2}" + _RISK + r")?"
    r"|" + _RISK + r"[^。；;]{0,6}?(?:撤销|撤消)"
)

FLAGS = ("delist", "other", "period")

#: 「撤销 X **并**继续被实施 X」里的并列/继续标记：出现这些词时，同关键词的实施是真的继续实施。
_CONTINUE = ("并", "继续", "同时", "仍", "且")
#: 🔴 2026-12-14 实测：000025 的「关于申请撤消ST特别处理未获批准的公告」被旧逻辑当成**撤销**
#: ⇒ 区间被错误关掉后又因 GST 名称事件永远开着（fp=3515＝全部交易日）。
#: 🔴 2026-12-14 实测再补「**根本没提交 / 暂不提交**」：603843 的 2026-04-30
#: 「关于暂不提交撤销股票退市风险警示的提示性公告」被旧逻辑当成撤销 ⇒ 区间被错误关掉（期末快照 *ST正平 仍 ST）。
_NOT_APPROVED = (
    "未获批准", "未获通过", "未获准", "不予批准", "未被批准",
    "暂不提交", "不提交", "未提交", "不再提交", "暂不申请", "不申请", "暂缓",
)
#: 实施子句（动词→关键词）内部出现这些词 ⇒ 只是风险提示（「被提示存在退市风险」），不是实施。
_ON_SPAN_WARNINGS = ("存在", "面临", "可能", "风险提示")

#: 证券简称合法性（名称事件专用）：PDF 正文里的「变更为 X」经常抓到公司业务描述 / 比例。
#: 实测垃圾样本：`生产和销售精对苯二甲酸（PTA）和聚酯纤维（涤纶）等相关产品`、`10%`、
#: `有色金属冶炼和压延加工业`。
_NAME_BAD_CHARS = re.compile(r"[（）()【】\[\]、，,。；;：:%％]")
_NAME_BAD_WORDS = ("生产", "销售", "冶炼", "加工", "有限", "集团", "公司", "项目", "资产", "权益", "业务", "产品", "等")
_QUOTE_STRIP = re.compile(r"^[\"“”「」'‘’\s]+|[\"“”「」'‘’\s]+$")

_DATE = r"(\d{4})年(\d{1,2})月(\d{1,2})日"
_QUOTE_L = r"[\"“「]"
_QUOTE_R = r"[\"”」]"
_NAME = rf"{_QUOTE_L}?([^\"”」。；，,、]{{1,30}}){_QUOTE_R}?"


def clean_title(title) -> str:
    """去掉 `<em>` 高亮标签与空白，返回可判定的标题文本。"""
    if title is None or (isinstance(title, float) and np.isnan(title)):
        return ""
    s = _TAG.sub("", str(title))
    return _WS.sub("", s)


def _flag(keyword: str) -> str:
    """关键词 → 状态档位。

    🔴 「特别处理」归 **delist** 档：旧制度下「实行特别处理」以退市风险警示为主，
    且其撤销公告多写「撤销退市风险警示」（实测 000005：2003-04-15 实行特别处理 → 2004-05-17 撤销退市风险警示）。
    若把它归 other 档，撤销事件就关不掉区间。
    """
    return "other" if keyword in ("其他风险警示", "其他特别处理") else "delist"


def _revoke_keywords(t: str) -> list[tuple[int, list[str]]]:
    """标题里的撤销子句 → `[(起始位置, [关键词, ...]), ...]`。"""
    return [(m.start(), [kw for kw in m.groups() if kw]) for m in _REVOKE.finditer(t)]


def _flags_of_keyword(keyword: str) -> tuple[str, ...]:
    """关键词 → 它能关掉的档位。

    🔴 旧制度裸「特别处理」是**单一口径**（名称 GST / SST / ST 都算）：
    实测 000025 的 2006-03-07「董事会关于撤销股票交易特别处理的公告」必须把 `delist` **和** `other`
    一起关掉（当时 `other` 是 2006-01-04 名称事件 GST特力A 开的），否则区间永远开着（fp=3515）。
    """
    if keyword == "特别处理":
        return ("delist", "other")
    return (_flag(keyword),)


def _suppressed_by_revoke(t: str, on_start: int, keyword: str, revokes: list[tuple[int, list[str]]]) -> bool:
    """实施子句是否只是**被撤销对象**的一部分（而非「撤销 X 并继续实施 X」）。

    实测 000981 的 2012-04-06「关于撤销公司股票实行其他特别处理的公告」：
    `实行其他特别处理` 是被撤销的那件事，旧逻辑把它当成新的实施 ⇒ 区间关不掉。
    判据：同关键词在此前被撤销，且撤销词与实施词之间**没有**并列/继续标记。
    """
    for start, kws in revokes:
        if keyword in kws and start < on_start and not any(c in t[start:on_start] for c in _CONTINUE):
            return True
    return False


def classify_title(title) -> dict[str, bool]:
    """公告标题 → **状态档位变更** `{"delist": bool, "other": bool, "period": bool}`。

    只返回**发生变更**的档位（键缺失 ＝ 该档位不变）；空 dict ＝ 该公告不改变 is_st
    （风险提示 / 申请 / 进展 / 无关公告）。
    """
    t = clean_title(title)
    if not t:
        return {}
    if "退市整理期" in t:
        # 「交易首日」公告当天即首个交易日 ⇒ period=True；其余（预告 / 第 N 次风险提示 / 摘牌）不改状态
        return {"period": True} if "首日" in t else {}
    if "可能" in t:  # 「可能被实施…」＝风险提示，不是事实
        return {}
    if any(x in t for x in _NOT_APPROVED):  # 「申请撤消…未获批准」＝撤销**没发生**
        return {}
    # 「存在被实施…风险」「面临…风险」「风险提示」都只是预警，不是状态变更。
    if any(x in t for x in ("存在被实施", "存在被实行", "面临", "风险提示")):
        return {}
    # 明确否定实施（「不用实行 / 不实施 / 未被实施」）不得被 `_ON` 误判为开启。
    if any(x in t for x in ("不用", "不实行", "不实施", "未被实施")):
        return {}
    if "申请" in t and ("撤销" in t or "摘帽" in t):  # 申请 / 申请进展
        return {}
    if "进展" in t:  # 「撤销…进展的提示性公告」
        return {}
    out: dict[str, bool] = {}
    revokes = _revoke_keywords(t)
    # 先撤销、后实施：同一标题同时出现「撤销…并继续被实施…」时，显式继续实施应覆盖撤销。
    for _start, kws in revokes:
        for kw in kws:
            for f in _flags_of_keyword(kw):
                out[f] = False
    for m in _ON.finditer(t):  # 只认**动词后面真的跟着**的关键词（不是「标题里出现过」）；groups()[0] 是动词
        if any(x in m.group(0) for x in _ON_SPAN_WARNINGS):  # 「被提示存在退市风险」不是实施
            continue
        for kw in m.groups()[1:]:
            if kw and not _suppressed_by_revoke(t, m.start(), kw, revokes):
                out[_flag(kw)] = True
    # 旧制度标题常省略动词（「退市风险警示的特别处理公告」），只在无撤销语义时兜底。
    if not out and "退市风险警示" in t and "特别处理" in t and "撤销" not in t and "撤消" not in t:
        out["delist"] = True
    return out


def flags_from_name(name) -> dict[str, bool]:
    """证券简称 → 三档状态。名称是交易所展示口径，优先级高于标题状态机。

    * `*ST` / `S*ST` ⇒ `delist=True`
    * 其它含 `ST`（含旧制度 `GST` / `SST`）⇒ `other=True`
    * 含「退」⇒ `period=True`
    """
    n = re.sub(r"\s+", "", str(name or "")).upper()
    delist = "*ST" in n
    return {"delist": delist, "other": ("ST" in n and not delist), "period": "退" in n}


def _valid_short_name(name: str) -> bool:
    """名称事件抓到的「变更为 X」是否像**证券简称**（而非公司业务描述 / 比例 / 行业名）。

    实测垃圾样本（2026-12-14 深市 867 只重解析）：
    `生产和销售精对苯二甲酸（PTA）和聚酯纤维（涤纶）等相关产品`、`10%`、`有色金属冶炼和压延加工业`。
    合法样本：`*ST海龙` / `ST光华` / `GST特力A` / `银亿股份` / `山子高科` / `珠江控股`。
    """
    n = str(name or "").strip()
    if not 2 <= len(n) <= 10:
        return False
    if _NAME_BAD_CHARS.search(n):
        return False
    if any(w in n for w in _NAME_BAD_WORDS):
        return False
    return True


def _explicit_trading_date(match, calendar: pd.DatetimeIndex) -> pd.Timestamp | None:
    day = pd.Timestamp(int(match.group(1)), int(match.group(2)), int(match.group(3))).normalize()
    if day in calendar:
        return day
    return next_trading_day(day, calendar, allow_end=True)


def parse_name_change_text(text, title, ann_day, calendar: pd.DatetimeIndex) -> dict | None:
    """从公告 PDF 文本提取**实际生效**的证券简称变更事件。

    只认正文里的「简称由…变更为… / 使用新的证券简称 / 启用日期」等明确事实；
    申请、拟变更、风险提示一律不产出事件。解析不到新简称时返回 `None`，由标题状态机兜底。
    """
    t = clean_title(title)
    if any(x in t for x in ("拟变更", "申请变更", "申请撤销", "可能", "风险提示")):
        return None
    compact = re.sub(r"\s+", "", str(text or ""))
    if not compact:
        return None
    ann = pd.Timestamp(ann_day).normalize()

    dated: list[tuple[pd.Timestamp, str, str]] = []
    patterns = [
        (
            "dated_change",
            rf"(?:证券|股票|公司)?简称(?:自|于){_DATE}(?:开市时)?起[^。；]{{0,180}}?变更为{_NAME}",
        ),
        (
            "resume_new",
            rf"(?:股票|证券)将于{_DATE}(?:起)?恢复(?:交易|上市).{{0,260}}?(?:使用|启用)新的(?:证券|股票|公司)?简称{_NAME}",
        ),
        (
            "resume_change",
            rf"(?:股票|证券)将于{_DATE}(?:起)?恢复(?:交易|上市).{{0,320}}?复牌之日起.{{0,180}}?简称.{{0,180}}?变更为{_NAME}",
        ),
        (
            "state_dated_change",
            rf"(?:股票|证券)自{_DATE}(?:开市时)?起[^。；]{{0,260}}?简称[^。；]{{0,160}}?变更为{_NAME}",
        ),
        (
            "from_dated_change",
            rf"(?:自|于){_DATE}(?:开市时)?起[^。；]{{0,300}}?简称[^。；]{{0,160}}?变更为{_NAME}",
        ),
    ]
    for kind, pattern in patterns:
        for m in re.finditer(pattern, compact):
            day = _explicit_trading_date(m, calendar)
            if day is not None:
                dated.append((day, m.group(4).strip(), kind))

    generic = [
        (m.start(), m.group(1).strip())
        for m in re.finditer(
            rf"(?<!英文)(?:证券|股票|公司)?简称[^。；]{{0,220}}?变更为{_NAME}",
            compact,
        )
    ]
    enable = re.search(rf"(?:证券|股票)?简称启用日期[:：]{_DATE}", compact)
    start = re.search(rf"自{_DATE}(?:开市时)?起[^。；]{{0,120}}?启用新的(?:证券|股票|公司)?简称", compact)
    state_start = re.search(rf"(?:撤销|实行|实施)[^。；]{{0,60}}?起始日[:：]{_DATE}", compact)
    for date_match in (enable, start, state_start):
        if date_match is None or not generic:
            continue
        day = _explicit_trading_date(date_match, calendar)
        if day is None:
            continue
        # 当前变更通常紧邻「启用日期 / 起始日」；历史背景里的旧变更可能出现在后文。
        nearest = min(generic, key=lambda x: abs(x[0] - date_match.start()))
        dated.append((day, nearest[1], "enable_or_start_date"))

    if dated:
        # 历史背景可能列旧变更；当前变更日期应最接近公告日，且不得晚于公告日太多。
        horizon = ann + pd.Timedelta(90, unit="D")
        # 🔴 2026-12-14 实测补下限：公告里「自 2013-03-29 起…变更为 *ST珠江」这类**历史背景**
        # 会把生效日拖到公告日前几个月（000005 ann=2004-05-17 ⇒ eff=2003-05-12；
        # 000981 ann=2012-04-06 ⇒ eff=2011-08-26）⇒ 早于公告日 45 天的候选一律视为历史背景。
        floor = ann - pd.Timedelta(45, unit="D")
        usable = [x for x in dated if floor <= x[0] <= horizon]
        if usable:
            day, new_name, kind = max(usable, key=lambda x: x[0])
        elif generic:
            new_name = generic[-1][1]
            kind = "generic_change"
            day = effective_date(ann, calendar, allow_end=True)
            if day is None:
                return None
        else:
            return None
    elif generic:
        new_name = generic[-1][1]
        kind = "generic_change"
        day = effective_date(ann, calendar, allow_end=True)
        if day is None:
            return None
    else:
        return None

    new_name = _QUOTE_STRIP.sub("", re.sub(r"^[：:，,、为是\s]+", "", new_name)).strip()
    if not _valid_short_name(new_name):
        return None
    changes = flags_from_name(new_name)
    # 🔴 撤销一致性：标题说「撤销 X」而正文抓到的简称**仍带 X 档**⇒ 抓到的是**旧简称**
    # （实测 000737 2012-05-21「撤销退市风险警示」抓到 `*ST南风`；000703 2011-06-07
    # 「撤销其他特别处理」抓到 `ST光华`）⇒ 丢弃该名称事件，交回标题状态机。
    revoked = {f for _s, kws in _revoke_keywords(t) for kw in kws for f in _flags_of_keyword(kw)}
    if any(changes.get(f) for f in revoked):
        return None
    return {
        "ann_date": str(ann.date()),
        "eff_date": str(pd.Timestamp(day).date()),
        "changes": changes,
        "title": t,
        "new_name": new_name,
        "evidence": kind,
        "priority": 1,
        "source": "cninfo_announcement_pdf_name",
    }


def next_trading_day(day, calendar: pd.DatetimeIndex, *, allow_end: bool = False) -> pd.Timestamp | None:
    """`day` 之后的**第一个交易日**（calendar 必须是升序、去重的 DatetimeIndex）。

    `allow_end=True` 时，日历末尾之后没有交易日返回 `None`；默认仍 fail-closed 抛错。
    """
    d = pd.Timestamp(day).normalize()
    pos = calendar.searchsorted(d, side="right")
    if pos >= len(calendar):
        if allow_end:
            return None
        raise ValueError(f"日历在 {d.date()} 之后没有交易日：无法定生效日")
    return pd.Timestamp(calendar[pos]).normalize()


def effective_date(
    ann_day,
    calendar: pd.DatetimeIndex,
    *,
    same_day: bool = False,
    allow_end: bool = False,
) -> pd.Timestamp | None:
    """公告日 → 生效日（见模块 docstring 的三条口径）。

    `allow_end=True` 时，若所需后续交易日已超出日历末尾则返回 `None`。
    """
    d = pd.Timestamp(ann_day).normalize()
    if same_day:  # 退市整理期「交易首日」
        return d if d in calendar else next_trading_day(d, calendar, allow_end=allow_end)
    nxt = next_trading_day(d, calendar, allow_end=allow_end)
    if nxt is None:
        return None
    if d in calendar:
        return nxt
    return next_trading_day(nxt, calendar, allow_end=allow_end)  # 非交易日公告 ⇒ 再下一个交易日


def events_from_announcements(rows: Iterable[dict], calendar: pd.DatetimeIndex) -> list[dict]:
    """公告行（`{"title", "date"}`）→ 事件表。

    `date` 可以是 `YYYY-MM-DD` 字符串或 epoch 毫秒整数（巨潮 `announcementTime`）。
    只保留**确实改变状态**的公告。

    🔴 日历边界：若公告的生效日落在 `calendar` 最后一个交易日之后，该事件对本日历
    覆盖的 PIT 面板**不可能产生任何影响**，因此直接忽略（raw 仍保留；以后扩展日历可重算）。
    这避免全区间抓取到 `2026-12-02` 之后的公告时，在日历止于 `2026-12-01` 的面板上抛错。
    """
    out: list[dict] = []
    for r in rows:
        changes = classify_title(r.get("title"))
        if not changes:
            continue
        raw = r.get("date")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            ann = pd.Timestamp(int(raw), unit="ms", tz="UTC").tz_convert("Asia/Shanghai").normalize().tz_localize(None)
        else:
            ann = pd.Timestamp(str(raw)[:10]).normalize()
        eff = effective_date(ann, calendar, same_day=("period" in changes), allow_end=True)
        if eff is None:
            continue
        out.append(
            {
                "ann_date": str(ann.date()),
                "eff_date": str(eff.date()),
                "changes": changes,
                "title": clean_title(r.get("title")),
            }
        )
    out.sort(key=lambda e: (e["eff_date"], e["ann_date"]))
    return out


def build_intervals(symbol: str, events: Sequence[dict], *, end_open: str = "") -> list[dict]:
    """事件表 → `is_st=True` 区间（`[start_date, end_date)`；未结束的区间 `end_date` 留空）。

    两档 + 退市整理期状态机：`is_st = delist or other or period`；初始全 False。
    """
    state = {k: False for k in FLAGS}
    rows: list[dict] = []
    start = ""

    def is_st() -> bool:
        return any(state.values())

    for ev in sorted(events, key=lambda e: (e["eff_date"], int(e.get("priority", 0)), e["ann_date"])):
        before = is_st()
        for k, v in ev["changes"].items():
            state[k] = bool(v)
        after = is_st()
        if after and not before:
            start = ev["eff_date"]
        elif before and not after:
            # 同日「标题事件开启 + PDF 名称事件关闭」最终状态为关闭，不产出零长度区间。
            if start and ev["eff_date"] > start:
                rows.append(
                    {
                        "symbol": str(symbol).zfill(6),
                        "start_date": start,
                        "end_date": ev["eff_date"],
                        "name": "",
                        "is_st": True,
                        "source": SOURCE,
                    }
                )
            start = ""
    if is_st():
        rows.append(
            {
                "symbol": str(symbol).zfill(6),
                "start_date": start,
                "end_date": end_open,
                "name": "",
                "is_st": True,
                "source": SOURCE,
            }
        )
    return rows


def _flag_matrix(rows: pd.DataFrame, symbols: Sequence[str], dates: pd.DatetimeIndex) -> np.ndarray:
    """区间表 → `(len(symbols), len(dates))` 布尔矩阵（`[start, end)`；end 缺失 = 至今）。"""
    sym_index = {str(s).zfill(6): i for i, s in enumerate(symbols)}
    out = np.zeros((len(symbols), len(dates)), dtype=bool)
    if rows is None or len(rows) == 0:
        return out
    r = rows.copy()
    r["symbol"] = r["symbol"].astype(str).str.zfill(6)
    r = r[r["is_st"].astype(str).isin(["True", "true", "1"])]
    for _, rec in r.iterrows():
        i = sym_index.get(rec["symbol"])
        if i is None:
            continue
        s = pd.Timestamp(rec["start_date"])
        e = rec["end_date"]
        empty = e is None or (isinstance(e, float) and np.isnan(e)) or str(e).strip() in ("", "NaT", "nan")
        e = pd.Timestamp.max if empty else pd.Timestamp(e)
        out[i] |= (dates >= s) & (dates < e)
    return out


def day_level_metrics(
    pred_rows: pd.DataFrame,
    gt_rows: pd.DataFrame,
    symbols: Sequence[str],
    dates: pd.DatetimeIndex,
    active_ranges: dict[str, tuple] | None = None,
) -> dict:
    """逐日 `is_st` 对比（symbol × date）⇒ TP / FP / FN / TN + precision / recall / F1。

    `active_ranges` 给定时，只统计每只标的在 `instruments/all.txt` 的上市区间内
    `[start, end]` 的日期；退市后的开放 GT 区间不得被算成面板期 ST。
    """
    p = _flag_matrix(pred_rows, symbols, dates)
    g = _flag_matrix(gt_rows, symbols, dates)
    if active_ranges is None:
        mask = np.ones_like(p, dtype=bool)
    else:
        mask = np.zeros_like(p, dtype=bool)
        for i, sym in enumerate(symbols):
            key = str(sym).zfill(6)
            if key not in active_ranges:
                raise KeyError(f"active_ranges 缺少标的 {key} 的上市区间")
            start, end = active_ranges[key]
            mask[i] = (dates >= pd.Timestamp(start).normalize()) & (dates <= pd.Timestamp(end).normalize())
    tp = int((p & g & mask).sum())
    fp = int((p & ~g & mask).sum())
    fn = int((~p & g & mask).sum())
    tn = int((~p & ~g & mask).sum())
    prec = tp / (tp + fp) if tp + fp else float("nan")
    rec = tp / (tp + fn) if tp + fn else float("nan")
    f1 = 2 * prec * rec / (prec + rec) if tp and (prec + rec) else float("nan")
    return {
        "n_symbols": int(len(symbols)),
        "n_days": int(len(dates)),
        "first_date": str(pd.Timestamp(dates[0]).date()),
        "last_date": str(pd.Timestamp(dates[-1]).date()),
        "n_cells": int(mask.sum()),
        "n_inactive_cells_excluded": int(mask.size - mask.sum()),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": float(prec),
        "recall": float(rec),
        "f1": float(f1),
    }
