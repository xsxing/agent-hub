"""Embedding 客户端：OpenAI 兼容接口（Ollama / TEI 等），惰性构造。

平台启动不调用这里；只有知识库请求（入库/检索）才会创建客户端并发请求。
未配置、不可达、维度不符都抛 :class:`EmbeddingUnavailable`，由接口层映射 503。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any, Protocol

from ..framework.config import Settings
from .models import KB_VECTOR_DIM


class EmbeddingUnavailable(Exception):
    """embedding 未配置、服务不可达、超时或维度不符。"""


class EmbeddingProvider(Protocol):
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]:
        ...


class OpenAIEmbeddingProvider:
    """调用 ``{base_url}/embeddings`` 的 OpenAI 兼容客户端。"""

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
        from openai import OpenAI

        self.dim = dim
        self.model = model
        self.batch_size = max(1, batch_size)
        # Ollama 不校验 key，但 SDK 要求非空
        self._client = OpenAI(
            base_url=base_url,
            api_key=api_key or "ollama",
            timeout=timeout,
            max_retries=0,
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start:start + self.batch_size]
            try:
                response = self._client.embeddings.create(
                    model=self.model, input=batch
                )
            except Exception:
                # 不把 URL / key / 原始异常带到客户端
                raise EmbeddingUnavailable(
                    "embedding 服务不可用或超时，请稍后重试"
                ) from None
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

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [
            self._fn(text) if self._fn else _hash_vector(text, self.dim)
            for text in texts
        ]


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


def get_provider(
    app_config: dict[str, Any] | None, settings: Settings
) -> EmbeddingProvider | None:
    """取 provider：测试注入优先；否则按环境配置惰性构造。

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
    return OpenAIEmbeddingProvider(
        base_url=settings.embedding_base_url,
        api_key=settings.embedding_api_key,
        model=settings.embedding_model,
        dim=settings.embedding_dim,
        batch_size=settings.embedding_batch_size,
        timeout=settings.embedding_timeout,
    )
