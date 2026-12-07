#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""V5 阶段 3 · **TA 调用适配层**：mock（默认）＋ minimax（显式 opt-in）。

🔴 **默认后端 = mock**：确定性、零配额、可复现。
   理由（工程铁律：Token 消耗必须按额度配速）：跑批 / 自测 / 回归**一律不许**真调 LLM。
   minimax 后端必须由 CLI 显式 `--backend minimax` 打开，且**必须**显式提供 API Key 环境变量。

🔴 **mock 也必须能造坏输出**：降级路径（TA 输出不合规 ⇒ 安全降级）**必须被真实演练过**，
   否则「降级兜底」只是一句口号 ⇒ MockTaBackend(mode=...) 提供多种坏输出模式。
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

_HERE = Path(__file__).resolve()
_V5_DIR = _HERE.parents[1]
if str(_V5_DIR) not in sys.path:
    sys.path.insert(0, str(_V5_DIR))

import config_v5 as C  # noqa: E402
from ta.schema import build_prompt  # noqa: E402

#: MiniMax 开放平台默认端点与默认模型（**可用 env 覆盖**）
MINIMAX_BASE_URL = os.environ.get("MINIMAX_BASE_URL", "https://api.minimax.cn/v1")
MINIMAX_DEFAULT_MODEL = os.environ.get("MINIMAX_MODEL", "MiniMax-M4")
#: API Key 的**环境变量名**（🔴 Key 只从环境读，**永不打印、永不落盘**）
MINIMAX_API_KEY_ENV = "MINIMAX_API_KEY"


class TaBackend:
    """TA 后端接口（**只返回原始文本**，解析与判定交给 ta.schema）。"""

    name = "base"

    def call(self, payload: dict) -> str:  # pragma: no cover - 抽象基类
        raise NotImplementedError


class MockTaBackend(TaBackend):
    """确定性 mock 后端（**默认**）：同样的 payload ⇒ 逐字节相同的输出。

    mode（用于演练不同分支，全部确定性）：
      * valid      —— 合法 JSON（基准路径）
      * low_cap    —— 合法 JSON，但 equity_cap 取一个**更低**的值（演练 TA 压仓）
      * over_cap   —— 合法 JSON，但 equity_cap = 0.95（演练**规则层钳位**到 0.80）
      * negative   —— 合法 JSON，但 equity_cap = -0.1（演练**钳位到 0.0**）
      * prose      —— **散文**（非 JSON）⇒ 演练「解析失败 ⇒ 安全降级」
      * bad_enum   —— JSON 但 market_regime 非法 ⇒ 演练「Schema 失败 ⇒ 降级」
      * missing    —— JSON 但缺 rationale ⇒ 演练「Schema 失败 ⇒ 降级」
      * bad_date   —— JSON 但 asof_date 不是信号日 ⇒ 演练「因果违规 ⇒ 降级」
    """

    name = "mock"

    def __init__(self, mode: str = "valid", veto_count: int = 1) -> None:
        self.mode = str(mode)
        self.veto_count = int(veto_count)
        self.calls: list = []

    def _decide(self, payload: dict) -> dict:
        ms = payload.get("market_state") or {}
        cands = payload.get("candidates") or []
        low_snr = bool(ms.get("low_snr", False))
        breadth = ms.get("breadth")
        regime = "trend"
        if low_snr:
            regime = "chop"
        elif breadth is not None and float(breadth) < 0.5:
            regime = "chop"
        hint = ms.get("equity_cap_hint")
        base_cap = float(hint) if hint is not None else float(C.NORMAL_EQUITY_CAP)
        cap = min(base_cap, float(C.TA_EQUITY_CAP_MAX))
        if self.mode == "low_cap":
            cap = round(max(0.0, cap - 0.3), 4)
        elif self.mode == "over_cap":
            cap = 0.95
        elif self.mode == "negative":
            cap = -0.1

        vetoes = []
        # 🔴 默认否决**综合分最高**的候选：它通常就在规则层的目标仓位里
        #    ⇒ 「一票否决 100% 落地」才**真能被验证**（若只否决尾部候选，
        #      它本来就不在目标仓位里 ⇒ 否决等于没发生 ⇒ 验证是假的）。
        ordered = sorted(cands, key=lambda c: float(c.get("dims", {}).get("score", 0.0)), reverse=True)
        for c in ordered[: max(0, self.veto_count)]:
            vetoes.append({
                "code": str(c.get("code")),
                "reason_type": "CROWDING",
                "summary": "综合分居前但拥挤度偏高，暂不建仓",
            })
        rationale = (
            "市场宽度 %.2f，分化度 %.4f；按 5 维摘要排序，否决 %d 只，其余维持上限 %.2f。"
            % (
                float(breadth) if breadth is not None else float("nan"),
                float(ms.get("dispersion")) if ms.get("dispersion") is not None else float("nan"),
                len(vetoes),
                cap,
            )
        )
        return {
            "asof_date": payload.get("asof_date"),
            "market_regime": regime,
            "equity_cap": cap,
            "defensive_allocation": "gold_bond" if low_snr else "neutral",
            "veto_list": vetoes,
            "rationale": rationale,
        }

    def call(self, payload: dict) -> str:
        self.calls.append(payload.get("asof_date"))
        if self.mode == "prose":
            return ("综合来看，市场处于震荡状态，建议权益仓位控制在 48% 左右，"
                    "并对 512880 暂时观望，理由是溢价与拥挤度偏高。")
        doc = self._decide(payload)
        if self.mode == "bad_enum":
            doc["market_regime"] = "unknown-regime"
        elif self.mode == "missing":
            doc.pop("rationale", None)
        elif self.mode == "bad_date":
            doc["asof_date"] = "1999-01-01"
        return json.dumps(doc, ensure_ascii=False, sort_keys=True)


