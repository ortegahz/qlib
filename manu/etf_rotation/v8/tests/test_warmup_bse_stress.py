"""Milestone 0（2026-12-11）新增能力单测：warmup 前缀 / 北交所剔除 / PIT 缺口披露 / 尾部惩罚压力测试。

🔴 隔离纪律：本文件**不读、不写** `manu/etf_rotation/v5|v6`；全部用 `MockSource` + `tmp_path` 造数，
**不依赖真实 cn_data / 真实外部 PIT 文件**。

被测对象 = `v8/probes/run_phase3_strict_windowed.py` 里新加的**纯函数 / 阶段函数**
（`resolve_fetch_start` / `fold_calendar` / `apply_bse_exclusion` / `build_stage1_universe` /
`pit_coverage_report` / `daily_unknown_weights` / `stress_nav` / `deliverables_check`）。
"""

from __future__ import annotations

import copy
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.config_v8 import EMBARGO_DAYS, PREDICT_DAYS, TRAIN_DAYS, board_of  # noqa: E402
from v8.data.external import bare_code  # noqa: E402
from v8.data.mock_source import MockSource  # noqa: E402
from v8.features.chunked import compute_market_return  # noqa: E402
from v8.features.factors import FACTORS, compute_factors, factor_names  # noqa: E402
from v8.features.split import walk_forward_splits  # noqa: E402
from v8.probes import run_phase3_strict_windowed as probe  # noqa: E402
from v8.probes.run_phase3_ablation import sample_symbols  # noqa: E402

SEED = 20261210
FACTORS_60 = [n for n in factor_names() if FACTORS[n].window == 60]


# ------------------------------------------------------------------ warmup
def test_defaults_locked_by_user_20261214():
    """🔴 2026-12-14 用户拍板（`rules.md §十四.199`）：默认起点 2012-09-06 ＋ 默认 warmup 60。"""
    assert probe.DEFAULT_START == "2012-09-06"
    src = Path(probe.__file__).read_text(encoding="utf-8")
    m = re.search(r'"--warmup-days",\s*type=int,\s*default=(\d+)', src)
    assert m is not None and int(m.group(1)) == 60, "`--warmup-days` 默认值必须是 60"


def test_launcher_default_warmup_is_60():
    """启动器缺省 WARMUP_DAYS 也必须是 60（不许只在探针里改）。"""
    launcher = Path(probe.__file__).with_name("launch_full_when_idle.sh")
    text = launcher.read_text(encoding="utf-8")
    assert "WARMUP_DAYS=${WARMUP_DAYS:-60}" in text
    assert "WARMUP_DAYS=${WARMUP_DAYS:-0}" not in text


def test_current_industry_snapshot_is_opt_in_only():
    """🔴 当前行业快照含前视成分：默认关；旧 `--no-bulk...` 仍能强制关闭。"""
    assert probe.allow_current_industry_snapshot(SimpleNamespace()) is False
    assert probe.allow_current_industry_snapshot(SimpleNamespace(allow_current_industry_snapshot=True)) is True
    assert (
        probe.allow_current_industry_snapshot(
            SimpleNamespace(allow_current_industry_snapshot=True, no_bulk_industry_fallback=True)
        )
        is False
    )
    src = Path(probe.__file__).read_text(encoding="utf-8")
    assert '"--allow-current-industry-snapshot"' in src


def test_split_and_nan_gate_defaults_locked_by_user_20261214():
    """🔴 2026-12-14 用户拍板：折几何 = drop_previous_test（训练窗不许含上一折测试期）、
    特征 NaN 门禁 = all_60d；`assert_only` 实测 fail-closed ⇒ 不得作默认。"""
    src = Path(probe.__file__).read_text(encoding="utf-8")
    assert re.search(r'"--split-mode"[\s\S]{0,240}?default="drop_previous_test"', src)
    assert re.search(r'"--feature-nan-gate"[\s\S]{0,320}?default="all_60d"', src)
    assert not re.search(r'"--feature-nan-gate"[\s\S]{0,320}?default="assert_only"', src)


