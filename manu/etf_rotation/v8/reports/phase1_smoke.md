# v8 Phase 1 全链路冒烟报告（真实 cn_data 子集）

> 日期：2026-12-10 ｜ 执行机：**服务器** `192.168.99.40:32222`（工程根 `/tmp/pycharm_project_3b68a403`，env `ql`，Py3.12.16 / qlib 0.9.8）
> 脚本：`manu/etf_rotation/v8/probes/smoke_phase1.py`（只读真实数据）｜ 产物：`/mnt/data/siping/runs/etf_rotation_results/v8/smoke_phase1.json`（+ 同目录 `.log`）
> 🔴 隔离纪律：本轮**未 import / 未读 / 未写** `manu/etf_rotation/v5|v6` 的任何文件。
> 🔴 **全量未跑、未授权**：本轮只跑 300 只子集（`full_run=false` / `full_run_authorized=false` 已写进产物 JSON）。
> 🔴 仓库里**零数据件**：JSON / log 全部落 `/mnt/data`。

## 0. 结论速览

| 项 | 实测值 |
|:--|:--|
| 子集规模 | **300 只**（固定种子 `seed=20261210`，分板块配额 main 120 / 创业板 45 / 科创板 45 / 北交所 90） |
| 窗口 | 2023-01-02 ~ 2026-12-01（**947 个交易日**；全量日历 6,521 个交易日） |
| 面板行数 | **284,100** 行（= 947 × 300） |
| 全链路耗时 | **316.4 s**（含四阶段；墙钟 322.1 s，**在 10 min 硬截止内**） |
| 可交易率 | **77.78%**（220,969 / 284,100） |
| 🔴 契约对齐 | `suspended_missing_row` 命中 **0** 次、`nan_ohlc` 命中 **559** 次 ⇒ 停牌确实由 NaN-OHLC 行承担（与第 8 节新契约一致） |
| 因子 | **29** 个，全部非全 NaN；平均覆盖率 **75.75%**（最低 `ivol_60` 63.57%） |
| 中性化 | `mode=degraded`，**降级披露捕获 1 条**（`NeutralizeDegradedWarning` + `attrs["neutralize_report"]`） |
| 标签 | `h=5`，覆盖率 **79.01%**（NaN 率 20.99%） |
| 全量成本外推 | 线性外推 **747.7 min（12.5 h）**，且 neutralize 阶段**超线性** ⇒ 真实值更高（见 §4） |

## 1. 抽样口径（可复现）

- 数据源：`/mnt/data/siping/datasets/manu/etf_rotation/datasets/qlib/cn_data`（6,178 个标的，含退市股）。
- 先按「上市区间与窗口有交集」过滤 ⇒ 5,988 只入选池；再按 `config_v8.board_of()` **分板块分层抽样**（配额 main 0.40 / 创业板 0.15 / 科创板 0.15 / 北交所 0.30），配额吃不满时按代码序补齐。
- 抽样用 `numpy.random.RandomState(seed)`，**seed=20261210 固定** ⇒ 同 seed 可复现同一批标的。
- 🔴 抽样是**子集口径**，不是随机无偏样本（北交所配额 30% 明显高于其全市场占比 10%）⇒ 覆盖率类数字**不能**直接外推到全市场。

## 2. 四阶段实测（耗时 / 行数 / 覆盖率 / NaN 率）

| 阶段 | 耗时 | 行数 | 覆盖率 | NaN 率 | 备注 |
|:--|--:|--:|--:|--:|:--|
| ① universe | **2.4 s** | 284,100 | 可交易 220,969（**77.78%**） | — | 原因码：`not_listed_yet` 45,172／`delisted` 11,741／`listed_lt_60d` 5,659／**`suspended_missing_row` 0**／`nan_ohlc` 559 |
| ② factors | fetch 2.3 s + compute **6.9 s** | 284,100 | 平均 **75.75%**（min 63.57% `ivol_60`，max 79.56%） | 24.25% | 29 因子**无一全 NaN**；覆盖缺口主要来自未上市/退市/停牌行 |
| ③ neutralize（degraded） | **307.0 s** | 284,100 | 75.75%（与输入同） | 24.25% | `degraded=True`、`industry_applied=False`、`log_mktcap_applied=False`、缺行业标签 300 只、缺对数市值 300 只；**降级披露捕获 1 条** |
| ④ labels（h=5） | **0.04 s** | 284,100 | **79.01%** | 20.99% | `y(T)=open(T+1+h)/open(T+1)−1`，尾部算不出来的行记 NaN |

> ③ 阶段占全链路 **97%**（307.0 / 316.4 s）——瓶颈在 `features/neutralize.py` 的**逐日 × 逐列 pandas `.loc` 赋值**（947 × 29 = 27,463 次），与数据量弱相关、与面板宽度强相关。

## 3. 契约修正后的口径对齐（本次修正的实测佐证）

