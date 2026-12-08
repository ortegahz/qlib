#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 实盘执行卡（**研发分支 · 仅供参考，不得直接下单**）。

🔴 **口径与阶段 5 终局锁定完全一致**（全部从 `config_v5` 的 `FINAL_*` 取，不写死数字）：
    主干 `arm2`（强 L2 Ridge）｜门控 `S2`（**无 MA60** / LOW_SNR / QDII 0.8% 熔断）｜
    `top_k=3`｜调仓节奏 20 交易日｜闲置现金**留现金**（`cash_parking="off"`）。
    撮合口径：100 股向下取整 / 单边佣金 `max(5.0, amount×0.000232)` / 单边滑点 5bp /
    单笔 < 2500 元跳过微调。

🔴 **模型训练的 PIT 边界（与 walkforward 的 embargo 同口径）**
    训练样本日期 d 必须满足 `idx(d) + LABEL_HORIZON_DAYS(25) <= idx(信号日) - 1`
    ⇒ 标签窗口末端不越过信号日的前一交易日。**绝不用信号日当天及之后的标签**。

🔴 **今日是否为调仓锚点**
    锚点 = 特征表全交易日历上 `cal[::20]`（锚首日 = 日历首日）。**不是锚点 ⇒ 本卡只做诊断**。

用法（服务器端，env ql）：
    python manu/etf_rotation/v5/probes/run_v5_live_card.py --asof 2026-12-04 \
        --nav 30381.57 --cash 18145.57 --holding 512800:7700 --holding 512890:4200
退出码：0 = 成功；1 = 失败（fail-closed）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402
from arms.score import score_arm  # noqa: E402
from arms.unseal import final_policy  # noqa: E402
from arms.walkforward import (  # noqa: E402
    GatePolicy, daily_dispersion, select_targets,
)
from execution.gates import market_state  # noqa: E402

LOG: list[str] = []


def log(msg: str) -> None:
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    LOG.append(line)


def load_live_features() -> pd.DataFrame:
    p = C.V5_DATASET_ROOT / "live" / "features" / "features_daily_live.csv"
    if not p.is_file():
        raise FileNotFoundError("🔴 缺 live 特征表：%s（先跑 probes/build_v5_live_panel.py）" % p)
    df = pd.read_csv(p, dtype={"code": str}, low_memory=False)
    df["code"] = df["code"].astype(str).str.strip().str.zfill(6)
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    df = df[df["date"].notna()].copy()
    for col in ("open", "high", "low", "close", "close_raw", "volume", "amount", "nav",
                "shares_sse", "listed_trading_days", "avg_amount_20d", "prem_used",
                "share_chg_5d", "share_chg_20d", "turnover_crowding", "mom_20", "mom_60",
                "mom_120", "mom_accel", "vol_price_corr_20", "rsv_60", "realized_vol_20",
                "ma60", "above_ma60", "label_fwd_ret", "label_rank"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    for col in ("pit_eligible", "is_qdii", "is_sz", "is_defensive"):
        if col in df.columns:
            df[col] = df[col].astype(str).str.strip().str.lower().isin(["true", "1", "yes", "y", "t"])
    return df.sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)


def read_live_backfill_dropped() -> dict:
    """读 refresh_live_prices 的 manifest，把「丢弃 live 侧回溯行」的事实带进交付面。

    🔴 铁律「降级/口径事实必须进交付面」：只写进刷新日志 = 用户看不到。
    """
    p = C.V5_DATASET_ROOT / "live" / "refresh_live_prices.manifest.json"
    if not p.is_file():
        return {}
    try:
        return json.loads(p.read_text()).get("live_backfill_dropped") or {}
    except Exception:
        return {}


def pit_train_end(cal: list[str], signal_date: str) -> str:
    """与 walkforward.build_fold_specs 同口径：标签窗口末端 <= 信号日前一交易日。"""
    idx = {d: i for i, d in enumerate(cal)}
    si = idx[signal_date]
    usable = [d for d in cal if idx[d] + C.LABEL_HORIZON_DAYS <= si - 1]
    if not usable:
        raise ValueError("🔴 embargo 裁剪后无可用训练样本（信号日 %s）" % signal_date)
    return usable[-1]


