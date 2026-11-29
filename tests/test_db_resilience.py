"""数据库连接池探活回归测试：用 pg_terminate_backend 模拟数据库容器重启。

真实 Compose 部署中 db 容器重启而应用容器未重启时，连接池里留着指向旧
数据库进程的死连接，每个工作进程的头几个请求 500
（psycopg.errors.AdminShutdown: terminating connection due to administrator
command）。引擎开启 pool_pre_ping 后，取连接前探活应自动重建连接。

pg_terminate_backend 是 SQLAlchemy Core 没有对应 API 的测试基础设施操作
（与 conftest 建库/删库同类，controller 已裁定允许）；数据库名一律参数绑定，
并按本用例自己的库名严格过滤，绝不触及别人的数据库。
"""

import time

import psycopg
import pytest
from sqlalchemy.engine import make_url

from tests.conftest import _admin_url, bearer, login, register

WAIT_BACKENDS_EXIT_SECONDS = 5.0


def _terminate_backends(database_url: str) -> None:
    """终止目标库上除本管理连接外的所有后端，模拟该库重启。

    库名从连接串取出后作为绑定参数传入，不做字符串拼接。
    """
    dbname = make_url(database_url).database
    with psycopg.connect(_admin_url(), autocommit=True) as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
            " WHERE datname = %s AND pid <> pg_backend_pid()",
            (dbname,),
        )
        # 等被终止的后端真正退出再返回，否则随后的探活请求可能抢在
        # 后端死亡之前发出，造成与被测修复无关的偶发失败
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


def test_project_one_survives_database_restart(client, database_url):
    """Hub Server：库重启后的读库请求自动重建连接（修复前 500 AdminShutdown）。"""
    assert register(client, "alice").status_code == 201
    tokens = login(client, "alice")

    first = client.get("/api/auth/me", headers=bearer(tokens))
    assert first.status_code == 200
    assert first.get_json() == {"id": 1, "username": "alice", "role": "admin"}

    _terminate_backends(database_url)

    second = client.get("/api/auth/me", headers=bearer(tokens))
    assert second.status_code == 200, second.data
    assert second.get_json() == {"id": 1, "username": "alice", "role": "admin"}


@pytest.fixture
def agent_deepseek():
    """本地 fake，避免打到真 DeepSeek（覆盖 conftest 的默认 None）。"""

    def fake(messages, tools=None, temperature=0.3):
        return "收到：" + messages[-1]["content"], []

    return fake


def test_agent_survives_database_restart(agent_client, agent_database_url, database_url, client):
    """agent：库重启后聊天请求自动重建连接（修复前 500 或 401）。

    Hub Server与 agent 两个库同时"重启"：鉴权透传（经 live_server 走Hub Server
    的连接池）与会话存储（agent 自己的连接池）两条路径都要能自愈。
    """
    register(client, "agentuser")
    token = login(client, "agentuser")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    first = agent_client.post("/api/chat", json={"message": "第一条"}, headers=headers)
    assert first.status_code == 200, first.data
    session_id = first.get_json()["session_id"]

    _terminate_backends(database_url)
    _terminate_backends(agent_database_url)

    second = agent_client.post(
        "/api/chat",
        json={"message": "第二条", "session_id": session_id},
        headers=headers,
    )
    assert second.status_code == 200, second.data
    assert second.get_json() == {"session_id": session_id, "reply": "收到：第二条"}
