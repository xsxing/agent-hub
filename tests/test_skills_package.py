"""技能包解析：frontmatter、zip 安全边界、大小限制。"""

from __future__ import annotations

import io
import zipfile
from dataclasses import replace

import pytest

from agent_runtime.framework.config import Settings
from agent_runtime.skills.package import SkillParseError, parse_skill_upload

MD = """---
name: refund-answer
title: 退款答复
description: 按退款政策回答客户问题
when_to_use: 用户询问退款
tags: [客服]
---

1. 先检索政策。
2. 引用来源。
"""


def _zip(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return buffer.getvalue()


def test_parse_single_markdown():
    parsed = parse_skill_upload("SKILL.md", MD.encode(), Settings())
    assert parsed.name == "refund-answer"
    assert parsed.title == "退款答复"
    assert parsed.description == "按退款政策回答客户问题"
    assert parsed.when_to_use == "用户询问退款"
    assert parsed.files == {}
    assert "先检索政策" in parsed.body
    assert parsed.total_bytes > 0


def test_parse_markdown_requires_frontmatter():
    with pytest.raises(SkillParseError):
        parse_skill_upload("SKILL.md", "没有 frontmatter".encode(), Settings())


def test_parse_markdown_requires_description():
    text = MD.replace("description: 按退款政策回答客户问题\n", "")
    with pytest.raises(SkillParseError):
        parse_skill_upload("SKILL.md", text.encode(), Settings())


def test_parse_markdown_rejects_bad_name():
    text = MD.replace("name: refund-answer", "name: Refund Answer")
    with pytest.raises(SkillParseError):
        parse_skill_upload("SKILL.md", text.encode(), Settings())


def test_description_limit():
    text = MD.replace(
        "description: 按退款政策回答客户问题",
        "description: " + "x" * 501,
    )
    with pytest.raises(SkillParseError):
        parse_skill_upload("SKILL.md", text.encode(), Settings())


def test_body_limit():
    settings = replace(Settings(), skill_body_bytes=8)
    with pytest.raises(SkillParseError):
        parse_skill_upload("SKILL.md", MD.encode(), settings)


def test_zip_with_reference_files():
    parsed = parse_skill_upload(
        "skill.zip",
        _zip({"SKILL.md": MD, "references/policy.md": "政策正文"}),
        Settings(),
    )
    assert parsed.files == {"references/policy.md": "政策正文".encode()}


def test_zip_with_top_level_directory_is_stripped():
    parsed = parse_skill_upload(
        "skill.zip",
        _zip({"refund/SKILL.md": MD, "refund/references/a.md": "A"}),
        Settings(),
    )
    assert parsed.files == {"references/a.md": b"A"}


def test_zip_rejects_path_traversal():
    with pytest.raises(SkillParseError):
        parse_skill_upload(
            "skill.zip",
            _zip({"SKILL.md": MD, "../evil.md": "x"}),
            Settings(),
        )


def test_zip_rejects_multiple_skill_md():
    with pytest.raises(SkillParseError):
        parse_skill_upload(
            "skill.zip",
            _zip({"a/SKILL.md": MD, "b/SKILL.md": MD}),
            Settings(),
        )


def test_zip_rejects_files_outside_skill_directory():
    with pytest.raises(SkillParseError):
        parse_skill_upload(
            "skill.zip",
            _zip({"refund/SKILL.md": MD, "other/a.md": "A"}),
            Settings(),
        )


def test_zip_rejects_symlink():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("SKILL.md", MD)
        info = zipfile.ZipInfo("link.md")
        info.external_attr = (0o120777 << 16)
        archive.writestr(info, "target")
    with pytest.raises(SkillParseError):
        parse_skill_upload("skill.zip", buffer.getvalue(), Settings())


def test_zip_file_count_limit():
    settings = replace(Settings(), skill_max_files=2)
    with pytest.raises(SkillParseError):
        parse_skill_upload(
            "skill.zip",
            _zip({"SKILL.md": MD, "a.md": "a", "b.md": "b"}),
            settings,
        )


def test_zip_uncompressed_limit():
    settings = replace(Settings(), skill_max_uncompressed_bytes=10)
    with pytest.raises(SkillParseError):
        parse_skill_upload(
            "skill.zip",
            _zip({"SKILL.md": MD, "big.md": "x" * 100}),
            settings,
        )


def test_content_hash_is_stable():
    first = parse_skill_upload("SKILL.md", MD.encode(), Settings())
    second = parse_skill_upload("SKILL.md", MD.encode(), Settings())
    assert first.content_hash == second.content_hash
