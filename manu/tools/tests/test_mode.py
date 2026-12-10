#!/usr/bin/env python3
"""消耗模式（high / low）测试 —— 无网络、无真实派发。

背景（2026-12-09 用户定规）：tokens 充裕期让子代理也用 MiniMax-M4（high），
接近用尽时切回 MiniMax-M3.1-Flash（low）。模式落盘在 MODE_FILE，delegate 按次用
-c agents.default_subagent_model=... 注入（2026-12-09 实测该覆盖生效），
ultra / scale / scale2 三种 provider 的 fork 一律跟随。

用法：python3 manu/tools/tests/test_mode.py
"""
import os
import sys
import tempfile
import tomllib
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


# 1 映射与默认值
check("high -> MiniMax-M4", R.SUBAGENT_MODELS["high"] == "MiniMax-M4")
check("low -> MiniMax-M3.1-Flash", R.SUBAGENT_MODELS["low"] == "MiniMax-M3.1-Flash")
check("默认模式 = low（保持既有省额度行为）", R.DEFAULT_MODE == "low")

# 2 read / write / resolve（临时 MODE_FILE，不碰真实文件）
old = R.MODE_FILE
R.MODE_FILE = Path(tempfile.mkdtemp()) / "mode.json"
try:
    info = R.read_mode()
    check("无文件 ⇒ default low", info["mode"] == "low" and info["source"] == "default", info)
    r = R.write_mode("high")
    check("write_mode 落盘", r.get("ok") and R.MODE_FILE.is_file(), r)
    info = R.read_mode()
    check("读回 high + M4", info["mode"] == "high"
          and info["subagent_model"] == "MiniMax-M4", info)
    os.environ[R.MODE_ENV] = "low"
    info = R.read_mode()
    check("env 覆盖 > 文件", info["mode"] == "low" and info["source"].startswith("env"), info)
    os.environ.pop(R.MODE_ENV, None)
    info = R.resolve_mode("high")
    check("--mode 覆盖（仅本次）", info["mode"] == "high" and info["source"] == "cli", info)
    info = R.resolve_mode(None)
    check("resolve 缺省读文件", info["mode"] == "high", info)
    try:
        R.resolve_mode("bogus")
        check("非法 mode 被拒", False)
    except SystemExit:
        check("非法 mode 被拒", True)
finally:
    R.MODE_FILE = old

# 3 wrapper 注入（所有 provider 共用同一份 wrapper）
check("wrapper 含注入占位符", "__SUBAGENT_MODEL__" in R.WRAPPER_SRC)
check("fork / 非 fork 两条分支都注入",
      R.WRAPPER_SRC.count('agents.default_subagent_model="__SUBAGENT_MODEL__"') == 2,
      R.WRAPPER_SRC.count('agents.default_subagent_model="__SUBAGENT_MODEL__"'))
check("wrapper 仍标记 MMX_ROUTER_CHILD", "export MMX_ROUTER_CHILD=1" in R.WRAPPER_SRC)
check("wrapper 不含任何 key", "sk-" not in R.WRAPPER_SRC and "Bearer" not in R.WRAPPER_SRC)

# 4 resolved_models：注入值才是 fork 里生效的值
cfg = {"model": "MiniMax-M4",
       "agents": {"default_subagent_model": "MiniMax-M3.1-Flash",
                  "default_subagent_reasoning_effort": "max", "max_depth": 1},
       "features": {"multi_agent_v2": {"expose_spawn_agent_model_overrides": False}}}
t = R.resolved_models(cfg, mode="high", injected_subagent="MiniMax-M4")
check("effective = 注入值", t["subagent_model"] == "MiniMax-M4", t)
check("config 值单独记录", t["config_subagent_model"] == "MiniMax-M3.1-Flash", t)
check("mode 记录", t["mode"] == "high" and t["mode_subagent_model"] == "MiniMax-M4", t)
check("high 模式注入 M4 无告警", t["model_tier_warn"] is None, t["model_tier_warn"])
t2 = R.resolved_models(cfg, mode="low", injected_subagent="MiniMax-M4")
check("low 模式却注入 M4 ⇒ 告警", t2["model_tier_warn"] is not None, t2)
t3 = R.resolved_models(cfg)
check("纯体检（无注入）按 config", t3["subagent_model"] == "MiniMax-M3.1-Flash"
      and t3["mode"] == "low", t3)

