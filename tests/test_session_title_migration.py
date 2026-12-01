"""sessions.title 迁移：加可空列、已有会话保留且 title 为 NULL、可降级回滚。"""

from __future__ import annotations

import psycopg
from alembic import command
from alembic.config import Config

from tests.conftest import AGENT_INI, alembic_upgrade

PREVIOUS_REVISION = "f1a2b3c4d5e6"


def _sync_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _connect(url: str) -> psycopg.Connection:
    return psycopg.connect(_sync_url(url), autocommit=True)


def test_session_title_migration_adds_nullable_column_without_backfill(empty_database_url):
    alembic_upgrade(empty_database_url, AGENT_INI, PREVIOUS_REVISION)
    with _connect(empty_database_url) as conn:
        conn.execute(
            "INSERT INTO workspaces (id, user_id, name, is_default) "
            "VALUES ('w-old', 7, '旧工作区', true)"
        )
        conn.execute(
            "INSERT INTO sessions (session_id, user_id, kind, workspace_id) "
            "VALUES ('s-old', 7, 'chat', 'w-old')"
        )

    alembic_upgrade(empty_database_url, AGENT_INI, "head")

    with _connect(empty_database_url) as conn:
        column = conn.execute(
            "SELECT data_type, is_nullable FROM information_schema.columns "
            "WHERE table_name = 'sessions' AND column_name = 'title'"
        ).fetchone()
        assert column == ("text", "YES")
        # 已有会话不回填，title 保持 NULL。
        assert conn.execute("SELECT title FROM sessions WHERE session_id = 's-old'").fetchone() == (
            None,
        )

    cfg = Config(AGENT_INI)
    cfg.attributes["url"] = empty_database_url
    command.downgrade(cfg, PREVIOUS_REVISION)

    with _connect(empty_database_url) as conn:
        assert conn.execute("SELECT to_regclass('public.sessions')").fetchone() != (None,)
        assert (
            conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'sessions' AND column_name = 'title'"
            ).fetchone()
            is None
        )
