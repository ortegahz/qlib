#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 2 · 报告渲染（契约 §4.3 / §5）。

🔴 **对照基线**（来源：`manu/docs/V5_DESIGN_SPEC.md` §4「V5 最终验收硬标准」表）
   V2 冻结版：夏普 0.6412｜最大回撤 -32.29%｜2023 单年 -19.87%｜年化换手 14.10（2023 达 19.73）
🔴 **验收红线（现行，真实摩擦口径）**：夏普 ≥ 0.75｜最大回撤 ≤ -16.0%｜2023 单年 ≥ -8.0%｜年化双边换手 < 12.0
🔴 **旧红线（无摩擦口径，留档对照）**：夏普 ≥ 0.90｜其余同前 ⇒ 报告**新旧并排**，不许偷偷换红线
🔴 **换手口径披露**：V5 同时给「单边 0.5×Σ|Δw|」与「双边 Σ|Δw|」两个数；
   V2 基线 14.10 在规范表里标注为**双边口径**（工程内部 V2 的单边定义同样是 0.5×Σ|Δw|）⇒
   报告里明确标注口径，避免拿两个不同口径的数硬比。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Dict, Mapping, Optional

import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402

#: V2 冻结基线（来源：V5_DESIGN_SPEC §4 表）
V2_BASELINE: Mapping[str, float] = {
    "sharpe": 0.6412,
    "mdd": -0.3229,
    "ret_2023": -0.1987,
    "turnover_annual": 14.10,
    "turnover_2023": 19.73,
}

#: 🔴 **验收红线（现行）** —— 单一事实源 = `config_v5.ACCEPT_*`（用户 2026-12-04 拍板改版：
#:    旧 0.90 夏普是按「无摩擦连续权重」拍的，现行红线对齐 **3 万本金未免五 + 100 股整手**
#:    的真实摩擦口径；**红线是绝对阈值，同时必须四项全面超越 V2 冻结基线**）。
ACCEPTANCE: Mapping[str, float] = {
    "sharpe_min": C.ACCEPT_SHARPE_MIN,
    "mdd_floor": C.ACCEPT_MDD_FLOOR,
    "ret_2023_floor": C.ACCEPT_RET_2023_FLOOR,
    "turnover_two_side_max": C.ACCEPT_TURNOVER_TWO_SIDE_MAX,
}
#: 🔴 **旧红线留档**（无摩擦口径，2026-12-04 之前）—— **只作对照，不用于判定**；
#:    🔴 **不许偷偷换红线** ⇒ 报告必须**新旧并排**。
ACCEPTANCE_LEGACY: Mapping[str, float] = {
    "sharpe_min": 0.90,
    "mdd_floor": -0.160,
    "ret_2023_floor": -0.080,
    "turnover_two_side_max": 12.0,
}

#: 臂的中文名（报告用）
ARM_LABELS: Mapping[str, str] = {
    "arm0": "Arm-0 纯量价+折溢价基线（无 share_chg）",
    "arm1": "Arm-1 ＋沪市份额流（规则线性）",
    "arm2": "Arm-2 强 L2 Ridge（同 arm1 特征集）",
    "arm3": "Arm-3 极浅树 LightGBM（同 arm1 特征集）",
}


def _pct(x: float) -> str:
    try:
        return "%.2f%%" % (float(x) * 100.0)
    except Exception:
        return "n/a"


def _num(x: float, nd: int = 4) -> str:
    try:
        return ("%." + str(nd) + "f") % float(x)
    except Exception:
        return "n/a"


