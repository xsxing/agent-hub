# Design

## Context

- `@path` / `file_refs` 链路已存在：输入框插入 `@path`，发送时提取 `file_refs`；后端读取工作区文本文件注入模型上下文；用户消息持久化 `@path` 文本，历史由 `UserMessageText` 渲染。
- 工作区文件 API 支持上传/下载/删除；聊天端点在解析 `file_refs` 前已经确定 `session_id`（新会话会先创建会话行）。
- 现有工作区文件在会话间共享；本次把 `pasted/` 作为例外，按会话 id 隔离。
- 后端单文件引用上限默认 64 KiB，最多 5 个引用。

## Goals / Non-Goals

**Goals:**

- 长文本粘贴自动转为工作区文件附件，对话中只保留附件卡片和用户问题。
- **后端强制按会话隔离**：附件路径位于 `pasted/<session_id>/`，其他会话无法通过 `file_refs`、文件列表、下载或删除访问。
- 从上传时刻起就有 session 归属，没有“上传后到首条消息前”的未绑定窗口。
- 点击附件卡片打开右侧预览抽屉，可查看原文、复制、下载；历史刷新后仍可用。
- 不影响普通 `@` 文件引用、会话引用、技能触发和短文本粘贴。

**Non-Goals:**

- 不处理图片、二进制文件或剪贴板文件对象的粘贴（仅 `text/plain`）。
- 不实现公网分享链接；分享入口仅复制全文 / 下载文件（可选调用 Web Share API）。
- 不改变模型上下文注入规则或 `file_refs` 的 64 KiB/5 个限制。
- 不改变跨用户权限模型；工作区仍按用户隔离。

## Decisions

- **附件路径使用会话 id 作为作用域：`pasted/<session_id>/<file>`。** 会话 id 已经唯一、属于某个用户/工作区，直接作为后端校验依据，不需要新增绑定表或数据库迁移。
- **草稿会话 id，而不是预创建空会话。** `/agents/chat` 与 `/resume` 在没有当前会话时生成一个 UUID 草稿 id，先把附件上传到 `pasted/<draft_session_id>/`；首次发送时请求携带 `draft_session_id`，后端用同一个 id 创建会话。这样上传阶段已有作用域，又不会提前留下空会话。
- **草稿 id 的清理：** 用户粘贴后放弃发送只会留下 `pasted/<draft_id>/` 文件（没有会话行）；清理脚本按保留期删除无对应会话的 `pasted/` 目录。侧栏同时隐藏没有消息的非当前会话，现有历史空会话也不会打扰用户。
- **`file_refs` 前缀校验。** 聊天端点对 `pasted/` 路径要求 `path` 以 `pasted/<当前 session_id>/` 开头；不匹配返回 400 `invalid_file_ref`，不注入内容、不创建运行。绑定无需查表，前缀即作用域。
- **文件 API 会话校验。**
  - `GET /api/workspaces/<id>/files?path=pasted/...&session_id=...`：`pasted/` 路径必须带 `session_id`，只返回 `pasted/<session_id>/` 内容；会话创建前的 UUID 草稿 id 允许访问自己的草稿目录；普通根目录列表不暴露 `pasted/`。
  - `GET /files/content`、`DELETE`：`pasted/` 路径必须带 `session_id` 且前缀匹配，否则 404。
  - `POST /files?path=pasted/<session_id>/...&session_id=...`：必须带 `session_id`，路径前缀必须匹配，且不覆盖已存在文件。
- **会话移动复制附件目录。** 移动会话到其他工作区时，把 `pasted/<session_id>/` 从旧工作区复制到新工作区；路径不变，历史消息无需重写。复制失败则移动失败并回滚，不留下半迁移状态。
- **UI 双重过滤。** `@` 文件选择器不列出 `pasted/`；工作区文件浏览器默认隐藏，并提供独立「粘贴附件」入口（携带当前 `session_id`）。消息中的显式 `@pasted/<session_id>/...` 仍按会话校验后解析。
- **附件卡片与预览抽屉。** `UserMessageText` 对 `pasted/` 前缀渲染附件卡片并 emit `open-file`；卡片显示内容标题（首个 Markdown 标题或首行有效文本，截断，回退“文档”），不显示“粘贴的”或内部路径。`AgentChat` / `ResumeView` 打开共享 `FilePreviewDrawer`，通过带 `session_id` 的文件内容接口读取，用纯文本 `<pre>` 展示；抽屉只显示标题与“本会话附件”，不显示 `pasted/<session_id>/...`；复制用 `navigator.clipboard`，下载复用现有 API。
- **粘贴阈值与命名。** 默认 ≥ 1,000 字符或 20 行，仅 `text/plain`；从内容提取标题（首个 Markdown 标题或首行有效文本），清洗路径/控制字符并截断；Markdown 风格用 `<标题>.md`，其余 `<标题>.txt`；无标题回退“文档”；同名追加 ` (2)`、` (3)`；超过 64 KiB 提示改用上传文件。
- **两页共享 `usePasteAttachment` composable。** 输入框只负责 `@paste`；composable 负责阈值、预创建会话、命名、上传（带 `session_id`）和附件状态。**附件不写入 textarea**：上传成功后维护 `{path,title}` 列表，由 `ComposerAttachments` 在输入框上方渲染 chip；发送时合并进 `file_refs` 并单独构造 `display_message`，输入框只保留用户输入的问题。
- **前端获取/使用会话 id。** `useConversation` 增加 `adoptSession(sessionId)`，让预创建会话立即成为当前会话；侧栏刷新与标题生成沿用现有流程。

## Risks / Trade-offs

- [草稿附件变成孤儿] → 粘贴后放弃发送只留下 `pasted/<draft_id>/` 文件，没有会话行；清理任务按保留期删除无对应会话的目录。
- [历史空会话] → 侧栏隐藏没有消息且非当前的会话；清理任务按保留期删除。
- [会话移动复制失败] → 复制目录失败时移动整体失败并回滚；需要测试覆盖。
- [路径前缀校验] → 所有 `pasted/` 访问都必须带当前 `session_id`；旧客户端或手工调用缺少参数时返回 404，避免误放行。
- [64 KiB 上限] → 超限粘贴给出明确提示并建议上传文件；不静默截断。
- [上传延迟] → 显示上传中状态并暂时禁用发送；失败可重试。
- [历史依赖文件存在] → 文件被删除后卡片仍显示，预览提示“文件不存在”。
- [大文本注入模型上下文] → 沿用现有 `file_refs` 的 token/大小限制；超限由后端返回可读错误。

## Migration Plan

- **无数据库迁移。**
- 部署顺序：先发布后端（新增预创建会话端点、`file_refs` 前缀校验、文件 API `session_id` 校验、移动复制），再发布前端；旧前端不使用 `pasted/` 时行为不变。
- 回滚：恢复后端/前端构建；已生成的 `pasted/<session_id>/` 文件仍留在工作区，可按普通文件清理。
- 运维：增加空会话与孤儿 `pasted/` 目录的清理任务。
