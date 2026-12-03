"""资产 API：上传/删除/签名/签名读取、工作区引用与越权校验。

应用 fixture 沿用工作区测试的模式：工作区根目录用 ``tmp_path`` 隔离，
LangGraph 使用内存实现；鉴权走真实 Hub Server。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from agent_runtime.assets.signing import sign_asset_token

from tests.conftest import bearer, login, register

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.fixture
def agent_app(tmp_path, monkeypatch, live_server, agent_database_url, agent_gateway):
    """隔离工作区根目录的 agent app。"""
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    monkeypatch.setenv("AGENT_APPROVAL_TOKEN_KEY", "test-approval-key-0123456789abcdef")
    monkeypatch.setenv("AGENT_WORKSPACE_ROOT", str(tmp_path / "wsroot"))
    from agent_runtime.app import create_app

    return create_app(
        llm_gateway=agent_gateway,
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
    )


async def _upload(agent_client, auth, name: str = "a.png") -> dict:
    response = await agent_client.post(
        "/api/assets", headers=auth, files={"file": (name, PNG, "image/png")}
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _create_workspace(agent_client, auth, name: str = "w") -> dict:
    response = await agent_client.post("/api/workspaces", headers=auth, json={"name": name})
    assert response.status_code == 200, response.text
    return response.json()


async def _upload_workspace_file(agent_client, auth, workspace_id: str, name: str) -> None:
    response = await agent_client.post(
        f"/api/workspaces/{workspace_id}/files?path=",
        headers=auth,
        files={"files": (name, PNG, "image/png")},
    )
    assert response.status_code == 200, response.text


def _workspace_base(agent_app, user_id: int, workspace_id: str) -> Path:
    return (
        Path(agent_app.state.settings.workspace_root) / str(user_id) / "workspaces" / workspace_id
    )


async def _sign(agent_client, auth, refs: list[str], workspace_id: str | None = None) -> dict:
    body: dict = {"refs": refs}
    if workspace_id:
        body["workspace_id"] = workspace_id
    response = await agent_client.post("/api/assets/sign", headers=auth, json=body)
    assert response.status_code == 200, response.text
    return response.json()["items"][0]


async def _me_id(client, auth) -> int:
    return (await client.get("/api/auth/me", headers=auth)).json()["id"]


async def test_upload_sign_and_fetch(agent_client, client):
    await register(client, "assetsuser")
    tokens = await login(client, "assetsuser")
    auth = bearer(tokens)

    asset = await _upload(agent_client, auth)
    assert asset["mime"] == "image/png"
    assert asset["size"] == len(PNG)
    assert asset["created_at"]

    response = await agent_client.post(
        "/api/assets/sign", headers=auth, json={"refs": [f"asset://{asset['id']}"]}
    )
    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    assert item["expires_at"]

    response = await agent_client.get(item["url"])
    assert response.status_code == 200, response.text
    assert response.content == PNG
    assert response.headers["content-type"] == "image/png"
    assert response.headers["content-disposition"] == "inline"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "private, max-age=300"


async def test_delete_asset(agent_client, client):
    await register(client, "deleteuser")
    auth = bearer(await login(client, "deleteuser"))
    asset = await _upload(agent_client, auth)

    response = await agent_client.delete(f"/api/assets/{asset['id']}", headers=auth)
    assert response.status_code == 200, response.text
    assert response.json() == {"deleted": True}

    # 已删除的资产不能再被签名
    response = await agent_client.post(
        "/api/assets/sign", headers=auth, json={"refs": [f"asset://{asset['id']}"]}
    )
    assert "error" in response.json()["items"][0]


async def test_workspace_ref_and_traversal(agent_client, client):
    await register(client, "wsuser")
    auth = bearer(await login(client, "wsuser"))
    ws = (await agent_client.post("/api/workspaces", headers=auth, json={"name": "w"})).json()
    response = await agent_client.post(
        f"/api/workspaces/{ws['id']}/files?path=",
        headers=auth,
        files={"files": ("a.png", PNG, "image/png")},
    )
    assert response.status_code == 200, response.text

    ok = (
        await agent_client.post(
            "/api/assets/sign",
            headers=auth,
            json={"workspace_id": ws["id"], "refs": ["workspace:/a.png"]},
        )
    ).json()
    assert "url" in ok["items"][0]

    response = await agent_client.get(ok["items"][0]["url"])
    assert response.status_code == 200, response.text
    assert response.content == PNG
    # 工作区读取分支的完整安全头
    assert response.headers["content-type"] == "image/png"
    assert response.headers["content-disposition"] == "inline"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "private, max-age=300"

    bad = (
        await agent_client.post(
            "/api/assets/sign",
            headers=auth,
            json={"workspace_id": ws["id"], "refs": ["workspace:/../a.png"]},
        )
    ).json()
    assert "error" in bad["items"][0]


async def test_cannot_sign_another_users_asset(agent_client, client):
    await register(client, "asset_a")
    await register(client, "asset_b")
    a = await login(client, "asset_a")
    b = await login(client, "asset_b")

    asset = await _upload(agent_client, bearer(a))
    response = await agent_client.post(
        "/api/assets/sign", headers=bearer(b), json={"refs": [f"asset://{asset['id']}"]}
    )
    assert "error" in response.json()["items"][0]


async def test_workspace_ref_rejects_absolute_symlinks_and_directories(
    agent_client, agent_app, client, tmp_path
):
    await register(client, "pathsec")
    auth = bearer(await login(client, "pathsec"))
    user_id = await _me_id(client, auth)
    ws = await _create_workspace(agent_client, auth)
    await _upload_workspace_file(agent_client, auth, ws["id"], "a.png")
    base = _workspace_base(agent_app, user_id, ws["id"])

    # 绝对路径（workspace:// 归一化后仍是绝对路径）
    item = await _sign(agent_client, auth, ["workspace://etc/passwd"], ws["id"])
    assert "error" in item

    # 根内符号链接（指向普通图片）也必须拒绝
    os.symlink(base / "a.png", base / "link-in.png")
    assert "error" in await _sign(agent_client, auth, ["workspace:/link-in.png"], ws["id"])

    # 指向根外的符号链接
    outside = tmp_path / "outside.png"
    outside.write_bytes(PNG)
    os.symlink(outside, base / "link-out.png")
    assert "error" in await _sign(agent_client, auth, ["workspace:/link-out.png"], ws["id"])

    # 目录 / 非普通文件
    (base / "dir.png").mkdir()
    assert "error" in await _sign(agent_client, auth, ["workspace:/dir.png"], ws["id"])


async def test_workspace_ref_rejects_oversize_image(agent_client, agent_app, client):
    await register(client, "oversizeuser")
    auth = bearer(await login(client, "oversizeuser"))
    user_id = await _me_id(client, auth)
    ws = await _create_workspace(agent_client, auth)
    await _upload_workspace_file(agent_client, auth, ws["id"], "a.png")
    base = _workspace_base(agent_app, user_id, ws["id"])

    # 稀疏文件：只改变 stat 大小，不实际占用磁盘
    limit = agent_app.state.settings.image_max_bytes
    with (base / "big.png").open("wb") as handle:
        handle.truncate(limit + 1)

    item = await _sign(agent_client, auth, ["workspace:/big.png"], ws["id"])
    assert "error" in item
    assert "大小上限" in item["error"]


async def test_cross_workspace_signed_token_read_returns_404(agent_client, agent_app, client):
    await register(client, "wsowner_a")
    await register(client, "wsowner_b")
    auth_a = bearer(await login(client, "wsowner_a"))
    auth_b = bearer(await login(client, "wsowner_b"))
    a_id = await _me_id(client, auth_a)

    # 工作区 B 属于用户 B，里面放一张可识别的 PNG
    ws_b = await _create_workspace(agent_client, auth_b, "b-ws")
    await _upload_workspace_file(agent_client, auth_b, ws_b["id"], "secret.png")

    # 伪造一个 uid=A、wid=B 的合法签名 token：读取时必须按归属校验 404
    token = sign_asset_token(
        {"v": 1, "kind": "workspace", "uid": a_id, "wid": ws_b["id"], "path": "secret.png"},
        agent_app.state.settings.asset_signing_key,
        600,
    )
    response = await agent_client.get(f"/api/assets/{token}")
    assert response.status_code == 404
    assert "image" not in response.headers.get("content-type", "")
    assert PNG not in response.content


async def test_cross_user_asset_token_read_returns_404(agent_client, agent_app, client):
    await register(client, "asset_owner")
    await register(client, "asset_other")
    owner_auth = bearer(await login(client, "asset_owner"))
    other_auth = bearer(await login(client, "asset_other"))
    other_id = await _me_id(client, other_auth)
    asset = await _upload(agent_client, owner_auth)

    # 伪造 uid=其他用户、aid=owner 资产的 token：读取时必须 404 且不返回字节
    token = sign_asset_token(
        {"v": 1, "kind": "asset", "uid": other_id, "aid": asset["id"]},
        agent_app.state.settings.asset_signing_key,
        600,
    )
    response = await agent_client.get(f"/api/assets/{token}")
    assert response.status_code == 404
    assert "image" not in response.headers.get("content-type", "")
    assert PNG not in response.content


async def test_tampered_token_rejected(agent_client, client):
    await register(client, "tamperuser")
    auth = bearer(await login(client, "tamperuser"))
    asset = await _upload(agent_client, auth)
    url = (
        await agent_client.post(
            "/api/assets/sign", headers=auth, json={"refs": [f"asset://{asset['id']}"]}
        )
    ).json()["items"][0]["url"]

    _body, signature = url.rsplit("/", 1)[1].split(".")
    middle = len(signature) // 2
    replacement = "A" if signature[middle] != "A" else "B"
    tampered = signature[:middle] + replacement + signature[middle + 1 :]
    response = await agent_client.get(url.rsplit(".", 1)[0] + "." + tampered)

    assert response.status_code == 403
    assert "image" not in response.headers.get("content-type", "")
    assert PNG not in response.content


async def test_expired_token_rejected(agent_client, agent_app, client):
    await register(client, "expireduser")
    auth = bearer(await login(client, "expireduser"))
    user_id = (await client.get("/api/auth/me", headers=auth)).json()["id"]
    asset = await _upload(agent_client, auth)

    settings = agent_app.state.settings
    token = sign_asset_token(
        {"v": 1, "kind": "asset", "uid": user_id, "aid": asset["id"]},
        settings.asset_signing_key,
        -1,
    )
    response = await agent_client.get(f"/api/assets/{token}")

    assert response.status_code == 403
    assert "image" not in response.headers.get("content-type", "")
    assert PNG not in response.content


async def test_malformed_and_oversized_tokens_rejected(agent_client):
    for token in ("garbage", "a" * 5000, "e30.e30"):
        response = await agent_client.get(f"/api/assets/{token}")
        assert response.status_code == 403, (token[:20], response.text)
        assert "image" not in response.headers.get("content-type", "")
