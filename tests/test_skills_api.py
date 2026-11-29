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
def admin_token(client):
    register(client, "skilladmin")
    return login(client, "skilladmin")["access_token"]


@pytest.fixture
def token(client, admin_token):
    register(client, "skilluser")
    return login(client, "skilluser")["access_token"]


@pytest.fixture
def token_b(client, admin_token, token):
    register(client, "skillother")
    return login(client, "skillother")["access_token"]


def upload(
    agent_client,
    token: str,
    content: str = MD,
    filename: str = "SKILL.md",
    **form: str,
):
    data = {"file": (io.BytesIO(content.encode()), filename)}
    data.update(form)
    return agent_client.post(
        "/api/skills",
        data=data,
        headers=auth(token),
        content_type="multipart/form-data",
    )


def _zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return buffer.getvalue()


def test_upload_list_detail_delete(agent_client, token):
    response = upload(agent_client, token)
    assert response.status_code == 201, response.data
    skill = response.get_json()
    assert skill["name"] == "refund-answer"
    assert skill["owned"] is True

    listing = agent_client.get("/api/skills", headers=auth(token)).get_json()
    assert [item["name"] for item in listing] == ["refund-answer"]

    detail = agent_client.get(
        f"/api/skills/{skill['id']}", headers=auth(token)
    ).get_json()
    assert "先检索退款政策" in detail["body"]

    deleted = agent_client.delete(
        f"/api/skills/{skill['id']}", headers=auth(token)
    )
    assert deleted.status_code == 200
    assert agent_client.get("/api/skills", headers=auth(token)).get_json() == []


def test_upload_invalid_frontmatter(agent_client, token):
    response = upload(agent_client, token, content="没有 frontmatter")
    assert response.status_code == 400
    assert response.get_json()["error"] == "invalid_skill"


def test_duplicate_name_and_replace(agent_client, token):
    first = upload(agent_client, token).get_json()
    conflict = upload(agent_client, token)
    assert conflict.status_code == 409
    assert conflict.get_json()["error"] == "skill_exists"

    replaced = upload(
        agent_client,
        token,
        content=MD.replace("先检索退款政策", "新的正文"),
        replace="1",
    )
    assert replaced.status_code == 201
    assert replaced.get_json()["id"] == first["id"]
    detail = agent_client.get(
        f"/api/skills/{first['id']}", headers=auth(token)
    ).get_json()
    assert "新的正文" in detail["body"]


def test_private_skill_is_isolated(agent_client, token, token_b):
    skill = upload(agent_client, token).get_json()

    assert agent_client.get("/api/skills", headers=auth(token_b)).get_json() == []
    assert agent_client.get(
        f"/api/skills/{skill['id']}", headers=auth(token_b)
    ).status_code == 404
    assert agent_client.delete(
        f"/api/skills/{skill['id']}", headers=auth(token_b)
    ).status_code == 404


def test_non_admin_cannot_create_shared(agent_client, token):
    response = upload(agent_client, token, visibility="shared")
    assert response.status_code == 403


def test_shared_skill_publish_and_fork(agent_client, admin_token, token_b):
    private = upload(agent_client, admin_token).get_json()
    published = agent_client.post(
        f"/api/skills/{private['id']}/publish", headers=auth(admin_token)
    )
    assert published.status_code == 201
    shared = published.get_json()
    assert shared["shared"] is True

    listing = agent_client.get("/api/skills", headers=auth(token_b)).get_json()
    assert any(item["id"] == shared["id"] for item in listing)
    assert agent_client.get(
        f"/api/skills/{shared['id']}", headers=auth(token_b)
    ).status_code == 200
    assert agent_client.delete(
        f"/api/skills/{shared['id']}", headers=auth(token_b)
    ).status_code == 404

    forked = agent_client.post(
        f"/api/skills/{shared['id']}/fork", headers=auth(token_b)
    )
    assert forked.status_code == 201
    copy = forked.get_json()
    assert copy["owned"] is True
    assert copy["id"] != shared["id"]


def test_non_admin_cannot_publish(agent_client, token):
    skill = upload(agent_client, token).get_json()
    assert agent_client.post(
        f"/api/skills/{skill['id']}/publish", headers=auth(token)
    ).status_code == 403


def test_disabled_shared_skill_is_hidden(agent_client, admin_token, token_b):
    skill = upload(agent_client, admin_token).get_json()
    shared = agent_client.post(
        f"/api/skills/{skill['id']}/publish", headers=auth(admin_token)
    ).get_json()

    patched = agent_client.patch(
        f"/api/skills/{shared['id']}",
        json={"status": "disabled"},
        headers=auth(admin_token),
    )
    assert patched.status_code == 200
    assert agent_client.get(
        f"/api/skills/{shared['id']}", headers=auth(token_b)
    ).status_code == 404
    assert agent_client.get("/api/skills", headers=auth(token_b)).get_json() == []


def test_zip_reference_and_binary_file(agent_client, token):
    package = _zip(
        {
            "SKILL.md": MD.encode(),
            "references/policy.md": "政策正文".encode(),
            "assets/blob.bin": b"\xff\xfe\x00",
        }
    )
    response = agent_client.post(
        "/api/skills",
        data={"file": (io.BytesIO(package), "skill.zip")},
        headers=auth(token),
        content_type="multipart/form-data",
    )
    assert response.status_code == 201, response.data
    skill = response.get_json()
    detail = agent_client.get(
        f"/api/skills/{skill['id']}", headers=auth(token)
    ).get_json()
    paths = {item["path"] for item in detail["files"]}
    assert {"references/policy.md", "assets/blob.bin"} <= paths

    text = agent_client.get(
        f"/api/skills/{skill['id']}/files/references/policy.md",
        headers=auth(token),
    )
    assert text.status_code == 200
    assert text.get_json()["content"] == "政策正文"

    binary = agent_client.get(
        f"/api/skills/{skill['id']}/files/assets/blob.bin",
        headers=auth(token),
    )
    assert binary.status_code == 400


def test_update_metadata_and_validation(agent_client, token):
    skill = upload(agent_client, token).get_json()
    patched = agent_client.patch(
        f"/api/skills/{skill['id']}",
        json={"title": "新标题", "description": "新描述"},
        headers=auth(token),
    )
    assert patched.status_code == 200
    assert patched.get_json()["title"] == "新标题"

    invalid = agent_client.patch(
        f"/api/skills/{skill['id']}",
        json={"status": "archived"},
        headers=auth(token),
    )
    assert invalid.status_code == 400


def test_json_upload(agent_client, token):
    response = agent_client.post(
        "/api/skills",
        json={"filename": "SKILL.md", "content": MD},
        headers=auth(token),
    )
    assert response.status_code == 201
    assert response.get_json()["name"] == "refund-answer"
