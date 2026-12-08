# Tasks

- [x] 1. 后端 `ChatBody` 增加可选 `display_message`，用户消息落库使用展示文本，`message` 保持为模型输入。
- [x] 2. 后端构建模型历史时剥离当前绑定技能开头的 `/skill-name`，展示历史不变。
- [x] 3. 前端 `buildChatBody` 转发 `display_message`；聊天页/简历页提交时保留原始斜杠输入作为展示文本。
- [x] 4. `useConversation` 支持 `displayText` 乐观气泡；`UserMessageText`/`MessageBubble` 把已知 `/skill-name` 渲染为技能调用 chip。
- [x] 5. 补充后端 API 与前端单元测试，运行完整测试与构建。
- [x] 6. 浏览器验证 `/` 选择技能、消息 chip、历史与用量面板，更新 README 截图与文档。
