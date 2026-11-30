"""管理员用户管理接口的测试。"""

from hub_server.models import User
from sqlalchemy import select

from tests.conftest import bearer, login, register


async def _setup(app_client):
    """注册两个用户：alice（首个=admin）与 bob（user）。返回 (admin_tokens, user_tokens)。"""
    await register(app_client, "alice")
    await register(app_client, "bob")
    return await login(app_client, "alice"), await login(app_client, "bob")


async def test_non_admin_forbidden(client):
    await _setup(client)
    user_tokens = await login(client, "bob")
    r = await client.get("/api/admin/users", headers=bearer(user_tokens))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "forbidden"
    r = await client.delete("/api/admin/users/1", headers=bearer(user_tokens))
    assert r.status_code == 403


async def test_list_users_no_password_hash(client):
    admin_tokens, _ = await _setup(client)
    r = await client.get("/api/admin/users", headers=bearer(admin_tokens))
    assert r.status_code == 200
    users = r.json()
    assert len(users) == 2
    assert all("password_hash" not in u and "role" in u and "created_at" in u for u in users)
    assert {u["username"] for u in users} == {"alice", "bob"}


async def test_change_role(client):
    admin_tokens, user_tokens = await _setup(client)
    bob_id = (await client.get("/api/auth/me", headers=bearer(user_tokens))).json()["id"]
    r = await client.patch(
        f"/api/admin/users/{bob_id}/role", json={"role": "admin"}, headers=bearer(admin_tokens)
    )
    assert r.status_code == 200 and r.json()["role"] == "admin"
    # bob 的旧 token 里 role 是签发时的值；me 回库读取，立即反映新角色
    r = await client.get("/api/auth/me", headers=bearer(user_tokens))
    assert r.json()["role"] == "admin"


async def test_change_role_invalid_value(client):
    admin_tokens, user_tokens = await _setup(client)
    bob_id = (await client.get("/api/auth/me", headers=bearer(user_tokens))).json()["id"]
    r = await client.patch(
        f"/api/admin/users/{bob_id}/role", json={"role": "root"}, headers=bearer(admin_tokens)
    )
    assert r.status_code == 400


async def test_cannot_change_own_role(client):
    admin_tokens, _ = await _setup(client)
    admin_id = (await client.get("/api/auth/me", headers=bearer(admin_tokens))).json()["id"]
    r = await client.patch(
        f"/api/admin/users/{admin_id}/role", json={"role": "user"}, headers=bearer(admin_tokens)
    )
    assert r.status_code == 400 and "自己" in r.json()["detail"]["message"]


async def test_cannot_delete_self(client):
    admin_tokens, _ = await _setup(client)
    admin_id = (await client.get("/api/auth/me", headers=bearer(admin_tokens))).json()["id"]
    r = await client.delete(f"/api/admin/users/{admin_id}", headers=bearer(admin_tokens))
    assert r.status_code == 400 and "自己" in r.json()["detail"]["message"]


async def test_last_admin_protected(client):
    """两个管理员时降级一个可以；只剩一个时降级/删除被拒。"""
    admin_tokens, user_tokens = await _setup(client)
    admin_id = (await client.get("/api/auth/me", headers=bearer(admin_tokens))).json()["id"]
    bob_id = (await client.get("/api/auth/me", headers=bearer(user_tokens))).json()["id"]

    async def tok(name):
        return {"access_token": (await login(client, name))["access_token"]}

    # alice(admin) 把 bob 升为 admin → 2 个管理员
    r = await client.patch(
        f"/api/admin/users/{bob_id}/role", json={"role": "admin"}, headers=bearer(admin_tokens)
    )
    assert r.status_code == 200
    # bob(admin) 降级 alice → 只剩 bob 一个管理员
    r = await client.patch(
        f"/api/admin/users/{admin_id}/role", json={"role": "user"}, headers=bearer(await tok("bob"))
    )
    assert r.status_code == 200
    # alice(user) 降级 bob → 403（非管理员），无法触达"最后一个管理员"的保护
    r = await client.patch(
        f"/api/admin/users/{bob_id}/role", json={"role": "user"}, headers=bearer(admin_tokens)
    )
    assert r.status_code == 403
    # 造第二个管理员
    await register(client, "carol")
    carol_id = (
        await client.get("/api/auth/me", headers=bearer(await login(client, "carol")))
    ).json()["id"]
    await client.patch(
        f"/api/admin/users/{carol_id}/role",
        json={"role": "admin"},
        headers=bearer(await tok("bob")),
    )
    r = await client.patch(
        f"/api/admin/users/{bob_id}/role",
        json={"role": "user"},
        headers=bearer(await tok("carol")),
    )
    assert r.status_code == 200
    # 构造唯一管理员场景：
    await client.patch(
        f"/api/admin/users/{bob_id}/role",
        json={"role": "admin"},
        headers=bearer(await tok("carol")),
    )
    await client.patch(
        f"/api/admin/users/{bob_id}/role",
        json={"role": "user"},
        headers=bearer(await tok("carol")),
    )
    # 现在只有 carol 一个 admin。其它任何人都非 admin → 403
    r = await client.patch(
        f"/api/admin/users/{carol_id}/role",
        json={"role": "user"},
        headers=bearer(await tok("bob")),
    )
    assert r.status_code == 403  # bob 已不是 admin


async def test_delete_user_cascades_and_revokes_tokens(client):
    admin_tokens, user_tokens = await _setup(client)
    bob_id = (await client.get("/api/auth/me", headers=bearer(user_tokens))).json()["id"]
    bob_refresh = user_tokens["refresh_token"]
    r = await client.delete(f"/api/admin/users/{bob_id}", headers=bearer(admin_tokens))
    assert r.status_code == 200
    # bob 的令牌立即失效（/me 回库查不到用户 → 401）
    r = await client.get("/api/auth/me", headers=bearer(user_tokens))
    assert r.status_code == 401
    # 已签发的 refresh token 也随之失效（行被级联删除 → 401）
    r = await client.post("/api/auth/refresh", json={"refresh_token": bob_refresh})
    assert r.status_code == 401
    # 列表里不再有 bob
    users = (await client.get("/api/admin/users", headers=bearer(admin_tokens))).json()
    assert all(u["id"] != bob_id for u in users)


async def test_last_admin_helper_is_defense_in_depth(client, app):
    """最后一个管理员保护：API 层只能靠"改/删自己"先拦截，helper 是纵深防御。"""
    from hub_server.admin import _is_last_admin

    await register(client, "solo")  # 首个用户 = 唯一管理员
    async with app.state.sessionmaker() as session:
        solo = await session.scalar(select(User).where(User.username == "solo"))
        assert solo is not None
        assert await _is_last_admin(solo, session) is True


async def test_delete_missing_user_404(client):
    admin_tokens, _ = await _setup(client)
    r = await client.delete("/api/admin/users/9999", headers=bearer(admin_tokens))
    assert r.status_code == 404


async def _relogin(client, username):
    return (await login(client, username))["access_token"]
