# Tasks

## 1. 共享滚动逻辑

- [ ] 1.1 在 `web-console/src/composables/useStickyScroll.js` 实现贴底判定、上翻暂停、按钮显隐、回到最新与会话切换重置，并补充 composable 单测验证各状态转换
- [ ] 1.2 为 `useStickyScroll` 补充组件级测试模拟流式长度变化与 scroll 事件，验证自动滚动/暂停/恢复行为

## 2. 页面接入

- [ ] 2.1 在 `AgentChat.vue` 替换滚动 watch，接入容器布局与「↓ 回到最新」按钮，并验证流式聊天场景
- [ ] 2.2 在 `ResumeView.vue` 接入同样的 composable、容器布局与按钮，并验证简历工作台场景
- [ ] 2.3 运行前端 vitest 与 `npm run build`，确认两页行为一致且构建通过
