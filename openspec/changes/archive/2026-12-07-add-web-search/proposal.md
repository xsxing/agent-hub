# Proposal

## Why

对话与简历场景经常需要最新、可验证的公开信息（公司背景、行业动态、职位要求、薪资水平等），仅依赖模型参数知识会过时，也容易编造。搜索能力不应绑定某一家对话模型：DeepSeek 模型默认使用 DeepSeek Search/Fetch，其他模型可以在配置 Tavily 后获得同样的联网能力。

## What Changes

- 新增会话级「联网搜索」开关，默认关闭，状态随会话持久化；对话页与简历页在会话头部显示。
- 把搜索服务与对话模型解耦，新增搜索 provider 抽象，支持：
  - `deepseek`：DeepSeek Search / Fetch，DeepSeek 对话模型的默认方案。
  - `tavily`：Tavily Search / Extract，作为可选方案，供 GLM/custom 等模型使用。
- 新增 `AGENT_WEB_SEARCH_PROVIDER`（`auto` / `deepseek` / `tavily`，默认 `auto`）：
  - `auto` 下，DeepSeek 对话模型优先走 DeepSeek Search/Fetch；其他模型在配置 Tavily Key 时走 Tavily；都没有则不可用。
  - 显式指定 provider 时，强制使用对应服务；缺少该服务 Key 则不可用。
- 搜索 Key 与对话模型 Key 解耦：
  - DeepSeek 搜索 Key 优先取 `AGENT_WEB_SEARCH_DEEPSEEK_API_KEY`，否则复用当前 DeepSeek 模型 Key，再回退 `DEEPSEEK_API_KEY`。
  - Tavily 使用独立的 `TAVILY_API_KEY`（兼容 `AGENT_WEB_SEARCH_TAVILY_API_KEY`）。
- 开关开启后，为会话注入两个只读工具（与 provider 无关）：
  - `web_search`：返回带编号的标题、URL、摘要，以及提供方返回的日期、站点、相关度/权威度等可用字段。
  - `read_url`：抓取指定网页并返回截断后的 Markdown 正文。
- system prompt 增加联网搜索使用规范：模型自行判断是否搜索；引用来源使用 Markdown 链接；不得编造 URL，也不得把搜索到的公开信息当成用户个人经历。
- 搜索或抓取失败以工具错误返回，不阻塞会话；开关关闭或 provider 不可用时行为与改动前完全一致。
- 新增环境变量配置（总开关、provider、DeepSeek/Tavily Key、超时、默认/最大结果数、正文截断长度等）。
- 数据库新增 `sessions.web_search_enabled` 字段（默认 `false`）。

## Capabilities

### New Capabilities

- `conversational-web-search`: 定义对话与简历会话的联网搜索开关、DeepSeek/Tavily 搜索服务选择与凭据、`web_search`/`read_url` 工具契约、来源引用与降级行为。

### Modified Capabilities

<!-- 无：本次为新增能力，不改变现有 spec 级行为。 -->

## Impact

- `agent-runtime`：新增 `web_search` 模块（provider 抽象、DeepSeek 与 Tavily 适配器、工具源、prompt 组装、provider 解析）；`AgentSpec` 增加 `web_search_enabled`；会话新增 `web_search_enabled` 列与 Alembic 迁移；`/api/agents` 的 `capabilities`、`ChatBody` / `ResourcesBody`、会话资源响应增加联网搜索字段；运行装配阶段按 provider 解析结果注入工具。
- `web-console`：新增联网搜索开关组件，接入 `AgentChat.vue` 与 `ResumeView.vue`；GLM/custom 在配置 Tavily 后也显示入口；`api/agent.js` 的请求体与资源读取增加对应字段。
- `deploy`：`.env.example` 与 `docker-compose.yml` 增加 provider、DeepSeek/Tavily Key 与检索参数。
- `docs`：README 功能说明与 `docs/agent-framework.md` 的工具/配置说明。
- 外部依赖：DeepSeek Search / Fetch 与 Tavily Search / Extract（均按成功请求或 credit 计费）；使用现有 `httpx`，不新增 SDK。
- 测试：两个 provider 的客户端与结果映射、provider 自动选择、会话开关与 API、前端组件测试。
