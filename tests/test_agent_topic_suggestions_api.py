"""统一 agent 端点：普通对话话题推荐的正向、降级与简历不变。"""

import json

import pytest
from agent_runtime.framework.llm import FakeGateway
from agent_runtime.framework.models import Observation, ToolSpec
from agent_runtime.framework.tools import RestMcpProxySource

from tests.conftest import login, register


@pytest.fixture
def topic_suggestions_enabled():
    """本文件需要打开 AI 话题推荐。"""
    return True


@pytest.fixture
def agent_gateway():
    return FakeGateway()


@pytest.fixture
async def token(client):
    await register(client, "topicsuggestuser")
    return (await login(client, "topicsuggestuser"))["access_token"]


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def _patch_rest_source(monkeypatch, specs):
    """把 REST 工具源替换成内存实现，避免真实 Tool Bridge 网络依赖。"""

    async def list_specs(self, ctx):
        return list(specs)

    async def execute(self, spec, args, ctx):
        return Observation(ok=True, text="ok", data={})

    monkeypatch.setattr(RestMcpProxySource, "list_specs", list_specs)
    monkeypatch.setattr(RestMcpProxySource, "execute", execute)


def parse_sse(body):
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


_TOPICS = json.dumps(
    [
        {"label": "展开讲讲", "message": "请展开讲讲 RAG 的检索流程。"},
        {"label": "举个例子", "message": "能举一个实际例子吗？"},
    ],
    ensure_ascii=False,
)


async def test_chat_completed_includes_topic_suggestions(agent_client, agent_gateway, token):
    agent_gateway.add("RAG 是检索增强生成。")
    agent_gateway.add(_TOPICS)

    response = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "什么是 RAG？"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["reply"] == "RAG 是检索增强生成。"
    assert body["suggested_actions"] == [
        {
            "action": "topic_1",
            "label": "展开讲讲",
            "message": "请展开讲讲 RAG 的检索流程。",
        },
        {
            "action": "topic_2",
            "label": "举个例子",
            "message": "能举一个实际例子吗？",
        },
    ]
    # 主回复一次 + 话题推荐一次，且推荐调用不带工具、温度 0.4、无思考等级
    assert len(agent_gateway.seen) == 2
    assert agent_gateway.seen[1]["tools"] is None
    assert agent_gateway.seen[1]["config"].temperature == 0.4
    assert agent_gateway.seen[1]["config"].reasoning_effort is None


async def test_chat_invalid_topic_json_returns_empty(agent_client, agent_gateway, token):
    agent_gateway.add("普通回复。")
    agent_gateway.add("这不是 JSON")

    response = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "你好"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["reply"] == "普通回复。"
    assert body["suggested_actions"] == []


async def test_chat_suggestion_call_failure_returns_empty(agent_client, agent_gateway, token):
    agent_gateway.add("普通回复。")  # 推荐调用时脚本耗尽，触发 FakeGateway 异常

    response = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "你好"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["reply"] == "普通回复。"
    assert body["suggested_actions"] == []


async def test_resume_suggestions_remain_rule_based(agent_client, agent_gateway, token):
    agent_gateway.add("# 张三\n\n## 工作经历\n\n- 用 Flask 重构订单接口，QPS 提升 3 倍")

    response = await agent_client.post(
        "/api/agents/resume/chat", json={"message": "帮我写简历"}, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    actions = [item["action"] for item in body["suggested_actions"]]
    assert actions[0] == "save_resume"
    assert "change_layout" in actions
    # 简历走规则推荐，不会调用话题模型
    assert len(agent_gateway.seen) == 1


async def test_approval_resume_generates_topic_suggestions(
    agent_client, agent_gateway, token, monkeypatch
):
    _patch_rest_source(monkeypatch, [ToolSpec(name="save_resume", description="保存简历")])
    agent_gateway.add(
        "", [{"name": "save_resume", "arguments": {"title": "t", "content": "c"}, "id": "1"}]
    )
    agent_gateway.add("已保存。")
    agent_gateway.add(_TOPICS)

    pending = await agent_client.post(
        "/api/agents/general/chat", json={"message": "保存简历"}, headers=auth(token)
    )
    assert pending.status_code == 200, pending.text
    body = pending.json()
    assert body["status"] == "requires_approval"
    sid = body["session_id"]
    approval_id = body["approval"]["id"]

    decided = await agent_client.post(
        f"/api/agents/general/chat/{sid}/approvals/{approval_id}",
        json={"decision": "approve"},
        headers=auth(token),
    )
    assert decided.status_code == 200, decided.text
    result = decided.json()
    assert result["status"] == "completed"
    assert [item["label"] for item in result["suggested_actions"]] == ["展开讲讲", "举个例子"]


async def test_stream_done_includes_topic_suggestions(agent_client, agent_gateway, token):
    agent_gateway.add("流式回复。")
    agent_gateway.add(_TOPICS)

    response = await agent_client.post(
        "/api/agents/chat/chat/stream",
        json={"message": "什么是 RAG？"},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    frames = parse_sse(response.text)
    done = next(data for event, data in frames if event == "done")
    assert done["reply"] == "流式回复。"
    assert [item["label"] for item in done["suggested_actions"]] == ["展开讲讲", "举个例子"]
