"""框架远程工具源测试：Tool Bridge REST 代理（唯一远程来源）。

覆盖两类链路：
- 假 Tool Bridge：注入 fake client / monkeypatch call_mcp_tool，精确验证协议细节
  （Bearer 头、60 秒缓存、401 与 502 分类、响应体校验、执行结果映射）；
- 真 Tool Bridge：用 conftest.live_server（Hub Server）+ 随机端口 Tool Bridge，不发外网请求。
"""

import httpx
import pytest
from agent_runtime import mcp_tools
from agent_runtime.framework.models import ToolSpec
from agent_runtime.framework.tools import RestMcpProxySource, ToolContext
from agent_runtime.mcp_tools import ToolAuthError, ToolProxyError
from tool_bridge.app import create_app as create_client_app

from tests.asgi_utils import live_server as run_live_server
from tests.conftest import login, register

DEAD_P1 = "http://127.0.0.1:1/mcp"


# ---------------------------------------------------------------------------
# 公共 fixture / 假件
# ---------------------------------------------------------------------------


@pytest.fixture
def second_server(live_server):
    """真Tool Bridge（FastAPI/ASGI），指向 live_server（真Hub Server）。"""
    with run_live_server(create_client_app(live_server + "/mcp")) as base_url:
        yield base_url


@pytest.fixture
def broken_second_server():
    """真Tool Bridge，但它背后的Hub Server不可达。"""
    with run_live_server(create_client_app(DEAD_P1)) as base_url:
        yield base_url


@pytest.fixture
async def token(client):
    await register(client, "frameworkremote")
    return (await login(client, "frameworkremote"))["access_token"]


def _ctx(tool_bridge_url="http://127.0.0.1:8002", token="tok", **kwargs):
    return ToolContext(
        token=token,
        tool_bridge_url=tool_bridge_url,
        user_id=1,
        session_id="sess-1",
        agent_name="general",
        **kwargs,
    )


class FakeResponse:
    """requests.Response 的最小替身：状态码 + JSON 体。"""

    def __init__(self, status_code=200, payload=None, json_error=False):
        self.status_code = status_code
        self._payload = payload
        self._json_error = json_error
        self.ok = 200 <= status_code < 300

    def json(self):
        if self._json_error:
            raise ValueError("not json")
        return self._payload


class FakeClient:
    """记录每次 GET，并按队列返回响应或抛异常（async 接口）。"""

    def __init__(self, *results):
        self._results = list(results)
        self.calls = []

    async def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "timeout": timeout})
        result = self._results.pop(0) if len(self._results) > 1 else self._results[0]
        if isinstance(result, Exception):
            raise result
        return result


TOOLS_PAYLOAD = [
    {
        "name": "create_order",
        "description": "创建订单",
        "inputSchema": {
            "type": "object",
            "properties": {"amount": {"type": "number"}},
            "required": ["amount"],
        },
    },
    {
        "name": "list_resumes",
        "description": "列出简历",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "delete_resume",
        "description": "删除简历",
        "inputSchema": {"type": "object", "properties": {"resume_id": {"type": "integer"}}},
    },
]


# ---------------------------------------------------------------------------
# RestMcpProxySource：假Tool Bridge
# ---------------------------------------------------------------------------


async def test_rest_source_discovers_and_converts_specs():
    client = FakeClient(FakeResponse(200, TOOLS_PAYLOAD))
    source = RestMcpProxySource(ttl=60, timeout=7, client=client)

    specs = await source.list_specs(_ctx(tool_bridge_url="http://p2.local:8002/", token="abc"))

    assert [s.name for s in specs] == ["create_order", "list_resumes", "delete_resume"]
    assert all(s.source == "mcp-rest" for s in specs)
    assert specs[0].parameters["properties"]["amount"] == {"type": "number"}
    # 只读工具不标记破坏性；delete_resume 按 D4 标记
    assert specs[0].destructive is False
    assert specs[2].destructive is True

    call = client.calls[0]
    assert call["url"] == "http://p2.local:8002/api/tools"
    assert call["headers"] == {"Authorization": "Bearer abc"}
    assert call["timeout"] == 7


async def test_rest_source_caches_by_origin_for_ttl():
    client = FakeClient(FakeResponse(200, TOOLS_PAYLOAD))
    source = RestMcpProxySource(ttl=60, client=client)

    await source.list_specs(_ctx(tool_bridge_url="http://p2.local:8002"))
    # 同一 origin 的尾斜杠 / 附带 /api 视为同一缓存键
    await source.list_specs(_ctx(tool_bridge_url="http://p2.local:8002/"))
    await source.list_specs(_ctx(tool_bridge_url="http://p2.local:8002/api"))

    assert len(client.calls) == 1

    # ttl=0 时缓存立即过期，应重新发现
    fresh_session = FakeClient(FakeResponse(200, TOOLS_PAYLOAD))
    expired = RestMcpProxySource(ttl=0, client=fresh_session)
    await expired.list_specs(_ctx())
    await expired.list_specs(_ctx())
    assert len(fresh_session.calls) == 2


async def test_rest_source_401_is_auth_error():
    source = RestMcpProxySource(client=FakeClient(FakeResponse(401, {"error": "unauthorized"})))
    with pytest.raises(ToolAuthError):
        await source.list_specs(_ctx())


async def test_rest_source_non_2xx_is_proxy_error_with_detail():
    source = RestMcpProxySource(
        client=FakeClient(FakeResponse(502, {"message": "连不上 MCP 服务"}))
    )
    with pytest.raises(ToolProxyError) as exc:
        await source.list_specs(_ctx())
    assert "HTTP 502" in str(exc.value)
    assert "连不上 MCP 服务" in str(exc.value)


