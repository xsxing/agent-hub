"""知识库 API：CRUD、权限、共享发布、文档入库。"""

from __future__ import annotations

from dataclasses import replace

import pytest
from agent_runtime.framework.config import Settings
from agent_runtime.knowledge.embeddings import FakeEmbeddingProvider
from agent_runtime.knowledge.lexical import TOKENIZER_VERSION
from agent_runtime.knowledge.models import KB_VECTOR_DIM, KbChunk
from agent_runtime.knowledge.rerank import RerankUnavailable
from agent_runtime.knowledge.service import resolve_readable_kb_ids
from sqlalchemy import select, update

from tests.conftest import login, register
from tests.test_knowledge_parsers import docx_bytes, pdf_bytes, xlsx_bytes

DOC = """# 退款政策

商品完好且七天内可申请无理由退款。

## 特殊商品

定制商品不支持无理由退款，质量问题除外。
"""


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def admin_token(client):
    await register(client, "kbadmin")
    return (await login(client, "kbadmin"))["access_token"]


@pytest.fixture
async def token(client, admin_token):
    await register(client, "kbuser")
    return (await login(client, "kbuser"))["access_token"]


@pytest.fixture
async def token_b(client, admin_token, token):
    await register(client, "kbother")
    return (await login(client, "kbother"))["access_token"]


@pytest.fixture
def fake_embedding(agent_app):
    provider = FakeEmbeddingProvider()
    agent_app.config["EMBEDDING_PROVIDER"] = provider
    return provider


async def create_kb(agent_client, token: str, name: str = "退款政策", visibility: str = "private"):
    return await agent_client.post(
        "/api/knowledge/bases",
        json={"name": name, "description": "测试知识库", "visibility": visibility},
        headers=auth(token),
    )


async def upload(
    agent_client,
    token: str,
    kb_id: str,
    content: str | bytes = DOC,
    filename: str = "refund.md",
):
    payload = content.encode() if isinstance(content, str) else content
    return await agent_client.post(
        f"/api/knowledge/bases/{kb_id}/documents",
        files={"file": (filename, payload)},
        headers=auth(token),
    )


def constant_embedding(agent_app):
    """所有文本映射到同一向量：保证检索命中且相似度为 1。"""
    provider = FakeEmbeddingProvider(fn=lambda _text: [1.0] * KB_VECTOR_DIM)
    agent_app.config["EMBEDDING_PROVIDER"] = provider
    return provider


async def post_search(agent_client, token: str, body: dict):
    return await agent_client.post("/api/knowledge/search", json=body, headers=auth(token))


async def test_create_list_detail_delete(agent_client, token, fake_embedding):
    created = await create_kb(agent_client, token)
    assert created.status_code == 201, created.text
    kb = created.json()
    assert kb["name"] == "退款政策"
    assert kb["owned"] is True

    listing = (await agent_client.get("/api/knowledge/bases", headers=auth(token))).json()
    assert [item["name"] for item in listing] == ["退款政策"]

    detail = (
        await agent_client.get(f"/api/knowledge/bases/{kb['id']}", headers=auth(token))
    ).json()
    assert detail["documents"] == []

    deleted = await agent_client.delete(f"/api/knowledge/bases/{kb['id']}", headers=auth(token))
    assert deleted.status_code == 200
    assert (await agent_client.get("/api/knowledge/bases", headers=auth(token))).json() == []


async def test_duplicate_and_non_admin_shared(agent_client, token):
    assert (await create_kb(agent_client, token)).status_code == 201
    duplicate = await create_kb(agent_client, token)
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["code"] == "knowledge_exists"

    forbidden = await create_kb(agent_client, token, name="共享库", visibility="shared")
    assert forbidden.status_code == 403


async def test_private_kb_is_isolated(agent_client, token, token_b):
    kb = (await create_kb(agent_client, token)).json()
    assert (await agent_client.get("/api/knowledge/bases", headers=auth(token_b))).json() == []
    assert (
        await agent_client.get(f"/api/knowledge/bases/{kb['id']}", headers=auth(token_b))
    ).status_code == 404
    assert (
        await agent_client.delete(f"/api/knowledge/bases/{kb['id']}", headers=auth(token_b))
    ).status_code == 404


