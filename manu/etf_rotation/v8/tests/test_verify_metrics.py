"""`probes/verify_metrics.py` 独立重算器的正 / 负例单测（无网络、无回测）。"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.probes.verify_metrics import nav_metrics, verify  # noqa: E402


def _expected_metrics(values: list[float]) -> dict:
    """测试侧独立公式（不调用被测 `nav_metrics`）。"""
    s = pd.Series(values, dtype=float)
    ret = s.pct_change().iloc[1:]
    years = len(s) / 252.0
    annual = (s.iloc[-1] / s.iloc[0]) ** (1.0 / years) - 1.0
    sd = float(ret.std(ddof=1))
    mdd = float((s / s.cummax() - 1.0).min())
    return {
        "total_return": float(s.iloc[-1] / s.iloc[0] - 1.0),
        "annual_return": float(annual),
        "volatility": float(sd * math.sqrt(252.0)),
        "sharpe": float(ret.mean() / sd * math.sqrt(252.0)),
        "max_drawdown": mdd,
        "calmar": float(annual / abs(mdd)),
        "final_nav": float(s.iloc[-1]),
    }


def _fixture(tmp_path: Path) -> tuple[Path, Path]:
    dates = pd.bdate_range("2024-01-02", periods=3)
    nav = [1.0, 1.10, 1.05]
    gross = [1.0, 1.11, 1.07]  # 累计费用 0 / 0.01 / 0.02，单调不减
    series = tmp_path / "series"
    series.mkdir()
    pd.DataFrame({"date": dates, "nav": nav}).to_csv(series / "Exp-1_nav.csv", index=False)
    pd.DataFrame({"date": dates, "nav_gross": gross}).to_csv(series / "Exp-1_nav_gross.csv", index=False)
    pd.DataFrame(
        [
            {"side": "buy", "amount": 100.0, "total": 0.01},
            {"side": "sell", "amount": 50.0, "total": 0.01},
        ]
    ).to_csv(series / "Exp-1_trades.csv", index=False)

    avg_nav = sum(nav) / len(nav)
    years = len(nav) / 252.0
    exp = {
        "performance": {"fee_post": _expected_metrics(nav), "fee_pre": _expected_metrics(gross)},
        "turnover": {
            "buy_amount": 100.0,
            "sell_amount": 50.0,
            "two_sided_amount": 150.0,
            "avg_nav": avg_nav,
            "annualized_two_sided_avg_nav": 150.0 / avg_nav / years,
        },
        "fees": {"total": 0.02},
        "n_trades": 2,
    }
    product = tmp_path / "product.json"
    product.write_text(json.dumps({"meta": {"series_dir": str(series)}, "ablation": {"Exp-1": exp}}), encoding="utf-8")
    return product, series


def test_nav_metrics_matches_independent_formula():
    got = nav_metrics(pd.Series([1.0, 1.10, 1.05]))
    for key, expected in _expected_metrics([1.0, 1.10, 1.05]).items():
        assert got[key] == pytest.approx(expected, rel=1e-12, abs=1e-12)


def test_verify_positive_fixture_passes(tmp_path):
    product, _series = _fixture(tmp_path)
    out = verify(product)
    assert out["pass"] is True
    assert out["n_failed"] == 0
    assert out["n_checks"] >= 20


def test_verify_detects_tampered_metric(tmp_path):
    product, _series = _fixture(tmp_path)
    obj = json.loads(product.read_text(encoding="utf-8"))
    obj["ablation"]["Exp-1"]["performance"]["fee_post"]["sharpe"] += 0.25
    product.write_text(json.dumps(obj), encoding="utf-8")
    out = verify(product)
    assert out["pass"] is False
    assert any(c["metric"] == "fee_post.sharpe" for c in out["failed"])


def test_verify_detects_missing_series(tmp_path):
    product, series = _fixture(tmp_path)
    (series / "Exp-1_nav.csv").unlink()
    out = verify(product)
    assert out["pass"] is False
    assert out["failed"] == [
        {"exp": "Exp-1", "metric": "series", "actual": "缺失", "expected": str(series / "Exp-1_nav.csv"), "ok": False}
    ]


def test_verify_detects_fee_identity_break(tmp_path):
    product, series = _fixture(tmp_path)
    pd.DataFrame(
        {"date": pd.bdate_range("2024-01-02", periods=3), "nav_gross": [1.0, 1.11, 1.05]}
    ).to_csv(series / "Exp-1_nav_gross.csv", index=False)
    out = verify(product)
    assert out["pass"] is False
    failed = {c["metric"] for c in out["failed"]}
    assert "identity.fee_accrual_monotone" in failed
    assert "identity.nav_gross_minus_nav_final" in failed
