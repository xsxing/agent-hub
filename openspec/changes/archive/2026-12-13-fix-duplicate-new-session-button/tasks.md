# Tasks

## 1. 去重空状态入口

- [x] 1.1 删除 `WorkspaceSidebar.vue` 的 `.ws-empty` 内「新建会话」按钮，保留顶部 `.ws-actions` 的「+ 新建会话」；验证：无会话时 `.ws-empty` 内不存在 `button`，顶部按钮仍渲染。
- [x] 1.2 调整空状态文案，提示使用上方「+ 新建会话」；验证：空状态文本包含该指引，且不影响 `emptyLabel` 的 agent 说明。
- [x] 1.3 更新 `WorkspaceSidebar.spec.js`：断言顶部新建按钮存在、空状态内无重复按钮；验证：`cd web-console && npm test` 通过。
- [x] 1.4 运行前端构建；验证：`cd web-console && npm run build` 成功。

## 2. 无 session 时清空草稿

- [x] 2.1 普通对话页通过 `AgentChat` 暴露的 `newSession()` 清空输入框、附件与草稿 id；简历页复用同一重置逻辑；`usePasteAttachment.reset()` 丢弃在途上传结果；验证：`AgentView.spec.js`、`ResumeView.spec.js`、`usePasteAttachment.spec.js` 通过。
- [x] 2.2 浏览器验证：URL 无 `session` 时在输入框留草稿并粘贴附件，点击「+ 新建会话」后输入框与附件 chip 均清空，输入框获得焦点。

## Workflow follow-up

- 评审通过后归档本 change。
- 与 `add-paste-attachments` 一起验证普通对话页和简历页的空状态。
