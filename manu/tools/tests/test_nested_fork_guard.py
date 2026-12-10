#!/usr/bin/env python3
"""嵌套 fork 防护测试（无网络、无真实派发）。

背景（2026-12-08 14:10 实测事故）：scale2 的 smoke fork 里，Flash 子代理自己调
`mmx-quota-router delegate`，起了一个跑在**前台主 scale** 上的嵌套 fork 去干无关的活
⇒ 主账号被白烧。修法 = wrapper export MMX_ROUTER_CHILD=1 + 祖先进程 argv 判定，
fork 内部一律拒绝 delegate（exit 2）。

用法：python3 manu/tools/tests/test_nested_fork_guard.py
"""
import os
import sys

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


# ---- 1) argv 判定：必须是「路由器 wrapper」或「codex exec fork 本体」才算 fork 内部
HIT = [
    (["/bin/sh", "/tmp/ultra_run_20261208T135647.sh", "/tmp/t.md", "/tmp"], "wrapper /bin/sh"),
    (["/bin/bash", "/tmp/ultra_run_x.sh"], "wrapper bash"),
    (["/x/vendor/bin/codex", "exec", "fork", "-c", 'model_provider="minimax_scale2"'], "fork 本体"),
    (["/bin/sh", "/tmp/fakebin/codex", "exec", "fork"], "fork（shebang 形态）"),
]
MISS = [
    (["/bin/bash", "-lc", "mmx-quota-router watch --state /tmp/ultra_run_1.state.json"],
     "前台 shell，命令文本里含 /tmp/ultra_run_"),
    (["/bin/bash", "-c", "tail -20 /tmp/ultra_run_1.log"], "前台 tail 日志"),
    (["/bin/bash", "-c", "文档里写着 codex exec fork"], "前台文本提到 codex exec fork"),
    (["python3", "/x/mmx_quota_router.py", "delegate"], "路由器自己"),
    (["/bin/sh", "/tmp/ultra_task_x.md"], "任务文件不是 wrapper"),
    ([], "空 argv"),
]
for argv, tag in HIT:
    check("命中：%s" % tag, bool(R._is_router_child_argv(argv)), repr(argv))
for argv, tag in MISS:
    check("不误判：%s" % tag, not R._is_router_child_argv(argv), repr(argv))

# ---- 2) 环境变量证据
old = os.environ.get(R.CHILD_ENV)
try:
    os.environ[R.CHILD_ENV] = "1"
    check("env 标记 ⇒ 判为 fork 内部", bool(R.inside_router_fork()))
    check("env 标记 ⇒ guard 拒绝", R.nested_delegate_guard() is True)
    check("--allow-nested 可放行", R.nested_delegate_guard(True) is False)
finally:
    if old is None:
        os.environ.pop(R.CHILD_ENV, None)
    else:
        os.environ[R.CHILD_ENV] = old

# ---- 3) 前台（本测试进程）绝不能被误判
check("前台测试进程不被误判", R.inside_router_fork() == "", repr(R.inside_router_fork()))
check("前台 guard 放行", R.nested_delegate_guard() is False)

# ---- 4) wrapper 源码必须 export 标记
check("wrapper 源码含 export MMX_ROUTER_CHILD=1",
      ("export MMX_ROUTER_CHILD=1" in R.WRAPPER_SRC))

print("\n[PASS] %d/%d 断言通过" % (OK, OK + FAIL) if not FAIL else
      "\n[FAIL] %d/%d 断言通过" % (OK, OK + FAIL))
sys.exit(1 if FAIL else 0)
