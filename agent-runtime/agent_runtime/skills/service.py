"""Skill 的数据访问与权限：CRUD、共享发布/复制、会话绑定（全异步）。"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..framework.config import Settings
from .models import SessionSkill, Skill, SkillFile
from .package import ParsedSkill, guess_content_type

VISIBILITIES = ("private", "shared")
STATUSES = ("active", "disabled")


class SkillError(Exception):
    """技能操作失败；``status`` / ``code`` 供接口层映射。"""

    def __init__(self, message: str, status: int = 400, code: str = "invalid_skill"):
        super().__init__(message)
        self.status = status
        self.code = code


def is_admin(user: dict[str, Any]) -> bool:
    return user.get("role") == "admin"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def can_read(skill: Skill, user: dict[str, Any]) -> bool:
    if is_admin(user):
        return True
    if skill.owner_user_id == user["id"]:
        return True
    return skill.owner_user_id is None and skill.visibility == "shared" and skill.status == "active"


def can_write(skill: Skill, user: dict[str, Any]) -> bool:
    return is_admin(user) or skill.owner_user_id == user["id"]


def can_bind(skill: Skill, user: dict[str, Any]) -> bool:
    if skill.status != "active":
        return False
    if skill.owner_user_id == user["id"]:
        return True
    return skill.owner_user_id is None and skill.visibility == "shared"


async def list_skills(session: AsyncSession, user: dict[str, Any]) -> list[Skill]:
    stmt = select(Skill)
    if not is_admin(user):
        stmt = stmt.where(
            or_(
                Skill.owner_user_id == user["id"],
                and_(
                    Skill.owner_user_id.is_(None),
                    Skill.visibility == "shared",
                    Skill.status == "active",
                ),
            )
        )
    stmt = stmt.order_by(Skill.updated_at.desc(), Skill.name)
    return list((await session.scalars(stmt)).all())


async def require_read(session: AsyncSession, skill_id: str, user: dict[str, Any]) -> Skill:
    skill = await session.get(Skill, skill_id)
    if skill is None or not can_read(skill, user):
        raise SkillError("技能不存在", 404, "not_found")
    return skill


async def require_write(session: AsyncSession, skill_id: str, user: dict[str, Any]) -> Skill:
    skill = await session.get(Skill, skill_id)
    if skill is None or not can_write(skill, user):
        raise SkillError("技能不存在", 404, "not_found")
    return skill


async def find_by_owner_name(
    session: AsyncSession, owner_user_id: int | None, name: str
) -> Skill | None:
    stmt = select(Skill).where(Skill.name == name)
    if owner_user_id is None:
        stmt = stmt.where(Skill.owner_user_id.is_(None))
    else:
        stmt = stmt.where(Skill.owner_user_id == owner_user_id)
    return (await session.scalars(stmt)).first()


async def create_skill(
    session: AsyncSession,
    user: dict[str, Any],
    parsed: ParsedSkill,
    visibility: str = "private",
    replace: bool = False,
) -> Skill:
    if visibility not in VISIBILITIES:
        raise SkillError("visibility 只能是 private/shared")
    if visibility == "shared" and not is_admin(user):
        raise SkillError("只有管理员可以创建共享技能", 403, "forbidden")

    owner = None if visibility == "shared" else user["id"]
    existing = await find_by_owner_name(session, owner, parsed.name)
    if existing is not None:
        if not replace:
            raise SkillError("同名技能已存在", 409, "skill_exists")
        _apply_parsed(existing, parsed)
        await _replace_files(session, existing.id, parsed)
        await session.commit()
        return existing

    now = _now()
    skill = Skill(
        id=str(uuid.uuid4()),
        owner_user_id=owner,
        name=parsed.name,
        title=parsed.title,
        description=parsed.description,
        when_to_use=parsed.when_to_use,
        body=parsed.body,
        frontmatter=parsed.frontmatter,
        visibility=visibility,
        status="active",
        content_hash=parsed.content_hash,
        total_bytes=parsed.total_bytes,
        created_at=now,
        updated_at=now,
    )
    session.add(skill)
    await _replace_files(session, skill.id, parsed)
    await session.commit()
    return skill


async def update_skill(
    session: AsyncSession, skill_id: str, user: dict[str, Any], fields: dict[str, Any]
) -> Skill:
    skill = await require_write(session, skill_id, user)
    allowed = {"title", "description", "when_to_use", "status"}
    for key, value in fields.items():
        if key not in allowed:
            continue
        if not isinstance(value, str):
            raise SkillError(f"{key} 必须是字符串")
        if key == "status" and value not in STATUSES:
            raise SkillError("status 只能是 active/disabled")
        setattr(skill, key, value.strip())
    if not skill.description:
        raise SkillError("description 不能为空")
    skill.updated_at = _now()
    await session.commit()
    return skill


async def delete_skill(session: AsyncSession, skill_id: str, user: dict[str, Any]) -> None:
    skill = await require_write(session, skill_id, user)
    await session.delete(skill)
    await session.commit()


async def publish_skill(session: AsyncSession, skill_id: str, user: dict[str, Any]) -> Skill:
    if not is_admin(user):
        raise SkillError("只有管理员可以发布共享技能", 403, "forbidden")
    source = await require_read(session, skill_id, user)
    if source.owner_user_id is None:
        raise SkillError("该技能已经是共享技能")
    if await find_by_owner_name(session, None, source.name) is not None:
        raise SkillError("共享技能中已存在同名技能", 409, "skill_exists")
    return await _copy_skill(session, source, owner_user_id=None, visibility="shared")


async def fork_skill(session: AsyncSession, skill_id: str, user: dict[str, Any]) -> Skill:
    source = await require_read(session, skill_id, user)
    if not (source.owner_user_id is None and source.visibility == "shared"):
        raise SkillError("只能复制共享技能", 400, "not_shared")
    if source.status != "active":
        raise SkillError("共享技能已停用", 400, "skill_disabled")
    if await find_by_owner_name(session, user["id"], source.name) is not None:
        raise SkillError("你的技能库中已存在同名技能", 409, "skill_exists")
    return await _copy_skill(session, source, owner_user_id=user["id"], visibility="private")


async def _copy_skill(
    session: AsyncSession, source: Skill, owner_user_id: int | None, visibility: str
) -> Skill:
    now = _now()
    copy = Skill(
        id=str(uuid.uuid4()),
        owner_user_id=owner_user_id,
        name=source.name,
        title=source.title,
        description=source.description,
        when_to_use=source.when_to_use,
        body=source.body,
        frontmatter=dict(source.frontmatter or {}),
        visibility=visibility,
        status="active",
        content_hash=source.content_hash,
        total_bytes=source.total_bytes,
        created_at=now,
        updated_at=now,
    )
    session.add(copy)
    for row in await files_for(session, source.id):
        session.add(
            SkillFile(
                id=str(uuid.uuid4()),
                skill_id=copy.id,
                path=row.path,
                content_type=row.content_type,
                content=row.content,
                size=row.size,
            )
        )
    await session.commit()
    return copy


def _apply_parsed(skill: Skill, parsed: ParsedSkill) -> None:
    skill.title = parsed.title
    skill.description = parsed.description
    skill.when_to_use = parsed.when_to_use
    skill.body = parsed.body
    skill.frontmatter = parsed.frontmatter
    skill.content_hash = parsed.content_hash
    skill.total_bytes = parsed.total_bytes
    skill.updated_at = _now()


async def _replace_files(session: AsyncSession, skill_id: str, parsed: ParsedSkill) -> None:
    await session.execute(delete(SkillFile).where(SkillFile.skill_id == skill_id))
    for path, content in parsed.files.items():
        session.add(
            SkillFile(
                id=str(uuid.uuid4()),
                skill_id=skill_id,
                path=path,
                content_type=guess_content_type(path),
                content=content,
                size=len(content),
            )
        )


async def files_for(session: AsyncSession, skill_id: str) -> list[SkillFile]:
    stmt = select(SkillFile).where(SkillFile.skill_id == skill_id).order_by(SkillFile.path)
    return list((await session.scalars(stmt)).all())


async def get_file(session: AsyncSession, skill_id: str, path: str) -> SkillFile | None:
    stmt = select(SkillFile).where(SkillFile.skill_id == skill_id, SkillFile.path == path)
    return (await session.scalars(stmt)).first()


async def resolve_skill_ids(
    session: AsyncSession,
    skill_ids: list[Any],
    user: dict[str, Any],
    settings: Settings,
) -> list[Skill]:
    """校验并去重一次绑定请求；保持用户选择顺序，拒绝重名。"""
    if not isinstance(skill_ids, list):
        raise SkillError("skill_ids 必须是数组")
    if len(skill_ids) > settings.max_session_skills:
        raise SkillError(f"一个会话最多绑定 {settings.max_session_skills} 个技能")
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in skill_ids:
        if not isinstance(raw, str) or not raw.strip():
            raise SkillError("skill_ids 只能包含非空字符串")
        value = raw.strip()
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    if not ordered:
        return []

    rows = list((await session.scalars(select(Skill).where(Skill.id.in_(ordered)))).all())
    by_id = {row.id: row for row in rows}
    result: list[Skill] = []
    names: set[str] = set()
    for skill_id in ordered:
        skill = by_id.get(skill_id)
        if skill is None or not can_bind(skill, user):
            raise SkillError("技能不存在或不可用", 400, "skill_not_available")
        if skill.name in names:
            raise SkillError("同一会话中不能绑定重名技能", 400, "duplicate_skill_name")
        names.add(skill.name)
        result.append(skill)
    return result


async def set_session_skills(session: AsyncSession, session_id: str, skills: list[Skill]) -> None:
    await session.execute(delete(SessionSkill).where(SessionSkill.session_id == session_id))
    for position, skill in enumerate(skills):
        session.add(SessionSkill(session_id=session_id, skill_id=skill.id, position=position))
    await session.commit()


async def get_bound_skills(
    session: AsyncSession,
    session_id: str,
    user: dict[str, Any],
    settings: Settings,
) -> list[Skill]:
    stmt = (
        select(Skill, SessionSkill.position)
        .join(SessionSkill, SessionSkill.skill_id == Skill.id)
        .where(SessionSkill.session_id == session_id)
        .order_by(SessionSkill.position)
    )
    rows = (await session.execute(stmt)).all()
    result = [skill for skill, _ in rows if can_bind(skill, user)]
    return result[: settings.max_session_skills]


async def session_skill_ids(session: AsyncSession, session_id: str) -> list[str]:
    stmt = (
        select(SessionSkill.skill_id)
        .where(SessionSkill.session_id == session_id)
        .order_by(SessionSkill.position)
    )
    return list((await session.scalars(stmt)).all())


def skill_payload(
    skill: Skill,
    user: dict[str, Any],
    *,
    include_body: bool = False,
    files: list[SkillFile] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": skill.id,
        "name": skill.name,
        "title": skill.title,
        "description": skill.description,
        "when_to_use": skill.when_to_use,
        "visibility": skill.visibility,
        "status": skill.status,
        "owned": skill.owner_user_id == user["id"],
        "shared": skill.owner_user_id is None,
        "total_bytes": skill.total_bytes,
        "created_at": skill.created_at.isoformat() if skill.created_at else None,
        "updated_at": skill.updated_at.isoformat() if skill.updated_at else None,
    }
    if include_body:
        data["body"] = skill.body
        data["frontmatter"] = skill.frontmatter
    if files is not None:
        data["files"] = [
            {
                "path": row.path,
                "size": row.size,
                "content_type": row.content_type,
            }
            for row in files
        ]
    return data
