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
from sqlalchemy import select
from werkzeug.serving import make_server

from mcp_server.app import create_app
from mcp_server.extensions import db
from mcp_server.models import User

PASSWORD = "password123"

# 连到始终存在的 postgres 维护库，专门用来建库/删库
TEST_DATABASE_URL = "postgresql://mcp_demo:mcp_demo@127.0.0.1:5432/postgres"
SERVER_INI = "mcp-server/mcp_server/alembic.ini"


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
def agent_database_url():
    """项目三用例库（后续任务使用）：本任务只负责建出独立空库、用完删除。"""
    name = "test_" + secrets.token_hex(6)
    url = _create_database(name)
    yield url
    _drop_database(name)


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
