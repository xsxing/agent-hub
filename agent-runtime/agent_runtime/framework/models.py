"""框架的 pydantic 模型：Action / Observation / Event / ToolSpec / AgentSpec / AgentResult。

约定：
- 所有模型 `extra="forbid"`，拼错字段应在构造时暴露；
- 事件是可判别联合，`kind` 字段用于反序列化；
- 事件与结果不包含令牌、API Key 或请求头，持久化层只落安全字段。
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .structured_output import (
    DEFAULT_STRUCTURED_RETRIES,
    MAX_STRUCTURED_RETRIES,
    ResponseSchemaError,
    validate_response_schema,
)

StopReason = Literal[
    "completed",
    "loop_cap",
    "cancelled",
    "error",
    "handoff",
    "quota_exceeded",
    "structured_output_invalid",
]
ApprovalMode = Literal["destructive", "all", "none"]
SuggestionMode = Literal["none", "resume", "ai"]
# 工具结果的信任等级：unknown 用于旧数据/未声明来源，按不可信容错。
TrustLevel = Literal[
    "unknown",
    "trusted",
    "untrusted",
    "user_provided",
    "user_context",
    "derived",
]

# 写操作工具名启发式：默认审批策略下，这些工具执行前需要用户确认。
# 名字前缀覆盖常见 CRUD/工作区写入操作；显式 ``destructive`` 标记与
# ``ApprovalPolicy.tools`` 会在此基础上追加。
_WRITE_TOOL_PREFIXES = (
    "add_",
    "append_",
    "apply_",
    "commit_",
    "create_",
    "delete_",
    "deploy_",
    "edit_",
    "execute_",
    "insert_",
    "install_",
    "move_",
    "patch_",
    "post_",
    "push_",
    "put_",
    "remove_",
    "rename_",
    "run_",
    "save_",
    "send_",
    "set_",
    "start_",
    "stop_",
    "submit_",
    "update_",
    "upload_",
    "upsert_",
    "write_",
)
_WRITE_TOOL_NAMES = frozenset(
    {
        "apply_patch",
        "delete_file",
        "file_editor",
        "kill_process",
        "terminal",
        "write_file",
    }
)


def is_write_tool(tool_name: str) -> bool:
    """判断工具是否可能产生副作用（默认审批策略据此拦截）。

    该判断只用于审批提示，不用于工具过滤；真正的工具可见性仍由
    ``ToolBinding.allow/deny`` 决定。
    """
    name = (tool_name or "").strip().lower()
    if not name:
        return False
    if name in _WRITE_TOOL_NAMES:
        return True
    return name.startswith(_WRITE_TOOL_PREFIXES)


_HIGH_RISK_TOOL_NAMES = frozenset({"terminal", "file_editor", "kill_process"})
_HIGH_RISK_TOOL_PREFIXES = ("delete_", "remove_", "destroy_")


def is_high_risk_tool(tool_name: str) -> bool:
    """判断工具是否属于注入防护的强制审批底线。

    与 :func:`is_write_tool` 独立：只有终端、文件编辑与删除类工具在
    本轮受不可信内容影响时才强制审批，避免把所有写工具都升级。
    """
    name = (tool_name or "").strip().lower()
    if not name:
        return False
    return name in _HIGH_RISK_TOOL_NAMES or name.startswith(_HIGH_RISK_TOOL_PREFIXES)


EventKind = Literal[
    "user_message",
    "assistant_message",
    "tool_call",
    "tool_result",
    "error",
    "finish",
    "handoff",
    "approval_requested",
    "approval_resolved",
    "checkpoint_created",
    "context_compressed",
    "memory_updated",
    "output_blocked",
    "output_redacted",
    "citations_missing",
    "steering_submitted",
    "steering_applied",
    "steering_withdrawn",
    "steering_unapplied",
]


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class Action(BaseModel):
    """模型要求执行的一次工具调用。"""

    model_config = ConfigDict(extra="forbid")

    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    tool_call_id: str = ""


class Observation(BaseModel):
    """工具执行结果；业务失败用 ok=False + text 表达，不抛异常。"""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    text: str
    data: Any | None = None
    meta: dict[str, Any] = Field(default_factory=dict)
    # 结果来源与信任等级；由 ToolSource 或 ResolvedTools 回填。
    source: str | None = None
    trust: TrustLevel = "unknown"


class ToolSpec(BaseModel):
    """一个可被模型调用的工具定义。

    ``version`` / ``timeout_seconds`` / ``read_only`` / ``idempotent`` 属于
    工具层成熟度扩展：全部可选且带向后兼容默认值，不改变发给模型的
    OpenAI function schema（``to_openai`` 保持稳定）。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    description: str
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    source: str = "unknown"
    destructive: bool = False
    # 该工具输出的默认信任等级；fail-closed，未显式声明时按不可信处理。
    result_trust: TrustLevel = "untrusted"
    # 工具契约版本（仅作元数据/缓存隔离，不进入模型 function schema）。
    version: str | None = None
    # 单次调用超时（秒）；None 时回退到 Settings.tool_timeout_seconds。
    timeout_seconds: float | None = None
    # 是否显式声明只读；None 时按“非破坏性且非写工具名启发式”推断。
    read_only: bool | None = None
    # 写工具是否幂等：为 True 时相同会话/工具/参数的重复成功调用可重放结果。
    idempotent: bool = False

    @field_validator("timeout_seconds")
    @classmethod
    def _timeout_non_negative(cls, value: float | None) -> float | None:
        if value is not None and value < 0:
            raise ValueError("timeout_seconds 不能为负")
        return value

    @field_validator("version")
    @classmethod
    def _version_normalized(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    def to_openai(self) -> dict[str, Any]:
        """转换为 OpenAI function calling 的工具定义（不包含扩展元数据）。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


def is_read_only_tool(spec: ToolSpec) -> bool:
    """判断工具是否只读、可安全并发/缓存。

    破坏性标记与写工具名启发式始终优先（fail-closed）；只有两者都不命中
    时才参考显式 ``spec.read_only``，未声明时按非破坏性/非写工具视为只读。
    """
    if spec.destructive or is_write_tool(spec.name):
        return False
    if spec.read_only is not None:
        return bool(spec.read_only)
    return True


class ToolBinding(BaseModel):
    """agent 的工具来源与 allow/deny 过滤。

    ``sources`` 存放实现了 ToolSource 协议的对象；用 Any 避免把具体实现
    耦合进模型层。deny 优先于 allow。
    """

    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    sources: tuple[Any, ...] = ()
    allow: frozenset[str] | None = None
    deny: frozenset[str] = Field(default_factory=frozenset)

    def allowed(self, name: str) -> bool:
        if name in self.deny:
            return False
        if self.allow is None:
            return True
        return name in self.allow


class ApprovalPolicy(BaseModel):
    """工具审批策略（design D3）。

    - ``destructive``（默认）：写操作与 ``ToolSpec.destructive`` 工具需要审批；
    - ``all``：所有工具都需要审批；
    - ``none``：不审批。

    ``tools`` 是显式追加的审批工具集合，与模式取并集；只读工具在默认
    策略下直接执行。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: ApprovalMode = "destructive"
    tools: frozenset[str] = Field(default_factory=frozenset)

    def requires(self, tool_name: str, *, destructive: bool = False) -> bool:
        """返回执行该工具前是否需要用户审批。"""
        if self.mode == "none":
            return False
        if self.mode == "all":
            return True
        if tool_name in self.tools:
            return True
        return bool(destructive) or is_write_tool(tool_name)


class AgentSpec(BaseModel):
    """声明式 agent 配置；运行时只依赖这个对象，不依赖具体业务代码。"""

    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    name: str
    title: str
    description: str = ""
    system_prompt: str
    tools: ToolBinding = Field(default_factory=ToolBinding)
    approval: ApprovalPolicy = Field(default_factory=ApprovalPolicy)
    max_loops: int = 8
    history_limit: int = 40
    temperature: float = 0.3
    suggestion_mode: SuggestionMode = "none"
    workspace_tools: bool = False
    skills_enabled: bool = False
    knowledge_enabled: bool = False
    web_search_enabled: bool = False
    enabled: bool = True
    # 结构化输出：可选的 JSON Schema（OpenAI response_format + 本地校验重试）。
    response_schema: dict[str, Any] | None = None
    # 校验失败后追加纠正指令重试的次数；默认 1，0 表示不重试。
    structured_retries: int = DEFAULT_STRUCTURED_RETRIES
    # 是否要求最终回答包含可核验引用；默认 False，使用知识库/搜索工具时由全局配置决定。
    require_citations: bool = False

    @field_validator("name")
    @classmethod
    def _name_format(cls, value: str) -> str:
        value = value.strip()
        if not value or not all(part.isidentifier() for part in value.split("-")):
            raise ValueError("name 必须是非空 kebab-case 标识")
        return value

    @field_validator("max_loops")
    @classmethod
    def _positive_loops(cls, value: int) -> int:
        if value < 1:
            raise ValueError("max_loops 必须 >= 1")
        return value

    @field_validator("history_limit")
    @classmethod
    def _non_negative_history(cls, value: int) -> int:
        if value < 0:
            raise ValueError("history_limit 不能为负")
        return value

    @field_validator("temperature")
    @classmethod
    def _temperature_range(cls, value: float) -> float:
        if not 0.0 <= value <= 2.0:
            raise ValueError("temperature 必须在 0..2 之间")
        return value

    @field_validator("response_schema")
    @classmethod
    def _response_schema_valid(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        try:
            validate_response_schema(value)
        except ResponseSchemaError as exc:
            raise ValueError(str(exc)) from None
        return value

    @field_validator("structured_retries")
    @classmethod
    def _structured_retries_range(cls, value: int) -> int:
        if value < 0 or value > MAX_STRUCTURED_RETRIES:
            raise ValueError(f"structured_retries 必须在 0..{MAX_STRUCTURED_RETRIES} 之间")
        return value


class Usage(BaseModel):
    """一次运行聚合的用量与耗时。"""

    model_config = ConfigDict(extra="forbid")

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    latency_ms: float | None = None
    llm_calls: int = 0
    # 供应商上报的缓存用量；未上报时保持 None（不补零）。
    cache_hit_tokens: int | None = None
    cache_miss_tokens: int | None = None
    cache_write_tokens: int | None = None
    # 逐模型用量明细：{model: {prompt_tokens, completion_tokens, cached_tokens, calls}}
    model_usage: dict[str, dict[str, int]] = Field(default_factory=dict)
    # 模型调用重试与 fallback 次数（旧数据缺失时按 0 处理）
    llm_retries: int = 0
    llm_fallbacks: int = 0


class _EventBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    run_id: str
    agent: str
    parent_run_id: str | None = None
    created_at: dt.datetime = Field(default_factory=_utc_now)
    id: int | None = None


class UserMessageEvent(_EventBase):
    kind: Literal["user_message"] = "user_message"
    content: str


class AssistantMessageEvent(_EventBase):
    kind: Literal["assistant_message"] = "assistant_message"
    content: str
    # 本次运行累计的思考内容（design D3）；无思考时为空串。
    reasoning: str = ""


class ToolCallEvent(_EventBase):
    kind: Literal["tool_call"] = "tool_call"
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    tool_call_id: str = ""
    # 工具元数据（如 tool_version）；旧事件缺失时为空 dict。
    meta: dict[str, Any] = Field(default_factory=dict)


class ToolResultEvent(_EventBase):
    kind: Literal["tool_result"] = "tool_result"
    tool_name: str
    tool_call_id: str = ""
    ok: bool
    text: str
    meta: dict[str, Any] = Field(default_factory=dict)
    # 来源与信任；旧事件缺失时按 unknown 处理。
    source: str | None = None
    trust: TrustLevel = "unknown"
    # 工具执行耗时（毫秒）；旧事件缺失时为 None，看板平均耗时会跳过。
    duration_ms: float | None = None


class ErrorEvent(_EventBase):
    kind: Literal["error"] = "error"
    error_kind: str
    message: str


class FinishEvent(_EventBase):
    kind: Literal["finish"] = "finish"
    stop_reason: StopReason
    usage: Usage = Field(default_factory=Usage)


class HandoffEvent(_EventBase):
    kind: Literal["handoff"] = "handoff"
    from_agent: str
    to_agent: str
    reason: str = ""


class ApprovalRequestedEvent(_EventBase):
    kind: Literal["approval_requested"] = "approval_requested"
    approval_id: str
    tool: str
    arguments_summary: dict[str, Any] = Field(default_factory=dict)


class ApprovalResolvedEvent(_EventBase):
    kind: Literal["approval_resolved"] = "approval_resolved"
    approval_id: str
    tool: str
    decision: str
    reason: str = ""


class CheckpointCreatedEvent(_EventBase):
    kind: Literal["checkpoint_created"] = "checkpoint_created"
    checkpoint_id: str
    checkpoint_kind: str
    label: str | None = None


class ContextCompressedEvent(_EventBase):
    kind: Literal["context_compressed"] = "context_compressed"
    summary_version: int = 0
    estimated_before: int = 0
    estimated_after: int = 0
    degraded: bool = False
    pruned_tool_results: int = 0
    summarized_messages: int = 0


class MemoryUpdatedEvent(_EventBase):
    kind: Literal["memory_updated"] = "memory_updated"
    count: int = 0
    memory_ids: list[str] = Field(default_factory=list)


class OutputBlockedEvent(_EventBase):
    """最终回复被输出安全策略拦截；只记录安全元数据，不包含命中内容。"""

    kind: Literal["output_blocked"] = "output_blocked"
    action: str = "block"
    reasons: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)


class OutputRedactedEvent(_EventBase):
    """最终回复经过脱敏（密钥/PII/禁用词替换）；只记录类别与次数。"""

    kind: Literal["output_redacted"] = "output_redacted"
    categories: list[str] = Field(default_factory=list)
    count: int = 0


class CitationsMissingEvent(_EventBase):
    """引用校验未通过（warn 模式或 strict 重试耗尽）。"""

    kind: Literal["citations_missing"] = "citations_missing"
    required: bool = True
    ok: bool = False
    missing: list[str] = Field(default_factory=list)
    cited: list[str] = Field(default_factory=list)
    sources: int = 0
    retried: bool = False


class SteeringSubmittedEvent(_EventBase):
    """用户向运行中的 run 提交了补充要求。"""

    kind: Literal["steering_submitted"] = "steering_submitted"
    steering_id: int | None = None
    content: str = ""


class SteeringAppliedEvent(_EventBase):
    """补充要求在指定模型步骤前生效。"""

    kind: Literal["steering_applied"] = "steering_applied"
    steering_id: int | None = None
    content: str = ""
    step: int = 1


class SteeringWithdrawnEvent(_EventBase):
    """补充要求在生效前被用户撤回。"""

    kind: Literal["steering_withdrawn"] = "steering_withdrawn"
    steering_id: int | None = None
    content: str = ""


class SteeringUnappliedEvent(_EventBase):
    """运行结束时补充要求尚未生效（未应用）。"""

    kind: Literal["steering_unapplied"] = "steering_unapplied"
    steering_id: int | None = None
    content: str = ""


Event = Annotated[
    UserMessageEvent
    | AssistantMessageEvent
    | ToolCallEvent
    | ToolResultEvent
    | ErrorEvent
    | FinishEvent
    | HandoffEvent
    | ApprovalRequestedEvent
    | ApprovalResolvedEvent
    | CheckpointCreatedEvent
    | ContextCompressedEvent
    | MemoryUpdatedEvent
    | OutputBlockedEvent
    | OutputRedactedEvent
    | CitationsMissingEvent
    | SteeringSubmittedEvent
    | SteeringAppliedEvent
    | SteeringWithdrawnEvent
    | SteeringUnappliedEvent,
    Field(discriminator="kind"),
]


class AgentResult(BaseModel):
    """一次运行的最终结果，供应用层组装 HTTP 响应。"""

    model_config = ConfigDict(extra="forbid")

    reply: str
    reasoning: str = ""
    executed_tools: list[str] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)
    stop_reason: StopReason = "completed"
    metrics: Usage = Field(default_factory=Usage)
    diagnostics: dict[str, Any] = Field(default_factory=dict)
    handoff_to: str | None = None
    # 通过 response_schema 校验后的结构化 JSON 结果；未启用/校验失败为 None。
    structured_output: Any | None = None