async def test_admin_shared_and_publish(agent_client, admin_token, token_b):
    shared = await create_kb(agent_client, admin_token, name="共享政策", visibility="shared")
    assert shared.status_code == 201
    shared_kb = shared.json()
    assert shared_kb["shared"] is True

    listing = (await agent_client.get("/api/knowledge/bases", headers=auth(token_b))).json()
    assert any(item["id"] == shared_kb["id"] for item in listing)
    assert (
        await agent_client.get(f"/api/knowledge/bases/{shared_kb['id']}", headers=auth(token_b))
    ).status_code == 200
    assert (
        await agent_client.delete(f"/api/knowledge/bases/{shared_kb['id']}", headers=auth(token_b))
    ).status_code == 404

    private = (await create_kb(agent_client, admin_token, name="待发布")).json()
    published = await agent_client.post(
        f"/api/knowledge/bases/{private['id']}/publish",
        headers=auth(admin_token),
    )
    assert published.status_code == 201
    assert published.json()["shared"] is True
    assert any(
        item["id"] == private["id"]
        for item in (await agent_client.get("/api/knowledge/bases", headers=auth(token_b))).json()
    )


async def test_upload_document_and_dedupe(agent_client, token, fake_embedding):
    kb = (await create_kb(agent_client, token)).json()
    first = await upload(agent_client, token, kb["id"])
    assert first.status_code == 201, first.text
    doc = first.json()
    assert doc["status"] == "ready"
    assert doc["chunk_count"] > 0

    duplicate = await upload(agent_client, token, kb["id"])
    assert duplicate.status_code == 201
    assert duplicate.json()["id"] == doc["id"]

    detail = (
        await agent_client.get(f"/api/knowledge/bases/{kb['id']}", headers=auth(token))
    ).json()
    assert len(detail["documents"]) == 1
    assert detail["documents"][0]["filename"] == "refund.md"

    deleted = await agent_client.delete(
        f"/api/knowledge/bases/{kb['id']}/documents/{doc['id']}",
        headers=auth(token),
    )
    assert deleted.status_code == 200
    detail = (
        await agent_client.get(f"/api/knowledge/bases/{kb['id']}", headers=auth(token))
    ).json()
    assert detail["documents"] == []


async def test_upload_without_embedding_provider(agent_client, agent_app, token):
    agent_app.config["EMBEDDING_PROVIDER"] = None
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), embedding_base_url="")
    kb = (await create_kb(agent_client, token)).json()
    response = await upload(agent_client, token, kb["id"])
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "embedding_not_configured"


async def test_upload_non_utf8(agent_client, token, fake_embedding):
    kb = (await create_kb(agent_client, token)).json()
    response = await agent_client.post(
        f"/api/knowledge/bases/{kb['id']}/documents",
        files={"file": ("bad.md", b"\xff\xfe\x00")},
        headers=auth(token),
    )
    assert response.status_code == 400


async def test_upload_size_limit(agent_client, agent_app, token, fake_embedding):
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), kb_max_document_bytes=10)
    kb = (await create_kb(agent_client, token)).json()
    response = await upload(agent_client, token, kb["id"], content="x" * 100)
    assert response.status_code == 413


async def test_status_endpoint(agent_client, agent_app, token, fake_embedding):
    status = (await agent_client.get("/api/knowledge/status", headers=auth(token))).json()
    assert status["configured"] is True
    assert status["dim"] == 1024

    agent_app.config["EMBEDDING_PROVIDER"] = None
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), embedding_base_url="")
    status = (await agent_client.get("/api/knowledge/status", headers=auth(token))).json()
    assert status["configured"] is False


async def test_upload_supported_formats(agent_client, token, fake_embedding):
    kb = (await create_kb(agent_client, token, name="格式测试")).json()
    cases = [
        ("policy.pdf", pdf_bytes("REFUND 15 DAYS", pages=1)),
        ("policy.docx", docx_bytes(headings=("退款政策",), paragraphs=("15 天内可退",))),
        ("policy.xlsx", xlsx_bytes({"退款": [["条件", "天数"], ["商品完好", "15"]]})),
        ("policy.csv", "条件,天数\n商品完好,15\n".encode()),
        ("policy.tsv", "条件\t天数\n商品完好\t15\n".encode()),
        ("policy.html", "<h1>退款政策</h1><p>15 天内可退</p>".encode()),
        ("policy.json", '{"policy":"15 天内可退"}'.encode()),
        ("policy.md", "# 退款政策\n\n15 天内可退".encode()),
        ("policy.txt", "15 天内可退".encode()),
    ]
    for filename, content in cases:
        response = await upload(agent_client, token, kb["id"], content=content, filename=filename)
        assert response.status_code == 201, (filename, response.text)
        document = response.json()
        assert document["status"] == "ready", filename
        assert document["chunk_count"] > 0, filename


