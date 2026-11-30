import datetime as dt

import hub_server.auth as auth
import jwt
import pytest
from hub_server.models import User
from sqlalchemy import select

from tests.conftest import PASSWORD, bearer, login, register


async def test_register_login_me(client):
    created = await register(client, "alice")
    assert created.status_code == 201
    assert created.json() == {"id": 1, "username": "alice", "role": "admin"}

    tokens = await login(client, "alice")
    assert tokens["token_type"] == "Bearer" and tokens["expires_in"] == 1800
    me = await client.get("/api/auth/me", headers=bearer(tokens))
    assert me.json() == {"id": 1, "username": "alice", "role": "admin"}


async def test_first_user_is_admin(client):
    await register(client, "alice")
    assert (await register(client, "bob")).json()["role"] == "user"


async def test_password_is_hashed(app, client):
    await register(client, "alice")
    async with app.state.sessionmaker() as session:
        stored = await session.scalar(select(User.password_hash).where(User.username == "alice"))
    assert stored is not None and stored.startswith("$2") and PASSWORD not in stored


async def test_login_failure_does_not_reveal_which_is_wrong(client):
    await register(client, "alice")
    wrong_password = await client.post(
        "/api/auth/login", json={"username": "alice", "password": "nope"}
    )
    unknown_user = await client.post(
        "/api/auth/login", json={"username": "nobody", "password": PASSWORD}
    )
    assert wrong_password.status_code == unknown_user.status_code == 401
    assert wrong_password.json() == unknown_user.json()


@pytest.mark.parametrize(
    "body,status",
    [
        ({"username": "ab", "password": PASSWORD}, 400),  # 用户名太短
        ({"username": "bad name", "password": PASSWORD}, 400),  # 非法字符
        ({"username": "carol", "password": "short"}, 400),  # 密码太短
        ({"username": 42, "password": PASSWORD}, 400),  # 类型不对
        ("not-an-object", 400),  # 不是 JSON 对象
        ({"username": None, "password": None}, 400),  # 缺字段
    ],
)
async def test_register_validation(client, body, status):
    response = await client.post("/api/auth/register", json=body)
    assert response.status_code == status
    assert response.json()["detail"]["code"] == "invalid_request"


async def test_register_duplicate_username(client):
    await register(client, "alice")
    assert (await register(client, "alice")).status_code == 409
    # 冲突之后数据库连接仍可用
    assert (await register(client, "alice2")).status_code == 201


async def test_refresh_token_is_rotated(client):
    await register(client, "alice")
    first = await login(client, "alice")

    response = await client.post(
        "/api/auth/refresh", json={"refresh_token": first["refresh_token"]}
    )
    assert response.status_code == 200
    second = response.json()
    assert second["refresh_token"] != first["refresh_token"]
    assert second["access_token"] != first["access_token"]
    assert (await client.get("/api/auth/me", headers=bearer(second))).status_code == 200

    # 旧的 refresh token 已经作废
    reused = await client.post("/api/auth/refresh", json={"refresh_token": first["refresh_token"]})
    assert reused.status_code == 401


async def test_logout_revokes_refresh_token(client):
    await register(client, "alice")
    tokens = await login(client, "alice")
    assert (
        await client.post("/api/auth/logout", json={"refresh_token": tokens["refresh_token"]})
    ).status_code == 204
    assert (
        await client.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    ).status_code == 401


async def test_mcp_requires_valid_token(client):
    await register(client, "alice")
    tokens = await login(client, "alice")
    # 用 initialize 验证鉴权通过；tools/list 需要先建立 MCP 会话
    rpc = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    }
    accept = {"Accept": "application/json, text/event-stream"}

    missing = await client.post("/mcp", json=rpc, headers=accept)
    assert missing.status_code == 401
    assert missing.headers["WWW-Authenticate"] == 'Bearer realm="agent-hub"'
    assert missing.json()["error"]["code"] == -32001

    assert (
        await client.post("/mcp", json=rpc, headers={**accept, "Authorization": "Bearer garbage"})
    ).status_code == 401

    forged = jwt.encode(
        {"iss": auth.ISSUER, "sub": "1", "exp": dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)},
        "another-secret-" * 4,
        algorithm="HS256",
    )
    assert (
        await client.post("/mcp", json=rpc, headers={**accept, "Authorization": f"Bearer {forged}"})
    ).status_code == 401

    assert (
        await client.post("/mcp", json=rpc, headers={**accept, **bearer(tokens)})
    ).status_code == 200


async def test_expired_token_is_rejected(client, monkeypatch):
    await register(client, "alice")
    monkeypatch.setattr(auth, "ACCESS_TTL", dt.timedelta(seconds=-1))
    tokens = await login(client, "alice")
    assert (await client.get("/api/auth/me", headers=bearer(tokens))).status_code == 401


async def test_me_requires_bearer_scheme(client):
    await register(client, "alice")
    tokens = await login(client, "alice")
    assert (await client.get("/api/auth/me")).status_code == 401
    assert (
        await client.get(
            "/api/auth/me", headers={"Authorization": f"Basic {tokens['access_token']}"}
        )
    ).status_code == 401