class MinimaxTaBackend(TaBackend):
    """**真实** MiniMax 后端（**显式 opt-in**）：Key 只从环境变量读，永不打印/落盘。"""

    name = "minimax"

    def __init__(
        self,
        model: str = MINIMAX_DEFAULT_MODEL,
        *,
        api_key_env: str = MINIMAX_API_KEY_ENV,
        base_url: str = MINIMAX_BASE_URL,
        timeout_s: float = 120.0,
        max_retries: int = 2,
        temperature: float = 0.0,
        max_tokens: int = 2048,
    ) -> None:
        self.model = str(model)
        self.api_key_env = str(api_key_env)
        self.base_url = str(base_url).rstrip("/")
        self.timeout_s = float(timeout_s)
        self.max_retries = int(max_retries)
        self.temperature = float(temperature)
        self.max_tokens = int(max_tokens)
        #: 调用台账（**不含 Key**）
        self.calls: list = []

    def _api_key(self) -> str:
        key = os.environ.get(self.api_key_env, "").strip()
        if not key:
            raise RuntimeError(
                "🔴 环境变量 %s 未设置 ⇒ 拒绝调用真实 LLM（不许从别处取 Key）" % self.api_key_env
            )
        return key

    def call(self, payload: dict) -> str:
        key = self._api_key()
        prompt = build_prompt(payload)
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + "/chat/completions",
            data=data,
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + key,
            },
            method="POST",
        )
        last_err: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            t0 = time.time()
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                    raw = resp.read().decode("utf-8")
                doc = json.loads(raw)
                content = ((doc.get("choices") or [{}])[0].get("message") or {}).get("content", "")
                self.calls.append({
                    "asof_date": payload.get("asof_date"),
                    "model": self.model,
                    "usage": doc.get("usage"),
                    "elapsed_s": round(time.time() - t0, 3),
                })
                return str(content)
            except Exception as exc:
                last_err = exc
                if attempt < self.max_retries:
                    time.sleep(2.0 * (attempt + 1))
        raise RuntimeError("🔴 MiniMax 调用失败（已重试 %d 次）：%s"
                           % (self.max_retries, type(last_err).__name__))


def make_backend(name: str = "mock", **kwargs) -> TaBackend:
    """按名字造后端（**只允许两个**：mock / minimax）。"""
    n = str(name).lower()
    if n == "mock":
        return MockTaBackend(**kwargs)
    if n == "minimax":
        return MinimaxTaBackend(**kwargs)
    raise ValueError("🔴 未知 TA 后端：%r（只允许 mock / minimax）" % name)
