#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mmx_quota_router.py —— **纯本地双账号配额路由器**（Scale 主力 / Ultra 优先消耗）。

【定位】
同一台机器上同时注册两个 MiniMax provider：

  * minimax_scale  —— **主力账号**，主交互会话常驻它（永不中断）
  * minimax_ultra  —— **优先消耗账号**，用来跑可独立执行的重活

两者都写在**同一个** ~/.codex/config.toml 里（provider 段各自一个 token），
本工具负责：查两边的余量、决定新会话该起哪个 provider、并在后台把重活派给 ultra。

【为什么不能用内置 spawn_agent 跨号】
Codex 内置 spawn_agent **强制继承父会话的 model_provider** ⇒ 子代理永远跟着主会话的账号走。
跨账号分流只能靠**另起一个独立进程**：codex exec -c model_provider="minimax_ultra" ...

【🔴 安全红线】
* **Key 绝不进仓库、绝不进日志、绝不进命令行 argv**（argv 会出现在 ps 里）。
  - 探测配额时**不**用 mmx --api-key（那会把 key 塞进 argv）；
    改用**临时 MMX_CONFIG_DIR**（0600 临时目录，用完即删）—— 已实测这版 mmx **不认 MINIMAX_API_KEY**。
  - 派发任务时 codex exec **不带任何 key**（只用 provider 名）。
* 所有输出只打印**脱敏指纹**：前 6 位…**** (md5=前 12 len=N) —— **连尾 4 位都不给**。

【配额字段语义】（实测 mmx quota show）
model_remains[] 每个 bucket 一条：
  * model_name                            bucket 名（general / video …）
  * current_interval_remaining_percent    **短窗口**剩余百分比（general 实测 5 小时）
  * current_weekly_remaining_percent      **周窗口**剩余百分比（实测 7 天，周一 00:00 滚动）
  * start_time / end_time                 短窗口边界（epoch ms）
  * weekly_start_time / weekly_end_time   周窗口边界
  * *_total_count / *_usage_count         次数口径（general 常为 0，**不要**拿它当余量）

【用法】
    python3 manu/tools/mmx_quota_router.py status
    python3 manu/tools/mmx_quota_router.py select-provider --threshold 5
    python3 manu/tools/mmx_quota_router.py delegate-ultra --task-file /tmp/ultra_task_x.md
    python3 manu/tools/mmx_quota_router.py delegate --task-file /tmp/ultra_task_x.md --fork <SESSION_ID>
    python3 manu/tools/mmx_quota_router.py watch --state /tmp/ultra_run_x.state.json --interval 30
    python3 manu/tools/mmx_quota_router.py poll --pid 12345 --log-path /tmp/ultra_run_x.log

【退出码】0 = 成功；1 = 额度不足/被限频（可继续在主力账号上做）；2 = 用法或环境错误。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path

#: Codex 主配置（双 provider 的 token 都从这里读）
CONFIG = Path(os.environ.get("MMX_CODEX_CONFIG", "~/.codex/config.toml")).expanduser()

#: provider 名（与 ~/.codex/config.toml 里的 [model_providers.*] 对齐）
ULTRA = "minimax_ultra"
SCALE = "minimax_scale"

#: 默认阈值：ultra 的 5h 剩余高于它才派活过去
DEFAULT_THRESHOLD = 5.0

#: 用哪个 bucket 的余量做判据
BUCKET = os.environ.get("MMX_BUCKET", "general")

#: mmx 区域
REGION = os.environ.get("MMX_REGION", "cn")

#: mmx 可执行文件
MMP_BIN = os.environ.get("MMX_BIN", "mmx")

#: 429 / 限频特征（日志里出现即判为「ultra 被限频」）
RATE_LIMIT_MARKERS = (
    "429",
    "rate limit",
    "ratelimit",
    "too many requests",
    "quota exceeded",
    "insufficient",
    "usage limit",
)

#: 后台派发用的包装脚本（**不含任何 key**，也不含任务正文）
WRAPPER_SRC = r"""#!/bin/sh
# usage: wrapper.sh <task_file> <workdir> <last_msg_file> <rc_file> <fork_sid>
# 包装 codex exec：结束后把退出码写进 rc_file（父进程已退出 ⇒ 拿不到 waitpid）
# __PROVIDER__ 由调用方替换；$5 非空 ⇒ 走 codex exec fork（带上下文）
trap 'kill -TERM -$$ 2>/dev/null; exit 143' TERM INT
if [ -n "$5" ]; then
  # 🔴 codex exec fork **没有** -C/--cd 与 -s/--sandbox ⇒ 工作目录靠进程 cwd，
  #    沙箱用 -c sandbox_mode= 传。
  codex exec fork -c 'model_provider="__PROVIDER__"' -c 'sandbox_mode="workspace-write"' \
    --skip-git-repo-check -o "$3" "$5" - < "$1"
else
  codex exec -c 'model_provider="__PROVIDER__"' -s workspace-write \
    --skip-git-repo-check -C "$2" -o "$3" - < "$1"
fi
echo $? > "$4"
"""


