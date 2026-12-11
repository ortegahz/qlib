# v8 严格口径重跑：外部数据补齐 ＋ PIT 行业/市值中性化 ＋ ST 过滤 ＋ 真 Exp-3

> 日期：2026-12-10 ｜ 范围：`manu/etf_rotation/v8/`（**仅代码与报告**；数据一律落项目外）
> 🔴 隔离纪律：本轮**不 import / 不读 / 不写** `v5` / `v6`（v5 全部 `.py/.sh` 聚合 md5 仍为 `9e5ab57ca0347eb64bf1000f5af692a3`，`git status` 对 v5/v6 为空）。
> 🔴 授权来源：用户 2026-12-10 拍板（解除 blocked）——数据源授权 / 4 项口径锁定 / v8 提交授权 / rules §十四.196 备注。

---

## 0. 一句话结论

**严格中性化让信号质量确实变好（IC 标准差 −27%、ICIR +33%、胜率 +5.5pp），但费后年化掉 5.4~6.4pp、最大回撤反而恶化约 7pp**——与「剥离微盘/行业暴露后回撤会收窄」的预期**相反**；
且本轮**无法把「中性化本身」与「fail-closed 剔除缺外部数据的行（北交所可交易行 69.9% 被剔）」分开** ⇒ 补齐北交所 / 退市股的行业与股本数据是当前**第一优先未决项**。

---

## 1. 数据补齐（akshare，**只在 `ak` env**）

脚本：`v8/probes/probe_akshare_external.py`（能力取证）＋ `v8/data/fetch_external_akshare.py`（抓取 / 断点续抓 / 落盘）。
产物根：**项目外** `<DATASET_ROOT>/v8/external/`（`/mnt/data/siping/datasets/manu/etf_rotation/datasets/v8/external/`），**仓库内零数据文件**。

| 文件 | 口径 | 来源（实测可用） |
|:--|:--|:--|
| `industry_sw_l1_pit.csv` | **申万一级 PIT**（`行业门类` ＝ 一级；只取标准 `008003` 新 / `008018` 旧） | 巨潮 `p_stock2110`（`stock_industry_change_cninfo`，逐股） |
| `shares_pit.csv` | `总股本` / `已流通股份`（**万股**），PIT 可见性以 **`公告日期`** 为准（不是变动日） | 巨潮 `p_stock2215`（`stock_share_change_cninfo`，逐股） |
| `st_status_pit.csv` | 深市 **ST / \*ST / 退市整理期**区间（简称含 `ST` 或 `退`） | 深交所 bulk `stock_info_sz_change_name("简称变更")`（**带变更日期**） |
| `names_current.csv` + `bulk/*` | 当前代码-简称（沪 / 深 / 北 / 沪深京）＋ 退市名单 ＋ 申万一级**当前快照** | 交易所 / 乐咕乐股 / 巨潮 |
| `manifest.json` | 行数 / md5 / 覆盖率 / 缺口说明 | 本脚本 |

**实测覆盖率**（样本 800 只 × 1,919 交易日 ＝ 1,535,200 行）：

| 项 | 比例 |
|:--|--:|
| 行业 PIT（巨潮逐股） | **64.86%** |
| 行业「当前快照」兜底（**非 PIT**，已标 source） | 9.61% |
| 行业缺失 | 25.53% |
| 股本 PIT | 70.44% |
| ST 源覆盖（**仅深市**） | 33.88% 行 |

**fail-closed 剔除**（strict 模式缺行业或缺 PIT 市值 ⇒ 直接剔除，不静默降级）：
639,561 行（41.66%，其中绝大部分是**上市前**行，本就不可交易）；**可交易行被剔 83,312 行 ＝ 可交易行的 8.8%**。
分板块（可交易行口径）：**北交所 69.86%**、主板 2.84%、创业板 1.89%、科创板 0.00%；791 只可交易标的里 **119 只全行被剔（全部是北交所）**。

### 🔴 数据缺口（必须披露，未伪造）

