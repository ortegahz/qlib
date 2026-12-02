"""🔴 2026-12-01（用户拍板 §三 · 铁律）：**日历门禁 fail-closed**。

【背景（11-30 实盘批次实测的真缺陷）】
① 旧口径在**交付层**从**节点日重算产物**里取执行日
   （``node_payload.meta.execution_date`` ＝ 节点日 + 1 交易日）
   ⇒ **非信号日自造执行日** ⇒ 11-30 那轮**凭空造出一张 12-01 执行卡**
   —— 而按锁死日历，12-01 只是**信号日**，**12-02** 才是执行日；
② ``daily/main.py`` 只用了 ``is_trading_day`` **一道**门
   ⇒ ``describe_day`` / ``is_silent_defense_window`` **两个能力在生产链上完全悬空**
   ⇒ 非信号日跑 ``--live-trade`` 照样产出**可下单**执行卡。

【本文件钉四条】
① **执行日只认锁死日历**：信号日 ⇒ ``DC.NEXT_EXECUTION_DATE``；其余 ⇒ ``None``；
② **没有合法执行日 ⇒ 执行卡不许可下单**（``order_enabled=False`` ＋ 观察态水印）；
③ **静默防守窗口 ⇒ 禁买入**（窗口内即便有执行日也不许下单）；
④ **主链必须接线**：``daily/main.py`` **必须**调 ``calendar_gate.describe_day``
   ⇒ 否则 ①② 两条门禁在生产链上等于没有。

【2026-12-01 追加钉两条（口径打架 + 发信/下单分离）】
⑤ **「合法执行日」只有一个口径**（**执行日只认信号日**）：
    ``calendar_gate.describe_day`` 与 ``agents_rebalance._resolve_execution_date``
    **逐日一致** ⇒ 执行日当天**两边都是 None** ⇒ 日志与执行卡**不再互相打架**；
    且 ``daily/main.py`` 的日志**不许**再输出「合法执行日=…」这种与卡矛盾的字样。
⑥ **「可下单」与「发信」分离**：发信门禁**只**认 ``live_trade``，
    **不许**读 ``order_enabled`` ⇒ 非信号日的日报邮件**照发**（只降「可下单」）。

【不变式】
* 锁死信号日本身（``execution_date`` 有值）⇒ 实盘态仍**可下单**（老口径不变）；
* 「可下单」与「发信/披露」**分离** ⇒ 非信号日的日报邮件照发（只降「可下单」）。
"""

from __future__ import annotations

import ast
import inspect
import sys
from pathlib import Path
from types import SimpleNamespace

_HERE = Path(__file__).resolve().parent
_DAILY = _HERE.parent
if str(_DAILY) not in sys.path:
    sys.path.insert(0, str(_DAILY))

import agents_rebalance as AR  # noqa: E402
import calendar_gate as CG  # noqa: E402
import daily_config as DC  # noqa: E402
import main as daily_main  # noqa: E402

_ACCOUNT = {"total_assets": 30319.55, "cash": 23374.15}


def _card(**kwargs):
    params = {
        "actions": [{"code": "512800", "name": "银行ETF华宝", "current_shares": 7700,
                     "price": 0.902, "target_amount": 4851.0,
                     "target_weight": 0.16}],
        "account": _ACCOUNT,
        "asof": "2026-12-01",
    }
    params.update(kwargs)
    return AR.build_execution_card(**params)


# ───────────────────────── ① 执行日只认锁死日历 ─────────────────────────
def test_锁死信号日_执行日取锁死日历():
    assert AR._resolve_execution_date(DC.NEXT_SIGNAL_DATE) == DC.NEXT_EXECUTION_DATE


def test_非信号日_没有合法执行日():
    """🔴 11-30 那轮就是在这里出的事：11-30 **不是**信号日 ⇒ **不许**有执行日。"""
    for day in ("2026-11-30", "2026-11-27", "2026-12-02", "2026-12-03", ""):
        assert AR._resolve_execution_date(day) is None, day
    assert AR._resolve_execution_date(None) is None


