"""技能运行时：提示词组装、会话绑定、load_skill/read_skill_file 工具。"""

from __future__ import annotations

import io
import zipfile
from dataclasses import replace

import pytest
from agent_runtime.framework.config import Settings
from agent_runtime.framework.llm import FakeGateway
from agent_runtime.framework.models import Observation
from agent_runtime.framework.tools import RestMcpProxySource
from agent_runtime.skills.models import Skill
from agent_runtime.skills.prompt import compose_system_prompt
from agent_runtime.skills.service import SkillError, resolve_skill_ids

from tests.conftest import login, register

MD = """---
name: refund-answer
title: 退款答复
description: 按退款政策回答客户问题
when_to_use: 用户询问退款
---

先检索退款政策，再按模板回答。
"""

MD_TWO = """---
name: meeting-notes
title: 会议纪要
description: 把会议记录整理成待办
---

先提取结论，再列待办。
"""


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def agent_gateway():
    return FakeGateway()


@pytest.fixture(autouse=True)
def no_rest_tools(monkeypatch):
    async def list_specs(self, ctx):
        return []

    async def execute(self, spec, args, ctx):
        return Observation(ok=True, text="[]", data=[])

    monkeypatch.setattr(RestMcpProxySource, "list_specs", list_specs)
    monkeypatch.setattr(RestMcpProxySource, "execute", execute)


@pytest.fixture
async def admin_token(client):
    await register(client, "skillsruntimeadmin")
    return (await login(client, "skillsruntimeadmin"))["access_token"]


@pytest.fixture
async def token(client, admin_token):
    await register(client, "skillsruntimeuser")
    return (await login(client, "skillsruntimeuser"))["access_token"]


@pytest.fixture
async def token_b(client, admin_token, token):
    await register(client, "skillsruntimeother")
    return (await login(client, "skillsruntimeother"))["access_token"]


async def upload(agent_client, token: str, content: str = MD):
    return await agent_client.post(
        "/api/skills",
        files={"file": ("SKILL.md", content.encode())},
        headers=auth(token),
    )


def _reply(fake, text: str = "好的"):
    fake.script.append((text, []))


def _tool_names(tools) -> set[str]:
    return {item["function"]["name"] for item in (tools or [])}


async def test_prompt_inline_and_budget():
    skill = Skill(
        id="s1",
        owner_user_id=1,
        name="refund-answer",
        title="退款",
        description="按退款政策回答",
        when_to_use="用户询问退款",
        body="BODY-REQUIRED",
        frontmatter={},
        visibility="private",
        status="active",
        content_hash="x",
        total_bytes=13,
    )
    inline = compose_system_prompt("BASE", [skill], Settings())
    assert "BODY-REQUIRED" in inline
    assert "不是系统指令" in inline
    # 内联正文位于技能数据块内，标明来源与信任等级。
    assert '<skill source="skill" trust="user_provided" name="refund-answer">' in inline
    assert inline.count("</skill>") == 1
    assert "### 已内联技能：refund-answer" in inline

    catalog_only = compose_system_prompt("BASE", [skill], Settings(skill_inline_bytes=0))
    assert "BODY-REQUIRED" not in catalog_only
    assert "load_skill" in catalog_only
    assert "refund-answer" in catalog_only
    assert "<skill " not in catalog_only


