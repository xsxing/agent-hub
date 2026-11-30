"""Token 估算与消息文本抽取。

优先使用 ``litellm.token_counter``；模型未知、依赖缺失或调用失败时回退到
中英文启发式。启发式只服务于压缩预算判断，不要求与供应商计数完全一致。

消息既可能是 OpenAI 风格的 dict（``{"role": ..., "content": ...}``），也可能是
LangChain 消息对象（``HumanMessage`` / ``AIMessage`` / ``ToolMessage``）。本模块
提供统一的只读访问与“替换 content”辅助函数，避免压缩逻辑绑定某一种表示。
"""

from __future__ import annotations

import copy
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

TextEstimator = Callable[[str], int]

# CJK 字符按“一字约一 token”估算。
_CJK_PATTERN = re.compile(r"[㐀-䶿一-鿿豈-﫿぀-ヿ가-힯]")

_ROLE_ALIASES = {
    "human": "user",
    "ai": "assistant",
    "system": "system",
    "tool": "tool",
}


def heuristic_token_count(text: str) -> int:
    """中英文启发式估算：CJK 每字 1 token，其余约 4 字符 1 token。"""
    if not text:
        return 0
    cjk = len(_CJK_PATTERN.findall(text))
    other = len(text) - cjk
    return cjk + (math.ceil(other / 4) if other else 0)


def estimate_tokens(text: str, *, model: str | None = None) -> int:
    """估算文本 token 数；优先 litellm，失败时使用启发式。

    ``model`` 可以带 litellm 前缀（如 ``deepseek/deepseek-chat``）。未提供时使用
    一个常见的中文友好模型名作为 tokenizer 参考。
    """
    if not text:
        return 0
    try:
        import litellm

        return max(
            0, int(litellm.token_counter(model=model or "deepseek/deepseek-chat", text=text))
        )
    except Exception:
        # litellm 不认识的模型、依赖缺失或 tokenizer 异常都不应阻断压缩。
        return heuristic_token_count(text)


def get_message_field(message: Any, name: str, default: Any = None) -> Any:
    """读取消息字段：dict 取键，对象取属性。"""
    if isinstance(message, dict):
        return message.get(name, default)
    return getattr(message, name, default)


def message_role(message: Any) -> str:
    """归一化消息角色为 system / user / assistant / tool。"""
    if isinstance(message, dict):
        role = message.get("role") or message.get("type") or ""
    else:
        role = getattr(message, "role", None) or getattr(message, "type", None) or ""
    role = str(role).strip().lower()
    return _ROLE_ALIASES.get(role, role)


def content_to_text(content: Any) -> str:
    """把字符串或 LangChain 内容块列表转换为纯文本。"""
    if content is None:
        return ""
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
            else:
                text = getattr(block, "text", None)
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    return str(content)


def message_content_text(message: Any) -> str:
    """取消息正文的纯文本。"""
    return content_to_text(get_message_field(message, "content", ""))


def message_tool_calls(message: Any) -> list[Any]:
    """返回消息里的工具调用列表（OpenAI dict 或 LangChain ToolCall 均可）。"""
    calls = get_message_field(message, "tool_calls", None)
    if calls:
        return list(calls)
    if isinstance(message, dict):
        function_call = message.get("function_call")
        if function_call:
            return [function_call]
    else:
        additional = getattr(message, "additional_kwargs", None)
        if isinstance(additional, dict) and additional.get("function_call"):
            return [additional["function_call"]]
    return []


def tool_call_name(call: Any) -> str:
    """读取工具调用名，兼容 OpenAI function 包装与 LangChain ToolCall。"""
    if isinstance(call, dict):
        function = call.get("function")
        if isinstance(function, dict):
            return str(function.get("name") or "")
        return str(call.get("name") or "")
    return str(getattr(call, "name", "") or "")


def tool_call_id(call: Any) -> str:
    """读取工具调用 id。"""
    if isinstance(call, dict):
        return str(call.get("id") or "")
    return str(getattr(call, "id", "") or "")


def _tool_call_arguments(call: Any) -> Any:
    if isinstance(call, dict):
        function = call.get("function")
        if isinstance(function, dict):
            return function.get("arguments", {})
        return call.get("arguments", call.get("args", {}))
    return getattr(call, "args", getattr(call, "arguments", {}))


def _tool_calls_text(calls: list[Any]) -> str:
    rendered: list[str] = []
    for call in calls:
        args = _tool_call_arguments(call)
        if not isinstance(args, str):
            args = json.dumps(args, ensure_ascii=False, default=str)
        rendered.append(f"{tool_call_name(call)}({args})")
    return " ".join(rendered)


