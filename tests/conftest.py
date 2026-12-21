"""共享 fixture 与测试基础设施。

每个用例使用独立的 PostgreSQL 数据库：conftest 建库 -> 用 Alembic 迁移到 head ->
用例运行 -> 用例结束后删除（DROP ... WITH (FORCE)），用例之间不共用任何状态。
建库/删库是 Core 没有对应 API 的操作，用 psycopg 直接执行（"不写原生 SQL"的唯一例外）。

服务应用在 fixture 内部延迟导入：迁移期间各服务的新入口可能尚未就绪，
延迟导入让不相关服务的测试仍能正常收集。
"""

import secrets

import bcrypt
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from asgi_lifespan import LifespanManager

from tests.asgi_utils import async_client
from tests.asgi_utils import live_server as _live_server

PASSWORD = "password123"

# 连到始终存在的 postgres 维护库，专门用来建库/删库
TEST_DATABASE_URL = "postgresql://agent_hub:agent_hub_dev@127.0.0.1:5432/postgres"
SERVER_INI = "hub-server/hub_server/alembic.ini"
# agent 子项目自己的 Alembic 配置（相对仓库根执行）
AGENT_INI = "agent-runtime/agent_runtime/alembic.ini"


def _admin_url() -> str:
    import os

    return os.environ.get("TEST_DATABASE_URL", TEST_DATABASE_URL)


def _create_database(name: str) -> str:
    """新建一个空库，返回它的 SQLAlchemy 异步连接串（asyncpg 驱动）。"""
    admin = _admin_url()
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    # 测试库与管理库同主机同账号，只替换库名
    base = admin.replace("/postgres", f"/{name}")
    _, _, tail = base.partition("://")
    return f"postgresql+asyncpg://{tail}"


def _drop_database(name: str) -> None:
    with psycopg.connect(_admin_url(), autocommit=True) as conn:
        conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def alembic_upgrade(url: str, ini_path: str, revision: str = "head") -> None:
    """把 url 指向的库迁移到 revision（默认 head）。

    连接串通过 config.attributes["url"] 传给 env.py（而非命令行 -x），
    env.py 的取值优先级：config.attributes["url"] > -x url= > 环境变量 > 默认值。
    """
    cfg = Config(ini_path)
    cfg.attributes["url"] = url
    command.upgrade(cfg, revision)


@pytest.fixture
def database_url(monkeypatch):
    """Hub Server用例库：建库 -> 迁移到 head -> 用例 -> 删除。"""
    name = "test_" + secrets.token_hex(6)
    url = _create_database(name)
    alembic_upgrade(url, SERVER_INI)
    yield url
    _drop_database(name)


@pytest.fixture
def empty_database_url():
    """只建一个独立空库、用完删除，不执行任何迁移。

    供迁移类用例自己控制 Alembic 版本（如 test_resumes_table_added_by_migration
    要分步升级Hub Server的迁移）；两套子项目的迁移版本号共用同一张 alembic_version
    表，混用会互相解析不到对方的版本。
    """
    name = "test_" + secrets.token_hex(6)
    url = _create_database(name)
    yield url
    _drop_database(name)


@pytest.fixture
def agent_database_url(empty_database_url):
    """Agent Runtime（agent）用例库：建库 -> 迁移到 head -> 用例 -> 删除。"""
    url = empty_database_url
    alembic_upgrade(url, AGENT_INI)
    yield url


@pytest.fixture(autouse=True)
def fast_bcrypt(monkeypatch):
    """测试用低强度哈希，否则每个用例都要等几百毫秒。"""
    original = bcrypt.gensalt
    monkeypatch.setattr(bcrypt, "gensalt", lambda: original(rounds=4))


@pytest.fixture(autouse=True)
def disable_memory_extraction(monkeypatch):
    """默认关闭异步 memory 提炼。

    多数用例用脚本化 FakeGateway；后台提炼会竞争同一个脚本队列。需要验证
    提炼的用例在自己的 app 创建前显式打开 ``AGENT_MEMORY_EXTRACTION_ENABLED``。
    """
    monkeypatch.setenv("AGENT_MEMORY_EXTRACTION_ENABLED", "false")


@pytest.fixture
def session_titles_enabled():
    """是否在测试 app 中启用 AI 会话标题生成；标题专属测试覆盖为 True。"""
    return False


