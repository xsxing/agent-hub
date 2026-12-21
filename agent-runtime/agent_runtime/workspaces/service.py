"""工作区服务：默认工作区、CRUD、所有权校验与删除级联。

并发安全（design D2/D4）：
- 默认工作区依赖部分唯一索引 ``uq_workspaces_default_per_user``，插入使用
  ``ON CONFLICT DO NOTHING``；多个 worker 同时创建时只有一个成功，其余重查。
- 删除在一个事务内删工作区行（FK CASCADE 带走会话与子表），提交后再删目录与
  LangGraph thread；thread 清理是 best-effort，失败只记录日志。
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import shutil
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from ..models import ChatSession, Workspace, WorkspaceMember
from .errors import (
    DefaultWorkspaceUndeletable,
    WorkspaceConfirmMismatch,
    WorkspaceNameConflict,
    WorkspaceNameInvalid,
    WorkspaceNotFound,
    WorkspacePathInvalid,
    WorkspaceServiceError,
)
from .files import (
    PASTED_DIRNAME,
    remove_workspace_dir,
    usage,
    validate_filename,
    validate_workspace_id,
    workspace_path,
)
from .permissions import ROLE_OWNER, require_workspace_access

logger = logging.getLogger(__name__)

DEFAULT_WORKSPACE_NAME = "默认工作区"
MAX_WORKSPACE_NAME_LENGTH = 100


def _clean_name(name: str) -> str:
    """去首尾空白并校验长度；名称不是身份，允许修改。"""
    if not isinstance(name, str):
        raise WorkspaceNameInvalid("工作区名称必须是字符串")
    cleaned = name.strip()
    if not cleaned:
        raise WorkspaceNameInvalid("工作区名称不能为空")
    if len(cleaned) > MAX_WORKSPACE_NAME_LENGTH:
        raise WorkspaceNameInvalid(f"工作区名称不能超过 {MAX_WORKSPACE_NAME_LENGTH} 个字符")
    return cleaned


def workspace_dict(row: Workspace, *, role: str = ROLE_OWNER) -> dict[str, Any]:
    """ORM 行转接口 dict（时间保持 datetime，由 FastAPI 序列化为 ISO）。"""
    return {
        "id": row.id,
        "user_id": row.user_id,
        "name": row.name,
        "is_default": bool(row.is_default),
        "role": role,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


async def _get_default(user_id: int, session: AsyncSession) -> Workspace | None:
    stmt = select(Workspace).where(Workspace.user_id == user_id, Workspace.is_default.is_(True))
    return (await session.scalars(stmt)).first()


async def _name_exists(
    user_id: int, name: str, session: AsyncSession, *, exclude_id: str | None = None
) -> bool:
    stmt = select(Workspace.id).where(
        Workspace.user_id == user_id, func.lower(Workspace.name) == name.lower()
    )
    if exclude_id is not None:
        stmt = stmt.where(Workspace.id != exclude_id)
    return (await session.scalar(stmt)) is not None


async def _available_default_name(user_id: int, session: AsyncSession) -> str:
    """默认工作区名称：``默认工作区``，用户已占用时追加数字后缀（大小写不敏感）。"""
    used = {
        name.lower()
        for name in (
            await session.scalars(select(Workspace.name).where(Workspace.user_id == user_id))
        ).all()
    }
    candidate = DEFAULT_WORKSPACE_NAME
    suffix = 2
    while candidate.lower() in used:
        candidate = f"{DEFAULT_WORKSPACE_NAME} {suffix}"
        suffix += 1
    return candidate


async def ensure_default_workspace(user_id: int, session: AsyncSession) -> Workspace:
    """返回用户的默认工作区；不存在时并发安全地创建。

    ``ON CONFLICT DO NOTHING`` 不带目标，可同时吞掉默认工作区部分唯一索引与
    ``(user_id, name)`` 唯一约束的冲突；随后重查。名称冲突但默认工作区仍不存在
    时换一个名称重试。
    """
    row = await _get_default(user_id, session)
    if row is not None:
        return row
    for _attempt in range(8):
        name = await _available_default_name(user_id, session)
        await session.execute(
            pg_insert(Workspace)
            .values(
                id=str(uuid.uuid4()),
                user_id=user_id,
                name=name,
                is_default=True,
            )
            .on_conflict_do_nothing()
        )
        await session.commit()
        row = await _get_default(user_id, session)
        if row is not None:
            return row
    raise WorkspaceNameConflict("无法创建默认工作区，请稍后重试")


async def ensure_default_workspace_id(user_id: int, session: AsyncSession) -> str:
    """便捷函数：返回默认工作区 id。"""
    row = await ensure_default_workspace(user_id, session)
    return row.id


async def get_owned_workspace(
    session: AsyncSession, workspace_id: str, user_id: int
) -> Workspace | None:
    """按 id 与所有者查工作区；不存在或跨用户统一返回 None。"""
    try:
        validate_workspace_id(workspace_id)
    except WorkspaceServiceError, ValueError:
        return None
    stmt = select(Workspace).where(Workspace.id == workspace_id, Workspace.user_id == user_id)
    return (await session.scalars(stmt)).first()


async def require_owned_workspace(
    session: AsyncSession, workspace_id: str, user_id: int
) -> Workspace:
    row = await get_owned_workspace(session, workspace_id, user_id)
    if row is None:
        raise WorkspaceNotFound("工作区不存在")
    return row


async def list_workspaces(
    user_id: int, session: AsyncSession, *, root: str | Path
) -> list[dict[str, Any]]:
    """列出用户可访问的工作区（自有 + 共享），含角色、会话数与文件用量。

    首次调用仍懒创建当前用户自己的默认工作区；共享工作区不参与默认工作区
    唯一性约束。文件用量按工作区所有者目录统计。
    """
    await ensure_default_workspace(user_id, session)
    access_rows = (
        await session.execute(
            select(Workspace, WorkspaceMember.role)
            .outerjoin(
                WorkspaceMember,
                and_(
                    WorkspaceMember.workspace_id == Workspace.id,
                    WorkspaceMember.user_id == user_id,
                ),
            )
            .where(or_(Workspace.user_id == user_id, WorkspaceMember.user_id == user_id))
        )
    ).all()
    accessible: list[tuple[Workspace, str]] = []
    seen_ids: set[str] = set()
    for row, member_role in access_rows:
        if row.id in seen_ids:
            continue
        if row.user_id == user_id:
            role = ROLE_OWNER
        elif member_role:
            role = str(member_role)
        else:
            continue
        seen_ids.add(row.id)
        accessible.append((row, role))
    accessible.sort(
        key=lambda pair: (
            0 if pair[0].user_id == user_id else 1,
            0 if pair[0].is_default else 1,
            pair[0].created_at,
            pair[0].id,
        )
    )
    rows = [pair[0] for pair in accessible]
    counts: dict[str, int] = {}
    if rows:
        counts = {
            workspace_id: int(count)
            for workspace_id, count in (
                await session.execute(
                    select(ChatSession.workspace_id, func.count())
                    .where(ChatSession.workspace_id.in_([row.id for row in rows]))
                    .group_by(ChatSession.workspace_id)
                )
            ).all()
        }
    result: list[dict[str, Any]] = []
    for row, role in accessible:
        items = workspace_dict(row, role=role)
        items["session_count"] = counts.get(row.id, 0)
        base = workspace_path(root, row.user_id, row.id)
        bytes_used, file_count = await run_in_threadpool(usage, base)
        items["bytes"] = bytes_used
        items["file_count"] = file_count
        result.append(items)
    return result


async def create_workspace(user_id: int, name: str, session: AsyncSession) -> dict[str, Any]:
    """创建工作区；名称在用户范围内大小写不敏感唯一。"""
    cleaned = _clean_name(name)
    if await _name_exists(user_id, cleaned, session):
        raise WorkspaceNameConflict(f"工作区名称已存在: {cleaned}")
    row = Workspace(id=str(uuid.uuid4()), user_id=user_id, name=cleaned, is_default=False)
    session.add(row)
    try:
        await session.commit()
    except Exception:
        await session.rollback()
        if await _name_exists(user_id, cleaned, session):
            raise WorkspaceNameConflict(f"工作区名称已存在: {cleaned}") from None
        raise
    return workspace_dict(row)


async def rename_workspace(
    user_id: int, workspace_id: str, name: str, session: AsyncSession
) -> dict[str, Any]:
    """重命名工作区（仅所有者）；默认工作区也允许改名。"""
    access = await require_workspace_access(session, workspace_id, user_id, min_role=ROLE_OWNER)
    row = access.workspace
    cleaned = _clean_name(name)
    if await _name_exists(row.user_id, cleaned, session, exclude_id=row.id):
        raise WorkspaceNameConflict(f"工作区名称已存在: {cleaned}")
    row.name = cleaned
    row.updated_at = dt.datetime.now(dt.UTC)
    try:
        await session.commit()
    except Exception:
        await session.rollback()
        if await _name_exists(row.user_id, cleaned, session, exclude_id=workspace_id):
            raise WorkspaceNameConflict(f"工作区名称已存在: {cleaned}") from None
        raise
    return workspace_dict(row)


def copy_pasted_attachments(
    root: str | Path,
    user_id: int,
    source_workspace_id: str,
    target_workspace_id: str,
    session_id: str,
    *,
    target_user_id: int | None = None,
) -> bool:
    """把 ``pasted/<session_id>/`` 从源工作区复制到目标工作区。

    路径保持不变，消息历史中的 ``@pasted/<session_id>/...`` 无需重写。
    ``user_id`` 是源工作区所有者目录；跨工作区共享时目标工作区可能属于
    另一位用户，由 ``target_user_id`` 指定（缺省同源所有者）。
    没有附件目录时返回 False（移动行为不变）。复制先落到目标工作区的临时
    目录，成功后才原子替换目标目录；任何失败都清理临时目录并抛错，避免
    留下半迁移状态。
    """
    validate_filename(session_id)
    source_base = workspace_path(root, user_id, source_workspace_id)
    target_base = workspace_path(
        root, user_id if target_user_id is None else target_user_id, target_workspace_id
    )
    source = source_base / PASTED_DIRNAME / session_id
    if not source.exists():
        return False
    if source.is_symlink() or not source.is_dir():
        raise WorkspacePathInvalid(f"粘贴附件目录不合法: {session_id}")

    target_parent = target_base / PASTED_DIRNAME
    target = target_parent / session_id
    token = uuid.uuid4().hex
    temp = target_parent / f".paste-move-{token}"
    backup: Path | None = None
    try:
        target_parent.mkdir(parents=True, exist_ok=True)
        # symlinks=True：复制链接本身，不跟随到工作区外读取内容。
        shutil.copytree(source, temp, symlinks=True)
        if target.exists() or target.is_symlink():
            backup = target_parent / f".paste-move-old-{token}"
            os.replace(target, backup)
        try:
            os.replace(temp, target)
        except Exception:
            # 恢复被替换的旧目录，保证目标工作区回到复制前状态。
            if backup is not None and not target.exists() and not target.is_symlink():
                try:
                    os.replace(backup, target)
                    backup = None
                except OSError:
                    logger.error("恢复粘贴附件旧目录失败，保留备份: %s", backup)
            raise
    except WorkspacePathInvalid:
        raise
    except Exception as exc:  # noqa: BLE001 - 统一转成可读业务错误
        shutil.rmtree(temp, ignore_errors=True)
        raise WorkspacePathInvalid(f"复制粘贴附件失败: {exc}") from exc
    finally:
        shutil.rmtree(temp, ignore_errors=True)
        if backup is not None and target.exists():
            shutil.rmtree(backup, ignore_errors=True)
    return True


async def _delete_threads(
    saver: Any | None,
    session_factory: Any,
    thread_ids: Iterable[str],
) -> None:
    """删除 LangGraph thread；优先 saver API，否则按 thread_id 删 checkpoint 表。"""
    for thread_id in thread_ids:
        if not thread_id:
            continue
        deleted = False
        if saver is not None and hasattr(saver, "adelete_thread"):
            try:
                await saver.adelete_thread(thread_id)
                deleted = True
            except Exception as exc:  # noqa: BLE001 - best-effort，保留清理兜底
                logger.warning(
                    "删除 LangGraph thread 失败 thread_id=%s (%s)", thread_id, type(exc).__name__
                )
        if deleted:
            continue
        try:
            async with session_factory() as db:
                for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                    await db.execute(
                        text(f"DELETE FROM {table} WHERE thread_id = :thread_id"),
                        {"thread_id": thread_id},
                    )
                await db.commit()
        except Exception as exc:  # noqa: BLE001 - 表缺失/清理失败都不影响删除结果
            logger.warning(
                "按 thread_id 清理 checkpoint 失败 thread_id=%s (%s)",
                thread_id,
                type(exc).__name__,
            )


async def delete_workspace(
    user_id: int,
    workspace_id: str,
    confirm_name: str | None,
    session: AsyncSession,
    *,
    root: str | Path,
    saver: Any | None = None,
    session_factory: Any | None = None,
) -> dict[str, int]:
    """永久删除工作区（仅所有者），返回 ``{"sessions": n, "files": m}``。

    顺序：校验 -> 统计 -> 事务内删行（CASCADE）-> 删目录 -> 删 LangGraph thread。
    目录/thread 删除失败只记录日志，留下可被清理脚本回收的孤儿。
    """
    access = await require_workspace_access(session, workspace_id, user_id, min_role=ROLE_OWNER)
    row = access.workspace
    owner_id = row.user_id
    if row.is_default:
        raise DefaultWorkspaceUndeletable("默认工作区不可删除")
    expected = (confirm_name or "").strip()
    if expected != row.name:
        raise WorkspaceConfirmMismatch("确认名称与工作区名称不一致")

    session_count = int(
        await session.scalar(
            select(func.count())
            .select_from(ChatSession)
            .where(ChatSession.workspace_id == workspace_id)
        )
        or 0
    )
    thread_ids = [
        thread_id
        for thread_id in (
            await session.scalars(
                select(ChatSession.langgraph_thread_id).where(
                    ChatSession.workspace_id == workspace_id,
                    ChatSession.langgraph_thread_id.is_not(None),
                )
            )
        ).all()
        if thread_id
    ]
    base = workspace_path(root, owner_id, workspace_id)
    _bytes_used, file_count = await run_in_threadpool(usage, base)

    await session.delete(row)
    await session.commit()

    try:
        await run_in_threadpool(remove_workspace_dir, root, owner_id, workspace_id)
    except Exception as exc:  # noqa: BLE001 - 目录删除失败不改变数据库结果
        logger.warning("删除工作区目录失败 workspace_id=%s (%s)", workspace_id, type(exc).__name__)

    if session_factory is not None:
        await _delete_threads(saver, session_factory, thread_ids)

    return {"sessions": session_count, "files": file_count}
