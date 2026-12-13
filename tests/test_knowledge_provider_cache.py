"""Embedding / rerank provider 缓存：同配置复用、配置变化重建、注入绕过缓存。"""

from dataclasses import replace

from agent_runtime.framework.config import Settings
from agent_runtime.knowledge import embeddings, rerank


async def test_embedding_provider_is_cached(monkeypatch):
    calls: list[dict] = []

    class FakeProvider:
        dim = 1024

        def __init__(self, **kwargs):
            calls.append(kwargs)

        async def embed(self, texts):
            return [[0.0] * self.dim for _ in texts]

        async def aclose(self):
            pass

    monkeypatch.setattr(embeddings, "OpenAIEmbeddingProvider", FakeProvider)
    embeddings.reset_provider_cache()
    settings = replace(
        Settings(),
        embedding_base_url="http://embed/v1",
        embedding_api_key="secret",
        embedding_model="m",
        embedding_dim=1024,
    )

    first = embeddings.get_provider({}, settings)
    second = embeddings.get_provider({}, replace(settings))
    assert first is second
    assert len(calls) == 1

    changed = embeddings.get_provider({}, replace(settings, embedding_model="m2"))
    assert changed is not first
    assert len(calls) == 2

    injected = object()
    assert embeddings.get_provider({"EMBEDDING_PROVIDER": injected}, settings) is injected
    await embeddings.close_provider_cache()


async def test_reranker_is_cached(monkeypatch):
    calls: list[dict] = []

    class FakeReranker:
        def __init__(self, **kwargs):
            calls.append(kwargs)

        async def rerank(self, query, documents):
            return [0.0 for _ in documents]

        async def aclose(self):
            pass

    monkeypatch.setattr(rerank, "TEIRerankProvider", FakeReranker)
    rerank.reset_provider_cache()
    settings = replace(
        Settings(),
        rerank_base_url="http://rerank/v1",
        rerank_provider="tei",
        rerank_model="m",
        rerank_timeout=5,
    )

    first = rerank.get_reranker({}, settings)
    second = rerank.get_reranker({}, replace(settings))
    assert first is second
    assert len(calls) == 1

    changed = rerank.get_reranker({}, replace(settings, rerank_timeout=6))
    assert changed is not first
    assert len(calls) == 2

    injected = object()
    assert rerank.get_reranker({"RERANK_PROVIDER": injected}, settings) is injected
    await rerank.close_provider_cache()
