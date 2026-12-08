#!/usr/bin/env bash
# =============================================================================
# manu/etf_rotation/v5/run_v5_live_daily.sh
#   V5 实盘执行卡 · **每日跑批包装**（服务器端；host 只编辑、不跑）
#
# 【为什么要有这个包装】
#   2026-12-08 实测：手工串 `refresh_live_prices` → `build_v5_live_panel` →
#   `run_v5_live_card` 时，**深市份额快照被静默跳过** —— `build_native_etf_panel.
#   fetch_szse_snapshot()` 在 `ql` env 里没有 `openpyxl` ⇒ 抛 ImportError ⇒ 只打一行
#   「请用 ak 环境跑一次」就返回空表 ⇒ live 宽表的 `shares_szse_snapshot` 全空、
#   `shares_source` 从 `szse_snapshot` 退化成 `none`（实测 12-07 那轮 0/44）。
#   ⇒ 本包装把 **STEP0 = 用 `ak` env 显式跑 `data/fetch_szse_snapshot.py`** 钉在最前面，
#     让 3 天 TTL 的缓存永远新鲜，ql env 里的 in-process 分支直接命中缓存。
#
# 【STEP0 失败为什么不 fail-closed（已实测取证，别再凭感觉改）】
#   `shares_szse_snapshot` 只在 `data/build_native_etf_panel.py` 里被引用（panel 列 +
#   `shares_source` 血缘标签），**features / 执行卡一律不用**（grep 全树仅 2 个文件命中）；
#   且深市 `shares_sse` 恒 NaN 是**用户拍板**口径 ⇒ `listed_date` / `listed_trading_days` /
#   `pit_eligible` 实测 44/44、9/9 深市全部非空（来自其它事实源）⇒ **不影响任何卡面数字**。
#   ⇒ STEP0 失败只** loudly 披露 + 落 run-state**，不阻断出卡（阻断 = 12-28 锚点日直接没卡）。
#
# 【用法】
#   bash manu/etf_rotation/v5/run_v5_live_daily.sh \
#        --asof 2026-12-28 --nav 30375.27 --cash 18145.57 \
#        --holding 512800:7700 --holding 512890:4200 \
#        --nav-source "现金/持仓＝券商截图 YYYY-MM-DD；NAV＝…（必须写清来源）"
#   可选：--ts 20261228_1730（缺省取当前墙钟）；env 覆盖 AK_PY / QL_PY / V5_PROJECT_ROOT /
#        ETF_ROTATION_RESULTS_ROOT / ETF_ROTATION_DATASET_ROOT
#
# 【退出码】0 = 全链成功；1/2/3 = STEP1/2/3 失败（fail-closed）；4 = STEP4 落盘失败；2 = 用法错。
# =============================================================================
set -o pipefail

P="${V5_PROJECT_ROOT:-/tmp/pycharm_project_3b68a403}"
AK_PY="${AK_PY:-/home/huangzhe/anaconda3/envs/ak/bin/python}"
QL_PY="${QL_PY:-/home/huangzhe/anaconda3/envs/ql/bin/python}"
R="${ETF_ROTATION_RESULTS_ROOT:-/mnt/data/siping/runs/etf_rotation_results}"
D="${ETF_ROTATION_DATASET_ROOT:-/mnt/data/siping/datasets/manu/etf_rotation/datasets}"

ASOF=""; NAV=""; CASH=""; NAV_SOURCE=""; TS=""
HOLDINGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --asof)       ASOF="$2"; shift 2 ;;
    --nav)        NAV="$2"; shift 2 ;;
    --cash)       CASH="$2"; shift 2 ;;
    --holding)    HOLDINGS+=(--holding "$2"); shift 2 ;;
    --nav-source) NAV_SOURCE="$2"; shift 2 ;;
    --ts)         TS="$2"; shift 2 ;;
    *) echo "🔴 未知参数：$1（用法见文件头）" >&2; exit 2 ;;
  esac
done
if [ -z "$ASOF" ] || [ -z "$NAV" ] || [ -z "$CASH" ]; then
  echo "🔴 必填：--asof / --nav / --cash（用法见文件头）" >&2; exit 2
fi
[ -n "$TS" ] || TS="$(date +%Y%m%d_%H%M%S)"

RUN="$R/v5/live_runs/$TS"
SNAP="$R/v5/live_card/snapshots/${ASOF//-/}_$TS"
mkdir -p "$RUN" "$SNAP" || exit 4
cd "$P" || exit 9

step() { echo "[$(date +%T)] $*"; }

