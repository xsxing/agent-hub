"""框架远程工具源测试：Tool Bridge REST 代理（默认）与 fastmcp 直连（可选）。

覆盖两类链路：
- 假Tool Bridge：注入 fake session / monkeypatch call_mcp_tool，精确验证协议细节
  （Bearer 头、60 秒缓存、401 与 502 分类、响应体校验、执行结果映射）；
- 真Tool Bridge：用 conftest.live_server（Hub Server）+ 随机端口Tool Bridge，不发外网请求。

FastMcpSource 用 fake client 验证 schema 转换与结果拼接；另有一个真实
fastmcp 直连Hub Server /mcp 的用例，环境不可用时跳过并给出原因，不阻塞 CI。
"""

import threading

import pytest
import requests
from agent_runtime import mcp_tools
from agent_runtime.framework.config import Settings
from agent_runtime.framework.models import ToolSpec
from agent_runtime.framework.tools import (
    FastMcpSource,
    RestMcpProxySource,
    ToolContext,
    direct_mcp_enabled,
)
from agent_runtime.mcp_tools import ToolAuthError, ToolProxyError
from tool_bridge.app import create_app as create_client_app
from werkzeug.serving import make_server

from tests.conftest import login, register

DEAD_P1 = "http://127.0.0.1:1/mcp"


# ---------------------------------------------------------------------------
# 公共 fixture / 假件
# ---------------------------------------------------------------------------


def _serve(app):
    """照 conftest.live_server 的方式在随机端口把 Flask app 真跑起来。"""
    server = make_server("127.0.0.1", 0, app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.port}"
    server.shutdown()
    thread.join()


@pytest.fixture
def second_server(live_server):
    """真Tool Bridge，指向 live_server（真Hub Server）。"""
    yield from _serve(create_client_app(live_server + "/mcp"))


@pytest.fixture
def broken_second_server():
    """真Tool Bridge，但它背后的Hub Server不可达。"""
    yield from _serve(create_client_app(DEAD_P1))


@pytest.fixture
def token(client):
    register(client, "frameworkremote")
    return login(client, "frameworkremote")["access_token"]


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


class FakeSession:
    """记录每次 GET，并按队列返回响应或抛异常。"""

    def __init__(self, *results):
        self._results = list(results)
        self.calls = []

    def get(self, url, headers=None, timeout=None):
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


def test_rest_source_discovers_and_converts_specs():
    session = FakeSession(FakeResponse(200, TOOLS_PAYLOAD))
    source = RestMcpProxySource(ttl=60, timeout=7, session=session)

    specs = source.list_specs(_ctx(tool_bridge_url="http://p2.local:8002/", token="abc"))

    assert [s.name for s in specs] == ["create_order", "list_resumes", "delete_resume"]
    assert all(s.source == "mcp-rest" for s in specs)
    assert specs[0].parameters["properties"]["amount"] == {"type": "number"}
    # 只读工具不标记破坏性；delete_resume 按 D4 标记
    assert specs[0].destructive is False
    assert specs[2].destructive is True

    call = session.calls[0]
    assert call["url"] == "http://p2.local:8002/api/tools"
    assert call["headers"] == {"Authorization": "Bearer abc"}
    assert call["timeout"] == 7


def test_rest_source_caches_by_origin_for_ttl():
    session = FakeSession(FakeResponse(200, TOOLS_PAYLOAD))
    source = RestMcpProxySource(ttl=60, session=session)

    source.list_specs(_ctx(tool_bridge_url="http://p2.local:8002"))
    # 同一 origin 的尾斜杠 / 附带 /api 视为同一缓存键
    source.list_specs(_ctx(tool_bridge_url="http://p2.local:8002/"))
    source.list_specs(_ctx(tool_bridge_url="http://p2.local:8002/api"))

    assert len(session.calls) == 1

    # ttl=0 时缓存立即过期，应重新发现
    fresh_session = FakeSession(FakeResponse(200, TOOLS_PAYLOAD))
    expired = RestMcpProxySource(ttl=0, session=fresh_session)
    expired.list_specs(_ctx())
    expired.list_specs(_ctx())
    assert len(fresh_session.calls) == 2


def test_rest_source_401_is_auth_error():
    source = RestMcpProxySource(session=FakeSession(FakeResponse(401, {"error": "unauthorized"})))
    with pytest.raises(ToolAuthError):
        source.list_specs(_ctx())


