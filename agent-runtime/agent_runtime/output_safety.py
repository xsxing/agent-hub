"""输出安全：PII/密钥脱敏、确定性内容审核、可选外部审核与流式脱敏。

设计要点：
- 所有检查都是可插拔的：内置禁用词/模式列表、密钥/PII 检测、长度限制与可选外部
  审核 HTTP 端点；任意异常默认只记录日志并按配置的失败模式降级。
- 脱敏默认开启，按类别（api_key / jwt / password / email / phone / cn_id /
  credit_card）过滤；占位符统一为 ``[REDACTED_<CATEGORY>]``（如
  ``[REDACTED_EMAIL]``）。密码/密钥赋值保留键名只替换值，URL 内的 PII 不脱敏，
  信用卡号必须通过 Luhn 校验，避免误伤普通代码、日期与 URL。
- 审核动作由 ``moderation_action`` 控制：
  - ``block``（默认）：用固定中文拒绝文案替换整段回复，运行仍以 ``completed`` 结束，
    通过 ``output_blocked`` 事件与 diagnostics 记录原因（不落原始敏感文本）；
  - ``redact``：用 ``[REDACTED_BLOCKED]`` 替换禁用词/模式命中，并执行脱敏/截断；
  - ``warn``：保留回复，仅记录事件与元数据。
- 外部审核端点（``AGENT_OUTPUT_MODERATION_ENDPOINT``）接收
  ``POST {"text", ...}``，期望返回 ``{"flagged": bool, "categories"?: [...], "reason"?: str}``；
  超时/网络/响应异常时按 ``moderation_failure_mode`` 处理：``open``（默认）降级放行并在
  元数据标记 ``degraded=true``，``closed`` 拦截整段回复。
- 流式语义：正文增量经 :class:`StreamingRedactor` 做确定性脱敏（带尾部分词/数字串
  与禁用词前缀回退缓冲），因此已下发增量不泄漏密钥/PII，且拼接结果与最终回复一致；
  审核 ``block`` 只能在回复结束后决定，已下发的流式增量无法撤回（与结构化输出失败
  语义一致，文档已说明），但 ``done``/持久化/历史只包含拒绝文案与 ``output_blocked``
  事件。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

logger = logging.getLogger(__name__)

REDACTION_CATEGORIES: tuple[str, ...] = (
    "api_key",
    "jwt",
    "password",
    "email",
    "phone",
    "cn_id",
    "credit_card",
)
DEFAULT_REDACTION_CATEGORIES = frozenset(REDACTION_CATEGORIES)
SECRET_CATEGORIES = frozenset({"api_key", "jwt", "password"})

ModerationAction = Literal["block", "redact", "warn"]
FailureMode = Literal["open", "closed"]

# 拦截时返回给用户的安全中文文案；不包含任何命中内容。
BLOCKED_REPLY = "抱歉，该回复因包含不合适或敏感内容，已被安全策略拦截。"
BLOCKLIST_PLACEHOLDER = "[REDACTED_BLOCKED]"
REDACTED_PASSWORD = "[REDACTED_PASSWORD]"
REDACTED_API_KEY = "[REDACTED_API_KEY]"
REDACTED_JWT = "[REDACTED_JWT]"
REDACTED_EMAIL = "[REDACTED_EMAIL]"
REDACTED_PHONE = "[REDACTED_PHONE]"
REDACTED_CN_ID = "[REDACTED_CN_ID]"
REDACTED_CREDIT_CARD = "[REDACTED_CREDIT_CARD]"

_MAX_EXTERNAL_REASON_CHARS = 200


@dataclass(frozen=True)
class OutputSafetyConfig:
    """输出安全检查与脱敏配置；默认值可直接使用（内部确定性检查开启）。"""

    enabled: bool = True
    moderation_enabled: bool = True
    moderation_action: ModerationAction = "block"
    blocklist_terms: tuple[str, ...] = ()
    blocklist_patterns: tuple[str, ...] = ()
    max_chars: int = 0
    moderation_endpoint: str = ""
    moderation_api_key: str = ""
    moderation_timeout: float = 5.0
    moderation_failure_mode: FailureMode = "open"
    redaction_enabled: bool = True
    redaction_categories: frozenset[str] = DEFAULT_REDACTION_CATEGORIES
    redact_tool_observations: bool = False

    @classmethod
    def from_settings(cls, settings: Any | None) -> OutputSafetyConfig:
        """从 framework.config.Settings 或任意同名属性对象读取配置。"""
        if settings is None:
            return cls()
        categories = getattr(settings, "output_redaction_categories", DEFAULT_REDACTION_CATEGORIES)
        if categories is None:
            categories = DEFAULT_REDACTION_CATEGORIES
        action_raw = str(getattr(settings, "output_moderation_action", "block") or "block")
        action: ModerationAction
        if action_raw == "redact":
            action = "redact"
        elif action_raw == "warn":
            action = "warn"
        else:
            action = "block"
        failure_mode_raw = str(
            getattr(settings, "output_moderation_failure_mode", "open") or "open"
        )
        failure_mode: FailureMode = "closed" if failure_mode_raw == "closed" else "open"
        return cls(
            enabled=bool(getattr(settings, "output_safety_enabled", True)),
            moderation_enabled=bool(getattr(settings, "output_moderation_enabled", True)),
            moderation_action=action,
            blocklist_terms=tuple(getattr(settings, "output_blocklist_terms", ()) or ()),
            blocklist_patterns=tuple(getattr(settings, "output_blocklist_patterns", ()) or ()),
            max_chars=max(0, int(getattr(settings, "output_max_chars", 0) or 0)),
            moderation_endpoint=str(getattr(settings, "output_moderation_endpoint", "") or ""),
            moderation_api_key=str(getattr(settings, "output_moderation_api_key", "") or ""),
            moderation_timeout=float(getattr(settings, "output_moderation_timeout", 5.0) or 5.0),
            moderation_failure_mode=failure_mode,
            redaction_enabled=bool(getattr(settings, "output_redaction_enabled", True)),
            redaction_categories=frozenset(categories),
            redact_tool_observations=bool(
                getattr(settings, "output_redact_tool_observations", False)
            ),
        )


@dataclass(frozen=True)
class RedactionResult:
    """一次文本脱敏的结果。"""

    text: str
    categories: tuple[str, ...] = ()
    count: int = 0

    @property
    def changed(self) -> bool:
        return self.count > 0


@dataclass
class OutputSafetyResult:
    """审核 + 脱敏后的最终回复与安全元数据。"""

    reply: str
    action: str = "none"
    blocked: bool = False
    redacted: bool = False
    categories: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# 正则与脱敏实现
# ---------------------------------------------------------------------------

_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_AUTH_HEADER_RE = re.compile(
    r"(?i)(\bAuthorization\s*:\s*)(?:(?:Bearer|Basic|Token)\s+)?[A-Za-z0-9._~+/=-]+"
)
_BEARER_RE = re.compile(r"(?i)(\bBearer\s+)([A-Za-z0-9._~+/=-]{6,})")
_SK_KEY_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{6,}")
_AK_KEY_RE = re.compile(r"\bak_[A-Za-z0-9_-]{6,}")

_JSON_ASSIGN_RE = re.compile(
    r'(?i)("(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|'
    r'access[_-]?token|refresh[_-]?token|client[_-]?secret)"\s*:\s*")([^"]*)(")'
)
_ENV_ASSIGN_RE = re.compile(
    r"(?i)(\b[A-Z][A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD)\s*=\s*)"
    r"(['\"]?)([^\s'\"]+)(['\"]?)"
)
_QUOTED_ASSIGN_RE = re.compile(
    r"(?i)(\b(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|"
    r"access[_-]?token|refresh[_-]?token|client[_-]?secret)\b\s*[:=]\s*)"
    r"([\"'])(.*?)(\2)"
)
_ASSIGN_RE = re.compile(
    r"(?i)(\b(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|"
    r"access[_-]?token|refresh[_-]?token|client[_-]?secret)\b\s*[:=]\s*)"
    r"(['\"]?)([^\s'\",;，。；]{3,})(['\"]?)"
)
_CN_ASSIGN_RE = re.compile(r"((?:密码|口令|密钥|令牌)\s*[:：=]\s*)([^\s，。；,;]{2,})")
_CN_QUOTED_ASSIGN_RE = re.compile(r"((?:密码|口令|密钥|令牌)\s*[:：=]\s*)([\"'])(.*?)(\2)")

_EMAIL_RE = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_CN_ID_RE = re.compile(
    r"(?<![0-9A-Za-z])"
    r"[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx]"
    r"(?![0-9A-Za-z])"
)
_CARD_CANDIDATE_RE = re.compile(r"(?<![0-9A-Za-z])(?:\d[ -]?){12,18}\d(?![0-9A-Za-z])")
_PHONE_PATTERNS: tuple[re.Pattern[str], ...] = (
    # 带国际区号的格式化号码，如 +1 415 555 2671
    re.compile(r"(?<![0-9A-Za-z])\+\d{1,3}[\s-]\d{2,4}[\s-]\d{3,4}[\s-]\d{3,4}(?![0-9A-Za-z])"),
    # 中国大陆手机号（可带 +86 / 86 与空格/连字符）
    re.compile(r"(?<![0-9A-Za-z])(?:\+?86[-\s]?)?1[3-9]\d[-\s]\d{4}[-\s]\d{4}(?![0-9A-Za-z])"),
    re.compile(r"(?<![0-9A-Za-z])(?:\+?86[-\s]?)?1[3-9]\d{9}(?![0-9A-Za-z])"),
    # E.164 国际号码
    re.compile(r"(?<![0-9A-Za-z])\+[1-9]\d{7,14}(?![0-9A-Za-z])"),
)


def _inside_url(text: str, start: int, end: int) -> bool:
    """判断命中是否位于 http(s) URL 内，避免误伤普通链接（含中文紧邻无空格）。"""
    left = start
    while left > 0 and not text[left - 1].isspace():
        left -= 1
    right = end
    while right < len(text) and not text[right].isspace():
        right += 1
    token = text[left:right]
    offset = start - left
    lowered = token.lower()
    return any(0 <= lowered.find(scheme) <= offset for scheme in ("http://", "https://"))


def _already_redacted(value: str) -> bool:
    return value.strip().startswith("[REDACTED")


def _sub_with_url_guard(
    candidate: str,
    pattern: re.Pattern[str],
    replacement: str,
    *,
    validate: Any | None = None,
) -> tuple[str, int]:
    count = 0

    def _replace(match: re.Match[str]) -> str:
        nonlocal count
        if _inside_url(candidate, match.start(), match.end()):
            return match.group(0)
        if validate is not None and not validate(match.group(0)):
            return match.group(0)
        count += 1
        return replacement

    return pattern.sub(_replace, candidate), count


def _luhn_valid(digits: str) -> bool:
    if not digits.isdigit() or not 13 <= len(digits) <= 19:
        return False
    total = 0
    parity = len(digits) % 2
    for index, char in enumerate(digits):
        value = int(char)
        if index % 2 == parity:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def _redact_jwt(text: str) -> tuple[str, int]:
    return _sub_with_url_guard(text, _JWT_RE, REDACTED_JWT)


def _redact_api_key(text: str) -> tuple[str, int]:
    count = 0
    updated, found = _replace_auth_header(text)
    count += found
    updated, found = _replace_bearer(updated)
    count += found
    for pattern in (_SK_KEY_RE, _AK_KEY_RE):
        updated, found = _sub_with_url_guard(updated, pattern, REDACTED_API_KEY)
        count += found
    return updated, count


def _replace_auth_header(text: str) -> tuple[str, int]:
    count = 0

    def _replace(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return match.group(1) + REDACTED_API_KEY

    return _AUTH_HEADER_RE.sub(_replace, text), count


def _replace_bearer(text: str) -> tuple[str, int]:
    count = 0

    def _replace(match: re.Match[str]) -> str:
        nonlocal count
        if _already_redacted(match.group(2)):
            return match.group(0)
        count += 1
        return match.group(1) + REDACTED_API_KEY

    return _BEARER_RE.sub(_replace, text), count


def _redact_password(text: str) -> tuple[str, int]:
    count = 0

    def _replace_json(match: re.Match[str]) -> str:
        nonlocal count
        value = match.group(2)
        if not value or _already_redacted(value):
            return match.group(0)
        count += 1
        return f"{match.group(1)}{REDACTED_PASSWORD}{match.group(3)}"

    text = _JSON_ASSIGN_RE.sub(_replace_json, text)

    def _replace_env(match: re.Match[str]) -> str:
        nonlocal count
        value = match.group(3)
        if _already_redacted(value):
            return match.group(0)
        count += 1
        return f"{match.group(1)}{match.group(2)}{REDACTED_PASSWORD}{match.group(4)}"

    text = _ENV_ASSIGN_RE.sub(_replace_env, text)

    def _replace_quoted_assign(match: re.Match[str]) -> str:
        nonlocal count
        value = match.group(3)
        if not value or _already_redacted(value):
            return match.group(0)
        count += 1
        return f"{match.group(1)}{match.group(2)}{REDACTED_PASSWORD}{match.group(4)}"

    text = _QUOTED_ASSIGN_RE.sub(_replace_quoted_assign, text)

    def _replace_assign(match: re.Match[str]) -> str:
        nonlocal count
        value = match.group(3)
        if _already_redacted(value):
            return match.group(0)
        count += 1
        return f"{match.group(1)}{match.group(2)}{REDACTED_PASSWORD}{match.group(4)}"

    text = _ASSIGN_RE.sub(_replace_assign, text)

    def _replace_cn(match: re.Match[str]) -> str:
        nonlocal count
        value = match.group(2)
        if _already_redacted(value):
            return match.group(0)
        count += 1
        return f"{match.group(1)}{REDACTED_PASSWORD}"

    def _replace_cn_quoted(match: re.Match[str]) -> str:
        nonlocal count
        value = match.group(3)
        if not value or _already_redacted(value):
            return match.group(0)
        count += 1
        return f"{match.group(1)}{match.group(2)}{REDACTED_PASSWORD}{match.group(4)}"

    text = _CN_QUOTED_ASSIGN_RE.sub(_replace_cn_quoted, text)
    text = _CN_ASSIGN_RE.sub(_replace_cn, text)
    return text, count


def _redact_email(text: str) -> tuple[str, int]:
    return _sub_with_url_guard(text, _EMAIL_RE, REDACTED_EMAIL)


def _redact_cn_id(text: str) -> tuple[str, int]:
    return _sub_with_url_guard(text, _CN_ID_RE, REDACTED_CN_ID)


def _redact_credit_card(text: str) -> tuple[str, int]:
    return _sub_with_url_guard(
        text,
        _CARD_CANDIDATE_RE,
        REDACTED_CREDIT_CARD,
        validate=lambda value: _luhn_valid(re.sub(r"\D", "", value)),
    )


def _redact_phone(text: str) -> tuple[str, int]:
    total = 0
    updated = text
    for pattern in _PHONE_PATTERNS:
        updated, found = _sub_with_url_guard(updated, pattern, REDACTED_PHONE)
        total += found
    return updated, total


_REDACTION_ORDER: tuple[str, ...] = (
    "jwt",
    "api_key",
    "password",
    "email",
    "cn_id",
    "credit_card",
    "phone",
)
_REDACTION_FUNCS = {
    "api_key": _redact_api_key,
    "jwt": _redact_jwt,
    "password": _redact_password,
    "email": _redact_email,
    "phone": _redact_phone,
    "cn_id": _redact_cn_id,
    "credit_card": _redact_credit_card,
}


def _normalize_categories(categories: Iterable[str] | None) -> frozenset[str]:
    if categories is None:
        return DEFAULT_REDACTION_CATEGORIES
    return frozenset(str(item).strip().lower() for item in categories if str(item).strip())


def redact_output(
    text: str,
    categories: Iterable[str] | None = None,
) -> RedactionResult:
    """按启用的类别脱敏文本；类别的执行顺序固定，结果幂等。"""
    if not text:
        return RedactionResult(text="", categories=(), count=0)
    enabled = _normalize_categories(categories)
    result = text
    matched: list[str] = []
    total = 0
    for category in _REDACTION_ORDER:
        if category not in enabled:
            continue
        result, count = _REDACTION_FUNCS[category](result)
        if count:
            matched.append(category)
            total += count
    return RedactionResult(text=result, categories=tuple(matched), count=total)


def redact_text(text: str, categories: Iterable[str] | None = None) -> str:
    """便捷函数：只返回脱敏后的文本。"""
    return redact_output(text, categories).text


def redact_data(value: Any, categories: Iterable[str] | None = None) -> Any:
    """递归脱敏结构化数据（JSON 值/字典/列表）中的字符串叶子。"""
    if isinstance(value, str):
        return redact_text(value, categories)
    if isinstance(value, list):
        return [redact_data(item, categories) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_data(item, categories) for item in value)
    if isinstance(value, dict):
        return {key: redact_data(item, categories) for key, item in value.items()}
    return value


# ---------------------------------------------------------------------------
# 禁用词 / 长度 / 外部审核
# ---------------------------------------------------------------------------


def _compiled_blocklist_patterns(patterns: Sequence[str]) -> list[re.Pattern[str]]:
    compiled: list[re.Pattern[str]] = []
    for pattern in patterns:
        try:
            compiled.append(re.compile(pattern))
        except re.error:
            logger.warning("忽略非法输出审核正则模式")
    return compiled


def _find_blocklist(text: str, config: OutputSafetyConfig) -> tuple[bool, bool]:
    """返回 (是否命中禁用词, 是否命中禁用模式)。"""
    lowered = text.lower()
    term_hit = any(
        term.strip() and term.strip().lower() in lowered for term in config.blocklist_terms
    )
    pattern_hit = any(
        pattern.search(text) is not None
        for pattern in _compiled_blocklist_patterns(config.blocklist_patterns)
    )
    return term_hit, pattern_hit


def _replace_blocklist(text: str, config: OutputSafetyConfig) -> str:
    result = text
    terms = [term.strip() for term in config.blocklist_terms if term.strip()]
    if terms:
        # 长词优先，避免短词先命中破坏长词。
        ordered = sorted(terms, key=len, reverse=True)
        alternation = "|".join(re.escape(term) for term in ordered)
        result = re.sub(alternation, BLOCKLIST_PLACEHOLDER, result, flags=re.IGNORECASE)
    for pattern in _compiled_blocklist_patterns(config.blocklist_patterns):
        result = pattern.sub(BLOCKLIST_PLACEHOLDER, result)
    return result


def _parse_moderation_response(payload: Any) -> tuple[bool, str]:
    if not isinstance(payload, dict):
        raise ValueError("外部审核响应必须是 JSON 对象")
    flagged = bool(payload.get("flagged") or payload.get("blocked"))
    reason = str(payload.get("reason") or "")[:_MAX_EXTERNAL_REASON_CHARS]
    return flagged, reason


async def _call_external_moderation(
    text: str,
    config: OutputSafetyConfig,
    client: Any | None,
    context: dict[str, Any] | None,
) -> tuple[bool, str]:
    headers = {"Content-Type": "application/json"}
    if config.moderation_api_key:
        headers["Authorization"] = f"Bearer {config.moderation_api_key}"
    body: dict[str, Any] = {"text": text}
    for key in ("session_id", "run_id", "agent", "user_id"):
        if context and context.get(key) is not None:
            body[key] = context[key]
    if client is not None:
        response = await client.post(config.moderation_endpoint, json=body, headers=headers)
        _raise_for_status(response)
        return _parse_moderation_response(response.json())
    async with httpx.AsyncClient(timeout=config.moderation_timeout) as managed:
        response = await managed.post(config.moderation_endpoint, json=body, headers=headers)
        _raise_for_status(response)
        return _parse_moderation_response(response.json())


def _raise_for_status(response: Any) -> None:
    checker = getattr(response, "raise_for_status", None)
    if callable(checker):
        checker()
    status = getattr(response, "status_code", None)
    if isinstance(status, int) and status >= 400:
        raise RuntimeError(f"moderation status {status}")


async def process_output(
    text: str,
    config: OutputSafetyConfig | None = None,
    *,
    client: Any | None = None,
    context: dict[str, Any] | None = None,
    settings: Any | None = None,
) -> OutputSafetyResult:
    """对最终回复执行脱敏与审核，返回最终可下发/持久化的回复。"""
    cfg = config or OutputSafetyConfig.from_settings(settings)
    if not cfg.enabled:
        return OutputSafetyResult(reply=text, action="none", metadata={})

    categories: list[str] = []
    reasons: list[str] = []
    degraded = False

    enabled_categories = cfg.redaction_categories if cfg.redaction_enabled else frozenset()
    redaction = redact_output(text, enabled_categories)
    working = redaction.text
    if redaction.changed:
        categories.extend(redaction.categories)

    has_blocklist = False
    secret_categories: list[str] = []
    unhandled_secret_categories: list[str] = []
    has_length = False
    external_flagged = False
    external_unavailable = False

    if cfg.moderation_enabled:
        blocklist_term_hit, blocklist_pattern_hit = _find_blocklist(text, cfg)
        has_blocklist = blocklist_term_hit or blocklist_pattern_hit
        if blocklist_term_hit:
            reasons.append("blocklist:term")
        if blocklist_pattern_hit:
            reasons.append("blocklist:pattern")
        if has_blocklist:
            categories.append("blocklist")
        # 即使脱敏关闭，也独立探测密钥以执行审核配置。
        secret_probe = redact_output(text, SECRET_CATEGORIES)
        secret_categories = [
            category for category in secret_probe.categories if category in SECRET_CATEGORIES
        ]
        for category in secret_categories:
            reasons.append(f"secret:{category}")
            if category not in categories:
                categories.append(category)
        # 已由脱敏覆盖的密钥直接替换；未被脱敏覆盖的密钥才升级为审核违例。
        unhandled_secret_categories = [
            category
            for category in secret_categories
            if not (cfg.redaction_enabled and category in cfg.redaction_categories)
        ]
        has_length = cfg.max_chars > 0 and len(text) > cfg.max_chars
        if has_length:
            reasons.append("length_limit")
            categories.append("length")
        if cfg.moderation_endpoint:
            try:
                external_flagged, external_reason = await _call_external_moderation(
                    working, cfg, client, context
                )
            except Exception as exc:  # noqa: BLE001 - 外部审核失败不能拖垮会话
                logger.warning("外部内容审核调用失败 (%s)", type(exc).__name__)
                if cfg.moderation_failure_mode == "closed":
                    external_unavailable = True
                    reasons.append("external_moderation_unavailable")
                    categories.append("external_moderation")
                else:
                    degraded = True
            else:
                if external_flagged:
                    reasons.append("external_moderation")
                    categories.append("external_moderation")
                    if external_reason:
                        # 只记录服务返回的短原因（不含待审文本）。
                        reasons.append(f"external_reason:{external_reason}")

    findings = bool(
        has_blocklist
        or unhandled_secret_categories
        or has_length
        or external_flagged
        or external_unavailable
    )
    action = "none"
    blocked = False
    redacted = False
    reply = working

    if external_unavailable or (findings and cfg.moderation_action == "block"):
        action = "block"
        blocked = True
        reply = BLOCKED_REPLY
        redacted = False
    elif findings and cfg.moderation_action == "redact":
        # 外部审核命中无法定位脱敏范围，按拦截处理。
        if external_flagged:
            action = "block"
            blocked = True
            reply = BLOCKED_REPLY
            redacted = False
        else:
            if has_blocklist:
                working = _replace_blocklist(working, cfg)
                categories.append("blocklist")
            if has_length and cfg.max_chars > 0:
                working = working[: cfg.max_chars] + "\n\n[内容已按长度限制截断]"
            if unhandled_secret_categories:
                secret_fix = redact_output(working, set(unhandled_secret_categories))
                working = secret_fix.text
                for category in secret_fix.categories:
                    if category not in categories:
                        categories.append(category)
            reply = working
            action = "redact"
            redacted = working != text
    elif findings and cfg.moderation_action == "warn":
        action = "warn"
        reply = working
        redacted = working != text
    elif redaction.changed:
        action = "redact"
        reply = working
        redacted = True

    # 去重并保持稳定顺序。
    categories = list(dict.fromkeys(categories))
    reasons = list(dict.fromkeys(reasons))

    if action == "none" and not degraded:
        return OutputSafetyResult(
            reply=reply, action="none", categories=[], reasons=[], metadata={}
        )

    metadata: dict[str, Any] = {
        "blocked": blocked,
        "action": action,
        "redacted": redacted,
        "categories": categories,
        "reasons": reasons,
    }
    if degraded:
        metadata["degraded"] = True
    return OutputSafetyResult(
        reply=reply,
        action=action,
        blocked=blocked,
        redacted=redacted,
        categories=categories,
        reasons=reasons,
        metadata=metadata,
    )


# ---------------------------------------------------------------------------
# 流式脱敏
# ---------------------------------------------------------------------------

# 这些字符可能属于密钥、邮箱、URL、JWT 等跨分片 token；尾部出现时先缓存。
_TOKEN_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._~+/=@?&%#:-"
)
_NUMERIC_CHAIN_SUFFIX_RE = re.compile(r"(?<![A-Za-z0-9])(?:\+?\d[\d \-\t]*)$")
_KEYWORD_SUFFIX_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=@?&%#:-]*$"),
    re.compile(r"(?i)\bAuthorization\s*:\s*[A-Za-z0-9._~+/=@?&%#:-]*$"),
    re.compile(
        r"(?i)[\"']?\b(?:api[_-]?key|apikey|password|passwd|pwd|secret|token|"
        r"access[_-]?token|refresh[_-]?token|client[_-]?secret)\b[\"']?"
        r"\s*[:=]\s*[\"'`]?[A-Za-z0-9._~+/=@?&%#:-]*$"
    ),
    re.compile(r"(?:密码|口令|密钥|令牌)\s*[:：=]\s*[\"'`]?[A-Za-z0-9._~+/=@?&%#:-]*$"),
)
_SENSITIVE_KEYWORDS: tuple[str, ...] = (
    "bearer",
    "authorization",
    "api_key",
    "apikey",
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "client_secret",
    "密码",
    "口令",
    "密钥",
    "令牌",
)


class StreamingRedactor:
    """增量脱敏器：延迟输出可能跨分片命中的尾部，保证不泄漏敏感片段。"""

    def __init__(
        self,
        categories: Iterable[str] | None = None,
        *,
        literal_terms: Sequence[str] = (),
        literal_replacement: str = BLOCKLIST_PLACEHOLDER,
    ):
        self._categories = _normalize_categories(categories)
        self._literal_terms = tuple(
            dict.fromkeys(term.strip() for term in literal_terms if term and term.strip())
        )
        self._literal_replacement = literal_replacement
        self._buffer = ""

    def _redact_segment(self, segment: str) -> str:
        if not segment:
            return ""
        result = redact_output(segment, self._categories).text
        for term in self._literal_terms:
            result = re.sub(re.escape(term), self._literal_replacement, result, flags=re.IGNORECASE)
        return result

    def _held_start(self) -> int:
        buffer = self._buffer
        size = len(buffer)
        starts: list[int] = []
        # 尾部 ASCII token（可能继续增长为密钥/邮箱/JWT/URL）。
        index = size
        while index > 0 and buffer[index - 1] in _TOKEN_CHARS:
            index -= 1
        if index < size:
            starts.append(index)
        # 带空格/连字符的数字串（电话/银行卡/身份证）。
        match = _NUMERIC_CHAIN_SUFFIX_RE.search(buffer)
        if match is not None:
            starts.append(match.start())
        # 敏感关键字后等待值（Bearer / password: 等）。
        for pattern in _KEYWORD_SUFFIX_PATTERNS:
            match = pattern.search(buffer)
            if match is not None:
                starts.append(match.start())
        # 敏感关键字本身可能被分片切开（如“密”+“码：”），回退到前缀/完整词起点。
        lowered_buffer = buffer.lower()
        for keyword in _SENSITIVE_KEYWORDS:
            for length in range(min(len(lowered_buffer), len(keyword)), 0, -1):
                if lowered_buffer.endswith(keyword[:length]):
                    starts.append(size - length)
                    break
        # 禁用词前缀回退，避免多字词被分片切开。
        if self._literal_terms:
            lowered = buffer.lower()
            earliest = size
            for term in self._literal_terms:
                lowered_term = term.lower()
                for length in range(min(len(lowered), len(lowered_term) - 1), 0, -1):
                    if lowered.endswith(lowered_term[:length]):
                        earliest = min(earliest, size - length)
                        break
            if earliest < size:
                starts.append(earliest)
        if not starts:
            return size
        return min(starts)

    def feed(self, chunk: str) -> str:
        """接收一段正文增量，返回可安全下发的脱敏片段（可能为空）。"""
        if not chunk:
            return ""
        self._buffer += chunk
        cut = self._held_start()
        if cut <= 0:
            return ""
        segment = self._buffer[:cut]
        self._buffer = self._buffer[cut:]
        return self._redact_segment(segment)

    def flush(self) -> str:
        """结束流时输出并脱敏剩余缓冲。"""
        segment = self._buffer
        self._buffer = ""
        return self._redact_segment(segment)


def build_streaming_redactor(config: OutputSafetyConfig | None) -> StreamingRedactor | None:
    """按配置构造流式脱敏器；无需处理时返回 None。"""
    cfg = config or OutputSafetyConfig()
    if not cfg.enabled:
        return None
    categories = cfg.redaction_categories if cfg.redaction_enabled else ()
    literal_terms: tuple[str, ...] = ()
    if cfg.moderation_enabled and cfg.moderation_action in ("block", "redact"):
        literal_terms = tuple(cfg.blocklist_terms)
    if not categories and not literal_terms:
        return None
    return StreamingRedactor(categories, literal_terms=literal_terms)


__all__ = [
    "BLOCKED_REPLY",
    "DEFAULT_REDACTION_CATEGORIES",
    "REDACTION_CATEGORIES",
    "OutputSafetyConfig",
    "OutputSafetyResult",
    "RedactionResult",
    "SECRET_CATEGORIES",
    "StreamingRedactor",
    "build_streaming_redactor",
    "process_output",
    "redact_data",
    "redact_output",
    "redact_text",
]
