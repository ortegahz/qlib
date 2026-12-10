#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自动选号纯函数测试（无网络）：**只有 ultra / scale 两档**（2026-12-09 用户简化）。

用法：python3 manu/tools/tests/test_pick_provider.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import mmx_quota_router as R  # noqa: E402

OK = 0
FAIL = 0


def q(iv, wk=None, ok=True):
    return {"ok": ok, "interval_pct": iv, "weekly_pct": (iv if wk is None else wk)}


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


# ① ultra 够 ⇒ ultra
p, why = R.pick_delegate_provider(q(80), 5.0)
check("ultra 够 ⇒ ultra", p == R.ULTRA, (p, why))

# ② ultra 不够 ⇒ scale（主 scale 用量多少都不影响；scale2 不参与自动选号）
p, why = R.pick_delegate_provider(q(3), 5.0)
check("ultra 不够 ⇒ scale", p == R.SCALE, (p, why))

# ③ 边界：严格 >
p, _ = R.pick_delegate_provider(q(5.0), 5.0)
check("ultra 余量 == threshold ⇒ 不算够 ⇒ scale", p == R.SCALE, p)
p, _ = R.pick_delegate_provider(q(5.01), 5.0)
check("ultra 余量 5.01 > threshold ⇒ ultra", p == R.ULTRA, p)
p, _ = R.pick_delegate_provider(q(0.0), 0.0)
check("threshold=0 且 ultra 余量 0 ⇒ scale", p == R.SCALE, p)

# ④ 探测失败 / None ⇒ scale（不卡死派发）
p, why = R.pick_delegate_provider({"ok": False}, 5.0)
check("ultra 探测失败 ⇒ scale（reason 点名探测失败）", p == R.SCALE and "探测失败" in why, (p, why))
p, _ = R.pick_delegate_provider(None, 5.0)
check("ultra 探测结果为 None ⇒ scale", p == R.SCALE, p)

# ⑤ 自动选号永不返回 None，且永远不会选 scale2
for _iv in (0, 1, 5, 50, 100):
    for _thr in (0.0, 5.0, 100.0):
        _p, _ = R.pick_delegate_provider(q(_iv), _thr)
        assert _p in (R.ULTRA, R.SCALE), (_iv, _thr, _p)
check("任何输入都只返回 ultra / scale（不返回 None、不选 scale2）", True)

# ⑥ usage_pct 口径（status 仍用它显示主 scale 用量，供手动决定要不要用 scale2）
check("usage_pct(min) = 100 - min(iv,wk)", abs(R.usage_pct(q(40, 10), "min") - 90.0) < 1e-9)
check("usage_pct 探测失败 = 100", abs(R.usage_pct({"ok": False}, "min") - 100.0) < 1e-9)

print("\n[PASS] %d/%d 断言通过" % (OK, OK + FAIL))
sys.exit(0 if FAIL == 0 else 1)