1. **沪市 / 北交所的历史 ST 区间：akshare 无源**。`stock_info_change_name`（新浪曾用名）**只有名字没有日期**；
   `stock_zh_a_st_em`（东财风险警示板）只有当前名单且本轮被 push2 限流 ⇒ 本轮**只落当前快照**，回测里 ST 过滤**只对深市生效**（样本内 13,958 行判 ST 不可交易）。
2. **北交所 / 已退市标的在巨潮 `p_stock2110` / `p_stock2215` 返回 `total=0`**（实测：`000005` / `600001` / `600260` / `430017` 全部 0 行）
   ⇒ 这些标的**没有** PIT 行业与股本 ⇒ strict 模式只能剔除。
3. **5 个申万一级行业的乐咕乐股成份页取不到**（`801230` 综合 / `801770` 通信 / `801790` 非银金融 / `801950` 煤炭 / `801960` 石油石化，
   报 `No tables found`）⇒ 当前快照兜底少约 299 只成份股（对这些标的只能靠 PIT 或剔除）。
4. 抓取仍在后台续跑（**断点可续**：逐股 JSON checkpoint）——本轮 consolidate 时全市场 6,174 个裸代码已有 industry PIT 1,300 / shares PIT 1,301；
   样本 800 只 **100% 覆盖**。

---

## 2. 口径锁定（用户 2026-12-10 四项，逐条落地）

| # | 锁定口径 | 落地位置 |
|:--|:--|:--|
| 1 | `ivol_60` 市场代理 ＝ **当日可交易全市场等权平均收益率**（不依赖外部指数） | `features/chunked.py::compute_market_return(panel, tradable=)`；`run_phase3_strict.py` 用**全市场 6,172 只**（已剔除指数）＋ 可交易掩码注入 |
| 2 | `embargo` 固定 **7** 个交易日 | `config_v8.EMBARGO_DAYS = H_DAYS + 2 = 7`（未改） |
| 3 | walk-forward ＝ **固定长度滚动 504 日**（非扩张） | `config_v8.TRAIN_DAYS = 504` / `PREDICT_DAYS = 63`（未改） |
| 4 | 特征标准化 ＝ **每日截面内 MAD 去极值 ＋ Z-Score/RankGauss**，不做跨时间滚动 | `features/label.py::winsorize_mad + zscore`、`neutralize` 逐日截面（未改） |

---

## 3. 代码改动（全部在 `v8/`，v5 / v6 零改动）

| 文件 | 改动 |
|:--|:--|
| `data/external.py`（新） | 外部数据读取 ＋ **PIT as-of 对齐**（行业 / 股本 / ST 区间；缺失一律 NaN，**绝不向前/向后外推**） |
| `data/fetch_external_akshare.py`（新） | akshare 抓取（bulk ＋ 逐股）、断点续抓、限流 fail-closed、consolidate ＋ manifest |
| `probes/probe_akshare_external.py`（新） | 接口能力取证（连通性 / 形状 / 字段），结论落 JSON |
| `features/neutralize.py` | `industry_map` / `log_mktcap` **接受 PIT 面板**（`Series(MultiIndex(date, symbol))`）；strict 路径性能改造（同一日期内**按 NaN 掩码缓存设计矩阵** ＋ **位置写入**替代 `.loc` 标签赋值）——与逐列参考实现 **max\|diff\| = 0.0**、NaN 掩码全等 |
| `features/chunked.py` | `compute_market_return(panel, tradable=...)`（不可交易行不参与均值） |
| `backtest/engine.py` | `_industry_map_at(date)`：PIT 行业按**信号日**切片 |
| `backtest/portfolio.py` | strict 只对**本轮新选** fail-closed；**存续持仓**无行业标签不阻断调仓，但归入 `__UNKNOWN__` 桶并**同样受 ≤20% 上限**，写进 `attrs.unknown_industry_holdings` |
| `probes/run_phase3_strict.py`（新） | 严格口径全链（数据 / 因子 / strict 中性化 / walk-forward / 三组消融 / 与基线对比）＋ 拆解开关 `--market-scope` / `--no-st-filter` |
| `tests/test_external_pit.py`（新）＋ `test_portfolio_optimizer.py` | 新增 11 条单测（PIT as-of、公告日口径、ST 区间、strict 正交性、PIT 缺口 fail-closed、市场收益只用可交易行、strict 行业语义） |

