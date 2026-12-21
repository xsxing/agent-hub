"""审批查询与决策 REST API。

路由由 app.py 挂载并统一鉴权；图恢复逻辑通过 ``app.state.decide_approval`` 注入，
避免路由层依赖 LangGraph 细节。
"""

from __future__ import annotations

import datetime as dt
import json
import os
from typing import Literal, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from ..extensions import get_session
from ..models import ChatSession
from ..workspaces.errors import WorkspaceNotFound
from ..workspaces.permissions import ROLE_EDITOR, ROLE_VIEWER, require_workspace_access
from .store import ApprovalStore

router = APIRouter(prefix="/api/agents/{agent}/chat/{session_id}/approvals", tags=["approvals"])

DEFAULT_APPROVAL_TIMEOUT = 600


def _error(status_code: int, code: str, message: str) -> NoReturn:
    raise HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _arguments_summary(arguments: dict) -> str:
    try:
        text = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
    except TypeError, ValueError:
        text = str(arguments)
    return text if len(text) <= 240 else text[:237] + "..."


def _expires_at(requested_at: dt.datetime) -> dt.datetime:
    try:
        timeout = int(os.environ.get("AGENT_APPROVAL_TIMEOUT", DEFAULT_APPROVAL_TIMEOUT))
    except ValueError:
        timeout = DEFAULT_APPROVAL_TIMEOUT
    return requested_at + dt.timedelta(seconds=max(1, timeout))


def _public_approval(row: dict) -> dict:
    arguments = row.get("arguments") or {}
    summary = arguments.get("summary", arguments) if isinstance(arguments, dict) else arguments
    detail = arguments.get("detail") if isinstance(arguments, dict) else None
    influenced = (
        bool(arguments.get("influenced_by_untrusted")) if isinstance(arguments, dict) else False
    )
    risk_level = (arguments.get("risk_level") if isinstance(arguments, dict) else None) or "low"
    risk_reason = (arguments.get("risk_reason") if isinstance(arguments, dict) else None) or ""
    sink_decision = (
        arguments.get("sink_decision") if isinstance(arguments, dict) else None
    ) or "allow"
    return {
        "id": row["id"],
        "status": row["status"],
        "tool": row["tool"],
        "arguments_summary": _arguments_summary(
            summary if isinstance(summary, dict) else {"value": summary}
        ),
        "detail": detail,
        "influenced_by_untrusted": influenced,
        "risk_level": risk_level,
        "risk_reason": risk_reason,
        "sink_decision": sink_decision,
        "requested_at": row["requested_at"],
        "expires_at": _expires_at(row["requested_at"]),
    }


async def _require_session(
    session: AsyncSession,
    session_id: str,
    agent: str,
    request: Request,
    *,
    min_role: str = ROLE_VIEWER,
) -> dict:
    user = getattr(request.state, "user", None)
    if not isinstance(user, dict) or user.get("id") is None:
        _error(401, "unauthorized", "未认证或令牌无效")
    row = await session.get(ChatSession, session_id)
    if row is None or row.kind != agent:
        _error(404, "not_found", "会话不存在")
    try:
        await require_workspace_access(session, row.workspace_id, user["id"], min_role=min_role)
    except WorkspaceNotFound:
        _error(404, "not_found", "会话不存在")
    return user


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    decision: Literal["approve", "reject"]
    reason: str | None = None


@router.get("")
async def list_approvals(
    agent: str,
    session_id: str,
    request: Request,
    status: str | None = Query(default="pending"),
    session: AsyncSession = Depends(get_session),
):
    await _require_session(session, session_id, agent, request)
    rows = await ApprovalStore(session).list(session_id, status=status)
    return [_public_approval(row) for row in rows]


@router.post("/{approval_id}")
async def decide_approval(
    agent: str,
    session_id: str,
    approval_id: str,
    body: DecisionBody,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = await _require_session(session, session_id, agent, request, min_role=ROLE_EDITOR)
    approval = await ApprovalStore(session).get(session_id, approval_id)
    if approval is None:
        _error(404, "not_found", "审批不存在")

    handler = getattr(request.app.state, "decide_approval", None)
    if handler is None:
        _error(503, "approval_unavailable", "审批恢复器尚未配置")
    return await handler(
        agent=agent,
        session_id=session_id,
        approval_id=approval_id,
        decision=body.decision,
        reason=body.reason,
        user=user,
        token=request.state.token,
    )


__all__ = ["router"]
