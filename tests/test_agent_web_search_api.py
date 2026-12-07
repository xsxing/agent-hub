"""会话级联网搜索开关、资源 API 与能力判断测试。"""

import secrets

import pytest
from agent_runtime import app as app_module
from agent_runtime.framework.llm import FakeGateway
from agent_runtime.framework.models import Observation
from agent_runtime.framework.tools import RestMcpProxySource
from asgi_lifespan import LifespanManager

from tests.asgi_utils import async_client
from tests.conftest import bearer, login, register


@pytest.fixture
def agent_gateway():
    return FakeGateway([("你好", [])] * 8)


@pytest.fixture(autouse=True)
def no_rest_tools(monkeypatch):
    async def list_specs(self, ctx):
        return []

    async def execute(self, spec, args, ctx):
        return Observation(ok=True, text="[]", data=[])

    monkeypatch.setattr(RestMcpProxySource, "list_specs", list_specs)
    monkeypatch.setattr(RestMcpProxySource, "execute", execute)


@pytest.fixture
def ws_env(request):
    return dict(
        getattr(
            request,
            "param",
            {
                "AGENT_WEB_SEARCH_PROVIDER": "tavily",
                "AGENT_WEB_SEARCH_TAVILY_API_KEY": "tvly-test",
            },
        )
    )


@pytest.fixture
def web_search_app(monkeypatch, live_server, agent_database_url, agent_gateway, ws_env):
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    monkeypatch.setenv("AGENT_APPROVAL_TOKEN_KEY", "test-approval-key-0123456789abcdef")
    for key, value in ws_env.items():
        monkeypatch.setenv(key, value)
    from agent_runtime.app import create_app as _agent_create_app

    return _agent_create_app(
        llm_gateway=agent_gateway,
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
    )


@pytest.fixture
async def ws_client(web_search_app):
    async with LifespanManager(web_search_app):
        async with async_client(web_search_app) as client:
            yield client


async def _token(client, username):
    await register(client, username)
    tokens = await login(client, username)
    return tokens["access_token"]


def _headers(token):
    return bearer({"access_token": token})


async def _new_chat(ws_client, token, **body):
    payload = {"message": "你好", **body}
    response = await ws_client.post("/api/agents/chat/chat", json=payload, headers=_headers(token))
    assert response.status_code == 200, response.text
    return response.json()["session_id"]


async def test_agents_capabilities_and_session_persistence(ws_client, client):
    token = await _token(client, f"ws-{secrets.token_hex(4)}")

    agents = await ws_client.get("/api/agents", headers=_headers(token))
    assert agents.status_code == 200
    by_name = {item["name"]: item for item in agents.json()}
    assert by_name["chat"]["capabilities"]["web_search"] is True
    assert by_name["resume"]["capabilities"]["web_search"] is True
    assert by_name["general"]["capabilities"]["web_search"] is False
    assert by_name["planning"]["capabilities"]["web_search"] is False

    session_id = await _new_chat(ws_client, token, web_search=True)
    resources = await ws_client.get(
        f"/api/agents/chat/chat/{session_id}/resources", headers=_headers(token)
    )
    assert resources.status_code == 200
    assert resources.json()["web_search"] is True

    patched = await ws_client.patch(
        f"/api/agents/chat/chat/{session_id}/resources",
        json={"web_search": False},
        headers=_headers(token),
    )
    assert patched.status_code == 200
    assert patched.json()["web_search"] is False


async def test_default_web_search_is_false(ws_client, client):
    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    session_id = await _new_chat(ws_client, token)
    resources = await ws_client.get(
        f"/api/agents/chat/chat/{session_id}/resources", headers=_headers(token)
    )
    assert resources.json()["web_search"] is False


