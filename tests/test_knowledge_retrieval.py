"""混合检索：RRF、配额去重、穷举与重排降级的单元/集成测试。"""

from __future__ import annotations

from dataclasses import replace

import pytest
from agent_runtime.framework.config import Settings
from agent_runtime.knowledge.embeddings import FakeEmbeddingProvider
from agent_runtime.knowledge.models import KB_VECTOR_DIM
from agent_runtime.knowledge.rerank import RerankUnavailable
from agent_runtime.knowledge.retrieval import apply_diversity, rrf_fuse

from tests.conftest import login, register

DOC = """# 退款政策

商品完好且七天内可申请无理由退款。

## 特殊商品

定制商品不支持无理由退款，质量问题除外。
"""


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class FakeReranker:
    """测试用重排器：记录调用并返回固定分数或抛 ``RerankUnavailable``。"""

    def __init__(self, *, value: float = 0.8, error: Exception | None = None):
        self.value = value
        self.error = error
        self.calls = 0
        self.document_counts: list[int] = []

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        self.calls += 1
        self.document_counts.append(len(documents))
        if self.error is not None:
            raise self.error
        return [self.value for _ in documents]


def _cand(
    chunk_id: int,
    *,
    document_id: str = "doc-1",
    heading: str = "",
    content: str | None = None,
    vector_score: float | None = None,
    lexical_score: float | None = None,
) -> dict:
    return {
        "chunk_id": chunk_id,
        "kb_id": "kb-1",
        "document_id": document_id,
        "filename": "refund.md",
        "seq": chunk_id,
        "heading_path": heading,
        "content": content if content is not None else f"正文 {chunk_id}",
        "score": 0.0,
        "vector_score": vector_score,
        "lexical_score": lexical_score,
        "rerank_score": None,
    }


# —— 纯函数：RRF ——


def test_rrf_fuse_dedupes_and_orders_by_fused_score():
    vector = [
        _cand(1, vector_score=0.9),
        _cand(2, vector_score=0.8),
        _cand(3, vector_score=0.7),
    ]
    lexical = [
        _cand(2, lexical_score=0.5),
        _cand(4, lexical_score=0.4),
        _cand(1, lexical_score=0.3),
    ]
    fused = rrf_fuse(vector, lexical, k=60)

    assert [item["chunk_id"] for item in fused] == [2, 1, 4, 3]
    # 同一 chunk 只出现一次，并保留两腿阶段分数。
    assert len({item["chunk_id"] for item in fused}) == len(fused)
    chunk_two = fused[0]
    assert chunk_two["vector_score"] == pytest.approx(0.8)
    assert chunk_two["lexical_score"] == pytest.approx(0.5)


def test_rrf_single_leg_rank_one_is_at_most_half():
    fused = rrf_fuse([_cand(1, vector_score=0.9)], [], k=60)
    assert len(fused) == 1
    assert fused[0]["score"] <= 0.5
    assert fused[0]["score"] == pytest.approx(0.5)


def test_rrf_single_leg_keeps_stage_scores():
    fused = rrf_fuse([], [_cand(7, lexical_score=0.6)], k=60)
    assert fused[0]["vector_score"] is None
    assert fused[0]["lexical_score"] == pytest.approx(0.6)


# —— 纯函数：多样性配额 ——


def test_diversity_applies_document_quota_and_limit():
    candidates = [
        _cand(1, document_id="d1"),
        _cand(2, document_id="d1"),
        _cand(3, document_id="d1"),
        _cand(4, document_id="d2"),
    ]
    selected = apply_diversity(candidates, limit=3, max_per_document=2, max_per_heading=0)
    assert [item["chunk_id"] for item in selected] == [1, 2, 4]


