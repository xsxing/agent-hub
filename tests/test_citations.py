"""引用强制校验：来源提取、marker/URL 匹配、warn/strict 重试与持久化。"""

from __future__ import annotations

import json

import pytest
from agent_runtime.citations import (
    CITATIONS_MISSING_WARNING,
    CitationSource,
    check_citations,
    citation_correction_instruction,
    extract_citation_sources,
)
from agent_runtime.framework.agent import run
from agent_runtime.framework.config import Settings
from agent_runtime.framework.llm import LLMConfig
from agent_runtime.framework.models import AgentSpec, Observation, ToolBinding, ToolSpec
from agent_runtime.framework.tools import StaticToolSource, ToolContext
from agent_runtime.models import AgentRun
from sqlalchemy import select

from tests.conftest import login, register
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


def _messages():
    return [
        {"role": "system", "content": "你是测试"},
        {"role": "user", "content": "查退款政策"},
    ]


def _knowledge_source():
    async def execute(spec, arguments, ctx):
        return Observation(
            ok=True,
            text="[1] 《refund.md》§退款政策（片段 1，相关度 0.90）\n7 天无理由退款。",
            meta={
                "chunks": [
                    {
                        "filename": "refund.md",
                        "seq": 1,
                        "heading_path": "退款政策",
                        "content": "7 天无理由退款。",
                    }
                ]
            },
        )

    return StaticToolSource(
        "knowledge",
        [ToolSpec(name="search_knowledge", description="检索知识库", source="knowledge")],
        execute,
    )


def _web_source():
    async def execute(spec, arguments, ctx):
        return Observation(
            ok=True,
            text="[1] 官方文档\n    URL: https://docs.example.com/refund\n    退款说明",
            meta={
                "provider": "tavily",
                "results": [
                    {
                        "title": "官方文档",
                        "url": "https://docs.example.com/refund",
                        "date": None,
                        "site": None,
                        "score": 0.9,
                        "authority": None,
                    }
                ],
            },
        )

    return StaticToolSource(
        "web_search",
        [ToolSpec(name="web_search", description="联网搜索", source="web_search")],
        execute,
    )


def _agent(**overrides) -> AgentSpec:
    return AgentSpec(name="test", title="测试", system_prompt="你是测试", **overrides)


# ---------------------------------------------------------------------------
# 来源提取与检查
# ---------------------------------------------------------------------------


def test_extract_citation_sources_from_tool_observations():
    knowledge = Observation(
        ok=True,
        text="…",
        meta={"chunks": [{"filename": "refund.md", "heading_path": "退款政策"}]},
    )
    sources = extract_citation_sources("search_knowledge", knowledge)
    assert len(sources) == 1
    assert sources[0].tool == "search_knowledge"
    assert sources[0].index == 1
    assert sources[0].filename == "refund.md"
    assert "refund.md" in sources[0].label

    web = Observation(
        ok=True,
        text="…",
        meta={"results": [{"title": "官方文档", "url": "https://docs.example.com/refund"}]},
    )
    web_sources = extract_citation_sources("web_search", web)
    assert len(web_sources) == 1
    assert web_sources[0].url == "https://docs.example.com/refund"
    assert web_sources[0].tool == "web_search"


def test_check_citations_not_required_is_ok():
    sources = [
        CitationSource(
            tool="search_knowledge", index=1, label="[1] refund.md", filename="refund.md"
        )
    ]
    result = check_citations("随便回答", sources, required=False)
    assert result.required is False
    assert result.ok is True
    assert result.missing == []
    assert result.cited == []


def test_check_citations_knowledge_number_markers_and_chinese_brackets():
    sources = [
        CitationSource(
            tool="search_knowledge", index=1, label="[1] refund.md", filename="refund.md"
        ),
        CitationSource(
            tool="search_knowledge", index=2, label="[2] policy.md", filename="policy.md"
        ),
    ]
    present = check_citations("根据退款政策 [1]，可以退款。", sources, required=True)
    assert present.ok is True
    assert present.cited == ["[1] refund.md"]
    assert present.missing == []

    multi = check_citations("见【1】和[2]", sources, required=True)
    assert multi.ok is True
    assert len(multi.cited) == 2

    filename = check_citations("见《refund.md》说明", sources, required=True)
    assert filename.ok is True

    missing = check_citations("可以退款，没有编号。", sources, required=True)
    assert missing.ok is False
    assert missing.missing
    assert missing.cited == []

    invalid = check_citations("参见 [9]", sources, required=True)
    assert invalid.ok is False


