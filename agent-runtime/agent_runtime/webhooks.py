"""入站 Webhook：密钥生成与校验、投递记录与后台领取。

密钥只在创建时以明文返回一次；数据库只保存 SHA-256 哈希与可展示前缀。
触发方用 ``X-Webhook-Secret`` 头提交明文，服务端做常数时间哈希比较。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import secrets
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Webhook, WebhookDelivery

SECRET_PREFIX = "whsec_"
SECRET_DISPLAY_CHARS = 12


class WebhookRateLimited(Exception):
    """触发频率超过每分钟上限（路由层映射 429）。"""


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _iso(value: dt.datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def generate_secret() -> str:
    return SECRET_PREFIX + secrets.token_urlsafe(32)


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def verify_secret(webhook: Webhook, provided: str | None) -> bool:
    """常数时间比较提交密钥与已存哈希；空值直接失败。"""
    if not provided:
        return False
    return hmac.compare_digest(webhook.secret_hash, hash_secret(provided))


def webhook_payload(row: Webhook, *, secret: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": row.id,
        "user_id": row.user_id,
        "agent": row.agent,
        "workspace_id": row.workspace_id,
        "name": row.name,
        "secret_prefix": row.secret_prefix,
        "enabled": bool(row.enabled),
        "created_at": _iso(row.created_at),
        "revoked_at": _iso(row.revoked_at),
    }
    if secret is not None:
        payload["secret"] = secret
    return payload


def delivery_payload(row: WebhookDelivery) -> dict[str, Any]:
    return {
        "id": row.id,
        "webhook_id": row.webhook_id,
        "run_id": row.run_id,
        "status": row.status,
        "error": row.error,
        "created_at": _iso(row.created_at),
        "started_at": _iso(row.started_at),
        "finished_at": _iso(row.finished_at),
    }


async def create_webhook(
    session: AsyncSession,
    *,
    user_id: int,
    agent: str,
    workspace_id: str | None,
    name: str,
    encrypted_token: str | None,
    encrypted_refresh_token: str | None = None,
    enabled: bool = True,
    now: dt.datetime | None = None,
) -> tuple[Webhook, str]:
    now = now or _now()
    secret = generate_secret()
    row = Webhook(
        id=str(uuid.uuid4()),
        user_id=user_id,
        agent=agent,
        workspace_id=workspace_id,
        name=name,
        secret_hash=hash_secret(secret),
        secret_prefix=secret[:SECRET_DISPLAY_CHARS],
        encrypted_token=encrypted_token,
        encrypted_refresh_token=encrypted_refresh_token,
        enabled=enabled,
        created_at=now,
    )
    session.add(row)
    await session.commit()
    return row, secret


async def list_webhooks(
    session: AsyncSession, user_id: int, *, include_revoked: bool = False
) -> list[Webhook]:
    stmt = select(Webhook).where(Webhook.user_id == user_id)
    if not include_revoked:
        stmt = stmt.where(Webhook.revoked_at.is_(None))
    stmt = stmt.order_by(Webhook.created_at.desc(), Webhook.id.desc())
    return list((await session.scalars(stmt)).all())


async def get_owned_webhook(session: AsyncSession, webhook_id: str, user_id: int) -> Webhook | None:
    return await session.scalar(
        select(Webhook).where(Webhook.id == webhook_id, Webhook.user_id == user_id)
    )


async def revoke_webhook(
    session: AsyncSession, row: Webhook, *, now: dt.datetime | None = None
) -> Webhook:
    if row.revoked_at is None:
        row.revoked_at = now or _now()
        row.enabled = False
        await session.commit()
    return row


async def get_active_webhook(session: AsyncSession, webhook_id: str) -> Webhook | None:
    """触发端点使用：不存在、已撤销或已禁用都返回 None。"""
    return await session.scalar(
        select(Webhook).where(
            Webhook.id == webhook_id,
            Webhook.enabled.is_(True),
            Webhook.revoked_at.is_(None),
        )
    )


async def count_recent_deliveries(
    session: AsyncSession, webhook_id: str, *, now: dt.datetime, window_seconds: int = 60
) -> int:
    since = now - dt.timedelta(seconds=window_seconds)
    value = await session.scalar(
        select(func.count(WebhookDelivery.id)).where(
            WebhookDelivery.webhook_id == webhook_id,
            WebhookDelivery.created_at > since,
        )
    )
    return int(value or 0)


async def create_delivery(
    session: AsyncSession,
    *,
    webhook_id: str,
    payload: dict[str, Any],
    rate_limit_per_minute: int,
    now: dt.datetime | None = None,
) -> WebhookDelivery:
    now = now or _now()
    if rate_limit_per_minute > 0:
        recent = await count_recent_deliveries(session, webhook_id, now=now)
        if recent >= rate_limit_per_minute:
            raise WebhookRateLimited
    row = WebhookDelivery(
        id=str(uuid.uuid4()),
        webhook_id=webhook_id,
        status="queued",
        payload=payload,
        created_at=now,
    )
    session.add(row)
    await session.commit()
    return row


async def list_deliveries(
    session: AsyncSession,
    webhook_id: str,
    *,
    limit: int = 50,
    offset: int = 0,
) -> list[WebhookDelivery]:
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    return list(
        (
            await session.scalars(
                select(WebhookDelivery)
                .where(WebhookDelivery.webhook_id == webhook_id)
                .order_by(WebhookDelivery.created_at.desc(), WebhookDelivery.id.desc())
                .limit(limit)
                .offset(offset)
            )
        ).all()
    )


async def claim_queued_deliveries(
    session: AsyncSession,
    now: dt.datetime,
    *,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """原子领取 queued 投递并置为 running；返回执行所需快照。"""
    rows = list(
        (
            await session.scalars(
                select(WebhookDelivery)
                .where(WebhookDelivery.status == "queued")
                .order_by(WebhookDelivery.created_at, WebhookDelivery.id)
                .with_for_update(skip_locked=True)
                .limit(limit)
            )
        ).all()
    )
    claimed: list[dict[str, Any]] = []
    for row in rows:
        row.status = "running"
        row.started_at = now
        payload = row.payload if isinstance(row.payload, dict) else {}
        claimed.append(
            {
                "delivery_id": row.id,
                "webhook_id": row.webhook_id,
                "payload": dict(payload),
            }
        )
    await session.commit()
    return claimed


async def finish_delivery(
    session: AsyncSession,
    *,
    delivery_id: str,
    status: str,
    run_id: str | None = None,
    error: str | None = None,
    finished_at: dt.datetime | None = None,
) -> None:
    row = await session.get(WebhookDelivery, delivery_id)
    if row is None:
        return
    row.status = status
    if run_id is not None:
        row.run_id = run_id
    row.error = error
    row.finished_at = finished_at or _now()
    await session.commit()


__all__ = [
    "SECRET_PREFIX",
    "WebhookRateLimited",
    "claim_queued_deliveries",
    "count_recent_deliveries",
    "create_delivery",
    "create_webhook",
    "delivery_payload",
    "finish_delivery",
    "generate_secret",
    "get_active_webhook",
    "get_owned_webhook",
    "hash_secret",
    "list_deliveries",
    "list_webhooks",
    "revoke_webhook",
    "verify_secret",
    "webhook_payload",
]
