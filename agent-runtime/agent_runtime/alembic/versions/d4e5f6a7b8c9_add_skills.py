"""add skills and session skill bindings

Revision ID: d4e5f6a7b8c9
Revises: c3f1a2b4d5e6
Create Date: 2026-11-29

技能相关表：
- skills：技能元数据与正文；owner_user_id 为 NULL 表示管理员共享技能；
- skill_files：技能包里的附属资源；
- session_skills：会话与技能的绑定，position 保留选择顺序。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "d4e5f6a7b8c9"
down_revision: Union[str, Sequence[str], None] = "c3f1a2b4d5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "skills",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("owner_user_id", sa.Integer(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column(
            "when_to_use", sa.Text(), server_default=sa.text("''"), nullable=False
        ),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "frontmatter",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("visibility", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.Text(),
            server_default=sa.text("'active'"),
            nullable=False,
        ),
        sa.Column("content_hash", sa.Text(), nullable=False),
        sa.Column("total_bytes", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_skills_owner", "skills", ["owner_user_id"])
    op.create_index(
        "uq_skills_private_owner_name",
        "skills",
        ["owner_user_id", "name"],
        unique=True,
        postgresql_where=sa.text("owner_user_id IS NOT NULL"),
    )
    op.create_index(
        "uq_skills_shared_name",
        "skills",
        ["name"],
        unique=True,
        postgresql_where=sa.text("owner_user_id IS NULL"),
    )

    op.create_table(
        "skill_files",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("skill_id", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("content_type", sa.Text(), nullable=True),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["skill_id"], ["skills.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "skill_id", "path", name="uq_skill_files_skill_path"
        ),
    )
    op.create_index("ix_skill_files_skill", "skill_files", ["skill_id"])

    op.create_table(
        "session_skills",
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("skill_id", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["session_id"], ["sessions.session_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["skill_id"], ["skills.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("session_id", "skill_id"),
    )


def downgrade() -> None:
    op.drop_table("session_skills")
    op.drop_index("ix_skill_files_skill", table_name="skill_files")
    op.drop_table("skill_files")
    op.drop_index("uq_skills_shared_name", table_name="skills")
    op.drop_index("uq_skills_private_owner_name", table_name="skills")
    op.drop_index("ix_skills_owner", table_name="skills")
    op.drop_table("skills")
