"""输出安全：PII/密钥脱敏、内容审核流水线、流式脱敏与运行时拦截。"""

from __future__ import annotations

import json

import pytest
from agent_runtime.framework.agent import run
from agent_runtime.framework.config import Settings
from agent_runtime.framework.llm import LLMConfig, LLMResponse
from agent_runtime.framework.models import AgentSpec, ToolBinding
from agent_runtime.framework.tools import ToolContext
from agent_runtime.output_safety import (
    BLOCKED_REPLY,
    REDACTION_CATEGORIES,
    OutputSafetyConfig,
    StreamingRedactor,
    build_streaming_redactor,
    process_output,
    redact_output,
    redact_text,
)

from tests.fakes import FakeGateway

CONFIG = LLMConfig(
    provider="deepseek",
    base_url="https://api.deepseek.com",
    api_key="sk-test",
    model="deepseek-chat",
)


def _ctx(settings: Settings | None = None) -> ToolContext:
    return ToolContext(
        token="tok",
        tool_bridge_url="http://client",
        user_id=1,
        session_id="s1",
        agent_name="test",
        settings=settings,
    )


def _agent(**overrides) -> AgentSpec:
    return AgentSpec(name="test", title="测试", system_prompt="你是测试", **overrides)


def _messages():
    return [
        {"role": "system", "content": "你是测试"},
        {"role": "user", "content": "hi"},
    ]


# ---------------------------------------------------------------------------
# 脱敏
# ---------------------------------------------------------------------------


def test_redaction_categories_cover_api_keys_bearer_ak_and_jwt():
    assert "api_key" in REDACTION_CATEGORIES
    text = (
        "key1 sk-live123456789 key2 ak_abcdef123456 "
        "Authorization: Bearer abcdefghijklmnop "
        "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.signature123"
    )
    result = redact_output(text)
    for secret in (
        "sk-live123456789",
        "ak_abcdef123456",
        "abcdefghijklmnop",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.signature123",
    ):
        assert secret not in result.text
    assert "[REDACTED_API_KEY]" in result.text
    assert "[REDACTED_JWT]" in result.text
    assert result.categories


def test_redaction_password_assignments_and_env():
    text = (
        "password: p@ssw0rd api_key=mysecret123 "
        '{"token": "json-secret-value"} '
        "OPENAI_API_KEY=env-secret-123 密码：abc12345"
    )
    result = redact_output(text)
    for secret in ("p@ssw0rd", "mysecret123", "json-secret-value", "env-secret-123", "abc12345"):
        assert secret not in result.text
    assert "[REDACTED_PASSWORD]" in result.text


def test_redaction_pii_categories():
    text = (
        "邮箱 alice@example.com，手机 13800138000，"
        "备用 +86 138-0013-8000，身份证 11010519491231002X，"
        "卡号 4111 1111 1111 1111。"
    )
    redacted = redact_text(text)
    for secret in (
        "alice@example.com",
        "13800138000",
        "138-0013-8000",
        "11010519491231002X",
        "4111 1111 1111 1111",
    ):
        assert secret not in redacted
    assert "[REDACTED_EMAIL]" in redacted
    assert "[REDACTED_PHONE]" in redacted
    assert "[REDACTED_CN_ID]" in redacted
    assert "[REDACTED_CREDIT_CARD]" in redacted


def test_credit_card_requires_luhn():
    invalid = "卡号 4111 1111 1111 1112 不是有效卡"
    assert redact_text(invalid) == invalid
    valid = "卡号 4111-1111-1111-1111"
    assert "[REDACTED_CREDIT_CARD]" in redact_text(valid)


def test_redaction_leaves_normal_code_dates_and_urls_intact():
    text = (
        "value = 42\n"
        "version 1.2.3 released 2024-01-02\n"
        "详情见 https://example.com/docs/123456789012345678 结束"
    )
    result = redact_output(text)
    assert result.text == text
    assert not result.changed


def test_redaction_categories_are_configurable():
    text = "alice@example.com 13800138000 sk-live123456789"
    only_email = redact_output(text, categories={"email"})
    assert only_email.text == "[REDACTED_EMAIL] 13800138000 sk-live123456789"
    assert only_email.categories == ("email",)
    disabled = redact_output(text, categories=())
    assert disabled.text == text
    assert not disabled.changed


