"""建议动作：按规则从简历 agent 的最终回复推导可点击的后续动作。

纯函数、零 LLM 成本：根据回复内容与本次执行过的工具，输出 0–3 个
{"action", "label", "message"}（message 是点击后作为用户消息发送的
完整中文指令）。覆盖场景与文案模板见 change 的 design.md。
"""

import re

# 简历正文的特征：```markdown 代码块，或以 "# " 开头的行
_RESUME_BODY_RE = re.compile(r"```markdown|(?m:^# )")

# 润色择一用的特征
_HAS_WORK_SECTION_RE = re.compile(r"工作经历|工作经验|实习经历")
_HAS_METRICS_RE = re.compile(r"\d+\s*(%|倍|万|k|K|人|个|项|条|天|小时|QPS|qps)")

SAVE_AFTER_TEXT = "很好，请把这份简历保存下来，标题自拟。"

_ACTIONS = {
    "save_resume": {
        "label": "保存这份简历",
        "message": SAVE_AFTER_TEXT,
    },
    "change_layout": {
        "label": "换一种排版风格",
        "message": "请把这份简历换成另一种排版风格（保持内容不变），完整简历仍放在 ```markdown 代码块里。",
    },
    "polish_experience": {
        "label": "优化工作经历描述",
        "message": "请优化这份简历的工作经历描述：多用动词开头、突出职责与结果，完整简历仍放在 ```markdown 代码块里。",
    },
    "add_metrics": {
        "label": "补充量化成果",
        "message": "请帮我把这份简历的工作经历补充量化成果（用合理的示例数字占位并标注“示例”，提醒我替换成真实数据），完整简历仍放在 ```markdown 代码块里。",
    },
    "one_page": {
        "label": "精简到一页",
        "message": "请把这份简历精简到一页篇幅，保留最有价值的信息，完整简历仍放在 ```markdown 代码块里。",
    },
    "cover_letter": {
        "label": "生成求职信",
        "message": "请基于我刚保存的简历，生成一封通用的中文求职信。",
    },
    "tailor_company": {
        "label": "针对某公司定制",
        "message": "我想针对某个具体公司定制简历，请先问我还缺哪些信息（比如目标岗位、公司名称、职位描述）。",
    },
}

# 建议最多 3 个
_MAX_ACTIONS = 3


def _has_resume_body(content: str) -> bool:
    return bool(_RESUME_BODY_RE.search(content or ""))


def suggest_actions(content: str, executed_tools: list[str]) -> list[dict]:
    """按规则推导建议动作。

    content 是 agent 的最终回复文本；executed_tools 是本次循环里实际
    执行过（发出代理请求）的工具名列表。返回 0–3 个动作，每个形如
    {"action", "label", "message"}。
    """
    if "未能完成" in (content or ""):
        return []
    actions: list[dict] = []

    def add(action: str) -> None:
        if len(actions) >= _MAX_ACTIONS:
            return
        template = _ACTIONS.get(action)
        if template and all(a["action"] != action for a in actions):
            actions.append({"action": action, **template})

    executed_save = "save_resume" in (executed_tools or [])
    if executed_save:
        # 保存后跟进：不推荐再保存
        add("cover_letter")
        add("tailor_company")
        return actions

    if _has_resume_body(content):
        add("save_resume")
        add("change_layout")
        if not _HAS_METRICS_RE.search(content):
            # 无任何量化数字 → 优先建议补数据
            add("add_metrics")
        elif _HAS_WORK_SECTION_RE.search(content):
            add("polish_experience")
        elif len(content) > 800:
            add("one_page")
    return actions