**单测：195 passed**（原 184 ＋ 新增 11），含 LEAK=0 / 优化器方向闸 / ST 口径 / 分片等价性等既有闸门。

---

## 4. 结果

### 4.1 信号（OOS 2021-02-04 ~ 2026-10-29，1,386 日，bagged LightGBM）

| 口径 | IC 均值 | IC 标准差 | ICIR | ICIR 年化 | 胜率 | 十分组单调性 | 多空（top−bottom） |
|:--|--:|--:|--:|--:|--:|--:|--:|
| 基线 degraded（无行业 / 无市值中性化） | 0.0924 | 0.1518 | 0.6088 | 9.66 | 74.0% | 0.988 | 0.01024 |
| **仅严格中性化**（其余口径不动） | 0.0901 | **0.1109** | **0.8119** | **12.89** | **79.5%** | 1.000 | 0.01041 |
| **全量严格口径**（新市场代理 ＋ ST ＋ 严格中性化） | 0.0909 | 0.1119 | **0.8124** | **12.90** | 79.4% | 0.988 | 0.01024 |

⇒ **IC 均值几乎不变（−0.0015），但 IC 标准差降 27%、ICIR 升 33%、胜率 +5.5pp** ⇒ 严格中性化去掉的是「可被行业 / 市值解释」的成分，**剩下的信号更稳**。

### 4.2 回测三组（H=5，初始 100 万，OOS 1,386 日，同一 walk-forward 22 折）

| Exp | 口径 | 费后年化 | 费后夏普 | 费后 MDD | 费前年化 | 费前夏普 | 双边换手（avg NAV） | 成交笔数 |
|:--|:--|--:|--:|--:|--:|--:|--:|--:|
| Exp-1 topk | 基线 degraded | 24.12% | 0.957 | −28.12% | 27.91% | 1.182 | 54.01 | 10,419 |
| Exp-1 topk | 仅严格中性化 | 18.68% | 0.842 | −35.21% | 23.58% | 1.135 | 61.15 | 10,877 |
| Exp-1 topk | **全量严格** | 15.58% | 0.733 | −32.35% | 20.54% | 1.018 | 60.12 | 10,796 |
| Exp-2 hold_buffer | 基线 degraded | 24.53% | 0.978 | −27.37% | 27.34% | 1.143 | 38.25 | 9,236 |
| Exp-2 hold_buffer | 仅严格中性化 | 18.16% | 0.821 | −34.97% | 22.09% | 1.047 | 46.20 | 9,793 |
| Exp-2 hold_buffer | **全量严格** | **18.81%** | **0.852** | **−30.27%** | 22.55% | 1.071 | 45.59 | 9,733 |
| Exp-3 optimized | 基线（**行业上限未施加**） | 22.92% | 0.908 | −27.97% | 26.71% | 1.123 | 53.27 | 10,501 |
| Exp-3 optimized | 仅严格中性化（**真 ≤20%**） | 18.04% | 0.820 | −34.91% | 22.92% | 1.109 | 60.73 | 11,323 |
| Exp-3 optimized | **全量严格（真 ≤20%）** | 15.88% | 0.746 | −31.69% | 20.79% | 1.029 | 59.72 | 11,263 |

### 4.3 口径拆解（哪一项在动净值）

- **仅严格中性化**（旧市场代理、无 ST）就已经把 Exp-2 费后年化从 **24.53% → 18.16%**、MDD 从 **−27.37% → −34.97%**；
- 再叠加 **全市场市场代理 ＋ ST 过滤** 后，Exp-2 反而**回升**到 **18.81% / −30.27%**（Exp-1 / Exp-3 则继续走低）。
- ⇒ **回撤恶化主要来自「严格中性化 ＋ fail-closed 剔除」这一束**，不是 ST 过滤或市场代理。
- 🔴 **但这一束里有两个不可分离的成分**：① 中性化本身；② **剔除缺外部数据的行**（北交所可交易行 69.9% 被剔）。
  在补齐北交所 / 退市股数据之前，**不能**断言「中性化导致回撤恶化」。

