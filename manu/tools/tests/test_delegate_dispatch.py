#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""delegate 端到端回归测试（无网络、无真实进程、不碰真实 config / 模式文件 / key）。

做法：临时 config.toml（假 key）＋ 假 probe ＋ 假 subprocess.Popen ＋ 固定时间戳，
然后直接跑 R.main([...])，检查：
  * 自动选号矩阵（ultra / scale）+ 显式 --provider（ultra / scale / scale2）真的接到了 _delegate；
  * 嵌套 fork 防护真的接在 delegate / delegate-ultra 入口（exit 2，且不探测、不起进程）；
  * 消耗模式真的注入 wrapper（low=Flash / high=M4），且与 provider 无关；
  * 🔴 key 绝不进 wrapper / 日志 / state.json / stdout / 进程 argv；
  * 同一秒内连续两次派发不会互相覆盖（wrapper / log / state 撞名）。

用法：python3 manu/tools/tests/test_delegate_dispatch.py
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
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


K_ULTRA = "sk-cp-" + "U" * 119
K_SCALE = "sk-cp-" + "S" * 119
K_SCALE2 = "sk-cp-" + "2" * 119
ALL_KEYS = (K_ULTRA, K_SCALE, K_SCALE2)
NAME_OF = {K_ULTRA: R.ULTRA, K_SCALE: R.SCALE, K_SCALE2: R.SCALE2}

CFG_TOML = '''model = "MiniMax-M4"
model_provider = "minimax_scale"

[agents]
default_subagent_model = "MiniMax-M3.1-Flash"
max_depth = 1

[model_providers.minimax_ultra]
experimental_bearer_token = "%s"

[model_providers.minimax_scale]
experimental_bearer_token = "%s"

[model_providers.minimax_scale2]
experimental_bearer_token = "%s"
''' % (K_ULTRA, K_SCALE, K_SCALE2)

TS = "20990101T000000"            # 固定时间戳 ⇒ /tmp 路径可预测、不会撞真实派发


def q(iv, wk=None, ok=True):
    if not ok:
        return {"ok": False, "error": "fake probe failure"}
    return {"ok": True, "interval_pct": iv, "weekly_pct": (iv if wk is None else wk)}


