#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 4 报告渲染：结构性现金再配置（3 万元一手门槛 ＋ 真实摩擦）。

🔴 **口径单一真值**：红线 / V2 基线 / 摩擦常量 / 停泊标的一律从 config_v5 取，本模块不写死数字。
🔴 **必须回答的问题**：「扣除真实摩擦（最低佣金 + 整手 + 2500 元跳过）后，停泊是否仍**显著**
   优于 0% 现金？」⇒ 报告**同时给净夏普差与代价**（换手增量 / 佣金增量），不许只报好看的数。
"""
from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402
import pandas as pd  # noqa: E402

#: 停泊模式 → 中文名
MODE_LABELS = {
    "off": "B0 基线（结构性现金 = 0% 收益）",
    "gold": "B1 结构性现金 → 黄金 ETF（MA60 之上）",
    "bond": "B2 结构性现金 → 十年国债 ETF（大资金对照组）",
    "gold_or_bond": "B3 结构性现金 → 黄金或国债（谁在 MA60 之上用谁）",
}

#: 旧红线（无摩擦连续权重口径，2026-12-04 之前拍的值）—— 只作对照，不用于判定
OLD_SHARPE_MIN = 0.90


def _pct(x) -> str:
    try:
        return "%.2f%%" % (float(x) * 100.0)
    except Exception:
        return "n/a"


def _pct4(x) -> str:
    try:
        return "%.4f%%" % (float(x) * 100.0)
    except Exception:
        return "n/a"


def _num(x, nd=2) -> str:
    try:
        return ("%." + str(nd) + "f") % float(x)
    except Exception:
        return "n/a"


def _ge(a, b) -> bool:
    try:
        return float(a) >= float(b)
    except Exception:
        return False


def _accepts(r) -> bool:
    """现行红线判定（夏普 / MDD / 2023 / 双边换手 ＋ 全面超越 V2 基线）。"""
    b = C.V2_FROZEN_BASELINE
    return bool(
        _ge(r["sharpe"], C.ACCEPT_SHARPE_MIN)
        and _ge(r["mdd"], C.ACCEPT_MDD_FLOOR)
        and _ge(r["ret_2023"], C.ACCEPT_RET_2023_FLOOR)
        and float(r["turnover_two_side_annual"]) < C.ACCEPT_TURNOVER_TWO_SIDE_MAX
        and _ge(r["sharpe"], b["sharpe"])
        and _ge(r["mdd"], b["mdd"])
        and _ge(r["ret_2023"], b["ret_2023"])
        and float(r["turnover_two_side_annual"]) <= b["turnover_two_side"]
    )


def _delta(a, b, nd=4) -> str:
    try:
        return ("%+." + str(nd) + "f") % (float(a) - float(b))
    except Exception:
        return "n/a"


def _daily_returns(out_dir: Path, mode: str):
    """读某臂的 OOS 净值序列 → 逐日收益（None = 该臂产物不存在）。"""
    f = Path(out_dir) / mode / "nav_oos.csv"
    if not f.is_file():
        return None
    d = pd.read_csv(f)
    d["date"] = pd.to_datetime(d["date"].astype(str))
    s = d.sort_values("date").set_index("date")["nav"].astype(float)
    return s.pct_change().dropna()


def _paired_stats(out_dir: Path, mode: str, base_mode: str = "off") -> dict:
    """**逐日配对差分检验**（r_x − r_base）：比"两条相关序列独立比夏普"更干净。"""
    a = _daily_returns(out_dir, mode)
    b = _daily_returns(out_dir, base_mode)
    if a is None or b is None:
        return {}
    diff = (a - b).dropna()
    n = int(len(diff))
    if n < 2:
        return {}
    mu = float(diff.mean())
    sd = float(diff.std(ddof=1))
    if sd <= 0:
        return {}
    return {
        "n": n,
        "mean_diff": mu,
        "ann_diff": mu * 252.0,
        "diff_sharpe": mu / sd * (252.0 ** 0.5),
        "t_stat": mu / (sd / (n ** 0.5)),
        "win_rate": float((diff > 0).mean()),
    }


def _yearly_returns(out_dir: Path, modes: list[str]) -> pd.DataFrame:
    """各臂的**年度收益**（由 OOS 净值算；首年只算部分年份）。"""
    navs = {}
    for m in modes:
        f = Path(out_dir) / m / "nav_oos.csv"
        if not f.is_file():
            continue
        d = pd.read_csv(f)
        d["date"] = pd.to_datetime(d["date"].astype(str))
        navs[m] = d.sort_values("date").set_index("date")["nav"].astype(float)
    if not navs:
        return pd.DataFrame()
    nav = pd.DataFrame(navs).dropna()
    if nav.empty:
        return pd.DataFrame()
    year_end = nav.resample("YE").last()
    yearly = year_end.pct_change()
    # 🔴 首年用**窗口起点净值**（3 万初始资金）打底 ⇒ 不留 NaN
    yearly.iloc[0] = year_end.iloc[0] / nav.iloc[0] - 1.0
    return yearly


def render(summary_csv: Path, out_dir: Path) -> Path:
    """把阶段 4 汇总渲染成 stage4_parking_report.md。"""
    df = pd.read_csv(summary_csv)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    base = df[df["mode"] == "off"]
    base_row = base.iloc[0] if len(base) else None
    modes = [str(m) for m in df["mode"].tolist()]
    paired = {m: _paired_stats(out_dir, m) for m in modes if m != "off"}
    yearly = _yearly_returns(out_dir, modes)

    A: list[str] = []
    A.append("# V5 阶段 4 · 实验 1：结构性现金再配置（3 万元一手门槛 ＋ 真实摩擦）")
    A.append("")
    A.append("> 口径：2019-01-01 ~ 2023-12-31 五折滚动前推（embargo 25 交易日，OOS 连续链）")
    A.append("> 主干：arm3（max_depth=2 极浅 LightGBM；**树/特征/信号日未改**，只改**执行层资产配置**）")
    A.append("> 摩擦：3 万元未免五（最低 %.0f 元佣金）＋ %d 股整手 ＋ 单边 %.0fbp ＋ 单笔 < %.0f 元跳过"
             % (C.COMMISSION_MIN, C.LOT_SIZE, C.SLIPPAGE_BP, C.MIN_TRADE_AMOUNT))
    A.append(">")
    A.append("> 🔴 **结构性现金** ＝ 1 − 当日目标权重合计（＝ 权益上限之外的**永久**留存部分，"
             "**不是**门控释放的仓位：实测门控释放权重恒 0.000）")
    A.append("")

    A.append("## 1. 四臂主表")
    A.append("")
    A.append("| 臂 | 年化 | 夏普 | 最大回撤 | 2023 单年 | 单边换手 | 双边换手 | "
             "成交/跳过 | 总佣金(元) | 验收(新红线) |")
    A.append("|:--|--:|--:|--:|--:|--:|--:|--:|--:|:--|")
    for _, r in df.iterrows():
        label = MODE_LABELS.get(r["mode"], r["mode"])
        A.append("| %s | %s | %s | %s | %s | %s | %s | %s / %s | %s | %s |"
                 % (label, _pct(r["cagr"]), _num(r["sharpe"], 4), _pct(r["mdd"]),
                    _pct(r["ret_2023"]), _num(r["turnover_one_side_annual"]),
                    _num(r["turnover_two_side_annual"]), r["n_trades"], r["n_skipped_small"],
                    _num(r.get("total_commission"), 2),
                    "✅ PASS" if _accepts(r) else "❌ FAIL"))
    A.append("")

    A.append("## 2. 相对基线 B0 的**净**变化（夏普增益 vs 代价）")
    A.append("")
    if base_row is None:
        A.append("> 🔴 基线臂（mode=off）缺失 ⇒ 无法算净变化")
    else:
        A.append("| 臂 | Δ夏普 | Δ年化 | Δ最大回撤 | Δ双边换手 | Δ总佣金(元) | 停泊标的成交笔数 | 配对 t 值 | 净判断 |")
        A.append("|:--|--:|--:|--:|--:|--:|--:|--:|:--|")
        for _, r in df.iterrows():
            if r["mode"] == "off":
                A.append("| %s | — | — | — | — | — | %s | — | 基线 |"
                         % (MODE_LABELS.get(r["mode"], r["mode"]), r.get("n_trades_park_code")))
                continue
            d_sh = _delta(r["sharpe"], base_row["sharpe"])
            try:
                better = float(r["sharpe"]) > float(base_row["sharpe"]) + 1e-9
            except Exception:
                better = False
            _ps = paired.get(r["mode"], {})
            _t = _num(_ps.get("t_stat"), 2) if _ps else "n/a"
            A.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s |"
                     % (MODE_LABELS.get(r["mode"], r["mode"]), d_sh,
                        _pct(float(r["cagr"]) - float(base_row["cagr"])),
                        _pct(float(r["mdd"]) - float(base_row["mdd"])),
                        _delta(r["turnover_two_side_annual"], base_row["turnover_two_side_annual"], 2),
                        _delta(r.get("total_commission"), base_row.get("total_commission"), 2),
                        r.get("n_trades_park_code"), _t,
                        "✅ 夏普改善" if better else ("— 无变化" if abs(float(d_sh)) < 1e-9 else "❌ 夏普变差")))
    A.append("")

    A.append("## 3. 年度收益拆解 ＋ **配对差分显著性检验**")
    A.append("")
    if not yearly.empty:
        A.append("| 年度 | %s |" % " | ".join(MODE_LABELS.get(m, m) for m in yearly.columns))
        A.append("|:--|%s|" % "|".join(["--:"] * len(yearly.columns)))
        for idx, row in yearly.iterrows():
            A.append("| %s | %s |" % (idx.year, " | ".join(_pct(v) for v in row.tolist())))
        A.append("")
    A.append("| 臂 | 配对样本 n | 日均收益差 | 年化收益差 | 差分夏普 | **t 值** | 日胜率 | 判定 |")
    A.append("|:--|--:|--:|--:|--:|--:|--:|:--|")
    for m in modes:
        if m == "off":
            continue
        ps = paired.get(m, {})
        if not ps:
            A.append("| %s | n/a | n/a | n/a | n/a | n/a | n/a | 无产物 |" % MODE_LABELS.get(m, m))
            continue
        tv = float(ps["t_stat"])
        sig = "✅ 显著（|t|≥1.96）" if abs(tv) >= 1.96 else "⚠️ **不显著**（|t|<1.96）"
        A.append("| %s | %s | %s | %s | %s | %s | %s | %s |"
                 % (MODE_LABELS.get(m, m), ps["n"], _pct4(ps["mean_diff"]),
                    _pct(ps["ann_diff"]), _num(ps["diff_sharpe"], 4),
                    _num(tv, 2), _pct(ps["win_rate"]), sig))
    A.append("")
    A.append("> 🔴 **为什么用配对差分**：两条臂的净值序列高度相关（同一套权益选股），"
             "独立比较夏普会**高估**显著性 ⇒ 这里用**逐日收益差**做 t 检验（均值差 / (标准差/√n)）。")
    A.append("")

    A.append("## 4. 资金去向（结构性现金到底去了哪）")
    A.append("")
    A.append("| 臂 | 权益权重均值 | 避险权重均值 | 结构性现金均值 | 停泊权重合计 | "
             "有停泊的调仓数 | 引擎现金占比 | 停泊标的成交/跳过 |")
    A.append("|:--|--:|--:|--:|--:|--:|--:|:--|")
    for _, r in df.iterrows():
        A.append("| %s | %s | %s | %s | %s | %s | %s | %s / %s |"
                 % (MODE_LABELS.get(r["mode"], r["mode"]),
                    _pct(r.get("mean_equity_weight")), _pct(r.get("mean_defensive_weight")),
                    _pct(r.get("mean_structural_cash_weight")),
                    _num(r.get("total_structural_parked_weight"), 3),
                    r.get("n_rebalances_with_structural_parking"),
                    _pct(r.get("engine_mean_cash_ratio")),
                    r.get("n_trades_park_code"), r.get("n_skipped_park_code")))
    A.append("")

    A.append("## 5. 一手门槛体检（3 万元账户买不买得起）")
    A.append("")
    A.append("| 停泊标的 | 1 手金额(元) 最小/中位/最大 | 参考可用现金(元) | "
             "有停泊的日子中「1 手买得起」占比 | 真实成交笔数 | 判定 |")
    A.append("|:--|--:|--:|--:|--:|:--|")
    _audit = pd.DataFrame()
    _af = Path(out_dir) / "parking_audit.csv"
    if _af.is_file():
        _audit = pd.read_csv(_af)
    for code in (C.PARK_GOLD_CODE, C.PARK_BOND_CODE):
        if len(_audit) and "structural_parked_code" in _audit.columns:
            _codes = _audit["structural_parked_code"].astype(str).str.replace(".0", "", regex=False).str.zfill(6)
            _s = _audit[_codes == str(code)]
        else:
            _s = _audit
        if len(_s):
            _lot = pd.to_numeric(_s["park_lot_cost_yuan"], errors="coerce").dropna()
            _ref = pd.to_numeric(_s["park_reference_cash_yuan"], errors="coerce").dropna()
            _lot_txt = ("%s / %s / %s" % (_num(_lot.min(), 0), _num(_lot.median(), 0),
                                          _num(_lot.max(), 0))) if len(_lot) else "n/a"
            _ref_txt = _num(_ref.median(), 0) if len(_ref) else "n/a"
            _aff = pd.to_numeric(_s["park_lot_affordable"], errors="coerce")
            _aff_txt = _pct(float(_aff.mean())) if len(_aff) else "n/a"
        else:
            _lot_txt, _ref_txt, _aff_txt = "n/a", "n/a", "n/a"
        _parts = []
        _ntr = 0
        for _m in modes:
            if _m == "off":
                continue
            _row = df[df["mode"] == _m]
            if not len(_row):
                continue
            _pc = _row.iloc[0].get("park_code", "")
            _pc = str(int(float(_pc))) if str(_pc) not in ("", "nan", "None") else ""
            if _pc == str(code):
                _k = int(_row.iloc[0].get("n_trades_park_code") or 0)
                _ntr += _k
                _parts.append("%s %d 笔" % (_m, _k))
        _tr_txt = " / ".join(_parts) if _parts else "0 笔"
        _verdict = ("✅ 买得起（%s）" % _tr_txt) if _ntr > 0 else "❌ 买不动（0 笔成交 ⇒ 留现金）"
        A.append("| %s | %s | %s | %s | %s | %s |" % (code, _lot_txt, _ref_txt, _aff_txt, _tr_txt, _verdict))
    A.append("")
    A.append("> 🔴 参考可用现金 ＝ 结构性现金权重 × 本金（%.0f 元）；**真实**买入与否以撮合引擎的"
             "成交台账为准（见上表「停泊标的成交/跳过」与 `parking_audit.csv`）。"
             % C.INITIAL_CAPITAL)
    A.append("")

    A.append("## 6. 结论（必须明确回答）")
    A.append("")
    if base_row is None:
        A.append("- 🔴 基线缺失 ⇒ 无结论")
    else:
        for _, r in df.iterrows():
            if r["mode"] == "off":
                continue
            d_sh = float(r["sharpe"]) - float(base_row["sharpe"])
            d_two = float(r["turnover_two_side_annual"]) - float(base_row["turnover_two_side_annual"])
            d_com = float(r.get("total_commission") or 0.0) - float(base_row.get("total_commission") or 0.0)
            n_tr = int(r.get("n_trades_park_code") or 0)
            _ps = paired.get(r["mode"], {})
            _tv = float(_ps.get("t_stat")) if _ps else None
            _t_txt = ("（配对 t=%+.2f）" % _tv) if _tv is not None else ""
            _sig = (_tv is not None and abs(_tv) >= 1.96)
            if n_tr == 0:
                verdict = ("**该臂 0 笔成交 ⇒ 与基线等价**（一手门槛买不起，结构性现金**留现金**）")
            elif d_sh > 1e-6 and _sig:
                verdict = ("**夏普净增益 %+.4f**%s（代价：双边换手 %+.2f、总佣金 %+.0f 元）"
                           "⇒ 扣除摩擦后**统计显著地**优于 0%% 现金"
                           % (d_sh, _t_txt, d_two, d_com))
            elif d_sh > 1e-6:
                verdict = ("**夏普净增益 %+.4f**%s（代价：双边换手 %+.2f、总佣金 %+.0f 元）"
                           "⇒ 方向为正，但**统计不显著** ⇒ 样本内**证据不足**，"
                           "只能算「可选配置」而非「决定性优势」"
                           % (d_sh, _t_txt, d_two, d_com))
            elif abs(d_sh) <= 1e-6:
                verdict = "**夏普无变化**（%+.4f）⇒ 扣摩擦后与 0%% 现金等价" % d_sh
            else:
                verdict = ("**夏普净下降 %+.4f**%s（代价：双边换手 %+.2f、总佣金 %+.0f 元）"
                           "⇒ 扣摩擦后**不如** 0%% 现金"
                           % (d_sh, _t_txt, d_two, d_com))
            A.append("- **%s**：%s" % (MODE_LABELS.get(r["mode"], r["mode"]), verdict))
    A.append("")

    A.append("## 7. 口径披露（必读）")
    A.append("")
    A.append("- 🔴 **只改执行层**：模型（arm3）、特征集、信号日、调仓节奏一律未改；改的是**结构性现金的投向**。")
    A.append("- 🔴 **停泊标的必须自身 above_ma60**（不许放宽）、必须是避险资产、必须当日过 PIT 入池；"
             "不合格 ⇒ 该笔现金**留现金**（不硬塞、不凭空造仓）。")
    A.append("- 🔴 **停泊权重不计入权益上限**（`equity_cap` 是「权益」上限）⇒ 停泊后总仓位可到 1.0。")
    A.append("- ⚠️ 本实验是**资产配置决策**，**不是**门控修复（门控释放权重实测恒 0.000 ⇒ 门控型停泊无效）。")
    A.append("- ⚠️ 「参考可用现金」用初始本金折算；**真实**买入能力以撮合引擎成交台账为准。")
    A.append("- 🔴 **2024-01-01 起的 V2 单盲段零触碰**（窗口封在 2019-2023）。")
    A.append("")

    md_path = out_dir / "stage4_parking_report.md"
    nl = chr(10)
    md_path.write_text(nl.join(A) + nl, encoding="utf-8")
    return md_path