# ---------------------------------------------------------------- 安全/脱敏
def key_md5(key: str) -> str:
    return hashlib.md5(key.encode()).hexdigest()[:12]


def mask(key: str) -> str:
    """脱敏指纹。**绝不**返回明文，**连尾 4 位都不给**。"""
    if not key:
        return "<empty>"
    return "%s…**** (md5=%s len=%d)" % (key[:6], key_md5(key), len(key))


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------- 读取本机配置
def load_config(path: Path = None) -> dict:
    p = path or CONFIG
    if not p.is_file():
        raise SystemExit("🔴 找不到 Codex 配置：%s" % p)
    with p.open("rb") as fh:
        return tomllib.load(fh)


def provider_keys(cfg: dict) -> dict:
    """从 [model_providers.*] 抽出每个 provider 的 token。"""
    out: dict = {}
    for name, blk in (cfg.get("model_providers") or {}).items():
        tok = (blk or {}).get("experimental_bearer_token")
        if tok:
            out[name] = tok
    return out


def current_provider(cfg: dict) -> str:
    return str(cfg.get("model_provider") or "")


def need_provider_keys(cfg: dict) -> tuple:
    """返回 (ultra_key, scale_key)。缺一个就直接报错退出。"""
    keys = provider_keys(cfg)
    missing = [p for p in (ULTRA, SCALE) if not keys.get(p)]
    if missing:
        raise SystemExit(
            "🔴 配置 %s 里缺 provider：%s\n"
            "   ⇒ 先把 [model_providers.%s] 段（带 experimental_bearer_token）补齐。"
            % (CONFIG, ", ".join(missing), missing[0]))
    return keys[ULTRA], keys[SCALE]


