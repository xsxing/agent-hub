"""简历 agent：人设提示词与 DeepSeek 工具调用循环。

run() 是纯内存循环：system 人设 + 最近 40 条存储历史 + 本次用户消息拼成
messages，反复调 DeepSeek；模型要求调工具就经项目二执行并把结果按 OpenAI
消息格式回填，最多 MAX_LOOPS 轮工具往返；模型不再要求工具时返回它的文本。
工具中间消息只在当前请求的循环内存活，history 只存最终 user/assistant 两条
（落库是 app 层端点的职责）。
"""

import json

from .mcp_tools import (
    call_mcp_tool,
    resume_tool_definitions,
    tool_result_text,
)

MAX_LOOPS = 8  # 工具执行轮数上限（LLM 调用最多 MAX_LOOPS + 1 次）

SYSTEM_PROMPT = (
    "你是专业的中文简历助手，帮用户撰写和润色 Markdown 格式的简历。"
    "给用户展示简历正文时，完整文本必须放在 ```markdown 代码块里输出。"
    "信息不足时主动提出有针对性的问题，不要编造经历；"
    "用户提供现成材料时可以一次性给出初稿。"
    "修改完成后建议用户保存简历，用户明确要求保存时才调用工具"
    "（需要简历标题和正文）。绝不编造个人信息；"
    "用户询问已保存的简历时可以调用工具列出清单。"
)

LOOP_CAP_TEXT = "工具调用次数已达上限，未能完成本次请求，请简化要求后重试。"

TOOL_NAMES = frozenset(
    definition["function"]["name"] for definition in resume_tool_definitions()
)


def _assistant_tool_call_message(content: str, tool_calls: list[dict]) -> dict:
    """DeepSeek 的回复 → OpenAI assistant 消息（tool_calls 的 arguments 是 JSON 字符串）。

    content 与 tool_calls 可能同时非空（当前 DeepSeek 模型观察到），原样保留；
    arguments 统一序列化成 JSON 字符串（OpenAI 协议要求）。
    """
    return {
        "role": "assistant",
        "content": content or "",
        "tool_calls": [
            {
                "id": call["id"],
                "type": "function",
                "function": {
                    "name": call["name"],
                    "arguments": json.dumps(call["arguments"], ensure_ascii=False),
                },
            }
            for call in tool_calls
        ],
    }


def _execute_tool_calls(
    tool_calls: list[dict], token: str, mcp_url: str
) -> list[dict]:
    """逐个执行模型要求的工具调用，按顺序返回对应的 tool 消息。

    业务失败不抛出，错误文本原样回传让 LLM 自行处理；未知工具名或参数
    不是 JSON 对象时不发代理请求，回错误文本让模型自纠。ToolProxyError /
    ToolAuthError 向上抛（项目二不可达时循环已不可能成功，继续空转
    只会让用户白等）。
    """
    tool_messages = []
    for call in tool_calls:
        name = call["name"]
        arguments = call.get("arguments")
        if name not in TOOL_NAMES or not isinstance(arguments, dict):
            tool_messages.append(
                {"role": "tool", "tool_call_id": call["id"],
                 "content": f"未知工具: {name}"})
            continue
        ok, payload = call_mcp_tool(name, arguments, token, mcp_url)
        result_text = tool_result_text(payload) if ok else str(payload)
        tool_messages.append(
            {"role": "tool", "tool_call_id": call["id"], "content": result_text})
    return tool_messages


def run(
    messages: list[dict],
    token: str,
    mcp_url: str,
    deepseek,
    session_override: dict | None = None,
) -> tuple[str, list[str]]:
    """简历 agent 循环：最多 MAX_LOOPS 次工具往返，返回 (assistant 文本, 执行过的工具名)。

    messages 首条应是 system 人设，末条是本次用户消息（构建方式同聊天端点，
    但 system 用本模块的 SYSTEM_PROMPT）。deepseek 是 (messages, tools=…)
    → (content, tool_calls) 的 callable，tool_calls 元素形如
    {"name": str, "arguments": dict, "id": str}，arguments 已是 dict。

    模型要求调工具时，assistant（含 tool_calls）与各 tool 结果消息按 OpenAI
    格式追加进 messages 后继续循环。第 MAX_LOOPS + 1 次调用仍要求工具时
    放弃，返回固定中文提示（含"未能完成"）。executed_tools 收集实际发出
    过代理请求的工具名（未知工具 / 参数错误不计入），供建议动作推导。
    """
    tools = resume_tool_definitions()
    executed: list[str] = []
    for _ in range(MAX_LOOPS):
        content, tool_calls = deepseek(messages, tools=tools, session_override=session_override)
        if not tool_calls:
            return content or "", executed
        messages.append(_assistant_tool_call_message(content, tool_calls))
        executed.extend(
            call["name"]
            for call in tool_calls
            if call["name"] in TOOL_NAMES and isinstance(call.get("arguments"), dict)
        )
        messages.extend(_execute_tool_calls(tool_calls, token, mcp_url))

    # 最后一搏：不再执行工具，模型给纯文本就用它，否则告知已达上限
    content, tool_calls = deepseek(messages, tools=tools, session_override=session_override)
    if not tool_calls:
        return content or "", executed
    return LOOP_CAP_TEXT, executed
