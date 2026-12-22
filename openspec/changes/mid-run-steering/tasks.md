# Tasks

## 1. Steering 存储与 API

- [ ] 1.1 新增 `agent_stearings` Alembic 迁移与 ORM 模型，补充迁移升级/降级测试
- [ ] 1.2 实现 SteeringStore（提交、条件撤回、条件消费、结束标记未应用、按会话/运行查询）与单元测试覆盖状态机与竞态
- [ ] 1.3 新增提交/撤回/查询 API，校验会话与运行归属、仅允许 running run，并补充接口测试验证不触发 `session_busy`

## 2. 运行时边界生效与事件

- [ ] 2.1 扩展事件模型与 SSE/事件回放支持 `steering_submitted`/`steering_applied`/`steering_withdrawn`/`steering_unapplied`，补充事件序列化测试
- [ ] 2.2 在 `framework/agent.py` 注入 steering hook，在模型调用前与工具/并行批次前消费补充要求、追加带标识消息并清空未启动 `pending_tool_calls`，保留已执行结果，补充单元测试
- [ ] 2.3 在应用层运行结束路径把未消费 pending 标记为 `unapplied` 并写事件，补充测试验证运行先结束场景
- [ ] 2.4 补充集成测试：用可暂停的模拟读文件工具在第二次读取时提交补充要求，验证前两份各读一次、第三份旧文件未读、改读 `final.md`，且事件含生效步骤

## 3. 前端交互

- [ ] 3.1 `useConversation` 保存 `run_id` 并新增 steering API 调用、事件监听与会话加载恢复，补充 composable 单测
- [ ] 3.2 `AgentChat` 执行中保持输入可用、发送按钮切为「补充要求」，展示待生效状态、撤回与未应用转下一条消息，补充组件测试
- [ ] 3.3 时间线渲染「从第 N 步起已加入补充要求」及补充内容，刷新恢复，补充组件测试
- [ ] 3.4 运行相关后端 pytest、前端 vitest 与构建验证
