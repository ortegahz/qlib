# v8 Phase 1 数据探针报告（cn_data 实测）

> 日期：2026-12-10 ｜ 执行机：**服务器** `192.168.99.40:32222`（工程根 `/tmp/pycharm_project_3b68a403`，env `ql`，Py3.12.16 / qlib 0.9.8）
> 取证脚本：`manu/etf_rotation/v8/probes/probe_cn_data.py`（只读）｜ 产物：`/mnt/data/siping/runs/etf_rotation_results/v8/probe_cn_data.json`
> 🔴 隔离纪律：本轮**未 import / 未读 / 未写** `manu/etf_rotation/v5|v6` 的任何文件。

## 0. 结论速览（机器判定，8/8 通过）

| 事实 | 判定 | 关键证据 |
|:--|:--:|:--|
| q1 `close/open/high/low/vwap = 后复权`（上市首日归一 1.0） | ✅ | 6 只探针标的**全历史首根 close 全部 = 1.0**（max dev = 0.0） |
| q1 `adjclose = close × 每只常数`（冗余 ⇒ v8 禁用） | ✅ | 每只标的 `adjclose/close` 的变异系数 ≤ **4.4e-8**；而 `adjclose/factor` 的 CV ≥ **0.197** ⇒ adjclose **既不是** close×factor 也**不是** close/factor |
| q1 `factor = close / 未复权价`（随分红送转跳变） | ✅ | factor 的 CV 0.012~0.206（随时间变）；`close/factor` 从 16.07 → 10.26（SH600000，2015→2026）＝真实未复权价 |
| q2 `volume = 手（100 股），amount = 千元（被 factor 缩放）` | ✅ | `amount/volume/close` 中位数 **0.1000115**（相对偏差 1.15e-4，float32 存储精度）；`amount/volume/vwap` = 0.1000000 |
| q2 恒等式 `amount/volume ≈ 0.1 × close` | ✅ | p01/p50/p99 = 0.09716 / 0.10001 / 0.10322（1e-3 相对容差内） |
| q3 **停牌 = 行存在但 OHLC 全 NaN** | ✅ | 2024-2026 窗口 60 只标的：真实行 35,475，其中全 NaN 行 **166（1/213）**；2020 全年窗口：8,496 行中 **15（1/566）** |
| q3 **上市区间内「缺行」= 0** | ✅ | 两个窗口 `missing_inside_listed_range = 0`；缺行只出现在**未上市 / 已退市**区间（文件里根本没有那段记录） |
| 🔴 q3 与冻结契约 `config_v8.SUSPENSION_IS_MISSING_ROW = True` **冲突** | ⚠️ 待拍板 | 见 `2.3 与 `4.5（可交易判定不受影响，受影响的只是**归因标签**） |

## 1. 数据源清单（实测）

| 项 | 实测值 |
|:--|:--|
| 路径 | `/mnt/data/siping/datasets/manu/etf_rotation/datasets/qlib/cn_data`（另有 `cn_data_live`，日历到 2026-12-04） |
| 体积 | **850 MB**（`du -sh` 实测） |
| 目录 | `calendars/`、`features/`、`instruments/` |
| 交易日历 | **2000-01-04 → 2026-12-01，共 6521 个交易日** |
| 标的清单 | `instruments/all.txt` = **6178 行**，格式 `symbol<TAB>start_date<TAB>end_date`，**含退市股**（⇒ 无幸存者偏差） |
| 字段（`features/<symbol>/`） | `adjclose / amount / change / close / factor / high / low / open / volume / vwap` 的 `.day.bin`（float32） |
| 记录粒度 | 每标的**一支**二进制文件（定长记录），⇒ 上市前 / 退市后**根本没有记录**（这才是「缺行」的来源） |

## 2. 三条实测结论（附证据）

### 2.1 q1 复权语义