async def test_upload_rejects_and_marks_failed(agent_client, token, fake_embedding):
    kb = (await create_kb(agent_client, token, name="错误格式")).json()

    image = await upload(agent_client, token, kb["id"], content=b"fake", filename="a.png")
    assert image.status_code == 400
    assert image.json()["detail"]["code"] == "unsupported_file_type"

    legacy = await upload(agent_client, token, kb["id"], content=b"fake", filename="a.doc")
    assert legacy.status_code == 400
    assert legacy.json()["detail"]["code"] == "legacy_format"

    detail = (
        await agent_client.get(f"/api/knowledge/bases/{kb['id']}", headers=auth(token))
    ).json()
    assert detail["documents"] == []

    bad_json = await upload(agent_client, token, kb["id"], content=b"{bad", filename="bad.json")
    assert bad_json.status_code == 400
    assert bad_json.json()["detail"]["code"] == "parse_failed"

    scanned = await upload(
        agent_client,
        token,
        kb["id"],
        content=pdf_bytes("", pages=1),
        filename="scan.pdf",
    )
    assert scanned.status_code == 400
    assert scanned.json()["detail"]["code"] == "no_text"

    detail = (
        await agent_client.get(f"/api/knowledge/bases/{kb['id']}", headers=auth(token))
    ).json()
    assert len(detail["documents"]) == 2
    for document in detail["documents"]:
        assert document["status"] == "failed"
        assert document["chunk_count"] == 0
        assert document["error"]


async def test_chunk_limit_marks_failed(agent_client, agent_app, token, fake_embedding):
    agent_app.config["AGENT_SETTINGS"] = replace(
        Settings(), kb_max_chunks=1, kb_chunk_chars=10, kb_chunk_overlap=0
    )
    kb = (await create_kb(agent_client, token, name="超长文档")).json()
    response = await upload(agent_client, token, kb["id"], content="甲" * 100, filename="long.md")
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "chunk_limit"

    detail = (
        await agent_client.get(f"/api/knowledge/bases/{kb['id']}", headers=auth(token))
    ).json()
    assert len(detail["documents"]) == 1
    assert detail["documents"][0]["status"] == "failed"
    assert detail["documents"][0]["chunk_count"] == 0


SEARCH_CHUNK_FIELDS = {
    "chunk_id",
    "kb_id",
    "document_id",
    "filename",
    "seq",
    "heading_path",
    "content",
    "score",
    "vector_score",
    "lexical_score",
    "rerank_score",
}

STATUS_FIELDS = {"configured", "model", "dim", "error", "lexical_index"}


class FakeReranker:
    """测试用重排器：按文档数返回递减/固定分数，或抛 ``RerankUnavailable``。"""

    def __init__(
        self,
        *,
        value: float | None = None,
        error: Exception | None = None,
    ):
        self.value = value
        self.error = error
        self.calls: list[tuple[str, list[str]]] = []

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        self.calls.append((query, list(documents)))
        if self.error is not None:
            raise self.error
        if self.value is not None:
            return [self.value for _ in documents]
        return [max(0.0, 1.0 - 0.05 * index) for index in range(len(documents))]


def retrieval_meta(response):
    return response.json()["retrieval"]


async def test_search_owned_kb_returns_ranked_chunks(agent_client, agent_app, token):
    constant_embedding(agent_app)
    kb = (await create_kb(agent_client, token)).json()
    assert (await upload(agent_client, token, kb["id"])).status_code == 201

    response = await post_search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款政策"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["query"] == "退款政策"
    chunks = data["chunks"]
    assert chunks
    for chunk in chunks:
        assert set(chunk) == SEARCH_CHUNK_FIELDS
        assert chunk["kb_id"] == kb["id"]
        assert chunk["filename"] == "refund.md"
        assert chunk["content"]
        assert 0 <= chunk["score"] <= 1
    scores = [chunk["score"] for chunk in chunks]
    assert scores == sorted(scores, reverse=True)
    # 默认开启混合检索、未配置重排：RRF 排序分。
    meta = data["retrieval"]
    assert set(meta) == {"mode", "rerank", "score_kind", "exhaustive", "candidates"}
    assert meta["mode"] == "hybrid"
    assert meta["rerank"] == "disabled"
    assert meta["score_kind"] == "rrf"
    assert meta["exhaustive"] is False
    assert isinstance(meta["candidates"], int) and meta["candidates"] >= 0
    # “退款政策”同时命中标题与正文，两腿都应有阶段分数。
    assert any(chunk["vector_score"] is not None for chunk in chunks)
    assert any(chunk["lexical_score"] is not None for chunk in chunks)
    assert all(chunk["rerank_score"] is None for chunk in chunks)


