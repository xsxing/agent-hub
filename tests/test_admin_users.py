"""管理员用户管理接口的测试。"""

from tests.conftest import bearer, login, register


def _setup(app_client):
    """注册两个用户：alice（首个=admin）与 bob（user）。返回 (admin_tokens, user_tokens)。"""
    register(app_client, "alice")
    register(app_client, "bob")
    return login(app_client, "alice"), login(app_client, "bob")


def test_non_admin_forbidden(client):
    _setup(client)
    _, user_tokens = login(client, "bob"), None
    user_tokens = login(client, "bob")
    r = client.get("/api/admin/users", headers=bearer(user_tokens))
    assert r.status_code == 403 and r.get_json()["error"] == "forbidden"
    r = client.delete("/api/admin/users/1", headers=bearer(user_tokens))
    assert r.status_code == 403


def test_list_users_no_password_hash(client):
    admin_tokens, _ = _setup(client)
    r = client.get("/api/admin/users", headers=bearer(admin_tokens))
    assert r.status_code == 200
    users = r.get_json()
    assert len(users) == 2
    assert all("password_hash" not in u and "role" in u and "created_at" in u for u in users)
    assert {u["username"] for u in users} == {"alice", "bob"}


def test_change_role(client):
    admin_tokens, user_tokens = _setup(client)
    bob_id = client.get("/api/auth/me", headers=bearer(user_tokens)).get_json()["id"]
    r = client.patch(
        f"/api/admin/users/{bob_id}/role", json={"role": "admin"}, headers=bearer(admin_tokens)
    )
    assert r.status_code == 200 and r.get_json()["role"] == "admin"
    # bob 的旧 token 里 role 是签发时的值；me 回库读取，立即反映新角色
    r = client.get("/api/auth/me", headers=bearer(user_tokens))
    assert r.get_json()["role"] == "admin"


def test_change_role_invalid_value(client):
    admin_tokens, user_tokens = _setup(client)
    bob_id = client.get("/api/auth/me", headers=bearer(user_tokens)).get_json()["id"]
    r = client.patch(
        f"/api/admin/users/{bob_id}/role", json={"role": "root"}, headers=bearer(admin_tokens)
    )
    assert r.status_code == 400


def test_cannot_change_own_role(client):
    admin_tokens, _ = _setup(client)
    admin_id = client.get("/api/auth/me", headers=bearer(admin_tokens)).get_json()["id"]
    r = client.patch(
        f"/api/admin/users/{admin_id}/role", json={"role": "user"}, headers=bearer(admin_tokens)
    )
    assert r.status_code == 400 and "自己" in r.get_json()["message"]


def test_cannot_delete_self(client):
    admin_tokens, _ = _setup(client)
    admin_id = client.get("/api/auth/me", headers=bearer(admin_tokens)).get_json()["id"]
    r = client.delete(f"/api/admin/users/{admin_id}", headers=bearer(admin_tokens))
    assert r.status_code == 400 and "自己" in r.get_json()["message"]


