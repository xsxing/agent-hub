"""add knowledge lexical search columns and indexes

Revision ID: f7a8b9c0d1e2
Revises: e6f7a8b9c0d1
Create Date: 2026-12-09

混合检索的词法腿：
- 清空 kb_chunks / kb_documents / kb_jobs，保留 knowledge_bases 与
  session_knowledge_bases；旧切块没有 search_text，无法回填，测试数据可直接重建；
- kb_chunks 增加 ``search_text``（标题路径 + 正文的 jieba token）与
  ``tokenizer_version``；
- 建立 ``to_tsvector('simple', search_text)`` 的 GIN 表达式索引与
  ``tokenizer_version`` btree 索引。

TRUNCATE 后表为空，建索引不需要 CONCURRENTLY，也没有回填脚本。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f7a8b9c0d1e2"
down_revision: str | Sequence[str] | None = "e6f7a8b9c0d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 三张内容表一起 TRUNCATE，满足外键约束；知识库定义与会话绑定保留。
    op.execute("TRUNCATE kb_chunks, kb_documents, kb_jobs RESTART IDENTITY")

    op.add_column(
        "kb_chunks",
        sa.Column("search_text", sa.Text(), server_default=sa.text("''"), nullable=False),
    )
    op.add_column(
        "kb_chunks",
        sa.Column("tokenizer_version", sa.Text(), server_default=sa.text("''"), nullable=False),
    )
    op.execute(
        "CREATE INDEX ix_kb_chunks_search_tsv "
        "ON kb_chunks USING gin (to_tsvector('simple', search_text))"
    )
    op.create_index(
        "ix_kb_chunks_tokenizer_version",
        "kb_chunks",
        ["tokenizer_version"],
    )


def downgrade() -> None:
    op.drop_index("ix_kb_chunks_tokenizer_version", table_name="kb_chunks")
    op.drop_index("ix_kb_chunks_search_tsv", table_name="kb_chunks")
    op.drop_column("kb_chunks", "tokenizer_version")
    op.drop_column("kb_chunks", "search_text")