def test_redaction_is_idempotent():
    text = "alice@example.com 13800138000 sk-live123456789 password: p@ssw0rd"
    once = redact_text(text)
    twice = redact_text(once)
    assert once == twice


# ---------------------------------------------------------------------------
# 审核与动作
# ---------------------------------------------------------------------------


async def test_moderation_blocklist_blocks_with_safe_refusal():
    result = await process_output(
        "这里包含违禁词内容",
        OutputSafetyConfig(blocklist_terms=("违禁词",)),
    )
    assert result.blocked is True
    assert result.reply == BLOCKED_REPLY
    assert "违禁词" not in result.reply
    assert result.action == "block"
    assert "blocklist:term" in result.reasons
    assert "blocklist" in result.categories
    assert "违禁词" not in json.dumps(result.metadata, ensure_ascii=False)


async def test_moderation_blocklist_pattern_and_redact_action():
    config = OutputSafetyConfig(
        blocklist_patterns=(r"敏感\s*编号\s*\d+",),
        moderation_action="redact",
    )
    result = await process_output("请勿输出 敏感 编号 12345 到此", config)
    assert result.blocked is False
    assert result.action == "redact"
    assert "敏感 编号 12345" not in result.reply
    assert "[REDACTED_BLOCKED]" in result.reply
    assert "blocklist:pattern" in result.reasons


async def test_moderation_warn_keeps_reply_but_records_metadata():
    result = await process_output(
        "包含违禁词",
        OutputSafetyConfig(blocklist_terms=("违禁词",), moderation_action="warn"),
    )
    assert result.blocked is False
    assert result.reply == "包含违禁词"
    assert result.action == "warn"
    assert result.metadata["blocked"] is False


async def test_secret_detection_redacts_by_default_and_blocks_when_redaction_disabled():
    redacted = await process_output(
        "你的 key 是 sk-live123456789",
        OutputSafetyConfig(),
    )
    assert redacted.blocked is False
    assert "sk-live123456789" not in redacted.reply
    assert "[REDACTED_API_KEY]" in redacted.reply
    assert "secret:api_key" in redacted.reasons
    assert "api_key" in redacted.categories

    blocked = await process_output(
        "你的 key 是 sk-live123456789",
        OutputSafetyConfig(redaction_enabled=False),
    )
    assert blocked.blocked is True
    assert blocked.reply == BLOCKED_REPLY
    assert "sk-live123456789" not in blocked.reply
    assert "secret:api_key" in blocked.reasons


async def test_redaction_runs_even_when_moderation_disabled():
    result = await process_output(
        "联系方式 alice@example.com",
        OutputSafetyConfig(moderation_enabled=False),
    )
    assert result.blocked is False
    assert result.reply == "联系方式 [REDACTED_EMAIL]"
    assert result.action == "redact"
    assert result.metadata["redacted"] is True


async def test_output_safety_master_switch_disables_everything():
    result = await process_output(
        "违禁词 sk-live123456789 alice@example.com",
        OutputSafetyConfig(
            enabled=False,
            blocklist_terms=("违禁词",),
        ),
    )
    assert result.reply == "违禁词 sk-live123456789 alice@example.com"
    assert result.action == "none"
    assert result.metadata == {}


async def test_max_chars_limit_block_and_redact():
    blocked = await process_output(
        "x" * 20,
        OutputSafetyConfig(max_chars=10),
    )
    assert blocked.blocked is True
    assert blocked.reply == BLOCKED_REPLY
    assert "length_limit" in blocked.reasons

    redacted = await process_output(
        "x" * 20,
        OutputSafetyConfig(max_chars=10, moderation_action="redact"),
    )
    assert redacted.blocked is False
    assert redacted.reply.startswith("x" * 10)
    assert "已按长度限制截断" in redacted.reply


class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("bad status")

    def json(self):
        return self._payload


class _FakeClient:
    def __init__(self, response=None, error=None, seen=None):
        self._response = response
        self._error = error
        self.seen = seen if seen is not None else []

    async def post(self, url, json=None, headers=None):
        self.seen.append({"url": url, "json": json, "headers": headers or {}})
        if self._error is not None:
            raise self._error
        return self._response