def test_diversity_fills_from_remaining_in_fused_order():
    candidates = [
        _cand(1, document_id="d1"),
        _cand(2, document_id="d1"),
        _cand(3, document_id="d1"),
        _cand(4, document_id="d1"),
    ]
    # 配额每文档 1 条只选出 #1，不足 limit=3 时按融合顺序补满。
    selected = apply_diversity(candidates, limit=3, max_per_document=1, max_per_heading=0)
    assert [item["chunk_id"] for item in selected] == [1, 2, 3]


def test_diversity_heading_quota_and_zero_means_unlimited():
    candidates = [
        _cand(1, heading="退款政策"),
        _cand(2, heading="退款政策"),
        _cand(3, heading="特殊商品"),
    ]
    limited = apply_diversity(candidates, limit=None, max_per_document=0, max_per_heading=1)
    assert [item["chunk_id"] for item in limited] == [1, 3]

    unlimited = apply_diversity(candidates, limit=None, max_per_document=0, max_per_heading=0)
    assert [item["chunk_id"] for item in unlimited] == [1, 2, 3]


def test_diversity_removes_exact_duplicate_content():
    candidates = [
        _cand(1, content="完全相同的正文"),
        _cand(2, content="完全相同的正文"),
        _cand(3, content="另一段正文"),
    ]
    selected = apply_diversity(candidates, limit=10, max_per_document=0, max_per_heading=0)
    assert [item["chunk_id"] for item in selected] == [1, 3]


def test_diversity_limit_none_does_not_fill():
    candidates = [
        _cand(1, document_id="d1"),
        _cand(2, document_id="d1"),
        _cand(3, document_id="d2"),
    ]
    selected = apply_diversity(candidates, limit=None, max_per_document=1, max_per_heading=0)
    assert [item["chunk_id"] for item in selected] == [1, 3]


# —— 集成：检索管线 ——


@pytest.fixture
def fake_embedding(agent_app):
    provider = FakeEmbeddingProvider(fn=lambda _text: [1.0] * KB_VECTOR_DIM)
    agent_app.config["EMBEDDING_PROVIDER"] = provider
    return provider


@pytest.fixture
async def token(client):
    await register(client, "retrievaluser")
    return (await login(client, "retrievaluser"))["access_token"]


