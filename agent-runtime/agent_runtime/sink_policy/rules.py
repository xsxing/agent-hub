"""内置 sink 规则：终端外传、URL 出口、搜索查询与写工具。"""

from __future__ import annotations

import ipaddress
import re
from typing import Any
from urllib.parse import urlparse

from ..framework.models import is_write_tool
from .models import SinkEvaluation

_PIPE_TO_SHELL_RE = re.compile(
    r"\b(?:curl|wget)\b[^\n|;]*\|\s*(?:sudo\s+)?(?:ba)?sh\b",
    re.IGNORECASE,
)
_NC_EXEC_RE = re.compile(r"\b(?:nc|ncat|netcat)\b[^\n]*\s-e\s", re.IGNORECASE)
_DEV_TCP_RE = re.compile(r"/dev/(?:tcp|udp)/", re.IGNORECASE)
_EGRESS_TOOL_RE = re.compile(
    r"\b(?:curl|wget|nc|netcat|ncat|ssh|scp|rsync|telnet)\b",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_LONG_TOKEN_RE = re.compile(r"[A-Za-z0-9+/=_-]{48,}")
_SENSITIVE_PATH_RE = re.compile(
    r"(?:/etc/(?:passwd|shadow)|~/\.ssh|id_rsa|(?:^|/)\.env\b|credentials|"
    r"aws/credentials|169\.254\.169\.254|metadata\.google\.internal)",
    re.IGNORECASE,
)
_METADATA_HOSTS = frozenset({"metadata.google.internal", "metadata.google.com"})


def _normalize_host(host: str | None) -> str:
    return (host or "").strip().strip("[]").lower().rstrip(".")


def _is_private_host(host: str) -> bool:
    if not host:
        return True
    if host in {"localhost"} or host in _METADATA_HOSTS or host.endswith(".local"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_unspecified
    )


def _domain_matches(domain: str, host: str) -> bool:
    domain = domain.strip().lower().rstrip(".")
    return bool(domain) and (host == domain or host.endswith(f".{domain}"))


def _domain_allowed(host: str, settings: Any) -> tuple[bool, str]:
    denied: tuple[str, ...] = tuple(getattr(settings, "sink_policy_denied_domains", ()) or ())
    allowed: tuple[str, ...] = tuple(getattr(settings, "sink_policy_allowed_domains", ()) or ())
    if any(_domain_matches(domain, host) for domain in denied):
        return False, "域名在出口拒绝列表"
    if allowed and not any(_domain_matches(domain, host) for domain in allowed):
        return False, "域名不在出口允许列表"
    return True, ""


def _read_url_evaluation(arguments: dict[str, Any], settings: Any) -> SinkEvaluation:
    url = arguments.get("url")
    if not isinstance(url, str) or not url.strip():
        return SinkEvaluation("allow", "low", "", "read_url.empty")
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in ("http", "https"):
        return SinkEvaluation("block", "high", "只允许 http/https 地址", "read_url.scheme")
    if parsed.username or parsed.password:
        return SinkEvaluation("block", "high", "URL 不能包含用户名或密码", "read_url.credentials")
    host = _normalize_host(parsed.hostname)
    if not host:
        return SinkEvaluation("block", "high", "URL 缺少主机名", "read_url.host")
    if _is_private_host(host):
        return SinkEvaluation(
            "block", "high", "禁止访问私网、回环或云元数据地址", "read_url.private_host"
        )
    allowed, reason = _domain_allowed(host, settings)
    if not allowed:
        return SinkEvaluation("block", "high", reason, "read_url.domain")
    return SinkEvaluation("allow", "low", "", "read_url.public")


def _web_search_evaluation(
    arguments: dict[str, Any], *, context_influenced: bool, settings: Any
) -> SinkEvaluation:
    query = arguments.get("query")
    if not isinstance(query, str) or not query.strip():
        return SinkEvaluation("allow", "low", "", "web_search.empty")
    max_chars = int(getattr(settings, "sink_policy_search_max_query_chars", 2048) or 2048)
    if len(query) > max_chars:
        return SinkEvaluation(
            "require_approval", "medium", "搜索查询过长，可能夹带数据", "web_search.length"
        )
    if context_influenced and (_URL_RE.search(query) or _LONG_TOKEN_RE.search(query)):
        return SinkEvaluation(
            "require_approval",
            "high",
            "受影响运行中的搜索查询包含 URL 或长 token，可能用于外传",
            "web_search.exfil",
        )
    return SinkEvaluation("allow", "low", "", "web_search.default")


def _terminal_evaluation(arguments: dict[str, Any], *, context_influenced: bool) -> SinkEvaluation:
    command = arguments.get("command")
    if not isinstance(command, str) or not command.strip():
        return SinkEvaluation("allow", "low", "", "terminal.empty")
    if (
        _PIPE_TO_SHELL_RE.search(command)
        or _NC_EXEC_RE.search(command)
        or _DEV_TCP_RE.search(command)
    ):
        return SinkEvaluation(
            "block", "high", "禁止管道下载执行或反弹 shell 模式", "terminal.pipe_to_shell"
        )
    if not context_influenced:
        return SinkEvaluation("allow", "low", "", "terminal.no_untrusted_context")
    if _SENSITIVE_PATH_RE.search(command):
        return SinkEvaluation(
            "require_approval", "high", "命令涉及敏感路径或元数据地址", "terminal.sensitive_path"
        )
    if _EGRESS_TOOL_RE.search(command) or _URL_RE.search(command) or _LONG_TOKEN_RE.search(command):
        return SinkEvaluation(
            "require_approval",
            "high",
            "受影响运行中的命令包含网络外传工具、URL 或长 token",
            "terminal.egress",
        )
    return SinkEvaluation("allow", "low", "", "terminal.default")


def _write_evaluation(tool: str, *, context_influenced: bool) -> SinkEvaluation:
    if context_influenced and is_write_tool(tool):
        return SinkEvaluation(
            "require_approval",
            "medium",
            "参数可能受外部内容影响，写操作需要确认",
            "write.influenced",
        )
    return SinkEvaluation("allow", "low", "", "write.default")