async def test_upload_sets_lexical_columns(agent_client, agent_app, token, fake_embedding):
    kb = (await create_kb(agent_client, token)).json()
    uploaded = await upload(agent_client, token, kb["id"])
    assert uploaded.status_code == 201, uploaded.text
    document_id = uploaded.json()["id"]

    async with agent_app.state.sessionmaker() as session:
        rows = (
            await session.scalars(select(KbChunk).where(KbChunk.document_id == document_id))
        ).all()

    assert rows
    combined = " ".join(row.search_text for row in rows)
    tokens = set(combined.split())
    assert {"退款", "政策", "商品"} <= tokens
    # 标题路径“退款政策 > 特殊商品”也进入索引文本。
    assert {"特殊"} <= tokens
    for row in rows:
        assert row.search_text
        assert row.tokenizer_version == TOKENIZER_VERSION


async def test_search_hybrid_rerank(agent_client, agent_app, token):
    constant_embedding(agent_app)
    reranker = FakeReranker()
    agent_app.config["RERANK_PROVIDER"] = reranker
    kb = (await create_kb(agent_client, token)).json()
    assert (await upload(agent_client, token, kb["id"])).status_code == 201

    response = await post_search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    assert response.status_code == 200, response.text
    data = response.json()
    meta = data["retrieval"]
    assert meta["mode"] == "hybrid_rerank"
    assert meta["rerank"] == "applied"
    assert meta["score_kind"] == "rerank"
    assert meta["exhaustive"] is False
    chunks = data["chunks"]
    assert chunks
    assert reranker.calls
    # 重排输入带文件名与正文上下文。
    assert reranker.calls[0][1][0].startswith("文档：refund.md")
    for chunk in chunks:
        assert chunk["rerank_score"] is not None
        assert chunk["score"] == chunk["rerank_score"]
    scores = [chunk["score"] for chunk in chunks]
    assert scores == sorted(scores, reverse=True)


async def test_search_vector_only(agent_client, agent_app, token):
    constant_embedding(agent_app)
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), kb_hybrid_enabled=False)
    kb = (await create_kb(agent_client, token)).json()
    assert (await upload(agent_client, token, kb["id"])).status_code == 201

    response = await post_search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    assert response.status_code == 200, response.text
    data = response.json()
    meta = data["retrieval"]
    assert meta["mode"] == "vector"
    assert meta["rerank"] == "disabled"
    assert meta["score_kind"] == "cosine"
    chunks = data["chunks"]
    assert chunks
    for chunk in chunks:
        assert chunk["lexical_score"] is None
        assert chunk["score"] == chunk["vector_score"]


async def test_search_vector_rerank(agent_client, agent_app, token):
    constant_embedding(agent_app)
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), kb_hybrid_enabled=False)
    agent_app.config["RERANK_PROVIDER"] = FakeReranker()
    kb = (await create_kb(agent_client, token)).json()
    assert (await upload(agent_client, token, kb["id"])).status_code == 201

    response = await post_search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    assert response.status_code == 200, response.text
    meta = retrieval_meta(response)
    assert meta["mode"] == "vector_rerank"
    assert meta["rerank"] == "applied"
    assert meta["score_kind"] == "rerank"


async def test_search_rerank_unavailable_falls_back(agent_client, agent_app, token):
    constant_embedding(agent_app)
    agent_app.config["RERANK_PROVIDER"] = FakeReranker(
        error=RerankUnavailable("重排服务不可用或超时，已返回融合检索结果")
    )
    kb = (await create_kb(agent_client, token)).json()
    assert (await upload(agent_client, token, kb["id"])).status_code == 201

    response = await post_search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    assert response.status_code == 200, response.text
    data = response.json()
    meta = data["retrieval"]
    assert meta["mode"] == "hybrid"
    assert meta["rerank"] == "unavailable"
    assert meta["score_kind"] == "rrf"
    assert data["chunks"]
    assert all(chunk["rerank_score"] is None for chunk in data["chunks"])


