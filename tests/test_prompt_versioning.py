"""提示词版本化、发布、A/B 实验与回滚测试（变更 J）。

覆盖：
1. Alembic 迁移 upgrade/downgrade 往返（e1f2a3b4c5d6 → f2a3b4c5d6e7）；
2. 版本 CRUD、权限、版本号自增、草稿编辑/删除、发布归档、回滚；
3. 运行时解析优先级（active 实验 > published 版本 > preset）、组装顺序、
   诊断/metrics 记录与数据库错误降级；
4. A/B 确定性分流（同会话稳定、分布接近流量比例）；
5. 实验校验、唯一 active、启停、发布/回滚自动停止实验；
6. 审计日志动作与登录用户只读端点。
"""

from __future__ import annotations

import uuid

import psycopg
import pytest
from agent_runtime.agents import CHAT_AGENT
from agent_runtime.models import AgentRun, PromptExperiment, PromptVersion
from agent_runtime.prompt_security import SECURITY_POLICY_HEADING
from agent_runtime.prompts.registry import assign_variant
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text

from tests.conftest import AGENT_INI, alembic_upgrade, login, register
from tests.fakes import FakeGateway

AGENT_PROMPT_REVISION = "f2a3b4c5d6e7"
AGENT_PREVIOUS_REVISION = "e1f2a3b4c5d6"

EXPECTED_VERSION_COLUMNS = {
    "id",
    "agent_name",
    "version",
    "system_prompt",
    "status",
    "notes",
    "label",
    "created_by",
    "created_at",
    "published_at",
    "archived_at",
}
EXPECTED_EXPERIMENT_COLUMNS = {
    "id",
    "agent_name",
    "name",
    "variant_a_version_id",
    "variant_b_version_id",
    "traffic_b_percent",
    "status",
    "created_by",
    "created_at",
    "updated_at",
}


# ---------------------------------------------------------------------------
# fixtures 与辅助函数
# ---------------------------------------------------------------------------


@pytest.fixture
def agent_gateway():
    return FakeGateway()


@pytest.fixture
def agent_app(tmp_path, monkeypatch, live_server, agent_database_url, agent_gateway):
    """隔离工作区根目录并开启工作区工具，用于验证提示词组装顺序。"""
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    monkeypatch.setenv("HUB_SERVER_URL", live_server)
    monkeypatch.setenv("AGENT_RUNTIME_DATABASE_URL", agent_database_url)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fake")
    monkeypatch.setenv("AGENT_APPROVAL_TOKEN_KEY", "test-approval-key-0123456789abcdef")
    monkeypatch.setenv("AGENT_WORKSPACE_ROOT", str(tmp_path / "wsroot"))
    monkeypatch.setenv("AGENT_WORKSPACE_TOOLS_ENABLED", "true")
    monkeypatch.setenv("AGENT_WORKSPACE_SANDBOX_URL", "http://sandbox:8000")
    from agent_runtime.app import create_app

    return create_app(
        llm_gateway=agent_gateway,
        checkpointer=InMemorySaver(),
        store=InMemoryStore(),
    )