class Dispatch:
    """跑一次 main() 并把产物收齐（wrapper / log / state / stdout / argv）。"""

    def __init__(self, argv, quotas, mode="low", precreate=None, task=None, workdir=None,
                 child=None, cmd="delegate"):
        """child=None ⇒ 模拟前台（清掉 MMX_ROUTER_CHILD）；child="1" ⇒ 模拟 fork 内部。

        本测试可能在**路由器自己的 fork 里**被跑到（那时环境里就带着 MMX_ROUTER_CHILD=1，
        祖先进程也是 wrapper / codex exec fork）⇒ 这里把 inside_router_fork 换成只看 env 的
        桩，让「前台 / fork 内」两种情形都由参数决定，结果可复现。祖先 argv 判定另有
        test_nested_fork_guard.py 的纯函数测试覆盖。
        """
        self.tmp = Path(tempfile.mkdtemp(prefix="dispatch_"))
        self.cfg = self.tmp / "config.toml"
        self.cfg.write_text(CFG_TOML, encoding="utf-8")
        self.mode_file = self.tmp / "mode.json"
        self.mode_file.write_text(json.dumps({"mode": mode}), encoding="utf-8")
        self.task = self.tmp / "task.md"
        self.task.write_text("task body（不含 key）", encoding="utf-8")
        self.wd = self.tmp / "wd"
        self.wd.mkdir()
        task_arg = str(task if task is not None else self.task)
        wd_arg = str(workdir if workdir is not None else self.wd)
        self.calls = {"probe": [], "popen": []}
        self.precreate = dict(precreate or {})
        for p, body in self.precreate.items():
            Path(p).write_text(body, encoding="utf-8")

        class FakeProc:
            pid = 424242

        def fake_probe(key, bucket=R.BUCKET, timeout=90):
            self.calls["probe"].append(key)
            return quotas[NAME_OF[key]]

        class FakeSub:
            DEVNULL = subprocess.DEVNULL
            STDOUT = subprocess.STDOUT

            @staticmethod
            def Popen(args, **kw):  # noqa: N802 —— 与 subprocess 同名
                self.calls["popen"].append((list(args), kw))
                return FakeProc()

        self._saved = {n: getattr(R, n) for n in
                       ("CONFIG", "MODE_FILE", "probe", "subprocess", "time",
                        "inside_router_fork")}
        R.CONFIG = self.cfg
        R.MODE_FILE = self.mode_file
        R.probe = fake_probe
        R.subprocess = FakeSub
        R.time = types.SimpleNamespace(strftime=lambda fmt: TS)
        R.inside_router_fork = lambda: (
            "env %s=%s" % (R.CHILD_ENV, child) if child else "")
        self._child = os.environ.get(R.CHILD_ENV)
        if child:
            os.environ[R.CHILD_ENV] = child
        else:
            os.environ.pop(R.CHILD_ENV, None)
        buf = io.StringIO()
        self.exc = None
        try:
            with contextlib.redirect_stdout(buf):
                self.rc = R.main([cmd, "--task-file", task_arg,
                                  "--workdir", wd_arg] + list(argv))
        except BaseException as e:  # noqa: BLE001
            self.rc, self.exc = None, e
        finally:
            for n, v in self._saved.items():
                setattr(R, n, v)
            if self._child is None:
                os.environ.pop(R.CHILD_ENV, None)
            else:
                os.environ[R.CHILD_ENV] = self._child
        self.stdout = buf.getvalue()
        self.doc = {}
        lines = [ln for ln in self.stdout.strip().splitlines() if ln.strip()]
        if lines:
            try:
                self.doc = json.loads(lines[-1])
            except ValueError:
                self.doc = {}

    # -- 产物读取 ----------------------------------------------------------
    def _read(self, p):
        try:
            return Path(p).read_text(encoding="utf-8", errors="replace")
        except (OSError, TypeError):
            return ""

    @property
    def wrapper_path(self):
        lp = self.doc.get("log_path") or ""
        return lp[:-4] + ".sh" if lp.endswith(".log") else ""

    @property
    def wrapper(self):
        return self._read(self.wrapper_path)

    @property
    def log(self):
        return self._read(self.doc.get("log_path"))

    @property
    def state_text(self):
        return self._read(self.doc.get("state_path"))

    @property
    def state(self):
        try:
            return json.loads(self.state_text)
        except ValueError:
            return {}

    @property
    def popen_argv(self):
        return self.calls["popen"][0][0] if self.calls["popen"] else []

    def blobs(self):
        """所有可能外泄 key 的文本 / argv。"""
        return [self.stdout, self.wrapper, self.log, self.state_text,
                " ".join(self.popen_argv), json.dumps(self.calls["popen"], default=str)]

    def cleanup(self):
        for k in ("log_path", "rc_path", "last_message_path", "state_path"):
            p = self.doc.get(k)
            if p:
                try:
                    Path(p).unlink()
                except OSError:
                    pass
        if self.wrapper_path:
            try:
                Path(self.wrapper_path).unlink()
            except OSError:
                pass
        for p in self.precreate:
            try:
                Path(p).unlink()
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)


QUOTAS_ULTRA = {R.ULTRA: q(80), R.SCALE: q(100, 25), R.SCALE2: q(100, 95)}


# ---- 1) ultra 够 ⇒ ultra；low 模式注入 Flash；fork sid 透传
d = Dispatch(["--fork", "sid-123"], QUOTAS_ULTRA, mode="low")
check("ultra 够 ⇒ delegated", d.rc == 0 and d.doc.get("delegated") is True
      and d.doc.get("provider") == R.ULTRA, (d.rc, d.doc.get("provider")))
check("wrapper 写死 ultra provider", 'model_provider="minimax_ultra"' in d.wrapper, d.wrapper[:80])
check("low 模式注入 Flash", 'agents.default_subagent_model="MiniMax-M3.1-Flash"' in d.wrapper)
check("wrapper 仍标记 MMX_ROUTER_CHILD", "export MMX_ROUTER_CHILD=1" in d.wrapper)
check("wrapper 权限 0700", d.wrapper_path and (os.stat(d.wrapper_path).st_mode & 0o777) == 0o700,
      d.wrapper_path)