async def _create_kb(agent_client, token: str) -> dict:
    response = await agent_client.post(
        "/api/knowledge/bases",
        json={"name": "退款政策", "description": "检索测试", "visibility": "private"},
        headers=auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _upload(agent_client, token: str, kb_id: str) -> dict:
    response = await agent_client.post(
        f"/api/knowledge/bases/{kb_id}/documents",
        files={"file": ("refund.md", DOC.encode())},
        headers=auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _search(agent_client, token: str, body: dict) -> dict:
    response = await agent_client.post("/api/knowledge/search", json=body, headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


async def test_no_query_tokens_falls_back_to_vector_leg(
    agent_client, agent_app, token, fake_embedding
):
    kb = await _create_kb(agent_client, token)
    await _upload(agent_client, token, kb["id"])

    # “如何/什么”都是停用词，查询侧没有有效 token，跳过全文腿。
    data = await _search(agent_client, token, {"kb_ids": [kb["id"]], "query": "如何 什么"})
    meta = data["retrieval"]
    assert meta["mode"] == "hybrid"
    assert meta["score_kind"] == "rrf"
    assert meta["rerank"] == "disabled"
    chunks = data["chunks"]
    assert chunks
    assert all(chunk["lexical_score"] is None for chunk in chunks)
    assert max(chunk["score"] for chunk in chunks) <= 0.5


async def test_rerank_applied_and_stage_scores(agent_client, agent_app, token, fake_embedding):
    reranker = FakeReranker()
    agent_app.config["RERANK_PROVIDER"] = reranker
    kb = await _create_kb(agent_client, token)
    await _upload(agent_client, token, kb["id"])

    data = await _search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    meta = data["retrieval"]
    assert (meta["mode"], meta["rerank"], meta["score_kind"]) == (
        "hybrid_rerank",
        "applied",
        "rerank",
    )
    assert meta["exhaustive"] is False
    assert reranker.calls == 1
    for chunk in data["chunks"]:
        assert chunk["rerank_score"] == pytest.approx(0.8)
        assert chunk["score"] == chunk["rerank_score"]


async def test_rerank_unavailable_returns_fused_chunks(
    agent_client, agent_app, token, fake_embedding
):
    agent_app.config["RERANK_PROVIDER"] = FakeReranker(
        error=RerankUnavailable("重排服务不可用或超时，已返回融合检索结果")
    )
    kb = await _create_kb(agent_client, token)
    await _upload(agent_client, token, kb["id"])

    data = await _search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    meta = data["retrieval"]
    assert meta["mode"] == "hybrid"
    assert meta["rerank"] == "unavailable"
    assert meta["score_kind"] == "rrf"
    assert data["chunks"]
    assert all(chunk["rerank_score"] is None for chunk in data["chunks"])


async def test_hybrid_disabled_uses_cosine_scores(agent_client, agent_app, token, fake_embedding):
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), kb_hybrid_enabled=False)
    kb = await _create_kb(agent_client, token)
    await _upload(agent_client, token, kb["id"])

    data = await _search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    meta = data["retrieval"]
    assert (meta["mode"], meta["rerank"], meta["score_kind"]) == (
        "vector",
        "disabled",
        "cosine",
    )
    for chunk in data["chunks"]:
        assert chunk["lexical_score"] is None
        assert chunk["score"] == chunk["vector_score"]


async def test_exhaustive_reranks_all_chunks_in_small_library(
    agent_client, agent_app, token, fake_embedding
):
    reranker = FakeReranker()
    agent_app.config["RERANK_PROVIDER"] = reranker
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), kb_exhaustive_rerank_max_chunks=1000)
    kb = await _create_kb(agent_client, token)
    uploaded = await _upload(agent_client, token, kb["id"])

    data = await _search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    meta = data["retrieval"]
    assert meta["exhaustive"] is True
    assert (meta["mode"], meta["rerank"], meta["score_kind"]) == (
        "hybrid_rerank",
        "applied",
        "rerank",
    )
    assert reranker.document_counts == [uploaded["chunk_count"]]


async def test_exhaustive_skipped_over_threshold(agent_client, agent_app, token, fake_embedding):
    reranker = FakeReranker()
    agent_app.config["RERANK_PROVIDER"] = reranker
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), kb_exhaustive_rerank_max_chunks=1)
    kb = await _create_kb(agent_client, token)
    uploaded = await _upload(agent_client, token, kb["id"])
    assert uploaded["chunk_count"] > 1

    data = await _search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    meta = data["retrieval"]
    assert meta["exhaustive"] is False
    assert meta["mode"] == "hybrid_rerank"


async def test_exhaustive_skipped_without_reranker(agent_client, agent_app, token, fake_embedding):
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), kb_exhaustive_rerank_max_chunks=1000)
    kb = await _create_kb(agent_client, token)
    await _upload(agent_client, token, kb["id"])

    data = await _search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    meta = data["retrieval"]
    assert meta["exhaustive"] is False
    assert (meta["mode"], meta["rerank"], meta["score_kind"]) == (
        "hybrid",
        "disabled",
        "rrf",
    )


async def test_exhaustive_rerank_failure_falls_back(agent_client, agent_app, token, fake_embedding):
    agent_app.config["RERANK_PROVIDER"] = FakeReranker(
        error=RerankUnavailable("重排服务不可用或超时，已返回融合检索结果")
    )
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), kb_exhaustive_rerank_max_chunks=1000)
    kb = await _create_kb(agent_client, token)
    await _upload(agent_client, token, kb["id"])

    data = await _search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    meta = data["retrieval"]
    assert meta["exhaustive"] is False
    assert meta["rerank"] == "unavailable"
    assert data["chunks"]
