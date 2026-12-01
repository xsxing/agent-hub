"""create_app 数据库接线的集成测试：验证连接串、时区与启动自检。"""

import psycopg
import pytest
from agent_runtime.app import create_app
from asgi_lifespan import LifespanManager


@pytest.fixture
def agent_app(tmp_path, monkeypatch, live_server, agent_database_url):
    """真 Hub Server + 已迁移的用例库。"""
    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    return create_app()


async def test_agent_app_wires_migrated_database(agent_app, agent_database_url):
    assert agent_app.config["SQLALCHEMY_DATABASE_URI"] == agent_database_url
    options = agent_app.config["SQLALCHEMY_ENGINE_OPTIONS"]
    assert options["connect_args"]["options"] == "-c timezone=utc"

    from agent_runtime import history
    from agent_runtime.workspaces.service import ensure_default_workspace_id

    async with agent_app.state.sessionmaker() as session:
        workspace_id = await ensure_default_workspace_id(42, session)
        sid = await history.create_session(42, "chat", workspace_id, session=session)
        await history.append_message(sid, "user", "来自应用上下文的写入", session=session)
        rows = await history.list_messages(sid, session=session)
    assert [r["content"] for r in rows] == ["来自应用上下文的写入"]


async def test_agent_db_fixture_targets_the_test_database(agent_app, agent_db, agent_database_url):
    engine = agent_db.get_bind()
    assert str(engine.url).replace("***", "agent_hub_dev") == agent_database_url
    assert engine is not agent_app.state.engine


async def test_startup_selfcheck_fails_on_unmigrated_database(monkeypatch, agent_database_url):
    """库还没迁移（没有 alembic_version 表）时 lifespan 直接报错退出。"""
    dbname = "unmigrated_selfcheck"
    admin = "postgresql://agent_hub:agent_hub_dev@127.0.0.1:5432/postgres"
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{dbname}"')
        conn.execute(f'CREATE DATABASE "{dbname}"')
    monkeypatch.setenv(
        "AGENT_RUNTIME_DATABASE_URL",
        agent_database_url.rsplit("/", 1)[0] + f"/{dbname}",
    )
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    try:
        app = create_app()
        with pytest.raises(RuntimeError, match="upgrade head"):
            async with LifespanManager(app):
                pass
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE "{dbname}" WITH (FORCE)')
