# Proposal

## Why

当前在输入框粘贴长文本（终端日志、Markdown 文档等）会直接把整段内容塞进草稿和消息气泡，既难阅读又挤占对话空间；用户希望像截图中的产品一样，把粘贴内容变成一个文档附件卡片，点击后在右侧面板查看原文，而对话里只保留一句问题。

平台已经有工作区文件 + `@path` / `file_refs` 的完整链路：文件可上传、可下载、内容会作为本轮模型上下文注入，消息里的 `@path` 会在历史中持久化并可重新渲染。本次复用这条链路，并用**会话 id 作为附件目录作用域**做后端强制隔离，彻底避免其他会话看到或引用粘贴附件。

## What Changes

- 在 `/agents/chat` 与 `/resume` 的输入框拦截大段文本粘贴（默认 ≥ 1,000 字符或 ≥ 20 行）：
  - 若当前还没有会话，生成一个 UUID **草稿 session id**，不提前创建空会话；
  - 自动上传为 `pasted/<draft_session_id>/<内容标题>.md`（或 `.txt`）；已有会话使用当前 `session_id`；
  - 上传后在输入框上方显示附件 chip（内容标题 + “文档”），**不把 `@pasted/...` 内部路径写入输入框**；
  - 发送时把附件路径合并进 `file_refs`，新会话携带 `draft_session_id`，并构造含 `@path` 的 `display_message` 写入历史，使消息卡片仍可渲染；
  - 大段文本不再原样插入输入框或消息正文。
- 小于阈值的粘贴保持默认内联行为；超过 64 KiB 或上传失败时显示可读错误，不发送附件。
- 后端 `file_refs` 对 `pasted/` 路径做会话前缀校验：路径 MUST 位于 `pasted/<当前 session_id>/` 下，否则返回 400 `invalid_file_ref`，不注入内容、不创建运行。
- 工作区文件列表、下载、删除接口对 `pasted/` 路径要求 `session_id` 且路径前缀匹配；普通根目录列表不暴露 `pasted/`；上传到 `pasted/` 需要 `session_id`，路径前缀必须匹配，且不覆盖已存在文件。
- 带粘贴附件的会话移动时，后端复制 `pasted/<session_id>/` 到目标工作区，路径不变，消息历史无需重写。
- 用户消息与历史消息中的 `@pasted/<session_id>/...` 渲染为文档附件卡片：卡片显示**内容标题**（首个 Markdown 标题或首行有效文本，截断），不显示“粘贴的”字样或内部路径。
- 预览抽屉通过带 `session_id` 的文件内容接口读取文本，提供复制与下载；抽屉只显示内容标题与“本会话附件”，MUST NOT 展示 `pasted/<session_id>/...` 内部路径或会话 id。
- 文件名使用清洗后的内容标题：Markdown 风格用 `<标题>.md`，其余用 `<标题>.txt`；无可用标题时回退“文档”；同名时追加 ` (2)`、` (3)`。
- `@` 文件选择器不列出 `pasted/`；普通工作区文件浏览默认隐藏，并提供独立的「粘贴附件」入口（携带当前 `session_id`）用于查看/删除。
- 侧栏隐藏没有消息且不是当前会话的空会话；现有空会话由清理任务按保留期删除，孤儿 `pasted/` 草稿目录也一并清理。
- 普通 `@path` 文件 chip、`@session` chip、`/skill` 触发与既有消息渲染保持不变。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `workspace-console`: 新增粘贴附件、附件卡片与预览、命名兼容、可见范围四条 requirement。
- `agent-runtime`: 新增“会话预创建”与“粘贴附件的会话归属”要求；`file_refs` 的 `pasted/` 路径必须匹配当前会话。
- `workspace-management`: 修改“工作区文件在会话间共享”以排除 `pasted/`；新增文件 API 会话校验；扩展会话移动以复制粘贴附件目录。

## Impact

- 后端：`agent-runtime` 新增预创建会话端点；聊天端点校验 `file_refs` 的 `pasted/<session_id>/` 前缀；工作区文件 API 增加 `session_id` 校验；会话移动复制 `pasted/<session_id>/` 目录。**无数据库迁移**。
- 前端：`web-console` 新增 `usePasteAttachment`、`FilePreviewDrawer`；聊天/简历页接入预创建会话、上传、卡片与抽屉；`api/workspaces.js` 上传/下载/列表增加 `session_id` 参数。
- 约束：单个粘贴附件上限 64 KiB（与 `AGENT_FILE_REF_MAX_BYTES` 默认值一致），消息沿用最多 5 个文件引用的后端限制。
- 兼容性：普通 `@` 文件引用、短文本粘贴、既有会话历史与工作区文件共享行为不变；只有 `pasted/` 目录按会话隔离。
- 风险：预创建会话可能产生空会话（用户粘贴后放弃发送），需要空会话清理或复用；会话移动需要在目标工作区复制文件，失败时需回滚。
