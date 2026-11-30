"""工具注册表：用 @tool 装饰（同步或 async）函数，根据类型注解自动生成入参 schema。"""

import datetime as dt
import inspect
import json
import logging
from decimal import Decimal
from typing import Any, get_origin, get_type_hints

logger = logging.getLogger(__name__)

TOOLS: dict[str, dict[str, Any]] = {}

_JSON_TYPES = {
    int: "integer",
    float: "number",
    bool: "boolean",
    str: "string",
    list: "array",
    dict: "object",
}


class ToolError(Exception):
    """工具的业务错误（如订单不存在），会以 isError=True 的结果返回给调用方。"""


def _param_schema(annotation) -> dict[str, str]:
    origin = get_origin(annotation)  # list[str] -> list
    json_type = _JSON_TYPES.get(origin if origin is not None else annotation)
    if json_type is None:
        raise TypeError(f"不支持的工具参数类型: {annotation!r}")
    return {"type": json_type}


def tool(description: str):
    """把函数（同步或 async）注册为 MCP 工具，工具名即函数名。"""

    def decorator(fn):
        hints = get_type_hints(fn)
        hints.pop("return", None)
        parameters = inspect.signature(fn).parameters
        TOOLS[fn.__name__] = {
            "description": description,
            "inputSchema": {
                "type": "object",
                "properties": {
                    name: _param_schema(hints[name]) for name in parameters
                },  # 按定义顺序
                "required": [
                    name
                    for name in parameters
                    if parameters[name].default is inspect.Parameter.empty
                ],
            },
            "handler": fn,
        }
        return fn

    return decorator


def _to_text(value) -> str:
    if isinstance(value, str):
        return value

    def serialize(item):
        if isinstance(item, dt.datetime):  # 时间统一输出 UTC 的 "YYYY-MM-DD HH:MM:SS"
            moment = item if item.tzinfo is None else item.astimezone(dt.UTC)
            return moment.strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(item, Decimal):  # 数值列（如订单金额）按数字输出，不带引号
            return float(item)
        raise TypeError(f"工具返回值无法转成 JSON: {type(item).__name__}")

    return json.dumps(value, ensure_ascii=False, indent=2, default=serialize)


async def call_tool(name: str, arguments: dict) -> tuple[str, bool]:
    """执行工具（同步 handler 直接调用，async handler await），返回 (文本, 是否出错)。"""
    spec = TOOLS.get(name)
    if spec is None:
        return f"Unknown tool: {name}", True
    try:
        result = spec["handler"](**arguments)
        if inspect.isawaitable(result):
            result = await result
        return _to_text(result), False
    except ToolError as e:
        return str(e), True
    except Exception as e:
        logger.exception("工具 %s 执行出错", name)
        return f"Tool '{name}' 执行失败: {type(e).__name__}: {e}", True
