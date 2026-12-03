"""可信图片资产 REST API（``/api/assets``）。

- 上传/删除/批量签名需要 Bearer；签名后的读取地址 ``GET /api/assets/<token>``
  不经过鉴权，凭令牌本身授权。
- 鉴权依赖由 :func:`build_assets_router` 注入，避免本模块反向 import
  ``agent_runtime.app``（循环依赖）；读取端点不挂鉴权。
"""

from __future__ import annotations

import datetime as dt
import time
from typing import Any, NoReturn, TypeGuard

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import FileResponse, Response

from ..extensions import get_session
from ..framework.config import Settings
from .service import (
    ASSET_MAX_FILE_BYTES,
    AssetError,
    AssetQuotaExceeded,
    AssetTooLarge,
    create_asset,
    delete_asset,
    get_asset,
    resolve_workspace_ref,
)
from .signing import AssetTokenError, sign_asset_token, verify_asset_token

# 单次签名引用数上限（design 5.3）
MAX_SIGN_REFS = 50
# 公开读取端点的令牌长度上限：防止未鉴权请求把巨型输入送进解码器
MAX_ASSET_TOKEN_LENGTH = 4096
# 图片响应头：签名 URL 只允许内联渲染，禁止 MIME 嗅探与共享缓存
IMAGE_CACHE_CONTROL = "private, max-age=300"


class SignRefsBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    workspace_id: str | None = None
    refs: list[str]


def _settings(request: Request) -> Settings:
    return request.app.config["AGENT_SETTINGS"]


def _error(status: int, code: str, message: str) -> NoReturn:
    raise HTTPException(status_code=status, detail={"code": code, "message": message})


def _forbidden() -> NoReturn:
    _error(403, "forbidden", "签名无效或已过期")


def _image_headers() -> dict[str, str]:
    return {
        "Content-Disposition": "inline",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": IMAGE_CACHE_CONTROL,
    }


def _is_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _verify_token(token: str, key: str) -> dict[str, Any]:
    """校验令牌；把长度/解码/JSON 解析异常统一映射为 ``malformed``。"""
    if not isinstance(token, str) or len(token) > MAX_ASSET_TOKEN_LENGTH:
        raise AssetTokenError("malformed")
    try:
        return verify_asset_token(token, key)
    except AssetTokenError:
        raise
    except (ValueError, RecursionError):
        # 深嵌套 JSON 会抛 RecursionError；其余解码/解析错误均为 ValueError。
        raise AssetTokenError("malformed") from None


def _workspace_relative(ref: str) -> str:
    """``workspace:/a.png`` 与 ``workspace:a.png`` 都归一化为 ``a.png``。"""
    relative = ref[len("workspace:") :]
    return relative[1:] if relative.startswith("/") else relative


