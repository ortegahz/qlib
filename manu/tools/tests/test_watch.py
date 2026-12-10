#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""watch / poll / 进程树掐断的回归测试（无网络、不碰真实 config / key）。

钉住的是「烧额度」相关的安全面：
  * watch 在余量 ≤ 阈值 / 探测连续失败 / 真 429 时**真的把整棵进程树掐掉**
    （含 codex 沙箱那种自己 setsid 逃出进程组的孙进程）；
  * 默认不扫日志 429（fork 日志里满是咱们自己的「429 / 限频」叙述）；
  * watch 按 state 里的 provider 监控（scale / scale2 的 fork 不能拿 ultra 的余量判）；
  * proc_alive：僵尸算死、needle 防 pid 复用。

用法：python3 manu/tools/tests/test_watch.py
"""
import contextlib
import atexit
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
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
CFG_TOML = '''model = "MiniMax-M4"
model_provider = "minimax_scale"

[agents]
default_subagent_model = "MiniMax-M3.1-Flash"

[model_providers.minimax_ultra]
experimental_bearer_token = "%s"

[model_providers.minimax_scale]
experimental_bearer_token = "%s"

[model_providers.minimax_scale2]
experimental_bearer_token = "%s"
''' % (K_ULTRA, K_SCALE, K_SCALE2)

TMP = Path(tempfile.mkdtemp(prefix="watchtest_"))
atexit.register(lambda: __import__("shutil").rmtree(TMP, ignore_errors=True))
CFG = TMP / "config.toml"
CFG.write_text(CFG_TOML, encoding="utf-8")


def q(iv, wk=None, ok=True):
    if not ok:
        return {"ok": False, "error": "fake probe failure"}
    return {"ok": True, "interval_pct": iv, "weekly_pct": (iv if wk is None else wk)}


def _sid(pid):
    st = R._proc_stat(pid)
    return st[2] if st else None


def _children(pid):
    out = []
    for e in os.listdir("/proc"):
        if e.isdigit():
            st = R._proc_stat(int(e))
            if st and st[0] == pid:
                out.append(int(e))
    return out


def spawn_tree():
    """起一棵「像后台派发」的进程树：

    leader 的 argv0 = /tmp/ultra_run_fake.sh（watch 的 proc_alive needle 靠它），
    带一个普通子进程 + 一个**自己 setsid 逃出进程组**的孙进程（模拟 codex 沙箱）。
    返回 (Popen, 逃逸进程 pid)。
    """
    script = ("exec -a /tmp/ultra_run_fake.sh /bin/bash -c "
              "'setsid sleep 60 & sleep 60 & wait'")
    p = subprocess.Popen(["/bin/bash", "-c", script], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    escaped = None
    for _ in range(50):
        kids = _children(p.pid)
        for k in kids:
            if _sid(k) != p.pid:      # 自己 setsid 走了
                escaped = k
        if escaped and len(kids) >= 2:
            break
        time.sleep(0.05)
    return p, escaped


def reap(p):
    """收尾：按 ppid 链把整棵树掐掉（否则 setsid 逃逸的孙进程会变孤儿继续挂着）。"""
    try:
        R.kill_group(p.pid, grace=1.0)
    except Exception:  # noqa: BLE001
        pass
    try:
        p.kill()
    except OSError:
        pass
    try:
        p.wait(timeout=5)
    except Exception:  # noqa: BLE001
        pass


def make_state(name, pid, provider=R.ULTRA, log_text="", rc_text=None):
    base = TMP / name
    log = Path(str(base) + ".log")
    log.write_text(log_text, encoding="utf-8")
    rc = Path(str(base) + ".rc")
    if rc_text is not None:
        rc.write_text(rc_text, encoding="utf-8")
    last = Path(str(base) + ".last")
    state = {"pid": pid, "provider": provider, "log_path": str(log), "rc_path": str(rc),
             "last_message_path": str(last), "state_path": str(base) + ".state.json"}
    sp = Path(state["state_path"])
    sp.write_text(json.dumps(state), encoding="utf-8")
    return sp, state


def run_router(argv, quotas, kill_pid_on_call=None):
    """跑 R.main(argv)，probe 换成假实现（可按 key 给不同结果）。返回 (rc, doc, calls)。"""
    calls = []

    def fake_probe(key, bucket=R.BUCKET, timeout=90):
        calls.append(key)
        if kill_pid_on_call and len(calls) == kill_pid_on_call[0]:
            try:
                os.kill(kill_pid_on_call[1], signal.SIGKILL)
            except OSError:
                pass
        return quotas[key]

    saved = {n: getattr(R, n) for n in ("CONFIG", "probe")}
    R.CONFIG = CFG
    R.probe = fake_probe
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = R.main(list(argv))
    finally:
        for n, v in saved.items():
            setattr(R, n, v)
    doc = {}
    raw = buf.getvalue().strip()
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    for cand in (raw, lines[-1] if lines else ""):
        try:
            doc = json.loads(cand)
            break
        except ValueError:
            doc = {"raw": (lines[-1] if lines else "")[:200]}
    return rc, doc, calls


QUOTAS = {K_ULTRA: q(80), K_SCALE: q(100, 25), K_SCALE2: q(90)}

# =====================================================================
# 1) proc_alive / collect_tree / kill_group
# =====================================================================
check("proc_alive(0/-1) = False", not R.proc_alive(0) and not R.proc_alive(-1))
dead = subprocess.Popen(["/bin/true"])
dead.wait()
check("proc_alive(已退出 pid) = False", not R.proc_alive(dead.pid))

zombie = subprocess.Popen(["/bin/true"])
time.sleep(0.3)
check("僵尸（state=Z）算已死", R._proc_stat(zombie.pid) is not None
      and R._proc_stat(zombie.pid)[3] == "Z" and not R.proc_alive(zombie.pid),
      R._proc_stat(zombie.pid))
zombie.wait()

p, escaped = spawn_tree()
try:
    check("proc_alive：活进程 + needle 命中", R.proc_alive(p.pid, needle="ultra_run"))
    check("proc_alive：needle 不命中 ⇒ False（防 pid 复用）",
          not R.proc_alive(p.pid, needle="no_such_needle_zzz"))
    tree = R.collect_tree(p.pid)
    check("collect_tree 抓到后代（含 setsid 逃逸的孙进程）",
          len(tree) >= 2 and escaped is not None and escaped in tree, (tree, escaped))
    res = R.kill_group(p.pid, grace=2.0)
    check("kill_group：整棵树掐掉、无幸存者", res.get("killed") is True
          and not res.get("survivors"), res)
    check("kill_group：leader 已死", not R.proc_alive(p.pid))
    check("kill_group：setsid 逃逸的孙进程也死了（只 killpg 够不着它）",
          escaped is not None and not R.proc_alive(escaped), escaped)
finally:
    reap(p)

check("kill_group(0) 不动任何进程", R.kill_group(0).get("killed") is False)

# =====================================================================
# 2) watch：环境错误 / 正常结束
# =====================================================================
rc, doc, _ = run_router(["watch", "--state", str(TMP / "nope.state.json")], QUOTAS)
check("watch：state 不存在 ⇒ exit 2", rc == 2)

bad = TMP / "bad.state.json"
bad.write_text(json.dumps({"log_path": str(TMP / "x.log")}), encoding="utf-8")
rc, doc, _ = run_router(["watch", "--state", str(bad)], QUOTAS)
check("watch：state 缺 pid ⇒ exit 2", rc == 2)

sp, st = make_state("fin0", dead.pid, rc_text="0")
rc, doc, calls = run_router(["watch", "--state", str(sp)], QUOTAS)
check("watch：进程已结束 ⇒ event=finished / exit 0 / 不探测",
      rc == 0 and doc.get("event") == "finished" and doc.get("exit_code") == 0
      and not calls, (rc, doc, calls))
check("watch：结果落盘 .watch.json（poll 靠它认「被掐断」）",
      R.read_watch_result(st["state_path"]).get("event") == "finished")

sp, st = make_state("fin3", dead.pid, rc_text="3")
rc, doc, _ = run_router(["watch", "--state", str(sp)], QUOTAS)
check("watch：进程已结束但 rc=3 ⇒ event=finished / exit_code=3 / 自身 exit 0",
      rc == 0 and doc.get("event") == "finished" and doc.get("exit_code") == 3, (rc, doc))

sp, st = make_state("fin_none", dead.pid)
rc, doc, _ = run_router(["watch", "--state", str(sp)], QUOTAS)
check("watch：没有 rc 文件 ⇒ exit_code=None（不瞎报成功）",
      rc == 0 and doc.get("event") == "finished" and doc.get("exit_code") is None, (rc, doc))

# =====================================================================
# 3) watch：余量触顶 ⇒ 掐断整棵树
# =====================================================================
p, escaped = spawn_tree()
try:
    sp, st = make_state("low", p.pid)
    rc, doc, calls = run_router(["watch", "--state", str(sp), "--interval", "0.01"],
                                {K_ULTRA: q(2.0), K_SCALE: q(100, 25), K_SCALE2: q(90)})
    check("watch：5h 余量 2% ≤ 5% ⇒ event=killed / exit 1",
          rc == 1 and doc.get("event") == "killed" and "≤ 5%" in (doc.get("reason") or ""),
          (rc, doc))
    check("watch：掐断后整棵树（含 setsid 逃逸孙进程）都死",
          doc.get("kill", {}).get("killed") is True and not R.proc_alive(p.pid)
          and (escaped is None or not R.proc_alive(escaped)), doc.get("kill"))
    check("watch：killed 落盘 .watch.json + 提示主会话接管",
          R.read_watch_result(st["state_path"]).get("event") == "killed"
          and "接管" in (doc.get("action") or ""))
finally:
    reap(p)

# =====================================================================
# 4) watch：探测连续失败 ⇒ fail-safe 掐断；中途恢复 ⇒ 计数清零
# =====================================================================
p, escaped = spawn_tree()
try:
    sp, st = make_state("pfail", p.pid)
    bad_q = {K_ULTRA: q(0, ok=False), K_SCALE: q(100, 25), K_SCALE2: q(90)}
    rc, doc, calls = run_router(
        ["watch", "--state", str(sp), "--interval", "0.01", "--probe-fail-kill-after", "2"],
        bad_q)
    check("watch：探测连续失败 2 次 ⇒ 掐断（fail-safe）",
          rc == 1 and doc.get("event") == "killed"
          and "探测连续失败 2 次" in (doc.get("reason") or "") and len(calls) == 2,
          (rc, doc, len(calls)))
finally:
    reap(p)

p, escaped = spawn_tree()
try:
    sp, st = make_state("precover", p.pid)
    seq = [q(0, ok=False), q(80), q(0, ok=False), q(80)]   # 失败-恢复-失败-恢复
    calls = []

    def flaky_probe(key, bucket=R.BUCKET, timeout=90):
        calls.append(key)
        if len(calls) > len(seq):         # 探完 4 次后：让被监控进程「自己结束」
            R.kill_group(p.pid, grace=0.3)  # 由**测试**收尾（连逃逸孙进程一起），不是 watch 掐的
            return q(80)
        return seq[len(calls) - 1]

    saved = {n: getattr(R, n) for n in ("CONFIG", "probe")}
    R.CONFIG, R.probe = CFG, flaky_probe
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = R.main(["watch", "--state", str(sp), "--interval", "0.01",
                         "--probe-fail-kill-after", "2"])
    finally:
        for n, v in saved.items():
            setattr(R, n, v)
    doc = json.loads(buf.getvalue().strip().splitlines()[-1])
    check("watch：失败-恢复-失败-恢复 ⇒ 计数清零，不会误掐（event=finished）",
          rc == 0 and doc.get("event") == "finished" and len(calls) == 5
          and doc.get("ticks") == 6, (rc, doc, len(calls)))
finally:
    reap(p)

# =====================================================================
# 5) watch：429 日志扫描（默认关）
# =====================================================================
REAL_429 = "ERROR: stream error: 429 Too Many Requests\n"
FAKE_429 = "上游返回 429，限频；路由器把 ultra 触顶 / 429 时主动掐断\n"

p, escaped = spawn_tree()
try:
    sp, st = make_state("r429", p.pid, log_text=REAL_429)
    rc, doc, _ = run_router(
        ["watch", "--state", str(sp), "--interval", "0.01", "--scan-log-429", "1"], QUOTAS)
    check("watch --scan-log-429 1 + 真 429 ⇒ 掐断",
          rc == 1 and doc.get("event") == "killed" and doc.get("reason") == "429 / 限频",
          (rc, doc))
finally:
    reap(p)

p, escaped = spawn_tree()
try:
    sp, st = make_state("r429off", p.pid, log_text=REAL_429)
    rc, doc, _ = run_router(["watch", "--state", str(sp), "--interval", "0.01", "--once"],
                            QUOTAS)
    check("watch 默认不扫日志（--scan-log-429 缺省 0）⇒ 真 429 也不掐、--once 返回 running",
          rc == 0 and doc.get("event") == "running" and R.proc_alive(p.pid), (rc, doc))
finally:
    reap(p)

p, escaped = spawn_tree()
try:
    sp, st = make_state("r429fake", p.pid, log_text=FAKE_429)
    rc, doc, _ = run_router(
        ["watch", "--state", str(sp), "--interval", "0.01", "--once", "--scan-log-429", "1"],
        QUOTAS)
    check("watch --scan-log-429 1 + 自己的「429 / 限频」叙述 ⇒ 不误掐",
          rc == 0 and doc.get("event") == "running" and R.proc_alive(p.pid), (rc, doc))
finally:
    reap(p)

# =====================================================================
# 6) watch：按 state 里的 provider 监控（不是永远盯 ultra）
# =====================================================================
p, escaped = spawn_tree()
try:
    sp, st = make_state("s2", p.pid, provider=R.SCALE2)
    rc, doc, calls = run_router(["watch", "--state", str(sp), "--interval", "0.01"],
                                {K_ULTRA: q(80), K_SCALE: q(100, 25), K_SCALE2: q(2.0)})
    check("watch：scale2 fork 用 scale2 的余量判（ultra 80% 不该救它）",
          rc == 1 and doc.get("event") == "killed" and doc.get("provider") == R.SCALE2
          and calls == [K_SCALE2], (rc, doc, calls))
finally:
    reap(p)

p, escaped = spawn_tree()
try:
    sp, st = make_state("s2ok", p.pid, provider=R.SCALE2)
    rc, doc, calls = run_router(
        ["watch", "--state", str(sp), "--interval", "0.01", "--once"],
        {K_ULTRA: q(2.0), K_SCALE: q(100, 25), K_SCALE2: q(90)})
    check("watch：scale2 够用时，即使 ultra 触顶也不掐",
          rc == 0 and doc.get("event") == "running" and R.proc_alive(p.pid), (rc, doc))
finally:
    reap(p)

# =====================================================================
# 7) poll
# =====================================================================
sp, st = make_state("pollfin", dead.pid, rc_text="0")
Path(st["last_message_path"]).write_text("handoff 摘要：已完成", encoding="utf-8")
rc, doc, calls = run_router(["poll", "--state", str(sp)], QUOTAS)
check("poll：已结束 ⇒ finished=true / exit_code=0 / 带 summary / exit 0",
      rc == 0 and doc.get("finished") is True and doc.get("exit_code") == 0
      and "handoff" in (doc.get("summary") or "") and doc.get("alive") is False, (rc, doc))

sp, st = make_state("poll429", dead.pid, rc_text="0", log_text=REAL_429)
rc, doc, _ = run_router(["poll", "--state", str(sp), "--scan-log-429", "1"], QUOTAS)
check("poll --scan-log-429 1 + 真 429 ⇒ rate_limited=true / exit 1",
      rc == 1 and doc.get("rate_limited") is True, (rc, doc))

sp, st = make_state("poll429fake", dead.pid, rc_text="0", log_text=FAKE_429)
rc, doc, _ = run_router(["poll", "--state", str(sp), "--scan-log-429", "1"], QUOTAS)
check("poll --scan-log-429 1 + 自己的叙述 ⇒ 不误报",
      rc == 0 and doc.get("rate_limited") is False, (rc, doc))

sp, st = make_state("poll429off", dead.pid, rc_text="0", log_text=REAL_429)
rc, doc, _ = run_router(["poll", "--state", str(sp)], QUOTAS)
check("poll 默认不扫日志 ⇒ 真 429 也不报 rate_limited",
      rc == 0 and doc.get("rate_limited") is False, (rc, doc))

p, escaped = spawn_tree()
try:
    sp, st = make_state("polllow", p.pid, provider=R.SCALE2)
    rc, doc, calls = run_router(["poll", "--state", str(sp)],
                                {K_ULTRA: q(80), K_SCALE: q(100, 25), K_SCALE2: q(2.0)})
    check("poll：运行中的 fork 余量触顶 ⇒ provider_below_threshold / exit 1（不杀，只报）",
          rc == 1 and doc.get("alive") is True
          and doc.get("provider_below_threshold") is True
          and doc.get("ultra_below_threshold") is False and R.proc_alive(p.pid), (rc, doc))
finally:
    reap(p)

print("\n[PASS] %d/%d 断言通过" % (OK, OK + FAIL) if not FAIL else
      "\n[FAIL] %d/%d 断言通过" % (OK, OK + FAIL))
sys.exit(1 if FAIL else 0)
