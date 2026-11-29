"""生产配置路径回归：不注入 fake deepseek，走 create_app 内部的 _deepseek_with_config。

缺陷背景：该路径曾引用未定义的 `resolve` / `DeepseekClient`——所有聊天用例都
注入 fake deepseek 绕过了它，真实聊天直接 500。这里 monkeypatch 外部 I/O
（Tool Bridge配置转发、OpenAI 客户端构造），只验证接线与合并逻辑。
"""

import pytest

from tests.conftest import login, register


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def token(client):
    register(client, "cfguser")
    return login(client, "cfguser")["access_token"]


@pytest.fixture
def backend(monkeypatch):
    """替换Tool Bridge转发，返回固定的全局配置。"""
    import agent_runtime.config_forward_proxy as config_forward_proxy

    calls = {"fetch": 0}

    def fake_fetch(url, token, timeout=5.0):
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
def fake_client(monkeypatch):
    """替换 build_client，记录真正的 chat 参数（不联网）。"""
    import agent_runtime.model_config as model_config

    calls = []

    class FakeClient:
        def __init__(self, config):
            self.config = config

        def chat(self, messages, tools=None, temperature=0.3, model=None, reasoning_effort=None):
            calls.append({"model": model, "effort": reasoning_effort})
            return "生产路径回复", []

    monkeypatch.setattr(model_config, "build_client", lambda config: FakeClient(config))
    return calls


def test_chat_uses_production_config_path(agent_client, backend, fake_client, token):
    response = agent_client.post("/api/chat", json={"message": "你好"}, headers=auth(token))

    assert response.status_code == 200, response.data
    assert response.get_json()["reply"] == "生产路径回复"
    assert backend["fetch"] == 1
    assert fake_client == [{"model": "global-model", "effort": "high"}]


def test_build_client_returns_client_with_callable_chat(monkeypatch):
    """build_client 必须返回带 chat() 的客户端。

    裸 openai.OpenAI 的 .chat 是资源对象（.chat.completions.create），不可调用；
    生产路径直接 client.chat(...) 会 TypeError。用 fake OpenAI 验证行为而不联网。
    """
    import agent_runtime.deepseek as deepseek_module
    from agent_runtime.model_config import EffectiveConfig, build_client

    recorded = {}

    class FakeCompletions:
        def create(self, **kwargs):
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

    monkeypatch.setattr(deepseek_module.openai, "OpenAI", FakeOpenAI)

    client = build_client(EffectiveConfig("http://mock", "k", "mock-model", "low"))
    content, tool_calls = client.chat(
        [{"role": "user", "content": "hi"}], model="mock-model", reasoning_effort="low"
    )

    assert content == "ok"
    assert tool_calls == []
    assert recorded["model"] == "mock-model"
    assert recorded["reasoning_effort"] == "low"


def test_no_config_returns_502(agent_client, backend, token, monkeypatch):
    """无库配置且无环境变量：生产路径返回 502 llm_unavailable（不是 500）。"""
    import agent_runtime.config_forward_proxy as config_forward_proxy

    monkeypatch.setattr(
        config_forward_proxy,
        "fetch_backend_config",
        lambda *a, **k: {
            "base_url": "",
            "api_key": "",
            "model": "",
            "reasoning_effort": None,
            "source": "env",
        },
    )
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    response = agent_client.post("/api/chat", json={"message": "你好"}, headers=auth(token))

    assert response.status_code == 502, response.data
    assert response.get_json()["error"] == "llm_unavailable"


def test_resume_production_path_applies_session_override(agent_client, backend, fake_client, token):
    first = agent_client.post("/api/resume/chat", json={"message": "写简历"}, headers=auth(token))
    assert first.status_code == 200, first.data
    sid = first.get_json()["session_id"]
    patched = agent_client.patch(
        f"/api/resume/chat/{sid}/model-config",
        json={"model": "session-model", "reasoning_effort": "low"},
        headers=auth(token),
    )
    assert patched.status_code == 200, patched.data

    second = agent_client.post(
        "/api/resume/chat", json={"session_id": sid, "message": "再改改"}, headers=auth(token)
    )

    assert second.status_code == 200, second.data
    assert fake_client[-1] == {"model": "session-model", "effort": "low"}


def test_chat_production_path_applies_session_override(agent_client, backend, fake_client, token):
    first = agent_client.post("/api/chat", json={"message": "第一"}, headers=auth(token))
    sid = first.get_json()["session_id"]
    patched = agent_client.patch(
        f"/api/chat/{sid}/model-config",
        json={"model": "session-model", "reasoning_effort": "low"},
        headers=auth(token),
    )
    assert patched.status_code == 200, patched.data

    second = agent_client.post(
        "/api/chat", json={"session_id": sid, "message": "第二"}, headers=auth(token)
    )

    assert second.status_code == 200, second.data
    assert fake_client[-1] == {"model": "session-model", "effort": "low"}
