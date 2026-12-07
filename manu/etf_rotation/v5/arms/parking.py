#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 4 · 实验 1：结构性现金再配置（3 万元一手门槛 ＋ 真实摩擦）。

🔴 **这是什么**：把「权益上限之外的**永久**留存现金」（**结构性现金** ＝ 1 − 当日目标权重合计）
   投到**避险标的**上（默认 518880 黄金；大资金对照组 511260 十年国债）。
🔴 **这不是什么**：**不是**「门控释放仓位的停泊」—— 实测门控释放权重恒 **0.000**
   （Top-3 席位被 MA60 拦后由次优候选补上 ⇒ 门控从不释放仓位）⇒ 那条路在阶段 2.5 的 L4 里
   实测**完全无效**（L4 ≡ L3）。本模块是**资产配置决策**，与门控无关。
🔴 **口径**：
   * 停泊标的必须 ① 在 V5 池内 ② 当日 `is_defensive == True` ③ 当日 `pit_eligible`
     ④ 当日**自身** `above_ma60 == True`（**不许放宽**）⇒ 否则该笔现金**留现金**。
   * 停泊权重**不计入权益上限**（`equity_cap` 是「权益」上限，黄金/国债是避险资产）
     ⇒ 停泊后总仓位可到 1.0，但**权益**部分仍 ≤ 当日 `equity_cap`。
   * **真实摩擦一律由撮合引擎承担**（最低佣金 5 元/笔、100 股整手、单笔 < 2500 元跳过、
     单边 5bp 滑点）⇒ 本模块**只产出目标权重**，不自己算成交、不自己下单。

用法（服务器，ql env）：
    python manu/etf_rotation/v5/arms/parking.py            # 干跑（只打印计划，不跑回测）
    python manu/etf_rotation/v5/arms/parking.py --run      # 真跑四个臂
产物：<RESULTS_ROOT>/v5/stage4/parking/（🔴 禁落 /tmp）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Callable, Optional, Sequence

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from execution.fill import EngineConfig, run_backtest  # noqa: E402
from execution.gates import as_bool  # noqa: E402
from report.render_stage4_parking import render  # noqa: E402

from arms.walkforward import GatePolicy, run_walkforward  # noqa: E402

#: 阶段 4 的输出根（禁落 /tmp）
STAGE4_DIR = C.V5_RESULTS_ROOT / "stage4" / "parking"

#: 停泊策略名 → 候选标的（按优先级；第一个合格的被采用）
PARK_MODES: dict[str, tuple[str, ...]] = {
    "off": (),
    "gold": (C.PARK_GOLD_CODE,),
    "bond": (C.PARK_BOND_CODE,),
    "gold_or_bond": (C.PARK_GOLD_CODE, C.PARK_BOND_CODE),
}

#: 审计列（顺序固定，便于渲染与断言）
AUDIT_COLUMNS = (
    "signal_date", "structural_cash_weight", "structural_parked_weight",
    "structural_parked_code", "cash_left_weight", "park_target_above_ma60",
    "park_target_is_defensive", "park_target_pit_eligible", "park_price_field",
    "park_price", "park_lot_cost_yuan", "park_reference_cash_yuan",
    "park_lot_affordable_reference", "n_targets_before", "n_targets_after",
)


def _lookup(pivot: pd.DataFrame, date: str, code: str):
    """从 pivot 表里取 (date, code) 的值；缺失 ⇒ None。"""
    if pivot is None or pivot.empty or code not in pivot.columns or date not in pivot.index:
        return None
    try:
        v = pivot.at[date, code]
    except KeyError:
        return None
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        return None
    return v


def _pivot_bool(sub: pd.DataFrame, col: str) -> pd.DataFrame:
    """把特征表的布尔列 pivot 成 [date × code]（NaN ⇒ False）。"""
    if sub.empty or col not in sub.columns:
        return pd.DataFrame()
    tmp = sub[["date", "code"]].copy()
    tmp["v"] = as_bool(sub[col]).to_numpy()
    return tmp.pivot_table(index="date", columns="code", values="v", aggfunc="last")


def _price_field(feat: pd.DataFrame) -> str:
    """停泊「一手门槛」体检用哪个价格列：**优先不复权 close_raw**（P0 修复后的真实成交价）。"""
    return "close_raw" if "close_raw" in feat.columns else "close"