def test_drop_previous_test_never_trains_on_previous_test_window():
    """拍板口径的硬断言：第 k 折训练窗**不含**第 k-1 折测试窗的任何一天。"""
    from v8.features.split import make_splits

    dates = pd.DatetimeIndex(pd.bdate_range("2012-01-02", "2026-12-01"))
    splits = make_splits(dates, "drop_previous_test", TRAIN_DAYS, PREDICT_DAYS, EMBARGO_DAYS)
    assert len(splits) > 1
    for k in range(1, len(splits)):
        tr_prev, te_prev = splits[k - 1]
        tr_cur, _te_cur = splits[k]
        assert not set(te_prev).intersection(set(tr_cur)), f"第 {k} 折训练窗含上一折测试日"


def test_same_source_sample_excludes_bse_and_indices():
    symbols = [
        "SH600001", "SH600002", "SH600003", "SH600004",
        "SZ300001", "SZ300002", "SH688001", "SH688002",
        "BJ430001", "BJ430002", "SH000300", "SZ399300",
    ]
    inst = pd.DataFrame(
        {
            "symbol": symbols,
            "start_date": pd.Timestamp("2020-01-01"),
            "end_date": pd.Timestamp("2026-12-01"),
        }
    )
    picked, counts = sample_symbols(
        inst,
        pd.Timestamp("2020-01-01"),
        pd.Timestamp("2026-12-01"),
        6,
        20261210,
        exclude_bse=True,
        exclude_index_like=True,
    )
    assert len(picked) == 6
    assert len(set(picked)) == 6
    assert all(board_of(s) != "bse" for s in picked)
    assert all(str(s).upper()[:5] not in ("SH000", "SZ399") for s in picked)
    assert "bse" not in counts
    assert sum(counts.values()) == 6
    picked2, counts2 = sample_symbols(
        inst,
        pd.Timestamp("2020-01-01"),
        pd.Timestamp("2026-12-01"),
        6,
        20261210,
        exclude_bse=True,
        exclude_index_like=True,
    )
    assert picked2 == picked and counts2 == counts


def test_board_counts_exclude_index_like():
    """🔴 2026-12-14：`board_counts` 只数已剔除指数的标的 ⇒ sum == n_symbols（修「差 6 只」）。"""
    raw = ["SH600000", "SZ000001", "SZ300750", "SH688981", "BJ430017", "SH000300", "SH000852", "SH000905", "SH000906", "SH000985", "SZ399300"]
    kept, n_idx = probe.drop_index_like(raw)
    assert n_idx == 6
    assert kept == ["SH600000", "SZ000001", "SZ300750", "SH688981", "BJ430017"]
    counts = probe.board_counts_of(kept)
    assert counts == {"main": 2, "chinext": 1, "star": 1, "bse": 1}
    assert sum(counts.values()) == len(kept)


def test_resolve_fetch_start_walks_back_trading_days():
    cal = pd.DatetimeIndex(pd.bdate_range("2020-01-01", periods=10))
    start = cal[6]
    assert probe.resolve_fetch_start(cal, start, 0) == (pd.Timestamp(start), 0)
    fs, eff = probe.resolve_fetch_start(cal, start, 3)
    assert fs == cal[3] and eff == 3
    # 日历不足 ⇒ 截到首日 + 如实披露有效天数
    fs, eff = probe.resolve_fetch_start(cal, start, 99)
    assert fs == cal[0] and eff == 6


def _all_nan_60d_dates(factors: pd.DataFrame, dates) -> list:
    """在给定日期集合里，挑出「60 日因子**全 NaN**」的日期。"""
    f60 = factors[FACTORS_60]
    d = f60.index.get_level_values("date")
    win = f60[np.asarray(d.isin(pd.DatetimeIndex(dates)), dtype=bool)]
    return [pd.Timestamp(day) for day, grp in win.groupby(level="date") if bool(grp.isna().all().all())]


