"""知识库 API：CRUD、权限、共享发布、文档入库。"""

from __future__ import annotations

import io
from dataclasses import replace

import pytest

from agent.framework.config import Settings
from agent.knowledge.embeddings import FakeEmbeddingProvider
from tests.conftest import login, register

DOC = """# 退款政策

商品完好且七天内可申请无理由退款。

## 特殊商品

定制商品不支持无理由退款，质量问题除外。
"""


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def admin_token(client):
    register(client, "kbadmin")
    return login(client, "kbadmin")["access_token"]


@pytest.fixture
def token(client, admin_token):
    register(client, "kbuser")
    return login(client, "kbuser")["access_token"]


@pytest.fixture
def token_b(client, admin_token, token):
    register(client, "kbother")
    return login(client, "kbother")["access_token"]


@pytest.fixture
def fake_embedding(agent_app):
    provider = FakeEmbeddingProvider()
    agent_app.config["EMBEDDING_PROVIDER"] = provider
    return provider


def create_kb(agent_client, token: str, name: str = "退款政策", visibility: str = "private"):
    return agent_client.post(
        "/api/knowledge/bases",
        json={"name": name, "description": "测试知识库", "visibility": visibility},
        headers=auth(token),
    )


def upload(agent_client, token: str, kb_id: str, content: str = DOC, filename: str = "refund.md"):
    return agent_client.post(
        f"/api/knowledge/bases/{kb_id}/documents",
        data={"file": (io.BytesIO(content.encode()), filename)},
        headers=auth(token),
        content_type="multipart/form-data",
    )


def test_create_list_detail_delete(agent_client, token, fake_embedding):
    created = create_kb(agent_client, token)
    assert created.status_code == 201, created.data
    kb = created.get_json()
    assert kb["name"] == "退款政策"
    assert kb["owned"] is True

    listing = agent_client.get("/api/knowledge/bases", headers=auth(token)).get_json()
    assert [item["name"] for item in listing] == ["退款政策"]

    detail = agent_client.get(
        f"/api/knowledge/bases/{kb['id']}", headers=auth(token)
    ).get_json()
    assert detail["documents"] == []

    deleted = agent_client.delete(
        f"/api/knowledge/bases/{kb['id']}", headers=auth(token)
    )
    assert deleted.status_code == 200
    assert agent_client.get(
        "/api/knowledge/bases", headers=auth(token)
    ).get_json() == []


def test_duplicate_and_non_admin_shared(agent_client, token):
    assert create_kb(agent_client, token).status_code == 201
    duplicate = create_kb(agent_client, token)
    assert duplicate.status_code == 409
    assert duplicate.get_json()["error"] == "knowledge_exists"

    forbidden = create_kb(agent_client, token, name="共享库", visibility="shared")
    assert forbidden.status_code == 403


def test_private_kb_is_isolated(agent_client, token, token_b):
    kb = create_kb(agent_client, token).get_json()
    assert agent_client.get(
        "/api/knowledge/bases", headers=auth(token_b)
    ).get_json() == []
    assert agent_client.get(
        f"/api/knowledge/bases/{kb['id']}", headers=auth(token_b)
    ).status_code == 404
    assert agent_client.delete(
        f"/api/knowledge/bases/{kb['id']}", headers=auth(token_b)
    ).status_code == 404


def test_admin_shared_and_publish(agent_client, admin_token, token_b):
    shared = create_kb(
        agent_client, admin_token, name="共享政策", visibility="shared"
    )
    assert shared.status_code == 201
    shared_kb = shared.get_json()
    assert shared_kb["shared"] is True

    listing = agent_client.get(
        "/api/knowledge/bases", headers=auth(token_b)
    ).get_json()
    assert any(item["id"] == shared_kb["id"] for item in listing)
    assert agent_client.get(
        f"/api/knowledge/bases/{shared_kb['id']}", headers=auth(token_b)
    ).status_code == 200
    assert agent_client.delete(
        f"/api/knowledge/bases/{shared_kb['id']}", headers=auth(token_b)
    ).status_code == 404

    private = create_kb(agent_client, admin_token, name="待发布").get_json()
    published = agent_client.post(
        f"/api/knowledge/bases/{private['id']}/publish",
        headers=auth(admin_token),
    )
    assert published.status_code == 201
    assert published.get_json()["shared"] is True
    assert any(
        item["id"] == private["id"]
        for item in agent_client.get(
            "/api/knowledge/bases", headers=auth(token_b)
        ).get_json()
    )


def test_upload_document_and_dedupe(agent_client, token, fake_embedding):
    kb = create_kb(agent_client, token).get_json()
    first = upload(agent_client, token, kb["id"])
    assert first.status_code == 201, first.data
    doc = first.get_json()
    assert doc["status"] == "ready"
    assert doc["chunk_count"] > 0

    duplicate = upload(agent_client, token, kb["id"])
    assert duplicate.status_code == 201
    assert duplicate.get_json()["id"] == doc["id"]

    detail = agent_client.get(
        f"/api/knowledge/bases/{kb['id']}", headers=auth(token)
    ).get_json()
    assert len(detail["documents"]) == 1
    assert detail["documents"][0]["filename"] == "refund.md"

    deleted = agent_client.delete(
        f"/api/knowledge/bases/{kb['id']}/documents/{doc['id']}",
        headers=auth(token),
    )
    assert deleted.status_code == 200
    detail = agent_client.get(
        f"/api/knowledge/bases/{kb['id']}", headers=auth(token)
    ).get_json()
    assert detail["documents"] == []


def test_upload_without_embedding_provider(agent_client, agent_app, token):
    agent_app.config["EMBEDDING_PROVIDER"] = None
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), embedding_base_url="")
    kb = create_kb(agent_client, token).get_json()
    response = upload(agent_client, token, kb["id"])
    assert response.status_code == 503
    assert response.get_json()["error"] == "embedding_not_configured"


def test_upload_non_utf8(agent_client, token, fake_embedding):
    kb = create_kb(agent_client, token).get_json()
    response = agent_client.post(
        f"/api/knowledge/bases/{kb['id']}/documents",
        data={"file": (io.BytesIO(b"\xff\xfe\x00"), "bad.md")},
        headers=auth(token),
        content_type="multipart/form-data",
    )
    assert response.status_code == 400


def test_upload_size_limit(agent_client, agent_app, token, fake_embedding):
    agent_app.config["AGENT_SETTINGS"] = replace(
        Settings(), kb_max_document_bytes=10
    )
    kb = create_kb(agent_client, token).get_json()
    response = upload(agent_client, token, kb["id"], content="x" * 100)
    assert response.status_code == 413


def test_status_endpoint(agent_client, agent_app, token, fake_embedding):
    status = agent_client.get("/api/knowledge/status", headers=auth(token)).get_json()
    assert status["configured"] is True
    assert status["dim"] == 1024

    agent_app.config["EMBEDDING_PROVIDER"] = None
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), embedding_base_url="")
    status = agent_client.get("/api/knowledge/status", headers=auth(token)).get_json()
    assert status["configured"] is False