def build_assets_router(get_current_user) -> APIRouter:
    """构造资产路由；鉴权依赖由应用层传入，读取端点不挂鉴权。"""
    router = APIRouter(prefix="/api/assets", tags=["assets"])

    @router.post("")
    @router.post("/")
    async def upload_asset(
        request: Request,
        file: UploadFile = File(...),
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        data = await file.read(ASSET_MAX_FILE_BYTES + 1)
        if len(data) > ASSET_MAX_FILE_BYTES:
            _error(413, "too_large", "资产文件过大")
        try:
            asset = await create_asset(
                session,
                user_id=user["id"],
                filename=file.filename or "",
                data=data,
                settings=_settings(request),
            )
        except AssetTooLarge as exc:
            _error(413, exc.code, str(exc))
        except AssetQuotaExceeded as exc:
            _error(413, exc.code, str(exc))
        except AssetError as exc:
            _error(400, exc.code, str(exc))

        await session.refresh(asset)
        payload = {
            "id": asset.id,
            "mime": asset.mime,
            "size": asset.size,
            "created_at": asset.created_at,
        }
        await session.commit()
        return payload

    @router.delete("/{asset_id}")
    async def delete_asset_endpoint(
        asset_id: str,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        deleted = await delete_asset(session, asset_id, user_id=user["id"])
        if not deleted:
            _error(404, "not_found", "资产不存在")
        await session.commit()
        return {"deleted": True}

    @router.post("/sign")
    async def sign_refs(
        body: SignRefsBody,
        request: Request,
        user: dict = Depends(get_current_user),
        session: AsyncSession = Depends(get_session),
    ):
        if len(body.refs) > MAX_SIGN_REFS:
            _error(400, "too_many_refs", f"单次最多签名 {MAX_SIGN_REFS} 条引用")

        settings = _settings(request)
        ttl = settings.asset_url_ttl
        expires_at = dt.datetime.fromtimestamp(int(time.time()) + ttl, dt.UTC).isoformat()
        items: list[dict[str, Any]] = []
        for ref in body.refs:
            try:
                token = await _sign_one(
                    ref,
                    workspace_id=body.workspace_id,
                    user=user,
                    session=session,
                    settings=settings,
                    ttl=ttl,
                )
            except AssetError as exc:
                items.append({"ref": ref, "error": str(exc)})
                continue
            items.append(
                {
                    "ref": ref,
                    "url": f"/api/assets/{token}",
                    "expires_at": expires_at,
                }
            )
        return {"items": items}

    @router.get("/{token}")
    async def read_asset(
        token: str,
        request: Request,
        session: AsyncSession = Depends(get_session),
    ):
        settings = _settings(request)
        try:
            payload = _verify_token(token, settings.asset_signing_key)
        except AssetTokenError:
            _forbidden()

        version = payload.get("v")
        uid = payload.get("uid")
        kind = payload.get("kind")
        if (
            not _is_int(version)
            or version != 1
            or not _is_int(uid)
            or kind not in ("asset", "workspace")
        ):
            _forbidden()
        user_id = uid

        if kind == "asset":
            asset_id = payload.get("aid")
            if not isinstance(asset_id, str) or not asset_id:
                _forbidden()
            asset = await get_asset(session, asset_id, user_id=user_id)
            if asset is None:
                _error(404, "not_found", "资产不存在")
            return Response(
                content=asset.content,
                media_type=asset.mime,
                headers=_image_headers(),
            )

        workspace_id = payload.get("wid")
        path = payload.get("path")
        if not isinstance(workspace_id, str) or not workspace_id or not isinstance(path, str):
            _forbidden()
        try:
            target, mime = await resolve_workspace_ref(
                session,
                user_id=user_id,
                workspace_id=workspace_id,
                path=path,
                settings=settings,
            )
        except AssetError:
            # 工作区/文件已删除或不再符合约束：不泄露具体原因。
            _error(404, "not_found", "图片不存在")
        return FileResponse(str(target), media_type=mime, headers=_image_headers())

    return router


async def _sign_one(
    ref: str,
    *,
    workspace_id: str | None,
    user: dict,
    session: AsyncSession,
    settings: Settings,
    ttl: int,
) -> str:
    """为单条引用签发令牌；任何 AssetError 由调用方转成该条的 error。"""
    if ref.startswith("asset://"):
        asset_id = ref[len("asset://") :]
        if not asset_id:
            raise AssetError("资产引用格式非法", "invalid_ref")
        asset = await get_asset(session, asset_id, user_id=user["id"])
        if asset is None:
            raise AssetError("资产不存在", "not_found")
        payload = {"v": 1, "kind": "asset", "uid": user["id"], "aid": asset.id}
        return sign_asset_token(payload, settings.asset_signing_key, ttl)

    if ref.startswith("workspace:"):
        if not workspace_id:
            raise AssetError("workspace: 引用需要 workspace_id", "workspace_required")
        relative = _workspace_relative(ref)
        await resolve_workspace_ref(
            session,
            user_id=user["id"],
            workspace_id=workspace_id,
            path=relative,
            settings=settings,
        )
        payload = {
            "v": 1,
            "kind": "workspace",
            "uid": user["id"],
            "wid": workspace_id,
            "path": relative,
        }
        return sign_asset_token(payload, settings.asset_signing_key, ttl)

    raise AssetError("不支持的引用格式", "invalid_ref")


__all__ = ["MAX_ASSET_TOKEN_LENGTH", "MAX_SIGN_REFS", "build_assets_router"]
