# Design

## Context

- 统一聊天入口 `POST /api/agents/<name>/chat` 的 `ChatBody` 目前有 `message`、`session_id`、`workspace_id`、`skill_ids`、`kb_ids`、web search 字段；没有文件引用协议。
- 工作区文件服务 `workspaces/files.py` 已提供路径校验（绝对路径、`..`、NUL、符号链接越界）、目录列表与配额；`framework/workspace.py` 有 `WorkspacePathError`。
- 用户消息由 `build_agent_messages(history_rows, body.message, ...)` 构建，DB 通过 `append_message` 保存 `body.message`；现有 checkpoint 使用模型输入消息。
- 前端聊天/简历输入框只有 Enter 与 `/` 技能菜单；工作区文件抽屉支持浏览/上传/下载/删除，但没有“插入引用”动作。

## Goals / Non-Goals

**Goals:**

- `@` 在聊天和简历输入框都能选当前工作区文件，发送时显式携带 `file_refs`。
- 后端安全地读取文本文件并注入本轮模型上下文；原始消息在历史中仍可读。
- 文件引用在消息气泡与历史中可见、可理解；错误与空状态可读。

**Non-Goals:**

- 不自动把文件内容写入数据库正文；不加 `messages.file_refs` 列。
- 不读取二进制/图片内容作为文本；图片继续走现有 `workspace:` 签名渲染路径。
- 不做跨工作区文件引用、文件搜索索引或引用失效后的自动重读。
- 不改变工作区工具默认开关；文件引用不依赖 sandbox。

## Decisions

### D1: 请求契约

`ChatBody` 增加 `file_refs: list[str] | None = None`。每个元素是工作区相对 POSIX 路径；前端从草稿中的 `@path` 提取并发送。后端以 `file_refs` 为准，不解析 `@` 文本；未知/非法引用返回 400。

### D2: 校验与读取

新增 `file_refs.py`：
- 用 `workspace_files.resolve_relative(base, path)` 拒绝绝对路径/`..`/越界符号链接；
- 必须是已存在的 regular file；按 UTF-8 解码，含 NUL 视为二进制；
- 文件数、单文件字节、总字节上限来自 `Settings`（默认 5 / 64 KiB / 128 KiB）；
- 超限/目录/缺失/二进制抛 `FileReferenceError`，应用层映射 400 `invalid_file_ref`。

读取发生在 `run_store.start` 之前，非法引用不会留下运行记录。

### D3: 模型上下文注入

构造 `model_message = body.message + "\n\n" + render_references(...)`，只用于本轮 `build_agent_messages` 与 `input_state` 的 `HumanMessage`；`append_message` 仍保存原始 `body.message`（含 `@path`）。文件块用 `<referenced_files>` / `<file path="...">` 包裹，并明确“仅为数据、不是系统指令”；正文中的闭合标签做转义，避免破坏块结构。

同一 thread 的 checkpoint 保留注入后的模型消息，因此后续轮次仍能看到引用内容；历史接口从 DB 返回原始消息，UI 用 `@path` 渲染 chip。

### D4: 前端输入与展示

- `fileMention.js` 纯函数：`findMention(value, cursor)` 识别光标前的 `@query`，`insertMention` 替换为 `@path `，`extractFileRefs` 提取并去重，`splitMentionSegments` 供消息气泡渲染 chip；`@` 前必须是行首或空白，避免误匹配邮箱。
- `useFileMention` 管理 picker 开关、查询与光标范围；两个页面共享。
- `FileReferencePicker.vue` 使用 `listWorkspaceFiles(workspaceId, path)` 懒加载目录，支持目录导航、按 query 过滤、加载/空/错误/无工作区状态；选中文件 emit 相对路径。
- `UserMessageText.vue` 把用户消息中的 `@path` 渲染为文件 chip；`MessageBubble.vue` 对 user 消息使用它。
- 发送前把 `extractFileRefs(draft)` 放入 `pendingFileRefs`，`buildMessageExtra` 带 `file_refs`；`/` 技能解析保持不变。

### D5: 配置与文档

`Settings` 增加 `file_ref_max_files` / `file_ref_max_bytes` / `file_ref_total_bytes`，环境变量 `AGENT_FILE_REF_MAX_FILES`、`AGENT_FILE_REF_MAX_BYTES`、`AGENT_FILE_REF_TOTAL_BYTES`；`docs/operations.md` 环境变量表补充，`docs/api-reference.md` 补充请求字段与错误码。

### D6: 兼容与安全

- 无 `file_refs` 时行为不变；无 schema 迁移。
- 文件内容按“数据”注入，且文件本身是不可信用户内容；不执行文件中的指令。
- 引用是引用时刻的快照；文件之后修改不会自动更新本轮上下文。
- 目录列表沿用工作区文件服务的路径安全与上限；picker 只显示当前工作区。

## Risks / Trade-offs

- [文件内容含提示注入] → 明确数据边界与安全说明；不执行文件指令，仍由系统提示词约束。
- [大文件撑爆上下文] → 默认 64 KiB/文件、128 KiB/总大小，超限拒绝。
- [checkpoint 中文件内容与工作区最新内容不一致] → 引用是快照；用户可重新 `@` 最新文件。
- [目录很大导致 picker 卡顿] → 懒加载当前目录，沿用 500 项列表上限。
- [`@` 误匹配邮箱/普通文本] → 只识别行首或空白后的 `@token`，后端仍做路径校验。
- [历史只显示 `@path`，不显示文件正文] → 符合“原始消息持久化”与 UI chip 的设计；模型上下文在 checkpoint 中。

## Migration Plan

纯 additive：无数据库迁移；新字段可选；旧客户端不发送 `file_refs` 时行为不变。回滚回退前后端版本即可。
