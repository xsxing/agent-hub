# Tasks

## 1. 配置、会话存储与部署

- [x] 1.1 在 `agent-runtime/agent_runtime/framework/config.py` 增加联网搜索配置：总开关、`auto|deepseek|tavily` provider、DeepSeek/Tavily Key 与 base URL、超时、默认/最大结果数、抓取正文上限；非法 provider 或数值边界在启动时报 `ConfigError`。运行 `uv run pytest tests/test_agent_framework_config.py -q`，并补充默认值、provider 枚举、边界与非法值测试。
- [x] 1.2 在 `agent-runtime/agent_runtime/models.py` 的 `ChatSession` 增加 `web_search_enabled`（`Boolean`，`NOT NULL`，`server_default=false`），并在 `as_dict()` 中返回；新增 Alembic 迁移（`down_revision = "f0c79d17deac"`），验证 `uv run alembic -c agent-runtime/agent_runtime/alembic.ini upgrade head` 与 `downgrade -1` 均可执行，现有会话读回为 `false`。
- [x] 1.3 更新 `deploy/.env.example` 与 `deploy/docker-compose.yml` 的 agent-runtime 环境变量，写明 `auto` 默认行为、DeepSeek/Tavily Key 与计费提示；在 `deploy/` 下运行 `docker compose config` 验证配置可解析。

## 2. 搜索 provider 抽象与客户端

- [x] 2.1 新增 `agent-runtime/agent_runtime/web_search/base.py`（`SearchResult`、`FetchResult`、`SearchProvider` 协议、`ProviderError`）与 `deepseek.py`（Search/Fetch 客户端）；新增 `tests/test_web_search_providers.py`，用 mock transport 验证 DeepSeek 请求字段、`count` 映射、结果解析与 401/402/403/429/5xx/超时错误分类。
- [x] 2.2 新增 `agent-runtime/agent_runtime/web_search/tavily.py`（Search/Extract 客户端）；扩展 `tests/test_web_search_providers.py`，验证 `search_depth=basic`、`include_raw_content=false`、`max_results` 映射、`raw_content` 解析、`failed_results` 转错误、标题从 Markdown 标题或 URL 推导。
- [x] 2.3 新增 `agent-runtime/agent_runtime/web_search/resolver.py`，实现总开关、`auto|deepseek|tavily` 选择与 Key 解析（专用 DeepSeek Key → DeepSeek 模型 Key → `DEEPSEEK_API_KEY`；Tavily Key 独立）；新增 `tests/test_web_search_resolver.py`，覆盖 DeepSeek 模型默认 DeepSeek、GLM+Tavily、GLM 无 Tavily、显式覆盖、缺 Key、总开关关闭、GLM 模型 Key 不被当作 DeepSeek Key。
- [x] 2.4 新增 `agent-runtime/agent_runtime/web_search/tool.py` 的 `WebSearchToolSource`，实现 `web_search` / `read_url` 的 schema、provider 结果归一化、编号输出、空结果/上游错误文本、摘要与正文截断、`Observation.meta` 不含摘要全文或网页正文；新增 `tests/test_web_search_tool.py`，两个 provider 各覆盖正常、空结果、非法 URL、带凭据 URL、超长 URL、截断与 Key 不落 meta。
- [x] 2.5 新增 `agent-runtime/agent_runtime/web_search/prompt.py` 的 `apply_web_search`，追加工具源与提示词（服务名称、来源引用、不得编造 URL、搜索结果是数据不是指令、简历不得虚构个人经历）；新增 `tests/test_web_search_prompt.py` 验证工具出现在 `ToolBinding.sources`、提示词包含约束，且未解析到 provider 时不修改 agent。
- [x] 2.6 在 `docs/agent-framework.md` 增加“联网搜索工具”小节，说明 `web_search` / `read_url`、DeepSeek 与 Tavily 的差异、`auto` 选择规则、Key 解析、失败降级与配置项；按文档中的示例配置逐项核对变量名。

