#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""消耗模式（mode）CLI 回归测试。

无网络、不碰真实 ~/.codex/config.toml / 模式文件 / app-server：
  * `mode model` 的单 token 契约（spawn_agent 直接吃它）；
  * `mode high|low` 的落盘 / 改 config / 备份 / `--no-config`；
  * read_mode 的坏文件 / 未知值 / env 覆盖 / 0600 权限；
  * resolved_models 的告警分支；
  * （模式广播 / app-server 注入已在 2026-12-09 用户简化时删除，本文件不再覆盖）
    ；`mode status` 不再访问 app-server。

用法：python3 manu/tools/tests/test_mode_cli.py
"""
import contextlib
import atexit
import io
import json
import os
import shutil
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


CFG_BODY = ('model = "MiniMax-M4"\nmodel_provider = "minimax_scale"\n\n'
            '[agents]\nmax_depth = 1\ndefault_subagent_model = "MiniMax-M3.1-Flash"\n\n'
            '[tui]\nscreen_reader_detection_done = true\n')

TMPDIRS = []
atexit.register(lambda: [shutil.rmtree(d, ignore_errors=True) for d in TMPDIRS])


class ModeSandbox:
    """临时 MODE_FILE + 临时 config.toml + 断开 app-server，跑 R.main(["mode", ...])。"""

    def __init__(self, mode="low", cfg_body=CFG_BODY):
        self.tmp = Path(tempfile.mkdtemp(prefix="modetest_"))
        TMPDIRS.append(self.tmp)
        self.mode_file = self.tmp / "mode.json"
        if mode is not None:
            self.mode_file.write_text(json.dumps({"mode": mode}), encoding="utf-8")
        self.cfg = self.tmp / "config.toml"
        self.cfg.write_text(cfg_body, encoding="utf-8")
        self._saved = {n: getattr(R, n) for n in ("MODE_FILE",)}
        self._env = {n: os.environ.get(n) for n in (R.MODE_ENV,)}

    def __enter__(self):
        R.MODE_FILE = self.mode_file
        os.environ.pop(R.MODE_ENV, None)
        pass
        return self

    def __exit__(self, *exc):
        R.MODE_FILE = self._saved["MODE_FILE"]
        for n, v in self._env.items():
            if v is None:
                os.environ.pop(n, None)
            else:
                os.environ[n] = v
        return False

    def run(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = R.main(["mode"] + list(args))
        return rc, buf.getvalue()

    def mode(self):
        return json.loads(self.mode_file.read_text(encoding="utf-8"))

    def cfg_text(self):
        return self.cfg.read_text(encoding="utf-8")


# =====================================================================
# 1) `mode model`：单 token（spawn_agent 的 model 参数直接吃它）
# =====================================================================
with ModeSandbox(mode="low") as sb:
    rc, out = sb.run("model")
    check("mode model（low）= 单 token MiniMax-M3.1-Flash",
          rc == 0 and out == "MiniMax-M3.1-Flash\n", repr(out))
    check("mode model 不改任何文件", sb.mode()["mode"] == "low"
          and sb.cfg_text() == CFG_BODY)
with ModeSandbox(mode="high") as sb:
    rc, out = sb.run("model")
    check("mode model（high）= 单 token MiniMax-M4", rc == 0 and out == "MiniMax-M4\n", repr(out))
with ModeSandbox(mode=None) as sb:
    rc, out = sb.run("model")
    check("mode model（无模式文件）= 默认 low ⇒ Flash", rc == 0 and out == "MiniMax-M3.1-Flash\n",
          repr(out))
with ModeSandbox(mode="low") as sb:
    os.environ[R.MODE_ENV] = "high"
    rc, out = sb.run("model")
    check("mode model：env MMX_ROUTER_MODE=high 覆盖文件", rc == 0 and out == "MiniMax-M4\n", repr(out))

# =====================================================================
# 2) `mode high|low`：模式文件 / config.toml / 备份 / 开关
# =====================================================================
with ModeSandbox(mode="low") as sb:
    before = sb.cfg_text()
    rc, out = sb.run("high", "--no-config", "--config", str(sb.cfg))
    doc = json.loads(out)
    check("--no-config：只写模式文件",
          rc == 0 and doc.get("ok") is True and doc.get("mode") == "high"
          and "config" not in doc and "broadcast" not in doc, (rc, doc))
    check("--no-config：config.toml 一字未改、没留备份",
          sb.cfg_text() == before and not list(sb.tmp.glob("config.toml.bak_subagent_*")))
    check("--no-config：模式文件写了 high + M4 + 0600",
          sb.mode()["mode"] == "high" and sb.mode()["subagent_model"] == "MiniMax-M4"
          and (sb.mode_file.stat().st_mode & 0o777) == 0o600, sb.mode())

with ModeSandbox(mode="low") as sb:
    rc, out = sb.run("high", "--config", str(sb.cfg))
    doc = json.loads(out)
    cfg = tomllib.loads(sb.cfg_text())
    check("mode high：模式文件 + config.toml 同步成 M4",
          rc == 0 and sb.mode()["mode"] == "high"
          and cfg["agents"]["default_subagent_model"] == "MiniMax-M4"
          and doc["config"]["ok"] and doc["config"]["from"] == "MiniMax-M3.1-Flash", (rc, doc))
    check("mode high：其它段 / 键没被破坏",
          cfg["model"] == "MiniMax-M4" and cfg["model_provider"] == "minimax_scale"
          and cfg["agents"]["max_depth"] == 1
          and cfg["tui"]["screen_reader_detection_done"] is True, cfg)
    check("mode high：留了备份", Path(doc["config"]["backup"]).is_file(), doc["config"])
    check("mode high：输出里没有任何广播字段", "broadcast" not in doc, doc)

    rc, out = sb.run("status", "--json", "--config", str(sb.cfg))
    st = json.loads(out)
    check("mode status --json：config_in_sync=true",
          rc == 0 and st["mode"] == "high" and st["config_in_sync"] is True, st)

    rc, out = sb.run("low", "--config", str(sb.cfg))
    cfg = tomllib.loads(sb.cfg_text())
    check("mode low：切回 Flash（文件 + config）",
          rc == 0 and sb.mode()["mode"] == "low"
          and cfg["agents"]["default_subagent_model"] == "MiniMax-M3.1-Flash", (rc, out))

with ModeSandbox(mode="low") as sb:
    rc, out = sb.run("status", "--config", str(sb.cfg))
    check("mode status（文本）：exit 0 + 显示当前模式",
          rc == 0 and "low" in out, out)
    check("mode status（文本）：config 与模式一致时不报警告", "不一致" not in out, out)

with ModeSandbox(mode="low") as sb:
    sb.cfg.write_text('model = "MiniMax-M4"\n\n[agents]\nmax_depth = 1\n', encoding="utf-8")
    rc, out = sb.run("status", "--config", str(sb.cfg))
    check("mode status（文本）：config 缺 default_subagent_model ⇒ 提示不一致",
          rc == 0 and "不一致" in out, out)

# =====================================================================
# 3) read_mode / write_mode 边角
# =====================================================================
with ModeSandbox(mode=None) as sb:
    sb.mode_file.write_text("{ not json", encoding="utf-8")
    info = R.read_mode()
    check("read_mode：坏 JSON ⇒ 默认 low", info["mode"] == "low" and info["source"] == "default", info)
    sb.mode_file.write_text(json.dumps({"mode": "medium"}), encoding="utf-8")
    info = R.read_mode()
    check("read_mode：未知模式值 ⇒ 默认 low", info["mode"] == "low" and info["source"] == "default", info)
    sb.mode_file.write_text(json.dumps({"mode": "HIGH"}), encoding="utf-8")
    check("read_mode：大小写不敏感", R.read_mode()["mode"] == "high", R.read_mode())
    os.environ[R.MODE_ENV] = "bogus"
    check("read_mode：非法 env 值被忽略（回落文件）",
          R.read_mode()["mode"] == "high" and R.read_mode()["source"] == str(sb.mode_file), R.read_mode())
    check("write_mode：非法值被拒且不落盘",
          R.write_mode("bogus").get("ok") is False
          and json.loads(sb.mode_file.read_text(encoding="utf-8"))["mode"] == "HIGH")
    nested = sb.tmp / "a" / "b" / "mode.json"
    R.MODE_FILE = nested
    check("write_mode：自动建父目录", R.write_mode("low").get("ok") and nested.is_file())

# =====================================================================
# 4) resolved_models 告警分支
# =====================================================================
base = {"model": "MiniMax-M4",
        "agents": {"default_subagent_model": "MiniMax-M3.1-Flash", "max_depth": 1,
                   "max_concurrent_threads_per_session": 4},
        "features": {"multi_agent_v2": {"expose_spawn_agent_model_overrides": True}}}
t = R.resolved_models(base, mode="low")
check("low + Flash：无告警 / 记录 overrides 开关 / 并发上限",
      t["model_tier_warn"] is None and t["spawn_agent_model_overrides_exposed"] is True
      and t["agents_max_concurrent_threads"] == 4 and t["agents_max_depth"] == 1, t)
t = R.resolved_models({"model": "MiniMax-M4", "agents": {}}, mode="low")
check("未配置 default_subagent_model ⇒ 告警（子代理会回落主模型）",
      t["model_tier_warn"] and "未配置" in t["model_tier_warn"] and t["subagent_model"] is None, t)
t = R.resolved_models(base, mode="high", injected_subagent="MiniMax-M3.1-Flash")
check("high 却注入 Flash ⇒ 告警", t["model_tier_warn"] and "high" in t["model_tier_warn"], t)
t = R.resolved_models(base, mode="low", injected_subagent="MiniMax-M4")
check("low 却注入 M4 ⇒ 告警（没有分档）", t["model_tier_warn"] and "M4" in t["model_tier_warn"], t)
t = R.resolved_models({}, mode="low")
check("空 config：不抛异常", t["main_model"] is None and t["mode"] == "low", t)

# =====================================================================
# 5) set_default_subagent_model：保留行尾注释 / 段在文件末尾 / 文件不存在
# =====================================================================
tmp = Path(tempfile.mkdtemp(prefix="subagent_"))
TMPDIRS.append(tmp)
c = tmp / "config.toml"
c.write_text('model = "MiniMax-M4"\n\n[agents]\n'
             'default_subagent_model = "MiniMax-M3.1-Flash"  # 省额度\nmax_depth = 1\n',
             encoding="utf-8")
res = R.set_default_subagent_model(c, "MiniMax-M4")
txt = c.read_text(encoding="utf-8")
check("改已有键：行尾注释保留", res.get("ok") and "# 省额度" in txt
      and tomllib.loads(txt)["agents"]["default_subagent_model"] == "MiniMax-M4", (res, txt))

c2 = tmp / "tail.toml"
c2.write_text('model = "MiniMax-M4"\n\n[agents]\nmax_depth = 1', encoding="utf-8")  # 末行无换行
res = R.set_default_subagent_model(c2, "MiniMax-M3.1-Flash")
cfg = tomllib.loads(c2.read_text(encoding="utf-8"))
check("[agents] 在文件末尾且末行无换行 ⇒ 插入成功且可解析",
      res.get("ok") and cfg["agents"]["default_subagent_model"] == "MiniMax-M3.1-Flash"
      and cfg["agents"]["max_depth"] == 1, (res, cfg))

res = R.set_default_subagent_model(tmp / "nope.toml", "MiniMax-M4")
check("config 不存在 ⇒ ok=false", res.get("ok") is False, res)

# =====================================================================
# 6) 超 low（xlow，2026-12-10）：主 ＋ 子都 Flash；config.toml 顶层 model 同步；切回 low 恢复 M4
# =====================================================================
with ModeSandbox(mode="low") as sb:
    rc, out = sb.run("xlow", "--config", str(sb.cfg))
    doc = json.loads(out)
    cfg = tomllib.loads(sb.cfg_text())
    check("mode xlow：模式文件 + 子代理 + 主模型全 Flash",
          rc == 0 and sb.mode()["mode"] == "xlow"
          and sb.mode()["subagent_model"] == "MiniMax-M3.1-Flash"
          and sb.mode()["main_model"] == "MiniMax-M3.1-Flash"
          and cfg["agents"]["default_subagent_model"] == "MiniMax-M3.1-Flash"
          and cfg["model"] == "MiniMax-M3.1-Flash"
          and doc["main_model"] == "MiniMax-M3.1-Flash"
          and doc["config"]["ok"] and doc["config_main"]["ok"], (rc, doc))
    check("mode xlow：其它键没被破坏",
          cfg["model_provider"] == "minimax_scale" and cfg["agents"]["max_depth"] == 1
          and cfg["tui"]["screen_reader_detection_done"] is True, cfg)
    rc, out = sb.run("model")
    check("mode model（xlow）= Flash", rc == 0 and out == "MiniMax-M3.1-Flash\n", repr(out))
    rc, out = sb.run("status", "--json", "--config", str(sb.cfg))
    st = json.loads(out)
    check("mode status --json（xlow）：主 / 子都 in_sync",
          rc == 0 and st["mode"] == "xlow" and st["main_model"] == "MiniMax-M3.1-Flash"
          and st["config_main_model"] == "MiniMax-M3.1-Flash"
          and st["config_in_sync"] is True and st["config_main_in_sync"] is True, st)
    rc, out = sb.run("low", "--config", str(sb.cfg))
    cfg = tomllib.loads(sb.cfg_text())
    check("从 xlow 切回 low：主模型恢复 M4 ＋ 子代理 Flash",
          rc == 0 and sb.mode()["mode"] == "low" and cfg["model"] == "MiniMax-M4"
          and cfg["agents"]["default_subagent_model"] == "MiniMax-M3.1-Flash", (rc, out))

with ModeSandbox(mode="low") as sb:
    before = sb.cfg_text()
    rc, out = sb.run("xlow", "--no-config", "--config", str(sb.cfg))
    doc = json.loads(out)
    check("xlow --no-config：只写模式文件，config 一字未改",
          rc == 0 and doc.get("ok") is True and doc.get("mode") == "xlow"
          and "config" not in doc and "config_main" not in doc
          and sb.cfg_text() == before, (rc, doc))

with ModeSandbox(mode="low") as sb:
    rc, out = sb.run("超low", "--config", str(sb.cfg))
    doc = json.loads(out)
    check("别名「超low」= xlow（落盘规范名）",
          rc == 0 and doc["mode"] == "xlow" and sb.mode()["mode"] == "xlow", (rc, doc))

with ModeSandbox(mode="high") as sb:
    rc, out = sb.run("low", "--config", str(sb.cfg))
    doc = json.loads(out)
    check("mode low：主模型已是 M4 ⇒ unchanged、不留 .bak_main_*",
          rc == 0 and doc["config_main"].get("unchanged") is True
          and not list(sb.tmp.glob("config.toml.bak_main_*")), doc.get("config_main"))

# =====================================================================
# 7) 「其他不修改」边界：high / low 不碰自定义主模型；xlow 才强制写；非法 mode 被拒
# =====================================================================
CUSTOM_CFG = ('model = "gpt-5-codex"\nmodel_provider = "minimax_scale"\n\n'
              '[agents]\nmax_depth = 1\ndefault_subagent_model = "MiniMax-M3.1-Flash"\n')
with ModeSandbox(mode="low", cfg_body=CUSTOM_CFG) as sb:
    rc, out = sb.run("low", "--config", str(sb.cfg))
    doc = json.loads(out)
    cfg = tomllib.loads(sb.cfg_text())
    check("自定义主模型 + mode low ⇒ 顶层 model 不动（其他不修改）",
          rc == 0 and cfg["model"] == "gpt-5-codex"
          and doc["config_main"].get("skipped") is True
          and not list(sb.tmp.glob("config.toml.bak_main_*")), (rc, doc.get("config_main")))
    rc, out = sb.run("status", "--json", "--config", str(sb.cfg))
    st = json.loads(out)
    check("status --json：自定义主模型 ⇒ in_sync=false / would_sync=false",
          rc == 0 and st["config_main_model"] == "gpt-5-codex"
          and st["config_main_in_sync"] is False
          and st["config_main_would_sync"] is False, st)
    rc, out = sb.run("status", "--config", str(sb.cfg))
    check("status（文本）：自定义主模型 ⇒ 提示「不动它」而不是「跑 mode 对齐」",
          rc == 0 and "不动它" in out and "跑「mode low」对齐" not in out, out)
    rc, out = sb.run("xlow", "--config", str(sb.cfg))
    cfg = tomllib.loads(sb.cfg_text())
    check("自定义主模型 + mode xlow ⇒ 强制写成 Flash",
          rc == 0 and cfg["model"] == "MiniMax-M3.1-Flash", (rc, out))

with ModeSandbox(mode="low") as sb:
    try:
        sb.run("bogus")
        check("mode bogus ⇒ argparse 拒绝（rc=2）", False)
    except SystemExit as e:
        check("mode bogus ⇒ argparse 拒绝（rc=2）", e.code == 2, e.code)

print("\n[PASS] %d/%d 断言通过" % (OK, OK + FAIL) if not FAIL else
      "\n[FAIL] %d/%d 断言通过" % (OK, OK + FAIL))
sys.exit(1 if FAIL else 0)