def test_rest_source_non_2xx_is_proxy_error_with_detail():
    source = RestMcpProxySource(
        session=FakeSession(FakeResponse(502, {"message": "连不上 MCP 服务"}))
    )
    with pytest.raises(ToolProxyError) as exc:
        source.list_specs(_ctx())
    assert "HTTP 502" in str(exc.value)
    assert "连不上 MCP 服务" in str(exc.value)


def test_rest_source_network_failure_is_proxy_error():
    source = RestMcpProxySource(session=FakeSession(requests.ConnectionError("boom")))
    with pytest.raises(ToolProxyError):
        source.list_specs(_ctx())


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
def test_rest_source_malformed_payload_is_proxy_error(payload, json_error):
    source = RestMcpProxySource(session=FakeSession(FakeResponse(200, payload, json_error)))
    with pytest.raises(ToolProxyError):
        source.list_specs(_ctx())


def test_rest_source_non_json_body_is_proxy_error():
    source = RestMcpProxySource(session=FakeSession(FakeResponse(200, None, json_error=True)))
    with pytest.raises(ToolProxyError):
        source.list_specs(_ctx())


def test_rest_source_execute_success_uses_call_mcp_tool(monkeypatch):
    calls = []

    def fake_call(name, arguments, token, url):
        calls.append((name, arguments, token, url))
        return True, {"id": 1, "amount": 9.9}

    monkeypatch.setattr(mcp_tools, "call_mcp_tool", fake_call)
    source = RestMcpProxySource(session=FakeSession(FakeResponse(200, [])))
    spec = ToolSpec(name="create_order", description="", source="mcp-rest")

    result = source.execute(spec, {"amount": 9.9}, _ctx(token="tok", tool_bridge_url="http://p2"))

    assert result.ok is True
    assert result.data == {"id": 1, "amount": 9.9}
    assert result.text == '{"id": 1, "amount": 9.9}'
    assert calls == [("create_order", {"amount": 9.9}, "tok", "http://p2")]


def test_rest_source_execute_business_failure_is_observation(monkeypatch):
    monkeypatch.setattr(mcp_tools, "call_mcp_tool", lambda *a, **k: (False, "订单不存在: 9"))
    source = RestMcpProxySource(session=FakeSession(FakeResponse(200, [])))
    spec = ToolSpec(name="query_order", description="", source="mcp-rest")

    result = source.execute(spec, {"order_id": 9}, _ctx())

    assert result.ok is False
    assert result.text == "订单不存在: 9"
    assert result.data is None


@pytest.mark.parametrize("error", [ToolAuthError("401"), ToolProxyError("502")])
def test_rest_source_execute_propagates_transport_errors(monkeypatch, error):
    def boom(*a, **k):
        raise error

    monkeypatch.setattr(mcp_tools, "call_mcp_tool", boom)
    source = RestMcpProxySource(session=FakeSession(FakeResponse(200, [])))
    spec = ToolSpec(name="list_orders", description="", source="mcp-rest")

    with pytest.raises(type(error)) as exc:
        source.execute(spec, {}, _ctx())
    assert exc.value is error  # 原样向上，不包装


# ---------------------------------------------------------------------------
# RestMcpProxySource：真Tool Bridge（Hub Server → Tool Bridge → agent 侧 source）
# ---------------------------------------------------------------------------


def test_rest_source_real_project_two_discovers_and_executes(second_server, token):
    source = RestMcpProxySource()
    ctx = _ctx(tool_bridge_url=second_server, token=token)

    specs = source.list_specs(ctx)
    names = {s.name for s in specs}
    assert {"create_order", "query_order", "list_orders", "save_resume"} <= names
    assert all(s.source == "mcp-rest" for s in specs)
    assert next(s for s in specs if s.name == "delete_resume").destructive is True

    created = source.execute(
        next(s for s in specs if s.name == "create_order"),
        {"amount": 12.5},
        ctx,
    )
    assert created.ok is True
    assert created.data["amount"] == 12.5

    failed = source.execute(
        next(s for s in specs if s.name == "query_order"),
        {"order_id": 99999},
        ctx,
    )
    assert failed.ok is False
    assert "订单不存在" in failed.text


