"""知识库词法索引迁移：清空内容表、加列/索引、保留知识库定义、可回滚。"""

from __future__ import annotations

import psycopg
from alembic import command
from alembic.config import Config

from tests.conftest import AGENT_INI, alembic_upgrade

# 引入 search_text / tokenizer_version 之前的版本
PREVIOUS_REVISION = "e6f7a8b9c0d1"

_EMBEDDING = "[" + ",".join(["0"] * 1024) + "]"


def _sync_url(url: str) -> str:
    """测试库连接串是 asyncpg 写法；psycopg 需要同步驱动前缀。"""
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _connect(url: str) -> psycopg.Connection:
    return psycopg.connect(_sync_url(url), autocommit=True)


def _seed_knowledge_content(conn: psycopg.Connection) -> None:
    conn.execute(
        "INSERT INTO knowledge_bases "
        "(id, owner_user_id, name, visibility, embedding_model, embedding_dim) "
        "VALUES ('kb-1', NULL, '测试知识库', 'shared', 'bge-m3', 1024)"
    )
    conn.execute(
        "INSERT INTO kb_documents "
        "(id, kb_id, filename, content_type, content, size, checksum, status) "
        "VALUES ('doc-1', 'kb-1', '退款.md', 'text/markdown', %s, 6, 'checksum-1', 'ready')",
        ("退款政策".encode(),),
    )
    conn.execute(
        "INSERT INTO kb_chunks "
        "(kb_id, document_id, seq, content, char_count, heading_path, embedding) "
        "VALUES ('kb-1', 'doc-1', 0, '退款政策正文', 6, '退款', %s::vector)",
        (_EMBEDDING,),
    )
    conn.execute(
        "INSERT INTO kb_jobs (id, kb_id, document_id, status) "
        "VALUES ('job-1', 'kb-1', 'doc-1', 'ready')"
    )


def _count(conn: psycopg.Connection, table: str) -> int:
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def _column(conn: psycopg.Connection, name: str):
    return conn.execute(
        "SELECT data_type, is_nullable, column_default "
        "FROM information_schema.columns "
        "WHERE table_name = 'kb_chunks' AND column_name = %s",
        (name,),
    ).fetchone()


def _index_def(conn: psycopg.Connection, name: str):
    return conn.execute(
        "SELECT indexdef FROM pg_indexes WHERE tablename = 'kb_chunks' AND indexname = %s",
        (name,),
    ).fetchone()


def test_migration_clears_content_and_adds_lexical_schema(empty_database_url):
    alembic_upgrade(empty_database_url, AGENT_INI, PREVIOUS_REVISION)
    with _connect(empty_database_url) as conn:
        _seed_knowledge_content(conn)
        assert _count(conn, "kb_chunks") == 1
        assert _column(conn, "search_text") is None

    alembic_upgrade(empty_database_url, AGENT_INI, "head")

    with _connect(empty_database_url) as conn:
        # 三张内容表被清空，知识库定义保留
        assert _count(conn, "kb_chunks") == 0
        assert _count(conn, "kb_documents") == 0
        assert _count(conn, "kb_jobs") == 0
        assert _count(conn, "knowledge_bases") == 1

        # 两列均为 NOT NULL，默认空字符串
        for name in ("search_text", "tokenizer_version"):
            column = _column(conn, name)
            assert column is not None
            data_type, is_nullable, default = column
            assert data_type == "text"
            assert is_nullable == "NO"
            assert "''" in default

        gin_index = _index_def(conn, "ix_kb_chunks_search_tsv")
        assert gin_index is not None
        assert "gin" in gin_index[0].lower()
        assert "to_tsvector" in gin_index[0].lower()
        assert "search_text" in gin_index[0]

        version_index = _index_def(conn, "ix_kb_chunks_tokenizer_version")
        assert version_index is not None
        assert "tokenizer_version" in version_index[0]


def test_migration_downgrade_roundtrip(empty_database_url):
    alembic_upgrade(empty_database_url, AGENT_INI, PREVIOUS_REVISION)
    with _connect(empty_database_url) as conn:
        _seed_knowledge_content(conn)

    alembic_upgrade(empty_database_url, AGENT_INI, "head")

    cfg = Config(AGENT_INI)
    cfg.attributes["url"] = empty_database_url
    command.downgrade(cfg, PREVIOUS_REVISION)

    with _connect(empty_database_url) as conn:
        assert _column(conn, "search_text") is None
        assert _column(conn, "tokenizer_version") is None
        assert _index_def(conn, "ix_kb_chunks_search_tsv") is None
        assert _index_def(conn, "ix_kb_chunks_tokenizer_version") is None
        # 回滚只删列/索引，知识库定义仍在
        assert _count(conn, "knowledge_bases") == 1

    # 回滚后可以再次升级到 head
    alembic_upgrade(empty_database_url, AGENT_INI, "head")
    with _connect(empty_database_url) as conn:
        assert _column(conn, "search_text") is not None
        assert _column(conn, "tokenizer_version") is not None
        assert _index_def(conn, "ix_kb_chunks_search_tsv") is not None
        assert _index_def(conn, "ix_kb_chunks_tokenizer_version") is not None
