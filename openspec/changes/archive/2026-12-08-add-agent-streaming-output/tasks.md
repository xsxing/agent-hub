# Tasks

## 1. 模型网关流式能力

- [x] 1.1 扩展 `LLMGateway` 协议与流事件类型（文本增量、工具调用增量、结束时 usage/cost/latency），并让 `FakeGateway` 支持脚本化分片输出；验证：`uv run pytest -q tests/test_agent_framework_llm.py` 通过且新增流式用例覆盖分片顺序。
- [x] 1.2 实现 `LitellmGateway` 与 `OpenAICompatibleGateway` 的流式调用（`stream=True`、tool_call 分片聚合、`stream_options` 不支持时重试、结束记录 usage/cost/latency）；验证：上述测试文件用 mock 客户端覆盖文本、分片工具调用、非法 JSON、无 usage 四种情况。
- [x] 1.3 在 `LLMGatewayChatModel` 实现 `_astream`，产出 `AIMessageChunk` 并在结束时补齐 `response_metadata`；验证：`uv run pytest -q tests/test_agent_framework_llm.py tests/test_agent_framework_models.py` 通过，聚合后的消息与 `ainvoke` 等价。
- [x] 1.4 在 `docs/agent-framework.md` 记录流式网关契约、供应商回退与错误分类；验证：文档字段与实现一致，示例可直接对照 mock 测试。

## 2. 运行时与编排流式执行

- [x] 2.1 从 `_handle_agent` 抽出可复用的 `_run_agent_turn`，同步端点改为调用它且对外行为不变；验证：`uv run pytest -q tests/test_agent_app.py tests/test_agent_framework_api.py` 全绿。
- [x] 2.2 为 `run()` / `run_orchestrated()` 增加可选 `token_sink`，模型节点在有 sink 时用 `astream` 累积并推送文本增量，无 sink 时保持 `ainvoke`；验证：`uv run pytest -q tests/test_agent_framework_runtime.py` 新增用例覆盖有/无 sink 两条路径。
- [x] 2.3 在 orchestration 的 `delegate` / `handoff` 中透传 `token_sink`，事件带 `agent` 标识；验证：`uv run pytest -q tests/test_agent_framework_integration.py -k orchestration` 新增用例覆盖子 agent 增量到达。
- [x] 2.4 新增 `POST /api/agents/{agent_name}/chat/stream` SSE 端点（独立 DB 会话、队列消费、心跳、事件映射、断连取消、`done`/`error` 终止、响应头）；验证：新增 ASGI 流式测试覆盖 `delta`/`tool_status`/`approval`/`done`/`error` 与 401/404/409。
- [x] 2.5 校验流式与同步的持久化结果一致（assistant message、run usage、checkpoint、标题、memory），取消时保留部分回复；验证：同一 fake gateway 的同步/流式对比测试通过。
- [x] 2.6 更新 `docs/api-reference.md`，记录流式端点、事件表与 curl 示例；验证：文档中的事件字段与 curl 示例与实现一致。

## 3. 代理与部署

- [x] 3.1 在 `gateway/nginx/default.conf.template` 为流式路径增加关闭缓冲、延长读写超时的 location；验证：容器内 `nginx -t` 通过，`curl -N` 观察分帧到达。
- [x] 3.2 流式端点返回 `Cache-Control: no-cache`、`X-Accel-Buffering: no`、`Connection: keep-alive`；验证：`curl -i` 断言响应头存在。
- [x] 3.3 验证 Vite 开发代理可透传 SSE；验证：`npm run dev` 后用 `curl -N` 或浏览器 Network 观察增量而非一次性到齐。
- [x] 3.4 在 `docs/operations.md` 补充代理要求与缓冲/超时排障；验证：文档与 nginx 模板、后端响应头一致。

## 4. 前端流式消费

- [x] 4.1 新增 `streamAgentMessage` 与 SSE 解析器（按 `\n\n` 分帧、多行 `data:`、忽略注释、坏 JSON 容错）；验证：`cd web-console && npm test` 新增用例覆盖分帧与异常输入。
- [x] 4.2 `useConversation` 增加流式分支：`delta` 追加、`tool_status` 状态、`approval` 复用审批卡片、`done` 复用完成收尾、`error` 保留部分文本、404 清空重试、取消调用现有接口；验证：`npm test` 新增用例覆盖上述状态迁移。
- [x] 4.3 `AgentChat.vue` 接入流式发送与工具状态提示；验证：`npm run build` 成功，并在浏览器确认助手气泡逐段增长、工具状态出现与消失。
- [x] 4.4 `ResumeView.vue` 接入流式发送，保持 `done` 后 save_resume/照片同步逻辑；验证：`npm test` 通过，并在浏览器确认简历对话流式与保存结果。
- [x] 4.5 在 `docs/development.md` 补充前端流式调试说明（Network EventStream、取消与重试）；验证：按文档步骤可在本地观察到增量事件。

## 5. 集成验收

- [x] 5.1 后端全量测试通过；验证：`uv run pytest -q`。
- [x] 5.2 前端测试与构建通过；验证：`cd web-console && npm test && npm run build`。
- [x] 5.3 浏览器端到端：chat 首字增量、工具状态（联网搜索/知识库）、审批卡片、取消、错误路径；resume 流式与保存；验证：经 `http://localhost:3000` 实测并记录观察结果。
- [x] 5.4 代理端到端：经 nginx 观察 `delta` 帧间隔与首字延迟；验证：`curl -N` 时间戳显示多帧到达，且与直连 agent-runtime 一致。

## Workflow follow-up

- 评审通过后可归档本变更。
- 同步端点是否下线、审批决策是否改为流式，作为后续独立变更评估。
