"""简历照片：内部 PATCH 路由设置/清空，save_resume 不覆盖已有照片。"""

import asyncio

from hub_server.auth import CurrentUser, reset_current_user, set_current_user
from hub_server.extensions import reset_session_factory, set_session_factory
from hub_server.models import Resume

from tests.conftest import bearer, login, register


async def test_set_clear_and_save_preserves_photo(app, client):
    # 函数内导入：避免测试收集阶段提前注册简历工具、改变 MCP tools/list 的
    # 全局注册顺序（其他用例断言了该顺序）。
    from hub_server.resumes import save_resume

    await register(client, "resumeuser")
    tokens = await login(client, "resumeuser")
    user_id = (await client.get("/api/auth/me", headers=bearer(tokens))).json()["id"]
    async with app.state.sessionmaker() as session:
        row = Resume(user_id=user_id, title="t", content="c")
        session.add(row)
        await session.commit()
        resume_id = row.id
    r = await client.patch(
        f"/internal/resumes/{resume_id}/photo", headers=bearer(tokens), json={"asset_id": "a-1"}
    )
    assert r.status_code == 200 and r.json()["photo_asset_id"] == "a-1"
    # save_resume 只更新 content，不应清空照片（checkpoint 恢复走同一条路径）
    utoken = set_current_user(CurrentUser(id=user_id, username="u", role="user"))
    ftoken = set_session_factory(app.state.sessionmaker)
    try:
        await save_resume("t", "new content")
    finally:
        reset_session_factory(ftoken)
        reset_current_user(utoken)
    async with app.state.sessionmaker() as session:
        assert (await session.get(Resume, resume_id)).photo_asset_id == "a-1"
    r = await client.patch(
        f"/internal/resumes/{resume_id}/photo", headers=bearer(tokens), json={"asset_id": ""}
    )
    assert r.json()["photo_asset_id"] is None


async def test_photo_patch_bumps_updated_at(app, client):
    await register(client, "photoordered")
    tokens = await login(client, "photoordered")
    user_id = (await client.get("/api/auth/me", headers=bearer(tokens))).json()["id"]
    async with app.state.sessionmaker() as session:
        row = Resume(user_id=user_id, title="t", content="c")
        session.add(row)
        await session.commit()
        resume_id = row.id
        before = row.updated_at

    # 保证 PATCH 的事务时间晚于插入事务
    await asyncio.sleep(0.01)
    r = await client.patch(
        f"/internal/resumes/{resume_id}/photo", headers=bearer(tokens), json={"asset_id": "a-1"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["updated_at"] > r.json()["created_at"]

    async with app.state.sessionmaker() as session:
        row = await session.get(Resume, resume_id)
        assert row.updated_at > before


async def test_other_user_cannot_set_photo_but_admin_can(app, client):
    await register(client, "owneradmin")
    await register(client, "plainuser")
    owner = await login(client, "owneradmin")
    plain = await login(client, "plainuser")
    owner_id = (await client.get("/api/auth/me", headers=bearer(owner))).json()["id"]
    plain_id = (await client.get("/api/auth/me", headers=bearer(plain))).json()["id"]
    async with app.state.sessionmaker() as session:
        owner_resume = Resume(user_id=owner_id, title="owner", content="c")
        plain_resume = Resume(user_id=plain_id, title="plain", content="c")
        session.add_all([owner_resume, plain_resume])
        await session.commit()
        owner_resume_id, plain_resume_id = owner_resume.id, plain_resume.id

    # 普通用户改别人的简历：按不存在处理，不泄露归属
    r = await client.patch(
        f"/internal/resumes/{owner_resume_id}/photo",
        headers=bearer(plain),
        json={"asset_id": "a-1"},
    )
    assert r.status_code == 404

    # 管理员沿用 get_resume 的 owner/admin 语义
    r = await client.patch(
        f"/internal/resumes/{plain_resume_id}/photo",
        headers=bearer(owner),
        json={"asset_id": "a-2"},
    )
    assert r.status_code == 200 and r.json()["photo_asset_id"] == "a-2"


async def test_photo_body_validation(app, client):
    await register(client, "photobody")
    tokens = await login(client, "photobody")
    user_id = (await client.get("/api/auth/me", headers=bearer(tokens))).json()["id"]
    async with app.state.sessionmaker() as session:
        row = Resume(user_id=user_id, title="body", content="c")
        session.add(row)
        await session.commit()
        resume_id = row.id

    missing = await client.patch(
        f"/internal/resumes/{resume_id}/photo", headers=bearer(tokens), json={}
    )
    assert missing.status_code == 422
    non_string = await client.patch(
        f"/internal/resumes/{resume_id}/photo", headers=bearer(tokens), json={"asset_id": 1}
    )
    assert non_string.status_code == 422