def test_warmup_first_fold_has_no_all_nan_60d_dates():
    """`--warmup-days 60` ⇒ 首折训练窗**不含**任何「60 日因子全 NaN」的日期（对照：不加 warmup 必有）。"""
    src = MockSource(
        n_symbols=12,
        n_days=700,
        seed=SEED,
        n_late_listings=0,
        n_delisted=0,
        n_suspended=0,
        n_nan_rows=0,
    )
    cal = pd.DatetimeIndex(src.calendar())
    symbols = src.symbols()
    end = cal[-1]

    # ---- 对照组：warmup=0（现有行为）⇒ 首折训练窗里一定有全 NaN 的 60 日因子日期
    start0 = cal[0]
    panel0 = src.fetch_reindexed(symbols, start0, end)
    f0 = compute_factors(panel0, market_ret=compute_market_return(panel0[["close"]]))
    dates0 = probe.fold_calendar(panel0.index.get_level_values("date").unique(), start0)
    splits0 = walk_forward_splits(dates0, TRAIN_DAYS, PREDICT_DAYS, EMBARGO_DAYS)
    bad0 = _all_nan_60d_dates(f0, dates0[splits0[0][0]])
    assert len(bad0) > 0, "对照组必须复现 warmup 污染（否则本测试没有鉴别力）"

    # ---- 实验组：warmup=60 ⇒ 折日历仍从 start 起，首折训练窗无全 NaN 日期
    start = cal[60]
    fetch_start, eff = probe.resolve_fetch_start(cal, start, 60)
    assert eff == 60 and fetch_start == cal[0]
    panel = src.fetch_reindexed(symbols, fetch_start, end)
    f = compute_factors(panel, market_ret=compute_market_return(panel[["close"]]))
    dates_all = probe.fold_calendar(panel.index.get_level_values("date").unique(), start)
    assert dates_all[0] == pd.Timestamp(start), "折日历必须仍从 start 起（warmup 行不进折）"
    splits = walk_forward_splits(dates_all, TRAIN_DAYS, PREDICT_DAYS, EMBARGO_DAYS)
    train_dates = dates_all[splits[0][0]]
    assert pd.Timestamp(train_dates[0]) == pd.Timestamp(start)
    assert _all_nan_60d_dates(f, train_dates) == []
    # warmup 前缀确实在面板里（只用于算因子，不进折）
    assert pd.Timestamp(panel.index.get_level_values("date").min()) == pd.Timestamp(fetch_start)


# ------------------------------------------------------------------ 北交所剔除
def _bse_fixture():
    src = MockSource(
        n_symbols=10,
        n_days=120,
        seed=SEED,
        n_late_listings=0,
        n_delisted=0,
        n_suspended=0,
        n_nan_rows=0,
    )
    cal = pd.DatetimeIndex(src.calendar())
    symbols = src.symbols()
    panel = src.fetch_reindexed(symbols, cal[0], cal[-1])
    return src, cal, symbols, panel


def test_bse_excluded_is_untradable_with_reason_code():
    src, cal, symbols, panel = _bse_fixture()
    u_ex, _mkt_ex, info_ex = probe.build_stage1_universe(
        src, panel, symbols, cal[0], cal[-1], None, exclude_bse=True
    )
    u_in, _mkt_in, info_in = probe.build_stage1_universe(
        src, panel, symbols, cal[0], cal[-1], None, exclude_bse=False
    )
    is_bse = np.asarray(u_in.index.get_level_values("symbol").map(board_of) == "bse", dtype=bool)
    assert is_bse.any(), "夹具必须含北交所标的"
    # 北交所行**全部**不可交易
    assert not bool(u_ex.loc[is_bse, "tradable"].any())
    # 剔除前本来可交易的北交所行 ⇒ 原因码 bse_excluded
    hit = list(u_in.index[is_bse & u_in["tradable"].to_numpy(dtype=bool)])
    assert len(hit) > 0
    assert (u_ex.loc[hit, "reason"] == probe.REASON_BSE_EXCLUDED).all()
    assert not bool(u_ex.loc[hit, "tradable"].any())
    # 其余行**逐位不变**（既有原因码计数口径不变）
    others = list(u_in.index.difference(pd.MultiIndex.from_tuples(hit, names=u_in.index.names)))
    assert u_ex.loc[others, "reason"].equals(u_in.loc[others, "reason"])
    assert u_ex.loc[others, "tradable"].equals(u_in.loc[others, "tradable"])
    assert info_ex["bse_excluded_rows"] == len(hit)
    assert info_in["bse_excluded_rows"] == 0
    assert info_ex["bse_symbols"] == info_in["bse_symbols"] > 0


