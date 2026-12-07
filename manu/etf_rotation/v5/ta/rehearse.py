#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 3 · **端到端快照演练**：信号日 → 蒸馏 → TA → 校验 → 合并 → 撮合 → 净值。

用法（服务器，conda env ql）：
    python manu/etf_rotation/v5/ta/rehearse.py
    python manu/etf_rotation/v5/ta/rehearse.py --mock-mode prose      # 演练降级路径
    python manu/etf_rotation/v5/ta/rehearse.py --window 2024-01-01:2026-11-03 --blind-ack

🔴 **盲段铁律（最重要的一条）**
    config_v2.TEST = ("2024-01-01", "2026-11-03") ＝ **V2 正在跑的一年盲测段**。
    ⇒ 默认窗口 = **2019-01-01 ~ 2023-12-31**（阶段 2 的同一 OOS 窗 ⇒ 与 arm3 可比）；
    ⇒ 想碰 2024+ **必须显式 --blind-ack**，否则 **rc=2 直接拒绝执行**；
    ⇒ 一旦用了盲段，manifest 必须落 blind_segment_used: true 与 blind_window。
    ⇒ 盲段模式下走**单窗口前推**（训练段 = 窗口之前的全部可用历史；OOS = 窗口本身）
      —— 这正是「上线后往前跑」的真实形态；五折只用于 2019-2023 的可比性对照。

🔴 **产物**：一律落 <RESULTS_ROOT>/v5/stage3/<stamp>/（**禁落 /tmp**）。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import sys
from pathlib import Path
from typing import Optional

import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402
from arms.score import score_arm  # noqa: E402
from execution.fill import run_backtest  # noqa: E402
from ta.client import make_backend  # noqa: E402
from ta.distill import build_payload  # noqa: E402
from ta.merge import merge_ta_into_targets  # noqa: E402
from ta.schema import validate_ta_json  # noqa: E402
from execution.gates import as_bool  # noqa: E402

try:  # 🔴 口径必须与阶段 2 **完全一致** ⇒ 直接复用 arms 的实现，不另写一套
    from arms.walkforward import (  # noqa: E402
        _default_gate_fn,
        _metrics_from_nav,
        _score_maps,
        _turnover_from_trades,
        build_fold_specs,
        daily_dispersion,
        rebalance_dates,
        select_targets,
    )
except ImportError as exc:  # pragma: no cover
    raise RuntimeError("🔴 arms/walkforward.py 的公共接口变了（%s）⇒ 请对齐后重跑" % exc) from exc


def _md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_window(text: str) -> tuple:
    parts = str(text).split(":")
    if len(parts) != 2:
        raise ValueError("🔴 --window 格式须为 START:END")
    return parts[0].strip(), parts[1].strip()


def _calendar(feat: pd.DataFrame, forbid_from: Optional[str]) -> list:
    dates = sorted({str(d) for d in feat["date"].unique()})
    if forbid_from:
        dates = [d for d in dates if d < forbid_from]
    if not dates:
        raise ValueError("🔴 交易日历为空")
    return dates


def _blind_spec(cal: list, win_start: str, win_end: str) -> dict:
    """盲段模式的**单窗口前推**折定义（训练段 = 窗口之前的全部历史）。"""
    oos_days = [d for d in cal if win_start <= d <= win_end]
    if not oos_days:
        raise ValueError("🔴 盲段窗口 %s ~ %s 内没有交易日" % (win_start, win_end))
    train_days = [d for d in cal if d < win_start]
    # 🔴 训练段的标签窗口不得伸进 OOS（embargo：标签地平线 = LABEL_HORIZON_DAYS）
    usable = [d for d in train_days if cal.index(d) + C.LABEL_HORIZON_DAYS <= cal.index(oos_days[0]) - 1]
    if not usable:
        raise ValueError("🔴 盲段窗口之前的可用训练样本为空")
    return {
        "fold_id": 0,
        "train_start": cal[0],
        "train_end_effective": usable[-1],
        "oos_start": oos_days[0],
        "oos_end": oos_days[-1],
        "oos_start_actual": oos_days[0],
        "oos_end_actual": oos_days[-1],
        "mode": "single_window_push_forward",
    }


