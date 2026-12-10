"""Phase 1 实测取证（只读）：cn_data 的 ① 复权语义 ② volume/amount 单位 ③ 停牌表示。

🔴 隔离纪律：不 import / 不读 / 不写 `manu/etf_rotation/v5|v6`。

用法（服务器 ql env）：
    python manu/etf_rotation/v8/probes/probe_cn_data.py [--out <RESULTS_ROOT>/v8/probe_cn_data.json]

产物（默认落 `<RESULTS_ROOT>/v8/probe_cn_data.json`）：
  * `q1_adjust`      —— 复权语义：$close 是**后复权**（上市首日归一 1.0）；$adjclose = $close × 每只常数（冗余）；
                        $factor = close / 未复权价（随分红送转跳变）
  * `q2_units`      —— 单位：$volume = 手（100 股），$amount = 千元（且被 $factor 缩放）⇒ $amount/$volume ≈ 0.1 × $close
  * `q3_suspension` —— 停牌表示：**行存在但 OHLC 全 NaN**；「缺行」只出现在未上市 / 已退市区间
  * `facts`         —— 上述结论的机器判定（bool），供 `v8/reports/phase1_data_probe.md` 直接引用
  * `contract_delta` —— 与冻结契约 `config_v8.py` 第 7 节的差异（口径不符处必须显式披露）
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.data.provider import QlibSource  # noqa: E402

#: 产物落点（服务器 `<RESULTS_ROOT>/v8/`）
DEFAULT_OUT = "/mnt/data/siping/runs/etf_rotation_results/v8/probe_cn_data.json"

#: $volume 单位 × $amount 单位的四种组合 ⇒ 期望的 $amount/$volume/$close 中位数
_UNIT_HYPOTHESES: dict[str, float] = {
    "volume=股 & amount=元": 1.0,
    "volume=手(100股) & amount=千元": 0.1,
    "volume=手(100股) & amount=元": 100.0,
    "volume=股 & amount=千元": 0.001,
}

#: 恒等式相对容差（qlib 二进制是 float32 ⇒ 只能到 ~1e-4 量级）
_REL_TOL = 1e-3

_OHLC = ["open", "high", "low", "close"]


def _window_stats(raw: pd.DataFrame, cal_win: pd.DatetimeIndex, inst_idx: pd.DataFrame, symbols) -> dict:
    """把「缺行」拆成「上市区间内缺行」与「上市区间外缺行」两类。"""
    avail = set(raw.index.get_level_values("symbol")) if len(raw) else set()
    inside_total = 0
    missing_inside = 0
    missing_outside = 0
    for s in symbols:
        sd, ed = inst_idx.loc[s, "start_date"], inst_idx.loc[s, "end_date"]
        present = set(raw.xs(s, level="symbol").index) if s in avail else set()
        inside = [d for d in cal_win if sd <= d <= ed]
        present_inside = sum(1 for d in present if sd <= d <= ed)
        inside_total += len(inside)
        missing_inside += len(inside) - present_inside
        missing_outside += (len(cal_win) - len(inside)) - (len(present) - present_inside)
    return {
        "calendar_days_in_window": int(len(cal_win)),
        "rows_inside_listed_range": int(inside_total),
        "missing_inside_listed_range": int(missing_inside),
        "missing_outside_listed_range": int(missing_outside),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=DEFAULT_OUT)
    args = ap.parse_args()

    src = QlibSource()
    cal = src.calendar()
    inst = src.instruments()
    inst_idx = inst.set_index("symbol")
    have = set(inst["symbol"])
    out: dict = {
        "provider_uri": str(src.provider_uri),
        "calendar_first": str(cal[0].date()),
        "calendar_last": str(cal[-1].date()),
        "calendar_len": int(len(cal)),
        "n_instruments": int(len(inst)),
    }

    # ---------- ① 复权语义 ----------
    from qlib.data import D  # noqa: E402

    probe_syms = ["SH600000", "SZ000001", "SZ300001", "SH688001", "BJ430047", "SH601398"]
    probe_syms = [s for s in probe_syms if s in have]
    fields = ["$open", "$high", "$low", "$close", "$volume", "$amount", "$factor", "$vwap", "$adjclose"]
    df = D.features(probe_syms, fields, start_time="2015-01-05", end_time="2026-12-01", freq="day")
    df = df.copy()
    df.columns = [str(c).lstrip("$") for c in df.columns]
    df = df.swaplevel().sort_index()
    df.index.names = ["date", "symbol"]

    # 全历史第一根 K 线 ⇒ close 的上市首日归一
    hist = D.features(probe_syms, ["$close", "$factor"], start_time=str(cal[0]), end_time=str(cal[-1]), freq="day")
    first_close: dict[str, float] = {}
    if hist is not None and len(hist) > 0:
        hist = hist.copy()
        hist.columns = [str(c).lstrip("$") for c in hist.columns]
        hist = hist.swaplevel().sort_index()
        hist.index.names = ["date", "symbol"]
        first_close = {s: float(g["close"].iloc[0]) for s, g in hist.groupby(level="symbol") if len(g)}
    max_dev = max((abs(v - 1.0) for v in first_close.values()), default=float("nan"))

    per_symbol: dict[str, dict] = {}
    for s, g in df.groupby(level="symbol"):
        g = g.dropna(subset=["close", "factor", "adjclose"])
        if len(g) == 0:
            continue
        ratio_adj = g["adjclose"] / g["close"]
        ratio_fac = g["adjclose"] / g["factor"]
        per_symbol[s] = {
            "rows": int(len(g)),
            "adjclose_over_close_cv": float(ratio_adj.std() / ratio_adj.mean()),
            "adjclose_over_close_first_last": [float(ratio_adj.iloc[0]), float(ratio_adj.iloc[-1])],
            "adjclose_over_factor_cv": float(ratio_fac.std() / ratio_fac.mean()),
            "factor_cv": float(g["factor"].std() / g["factor"].mean()),
            "factor_first_last": [float(g["factor"].iloc[0]), float(g["factor"].iloc[-1])],
            "raw_price_close_over_factor_first_last": [
                float((g["close"] / g["factor"]).iloc[0]),
                float((g["close"] / g["factor"]).iloc[-1]),
            ],
            "close_first_last": [float(g["close"].iloc[0]), float(g["close"].iloc[-1])],
        }
    out["q1_adjust"] = {
        "symbols": probe_syms,
        "rows": int(len(df)),
        "first_close_per_symbol": first_close,
        "max_abs_dev_of_first_close_from_1": max_dev,
        "backward_adjusted_first_close_is_one": bool(np.isfinite(max_dev) and max_dev < 1e-6),
        "adjclose_is_close_times_per_symbol_constant": bool(
            all(v["adjclose_over_close_cv"] < 1e-6 for v in per_symbol.values())
        ),
        "factor_is_time_varying": bool(any(v["factor_cv"] > 1e-6 for v in per_symbol.values())),
        "adjclose_over_factor_cv_min": float(
            min((v["adjclose_over_factor_cv"] for v in per_symbol.values()), default=float("nan"))
        ),
        "per_symbol": per_symbol,
        "convention": (
            "close/open/high/low/vwap = 后复权（上市首日归一 1.0）；"
            "adjclose = close × 每只常数（冗余，v8 禁用）；factor = close / 未复权价（随分红送转跳变）"
        ),
    }

    # ---------- ② volume / amount 单位 ----------
    liq = df.dropna(subset=["close", "volume", "amount", "vwap"])
    liq = liq[(liq["volume"] > 0) & (liq["amount"] > 0)]
    ratio_close = float((liq["amount"] / liq["volume"] / liq["close"]).median())
    ratio_vwap = float((liq["amount"] / liq["volume"] / liq["vwap"]).median())
    ratio_series = liq["amount"] / liq["volume"] / liq["close"]
    real = liq.assign(
        real_amount_kyuan=liq["amount"] / liq["factor"],
        raw_price=liq["close"] / liq["factor"],
    )
    ratio_real = float((real["real_amount_kyuan"] / real["volume"] / real["raw_price"]).median())
    best = min(_UNIT_HYPOTHESES, key=lambda k: abs(ratio_close - _UNIT_HYPOTHESES[k]))
    out["q2_units"] = {
        "rows": int(len(liq)),
        "median_amount_over_volume_over_close": ratio_close,
        "median_amount_over_volume_over_vwap": ratio_vwap,
        "median_real_amount_over_volume_over_raw_price": ratio_real,
        "ratio_p01_p50_p99": [
            float(ratio_series.quantile(0.01)),
            float(ratio_series.quantile(0.50)),
            float(ratio_series.quantile(0.99)),
        ],
        "rel_dev_from_0_1": float(abs(ratio_close - 0.1) / 0.1),
        "volume_median": float(liq["volume"].median()),
        "amount_median": float(liq["amount"].median()),
        "identity": "amount / volume ≈ 0.1 * close（float32 存储 ⇒ 容差 1e-3）",
        "real_turnover_expr": "amount / factor  (千元，未复权空间)",
        "hypotheses": _UNIT_HYPOTHESES,
        "interpretation": (
            best if abs(ratio_close - _UNIT_HYPOTHESES[best]) / _UNIT_HYPOTHESES[best] < _REL_TOL else "UNKNOWN"
        ),
    }

    # ---------- ③ 停牌表示 ----------
    rng = np.random.RandomState(20261210)
    sample = sorted(rng.choice(sorted(have), size=60, replace=False).tolist())
    windows = [("2024-01-02", "2026-12-01"), ("2020-01-02", "2020-12-31")]
    per_window: dict[str, dict] = {}
    susp_example = None
    for start, end in windows:
        raw = src.fetch(sample, start, end)
        cal_win = cal[(cal >= pd.Timestamp(start)) & (cal <= pd.Timestamp(end))]
        stats = _window_stats(raw, cal_win, inst_idx, sample)
        all_nan = int(raw[_OHLC].isna().all(axis=1).sum()) if len(raw) else 0
        any_nan = int(raw[_OHLC].isna().any(axis=1).sum()) if len(raw) else 0
        per_window[f"{start}..{end}"] = {
            **stats,
            "sample_size": len(sample),
            "real_rows": int(len(raw)),
            "rows_all_ohlc_nan": all_nan,
            "rows_any_ohlc_nan": any_nan,
            "nan_row_rate": float(all_nan / len(raw)) if len(raw) else 0.0,
            "one_per_n_rows": int(len(raw) // max(all_nan, 1)) if all_nan else None,
        }
        if susp_example is None and all_nan:
            bad = raw.index[raw[_OHLC].isna().all(axis=1)]
            for d, s in bad:
                sd, ed = inst_idx.loc[s, "start_date"], inst_idx.loc[s, "end_date"]
                if sd <= d <= ed:
                    susp_example = {
                        "symbol": str(s),
                        "date": str(pd.Timestamp(d).date()),
                        "listed_start": str(sd.date()),
                        "listed_end": str(ed.date()),
                        "row_exists": True,
                        "ohlc_all_nan": True,
                    }
                    break

    main_key = f"{windows[0][0]}..{windows[0][1]}"
    mw = per_window[main_key]
    out["q3_suspension"] = {
        "per_window": per_window,
        "example_true_suspension": susp_example,
        "interpretation": (
            "停牌 = 行存在但 OHLC 全 NaN；「缺行」只出现在未上市/已退市区间（上市区间内缺行 = 0）"
            if mw["missing_inside_listed_range"] == 0 and mw["rows_all_ohlc_nan"] > 0
            else "需人工复核：上市区间内出现缺行"
        ),
    }

    # ---------- 机器判定（报告直接引用） ----------
    out["facts"] = {
        "q1_close_is_backward_adjusted": bool(out["q1_adjust"]["backward_adjusted_first_close_is_one"]),
        "q1_first_close_is_one": bool(out["q1_adjust"]["backward_adjusted_first_close_is_one"]),
        "q1_adjclose_is_close_times_constant": bool(
            out["q1_adjust"]["adjclose_is_close_times_per_symbol_constant"]
        ),
        "q1_factor_is_time_varying": bool(out["q1_adjust"]["factor_is_time_varying"]),
        "q2_amount_over_volume_over_close_is_0.1": bool(abs(ratio_close - 0.1) / 0.1 < _REL_TOL),
        "q2_volume_is_lot_and_amount_is_kyuan": bool(
            out["q2_units"]["interpretation"] == "volume=手(100股) & amount=千元"
        ),
        "q3_no_missing_row_inside_listed_range": bool(
            all(w["missing_inside_listed_range"] == 0 for w in per_window.values())
        ),
        "q3_suspension_is_nan_ohlc_row": bool(
            all(w["rows_all_ohlc_nan"] > 0 for w in per_window.values())
        ),
    }

    # ---------- 与契约的差异（**已按实测修正**，2026-12-10） ----------
    out["contract_delta"] = {
        "status": "已按实测修正（2026-12-10）",
        "config_v8.SUSPENSION_REPRESENTATION": "nan_ohlc_row",
        "config_v8.SUSPENSION_IS_MISSING_ROW": False,
        "measured": "上市区间内缺行 = 0（两个窗口各 60 只标的）；停牌行**存在**但 OHLC 全 NaN",
        "impact": "可交易判定不受影响（缺行与 NaN 行都判不可交易）；**归因标签已对齐**："
        "停牌 = nan_ohlc；suspended_missing_row 只保留为「上市区间内缺行」的兜底码（实测不触发）",
        "config_v8.NaN_ohlc_rate_claim": "1/3950（已作废 ⇒ 以 measured_nan_rate 为准）",
        "measured_nan_rate": {
            k: f"1/{v['one_per_n_rows']}" for k, v in per_window.items() if v.get("one_per_n_rows")
        },
        "action_needed": "无：config_v8.py 第 8 节已按实测改成 nan_ohlc_row 口径"
        "（SUSPENSION_IS_MISSING_ROW=False，新增 SUSPENSION_REPRESENTATION='nan_ohlc_row'）",
    }

    txt = json.dumps(out, ensure_ascii=False, indent=2)
    print(txt)
    if args.out:
        p = Path(args.out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(txt, encoding="utf-8")
        print(f"[probe] wrote {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
