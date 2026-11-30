"""生产配置路径回归：不注入 gateway，走 create_app 的 LitellmGateway 配置链。"""

import pytest
from agent_runtime.framework.llm import LLMResponse

from tests.conftest import login, register


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def token(client):
    await register(client, "cfguser")
    return (await login(client, "cfguser"))["access_token"]


@pytest.fixture
def backend(monkeypatch):
    import agent_runtime.config_forward_proxy as config_forward_proxy

    calls = {"fetch": 0}

    async def fake_fetch(url, token, timeout=5.0):
        calls["fetch"] += 1
        return {
            "base_url": "http://mock",
            "api_key": "k",
            "model": "global-model",
            "reasoning_effort": "high",
            "source": "db",
        }

    monkeypatch.setattr(config_forward_proxy, "fetch_backend_config", fake_fetch)
    return calls


@pytest.fixture
def fake_gateway(monkeypatch):
    import agent_runtime.app as app_module

    calls = []

    class RecordingGateway:
        async def chat(self, messages, tools, config):
            calls.append({"model": config.model, "effort": config.reasoning_effort})
            return LLMResponse(content="生产路径回复")

    monkeypatch.setattr(app_module, "LitellmGateway", RecordingGateway)
    return calls


async def test_generic_chat_uses_production_config_path(agent_client, backend, fake_gateway, token):
    response = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "你好"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    assert response.json()["reply"] == "生产路径回复"
    assert backend["fetch"] == 1
    assert fake_gateway == [{"model": "global-model", "effort": "high"}]


async def test_build_client_returns_client_with_callable_chat(monkeypatch):
    import agent_runtime.deepseek as deepseek_module
    from agent_runtime.model_config import EffectiveConfig, build_client

    recorded = {}

    class FakeCompletions:
        async def create(self, **kwargs):
            recorded.update(kwargs)

            class Message:
                content = "ok"
                tool_calls = None

            class Choice:
                message = Message()

            class Response:
                choices = [Choice()]

            return Response()

    class FakeChat:
        def __init__(self):
            self.completions = FakeCompletions()

    class FakeOpenAI:
        def __init__(self, api_key, base_url):
            self.api_key = api_key
            self.base_url = base_url
            self.chat = FakeChat()

    monkeypatch.setattr(deepseek_module.openai, "AsyncOpenAI", FakeOpenAI)

    client = build_client(EffectiveConfig("http://mock", "k", "mock-model", "low"))
    content, tool_calls = await client.chat(
        [{"role": "user", "content": "hi"}], model="mock-model", reasoning_effort="low"
    )

    assert content == "ok"
    assert tool_calls == []
    assert recorded["model"] == "mock-model"
    assert recorded["reasoning_effort"] == "low"


async def test_no_config_returns_502(agent_client, backend, token, monkeypatch):
    import agent_runtime.config_forward_proxy as config_forward_proxy

    async def empty(*a, **k):
        return {
            "base_url": "",
            "api_key": "",
            "model": "",
            "reasoning_effort": None,
            "source": "env",
        }

    monkeypatch.setattr(config_forward_proxy, "fetch_backend_config", empty)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    response = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "你好"}, headers=auth(token)
    )
    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "llm_unavailable"


async def test_resume_production_path_applies_session_override(
    agent_client, backend, fake_gateway, token
):
    first = await agent_client.post(
        "/api/agents/resume/chat", json={"message": "写简历"}, headers=auth(token)
    )
    assert first.status_code == 200, first.text
    sid = first.json()["session_id"]
    patched = await agent_client.patch(
        f"/api/agents/resume/chat/{sid}/model-config",
        json={"model": "session-model", "reasoning_effort": "low"},
        headers=auth(token),
    )
    assert patched.status_code == 200, patched.text

    second = await agent_client.post(
        "/api/agents/resume/chat",
        json={"session_id": sid, "message": "再改改"},
        headers=auth(token),
    )
    assert second.status_code == 200, second.text
    assert fake_gateway[-1] == {"model": "session-model", "effort": "low"}


async def test_chat_production_path_applies_session_override(
    agent_client, backend, fake_gateway, token
):
    first = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "第一"}, headers=auth(token)
    )
    sid = first.json()["session_id"]
    patched = await agent_client.patch(
        f"/api/agents/chat/chat/{sid}/model-config",
        json={"model": "session-model", "reasoning_effort": "low"},
        headers=auth(token),
    )
    assert patched.status_code == 200, patched.text

    second = await agent_client.post(
        "/api/agents/chat/chat",
        json={"session_id": sid, "message": "第二"},
        headers=auth(token),
    )
    assert second.status_code == 200, second.text
    assert fake_gateway[-1] == {"model": "session-model", "effort": "low"}