async def test_search_exhaustive_when_small_library(agent_client, agent_app, token):
    constant_embedding(agent_app)
    reranker = FakeReranker()
    agent_app.config["RERANK_PROVIDER"] = reranker
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), kb_exhaustive_rerank_max_chunks=1000)
    kb = (await create_kb(agent_client, token)).json()
    uploaded = await upload(agent_client, token, kb["id"])
    assert uploaded.status_code == 201, uploaded.text
    chunk_count = uploaded.json()["chunk_count"]

    response = await post_search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    assert response.status_code == 200, response.text
    meta = retrieval_meta(response)
    assert meta["exhaustive"] is True
    assert meta["mode"] == "hybrid_rerank"
    assert meta["rerank"] == "applied"
    assert meta["score_kind"] == "rerank"
    # 全部切块参与重排（DOC 两节，配额内两条）。
    assert reranker.calls
    assert len(reranker.calls[0][1]) == chunk_count


async def test_search_not_exhaustive_over_threshold(agent_client, agent_app, token):
    constant_embedding(agent_app)
    reranker = FakeReranker()
    agent_app.config["RERANK_PROVIDER"] = reranker
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), kb_exhaustive_rerank_max_chunks=1)
    kb = (await create_kb(agent_client, token)).json()
    uploaded = await upload(agent_client, token, kb["id"])
    assert uploaded.status_code == 201
    assert uploaded.json()["chunk_count"] > 1

    response = await post_search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    assert response.status_code == 200, response.text
    meta = retrieval_meta(response)
    assert meta["exhaustive"] is False
    assert meta["mode"] == "hybrid_rerank"


async def test_search_exhaustive_requires_reranker(agent_client, agent_app, token):
    constant_embedding(agent_app)
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), kb_exhaustive_rerank_max_chunks=1000)
    kb = (await create_kb(agent_client, token)).json()
    assert (await upload(agent_client, token, kb["id"])).status_code == 201

    response = await post_search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    assert response.status_code == 200, response.text
    meta = retrieval_meta(response)
    assert meta["exhaustive"] is False
    assert meta["mode"] == "hybrid"
    assert meta["rerank"] == "disabled"


async def test_search_rerank_min_score_filters_all(agent_client, agent_app, token):
    constant_embedding(agent_app)
    agent_app.config["RERANK_PROVIDER"] = FakeReranker(value=0.1)
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), rerank_min_score=0.9)
    kb = (await create_kb(agent_client, token)).json()
    assert (await upload(agent_client, token, kb["id"])).status_code == 201

    response = await post_search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["chunks"] == []
    meta = data["retrieval"]
    assert meta["rerank"] == "applied"
    assert meta["score_kind"] == "rerank"