def _score_frames(scores: pd.DataFrame) -> dict:
    """按 date 预切**分数表**（DataFrame 版，供蒸馏用）。

    🔴 注意：阶段 2 的 `_score_maps` 返回的是 **Series**（index=code）⇒ 那是
       `select_targets` 的入参口径；本函数返回 **DataFrame**（带 code 列）⇒ 是
       `ta.distill.build_payload` 的入参口径。**两者不可混用**（否则 `map()` 会炸）。
    """
    out = {}
    for d, g in scores.groupby("date"):
        out[str(d)] = g[["code", "score", "score_raw"]].copy()
    return out


def _trim_nav(nav: pd.DataFrame, cal: list, oos_start: str, oos_end: str) -> pd.DataFrame:
    """把引擎净值**裁到 OOS 窗** ＋ 起始补「全现金」占位行（与阶段 2 口径一致）。

    🔴 为什么必须裁：引擎一路盯市到特征表末尾（含 2018 的训练段）⇒ 不裁的话
       年化/夏普/回撤会被训练段污染（阶段 2 踩过这个坑，已固化在 `§十四.191`）。
    """
    if nav is None or not len(nav):
        return nav
    d = nav["date"].astype(str)
    nav = nav[(d >= oos_start) & (d <= oos_end)].reset_index(drop=True)
    if not len(nav):
        return nav
    pad_days = [x for x in cal if oos_start <= x < str(nav["date"].iloc[0])]
    if pad_days:
        pad = pd.DataFrame({"date": pad_days, "nav": C.INITIAL_CAPITAL, "cash": C.INITIAL_CAPITAL, "position_value": 0.0, "n_positions": 0})
        nav = pd.concat([pad, nav], ignore_index=True)
    return nav