async def test_patch_web_search_only_does_not_require_skill_or_kb(ws_client, client):
    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    session_id = await _new_chat(ws_client, token)

    response = await ws_client.patch(
        f"/api/agents/chat/chat/{session_id}/resources",
        json={"web_search": True},
        headers=_headers(token),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["web_search"] is True
    assert body["skill_ids"] == []
    assert body["kb_ids"] == []


async def test_post_chat_rejects_web_search_when_unavailable(ws_client, client, monkeypatch):
    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    monkeypatch.setattr(app_module, "resolve_provider", lambda *a, **k: None)

    response = await ws_client.post(
        "/api/agents/chat/chat",
        json={"message": "你好", "web_search": True},
        headers=_headers(token),
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "web_search_not_supported"


async def test_patch_web_search_rejects_when_unavailable(ws_client, client, monkeypatch):
    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    session_id = await _new_chat(ws_client, token)
    monkeypatch.setattr(app_module, "resolve_provider", lambda *a, **k: None)

    response = await ws_client.patch(
        f"/api/agents/chat/chat/{session_id}/resources",
        json={"web_search": True},
        headers=_headers(token),
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "web_search_not_supported"


async def test_general_agent_rejects_web_search(ws_client, client):
    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    response = await ws_client.post(
        "/api/agents/general/chat", json={"message": "你好"}, headers=_headers(token)
    )
    assert response.status_code == 200, response.text
    session_id = response.json()["session_id"]

    patched = await ws_client.patch(
        f"/api/agents/general/chat/{session_id}/resources",
        json={"web_search": True},
        headers=_headers(token),
    )
    assert patched.status_code == 400
    assert patched.json()["detail"]["code"] == "web_search_not_supported"


@pytest.mark.parametrize(
    "ws_env, backend, expected",
    [
        (
            {"AGENT_WEB_SEARCH_PROVIDER": "auto"},
            {
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com",
                "api_key": "ds-key",
            },
            True,
        ),
        (
            {
                "AGENT_WEB_SEARCH_PROVIDER": "auto",
                "AGENT_WEB_SEARCH_TAVILY_API_KEY": "tvly",
            },
            {
                "provider": "glm",
                "base_url": "https://open.bigmodel.cn/api/paas/v4",
                "api_key": "glm-key",
            },
            True,
        ),
        (
            {"AGENT_WEB_SEARCH_PROVIDER": "auto"},
            {
                "provider": "glm",
                "base_url": "https://open.bigmodel.cn/api/paas/v4",
                "api_key": "glm-key",
            },
            False,
        ),
        (
            {"AGENT_WEB_SEARCH_PROVIDER": "auto"},
            {
                "provider": "custom",
                "base_url": "https://api.deepseek.com/v1",
                "api_key": "ds-key",
            },
            True,
        ),
        (
            {"AGENT_WEB_SEARCH_PROVIDER": "deepseek"},
            {
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com",
                "api_key": "ds-key",
            },
            True,
        ),
        (
            {
                "AGENT_WEB_SEARCH_PROVIDER": "deepseek",
                "AGENT_WEB_SEARCH_DEEPSEEK_API_KEY": "ds-dedicated",
            },
            {
                "provider": "glm",
                "base_url": "https://open.bigmodel.cn/api/paas/v4",
                "api_key": "glm-key",
            },
            True,
        ),
        (
            {
                "AGENT_WEB_SEARCH_PROVIDER": "auto",
                "AGENT_WEB_SEARCH_ENABLED": "false",
                "AGENT_WEB_SEARCH_TAVILY_API_KEY": "tvly",
            },
            {
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com",
                "api_key": "ds-key",
            },
            False,
        ),
    ],
    indirect=["ws_env"],
)
async def test_auto_provider_capabilities(ws_client, client, monkeypatch, backend, expected):
    async def fake_backend(tool_bridge_url, token, timeout=5.0, *, client=None):
        return backend

    monkeypatch.setattr(app_module, "fetch_backend_config", fake_backend)
    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    agents = await ws_client.get("/api/agents", headers=_headers(token))
    assert agents.status_code == 200
    by_name = {item["name"]: item for item in agents.json()}
    assert by_name["chat"]["capabilities"]["web_search"] is expected
    assert by_name["resume"]["capabilities"]["web_search"] is expected


def _tool_names(seen):
    return {item["function"]["name"] for item in (seen.get("tools") or [])}


async def test_run_injects_web_search_tools_and_prompt(ws_client, client, agent_gateway):
    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    await _new_chat(ws_client, token, web_search=True)

    seen = agent_gateway.seen[-1]
    assert {"web_search", "read_url"} <= _tool_names(seen)
    assert "联网搜索" in seen["messages"][0]["content"]
    assert "Tavily" in seen["messages"][0]["content"]


async def test_run_without_switch_does_not_inject(ws_client, client, agent_gateway):
    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    await _new_chat(ws_client, token)

    seen = agent_gateway.seen[-1]
    assert "web_search" not in _tool_names(seen)
    assert "read_url" not in _tool_names(seen)
    assert "联网搜索" not in seen["messages"][0]["content"]


async def test_run_does_not_inject_when_provider_becomes_unavailable(
    ws_client, client, agent_gateway, monkeypatch
):
    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    session_id = await _new_chat(ws_client, token, web_search=True)
    assert {"web_search", "read_url"} <= _tool_names(agent_gateway.seen[-1])

    monkeypatch.setattr(app_module, "resolve_provider", lambda *a, **k: None)
    response = await ws_client.post(
        "/api/agents/chat/chat",
        json={"session_id": session_id, "message": "再问一次"},
        headers=_headers(token),
    )
    assert response.status_code == 200, response.text

    seen = agent_gateway.seen[-1]
    assert "web_search" not in _tool_names(seen)
    assert "联网搜索" not in seen["messages"][0]["content"]


async def test_approval_resume_keeps_web_search_tools(
    ws_client, client, agent_gateway, monkeypatch
):
    from agent_runtime.framework.presets import resume as resume_preset

    monkeypatch.setattr(
        resume_preset,
        "call_mcp_tool",
        lambda name, args, token, url: _saved(name, args),
    )
    agent_gateway.script.clear()
    agent_gateway.add(
        "",
        [
            {
                "name": "save_resume",
                "arguments": {"title": "张三", "content": "简历正文"},
                "id": "call-1",
            }
        ],
    )
    agent_gateway.add("已保存。")

    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    response = await ws_client.post(
        "/api/agents/resume/chat",
        json={"message": "保存简历", "web_search": True},
        headers=_headers(token),
    )
    assert response.status_code == 200, response.text
    pending = response.json()
    assert pending["status"] == "requires_approval"
    assert {"web_search", "read_url"} <= _tool_names(agent_gateway.seen[-1])

    decided = await ws_client.post(
        f"/api/agents/resume/chat/{pending['session_id']}/approvals/{pending['approval']['id']}",
        json={"decision": "approve"},
        headers=_headers(token),
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "completed"
    assert {"web_search", "read_url"} <= _tool_names(agent_gateway.seen[-1])


async def _saved(name, args):
    return True, {"id": 1, "title": args.get("title", "")}


async def test_planning_agent_rejects_web_search(ws_client, client, agent_db):
    from agent_runtime.history import create_session
    from agent_runtime.workspaces.service import ensure_default_workspace_id

    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    me = await client.get("/api/auth/me", headers=_headers(token))
    user_id = me.json()["id"]
    workspace_id = await ensure_default_workspace_id(user_id, agent_db)
    session_id = await create_session(user_id, "planning", workspace_id, session=agent_db)

    response = await ws_client.patch(
        f"/api/agents/planning/chat/{session_id}/resources",
        json={"web_search": True},
        headers=_headers(token),
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "web_search_not_supported"


@pytest.mark.parametrize(
    "ws_env",
    [{"AGENT_WEB_SEARCH_PROVIDER": "auto"}],
    indirect=True,
)
async def test_auto_with_empty_backend_uses_deepseek_env_fallback(ws_client, client, monkeypatch):
    async def empty_backend(tool_bridge_url, token, timeout=5.0, *, client=None):
        return {}

    monkeypatch.setattr(app_module, "fetch_backend_config", empty_backend)
    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    agents = await ws_client.get("/api/agents", headers=_headers(token))
    by_name = {item["name"]: item for item in agents.json()}
    assert by_name["chat"]["capabilities"]["web_search"] is True
    assert by_name["resume"]["capabilities"]["web_search"] is True


@pytest.mark.parametrize(
    "ws_env",
    [
        {
            "AGENT_WEB_SEARCH_PROVIDER": "auto",
            "AGENT_WEB_SEARCH_TAVILY_API_KEY": "tvly-test",
        }
    ],
    indirect=True,
)
async def test_session_provider_override_persists_and_injects_tavily(
    ws_client, client, agent_gateway
):
    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    session_id = await _new_chat(
        ws_client,
        token,
        web_search=True,
        web_search_provider="tavily",
    )
    resources = await ws_client.get(
        f"/api/agents/chat/chat/{session_id}/resources", headers=_headers(token)
    )
    assert resources.status_code == 200
    assert resources.json()["web_search_provider"] == "tavily"
    assert "Tavily" in agent_gateway.seen[-1]["messages"][0]["content"]


@pytest.mark.parametrize(
    "ws_env",
    [
        {
            "AGENT_WEB_SEARCH_PROVIDER": "auto",
            "AGENT_WEB_SEARCH_TAVILY_API_KEY": "tvly-test",
        }
    ],
    indirect=True,
)
async def test_patch_web_search_provider_and_clear(ws_client, client):
    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    session_id = await _new_chat(ws_client, token, web_search=True)

    patched = await ws_client.patch(
        f"/api/agents/chat/chat/{session_id}/resources",
        json={"web_search_provider": "tavily"},
        headers=_headers(token),
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["web_search_provider"] == "tavily"

    cleared = await ws_client.patch(
        f"/api/agents/chat/chat/{session_id}/resources",
        json={"web_search_provider": None},
        headers=_headers(token),
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["web_search_provider"] is None


async def test_invalid_web_search_provider_is_rejected(ws_client, client):
    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    response = await ws_client.post(
        "/api/agents/chat/chat",
        json={
            "message": "你好",
            "web_search": True,
            "web_search_provider": "bing",
        },
        headers=_headers(token),
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_request"


@pytest.mark.parametrize(
    "ws_env",
    [{"AGENT_WEB_SEARCH_PROVIDER": "auto"}],
    indirect=True,
)
async def test_unavailable_web_search_provider_is_rejected(ws_client, client):
    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    response = await ws_client.post(
        "/api/agents/chat/chat",
        json={
            "message": "你好",
            "web_search": True,
            "web_search_provider": "tavily",
        },
        headers=_headers(token),
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "web_search_not_supported"


@pytest.mark.parametrize(
    "ws_env",
    [
        {
            "AGENT_WEB_SEARCH_PROVIDER": "auto",
            "AGENT_WEB_SEARCH_TAVILY_API_KEY": "tvly-test",
        }
    ],
    indirect=True,
)
async def test_capabilities_expose_providers(ws_client, client, monkeypatch):
    async def fake_backend(tool_bridge_url, token, timeout=5.0, *, client=None):
        return {
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com",
            "api_key": "fake",
        }

    monkeypatch.setattr(app_module, "fetch_backend_config", fake_backend)
    token = await _token(client, f"ws-{secrets.token_hex(4)}")
    agents = await ws_client.get("/api/agents", headers=_headers(token))
    by_name = {item["name"]: item for item in agents.json()}
    capabilities = by_name["chat"]["capabilities"]
    assert capabilities["web_search_providers"] == ["deepseek", "tavily"]
    assert capabilities["web_search_default_provider"] == "deepseek"
    assert by_name["general"]["capabilities"]["web_search_providers"] == []
