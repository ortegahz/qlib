# V5 阶段 2 模块契约（唯一真值，2026-12-04）

> 🔴 **所有口径常量只在 `manu/etf_rotation/v5/config_v5.py`**；各模块**只许 import**，不许写死数字。
> 🔴 **V2 零改动**：任何模块**不许** import `v2/`（隔离探针 B1 会断言）。
> 🔴 **产物只落 v5 子根**：数据 `<DATASET_ROOT>/v5/features/`；产物 `<RESULTS_ROOT>/v5/stage2/`。
> 🔴 **禁止落 /tmp**（违反 rules.md §十六 痕迹清零 ⇒ 落点闸门红）。

---

## 0. 模块归属（并行开发，互不重叠）

| 模块 | 目录 | 职责 | 产物 |
|---|---|---|---|
| A 特征引擎 | `v5/features/` | 面板 → 日频特征表（含标签） | `<DATASET_ROOT>/v5/features/features_daily.csv` + manifest |
| B 回测引擎 | `v5/execution/` | 目标权重 → 真实摩擦撮合 → 净值/交易/指标 | 内存对象（由 C 落盘） |
| C 打分与编排 | `v5/arms/` + `v5/report/` | 四臂打分 + 五折编排 + 报告渲染 | `<RESULTS_ROOT>/v5/stage2/**` |
| D 守卫 | `v5/tests/` + `v5/probes/` | 无前视 / PIT / 摩擦常量 / 隔离 断言 | pytest + 探针 |

---

## 1. 输入事实源

```
<DATASET_ROOT>/v5/etf_native_panel.csv     # 阶段 1 产物（75,597 行 / 44 只 / 2018-01-02~）
列：date, code, open, high, low, close, volume, amount, nav, nav_note,
    shares_sse, listed_date_szse, shares_szse_snapshot, premium_proxy,
    shares_implied, listed_date_source, listed_date, name, bucket, track,
    turnover_rate_calc, shares_source, listed_trading_days, avg_amount_20d, pit_eligible
```

- `pit_eligible` ＝ `listed_trading_days >= 120 且 avg_amount_20d >= 5e7`（**已算好，直接用**）。
- `shares_sse` 只有沪市有值（深市 NaN）；`shares_implied` 全空（官方换手率未取到）。
- `volume` 单位＝**手**（100 股），`amount` 单位＝**元**。
- 面板 `date` 是**并集**：37 只止于 2026-11-10，7 只回溯品种延到 2026-12-04 ⇒ **OOS 窗（2019-2023）不受影响**，但做截面时必须按「当日有数据的代码」取集合。

---

## 2. 模块 A：特征引擎（`v5/features/`）

### 2.1 文件
`build_features.py`（主入口）＋ `feature_sets.py`（截面 Rank 工具）。

### 2.2 输出 schema（`features_daily.csv`，按 `date, code` 升序）

| 列 | 定义 |
|---|---|
| `date`, `code`, `name`, `bucket`, `track` | 透传 |
| `is_qdii`, `is_sz`, `is_defensive` | 由 `config_v5.is_qdii/is_sz/is_defensive` 派生 |
| `open`, `close`, `volume`, `amount`, `nav`, `shares_sse` | 透传（供撮合与门控用） |
| `pit_eligible`, `listed_trading_days`, `avg_amount_20d` | 透传 |
| `prem_raw` | **同日配对** `close_d/nav_d - 1`（小数，非 %） |
| `prem_used` | 因果滞后后的溢价率：国内 `prem_raw` 前移 **1** 个交易日；QDII 前移 **2** 个交易日（**按该代码自身序列前移**） |
| `iopv_prem_5d` | `prem_used` 近 5 交易日均值 |
| `iopv_prem_z20` | `prem_used` 近 20 交易日 z-score（`(x-mean)/std`，std=0 ⇒ NaN） |
| `share_chg_5d`, `share_chg_20d` | `shares_sse` 的 5/20 交易日变化率 `(s_t/s_{t-k} - 1)`；**深市恒为 NaN** |
| `turnover_crowding` | `MA5(volume)/MA60(volume)`（**无量纲**，44 只全可算） |
| `mom_20`, `mom_60`, `mom_120` | `close_t/close_{t-k} - 1` |
| `mom_accel` | `mom_20 - mom_60` |
| `vol_price_corr_20` | 近 20 交易日 `corr(Δclose, Δvolume)` |
| `rsv_60` | `(close - low_60)/(high_60 - low_60)`（60 日高低） |
| `realized_vol_20` | 近 20 交易日日收益标准差 × `sqrt(252)` |
| `ma60`, `above_ma60` | `MA60(close)` 与 `close > ma60` 布尔 |
| `label_fwd_ret` | `mean(close[t+15..t+25]) / close[t] - 1`（**交易日偏移**，t+15..t+25 共 11 天窗口均价） |
| `label_rank` | 同一 `date` 内 `label_fwd_ret` 的截面 pct rank（`[0,1]`，NaN 保留）＝ V2 `CSRankNorm` 同口径 |

