"""工作区 Schema 迁移：建表、按用户回填默认工作区、NOT NULL/FK/索引与回滚。"""

from __future__ import annotations

import psycopg
from alembic import command
from alembic.config import Config

from tests.conftest import AGENT_INI, alembic_upgrade

PREVIOUS_REVISION = "c9d0e1f2a3b4"


def _sync_url(url: str) -> str:
    """测试库连接串是 asyncpg 写法；psycopg 需要同步驱动前缀。"""
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _connect(url: str) -> psycopg.Connection:
    return psycopg.connect(_sync_url(url), autocommit=True)


def test_migration_backfills_default_workspaces_for_existing_sessions(empty_database_url):
    # 先迁移到引入工作区之前的版本，写入属于两个用户的历史会话。
    alembic_upgrade(empty_database_url, AGENT_INI, PREVIOUS_REVISION)
    with _connect(empty_database_url) as conn:
        conn.execute(
            "INSERT INTO sessions (session_id, user_id, kind) VALUES "
            "('s-user7-chat', 7, 'chat'), "
            "('s-user7-resume', 7, 'resume'), "
            "('s-user9-chat', 9, 'chat')"
        )

    alembic_upgrade(empty_database_url, AGENT_INI, "head")

    with _connect(empty_database_url) as conn:
        workspaces = conn.execute(
            "SELECT user_id, id, name, is_default FROM workspaces ORDER BY user_id"
        ).fetchall()
        # 只为有会话的 DISTINCT user_id 创建默认工作区
        assert [row[0] for row in workspaces] == [7, 9]
        assert {row[2] for row in workspaces} == {"默认工作区"}
        assert all(row[3] is True for row in workspaces)
        workspace_by_user = {row[0]: row[1] for row in workspaces}
        assert workspace_by_user[7] != workspace_by_user[9]

        sessions = conn.execute(
            "SELECT session_id, user_id, workspace_id, created_at, updated_at "
            "FROM sessions ORDER BY session_id"
        ).fetchall()
        assert {row[0] for row in sessions} == {
            "s-user7-chat",
            "s-user7-resume",
            "s-user9-chat",
        }
        for _session_id, user_id, workspace_id, created_at, updated_at in sessions:
            assert workspace_id == workspace_by_user[user_id]
            # updated_at 回填为 created_at
            assert updated_at == created_at

        nullable = conn.execute(
            "SELECT is_nullable FROM information_schema.columns "
            "WHERE table_name = 'sessions' AND column_name = 'workspace_id'"
        ).fetchone()
        assert nullable == ("NO",)

        fk_action = conn.execute(
            "SELECT confdeltype FROM pg_constraint WHERE conname = 'fk_sessions_workspace_id'"
        ).fetchone()
        assert fk_action == ("c",)  # c = ON DELETE CASCADE

        index = conn.execute(
            "SELECT indexname FROM pg_indexes "
            "WHERE tablename = 'sessions' AND indexname = 'ix_sessions_workspace_updated'"
        ).fetchone()
        assert index is not None

        default_index = conn.execute(
            "SELECT indexdef FROM pg_indexes "
            "WHERE tablename = 'workspaces' AND indexname = 'uq_workspaces_default_per_user'"
        ).fetchone()
        assert default_index is not None
        assert "UNIQUE" in default_index[0]
        assert "WHERE is_default" in default_index[0]


def test_migration_on_database_without_sessions_creates_no_workspace(empty_database_url):
    alembic_upgrade(empty_database_url, AGENT_INI, "head")

    with _connect(empty_database_url) as conn:
        count = conn.execute("SELECT count(*) FROM workspaces").fetchone()
        assert count == (0,)
        # 空库也必须是最终形态：NOT NULL + FK
        nullable = conn.execute(
            "SELECT is_nullable FROM information_schema.columns "
            "WHERE table_name = 'sessions' AND column_name = 'workspace_id'"
        ).fetchone()
        assert nullable == ("NO",)


def test_migration_downgrade_roundtrip(empty_database_url):
    alembic_upgrade(empty_database_url, AGENT_INI, "head")

    cfg = Config(AGENT_INI)
    cfg.attributes["url"] = empty_database_url
    command.downgrade(cfg, PREVIOUS_REVISION)

    with _connect(empty_database_url) as conn:
        workspaces_table = conn.execute("SELECT to_regclass('public.workspaces')").fetchone()
        assert workspaces_table == (None,)
        remaining_columns = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'sessions' "
            "AND column_name IN ('workspace_id', 'updated_at')"
        ).fetchall()
        assert remaining_columns == []

    # 回滚后可以再次升级到 head
    alembic_upgrade(empty_database_url, AGENT_INI, "head")
    with _connect(empty_database_url) as conn:
        assert conn.execute("SELECT to_regclass('public.workspaces')").fetchone() != (None,)
