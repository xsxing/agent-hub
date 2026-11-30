"""知识库数据访问与权限：CRUD、共享发布、会话绑定（全异步）。"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..framework.config import Settings
from .models import (
    KB_VECTOR_DIM,
    KbChunk,
    KbDocument,
    KnowledgeBase,
    SessionKnowledgeBase,
)

VISIBILITIES = ("private", "shared")
STATUSES = ("active", "disabled")


class KnowledgeError(Exception):
    """知识库操作失败；``status`` / ``code`` 供接口层映射。"""

    def __init__(self, message: str, status: int = 400, code: str = "invalid_knowledge"):
        super().__init__(message)
        self.status = status
        self.code = code


def is_admin(user: dict[str, Any]) -> bool:
    return user.get("role") == "admin"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def can_read(kb: KnowledgeBase, user: dict[str, Any]) -> bool:
    if is_admin(user):
        return True
    if kb.owner_user_id == user["id"]:
        return True
    return kb.owner_user_id is None and kb.visibility == "shared" and kb.status == "active"


def can_write(kb: KnowledgeBase, user: dict[str, Any]) -> bool:
    return is_admin(user) or kb.owner_user_id == user["id"]


def can_bind(kb: KnowledgeBase, user: dict[str, Any]) -> bool:
    if kb.status != "active":
        return False
    if kb.owner_user_id == user["id"]:
        return True
    return kb.owner_user_id is None and kb.visibility == "shared"


async def list_kbs(session: AsyncSession, user: dict[str, Any]) -> list[KnowledgeBase]:
    stmt = select(KnowledgeBase)
    if not is_admin(user):
        stmt = stmt.where(
            or_(
                KnowledgeBase.owner_user_id == user["id"],
                and_(
                    KnowledgeBase.owner_user_id.is_(None),
                    KnowledgeBase.visibility == "shared",
                    KnowledgeBase.status == "active",
                ),
            )
        )
    stmt = stmt.order_by(KnowledgeBase.updated_at.desc(), KnowledgeBase.name)
    return list((await session.scalars(stmt)).all())


async def require_read(session: AsyncSession, kb_id: str, user: dict[str, Any]) -> KnowledgeBase:
    kb = await session.get(KnowledgeBase, kb_id)
    if kb is None or not can_read(kb, user):
        raise KnowledgeError("知识库不存在", 404, "not_found")
    return kb


async def require_write(session: AsyncSession, kb_id: str, user: dict[str, Any]) -> KnowledgeBase:
    kb = await session.get(KnowledgeBase, kb_id)
    if kb is None or not can_write(kb, user):
        raise KnowledgeError("知识库不存在", 404, "not_found")
    return kb


async def find_by_owner_name(
    session: AsyncSession, owner_user_id: int | None, name: str
) -> KnowledgeBase | None:
    stmt = select(KnowledgeBase).where(KnowledgeBase.name == name)
    if owner_user_id is None:
        stmt = stmt.where(KnowledgeBase.owner_user_id.is_(None))
    else:
        stmt = stmt.where(KnowledgeBase.owner_user_id == owner_user_id)
    return (await session.scalars(stmt)).first()


async def create_kb(
    session: AsyncSession,
    user: dict[str, Any],
    name: str,
    description: str,
    visibility: str,
    settings: Settings,
) -> KnowledgeBase:
    name = (name or "").strip()
    description = (description or "").strip()
    if not name or len(name) > 100:
        raise KnowledgeError("知识库名称不能为空且不超过 100 字符")
    if len(description) > 1000:
        raise KnowledgeError("知识库描述不能超过 1000 字符")
    if visibility not in VISIBILITIES:
        raise KnowledgeError("visibility 只能是 private/shared")
    if visibility == "shared" and not is_admin(user):
        raise KnowledgeError("只有管理员可以创建共享知识库", 403, "forbidden")

    owner = None if visibility == "shared" else user["id"]
    if await find_by_owner_name(session, owner, name) is not None:
        raise KnowledgeError("同名知识库已存在", 409, "knowledge_exists")

    now = _now()
    kb = KnowledgeBase(
        id=str(uuid.uuid4()),
        owner_user_id=owner,
        name=name,
        description=description,
        visibility=visibility,
        status="active",
        embedding_model=settings.embedding_model,
        embedding_dim=KB_VECTOR_DIM,
        created_at=now,
        updated_at=now,
    )
    session.add(kb)
    await session.commit()
    return kb


async def update_kb(
    session: AsyncSession, kb_id: str, user: dict[str, Any], fields: dict[str, Any]
) -> KnowledgeBase:
    kb = await require_write(session, kb_id, user)
    allowed = {"name", "description", "status"}
    for key, value in fields.items():
        if key not in allowed:
            continue
        if not isinstance(value, str):
            raise KnowledgeError(f"{key} 必须是字符串")
        value = value.strip()
        if key == "name":
            if not value or len(value) > 100:
                raise KnowledgeError("知识库名称不能为空且不超过 100 字符")
            existing = await find_by_owner_name(session, kb.owner_user_id, value)
            if existing is not None and existing.id != kb.id:
                raise KnowledgeError("同名知识库已存在", 409, "knowledge_exists")
            kb.name = value
        elif key == "description":
            if len(value) > 1000:
                raise KnowledgeError("知识库描述不能超过 1000 字符")
            kb.description = value
        elif key == "status":
            if value not in STATUSES:
                raise KnowledgeError("status 只能是 active/disabled")
            kb.status = value
    kb.updated_at = _now()
    await session.commit()
    return kb


async def delete_kb(session: AsyncSession, kb_id: str, user: dict[str, Any]) -> None:
    kb = await require_write(session, kb_id, user)
    await session.delete(kb)
    await session.commit()


async def publish_kb(session: AsyncSession, kb_id: str, user: dict[str, Any]) -> KnowledgeBase:
    """管理员把私有知识库转为共享（保留文档/切块，转移所有权）。"""
    if not is_admin(user):
        raise KnowledgeError("只有管理员可以发布共享知识库", 403, "forbidden")
    kb = await require_read(session, kb_id, user)
    if kb.owner_user_id is None:
        raise KnowledgeError("该知识库已经是共享知识库")
    if await find_by_owner_name(session, None, kb.name) is not None:
        raise KnowledgeError("共享知识库中已存在同名知识库", 409, "knowledge_exists")
    kb.owner_user_id = None
    kb.visibility = "shared"
    kb.status = "active"
    kb.updated_at = _now()
    await session.commit()
    return kb


async def resolve_kb_ids(
    session: AsyncSession,
    kb_ids: list[Any],
    user: dict[str, Any],
    settings: Settings,
) -> list[KnowledgeBase]:
    """校验并去重一次会话绑定；保持用户选择顺序。"""
    if not isinstance(kb_ids, list):
        raise KnowledgeError("kb_ids 必须是数组")
    if len(kb_ids) > settings.max_session_kbs:
        raise KnowledgeError(f"一个会话最多绑定 {settings.max_session_kbs} 个知识库")
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in kb_ids:
        if not isinstance(raw, str) or not raw.strip():
            raise KnowledgeError("kb_ids 只能包含非空字符串")
        value = raw.strip()
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    if not ordered:
        return []

    rows = list(
        (await session.scalars(select(KnowledgeBase).where(KnowledgeBase.id.in_(ordered)))).all()
    )
    by_id = {row.id: row for row in rows}
    result: list[KnowledgeBase] = []
    for kb_id in ordered:
        kb = by_id.get(kb_id)
        if kb is None or not can_bind(kb, user):
            raise KnowledgeError("知识库不存在或不可用", 400, "knowledge_not_available")
        result.append(kb)
    return result


async def resolve_readable_kb_ids(
    session: AsyncSession, kb_ids: list[Any], user: dict[str, Any]
) -> list[KnowledgeBase]:
    """校验并去重一组只读检索目标；保持用户选择顺序。

    与 :func:`resolve_kb_ids` 的区别：直接检索只要求 ``can_read``，
    管理员因此可以检索任意用户的私有知识库。
    """
    if not isinstance(kb_ids, list):
        raise KnowledgeError("kb_ids 必须是数组")
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in kb_ids:
        if not isinstance(raw, str) or not raw.strip():
            raise KnowledgeError("kb_ids 只能包含非空字符串")
        value = raw.strip()
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    if not ordered:
        return []

    rows = list(
        (await session.scalars(select(KnowledgeBase).where(KnowledgeBase.id.in_(ordered)))).all()
    )
    by_id = {row.id: row for row in rows}
    result: list[KnowledgeBase] = []
    for kb_id in ordered:
        kb = by_id.get(kb_id)
        if kb is None or not can_read(kb, user):
            raise KnowledgeError("知识库不存在或不可用", 400, "knowledge_not_available")
        result.append(kb)
    return result


async def set_session_kbs(session: AsyncSession, session_id: str, kbs: list[KnowledgeBase]) -> None:
    await session.execute(
        delete(SessionKnowledgeBase).where(SessionKnowledgeBase.session_id == session_id)
    )
    for position, kb in enumerate(kbs):
        session.add(SessionKnowledgeBase(session_id=session_id, kb_id=kb.id, position=position))
    await session.commit()


async def get_bound_kbs(
    session: AsyncSession,
    session_id: str,
    user: dict[str, Any],
    settings: Settings,
) -> list[KnowledgeBase]:
    stmt = (
        select(KnowledgeBase, SessionKnowledgeBase.position)
        .join(
            SessionKnowledgeBase,
            SessionKnowledgeBase.kb_id == KnowledgeBase.id,
        )
        .where(SessionKnowledgeBase.session_id == session_id)
        .order_by(SessionKnowledgeBase.position)
    )
    rows = (await session.execute(stmt)).all()
    result = [kb for kb, _ in rows if can_bind(kb, user)]
    return result[: settings.max_session_kbs]


async def session_kb_ids(session: AsyncSession, session_id: str) -> list[str]:
    stmt = (
        select(SessionKnowledgeBase.kb_id)
        .where(SessionKnowledgeBase.session_id == session_id)
        .order_by(SessionKnowledgeBase.position)
    )
    return list((await session.scalars(stmt)).all())


def kb_payload(
    kb: KnowledgeBase,
    user: dict[str, Any],
    *,
    documents: list[KbDocument] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": kb.id,
        "name": kb.name,
        "description": kb.description,
        "visibility": kb.visibility,
        "status": kb.status,
        "owned": kb.owner_user_id == user["id"],
        "shared": kb.owner_user_id is None,
        "embedding_model": kb.embedding_model,
        "embedding_dim": kb.embedding_dim,
        "created_at": kb.created_at.isoformat() if kb.created_at else None,
        "updated_at": kb.updated_at.isoformat() if kb.updated_at else None,
    }
    if documents is not None:
        data["documents"] = [document_payload(doc) for doc in documents]
        data["document_count"] = len(documents)
    return data


def document_payload(doc: KbDocument) -> dict[str, Any]:
    return {
        "id": doc.id,
        "filename": doc.filename,
        "size": doc.size,
        "status": doc.status,
        "error": doc.error,
        "chunk_count": doc.chunk_count,
        "created_at": doc.created_at.isoformat() if doc.created_at else None,
        "updated_at": doc.updated_at.isoformat() if doc.updated_at else None,
    }


async def documents_for(session: AsyncSession, kb_id: str) -> list[KbDocument]:
    stmt = (
        select(KbDocument).where(KbDocument.kb_id == kb_id).order_by(KbDocument.created_at.desc())
    )
    return list((await session.scalars(stmt)).all())


async def chunks_for(session: AsyncSession, document_id: str) -> list[KbChunk]:
    stmt = select(KbChunk).where(KbChunk.document_id == document_id).order_by(KbChunk.seq)
    return list((await session.scalars(stmt)).all())


async def get_document(session: AsyncSession, kb_id: str, document_id: str) -> KbDocument | None:
    stmt = select(KbDocument).where(KbDocument.id == document_id, KbDocument.kb_id == kb_id)
    return (await session.scalars(stmt)).first()
