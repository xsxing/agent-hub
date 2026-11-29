# Design

## Context

消毒链路集中在 `web-console/src/markdown.js` 的 `renderMarkdown()`（marked → DOMPurify → v-html），聊天气泡与简历预览都走它，改一处即全站生效。简历 agent 的最终回复是纯文本（`resume_agent.run` 返回 str），循环内是否执行过工具的信息当前被丢弃；`POST /api/resume/chat` 的响应形状为 `{session_id, reply}`，前端 `useConversation` 只消费 `reply`。

## Goals / Non-Goals

**Goals:**
- 不可信 Markdown 中可伪造 UI / 产生破图的标签一律不进 DOM。
- 建议动作确定可测：规则生成，零额外 LLM 成本，响应向后兼容。
- 点击建议与手工输入完全同路径（复用 `sendUserMessage`），不引入第二套发送逻辑。

**Non-Goals:**
- 不做 LLM 生成建议（解析可靠性差、多花 token；规则已覆盖选定的三类场景）。
- 不给日常聊天端点（`/api/chat`）加建议（用户未要求）。
- 不做"点击按钮直接执行动作"的后端快捷接口——按钮只是预填消息，权限与确认逻辑沿用现状。

## Decisions

- **FORBID_TAGS 清单**：`form, input, button, select, textarea, iframe, object, embed, style, img`。理由：前七类是 UI 伪造/嵌入面；`img` 移除是审查确认的行为变化（破图标记不再出现），简历正文里图片无实际用途且 LLM 造的 src 多半是死链；`style` 防内联样式覆盖页面外观。链接保留（`javascript:` 已被默认配置剔除），文字排版能力不受影响。
- **建议动作的生成位置**：`agent-runtime/agent_runtime/resume_agent.py` 新增纯函数 `suggest_actions(content, executed_tools) -> list[dict]`，在端点层调用（端点已持有循环里执行过的工具名列表——需让 `run` 返回它或让端点从回复判断；选择**让 `run` 改为返回 `(content, executed_tools)`**，调用方仅端点一处，改动面最小）。规则：
  - 有简历正文（```markdown 代码块或 `# ` 开头正文）且未执行工具 → `save_resume`（"保存这份简历"）、`change_layout`（"换一种排版风格"）+ 至多一个润色项（`polish_experience` / `add_metrics` / `one_page`，按正文特征择一：有"工作经历"→ polish_experience；无数字型量化词 → add_metrics；正文超 800 字 → one_page；都不满足则不加）。
  - 执行过 `save_resume` → `cover_letter`（"生成求职信"）、`tailor_company`（"针对某公司定制"）。
  - 其余 → `[]`。回复含"未能完成" → 强制 `[]`。
  - 每个 action 的 `message` 是预置完整中文指令模板（可含占位，不需要额外参数）。
- **响应契约**：`{session_id, reply, suggested_actions}`。新增可选字段，旧前端忽略之；前端按 spec 的形状防御（非数组/缺字段 → 不渲染）。
- **前端渲染位置**：ResumeView 中栏输入框上方一行按钮（class `suggested-actions`），数据存在 `suggestedActions = ref([])`，仅在"最后一条 assistant 消息"对应时显示；发送（点击或手工）即清空。

## Risks / Trade-offs

- 规则推荐比较套路化——接受（用户已确认规则生成；LLM 生成列为未来可选增强）。
- `run` 返回值变化是内部 API（仅端点调用，测试里直接调 `run` 的用例需同步更新）——影响面小，TDD 顺带覆盖。
- FORBID_TAGS 后 LLM 输出里的图片语法会以纯文本显示——在 SYSTEM_PROMPT 不需要动（它本就不鼓励图片）；README 已知限制补一句。

## 实施后验证（2026-11-27，真实栈 nginx 8080 + 真实 DeepSeek）

- 接口冒烟 11/11；简历流程 10/10（按钮数据在响应里，`suggested_actions` 生效）。
- 浏览器验收 7 项：生成后出现按钮 ✔；点击"保存"后按钮替换为跟进项 ✔；点击等效手工发送 ✔；手工发送后按钮消失 ✔；普通问答无按钮 ✔；保存后左栏联动（模型自拟标题）✔；刷新后历史恢复（含按钮发出的消息）✔。
- 判定修正：左栏标题由模型自拟（脚本预设标题不构成断言）；"新建会话"按钮在左栏（.col-list .btn-new），初版脚本选择器写错。
