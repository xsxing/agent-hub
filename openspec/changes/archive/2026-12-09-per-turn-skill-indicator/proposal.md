# Proposal

## Why

当前「已加载技能」是页面顶部的会话级标识，只反映会话此刻绑定的技能，无法说明每条回答实际用了哪个技能：用户这轮用技能 A、下轮用技能 B 时，顶部只会显示当前绑定集合。另一个前提问题：现有 `/skill-name` 解析只识别消息开头，用户在消息中间或末尾写技能时既不会绑定，也不会渲染 chip，更不会从模型输入中剥离。把技能标识移到每条回答前、按轮保存技能快照，并让斜杠技能支持任意位置，才能准确表达「这一轮用了什么」。

## What Changes

- **移除顶部全局条**：`/agents/chat` 与 `/resume` 不再在页面顶部显示「已加载技能」条；技能选择仍由工具栏的「技能 (N)」面板负责。
- **每轮回答前显示技能**：在每条 assistant 回答的「思考过程/正文」上方显示该轮技能标识，包含技能标题与 `/skill-name`。
- **按轮持久化技能快照**：用户消息保存本轮发送时绑定的技能快照（`id` / `name` / `title`）；消息历史接口返回该快照，刷新后可按轮重建标识。旧消息没有快照时不显示每轮标识。
- **两者结合的显示规则**：若该轮用户消息中任意位置显式调用了 `/skill-name`，回答前只显示这些显式技能；否则显示该轮绑定的全部技能快照；没有技能时不渲染。
- **斜杠技能支持任意位置与多个**：
  - 输入框自动补全支持在消息中间/末尾输入 `/query`；
  - 发送时识别消息中所有匹配可用技能的 `/skill-name`，把所有命中技能加入会话选择，并从模型输入中剥离这些标记；
  - 用户消息气泡中任意位置的技能标记都渲染为 chip；
  - 后端历史消息的模型上下文同样剥离任意位置、命中已绑定技能的标记；未知 `/xxx` 保持普通文本。
- 测试与文档：解析、渲染、持久化、历史恢复与多轮 A/B 场景测试；更新 README 效果图与说明（顶部条消失、回答前出现标识）。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `conversational-skills`: 「已加载技能」标识从会话级顶部条改为每轮回答前；`/skill-name` 从仅消息开头扩展为任意位置、可多个；用户消息技能 chip 支持任意位置。
- `agent-runtime`: 消息历史接口返回每条用户消息的每轮技能快照；模型上下文剥离任意位置命中已绑定技能的 `/skill-name` 标记。

## Impact

- 前端：`web-console/src/skillCommand.js`、`useSkillCommand.js`、`UserMessageText.vue`、`MessageBubble.vue`、`LoadedSkills.vue`（或新的每轮标识组件）、`AgentChat.vue`、`ResumeView.vue`、`useConversation.js`。
- 后端：`agent_runtime/models.py`（`Message` 增加技能快照字段）、`history.py`（写入/读取快照）、`app.py`（用户消息快照、历史接口、技能标记剥离）、Alembic 迁移。
- 数据：`messages` 表新增可空 JSONB 字段；旧消息不回填，按无快照处理。
- 兼容性：旧历史消息仍可正常展示用户消息里的 `/skill` chip；没有快照时不显示每轮技能条。技能绑定、权限与 `load_skill` 行为不变。
