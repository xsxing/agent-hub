"""结构化输出：JSON Schema 语法校验、内置子集校验器与纠正指令。

不引入第三方依赖；支持常用 JSON Schema 子集：

- 类型：``object`` / ``array`` / ``string`` / ``number`` / ``integer`` /
  ``boolean`` / ``null``（``type`` 可为单个字符串或数组）；
- 对象：``required`` / ``properties`` / ``additionalProperties``（布尔或子 schema）；
- 数组：``items``（单一 schema 或按位置的 schema 列表）/ ``minItems`` / ``maxItems``；
- 通用：``enum`` / ``$ref``（仅本地 ``#/...`` 引用）/ ``allOf`` / ``anyOf`` / ``oneOf``；
- 字符串与数值的常见边界：``minLength`` / ``maxLength`` / ``minimum`` / ``maximum``。

未识别的关键字按 JSON Schema 约定忽略（作为注解）。``response_schema`` 在
进入运行时前做语法与大小校验（默认上限 8 KiB），避免非法结构导致运行期异常。
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

# response_schema 序列化后的字节上限（与接口层约定一致）。
MAX_RESPONSE_SCHEMA_BYTES = 8 * 1024
DEFAULT_STRUCTURED_RETRIES = 1
MAX_STRUCTURED_RETRIES = 5

# 结构化输出在重试耗尽后的固定可读回复；详细校验错误放在 structured_output_error。
STRUCTURED_OUTPUT_INVALID_TEXT = "模型输出不符合要求的 JSON Schema，未能生成结构化结果。"

_JSON_TYPES = frozenset({"object", "array", "string", "number", "integer", "boolean", "null"})
_SCHEMA_LIST_KEYWORDS = ("allOf", "anyOf", "oneOf")
_MAX_SCHEMA_DEPTH = 32


class ResponseSchemaError(ValueError):
    """``response_schema`` 语法非法或超出大小限制。"""


@dataclass(frozen=True)
class StructuredValidationResult:
    """一次结构化输出校验结果；有效时 ``data`` 为解析后的 JSON 值。"""

    valid: bool
    data: Any = None
    errors: tuple[str, ...] = ()


def _json_type_of(value: Any) -> str:
    """返回与 JSON Schema 对应的类型名（bool 不视为 integer/number）。"""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _matches_type(value: Any, expected: str) -> bool:
    actual = _json_type_of(value)
    if expected == "number":
        # JSON 中整数也是 number；但 bool 不是。
        return actual in ("integer", "number")
    if expected == "integer":
        return actual == "integer"
    return actual == expected


def _validate_type_keyword(value: Any, path: str, errors: list[str]) -> None:
    if isinstance(value, str):
        if value not in _JSON_TYPES:
            errors.append(f"{path}.type 不是合法 JSON 类型: {value!r}")
        return
    if isinstance(value, list):
        if not value:
            errors.append(f"{path}.type 数组不能为空")
            return
        for item in value:
            if not isinstance(item, str) or item not in _JSON_TYPES:
                errors.append(f"{path}.type 包含非法类型: {item!r}")
        return
    errors.append(f"{path}.type 必须是字符串或字符串数组")


def _validate_subschema(
    node: Any,
    path: str,
    errors: list[str],
    *,
    depth: int,
    require_nonempty: bool = True,
) -> None:
    if depth > _MAX_SCHEMA_DEPTH:
        errors.append(f"{path} 嵌套层级过深")
        return
    if not isinstance(node, dict):
        errors.append(f"{path} 必须是 JSON Schema 对象")
        return
    if require_nonempty and not node:
        errors.append(f"{path} 不能为空 schema")
        return

    if "type" in node:
        _validate_type_keyword(node["type"], path, errors)

    if "properties" in node:
        properties = node["properties"]
        if not isinstance(properties, dict):
            errors.append(f"{path}.properties 必须是对象")
        else:
            for key, sub in properties.items():
                _validate_subschema(sub, f"{path}.properties.{key}", errors, depth=depth + 1)

    if "required" in node:
        required = node["required"]
        if not isinstance(required, list) or any(not isinstance(k, str) for k in required):
            errors.append(f"{path}.required 必须是字符串数组")
        elif len(set(required)) != len(required):
            errors.append(f"{path}.required 不能包含重复字段")

    if "items" in node:
        items = node["items"]
        if isinstance(items, dict):
            _validate_subschema(items, f"{path}.items", errors, depth=depth + 1)
        elif isinstance(items, list):
            for index, sub in enumerate(items):
                _validate_subschema(sub, f"{path}.items[{index}]", errors, depth=depth + 1)
        else:
            errors.append(f"{path}.items 必须是 schema 对象或 schema 数组")

    if "additionalProperties" in node:
        extra = node["additionalProperties"]
        if isinstance(extra, dict):
            _validate_subschema(extra, f"{path}.additionalProperties", errors, depth=depth + 1)
        elif not isinstance(extra, bool):
            errors.append(f"{path}.additionalProperties 必须是布尔值或 schema 对象")

    if "enum" in node:
        enum = node["enum"]
        if not isinstance(enum, list) or not enum:
            errors.append(f"{path}.enum 必须是非空数组")

    for keyword in _SCHEMA_LIST_KEYWORDS:
        if keyword in node:
            variants = node[keyword]
            if not isinstance(variants, list) or not variants:
                errors.append(f"{path}.{keyword} 必须是非空 schema 数组")
            else:
                for index, sub in enumerate(variants):
                    _validate_subschema(sub, f"{path}.{keyword}[{index}]", errors, depth=depth + 1)

    for keyword in ("$defs", "definitions"):
        if keyword in node:
            defs = node[keyword]
            if not isinstance(defs, dict):
                errors.append(f"{path}.{keyword} 必须是对象")
            else:
                for key, sub in defs.items():
                    _validate_subschema(sub, f"{path}.{keyword}.{key}", errors, depth=depth + 1)

    if "$ref" in node and (not isinstance(node["$ref"], str) or not node["$ref"].startswith("#/")):
        errors.append(f"{path}.$ref 只支持本地引用（以 #/ 开头）")

    for keyword in ("minItems", "maxItems", "minLength", "maxLength"):
        if keyword in node:
            bound = node[keyword]
            if not isinstance(bound, int) or isinstance(bound, bool) or bound < 0:
                errors.append(f"{path}.{keyword} 必须是非负整数")
    for keyword in ("minimum", "maximum"):
        if keyword in node:
            bound = node[keyword]
            if (
                not isinstance(bound, (int, float))
                or isinstance(bound, bool)
                or not math.isfinite(bound)
            ):
                errors.append(f"{path}.{keyword} 必须是有限数字")


def validate_response_schema(schema: Any) -> None:
    """校验 ``response_schema`` 语法与大小；非法时抛 :class:`ResponseSchemaError`。"""
    if not isinstance(schema, dict):
        raise ResponseSchemaError("response_schema 必须是 JSON Schema 对象")
    if not schema:
        raise ResponseSchemaError("response_schema 不能为空对象")
    try:
        serialized = json.dumps(schema, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ResponseSchemaError(f"response_schema 必须可序列化为合法 JSON: {exc}") from None
    if len(serialized.encode("utf-8")) > MAX_RESPONSE_SCHEMA_BYTES:
        raise ResponseSchemaError(f"response_schema 超过大小上限 {MAX_RESPONSE_SCHEMA_BYTES} 字节")

    errors: list[str] = []
    _validate_subschema(schema, "$", errors, depth=0)
    # 根 schema 必须至少包含一种结构性约束，避免误传纯注解对象。
    structural = {
        "type",
        "properties",
        "items",
        "enum",
        "$ref",
        *(_SCHEMA_LIST_KEYWORDS),
    }
    if not any(key in schema for key in structural):
        errors.append("response_schema 至少需要包含 type、properties、items、enum 等约束")
    if errors:
        raise ResponseSchemaError("；".join(errors[:5]))


def _unescape_pointer(part: str) -> str:
    return part.replace("~1", "/").replace("~0", "~")


def _resolve_ref(schema: dict[str, Any], root: dict[str, Any]) -> dict[str, Any]:
    ref = schema.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return schema
    target: Any = root
    for raw_part in ref[2:].split("/"):
        part = _unescape_pointer(raw_part)
        if not isinstance(target, dict) or part not in target:
            return {}
        target = target[part]
    return target if isinstance(target, dict) else {}


def _json_equal(left: Any, right: Any) -> bool:
    """按 JSON 语义比较（区分 bool 与数字，忽略对象 key 顺序）。"""
    left_type = _json_type_of(left)
    right_type = _json_type_of(right)
    if left_type == "number" and right_type == "integer":
        left_type = right_type = "number"
    if right_type == "number" and left_type == "integer":
        left_type = right_type = "number"
    if left_type != right_type:
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _json_equal(left[key], right[key]) for key in left
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _json_equal(a, b) for a, b in zip(left, right, strict=True)
        )
    return left == right


def _validate_instance(
    value: Any,
    schema: dict[str, Any],
    root: dict[str, Any],
    path: str,
    errors: list[str],
    *,
    depth: int = 0,
) -> None:
    if depth > _MAX_SCHEMA_DEPTH:
        errors.append(f"{path} 校验嵌套层级过深")
        return
    if "$ref" in schema:
        resolved = _resolve_ref(schema, root)
        if not resolved:
            errors.append(f"{path} 引用了无法解析的 schema: {schema.get('$ref')!r}")
            return
        _validate_instance(value, resolved, root, path, errors, depth=depth + 1)
        return

    expected_type = schema.get("type")
    if isinstance(expected_type, str):
        expected_types = [expected_type]
    elif isinstance(expected_type, list):
        expected_types = [item for item in expected_type if isinstance(item, str)]
    else:
        expected_types = []
    if expected_types and not any(_matches_type(value, item) for item in expected_types):
        errors.append(
            f"{path} 类型应为 {' | '.join(expected_types)}，实际为 {_json_type_of(value)}"
        )
        return

    if "enum" in schema and isinstance(schema["enum"], list):
        if not any(_json_equal(value, item) for item in schema["enum"]):
            errors.append(f"{path} 不在允许的枚举值中: {value!r}")

    for keyword in ("allOf", "anyOf", "oneOf"):
        variants = schema.get(keyword)
        if not isinstance(variants, list) or not variants:
            continue
        outcomes: list[list[str]] = []
        for sub in variants:
            if not isinstance(sub, dict):
                continue
            sub_errors: list[str] = []
            _validate_instance(value, sub, root, path, sub_errors, depth=depth + 1)
            outcomes.append(sub_errors)
        passed = sum(1 for outcome in outcomes if not outcome)
        if keyword == "allOf":
            for outcome in outcomes:
                errors.extend(outcome)
        elif keyword == "anyOf" and passed == 0:
            errors.append(f"{path} 不满足 anyOf 中任何一个 schema")
        elif keyword == "oneOf" and passed != 1:
            errors.append(f"{path} 必须恰好满足 oneOf 中的一个 schema（实际 {passed} 个）")

    if isinstance(value, dict):
        required = schema.get("required")
        if isinstance(required, list):
            for key in required:
                if isinstance(key, str) and key not in value:
                    errors.append(f"{path}.{key} 为必填字段")
        properties = schema.get("properties")
        property_map = properties if isinstance(properties, dict) else {}
        for key, sub in property_map.items():
            if key in value and isinstance(sub, dict):
                _validate_instance(value[key], sub, root, f"{path}.{key}", errors, depth=depth + 1)
        additional = schema.get("additionalProperties", True)
        extra_keys = [key for key in value if key not in property_map]
        if additional is False:
            for key in extra_keys:
                errors.append(f"{path} 不允许额外字段 {key!r}")
        elif isinstance(additional, dict):
            for key in extra_keys:
                _validate_instance(
                    value[key], additional, root, f"{path}.{key}", errors, depth=depth + 1
                )

    if isinstance(value, list):
        items = schema.get("items")
        if isinstance(items, dict):
            for index, item in enumerate(value):
                _validate_instance(item, items, root, f"{path}[{index}]", errors, depth=depth + 1)
        elif isinstance(items, list):
            for index, sub in enumerate(items):
                if index < len(value) and isinstance(sub, dict):
                    _validate_instance(
                        value[index], sub, root, f"{path}[{index}]", errors, depth=depth + 1
                    )
        min_items = schema.get("minItems")
        max_items = schema.get("maxItems")
        if (
            isinstance(min_items, int)
            and not isinstance(min_items, bool)
            and len(value) < min_items
        ):
            errors.append(f"{path} 至少需要 {min_items} 个元素")
        if (
            isinstance(max_items, int)
            and not isinstance(max_items, bool)
            and len(value) > max_items
        ):
            errors.append(f"{path} 最多允许 {max_items} 个元素")

    if isinstance(value, str):
        min_length = schema.get("minLength")
        max_length = schema.get("maxLength")
        if (
            isinstance(min_length, int)
            and not isinstance(min_length, bool)
            and len(value) < min_length
        ):
            errors.append(f"{path} 长度至少为 {min_length}")
        if (
            isinstance(max_length, int)
            and not isinstance(max_length, bool)
            and len(value) > max_length
        ):
            errors.append(f"{path} 长度最多为 {max_length}")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        if isinstance(minimum, (int, float)) and not isinstance(minimum, bool) and value < minimum:
            errors.append(f"{path} 不能小于 {minimum}")
        if isinstance(maximum, (int, float)) and not isinstance(maximum, bool) and value > maximum:
            errors.append(f"{path} 不能大于 {maximum}")


def schema_errors(value: Any, schema: dict[str, Any]) -> list[str]:
    """校验已解析的 JSON 值，返回错误列表；空列表表示通过。"""
    errors: list[str] = []
    _validate_instance(value, schema, schema, "$", errors)
    return errors


def _reject_constant(token: str) -> Any:
    raise ValueError(f"不支持的 JSON 常量: {token}")


def validate_structured_output(text: Any, schema: dict[str, Any]) -> StructuredValidationResult:
    """校验模型输出文本：必须是合法 JSON 且匹配 ``schema``。"""
    if not isinstance(text, str):
        return StructuredValidationResult(
            valid=False, errors=("模型输出不是字符串，无法解析为 JSON",)
        )
    try:
        data = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, TypeError) as exc:
        return StructuredValidationResult(valid=False, errors=(f"输出不是合法 JSON: {exc}",))
    errors = schema_errors(data, schema)
    if errors:
        return StructuredValidationResult(valid=False, data=data, errors=tuple(errors))
    return StructuredValidationResult(valid=True, data=data)


def openai_response_format(
    schema: dict[str, Any], *, name: str = "structured_output"
) -> dict[str, Any]:
    """构造 OpenAI ``response_format``（json_schema）请求参数。

    ``strict`` 固定为 ``False``，因为任意用户 schema 不一定满足 OpenAI strict
    模式的全部约束（所有字段 required、additionalProperties=false）；最终输出
    始终由本地内置校验器再次校验并按需重试。
    """
    validate_response_schema(schema)
    return {
        "type": "json_schema",
        "json_schema": {
            "name": name,
            "schema": schema,
            "strict": False,
        },
    }


def correction_instruction(errors: Sequence[str], schema: dict[str, Any]) -> str:
    """生成重试时追加给模型的纠正指令消息。"""
    details = "；".join(str(item) for item in errors[:5]) or "输出格式不符合要求"
    schema_text = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    return (
        "上一次输出不符合要求的 JSON Schema，请修正后重新输出。\n"
        f"校验错误：{details}\n"
        f"JSON Schema：{schema_text}\n"
        "只输出一个符合该 Schema 的合法 JSON 值，不要使用 Markdown 代码块，"
        "也不要添加解释或前后缀。"
    )


__all__ = [
    "DEFAULT_STRUCTURED_RETRIES",
    "MAX_RESPONSE_SCHEMA_BYTES",
    "MAX_STRUCTURED_RETRIES",
    "STRUCTURED_OUTPUT_INVALID_TEXT",
    "ResponseSchemaError",
    "StructuredValidationResult",
    "correction_instruction",
    "openai_response_format",
    "schema_errors",
    "validate_response_schema",
    "validate_structured_output",
]
