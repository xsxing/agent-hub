"""测试替身：脚本化 LLM 网关、确定性 embedding provider 与内存 memory store。

这些实现只服务 ``tests/``；生产模块只保留协议与真实实现。
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator, Callable
from typing import Any

from agent_runtime.framework.llm import LLMConfig, LLMResponse, LLMStreamEvent
from agent_runtime.knowledge.models import KB_VECTOR_DIM
from agent_runtime.memory.store import LangGraphMemoryStore
from langgraph.store.memory import InMemoryStore

FakeScriptItem = LLMResponse | tuple[str, list[dict[str, Any]]]


class FakeGateway:
    """脚本化假网关：按序弹出 LLMResponse，并记录每次入参。

    script 元素可以是 LLMResponse，也可以是 (content, tool_calls) 二元组；
    测试会直接向 ``script`` 追加二元组，因此类型需同时容纳两种形态。
    ``stream_chat`` 复用同一队列：先按 ``chunk_size`` 切分 reasoning，再切分
    content，最后产出携带完整响应的结束事件。
    """

    def __init__(self, script: list[Any] | None = None, *, chunk_size: int = 4):
        self.script: list[FakeScriptItem] = [
            item
            if isinstance(item, LLMResponse)
            else LLMResponse(content=item[0], tool_calls=item[1])
            for item in (script or [])
        ]
        self.seen: list[dict[str, Any]] = []
        self.stream_seen: list[dict[str, Any]] = []
        self.chunk_size = max(1, chunk_size)

    def add(
        self,
        content: str,
        tool_calls: list[dict[str, Any]] | None = None,
        *,
        reasoning: str = "",
    ) -> FakeGateway:
        self.script.append(
            LLMResponse(content=content, reasoning=reasoning, tool_calls=tool_calls or [])
        )
        return self

    def _pop_response(self) -> LLMResponse:
        if not self.script:
            raise AssertionError("FakeGateway 脚本已耗尽")
        item = self.script.pop(0)
        if isinstance(item, LLMResponse):
            return item
        content, tool_calls = item
        return LLMResponse(content=content or "", tool_calls=list(tool_calls or []))

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> LLMResponse:
        self.seen.append(
            {"messages": [dict(m) for m in messages], "tools": tools, "config": config}
        )
        return self._pop_response()

    async def stream_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        config: LLMConfig,
    ) -> AsyncIterator[LLMStreamEvent]:
        self.stream_seen.append(
            {"messages": [dict(m) for m in messages], "tools": tools, "config": config}
        )
        response = self._pop_response()
        reasoning = response.reasoning or ""
        content = response.content or ""
        # 思考内容先于正文产出，保证客户端先收到 reasoning 事件。
        for start in range(0, len(reasoning), self.chunk_size):
            yield LLMStreamEvent(reasoning=reasoning[start : start + self.chunk_size])
        for start in range(0, len(content), self.chunk_size):
            yield LLMStreamEvent(text=content[start : start + self.chunk_size])
        yield LLMStreamEvent(response=response)


class FakeEmbeddingProvider:
    """测试用确定性 provider；``fn`` 可覆盖文本到向量的映射。"""

    def __init__(
        self,
        dim: int = KB_VECTOR_DIM,
        fn: Callable[[str], list[float]] | None = None,
    ):
        self.dim = dim
        self._fn = fn

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._fn(text) if self._fn else _hash_vector(text, self.dim) for text in texts]


def _hash_vector(text: str, dim: int) -> list[float]:
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    values: list[float] = []
    while len(values) < dim:
        for byte in digest:
            values.append((byte - 127.5) / 127.5)
            if len(values) == dim:
                break
        digest = hashlib.sha256(digest).digest()
    return values


class InMemoryMemoryStore(LangGraphMemoryStore):
    """测试用内存实现，行为与 LangGraph 内存 Store 一致。"""

    def __init__(self) -> None:
        super().__init__(InMemoryStore())