def test_check_citations_web_requires_returned_url():
    sources = [
        CitationSource(
            tool="web_search",
            index=1,
            label="https://docs.example.com/refund",
            title="官方文档",
            url="https://docs.example.com/refund",
        )
    ]
    present = check_citations(
        "详见 [官方文档](https://docs.example.com/refund)。", sources, required=True
    )
    assert present.ok is True
    assert present.cited == ["https://docs.example.com/refund"]

    missing = check_citations(
        "详见 [编造文档](https://fake.example.com/x)。", sources, required=True
    )
    assert missing.ok is False


def test_check_citations_required_without_sources_fails():
    result = check_citations("答案", [], required=True)
    assert result.ok is False
    assert result.missing


def test_citation_correction_instruction_lists_conventions():
    sources = [
        CitationSource(
            tool="search_knowledge", index=1, label="[1] refund.md", filename="refund.md"
        ),
        CitationSource(
            tool="web_search",
            index=1,
            label="https://docs.example.com/refund",
            title="官方文档",
            url="https://docs.example.com/refund",
        ),
    ]
    instruction = citation_correction_instruction(sources)
    assert "引用" in instruction
    assert "[1]" in instruction
    assert "https://docs.example.com/refund" in instruction


# ---------------------------------------------------------------------------
# 运行时集成
# ---------------------------------------------------------------------------


async def test_runtime_citations_warn_mode_records_metadata_and_event():
    gateway = FakeGateway(
        [
            ("", [{"name": "search_knowledge", "arguments": {"query": "退款"}, "id": "c1"}]),
            ("可以退款。", []),
        ]
    )
    agent = _agent(tools=ToolBinding(sources=(_knowledge_source(),)))
    settings = Settings(citation_mode="warn")
    result = await run(agent, _messages(), gateway, CONFIG, _ctx(settings), run_id="cit-warn")

    assert result.reply == "可以退款。"
    assert result.stop_reason == "completed"
    assert result.diagnostics["citations"]["required"] is True
    assert result.diagnostics["citations"]["ok"] is False
    assert result.diagnostics["citations"]["missing"]
    kinds = [event.kind for event in result.events]
    assert "citations_missing" in kinds
    assert len([event for event in result.events if event.kind == "assistant_message"]) == 2


async def test_runtime_citations_present_passes_without_missing_event():
    gateway = FakeGateway(
        [
            ("", [{"name": "search_knowledge", "arguments": {"query": "退款"}, "id": "c1"}]),
            ("根据退款政策 [1]，7 天内可退款。", []),
        ]
    )
    agent = _agent(tools=ToolBinding(sources=(_knowledge_source(),)))
    result = await run(
        agent,
        _messages(),
        gateway,
        CONFIG,
        _ctx(Settings(citation_mode="warn")),
        run_id="cit-ok",
    )
    assert result.reply == "根据退款政策 [1]，7 天内可退款。"
    assert result.diagnostics["citations"]["ok"] is True
    assert result.diagnostics["citations"]["required"] is True
    assert "citations_missing" not in [event.kind for event in result.events]


async def test_runtime_citations_web_search_requires_url():
    gateway = FakeGateway(
        [
            ("", [{"name": "web_search", "arguments": {"query": "退款"}, "id": "c1"}]),
            ("详见 [官方文档](https://docs.example.com/refund)。", []),
        ]
    )
    agent = _agent(tools=ToolBinding(sources=(_web_source(),)))
    result = await run(
        agent,
        _messages(),
        gateway,
        CONFIG,
        _ctx(Settings(citation_mode="warn")),
        run_id="cit-web",
    )
    assert result.diagnostics["citations"]["ok"] is True
    assert result.diagnostics["citations"]["sources"]


async def test_runtime_citations_strict_retries_once_then_succeeds():
    gateway = FakeGateway(
        [
            ("", [{"name": "search_knowledge", "arguments": {"query": "退款"}, "id": "c1"}]),
            ("可以退款。", []),
            ("根据退款政策 [1]，可以退款。", []),
        ]
    )
    agent = _agent(tools=ToolBinding(sources=(_knowledge_source(),)))
    result = await run(
        agent,
        _messages(),
        gateway,
        CONFIG,
        _ctx(Settings(citation_mode="strict")),
        run_id="cit-retry",
    )
    assert result.reply == "根据退款政策 [1]，可以退款。"
    assert result.stop_reason == "completed"
    assert result.metrics.llm_calls == 3
    assert len(gateway.seen) == 3
    correction = gateway.seen[2]["messages"][-1]
    assert correction["role"] == "user"
    assert "引用" in correction["content"]
    assert result.diagnostics["citations"]["ok"] is True
    assert result.diagnostics["citations"].get("retried") is True
    assert "citations_missing" not in [event.kind for event in result.events]


