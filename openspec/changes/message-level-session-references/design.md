# Design

## Context

现有 `session_refs.py` 只按 `session_refs: string[]` 读取每个会话最近消息并裁剪；`messages.session_refs` 是仅存 `[{session_id, title}]` 的 JSONB 展示快照。前端通过 `@session:<id>` 标记提取会话 id，选择器选中后直接插入标记。

## Goals / Non-Goals

**Goals:**
- 扩展请求、解析与快照，支持消息级选择与预览，且预览/发送一致。
- 复用既有权限、安全封装、字符预算与不可信内容转义。

**Non-Goals:**
- 不改变会话归属、不合并会话历史。
- 不提供跨工作区或跨用户引用。
- 不为旧快照做数据回填。

## Decisions

- **请求形状**：保留 `session_refs: string[]` 作为引用的会话列表，新增 `session_ref_messages: dict[str, list[int]]` 为自定义选择（键为 session_id，值按消息 id 升序；未提供表示「最近对话」）。选择区间在前端展开为消息 id 或由后端支持 `[start, end]`；为保持请求简单，统一传消息 id 列表。
- **解析函数单一来源**：扩展 `resolve_session_references` 接收可选 `selected_messages`，新增 `preview_session_references` 返回包含 `tokens` 与 `truncated` 的结构；发送与预览调用同一裁剪函数，Token 数用 `context/tokens.py` 的 `estimate_tokens`。
- **显式选择的预算语义**：自定义选择按时间升序保留；超过单会话/总字符预算时从后向前裁剪并设置 `truncated=true`，不因超长拒绝。`max_messages` 仅限制「最近对话」模式。
- **快照结构**：`messages.session_refs` 扩展为 `{session_id, title, messages: [{id, role, content}], chars, truncated}`。读取侧 `normalizeSessionRefs` 同时接受旧形状 `{session_id, title}`；快照体积由既有字符预算约束。
- **预览接口**：新增 `POST /api/agents/{agent_name}/chat/session-refs/preview`，校验会话归属与工作区，复用发送前解析逻辑并返回预览数据，不创建运行、不写消息。
- **快捷入口**：`MessageBubble` 发出 `quote-message` 事件，父页提供「引用到新会话 / 引用到已有会话」；新会话场景复用现有新建会话路径并预置引用选择，已有会话场景沿用选择器选择目标会话。

## Risks / Trade-offs

- 预览与发送逻辑分叉导致不一致 → 两者共用同一解析/裁剪函数并由测试固定同一输入输出。
- 自定义选择消息过多导致上下文超预算 → 调用层展示 `truncated`，仍按字符预算裁剪。
- 快照 JSONB 变大 → 受单会话与总字符预算限制，且只在发送时写入。
- 历史旧快照缺少消息内容 → 读取侧容错，保留 chip，不展示正文内容。
