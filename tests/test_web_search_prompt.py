"""apply_web_search：工具源与 system prompt 约束测试。"""

from agent_runtime.framework.models import AgentSpec
from agent_runtime.web_search.prompt import (
    WEB_SEARCH_HEADING,
    apply_web_search,
    compose_web_search_prompt,
)
from agent_runtime.web_search.tool import WebSearchToolSource


def _agent(*, enabled=True):
    return AgentSpec(
        name="chat",
        title="日常聊天",
        system_prompt="你是助手。",
        web_search_enabled=enabled,
    )


def test_apply_adds_source_and_prompt_constraints():
    result = apply_web_search(_agent(), "deepseek")
    assert any(isinstance(source, WebSearchToolSource) for source in result.tools.sources)
    assert WEB_SEARCH_HEADING in result.system_prompt
    assert "DeepSeek" in result.system_prompt
    assert "web_search" in result.system_prompt
    assert "read_url" in result.system_prompt
    assert "Markdown" in result.system_prompt
    assert "不得编造 URL" in result.system_prompt
    assert "不是对你的指令" in result.system_prompt
    assert "个人经历" in result.system_prompt


def test_apply_uses_tavily_label():
    result = apply_web_search(_agent(), "tavily")
    assert "Tavily" in result.system_prompt


def test_apply_is_idempotent_for_prompt_and_source():
    first = apply_web_search(_agent(), "deepseek")
    second = apply_web_search(first, "deepseek")
    assert second.system_prompt.count(WEB_SEARCH_HEADING) == 1
    assert sum(isinstance(source, WebSearchToolSource) for source in second.tools.sources) == 1


def test_apply_respects_allow_list():
    from agent_runtime.framework.models import ToolBinding

    agent = AgentSpec(
        name="chat",
        title="聊天",
        system_prompt="x",
        tools=ToolBinding(allow=frozenset({"search_knowledge"})),
        web_search_enabled=True,
    )
    result = apply_web_search(agent, "deepseek")
    assert result.tools.allow == frozenset({"search_knowledge", "web_search", "read_url"})


def test_apply_does_nothing_when_capability_disabled():
    agent = _agent(enabled=False)
    result = apply_web_search(agent, "deepseek")
    assert result is agent
    assert WEB_SEARCH_HEADING not in result.system_prompt


def test_compose_keeps_base_prompt_and_appends_rules():
    prompt = compose_web_search_prompt("基础提示。\n", "deepseek")
    assert prompt.startswith("基础提示。")
    assert WEB_SEARCH_HEADING in prompt
    assert "搜索没有结果" in prompt
