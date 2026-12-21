"""Tool Bridge REST 工具代理：Agent Runtime调 MCP 工具统一走Tool Bridge的 HTTP 接口。

Agent Runtime不直连Hub Server /mcp——按全局约束，工具调用一律经Tool Bridge
POST /api/tools/<name>/call 转发（请求头 Bearer 令牌，请求体是参数对象；
响应 {"tool", "success", "data"|"error"}）。本Hub Server不可达时Tool Bridge回
502 mcp_unavailable，令牌被拒时回 401，这里分别归类为 ToolProxyError /
ToolAuthError，由 app 层统一映射成 HTTP 响应。
"""

import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

import httpx

from .framework.models import TrustLevel
from .observability import inject_trace_headers
from .prompt_security import wrap_data

# 单次工具调用的超时秒数（Tool Bridge内部还要等Hub Server，留给链路整体）
REQUEST_TIMEOUT = 30.0

# 应用 lifespan 中登记的共享异步客户端；非请求上下文可显式注入或用临时客户端。
_http_client_var: ContextVar[httpx.AsyncClient | None] = ContextVar(
    "agent_runtime_http_client", default=None
)


def set_http_client(client: httpx.AsyncClient) -> Any:
    """登记当前上下文的共享 HTTP 客户端（lifespan / worker 启动时调用）。"""
    return _http_client_var.set(client)


def reset_http_client(token: Any) -> None:
    _http_client_var.reset(token)


def get_http_client() -> httpx.AsyncClient | None:
    """返回当前上下文登记的共享客户端；未登记返回 None。"""
    return _http_client_var.get()


@asynccontextmanager
async def http_client_scope(
    client: httpx.AsyncClient | None = None,
    *,
    timeout: float | None = None,
    trust_env: bool = True,
) -> AsyncIterator[httpx.AsyncClient]:
    """取得一个 AsyncClient：显式注入 > 上下文共享 > 临时客户端。

    临时客户端在退出作用域时关闭；共享/注入客户端由调用方管理生命周期。
    """
    if client is not None:
        yield client
        return
    shared = get_http_client()
    if shared is not None:
        yield shared
        return
    async with httpx.AsyncClient(timeout=timeout, trust_env=trust_env) as temporary:
        yield temporary


class ToolProxyError(Exception):
    """连不上Tool Bridge，或Tool Bridge/Hub Server不可达（非 401 的失败），调用方应转 502。"""


class ToolAuthError(Exception):
    """Tool Bridge拒绝了令牌（HTTP 401），调用方应转 401。"""


async def call_mcp_tool(
    name: str,
    arguments: dict,
    token: str,
    mcp_url: str,
    *,
    client: httpx.AsyncClient | None = None,
    extra_headers: Mapping[str, str] | None = None,
) -> tuple[bool, Any]:
    """经Tool Bridge REST 接口异步调用一个 MCP 工具。

    返回 (True, data)：工具成功，data 是Tool Bridge响应里的 data 字段
    （list / dict / str / None，Tool Bridge已把文本结果解析成 JSON）；
    返回 (False, error)：工具业务失败（success:false），error 是
    Hub Server给出的错误文本（如 "订单不存在: 999"），原样透传不抛异常。

    连接失败 / 超时 / 非 2xx 且非 401 的响应抛 ToolProxyError；
    Tool Bridge回 401 抛 ToolAuthError。

    需要给 LLM 喂文本时用 json.dumps(data, ensure_ascii=False) 序列化。
    """
    async with http_client_scope(client, timeout=REQUEST_TIMEOUT) as http:
        try:
            headers: dict[str, str] = {}
            if extra_headers:
                headers.update({str(k): str(v) for k, v in extra_headers.items()})
            headers = dict(inject_trace_headers(headers))
            # 用户 JWT 始终优先，静态附加头不能覆盖身份令牌。
            headers["Authorization"] = f"Bearer {token}"
            response = await http.post(
                f"{mcp_url}/api/tools/{name}/call",
                json=arguments,
                headers=headers,
                timeout=REQUEST_TIMEOUT,
            )
        except httpx.HTTPError as e:
            raise ToolProxyError(f"工具服务不可达: {e.__class__.__name__}") from None

    if response.status_code == 401:
        raise ToolAuthError("Tool Bridge拒绝了该令牌，请重新登录")
    if not 200 <= response.status_code < 300:
        # 尽量带出Tool Bridge响应体里的真实原因（如"连不上 MCP 服务 …"），
        # 否则页面/日志只能看到 HTTP 502，无法定位。
        detail = ""
        try:
            payload = response.json()
            if isinstance(payload, dict):
                detail = payload.get("message") or payload.get("error") or ""
                if not detail:
                    inner = payload.get("detail")
                    if isinstance(inner, dict):
                        detail = inner.get("message") or inner.get("code") or ""
        except ValueError:
            detail = ""
        suffix = f": {detail}" if detail else ""
        raise ToolProxyError(f"工具服务返回异常状态（HTTP {response.status_code}）{suffix}")
    # 2xx 但响应体不是 JSON（如中间层重定向到 HTML 页）同样视为不可用响应
    try:
        body = response.json()
    except ValueError:
        raise ToolProxyError("工具服务响应格式异常") from None

    # Tool Bridge正常情况下回 JSON 对象；数组/字符串等其它 JSON 一律视为不可用响应
    if not isinstance(body, dict):
        raise ToolProxyError("工具服务响应格式异常")
    if body.get("success"):
        return True, body.get("data")
    return False, body.get("error", "工具执行失败")


def tool_result_text(
    data: Any,
    *,
    source: str = "mcp",
    trust: TrustLevel = "untrusted",
) -> str:
    """把 call_mcp_tool 成功分支的 data 序列化并封装成给 LLM 看的文本。

    成功返回值在 Agent Runtime 侧统一包进不可信数据块；Tool Bridge / Hub Server
    的 HTTP 契约与序列化格式保持不变。为空的内容不生成空数据块。
    """
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    if not text.strip():
        return text
    return wrap_data(text, source=source, trust=trust)


def resume_tool_definitions() -> list[dict]:
    """简历 agent 的工具定义（OpenAI function calling 格式，中文描述）。"""
    return [
        {
            "type": "function",
            "function": {
                "name": "save_resume",
                "description": "保存简历。简历正文用 Markdown 编写；同名简历会被更新（以标题为准的幂等保存）。修改完简历后应调用它保存。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "title": {
                            "type": "string",
                            "description": "简历标题，同一用户的标题唯一，重复保存视为更新",
                        },
                        "content": {
                            "type": "string",
                            "description": "简历正文，Markdown 格式",
                        },
                    },
                    "required": ["title", "content"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "list_resumes",
                "description": "列出当前用户已保存的简历（只含标题等摘要，不含正文），用于在用户询问已有简历时展示清单。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "limit": {
                            "type": "integer",
                            "description": "最多返回的条数，默认 20",
                        },
                    },
                    "required": [],
                },
            },
        },
    ]
