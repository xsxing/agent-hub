"""日常聊天 agent：人设提示词与多轮上下文构建。

build_messages 是纯函数：把存储层的历史行（list_messages 返回的 dict）
拼成 DeepSeek 的 messages —— system 人设 + 最近 MAX_HISTORY 条
user/assistant 历史 + 本次用户消息；tool 消息不进入日常聊天上下文。
"""

MAX_HISTORY = 40  # 送入 LLM 的历史条数上限（不含 system 与本次新消息）

SYSTEM_PROMPT = "你是一个友好的中文日常聊天助手，回答简洁自然、口语化。"


def build_messages(
    history_rows: list[dict], new_message: str, system_prompt: str | None = None
) -> list[dict]:
    """把历史行拼成 LLM 的 messages：system + 最近 40 条历史 + 新消息。

    history_rows 是 list_messages 返回的 dict（键 id, session_id, role,
    content, created_at），只取 user/assistant 角色且已按时间升序。
    system_prompt 缺省用日常聊天人设；简历 agent 传入自己的 SYSTEM_PROMPT
    复用同一套窗口与过滤规则。
    """
    history = [
        {"role": row["role"], "content": row["content"]}
        for row in history_rows
        if row["role"] in ("user", "assistant")
    ]
    if system_prompt is None:
        system_prompt = SYSTEM_PROMPT
    return (
        [{"role": "system", "content": system_prompt}]
        + history[-MAX_HISTORY:]
        + [{"role": "user", "content": new_message}]
    )