def test_market_return_identical_with_and_without_bse_exclusion():
    """🔴 市场收益代理口径不变：剔除北交所**只**影响候选池，不影响市场收益序列。"""
    src, cal, symbols, panel = _bse_fixture()
    _u_ex, mkt_ex, _i = probe.build_stage1_universe(
        src, panel, symbols, cal[0], cal[-1], None, exclude_bse=True
    )
    _u_in, mkt_in, _j = probe.build_stage1_universe(
        src, panel, symbols, cal[0], cal[-1], None, exclude_bse=False
    )
    assert mkt_ex.index.equals(mkt_in.index)
    assert np.array_equal(mkt_ex.to_numpy(), mkt_in.to_numpy(), equal_nan=True)
    assert mkt_ex.equals(mkt_in)


# ------------------------------------------------------------------ 压力测试
def test_stress_nav_matches_hand_computation():
    idx = pd.date_range("2024-01-01", periods=3)
    nav = pd.Series([1.0, 1.1, 1.21], index=idx)
    w = pd.Series([0.0, 0.5, 0.25], index=idx)
    out = probe.stress_nav(nav, w, p=0.05, loss=0.40, h=5)
    # 手算：r = w × 0.05 × 0.40 / 5 = [0, 0.002, 0.001]
    assert out.iloc[0] == pytest.approx(1.0)
    assert out.iloc[1] == pytest.approx(1.1 * 0.998)
    assert out.iloc[2] == pytest.approx(1.21 * 0.998 * 0.999)
    # 基准 NAV 未被改动（只做披露性压力测试）
    assert nav.tolist() == [1.0, 1.1, 1.21]


def test_daily_unknown_weights_from_positions():
    d1, d2 = pd.Timestamp("2024-01-02"), pd.Timestamp("2024-01-03")
    positions = pd.DataFrame(
        {
            "date": [d1, d1, d2],
            "symbol": ["SH600000", "SZ000001", "SH600000"],
            "shares": [600, 400, 1000],
            "close": [1.0, 1.0, 1.0],
            "market_value": [60.0, 40.0, 100.0],
            "bought_date": [d1, d1, d1],
        }
    )
    nav = pd.Series([100.0, 200.0], index=[d1, d2])
    w = probe.daily_unknown_weights(positions, nav, {bare_code("SH600000")})
    assert w.loc[d1] == pytest.approx(0.6)
    assert w.loc[d2] == pytest.approx(0.5)
    # 无未知标的 ⇒ 全 0
    w0 = probe.daily_unknown_weights(positions, nav, set())
    assert float(w0.abs().sum()) == 0.0


