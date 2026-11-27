import threading

import bcrypt
import pytest
from werkzeug.serving import make_server

from mcp_server.app import create_app

PASSWORD = "password123"


@pytest.fixture(autouse=True)
def fast_bcrypt(monkeypatch):
    """测试用低强度哈希，否则每个用例都要等几百毫秒。"""
    original = bcrypt.gensalt
    monkeypatch.setattr(bcrypt, "gensalt", lambda: original(rounds=4))


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test-secret-" * 4)
    monkeypatch.setenv("DATABASE", str(tmp_path / "test.db"))
    monkeypatch.delenv("MCP_PATH", raising=False)
    return create_app()


@pytest.fixture
def client(app):
    return app.test_client()


def register(client, username, password=PASSWORD):
    return client.post("/api/auth/register", json={"username": username, "password": password})


def login(client, username, password=PASSWORD):
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.data
    return response.get_json()


def bearer(tokens):
    return {"Authorization": f"Bearer {tokens['access_token']}"}


@pytest.fixture
def live_server(app):
    """在随机端口上把项目一真正跑起来，供项目二通过网络调用。"""
    server = make_server("127.0.0.1", 0, app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.port}"
    server.shutdown()
    thread.join()


# —— 以下为 Task 3 的临时实现，合并时以 Task 0 的版本为准 ——

import os  # noqa: E402
import secrets  # noqa: E402

import psycopg  # noqa: E402
from alembic import command as _alembic_command  # noqa: E402
from alembic.config import Config as _AlembicConfig  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session as _SaSession  # noqa: E402

# 管理连接串：连到始终存在的 postgres 维护库，用来建/删每个用例的独立数据库
DEFAULT_TEST_DATABASE_URL = "postgresql://mcp_demo:mcp_demo@127.0.0.1:5432/postgres"

# agent 子项目自己的 Alembic 配置（相对仓库根执行）
AGENT_ALEMBIC_INI = "agent/agent/alembic.ini"


def alembic_upgrade(url, ini_path, revision="head"):
    """把 ini_path 指向的 Alembic 迁移升到 revision（默认 head）。

    连接串通过 config.attributes["url"] 传给 env.py（与 env.py 的
    取值优先级约定一致）。
    """
    config = _AlembicConfig(ini_path)
    config.attributes["url"] = url
    _alembic_command.upgrade(config, revision)


def _admin_connect():
    """管理连接（测试基础设施：Core 没有建库/删库 API，这里是原生 SQL 的唯一例外）。"""
    return psycopg.connect(
        os.environ.get("TEST_DATABASE_URL") or DEFAULT_TEST_DATABASE_URL,
        autocommit=True,
    )


@pytest.fixture
def agent_database_url():
    """项目三（agent）用例库：每个用例一个 test_<随机串> 库，迁移到 head，用完删除。"""
    dbname = f"test_{secrets.token_hex(6)}"
    with _admin_connect() as conn:
        conn.execute(f'CREATE DATABASE "{dbname}"')
    url = f"postgresql+psycopg://mcp_demo:mcp_demo@127.0.0.1:5432/{dbname}"
    alembic_upgrade(url, AGENT_ALEMBIC_INI)
    try:
        yield url
    finally:
        with _admin_connect() as conn:
            conn.execute(f'DROP DATABASE "{dbname}" WITH (FORCE)')


@pytest.fixture
def agent_db(agent_database_url):
    """绑定到用例库（独立引擎）的 SQLAlchemy Session，供 history 单元测试使用。"""
    engine = create_engine(agent_database_url)
    session = _SaSession(bind=engine)
    yield session
    session.close()
    engine.dispose()


# —— 以下为 Task 5 的临时实现：agent_app / agent_client 自 tests/test_agent_app.py 移入 ——

from agent.app import create_app as _agent_create_app  # noqa: E402


@pytest.fixture
def agent_deepseek():
    """注入 create_app 的 deepseek callable，默认 None（真 DeepSeek）。

    需要假 LLM 的测试文件定义同名 fixture 覆盖即可（如 tests/test_agent_chat.py）。
    """
    return None


@pytest.fixture
def agent_app(tmp_path, monkeypatch, live_server, agent_database_url, agent_deepseek):
    """复用 conftest.live_server（项目一真跑起来）做鉴权后端；库用已迁移的用例库。"""
    monkeypatch.setenv("AUTH_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_DATABASE_URL", agent_database_url)  # 已由 Alembic 迁移到 head
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    return _agent_create_app(deepseek=agent_deepseek)


@pytest.fixture
def agent_client(agent_app):
    return agent_app.test_client()
