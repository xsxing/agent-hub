# Tasks

## 1. 后端引用解析与预览

- [ ] 1.1 扩展 `session_refs.py` 支持按消息 id 选择、截断标记与 Token 估算，并补充单元测试验证顺序、预算裁剪与 `truncated`（`pytest tests/test_agent_session_refs.py`）
- [ ] 1.2 在 `ChatBody` 与聊天发送流程接入 `session_ref_messages`，保持权限/工作区校验并补充失败场景测试（返回 400 `invalid_session_ref` 且不创建运行）
- [ ] 1.3 新增引用预览接口 `POST /api/agents/{agent_name}/chat/session-refs/preview`，与发送共用解析逻辑，并补充接口测试验证预览与发送一致

## 2. 快照持久化与接口

- [ ] 2.1 扩展 `messages.session_refs` 快照写入实际引用消息与截断信息，更新历史接口返回，并补充快照恢复、旧形状兼容与源会话变化测试
- [ ] 2.2 更新相关 API 文档说明请求字段、预览接口与快照结构

## 3. 前端选择与预览

- [ ] 3.1 更新 `FileReferencePicker` / `useFileMention`：选择会话后支持「最近对话 / 自定义选择历史消息」并支持单条、多条与区间选择，补充组件测试
- [ ] 3.2 在发送前增加引用预览面板展示消息、字符数、预计 Token 与截断标记，确认预览与发送使用同一选择数据，补充组件测试
- [ ] 3.3 在历史消息操作菜单增加「引用到新会话」与「引用到已有会话」入口并接入目标会话/新会话预置，补充组件测试

## 4. 验证

- [ ] 4.1 运行相关后端 pytest 与前端 vitest、`npm run build`，确认历史引用恢复与发送流程无回归