# ------------------------------------------------------------------ PIT 缺口披露
def _write_external(root: Path) -> None:
    pd.DataFrame(
        {
            "symbol": ["600001", "000002"],
            "effective_date": ["2020-12-28", "2021-01-04"],
            "industry_l1": ["银行", "电子"],
            "source": ["cninfo_p_stock2110_pit"] * 2,
        }
    ).to_csv(root / "industry_sw_l1_pit.csv", index=False)
    pd.DataFrame(
        {
            "symbol": ["600001"],
            "公告日期": ["2020-12-30"],
            "变动日期": ["2020-12-01"],
            "总股本": [10000.0],
            "已流通股份": [8000.0],
        }
    ).to_csv(root / "shares_pit.csv", index=False)
    pd.DataFrame(
        {
            "symbol": ["000002"],
            "start_date": ["2019-01-02"],
            "end_date": [""],
            "name": ["测试股份"],
            "is_st": [False],
            "source": ["szse_name_change_pit"],
        }
    ).to_csv(root / "st_status_pit.csv", index=False)


def test_pit_coverage_report_per_year_and_gaps(tmp_path):
    _write_external(tmp_path)
    dates = pd.DatetimeIndex(
        ["2020-12-28", "2020-12-29", "2020-12-30", "2020-12-31", "2021-01-04", "2021-01-05"]
    )
    symbols = ["SH600001", "SZ000002", "SH600003"]
    inst = pd.DataFrame(
        {
            "symbol": symbols,
            "start_date": pd.to_datetime(["2019-01-02"] * 3),
            "end_date": pd.to_datetime(["2021-01-05", "2021-01-05", "2020-12-31"]),
        }
    )
    rep = probe.pit_coverage_report(dates, symbols, inst, tmp_path, tradable_by_year={2020: 6, 2021: 4})
    y2020 = next(r for r in rep["years"] if r["year"] == 2020)
    y2021 = next(r for r in rep["years"] if r["year"] == 2021)
    assert y2020["n_rows"] == 4 * 3 and y2021["n_rows"] == 2 * 3
    # 行业：600001 自 2020-12-28 全覆盖；000002 自 2021-01-04；600003 无
    assert y2020["industry_pit_ratio"] == pytest.approx(4 / 12)
    assert y2021["industry_pit_ratio"] == pytest.approx(4 / 6)
    # 股本：只有 600001，自 2020-12-30 起
    assert y2020["shares_pit_ratio"] == pytest.approx(2 / 12)
    assert y2021["shares_pit_ratio"] == pytest.approx(2 / 6)
    # ST 源只有深市 000002
    assert y2020["st_pit_ratio"] == pytest.approx(4 / 12)
    assert y2021["st_pit_ratio"] == pytest.approx(2 / 6)
    assert y2020["n_tradable_rows"] == 6 and y2021["n_tradable_rows"] == 4
    # 退市股（end_date < 面板末日）单列
    assert rep["delisted"]["n_symbols"] == 1
    assert rep["delisted"]["symbol_ratio"] == pytest.approx(1 / 3)
    # 沪市历史 ST 缺口单列（两只沪市都不在 ST 源里）
    assert rep["sh_historical_st_gap"]["n_symbols"] == 2
    assert rep["sh_historical_st_gap"]["symbol_ratio"] == pytest.approx(2 / 3)
    assert rep["st_gap_by_exchange"]["sz"]["n_symbols"] == 0


