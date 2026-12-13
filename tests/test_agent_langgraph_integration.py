"""A2 集成：统一响应、审批恢复、checkpoint、memory 注入与上下文压缩。

全部使用 conftest 注入的 InMemorySaver/InMemoryStore 与脚本化 FakeGateway，
不依赖 LangGraph 的 Postgres 表。
"""

from __future__ import annotations

import datetime as dt
import json

import pytest
from agent_runtime.approvals import ApprovalSweeper
from agent_runtime.framework.llm import FakeGateway
from agent_runtime.framework.models import Observation, ToolSpec
from agent_runtime.framework.presets import resume as resume_preset
from agent_runtime.framework.tools import RestMcpProxySource
from agent_runtime.models import AgentApproval, ChatSession, Message
from sqlalchemy import update

from tests.conftest import login, register


def auth(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def agent_gateway():
    return FakeGateway()


@pytest.fixture
async def token(client):
    await register(client, "lguser")
    return (await login(client, "lguser"))["access_token"]


async def _chat(client, token, message, session_id=None, agent="chat"):
    payload = {"message": message}
    if session_id is not None:
        payload["session_id"] = session_id
    response = await client.post(f"/api/agents/{agent}/chat", json=payload, headers=auth(token))
    assert response.status_code == 200, response.text
    return response.json()


async def _approve(client, token, agent, session_id, approval_id, decision="approve"):
    response = await client.post(
        f"/api/agents/{agent}/chat/{session_id}/approvals/{approval_id}",
        json={"decision": decision},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    return response.json()


def _patch_resume_tool(monkeypatch):
    calls: list[tuple[str, dict]] = []

    async def call(name, arguments, token, url):
        calls.append((name, arguments))
        return True, {"id": len(calls), "title": arguments.get("title", "")}

    monkeypatch.setattr(resume_preset, "call_mcp_tool", call)
    return calls


async def test_chat_unified_response_and_auto_checkpoint(agent_client, agent_gateway, token):
    agent_gateway.add("你好，有什么可以帮你？")

    body = await _chat(agent_client, token, "你好")

    assert body["status"] == "completed"
    assert body["reply"] == "你好，有什么可以帮你？"
    assert body["run_id"]
    assert body["session_id"]

    events = await agent_client.get(
        f"/api/agents/chat/chat/{body['session_id']}/events", headers=auth(token)
    )
    kinds = [event["kind"] for event in events.json()]
    assert kinds == ["user_message", "assistant_message", "finish", "checkpoint_created"]

    checkpoints = await agent_client.get(
        f"/api/agents/chat/chat/{body['session_id']}/checkpoints",
        headers=auth(token),
    )
    assert checkpoints.status_code == 200
    rows = checkpoints.json()
    assert len(rows) == 1
    assert rows[0]["kind"] == "auto"
    assert rows[0]["message_id"] > 0


async def test_tool_result_creates_intra_turn_checkpoint(
    agent_client, agent_gateway, token, monkeypatch
):
    _patch_resume_tool(monkeypatch)
    agent_gateway.add(
        "",
        [{"name": "list_resumes", "arguments": {}, "id": "call-1"}],
    )
    agent_gateway.add("目前没有简历。")

    body = await _chat(agent_client, token, "列出我的简历", agent="resume")
    assert body["status"] == "completed"

    checkpoints = await agent_client.get(
        f"/api/agents/resume/chat/{body['session_id']}/checkpoints",
        headers=auth(token),
    )
    assert checkpoints.status_code == 200
    rows = checkpoints.json()
    stages = [row["stage"] for row in rows]
    assert "tool_result" in stages
    assert "turn_end" in stages
    tool_row = next(row for row in rows if row["stage"] == "tool_result")
    assert tool_row["label"] == "工具 list_resumes"
    assert tool_row["trust"] == "untrusted"
    assert tool_row["source"] == "resume"


async def test_restore_to_tool_checkpoint_truncates_and_continues(
    agent_client, agent_gateway, token, monkeypatch
):
    _patch_resume_tool(monkeypatch)
    agent_gateway.add("", [{"name": "list_resumes", "arguments": {}, "id": "call-1"}])
    agent_gateway.add("第一轮结果")
    first = await _chat(agent_client, token, "列出我的简历", agent="resume")
    session_id = first["session_id"]

    checkpoints = (
        await agent_client.get(
            f"/api/agents/resume/chat/{session_id}/checkpoints", headers=auth(token)
        )
    ).json()
    tool_checkpoint = next(row for row in checkpoints if row["stage"] == "tool_result")

    agent_gateway.add("第二轮结果")
    second = await _chat(agent_client, token, "继续", session_id, agent="resume")
    assert second["status"] == "completed"

    restored = await agent_client.post(
        f"/api/agents/resume/chat/{session_id}/checkpoints/{tool_checkpoint['id']}/restore",
        json={"confirm": True},
        headers=auth(token),
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["status"] == "restored"
    assert restored.json()["deleted"]["messages"] >= 2

    messages = (
        await agent_client.get(
            f"/api/agents/resume/chat/{session_id}/messages", headers=auth(token)
        )
    ).json()
    assert [(row["role"], row["content"]) for row in messages] == [
        ("user", "列出我的简历"),
        ("assistant", "已回退到检查点「工具 list_resumes」。可以继续对话。"),
    ]

    agent_gateway.add("回退后回复")
    follow = await _chat(agent_client, token, "回退后继续", session_id, agent="resume")
    assert follow["status"] == "completed"
    assert follow["reply"] == "回退后回复"


async def test_approval_approve_blocks_session_and_records_checkpoint(
    agent_client, agent_gateway, token, monkeypatch
):
    calls = _patch_resume_tool(monkeypatch)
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

    body = await _chat(agent_client, token, "保存简历", agent="resume")
    assert body["status"] == "requires_approval"
    assert body["approval"]["tool"] == "save_resume"
    assert "content" in body["approval"]["arguments_summary"]
    session_id = body["session_id"]

    checkpoints = await agent_client.get(
        f"/api/agents/resume/chat/{session_id}/checkpoints", headers=auth(token)
    )
    assert checkpoints.status_code == 200
    assert any(row["stage"] == "before_approval" for row in checkpoints.json())

    # 等待审批的 run 仍占用会话互斥。
    busy = await agent_client.post(
        "/api/agents/resume/chat",
        json={"session_id": session_id, "message": "再试一次"},
        headers=auth(token),
    )
    assert busy.status_code == 409
    assert busy.json()["detail"]["code"] == "session_busy"

    completed = await _approve(agent_client, token, "resume", session_id, body["approval"]["id"])
    assert completed["status"] == "completed"
    assert completed["reply"] == "已保存。"
    assert calls and calls[0][0] == "save_resume"

    approvals = await agent_client.get(
        f"/api/agents/resume/chat/{session_id}/approvals",
        params={"status": "pending"},
        headers=auth(token),
    )
    assert approvals.json() == []

    checkpoints = await agent_client.get(
        f"/api/agents/resume/chat/{session_id}/checkpoints", headers=auth(token)
    )
    stages = [row["stage"] for row in checkpoints.json()]
    assert "before_approval" in stages
    assert "turn_end" in stages

    messages = await agent_client.get(
        f"/api/agents/resume/chat/{session_id}/messages", headers=auth(token)
    )
    assert [(row["role"], row["content"]) for row in messages.json()] == [
        ("user", "保存简历"),
        ("tool", "审批 save_resume：已批准"),
        ("assistant", "已保存。"),
    ]


async def test_orchestrated_approval_resumes_child_agent(
    agent_client, agent_gateway, token, monkeypatch
):
    async def list_specs(self, ctx):
        return [
            ToolSpec(name="list_resumes", description="列出简历"),
            ToolSpec(name="save_resume", description="保存简历"),
        ]

    async def execute(self, spec, arguments, ctx):
        return Observation(ok=True, text="ok")

    monkeypatch.setattr(RestMcpProxySource, "list_specs", list_specs)
    monkeypatch.setattr(RestMcpProxySource, "execute", execute)

    agent_gateway.add(
        "",
        [
            {
                "name": "delegate",
                "arguments": {"agent": "executor", "task": "保存简历"},
                "id": "d1",
            }
        ],
    )
    agent_gateway.add(
        "",
        [
            {
                "name": "save_resume",
                "arguments": {"title": "t", "content": "c"},
                "id": "s1",
            }
        ],
    )
    agent_gateway.add("执行完成")

    body = await _chat(agent_client, token, "规划并保存", agent="planning")
    assert body["status"] == "requires_approval"
    assert body["approval"]["tool"] == "save_resume"

    completed = await _approve(
        agent_client,
        token,
        "planning",
        body["session_id"],
        body["approval"]["id"],
    )
    assert completed["status"] == "completed"
    assert completed["reply"] == "执行完成"


async def test_approval_reject_continues_without_running_tool(
    agent_client, agent_gateway, token, monkeypatch
):
    calls = _patch_resume_tool(monkeypatch)
    agent_gateway.add(
        "",
        [
            {
                "name": "save_resume",
                "arguments": {"title": "t", "content": "c"},
                "id": "call-r",
            }
        ],
    )
    agent_gateway.add("好的，不保存。")

    body = await _chat(agent_client, token, "保存", agent="resume")
    assert body["status"] == "requires_approval"

    completed = await _approve(
        agent_client,
        token,
        "resume",
        body["session_id"],
        body["approval"]["id"],
        decision="reject",
    )
    assert completed["status"] == "completed"
    assert completed["reply"] == "好的，不保存。"
    assert calls == []

    messages = (
        await agent_client.get(
            f"/api/agents/resume/chat/{body['session_id']}/messages",
            headers=auth(token),
        )
    ).json()
    assert [(row["role"], row["content"]) for row in messages] == [
        ("user", "保存"),
        ("tool", "审批 save_resume：已拒绝"),
        ("assistant", "好的，不保存。"),
    ]


async def test_approval_can_interrupt_multiple_times(
    agent_client, agent_gateway, token, monkeypatch
):
    _patch_resume_tool(monkeypatch)
    agent_gateway.add(
        "",
        [
            {
                "name": "save_resume",
                "arguments": {"title": "1", "content": "a"},
                "id": "call-1",
            }
        ],
    )
    agent_gateway.add(
        "",
        [
            {
                "name": "save_resume",
                "arguments": {"title": "2", "content": "b"},
                "id": "call-2",
            }
        ],
    )
    agent_gateway.add("两份都保存了。")

    first = await _chat(agent_client, token, "保存两份", agent="resume")
    assert first["status"] == "requires_approval"

    second = await _approve(
        agent_client, token, "resume", first["session_id"], first["approval"]["id"]
    )
    assert second["status"] == "requires_approval"
    assert second["approval"]["id"] != first["approval"]["id"]

    final = await _approve(
        agent_client, token, "resume", first["session_id"], second["approval"]["id"]
    )
    assert final["status"] == "completed"
    assert final["reply"] == "两份都保存了。"


async def test_cancel_waiting_approval_releases_session(
    agent_client, agent_gateway, token, monkeypatch
):
    _patch_resume_tool(monkeypatch)
    agent_gateway.add(
        "",
        [
            {
                "name": "save_resume",
                "arguments": {"title": "t", "content": "c"},
                "id": "call-c",
            }
        ],
    )

    body = await _chat(agent_client, token, "保存", agent="resume")
    assert body["status"] == "requires_approval"
    session_id = body["session_id"]

    cancelled = await agent_client.post(
        f"/api/agents/resume/chat/{session_id}/cancel", headers=auth(token)
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["cancelled"] is True

    pending = await agent_client.get(
        f"/api/agents/resume/chat/{session_id}/approvals",
        params={"status": "pending"},
        headers=auth(token),
    )
    assert pending.json() == []

    # 取消后会话不再被占用，可以继续对话。
    agent_gateway.add("继续。")
    follow_up = await _chat(agent_client, token, "继续", session_id, agent="resume")
    assert follow_up["status"] == "completed"
    assert follow_up["reply"] == "继续。"


async def test_checkpoint_auto_and_restore(agent_client, agent_app, agent_db, agent_gateway, token):
    agent_gateway.add("第一轮")
    first = await _chat(agent_client, token, "第一轮")
    session_id = first["session_id"]

    listed = await agent_client.get(
        f"/api/agents/chat/chat/{session_id}/checkpoints", headers=auth(token)
    )
    assert listed.status_code == 200, listed.text
    rows = listed.json()
    assert rows and rows[0]["kind"] == "auto"
    assert rows[0]["stage"] == "turn_end"
    assert rows[0]["label"] == "本轮结束"
    auto_body = rows[0]

    removed = await agent_client.post(
        f"/api/agents/chat/chat/{session_id}/checkpoints",
        json={"label": "不应创建"},
        headers=auth(token),
    )
    assert removed.status_code == 405

    agent_gateway.add("第二轮")
    second = await _chat(agent_client, token, "第二轮", session_id)
    assert second["status"] == "completed"

    restored = await agent_client.post(
        f"/api/agents/chat/chat/{session_id}/checkpoints/{auto_body['id']}/restore",
        json={"confirm": True},
        headers=auth(token),
    )
    assert restored.status_code == 200, restored.text
    restored_body = restored.json()
    assert restored_body["status"] == "restored"
    assert restored_body["state_forked"] is True
    assert restored_body["deleted"]["messages"] >= 2

    session_row = await agent_db.get(ChatSession, session_id)
    assert session_row is not None
    target_thread = session_row.langgraph_thread_id
    assert target_thread
    forked_state = await agent_app.state.checkpointer.aget_tuple(
        {"configurable": {"thread_id": target_thread}}
    )
    assert forked_state is not None
    forked_messages = forked_state.checkpoint["channel_values"].get("messages") or []
    assert any(getattr(message, "content", None) == "第一轮" for message in forked_messages)

    messages = await agent_client.get(
        f"/api/agents/chat/chat/{session_id}/messages", headers=auth(token)
    )
    roles = [(row["role"], row["content"]) for row in messages.json()]
    assert roles[0] == ("user", "第一轮")
    assert roles[1] == ("assistant", "第一轮")
    assert "已回退到检查点" in roles[-1][1]
    assert all("第二轮" not in content for _, content in roles)

    # 回退后继续对话：使用新的 thread，只带保留的历史。
    agent_gateway.add("回退后继续")
    resumed = await _chat(agent_client, token, "回退后继续", session_id)
    assert resumed["status"] == "completed"
    model_messages = agent_gateway.seen[-1]["messages"]
    user_contents = [m["content"] for m in model_messages if m["role"] == "user"]
    assert "第一轮" in user_contents
    assert "第二轮" not in user_contents


async def test_restore_rejected_while_run_is_waiting_approval(
    agent_client, agent_gateway, token, monkeypatch
):
    _patch_resume_tool(monkeypatch)
    agent_gateway.add(
        "",
        [
            {
                "name": "save_resume",
                "arguments": {"title": "t", "content": "c"},
                "id": "call-x",
            }
        ],
    )
    body = await _chat(agent_client, token, "保存", agent="resume")
    session_id = body["session_id"]

    checkpoints = await agent_client.get(
        f"/api/agents/resume/chat/{session_id}/checkpoints", headers=auth(token)
    )
    # 还没有成功 run，因此没有 checkpoint；用任意 id 验证运行中优先返回 409。
    response = await agent_client.post(
        f"/api/agents/resume/chat/{session_id}/checkpoints/any/restore",
        json={"confirm": True},
        headers=auth(token),
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "session_busy"
    assert checkpoints.status_code == 200


async def test_memory_injection_and_delete(agent_client, agent_gateway, token):
    created = await agent_client.post(
        "/api/memories",
        json={"kind": "preference", "content": "用户偏好深色模式"},
        headers=auth(token),
    )
    assert created.status_code == 201, created.text
    memory_id = created.json()["id"]

    agent_gateway.add("好的。")
    await _chat(agent_client, token, "帮我看看")
    system_prompt = agent_gateway.seen[0]["messages"][0]
    assert system_prompt["role"] == "system"
    assert "[用户长期记忆]" in system_prompt["content"]
    assert "深色模式" in system_prompt["content"]

    deleted = await agent_client.delete(f"/api/memories/{memory_id}", headers=auth(token))
    assert deleted.status_code == 200

    agent_gateway.add("好的。")
    await _chat(agent_client, token, "再看看")
    system_prompt = agent_gateway.seen[-1]["messages"][0]
    assert "[用户长期记忆]" not in system_prompt["content"]
    assert "深色模式" not in system_prompt["content"]


SUMMARY_JSON = json.dumps(
    {
        "goal": "完成长任务",
        "constraints": ["中文"],
        "decisions": [],
        "completed_actions": ["读取任务"],
        "artifacts": [],
        "open_questions": [],
        "next_steps": ["继续"],
    },
    ensure_ascii=False,
)


async def _force_next_run_to_rebuild_from_history(agent_db, session_id: str) -> None:
    """清掉 LangGraph thread，让 prepare_context 看到刚注入的长历史。"""
    session_row = await agent_db.get(ChatSession, session_id)
    assert session_row is not None
    session_row.langgraph_thread_id = None
    await agent_db.commit()


async def _append_long_history(agent_db, session_id: str) -> None:
    chunk = "x" * 60_000
    agent_db.add_all(
        [Message(session_id=session_id, role="user", content=f"任务{i} {chunk}") for i in range(12)]
        + [
            Message(session_id=session_id, role="assistant", content=f"结果{i} {chunk}")
            for i in range(12)
        ]
    )
    await agent_db.commit()


async def test_context_query_and_automatic_compression(
    agent_client, agent_db, agent_gateway, token
):
    agent_gateway.add("好的。")
    body = await _chat(agent_client, token, "开始")
    session_id = body["session_id"]

    context = await agent_client.get(
        f"/api/agents/chat/chat/{session_id}/context", headers=auth(token)
    )
    assert context.status_code == 200, context.text
    payload = context.json()
    assert payload["context_window"] > 0
    assert payload["threshold_tokens"] > 0
    assert payload["estimated_tokens"] >= 0
    assert 0 <= payload["ratio"] <= 1

    # 手动压缩入口已移除：请求 /compact 不再是可用路由。
    compacted = await agent_client.post(
        f"/api/agents/chat/chat/{session_id}/compact", headers=auth(token)
    )
    assert compacted.status_code in (404, 405)

    # 直接写入长历史，下一次模型调用前自动压缩。
    await _append_long_history(agent_db, session_id)
    await _force_next_run_to_rebuild_from_history(agent_db, session_id)

    agent_gateway.add(SUMMARY_JSON)
    agent_gateway.add("压缩后回复")

    second = await _chat(agent_client, token, "继续", session_id)
    assert second["status"] == "completed"
    assert second["reply"] == "压缩后回复"

    events = (
        await agent_client.get(f"/api/agents/chat/chat/{session_id}/events", headers=auth(token))
    ).json()
    assert "context_compressed" in [event["kind"] for event in events]

    after = await agent_client.get(
        f"/api/agents/chat/chat/{session_id}/context", headers=auth(token)
    )
    assert after.json()["summary"] is not None
    assert after.json()["summary_version"] >= 1


async def test_automatic_compression_triggers_without_model_usage(
    agent_client, agent_db, agent_gateway, token
):
    # FakeGateway 的文本响应不带 usage（LLMResponse.usage 默认 None），
    # 因此上一轮不会提供 last_prompt_tokens，压缩必须依赖消息估算触发。
    agent_gateway.add("开始")
    assert agent_gateway.script[-1].usage is None
    first = await _chat(agent_client, token, "开始")
    session_id = first["session_id"]

    await _append_long_history(agent_db, session_id)
    await _force_next_run_to_rebuild_from_history(agent_db, session_id)

    agent_gateway.add(SUMMARY_JSON)
    assert agent_gateway.script[-1].usage is None
    agent_gateway.add("无 usage 也完成", [])
    second = await _chat(agent_client, token, "继续", session_id)
    assert second["status"] == "completed"
    assert second["reply"] == "无 usage 也完成"

    events = (
        await agent_client.get(f"/api/agents/chat/chat/{session_id}/events", headers=auth(token))
    ).json()
    assert "context_compressed" in [event["kind"] for event in events]

    from agent_runtime.context.store import get_active_summary

    summary = await get_active_summary(agent_db, session_id)
    assert summary is not None


async def test_approval_timeout_auto_reject_resumes(
    agent_client, agent_app, agent_db, agent_gateway, token, monkeypatch
):
    _patch_resume_tool(monkeypatch)
    agent_gateway.add(
        "",
        [
            {
                "name": "save_resume",
                "arguments": {"title": "超时简历", "content": "c"},
                "id": "s1",
            }
        ],
    )
    agent_gateway.add("审批超时后继续")

    body = await _chat(agent_client, token, "保存简历", agent="resume")
    assert body["status"] == "requires_approval"
    approval_id = body["approval"]["id"]

    await agent_db.execute(
        update(AgentApproval)
        .where(AgentApproval.id == approval_id)
        .values(requested_at=dt.datetime.now(dt.UTC) - dt.timedelta(hours=1))
    )
    await agent_db.commit()

    sweeper = ApprovalSweeper(
        agent_app.state.sessionmaker,
        agent_app.state.expire_approval,
        timeout_seconds=60,
    )
    assert await sweeper.sweep_once() == 1

    row = await agent_db.get(AgentApproval, approval_id)
    assert row is not None and row.status == "expired"
    messages = (
        await agent_client.get(
            f"/api/agents/resume/chat/{body['session_id']}/messages", headers=auth(token)
        )
    ).json()
    assert any(
        message["role"] == "assistant" and "超时" in message["content"] for message in messages
    )


async def test_orchestrated_two_approvals_and_parent_summary(
    agent_client, agent_gateway, token, monkeypatch
):
    async def list_specs(self, ctx):
        return [
            ToolSpec(name="list_resumes", description="列出简历"),
            ToolSpec(name="save_resume", description="保存简历"),
        ]

    async def execute(self, spec, arguments, ctx):
        return Observation(ok=True, text="ok")

    monkeypatch.setattr(RestMcpProxySource, "list_specs", list_specs)
    monkeypatch.setattr(RestMcpProxySource, "execute", execute)

    agent_gateway.add(
        "",
        [
            {
                "name": "delegate",
                "arguments": {"agent": "executor", "task": "保存简历 A"},
                "id": "d1",
            }
        ],
    )
    agent_gateway.add(
        "",
        [
            {
                "name": "save_resume",
                "arguments": {"title": "A", "content": "a"},
                "id": "s1",
            }
        ],
    )
    agent_gateway.add("子结果 A")
    agent_gateway.add(
        "",
        [
            {
                "name": "delegate",
                "arguments": {"agent": "executor", "task": "保存简历 B"},
                "id": "d2",
            }
        ],
    )
    agent_gateway.add(
        "",
        [
            {
                "name": "save_resume",
                "arguments": {"title": "B", "content": "b"},
                "id": "s2",
            }
        ],
    )
    agent_gateway.add("子结果 B")
    agent_gateway.add("父汇总完成")

    body = await _chat(agent_client, token, "规划并保存两份简历", agent="planning")
    assert body["status"] == "requires_approval"

    first = await _approve(
        agent_client, token, "planning", body["session_id"], body["approval"]["id"]
    )
    assert first["status"] == "requires_approval"
    assert first["approval"]["id"] != body["approval"]["id"]

    second = await _approve(
        agent_client, token, "planning", body["session_id"], first["approval"]["id"]
    )
    assert second["status"] == "completed"
    assert second["reply"] == "父汇总完成"

    events = (
        await agent_client.get(
            f"/api/agents/planning/chat/{body['session_id']}/events", headers=auth(token)
        )
    ).json()
    kinds = [event["kind"] for event in events]
    assert kinds.count("approval_requested") == 2
    assert kinds.count("approval_resolved") == 2


async def test_chat_triggers_automatic_context_compression(
    agent_client, agent_db, agent_gateway, token
):
    from agent_runtime.context.store import get_active_summary

    agent_gateway.add("开始")
    first = await _chat(agent_client, token, "开始")
    session_id = first["session_id"]

    chunk = "x" * 60_000
    agent_db.add_all(
        [Message(session_id=session_id, role="user", content=f"任务{i} {chunk}") for i in range(12)]
        + [
            Message(session_id=session_id, role="assistant", content=f"结果{i} {chunk}")
            for i in range(12)
        ]
    )
    await agent_db.commit()

    # 让下一次运行从业务消息重建输入（没有 LangGraph thread 状态），
    # 从而让 prepare_context 看到刚注入的长历史并触发自动压缩。
    session_row = await agent_db.get(ChatSession, session_id)
    assert session_row is not None
    session_row.langgraph_thread_id = None
    await agent_db.commit()

    agent_gateway.add(
        json.dumps(
            {
                "goal": "完成长任务",
                "constraints": ["中文"],
                "decisions": [],
                "completed_actions": ["读取任务"],
                "artifacts": [],
                "open_questions": [],
                "next_steps": ["继续"],
            },
            ensure_ascii=False,
        )
    )
    agent_gateway.add("压缩后回复")

    second = await _chat(agent_client, token, "继续", session_id)
    assert second["status"] == "completed"
    assert second["reply"] == "压缩后回复"

    events = (
        await agent_client.get(f"/api/agents/chat/chat/{session_id}/events", headers=auth(token))
    ).json()
    assert "context_compressed" in [event["kind"] for event in events]

    checkpoints = await agent_client.get(
        f"/api/agents/chat/chat/{session_id}/checkpoints", headers=auth(token)
    )
    stages = [row["stage"] for row in checkpoints.json()]
    assert "before_compression" in stages
    assert "turn_end" in stages

    summary = await get_active_summary(agent_db, session_id)
    assert summary is not None
    assert summary["version"] >= 1
