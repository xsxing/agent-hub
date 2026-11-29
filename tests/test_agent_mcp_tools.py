"""Tool Bridge REST 工具代理与简历转发端点测试。

真实链路：agent test client → call_mcp_tool → 真实运行的Tool Bridge（随机端口）
→ 真实运行的Hub Server（conftest.live_server）→ 原路返回，全程不发真实外网请求。
401 映射这一支无法用真实链路构造（对Hub Server有效的令牌对Tool Bridge同样有效），
用 monkeypatch 让 call_mcp_tool 抛 ToolAuthError，单测 app 层的错误映射。
"""

import threading

import pytest
import requests
from agent_runtime import mcp_tools
from agent_runtime.app import create_app
from agent_runtime.mcp_tools import (
    ToolAuthError,
    ToolProxyError,
    call_mcp_tool,
    resume_tool_definitions,
)
from tool_bridge.app import create_app as create_client_app
from werkzeug.serving import make_server

from tests.conftest import login, register

DEAD_P1 = "http://127.0.0.1:1/mcp"  # 没有服务在监听的端口（Hub Server不可达）
DEAD_P2 = "http://127.0.0.1:1"  # Tool Bridge不可达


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
    """Tool Bridge真跑起来，指向 live_server（Hub Server）。"""
    yield from _serve(create_client_app(live_server + "/mcp"))


@pytest.fixture
def broken_second_server():
    """Tool Bridge真跑起来，但它指向的Hub Server不可达（转发会拿到 502）。"""
    yield from _serve(create_client_app(DEAD_P1))


@pytest.fixture
def token(client):
    register(client, "proxyuser")
    return login(client, "proxyuser")["access_token"]


def _fake_deepseek():
    return lambda messages, tools=None, temperature=0.3: ("ok", [])


@pytest.fixture
def agent_app_with_p2(monkeypatch, live_server, agent_database_url, second_server):
    """agent 服务指向真跑起来的Tool Bridge（背后是Hub Server），DeepSeek 用假实现。"""
    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    return create_app(mcp_url=second_server, deepseek=_fake_deepseek())


@pytest.fixture
def agent_app_with_broken_p2(monkeypatch, live_server, agent_database_url, broken_second_server):
    """agent 服务指向"背后的Hub Server不可达"的Tool Bridge。"""
    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    return create_app(mcp_url=broken_second_server, deepseek=_fake_deepseek())


# —— call_mcp_tool：先用Hub Server现有的订单工具验证通用代理 ——


def test_call_mcp_tool_roundtrip(second_server, token):
    ok, created = call_mcp_tool("create_order", {"amount": 9.9}, token, second_server)
    assert ok is True
    assert created["id"] > 0 and created["amount"] == 9.9 and created["status"] == "pending"

    ok, found = call_mcp_tool("query_order", {"order_id": created["id"]}, token, second_server)
    assert ok is True
    assert found["id"] == created["id"]

    ok, listed = call_mcp_tool("list_orders", {}, token, second_server)
    assert ok is True
    assert [o["id"] for o in listed] == [created["id"]]


def test_call_mcp_tool_business_failure(second_server, token):
    """success:false 不抛异常，返回 (False, Hub Server的错误文本)。"""
    ok, error = call_mcp_tool("query_order", {"order_id": 99999}, token, second_server)
    assert ok is False
    assert error == "订单不存在: 99999"


def test_call_mcp_tool_project_two_down(second_server, token):
    """Tool Bridge不可达：抛 ToolProxyError（app 层转 502）。"""
    with pytest.raises(ToolProxyError):
        call_mcp_tool("list_orders", {}, token, DEAD_P2)


def test_call_mcp_tool_project_one_down(broken_second_server, token):
    """Tool Bridge在跑但Hub Server不可达：Tool Bridge回 502，代理同样抛 ToolProxyError。"""
    with pytest.raises(ToolProxyError):
        call_mcp_tool("list_orders", {}, token, broken_second_server)


def test_call_mcp_tool_bad_token(second_server):
    """无效令牌被Tool Bridge拒绝（401）：抛 ToolAuthError 而非 ToolProxyError。"""
    with pytest.raises(ToolAuthError):
        call_mcp_tool("list_orders", {}, "garbage", second_server)


# —— 防御性解析：Tool Bridge回 2xx 但响应体不是可用的 JSON 对象 ——
#
# 真实Tool Bridge永远用 jsonify 回 JSON 对象，下面三类响应只能来自行为异常的
# 中间层（如把请求重定向到 HTML 页的反向代理），真实链路构造不出来，
# 所以这里 stub 掉 call_mcp_tool 依赖的 requests.post，单测防御分支。
# 按全局约束，凡是不是可用的Tool Bridge响应都必须归一为 ToolProxyError
# （app 层转 502 mcp_unavailable），而不是裸的 JSONDecodeError /
# AttributeError 漏成未文档化的 500。


@pytest.fixture
def fake_p2_post(monkeypatch):
    """把 agent_runtime.mcp_tools 用的 requests.post 换成返回预设假 Response 的实现。"""

    def _install(text, status_code=200, content_type="application/json"):
        response = requests.Response()
        response.status_code = status_code
        response.encoding = "utf-8"
        response._content = text.encode("utf-8")
        response.headers["Content-Type"] = content_type
        monkeypatch.setattr(
            mcp_tools.requests, "post", lambda url, json=None, headers=None, timeout=None: response
        )
        return response

    return _install


