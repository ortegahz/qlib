#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 2 · 模块 C 自测（**合成数据**，验证编排/门控/报告管线，不产出研究结论）。

用法（服务器，conda env ql）：
    python manu/etf_rotation/v5/arms/_selftest.py --out-dir <RESULTS_ROOT>/v5/stage2/_selftest_arms

🔴 本脚本会**自己造** `execution` 桩包（gates/fill）⇒ 不依赖模块 B 是否已就位；
   桩包落在 `--out-dir` 下（**不落 /tmp**）。
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402


# ---------------------------------------------------------------------------
# 合成特征表
# ---------------------------------------------------------------------------
def make_synthetic_features(n_codes: int = 6, end_date: str = "2023-12-29") -> pd.DataFrame:
    """造一张**形态真实**的合成特征表（交易日历 2018-01-02 起连续工作日近似）。"""
    rng = np.random.default_rng(7)
    dates = pd.bdate_range("2018-01-02", end_date).strftime("%Y-%m-%d").tolist()
    rows = []
    for i in range(n_codes):
        code = ["510300", "510500", "159915", "518880", "513100", "511260"][i % 6]
        price = 3.0 + i
        for j, d in enumerate(dates):
            ret = float(rng.normal(0.0005, 0.012))
            price *= (1.0 + ret)
            rows.append({
                "date": d,
                "code": code,
                "name": "SYN" + code,
                "bucket": "a_share_broad" if code.startswith("51") and code != "511260" else "cross_asset_defensive",
                "track": "黄金" if code == "518880" else ("十年国债" if code == "511260" else "沪深300"),
                "is_qdii": C.is_qdii(code),
                "is_sz": C.is_sz(code),
                "is_defensive": C.is_defensive("黄金" if code == "518880" else
                                               ("十年国债" if code == "511260" else "沪深300")),
                "open": price * (1 - 0.001),
                "close": price,
                "volume": float(rng.uniform(1e5, 1e6)),
                "amount": float(rng.uniform(1e6, 1e7)),
                "nav": price * (1 + float(rng.normal(0, 0.0005))),
                "shares_sse": np.nan if C.is_sz(code) else float(rng.uniform(1e8, 1e9)),
                "pit_eligible": bool(j >= 130),
                "listed_trading_days": j + 1,
                "avg_amount_20d": float(rng.uniform(1e7, 1e8)),
                "prem_raw": float(rng.normal(0, 0.004)),
                "prem_used": float(rng.normal(0, 0.004)),
                "iopv_prem_5d": float(rng.normal(0, 0.003)),
                "iopv_prem_z20": float(rng.normal(0, 1.0)),
                "share_chg_5d": np.nan if C.is_sz(code) else float(rng.normal(0, 0.01)),
                "share_chg_20d": np.nan if C.is_sz(code) else float(rng.normal(0, 0.02)),
                "turnover_crowding": float(rng.uniform(0.8, 1.3)),
                "mom_20": float(rng.normal(0, 0.05)),
                "mom_60": float(rng.normal(0, 0.08)),
                "mom_120": float(rng.normal(0, 0.12)),
                "mom_accel": float(rng.normal(0, 0.03)),
                "vol_price_corr_20": float(rng.normal(0, 0.3)),
                "rsv_60": float(rng.uniform(0, 1)),
                "realized_vol_20": float(rng.uniform(0.1, 0.4)),
                "ma60": price * (1 + float(rng.normal(0, 0.02))),
                "above_ma60": bool(price > price * (1 + float(rng.normal(0, 0.02)))),
                "label_fwd_ret": float(rng.normal(0, 0.03)),
            })
    df = pd.DataFrame(rows)
    df["label_rank"] = df.groupby("date")["label_fwd_ret"].rank(pct=True)
    return df


