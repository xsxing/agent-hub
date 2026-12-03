"""简历 MCP 工具：走真实 /mcp 端点，验证按登录用户隔离与幂等保存。"""

import json

from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

from tests.asgi_utils import alembic_upgrade_async
from tests.conftest import SERVER_INI, bearer, login, register

ACCEPT = {"Accept": "application/json"}


async def open_session(client, tokens):
    """建立 MCP 会话（initialize + initialized），返回后续请求需要的头。"""
    headers = {**ACCEPT, **bearer(tokens)}
    init = await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
        headers=headers,
    )
    session_headers = {
        **headers,
        "Mcp-Session-Id": init.headers["mcp-session-id"],
        "MCP-Protocol-Version": "2025-03-26",
    }
    await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=session_headers,
    )
    return session_headers


async def rpc(client, tokens, name, arguments, msg_id=1):
    """调 tools/call，返回 (isError, 出错文本或解析后的数据)。"""
    body = {
        "jsonrpc": "2.0",
        "id": msg_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    headers = await open_session(client, tokens)
    response = await client.post("/mcp", json=body, headers=headers)
    result = response.json()["result"]
    text = result["content"][0]["text"]
    return result["isError"], text if result["isError"] else json.loads(text)


async def test_save_resume_idempotent_by_title(client):
    await register(client, "alice")
    alice = await login(client, "alice")

    is_error, saved = await rpc(
        client, alice, "save_resume", {"title": "我的简历", "content": "# v1"}
    )
    assert not is_error, saved
    assert set(saved) == {
        "id",
        "user_id",
        "title",
        "content",
        "photo_asset_id",
        "created_at",
        "updated_at",
    }
    assert (saved["title"], saved["content"]) == ("我的简历", "# v1")
    assert saved["user_id"] == alice["user"]["id"]

    # 同名再存不新建：id 不变，内容整体更新
    is_error, updated = await rpc(
        client, alice, "save_resume", {"title": "我的简历", "content": "# v2"}
    )
    assert not is_error, updated
    assert updated["id"] == saved["id"]
    assert updated["content"] == "# v2"
    assert updated["updated_at"] >= saved["updated_at"]

    # 不同名则另存一份
    is_error, other = await rpc(
        client, alice, "save_resume", {"title": "英文简历", "content": "# EN"}
    )
    assert not is_error and other["id"] != saved["id"]


async def test_list_resumes_only_own_and_no_content(client):
    await register(client, "alice")
    await register(client, "bob")
    alice, bob = await login(client, "alice"), await login(client, "bob")

    await rpc(client, alice, "save_resume", {"title": "旧简历", "content": "# a1"})
    await rpc(client, alice, "save_resume", {"title": "新简历", "content": "# a2"})
    await rpc(client, bob, "save_resume", {"title": "bob 的简历", "content": "# b1"})

    is_error, listed = await rpc(client, alice, "list_resumes", {})
    assert not is_error, listed
    # 最新更新的在前；alice 是管理员也只能看到自己的简历
    assert [r["title"] for r in listed] == ["新简历", "旧简历"]
    assert all("content" not in resume for resume in listed)
    assert all(resume["user_id"] == alice["user"]["id"] for resume in listed)

    is_error, bob_resumes = await rpc(client, bob, "list_resumes", {})
    assert not is_error and [r["title"] for r in bob_resumes] == ["bob 的简历"]

    # limit 必须是正整数
    assert await rpc(client, alice, "list_resumes", {"limit": 0}) == (True, "limit 必须是正整数")
    is_error, first_only = await rpc(client, alice, "list_resumes", {"limit": 1})
    assert not is_error and [r["title"] for r in first_only] == ["新简历"]


async def test_get_and_delete_resume_scoped(client):
    await register(client, "alice")
    await register(client, "bob")
    alice, bob = await login(client, "alice"), await login(client, "bob")

    _, saved = await rpc(client, alice, "save_resume", {"title": "我的简历", "content": "# alice"})
    resume_id = saved["id"]

    # 别人的简历与不存在的简历报同样的错，不泄漏存在性
    not_found = (True, f"简历不存在: {resume_id}")
    assert await rpc(client, bob, "get_resume", {"resume_id": resume_id}) == not_found
    assert await rpc(client, bob, "delete_resume", {"resume_id": resume_id}) == not_found
    assert await rpc(client, bob, "get_resume", {"resume_id": 999}) == (True, "简历不存在: 999")

    # 本人可见、可删；删除返回被删内容，再取报不存在
    assert await rpc(client, alice, "get_resume", {"resume_id": resume_id}) == (False, saved)
    assert await rpc(client, alice, "delete_resume", {"resume_id": resume_id}) == (False, saved)
    assert await rpc(client, alice, "get_resume", {"resume_id": resume_id}) == not_found


async def test_resumes_table_added_by_migration(empty_database_url):
    """旧库停在初始迁移时没有 resumes 表；升到 head 后建出。

    用未迁移的空库：agent_database_url 会先把库迁到 agent 的 head，其版本号
    写进 alembic_version 后Hub Server的脚本目录解析不到。
    """
    url = empty_database_url
    await alembic_upgrade_async(url, SERVER_INI, "5e0e76d55169")

    async def table_exists(name: str) -> bool:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                return await conn.run_sync(lambda c: inspect(c).has_table(name))
        finally:
            await engine.dispose()

    assert await table_exists("orders")
    assert not await table_exists("resumes")

    await alembic_upgrade_async(url, SERVER_INI)
    assert await table_exists("resumes")
