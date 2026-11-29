"""agent 服务：Flask 工厂 + JWT 透传鉴权。

自己不签发令牌：请求头 Authorization: Bearer <access_token> 原样转发给
Hub Server /api/auth/me 验证并取用户信息。Hub Server明确回 401 才是令牌无效（应用回
401 unauthorized）；Hub Server其他异常状态码、响应体异常或不可达都是鉴权服务
不可用（应用回 502 auth_unavailable），不把后端故障当成令牌问题踢用户下线。

数据库：PostgreSQL（Agent Runtime自己的库），Flask-SQLAlchemy 接管连接与会话，
表结构由 Alembic 管理（agent-runtime/agent_runtime/alembic/）——启动时只检查
alembic_version 表存在，不存在即 fail fast（提示先执行迁移）。
"""

import os

import requests
from flask import Flask, g, jsonify, request
from flask_cors import CORS
from sqlalchemy import inspect

from . import mcp_tools, resume_agent
from .agents import AGENTS, get_agent, list_agents
from .config_forward_proxy import ConfigFetchError, fetch_backend_config
from .deepseek import DeepseekError
from .extensions import db
from .framework.agent import build_messages as build_agent_messages
from .framework.agent import run as run_agent_runtime
from .framework.config import Settings
from .framework.llm import LitellmGateway, LLMConfig, LLMResponse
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
from .knowledge.api import bp as knowledge_bp
from .knowledge.prompt import apply_knowledge
from .knowledge.service import (
    KnowledgeError,
    get_bound_kbs,
    kb_payload,
    resolve_kb_ids,
    set_session_kbs,
)
from .mcp_tools import ToolAuthError, ToolProxyError
from .model_config import merge
from .models import ChatSession
from .skills.api import bp as skills_bp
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
DEFAULT_DATABASE_URL = "postgresql+psycopg://agent_hub:agent_hub_dev@127.0.0.1:5432/agent_runtime"


class AuthError(Exception):
    """请求未通过认证（Hub Server明确拒绝了令牌）。"""


class AuthUnavailable(Exception):
    """鉴权服务本身不可用：Hub Server异常、响应异常或网络失败（非令牌问题）。"""


class _SessionGateway:
    """把旧的 ``_call_deepseek`` 适配成 LLMGateway，用于兼容测试注入与旧配置路径。"""

    def __init__(self, call, session_override: dict | None):
        self._call = call
        self._session_override = session_override

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None,
        config: LLMConfig,
    ) -> LLMResponse:
        content, tool_calls = self._call(
            messages,
            tools=tools,
            temperature=config.temperature,
            session_override=self._session_override,
        )
        return LLMResponse(content=content or "", tool_calls=list(tool_calls or []))


def verify_user(token: str, auth_url: str) -> dict:
    """拿 access token 向Hub Server换取用户信息。

    成功返回 {"id", "username", "role"}；令牌无效（Hub Server回 401）抛
    AuthError；网络失败、Hub Server返回其他状态码，或响应体不是含整数 id 的
    JSON 对象一律抛 AuthUnavailable——鉴权失败与鉴权服务不可用是两回事，
    不能把后端故障当成令牌无效。
    """
    try:
        response = requests.get(
            f"{auth_url}/api/auth/me",
            headers={"Authorization": f"Bearer {token}"},
            timeout=10.0,
        )
    except requests.RequestException as e:
        raise AuthUnavailable(f"Hub Server不可达: {e.__class__.__name__}") from None
    if response.status_code == 401:
        # Hub Server明确拒绝令牌：这是唯一的"未认证"情形（异常消息不含令牌）
        raise AuthError("Hub Server拒绝了该令牌")
    try:
        body = response.json()
    except requests.RequestException:
        # 非 JSON 响应体抛的 JSONDecodeError 在当前 requests 版本里
        # 是 RequestException 的子类，与连接失败同归 AuthUnavailable
        raise AuthUnavailable("Hub Server响应不是 JSON") from None
    if (
        response.status_code != 200
        or not isinstance(body, dict)
        or not isinstance(body.get("id"), int)
    ):
        raise AuthUnavailable(f"Hub Server响应异常（HTTP {response.status_code}）")
    return body