@pytest.mark.parametrize(
    "text, content_type",
    [
        ("<html>网关错误</html>", "text/html"),  # 非 JSON：如中间层重定向到 HTML 页
        ("[]", "application/json"),  # 合法 JSON 但不是对象
        ('"x"', "application/json"),  # 合法 JSON 但不是对象
    ],
    ids=["non-json-body", "json-array", "json-string"],
)
def test_call_mcp_tool_unusable_body_raises_toolproxyerror(fake_p2_post, text, content_type):
    """2xx 但响应体不可用：抛 ToolProxyError，而非裸 JSONDecodeError / AttributeError。"""
    fake_p2_post(text, content_type=content_type)
    with pytest.raises(ToolProxyError):
        call_mcp_tool("list_orders", {}, "token", "http://127.0.0.1:1")


# —— resume_tool_definitions：给 DeepSeek 的 tools 参数 ——


def test_tool_definitions_shape():
    tools = resume_tool_definitions()
    assert [t["type"] for t in tools] == ["function", "function"]
    save, listing = tools[0]["function"], tools[1]["function"]
    assert [save["name"], listing["name"]] == ["save_resume", "list_resumes"]
    assert save["description"] and listing["description"]

    assert save["parameters"]["type"] == "object"
    assert set(save["parameters"]["properties"]) == {"title", "content"}
    assert save["parameters"]["properties"]["title"]["type"] == "string"
    assert save["parameters"]["properties"]["content"]["type"] == "string"
    assert save["parameters"]["required"] == ["title", "content"]

    assert listing["parameters"]["properties"]["limit"]["type"] == "integer"
    assert listing["parameters"]["required"] == []


# —— 简历转发 REST 端点（依赖Hub Server的简历工具，Task 1 分支合并前为红）——


def test_resume_rest_endpoints(agent_app_with_p2, second_server, token):
    """存（经代理）→ 列/取（REST）→ 删（REST）→ 再取报不存在。"""
    ok, saved = call_mcp_tool(
        "save_resume", {"title": "我的简历", "content": "# 张三的简历"}, token, second_server
    )
    assert ok is True
    resume_id = saved["id"]
    auth = {"Authorization": f"Bearer {token}"}
    client = agent_app_with_p2.test_client()

    listed = client.get("/api/resume/list", headers=auth)
    assert listed.status_code == 200
    body = listed.get_json()
    assert body["success"] is True
    assert [r["title"] for r in body["data"]] == ["我的简历"]

    got = client.get(f"/api/resume/{resume_id}", headers=auth)
    assert got.status_code == 200
    assert got.get_json()["success"] is True
    assert got.get_json()["data"]["content"] == "# 张三的简历"

    deleted = client.delete(f"/api/resume/{resume_id}", headers=auth)
    assert deleted.status_code == 200
    assert deleted.get_json()["success"] is True

    gone = client.get(f"/api/resume/{resume_id}", headers=auth)
    assert gone.status_code == 200
    assert gone.get_json()["success"] is False
    assert "不存在" in gone.get_json()["error"]


def test_resume_rest_delete_missing(agent_app_with_p2, token):
    """删除不存在的简历：业务失败 → 200 + success:false，错误文本原样透传。"""
    response = agent_app_with_p2.test_client().delete(
        "/api/resume/99999", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200
    body = response.get_json()
    assert body["success"] is False
    assert "不存在" in body["error"]


@pytest.mark.parametrize("limit", ["0", "-1", "abc", "1.5"])
def test_resume_list_invalid_limit_400(agent_app_with_p2, token, limit):
    response = agent_app_with_p2.test_client().get(
        f"/api/resume/list?limit={limit}", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_request"


def test_resume_list_p2_unreachable_502(agent_app_with_broken_p2, token):
    """Tool Bridge在跑但它背后的Hub Server不可达：ToolProxyError → 502 mcp_unavailable。"""
    response = agent_app_with_broken_p2.test_client().get(
        "/api/resume/list", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "mcp_unavailable"
    assert body["message"]


def test_resume_endpoint_401_mapping(agent_app_with_p2, token, monkeypatch):
    """ToolAuthError → 401 {"error": "unauthorized", "message": ...}。"""

    def refuse(name, arguments, tok, mcp_url):
        raise ToolAuthError("Tool Bridge拒绝了该令牌")

    monkeypatch.setattr(mcp_tools, "call_mcp_tool", refuse)
    response = agent_app_with_p2.test_client().get(
        "/api/resume/list", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 401
    body = response.get_json()
    assert body["error"] == "unauthorized"
    assert body["message"]


def test_resume_list_p2_garbage_body_502(agent_app_with_p2, token, fake_p2_post):
    """Tool Bridge回 2xx 但响应体不是 JSON 对象：经 errorhandler 转 502 mcp_unavailable。"""
    fake_p2_post("<html>网关错误</html>", content_type="text/html")
    response = agent_app_with_p2.test_client().get(
        "/api/resume/list", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 502
    body = response.get_json()
    assert body["error"] == "mcp_unavailable"
    assert body["message"]


def test_proxy_error_includes_upstream_message(monkeypatch):
    """502 时要带出Tool Bridge的 message，页面/日志才能定位根因。"""

    class FakeResponse:
        status_code = 502
        ok = False

        def json(self):
            return {
                "error": "mcp_unavailable",
                "message": "连不上 MCP 服务 http://127.0.0.1:8001/mcp: ProxyError",
            }

    monkeypatch.setattr(mcp_tools.requests, "post", lambda *a, **k: FakeResponse())

    with pytest.raises(ToolProxyError) as exc:
        call_mcp_tool("list_resumes", {}, "token", "http://127.0.0.1:8002")

    assert "连不上 MCP 服务" in str(exc.value)