@pytest.fixture(autouse=True)
def configure_session_titles(monkeypatch, session_titles_enabled):
    """默认关闭标题生成，避免首轮后额外调用未脚本化的 FakeGateway。

    该 autouse fixture 会在 ``agent_app`` 等应用 fixture 创建应用前执行；
    标题专属测试通过覆盖 ``session_titles_enabled`` 打开。
    """
    monkeypatch.setenv("AGENT_SESSION_TITLE_ENABLED", "true" if session_titles_enabled else "false")


@pytest.fixture
def scheduler_enabled():
    """是否在测试 app 中启动后台调度 worker；调度专属测试覆盖为 True。"""
    return False


@pytest.fixture(autouse=True)
def configure_scheduler(monkeypatch, scheduler_enabled):
    """默认关闭后台调度，避免轮询领取意外创建的定时任务/投递/批量条目。

    调度专属测试可在创建 app 前覆盖 ``scheduler_enabled`` 或显式调用
    ``app.state.scheduler.run_once()``。
    """
    monkeypatch.setenv("AGENT_SCHEDULER_ENABLED", "true" if scheduler_enabled else "false")


@pytest.fixture
def topic_suggestions_enabled():
    """是否在测试 app 中启用 AI 话题推荐；话题推荐专属测试覆盖为 True。"""
    return False


@pytest.fixture(autouse=True)
def configure_topic_suggestions(monkeypatch, topic_suggestions_enabled):
    """默认关闭话题推荐，避免每轮额外调用未脚本化的 FakeGateway。

    该 autouse fixture 会在 ``agent_app`` 等应用 fixture 创建应用前执行；
    话题推荐专属测试通过覆盖 ``topic_suggestions_enabled`` 打开。
    """
    monkeypatch.setenv(
        "AGENT_TOPIC_SUGGESTIONS_ENABLED",
        "true" if topic_suggestions_enabled else "false",
    )


@pytest.fixture
def app(database_url, monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test-secret-" * 4)
    monkeypatch.setenv("HUB_SERVER_DATABASE_URL", database_url)
    from hub_server.app import create_app

    return create_app()


@pytest.fixture
async def client(app):
    # 运行 lifespan：启动自检 + MCP session manager 需要在请求前就绪
    async with LifespanManager(app):
        async with async_client(app) as client:
            yield client


async def register(client, username, password=PASSWORD):
    return await client.post(
        "/api/auth/register", json={"username": username, "password": password}
    )


async def login(client, username, password=PASSWORD):
    response = await client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return response.json()


def bearer(tokens):
    return {"Authorization": f"Bearer {tokens['access_token']}"}


@pytest.fixture
def live_server(app):
    """在随机端口上把Hub Server真正跑起来，供Tool Bridge通过网络调用。

    为 uvicorn 线程单独创建一个应用实例（同一个用例库），避免与进程内
    ``client`` 夹具共享 AsyncEngine——异步连接池不能跨事件循环复用。
    """
    from hub_server.app import create_app as _hub_create_app

    with _live_server(_hub_create_app()) as base_url:
        yield base_url


@pytest.fixture
async def agent_db(agent_database_url):
    """绑定到用例库（独立异步引擎）的 AsyncSession，供 agent 单元测试使用。

    异步引擎的连接池绑定当前事件循环：用例结束先关闭会话再释放引擎。
    """
    from agent_runtime.extensions import build_engine

    engine, factory = build_engine(agent_database_url)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.fixture
def agent_gateway():
    """注入 create_app 的异步 LLMGateway，默认 None（走生产 litellm 路径）。

    需要脚本化假 LLM 的测试文件定义同名 fixture 覆盖即可。
    """
    return None


@pytest.fixture
def agent_app(tmp_path, monkeypatch, live_server, agent_database_url, agent_gateway):
    """复用 conftest.live_server（Hub Server 真跑起来）做鉴权后端；库用已迁移的用例库。

    LangGraph checkpointer/store 用内存实现：审批恢复、memory、checkpoint 在
    同一 app 生命周期内共享状态，且不需要为每个用例创建 LangGraph 的 Postgres 表。
    """
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)  # 已由 Alembic 迁移到 head
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    monkeypatch.setenv("AGENT_APPROVAL_TOKEN_KEY", "test-approval-key-0123456789abcdef")
    from agent_runtime.app import create_app as _agent_create_app

    return _agent_create_app(
        llm_gateway=agent_gateway,
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
    )


@pytest.fixture
async def agent_client(agent_app):
    # 运行 lifespan：启动自检 + 共享 HTTP 客户端 + 引擎生命周期
    async with LifespanManager(agent_app):
        async with async_client(agent_app) as client:
            yield client
