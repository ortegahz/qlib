#!/usr/bin/env bash
# v8 **全量严格口径跑批**启动器 —— 带资源闸门 + 60s 采样看门狗。
#
# 用户 2026-12-10 拍板：
#   * 全量 `6,178 × 6,521` 跑批**等服务器 load 降至 20 以下再启动**，避免与同机训练任务抢资源；
#   * 每个进程钉死线程数（≤4），禁框架按 nproc 扇出；
#   * 任何资源不许超过 90%；MemAvailable ≤20% 杀最新起的那个，≤10% 全停；
#   * 常驻作业一律 `setsid nohup … > <日志> 2>&1 < /dev/null &`，**日志不许落 /tmp**。
#
# 用法（服务器，项目根）：
#   setsid nohup bash manu/etf_rotation/v8/probes/launch_full_when_idle.sh \
#     > /mnt/data/siping/runs/etf_rotation_results/v8/launch_full.out 2>&1 < /dev/null &
#
# 环境变量可覆盖：THREADS=4 LOAD_MAX=20 MEM_MIN_PCT=30 NEED=3 INTERVAL=60
# 环境变量可覆盖（2026-12-11 Milestone 0 新增）：
#   START / END         跑批区间（缺省 = 探针自己的默认值，不传）
#   WARMUP_DAYS         面板从 START 之前 N 个交易日起拉（折日历仍从 START 起）；缺省 **60**（2026-12-14 用户拍板，`rules.md §十四.199`）
#   FEAT_DIR            因子/标签分片目录（缺省 $DS/v8/features_full）
#   EXTRA_ARGS          追加到探针命令行的额外参数（按空格分词，追加在最后）
#   🔴 北交所剔除是探针**默认开**的（`--exclude-bse`）；本启动器**不**显式传该开关，
#     这样 `EXTRA_ARGS="--include-bse"` 仍可覆盖（两个开关互斥，同时传会报错）。
set -uo pipefail

PROJ=${PROJ:-/tmp/pycharm_project_3b68a403}
PY=${PY:-/home/huangzhe/anaconda3/envs/ql/bin/python}
DS=${DS:-/mnt/data/siping/datasets/manu/etf_rotation/datasets}
RES=${RES:-/mnt/data/siping/runs/etf_rotation_results/v8}
OUT=${OUT:-$RES/phase3_strict_full.json}
LOG=${LOG:-$RES/phase3_strict_full.log}
GATE_LOG=${GATE_LOG:-$RES/phase3_strict_full_gate.log}
PROBE=${PROBE:-manu/etf_rotation/v8/probes/run_phase3_strict_windowed.py}
THREADS=${THREADS:-4}
LOAD_MAX=${LOAD_MAX:-20}
MEM_MIN_PCT=${MEM_MIN_PCT:-30}
MEM_KILL_PCT=${MEM_KILL_PCT:-20}
MEM_STOP_PCT=${MEM_STOP_PCT:-10}
NEED=${NEED:-3}
INTERVAL=${INTERVAL:-60}
START=${START:-}
END=${END:-}
WARMUP_DAYS=${WARMUP_DAYS:-60}
FEAT_DIR=${FEAT_DIR:-$DS/v8/features_full}
EXTRA_ARGS=${EXTRA_ARGS:-}

mkdir -p "$RES"
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" | tee -a "$GATE_LOG"; }
mem_pct() {
  awk '/MemAvailable/{a=$2} /MemTotal/{t=$2} END{printf "%d", (t? a*100/t : 0)}' /proc/meminfo
}

log "=== 启动器起动 === threads=$THREADS load<$LOAD_MAX MemAvailable>=${MEM_MIN_PCT}% 连续 $NEED 次(间隔 ${INTERVAL}s)"
# 🔴 只认「python 解释器 + 本探针」的**锚定**命令行：
#    别人的 `bash -c '... pgrep -f run_phase3_strict_windowed ...'` 轮询**不会**被误判成「已有作业在跑」。
PROC_RE="^$PY -u $PROBE"
ok=0
while true; do
  load1=$(cut -d' ' -f1 /proc/loadavg)
  mp=$(mem_pct)
  busy=$(pgrep -fc "$PROC_RE" || true)
  if [ "${busy:-0}" -gt 0 ]; then
    ok=0
    log "闸门未过：已有 v8 窗口化作业在跑（pgrep=$busy）⇒ 继续等"
  elif awk -v l="$load1" -v m="$LOAD_MAX" 'BEGIN{exit !(l<m)}' && [ "$mp" -ge "$MEM_MIN_PCT" ]; then
    ok=$((ok + 1))
    log "闸门通过 #$ok/$NEED load1=$load1 MemAvailable=${mp}%"
  else
    ok=0
    log "闸门未过 load1=$load1（需<$LOAD_MAX） MemAvailable=${mp}%（需>=${MEM_MIN_PCT}%）⇒ 继续等"
  fi
  [ "$ok" -ge "$NEED" ] && break
  sleep "$INTERVAL"
done

log "闸门放行 ⇒ 起活 out=$OUT log=$LOG"
cd "$PROJ" || { log "❌ cd $PROJ 失败"; exit 2; }
ARGS=(--out "$OUT" --feat-dir "$FEAT_DIR" --num-threads "$THREADS" --warmup-days "$WARMUP_DAYS")
[ -n "$START" ] && ARGS+=(--start "$START")
[ -n "$END" ] && ARGS+=(--end "$END")
if [ -n "$EXTRA_ARGS" ]; then
  # shellcheck disable=SC2206 —— 有意按空格分词（EXTRA_ARGS 是给探针的追加参数串）
  EXTRA_ARR=($EXTRA_ARGS)
  ARGS+=("${EXTRA_ARR[@]}")
fi
log "命令行：$PY -u $PROBE ${ARGS[*]}"
OMP_NUM_THREADS=$THREADS MKL_NUM_THREADS=$THREADS OPENBLAS_NUM_THREADS=$THREADS \
  setsid nohup "$PY" -u "$PROBE" \
    "${ARGS[@]}" \
    > "$LOG" 2>&1 < /dev/null &
sleep 5
# 🔴 不能只信 `$!`：`setsid` 在「后台作业自成进程组」时会 fork，父进程立刻退出 ⇒ `$!` 失效。
PID=$(pgrep -f "$PROC_RE" | head -1 || true)
if [ -z "${PID:-}" ]; then
  log "❌ 起活失败：5s 后找不到进程（看 $LOG）"
  exit 3
fi
log "已起活 pid=$PID"

# ---- 60s 采样看门狗：MemAvailable ≤20% 杀本作业；≤10% 全停 ----
while kill -0 "$PID" 2>/dev/null; do
  sleep "$INTERVAL"
  mp=$(mem_pct)
  load1=$(cut -d' ' -f1 /proc/loadavg)
  if [ "$mp" -le "$MEM_STOP_PCT" ]; then
    log "🔴 MemAvailable=${mp}% ≤${MEM_STOP_PCT}% ⇒ 全停（kill $PID）"
    kill "$PID" 2>/dev/null || true
    break
  elif [ "$mp" -le "$MEM_KILL_PCT" ]; then
    log "🟠 MemAvailable=${mp}% ≤${MEM_KILL_PCT}% ⇒ 杀最新起的这个（kill $PID）"
    kill "$PID" 2>/dev/null || true
    break
  fi
  log "看门狗 load1=$load1 MemAvailable=${mp}% pid=$PID 存活"
done
if ! kill -0 "$PID" 2>/dev/null; then
  log "作业已退出（pid=$PID）⇒ 看门狗收工"
fi
