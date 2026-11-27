import pytest

from mcp_server import tools
from mcp_server.tools import ToolError, TOOLS, call_tool, tool


def test_shipped_tools_have_schema_from_type_hints():
    assert TOOLS["query_order"]["inputSchema"] == {
        "type": "object",
        "properties": {"order_id": {"type": "integer"}},
        "required": ["order_id"],
    }
    assert TOOLS["create_order"]["inputSchema"]["required"] == ["amount"]
    assert TOOLS["list_orders"]["inputSchema"]["properties"]["status"] == {"type": "string"}
    assert TOOLS["add"]["inputSchema"]["properties"] == {"a": {"type": "number"}, "b": {"type": "number"}}


def test_registering_a_tool():
    @tool(description="示例")
    def sample(tags: list[str], limit: int = 5) -> dict:
        return {}

    try:
        assert TOOLS["sample"]["description"] == "示例"
        assert TOOLS["sample"]["inputSchema"] == {
            "type": "object",
            "properties": {"tags": {"type": "array"}, "limit": {"type": "integer"}},
            "required": ["tags"],
        }
    finally:
        TOOLS.pop("sample")


def test_unsupported_parameter_type_is_rejected():
    with pytest.raises(TypeError):
        @tool(description="不支持可选类型")
        def broken(value: "int | None"):
            return value


def test_call_tool_reports_failures_as_text():
    text, is_error = call_tool("no-such-tool", {})
    assert is_error and "Unknown tool" in text

    @tool(description="会失败")
    def failing() -> dict:
        raise ToolError("业务失败")

    @tool(description="会崩溃")
    def crashing() -> dict:
        raise KeyError("boom")

    try:
        assert call_tool("failing", {}) == ("业务失败", True)
        text, is_error = call_tool("crashing", {})
        assert is_error and "KeyError" in text
        assert call_tool("add", {"a": 1.5, "b": 2}) == ("3.5", False)
        missing, is_error = call_tool("add", {"a": 1})
        assert is_error and "TypeError" in missing
    finally:
        for name in ("failing", "crashing"):
            TOOLS.pop(name)
