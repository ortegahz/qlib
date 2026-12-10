"""MockSource 自检（无真实数据环境也能跑）：确定性 + cn_data 实测口径复现。

🔴 隔离纪律：不 import / 不读 / 不写 `manu/etf_rotation/v5|v6`。

用法（任意有 numpy/pandas 的环境）：
    python manu/etf_rotation/v8/probes/selfcheck_mock.py

输出（JSON 打到 stdout）：
  * rows / symbols / calendar：面板规模
  * two_builds_identical：两次构造的 fetch_reindexed 结果**逐字节**一致（True/False）
  * amount_over_volume_over_close_median：应 ≈ 0.1（实测恒等式 amount/volume == 0.1 * close）
  * n_missing_rows / n_nan_ohlc_rows：停牌缺行数 / NaN-OHLC 行数
退出码：0 = 自检通过；1 = 有检查项不达标。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.data.mock_source import MockSource  # noqa: E402
from v8.data.universe import build_universe, universe_summary  # noqa: E402

OHLC = ["open", "high", "low", "close"]


def _panel_bytes(src: MockSource) -> bytes:
    df = src.fetch_reindexed(src.symbols(), src.calendar()[0], src.calendar()[-1])
    return df.to_numpy(dtype=float).tobytes()


def main() -> int:
    a, b = MockSource(), MockSource()
    cal = a.calendar()
    raw = a.fetch(a.symbols(), cal[0], cal[-1])

    bytes_a, bytes_b = _panel_bytes(a), _panel_bytes(b)
    identical = bytes_a == bytes_b

    liq = raw.dropna(subset=["close", "volume", "amount"])
    liq = liq[(liq["volume"] > 0) & (liq["amount"] > 0)]
    ratio = float((liq["amount"] / liq["volume"] / liq["close"]).median()) if len(liq) else float("nan")

    nan_rows = int(raw[OHLC].isna().any(axis=1).sum())
    # 停牌 = 缺行：面板行数 < 日历长度 × 标的数 的差额
    n_cal = int(len(cal))
    expected = n_cal * len(a.symbols())
    missing = int(expected - len(raw))

    uni = build_universe(a, start=cal[0], end=cal[-1])
    summary = universe_summary(uni)

    out = {
        "rows": int(len(raw)),
        "symbols": int(len(a.symbols())),
        "calendar_len": n_cal,
        "calendar_first": str(cal[0].date()),
        "calendar_last": str(cal[-1].date()),
        "two_builds_identical": bool(identical),
        "panel_bytes": int(len(bytes_a)),
        "amount_over_volume_over_close_median": ratio,
        "n_missing_rows": missing,
        "n_nan_ohlc_rows": nan_rows,
        "universe": summary,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))

    checks = {
        "two_builds_identical": identical,
        "amount_identity_0.1": bool(abs(ratio - 0.1) < 1e-9),
        "has_missing_rows": missing > 0,
        "has_nan_ohlc_rows": nan_rows > 0,
    }
    failed = [k for k, ok in checks.items() if not ok]
    if failed:
        print(f"[FAIL] 不达标检查项: {failed}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
