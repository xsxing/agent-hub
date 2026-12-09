"""AI 话题推荐关闭：普通对话返回空建议且不调用推荐模型。"""

import pytest
from agent_runtime.framework.llm import FakeGateway

from tests.conftest import login, register


@pytest.fixture
def agent_gateway():
    return FakeGateway()


@pytest.fixture
async def token(client):
    await register(client, "topicsuggestoff")
    return (await login(client, "topicsuggestoff"))["access_token"]


def auth(token):
    return {"Authorization": f"Bearer {token}"}


async def test_chat_suggestions_disabled_returns_empty(agent_client, agent_gateway, token):
    agent_gateway.add("普通回复。")

    response = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "你好"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["reply"] == "普通回复。"
    assert body["suggested_actions"] == []
    assert len(agent_gateway.seen) == 1
