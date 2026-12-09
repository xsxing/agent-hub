# Tasks

## 1. 后端持久化与历史接口

- [x] 1.1 `agent_runtime/models.py` 的 `Message` 增加可空 JSONB `suggested_actions`；新增 Alembic 迁移（可空、不回填、支持 downgrade，接当前 head）；`history.py` 的 `append_message` 接受可选 `suggested_actions`，`list_messages`/`as_dict` 返回；`app.py` 历史接口返回该字段。更新 `tests/test_agent_history.py`：写入/读取建议动作、旧消息为 `null`、列类型断言。验证：`uv run pytest -q tests/test_agent_history.py` 通过。
- [x] 1.2 `app.py` 把 `_attach_suggested_actions` 重构为 `_suggested_actions_for`（返回 `list | None`），在 `_run_agent_turn` 与 `_resume_run` 的 assistant `append_message` 之前调用，并把同一份结果写入 payload；completed 写列表，非 completed 写 `null`；payload 字段在 `suggestion_mode == "none"` 时保持缺失。更新 `tests/test_agent_framework_api.py`：completed 消息持久化建议、实时响应与历史一致、取消/错误不写、resume 规则建议也持久化。验证：`uv run pytest -q tests/test_agent_framework_api.py tests/test_agent_history.py` 通过。

## 2. 前端恢复

- [x] 2.1 `web-console/src/composables/useConversation.js`：`mapHistory` 映射每条消息的 `suggested_actions`（`normalizeActions`）；新增 `restoreSuggestedActionsFromMessages()`，在 `loadSession` 与 `restoreCheckpoint` 的历史映射后调用；`applyRunResult` 同步把建议动作写到 assistant 消息对象；最近一条不是 assistant 时清空。更新 `useConversation.stream.spec.js`：刷新/切换恢复、最近一条 user 不显示、malformed 不显示、新发送清除。验证：`cd web-console && npx vitest run src/composables/useConversation.stream.spec.js` 通过。

## 3. 集成验证

- [x] 3.1 全量后端 `uv run pytest -q`、前端 `cd web-console && npm test && npm run build`；真实栈：发送消息后出现建议按钮，刷新/切换会话后恢复，新发送后清除，简历建议同样恢复，旧消息无按钮。验证：命令全绿并把验收结果补记到 `design.md` 的实施后验证段。

## Workflow follow-up

- 评审通过后归档本 change 并同步主 specs。
