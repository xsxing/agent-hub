# Tasks

## 1. 后端文件引用

- [x] 1.1 新增 `file_refs.py`：工作区相对路径校验、UTF-8 文本读取、数量/单文件/总大小限制、引用块渲染；增加单元测试（有效、越界、目录、缺失、二进制、超限、多文件）并通过。
- [x] 1.2 `ChatBody` 增加 `file_refs`；在 `_run_agent_turn` 的 run 创建前解析并注入 `model_message`，原始 `body.message` 仍落库；错误映射 400 `invalid_file_ref`。增加 API 测试（有效注入、非法路径、二进制、历史原文）并通过。
- [x] 1.3 `Settings` 增加文件引用上限与 `AGENT_FILE_REF_*` 环境变量；更新 `docs/operations.md` 环境变量表。

## 2. 前端 @ 引用

- [x] 2.1 新增 `fileMention.js` 纯函数（find/insert/extract/split）及测试，覆盖行首/中间、邮箱不匹配、去重与 chip 分段。
- [x] 2.2 新增 `useFileMention` 与 `FileReferencePicker.vue`：懒加载工作区目录、过滤、选择回填、加载/空/错误/无工作区状态；增加组件测试。
- [x] 2.3 `AgentChat.vue` 与 `ResumeView.vue` 接入 `@` 输入、发送 `file_refs`、文件选择器；`MessageBubble.vue`/`UserMessageText.vue` 渲染文件 chip。运行前端测试与 `npm run build` 通过。

## 3. 集成与文档

- [x] 3.1 端到端验证：聊天与简历各发一条带 `@file` 的消息，FakeGateway 收到文件块，历史接口返回原始 `@path`，页面显示 chip。
- [x] 3.2 更新 `docs/api-reference.md`、`docs/agent-framework.md`、`README.md` 与效果图，展示 `@` 文件引用同时保留技能、联网搜索、思考过程与用量。
- [x] 3.3 运行后端相关全量测试、前端测试与构建，确认无 `file_refs` 的既有请求行为不变。