def message_text(message: Any) -> str:
    """消息参与 token 估算的文本：正文 + 工具调用签名。"""
    parts = [message_content_text(message)]
    calls = message_tool_calls(message)
    if calls:
        parts.append(_tool_calls_text(calls))
    return "\n".join(part for part in parts if part)


def message_tokens(
    message: Any, estimator: TextEstimator | None = None, *, overhead: int = 4
) -> int:
    """单条消息的估算 token（含固定角色/分隔开销）。"""
    estimator = estimator or estimate_tokens
    return overhead + estimator(message_text(message))


def estimate_messages(
    messages: list[Any], estimator: TextEstimator | None = None, *, overhead: int = 4
) -> int:
    """估算一组消息的总 token。"""
    estimator = estimator or estimate_tokens
    return sum(message_tokens(message, estimator, overhead=overhead) for message in messages)


def message_tool_call_id(message: Any) -> str:
    """读取 tool 消息对应的调用 id。"""
    if isinstance(message, dict):
        return str(message.get("tool_call_id") or "")
    return str(getattr(message, "tool_call_id", "") or "")


def is_tool_message(message: Any) -> bool:
    """判断是否为工具结果消息。"""
    return message_role(message) == "tool" or bool(message_tool_call_id(message))


def replace_message_content(message: Any, content: str) -> Any:
    """返回替换了 content 的消息副本，不修改调用方对象。"""
    if isinstance(message, dict):
        return {**message, "content": content}
    model_copy = getattr(message, "model_copy", None)
    if callable(model_copy):
        try:
            return model_copy(update={"content": content})
        except Exception:
            pass
    clone = copy.copy(message)
    try:
        clone.content = content
    except Exception:
        return clone
    return clone


def make_message(role: str, content: str, *, template: Any = None) -> Any:
    """构造消息；模板是 LangChain 对象时返回同族 LangChain 消息。"""
    if template is not None and not isinstance(template, dict):
        try:
            from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

            classes = {
                "system": SystemMessage,
                "user": HumanMessage,
                "assistant": AIMessage,
            }
            message_class = classes.get(role)
            if message_class is not None:
                return message_class(content=content)
        except Exception:
            pass
    return {"role": role, "content": content}


def truncate_text_to_tokens(
    text: str, max_tokens: int, estimator: TextEstimator | None = None
) -> str:
    """按 token 预算截断文本（二分字符长度，保留开头）。"""
    estimator = estimator or estimate_tokens
    if not text or max_tokens <= 0:
        return ""
    if estimator(text) <= max_tokens:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if estimator(text[:middle]) <= max_tokens:
            low = middle
        else:
            high = middle - 1
    return text[:low]


@dataclass
class TokenCalibration:
    """用真实 usage 校准估算偏差的状态。

    ``ratio = 真实 prompt_tokens / 估算 tokens``。首个样本直接采用，后续用
    EMA 平滑；比例被限制在合理区间，避免单次异常 usage 让预算彻底失真。
    """

    ratio: float = 1.0
    samples: int = 0
    min_ratio: float = 0.3
    max_ratio: float = 3.0
    smoothing: float = 0.3

    def observe(self, estimated: int, actual: int) -> float:
        """记录一次真实 usage；返回更新后的校准比例。"""
        if estimated <= 0 or actual <= 0:
            return self.ratio
        sample = actual / estimated
        sample = min(max(sample, self.min_ratio), self.max_ratio)
        if self.samples == 0:
            self.ratio = sample
        else:
            self.ratio = (1.0 - self.smoothing) * self.ratio + self.smoothing * sample
        self.samples += 1
        return self.ratio

    def apply(self, tokens: int) -> int:
        """把原始估算换算成校准后的 token 数。"""
        if tokens <= 0:
            return 0
        return max(1, int(round(tokens * self.ratio)))


__all__ = [
    "TextEstimator",
    "TokenCalibration",
    "content_to_text",
    "estimate_messages",
    "estimate_tokens",
    "get_message_field",
    "heuristic_token_count",
    "is_tool_message",
    "make_message",
    "message_content_text",
    "message_role",
    "message_text",
    "message_tokens",
    "message_tool_call_id",
    "message_tool_calls",
    "replace_message_content",
    "tool_call_id",
    "tool_call_name",
    "truncate_text_to_tokens",
]
