# Proposal

## Why

两项收尾改进：① 最终审查（2026-11-27）指出简历/聊天的 Markdown 消毒用的是 DOMPurify 默认配置——脚本注入（Review Focus #2）已被挡住，但 `<form>/<input>/<img>` 等标签会原样进入 DOM，LLM 输出可在气泡和简历预览里伪造 UI 或留下破图；② 简历工作台交互依赖用户自己想下一步做什么，缺少引导——生成简历后不知该保存、该润色还是该换排版。本次一并解决。

## What Changes

- `web-console/src/markdown.js`：DOMPurify.sanitize 增加 `FORBID_TAGS`（`form/input/button/select/textarea/iframe/object/embed/style/img`），聊天气泡与简历预览共用此入口，一处生效。
- `agent-runtime/agent_runtime/resume_agent.py`：新增纯函数 `suggest_actions(content, executed_tools)`——按规则（关键词/正则 + 预置中文文案模板）从最终回复推导 0–3 个建议动作；覆盖场景：核心三件套（保存简历 / 换排版 / 生成求职信）、润色类（优化工作经历 / 补充量化成果 / 精简到一页）、保存后跟进（生成求职信 / 针对某公司定制 / 提示可复制 Markdown）。
- `POST /api/resume/chat`（及 `POST /api/chat` 不改）响应从 `{session_id, reply}` 变为 `{session_id, reply, suggested_actions}`，末元素为 `[{action: str, label: str, message: str}]`，可能为空数组；**非破坏性**（新增可选字段）。
- `web-console/`：ResumeView 在对话区底部（输入框上方）把 `suggested_actions` 渲染成按钮，点击即把 `message` 作为用户消息发送；新一轮发送后按钮消失。
- 测试：`suggest_actions` 的规则矩阵单测（agent 侧）；`/api/resume/chat` 响应新字段断言（更新现有用例）；前端 `suggest_actions` 渲染与点击发送的手工验收条目（README 手动验收清单追加）。

## Capabilities

### New Capabilities
- `resume-suggested-actions`: 简历 agent 按规则为回复附带可点击的后续动作建议（后端生成 + 前端渲染发送）。

### Modified Capabilities
<!-- 无既有 spec（本仓库尚无 specs/ 目录）；markdown 消毒属实现加固，不新增需求行为，不单列 capability -->
（无——`markdown-sanitization` 的加固作为 `resume-suggested-actions` 同一变更内的实现细节记录在 design.md，不单独建 spec：它不改变任何可观察行为，只收紧现有行为的边界。）
