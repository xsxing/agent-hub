"""框架环境配置：集中读取并校验环境变量。

约定：非法值 fail fast（抛 ConfigError），避免带病启动；布尔值接受
true/false/1/0/yes/no/on/off（大小写不敏感）。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from agent_runtime.assets.signing import derive_signing_key
from agent_runtime.output_safety import REDACTION_CATEGORIES


class ConfigError(ValueError):
    """环境变量配置非法。"""


def _env_str(name: str, default: str) -> str:
    value = os.environ.get(name)
    return value if value is not None and value.strip() else default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{name} 必须是布尔值（true/false/1/0），收到 {raw!r}")


def _env_int(name: str, default: int, *, minimum: int = 1, maximum: int | None = None) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} 必须是整数，收到 {raw!r}") from None
    if value < minimum:
        raise ConfigError(f"{name} 必须 >= {minimum}，收到 {value}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{name} 必须 <= {maximum}，收到 {value}")
    return value


def _env_list(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return tuple(part.strip().lower() for part in raw.split(",") if part.strip())


def _env_names(name: str, default: tuple[str, ...], *, alias: str | None = None) -> tuple[str, ...]:
    """逗号分隔名称列表（保留大小写，用于工具名 allow/deny）。"""
    raw = os.environ.get(name)
    if (raw is None or not raw.strip()) and alias:
        raw = os.environ.get(alias)
    if raw is None or not raw.strip():
        return default
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _env_tuple(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """逗号分隔列表，保留大小写（用于禁用词等）。"""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _env_json_object(name: str) -> dict[str, str]:
    """解析 JSON 对象环境变量（值必须是字符串），空值返回空 dict。"""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return {}
    try:
        parsed: Any = json.loads(raw)
    except ValueError:
        raise ConfigError(f"{name} 必须是 JSON 对象") from None
    if not isinstance(parsed, dict):
        raise ConfigError(f"{name} 必须是 JSON 对象")
    result: dict[str, str] = {}
    for key, value in parsed.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ConfigError(f"{name} 的键和值都必须是字符串")
        result[key] = value
    return result


def _env_patterns(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """换行分隔的正则列表；同时接受字面量 ``\n`` 作为分隔符。"""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    normalized = raw.replace("\\n", "\n")
    return tuple(part.strip() for part in normalized.splitlines() if part.strip())


def _env_float(
    name: str, default: float, *, minimum: float = 0.0, maximum: float | None = None
) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(f"{name} 必须是数字，收到 {raw!r}") from None
    if value < minimum:
        raise ConfigError(f"{name} 必须 >= {minimum}，收到 {value}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{name} 必须 <= {maximum}，收到 {value}")
    return value


@dataclass(frozen=True)
class Settings:
    """框架运行配置；所有长度单位为字节，时间单位为秒。"""

    workspace_root: str = "/tmp/agent-hub-workspaces"
    workspace_tools_enabled: bool = False
    # 工作区工具的执行后端：启用工作区工具时必须配置 sandbox URL，禁止
    # 静默回退到进程内执行。token 只经请求头传给 sandbox，不进入日志。
    workspace_sandbox_url: str = ""
    workspace_sandbox_token: str = ""
    # HTTP 客户端超时下限；实际超时取 max(本值, terminal_timeout + 余量)，
    # 保证服务端终端超时先于客户端超时发生，能拿到完整的 timeout 结果。
    workspace_sandbox_timeout: int = 30
    retention_days: int = 30

    max_file_bytes: int = 1024 * 1024
    max_workspace_bytes: int = 20 * 1024 * 1024
    max_workspace_files: int = 1000

    # 聊天文件引用：引用数量、单文件与总大小上限（字节）
    file_ref_max_files: int = 5
    file_ref_max_bytes: int = 65536
    file_ref_total_bytes: int = 131072

    # 会话引用：引用会话数、单会话消息条数、单会话/总字符预算
    session_ref_max_sessions: int = 3
    session_ref_max_messages: int = 12
    session_ref_max_chars: int = 4000
    session_ref_total_chars: int = 8000

    # 可信图片来源：签名密钥、URL 有效期与单图/附件总量限制
    asset_signing_key: str = ""
    asset_url_ttl: int = 600
    image_max_bytes: int = 5 * 1024 * 1024
    asset_max_count: int = 50
    asset_max_bytes: int = 50 * 1024 * 1024
    # 单条聊天消息最多携带的图片附件数；图片内容来自可信资产表，不暴露本地路径。
    chat_image_max_count: int = 4

    terminal_timeout: int = 30
    terminal_output_limit: int = 64 * 1024

    # 工具层成熟度：结果缓存 TTL/容量、超时、传输重试、版本/幂等与 OpenAPI。
    tool_cache_ttl: int = 60
    tool_cache_max_entries: int = 256
    tool_timeout_seconds: float = 60.0
    tool_max_attempts: int = 3
    tool_backoff_base_seconds: float = 0.2
    tool_backoff_max_seconds: float = 2.0
    # 可选静态 MCP 附加请求头（按请求转发到 Tool Bridge；不得覆盖用户 JWT）。
    mcp_extra_headers: dict[str, str] = field(default_factory=dict)
    # OpenAPI 3 工具自动注册：内联 JSON 或 URL 二选一。
    openapi_tools_json: str = ""
    openapi_tools_url: str = ""
    openapi_base_url: str = ""
    openapi_auth_header: str = "Authorization"
    openapi_auth_token: str = ""
    openapi_headers: dict[str, str] = field(default_factory=dict)
    openapi_timeout_seconds: float = 30.0
    openapi_allow: tuple[str, ...] = ()
    openapi_deny: tuple[str, ...] = ()
    max_delegate_depth: int = 2
    max_total_llm_calls: int = 32
    max_handoffs: int = 3

    # 技能：会话最多绑定数、内联正文预算、单个技能与整包上限
    max_session_skills: int = 10
    skill_inline_bytes: int = 16384
    skill_body_bytes: int = 65536
    skill_max_package_bytes: int = 5 * 1024 * 1024
    skill_max_file_bytes: int = 1024 * 1024
    skill_max_files: int = 50
    skill_max_uncompressed_bytes: int = 10 * 1024 * 1024

    # 知识库：会话绑定数、文档/切块上限、检索参数
    max_session_kbs: int = 5
    kb_max_document_bytes: int = 20 * 1024 * 1024
    kb_max_chunks: int = 5000
    kb_pdf_max_pages: int = 500
    kb_sheet_max_rows: int = 2000
    kb_sheet_max_cols: int = 50
    kb_max_sheets: int = 50
    kb_docx_max_blocks: int = 20000
    kb_chunk_chars: int = 800
    kb_chunk_overlap: int = 120
    kb_search_top_k: int = 5
    kb_search_min_score: float = 0.2

    # 混合检索：向量腿 + 全文腿的候选数与 RRF、候选配额与穷举重排阈值
    kb_hybrid_enabled: bool = True
    kb_hybrid_candidates: int = 20
    kb_rrf_k: int = 60
    kb_query_top_tokens: int = 32
    kb_max_chunks_per_document: int = 3
    kb_max_chunks_per_heading: int = 2
    kb_exhaustive_rerank_max_chunks: int = 0

    # 可选重排服务：tei / infinity；base_url 为空表示不重排
    rerank_provider: str = "tei"
    rerank_base_url: str = ""
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    rerank_timeout: int = 15
    rerank_min_score: float = 0.0

    # 异步入库任务
    kb_batch_max_files: int = 10
    kb_batch_max_bytes: int = 20 * 1024 * 1024
    kb_worker_poll_seconds: int = 2
    kb_job_stale_seconds: int = 1800

    # 会话标题：首轮成功后用当前模型生成短标题；失败/关闭时回退首条消息
    session_title_enabled: bool = True
    session_title_max_chars: int = 30
    session_title_timeout: int = 10

    # 话题推荐：普通对话完成后用当前模型生成相关追问；失败/关闭不影响回复
    topic_suggestions_enabled: bool = True
    topic_suggestions_timeout: int = 5
    topic_suggestions_max: int = 3

    # 异步与主动执行：内置调度 worker（定时任务 / Webhook 投递 / 批量运行）
    scheduler_enabled: bool = True
    scheduler_poll_seconds: float = 30.0
    batch_max_items: int = 20
    webhook_rate_limit_per_minute: int = 60

    # 可选 embedding 服务；为空时知识库接口返回 503，平台启动不受影响
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = "bge-m3"
    embedding_dim: int = 1024
    embedding_timeout: int = 180
    embedding_batch_size: int = 32

    # 联网搜索：provider 与对话模型解耦。DeepSeek 模型默认 DeepSeek Search/Fetch；
    # 其他模型在配置 Tavily 后使用 Tavily Search/Extract。
    web_search_enabled: bool = True
    web_search_provider: str = "auto"
    web_search_deepseek_api_key: str = ""
    web_search_deepseek_base_url: str = "https://api.deepseek.com"
    web_search_tavily_api_key: str = ""
    web_search_tavily_base_url: str = "https://api.tavily.com"
    web_search_timeout: int = 15
    web_search_count: int = 5
    web_search_max_count: int = 10
    web_fetch_max_chars: int = 12000

    # 提示词注入防护：总开关控制安全策略与审批底线；数据块封装始终开启。
    prompt_security_enabled: bool = True
    prompt_security_approval_floor: bool = True
    approval_detail_max_chars: int = 8192

    # 模型调用可靠性：超时、重试退避与同供应商备用模型 fallback。
    llm_timeout_seconds: float = 60.0
    llm_max_attempts: int = 3
    llm_backoff_base_seconds: float = 0.5
    llm_backoff_max_seconds: float = 8.0
    llm_fallback_enabled: bool = True
    # 租户用量配额：关闭后仍记录 llm_usage，但不拦截运行。
    quota_enforcement_enabled: bool = True

    # 可观测性：OTLP/HTTP tracing 默认关闭；metrics 端点默认开启（内部端口）。
    otel_enabled: bool = False
    otel_service_name: str = "agent-runtime"
    otel_exporter_otlp_endpoint: str = ""
    metrics_enabled: bool = True

    # 工具 sink 策略：执行前的确定性 allow/require_approval/block。
    sink_policy_enabled: bool = True
    sink_policy_allowed_domains: tuple[str, ...] = ()
    sink_policy_denied_domains: tuple[str, ...] = ()
    sink_policy_search_max_query_chars: int = 2048

    # 输出安全：审核（禁用词/模式/密钥/长度/可选外部端点）与 PII/密钥脱敏。
    output_safety_enabled: bool = True
    output_moderation_enabled: bool = True
    output_moderation_action: str = "block"
    output_blocklist_terms: tuple[str, ...] = ()
    output_blocklist_patterns: tuple[str, ...] = ()
    output_max_chars: int = 0
    output_moderation_endpoint: str = ""
    output_moderation_api_key: str = ""
    output_moderation_timeout: float = 5.0
    output_moderation_failure_mode: str = "open"
    output_redaction_enabled: bool = True
    output_redaction_categories: tuple[str, ...] = REDACTION_CATEGORIES
    output_redact_tool_observations: bool = False

    # 引用强制校验：知识库/搜索工具返回来源后校验最终回答是否引用。
    citation_mode: str = "warn"
    citation_require_for_tools: bool = True
    citation_retries: int = 1

    @classmethod
    def from_env(cls) -> Settings:
        asset_signing_key = _env_str("AGENT_ASSET_SIGNING_KEY", cls.asset_signing_key)
        if not asset_signing_key:
            asset_signing_key = derive_signing_key(os.environ.get("JWT_SECRET", ""))

        web_search_provider = (
            _env_str("AGENT_WEB_SEARCH_PROVIDER", cls.web_search_provider).strip().lower()
        )
        if web_search_provider not in ("auto", "deepseek", "tavily"):
            raise ConfigError(
                "AGENT_WEB_SEARCH_PROVIDER 只能是 auto/deepseek/tavily，"
                f"收到 {web_search_provider!r}"
            )

        rerank_provider = _env_str("AGENT_RERANK_PROVIDER", cls.rerank_provider).strip().lower()
        if rerank_provider not in ("tei", "infinity"):
            raise ConfigError(
                f"AGENT_RERANK_PROVIDER 只能是 tei/infinity，收到 {rerank_provider!r}"
            )
        web_search_count = _env_int(
            "AGENT_WEB_SEARCH_COUNT",
            cls.web_search_count,
            minimum=1,
            maximum=10,
        )
        web_search_max_count = _env_int(
            "AGENT_WEB_SEARCH_MAX_COUNT",
            cls.web_search_max_count,
            minimum=1,
            maximum=10,
        )
        if web_search_count > web_search_max_count:
            raise ConfigError("AGENT_WEB_SEARCH_COUNT 不能大于 AGENT_WEB_SEARCH_MAX_COUNT")
        # Tavily 的 Key 允许使用通用变量名；显式 AGENT_ 前缀优先。
        tavily_api_key = _env_str(
            "AGENT_WEB_SEARCH_TAVILY_API_KEY",
            _env_str("TAVILY_API_KEY", cls.web_search_tavily_api_key),
        )

        otel_enabled = _env_bool("AGENT_OTEL_ENABLED", cls.otel_enabled)
        otel_service_name = _env_str("AGENT_OTEL_SERVICE_NAME", cls.otel_service_name).strip()
        if not otel_service_name:
            raise ConfigError("AGENT_OTEL_SERVICE_NAME 不能为空")
        otel_exporter_otlp_endpoint = _env_str(
            "AGENT_OTEL_EXPORTER_OTLP_ENDPOINT", cls.otel_exporter_otlp_endpoint
        ).strip()
        if otel_exporter_otlp_endpoint:
            parsed_endpoint = urlsplit(otel_exporter_otlp_endpoint)
            if parsed_endpoint.scheme not in ("http", "https") or not parsed_endpoint.netloc:
                raise ConfigError(
                    "AGENT_OTEL_EXPORTER_OTLP_ENDPOINT 必须是 http(s) URL，"
                    f"收到 {otel_exporter_otlp_endpoint!r}"
                )
        metrics_enabled = _env_bool("AGENT_METRICS_ENABLED", cls.metrics_enabled)

        openapi_tools_json = _env_str("AGENT_OPENAPI_TOOLS_JSON", cls.openapi_tools_json).strip()
        if openapi_tools_json:
            try:
                parsed_openapi = json.loads(openapi_tools_json)
            except ValueError:
                raise ConfigError("AGENT_OPENAPI_TOOLS_JSON 必须是合法 JSON 对象") from None
            if not isinstance(parsed_openapi, dict):
                raise ConfigError("AGENT_OPENAPI_TOOLS_JSON 必须是 JSON 对象")
        openapi_auth_token = _env_str("AGENT_OPENAPI_AUTH_TOKEN", cls.openapi_auth_token)
        if not openapi_auth_token:
            # 允许使用通用变量名；显式 AGENT_ 前缀优先。
            openapi_auth_token = _env_str("OPENAPI_AUTH_TOKEN", cls.openapi_auth_token)
        output_moderation_action = (
            _env_str("AGENT_OUTPUT_MODERATION_ACTION", cls.output_moderation_action).strip().lower()
        )
        if output_moderation_action not in ("block", "redact", "warn"):
            raise ConfigError(
                "AGENT_OUTPUT_MODERATION_ACTION 只能是 block/redact/warn，"
                f"收到 {output_moderation_action!r}"
            )
        output_moderation_failure_mode = (
            _env_str(
                "AGENT_OUTPUT_MODERATION_FAILURE_MODE",
                cls.output_moderation_failure_mode,
            )
            .strip()
            .lower()
        )
        if output_moderation_failure_mode not in ("open", "closed"):
            raise ConfigError(
                "AGENT_OUTPUT_MODERATION_FAILURE_MODE 只能是 open/closed，"
                f"收到 {output_moderation_failure_mode!r}"
            )
        output_moderation_endpoint = _env_str(
            "AGENT_OUTPUT_MODERATION_ENDPOINT", cls.output_moderation_endpoint
        ).strip()
        if output_moderation_endpoint:
            parsed = urlsplit(output_moderation_endpoint)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ConfigError(
                    "AGENT_OUTPUT_MODERATION_ENDPOINT 必须是 http(s) URL，"
                    f"收到 {output_moderation_endpoint!r}"
                )
        output_blocklist_patterns = _env_patterns(
            "AGENT_OUTPUT_BLOCKLIST_PATTERNS", cls.output_blocklist_patterns
        )
        for pattern in output_blocklist_patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ConfigError(
                    f"AGENT_OUTPUT_BLOCKLIST_PATTERNS 包含非法正则: {pattern!r} ({exc})"
                ) from None
        output_max_chars = _env_int("AGENT_OUTPUT_MAX_CHARS", cls.output_max_chars, minimum=0)
        output_moderation_timeout = _env_float(
            "AGENT_OUTPUT_MODERATION_TIMEOUT",
            cls.output_moderation_timeout,
            minimum=0.1,
        )
        redaction_categories = _env_list(
            "AGENT_OUTPUT_REDACTION_CATEGORIES", cls.output_redaction_categories
        )
        if redaction_categories == ("none",):
            redaction_categories = ()
        invalid_categories = [
            category for category in redaction_categories if category not in REDACTION_CATEGORIES
        ]
        if invalid_categories:
            raise ConfigError(
                "AGENT_OUTPUT_REDACTION_CATEGORIES 包含未知类别: "
                f"{', '.join(invalid_categories)}；可选 {', '.join(REDACTION_CATEGORIES)} 或 none"
            )
        citation_mode = _env_str("AGENT_CITATIONS_MODE", cls.citation_mode).strip().lower()
        if citation_mode not in ("off", "warn", "strict"):
            raise ConfigError(
                f"AGENT_CITATIONS_MODE 只能是 off/warn/strict，收到 {citation_mode!r}"
            )
        citation_retries = _env_int(
            "AGENT_CITATIONS_RETRIES", cls.citation_retries, minimum=0, maximum=3
        )

        return cls(
            workspace_root=_env_str("AGENT_WORKSPACE_ROOT", cls.workspace_root),
            workspace_tools_enabled=_env_bool(
                "AGENT_WORKSPACE_TOOLS_ENABLED", cls.workspace_tools_enabled
            ),
            workspace_sandbox_url=_env_str(
                "AGENT_WORKSPACE_SANDBOX_URL", cls.workspace_sandbox_url
            ),
            workspace_sandbox_token=_env_str(
                "AGENT_WORKSPACE_SANDBOX_TOKEN", cls.workspace_sandbox_token
            ),
            workspace_sandbox_timeout=_env_int(
                "AGENT_WORKSPACE_SANDBOX_TIMEOUT", cls.workspace_sandbox_timeout
            ),
            retention_days=_env_int("AGENT_RETENTION_DAYS", cls.retention_days),
            max_file_bytes=_env_int("AGENT_MAX_FILE_BYTES", cls.max_file_bytes, minimum=1),
            max_workspace_bytes=_env_int(
                "AGENT_MAX_WORKSPACE_BYTES", cls.max_workspace_bytes, minimum=1
            ),
            max_workspace_files=_env_int(
                "AGENT_MAX_WORKSPACE_FILES", cls.max_workspace_files, minimum=1
            ),
            file_ref_max_files=_env_int(
                "AGENT_FILE_REF_MAX_FILES", cls.file_ref_max_files, minimum=1
            ),
            file_ref_max_bytes=_env_int(
                "AGENT_FILE_REF_MAX_BYTES", cls.file_ref_max_bytes, minimum=1
            ),
            file_ref_total_bytes=_env_int(
                "AGENT_FILE_REF_TOTAL_BYTES", cls.file_ref_total_bytes, minimum=1
            ),
            session_ref_max_sessions=_env_int(
                "AGENT_SESSION_REF_MAX_SESSIONS", cls.session_ref_max_sessions, minimum=1
            ),
            session_ref_max_messages=_env_int(
                "AGENT_SESSION_REF_MAX_MESSAGES", cls.session_ref_max_messages, minimum=1
            ),
            session_ref_max_chars=_env_int(
                "AGENT_SESSION_REF_MAX_CHARS", cls.session_ref_max_chars, minimum=1
            ),
            session_ref_total_chars=_env_int(
                "AGENT_SESSION_REF_TOTAL_CHARS", cls.session_ref_total_chars, minimum=1
            ),
            asset_signing_key=asset_signing_key,
            asset_url_ttl=_env_int(
                "AGENT_ASSET_URL_TTL", cls.asset_url_ttl, minimum=1, maximum=3600
            ),
            image_max_bytes=_env_int("AGENT_IMAGE_MAX_BYTES", cls.image_max_bytes, minimum=1),
            asset_max_count=_env_int("AGENT_ASSET_MAX_COUNT", cls.asset_max_count, minimum=1),
            asset_max_bytes=_env_int("AGENT_ASSET_MAX_BYTES", cls.asset_max_bytes, minimum=1),
            chat_image_max_count=_env_int(
                "AGENT_CHAT_IMAGE_MAX_COUNT", cls.chat_image_max_count, minimum=1, maximum=10
            ),
            terminal_timeout=_env_int("AGENT_TERMINAL_TIMEOUT", cls.terminal_timeout),
            terminal_output_limit=_env_int(
                "AGENT_TERMINAL_OUTPUT_LIMIT", cls.terminal_output_limit
            ),
            tool_cache_ttl=_env_int("AGENT_TOOL_CACHE_TTL", cls.tool_cache_ttl),
            tool_cache_max_entries=_env_int(
                "AGENT_TOOL_CACHE_MAX_ENTRIES",
                cls.tool_cache_max_entries,
                minimum=1,
                maximum=4096,
            ),
            tool_timeout_seconds=_env_float(
                "AGENT_TOOL_TIMEOUT_SECONDS",
                cls.tool_timeout_seconds,
                minimum=0.0,
            ),
            tool_max_attempts=_env_int(
                "AGENT_TOOL_MAX_ATTEMPTS",
                cls.tool_max_attempts,
                minimum=1,
                maximum=10,
            ),
            tool_backoff_base_seconds=_env_float(
                "AGENT_TOOL_BACKOFF_BASE_SECONDS",
                cls.tool_backoff_base_seconds,
                minimum=0.0,
            ),
            tool_backoff_max_seconds=_env_float(
                "AGENT_TOOL_BACKOFF_MAX_SECONDS",
                cls.tool_backoff_max_seconds,
                minimum=0.0,
            ),
            mcp_extra_headers=_env_json_object("AGENT_MCP_EXTRA_HEADERS_JSON")
            or _env_json_object("AGENT_MCP_EXTRA_HEADERS"),
            openapi_tools_json=openapi_tools_json,
            openapi_tools_url=_env_str("AGENT_OPENAPI_TOOLS_URL", cls.openapi_tools_url).strip(),
            openapi_base_url=_env_str("AGENT_OPENAPI_BASE_URL", cls.openapi_base_url).strip(),
            openapi_auth_header=_env_str("AGENT_OPENAPI_AUTH_HEADER", cls.openapi_auth_header),
            openapi_auth_token=openapi_auth_token,
            openapi_headers=_env_json_object("AGENT_OPENAPI_HEADERS_JSON"),
            openapi_timeout_seconds=_env_float(
                "AGENT_OPENAPI_TIMEOUT_SECONDS",
                cls.openapi_timeout_seconds,
                minimum=0.0,
            ),
            openapi_allow=_env_names(
                "AGENT_OPENAPI_ALLOW",
                cls.openapi_allow,
                alias="AGENT_OPENAPI_TOOLS_ALLOW",
            ),
            openapi_deny=_env_names(
                "AGENT_OPENAPI_DENY",
                cls.openapi_deny,
                alias="AGENT_OPENAPI_TOOLS_DENY",
            ),
            max_delegate_depth=_env_int("AGENT_MAX_DELEGATE_DEPTH", cls.max_delegate_depth),
            max_total_llm_calls=_env_int("AGENT_MAX_TOTAL_LLM_CALLS", cls.max_total_llm_calls),
            max_handoffs=_env_int("AGENT_MAX_HANDOFFS", cls.max_handoffs),
            max_session_skills=_env_int("AGENT_MAX_SESSION_SKILLS", cls.max_session_skills),
            skill_inline_bytes=_env_int(
                "AGENT_SKILL_INLINE_BYTES", cls.skill_inline_bytes, minimum=0
            ),
            skill_body_bytes=_env_int("AGENT_SKILL_BODY_BYTES", cls.skill_body_bytes),
            skill_max_package_bytes=_env_int(
                "AGENT_SKILL_MAX_PACKAGE_BYTES", cls.skill_max_package_bytes
            ),
            skill_max_file_bytes=_env_int("AGENT_SKILL_MAX_FILE_BYTES", cls.skill_max_file_bytes),
            skill_max_files=_env_int("AGENT_SKILL_MAX_FILES", cls.skill_max_files),
            skill_max_uncompressed_bytes=_env_int(
                "AGENT_SKILL_MAX_UNCOMPRESSED_BYTES",
                cls.skill_max_uncompressed_bytes,
            ),
            max_session_kbs=_env_int("AGENT_MAX_SESSION_KBS", cls.max_session_kbs),
            kb_max_document_bytes=_env_int(
                "AGENT_KB_MAX_DOCUMENT_BYTES", cls.kb_max_document_bytes
            ),
            kb_max_chunks=_env_int("AGENT_KB_MAX_CHUNKS", cls.kb_max_chunks),
            kb_pdf_max_pages=_env_int("AGENT_KB_PDF_MAX_PAGES", cls.kb_pdf_max_pages),
            kb_sheet_max_rows=_env_int("AGENT_KB_SHEET_MAX_ROWS", cls.kb_sheet_max_rows),
            kb_sheet_max_cols=_env_int("AGENT_KB_SHEET_MAX_COLS", cls.kb_sheet_max_cols),
            kb_max_sheets=_env_int("AGENT_KB_MAX_SHEETS", cls.kb_max_sheets),
            kb_docx_max_blocks=_env_int("AGENT_KB_DOCX_MAX_BLOCKS", cls.kb_docx_max_blocks),
            kb_chunk_chars=_env_int("AGENT_KB_CHUNK_CHARS", cls.kb_chunk_chars),
            kb_chunk_overlap=_env_int("AGENT_KB_CHUNK_OVERLAP", cls.kb_chunk_overlap, minimum=0),
            kb_search_top_k=_env_int("AGENT_KB_SEARCH_TOP_K", cls.kb_search_top_k),
            kb_search_min_score=_env_float("AGENT_KB_SEARCH_MIN_SCORE", cls.kb_search_min_score),
            kb_hybrid_enabled=_env_bool("AGENT_KB_HYBRID_ENABLED", cls.kb_hybrid_enabled),
            kb_hybrid_candidates=_env_int(
                "AGENT_KB_HYBRID_CANDIDATES",
                cls.kb_hybrid_candidates,
                minimum=1,
                maximum=100,
            ),
            kb_rrf_k=_env_int("AGENT_KB_RRF_K", cls.kb_rrf_k, minimum=1),
            kb_query_top_tokens=_env_int(
                "AGENT_KB_QUERY_TOP_TOKENS",
                cls.kb_query_top_tokens,
                minimum=1,
                maximum=64,
            ),
            kb_max_chunks_per_document=_env_int(
                "AGENT_KB_MAX_CHUNKS_PER_DOCUMENT",
                cls.kb_max_chunks_per_document,
                minimum=0,
            ),
            kb_max_chunks_per_heading=_env_int(
                "AGENT_KB_MAX_CHUNKS_PER_HEADING",
                cls.kb_max_chunks_per_heading,
                minimum=0,
            ),
            kb_exhaustive_rerank_max_chunks=_env_int(
                "AGENT_KB_EXHAUSTIVE_RERANK_MAX_CHUNKS",
                cls.kb_exhaustive_rerank_max_chunks,
                minimum=0,
            ),
            rerank_provider=rerank_provider,
            rerank_base_url=_env_str("AGENT_RERANK_BASE_URL", cls.rerank_base_url),
            rerank_model=_env_str("AGENT_RERANK_MODEL", cls.rerank_model),
            rerank_timeout=_env_int("AGENT_RERANK_TIMEOUT", cls.rerank_timeout, minimum=1),
            rerank_min_score=_env_float(
                "AGENT_RERANK_MIN_SCORE",
                cls.rerank_min_score,
                minimum=0.0,
                maximum=1.0,
            ),
            kb_batch_max_files=_env_int("AGENT_KB_BATCH_MAX_FILES", cls.kb_batch_max_files),
            kb_batch_max_bytes=_env_int("AGENT_KB_BATCH_MAX_BYTES", cls.kb_batch_max_bytes),
            kb_worker_poll_seconds=_env_int(
                "AGENT_KB_WORKER_POLL_SECONDS", cls.kb_worker_poll_seconds
            ),
            kb_job_stale_seconds=_env_int("AGENT_KB_JOB_STALE_SECONDS", cls.kb_job_stale_seconds),
            session_title_enabled=_env_bool(
                "AGENT_SESSION_TITLE_ENABLED", cls.session_title_enabled
            ),
            session_title_max_chars=_env_int(
                "AGENT_SESSION_TITLE_MAX_CHARS", cls.session_title_max_chars, minimum=1
            ),
            session_title_timeout=_env_int(
                "AGENT_SESSION_TITLE_TIMEOUT", cls.session_title_timeout, minimum=1
            ),
            topic_suggestions_enabled=_env_bool(
                "AGENT_TOPIC_SUGGESTIONS_ENABLED", cls.topic_suggestions_enabled
            ),
            topic_suggestions_timeout=_env_int(
                "AGENT_TOPIC_SUGGESTIONS_TIMEOUT", cls.topic_suggestions_timeout, minimum=1
            ),
            topic_suggestions_max=_env_int(
                "AGENT_TOPIC_SUGGESTIONS_MAX", cls.topic_suggestions_max, minimum=1
            ),
            scheduler_enabled=_env_bool("AGENT_SCHEDULER_ENABLED", cls.scheduler_enabled),
            scheduler_poll_seconds=_env_float(
                "AGENT_SCHEDULER_POLL_SECONDS", cls.scheduler_poll_seconds, minimum=0.0
            ),
            batch_max_items=_env_int(
                "AGENT_BATCH_MAX_ITEMS", cls.batch_max_items, minimum=1, maximum=100
            ),
            webhook_rate_limit_per_minute=_env_int(
                "AGENT_WEBHOOK_RATE_LIMIT_PER_MINUTE",
                cls.webhook_rate_limit_per_minute,
                minimum=1,
            ),
            embedding_base_url=_env_str("AGENT_EMBEDDING_BASE_URL", cls.embedding_base_url),
            embedding_api_key=_env_str("AGENT_EMBEDDING_API_KEY", cls.embedding_api_key),
            embedding_model=_env_str("AGENT_EMBEDDING_MODEL", cls.embedding_model),
            embedding_dim=_env_int("AGENT_EMBEDDING_DIM", cls.embedding_dim),
            embedding_timeout=_env_int("AGENT_EMBEDDING_TIMEOUT", cls.embedding_timeout),
            embedding_batch_size=_env_int("AGENT_EMBEDDING_BATCH_SIZE", cls.embedding_batch_size),
            web_search_enabled=_env_bool("AGENT_WEB_SEARCH_ENABLED", cls.web_search_enabled),
            web_search_provider=web_search_provider,
            web_search_deepseek_api_key=_env_str(
                "AGENT_WEB_SEARCH_DEEPSEEK_API_KEY", cls.web_search_deepseek_api_key
            ),
            web_search_deepseek_base_url=_env_str(
                "AGENT_WEB_SEARCH_DEEPSEEK_BASE_URL",
                cls.web_search_deepseek_base_url,
            ).rstrip("/"),
            web_search_tavily_api_key=tavily_api_key,
            web_search_tavily_base_url=_env_str(
                "AGENT_WEB_SEARCH_TAVILY_BASE_URL", cls.web_search_tavily_base_url
            ).rstrip("/"),
            web_search_timeout=_env_int(
                "AGENT_WEB_SEARCH_TIMEOUT", cls.web_search_timeout, minimum=1
            ),
            web_search_count=web_search_count,
            web_search_max_count=web_search_max_count,
            web_fetch_max_chars=_env_int(
                "AGENT_WEB_FETCH_MAX_CHARS", cls.web_fetch_max_chars, minimum=1
            ),
            prompt_security_enabled=_env_bool(
                "AGENT_PROMPT_SECURITY_ENABLED", cls.prompt_security_enabled
            ),
            prompt_security_approval_floor=_env_bool(
                "AGENT_PROMPT_SECURITY_APPROVAL_FLOOR", cls.prompt_security_approval_floor
            ),
            approval_detail_max_chars=_env_int(
                "AGENT_APPROVAL_DETAIL_MAX_CHARS",
                cls.approval_detail_max_chars,
                minimum=256,
            ),
            llm_timeout_seconds=_env_float(
                "AGENT_LLM_TIMEOUT_SECONDS", cls.llm_timeout_seconds, minimum=0.0
            ),
            llm_max_attempts=_env_int(
                "AGENT_LLM_MAX_ATTEMPTS",
                cls.llm_max_attempts,
                minimum=1,
                maximum=10,
            ),
            llm_backoff_base_seconds=_env_float(
                "AGENT_LLM_BACKOFF_BASE_SECONDS", cls.llm_backoff_base_seconds, minimum=0.0
            ),
            llm_backoff_max_seconds=_env_float(
                "AGENT_LLM_BACKOFF_MAX_SECONDS", cls.llm_backoff_max_seconds, minimum=0.0
            ),
            llm_fallback_enabled=_env_bool("AGENT_LLM_FALLBACK_ENABLED", cls.llm_fallback_enabled),
            quota_enforcement_enabled=_env_bool(
                "AGENT_QUOTA_ENFORCEMENT_ENABLED", cls.quota_enforcement_enabled
            ),
            otel_enabled=otel_enabled,
            otel_service_name=otel_service_name,
            otel_exporter_otlp_endpoint=otel_exporter_otlp_endpoint,
            metrics_enabled=metrics_enabled,
            sink_policy_enabled=_env_bool("AGENT_SINK_POLICY_ENABLED", cls.sink_policy_enabled),
            sink_policy_allowed_domains=_env_list(
                "AGENT_SINK_POLICY_ALLOWED_DOMAINS", cls.sink_policy_allowed_domains
            ),
            sink_policy_denied_domains=_env_list(
                "AGENT_SINK_POLICY_DENIED_DOMAINS", cls.sink_policy_denied_domains
            ),
            sink_policy_search_max_query_chars=_env_int(
                "AGENT_SINK_POLICY_SEARCH_MAX_QUERY_CHARS",
                cls.sink_policy_search_max_query_chars,
                minimum=64,
            ),
            output_safety_enabled=_env_bool(
                "AGENT_OUTPUT_SAFETY_ENABLED", cls.output_safety_enabled
            ),
            output_moderation_enabled=_env_bool(
                "AGENT_OUTPUT_MODERATION_ENABLED", cls.output_moderation_enabled
            ),
            output_moderation_action=output_moderation_action,
            output_blocklist_terms=_env_tuple(
                "AGENT_OUTPUT_BLOCKLIST_TERMS", cls.output_blocklist_terms
            ),
            output_blocklist_patterns=output_blocklist_patterns,
            output_max_chars=output_max_chars,
            output_moderation_endpoint=output_moderation_endpoint,
            output_moderation_api_key=_env_str(
                "AGENT_OUTPUT_MODERATION_API_KEY", cls.output_moderation_api_key
            ),
            output_moderation_timeout=output_moderation_timeout,
            output_moderation_failure_mode=output_moderation_failure_mode,
            output_redaction_enabled=_env_bool(
                "AGENT_OUTPUT_REDACTION_ENABLED", cls.output_redaction_enabled
            ),
            output_redaction_categories=redaction_categories,
            output_redact_tool_observations=_env_bool(
                "AGENT_OUTPUT_REDACT_TOOL_OBSERVATIONS",
                cls.output_redact_tool_observations,
            ),
            citation_mode=citation_mode,
            citation_require_for_tools=_env_bool(
                "AGENT_CITATIONS_REQUIRE_FOR_TOOLS", cls.citation_require_for_tools
            ),
            citation_retries=citation_retries,
        )
