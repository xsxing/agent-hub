"""知识库运行时：会话绑定、prompt、search_knowledge 工具与引用。"""

from __future__ import annotations

import io
from dataclasses import replace

import pytest
from agent_runtime.framework.config import Settings
from agent_runtime.framework.models import Observation
from agent_runtime.framework.tools import RestMcpProxySource
from agent_runtime.knowledge.embeddings import FakeEmbeddingProvider

from tests.conftest import login, register
from tests.test_knowledge_parsers import pdf_bytes, xlsx_bytes

DOC = """# 退款政策

退款条件：商品完好且七天内可申请无理由退款。

## 其他

这段内容和退款无关。
"""


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _vector(text: str) -> list[float]:
    vector = [0.0] * 1024
    vector[0 if ("退款" in text or "REFUND" in text) else 1] = 1.0
    return vector


@pytest.fixture
def agent_deepseek():
    seen: list[dict] = []
    script: list[tuple[str, list]] = []

    def fake(messages, tools=None, temperature=0.3, session_override=None):
        seen.append(
            {
                "messages": [dict(message) for message in messages],
                "tools": tools,
            }
        )
        return script.pop(0)

    fake.seen = seen
    fake.script = script
    return fake


@pytest.fixture(autouse=True)
def no_rest_tools(monkeypatch):
    monkeypatch.setattr(RestMcpProxySource, "list_specs", lambda self, ctx: [])
    monkeypatch.setattr(
        RestMcpProxySource,
        "execute",
        lambda self, spec, args, ctx: Observation(ok=True, text="[]", data=[]),
    )


@pytest.fixture
def keyword_embedding(agent_app):
    provider = FakeEmbeddingProvider(fn=_vector)
    agent_app.config["EMBEDDING_PROVIDER"] = provider
    return provider


@pytest.fixture
def admin_token(client):
    register(client, "kbruntimeadmin")
    return login(client, "kbruntimeadmin")["access_token"]


@pytest.fixture
def token(client, admin_token):
    register(client, "kbruntimeuser")
    return login(client, "kbruntimeuser")["access_token"]


@pytest.fixture
def token_b(client, admin_token, token):
    register(client, "kbruntimeother")
    return login(client, "kbruntimeother")["access_token"]


def create_kb(agent_client, token: str, name: str = "退款政策"):
    response = agent_client.post(
        "/api/knowledge/bases",
        json={"name": name, "description": "退款制度与特殊商品"},
        headers=auth(token),
    )
    assert response.status_code == 201, response.data
    return response.get_json()


def upload(
    agent_client,
    token: str,
    kb_id: str,
    content: str | bytes = DOC,
    filename: str = "refund.md",
):
    payload = content.encode() if isinstance(content, str) else content
    response = agent_client.post(
        f"/api/knowledge/bases/{kb_id}/documents",
        data={"file": (io.BytesIO(payload), filename)},
        headers=auth(token),
        content_type="multipart/form-data",
    )
    assert response.status_code == 201, response.data
    return response.get_json()


def _tool_names(tools) -> set[str]:
    return {item["function"]["name"] for item in (tools or [])}


