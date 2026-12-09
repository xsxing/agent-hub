# Proposal

## Why

工作区侧栏目前把所有 agent 的会话混在一起展示：聊天页会看到简历会话，简历页也会看到聊天/通用 agent 的历史，切换 agent 时侧栏没有跟着收窄，列表越来越杂。按当前页面 agent 隔离会话列表，能让每个页面只看到自己的历史，降低查找和误点成本。

## What Changes

- **侧栏按当前 agent 过滤**：`/agents/{name}` 只列出该 agent 的会话，`/resume` 只列出 resume 会话；general/planner/executor/planning 同理。
- **侧栏顶部「当前 agent / 全部」切换**：默认只看当前 agent；切到「全部」时显示当前工作区所有 agent 的会话，用来查找/打开其他 agent 的会话。默认视图不显示冗余 agent 徽标；「全部」视图显示每条会话的 agent 徽标以便区分。
- **会话内容引用另立 change**：把某个聊天会话作为简历对话上下文注入（使用统一的 `@` 选择框，区分文件/会话）不在此 change 内，后续单独设计。
- **保留工作区级完整列表**：删除工作区弹窗中的会话清单、会话移动/改名等操作仍使用该工作区的完整会话列表，不因侧栏过滤而漏掉其他 agent 的会话。
- **不拆分工作区**：工作区继续作为文件、删除与共享边界；chat 与 resume 仍可共用同一工作区的文件，只对侧栏会话做 agent 过滤；不引入按 agent 的默认工作区、迁移或文件隔离。
- **不改变后端/API/数据库**：`GET /api/workspaces/{id}/sessions` 仍返回工作区会话；过滤在前端侧栏完成。直接打开会话 URL、会话归属校验与权限保持不变。
- 更新侧栏组件测试、README 效果图与说明（聊天页侧栏不再出现简历会话）。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `workspace-console`: 会话列表从「列出工作区全部会话并展示 agent 标识」改为「默认只列出当前 agent 的会话，顶部提供『当前 agent / 全部』切换；全部视图显示其他 agent 会话与徽标」；打开历史与新建会话行为不变。

## Impact

- 前端：`web-console/src/components/WorkspaceSidebar.vue`（新增当前 agent 过滤、顶部范围切换、条件徽标）、`web-console/src/views/AgentView.vue`、`web-console/src/views/ResumeView.vue`、侧栏组件测试。
- 文档：`README.md` 与 `docs/images/app-chat.png` 更新为隔离后的侧栏。
- 后端/API/数据库：无改动；`useWorkspacePanels` 的删除工作区会话清单继续使用完整的 `store.sessions`。
