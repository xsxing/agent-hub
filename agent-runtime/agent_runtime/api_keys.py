"""服务 API Key：生成、SHA-256 哈希存储、作用域判断与认证解析。

- 明文格式 ``ak_<random>``，只在创建响应返回一次；库中仅存 SHA-256 哈希与
  前 8 位掩码前缀。
- 作用域：``*``（全部）或 ``chat`` / ``workspaces`` / ``usage``。作用域按请求
  路径前缀做最小粒度校验（见 :func:`required_scope_for_path`）；管理端点
  （``/api/admin`` 与未归类路径）要求 ``*``。API Key 不能管理 API Key 本身，
  该限制由路由层强制使用登录令牌。
- 认证时返回创建时快照的 ``username`` / ``role``，不访问 Hub Server；角色变更
  后旧 API Key 仍保留旧角色快照，管理员可通过撤销 Key 回收权限（文档已注明）。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import secrets
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import ApiKey

API_KEY_PREFIX = "ak_"
API_KEY_PREFIX_LENGTH = 8
API_KEY_RANDOM_BYTES = 32
ALLOWED_SCOPES = ("*", "chat", "workspaces", "usage")
MAX_API_KEY_NAME_LENGTH = 100

_PATH_SCOPES = (
    ("/api/workspaces", "workspaces"),
    ("/api/agents", "chat"),
    ("/api/sessions", "chat"),
    ("/api/usage", "usage"),
    ("/api/assets", "workspaces"),
    ("/api/resume", "chat"),
)


class ApiKeyValidationError(ValueError):
    """API Key 名称或作用域输入非法（路由层映射为 400）。"""


def normalize_name(name: Any) -> str:
    if not isinstance(name, str):
        raise ApiKeyValidationError("name 必须是字符串")
    cleaned = name.strip()
    if not cleaned:
        raise ApiKeyValidationError("name 不能为空")
    if len(cleaned) > MAX_API_KEY_NAME_LENGTH:
        raise ApiKeyValidationError(f"name 不能超过 {MAX_API_KEY_NAME_LENGTH} 个字符")
    return cleaned


def normalize_scopes(raw: Any) -> list[str]:
    """校验并归一化作用域；缺省为 ``["*"]``，包含 ``*`` 时归一化为 ``["*"]``。"""
    if raw is None:
        return ["*"]
    if not isinstance(raw, list) or not raw:
        raise ApiKeyValidationError("scopes 必须是非空字符串数组")
    cleaned: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ApiKeyValidationError("scopes 每项必须是非空字符串")
        scope = item.strip()
        if scope not in ALLOWED_SCOPES:
            raise ApiKeyValidationError(
                f"scopes 包含未知范围: {scope}（可选: {', '.join(ALLOWED_SCOPES)}）"
            )
        if scope not in cleaned:
            cleaned.append(scope)
    if "*" in cleaned:
        return ["*"]
    return cleaned


def hash_api_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def generate_api_key() -> tuple[str, str, str]:
    """生成明文、SHA-256 哈希与前 8 位前缀。"""
    raw = API_KEY_PREFIX + secrets.token_urlsafe(API_KEY_RANDOM_BYTES)
    return raw, hash_api_key(raw), raw[:API_KEY_PREFIX_LENGTH]


def api_key_public(row: ApiKey) -> dict[str, Any]:
    """脱敏视图：不含明文与哈希。"""
    return {
        "id": row.id,
        "name": row.name,
        "prefix": row.prefix,
        "scopes": list(row.scopes or []),
        "created_at": row.created_at,
        "last_used_at": row.last_used_at,
        "revoked_at": row.revoked_at,
    }


async def create_api_key(
    session: AsyncSession,
    *,
    user_id: int,
    username: str,
    role: str,
    name: Any,
    scopes: Any = None,
) -> tuple[ApiKey, str]:
    """创建 API Key，返回 (行, 明文)；明文只在此时返回。"""
    cleaned_name = normalize_name(name)
    cleaned_scopes = normalize_scopes(scopes)
    raw, key_hash, prefix = generate_api_key()
    row = ApiKey(
        user_id=user_id,
        username=username,
        role=role,
        name=cleaned_name,
        key_hash=key_hash,
        prefix=prefix,
        scopes=cleaned_scopes,
        created_at=dt.datetime.now(dt.UTC),
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row, raw


async def list_api_keys(
    session: AsyncSession, user_id: int, *, include_revoked: bool = False
) -> list[ApiKey]:
    stmt = select(ApiKey).where(ApiKey.user_id == user_id)
    if not include_revoked:
        stmt = stmt.where(ApiKey.revoked_at.is_(None))
    stmt = stmt.order_by(ApiKey.created_at.desc(), ApiKey.id.desc())
    return list((await session.scalars(stmt)).all())


async def revoke_api_key(
    session: AsyncSession, user_id: int, key_id: int, *, is_admin: bool = False
) -> ApiKey | None:
    """撤销 API Key；普通用户只能撤销自己的，管理员可撤销任意用户，幂等。"""
    stmt = select(ApiKey).where(ApiKey.id == key_id)
    if not is_admin:
        stmt = stmt.where(ApiKey.user_id == user_id)
    row = await session.scalar(stmt)
    if row is None:
        return None
    if row.revoked_at is None:
        row.revoked_at = dt.datetime.now(dt.UTC)
        await session.commit()
        await session.refresh(row)
    return row


async def resolve_api_key(session: AsyncSession, raw: str) -> ApiKey | None:
    """校验 API Key 并刷新 last_used_at；无效/撤销返回 None。"""
    if not isinstance(raw, str) or not raw.startswith(API_KEY_PREFIX):
        return None
    row = await session.scalar(select(ApiKey).where(ApiKey.key_hash == hash_api_key(raw)))
    if row is None or row.revoked_at is not None:
        return None
    row.last_used_at = dt.datetime.now(dt.UTC)
    await session.commit()
    return row


def required_scope_for_path(path: str) -> str:
    """按路径前缀推导所需作用域；未归类路径（含管理端点）要求 ``*``。"""
    for prefix, scope in _PATH_SCOPES:
        if path == prefix or path.startswith(prefix + "/"):
            return scope
    return "*"


def api_key_allows(scopes: list[str], path: str) -> tuple[bool, str]:
    """判断作用域是否允许访问 path，返回 (是否允许, 所需作用域)。"""
    required = required_scope_for_path(path)
    if "*" in scopes:
        return True, required
    return required in scopes, required
