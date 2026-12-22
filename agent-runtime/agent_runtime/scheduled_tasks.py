"""定时任务与运行记录：CRUD、到期任务原子领取与结果落库。

触发时间按 UTC 计算；任务行保存创建/更新时的加密用户令牌，后台 worker 在
运行前解密并重新向 Hub Server 校验用户（令牌过期时标记 ``token_expired``）。
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .cron import CronError, CronExpression
from .models import ScheduledTask, ScheduledTaskRun

TASK_RUN_STATUSES = ("queued", "running", "completed", "error", "cancelled")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _iso(value: dt.datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def validate_cron(expression: str, now: dt.datetime | None = None) -> tuple[str, dt.datetime]:
    """校验语法与可触发性，返回 (规范化表达式, 下一次 UTC 触发时间)。"""
    cron = CronExpression.parse(expression)
    next_at = cron.next_after(now or _now())
    return cron.expression, next_at


def task_payload(task: ScheduledTask) -> dict[str, Any]:
    return {
        "id": task.id,
        "user_id": task.user_id,
        "agent": task.agent,
        "workspace_id": task.workspace_id,
        "name": task.name,
        "message": task.message,
        # 兼容以 prompt 命名创建/读取的调用方
        "prompt": task.message,
        "cron_expression": task.cron_expression,
        "enabled": bool(task.enabled),
        "next_run_at": _iso(task.next_run_at),
        "last_run_at": _iso(task.last_run_at),
        "last_status": task.last_status,
        "last_error": task.last_error,
        "created_at": _iso(task.created_at),
        "updated_at": _iso(task.updated_at),
    }


def run_payload(run: ScheduledTaskRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "task_id": run.task_id,
        "run_id": run.run_id,
        "status": run.status,
        "result": run.result,
        "error": run.error,
        "created_at": _iso(run.created_at),
        "started_at": _iso(run.started_at),
        "finished_at": _iso(run.finished_at),
    }


async def create_task(
    session: AsyncSession,
    *,
    user_id: int,
    agent: str,
    workspace_id: str | None,
    name: str,
    message: str,
    cron_expression: str,
    enabled: bool,
    encrypted_token: str | None,
    encrypted_refresh_token: str | None = None,
    now: dt.datetime | None = None,
) -> ScheduledTask:
    now = now or _now()
    normalized, next_at = validate_cron(cron_expression, now)
    task = ScheduledTask(
        id=str(uuid.uuid4()),
        user_id=user_id,
        agent=agent,
        workspace_id=workspace_id,
        name=name,
        message=message,
        cron_expression=normalized,
        enabled=enabled,
        encrypted_token=encrypted_token,
        encrypted_refresh_token=encrypted_refresh_token,
        next_run_at=next_at if enabled else None,
        created_at=now,
        updated_at=now,
    )
    session.add(task)
    await session.commit()
    return task


async def list_tasks(session: AsyncSession, user_id: int) -> list[ScheduledTask]:
    return list(
        (
            await session.scalars(
                select(ScheduledTask)
                .where(ScheduledTask.user_id == user_id)
                .order_by(ScheduledTask.created_at.desc(), ScheduledTask.id.desc())
            )
        ).all()
    )


async def get_owned_task(session: AsyncSession, task_id: str, user_id: int) -> ScheduledTask | None:
    return await session.scalar(
        select(ScheduledTask).where(ScheduledTask.id == task_id, ScheduledTask.user_id == user_id)
    )


async def update_task(
    session: AsyncSession,
    task: ScheduledTask,
    changes: dict[str, Any],
    *,
    encrypted_token: str | None = None,
    encrypted_refresh_token: str | None = None,
    now: dt.datetime | None = None,
) -> ScheduledTask:
    """按字段更新任务；cron/启用状态变化时重算 ``next_run_at``。"""
    now = now or _now()
    cron_changed = False
    if "cron_expression" in changes:
        normalized, _ = validate_cron(changes["cron_expression"], now)
        changes["cron_expression"] = normalized
        cron_changed = True
    if "name" in changes:
        task.name = changes["name"]
    if "message" in changes:
        task.message = changes["message"]
    if "agent" in changes:
        task.agent = changes["agent"]
    if "workspace_id" in changes:
        task.workspace_id = changes["workspace_id"]
    if cron_changed:
        task.cron_expression = changes["cron_expression"]

    was_enabled = bool(task.enabled)
    if "enabled" in changes:
        task.enabled = bool(changes["enabled"])

    if not task.enabled:
        task.next_run_at = None
    elif cron_changed or not was_enabled or task.next_run_at is None:
        # 重新启用或修改 cron 后从当前时间重新起算，避免补跑历史触发点。
        task.next_run_at = CronExpression.parse(task.cron_expression).next_after(now)
    if encrypted_token is not None:
        task.encrypted_token = encrypted_token
    if encrypted_refresh_token is not None:
        task.encrypted_refresh_token = encrypted_refresh_token
    task.updated_at = now
    await session.commit()
    return task


async def delete_task(session: AsyncSession, task: ScheduledTask) -> None:
    await session.delete(task)
    await session.commit()


async def list_runs(
    session: AsyncSession,
    task_id: str,
    *,
    limit: int = 50,
    offset: int = 0,
) -> list[ScheduledTaskRun]:
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    return list(
        (
            await session.scalars(
                select(ScheduledTaskRun)
                .where(ScheduledTaskRun.task_id == task_id)
                .order_by(ScheduledTaskRun.created_at.desc(), ScheduledTaskRun.id.desc())
                .limit(limit)
                .offset(offset)
            )
        ).all()
    )


async def claim_due_tasks(
    session: AsyncSession,
    now: dt.datetime,
    *,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """原子领取到期任务：``FOR UPDATE SKIP LOCKED`` + 推进 ``next_run_at``。

    同一时刻只有一个 worker 能领取同一条任务；领取时立即创建 running 记录并
    推进下一次触发时间，执行期间崩溃不会在同一分钟被重复触发。
    """
    rows = list(
        (
            await session.scalars(
                select(ScheduledTask)
                .where(
                    ScheduledTask.enabled.is_(True),
                    ScheduledTask.next_run_at.is_not(None),
                    ScheduledTask.next_run_at <= now,
                )
                .order_by(ScheduledTask.next_run_at, ScheduledTask.id)
                .with_for_update(skip_locked=True)
                .limit(limit)
            )
        ).all()
    )
    claimed: list[dict[str, Any]] = []
    for task in rows:
        try:
            next_at = CronExpression.parse(task.cron_expression).next_after(now)
        except CronError:
            task.enabled = False
            task.next_run_at = None
            task.last_status = "error"
            task.last_error = "invalid_cron"
            task.updated_at = now
            continue
        run = ScheduledTaskRun(
            id=str(uuid.uuid4()),
            task_id=task.id,
            status="running",
            created_at=now,
            started_at=now,
        )
        session.add(run)
        task.next_run_at = next_at
        task.updated_at = now
        claimed.append(
            {
                "task_id": task.id,
                "task_run_id": run.id,
                "user_id": task.user_id,
                "agent": task.agent,
                "workspace_id": task.workspace_id,
                "message": task.message,
                "encrypted_token": task.encrypted_token,
                "encrypted_refresh_token": task.encrypted_refresh_token,
            }
        )
    await session.commit()
    return claimed


async def finish_task_run(
    session: AsyncSession,
    *,
    task_id: str,
    task_run_id: str,
    status: str,
    result: str | None = None,
    error: str | None = None,
    run_id: str | None = None,
    finished_at: dt.datetime | None = None,
) -> None:
    """写入任务运行终态并同步任务 last_* 摘要；任务已删除时安静跳过。"""
    now = finished_at or _now()
    run = await session.get(ScheduledTaskRun, task_run_id)
    if run is not None:
        run.status = status
        run.result = result
        run.error = error
        if run_id is not None:
            run.run_id = run_id
        run.finished_at = now
    task = await session.get(ScheduledTask, task_id)
    if task is not None:
        task.last_run_at = now
        task.last_status = status
        task.last_error = error
        task.updated_at = now
    await session.commit()


__all__ = [
    "TASK_RUN_STATUSES",
    "claim_due_tasks",
    "create_task",
    "delete_task",
    "finish_task_run",
    "get_owned_task",
    "list_runs",
    "list_tasks",
    "run_payload",
    "task_payload",
    "update_task",
    "validate_cron",
]
