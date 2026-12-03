"""用户图片资产的数据访问：创建（含校验与配额）、读取、删除与用量统计。

单文件上限固定为 :data:`ASSET_MAX_FILE_BYTES`；每用户的数量/总字节上限由
:class:`Settings` 的 ``asset_max_count`` / ``asset_max_bytes`` 控制。
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..framework.config import Settings
from .models import UserAsset
from .signing import sniff_image_mime

ASSET_MAX_FILE_BYTES = 2 * 1024 * 1024


class AssetError(ValueError):
    """资产操作失败；``code`` 供接口层映射错误响应。"""

    def __init__(self, message: str, code: str = "invalid_asset") -> None:
        self.code = code
        super().__init__(message)


class AssetTooLarge(AssetError):
    """单文件超过 :data:`ASSET_MAX_FILE_BYTES`。"""

    def __init__(self, message: str = "资产文件过大") -> None:
        super().__init__(message, "too_large")


class AssetQuotaExceeded(AssetError):
    """用户的资产数量或总字节配额已满。"""

    def __init__(self, message: str = "资产配额已用尽") -> None:
        super().__init__(message, "quota_exceeded")


async def user_usage(session: AsyncSession, user_id: int) -> tuple[int, int]:
    """返回某用户的 ``(资产数量, 总字节数)``。"""
    stmt = select(
        func.count(UserAsset.id),
        func.coalesce(func.sum(UserAsset.size), 0),
    ).where(UserAsset.user_id == user_id)
    count, total = (await session.execute(stmt)).one()
    return int(count), int(total)


async def create_asset(
    session: AsyncSession,
    *,
    user_id: int,
    filename: str,
    data: bytes,
    settings: Settings,
) -> UserAsset:
    """校验并创建资产，加入 session 后 flush；由调用方决定何时 commit。"""
    mime = sniff_image_mime(data)
    if mime is None:
        raise AssetError("不支持的图片类型", "unsupported_type")
    if len(data) > ASSET_MAX_FILE_BYTES:
        raise AssetTooLarge()

    count, total = await user_usage(session, user_id)
    if count + 1 > settings.asset_max_count or total + len(data) > settings.asset_max_bytes:
        raise AssetQuotaExceeded()

    asset = UserAsset(
        id=str(uuid.uuid4()),
        user_id=user_id,
        filename=filename,
        mime=mime,
        size=len(data),
        content=data,
    )
    session.add(asset)
    await session.flush()
    return asset


async def get_asset(session: AsyncSession, asset_id: str, *, user_id: int) -> UserAsset | None:
    """按 id + 归属用户读取资产；不存在或不属于该用户返回 None。"""
    stmt = select(UserAsset).where(UserAsset.id == asset_id, UserAsset.user_id == user_id)
    return await session.scalar(stmt)


async def delete_asset(session: AsyncSession, asset_id: str, *, user_id: int) -> bool:
    """删除属于该用户的资产；实际删除返回 True，否则 False。"""
    asset = await get_asset(session, asset_id, user_id=user_id)
    if asset is None:
        return False
    await session.delete(asset)
    return True