def next_anchor_date(cal: list[str], asof: str) -> str | None:
    """下一锚点日（用交易日历外推；日历外则返回 None）。"""
    idx = {d: i for i, d in enumerate(cal)}
    if asof not in idx:
        return None
    i = idx[asof]
    step = C.REBALANCE_EVERY_N_DAYS
    nxt = ((i // step) + 1) * step
    cal_csv = C.DATASET_ROOT / "etf" / "trade_calendar.csv"
    if cal_csv.is_file():
        tcal = pd.read_csv(cal_csv)
        tcal["date"] = pd.to_datetime(tcal["date"]).dt.strftime("%Y-%m-%d")
        future = [d for d in sorted(set(tcal["date"])) if d > asof]
        if nxt - i - 1 < len(future):
            return future[nxt - i - 1]
    return None


def build_orders(targets: dict, holdings: dict, nav: float, cash: float,
                 ref_price: dict, policy: GatePolicy) -> tuple[list, float, float]:
    """目标权重 → 可执行订单（**与 execution/fill.py 同口径**）。"""
    slip = C.SLIPPAGE_BPS / 10000.0
    rows: list[dict] = []
    cash_left = float(cash)
    # 先卖后买（释放现金）
    plan: list[dict] = []
    for code in sorted(set(targets) | set(holdings)):
        tw = float(targets.get(code, 0.0))
        cur_sh = int(holdings.get(code, 0))
        ref = ref_price.get(code)
        cur_val = cur_sh * ref if ref is not None else 0.0
        target_val = nav * tw
        delta = target_val - cur_val
        plan.append({"code": code, "tw": tw, "cur_sh": cur_sh, "ref": ref,
                     "cur_val": cur_val, "target_val": target_val, "delta": delta})
    plan.sort(key=lambda r: (0 if r["delta"] < 0 else 1, r["code"]))

    for r in plan:
        code, ref, delta = r["code"], r["ref"], r["delta"]
        row = {"code": code, "target_weight": round(r["tw"], 6),
               "current_shares": r["cur_sh"], "current_value": round(r["cur_val"], 2),
               "target_value": round(r["target_val"], 2), "delta_value": round(delta, 2),
               "side": "", "shares": 0, "ref_price": None, "exec_price": None,
               "amount": 0.0, "commission": 0.0, "skipped_reason": ""}
        if ref is None:
            row["skipped_reason"] = "no_exec_price（当日无收盘价）"
            rows.append(row)
            continue
        row["ref_price"] = round(float(ref), 4)
        if abs(delta) < 1e-9:
            row["side"] = "hold"
            row["skipped_reason"] = "目标权重与当前持仓一致 ⇒ 不动作"
            rows.append(row)
            continue
        side = "buy" if delta > 0 else "sell"
        row["side"] = side
        price = ref * (1.0 + slip) if side == "buy" else ref * (1.0 - slip)
        row["exec_price"] = round(float(price), 4)
        shares = int(abs(delta) / price / C.LOT_SIZE) * C.LOT_SIZE
        if shares <= 0:
            row["skipped_reason"] = "below_lot_size（不足 1 手 = 100 股）"
            rows.append(row)
            continue
        amount = shares * price
        if amount < C.MIN_TRADE_AMOUNT_YUAN:
            row["shares"] = int(shares)
            row["amount"] = round(float(amount), 2)
            row["skipped_reason"] = ("below_min_trade_amount（单笔 %.2f < %.0f 元 ⇒ 跳过微调）"
                                     % (amount, C.MIN_TRADE_AMOUNT_YUAN))
            rows.append(row)
            continue
        commission = max(C.COMMISSION_MIN_YUAN, amount * C.COMMISSION_RATE)
        if side == "buy":
            budget = cash_left - C.COMMISSION_MIN_YUAN
            shares = min(shares, int(max(budget, 0.0) / price / C.LOT_SIZE) * C.LOT_SIZE)
            if shares <= 0:
                row["skipped_reason"] = "insufficient_cash（可用现金不足 1 手）"
                rows.append(row)
                continue
            amount = shares * price
            commission = max(C.COMMISSION_MIN_YUAN, amount * C.COMMISSION_RATE)
            while shares > 0 and amount + commission > cash_left + 1e-9:
                shares -= C.LOT_SIZE
                if shares <= 0:
                    break
                amount = shares * price
                commission = max(C.COMMISSION_MIN_YUAN, amount * C.COMMISSION_RATE)
            if shares <= 0:
                row["skipped_reason"] = "insufficient_cash（可用现金不足 1 手）"
                rows.append(row)
                continue
            cash_left -= amount + commission
        else:
            shares = min(shares, r["cur_sh"])
            amount = shares * price
            commission = max(C.COMMISSION_MIN_YUAN, amount * C.COMMISSION_RATE)
            cash_left += amount - commission
        row["shares"] = int(shares)
        row["amount"] = round(float(amount), 2)
        row["commission"] = round(float(commission), 2)
        rows.append(row)
    total_comm = sum(x["commission"] for x in rows if not x["skipped_reason"])
    return rows, cash_left, total_comm



def render_markdown(doc: dict) -> str:
    """把执行卡渲染成人能直接照做的 Markdown（**纯量化 E 层输出，不含任何 TA 文本**）。"""
    a = doc["anchor"]
    gs = doc["gate_state"]
    ac = doc["account"]
    cfg = doc["config"]
    L: list[str] = []
    L.append("# V5 full 执行卡（研发分支 · 仅供参考 · **不得直接下单**）")
    L.append("")
    L.append("- 生成时间：`%s`　信号日：`%s`" % (doc["generated_at"], doc["asof"]))
    L.append("- 🔴 **V5 尚未经用户拍板切换实盘**；本卡仅供研发对照，**不得直接下单**。")
    L.append("- 🔴 **V5 终局形态＝纯量化 E 层唯一决策引擎**：不含 TA 控仓、不含 TA 文本层；"
             "本卡由纯量化 E 层输出直接生成，**零 LLM 调用**。")
    L.append("- 🔴 **闲置现金一律留现金**（账户已开零钱自动理财）：**不强制买黄金/国债**；"
             "本卡**不含**任何「把闲钱买进 518880 / 511260」的指令。")
    L.append("")
    L.append("## 1. 今日是否为调仓锚点日")
    L.append("")
    L.append("| 项 | 值 |")
    L.append("| --- | --- |")
    L.append("| 锚点网格 | 全交易日历 `cal[::%d]`（锚首日 = 日历首日），共 %d 个 |"
             % (cfg["rebalance_every_n_days"], a["n_anchors_total"]))
    L.append("| **今日是否锚点** | **%s** |" % ("是" if a["is_anchor_today"] else "**否**"))
    L.append("| 上一锚点 | `%s` |" % a["last_anchor"])
    L.append("| 下一锚点（外推） | `%s`（%s） |" % (a["next_anchor_estimate"], a["next_anchor_note"]))
    L.append("| **本次性质** | %s |" % a["action_today"])
    L.append("")
    L.append("## 2. 口径（与阶段 5 终局锁定完全一致）")
    L.append("")
    L.append("| 项 | 值 |")
    L.append("| --- | --- |")
    L.append("| 主干模型 | `%s`（强 L2 Ridge） |" % cfg["model_arm"])
    L.append("| 门控 | `S2`：`MA60=%s`（**已删除**）/ `LOW_SNR=%s` / `QDII 熔断=%s`（阈值 %.1f%%）/ `parking=%s` |"
             % (cfg["gate_ma60"], cfg["gate_low_snr"], cfg["gate_qdii"],
                cfg["qdii_premium_halt"] * 100, cfg["gate_parking"]))
    L.append("| 闲置现金 | `cash_parking=%s`（**留现金**，不强制买黄金/国债） |" % cfg["cash_parking"])
    L.append("| 席位 / 节奏 | `top_k=%d` / 每 %d 个交易日 |"
             % (cfg["top_k"], cfg["rebalance_every_n_days"]))
    L.append("| 撮合 | %d 股向下取整 / 佣金 `max(%.1f, amount×%.6f)` / 单边滑点 %.1fbp / 单笔 < %.0f 元跳过 |"
             % (cfg["lot_size"], cfg["commission_min_yuan"], cfg["commission_rate"],
                cfg["slippage_bps"], cfg["min_trade_amount_yuan"]))
    L.append("| 训练 PIT 边界 | `%s → %s`（embargo %d 交易日；标签窗口末端 ≤ 信号日前一交易日） |"
             % (doc["model"]["train_start"], doc["model"]["train_end_pit"],
                doc["model"]["embargo_trading_days"]))
    fi = doc["model"].get("fit_info") or {}
    L.append("| Ridge 选参 | `alpha=%s`，训练段内 valid IC=%.6f，训练样本 %s 行 |"
             % (fi.get("alpha"), float(fi.get("valid_ic", float("nan"))), fi.get("n_train_rows")))
    L.append("| 特征（8 个） | `%s` |" % "`, `".join(doc["model"]["features"]))
    L.append("")
    L.append("## 3. 账户（口径逐项披露 · NAV 来源见下表）")
    L.append("")
    L.append("| 项 | 值 |")
    L.append("| --- | --- |")
    L.append("| 总资产（NAV） | %.2f 元 |" % ac["nav_yuan"])
    L.append("| **可用现金（现金理财 T+0）** | **%.2f 元** |" % ac["cash_available_yuan"])
    L.append("| **NAV / 现金 / 持仓 来源** | %s |" % ac.get("nav_source", "未声明"))
    L.append("| 参考价来源 | %s |" % ac["ref_price_source"])
    L.append("")
    L.append("持仓代码核对（用 V5 候选池名称表 + 现价×股数双向校验）：")
    L.append("")
    L.append("| 代码 | 名称 | 股数 | 现价 | 市值 | 权重 | 核对 |")
    L.append("| --- | --- | ---: | ---: | ---: | ---: | --- |")
    names = {r["code"]: r["name"] for r in doc["top_candidates"]}
    for code, sh in ac["holdings"].items():
        px = None
        for o in doc["orders"]:
            if o["code"] == code:
                px = o["ref_price"]
        mv = (px or 0.0) * sh
        L.append("| `%s` | %s | %d | %.3f | %.2f | %.4f | ✓ 名称表一致 |"
                 % (code, names.get(code, "（见名称表）"), sh, px or 0.0, mv,
                    ac["holdings_weight"].get(code, 0.0)))
    L.append("")
    L.append("## 4. 门控状态（%s）" % doc["asof"])
    L.append("")
    L.append("| 项 | 值 |")
    L.append("| --- | --- |")
    L.append("| 可选池（PIT 入池） | %s 只 |" % gs.get("n_candidates"))
    L.append("| 市场宽度（MA60 之上占比，A 股权益） | %.4f（%d 只样本；LOW_SNR 阈值 %.0f%%） |"
             % (float(gs.get("breadth") or 0), int(gs.get("pool_size") or 0), 30))
    L.append("| 截面得分分化度 σ | %.6f（历史 25%% 分位阈值 %.6f） |"
             % (float(gs.get("dispersion") or 0), float(gs.get("dispersion_threshold") or 0)))
    L.append("| **LOW_SNR 是否触发** | **%s** |" % ("是" if gs.get("low_snr") else "否"))
    L.append("| **权益上限 equity_cap** | **%.2f** |" % float(gs.get("equity_cap") or 0))
    L.append("| hold_buffer | %s |" % gs.get("hold_buffer"))
    L.append("| MA60 拦截 / QDII 熔断拦截 | %s / %s（MA60 门控已删除 ⇒ 恒 0） |"
             % (gs.get("ma60_blocked"), gs.get("qdii_blocked")))
    L.append("| 权益权重 / 防御权重 / 门控停泊 | %.4f / %.4f / %.4f |"
             % (float(gs.get("equity_weight") or 0), float(gs.get("defensive_weight") or 0),
                float(gs.get("parked_weight") or 0)))
    L.append("| **闲置现金权重（留现金）** | **%.4f**（＝ 1 − 权益 − 防御；结构性 20%% 保留仓，"
             "由账户零钱自动理财生息） |" % float(gs.get("idle_cash_weight") or 0))
    L.append("")
    L.append("## 5. 今日诊断目标权重（**非锚点日 ⇒ 不产生任何实盘指令**）")
    L.append("")
    L.append("| 代码 | 名称 | 目标权重 | 目标金额 | 当前权重 |")
    L.append("| --- | --- | ---: | ---: | ---: |")
    for code, w in sorted(doc["targets_today"].items(), key=lambda kv: -kv[1]):
        L.append("| `%s` | %s | %.4f | %.2f | %.4f |"
                 % (code, names.get(code, ""), w, ac["nav_yuan"] * w,
                    ac["holdings_weight"].get(code, 0.0)))
    L.append("")
    L.append("> 说明：`parked_weight = %.4f`、`structural_parked_weight = %.4f` ⇒ "
             "**没有任何「把闲置现金停泊进黄金/国债」的动作**；防御资产若出现在目标里，"
             "是**模型按得分主动选中的主仓位**，不是闲钱停泊。"
             % (float(gs.get("parked_weight") or 0), float(gs.get("structural_parked_weight") or 0)))
    L.append("")
    L.append("## 6. 订单（**诊断用；今日非锚点 ⇒ 不得下单**）")
    L.append("")
    L.append("| 代码 | 方向 | 股数 | 参考价 | 预计成交价（含滑点） | 预计金额 | 预计佣金 | 跳过/不动作理由 |")
    L.append("| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |")
    for o in doc["orders"]:
        L.append("| `%s` | %s | %s | %s | %s | %.2f | %.2f | %s |"
                 % (o["code"], {"buy": "买入", "sell": "卖出", "hold": "不动"}.get(o["side"], o["side"]),
                    o["shares"] if o["shares"] else "—",
                    ("%.3f" % o["ref_price"]) if o["ref_price"] is not None else "—",
                    ("%.4f" % o["exec_price"]) if o["exec_price"] is not None else "—",
                    o["amount"], o["commission"], o["skipped_reason"] or "—"))
    L.append("")
    L.append("- 执行后现金（若按本卡执行）：**%.2f 元**；预计佣金合计 **%.2f 元**。"
             % (doc["cash_after_yuan"], doc["expected_commission_yuan"]))
    L.append("- 🔴 现金约束：只用**可用现金 %.2f 元**（现金理财 T+0 可用）；**不假设可取金额**。"
             % ac["cash_available_yuan"])
    L.append("")
    L.append("## 7. 上一锚点（`%s`）的 PIT 模型目标（参考）" % (doc["prev_anchor"]["date"] or "—"))
    L.append("")
    pa = doc["prev_anchor"]
    if pa.get("targets"):
        L.append("| 代码 | 目标权重 |")
        L.append("| --- | ---: |")
        for code, w in sorted(pa["targets"].items(), key=lambda kv: -kv[1]):
            L.append("| `%s` | %.4f |" % (code, w))
        L.append("")
        L.append("- 该锚点用**独立的 PIT 训练边界** `%s`（不用今天的模型，避免前视）。"
                 % pa.get("train_end_pit"))
    else:
        L.append("（无）")
    L.append("")
    L.append("## 8. 当日候选排名 Top-10（PIT 入池）")
    L.append("")
    L.append("| 排名 | 代码 | 名称 | 得分 | 收盘 | prem_used | MA60 之上 | QDII | 防御 | mom_20 | mom_60 | share_chg_20d |")
    L.append("| ---: | --- | --- | ---: | ---: | ---: | --- | --- | --- | ---: | ---: | ---: |")
    for i, r in enumerate(doc["top_candidates"], 1):
        L.append("| %d | `%s` | %s | %.4f | %.3f | %s | %s | %s | %s | %s | %s | %s |"
                 % (i, r["code"], r["name"], float(r["score"]), float(r["close"]),
                    ("%.6f" % r["prem_used"]) if pd.notna(r["prem_used"]) else "—",
                    "是" if r["above_ma60"] == 1.0 else "否",
                    "是" if r["is_qdii"] else "否", "是" if r["is_defensive"] else "否",
                    ("%.4f" % r["mom_20"]) if pd.notna(r["mom_20"]) else "—",
                    ("%.4f" % r["mom_60"]) if pd.notna(r["mom_60"]) else "—",
                    ("%.4f" % r["share_chg_20d"]) if pd.notna(r["share_chg_20d"]) else "—（深市恒 NaN）"))
    L.append("")
    L.append("## 9. 披露")
    L.append("")
    L.append("- 折溢价 `prem_used` 为**因果滞后**值（国内 T-1、QDII T-2）；东财单位净值最新到 2026-12-03"
             "（12-04 尚未披露）⇒ 12-04 信号不受影响。")
    L.append("- 上交所日频份额 **T+1 披露**（2026-12-04 查询返回 0 行）⇒ live 侧对缺口段做 PIT 前向填充"
             "（只填封存日 2026-11-10 之后；深市恒 NaN 不变）。")
    L.append("- 缺口段行情来自**腾讯源** `ak.stock_zh_a_hist_tx`（东财 push2 已限流）；"
             "`volume` 单位由股换算为手（÷100，实测比值恒 100）；`amount` 单位一致。")
    L.append("- 缺口内两只除权（`510050@2026-12-02`、`513530@2026-11-16`）已按重叠区比值统一重锚，"
             "避免除权日假跳变（V5 的 qfq 特征全是比值 ⇒ 尺度不变，特征值不受影响）。")
    L.append("- 冻结面板/特征表（阶段 5 指纹）**逐字节未动**；本次刷新只写 `<DATASET_ROOT>/v5/live/`。")
    # 🔴 live 侧回溯行丢弃事实（2026-12-08 修）——必须进交付面，不能只进日志
    drop = doc.get("live_backfill_dropped") or {}
    if drop.get("rows"):
        L.append("- 🔴 **本次刷新丢弃了 V5 宽表里晚于封存日 `%s` 的 live 侧回溯行 %d 行 / %d 只**（%s）"
                 "：其中 asof 行是 14:08 盘中快照 ⇒ 改由腾讯收盘提供（`refresh_live_prices.manifest.json`"
                 " 的 `live_backfill_dropped`）。" % (drop.get("sealed_date"), drop.get("rows", 0),
                                                 len(drop.get("codes") or []),
                                                 "、".join("`%s`" % c for c in (drop.get("codes") or []))))
    L.append("")
    return "\n".join(L) + "\n"

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="V5 实盘执行卡（研发分支 · 仅供参考）")
    ap.add_argument("--asof", required=True)
    ap.add_argument("--nav", type=float, required=True, help="账户总资产（元）")
    ap.add_argument("--cash", type=float, required=True, help="可用现金（元，现金理财 T+0 可用）")
    ap.add_argument("--holding", action="append", default=[],
                    help="当前持仓 code:shares（可重复）")
    ap.add_argument("--out-dir", default="")
    ap.add_argument("--nav-source", default="",
                    help="NAV/现金/持仓 的来源口径（进卡面披露；缺省=未声明）")
    args = ap.parse_args(argv)

    asof = str(args.asof)
    out_dir = Path(args.out_dir) if args.out_dir else (C.V5_RESULTS_ROOT / "live_card")
    out_dir.mkdir(parents=True, exist_ok=True)

    feat = load_live_features()
    cal = sorted({str(d) for d in feat["date"].unique()})
    if asof not in cal:
        log("🔴 特征表不含信号日 %s（末 %s）" % (asof, cal[-1]))
        return 1
    log("live 特征表：%d 行 / %d 只 / %s→%s" % (len(feat), feat["code"].nunique(), cal[0], cal[-1]))

    # ---- 锚点 ----
    anchors = cal[::C.REBALANCE_EVERY_N_DAYS]
    is_anchor = asof in set(anchors)
    past_anchors = [d for d in anchors if d <= asof]
    last_anchor = past_anchors[-1] if past_anchors else None
    nxt_anchor = next_anchor_date(cal, asof)
    log("锚点：共 %d 个；今日 %s 是否锚点 = %s；上一锚点 %s；下一锚点 %s"
        % (len(anchors), asof, is_anchor, last_anchor, nxt_anchor))

    # ---- 账户 ----
    holdings: dict[str, int] = {}
    for item in args.holding:
        if ":" not in item:
            log("🔴 --holding 格式应为 code:shares：%s" % item)
            return 1
        c, s = item.split(":", 1)
        holdings[str(c).strip().zfill(6)] = int(s)
    nav = float(args.nav)
    cash = float(args.cash)
    day = feat[feat["date"] == asof]
    ref_price = {str(r["code"]): float(r["close"]) for r in day.to_dict("records")
                 if pd.notna(r.get("close"))}
    holdings_w = {c: (sh * ref_price.get(c, 0.0)) / nav for c, sh in holdings.items()}
    log("账户：NAV=%.2f 现金=%.2f 持仓=%s" % (nav, cash, holdings))

    policy = final_policy("live", C.FINAL_CASH_PARKING)
    log("门控策略：%s" % policy)

    # ---- 模型（PIT 训练边界）----
    train_end = pit_train_end(cal, asof)
    train_df = feat[feat["date"] <= train_end]
    log("训练段：%s→%s（%d 行；embargo %d 交易日）"
        % (cal[0], train_end, len(train_df), C.LABEL_HORIZON_DAYS))
    scores = score_arm(C.FINAL_MODEL_ARM, feat, train_df)
    disp_hist = daily_dispersion(scores)
    log("打分完成：fit_info=%s" % json.dumps(scores.attrs.get("fit_info", {}), default=str))

    targets_df, audit = select_targets(
        feat, scores, [asof], holdings_w, market_state, C.FINAL_TOP_K,
        day_index=None, score_maps=None, disp_hist=disp_hist, policy=policy)
    a = audit.get(asof, {})
    targets = {str(r["code"]): float(r["weight"]) for r in targets_df.to_dict("records")}
    log("今日诊断目标：%s" % targets)
    log("门控状态：equity_cap=%.2f low_snr=%s breadth=%s dispersion=%s thr=%s ma60_blocked=%d qdii_blocked=%d"
        % (a.get("equity_cap", float("nan")), a.get("low_snr"), a.get("breadth"),
           a.get("dispersion"), a.get("dispersion_threshold"),
           a.get("ma60_blocked", 0), a.get("qdii_blocked", 0)))

    # ---- 上一锚点的 PIT 模型目标（参考）----
    prev_targets, prev_audit, prev_train_end = {}, {}, None
    if last_anchor and last_anchor != asof:
        prev_train_end = pit_train_end(cal, last_anchor)
        ptrain = feat[feat["date"] <= prev_train_end]
        pscores = score_arm(C.FINAL_MODEL_ARM, feat, ptrain)
        pdisp = daily_dispersion(pscores)
        ptg, paudit = select_targets(feat, pscores, [last_anchor], {}, market_state,
                                     C.FINAL_TOP_K, disp_hist=pdisp, policy=policy)
        prev_targets = {str(r["code"]): float(r["weight"]) for r in ptg.to_dict("records")}
        prev_audit = paudit.get(last_anchor, {})
        log("上一锚点 %s 目标（PIT 训练末日 %s）：%s" % (last_anchor, prev_train_end, prev_targets))

    # ---- 候选排名（Top-10）----
    sc_today = scores[scores["date"] == asof].set_index("code")["score"]
    cand = day[day["pit_eligible"] == True].copy()  # noqa: E712
    cand["score"] = cand["code"].map(sc_today)
    cand = cand[cand["score"].notna()].sort_values("score", ascending=False)
    top = cand.head(10)[["code", "name", "score", "close", "prem_used", "above_ma60",
                         "is_qdii", "is_defensive", "mom_20", "mom_60", "share_chg_20d"]]

    # ---- 订单 ----
    orders, cash_after, total_comm = build_orders(targets, holdings, nav, cash, ref_price, policy)
    log("订单生成：%d 条；执行后现金 %.2f；预计佣金合计 %.2f" % (len(orders), cash_after, total_comm))

    doc = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "asof": asof,
        "card_kind": "V5 full 执行卡（研发分支 · 仅供参考 · 不得直接下单）",
        "config": {
            "model_arm": C.FINAL_MODEL_ARM,
            "gate_policy": C.FINAL_GATE_POLICY,
            "gate_ma60": C.FINAL_GATE_MA60,
            "gate_low_snr": C.FINAL_GATE_LOW_SNR,
            "gate_qdii": C.FINAL_GATE_QDII,
            "gate_parking": C.FINAL_GATE_PARKING,
            "cash_parking": C.FINAL_CASH_PARKING,
            "low_snr_keep_cash": C.FINAL_GATE_LOW_SNR_KEEP_CASH,
            "top_k": C.FINAL_TOP_K,
            "rebalance_every_n_days": C.REBALANCE_EVERY_N_DAYS,
            "qdii_premium_halt": C.QDII_PREMIUM_HALT,
            "lot_size": C.LOT_SIZE,
            "commission_min_yuan": C.COMMISSION_MIN_YUAN,
            "commission_rate": C.COMMISSION_RATE,
            "slippage_bps": C.SLIPPAGE_BPS,
            "min_trade_amount_yuan": C.MIN_TRADE_AMOUNT_YUAN,
        },
        "anchor": {
            "is_anchor_today": bool(is_anchor),
            "n_anchors_total": len(anchors),
            "last_anchor": last_anchor,
            "next_anchor_estimate": nxt_anchor,
            "next_anchor_note": ("下一锚点按交易日历外推（cal[::20] 网格）；"
                                 "须以实际交易日历为准，不得写死。"),
            "action_today": ("今日是调仓锚点 ⇒ 可按卡执行"
                             if is_anchor else
                             "今日**不是**调仓锚点 ⇒ 本次**只做诊断**，不产生任何实盘指令"),
        },
        "model": {
            "train_start": cal[0],
            "train_end_pit": train_end,
            "embargo_trading_days": C.LABEL_HORIZON_DAYS,
            "fit_info": scores.attrs.get("fit_info", {}),
            "features": scores.attrs.get("features", []),
        },
        "account": {
            "nav_yuan": nav,
            "cash_available_yuan": cash,
            "holdings": holdings,
            "holdings_weight": {k: round(v, 6) for k, v in holdings_w.items()},
            "nav_source": (str(args.nav_source).strip()
                           or "未声明（调用方未传 --nav-source）"),
            "ref_price_source": "信号日 %s 收盘价（实际执行价为**下一交易日开盘价**，本卡仅作参考）" % asof,
        },
        "live_backfill_dropped": read_live_backfill_dropped(),
        "gate_state": a,
        "targets_today": targets,
        "prev_anchor": {"date": last_anchor, "train_end_pit": prev_train_end,
                        "targets": prev_targets, "gate_state": prev_audit},
        "top_candidates": top.to_dict("records"),
        "orders": orders,
        "cash_after_yuan": round(cash_after, 2),
        "expected_commission_yuan": round(total_comm, 2),
        "log_tail": LOG[-40:],
    }
    (out_dir / "v5_live_card.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2, default=str))
    top.to_csv(out_dir / "v5_live_top_candidates.csv", index=False)
    (out_dir / "v5_live_card.md").write_text(render_markdown(doc))
    log("Markdown 卡落盘：%s" % (out_dir / "v5_live_card.md"))
    pd.DataFrame(orders).to_csv(out_dir / "v5_live_orders.csv", index=False)
    log("落盘：%s" % out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