# ---- STEP0：深市份额/上市日期快照（🔴 必须 ak env）----
step "STEP0 fetch_szse_snapshot（ak env）"
"$AK_PY" manu/etf_rotation/v5/data/fetch_szse_snapshot.py > "$RUN/00_szse.log" 2>&1
rc0=$?; echo "rc0=$rc0"
SZSE_OK=true
if [ $rc0 -ne 0 ]; then
  SZSE_OK=false
  echo "🔴 SZSE 快照失败（rc=$rc0）⇒ **继续出卡但必须披露**：本轮 live 宽表 shares_szse_snapshot 为空、"
  echo "   shares_source 退化（已实测：features / 执行卡不用该列，listed_date / pit_eligible 不受影响）"
  tail -5 "$RUN/00_szse.log" 2>/dev/null
fi
printf '{"ts": "%s", "asof": "%s", "szse_snapshot_ok": %s}\n' \
  "$TS" "$ASOF" "$SZSE_OK" > "$RUN/run_state.json"

# ---- STEP1：行情增量刷新（ak env：akshare 腾讯源）----
step "STEP1 refresh_live_prices asof=$ASOF"
"$AK_PY" manu/etf_rotation/v5/data/refresh_live_prices.py --asof "$ASOF" > "$RUN/01_refresh.log" 2>&1
rc1=$?; echo "rc1=$rc1"
[ $rc1 -eq 0 ] || { echo "FAIL step1"; tail -15 "$RUN/01_refresh.log"; exit 1; }

# ---- STEP2：live 宽表 + 特征（ql env）----
step "STEP2 build_v5_live_panel"
"$QL_PY" manu/etf_rotation/v5/probes/build_v5_live_panel.py --asof "$ASOF" > "$RUN/02_panel.log" 2>&1
rc2=$?; echo "rc2=$rc2"
[ $rc2 -eq 0 ] || { echo "FAIL step2"; tail -15 "$RUN/02_panel.log"; exit 2; }

# ---- STEP3：执行卡（ql env）----
step "STEP3 run_v5_live_card nav=$NAV cash=$CASH"
ARGS=(--asof "$ASOF" --nav "$NAV" --cash "$CASH" --out-dir "$SNAP")
if [ ${#HOLDINGS[@]} -gt 0 ]; then ARGS+=("${HOLDINGS[@]}"); fi
[ -n "$NAV_SOURCE" ] && ARGS+=(--nav-source "$NAV_SOURCE")
"$QL_PY" manu/etf_rotation/v5/probes/run_v5_live_card.py "${ARGS[@]}" > "$RUN/03_card.log" 2>&1
rc3=$?; echo "rc3=$rc3"
[ $rc3 -eq 0 ] || { echo "FAIL step3"; tail -15 "$RUN/03_card.log"; exit 3; }

# ---- STEP4：归档旧 canonical 卡 → 快照 live 数据 → 更新 canonical → md5 ----
step "STEP4 归档 + 快照 + canonical 更新"
CANON="$R/v5/live_card"
if [ -f "$CANON/v5_live_card.json" ]; then
  prev_asof="$("$QL_PY" -c 'import json,sys;print(json.load(open(sys.argv[1]))["asof"])' \
              "$CANON/v5_live_card.json" 2>/dev/null || echo unknown)"
  ARC="$CANON/_archive/${prev_asof//-/}_$(date +%Y%m%d_%H%M%S)"
  mkdir -p "$ARC"
  cp -p "$CANON"/v5_live_card.json "$CANON"/v5_live_card.md \
        "$CANON"/v5_live_orders.csv "$CANON"/v5_live_top_candidates.csv "$ARC"/ 2>/dev/null
  echo "archived prev canonical -> $ARC"
fi
mkdir -p "$SNAP/live_data"
cp -p "$D/v5/live/etf_prices_qfq_live.csv" "$D/v5/live/etf_raw_close_live.csv" \
      "$D/v5/live/etf_native_panel_live.csv" "$D/v5/live/refresh_live_prices.manifest.json" \
      "$D/v5/live/etf_native_panel_live.manifest.json" "$SNAP/live_data"/ || exit 4
cp -p "$D/v5/live/features/features_daily_live.csv" \
      "$D/v5/live/features/features_daily_live.manifest.json" "$SNAP/live_data"/ || exit 4
cp -p "$RUN"/0*.log "$RUN"/run_state.json "$SNAP"/ 2>/dev/null
cp -p "$SNAP"/v5_live_card.json "$SNAP"/v5_live_card.md \
      "$SNAP"/v5_live_orders.csv "$SNAP"/v5_live_top_candidates.csv "$CANON"/ || exit 4
( cd "$SNAP" && md5sum v5_live_card.json v5_live_card.md v5_live_orders.csv \
    v5_live_top_candidates.csv live_data/* > md5.txt ) || exit 4

step "DONE SNAP=$SNAP（szse_snapshot_ok=$SZSE_OK）"
exit 0