- **`close/open/high/low/vwap = 后复权，上市首日归一 1.0**（探针：SH600000 / SZ000001 / SZ300001 / SH688001 / BJ430047 / SH601398，取 `cal[0]` 起的全历史首根 K 线）⇒ 6/6 首根 close **恰为 1.0**。
- **`adjclose = close × 每只常数`** ⇒ `adjclose/close` 的 CV ≤ 4.4e-8（float32 精度级）。常数逐标的为：SH600000 **25.57**、SZ000001 **396.20**、SZ300001 **44.00**、SH688001 **55.50**、BJ430047 **16.95**、SH601398 **3.28**。⇒ **冗余字段，v8 禁用**（`config_v8.ADJCLOSE_FORBIDDEN = True`）。
- **`factor = close / 未复权价`** ⇒ `close/factor` = 未复权价（SH600000：2015 年 16.07 → 2026 年 10.26），factor 随分红送转跳变（CV 0.012~0.206）。
- ⇒ **收益率 / 标签 / 涨跌停比值一律用后复权价**；**价格水平判断**（如「股价 > 50 元买不起一手」）必须用 **未复权价 = close / factor**。
- ⇒ **`change` 禁用**（未复权涨跌幅，含除权跳空）；**`adjclose` 禁用**。

### 2.2 q2 volume / amount 单位

| 量 | 实测中位数 | 结论 |
|:--|:--:|:--|
| `amount / volume / close` | **0.1000115**（rel dev 1.15e-4） | `amount/volume ≈ 0.1 × close` |
| `amount / volume / vwap` | 0.1000000 | 同上（vwap 与 close 同空间） |
| `(amount/factor) / volume / (close/factor)` | 0.1000115 | 恒等式在**未复权空间**同样成立 |
| `volume` | 1,555,325 | **手**（100 股，未复权） |
| `amount` | 495,052.94 | **千元**（且被 factor 缩放） |

⇒ **真实成交额（千元，未复权空间）= `amount / factor`**（`config_v8.TURNOVER_KYUAN_EXPR`）；
⇒ 成交额恒等式在 float32 下只能到 ~1e-4 ⇒ **判定容差取 1e-3 相对**，不许用 `==` 硬等。

### 2.3 q3 停牌表示 🔴（与冻结契约冲突，必须拍板）

| 窗口 | 样本 | 真实行 | **上市区间内缺行** | 上市区间外缺行（未上市/已退市） | 全 NaN OHLC 行 |
|:--|:--:|--:|--:|--:|--:|
| 2024-01-02 ~ 2026-12-01 | 60 只 | 35,475 | **0** | 6,825 | **166（1/213）** |
| 2020-01-02 ~ 2020-12-31 | 60 只 | 8,496 | **0** | 6,084 | **15（1/566）** |

- 真实停牌实例：**SH600375 @ 2024-03-29**（上市区间 2003-04-01 ~ 2026-12-01，**行存在、OHLC 全 NaN**）；另有 SZ002087 于 2024-04-30 起连续多日全 NaN。
- **结论**：cn_data 的停牌表示是「**行存在但 OHLC 全 NaN**」；「**缺行**」只发生在**未上市 / 已退市**区间（该标的的二进制文件里没有那段记录）。
- 🔴 **与冻结契约的差异**：`config_v8.py` 第 7 节写的是「停牌 = 数据源**不返回该日行**（缺行）；另有极少数 NaN-OHLC 行（样本 1/3950）」。实测**上市区间内缺行 = 0**，且 NaN 行频率是 **1/213 ~ 1/566**，比契约里的 1/3950 高 **约 7~18 倍**。
- ⇒ **可交易判定不受影响**（缺行与 NaN 行都判不可交易）；受影响的只有**归因标签**：真实数据里 `suspended_missing_row` 基本不会触发，`nan_ohlc` 事实上承担了「停牌」标签。
- ⇒ **待父方拍板**：契约停牌口径是否改成「缺行 **或** NaN-OHLC 行」。**`config_v8.py` 是冻结契约，本轮未改。**

## 3. 三大缺口（显式披露，不许假装已处理）

| # | 缺口 | 后果 | 本轮处置 |
|:--|:--|:--|:--|
| 1 | **无「个股 → 行业」映射**（只有申万一级行业**指数**日线 31 个码） | 无法做行业中性化 | `config_v8.INDUSTRY_MAP_AVAILABLE = False`；中性化只允许 **degraded**（截面去均值 + rank z-score）并**三处披露** |
| 2 | **无股本** | 无市值、无真实换手率、无对数市值 | `config_v8.SHARES_OUTSTANDING_AVAILABLE = False`；换手用 `amount` 代理因子 |
| 3 | **无 ST / *ST / 退市整理期状态** | 无法剔除 ST、无法施加 ST 5% 涨跌停 | `config_v8.ST_STATUS_AVAILABLE = False`；可交易池**不剔除 ST**，并在 `universe_summary()` 返回 `st_filter_applied=False` + 披露文本 |

## 4. 口径差披露（需求书 vs 实算 / vs 数据现实）

### 4.1 摩擦成本：**0.202% ≠ 约 0.18%**
分项实算：买入 = 佣金 0.025%（最低 5 元）+ 过户费 0.001% + 滑点 0.05% = **0.076%**；卖出 = 佣金 0.025%（最低 5 元）+ 印花税 0.05%（仅卖出）+ 过户费 0.001% + 滑点 0.05% = **0.126%**；双边合计 **0.202%**（需求书「约 0.18%」是约数 ⇒ **以分项实算为准**）。

### 4.2 标签周期 H 默认 **5**（需求书标题写 3~5，正文写 H=5 ⇒ 默认 5，可配 3~5）。

### 4.3 板块涨跌停阈值补齐 **北交所 30%**（需求书未提，按制度补）；ST 5% 因无状态源**无法施加**。

### 4.4 上市满 **60 个交易日**口径：按 `instruments/all.txt` 的 `start_date` + 交易日历计数，**上市当日算第 1 个交易日**。

### 4.5 停牌口径差异：见 `2.3（🔴 待拍板）。

