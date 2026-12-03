#!/usr/bin/env python3
"""快照**派生件**「就地确定性重生成」工具（2026-11-11 实证后定型）。

为什么只重生成派生层（**不是**整链重跑）
--------------------------------------
整链重跑（`daily/main.py` 重跑分析层）**不可字节复现**：5 日 EWMA 平滑的
历史依赖会随「快照目录数」变化 ⇒ 同一份 stock_scores.csv 也可能排出不同的
``recommendation_sha1`` / ``report_content_sha1`` ⇒ 已经交付的 LLM 决策件的
sha1 链（``report_md_sha1`` → ``report_content_sha1`` → ``context_sha1``）
会**断链** ⇒ 闸门必红、交付件不可复现。

⇒ 本工具**只碰派生层**（分析层字节一律不动）：
    1. ``final_rebalance_plan.py``  → 调仓计划（纯函数：report + decision + prices + universe + account）
    2. ``reprice_node_day.py``      → 节点日重算（纯函数：plan + prices + account）
    3. ``build_execution_card``     → 执行卡（纯函数：node + plan + account）
    4. ``daily/report.py``          → 交付面报告（纯函数：上面三件 + 快照事实）
    5. ``daily/snapshot.py``        → manifest 指纹（size + sha1 重算）

🔴 **自验证（fail-closed）**：动手之前先用**旧产物**重渲一遍交付面报告，
   必须与快照里那份**逐字节相等**；不相等 ⇒ 说明「重建的 result 不忠实」
   ⇒ **立即中止，不落任何盘**（宁可不动，也不落一份不可信的交付件）。

🔴 **日历门禁（fail-closed · 2026-12-01 用户拍板 §三 · 铁律）**
   执行日**只认锁死日历**（``agents_rebalance._resolve_execution_date``：
   ``DC.NEXT_SIGNAL_DATE`` ⇒ ``DC.NEXT_EXECUTION_DATE``；**其余一律 None**）
   ⇒ **非信号日没有合法执行日** ⇒ 执行卡**不可下单**；
   静默防守窗口**真实透传**（``calendar_gate.describe_day``）⇒ 窗口内**严禁买入**。
   ⇒ ``order_enabled`` 的判据**与生产同源**：
   ``live_trade AND 有合法执行日 AND 不在静默防守窗口``。
   🔴 旧口径从**节点日重算产物**里取执行日（＝ 节点日 + 1 交易日，**自造**）
      ⇒ 非信号日也能产出 ``order_enabled=True`` 的卡（2026-11-30 事故同类）。

用法
----
    python manu/tools/regen_snapshot_derived.py --snapshot-dir <快照目录> [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parent.parent
_RESEARCH = _REPO / "manu" / "etf_rotation"
_DAILY = _RESEARCH / "daily"
for _p in (str(_DAILY), str(_RESEARCH)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import account_state  # noqa: E402
import daily_config as DC  # noqa: E402
import snapshot as snap_mod  # noqa: E402
import report as report_mod  # noqa: E402
import agents_rebalance as AR  # noqa: E402
#: 🔴 2026-12-01（用户拍板 §三）：**静默防守窗口**的判据（与 `daily/main.py` 生产链同源）
#:    ⇒ 同包（`daily/`）直接 import ⇒ 无循环依赖、无路径问题
#:    ⇒ **失败即 fail-closed**：import 不到 ⇒ 工具起不来（rc ≠ 0）⇒ 不许静默放行。
import calendar_gate as CG  # noqa: E402

#: 交付面报告里「流水线备注」小节标题（解析旧报告以还原 notes）
_NOTES_HEADING = "### 流水线备注"


# --------------------------------------------------------------------- 小工具


def _read_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _read_text(path: Path) -> str:
    return Path(path).read_text(encoding="utf-8")


def _write_json(path: Path, payload: object) -> None:
    Path(path).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )


def _notes_from_report(md_text: str) -> list[str]:
    """从**已落盘的交付面报告**里还原 ``result["notes"]``（渲染是 ``- {note}`` 逐条）。"""
    match = re.search(rf"^{re.escape(_NOTES_HEADING)}\s*$", md_text, re.M)
    if not match:
        return []
    tail = md_text[match.end():]
    tail = re.split(r"^## ", tail, maxsplit=1, flags=re.M)[0]
    out: list[str] = []
    for line in tail.splitlines():
        stripped = line.strip()
        if stripped.startswith("- "):
            out.append(stripped[2:])
    return out


def _generated_at_from_report(md_text: str) -> str | None:
    match = re.search(r"^- 报告生成时间：(.+)$", md_text, re.M)
    return match.group(1).strip() if match else None


# --------------------------------------------------------------- 日历门禁（fail-closed）


def _resolve_calendar_gate(*, asof: str, node: dict | None = None,
                            card: dict | None = None) -> tuple[str | None, bool, str]:
    """🔴 2026-12-01（用户拍板 §三 · 铁律）：**日历门禁**（执行日 + 静默防守窗口）。

    返回 ``(执行日, 静默防守标记, 说明)``。

    🔴 **执行日只认锁死日历**：``agents_rebalance._resolve_execution_date(asof)``
       （``DC.NEXT_SIGNAL_DATE`` ⇒ ``DC.NEXT_EXECUTION_DATE``；**其余一律 None**）
       ⇒ 单一事实源**不在本工具**，本工具只**调用**（不许复制一份实现）。
    🔴 **不许**从**节点日重算产物**（``node["meta"]["execution_date"]`` ＝ 节点日 + 1 交易日）
       或**旧执行卡**里取执行日 —— 那是**自造**的日期 ⇒ 非信号日也能凭空造出一张
       执行卡 ⇒ 与 2026-11-30 实盘批次**同类事故**。
    🔴 **静默防守窗口必须真实透传**（不许默认 False）⇒ 窗口内严禁任何买入指令。
    🔴 **失败即 fail-closed**：判据读不到（``agents_rebalance`` / ``calendar_gate``
       import 不到、日历判不了）⇒ **抛异常中止**（**不许**静默放行 ——
       静默放行 = 没有执行日也照样产出一张可下单的卡）。
    """
    try:
        exec_date = AR._resolve_execution_date(asof)
    except Exception as exc:  # pragma: no cover - 判据读不到 ⇒ 中止
        raise RuntimeError(
            "🔴 日历门禁 fail-closed：执行日解析失败"
            f"（{type(exc).__name__}: {exc}）⇒ **中止重生成**"
            "（不许在没有合法执行日的情况下产出执行卡）") from exc
    try:
        silent_defense = bool(CG.describe_day(str(asof))["is_silent_defense"])
    except Exception as exc:  # pragma: no cover - 判据读不到 ⇒ 中止
        raise RuntimeError(
            "🔴 日历门禁 fail-closed：静默防守窗口判定失败"
            f"（{type(exc).__name__}: {exc}）⇒ **中止重生成**"
            "（窗口内严禁任何买入指令 ⇒ 不许猜）") from exc
    #: 🔴 节点产物**自带的**执行日：只作**对照披露**，**不作判据**。
    node_exec = ((node or {}).get("meta") or {}).get("execution_date")
    old_card_exec = (card or {}).get("execution_date")
    note = (f"🔴 日历门禁：asof={asof}｜执行日（只认锁死日历）= {exec_date or '（无 ⇒ 不是锁死信号日）'}"
            f"｜静默防守窗口={silent_defense}"
            f"｜节点产物自带执行日={node_exec or '（无）'}"
            f"｜旧卡执行日={old_card_exec or '（无）'}"
            "（后两者**只作对照**，**不作判据**）")
    return exec_date, silent_defense, note


def _build_execution_card(*, asof: str, node: dict, plan: dict, account: dict,
                          old_card: dict | None, live_trade: bool) -> tuple[dict, str]:
    """🔴 步骤 3（执行卡）的**唯一实现** ⇒ ``main()`` 与守卫测试**共用同一份代码**。

    🔴 为什么要独立成函数：守卫测试必须咬**真代码**（不许在测试里另抄一份
       「看起来一样」的逻辑 ⇒ 抄的那份和生产分叉了也照样绿）。
    ⇒ ``order_enabled`` 的判据**与生产同源**（``agents_rebalance.build_execution_card``）：
       ``live_trade AND 有合法执行日 AND 不在静默防守窗口``。

    返回 ``(执行卡, 门禁说明)``。
    """
    exec_date, silent_defense, note = _resolve_calendar_gate(
        asof=asof, node=node, card=old_card)
    #: 🔴 2026-12-03：单只标的**金额上限**必须按**快照自带的账户口径**缩放。
    #:    生产链不传 ``max_amount`` ⇒ 落 ``DC.MAX_POSITION_AMOUNT``（＝ 0.20 × **现役**总资产，
    #:    import 时求值）⇒ 历史快照被重渲时会套用**今天**的账户口径 ⇒ 卡内约束漂移
    #:    （实测 6,070.14 → 6,062.05，差 8.09 元 ⇒ 卡 md5 变 ⇒ 交付件不可复现）。
    #:    ⇒ 这里按**同一条规则**（`MAX_SINGLE_WEIGHT` × 快照总资产）重算，口径与生产同源。
    max_amt = round(float(DC.MAX_SINGLE_WEIGHT) * float(account["total_assets"]), 2)
    card = AR.build_execution_card(
        actions=node.get("actions") or [],
        account=account,
        asof=asof,
        execution_date=exec_date,
        node_json=node,
        plan_json=plan,
        max_amount=max_amt,
        live_trade=bool(live_trade),
        node_reprice_ok=True,
        node_reprice_error="",
        silent_defense=silent_defense,
    )
    return card, note


# --------------------------------------------------------------- result 重建


def _resolve_analysis(snap_dir: Path, asof: str) -> dict:
    """**打分日 / 栅格末日 / 数据集末日** ⇒ 复用流水线自己的判定函数（不另造口径）。

    🔴 为什么不从报告 JSON 里猜：这三个值来自**qlib 打分栅格 + 数据集覆盖末日**
       （报告 JSON 里没有权威字段）⇒ 必须走 ``_resolve_analysis_asof``。
       读不到 ⇒ 回落报告里的 ``stock_scores.date``（只影响一行披露，不影响任何数字）。
    """
    try:
        analysis = AR._resolve_analysis_asof(
            signal_date=asof, scores_path=snap_dir / "stock_scores.csv")
    except Exception as exc:  # pragma: no cover - 环境缺 qlib 日历时才走
        print(f"⚠️ 打分栅格读不到（{type(exc).__name__}: {exc}）⇒ 回落报告内的分数日期")
        return {"analysis_asof": asof, "scores_max_date": None,
                "grid_last": None, "dataset_max_date": None}
    return analysis


def _build_result(*, snap_dir: Path, manifest: dict, plan: dict, node: dict,
                  card: dict, report_json: dict, report_md: str,
                  generated_at: str | None, analysis: dict) -> dict:
    """按 ``agents_rebalance.run_pipeline`` 的返回契约重建 ``result`` dict。

    🔴 字段来源全部是**快照内已有件**（不重新计算、不编数字）。
    """
    meta = report_json.get("meta") or {}
    scores = report_json.get("stock_scores") or {}
    asof = str(manifest.get("asof") or meta.get("asof") or "")
    notes = _notes_from_report(report_md)
    result = {
        "live_trade": bool(manifest.get("live_trade", False)),
        "asof": asof,
        "execution_date": card.get("execution_date"),
        "run_dir": str(snap_dir),
        "snapshot": {
            "root": str(manifest.get("snapshot_root") or snap_dir.parent),
            "path": str(snap_dir),
            "run_id": str(manifest.get("run_id") or snap_dir.name),
        },
        "report_json": str(snap_dir / "etf_analysis_report.json"),
        "plan_json": str(snap_dir / "final_rebalance_plan.json"),
        "node_json": str(snap_dir / f"node_reprice_{asof.replace('-', '')}.json"),
        "card_json": str(snap_dir / f"execution_card_{asof.replace('-', '')}.json"),
        "card": card,
        "decision_json": str(snap_dir / "tradingagents_decision.json"),
        "decision_md": str(snap_dir / "tradingagents_decision.md"),
        "scores_path": str(snap_dir / "stock_scores.csv"),
        "prices_path": str(snap_dir / f"etf_prices_effective_{asof.replace('-', '')}.csv"),
        "email_kind": "rebalance_card",
        "notes": notes,
        "holding_discipline": None,
        "analysis_asof": analysis.get("analysis_asof") or asof,
        "scores_max_date": analysis.get("scores_max_date") or scores.get("date"),
        "score_grid_last": analysis.get("grid_last"),
        "qlib_dataset_max_date": analysis.get("dataset_max_date"),
        "llm_decision_status": "ok",
        "execution_lag_days": int(DC.EXECUTION_LAG_DAYS),
        "node_reprice_ok": True,
        "node_reprice_error": "",
        "generated_at": generated_at or "",
        "preflight_only": False,
        "score_smoothing": report_json.get("score_smoothing") or {},
        "ta_screening": plan.get("ta_screening") or {},
        "skipped_switches": [],
    }
    return result


def _render(result: dict, *, account: dict, asof: str) -> str:
    return report_mod.render_report(result, account=account, asof=asof,
                                    live_trade=bool(result.get("live_trade")))


def _load_account(snap_dir: Path) -> dict:
    """账户口径**必须取自快照自身**（`account_context.json`），不许用现役 `account_state`。

    🔴 2026-12-03 实测事故（口径漂移 ⇒ 卡被重渲成超限卡）：
    重渲工具直接取现役模块 ⇒ 12-01 的卡被按 **12-02 收盘的双持仓账户**重渲 ⇒
    卡内 `post_trade.equity_amount` 从 **10,535.60（34.71%，合规）**漂到
    **15,747.80（51.96%，超 35% 上限）**，而**决策一腿没变** ⇒ 交付件不可复现。
    ⇒ 现役模块只作**兜底**（老快照没有 `account_context.json` 时才用）。
    """
    ctx_path = snap_dir / "account_context.json"
    if not ctx_path.is_file():
        return account_state.account_summary()
    ctx = _read_json(ctx_path)
    positions = [dict(p) for p in ctx.get("positions", [])]
    total_assets = float(ctx["total_assets"])
    market_value = float(ctx["market_value"])
    cash = float(ctx["cash"])
    total_cost = sum(float(p.get("cost") or 0.0) for p in positions)
    total_pnl = sum(float(p.get("pnl") or 0.0) for p in positions)
    return {
        "snapshot_date": ctx.get("snapshot_date"),
        "total_assets": total_assets,
        "cash": cash,
        "market_value": market_value,
        "cash_weight": cash / total_assets if total_assets else float("nan"),
        "market_value_weight": market_value / total_assets if total_assets else float("nan"),
        "n_positions": len(positions),
        "total_cost": total_cost,
        "total_pnl": total_pnl,
        "total_pnl_pct": total_pnl / total_cost if total_cost else float("nan"),
        "positions": positions,
        "cleared_positions": [dict(p) for p in ctx.get("cleared_positions", [])],
        "discrepancy_note": ctx.get("discrepancy_note", ""),
    }


# --------------------------------------------------------------------- 主流程


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="快照派生件就地确定性重生成")
    parser.add_argument("--snapshot-dir", required=True, help="快照目录（绝对路径）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只做自验证（用旧产物重渲报告并与盘上那份逐字节比对）")
    parser.add_argument("--accept-render-change", action="store_true",
                        help=("🔴 显式承认「**渲染层代码有意变更**」：自验证逐字节不等时"
                              "**不再中止**（仍打印差异摘要）⇒ 允许落盘。"
                              "只许在**确实改了渲染层**（如 daily/report.py）时使用；"
                              "误用会把「重建不忠实」的真事故放过去 ⇒ 用完必须"
                              "**不带该开关再跑一次**（此时自验证必须通过）。"))
    args = parser.parse_args(argv)

    snap_dir = Path(args.snapshot_dir).resolve()
    if not snap_dir.is_dir():
        print(f"❌ 快照目录不存在：{snap_dir}", file=sys.stderr)
        return 2

    manifest_path = snap_dir / snap_mod.MANIFEST_NAME
    manifest = _read_json(manifest_path)
    asof = str(manifest.get("asof") or "")
    stamp = asof.replace("-", "")
    report_json = _read_json(snap_dir / "etf_analysis_report.json")
    report_md_path = snap_dir / f"report_{stamp}.md"
    report_md = _read_text(report_md_path) if report_md_path.is_file() else ""
    plan = _read_json(snap_dir / "final_rebalance_plan.json")
    node = _read_json(snap_dir / f"node_reprice_{stamp}.json")
    card = _read_json(snap_dir / f"execution_card_{stamp}.json")
    account = _load_account(snap_dir)
    #: 🔴 2026-12-03：实盘标记（快照身份）⇒ 决定「券商实测费率」是否披露。
    live_trade = bool(manifest.get("live_trade", False))

    # ---- 步骤 0：自验证（用旧产物重渲 ⇒ 必须与盘上那份逐字节相等）---------
    analysis = _resolve_analysis(snap_dir, asof)
    old_result = _build_result(
        snap_dir=snap_dir, manifest=manifest, plan=plan, node=node, card=card,
        report_json=report_json, report_md=report_md,
        generated_at=_generated_at_from_report(report_md), analysis=analysis,
    )
    rebuilt = _render(old_result, account=account, asof=asof)
    if rebuilt != report_md:
        if not args.accept_render_change:
            print("❌ **自验证失败**：用旧产物重渲的交付面报告与盘上那份**不一致**"
                  " ⇒ 重建的 result 不忠实 ⇒ 中止（不落任何盘）。\n"
                  "   （若确系**渲染层代码有意变更**，请显式加 --accept-render-change "
                  "重跑，并在事后**不带该开关再跑一次**验证。）", file=sys.stderr)
            _diff_head(report_md, rebuilt)
            return 1
        print("⚠️  自验证逐字节不等，但已显式承认「渲染层代码有意变更」"
              "（--accept-render-change）⇒ **继续落盘**；差异摘要如下：")
        _diff_head(report_md, rebuilt)
    else:
        print(f"✅ 自验证通过：用旧产物重渲的交付面报告与盘上那份**逐字节相等**"
              f"（{len(report_md)} 字符）")

    if args.dry_run:
        print("🧪 --dry-run：自验证已过，未落任何盘。")
        return 0

    # ---- 步骤 1：调仓计划（纯函数）-----------------------------------------
    prices = snap_dir / f"etf_prices_effective_{stamp}.csv"
    universe = Path(DC.ETF_UNIVERSE_CSV)
    account_csv = snap_dir / "account_snapshot.csv"
    plan_cmd = [
        DC.QL_PY, str(_RESEARCH / "final_rebalance_plan.py"),
        "--report", str(snap_dir / "etf_analysis_report.json"),
        "--decision", str(snap_dir / "tradingagents_decision.md"),
        "--prices", str(prices),
        "--universe", str(universe),
        "--account", str(account_csv),
        "--out-dir", str(snap_dir),
    ]
    print("▶ 1/4 final_rebalance_plan.py …")
    _run(plan_cmd)

    # ---- 步骤 2：节点日重算（纯函数）---------------------------------------
    node_cmd = [
        DC.QL_PY, str(_RESEARCH / "reprice_node_day.py"),
        "--node-date", asof,
        "--plan", str(snap_dir / "final_rebalance_plan.json"),
        "--prices", str(prices),
        "--account", str(account_csv),
        # 🔴 2026-12-03：现金/总资产**取自快照自带账户口径**，不许用现役 `DC.*`
        # （否则历史快照会被按今天的账户口径重渲 ⇒ 卡内权益漂移 ⇒ 交付件不可复现）
        "--cash", f"{account['cash']}",
        "--total-assets", f"{account['total_assets']}",
        "--total-assets-basis", "plan",
        "--out-dir", str(snap_dir),
    ]
    #: 🔴 2026-12-03：**实盘态**必须把**券商实测费率**传进节点重算（与生产链同源）。
    #:    生产链 `agents_rebalance`（实盘分支）会追加 ``--live-commission-rate/--live-min-commission``
    #:    ⇒ 卡上才有「实盘下单口径（券商实测）」披露；工具漏传 ⇒ 重渲的卡**丢这条披露**
    #:    （实测：权威卡 warnings[6] 有、工具重渲卡没有）⇒ 费率口径又退回回测冻结参数。
    if live_trade:
        node_cmd += [
            "--live-commission-rate", f"{DC.COMMISSION_RATE}",
            "--live-min-commission", f"{DC.MIN_COMMISSION}",
        ]
    print("▶ 2/4 reprice_node_day.py …")
    _run(node_cmd)

    # ---- 步骤 3：执行卡 -----------------------------------------------------
    print("▶ 3/4 执行卡（build_execution_card）…")
    plan = _read_json(snap_dir / "final_rebalance_plan.json")
    node = _read_json(snap_dir / f"node_reprice_{stamp}.json")
    #: 🔴 2026-12-01（用户拍板 §三 · 铁律）：**执行日只认锁死日历**；**静默防守真实透传**。
    #:    ⇒ ``order_enabled`` 的判据**与生产同源**（``agents_rebalance.build_execution_card``）：
    #:       ``live_trade AND 有合法执行日 AND 不在静默防守窗口``。
    #:    🔴 旧口径（事故同款）：``exec_date = node.meta.execution_date or card.execution_date``
    #:       ⇒ 节点日重算**自造**执行日（节点日 + 1 交易日）⇒ **非信号日也能产出
    #:       ``order_enabled=True`` 的卡**（2026-11-30 实盘批次事故同类）。
    new_card, gate_note = _build_execution_card(
        asof=asof, node=node, plan=plan, account=account, old_card=card,
        live_trade=live_trade,
    )
    print(gate_note)
    card_path = AR.persist_execution_card(new_card, snap_dir, asof)
    card = _read_json(card_path)

    # ---- 步骤 4：交付面报告 + manifest 指纹 --------------------------------
    print("▶ 4/4 交付面报告 + manifest 指纹 …")
    new_result = _build_result(
        snap_dir=snap_dir, manifest=manifest, plan=plan, node=node, card=card,
        report_json=report_json, report_md=report_md,
        generated_at=_generated_at_from_report(report_md), analysis=analysis,
    )
    markdown = _render(new_result, account=account, asof=asof)
    report_md_path.write_text(markdown, encoding="utf-8")

    #: 🔴 2026-11-23：读回**原** `created_at`（快照身份）⇒ 重生成不改写创建时刻
    _created_at: datetime | None = None
    _raw_created = str(manifest.get("created_at") or "")
    if _raw_created:
        try:
            _created_at = datetime.fromisoformat(_raw_created)
        except ValueError:
            _created_at = None
    #: 🔴 2026-12-03：manifest **必须落进「目标目录」自己**。
    #:    旧写法 `Snapshot(snap_dir.parent, run_id=manifest["run_id"])` ⇒ path = 根/原 run_id
    #:    ⇒ **写进了基线目录**（`20261202_085904`）⇒ 重渲一个复制目录会**篡改基线 run 的 manifest**
    #:    （实测：基线 finalized_at 被改成 12-03 09:43:28 ⇒ 发布同步闸门误把基线当「最新交付」
    #:    ⇒ 交付面与快照真值判红）。⇒ 这里用**目标目录名**当 run_id ⇒ path == 目标目录 ✔
    #:    （manifest 的 artifacts/snapshot_path 也随之描述自己 ⇒ 自洽）。
    snap = snap_mod.Snapshot(snap_dir.parent, asof=asof,
                             run_id=snap_dir.name,
                             live_trade=bool(manifest.get("live_trade", False)),
                             #: 🔴 2026-11-23：**派生层重生成不得改写快照的「创建时刻」**
                             #:    （`created_at` 是快照**身份**的一部分 ⇒ 重生成只该刷新
                             #:    `finalized_at` ⇒ 否则一份 11-20 的快照会被标成 11-23 创建）
                             created_at=_created_at)
    snap._stages = list(manifest.get("stages") or [])
    snap._skipped = list(manifest.get("skipped") or [])
    snap._notes = list(manifest.get("notes") or [])
    snap.finalize()

    # ---- 摘要 --------------------------------------------------------------
    print("\n===== 重生成摘要 =====")
    print(f"快照目录：{snap_dir}")
    print(f"ta_screening.rejected = {plan.get('ta_screening', {}).get('rejected')}")
    for act in plan.get("actions") or []:
        print(f"  · {act.get('code')} {act.get('name')} | 方向={act.get('direction')}"
              f" | 目标={act.get('target_pct')}% | 动作={act.get('action')}")
    cash = (plan.get("cash_flow") or {})
    print(f"现金预留比例 = {cash.get('cash_reserve_ratio')}")
    print(f"执行卡订单数 = {len(card.get('orders') or [])}｜挂单禁用 = {card.get('disabled')}"
          f"｜**可下单 order_enabled = {card.get('order_enabled')}**"
          f"｜执行日 = {card.get('execution_date') or '（无合法执行日）'}")
    print("✅ 派生层重生成完成（分析层字节未动）")
    return 0


def _run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        print(proc.stdout[-4000:], file=sys.stderr)
        print(proc.stderr[-4000:], file=sys.stderr)
        raise SystemExit(f"❌ 子命令失败（rc={proc.returncode}）：{' '.join(cmd)}")
    tail = (proc.stdout or "").strip().splitlines()[-3:]
    for line in tail:
        print(f"    {line}")


def _diff_head(old: str, new: str) -> None:
    old_lines = old.splitlines()
    new_lines = new.splitlines()
    print("--- 首个差异位置 ---", file=sys.stderr)
    for i in range(max(len(old_lines), len(new_lines))):
        a = old_lines[i] if i < len(old_lines) else "<缺行>"
        b = new_lines[i] if i < len(new_lines) else "<缺行>"
        if a != b:
            print(f"  行 {i + 1}", file=sys.stderr)
            print(f"    盘上：{a[:220]}", file=sys.stderr)
            print(f"    重渲：{b[:220]}", file=sys.stderr)
            break


if __name__ == "__main__":
    raise SystemExit(main())