def test_chat_injects_knowledge_prompt_and_tool(
    agent_client, agent_deepseek, keyword_embedding, token
):
    kb = create_kb(agent_client, token)
    upload(agent_client, token, kb["id"])
    agent_deepseek.script.append(("好的", []))
    response = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "退款政策是什么？", "kb_ids": [kb["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.data
    session_id = response.get_json()["session_id"]

    system_prompt = agent_deepseek.seen[0]["messages"][0]["content"]
    assert "可检索知识库" in system_prompt
    assert "退款政策" in system_prompt
    assert "search_knowledge" in _tool_names(agent_deepseek.seen[0]["tools"])

    resources = agent_client.get(
        f"/api/agents/general/chat/{session_id}/resources", headers=auth(token)
    ).get_json()
    assert resources["kb_ids"] == [kb["id"]]
    assert resources["knowledge_bases"][0]["name"] == "退款政策"


def test_search_tool_returns_citations(agent_client, agent_deepseek, keyword_embedding, token):
    kb = create_kb(agent_client, token)
    upload(agent_client, token, kb["id"])
    agent_deepseek.script.append(
        (
            "",
            [
                {
                    "name": "search_knowledge",
                    "arguments": {"query": "退款"},
                    "id": "call-1",
                }
            ],
        )
    )
    agent_deepseek.script.append(("已检索", []))
    response = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "查退款政策", "kb_ids": [kb["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.data
    assert response.get_json()["reply"] == "已检索"

    tool_messages = [
        message for message in agent_deepseek.seen[1]["messages"] if message.get("role") == "tool"
    ]
    assert tool_messages
    assert "[1]" in tool_messages[-1]["content"]
    assert "退款" in tool_messages[-1]["content"]

    events = agent_client.get(
        f"/api/agents/general/chat/{response.get_json()['session_id']}/events",
        headers=auth(token),
    ).get_json()
    tool_result = next(event for event in events if event["kind"] == "tool_result")
    assert tool_result["meta"]["chunks"]
    assert tool_result["meta"]["chunks"][0]["filename"] == "refund.md"


def test_chat_rejects_knowledge_for_unsupported_agent(agent_client, token):
    kb = create_kb(agent_client, token)
    response = agent_client.post(
        "/api/agents/planner/chat",
        json={"message": "你好", "kb_ids": [kb["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "knowledge_not_supported"


def test_cross_user_binding_is_rejected(agent_client, token, token_b):
    kb = create_kb(agent_client, token)
    response = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "你好", "kb_ids": [kb["id"]]},
        headers=auth(token_b),
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "knowledge_not_available"


def test_resources_patch_and_clear(agent_client, agent_deepseek, keyword_embedding, token):
    kb = create_kb(agent_client, token)
    upload(agent_client, token, kb["id"])
    agent_deepseek.script.append(("创建", []))
    session_id = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "你好"},
        headers=auth(token),
    ).get_json()["session_id"]

    patched = agent_client.patch(
        f"/api/agents/general/chat/{session_id}/resources",
        json={"kb_ids": [kb["id"]]},
        headers=auth(token),
    )
    assert patched.status_code == 200
    assert patched.get_json()["kb_ids"] == [kb["id"]]

    agent_deepseek.script.append(("已绑定", []))
    agent_client.post(
        "/api/agents/general/chat",
        json={"message": "继续", "session_id": session_id},
        headers=auth(token),
    )
    assert "可检索知识库" in agent_deepseek.seen[-1]["messages"][0]["content"]

    cleared = agent_client.patch(
        f"/api/agents/general/chat/{session_id}/resources",
        json={"kb_ids": []},
        headers=auth(token),
    )
    assert cleared.status_code == 200
    assert cleared.get_json()["kb_ids"] == []

    agent_deepseek.script.append(("已清空", []))
    agent_client.post(
        "/api/agents/general/chat",
        json={"message": "继续", "session_id": session_id},
        headers=auth(token),
    )
    assert "可检索知识库" not in agent_deepseek.seen[-1]["messages"][0]["content"]


def test_search_tool_without_embedding(
    agent_client, agent_app, agent_deepseek, keyword_embedding, token
):
    kb = create_kb(agent_client, token)
    upload(agent_client, token, kb["id"])
    agent_app.config["EMBEDDING_PROVIDER"] = None
    agent_app.config["AGENT_SETTINGS"] = replace(Settings(), embedding_base_url="")
    agent_deepseek.script.append(
        (
            "",
            [
                {
                    "name": "search_knowledge",
                    "arguments": {"query": "退款"},
                    "id": "call-1",
                }
            ],
        )
    )
    agent_deepseek.script.append(("检索失败但继续", []))
    response = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "查退款", "kb_ids": [kb["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.data
    tool_messages = [
        message for message in agent_deepseek.seen[1]["messages"] if message.get("role") == "tool"
    ]
    assert "未配置" in tool_messages[-1]["content"]


def test_pdf_and_excel_citations(agent_client, agent_deepseek, keyword_embedding, token):
    pdf_kb = create_kb(agent_client, token, name="PDF 政策")
    upload(
        agent_client,
        token,
        pdf_kb["id"],
        content=pdf_bytes("REFUND POLICY 15 DAYS", pages=1),
        filename="policy.pdf",
    )
    agent_deepseek.script.append(
        (
            "",
            [
                {
                    "name": "search_knowledge",
                    "arguments": {"query": "REFUND"},
                    "id": "call-pdf",
                }
            ],
        )
    )
    agent_deepseek.script.append(("PDF 已检索", []))
    response = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "查 PDF", "kb_ids": [pdf_kb["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.data
    tool_messages = [
        message for message in agent_deepseek.seen[-1]["messages"] if message.get("role") == "tool"
    ]
    assert "第 1 页" in tool_messages[-1]["content"]
    assert "REFUND POLICY" in tool_messages[-1]["content"]

    excel_kb = create_kb(agent_client, token, name="Excel 规则")
    upload(
        agent_client,
        token,
        excel_kb["id"],
        content=xlsx_bytes({"退款规则": [["退款类型", "天数"], ["退款", "15"]]}),
        filename="rules.xlsx",
    )
    agent_deepseek.script.append(
        (
            "",
            [
                {
                    "name": "search_knowledge",
                    "arguments": {"query": "退款"},
                    "id": "call-xlsx",
                }
            ],
        )
    )
    agent_deepseek.script.append(("Excel 已检索", []))
    response = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "查 Excel", "kb_ids": [excel_kb["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.data
    tool_messages = [
        message for message in agent_deepseek.seen[-1]["messages"] if message.get("role") == "tool"
    ]
    assert "Sheet: 退款规则" in tool_messages[-1]["content"]


# —— chat / resume 会话绑定知识库 ——

CONVERSATIONAL_ENDPOINTS = [
    pytest.param("chat", "/api/chat", id="chat"),
    pytest.param("resume", "/api/resume/chat", id="resume"),
]


def _resources(agent_client, token: str, agent_name: str, session_id: str) -> dict:
    response = agent_client.get(
        f"/api/agents/{agent_name}/chat/{session_id}/resources", headers=auth(token)
    )
    assert response.status_code == 200, response.data
    return response.get_json()


@pytest.mark.parametrize("agent_name,endpoint", CONVERSATIONAL_ENDPOINTS)
def test_conversational_agent_injects_knowledge_prompt_and_tool(
    agent_client, agent_deepseek, keyword_embedding, token, agent_name, endpoint
):
    kb = create_kb(agent_client, token)
    upload(agent_client, token, kb["id"])
    agent_deepseek.script.append(("好的", []))
    response = agent_client.post(
        endpoint,
        json={"message": "退款政策是什么？", "kb_ids": [kb["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.data
    session_id = response.get_json()["session_id"]

    system_prompt = agent_deepseek.seen[0]["messages"][0]["content"]
    assert "可检索知识库" in system_prompt
    assert "退款政策" in system_prompt
    assert "search_knowledge" in _tool_names(agent_deepseek.seen[0]["tools"])

    resources = _resources(agent_client, token, agent_name, session_id)
    assert resources["kb_ids"] == [kb["id"]]
    assert resources["knowledge_bases"][0]["name"] == "退款政策"


@pytest.mark.parametrize("agent_name,endpoint", CONVERSATIONAL_ENDPOINTS)
def test_conversational_agent_without_knowledge_has_no_injection(
    agent_client, agent_deepseek, keyword_embedding, token, agent_name, endpoint
):
    agent_deepseek.script.append(("你好", []))
    response = agent_client.post(endpoint, json={"message": "你好"}, headers=auth(token))
    assert response.status_code == 200, response.data
    session_id = response.get_json()["session_id"]

    system_prompt = agent_deepseek.seen[0]["messages"][0]["content"]
    assert "可检索知识库" not in system_prompt
    assert "search_knowledge" not in _tool_names(agent_deepseek.seen[0]["tools"])
    assert _resources(agent_client, token, agent_name, session_id)["kb_ids"] == []


@pytest.mark.parametrize("agent_name,endpoint", CONVERSATIONAL_ENDPOINTS)
def test_conversational_cross_user_knowledge_is_rejected(
    agent_client, token, token_b, agent_name, endpoint
):
    kb = create_kb(agent_client, token)
    response = agent_client.post(
        endpoint,
        json={"message": "你好", "kb_ids": [kb["id"]]},
        headers=auth(token_b),
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "knowledge_not_available"


@pytest.mark.parametrize("agent_name,endpoint", CONVERSATIONAL_ENDPOINTS)
def test_conversational_resources_patch_and_clear_knowledge(
    agent_client, agent_deepseek, keyword_embedding, token, agent_name, endpoint
):
    kb = create_kb(agent_client, token)
    upload(agent_client, token, kb["id"])
    agent_deepseek.script.append(("创建", []))
    session_id = agent_client.post(
        endpoint, json={"message": "你好"}, headers=auth(token)
    ).get_json()["session_id"]

    assert _resources(agent_client, token, agent_name, session_id)["kb_ids"] == []

    patched = agent_client.patch(
        f"/api/agents/{agent_name}/chat/{session_id}/resources",
        json={"kb_ids": [kb["id"]]},
        headers=auth(token),
    )
    assert patched.status_code == 200, patched.data
    assert patched.get_json()["kb_ids"] == [kb["id"]]
    assert _resources(agent_client, token, agent_name, session_id)["kb_ids"] == [kb["id"]]

    agent_deepseek.script.append(("已绑定", []))
    agent_client.post(
        endpoint,
        json={"message": "继续", "session_id": session_id},
        headers=auth(token),
    )
    assert "可检索知识库" in agent_deepseek.seen[-1]["messages"][0]["content"]

    cleared = agent_client.patch(
        f"/api/agents/{agent_name}/chat/{session_id}/resources",
        json={"kb_ids": []},
        headers=auth(token),
    )
    assert cleared.status_code == 200
    assert cleared.get_json()["kb_ids"] == []

    agent_deepseek.script.append(("已清空", []))
    agent_client.post(
        endpoint,
        json={"message": "继续", "session_id": session_id},
        headers=auth(token),
    )
    assert "可检索知识库" not in agent_deepseek.seen[-1]["messages"][0]["content"]


def test_chat_knowledge_tool_call_returns_citations(
    agent_client, agent_deepseek, keyword_embedding, token
):
    kb = create_kb(agent_client, token)
    upload(agent_client, token, kb["id"])
    agent_deepseek.script.append(
        (
            "",
            [
                {
                    "name": "search_knowledge",
                    "arguments": {"query": "退款"},
                    "id": "call-chat-kb",
                }
            ],
        )
    )
    agent_deepseek.script.append(("已引用退款政策", []))
    response = agent_client.post(
        "/api/chat",
        json={"message": "查退款政策", "kb_ids": [kb["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.data
    assert response.get_json()["reply"] == "已引用退款政策"
    session_id = response.get_json()["session_id"]

    tool_messages = [
        message for message in agent_deepseek.seen[1]["messages"] if message.get("role") == "tool"
    ]
    assert tool_messages
    assert "[1]" in tool_messages[-1]["content"]
    assert "退款" in tool_messages[-1]["content"]

    events = agent_client.get(
        f"/api/agents/chat/chat/{session_id}/events", headers=auth(token)
    ).get_json()
    tool_result = next(event for event in events if event["kind"] == "tool_result")
    assert tool_result["tool_name"] == "search_knowledge"
    assert tool_result["meta"]["chunks"]
    assert tool_result["meta"]["chunks"][0]["filename"] == "refund.md"