def test_执行日与信号日不同():
    """🔴 锁死日历本身：信号日 ≠ 执行日（11-30 实盘批次误以为两者相同）。"""
    assert str(DC.NEXT_SIGNAL_DATE) != str(DC.NEXT_EXECUTION_DATE)
    assert str(DC.NEXT_EXECUTION_DATE) > str(DC.NEXT_SIGNAL_DATE)


# ───────────────────────── ② 无执行日 ⇒ 不可下单 ─────────────────────────
def test_无合法执行日_执行卡不许可下单():
    card = _card(live_trade=True, execution_date=None)
    assert card.get("order_enabled") is False, card
    assert card.get("disabled") is True, card
    assert card.get("observation_only") is True, card
    assert "挂单禁用" in str(card.get("watermark") or ""), card
    assert "不可下单" in str(card.get("notice") or ""), card
    for _o in card.get("orders") or []:
        assert _o.get("order_enabled") is False, _o
        assert _o.get("disabled") is True, _o


def test_有合法执行日_实盘态仍可下单():
    """🔴 不变式：锁死信号日的实盘卡**仍可下单**（老口径不许被改坏）。"""
    card = _card(live_trade=True, execution_date=DC.NEXT_EXECUTION_DATE)
    assert card.get("order_enabled") is True, card
    assert card.get("disabled") is not True, card
    assert card.get("observation_only") is not True, card


# ───────────────────────── ③ 静默防守窗口 ⇒ 禁买入 ─────────────────────────
def test_静默防守窗口_禁买入():
    card = _card(live_trade=True, execution_date=DC.NEXT_EXECUTION_DATE,
                 silent_defense=True)
    assert card.get("order_enabled") is False, card
    assert card.get("disabled") is True, card
    assert "静默防守" in str(card.get("notice") or ""), card
    for _o in card.get("orders") or []:
        assert _o.get("order_enabled") is False, _o


def test_静默防守窗口_标记必须落进卡里():
    card = _card(live_trade=True, execution_date=DC.NEXT_EXECUTION_DATE,
                 silent_defense=True)
    assert card.get("silent_defense") is True, card
    assert card.get("calendar_gate", {}).get("silent_defense") is True, card


# ───────────────────────── ④ 主链必须接线 ─────────────────────────
def test_主链必须接线当日口径():
    """🔴 旧口径：`describe_day` / `is_silent_defense_window` **两个能力完全悬空**
    ⇒ 生产链上**从来没有**「非信号日不许下单」这道门。
    ⇒ 这里钉住：`daily/main.py` **必须**调 `describe_day`（日历门禁不许再悬空）。"""
    src = inspect.getsource(daily_main)
    assert "describe_day" in src, "daily/main.py 没有接线 describe_day ⇒ 日历门禁悬空"
    assert "is_silent_defense" in src or "silent_defense" in src, (
        "daily/main.py 没有接线静默防守窗口 ⇒ 禁买入规则悬空")


def test_主链必须把静默防守标记传给流水线():
    src = inspect.getsource(daily_main)
    assert "silent_defense=" in src, (
        "daily/main.py 没有把静默防守标记传给 run_pipeline ⇒ 禁买入规则不生效")


def test_交付层不许再从节点产物取执行日():
    """🔴 回归钉：交付层**不许**再用 `node_payload.meta.execution_date` 当执行日
    ⇒ 否则非信号日又会自造执行日（11-30 实盘批次的真缺陷）。"""
    src = inspect.getsource(AR)
    #: 🔴 只禁「**拿节点产物当执行日**」这个反模式；
    #:    节点自带的日期**仍可读**（用途 = 如实披露与锁死日历的差异 ⇒ 不是执行日）。
    assert 'get("execution_date") or execution_date' not in src, (
        "交付层又从节点日重算产物里取执行日了 ⇒ 非信号日会自造执行日")
    assert "_resolve_execution_date(" in src, (
        "交付层必须走「执行日只认锁死日历」的单一事实源")


def test_披露面必须写出下单权限():
    """🔴 报告「执行摘要」必须有一行**下单权限** ⇒ 审计一眼看得见这轮能不能下单
    （旧口径：报告只写「执行日」，**不写**能不能下单 ⇒ 门禁结果只藏在卡 JSON 里）。"""
    import report as daily_report
    assert "可下单" in daily_report._order_permission({"order_enabled": True})
    assert "不可下单" in daily_report._order_permission({"order_enabled": False})
    assert "静默防守" in daily_report._order_permission(
        {"order_enabled": False, "calendar_gate": {"reason": "静默防守窗口"}})


