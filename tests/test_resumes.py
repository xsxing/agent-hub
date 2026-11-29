"""简历 MCP 工具：走真实 /mcp 端点，验证按登录用户隔离与幂等保存。"""

import json

from sqlalchemy import create_engine, inspect

from tests.conftest import SERVER_INI, alembic_upgrade, bearer, login, register

ACCEPT = {"Accept": "application/json, text/event-stream"}


def rpc(client, tokens, name, arguments, msg_id=1):
    """调 tools/call，返回 (isError, 出错文本或解析后的数据)。"""
    body = {"jsonrpc": "2.0", "id": msg_id, "method": "tools/call",
            "params": {"name": name, "arguments": arguments}}
    headers = {**ACCEPT, **bearer(tokens)}
    response = client.post("/mcp", data=json.dumps(body), content_type="application/json",
                           headers=headers)
    result = response.get_json()["result"]
    text = result["content"][0]["text"]
    return result["isError"], text if result["isError"] else json.loads(text)


def test_save_resume_idempotent_by_title(client):
    register(client, "alice")
    alice = login(client, "alice")

    is_error, saved = rpc(client, alice, "save_resume",
                          {"title": "我的简历", "content": "# v1"})
    assert not is_error, saved
    assert set(saved) == {"id", "user_id", "title", "content", "created_at", "updated_at"}
    assert (saved["title"], saved["content"]) == ("我的简历", "# v1")
    assert saved["user_id"] == alice["user"]["id"]

    # 同名再存不新建：id 不变，内容整体更新
    is_error, updated = rpc(client, alice, "save_resume",
                            {"title": "我的简历", "content": "# v2"})
    assert not is_error, updated
    assert updated["id"] == saved["id"]
    assert updated["content"] == "# v2"
    assert updated["updated_at"] >= saved["updated_at"]

    # 不同名则另存一份
    is_error, other = rpc(client, alice, "save_resume", {"title": "英文简历", "content": "# EN"})
    assert not is_error and other["id"] != saved["id"]


def test_list_resumes_only_own_and_no_content(client):
    register(client, "alice")
    register(client, "bob")
    alice, bob = login(client, "alice"), login(client, "bob")

    rpc(client, alice, "save_resume", {"title": "旧简历", "content": "# a1"})
    rpc(client, alice, "save_resume", {"title": "新简历", "content": "# a2"})
    rpc(client, bob, "save_resume", {"title": "bob 的简历", "content": "# b1"})

    is_error, listed = rpc(client, alice, "list_resumes", {})
    assert not is_error, listed
    # 最新更新的在前；alice 是管理员也只能看到自己的简历
    assert [r["title"] for r in listed] == ["新简历", "旧简历"]
    assert all("content" not in resume for resume in listed)
    assert all(resume["user_id"] == alice["user"]["id"] for resume in listed)

    is_error, bob_resumes = rpc(client, bob, "list_resumes", {})
    assert not is_error and [r["title"] for r in bob_resumes] == ["bob 的简历"]

    # limit 必须是正整数
    assert rpc(client, alice, "list_resumes", {"limit": 0}) == (True, "limit 必须是正整数")
    is_error, first_only = rpc(client, alice, "list_resumes", {"limit": 1})
    assert not is_error and [r["title"] for r in first_only] == ["新简历"]


def test_get_and_delete_resume_scoped(client):
    register(client, "alice")
    register(client, "bob")
    alice, bob = login(client, "alice"), login(client, "bob")

    _, saved = rpc(client, alice, "save_resume", {"title": "我的简历", "content": "# alice"})
    resume_id = saved["id"]

    # 别人的简历与不存在的简历报同样的错，不泄漏存在性
    not_found = (True, f"简历不存在: {resume_id}")
    assert rpc(client, bob, "get_resume", {"resume_id": resume_id}) == not_found
    assert rpc(client, bob, "delete_resume", {"resume_id": resume_id}) == not_found
    assert rpc(client, bob, "get_resume", {"resume_id": 999}) == (True, "简历不存在: 999")

    # 本人可见、可删；删除返回被删内容，再取报不存在
    assert rpc(client, alice, "get_resume", {"resume_id": resume_id}) == (False, saved)
    assert rpc(client, alice, "delete_resume", {"resume_id": resume_id}) == (False, saved)
    assert rpc(client, alice, "get_resume", {"resume_id": resume_id}) == not_found


def test_resumes_table_added_by_migration(empty_database_url):
    """旧库停在初始迁移时没有 resumes 表；升到 head 后建出。

    用未迁移的空库：agent_database_url 会先把库迁到 agent 的 head，其版本号
    写进 alembic_version 后Hub Server的脚本目录解析不到。
    """
    url = empty_database_url
    alembic_upgrade(url, SERVER_INI, "5e0e76d55169")
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            schema = inspect(conn)
            assert schema.has_table("orders") and not schema.has_table("resumes")
    finally:
        engine.dispose()

    alembic_upgrade(url, SERVER_INI)
    try:
        with engine.connect() as conn:
            assert inspect(conn).has_table("resumes")
    finally:
        engine.dispose()
