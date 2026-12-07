# 🔴 V4 接力交底（路线 A → 路线 B）

> 本文件是 **2026-12-03 V4 抗平滑因子** 这一轮的**完整交底书**。
> 服务器侧的 Codex 线程靠本文件接手；**先读本文件，再动手**。

## 0. 一句话目标

把「抗平滑」宏观/基本面因子注入 V2：
**路线 A**（E 层外挂合成 `E_new = (1-λ)·Z(W×S) + λ·Z(F_etf)`，零侵入 S 层）
**＋ 路线 B**（S 层并入 PIT 基本面/资金流特征重训），
用现有 **2019–2023 五折滚动前推（25 交易日 Embargo）**做控制变量对比。

**验收三条**：
① E 层 20 日 RankIC ≥ **0.06** 且 **t > 1.80**（基线 0.0488 / t=0.795）
② **2023 痛点年亏损收窄到 −10% 以内**且换手下降（基线 −19.87% / 19.73×）
③ **λ ∈ [0.2, 0.5]** 区间内平滑稳定

## 1. 🔴 铁律（违反即失败）

| # | 纪律 | 说明 |
| --- | --- | --- |
| 1 | **V2 一个字节都不许动** | `manu/etf_rotation/v2/**` = **现役执行版**，2026-12-03 起做**一年盲测**。连注释改动都破 md5 冻结（`manu/etf_rotation/v3/probes/v2_frozen_md5.json`，9 文件） |
| 2 | **V3 已终止** | 代码冻结；其 `probes/` 目录**装着 V2 的冻结清单** ⇒ **不许改 `v3/**`** |
| 3 | **版本总表是唯一事实源** | `manu/docs/VERSIONS.md`；新增版本**先更新表 → 再写代码**（`rules.md §十四.184`） |
| 4 | **V4 包内不许 import V2 可执行模块** | 工具层（`manu/tools/`）可**只读** import V2（与 `probe_diversity_oos_ab.py` 同款许可） |
| 5 | **产物只落 `<RESULTS_ROOT>/v4/`** | 数据只落 `<DATASET_ROOT>/v4/`；**禁**写 `runs/…/v2/**`、`v3/**`、`daily/**`；**禁**留服务器 `/tmp`（`manu/tools/check_artifact_placement.py` 判红） |
| 6 | **版本号只出现两处** | 代码目录名 + 产物根目录名 |
| 7 | **不 commit / push** | 未授权 |
| 8 | **省 token** | 结论先行、输出限量、空等零 token、不轮询 |
| 9 | **写 memory 前必须重读当前文件** | 并发会话会追加，节号会顺延 |
| 10 | **服务器还有别的 Codex 会话** | 不要干扰 |

## 2. 环境速查

| 项 | 值 |
| --- | --- |
| 服务器工程 | `/tmp/pycharm_project_3b68a403`（本地 sshfs 映射 `/home/manu/mnt/pycharm_project_3b68a403`） |
| ssh | `ssh -F /dev/null -p 32222 huangzhe@192.168.99.40` |
| 服务器 python | `/home/huangzhe/anaconda3/envs/ql/bin/python`（pandas 2.3.3 / numpy 2.5.4） |
| 结果根 | `/mnt/data/siping/runs/etf_rotation_results` |
| 数据根 | `/mnt/data/siping/datasets/manu/etf_rotation/datasets` |
| qlib `cn_data` | `/mnt/data/siping/datasets/manu/etf_rotation/datasets/qlib/cn_data` |
| 本机 | **无 pandas / qlib 数据** ⇒ 重活只能在服务器跑 |

## 3. 已完成（不用重做）

