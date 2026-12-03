"""内部接口：仅限服务间调用（前缀不是 ``/api``，gateway 不会转发到公网）。

目前只提供简历照片引用写入：资产上传是 agent-runtime 的职责，上传成功后
通过本接口把资产 id 记到简历上；空字符串表示清空（存 NULL）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession

from .auth import get_current_user
from .errors import invalid_request, not_found
from .extensions import get_session
from .models import Resume, User

router = APIRouter(prefix="/internal", tags=["internal"])


@router.patch("/resumes/{resume_id}/photo")
async def set_resume_photo(
    resume_id: int,
    request: Request,
    me: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    try:
        body = await request.json()
    except ValueError:
        body = {}
    asset_id = body.get("asset_id") if isinstance(body, dict) else None
    if not isinstance(asset_id, str):
        raise invalid_request("需要字符串类型的 asset_id")

    resume = await session.get(Resume, resume_id)
    # 与 get_resume 一致：非本人且非管理员一律当作不存在，不泄露归属
    if resume is None or (resume.user_id != me.id and me.role != "admin"):
        raise not_found("简历不存在")

    resume.photo_asset_id = asset_id or None
    # 照片也是简历的一次编辑：刷新 updated_at，让 list_resumes 的排序反映出来。
    resume.updated_at = func.now()
    await session.commit()
    # 属性由 SQL 表达式生成，提交后主动刷新以返回真实时间（expire_on_commit=False）。
    await session.refresh(resume)
    return resume.as_dict()