def judge(m: Mapping[str, float]) -> Dict[str, bool]:
    """逐条验收判定（**PASS/FAIL 单列**，不合并成一个总分）。"""
    def _ge(a, b):
        try:
            return float(a) >= float(b)
        except Exception:
            return False

    def _le(a, b):
        try:
            return float(a) <= float(b)
        except Exception:
            return False

    j_new = {
        "sharpe": _ge(m.get("sharpe"), ACCEPTANCE["sharpe_min"]),
        "mdd": _ge(m.get("mdd"), ACCEPTANCE["mdd_floor"]),
        "ret_2023": _ge(m.get("ret_2023"), ACCEPTANCE["ret_2023_floor"]),
        "turnover_two_side": _le(m.get("turnover_two_side_annual"),
                                 ACCEPTANCE["turnover_two_side_max"]),
    }
    j_old = {
        "sharpe": _ge(m.get("sharpe"), ACCEPTANCE_LEGACY["sharpe_min"]),
        "mdd": _ge(m.get("mdd"), ACCEPTANCE_LEGACY["mdd_floor"]),
        "ret_2023": _ge(m.get("ret_2023"), ACCEPTANCE_LEGACY["ret_2023_floor"]),
        "turnover_two_side": _le(m.get("turnover_two_side_annual"),
                                 ACCEPTANCE_LEGACY["turnover_two_side_max"]),
    }
    # 🔴 **必须四项全面超越 V2 冻结基线**（用户 2026-12-04 拍板）
    b = C.V2_FROZEN_BASELINE
    j_new["beats_v2"] = bool(
        _ge(m.get("sharpe"), b["sharpe"])
        and _ge(m.get("mdd"), b["mdd"])
        and _ge(m.get("ret_2023"), b["ret_2023"])
        and _le(m.get("turnover_two_side_annual"), b["turnover_two_side"])
    )
    out = {k: v for k, v in j_new.items()}
    out["pass_all_new"] = all(j_new[k] for k in ("sharpe", "mdd", "ret_2023", "turnover_two_side"))
    out["pass_all_new_and_v2"] = bool(out["pass_all_new"] and j_new["beats_v2"])
    for k, v in j_old.items():
        out["legacy_" + k] = v
    out["pass_all_legacy"] = all(j_old.values())
    return out


def summarize(results: Mapping[str, dict]) -> pd.DataFrame:
    """一臂一行（OOS 拼接口径）。"""
    rows = []
    for arm, res in results.items():
        m = dict(res.get("oos_metrics", {}))
        j = judge(m)
        rows.append({
            "arm": arm,
            "label": ARM_LABELS.get(arm, arm),
            "cagr": m.get("cagr"),
            "sharpe": m.get("sharpe"),
            "mdd": m.get("mdd"),
            "ret_2023": m.get("ret_2023"),
            "turnover_one_side_annual": m.get("turnover_one_side_annual"),
            "turnover_two_side_annual": m.get("turnover_two_side_annual"),
            "n_trades": m.get("n_trades"),
            "n_skipped_small": m.get("n_skipped_small"),
            "n_days": m.get("n_days"),
            "n_folds": m.get("n_folds"),
            "pass_sharpe": j["sharpe"],
            "pass_mdd": j["mdd"],
            "pass_ret_2023": j["ret_2023"],
            "pass_turnover_two_side": j["turnover_two_side"],
            "pass_all": j["pass_all_new"],
            "pass_all_new_and_v2": j["pass_all_new_and_v2"],
            "beats_v2": j["beats_v2"],
            "legacy_pass_sharpe": j["legacy_sharpe"],
            "legacy_pass_mdd": j["legacy_mdd"],
            "legacy_pass_ret_2023": j["legacy_ret_2023"],
            "legacy_pass_turnover_two_side": j["legacy_turnover_two_side"],
            "legacy_pass_all": j["pass_all_legacy"],
        })
    return pd.DataFrame(rows)