# ---------------------------------------------------------------- 配额探测
def probe(key: str, bucket: str = BUCKET, timeout: int = 90) -> dict:
    """查一个 key 的配额。

    🔴 **key 不进 argv**：用一次性 MMX_CONFIG_DIR（0600）把 key 交给 mmx。
    （实测这版 mmx **不认** MINIMAX_API_KEY，只认配置文件与 --api-key；
      --api-key 会把 key 暴露在 ps 里 ⇒ 不用。）
    """
    if not key:
        return {"ok": False, "error": "没有 key"}
    tmp = Path(tempfile.mkdtemp(prefix="mmxcfg_"))
    try:
        cfg = tmp / "config.json"
        cfg.write_text(json.dumps({"api_key": key, "region": REGION}), encoding="utf-8")
        os.chmod(cfg, 0o600)
        os.chmod(tmp, 0o700)
        env = dict(os.environ, MMX_CONFIG_DIR=str(tmp))
        try:
            r = subprocess.run([MMP_BIN, "--output", "json", "quota", "show"],
                               env=env, capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError:
            return {"ok": False, "error": "%s 不在 PATH" % MMP_BIN}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "timeout"}
        if r.returncode != 0:
            return {"ok": False, "error": (r.stderr or r.stdout).strip()[:200]}
        try:
            doc = json.loads(r.stdout)
        except Exception:
            return {"ok": False, "error": "非 JSON 输出"}
        br = doc.get("base_resp") or {}
        if br.get("status_code") not in (0, None):
            return {"ok": False, "error": "API %s %s" % (br.get("status_code"), br.get("status_msg"))}
        buckets = {m.get("model_name"): m for m in (doc.get("model_remains") or [])}
        b = buckets.get(bucket)
        if not b:
            return {"ok": False, "error": "无 bucket=%s（现有 %s）" % (bucket, sorted(buckets))}
        iv = float(b.get("current_interval_remaining_percent", 0))
        wk = float(b.get("current_weekly_remaining_percent", 0))
        return {
            "ok": True, "bucket": bucket,
            "interval_pct": iv, "weekly_pct": wk, "score": min(iv, wk),
            "interval_status": b.get("current_interval_status"),
            "weekly_status": b.get("current_weekly_status"),
            "interval_end": b.get("end_time"), "weekly_end": b.get("weekly_end_time"),
            "all_buckets": sorted(buckets),
            "key_fingerprint": mask(key),
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def fmt_ts(ms) -> str:
    try:
        return datetime.fromtimestamp(float(ms) / 1000).strftime("%m-%d %H:%M")
    except Exception:
        return "?"


# ---------------------------------------------------------------- status
def cmd_status(a) -> int:
    cfg = load_config()
    ultra_key, scale_key = need_provider_keys(cfg)
    qu = probe(ultra_key)
    qs = probe(scale_key)
    cur = current_provider(cfg)
    print("=== 本机双账号配额（bucket=%s · region=%s）===" % (BUCKET, REGION))
    print("%-16s %10s %8s %8s %-14s %-14s %s" % (
        "PROVIDER", "5h(interval)", "weekly", "score", "5h 重置", "周重置", "判定"))
    for name, q in ((ULTRA, qu), (SCALE, qs)):
        if not q.get("ok"):
            print("%-16s 🔴 %s" % (name, q.get("error")))
            continue
        usable = q["interval_pct"] > a.threshold
        print("%-16s %9.0f%% %7.0f%% %8.0f %-14s %-14s %s" % (
            name, q["interval_pct"], q["weekly_pct"], q["score"],
            fmt_ts(q["interval_end"]), fmt_ts(q["weekly_end"]),
            "✅ 可派发" if usable else "⛔ ≤ %g%%" % a.threshold))
    print()
    print("当前 model_provider = %s" % (cur or "<未设>"))
    print("  %-16s %s" % (ULTRA, mask(ultra_key)))
    print("  %-16s %s" % (SCALE, mask(scale_key)))
    print()
    picked = ULTRA if (qu.get("ok") and qu["interval_pct"] > a.threshold) else SCALE
    print("⇒ select-provider 会选：%s" % picked)
    return 0


# ---------------------------------------------------------------- select-provider
def cmd_select_provider(a) -> int:
    """给 shell 用的**单 token**输出：ultra 5h > threshold ⇒ minimax_ultra，否则 minimax_scale。"""
    cfg = load_config()
    ultra_key, _ = need_provider_keys(cfg)
    q = probe(ultra_key)
    ok = bool(q.get("ok")) and q["interval_pct"] > a.threshold
    chosen = ULTRA if ok else SCALE
    if a.json:
        print(json.dumps({
            "provider": chosen,
            "ultra_5h_remaining": q.get("interval_pct") if q.get("ok") else None,
            "ultra_weekly_remaining": q.get("weekly_pct") if q.get("ok") else None,
            "threshold": a.threshold,
            "reason": ("ultra 5h 余量高于阈值" if ok else
                       ("ultra 5h 余量不高于阈值" if q.get("ok") else "ultra 探测失败 ⇒ 回主力账号")),
        }, ensure_ascii=False))
    else:
        # 🔴 stdout **只有这一个 token**，方便 PROV=$(... select-provider)
        print(chosen)
    return 0


# ---------------------------------------------------------------- delegate-ultra
def cmd_delegate_ultra(a) -> int:
    """显式把任务丢给 **ultra** 账号在后台跑；ultra 不够就**不派发**（不自动降级）。"""
    cfg = load_config()
    ultra_key, _ = need_provider_keys(cfg)
    q = probe(ultra_key)
    ultra_iv = q.get("interval_pct") if q.get("ok") else None
    if not (q.get("ok") and ultra_iv > a.threshold):
        print(json.dumps({
            "delegated": False,
            "reason": ("ultra 探测失败 ⇒ 不派发" if not q.get("ok")
                       else "ultra 5h 余量 %s%% ≤ %g%% ⇒ 不派发" % (ultra_iv, a.threshold)),
            "ultra_5h_remaining": ultra_iv,
            "threshold": a.threshold,
        }, ensure_ascii=False))
        return 1
    return _delegate(a, ULTRA, ultra_iv, auto_selected=False,
                     reason="显式指定 ultra")


def cmd_delegate(a) -> int:
    """**自动选 provider** 的后台派发：ultra 5h > 阈值 ⇒ ultra，否则 ⇒ scale。

    这就是「先烧 ultra、5h 限额触发后改烧 scale」的载体：
    调用方不必关心余量，交给它自己判断；ultra 触顶后自动落到 scale。
    """
    cfg = load_config()
    ultra_key, _ = need_provider_keys(cfg)
    q = probe(ultra_key)
    ultra_iv = q.get("interval_pct") if q.get("ok") else None
    if q.get("ok") and ultra_iv > a.threshold:
        provider = ULTRA
        reason = "ultra 5h 余量 %s%% > %g%% ⇒ 优先消耗 ultra" % (ultra_iv, a.threshold)
    else:
        provider = SCALE
        reason = ("ultra 探测失败 ⇒ 落到 scale" if not q.get("ok")
                  else "ultra 5h 余量 %s%% ≤ %g%%（已消耗 >%g%%）⇒ 改烧 scale"
                       % (ultra_iv, a.threshold, 100 - a.threshold))
    return _delegate(a, provider, ultra_iv, auto_selected=True, reason=reason)


def _delegate(a, provider: str, ultra_iv, auto_selected: bool, reason: str) -> int:
    """真正起后台进程。provider 已定，ultra_iv 只作记录。"""
    cfg = load_config()
    task_file = Path(a.task_file).expanduser()
    if not task_file.is_file():
        sys.stderr.write("🔴 任务文件不存在：%s\n" % task_file)
        return 2
    workdir = Path(a.workdir).expanduser() if a.workdir else Path.cwd()
    if not workdir.is_dir():
        sys.stderr.write("🔴 workdir 不存在：%s\n" % workdir)
        return 2

    ts = time.strftime("%Y%m%dT%H%M%S")
    base = "/tmp/ultra_run_%s" % ts
    log_path = base + ".log"
    rc_path = base + ".rc"
    last_path = base + ".last"
    state_path = base + ".state.json"
    wrapper = base + ".sh"

    fork_sid = (a.fork or "").strip()
    Path(wrapper).write_text(WRAPPER_SRC.replace("__PROVIDER__", provider), encoding="utf-8")
    os.chmod(wrapper, 0o700)

    try:
        fh = open(log_path, "wb")
    except OSError as exc:
        sys.stderr.write("🔴 开日志失败：%r\n" % exc)
        return 2
    try:
        proc = subprocess.Popen(
            [wrapper, str(task_file), str(workdir), last_path, rc_path, fork_sid],
            stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
            cwd=str(workdir), start_new_session=True)
    finally:
        fh.close()

    state = {
        "pid": proc.pid, "provider": provider, "auto_selected": auto_selected,
        "reason": reason, "fork_session_id": fork_sid or None,
        "task_file": str(task_file),
        "workdir": str(workdir), "log_path": log_path, "rc_path": rc_path,
        "last_message_path": last_path, "state_path": state_path,
        "started_at": now_iso(), "ultra_5h_remaining": ultra_iv,
        "threshold": a.threshold,
    }
    Path(state_path).write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8")
    print(json.dumps({"delegated": True, **state}, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------- poll
def _proc_stat(pid: int):
    """读 /proc/<pid>/stat → (ppid, pgrp, sid, state)；读不到返回 None。

    comm 字段可能含空格和括号 ⇒ 从**最后一个** ')' 之后开始切。
    """
    try:
        raw = Path("/proc/%d/stat" % pid).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    try:
        rest = raw[raw.rindex(")") + 1:].split()
        return int(rest[1]), int(rest[2]), int(rest[3]), rest[0]
    except (ValueError, IndexError):
        return None


def collect_tree(pid: int) -> list:
    """收集 pid 的**全部后代**（不含自身），按 /proc 的 ppid 链递归。

    🔴 必须在杀父进程**之前**调用：父一死，后代就被 reparent 到 init，ppid 链就断了。
    codex 的沙箱子进程（codex-linux-sandbox）会自己 setsid ⇒ 既不在包装脚本的
    进程组里、也不在它的会话里，**只有 ppid 链能抓到它**。
    """
    children = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    for entry in entries:
        if not entry.isdigit():
            continue
        p = int(entry)
        st = _proc_stat(p)
        if st is None:
            continue
        children.setdefault(st[0], []).append(p)
    out = []
    seen = {pid}
    stack = [pid]
    while stack:
        cur = stack.pop()
        for c in children.get(cur, ()):
            if c not in seen:
                seen.add(c)
                out.append(c)
                stack.append(c)
    return out


def proc_alive(pid: int, needle: str = "") -> bool:
    """进程是否还活着。带 needle 时再核对 cmdline（防 pid 复用误判）。

    僵尸（state=Z）算**已死**：它只是等着被回收，不会再烧 token。
    """
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    st = _proc_stat(pid)
    if st is None or st[3] == "Z":
        return False
    if needle:
        try:
            cmdline = Path("/proc/%d/cmdline" % pid).read_bytes().replace(b"\x00", b" ").decode(
                "utf-8", "replace")
        except OSError:
            return False
        if needle not in cmdline:
            return False
    return True


def tail(path: str, lines: int = 40) -> list:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return text.splitlines()[-lines:]


def cmd_poll(a) -> int:
    """轮询后台派发：还活着吗？ultra 是不是触顶了？是不是被 429 限频？日志末尾说了什么？"""
    state = {}
    if a.state and Path(a.state).is_file():
        try:
            state = json.loads(Path(a.state).read_text(encoding="utf-8"))
        except Exception:
            state = {}
    pid = a.pid or int(state.get("pid") or 0)
    log_path = a.log_path or state.get("log_path") or ""
    rc_path = state.get("rc_path") or (log_path[:-4] + ".rc" if log_path.endswith(".log") else "")
    last_path = state.get("last_message_path") or (
        log_path[:-4] + ".last" if log_path.endswith(".log") else "")

    alive = proc_alive(pid, needle="ultra_run")
    log_tail = tail(log_path) if log_path else []
    log_blob = "\n".join(log_tail).lower()
    rate_limited = any(m in log_blob for m in RATE_LIMIT_MARKERS)

    rc = None
    if rc_path and Path(rc_path).is_file():
        try:
            rc = int(Path(rc_path).read_text(encoding="utf-8").strip() or "0")
        except Exception:
            rc = None

    summary = ""
    if last_path and Path(last_path).is_file():
        summary = Path(last_path).read_text(encoding="utf-8", errors="replace").strip()

    ultra_iv = None
    ultra_ok = False
    try:
        cfg = load_config()
        ultra_key, _ = need_provider_keys(cfg)
        q = probe(ultra_key)
        ultra_ok = bool(q.get("ok"))
        ultra_iv = q.get("interval_pct") if ultra_ok else None
    except SystemExit:
        ultra_iv = None

    below = (not ultra_ok) or (ultra_iv is not None and ultra_iv <= a.threshold)
    watch_doc = read_watch_result(state.get("state_path") or "")
    out = {
        "watch": watch_doc or None,
        "killed_by_watch": (watch_doc.get("event") == "killed") if watch_doc else False,
        "pid": pid, "alive": alive, "log_path": log_path,
        "exit_code": rc,
        "ultra_5h_remaining": ultra_iv,
        "ultra_below_threshold": below,
        "rate_limited": rate_limited,
        "finished": (not alive) and rc is not None,
        "log_tail": log_tail,
        "summary": summary[-4000:],
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if out["killed_by_watch"] or rate_limited or (below and alive):
        return 1
    return 0


def kill_group(pid: int, grace: float = 5.0) -> dict:
    """终止后台派发的**整棵进程树**（包装脚本 + codex + 沙箱 + 工具命令）。

    🔴 只 killpg 不够：codex 的沙箱子进程会自己 setsid 逃出进程组和会话，
    包装脚本一死它就被 reparent 到 init，killpg 根本够不着 ⇒ 留下孤儿继续烧 ultra。
    所以：先按 ppid 链抓后代快照，再对「进程组 + 每个后代 pid」一起发信号。
    先 SIGTERM 给 grace 秒，仍存活再 SIGKILL（SIGKILL 前会再抓一次新增后代）。
    """
    import signal as _sig
    if not pid or pid <= 0:
        return {"killed": False, "error": "no pid"}
    tree = collect_tree(pid)  # ① 先抓后代快照（父死后 ppid 链就断了）
    targets = [pid] + tree
    steps = []
    for sgn, wait in ((_sig.SIGTERM, grace), (_sig.SIGKILL, 0.0)):
        name = _sig.Signals(sgn).name
        try:
            os.killpg(pid, sgn)
            steps.append("killpg:%s" % name)
        except (ProcessLookupError, PermissionError):
            pass
        # ② 沙箱自建进程组 ⇒ 只能按 pid 逐个补刀
        hit = 0
        for t in targets:
            try:
                os.kill(t, sgn)
                hit += 1
            except (ProcessLookupError, PermissionError):
                pass
        steps.append("%s×%d" % (name, hit))
        if not wait:
            break
        deadline = time.time() + wait
        while time.time() < deadline:
            if not any(proc_alive(t) for t in targets):
                break
            time.sleep(0.2)
        if not any(proc_alive(t) for t in targets):
            break
        # ③ grace 期间可能又起了新子进程 ⇒ SIGKILL 前再扩一次
        if sgn == _sig.SIGTERM:
            known = set(targets)
            for t in list(targets):
                for d in collect_tree(t):
                    if d not in known:
                        known.add(d)
                        targets.append(d)
    survivors = [t for t in targets if proc_alive(t)]
    return {"killed": not survivors, "signals": steps,
            "tree_size": len(targets) - 1, "survivors": survivors}


def write_watch_result(state_path: str, doc: dict) -> None:
    try:
        Path(state_path).with_suffix(".watch.json").write_text(
            json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def read_watch_result(state_path: str) -> dict:
    if not state_path:
        return {}
    try:
        return json.loads(Path(state_path).with_suffix(".watch.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------- 改默认 provider
def set_default_provider(path: Path, name: str) -> dict:
    """把 config.toml 的默认 model_provider 改成 name。

    备份 → 改 → 读回校验，校验失败自动回滚。返回结果 dict（不打印）。
    """
    if name not in (ULTRA, SCALE):
        return {"ok": False, "error": "name 只能是 %s / %s" % (ULTRA, SCALE)}
    if not path.is_file():
        return {"ok": False, "error": "找不到配置：%s" % path}
    old = path.read_text(encoding="utf-8")
    m = re.search(r'^model_provider\s*=\s*"([^"]*)"', old, re.M)
    if not m:
        return {"ok": False, "error": "配置里没有 model_provider 行"}
    prev = m.group(1)
    bak = path.with_suffix(path.suffix + ".bak_provider_%s" % time.strftime("%Y%m%dT%H%M%S"))
    shutil.copy2(path, bak)
    new = old[:m.start()] + 'model_provider = "%s"' % name + old[m.end():]
    path.write_text(new, encoding="utf-8")
    back = path.read_text(encoding="utf-8")
    if ('model_provider = "%s"' % name) not in back:
        shutil.copy2(bak, path)
        return {"ok": False, "error": "读回校验失败，已回滚", "from": prev, "to": name,
                "backup": str(bak)}
    return {"ok": True, "from": prev, "to": name, "config": str(path), "backup": str(bak)}


def prune_backups(path: Path, keep: int = 5) -> int:
    """只保留最近 keep 个 .bak_provider_*（防定时器反复翻号把目录撑爆）。"""
    try:
        cands = sorted(path.parent.glob(path.name + ".bak_provider_*"),
                       key=lambda x: x.stat().st_mtime, reverse=True)
    except OSError:
        return 0
    n = 0
    for old in cands[keep:]:
        try:
            old.unlink()
            n += 1
        except OSError:
            pass
    return n


def cmd_use_provider(a) -> int:
    """改 ~/.codex/config.toml 里的**默认** model_provider（带备份 → 改 → 读回校验）。

    🔴 只对**之后新开**的会话生效；已经在跑的会话不会换号（Codex 启动时读配置）。
    """
    path = Path(a.config).expanduser() if a.config else CONFIG
    res = set_default_provider(path, a.name)
    if not res.get("ok"):
        sys.stderr.write("🔴 %s\n" % res.get("error"))
        return 2
    res["note"] = "只对之后新开的会话生效"
    print(json.dumps(res, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------- autoswitch（定时器入口）
def cmd_autoswitch(a) -> int:
    """**定时器入口**：按 ultra 的 5h 余量自动翻默认 provider（带滞回 + 幂等）。

    规则
      * ultra 5h ≤ threshold                    ⇒ 默认改 minimax_scale
      * ultra 5h >  threshold + recover_margin   ⇒ 默认改回 minimax_ultra
      * 落在 (threshold, threshold+margin] 滞回带 ⇒ **不动**（防来回横跳）
      * 探测失败                                 ⇒ 默认改 minimax_scale（fail-safe，避免 429）

    🔴 只影响**之后新开**的会话（Codex 启动时读 config.toml）。
    """
    path = Path(a.config).expanduser() if a.config else CONFIG
    cfg = load_config(path)
    cur = current_provider(cfg)
    ultra_key = provider_keys(cfg).get(ULTRA)
    if not ultra_key:
        print(json.dumps({"ok": False, "error": "配置里没有 %s 的 token" % ULTRA},
                         ensure_ascii=False))
        return 2

    q = probe(ultra_key)
    iv = q.get("interval_pct") if q.get("ok") else None
    hi = a.threshold + a.recover_margin

    if not q.get("ok"):
        target = SCALE
        why = "ultra 探测失败（%s）⇒ fail-safe 落 scale" % q.get("error")
    elif iv <= a.threshold:
        target = SCALE
        why = ("ultra 5h 余量 %s%% ≤ %g%%（已消耗 >%g%%）⇒ 改烧 scale"
               % (iv, a.threshold, 100 - a.threshold))
    elif iv > hi:
        target = ULTRA
        why = "ultra 5h 余量 %s%% > %g%%（阈值+滞回）⇒ 改回 ultra" % (iv, hi)
    else:
        target = cur if cur in (ULTRA, SCALE) else SCALE
        why = ("ultra 5h 余量 %s%% 落在滞回带 (%g%%, %g%%] ⇒ 不动"
               % (iv, a.threshold, hi))

    out = {
        "checked_at": now_iso(),
        "ultra_5h_remaining": iv,
        "probe_ok": bool(q.get("ok")),
        "current_default": cur,
        "target": target,
        "changed": False,
        "reason": why,
    }

    if target != cur:
        if a.dry_run:
            out["reason"] += "（dry-run，未落盘）"
        else:
            res = set_default_provider(path, target)
            out["set_result"] = res
            if not res.get("ok"):
                out["ok"] = False
                print(json.dumps(out, ensure_ascii=False))
                return 2
            out["changed"] = True
            out["pruned_backups"] = prune_backups(path, keep=a.keep_backups)
    out["ok"] = True
    print(json.dumps(out, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------- watch（监控 + 主动掐断）
def cmd_watch(a) -> int:
    """**监控后台派发并在 ultra 触顶时主动掐断**。

    每 interval 秒一轮：
      * 进程已结束              ⇒ event=finished（带 exit_code）
      * ultra 5h ≤ threshold    ⇒ **SIGTERM 整棵进程树**，event=killed（reason=ultra 触顶）
      * 日志里出现 429/限频     ⇒ **SIGTERM 整棵进程树**，event=killed（reason=429）
      * 探测连续失败 ≥ N 次     ⇒ 掐断（fail-safe，默认 3 次）
      * 否则继续等

    退出码：0 = 正常结束；1 = **被掐断/触顶 ⇒ 主会话应接管**；2 = 环境错误。
    """
    sp = Path(a.state).expanduser()
    if not sp.is_file():
        sys.stderr.write("🔴 state 文件不存在：%s\n" % sp)
        return 2
    try:
        state = json.loads(sp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        sys.stderr.write("🔴 state 读不了：%r\n" % exc)
        return 2

    pid = int(state.get("pid") or 0)
    log_path = state.get("log_path") or ""
    rc_path = state.get("rc_path") or ""
    if not pid or not log_path:
        sys.stderr.write("🔴 state 里缺 pid / log_path\n")
        return 2

    cfg = load_config()
    ultra_key = provider_keys(cfg).get(ULTRA)
    if not ultra_key:
        sys.stderr.write("🔴 配置里没有 %s 的 token\n" % ULTRA)
        return 2

    fails = 0
    ticks = 0
    while True:
        ticks += 1
        alive = proc_alive(pid, needle="ultra_run")

        # ① 正常结束？
        if not alive:
            rc = None
            if rc_path and Path(rc_path).is_file():
                try:
                    rc = int(Path(rc_path).read_text(encoding="utf-8").strip() or "0")
                except (OSError, ValueError):
                    rc = None
            doc = {"event": "finished", "exit_code": rc, "ticks": ticks,
                   "pid": pid, "log_path": log_path, "checked_at": now_iso()}
            write_watch_result(str(sp), doc)
            print(json.dumps(doc, ensure_ascii=False))
            return 0

        # ② 429 / 限频？
        blob = "\n".join(tail(log_path, 80)).lower()
        if any(m in blob for m in RATE_LIMIT_MARKERS):
            res = kill_group(pid)
            doc = {"event": "killed", "reason": "429 / 限频",
                   "kill": res, "ticks": ticks, "pid": pid,
                   "log_path": log_path, "checked_at": now_iso(),
                   "action": "主会话应读取日志末尾 + git diff 接管"}
            write_watch_result(str(sp), doc)
            print(json.dumps(doc, ensure_ascii=False))
            return 1

        # ③ ultra 余量
        q = probe(ultra_key)
        iv = q.get("interval_pct") if q.get("ok") else None
        if not q.get("ok"):
            fails += 1
            if fails >= a.probe_fail_kill_after:
                res = kill_group(pid)
                doc = {"event": "killed", "reason": "ultra 探测连续失败 %d 次 ⇒ fail-safe" % fails,
                       "kill": res, "ticks": ticks, "pid": pid, "log_path": log_path,
                       "checked_at": now_iso(),
                       "action": "主会话应读取日志末尾 + git diff 接管"}
                write_watch_result(str(sp), doc)
                print(json.dumps(doc, ensure_ascii=False))
                return 1
        else:
            fails = 0
            if iv <= a.threshold:
                res = kill_group(pid)
                doc = {"event": "killed",
                       "reason": "ultra 5h 余量 %s%% ≤ %g%%（已消耗 >%g%%）"
                                 % (iv, a.threshold, 100 - a.threshold),
                       "ultra_5h_remaining": iv, "kill": res, "ticks": ticks,
                       "pid": pid, "log_path": log_path, "checked_at": now_iso(),
                       "action": "主会话应读取日志末尾 + git diff 接管"}
                write_watch_result(str(sp), doc)
                print(json.dumps(doc, ensure_ascii=False))
                return 1

        if a.once:
            doc = {"event": "running", "ticks": ticks, "pid": pid,
                   "ultra_5h_remaining": iv, "checked_at": now_iso()}
            print(json.dumps(doc, ensure_ascii=False))
            return 0
        time.sleep(a.interval)


# ---------------------------------------------------------------- CLI
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="纯本地双账号配额路由器（Scale 主力 / Ultra 优先消耗）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("status", help="查本机 minimax_ultra / minimax_scale 的 5h 与周余量")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD,
                   help="ultra 5h 余量高于它才算可用（默认 %g）" % DEFAULT_THRESHOLD)
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("select-provider", help="输出该用哪个 provider（单 token，供 shell 用）")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    p.add_argument("--json", action="store_true", help="输出 JSON 而不是单 token")
    p.set_defaults(fn=cmd_select_provider)

    p = sub.add_parser("delegate", help="自动选 provider 的后台派发（ultra 优先，触顶即 scale）")
    p.add_argument("--task-file", required=True, help="任务指令文件")
    p.add_argument("--workdir", default=None, help="工作目录（默认当前目录）")
    p.add_argument("--fork", default=None, metavar="SESSION_ID",
                   help="fork 该会话（带上下文）而不是开全新会话")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    p.set_defaults(fn=cmd_delegate)

    p = sub.add_parser("delegate-ultra", help="显式把任务丢给 ultra 账号在后台跑（不够就不派）")
    p.add_argument("--task-file", required=True, help="任务指令文件")
    p.add_argument("--workdir", default=None, help="工作目录（默认当前目录）")
    p.add_argument("--fork", default=None, metavar="SESSION_ID",
                   help="fork 该会话（带上下文）而不是开全新会话")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    p.set_defaults(fn=cmd_delegate_ultra)

    p = sub.add_parser("use-provider", help="改默认 model_provider（只影响之后新开的会话）")
    p.add_argument("name", choices=[ULTRA, SCALE])
    p.add_argument("--config", default="", help="目标 config.toml（默认本机）")
    p.set_defaults(fn=cmd_use_provider)

    p = sub.add_parser("autoswitch", help="★ 定时器入口：按 ultra 5h 余量自动翻默认 provider")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD,
                   help="ultra 5h ≤ 它 ⇒ 翻到 scale（默认 %g）" % DEFAULT_THRESHOLD)
    p.add_argument("--recover-margin", type=float, default=10.0,
                   help="滞回：ultra 5h 要 > 阈值+margin 才翻回 ultra（默认 10）")
    p.add_argument("--keep-backups", type=int, default=5,
                   help="只保留最近 N 个 .bak_provider_*（默认 5）")
    p.add_argument("--dry-run", action="store_true", help="只判不落盘")
    p.add_argument("--config", default="", help="目标 config.toml（默认本机）")
    p.set_defaults(fn=cmd_autoswitch)

    p = sub.add_parser("watch", help="★ 监控后台派发：ultra 触顶 / 429 时主动掐断并报接管")
    p.add_argument("--state", required=True, help="delegate 写出的 state json")
    p.add_argument("--interval", type=float, default=30.0, help="轮询间隔秒（默认 30）")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD,
                   help="ultra 5h ≤ 它就掐断（默认 %g）" % DEFAULT_THRESHOLD)
    p.add_argument("--probe-fail-kill-after", type=int, default=3,
                   help="探测连续失败多少次后 fail-safe 掐断（默认 3）")
    p.add_argument("--once", action="store_true", help="只查一轮就返回")
    p.set_defaults(fn=cmd_watch)

    p = sub.add_parser("poll", help="轮询后台派发进程")
    p.add_argument("--pid", type=int, default=0)
    p.add_argument("--log-path", default="")
    p.add_argument("--state", default="", help="delegate-ultra 写出的 state json")
    p.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD)
    p.set_defaults(fn=cmd_poll)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
