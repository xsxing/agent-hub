"""运行中补充要求（mid-run steering，issue #7）。"""

from __future__ import annotations

import asyncio

import pytest
from agent_runtime.framework.agent import run
from agent_runtime.framework.config import Settings
from agent_runtime.framework.llm import LLMConfig
from agent_runtime.framework.models import AgentSpec, Observation, ToolBinding, ToolSpec
from agent_runtime.framework.persistence import RunStore
from agent_runtime.framework.tools import StaticToolSource, ToolContext
from agent_runtime.history import create_session
from agent_runtime.steering import SteeringStateError, SteeringStore
from agent_runtime.workspaces.service import ensure_default_workspace_id

from tests.conftest import login, register
from tests.fakes import FakeGateway


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def token(client):
    await register(client, "steeruser")
    return (await login(client, "steeruser"))["access_token"]


def _config() -> LLMConfig:
    return LLMConfig(
        provider="deepseek",
        base_url="https://api.deepseek.com",
        api_key="sk-test",
        model="deepseek-chat",
    )


def _agent(source):
    return AgentSpec(
        name="test",
        title="测试",
        system_prompt="你是测试",
        tools=ToolBinding(sources=(source,)),
        max_loops=8,
    )


async def test_steering_applied_at_tool_boundary_drops_unstarted_calls():
    calls: list[str] = []
    second_started = asyncio.Event()
    release_second = asyncio.Event()

    async def execute(spec, arguments, ctx):
        path = arguments.get("path", "")
        calls.append(path)
        if path == "second.md":
            second_started.set()
            await release_second.wait()
        return Observation(ok=True, text=f"{path} 内容")

    source = StaticToolSource(
        "files",
        [
            ToolSpec(
                name="read_file",
                description="读取文件",
                parameters={"type": "object", "properties": {"path": {"type": "string"}}},
                read_only=False,
            )
        ],
        execute,
    )
    gateway = FakeGateway(
        [
            ("", [{"name": "read_file", "arguments": {"path": "first.md"}, "id": "c1"}]),
            (
                "",
                [
                    {"name": "read_file", "arguments": {"path": "second.md"}, "id": "c2"},
                    {"name": "read_file", "arguments": {"path": "third.md"}, "id": "c3"},
                ],
            ),
            ("", [{"name": "read_file", "arguments": {"path": "final.md"}, "id": "c4"}]),
            ("已根据补充要求改读 final.md", []),
        ]
    )
    pending: list[dict] = []
    applied_events: list[dict] = []

    async def steering_hook(step: int):
        if pending:
            rows = list(pending)
            pending.clear()
            return rows
        return []

    async def extension_sink(event: dict):
        applied_events.append(event)

    ctx = ToolContext(
        token="tok",
        tool_bridge_url="http://client",
        user_id=1,
        session_id="s-steer",
        agent_name="test",
        settings=Settings(),
        extra={
            "steering_hook": steering_hook,
            "event_extension_sink": extension_sink,
        },
    )
    messages = [
        {"role": "system", "content": "你是测试"},
        {"role": "user", "content": "读完三份周报再写月报"},
    ]

    task = asyncio.create_task(
        run(_agent(source), messages, gateway, _config(), ctx, run_id="run-1")
    )
    await asyncio.wait_for(second_started.wait(), timeout=3.0)
    pending.append(
        {"id": 7, "content": "先别读第三份了，改用 final.md。前两份还有效，最后只列延期的事项。"}
    )
    release_second.set()
    result = await asyncio.wait_for(task, timeout=5.0)

    # 前两份各读一次，第三份旧文件未读，改读 final.md
    assert calls == ["first.md", "second.md", "final.md"]
    assert result.reply == "已根据补充要求改读 final.md"
    applied = [event for event in applied_events if event["kind"] == "steering_applied"]
    assert len(applied) == 1
    assert applied[0]["steering_id"] == 7
    assert applied[0]["step"] == 3
    assert "final.md" in applied[0]["content"]
    # 第 3 次模型调用输入中包含补充要求以及前两份读取结果
    third_messages = gateway.seen[2]["messages"]
    contents = "\n".join(str(m.get("content", "")) for m in third_messages)
    assert "先别读第三份了" in contents
    assert "first.md 内容" in contents
    assert "second.md 内容" in contents
    assert "third.md" not in contents


