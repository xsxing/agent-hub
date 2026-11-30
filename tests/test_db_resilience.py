"""数据库连接池探活回归测试：用 pg_terminate_backend 模拟数据库容器重启。"""

import time

import psycopg
import pytest
from agent_runtime.framework.llm import LLMResponse
from sqlalchemy.engine import make_url

from tests.conftest import _admin_url, bearer, login, register

WAIT_BACKENDS_EXIT_SECONDS = 5.0


def _terminate_backends(database_url: str) -> None:
    dbname = make_url(database_url).database
    with psycopg.connect(_admin_url(), autocommit=True) as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
            " WHERE datname = %s AND pid <> pg_backend_pid()",
            (dbname,),
        )
        deadline = time.monotonic() + WAIT_BACKENDS_EXIT_SECONDS
        while time.monotonic() < deadline:
            alive = conn.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = %s",
                (dbname,),
            ).fetchone()[0]
            if alive == 0:
                return
            time.sleep(0.02)
        raise AssertionError(f"等待数据库 {dbname} 上的后端连接退出超时")


async def test_project_one_survives_database_restart(client, database_url):
    """Hub Server：库重启后的读库请求自动重建连接。"""
    assert (await register(client, "alice")).status_code == 201
    tokens = await login(client, "alice")

    first = await client.get("/api/auth/me", headers=bearer(tokens))
    assert first.status_code == 200
    assert first.json() == {"id": 1, "username": "alice", "role": "admin"}

    _terminate_backends(database_url)

    second = await client.get("/api/auth/me", headers=bearer(tokens))
    assert second.status_code == 200, second.text
    assert second.json() == {"id": 1, "username": "alice", "role": "admin"}


@pytest.fixture
def agent_gateway():
    class EchoGateway:
        async def chat(self, messages, tools, config):
            return LLMResponse(content="收到：" + messages[-1]["content"])

    return EchoGateway()


async def test_agent_survives_database_restart(
    agent_client, agent_database_url, database_url, client
):
    await register(client, "agentuser")
    token = (await login(client, "agentuser"))["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    first = await agent_client.post(
        "/api/agents/chat/chat", json={"message": "第一条"}, headers=headers
    )
    assert first.status_code == 200, first.text
    session_id = first.json()["session_id"]

    _terminate_backends(database_url)
    _terminate_backends(agent_database_url)

    second = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": "第二条", "session_id": session_id},
        headers=headers,
    )
    assert second.status_code == 200, second.text
    second_body = second.json()
    assert second_body["session_id"] == session_id
    assert second_body["status"] == "completed"
    assert second_body["reply"] == "收到：第二条"
