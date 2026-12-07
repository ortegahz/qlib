#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 2.5 报告渲染：门控逐层归因 ＋ 避险停泊 ＋ V2 同口径对照。

🔴 **口径单一真值**：红线 / V2 基线 / 摩擦常量一律从 config_v5 取，本模块不写死数字。
🔴 **新旧红线并排**：验收判定同时给「现行红线（夏普 >= 0.75，真实摩擦口径）」
   与「旧红线（夏普 >= 0.90，无摩擦连续权重口径）」两栏，**不许偷偷换红线**。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import pandas as pd  # noqa: E402

import config_v5 as C  # noqa: E402

#: 层的展示顺序 ＋ 中文名
LAYER_LABELS = {
    "none": "L0 无门控",
    "ma60": "L1 +MA60",
    "ma60_low_snr": "L2 +MA60+LOW_SNR",
    "ma60_low_snr_qdii": "L3 +MA60+LOW_SNR+QDII(0.8%)",
    "ma60_low_snr_qdii_park": "L4 +MA60+LOW_SNR+QDII+避险停泊",
    "s1_sell_below_ma60_park": "S1 L4 +持仓也受MA60约束",
    "s2_no_ma60": "S2 去掉MA60（留LOW_SNR+QDII+停泊）",
    "v2_caliber": "V2 同口径对照（连续权重+1.5bp）",
}
#: 旧红线（无摩擦连续权重口径，用户 2026-12-04 之前拍的值）
OLD_SHARPE_MIN = 0.90


def _pct(x) -> str:
    try:
        return "%.2f%%" % (float(x) * 100.0)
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