def render(results: Mapping[str, dict], out_dir: Optional[Path] = None) -> tuple:
    """渲染 `stage2_report.md` ＋ `summary.csv`；返回 (md_path, csv_path)。"""
    out = Path(out_dir) if out_dir else C.STAGE2_RESULTS_DIR
    out.mkdir(parents=True, exist_ok=True)
    df = summarize(results)
    csv_path = out / "summary.csv"
    df.to_csv(csv_path, index=False)

    md_path = out / "stage2_report.md"
    lines: list[str] = []
    A = lines.append
    A("# V5 阶段 2 · 原生特征 + 无 TA 纯量化五折回测（阶段报告）")
    A("")
    A("> 口径：%s ~ %s 五折滚动前推（embargo %d 交易日，与 V2 冻结基线同窗口）"
      % (C.WALK_FORWARD_OOS_WINDOW[0], C.WALK_FORWARD_OOS_WINDOW[1],
         C.EFFECTIVE_EMBARGO_DAYS))
    A("> 撮合：%s 元本金｜%d 股整手｜佣金 max(%.1f, amount×%.6f)｜单边滑点 %.0fbp｜"
      "单笔 < %.0f 元跳过微调｜调仓 %d 交易日"
      % ("{:,.0f}".format(C.INITIAL_CAPITAL), C.LOT_SIZE, C.COMMISSION_MIN, C.COMMISSION_RATE,
         C.SLIPPAGE_BP, C.MIN_TRADE_AMOUNT, C.REBALANCE_EVERY_N_DAYS))
    A("")
    A("## 1. 主表（OOS 拼接：%s ~ %s）" % C.WALK_FORWARD_OOS_WINDOW)
    A("")
    A("| 臂 | 年化收益 | 夏普 | 最大回撤 | 2023 单年 | 年化换手(单边) | 年化换手(双边) | "
      "成交笔数 | 跳过微调 | 验收(现行红线) | 旧红线 | 全面超越V2 |")
    A("|:--|--:|--:|--:|--:|--:|--:|--:|--:|:--|:--:|:--|")
    for _, r in df.iterrows():
        A("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |"
          % (r["arm"], _pct(r["cagr"]), _num(r["sharpe"]), _pct(r["mdd"]), _pct(r["ret_2023"]),
             _num(r["turnover_one_side_annual"], 2), _num(r["turnover_two_side_annual"], 2),
             r["n_trades"], r["n_skipped_small"],
             "✅ PASS" if r["pass_all"] else "❌ FAIL",
             "✅ PASS" if r["legacy_pass_all"] else "❌ FAIL",
             "✅" if r["beats_v2"] else "❌"))
    A("")
    A("## 2. 与 V2 冻结基线 / 验收红线对照")
    A("")
    A("| 指标 | V2 冻结基线 | 验收红线 | " + " | ".join(df["arm"].tolist()) + " |")
    A("|:--|--:|--:|" + "--:|" * len(df))
    A("| 夏普 | %s | ≥ %s | %s |"
      % (_num(V2_BASELINE["sharpe"]), _num(ACCEPTANCE["sharpe_min"], 2),
         " | ".join(_num(v) for v in df["sharpe"])))
    A("| 最大回撤 | %s | ≤ %s | %s |"
      % (_pct(V2_BASELINE["mdd"]), _pct(ACCEPTANCE["mdd_floor"]),
         " | ".join(_pct(v) for v in df["mdd"])))
    A("| 2023 单年 | %s | ≥ %s | %s |"
      % (_pct(V2_BASELINE["ret_2023"]), _pct(ACCEPTANCE["ret_2023_floor"]),
         " | ".join(_pct(v) for v in df["ret_2023"])))
    A("| 年化换手（双边口径） | %s | < %s | %s |"
      % (_num(V2_BASELINE["turnover_annual"], 2), _num(ACCEPTANCE["turnover_two_side_max"], 2),
         " | ".join(_num(v, 2) for v in df["turnover_two_side_annual"])))
    A("| **旧红线夏普（0.90）** | — | ≥ %s | %s |"
      % (_num(ACCEPTANCE_LEGACY["sharpe_min"], 2),
         " | ".join(("✅" if v else "❌") for v in df["legacy_pass_sharpe"])))
    A("| **是否全面超越 V2 基线** | — | 必须 | %s |"
      % " | ".join(("✅" if v else "❌") for v in df["beats_v2"]))
    A("")
    A("> 🔴 **换手口径披露**：V5 表里「单边」= 0.5×Σ|Δw|（对齐 V2 工程内部单边定义），"
      "「双边」= Σ|Δw|；V2 基线 14.10 在规范 §4 表中标注为**双边口径** ⇒ 与红线 12.0 同口径。")
    A("> 🔴 **单边/双边都超红线时**，请以「双边」列对照红线（与规范表一致）。")
    A("")
    A("## 3. 逐折明细")
    A("")
    A("| 臂 | 折 | 训练末日(embargo 裁剪后) | 标签窗口末端 | OOS 段 | 年化 | 夏普 | 最大回撤 |")
    A("|:--|--:|:--|:--|:--|--:|--:|--:|")
    for arm, res in results.items():
        for f in res.get("folds", []):
            sp = f["spec"]
            m = f["metrics"]
            A("| %s | %d | %s | %s | %s ~ %s | %s | %s | %s |"
              % (arm, sp["fold_id"], sp["train_end_effective"], sp["label_window_end"],
                 sp["oos_start"], sp["oos_end"], _pct(m.get("cagr")), _num(m.get("sharpe")),
                 _pct(m.get("mdd"))))
    A("")
    A("## 4. 模型拟合信息")
    A("")
    for arm, res in results.items():
        fi = None
        for f in res.get("folds", []):
            fi = f["metrics"].get("fit_info") or fi
        if fi:
            A("- **%s**：%s" % (arm, json.dumps(fi, ensure_ascii=False, default=str)))
    A("")
    A("## 5. 口径披露（必读）")
    A("")
    A("- 标签：%s（V2 用 $vwap 的窗口均价退出；V5 面板无 vwap ⇒ **用 close** 替代，"
      "退出窗口仍是 t+15~t+25 的 11 日均值）。" % C.LABEL_PRICE_FIELD)
    A("- 折溢价代理：close/NAV-1 **同日配对**；特征里国内取 prem_{T-1}、跨境 QDII 取 prem_{T-2}"
      "（因果滞后）；QDII 溢价熔断同样用 **prem_used**（当日 NAV 在信号时刻未披露 ⇒ 用它即前视）。")
    A("- 深市（159xxx）无官方日频份额 ⇒ share_chg_5d/20d **恒 NaN** ⇒ 截面 Rank 中性填充 %.1f。"
      % C.RANK_NEUTRAL_FILL)
    A("- 交易拥挤度：MA%d(volume)/MA%d(volume)（无量纲，44 只全可算，规避份额缺口）。"
      % (C.TURNOVER_CROWDING_WINDOWS[0], C.TURNOVER_CROWDING_WINDOWS[1]))
    A("- 入池掩码：pit_eligible（listed_days ≥ %d 且 20 日均额 ≥ %s）**逐信号日**施加。"
      % (120, "5,000 万"))
    A("- 🔴 **2024-01-01 起的 V2 单盲段未被触碰**（特征与回测均在 %s 之前）。"
      % C.FORBIDDEN_FROM)
    A("- 🔴 **QDII 溢价熔断阈值**：现行为 **%.1f%%**（用户 2026-12-04 拍板由 %.1f%% 下调 —— "
      "旧阈值下 2019-2023 **触发 0 次** ⇒ 该闸从未被真实检验）；旧阈值留档 = `config_v5.QDII_PREMIUM_HALT_V1`。"
      % (C.QDII_PREMIUM_HALT * 100.0, C.QDII_PREMIUM_HALT_V1 * 100.0))
    A("- 🔴 **验收红线改版**：现行夏普 ≥ %.2f（真实摩擦口径），旧红线 ≥ %.2f 留档并排；"
      "且**必须四项全面超越 V2 冻结基线**。" % (ACCEPTANCE["sharpe_min"], ACCEPTANCE_LEGACY["sharpe_min"]))
    A("- ⚠️ **折溢价代理的数据质量**：逐代码 median(close/nav) 显示 **22/43 只失真**（nav 实为累计净值）"
      "⇒ `prem_used` 与 `iopv_prem_*` 在半数标的上**不可信**（体检见 `<RESULTS_ROOT>/v5/stage25/premium_proxy_quality.csv`）。")
    A("")
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return md_path, csv_path

