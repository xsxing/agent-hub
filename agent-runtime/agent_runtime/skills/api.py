"""技能管理 REST API（``/api/skills``）。

上传支持 multipart（``file`` = .md/.zip）或 JSON（``{filename, content}``）；
权限由 :mod:`agent_runtime.skills.service` 统一校验，失败映射为 4xx JSON。
"""

from __future__ import annotations

from flask import Blueprint, current_app, g, jsonify, request

from .package import SkillParseError, parse_skill_upload
from .service import (
    SkillError,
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

bp = Blueprint("skills", __name__, url_prefix="/api/skills")


@bp.errorhandler(SkillError)
def _skill_error(exc: SkillError):
    return jsonify({"error": exc.code, "message": str(exc)}), exc.status


@bp.errorhandler(SkillParseError)
def _skill_parse_error(exc: SkillParseError):
    return jsonify({"error": "invalid_skill", "message": str(exc)}), 400


def _settings():
    return current_app.config["AGENT_SETTINGS"]


def _truthy(value) -> bool:
    return isinstance(value, str) and value.strip().lower() in ("1", "true", "yes", "on")


def _read_upload() -> tuple[str, bytes, str, bool]:
    settings = _settings()
    uploaded = request.files.get("file")
    if uploaded is not None:
        filename = uploaded.filename or ""
        data = uploaded.stream.read(settings.skill_max_package_bytes + 1)
        if len(data) > settings.skill_max_package_bytes:
            raise SkillError("技能包超过大小上限", 413, "payload_too_large")
        if not data:
            raise SkillError("上传文件为空")
        visibility = request.form.get("visibility") or "private"
        replace = _truthy(request.form.get("replace"))
        return filename, data, visibility, replace

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise SkillError("请求必须是 multipart 文件或 JSON 对象")
    content = body.get("content")
    if not isinstance(content, str) or not content.strip():
        raise SkillError("content 必须是非空字符串")
    raw_filename = body.get("filename")
    filename = raw_filename if isinstance(raw_filename, str) else "SKILL.md"
    raw_visibility = body.get("visibility")
    visibility = raw_visibility if isinstance(raw_visibility, str) else "private"
    replace = bool(body.get("replace"))
    return filename, content.encode("utf-8"), visibility, replace


@bp.get("/", strict_slashes=False)
def list_skills_endpoint():
    return jsonify([skill_payload(skill, g.user) for skill in list_skills(g.user)])


@bp.post("/", strict_slashes=False)
def upload_skill_endpoint():
    filename, data, visibility, replace = _read_upload()
    parsed = parse_skill_upload(filename, data, _settings())
    skill = create_skill(g.user, parsed, visibility=visibility, replace=replace)
    return jsonify(skill_payload(skill, g.user)), 201


@bp.get("/<skill_id>")
def get_skill_endpoint(skill_id: str):
    skill = require_read(skill_id, g.user)
    files = files_for(skill.id)
    return jsonify(skill_payload(skill, g.user, include_body=True, files=files))


@bp.get("/<skill_id>/files/<path:file_path>")
def get_skill_file_endpoint(skill_id: str, file_path: str):
    skill = require_read(skill_id, g.user)
    row = get_file(skill.id, file_path)
    if row is None:
        raise SkillError("技能资源不存在", 404, "not_found")
    try:
        text = row.content.decode("utf-8")
    except UnicodeDecodeError:
        raise SkillError("该资源不是 UTF-8 文本", 400, "binary_file") from None
    return jsonify(
        {
            "path": row.path,
            "content": text,
            "size": row.size,
            "content_type": row.content_type,
        }
    )


@bp.patch("/<skill_id>")
def update_skill_endpoint(skill_id: str):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise SkillError("请求体必须是 JSON 对象")
    skill = update_skill(skill_id, g.user, body)
    return jsonify(skill_payload(skill, g.user))


@bp.delete("/<skill_id>")
def delete_skill_endpoint(skill_id: str):
    delete_skill(skill_id, g.user)
    return jsonify({"deleted": True})


@bp.post("/<skill_id>/publish")
def publish_skill_endpoint(skill_id: str):
    skill = publish_skill(skill_id, g.user)
    return jsonify(skill_payload(skill, g.user)), 201


@bp.post("/<skill_id>/fork")
def fork_skill_endpoint(skill_id: str):
    skill = fork_skill(skill_id, g.user)
    return jsonify(skill_payload(skill, g.user)), 201
