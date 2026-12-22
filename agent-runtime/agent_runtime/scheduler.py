"""后台调度 worker：定时任务、Webhook 投递与批量运行。

同一进程内的 ``SchedulerWorker`` 在 app lifespan 中启停（``AGENT_SCHEDULER_ENABLED``
控制），每个轮询周期顺序处理三类队列：

1. 到期且有 ``enabled`` 的定时任务（``FOR UPDATE SKIP LOCKED`` 原子领取）；
2. ``queued`` 的 Webhook 投递；
3. ``queued`` 的批量运行条目（按创建时间与位置顺序执行）。

实际 agent 运行复用 app 注入的 ``app.state.run_agent_turn``（与 HTTP 聊天端点
同一套校验/事件/用量/memory 流程）。任务/Webhook/批次只保存创建者令牌的 Fernet
密文，执行前解密并通过可插拔的 ``app.state.auth_provider`` 重新校验用户，令牌
过期或解不开时记录错误 ``token_expired``。
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
from dataclasses import dataclass
from typing import Any, Protocol

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select

from . import mcp_tools
from .approvals.tokens import decrypt_token, encrypt_token
from .background_tokens import (
    BackgroundTokenError,
    refresh_token_pair,
)
from .batches import claim_queued_items, finish_batch_item
from .deepseek import DeepseekError
from .extensions import reset_session_factory, set_session_factory
from .framework.llm import LLMGatewayError
from .models import BatchJob, ScheduledTask, Webhook
from .scheduled_tasks import claim_due_tasks, finish_task_run
from .webhooks import claim_queued_deliveries, finish_delivery

logger = logging.getLogger(__name__)

MAX_RESULT_CHARS = 2000
DEFAULT_MAX_ITEMS_PER_TICK = 50


class TokenExpiredError(Exception):
    """保存的用户令牌已失效或无法解密。"""


class AuthServiceError(Exception):
    """鉴权服务不可用（不应判定为令牌过期）。"""


class AuthProvider(Protocol):
    """可插拔鉴权提供者：未来接入 API Key 时替换 ``app.state.auth_provider``。"""

    async def resolve_user(self, token: str) -> dict[str, Any]: ...


@dataclass
class ExecutionResult:
    status: str  # completed / error / cancelled
    run_id: str | None = None
    session_id: str | None = None
    result: str | None = None
    error: str | None = None


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _truncate(text: str) -> str:
    if len(text) <= MAX_RESULT_CHARS:
        return text
    return text[: MAX_RESULT_CHARS - 3] + "..."


def _build_chat_body(
    message: str,
    *,
    session_id: str | None,
    workspace_id: str | None,
    options: dict[str, Any] | None,
):
    """在运行时按需导入 ChatBody，避免 app <-> scheduler 循环导入。"""
    from .app import ChatBody

    params: dict[str, Any] = {
        "message": message,
        "session_id": session_id,
        "workspace_id": workspace_id,
    }
    allowed = (
        "display_message",
        "draft_session_id",
        "skill_ids",
        "kb_ids",
        "file_refs",
        "session_refs",
        "web_search",
        "web_search_provider",
    )
    if options:
        for key in allowed:
            if key in options and options[key] is not None:
                params[key] = options[key]
    try:
        return ChatBody(**params)
    except ValidationError:
        return None


def _http_error_result(exc: HTTPException) -> ExecutionResult:
    detail = exc.detail
    code = "http_error"
    if isinstance(detail, dict):
        raw = detail.get("code")
        if isinstance(raw, str) and raw:
            code = raw
    return ExecutionResult(status="error", error=code)


def _payload_result(payload: Any) -> ExecutionResult:
    if not isinstance(payload, dict):
        return ExecutionResult(status="error", error="internal_error")
    run_id = payload.get("run_id") if isinstance(payload.get("run_id"), str) else None
    session_id = payload.get("session_id") if isinstance(payload.get("session_id"), str) else None
    status = payload.get("status")
    if status == "completed":
        reply = payload.get("reply")
        return ExecutionResult(
            status="completed",
            run_id=run_id,
            session_id=session_id,
            result=_truncate(reply if isinstance(reply, str) else ""),
        )
    if status == "requires_approval":
        return ExecutionResult(
            status="error",
            run_id=run_id,
            session_id=session_id,
            error="requires_approval",
        )
    return ExecutionResult(
        status="error", run_id=run_id, session_id=session_id, error="internal_error"
    )


class SchedulerWorker:
    """周期领取并执行定时任务 / Webhook 投递 / 批量条目。"""

    def __init__(
        self,
        app: Any,
        *,
        poll_seconds: float = 30.0,
        max_items_per_tick: int = DEFAULT_MAX_ITEMS_PER_TICK,
    ):
        self._app = app
        self._poll_seconds = max(0.01, float(poll_seconds))
        self._max_items_per_tick = max(1, int(max_items_per_tick))
        self._task: asyncio.Task[None] | None = None

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if not self.is_running:
            self._task = asyncio.create_task(self._run(), name="agent-scheduler")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _run(self) -> None:
        logger.info("agent scheduler worker started (poll=%ss)", self._poll_seconds)
        while True:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - 单轮失败不终止 worker
                logger.exception("调度 worker 轮询失败")
            await asyncio.sleep(self._poll_seconds)

    async def run_once(self, now: dt.datetime | None = None) -> dict[str, int]:
        """处理一轮当前已到期/排队的条目；返回各类处理数量。"""
        current = now or _now()
        factory = self._app.state.sessionmaker
        counts = {"tasks": 0, "deliveries": 0, "batch_items": 0}

        async with factory() as session:
            claimed_tasks = await claim_due_tasks(session, current, limit=self._max_items_per_tick)
        for claimed in claimed_tasks:
            await self._run_scheduled_task(claimed)
            counts["tasks"] += 1

        async with factory() as session:
            deliveries = await claim_queued_deliveries(
                session, current, limit=self._max_items_per_tick
            )
        for delivery in deliveries:
            await self._run_delivery(delivery)
            counts["deliveries"] += 1

        async with factory() as session:
            items = await claim_queued_items(session, current, limit=self._max_items_per_tick)
        for item in items:
            await self._run_batch_item(item)
            counts["batch_items"] += 1
        return counts

    async def _refresh_credentials(
        self,
        *,
        owner_type: str | None,
        owner_id: str | None,
        refresh_token_raw: str,
    ) -> tuple[str, str]:
        """用 refresh token 换新凭证；有归属资源时锁行并把新密文写回。

        返回 (new_access_token, new_refresh_token_raw)；写回失败/被拒分别抛出
        TokenExpiredError / AuthServiceError。
        """
        hub_url = self._app.config.get("HUB_SERVER_URL")
        if not isinstance(hub_url, str) or not hub_url:
            raise AuthServiceError("auth_unavailable")
        client = getattr(self._app.state, "http_client", None)
        model: Any = {
            "scheduled_task": ScheduledTask,
            "webhook": Webhook,
            "batch": BatchJob,
        }.get(owner_type or "")
        if model is None or not owner_id:
            try:
                return await refresh_token_pair(hub_url, refresh_token_raw, client=client)
            except BackgroundTokenError as exc:
                if exc.kind == "auth":
                    raise TokenExpiredError("token_expired") from None
                raise AuthServiceError("auth_unavailable") from None

        async with self._app.state.sessionmaker() as session:
            # 行锁串行化多 worker 对同一资源的一次性 refresh token 轮换。
            row = await session.scalar(select(model).where(model.id == owner_id).with_for_update())
            if row is None:
                raise TokenExpiredError("token_expired")
            latest_cipher = row.encrypted_refresh_token
            latest_raw = decrypt_token(latest_cipher) if latest_cipher else refresh_token_raw
            if not latest_raw:
                raise TokenExpiredError("token_expired")
            try:
                new_access, new_refresh = await refresh_token_pair(
                    hub_url, latest_raw, client=client
                )
            except BackgroundTokenError as exc:
                if exc.kind == "auth":
                    raise TokenExpiredError("token_expired") from None
                raise AuthServiceError("auth_unavailable") from None
            new_access_cipher = encrypt_token(new_access)
            new_refresh_cipher = encrypt_token(new_refresh)
            if not new_access_cipher or not new_refresh_cipher:
                raise AuthServiceError("auth_unavailable")
            row.encrypted_token = new_access_cipher
            row.encrypted_refresh_token = new_refresh_cipher
            await session.commit()
            return new_access, new_refresh

    async def _execute(
        self,
        *,
        agent: str,
        encrypted_token: str | None,
        encrypted_refresh_token: str | None = None,
        owner_type: str | None = None,
        owner_id: str | None = None,
        message: Any,
        session_id: Any = None,
        workspace_id: Any = None,
        options: dict[str, Any] | None = None,
    ) -> ExecutionResult:
        token = decrypt_token(encrypted_token)
        refresh_raw = decrypt_token(encrypted_refresh_token)
        provider = getattr(self._app.state, "auth_provider", None)
        if provider is None:
            return ExecutionResult(status="error", error="auth_unavailable")
        user: dict[str, Any] | None = None
        if token:
            try:
                user = await provider.resolve_user(token)
            except TokenExpiredError:
                user = None
            except AuthServiceError:
                return ExecutionResult(status="error", error="auth_unavailable")
            except Exception as exc:  # noqa: BLE001 - 鉴权异常不终止 worker
                logger.warning("后台任务鉴权失败 (%s)", type(exc).__name__)
                return ExecutionResult(status="error", error="auth_unavailable")
        if user is None:
            if not refresh_raw:
                return ExecutionResult(status="error", error="token_expired")
            try:
                token, refresh_raw = await self._refresh_credentials(
                    owner_type=owner_type,
                    owner_id=owner_id,
                    refresh_token_raw=refresh_raw,
                )
            except TokenExpiredError:
                return ExecutionResult(status="error", error="token_expired")
            except AuthServiceError:
                return ExecutionResult(status="error", error="auth_unavailable")
            try:
                user = await provider.resolve_user(token)
            except TokenExpiredError:
                return ExecutionResult(status="error", error="token_expired")
            except AuthServiceError:
                return ExecutionResult(status="error", error="auth_unavailable")
            except Exception as exc:  # noqa: BLE001
                logger.warning("后台任务刷新后鉴权失败 (%s)", type(exc).__name__)
                return ExecutionResult(status="error", error="auth_unavailable")
        assert token is not None

        if not isinstance(message, str) or not message.strip():
            return ExecutionResult(status="error", error="invalid_request")
        if session_id is not None and not isinstance(session_id, str):
            return ExecutionResult(status="error", error="invalid_request")
        if workspace_id is not None and not isinstance(workspace_id, str):
            return ExecutionResult(status="error", error="invalid_request")
        body = _build_chat_body(
            message,
            session_id=session_id,
            workspace_id=workspace_id,
            options=options,
        )
        if body is None:
            return ExecutionResult(status="error", error="invalid_request")
        run_turn = getattr(self._app.state, "run_agent_turn", None)
        if run_turn is None:
            return ExecutionResult(status="error", error="runner_unavailable")

        http_token = None
        client = getattr(self._app.state, "http_client", None)
        if client is not None:
            http_token = mcp_tools.set_http_client(client)
        factory_token = set_session_factory(self._app.state.sessionmaker)
        try:
            async with self._app.state.sessionmaker() as session:
                try:
                    payload = await run_turn(agent, body, token, user, session)
                except HTTPException as exc:
                    await session.rollback()
                    return _http_error_result(exc)
                except asyncio.CancelledError:
                    with contextlib.suppress(Exception):
                        await session.rollback()
                    raise
                except (LLMGatewayError, DeepseekError) as exc:
                    with contextlib.suppress(Exception):
                        await session.rollback()
                    kind = getattr(exc, "kind", None)
                    error = "llm_timeout" if kind == "timeout" else "llm_unavailable"
                    return ExecutionResult(status="error", error=error)
                except mcp_tools.ToolAuthError:
                    with contextlib.suppress(Exception):
                        await session.rollback()
                    return ExecutionResult(status="error", error="token_expired")
                except Exception as exc:  # noqa: BLE001 - 单个后台运行失败不终止 worker
                    with contextlib.suppress(Exception):
                        await session.rollback()
                    logger.exception("后台 agent 运行失败 agent=%s (%s)", agent, type(exc).__name__)
                    return ExecutionResult(status="error", error="internal_error")
        finally:
            reset_session_factory(factory_token)
            if http_token is not None:
                mcp_tools.reset_http_client(http_token)
        return _payload_result(payload)

    async def _run_scheduled_task(self, claimed: dict[str, Any]) -> None:
        try:
            outcome = await self._execute(
                agent=claimed["agent"],
                encrypted_token=claimed["encrypted_token"],
                encrypted_refresh_token=claimed.get("encrypted_refresh_token"),
                owner_type="scheduled_task",
                owner_id=claimed["task_id"],
                message=claimed["message"],
                workspace_id=claimed["workspace_id"],
            )
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                async with self._app.state.sessionmaker() as session:
                    await finish_task_run(
                        session,
                        task_id=claimed["task_id"],
                        task_run_id=claimed["task_run_id"],
                        status="cancelled",
                        error="cancelled",
                    )
            raise
        async with self._app.state.sessionmaker() as session:
            await finish_task_run(
                session,
                task_id=claimed["task_id"],
                task_run_id=claimed["task_run_id"],
                status=outcome.status,
                result=outcome.result,
                error=outcome.error,
                run_id=outcome.run_id,
            )

    async def _run_delivery(self, delivery: dict[str, Any]) -> None:
        async with self._app.state.sessionmaker() as session:
            webhook = await session.get(Webhook, delivery["webhook_id"])
            if webhook is None or webhook.revoked_at is not None or not webhook.enabled:
                await finish_delivery(
                    session,
                    delivery_id=delivery["delivery_id"],
                    status="error",
                    error="webhook_revoked",
                )
                return
            agent = webhook.agent
            configured_workspace = webhook.workspace_id
            encrypted_token = webhook.encrypted_token
            encrypted_refresh_token = webhook.encrypted_refresh_token

        payload = delivery.get("payload") or {}
        workspace_id = (
            configured_workspace
            if configured_workspace is not None
            else payload.get("workspace_id")
        )
        options = {
            key: value
            for key, value in payload.items()
            if key not in ("message", "session_id", "workspace_id")
        }
        try:
            outcome = await self._execute(
                agent=agent,
                encrypted_token=encrypted_token,
                encrypted_refresh_token=encrypted_refresh_token,
                owner_type="webhook",
                owner_id=delivery["webhook_id"],
                message=payload.get("message"),
                session_id=payload.get("session_id"),
                workspace_id=workspace_id,
                options=options,
            )
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                async with self._app.state.sessionmaker() as session:
                    await finish_delivery(
                        session,
                        delivery_id=delivery["delivery_id"],
                        status="cancelled",
                        error="cancelled",
                    )
            raise
        async with self._app.state.sessionmaker() as session:
            await finish_delivery(
                session,
                delivery_id=delivery["delivery_id"],
                status=outcome.status,
                run_id=outcome.run_id,
                error=outcome.error,
            )

    async def _run_batch_item(self, item: dict[str, Any]) -> None:
        async with self._app.state.sessionmaker() as session:
            batch = await session.get(BatchJob, item["batch_id"])
            if batch is None:
                return
            encrypted_token = batch.encrypted_token
            encrypted_refresh_token = batch.encrypted_refresh_token
        try:
            outcome = await self._execute(
                agent=item["agent"],
                encrypted_token=encrypted_token,
                encrypted_refresh_token=encrypted_refresh_token,
                owner_type="batch",
                owner_id=item["batch_id"],
                message=item["message"],
                session_id=item["session_id"],
                workspace_id=item["workspace_id"],
                options=item.get("options") or None,
            )
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                async with self._app.state.sessionmaker() as session:
                    await finish_batch_item(
                        session,
                        item_id=item["item_id"],
                        status="cancelled",
                        error="cancelled",
                    )
            raise
        async with self._app.state.sessionmaker() as session:
            await finish_batch_item(
                session,
                item_id=item["item_id"],
                status=outcome.status,
                run_id=outcome.run_id,
                result=outcome.result,
                error=outcome.error,
                session_id=outcome.session_id,
            )


async def run_once(app: Any, now: dt.datetime | None = None) -> dict[str, int]:
    """便捷入口：使用（或临时构造）app 上的 SchedulerWorker 跑一轮。"""
    worker = getattr(app.state, "scheduler", None)
    if worker is None:
        worker = SchedulerWorker(app, poll_seconds=app.state.settings.scheduler_poll_seconds)
    return await worker.run_once(now)


run_pending_once = run_once
Scheduler = SchedulerWorker


__all__ = [
    "AuthProvider",
    "AuthServiceError",
    "ExecutionResult",
    "Scheduler",
    "SchedulerWorker",
    "TokenExpiredError",
    "run_once",
    "run_pending_once",
]