### 2.3 硬规则
1. **只用 `<= t` 的数据算特征**（`label_*` 除外，它天然用未来数据，由 embargo 隔离）。
2. `prem_used` 的滞后**必须**是「该代码自身序列上的前 k 个交易日」，不是自然日。
3. `share_chg_*` 深市**必须 NaN**（不许填 0、不许用快照反推）。
4. 滚动窗口**按交易日计**（用该代码自身序列的 `shift`/`rolling`，不做日历对齐）。
5. 写 manifest：行数/代码数/日期范围/各列非空率/md5。

### 2.4 `feature_sets.py` API
```python
def cs_rank(df: pd.DataFrame, cols: Sequence[str], fill: float = C.RANK_NEUTRAL_FILL) -> pd.DataFrame
# 同一 date 内对 cols 做 pct rank（[0,1]）；NaN → fill（默认 0.5）
```

---

## 3. 模块 B：回测引擎（`v5/execution/`）

### 3.1 文件
`engine.py`（撮合 + 净值 + 指标）＋ `gates.py`（门控与市场状态）。

### 3.2 输入
```python
targets: pd.DataFrame   # [signal_date, code, weight]  目标权重（占净值比，和 ≤ 权益上限；其余为现金）
feat:    pd.DataFrame   # 特征表（提供 open/close/volume/is_qdii/is_defensive/above_ma60/prem_raw）
```

### 3.3 撮合口径（**必须逐条实现，守卫会断言常量**）
- 成交日 ＝ 信号日 `t` 的**下一个交易日**（`EXECUTION_OFFSET_DAYS=1`），成交价 ＝ 该日 `open`。
- 单边滑点 `SLIPPAGE_BP=5bp`：买 `price×(1+0.0005)`；卖 `price×(1-0.0005)`。
- 佣金（单边）＝ `max(COMMISSION_MIN=5.0, amount×COMMISSION_RATE=0.000232)`。
- 股数＝**100 股向下取整**（`LOT_SIZE`）。
- **单笔成交金额 < 2500 元 ⇒ 跳过该笔**（`MIN_TRADE_AMOUNT`）。
- 现金不计息；无杠杆；不许卖空。
- 逐日盯市用 `close`；净值序列 = 现金 + 持仓市值。

### 3.4 门控（`gates.py`）
```python
def market_state(feat: pd.DataFrame, date: str, score: pd.Series) -> dict
# 返回 {breadth, dispersion, low_snr, equity_cap, hold_buffer}
```
- `breadth` ＝ 当日 **A 股权益池**（`is_defensive=False 且 is_qdii=False`）中 `above_ma60` 为真的占比。
- `dispersion` ＝ 当日截面 `score` 的标准差；分位阈值取**滚动 252 交易日**历史的 25% 分位（防前视）。
- `low_snr` ＝ `breadth < 0.30 且 dispersion < 阈值`。
- `low_snr=True` ⇒ `equity_cap=0.20`、`hold_buffer=4`；否则 `0.80` / `2`。

### 3.5 引擎 API
```python
@dataclass
class EngineResult:
    nav: pd.DataFrame      # [date, nav, cash, position_value, n_positions]
    trades: pd.DataFrame   # [signal_date, exec_date, code, side, shares, price, amount, commission, skipped_reason]
    metrics: dict          # 见 §5

def run_backtest(targets: pd.DataFrame, feat: pd.DataFrame, cfg=None) -> EngineResult
```