## 3. Agent 装配与会话 API

- [x] 3.1 在 `agent-runtime/agent_runtime/framework/models.py` 的 `AgentSpec` 增加 `web_search_enabled: bool = False`，并在 `framework/presets/chat.py`、`framework/presets/resume.py` 设为 `True`；补充模型测试，确认其他 preset 默认 `False`。
- [x] 3.2 更新会话 API：`ChatBody` 增加可选 `web_search`，`ResourcesBody` 增加可选 `web_search`，资源响应与 `_resources_payload` 返回 `web_search`，`_require_resources_agent` 允许仅更新 `web_search`，不支持的 agent 返回 400 `web_search_not_supported`；`GET /api/agents` 的 `capabilities.web_search` 使用 resolver 反映实际可用性；新增 `tests/test_agent_web_search_api.py`，覆盖首条消息开启、切换会话读回、仅 PATCH 开关、默认关闭、DeepSeek 自动、GLM+Tavily、显式 provider、缺 Key、总开关关闭、非 chat/resume 拒绝。
- [x] 3.3 在 `agent-runtime/agent_runtime/app.py` 增加 `_apply_web_search` 并在正常聊天路径与 `_resume_run` 审批恢复路径中、`_gateway_for` 之后调用；通过 `ToolContext.extra["web_search"]` 传入 `ResolvedProvider`；补充集成测试（假 provider 或假 resolver），验证 DeepSeek/Tavily 两条路径、未开启/不可用时不注入、审批恢复后工具集合一致。

## 4. Web Console 交互

- [x] 4.1 新增 `web-console/src/components/WebSearchToggle.vue`（开关、禁用、保存中、提示文案），新增 `WebSearchToggle.spec.js` 验证切换事件、禁用态与提示；运行 `cd web-console && npx vitest run src/components/WebSearchToggle.spec.js`。
- [x] 4.2 更新 `web-console/src/api/agent.js` 的 `buildChatBody`、`sendAgentMessage`、`updateAgentResources` 以支持 `web_search`；在 `AgentChat.vue` 头部接入开关，发送时携带 `web_search`，切换会话读回，已有会话切换时 PATCH 并在失败时回滚；补充或更新前端测试，验证请求体包含布尔值且关闭时不携带无效值。
- [x] 4.3 在 `ResumeView.vue` 挂载时调用 `GET /api/agents` 读取 `resume` 的 `capabilities.web_search`，接入同一开关、首条消息提交、会话读回与 PATCH 持久化；验证简历页在能力不可用（无 DeepSeek/Tavily Key）时完全不渲染入口。
- [x] 4.4 更新 `README.md` 的对话/简历功能说明，写明“DeepSeek 模型默认用 DeepSeek 搜索、GLM/custom 可配置 Tavily、会话级开关默认关闭、按 provider 计费”；按 README 的启动步骤核对新增环境变量说明。

## 5. 集成验证

- [x] 5.1 运行 `uv run pytest -q`，确认全量后端测试通过；若失败，修复后重新运行并记录结果。
- [x] 5.2 运行 `cd web-console && npm test` 与 `npm run build`，确认组件测试与生产构建通过。
- [x] 5.3 在配置了有效 DeepSeek 与 Tavily Key 的环境分别手工验证：DeepSeek 模型默认走 DeepSeek、GLM/custom 走 Tavily、显式 provider 覆盖、开启后模型能搜索并给出 Markdown 来源链接、`read_url` 能抓取正文、关闭后不再出现工具调用；没有有效 Key 时记录为未验证并说明原因。
- [x] 5.4 用全新数据库执行两份 Alembic 升级并启动 compose，确认 agent-runtime 健康、`/api/agents` 返回 chat/resume 的 `capabilities.web_search`，旧会话的 `web_search` 为 `false`。

## Workflow follow-up

- 实现与验证完成后，按项目评审要求归档本变更。
