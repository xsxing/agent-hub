"""LangChain ``BaseChatModel`` 适配器：把图内模型调用转发给现有 LLMGateway。

设计要点（design D1）：

- 图不直接依赖 litellm/OpenAI SDK，只通过 ``LLMGateway.chat`` 发起调用；
- ``LLMGatewayError(kind=auth|network|api)`` 原样抛出，应用层错误映射不变；
- 网关的 usage/latency 写入 ``AIMessage.response_metadata``，供图节点
  聚合指标与上下文校准使用；``usage_metadata`` 同时按 LangChain 约定填充。
"""

from __future__ import annotations

import inspect
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from pydantic import ConfigDict, Field

from .llm import LLMConfig, LLMGateway, LLMResponse


def message_text(message: BaseMessage | None) -> str:
    """把 LangChain 消息内容（str 或 block 列表）归一为纯文本。"""
    if message is None:
        return ""
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
                elif block.get("type") == "text" and isinstance(block.get("content"), str):
                    parts.append(block["content"])
        return "".join(parts)
    return "" if content is None else str(content)


def _openai_content(content: Any) -> Any:
    """把消息 content 转为 OpenAI 风格：无图片时仍为纯字符串。

    - 字符串 / 普通文本块 → 拼接为字符串（保持既有请求形状）；
    - 出现 ``image_url`` 块（或 LangChain 标准化 ``image`` 块）→ 返回内容块数组，
      文本块保留顺序，图片块规范为 ``{"type":"image_url","image_url":{url,detail?}}``。
    """
    if isinstance(content, str) or content is None:
        return content or ""
    if not isinstance(content, list):
        return str(content)

    parts: list[dict[str, Any]] = []
    has_image = False
    for block in content:
        if isinstance(block, str):
            if block:
                parts.append({"type": "text", "text": block})
            continue
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "image_url":
            raw = block.get("image_url")
            image: dict[str, Any] | None = None
            if isinstance(raw, str) and raw:
                image = {"url": raw}
            elif isinstance(raw, dict) and isinstance(raw.get("url"), str) and raw["url"]:
                image = {"url": raw["url"]}
                detail = raw.get("detail")
                if detail in ("auto", "low", "high"):
                    image["detail"] = detail
            if image is not None:
                parts.append({"type": "image_url", "image_url": image})
                has_image = True
            continue
        if block_type == "image":
            # LangChain 标准化图片块：source_type=base64（data/mime_type/data）
            # 或 url（url 字段）；只在明确来源时透传，不接受其他形态。
            source_type = block.get("source_type")
            url = block.get("url")
            if source_type == "url" and isinstance(url, str) and url:
                parts.append({"type": "image_url", "image_url": {"url": url}})
                has_image = True
            elif (
                source_type in ("base64", None)
                and isinstance(block.get("data"), str)
                and isinstance(block.get("mime_type"), str)
            ):
                image = {"url": f"data:{block['mime_type']};base64,{block['data']}"}
                detail = block.get("detail")
                if detail in ("auto", "low", "high"):
                    image["detail"] = detail
                parts.append({"type": "image_url", "image_url": image})
                has_image = True
            continue
        # 其他块（例如旧式 text block）按文本收集。
        text = block.get("text")
        if isinstance(text, str):
            if text:
                parts.append({"type": "text", "text": text})
        elif block_type == "text" and isinstance(block.get("content"), str):
            if block["content"]:
                parts.append({"type": "text", "text": block["content"]})

    if not has_image:
        return "".join(part["text"] for part in parts if part.get("type") == "text")
    return parts


def to_openai_messages(messages: list[BaseMessage]) -> list[dict[str, Any]]:
    """把 LangChain 消息转换为 LLMGateway 期望的 OpenAI 风格字典。

    输出形状与迁移前自研循环完全一致，避免模型请求语义变化：
    assistant 工具调用的 ``arguments`` 仍序列化为 JSON 字符串。
    """
    converted: list[dict[str, Any]] = []
    for message in messages:
        if isinstance(message, SystemMessage):
            converted.append({"role": "system", "content": message_text(message)})
        elif isinstance(message, HumanMessage):
            converted.append({"role": "user", "content": _openai_content(message.content)})
        elif isinstance(message, AIMessage):
            item: dict[str, Any] = {
                "role": "assistant",
                "content": message_text(message),
            }
            if message.tool_calls:
                item["tool_calls"] = [
                    {
                        "id": call.get("id", ""),
                        "type": "function",
                        "function": {
                            "name": call.get("name", ""),
                            "arguments": json.dumps(call.get("args", {}), ensure_ascii=False),
                        },
                    }
                    for call in message.tool_calls
                ]
            converted.append(item)
        elif isinstance(message, ToolMessage):
            converted.append(
                {
                    "role": "tool",
                    "tool_call_id": message.tool_call_id,
                    "content": message_text(message),
                }
            )
        else:  # pragma: no cover - 图内只会产生上述消息类型
            converted.append({"role": "user", "content": message_text(message)})
    return converted


