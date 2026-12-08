# Tasks

## 1. 网关思考内容解析与流式输出

- [x] 1.1 在 `framework/llm.py` 增加统一的思考字段提取 helper，`LLMResponse` / `LLMStreamEvent` 增加 `reasoning`；测试 dict/对象、`reasoning_content` / `reasoning`、缺失字段与正文分离。
- [x] 1.2 同步 `chat` 与流式 `stream_chat` 接入思考内容；流式先产出 `reasoning` 事件，结束响应带完整内容；扩展 FakeGateway 并测试。
- [x] 1.3 `framework/llm_adapter.py` 增加 `reasoning_sink`，结束 chunk 的 `additional_kwargs` 带完整思考；测试增量回调与 `AIMessage` 元数据。

## 2. 运行时思考过程事件与结果

- [x] 2.1 `framework/agent.py` 状态累计 `reasoning`，`AgentResult` 与 `assistant_message` 事件增加该字段；增加同步/流式/多轮工具调用测试。
- [x] 2.2 `framework/orchestration.py` 合并父/子思考内容；增加 delegate/handoff 测试。
- [x] 2.3 `run()` / `resume()` 支持 `reasoning_sink` 并传入模型适配器；测试流式增量回调。

## 3. 持久化与 API

- [x] 3.1 `Message` 增加可空 `reasoning`，`append_message` / `as_dict` 支持，新增 Alembic 迁移；测试写入、读取与旧消息默认空。
- [x] 3.2 `app.py` 成功路径保存思考，同步响应与 `done` 返回 `reasoning`，SSE 增加 `reasoning` 事件；持久化前过滤凭据；增加 API/SSE 测试。

## 4. 前端思考过程展示

- [x] 4.1 `MessageBubble`（或新增 `ThinkingBlock`）渲染可折叠思考块，流式展开、正文开始后收起、可手动展开；增加组件测试。
- [x] 4.2 `useConversation` 的 `mapHistory` / `applyRunResult` / `consumeStream` 支持 `reasoning`；增加历史与流式事件测试。
- [x] 4.3 `AgentChat.vue` 与 `ResumeView.vue` 传递 `reasoning` / `streaming`；运行前端测试与 `npm run build` 通过。

## 5. 推理模型可选性

- [x] 5.1 在 `hub-server` 的 DeepSeek 预设加入 `deepseek-reasoner`，并在实时模型拉取与已保存模型选项两处补齐内置已知模型；增加测试并通过。

## 6. 集成与验证

- [x] 6.1 增加同步、流式、历史恢复端到端测试，断言 `reasoning` 一致且不混入正文。
- [x] 6.2 更新 `docs/api-reference.md`、`docs/agent-framework.md`、`web-console/README.md`；说明需选择会返回思考内容的模型。
- [x] 6.3 运行后端相关全量测试、前端测试与构建；用 `deepseek-reasoner` 在浏览器验证聊天/简历页的流式思考块与刷新后恢复。
