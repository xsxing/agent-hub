# Tasks

## 1. 后端：建议动作生成

- [x] 1.1 `agent-runtime/agent_runtime/resume_agent.py`：`run` 返回值改为 `(content, executed_tools)`（工具循环中收集执行过的工具名，未知工具/参数错误不计入）；新增纯函数 `suggest_actions(content, executed_tools) -> list[dict]`（规则与文案模板见 design.md；含"未能完成"强制空）。先写单测（`tests/test_agent_resume.py` 追加）：简历正文场景、save_resume 后场景、普通问答空数组、循环上限空数组、润色择一逻辑、`run` 新返回值。（实现于 agent-runtime/agent_runtime/suggest_actions.py，测试 tests/test_agent_suggest_actions.py 8 例）
- [x] 1.2 `agent-runtime/agent_runtime/app.py`：`POST /api/resume/chat` 调用 `suggest_actions`，响应加 `suggested_actions`；更新该端点现有测试断言（形状 + 各场景值）。（新增 2 个端点级用例；既有 20 例不回归）

## 2. 前端：消毒加固与按钮渲染

- [x] 2.1 `web-console/src/markdown.js`：`DOMPurify.sanitize(marked.parse(text), { FORBID_TAGS: ["form","input","button","select","textarea","iframe","object","embed","style","img"] })`；在 jsdom 一次性脚本（不提交）验证 `<form>/<img>/style` 均被移除、链接与排版不受影响。（7/7 用例通过，/tmp/claude-1000/forbid-env；npm run build 无警告）
- [x] 2.2 `web-console/src/api/agent.js` 与 `useConversation`：让简历会话透出 `suggested_actions`（`useConversation` 增加可选回调或让 ResumeView 从 send 包装读取响应；形状防御：非数组/缺字段 → `[]`）；ResumeView 输入框上方渲染按钮（label 文案，点击 → `sendUserMessage(message)` 并清空）；手工发送后清空。`npm run build` 无警告。（api/agent.js 无需改——响应透传；useConversation 增加 suggestedActions ref + 形状防御，点击走 sendResumeMessage 即 sendUserMessage 路径）

## 3. 验证与文档

- [x] 3.1 后端聚焦测试 + 全量 `uv run pytest -q` 全绿（当前 137 + 新增）；前端 `npm run build`；真实栈手工验收：生成简历 → 出现"保存/换排版/润色"按钮 → 点击"保存" → 出现"求职信/定制"按钮 → 手工输入后按钮消失；README 手动验收清单追加对应条目。（全量 147 passed；build 无警告；真实栈浏览器验收见下）
- [x] 3.2 README 已知限制补一句：LLM 输出中的图片/表单标签会被前端移除（DOMPurify FORBID_TAGS）。