def ai_message_from_response(response: LLMResponse, config: LLMConfig) -> AIMessage:
    """把一次 LLMGateway 响应转换为 AIMessage，并携带网关指标。"""
    usage = response.usage or {}
    usage_metadata = None
    if usage:
        usage_metadata = {
            "input_tokens": usage.get("prompt_tokens") or 0,
            "output_tokens": usage.get("completion_tokens") or 0,
            "total_tokens": usage.get("total_tokens")
            or (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0),
        }
    tool_calls = []
    raw_arguments: dict[str, Any] = {}
    for index, call in enumerate(response.tool_calls):
        arguments = call.get("arguments")
        if not isinstance(arguments, dict):
            # AIMessage.tool_calls.args 必须是 dict；原始非法参数另存，图节点
            # 仍按迁移前的“非法参数 -> 未知工具”语义处理，不静默当成空对象。
            raw_arguments[str(index)] = arguments
            arguments = {}
        tool_calls.append(
            {
                "name": str(call.get("name", "")),
                "args": arguments,
                "id": str(call.get("id", "")),
                "type": "tool_call",
            }
        )
    additional_kwargs: dict[str, Any] = {}
    if raw_arguments:
        additional_kwargs["raw_tool_arguments"] = raw_arguments
    response_metadata: dict[str, Any] = {
        "provider": config.provider,
        "model": config.model,
        "gateway_model": response.model or config.model,
        "gateway_usage": usage or None,
        "gateway_latency_ms": response.latency_ms,
        "gateway_attempts": response.attempts,
        "gateway_fallback_index": response.fallback_index,
    }
    reasoning = response.reasoning or ""
    if reasoning:
        # 完整思考内容随消息元数据持久化，供图状态与运行时读取。
        additional_kwargs["reasoning_content"] = reasoning
        response_metadata["gateway_reasoning"] = reasoning
    return AIMessage(
        content=response.content or "",
        tool_calls=tool_calls,
        additional_kwargs=additional_kwargs,
        usage_metadata=usage_metadata,
        response_metadata=response_metadata,
    )


class LLMGatewayChatModel(BaseChatModel):
    """把 ``LLMGateway`` 暴露为 LangChain ChatModel。

    图节点使用 ``await model.ainvoke(messages)``；同步 ``_generate`` 不执行
    阻塞调用，直接报错，避免在事件循环里做同步网络 IO。
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    gateway: Any
    llm_config: LLMConfig
    tools: list[dict[str, Any]] | None = Field(default=None)
    reasoning_sink: Callable[[str], Awaitable[None] | None] | None = Field(default=None)

    @property
    def _llm_type(self) -> str:
        return "agent-runtime-llm-gateway"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"provider": self.llm_config.provider, "model": self.llm_config.model}

    def bind_tools(self, tools: Any, **kwargs: Any) -> LLMGatewayChatModel:
        """绑定 OpenAI function 定义；非 dict 的工具先转成 OpenAI 定义。"""
        normalized: list[dict[str, Any]] = []
        for tool in tools or []:
            if isinstance(tool, dict):
                normalized.append(tool)
            else:  # pragma: no cover - 当前运行时只传 OpenAI 定义
                from langchain_core.utils.function_calling import convert_to_openai_tool

                normalized.append(convert_to_openai_tool(tool))
        return self.model_copy(update={"tools": normalized or None})

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:  # pragma: no cover - 运行时只走异步路径
        raise NotImplementedError("LLMGatewayChatModel 只支持异步调用，请使用 ainvoke")

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        response = await self.gateway.chat(
            to_openai_messages(messages),
            self.tools or None,
            self.llm_config,
        )
        message = ai_message_from_response(response, self.llm_config)
        return ChatResult(generations=[ChatGeneration(message=message)])

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        """消费网关流式事件：思考交给 setter，正文增量逐段产出。

        思考内容不进入文本流，避免污染正文累加与 token 回调；每个思考增量通过
        ``reasoning_sink`` 交给运行时（同步或异步均可）。结束 chunk 的正文为空，
        携带完整思考与其余聚合元数据。
        """
        final_response: LLMResponse | None = None
        async for event in self.gateway.stream_chat(
            to_openai_messages(messages),
            self.tools or None,
            self.llm_config,
        ):
            if event.response is not None:
                final_response = event.response
            if event.reasoning and self.reasoning_sink is not None:
                outcome = self.reasoning_sink(event.reasoning)
                if inspect.isawaitable(outcome):
                    await outcome
            if not event.text:
                continue
            if run_manager is not None:
                await run_manager.on_llm_new_token(event.text)
            yield ChatGenerationChunk(message=AIMessageChunk(content=event.text))

        if final_response is None:
            return
        message = ai_message_from_response(final_response, self.llm_config)
        yield ChatGenerationChunk(
            message=AIMessageChunk(
                content="",
                tool_calls=message.tool_calls,
                additional_kwargs=message.additional_kwargs,
                usage_metadata=message.usage_metadata,
                response_metadata=message.response_metadata,
            )
        )


def build_llm_gateway_model(
    gateway: LLMGateway,
    config: LLMConfig,
    tools: list[dict[str, Any]] | None = None,
    reasoning_sink: Callable[[str], Awaitable[None] | None] | None = None,
) -> LLMGatewayChatModel:
    """构造图内模型适配器；tools 为 OpenAI function 定义。

    ``reasoning_sink`` 接收流式思考增量，可为同步或异步可调用对象。
    """
    return LLMGatewayChatModel(
        gateway=gateway,
        llm_config=config,
        tools=tools or None,
        reasoning_sink=reasoning_sink,
    )