`config_v8.py` 第 8 节已按 `probe_cn_data.py` 实测改成「停牌 = **行存在但 OHLC 全 NaN**；缺行 = 未上市/已退市」
（`SUSPENSION_REPRESENTATION="nan_ohlc_row"`、`SUSPENSION_IS_MISSING_ROW=False`）。本轮子集数据独立复核：

- `suspended_missing_row` 命中 **0** 次 ⇒ 上市区间内确实没有缺行（与探针结论一致）；
- `nan_ohlc` 命中 **559** 次 ⇒ 停牌标签实际由 NaN-OHLC 行承担；
- 两种表示都判不可交易 ⇒ **可交易率 77.78% 不受契约修正影响**（修正只改「标签归属」，不改判定）。

## 4. 全量成本外推（🔴 全量未跑、未授权）

- 外推口径：按**面板格子数**线性缩放 —— 子集 284,100 格（300 × 947）→ 全量 40,295,138 格（**6,178 × 6,521**），**scale ×141.8**。

| 阶段 | 子集耗时 | 线性外推（全量） |
|:--|--:|--:|
| universe | 2.4 s | ≈ 344 s（5.7 min） |
| factors | 6.9 s | ≈ 977 s（16.3 min） |
| neutralize | 307.0 s | ≈ 43,532 s（**12.1 h**） |
| labels | 0.04 s | ≈ 5 s |
| **合计** | **316.4 s** | **≈ 44,863 s = 747.7 min（12.5 h）** |

> 🔴 **该外推是下界，不是预测**：neutralize 阶段的单次 `.loc` 赋值代价随面板宽度上升 ⇒ 该阶段对全量是**超线性**；
> 全量跑之前应先把 `features/neutralize.py` 改成「按列向量化 / 分块写入」再测，否则 12.5 h 这个数会被显著低估。
> 🔴 本轮**未跑全量**（未授权），以上全部是子集实测 + 线性外推。

## 5. 资源自检（服务器，前 / 后）

| 时点 | 时间 | MemAvailable | load (1/5/15) | 核数 | swap used |
|:--|:--|--:|--:|--:|--:|
| 跑前 | 12:46:42 | **74,989 MB** | 42.40 / 41.60 / 40.29 | 80 | 8,186 MB |
| 跑后 | 12:52:36 | **80,809 MB** | 15.24 / 28.85 / 35.61 | 80 | 8,186 MB |

- 起活方式：`setsid nohup timeout 600 ...`（墙钟硬截止 10 min），`OMP_NUM_THREADS=MKL_NUM_THREADS=OPENBLAS_NUM_THREADS=4`，**单进程**、未并行起第二个重活；
- 跑前另有他人 python 作业在跑（load 42/80）⇒ 本轮只占 1 进程 × 4 线程，未挤占、未 kill 任何远端进程。

## 6. 复现命令

```bash
# 1) 同步（本地 → 服务器，md5 双侧比对）
cd "$(git rev-parse --show-toplevel)" && bash manu/tools/sync_to_server.sh manu/etf_rotation/v8

# 2) 冒烟（服务器；墙钟硬截止 10 min；产物落 /mnt/data）
ssh -F /dev/null -p 32222 huangzhe@192.168.99.40 \
  'cd /tmp/pycharm_project_3b68a403 && \
   OMP_NUM_THREADS=4 MKL_NUM_THREADS=4 OPENBLAS_NUM_THREADS=4 \
   setsid nohup timeout 600 /home/huangzhe/anaconda3/envs/ql/bin/python \
     manu/etf_rotation/v8/probes/smoke_phase1.py \
     --out /mnt/data/siping/runs/etf_rotation_results/v8/smoke_phase1.json \
     > /mnt/data/siping/runs/etf_rotation_results/v8/smoke_phase1.log 2>&1 < /dev/null &'

# 3) 回归（服务器）
ssh -F /dev/null -p 32222 huangzhe@192.168.99.40 \
  'cd /tmp/pycharm_project_3b68a403 && /home/huangzhe/anaconda3/envs/ql/bin/python -m pytest manu/etf_rotation/v8/tests -q'
```

实测：pytest → **92 passed in 5.79s**（改契约后仍全绿，断言未放宽）。

## 7. 遗留 / 风险

1. **neutralize 超线性**（§4）：全量跑之前必须先做性能改造，否则成本不可控。
2. **ST 过滤仍未施加**（`ST_STATUS_AVAILABLE=False`）：可交易池里可能含 ST 股，任何对外结论必须显式披露。
3. **中性化是降级口径**：无行业映射、无股本 ⇒ 本轮只做了「截面去均值 + rank z-score」，**未做**行业/市值中性化（`degraded=True`，披露已捕获）。
4. **子集非无偏抽样**（北交所超配）⇒ 覆盖率类数字不可外推到全市场。
5. 契约第 7 节里「停牌 = 缺行」的旧表述已随第 8 节一并修正；`data/universe.py` 只改 docstring，**原因码与判定逻辑一个没动**（`suspended_missing_row` 保留为「上市区间内缺行」的兜底码，实测不触发）。