async def test_external_moderation_flags_output():
    seen = []
    client = _FakeClient(
        _FakeResponse({"flagged": True, "categories": ["violence"], "reason": "bad"}),
        seen=seen,
    )
    result = await process_output(
        "hello",
        OutputSafetyConfig(
            moderation_endpoint="https://moderation.example/check",
            moderation_api_key="mod-key",
        ),
        client=client,
    )
    assert result.blocked is True
    assert result.reply == BLOCKED_REPLY
    assert "external_moderation" in result.reasons
    assert seen[0]["url"] == "https://moderation.example/check"
    assert seen[0]["json"]["text"] == "hello"
    assert seen[0]["headers"]["Authorization"] == "Bearer mod-key"


async def test_external_moderation_failure_open_vs_closed():
    open_client = _FakeClient(error=RuntimeError("timeout"))
    open_result = await process_output(
        "hello",
        OutputSafetyConfig(
            moderation_endpoint="https://moderation.example/check",
            moderation_failure_mode="open",
            blocklist_terms=("不存在",),
        ),
        client=open_client,
    )
    assert open_result.blocked is False
    assert open_result.reply == "hello"
    assert open_result.metadata.get("degraded") is True

    closed_client = _FakeClient(error=RuntimeError("timeout"))
    closed_result = await process_output(
        "hello",
        OutputSafetyConfig(
            moderation_endpoint="https://moderation.example/check",
            moderation_failure_mode="closed",
        ),
        client=closed_client,
    )
    assert closed_result.blocked is True
    assert closed_result.reply == BLOCKED_REPLY
    assert "external_moderation_unavailable" in closed_result.reasons


# ---------------------------------------------------------------------------
# 流式脱敏
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("chunk_size", [1, 2, 3, 5, 7])
def test_streaming_redactor_matches_batch_redaction(chunk_size):
    text = (
        "联系 alice@example.com，电话 13800138000，"
        "key sk-live123456789，卡号 4111 1111 1111 1111，"
        "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.signature123，"
        "密码：p@ss123 结束"
    )
    expected = redact_text(text)
    redactor = StreamingRedactor()
    output = []
    for start in range(0, len(text), chunk_size):
        output.append(redactor.feed(text[start : start + chunk_size]))
    output.append(redactor.flush())
    assert "".join(output) == expected


def test_streaming_redactor_final_flush_emits_trailing_token():
    redactor = StreamingRedactor()
    first = redactor.feed("key sk-live")
    assert "sk-live" not in first
    assert "123456789" not in redactor.feed("123456789")
    tail = redactor.flush()
    assert "sk-live123456789" not in first + tail
    assert "[REDACTED_API_KEY]" in tail


def test_streaming_redactor_literal_blocklist_terms():
    redactor = build_streaming_redactor(
        OutputSafetyConfig(blocklist_terms=("机密内容",), moderation_action="redact")
    )
    assert redactor is not None
    chunks = [redactor.feed(part) for part in ("这是机", "密内", "容，结束")]
    chunks.append(redactor.flush())
    assert "".join(chunks) == "这是[REDACTED_BLOCKED]，结束"


# ---------------------------------------------------------------------------
# 框架运行时集成
# ---------------------------------------------------------------------------


async def test_runtime_redacts_final_reply_and_emits_event():
    gateway = FakeGateway([("联系 alice@example.com，key sk-live123456789", [])])
    result = await run(
        _agent(),
        _messages(),
        gateway,
        CONFIG,
        _ctx(Settings()),
        run_id="out-redact",
    )
    assert "alice@example.com" not in result.reply
    assert "sk-live123456789" not in result.reply
    assert "[REDACTED_EMAIL]" in result.reply
    assert "[REDACTED_API_KEY]" in result.reply
    assert result.stop_reason == "completed"
    assert result.diagnostics["output_safety"]["blocked"] is False
    assert result.diagnostics["output_safety"]["redacted"] is True
    kinds = [event.kind for event in result.events]
    assert "output_redacted" in kinds
    dumped = " ".join(
        json.dumps(event.model_dump(mode="json"), ensure_ascii=False) for event in result.events
    )
    assert "alice@example.com" not in dumped
    assert "sk-live123456789" not in dumped


