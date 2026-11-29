"""安全加固：agent 服务的 CORS 白名单 + Hub Server简历工具的原样存取契约。

- CORS：只放行前端开发服务器的两个来源（http://localhost:5173 与
  http://127.0.0.1:5173），其他来源不返回任何 CORS 头；部署时前后端同源
  （nginx 反代），CORS 仅为 dev server 存在。预检请求不带 Authorization，
  必须由 CORS 层应答而不能被鉴权钩子挡成 401。
- 简历：后端只负责原样存取，不替 LLM 输出做消毒——渲染 Markdown 预览前的
  DOMPurify 消毒是前端的职责，本文件钉住后端存取不篡改正文。
"""

import json

from tests.conftest import bearer, login, register

ACCEPT = {"Accept": "application/json, text/event-stream"}

DEV_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")


def _preflight(client, origin):
    """向 /api/chat 发一条 CORS 预检请求。"""
    return client.options("/api/chat", headers={
        "Origin": origin,
        "Access-Control-Request-Method": "POST",
    })


def test_cors_only_dev_origin(agent_client):
    """预检：白名单来源放行并回 Access-Control-Allow-Origin；其他来源无 CORS 头。"""
    for origin in DEV_ORIGINS:
        preflight = _preflight(agent_client, origin)
        assert preflight.status_code in (200, 204), preflight.data
        assert preflight.headers["Access-Control-Allow-Origin"] == origin

    # 非白名单来源：请求本身可以被正常处理，但绝不携带 CORS 头
    blocked = _preflight(agent_client, "http://evil.com")
    assert "Access-Control-Allow-Origin" not in blocked.headers
    assert "Access-Control-Allow-Credentials" not in blocked.headers

    # 实际请求（非预检）：无令牌仍然 401（鉴权不因 CORS 放松），
    # 白名单来源的 401 也带 CORS 头，前端才能读到错误体
    denied = agent_client.post("/api/chat", json={"message": "你好"},
                               headers={"Origin": "http://localhost:5173"})
    assert denied.status_code == 401
    assert denied.get_json() == {"error": "unauthorized"}
    assert denied.headers["Access-Control-Allow-Origin"] == "http://localhost:5173"

    # 非白名单来源的实际请求同样不带 CORS 头
    foreign = agent_client.post("/api/chat", json={"message": "你好"},
                                headers={"Origin": "http://evil.com"})
    assert foreign.status_code == 401
    assert "Access-Control-Allow-Origin" not in foreign.headers


# 简历正文里的恶意片段：LLM 输出不可信，后端应原样存取
XSS_CONTENT = (
    "# 张三的简历\n"
    "\n"
    "<script>alert(1)</script>\n"
    '<img src=x onerror="alert(1)">\n'
    "\n"
    "正文其余部分。\n"
)


def test_resume_preview_xss_covered(client):
    """后端只负责原样存取：<script>/<img onerror> 经 save_resume → get_resume 不被篡改。

    （前端渲染 Markdown 预览前用 DOMPurify 消毒，后端不代劳——本用例钉住这一分工。）
    """
    register(client, "alice")
    headers = {**ACCEPT, **bearer(login(client, "alice"))}

    def rpc(name, arguments, msg_id):
        """调Hub Server /mcp 的 tools/call，返回工具结果。"""
        body = {"jsonrpc": "2.0", "id": msg_id, "method": "tools/call",
                "params": {"name": name, "arguments": arguments}}
        response = client.post("/mcp", data=json.dumps(body),
                               content_type="application/json", headers=headers)
        assert response.status_code == 200, response.data
        result = response.get_json()["result"]
        assert not result["isError"], result["content"][0]["text"]
        return json.loads(result["content"][0]["text"])

    saved = rpc("save_resume", {"title": "我的简历", "content": XSS_CONTENT}, 1)
    fetched = rpc("get_resume", {"resume_id": saved["id"]}, 2)

    # 存进去和读出来逐字节一致：后端不重写、不转义、不过滤正文
    assert saved["content"] == XSS_CONTENT
    assert fetched["content"] == XSS_CONTENT
