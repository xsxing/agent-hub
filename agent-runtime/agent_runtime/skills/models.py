"""Skill 的 ORM 模型：技能、技能文件、会话-技能绑定。

表结构由 Alembic 管理（``agent-runtime/agent_runtime/alembic/versions/``）。共享技能用
``owner_user_id IS NULL`` 表示；私有技能归属于上传用户。``session_skills.position``
保留用户在会话里的选择顺序，供提示词内联预算按顺序消耗。
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ..extensions import db


class Skill(db.Model):
    """一个用户上传的技能。"""

    __tablename__ = "skills"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    owner_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    description: Mapped[str] = mapped_column(Text, nullable=False)
    when_to_use: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    body: Mapped[str] = mapped_column(Text, nullable=False)
    frontmatter: Mapped[dict] = mapped_column(JSONB, nullable=False)
    visibility: Mapped[str] = mapped_column(Text, nullable=False)  # private / shared
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'active'"))
    content_hash: Mapped[str] = mapped_column(Text, nullable=False)
    total_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_skills_owner", "owner_user_id"),
        Index(
            "uq_skills_private_owner_name",
            "owner_user_id",
            "name",
            unique=True,
            postgresql_where=text("owner_user_id IS NOT NULL"),
        ),
        Index(
            "uq_skills_shared_name",
            "name",
            unique=True,
            postgresql_where=text("owner_user_id IS NULL"),
        ),
    )


class SkillFile(db.Model):
    """技能包里的一个附属文件；SKILL.md 的正文单独存在 ``skills.body``。"""

    __tablename__ = "skill_files"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    skill_id: Mapped[str] = mapped_column(
        Text, ForeignKey("skills.id", ondelete="CASCADE"), nullable=False
    )
    path: Mapped[str] = mapped_column(Text, nullable=False)
    content_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        UniqueConstraint("skill_id", "path", name="uq_skill_files_skill_path"),
        Index("ix_skill_files_skill", "skill_id"),
    )


class SessionSkill(db.Model):
    """会话与技能的绑定；删除任一资源都会级联解绑。"""

    __tablename__ = "session_skills"

    session_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("sessions.session_id", ondelete="CASCADE"),
        primary_key=True,
    )
    skill_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("skills.id", ondelete="CASCADE"),
        primary_key=True,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
