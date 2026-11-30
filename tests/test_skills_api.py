"""技能管理 API：上传、权限、共享发布/复制、文件读取。"""

from __future__ import annotations

import io
import zipfile

import pytest

from tests.conftest import login, register

MD = """---
name: refund-answer
title: 退款答复
description: 按退款政策回答客户问题
when_to_use: 用户询问退款
---

先检索退款政策，再按模板回答。
"""


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def admin_token(client):
    await register(client, "skilladmin")
    return (await login(client, "skilladmin"))["access_token"]


@pytest.fixture
async def token(client, admin_token):
    await register(client, "skilluser")
    return (await login(client, "skilluser"))["access_token"]


@pytest.fixture
async def token_b(client, admin_token, token):
    await register(client, "skillother")
    return (await login(client, "skillother"))["access_token"]


async def upload(
    agent_client,
    token: str,
    content: str = MD,
    filename: str = "SKILL.md",
    **form: str,
):
    return await agent_client.post(
        "/api/skills",
        files={"file": (filename, content.encode())},
        data=form,
        headers=auth(token),
    )


def _zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return buffer.getvalue()


async def test_upload_list_detail_delete(agent_client, token):
    response = await upload(agent_client, token)
    assert response.status_code == 201, response.text
    skill = response.json()
    assert skill["name"] == "refund-answer"
    assert skill["owned"] is True

    listing = (await agent_client.get("/api/skills", headers=auth(token))).json()
    assert [item["name"] for item in listing] == ["refund-answer"]

    detail = (await agent_client.get(f"/api/skills/{skill['id']}", headers=auth(token))).json()
    assert "先检索退款政策" in detail["body"]

    deleted = await agent_client.delete(f"/api/skills/{skill['id']}", headers=auth(token))
    assert deleted.status_code == 200
    assert (await agent_client.get("/api/skills", headers=auth(token))).json() == []


async def test_upload_invalid_frontmatter(agent_client, token):
    response = await upload(agent_client, token, content="没有 frontmatter")
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "invalid_skill"


async def test_duplicate_name_and_replace(agent_client, token):
    first = (await upload(agent_client, token)).json()
    conflict = await upload(agent_client, token)
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "skill_exists"

    replaced = await upload(
        agent_client,
        token,
        content=MD.replace("先检索退款政策", "新的正文"),
        replace="1",
    )
    assert replaced.status_code == 201
    assert replaced.json()["id"] == first["id"]
    detail = (await agent_client.get(f"/api/skills/{first['id']}", headers=auth(token))).json()
    assert "新的正文" in detail["body"]


async def test_private_skill_is_isolated(agent_client, token, token_b):
    skill = (await upload(agent_client, token)).json()

    assert (await agent_client.get("/api/skills", headers=auth(token_b))).json() == []
    assert (
        await agent_client.get(f"/api/skills/{skill['id']}", headers=auth(token_b))
    ).status_code == 404
    assert (
        await agent_client.delete(f"/api/skills/{skill['id']}", headers=auth(token_b))
    ).status_code == 404


async def test_non_admin_cannot_create_shared(agent_client, token):
    response = await upload(agent_client, token, visibility="shared")
    assert response.status_code == 403


async def test_shared_skill_publish_and_fork(agent_client, admin_token, token_b):
    private = (await upload(agent_client, admin_token)).json()
    published = await agent_client.post(
        f"/api/skills/{private['id']}/publish", headers=auth(admin_token)
    )
    assert published.status_code == 201
    shared = published.json()
    assert shared["shared"] is True

    listing = (await agent_client.get("/api/skills", headers=auth(token_b))).json()
    assert any(item["id"] == shared["id"] for item in listing)
    assert (
        await agent_client.get(f"/api/skills/{shared['id']}", headers=auth(token_b))
    ).status_code == 200
    assert (
        await agent_client.delete(f"/api/skills/{shared['id']}", headers=auth(token_b))
    ).status_code == 404

    forked = await agent_client.post(f"/api/skills/{shared['id']}/fork", headers=auth(token_b))
    assert forked.status_code == 201
    copy = forked.json()
    assert copy["owned"] is True
    assert copy["id"] != shared["id"]


async def test_non_admin_cannot_publish(agent_client, token):
    skill = (await upload(agent_client, token)).json()
    assert (
        await agent_client.post(f"/api/skills/{skill['id']}/publish", headers=auth(token))
    ).status_code == 403


async def test_disabled_shared_skill_is_hidden(agent_client, admin_token, token_b):
    skill = (await upload(agent_client, admin_token)).json()
    shared = (
        await agent_client.post(f"/api/skills/{skill['id']}/publish", headers=auth(admin_token))
    ).json()

    patched = await agent_client.patch(
        f"/api/skills/{shared['id']}",
        json={"status": "disabled"},
        headers=auth(admin_token),
    )
    assert patched.status_code == 200
    assert (
        await agent_client.get(f"/api/skills/{shared['id']}", headers=auth(token_b))
    ).status_code == 404
    assert (await agent_client.get("/api/skills", headers=auth(token_b))).json() == []


async def test_zip_reference_and_binary_file(agent_client, token):
    package = _zip(
        {
            "SKILL.md": MD.encode(),
            "references/policy.md": "政策正文".encode(),
            "assets/blob.bin": b"\xff\xfe\x00",
        }
    )
    response = await agent_client.post(
        "/api/skills",
        files={"file": ("skill.zip", package)},
        headers=auth(token),
    )
    assert response.status_code == 201, response.text
    skill = response.json()
    detail = (await agent_client.get(f"/api/skills/{skill['id']}", headers=auth(token))).json()
    paths = {item["path"] for item in detail["files"]}
    assert {"references/policy.md", "assets/blob.bin"} <= paths

    text = await agent_client.get(
        f"/api/skills/{skill['id']}/files/references/policy.md",
        headers=auth(token),
    )
    assert text.status_code == 200
    assert text.json()["content"] == "政策正文"

    binary = await agent_client.get(
        f"/api/skills/{skill['id']}/files/assets/blob.bin",
        headers=auth(token),
    )
    assert binary.status_code == 400


async def test_update_metadata_and_validation(agent_client, token):
    skill = (await upload(agent_client, token)).json()
    patched = await agent_client.patch(
        f"/api/skills/{skill['id']}",
        json={"title": "新标题", "description": "新描述"},
        headers=auth(token),
    )
    assert patched.status_code == 200
    assert patched.json()["title"] == "新标题"

    invalid = await agent_client.patch(
        f"/api/skills/{skill['id']}",
        json={"status": "archived"},
        headers=auth(token),
    )
    assert invalid.status_code == 400


async def test_json_upload(agent_client, token):
    response = await agent_client.post(
        "/api/skills",
        json={"filename": "SKILL.md", "content": MD},
        headers=auth(token),
    )
    assert response.status_code == 201
    assert response.json()["name"] == "refund-answer"
