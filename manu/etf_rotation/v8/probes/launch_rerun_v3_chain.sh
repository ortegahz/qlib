#!/usr/bin/env bash
# ============================================================
# v8 **现役口径重跑收口链**（2026-12-15 用户授权「授权起跑」）
#
# 为什么跑：pit_coverage 披露缺陷已在代码侧修复（commit 9f7b9001 / 7ee213e5），
#   按 `rules.md §十四.202` 第 2 条，**未重跑不得声称已交付产物与新代码一致**
#   ⇒ 必须重跑全量 ＋ 800 只同源对照，产出**自洽**的 v3 产物。
#
# 纪律：
#   * 两个重活**串行**（同一时刻只有一个吃 CPU 的来源）；
#   * 线程钉死 4（OMP / MKL / OPENBLAS / NUMEXPR）；
#   * 每个重活都走 `launch_full_when_idle.sh`（闸门 load<20 ＋ MemAvailable>=30% 连续 3 次 ＋ 60 s 看门狗）；
#   * **不动 12-14 已交付产物**：新产物落 `*_v3.json` / `features_*_v3/`；
#   * 日志 / 状态全部落 `<RESULTS_ROOT>/v8/`（**不落 /tmp**）。
#
# 用法（服务器，项目根）：
#   setsid nohup bash manu/etf_rotation/v8/probes/launch_rerun_v3_chain.sh \
#     > /mnt/data/siping/runs/etf_rotation_results/v8/rerun_v3_chain.out 2>&1 < /dev/null &
# ============================================================
set -uo pipefail

PROJ=${PROJ:-/tmp/pycharm_project_3b68a403}
PY=${PY:-/home/huangzhe/anaconda3/envs/ql/bin/python}
DS=${DS:-/mnt/data/siping/datasets/manu/etf_rotation/datasets}
RES=${RES:-/mnt/data/siping/runs/etf_rotation_results/v8}
LAUNCH=manu/etf_rotation/v8/probes/launch_full_when_idle.sh
PROBE=manu/etf_rotation/v8/probes/run_phase3_strict_windowed.py
VERIFY=manu/etf_rotation/v8/probes/verify_metrics.py
PITFIX=manu/etf_rotation/v8/probes/verify_pit_coverage_fix.py
STATUS=$RES/rerun_v3_chain.status
DONE=$RES/rerun_v3_chain.done
THREADS=${THREADS:-4}
START=${START:-2012-09-06}
END=${END:-2026-12-01}

export OMP_NUM_THREADS=$THREADS MKL_NUM_THREADS=$THREADS OPENBLAS_NUM_THREADS=$THREADS NUMEXPR_NUM_THREADS=$THREADS
mkdir -p "$RES/logs"
: > "$STATUS"
note() { printf '%s %s\n' "$(date '+%F %T')" "$*" | tee -a "$STATUS"; }

cd "$PROJ" || { note "❌ cd $PROJ 失败"; exit 2; }
note "=== 收口链起动 === threads=$THREADS start=$START end=$END"

# ---------------- 1/5 全量 v3 ----------------
FULL=$RES/phase3_strict_full_2012_v3.json
note "=== 1/5 全量 v3（闸门 ＋ 看门狗）→ $FULL ==="
OUT=$FULL LOG=$RES/phase3_strict_full_2012_v3.log \
GATE_LOG=$RES/phase3_strict_full_2012_v3_gate.log \
FEAT_DIR=$DS/v8/features_full_2012_v3 \
START=$START END=$END THREADS=$THREADS \
EXTRA_ARGS="--dump-series" \
bash "$LAUNCH"
note "full_launcher_exit=$? artifact_exists=$([ -f "$FULL" ] && echo yes || echo no)"

# ---------------- 2/5 独立重算（全量 v3） ----------------
note "=== 2/5 verify_metrics（全量 v3）==="
$PY "$VERIFY" --product "$FULL" > "$RES/logs/verify_metrics_v3_full.log" 2>&1
note "verify_full_exit=$? $(tail -1 "$RES/logs/verify_metrics_v3_full.log" 2>/dev/null)"

# ---------------- 3/5 800 只同源对照 v3 ----------------
SS=$RES/phase3_same_source_800_2012_v3.json
note "=== 3/5 800 只同源对照 v3 → $SS ==="
OUT=$SS LOG=$RES/phase3_same_source_800_2012_v3.log \
GATE_LOG=$RES/phase3_same_source_800_2012_v3_gate.log \
FEAT_DIR=$DS/v8/features_same_source_800_v3 \
START=$START END=$END THREADS=$THREADS \
EXTRA_ARGS="--n-stocks 800 --same-source-sample --dump-series" \
bash "$LAUNCH"
note "sample_launcher_exit=$? artifact_exists=$([ -f "$SS" ] && echo yes || echo no)"

# ---------------- 4/5 独立重算（800 只 v3） ----------------
note "=== 4/5 verify_metrics（800 只 v3）==="
$PY "$VERIFY" --product "$SS" > "$RES/logs/verify_metrics_v3_ss800.log" 2>&1
note "verify_ss800_exit=$? $(tail -1 "$RES/logs/verify_metrics_v3_ss800.log" 2>/dev/null)"

# ---------------- 5/5 pit_coverage 自洽复核（v3 产物 vs 重算） ----------------
note "=== 5/5 pit_coverage 自洽复核（v3 产物已是修复后口径 ⇒ 差异应为 0）==="
$PY "$PITFIX" --artifact "$FULL" --out "$RES/phase3_pit_coverage_check_full_v3_20261215.json" \
  > "$RES/logs/verify_pit_coverage_full_v3.log" 2>&1
note "pit_full_exit=$? $(grep -v qlib.Initialization "$RES/logs/verify_pit_coverage_full_v3.log" | tail -4 | tr '\n' '|')"
$PY "$PITFIX" --artifact "$SS" --out "$RES/phase3_pit_coverage_check_ss800_v3_20261215.json" \
  > "$RES/logs/verify_pit_coverage_ss800_v3.log" 2>&1
note "pit_ss800_exit=$? $(grep -v qlib.Initialization "$RES/logs/verify_pit_coverage_ss800_v3.log" | tail -4 | tr '\n' '|')"

# ---------------- 汇总 ----------------
note "=== 产物摘要 ==="
$PY - "$FULL" "$SS" >> "$STATUS" 2>&1 <<'PYEOF'
import json, sys
for p in sys.argv[1:]:
    try:
        d = json.load(open(p))
    except Exception as e:  # noqa: BLE001
        print(f"{p}: 读不到（{e}）")
        continue
    m = d.get("meta", {})
    print(
        f"{p.split('/')[-1]}: timing={d.get('timing', {}).get('elapsed_sec')}s "
        f"n_symbols={m.get('n_symbols')} split={m.get('split_mode')} gate={m.get('feature_nan_gate')} "
        f"deliverables={json.dumps(d.get('deliverables'), ensure_ascii=False)}"
    )
    sig = d.get("signal", {})
    if sig:
        print("  signal:", json.dumps({k: sig.get(k) for k in ("ic_mean", "icir", "win_rate", "n_days")}, ensure_ascii=False))
    pc = d.get("pit_coverage", {})
    if pc:
        print("  pit_coverage.delisted:", json.dumps(pc.get("delisted"), ensure_ascii=False))
        print("  pit_coverage.st_gap_total:", pc.get("st_gap_by_exchange", {}).get("total", {}).get("n_symbols"),
              "st_source_note:", pc.get("st_source_note"))
PYEOF

note "=== CHAIN DONE ==="
date '+%F %T' > "$DONE"