def run_rehearsal(window="2019-01-01:2023-12-31", blind_ack=False, backend="mock", mock_mode="valid",
                  arm="arm3", features=None, out_dir=None, top_k=None, veto_count=1, policy=None) -> dict:
    """跑一次端到端演练，返回 manifest 字典。"""
    win_start, win_end = _parse_window(window)
    blind_used = bool(win_end >= C.BLIND_SEGMENT_START or win_start >= C.BLIND_SEGMENT_START)
    if blind_used and not blind_ack:
        sys.stderr.write("🔴 窗口 %s 触碰 V2 盲测段（%s ~ %s）⇒ 拒绝执行。\n   如确需演练，请显式加 --blind-ack（该动作会消耗 V2 的单盲段）。\n" % (window, C.BLIND_SEGMENT_START, C.BLIND_SEGMENT_END))
        raise SystemExit(2)

    stamp = _dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    out_root = Path(out_dir) if out_dir else (C.V5_RESULTS_ROOT / "stage3" / stamp)
    (out_root / "payloads").mkdir(parents=True, exist_ok=True)
    (out_root / "decisions").mkdir(parents=True, exist_ok=True)

    feat = pd.read_csv(features or C.FEATURES_CSV, dtype={"code": str})
    feat["date"] = feat["date"].astype(str)
    feat["code"] = feat["code"].astype(str).str.zfill(6)
    # 🔴 **训练段必须保留**（五折的折 1 要用 2018 的历史训练）⇒ 不能只留 OOS 窗口
    if blind_used:
        feat = feat[feat["date"] <= win_end].copy()
    else:
        feat = feat[feat["date"] < C.FORBIDDEN_FROM].copy()
    if feat.empty:
        raise SystemExit("🔴 窗口 %s 内没有特征数据" % window)

    # 🔴 每个信号日的「权益」代码集合（**不含避险资产** ⇒ equity_cap 只管这些行）
    eq_by_date = {}
    for d, g in feat.groupby("date"):
        if "is_defensive" in g.columns:
            isdef = as_bool(g["is_defensive"])
        else:
            isdef = pd.Series(False, index=g.index)
        eq_by_date[str(d)] = set(g.loc[~isdef, "code"].astype(str))

    forbid = None if blind_used else C.FORBIDDEN_FROM
    cal = _calendar(feat, forbid)
    if blind_used:
        specs = [_blind_spec(cal, win_start, win_end)]
    else:
        specs = [s.as_dict() for s in build_fold_specs(cal) if s.oos_start >= win_start and s.oos_end <= win_end]
    if not specs:
        raise SystemExit("🔴 窗口 %s 内没有可用的折" % window)

    rebal = rebalance_dates(cal)
    tk = int(top_k or C.TOP_K)
    backend_kwargs = {"mode": mock_mode, "veto_count": veto_count} if backend.lower() == "mock" else {}
    ta_backend = make_backend(backend, **backend_kwargs)
    # 🔴 门控函数**必须**用阶段 2 的默认实现（否则口径分叉）
    gate_fn = _default_gate_fn()

    holdings = {}
    pure_parts = []
    merged_parts = []
    merge_rows = []
    payload_files = []
    decision_files = []
    n_degraded = 0
    n_veto_applied = 0
    n_cap_tightened = 0

    # ---- 每折的模型分数**只算一次**（两条链共用 ⇒ 差异只可能来自 TA）----
    fold_data = []
    for spec in specs:
        train_df = feat[(feat["date"] >= spec["train_start"]) & (feat["date"] <= spec["train_end_effective"])]
        need_train = arm in ("arm2", "arm3")
        scores = score_arm(arm, feat, train_df if need_train else None)
        smaps = _score_maps(scores)
        sframes = _score_frames(scores)
        disp_hist = daily_dispersion(scores)
        oos_rebal = [d for d in rebal if spec["oos_start"] <= d <= spec["oos_end"]]
        fold_data.append((spec, scores, smaps, sframes, disp_hist, oos_rebal))

    # ---- 链 A · 纯量化基线（**持仓按纯量化续接** ⇒ 与阶段 2 arm3 口径逐位一致）----
    holdings = {}
    for _spec, scores, smaps, _sframes, disp_hist, oos_rebal in fold_data:
        targets, audit = select_targets(feat, scores, oos_rebal, holdings, gate_fn, tk, score_maps=smaps, disp_hist=disp_hist)
        if targets.empty:
            continue
        pure_parts.append(targets)
        last_d = targets["signal_date"].max()
        holdings = targets[targets["signal_date"] == last_d].set_index("code")["weight"].to_dict()

    # ---- 链 B · TA 链（**持仓按合并后的目标续接** ⇒ TA 的影响被完整计入）----
    holdings = {}
    for _spec, scores, smaps, sframes, disp_hist, oos_rebal in fold_data:
        targets, audit = select_targets(feat, scores, oos_rebal, holdings, gate_fn, tk, score_maps=smaps, disp_hist=disp_hist)
        if targets.empty:
            continue
        merged_rows_day = []
        for d in oos_rebal:
            day_rows = targets[targets["signal_date"] == d]
            if day_rows.empty:
                continue
            st = dict(audit.get(d) or {})
            payload = build_payload(feat, sframes, d, market_state=st or None, policy=policy)
            pf = out_root / "payloads" / ("%s.json" % d)
            pf.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            payload_files.append(pf)
            cand_codes = [c["code"] for c in payload["candidates"]]
            raw = ta_backend.call(payload)
            decision = validate_ta_json(raw, signal_date=d, candidate_codes=cand_codes)
            if decision.degraded:
                n_degraded += 1
            df_ = out_root / "decisions" / ("%s.json" % d)
            df_.write_text(json.dumps({"raw_text": raw, "decision": decision.as_dict()}, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            decision_files.append(df_)
            rules_cap = float(st.get("equity_cap", C.NORMAL_EQUITY_CAP))
            mr = merge_ta_into_targets(day_rows, decision, rules_cap=rules_cap, signal_date=d, equity_codes=eq_by_date.get(d))
            if mr.vetoed_codes:
                n_veto_applied += 1
            if mr.final_cap < rules_cap - 1e-12:
                n_cap_tightened += 1
            row = {"signal_date": d, "rules_cap": rules_cap, "ta_cap": mr.ta_cap, "final_cap": mr.final_cap, "degraded": mr.degraded, "degrade_reason": mr.degrade_reason, "n_vetoed": len(mr.vetoed_codes), "vetoed_codes": ",".join(mr.vetoed_codes), "n_targets_after": int(len(mr.targets)), "equity_weight_after": mr.equity_weight_after, "total_weight_after": mr.total_weight_after, "notes": " | ".join(mr.notes)}
            merge_rows.append(row)
            merged_rows_day.append(mr.targets)
        if merged_rows_day:
            merged = pd.concat(merged_rows_day, ignore_index=True)
            merged_parts.append(merged)
            last_d = merged["signal_date"].max()
            holdings = merged[merged["signal_date"] == last_d].set_index("code")["weight"].to_dict()

    if not merged_parts:
        raise SystemExit("🔴 演练没有产生任何目标权重")
    pure_targets = pd.concat(pure_parts, ignore_index=True).sort_values(["signal_date", "code"]).reset_index(drop=True)
    merged_targets = pd.concat(merged_parts, ignore_index=True).sort_values(["signal_date", "code"]).reset_index(drop=True)

    # ---- 撮合：纯量化基线 vs TA 合并版（**同一条链**，可比）----
    res_pure = run_backtest(pure_targets, feat)
    res_merged = run_backtest(merged_targets, feat)
    oos_start_actual = str(specs[0]["oos_start_actual"])
    oos_end_actual = str(specs[-1]["oos_end_actual"])
    nav_pure = _trim_nav(res_pure.nav, cal, oos_start_actual, oos_end_actual)
    nav_merged = _trim_nav(res_merged.nav, cal, oos_start_actual, oos_end_actual)
    one_p, two_p = _turnover_from_trades(res_pure.trades, nav_pure)
    one_m, two_m = _turnover_from_trades(res_merged.trades, nav_merged)
    m_pure = _metrics_from_nav(nav_pure, one_p, two_p, int(res_pure.metrics.get("n_trades", 0)), int(res_pure.metrics.get("n_skipped_small", 0)))
    m_merged = _metrics_from_nav(nav_merged, one_m, two_m, int(res_merged.metrics.get("n_trades", 0)), int(res_merged.metrics.get("n_skipped_small", 0)))

    pure_targets.to_csv(out_root / "targets_pure_oos.csv", index=False)
    merged_targets.to_csv(out_root / "targets_ta_oos.csv", index=False)
    nav_pure.to_csv(out_root / "nav_pure_oos.csv", index=False)
    nav_merged.to_csv(out_root / "nav_ta_oos.csv", index=False)
    if res_pure.trades is not None:
        res_pure.trades.to_csv(out_root / "trades_pure_oos.csv", index=False)
    if res_merged.trades is not None:
        res_merged.trades.to_csv(out_root / "trades_ta_oos.csv", index=False)
    merge_df = pd.DataFrame(merge_rows)
    merge_df.to_csv(out_root / "merge_audit.csv", index=False)

    # ---- 硬断言：一票否决与仓位上限**真的**生效 ----
    # 🔴 否决是**逐信号日**的 ⇒ 断言必须**按日**核对（不能用全局集合：
    #    某日被否决的代码在**别的日子**被规则层重新选中是合法的）。
    vetoed_by_date = {}
    for row in merge_rows:
        vetoed_by_date[row["signal_date"]] = {c for c in str(row.get("vetoed_codes") or "").split(",") if c}
        assert float(row["equity_weight_after"]) <= float(row["final_cap"]) + 1e-9, "🔴 合并后权益权重超过 final_cap（%s）" % row["signal_date"]
    for d, codes in vetoed_by_date.items():
        if not codes:
            continue
        day_codes = set(merged_targets[merged_targets["signal_date"] == d]["code"].astype(str))
        assert not (day_codes & codes), "🔴 一票否决未落地：%s 在 %s 仍在目标权重里" % (sorted(day_codes & codes), d)

    files = {}
    for p in sorted(out_root.rglob("*")):
        if p.is_file() and p.name != "manifest.json":
            files[str(p.relative_to(out_root))] = {"bytes": p.stat().st_size, "md5": _md5(p)}

    manifest = {
        "schema_version": C.TA_SCHEMA_VERSION,
        "created_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "arm": arm,
        "top_k": tk,
        "ta_backend": ta_backend.name,
        "ta_mock_mode": mock_mode if backend.lower() == "mock" else None,
        "ta_calls": len(getattr(ta_backend, "calls", []) or []),
        "real_llm_calls": (0 if ta_backend.name != "minimax" else len(getattr(ta_backend, "calls", []) or [])),
        "window": [win_start, win_end],
        "oos_window": [specs[0]["oos_start"], specs[-1]["oos_end"]],
        "oos_window_actual": [oos_start_actual, oos_end_actual],
        "blind_segment_used": blind_used,
        "blind_window": ([C.BLIND_SEGMENT_START, C.BLIND_SEGMENT_END] if blind_used else None),
        "blind_ack": bool(blind_ack),
        "folds": specs,
        "n_signal_dates": len(merge_rows),
        "n_payloads": len(payload_files),
        "n_decisions": len(decision_files),
        "n_degraded": n_degraded,
        "n_veto_applied": n_veto_applied,
        "n_cap_tightened": n_cap_tightened,
        "metrics_pure_quant": m_pure,
        "metrics_with_ta": m_merged,
        "engine_metrics_pure": dict(res_pure.metrics),
        "engine_metrics_ta": dict(res_merged.metrics),
        "files": files,
        "disclosure": [
            "标签/撮合/门控口径与阶段 2 完全一致（复用 arms/execution 实现，未另写一套）",
            "TA 输入只含 Top-%d 候选 × %d 维浓缩摘要 ＋ 上下文字段 ＋ 市场状态 ＋ 政策块" % (int(C.TA_TOP_K), len(C.TA_FEATURE_DIMS)),
            "TA 只能收紧仓位上限（final_cap = min(规则层 cap, TA cap)），不能放松",
            "TA 输出降级 ⇒ 目标权重一字不改（确定性规则兜底）并落 manifest",
            "本轮默认后端为 mock ⇒ 零真实 LLM 调用、逐字节可复现",
            "🔴 **mock 的否决策略是「对抗性」的**（每次否决综合分最高的候选）"
            "⇒ TA 链的业绩数字是**最坏情形演练**，**不是 TA 的能力评估**，也不是任何研究结论；"
            "它的作用是验证「否决/压仓/降级三条链路真的生效」",
        ],
    }
    with (out_root / "manifest.json").open("w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2, default=str)
    return manifest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="V5 阶段 3 · TA JSON 契约端到端快照演练")
    ap.add_argument("--window", default="2019-01-01:2023-12-31", help="演练窗口 START:END")
    ap.add_argument("--blind-ack", action="store_true", help="显式承认触碰 V2 盲测段")
    ap.add_argument("--backend", default="mock", choices=["mock", "minimax"])
    ap.add_argument("--mock-mode", default="valid", help="mock 输出模式")
    ap.add_argument("--arm", default="arm3")
    ap.add_argument("--features", default=None)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--top-k", type=int, default=None)
    ap.add_argument("--veto-count", type=int, default=1)
    args = ap.parse_args(argv)

    manifest = run_rehearsal(window=args.window, blind_ack=args.blind_ack, backend=args.backend, mock_mode=args.mock_mode, arm=args.arm, features=Path(args.features) if args.features else None, out_dir=Path(args.out_dir) if args.out_dir else None, top_k=args.top_k, veto_count=args.veto_count)
    summary = {"n_signal_dates": manifest["n_signal_dates"], "n_degraded": manifest["n_degraded"], "n_veto_applied": manifest["n_veto_applied"], "n_cap_tightened": manifest["n_cap_tightened"], "blind_segment_used": manifest["blind_segment_used"], "sharpe_pure": manifest["metrics_pure_quant"].get("sharpe"), "sharpe_ta": manifest["metrics_with_ta"].get("sharpe")}
    print("[stage3] 演练完成 ⇒ %s" % json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
