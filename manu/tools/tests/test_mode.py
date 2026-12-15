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

# 7 超 low（xlow，2026-12-10）：主 agent ＋ 子代理都 Flash；high / low 不注入主模型（行为不变）
check("xlow -> 子代理 Flash", R.SUBAGENT_MODELS["xlow"] == "MiniMax-M3.1-Flash")
check("xlow -> 主 agent Flash", R.MAIN_MODELS["xlow"] == "MiniMax-M3.1-Flash")
check("high / low 主 agent 仍是 M4（不变）",
      R.MAIN_MODELS["high"] == "MiniMax-M4" and R.MAIN_MODELS["low"] == "MiniMax-M4")
check("只有 xlow 强制注入主模型", R.FORCE_MAIN_MODEL_MODES == ("xlow",))
check("别名归一 → xlow",
      R.normalize_mode("超low") == "xlow" and R.normalize_mode("UltraLow") == "xlow"
      and R.normalize_mode("superlow") == "xlow" and R.normalize_mode("XLOW") == "xlow")
check("未知 / 空模式归一为空串",
      R.normalize_mode("bogus") == "" and R.normalize_mode(None) == "")

old = R.MODE_FILE
R.MODE_FILE = Path(tempfile.mkdtemp()) / "mode.json"
try:
    r = R.write_mode("xlow")
    info = R.read_mode()
    check("write / read xlow（主 ＋ 子都 Flash）",
          r.get("ok") and info["mode"] == "xlow"
          and info["subagent_model"] == "MiniMax-M3.1-Flash"
          and info["main_model"] == "MiniMax-M3.1-Flash", info)
    r = R.write_mode("超low")
    check("别名落盘为规范名 xlow",
          r.get("ok") and r.get("mode") == "xlow" and R.read_mode()["mode"] == "xlow", r)
    info = R.resolve_mode("ultralow")
    check("--mode 别名（仅本次）",
          info["mode"] == "xlow" and info["source"] == "cli"
          and info["main_model"] == "MiniMax-M3.1-Flash", info)
finally:
    R.MODE_FILE = old

check("wrapper 含主模型占位符（fork / 非 fork 两条分支）",
      R.WRAPPER_SRC.count("__MAIN_MODEL_ARGS__") == 2,
      R.WRAPPER_SRC.count("__MAIN_MODEL_ARGS__"))
check("wrapper 仍不含任何 key", "sk-" not in R.WRAPPER_SRC and "Bearer" not in R.WRAPPER_SRC)

cfg_x = {"model": "MiniMax-M4",
         "agents": {"default_subagent_model": "MiniMax-M3.1-Flash", "max_depth": 1}}
t = R.resolved_models(cfg_x, mode="xlow", injected_subagent="MiniMax-M3.1-Flash",
                      injected_main="MiniMax-M3.1-Flash")
check("xlow 注入主模型 ⇒ 实际主 = Flash / 无告警",
      t["main_model"] == "MiniMax-M3.1-Flash" and t["config_main_model"] == "MiniMax-M4"
      and t["mode_main_model"] == "MiniMax-M3.1-Flash"
      and t["main_model_injected"] is True and t["model_tier_warn"] is None, t)
t = R.resolved_models(cfg_x, mode="xlow", injected_subagent="MiniMax-M3.1-Flash")
check("xlow 但主模型没降档 ⇒ 告警",
      t["model_tier_warn"] and "主 agent" in t["model_tier_warn"], t)
t = R.resolved_models(cfg_x, mode="low", injected_subagent="MiniMax-M3.1-Flash")
check("low 不注入主模型（行为不变）",
      t["main_model"] == "MiniMax-M4" and t["main_model_injected"] is False
      and t["model_tier_warn"] is None, t)

c = Path(tempfile.mkdtemp()) / "config.toml"
c.write_text('model_provider = "minimax_scale"\nmodel = "MiniMax-M4"  # 主模型\n\n[agents]\n'
             'default_subagent_model = "MiniMax-M3.1-Flash"\n\n[tui]\nx = 1\n',
             encoding="utf-8")