### 3.1 数据（服务器，已实测）
| 数据 | 落点 | 状态 |
| --- | --- | --- |
| PIT 业绩报表（东财 `RPT_LICO_FN_CPD`，含 `NOTICE_DATE`/`REPORTDATE`/`BASIC_EPS`/`PARENT_NETPROFIT`/`WEIGHTAVG_ROE`/`BPS`/`SJLTZ`/`YSTZ`/`XSMLL`） | `<DATASET_ROOT>/v4/fundamentals_pit.csv`（336,257 行 / 5,581 股） | ✅ 0 失败 |
| 融资融券日频（东财 `RPTA_WEB_RZRQ_GGMX`：`DATE`/`SCODE`/`RZYE`/`RZMRE`/`RQYE`/`SZ`） | `<DATASET_ROOT>/v4/margin_daily.csv`（5,206,785 行） | ✅ 0 失败 |
| 不复权价/成交额 | qlib `cn_data`，**`raw_close = $close / $factor`**（实测逐分对齐东财 `fqt=0`） | ✅ |
| ETF 行情面板（**2018-01-02 起**，前复权合并） | `<DATASET_ROOT>/etf_ext_qfq_merged/etf_prices.csv`（333,630 行 / 2147×297） | ✅ **与 V2 冻结基准同源** |
| ETF 成分权重 **W** | `<DATASET_ROOT>/etf/etf_holdings.csv`（32,174 行 / 279 ETF / 4,839 股，**单快照 2026-11-04** ⇒ 前视偏差，已披露） | ✅ |
| ETF 换手率 f61 | ❌ **接口被代理屏蔽** ⇒ 拥挤度退化为「成交额 250 日分位」代理（已披露） | ⚠️ |
| 抓数脚本留档 | `manu/etf_rotation/v4/fetch/` | ✅ |

### 3.2 V4 代码（本机 → 已同步服务器）
| 文件 | 职责 |
| --- | --- |
| `v4/config_v4.py` | **V4 唯一配置源**：落点、照抄 V2 的常量、因子口径、`FACTOR_WEIGHTS`、`LAMBDA_GRID=(0,0.1,0.2,0.3,0.4,0.5)`、`FUSION_MODES=("convex","additive")`、验收线、`DISCLOSURE` |
| `v4/instrument_map.py` | V2 **逐字同口径**复刻（AST+exec 对 16 用例逐位比对，0 mismatch） |
| `v4/etf_layer_v4.py` | V2 `etf_layer.py` 的 fork；`build_targets` 新增 `factor_panel` / `factor_weight`(λ) / `fusion_mode`；**λ=0 ⇒ 与 V2 逐位一致** |
| `v4/smoothing_v4.py` | V2 `smoothing.py` 的 fork |
| `v4/factors/pit.py` | `pit_align`（`merge_asof` backward）、`own_history_percentile`（**禁全市场 Z**）、`industry_neutral_zscore`、`cross_section_zscore` |
| `v4/factors/stock_factors.py` | `build_eps_ttm`、`build_single_quarter_yoy`、`load_raw_close`、`build_stock_factor_panel` |
| `v4/factors/etf_factors.py` | `build_weight_map`（同 V2 口径）、`aggregate_factor_panel`（**W 加权**⇒ 板块内同向共振）、`build_crowding_penalty`、`build_margin_flow` |
| `v4/factors/build_panel.py` | 服务器构建器：PIT → 个股面板 → W 聚合 → ETF 面板 + 拥挤度 → `stock_factors.csv` / `etf_factors.csv` |
| `manu/tools/v4_route_a_probe.py` | **路线 A 探针**（模板 = `manu/etf_rotation/probes/probe_diversity_oos_ab.py`）：λ 网格 × 2 模式 × 5 折 + **λ=0 硬自证** + 三条验收判定 + 报告落盘 |

## 4. 🔴 路线 B 的三条工程差异（用户点名，**必须落实**）

1. **时间戳对齐**：财报按 **公告日 `NOTICE_DATE`** 向后 ffill，**禁用会计截止日 `REPORTDATE`**
   （否则偷看到 1~2 个月后才公布的业绩 ⇒ RankIC 虚高）
   ⇒ `v4/factors/pit.py::pit_align` 已用 `pd.merge_asof(direction="backward")` 硬保证。