# 5 set_default_subagent_model（临时 config；备份 + 读回校验）
c = Path(tempfile.mkdtemp()) / "config.toml"
c.write_text('model_provider = "minimax_scale"\nmodel = "MiniMax-M4"\n\n[agents]\n'
             'max_depth = 1\ndefault_subagent_model = "MiniMax-M3.1-Flash"\n\n'
             '[tui]\nscreen_reader_detection_done = true\n', encoding="utf-8")
res = R.set_default_subagent_model(c, "MiniMax-M4")
check("改已有键", res.get("ok") and res.get("from") == "MiniMax-M3.1-Flash"
      and res.get("to") == "MiniMax-M4", res)
cfg2 = tomllib.loads(c.read_text(encoding="utf-8"))
check("读回生效", cfg2["agents"]["default_subagent_model"] == "MiniMax-M4", cfg2.get("agents"))
check("其它段未破坏", cfg2.get("tui", {}).get("screen_reader_detection_done") is True
      and cfg2.get("model") == "MiniMax-M4"
      and cfg2["agents"].get("max_depth") == 1, cfg2)
check("留了备份", Path(res.get("backup", "/nonexistent")).is_file(), res.get("backup"))

c2 = Path(tempfile.mkdtemp()) / "config.toml"
c2.write_text('model = "MiniMax-M4"\n\n[agents]\nmax_depth = 1\n\n[tui]\nx = 1\n',
              encoding="utf-8")
res2 = R.set_default_subagent_model(c2, "MiniMax-M3.1-Flash")
cfg3 = tomllib.loads(c2.read_text(encoding="utf-8"))
check("缺键 ⇒ 插入 [agents] 段", res2.get("ok")
      and cfg3["agents"]["default_subagent_model"] == "MiniMax-M3.1-Flash",
      (res2, cfg3.get("agents")))
check("插入不破坏后续段", cfg3.get("tui", {}).get("x") == 1, cfg3)

c3 = Path(tempfile.mkdtemp()) / "config.toml"
c3.write_text('model = "MiniMax-M4"\n', encoding="utf-8")
res3 = R.set_default_subagent_model(c3, "MiniMax-M4")
check("无 [agents] 段 ⇒ 拒绝且不落盘",
      (not res3.get("ok")) and c3.read_text(encoding="utf-8") == 'model = "MiniMax-M4"\n', res3)

# 6 会话启动横幅（banner）：一行、含 provider + 模式、不碰文件
import contextlib as _ctx
import io as _io
import json as _json
_tmp = Path(tempfile.mkdtemp()) / "mode.json"
_tmp.write_text(_json.dumps({"mode": "low"}), encoding="utf-8")
_saved = {"MODE_FILE": R.MODE_FILE, "thread_info": R.thread_info}
R.MODE_FILE = _tmp
R.thread_info = lambda: {"provider": "minimax_scale2", "model": "MiniMax-M4", "source": "thread"}
try:
    _buf = _io.StringIO()
    with _ctx.redirect_stdout(_buf):
        _rc = R.cmd_banner(None)
    _out = _buf.getvalue()
    check("banner：一行输出，含 provider / 模式 / 子代理模型 / 主模型",
          _rc == 0 and _out.count("\n") == 1 and "minimax_scale2" in _out
          and "low" in _out and "MiniMax-M3.1-Flash" in _out and "MiniMax-M4" in _out, _out)
    check("banner：不改模式文件", _json.loads(_tmp.read_text(encoding="utf-8"))["mode"] == "low")
finally:
    R.MODE_FILE = _saved["MODE_FILE"]
    R.thread_info = _saved["thread_info"]

print()
print("== %d PASS / %d FAIL ==" % (OK, FAIL))
sys.exit(1 if FAIL else 0)