@pytest.fixture
async def tokens(client):
    await register(client, "promptadmin")
    await register(client, "promptuser")
    admin = await login(client, "promptadmin")
    user = await login(client, "promptuser")
    return {
        "admin": admin["access_token"],
        "user": user["access_token"],
        "admin_id": admin["user"]["id"],
        "user_id": user["user"]["id"],
    }


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _create_version(
    agent_client,
    token: str,
    agent: str = "chat",
    **body,
) -> dict:
    response = await agent_client.post(
        f"/api/admin/prompts/{agent}/versions", json=body, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _publish(agent_client, token: str, version: int, agent: str = "chat") -> dict:
    response = await agent_client.post(
        f"/api/admin/prompts/{agent}/versions/{version}/publish", headers=auth(token)
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _chat(agent_client, gateway: FakeGateway, token: str, message: str = "你好", **extra):
    gateway.add("收到")
    response = await agent_client.post(
        "/api/agents/chat/chat",
        json={"message": message, **extra},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    return response.json()


def _sync_url(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _connect(url: str) -> psycopg.Connection:
    return psycopg.connect(_sync_url(url), autocommit=True)


def _alembic_downgrade(url: str, ini_path: str, revision: str) -> None:
    cfg = Config(ini_path)
    cfg.attributes["url"] = url
    command.downgrade(cfg, revision)


def _session_id_for_variant(experiment_id: int, percent: int, want: str) -> str:
    for _ in range(200):
        candidate = str(uuid.uuid4())
        if assign_variant(experiment_id, percent, session_id=candidate) == want:
            return candidate
    raise AssertionError(f"无法生成变体 {want} 的会话 id")


# ---------------------------------------------------------------------------
# 1. 迁移往返
# ---------------------------------------------------------------------------


def test_prompt_versioning_migration_roundtrip(empty_database_url):
    url = empty_database_url
    alembic_upgrade(url, AGENT_INI, AGENT_PREVIOUS_REVISION)
    with _connect(url) as conn:
        for table in ("prompt_versions", "prompt_experiments"):
            assert conn.execute("SELECT to_regclass(%s)", (f"public.{table}",)).fetchone() == (
                None,
            )
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            AGENT_PREVIOUS_REVISION,
        )

    alembic_upgrade(url, AGENT_INI, AGENT_PROMPT_REVISION)
    with _connect(url) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            AGENT_PROMPT_REVISION,
        )
        version_columns = {
            row[0]
            for row in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'prompt_versions'"
            ).fetchall()
        }
        assert version_columns == EXPECTED_VERSION_COLUMNS
        experiment_columns = {
            row[0]
            for row in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'prompt_experiments'"
            ).fetchall()
        }
        assert experiment_columns == EXPECTED_EXPERIMENT_COLUMNS
        unique_version = conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE tablename = 'prompt_versions' "
            "AND indexname = 'uq_prompt_versions_agent_version'"
        ).fetchone()
        assert unique_version is not None and "UNIQUE" in unique_version[0]
        published_partial = conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE tablename = 'prompt_versions' "
            "AND indexname = 'uq_prompt_versions_published_per_agent'"
        ).fetchone()
        assert published_partial is not None
        assert "UNIQUE" in published_partial[0] and "WHERE" in published_partial[0]
        active_partial = conn.execute(
            "SELECT indexdef FROM pg_indexes WHERE tablename = 'prompt_experiments' "
            "AND indexname = 'uq_prompt_experiments_active_per_agent'"
        ).fetchone()
        assert active_partial is not None
        assert "UNIQUE" in active_partial[0] and "WHERE" in active_partial[0]
        fk_count = conn.execute(
            "SELECT count(*) FROM pg_constraint WHERE conrelid = 'prompt_experiments'::regclass "
            "AND contype = 'f'"
        ).fetchone()
        assert fk_count == (2,)

    _alembic_downgrade(url, AGENT_INI, AGENT_PREVIOUS_REVISION)
    with _connect(url) as conn:
        for table in ("prompt_versions", "prompt_experiments"):
            assert conn.execute("SELECT to_regclass(%s)", (f"public.{table}",)).fetchone() == (
                None,
            )
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            AGENT_PREVIOUS_REVISION,
        )
    alembic_upgrade(url, AGENT_INI, AGENT_PROMPT_REVISION)
    with _connect(url) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            AGENT_PROMPT_REVISION,
        )


# ---------------------------------------------------------------------------
# 2. 版本 CRUD / 权限 / 版本号 / 发布 / 回滚 / 审计
# ---------------------------------------------------------------------------


