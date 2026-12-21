"""上下文占用/摘要查询 REST API。

压缩只在下一次模型调用前自动执行，不提供用户可见的手动压缩接口。
实际计算由 ``app.state.get_context_state`` 注入。
"""

from __future__ import annotations

from typing import NoReturn

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ..extensions import get_session
from ..models import ChatSession
from ..workspaces.errors import WorkspaceNotFound
from ..workspaces.permissions import ROLE_VIEWER, require_workspace_access

router = APIRouter(prefix="/api/agents/{agent}/chat/{session_id}", tags=["context"])


def _error(status_code: int, code: str, message: str) -> NoReturn:
    raise HTTPException(status_code=status_code, detail={"code": code, "message": message})


async def _require_session(
    session: AsyncSession, session_id: str, agent: str, request: Request
) -> dict:
    user = getattr(request.state, "user", None)
    if not isinstance(user, dict) or user.get("id") is None:
        _error(401, "unauthorized", "未认证或令牌无效")
    row = await session.get(ChatSession, session_id)
    if row is None or row.kind != agent:
        _error(404, "not_found", "会话不存在")
    try:
        await require_workspace_access(session, row.workspace_id, user["id"], min_role=ROLE_VIEWER)
    except WorkspaceNotFound:
        _error(404, "not_found", "会话不存在")
    return user


@router.get("/context")
async def get_context(
    agent: str,
    session_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = await _require_session(session, session_id, agent, request)
    handler = getattr(request.app.state, "get_context_state", None)
    if handler is None:
        _error(503, "context_unavailable", "上下文服务尚未配置")
    return await handler(agent=agent, session_id=session_id, user=user, token=request.state.token)


__all__ = ["router"]
