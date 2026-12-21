"""辅助模型调用（会话标题/话题推荐/记忆提炼）在配额终止后不得继续调用模型。"""

import pytest
from agent_runtime.framework.llm import LLMResponse
from agent_runtime.framework.models import Observation, ToolSpec
from agent_runtime.framework.tools import RestMcpProxySource

from tests.conftest import login, register
from tests.fakes import FakeGateway


@pytest.fixture
def agent_gateway():
    # 只准备一次主模型响应；若超限后仍有辅助调用，脚本耗尽会报错。
    return FakeGateway()


@pytest.fixture
def session_titles_enabled():
    return True


@pytest.fixture
def topic_suggestions_enabled():
    return True


@pytest.fixture
async def tokens(client):
    await register(client, "auxuser")
    data = await login(client, "auxuser")
    return {
        "token": data["access_token"],
        "user_id": data["user"]["id"],
    }


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


async def test_auxiliary_calls_skipped_after_quota_exceeded(
    agent_client, agent_gateway, tokens, monkeypatch
):
    async def list_specs(self, ctx):
        return [ToolSpec(name="echo", description="echo")]

    async def execute(self, spec, args, ctx):
        return Observation(ok=True, text="pong")

    monkeypatch.setattr(RestMcpProxySource, "list_specs", list_specs)
    monkeypatch.setattr(RestMcpProxySource, "execute", execute)

    r = await agent_client.put(
        f"/api/admin/quotas/users/{tokens['user_id']}",
        json={"period": "daily", "token_limit": 10, "cost_limit_usd": None},
        headers=_auth(tokens["token"]),
    )
    assert r.status_code == 200, r.text

    agent_gateway.script.append(
        LLMResponse(
            content="",
            tool_calls=[{"name": "echo", "arguments": {}, "id": "c1"}],
            usage={"prompt_tokens": 20, "completion_tokens": 0},
            model="deepseek-chat",
        )
    )
    response = await agent_client.post(
        "/api/agents/general/chat",
        json={"message": "执行"},
        headers=_auth(tokens["token"]),
    )
    assert response.status_code == 200, response.text
    assert response.json()["reply"] == "已达到用量配额上限，本次运行已终止。"
    assert len(agent_gateway.seen) == 1