def test_日历口径_信号日与执行日各自独立():
    """🔴 `describe_day` 的事实：信号日 ⇒ 有执行日；非信号日 ⇒ 没有执行日。"""
    sig = CG.describe_day(DC.NEXT_SIGNAL_DATE)
    assert sig["is_signal_date"] is True, sig
    assert sig["execution_date"] == DC.NEXT_EXECUTION_DATE, sig
    other = CG.describe_day("2026-11-30")
    assert other["is_signal_date"] is False, other
    assert other["execution_date"] is None, other


# ───────────────────────── ⑤ 「合法执行日」只有一个口径 ─────────────────────────
def test_执行日当天_日历门禁不得声称有合法执行日():
    """🔴 口径统一（2026-12-01）：**执行日只认信号日**
    ⇒ ``asof`` 落在**执行日当天**时，本轮**没有**可下单的执行日
    ⇒ 日历门禁**不许**再声称「有合法执行日」（否则与执行卡自相矛盾：
    日志说「合法执行日=2026-12-02」、卡却说「没有合法执行日 ⇒ 不可下单」）。"""
    desc = CG.describe_day(DC.NEXT_EXECUTION_DATE)
    assert desc["is_signal_date"] is False, desc
    assert desc["execution_date"] is None, desc


def test_日历口径与交付层口径必须逐日一致():
    """🔴 两个口径不许打架：``describe_day`` 与 ``_resolve_execution_date``
    对**每一天**必须给出**同一个**执行日（含执行日当天 ⇒ 两边都是 ``None``）。"""
    for day in (DC.NEXT_SIGNAL_DATE, DC.NEXT_EXECUTION_DATE,
                "2026-11-30", "2026-11-27", "2026-12-03"):
        assert CG.describe_day(day)["execution_date"] == AR._resolve_execution_date(day), day


def test_主链日志不许再输出与卡矛盾的合法执行日字样():
    """🔴 旧口径：日志写「合法执行日=2026-12-02」、执行卡写「没有合法执行日
    ⇒ 不可下单」⇒ 同一轮里日志与卡**互相打架**（审计看不懂能不能下单）。
    ⇒ 日志必须**一眼**看出：本轮有没有可下单的执行日、门禁放没放行、
    结论是观察卡还是可下单卡。"""
    src = inspect.getsource(daily_main)
    assert "合法执行日=%s" not in src, "daily/main.py 的日志还在输出「合法执行日=…」"
    for field in ("本轮可下单的执行日=%s", "门禁放行=%s", "结论=%s"):
        assert field in src, f"daily/main.py 的日志缺「{field}」⇒ 看不出这一轮能不能下单"


# ───────────────────────── ⑥ 发信与下单分离（发信只认 live_trade）─────────────────────────
#: 「发信」相关的参数名（源码里出现即视为**发信门禁**的一部分）
_SEND_FLAGS = ("send_email", "send_only")


def _main_source() -> str:
    """``daily/main.py`` 的**真实源码**（从模块文件读，不吃字节码缓存）。"""
    return Path(daily_main.__file__).read_text(encoding="utf-8")


def _mentions(node: ast.AST, names: tuple[str, ...]) -> bool:
    """AST 节点里是否出现指定的名字 / 属性名 / 字符串常量。"""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Attribute) and sub.attr in names:
            return True
        if isinstance(sub, ast.Name) and sub.id in names:
            return True
        if isinstance(sub, ast.Constant) and sub.value in names:
            return True
    return False


def _send_gates(src: str) -> list[ast.If]:
    """``main.py`` 里所有**与发信有关**的判定节点（``if`` / ``elif``）。"""
    gates = [n for n in ast.walk(ast.parse(src))
             if isinstance(n, ast.If) and _mentions(n.test, _SEND_FLAGS)]
    return sorted(gates, key=lambda n: (n.lineno, n.col_offset))


