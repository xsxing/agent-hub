"""资产 API：上传/删除/签名/签名读取、工作区引用与越权校验。

应用 fixture 沿用工作区测试的模式：工作区根目录用 ``tmp_path`` 隔离，
LangGraph 使用内存实现；鉴权走真实 Hub Server。
"""

from __future__ import annotations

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
    assert response.headers["content-type"] == "image/png"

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
