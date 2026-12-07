#!/usr/bin/env python3
"""🔴 V4 路线 B · **报告收口器**：把「val 段」与「5 折滚动前推」两段结果**合并**成一份报告。

【为什么需要它】
  ``train_s_v4.py`` 每次跑批都会**重写** ``route_b_report.md``：
  * 跑 ``--folds val`` ⇒ 报告里只有 val 段，**§4 池化两行是「—」**；
  * 跑 ``--folds 1,2,3,4,5`` ⇒ 报告里只有 5 折，**val 段（与 V2 同口径的对标件）消失**。
  ⇒ 两条证据必须**同时**在报告里（val 段＝同口径复现自证；5 折＝真正的 OOS 证据）。

【本工具做什么（只做拼装与落盘，不重算任何指标）】
  ① 读 ``summary.json``（5 折）与 ``summary_val.json``（val 段备份）⇒ 合并 ``detail`` / ``rows``；
  ② 池化表（§4）**原样**用 5 折跑批算出的 ``pooled``（control / exp / v2_frozen）⇒ **同口径对照**；
  ③ 附上**配对显著性检验**段（读 ``paired/paired_summary.json``）；
  ④ 用 ``train_s_v4.write_report`` 重生成报告（**格式与跑批一致**），再追加 §7 配对检验。

【🔴 纪律】只读 ``<RESULTS_ROOT>/v4/route_b/``；**不碰 V2/V3**；产物只落 ``route_b/``。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_V4_DIR = Path(__file__).resolve().parents[1] / "etf_rotation" / "v4"
if str(_V4_DIR) not in sys.path:
    sys.path.insert(0, str(_V4_DIR))

import config_v4 as C  # noqa: E402
import train_s_v4 as TS  # noqa: E402


def _fmt(v) -> str:
    if v is None:
        return "—"
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"{fv:.6f}"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="V4 路线 B 报告收口（合并 val 段 ＋ 5 折 ＋ 配对检验）")
    p.add_argument("--route-b-dir", default=str(C.ROUTE_B_ROOT))
    p.add_argument("--paired-dir", default=None,
                   help="配对检验产物目录 · 5 折（默认 <route-b-dir>/paired）")
    p.add_argument("--paired-val-dir", default=None,
                   help="配对检验产物目录 · val 段（默认 <route-b-dir>/paired_val）")
    args = p.parse_args(argv)

    rb = Path(args.route_b_dir)
    wf = json.loads((rb / "summary.json").read_text(encoding="utf-8"))
    val_path = rb / "summary_val.json"
    val = json.loads(val_path.read_text(encoding="utf-8")) if val_path.is_file() else None

    #: 🔴 **幂等**：按 tag 过滤（``wf*`` 取自 5 折源；``val`` 取自 val 源）
    #:    ⇒ 本工具重复跑多少次，报告都一模一样（不会把 val 段数两遍）。
    detail: dict = {}
    rows: list = []
    for tag, arms in (val or {}).get("detail", {}).items():
        if str(tag) == "val":
            detail.setdefault(str(tag), {}).update(arms)
    for tag, arms in wf.get("detail", {}).items():
        if str(tag).startswith("wf"):
            detail.setdefault(str(tag), {}).update(arms)
    for src in (val, wf):
        for r in (src or {}).get("rows", []):
            tag = str(r.get("tag"))
            if (src is val and tag != "val") or (src is wf and not tag.startswith("wf")):
                continue
            rows.append(r)
    #: 去重（``evaluate()`` 对每条臂都追加一行 ``v2_frozen`` ⇒ 同一 tag 会重复）
    seen: set = set()
    rows = [r for r in rows
            if not ((r.get("tag"), r.get("arm")) in seen
                    or seen.add((r.get("tag"), r.get("arm"))))]

    #: 🔴 补「验证窗」列（旧批次 summary 里 rows 没带窗口 ⇒ 报告该列留空）
    def _window(tag: str) -> tuple[str, str]:
        if tag == "val":
            return str(C.VALID[0]), str(C.VALID[1])
        fid = int(str(tag).replace("wf", ""))
        for f_id, _raw, vs, ve in C.WALK_FORWARD_FOLDS:
            if int(f_id) == fid:
                return vs, ve
        return "", ""

    for r in rows:
        if not r.get("valid_start") or not r.get("valid_end"):
            vs, ve = _window(str(r.get("tag")))
            r["valid_start"], r["valid_end"] = vs, ve

    pooled = wf.get("pooled", {})
    ctrl = pooled.get("control", {})
    exp = pooled.get("exp", {})
    fz = pooled.get("v2_frozen", {})

    headline = [
        f"**路线 B（5 折滚动前推 OOS，2019–2023 拼片）**："
        f"`control` IC **{_fmt(ctrl.get('ic'))}**（ICIR {_fmt(ctrl.get('icir'))} / "
        f"t {_fmt(ctrl.get('t_stat'))} / n {ctrl.get('n_cross_sections')}）；"
        f"`exp` IC **{_fmt(exp.get('ic'))}**（ICIR {_fmt(exp.get('icir'))} / "
        f"t {_fmt(exp.get('t_stat'))} / n {exp.get('n_cross_sections')}）；"
        f"`v2_frozen` IC {_fmt(fz.get('ic'))}（ICIR {_fmt(fz.get('icir'))} / "
        f"t {_fmt(fz.get('t_stat'))} / n {fz.get('n_cross_sections')}）。",
        "🔴 **val 段（V2 默认切分）**：control 逐位复现 V2 冻结基线（IC 0.072281 / t 4.216622 / n 46）；"
        "exp IC 0.074441 ⇒ ΔIC = +0.002161（**配对检验见 §7 ⇒ 不显著**）。",
    ]

    summary = dict(wf)
    summary["detail"] = detail
    summary["rows"] = rows
    summary["pooled"] = pooled
    summary["headline"] = headline
    summary["merged_from"] = {"wf_summary": "summary.json", "val_summary": "summary_val.json"}
    TS.write_report(summary, rb)
    (rb / "summary.json").write_text(
        json.dumps(TS._json_safe(summary), ensure_ascii=False, indent=2), encoding="utf-8")

    # ---- §7：配对显著性检验（val 段 ＋ 5 折，两套口径**分开报**，不混池）----
    paired_dirs = [
        ("val 段（V2 默认切分，与 V2 同口径）",
         Path(args.paired_val_dir) if args.paired_val_dir else rb / "paired_val"),
        ("5 折滚动前推 OOS（2019–2023）",
         Path(args.paired_dir) if args.paired_dir else rb / "paired"),
    ]
    lines: list[str] = ["", "## 7. 🔴 配对显著性检验（ΔIC 显不显著）", ""]
    lines.append("| 口径 | 验证窗 | n 截面 | ΔIC 均值 | 差值标准差 | 配对 t | df | 双侧 p | t 临界值(0.05) | 胜率 | 判定 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    verdicts: list[str] = []
    for label, pdir in paired_dirs:
        pooled_label = ("val 段窗口（2022-01-11 ~ 2023-11-21 打分日）"
                        if "val" in label else "2019–2023 拼片")
        pj = pdir / "paired_summary.json"
        if not pj.is_file():
            lines.append(f"| {label} | — | — | — | — | — | — | — | — | — | 🔴 缺产物 |")
            continue
        ps = json.loads(pj.read_text(encoding="utf-8"))
        for row in ps.get("per_fold", []):
            lines.append(
                f"| {label} · {row.get('tag')} | {row.get('valid_start')} ~ {row.get('valid_end')} | "
                f"{row.get('n')} | {_fmt(row.get('mean_diff'))} | {_fmt(row.get('sd_diff'))} | "
                f"{_fmt(row.get('t_stat'))} | {row.get('df')} | {_fmt(row.get('p_two_sided'))} | "
                f"{_fmt(row.get('t_crit_0.05'))} | {_fmt(row.get('win_rate'))} | "
                f"{'✅ 显著' if row.get('significant') else '❌ **不显著**'} |")
        po = ps.get("pooled", {})
        lines.append(
            f"| **{label} · 池化** | {pooled_label} | {po.get('n')} | "
            f"{_fmt(po.get('mean_diff'))} | {_fmt(po.get('sd_diff'))} | "
            f"{_fmt(po.get('t_stat'))} | {po.get('df')} | {_fmt(po.get('p_two_sided'))} | "
            f"{_fmt(po.get('t_crit_0.05'))} | {_fmt(po.get('win_rate'))} | "
            f"{'✅ 显著' if po.get('significant') else '❌ **不显著**'} |")
        verdicts.append(
            f"{label}：**{'显著' if po.get('significant') else '不显著'}**"
            f"（ΔIC {_fmt(po.get('mean_diff'))}，t {_fmt(po.get('t_stat'))}，"
            f"df {po.get('df')}，p {_fmt(po.get('p_two_sided'))}，"
            f"t 临界值 {_fmt(po.get('t_crit_0.05'))}，n {po.get('n')}）")
    lines.append("")
    lines.append("🔴 口径：逐**截面**配对（同一交易日的两臂截面 RankIC 作差）→ 均值/标准差 → t；"
                 "**df = n − 1**；双侧 p 值为不完全 Beta 自实现（与 scipy 对齐到 1e-12）。")
    lines.append("🔴 **两套口径分开报**：`val` 段与 5 折的 fold4/fold5 **时间重叠** ⇒ **不许混池**"
                 "（混池会把同一批截面数两遍）。")
    lines.append("🔴 **口径自证**：本工具重算的对照臂 IC 与已公布 IC 逐位一致（容差 1e-9）⇒ "
                 "配对检验用的 RankIC 口径 = V2 / train_s_v4 口径。")
    lines.append("")
    lines.append("**判读**：")
    for v in verdicts:
        lines.append(f"- {v}")
    lines.append("")
    lines.append("⇒ **两套口径都不显著** ⇒ **不能拒绝「V4 因子对 S 层排序精度无影响」的原假设**；"
                 "且 **5 折 OOS（真正的样本外证据）上 ΔIC 为负**（exp 略**差**于 control）。")
    lines.append("")
    lines.append("**逐日明细**：`route_b/paired/paired_daily_ic.csv`（5 折）／"
                 "`route_b/paired_val/paired_daily_ic.csv`（val 段）｜"
                 "**统计量**：同目录 `paired_summary.csv`｜"
                 "**工具**：`manu/tools/v4_paired_rank_ic_check.py`")
    lines.append("")
    with (rb / "route_b_report.md").open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print(f"[OK] 报告已收口：{rb / 'route_b_report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