# ---------------------------------------------------------------------------
# execution 桩包（落在 out-dir 下，不落 /tmp）
# 🔴 **命名隔离**：桩包名必须与真包同名（`execution`）⇒ 才能遮蔽真包被 `walkforward` 导入
# ---------------------------------------------------------------------------
STUB_GATES = '''
import numpy as np
import pandas as pd
import config_v5 as C


def market_state(feat: pd.DataFrame, date: str, score: pd.Series,
                 dispersion_history=None) -> dict:
    day = feat[feat["date"] == date]
    eq = day[(day["is_defensive"] == False) & (day["is_qdii"] == False)]  # noqa: E712
    breadth = float((eq["above_ma60"] == True).mean()) if len(eq) else 0.0  # noqa: E712
    disp = float(pd.Series(score).std(ddof=0)) if len(score) else 0.0
    if dispersion_history is not None and len(dispersion_history) >= C.REBALANCE_EVERY_N_DAYS:
        h = dispersion_history[dispersion_history.index.astype(str) < str(date)].dropna()
        thr = float(np.percentile(h.to_numpy(), C.LOW_SNR_DISPERSION_PCT * 100)) \
            if len(h) >= C.REBALANCE_EVERY_N_DAYS else 0.0
    else:
        # 桩兜底：用 mom_20 的截面标准差当历史分化度代理
        hist = (feat[feat["date"] < date].groupby("date")["mom_20"].std(ddof=0).dropna())
        thr = float(np.percentile(hist.to_numpy(), C.LOW_SNR_DISPERSION_PCT * 100)) \
            if len(hist) >= 20 else 0.0
    low = (breadth < C.LOW_SNR_BREADTH_MAX) and (disp < thr)
    return {
        "breadth": breadth,
        "dispersion": disp,
        "dispersion_threshold": thr,
        "low_snr": bool(low),
        "equity_cap": C.LOW_SNR_EQUITY_CAP if low else C.NORMAL_EQUITY_CAP,
        "hold_buffer": C.LOW_SNR_HOLD_BUFFER if low else C.NORMAL_HOLD_BUFFER,
        "ma_gate_enabled": C.MA_GATE_ENABLED,
    }
'''

STUB_ENGINE = '''
from dataclasses import dataclass

import numpy as np
import pandas as pd
import config_v5 as C


@dataclass
class EngineResult:
    nav: pd.DataFrame
    trades: pd.DataFrame
    metrics: dict


def run_backtest(targets: pd.DataFrame, feat: pd.DataFrame) -> EngineResult:
    """极简撮合桩：信号日 t ⇒ t+1 开盘成交；按目标权重等权建仓（**不做整手/佣金**，只验管线）。"""
    dates = sorted(feat["date"].unique())
    idx = {d: i for i, d in enumerate(dates)}
    px = feat.set_index(["date", "code"])["close"].to_dict()
    op = feat.set_index(["date", "code"])["open"].to_dict()
    cap = C.INITIAL_CAPITAL
    cash = cap
    pos = {}
    nav_rows = []
    trades = []
    pending = {}          # (signal_date, {code: weight}) ⇒ 下一个交易日开盘成交
    for i, d in enumerate(dates):
        i = idx[d]
        if pending:
            sig_date, tw = pending
            for c, w in tw.items():
                key = (d, c)
                if key not in op:
                    continue
                p = op[key]
                target_val = nav_rows[-1]["nav"] * w if nav_rows else cap * w
                shares = int(target_val // p // C.LOT_SIZE) * C.LOT_SIZE
                if shares <= 0:
                    continue
                amt = shares * p
                if amt < C.MIN_TRADE_AMOUNT:
                    continue
                cash -= amt
                pos[c] = pos.get(c, 0) + shares
                trades.append({"signal_date": sig_date, "exec_date": d, "code": c,
                               "side": "BUY", "shares": shares, "price": p, "amount": amt,
                               "commission": max(C.COMMISSION_MIN, amt * C.COMMISSION_RATE),
                               "skipped_reason": ""})
        val = sum(sh * px.get((d, c), np.nan) for c, sh in pos.items()
                  if not np.isnan(px.get((d, c), np.nan)))
        nav_rows.append({"date": d, "nav": cash + val, "cash": cash,
                         "position_value": val, "n_positions": len(pos)})
        pending = {}
        t = targets[targets["signal_date"] == d] if len(targets) else pd.DataFrame()
        if len(t):
            pending = (d, {r["code"]: float(r["weight"]) for _, r in t.iterrows()})
    nav = pd.DataFrame(nav_rows)
    return EngineResult(nav=nav, trades=pd.DataFrame(trades),
                        metrics={"n_trades": len(trades), "n_skipped_small": 0})
'''


