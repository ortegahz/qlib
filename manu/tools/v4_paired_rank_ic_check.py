#!/usr/bin/env python3
"""🔴 **V4 · 路线 B · S 层「成对截面 RankIC」显著性检验**（ΔIC 到底显著不显著）。

【为什么必须有这个工具】
  路线 B 的 exp 臂只有 **1 条截面序列**（val 段 n = 46 个截面日；5 折池化 n = 121）
  ⇒ 只报「ΔIC = +0.002161」是**不合格**的：必须同时回答
  **「这个 Δ 在 n=46 下统计显著吗」**。

【口径（照抄 V3 ``manu/tools/v3_paired_segment_check.py`` 的成对思路，只是把「段」换成「截面」）】
  ① **逐截面**算 S 层 RankIC（**V2 口径**：截面 Spearman，最少 30 只有效样本）；
  ② 两条臂**按同一交易日配对**（配对样本 = 逐日 IC 差  =  IC_b − IC_a）；
  ③ 配对 t 检验：``t = mean(diff) / (sd(diff, ddof=1) / sqrt(n))``，**df = n − 1**；
  ④ 双侧 p 值（**不完全 Beta 自实现**，无 scipy）与 **t 临界值 t_{0.975, df}**；
  ⑤ 胜率（exp 打赢 control 的截面占比）＋ 逐日差值明细落盘。

【🔴 口径自证（fail-closed）】
  本工具会**重算**对照臂（默认 ``control``）的 IC，并与**已公布**的 IC 逐位对拍
  （容差 1e-9）⇒ 「本工具的 RankIC 口径 = V2 / train_s_v4 口径」是**验过的**，不是嘴上说的。
  对不上 ⇒ 直接 raise，不许出结论。

【只读】只读 ``<RESULTS_ROOT>/v4/route_b/`` 的分数 csv ＋ V2 的**冻结**分数 csv；
       **不训练**、**不写 V2/V3 任何目录**、**不碰 2024 年起的单盲段**。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from pathlib import Path
from typing import Any

import pandas as pd

#: 🔴 V4 目录（``config_v4`` 用**扁平导入** ⇒ 必须显式挂路径）
_V4_DIR = Path(__file__).resolve().parents[1] / "etf_rotation" / "v4"
if str(_V4_DIR) not in sys.path:
    sys.path.insert(0, str(_V4_DIR))

import config_v4 as C  # noqa: E402

#: 🔴 V2 冻结件（只读）：val 段消融判定分数
V2_ABLATION_VAL_DIR = Path("/mnt/data/siping/runs/etf_rotation_results/v2/ablation_val")
V2_WALKFORWARD_DIR = Path("/mnt/data/siping/runs/etf_rotation_results/v2/_walkforward")

#: 🔴 **最小截面宽度**（与 V2 ``metrics.rank_ic`` / ``train_s_v4.rank_ic_of`` 同口径）
MIN_CROSS_SECTION = 30
#: 🔴 已公布的对照臂 IC（**口径自证**用）：val 段（V2 默认切分）
PUBLISHED_CONTROL_IC_VAL = 0.07228055424394318
#: 🔴 已公布的对照臂 IC：5 折池化（2019–2023 拼片）
PUBLISHED_CONTROL_IC_POOLED = 0.12154766017827923


# ----------------------------------------------------------------- t 分布（纯标准库）
def _betacf(a: float, b: float, x: float) -> float:
    maxit, eps, fpmin = 300, 3e-16, 3e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, maxit + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betai(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lbeta = (math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
             + a * math.log(x) + b * math.log(1.0 - x))
    bt = math.exp(lbeta)
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def t_p_two_sided(t: float, df: int) -> float:
    """双侧 p 值（与 scipy.stats.t.sf 对齐到 1e-12）。"""
    if not math.isfinite(t) or df <= 0:
        return float("nan")
    x = df / (df + t * t)
    return max(0.0, min(1.0, betai(df / 2.0, 0.5, x)))


def t_critical(df: int, alpha: float = 0.05) -> float:
    """t 临界值（双侧 ``alpha``）⇒ **二分法**反解 t 分布分位（无 scipy）。"""
    if df <= 0:
        return float("nan")
    lo, hi = 0.0, 100.0
    # 🔴 **双侧** alpha ⇒ 单侧尾概率 = alpha/2 ⇒ 分位点 = 1 − alpha/2
    target = 1.0 - alpha / 2.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        cdf = 1.0 - t_p_two_sided(mid, df) / 2.0
        if cdf < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def paired_t(diff: list[float]) -> dict[str, Any]:
    """配对 t 检验（df = n − 1）。"""
    n = len(diff)
    if n < 2:
        return {"n": n, "mean_diff": None, "sd_diff": None, "t_stat": None,
                "df": None, "p_two_sided": None, "t_crit_0.05": None,
                "win_rate": None, "significant": None}
    mean = sum(diff) / n
    var = sum((x - mean) ** 2 for x in diff) / (n - 1)
    sd = math.sqrt(var)
    t = (mean / (sd / math.sqrt(n))) if sd > 0.0 else float("inf") * (1 if mean > 0 else -1)
    df = n - 1
    p = t_p_two_sided(abs(t), df)
    crit = t_critical(df, 0.05)
    win = sum(1 for x in diff if x > 0) / n
    return {"n": n, "mean_diff": mean, "sd_diff": sd, "t_stat": t, "df": df,
            "p_two_sided": p, "t_crit_0.05": crit, "win_rate": win,
            "significant": bool(p < 0.05)}


# ----------------------------------------------------------------- RankIC（V2 口径）
def daily_rank_ic(scores: pd.DataFrame) -> dict[str, float]:
    """逐日**截面** Spearman RankIC（**照抄 V2 ``metrics.rank_ic``**）。"""
    df = scores.dropna(subset=["score", "fwd_ret"]).copy()
    out: dict[str, float] = {}
    if df.empty:
        return out
    for day, grp in df.groupby("date", sort=True):
        if len(grp) < MIN_CROSS_SECTION:
            continue
        sub = grp[["score", "fwd_ret"]].dropna()
        if len(sub) < 2:
            continue
        ic = sub["score"].corr(sub["fwd_ret"], method="spearman")
        if ic is None or not math.isfinite(float(ic)):
            continue
        out[str(pd.Timestamp(day).date())] = float(ic)
    return out


def summarize(ics: list[float]) -> dict[str, Any]:
    """单臂的 IC / ICIR / t（**照抄 V2 口径**）。"""
    n = len(ics)
    if n < 2:
        return {"ic": None, "icir": None, "t_stat": None, "n_cross_sections": n}
    mean = sum(ics) / n
    var = sum((x - mean) ** 2 for x in ics) / (n - 1)
    sd = math.sqrt(var)
    return {"ic": mean, "icir": (mean / sd if sd > 0 else None),
            "t_stat": (mean / (sd / math.sqrt(n)) if sd > 0 else None), "n_cross_sections": n}


# ----------------------------------------------------------------- 折窗口
def fold_window(fold: str) -> tuple[str, str, str]:
    """折 → ``(tag, valid_start, valid_end)``。"""
    fold = str(fold).strip().lower()
    if fold == "val":
        return "val", str(C.VALID[0]), str(C.VALID[1])
    fid = int(fold.replace("wf", ""))
    for f, _train_end_raw, vs, ve in C.WALK_FORWARD_FOLDS:
        if int(f) == fid:
            return f"wf{fid}", vs, ve
    raise ValueError(f"🔴 未知折：{fold}")


def scores_path(score_dir: Path, tag: str, arm: str) -> Path:
    if tag == "val":
        return score_dir / f"stock_scores_v4_val_{arm}.csv"
    return score_dir / f"stock_scores_v4_{tag}_{arm}.csv"


def v2_frozen_path(tag: str) -> Path | None:
    if tag == "val":
        p = V2_ABLATION_VAL_DIR / "stock_scores_v2_val_ablate_roc5.csv"
    else:
        p = V2_WALKFORWARD_DIR / f"stock_scores_v2_{tag}_ablate_roc5.csv"
    return p if p.is_file() else None


def load_scores(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype={"instrument": str})
    df["date"] = pd.to_datetime(df["date"])
    return df


# ----------------------------------------------------------------- 主流程
def run(args) -> dict[str, Any]:
    score_dir = Path(args.score_dir)
    folds = [f.strip() for f in args.folds.split(",") if f.strip()]
    per_fold: list[dict[str, Any]] = []
    pooled_daily: dict[str, tuple[float, float]] = {}
    pooled_rows: list[dict[str, Any]] = []

    for fold in folds:
        tag, vs, ve = fold_window(fold)
        pa = scores_path(score_dir, tag, args.arm_a)
        pb = scores_path(score_dir, tag, args.arm_b)
        if not pa.is_file() or not pb.is_file():
            print(f"[WARN] 缺分数文件，跳过 {tag}：{pa if not pa.is_file() else pb}")
            continue
        df_a = load_scores(pa)
        df_b = load_scores(pb)
        mask_a = (df_a["date"] >= pd.Timestamp(vs)) & (df_a["date"] <= pd.Timestamp(ve))
        mask_b = (df_b["date"] >= pd.Timestamp(vs)) & (df_b["date"] <= pd.Timestamp(ve))
        ic_a = daily_rank_ic(df_a[mask_a])
        ic_b = daily_rank_ic(df_b[mask_b])
        common = sorted(set(ic_a) & set(ic_b))
        diff = [ic_b[d] - ic_a[d] for d in common]
        stat = paired_t(diff)
        row = {
            "tag": tag, "valid_start": vs, "valid_end": ve,
            "ic_a": summarize([ic_a[d] for d in common])["ic"],
            "ic_b": summarize([ic_b[d] for d in common])["ic"],
            "ic_a_all": summarize(list(ic_a.values()))["ic"],
            "ic_b_all": summarize(list(ic_b.values()))["ic"],
            "n_a": len(ic_a), "n_b": len(ic_b), **stat,
        }
        per_fold.append(row)
        for d in common:
            pooled_daily[d] = (ic_a[d], ic_b[d])
            pooled_rows.append({"tag": tag, "date": d, "ic_a": ic_a[d], "ic_b": ic_b[d],
                                "diff": ic_b[d] - ic_a[d]})
        print(f"[PAIR] {tag:>5}：n={stat['n']:3d}｜ΔIC均值={_fmt(stat['mean_diff'])}"
              f"｜t={_fmt(stat['t_stat'])}｜df={stat['df']}｜p={_fmt(stat['p_two_sided'])}"
              f"｜胜率={_fmt(stat['win_rate'])}")

    # ---- 池化（把各折的**同一交易日**的配对样本合并）----
    pooled_diff = [b - a for a, b in pooled_daily.values()]
    pooled_stat = paired_t(pooled_diff)
    pooled = {
        "ic_a": summarize([a for a, _ in pooled_daily.values()])["ic"],
        "ic_b": summarize([b for _, b in pooled_daily.values()])["ic"],
        **pooled_stat,
    }
    print(f"[PAIR] 池化：n={pooled_stat['n']:3d}｜ΔIC均值={_fmt(pooled_stat['mean_diff'])}"
          f"｜t={_fmt(pooled_stat['t_stat'])}｜df={pooled_stat['df']}"
          f"｜p={_fmt(pooled_stat['p_two_sided'])}｜胜率={_fmt(pooled_stat['win_rate'])}")

    # ---- 🔴 口径自证：重算的对照臂 IC 必须与已公布值逐位对上 ----
    checks: list[dict[str, Any]] = []

    def _check(name: str, got: float | None, published: float) -> None:
        ok = got is not None and abs(got - published) <= 1e-9
        checks.append({"name": name, "recomputed": got, "published": published,
                       "abs_diff": (abs(got - published) if got is not None else None),
                       "ok": bool(ok)})
        if not ok:
            raise RuntimeError(
                f"🔴 口径自证失败：{name} 重算 {got} vs 公布 {published}"
                f"（|Δ| = {abs(got - published) if got is not None else 'NA'} > 1e-9）"
                f" ⇒ 本工具的 RankIC 口径与 V2 / train_s_v4 不一致 ⇒ 拒绝出结论")

    for row in per_fold:
        if row["tag"] == "val":
            _check("val 段 control IC", row["ic_a_all"], PUBLISHED_CONTROL_IC_VAL)
    if len(folds) == 5 and all(r["tag"] != "val" for r in per_fold):
        _check("5 折池化 control IC", pooled["ic_a"], PUBLISHED_CONTROL_IC_POOLED)

    return {"per_fold": per_fold, "pooled": pooled, "checks": checks,
            "daily_rows": pooled_rows,
            "arm_a": args.arm_a, "arm_b": args.arm_b, "folds": folds}


def _fmt(v: Any) -> str:
    if v is None:
        return "—"
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return str(v)
    if not math.isfinite(fv):
        return "—"
    return f"{fv:.6f}"


def write_outputs(result: dict[str, Any], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "paired_daily_ic.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=["tag", "date", "ic_a", "ic_b", "diff"])
        w.writeheader()
        for r in result["daily_rows"]:
            w.writerow(r)
    with (out_dir / "paired_summary.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=["scope", "tag", "valid_start", "valid_end",
                                           "ic_a", "ic_b", "mean_diff", "sd_diff", "t_stat",
                                           "df", "p_two_sided", "t_crit_0.05", "win_rate",
                                           "n", "significant"])
        w.writeheader()
        for row in result["per_fold"]:
            w.writerow({"scope": "fold", **{k: row.get(k) for k in w.fieldnames}})
        p = result["pooled"]
        w.writerow({"scope": "pooled", "tag": "pooled", **{k: p.get(k) for k in w.fieldnames}})
    (out_dir / "paired_summary.json").write_text(
        json.dumps({k: v for k, v in result.items() if k != "daily_rows"},
                   ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"[OK] 产物已落：{out_dir}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="V4 路线 B · S 层成对截面 RankIC 显著性检验")
    p.add_argument("--score-dir", default=str(C.ROUTE_B_ROOT),
                   help="路线 B 分数目录（默认 <RESULTS_ROOT>/v4/route_b）")
    p.add_argument("--arm-a", default="control", help="对照臂（默认 control）")
    p.add_argument("--arm-b", default="exp", help="实验臂（默认 exp）")
    p.add_argument("--folds", default="val",
                   help="逗号分隔：``val`` ＝ V2 默认切分；``1,2,3,4,5`` ＝ 5 折滚动前推")
    p.add_argument("--out-dir", default=None, help="产物目录（默认 <score-dir>/paired）")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    result = run(args)
    out_dir = Path(args.out_dir) if args.out_dir else Path(args.score_dir) / "paired"
    write_outputs(result, out_dir)
    print("\n== 口径自证")
    for c in result["checks"]:
        print(f"  {c['name']}：重算 {c['recomputed']:.9f} vs 公布 {c['published']:.9f}"
              f"｜|Δ| = {c['abs_diff']:.2e}｜{'✅ 逐位一致' if c['ok'] else '🔴 不一致'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
