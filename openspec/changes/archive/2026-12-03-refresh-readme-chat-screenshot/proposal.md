# Proposal

## Why

README 的「界面预览」仍使用 2026-11-29 的截图，而 2026-12-01 的 `merge-chat-and-agents` 已把聊天与助手合并为统一对话页：顶栏只剩「对话 / 简历工作台 / 技能 / 知识库」，设置与用户管理收进右上角头像菜单，对话页新增 agent 选择、工作区侧栏与会话级模型控件。旧图与新界面不一致，会误导首次访问仓库的读者。

## What Changes

- 重新截取统一对话页 `/agents/chat`，替换 `docs/images/app-chat.png`；保持 1440×900 视口，画面包含新顶栏、对话区、技能/知识库绑定与会话模型控件。
- 截图内容继续使用「退款政策」技能 +「产品知识库」的检索问答，保留回答中的 `[1]` 引用，便于读者理解 RAG 效果。
- 更新 README「界面预览」的图片 alt 文本与下方说明，使其与本次实际截图环境一致（不再无条件声称"远端真实运行环境"）。
- 新增知识库页 `/knowledge` 截图 `docs/images/app-knowledge.png`，展示「产品知识库」、已入库的 `refund-policy.md` 与检索/文档状态，并在 README「界面预览」中补充对应说明。
- 不处理 `/settings`、`/users` 的「待补」截图位（本次明确不做）。

## Capabilities

### New Capabilities

（无。本次仅更新文档与截图，不改变系统行为。）

### Modified Capabilities

（无。）

## Impact

- 文档：`README.md`「界面预览」段落。
- 静态资源：`docs/images/app-chat.png`、新增 `docs/images/app-knowledge.png`。
- 运行环境：仅用于截图验收，不改动 `web-console/`、后端服务、API、数据库或依赖。
- 本变更在 `.openspec.yaml` 中设置 `skip_specs: true`（纯文档/静态资源变更）。
