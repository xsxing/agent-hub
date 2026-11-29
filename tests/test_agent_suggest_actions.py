"""suggest_actions：规则推导建议动作的矩阵测试。"""

from agent_runtime.suggest_actions import suggest_actions

RESUME = "# 张三\n\n## 工作经历\n\n- 用 Flask 重构订单接口，QPS 提升 3 倍"


def test_resume_body_without_tools_suggests_save_and_polish():
    actions = suggest_actions(RESUME, [])
    names = [a["action"] for a in actions]
    assert names[0] == "save_resume"
    assert "change_layout" in names
    # 有"工作经历"章节 → 润色项选 polish_experience
    assert names[-1] == "polish_experience"
    for a in actions:
        assert a["label"] and a["message"]


def test_resume_without_metrics_suggests_add_metrics():
    body = "# 李四\n\n## 工作经历\n\n- 负责后端开发\n"  # 无量化数字
    names = [a["action"] for a in suggest_actions(body, [])]
    assert "add_metrics" in names and "polish_experience" not in names


def test_long_resume_without_work_section_suggests_one_page():
    body = "# 王五\n\n" + ("内容行 3 项。\n\n" * 120)  # >800 字、无"工作经历"、有量化数字
    names = [a["action"] for a in suggest_actions(body, [])]
    assert "one_page" in names


def test_after_save_suggests_followups_only():
    actions = suggest_actions("已保存成功。", ["save_resume"])
    assert [a["action"] for a in actions] == ["cover_letter", "tailor_company"]


def test_plain_reply_no_actions():
    assert suggest_actions("你好，有什么可以帮你？", []) == []


def test_loop_cap_forces_empty():
    assert suggest_actions("工具调用次数已达上限，未能完成本次请求。", ["list_resumes"]) == []


def test_at_most_three_actions():
    body = "# 标题\n\n" + ("行。\n\n" * 400)  # 有工作经历之外的长正文
    assert len(suggest_actions(body, [])) <= 3


def test_no_duplicate_actions():
    actions = suggest_actions(RESUME, [])
    assert len({a["action"] for a in actions}) == len(actions)