---

## 4. 模块 C：打分与编排（`v5/arms/` + `v5/report/`）

### 4.1 四臂（特征集取 `C.ARM_FEATURE_SETS`）
| 臂 | 特征集 | 打分 |
|---|---|---|
| `arm0` | 6 个（无 share_chg） | 规则线性：各特征截面 pct rank **等权平均** |
| `arm1` | 8 个（+share_chg_5d/20d） | 同上（深市 share 特征经 `cs_rank` 填 0.5） |
| `arm2` | 同 arm1 | **Ridge**：强 L2（`alpha` 网格取 `[1e2, 1e3, 1e4]` 里训练段内 valid 最优），训练标签＝`label_rank` |
| `arm3` | 同 arm1 | **LightGBM**：`max_depth=2`、`min_child_samples>=100`、`n_estimators<=200`、`learning_rate<=0.05`，标签同上 |

### 4.2 五折编排（`v5/arms/walkforward.py`）
- 折定义逐字取 `C.WALK_FORWARD_FOLDS`；**训练末样本日由 embargo 倒推**：
  `train_end_effective = 训练段内最后一个「label 窗口末端 ≤ oos_start - 1 个交易日」的信号日`（标签绝不跨界）。
- 每折：`arm0/arm1` 不需训练（规则）⇒ 直接在 OOS 打分；`arm2/arm3` 用该折训练段拟合后预测 OOS。
- 选股：按 `score` 降序取 `top_k`；已持有且仍在 `top_k + hold_buffer` 内 ⇒ 继续持有（降换手）。
- 权重：`equity_cap` 内**等权**分配给选中席位；`LOW_SNR_CHOP` 时释放的仓位可配置**避险资产**（黄金/国债，须自身 `above_ma60`），否则留现金。
- 产物：`stage2/armX/foldK/{targets.csv, nav.csv, trades.csv, metrics.json}` ＋ `stage2/summary.csv` ＋ `stage2/stage2_report.md`。

### 4.3 报告（`v5/report/render_stage2.py`）
必须输出**每臂**：年化收益、夏普比率、最大回撤、2023 单年收益、年化换手（**单边 0.5×Σ|Δw| 与双边 Σ|Δw| 都给**）、交易笔数、被跳过的微调笔数；并与 **V2 冻结基线**（夏普 `0.6412`、最大回撤 `-32.29%`、2023 `-19.87%`、年化换手 `14.10`／2023 `19.73`）及验收红线（夏普 ≥0.90、MDD ≤-16.0%、2023 ≥-8.0%、年化双边换手 <12.0）并列成表。

---

## 5. 指标定义（`metrics`）

| 键 | 定义 |
|---|---|
| `cagr` | `(nav_end/nav_start)^(252/交易日数) - 1` |
| `sharpe` | 日收益均值/标准差 × `sqrt(252)`（rf=0） |
| `mdd` | 日净值序列的最大回撤（负值） |
| `ret_2023` | 2023 年内净值首末比 - 1 |
| `turnover_one_side_annual` | `Σ(0.5×Σ|Δw|) × 252/20`（对齐 V2 单边定义） |
| `turnover_two_side_annual` | `Σ(Σ|Δw|) × 252/20` |
| `n_trades`, `n_skipped_small` | 成交笔数 / 因 <2500 元被跳过的笔数 |

---

## 6. 守卫必测（D 模块）

1. **无前视**：特征列只用 `<= t`；`prem_used` 滞后 1/2；标签窗口不跨界（embargo 25）。
2. **PIT**：选股只用 `pit_eligible==True`。
3. **摩擦常量**：`5.0 / 0.000232 / 100 股 / 5bp / 2500` 与 `config_v5` 逐字一致，且引擎实际用到。
4. **深市 share 特征恒 NaN ⇒ Rank 填 0.5**。
5. **QDII 溢价 >1.5% 禁买**；**MA60 门控**对风险资产生效。
6. **LOW_SNR_CHOP** 触发时 `equity_cap=0.20`、`hold_buffer=4`。
7. **V2 冻结 md5 零漂移**（沿用阶段 1 的 97 条清单）。
8. **2024-01-01 起的数据一律不许进训练/回测**。
