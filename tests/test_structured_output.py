"""结构化输出校验器（内置 JSON Schema 子集）的单元测试。"""

import pytest
from agent_runtime.framework.structured_output import (
    MAX_RESPONSE_SCHEMA_BYTES,
    ResponseSchemaError,
    correction_instruction,
    openai_response_format,
    schema_errors,
    validate_response_schema,
    validate_structured_output,
)


def _schema():
    return {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "age": {"type": "integer", "minimum": 0},
            "tags": {"type": "array", "items": {"type": "string"}},
            "status": {"enum": ["ok", "error"]},
        },
        "required": ["name"],
        "additionalProperties": False,
    }


def test_validate_response_schema_accepts_object_schema():
    validate_response_schema(_schema())


@pytest.mark.parametrize(
    "schema",
    [
        "not-a-dict",
        {},
        {"type": "bogus"},
        {"type": []},
        {"properties": []},
        {"properties": {"a": "nope"}},
        {"properties": {"a": {}}},
        {"required": "name"},
        {"items": 3},
        {"additionalProperties": "no"},
        {"enum": []},
        {"$ref": "http://example.com/schema.json"},
    ],
)
def test_validate_response_schema_rejects_invalid_schema(schema):
    with pytest.raises(ResponseSchemaError):
        validate_response_schema(schema)


def test_validate_response_schema_rejects_oversize_schema():
    big = {
        "type": "object",
        "description": "x" * (MAX_RESPONSE_SCHEMA_BYTES + 10),
    }
    with pytest.raises(ResponseSchemaError) as info:
        validate_response_schema(big)
    assert "8KB" in str(info.value) or str(MAX_RESPONSE_SCHEMA_BYTES) in str(info.value)


def test_schema_validator_accepts_valid_value():
    value = {"name": "Alice", "age": 30, "tags": ["a"], "status": "ok"}
    assert schema_errors(value, _schema()) == []


def test_schema_validator_reports_types_required_and_extra():
    errors = schema_errors(
        {"age": "thirty", "tags": [1], "status": "weird", "extra": True}, _schema()
    )
    joined = " | ".join(errors)
    assert "$.name 为必填字段" in joined
    assert "$.age 类型应为 integer" in joined
    assert "$.tags[0] 类型应为 string" in joined
    assert "$.status 不在允许的枚举值中" in joined
    assert "不允许额外字段 'extra'" in joined


def test_schema_validator_handles_nested_objects_and_arrays():
    schema = {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"id": {"type": "integer"}},
                    "required": ["id"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["items"],
    }
    assert schema_errors({"items": [{"id": 1}, {"id": 2}]}, schema) == []
    errors = schema_errors({"items": [{"id": "1", "x": 2}]}, schema)
    assert any("$.items[0].id" in error for error in errors)
    assert any("额外字段 'x'" in error for error in errors)


def test_schema_validator_bool_is_not_integer_or_number():
    schema = {"type": "object", "properties": {"n": {"type": "integer"}}}
    assert schema_errors({"n": True}, schema)
    schema = {"type": "object", "properties": {"n": {"type": "number"}}}
    assert schema_errors({"n": True}, schema)


def test_schema_validator_supports_additional_properties_schema_and_refs():
    schema = {
        "type": "object",
        "properties": {
            "meta": {"$ref": "#/$defs/meta"},
            "count": {"type": "integer"},
        },
        "additionalProperties": {"type": "string"},
        "$defs": {"meta": {"type": "object", "properties": {"k": {"type": "string"}}}},
    }
    assert schema_errors({"meta": {"k": "v"}, "count": 1, "note": "ok"}, schema) == []
    errors = schema_errors({"meta": {"k": 1}, "note": 3}, schema)
    assert any("$.meta.k" in error for error in errors)
    assert any("$.note" in error for error in errors)


def test_validate_structured_output_parses_json_and_reports_invalid_json():
    result = validate_structured_output('{"name": "Alice"}', _schema())
    assert result.valid is True
    assert result.data == {"name": "Alice"}

    invalid = validate_structured_output('```json\n{"name": "Alice"}\n```', _schema())
    assert invalid.valid is False
    assert "不是合法 JSON" in invalid.errors[0]

    mismatch = validate_structured_output('{"name": 1}', _schema())
    assert mismatch.valid is False
    assert any("$.name" in error for error in mismatch.errors)


def test_openai_response_format_shape():
    fmt = openai_response_format(_schema())
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["name"] == "structured_output"
    assert fmt["json_schema"]["schema"] == _schema()
    assert fmt["json_schema"]["strict"] is False


def test_correction_instruction_includes_errors_and_schema():
    text = correction_instruction(["$.name 为必填字段"], _schema())
    assert "$.name 为必填字段" in text
    assert "JSON Schema" in text
    assert "不要使用 Markdown 代码块" in text
