"""Agent Runtime 简历照片转发：``POST /api/resume/{resume_id}/photo``。

鉴权依赖（``get_current_user``）与转发都复用 ``app.state.http_client``，因此不能
用 MockTransport 替换客户端（会同时切断登录校验）。这里使用真实 Hub Server：
Hub app 与 live_server 共用同一个用例库和 JWT secret，转发结果直接检查 Hub 库中的
简历行。
"""

from __future__ import annotations

import httpx
from hub_server.models import Resume

from tests.conftest import bearer, login, register

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


async def _setup_user(app, client, username: str):
    """注册/登录并返回 (tokens, user_id)。"""
    await register(client, username)
    tokens = await login(client, username)
    me = await client.get("/api/auth/me", headers=bearer(tokens))
    assert me.status_code == 200, me.text
    return tokens, me.json()["id"]


async def _create_resume(app, user_id: int) -> int:
    async with app.state.sessionmaker() as session:
        row = Resume(user_id=user_id, title="t", content="c")
        session.add(row)
        await session.commit()
        return row.id


async def _upload(agent_client, auth) -> dict:
    response = await agent_client.post(
        "/api/assets", headers=auth, files={"file": ("a.png", PNG, "image/png")}
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _hub_photo(app, resume_id: int):
    async with app.state.sessionmaker() as session:
        row = await session.get(Resume, resume_id)
        assert row is not None
        return row.photo_asset_id


async def test_set_photo_forwards_to_hub_and_empty_clears(app, client, agent_client):
    tokens, user_id = await _setup_user(app, client, "photouser")
    auth = bearer(tokens)
    resume_id = await _create_resume(app, user_id)
    asset = await _upload(agent_client, auth)

    response = await agent_client.post(
        f"/api/resume/{resume_id}/photo", headers=auth, json={"asset_id": asset["id"]}
    )
    assert response.status_code == 200, response.text
    assert response.json()["photo_asset_id"] == asset["id"]
    assert await _hub_photo(app, resume_id) == asset["id"]

    # 空字符串表示清空：跳过资产校验，转发到 Hub 后照片置空
    response = await agent_client.post(
        f"/api/resume/{resume_id}/photo", headers=auth, json={"asset_id": ""}
    )
    assert response.status_code == 200, response.text
    assert response.json()["photo_asset_id"] is None
    assert await _hub_photo(app, resume_id) is None


async def test_missing_asset_returns_404_without_forwarding(app, client, agent_client):
    tokens, user_id = await _setup_user(app, client, "noassetuser")
    auth = bearer(tokens)
    resume_id = await _create_resume(app, user_id)

    response = await agent_client.post(
        f"/api/resume/{resume_id}/photo",
        headers=auth,
        json={"asset_id": "00000000-0000-0000-0000-000000000000"},
    )
    assert response.status_code == 404, response.text
    assert response.json()["detail"]["code"] == "not_found"
    # 校验失败时不转发：Hub 简历照片保持为空
    assert await _hub_photo(app, resume_id) is None


async def test_nonexistent_resume_returns_404(app, client, agent_client):
    tokens, _ = await _setup_user(app, client, "noresumeuser")
    auth = bearer(tokens)
    asset = await _upload(agent_client, auth)

    # 资产合法，Hub 侧简历不存在 → 透传 404
    response = await agent_client.post(
        "/api/resume/999999999/photo", headers=auth, json={"asset_id": asset["id"]}
    )
    assert response.status_code == 404, response.text
    assert response.json()["detail"]["code"] == "not_found"


async def test_hub_transport_error_returns_502(app, client, agent_app, agent_client, monkeypatch):
    tokens, _ = await _setup_user(app, client, "hubdownuser")
    auth = bearer(tokens)

    async def boom(*_args, **_kwargs):
        raise httpx.ConnectError("hub down")

    # 只替换发送 PATCH 的方法；登录校验仍走真实 Hub Server。
    monkeypatch.setattr(agent_app.state.http_client, "patch", boom, raising=False)
    response = await agent_client.post("/api/resume/1/photo", headers=auth, json={"asset_id": ""})
    assert response.status_code == 502, response.text
    assert response.json()["detail"]["code"] == "hub_unavailable"


async def test_requires_bearer_token(app, client, agent_client):
    tokens, user_id = await _setup_user(app, client, "noauthuser")
    resume_id = await _create_resume(app, user_id)

    response = await agent_client.post(
        f"/api/resume/{resume_id}/photo", json={"asset_id": "whatever"}
    )
    assert response.status_code == 401, response.text