async def test_admin_prompt_version_crud_publish_and_rollback(client, agent_client, tokens):
    admin_h = auth(tokens["admin"])
    user_h = auth(tokens["user"])

    # 权限：未登录 401，普通用户 403
    assert (await agent_client.get("/api/admin/prompts")).status_code == 401
    assert (await agent_client.get("/api/admin/prompts", headers=user_h)).status_code == 403
    assert (
        await agent_client.post(
            "/api/admin/prompts/chat/versions",
            json={"system_prompt": "x"},
            headers=user_h,
        )
    ).status_code == 403

    overview = await agent_client.get("/api/admin/prompts", headers=admin_h)
    assert overview.status_code == 200, overview.text
    agents = {item["agent_name"]: item for item in overview.json()["agents"]}
    assert "chat" in agents and "resume" in agents
    assert agents["chat"]["published_version"] is None
    assert agents["chat"]["active_experiment"] is None
    assert agents["chat"]["preset_system_prompt"] == CHAT_AGENT.system_prompt

    # 从提示词文本创建草稿 → version 1
    v1 = await _create_version(
        agent_client,
        tokens["admin"],
        system_prompt="自定义提示词版本一",
        notes="第一版",
        label="v1-label",
    )
    assert v1["version"] == 1
    assert v1["status"] == "draft"
    assert v1["system_prompt"] == "自定义提示词版本一"
    assert v1["notes"] == "第一版"
    assert v1["label"] == "v1-label"
    assert v1["created_by"] == tokens["admin_id"]
    assert v1["published_at"] is None

    # 从 preset 创建草稿 → version 2
    v2 = await _create_version(agent_client, tokens["admin"], from_preset=True)
    assert v2["version"] == 2
    assert v2["system_prompt"] == CHAT_AGENT.system_prompt
    assert v2["status"] == "draft"

    # 空提示词/未知 agent 校验
    empty = await agent_client.post(
        "/api/admin/prompts/chat/versions",
        json={"system_prompt": "   "},
        headers=admin_h,
    )
    assert empty.status_code == 400, empty.text
    unknown = await agent_client.get("/api/admin/prompts/unknown-agent/versions", headers=admin_h)
    assert unknown.status_code == 404

    # 草稿编辑
    patched = await agent_client.patch(
        "/api/admin/prompts/chat/versions/1",
        json={"system_prompt": "自定义提示词版本一（修订）", "notes": "改过"},
        headers=admin_h,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["system_prompt"] == "自定义提示词版本一（修订）"
    assert patched.json()["notes"] == "改过"
    assert patched.json()["version"] == 1

    # 列表（按版本号升序）
    listed = await agent_client.get("/api/admin/prompts/chat/versions", headers=admin_h)
    assert listed.status_code == 200
    assert [item["version"] for item in listed.json()] == [1, 2]

    # 发布 v1；再发布 v2 时 v1 归档
    pub1 = await _publish(agent_client, tokens["admin"], 1)
    assert pub1["status"] == "published"
    assert pub1["published_at"] is not None
    pub2 = await _publish(agent_client, tokens["admin"], 2)
    assert pub2["status"] == "published"
    versions = {
        item["version"]: item
        for item in (
            await agent_client.get("/api/admin/prompts/chat/versions", headers=admin_h)
        ).json()
    }
    assert versions[1]["status"] == "archived"
    assert versions[1]["archived_at"] is not None
    assert versions[2]["status"] == "published"
    assert sum(1 for item in versions.values() if item["status"] == "published") == 1

    # 已发布/已归档版本不可编辑或删除
    patch_published = await agent_client.patch(
        "/api/admin/prompts/chat/versions/2",
        json={"system_prompt": "改不了"},
        headers=admin_h,
    )
    assert patch_published.status_code == 409
    delete_published = await agent_client.delete(
        "/api/admin/prompts/chat/versions/2", headers=admin_h
    )
    assert delete_published.status_code == 409
    delete_archived = await agent_client.delete(
        "/api/admin/prompts/chat/versions/1", headers=admin_h
    )
    assert delete_archived.status_code == 409

    # 草稿删除
    v3 = await _create_version(agent_client, tokens["admin"], system_prompt="临时草稿")
    assert v3["version"] == 3
    deleted = await agent_client.delete("/api/admin/prompts/chat/versions/3", headers=admin_h)
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted"] == v3["id"]

    # 回滚到 v1（重新发布，v2 归档）
    rollback = await agent_client.post(
        "/api/admin/prompts/chat/versions/1/rollback", headers=admin_h
    )
    assert rollback.status_code == 200, rollback.text
    assert rollback.json()["status"] == "published"
    versions = {
        item["version"]: item
        for item in (
            await agent_client.get("/api/admin/prompts/chat/versions", headers=admin_h)
        ).json()
    }
    assert versions[1]["status"] == "published"
    assert versions[2]["status"] == "archived"

    # 另有 body 形式的 rollback 端点
    rollback_body = await agent_client.post(
        "/api/admin/prompts/chat/rollback", json={"version": 2}, headers=admin_h
    )
    assert rollback_body.status_code == 200, rollback_body.text
    assert rollback_body.json()["version"] == 2
    assert rollback_body.json()["status"] == "published"

    # 审计日志包含 create/publish/rollback（以及 draft update/delete）
    logs_response = await agent_client.get("/api/admin/audit-logs", headers=admin_h)
    assert logs_response.status_code == 200, logs_response.text
    actions = [item["action"] for item in logs_response.json()["logs"]]
    for expected in (
        "prompt.version_created",
        "prompt.version_published",
        "prompt.version_rollback",
        "prompt.version_updated",
        "prompt.version_deleted",
    ):
        assert expected in actions, expected
    created_log = next(
        item for item in logs_response.json()["logs"] if item["action"] == "prompt.version_created"
    )
    assert created_log["resource_type"] == "prompt_version"
    assert created_log["actor_type"] == "user"
    assert created_log["detail"]["agent_name"] == "chat"
    assert "system_prompt" not in created_log["detail"]


async def test_readonly_prompt_endpoints_for_logged_in_users(agent_client, tokens):
    admin_h = auth(tokens["admin"])
    user_h = auth(tokens["user"])
    await _create_version(agent_client, tokens["admin"], system_prompt="仅管理员可见正文")
    await _publish(agent_client, tokens["admin"], 1)

    assert (await agent_client.get("/api/prompts")).status_code == 401
    mine = await agent_client.get("/api/prompts", headers=user_h)
    assert mine.status_code == 200, mine.text
    agents = {item["agent_name"]: item for item in mine.json()["agents"]}
    chat = agents["chat"]
    assert chat["published_version"]["version"] == 1
    assert "preset_system_prompt" not in chat
    assert "system_prompt" not in chat["published_version"]

    detail = await agent_client.get("/api/prompts/chat", headers=user_h)
    assert detail.status_code == 200
    assert detail.json()["agent_name"] == "chat"
    missing = await agent_client.get("/api/prompts/unknown-agent", headers=user_h)
    assert missing.status_code == 404

    # 管理员版本列表仍含正文
    admin_versions = await agent_client.get("/api/admin/prompts/chat/versions", headers=admin_h)
    assert admin_versions.json()[0]["system_prompt"] == "仅管理员可见正文"


# ---------------------------------------------------------------------------
# 3. 运行时解析、组装顺序、诊断/metrics、数据库错误降级
# ---------------------------------------------------------------------------


async def test_runtime_prompt_resolution_override_and_metrics(
    agent_client, agent_gateway, agent_db, tokens
):
    user_token = tokens["user"]
    # 未配置版本：回退 preset，安全策略仍追加，工作区说明追加在 preset 之后
    first = await _chat(agent_client, agent_gateway, user_token, "第一轮")
    system_prompt = agent_gateway.seen[-1]["messages"][0]["content"]
    assert system_prompt.startswith(CHAT_AGENT.system_prompt)
    assert "当前会话有独立工作区" in system_prompt
    assert SECURITY_POLICY_HEADING in system_prompt
    assert system_prompt.index("当前会话有独立工作区") < system_prompt.index(
        SECURITY_POLICY_HEADING
    )
    run = await agent_db.get(AgentRun, first["run_id"])
    assert run is not None
    assert run.metrics["prompt_source"] == "preset"
    assert "prompt_version_id" not in run.metrics
    assert "prompt_variant" not in run.metrics

    # 发布自定义版本后：替换 preset 正文，且仍位于工作区/安全策略之前
    created = await _create_version(
        agent_client, tokens["admin"], system_prompt="自定义生效提示词-ABC"
    )
    await _publish(agent_client, tokens["admin"], created["version"])
    second = await _chat(
        agent_client, agent_gateway, user_token, "第二轮", session_id=first["session_id"]
    )
    system_prompt = agent_gateway.seen[-1]["messages"][0]["content"]
    assert "自定义生效提示词-ABC" in system_prompt
    assert CHAT_AGENT.system_prompt not in system_prompt
    assert "当前会话有独立工作区" in system_prompt
    assert SECURITY_POLICY_HEADING in system_prompt
    assert system_prompt.index("自定义生效提示词-ABC") < system_prompt.index("当前会话有独立工作区")
    assert system_prompt.index("当前会话有独立工作区") < system_prompt.index(
        SECURITY_POLICY_HEADING
    )
    run = await agent_db.get(AgentRun, second["run_id"])
    assert run is not None
    assert run.metrics["prompt_source"] == "published"
    assert run.metrics["prompt_version"] == created["version"]
    assert run.metrics["prompt_version_id"] == created["id"]
    assert "prompt_variant" not in run.metrics


async def test_runtime_prompt_resolution_db_error_falls_back_to_preset(
    agent_client, agent_gateway, agent_app, agent_db, tokens, caplog
):
    async def boom(session, agent_name):
        raise RuntimeError("prompt table unavailable")

    resolver = agent_app.state.prompt_resolver
    resolver._load_snapshot = boom  # type: ignore[method-assign]
    resolver.invalidate()
    with caplog.at_level("WARNING"):
        body = await _chat(agent_client, agent_gateway, tokens["user"], "降级测试")
    system_prompt = agent_gateway.seen[-1]["messages"][0]["content"]
    assert system_prompt.startswith(CHAT_AGENT.system_prompt)
    assert SECURITY_POLICY_HEADING in system_prompt
    assert any("加载提示词版本失败" in record.getMessage() for record in caplog.records)
    run = await agent_db.get(AgentRun, body["run_id"])
    assert run is not None
    assert run.metrics["prompt_source"] == "preset"
    assert run.metrics["prompt_fallback_reason"] == "db_error"


async def test_runtime_prompt_resolution_real_db_error_keeps_session_usable(
    agent_client, agent_gateway, agent_app, agent_db, tokens, caplog
):
    """真实 SQL 错误（提示词表缺失）在 SAVEPOINT 内回滚，降级 preset 且不破坏后续事务。"""
    await agent_db.execute(text("DROP TABLE prompt_experiments"))
    await agent_db.commit()
    agent_app.state.prompt_resolver.invalidate()
    with caplog.at_level("WARNING"):
        body = await _chat(agent_client, agent_gateway, tokens["user"], "真实降级")
    assert body["reply"] == "收到"
    assert agent_gateway.seen[-1]["messages"][0]["content"].startswith(CHAT_AGENT.system_prompt)
    assert any("加载提示词版本失败" in record.getMessage() for record in caplog.records)
    run = await agent_db.get(AgentRun, body["run_id"])
    assert run is not None
    assert run.metrics["prompt_source"] == "preset"
    assert run.metrics["prompt_fallback_reason"] == "db_error"


# ---------------------------------------------------------------------------
# 4. A/B 确定性分流与实验
# ---------------------------------------------------------------------------


def test_assign_variant_is_deterministic_and_matches_traffic():
    assert assign_variant(1, 0, session_id="s1") == "a"
    assert assign_variant(1, 100, session_id="s1") == "b"
    assert all(assign_variant(1, 0, session_id=f"s-{i}") == "a" for i in range(50))
    assert all(assign_variant(1, 100, session_id=f"s-{i}") == "b" for i in range(50))

    for session_id in ("session-a", "session-b", "3f0c..."):
        first = assign_variant(7, 30, session_id=session_id)
        assert assign_variant(7, 30, session_id=session_id) == first
    # 无 session 时退回 user id，结果同样稳定
    assert assign_variant(7, 30, user_id=42) == assign_variant(7, 30, user_id=42)

    seeded = [str(uuid.UUID(int=i)) for i in range(2000)]
    b_count = sum(1 for sid in seeded if assign_variant(11, 30, session_id=sid) == "b")
    ratio = b_count / len(seeded)
    assert 0.24 <= ratio <= 0.36, ratio


async def _prepare_two_versions(agent_client, token):
    v1 = await _create_version(agent_client, token, system_prompt="变体A提示词")
    await _publish(agent_client, token, v1["version"])
    v2 = await _create_version(agent_client, token, system_prompt="变体B提示词")
    await _publish(agent_client, token, v2["version"])
    return v1, v2


async def test_experiment_crud_validation_and_start_stop(client, agent_client, agent_db, tokens):
    admin_h = auth(tokens["admin"])
    user_h = auth(tokens["user"])
    v1, v2 = await _prepare_two_versions(agent_client, tokens["admin"])

    # 非管理员不可访问实验接口
    assert (
        await agent_client.get("/api/admin/prompts/chat/experiments", headers=user_h)
    ).status_code == 403

    # 草稿版本不能作为实验变体
    draft = await _create_version(agent_client, tokens["admin"], system_prompt="草稿")
    bad_draft = await agent_client.post(
        "/api/admin/prompts/chat/experiments",
        json={
            "name": "bad",
            "variant_a_version_id": v1["id"],
            "variant_b_version_id": draft["id"],
            "traffic_b_percent": 50,
        },
        headers=admin_h,
    )
    assert bad_draft.status_code == 400, bad_draft.text

    # 同版本 / 不同 agent / 流量越界 / 缺版本均 400
    for payload in (
        {
            "name": "same",
            "variant_a_version_id": v1["id"],
            "variant_b_version_id": v1["id"],
            "traffic_b_percent": 50,
        },
        {
            "name": "traffic-low",
            "variant_a_version_id": v1["id"],
            "variant_b_version_id": v2["id"],
            "traffic_b_percent": -1,
        },
        {
            "name": "traffic-high",
            "variant_a_version_id": v1["id"],
            "variant_b_version_id": v2["id"],
            "traffic_b_percent": 101,
        },
        {
            "name": "missing",
            "variant_a_version_id": 999999,
            "variant_b_version_id": v2["id"],
            "traffic_b_percent": 50,
        },
    ):
        response = await agent_client.post(
            "/api/admin/prompts/chat/experiments", json=payload, headers=admin_h
        )
        assert response.status_code == 400, (payload, response.text)

    # 其他 agent 的版本不可用
    other_v = await _create_version(
        agent_client, tokens["admin"], agent="resume", system_prompt="简历版本"
    )
    await _publish(agent_client, tokens["admin"], other_v["version"], agent="resume")
    cross_agent = await agent_client.post(
        "/api/admin/prompts/chat/experiments",
        json={
            "name": "cross",
            "variant_a_version_id": v1["id"],
            "variant_b_version_id": other_v["id"],
            "traffic_b_percent": 50,
        },
        headers=admin_h,
    )
    assert cross_agent.status_code == 400

    # 正常创建 draft
    created = await agent_client.post(
        "/api/admin/prompts/chat/experiments",
        json={
            "name": "五十对五十",
            "variant_a_version_id": v1["id"],
            "variant_b_version_id": v2["id"],
            "traffic_b_percent": 50,
        },
        headers=admin_h,
    )
    assert created.status_code == 200, created.text
    exp = created.json()
    assert exp["status"] == "draft"
    assert exp["traffic_b_percent"] == 50
    assert exp["variant_a_version"] == 1
    assert exp["variant_b_version"] == 2
    assert exp["created_by"] == tokens["admin_id"]

    # 草稿可编辑
    updated = await agent_client.patch(
        f"/api/admin/prompts/chat/experiments/{exp['id']}",
        json={"traffic_b_percent": 20, "name": "二八开"},
        headers=admin_h,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["traffic_b_percent"] == 20
    assert updated.json()["name"] == "二八开"

    # 启动
    started = await agent_client.post(
        f"/api/admin/prompts/chat/experiments/{exp['id']}/start", headers=admin_h
    )
    assert started.status_code == 200, started.text
    assert started.json()["status"] == "active"
    # 幂等再次启动
    again = await agent_client.post(
        f"/api/admin/prompts/chat/experiments/{exp['id']}/start", headers=admin_h
    )
    assert again.status_code == 200
    assert again.json()["status"] == "active"

    # 仅允许一个 active 实验
    second = await agent_client.post(
        "/api/admin/prompts/chat/experiments",
        json={
            "name": "第二个",
            "variant_a_version_id": v1["id"],
            "variant_b_version_id": v2["id"],
            "traffic_b_percent": 50,
        },
        headers=admin_h,
    )
    second_id = second.json()["id"]
    conflict = await agent_client.post(
        f"/api/admin/prompts/chat/experiments/{second_id}/start", headers=admin_h
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["detail"]["code"] == "experiment_active_exists"
    # active 实验不能编辑/删除/再次被停用以外的状态修改
    assert (
        await agent_client.patch(
            f"/api/admin/prompts/chat/experiments/{exp['id']}",
            json={"traffic_b_percent": 30},
            headers=admin_h,
        )
    ).status_code == 409
    assert (
        await agent_client.delete(
            f"/api/admin/prompts/chat/experiments/{exp['id']}", headers=admin_h
        )
    ).status_code == 409

    # 停止后可删除第二个草稿
    stopped = await agent_client.post(
        f"/api/admin/prompts/chat/experiments/{exp['id']}/stop", headers=admin_h
    )
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["status"] == "stopped"
    deleted = await agent_client.delete(
        f"/api/admin/prompts/chat/experiments/{second_id}", headers=admin_h
    )
    assert deleted.status_code == 200

    # 列表/单条查询/状态过滤
    listed = await agent_client.get("/api/admin/prompts/chat/experiments", headers=admin_h)
    assert listed.status_code == 200
    assert len(listed.json()) == 1
    assert listed.json()[0]["status"] == "stopped"
    only_stopped = await agent_client.get(
        "/api/admin/prompts/chat/experiments?status=stopped", headers=admin_h
    )
    assert [item["id"] for item in only_stopped.json()] == [exp["id"]]
    single = await agent_client.get(
        f"/api/admin/prompts/chat/experiments/{exp['id']}", headers=admin_h
    )
    assert single.status_code == 200

    # 审计归档
    logs = (
        await agent_client.get(
            "/api/admin/audit-logs?resource_type=prompt_experiment", headers=admin_h
        )
    ).json()["logs"]
    actions = {item["action"] for item in logs}
    assert {
        "prompt.experiment_created",
        "prompt.experiment_updated",
        "prompt.experiment_started",
        "prompt.experiment_stopped",
        "prompt.experiment_deleted",
    } <= actions


async def test_runtime_ab_experiment_deterministic_and_stop_fallback(
    agent_client, agent_gateway, agent_db, tokens
):
    admin_h = auth(tokens["admin"])
    user_token = tokens["user"]
    v1, v2 = await _prepare_two_versions(agent_client, tokens["admin"])
    created = await agent_client.post(
        "/api/admin/prompts/chat/experiments",
        json={
            "name": "AB 实验",
            "variant_a_version_id": v1["id"],
            "variant_b_version_id": v2["id"],
            "traffic_b_percent": 50,
        },
        headers=admin_h,
    )
    exp_id = created.json()["id"]
    started = await agent_client.post(
        f"/api/admin/prompts/chat/experiments/{exp_id}/start", headers=admin_h
    )
    assert started.status_code == 200, started.text

    # 选择一个会分到 A 的新会话，验证首次运行与同会话后续运行稳定为 A
    sid_a = _session_id_for_variant(exp_id, 50, "a")
    run_a = await _chat(agent_client, agent_gateway, user_token, "A 会话", draft_session_id=sid_a)
    assert run_a["session_id"] == sid_a
    prompt_a = agent_gateway.seen[-1]["messages"][0]["content"]
    assert "变体A提示词" in prompt_a
    metrics_a = (await agent_db.get(AgentRun, run_a["run_id"])).metrics
    assert metrics_a["prompt_source"] == "experiment"
    assert metrics_a["prompt_variant"] == "a"
    assert metrics_a["prompt_version"] == v1["version"]
    assert metrics_a["prompt_version_id"] == v1["id"]
    assert metrics_a["prompt_experiment_id"] == exp_id

    # 同一会话再次运行仍为 A（即使改了流量比例以外的一切都不影响）
    run_a2 = await _chat(
        agent_client,
        agent_gateway,
        user_token,
        "A 会话第二轮",
        session_id=run_a["session_id"],
    )
    assert "变体A提示词" in agent_gateway.seen[-1]["messages"][0]["content"]
    metrics_a2 = (await agent_db.get(AgentRun, run_a2["run_id"])).metrics
    assert metrics_a2["prompt_variant"] == "a"
    assert metrics_a2["prompt_version"] == v1["version"]

    # 选择一个会分到 B 的新会话
    sid_b = _session_id_for_variant(exp_id, 50, "b")
    run_b = await _chat(agent_client, agent_gateway, user_token, "B 会话", draft_session_id=sid_b)
    prompt_b = agent_gateway.seen[-1]["messages"][0]["content"]
    assert "变体B提示词" in prompt_b
    metrics_b = (await agent_db.get(AgentRun, run_b["run_id"])).metrics
    assert metrics_b["prompt_source"] == "experiment"
    assert metrics_b["prompt_variant"] == "b"
    assert metrics_b["prompt_version"] == v2["version"]
    assert metrics_b["prompt_version_id"] == v2["id"]

    # 停止实验：回退到当前 published 版本（v2）
    stopped = await agent_client.post(
        f"/api/admin/prompts/chat/experiments/{exp_id}/stop", headers=admin_h
    )
    assert stopped.status_code == 200
    run_stopped = await _chat(agent_client, agent_gateway, user_token, "停止后", session_id=sid_a)
    assert "变体B提示词" in agent_gateway.seen[-1]["messages"][0]["content"]
    metrics_stopped = (await agent_db.get(AgentRun, run_stopped["run_id"])).metrics
    assert metrics_stopped["prompt_source"] == "published"
    assert metrics_stopped["prompt_version"] == v2["version"]
    assert "prompt_variant" not in metrics_stopped


async def test_publish_and_rollback_stop_active_experiment(
    agent_client, agent_gateway, agent_db, tokens
):
    admin_h = auth(tokens["admin"])
    user_token = tokens["user"]
    v1, v2 = await _prepare_two_versions(agent_client, tokens["admin"])
    created = await agent_client.post(
        "/api/admin/prompts/chat/experiments",
        json={
            "name": "将被回滚停止",
            "variant_a_version_id": v1["id"],
            "variant_b_version_id": v2["id"],
            "traffic_b_percent": 100,
        },
        headers=admin_h,
    )
    exp_id = created.json()["id"]
    assert (
        await agent_client.post(
            f"/api/admin/prompts/chat/experiments/{exp_id}/start", headers=admin_h
        )
    ).status_code == 200

    # 回滚到 v1：实验自动停止，后续运行使用 published v1
    rollback = await agent_client.post(
        f"/api/admin/prompts/chat/versions/{v1['version']}/rollback", headers=admin_h
    )
    assert rollback.status_code == 200, rollback.text
    assert rollback.json()["status"] == "published"
    experiments = await agent_client.get("/api/admin/prompts/chat/experiments", headers=admin_h)
    assert experiments.json()[0]["status"] == "stopped"

    body = await _chat(agent_client, agent_gateway, user_token, "回滚后")
    assert "变体A提示词" in agent_gateway.seen[-1]["messages"][0]["content"]
    metrics = (await agent_db.get(AgentRun, body["run_id"])).metrics
    assert metrics["prompt_source"] == "published"
    assert metrics["prompt_version"] == v1["version"]
    assert "prompt_variant" not in metrics

    # 审计 detail 记录被停止的实验
    logs = (
        await agent_client.get(
            "/api/admin/audit-logs?action=prompt.version_rollback", headers=admin_h
        )
    ).json()["logs"]
    assert logs
    assert logs[0]["detail"]["stopped_experiment_id"] == exp_id

    # 数据库里实验与版本状态与 API 一致
    row = await agent_db.get(PromptExperiment, exp_id)
    assert row is not None and row.status == "stopped"
    versions = list((await agent_db.scalars(select(PromptVersion))).all())
    assert {(item.version, item.status) for item in versions} == {
        (v1["version"], "published"),
        (v2["version"], "archived"),
    }