def install_stub_execution(out_dir: Path) -> Path:
    """把 `execution` 桩包写进 out-dir 并挂到 sys.path（**不落 /tmp**）。"""
    pkg = out_dir / "_stub" / "execution"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "gates.py").write_text(STUB_GATES, encoding="utf-8")
    (pkg / "fill.py").write_text(STUB_ENGINE, encoding="utf-8")
    sys.path.insert(0, str(pkg.parent))
    return pkg.parent


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    # 🔴 落点不许写死绝对路径（隔离探针 C6b 会判红）⇒ 一律从 config_v5 派生
    ap.add_argument("--out-dir", default=str(C.STAGE2_RESULTS_DIR / "_selftest_arms"))
    args = ap.parse_args(argv)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    install_stub_execution(out_dir)

    from arms.walkforward import build_fold_specs, rebalance_dates, run_walkforward, trading_calendar
    from report.render_stage2 import render, summarize

    feat = make_synthetic_features()
    cal = trading_calendar(feat)
    print("== 合成特征表：%d 行 / %d 只 / %s ~ %s"
          % (len(feat), feat["code"].nunique(), cal[0], cal[-1]))

    specs = build_fold_specs(cal)
    print("\n== 折切分（embargo 裁剪后）==")
    print("| 折 | 训练末日 | 标签窗口末端 | OOS 起(名义/实际) | OOS 止(名义/实际) | embargo 校验 |")
    print("|--:|:--|:--|:--|:--|:--|")
    idx = {d: i for i, d in enumerate(cal)}
    for s in specs:
        ok = idx[s.label_window_end] < idx[s.oos_start_actual]
        print("| %d | %s | %s | %s / %s | %s / %s | %s |"
              % (s.fold_id, s.train_end_effective, s.label_window_end,
                 s.oos_start, s.oos_start_actual, s.oos_end, s.oos_end_actual,
                 "OK" if ok else "❌跨界"))
    print("调仓日数（全局日历每 %d 交易日）：%d" % (C.REBALANCE_EVERY_N_DAYS, len(rebalance_dates(cal))))

    # 单盲段硬闸自证
    print("\n== 单盲段硬闸 ==")
    bad = feat.copy()
    bad.loc[bad.index[-1], "date"] = "2026-06-01"
    try:
        run_walkforward("arm0", bad)
        print("❌ 未拦截单盲段数据")
        return 1
    except ValueError as exc:
        print("✅ 已拦截：%s" % str(exc)[:90])

    results = {}
    for arm in ("arm0", "arm1", "arm2", "arm3"):
        res = run_walkforward(arm, feat, out_dir=out_dir / arm)
        results[arm] = res
        m = res["oos_metrics"]
        print("\n== %s ==" % arm)
        print("   OOS：年化 %.2f%%｜夏普 %.3f｜MDD %.2f%%｜2023 %.2f%%｜"
              "换手 单边 %.2f / 双边 %.2f｜成交 %d｜跳过 %d"
              % (m["cagr"] * 100, m["sharpe"], m["mdd"] * 100, m["ret_2023"] * 100,
                 m["turnover_one_side_annual"], m["turnover_two_side_annual"],
                 m["n_trades"], m["n_skipped_small"]))
        if arm in ("arm2", "arm3"):
            fi = res["folds"][-1]["metrics"].get("fit_info") or {}
            print("   拟合信息：%s" % json.dumps(fi, ensure_ascii=False, default=str)[:220])

    md, csv = render(results, out_dir=out_dir)
    print("\n== 报告 ==")
    print("md  : %s (%d bytes)" % (md, md.stat().st_size))
    print("csv : %s" % csv)

    # ---- LOW_SNR_CHOP 分支专项（**必须能进这条分支**）----
    print("\n== LOW_SNR_CHOP 分支专项 ==")
    from arms.walkforward import select_targets

    def forced_low_snr(feat, date, score):
        return {"breadth": 0.10, "dispersion": 0.001, "dispersion_threshold": 0.01,
                "low_snr": True, "equity_cap": C.LOW_SNR_EQUITY_CAP,
                "hold_buffer": C.LOW_SNR_HOLD_BUFFER, "ma_gate_enabled": C.MA_GATE_ENABLED}

    # 构造确定场景：3 只 A 股权益站上 MA60（拿满 3 席）；QDII 跌破 MA60（被趋势门控挡掉）；
    # 两只避险资产站上 MA60（吃 LOW_SNR 释放出来的仓位）
    feat2 = feat.copy()
    feat2.loc[feat2["code"].isin(["510300", "510500", "159915", "518880", "511260"]),
              "above_ma60"] = True
    feat2.loc[feat2["code"] == "513100", "above_ma60"] = False
    feat2.loc[feat2["code"] == "513100", "prem_used"] = 0.0
    day = feat2[feat2["date"] == "2019-01-02"].copy()
    # 分数：3 只 A 股权益最高（拿满席），2 只避险资产最低（吃释放出来的仓位）
    score_by_code = {"510300": 0.9, "510500": 0.8, "159915": 0.7,
                     "513100": 0.6, "518880": 0.3, "511260": 0.2}
    day = day[day["code"].isin(score_by_code)].copy()
    scores_df = pd.DataFrame({
        "date": ["2019-01-02"] * len(day),
        "code": day["code"].to_numpy(),
        "score": [score_by_code[c] for c in day["code"]],
    })
    tg, au = select_targets(feat2, scores_df, ["2019-01-02"], {}, forced_low_snr, C.TOP_K)
    w = tg.groupby("code")["weight"].sum().to_dict()
    risk_w = sum(v for c, v in w.items() if c not in ("518880", "511260"))
    dfe_w = sum(v for c, v in w.items() if str(c).startswith("518880") or c == "511260")
    dup = int(tg.groupby(["signal_date", "code"]).size().max())
    print("  权益上限 %.2f（期望 %.2f）｜hold_buffer %d（期望 %d）｜low_snr %s"
          % (au["2019-01-02"]["equity_cap"], C.LOW_SNR_EQUITY_CAP,
             au["2019-01-02"]["hold_buffer"], C.LOW_SNR_HOLD_BUFFER,
             au["2019-01-02"]["low_snr"]))
    print("  风险仓权重合计 %.3f｜避险仓权重合计 %.3f｜同一 (date,code) 最大行数 %d（期望 1）"
          % (risk_w, dfe_w, dup))
    assert au["2019-01-02"]["equity_cap"] == C.LOW_SNR_EQUITY_CAP
    assert au["2019-01-02"]["hold_buffer"] == C.LOW_SNR_HOLD_BUFFER
    assert dup == 1, "同一 (date, code) 出现重复权重行"
    assert abs(risk_w - C.LOW_SNR_EQUITY_CAP) < 1e-9, "风险仓权重 %.4f ≠ 权益上限 %.2f" % (
        risk_w, C.LOW_SNR_EQUITY_CAP)
    assert abs(dfe_w - (C.NORMAL_EQUITY_CAP - C.LOW_SNR_EQUITY_CAP)) < 1e-9, \
        "避险仓权重 %.4f ≠ 释放仓位 %.2f" % (dfe_w, C.NORMAL_EQUITY_CAP - C.LOW_SNR_EQUITY_CAP)
    print("\n⚠️ 本次为**合成数据自测**，报告数字**不是研究结论**。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

