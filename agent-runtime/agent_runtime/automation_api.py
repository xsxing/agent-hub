"""定时任务、Webhook 与批量运行 REST API。

``management_router`` 中的端点全部要求 JWT（由 app.py 挂载时统一鉴权并写入
``request.state.user`` / ``request.state.token``）；``webhook_trigger_router``
的触发端点不使用 JWT，改用 ``X-Webhook-Secret`` 头做常数时间密钥校验。
"""

from __future__ import annotations

from typing import Any, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from .agents import get_agent
from .approvals.tokens import encrypt_token
from .background_tokens import BackgroundTokenError, fetch_background_refresh_token
from .batches import (
    batch_payload,
    create_batch,
    get_owned_batch,
    list_batches,
    load_items,
)
from .cron import CronError
from .extensions import get_session
from .framework.config import Settings
from .scheduled_tasks import (
    create_task,
    delete_task,
    get_owned_task,
    list_runs,
    list_tasks,
    run_payload,
    task_payload,
    update_task,
    validate_cron,
)
from .webhooks import (
    WebhookRateLimited,
    create_delivery,
    create_webhook,
    delivery_payload,
    get_active_webhook,
    get_owned_webhook,
    list_deliveries,
    list_webhooks,
    revoke_webhook,
    verify_secret,
    webhook_payload,
)
from .workspaces.service import get_owned_workspace

management_router = APIRouter(tags=["automation"])
webhook_trigger_router = APIRouter(tags=["webhooks"])

_OPTION_KEYS = (
    "display_message",
    "draft_session_id",
    "skill_ids",
    "kb_ids",
    "file_refs",
    "session_refs",
    "web_search",
    "web_search_provider",
)
_LIST_OPTION_KEYS = ("skill_ids", "kb_ids", "file_refs", "session_refs")


def _error(status_code: int, code: str, message: str) -> NoReturn:
    raise HTTPException(status_code=status_code, detail={"code": code, "message": message})


def _current_user(request: Request) -> dict:
    user = getattr(request.state, "user", None)
    if not isinstance(user, dict) or user.get("id") is None:
        _error(401, "unauthorized", "未认证或令牌无效")
    return user


async def _require_encrypted_tokens(request: Request) -> tuple[str, str]:
    """返回 (加密后的 access token, 加密后的专属 refresh token)。

    每次创建/更新资源都向 Hub Server 申请一个独立后台 refresh token，避免与
    浏览器登录态或其他资源共享一次性轮换凭证。
    """
    token = getattr(request.state, "token", None)
    if not isinstance(token, str) or not token:
        _error(401, "unauthorized", "未认证或令牌无效")
    encrypted_access = encrypt_token(token)
    if not encrypted_access:
        _error(
            503,
            "token_encryption_unavailable",
            "未配置令牌加密密钥，无法保存后续运行所需的用户令牌",
        )
    hub_url = request.app.config.get("HUB_SERVER_URL")
    if not isinstance(hub_url, str) or not hub_url:
        _error(502, "auth_unavailable", "登录服务地址未配置")
    try:
        refresh_raw = await fetch_background_refresh_token(
            hub_url,
            token,
            client=getattr(request.app.state, "http_client", None),
        )
    except BackgroundTokenError as exc:
        if exc.kind == "auth":
            _error(401, "unauthorized", "登录令牌已失效，请重新登录")
        _error(502, "auth_unavailable", "登录服务暂时不可用，请稍后再试")
    encrypted_refresh = encrypt_token(refresh_raw)
    if not encrypted_refresh:
        _error(
            503,
            "token_encryption_unavailable",
            "未配置令牌加密密钥，无法保存后续运行所需的用户令牌",
        )
    return encrypted_access, encrypted_refresh


def _settings(request: Request) -> Settings:
    settings = request.app.config.get("AGENT_SETTINGS")
    return settings if isinstance(settings, Settings) else Settings()


def _validate_agent(value: Any, *, field: str = "agent") -> str:
    if not isinstance(value, str) or not value.strip():
        _error(400, "invalid_request", f"{field} 必须是非空字符串")
    name = value.strip()
    if get_agent(name) is None:
        _error(400, "invalid_agent", f"agent 不存在：{name}")
    return name


def _validate_name(value: Any, *, field: str = "name", max_length: int = 120) -> str:
    if not isinstance(value, str) or not value.strip():
        _error(400, "invalid_request", f"{field} 必须是非空字符串")
    cleaned = value.strip()
    if len(cleaned) > max_length:
        _error(400, "invalid_request", f"{field} 不能超过 {max_length} 个字符")
    return cleaned


