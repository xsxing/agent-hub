"""技能运行时：提示词组装、会话绑定、load_skill/read_skill_file 工具。"""

from __future__ import annotations

import io
import zipfile
from dataclasses import replace

import pytest

from agent_runtime.framework.config import Settings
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
def agent_deepseek():
    seen: list[dict] = []
    script: list[tuple[str, list]] = []

    def fake(messages, tools=None, temperature=0.3, session_override=None):
        seen.append(
            {
                "messages": [dict(message) for message in messages],
                "tools": tools,
            }
        )
        return script.pop(0)

    fake.seen = seen
    fake.script = script
    return fake


@pytest.fixture(autouse=True)
def no_rest_tools(monkeypatch):
    monkeypatch.setattr(
        RestMcpProxySource, "list_specs", lambda self, ctx: []
    )
    monkeypatch.setattr(
        RestMcpProxySource,
        "execute",
        lambda self, spec, args, ctx: Observation(ok=True, text="[]", data=[]),
    )


@pytest.fixture
def admin_token(client):
    register(client, "skillsruntimeadmin")
    return login(client, "skillsruntimeadmin")["access_token"]


@pytest.fixture
def token(client, admin_token):
    register(client, "skillsruntimeuser")
    return login(client, "skillsruntimeuser")["access_token"]


@pytest.fixture
def token_b(client, admin_token, token):
    register(client, "skillsruntimeother")
    return login(client, "skillsruntimeother")["access_token"]


def upload(agent_client, token: str, content: str = MD):
    return agent_client.post(
        "/api/skills",
        data={"file": (io.BytesIO(content.encode()), "SKILL.md")},
        headers=auth(token),
        content_type="multipart/form-data",
    )


def _reply(fake, text: str = "好的"):
    fake.script.append((text, []))


def _tool_names(tools) -> set[str]:
    return {item["function"]["name"] for item in (tools or [])}


def test_prompt_inline_and_budget():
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

    catalog_only = compose_system_prompt(
        "BASE", [skill], Settings(skill_inline_bytes=0)
    )
    assert "BODY-REQUIRED" not in catalog_only
    assert "load_skill" in catalog_only
    assert "refund-answer" in catalog_only


def test_chat_injects_skill_prompt_and_tools(agent_client, agent_deepseek, token):
    skill = upload(agent_client, token).get_json()
    _reply(agent_deepseek, "好的")
    response = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "你好", "skill_ids": [skill["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.data
    session_id = response.get_json()["session_id"]

    system_prompt = agent_deepseek.seen[0]["messages"][0]["content"]
    assert "可用技能" in system_prompt
    assert "先检索退款政策" in system_prompt
    assert {"load_skill", "read_skill_file"} <= _tool_names(
        agent_deepseek.seen[0]["tools"]
    )

    resources = agent_client.get(
        f"/api/agents/general/chat/{session_id}/resources", headers=auth(token)
    ).get_json()
    assert resources["skill_ids"] == [skill["id"]]

    # 不重复传 skill_ids 时，沿用会话绑定
    _reply(agent_deepseek, "继续")
    second = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "再说一次", "session_id": session_id},
        headers=auth(token),
    )
    assert second.status_code == 200
    assert "先检索退款政策" in agent_deepseek.seen[1]["messages"][0]["content"]