res = R.set_main_model(c, "MiniMax-M3.1-Flash")
cfg2 = tomllib.loads(c.read_text(encoding="utf-8"))
check("set_main_model 改顶层 model（保留注释 / 其它键 / 备份）",
      res.get("ok") and res.get("from") == "MiniMax-M4"
      and cfg2["model"] == "MiniMax-M3.1-Flash"
      and cfg2["model_provider"] == "minimax_scale"
      and cfg2["agents"]["default_subagent_model"] == "MiniMax-M3.1-Flash"
      and "# 主模型" in c.read_text(encoding="utf-8")
      and Path(res.get("backup", "/nonexistent")).is_file(), (res, cfg2))
res = R.set_main_model(c, "MiniMax-M3.1-Flash")
baks_before = sorted(p.name for p in c.parent.glob("config.toml.bak_main_*"))
res = R.set_main_model(c, "MiniMax-M3.1-Flash")
check("已是目标值 ⇒ unchanged 且不留备份",
      res.get("ok") and res.get("unchanged") is True and res.get("backup") is None
      and sorted(p.name for p in c.parent.glob("config.toml.bak_main_*")) == baks_before
      and len(baks_before) == 1, (res, baks_before))

c2 = Path(tempfile.mkdtemp()) / "config.toml"
c2.write_text('model_provider = "minimax_scale"\n\n[agents]\nmax_depth = 1\n', encoding="utf-8")
res = R.set_main_model(c2, "MiniMax-M3.1-Flash")
cfg3 = tomllib.loads(c2.read_text(encoding="utf-8"))
check("顶层缺 model ⇒ 插入且不破坏段",
      res.get("ok") and cfg3["model"] == "MiniMax-M3.1-Flash"
      and cfg3["agents"]["max_depth"] == 1
      and cfg3["model_provider"] == "minimax_scale", (res, cfg3))

c3 = Path(tempfile.mkdtemp()) / "config.toml"
c3.write_text('[model_providers.minimax_scale]\nmodel = "X"\n', encoding="utf-8")
res = R.set_main_model(c3, "MiniMax-M3.1-Flash")
cfg4 = tomllib.loads(c3.read_text(encoding="utf-8"))
check("段内的 model 不被误改（只动顶层）",
      res.get("ok") and cfg4["model"] == "MiniMax-M3.1-Flash"
      and cfg4["model_providers"]["minimax_scale"]["model"] == "X", (res, cfg4))

# 8 「其他不修改」边界：high / low 不碰自定义主模型；备份不许互相覆盖
check("main_model_sync_needed：xlow 一定写（自定义值 / 缺键也写）",
      R.main_model_sync_needed("xlow", "gpt-5") is True
      and R.main_model_sync_needed("xlow", "") is True)
check("main_model_sync_needed：high / low 只在 M4 / Flash 时写",
      R.main_model_sync_needed("low", "MiniMax-M3.1-Flash") is True
      and R.main_model_sync_needed("low", "MiniMax-M4") is True
      and R.main_model_sync_needed("low", "gpt-5") is False
      and R.main_model_sync_needed("high", "") is False
      and R.main_model_sync_needed("high", None) is False)

c4 = Path(tempfile.mkdtemp()) / "config.toml"
c4.write_text('model = "MiniMax-M4"\n\n[agents]\nmax_depth = 1\n', encoding="utf-8")
r1 = R.set_main_model(c4, "MiniMax-M3.1-Flash")
r2 = R.set_main_model(c4, "MiniMax-M4")
baks = sorted(p.name for p in c4.parent.glob("config.toml.bak_main_*"))
check("同一进程同一秒连切两次 ⇒ 两份独立备份（不互相覆盖）",
      r1.get("ok") and r2.get("ok") and r1["backup"] != r2["backup"] and len(baks) == 2
      and tomllib.loads(Path(r1["backup"]).read_text(encoding="utf-8"))["model"] == "MiniMax-M4"
      and tomllib.loads(Path(r2["backup"]).read_text(encoding="utf-8"))["model"]
      == "MiniMax-M3.1-Flash", (r1, r2, baks))

print()
print("== %d PASS / %d FAIL ==" % (OK, FAIL))
sys.exit(1 if FAIL else 0)
