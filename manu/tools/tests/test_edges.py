#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""边界 / 语料回归测试（纯函数 + select-provider，无网络、不碰真实 config / key）。

覆盖现有 4 个测试没碰到的边角：
  * pick_delegate_provider / usage_pct 的**阈值边界**（== threshold）；
  * 429 检测对**路由器自己的 help / wrapper / 文档**一律不误判（--scan-log-429 打开时
    fork 日志里就是这些东西），以及更多真限频形状；
  * 嵌套防护的 argv 判定边角（撞名后缀 / 相似路径 / 非 fork 的 codex 命令）；
  * scrub_secrets / mask / fmt_ts 的脱敏与兜底；
  * select-provider 的单 token 契约与 --json 字段。

用法：python3 manu/tools/tests/test_edges.py
"""
import contextlib
import atexit
import io
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import mmx_quota_router as R  # noqa: E402

OK = 0
FAIL = 0


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


def q(iv, wk=None, ok=True):
    if not ok:
        return {"ok": False, "error": "fake probe failure"}
    return {"ok": True, "interval_pct": iv, "weekly_pct": (iv if wk is None else wk)}


# =====================================================================
# 1) pick_delegate_provider 阈值边界（只有 ultra / scale 两档）
# =====================================================================
p, _ = R.pick_delegate_provider(q(5.0), 5.0)
check("ultra 余量 == threshold（5.0）⇒ 不算够（严格 >）", p == R.SCALE, p)
p, _ = R.pick_delegate_provider(q(5.01), 5.0)
check("ultra 余量 5.01 > threshold ⇒ ultra", p == R.ULTRA, p)
p, _ = R.pick_delegate_provider(q(0.0), 0.0)
check("threshold=0 且 ultra 余量 0 ⇒ 不算够", p == R.SCALE, p)
p, why = R.pick_delegate_provider(q(0, ok=False), 5.0)
check("ultra 探测失败 ⇒ scale（不卡死派发）", p == R.SCALE and "探测失败" in why, (p, why))
p, _ = R.pick_delegate_provider(None, 5.0)
check("ultra 探测结果为 None ⇒ scale", p == R.SCALE, p)
p, _ = R.pick_delegate_provider(q(3), 5.0)
check("ultra 不够 ⇒ scale（scale2 永不自动选中）", p == R.SCALE, p)

# =====================================================================
# 2) usage_pct
# =====================================================================
check("usage_pct(min) = 100 - min", abs(R.usage_pct(q(40, 10), "min") - 90.0) < 1e-9)
check("usage_pct(interval) 只看 5h", abs(R.usage_pct(q(40, 10), "interval") - 60.0) < 1e-9)
check("usage_pct(weekly) 只看周", abs(R.usage_pct(q(40, 10), "weekly") - 90.0) < 1e-9)
check("usage_pct 未知窗口 = min", abs(R.usage_pct(q(40, 10), "zzz") - 90.0) < 1e-9)
check("usage_pct(None / 空 dict / 探测失败) = 100",
      R.usage_pct(None) == 100.0 and R.usage_pct({}) == 100.0
      and R.usage_pct(q(0, ok=False)) == 100.0)
check("usage_pct 余量 > 100 ⇒ 截到 0（不许负数）", R.usage_pct(q(120), "min") == 0.0)
check("usage_pct 余量为负 ⇒ > 100（触发兜底）", R.usage_pct(q(-5), "min") > 100.0)

# =====================================================================
# 3) 429 检测：路由器自己的文本一律不误判（--scan-log-429 打开时日志里就是它们）
# =====================================================================
SUBS = ["status", "select-provider", "delegate", "delegate-ultra", "use-provider",
        "mode", "autoswitch", "watch", "poll"]
for sub in [None] + SUBS:
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            R.main(([sub] if sub else []) + ["--help"])
    except SystemExit:
        pass
    text = buf.getvalue()
    check("help%s 不被当成限频" % (" " + sub if sub else "（顶层）"),
          text and not R.looks_rate_limited(text), text[:80])
check("WRAPPER_SRC 不被当成限频", not R.looks_rate_limited(R.WRAPPER_SRC))
check("模块 docstring 不被当成限频", not R.looks_rate_limited(R.__doc__ or ""))

# 文档里所有含 429 / 限频 / rate limit 的行（fork 会把整段对话带进日志）
WS = Path(__file__).resolve().parents[4]
DOCS = [WS / "skills/mmx-quota-router/SKILL.md", WS / "AGENTS.md",
        WS / "qlib/manu/AGENTS.md",
        Path(os.path.expanduser("~/.codex/skills/mmx-quota-router/SKILL.md")),
        Path(os.path.expanduser("~/.codex/AGENTS.md"))]
scanned = 0
for f in DOCS:
    if not f.is_file():
        continue
    hits = [ln for ln in f.read_text(encoding="utf-8", errors="replace").splitlines()
            if re.search(r"429|限频|rate.?limit|too many requests|quota exceeded", ln, re.I)
            and R.looks_rate_limited(ln)]
    scanned += 1
    check("文档 %s 里含 429/限频 的行不误判" % f.name, not hits, hits[:2])
check("至少扫到 1 份文档（否则本组断言是空的）", scanned >= 1, scanned)

for line in (
    "ultra 5h 余量 2% ≤ 5% ⇒ 不派发（已消耗 >95%）",
    "ERROR: 1429 items processed",
    "sha256=4291abcdef",
    "value=0.429",
    '{"threshold": 5, "interval_pct": 429.0}',
    "exit code 4290",
    'codex exec fork -c model_provider="minimax_ultra"',
    "fork 及其子代理禁止 delegate（429 会落到主 scale）",
    "HTTP 200 OK",
    "status_code=200",
):
    check("不误判：%s" % line[:40], not R.looks_rate_limited(line), line)

for line in (
    'ERROR: unexpected status 429 Too Many Requests: {"error":{"message":"rate limit"}}',
    "stream error: 429",
    "request failed with HTTP/1.1 429",
    "Error: rate limit reached for model MiniMax-M4",
    '{"base_resp":{"status_code":429,"status_msg":"rate limited"}}',
    "API error 429: too many requests",
    "fatal: quota exceeded (weekly)",
    "HTTP/2 429",
    "error: 429",
    '{"error":{"code":"rate_limit_exceeded","message":"Rate limit exceeded"}}',
    "usage limit reached for this account",
    "Retry-After: 30 (429 Too Many Requests)",
):
    check("真限频：%s" % line[:40], R.looks_rate_limited(line), line)

# =====================================================================
# 4) 嵌套防护 argv 判定边角
# =====================================================================
HIT = [
    (["/bin/sh", "/tmp/ultra_run_20261209T121717.sh", "/tmp/t.md"], "标准 wrapper"),
    (["/bin/bash", "/tmp/ultra_run_20990101T000000_2.sh"], "撞名后缀 _2（delegate 去重用）"),
    (["dash", "/tmp/ultra_run_x.sh"], "dash"),
    (["/x/vendor/bin/codex", "exec", "fork", "-c", "x"], "fork 本体"),
    (["/bin/sh", "/opt/codex", "exec", "fork"], "shebang 形态"),
]
MISS = [
    (["/bin/sh", "/tmp/ultra_run_x.sh.bak"], "备份文件不是 wrapper"),
    (["/bin/sh", "/tmp/ultra_run_/x.sh"], "子目录不是 wrapper"),
    (["/bin/sh", "-c", "/tmp/ultra_run_x.sh"], "argv[2] 才是路径（sh -c）"),
    (["/bin/sh", "-c", "exec /tmp/ultra_run_x.sh"], "命令行文本里提到 wrapper"),
    (["/usr/bin/python3", "/tmp/ultra_run_x.py"], "python 脚本不是 wrapper"),
    (["/x/codex", "exec", "resume", "--last"], "codex exec resume 不是 fork"),
    (["/x/codex", "exec", "-c", "model=fork"], "fork 只是某个 -c 的值"),
    (["/x/codex-linux-sandbox", "--command-cwd", "/tmp"], "沙箱子进程"),
    (["/x/codex", "fork"], "没有 exec"),
]
for argv, tag in HIT:
    check("命中：%s" % tag, bool(R._is_router_child_argv(argv)), repr(argv))
for argv, tag in MISS:
    check("不误判：%s" % tag, not R._is_router_child_argv(argv), repr(argv))

# 祖先链至少包含自己，且当前测试进程（前台语义）不会因为自身 argv 被判成 fork
chain = list(R._ancestor_argvs())
check("_ancestor_argvs 至少产出自己", chain and chain[0][0] == os.getpid(), chain[:1])
check("自己的 argv 不是 fork 本体 / wrapper",
      all(not R._is_router_child_argv(a) for _, a in chain[:1]), chain[:1])

# =====================================================================
# 5) 脱敏 / 兜底
# =====================================================================
KEY = "sk-cp-" + "A" * 119
check("mask(空) = <empty>", R.mask("") == "<empty>")
m = R.mask(KEY)
check("mask 不含完整 key、只给前 6 位 + md5 + 长度",
      KEY not in m and m.startswith("sk-cp-") and "md5=" in m and "len=125" in m, m)
check("scrub_secrets：完整 key 被抹", KEY not in R.scrub_secrets("bad key %s" % KEY, KEY))
check("scrub_secrets：不传 key 也能抹 sk- 长 token",
      "sk-cp-" not in R.scrub_secrets("bad key sk-cp-ZZZZ" + "C" * 60))
check("scrub_secrets：普通文本原样", R.scrub_secrets("429 too many requests") == "429 too many requests")
check("scrub_secrets：None / 空串不抛", R.scrub_secrets(None) == "" and R.scrub_secrets("") == "")
check("scrub_secrets：短 sk- 片段（<8 位）不动", R.scrub_secrets("sk-ab") == "sk-ab")
check("fmt_ts(None / 垃圾) = ?", R.fmt_ts(None) == "?" and R.fmt_ts("x") == "?")
check("fmt_ts(epoch ms) = MM-DD HH:MM", re.match(r"^\d\d-\d\d \d\d:\d\d$", R.fmt_ts(1794000000000)),
      R.fmt_ts(1794000000000))

# =====================================================================
# 6) select-provider：单 token 契约 + --json 字段（假 probe / 临时 config）
# =====================================================================
CFG = Path(tempfile.mkdtemp(prefix="edges_")) / "config.toml"
atexit.register(lambda: shutil.rmtree(CFG.parent, ignore_errors=True))
CFG.write_text('model = "MiniMax-M4"\nmodel_provider = "minimax_scale"\n\n'
               '[model_providers.minimax_ultra]\nexperimental_bearer_token = "%s"\n\n'
               '[model_providers.minimax_scale]\nexperimental_bearer_token = "%s"\n\n'
               '[model_providers.minimax_scale2]\nexperimental_bearer_token = "%s"\n'
               % (KEY, KEY[:-1] + "B", KEY[:-1] + "C"), encoding="utf-8")


def run_select(quotas, extra=()):
    names = {KEY: R.ULTRA, KEY[:-1] + "B": R.SCALE, KEY[:-1] + "C": R.SCALE2}
    saved = {n: getattr(R, n) for n in ("CONFIG", "probe")}
    R.CONFIG = CFG
    R.probe = lambda key, bucket=R.BUCKET, timeout=90: quotas[names[key]]
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = R.main(["select-provider"] + list(extra))
    finally:
        for n, v in saved.items():
            setattr(R, n, v)
    return rc, buf.getvalue()


rc, out = run_select({R.ULTRA: q(80), R.SCALE: q(100, 25), R.SCALE2: q(90)})
check("select-provider：单 token = ultra（stdout 只有一行）",
      rc == 0 and out.strip() == R.ULTRA and len(out.strip().splitlines()) == 1, repr(out))
rc, out = run_select({R.ULTRA: q(2), R.SCALE: q(100, 25), R.SCALE2: q(90)})
check("select-provider：ultra 不够 + 主 scale 没用多少 ⇒ 单 token = scale",
      rc == 0 and out.strip() == R.SCALE, repr(out))
rc, out = run_select({R.ULTRA: q(2), R.SCALE: q(5, 5), R.SCALE2: q(90)})
check("select-provider：主 scale 用量 95% 也不选 scale2 ⇒ 单 token = scale",
      rc == 0 and out.strip() == R.SCALE, repr(out))
rc, out = run_select({R.ULTRA: q(2), R.SCALE: q(5, 5), R.SCALE2: q(2)}, ["--json"])
doc = json.loads(out)
check("select-provider --json：ultra 不够 ⇒ provider=scale（永不 None）",
      rc == 0 and doc.get("provider") == R.SCALE and doc.get("scale_usage_pct") == 95.0, doc)
check("select-provider --json：字段齐全、不含 key、不含已删除的 scale2 触发字段",
      all(k in doc for k in ("ultra_5h_remaining", "ultra_weekly_remaining",
                             "scale_5h_remaining", "scale_weekly_remaining",
                             "scale_usage_pct", "threshold", "reason"))
      and not any(k in doc for k in ("delegatable", "scale2_5h_remaining",
                                     "scale_trigger_pct", "scale_trigger_window"))
      and KEY not in out and "sk-cp-" not in out, out[:200])
rc, out = run_select({R.ULTRA: q(80), R.SCALE: q(100, 25), R.SCALE2: q(90)}, ["--json"])
doc = json.loads(out)
check("select-provider --json：ultra 够 ⇒ provider=ultra", doc.get("provider") == R.ULTRA, doc)

print("\n[PASS] %d/%d 断言通过" % (OK, OK + FAIL) if not FAIL else
      "\n[FAIL] %d/%d 断言通过" % (OK, OK + FAIL))
sys.exit(1 if FAIL else 0)
