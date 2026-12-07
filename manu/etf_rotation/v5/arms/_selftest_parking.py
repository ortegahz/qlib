#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 4 · 实验 1 自测：结构性现金再配置的**逐条口径**核对（合成数据）。

在**服务器**上跑（host 无 pandas）：
    /home/huangzhe/anaconda3/envs/ql/bin/python manu/etf_rotation/v5/arms/_selftest_parking.py
产物：<RESULTS_ROOT>/v5/stage4/parking/_selftest/selftest_report.json（🔴 禁落 /tmp）。

覆盖（每条都有反例）：
  A1 结构性现金 ＝ 1 − 当日目标权重合计（**不写死 0.20**）
  A2 停泊标的必须**自身 above_ma60** ⇒ 不满足则**留现金**（不许放宽）
  A3 停泊标的必须 `is_defensive` 且当日 `pit_eligible` ⇒ 否则留现金（不许凭空造仓）
  A4 停泊权重**不突破权益上限**（权益部分不动）
  A5 停泊标的已在目标里 ⇒ **合并**权重（同一 (date,code) 只留一行）
  A6 一手门槛体检：黄金（1 手 ≈ 500 元）买得起；国债（1 手 ≈ 11,000 元）**买不起**
  A7 开关关 ⇒ 目标权重**逐位不变**
  A8 当日**零目标** ⇒ 结构性现金 = 1.0（仍按同一套铁律决定停泊 or 留现金）
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402
import pandas as pd  # noqa: E402

from arms.parking import apply_structural_cash_parking, park_codes_for  # noqa: E402

OUT_DIR = C.V5_RESULTS_ROOT / "stage4" / "parking" / "_selftest"
PASSED: list[str] = []
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    line = "[PASS] %s" % name + ("|%s" % detail if detail else "")
    if ok:
        PASSED.append(line)
    else:
        line = "[FAIL] %s" % name + ("|%s" % detail if detail else "")
        FAILED.append(line)
    print(line, flush=True)


def _feat() -> pd.DataFrame:
    """合成特征表：黄金/国债两只避险 ＋ 一只权益。"""
    dates = ["2022-01-04", "2022-01-05", "2022-01-06"]
    rows = []
    for i, d in enumerate(dates):
        gold_above = i != 1          # 第 2 天黄金跌破 MA60
        rows.append({"date": d, "code": C.PARK_GOLD_CODE, "is_defensive": True,
                     "is_qdii": False, "pit_eligible": True, "above_ma60": gold_above,
                     "close": 5.0})
        rows.append({"date": d, "code": C.PARK_BOND_CODE, "is_defensive": True,
                     "is_qdii": False, "pit_eligible": True, "above_ma60": True,
                     "close": 110.0})
        rows.append({"date": d, "code": "510300", "is_defensive": False,
                     "is_qdii": False, "pit_eligible": True, "above_ma60": True,
                     "close": 3.0})
    return pd.DataFrame(rows)


def _targets(include_gold: bool = False, equity_weight: float = 0.80) -> pd.DataFrame:
    """合成目标权重：权益合计 = equity_weight ⇒ 结构性现金 = 1 − 合计。"""
    dates = ["2022-01-04", "2022-01-05", "2022-01-06"]
    rows = []
    for d in dates:
        rows.append({"signal_date": d, "code": "510300", "weight": equity_weight / 2.0})
        rows.append({"signal_date": d, "code": "510500", "weight": equity_weight / 2.0})
        if include_gold:
            rows.append({"signal_date": d, "code": C.PARK_GOLD_CODE, "weight": 0.05})
    return pd.DataFrame(rows)


