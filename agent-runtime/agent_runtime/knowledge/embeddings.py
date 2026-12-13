"""Embedding 客户端：OpenAI 兼容接口（Ollama / TEI 等），惰性构造。

平台启动不调用这里；只有知识库请求（入库/检索）才会创建客户端并发请求。
未配置、不可达、维度不符都抛 :class:`EmbeddingUnavailable`，由接口层映射 503。
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
import weakref
from collections.abc import Callable
from typing import Any, Protocol

from ..framework.config import Settings
from .models import KB_VECTOR_DIM


class EmbeddingUnavailable(Exception):
    """embedding 未配置、服务不可达、超时或维度不符。"""


class EmbeddingProvider(Protocol):
    dim: int

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class OpenAIEmbeddingProvider:
    """调用 ``{base_url}/embeddings`` 的 OpenAI 兼容异步客户端。"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        dim: int,
        *,
        batch_size: int = 32,
        timeout: int = 180,
    ):
        from openai import AsyncOpenAI

        self.dim = dim
        self.model = model
        self.batch_size = max(1, batch_size)
        # Ollama 不校验 key，但 SDK 要求非空
        self._client = AsyncOpenAI(
            base_url=base_url,
            api_key=api_key or "ollama",
            timeout=timeout,
            max_retries=0,
        )

    async def aclose(self) -> None:
        await self._client.close()

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            try:
                response = await self._client.embeddings.create(model=self.model, input=batch)
            except Exception:
                # 不把 URL / key / 原始异常带到客户端
                raise EmbeddingUnavailable("embedding 服务不可用或超时，请稍后重试") from None
            data = sorted(response.data, key=lambda item: item.index)
            batch_vectors = [list(item.embedding) for item in data]
            if len(batch_vectors) != len(batch):
                raise EmbeddingUnavailable("embedding 返回数量与输入不一致")
            for vector in batch_vectors:
                if len(vector) != self.dim:
                    raise EmbeddingUnavailable(
                        f"embedding 维度 {len(vector)} 与配置 {self.dim} 不一致"
                    )
            vectors.extend(batch_vectors)
        return vectors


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


# provider 缓存按事件循环隔离：AsyncOpenAI 客户端绑定创建它的事件循环，
# 测试与多 worker 场景下不同 loop 不能共用。
_provider_cache: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[Any, ...], EmbeddingProvider]
] = weakref.WeakKeyDictionary()
_provider_cache_lock = threading.Lock()


def _cache_key(settings: Settings) -> tuple[Any, ...]:
    api_key_digest = hashlib.sha256((settings.embedding_api_key or "").encode()).hexdigest()
    return (
        settings.embedding_base_url,
        api_key_digest,
        settings.embedding_model,
        settings.embedding_dim,
        settings.embedding_batch_size,
        settings.embedding_timeout,
    )


def reset_provider_cache() -> None:
    """清空缓存（测试隔离用）；已创建的客户端由进程退出或 close 释放。"""
    with _provider_cache_lock:
        _provider_cache.clear()


async def close_provider_cache() -> None:
    """关闭当前事件循环缓存的客户端；应用 shutdown 时调用。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    with _provider_cache_lock:
        cache = _provider_cache.pop(loop, {})
        providers = list(cache.values())
    for provider in providers:
        aclose = getattr(provider, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except Exception:  # noqa: BLE001 - shutdown 不应因单个客户端失败而中断
                pass


def get_provider(app_config: dict[str, Any] | None, settings: Settings) -> EmbeddingProvider | None:
    """取 provider：测试注入优先；否则按环境配置惰性构造并缓存。

    返回 ``None`` 表示未配置（知识库接口返回 503），不会发起网络请求。
    """
    injected = (app_config or {}).get("EMBEDDING_PROVIDER")
    if injected is not None:
        return injected
    if not settings.embedding_base_url:
        return None
    if settings.embedding_dim != KB_VECTOR_DIM:
        raise EmbeddingUnavailable(
            f"AGENT_EMBEDDING_DIM 必须为 {KB_VECTOR_DIM}（当前 {settings.embedding_dim}）"
        )

    def build() -> EmbeddingProvider:
        return OpenAIEmbeddingProvider(
            base_url=settings.embedding_base_url,
            api_key=settings.embedding_api_key,
            model=settings.embedding_model,
            dim=settings.embedding_dim,
            batch_size=settings.embedding_batch_size,
            timeout=settings.embedding_timeout,
        )

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # 同步测试调用：没有事件循环时不缓存，保持原有行为。
        return build()

    key = _cache_key(settings)
    with _provider_cache_lock:
        cache = _provider_cache.get(loop)
        if cache is None:
            cache = {}
            _provider_cache[loop] = cache
        provider = cache.get(key)
        if provider is None:
            provider = build()
            cache[key] = provider
        return provider
