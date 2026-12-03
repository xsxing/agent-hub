"""用户图片资产的数据访问：创建（含校验与配额）、读取、删除与用量统计。

单文件上限固定为 :data:`ASSET_MAX_FILE_BYTES`；每用户的数量/总字节上限由
:class:`Settings` 的 ``asset_max_count`` / ``asset_max_bytes`` 控制。
"""

from __future__ import annotations

import uuid
from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..framework.config import Settings
from ..framework.workspace import Workspace, WorkspaceError, WorkspacePathError
from ..workspaces.errors import WorkspaceServiceError
from ..workspaces.service import require_owned_workspace
from .models import UserAsset
from .signing import sniff_image_mime

ASSET_MAX_FILE_BYTES = 2 * 1024 * 1024
# pg_advisory_xact_lock(int4, int4) 的命名空间；与 user_id 组合成每个用户的锁。
ASSET_LOCK_NAMESPACE = 0x41535354  # "ASST"
MAX_FILENAME_LENGTH = 255


def _safe_filename(filename: str) -> str:
    """把用户提供的文件名规整成可安全展示的短字符串（不用于文件路径）。"""
    raw = (filename or "").strip()
    cleaned = "".join(ch for ch in raw if ord(ch) >= 32)
    if not cleaned:
        return "image"
    return cleaned[:MAX_FILENAME_LENGTH]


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

    # 同一用户的配额检查与插入串行化：事务级 advisory lock 在 commit/rollback
    # 时自动释放，避免两个并发上传同时通过 read-then-insert 的配额检查。
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:ns, :uid)"),
        {"ns": ASSET_LOCK_NAMESPACE, "uid": int(user_id)},
    )

    count, total = await user_usage(session, user_id)
    if count + 1 > settings.asset_max_count or total + len(data) > settings.asset_max_bytes:
        raise AssetQuotaExceeded()

    asset = UserAsset(
        id=str(uuid.uuid4()),
        user_id=user_id,
        filename=_safe_filename(filename),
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


def _reject_symlink_components(workspace: Workspace, relative: str) -> None:
    """拒绝指向任意符号链接的引用（``Workspace.resolve`` 会静默跟随链接）。

    调用前必须先执行 ``Workspace.resolve``，确保路径是合法的相对路径
    （绝对路径与 ``..`` 已完成校验）。
    """
    current = workspace.path
    for part in Path(relative).parts:
        current = current / part
        try:
            if current.is_symlink():
                raise AssetError("不支持符号链接引用", "invalid_path")
        except OSError as exc:
            raise AssetError(f"无法检查引用路径: {exc}", "invalid_path") from None


async def resolve_workspace_ref(
    session: AsyncSession,
    *,
    user_id: int,
    workspace_id: str,
    path: str,
    settings: Settings,
) -> tuple[Path, str]:
    """校验工作区图片引用，返回 ``(真实路径, mime)``；失败抛 :class:`AssetError`。

    校验顺序：工作区归属 -> 路径越界/符号链接 -> 普通文件 -> 大小上限 ->
    magic bytes 图片类型。返回的路径已解析，调用方可直接流式读取。
    """
    try:
        await require_owned_workspace(session, workspace_id, user_id)
    except WorkspaceServiceError as exc:
        raise AssetError(str(exc), "workspace_not_found") from None

    workspace = Workspace(settings.workspace_root, user_id, workspace_id, settings)
    try:
        target = workspace.resolve(path)
    except (WorkspacePathError, WorkspaceError, ValueError) as exc:
        raise AssetError(str(exc), "invalid_path") from None

    _reject_symlink_components(workspace, path)

    if not target.is_file():
        raise AssetError("引用不是普通文件", "not_found")
    try:
        size = target.stat().st_size
    except OSError as exc:
        raise AssetError(f"无法读取引用文件: {exc}", "not_found") from None
    if size > settings.image_max_bytes:
        raise AssetError(f"图片超过大小上限 {settings.image_max_bytes} 字节", "too_large")

    try:
        with target.open("rb") as handle:
            head = handle.read(16)
    except OSError as exc:
        raise AssetError(f"无法读取引用文件: {exc}", "not_found") from None
    mime = sniff_image_mime(head)
    if mime is None:
        raise AssetError("不支持的图片类型", "unsupported_type")
    return target, mime
