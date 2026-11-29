"""create_app 数据库接线的集成测试：走 create_app()，验证连接串、时区与启动自检。"""

import pytest

from agent_runtime.app import create_app


@pytest.fixture
def agent_app(tmp_path, monkeypatch, live_server, agent_database_url):
    """与 tests/test_agent_app.py 的同名 fixture 相同：真Hub Server + 已迁移的用例库。"""
    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    return create_app()


def test_agent_app_wires_migrated_database(agent_app, agent_database_url):
    """create_app 用 AGENT_RUNTIME_DATABASE_URL 建引擎，且自检通过了（app 建得出来）。"""
    assert agent_app.config["SQLALCHEMY_DATABASE_URI"] == agent_database_url
    # 会话时区固定为 UTC
    options = agent_app.config["SQLALCHEMY_ENGINE_OPTIONS"]
    assert options["connect_args"]["options"] == "-c timezone=utc"

    # 走应用自身的 db.session 落一条数据，确认引擎连的就是用例库
    from agent_runtime import history
    from agent_runtime.extensions import db

    with agent_app.app_context():
        sid = history.create_session(42, "chat")  # session=None → db.session
        history.append_message(sid, "user", "来自应用上下文的写入")
        rows = history.list_messages(sid)
        assert [r["content"] for r in rows] == ["来自应用上下文的写入"]


def test_agent_db_fixture_targets_the_test_database(
    agent_app, agent_db, agent_database_url
):
    """agent_db 的连接确确实实指向 agent_database_url 那个库，且是独立引擎。"""
    engine = agent_db.get_bind()
    # SQLAlchemy 的 URL repr 会把密码打码，比较时去掉密码字段
    assert str(engine.url).replace("***", "agent_hub_dev") == agent_database_url
    # agent_db 的引擎和 Flask-SQLAlchemy 为 app 建的引擎不是同一个对象
    from agent_runtime.extensions import db

    with agent_app.app_context():
        for app_engine in db.engines.values():  # flask_sqlalchemy 3.1：{key: engine}
            assert engine is not app_engine


def test_startup_selfcheck_fails_on_unmigrated_database(
    monkeypatch, agent_database_url
):
    """库还没迁移（没有 alembic_version 表）时 create_app 直接报错退出。"""
    # 新建一个空库（不迁移），指向它
    import psycopg

    dbname = "unmigrated_selfcheck"
    admin = "postgresql://agent_hub:agent_hub_dev@127.0.0.1:5432/postgres"
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{dbname}"')
        conn.execute(f'CREATE DATABASE "{dbname}"')
    monkeypatch.setenv(
        "AGENT_RUNTIME_DATABASE_URL",
        agent_database_url.rsplit("/", 1)[0] + f"/{dbname}",
    )
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")  # 排除 DeepSeek fail fast 干扰，聚焦数据库自检
    try:
        with pytest.raises(RuntimeError, match="upgrade head"):
            create_app()
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE "{dbname}" WITH (FORCE)')
