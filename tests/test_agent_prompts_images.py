from agent_runtime.framework.presets.chat import CHAT_AGENT
from agent_runtime.framework.presets.general import GENERAL_AGENT
from agent_runtime.framework.presets.resume import RESUME_AGENT


def test_workspace_image_instruction_in_chat_and_general():
    assert "workspace:/" in CHAT_AGENT.system_prompt
    assert "workspace:/" in GENERAL_AGENT.system_prompt


def test_resume_asset_instruction():
    assert "asset://" in RESUME_AGENT.system_prompt


def test_prompts_forbid_external_images_and_invented_assets():
    for prompt in (CHAT_AGENT.system_prompt, GENERAL_AGENT.system_prompt):
        assert "不要输出外部图片 URL" in prompt
        assert "data URI" in prompt
        assert "HTML <img>" in prompt
        assert "不要编造不存在的路径" in prompt
    assert "不要编造 asset id" in RESUME_AGENT.system_prompt
