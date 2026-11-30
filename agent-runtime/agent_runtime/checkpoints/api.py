"""Checkpoint 列表、手动创建与回退 REST API。

图 fork 与简历恢复由 ``app.state.create_manual_checkpoint`` /
``app.state.restore_checkpoint`` 注入。
"""

from __future__ import annotations

from typing import NoReturn

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from ..extensions import get_session
from ..models import ChatSession
from .store import CheckpointStore

router = APIRouter(prefix="/api/agents/{agent}/chat/{session_id}/checkpoints", tags=["checkpoints"])


def _error(status_code: int, code: str, message: str) -> NoReturn:
    raise HTTPException(status_code=status_code, detail={"code": code, "message": message})


async def _require_session(
    session: AsyncSession, session_id: str, agent: str, request: Request
) -> dict:
    user = getattr(request.state, "user", None)
    if not isinstance(user, dict) or user.get("id") is None:
        _error(401, "unauthorized", "未认证或令牌无效")
    row = await session.get(ChatSession, session_id)
    if row is None or row.user_id != user["id"] or row.kind != agent:
        _error(404, "not_found", "会话不存在")
    return user


class CreateCheckpointBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    label: str | None = None


class RestoreBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    confirm: bool = False


def _public(row: dict) -> dict:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "label": row["label"],
        "created_at": row["created_at"],
        "message_id": row["message_id"],
        "event_id": row["event_id"],
        "restorable": True,
    }


@router.get("")
async def list_checkpoints(
    agent: str,
    session_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    await _require_session(session, session_id, agent, request)
    rows = await CheckpointStore(session).list(session_id)
    return [_public(row) for row in rows]


@router.post("", status_code=201)
async def create_checkpoint(
    agent: str,
    session_id: str,
    request: Request,
    body: CreateCheckpointBody = Body(default=CreateCheckpointBody()),
    session: AsyncSession = Depends(get_session),
):
    user = await _require_session(session, session_id, agent, request)
    handler = getattr(request.app.state, "create_manual_checkpoint", None)
    if handler is None:
        _error(503, "checkpoint_unavailable", "checkpoint 服务尚未配置")
    return await handler(
        agent=agent,
        session_id=session_id,
        label=body.label,
        user=user,
        token=request.state.token,
    )


@router.post("/{checkpoint_id}/restore")
async def restore_checkpoint(
    agent: str,
    session_id: str,
    checkpoint_id: str,
    request: Request,
    body: RestoreBody = Body(default=RestoreBody()),
    confirm: bool | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
):
    user = await _require_session(session, session_id, agent, request)
    if not (body.confirm or confirm):
        _error(400, "invalid_request", "回退需要 confirm=true")

    handler = getattr(request.app.state, "restore_checkpoint", None)
    if handler is None:
        _error(503, "checkpoint_unavailable", "checkpoint 服务尚未配置")
    return await handler(
        agent=agent,
        session_id=session_id,
        checkpoint_id=checkpoint_id,
        confirm=True,
        user=user,
        token=request.state.token,
    )


__all__ = ["router"]
