"""知识库未答问题的「有答案时提醒我」（issue #6）。"""

from __future__ import annotations

import pytest
from agent_runtime.knowledge.followups import check_watches_for_document
from agent_runtime.knowledge.models import KbDocument

from tests.conftest import login, register
from tests.fakes import FakeEmbeddingProvider, FakeGateway


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _same_vector(_text: str) -> list[float]:
    vector = [0.0] * 1024
    vector[0] = 1.0
    return vector


@pytest.fixture
def agent_gateway():
    return FakeGateway()


@pytest.fixture
def fixed_embedding(agent_app):
    provider = FakeEmbeddingProvider(fn=_same_vector)
    agent_app.config["EMBEDDING_PROVIDER"] = provider
    return provider


@pytest.fixture
async def token(client):
    await register(client, "followuser")
    return (await login(client, "followuser"))["access_token"]


@pytest.fixture
async def admin_token(client):
    await register(client, "followadmin")
    return (await login(client, "followadmin"))["access_token"]


async def _create_kb(agent_client, token: str) -> dict:
    response = await agent_client.post(
        "/api/knowledge/bases",
        json={"name": "接口文档", "description": "V1/V2 接口", "visibility": "private"},
        headers=auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _create_question_and_watch(
    agent_client, agent_gateway, token: str, kb_id: str
) -> tuple[str, int, dict]:
    agent_gateway.script.append(("知识库中暂时没有找到相关内容。", []))
    response = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "V2 接口一次最多上传几个附件？", "kb_ids": [kb_id]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    session_id = response.json()["session_id"]
    history = (
        await agent_client.get(f"/api/agents/chat/chat/{session_id}/messages", headers=auth(token))
    ).json()
    assistant = [row for row in history if row["role"] == "assistant"][-1]
    watch = await agent_client.put(
        f"/api/agents/chat/chat/{session_id}/messages/{assistant['id']}/answer-watches",
        json={"question": "V2 接口一次最多上传几个附件？", "kb_id": kb_id},
        headers=auth(token),
    )
    assert watch.status_code == 200, watch.text
    return session_id, assistant["id"], watch.json()


async def _upload(agent_client, token: str, kb_id: str, filename: str, content: str) -> dict:
    response = await agent_client.post(
        f"/api/knowledge/bases/{kb_id}/documents",
        files={"file": (filename, content.encode())},
        headers=auth(token),
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _list_watches(agent_client, token: str, session_id: str) -> list[dict]:
    response = await agent_client.get(
        f"/api/agents/chat/chat/{session_id}/answer-watches", headers=auth(token)
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_only_document_with_explicit_answer_triggers_reminder(
    agent_client, agent_gateway, fixed_embedding, token, agent_app
):
    kb = await _create_kb(agent_client, token)
    session_id, message_id, watch = await _create_question_and_watch(
        agent_client, agent_gateway, token, kb["id"]
    )
    assert watch["status"] == "pending"
    assert watch["kb_name"] == "接口文档"

    # 1. 无关周报：模型判定未回答
    agent_gateway.script.append(('{"answered": false, "chunk_id": null, "quote": ""}', []))
    await _upload(
        agent_client, token, kb["id"], "weekly.md", "# 周报\n\n本周完成了需求评审和联调。"
    )
    watches = await _list_watches(agent_client, token, session_id)
    assert watches[0]["status"] == "pending"

    # 2. 提到支持附件上传但没写数量：仍未回答
    agent_gateway.script.append(('{"answered": false, "chunk_id": null, "quote": ""}', []))
    await _upload(
        agent_client,
        token,
        kb["id"],
        "v2-intro.md",
        "# V2 介绍\n\nV2 支持附件上传，具体限制见接口说明。",
    )
    watches = await _list_watches(agent_client, token, session_id)
    assert watches[0]["status"] == "pending"

    # 3. 明确写了数量：命中并生成提醒
    agent_gateway.script.append(
        (
            '{"answered": true, "chunk_id": 1, "quote": "单次请求最多可上传 10 个附件。"}',
            [],
        )
    )
    await _upload(
        agent_client,
        token,
        kb["id"],
        "v2-api.md",
        "# 接口文档\n\n## 附件限制\n\n单次请求最多可上传 10 个附件。",
    )
    watches = await _list_watches(agent_client, token, session_id)
    assert watches[0]["status"] == "notified"
    assert watches[0]["message_id"] == message_id
    evidence = watches[0]["evidence"]
    assert evidence["filename"] == "v2-api.md"
    assert "附件限制" in evidence["heading_path"]
    assert evidence["quote"] == "单次请求最多可上传 10 个附件。"
    assert evidence["document_id"]

    # 重复处理同一文档不重复提醒，也不再调用模型
    calls_before = len(agent_gateway.seen)
    async with agent_app.state.sessionmaker() as db_session:
        doc = await db_session.get(KbDocument, evidence["document_id"])
        assert doc is not None
        from agent_runtime.framework.config import Settings

        notified = await check_watches_for_document(
            db_session,
            doc,
            Settings(),
            provider=fixed_embedding,
            app_config=agent_app.config,
        )
    assert notified == []
    assert len(agent_gateway.seen) == calls_before


async def test_watch_validation_cancel_and_permissions(
    agent_client, agent_gateway, fixed_embedding, token, admin_token, client
):
    kb = await _create_kb(agent_client, token)
    session_id, message_id, watch = await _create_question_and_watch(
        agent_client, agent_gateway, token, kb["id"]
    )
    url = f"/api/agents/chat/chat/{session_id}/messages/{message_id}/answer-watches"

    # 未绑定知识库
    other = await agent_client.post(
        "/api/knowledge/bases",
        json={"name": "未绑定库", "visibility": "private"},
        headers=auth(token),
    )
    unbound = await agent_client.put(
        url,
        json={"question": "问题", "kb_id": other.json()["id"]},
        headers=auth(token),
    )
    assert unbound.status_code == 400
    assert unbound.json()["detail"]["code"] == "kb_not_bound"

    # 取消关注
    deleted = await agent_client.delete(url, headers=auth(token))
    assert deleted.status_code == 200
    watches = await _list_watches(agent_client, token, session_id)
    assert watches[0]["status"] == "cancelled"

    # 其他用户不能查看/操作该会话
    await register(client, "followother")
    other_token = (await login(client, "followother"))["access_token"]
    assert (
        await agent_client.get(
            f"/api/agents/chat/chat/{session_id}/answer-watches", headers=auth(other_token)
        )
    ).status_code == 404
    assert (
        await agent_client.put(
            url, json={"question": "问题", "kb_id": kb["id"]}, headers=auth(other_token)
        )
    ).status_code == 404
    # 取消后的关注不再触发提醒，也不调用判定模型
    calls_before = len(agent_gateway.seen)
    await _upload(
        agent_client,
        token,
        kb["id"],
        "v2-api.md",
        "# 附件限制\n\n单次请求最多可上传 10 个附件。",
    )
    watches = await _list_watches(agent_client, token, session_id)
    assert watches[0]["status"] == "cancelled"
    assert len(agent_gateway.seen) == calls_before
