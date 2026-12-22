"""agent 服务：FastAPI 工厂 + JWT 透传鉴权。

自己不签发令牌：请求头 Authorization: Bearer <access_token> 原样转发给
Hub Server /api/auth/me 验证并取用户信息。Hub Server 明确回 401 才是令牌
无效（应用回 401 unauthorized）；Hub Server 其他异常状态码、响应体异常或
不可达都是鉴权服务不可用（应用回 502 auth_unavailable），不把后端故障当成
令牌问题踢用户下线。

数据库：PostgreSQL（Agent Runtime 自己的库），SQLAlchemy 2.0 异步会话，
表结构由 Alembic 管理（agent-runtime/agent_runtime/alembic/）——启动自检在
lifespan 中检查 alembic_version 表存在，不存在即 fail fast（提示先执行迁移）。
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import inspect
import json
import logging
import os
import re
import uuid
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any, Literal, NoReturn

import httpx
from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from langchain_core.messages import HumanMessage, RemoveMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from . import mcp_tools
from .agents import AGENTS, get_agent, list_agents
from .api_keys import (
    API_KEY_PREFIX,
    ApiKeyValidationError,
    api_key_allows,
    api_key_public,
    create_api_key,
    list_api_keys,
    resolve_api_key,
    revoke_api_key,
)
from .approvals import ApprovalSweeper
from .approvals import router as approvals_router
from .approvals.api import DEFAULT_APPROVAL_TIMEOUT
from .approvals.store import ApprovalStore
from .approvals.tokens import decrypt_token, encrypt_token
from .assets.api import build_assets_router
from .assets.attachments import (
    ImageAttachmentError,
    resolve_image_attachments,
    resolve_stored_images,
)
from .audit import ACTOR_TYPES, list_audit_logs, record_audit
from .automation_api import management_router as automation_router
from .automation_api import webhook_trigger_router
from .checkpoints import CheckpointStore
from .checkpoints import router as checkpoints_router
from .checkpoints.fork import fork_checkpoint
from .checkpoints.resume_snapshot import collect_resumes, restore_resumes
from .citations import attach_citations, citations_from_event_payload, load_citation_batches
from .config_forward_proxy import ConfigFetchError, fetch_backend_config
from .context import (
    compress_context,
    compute_budget,
    estimate_messages,
    estimate_tokens,
    render_summary,
)
from .context import router as context_router
from .context.store import context_payload, get_active_summary, save_summary
from .context.summary import is_summary_message, normalize_summary, redact_secrets
from .context.tokens import content_to_text, message_content_text, message_role
from .deepseek import DeepseekError
from .extensions import (
    build_engine,
    ensure_database_ready,
    get_session,
)
from .feedback import (
    RATINGS as FEEDBACK_RATINGS,
)
from .feedback import (
    FeedbackValidationError,
    delete_feedback,
    export_feedback,
    feedback_map,
    normalize_comment,
    upsert_feedback,
)
from .file_refs import FileReferenceError, render_file_references, resolve_file_references
from .framework.agent import AgentInterrupted, TokenSink, UsageSink
from .framework.agent import build_messages as build_agent_messages
from .framework.agent import resume as resume_agent_runtime
from .framework.agent import run as run_agent_runtime
from .framework.config import Settings
from .framework.llm import LitellmGateway, LLMConfig, LLMGatewayError
from .framework.models import (
    ApprovalRequestedEvent,
    ApprovalResolvedEvent,
    CheckpointCreatedEvent,
    ContextCompressedEvent,
    MemoryUpdatedEvent,
    SteeringAppliedEvent,
    SteeringSubmittedEvent,
    SteeringUnappliedEvent,
    SteeringWithdrawnEvent,
    ToolBinding,
    Usage,
    is_read_only_tool,
)
from .framework.multimodal import build_user_content
from .framework.openapi import build_openapi_source_from_settings
from .framework.orchestration import _add_usage, resume_orchestrated, run_orchestrated
from .framework.persistence import EventStore, RunStore, SessionBusy
from .framework.quota import QuotaGuard
from .framework.resilience import ResilientGateway
from .framework.structured_output import (
    MAX_STRUCTURED_RETRIES,
    ResponseSchemaError,
    validate_response_schema,
)
from .framework.tools import ToolContext, resolve_tools
from .framework.workspace import (
    Workspace,
    WorkspaceConfigError,
    build_workspace_source,
)
from .graph_persistence import GraphPersistence
from .history import append_message, create_session, get_session_row, list_messages
from .knowledge.api import router as knowledge_router
from .knowledge.embeddings import (
    EmbeddingUnavailable,
    get_provider,
)
from .knowledge.embeddings import (
    close_provider_cache as close_embedding_cache,
)
from .knowledge.followups import watch_payload
from .knowledge.models import KbAnswerWatch, KnowledgeBase, SessionKnowledgeBase
from .knowledge.prompt import apply_knowledge
from .knowledge.rerank import close_provider_cache as close_rerank_cache
from .knowledge.service import (
    KnowledgeError,
    get_bound_kbs,
    kb_payload,
    require_read,
    resolve_kb_ids,
    set_session_kbs,
)
from .mcp_tools import ToolAuthError, ToolProxyError, http_client_scope
from .memory import LangGraphMemoryStore, MemoryExtractor, MemoryService
from .memory import router as memory_router
from .memory.service import memory_enabled_from_env
from .memory.store import SqlMemorySettingsStore
from .model_config import ModelConfigError, merge
from .models import AgentEvent, ChatSession, Message, SessionSummary
from .models import Workspace as WorkspaceRow
from .observability import (
    init_tracing,
    metrics_payload,
    record_approval,
    record_citation_check,
    record_output_safety,
    shutdown_tracing,
    span,
)
from .observability_api import (
    observability_overview,
    observability_tools,
    usage_timeseries,
)
from .prompt_security import apply_prompt_security, strip_dangerous_controls
from .prompts import PromptResolver, build_prompts_router, resolve_agent_prompt
from .quota import (
    QuotaExceeded,
    enforce_quota,
    list_quotas,
    load_quota_snapshot,
    period_bounds,
    record_usage,
    set_quota,
    usage_summary,
)
from .scheduler import AuthServiceError, SchedulerWorker, TokenExpiredError
from .session_export import (
    EXPORT_FORMATS,
    build_session_export,
    render_export_json,
    render_export_markdown,
    safe_export_filename,
)
from .session_refs import (
    SessionReferenceError,
    render_session_references,
    resolve_session_references,
    serialize_session_references,
)
from .session_search import SessionSearchError, search_sessions
from .session_share_links import (
    ShareLinkError,
    build_public_transcript,
    create_share_link,
    list_share_links,
    resolve_share_token,
    revoke_share_link,
    share_link_payload,
)
from .session_titles import generate_session_title
from .skills.api import router as skills_router
from .skills.package import SkillParseError
from .skills.runtime import apply_skills
from .skills.service import (
    SkillError,
    get_bound_skills,
    resolve_skill_ids,
    set_session_skills,
    skill_payload,
)
from .steering import SteeringStateError, SteeringStore, steering_payload
from .suggest_actions import suggest_actions
from .topic_suggestions import generate_topic_suggestions
from .web_search.prompt import apply_web_search
from .web_search.resolver import (
    PROVIDER_NAMES,
    ResolvedProvider,
    available_providers,
    resolve_provider,
)
from .workspaces import files as workspace_files
from .workspaces.errors import (
    WorkspaceNotFound,
    WorkspacePathInvalid,
    WorkspaceQuotaExceeded,
    WorkspaceServiceError,
)
from .workspaces.permissions import (
    ROLE_EDITOR,
    ROLE_VIEWER,
    WorkspaceAccess,
    add_workspace_member,
    get_session_access,
    list_workspace_members,
    member_dict,
    remove_workspace_member,
    require_workspace_access,
    resolve_workspace_for_members,
)
from .workspaces.service import (
    copy_pasted_attachments,
    create_workspace,
    delete_workspace,
    ensure_default_workspace,
    list_workspaces,
    rename_workspace,
)

# 环境变量默认值（见全局约束）
DEFAULT_TOOL_BRIDGE_URL = "http://127.0.0.1:8002"
DEFAULT_HUB_SERVER_URL = "http://127.0.0.1:8001"
DEFAULT_DATABASE_URL = "postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime"
MAX_REQUEST_BYTES = 25 * 1024 * 1024

logger = logging.getLogger(__name__)

_APPROVAL_SUMMARY_LIMIT = 240


def _approval_timeout() -> int:
    try:
        return max(1, int(os.environ.get("AGENT_APPROVAL_TIMEOUT", DEFAULT_APPROVAL_TIMEOUT)))
    except ValueError:
        return DEFAULT_APPROVAL_TIMEOUT


def _arguments_summary(arguments: dict[str, Any] | None) -> str:
    try:
        text = json.dumps(arguments or {}, ensure_ascii=False, sort_keys=True)
    except TypeError, ValueError:
        text = str(arguments)
    return (
        text
        if len(text) <= _APPROVAL_SUMMARY_LIMIT
        else text[: _APPROVAL_SUMMARY_LIMIT - 3] + "..."
    )


SESSION_TITLE_LENGTH = 80


def _session_title(content: str | None) -> str:
    """会话标题：首条 user 消息压缩空白后截断，没有消息时为“新会话”。"""
    if not content:
        return "新会话"
    text = " ".join(content.split())
    if not text:
        return "新会话"
    return text[:SESSION_TITLE_LENGTH]


# 斜杠 token：`/` 前必须是字符串开头或空白，后接小写 kebab-case 技能名。
# 只剥离精确命中本轮已绑定技能名的 token；URL/路径、`/a/b` 与未知 `/xxx`
# 原样保留；技能名后的标点（中英文）不属于 token，保留在正文中。
_SKILL_TOKEN_RE = re.compile(r"(?<!\S)/([a-z0-9-]+)(?![A-Za-z0-9_/-])")


def _strip_skill_invocation(content: str, skill_names: set[str]) -> str:
    """从正文中剥离任意位置、命中本轮技能名的 `/skill-name` 标记。

    历史用户消息展示保留原始调用；模型上下文与快照派生只使用剥离后的正文。
    未知斜杠与 URL/路径不受影响，删除标记后折叠多余空格但保留换行。
    """
    if not content or not skill_names:
        return content

    def _replace(match: re.Match[str]) -> str:
        return "" if match.group(1) in skill_names else match.group(0)

    stripped = _SKILL_TOKEN_RE.sub(_replace, content)
    if stripped == content:
        return content
    # 标记移除后可能留下连续空格/行首尾空白；只整理空白，不改变其余正文。
    cleaned = re.sub(r"[ \t]{2,}", " ", stripped)
    cleaned = re.sub(r"(?m)^[ \t]+|[ \t]+$", "", cleaned)
    return cleaned.strip()


# 会话引用 token：`@session:<id>`，id 由前端插入（uuid），未知 id 原样保留。
_SESSION_REF_TOKEN_RE = re.compile(r"@session:([0-9A-Za-z_-]+)")


def _session_ref_ids(snapshot: Any) -> set[str]:
    """从消息的 ``session_refs`` 快照提取 id；形状不符的元素忽略。"""

    if not isinstance(snapshot, list):
        return set()
    ids: set[str] = set()
    for item in snapshot:
        if isinstance(item, dict):
            session_id = item.get("session_id")
            if isinstance(session_id, str) and session_id:
                ids.add(session_id)
    return ids


def _strip_session_references(content: str, session_ids: set[str]) -> str:
    """从模型消息中剥离已解析 id 的 ``@session:<id>`` 标记。

    只删除本轮实际解析成功的会话 id；未知标记原样保留。删除后整理多余空白，
    但不改变其余正文。
    """

    if not content or not session_ids:
        return content

    def _replace(match: re.Match[str]) -> str:
        return "" if match.group(1) in session_ids else match.group(0)

    stripped = _SESSION_REF_TOKEN_RE.sub(_replace, content)
    if stripped == content:
        return content
    cleaned = re.sub(r"[ \t]{2,}", " ", stripped)
    cleaned = re.sub(r"(?m)^[ \t]+|[ \t]+$", "", cleaned)
    return cleaned.strip()


def _redacted_reasoning(result: Any) -> str:
    """运行结果的思考内容；持久化与下发前过滤凭据，无思考时返回空串。"""
    return redact_secrets(getattr(result, "reasoning", "") or "")


def _tool_result_extra_state(event: Any) -> dict[str, Any]:
    """工具结果 checkpoint 的最小状态：来源/信任与知识库引用元数据。"""
    state: dict[str, Any] = {
        "tool": getattr(event, "tool_name", None),
        "trust": getattr(event, "trust", "unknown"),
        "source": getattr(event, "source", None),
    }
    citations = citations_from_event_payload(
        {
            "kind": getattr(event, "kind", None),
            "tool_name": getattr(event, "tool_name", None),
            "meta": getattr(event, "meta", None) or {},
        }
    )
    if citations:
        state["citations"] = citations
    return state


def _extension_event(payload: dict[str, Any]) -> Any | None:
    """把扩展事件 dict 映射为可持久化的事件模型。"""
    kind = payload.get("kind")
    base: dict[str, Any] = {
        "session_id": payload.get("session_id") or "",
        "run_id": payload.get("run_id") or "",
        "agent": payload.get("agent") or "",
        "parent_run_id": payload.get("parent_run_id"),
    }
    if kind == "approval_requested":
        return ApprovalRequestedEvent(
            **base,
            approval_id=str(payload.get("approval_id") or ""),
            tool=str(payload.get("tool") or ""),
            arguments_summary=payload.get("arguments_summary") or {},
        )
    if kind == "approval_resolved":
        return ApprovalResolvedEvent(
            **base,
            approval_id=str(payload.get("approval_id") or ""),
            tool=str(payload.get("tool") or ""),
            decision=str(payload.get("decision") or ""),
            reason=str(payload.get("reason") or ""),
        )
    if kind == "checkpoint_created":
        return CheckpointCreatedEvent(
            **base,
            checkpoint_id=str(payload.get("checkpoint_id") or ""),
            checkpoint_kind=str(payload.get("checkpoint_kind") or ""),
            label=payload.get("label"),
        )
    if kind == "context_compressed":
        return ContextCompressedEvent(
            **base,
            summary_version=int(payload.get("summary_version") or 0),
            estimated_before=int(payload.get("estimated_before") or 0),
            estimated_after=int(payload.get("estimated_after") or 0),
            degraded=bool(payload.get("degraded")),
            pruned_tool_results=int(payload.get("pruned_tool_results") or 0),
            summarized_messages=int(payload.get("summarized_messages") or 0),
        )
    if kind == "memory_updated":
        return MemoryUpdatedEvent(
            **base,
            count=int(payload.get("count") or 0),
            memory_ids=list(payload.get("memory_ids") or []),
        )
    if kind == "steering_applied":
        return SteeringAppliedEvent(
            **base,
            steering_id=payload.get("steering_id"),
            content=str(payload.get("content") or ""),
            step=int(payload.get("step") or 1),
        )
    return None


def _approval_payload(row: dict[str, Any]) -> dict[str, Any]:
    """聊天响应中的审批信息；arguments 里的 summary 是安全摘要。"""
    arguments = row.get("arguments") or {}
    summary = arguments.get("summary", arguments) if isinstance(arguments, dict) else arguments
    requested_at = row.get("requested_at") or dt.datetime.now(dt.UTC)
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
        "tool": row["tool"],
        "arguments_summary": _arguments_summary(
            summary if isinstance(summary, dict) else {"value": summary}
        ),
        "detail": detail,
        "influenced_by_untrusted": influenced,
        "risk_level": risk_level,
        "risk_reason": risk_reason,
        "sink_decision": sink_decision,
        "expires_at": requested_at + dt.timedelta(seconds=_approval_timeout()),
    }


class AuthError(Exception):
    """请求未通过认证（Hub Server 明确拒绝了令牌）。"""


class AuthUnavailable(Exception):
    """鉴权服务本身不可用：Hub Server 异常、响应异常或网络失败（非令牌问题）。"""


async def verify_user(
    token: str,
    auth_url: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> dict:
    """拿 access token 向 Hub Server 换取用户信息。

    成功返回 {"id", "username", "role"}；令牌无效（Hub Server 回 401）抛
    AuthError；网络失败、Hub Server 返回其他状态码，或响应体不是含整数 id 的
    JSON 对象一律抛 AuthUnavailable——鉴权失败与鉴权服务不可用是两回事，
    不能把后端故障当成令牌无效。
    """
    async with http_client_scope(client, timeout=10.0) as http:
        try:
            response = await http.get(
                f"{auth_url}/api/auth/me",
                headers={"Authorization": f"Bearer {token}"},
                timeout=10.0,
            )
        except httpx.HTTPError as e:
            raise AuthUnavailable(f"Hub Server不可达: {e.__class__.__name__}") from None
    if response.status_code == 401:
        # Hub Server 明确拒绝令牌：这是唯一的"未认证"情形（异常消息不含令牌）
        raise AuthError("Hub Server拒绝了该令牌")
    try:
        body = response.json()
    except ValueError:
        raise AuthUnavailable("Hub Server响应不是 JSON") from None
    if (
        response.status_code != 200
        or not isinstance(body, dict)
        or not isinstance(body.get("id"), int)
    ):
        raise AuthUnavailable(f"Hub Server响应异常（HTTP {response.status_code}）")
    return body


class HubTokenAuthProvider:
    """后台任务鉴权适配器：把 Hub Server 的 401 与其他异常区分开。

    未来接入 API Key 等凭证时，只需实现 ``resolve_user(token) -> dict`` 并替换
    ``app.state.auth_provider``，调度 worker 无需改动。
    """

    def __init__(self, app: Any):
        self._app = app

    async def resolve_user(self, token: str) -> dict:
        try:
            return await verify_user(
                token,
                self._app.config["HUB_SERVER_URL"],
                client=getattr(self._app.state, "http_client", None),
            )
        except AuthError as exc:
            raise TokenExpiredError("token_expired") from exc
        except AuthUnavailable as exc:
            raise AuthServiceError("auth_unavailable") from exc


_bearer = HTTPBearer(auto_error=False)


def _unauthorized(message: str = "未认证或令牌无效") -> HTTPException:
    return HTTPException(
        status_code=401,
        detail={"code": "unauthorized", "message": message},
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """认证依赖：支持 Hub Server JWT 与服务 API Key 两种凭据。

    - API Key 通过 ``X-API-Key: ak_...`` 或 ``Authorization: Bearer ak_...``
      传入；库里只校验 SHA-256 哈希，成功后刷新 ``last_used_at`` 并按路径
      前缀检查作用域。用户信息来自创建时的快照（不调用 Hub Server），因此
      ``request.state.token`` 为空字符串：依赖用户 JWT 的聊天/工具链路不适用
      于 API Key（文档已注明边界）。
    - 其他 Bearer 令牌仍原样转发给 Hub Server ``/api/auth/me`` 校验。
    """
    x_api_key = request.headers.get("X-API-Key")
    bearer_token: str | None = None
    api_key: str | None = None
    if x_api_key is not None and x_api_key.strip():
        api_key = x_api_key.strip()
    elif credentials is not None and credentials.scheme.lower() == "bearer":
        bearer_token = credentials.credentials
        if bearer_token.startswith(API_KEY_PREFIX):
            api_key = bearer_token

    if api_key is not None:
        if not api_key.startswith(API_KEY_PREFIX):
            raise _unauthorized("API Key 无效")
        row = await resolve_api_key(session, api_key)
        if row is None:
            raise _unauthorized("API Key 无效或已撤销")
        scopes = list(row.scopes or [])
        allowed, required = api_key_allows(scopes, request.url.path)
        if not allowed:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": "insufficient_scope",
                    "message": f"API Key 缺少所需权限范围: {required}",
                },
            )
        user = {"id": row.user_id, "username": row.username, "role": row.role}
        request.state.user = user
        request.state.auth_type = "api_key"
        request.state.api_key_id = row.id
        request.state.api_key_scopes = scopes
        request.state.token = ""
        return user

    if bearer_token is None:
        raise _unauthorized()
    token = bearer_token
    try:
        user = await verify_user(
            token,
            request.app.config["HUB_SERVER_URL"],
            client=getattr(request.app.state, "http_client", None),
        )
    except AuthError:
        raise _unauthorized() from None
    except AuthUnavailable:
        raise HTTPException(
            status_code=502,
            detail={
                "code": "auth_unavailable",
                "message": "登录服务暂时不可用，请稍后再试",
            },
        ) from None
    request.state.user = user
    request.state.auth_type = "jwt"
    request.state.token = token
    return user


async def get_admin_user(user: dict = Depends(get_current_user)) -> dict:
    """管理员依赖：非 admin 角色返回 403。"""
    if user.get("role") != "admin":
        raise HTTPException(
            status_code=403, detail={"code": "forbidden", "message": "需要管理员权限"}
        )
    return user


def _actor_type(request: Request) -> str:
    """审计事件 actor_type：JWT 登录用户记 user，API Key 记 api_key。"""
    return "api_key" if getattr(request.state, "auth_type", "jwt") == "api_key" else "user"


async def _commit_audit(
    session: AsyncSession,
    request: Request,
    *,
    user_id: int | None,
    action: str,
    resource_type: str,
    resource_id: str | int | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """写入一条审计日志并提交（detail 不得包含密钥/令牌明文）。"""
    record_audit(
        session,
        user_id=user_id,
        actor_type=_actor_type(request),
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        detail=detail,
    )
    await session.commit()


async def _require_session_user(request: Request, user: dict = Depends(get_current_user)) -> dict:
    """API Key 管理接口只允许登录令牌（避免泄露的 Key 自行提权）。"""
    if getattr(request.state, "auth_type", "jwt") != "jwt":
        raise HTTPException(
            status_code=403,
            detail={
                "code": "api_key_forbidden",
                "message": "API Key 不能管理 API Key，请使用登录令牌",
            },
        )
    return user


def _is_uuid(value: str) -> bool:
    """是否为规范 UUID 字符串（草稿会话 id / 粘贴附件目录使用）。"""
    try:
        parsed = uuid.UUID(value)
    except ValueError, AttributeError, TypeError:
        return False
    return str(parsed) == value.lower()


def _http_error(status: int, code: str, message: str) -> NoReturn:
    raise HTTPException(status_code=status, detail={"code": code, "message": message})


def _sse_event(name: str, payload: dict[str, Any]) -> str:
    """把事件编码为一条 SSE 帧（事件名 + 单行 JSON data）。

    使用 FastAPI 的 ``jsonable_encoder`` 与普通 JSON 响应保持相同的
    datetime/UUID 等类型编码，避免审批 payload 里的时间字段序列化失败。
    """
    data = json.dumps(jsonable_encoder(payload), ensure_ascii=False)
    return f"event: {name}\ndata: {data}\n\n"


def _usage_snapshot(baseline: dict[str, Any], live: Usage) -> dict[str, Any]:
    """把已完成运行的基线与本次运行的实时增量合并成会话累计快照。"""
    snapshot = dict(baseline)
    for key in ("prompt_tokens", "completion_tokens", "total_tokens", "latency_ms"):
        value = getattr(live, key)
        if value is not None:
            snapshot[key] = (snapshot.get(key) or 0) + value
    snapshot["llm_calls"] = (snapshot.get("llm_calls") or 0) + live.llm_calls
    for key in ("cache_hit_tokens", "cache_miss_tokens", "cache_write_tokens"):
        value = getattr(live, key)
        if value is not None:
            snapshot[key] = (snapshot.get(key) or 0) + value
    hit = snapshot.get("cache_hit_tokens") or 0
    miss = snapshot.get("cache_miss_tokens") or 0
    if hit + miss > 0:
        snapshot["cache_hit_rate"] = hit / (hit + miss)
    # 历史指标可能残留金额键，快照始终不对外暴露。
    snapshot.pop("cost", None)
    snapshot.pop("cost_basis", None)
    return snapshot


def _merge_usage_into_collected(collected: dict[str, Any], delta: Usage) -> None:
    """把一次模型调用的增量用量合并进运行级 collected_usage（含逐模型明细）。"""
    for key, source in (
        ("prompt_tokens", "prompt_tokens"),
        ("completion_tokens", "completion_tokens"),
        ("cache_hit_tokens", "cache_hit_tokens"),
    ):
        collected[key] = int(collected.get(key) or 0) + int(getattr(delta, source) or 0)
    for field in ("llm_retries", "llm_fallbacks"):
        value = int(getattr(delta, field) or 0)
        if value:
            collected[field] = int(collected.get(field) or 0) + value
    for model, detail in (delta.model_usage or {}).items():
        if not isinstance(detail, dict):
            continue
        entry = collected.setdefault("model_usage", {}).setdefault(
            str(model),
            {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "calls": 0},
        )
        for field in ("prompt_tokens", "completion_tokens", "cached_tokens", "calls"):
            entry[field] = int(entry.get(field) or 0) + int(detail.get(field) or 0)
        for field in ("retries", "fallbacks"):
            if field in detail:
                entry[field] = int(entry.get(field) or 0) + int(detail.get(field) or 0)


def _merge_aux_usage(collected: dict[str, Any], model: str, usage: dict[str, Any] | None) -> None:
    """把压缩/摘要等辅助模型调用的 usage 合并进 collected_usage。"""
    if not isinstance(usage, dict):
        return
    prompt = int(usage.get("prompt_tokens") or 0)
    completion = int(usage.get("completion_tokens") or 0)
    cached = int(usage.get("cache_hit_tokens") or 0)
    collected["prompt_tokens"] = int(collected.get("prompt_tokens") or 0) + prompt
    collected["completion_tokens"] = int(collected.get("completion_tokens") or 0) + completion
    collected["cache_hit_tokens"] = int(collected.get("cache_hit_tokens") or 0) + cached
    entry = collected.setdefault("model_usage", {}).setdefault(
        str(model),
        {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "calls": 0},
    )
    entry["prompt_tokens"] = int(entry.get("prompt_tokens") or 0) + prompt
    entry["completion_tokens"] = int(entry.get("completion_tokens") or 0) + completion
    entry["cached_tokens"] = int(entry.get("cached_tokens") or 0) + cached
    entry["calls"] = int(entry.get("calls") or 0) + 1


def _cache_reset_reasons(
    previous: dict[str, Any] | None,
    current: dict[str, Any],
) -> list[str]:
    """比较上一次运行与本次运行的稳定前缀，返回缓存重置原因。

    旧运行没有诊断字段时跳过对应比较，不猜测；原因去重由调用方负责。
    """
    if not previous:
        return []
    reasons: list[str] = []
    previous_prefix = previous.get("prefix_signature")
    current_prefix = current.get("prefix_signature")
    if previous_prefix and current_prefix and previous_prefix != current_prefix:
        reasons.append("prefix_changed")
    if (
        previous.get("memory_signature") is not None
        and current.get("memory_signature") is not None
        and previous.get("memory_signature") != current.get("memory_signature")
    ):
        reasons.append("memory_changed")
    if previous.get("model") and current.get("model") and previous["model"] != current["model"]:
        reasons.append("model_changed")
    if (
        previous.get("provider")
        and current.get("provider")
        and previous["provider"] != current["provider"]
    ):
        reasons.append("provider_changed")
    return reasons


class ImageAttachmentBody(BaseModel):
    """请求中的图片附件引用：asset_id 与 asset_token 二选一。"""

    model_config = ConfigDict(extra="ignore")

    asset_id: str | None = None
    asset_token: str | None = None
    # 兼容后端签发的 /api/assets/<token> 地址（或 asset://<id>）；不接受外部 URL。
    url: str | None = None
    detail: Literal["auto", "low", "high"] = "auto"


class ChatBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: str
    # 用户消息的展示文本：保留 `/skill-name` 等调用前缀，模型仍只接收 message。
    # 未提供时落库与展示都用 message。
    display_message: str | None = None
    session_id: str | None = None
    # 新会话的草稿 id：客户端在粘贴附件时已用它作为 pasted/<id>/ 目录，
    # 首次发送时后端用同一个 id 建会话，避免预创建空会话。
    draft_session_id: str | None = None
    # 新会话可指定自己的工作区；缺省落到默认工作区。已有会话必须一致。
    workspace_id: str | None = None
    skill_ids: list[str] | None = None
    kb_ids: list[str] | None = None
    # 工作区相对路径引用：内容仅注入本轮模型上下文，原始 message 仍落库
    file_refs: list[str] | None = None
    # 同一工作区其他会话的引用：内容仅注入本轮模型上下文，快照随用户消息落库
    session_refs: list[str] | None = None
    # 自定义消息选择：{session_id: [message_id]}；未提供该会话键时引用最近对话
    session_ref_messages: dict[str, list[int]] | None = None
    # 会话级联网搜索开关；新会话用它初始化，已有会话显式提供则更新
    web_search: bool | None = None
    # 会话级搜索源覆盖：None = 跟随全局 auto；deepseek / tavily = 强制该 provider
    web_search_provider: str | None = None
    # 本轮图片附件：引用当前用户已上传的可信图片资产（不接收外部 URL）。
    image_attachments: list[ImageAttachmentBody] | None = None
    # 结构化输出：可选 JSON Schema（≤8KB）与校验失败后的纠正重试次数（默认 1）。
    response_schema: dict[str, Any] | None = None
    structured_retries: int | None = None
    # 本轮是否强制要求引用校验；None 沿用 agent/全局默认（工具检索来源默认校验）。
    require_citations: bool | None = None

    @field_validator("message")
    @classmethod
    def _message_required(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message 必须是非空字符串")
        return value


class SessionRefPreviewBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    session_id: str | None = None
    workspace_id: str | None = None
    session_refs: list[str] = []
    session_ref_messages: dict[str, list[int]] | None = None


class AnswerWatchBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    question: str
    kb_id: str

    @field_validator("question", "kb_id")
    @classmethod
    def _required_text(cls, value: str) -> str:
        trimmed = (value or "").strip()
        if not trimmed:
            raise ValueError("不能为空字符串")
        return trimmed


class SteeringBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    content: str

    @field_validator("content")
    @classmethod
    def _required_content(cls, value: str) -> str:
        trimmed = (value or "").strip()
        if not trimmed:
            raise ValueError("补充要求不能为空")
        return trimmed


class WorkspaceNameBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str


class WorkspaceDeleteBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    confirm_name: str | None = None


class WorkspaceMemberBody(BaseModel):
    """添加工作区共享成员；user_id/role 由服务层统一校验并返回 400。"""

    model_config = ConfigDict(extra="ignore")

    user_id: Any = None
    role: Any = "viewer"


class WorkspaceMemberDeleteBody(BaseModel):
    """集合路径 DELETE /members 的请求体形式。"""

    model_config = ConfigDict(extra="ignore")

    user_id: Any = None


class ApiKeyBody(BaseModel):
    """创建服务 API Key；名称与作用域由服务层统一校验。"""

    model_config = ConfigDict(extra="ignore")

    name: Any = None
    scopes: Any = None


class MoveSessionBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    workspace_id: str


class PreCreateSessionBody(BaseModel):
    """预创建空会话：可指定自己的工作区，缺省落到默认工作区。"""

    model_config = ConfigDict(extra="ignore")

    workspace_id: str | None = None


class SessionTitleBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str


class ResourcesBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    skill_ids: list[str] | None = None
    kb_ids: list[str] | None = None
    web_search: bool | None = None
    web_search_provider: str | None = None


class ShareLinkBody(BaseModel):
    """创建只读分享链接；过期小时数由服务层统一校验并返回 400。"""

    model_config = ConfigDict(extra="ignore")

    expires_in_hours: Any = None


class ResumeContentBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    content: str


class QuotaBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    period: str
    token_limit: int | None = None


class FeedbackBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    rating: Any = None
    comment: Any = None


class ModelConfigBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str | None = None
    reasoning_effort: str | None = None

    @field_validator("model")
    @classmethod
    def _model_not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("model 必须是非空字符串或 null")
        return value

    @field_validator("reasoning_effort")
    @classmethod
    def _effort_valid(cls, value: str | None) -> str | None:
        if value is not None and value != "" and value not in ("low", "high", "max"):
            raise ValueError("reasoning_effort 只能是 low/high/max 或 null")
        return value


class AgentApp(FastAPI):
    """FastAPI 应用；保留 ``config`` dict 作为运行期配置容器。"""

    config: dict[str, Any]


class _RuntimeMiddleware:
    """请求体上限 + 为每个请求登记共享 httpx.AsyncClient。"""

    def __init__(self, app: ASGIApp, max_body: int):
        self.app = app
        self.max_body = max_body

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        raw_length = headers.get(b"content-length")
        if raw_length is not None:
            try:
                length = int(raw_length)
            except ValueError:
                length = 0
            if length > self.max_body:
                response = JSONResponse(
                    status_code=413,
                    content={
                        "detail": {
                            "code": "payload_too_large",
                            "message": "上传内容过大",
                        }
                    },
                )
                await response(scope, receive, send)
                return

        client = scope.get("app", None)
        http_client = getattr(getattr(client, "state", None), "http_client", None)
        token = mcp_tools.set_http_client(http_client) if http_client is not None else None
        try:
            await self.app(scope, receive, send)
        finally:
            if token is not None:
                mcp_tools.reset_http_client(token)


def create_app(
    mcp_url: str | None = None,
    auth_url: str | None = None,
    llm_gateway=None,
    embedding_provider=None,
    checkpointer=None,
    store=None,
) -> AgentApp:
    settings = Settings.from_env()
    # 工作区工具启用后只允许走 sandbox；缺少配置时在启动阶段 fail fast，
    # 而不是每个请求报错或静默回退到进程内执行。
    if settings.workspace_tools_enabled and not (settings.workspace_sandbox_url or "").strip():
        raise WorkspaceConfigError(
            "已启用工作区工具（AGENT_WORKSPACE_TOOLS_ENABLED=true），"
            "但未配置 AGENT_WORKSPACE_SANDBOX_URL；拒绝使用进程内实现"
        )

    database_url = os.environ.get("AGENT_RUNTIME_DATABASE_URL") or DEFAULT_DATABASE_URL
    engine, sessionmaker = build_engine(database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        init_tracing(settings)
        http_client = httpx.AsyncClient(timeout=30.0)
        app.state.http_client = http_client
        token = mcp_tools.set_http_client(http_client)
        persistence = None
        sweeper = None
        scheduler_started = False
        try:
            await ensure_database_ready(engine)

            # 生产模式启动 LangGraph 持久化；测试可注入 InMemorySaver/Store，
            # 避免每个用例都建 Postgres 表。
            effective_checkpointer = checkpointer
            effective_store = store
            if effective_checkpointer is None or effective_store is None:
                store_index: dict | None = None
                try:
                    provider = get_provider(getattr(app, "config", {}), settings)
                    if provider is not None:
                        store_index = {
                            "dims": provider.dim,
                            "embed": provider.embed,
                            "fields": ["content"],
                        }
                except EmbeddingUnavailable as exc:
                    logger.warning("memory 向量索引未启用: %s", exc)
                persistence = GraphPersistence(database_url, store_index=store_index)
                await persistence.__aenter__()
                await persistence.setup()
                if effective_checkpointer is None:
                    effective_checkpointer = persistence.saver
                if effective_store is None:
                    effective_store = persistence.store

            app.state.checkpointer = effective_checkpointer
            app.state.store = effective_store
            app.config["LANGGRAPH_CHECKPOINTER"] = effective_checkpointer  # type: ignore[attr-defined]

            memory_service = None
            if effective_store is not None:
                memory_store = LangGraphMemoryStore(effective_store)
                settings_store = SqlMemorySettingsStore(sessionmaker)
                raw_extraction = os.environ.get("AGENT_MEMORY_EXTRACTION_ENABLED", "true")
                extraction_enabled = raw_extraction.strip().lower() not in (
                    "0",
                    "false",
                    "no",
                    "off",
                )
                memory_service = MemoryService(
                    memory_store,
                    settings_store=settings_store,
                    extractor=(
                        MemoryExtractor(_default_memory_llm()) if extraction_enabled else None
                    ),
                    enabled=memory_enabled_from_env(),
                )
            app.state.memory_service = memory_service
            app.state.memory_tasks = set()

            # 超时恢复依赖请求期的用户令牌；注入内存组件（测试）时不启动后台
            # sweeper，避免跨事件循环恢复不属于本进程的暂停图。
            if checkpointer is None and store is None:
                sweeper = ApprovalSweeper(
                    sessionmaker,
                    lambda row: _expire_approval(row),
                    timeout_seconds=_approval_timeout(),
                )
                app.state.approval_sweeper = sweeper
                sweeper.start()

            scheduler = getattr(app.state, "scheduler", None)
            if settings.scheduler_enabled and scheduler is not None:
                scheduler.start()
                scheduler_started = True
                logger.info(
                    "agent scheduler started (poll=%ss)",
                    settings.scheduler_poll_seconds,
                )

            yield
        finally:
            if scheduler_started:
                scheduler = getattr(app.state, "scheduler", None)
                if scheduler is not None:
                    with suppress(Exception):
                        await scheduler.stop()
            if sweeper is not None:
                await sweeper.stop()
            tasks: list[asyncio.Task[Any]] = list(getattr(app.state, "memory_tasks", ()) or ())
            for task in tasks:
                task.cancel()
            for task in tasks:
                with suppress(asyncio.CancelledError):
                    await task
            mcp_tools.reset_http_client(token)
            if persistence is not None:
                await persistence.__aexit__(None, None, None)
            await close_embedding_cache()
            await close_rerank_cache()
            await http_client.aclose()
            await engine.dispose()
            if settings.otel_enabled:
                shutdown_tracing()

    app = AgentApp(title="Agent Runtime", lifespan=lifespan)
    app.config = {
        "LLM_GATEWAY": llm_gateway,
        # 测试注入；None 时知识库请求按 AGENT_EMBEDDING_* 惰性构造（启动不连接）
        "EMBEDDING_PROVIDER": embedding_provider,
        "AGENT_SETTINGS": settings,
        "TOOL_BRIDGE_URL": mcp_url or os.environ.get("TOOL_BRIDGE_URL", DEFAULT_TOOL_BRIDGE_URL),
        "HUB_SERVER_URL": auth_url or os.environ.get("HUB_SERVER_URL", DEFAULT_HUB_SERVER_URL),
        "MAX_CONTENT_LENGTH": MAX_REQUEST_BYTES,
        "SQLALCHEMY_DATABASE_URI": database_url,
        "SQLALCHEMY_ENGINE_OPTIONS": {
            "connect_args": {"options": "-c timezone=utc"},
            "pool_pre_ping": True,
        },
    }
    app.state.engine = engine
    app.state.sessionmaker = sessionmaker
    app.state.http_client = None
    app.state.settings = settings
    app.state.checkpointer = checkpointer
    app.state.store = store
    app.state.memory_service = None
    app.state.memory_tasks = set()
    app.state.approval_sweeper = None
    app.state.auth_provider = HubTokenAuthProvider(app)
    app.state.scheduler = SchedulerWorker(app, poll_seconds=settings.scheduler_poll_seconds)
    app.state.run_agent_turn = None
    app.state.prompt_resolver = PromptResolver()
    # 审批/超时恢复需要用户令牌，但令牌不落库：进程内按 run/session 暂存。
    # 单进程部署可恢复；多 worker 命中其他进程时降级为明确错误（见风险说明）。

    def _default_memory_llm():
        """提炼器默认 LLM；注入网关优先，否则用环境里的生产配置。"""
        injected = app.config.get("LLM_GATEWAY")

        async def call(messages):
            config = LLMConfig(
                provider="injected" if injected is not None else "deepseek",
                base_url="" if injected is not None else "https://api.deepseek.com",
                api_key="" if injected is not None else os.environ.get("DEEPSEEK_API_KEY", ""),
                model=""
                if injected is not None
                else os.environ.get("DEEPSEEK_MODEL", "deepseek-chat"),
            )
            gateway = injected or LitellmGateway()
            return (await gateway.chat(messages, None, config)).content

        return call

    app.add_middleware(_RuntimeMiddleware, max_body=MAX_REQUEST_BYTES)
    # CORS 只放行前端开发服务器（部署时 nginx 同源反代，无需 CORS）；
    # 非白名单来源不返回 CORS 头，不开凭据、不开通配。
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(AuthUnavailable)
    async def _auth_unavailable_handler(request: Request, exc: AuthUnavailable):
        return JSONResponse(
            status_code=502,
            content={
                "detail": {
                    "code": "auth_unavailable",
                    "message": "登录服务暂时不可用，请稍后再试",
                }
            },
        )

    @app.exception_handler(LLMGatewayError)
    @app.exception_handler(DeepseekError)
    async def _deepseek_failed(request: Request, exc: Exception):
        if getattr(exc, "kind", None) == "timeout":
            return JSONResponse(
                status_code=504,
                content={
                    "detail": {
                        "code": "llm_timeout",
                        "message": "AI 服务响应超时，请稍后再试",
                    }
                },
            )
        return JSONResponse(
            status_code=502,
            content={
                "detail": {
                    "code": "llm_unavailable",
                    "message": "AI 服务暂时不可用，请稍后再试",
                }
            },
        )

    @app.exception_handler(ToolProxyError)
    async def _proxy_failed(request: Request, exc: ToolProxyError):
        return JSONResponse(
            status_code=502,
            content={"detail": {"code": "mcp_unavailable", "message": str(exc)}},
        )

    @app.exception_handler(ToolAuthError)
    async def _proxy_auth_failed(request: Request, exc: ToolAuthError):
        return JSONResponse(
            status_code=401,
            content={"detail": {"code": "unauthorized", "message": str(exc)}},
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.exception_handler(SkillError)
    async def _skill_failed(request: Request, exc: SkillError):
        return JSONResponse(
            status_code=exc.status,
            content={"detail": {"code": exc.code, "message": str(exc)}},
        )

    @app.exception_handler(SkillParseError)
    async def _skill_parse_failed(request: Request, exc: SkillParseError):
        return JSONResponse(
            status_code=400,
            content={"detail": {"code": "invalid_skill", "message": str(exc)}},
        )

    @app.exception_handler(KnowledgeError)
    async def _knowledge_failed(request: Request, exc: KnowledgeError):
        return JSONResponse(
            status_code=exc.status,
            content={"detail": {"code": exc.code, "message": str(exc)}},
        )

    @app.exception_handler(WorkspaceServiceError)
    async def _workspace_failed(request: Request, exc: WorkspaceServiceError):
        return JSONResponse(
            status_code=exc.status,
            content={"detail": {"code": exc.code, "message": str(exc)}},
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        return JSONResponse(
            status_code=500,
            content={
                "detail": {
                    "code": "internal_error",
                    "message": "服务器内部错误",
                }
            },
        )

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/metrics")
    async def metrics():
        """Prometheus 文本指标（无鉴权；仅供内部端口抓取，不经 gateway 暴露）。"""
        if not settings.metrics_enabled:
            _http_error(404, "metrics_disabled", "指标端点已关闭")
        return Response(
            content=metrics_payload(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    @app.get("/api/shared/sessions/{token}")
    async def shared_session_view(
        token: str,
        session: AsyncSession = Depends(get_session),
    ):
        """公开只读分享页：无鉴权，令牌即持有者能力；无效/撤销/过期统一 404。"""
        resolved = await resolve_share_token(session, token)
        if resolved is None:
            _http_error(404, "share_not_found", "分享链接不存在或已失效")
        link, chat_row = resolved
        return await build_public_transcript(session, chat_row=chat_row, link=link)

    async def _session_access(
        session: AsyncSession,
        session_id: str,
        kind: str,
        user: dict,
        *,
        min_role: str = ROLE_VIEWER,
    ) -> tuple[dict, WorkspaceAccess] | None:
        """查会话并按所属工作区校验角色；无访问返回 None，角色不足 403。"""
        return await get_session_access(session, session_id, kind, user["id"], min_role=min_role)

    async def _owned_session(
        session: AsyncSession,
        session_id: str,
        kind: str,
        user: dict,
        *,
        min_role: str = ROLE_VIEWER,
    ) -> dict | None:
        """查可访问的指定种类会话；不存在/无工作区访问/种类不符统一返回 None。"""
        result = await _session_access(session, session_id, kind, user, min_role=min_role)
        return None if result is None else result[0]

    async def _messages_payload(
        session: AsyncSession, session_id: str, user_id: int
    ) -> list[dict[str, Any]]:
        rows = await list_messages(session_id, session=session)
        assistant_ids = [row["id"] for row in rows if row["role"] == "assistant"]
        feedback = await feedback_map(session, user_id=user_id, message_ids=assistant_ids)
        citation_batches = await load_citation_batches(session, session_id)
        citations = attach_citations(rows, citation_batches)
        payload: list[dict[str, Any]] = []
        for row in rows:
            item: dict[str, Any] = {
                "id": row["id"],
                "role": row["role"],
                "content": row["content"],
                "reasoning": row.get("reasoning"),
                "skills": row.get("skills"),
                "suggested_actions": row.get("suggested_actions"),
                "session_refs": row.get("session_refs"),
                "image_attachments": row.get("image_attachments"),
                "structured_output": row.get("structured_output"),
                "created_at": row["created_at"].isoformat(),
            }
            if row["role"] == "assistant":
                item["feedback"] = feedback.get(row["id"])
                if citations.get(row["id"]):
                    item["citations"] = citations[row["id"]]
            payload.append(item)
        return payload

    async def _gateway_for(agent, override: dict | None, token: str):
        """选择网关：显式注入（测试/自定义）优先，否则生产 litellm。

        返回 ``(gateway, config, backend)``；backend 保留 Hub Server 的
        ``context_window`` 等预算字段（注入网关时为空 dict）。
        """
        if app.config.get("LLM_GATEWAY") is not None:
            return (
                app.config["LLM_GATEWAY"],
                LLMConfig(
                    provider="injected",
                    base_url="",
                    api_key="",
                    model="",
                    temperature=agent.temperature,
                ),
                {},
            )
        try:
            from .config_forward_proxy import fetch_backend_config as _fetch

            backend = await _fetch(app.config["TOOL_BRIDGE_URL"], token)
            effective = merge(backend, override)
        except (ModelConfigError, ConfigFetchError) as e:
            raise DeepseekError(e.kind, str(e)) from None
        provider = backend.get("provider")
        config = LLMConfig(
            provider=provider if isinstance(provider, str) and provider else "custom",
            base_url=effective.base_url,
            api_key=effective.api_key,
            model=effective.model,
            reasoning_effort=effective.reasoning_effort,
            temperature=agent.temperature,
            supports_effort=backend.get("supports_effort") is not False,
            supports_vision=backend.get("supports_vision") is not False,
            supports_response_format=backend.get("supports_response_format") is not False,
            fallback_models=effective.fallback_models,
        )
        resilient = ResilientGateway(
            LitellmGateway(),
            timeout_s=settings.llm_timeout_seconds,
            max_attempts=settings.llm_max_attempts,
            backoff_base_s=settings.llm_backoff_base_seconds,
            backoff_max_s=settings.llm_backoff_max_seconds,
            fallback_enabled=settings.llm_fallback_enabled,
        )
        return resilient, config, backend

    def _budget_config(config: LLMConfig, backend: dict | None) -> dict[str, Any]:
        """压缩预算配置：透传 Hub Server 的 context_window，测试可用环境变量覆盖。"""
        window = (backend or {}).get("context_window")
        if window is None:
            raw = os.environ.get("AGENT_CONTEXT_WINDOW")
            if raw:
                try:
                    window = int(raw)
                except ValueError:
                    window = None
        return {
            "provider": config.provider,
            "base_url": config.base_url,
            "model": config.model,
            "context_window": window,
        }

    async def _build_quota_guard(session: AsyncSession, user: dict) -> QuotaGuard | None:
        """配额预检并构造本次运行守卫；超限抛 429 quota_exceeded。"""
        if not settings.quota_enforcement_enabled:
            return None
        try:
            snapshot = await enforce_quota(session, user["id"])
        except QuotaExceeded as exc:
            raise HTTPException(
                status_code=429,
                detail={
                    "code": "quota_exceeded",
                    "message": str(exc),
                    "dimension": exc.dimension,
                    "limit": exc.limit,
                    "used": exc.used,
                    "resets_at": exc.resets_at.isoformat(),
                },
            ) from None
        return QuotaGuard.from_snapshot(snapshot)

    async def _record_usage_for_run(
        session: AsyncSession,
        *,
        user_id: int,
        workspace_id: str,
        session_id: str,
        run_id: str,
        agent_name: str,
        metrics: Any,
        config: LLMConfig,
        replace_run: bool = True,
    ) -> None:
        """把一次运行的模型用量写入账本；记账失败只记日志，不掩盖原始结果。"""
        data = (
            metrics.model_dump(mode="json")
            if hasattr(metrics, "model_dump")
            else dict(metrics or {})
        )
        # 兼容直接传入 AgentGraphState：其 metrics 字段才是运行指标。
        if isinstance(data.get("metrics"), dict) and not data.get("model_usage"):
            data = data["metrics"]
        model_usage = data.get("model_usage")
        rows: list[dict[str, Any]] = []
        if isinstance(model_usage, dict) and model_usage:
            for model, detail in model_usage.items():
                if not isinstance(detail, dict):
                    continue
                rows.append(
                    {
                        "provider": config.provider,
                        "model": str(model),
                        "prompt_tokens": int(detail.get("prompt_tokens") or 0),
                        "completion_tokens": int(detail.get("completion_tokens") or 0),
                        "cached_tokens": int(detail.get("cached_tokens") or 0),
                    }
                )
        else:
            prompt = int(data.get("prompt_tokens") or 0)
            completion = int(data.get("completion_tokens") or 0)
            if prompt or completion:
                rows.append(
                    {
                        "provider": config.provider,
                        "model": config.model,
                        "prompt_tokens": prompt,
                        "completion_tokens": completion,
                        "cached_tokens": int(data.get("cache_hit_tokens") or 0),
                    }
                )
        if not rows:
            return
        try:
            await record_usage(
                session,
                user_id=user_id,
                workspace_id=workspace_id,
                session_id=session_id,
                run_id=run_id,
                agent=agent_name,
                rows=rows,
                replace_run=replace_run,
            )
        except Exception:  # noqa: BLE001 - 记账失败不影响运行结果
            logger.exception("写入模型用量账本失败 run_id=%s", run_id)

    async def _ensure_thread(session: AsyncSession, session_id: str) -> str:
        row = await session.get(ChatSession, session_id)
        if row is None:
            _http_error(404, "not_found", "会话不存在")
        if not row.langgraph_thread_id:
            row.langgraph_thread_id = str(uuid.uuid4())
            await session.commit()
        return row.langgraph_thread_id

    async def _latest_ids(session: AsyncSession, session_id: str) -> tuple[int, int]:
        """checkpoint 游标：没有消息/事件时写 0（绝不能是 NULL）。"""
        message_id = await session.scalar(
            select(func.max(Message.id)).where(Message.session_id == session_id)
        )
        event_id = await session.scalar(
            select(func.max(AgentEvent.id)).where(AgentEvent.session_id == session_id)
        )
        return int(message_id or 0), int(event_id or 0)

    async def _run_rejected(session: AsyncSession, session_id: str, run_id: str) -> bool:
        """被拒绝的 run 不创建自动 checkpoint（规范要求）。"""
        rows = await ApprovalStore(session).list(session_id, status="rejected")
        return any(row["run_id"] == run_id for row in rows)

    async def _thread_has_state(thread_id: str | None) -> bool:
        saver = getattr(app.state, "checkpointer", None)
        if saver is None or not thread_id:
            return False
        try:
            tup = await saver.aget_tuple({"configurable": {"thread_id": thread_id}})
        except Exception:  # noqa: BLE001 - 读取失败按无状态处理
            return False
        return tup is not None

    async def _langgraph_checkpoint_id(thread_id: str | None) -> str | None:
        saver = getattr(app.state, "checkpointer", None)
        if saver is None or not thread_id:
            return None
        try:
            tup = await saver.aget_tuple({"configurable": {"thread_id": thread_id}})
        except Exception:  # noqa: BLE001 - checkpoint id 只是审计信息
            return None
        checkpoint = getattr(tup, "checkpoint", None) if tup is not None else None
        if isinstance(checkpoint, dict):
            value = checkpoint.get("id")
            return str(value) if value else None
        value = getattr(checkpoint, "id", None)
        return str(value) if value else None

    async def _call_tool(name: str, arguments: dict, token: str, url: str):
        return await mcp_tools.call_mcp_tool(
            name, arguments, token, url, client=app.state.http_client
        )

    async def _snapshot_state(
        *,
        agent,
        session: AsyncSession,
        session_id: str,
        user: dict,
        token: str,
        skill_ids: list[str],
        kb_ids: list[str],
        session_row: ChatSession | None,
    ) -> dict[str, Any]:
        summary_row = await get_active_summary(session, session_id)
        summary_version = int(summary_row["version"]) if summary_row else 0
        memory_ids: list[str] = []
        service = getattr(app.state, "memory_service", None)
        if service is not None:
            try:
                records = await service.store.list(user["id"], limit=1000)
                memory_ids = [
                    record.id for record in records if record.source_session_id == session_id
                ]
            except Exception:  # noqa: BLE001 - 快照不是关键路径
                memory_ids = []

        snapshots: list[dict[str, Any]] = []
        if agent.name == "resume" and token:
            try:
                snapshots = await collect_resumes(_call_tool, token, app.config["TOOL_BRIDGE_URL"])
            except Exception:  # noqa: BLE001 - Tool Bridge 不可达不阻塞 checkpoint
                snapshots = []

        return {
            "resume_snapshots": snapshots,
            "skill_ids": list(skill_ids),
            "kb_ids": list(kb_ids),
            "model_override": session_row.model_override if session_row else None,
            "reasoning_effort_override": (session_row.effort_override if session_row else None),
            "summary_id": summary_row["id"] if summary_row else None,
            "summary_version": summary_version,
            "memory_ids": memory_ids,
        }

    async def _create_checkpoint(
        *,
        agent,
        session: AsyncSession,
        session_id: str,
        user: dict,
        token: str,
        kind: str,
        run_id: str | None = None,
        label: str | None = None,
        stage: str | None = None,
        skill_ids: list[str] | None = None,
        kb_ids: list[str] | None = None,
        langgraph_thread_id: str | None = None,
        extra_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        row = await session.get(ChatSession, session_id)
        if row is None:
            _http_error(404, "not_found", "会话不存在")
        thread_id = langgraph_thread_id or row.langgraph_thread_id
        message_id, event_id = await _latest_ids(session, session_id)
        if skill_ids is None or kb_ids is None:
            bound_skills = await get_bound_skills(session, session_id, user, settings)
            bound_kbs = await get_bound_kbs(session, session_id, user, settings)
            skill_ids = skill_ids if skill_ids is not None else [s.id for s in bound_skills]
            kb_ids = kb_ids if kb_ids is not None else [k.id for k in bound_kbs]
        state = await _snapshot_state(
            agent=agent,
            session=session,
            session_id=session_id,
            user=user,
            token=token,
            skill_ids=skill_ids,
            kb_ids=kb_ids,
            session_row=row,
        )
        if stage:
            state["stage"] = stage
        if extra_state:
            state.update(extra_state)
        created = await CheckpointStore(session).create(
            session_id=session_id,
            kind=kind,
            label=label,
            run_id=run_id,
            message_id=message_id,
            event_id=event_id,
            langgraph_thread_id=thread_id,
            langgraph_checkpoint_id=await _langgraph_checkpoint_id(thread_id),
            state=state,
        )
        await EventStore(session).append(
            CheckpointCreatedEvent(
                session_id=session_id,
                run_id=run_id or "",
                agent=agent.name,
                checkpoint_id=created["id"],
                checkpoint_kind=kind,
                label=label,
            )
        )
        return created

    async def _create_auto_checkpoint(
        *,
        agent,
        session_id: str,
        user: dict,
        token: str,
        stage: str,
        label: str,
        run_id: str | None = None,
        skill_ids: list[str] | None = None,
        kb_ids: list[str] | None = None,
        langgraph_thread_id: str | None = None,
        extra_state: dict[str, Any] | None = None,
    ) -> None:
        """独立会话创建自动 checkpoint；失败不阻断运行。"""
        try:
            async with app.state.sessionmaker() as cp_session:
                await _create_checkpoint(
                    agent=agent,
                    session=cp_session,
                    session_id=session_id,
                    user=user,
                    token=token,
                    kind="auto",
                    run_id=run_id,
                    label=label,
                    stage=stage,
                    skill_ids=skill_ids,
                    kb_ids=kb_ids,
                    langgraph_thread_id=langgraph_thread_id,
                    extra_state=extra_state,
                )
        except Exception as exc:  # noqa: BLE001 - checkpoint 失败不影响主流程
            logger.warning("创建自动 checkpoint 失败 stage=%s (%s)", stage, type(exc).__name__)

    def _schedule_memory_ingest(
        *,
        user: dict,
        session_id: str,
        run_id: str,
        messages: list[dict[str, Any]],
        gateway,
        config: LLMConfig,
        extension_sink,
    ) -> None:
        service = getattr(app.state, "memory_service", None)
        if service is None or service.extractor is None:
            return

        async def extract(messages):
            response = await gateway.chat(messages, None, config)
            return response.content

        async def run_ingest():
            try:
                scoped = MemoryService(
                    service.store,
                    settings_store=service.settings_store,
                    extractor=MemoryExtractor(extract),
                    enabled=service.enabled,
                    similarity_threshold=service.similarity_threshold,
                    max_prompt_memories=service.max_prompt_memories,
                    prompt_token_budget=service.prompt_token_budget,
                )
                saved = await scoped.ingest_run(
                    user["id"],
                    messages,
                    source_session_id=session_id,
                    source_run_id=run_id,
                )
                if saved:
                    await extension_sink(
                        {
                            "kind": "memory_updated",
                            "session_id": session_id,
                            "run_id": run_id,
                            "count": len(saved),
                        }
                    )
            except Exception as exc:  # noqa: BLE001 - 提炼失败不影响聊天
                logger.warning("memory ingest failed (%s)", type(exc).__name__)

        task = asyncio.create_task(run_ingest())
        tasks = getattr(app.state, "memory_tasks", None)
        if tasks is not None:
            tasks.add(task)
            task.add_done_callback(tasks.discard)

    async def _web_search_context(
        token: str,
    ) -> tuple[list[str], ResolvedProvider | None]:
        """解析可选的 provider 列表与默认 provider；能力判断与会话 API 共用。"""
        if not settings.web_search_enabled:
            return [], None
        try:
            backend = await fetch_backend_config(app.config["TOOL_BRIDGE_URL"], token)
            fetch_failed = False
        except ConfigFetchError:
            # 读取失败时无法判断对话模型：auto 只认 Tavily Key；显式 deepseek
            # 仍可凭专用 Key / DEEPSEEK_API_KEY 判断。
            backend = {}
            fetch_failed = True
        if fetch_failed:
            return available_providers(settings), resolve_provider(settings)
        # 与 _gateway_for / merge() 的回退保持一致：没有库配置时按
        # DEEPSEEK_API_KEY + 官方 base URL 推断为 DeepSeek。
        llm_provider = backend.get("provider") or "custom"
        llm_base_url = backend.get("base_url") or "https://api.deepseek.com"
        llm_api_key = backend.get("api_key") or os.environ.get("DEEPSEEK_API_KEY", "")
        provider_value = llm_provider if isinstance(llm_provider, str) else "custom"
        base_url_value = llm_base_url if isinstance(llm_base_url, str) else None
        api_key_value = llm_api_key if isinstance(llm_api_key, str) else None
        return (
            available_providers(
                settings,
                llm_provider=provider_value,
                llm_base_url=base_url_value,
                llm_api_key=api_key_value,
            ),
            resolve_provider(
                settings,
                llm_provider=provider_value,
                llm_base_url=base_url_value,
                llm_api_key=api_key_value,
            ),
        )

    def _apply_web_search(agent, session_row, config):
        """会话开关开启且 provider 可用时，追加联网搜索工具与提示词。"""
        resolved = resolve_provider(
            settings,
            llm_provider=config.provider,
            llm_base_url=config.base_url,
            llm_api_key=config.api_key,
            session_provider=session_row.web_search_provider,
        )
        if (
            resolved is None
            or not bool(session_row.web_search_enabled)
            or not agent.web_search_enabled
        ):
            return agent, None
        return apply_web_search(agent, resolved.name), resolved

    def _configured_openapi_source():
        """返回进程内缓存的 OpenAPI 工具源（app.config 可显式注入/置 None 禁用）。"""
        if "OPENAPI_TOOL_SOURCE" in app.config:
            return app.config["OPENAPI_TOOL_SOURCE"]
        source = build_openapi_source_from_settings(settings)
        if source is not None:
            app.config["OPENAPI_TOOL_SOURCE"] = source
        return source

    def _agent_with_openapi(agent):
        """把配置的 OpenAPI 工具源追加到 agent 的 ToolBinding（保持 allow/deny）。"""
        source = _configured_openapi_source()
        if source is None:
            return agent
        if any(item is source for item in agent.tools.sources):
            return agent
        binding = ToolBinding(
            sources=tuple(agent.tools.sources) + (source,),
            allow=agent.tools.allow,
            deny=agent.tools.deny,
        )
        return agent.model_copy(update={"tools": binding})

    async def _agent_tool_specs(agent, token: str, user: dict) -> list[Any]:
        """列出 agent 的解析后 ToolSpec；动态来源失败时降级为空列表。"""
        try:
            ctx = ToolContext(
                token=token,
                tool_bridge_url=app.config["TOOL_BRIDGE_URL"],
                user_id=user["id"],
                session_id="",
                agent_name=agent.name,
                settings=settings,
                app_config=app.config,
            )
            configured = _agent_with_openapi(agent)
            return list((await resolve_tools(configured.tools, ctx)).specs)
        except Exception as e:  # noqa: BLE001 - 元数据接口不应因工具发现失败而 502
            logger.warning("列出 agent %s 的工具失败: %s", agent.name, e)
            return []

    async def _agent_tool_names(agent, token: str, user: dict) -> list[str]:
        """列出 agent 的工具名；动态来源失败时降级为空列表。"""
        return [spec.name for spec in await _agent_tool_specs(agent, token, user)]

    def _agent_with_workspace(
        agent,
        session_id: str,
        user: dict,
        workspace_id: str | None,
        *,
        owner_id: int | None = None,
    ):
        """按双重开关给 agent 追加工作区工具源，并构造会话所属的 Workspace。

        ``workspace_id`` 来自会话行；会话必须归属工作区，缺少时按配置错误处理。
        ``owner_id`` 是工作区所有者（共享工作区文件目录按所有者布局），缺省为
        当前用户。
        """
        source = build_workspace_source(settings, agent.workspace_tools)
        if source is None:
            return agent, None
        names = (
            {"glob", "grep"}
            if agent.name in ("planner", "planning")
            else {"terminal", "file_editor", "glob", "grep"}
        )
        allow = None if agent.tools.allow is None else agent.tools.allow | names
        binding = ToolBinding(
            sources=tuple(agent.tools.sources) + (source,),
            allow=allow,
            deny=agent.tools.deny,
        )
        if workspace_id is None:
            # 会话必须归属工作区；缺少时按配置错误处理，不落到任何隐式目录。
            raise WorkspaceConfigError("会话未归属工作区，无法启用工作区工具")
        workspace = Workspace(
            settings.workspace_root,
            user["id"] if owner_id is None else owner_id,
            workspace_id,
            settings,
        )
        tool_hint = "terminal/file_editor/glob/grep" if "terminal" in names else "glob/grep"
        workspace_note = (
            "当前会话有独立工作区。你可以使用可用的工作区工具"
            f"（{tool_hint}）创建、读取或修改文件、执行命令；"
            "用户要求生成文件时，把内容写入工作区并告知文件路径。"
            "工具调用可能触发审批。"
        )
        system_prompt = agent.system_prompt
        if workspace_note not in system_prompt:
            system_prompt = f"{system_prompt}\n\n{workspace_note}"
        return (
            agent.model_copy(update={"tools": binding, "system_prompt": system_prompt}),
            workspace,
        )

    async def _resolve_prompt_for_agent(
        agent,
        session: AsyncSession,
        session_id: str,
        user: dict,
    ):
        """按提示词注册表解析生效 system prompt；失败已由解析器降级为 preset。"""
        resolver = getattr(app.state, "prompt_resolver", None)
        return await resolve_agent_prompt(
            session,
            agent,
            session_id=session_id,
            user_id=user["id"],
            resolver=resolver,
        )

    async def _resolved_agent_registry(
        session: AsyncSession,
        session_id: str,
        user: dict,
    ):
        """为编排子 agent 解析同一会话的提示词版本（缓存命中时开销很小）。"""
        registry: dict[str, Any] = {}
        for name, spec in AGENTS.items():
            resolved_spec, _ = await _resolve_prompt_for_agent(spec, session, session_id, user)
            registry[name] = resolved_spec
        return registry

    async def _first_user_content(session: AsyncSession, session_id: str) -> str | None:
        """返回会话首条 user 消息正文；没有时返回 None。"""
        return await session.scalar(
            select(Message.content)
            .where(Message.session_id == session_id, Message.role == "user")
            .order_by(Message.id)
            .limit(1)
        )

    async def _last_user_content(session: AsyncSession, session_id: str) -> str | None:
        """返回会话最后一条 user 消息正文；没有时返回 None。"""
        return await session.scalar(
            select(Message.content)
            .where(Message.session_id == session_id, Message.role == "user")
            .order_by(Message.id.desc())
            .limit(1)
        )

    async def _suggested_actions_for(
        *,
        agent: Any,
        result: Any,
        user_message: str | None,
        gateway: Any,
        config: LLMConfig,
    ) -> list[dict] | None:
        """按 ``suggestion_mode`` 计算建议动作；增强信息失败不影响主回复。

        返回 ``None`` 表示 payload 不出现该字段（推荐关闭）；非 completed
        返回空数组供实时响应使用，调用方不得把它持久化到 assistant 消息。
        """
        if agent.suggestion_mode == "none":
            return None
        if result.stop_reason != "completed":
            return []
        if agent.suggestion_mode == "resume":
            return suggest_actions(result.reply, result.executed_tools)
        return await generate_topic_suggestions(
            gateway=gateway,
            config=config,
            user_message=user_message,
            assistant_reply=result.reply,
            settings=settings,
        )

    async def _maybe_generate_session_title(
        *,
        session: AsyncSession,
        session_id: str,
        session_row: ChatSession | None,
        user_message: str | None,
        assistant_reply: str | None,
        gateway,
        config: LLMConfig,
    ) -> None:
        """首轮完成后尝试生成标题；仅当标题为空且 user 消息恰好一条时执行。

        标题生成失败只记录日志，不改变 run 结果或响应内容。
        """
        if not settings.session_title_enabled:
            return
        try:
            if session_row is not None and session_row.title:
                return
            user_count = await session.scalar(
                select(func.count())
                .select_from(Message)
                .where(Message.session_id == session_id, Message.role == "user")
            )
            if int(user_count or 0) != 1:
                return
            if user_message is None:
                user_message = await _first_user_content(session, session_id)
            await generate_session_title(
                session=session,
                session_id=session_id,
                user_message=user_message,
                assistant_reply=assistant_reply,
                gateway=gateway,
                config=config,
                settings=settings,
            )
        except Exception as exc:  # noqa: BLE001 - 标题不阻塞主回复
            logger.warning("跳过会话标题生成 session_id=%s (%s)", session_id, type(exc).__name__)

    def _make_prepare_hook(
        *,
        session: AsyncSession,
        session_id: str,
        user: dict,
        gateway,
        config: LLMConfig,
        backend: dict | None,
        extension_sink,
        agent,
        token: str,
        run_id: str,
        skill_ids: list[str] | None,
        kb_ids: list[str] | None,
        quota_guard: QuotaGuard | None = None,
        on_aux_usage=None,
    ):
        """prepare_context 节点钩子：memory 注入 + 读取摘要 + 压缩。

        返回的状态更新只含可序列化数据与消息列表；summary/context_tokens 会
        写回图状态，压缩成功时镜像写入 session_summaries。
        """

        async def hook(state: dict[str, Any]) -> dict[str, Any]:
            messages = list(state.get("messages") or [])
            if not messages:
                return {}
            updates: dict[str, Any] = {}
            diagnostics: dict[str, Any] = dict(state.get("diagnostics") or {})
            working = list(messages)

            service = getattr(app.state, "memory_service", None)
            if service is not None:
                last_user = next((m for m in reversed(messages) if message_role(m) == "user"), None)
                query = message_content_text(last_user) if last_user is not None else None
                memory = await service.build_context(user["id"], query)
                # 空 memory 也记录签名，便于识别“从无到有/从有到无”的缓存变化。
                diagnostics["memory_signature"] = (
                    hashlib.sha256(memory.text.encode("utf-8")).hexdigest() if memory.text else ""
                )
                if memory.text:
                    for index, message in enumerate(working):
                        if message_role(message) != "system" or is_summary_message(message):
                            continue
                        existing = message_content_text(message)
                        working[index] = message.model_copy(
                            update={"content": f"{existing}\n\n{memory.text}"}
                        )
                        updates["memory"] = [record.to_value() for record in memory.memories]
                        updates["memory_context_tokens"] = memory.tokens
                        break

            summary_row = await get_active_summary(session, session_id)
            summary = state.get("summary") or (summary_row["sections"] if summary_row else None)
            if not isinstance(summary, dict):
                summary = None

            async def llm_call(prompt: list[dict[str, Any]]) -> Any:
                if quota_guard is not None and quota_guard.exceeded():
                    raise RuntimeError("quota exceeded")
                response = await gateway.chat(prompt, None, config)
                actual_model = response.model or config.model
                if quota_guard is not None:
                    quota_guard.consume(actual_model, config.provider, response.usage)
                if on_aux_usage is not None:
                    on_aux_usage(actual_model, response.usage)
                return response.content

            result = await compress_context(
                messages=working,
                summary=summary,
                model_config=_budget_config(config, backend),
                llm_call=llm_call,
                last_prompt_tokens=state.get("last_prompt_tokens"),
                last_estimated_tokens=state.get("context_tokens"),
            )
            stats = result.stats

            if stats.compressed:
                # 压缩结果尚未写回图状态，也尚未保存新摘要/事件：
                # 此时创建的是压缩前的产品级快照。
                await _create_auto_checkpoint(
                    agent=agent,
                    session_id=session_id,
                    user=user,
                    token=token,
                    stage="before_compression",
                    label="上下文压缩前",
                    run_id=run_id,
                    skill_ids=skill_ids,
                    kb_ids=kb_ids,
                )

            if result.messages is working:
                if working != messages:
                    # 只更新了 system prompt（memory），按 id 原位替换。
                    updates["messages"] = working
            else:
                removals = [
                    RemoveMessage(id=message.id)
                    for message in messages
                    if getattr(message, "id", None)
                ]
                updates["messages"] = [*removals, *result.messages]

            updates["context_tokens"] = stats.estimated_after
            updates["last_prompt_tokens"] = int(state.get("last_prompt_tokens") or 0)
            if result.summary is not None:
                updates["summary"] = result.summary
                updates["summary_version"] = stats.summary_version

            reset_reason = getattr(stats, "cache_reset_reason", None)
            if reset_reason:
                reasons = list(diagnostics.get("cache_reset_reasons") or [])
                if reset_reason not in reasons:
                    reasons.append(reset_reason)
                diagnostics["cache_reset_reasons"] = reasons

            if stats.compressed:
                if not stats.degraded and result.summary is not None:
                    try:
                        latest_message_id = await session.scalar(
                            select(func.max(Message.id)).where(Message.session_id == session_id)
                        )
                        await save_summary(
                            session,
                            session_id,
                            normalize_summary(result.summary),
                            covered_until_message_id=(
                                int(latest_message_id) if latest_message_id else None
                            ),
                        )
                    except Exception as exc:  # noqa: BLE001 - 摘要落库失败不阻塞
                        logger.warning("保存上下文摘要失败 (%s)", type(exc).__name__)
                await extension_sink(
                    {
                        "kind": "context_compressed",
                        "session_id": session_id,
                        "run_id": state.get("run_id"),
                        "agent": state.get("agent"),
                        "compressed": True,
                        "degraded": stats.degraded,
                        "estimated_before": stats.estimated_before,
                        "estimated_after": stats.estimated_after,
                        "summary_version": stats.summary_version,
                        "threshold_tokens": stats.trigger_tokens,
                        "degrade_reason": stats.degrade_reason,
                    }
                )
            updates["diagnostics"] = diagnostics
            return updates

        return hook

    async def _finish_run_with_diagnostics(
        run_store: RunStore,
        *,
        run_id: str,
        session_id: str,
        result: Any,
        config: LLMConfig,
    ) -> None:
        """把缓存诊断合并进运行指标后结束运行。"""
        diagnostics = dict(getattr(result, "diagnostics", None) or {})
        diagnostics.setdefault("model", config.model)
        diagnostics.setdefault("provider", config.provider)
        previous = await run_store.previous_metrics(session_id, exclude_run_id=run_id)
        reasons = list(diagnostics.get("cache_reset_reasons") or [])
        reasons.extend(_cache_reset_reasons(previous, diagnostics))
        deduped = list(dict.fromkeys(reason for reason in reasons if reason))

        metrics_obj = result.metrics
        metrics = (
            metrics_obj.model_dump(mode="json")
            if hasattr(metrics_obj, "model_dump")
            else dict(metrics_obj)
        )
        # 供应商未上报的缓存字段不落库，避免把“未上报”保存成 null/0。
        for key in (
            "cache_hit_tokens",
            "cache_miss_tokens",
            "cache_write_tokens",
        ):
            if metrics.get(key) is None:
                metrics.pop(key, None)
        if deduped:
            metrics["cache_reset_reasons"] = deduped
        for key in (
            "prefix_signature",
            "memory_signature",
            "model",
            "provider",
            "structured_output_error",
            "structured_retry_count",
            "prompt_source",
            "prompt_version_id",
            "prompt_version",
            "prompt_variant",
            "prompt_experiment_id",
            "prompt_experiment_name",
            "prompt_fallback_reason",
            "output_safety",
            "citations",
        ):
            value = diagnostics.get(key)
            if value is not None:
                metrics[key] = value
        await run_store.finish(run_id, result.stop_reason, metrics)

    async def _mark_unapplied_steerings(*, run_id: str, session_id: str, agent_name: str) -> None:
        try:
            async with app.state.sessionmaker() as steering_session:
                rows = await SteeringStore(steering_session).mark_unapplied(run_id=run_id)
                if not rows:
                    return
                event_store = EventStore(steering_session)
                for row in rows:
                    await event_store.append(
                        SteeringUnappliedEvent(
                            session_id=session_id,
                            run_id=run_id,
                            agent=agent_name,
                            steering_id=row.id,
                            content=row.content,
                        )
                    )
        except Exception:  # noqa: BLE001 - 收尾失败不影响运行结果
            logger.exception("标记未应用补充要求失败 run_id=%s", run_id)

    def _result_metadata_fields(result: Any) -> dict[str, Any]:
        """把输出安全/引用校验元数据放进同步响应与 SSE done 载荷。"""
        diagnostics = getattr(result, "diagnostics", None) or {}
        fields: dict[str, Any] = {}
        if isinstance(diagnostics.get("output_safety"), dict):
            fields["output_safety"] = diagnostics["output_safety"]
        if isinstance(diagnostics.get("citations"), dict):
            fields["citations"] = diagnostics["citations"]
        return fields

    def _record_output_safety_metrics(agent_name: str, result: Any) -> None:
        diagnostics = getattr(result, "diagnostics", None) or {}
        enabled = bool(settings.metrics_enabled)
        safety = diagnostics.get("output_safety")
        if isinstance(safety, dict) and safety:
            record_output_safety(
                agent_name,
                str(safety.get("action") or "none"),
                safety.get("categories") or (),
                enabled=enabled,
            )
        citations = diagnostics.get("citations")
        if isinstance(citations, dict) and citations:
            record_citation_check(
                agent_name,
                bool(citations.get("required")),
                bool(citations.get("ok")),
                enabled=enabled,
            )

    async def _record_output_safety_audit(
        *,
        user_id: int,
        agent_name: str,
        session_id: str,
        run_id: str,
        result: Any,
    ) -> None:
        diagnostics = getattr(result, "diagnostics", None) or {}
        safety = diagnostics.get("output_safety")
        if not isinstance(safety, dict) or not safety.get("blocked"):
            return
        try:
            async with app.state.sessionmaker() as audit_session:
                record_audit(
                    audit_session,
                    user_id=user_id,
                    actor_type="user",
                    action="output.blocked",
                    resource_type="session",
                    resource_id=session_id,
                    detail={
                        "agent": agent_name,
                        "run_id": run_id,
                        "categories": list(safety.get("categories") or []),
                        "reasons": list(safety.get("reasons") or []),
                    },
                )
                await audit_session.commit()
        except Exception as exc:  # noqa: BLE001 - 审计失败不影响聊天
            logger.warning("写入输出拦截审计失败 (%s)", type(exc).__name__)

    async def _run_agent_turn(
        agent_name: str,
        body: ChatBody,
        token: str,
        user: dict,
        session: AsyncSession,
        *,
        token_sink: TokenSink | None = None,
        reasoning_sink: Callable[[str, str], Awaitable[None] | None] | None = None,
        usage_sink: UsageSink | None = None,
        event_forward: Any | None = None,
        session_ready: Callable[[str], Awaitable[None]] | None = None,
        run_ready: Callable[[str, str], Awaitable[None]] | None = None,
    ):
        """统一 agent 运行：校验、会话、运行、事件落库、统一 run 响应。

        同步端点与 SSE 端点共用本函数；``token_sink`` 用于文本增量，
        ``reasoning_sink`` 用于思考内容增量，``event_forward`` 用于实时转发
        已落库事件（工具状态）。
        """
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        agent_spec = agent

        if body.response_schema is not None:
            try:
                validate_response_schema(body.response_schema)
            except ResponseSchemaError as exc:
                _http_error(400, "invalid_response_schema", str(exc))
        if body.structured_retries is not None and not (
            0 <= body.structured_retries <= MAX_STRUCTURED_RETRIES
        ):
            _http_error(
                400,
                "invalid_request",
                f"structured_retries 必须在 0..{MAX_STRUCTURED_RETRIES} 之间",
            )
        resolved_images = []
        if body.image_attachments:
            try:
                resolved_images = await resolve_image_attachments(
                    session,
                    user_id=user["id"],
                    attachments=body.image_attachments,
                    settings=settings,
                )
            except ImageAttachmentError as exc:
                _http_error(400, exc.code, str(exc))
        image_metadata = [image.metadata() for image in resolved_images]
        effective_schema = (
            body.response_schema if body.response_schema is not None else agent.response_schema
        )
        effective_structured_retries = (
            body.structured_retries
            if body.structured_retries is not None
            else agent.structured_retries
        )

        providers, default_provider = await _web_search_context(token)
        requested_provider = (body.web_search_provider or "").strip().lower() or None
        if requested_provider is not None and requested_provider not in PROVIDER_NAMES:
            _http_error(
                400,
                "invalid_request",
                "web_search_provider 只能是 deepseek 或 tavily",
            )
        if requested_provider is not None and requested_provider not in providers:
            _http_error(400, "web_search_not_supported", "该搜索源当前不可用")
        if body.web_search:
            if not agent_spec.web_search_enabled:
                _http_error(400, "web_search_not_supported", "该 agent 不支持联网搜索")
            if not providers or (requested_provider is None and default_provider is None):
                _http_error(
                    400,
                    "web_search_not_supported",
                    "联网搜索当前不可用（未配置搜索服务或已关闭）",
                )

        async def _resolve_skills(skill_ids: list[str]):
            if skill_ids and not agent_spec.skills_enabled:
                _http_error(400, "skills_not_supported", "该 agent 不支持技能")
            return await resolve_skill_ids(session, skill_ids, user, settings)

        async def _resolve_kbs(kb_ids: list[str]):
            if kb_ids and not agent_spec.knowledge_enabled:
                _http_error(400, "knowledge_not_supported", "该 agent 不支持知识库")
            return await resolve_kb_ids(session, kb_ids, user, settings)

        # 配额预检放在会话/工作区创建之前：超限请求不留下空会话。
        quota_guard = await _build_quota_guard(session, user)

        requested_skills = (
            await _resolve_skills(body.skill_ids) if body.skill_ids is not None else None
        )
        requested_kbs = await _resolve_kbs(body.kb_ids) if body.kb_ids is not None else None

        session_id = body.session_id
        if session_id is None:
            # 新会话：指定工作区（需要 editor 及以上），缺省懒创建并落到默认工作区。
            if body.workspace_id is not None:
                target_access = await require_workspace_access(
                    session, body.workspace_id, user["id"], min_role=ROLE_EDITOR
                )
                workspace_id = target_access.workspace.id
            else:
                default = await ensure_default_workspace(user["id"], session)
                workspace_id = default.id
            draft_id = body.draft_session_id
            if draft_id is not None:
                if not _is_uuid(draft_id):
                    _http_error(400, "invalid_session_id", "draft_session_id 必须是 UUID")
                existing = await get_session_row(draft_id, session=session)
                if existing is not None:
                    # 允许客户端在网络重试时用同一草稿 id；会话必须属于同范围。
                    if (
                        existing["user_id"] != user["id"]
                        or existing["kind"] != agent.name
                        or existing["workspace_id"] != workspace_id
                    ):
                        _http_error(404, "not_found", "会话不存在")
                    session_id = draft_id
                else:
                    session_id = await create_session(
                        user["id"],
                        agent.name,
                        workspace_id,
                        session=session,
                        session_id=draft_id,
                        web_search_enabled=bool(body.web_search),
                        web_search_provider=requested_provider,
                    )
            else:
                session_id = await create_session(
                    user["id"],
                    agent.name,
                    workspace_id,
                    session=session,
                    web_search_enabled=bool(body.web_search),
                    web_search_provider=requested_provider,
                )
            if requested_skills is not None:
                await set_session_skills(session, session_id, requested_skills)
            if requested_kbs is not None:
                await set_session_kbs(session, session_id, requested_kbs)
        else:
            owned = await _owned_session(
                session, session_id, agent.name, user, min_role=ROLE_EDITOR
            )
            if owned is None:
                _http_error(404, "not_found", "会话不存在")
            if body.workspace_id is not None and body.workspace_id != owned["workspace_id"]:
                _http_error(
                    400,
                    "workspace_mismatch",
                    "已有会话不属于指定工作区",
                )
            if requested_skills is not None:
                await set_session_skills(session, session_id, requested_skills)
            if requested_kbs is not None:
                await set_session_kbs(session, session_id, requested_kbs)
            if body.web_search is not None or body.web_search_provider is not None:
                row = await session.get(ChatSession, session_id)
                if row is not None:
                    changed = False
                    if body.web_search is not None and row.web_search_enabled != bool(
                        body.web_search
                    ):
                        row.web_search_enabled = bool(body.web_search)
                        changed = True
                    if (
                        body.web_search_provider is not None
                        and row.web_search_provider != requested_provider
                    ):
                        row.web_search_provider = requested_provider
                        changed = True
                    if changed:
                        await session.commit()

        session_row = await session.get(ChatSession, session_id)
        if session_row is None:
            _http_error(404, "not_found", "会话不存在")
        workspace_access = await require_workspace_access(
            session, session_row.workspace_id, user["id"], min_role=ROLE_EDITOR
        )
        if session_ready is not None:
            # 尽早把 session_id 交给流式执行器：新会话首次发送后在首个 token
            # 之前断开时，也能据此请求取消，而不是让运行继续跑完。
            await session_ready(session_id)
        thread_id = await _ensure_thread(session, session_id)
        override = {
            "model": session_row.model_override,
            "reasoning_effort": session_row.effort_override,
        }

        agent = _agent_with_openapi(agent)
        agent, prompt_diagnostics = await _resolve_prompt_for_agent(
            agent, session, session_id, user
        )
        orchestration_registry = (
            await _resolved_agent_registry(session, session_id, user)
            if agent.name == "planning"
            else AGENTS
        )
        agent, workspace = _agent_with_workspace(
            agent,
            session_id,
            user,
            session_row.workspace_id,
            owner_id=workspace_access.owner_id,
        )
        bound_skills = (
            requested_skills
            if requested_skills is not None
            else await get_bound_skills(session, session_id, user, settings)
        )
        bound_kbs = (
            requested_kbs
            if requested_kbs is not None
            else await get_bound_kbs(session, session_id, user, settings)
        )
        agent = apply_knowledge(agent, bound_kbs, settings)
        agent = apply_skills(agent, bound_skills, settings)
        bound_skill_ids = [skill.id for skill in bound_skills]
        bound_skill_names = {skill.name for skill in bound_skills}
        bound_kb_ids = [kb.id for kb in bound_kbs]
        # 本轮技能快照只随用户消息落库，供历史按轮重建技能标识；
        # 不参与 skill 绑定、权限或模型可见范围。
        skill_snapshot = [
            {"id": skill.id, "name": skill.name, "title": skill.title} for skill in bound_skills
        ]

        # 联网搜索依赖生效模型 provider 与搜索 Key；必须在构建 messages 之前
        # 决定是否追加工具与 system prompt。
        gateway, config, backend = await _gateway_for(agent, override, token)
        agent, resolved_web_search = _apply_web_search(agent, session_row, config)
        # 统一安全策略必须在所有动态提示词（工作区/知识库/技能/联网）之后追加。
        agent = apply_prompt_security(agent, settings)
        if effective_schema is not None or body.structured_retries is not None:
            agent = agent.model_copy(
                update={
                    "response_schema": effective_schema,
                    "structured_retries": effective_structured_retries,
                }
            )
        if resolved_images and not config.supports_vision:
            _http_error(400, "vision_not_supported", "当前模型不支持图片输入")

        # 文件引用：读取工作区文本文件并注入本轮模型上下文。必须在创建 run
        # 之前解析，非法引用返回 400 且不留下运行记录。
        # 当前轮正文同样剥离任意位置命中本轮技能名的标记；文件引用内容
        # 追加在剥离之后，避免把引用文件里的斜杠文本误当成技能调用。
        model_message = _strip_skill_invocation(
            strip_dangerous_controls(body.message), bound_skill_names
        )

        # 会话引用：同样在创建 run 之前解析；非法/越权/当前会话/数量超限返回
        # 400 且不留下运行记录。模型消息先剥离已解析 id 的标记，再在文件引用
        # 块之后追加会话数据块。
        session_references = []
        if body.session_refs:
            try:
                session_references = await resolve_session_references(
                    session,
                    session_row.workspace_id,
                    session_id,
                    body.session_refs,
                    user["id"],
                    settings.session_ref_max_sessions,
                    settings.session_ref_max_messages,
                    settings.session_ref_max_chars,
                    settings.session_ref_total_chars,
                    allow_workspace_sessions=True,
                    selected_messages=body.session_ref_messages,
                )
            except SessionReferenceError as exc:
                _http_error(400, "invalid_session_ref", str(exc))
            model_message = _strip_session_references(
                model_message, {ref.session_id for ref in session_references}
            )
        session_ref_snapshot = (
            serialize_session_references(session_references) if session_references else None
        )

        if body.file_refs:
            # 粘贴附件按会话隔离：pasted/ 路径必须是当前会话目录下的文件。
            # 在读取文件与创建 run 之前拒绝，避免注入其他会话内容或留下运行。
            pasted_prefix = f"{workspace_files.PASTED_DIRNAME}/{session_id}/"
            for ref in body.file_refs:
                if ref.startswith(f"{workspace_files.PASTED_DIRNAME}/") and not ref.startswith(
                    pasted_prefix
                ):
                    _http_error(
                        400,
                        "invalid_file_ref",
                        "粘贴附件路径不属于当前会话",
                    )
            _workspace_row, workspace_base = await _workspace_base(
                session, session_row.workspace_id, user, access=workspace_access
            )
            try:
                refs = await run_in_threadpool(
                    resolve_file_references,
                    workspace_base,
                    body.file_refs,
                    max_files=settings.file_ref_max_files,
                    max_bytes=settings.file_ref_max_bytes,
                    max_total_bytes=settings.file_ref_total_bytes,
                )
            except (FileReferenceError, WorkspacePathInvalid) as exc:
                _http_error(400, "invalid_file_ref", str(exc))
            rendered = render_file_references(refs)
            if rendered:
                model_message = f"{model_message}\n\n{rendered}"

        if session_references:
            rendered_sessions = render_session_references(session_references)
            if rendered_sessions:
                model_message = f"{model_message}\n\n{rendered_sessions}"

        # 本次用户消息：有图片时转为 OpenAI 多模态内容块，无图片保持纯字符串。
        model_content = build_user_content(
            model_message, [image.content_part() for image in resolved_images]
        )

        # 历史要先取再追加：build_messages 会把本次消息拼在末尾。
        # 展示层保留 `/skill-name` 与 `@session:` 标记，模型历史仍用剥离后的
        # 正文；旧消息的会话引用按持久化快照的 id 剥离。历史图片按已持久化
        # 的附件元数据重新读取资产（已删除/失效则仅保留文本），且只为会进入
        # 模型上下文的最近 history_limit 条解析，避免无谓读取旧图。
        history_rows = await list_messages(session_id, session=session)
        recent_start = (
            max(0, len(history_rows) - agent.history_limit) if agent.history_limit > 0 else 0
        )
        history_for_model: list[dict[str, Any]] = []
        for index, history_row in enumerate(history_rows):
            if history_row.get("role") != "user":
                history_for_model.append(dict(history_row))
                continue
            stripped_content = _strip_session_references(
                _strip_skill_invocation(history_row.get("content") or "", bound_skill_names),
                _session_ref_ids(history_row.get("session_refs")),
            )
            history_content: Any = stripped_content
            stored_images = history_row.get("image_attachments") or []
            if stored_images and index >= recent_start and config.supports_vision:
                history_images = await resolve_stored_images(
                    session,
                    user_id=user["id"],
                    metadata=stored_images,
                    settings=settings,
                )
                if history_images:
                    history_content = build_user_content(
                        stripped_content,
                        [image.content_part() for image in history_images],
                    )
            history_for_model.append({**history_row, "content": history_content})

        collected_usage: dict[str, Any] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cache_hit_tokens": 0,
        }

        async def tracked_usage(delta: Usage, agent_name: str) -> None:
            _merge_usage_into_collected(collected_usage, delta)
            if usage_sink is not None:
                outcome = usage_sink(delta, agent_name)
                if inspect.isawaitable(outcome):
                    await outcome

        run_store = RunStore(session)
        try:
            run_id = await run_store.start(session_id, agent.name)
        except SessionBusy:
            _http_error(409, "session_busy", "该会话已有运行中的请求，请稍后再试")
        if run_ready is not None:
            # 首个 token 前把 run/session 标识交给流式执行器，前端据此即可取消。
            await run_ready(session_id, run_id)

        # 会话历史展示用户原始输入（含 `/skill-name` 调用）；模型上下文仍用
        # 剥离后的 model_message，避免把斜杠命令当成普通指令。
        await append_message(
            session_id,
            "user",
            body.display_message or body.message,
            session=session,
            skills=skill_snapshot,
            session_refs=session_ref_snapshot,
            image_attachments=image_metadata or None,
        )
        messages = build_agent_messages(
            history_for_model, model_content, agent.system_prompt, agent.history_limit
        )
        # system prompt 使用稳定 id：同一 thread 的后续轮次（delta input）按 id
        # 替换，而不是追加第二条 system 消息。
        system_id = f"system:{thread_id}"
        messages[0]["id"] = system_id
        input_state: dict[str, Any] | None = None
        if await _thread_has_state(thread_id):
            latest_message_id = await session.scalar(
                select(func.max(Message.id)).where(Message.session_id == session_id)
            )
            input_state = {
                "messages": [
                    SystemMessage(content=agent.system_prompt, id=system_id),
                    HumanMessage(
                        content=model_content,
                        id=f"msg:{int(latest_message_id)}" if latest_message_id else None,
                    ),
                ],
                "run_id": run_id,
                "session_id": session_id,
                "agent": agent.name,
                "cancel_requested": False,
                "context_influenced": bool(body.file_refs or body.session_refs),
                "phase": "loop",
                "loop_iterations": 0,
                "step_count": 0,
                "pending_tool_calls": [],
                "metrics": {},
                "diagnostics": {},
                # 思考内容是每次运行的累计值，新的一轮必须从空开始，
                # 否则会把上一轮的 reasoning 串到本轮助手消息里。
                "reasoning": "",
                "executed_tools": [],
                "last_text": "",
                "reply": None,
                "stop_reason": None,
                "finished": False,
                "approval": None,
                "structured_output": None,
                "structured_output_error": None,
                "structured_retry_count": 0,
                "structured_retry_pending": False,
                "citation_sources": [],
                "citation_retry_count": 0,
                "citation_retry_pending": False,
                "citations": None,
                "output_safety": {},
            }
        event_store = EventStore(session)

        async def sink(event):
            await event_store.append(event)
            if event_forward is not None:
                await event_forward(event)
            if getattr(event, "kind", None) == "tool_result":
                await _create_auto_checkpoint(
                    agent=agent,
                    session_id=session_id,
                    user=user,
                    token=token,
                    stage="tool_result",
                    label=f"工具 {event.tool_name}",
                    run_id=run_id,
                    skill_ids=bound_skill_ids,
                    kb_ids=bound_kb_ids,
                    extra_state=_tool_result_extra_state(event),
                )

        async def extension_sink(event: dict[str, Any]) -> None:
            converted = _extension_event(event)
            if converted is None:
                return
            async with app.state.sessionmaker() as ext_session:
                await EventStore(ext_session).append(converted)
            if event_forward is not None and getattr(converted, "kind", "").startswith("steering_"):
                await event_forward(converted)

        async def steering_hook(step: int) -> list[dict[str, Any]]:
            async with app.state.sessionmaker() as steering_session:
                rows = await SteeringStore(steering_session).consume_pending(
                    run_id=run_id, step=step
                )
                return [{"id": row.id, "content": row.content} for row in rows]

        async def cancel_check() -> bool:
            return await RunStore(session).is_cancelled(run_id)

        try:
            prepare_hook = _make_prepare_hook(
                session=session,
                session_id=session_id,
                user=user,
                gateway=gateway,
                config=config,
                backend=backend,
                extension_sink=extension_sink,
                agent=agent,
                token=token,
                run_id=run_id,
                skill_ids=bound_skill_ids,
                kb_ids=bound_kb_ids,
                quota_guard=quota_guard,
                on_aux_usage=lambda model, usage: _merge_aux_usage(collected_usage, model, usage),
            )
            ctx = ToolContext(
                token=token,
                tool_bridge_url=app.config["TOOL_BRIDGE_URL"],
                user_id=user["id"],
                session_id=session_id,
                agent_name=agent.name,
                workspace_id=session_row.workspace_id,
                workspace=workspace,
                db_session=session,
                settings=settings,
                app_config=app.config,
                extra={
                    "skill_ids": bound_skill_ids,
                    "kb_ids": bound_kb_ids,
                    "langgraph_thread_id": thread_id,
                    "prepare_context_hook": prepare_hook,
                    "event_extension_sink": extension_sink,
                    "steering_hook": steering_hook,
                    "context_influenced": bool(body.file_refs or body.session_refs),
                },
            )
            if quota_guard is not None:
                ctx.extra["quota_guard"] = quota_guard
            if resolved_web_search is not None:
                ctx.extra["web_search"] = resolved_web_search
            if body.require_citations is not None:
                ctx.extra["require_citations"] = bool(body.require_citations)
            if agent.name == "planning":
                result = await run_orchestrated(
                    agent,
                    messages,
                    gateway,
                    config,
                    ctx,
                    orchestration_registry,
                    event_sink=sink,
                    run_id=run_id,
                    checkpointer=app.state.checkpointer,
                    thread_id=thread_id,
                    input_state=input_state,
                    token_sink=token_sink,
                    reasoning_sink=reasoning_sink,
                    usage_sink=tracked_usage,
                )
            else:
                result = await run_agent_runtime(
                    agent,
                    messages,
                    gateway,
                    config,
                    ctx,
                    event_sink=sink,
                    run_id=run_id,
                    cancel_check=cancel_check,
                    checkpointer=app.state.checkpointer,
                    thread_id=thread_id,
                    input_state=input_state,
                    token_sink=token_sink,
                    reasoning_sink=reasoning_sink,
                    usage_sink=tracked_usage,
                )
        except AgentInterrupted as exc:
            # 等待审批：run 保持 running（会话继续互斥），不写 assistant 消息。
            paused_thread = exc.thread_id or thread_id
            approval = await ApprovalStore(session).create(
                session_id=session_id,
                run_id=run_id,
                agent=agent.name,
                tool=str(exc.tool or "unknown"),
                arguments={
                    "summary": exc.arguments_summary or {},
                    "detail": exc.detail,
                    "influenced_by_untrusted": exc.influenced_by_untrusted,
                    "risk_level": exc.risk_level,
                    "risk_reason": exc.risk_reason,
                    "sink_decision": exc.sink_decision,
                },
                langgraph_thread_id=paused_thread,
                encrypted_token=encrypt_token(token),
            )
            await _create_auto_checkpoint(
                agent=agent,
                session_id=session_id,
                user=user,
                token=token,
                stage="before_approval",
                label=f"审批 {exc.tool or '工具'}",
                run_id=run_id,
                skill_ids=bound_skill_ids,
                kb_ids=bound_kb_ids,
                langgraph_thread_id=paused_thread,
            )
            await extension_sink(
                {
                    "kind": "approval_requested",
                    "session_id": session_id,
                    "run_id": run_id,
                    "agent": agent.name,
                    "tool": approval["tool"],
                    "approval_id": approval["id"],
                    "arguments_summary": exc.arguments_summary or {},
                }
            )
            await _record_usage_for_run(
                session,
                user_id=user["id"],
                workspace_id=session_row.workspace_id,
                session_id=session_id,
                run_id=run_id,
                agent_name=agent.name,
                metrics=(getattr(exc, "state", None) or {}).get("metrics") or collected_usage,
                config=config,
            )
            return {
                "run_id": run_id,
                "session_id": session_id,
                "status": "requires_approval",
                "approval": _approval_payload(approval),
            }
        except asyncio.CancelledError:
            # 流式连接断开/进程取消：确保运行记录离开 running，避免会话永久 409。
            await _record_usage_for_run(
                session,
                user_id=user["id"],
                workspace_id=session_row.workspace_id,
                session_id=session_id,
                run_id=run_id,
                agent_name=agent.name,
                metrics=collected_usage,
                config=config,
            )
            with suppress(Exception):
                await run_store.finish(run_id, "cancelled")
            await _mark_unapplied_steerings(
                run_id=run_id, session_id=session_id, agent_name=agent.name
            )
            raise
        except Exception:
            # 事件已尽量落库；运行记录必须离开 running，避免会话永久 409
            await _record_usage_for_run(
                session,
                user_id=user["id"],
                workspace_id=session_row.workspace_id,
                session_id=session_id,
                run_id=run_id,
                agent_name=agent.name,
                metrics=collected_usage,
                config=config,
            )
            try:
                await run_store.finish(run_id, "error")
            except Exception:  # noqa: BLE001 - 保留原始异常
                logger.exception("标记运行失败时出错 run_id=%s", run_id)
            await _mark_unapplied_steerings(
                run_id=run_id, session_id=session_id, agent_name=agent.name
            )
            raise

        if prompt_diagnostics:
            merged_diagnostics = dict(getattr(result, "diagnostics", None) or {})
            merged_diagnostics.update(prompt_diagnostics)
            result.diagnostics = merged_diagnostics
        await _finish_run_with_diagnostics(
            run_store,
            run_id=run_id,
            session_id=session_id,
            result=result,
            config=config,
        )
        await _mark_unapplied_steerings(run_id=run_id, session_id=session_id, agent_name=agent.name)
        _record_output_safety_metrics(agent.name, result)
        await _record_output_safety_audit(
            user_id=user["id"],
            agent_name=agent.name,
            session_id=session_id,
            run_id=run_id,
            result=result,
        )
        await _record_usage_for_run(
            session,
            user_id=user["id"],
            workspace_id=session_row.workspace_id,
            session_id=session_id,
            run_id=run_id,
            agent_name=agent.name,
            metrics=result.metrics,
            config=config,
        )
        reasoning = _redacted_reasoning(result)
        structured_output = getattr(result, "structured_output", None)
        structured_output_error = (getattr(result, "diagnostics", None) or {}).get(
            "structured_output_error"
        )
        # 先算建议动作，再与 assistant 消息一起落库；payload 复用同一份列表，
        # 保证实时响应与历史完全一致且不重复调用推荐模型。
        suggested_actions = await _suggested_actions_for(
            agent=agent,
            result=result,
            user_message=body.message,
            gateway=gateway,
            config=config,
        )
        await append_message(
            session_id,
            "assistant",
            result.reply,
            session=session,
            reasoning=reasoning or None,
            suggested_actions=(suggested_actions if result.stop_reason == "completed" else None),
            structured_output=structured_output,
        )
        if result.stop_reason not in (
            "error",
            "cancelled",
            "quota_exceeded",
            "structured_output_invalid",
        ) and not (quota_guard is not None and quota_guard.exceeded()):
            await _maybe_generate_session_title(
                session=session,
                session_id=session_id,
                session_row=session_row,
                user_message=body.message,
                assistant_reply=result.reply,
                gateway=gateway,
                config=config,
            )

        payload: dict[str, Any] = {
            "run_id": run_id,
            "session_id": session_id,
            "status": "completed",
            "reply": result.reply,
            "reasoning": reasoning,
            "stop_reason": result.stop_reason,
        }
        if suggested_actions is not None:
            payload["suggested_actions"] = suggested_actions
        if structured_output is not None:
            payload["structured_output"] = structured_output
        if structured_output_error:
            payload["structured_output_error"] = structured_output_error
        payload.update(_result_metadata_fields(result))

        if result.stop_reason not in ("error", "cancelled", "structured_output_invalid"):
            try:
                if not await _run_rejected(session, session_id, run_id):
                    await _create_checkpoint(
                        agent=agent,
                        session=session,
                        session_id=session_id,
                        user=user,
                        token=token,
                        kind="auto",
                        run_id=run_id,
                        label="本轮结束",
                        stage="turn_end",
                        skill_ids=bound_skill_ids,
                        kb_ids=bound_kb_ids,
                    )
            except Exception as exc:  # noqa: BLE001 - checkpoint 失败不影响聊天
                logger.warning("创建自动 checkpoint 失败 (%s)", type(exc).__name__)

        memory_messages = [
            {"role": row["role"], "content": content_to_text(row.get("content"))}
            for row in history_for_model
        ]
        memory_messages.extend(
            [
                {"role": "user", "content": body.message},
                {"role": "assistant", "content": result.reply},
            ]
        )
        if result.stop_reason not in (
            "error",
            "cancelled",
            "quota_exceeded",
            "structured_output_invalid",
        ) and not (quota_guard is not None and quota_guard.exceeded()):
            _schedule_memory_ingest(
                user=user,
                session_id=session_id,
                run_id=run_id,
                messages=memory_messages,
                gateway=gateway,
                config=config,
                extension_sink=extension_sink,
            )

        return payload

    async def _agent_for_session(
        agent_name: str,
        session: AsyncSession,
        session_id: str,
        user: dict,
        *,
        requested_skills=None,
        requested_kbs=None,
    ):
        spec = get_agent(agent_name)
        if spec is None:
            _http_error(404, "not_found", "agent 不存在")
        session_row = await session.get(ChatSession, session_id)
        if session_row is None:
            _http_error(404, "not_found", "会话不存在")
        spec = _agent_with_openapi(spec)
        resolved_spec, prompt_diagnostics = await _resolve_prompt_for_agent(
            spec, session, session_id, user
        )
        agent, workspace = _agent_with_workspace(
            resolved_spec, session_id, user, session_row.workspace_id
        )
        bound_skills = (
            requested_skills
            if requested_skills is not None
            else await get_bound_skills(session, session_id, user, settings)
        )
        bound_kbs = (
            requested_kbs
            if requested_kbs is not None
            else await get_bound_kbs(session, session_id, user, settings)
        )
        agent = apply_knowledge(agent, bound_kbs, settings)
        agent = apply_skills(agent, bound_skills, settings)
        return (
            agent,
            workspace,
            [skill.id for skill in bound_skills],
            [kb.id for kb in bound_kbs],
            prompt_diagnostics,
        )

    async def _resume_run(
        *,
        agent_name: str,
        session: AsyncSession,
        session_id: str,
        user: dict,
        token: str,
        run_id: str,
        thread_id: str,
        resume_value: dict[str, Any],
    ) -> dict[str, Any]:
        """用 Command(resume=...) 恢复暂停的图，返回统一 run 结果。"""
        session_row = await session.get(ChatSession, session_id)
        if session_row is None:
            _http_error(404, "not_found", "会话不存在")
        agent, workspace, skill_ids, kb_ids, prompt_diagnostics = await _agent_for_session(
            agent_name, session, session_id, user
        )
        orchestration_registry = (
            await _resolved_agent_registry(session, session_id, user)
            if agent.name == "planning"
            else AGENTS
        )
        override = {
            "model": session_row.model_override,
            "reasoning_effort": session_row.effort_override,
        }
        event_store = EventStore(session)

        async def sink(event):
            await event_store.append(event)
            if getattr(event, "kind", None) == "tool_result":
                await _create_auto_checkpoint(
                    agent=agent,
                    session_id=session_id,
                    user=user,
                    token=token,
                    stage="tool_result",
                    label=f"工具 {event.tool_name}",
                    run_id=run_id,
                    skill_ids=skill_ids,
                    kb_ids=kb_ids,
                    extra_state=_tool_result_extra_state(event),
                )

        async def extension_sink(event: dict[str, Any]) -> None:
            converted = _extension_event(event)
            if converted is None:
                return
            async with app.state.sessionmaker() as ext_session:
                await EventStore(ext_session).append(converted)

        async def steering_hook(step: int) -> list[dict[str, Any]]:
            async with app.state.sessionmaker() as steering_session:
                rows = await SteeringStore(steering_session).consume_pending(
                    run_id=run_id, step=step
                )
                return [{"id": row.id, "content": row.content} for row in rows]

        async def cancel_check() -> bool:
            return await RunStore(session).is_cancelled(run_id)

        try:
            quota_guard = await _build_quota_guard(session, user)
        except HTTPException:
            final_status = "cancelled" if resume_value.get("decision") == "cancel" else "error"
            with suppress(Exception):
                await RunStore(session).finish(run_id, final_status)
            raise
        collected_usage: dict[str, Any] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cache_hit_tokens": 0,
        }

        async def tracked_usage(delta: Usage, agent_name: str) -> None:
            _merge_usage_into_collected(collected_usage, delta)

        config: LLMConfig | None = None
        run_store = RunStore(session)
        try:
            gateway, config, backend = await _gateway_for(agent, override, token)
            agent, resolved_web_search = _apply_web_search(agent, session_row, config)
            agent = apply_prompt_security(agent, settings)
            prepare_hook = _make_prepare_hook(
                session=session,
                session_id=session_id,
                user=user,
                gateway=gateway,
                config=config,
                backend=backend,
                extension_sink=extension_sink,
                agent=agent,
                token=token,
                run_id=run_id,
                skill_ids=skill_ids,
                kb_ids=kb_ids,
                quota_guard=quota_guard,
                on_aux_usage=lambda model, usage: _merge_aux_usage(collected_usage, model, usage),
            )
            ctx = ToolContext(
                token=token,
                tool_bridge_url=app.config["TOOL_BRIDGE_URL"],
                user_id=user["id"],
                session_id=session_id,
                agent_name=agent.name,
                workspace_id=session_row.workspace_id,
                workspace=workspace,
                db_session=session,
                settings=settings,
                app_config=app.config,
                extra={
                    "skill_ids": skill_ids,
                    "kb_ids": kb_ids,
                    "langgraph_thread_id": thread_id,
                    "prepare_context_hook": prepare_hook,
                    "event_extension_sink": extension_sink,
                    "steering_hook": steering_hook,
                },
            )
            if quota_guard is not None:
                ctx.extra["quota_guard"] = quota_guard
            if resolved_web_search is not None:
                ctx.extra["web_search"] = resolved_web_search
            if agent.name == "planning":
                result = await resume_orchestrated(
                    agent,
                    gateway,
                    config,
                    ctx,
                    orchestration_registry,
                    resume_value,
                    event_sink=sink,
                    run_id=run_id,
                    thread_id=thread_id,
                    checkpointer=app.state.checkpointer,
                    usage_sink=tracked_usage,
                )
            else:
                result = await resume_agent_runtime(
                    agent,
                    gateway,
                    config,
                    ctx,
                    resume_value,
                    event_sink=sink,
                    cancel_check=cancel_check,
                    run_id=run_id,
                    thread_id=thread_id,
                    checkpointer=app.state.checkpointer,
                    usage_sink=tracked_usage,
                )
        except AgentInterrupted as exc:
            paused_thread = exc.thread_id or thread_id
            approval = await ApprovalStore(session).create(
                session_id=session_id,
                run_id=run_id,
                agent=agent.name,
                tool=str(exc.tool or "unknown"),
                arguments={
                    "summary": exc.arguments_summary or {},
                    "detail": exc.detail,
                    "influenced_by_untrusted": exc.influenced_by_untrusted,
                    "risk_level": exc.risk_level,
                    "risk_reason": exc.risk_reason,
                    "sink_decision": exc.sink_decision,
                },
                langgraph_thread_id=paused_thread,
                encrypted_token=encrypt_token(token),
            )
            await _create_auto_checkpoint(
                agent=agent,
                session_id=session_id,
                user=user,
                token=token,
                stage="before_approval",
                label=f"审批 {exc.tool or '工具'}",
                run_id=run_id,
                skill_ids=skill_ids,
                kb_ids=kb_ids,
                langgraph_thread_id=paused_thread,
            )
            await extension_sink(
                {
                    "kind": "approval_requested",
                    "session_id": session_id,
                    "run_id": run_id,
                    "agent": agent.name,
                    "tool": approval["tool"],
                    "approval_id": approval["id"],
                    "arguments_summary": exc.arguments_summary or {},
                }
            )
            if config is not None:
                await _record_usage_for_run(
                    session,
                    user_id=user["id"],
                    workspace_id=session_row.workspace_id,
                    session_id=session_id,
                    run_id=run_id,
                    agent_name=agent.name,
                    metrics=(getattr(exc, "state", None) or {}).get("metrics") or collected_usage,
                    config=config,
                )
            return {
                "run_id": run_id,
                "session_id": session_id,
                "status": "requires_approval",
                "approval": _approval_payload(approval),
            }
        except asyncio.CancelledError:
            if config is not None:
                await _record_usage_for_run(
                    session,
                    user_id=user["id"],
                    workspace_id=session_row.workspace_id,
                    session_id=session_id,
                    run_id=run_id,
                    agent_name=agent.name,
                    metrics=collected_usage,
                    config=config,
                    replace_run=False,
                )
            with suppress(Exception):
                await run_store.finish(run_id, "cancelled")
            await _mark_unapplied_steerings(
                run_id=run_id, session_id=session_id, agent_name=agent.name
            )
            raise
        except Exception:
            if config is not None:
                await _record_usage_for_run(
                    session,
                    user_id=user["id"],
                    workspace_id=session_row.workspace_id,
                    session_id=session_id,
                    run_id=run_id,
                    agent_name=agent.name,
                    metrics=collected_usage,
                    config=config,
                    replace_run=False,
                )
            try:
                await run_store.finish(run_id, "error")
            except Exception:  # noqa: BLE001 - 保留原始异常
                logger.exception("标记运行失败时出错 run_id=%s", run_id)
            await _mark_unapplied_steerings(
                run_id=run_id, session_id=session_id, agent_name=agent.name
            )
            raise

        if prompt_diagnostics:
            merged_diagnostics = dict(getattr(result, "diagnostics", None) or {})
            merged_diagnostics.update(prompt_diagnostics)
            result.diagnostics = merged_diagnostics
        await _finish_run_with_diagnostics(
            run_store,
            run_id=run_id,
            session_id=session_id,
            result=result,
            config=config,
        )
        await _mark_unapplied_steerings(run_id=run_id, session_id=session_id, agent_name=agent.name)
        assert config is not None
        _record_output_safety_metrics(agent.name, result)
        await _record_output_safety_audit(
            user_id=user["id"],
            agent_name=agent.name,
            session_id=session_id,
            run_id=run_id,
            result=result,
        )
        await _record_usage_for_run(
            session,
            user_id=user["id"],
            workspace_id=session_row.workspace_id,
            session_id=session_id,
            run_id=run_id,
            agent_name=agent.name,
            metrics=result.metrics,
            config=config,
        )
        reasoning = _redacted_reasoning(result)
        structured_output = getattr(result, "structured_output", None)
        structured_output_error = (getattr(result, "diagnostics", None) or {}).get(
            "structured_output_error"
        )
        # 与普通轮次一致：先算建议动作，再写 assistant 消息；payload 复用结果。
        suggested_actions = await _suggested_actions_for(
            agent=agent,
            result=result,
            user_message=await _last_user_content(session, session_id),
            gateway=gateway,
            config=config,
        )
        if result.reply:
            await append_message(
                session_id,
                "assistant",
                result.reply,
                session=session,
                reasoning=reasoning or None,
                suggested_actions=(
                    suggested_actions if result.stop_reason == "completed" else None
                ),
                structured_output=structured_output,
            )
            if result.stop_reason not in (
                "error",
                "cancelled",
                "quota_exceeded",
                "structured_output_invalid",
            ) and not (quota_guard is not None and quota_guard.exceeded()):
                await _maybe_generate_session_title(
                    session=session,
                    session_id=session_id,
                    session_row=session_row,
                    user_message=None,
                    assistant_reply=result.reply,
                    gateway=gateway,
                    config=config,
                )
        payload: dict[str, Any] = {
            "run_id": run_id,
            "session_id": session_id,
            "status": "completed",
            "reply": result.reply,
            "reasoning": reasoning,
            "stop_reason": result.stop_reason,
        }
        if suggested_actions is not None:
            payload["suggested_actions"] = suggested_actions
        if structured_output is not None:
            payload["structured_output"] = structured_output
        if structured_output_error:
            payload["structured_output_error"] = structured_output_error
        payload.update(_result_metadata_fields(result))

        if result.stop_reason not in ("error", "cancelled", "structured_output_invalid"):
            try:
                if not await _run_rejected(session, session_id, run_id):
                    await _create_checkpoint(
                        agent=agent,
                        session=session,
                        session_id=session_id,
                        user=user,
                        token=token,
                        kind="auto",
                        run_id=run_id,
                        label="本轮结束",
                        stage="turn_end",
                        skill_ids=skill_ids,
                        kb_ids=kb_ids,
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning("创建自动 checkpoint 失败 (%s)", type(exc).__name__)

        history_rows = await list_messages(session_id, session=session)
        if result.stop_reason not in (
            "error",
            "cancelled",
            "quota_exceeded",
            "structured_output_invalid",
        ) and not (quota_guard is not None and quota_guard.exceeded()):
            _schedule_memory_ingest(
                user=user,
                session_id=session_id,
                run_id=run_id,
                messages=[
                    {"role": row["role"], "content": content_to_text(row["content"])}
                    for row in history_rows
                ],
                gateway=gateway,
                config=config,
                extension_sink=extension_sink,
            )
        return payload

    async def _completed_or_pending(
        *,
        session: AsyncSession,
        agent: str,
        session_id: str,
        run_id: str,
    ) -> dict[str, Any] | None:
        pending = [
            item
            for item in await ApprovalStore(session).list(session_id, status="pending")
            if item["run_id"] == run_id
        ]
        if pending:
            return {
                "run_id": run_id,
                "session_id": session_id,
                "status": "requires_approval",
                "approval": _approval_payload(pending[0]),
            }
        run = await RunStore(session).get(session_id)
        if run is not None and run["id"] == run_id and run["status"] == "completed":
            rows = await list_messages(session_id, session=session)
            assistant_row = next(
                (row for row in reversed(rows) if row["role"] == "assistant"),
                None,
            )
            payload: dict[str, Any] = {
                "run_id": run_id,
                "session_id": session_id,
                "status": "completed",
                "reply": assistant_row["content"] if assistant_row is not None else "",
                "reasoning": (assistant_row.get("reasoning") or "") if assistant_row else "",
            }
            if assistant_row is not None and assistant_row.get("structured_output") is not None:
                payload["structured_output"] = assistant_row["structured_output"]
            metrics = run.get("metrics") if isinstance(run, dict) else None
            if isinstance(metrics, dict):
                for key in ("output_safety", "citations"):
                    if isinstance(metrics.get(key), dict):
                        payload[key] = metrics[key]
            return payload
        return None

    async def _decide_approval(
        *,
        agent: str,
        session_id: str,
        approval_id: str,
        decision: str,
        reason: str | None,
        user: dict,
        token: str,
    ) -> dict[str, Any]:
        """审批决策：校验状态 -> 恢复图 -> 统一 run 结果。"""
        async with app.state.sessionmaker() as session:
            session_row = await session.get(ChatSession, session_id)
            if session_row is None or session_row.kind != agent:
                _http_error(404, "not_found", "会话不存在")
            try:
                await require_workspace_access(
                    session, session_row.workspace_id, user["id"], min_role=ROLE_EDITOR
                )
            except WorkspaceNotFound:
                _http_error(404, "not_found", "会话不存在")
            approval = await ApprovalStore(session).get(session_id, approval_id)
            if approval is None:
                _http_error(404, "not_found", "审批不存在")
            if approval["status"] != "pending":
                existing = await _completed_or_pending(
                    session=session,
                    agent=agent,
                    session_id=session_id,
                    run_id=approval["run_id"],
                )
                if existing is not None:
                    return existing
                _http_error(409, "approval_decided", "审批已处理")

            if decision == "approve":
                # 配额预检必须在写审批状态之前：失败时审批保持 pending、run 保持暂停，
                # 不会出现「审批已通过但 run 卡在 running」。
                await _build_quota_guard(session, user)
            expected = "approved" if decision == "approve" else "rejected"
            decided = await ApprovalStore(session).decide(
                session_id,
                approval_id,
                decision,
                decided_by=user["id"],
                reason=reason,
            )
            if decided is None:
                _http_error(404, "not_found", "审批不存在")
            if decided["status"] != expected:
                existing = await _completed_or_pending(
                    session=session,
                    agent=agent,
                    session_id=session_id,
                    run_id=decided["run_id"],
                )
                if existing is not None:
                    return existing
                _http_error(409, "approval_decided", "审批状态已变化")

            run_id = decided["run_id"]
            thread_id = decided.get("langgraph_thread_id") or session_row.langgraph_thread_id
            if not token or not thread_id:
                _http_error(
                    409,
                    "approval_unavailable",
                    "审批恢复所需的会话上下文已失效，请重新发起对话",
                )
            decision_label = "已批准" if decision == "approve" else "已拒绝"
            note = f"审批 {decided['tool']}：{decision_label}"
            if reason and reason.strip():
                note += f"（原因：{reason.strip()}）"
            requested_at = approval.get("requested_at")
            wait_ms: float | None = None
            if isinstance(requested_at, dt.datetime):
                requested_utc = (
                    requested_at
                    if requested_at.tzinfo is not None
                    else requested_at.replace(tzinfo=dt.UTC)
                )
                wait_ms = max(
                    0.0,
                    (dt.datetime.now(dt.UTC) - requested_utc.astimezone(dt.UTC)).total_seconds()
                    * 1000.0,
                )
            with span(
                "approval.wait",
                tool=str(decided.get("tool") or "unknown"),
                decision=decision,
                run_id=run_id,
                session_id=session_id,
                agent=agent,
                wait_ms=wait_ms if wait_ms is not None else 0.0,
            ):
                record_approval(decision, enabled=settings.metrics_enabled)
            await append_message(session_id, "tool", note, session=session)

            resume_value: dict[str, Any] = {"decision": decision}
            if reason:
                resume_value["reason"] = reason
            return await _resume_run(
                agent_name=agent,
                session=session,
                session_id=session_id,
                user=user,
                token=token,
                run_id=run_id,
                thread_id=thread_id,
                resume_value=resume_value,
            )

    async def _expire_approval(row: dict[str, Any]) -> None:
        """审批超时：按拒绝恢复图并继续；缺少可恢复令牌时结束运行。"""
        run_id = row.get("run_id")
        session_id = row.get("session_id")
        if not run_id or not session_id:
            return
        token = decrypt_token(row.get("encrypted_token"))
        thread_id = row.get("langgraph_thread_id")
        # 审批超时按拒绝恢复，指标与看板归入 rejected。
        record_approval("reject", enabled=settings.metrics_enabled)
        async with app.state.sessionmaker() as session:
            session_row = await session.get(ChatSession, session_id)
            if session_row is None:
                return
            if token and thread_id:
                try:
                    await _resume_run(
                        agent_name=session_row.kind,
                        session=session,
                        session_id=session_id,
                        user={"id": session_row.user_id},
                        token=token,
                        run_id=run_id,
                        thread_id=thread_id,
                        resume_value={"decision": "reject", "reason": "审批超时"},
                    )
                    await ApprovalStore(session).clear_token(row["id"])
                    return
                except Exception:  # noqa: BLE001 - 回退到结束运行
                    logger.exception("超时恢复审批失败 approval_id=%s", row.get("id"))
            try:
                await RunStore(session).finish(run_id, "error")
                await append_message(
                    session_id,
                    "assistant",
                    "工具审批超时，操作未执行。",
                    session=session,
                )
                await ApprovalStore(session).clear_token(row["id"])
            except Exception:  # noqa: BLE001 - sweeper 不能因单个恢复失败退出
                logger.exception("结束超时审批运行失败 approval_id=%s", row.get("id"))

    async def _resume_ids_created_after(
        session: AsyncSession,
        session_id: str,
        event_id: int,
        existing_ids: set[int],
    ) -> list[int]:
        rows = (
            await session.scalars(
                select(AgentEvent)
                .where(
                    AgentEvent.session_id == session_id,
                    AgentEvent.id > event_id,
                    AgentEvent.kind == "tool_result",
                )
                .order_by(AgentEvent.id)
            )
        ).all()
        created: list[int] = []
        for row in rows:
            payload = row.payload or {}
            if payload.get("tool_name") != "save_resume":
                continue
            meta = payload.get("meta") or {}
            data = meta.get("data") if isinstance(meta, dict) else None
            resume_id = data.get("id") if isinstance(data, dict) else None
            if (
                isinstance(resume_id, int)
                and resume_id not in existing_ids
                and resume_id not in created
            ):
                created.append(resume_id)
        return created

    async def _restore_checkpoint(
        *,
        agent: str,
        session_id: str,
        checkpoint_id: str,
        confirm: bool,
        user: dict,
        token: str,
    ) -> dict[str, Any]:
        if not confirm:
            _http_error(400, "invalid_request", "回退需要 confirm=true")
        async with app.state.sessionmaker() as session:
            session_row = await session.get(ChatSession, session_id)
            if session_row is None or session_row.kind != agent:
                _http_error(404, "not_found", "会话不存在")
            try:
                await require_workspace_access(
                    session, session_row.workspace_id, user["id"], min_role=ROLE_EDITOR
                )
            except WorkspaceNotFound:
                _http_error(404, "not_found", "会话不存在")
            run = await RunStore(session).get(session_id)
            if run is not None and run["status"] == "running":
                _http_error(409, "session_busy", "会话有运行中的请求，暂时不能回退")

            checkpoint = await CheckpointStore(session).get(session_id, checkpoint_id)
            if checkpoint is None:
                _http_error(404, "not_found", "checkpoint 不存在")
            state = checkpoint.get("state") or {}
            new_thread_id = str(uuid.uuid4())
            forked = False
            if app.state.checkpointer is not None:
                try:
                    forked = await fork_checkpoint(
                        app.state.checkpointer,
                        source_thread_id=checkpoint.get("langgraph_thread_id")
                        or session_row.langgraph_thread_id
                        or "",
                        source_checkpoint_id=checkpoint.get("langgraph_checkpoint_id") or "",
                        target_thread_id=new_thread_id,
                    )
                except Exception as exc:  # noqa: BLE001 - fork 失败时回退到业务状态重建
                    logger.warning("复制 LangGraph checkpoint 状态失败 (%s)", type(exc).__name__)

            snapshots = state.get("resume_snapshots") or []
            if snapshots and token:
                created_ids = await _resume_ids_created_after(
                    session,
                    session_id,
                    int(checkpoint.get("event_id") or 0),
                    {
                        item["id"]
                        for item in snapshots
                        if isinstance(item, dict) and isinstance(item.get("id"), int)
                    },
                )
                try:
                    await restore_resumes(
                        _call_tool,
                        token,
                        app.config["TOOL_BRIDGE_URL"],
                        snapshots=snapshots,
                        created_ids=created_ids,
                    )
                except Exception as exc:  # noqa: BLE001 - 外部副作用失败不阻塞截断
                    logger.warning("恢复简历快照失败 (%s)", type(exc).__name__)

            summary_version = int(state.get("summary_version") or 0)
            deleted = await CheckpointStore(session).delete_after(
                checkpoint, summary_version=summary_version
            )

            skill_ids = state.get("skill_ids") or []
            kb_ids = state.get("kb_ids") or []
            try:
                skills = await resolve_skill_ids(session, skill_ids, user, settings)
            except SkillError:
                skills = []
            try:
                kbs = await resolve_kb_ids(session, kb_ids, user, settings)
            except KnowledgeError:
                kbs = []
            await set_session_skills(session, session_id, skills)
            await set_session_kbs(session, session_id, kbs)

            session_row.model_override = state.get("model_override")
            session_row.effort_override = state.get("reasoning_effort_override")
            await session.execute(
                update(SessionSummary)
                .where(SessionSummary.session_id == session_id)
                .values(active=False)
            )
            summary_id = state.get("summary_id")
            if summary_id:
                summary_row = await session.get(SessionSummary, summary_id)
                if summary_row is not None:
                    summary_row.active = True

            service = getattr(app.state, "memory_service", None)
            if service is not None and state.get("memory_ids") is not None:
                keep = set(state.get("memory_ids") or [])
                try:
                    records = await service.store.list(user["id"], limit=1000)
                    for record in records:
                        if record.source_session_id == session_id and record.id not in keep:
                            await service.store.delete(user["id"], record.id)
                except Exception as exc:  # noqa: BLE001 - memory 清理失败不阻塞回退
                    logger.warning("回退清理 memory 失败 (%s)", type(exc).__name__)

            # 不直接改写 LangGraph append-only 表：优先从目标 checkpoint 复制状态，
            # 复制失败时新 thread 为空，下一次运行会从业务消息重建。
            session_row.langgraph_thread_id = new_thread_id
            await session.commit()
            label = checkpoint.get("label") or checkpoint_id
            await append_message(
                session_id,
                "assistant",
                f"已回退到检查点「{label}」。可以继续对话。",
                session=session,
            )
            return {
                "session_id": session_id,
                "checkpoint_id": checkpoint_id,
                "status": "restored",
                "langgraph_thread_id": session_row.langgraph_thread_id,
                "state_forked": forked,
                "deleted": deleted,
            }

    async def _context_agent_model(
        agent_name: str,
        session_row: ChatSession,
        token: str,
    ):
        spec = get_agent(agent_name)
        if spec is None:
            _http_error(404, "not_found", "agent 不存在")
        override = {
            "model": session_row.model_override,
            "reasoning_effort": session_row.effort_override,
        }
        if app.config.get("LLM_GATEWAY") is not None:
            return (
                app.config["LLM_GATEWAY"],
                LLMConfig(
                    provider="injected",
                    base_url="",
                    api_key="",
                    model=session_row.model_override or "deepseek-chat",
                    temperature=spec.temperature,
                ),
                {},
            )
        try:
            return await _gateway_for(spec, override, token)
        except Exception:  # noqa: BLE001 - 上下文查询不因配置不可达而失败
            return (
                LitellmGateway(),
                LLMConfig(
                    provider="deepseek",
                    base_url="https://api.deepseek.com",
                    api_key=os.environ.get("DEEPSEEK_API_KEY", ""),
                    model=session_row.model_override or "deepseek-chat",
                    temperature=spec.temperature,
                ),
                {},
            )

    async def _context_payload_for(
        session: AsyncSession,
        session_id: str,
        config: LLMConfig,
        backend: dict | None,
    ) -> dict[str, Any]:
        budget = compute_budget(_budget_config(config, backend))
        rows = await list_messages(session_id, session=session)
        estimated = estimate_messages(rows)
        summary_row = await get_active_summary(session, session_id)
        if summary_row is not None:
            summary = summary_row.get("sections") or {}
            estimated += estimate_tokens(render_summary(summary))
        payload = context_payload(
            context_window=budget.context_window,
            threshold_tokens=budget.trigger_tokens,
            estimated_tokens=estimated,
            summary=(
                {
                    "id": summary_row["id"],
                    "version": summary_row["version"],
                    "summary": summary_row["summary"],
                    "sections": summary_row["sections"],
                    "covered_until_message_id": summary_row["covered_until_message_id"],
                }
                if summary_row is not None
                else None
            ),
        )
        payload["summary_version"] = summary_row["version"] if summary_row is not None else None
        payload["covered_until"] = (
            summary_row["covered_until_message_id"] if summary_row is not None else None
        )
        payload["last_prompt_tokens"] = None
        return payload

    async def _get_context_state(
        *, agent: str, session_id: str, user: dict, token: str
    ) -> dict[str, Any]:
        async with app.state.sessionmaker() as session:
            session_row = await session.get(ChatSession, session_id)
            if session_row is None or session_row.kind != agent:
                _http_error(404, "not_found", "会话不存在")
            try:
                await require_workspace_access(
                    session, session_row.workspace_id, user["id"], min_role=ROLE_VIEWER
                )
            except WorkspaceNotFound:
                _http_error(404, "not_found", "会话不存在")
            _, config, backend = await _context_agent_model(agent, session_row, token)
            return await _context_payload_for(session, session_id, config, backend)

    app.state.run_agent_turn = _run_agent_turn
    app.state.decide_approval = _decide_approval
    app.state.expire_approval = _expire_approval
    app.state.restore_checkpoint = _restore_checkpoint
    app.state.get_context_state = _get_context_state

    # —— 工作区 CRUD、文件与会话归属 API ——

    async def _workspace_base(
        session: AsyncSession,
        workspace_id: str,
        user: dict,
        *,
        min_role: str = ROLE_VIEWER,
        access: WorkspaceAccess | None = None,
    ):
        """校验工作区角色并返回 (工作区行, 已创建的工作区根目录)。

        文件目录始终按工作区所有者 ``row.user_id`` 布局；共享成员访问同一
        工作区目录。未传入已解析 ``access`` 时按 ``min_role`` 重新校验。
        """
        if access is None or access.workspace.id != workspace_id:
            access = await require_workspace_access(
                session, workspace_id, user["id"], min_role=min_role
            )
        row = access.workspace
        base = await run_in_threadpool(
            workspace_files.ensure_workspace_dir,
            settings.workspace_root,
            row.user_id,
            row.id,
        )
        return row, base

    async def _pasted_session_path(
        session: AsyncSession,
        workspace_id: str,
        user: dict,
        path: str,
        session_id: str | None,
        *,
        allow_root: bool = False,
    ) -> str | None:
        """校验 ``pasted/`` 路径的会话归属，返回规范化后的相对路径。

        非 ``pasted/`` 路径返回 None（保持原有文件 API 行为）。``pasted/`` 路径
        缺少 ``session_id``、会话不属于该工作区、或路径前缀不是
        ``pasted/<session_id>/`` 时统一 404，不泄漏文件是否存在。
        共享工作区成员可访问工作区内会话的粘贴附件（调用方已校验工作区角色）。
        ``allow_root=True`` 时允许把 ``pasted`` 解析为 ``pasted/<session_id>``
        （目录列表入口）。
        """
        parts = await run_in_threadpool(workspace_files.pasted_path_parts, path)
        if parts is None:
            return None
        if not session_id:
            _http_error(404, "not_found", "粘贴附件不存在")
        try:
            workspace_files.validate_filename(session_id)
        except WorkspacePathInvalid:
            _http_error(404, "not_found", "粘贴附件不存在")
        row = await get_session_row(session_id, session=session)
        if row is not None:
            if row["workspace_id"] != workspace_id:
                _http_error(404, "not_found", "粘贴附件不存在")
        elif not _is_uuid(session_id):
            # 草稿会话 id 允许在会话创建前访问自己的 pasted/<id>/ 目录；
            # 非 UUID 的未知 session_id 继续 404。
            _http_error(404, "not_found", "粘贴附件不存在")
        expected = [workspace_files.PASTED_DIRNAME, session_id]
        if allow_root and parts == expected[:1]:
            effective = expected
        elif len(parts) >= 2 and parts[:2] == expected:
            effective = parts
        else:
            _http_error(404, "not_found", "粘贴附件不存在")
        return "/".join(effective)

    async def _workspace_sessions_payload(
        session: AsyncSession, workspace_id: str, limit: int, offset: int
    ) -> list[dict[str, Any]]:
        rows = (
            await session.scalars(
                select(ChatSession)
                .where(ChatSession.workspace_id == workspace_id)
                .order_by(ChatSession.updated_at.desc(), ChatSession.session_id)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        ids = [row.session_id for row in rows]
        counts: dict[str, int] = {}
        first_user: dict[str, str] = {}
        if ids:
            counts = {
                session_id: int(count)
                for session_id, count in (
                    await session.execute(
                        select(Message.session_id, func.count())
                        .where(Message.session_id.in_(ids))
                        .group_by(Message.session_id)
                    )
                ).all()
            }
            # 每个会话只取 id 最小的 user 消息作为标题来源（窗口函数，不额外加列）。
            ranked = (
                select(
                    Message.session_id.label("session_id"),
                    Message.content.label("content"),
                    func.row_number()
                    .over(partition_by=Message.session_id, order_by=Message.id)
                    .label("rn"),
                )
                .where(Message.session_id.in_(ids), Message.role == "user")
                .subquery()
            )
            first_user = {
                session_id: content
                for session_id, content in (
                    await session.execute(
                        select(ranked.c.session_id, ranked.c.content).where(ranked.c.rn == 1)
                    )
                ).all()
            }
        return [
            {
                "session_id": row.session_id,
                "agent": row.kind,
                # 优先返回已存标题（AI 生成或手动改名）；为空时回退首条消息。
                "title": row.title or _session_title(first_user.get(row.session_id)),
                "created_at": row.created_at,
                "updated_at": row.updated_at,
                "message_count": counts.get(row.session_id, 0),
            }
            for row in rows
        ]

    @app.get("/api/workspaces")
    async def workspaces_list(
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        return await list_workspaces(user["id"], session, root=settings.workspace_root)

    @app.post("/api/workspaces")
    async def workspaces_create(
        body: WorkspaceNameBody,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        return await create_workspace(user["id"], body.name, session)

    @app.patch("/api/workspaces/{workspace_id}")
    async def workspaces_rename(
        workspace_id: str,
        body: WorkspaceNameBody,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        return await rename_workspace(user["id"], workspace_id, body.name, session)

    @app.delete("/api/workspaces/{workspace_id}")
    async def workspaces_delete(
        workspace_id: str,
        body: WorkspaceDeleteBody | None = None,
        confirm_name: str | None = Query(default=None),
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        requested = body.confirm_name if body is not None else confirm_name
        deleted = await delete_workspace(
            user["id"],
            workspace_id,
            requested,
            session,
            root=settings.workspace_root,
            saver=getattr(app.state, "checkpointer", None),
            session_factory=app.state.sessionmaker,
        )
        return {"deleted": deleted}

    @app.get("/api/workspaces/{workspace_id}/members")
    async def workspace_members_list(
        workspace_id: str,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        workspace, _role = await resolve_workspace_for_members(
            session,
            workspace_id,
            user["id"],
            is_admin=user.get("role") == "admin",
            manage=False,
        )
        return await list_workspace_members(session, workspace)

    @app.post("/api/workspaces/{workspace_id}/members")
    async def workspace_members_add(
        workspace_id: str,
        body: WorkspaceMemberBody,
        request: Request,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        workspace, _role = await resolve_workspace_for_members(
            session,
            workspace_id,
            user["id"],
            is_admin=user.get("role") == "admin",
            manage=True,
        )
        row = await add_workspace_member(session, workspace, body.user_id, body.role)
        await _commit_audit(
            session,
            request,
            user_id=user["id"],
            action="workspace.member_added",
            resource_type="workspace",
            resource_id=workspace.id,
            detail={"member_user_id": row.user_id, "role": row.role},
        )
        return member_dict(row)

    async def _remove_workspace_member_audited(
        workspace_id: str, member_user_id: Any, request: Request, user: dict, session: AsyncSession
    ) -> dict[str, Any]:
        workspace, _role = await resolve_workspace_for_members(
            session,
            workspace_id,
            user["id"],
            is_admin=user.get("role") == "admin",
            manage=True,
        )
        row = await remove_workspace_member(session, workspace, member_user_id)
        await _commit_audit(
            session,
            request,
            user_id=user["id"],
            action="workspace.member_removed",
            resource_type="workspace",
            resource_id=workspace.id,
            detail={"member_user_id": row.user_id, "role": row.role},
        )
        return {"deleted": row.user_id}

    @app.delete("/api/workspaces/{workspace_id}/members/{member_user_id}")
    async def workspace_members_remove(
        workspace_id: str,
        member_user_id: int,
        request: Request,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        return await _remove_workspace_member_audited(
            workspace_id, member_user_id, request, user, session
        )

    @app.delete("/api/workspaces/{workspace_id}/members")
    async def workspace_members_remove_by_body(
        workspace_id: str,
        request: Request,
        body: WorkspaceMemberDeleteBody | None = None,
        member_user_id: int | None = Query(default=None, alias="user_id"),
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        """集合路径删除成员：支持 JSON `{"user_id": n}` 或查询参数 `?user_id=n`。"""
        target = body.user_id if body is not None else member_user_id
        if target is None:
            _http_error(400, "member_invalid", "需要 user_id")
        return await _remove_workspace_member_audited(workspace_id, target, request, user, session)

    @app.get("/api/workspaces/{workspace_id}/sessions")
    async def workspaces_sessions(
        workspace_id: str,
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        await require_workspace_access(session, workspace_id, user["id"], min_role=ROLE_VIEWER)
        return await _workspace_sessions_payload(session, workspace_id, limit, offset)

    @app.get("/api/sessions/search")
    async def sessions_search(
        q: str = Query(default=""),
        workspace_id: str | None = Query(default=None),
        agent: str | None = Query(default=None),
        start: str | None = Query(default=None, alias="from"),
        end: str | None = Query(default=None, alias="to"),
        limit: int = Query(default=20, ge=1, le=50),
        offset: int = Query(default=0, ge=0),
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        """搜索当前用户可访问的会话（自有 + 共享工作区成员）。"""
        agent_name = agent.strip() if isinstance(agent, str) and agent.strip() else None
        if agent_name is not None and get_agent(agent_name) is None:
            _http_error(400, "invalid_agent", f"agent 不存在：{agent_name}")
        start_at = _parse_optional_time(start)
        end_at = _parse_optional_time(end)
        if start_at is not None and end_at is not None and end_at <= start_at:
            _http_error(400, "invalid_request", "to 必须晚于 from")
        workspace_filter = (
            workspace_id.strip() if isinstance(workspace_id, str) and workspace_id.strip() else None
        )
        try:
            return await search_sessions(
                session,
                user_id=user["id"],
                query=q,
                workspace_id=workspace_filter,
                agent=agent_name,
                start=start_at,
                end=end_at,
                limit=limit,
                offset=offset,
            )
        except SessionSearchError as exc:
            _http_error(400, exc.code, str(exc))

    @app.get("/api/workspaces/{workspace_id}/files")
    async def workspace_files_list(
        workspace_id: str,
        path: str = Query(default=""),
        session_id: str | None = Query(default=None),
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        _row, base = await _workspace_base(session, workspace_id, user)
        # pasted/ 目录只能按当前会话查看；普通根目录列表隐藏整个 pasted/。
        effective = await _pasted_session_path(
            session, workspace_id, user, path, session_id, allow_root=True
        )
        list_path = effective if effective is not None else path
        try:
            entries, truncated = await run_in_threadpool(
                workspace_files.list_directory, base, list_path
            )
        except WorkspacePathInvalid:
            # 当前会话还没有粘贴附件时目录尚未创建：返回空列表而不是 400，
            # 让「粘贴附件」入口显示空状态。
            if effective is None:
                raise
            entries, truncated = [], False
        if effective is None and (path or "").strip() in ("", "."):
            entries = [
                entry for entry in entries if entry["name"] != workspace_files.PASTED_DIRNAME
            ]
        bytes_used, file_count = await run_in_threadpool(workspace_files.usage, base)
        return {
            "path": list_path or ".",
            "entries": entries,
            "truncated": truncated,
            "usage": {"bytes": bytes_used, "files": file_count},
        }

    @app.post("/api/workspaces/{workspace_id}/files")
    async def workspace_files_upload(
        workspace_id: str,
        path: str = Query(default=""),
        session_id: str | None = Query(default=None),
        files: list[UploadFile] = File(...),
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        row, base = await _workspace_base(session, workspace_id, user, min_role=ROLE_EDITOR)
        effective = await _pasted_session_path(session, workspace_id, user, path, session_id)
        pasted_scope = effective is not None
        target_dir = await run_in_threadpool(
            workspace_files.resolve_relative, base, effective if pasted_scope else path
        )
        if target_dir.exists() and not target_dir.is_dir():
            raise WorkspacePathInvalid(f"不是目录: {path or '/'}")
        await run_in_threadpool(target_dir.mkdir, parents=True, exist_ok=True)

        # 先流式写入同目录临时文件，避免整文件进内存；配额检查在行锁内。
        prepared: list[tuple[str, Any, int, int | None]] = []
        try:
            for upload in files:
                name = workspace_files.validate_filename(upload.filename or "")
                target = await run_in_threadpool(workspace_files.resolve_relative, target_dir, name)
                if target.exists() and target.is_dir():
                    raise WorkspacePathInvalid(f"目标是目录，不能覆盖: {name}")
                if pasted_scope and target.exists():
                    # 粘贴附件按会话隔离，同名文件必须换名上传，不能覆盖。
                    _http_error(409, "file_exists", f"文件已存在: {name}")
                fd, temp_name = await run_in_threadpool(
                    workspace_files.make_temp_upload, target_dir
                )
                try:
                    size = 0
                    with os.fdopen(fd, "wb") as handle:
                        while True:
                            chunk = await upload.read(workspace_files.UPLOAD_CHUNK_BYTES)
                            if not chunk:
                                break
                            size += len(chunk)
                            if size > settings.max_file_bytes:
                                raise WorkspaceQuotaExceeded(
                                    f"文件超过单文件上限 {settings.max_file_bytes} 字节"
                                )
                            handle.write(chunk)
                except BaseException:
                    try:
                        os.unlink(temp_name)
                    except OSError:
                        pass
                    raise
                old_size = target.stat().st_size if target.exists() and target.is_file() else None
                prepared.append((temp_name, target, size, old_size))

            locked = (
                await session.scalars(
                    select(WorkspaceRow).where(WorkspaceRow.id == row.id).with_for_update()
                )
            ).first()
            if locked is None:
                raise WorkspaceNotFound("工作区不存在")
            total, count = await run_in_threadpool(workspace_files.usage, base)
            await run_in_threadpool(
                workspace_files.check_upload_quota,
                total=total,
                count=count,
                incoming=[(size, old) for _temp, _target, size, old in prepared],
                max_file_bytes=settings.max_file_bytes,
                max_workspace_bytes=settings.max_workspace_bytes,
                max_workspace_files=settings.max_workspace_files,
            )
            for temp_name, target, _size, _old in prepared:
                await run_in_threadpool(os.replace, temp_name, target)
            await session.commit()
        except BaseException:
            for temp_name, _target, _size, _old in prepared:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
            raise

        uploaded = [
            {"path": workspace_files.display_relative(base, target), "size": size}
            for _temp, target, size, _old in prepared
        ]
        bytes_used, file_count = await run_in_threadpool(workspace_files.usage, base)
        return {
            "uploaded": uploaded,
            "usage": {"bytes": bytes_used, "files": file_count},
        }

    @app.get("/api/workspaces/{workspace_id}/files/content")
    async def workspace_files_download(
        workspace_id: str,
        path: str = Query(...),
        session_id: str | None = Query(default=None),
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        _row, base = await _workspace_base(session, workspace_id, user)
        effective = await _pasted_session_path(session, workspace_id, user, path, session_id)
        target = await run_in_threadpool(
            workspace_files.resolve_relative, base, effective if effective is not None else path
        )
        if not target.exists() or not target.is_file():
            raise WorkspacePathInvalid(f"文件不存在: {path}")
        # 统一按附件下载并禁止 MIME 嗅探，避免内联渲染 HTML。
        return FileResponse(
            str(target),
            media_type="application/octet-stream",
            filename=target.name,
            headers={"X-Content-Type-Options": "nosniff"},
        )

    @app.delete("/api/workspaces/{workspace_id}/files")
    async def workspace_files_delete(
        workspace_id: str,
        path: str = Query(...),
        recursive: bool = Query(default=False),
        session_id: str | None = Query(default=None),
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        _row, base = await _workspace_base(session, workspace_id, user, min_role=ROLE_EDITOR)
        effective = await _pasted_session_path(session, workspace_id, user, path, session_id)
        delete_path = effective if effective is not None else path
        await run_in_threadpool(
            workspace_files.delete_target, base, delete_path, recursive=recursive
        )
        return {"deleted": delete_path}

    @app.post("/api/agents/{agent_name}/chat/sessions")
    async def agent_session_precreate(
        agent_name: str,
        body: PreCreateSessionBody | None = None,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        """预创建空会话：不创建消息或运行，供粘贴附件前拿到 session_id。"""
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        requested = body.workspace_id if body is not None else None
        if requested is not None:
            target_access = await require_workspace_access(
                session, requested, user["id"], min_role=ROLE_EDITOR
            )
            workspace_id = target_access.workspace.id
        else:
            default = await ensure_default_workspace(user["id"], session)
            workspace_id = default.id
        session_id = await create_session(user["id"], agent.name, workspace_id, session=session)
        return {
            "session_id": session_id,
            "workspace_id": workspace_id,
            "agent": agent.name,
        }

    @app.get("/api/agents/{agent_name}/chat/{session_id}")
    async def agent_session_metadata(
        agent_name: str,
        session_id: str,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        row = await _owned_session(session, session_id, agent.name, user)
        if row is None:
            _http_error(404, "not_found", "会话不存在")
        first = await session.scalar(
            select(Message.content)
            .where(Message.session_id == session_id, Message.role == "user")
            .order_by(Message.id)
            .limit(1)
        )
        return {
            "session_id": session_id,
            "agent": row["kind"],
            "workspace_id": row["workspace_id"],
            "title": row.get("title") or _session_title(first),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @app.get("/api/agents/{agent_name}/chat/{session_id}/export")
    async def agent_session_export(
        agent_name: str,
        session_id: str,
        format: str = Query(default="md"),
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        """导出会话（viewer+）：Markdown 或 JSON，附件下载，文本脱敏。"""
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        if format not in EXPORT_FORMATS:
            _http_error(400, "invalid_format", "format 只能是 md 或 json")
        if await _owned_session(session, session_id, agent.name, user) is None:
            _http_error(404, "not_found", "会话不存在")
        data = await build_session_export(session, session_id=session_id, user_id=user["id"])
        filename = safe_export_filename(agent.name, session_id, format)
        headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
        if format == "md":
            return Response(
                render_export_markdown(data),
                media_type="text/markdown; charset=utf-8",
                headers=headers,
            )
        return Response(
            render_export_json(data),
            media_type="application/json; charset=utf-8",
            headers=headers,
        )

    @app.post("/api/agents/{agent_name}/chat/{session_id}/share-links")
    async def agent_share_link_create(
        agent_name: str,
        session_id: str,
        request: Request,
        body: ShareLinkBody | None = None,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        """创建只读分享链接（editor+）；明文令牌只在本次响应返回一次。"""
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        if (
            await _session_access(session, session_id, agent.name, user, min_role=ROLE_EDITOR)
            is None
        ):
            _http_error(404, "not_found", "会话不存在")
        try:
            row, token = await create_share_link(
                session,
                session_id=session_id,
                created_by=user["id"],
                expires_in_hours=body.expires_in_hours if body is not None else None,
            )
        except ShareLinkError as exc:
            _http_error(400, exc.code, str(exc))
        await _commit_audit(
            session,
            request,
            user_id=user["id"],
            action="session_share_link.created",
            resource_type="session_share_link",
            resource_id=row.id,
            detail={
                "session_id": session_id,
                "expires_at": row.expires_at.isoformat() if row.expires_at else None,
            },
        )
        return share_link_payload(row, token=token)

    @app.get("/api/agents/{agent_name}/chat/{session_id}/share-links")
    async def agent_share_links_list(
        agent_name: str,
        session_id: str,
        include_revoked: bool = Query(default=False),
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        """列出会话分享链接（viewer+，脱敏：不含明文或哈希）；默认仅未撤销。"""
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        if await _owned_session(session, session_id, agent.name, user) is None:
            _http_error(404, "not_found", "会话不存在")
        rows = await list_share_links(session, session_id, include_revoked=include_revoked)
        return [share_link_payload(row) for row in rows]

    @app.delete("/api/agents/{agent_name}/chat/{session_id}/share-links/{link_id}")
    async def agent_share_link_revoke(
        agent_name: str,
        session_id: str,
        link_id: int,
        request: Request,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        """撤销分享链接（editor+，幂等）。"""
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        if (
            await _session_access(session, session_id, agent.name, user, min_role=ROLE_EDITOR)
            is None
        ):
            _http_error(404, "not_found", "会话不存在")
        row = await revoke_share_link(session, session_id=session_id, link_id=link_id)
        if row is None:
            _http_error(404, "not_found", "分享链接不存在")
        await _commit_audit(
            session,
            request,
            user_id=user["id"],
            action="session_share_link.revoked",
            resource_type="session_share_link",
            resource_id=row.id,
            detail={"session_id": session_id},
        )
        return share_link_payload(row)

    @app.patch("/api/agents/{agent_name}/chat/{session_id}/title")
    async def agent_session_rename_title(
        agent_name: str,
        session_id: str,
        body: SessionTitleBody,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        row = await _owned_session(session, session_id, agent.name, user, min_role=ROLE_EDITOR)
        if row is None:
            _http_error(404, "not_found", "会话不存在")
        title = body.title.strip()
        if not 1 <= len(title) <= 80 or "\n" in title or "\r" in title:
            _http_error(400, "invalid_title", "标题长度必须为 1..80 个字符且不能包含换行")
        chat_row = await session.get(ChatSession, session_id)
        if chat_row is None:
            _http_error(404, "not_found", "会话不存在")
        # 只改标题，不刷新 updated_at，避免仅改名就改变会话排序。
        chat_row.title = title
        await session.commit()
        return {
            "session_id": session_id,
            "agent": chat_row.kind,
            "workspace_id": chat_row.workspace_id,
            "title": title,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @app.patch("/api/agents/{agent_name}/chat/{session_id}/workspace")
    async def agent_session_move(
        agent_name: str,
        session_id: str,
        body: MoveSessionBody,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        session_result = await _session_access(
            session, session_id, agent.name, user, min_role=ROLE_EDITOR
        )
        if session_result is None:
            _http_error(404, "not_found", "会话不存在")
        row, source_access = session_result
        target_access = await require_workspace_access(
            session, body.workspace_id, user["id"], min_role=ROLE_EDITOR
        )
        target = target_access.workspace
        chat_row = await session.get(ChatSession, session_id)
        if chat_row is None:
            _http_error(404, "not_found", "会话不存在")
        # 先复制粘贴附件目录，再更新归属；复制失败时整个移动失败，会话仍留在
        # 原工作区（不提交 DB 变更），目标工作区也不会留下半迁移目录。
        if chat_row.workspace_id != target.id:
            try:
                await run_in_threadpool(
                    copy_pasted_attachments,
                    settings.workspace_root,
                    source_access.owner_id,
                    chat_row.workspace_id,
                    target.id,
                    session_id,
                    target_user_id=target_access.owner_id,
                )
            except WorkspacePathInvalid as exc:
                _http_error(500, "workspace_move_failed", str(exc))
        chat_row.workspace_id = target.id
        await session.commit()
        return {
            "session_id": session_id,
            "agent": chat_row.kind,
            "workspace_id": chat_row.workspace_id,
        }

    @app.get("/api/agents")
    async def agents_list(
        request: Request,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        token = request.state.token
        providers, default_provider = await _web_search_context(token)
        items = []
        for agent in list_agents():
            specs = await _agent_tool_specs(agent, token, user)
            items.append(
                {
                    "name": agent.name,
                    "title": agent.title,
                    "description": agent.description,
                    "tools": [spec.name for spec in specs],
                    "tool_versions": {spec.name: spec.version for spec in specs if spec.version},
                    "tool_specs": [
                        {
                            "name": spec.name,
                            "description": spec.description,
                            "version": spec.version,
                            "source": spec.source,
                            "destructive": spec.destructive,
                            "read_only": is_read_only_tool(spec),
                            "idempotent": spec.idempotent,
                            "parameters": spec.parameters,
                        }
                        for spec in specs
                    ],
                    "capabilities": {
                        "skills": agent.skills_enabled,
                        "knowledge": agent.knowledge_enabled,
                        "web_search": bool(
                            agent.web_search_enabled and default_provider is not None
                        ),
                        "web_search_providers": (providers if agent.web_search_enabled else []),
                        "web_search_default_provider": (
                            default_provider.name
                            if agent.web_search_enabled and default_provider is not None
                            else None
                        ),
                    },
                }
            )
        return items

    async def _sse_stream(
        agent_name: str,
        body: ChatBody,
        token: str,
        user: dict,
        request: Request,
    ):
        """独立 DB 会话执行运行，把 token 增量与工具状态转成 SSE。"""
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        seen: dict[str, str] = {}
        baseline_box: dict[str, Any] = {}
        live = Usage()
        if body.session_id:
            seen["session_id"] = body.session_id

        async def session_ready(session_id: str) -> None:
            seen.setdefault("session_id", session_id)

        async def run_ready(session_id: str, run_id: str) -> None:
            seen.setdefault("session_id", session_id)
            try:
                async with app.state.sessionmaker() as usage_session:
                    baseline_box["usage"] = await RunStore(usage_session).usage(session_id)
            except Exception:  # noqa: BLE001 - 基线失败不阻断流式运行
                logger.exception("读取用量基线失败")
                baseline_box["usage"] = {}
            await queue.put(("meta", {"run_id": run_id, "session_id": session_id}))

        async def token_sink(text: str, agent: str) -> None:
            await queue.put(("delta", {"agent": agent, "text": text}))

        async def reasoning_sink(text: str, agent: str) -> None:
            await queue.put(("reasoning", {"agent": agent, "text": text}))

        async def usage_sink(delta: Usage, agent: str) -> None:
            nonlocal live
            live = _add_usage(live, delta)
            snapshot = _usage_snapshot(baseline_box.get("usage") or {}, live)
            snapshot.setdefault("session_id", seen.get("session_id", ""))
            await queue.put(("usage", snapshot))

        async def event_forward(event: Any) -> None:
            session_id = getattr(event, "session_id", None)
            if session_id:
                seen.setdefault("session_id", session_id)
            kind = getattr(event, "kind", None)
            if kind == "tool_call":
                await queue.put(
                    (
                        "tool_status",
                        {
                            "agent": event.agent,
                            "tool": event.tool_name,
                            "phase": "start",
                        },
                    )
                )
            elif kind == "tool_result":
                await queue.put(
                    (
                        "tool_status",
                        {
                            "agent": event.agent,
                            "tool": event.tool_name,
                            "phase": "end",
                            "ok": bool(event.ok),
                            "source": getattr(event, "source", None),
                            "trust": getattr(event, "trust", "unknown"),
                        },
                    )
                )
            elif isinstance(kind, str) and kind.startswith("steering_"):
                await queue.put((kind, event.model_dump(mode="json")))

        async def runner() -> None:
            try:
                async with app.state.sessionmaker() as stream_session:
                    payload = await _run_agent_turn(
                        agent_name,
                        body,
                        token,
                        user,
                        stream_session,
                        token_sink=token_sink,
                        reasoning_sink=reasoning_sink,
                        usage_sink=usage_sink,
                        event_forward=event_forward,
                        session_ready=session_ready,
                        run_ready=run_ready,
                    )
                if payload.get("session_id"):
                    seen.setdefault("session_id", payload["session_id"])
                await queue.put(("__result__", payload))
            except HTTPException as exc:
                await queue.put(("__http_error__", exc))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 统一转成流内 error
                logger.exception("流式运行失败 (%s)", type(exc).__name__)
                await queue.put(("__error__", exc))

        disconnected = asyncio.Event()

        cancel_tasks: dict[str, asyncio.Task] = {}

        async def cancel_run(session_id: str) -> None:
            try:
                async with app.state.sessionmaker() as cancel_session:
                    await RunStore(cancel_session).request_cancel(session_id)
            except Exception:  # noqa: BLE001 - 清理失败不影响连接收尾
                logger.exception("SSE request_cancel 失败")

        async def watch_disconnect() -> None:
            # ASGI spec >= 2.4 的 StreamingResponse 不再代读 receive；
            # request.is_disconnected() 在 uvicorn 下也观察不到断开。
            # 这里独占 receive；断开时用独立任务请求取消，避免生成器
            # 同时被服务器取消导致 finally 里的 await 被中断。
            while True:
                message = await request.receive()
                if message.get("type") == "http.disconnect":
                    session_id = seen.get("session_id")
                    if session_id:
                        cancel_tasks["task"] = asyncio.create_task(cancel_run(session_id))
                    disconnected.set()
                    return

        task = asyncio.create_task(runner())
        watcher = asyncio.create_task(watch_disconnect())
        try:
            while True:
                get_task = asyncio.create_task(queue.get())
                wait_disc = asyncio.create_task(disconnected.wait())
                done, pending = await asyncio.wait(
                    {get_task, wait_disc},
                    timeout=15.0,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for pending_task in pending:
                    pending_task.cancel()
                if wait_disc in done:
                    get_task.cancel()
                    break
                if get_task not in done:
                    # 15s 无事件：发送注释心跳，避免中间层空闲超时。
                    yield ": ping\n\n"
                    continue
                kind, payload = get_task.result()

                if kind == "__result__":
                    if payload.get("status") == "requires_approval":
                        yield _sse_event("approval", payload)
                    else:
                        yield _sse_event("done", payload)
                    break
                if kind == "__http_error__":
                    detail = payload.detail if isinstance(payload.detail, dict) else {}
                    yield _sse_event(
                        "error",
                        {
                            "code": detail.get("code", "http_error"),
                            "message": detail.get("message", str(payload.detail)),
                        },
                    )
                    break
                if kind == "__error__":
                    yield _sse_event(
                        "error",
                        {"code": "internal_error", "message": "运行失败，请稍后重试"},
                    )
                    break
                yield _sse_event(kind, payload)
        finally:
            watcher.cancel()
            with suppress(BaseException):
                await watcher
            # 客户端断开或生成器被关闭：请求取消并等待运行收尾（保留部分回复）。
            if not task.done():
                session_id = seen.get("session_id")
                if session_id and "task" not in cancel_tasks:
                    cancel_tasks["task"] = asyncio.create_task(cancel_run(session_id))
                with suppress(Exception):
                    await asyncio.wait_for(asyncio.shield(task), timeout=30.0)
                if not task.done():
                    task.cancel()
                    with suppress(BaseException):
                        await task
            else:
                with suppress(Exception):
                    task.result()

    @app.post("/api/agents/{agent_name}/chat")
    async def agent_chat(
        agent_name: str,
        body: ChatBody,
        request: Request,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        return await _run_agent_turn(agent_name, body, request.state.token, user, session)

    @app.post("/api/agents/{agent_name}/chat/session-refs/preview")
    async def agent_session_refs_preview(
        agent_name: str,
        body: SessionRefPreviewBody,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        """引用预览：复用发送前解析/裁剪逻辑，不创建运行、不写消息。"""
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        if not body.session_refs:
            return {"references": []}
        if body.session_id:
            owned = await _owned_session(
                session, body.session_id, agent.name, user, min_role=ROLE_EDITOR
            )
            if owned is None:
                _http_error(404, "not_found", "会话不存在")
            workspace_id = owned["workspace_id"]
            current_session_id = body.session_id
        else:
            if body.workspace_id:
                access = await require_workspace_access(
                    session, body.workspace_id, user["id"], min_role=ROLE_EDITOR
                )
                workspace_id = access.workspace.id
            else:
                default = await ensure_default_workspace(user["id"], session)
                workspace_id = default.id
            current_session_id = ""
        try:
            references = await resolve_session_references(
                session,
                workspace_id,
                current_session_id,
                body.session_refs,
                user["id"],
                settings.session_ref_max_sessions,
                settings.session_ref_max_messages,
                settings.session_ref_max_chars,
                settings.session_ref_total_chars,
                allow_workspace_sessions=True,
                selected_messages=body.session_ref_messages,
            )
        except SessionReferenceError as exc:
            _http_error(400, "invalid_session_ref", str(exc))
        return {"references": serialize_session_references(references)}

    @app.post("/api/agents/{agent_name}/chat/stream")
    async def agent_chat_stream(
        agent_name: str,
        body: ChatBody,
        request: Request,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        if body.session_id is not None:
            if (
                await _owned_session(
                    session, body.session_id, agent.name, user, min_role=ROLE_EDITOR
                )
                is None
            ):
                _http_error(404, "not_found", "会话不存在")
            if await RunStore(session).is_busy(body.session_id):
                _http_error(409, "session_busy", "该会话已有运行中的请求，请稍后再试")

        return StreamingResponse(
            _sse_stream(agent_name, body, request.state.token, user, request),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    async def _get_model_config(session: AsyncSession, session_id: str, kind: str, user: dict):
        session_row = await _owned_session(session, session_id, kind, user)
        if session_row is None:
            _http_error(404, "not_found", "会话不存在")
        return {
            "session_id": session_id,
            "model_override": session_row.get("model_override"),
            "reasoning_effort_override": session_row.get("effort_override"),
        }

    async def _patch_model_config(
        session: AsyncSession,
        session_id: str,
        kind: str,
        user: dict,
        body: ModelConfigBody,
    ):
        session_row = await _owned_session(session, session_id, kind, user, min_role=ROLE_EDITOR)
        if session_row is None:
            _http_error(404, "not_found", "会话不存在")
        row = await session.get(ChatSession, session_id)
        if row is None:
            _http_error(404, "not_found", "会话不存在")
        model = body.model
        effort = body.reasoning_effort
        row.model_override = model.strip() if isinstance(model, str) and model.strip() else None
        row.effort_override = effort if isinstance(effort, str) and effort.strip() else None
        await session.commit()
        return {
            "session_id": session_id,
            "model_override": row.model_override,
            "reasoning_effort_override": row.effort_override,
        }

    async def _resources_payload(session: AsyncSession, session_id: str, user: dict) -> dict:
        skills = await get_bound_skills(session, session_id, user, settings)
        kbs = await get_bound_kbs(session, session_id, user, settings)
        row = await session.get(ChatSession, session_id)
        return {
            "skill_ids": [skill.id for skill in skills],
            "skills": [skill_payload(skill, user) for skill in skills],
            "kb_ids": [kb.id for kb in kbs],
            "knowledge_bases": [kb_payload(kb, user) for kb in kbs],
            "web_search": bool(row.web_search_enabled) if row is not None else False,
            "web_search_provider": row.web_search_provider if row is not None else None,
        }

    async def _require_resources_agent(
        agent_name: str,
        session_id: str,
        user: dict,
        session,
        *,
        web_search_requested: bool = False,
        min_role: str = ROLE_VIEWER,
    ):
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        if not (agent.skills_enabled or agent.knowledge_enabled or agent.web_search_enabled):
            if web_search_requested:
                _http_error(400, "web_search_not_supported", "该 agent 不支持联网搜索")
            _http_error(
                400,
                "resources_not_supported",
                "该 agent 不支持技能、知识库或联网搜索",
            )
        if await _owned_session(session, session_id, agent.name, user, min_role=min_role) is None:
            _http_error(404, "not_found", "会话不存在")
        return agent

    @app.get("/api/agents/{agent_name}/chat/{session_id}/resources")
    async def agent_resources_get(
        agent_name: str,
        session_id: str,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        await _require_resources_agent(agent_name, session_id, user, session)
        return await _resources_payload(session, session_id, user)

    @app.patch("/api/agents/{agent_name}/chat/{session_id}/resources")
    async def agent_resources_patch(
        agent_name: str,
        session_id: str,
        body: ResourcesBody,
        request: Request,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        provider_provided = "web_search_provider" in body.model_fields_set
        agent = await _require_resources_agent(
            agent_name,
            session_id,
            user,
            session,
            web_search_requested=body.web_search is not None or provider_provided,
            min_role=ROLE_EDITOR,
        )
        if (
            body.skill_ids is None
            and body.kb_ids is None
            and body.web_search is None
            and not provider_provided
        ):
            _http_error(
                400,
                "invalid_request",
                "至少提供 skill_ids、kb_ids、web_search 或 web_search_provider",
            )
        requested_provider = (body.web_search_provider or "").strip().lower() or None
        if (
            provider_provided
            and requested_provider is not None
            and requested_provider not in PROVIDER_NAMES
        ):
            _http_error(
                400,
                "invalid_request",
                "web_search_provider 只能是 deepseek 或 tavily",
            )
        providers, default_provider = await _web_search_context(request.state.token)
        if provider_provided and requested_provider is not None:
            if not agent.web_search_enabled:
                _http_error(400, "web_search_not_supported", "该 agent 不支持联网搜索")
            if requested_provider not in providers:
                _http_error(400, "web_search_not_supported", "该搜索源当前不可用")
        if body.web_search:
            if not agent.web_search_enabled:
                _http_error(400, "web_search_not_supported", "该 agent 不支持联网搜索")
            if not providers or (requested_provider is None and default_provider is None):
                _http_error(
                    400,
                    "web_search_not_supported",
                    "联网搜索当前不可用（未配置搜索服务或已关闭）",
                )
        if body.skill_ids is not None:
            if body.skill_ids and not agent.skills_enabled:
                _http_error(400, "skills_not_supported", "该 agent 不支持技能")
            skills = await resolve_skill_ids(session, body.skill_ids, user, settings)
            await set_session_skills(session, session_id, skills)
        if body.kb_ids is not None:
            if body.kb_ids and not agent.knowledge_enabled:
                _http_error(400, "knowledge_not_supported", "该 agent 不支持知识库")
            kbs = await resolve_kb_ids(session, body.kb_ids, user, settings)
            await set_session_kbs(session, session_id, kbs)
        if body.web_search is not None or provider_provided:
            row = await session.get(ChatSession, session_id)
            if row is None:
                _http_error(404, "not_found", "会话不存在")
            if body.web_search is not None:
                row.web_search_enabled = bool(body.web_search)
            if provider_provided:
                row.web_search_provider = requested_provider
            await session.commit()
        return await _resources_payload(session, session_id, user)

    @app.get("/api/agents/{agent_name}/chat/{session_id}/model-config")
    async def agent_model_config_get(
        agent_name: str,
        session_id: str,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        return await _get_model_config(session, session_id, agent.name, user)

    @app.patch("/api/agents/{agent_name}/chat/{session_id}/model-config")
    async def agent_model_config_patch(
        agent_name: str,
        session_id: str,
        body: ModelConfigBody,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        return await _patch_model_config(session, session_id, agent.name, user, body)

    @app.get("/api/agents/{agent_name}/chat/{session_id}/messages")
    async def agent_messages(
        agent_name: str,
        session_id: str,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = get_agent(agent_name)
        if agent is None or await _owned_session(session, session_id, agent.name, user) is None:
            _http_error(404, "not_found", "会话不存在")
        return await _messages_payload(session, session_id, user["id"])

    async def _feedback_message(
        session: AsyncSession,
        agent_name: str,
        session_id: str,
        message_id: int,
        user: dict,
    ) -> Message:
        """校验会话归属 + 消息属于该会话且为 assistant，否则统一 404。"""
        agent = get_agent(agent_name)
        if (
            agent is None
            or await _owned_session(session, session_id, agent.name, user, min_role=ROLE_EDITOR)
            is None
        ):
            _http_error(404, "not_found", "会话不存在")
        row = await session.get(Message, message_id)
        if row is None or row.session_id != session_id or row.role != "assistant":
            _http_error(404, "not_found", "消息不存在")
        return row

    @app.put("/api/agents/{agent_name}/chat/{session_id}/messages/{message_id}/feedback")
    async def agent_message_feedback_put(
        agent_name: str,
        session_id: str,
        message_id: int,
        body: FeedbackBody,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        rating = body.rating
        if not isinstance(rating, str) or rating not in FEEDBACK_RATINGS:
            _http_error(400, "invalid_request", "rating 只能是 up 或 down")
        raw_comment = body.comment
        if raw_comment is not None and not isinstance(raw_comment, str):
            _http_error(400, "invalid_request", "comment 必须是字符串或 null")
        try:
            comment = normalize_comment(raw_comment)
        except FeedbackValidationError as exc:
            _http_error(400, "invalid_request", str(exc))
        await _feedback_message(session, agent_name, session_id, message_id, user)
        row = await upsert_feedback(
            session,
            user_id=user["id"],
            session_id=session_id,
            message_id=message_id,
            rating=rating,
            comment=comment,
        )
        return {
            "message_id": row.message_id,
            "rating": row.rating,
            "comment": row.comment,
            "updated_at": row.updated_at.isoformat(),
        }

    @app.delete("/api/agents/{agent_name}/chat/{session_id}/messages/{message_id}/feedback")
    async def agent_message_feedback_delete(
        agent_name: str,
        session_id: str,
        message_id: int,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        await _feedback_message(session, agent_name, session_id, message_id, user)
        await delete_feedback(session, user_id=user["id"], message_id=message_id)
        return {"deleted": True}

    @app.get("/api/agents/{agent_name}/chat/{session_id}/answer-watches")
    async def agent_answer_watches_list(
        agent_name: str,
        session_id: str,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = get_agent(agent_name)
        if agent is None or await _owned_session(session, session_id, agent.name, user) is None:
            _http_error(404, "not_found", "会话不存在")
        rows = (
            await session.execute(
                select(KbAnswerWatch, KnowledgeBase.name)
                .outerjoin(KnowledgeBase, KnowledgeBase.id == KbAnswerWatch.kb_id)
                .where(
                    KbAnswerWatch.user_id == user["id"],
                    KbAnswerWatch.session_id == session_id,
                )
                .order_by(KbAnswerWatch.id.asc())
            )
        ).all()
        return [watch_payload(watch, kb_name=kb_name) for watch, kb_name in rows]

    async def _answer_watch_context(
        agent_name: str,
        session_id: str,
        message_id: int,
        user: dict,
        session: AsyncSession,
        *,
        min_role: str = ROLE_EDITOR,
    ) -> Message:
        agent = get_agent(agent_name)
        if (
            agent is None
            or await _owned_session(session, session_id, agent.name, user, min_role=min_role)
            is None
        ):
            _http_error(404, "not_found", "会话不存在")
        row = await session.get(Message, message_id)
        if row is None or row.session_id != session_id or row.role != "assistant":
            _http_error(404, "not_found", "消息不存在")
        return row

    @app.put("/api/agents/{agent_name}/chat/{session_id}/messages/{message_id}/answer-watches")
    async def agent_answer_watch_put(
        agent_name: str,
        session_id: str,
        message_id: int,
        body: AnswerWatchBody,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        await _answer_watch_context(agent_name, session_id, message_id, user, session)
        if len(body.question) > 1000:
            _http_error(400, "invalid_request", "问题不能超过 1000 字符")
        kb = await require_read(session, body.kb_id, user)
        binding = await session.scalar(
            select(SessionKnowledgeBase.kb_id).where(
                SessionKnowledgeBase.session_id == session_id,
                SessionKnowledgeBase.kb_id == kb.id,
            )
        )
        if binding is None:
            _http_error(400, "kb_not_bound", "请选择当前会话已绑定的知识库")
        watch = await session.scalar(
            select(KbAnswerWatch).where(
                KbAnswerWatch.user_id == user["id"],
                KbAnswerWatch.message_id == message_id,
            )
        )
        now = dt.datetime.now(dt.UTC)
        if watch is None:
            watch = KbAnswerWatch(
                user_id=user["id"],
                kb_id=kb.id,
                session_id=session_id,
                message_id=message_id,
                question=body.question,
                status="pending",
                checked_document_ids=[],
                created_at=now,
                updated_at=now,
            )
            session.add(watch)
        else:
            watch.kb_id = kb.id
            watch.session_id = session_id
            watch.question = body.question
            watch.status = "pending"
            watch.evidence = None
            watch.notified_at = None
            watch.updated_at = now
        await session.commit()
        await session.refresh(watch)
        return watch_payload(watch, kb_name=kb.name)

    @app.delete("/api/agents/{agent_name}/chat/{session_id}/messages/{message_id}/answer-watches")
    async def agent_answer_watch_delete(
        agent_name: str,
        session_id: str,
        message_id: int,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        await _answer_watch_context(agent_name, session_id, message_id, user, session)
        watch = await session.scalar(
            select(KbAnswerWatch).where(
                KbAnswerWatch.user_id == user["id"],
                KbAnswerWatch.message_id == message_id,
            )
        )
        if watch is not None and watch.status == "pending":
            watch.status = "cancelled"
            watch.updated_at = dt.datetime.now(dt.UTC)
            await session.commit()
        return {"cancelled": True}

    @app.get("/api/agents/{agent_name}/chat/{session_id}/steerings")
    async def agent_steerings_list(
        agent_name: str,
        session_id: str,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = get_agent(agent_name)
        if agent is None or await _owned_session(session, session_id, agent.name, user) is None:
            _http_error(404, "not_found", "会话不存在")
        rows = await SteeringStore(session).list_for_session(session_id)
        return [steering_payload(row) for row in rows]

    @app.post("/api/agents/{agent_name}/chat/{session_id}/runs/{run_id}/steering")
    async def agent_steering_submit(
        agent_name: str,
        session_id: str,
        run_id: str,
        body: SteeringBody,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = get_agent(agent_name)
        if (
            agent is None
            or await _owned_session(session, session_id, agent.name, user, min_role=ROLE_EDITOR)
            is None
        ):
            _http_error(404, "not_found", "会话不存在")
        if agent.name == "planning":
            _http_error(400, "steering_not_supported", "首版仅支持单 Agent 运行中的补充要求")
        if len(body.content) > 2000:
            _http_error(400, "invalid_request", "补充要求不能超过 2000 字符")
        try:
            row = await SteeringStore(session).submit(
                run_id=run_id,
                session_id=session_id,
                agent=agent.name,
                content=body.content,
            )
        except LookupError:
            _http_error(404, "not_found", "运行不存在")
        except SteeringStateError as exc:
            _http_error(409, "run_not_running", str(exc))
        await EventStore(session).append(
            SteeringSubmittedEvent(
                session_id=session_id,
                run_id=run_id,
                agent=agent.name,
                steering_id=row.id,
                content=row.content,
            )
        )
        return steering_payload(row)

    @app.delete("/api/agents/{agent_name}/chat/{session_id}/runs/{run_id}/steering/{steering_id}")
    async def agent_steering_withdraw(
        agent_name: str,
        session_id: str,
        run_id: str,
        steering_id: int,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = get_agent(agent_name)
        if (
            agent is None
            or await _owned_session(session, session_id, agent.name, user, min_role=ROLE_EDITOR)
            is None
        ):
            _http_error(404, "not_found", "会话不存在")
        try:
            row = await SteeringStore(session).withdraw(
                session_id=session_id, run_id=run_id, steering_id=steering_id
            )
        except LookupError:
            _http_error(404, "not_found", "补充要求不存在")
        except SteeringStateError as exc:
            _http_error(409, "steering_not_pending", str(exc))
        await EventStore(session).append(
            SteeringWithdrawnEvent(
                session_id=session_id,
                run_id=run_id,
                agent=agent.name,
                steering_id=row.id,
                content=row.content,
            )
        )
        return steering_payload(row)

    @app.post("/api/agents/{agent_name}/chat/{session_id}/cancel")
    async def agent_cancel(
        agent_name: str,
        session_id: str,
        request: Request,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = get_agent(agent_name)
        if (
            agent is None
            or await _owned_session(session, session_id, agent.name, user, min_role=ROLE_EDITOR)
            is None
        ):
            _http_error(404, "not_found", "会话不存在")
        run = await RunStore(session).get(session_id)
        run_id = run["id"] if run is not None and run["status"] == "running" else None
        pending = []
        if run_id is not None:
            pending = [
                item
                for item in await ApprovalStore(session).list(session_id, status="pending")
                if item["run_id"] == run_id
            ]
        cancelled = await RunStore(session).request_cancel(session_id)
        if run_id is not None:
            cancelled_approvals = await ApprovalStore(session).cancel_for_run(run_id)
            if cancelled_approvals:
                record_approval(
                    "cancel",
                    count=cancelled_approvals,
                    enabled=settings.metrics_enabled,
                )
            session_row = await session.get(ChatSession, session_id)
            thread_id = (pending[0].get("langgraph_thread_id") if pending else None) or (
                session_row.langgraph_thread_id if session_row is not None else None
            )
            if pending and thread_id:
                try:
                    await _resume_run(
                        agent_name=agent.name,
                        session=session,
                        session_id=session_id,
                        user=user,
                        token=request.state.token,
                        run_id=run_id,
                        thread_id=thread_id,
                        resume_value={"decision": "cancel"},
                    )
                except AgentInterrupted:
                    pass
                except Exception as exc:  # noqa: BLE001 - 取消请求不因恢复失败 5xx
                    logger.warning("取消暂停运行失败 (%s)", type(exc).__name__)
        return {"session_id": session_id, "cancelled": cancelled}

    @app.get("/api/agents/{agent_name}/chat/{session_id}/events")
    async def agent_events(
        agent_name: str,
        session_id: str,
        after_id: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=500),
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = get_agent(agent_name)
        if agent is None or await _owned_session(session, session_id, agent.name, user) is None:
            _http_error(404, "not_found", "会话不存在")
        events = await EventStore(session).list(session_id, after_id, limit)
        return [event.model_dump(mode="json") for event in events]

    @app.get("/api/agents/{agent_name}/chat/{session_id}/usage")
    async def agent_usage(
        agent_name: str,
        session_id: str,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = get_agent(agent_name)
        if agent is None or await _owned_session(session, session_id, agent.name, user) is None:
            _http_error(404, "not_found", "会话不存在")
        return {"session_id": session_id, **await RunStore(session).usage(session_id)}

    # —— 简历转发端点：转发到 Tool Bridge 的简历工具 ——

    async def _forward(
        tool_name: str,
        arguments: dict,
        token: str,
        client: httpx.AsyncClient | None,
    ):
        ok, payload = await mcp_tools.call_mcp_tool(
            tool_name,
            arguments,
            token,
            app.config["TOOL_BRIDGE_URL"],
            client=client,
        )
        if ok:
            return {"success": True, "data": payload}
        return {"success": False, "error": payload}

    @app.get("/api/resume/list")
    async def resume_list(
        request: Request,
        limit: int | None = Query(default=None, gt=0),
        user: dict = Depends(get_current_user),
    ):
        arguments: dict = {}
        if limit is not None:
            arguments["limit"] = limit
        return await _forward(
            "list_resumes", arguments, request.state.token, request.app.state.http_client
        )

    @app.get("/api/resume/{resume_id}")
    async def resume_get(
        resume_id: int,
        request: Request,
        user: dict = Depends(get_current_user),
    ):
        return await _forward(
            "get_resume",
            {"resume_id": resume_id},
            request.state.token,
            request.app.state.http_client,
        )

    @app.patch("/api/resume/{resume_id}")
    async def resume_update_content(
        resume_id: int,
        body: ResumeContentBody,
        request: Request,
        user: dict = Depends(get_current_user),
    ):
        # 复用现有 MCP 工具：先取标题，再按标题整体保存正文。
        current = await _forward(
            "get_resume",
            {"resume_id": resume_id},
            request.state.token,
            request.app.state.http_client,
        )
        if not current.get("success"):
            return current
        title = ((current.get("data") or {}).get("title") or "").strip()
        if not title:
            _http_error(500, "resume_invalid", "简历缺少标题，无法保存正文")
        return await _forward(
            "save_resume",
            {"title": title, "content": body.content},
            request.state.token,
            request.app.state.http_client,
        )

    @app.delete("/api/resume/{resume_id}")
    async def resume_delete(
        resume_id: int,
        request: Request,
        user: dict = Depends(get_current_user),
    ):
        return await _forward(
            "delete_resume",
            {"resume_id": resume_id},
            request.state.token,
            request.app.state.http_client,
        )

    app.include_router(
        skills_router,
        dependencies=[Depends(get_current_user)],
    )
    app.include_router(
        knowledge_router,
        dependencies=[Depends(get_current_user)],
    )
    app.include_router(
        approvals_router,
        dependencies=[Depends(get_current_user)],
    )
    app.include_router(
        automation_router,
        dependencies=[Depends(get_current_user)],
    )
    # Webhook 触发端点不使用 JWT，改为 X-Webhook-Secret 校验。
    app.include_router(webhook_trigger_router)
    app.include_router(
        checkpoints_router,
        dependencies=[Depends(get_current_user)],
    )
    app.include_router(
        context_router,
        dependencies=[Depends(get_current_user)],
    )
    app.include_router(
        memory_router,
        dependencies=[Depends(get_current_user)],
    )
    # 资产路由：鉴权依赖只挂在写端点；签名读取（GET /api/assets/<token>）必须公开，
    # 因此这里不能传全局 dependencies。
    app.include_router(build_assets_router(get_current_user))
    app.include_router(build_prompts_router(get_current_user, get_admin_user))

    # ------------------------------------------------------------------
    # 用量与配额 API
    # ------------------------------------------------------------------

    @app.get("/api/usage/me")
    async def usage_me(
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        snapshot = await load_quota_snapshot(session, user["id"])
        bounds = period_bounds()
        return {
            "user_id": user["id"],
            "daily": {
                "tokens_used": snapshot.daily_tokens_used,
                "token_limit": snapshot.daily_token_limit,
                "resets_at": bounds["daily"][1].isoformat(),
            },
            "monthly": {
                "tokens_used": snapshot.monthly_tokens_used,
                "token_limit": snapshot.monthly_token_limit,
                "resets_at": bounds["monthly"][1].isoformat(),
            },
        }

    # ------------------------------------------------------------------
    # 服务 API Key API（仅登录令牌可管理自己的 Key）
    # ------------------------------------------------------------------

    @app.post("/api/api-keys")
    async def api_keys_create(
        body: ApiKeyBody,
        request: Request,
        user: dict = Depends(_require_session_user),
        session: AsyncSession = Depends(get_session),
    ):
        try:
            row, raw = await create_api_key(
                session,
                user_id=user["id"],
                username=str(user.get("username") or ""),
                role=str(user.get("role") or "user"),
                name=body.name,
                scopes=body.scopes,
            )
        except ApiKeyValidationError as exc:
            _http_error(400, "invalid_request", str(exc))
        await _commit_audit(
            session,
            request,
            user_id=user["id"],
            action="api_key.created",
            resource_type="api_key",
            resource_id=row.id,
            detail={"name": row.name, "prefix": row.prefix, "scopes": list(row.scopes or [])},
        )
        payload = api_key_public(row)
        payload["key"] = raw  # 明文仅此一次返回
        return payload

    @app.get("/api/api-keys")
    async def api_keys_list(
        include_revoked: bool = Query(default=False),
        user: dict = Depends(_require_session_user),
        session: AsyncSession = Depends(get_session),
    ):
        rows = await list_api_keys(session, user["id"], include_revoked=include_revoked)
        return [api_key_public(row) for row in rows]

    @app.delete("/api/api-keys/{key_id}")
    async def api_keys_revoke(
        key_id: int,
        request: Request,
        user: dict = Depends(_require_session_user),
        session: AsyncSession = Depends(get_session),
    ):
        is_admin = user.get("role") == "admin"
        row = await revoke_api_key(session, user["id"], key_id, is_admin=is_admin)
        if row is None:
            _http_error(404, "not_found", "API Key 不存在")
        detail: dict[str, Any] = {"name": row.name, "prefix": row.prefix}
        if row.user_id != user["id"]:
            detail["owner_user_id"] = row.user_id
        await _commit_audit(
            session,
            request,
            user_id=user["id"],
            action="api_key.revoked",
            resource_type="api_key",
            resource_id=row.id,
            detail=detail,
        )
        return {"revoked": row.id, "revoked_at": row.revoked_at}

    def _validate_quota_body(body: QuotaBody) -> None:
        if body.period not in ("daily", "monthly"):
            _http_error(400, "invalid_request", "period 只能是 daily 或 monthly")
        if body.token_limit is not None and body.token_limit < 0:
            _http_error(400, "invalid_request", "token_limit 不能为负数")

    @app.get("/api/admin/quotas")
    async def admin_quotas_list(
        _admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        return {"quotas": await list_quotas(session)}

    @app.put("/api/admin/quotas/global")
    async def admin_quota_global(
        body: QuotaBody,
        request: Request,
        admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        _validate_quota_body(body)
        row = await set_quota(session, None, body.period, body.token_limit)
        payload = {
            "user_id": None,
            "period": row.period,
            "token_limit": row.token_limit,
        }
        await _commit_audit(
            session,
            request,
            user_id=admin["id"],
            action="quota.updated",
            resource_type="quota",
            resource_id="global",
            detail=payload,
        )
        return payload

    @app.put("/api/admin/quotas/users/{user_id}")
    async def admin_quota_user(
        user_id: int,
        body: QuotaBody,
        request: Request,
        admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        _validate_quota_body(body)
        row = await set_quota(session, user_id, body.period, body.token_limit)
        payload = {
            "user_id": user_id,
            "period": row.period,
            "token_limit": row.token_limit,
        }
        await _commit_audit(
            session,
            request,
            user_id=admin["id"],
            action="quota.updated",
            resource_type="quota",
            resource_id=str(user_id),
            detail=payload,
        )
        return payload

    def _parse_optional_time(raw: str | None) -> dt.datetime | None:
        if raw is None or not raw.strip():
            return None
        text = raw.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = dt.datetime.fromisoformat(text)
        except ValueError:
            _http_error(400, "invalid_request", "时间参数必须是 ISO 8601 格式")
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.UTC)
        return parsed.astimezone(dt.UTC)

    def _parse_summary_time(raw: str | None, default: dt.datetime) -> dt.datetime:
        parsed = _parse_optional_time(raw)
        return default if parsed is None else parsed

    @app.get("/api/admin/audit-logs")
    async def admin_audit_logs(
        user_id: int | None = Query(default=None),
        actor_type: str | None = Query(default=None),
        action: str | None = Query(default=None),
        resource_type: str | None = Query(default=None),
        resource_id: str | None = Query(default=None),
        start: str | None = Query(default=None, alias="from"),
        end: str | None = Query(default=None, alias="to"),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        _admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        if actor_type is not None and actor_type not in ACTOR_TYPES:
            _http_error(400, "invalid_request", "actor_type 只能是 user/api_key/system")
        start_at = _parse_optional_time(start)
        end_at = _parse_optional_time(end)
        if start_at is not None and end_at is not None and end_at <= start_at:
            _http_error(400, "invalid_request", "to 必须晚于 from")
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

    @app.get("/api/admin/usage/summary")
    async def admin_usage_summary(
        group_by: str = Query("model"),
        start: str | None = Query(None, alias="from"),
        end: str | None = Query(None, alias="to"),
        _admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        if group_by not in ("user", "workspace", "agent", "model"):
            _http_error(400, "invalid_request", "group_by 只能是 user/workspace/agent/model")
        now = dt.datetime.now(dt.UTC)
        start_at = _parse_summary_time(start, now - dt.timedelta(days=30))
        end_at = _parse_summary_time(end, now)
        if end_at <= start_at:
            _http_error(400, "invalid_request", "to 必须晚于 from")
        rows = await usage_summary(session, start=start_at, end=end_at, group_by=group_by)
        return {
            "group_by": group_by,
            "from": start_at.isoformat(),
            "to": end_at.isoformat(),
            "rows": rows,
        }

    @app.get("/api/admin/feedback/export")
    async def admin_feedback_export(
        format: str = Query("jsonl"),
        rating: str | None = Query(None),
        start: str | None = Query(None, alias="from"),
        end: str | None = Query(None, alias="to"),
        _admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        if format != "jsonl":
            _http_error(400, "invalid_request", "format 目前仅支持 jsonl")
        rating_filter: str | None = None
        if rating is not None and rating.strip():
            rating_filter = rating.strip()
            if rating_filter not in FEEDBACK_RATINGS:
                _http_error(400, "invalid_request", "rating 只能是 up 或 down")
        start_at = _parse_optional_time(start)
        end_at = _parse_optional_time(end)
        if start_at is not None and end_at is not None and end_at <= start_at:
            _http_error(400, "invalid_request", "to 必须晚于 from")
        items = await export_feedback(session, rating=rating_filter, start=start_at, end=end_at)
        body = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in items)
        return Response(body, media_type="application/x-ndjson; charset=utf-8")

    def _parse_observability_range(
        start: str | None, end: str | None
    ) -> tuple[dt.datetime, dt.datetime]:
        now = dt.datetime.now(dt.UTC)
        start_at = _parse_summary_time(start, now - dt.timedelta(days=30))
        end_at = _parse_summary_time(end, now)
        if end_at <= start_at:
            _http_error(400, "invalid_request", "to 必须晚于 from")
        return start_at, end_at

    @app.get("/api/admin/observability/overview")
    async def admin_observability_overview(
        start: str | None = Query(None, alias="from"),
        end: str | None = Query(None, alias="to"),
        _admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        start_at, end_at = _parse_observability_range(start, end)
        overview = await observability_overview(session, start=start_at, end=end_at)
        return {
            "from": start_at.isoformat(),
            "to": end_at.isoformat(),
            **overview,
        }

    @app.get("/api/admin/observability/tools")
    async def admin_observability_tools(
        start: str | None = Query(None, alias="from"),
        end: str | None = Query(None, alias="to"),
        _admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        start_at, end_at = _parse_observability_range(start, end)
        tools = await observability_tools(session, start=start_at, end=end_at)
        return {
            "from": start_at.isoformat(),
            "to": end_at.isoformat(),
            "tools": tools,
        }

    @app.get("/api/admin/usage/timeseries")
    async def admin_usage_timeseries(
        group_by: str = Query("model"),
        interval: str = Query("day"),
        start: str | None = Query(None, alias="from"),
        end: str | None = Query(None, alias="to"),
        _admin: dict = Depends(get_admin_user),
        session: AsyncSession = Depends(get_session),
    ):
        if interval not in ("day",):
            _http_error(400, "invalid_request", "interval 只能为 day")
        if group_by not in ("model", "agent", "user"):
            _http_error(400, "invalid_request", "group_by 只能是 model/agent/user")
        start_at, end_at = _parse_observability_range(start, end)
        rows = await usage_timeseries(
            session,
            start=start_at,
            end=end_at,
            group_by=group_by,
            interval=interval,
        )
        return {
            "group_by": group_by,
            "interval": interval,
            "from": start_at.isoformat(),
            "to": end_at.isoformat(),
            "rows": rows,
        }

    return app


app = create_app()
