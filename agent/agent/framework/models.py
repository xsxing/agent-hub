"""框架的 pydantic 模型：Action / Observation / Event / ToolSpec / AgentSpec / AgentResult。

约定：
- 所有模型 `extra="forbid"`，拼错字段应在构造时暴露；
- 事件是可判别联合，`kind` 字段用于反序列化；
- 事件与结果不包含令牌、API Key 或请求头，持久化层只落安全字段。
"""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator

StopReason = Literal["completed", "loop_cap", "cancelled", "error", "handoff"]
EventKind = Literal[
    "user_message",
    "assistant_message",
    "tool_call",
    "tool_result",
    "error",
    "finish",
    "handoff",
]


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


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


class ToolSpec(BaseModel):
    """一个可被模型调用的工具定义。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    description: str
    parameters: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )
    source: str = "unknown"
    destructive: bool = False

    def to_openai(self) -> dict[str, Any]:
        """转换为 OpenAI function calling 的工具定义。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolBinding(BaseModel):
    """agent 的工具来源与 allow/deny 过滤。

    ``sources`` 存放实现了 ToolSource 协议的对象；用 Any 避免把具体实现
    耦合进模型层。deny 优先于 allow。
    """

    model_config = ConfigDict(
        extra="forbid", frozen=True, arbitrary_types_allowed=True
    )

    sources: tuple[Any, ...] = ()
    allow: frozenset[str] | None = None
    deny: frozenset[str] = Field(default_factory=frozenset)

    def allowed(self, name: str) -> bool:
        if name in self.deny:
            return False
        if self.allow is None:
            return True
        return name in self.allow


class AgentSpec(BaseModel):
    """声明式 agent 配置；运行时只依赖这个对象，不依赖具体业务代码。"""

    model_config = ConfigDict(
        extra="forbid", frozen=True, arbitrary_types_allowed=True
    )

    name: str
    title: str
    description: str = ""
    system_prompt: str
    tools: ToolBinding = Field(default_factory=ToolBinding)
    max_loops: int = 8
    history_limit: int = 40
    temperature: float = 0.3
    suggest_actions: bool = False
    workspace_tools: bool = False
    skills_enabled: bool = False
    knowledge_enabled: bool = False
    enabled: bool = True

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


class Usage(BaseModel):
    """一次运行聚合的用量与耗时。"""

    model_config = ConfigDict(extra="forbid")

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cost: float | None = None
    latency_ms: float | None = None
    llm_calls: int = 0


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


class ToolCallEvent(_EventBase):
    kind: Literal["tool_call"] = "tool_call"
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    tool_call_id: str = ""


class ToolResultEvent(_EventBase):
    kind: Literal["tool_result"] = "tool_result"
    tool_name: str
    tool_call_id: str = ""
    ok: bool
    text: str
    meta: dict[str, Any] = Field(default_factory=dict)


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


Event = Annotated[
    Union[
        UserMessageEvent,
        AssistantMessageEvent,
        ToolCallEvent,
        ToolResultEvent,
        ErrorEvent,
        FinishEvent,
        HandoffEvent,
    ],
    Field(discriminator="kind"),
]


class AgentResult(BaseModel):
    """一次运行的最终结果，供应用层组装 HTTP 响应。"""

    model_config = ConfigDict(extra="forbid")

    reply: str
    executed_tools: list[str] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)
    stop_reason: StopReason = "completed"
    metrics: Usage = Field(default_factory=Usage)
    handoff_to: str | None = None
