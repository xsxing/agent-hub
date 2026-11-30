"""管理员用户管理：列表、改角色、删除。

router 级依赖统一校验管理员角色（非 admin 一律 403）；自我保护与
"最后一个管理员"保护在服务层实现。业务错误保留 400 + 中文原因。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .auth import get_current_user, require_admin
from .errors import invalid_request, not_found
from .extensions import get_session
from .models import User

router = APIRouter(
    prefix="/api/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin)],
)


def _user_dict(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "role": user.role,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


async def _admin_count(session: AsyncSession) -> int:
    count = await session.scalar(select(func.count()).select_from(User).where(User.role == "admin"))
    return int(count or 0)


async def _is_last_admin(target: User, session: AsyncSession) -> bool:
    # 纵深防御：实际不可达（"另一管理员"存在时目标就不是最后一个；
    # 改/删自己已在前面拦截），保留以防未来新增操作路径。
    return target.role == "admin" and await _admin_count(session) == 1


@router.get("/users")
async def list_users(session: AsyncSession = Depends(get_session)) -> list[dict]:
    users = (await session.scalars(select(User).order_by(User.id))).all()
    return [_user_dict(u) for u in users]


@router.patch("/users/{user_id}/role")
async def change_role(
    user_id: int,
    request: Request,
    me: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    try:
        body = await request.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    role = body.get("role")
    if role not in ("user", "admin"):
        raise invalid_request("role 只能是 user 或 admin")
    target = await session.get(User, user_id)
    if target is None:
        raise not_found("用户不存在")
    if target.id == me.id:
        raise invalid_request("不能修改自己的角色")
    if target.role == "admin" and role == "user" and await _is_last_admin(target, session):
        raise invalid_request("至少保留一个管理员")
    target.role = role
    await session.commit()
    return _user_dict(target)


@router.delete("/users/{user_id}")
async def delete_user(
    user_id: int,
    me: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    target = await session.get(User, user_id)
    if target is None:
        raise not_found("用户不存在")
    if target.id == me.id:
        raise invalid_request("不能删除自己")
    if await _is_last_admin(target, session):
        raise invalid_request("至少保留一个管理员")
    await session.delete(target)
    await session.commit()
    return {"deleted": user_id}