def _eval_gate(gate: ast.If, ns: dict) -> bool:
    """按**源码里的判定式**求值（不照抄逻辑 ⇒ 生产代码被改 ⇒ 判定跟着变）。"""
    expr = ast.Expression(body=gate.test)
    ast.fix_missing_locations(expr)
    code = compile(expr, "<main-gate>", "eval")
    #: 🔴 求值对象是**本仓自己的源码**（不是任何外部输入）⇒ 无注入面。
    return bool(eval(code, {"__builtins__": {}}, ns))  # noqa: S307


def _arg_gate(src: str) -> ast.If:
    """``main()`` 里那道「发信必须配合 ``--live-trade``」的参数闸。"""
    for gate in _send_gates(src):
        if _mentions(gate.test, ("live_trade",)):
            return gate
    raise AssertionError("main.py 里找不到「发信必须配合 --live-trade」那道闸 ⇒ 结构变了")


def _pipeline_gates(src: str) -> tuple[ast.If, ast.If | None]:
    """流水线里「有环节没跑成 ⇒ 不发信」＋「发信」这两道闸。"""
    for gate in _send_gates(src):
        if _mentions(gate.test, ("failed_stages",)):
            orelse = gate.orelse[0] if gate.orelse else None
            return gate, (orelse if isinstance(orelse, ast.If) else None)
    raise AssertionError("main.py 里找不到「有环节没跑成 ⇒ 不发信」那道闸 ⇒ 结构变了")


def _would_send(src: str, args_ns, *, failed_stages=(), card=None) -> bool:
    """按 ``main.py`` 的**真实判定**算「本轮会不会发信」。"""
    ns = {"args": args_ns, "failed_stages": list(failed_stages), "card": card or {}}
    if _eval_gate(_arg_gate(src), ns):
        return False          # 参数闸命中 ⇒ 拒绝启动 ⇒ 不发信
    outer, inner = _pipeline_gates(src)
    if _eval_gate(outer, ns):
        return False          # 有环节没跑成 ⇒ fail-closed ⇒ 不发信
    return _eval_gate(inner, ns) if inner is not None else False


def _fake_args(*, send_email=True, send_only=False, live_trade=True):
    """``main.py`` 的 ``args`` 替身（只带发信判定用得到的字段）。"""
    return SimpleNamespace(send_email=send_email, send_only=send_only,
                           live_trade=live_trade, dry_run=False, full=False)


def _violated_invariants(src: str) -> list[str]:
    """返回被 ``src`` 破坏的不变量（空列表 ＝ 没破坏）。

    两条不变量：① **静态**：发信门禁**不许**读 ``order_enabled``（及日历门禁字段）；
    ② **行为**：发信判定**只**由 ``live_trade`` 决定，**与 ``order_enabled`` 无关**。
    """
    bad: list[str] = []
    for gate in _send_gates(src):
        text = ast.unparse(gate.test)
        if "order_enabled" in text:
            bad.append(f"静态：发信门禁读了 order_enabled（{text}）")
    for live_trade in (True, False):
        for order_enabled in (True, False):
            args_ns = _fake_args(send_email=True, live_trade=live_trade)
            decision = _would_send(src, args_ns,
                                    card={"order_enabled": order_enabled})
            if decision != live_trade:
                bad.append(
                    f"行为：live_trade={live_trade} / order_enabled={order_enabled}"
                    f" ⇒ 判定={decision}"
                )
    return bad


def test_发信门禁只认live_trade_不许读order_enabled():
    """🔴 「可下单」与「发信」**分离**：发信门禁**只**认 ``live_trade``，
    **不许**读 ``order_enabled``（也不许读日历门禁字段）⇒ 否则非信号日的
    日报邮件会**静默停发**，而没有任何测试转红。"""
    src = _main_source()
    gates = _send_gates(src)
    assert gates, "main.py 里找不到发信判定 ⇒ 结构变了"
    forbidden = ("order_enabled", "calendar_gate", "execution_date",
                 "is_signal_date", "silent_defense", "_is_signal_day", "_is_silent")
    for gate in gates:
        text = ast.unparse(gate.test)
        for word in forbidden:
            assert word not in text, (
                f"发信门禁读了「{word}」⇒ 可下单与发信被绑在一起：{text}")
    assert any(_mentions(g.test, ("live_trade",)) for g in gates), (
        "发信门禁不认 live_trade 了 ⇒ 观察态也会发信")