def render(summary_csv: Path, out_dir: Path) -> Path:
    """把归因汇总渲染成 stage25_report.md。"""
    df = pd.read_csv(summary_csv)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    A = []
    A.append("# V5 阶段 2.5 · arm3 门控逐层归因 ＋ 避险停泊 ＋ V2 同口径对照")
    A.append("")
    A.append("> 口径：2019-01-01 ~ 2023-12-31 五折滚动前推（embargo 25 交易日，OOS 连续链）")
    A.append("> 主干：arm3（max_depth=2 极浅 LightGBM，特征集 = arm1 的 8 个；**树/特征/信号日未改**）")
    A.append("> 摩擦：3 万元未免五（最低 5 元佣金）＋ 100 股整手 ＋ 单边 5bp ＋ 单笔 < 2500 元跳过")
    A.append("")

    A.append("## 1. 逐层归因主表")
    A.append("")
    A.append("| 层 | 年化 | 夏普 | 最大回撤 | 2023 单年 | 双边换手 | 成交/跳过 | 验收(新红线) |")
    A.append("|:--|--:|--:|--:|--:|--:|--:|:--|")
    for _, r in df.iterrows():
        label = LAYER_LABELS.get(r["layer"], r["layer"])
        ok = (_ge(r["sharpe"], C.ACCEPT_SHARPE_MIN) and _ge(r["mdd"], C.ACCEPT_MDD_FLOOR)
              and _ge(r["ret_2023"], C.ACCEPT_RET_2023_FLOOR)
              and float(r["turnover_two_side_annual"]) < C.ACCEPT_TURNOVER_TWO_SIDE_MAX)
        mark = "✅ PASS" if ok else "❌ FAIL"
        A.append("| %s | %s | %s | %s | %s | %s | %s / %s | %s |"
                 % (label, _pct(r["cagr"]), _num(r["sharpe"], 4), _pct(r["mdd"]),
                    _pct(r["ret_2023"]), _num(r["turnover_two_side_annual"]),
                    int(r["n_trades"]), int(r["n_skipped_small"]), mark))
    A.append("")

    A.append("## 2. 逐层门控计数（触发 ≠ 拦住）")
    A.append("")
    A.append("| 层 | MA60 拦截 | LOW_SNR 触发 | QDII 熔断 | 强制卖出(跌破MA60) |")
    A.append("|:--|--:|--:|--:|--:|")
    for _, r in df.iterrows():
        label = LAYER_LABELS.get(r["layer"], r["layer"])
        A.append("| %s | %s | %s | %s | %s |"
                 % (label, int(r["n_ma60_blocked"] or 0), int(r["n_low_snr"] or 0),
                    int(r["n_qdii_blocked"] or 0), int(r["n_ma60_forced_sell"] or 0)))
    A.append("")

    A.append("## 3. 资金去向（被拦/被限的仓位到底去哪了）")
    A.append("")
    A.append("| 层 | 权益权重 | 避险权重 | 闲置现金 | 权益缺口 | 停泊权重 | 停泊次数 | 全现金调仓 | 引擎现金占比 |")
    A.append("|:--|--:|--:|--:|--:|--:|--:|--:|--:|")
    for _, r in df.iterrows():
        label = LAYER_LABELS.get(r["layer"], r["layer"])
        A.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s |"
                 % (label, _pct(r["mean_equity_weight"]), _pct(r["mean_defensive_weight"]),
                    _pct(r["mean_idle_cash_weight"]), _pct(r["mean_gate_freed_weight"]),
                    _num(r["total_parked_weight"], 3),
                    int(r["n_rebalances_with_parking"] or 0),
                    int(r["n_rebalances_all_cash"] or 0),
                    _pct(r["engine_mean_cash_ratio"])))
    A.append("")

    A.append("## 4. V2 同口径对照（扣掉摩擦后 arm3 的夏普是多少）")
    A.append("")
    A.append("| 口径 | 年化 | 夏普 | 最大回撤 | 2023 单年 | 双边换手 | 滑点 | 整手 | 最低佣金 |")
    A.append("|:--|--:|--:|--:|--:|--:|--:|:--|:--|")
    for _, r in df.iterrows():
        label = LAYER_LABELS.get(r["layer"], r["layer"])
        A.append("| %s | %s | %s | %s | %s | %s | %sbp | %s | %s |"
                 % (label, _pct(r["cagr"]), _num(r["sharpe"], 4), _pct(r["mdd"]),
                    _pct(r["ret_2023"]), _num(r["turnover_two_side_annual"]),
                    _num(r["slippage_bp"], 1), int(r["lot_size"]),
                    _num(r["commission_min"], 1)))
    A.append("")
    v2 = C.V2_FROZEN_BASELINE
    A.append("> V2 冻结基线（对照源 = config_v5.V2_FROZEN_BASELINE）：夏普 **%s**｜最大回撤 **%s**｜"
             "2023 单年 **%s**｜双边换手 **%s**"
             % (_num(v2["sharpe"], 4), _pct(v2["mdd"]), _pct(v2["ret_2023"]),
                _num(v2["turnover_two_side"])))
    A.append("")

    A.append("## 5. 验收判定（**新旧红线并排**，红线改版来自用户 2026-12-04 拍板）")
    A.append("")
    A.append("| 指标 | V2 冻结基线 | 现行红线（真实摩擦口径） | 旧红线（无摩擦口径） | L4 实测 | 现行 | 旧 |")
    A.append("|:--|--:|--:|--:|--:|:--:|:--|")
    l4 = df[df["layer"] == "ma60_low_snr_qdii_park"]
    if len(l4):
        r = l4.iloc[0]
        checks = [
            ("夏普", v2["sharpe"], C.ACCEPT_SHARPE_MIN, OLD_SHARPE_MIN, r["sharpe"], True),
            ("最大回撤", v2["mdd"], C.ACCEPT_MDD_FLOOR, C.ACCEPT_MDD_FLOOR, r["mdd"], True),
            ("2023 单年", v2["ret_2023"], C.ACCEPT_RET_2023_FLOOR, C.ACCEPT_RET_2023_FLOOR,
             r["ret_2023"], True),
            ("双边换手", v2["turnover_two_side"], C.ACCEPT_TURNOVER_TWO_SIDE_MAX,
             C.ACCEPT_TURNOVER_TWO_SIDE_MAX, r["turnover_two_side_annual"], False),
        ]
        for name, base, new_r, old_r, val, ge in checks:
            if ge:
                ok_new = _ge(val, new_r)
                ok_old = _ge(val, old_r)
            else:
                ok_new = float(val) < float(new_r)
                ok_old = float(val) < float(old_r)
            if name == "夏普":
                fmt = lambda x: _num(x, 4)
            elif name == "双边换手":
                fmt = lambda x: _num(x, 2)
            else:
                fmt = _pct
            A.append("| %s | %s | %s | %s | %s | %s | %s |"
                     % (name, fmt(base), fmt(new_r), fmt(old_r), fmt(val),
                        "✅" if ok_new else "❌", "✅" if ok_old else "❌"))
        A.append("")
        beat_all = True
        for _, rr in l4.iterrows():
            beat_all = beat_all and (float(rr["sharpe"]) > v2["sharpe"]
                                     and float(rr["mdd"]) > v2["mdd"]
                                     and float(rr["ret_2023"]) > v2["ret_2023"]
                                     and float(rr["turnover_two_side_annual"]) < v2["turnover_two_side"])
        A.append("- **是否全面超越 V2 冻结基线**：%s"
                 % ("✅ 四项全部胜出" if beat_all else "❌ 有项未胜出"))
    A.append("")

    pq_path = out_dir / "premium_proxy_quality.csv"
    if pq_path.is_file():
        pq = pd.read_csv(pq_path)
        n_bad = int((~pq["premium_proxy_ok"]).sum())
        A.append("## 6. 🔴 折溢价代理的数据质量体检（**门控输入的可信度**）")
        A.append("")
        A.append("- 口径：逐代码取 median(close/nav)；|比值 − 1| > 2% ⇒ 该标的的「折溢价」"
                 "**不是溢价**（nav 实为**累计净值**，与价格不在同一口径）。")
        A.append("- 实测：**%d / %d** 只标的失真（占比 %s）。"
                 % (n_bad, len(pq), _pct(n_bad / len(pq) if len(pq) else float("nan"))))
        A.append("")
        A.append("| 代码 | 样本数 | median(close/nav) | 偏离 | 判定 |")
        A.append("|:--|--:|--:|--:|:--|")
        for _, r in pq.head(12).iterrows():
            A.append("| %s | %d | %s | %s | %s |"
                     % (r["code"], int(r["n"]), _num(r["median_close_over_nav"], 4),
                        _pct(r["abs_dev"]), "失真" if not r["premium_proxy_ok"] else "可用"))
        A.append("")

    fr_path = out_dir / "friction_recompute.json"
    if fr_path.is_file():
        fr = json.loads(fr_path.read_text(encoding="utf-8"))
        A.append("## 7. 摩擦拖累的独立复算（用 L4 实测数字重算）")
        A.append("")
        A.append("| 项 | 实测值 |")
        A.append("|:--|--:|")
        A.append("| 区间年数（n_days / 252） | %s |" % _num(fr.get("years"), 2))
        A.append("| 成交笔数 | %s |" % _num(fr.get("n_fills"), 0))
        A.append("| 最低佣金合计（笔数 × 5 元） | %s 元 |" % _num(fr.get("min_commission_total_yuan"), 0))
        A.append("| 年化佣金拖累 / 3 万本金 | %s%% |" % _num(fr.get("commission_drag_annual_pct"), 2))
        A.append("| 隐含年化波动（rf=0，cagr/sharpe） | %s%% |" % _num(fr.get("implied_vol_rf0_pct"), 2))
        A.append("| 夏普 0.90 所需年化（rf=0） | %s%% |" % _num(fr.get("required_cagr_for_sharpe_090_rf0_pct"), 2))
        A.append("| 与实测年化的缺口 | %s pp |" % _num(fr.get("gap_cagr_pct"), 2))
        A.append("")

    A.append("## 8. 口径披露（必读）")
    A.append("")
    A.append("- **L0–L4 只改执行层**：模型（arm3）、特征集、信号日、调仓节奏一律未改；"
             "逐层叠加的是「规则层门控」。")
    A.append("- **V2 同口径对照**只把**摩擦**换成 V2 口径（连续权重 + 单边 1.5bp、无整手、无佣金），"
             "**门控结构仍是 V5 的**（V2 没有 MA60/LOW_SNR 门控）⇒ 它是**摩擦隔离对照**，"
             "不是对 V2 的完整复刻。")
    A.append("- **避险停泊**只把「权益因门控/限仓而没投满」的缺口停泊到**自身 above_ma60** 的"
             "国债/黄金；策略设计上本就保留的现金缓冲（1 − 权益上限）**不参与停泊**。")
    A.append("- 标签用 close（V2 用 vwap）；2024-01-01 起的 V2 单盲段**零触碰**。")
    A.append("")

    path = out_dir / "stage25_report.md"
    path.write_text("\n".join(A) + "\n", encoding="utf-8")
    return path


__all__ = ["render", "LAYER_LABELS"]