def test_pit_coverage_counts_sw_fallback_and_ann_coverage(tmp_path):
    """🔴 2026-12-15 修：① 退市股行业覆盖率必须计入申万 PIT 兜底（只给主表完全没有的标的）；
    ② 沪/北重建覆盖名单内无 ST 事件 ＝ 已知非 ST，不得再算进 ST 缺口；③ st_source_note 随 ann 表切换。"""
    _write_external(tmp_path)
    dates = pd.DatetimeIndex(["2020-12-28", "2020-12-29", "2020-12-30", "2020-12-31", "2021-01-04", "2021-01-05"])
    symbols = ["SH600001", "SZ000002", "SH600003"]
    inst = pd.DataFrame(
        {
            "symbol": symbols,
            "start_date": pd.to_datetime(["2019-01-02"] * 3),
            "end_date": pd.to_datetime(["2021-01-05", "2021-01-05", "2020-12-31"]),
        }
    )
    # 600003（退市股）主表没有行业 ⇒ 申万兜底必须顶上；600001 主表已有 ⇒ 兜底不得覆盖
    pd.DataFrame(
        {
            "symbol": ["600003", "600001"],
            "effective_date": ["2020-01-02", "2019-01-02"],
            "industry_l1": ["化工", "不应覆盖"],
            "source": ["sw_classify_pit_fallback"] * 2,
        }
    ).to_csv(tmp_path / "industry_sw_classify_pit.csv", index=False)
    rep = probe.pit_coverage_report(dates, symbols, inst, tmp_path, tradable_by_year={2020: 6, 2021: 4})
    assert rep["delisted"]["industry_pit_symbol_ratio"] == pytest.approx(1.0)  # 修复前是 0.0
    y2020 = next(r for r in rep["years"] if r["year"] == 2020)
    assert y2020["industry_pit_ratio"] == pytest.approx(4 / 12 + 4 / 12)  # 600001 + 600003 全年覆盖
    assert "未施加" in rep["st_source_note"]  # 还没有 ann 表 ⇒ 旧文案

    # 加 ann 表 + 通过校验 + 覆盖名单 ⇒ 缺口必须排除覆盖名单内的标的
    pd.DataFrame(
        {"symbol": ["600003"], "start_date": ["2020-01-02"], "end_date": [""], "name": [""], "is_st": [True], "source": ["cninfo_announcement_title_pit"]}
    ).to_csv(tmp_path / "st_status_pit_ann.csv", index=False)
    (tmp_path / "st_ann_validation.json").write_text(json.dumps({"pass": True}), encoding="utf-8")
    pd.DataFrame({"symbol": ["600001", "600003"], "source": ["cninfo_announcement_title_pit"] * 2}).to_csv(
        tmp_path / "st_ann_coverage.csv", index=False
    )
    rep2 = probe.pit_coverage_report(dates, symbols, inst, tmp_path, tradable_by_year={2020: 6, 2021: 4})
    assert "未施加" not in rep2["st_source_note"]
    assert "覆盖名单" in rep2["st_source_note"]
    assert rep2["sh_historical_st_gap"]["n_symbols"] == 0  # 600001/600003 都在覆盖名单里
    assert rep2["st_gap_by_exchange"]["total"]["n_symbols"] == 0


# ------------------------------------------------------------------ 交付件自检
def _full_payload() -> dict:
    perf = {
        side: {k: 0.0 for k in probe.REQUIRED_PERF_KEYS} for side in ("fee_pre", "fee_post")
    }
    exp = {
        "performance": perf,
        "turnover": {"annualized_two_sided": 1.0},
        "fees": {"total": 1.0},
        "fee_drag": {"fee_drag_ratio": 0.1},
        "failures": {},
        "summary": {},
        "yearly": {"fee_post": [], "fee_pre": []},
    }
    return {
        "signal": {"ic_statistics": {"ic_mean": 0.01}, "decile": {"n_days": 1}},
        "ablation": {name: copy.deepcopy(exp) for name in probe.REQUIRED_EXPERIMENTS},
        "pit_coverage": {"years": []},
        "stress": {"per_experiment": {}},
        "validation": {"bitwise_identical": True},
    }


def test_deliverables_check_reports_missing_items():
    full = _full_payload()
    ok = probe.deliverables_check(full, validate_in_memory=True)
    assert ok["complete"] is True and ok["missing"] == []

    broken = _full_payload()
    broken["ablation"]["Exp-2_hold_buffer"] = {"skipped": "deadline"}
    del broken["ablation"]["Exp-1_topk"]["performance"]["fee_post"]["calmar"]
    del broken["stress"]
    rep = probe.deliverables_check(broken, validate_in_memory=True)
    assert rep["complete"] is False
    assert "ablation.Exp-2_hold_buffer" in rep["missing"]
    assert "ablation.Exp-1_topk.performance.fee_post.calmar" in rep["missing"]
    assert "stress" in rep["missing"]