def create_app(
    mcp_url: str | None = None,
    auth_url: str | None = None,
    deepseek=None,
    llm_gateway=None,
    embedding_provider=None,
) -> Flask:
    app = Flask(__name__)
    app.config["LLM_GATEWAY"] = llm_gateway
    # 测试注入；None 时知识库请求按 AGENT_EMBEDDING_* 惰性构造（启动不连接）
    app.config["EMBEDDING_PROVIDER"] = embedding_provider
    app.config["DEEPSEEK_INJECTED"] = deepseek is not None
    app.config["AGENT_SETTINGS"] = Settings.from_env()
    # 工作区工具启用后只允许走 sandbox；缺少配置时在启动阶段 fail fast，
    # 而不是每个请求报错或静默回退到进程内执行。
    agent_settings = app.config["AGENT_SETTINGS"]
    if (
        agent_settings.workspace_tools_enabled
        and not (agent_settings.workspace_sandbox_url or "").strip()
    ):
        raise WorkspaceConfigError(
            "已启用工作区工具（AGENT_WORKSPACE_TOOLS_ENABLED=true），"
            "但未配置 AGENT_WORKSPACE_SANDBOX_URL；拒绝使用进程内实现"
        )
    app.config["TOOL_BRIDGE_URL"] = mcp_url or os.environ.get(
        "TOOL_BRIDGE_URL", DEFAULT_TOOL_BRIDGE_URL
    )
    app.config["HUB_SERVER_URL"] = auth_url or os.environ.get(
        "HUB_SERVER_URL", DEFAULT_HUB_SERVER_URL
    )
    # 技能包/文档上传经 nginx 到达 agent；限制请求体，避免大包拖垮进程。
    # 知识库单文档上限 20MB，multipart 开销留余量到 25MB。
    app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024
    # deepseek 参数是 duck-typed 的 chat(messages, tools, temperature) 函数。
    # None 时用真 DeepSeek：配置按请求解析（全局 + 会话覆盖合并，经Tool Bridge转发），
    # 每次构造 openai 客户端（无网络调用，配置变更即时生效）。测试注入 fake 不变。
    if deepseek is not None:
        app.config["DEEPSEEK"] = deepseek
    else:
        from .model_config import ModelConfigError

        def _deepseek_with_config(messages, tools=None, temperature=0.3, session_override=None):
            from .config_forward_proxy import fetch_backend_config
            from .model_config import build_client, merge

            auth_header = request.headers.get("Authorization", "")
            token = (
                auth_header[len("Bearer ") :].strip() if auth_header.startswith("Bearer ") else ""
            )
            backend = fetch_backend_config(app.config["TOOL_BRIDGE_URL"], token)
            config = merge(backend, session_override)
            return build_client(config).chat(
                messages,
                tools=tools,
                temperature=temperature,
                model=config.model,
                reasoning_effort=config.reasoning_effort,
            )

        def _deepseek_entry(messages, tools=None, temperature=0.3, session_override=None):
            from .config_forward_proxy import ConfigFetchError
            from .model_config import ModelConfigError

            try:
                return _deepseek_with_config(messages, tools, temperature, session_override)
            except (ModelConfigError, ConfigFetchError) as e:
                raise DeepseekError(e.kind, str(e)) from None

        app.config["DEEPSEEK"] = _deepseek_entry

    def _call_deepseek(messages, tools=None, temperature=0.3, session_override=None):
        """调用已配置的 deepseek callable：兼容不接受 session_override 的旧签名（测试 fake）。"""
        import inspect

        fn = app.config["DEEPSEEK"]
        try:
            accepts = "session_override" in inspect.signature(fn).parameters
        except (TypeError, ValueError):
            accepts = False
        if accepts:
            return fn(
                messages, tools=tools, temperature=temperature, session_override=session_override
            )
        return fn(messages, tools=tools, temperature=temperature)

    # Agent Runtime自己的库；表结构由 Alembic 管理，这里只连接不建表
    app.config["SQLALCHEMY_DATABASE_URI"] = (
        os.environ.get("AGENT_RUNTIME_DATABASE_URL") or DEFAULT_DATABASE_URL
    )
    # 会话时区固定为 UTC，TIMESTAMPTZ 列的读写不受服务器时区影响
    # pool_pre_ping：数据库容器可能在应用运行中被重启，取连接前先探活，
    # 池里的死连接（如重启后的 AdminShutdown）自动重建，避免头几个请求 500
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
        "connect_args": {"options": "-c timezone=utc"},
        "pool_pre_ping": True,
    }
    db.init_app(app)
    app.register_blueprint(skills_bp)
    app.register_blueprint(knowledge_bp)

    # CORS 只放行前端开发服务器（部署时 nginx 同源反代，无需 CORS）；
    # 非白名单来源不返回 CORS 头，不开凭据、不开通配
    CORS(app, origins=["http://localhost:5173", "http://127.0.0.1:5173"])

    # 启动自检：库必须已由 Alembic 迁移（alembic_version 表存在）
    with app.app_context():
        with db.engine.connect() as conn:
            if not inspect(conn).has_table("alembic_version"):
                raise RuntimeError(
                    "agent 数据库尚未初始化：请先执行 "
                    "alembic -c agent-runtime/agent_runtime/alembic.ini upgrade head"
                )

    @app.before_request
    def _require_token():
        # 预检请求不带 Authorization，交给 flask-cors 应答，不按缺令牌处理
        if request.path == "/health" or request.method == "OPTIONS":
            return None
        header = request.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return jsonify({"error": "unauthorized"}), 401
        try:
            g.user = verify_user(header[len("Bearer ") :].strip(), app.config["HUB_SERVER_URL"])
        except AuthError:
            return jsonify({"error": "unauthorized"}), 401
        except (requests.RequestException, AuthUnavailable):
            # 与 app 级 errorhandler 保持同一响应体：不含令牌、不含 URL 凭据
            return jsonify(
                {"error": "auth_unavailable", "message": "登录服务暂时不可用，请稍后再试"}
            ), 502
        return None

    @app.errorhandler(DeepseekError)
    def _deepseek_failed(e: DeepseekError):
        """DeepSeek 调用失败统一转 502，不向客户端泄漏内部异常细节。"""
        return jsonify(
            {"error": "llm_unavailable", "message": "AI 服务暂时不可用，请稍后再试"}
        ), 502

    @app.errorhandler(ToolProxyError)
    def _proxy_failed(e: ToolProxyError):
        """工具代理连不上Tool Bridge（或Hub Server不可达）统一转 502。"""
        app.logger.warning("工具代理失败: %s", e)
        return jsonify({"error": "mcp_unavailable", "message": str(e)}), 502

    @app.errorhandler(ToolAuthError)
    def _proxy_auth_failed(e: ToolAuthError):
        """Tool Bridge拒绝令牌（HTTP 401），与Hub Server的鉴权失败同形响应。"""
        return jsonify({"error": "unauthorized", "message": str(e)}), 401

    @app.errorhandler(AuthUnavailable)
    def _auth_unavailable(e: AuthUnavailable):
        """Hub Server异常/不可达不是令牌问题：502，前端不应清掉用户令牌。"""
        return jsonify(
            {"error": "auth_unavailable", "message": "登录服务暂时不可用，请稍后再试"}
        ), 502

    @app.errorhandler(SkillError)
    def _skill_failed(e: SkillError):
        """技能操作失败：保留可读中文原因与业务错误码。"""
        return jsonify({"error": e.code, "message": str(e)}), e.status

    @app.errorhandler(KnowledgeError)
    def _knowledge_failed(e: KnowledgeError):
        """知识库操作失败：保留可读中文原因与业务错误码。"""
        return jsonify({"error": e.code, "message": str(e)}), e.status

    @app.errorhandler(413)
    def _payload_too_large(e):
        return jsonify(
            {
                "error": "payload_too_large",
                "message": "上传内容过大",
            }
        ), 413

    @app.get("/health")
    def health():
        return jsonify({"status": "ok"})

    def _owned_session(session_id: str, kind: str) -> dict | None:
        """查属于当前用户的指定种类会话；不存在/非本人/种类不符统一返回 None。

        三种情况返回同一个 404，不区分原因，避免泄漏会话的存在性与归属。
        聊天与简历端点共用（kind 分别传 "chat" / "resume"）。
        """
        row = get_session_row(session_id)
        if row is None or row["user_id"] != g.user["id"] or row["kind"] != kind:
            return None
        return row

    def _messages_payload(session_id: str):
        rows = list_messages(session_id)
        return [
            {
                "role": row["role"],
                "content": row["content"],
                "created_at": row["created_at"].isoformat(),
            }
            for row in rows
        ]

    def _gateway_for(agent, override: dict | None, token: str):
        """按注入情况选择网关：显式网关 > 注入的 fake > 生产 litellm。"""
        if app.config.get("LLM_GATEWAY") is not None:
            return app.config["LLM_GATEWAY"], LLMConfig(
                provider="injected",
                base_url="",
                api_key="",
                model="",
                temperature=agent.temperature,
            )
        if app.config.get("DEEPSEEK_INJECTED"):
            # 用 _call_deepseek 做签名适配：旧 fake 可能不接受 session_override
            return _SessionGateway(_call_deepseek, override), LLMConfig(
                provider="compat",
                base_url="",
                api_key="",
                model="",
                temperature=agent.temperature,
            )
        try:
            backend = fetch_backend_config(app.config["TOOL_BRIDGE_URL"], token)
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

    def _agent_tool_names(agent, token: str) -> list[str]:
        """列出 agent 的工具名；动态来源失败时降级为空列表，不影响元数据接口。"""
        try:
            ctx = ToolContext(
                token=token,
                tool_bridge_url=app.config["TOOL_BRIDGE_URL"],
                user_id=g.user["id"],
                session_id="",
                agent_name=agent.name,
            )
            return [spec.name for spec in resolve_tools(agent.tools, ctx).specs]
        except Exception as e:  # noqa: BLE001 - 元数据接口不应因工具发现失败而 502
            app.logger.warning("列出 agent %s 的工具失败: %s", agent.name, e)
            return []

    def _agent_with_workspace(agent, session_id: str):
        """按双重开关给 agent 追加工作区工具源，并构造本会话 Workspace。"""
        settings = app.config["AGENT_SETTINGS"]
        source = build_workspace_source(settings, agent.workspace_tools)
        if source is None:
            return agent, None
        # 规划类只读：只暴露 glob/grep；执行类可暴露终端与文件编辑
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
        workspace = Workspace(settings.workspace_root, g.user["id"], session_id, settings)
        return agent.model_copy(update={"tools": binding}), workspace

    def _handle_agent(agent_name: str):
        """统一 agent 端点：校验、会话、运行、事件落库、消息视图与建议动作。"""
        agent = get_agent(agent_name)
        if agent is None:
            return jsonify({"error": "not_found", "message": "agent 不存在"}), 404

        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"error": "invalid_request", "message": "请求体必须是 JSON 对象"}), 400
        message = body.get("message")
        if not isinstance(message, str) or not message.strip():
            return jsonify({"error": "invalid_request", "message": "message 必须是非空字符串"}), 400
        session_id = body.get("session_id")
        if session_id is not None and not isinstance(session_id, str):
            return jsonify({"error": "invalid_request", "message": "session_id 必须是字符串"}), 400

        settings = app.config["AGENT_SETTINGS"]
        skill_ids = body.get("skill_ids")
        requested_skills = None
        if skill_ids is not None:
            if not isinstance(skill_ids, list) or not all(
                isinstance(item, str) for item in skill_ids
            ):
                return jsonify(
                    {
                        "error": "invalid_request",
                        "message": "skill_ids 必须是字符串数组",
                    }
                ), 400
            if skill_ids and not agent.skills_enabled:
                return jsonify(
                    {
                        "error": "skills_not_supported",
                        "message": "该 agent 不支持技能",
                    }
                ), 400
            requested_skills = resolve_skill_ids(skill_ids, g.user, settings)

        kb_ids = body.get("kb_ids")
        requested_kbs = None
        if kb_ids is not None:
            if not isinstance(kb_ids, list) or not all(isinstance(item, str) for item in kb_ids):
                return jsonify(
                    {
                        "error": "invalid_request",
                        "message": "kb_ids 必须是字符串数组",
                    }
                ), 400
            if kb_ids and not agent.knowledge_enabled:
                return jsonify(
                    {
                        "error": "knowledge_not_supported",
                        "message": "该 agent 不支持知识库",
                    }
                ), 400
            requested_kbs = resolve_kb_ids(kb_ids, g.user, settings)

        session_row = None
        if session_id is None:
            session_id = create_session(g.user["id"], agent.name)
            if requested_skills is not None:
                set_session_skills(session_id, requested_skills)
            if requested_kbs is not None:
                set_session_kbs(session_id, requested_kbs)
        else:
            session_row = _owned_session(session_id, agent.name)
            if session_row is None:
                return jsonify({"error": "not_found", "message": "会话不存在"}), 404
            if requested_skills is not None:
                set_session_skills(session_id, requested_skills)
            if requested_kbs is not None:
                set_session_kbs(session_id, requested_kbs)
        override = (
            {
                "model": session_row.get("model_override"),
                "reasoning_effort": session_row.get("effort_override"),
            }
            if session_row
            else None
        )

        agent, workspace = _agent_with_workspace(agent, session_id)
        bound_skills = (
            requested_skills
            if requested_skills is not None
            else get_bound_skills(session_id, g.user, settings)
        )
        bound_kbs = (
            requested_kbs
            if requested_kbs is not None
            else get_bound_kbs(session_id, g.user, settings)
        )
        agent = apply_knowledge(agent, bound_kbs, settings)
        agent = apply_skills(agent, bound_skills, settings)
        bound_skill_ids = [skill.id for skill in bound_skills]
        bound_kb_ids = [kb.id for kb in bound_kbs]

        # 历史要先取再追加：build_messages 会把本次消息拼在末尾，
        # 若先写入再取，同一条 user 消息会进上下文两次
        history_rows = list_messages(session_id)
        token = request.headers["Authorization"][len("Bearer ") :]

        run_store = RunStore(db.session)  # type: ignore[arg-type]
        try:
            run_id = run_store.start(session_id, agent.name)
        except SessionBusy:
            return jsonify(
                {
                    "error": "session_busy",
                    "message": "该会话已有运行中的请求，请稍后再试",
                }
            ), 409

        append_message(session_id, "user", message)
        messages = build_agent_messages(
            history_rows, message, agent.system_prompt, agent.history_limit
        )
        event_store = EventStore(db.session)  # type: ignore[arg-type]

        def sink(event):
            event_store.append(event)

        def cancel_check() -> bool:
            return RunStore(db.session).is_cancelled(run_id)  # type: ignore[arg-type]

        try:
            if agent.name == "resume":
                result = resume_agent.run_result(
                    messages,
                    token,
                    app.config["TOOL_BRIDGE_URL"],
                    _call_deepseek,
                    session_override=override,
                    event_sink=sink,
                    run_id=run_id,
                    cancel_check=cancel_check,
                    session_id=session_id,
                    user_id=g.user["id"],
                    # 绑定会话资源时使用已叠加知识库/技能工具的 agent；
                    # 未绑定时保持兼容层 agent，行为与改动前一致。
                    agent=agent if (bound_skill_ids or bound_kb_ids) else None,
                    extra={
                        "skill_ids": bound_skill_ids,
                        "kb_ids": bound_kb_ids,
                    },
                )
            else:
                if agent.name == "chat":
                    # 旧聊天端点必须继续走 _call_deepseek：生产配置路径的
                    # build_client 注入与测试 fake 都挂在这条链路上。
                    gateway = _SessionGateway(_call_deepseek, override)
                    config = LLMConfig(
                        provider="compat",
                        base_url="",
                        api_key="",
                        model="",
                        temperature=agent.temperature,
                    )
                else:
                    gateway, config = _gateway_for(agent, override, token)
                ctx = ToolContext(
                    token=token,
                    tool_bridge_url=app.config["TOOL_BRIDGE_URL"],
                    user_id=g.user["id"],
                    session_id=session_id,
                    agent_name=agent.name,
                    workspace=workspace,
                    extra={
                        "skill_ids": bound_skill_ids,
                        "kb_ids": bound_kb_ids,
                    },
                )
                if agent.name == "planning":
                    result = run_orchestrated(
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
                    result = run_agent_runtime(
                        agent,
                        messages,
                        gateway,
                        config,
                        ctx,
                        event_sink=sink,
                        run_id=run_id,
                        cancel_check=cancel_check,
                    )
            run_store.finish(run_id, result.stop_reason, result.metrics)
        except Exception:
            # 事件已尽量落库；运行记录必须离开 running，避免会话永久 409
            try:
                run_store.finish(run_id, "error")
            except Exception:  # noqa: BLE001 - 保留原始异常
                app.logger.exception("标记运行失败时出错 run_id=%s", run_id)
            raise

        append_message(session_id, "assistant", result.reply)
        payload = {"session_id": session_id, "reply": result.reply}
        if agent.suggest_actions:
            payload["suggested_actions"] = suggest_actions(result.reply, result.executed_tools)
        return jsonify(payload)

    @app.get("/api/agents")
    def agents_list():
        token = request.headers["Authorization"][len("Bearer ") :]
        return jsonify(
            [
                {
                    "name": agent.name,
                    "title": agent.title,
                    "description": agent.description,
                    "tools": _agent_tool_names(agent, token),
                    "capabilities": {
                        "skills": agent.skills_enabled,
                        "knowledge": agent.knowledge_enabled,
                    },
                }
                for agent in list_agents()
            ]
        )

    @app.post("/api/agents/<agent_name>/chat")
    def agent_chat(agent_name: str):
        return _handle_agent(agent_name)

    @app.post("/api/chat")
    def chat():
        return _handle_agent("chat")

    def _session_model_config(session_id: str, kind: str):
        """GET/PATCH /api/<kind>/chat/<sid>/model-config 的公共实现。"""
        session_row = _owned_session(session_id, kind)
        if session_row is None:
            return jsonify({"error": "not_found", "message": "会话不存在"}), 404
        if request.method == "GET":
            return jsonify(
                {
                    "session_id": session_id,
                    "model_override": session_row.get("model_override"),
                    "reasoning_effort_override": session_row.get("effort_override"),
                }
            )
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return jsonify({"error": "invalid_request", "message": "请求体必须是 JSON 对象"}), 400
        model = body.get("model")
        effort = body.get("reasoning_effort")
        if model is not None and (not isinstance(model, str) or not model.strip()):
            return jsonify(
                {"error": "invalid_request", "message": "model 必须是非空字符串或 null"}
            ), 400
        if (
            effort is not None
            and effort != ""
            and (not isinstance(effort, str) or effort not in ("low", "high", "max"))
        ):
            return jsonify(
                {
                    "error": "invalid_request",
                    "message": "reasoning_effort 只能是 low/high/max 或 null",
                }
            ), 400
        row = db.session.get(ChatSession, session_id)
        if row is None:
            # _owned_session 与 get 之间被删：与"不存在"同形，避免 500
            return jsonify({"error": "not_found", "message": "会话不存在"}), 404
        row.model_override = model if isinstance(model, str) and model.strip() else None
        row.effort_override = effort if isinstance(effort, str) and effort.strip() else None
        db.session.commit()
        return jsonify(
            {
                "session_id": session_id,
                "model_override": row.model_override,
                "reasoning_effort_override": row.effort_override,
            }
        )

    @app.get("/api/chat/<session_id>/model-config")
    def chat_model_config_get(session_id: str):
        return _session_model_config(session_id, "chat")

    @app.patch("/api/chat/<session_id>/model-config")
    def chat_model_config_patch(session_id: str):
        return _session_model_config(session_id, "chat")

    @app.get("/api/resume/chat/<session_id>/model-config")
    def resume_model_config_get(session_id: str):
        return _session_model_config(session_id, "resume")

    @app.patch("/api/resume/chat/<session_id>/model-config")
    def resume_model_config_patch(session_id: str):
        return _session_model_config(session_id, "resume")

    def _resources_payload(session_id: str) -> dict:
        settings = app.config["AGENT_SETTINGS"]
        skills = get_bound_skills(session_id, g.user, settings)
        kbs = get_bound_kbs(session_id, g.user, settings)
        return {
            "skill_ids": [skill.id for skill in skills],
            "skills": [skill_payload(skill, g.user) for skill in skills],
            "kb_ids": [kb.id for kb in kbs],
            "knowledge_bases": [kb_payload(kb, g.user) for kb in kbs],
        }

    @app.get("/api/agents/<agent_name>/chat/<session_id>/resources")
    def agent_resources_get(agent_name: str, session_id: str):
        agent = get_agent(agent_name)
        if agent is None:
            return jsonify({"error": "not_found", "message": "agent 不存在"}), 404
        if not (agent.skills_enabled or agent.knowledge_enabled):
            return jsonify(
                {
                    "error": "resources_not_supported",
                    "message": "该 agent 不支持技能或知识库",
                }
            ), 400
        if _owned_session(session_id, agent.name) is None:
            return jsonify({"error": "not_found", "message": "会话不存在"}), 404
        return jsonify(_resources_payload(session_id))

    @app.patch("/api/agents/<agent_name>/chat/<session_id>/resources")
    def agent_resources_patch(agent_name: str, session_id: str):
        agent = get_agent(agent_name)
        if agent is None:
            return jsonify({"error": "not_found", "message": "agent 不存在"}), 404
        if not (agent.skills_enabled or agent.knowledge_enabled):
            return jsonify(
                {
                    "error": "resources_not_supported",
                    "message": "该 agent 不支持技能或知识库",
                }
            ), 400
        if _owned_session(session_id, agent.name) is None:
            return jsonify({"error": "not_found", "message": "会话不存在"}), 404
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(
                {
                    "error": "invalid_request",
                    "message": "请求体必须是 JSON 对象",
                }
            ), 400
        skill_ids = body.get("skill_ids")
        kb_ids = body.get("kb_ids")
        if skill_ids is None and kb_ids is None:
            return jsonify(
                {
                    "error": "invalid_request",
                    "message": "至少提供 skill_ids 或 kb_ids",
                }
            ), 400
        settings = app.config["AGENT_SETTINGS"]
        if skill_ids is not None:
            if not isinstance(skill_ids, list):
                return jsonify(
                    {
                        "error": "invalid_request",
                        "message": "skill_ids 必须是数组",
                    }
                ), 400
            if skill_ids and not agent.skills_enabled:
                return jsonify(
                    {
                        "error": "skills_not_supported",
                        "message": "该 agent 不支持技能",
                    }
                ), 400
            set_session_skills(session_id, resolve_skill_ids(skill_ids, g.user, settings))
        if kb_ids is not None:
            if not isinstance(kb_ids, list):
                return jsonify(
                    {
                        "error": "invalid_request",
                        "message": "kb_ids 必须是数组",
                    }
                ), 400
            if kb_ids and not agent.knowledge_enabled:
                return jsonify(
                    {
                        "error": "knowledge_not_supported",
                        "message": "该 agent 不支持知识库",
                    }
                ), 400
            set_session_kbs(session_id, resolve_kb_ids(kb_ids, g.user, settings))
        return jsonify(_resources_payload(session_id))

    @app.get("/api/agents/<agent_name>/chat/<session_id>/model-config")
    def agent_model_config_get(agent_name: str, session_id: str):
        agent = get_agent(agent_name)
        if agent is None:
            return jsonify({"error": "not_found", "message": "agent 不存在"}), 404
        return _session_model_config(session_id, agent.name)

    @app.patch("/api/agents/<agent_name>/chat/<session_id>/model-config")
    def agent_model_config_patch(agent_name: str, session_id: str):
        agent = get_agent(agent_name)
        if agent is None:
            return jsonify({"error": "not_found", "message": "agent 不存在"}), 404
        return _session_model_config(session_id, agent.name)

    @app.get("/api/chat/<session_id>/messages")
    def chat_messages(session_id: str):
        if _owned_session(session_id, "chat") is None:
            return jsonify({"error": "not_found", "message": "会话不存在"}), 404
        return jsonify(_messages_payload(session_id))

    @app.get("/api/agents/<agent_name>/chat/<session_id>/messages")
    def agent_messages(agent_name: str, session_id: str):
        agent = get_agent(agent_name)
        if agent is None or _owned_session(session_id, agent.name) is None:
            return jsonify({"error": "not_found", "message": "会话不存在"}), 404
        return jsonify(_messages_payload(session_id))

    @app.post("/api/agents/<agent_name>/chat/<session_id>/cancel")
    def agent_cancel(agent_name: str, session_id: str):
        agent = get_agent(agent_name)
        if agent is None or _owned_session(session_id, agent.name) is None:
            return jsonify({"error": "not_found", "message": "会话不存在"}), 404
        cancelled = RunStore(db.session).request_cancel(session_id)  # type: ignore[arg-type]
        return jsonify({"session_id": session_id, "cancelled": cancelled})

    @app.get("/api/agents/<agent_name>/chat/<session_id>/events")
    def agent_events(agent_name: str, session_id: str):
        agent = get_agent(agent_name)
        if agent is None or _owned_session(session_id, agent.name) is None:
            return jsonify({"error": "not_found", "message": "会话不存在"}), 404
        try:
            after_id = int(request.args.get("after_id", 0))
            limit = int(request.args.get("limit", 100))
        except ValueError:
            return jsonify(
                {"error": "invalid_request", "message": "after_id/limit 必须是整数"}
            ), 400
        if after_id < 0 or not 1 <= limit <= 500:
            return jsonify(
                {"error": "invalid_request", "message": "after_id >= 0 且 limit 在 1..500"}
            ), 400
        events = EventStore(db.session).list(session_id, after_id, limit)  # type: ignore[arg-type]
        return jsonify([event.model_dump(mode="json") for event in events])

    @app.get("/api/agents/<agent_name>/chat/<session_id>/usage")
    def agent_usage(agent_name: str, session_id: str):
        agent = get_agent(agent_name)
        if agent is None or _owned_session(session_id, agent.name) is None:
            return jsonify({"error": "not_found", "message": "会话不存在"}), 404
        return jsonify({"session_id": session_id, **RunStore(db.session).usage(session_id)})  # type: ignore[arg-type]

    # —— 简历转发端点：转发到Tool Bridge的简历工具，身份由请求头令牌经链路传递 ——

    def _forward(tool_name: str, arguments: dict):
        """调Tool Bridge的工具并包成 {"success", "data"|"error"}。

        业务失败（success:false）不抛异常，200 + {"success": false, "error": 文本}，
        错误文本是Hub Server的原话（区分"不存在"与其他错误）；连接类失败由
        call_mcp_tool 抛 ToolProxyError / ToolAuthError，经 app 级 errorhandler
        统一转 502 / 401。
        """
        ok, payload = mcp_tools.call_mcp_tool(
            tool_name,
            arguments,
            request.headers["Authorization"][len("Bearer ") :],
            app.config["TOOL_BRIDGE_URL"],
        )
        if ok:
            return jsonify({"success": True, "data": payload})
        return jsonify({"success": False, "error": payload})

    @app.get("/api/resume/chat/<session_id>/messages")
    def resume_chat_messages(session_id: str):
        if _owned_session(session_id, "resume") is None:
            return jsonify({"error": "not_found", "message": "会话不存在"}), 404
        return jsonify(_messages_payload(session_id))

    @app.post("/api/resume/chat")
    def resume_chat():
        """简历 agent：兼容旧端点，内部走统一运行时（含事件落库）。"""
        return _handle_agent("resume")

    @app.get("/api/resume/list")
    def resume_list():
        raw = request.args.get("limit")
        arguments = {}
        if raw is not None:
            try:
                limit = int(raw)
            except ValueError:
                return jsonify({"error": "invalid_request", "message": "limit 必须是正整数"}), 400
            if limit <= 0:
                return jsonify({"error": "invalid_request", "message": "limit 必须是正整数"}), 400
            arguments["limit"] = limit
        return _forward("list_resumes", arguments)

    @app.get("/api/resume/<int:resume_id>")
    def resume_get(resume_id: int):
        return _forward("get_resume", {"resume_id": resume_id})

    @app.delete("/api/resume/<int:resume_id>")
    def resume_delete(resume_id: int):
        return _forward("delete_resume", {"resume_id": resume_id})

    return app