async def test_rest_source_network_failure_is_proxy_error():
    source = RestMcpProxySource(client=FakeClient(httpx.ConnectError("boom")))
    with pytest.raises(ToolProxyError):
        await source.list_specs(_ctx())


@pytest.mark.parametrize(
    "payload, json_error",
    [
        ({"tools": []}, False),  # 不是 list
        ([{"description": "缺少 name"}], False),  # 元素缺 name
        ([{"name": "", "description": "空名"}], False),  # name 为空
        ([{"name": "x", "inputSchema": "bad"}], False),  # schema 不是对象
    ],
    ids=["not-list", "missing-name", "empty-name", "bad-schema"],
)
async def test_rest_source_malformed_payload_is_proxy_error(payload, json_error):
    source = RestMcpProxySource(client=FakeClient(FakeResponse(200, payload, json_error)))
    with pytest.raises(ToolProxyError):
        await source.list_specs(_ctx())


async def test_rest_source_non_json_body_is_proxy_error():
    source = RestMcpProxySource(client=FakeClient(FakeResponse(200, None, json_error=True)))
    with pytest.raises(ToolProxyError):
        await source.list_specs(_ctx())


async def test_rest_source_execute_success_uses_call_mcp_tool(monkeypatch):
    calls = []

    async def fake_call(name, arguments, token, url, **_kwargs):
        calls.append((name, arguments, token, url))
        return True, {"id": 1, "amount": 9.9}

    monkeypatch.setattr(mcp_tools, "call_mcp_tool", fake_call)
    source = RestMcpProxySource(client=FakeClient(FakeResponse(200, [])))
    spec = ToolSpec(name="create_order", description="", source="mcp-rest")

    result = await source.execute(
        spec, {"amount": 9.9}, _ctx(token="tok", tool_bridge_url="http://p2")
    )

    assert result.ok is True
    assert result.data == {"id": 1, "amount": 9.9}
    assert result.text.startswith('<untrusted_data source="mcp" trust="untrusted">')
    assert '{"id": 1, "amount": 9.9}' in result.text
    assert result.text.endswith("</untrusted_data>")
    assert calls == [("create_order", {"amount": 9.9}, "tok", "http://p2")]


async def test_rest_source_execute_business_failure_is_observation(monkeypatch):
    async def fake_call(*a, **k):
        return False, "订单不存在: 9"

    monkeypatch.setattr(mcp_tools, "call_mcp_tool", fake_call)
    source = RestMcpProxySource(client=FakeClient(FakeResponse(200, [])))
    spec = ToolSpec(name="query_order", description="", source="mcp-rest")

    result = await source.execute(spec, {"order_id": 9}, _ctx())

    assert result.ok is False
    assert result.text == "订单不存在: 9"
    assert result.data is None


@pytest.mark.parametrize("error", [ToolAuthError("401"), ToolProxyError("502")])
async def test_rest_source_execute_propagates_transport_errors(monkeypatch, error):
    async def boom(*a, **k):
        raise error

    monkeypatch.setattr(mcp_tools, "call_mcp_tool", boom)
    source = RestMcpProxySource(client=FakeClient(FakeResponse(200, [])))
    spec = ToolSpec(name="list_orders", description="", source="mcp-rest")

    with pytest.raises(type(error)) as exc:
        await source.execute(spec, {}, _ctx())
    assert exc.value is error  # 原样向上，不包装


# ---------------------------------------------------------------------------
# RestMcpProxySource：真Tool Bridge（Hub Server → Tool Bridge → agent 侧 source）
# ---------------------------------------------------------------------------


async def test_rest_source_real_project_two_discovers_and_executes(second_server, token):
    source = RestMcpProxySource()
    ctx = _ctx(tool_bridge_url=second_server, token=token)

    specs = await source.list_specs(ctx)
    names = {s.name for s in specs}
    assert {"create_order", "query_order", "list_orders", "save_resume"} <= names
    assert all(s.source == "mcp-rest" for s in specs)
    assert next(s for s in specs if s.name == "delete_resume").destructive is True

    created = await source.execute(
        next(s for s in specs if s.name == "create_order"),
        {"amount": 12.5},
        ctx,
    )
    assert created.ok is True
    assert created.data["amount"] == 12.5

    failed = await source.execute(
        next(s for s in specs if s.name == "query_order"),
        {"order_id": 99999},
        ctx,
    )
    assert failed.ok is False
    assert "订单不存在" in failed.text


async def test_rest_source_real_project_two_bad_token(second_server):
    source = RestMcpProxySource()
    with pytest.raises(ToolAuthError):
        await source.list_specs(_ctx(tool_bridge_url=second_server, token="garbage"))


async def test_rest_source_real_project_one_down(broken_second_server, token):
    source = RestMcpProxySource()
    with pytest.raises(ToolProxyError):
        await source.list_specs(_ctx(tool_bridge_url=broken_second_server, token=token))


# ---------------------------------------------------------------------------
# RestMcpProxySource：真实 agent 端到端（Hub Server + Tool Bridge真跑）
# ---------------------------------------------------------------------------


async def test_rest_source_through_resolved_tools(second_server, token):
    """经 resolve_tools 的 allow/deny 过滤后仍能执行，证明与绑定层兼容。"""
    from agent_runtime.framework.models import ToolBinding
    from agent_runtime.framework.tools import resolve_tools

    binding = ToolBinding(
        sources=(RestMcpProxySource(),),
        deny=frozenset({"delete_resume"}),
    )
    ctx = _ctx(tool_bridge_url=second_server, token=token)

    resolved = await resolve_tools(binding, ctx)

    assert resolved.has("create_order")
    assert not resolved.has("delete_resume")
    result = await resolved.execute("create_order", {"amount": 3.5}, ctx)
    assert result.ok is True and result.data["amount"] == 3.5
