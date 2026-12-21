"""审计日志服务：记录治理操作与管理员过滤查询。

``detail`` 只存结构化元数据，禁止写入密钥、令牌明文或哈希；调用方负责
传入安全字段。记录与业务写入通常各自提交（业务服务先提交，再写审计），
保证审计失败不掩盖已完成的业务结果，但日志写入本身使用独立事务。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import AuditLog

ACTOR_TYPES = ("user", "api_key", "system")
DEFAULT_LIMIT = 50
MAX_LIMIT = 200


def record_audit(
    session: AsyncSession,
    *,
    action: str,
    resource_type: str,
    user_id: int | None = None,
    actor_type: str = "user",
    resource_id: str | int | None = None,
    detail: dict[str, Any] | None = None,
) -> AuditLog:
    """向当前会话添加一条审计记录（不提交，调用方 commit）。"""
    if actor_type not in ACTOR_TYPES:
        raise ValueError(f"actor_type 只能是 {ACTOR_TYPES} 之一")
    row = AuditLog(
        user_id=user_id,
        actor_type=actor_type,
        action=action,
        resource_type=resource_type,
        resource_id=None if resource_id is None else str(resource_id),
        detail=dict(detail or {}),
        created_at=dt.datetime.now(dt.UTC),
    )
    session.add(row)
    return row


def audit_log_dict(row: AuditLog) -> dict[str, Any]:
    return {
        "id": row.id,
        "user_id": row.user_id,
        "actor_type": row.actor_type,
        "action": row.action,
        "resource_type": row.resource_type,
        "resource_id": row.resource_id,
        "detail": row.detail or {},
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def list_audit_logs(
    session: AsyncSession,
    *,
    user_id: int | None = None,
    actor_type: str | None = None,
    action: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    start: dt.datetime | None = None,
    end: dt.datetime | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """按过滤条件返回 (日志列表, 总数)；按 created_at/id 倒序。"""
    conditions: list[Any] = []
    if user_id is not None:
        conditions.append(AuditLog.user_id == user_id)
    if actor_type:
        conditions.append(AuditLog.actor_type == actor_type)
    if action:
        conditions.append(AuditLog.action == action)
    if resource_type:
        conditions.append(AuditLog.resource_type == resource_type)
    if resource_id:
        conditions.append(AuditLog.resource_id == resource_id)
    if start is not None:
        conditions.append(AuditLog.created_at >= start)
    if end is not None:
        conditions.append(AuditLog.created_at < end)

    total = int(
        await session.scalar(select(func.count()).select_from(AuditLog).where(*conditions)) or 0
    )
    stmt = (
        select(AuditLog)
        .where(*conditions)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = (await session.scalars(stmt)).all()
    return [audit_log_dict(row) for row in rows], total
