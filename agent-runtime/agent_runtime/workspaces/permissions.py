"""工作区权限与成员服务：owner / editor / viewer 角色模型。

- 所有者由 ``workspaces.user_id`` 隐式表示，成员表只持久化 editor / viewer；
  接口统一把所有者以 ``role="owner"`` 暴露。
- 权限矩阵：
  - viewer：只读工作区、会话、消息、文件与成员列表；
  - editor：在 viewer 之上可创建/继续会话、上传/编辑/删除工作区文件、
    修改会话标题/资源/模型覆盖、取消运行与提交反馈；
  - owner：在 editor 之上可重命名/删除工作区、管理成员；
  - admin：可查看/管理任意工作区成员，但不因此获得工作区文件/会话的隐式访问。
- 非成员（非 admin）统一抛 :class:`WorkspaceNotFound`（404，不泄漏存在性）；
  成员角色不足抛 :class:`WorkspaceForbidden`（403）。
- 共享成员按 ``user_id`` 整数添加；当前没有跨服务用户查询接口，因此不校验
  用户在 Hub Server 是否存在（文档已注明）。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..history import get_session_row
from ..models import Workspace, WorkspaceMember
from .errors import (
    WorkspaceForbidden,
    WorkspaceMemberExists,
    WorkspaceMemberInvalid,
    WorkspaceMemberNotFound,
    WorkspaceNotFound,
    WorkspaceServiceError,
)
from .files import validate_workspace_id

ROLE_OWNER = "owner"
ROLE_EDITOR = "editor"
ROLE_VIEWER = "viewer"
ASSIGNABLE_ROLES = (ROLE_EDITOR, ROLE_VIEWER)
ROLE_RANK = {ROLE_VIEWER: 1, ROLE_EDITOR: 2, ROLE_OWNER: 3}
ADMIN_MEMBER_ROLE = "admin"


@dataclass(frozen=True, slots=True)
class WorkspaceAccess:
    """用户对某工作区的访问上下文：工作区行 + 生效角色。"""

    workspace: Workspace
    role: str

    @property
    def owner_id(self) -> int:
        return self.workspace.user_id

    @property
    def is_owner(self) -> bool:
        return self.role == ROLE_OWNER

    @property
    def can_edit(self) -> bool:
        return ROLE_RANK.get(self.role, 0) >= ROLE_RANK[ROLE_EDITOR]

    @property
    def can_manage(self) -> bool:
        return self.is_owner


def _normalize_workspace_id(workspace_id: str) -> str | None:
    try:
        return validate_workspace_id(workspace_id)
    except WorkspaceServiceError, ValueError:
        return None


async def get_workspace_access(
    session: AsyncSession, workspace_id: str, user_id: int
) -> WorkspaceAccess | None:
    """返回用户的生效角色：所有者优先，其次成员表；无访问返回 None。"""
    normalized = _normalize_workspace_id(workspace_id)
    if normalized is None:
        return None
    row = await session.get(Workspace, normalized)
    if row is None:
        return None
    if row.user_id == user_id:
        return WorkspaceAccess(row, ROLE_OWNER)
    member = await session.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == normalized,
            WorkspaceMember.user_id == user_id,
        )
    )
    if member is None or member.role not in ROLE_RANK:
        return None
    return WorkspaceAccess(row, member.role)


async def require_workspace_access(
    session: AsyncSession,
    workspace_id: str,
    user_id: int,
    *,
    min_role: str = ROLE_VIEWER,
) -> WorkspaceAccess:
    """校验工作区访问与最低角色；无访问 404，角色不足 403。"""
    if min_role not in ROLE_RANK:
        raise ValueError(f"未知工作区角色: {min_role}")
    access = await get_workspace_access(session, workspace_id, user_id)
    if access is None:
        raise WorkspaceNotFound("工作区不存在")
    if ROLE_RANK[access.role] < ROLE_RANK[min_role]:
        raise WorkspaceForbidden("没有该工作区的操作权限")
    return access


async def get_session_access(
    session: AsyncSession,
    session_id: str,
    kind: str,
    user_id: int,
    *,
    min_role: str = ROLE_VIEWER,
) -> tuple[dict[str, Any], WorkspaceAccess] | None:
    """查询会话并按所属工作区校验角色。

    会话不存在、种类不符或无工作区访问返回 None；角色不足抛
    :class:`WorkspaceForbidden`。调用方据此对 None 统一返回 404。
    """
    row = await get_session_row(session_id, session=session)
    if row is None or row["kind"] != kind:
        return None
    try:
        access = await require_workspace_access(
            session, row["workspace_id"], user_id, min_role=min_role
        )
    except WorkspaceNotFound:
        return None
    return row, access


async def resolve_workspace_for_members(
    session: AsyncSession,
    workspace_id: str,
    user_id: int,
    *,
    is_admin: bool = False,
    manage: bool = False,
) -> tuple[Workspace, str]:
    """成员管理端点的工作区解析。

    - 所有者返回 owner；admin 返回 admin（可查看/管理成员）；
    - 普通成员可查看列表，但 ``manage=True`` 时 403；
    - 非成员（非 admin）404，避免泄漏工作区存在性。
    """
    normalized = _normalize_workspace_id(workspace_id)
    row = await session.get(Workspace, normalized) if normalized else None
    if row is None:
        raise WorkspaceNotFound("工作区不存在")
    if row.user_id == user_id:
        return row, ROLE_OWNER
    if is_admin:
        return row, ADMIN_MEMBER_ROLE
    member = await session.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == normalized,
            WorkspaceMember.user_id == user_id,
        )
    )
    if member is None:
        raise WorkspaceNotFound("工作区不存在")
    if manage:
        raise WorkspaceForbidden("只有工作区所有者或管理员可以管理成员")
    return row, member.role


async def list_workspace_members(
    session: AsyncSession, workspace: Workspace
) -> list[dict[str, Any]]:
    """返回成员列表：所有者置顶且显式 role="owner"，随后按加入时间排序。"""
    rows = (
        await session.scalars(
            select(WorkspaceMember)
            .where(WorkspaceMember.workspace_id == workspace.id)
            .order_by(WorkspaceMember.created_at, WorkspaceMember.user_id)
        )
    ).all()
    members: list[dict[str, Any]] = [
        {"user_id": workspace.user_id, "role": ROLE_OWNER, "created_at": workspace.created_at}
    ]
    for row in rows:
        if row.user_id == workspace.user_id:
            continue
        members.append({"user_id": row.user_id, "role": row.role, "created_at": row.created_at})
    return members


def _validate_member_user_id(user_id: int) -> int:
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise WorkspaceMemberInvalid("user_id 必须是正整数")
    return user_id


def _validate_member_role(role: str) -> str:
    if not isinstance(role, str) or role not in ASSIGNABLE_ROLES:
        raise WorkspaceMemberInvalid("role 只能是 editor 或 viewer")
    return role


async def add_workspace_member(
    session: AsyncSession,
    workspace: Workspace,
    member_user_id: int,
    role: str = ROLE_VIEWER,
) -> WorkspaceMember:
    """添加共享成员；重复成员 400，目标为所有者 400。"""
    target_id = _validate_member_user_id(member_user_id)
    cleaned_role = _validate_member_role(role)
    if target_id == workspace.user_id:
        raise WorkspaceMemberInvalid("工作区所有者已是成员，不能重复添加")
    existing = await session.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace.id,
            WorkspaceMember.user_id == target_id,
        )
    )
    if existing is not None:
        raise WorkspaceMemberExists("该用户已是工作区成员")
    row = WorkspaceMember(
        workspace_id=workspace.id,
        user_id=target_id,
        role=cleaned_role,
        created_at=dt.datetime.now(dt.UTC),
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise WorkspaceMemberExists("该用户已是工作区成员") from None
    await session.refresh(row)
    return row


async def remove_workspace_member(
    session: AsyncSession, workspace: Workspace, member_user_id: int
) -> WorkspaceMember:
    """移除共享成员；所有者不可移除，成员不存在 404。"""
    target_id = _validate_member_user_id(member_user_id)
    if target_id == workspace.user_id:
        raise WorkspaceMemberInvalid("不能移除工作区所有者")
    row = await session.scalar(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace.id,
            WorkspaceMember.user_id == target_id,
        )
    )
    if row is None:
        raise WorkspaceMemberNotFound("成员不存在")
    await session.delete(row)
    await session.commit()
    return row


def member_dict(row: WorkspaceMember) -> dict[str, Any]:
    return {"user_id": row.user_id, "role": row.role, "created_at": row.created_at}
