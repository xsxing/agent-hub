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

import logging
import os
from contextlib import asynccontextmanager
from typing import Any, NoReturn

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from . import mcp_tools
from .agents import AGENTS, get_agent, list_agents
from .config_forward_proxy import ConfigFetchError
from .deepseek import DeepseekError
from .extensions import (
    build_engine,
    ensure_database_ready,
    get_session,
)
from .framework.agent import build_messages as build_agent_messages
from .framework.agent import run as run_agent_runtime
from .framework.config import Settings
from .framework.llm import LitellmGateway, LLMConfig, LLMGatewayError
from .framework.models import ToolBinding
from .framework.orchestration import run_orchestrated
from .framework.persistence import EventStore, RunStore, SessionBusy
from .framework.tools import ToolContext, resolve_tools
from .framework.workspace import (
    Workspace,
    WorkspaceConfigError,
    build_workspace_source,
)
from .history import append_message, create_session, get_session_row, list_messages
from .knowledge.api import router as knowledge_router
from .knowledge.prompt import apply_knowledge
from .knowledge.service import (
    KnowledgeError,
    get_bound_kbs,
    kb_payload,
    resolve_kb_ids,
    set_session_kbs,
)
from .mcp_tools import ToolAuthError, ToolProxyError, http_client_scope
from .model_config import ModelConfigError, merge
from .models import ChatSession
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
from .suggest_actions import suggest_actions

# 环境变量默认值（见全局约束）
DEFAULT_TOOL_BRIDGE_URL = "http://127.0.0.1:8002"
DEFAULT_HUB_SERVER_URL = "http://127.0.0.1:8001"
DEFAULT_DATABASE_URL = "postgresql+asyncpg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime"
MAX_REQUEST_BYTES = 25 * 1024 * 1024

logger = logging.getLogger(__name__)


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
) -> dict:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()
    token = credentials.credentials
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
    request.state.token = token
    return user


def _http_error(status: int, code: str, message: str) -> NoReturn:
    raise HTTPException(status_code=status, detail={"code": code, "message": message})


class ChatBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: str
    session_id: str | None = None
    skill_ids: list[str] | None = None
    kb_ids: list[str] | None = None

    @field_validator("message")
    @classmethod
    def _message_required(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message 必须是非空字符串")
        return value


class ResourcesBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    skill_ids: list[str] | None = None
    kb_ids: list[str] | None = None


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
        http_client = httpx.AsyncClient(timeout=30.0)
        app.state.http_client = http_client
        token = mcp_tools.set_http_client(http_client)
        try:
            await ensure_database_ready(engine)
            yield
        finally:
            mcp_tools.reset_http_client(token)
            await http_client.aclose()
            await engine.dispose()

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

    async def _owned_session(
        session: AsyncSession, session_id: str, kind: str, user: dict
    ) -> dict | None:
        """查属于当前用户的指定种类会话；不存在/非本人/种类不符统一返回 None。"""
        row = await get_session_row(session_id, session=session)
        if row is None or row["user_id"] != user["id"] or row["kind"] != kind:
            return None
        return row

    async def _messages_payload(session: AsyncSession, session_id: str):
        rows = await list_messages(session_id, session=session)
        return [
            {
                "role": row["role"],
                "content": row["content"],
                "created_at": row["created_at"].isoformat(),
            }
            for row in rows
        ]

    async def _gateway_for(agent, override: dict | None, token: str):
        """选择网关：显式注入（测试/自定义）优先，否则生产 litellm。"""
        if app.config.get("LLM_GATEWAY") is not None:
            return app.config["LLM_GATEWAY"], LLMConfig(
                provider="injected",
                base_url="",
                api_key="",
                model="",
                temperature=agent.temperature,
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
        )
        return LitellmGateway(), config

    async def _agent_tool_names(agent, token: str, user: dict) -> list[str]:
        """列出 agent 的工具名；动态来源失败时降级为空列表。"""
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
            return [spec.name for spec in (await resolve_tools(agent.tools, ctx)).specs]
        except Exception as e:  # noqa: BLE001 - 元数据接口不应因工具发现失败而 502
            logger.warning("列出 agent %s 的工具失败: %s", agent.name, e)
            return []

    def _agent_with_workspace(agent, session_id: str, user: dict):
        """按双重开关给 agent 追加工作区工具源，并构造本会话 Workspace。"""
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
        workspace = Workspace(settings.workspace_root, user["id"], session_id, settings)
        return agent.model_copy(update={"tools": binding}), workspace

    async def _handle_agent(
        agent_name: str,
        body: ChatBody,
        request: Request,
        user: dict,
        session: AsyncSession,
    ):
        """统一 agent 端点：校验、会话、运行、事件落库、消息视图与建议动作。"""
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        agent_spec = agent

        token = request.state.token

        async def _resolve_skills(skill_ids: list[str]):
            if skill_ids and not agent_spec.skills_enabled:
                _http_error(400, "skills_not_supported", "该 agent 不支持技能")
            return await resolve_skill_ids(session, skill_ids, user, settings)

        async def _resolve_kbs(kb_ids: list[str]):
            if kb_ids and not agent_spec.knowledge_enabled:
                _http_error(400, "knowledge_not_supported", "该 agent 不支持知识库")
            return await resolve_kb_ids(session, kb_ids, user, settings)

        requested_skills = (
            await _resolve_skills(body.skill_ids) if body.skill_ids is not None else None
        )
        requested_kbs = await _resolve_kbs(body.kb_ids) if body.kb_ids is not None else None

        session_id = body.session_id
        session_row = None
        if session_id is None:
            session_id = await create_session(user["id"], agent.name, session=session)
            if requested_skills is not None:
                await set_session_skills(session, session_id, requested_skills)
            if requested_kbs is not None:
                await set_session_kbs(session, session_id, requested_kbs)
        else:
            session_row = await _owned_session(session, session_id, agent.name, user)
            if session_row is None:
                _http_error(404, "not_found", "会话不存在")
            if requested_skills is not None:
                await set_session_skills(session, session_id, requested_skills)
            if requested_kbs is not None:
                await set_session_kbs(session, session_id, requested_kbs)
        override = (
            {
                "model": session_row.get("model_override"),
                "reasoning_effort": session_row.get("effort_override"),
            }
            if session_row
            else None
        )

        agent, workspace = _agent_with_workspace(agent, session_id, user)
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
        bound_kb_ids = [kb.id for kb in bound_kbs]

        # 历史要先取再追加：build_messages 会把本次消息拼在末尾
        history_rows = await list_messages(session_id, session=session)

        run_store = RunStore(session)
        try:
            run_id = await run_store.start(session_id, agent.name)
        except SessionBusy:
            _http_error(409, "session_busy", "该会话已有运行中的请求，请稍后再试")

        await append_message(session_id, "user", body.message, session=session)
        messages = build_agent_messages(
            history_rows, body.message, agent.system_prompt, agent.history_limit
        )
        event_store = EventStore(session)

        async def sink(event):
            await event_store.append(event)

        async def cancel_check() -> bool:
            return await RunStore(session).is_cancelled(run_id)

        gateway, config = await _gateway_for(agent, override, token)
        ctx = ToolContext(
            token=token,
            tool_bridge_url=app.config["TOOL_BRIDGE_URL"],
            user_id=user["id"],
            session_id=session_id,
            agent_name=agent.name,
            workspace=workspace,
            db_session=session,
            settings=settings,
            app_config=app.config,
            extra={
                "skill_ids": bound_skill_ids,
                "kb_ids": bound_kb_ids,
            },
        )
        try:
            if agent.name == "planning":
                result = await run_orchestrated(
                    agent,
                    messages,
                    gateway,
                    config,
                    ctx,
                    AGENTS,
                    event_sink=sink,
                    run_id=run_id,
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
                )
            await run_store.finish(run_id, result.stop_reason, result.metrics)
        except Exception:
            # 事件已尽量落库；运行记录必须离开 running，避免会话永久 409
            try:
                await run_store.finish(run_id, "error")
            except Exception:  # noqa: BLE001 - 保留原始异常
                logger.exception("标记运行失败时出错 run_id=%s", run_id)
            raise

        await append_message(session_id, "assistant", result.reply, session=session)
        payload: dict[str, Any] = {"session_id": session_id, "reply": result.reply}
        if agent.suggest_actions:
            payload["suggested_actions"] = suggest_actions(result.reply, result.executed_tools)
        return payload

    @app.get("/api/agents")
    async def agents_list(
        request: Request,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        token = request.state.token
        return [
            {
                "name": agent.name,
                "title": agent.title,
                "description": agent.description,
                "tools": await _agent_tool_names(agent, token, user),
                "capabilities": {
                    "skills": agent.skills_enabled,
                    "knowledge": agent.knowledge_enabled,
                },
            }
            for agent in list_agents()
        ]

    @app.post("/api/agents/{agent_name}/chat")
    async def agent_chat(
        agent_name: str,
        body: ChatBody,
        request: Request,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        return await _handle_agent(agent_name, body, request, user, session)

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
        session_row = await _owned_session(session, session_id, kind, user)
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
        return {
            "skill_ids": [skill.id for skill in skills],
            "skills": [skill_payload(skill, user) for skill in skills],
            "kb_ids": [kb.id for kb in kbs],
            "knowledge_bases": [kb_payload(kb, user) for kb in kbs],
        }

    async def _require_resources_agent(agent_name: str, session_id: str, user: dict, session):
        agent = get_agent(agent_name)
        if agent is None:
            _http_error(404, "not_found", "agent 不存在")
        if not (agent.skills_enabled or agent.knowledge_enabled):
            _http_error(400, "resources_not_supported", "该 agent 不支持技能或知识库")
        if await _owned_session(session, session_id, agent.name, user) is None:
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
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = await _require_resources_agent(agent_name, session_id, user, session)
        if body.skill_ids is None and body.kb_ids is None:
            _http_error(400, "invalid_request", "至少提供 skill_ids 或 kb_ids")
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
        return await _messages_payload(session, session_id)

    @app.post("/api/agents/{agent_name}/chat/{session_id}/cancel")
    async def agent_cancel(
        agent_name: str,
        session_id: str,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        agent = get_agent(agent_name)
        if agent is None or await _owned_session(session, session_id, agent.name, user) is None:
            _http_error(404, "not_found", "会话不存在")
        cancelled = await RunStore(session).request_cancel(session_id)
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

    return app


app = create_app()