2. **截面归一化**：`PE`/`PB` 行业天然断层（银行 5× vs 半导体 40×）
   ⇒ **禁全市场 Z-Score**（LightGBM 会学成「永远只买银行」）⇒ 用**个股自身 3 年（750 交易日）历史分位数**
   （`pit.py::own_history_percentile`，时间序列口径 ⇒ 天生无行业断层）⇒ **V4 默认口径**。
   备选 `industry_neutral_zscore`（V4 默认不用：无可靠行业源）。
3. **缺失值与更新频率**：基本面低频阶梯、两融只覆盖约 3,000+ 只（非全市场 5,500）
   ⇒ **保留 NaN 交给 LGBM 原生分桶**，**禁全局均值填充**。

## 5. 当前在跑（**不要重复启动**）

服务器上 `_chain.sh`（detached，**host 关机不影响**）：
```
/mnt/data/siping/runs/etf_rotation_results/v4/_chain.sh
  → build_panel.py   日志 build_panel.log
  → v4_route_a_probe.py --out-dir .../v4/route_a   日志 route_a_probe.log
  → _chain.log（阶段与返回码）
```
- 因子面板：`<DATASET_ROOT>/v4/etf_factors.csv`（长表 `date,code,factor,factor_z,…,composite_z`）
  ＋ `<DATASET_ROOT>/v4/stock_factors.csv`
- 路线 A 产物：`<RESULTS_ROOT>/v4/route_a/`（`route_a_report.md` / `per_fold.csv` /
  `oos_grid_v4.csv` / `rank_ic.csv` / `summary.json` / `oos_nav_<mode>_lam<lam>.csv`）

## 6. 接手步骤（按序）

### 第 1 步：核验路线 A
1. 读 `_chain.log` / `route_a_probe.log`（**sleep + tail，别高频轮询**）。
2. **λ=0 硬自证**：探针比对 V2 冻结件 `v2/_walkforward_ext2018/oos_grid.csv` 冠军臂
   （`pure_E_native,2,off`）8 个指标 ＋ 逐折 5 折，`max|Δ| ≤ 1e-9`；**对不上 ⇒ raise 停**。
3. 三条验收线判定见 `route_a_report.md`。
4. 自证不过 ⇒ **先查因**（行情面板 / 口径 / 因子列名），**只许改 V4 侧**，重跑。

### 第 2 步：路线 B（S 层重训）
- 新建 `v4/handler_v4.py`（S 层宽表 = Alpha158 + 基本面/资金流列）、
  `v4/train_s_v4.py`（**照抄 V2 `train_s.py` 口径**，**不 import** V2 可执行模块 ⇒ 复刻常量与切分）。
- 训练 universe = `csi300`（2016-2023 union 601 只）。
- 沿用 **2019–2023 五折滚动前推 + 25 交易日 Embargo**（照抄 `v2/splits.py` 口径）。
- 🔴 **绝不触碰 2024 年起的单盲段**（`config_v2.TEST = ("2024-01-01","2026-11-03")` 已消耗）。
- 产物落 `<RESULTS_ROOT>/v4/route_b/`。
- **成对检验**：S 层 RankIC 必须与 V2 同口径对照（V2 基线：验证集截面 RankIC **0.072281**、t=**4.22**、n=**46**）。
  **不许只看单边数字**。

### 第 3 步：收尾
- 详细报告 → `manu/report/v4_report_20261203.md`（路线 A/B 各自结论 ＋ 三条验收逐条判定 ＋ 偏离披露）。
- memory 四层回写：`manu/memory/memory.md`、`memory_compact.md`、`.slim_memory.md`、`rules.md`（**写前重读**）。
- `manu/docs/VERSIONS.md` 补 V4 行（状态四态）。
- `bash manu/tools/sync_to_server.sh`（**禁 `--delete`**）＋ 双端 md5 逐个核对。
- `python3 manu/tools/regen_fingerprint_table.py`；回归（带 `[MEMORY-MD5]` 头）；
  `python3 manu/tools/check_artifact_placement.py`。

