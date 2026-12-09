# Design

## Context

- 建议动作目前由 `_attach_suggested_actions` 在 `_run_agent_turn` / `_resume_run` 构造 completed payload 时生成，只写进响应，不落库。
- assistant 消息在 payload 之前通过 `append_message` 写入 `messages`；`messages` 表已有 `skills` 快照，但没有建议动作字段。
- 前端 `useConversation` 只在 `applyRunResult` 中把 `done.suggested_actions` 写入内存 ref；刷新/切换/checkpoint 回退会清空。
- 每轮技能标识已经随用户消息持久化，历史恢复后仍在；建议动作需要同样按 assistant 消息持久化。

## Goals / Non-Goals

**Goals:**

- completed assistant 消息持久化建议动作，历史接口返回；刷新/切换/checkpoint 回退后恢复最近一条 assistant 消息的按钮。
- 实时响应、生成规则、形状、技能绑定与权限保持不变。
- 旧消息没有建议动作时不显示按钮，不报错，不额外调用模型。

**Non-Goals:**

- 不改变普通对话 AI 推荐 / 简历规则推荐的生成逻辑。
- 不为每条历史 assistant 消息同时渲染按钮（仍只展示最近一条 assistant 消息的建议）。
- 不回填旧消息；不把建议动作做成跨消息统计。

## Decisions

### D1：建议动作存在 assistant 消息的 JSONB 字段

`messages` 新增可空 `suggested_actions` JSONB，completed assistant 消息保存该轮生成的数组（无建议为 `[]`）；取消/错误/未完成的消息保存 `null`。只存在 assistant 消息，用户消息为 `null`。理由：与 `skills` 快照一致，读写简单；单独建表对当前规模没有必要。

### D2：先算建议动作，再写 assistant 消息

把 `_attach_suggested_actions` 重构为 `_suggested_actions_for(...) -> list[dict] | None`：

- `suggestion_mode == "none"` → `None`（payload 不出现该字段，消息不写）；
- `stop_reason != "completed"` → `[]` 供 payload 使用，但消息写 `null`；
- resume 模式 → 规则 `suggest_actions`；
- 其他 → `generate_topic_suggestions`。

`_run_agent_turn` / `_resume_run` 在 `append_message(..., suggested_actions=...)` 之前调用它；随后 payload 复用同一个列表，避免生成两次。`append_message` 在 completed 时写入列表，否则写 `null`。理由：保证实时响应与持久化完全一致，不增加额外调用。

### D3：历史返回，前端按最近一条 assistant 消息恢复

`Message.as_dict` / `list_messages` / 历史接口返回 `suggested_actions`。前端 `mapHistory` 用 `normalizeActions` 映射每条消息；新增 `restoreSuggestedActionsFromMessages()`：取最后一条消息，若是 assistant 则把其建议动作写入 `suggestedActions`，否则清空。`loadSession`、`restoreCheckpoint` 在历史映射后调用；`applyRunResult` 仍按实时响应设置 ref，同时把建议动作写到 assistant 消息对象上，保持内存结构一致。新发送开始时的清空逻辑不变。

### D4：旧消息与 malformed 形状

旧消息字段为 `null` → 映射为空数组，不显示按钮。历史中的非数组/缺字段元素由 `normalizeActions` 过滤，不报错。历史恢复只读持久化数据，不调用推荐模型。

### D5：迁移与兼容

新增 Alembic 可空 JSONB 列，不回填；回滚只删除该列。实时响应形状不变；旧客户端忽略新字段。`suggested_actions` 仍可为空数组，前端行为与现在一致。

## Risks / Trade-offs

- 建议动作会永久保存在消息行中 → 单条最多 3 项，体积很小。
- 最近一条 assistant 消息可能来自很早的轮次 → 刷新后仍显示该轮建议；这与“最近一次回复”的语义一致，用户新发送后即清除。
- 保存失败与 assistant 消息写入是同一次 DB 操作 → 不新增失败面；生成失败仍降级为空数组。
- 取消/错误的部分回复可能被写入消息，但建议动作为 `null`，不会被恢复。

## Migration Plan

1. 发布 Alembic 迁移（新增可空列）。
2. 发布后端：completed assistant 消息写入建议动作，历史接口返回；旧消息保持 `null`。
3. 发布前端：历史恢复最近 assistant 建议；实时行为不变。
4. 回滚：前端回退后不再读取字段；后端列保留不影响旧逻辑；完全回滚执行 downgrade。

## Open Questions

（无）

## 实施后验证（2026-12-09）

- 后端全量：`uv run pytest -q` → **1152 passed**；迁移 head 单一 `c6d7e8f9a0b1`。
- 前端全量：`cd web-console && npm test` → Node 57 passed + Vitest 135 passed；`npm run build` 无警告。
- 真实栈（本地 docker compose，nginx 8080/3000 + 真实 DeepSeek）：
  - 普通对话发送「你好，简单介绍一下你自己」后出现「使用限制有哪些 / 试试出面试题 / 怎么读工作区文件」；刷新页面后同样恢复。
  - 切换到另一个会话再切回，建议动作按最近一条 assistant 消息恢复；点击建议按钮发送后旧按钮清除，新回复完成后出现新建议。
  - 简历对话发送生成简历的请求后出现「保存这份简历 / 换一种排版风格 / 优化工作经历描述」；刷新后同样恢复。
  - 旧 assistant 消息（本变更前）没有建议动作，不显示按钮；浏览器控制台 0 error / 0 warning。
