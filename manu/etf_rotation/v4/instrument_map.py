"""🔴 V4 本地**成分股代码 → qlib instrument** 映射（**V2 ``constituents`` 的最小复刻**）。

🔴 **为什么复刻而不是 import**：V4 是独立研究分支，**不许 import V2 的可执行模块**
（``v4/probes/probe_v4_isolation.py`` 的 B2 断言会判红）⇒ 只能复刻。

🔴 **口径不许漂移**：本函数与 ``v2/constituents.py::_to_qlib_instrument`` **逐字同口径**
（V2 自己也是从 V1 ``engine/weights.py`` 复刻来的）。
"""

from __future__ import annotations


def _to_qlib_instrument(code: str) -> str | None:
    """把成分股代码转成 qlib instrument（``SZ300857``）；认不出 ⇒ ``None``。

    * ``"600000.SH"`` → ``"SH600000"``；``"300857.SZ"`` → ``"SZ300857"``；
    * ``"09988.BJ"`` → ``"BJ09988"``（港股走这条 ⇒ 在 qlib 里查无此票 ⇒ 永不被打分）；
    * ``"SHAU"`` / ``"Au9999"``（黄金 ETF 的商品行）⇒ **None**
      ⇒ 它们**永不计入已打分权重**，但**照旧计入总权重**（与 V2 一致）。
    """
    if code is None:
        return None
    code = str(code).strip().upper()
    if not code:
        return None
    if "." in code:
        head, _, tail = code.partition(".")
        if head.isalpha():          # 已经是 qlib 形式
            return code
        if tail.isalpha():
            if tail == "BJ":
                return f"BJ{head}"
            return f"{tail}{head}"
        code = head
    code = code.zfill(6)
    if not code.isdigit():
        return None
    if code.startswith(("60", "68", "51", "52", "56", "58", "9")):
        return f"SH{code}"
    if code.startswith(("0", "3")):
        return f"SZ{code}"
    if code.startswith(("4", "8")):
        return f"BJ{code}"
    return None
