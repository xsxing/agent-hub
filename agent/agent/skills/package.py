"""技能包解析：单文件 SKILL.md 或 zip 包。

安全边界：zip 逐条校验路径、符号链接、加密条目、解压后大小与文件数；
只接受一个 SKILL.md（根目录或单层/多层子目录），其余文件作为附属资源。
"""

from __future__ import annotations

import hashlib
import io
import json
import mimetypes
import re
import zipfile
from dataclasses import dataclass

import yaml

from ..framework.config import Settings

_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class SkillParseError(ValueError):
    """技能包格式非法；消息可直接展示给用户。"""


@dataclass(frozen=True)
class ParsedSkill:
    """解析并校验后的技能。``files`` 不包含 SKILL.md。"""

    name: str
    title: str
    description: str
    when_to_use: str
    body: str
    frontmatter: dict
    files: dict[str, bytes]
    content_hash: str
    total_bytes: int


def parse_skill_upload(filename: str, data: bytes, settings: Settings) -> ParsedSkill:
    """按文件名分派：``.zip`` 走包解析，其他按单文件 SKILL.md 处理。"""
    if len(data) > settings.skill_max_package_bytes:
        raise SkillParseError(
            f"技能包超过大小上限（{settings.skill_max_package_bytes} 字节）"
        )
    name = (filename or "").lower()
    if name.endswith(".zip"):
        return _parse_zip(data, settings)
    return _parse_markdown(data, settings, files={})


def guess_content_type(path: str) -> str:
    """按扩展名猜 MIME；未知类型按二进制处理。"""
    guessed, _ = mimetypes.guess_type(path)
    return guessed or "application/octet-stream"


def _parse_zip(data: bytes, settings: Settings) -> ParsedSkill:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise SkillParseError("不是合法的 zip 文件") from None

    entries: dict[str, bytes] = {}
    total = 0
    with archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        if len(infos) > settings.skill_max_files:
            raise SkillParseError(
                f"技能包文件数超过上限（{settings.skill_max_files}）"
            )
        for info in infos:
            if info.flag_bits & 0x1:
                raise SkillParseError("技能包不支持加密文件")
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise SkillParseError("技能包不允许符号链接")
            path = _safe_member(info.filename)
            if info.file_size > settings.skill_max_file_bytes:
                raise SkillParseError(f"文件过大：{path}")
            with archive.open(info) as stream:
                content = stream.read(settings.skill_max_file_bytes + 1)
            if len(content) > settings.skill_max_file_bytes:
                raise SkillParseError(f"文件过大：{path}")
            total += len(content)
            if total > settings.skill_max_uncompressed_bytes:
                raise SkillParseError("技能包解压后总大小超过上限")
            entries[path] = content

    if not entries:
        raise SkillParseError("技能包为空")

    skill_paths = [path for path in entries if path.rsplit("/", 1)[-1] == "SKILL.md"]
    if len(skill_paths) != 1:
        raise SkillParseError("技能包必须且只能包含一个 SKILL.md")
    skill_path = skill_paths[0]
    root = skill_path.rsplit("/", 1)[0] if "/" in skill_path else ""
    if root:
        prefix = root + "/"
        for path in entries:
            if not path.startswith(prefix):
                raise SkillParseError(
                    "SKILL.md 所在目录外的文件请移到同一目录下"
                )
        entries = {path[len(prefix):]: content for path, content in entries.items()}

    skill_data = entries.pop("SKILL.md")
    # 去掉 root 后，键都应该回到根；防御空键
    if not entries and root:
        entries = {}
    return _parse_markdown(skill_data, settings, files=entries)


def _parse_markdown(
    data: bytes, settings: Settings, files: dict[str, bytes]
) -> ParsedSkill:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SkillParseError("SKILL.md 必须是 UTF-8 文本") from None

    frontmatter, body = _split_frontmatter(text)
    name = frontmatter.get("name")
    if not isinstance(name, str) or not name.strip():
        raise SkillParseError("frontmatter 缺少 name")
    name = name.strip()
    if not _NAME_RE.match(name):
        raise SkillParseError("name 必须是小写 kebab-case（如 refund-answer）")

    description = frontmatter.get("description")
    if not isinstance(description, str) or not description.strip():
        raise SkillParseError("frontmatter 缺少 description")
    description = description.strip()
    if len(description) > 500:
        raise SkillParseError("description 过长（最多 500 字符）")

    title = frontmatter.get("title")
    title = title.strip() if isinstance(title, str) and title.strip() else name
    if len(title) > 200:
        raise SkillParseError("title 过长（最多 200 字符）")
    when_to_use = frontmatter.get("when_to_use")
    when_to_use = when_to_use.strip() if isinstance(when_to_use, str) else ""
    if len(when_to_use) > 500:
        raise SkillParseError("when_to_use 过长（最多 500 字符）")

    body = body.strip()
    if not body:
        raise SkillParseError("SKILL.md 正文不能为空")
    body_bytes = len(body.encode("utf-8"))
    if body_bytes > settings.skill_body_bytes:
        raise SkillParseError(
            f"SKILL.md 正文超过上限（{settings.skill_body_bytes} 字节）"
        )

    total_bytes = body_bytes + sum(len(content) for content in files.values())
    if total_bytes > settings.skill_max_uncompressed_bytes:
        raise SkillParseError("技能总大小超过上限")

    # YAML 可能产出 date 等非 JSON 类型；统一转成可存 JSONB 的值
    safe_frontmatter = json.loads(json.dumps(frontmatter, default=str, ensure_ascii=False))
    return ParsedSkill(
        name=name,
        title=title,
        description=description,
        when_to_use=when_to_use,
        body=body,
        frontmatter=safe_frontmatter,
        files=dict(files),
        content_hash=_content_hash(body, files),
        total_bytes=total_bytes,
    )


def _split_frontmatter(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        raise SkillParseError("SKILL.md 必须以 YAML frontmatter（---）开头")
    lines = text.splitlines(keepends=True)
    if lines[0].strip() != "---":
        raise SkillParseError("SKILL.md 第一行必须是 ---")
    end = None
    for index in range(1, len(lines)):
        if lines[index].strip() in ("---", "..."):
            end = index
            break
    if end is None:
        raise SkillParseError("SKILL.md 的 frontmatter 缺少结束 ---")
    header = "".join(lines[1:end])
    if len(header.encode("utf-8")) > 8192:
        raise SkillParseError("frontmatter 过大（最多 8KB）")
    body = "".join(lines[end + 1:])
    try:
        data = yaml.safe_load(header) or {}
    except yaml.YAMLError as exc:
        raise SkillParseError(f"frontmatter 不是合法 YAML：{exc}") from None
    if not isinstance(data, dict):
        raise SkillParseError("frontmatter 必须是 YAML 对象")
    return data, body


def _safe_member(name: str) -> str:
    raw = name or ""
    if raw.startswith("/") or raw.startswith("\\") or "\\" in raw:
        raise SkillParseError(f"非法文件路径：{raw}")
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    if not parts:
        raise SkillParseError("技能包包含空路径")
    if any(part == ".." for part in parts):
        raise SkillParseError(f"非法文件路径：{raw}")
    return "/".join(parts)


def _content_hash(body: str, files: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    digest.update(body.encode("utf-8"))
    for path in sorted(files):
        digest.update(b"\0")
        digest.update(path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(files[path])
    return digest.hexdigest()