def _validate_message(value: Any, *, field: str = "message") -> str:
    if not isinstance(value, str) or not value.strip():
        _error(400, "invalid_request", f"{field} 必须是非空字符串")
    return value


def _validate_bool(value: Any, *, field: str) -> bool:
    if not isinstance(value, bool):
        _error(400, "invalid_request", f"{field} 必须是布尔值")
    return value


def _validate_optional_str(value: Any, *, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        _error(400, "invalid_request", f"{field} 必须是非空字符串或 null")
    return value


async def _validate_optional_workspace(
    session: AsyncSession, value: Any, user_id: int, *, field: str = "workspace_id"
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        _error(400, "invalid_request", f"{field} 必须是非空字符串或 null")
    row = await get_owned_workspace(session, value, user_id)
    if row is None:
        _error(404, "workspace_not_found", "工作区不存在")
    return row.id


def _normalize_options(data: dict[str, Any], *, source: str) -> dict[str, Any]:
    options: dict[str, Any] = {}
    for key in _OPTION_KEYS:
        if key not in data or data[key] is None:
            continue
        value = data[key]
        if key in _LIST_OPTION_KEYS:
            if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                _error(400, "invalid_request", f"{source}.{key} 必须是字符串数组")
        elif key == "web_search":
            if not isinstance(value, bool):
                _error(400, "invalid_request", f"{source}.web_search 必须是布尔值")
        elif key == "web_search_provider":
            if not isinstance(value, str) or value not in ("", "deepseek", "tavily"):
                _error(
                    400,
                    "invalid_request",
                    f"{source}.web_search_provider 只能是 deepseek 或 tavily",
                )
        elif not isinstance(value, str):
            _error(400, "invalid_request", f"{source}.{key} 必须是字符串")
        options[key] = "" if key == "web_search_provider" and value == "" else value
    return options


class ScheduledTaskBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    agent: Any = None
    workspace_id: Any = None
    name: Any = None
    message: Any = None
    prompt: Any = None
    cron_expression: Any = None
    enabled: Any = None


class WebhookBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    agent: Any = None
    workspace_id: Any = None
    name: Any = None
    enabled: Any = None


class WebhookTriggerBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: Any = None
    prompt: Any = None
    session_id: Any = None
    workspace_id: Any = None
    display_message: Any = None
    draft_session_id: Any = None
    skill_ids: Any = None
    kb_ids: Any = None
    file_refs: Any = None
    session_refs: Any = None
    web_search: Any = None
    web_search_provider: Any = None


class BatchBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: Any = None
    items: Any = None


# ---------------------------------------------------------------------------
# 定时任务
# ---------------------------------------------------------------------------


@management_router.post("/api/scheduled-tasks", status_code=201)
async def create_scheduled_task(
    body: ScheduledTaskBody,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = _current_user(request)
    agent = _validate_agent(body.agent)
    name = _validate_name(body.name)
    raw_message = body.message if body.message is not None else body.prompt
    message = _validate_message(raw_message)
    workspace_id = await _validate_optional_workspace(session, body.workspace_id, user["id"])
    enabled = True if body.enabled is None else _validate_bool(body.enabled, field="enabled")
    if not isinstance(body.cron_expression, str):
        _error(400, "invalid_cron", "cron_expression 必须是 5 字段 cron 字符串")
    try:
        cron_expression, _ = validate_cron(body.cron_expression)
    except CronError as exc:
        _error(400, "invalid_cron", str(exc))
    encrypted, encrypted_refresh = await _require_encrypted_tokens(request)
    task = await create_task(
        session,
        user_id=user["id"],
        agent=agent,
        workspace_id=workspace_id,
        name=name,
        message=message,
        cron_expression=cron_expression,
        enabled=enabled,
        encrypted_token=encrypted,
        encrypted_refresh_token=encrypted_refresh,
    )
    return task_payload(task)


@management_router.get("/api/scheduled-tasks")
async def list_scheduled_tasks(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = _current_user(request)
    rows = await list_tasks(session, user["id"])
    return [task_payload(row) for row in rows]


@management_router.get("/api/scheduled-tasks/{task_id}")
async def get_scheduled_task(
    task_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = _current_user(request)
    task = await get_owned_task(session, task_id, user["id"])
    if task is None:
        _error(404, "not_found", "定时任务不存在")
    return task_payload(task)


@management_router.patch("/api/scheduled-tasks/{task_id}")
async def patch_scheduled_task(
    task_id: str,
    body: ScheduledTaskBody,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = _current_user(request)
    task = await get_owned_task(session, task_id, user["id"])
    if task is None:
        _error(404, "not_found", "定时任务不存在")
    fields = body.model_fields_set
    changes: dict[str, Any] = {}
    if "agent" in fields:
        changes["agent"] = _validate_agent(body.agent)
    if "name" in fields:
        changes["name"] = _validate_name(body.name)
    if "message" in fields or "prompt" in fields:
        raw_message = body.message if "message" in fields else body.prompt
        changes["message"] = _validate_message(raw_message)
    if "cron_expression" in fields:
        if not isinstance(body.cron_expression, str):
            _error(400, "invalid_cron", "cron_expression 必须是 5 字段 cron 字符串")
        changes["cron_expression"] = body.cron_expression
    if "enabled" in fields:
        changes["enabled"] = _validate_bool(body.enabled, field="enabled")
    if "workspace_id" in fields:
        changes["workspace_id"] = await _validate_optional_workspace(
            session, body.workspace_id, user["id"]
        )
    encrypted, encrypted_refresh = await _require_encrypted_tokens(request)
    try:
        task = await update_task(
            session,
            task,
            changes,
            encrypted_token=encrypted,
            encrypted_refresh_token=encrypted_refresh,
        )
    except CronError as exc:
        _error(400, "invalid_cron", str(exc))
    return task_payload(task)


@management_router.delete("/api/scheduled-tasks/{task_id}")
async def remove_scheduled_task(
    task_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = _current_user(request)
    task = await get_owned_task(session, task_id, user["id"])
    if task is None:
        _error(404, "not_found", "定时任务不存在")
    await delete_task(session, task)
    return {"deleted": True, "id": task_id}


@management_router.get("/api/scheduled-tasks/{task_id}/runs")
async def list_scheduled_task_runs(
    task_id: str,
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    user = _current_user(request)
    task = await get_owned_task(session, task_id, user["id"])
    if task is None:
        _error(404, "not_found", "定时任务不存在")
    rows = await list_runs(session, task_id, limit=limit, offset=offset)
    return [run_payload(row) for row in rows]


# ---------------------------------------------------------------------------
# Webhook 管理（JWT）与公开触发端点
# ---------------------------------------------------------------------------


@management_router.post("/api/webhooks", status_code=201)
async def create_webhook_endpoint(
    body: WebhookBody,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = _current_user(request)
    agent = _validate_agent(body.agent)
    name = _validate_name(body.name)
    workspace_id = await _validate_optional_workspace(session, body.workspace_id, user["id"])
    enabled = True if body.enabled is None else _validate_bool(body.enabled, field="enabled")
    encrypted, encrypted_refresh = await _require_encrypted_tokens(request)
    row, secret = await create_webhook(
        session,
        user_id=user["id"],
        agent=agent,
        workspace_id=workspace_id,
        name=name,
        encrypted_token=encrypted,
        encrypted_refresh_token=encrypted_refresh,
        enabled=enabled,
    )
    return webhook_payload(row, secret=secret)


@management_router.get("/api/webhooks")
async def list_webhooks_endpoint(
    request: Request,
    include_revoked: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
):
    user = _current_user(request)
    rows = await list_webhooks(session, user["id"], include_revoked=include_revoked)
    return [webhook_payload(row) for row in rows]


@management_router.get("/api/webhooks/{webhook_id}")
async def get_webhook_endpoint(
    webhook_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = _current_user(request)
    row = await get_owned_webhook(session, webhook_id, user["id"])
    if row is None:
        _error(404, "not_found", "Webhook 不存在")
    return webhook_payload(row)


@management_router.delete("/api/webhooks/{webhook_id}")
async def revoke_webhook_endpoint(
    webhook_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = _current_user(request)
    row = await get_owned_webhook(session, webhook_id, user["id"])
    if row is None:
        _error(404, "not_found", "Webhook 不存在")
    row = await revoke_webhook(session, row)
    return {"deleted": True, **webhook_payload(row)}


@management_router.get("/api/webhooks/{webhook_id}/deliveries")
async def list_webhook_deliveries_endpoint(
    webhook_id: str,
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    user = _current_user(request)
    row = await get_owned_webhook(session, webhook_id, user["id"])
    if row is None:
        _error(404, "not_found", "Webhook 不存在")
    rows = await list_deliveries(session, webhook_id, limit=limit, offset=offset)
    return [delivery_payload(item) for item in rows]


@webhook_trigger_router.post("/api/webhooks/{webhook_id}", status_code=202)
async def trigger_webhook_endpoint(
    webhook_id: str,
    body: WebhookTriggerBody,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    webhook = await get_active_webhook(session, webhook_id)
    if webhook is None:
        _error(404, "not_found", "Webhook 不存在或已停用")
    if not verify_secret(webhook, request.headers.get("X-Webhook-Secret")):
        _error(401, "unauthorized", "Webhook 密钥无效")
    raw_message = body.message if body.message is not None else body.prompt
    message = _validate_message(raw_message)
    session_id = _validate_optional_str(body.session_id, field="session_id")
    workspace_id = _validate_optional_str(body.workspace_id, field="workspace_id")
    options = _normalize_options(body.model_dump(exclude_none=True), source="body")
    payload: dict[str, Any] = {"message": message}
    if session_id is not None:
        payload["session_id"] = session_id
    if workspace_id is not None:
        payload["workspace_id"] = workspace_id
    payload.update(options)
    settings = _settings(request)
    try:
        delivery = await create_delivery(
            session,
            webhook_id=webhook.id,
            payload=payload,
            rate_limit_per_minute=settings.webhook_rate_limit_per_minute,
        )
    except WebhookRateLimited:
        raise HTTPException(
            status_code=429,
            detail={"code": "rate_limited", "message": "Webhook 触发过于频繁，请稍后再试"},
            headers={"Retry-After": "60"},
        ) from None
    return {"delivery_id": delivery.id, "status": "queued"}


# ---------------------------------------------------------------------------
# 批量运行
# ---------------------------------------------------------------------------


@management_router.post("/api/batches", status_code=202)
async def create_batch_endpoint(
    body: BatchBody,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = _current_user(request)
    settings = _settings(request)
    if not isinstance(body.items, list):
        _error(400, "invalid_request", "items 必须是数组")
    if not body.items:
        _error(400, "invalid_batch", "items 不能为空")
    if len(body.items) > settings.batch_max_items:
        _error(
            400,
            "batch_too_many",
            f"一次最多提交 {settings.batch_max_items} 个批量条目",
        )
    name: str | None = None
    if body.name is not None:
        if not isinstance(body.name, str):
            _error(400, "invalid_request", "name 必须是字符串或 null")
        name = body.name.strip() or None
    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(body.items):
        if not isinstance(raw, dict):
            _error(400, "invalid_request", f"items[{index}] 必须是对象")
        agent = _validate_agent(raw.get("agent"), field=f"items[{index}].agent")
        raw_message = raw.get("message") if "message" in raw else raw.get("prompt")
        message = _validate_message(raw_message, field=f"items[{index}].message")
        session_id = _validate_optional_str(
            raw.get("session_id"), field=f"items[{index}].session_id"
        )
        workspace_id = await _validate_optional_workspace(
            session,
            raw.get("workspace_id"),
            user["id"],
            field=f"items[{index}].workspace_id",
        )
        options = _normalize_options(raw, source=f"items[{index}]")
        normalized.append(
            {
                "agent": agent,
                "message": message,
                "session_id": session_id,
                "workspace_id": workspace_id,
                "options": options,
            }
        )
    encrypted, encrypted_refresh = await _require_encrypted_tokens(request)
    batch = await create_batch(
        session,
        user_id=user["id"],
        name=name,
        items=normalized,
        encrypted_token=encrypted,
        encrypted_refresh_token=encrypted_refresh,
    )
    items = await load_items(session, batch.id)
    return batch_payload(batch, items)


@management_router.get("/api/batches")
async def list_batches_endpoint(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = _current_user(request)
    rows = await list_batches(session, user["id"])
    payloads = []
    for row in rows:
        items = await load_items(session, row.id)
        payloads.append(batch_payload(row, items))
    return payloads


@management_router.get("/api/batches/{batch_id}")
async def get_batch_endpoint(
    batch_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    user = _current_user(request)
    batch = await get_owned_batch(session, batch_id, user["id"])
    if batch is None:
        _error(404, "not_found", "批量任务不存在")
    items = await load_items(session, batch.id)
    return batch_payload(batch, items)


__all__ = ["management_router", "webhook_trigger_router"]