def apply_structural_cash_parking(
    targets: pd.DataFrame,
    feat: pd.DataFrame,
    park_codes: Sequence[str],
    require_above_ma60: bool = True,
    signal_date: Optional[str] = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """把**结构性现金**停泊到避险标的（执行层资产配置；不改模型/特征/信号日）。

    参数
    ----
    targets     : [signal_date, code, weight]（纯量化目标权重）
    feat        : 特征表（需含 above_ma60 / is_defensive / pit_eligible / 价格列）
    park_codes  : 候选停泊标的（**按优先级**排列；第一个合格的被采用）
    require_above_ma60 : 是否要求停泊标的**自身**站上 MA60（默认 True；**不许放宽**）

    返回
    ----
    targets_out : 停泊后的目标权重（同一 (date, code) 只留一行；已存在则**合并**权重，
                  避免引擎按 dict 覆盖丢权重）
    audit_df    : 逐信号日的停泊审计（结构性现金 / 停泊权重 / 停泊代码 / 剩余现金 /
                  一手门槛体检…）
    """
    codes = [str(c).zfill(6) for c in park_codes]
    tg = targets.copy()
    if tg.empty and signal_date is None:
        return tg, pd.DataFrame(columns=list(AUDIT_COLUMNS))
    if tg.empty:
        # 当日一个目标都没有 ⇒ 结构性现金 = 1.0（仍要按同一套铁律决定停泊 or 留现金）
        tg = pd.DataFrame({"signal_date": [], "code": [], "weight": []})
    else:
        tg["signal_date"] = tg["signal_date"].astype(str)
    tg["code"] = tg["code"].astype(str).str.zfill(6)
    tg["weight"] = pd.to_numeric(tg["weight"], errors="coerce").fillna(0.0)

    f = feat.copy()
    f["date"] = f["date"].astype(str)
    f["code"] = f["code"].astype(str).str.zfill(6)
    sub = f[f["code"].isin(codes)]
    piv_above = _pivot_bool(sub, "above_ma60")
    piv_isdef = _pivot_bool(sub, "is_defensive")
    piv_pit = _pivot_bool(sub, "pit_eligible")
    price_col = _price_field(f)
    if (not sub.empty) and price_col in sub.columns:
        piv_px = sub.pivot_table(index="date", columns="code", values=price_col, aggfunc="last")
    else:
        piv_px = pd.DataFrame()

    out_parts: list[pd.DataFrame] = []
    audit_rows: list[dict] = []
    groups = {str(d): g for d, g in tg.groupby("signal_date", sort=True)}
    dates = sorted(groups)
    if signal_date is not None and str(signal_date) not in groups:
        groups[str(signal_date)] = None
        dates = sorted(dates + [str(signal_date)])
    for d in dates:
        g = groups[d]
        if g is None:
            g = pd.DataFrame({"signal_date": [], "code": [], "weight": []})
        g = g[["signal_date", "code", "weight"]].copy()
        total = float(g["weight"].sum())
        structural_cash = max(0.0, 1.0 - total)
        n_before = int(len(g))
        chosen = ""
        above_flag = False
        isdef_flag = False
        pit_flag = False
        px = float("nan")
        for code in codes:
            v_above = _lookup(piv_above, d, code)
            v_isdef = _lookup(piv_isdef, d, code)
            v_pit = _lookup(piv_pit, d, code)
            # 🔴 「不许凭空造仓」：必须 ① 避险资产 ② 当日过 PIT 入池
            if v_isdef is None or not bool(v_isdef):
                continue
            if v_pit is None or not bool(v_pit):
                continue
            if require_above_ma60:
                if v_above is None or not bool(v_above):
                    continue
            chosen = code
            above_flag = bool(v_above) if v_above is not None else False
            isdef_flag = bool(v_isdef)
            pit_flag = bool(v_pit)
            v_px = _lookup(piv_px, d, code)
            if v_px is not None:
                try:
                    px = float(v_px)
                except (TypeError, ValueError):
                    px = float("nan")
            break

        parked = 0.0
        cash_left = structural_cash
        if chosen and structural_cash > 1e-12:
            mask = g["code"] == chosen
            if bool(mask.any()):
                # 已在目标里 ⇒ **合并**权重（否则引擎按 (date,code) 覆盖会丢权重）
                w_old = g.loc[mask, "weight"].astype(float)
                g.loc[mask, "weight"] = w_old + structural_cash
            else:
                g = pd.concat([g, pd.DataFrame([{
                    "signal_date": d, "code": chosen, "weight": structural_cash,
                }])], ignore_index=True)
            parked = structural_cash
            cash_left = 0.0

        if chosen and np.isfinite(px) and px > 0:
            lot_cost = float(px * C.LOT_SIZE)
        else:
            lot_cost = float("nan")
        ref_cash = float(structural_cash * C.INITIAL_CAPITAL)
        lot_ok = bool(np.isfinite(lot_cost) and lot_cost <= ref_cash + 1e-9)

        out_parts.append(g)
        audit_rows.append({
            "signal_date": d,
            "structural_cash_weight": float(structural_cash),
            "structural_parked_weight": float(parked),
            "structural_parked_code": chosen,
            "cash_left_weight": float(cash_left),
            "park_target_above_ma60": bool(above_flag),
            "park_target_is_defensive": bool(isdef_flag),
            "park_target_pit_eligible": bool(pit_flag),
            "park_price_field": price_col,
            "park_price": px,
            "park_lot_cost_yuan": lot_cost,
            "park_reference_cash_yuan": ref_cash,
            "park_lot_affordable_reference": lot_ok,
            "n_targets_before": n_before,
            "n_targets_after": int(len(g)),
        })

    out = pd.concat(out_parts, ignore_index=True) if out_parts else tg
    out = out.sort_values(["signal_date", "code"]).reset_index(drop=True)
    audit = pd.DataFrame(audit_rows, columns=list(AUDIT_COLUMNS))
    return out, audit


def park_codes_for(mode: str) -> tuple[str, ...]:
    if mode not in PARK_MODES:
        raise ValueError("🔴 未登记的停泊模式：%s（登记的：%s）" % (mode, sorted(PARK_MODES)))
    return PARK_MODES[mode]


def _engine() -> Callable:
    """真实摩擦口径的撮合引擎（常量一律来自 config_v5）。"""
    cfg = EngineConfig()
    return lambda targets, feat: run_backtest(targets, feat, cfg)


def _p0_ready() -> tuple[bool, str]:
    """P0（折溢价口径修复）是否已落地 —— **fail-closed**：没落地就不许跑阶段 4。"""
    panel = C.PANEL_CSV
    if not panel.is_file():
        return False, "🔴 面板不存在：%s" % panel
    try:
        with panel.open("r", encoding="utf-8") as fh:
            head = fh.readline().split(",")
    except OSError as exc:
        return False, "🔴 面板读不出来：%s" % exc
    if "close_raw" not in [c.strip() for c in head]:
        return False, "🔴 面板缺 close_raw 列 ⇒ P0 折溢价口径修复尚未落地（阶段 4 必须建立在修复后的干净数据上）"
    return True, "✅ 面板含 close_raw ⇒ P0 已落地"


def _trade_profile(trades: Optional[pd.DataFrame], park_code: str) -> dict:
    """停泊标的的**真实成交**画像（成交笔数 / 跳过原因 / 成交额 / 佣金）。"""
    empty = {"n_trades_park_code": 0, "n_skipped_park_code": 0,
             "park_turnover_yuan": 0.0, "park_commission_yuan": 0.0,
             "skip_reasons": {}}
    if trades is None or len(trades) == 0 or not park_code:
        return empty
    t = trades.copy()
    t["code"] = t["code"].astype(str).str.zfill(6)
    t = t[t["code"] == str(park_code).zfill(6)]
    ex = t[t["skipped_reason"].fillna("") == ""]
    reasons: dict[str, int] = {}
    for r in t[t["skipped_reason"].fillna("") != ""]["skipped_reason"].tolist():
        reasons[str(r)] = reasons.get(str(r), 0) + 1
    amt = float(pd.to_numeric(ex["amount"], errors="coerce").abs().sum()) if len(ex) else 0.0
    com = float(pd.to_numeric(ex["commission"], errors="coerce").abs().sum()) if len(ex) else 0.0
    return {
        "n_trades_park_code": int(len(ex)),
        "n_skipped_park_code": int(len(t) - len(ex)),
        "park_turnover_yuan": amt,
        "park_commission_yuan": com,
        "skip_reasons": reasons,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="V5 阶段 4 实验 1 · 结构性现金再配置")
    ap.add_argument("--features", default=None)
    ap.add_argument("--arm", default="arm3", help="主干模型臂（用户拍板 arm3）")
    ap.add_argument("--top-k", type=int, default=None)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--run", action="store_true",
                    help="真跑四个臂（默认只干跑：打印计划 + P0 门禁检查）")
    args = ap.parse_args(argv)

    fpath = Path(args.features) if args.features else C.FEATURES_CSV
    out_dir = Path(args.out_dir) if args.out_dir else STAGE4_DIR
    ready, why = _p0_ready()
    print("[stage4-parking] P0 门禁：%s" % why, flush=True)
    print("[stage4-parking] 计划：四臂 B0(0%% 现金) / B1(黄金 %s) / B2(国债 %s) / B3(黄金或国债)"
          % (C.PARK_GOLD_CODE, C.PARK_BOND_CODE), flush=True)
    print("[stage4-parking] 特征表：%s" % fpath, flush=True)
    if not args.run:
        print("[stage4-parking] 干跑结束（未加 --run ⇒ 不跑回测、不落产物）", flush=True)
        return 0
    if not ready:
        print("[stage4-parking] %s" % why, flush=True)
        return 2
    if not fpath.is_file():
        raise FileNotFoundError("🔴 特征表不存在：%s" % fpath)

    out_dir.mkdir(parents=True, exist_ok=True)
    feat = pd.read_csv(fpath, dtype={"code": str})
    feat["date"] = feat["date"].astype(str)
    feat["code"] = feat["code"].astype(str).str.zfill(6)
    n_all = len(feat)
    feat = feat[feat["date"] < C.FORBIDDEN_FROM].copy()
    print("[stage4-parking] 特征表：全量 %d 行 → 裁掉单盲段后 %d 行 / %d 只 / %s→%s"
          % (n_all, len(feat), feat["code"].nunique(), feat["date"].min(), feat["date"].max()),
          flush=True)

    modes = ("off", "gold", "bond", "gold_or_bond")
    rows: list[dict] = []
    audits: list[pd.DataFrame] = []
    eng = _engine()
    for mode in modes:
        pol = GatePolicy(name="stage4_%s" % mode, ma60=True, low_snr=True, qdii=True,
                         cash_parking=mode)
        res = run_walkforward(args.arm, feat, out_dir=out_dir / mode, engine=eng,
                              top_k=args.top_k, policy=pol)
        m = res["oos_metrics"]
        gs = m.get("gate_stats") or {}
        em = m.get("engine_metrics") or {}
        ad = res.get("selection_audit") or {}
        gdf = pd.DataFrame(list(ad.values())) if ad else pd.DataFrame()
        codes = park_codes_for(mode)
        park_code = codes[0] if codes else ""
        prof = _trade_profile(res.get("trades_oos"), park_code)
        # 🔴 引擎口径的**真实平均现金比例**（rebalances 里有 cash / nav_open）
        cash_ratio = float("nan")
        reb = res.get("rebalances_oos")
        if reb is not None and len(reb):
            cr = (pd.to_numeric(reb["cash"], errors="coerce")
                  / pd.to_numeric(reb["nav_open"], errors="coerce").replace(0.0, np.nan))
            if cr.notna().any():
                cash_ratio = float(cr.mean())
        rows.append({
            "mode": mode,
            "park_code": park_code,
            "cagr": m.get("cagr"),
            "sharpe": m.get("sharpe"),
            "mdd": m.get("mdd"),
            "ret_2023": m.get("ret_2023"),
            "turnover_one_side_annual": m.get("turnover_one_side_annual"),
            "turnover_two_side_annual": m.get("turnover_two_side_annual"),
            "n_trades": m.get("n_trades"),
            "n_skipped_small": m.get("n_skipped_small"),
            "n_days": m.get("n_days"),
            "total_commission": em.get("total_commission"),
            "final_nav": em.get("final_nav"),
            "mean_equity_weight": gs.get("mean_equity_weight"),
            "mean_defensive_weight": gs.get("mean_defensive_weight"),
            "mean_idle_cash_weight": gs.get("mean_idle_cash_weight"),
            "mean_structural_cash_weight": gs.get("mean_structural_cash_weight"),
            "total_structural_parked_weight": gs.get("total_structural_parked_weight"),
            "n_rebalances_with_structural_parking": gs.get("n_rebalances_with_structural_parking"),
            "engine_mean_cash_ratio": cash_ratio,
            "n_trades_park_code": prof["n_trades_park_code"],
            "n_skipped_park_code": prof["n_skipped_park_code"],
            "park_turnover_yuan": prof["park_turnover_yuan"],
            "park_commission_yuan": prof["park_commission_yuan"],
            "park_skip_reasons": json.dumps(prof["skip_reasons"], ensure_ascii=False),
        })
        if len(gdf):
            gdf = gdf.copy()
            gdf["mode"] = mode
            audits.append(gdf)
        print("[stage4-parking] %s：夏普 %s｜MDD %s｜2023 %s｜双边换手 %s｜成交 %s"
              % (mode, m.get("sharpe"), m.get("mdd"), m.get("ret_2023"),
                 m.get("turnover_two_side_annual"), m.get("n_trades")), flush=True)

    df = pd.DataFrame(rows)
    df.to_csv(out_dir / "summary.csv", index=False)
    if audits:
        pd.concat(audits, ignore_index=True).to_csv(out_dir / "parking_audit.csv", index=False)
    md = render(out_dir / "summary.csv", out_dir)
    print("[stage4-parking] 报告：%s" % md, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
