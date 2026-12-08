# Proposal

## Why

聊天页和简历页目前只能通过工作区文件抽屉浏览、上传、下载文件，无法在对话里直接引用某个工作区文件；用户要基于文件提问时只能手动复制内容。主流 AI 对话产品都支持在输入框用 `@` 引用文件，本项目需要补齐这条链路。

## What Changes

- 聊天与简历的统一 run 请求增加 `file_refs`（工作区相对路径数组）；后端只读取当前会话工作区内的普通 UTF-8 文本文件，校验路径、文件数、单文件与总大小，非法引用返回 400 `invalid_file_ref`，不创建运行。
- 引用文件内容作为本轮模型上下文注入（明确标注为数据而非系统指令），持久化的用户消息仍保留原始 `@path` 文本；会话 checkpoint 保留注入后的模型输入，历史接口返回原始消息。
- 聊天页与简历页输入框支持 `@`：弹出工作区文件选择器，可浏览目录、按 `@` 后输入过滤；选中后插入 `@path`，发送时携带 `file_refs`。
- 用户消息与历史消息把 `@path` 渲染为文件引用 chip；无工作区、空目录、读取失败时显示可读状态。
- 补充后端/前端测试、环境变量与文档，并更新 README 效果图。

## Capabilities

### New Capabilities

（无。）

### Modified Capabilities

- `agent-runtime`: 统一 run 请求支持文件引用，校验工作区文件并注入本轮模型上下文。
- `workspace-console`: 聊天与简历输入框支持 `@` 文件选择、发送与消息内引用展示。

## Impact

- 后端：`agent-runtime/agent_runtime/app.py`、`framework/config.py`、新增 `file_refs.py`、`tests/`。
- 前端：新增 `fileMention.js`、`useFileMention.js`、`FileReferencePicker.vue`、`UserMessageText.vue`；修改 `AgentChat.vue`、`ResumeView.vue`、`MessageBubble.vue`、测试。
- 文档：`docs/api-reference.md`、`docs/operations.md`、`docs/agent-framework.md`、`README.md`、`docs/images/app-chat.png`。
- 数据：无 schema 迁移；原始用户消息继续存 `content`，文件内容只进入本轮模型输入与 checkpoint。