def main() -> int:
    feat = _feat()
    rep: dict = {}

    tg = _targets()
    out, audit = apply_structural_cash_parking(tg, feat, park_codes_for("gold"),
                                                require_above_ma60=True)
    a = audit.set_index("signal_date")
    check("A1 结构性现金 = 1 − 当日目标权重合计",
          abs(float(a.loc["2022-01-04", "structural_cash_weight"]) - 0.20) < 1e-12,
          "cash=%s" % a.loc["2022-01-04", "structural_cash_weight"])
    tg2 = _targets(equity_weight=0.50)
    out2, audit2 = apply_structural_cash_parking(tg2, feat, park_codes_for("gold"),
                                                  require_above_ma60=True)
    a2 = audit2.set_index("signal_date")
    check("A1b 权益 0.50 ⇒ 结构性现金 0.50（不写死 0.20）",
          abs(float(a2.loc["2022-01-04", "structural_cash_weight"]) - 0.50) < 1e-12,
          "cash=%s" % a2.loc["2022-01-04", "structural_cash_weight"])
    check("A2 黄金 above_ma60=True 的日子 ⇒ 停泊 0.20",
          abs(float(a.loc["2022-01-04", "structural_parked_weight"]) - 0.20) < 1e-12,
          "parked=%s" % a.loc["2022-01-04", "structural_parked_weight"])
    check("A2b 黄金 above_ma60=False 的日子 ⇒ 留现金（不放宽）",
          abs(float(a.loc["2022-01-05", "structural_parked_weight"])) < 1e-12
          and abs(float(a.loc["2022-01-05", "cash_left_weight"]) - 0.20) < 1e-12,
          "parked=%s cash_left=%s" % (a.loc["2022-01-05", "structural_parked_weight"],
                                       a.loc["2022-01-05", "cash_left_weight"]))
    check("A2c 停泊标的必须是黄金（不是次优候选）",
          str(a.loc["2022-01-04", "structural_parked_code"]) == C.PARK_GOLD_CODE,
          str(a.loc["2022-01-04", "structural_parked_code"]))
    eq_before = tg[tg["code"] == "510300"].sort_values("signal_date")["weight"].tolist()
    eq_after = out[out["code"] == "510300"].sort_values("signal_date")["weight"].tolist()
    check("A4 权益部分权重一字未动", eq_before == eq_after, "%s vs %s" % (eq_before, eq_after))
    tot = out.groupby("signal_date")["weight"].sum().to_dict()
    equity = out[out["code"].isin(["510300", "510500"])].groupby("signal_date")["weight"].sum().to_dict()
    check("A4b 权益合计仍 = 权益上限 0.80（不被停泊突破）",
          all(abs(v - 0.80) < 1e-12 for v in equity.values()), str(equity))
    check("A4c 停泊后总仓位 = 1.00（黄金那两天）",
          abs(tot["2022-01-04"] - 1.0) < 1e-12, str(tot["2022-01-04"]))
    check("A4d 黄金不在 MA60 之上的那天总仓位仍 = 0.80",
          abs(tot["2022-01-05"] - 0.80) < 1e-12, str(tot["2022-01-05"]))

    feat_bad = feat.copy()
    feat_bad.loc[feat_bad["code"] == C.PARK_GOLD_CODE, "is_defensive"] = False
    _, audit_bad = apply_structural_cash_parking(tg, feat_bad, park_codes_for("gold"),
                                                 require_above_ma60=True)
    ab = audit_bad.set_index("signal_date")
    check("A3 黄金不是避险资产 ⇒ 不许停泊（留现金）",
          abs(float(ab.loc["2022-01-04", "structural_parked_weight"])) < 1e-12,
          "parked=%s" % ab.loc["2022-01-04", "structural_parked_weight"])
    feat_pit = feat.copy()
    feat_pit.loc[feat_pit["code"] == C.PARK_GOLD_CODE, "pit_eligible"] = False
    _, audit_pit = apply_structural_cash_parking(tg, feat_pit, park_codes_for("gold"),
                                                 require_above_ma60=True)
    ap = audit_pit.set_index("signal_date")
    check("A3b 黄金没过 PIT 入池 ⇒ 不许停泊（留现金）",
          abs(float(ap.loc["2022-01-04", "structural_parked_weight"])) < 1e-12,
          "parked=%s" % ap.loc["2022-01-04", "structural_parked_weight"])

    tg3 = _targets(include_gold=True)
    out3, audit3 = apply_structural_cash_parking(tg3, feat, park_codes_for("gold"),
                                                  require_above_ma60=True)
    g3 = out3[(out3["signal_date"] == "2022-01-04") & (out3["code"] == C.PARK_GOLD_CODE)]
    check("A5 同一 (date,code) 只留一行", len(g3) == 1, "n=%d" % len(g3))
    check("A5b 已有权重与结构性现金合并（0.05 + 0.15 = 0.20）",
          len(g3) == 1 and abs(float(g3.iloc[0]["weight"]) - 0.20) < 1e-12,
          "w=%s" % (float(g3.iloc[0]["weight"]) if len(g3) else "n/a"))

    ag = audit.set_index("signal_date")
    check("A6 黄金 1 手 ≈ 500 元 ≤ 参考现金 6,000 元 ⇒ 买得起",
          bool(ag.loc["2022-01-04", "park_lot_affordable_reference"]),
          "lot=%s ref_cash=%s" % (ag.loc["2022-01-04", "park_lot_cost_yuan"],
                                   ag.loc["2022-01-04", "park_reference_cash_yuan"]))
    _, auditb2 = apply_structural_cash_parking(tg, feat, park_codes_for("bond"),
                                                require_above_ma60=True)
    abb = auditb2.set_index("signal_date")
    check("A6b 国债 1 手 ≈ 11,000 元 > 参考现金 6,000 元 ⇒ 买不起",
          (not bool(abb.loc["2022-01-04", "park_lot_affordable_reference"])),
          "lot=%s ref_cash=%s" % (abb.loc["2022-01-04", "park_lot_cost_yuan"],
                                   abb.loc["2022-01-04", "park_reference_cash_yuan"]))
    check("A6c 国债臂照样产出停泊权重（买不买得起由撮合引擎判定）",
          abs(float(abb.loc["2022-01-04", "structural_parked_weight"]) - 0.20) < 1e-12,
          "parked=%s" % abb.loc["2022-01-04", "structural_parked_weight"])

    out_off, audit_off = apply_structural_cash_parking(tg, feat, (), require_above_ma60=True)
    same = out_off.sort_values(["signal_date", "code"]).reset_index(drop=True)
    ref = tg.sort_values(["signal_date", "code"]).reset_index(drop=True)
    check("A7 停泊标的为空 ⇒ 目标权重逐位不变", same.equals(ref))
    check("A7b 停泊标的为空 ⇒ 审计全 0",
          abs(float(audit_off["structural_parked_weight"].abs().sum())) < 1e-12,
          "sum=%s" % audit_off["structural_parked_weight"].abs().sum())

    # ---------- A8：当日**零目标**（权益/避险都没选中）⇒ 结构性现金 = 1.0 ----------
    empty = pd.DataFrame({"signal_date": [], "code": [], "weight": []})
    out8, audit8 = apply_structural_cash_parking(empty, feat, park_codes_for("gold"),
                                                 require_above_ma60=True,
                                                 signal_date="2022-01-04")
    a8 = audit8.set_index("signal_date")
    g8 = out8[out8["code"] == C.PARK_GOLD_CODE]
    check("A8 当日零目标 ⇒ 结构性现金 = 1.0",
          abs(float(a8.loc["2022-01-04", "structural_cash_weight"]) - 1.0) < 1e-12,
          "cash=%s" % a8.loc["2022-01-04", "structural_cash_weight"])
    check("A8b 当日零目标 ⇒ 仍按铁律停泊（黄金站上 MA60）",
          len(g8) == 1 and abs(float(g8.iloc[0]["weight"]) - 1.0) < 1e-12,
          "n=%d w=%s" % (len(g8), float(g8.iloc[0]["weight"]) if len(g8) else "n/a"))
    # 2022-01-05：合成数据里黄金**跌破** MA60（第 2 天）
    out8c, audit8c = apply_structural_cash_parking(empty, feat, park_codes_for("gold"),
                                                   require_above_ma60=True,
                                                   signal_date="2022-01-05")
    a8c = audit8c.set_index("signal_date")
    check("A8c 当日零目标 + 黄金不在 MA60 之上 ⇒ 留现金（不放宽）",
          len(out8c) == 0
          and abs(float(a8c.loc["2022-01-05", "structural_parked_weight"])) < 1e-12,
          "n=%d parked=%s" % (len(out8c),
                              a8c.loc["2022-01-05", "structural_parked_weight"]))

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rep["n_pass"] = len(PASSED)
    rep["n_fail"] = len(FAILED)
    rep["passed"] = PASSED
    rep["failed"] = FAILED
    (OUT_DIR / "selftest_report.json").write_text(
        json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print("")
    print("总计：PASS %d / FAIL %d" % (len(PASSED), len(FAILED)))
    if FAILED:
        print("失败项：")
        for f in FAILED:
            print("  " + f)
    print("[selftest] 报告落盘：%s" % (OUT_DIR / "selftest_report.json"))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