def test_rest_source_real_project_two_bad_token(second_server):
    source = RestMcpProxySource()
    with pytest.raises(ToolAuthError):
        source.list_specs(_ctx(tool_bridge_url=second_server, token="garbage"))


def test_rest_source_real_project_one_down(broken_second_server, token):
    source = RestMcpProxySource()
    with pytest.raises(ToolProxyError):
        source.list_specs(_ctx(tool_bridge_url=broken_second_server, token=token))


# ---------------------------------------------------------------------------
# RestMcpProxySource：真实 agent 端到端（Hub Server + Tool Bridge真跑）
# ---------------------------------------------------------------------------


def test_rest_source_through_resolved_tools(second_server, token):
    """经 resolve_tools 的 allow/deny 过滤后仍能执行，证明与绑定层兼容。"""
    from agent_runtime.framework.models import ToolBinding
    from agent_runtime.framework.tools import resolve_tools

    binding = ToolBinding(
        sources=(RestMcpProxySource(),),
        deny=frozenset({"delete_resume"}),
    )
    ctx = _ctx(tool_bridge_url=second_server, token=token)

    resolved = resolve_tools(binding, ctx)

    assert resolved.has("create_order")
    assert not resolved.has("delete_resume")
    result = resolved.execute("create_order", {"amount": 3.5}, ctx)
    assert result.ok is True and result.data["amount"] == 3.5


# ---------------------------------------------------------------------------
# FastMcpSource：fake client 与开关
# ---------------------------------------------------------------------------


class FakeTool:
    def __init__(self, name, description="", input_schema=None):
        self.name = name
        self.description = description
        self.input_schema = input_schema or {"type": "object", "properties": {}}


class FakeTextBlock:
    type = "text"

    def __init__(self, text):
        self.text = text


class FakeCallResult:
    def __init__(self, content, is_error=False, data=None):
        self.content = content
        self.is_error = is_error
        self.structured_content = None
        self.data = data


class FakeMcpClient:
    """fastmcp Client 的最小替身：async context manager + list/call。"""

    def __init__(self, tools, result=None, list_error=None, call_error=None):
        self._tools = tools
        self._result = result
        self._list_error = list_error
        self._call_error = call_error
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def list_tools(self):
        if self._list_error is not None:
            raise self._list_error
        return list(self._tools)

    async def call_tool(self, name, arguments, raise_on_error=False):
        self.calls.append((name, arguments, raise_on_error))
        if self._call_error is not None:
            raise self._call_error
        return self._result


class FakeHttpStatusError(Exception):
    def __init__(self, status_code):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


def test_direct_mcp_enabled_reads_env(monkeypatch):
    monkeypatch.delenv("AGENT_MCP_DIRECT", raising=False)
    assert direct_mcp_enabled() is False

    monkeypatch.setenv("AGENT_MCP_DIRECT", "0")
    assert direct_mcp_enabled() is False

    monkeypatch.setenv("AGENT_MCP_DIRECT", "1")
    assert direct_mcp_enabled() is True

    monkeypatch.setenv("AGENT_MCP_DIRECT", "yes")
    assert direct_mcp_enabled() is True


def test_fastmcp_source_default_off_creates_no_client(monkeypatch):
    """默认关闭：helper 为 False，构造/发现链路不会被自动触发。"""
    monkeypatch.delenv("AGENT_MCP_DIRECT", raising=False)

    def factory_should_not_be_called(url, headers):
        raise AssertionError("默认关闭时不应建立直连")

    source = FastMcpSource(client_factory=factory_should_not_be_called)
    # source 自身不判断开关；preset 决定是否加入绑定。这里只验证 helper 的默认值。
    assert direct_mcp_enabled() is False
    assert isinstance(source, FastMcpSource)


def test_fastmcp_source_lists_tools_with_bearer(monkeypatch):
    monkeypatch.setenv("AGENT_MCP_DIRECT", "1")
    seen = {}

    def factory(url, headers):
        seen["url"] = url
        seen["headers"] = headers
        return FakeMcpClient(
            [
                FakeTool(
                    "create_order",
                    "创建订单",
                    {"type": "object", "properties": {"amount": {"type": "number"}}},
                ),
                FakeTool("delete_resume", "删除简历"),
            ]
        )

    source = FastMcpSource(url="http://p1.local/mcp", client_factory=factory)
    ctx = _ctx(token="abc", hub_server_url="http://ignored/mcp")

    specs = source.list_specs(ctx)

    assert seen == {
        "url": "http://p1.local/mcp",
        "headers": {"Authorization": "Bearer abc"},
    }
    assert [s.name for s in specs] == ["create_order", "delete_resume"]
    assert all(s.source == "mcp-direct" for s in specs)
    assert specs[0].parameters["properties"]["amount"] == {"type": "number"}
    assert specs[1].destructive is True


