"""模型调用的可靠性包装层：超时、指数退避重试与同供应商备用模型 fallback。

``ResilientGateway`` 实现 ``LLMGateway`` 协议并包装任意实现（生产为
``LitellmGateway``）。只为 ``LLMGatewayError`` 标记为 retryable 的错误重试；
不可重试错误（认证、参数、响应解析失败）直接抛出，不切换备用模型。
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from typing import Any

from .llm import (
    LLMConfig,
    LLMGateway,
    LLMGatewayError,
    LLMResponse,
    LLMStreamEvent,
)

Sleep = Callable[[float], Awaitable[None]]


class ResilientGateway:
    """带超时、重试与备用模型的网关包装。

    - 每个候选模型最多 ``max_attempts`` 次尝试；
    - 退避时间 ``min(base * 2**(n-1), max) + jitter``，jitter 为
      ``rng()`` 秒（默认 0~1 秒随机）；上游提供 ``retry_after`` 时取二者较大值；
    - 主模型耗尽后按 ``config.fallback_models`` 顺序切换（跳过同名与重复项）。
    """

    def __init__(
        self,
        inner: LLMGateway,
        *,
        timeout_s: float = 60.0,
        max_attempts: int = 3,
        backoff_base_s: float = 0.5,
        backoff_max_s: float = 8.0,
        fallback_enabled: bool = True,
        sleep: Sleep = asyncio.sleep,
        rng: Callable[[], float] = random.random,
    ) -> None:
        self._inner = inner
        self._timeout_s = timeout_s
        self._max_attempts = max(1, int(max_attempts))
        self._backoff_base_s = max(0.0, float(backoff_base_s))
        self._backoff_max_s = max(0.0, float(backoff_max_s))
        self._fallback_enabled = fallback_enabled
        self._sleep = sleep
        self._rng = rng

    def _candidate_configs(self, config: LLMConfig) -> list[LLMConfig]:
        candidates = [config]
        if not self._fallback_enabled:
            return candidates
        seen = {config.model}
        extras: list[str] = []
        for name in config.fallback_models:
            if not isinstance(name, str) or not name.strip():
                continue
            name = name.strip()
            if name in seen:
                continue
            seen.add(name)
            extras.append(name)
        for name in extras:
            candidates.append(replace(config, model=name, fallback_models=()))
        return candidates

    def _backoff_delay(self, attempt: int, retry_after: float | None) -> float:
        base = min(self._backoff_base_s * (2 ** (attempt - 1)), self._backoff_max_s)
        delay = base + max(0.0, float(self._rng()))
        if retry_after is not None:
            delay = min(max(delay, float(retry_after)), self._backoff_max_s)
        return delay

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> LLMResponse:
        candidates = self._candidate_configs(config)
        last_error: LLMGatewayError | None = None
        for index, candidate in enumerate(candidates):
            for attempt in range(1, self._max_attempts + 1):
                try:
                    if self._timeout_s and self._timeout_s > 0:
                        response = await asyncio.wait_for(
                            self._inner.chat(messages, tools, candidate),
                            timeout=self._timeout_s,
                        )
                    else:
                        response = await self._inner.chat(messages, tools, candidate)
                except TimeoutError:
                    last_error = LLMGatewayError("timeout", "模型调用超时", retryable=True)
                    if attempt < self._max_attempts:
                        await self._sleep(self._backoff_delay(attempt, None))
                        continue
                    break
                except LLMGatewayError as exc:
                    last_error = exc
                    if not exc.retryable:
                        raise
                    if attempt >= self._max_attempts:
                        break
                    await self._sleep(self._backoff_delay(attempt, exc.retry_after))
                    continue
                return replace(
                    response,
                    model=response.model or candidate.model,
                    attempts=attempt,
                    fallback_index=index,
                )

        assert last_error is not None
        raise last_error

    @staticmethod
    async def _close(iterator: Any) -> None:
        closer = getattr(iterator, "aclose", None)
        if closer is None:
            return
        try:
            result = closer()
            if hasattr(result, "__await__"):
                await result
        except Exception:  # noqa: BLE001 - 关闭失败不掩盖原始错误
            pass

    async def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> AsyncIterator[LLMStreamEvent]:
        candidates = self._candidate_configs(config)
        last_error: LLMGatewayError | None = None
        for index, candidate in enumerate(candidates):
            for attempt in range(1, self._max_attempts + 1):
                yielded = False
                iterator: Any = None
                try:
                    iterator = self._inner.stream_chat(messages, tools, candidate).__aiter__()
                    while True:
                        try:
                            if self._timeout_s and self._timeout_s > 0:
                                event = await asyncio.wait_for(
                                    iterator.__anext__(), timeout=self._timeout_s
                                )
                            else:
                                event = await iterator.__anext__()
                        except StopAsyncIteration:
                            break
                        if event.response is not None:
                            event = replace(
                                event,
                                response=replace(
                                    event.response,
                                    model=event.response.model or candidate.model,
                                    attempts=attempt,
                                    fallback_index=index,
                                ),
                            )
                        yielded = True
                        yield event
                    if not yielded:
                        raise LLMGatewayError(
                            "api", "模型流式调用没有返回任何内容", retryable=False
                        )
                    return
                except TimeoutError:
                    last_error = LLMGatewayError("timeout", "模型流式调用超时", retryable=True)
                    await self._close(iterator)
                    if yielded:
                        raise last_error from None
                    if attempt < self._max_attempts:
                        await self._sleep(self._backoff_delay(attempt, None))
                        continue
                    break
                except LLMGatewayError as exc:
                    last_error = exc
                    await self._close(iterator)
                    if not exc.retryable or yielded:
                        raise
                    if attempt >= self._max_attempts:
                        break
                    await self._sleep(self._backoff_delay(attempt, exc.retry_after))
                    continue
        assert last_error is not None
        raise last_error