async def test_search_candidate_limit_smaller_than_top_k(agent_client, agent_app, token):
    constant_embedding(agent_app)
    agent_app.config["AGENT_SETTINGS"] = replace(
        Settings(),
        kb_chunk_chars=10,
        kb_chunk_overlap=0,
        kb_max_chunks=100,
        kb_max_chunks_per_document=0,
        kb_max_chunks_per_heading=0,
    )
    # 每 10 个字符一个窗口且内容互不相同，避免被正文去重合并。
    content = "".join(chr(0x4E00 + index) * 10 for index in range(10))
    kb = (await create_kb(agent_client, token, name="切块")).json()
    uploaded = await upload(agent_client, token, kb["id"], content=content, filename="many.md")
    assert uploaded.status_code == 201, uploaded.text
    assert uploaded.json()["chunk_count"] >= 6

    response = await post_search(
        agent_client,
        token,
        {"kb_ids": [kb["id"]], "query": "甲", "top_k": 5, "candidate_limit": 3},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    # 有效候选数取 max(candidate_limit, top_k) = 5。
    assert len(data["chunks"]) == 5
    assert data["retrieval"]["candidates"] == 5


async def test_status_lexical_index(agent_client, agent_app, token, fake_embedding):
    status = (await agent_client.get("/api/knowledge/status", headers=auth(token))).json()
    assert set(status) == STATUS_FIELDS
    assert status["lexical_index"] == {
        "tokenizer_version": TOKENIZER_VERSION,
        "stale_chunks": 0,
    }

    kb = (await create_kb(agent_client, token)).json()
    uploaded = await upload(agent_client, token, kb["id"])
    assert uploaded.status_code == 201, uploaded.text
    document_id = uploaded.json()["id"]
    async with agent_app.state.sessionmaker() as session:
        chunk_count = (
            await session.execute(select(KbChunk.id).where(KbChunk.document_id == document_id))
        ).all()
        await session.execute(
            update(KbChunk)
            .where(KbChunk.document_id == document_id)
            .values(tokenizer_version="old-tokenizer")
        )
        await session.commit()

    status = (await agent_client.get("/api/knowledge/status", headers=auth(token))).json()
    assert status["configured"] is True
    assert status["lexical_index"]["tokenizer_version"] == TOKENIZER_VERSION
    assert status["lexical_index"]["stale_chunks"] == len(chunk_count)


async def test_search_shared_kb(agent_client, agent_app, admin_token, token_b):
    constant_embedding(agent_app)
    kb = (await create_kb(agent_client, admin_token, name="共享政策", visibility="shared")).json()
    assert (await upload(agent_client, admin_token, kb["id"])).status_code == 201

    response = await post_search(agent_client, token_b, {"kb_ids": [kb["id"]], "query": "退款"})
    assert response.status_code == 200, response.text
    chunks = response.json()["chunks"]
    assert chunks
    assert all(chunk["kb_id"] == kb["id"] for chunk in chunks)


async def test_search_cross_user_private_kb_rejected(agent_client, agent_app, token, token_b):
    constant_embedding(agent_app)
    kb = (await create_kb(agent_client, token)).json()
    response = await post_search(agent_client, token_b, {"kb_ids": [kb["id"]], "query": "退款"})
    assert response.status_code == 400
    payload = response.json()
    assert payload["detail"]["code"] == "knowledge_not_available"
    assert "chunks" not in payload


async def test_search_admin_can_read_private_kb(agent_client, agent_app, admin_token, token):
    constant_embedding(agent_app)
    kb = (await create_kb(agent_client, token)).json()
    assert (await upload(agent_client, token, kb["id"])).status_code == 201

    response = await post_search(agent_client, admin_token, {"kb_ids": [kb["id"]], "query": "退款"})
    assert response.status_code == 200, response.text
    assert response.json()["chunks"]


async def test_search_empty_result(agent_client, agent_app, token):
    constant_embedding(agent_app)
    kb = (await create_kb(agent_client, token)).json()
    response = await post_search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    assert response.status_code == 200
    data = response.json()
    assert data["query"] == "退款"
    assert data["chunks"] == []


@pytest.mark.parametrize(
    "body",
    [
        {"kb_ids": [], "query": "退款"},
        {"kb_ids": ["kb"], "query": ""},
        {"kb_ids": ["kb"], "query": "   "},
        {"kb_ids": ["kb"], "query": 123},
        {"kb_ids": ["kb"], "query": "退款", "top_k": 0},
        {"kb_ids": ["kb"], "query": "退款", "top_k": 11},
        {"kb_ids": ["kb"], "query": "退款", "top_k": True},
        {"kb_ids": ["kb"], "query": "退款", "top_k": "3"},
        {"kb_ids": ["kb"], "query": "退款", "candidate_limit": 0},
        {"kb_ids": ["kb"], "query": "退款", "candidate_limit": 101},
        {"kb_ids": ["kb"], "query": "退款", "candidate_limit": True},
        {"kb_ids": ["kb"], "query": "退款", "candidate_limit": "3"},
        {"kb_ids": "kb", "query": "退款"},
    ],
)
async def test_search_validation_errors(agent_client, agent_app, token, body):
    constant_embedding(agent_app)
    response = await post_search(agent_client, token, body)
    if body.get("kb_ids") == []:
        assert response.status_code == 400, response.text
        assert response.json()["detail"]["code"] == "invalid_knowledge"
    else:
        assert response.status_code == 422, response.text
        assert isinstance(response.json()["detail"], list)


async def test_search_embedding_not_configured(agent_client, agent_app, token):
    agent_app.config["EMBEDDING_PROVIDER"] = None
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), embedding_base_url="")
    kb = (await create_kb(agent_client, token)).json()
    response = await post_search(agent_client, token, {"kb_ids": [kb["id"]], "query": "退款"})
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "embedding_not_configured"


async def test_search_dedupes_and_preserves_order(agent_client, agent_app, client, token):
    constant_embedding(agent_app)
    first = (await create_kb(agent_client, token, name="第一库")).json()
    second = (await create_kb(agent_client, token, name="第二库")).json()
    user = (await client.get("/api/auth/me", headers=auth(token))).json()

    async with agent_app.state.sessionmaker() as session:
        kbs = await resolve_readable_kb_ids(
            session,
            [first["id"], second["id"], first["id"], f"  {second['id']}  "],
            user,
        )
        assert [kb.id for kb in kbs] == [first["id"], second["id"]]
        assert await resolve_readable_kb_ids(session, [], user) == []