check("wrapper argv 顺序 = wrapper task workdir last rc fork_sid",
      len(d.popen_argv) == 6 and d.popen_argv[1] == str(d.task)
      and d.popen_argv[2] == str(d.wd) and d.popen_argv[5] == "sid-123", d.popen_argv)
check("state 记录 provider / 模式 / 生效子模型 / fork sid",
      d.doc.get("provider") == R.ULTRA and d.doc.get("mode") == "low"
      and d.doc.get("subagent_model") == "MiniMax-M3.1-Flash"
      and d.doc.get("main_model") == "MiniMax-M4"
      and d.doc.get("fork_session_id") == "sid-123", d.doc)
check("日志头记录实际生效分档", "provider=minimax_ultra" in d.log
      and "subagent_model=MiniMax-M3.1-Flash" in d.log, d.log[:120])
check("state.json 落盘且可解析", d.state.get("pid") == 424242, d.state_text[:80])
check("🔴 key 不进 wrapper / 日志 / state / stdout / argv",
      all(k not in b for k in ALL_KEYS for b in d.blobs())
      and all("sk-cp-" not in b for b in d.blobs()),
      [b[:60] for b in d.blobs() if "sk-cp-" in b])
d.cleanup()

# ---- 2) high 模式注入 M4（与 provider 无关）；非 fork 分支 fork_sid 为空
d = Dispatch([], QUOTAS_ULTRA, mode="high")
check("high 模式注入 M4", d.rc == 0 and 'agents.default_subagent_model="MiniMax-M4"' in d.wrapper
      and d.doc.get("subagent_model") == "MiniMax-M4", (d.rc, d.doc.get("subagent_model")))
check("非 fork 分支 fork_sid 为空", d.popen_argv and d.popen_argv[5] == "", d.popen_argv)
check("high 模式无分档告警", d.doc.get("model_tier_warn") is None, d.doc.get("model_tier_warn"))
d.cleanup()

# ---- 3) --mode 只覆盖本次派发，不改模式文件
d = Dispatch(["--mode", "high"], QUOTAS_ULTRA, mode="low")
check("--mode high 覆盖本次", d.rc == 0 and d.doc.get("mode") == "high"
      and d.doc.get("mode_source") == "cli"
      and 'default_subagent_model="MiniMax-M4"' in d.wrapper)
check("--mode 不写模式文件", json.loads(d.mode_file.read_text(encoding="utf-8"))["mode"] == "low")
d.cleanup()

# ---- 4) 自动选号**永不**选 scale2（主 scale 用量再高也只用 scale）
QUOTAS_SCALE2 = {R.ULTRA: q(2), R.SCALE: q(5, 5), R.SCALE2: q(90)}
d = Dispatch([], QUOTAS_SCALE2, mode="low")
check("ultra 不够 + 主 scale 用量 95% ⇒ 仍走 scale（自动选号不看 scale2）",
      d.rc == 0 and d.doc.get("provider") == R.SCALE
      and "model_provider=\"minimax_scale\"" in d.wrapper, (d.rc, d.doc.get("provider")))
check("自动选号不探测 scale2", R.SCALE2 not in [NAME_OF[k] for k in d.calls["probe"]],
      d.calls["probe"])
d.cleanup()

# ---- 4b) 显式 --provider scale2 ⇒ 走 scale2（注入仍跟随模式）
d = Dispatch(["--provider", R.SCALE2], QUOTAS_SCALE2, mode="low")
check("--provider scale2 ⇒ scale2", d.rc == 0 and d.doc.get("provider") == R.SCALE2
      and "model_provider=\"minimax_scale2\"" in d.wrapper, (d.rc, d.doc.get("provider")))
check("scale2 fork 同样注入 Flash", "agents.default_subagent_model=\"MiniMax-M3.1-Flash\"" in d.wrapper)
check("🔴 scale2 路径同样不漏 key", all(k not in b for k in ALL_KEYS for b in d.blobs()))
check("显式指定时 auto_selected=false", d.doc.get("auto_selected") is False,
      d.doc.get("auto_selected"))
check("显式指定只探测被指定的账号", [NAME_OF[k] for k in d.calls["probe"]] == [R.SCALE2],
      d.calls["probe"])
d.cleanup()