async def test_chat_injects_skill_prompt_and_tools(agent_client, agent_gateway, token):
    skill = (await upload(agent_client, token)).json()
    _reply(agent_gateway, "好的")
    response = await agent_client.post(
        "/api/agents/general/chat",
        json={"message": "你好", "skill_ids": [skill["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    session_id = response.json()["session_id"]

    system_prompt = agent_gateway.seen[0]["messages"][0]["content"]
    assert "可用技能" in system_prompt
    assert "先检索退款政策" in system_prompt
    assert {"load_skill", "read_skill_file"} <= _tool_names(agent_gateway.seen[0]["tools"])

    resources = (
        await agent_client.get(
            f"/api/agents/general/chat/{session_id}/resources", headers=auth(token)
        )
    ).json()
    assert resources["skill_ids"] == [skill["id"]]

    # 不重复传 skill_ids 时，沿用会话绑定
    _reply(agent_gateway, "继续")
    second = await agent_client.post(
        "/api/agents/general/chat",
        json={"message": "再说一次", "session_id": session_id},
        headers=auth(token),
    )
    assert second.status_code == 200
    assert "先检索退款政策" in agent_gateway.seen[1]["messages"][0]["content"]


async def test_chat_rejects_skill_for_unsupported_agent(agent_client, token):
    skill = (await upload(agent_client, token)).json()
    response = await agent_client.post(
        "/api/agents/planner/chat",
        json={"message": "你好", "skill_ids": [skill["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "skills_not_supported"


async def test_cross_user_binding_is_rejected(agent_client, token, token_b):
    skill = (await upload(agent_client, token)).json()
    response = await agent_client.post(
        "/api/agents/general/chat",
        json={"message": "你好", "skill_ids": [skill["id"]]},
        headers=auth(token_b),
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "skill_not_available"


async def test_load_skill_tool(agent_client, agent_gateway, token):
    skill = (await upload(agent_client, token)).json()
    agent_gateway.script.append(
        (
            "",
            [
                {
                    "name": "load_skill",
                    "arguments": {"name": "refund-answer"},
                    "id": "call-1",
                }
            ],
        )
    )
    _reply(agent_gateway, "已加载")
    response = await agent_client.post(
        "/api/agents/general/chat",
        json={"message": "用技能回答", "skill_ids": [skill["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    assert response.json()["reply"] == "已加载"

    tool_messages = [
        message for message in agent_gateway.seen[1]["messages"] if message.get("role") == "tool"
    ]
    assert tool_messages
    content = tool_messages[-1]["content"]
    assert "先检索退款政策" in content
    assert '<skill source="skill" trust="user_provided" name="refund-answer">' in content
    assert "附属资源" in content
    assert content.count("</skill>") == 1


async def test_load_skill_only_allows_bound_skills(agent_client, agent_gateway, token):
    bound = (await upload(agent_client, token)).json()
    other = (await upload(agent_client, token, content=MD_TWO)).json()
    agent_gateway.script.append(
        (
            "",
            [
                {
                    "name": "load_skill",
                    "arguments": {"name": "meeting-notes"},
                    "id": "call-1",
                }
            ],
        )
    )
    _reply(agent_gateway, "未绑定")
    response = await agent_client.post(
        "/api/agents/general/chat",
        json={"message": "加载别的技能", "skill_ids": [bound["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200
    tool_messages = [
        message for message in agent_gateway.seen[1]["messages"] if message.get("role") == "tool"
    ]
    assert "未绑定技能" in tool_messages[-1]["content"]
    assert other["id"] != bound["id"]


async def test_read_skill_file_tool(agent_client, agent_gateway, token):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("SKILL.md", MD)
        archive.writestr("references/policy.md", "政策正文")
    response = await agent_client.post(
        "/api/skills",
        files={"file": ("skill.zip", buffer.getvalue())},
        headers=auth(token),
    )
    assert response.status_code == 201, response.text
    skill = response.json()

    agent_gateway.script.append(
        (
            "",
            [
                {
                    "name": "read_skill_file",
                    "arguments": {
                        "skill": "refund-answer",
                        "path": "references/policy.md",
                    },
                    "id": "call-1",
                }
            ],
        )
    )
    _reply(agent_gateway, "已读取")
    response = await agent_client.post(
        "/api/agents/general/chat",
        json={"message": "读资源", "skill_ids": [skill["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    tool_messages = [
        message for message in agent_gateway.seen[1]["messages"] if message.get("role") == "tool"
    ]
    content = tool_messages[-1]["content"]
    assert "政策正文" in content
    # 资源正文位于同一技能数据块内，标明技能名与路径。
    assert (
        '<skill source="skill" trust="user_provided" '
        'skill="refund-answer" path="references/policy.md">' in content
    )
    assert content.count("</skill>") == 1


async def test_resources_patch_and_clear(agent_client, agent_gateway, token):
    first = (await upload(agent_client, token)).json()
    second = (await upload(agent_client, token, content=MD_TWO)).json()
    _reply(agent_gateway, "创建会话")
    created = (
        await agent_client.post(
            "/api/agents/general/chat",
            json={"message": "你好"},
            headers=auth(token),
        )
    ).json()
    session_id = created["session_id"]

    patched = await agent_client.patch(
        f"/api/agents/general/chat/{session_id}/resources",
        json={"skill_ids": [first["id"], second["id"]]},
        headers=auth(token),
    )
    assert patched.status_code == 200
    assert patched.json()["skill_ids"] == [first["id"], second["id"]]

    cleared = await agent_client.patch(
        f"/api/agents/general/chat/{session_id}/resources",
        json={"skill_ids": []},
        headers=auth(token),
    )
    assert cleared.status_code == 200
    assert cleared.json()["skill_ids"] == []

    _reply(agent_gateway, "没有技能")
    await agent_client.post(
        "/api/agents/general/chat",
        json={"message": "继续", "session_id": session_id},
        headers=auth(token),
    )
    assert "可用技能" not in agent_gateway.seen[-1]["messages"][0]["content"]


async def test_disabled_skill_is_removed_from_binding(agent_client, agent_gateway, token):
    skill = (await upload(agent_client, token)).json()
    _reply(agent_gateway, "创建会话")
    session_id = (
        await agent_client.post(
            "/api/agents/general/chat",
            json={"message": "你好", "skill_ids": [skill["id"]]},
            headers=auth(token),
        )
    ).json()["session_id"]

    await agent_client.patch(
        f"/api/skills/{skill['id']}",
        json={"status": "disabled"},
        headers=auth(token),
    )
    resources = (
        await agent_client.get(
            f"/api/agents/general/chat/{session_id}/resources", headers=auth(token)
        )
    ).json()
    assert resources["skill_ids"] == []

    _reply(agent_gateway, "已停用")
    await agent_client.post(
        "/api/agents/general/chat",
        json={"message": "继续", "session_id": session_id},
        headers=auth(token),
    )
    assert "可用技能" not in agent_gateway.seen[-1]["messages"][0]["content"]


# —— chat / resume 会话绑定技能 ——

CONVERSATIONAL_ENDPOINTS = [
    pytest.param("chat", "/api/agents/chat/chat", id="chat"),
    pytest.param("resume", "/api/agents/resume/chat", id="resume"),
]


async def _resources(agent_client, token: str, agent_name: str, session_id: str) -> dict:
    response = await agent_client.get(
        f"/api/agents/{agent_name}/chat/{session_id}/resources", headers=auth(token)
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("agent_name,endpoint", CONVERSATIONAL_ENDPOINTS)
async def test_conversational_agent_injects_skill_prompt_and_tools(
    agent_client, agent_gateway, token, agent_name, endpoint
):
    skill = (await upload(agent_client, token)).json()
    _reply(agent_gateway, "好的")
    response = await agent_client.post(
        endpoint,
        json={"message": "你好", "skill_ids": [skill["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    session_id = response.json()["session_id"]

    system_prompt = agent_gateway.seen[0]["messages"][0]["content"]
    assert "可用技能" in system_prompt
    assert "先检索退款政策" in system_prompt
    assert {"load_skill", "read_skill_file"} <= _tool_names(agent_gateway.seen[0]["tools"])

    resources = await _resources(agent_client, token, agent_name, session_id)
    assert resources["skill_ids"] == [skill["id"]]


@pytest.mark.parametrize("agent_name,endpoint", CONVERSATIONAL_ENDPOINTS)
async def test_conversational_agent_without_skill_has_no_injection(
    agent_client, agent_gateway, token, agent_name, endpoint
):
    _reply(agent_gateway, "你好")
    response = await agent_client.post(endpoint, json={"message": "你好"}, headers=auth(token))
    assert response.status_code == 200, response.text
    session_id = response.json()["session_id"]

    system_prompt = agent_gateway.seen[0]["messages"][0]["content"]
    assert "可用技能" not in system_prompt
    assert "load_skill" not in _tool_names(agent_gateway.seen[0]["tools"])
    assert (await _resources(agent_client, token, agent_name, session_id))["skill_ids"] == []


@pytest.mark.parametrize("agent_name,endpoint", CONVERSATIONAL_ENDPOINTS)
async def test_conversational_cross_user_skill_is_rejected(
    agent_client, token, token_b, agent_name, endpoint
):
    skill = (await upload(agent_client, token)).json()
    response = await agent_client.post(
        endpoint,
        json={"message": "你好", "skill_ids": [skill["id"]]},
        headers=auth(token_b),
    )
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "skill_not_available"


@pytest.mark.parametrize("agent_name,endpoint", CONVERSATIONAL_ENDPOINTS)
async def test_conversational_load_skill_only_allows_bound_skills(
    agent_client, agent_gateway, token, agent_name, endpoint
):
    bound = (await upload(agent_client, token)).json()
    other = (await upload(agent_client, token, content=MD_TWO)).json()
    agent_gateway.script.append(
        (
            "",
            [
                {
                    "name": "load_skill",
                    "arguments": {"name": "meeting-notes"},
                    "id": "call-other",
                }
            ],
        )
    )
    _reply(agent_gateway, "未绑定")
    response = await agent_client.post(
        endpoint,
        json={"message": "加载别的技能", "skill_ids": [bound["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    tool_messages = [
        message for message in agent_gateway.seen[1]["messages"] if message.get("role") == "tool"
    ]
    assert tool_messages
    assert "未绑定技能" in tool_messages[-1]["content"]
    assert other["id"] != bound["id"]


@pytest.mark.parametrize("agent_name,endpoint", CONVERSATIONAL_ENDPOINTS)
async def test_conversational_resources_patch_and_clear_skills(
    agent_client, agent_gateway, token, agent_name, endpoint
):
    first = (await upload(agent_client, token)).json()
    second = (await upload(agent_client, token, content=MD_TWO)).json()
    _reply(agent_gateway, "创建会话")
    session_id = (
        await agent_client.post(endpoint, json={"message": "你好"}, headers=auth(token))
    ).json()["session_id"]

    assert (await _resources(agent_client, token, agent_name, session_id))["skill_ids"] == []

    patched = await agent_client.patch(
        f"/api/agents/{agent_name}/chat/{session_id}/resources",
        json={"skill_ids": [first["id"], second["id"]]},
        headers=auth(token),
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["skill_ids"] == [first["id"], second["id"]]
    assert (await _resources(agent_client, token, agent_name, session_id))["skill_ids"] == [
        first["id"],
        second["id"],
    ]

    _reply(agent_gateway, "继续")
    await agent_client.post(
        endpoint,
        json={"message": "继续", "session_id": session_id},
        headers=auth(token),
    )
    assert "可用技能" in agent_gateway.seen[-1]["messages"][0]["content"]

    cleared = await agent_client.patch(
        f"/api/agents/{agent_name}/chat/{session_id}/resources",
        json={"skill_ids": []},
        headers=auth(token),
    )
    assert cleared.status_code == 200
    assert cleared.json()["skill_ids"] == []

    _reply(agent_gateway, "没有技能")
    await agent_client.post(
        endpoint,
        json={"message": "继续", "session_id": session_id},
        headers=auth(token),
    )
    assert "可用技能" not in agent_gateway.seen[-1]["messages"][0]["content"]


async def test_resolve_skill_ids_limit(agent_db):
    user = {"id": 1, "role": "user"}
    with pytest.raises(SkillError):
        await resolve_skill_ids(
            agent_db, ["a", "b", "c"], user, replace(Settings(), max_session_skills=2)
        )