async def test_steering_store_lifecycle_and_withdraw_conflict(agent_db):
    workspace_id = await ensure_default_workspace_id(1, agent_db)
    session_id = await create_session(1, "chat", workspace_id, session=agent_db)
    run_id = await RunStore(agent_db).start(session_id, "chat")
    store = SteeringStore(agent_db)
    row = await store.submit(
        run_id=run_id,
        session_id=session_id,
        agent="chat",
        content="改用 final.md",
    )
    assert row.status == "pending"

    withdrawn = await store.withdraw(session_id=session_id, run_id=run_id, steering_id=row.id)
    assert withdrawn.status == "withdrawn"

    row2 = await store.submit(
        run_id=run_id,
        session_id=session_id,
        agent="chat",
        content="第二个补充",
    )
    applied = await store.consume_pending(run_id=run_id, step=3)
    assert [item.id for item in applied] == [row2.id]
    assert applied[0].status == "applied"
    assert applied[0].applied_step == 3
    with pytest.raises(SteeringStateError, match="applied"):
        await store.withdraw(session_id=session_id, run_id=run_id, steering_id=row2.id)

    # 未应用标记：pending 在运行结束时转为 unapplied
    row3 = await store.submit(
        run_id=run_id,
        session_id=session_id,
        agent="chat",
        content="来不及生效",
    )
    unapplied = await store.mark_unapplied(run_id=run_id)
    assert [item.id for item in unapplied] == [row3.id]
    assert row3.status == "unapplied"


async def test_steering_api_submit_withdraw_list_events_and_permissions(
    agent_client, agent_db, client, token, agent_gateway
):
    headers = auth(token)
    me = await client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    user_id = me.json()["id"]
    workspace_id = await ensure_default_workspace_id(user_id, agent_db)
    session_id = await create_session(user_id, "chat", workspace_id, session=agent_db)
    run_id = await RunStore(agent_db).start(session_id, "chat")

    base = f"/api/agents/chat/chat/{session_id}/runs/{run_id}/steering"
    created = await agent_client.post(base, json={"content": "改用 final.md"}, headers=headers)
    assert created.status_code == 200, created.text
    steering = created.json()
    assert steering["status"] == "pending"
    assert steering["content"] == "改用 final.md"

    listed = await agent_client.get(
        f"/api/agents/chat/chat/{session_id}/steerings", headers=headers
    )
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [steering["id"]]

    withdrawn = await agent_client.delete(f"{base}/{steering['id']}", headers=headers)
    assert withdrawn.status_code == 200, withdrawn.text
    assert withdrawn.json()["status"] == "withdrawn"

    # 已撤回后再次撤回返回 409
    again = await agent_client.delete(f"{base}/{steering['id']}", headers=headers)
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "steering_not_pending"

    # 事件已落库
    events = (
        await agent_client.get(f"/api/agents/chat/chat/{session_id}/events", headers=headers)
    ).json()
    kinds = [event["kind"] for event in events]
    assert "steering_submitted" in kinds
    assert "steering_withdrawn" in kinds

    # 运行结束后不能再提交
    await RunStore(agent_db).finish(run_id, "completed")
    ended = await agent_client.post(base, json={"content": "太晚了"}, headers=headers)
    assert ended.status_code == 409
    assert ended.json()["detail"]["code"] == "run_not_running"

    # 其他用户不可见
    await register(client, "steerother")
    other_token = (await login(client, "steerother"))["access_token"]
    assert (
        await agent_client.get(
            f"/api/agents/chat/chat/{session_id}/steerings", headers=auth(other_token)
        )
    ).status_code == 404
