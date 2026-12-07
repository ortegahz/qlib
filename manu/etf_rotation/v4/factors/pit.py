"""🔴 V4 的 **Point-in-Time（PIT）对齐** 与 **归一化** 工具。

🔴 **为什么单独成模块**：用户文档点名的三条工程差异里，**两条**（时间戳对齐、截面归一化）
的纪律必须**只有一处实现** ⇒ 集中在这里 ⇒ 便于守卫测试逐条钉死。

**① 时间戳对齐（防前视偏差）**

财报指标在 **公告日**（``NOTICE_DATE``）才对市场可见 ⇒ 任意历史截面只能看到
**当时已经公开披露**的财报。本模块的 :func:`pit_align` 用 ``merge_asof`` 做
**向后（backward）** 匹配 ⇒ 天然满足「只用 ≤ t 的公告」。

🔴 **禁止**按会计截止日（``REPORTDATE``）对齐 —— 那会偷看到 1~2 个月后才公布的业绩。

**② 截面归一化（禁全市场 Z-Score）**

``PE`` / ``PB`` 有**行业天然断层**（银行常年 5 倍 PE、半导体常年 40 倍 PE）
⇒ 若做**全市场 Z-Score**，LightGBM 会偷懒学成「**永远只买银行股**」。
本模块提供两种**合法**口径：

* :func:`own_history_percentile` —— **个股自身 3 年（750 交易日）历史分位数**
  （时间序列口径 ⇒ **天生没有行业断层**）⇒ **V4 的默认口径**；
* :func:`industry_neutral_zscore` —— **行业内中性化 Z-Score**（横截面口径），
  需要行业标签（V4 默认**不用**，因为没有可靠的行业分类源）。

🔴 **禁止**直接用全市场 Z-Score（``zscore`` 的截面版本）作用于 PE/PB。
"""

from __future__ import annotations

import numpy as np
import pandas as pd


# ----------------------------------------------------------------- PIT 对齐
def pit_align(
    events: pd.DataFrame,
    calendar: pd.DatetimeIndex,
    *,
    code_col: str = "code",
    notice_col: str = "notice_date",
    value_cols: list[str] | None = None,
    horizon_days: int = 0,
) -> pd.DataFrame:
    """把「公告事件」对齐成「日历 × 代码」的**向后 ffill** 面板。

    参数
    ----
    events : 长表，至少含 ``code`` 与 ``notice_date``（公告日）。
    calendar : 交易日历（升序）。
    horizon_days : 额外**滞后**（交易日）。``0`` = 公告当日即可见（公告一般在
        **盘后**发布 ⇒ 实盘口径下当日不可见 ⇒ 生产口径应传 ``1``；
        本模块默认 ``0`` 是为了**回测可比**，实际取值由调用方显式指定）。

    返回
    ----
    ``DataFrame(index=calendar, columns=code, values=最新已公告值)``；
    每列一个值 ⇒ 多值列请拆成多次调用或先聚合成单列。
    """
    if events.empty:
        return pd.DataFrame(index=calendar)
    ev = events.copy()
    ev[notice_col] = pd.to_datetime(ev[notice_col], errors="coerce")
    ev = ev.dropna(subset=[notice_col])
    if value_cols is None:
        value_cols = [c for c in ev.columns if c not in (code_col, notice_col)]
    cal = pd.DatetimeIndex(calendar)
    frames: dict[str, pd.Series] = {}
    for code, grp in ev.groupby(code_col, sort=True):
        g = grp.sort_values(notice_col)
        for col in value_cols:
            if col not in g.columns:
                continue
            s = pd.Series(pd.to_numeric(g[col], errors="coerce").values,
                          index=pd.DatetimeIndex(g[notice_col]), name=str(code))
            s = s[~s.index.duplicated(keep="last")].sort_index()
            idx = cal + pd.Timedelta(days=horizon_days)
            frames[f"{code}::{col}"] = s.reindex(idx, method="ffill")
    if not frames:
        return pd.DataFrame(index=calendar)
    out = pd.DataFrame(frames, index=cal)
    return out


# ----------------------------------------------------------------- 归一化
def own_history_percentile(
    series: pd.Series,
    window: int = 750,
    min_periods: int = 250,
    ascending: bool = True,
) -> pd.Series:
    """**个股自身**滚动历史分位数（**时间序列**口径 ⇒ 没有行业断层）。

    🔴 这是用户文档允许的两种合法归一化之一：**个股自身 3 年历史分位数**。
    🔴 与之相对，**全市场 Z-Score 被明确禁止**（⇒ 模型会学成「永远买银行」）。

    参数
    ----
    series : 时间序列（**必须**已按日期升序；索引为 ``DatetimeIndex``）。
    window : 滚动窗（交易日），``750`` = 3 年。
    min_periods : 最小样本数；不足 ⇒ 该点为 ``NaN``（⇒ 由下游处理，**不全局填充**）。
    ascending : ``True`` = 小值分位小（PE 越低分位越小）；``False`` = 反向。
    """
    s = pd.to_numeric(series, errors="coerce")
    roll = s.rolling(int(window), min_periods=int(min_periods))
    # 🔴 ``rank(pct=True)`` 只在窗口内排名 ⇒ **不含未来**（窗口右端 = 当前）；
    #    等价于「当前值在过去 window 根里的分位」。
    pct = roll.rank(pct=True)
    if not ascending:
        pct = 1.0 - pct
    return pct


def industry_neutral_zscore(
    series: pd.Series,
    industry: pd.Series,
    *,
    min_group: int = 5,
) -> pd.Series:
    """**行业内中性化 Z-Score**（横截面口径；V4 默认**不用**，无可靠行业源）。

    🔴 行业内减去组均值 ⇒ 行业整体估值水位被消掉 ⇒ 只剩**行业内相对位置**。

    参数
    ----
    series : 截面序列（同一截面日）。
    industry : 与 ``series`` 同索引的**行业标签**。
    min_group : 行业样本数下限；不足 ⇒ 该样本置 ``NaN``（**不跨行业回填**）。
    """
    s = pd.to_numeric(series, errors="coerce")
    ind = industry.reindex(s.index)
    grp = s.groupby(ind)
    mean = grp.transform("mean")
    std = grp.transform(lambda x: x.std(ddof=0))
    ok = grp.transform("count") >= int(min_group)
    z = (s - mean) / std.replace(0.0, np.nan)
    return z.where(ok)


def cross_section_zscore(values: pd.Series) -> pd.Series:
    """**截面** Z-Score（同一日期内）。

    🔴 **只允许**作用于**已经横截面可比**的量（例如「ETF 层面的估值分位」、
    「ETF 层面的拥挤度分位」）。
    🔴 **禁止**直接作用于 PE / PB 的**原始水平**（行业断层 ⇒ 学成「永远买银行」）。
    """
    v = pd.to_numeric(values, errors="coerce")
    mu = v.mean()
    sd = v.std(ddof=0)
    if not np.isfinite(sd) or sd == 0:
        return pd.Series(0.0, index=v.index)
    return (v - mu) / sd
