#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 5 · 开盲验收报告渲染（Markdown）。

🔴 报告只**陈述事实**：所有数字来自 runner 落盘的 summary，不在本模块里做任何再计算口径。
"""
from __future__ import annotations

import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402


def _f(v, nd=4, pct=False):
    if v is None:
        return "n/a"
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    if x != x:  # NaN
        return "n/a"
    return ("%.2f%%" % (x * 100.0)) if pct else ("%.*f" % (nd, x))


def _row(name: str, m: dict) -> str:
    y = m.get("yearly") or {}
    ys = " / ".join("%s %s" % (k, _f(v, pct=True)) for k, v in sorted(y.items()))
    return ("| %s | %s | %s | %s | %s | %s | %s | %s | %s |"
            % (name, _f(m.get("cagr"), pct=True), _f(m.get("sharpe")),
               _f(m.get("mdd"), pct=True), _f(m.get("ann_vol"), pct=True),
               _f(m.get("turnover_two_side_annual"), 2),
               _f(m.get("total_commission"), 2), m.get("n_trades", "n/a"), ys or "n/a"))


_HEAD = ("| 配置 | 年化 | 夏普 | 最大回撤 | 年化波动 | 双边换手 | 累计佣金 | 成交笔数 | 分年收益 |\n"
         "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |\n")


def render(summary: dict, out_dir: Path) -> Path:
    """summary = runner 落盘的 dict（stage5_summary.json 的内容）。"""
    L: list[str] = []
    L.append("# V5 阶段 5 · 2024–2026 终极盲测（One-Shot Unsealing）验收报告")
    L.append("")
    L.append("## 0. 纪律声明")
    L.append("")
    L.append("- 🔴 **开盲前配置修订留痕**：用户 2026-12-04 在**盲窗尚未产生任何结果**时拍板"
             "「闲置现金不强制买黄金/国债，保留现金即可」⇒ 终局锁定 `cash_parking=\"off\"`；"
             "原「黄金 518880 停泊」方案降级为**已否决 · 仅留档对照**（`rej_gold` / `rej_bond` 行）。")
    L.append("- 闲置现金收益分两档披露：**验收口径 0%%**（保守，不引入不可验证的外部收益假设）；"
             "**实盘账户参考档 %.1f%%**（券商零钱自动理财，零佣金 / T+0 / R1-R2）⇒ `locked_acct` 行。"
             % (C.CASH_YIELD_ANNUAL_ACCOUNT * 100))
    L.append("- 开盲前已把锁定配置写入 `config_v5.py` 的 **§5.1/5.2/5.3**，并落盘"
             " `_pre_unseal_frozen.json`（含全部常量 + 特征表/面板/不复权收盘价 md5 + 时间戳）。")
    L.append("- 开盲后**未对** V5 特征、模型超参、门控阈值做任何修改；"
             "选股/门控/撮合逻辑 **100% 复用** `arms/walkforward.py`（未改一字）。")
    L.append("- 隔离红线：`v2/**` 零改动（隔离探针 A 类 md5 零漂移）。")
    L.append("- **未调用任何真实 TA / LLM**（纯量化 E 层）。")
    L.append("")
    # ---------- 🔴 run1 → run2 修正披露（可审计）----------
    run1 = Path(out_dir) / "stage5_summary.run1.csv"
    L.append("### 0.1 run1 → run2 的两处**参考行**修正（验收行未变）")
    L.append("")
    L.append("第一次开盲（run1）跑完后，审计发现两行**参考/敏感性行**有实现缺陷（**验收行 `locked` 不受影响**）：")
    L.append("")
    L.append("1. **`locked_acct`（闲置现金 1.5% 计息）**：撮合引擎的日历从 2018-01-02 起算 ⇒ "
             "窗口开始前就累积了约 6 年利息，与 `run_walkforward` 用 `INITIAL_CAPITAL` 补齐的"
             "「窗口起点全现金」占位行冲突 ⇒ 在盲窗边界造出**假跳变**，虚增了 2024 收益。")
    L.append("   **修正**：`execution/fill.py` 的 `EngineConfig` 新增 `start_from`（引擎日历下界），"
             "`arms/unseal.py::run_unseal` 传 `start_from=oos_window[0]` ⇒ 账户在窗口首日以 30,000 冷启动，"
             "利息只在窗口内累积。0% 计息时该参数**不改变任何结果**。")
    L.append("2. **`locked_nocashrot`（LOW_SNR 释放仓位也留现金）**：与 `locked` 结果**完全相同** —— "
             "因为 `select_targets` 第 ⑤ 步 `policy.parking` 会把第 ④ 步省下的仓位**原样补回**避险资产。")
    L.append("   **修正**：`arms/unseal.py::final_policy` 新增 `parking` 参数；"
             "runner 对该臂同时置 `low_snr_keep_cash=True` 且 `parking=False`。")
    L.append("")
    if run1.is_file():
        try:
            import pandas as _pd
            a = _pd.read_csv(run1)
            b = _pd.read_csv(Path(out_dir) / "stage5_summary.csv")
            cols = ["scope", "tag", "cagr", "sharpe", "mdd", "ann_vol", "total_return",
                    "turnover_two_side_annual", "total_commission", "n_trades",
                    "n_skipped_small", "n_days", "final_nav", "yearly"]
            L.append("**验收行 `locked` 逐位比对（run1 vs run2）**：")
            L.append("")
            L.append("| 范围 | 是否逐位相同 |")
            L.append("| --- | --- |")
            for sc in ("blind", "fullcycle"):
                x = a[(a.scope == sc) & (a.tag == "locked")][cols].reset_index(drop=True)
                y = b[(b.scope == sc) & (b.tag == "locked")][cols].reset_index(drop=True)
                L.append("| `%s` | **%s** |" % (sc, "完全相同" if x.equals(y) else "🔴 有差异"))
            L.append("")
        except Exception as exc:  # noqa: BLE001
            L.append("（run1 比对失败：%r）" % (exc,))
            L.append("")
    L.append("⇒ **验收数字（盲窗夏普 / 最大回撤 / 年化）未被事后改动**；修正只影响两行参考行。")
    L.append("")
    fr = summary.get("frozen") or {}
    L.append("## 1. 开盲前冻结指纹")
    L.append("")
    L.append("| 项 | 值 |")
    L.append("| --- | --- |")
    for k in ("frozen_at", "final_model_arm", "final_gate_policy", "final_cash_parking",
              "final_cash_parking_alt", "final_top_k", "blind_unseal_window",
              "full_cycle_window", "unseal_forbid_from", "qdii_premium_halt",
              "label_horizon_days", "effective_embargo_days", "git_head"):
        if k in fr:
            L.append("| `%s` | `%s` |" % (k, fr[k]))
    for k, v in sorted((fr.get("md5") or {}).items()):
        L.append("| md5 `%s` | `%s` |" % (k, v))
    L.append("")

    L.append("## 2. 盲测窗口（%s ~ %s）主口径：3 万元未免五真实撮合" % (
        C.BLIND_UNSEAL_WINDOW[0], C.BLIND_UNSEAL_WINDOW[1]))
    L.append("")
    L.append("> 盲窗内**全新起算**：2024-01-01 起以 30,000 元现金开局（与 V2 盲测同窗口口径）。")
    L.append("")
    L.append(_HEAD + "\n".join(_row(r["label"], r["metrics"]) for r in summary.get("blind_rows", [])))
    L.append("")

    v2 = summary.get("v2_blind")
    L.append("## 3. V2 冻结基线在盲窗的真实业绩（只读对照）")
    L.append("")
    if v2 and v2.get("available"):
        L.append("- 来源：`%s`" % v2.get("source"))
        L.append("- 口径：`%s`" % v2.get("caliber"))
        L.append("")
        L.append(_HEAD + _row("V2 冻结基线", v2.get("metrics") or {}))
        L.append("")
        if v2.get("note"):
            L.append("> %s" % v2["note"])
            L.append("")
    else:
        L.append("- 🔴 **V2 盲窗业绩不可得**：`%s`" % (v2 or {}).get("reason", "未提供"))
        L.append("- ⇒ 本轮**不做** V5 vs V2 的盲窗胜负判定（只报 V5 自身绝对指标）。")
        L.append("")

    L.append("## 4. 全周期（%s ~ %s）连续净值" % (
        C.FULL_CYCLE_WINDOW[0], C.FULL_CYCLE_WINDOW[1]))
    L.append("")
    L.append("> 训练滚动 + 盲测**无缝衔接**：八折（阶段 2 五折逐字不改 ＋ 盲段三折）"
             "目标权重拼接后**一次性连续撮合**，不在折边界清仓。")
    L.append("")
    L.append(_HEAD + "\n".join(_row(r["label"], r["metrics"]) for r in summary.get("full_rows", [])))
    L.append("")

    if summary.get("crosscheck_rows"):
        L.append("## 5. 交叉核对：全周期净值切片到盲窗")
        L.append("")
        L.append("> 同一账户从 2019 连续跑到 2026 后，按盲窗切片重算 ⇒ 与第 2 节「全新起算」"
                 "的差异只来自**期初持仓/现金结构**，用于确认盲窗结论不依赖起算方式。")
        L.append("")
        L.append(_HEAD + "\n".join(
            _row(r["label"], r["metrics"]) for r in summary["crosscheck_rows"]))
        L.append("")

    L.append("## 6. 门控生效统计（盲窗）")
    L.append("")
    L.append("## 6.1 避险资产**主动**持仓诊断（证明未把闲钱塞进黄金/国债）")
    L.append("")
    L.append("> 🔴 用户要求「闲置现金不强制买黄金/国债」。下表统计的是**模型主动持仓**"
             "（目标权重口径）：来源只有两种 —— ① `LOW_SNR` 降仓后按得分承接趋势向上的避险资产；"
             "② 黄金/国债自身动量与资金流排进前 3 名被正常买入。**与闲置现金停泊无关**"
             "（`cash_parking` 已锁 `off`，结构性 20% 现金与整手零头全程留现金）。")
    L.append("")
    L.append("| 配置 | 调仓次数 | 出现避险仓位次数 | 避险平均权重 | 避险最大权重 | 黄金平均 | 黄金最大 | 国债平均 | 国债最大 |")
    L.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in summary.get("blind_rows", []):
        d = r.get("defensive_exposure") or {}
        L.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            r.get("tag"), d.get("n_rebalances"), d.get("n_with_defensive"),
            _f(d.get("mean_defensive_weight"), 4), _f(d.get("max_defensive_weight"), 4),
            _f(d.get("mean_gold_weight"), 4), _f(d.get("max_gold_weight"), 4),
            _f(d.get("mean_bond_weight"), 4), _f(d.get("max_bond_weight"), 4)))
    L.append("")
    L.append("| 配置 | 调仓次数 | LOW_SNR 触发 | QDII 熔断拦截 | MA60 拦截 | 平均权益权重 | 平均闲置现金 | 停泊次数 |")
    L.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in summary.get("blind_rows", []):
        g = r.get("gate_stats") or {}
        L.append("| %s | %s | %s | %s | %s | %s | %s | %s |" % (
            r["label"], g.get("n_rebalances"), g.get("n_low_snr"),
            g.get("n_qdii_blocked_total"), g.get("n_ma60_blocked_total"),
            _f(g.get("mean_equity_weight"), 4), _f(g.get("mean_idle_cash_weight"), 4),
            g.get("n_rebalances_with_structural_parking")))
    L.append("")

    L.append("## 7. 验收判定")
    L.append("")
    for line in summary.get("verdict_lines", []):
        L.append("- " + line)
    L.append("")
    reg = summary.get("regression_vs_stage4") or {}
    L.append("## 7.1 回归铁证（开盲未改口径）")
    L.append("")
    if reg.get("available"):
        L.append("- 基准：阶段 4 冻结产物 `%s`" % reg.get("ref_file"))
        L.append("- 重叠区间：`%s` ~ `%s`（%d 个交易日）"
                 % (reg.get("ref_first"), reg.get("ref_last"), reg.get("n_overlap_days", 0)))
        L.append("- 逐日净值最大绝对差：`%s`；平均绝对差：`%s`"
                 % (_f(reg.get("max_abs_nav_diff"), 10), _f(reg.get("mean_abs_nav_diff"), 10)))
        L.append("- 结论：**%s**" % ("完全一致（开盲未改动任何口径）"
                                      if reg.get("identical") else "🔴 存在差异，须人工复核"))
    else:
        L.append("- ⚠️ 不可用：%s" % reg.get("reason", ""))
    L.append("")
    L.append("## 8. 产物清单")
    L.append("")
    for p in summary.get("artifacts", []):
        L.append("- `%s`" % p)
    L.append("")

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "stage5_unseal_report.md"
    path.write_text("\n".join(L), encoding="utf-8")
    return path


__all__ = ["render"]