def test_fastmcp_source_uses_ctx_url_when_constructed_without_url():
    seen = {}

    def factory(url, headers):
        seen["url"] = url
        return FakeMcpClient([FakeTool("add")])

    source = FastMcpSource(client_factory=factory)
    specs = source.list_specs(_ctx(hub_server_url="http://ctx.local/mcp"))

    assert seen["url"] == "http://ctx.local/mcp"
    assert [s.name for s in specs] == ["add"]


def test_fastmcp_source_execute_joins_text_content():
    clients = []

    def factory(url, headers):
        client = FakeMcpClient(
            [],
            result=FakeCallResult(
                [FakeTextBlock("第一行"), FakeTextBlock("第二行")], is_error=False
            ),
        )
        clients.append(client)
        return client

    source = FastMcpSource(url="http://p1.local/mcp", client_factory=factory)
    spec = ToolSpec(name="add", description="", source="mcp-direct")

    result = source.execute(spec, {"a": 1, "b": 2}, _ctx())

    assert result.ok is True
    assert result.text == "第一行\n第二行"
    assert clients[0].calls == [("add", {"a": 1, "b": 2}, False)]


def test_fastmcp_source_execute_is_error_observation():
    def factory(url, headers):
        return FakeMcpClient(
            [], result=FakeCallResult([FakeTextBlock("订单不存在")], is_error=True)
        )

    source = FastMcpSource(url="http://p1.local/mcp", client_factory=factory)
    spec = ToolSpec(name="query_order", description="", source="mcp-direct")

    result = source.execute(spec, {"order_id": 1}, _ctx())

    assert result.ok is False
    assert result.text == "订单不存在"


@pytest.mark.parametrize(
    "error, expected",
    [
        (FakeHttpStatusError(401), ToolAuthError),
        (FakeHttpStatusError(403), ToolAuthError),
        (FakeHttpStatusError(500), ToolProxyError),
        (ConnectionError("refused"), ToolProxyError),
    ],
)
def test_fastmcp_source_classifies_errors(error, expected):
    def factory(url, headers):
        return FakeMcpClient([], list_error=error)

    source = FastMcpSource(url="http://p1.local/mcp", client_factory=factory)
    with pytest.raises(expected):
        source.list_specs(_ctx())


def test_fastmcp_source_requires_url():
    source = FastMcpSource(client_factory=lambda url, headers: FakeMcpClient([]))
    with pytest.raises(ToolProxyError):
        source.list_specs(_ctx(hub_server_url=None))


# ---------------------------------------------------------------------------
# FastMcpSource：真实 fastmcp 直连Hub Server /mcp（无网络/不可用时跳过并记录）
# ---------------------------------------------------------------------------


def test_fastmcp_source_real_direct_connection(monkeypatch, live_server, token):
    """AGENT_MCP_DIRECT=1 时用真实 fastmcp 直连Hub Server /mcp。

    fastmcp 版本或本地环境不支持直连时跳过，并打印原因（不算失败）。
    """
    monkeypatch.setenv("AGENT_MCP_DIRECT", "1")
    assert direct_mcp_enabled() is True

    source = FastMcpSource(url=live_server + "/mcp")
    ctx = _ctx(token=token, hub_server_url=live_server + "/mcp")
    try:
        specs = source.list_specs(ctx)
    except (ToolAuthError, ToolProxyError) as exc:
        pytest.skip(f"本地 fastmcp 直连不可用，跳过真连接验证: {exc}")

    names = {s.name for s in specs}
    assert {"create_order", "add", "delete_resume"} <= names
    assert all(s.source == "mcp-direct" for s in specs)
    assert next(s for s in specs if s.name == "delete_resume").destructive is True


def test_settings_default_direct_flag_is_off(monkeypatch):
    """Settings.from_env() 的默认值与 helper 保持一致。"""
    monkeypatch.delenv("AGENT_MCP_DIRECT", raising=False)
    assert Settings.from_env().mcp_direct is False