# ---- 4c) 显式 --provider scale ⇒ scale（不被 ultra 优先覆盖）
d = Dispatch(["--provider", R.SCALE], QUOTAS_ULTRA, mode="low")
check("--provider scale ⇒ scale（即使 ultra 够）", d.rc == 0 and d.doc.get("provider") == R.SCALE,
      (d.rc, d.doc.get("provider")))
check("显式 scale 只探测 scale", [NAME_OF[k] for k in d.calls["probe"]] == [R.SCALE],
      d.calls["probe"])
d.cleanup()

# ---- 5) ultra 不够 + 主 scale 用量低 ⇒ 主 scale
d = Dispatch([], {R.ULTRA: q(2), R.SCALE: q(50), R.SCALE2: q(90)}, mode="low")
check("ultra 不够 + 主 scale 50% ⇒ scale", d.rc == 0 and d.doc.get("provider") == R.SCALE,
      (d.rc, d.doc.get("provider")))
d.cleanup()

# ---- 6) 显式指定但该账号余量不够 ⇒ exit 1 + delegated=false + 不起进程 + 不写任何文件
d = Dispatch(["--provider", R.SCALE2],
            {R.ULTRA: q(80), R.SCALE: q(100, 25), R.SCALE2: q(2)}, mode="low")
check("显式 scale2 但余量不够 ⇒ 不派发（exit 1）", d.rc == 1 and d.doc.get("delegated") is False
      and not d.calls["popen"] and not d.wrapper_path, (d.rc, d.doc))
check("不派发时只探测被指定的账号", [NAME_OF[k] for k in d.calls["probe"]] == [R.SCALE2],
      d.calls["probe"])
d.cleanup()

# ---- 6b) delegate-ultra（= --provider ultra）ultra 不够 ⇒ 不派发（不自动降级）
d = Dispatch([], {R.ULTRA: q(2), R.SCALE: q(100, 25), R.SCALE2: q(90)}, mode="low",
            cmd="delegate-ultra")
check("delegate-ultra：ultra 不够 ⇒ exit 1 + 不起进程", d.rc == 1
      and d.doc.get("delegated") is False and not d.calls["popen"], (d.rc, d.doc))
d.cleanup()

# ---- 7) 嵌套 fork 防护真的接在入口：exit 2、不探测、不起进程
d = Dispatch([], QUOTAS_ULTRA, mode="low", child="1")
check("fork 内 delegate ⇒ exit 2 + 拒绝原因", d.rc == 2
      and d.doc.get("reason") == "nested-fork-refused", (d.rc, d.doc))
check("fork 内 delegate ⇒ 不探测、不起进程、不写 wrapper",
      not d.calls["probe"] and not d.calls["popen"] and not d.wrapper_path)
d.cleanup()

# delegate-ultra 入口同样被拦（它自己不做选号，直接进 _delegate）
d = Dispatch([], QUOTAS_ULTRA, mode="low", child="1", cmd="delegate-ultra")
check("fork 内 delegate-ultra 同样 exit 2", d.rc == 2
      and d.doc.get("reason") == "nested-fork-refused", (d.rc, d.doc))
d.cleanup()

# --allow-nested 人工放行
d = Dispatch(["--allow-nested"], QUOTAS_ULTRA, mode="low", child="1")
check("--allow-nested 放行", d.rc == 0 and d.doc.get("delegated") is True,
      (d.rc, d.doc.get("reason")))
d.cleanup()

# ---- 8) 任务文件 / workdir 不存在 ⇒ exit 2，且不起进程
d = Dispatch([], QUOTAS_ULTRA, mode="low", task="/nonexistent/task.md")
check("任务文件不存在 ⇒ exit 2 且不起进程", d.rc == 2 and not d.calls["popen"], (d.rc, d.doc))
d.cleanup()
d = Dispatch([], QUOTAS_ULTRA, mode="low", workdir="/nonexistent/wd")
check("workdir 不存在 ⇒ exit 2 且不起进程", d.rc == 2 and not d.calls["popen"], (d.rc, d.doc))
d.cleanup()

# ---- 9) 同一秒内第二次派发不得覆盖第一次的 wrapper / log / state
base = "/tmp/ultra_run_%s" % TS
pre = {base + ".sh": "#!/bin/sh\n# SENTINEL：正在跑的第一次派发\n",
       base + ".log": "SENTINEL-LOG\n",
       base + ".state.json": "{}\n"}