async def test_runtime_blocklist_replaces_reply_and_keeps_completed():
    settings = Settings(
        output_blocklist_terms=("违禁词",),
        citation_mode="off",
    )
    gateway = FakeGateway([("这是违禁词，不能输出", [])])
    events = []
    result = await run(
        _agent(),
        _messages(),
        gateway,
        CONFIG,
        _ctx(settings),
        event_sink=events.append,
        run_id="out-block",
    )
    assert result.stop_reason == "completed"
    assert result.reply == BLOCKED_REPLY
    assert result.diagnostics["output_safety"]["blocked"] is True
    assert result.diagnostics["output_safety"]["action"] == "block"
    kinds = [event.kind for event in result.events]
    assert "output_blocked" in kinds
    dumped = " ".join(
        json.dumps(event.model_dump(mode="json"), ensure_ascii=False) for event in result.events
    )
    assert "违禁词" not in dumped
    assert "blocklist:term" in dumped


async def test_runtime_streams_redacted_deltas_matching_final_reply():
    gateway = FakeGateway(
        [LLMResponse(content="联系 alice@example.com 或 sk-live123456789", reasoning="ok")]
    )
    chunks = []

    async def sink(text, agent_name):
        chunks.append(text)

    result = await run(
        _agent(),
        _messages(),
        gateway,
        CONFIG,
        _ctx(Settings(citation_mode="off")),
        token_sink=sink,
        run_id="out-stream",
    )
    assert "".join(chunks) == result.reply
    assert "alice@example.com" not in "".join(chunks)
    assert "sk-live123456789" not in result.reply
    assert "[REDACTED_EMAIL]" in result.reply


async def test_runtime_tool_observation_redaction_is_opt_in():
    from agent_runtime.framework.models import Observation, ToolSpec
    from agent_runtime.framework.tools import StaticToolSource

    async def execute(spec, arguments, ctx):
        return Observation(ok=True, text="结果：alice@example.com")

    source = StaticToolSource(
        "test-tool",
        [ToolSpec(name="lookup", description="查询")],
        execute,
    )
    gateway = FakeGateway(
        [
            ("", [{"name": "lookup", "arguments": {}, "id": "c1"}]),
            ("完成", []),
        ]
    )
    agent = _agent(tools=ToolBinding(sources=(source,)))
    settings = Settings(
        output_redact_tool_observations=True,
        citation_mode="off",
    )
    result = await run(agent, _messages(), gateway, CONFIG, _ctx(settings), run_id="out-tool")
    tool_message = gateway.seen[1]["messages"][-1]
    assert "alice@example.com" not in tool_message["content"]
    assert "[REDACTED_EMAIL]" in tool_message["content"]
    tool_result = next(event for event in result.events if event.kind == "tool_result")
    assert "alice@example.com" not in tool_result.text


# ---------------------------------------------------------------------------
# API 集成（对话、历史、事件、流式与审计）
# ---------------------------------------------------------------------------


@pytest.fixture
def agent_gateway():
    return FakeGateway()


async def _register_token(client, username):
    from tests.conftest import login, register

    await register(client, username)
    return (await login(client, username))["access_token"]


def _api_auth(token):
    return {"Authorization": f"Bearer {token}"}


def _parse_sse(body):
    frames = []
    for block in body.split("\n\n"):
        block = block.strip()
        if not block or block.startswith(":"):
            continue
        event = "message"
        data_lines = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].lstrip())
        if data_lines:
            frames.append((event, json.loads("\n".join(data_lines))))
    return frames


_blocklist_counter = {"n": 0}


def _build_agent_app(tmp_path, monkeypatch, live_server, agent_database_url, agent_gateway):
    from agent_runtime.app import create_app as _create_app
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    monkeypatch.setenv("AGENT_APPROVAL_TOKEN_KEY", "test-approval-key-0123456789abcdef")
    monkeypatch.setenv("AGENT_WORKSPACE_ROOT", str(tmp_path / "wsroot"))
    return _create_app(
        llm_gateway=agent_gateway,
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
    )


@pytest.fixture
def agent_app(tmp_path, monkeypatch, live_server, agent_database_url, agent_gateway):
    return _build_agent_app(tmp_path, monkeypatch, live_server, agent_database_url, agent_gateway)


@pytest.fixture
def blocklist_app(tmp_path, monkeypatch, live_server, agent_database_url, agent_gateway):
    monkeypatch.setenv("AGENT_OUTPUT_BLOCKLIST_TERMS", "违禁词")
    return _build_agent_app(tmp_path, monkeypatch, live_server, agent_database_url, agent_gateway)


