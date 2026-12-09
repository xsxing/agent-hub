"""TEI 重排客户端、响应解析与分数处理测试。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from agent_runtime.knowledge.rerank import (
    RERANK_UNAVAILABLE_MESSAGE,
    InfinityRerankProvider,
    RerankUnavailable,
    TEIRerankProvider,
    build_rerank_input,
    get_reranker,
    parse_rerank_response,
    rank_by_scores,
)


def _settings(**overrides) -> SimpleNamespace:
    values = {
        "rerank_provider": "tei",
        "rerank_base_url": "",
        "rerank_model": "BAAI/bge-reranker-v2-m3",
        "rerank_timeout": 15,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://rerank:80",
    )


def test_parse_list_response_reorders_by_index():
    payload = [
        {"index": 1, "score": 0.2},
        {"index": 0, "score": 0.9},
    ]
    assert parse_rerank_response(payload, 2) == [0.9, 0.2]


def test_parse_wrapped_and_bare_scores():
    assert parse_rerank_response({"results": [{"index": 0, "score": 0.5}]}, 1) == [0.5]
    assert parse_rerank_response({"data": [{"index": 0, "score": 0.4}]}, 1) == [0.4]
    assert parse_rerank_response([0.5, 0.7], 2) == [0.5, 0.7]
    assert parse_rerank_response({"scores": [0.5, 0.7]}, 2) == [0.5, 0.7]


def test_parse_accepts_relevance_score():
    assert parse_rerank_response([{"index": 0, "relevance_score": 0.7}], 1) == [0.7]


def test_parse_rejects_wrong_length():
    with pytest.raises(RerankUnavailable):
        parse_rerank_response([{"index": 0, "score": 0.5}], 2)


def test_parse_rejects_duplicate_or_missing_index():
    payload = [
        {"index": 0, "score": 0.5},
        {"index": 0, "score": 0.6},
    ]
    with pytest.raises(RerankUnavailable):
        parse_rerank_response(payload, 2)


def test_parse_rejects_out_of_range_and_bad_score():
    with pytest.raises(RerankUnavailable):
        parse_rerank_response([{"index": 2, "score": 0.5}, {"index": 0, "score": 0.5}], 2)
    with pytest.raises(RerankUnavailable):
        parse_rerank_response([{"index": 0, "score": "x"}, {"index": 1, "score": 0.5}], 2)
    with pytest.raises(RerankUnavailable):
        parse_rerank_response(None, 1)


def test_build_rerank_input_includes_context():
    text = build_rerank_input("refund.md", "退款政策 > 条件", "七天内可退")
    assert "文档：refund.md" in text
    assert "章节：退款政策 > 条件" in text
    assert text.endswith("七天内可退")
    assert build_rerank_input("a.md", "", "正文") == "文档：a.md\n正文"


def test_rank_by_scores_sorts_filters_and_does_not_mutate():
    candidates = [{"chunk_id": 1}, {"chunk_id": 2}, {"chunk_id": 3}]
    ranked = rank_by_scores(candidates, [0.2, 0.8, 1.2], min_score=0.3)
    assert [item["chunk_id"] for item in ranked] == [3, 2]
    assert ranked[0]["rerank_score"] == 1.0
    assert "rerank_score" not in candidates[0]


def test_rank_by_scores_all_filtered_and_length_mismatch():
    assert rank_by_scores([{"chunk_id": 1}], [0.1], min_score=0.5) == []
    with pytest.raises(RerankUnavailable):
        rank_by_scores([{"chunk_id": 1}], [])


def test_get_reranker_injection_and_disabled():
    fake = object()
    assert get_reranker({"RERANK_PROVIDER": fake}, _settings()) is fake
    assert get_reranker({"RERANK_PROVIDER": None}, _settings(rerank_base_url="http://x")) is None
    assert get_reranker({}, _settings()) is None
    provider = get_reranker({}, _settings(rerank_base_url="http://rerank:80"))
    assert isinstance(provider, TEIRerankProvider)
    infinity = get_reranker(
        {},
        _settings(rerank_base_url="http://infinity:7997", rerank_provider="infinity"),
    )
    assert isinstance(infinity, InfinityRerankProvider)


async def test_tei_provider_request_and_response():
    seen: dict = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json=[
                {"index": 1, "score": 0.2},
                {"index": 0, "score": 0.9},
            ],
        )

    async with _client(handler) as client:
        provider = TEIRerankProvider("http://rerank:80", client=client)
        scores = await provider.rerank("退款", ["文档 A", "文档 B"])

    # httpx 会把默认端口 80 从 URL 中规范化掉
    assert seen["url"] == "http://rerank/rerank"
    assert seen["body"] == {
        "model": "BAAI/bge-reranker-v2-m3",
        "query": "退款",
        "texts": ["文档 A", "文档 B"],
        "raw_scores": False,
    }
    assert scores == [0.9, 0.2]


async def test_infinity_provider_request_and_response():
    seen: dict = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "object": "rerank",
                "results": [
                    {"relevance_score": 0.2, "index": 1, "document": None},
                    {"relevance_score": 0.9, "index": 0, "document": None},
                ],
            },
        )

    async with _client(handler) as client:
        provider = InfinityRerankProvider("http://infinity:7997", client=client)
        scores = await provider.rerank("退款", ["文档 A", "文档 B"])

    assert seen["url"].endswith("/rerank")
    assert seen["body"] == {
        "model": "BAAI/bge-reranker-v2-m3",
        "query": "退款",
        "documents": ["文档 A", "文档 B"],
        "top_n": 2,
    }
    assert scores == [0.9, 0.2]


async def test_infinity_provider_raises_on_http_error():
    def handler(request):
        return httpx.Response(500, json={"error": "boom"})

    async with _client(handler) as client:
        provider = InfinityRerankProvider("http://infinity:7997", client=client)
        with pytest.raises(RerankUnavailable) as exc:
            await provider.rerank("退款", ["文档 A"])
    assert str(exc.value) == RERANK_UNAVAILABLE_MESSAGE


async def test_tei_provider_empty_documents():
    provider = TEIRerankProvider("http://rerank:80", client=object())
    assert await provider.rerank("退款", []) == []


async def test_tei_provider_raises_on_http_error():
    def handler(request):
        return httpx.Response(500, json={"error": "boom"})

    async with _client(handler) as client:
        provider = TEIRerankProvider("http://rerank:80", client=client)
        with pytest.raises(RerankUnavailable) as exc:
            await provider.rerank("退款", ["文档 A"])
    assert str(exc.value) == RERANK_UNAVAILABLE_MESSAGE


async def test_tei_provider_raises_on_invalid_response():
    def handler(request):
        return httpx.Response(200, json={"unexpected": True})

    async with _client(handler) as client:
        provider = TEIRerankProvider("http://rerank:80", client=client)
        with pytest.raises(RerankUnavailable):
            await provider.rerank("退款", ["文档 A"])


async def test_tei_provider_raises_on_transport_error():
    def handler(request):
        raise httpx.ReadTimeout("timeout")

    async with _client(handler) as client:
        provider = TEIRerankProvider("http://rerank:80", client=client)
        with pytest.raises(RerankUnavailable):
            await provider.rerank("退款", ["文档 A"])