def test_门禁未放行_仍然可以发信():
    """🔴 需求：门禁未放行（``order_enabled=False``）⇒ **发信判定仍为真**
    （当 ``live_trade=True`` 时）—— 日报邮件**照发**，只是执行卡不可下单。"""
    card = _card(live_trade=True, execution_date=None)
    assert card.get("order_enabled") is False, card
    args_ns = _fake_args(send_email=True, live_trade=True)
    assert _would_send(_main_source(), args_ns, card=card) is True


def test_发信判定与order_enabled无关():
    """🔴 「可下单」与「发信」**分离**的机器化口径：发信判定**只**由
    ``live_trade`` 决定，**与 ``order_enabled`` 取值无关**
    ⇒ 谁给发信条件加上 ``order_enabled`` 门禁，本用例**必红**。"""
    src = _main_source()
    for live_trade in (True, False):
        for order_enabled in (True, False):
            args_ns = _fake_args(send_email=True, live_trade=live_trade)
            decision = _would_send(src, args_ns,
                                    card={"order_enabled": order_enabled})
            assert decision == live_trade, (
                f"发信判定被 order_enabled 影响了"
                f"（live_trade={live_trade} / order_enabled={order_enabled}）")


def test_观察态不发信():
    """🔴 ``live_trade=False`` ⇒ **不发信**（发信属实盘副作用，避免假警报）。"""
    src = _main_source()
    args_ns = _fake_args(send_email=True, live_trade=False)
    assert _would_send(src, args_ns, card={"order_enabled": False}) is False


def test_变异反证_发信条件加上order_enabled门禁_必须被抓出来():
    """🔴 **变异反证**（只在**内存里**改源码，⛔ 绝不落盘改真源码）：
    给 ``main.py`` 的发信条件加上 ``order_enabled`` 门禁 ⇒ 本文件的不变量
    **必须转红**（否则钉法是假的）。

    🔴 变异点有两个，两个都要覆盖：
    ① ``main()`` 的参数闸（发信必须配合 ``--live-trade``）；
    ② 流水线里的发信分支（``elif args.send_email:``）。
    🔴 两种写法都要测：``and not card["order_enabled"]``（字面形态）与
    ``and card["order_enabled"]``（真正实现「不可下单 ⇒ 不发信」的那种形态）。
    """
    src = _main_source()
    assert _violated_invariants(src) == [], "生产源码本身就不满足不变量"

    arg_old = "if (args.send_email or args.send_only) and not args.live_trade:"
    branch_old = "elif args.send_email:"
    mutations = (
        ("参数闸 + and not order_enabled",
         src.replace(arg_old, arg_old[:-1] + ' and not card["order_enabled"]:', 1)),
        ("参数闸 + and order_enabled",
         src.replace(arg_old, arg_old[:-1] + ' and card["order_enabled"]:', 1)),
        ("发信分支 + and not order_enabled",
         src.replace(branch_old, branch_old[:-1] + ' and not card["order_enabled"]:', 1)),
        ("发信分支 + and order_enabled",
         src.replace(branch_old, branch_old[:-1] + ' and card["order_enabled"]:', 1)),
    )
    for tag, mutated in mutations:
        assert mutated != src, f"变异没打上（源码结构已变）：{tag}"
        assert _violated_invariants(mutated), (
            f"变异「{tag}」没被抓出来 ⇒ 本文件的钉法失效")

    #: 🔴 「门禁未放行仍可发信」这条：字面形态 ``and not card["order_enabled"]``
    #:    在 ``order_enabled=False`` 时**不改变**判定（``not False`` ＝ True）
    #:    ⇒ 真正会翻车的是 ``and card["order_enabled"]``（⇒ 不可下单 ⇒ 静默停发）。
    args_ns = _fake_args(send_email=True, live_trade=True)
    mutated_stop = src.replace(branch_old, branch_old[:-1] + ' and card["order_enabled"]:', 1)
    assert _would_send(src, args_ns, card={"order_enabled": False}) is True
    assert _would_send(mutated_stop, args_ns, card={"order_enabled": False}) is False, (
        "变异后「门禁未放行仍可发信」竟然没翻车 ⇒ 本文件的钉法失效")