def test_chat_rejects_skill_for_unsupported_agent(agent_client, token):
    skill = upload(agent_client, token).get_json()
    response = agent_client.post(
        "/api/agents/planner/chat",
        json={"message": "你好", "skill_ids": [skill["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "skills_not_supported"


def test_cross_user_binding_is_rejected(agent_client, token, token_b):
    skill = upload(agent_client, token).get_json()
    response = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "你好", "skill_ids": [skill["id"]]},
        headers=auth(token_b),
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "skill_not_available"


def test_load_skill_tool(agent_client, agent_deepseek, token):
    skill = upload(agent_client, token).get_json()
    agent_deepseek.script.append(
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
    _reply(agent_deepseek, "已加载")
    response = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "用技能回答", "skill_ids": [skill["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.data
    assert response.get_json()["reply"] == "已加载"

    tool_messages = [
        message
        for message in agent_deepseek.seen[1]["messages"]
        if message.get("role") == "tool"
    ]
    assert tool_messages
    assert "先检索退款政策" in tool_messages[-1]["content"]


def test_load_skill_only_allows_bound_skills(agent_client, agent_deepseek, token):
    bound = upload(agent_client, token).get_json()
    other = upload(agent_client, token, content=MD_TWO).get_json()
    agent_deepseek.script.append(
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
    _reply(agent_deepseek, "未绑定")
    response = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "加载别的技能", "skill_ids": [bound["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200
    tool_messages = [
        message
        for message in agent_deepseek.seen[1]["messages"]
        if message.get("role") == "tool"
    ]
    assert "未绑定技能" in tool_messages[-1]["content"]
    assert other["id"] != bound["id"]


def test_read_skill_file_tool(agent_client, agent_deepseek, token):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("SKILL.md", MD)
        archive.writestr("references/policy.md", "政策正文")
    response = agent_client.post(
        "/api/skills",
        data={"file": (io.BytesIO(buffer.getvalue()), "skill.zip")},
        headers=auth(token),
        content_type="multipart/form-data",
    )
    assert response.status_code == 201, response.data
    skill = response.get_json()

    agent_deepseek.script.append(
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
    _reply(agent_deepseek, "已读取")
    response = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "读资源", "skill_ids": [skill["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.data
    tool_messages = [
        message
        for message in agent_deepseek.seen[1]["messages"]
        if message.get("role") == "tool"
    ]
    assert "政策正文" in tool_messages[-1]["content"]


def test_resources_patch_and_clear(agent_client, agent_deepseek, token):
    first = upload(agent_client, token).get_json()
    second = upload(agent_client, token, content=MD_TWO).get_json()
    _reply(agent_deepseek, "创建会话")
    created = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "你好"},
        headers=auth(token),
    ).get_json()
    session_id = created["session_id"]

    patched = agent_client.patch(
        f"/api/agents/general/chat/{session_id}/resources",
        json={"skill_ids": [first["id"], second["id"]]},
        headers=auth(token),
    )
    assert patched.status_code == 200
    assert patched.get_json()["skill_ids"] == [first["id"], second["id"]]

    cleared = agent_client.patch(
        f"/api/agents/general/chat/{session_id}/resources",
        json={"skill_ids": []},
        headers=auth(token),
    )
    assert cleared.status_code == 200
    assert cleared.get_json()["skill_ids"] == []

    _reply(agent_deepseek, "没有技能")
    agent_client.post(
        "/api/agents/general/chat",
        json={"message": "继续", "session_id": session_id},
        headers=auth(token),
    )
    assert "可用技能" not in agent_deepseek.seen[-1]["messages"][0]["content"]


def test_disabled_skill_is_removed_from_binding(agent_client, agent_deepseek, token):
    skill = upload(agent_client, token).get_json()
    _reply(agent_deepseek, "创建会话")
    session_id = agent_client.post(
        "/api/agents/general/chat",
        json={"message": "你好", "skill_ids": [skill["id"]]},
        headers=auth(token),
    ).get_json()["session_id"]

    agent_client.patch(
        f"/api/skills/{skill['id']}",
        json={"status": "disabled"},
        headers=auth(token),
    )
    resources = agent_client.get(
        f"/api/agents/general/chat/{session_id}/resources", headers=auth(token)
    ).get_json()
    assert resources["skill_ids"] == []

    _reply(agent_deepseek, "已停用")
    agent_client.post(
        "/api/agents/general/chat",
        json={"message": "继续", "session_id": session_id},
        headers=auth(token),
    )
    assert "可用技能" not in agent_deepseek.seen[-1]["messages"][0]["content"]


# —— chat / resume 会话绑定技能 ——

CONVERSATIONAL_ENDPOINTS = [
    pytest.param("chat", "/api/chat", id="chat"),
    pytest.param("resume", "/api/resume/chat", id="resume"),
]


def _resources(agent_client, token: str, agent_name: str, session_id: str) -> dict:
    response = agent_client.get(
        f"/api/agents/{agent_name}/chat/{session_id}/resources", headers=auth(token)
    )
    assert response.status_code == 200, response.data
    return response.get_json()


@pytest.mark.parametrize("agent_name,endpoint", CONVERSATIONAL_ENDPOINTS)
def test_conversational_agent_injects_skill_prompt_and_tools(
    agent_client, agent_deepseek, token, agent_name, endpoint
):
    skill = upload(agent_client, token).get_json()
    _reply(agent_deepseek, "好的")
    response = agent_client.post(
        endpoint,
        json={"message": "你好", "skill_ids": [skill["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.data
    session_id = response.get_json()["session_id"]

    system_prompt = agent_deepseek.seen[0]["messages"][0]["content"]
    assert "可用技能" in system_prompt
    assert "先检索退款政策" in system_prompt
    assert {"load_skill", "read_skill_file"} <= _tool_names(
        agent_deepseek.seen[0]["tools"]
    )

    resources = _resources(agent_client, token, agent_name, session_id)
    assert resources["skill_ids"] == [skill["id"]]


@pytest.mark.parametrize("agent_name,endpoint", CONVERSATIONAL_ENDPOINTS)
def test_conversational_agent_without_skill_has_no_injection(
    agent_client, agent_deepseek, token, agent_name, endpoint
):
    _reply(agent_deepseek, "你好")
    response = agent_client.post(
        endpoint, json={"message": "你好"}, headers=auth(token)
    )
    assert response.status_code == 200, response.data
    session_id = response.get_json()["session_id"]

    system_prompt = agent_deepseek.seen[0]["messages"][0]["content"]
    assert "可用技能" not in system_prompt
    assert "load_skill" not in _tool_names(agent_deepseek.seen[0]["tools"])
    assert _resources(agent_client, token, agent_name, session_id)["skill_ids"] == []


@pytest.mark.parametrize("agent_name,endpoint", CONVERSATIONAL_ENDPOINTS)
def test_conversational_cross_user_skill_is_rejected(
    agent_client, token, token_b, agent_name, endpoint
):
    skill = upload(agent_client, token).get_json()
    response = agent_client.post(
        endpoint,
        json={"message": "你好", "skill_ids": [skill["id"]]},
        headers=auth(token_b),
    )
    assert response.status_code == 400
    assert response.get_json()["error"] == "skill_not_available"


@pytest.mark.parametrize("agent_name,endpoint", CONVERSATIONAL_ENDPOINTS)
def test_conversational_load_skill_only_allows_bound_skills(
    agent_client, agent_deepseek, token, agent_name, endpoint
):
    bound = upload(agent_client, token).get_json()
    other = upload(agent_client, token, content=MD_TWO).get_json()
    agent_deepseek.script.append(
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
    _reply(agent_deepseek, "未绑定")
    response = agent_client.post(
        endpoint,
        json={"message": "加载别的技能", "skill_ids": [bound["id"]]},
        headers=auth(token),
    )
    assert response.status_code == 200, response.data
    tool_messages = [
        message
        for message in agent_deepseek.seen[1]["messages"]
        if message.get("role") == "tool"
    ]
    assert tool_messages
    assert "未绑定技能" in tool_messages[-1]["content"]
    assert other["id"] != bound["id"]


@pytest.mark.parametrize("agent_name,endpoint", CONVERSATIONAL_ENDPOINTS)
def test_conversational_resources_patch_and_clear_skills(
    agent_client, agent_deepseek, token, agent_name, endpoint
):
    first = upload(agent_client, token).get_json()
    second = upload(agent_client, token, content=MD_TWO).get_json()
    _reply(agent_deepseek, "创建会话")
    session_id = agent_client.post(
        endpoint, json={"message": "你好"}, headers=auth(token)
    ).get_json()["session_id"]

    assert _resources(agent_client, token, agent_name, session_id)["skill_ids"] == []

    patched = agent_client.patch(
        f"/api/agents/{agent_name}/chat/{session_id}/resources",
        json={"skill_ids": [first["id"], second["id"]]},
        headers=auth(token),
    )
    assert patched.status_code == 200, patched.data
    assert patched.get_json()["skill_ids"] == [first["id"], second["id"]]
    assert _resources(agent_client, token, agent_name, session_id)["skill_ids"] == [
        first["id"],
        second["id"],
    ]

    _reply(agent_deepseek, "继续")
    agent_client.post(
        endpoint,
        json={"message": "继续", "session_id": session_id},
        headers=auth(token),
    )
    assert "可用技能" in agent_deepseek.seen[-1]["messages"][0]["content"]

    cleared = agent_client.patch(
        f"/api/agents/{agent_name}/chat/{session_id}/resources",
        json={"skill_ids": []},
        headers=auth(token),
    )
    assert cleared.status_code == 200
    assert cleared.get_json()["skill_ids"] == []

    _reply(agent_deepseek, "没有技能")
    agent_client.post(
        endpoint,
        json={"message": "继续", "session_id": session_id},
        headers=auth(token),
    )
    assert "可用技能" not in agent_deepseek.seen[-1]["messages"][0]["content"]


def test_resolve_skill_ids_limit():
    user = {"id": 1, "role": "user"}
    with pytest.raises(SkillError):
        resolve_skill_ids(
            ["a", "b", "c"], user, replace(Settings(), max_session_skills=2)
        )
