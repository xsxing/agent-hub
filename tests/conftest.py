"""共享 fixture 与测试基础设施。

每个用例使用独立的 PostgreSQL 数据库：conftest 建库 -> 用 Alembic 迁移到 head ->
用例运行 -> 用例结束后删除（DROP ... WITH (FORCE)），用例之间不共用任何状态。
建库/删库是 Core 没有对应 API 的操作，用 psycopg 直接执行（"不写原生 SQL"的唯一例外）。
"""

import secrets
import sys
import threading
import types

import bcrypt
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from werkzeug.serving import make_server

from agent.app import create_app as _agent_create_app
from mcp_server.app import create_app
from mcp_server.extensions import db
from mcp_server.models import User

PASSWORD = "password123"

# 连到始终存在的 postgres 维护库，专门用来建库/删库
TEST_DATABASE_URL = "postgresql://mcp_demo:mcp_demo@127.0.0.1:5432/postgres"
SERVER_INI = "mcp-server/mcp_server/alembic.ini"
# agent 子项目自己的 Alembic 配置（相对仓库根执行）
AGENT_INI = "agent/agent/alembic.ini"


def _install_get_db_shim() -> None:
    """保留旧用例 test_password_is_hashed 的兼容入口。

    存储层已从 mcp_server.db 迁到 Flask-SQLAlchemy（模块已删除），该用例只在
    conftest 里垫一个等价实现：get_db().execute("SELECT password_hash FROM users")
    返回单行结果（行按下标取列）。垫片只供测试基础设施使用，应用代码不用。
    """

    class _Row(list):
        def __getitem__(self, item):
            return super().__getitem__(item) if isinstance(item, int) else None

    class _Result:
        def __init__(self, rows):
            self._rows = rows

        def fetchone(self):
            return self._rows[0] if self._rows else None

        def fetchall(self):
            return list(self._rows)

    class _DB:
        def execute(self, sql):
            if str(sql).strip() != "SELECT password_hash FROM users":
                raise AssertionError(f"测试垫片只支持原用例的查询，收到: {sql}")
            hashes = db.session.scalars(select(User.password_hash)).all()
            return _Result([_Row([h]) for h in hashes])

    module = types.ModuleType("mcp_server.db")
    module.get_db = _DB
    sys.modules.setdefault("mcp_server.db", module)


_install_get_db_shim()


def _admin_url() -> str:
    import os
    return os.environ.get("TEST_DATABASE_URL", TEST_DATABASE_URL)


def _create_database(name: str) -> str:
    """新建一个空库，返回它的 SQLAlchemy 连接串（psycopg 驱动格式）。"""
    admin = _admin_url()
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    # 测试库与管理库同主机同账号，只替换库名
    return admin.replace("/postgres", f"/{name}").replace(
        "postgresql://", "postgresql+psycopg://", 1)


def _drop_database(name: str) -> None:
    with psycopg.connect(_admin_url(), autocommit=True) as conn:
        conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def alembic_upgrade(url: str, ini_path: str, revision: str = "head") -> None:
    """把 url 指向的库迁移到 revision（默认 head）。

    连接串通过 config.attributes["url"] 传给 env.py（而非命令行 -x），
    env.py 的取值优先级：config.attributes["url"] > -x url= > DATABASE_URL > 默认值。
    """
    cfg = Config(ini_path)
    cfg.attributes["url"] = url
    command.upgrade(cfg, revision)


@pytest.fixture
def database_url(monkeypatch):
    """项目一用例库：建库 -> 迁移到 head -> 用例 -> 删除。"""
    name = "test_" + secrets.token_hex(6)
    url = _create_database(name)
    alembic_upgrade(url, SERVER_INI)
    yield url
    _drop_database(name)


@pytest.fixture
def empty_database_url():
    """只建一个独立空库、用完删除，不执行任何迁移。

    供迁移类用例自己控制 Alembic 版本（如 test_resumes_table_added_by_migration
    要分步升级项目一的迁移）；两套子项目的迁移版本号共用同一张 alembic_version
    表，混用会互相解析不到对方的版本。
    """
    name = "test_" + secrets.token_hex(6)
    url = _create_database(name)
    yield url
    _drop_database(name)


@pytest.fixture
def agent_database_url(empty_database_url):
    """项目三（agent）用例库：建库 -> 迁移到 head -> 用例 -> 删除。"""
    url = empty_database_url
    alembic_upgrade(url, AGENT_INI)
    yield url


@pytest.fixture(autouse=True)
def fast_bcrypt(monkeypatch):
    """测试用低强度哈希，否则每个用例都要等几百毫秒。"""
    original = bcrypt.gensalt
    monkeypatch.setattr(bcrypt, "gensalt", lambda: original(rounds=4))


@pytest.fixture
def app(database_url, monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test-secret-" * 4)
    monkeypatch.setenv("DATABASE_URL", database_url)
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


@pytest.fixture
def agent_db(agent_database_url):
    """绑定到用例库（独立引擎）的 SQLAlchemy Session，供 history 单元测试使用。"""
    engine = create_engine(agent_database_url)
    session = Session(bind=engine)
    yield session
    session.close()
    engine.dispose()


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
