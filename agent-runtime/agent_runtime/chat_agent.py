"""日常聊天 agent 兼容层：保留历史常量与 build_messages 入口。

实现已迁移到 ``framework.agent.build_messages`` 与 ``presets.chat``；
本模块只负责旧 import 路径与既有测试/调用方的兼容。
"""

from .framework.agent import build_messages as _build_messages
from .framework.presets.chat import SYSTEM_PROMPT

MAX_HISTORY = 40  # 送入 LLM 的历史条数上限（不含 system 与本次新消息）


def build_messages(
    history_rows: list[dict], new_message: str, system_prompt: str | None = None
) -> list[dict]:
    """system + 最近 40 条历史 + 新消息；规则见 framework.agent.build_messages。"""
    if system_prompt is None:
        system_prompt = SYSTEM_PROMPT
    return _build_messages(history_rows, new_message, system_prompt, MAX_HISTORY)
