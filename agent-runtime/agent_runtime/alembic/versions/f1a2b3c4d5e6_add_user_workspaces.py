"""add user workspaces and session workspace ownership

Revision ID: f1a2b3c4d5e6
Revises: c9d0e1f2a3b4
Create Date: 2026-12-01

对应 design D2/D7：
- 新建 workspaces 表与 (user_id, name) 唯一约束、每用户一个默认工作区的部分唯一索引；
- sessions 增加可空 workspace_id / updated_at，按 DISTINCT user_id 回填默认工作区；
- 回填后把 workspace_id 设为 NOT NULL 并加 FK/索引，updated_at 回填为 created_at。

迁移使用 Core 连接执行，不依赖 ORM 模型，因此可安全运行在已有会话的数据库上。
"""

from collections.abc import Sequence
import uuid

import sqlalchemy as sa
from alembic import op

revision: str = "f1a2b3c4d5e6"
down_revision: str | None = "c9d0e1f2a3b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_WORKSPACE_NAME = "默认工作区"
WORKSPACE_USER_NAME_CONSTRAINT = "uq_workspaces_user_name"
DEFAULT_WORKSPACE_INDEX = "uq_workspaces_default_per_user"
SESSION_WORKSPACE_FK = "fk_sessions_workspace_id"
SESSION_WORKSPACE_INDEX = "ix_sessions_workspace_updated"


def _insert_default_workspace(bind: sa.Connection, user_id: int) -> str:
    """插入该用户的默认工作区并返回 id；名称冲突时追加数字后缀。"""
    name = DEFAULT_WORKSPACE_NAME
    suffix = 2
    # 表在本迁移中新建，正常不会有冲突；保留检查以兼容手工预置数据。
    while bind.execute(
        sa.text("SELECT 1 FROM workspaces WHERE user_id = :user_id AND name = :name"),
        {"user_id": user_id, "name": name},
    ).scalar() is not None:
        name = f"{DEFAULT_WORKSPACE_NAME} {suffix}"
        suffix += 1

    workspace_id = str(uuid.uuid4())
    bind.execute(
        sa.text(
            "INSERT INTO workspaces (id, user_id, name, is_default) "
            "VALUES (:id, :user_id, :name, true)"
        ),
        {"id": workspace_id, "user_id": user_id, "name": name},
    )
    return workspace_id


def upgrade() -> None:
    op.create_table(
        "workspaces",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column(
            "is_default",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "name", name=WORKSPACE_USER_NAME_CONSTRAINT),
    )
    op.create_index(
        DEFAULT_WORKSPACE_INDEX,
        "workspaces",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("is_default"),
    )

    op.add_column("sessions", sa.Column("workspace_id", sa.Text(), nullable=True))
    op.add_column(
        "sessions",
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )

    bind = op.get_bind()
    user_ids = bind.execute(
        sa.text("SELECT DISTINCT user_id FROM sessions ORDER BY user_id")
    ).scalars().all()
    for user_id in user_ids:
        workspace_id = _insert_default_workspace(bind, int(user_id))
        # 旧会话统一迁入默认工作区；updated_at 以创建时间作为初始活动时间。
        bind.execute(
            sa.text(
                "UPDATE sessions "
                "SET workspace_id = :workspace_id, updated_at = created_at "
                "WHERE user_id = :user_id"
            ),
            {"workspace_id": workspace_id, "user_id": user_id},
        )

    op.alter_column(
        "sessions",
        "workspace_id",
        existing_type=sa.Text(),
        nullable=False,
    )
    op.alter_column(
        "sessions",
        "updated_at",
        existing_type=sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    )
    op.create_foreign_key(
        SESSION_WORKSPACE_FK,
        "sessions",
        "workspaces",
        ["workspace_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(
        SESSION_WORKSPACE_INDEX,
        "sessions",
        ["workspace_id", "updated_at"],
    )


def downgrade() -> None:
    op.drop_index(SESSION_WORKSPACE_INDEX, table_name="sessions")
    op.drop_constraint(SESSION_WORKSPACE_FK, "sessions", type_="foreignkey")
    op.drop_column("sessions", "updated_at")
    op.drop_column("sessions", "workspace_id")

    op.drop_index(DEFAULT_WORKSPACE_INDEX, table_name="workspaces")
    op.drop_table("workspaces")
