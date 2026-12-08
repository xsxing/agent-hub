# Tasks

## 1. 已加载技能组件

- [x] 1.1 新增 `LoadedSkills.vue`：渲染技能标题与 `/name`，多个技能可换行，无技能时不渲染；增加组件测试并通过。
- [x] 1.2 在 `AgentChat.vue` 与 `ResumeView.vue` 用 `selectedSkills` 计算属性接入，选择变化与会话资源恢复时更新；运行前端测试与 `npm run build` 通过。

## 2. 验证与文档

- [x] 2.1 用已绑定「后端面试官」的会话验证页面显示「已加载技能：后端面试官 `/backend-interviewer`」，并确认无技能会话不显示。
- [x] 2.2 更新 README 效果图与说明，重新截取包含技能标识、联网搜索、思考过程与用量面板的 1440×900 图片。
