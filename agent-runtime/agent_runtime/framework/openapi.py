"""OpenAPI 3 JSON -> ToolSource。

把 OpenAPI 文档中的 operation 映射为 :class:`ToolSpec` 并通过 ``httpx.AsyncClient``
执行：
- 工具名优先使用 ``operationId``，缺失时使用 ``<method>_<path>``；
- path/query/header 参数与 JSON body 合并为单个 JSON Schema 对象；
- 非 GET 操作标记 ``destructive=True``（写工具，默认需要审批/不并发/不缓存）；
- 支持 allow/deny 过滤，未知/扩展字段被保留或忽略，不因 schema 演进失败。

安全边界：本模块不负责审批与出口策略，这些仍由运行时统一执行。``auth_token``
仅从显式参数或 Settings 注入；不会读取用户 JWT 或发起 OAuth 流程。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

from .. import mcp_tools
from ..prompt_security import wrap_data
from .models import Observation, ToolSpec
from .tools import ToolContext

_HTTP_METHODS = ("get", "post", "put", "patch", "delete", "options", "head")
_NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")
_PATH_RE = re.compile(r"[^A-Za-z0-9]+")


class OpenApiSpecError(ValueError):
    """OpenAPI 文档无效或无法解析。"""


def _sanitize_name(value: str) -> str:
    cleaned = _NAME_RE.sub("_", value.strip()).strip("_")
    return cleaned or "tool"


def _sanitize_path(path: str) -> str:
    cleaned = _PATH_RE.sub("_", path.strip("/")).strip("_")
    return cleaned or "root"


def load_openapi_spec(spec: dict[str, Any] | str) -> dict[str, Any]:
    """接受 dict 或 JSON 字符串，返回 OpenAPI 文档 dict。"""
    if isinstance(spec, str):
        try:
            parsed = json.loads(spec)
        except ValueError as exc:
            raise OpenApiSpecError(f"OpenAPI 文档不是合法 JSON: {exc}") from None
        if not isinstance(parsed, dict):
            raise OpenApiSpecError("OpenAPI 文档顶层必须是 JSON 对象")
        return parsed
    if not isinstance(spec, dict):
        raise OpenApiSpecError("OpenAPI 文档必须是 JSON 对象或字符串")
    return spec


def _resolve_ref(document: dict[str, Any], value: Any, *, depth: int = 0) -> Any:
    """解析本地 ``$ref``（``#/components/...``）；外部/循环引用原样返回。"""
    if depth > 8 or not isinstance(value, dict):
        return value
    ref = value.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return value
    current: Any = document
    for raw_part in ref[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return value
    resolved = _resolve_ref(document, current, depth=depth + 1)
    if isinstance(resolved, dict) and len(value) > 1:
        return {**resolved, **{k: v for k, v in value.items() if k != "$ref"}}
    return resolved


def _resolve_schema(document: dict[str, Any], schema: Any, *, depth: int = 0) -> Any:
    """递归解析本地 ``$ref`` 与嵌套 properties/items/组合 schema。"""
    resolved = _resolve_ref(document, schema, depth=depth)
    if not isinstance(resolved, dict) or depth > 8:
        return resolved
    result: dict[str, Any] = {}
    for key, value in resolved.items():
        if key == "properties" and isinstance(value, dict):
            result[key] = {
                str(name): _resolve_schema(document, item, depth=depth + 1)
                for name, item in value.items()
            }
        elif key == "items":
            result[key] = _resolve_schema(document, value, depth=depth + 1)
        elif key in ("allOf", "anyOf", "oneOf") and isinstance(value, list):
            result[key] = [_resolve_schema(document, item, depth=depth + 1) for item in value]
        else:
            result[key] = value
    return result


def _schema_from_parameter(document: dict[str, Any], param: dict[str, Any]) -> dict[str, Any]:
    schema = param.get("schema")
    if isinstance(schema, dict):
        resolved = _resolve_schema(document, schema)
        result = dict(resolved) if isinstance(resolved, dict) else dict(schema)
    else:
        # OpenAPI 2 风格 `type` 字段或省略 schema 时按字符串处理。
        legacy = {k: param[k] for k in ("type", "format", "enum", "items") if k in param}
        result = legacy or {"type": "string"}
    if "description" in param and "description" not in result:
        result["description"] = param["description"]
    return result


def _body_schema(document: dict[str, Any], operation: dict[str, Any]) -> dict[str, Any] | None:
    body = operation.get("requestBody")
    if body is None and isinstance(operation.get("parameters"), list):
        # OpenAPI 2 风格 body 参数。
        for raw in operation["parameters"]:
            param = _resolve_ref(document, raw)
            if isinstance(param, dict) and param.get("in") == "body":
                schema = _resolve_schema(document, param.get("schema"))
                return dict(schema) if isinstance(schema, dict) else None
        return None
    body = _resolve_ref(document, body)
    if not isinstance(body, dict):
        return None
    content = body.get("content")
    if not isinstance(content, dict):
        return None
    media = content.get("application/json")
    if not isinstance(media, dict):
        for key, value in content.items():
            if "json" in str(key).lower() and isinstance(value, dict):
                media = value
                break
    if not isinstance(media, dict):
        return None
    schema = _resolve_schema(document, media.get("schema"))
    return dict(schema) if isinstance(schema, dict) else None


@dataclass
class _Operation:
    spec: ToolSpec
    method: str
    path: str
    path_params: set[str] = field(default_factory=set)
    query_params: set[str] = field(default_factory=set)
    header_params: set[str] = field(default_factory=set)
    body_fields: set[str] = field(default_factory=set)
    body_names: set[str] = field(default_factory=set)
    body_mode: str = "none"  # none / merged / field


def _operation_to_tool(
    document: dict[str, Any],
    path: str,
    method: str,
    operation: dict[str, Any],
    path_parameters: list[Any],
    info_version: str | None,
) -> _Operation:
    name = operation.get("operationId")
    if isinstance(name, str) and name.strip():
        tool_name = _sanitize_name(name)
    else:
        tool_name = f"{method}_{_sanitize_path(path)}"

    description = operation.get("description") or operation.get("summary") or ""
    if not isinstance(description, str):
        description = str(description)

    properties: dict[str, Any] = {}
    required: list[str] = []
    path_params: set[str] = set()
    query_params: set[str] = set()
    header_params: set[str] = set()
    schema_extras: dict[str, Any] = {}

    combined_params: list[Any] = []
    if isinstance(path_parameters, list):
        combined_params.extend(path_parameters)
    raw_op_params = operation.get("parameters")
    if isinstance(raw_op_params, list):
        combined_params.extend(raw_op_params)

    seen_params: set[tuple[str, str]] = set()
    for raw_param in combined_params:
        param = _resolve_ref(document, raw_param)
        if not isinstance(param, dict):
            continue
        param_name = param.get("name")
        location = str(param.get("in") or "query").lower()
        if not isinstance(param_name, str) or not param_name:
            continue
        if (param_name, location) in seen_params:
            continue
        seen_params.add((param_name, location))
        properties[param_name] = _schema_from_parameter(document, param)
        if param.get("required") is True or location == "path":
            if param_name not in required:
                required.append(param_name)
        if location == "path":
            path_params.add(param_name)
        elif location == "query":
            query_params.add(param_name)
        elif location == "header":
            header_params.add(param_name)

    body_fields: set[str] = set()
    body_names: set[str] = set()
    body_mode = "none"
    body_schema = _body_schema(document, operation)
    if isinstance(body_schema, dict):
        props = body_schema.get("properties")
        if (
            body_schema.get("type") == "object"
            and isinstance(props, dict)
            and not (set(props) & (path_params | query_params | header_params))
        ):
            body_mode = "merged"
            for key, value in props.items():
                properties[key] = value if isinstance(value, dict) else {"type": "object"}
                body_fields.add(str(key))
                body_names.add(str(key))
            for item in body_schema.get("required") or []:
                if isinstance(item, str) and item not in required:
                    required.append(item)
            for key in ("additionalProperties", "description", "title"):
                if key in body_schema:
                    schema_extras[key] = body_schema[key]
        else:
            body_mode = "field"
            properties["body"] = body_schema
            body_names.add("body")
            if body_schema.get("required") is not None or body_schema.get("type"):
                if "body" not in required:
                    required.append("body")
            if isinstance(props, dict):
                body_fields.update(str(key) for key in props)
            for item in body_schema.get("required") or []:
                if isinstance(item, str):
                    body_fields.add(item)

    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = sorted(required)
    for key, value in schema_extras.items():
        schema.setdefault(key, value)

    version = operation.get("x-tool-version")
    if not isinstance(version, str) or not version.strip():
        version = info_version
    spec = ToolSpec(
        name=tool_name,
        description=description,
        parameters=schema,
        destructive=method.lower() != "get",
        read_only=method.lower() == "get",
        version=version,
        result_trust="untrusted",
    )
    return _Operation(
        spec=spec,
        method=method.lower(),
        path=path,
        path_params=path_params,
        query_params=query_params,
        header_params=header_params,
        body_fields=body_fields,
        body_names=body_names,
        body_mode=body_mode,
    )


def _server_url(document: dict[str, Any], base_url: str | None) -> str:
    if base_url:
        return base_url.rstrip("/")
    servers = document.get("servers")
    if isinstance(servers, list):
        for server in servers:
            if not isinstance(server, dict):
                continue
            url = server.get("url")
            if isinstance(url, str) and url.strip():
                resolved = url.strip()
                variables = server.get("variables")
                if isinstance(variables, dict):
                    for key, value in variables.items():
                        if isinstance(value, dict) and isinstance(value.get("default"), str):
                            resolved = resolved.replace("{" + str(key) + "}", value["default"])
                return resolved.rstrip("/")
    return ""


class OpenApiToolSource:
    """把 OpenAPI 3 JSON 文档暴露为 ``ToolSource``。

    ``spec`` 可以是 dict 或 JSON 字符串；也可提供 ``spec_url`` 延迟发现。
    测试可注入带 ``httpx.MockTransport`` 的 ``httpx.AsyncClient``，不会发真实网络请求。
    """

    name = "openapi"

    def __init__(
        self,
        spec: dict[str, Any] | str | None = None,
        *,
        spec_url: str | None = None,
        base_url: str | None = None,
        auth_header: str = "Authorization",
        auth_token: str = "",
        headers: dict[str, str] | None = None,
        auth_headers: dict[str, str] | None = None,
        timeout: float = 30.0,
        client: httpx.AsyncClient | None = None,
        allow: set[str] | frozenset[str] | None = None,
        deny: set[str] | frozenset[str] | None = None,
        source_name: str = "openapi",
    ) -> None:
        self.name = source_name
        self._spec_url = spec_url
        self._base_url = base_url
        self._auth_header = auth_header or "Authorization"
        self._auth_token = auth_token
        self._headers = dict(headers or {})
        self._headers.update(dict(auth_headers or {}))
        self._timeout = float(timeout)
        self._client = client
        self._allow = frozenset(allow) if allow is not None else None
        self._deny = frozenset(deny or ())
        self._document: dict[str, Any] | None = None
        if spec is not None:
            self._document = load_openapi_spec(spec)
        self._operations: dict[str, _Operation] = {}
        self._specs: list[ToolSpec] = []
        if self._document is not None:
            self._compile()

    def _compile(self) -> None:
        assert self._document is not None
        document = self._document
        if not isinstance(document, dict):
            raise OpenApiSpecError("OpenAPI 文档顶层必须是 JSON 对象")
        paths = document.get("paths")
        if not isinstance(paths, dict):
            raise OpenApiSpecError("OpenAPI 文档缺少 paths 对象")
        info = document.get("info")
        raw_version = info.get("version") if isinstance(info, dict) else None
        info_version = (
            str(raw_version).strip() if isinstance(raw_version, (str, int, float)) else None
        )
        operations: dict[str, _Operation] = {}
        specs: list[ToolSpec] = []
        for path, raw_item in paths.items():
            if not isinstance(path, str) or not isinstance(raw_item, dict):
                continue
            path_parameters = raw_item.get("parameters")
            path_params = path_parameters if isinstance(path_parameters, list) else []
            for method in _HTTP_METHODS:
                operation = raw_item.get(method)
                if not isinstance(operation, dict):
                    continue
                generated = _operation_to_tool(
                    document, path, method, operation, path_params, info_version
                )
                if generated.spec.name in operations:
                    continue
                if self._allow is not None and generated.spec.name not in self._allow:
                    continue
                if generated.spec.name in self._deny:
                    continue
                operations[generated.spec.name] = generated
                specs.append(generated.spec)
        specs.sort(key=lambda item: item.name)
        self._operations = operations
        self._specs = specs

    async def _ensure_document(self, ctx: ToolContext) -> None:
        if self._document is not None:
            return
        if not self._spec_url:
            raise OpenApiSpecError("未提供 OpenAPI 文档或 URL")
        headers = self._resolved_headers(ctx)
        async with mcp_tools.http_client_scope(self._client, timeout=self._timeout) as http:
            try:
                response = await http.get(self._spec_url, headers=headers, timeout=self._timeout)
            except httpx.HTTPError as exc:
                raise mcp_tools.ToolProxyError(
                    f"OpenAPI 文档不可达: {exc.__class__.__name__}"
                ) from None
        if not 200 <= response.status_code < 300:
            raise mcp_tools.ToolProxyError(
                f"OpenAPI 文档返回异常状态（HTTP {response.status_code}）"
            )
        try:
            payload = response.json()
        except ValueError:
            raise OpenApiSpecError("OpenAPI 文档响应不是合法 JSON") from None
        if not isinstance(payload, dict):
            raise OpenApiSpecError("OpenAPI 文档顶层必须是 JSON 对象")
        self._document = payload
        self._compile()

    async def list_specs(self, ctx: ToolContext) -> list[ToolSpec]:
        await self._ensure_document(ctx)
        return list(self._specs)

    def _resolved_headers(self, ctx: ToolContext) -> dict[str, str]:
        settings = getattr(ctx, "settings", None)
        headers = dict(self._headers)
        extra_openapi = getattr(settings, "openapi_headers", None) if settings is not None else None
        if isinstance(extra_openapi, dict):
            headers.update({str(k): str(v) for k, v in extra_openapi.items()})
        token = self._auth_token
        header_name = self._auth_header
        if settings is not None:
            if not token:
                configured = getattr(settings, "openapi_auth_token", "")
                if isinstance(configured, str):
                    token = configured
            if not header_name:
                configured_header = getattr(settings, "openapi_auth_header", "Authorization")
                if isinstance(configured_header, str):
                    header_name = configured_header
        if token:
            if header_name.lower() == "authorization" and not token.lower().startswith("bearer "):
                headers[header_name] = f"Bearer {token}"
            else:
                headers[header_name] = token
        return headers

    def _resolved_base_url(self, ctx: ToolContext) -> str:
        base = self._base_url
        if not base:
            settings = getattr(ctx, "settings", None)
            configured = getattr(settings, "openapi_base_url", "") if settings is not None else ""
            if isinstance(configured, str) and configured.strip():
                base = configured.strip()
        assert self._document is not None
        return _server_url(self._document, base) or base or ""

    async def execute(
        self, spec: ToolSpec, arguments: dict[str, Any], ctx: ToolContext
    ) -> Observation:
        await self._ensure_document(ctx)
        operation = self._operations.get(spec.name)
        if operation is None:
            return Observation(ok=False, text=f"未知工具: {spec.name}")
        if not isinstance(arguments, dict):
            return Observation(ok=False, text=f"工具参数必须是 JSON 对象: {spec.name}")

        missing = _missing_required(spec, arguments)
        if missing:
            return Observation(
                ok=False,
                text=f"缺少必填参数: {', '.join(missing)}",
                source=self.name,
                trust="untrusted",
            )

        path = operation.path
        query: dict[str, Any] = {}
        headers = self._resolved_headers(ctx)
        for key, value in arguments.items():
            name = str(key)
            if name in operation.header_params:
                headers[name] = str(value)
            elif name in operation.query_params:
                query[name] = value
        for param_name in operation.path_params:
            if param_name in arguments:
                substitute = "{" + param_name + "}"
                path = path.replace(substitute, quote(str(arguments[param_name]), safe=""))

        body_payload: Any = None
        if operation.body_mode == "merged":
            body_payload = {
                key: arguments[key] for key in operation.body_fields if key in arguments
            }
        elif operation.body_mode == "field":
            body_payload = arguments.get("body")

        base_url = self._resolved_base_url(ctx)
        url = f"{base_url}{path}" if base_url else path
        request_kwargs: dict[str, Any] = {
            "params": query or None,
            "headers": headers,
            "timeout": self._timeout,
        }
        if operation.method != "get" and body_payload is not None:
            request_kwargs["json"] = body_payload
        async with mcp_tools.http_client_scope(self._client, timeout=self._timeout) as http:
            response = await http.request(operation.method.upper(), url, **request_kwargs)

        if response.status_code >= 400:
            detail = response.text[:500] if response.text else ""
            suffix = f": {detail}" if detail else ""
            return Observation(
                ok=False,
                text=f"OpenAPI 请求失败（HTTP {response.status_code}）{suffix}",
                meta={"status_code": response.status_code},
                source=self.name,
                trust="untrusted",
            )
        try:
            payload: Any = response.json()
        except ValueError:
            payload = response.text
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        wrapped = wrap_data(text, source=self.name, trust="untrusted") if text.strip() else text
        return Observation(
            ok=True,
            text=wrapped,
            data=payload,
            meta={"status_code": response.status_code},
            source=self.name,
            trust="untrusted",
        )


def _missing_required(spec: ToolSpec, arguments: dict[str, Any]) -> list[str]:
    required = spec.parameters.get("required")
    if not isinstance(required, list):
        return []
    return [str(name) for name in required if name not in arguments]


def build_openapi_source_from_settings(
    settings: Any,
    *,
    client: httpx.AsyncClient | None = None,
) -> OpenApiToolSource | None:
    """按 Settings 构造 OpenAPI 工具源；未配置时返回 None。"""
    spec_json = getattr(settings, "openapi_tools_json", "") or ""
    spec_url = getattr(settings, "openapi_tools_url", "") or ""
    if not spec_json and not spec_url:
        return None
    allow = getattr(settings, "openapi_allow", ()) or ()
    deny = getattr(settings, "openapi_deny", ()) or ()
    return OpenApiToolSource(
        spec=spec_json or None,
        spec_url=spec_url or None,
        base_url=getattr(settings, "openapi_base_url", "") or None,
        auth_header=getattr(settings, "openapi_auth_header", "Authorization") or "Authorization",
        auth_token=getattr(settings, "openapi_auth_token", "") or "",
        timeout=float(getattr(settings, "openapi_timeout_seconds", 30.0) or 30.0),
        client=client,
        allow=set(allow) if allow else None,
        deny=set(deny),
    )


OpenAPIToolSource = OpenApiToolSource

__all__ = [
    "OpenAPIToolSource",
    "OpenApiSpecError",
    "OpenApiToolSource",
    "build_openapi_source_from_settings",
    "load_openapi_spec",
]
