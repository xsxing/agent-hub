from agent_runtime.framework.presets.chat import CHAT_AGENT
from agent_runtime.framework.presets.general import GENERAL_AGENT
from agent_runtime.framework.presets.resume import RESUME_AGENT


def test_workspace_image_instruction_in_chat_and_general():
    assert "workspace:/" in CHAT_AGENT.system_prompt
    assert "workspace:/" in GENERAL_AGENT.system_prompt


def test_resume_asset_instruction():
    assert "asset://" in RESUME_AGENT.system_prompt
