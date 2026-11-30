"""技能管理 REST API（``/api/skills``，FastAPI APIRouter）。

上传支持 multipart（``file`` = .md/.zip）或 JSON（``{filename, content}``）；
权限由 :mod:`agent_runtime.skills.service` 统一校验，失败映射为 4xx ``detail``。
"""

from __future__ import annotations

from typing import NoReturn

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from ..extensions import get_session
from ..framework.config import Settings
from .package import SkillParseError, parse_skill_upload
from .service import (
    create_skill,
    delete_skill,
    files_for,
    fork_skill,
    get_file,
    list_skills,
    publish_skill,
    require_read,
    skill_payload,
    update_skill,
)

router = APIRouter(prefix="/api/skills", tags=["skills"])


def _error(message: str, status: int = 400, code: str = "invalid_skill") -> NoReturn:
    raise HTTPException(status_code=status, detail={"code": code, "message": message})


def _settings(request: Request) -> Settings:
    return request.app.config["AGENT_SETTINGS"]


def _truthy(value) -> bool:
    return isinstance(value, str) and value.strip().lower() in ("1", "true", "yes", "on")


class SkillJsonUpload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    filename: str = "SKILL.md"
    content: str
    visibility: str = "private"
    replace: bool = False


class UpdateSkillBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str | None = None
    description: str | None = None
    when_to_use: str | None = None
    status: str | None = None

    def fields(self) -> dict:
        return {key: value for key, value in self.model_dump().items() if value is not None}


async def _read_upload(
    request: Request,
    file: UploadFile | None,
    visibility: str | None,
    replace: str | None,
) -> tuple[str, bytes, str, bool]:
    settings = _settings(request)
    if file is not None:
        filename = file.filename or ""
        data = await file.read(settings.skill_max_package_bytes + 1)
        if len(data) > settings.skill_max_package_bytes:
            _error("技能包超过大小上限", 413, "payload_too_large")
        if not data:
            _error("上传文件为空")
        return filename, data, visibility or "private", _truthy(replace)

    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        _error("请求必须是 multipart 文件或 JSON 对象")
    content = body.get("content")
    if not isinstance(content, str) or not content.strip():
        _error("content 必须是非空字符串")
    raw_filename = body.get("filename")
    filename = raw_filename if isinstance(raw_filename, str) else "SKILL.md"
    raw_visibility = body.get("visibility")
    vis = raw_visibility if isinstance(raw_visibility, str) else "private"
    return filename, content.encode("utf-8"), vis, bool(body.get("replace"))


async def _do_upload(
    request: Request,
    session: AsyncSession,
    file: UploadFile | None,
    visibility: str | None,
    replace: str | None,
):
    filename, data, vis, do_replace = await _read_upload(request, file, visibility, replace)
    parsed = await run_in_threadpool(parse_skill_upload, filename, data, _settings(request))
    return await create_skill(
        session, request.state.user, parsed, visibility=vis, replace=do_replace
    )


@router.get("")
@router.get("/")
async def list_skills_endpoint(request: Request, session: AsyncSession = Depends(get_session)):
    return [
        skill_payload(skill, request.state.user)
        for skill in await list_skills(session, request.state.user)
    ]


@router.post("", status_code=201)
@router.post("/", status_code=201)
async def upload_skill_endpoint(
    request: Request,
    file: UploadFile | None = File(default=None),
    visibility: str | None = Form(default=None),
    replace: str | None = Form(default=None),
    session: AsyncSession = Depends(get_session),
):
    skill = await _do_upload(request, session, file, visibility, replace)
    return skill_payload(skill, request.state.user)


@router.get("/{skill_id}")
async def get_skill_endpoint(
    skill_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    skill = await require_read(session, skill_id, request.state.user)
    files = await files_for(session, skill.id)
    return skill_payload(skill, request.state.user, include_body=True, files=files)


@router.get("/{skill_id}/files/{file_path:path}")
async def get_skill_file_endpoint(
    skill_id: str,
    file_path: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    skill = await require_read(session, skill_id, request.state.user)
    row = await get_file(session, skill.id, file_path)
    if row is None:
        _error("技能资源不存在", 404, "not_found")
    try:
        text = row.content.decode("utf-8")
    except UnicodeDecodeError:
        _error("该资源不是 UTF-8 文本", 400, "binary_file")
    return {
        "path": row.path,
        "content": text,
        "size": row.size,
        "content_type": row.content_type,
    }


@router.patch("/{skill_id}")
async def update_skill_endpoint(
    skill_id: str,
    body: UpdateSkillBody,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    skill = await update_skill(session, skill_id, request.state.user, body.fields())
    return skill_payload(skill, request.state.user)


@router.delete("/{skill_id}")
async def delete_skill_endpoint(
    skill_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    await delete_skill(session, skill_id, request.state.user)
    return {"deleted": True}


@router.post("/{skill_id}/publish", status_code=201)
async def publish_skill_endpoint(
    skill_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    skill = await publish_skill(session, skill_id, request.state.user)
    return skill_payload(skill, request.state.user)


@router.post("/{skill_id}/fork", status_code=201)
async def fork_skill_endpoint(
    skill_id: str, request: Request, session: AsyncSession = Depends(get_session)
):
    skill = await fork_skill(session, skill_id, request.state.user)
    return skill_payload(skill, request.state.user)


# SkillParseError 由应用层统一异常处理器映射为 400 invalid_skill。
__all__ = ["SkillParseError", "router"]