### 4.4 全量跑批（6,172 只 × 6,521 日 / 95 折）—— 🔴 **未完成，与 800 只样本的对照无法生成**

| 项 | 全量（2026-12-11 实跑） | 800 只样本（§4.1 / §4.2 既有结论） |
|:--|:--|:--|
| 区间 | 2000-01-04 ~ 2026-12-01 | 2021-02-04 ~ 2026-10-29（OOS 1,386 日） |
| 标的 | **6,172 只**（main 3496 / chinext 1453 / star 622 / bse 607） | 800 只分层子集（seed=20261210） |
| 折数 | **95**（train=504 / embargo=7 / predict=63） | 22 |
| 面板 | **40,247,612 行 × 8 列**（可交易率 0.4193） | 1,535,200 行（800 × 1,919 日） |
| 信号 `ic_statistics` | 🔴 **缺失** | IC 0.0909 / std 0.1119 / ICIR 0.812 / 胜率 79.4% |
| Exp-1 / Exp-2 / Exp-3 费后年化 | 🔴 **缺失** | 15.58% / **18.81%** / 15.88%（费前 20.54% / 22.55% / 20.79%） |
| 双边换手 / Fee Drag / 成交失败 / 闲置率 | 🔴 **缺失** | Exp-2 双边换手 45.59（avg NAV 口径） |
| 结局 | **第 9 折（`fold 008`）异常退出**：`folds_done=8` / `ablation={}` / **无 `signal` 键** | 已完成 |

**失败定性（实测）**：`2026-12-11 10:21:44` `ValueError: strict 中性化在 2004-06-30 观测数 3 <= 参数数 4（截面太薄，无法回归）⇒ fail-closed。`
（`probes/run_phase3_strict_windowed.py:167` → `features/neutralize.py:330`）。**非 OOM、非看门狗 kill**：闸门日志 43 条 60 s 采样全部 `pid=1941683 存活`（load1 2.35~11.21 / MemAvailable 63%~80%），末行 `10:22:13 作业已退出（pid=1941683）⇒ 看门狗收工`；`dmesg` 无 OOM。

**根因（单日切片实测）**：60 日窗口因子用 `min_periods=60`（窗口内任一观测缺失即 NaN），而早期年份**零星单日缺口**极多 —— 2004-06-30 的 61 日窗口里 **946 只**标的恰好缺 1 天（缺失日分散、单日 5~47 只，**不是单日空洞**；当日 `close` 非 NaN 仍有 1,256 只）⇒ **61 日 close 全齐的标的仅 100 只（7.6%）** ⇒ `vol_60` 100 个、`ivol_60` 仅 **4** 个非 NaN ⇒ strict 截面 `ivol_60` 只剩 **3 观测 / 3 行业 ⇒ 4 参数** ⇒ fail-closed。
对照：61 日完整率 2010-06-30 **5.8%** / 2016-06-30 73.3% / **2021-02-04 95.4%** / 2026-11-02 97.7% ⇒ **800 只样本的 OOS 从 2021 起，从未碰到这种薄截面**；前 8 折能过只是「刚好没踩线」（2002-06-28 的 `ivol_60` 还有 22 观测 / 8 行业）。

🔴 **未决（等用户拍板，本轮不动）**：早期薄截面四选一 —— ① 全量起点后移（如 2016+）；② 放宽 60 日因子 `min_periods`；③ strict 中性化对「观测数 ≤ 参数数」的列 / 日改为跳过并披露（**＝改 fail-closed 闸门**）；④ 补早期数据缺口。**本轮未选、未改、未重跑。**
（完整证据、交付件缺失清单、复现与估算见 `v8_summary.md §9`；产物 `phase3_strict_full.json` 停在 `folds_done=8` / `timing.elapsed_sec=2369.812`。）