@pytest.fixture
async def blocklist_client(blocklist_app):
    from asgi_lifespan import LifespanManager

    from tests.asgi_utils import async_client

    async with LifespanManager(blocklist_app):
        async with async_client(blocklist_app) as client:
            yield client


@pytest.fixture
async def api_token(client):
    return await _register_token(client, f"outsafe-{_blocklist_counter['n']}")


async def test_api_chat_redacts_reply_history_and_events(agent_client, agent_gateway, api_token):
    agent_gateway.script.append(("联系 alice@example.com，电话 13800138000", []))
    response = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "联系方式"},
        headers=_api_auth(api_token),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert "alice@example.com" not in body["reply"]
    assert "13800138000" not in body["reply"]
    assert "[REDACTED_EMAIL]" in body["reply"]
    assert "[REDACTED_PHONE]" in body["reply"]
    assert body["output_safety"]["redacted"] is True
    assert body["output_safety"]["blocked"] is False
    sid = body["session_id"]

    messages = await agent_client.get(
        f"/api/agents/chat/chat/{sid}/messages", headers=_api_auth(api_token)
    )
    assistant = messages.json()[-1]
    assert "alice@example.com" not in assistant["content"]
    assert "[REDACTED_EMAIL]" in assistant["content"]

    events = await agent_client.get(
        f"/api/agents/chat/chat/{sid}/events", headers=_api_auth(api_token)
    )
    kinds = [event["kind"] for event in events.json()]
    assert "output_redacted" in kinds
    dumped = json.dumps(events.json(), ensure_ascii=False)
    assert "alice@example.com" not in dumped
    assert "13800138000" not in dumped


async def test_api_stream_redacts_deltas_and_done_payload(agent_client, agent_gateway, api_token):
    agent_gateway.script.append(LLMResponse(content="联系 alice@example.com 结束", reasoning="ok"))
    response = await agent_client.post(
        "/api/agents/chat/chat/stream",
        json={"message": "hi"},
        headers=_api_auth(api_token),
    )
    assert response.status_code == 200, response.text
    events = _parse_sse(response.text)
    deltas = [data["text"] for name, data in events if name == "delta"]
    done = next(data for name, data in events if name == "done")
    assert "alice@example.com" not in "".join(deltas)
    assert "".join(deltas) == done["reply"]
    assert "[REDACTED_EMAIL]" in done["reply"]
    assert done["output_safety"]["redacted"] is True

    history = await agent_client.get(
        f"/api/agents/chat/chat/{done['session_id']}/messages", headers=_api_auth(api_token)
    )
    assert "alice@example.com" not in json.dumps(history.json(), ensure_ascii=False)


async def test_api_chat_blocks_with_refusal_event_and_audit(
    blocklist_client, agent_gateway, api_token, agent_db
):
    from agent_runtime.models import AuditLog
    from sqlalchemy import select

    agent_gateway.script.append(("这里包含违禁词，不应泄露", []))
    response = await blocklist_client.post(
        "/api/agents/chat/chat",
        json={"message": "请回答"},
        headers=_api_auth(api_token),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["reply"] == BLOCKED_REPLY
    assert body["stop_reason"] == "completed"
    assert body["output_safety"]["blocked"] is True
    assert body["output_safety"]["action"] == "block"
    assert "违禁词" not in json.dumps(body, ensure_ascii=False)
    sid = body["session_id"]

    messages = await blocklist_client.get(
        f"/api/agents/chat/chat/{sid}/messages", headers=_api_auth(api_token)
    )
    assert messages.json()[-1]["content"] == BLOCKED_REPLY
    events = await blocklist_client.get(
        f"/api/agents/chat/chat/{sid}/events", headers=_api_auth(api_token)
    )
    kinds = [event["kind"] for event in events.json()]
    assert "output_blocked" in kinds
    assert "违禁词" not in json.dumps(events.json(), ensure_ascii=False)

    logs = (
        await agent_db.scalars(select(AuditLog).where(AuditLog.action == "output.blocked"))
    ).all()
    assert len(logs) == 1
    assert logs[0].resource_id == sid
    detail = json.dumps(logs[0].detail, ensure_ascii=False)
    assert "违禁词" not in detail
    assert "blocklist" in detail