async def test_runtime_citations_strict_retry_exhausted_appends_warning():
    gateway = FakeGateway(
        [
            ("", [{"name": "search_knowledge", "arguments": {"query": "退款"}, "id": "c1"}]),
            ("第一次没有引用。", []),
            ("第二次仍然没有引用。", []),
        ]
    )
    agent = _agent(tools=ToolBinding(sources=(_knowledge_source(),)))
    result = await run(
        agent,
        _messages(),
        gateway,
        CONFIG,
        _ctx(Settings(citation_mode="strict", citation_retries=1)),
        run_id="cit-fail",
    )
    assert "第二次仍然没有引用。" in result.reply
    assert result.reply.endswith(CITATIONS_MISSING_WARNING)
    assert result.diagnostics["citations"]["ok"] is False
    assert result.metrics.llm_calls == 3
    kinds = [event.kind for event in result.events]
    assert "citations_missing" in kinds
    missing_event = next(event for event in result.events if event.kind == "citations_missing")
    assert missing_event.required is True
    assert missing_event.ok is False
    assert missing_event.retried is True


async def test_runtime_citations_not_required_by_default_without_tools():
    gateway = FakeGateway([("普通回答", [])])
    result = await run(
        _agent(),
        _messages(),
        gateway,
        CONFIG,
        _ctx(Settings(citation_mode="warn")),
        run_id="cit-none",
    )
    assert result.reply == "普通回答"
    assert "citations" not in result.diagnostics
    assert "citations_missing" not in [event.kind for event in result.events]


async def test_runtime_require_citations_without_sources_warns():
    gateway = FakeGateway([("普通回答", [])])
    agent = _agent(require_citations=True)
    result = await run(
        agent,
        _messages(),
        gateway,
        CONFIG,
        _ctx(Settings(citation_mode="warn")),
        run_id="cit-forced",
    )
    assert result.reply == "普通回答"
    assert result.diagnostics["citations"]["required"] is True
    assert result.diagnostics["citations"]["ok"] is False
    assert "citations_missing" in [event.kind for event in result.events]


async def test_runtime_citations_off_mode_skips_check():
    gateway = FakeGateway(
        [
            ("", [{"name": "search_knowledge", "arguments": {"query": "退款"}, "id": "c1"}]),
            ("没有引用", []),
        ]
    )
    agent = _agent(tools=ToolBinding(sources=(_knowledge_source(),)))
    result = await run(
        agent,
        _messages(),
        gateway,
        CONFIG,
        _ctx(Settings(citation_mode="off")),
        run_id="cit-off",
    )
    assert result.reply == "没有引用"
    assert "citations" not in result.diagnostics
    assert "citations_missing" not in [event.kind for event in result.events]


# ---------------------------------------------------------------------------
# API payload 与持久化
# ---------------------------------------------------------------------------


@pytest.fixture
def agent_gateway():
    return FakeGateway()


@pytest.fixture
async def token(client):
    await register(client, "citationuser")
    return (await login(client, "citationuser"))["access_token"]


def auth(token):
    return {"Authorization": f"Bearer {token}"}


async def test_api_require_citations_returns_metadata_and_persists_event(
    agent_client, agent_gateway, token, agent_db
):
    agent_gateway.script.append(("没有引用的答案", []))
    response = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "你好", "require_citations": True},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["reply"] == "没有引用的答案"
    assert body["citations"]["required"] is True
    assert body["citations"]["ok"] is False
    assert body["citations"]["missing"]

    events = await agent_client.get(
        f"/api/agents/chat/chat/{body['session_id']}/events", headers=auth(token)
    )
    kinds = [event["kind"] for event in events.json()]
    assert "citations_missing" in kinds

    messages = await agent_client.get(
        f"/api/agents/chat/chat/{body['session_id']}/messages", headers=auth(token)
    )
    assert messages.json()[-1]["content"] == "没有引用的答案"

    run = (
        await agent_db.scalars(
            select(AgentRun)
            .where(AgentRun.session_id == body["session_id"])
            .order_by(AgentRun.started_at.desc())
        )
    ).first()
    assert run is not None
    payload = json.dumps(run.metrics or {}, ensure_ascii=False)
    assert "citations" in payload
    assert "required" in payload
