#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
回归测试：`looks_rate_limited()` 不能再把「普通内容」误判成限频。

背景（2026-12-07 实测故障）：旧实现是裸子串 `any(m in blob for m in RATE_LIMIT_MARKERS)`，
`"429"` 会命中：
  1) 路由器**自己**的 help / SKILL 文本（「ultra 触顶 / 429 时主动拷断」、「… or hits 429 …」）；
  2) 浮点数字面量（`2.3978293128429686e-06` / `0.037827474660429454` / `70.76838914295143`）。
当天三次派发（ultra 余量 100% / 93% / 74%，日志里**无任何 API 报错**）全部被误杀，
ultra 派发成功率 0/3。

跑：`python3 manu/tools/tests/test_rate_limit_detect.py`（无网络、无副作用）
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROUTER = Path(__file__).resolve().parents[1] / "mmx_quota_router.py"


def load():
    spec = importlib.util.spec_from_file_location("_mmx_router", ROUTER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


#: 这些是**真实日志行**（含 2026-12-07 三次误杀的原因行）—— 必须全部「不命中」
FALSE_POSITIVES = (
    "b2b_anchor1: drift_epoch1.json rel_l2=0.0878 mean_shift_pct=70.76838914295143",
    '   "mse_heatmap": 2.3978293128429686e-06,',
    '   "mse_offset": 0.037827474660429454',
    '   "cos_offset": 0.9732361346649429,',
    "    watch               ★ 监控后台派发：ultra 触顶 / 429 时主动拷断并报接管",
    "description: Pure-local dual-account MiniMax quota router - the main session "
    "always stays on minimax_scale ... or hits 429, so the main session can take over",
    "usage: mmx_quota_router.py [-h] {status,select-provider,delegate,delegate-ultra} ...",
    "待完工或因 `≤ 5%` / `429` 被拷断后，读取日志与 `git diff` 在当前 scale 会话接回",
    "禁止用 `-c model_provider=minimax_ultra` 开前台主会话（触顶时前台直接 429 卡死）",
    "测试数值 0.4291 / 4.29 / 1429 都不应该命中",
    "不要 busy-loop 轮询、不要重复 delegate；长任务 alive:true 属正常",
    # 中文叙述里的「429 + 限频」**必须不命中**：这正是假阳性的主要来源
    # （我们自己的对话里到处是「429 / 限频」，fork 会把它带进日志）。
    "上游返回 429，限频",
    '{"event": "killed", "reason": "429 / 限频", "kill": {"killed": true}}',
    "路由器把 ultra 触顶 / 429 时主动拷断",
)

#: 真实的限频 / 配额报错 —— 必须全部「命中」
TRUE_POSITIVES = (
    "ERROR: 429 Too Many Requests (rate limit exceeded)",
    '{"base_resp": {"status_code": 429, "status_msg": "rate limited"}}',
    "HTTP 429 from https://api.minimaxi.com/v1/text/chatcompletion_v2",
    "stream error: rate limit reached, please retry later",
    "request failed: 429",
    "Error: too many requests",
    "quota exceeded for this account",
    "usage limit reached",
)


def main() -> int:
    m = load()
    bad = 0
    for line in FALSE_POSITIVES:
        if m.looks_rate_limited(line):
            bad += 1
            print(f"[FAIL] 假阳性未修复: {line[:78]}")
    for line in TRUE_POSITIVES:
        if not m.looks_rate_limited(line):
            bad += 1
            print(f"[FAIL] 真限频漏检: {line[:78]}")
    # 整块（多行）也要正确：一行假阳性 + 一行真限频 → 命中
    if not m.looks_rate_limited("\n".join([FALSE_POSITIVES[0], TRUE_POSITIVES[0]])):
        bad += 1
        print("[FAIL] 多行 blob 里的真限频漏检")
    if m.looks_rate_limited("\n".join(FALSE_POSITIVES)):
        bad += 1
        print("[FAIL] 全是假阳性的多行 blob 被误判")

    total = len(FALSE_POSITIVES) + len(TRUE_POSITIVES) + 2
    print(f"[{'PASS' if bad == 0 else 'FAIL'}] {total - bad}/{total} 断言通过")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