---

## 5. 已知偏差与红线（逐条披露）

1. **样本 ≠ 全市场**：800 只分层子集（seed=20261210）；全量 `6,172 × 6,521` 已于 2026-12-11 授权起跑，但**未完成**（第 9 折 fail-closed 异常退出，**无全量数字**，见 §4.4）⇒ **本报告全部结论仍只代表 800 只样本**。
2. **行业兜底含前视成分**：9.61% 的行用了**当前快照**行业（`source=bulk_current_not_pit`）；
   可用 `--no-bulk-industry-fallback` 复跑**纯 PIT** 版本（覆盖会更低）。
3. **ST 过滤只覆盖深市**（沪 / 北无历史源）⇒ 跨市场不对称。
4. **同一 OOS 区间的任何对比都不得用于反向选参**（防过拟合红线，与此前 λ/γ、K×缓冲带扫描同口径）。
5. **Exp-3 的行业上限本轮才真正施加**（≤20%）——与基线的 `Exp-3_optimized_degraded`（上限未施加）**不可直接比**。
6. 抓取侧：巨潮逐股接口对无记录标的返回 `total=0` ⇒ 已按「确定性无数据」处理（**不重试**），避免白等；真限流仍 fail-closed 记 `failures.jsonl`。

---

## 6. 复现命令（服务器 `ql` env；数据抓取用 `ak` env）

```bash
# 数据（ak env，断点可续）
/home/huangzhe/anaconda3/envs/ak/bin/python manu/etf_rotation/v8/data/fetch_external_akshare.py \
    --stage all --sample-file <DATASET_ROOT>/v8/external/sample800.txt --sleep 0.15

# 严格口径全链（ql env）
cd /tmp/pycharm_project_3b68a403 && /home/huangzhe/anaconda3/envs/ql/bin/python \
  manu/etf_rotation/v8/probes/run_phase3_strict.py \
  --out /mnt/data/siping/runs/etf_rotation_results/v8/phase3_strict.json

# 口径拆解（只留严格中性化）
... run_phase3_strict.py --market-scope sample --no-st-filter \
  --out /mnt/data/siping/runs/etf_rotation_results/v8/phase3_strict_neutralize_only.json

# 单测
/home/huangzhe/anaconda3/envs/ql/bin/python -m pytest manu/etf_rotation/v8/tests -q
```

---

## 7. 未做 / 待拍板

1. **沪 / 北历史 ST 缺口**：可选方案 ① 巨潮公告标题重建（`stock_zh_a_disclosure_report_cninfo`，category 含「特别处理和退市」）＋ **用深市 ground truth 验证精确率 / 召回率**后再上沪 / 北；② 另授权非 akshare 数据源。**未做，等拍板。**
2. **北交所 / 退市股的行业 ＋ 股本缺口**：巨潮两个接口对它们返回 `total=0` ⇒ 需要另找数据源；**这是当前第一优先**（直接决定 §4.3 能否归因）。
3. ~~**训练侧「按滚动窗口按需读盘」改造**~~ ✅ **已做**（`f0b76adb`）：`read_features` / `read_meta` 改 pyarrow 谓词下推（`row_group_size=100000`），**326 万行 × 29 列 / 574 日窗口读 11.7× 加速**，与「整片读 + 内存过滤」**逐位一致**；小样本校验（200 只 / 22 折 / 249,912 预测行）`validation.bitwise_identical=true` / `max_abs_diff=0.0` / `index_identical=true` / `nan_mask_identical=true`（`<RESULTS_ROOT>/v8/phase3_windowed_validation.json`）；v8 全量单测 **214 passed**。
4. **全量跑批**：已于 2026-12-11 起跑（闸门启动器 `probes/launch_full_when_idle.sh`：`load<20` / `MemAvailable>=30%` 连续 3 次 ＋ 60 s 看门狗），**未完成**（第 9 折异常退出，见 §4.4）⇒ **重跑与口径调整等用户拍板**。
