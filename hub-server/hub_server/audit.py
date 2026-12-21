"""Hub Server 审计日志：治理操作记录与管理员过滤查询。

``detail`` 只保存结构化元数据，禁止包含 API Key 明文或密文；查询端点挂在
``/api/admin/audit-logs``，由路由级 ``require_admin`` 保护。
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .auth import require_admin
from .errors import invalid_request
from .extensions import get_session
from .models import AuditLog

ACTOR_TYPES = ("user", "api_key", "system")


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


def _parse_optional_time(raw: str | None) -> dt.datetime | None:
    if raw is None or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        raise invalid_request("时间参数必须是 ISO 8601 格式") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC)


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
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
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
    rows = (
        await session.scalars(
            select(AuditLog)
            .where(*conditions)
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return [audit_log_dict(row) for row in rows], total


router = APIRouter(
    prefix="/api/admin",
    tags=["audit"],
    dependencies=[Depends(require_admin)],
)


@router.get("/audit-logs")
async def audit_logs(
    user_id: int | None = Query(default=None),
    actor_type: str | None = Query(default=None),
    action: str | None = Query(default=None),
    resource_type: str | None = Query(default=None),
    resource_id: str | None = Query(default=None),
    start: str | None = Query(default=None, alias="from"),
    end: str | None = Query(default=None, alias="to"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if actor_type is not None and actor_type not in ACTOR_TYPES:
        raise invalid_request("actor_type 只能是 user/api_key/system")
    start_at = _parse_optional_time(start)
    end_at = _parse_optional_time(end)
    if start_at is not None and end_at is not None and end_at <= start_at:
        raise invalid_request("to 必须晚于 from")
    logs, total = await list_audit_logs(
        session,
        user_id=user_id,
        actor_type=actor_type,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        start=start_at,
        end=end_at,
        limit=limit,
        offset=offset,
    )
    return {"logs": logs, "total": total}