d = Dispatch([], QUOTAS_ULTRA, mode="low", precreate=pre)
check("撞名时换新 base（不覆盖已有 wrapper / log / state）",
      d.rc == 0 and d.doc.get("log_path") not in (base + ".log", "")
      and d.wrapper_path != base + ".sh", (d.rc, d.doc.get("log_path")))
check("已有 wrapper 内容原样保留（没被改写）",
      Path(base + ".sh").read_text(encoding="utf-8") == pre[base + ".sh"])
check("已有 log / state 原样保留",
      Path(base + ".log").read_text(encoding="utf-8") == pre[base + ".log"]
      and Path(base + ".state.json").read_text(encoding="utf-8") == pre[base + ".state.json"])
check("新 base 仍符合 /tmp/ultra_run_*.sh 约定（watch / 嵌套防护靠它识别）",
      R._is_router_child_argv(["/bin/sh", d.wrapper_path]) != "", d.wrapper_path)
check("新 base 仍含 ultra_run（proc_alive 的 needle）", "ultra_run" in (d.wrapper_path or ""))
d.cleanup()

# ---- 10) 超 low（xlow，2026-12-10）：主 agent 也注入 Flash；high / low 不注入主模型
d = Dispatch([], QUOTAS_ULTRA, mode="xlow")
check("xlow：wrapper 注入子代理 Flash ＋ 主模型 Flash",
      d.rc == 0 and 'agents.default_subagent_model="MiniMax-M3.1-Flash"' in d.wrapper
      and '-m "MiniMax-M3.1-Flash"' in d.wrapper, d.wrapper[:220])
check("xlow：state / 日志头记录主模型 Flash",
      d.doc.get("mode") == "xlow" and d.doc.get("main_model") == "MiniMax-M3.1-Flash"
      and d.doc.get("main_model_injected") is True
      and "main_model=MiniMax-M3.1-Flash" in d.log, (d.doc.get("main_model"), d.log[:160]))
check("xlow：无分档告警", d.doc.get("model_tier_warn") is None, d.doc.get("model_tier_warn"))
check("xlow：占位符替换干净", "__MAIN_MODEL_ARGS__" not in d.wrapper
      and "__SUBAGENT_MODEL__" not in d.wrapper)
check("xlow：wrapper 语法合法（sh -n）",
      bool(d.wrapper_path) and subprocess.run(["sh", "-n", d.wrapper_path]).returncode == 0)
check("🔴 xlow 路径同样不漏 key",
      all(k not in b for k in ALL_KEYS for b in d.blobs())
      and all("sk-cp-" not in b for b in d.blobs()))
d.cleanup()

d = Dispatch([], QUOTAS_ULTRA, mode="low")
check("low：不注入主模型（占位符替换成空）",
      d.rc == 0 and "__MAIN_MODEL_ARGS__" not in d.wrapper
      and '-m "' not in d.wrapper and d.doc.get("main_model") == "MiniMax-M4"
      and d.doc.get("main_model_injected") is False, d.wrapper[:220])
check("low：wrapper 语法合法（sh -n）",
      bool(d.wrapper_path) and subprocess.run(["sh", "-n", d.wrapper_path]).returncode == 0)
d.cleanup()

d = Dispatch([], QUOTAS_ULTRA, mode="high")
check("high：不注入主模型",
      d.rc == 0 and '-m "' not in d.wrapper
      and d.doc.get("main_model") == "MiniMax-M4", d.wrapper[:220])
d.cleanup()

d = Dispatch(["--mode", "xlow"], QUOTAS_ULTRA, mode="low")
check("--mode xlow 只覆盖本次派发（不改模式文件）",
      d.rc == 0 and d.doc.get("mode") == "xlow" and d.doc.get("mode_source") == "cli"
      and '-m "MiniMax-M3.1-Flash"' in d.wrapper
      and json.loads(d.mode_file.read_text(encoding="utf-8"))["mode"] == "low",
      (d.doc.get("mode"), d.wrapper[:220]))
d.cleanup()

print("\n[PASS] %d/%d 断言通过" % (OK, OK + FAIL) if not FAIL else
      "\n[FAIL] %d/%d 断言通过" % (OK, OK + FAIL))
sys.exit(1 if FAIL else 0)