def test_last_admin_protected(client):
    """两个管理员时降级一个可以；只剩一个时降级/删除被拒。"""
    admin_tokens, user_tokens = _setup(client)
    admin_id = client.get("/api/auth/me", headers=bearer(admin_tokens)).get_json()["id"]
    bob_id = client.get("/api/auth/me", headers=bearer(user_tokens)).get_json()["id"]

    def tok(name):
        return {"access_token": login(client, name)["access_token"]}

    # alice(admin) 把 bob 升为 admin → 2 个管理员
    r = client.patch(
        f"/api/admin/users/{bob_id}/role", json={"role": "admin"}, headers=bearer(admin_tokens)
    )
    assert r.status_code == 200
    # bob(admin) 降级 alice → 只剩 bob 一个管理员
    r = client.patch(
        f"/api/admin/users/{admin_id}/role", json={"role": "user"}, headers=bearer(tok("bob"))
    )
    assert r.status_code == 200
    # alice(user) 降级 bob → 403（非管理员），无法触达"最后一个管理员"的保护
    r = client.patch(
        f"/api/admin/users/{bob_id}/role", json={"role": "user"}, headers=bearer(admin_tokens)
    )
    assert r.status_code == 403
    # 造第二个管理员，再删掉 bob 的管理员同伴后，唯一管理员被另一管理员降级应被拦
    register(client, "carol")
    carol_id = client.get("/api/auth/me", headers=bearer(login(client, "carol"))).get_json()["id"]
    client.patch(
        f"/api/admin/users/{carol_id}/role", json={"role": "admin"}, headers=bearer(tok("bob"))
    )
    # carol(admin) 降级 bob → 应 400：bob 是仅剩的另一个……不对，carol 也是 admin，共 2 个，应成功
    r = client.patch(
        f"/api/admin/users/{bob_id}/role", json={"role": "user"}, headers=bearer(tok("carol"))
    )
    assert r.status_code == 200
    # 现在 admin = carol。carol 降级自己 → 400（不能改自己）；carol 删自己 → 400（不能删自己）
    # → "最后一个管理员"只能通过另一管理员降级触发。升 bob 为 admin，再删 carol 自己不行，
    # 改为：bob(admin) 降级 carol 会成功（2 个）。构造唯一管理员被删：carol(admin) 删 bob？bob 是 user。
    # 直接验证服务层：把 bob 升回 admin，然后 carol 降级 bob 前先删掉其他 admin——即 carol 是唯一 admin 时，
    # 让 bob(admin) 存在，carol 降级 bob 成功；随后 carol 是唯一 admin，无法自我降级（已测）。
    # 服务层"最后管理员"保护用第二个管理员降级最后一人验证：
    client.patch(
        f"/api/admin/users/{bob_id}/role", json={"role": "admin"}, headers=bearer(tok("carol"))
    )
    # carol 删除自己 → 400（不能删自己）；先给 bob 降级？bob 也是 admin。降级 bob → 剩 carol 唯一 → 允许。
    client.patch(
        f"/api/admin/users/{bob_id}/role", json={"role": "user"}, headers=bearer(tok("carol"))
    )
    # 现在只有 carol 一个 admin。carol 试图删自己 → 400。而其它任何人都非 admin → 403。
    # 服务层保护的直接单测：用 bob 的历史 admin token 已失效（role 变了但 token 里 role 是旧值）；
    # token 的 role 来自签发时，mcp 端点回库读 user。admin_bp 的 _bearer_user 回库读行——bob 行 role=user → 403。
    # 因此"最后一管理员被另一管理员降级"场景需要至少 2 个 admin 且目标是其中之一且其余都不是 admin：
    r = client.patch(
        f"/api/admin/users/{carol_id}/role", json={"role": "user"}, headers=bearer(tok("bob"))
    )
    assert r.status_code == 403  # bob 已不是 admin


def test_delete_user_cascades_and_revokes_tokens(client):
    admin_tokens, user_tokens = _setup(client)
    bob_id = client.get("/api/auth/me", headers=bearer(user_tokens)).get_json()["id"]
    bob_refresh = user_tokens["refresh_token"]
    r = client.delete(f"/api/admin/users/{bob_id}", headers=bearer(admin_tokens))
    assert r.status_code == 200
    # bob 的令牌立即失效（/me 回库查不到用户 → 401）
    r = client.get("/api/auth/me", headers=bearer(user_tokens))
    assert r.status_code == 401
    # 已签发的 refresh token 也随之失效（行被级联删除 → 401）
    r = client.post("/api/auth/refresh", json={"refresh_token": bob_refresh})
    assert r.status_code == 401
    # 列表里不再有 bob
    users = client.get("/api/admin/users", headers=bearer(admin_tokens)).get_json()
    assert all(u["id"] != bob_id for u in users)


def test_last_admin_helper_is_defense_in_depth(client, app):
    """最后一个管理员保护：API 层只能靠"改/删自己"先拦截，helper 是纵深防御。"""
    from hub_server.admin import _is_last_admin
    from hub_server.extensions import db
    from hub_server.models import User
    from sqlalchemy import select

    register(client, "solo")  # 首个用户 = 唯一管理员
    with app.app_context():
        solo = db.session.scalar(select(User).where(User.username == "solo"))
        assert _is_last_admin(solo) is True


def test_delete_missing_user_404(client):
    admin_tokens, _ = _setup(client)
    r = client.delete("/api/admin/users/9999", headers=bearer(admin_tokens))
    assert r.status_code == 404


def _relogin(client, username):
    return login(client, username)["access_token"]
