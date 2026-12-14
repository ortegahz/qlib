"""v8 ST 历史重建（巨潮公告标题）的纯函数单测 —— 无网络、无 IO。

🔴 标题样本全部取自 2026-12-14 实测的巨潮公告（深市 ground truth 对照样本
000972 / 000611 / 000806 / 000005 与沪市 600053 / 600079），不是臆造。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.data.st_announcements import (  # noqa: E402
    SOURCE,
    build_intervals,
    classify_title,
    clean_title,
    day_level_metrics,
    effective_date,
    events_from_announcements,
    flags_from_name,
    next_trading_day,
    parse_name_change_text,
)

#: 测试用日历＝工作日去掉 2021 劳动节（05-03~05-05）⇒ 2021-04-30（周五）的下一个交易日是 2021-05-06
CAL = pd.DatetimeIndex(
    pd.bdate_range("2012-01-01", "2026-12-31").difference(pd.DatetimeIndex(["2021-05-03", "2021-05-04", "2021-05-05"]))
)

ON_CASES = [
    ("关于公司股票交易被实行退市风险警示、其他风险警示暨停牌的公告", {"delist": True, "other": True}),
    ("关于公司股票实行退市风险警示特别处理的公告", {"delist": True}),
    ("关于公司股票交易实行其他风险警示的公告", {"other": True}),
    ("关于公司股票实施退市风险警示暨停复牌的公告", {"delist": True}),
    ("关于公司股票将被实施退市风险警示及继续实施其他风险警示暨股票停复牌的公告", {"delist": True, "other": True}),
    ("关于公司股票交易被实施退市风险警示暨停牌的公告", {"delist": True}),
    (
        "关于法院裁定受理公司及子公司红色番茄重整及指定管理人暨公司股票交易将停牌一天并被实施退市风险警示的公告",
        {"delist": True},
    ),
    ("关于实施其他风险警示暨停牌的公告", {"other": True}),
    ("关于股票交易实施其他风险警示暨公司股票停牌的提示性公告", {"other": True}),
]
OFF_CASES = [
    ("关于撤销退市风险警示及其他风险警示的公告", {"delist": False, "other": False}),
    ("关于撤销公司股票交易退市风险警示的公告", {"delist": False}),
    ("关于公司股票交易撤销退市风险警示暨股票停复牌的公告", {"delist": False}),
    ("关于撤销股票交易退市风险警示的公告", {"delist": False}),
    ("关于撤销其他风险警示暨停牌的公告", {"other": False}),
]
TRANSITION_CASES = [
    ("关于撤销退市风险警示并继续实施其他风险警示暨停牌的公告", {"delist": False, "other": True}),
    ("关于公司股票撤销退市风险警示并实施其他风险警示的公告", {"delist": False, "other": True}),
]
NEGATED_OR_WARNING_TITLES = [
    "股票存在被实施退市风险警示及暂停上市风险的提示性公告",
    "2015年度业绩预告及存在被实施退市风险警示的提示性公告",
    "关于关联方资金占用清欠工作完成及股票交易不用被实行其他风险警示的公告",
    "关于公司股票交易不用实行其他风险警示的意见",
    "关于公司股票交易未被实施其他风险警示的公告",
]
NONE_TITLES = [
    "关于申请撤销公司股票交易风险警示的公告",
    "关于申请公司股票交易撤销退市风险警示的进展公告",
    "关于申请撤销退市风险警示并实施其他风险警示的公告",
    "关于撤销公司股票交易退市风险警示进展的提示性公告",
    "关于公司股票可能被实施退市风险警示的提示性公告",
    "关于公司股票交易可能被实行退市风险警示的第三次风险提示性公告",
    "关于申请撤销退市风险警示的进展公告",
    "关于收到公司股票终止上市决定的公告",
    "关于公司股票进入退市整理期交易的公告",
    "股票进入退市整理期交易的第二次风险提示公告",
    "关于公司股票终止上市暨摘牌的公告",
    "第九届董事会第十二次会议决议公告",
    "",
]


@pytest.mark.parametrize("t,expect", ON_CASES)
def test_on_titles(t, expect):
    assert classify_title(t) == expect


@pytest.mark.parametrize("t,expect", OFF_CASES)
def test_off_titles(t, expect):
    assert classify_title(t) == expect


@pytest.mark.parametrize("t,expect", TRANSITION_CASES)
def test_transition_titles_keep_is_st(t, expect):
    """*ST → ST 的过渡：只翻 delist，other 仍 True ⇒ is_st 不变。"""
    assert classify_title(t) == expect


@pytest.mark.parametrize("t", NONE_TITLES)
def test_none_titles(t):
    assert classify_title(t) == {}


@pytest.mark.parametrize("t", NEGATED_OR_WARNING_TITLES)
def test_warning_or_negated_titles_do_not_change_state(t):
    assert classify_title(t) == {}


def test_other_special_treatment_and_legacy_spellings():
    assert classify_title("关于公司股票交易被实行其他特别处理的提示性公告") == {"other": True}
    assert classify_title("关于撤销退市风险警示及其他特别处理的公告") == {"delist": False, "other": False}
    assert classify_title("关于撤消公司股票交易退市风险警示的公告") == {"delist": False}
    assert classify_title("退市风险警示的特别处理公告") == {"delist": True}


def test_continue_implementation_overrides_same_flag_revoke():
    title = "关于撤销公司股票因重整而被实施的退市风险警示暨继续被实施退市风险警示的公告"
    assert classify_title(title) == {"delist": True}
    title = "关于撤销退市风险警示并继续实施其他风险警示暨停牌的公告"
    assert classify_title(title) == {"delist": False, "other": True}


def test_flags_from_name():
    assert flags_from_name("*ST 商务") == {"delist": True, "other": False, "period": False}
    assert flags_from_name("S*ST仁和") == {"delist": True, "other": False, "period": False}
    assert flags_from_name("ST 仁和") == {"delist": False, "other": True, "period": False}
    assert flags_from_name("GST光华") == {"delist": False, "other": True, "period": False}
    assert flags_from_name("三湘股份") == {"delist": False, "other": False, "period": False}
    assert flags_from_name("退市整理") == {"delist": False, "other": False, "period": True}


def test_parse_name_change_text_dated_and_resume():
    cal = pd.DatetimeIndex(pd.bdate_range("2007-01-01", "2013-01-01"))
    text = "公司股票将于2007年3月29日恢复交易。复牌之日起股票简称由“S*ST 仁和”变更为“ST 仁和”。"
    ev = parse_name_change_text(text, "股票恢复交易及股票简称变更公告", "2007-03-29", cal)
    assert ev["eff_date"] == "2007-03-29"
    assert ev["new_name"] == "ST仁和"
    assert ev["changes"] == {"delist": False, "other": True, "period": False}
    assert ev["priority"] == 1

    text = "公司股票将于2012年8月3日起恢复上市并使用新的证券简称“三湘股份”。"
    ev = parse_name_change_text(text, "关于变更证券简称的公告", "2012-07-28", cal)
    assert ev["eff_date"] == "2012-08-03"
    assert ev["new_name"] == "三湘股份"
    assert ev["changes"] == {"delist": False, "other": False, "period": False}


def test_parse_name_change_text_prefers_current_dated_change():
    cal = pd.DatetimeIndex(pd.bdate_range("2009-01-01", "2013-01-01"))
    text = (
        "2010年4月19日股票简称由“ST钛白”变更为“*ST钛白”。"
        "证券简称自2012年12月27日起由“*ST钛白”变更为“中核钛白”。"
    )
    ev = parse_name_change_text(text, "关于撤销退市风险警示的提示性公告", "2012-12-26", cal)
    assert ev["eff_date"] == "2012-12-27"
    assert ev["new_name"] == "中核钛白"


def test_parse_name_change_text_uses_state_start_and_nearest_change():
    cal = pd.DatetimeIndex(pd.bdate_range("2013-01-01", "2014-12-31"))
    text = (
        "撤销退市风险警示的起始日：2014年4月16日。"
        "公司股票撤销退市风险警示后，证券简称由*ST珠江、*ST珠江B变更为珠江控股、珠江B。"
        "历史背景：自2013年3月29日起，股票简称由ST珠江变更为*ST珠江。"
    )
    ev = parse_name_change_text(text, "关于公司股票撤消退市风险警示的公告", "2014-04-15", cal)
    assert ev["eff_date"] == "2014-04-16"
    assert ev["new_name"] == "珠江控股"


def test_parse_name_change_text_handles_state_sentence_and_sanitizes_name():
    cal = pd.DatetimeIndex(pd.bdate_range("2009-01-01", "2021-01-01"))
    text = "公司股票自2020年6月12日起被实行其他风险警示，股票简称由“*ST生物”变更为“ST生物”。"
    ev = parse_name_change_text(text, "关于股票撤销退市风险警示并被实行其他风险警示的公告", "2020-06-11", cal)
    assert ev["eff_date"] == "2020-06-12"
    assert ev["new_name"] == "ST生物"

    text = "自2013年4月3日起撤销公司股票交易其他特别处理，公司股票简称由“ST泰复”变更为“泰复实业”。"
    ev = parse_name_change_text(text, "关于撤销股票交易其他特别处理的公告", "2013-04-02", cal)
    assert ev["eff_date"] == "2013-04-03"
    assert ev["new_name"] == "泰复实业"

    text = "证券简称由：“*ST传媒”变更为“*ST传媒”。"
    ev = parse_name_change_text(text, "关于股票交易实行退市风险警示特别处理的公告", "2010-04-22", cal)
    assert ev["new_name"] == "*ST传媒"


def test_parse_name_change_text_skips_proposal_and_warning():
    cal = pd.DatetimeIndex(pd.bdate_range("2020-01-01", "2021-01-01"))
    text = "如获批准，公司股票简称将由“*ST甲”变更为“甲股份”。"
    assert parse_name_change_text(text, "关于申请变更证券简称的公告", "2020-06-01", cal) is None
    assert parse_name_change_text(text, "关于拟变更证券简称的公告", "2020-06-01", cal) is None


def test_delist_period_first_day():
    assert classify_title("关于公司股票进入退市整理期交易首日的风险提示公告") == {"period": True}
    assert classify_title("股票进入退市整理期交易首日的风险提示公告") == {"period": True}


def test_clean_title_strips_em_tags_and_spaces():
    assert clean_title("关于公司股票被实施<em>退市</em><em>风险</em><em>警示</em>的公告") == "关于公司股票被实施退市风险警示的公告"
    assert classify_title("关于公司股票被实施<em>退市</em><em>风险</em><em>警示</em>的公告") == {"delist": True}


def test_next_trading_day_and_effective_date():
    assert next_trading_day("2021-04-30", CAL) == pd.Timestamp("2021-05-06")  # 节后首个交易日
    assert next_trading_day("2017-04-15", CAL) == pd.Timestamp("2017-04-17")  # 周六 → 周一
    # 交易日公告 ⇒ 下一个交易日
    assert effective_date("2021-04-23", CAL) == pd.Timestamp("2021-04-26")
    # 非交易日公告 ⇒ 再下一个交易日（实测 000972：2017-04-15 周六 → 04-18；2025-03-29 周六 → 04-01）
    assert effective_date("2017-04-15", CAL) == pd.Timestamp("2017-04-18")
    assert effective_date("2025-03-29", CAL) == pd.Timestamp("2025-04-01")
    # 退市整理期「交易首日」⇒ 公告日当天
    assert effective_date("2022-06-07", CAL, same_day=True) == pd.Timestamp("2022-06-07")


def test_calendar_end_events_are_ignored_unless_same_day():
    """全区间 raw 可能含日历末尾之后的公告：不能抛错，也不能倒灌进 PIT 面板。"""
    cal = pd.DatetimeIndex(pd.bdate_range("2026-11-25", "2026-12-01"))
    rows = [
        {"title": "关于公司股票交易被实施退市风险警示暨停牌的公告", "date": "2026-11-30"},
        {"title": "关于公司股票交易被实施其他风险警示暨停牌的公告", "date": "2026-12-01"},
        {"title": "关于撤销退市风险警示及其他风险警示的公告", "date": "2026-12-02"},
        {"title": "关于公司股票进入退市整理期交易首日的风险提示公告", "date": "2026-12-01"},
    ]
    got = events_from_announcements(rows, cal)
    assert [(e["ann_date"], e["eff_date"], e["changes"]) for e in got] == [
        ("2026-11-30", "2026-12-01", {"delist": True}),
        ("2026-12-01", "2026-12-01", {"period": True}),
    ]
    assert effective_date("2026-12-01", cal, allow_end=True) is None
    assert effective_date("2026-12-02", cal, allow_end=True) is None
    with pytest.raises(ValueError, match="之后没有交易日"):
        effective_date("2026-12-01", cal)


def test_events_match_ground_truth_samples():
    rows = [
        {"title": "关于撤销退市风险警示及其他风险警示的公告", "date": "2013-11-05"},  # GT 000972 off 2013-11-06
        {"title": "关于公司股票撤销退市风险警示并实施其他风险警示的公告", "date": "2018-11-01"},  # 过渡
        {"title": "关于公司股票交易被实行退市风险警示、其他风险警示暨停牌的公告", "date": "2021-04-23"},  # GT on 2021-04-26
        {"title": "关于撤销退市风险警示并继续实施其他风险警示暨停牌的公告", "date": "2022-07-12"},  # 过渡
        {"title": "关于撤销其他风险警示暨停牌的公告", "date": "2023-04-14"},  # GT off 2023-04-17
        {"title": "关于公司股票交易被实施退市风险警示暨停牌的公告", "date": "2021-04-30"},  # GT 000611 on 2021-05-06
        {"title": "关于公司股票进入退市整理期交易首日的风险提示公告", "date": "2022-06-07"},  # GT 退市整理期 2022-06-07
        {"title": "关于公司股票实行退市风险警示特别处理的公告", "date": "2017-04-15"},  # GT 000972 on 2017-04-18
        {"title": "关于公司股票交易被实施退市风险警示暨停牌的公告", "date": "2025-03-29"},  # GT 000972 on 2025-04-01
    ]
    ev = events_from_announcements(rows, CAL)
    got = [(e["ann_date"], e["eff_date"], e["changes"]) for e in ev]
    assert got == [
        ("2013-11-05", "2013-11-06", {"delist": False, "other": False}),
        ("2017-04-15", "2017-04-18", {"delist": True}),
        ("2018-11-01", "2018-11-02", {"delist": False, "other": True}),
        ("2021-04-23", "2021-04-26", {"delist": True, "other": True}),
        ("2021-04-30", "2021-05-06", {"delist": True}),
        ("2022-06-07", "2022-06-07", {"period": True}),
        ("2022-07-12", "2022-07-13", {"delist": False, "other": True}),
        ("2023-04-14", "2023-04-17", {"other": False}),
        ("2025-03-29", "2025-04-01", {"delist": True}),
    ]


def _ev(eff, changes, ann=None):
    return {"eff_date": eff, "ann_date": ann or eff, "changes": changes, "title": ""}


def test_build_intervals_simple_toggle():
    ev = [
        _ev("2015-04-30", {"delist": True}),
        _ev("2017-06-08", {"delist": False}),
        _ev("2019-05-06", {"delist": True}),
        _ev("2020-07-24", {"delist": True}),  # 重复 on ⇒ 不变
        _ev("2022-06-07", {"period": True}),
    ]
    rows = build_intervals("000611", ev)
    assert [(r["start_date"], r["end_date"]) for r in rows] == [("2015-04-30", "2017-06-08"), ("2019-05-06", "")]
    assert all(r["is_st"] is True and r["source"] == SOURCE and r["symbol"] == "000611" for r in rows)


def test_build_intervals_two_flags_000806_regression():
    """🔴 实测 000806：撤销退市风险警示时**其他风险警示仍在** ⇒ is_st 不能断。"""
    ev = [
        _ev("2019-03-29", {"other": True}),  # ST
        _ev("2020-06-01", {"delist": True}),  # *ST
        _ev("2021-05-10", {"delist": False}),  # 撤销退市风险警示，其他风险警示仍在 ⇒ 仍 ST
        _ev("2021-06-22", {"delist": False, "other": True}),  # 名称 *ST → ST
        _ev("2022-05-05", {"delist": True, "other": True}),  # 又 *ST
        _ev("2023-06-13", {"period": True}),  # 退市整理期
    ]
    rows = build_intervals("000806", ev)
    assert [(r["start_date"], r["end_date"]) for r in rows] == [("2019-03-29", "")]


def test_build_intervals_other_off_closes_when_delist_already_off():
    ev = [
        _ev("2018-11-02", {"delist": False, "other": True}),
        _ev("2023-04-17", {"other": False}),
    ]
    rows = build_intervals("000972", ev)
    assert [(r["start_date"], r["end_date"]) for r in rows] == [("2018-11-02", "2023-04-17")]


def test_name_event_overrides_same_day_title_event():
    ev = [
        _ev("2020-06-01", {"delist": True}),
        {
            "eff_date": "2020-06-01",
            "ann_date": "2020-05-29",
            "changes": {"delist": False, "other": False, "period": False},
            "title": "关于变更证券简称的公告",
            "priority": 1,
        },
    ]
    assert build_intervals("000001", ev) == []


def test_old_regime_special_treatment_maps_to_delist():
    """实测 000005：2003-04-15「实行特别处理」→ 2004-05-17「撤销退市风险警示」必须能把区间关掉。"""
    assert classify_title("关于股票交易实行特别处理的公告") == {"delist": True}
    assert classify_title("董事会关于撤销退市风险警示的公告") == {"delist": False}
    rows = build_intervals(
        "000005",
        [
            _ev("2003-04-16", {"delist": True}),
            _ev("2004-05-18", {"delist": False}),
            _ev("2021-05-06", {"other": True}),
        ],
    )
    assert [(r["start_date"], r["end_date"]) for r in rows] == [("2003-04-16", "2004-05-18"), ("2021-05-06", "")]


def test_day_level_metrics():
    dates = pd.DatetimeIndex(pd.bdate_range("2020-01-01", "2020-01-10"))
    gt = pd.DataFrame(
        [
            {"symbol": "000001", "start_date": "2020-01-01", "end_date": "2020-01-06", "is_st": True},
            {"symbol": "000002", "start_date": "2020-01-08", "end_date": "", "is_st": True},
        ]
    )
    pred = pd.DataFrame(
        [
            {"symbol": "000001", "start_date": "2020-01-01", "end_date": "2020-01-06", "is_st": True},
            {"symbol": "000002", "start_date": "2020-01-06", "end_date": "", "is_st": True},
        ]
    )
    m = day_level_metrics(pred, gt, ["000001", "000002"], dates)
    # 000001：GT = pred（01-01~01-03，3 日）；000002：GT 01-08 起（3 日），pred 01-06 起（5 日）⇒ TP 3 / FP 2 / FN 0
    assert m["n_days"] == 8
    assert m["tp"] == 6 and m["fp"] == 2 and m["fn"] == 0
    assert m["precision"] == pytest.approx(6 / 8)
    assert m["recall"] == pytest.approx(1.0)


def test_day_level_metrics_masks_inactive_ranges():
    dates = pd.DatetimeIndex(pd.bdate_range("2020-01-01", "2020-01-10"))
    gt = pd.DataFrame([{"symbol": "000001", "start_date": "2020-01-01", "end_date": "", "is_st": True}])
    pred = pd.DataFrame([{"symbol": "000001", "start_date": "2020-01-01", "end_date": "", "is_st": True}])
    m = day_level_metrics(
        pred,
        gt,
        ["000001"],
        dates,
        active_ranges={"000001": ("2020-01-01", "2020-01-03")},
    )
    assert m["n_cells"] == 3
    assert m["n_inactive_cells_excluded"] == 5
    assert m["tp"] == 3 and m["fp"] == 0 and m["fn"] == 0 and m["tn"] == 0
    with pytest.raises(KeyError, match="000002"):
        day_level_metrics(pred, gt, ["000002"], dates, active_ranges={"000001": ("2020-01-01", "2020-01-03")})


# --------------------------------------------------------------------------------------
# 2026-12-14 复验（深市 867 只重解析 precision 0.7422 → 0.9299 仍不达标）定位出的四类缺陷
# --------------------------------------------------------------------------------------


def test_revoke_not_approved_is_not_a_revoke():
    """实测 000025：2005-06-04「申请撤消ST特别处理未获批准」被旧逻辑当成撤销 ⇒ fp=3515（全部交易日）。"""
    assert classify_title("关于申请撤消ST特别处理未获批准的公告") == {}
    assert classify_title("关于申请撤销退市风险警示未获通过的公告") == {}


def test_revoked_object_phrase_is_not_a_new_implementation():
    """实测 000981：2012-04-06「撤销公司股票实行其他特别处理」里的 `实行` 属于被撤销对象。"""
    assert classify_title("关于撤销公司股票实行其他特别处理的公告") == {"other": False}
    assert classify_title("关于撤销股票交易实行退市风险警示的公告") == {"delist": False}
    # 有并列/继续标记 ⇒ 真的继续实施，不能被压掉
    assert classify_title("关于撤销退市风险警示并继续被实施退市风险警示的公告") == {"delist": True}


def test_old_regime_revoke_clears_both_flags():
    """实测 000025：旧制度裸「特别处理」是单一口径 ⇒ 撤销必须同时关掉 delist 与 other。"""
    assert classify_title("董事会关于撤销股票交易特别处理的公告") == {"delist": False, "other": False}
    # 新制度措辞不受影响
    assert classify_title("关于撤销退市风险警示及其他特别处理的公告") == {"delist": False, "other": False}
    assert classify_title("董事会关于撤销退市风险警示的公告") == {"delist": False}


def test_bare_delist_risk_wording_is_matched():
    """实测 000677：2016-03-24「关于公司撤销股票交易退市风险的公告」不含「风险警示」四字。"""
    assert classify_title("关于公司撤销股票交易退市风险的公告") == {"delist": False}
    assert classify_title("关于公司股票交易被实行退市风险的公告") == {"delist": True}
    # 「被提示存在退市风险」不是实施
    assert classify_title("关于公司股票被提示存在退市风险的公告") == {}
    assert classify_title("关于公司股票存在退市风险的提示性公告") == {}


def test_000025_chain_closes_after_old_regime_revoke():
    cal = pd.DatetimeIndex(pd.bdate_range("2005-01-01", "2007-12-31"))  # CAL 从 2012 起，覆盖不到 2006
    rows = [
        {"title": "关于申请撤消ST特别处理未获批准的公告", "date": "2005-06-04"},
        {"title": "董事会关于撤销股票交易特别处理的公告", "date": "2006-03-07"},
    ]
    ev = events_from_announcements(rows, cal)
    ev.append(
        {
            "eff_date": "2006-01-05",
            "ann_date": "2006-01-04",
            "changes": flags_from_name("GST特力A"),
            "title": "关于变更股票简称及股权分置改革实施相关事项的公告",
            "priority": 1,
        }
    )
    got = [(r["start_date"], r["end_date"]) for r in build_intervals("000025", ev)]
    assert got == [("2006-01-05", "2006-03-08")]


def test_parse_name_change_rejects_non_short_name():
    cal = pd.DatetimeIndex(pd.bdate_range("2011-01-01", "2012-12-31"))
    bad = "生产和销售精对苯二甲酸（PTA）和聚酯纤维（涤纶）等相关产品"
    text = f"公司名称变更为{bad}，证券简称变更为“{bad}”。"
    assert parse_name_change_text(text, "关于变更公司名称和证券简称的公告", "2011-06-07", cal) is None
    text = "自2011年6月8日起，公司证券简称变更为“10%”。"
    assert parse_name_change_text(text, "关于变更证券简称的公告", "2011-06-07", cal) is None
    text = "自2011年6月8日起，公司证券简称变更为“有色金属冶炼和压延加工业”。"
    assert parse_name_change_text(text, "关于变更证券简称的公告", "2011-06-07", cal) is None


def test_parse_name_change_drops_name_that_still_carries_revoked_flag():
    """实测 000737 2012-05-21 / 000703 2011-06-07：撤销公告正文里抓到的是**旧简称**。"""
    cal = pd.DatetimeIndex(pd.bdate_range("2011-01-01", "2013-12-31"))
    text = "公司股票自2012年5月22日起撤销退市风险警示，股票简称由“*ST南风”变更为“*ST南风”。"
    assert parse_name_change_text(text, "关于撤销股票交易退市风险警示的公告", "2012-05-21", cal) is None
    text = "撤销其他特别处理的起始日：2011年6月8日。股票简称由“ST光华”变更为“ST光华”。"
    assert parse_name_change_text(text, "关于撤销股票交易其他特别处理的公告", "2011-06-07", cal) is None
    # 撤销退市风险警示后变成 ST（other 档）⇒ 不是冲突，必须保留
    text = "自2011年8月26日起，公司股票简称由“*ST兰光”变更为“ST兰光”。"
    ev = parse_name_change_text(text, "关于撤销公司股票交易退市风险警示的公告", "2011-08-19", cal)
    assert ev is not None and ev["new_name"] == "ST兰光"
    assert ev["changes"] == {"delist": False, "other": True, "period": False}


def test_parse_name_change_ignores_far_historical_dated_change():
    """实测 000005 / 000981：公告正文的历史背景把生效日拖到公告日前几个月。"""
    cal = pd.DatetimeIndex(pd.bdate_range("2010-01-01", "2016-12-31"))
    text = "历史背景：自2011年8月26日起，股票简称由“ST兰光”变更为“*ST兰光”。"
    ev = parse_name_change_text(text, "关于变更证券简称的公告", "2015-04-06", cal)
    assert ev is not None
    assert ev["eff_date"] != "2011-08-26"
    assert ev["eff_date"] == "2015-04-07"  # 回落 generic + 公告日下一个交易日


def test_postfix_revoke_wording_is_matched():
    """实测 600703：2009-01-22「其他特别处理**撤销**」——风险词在「撤销」之前。"""
    assert classify_title("关于公司股票交易其他特别处理撤销的公告") == {"other": False}
    assert classify_title("关于公司股票交易退市风险警示撤销的公告") == {"delist": False}
    # 前缀式不受影响
    assert classify_title("关于撤销其他风险警示暨停牌的公告") == {"other": False}


def test_not_submitted_revoke_is_not_a_revoke():
    """实测 603843：2026-04-30「关于**暂不提交**撤销股票退市风险警示的提示性公告」。"""
    assert classify_title("正平股份关于暂不提交撤销股票退市风险警示的提示性公告") == {}
    assert classify_title("关于不申请撤销退市风险警示的公告") == {}


def test_600703_chain_closes_after_postfix_revoke():
    """实测 600703 三安光电：2006 实行 → 2008 更名 ST三安 → 2009「其他特别处理撤销」必须关区间。"""
    cal = pd.DatetimeIndex(pd.bdate_range("2005-01-01", "2010-12-31"))
    rows = [
        {"title": "关于股票交易实行退市风险警示特别处理的公告", "date": "2006-04-28"},
        {"title": "关于公司股票交易其他特别处理撤销的公告", "date": "2009-01-22"},
    ]
    ev = events_from_announcements(rows, cal)
    # 2008-07-09 更名公告的 PDF 名称事件（ST三安 ⇒ other=True）
    ev.append(
        {
            "eff_date": "2008-07-14",
            "ann_date": "2008-07-09",
            "changes": flags_from_name("ST三安"),
            "title": "关于公司更名及公司股票简称变更的公告",
            "priority": 1,
        }
    )
    got = [(r["start_date"], r["end_date"]) for r in build_intervals("600703", ev)]
    # 测试日历是纯工作日（无五一假期）⇒ 2006-04-28 的下一个交易日是 05-01；真实日历是 05-08
    assert got == [("2006-05-01", "2009-01-23")]
    # 撤销公告正文抓到的仍是旧简称 ST三安 ⇒ 名称事件必须被撤销一致性丢弃
    text = "公司股票交易其他特别处理撤销，证券简称变更为“ST三安”。"
    assert parse_name_change_text(text, "关于公司股票交易其他特别处理撤销的公告", "2009-01-22", cal) is None