## 5. PIT 可交易池实现（`v8/data/universe.py`）

| 项 | 实现 |
|:--|:--|
| 输出 | index = MultiIndex(date, symbol)，列 = `tradable(bool)` + `reason(str)` |
| 原因码 | `not_listed_yet` / `delisted` / `listed_lt_60d` / `suspended_missing_row` / `nan_ohlc` |
| 判定优先级 | `not_listed_yet > delisted > listed_lt_60d > suspended_missing_row > nan_ohlc`（结构性事实 → 政策性剔除 → 数据质量缺陷） |
| 缺行判定 | 用 **`source.fetch()`（只含真实存在的行）**，**不是** `fetch_reindexed()` 的 NaN 补齐（否则停牌与未上市分不开） |
| NaN 判定 | OHLC **任一** 为 NaN ⇒ 不可交易 |
| ST 披露 | `ST_FILTER_APPLIED = False` + `ST_DISCLOSURE`（非 ST 标的**未剔除**、ST 5% **未施加**） |
| 规模提示 | 全市场一次构建 ≈ 6178 × 6521 ≈ **4030 万行**（GB 级内存）⇒ 全市场构建必须**按日期分片**（建议按年/季切片逐片落盘再合并）；本轮**未做**（未授权全量数据） |

## 6. Mock 自检（`v8/probes/selfcheck_mock.py`，无真实数据环境也能跑）

    python manu/etf_rotation/v8/probes/selfcheck_mock.py     # 退出码 0 = 全过

| 指标 | 实测 |
|:--|--:|
| 面板规模 | 16,104 行 / 40 只 / 420 个交易日（2020-01-02 ~ 2021-08-11） |
| 两次构造逐字节一致 | **true**（1,075,200 B 完全相同） |
| `amount/volume/close` 中位数 | **0.1** |
| 缺行数（停牌） | **696** |
| NaN-OHLC 行数 | **4** |
| 可交易池 | 可交易 13,751 / 16,800 = **81.85%**；not_listed_yet 422、delisted 216、listed_lt_60d 2,360、suspended_missing_row 47、nan_ohlc 4 |

## 7. 复现命令（服务器，`ql` env）

    cd /tmp/pycharm_project_3b68a403
    /home/huangzhe/anaconda3/envs/ql/bin/python manu/etf_rotation/v8/probes/probe_cn_data.py
    /home/huangzhe/anaconda3/envs/ql/bin/python manu/etf_rotation/v8/probes/selfcheck_mock.py
    /home/huangzhe/anaconda3/envs/ql/bin/python -m pytest \
      manu/etf_rotation/v8/tests/test_config.py manu/etf_rotation/v8/tests/test_data.py -q

本地同步（md5 双侧比对）：`bash manu/tools/sync_to_server.sh <路径…>`