## 7. 已定口径（**别改**）

1. **凸组合为主口径** `(1-λ)·z_base + λ·z_F`（λ=0 与 V2 逐位一致）；`additive`（文档原式）作稳健性对照。偏离已披露。
2. **因子必须走同一份 W**（与 `E=W×S` 同构）⇒ 板块内同向的成分股因子相加、噪声被稀释。
3. **W 是 2026-11-04 单快照** ⇒ 前视偏差，但**对照臂与实验臂完全相同** ⇒ 不构成不公平，已披露。
4. **拥挤度用成交额分位代理换手率分位**（接口被屏蔽），已披露。
5. **路线 A 不重训 S 层** ⇒ 复用 `<RESULTS_ROOT>/v2/_walkforward/stock_scores_v2_wf{1..5}_ablate_roc5.csv`。
6. **综合分唯一事实源 = `config_v4.FACTOR_WEIGHTS`**（`val_score`/`sue`/`roe_delta` 等权，
   `margin_flow` 权重 **0**，因两融只覆盖约 3,000+ 只 ⇒ 覆盖率风险，先只作披露列）；
   面板侧产出 `composite_z`（**已扣拥挤度惩罚**），**探针只读不重算**（避免口径漂移）。

---

## 8. 🔴 路线 B 的 E 层口径 —— 已备好工具（第三段直接用）

`manu/tools/v4_route_a_probe.py` 新增 **`--scores-template`**（可含 `{fid}` 占位；**默认空 = 原行为不变**）：
把探针的 λ=0 一臂换成**任意 S 层分数来源** ⇒ 用**同一套 E=W×S 口径**算出该臂的 ETF 20 日 RankIC
（这正是验收① 对路线 B 的真口径）。

```bash
cd /tmp/pycharm_project_3b68a403
L=/mnt/data/siping/runs/etf_rotation_results/v4
# ① 路线 B 的 exp 臂（已重训 + 4 列 V4 因子）在 2019–2023 五折上的 E 层 20 日 RankIC
setsid nohup /home/huangzhe/anaconda3/envs/ql/bin/python manu/tools/v4_route_a_probe.py \
  --folds 1,2,3,4,5 --lambda-grid 0 --modes convex \
  --scores-template "$L/route_b/stock_scores_v4_wf{fid}_exp.csv" \
  --out-dir "$L/route_b_elayer/exp" > "$L/_elayer_exp.log" 2>&1 < /dev/null &
# ② control 臂（只 Alpha158）同样跑一遍 ⇒ 与冻结基准逐位一致 ⇒ 证明「换了 S 层分数后 E 层口径没漂」
setsid nohup /home/huangzhe/anaconda3/envs/ql/bin/python manu/tools/v4_route_a_probe.py \
  --folds 1,2,3,4,5 --lambda-grid 0 --modes convex \
  --scores-template "$L/route_b/stock_scores_v4_wf{fid}_control.csv" \
  --out-dir "$L/route_b_elayer/control" > "$L/_elayer_control.log" 2>&1 < /dev/null &
```

🔴 **分数文件名必须对得上**：`train_s_v4.py` 产出的逐折分数叫 `stock_scores_v4_wf{fid}_{arm}.csv`
（`val` 折是 `stock_scores_v4_val_{arm}.csv`）⇒ 跑之前先 `ls $L/route_b/ | grep stock_scores` 确认。

⚠️ **本机（本机）那份 `v4_route_a_probe.py` 曾有 `_ETFB = _HERE.parent` 的路径 bug**
（会指到 `manu/` 而不是 `manu/etf_rotation/` ⇒ `import attribution` 直接崩），
现已修成 `_HERE.parent / "etf_rotation"` 并同步到服务器。
