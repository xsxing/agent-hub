"""迁移：messages 增加 image_attachments / structured_output 可空 JSONB 列。"""

from alembic import command
from alembic.config import Config

from tests.conftest import AGENT_INI, alembic_upgrade

PREVIOUS_REVISION = "d9e0f1a2b3c4"


def _columns(url: str) -> dict[str, dict]:
    import psycopg
    from sqlalchemy.engine import make_url

    parsed = make_url(url)
    with psycopg.connect(
        host=parsed.host,
        port=parsed.port,
        user=parsed.username,
        password=parsed.password,
        dbname=parsed.database,
    ) as conn:
        rows = conn.execute(
            "SELECT column_name, is_nullable, data_type FROM information_schema.columns "
            "WHERE table_name = 'messages'"
        ).fetchall()
    return {row[0]: {"nullable": row[1] == "YES", "type": row[2]} for row in rows}


def test_migration_adds_nullable_columns_without_backfill(empty_database_url):
    alembic_upgrade(empty_database_url, AGENT_INI, PREVIOUS_REVISION)
    before = _columns(empty_database_url)
    assert "image_attachments" not in before
    assert "structured_output" not in before

    alembic_upgrade(empty_database_url, AGENT_INI, "head")
    after = _columns(empty_database_url)
    assert after["image_attachments"] == {"nullable": True, "type": "jsonb"}
    assert after["structured_output"] == {"nullable": True, "type": "jsonb"}


def test_migration_downgrade_roundtrip(empty_database_url):
    alembic_upgrade(empty_database_url, AGENT_INI, "head")
    cfg = Config(AGENT_INI)
    cfg.attributes["url"] = empty_database_url
    command.downgrade(cfg, PREVIOUS_REVISION)
    columns = _columns(empty_database_url)
    assert "image_attachments" not in columns
    assert "structured_output" not in columns
    alembic_upgrade(empty_database_url, AGENT_INI, "head")
    assert "structured_output" in _columns(empty_database_url)
