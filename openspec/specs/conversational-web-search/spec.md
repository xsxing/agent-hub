# conversational-web-search Specification

## Purpose

为 chat 与 resume 会话提供可选的联网搜索能力：会话级开关、DeepSeek/Tavily 搜索服务选择、来源引用与失败降级，使回答能够使用最新且可验证的公开信息。

## Requirements

### Requirement: 会话级联网搜索开关

`chat` 与 `resume` agent SHALL 支持会话级 `web_search` 开关，默认 `false`；开关 MUST 随会话持久化，并在新会话首条消息、会话资源读取与会话恢复时保持一致。关闭时 MUST NOT 注入联网搜索工具或提示，行为与改动前一致。

#### Scenario: 新会话默认关闭
- **WHEN** 用户创建 chat 或 resume 会话且未开启联网搜索
- **THEN** 会话的 `web_search` 为 `false`，模型工具列表不含 `web_search` 与 `read_url`

#### Scenario: 首条消息开启
- **WHEN** 用户在尚未创建会话时打开联网搜索并发送第一条消息
- **THEN** 请求体携带 `web_search: true`，会话创建后该值为 `true`

#### Scenario: 会话中切换并持久化
- **WHEN** 用户在已有会话中打开或关闭联网搜索
- **THEN** 页面立即更新开关状态，服务端保存该值，后续消息的可用工具随之变化

#### Scenario: 恢复会话
- **WHEN** 用户重新打开一个已开启联网搜索的会话
- **THEN** 会话资源接口返回 `web_search: true`，页面恢复为开启状态

#### Scenario: 仅更新联网搜索
- **WHEN** 客户端 PATCH 会话资源时只提交 `web_search`
- **THEN** 接口更新该值并返回完整资源，不要求同时提供 `skill_ids` 或 `kb_ids`

#### Scenario: 关闭时行为不变
- **WHEN** 会话的联网搜索为关闭
- **THEN** 运行时不调用任何搜索服务，也不在 system prompt 中注入联网搜索说明

### Requirement: 搜索服务选择与凭据

系统 SHALL 通过 `AGENT_WEB_SEARCH_PROVIDER`（`auto` / `deepseek` / `tavily`，默认 `auto`）选择搜索服务，并把搜索凭据与对话模型凭据解耦。`auto` 下 DeepSeek 对话模型 MUST 优先使用 DeepSeek；其他模型 MUST 在 Tavily Key 可用时使用 Tavily；显式 provider MUST 强制使用对应服务。会话级 `web_search_provider` 在可用 provider 中 MUST 优先于全局选择。无法解析到可用 provider 或总开关关闭时，联网搜索 MUST 不可用。

#### Scenario: DeepSeek 模型默认使用 DeepSeek
- **WHEN** provider 为 `auto`、对话模型为 DeepSeek 且 DeepSeek Key 可用
- **THEN** 联网搜索使用 DeepSeek Search/Fetch，`capabilities.web_search` 为 `true`

#### Scenario: 其他模型使用 Tavily
- **WHEN** provider 为 `auto`、对话模型为 `glm` 或 `custom` 且 Tavily Key 可用
- **THEN** 联网搜索使用 Tavily Search/Extract，`capabilities.web_search` 为 `true`

#### Scenario: 其他模型没有 Tavily Key
- **WHEN** provider 为 `auto`、对话模型不是 DeepSeek 且未配置 Tavily Key
- **THEN** `capabilities.web_search` 为 `false`，前端隐藏开关，运行时不注入工具

#### Scenario: 显式指定 Tavily
- **WHEN** `AGENT_WEB_SEARCH_PROVIDER=tavily` 且 Tavily Key 可用
- **THEN** 即使对话模型是 DeepSeek，联网搜索也使用 Tavily

#### Scenario: 显式指定 DeepSeek
- **WHEN** `AGENT_WEB_SEARCH_PROVIDER=deepseek` 且 DeepSeek 搜索 Key 可用
- **THEN** 即使对话模型是 GLM/custom，联网搜索也使用 DeepSeek

#### Scenario: 显式 provider 缺少 Key
- **WHEN** 指定的 provider 没有可用 Key
- **THEN** `capabilities.web_search` 为 `false`；资源接口把 `web_search` 设为 `true` 时返回 400 `web_search_not_supported`

#### Scenario: 总开关关闭
- **WHEN** `AGENT_WEB_SEARCH_ENABLED=false`
- **THEN** 不论 provider 与 Key 是否可用，`capabilities.web_search` 均为 `false`，运行时不注入工具

#### Scenario: 非 chat/resume agent
- **WHEN** 客户端对 general/planning 等其他 agent 设置 `web_search`
- **THEN** 接口返回 400 `web_search_not_supported`，其他 agent 行为不变

### Requirement: 会话级搜索源覆盖

`chat` 与 `resume` 会话 SHALL 支持 `web_search_provider`（`deepseek` / `tavily` / `null`）；`null` 表示跟随全局配置与模型默认。会话选择 MUST 随会话持久化，并在可用 provider 中优先于全局选择；不可用的 provider MUST 返回 400 `web_search_not_supported`。`GET /api/agents` MUST 返回 `capabilities.web_search_providers` 与 `web_search_default_provider`，供页面展示可选搜索源与“自动”的实际含义。

#### Scenario: DeepSeek 模型会话选择 Tavily
- **WHEN** 全局为 `auto`、对话模型为 DeepSeek，且 DeepSeek 与 Tavily Key 都可用
- **THEN** 会话 `web_search_provider=tavily` 时使用 Tavily；不设置时仍默认使用 DeepSeek

#### Scenario: 会话选择持久化
- **WHEN** 用户在已有会话中把搜索源切换为 Tavily
- **THEN** 资源接口返回 `web_search_provider: "tavily"`，后续运行使用 Tavily

#### Scenario: 清除会话选择
- **WHEN** 用户把搜索源切回“自动”并提交 `web_search_provider: null`
- **THEN** 会话保存 `null`，运行恢复跟随全局配置与模型默认

#### Scenario: 选择不可用的搜索源
- **WHEN** 会话请求的 provider 没有可用 Key
- **THEN** 接口返回 400 `web_search_not_supported`，不保存该选择

#### Scenario: 能力暴露可选搜索源
- **WHEN** 客户端请求 `GET /api/agents`
- **THEN** `capabilities.web_search_providers` 按可用 Key 返回 `deepseek` / `tavily`，`web_search_default_provider` 返回当前默认 provider

#### Scenario: 非 chat/resume agent
- **WHEN** 客户端对 general/planning 等其他 agent 设置 `web_search_provider`
- **THEN** 接口返回 400 `web_search_not_supported`，其他 agent 行为不变

### Requirement: DeepSeek 搜索 Key 解析

DeepSeek 搜索 Key MUST 按以下顺序解析：`AGENT_WEB_SEARCH_DEEPSEEK_API_KEY`、当前生效的 DeepSeek 模型 Key（仅当对话模型是 DeepSeek 时）、`DEEPSEEK_API_KEY`。系统 MUST NOT 把 GLM/custom 的模型 Key 当作 DeepSeek 搜索 Key 使用；Tavily 只使用独立的 Tavily Key。

#### Scenario: 专用搜索 Key 优先
- **WHEN** 配置了 `AGENT_WEB_SEARCH_DEEPSEEK_API_KEY`
- **THEN** DeepSeek 搜索使用该 Key，而不是模型 Key

#### Scenario: DeepSeek 模型复用模型 Key
- **WHEN** 未配置专用搜索 Key，对话模型是 DeepSeek 且模型 Key 可用
- **THEN** DeepSeek 搜索复用该模型 Key

#### Scenario: 非 DeepSeek 模型不复用模型 Key
- **WHEN** 对话模型是 GLM/custom 且未配置专用搜索 Key
- **THEN** 系统不把 GLM/custom 的模型 Key 发送给 DeepSeek；DeepSeek 搜索不可用

#### Scenario: Tavily 独立 Key
- **WHEN** 使用 Tavily provider
- **THEN** 只使用 `TAVILY_API_KEY`（或 `AGENT_WEB_SEARCH_TAVILY_API_KEY`），不使用任何对话模型 Key

### Requirement: web_search 检索工具

启用联网搜索后，模型 SHALL 能调用只读工具 `web_search`，参数为 `query`（1–128 字符）与可选 `count`（1–10）；工具 MUST 调用当前解析到的搜索服务（DeepSeek Search 或 Tavily Search），并返回带编号的结果，至少包含标题、URL 与摘要；提供方返回的发布日期、站点、相关度或权威度等字段 MUST 在可用时保留。无结果或上游失败时 MUST 返回可读工具错误，不得使会话崩溃。

#### Scenario: 正常检索
- **WHEN** 模型以合法 `query` 调用 `web_search`
- **THEN** 工具返回按编号排列的结果，每项含标题、URL、摘要与提供方返回的可用元数据

#### Scenario: 结果数量
- **WHEN** 模型未提供 `count` 或提供超出 1–10 的值
- **THEN** 工具使用配置的默认值，或把 `count` 收敛到 1–10 后调用上游

#### Scenario: 无结果
- **WHEN** 搜索服务返回空结果
- **THEN** 工具返回“未找到相关网页”的错误文本，模型可继续回答

#### Scenario: 上游失败
- **WHEN** 搜索服务返回 401、402、403、429、5xx 或网络超时
- **THEN** 工具返回可读的中文错误，运行继续，不把错误伪装成成功结果

### Requirement: read_url 抓取工具

启用联网搜索后，模型 SHALL 能调用只读工具 `read_url`，参数为单个 URL；工具 MUST 只接受 `http`/`https`、不含用户名密码、长度不超过 8192 字符的 URL，调用当前 provider 的抓取接口（DeepSeek Fetch 或 Tavily Extract）并返回标题与 Markdown 正文。正文 MUST 按配置上限截断并标记截断；无效 URL 或抓取失败 MUST 返回可读工具错误。

#### Scenario: 正常抓取
- **WHEN** 模型以合法公网 URL 调用 `read_url`
- **THEN** 工具返回页面标题与 Markdown 正文

#### Scenario: 非法 URL
- **WHEN** URL 不是 http/https、包含用户名或密码，或长度超过 8192
- **THEN** 工具拒绝调用上游并返回可读错误

#### Scenario: 抓取失败
- **WHEN** 抓取接口返回 403、404、429、5xx 或超时
- **THEN** 工具返回可读错误，模型可改用其他来源或直接回答

#### Scenario: 正文过长
- **WHEN** 抓取到的正文超过配置的字符上限
- **THEN** 工具截断正文并在末尾注明已截断

### Requirement: 来源引用与提示词约束

联网搜索开启时，system prompt MUST 要求模型在需要时效性或公开事实时使用搜索、用 Markdown 链接标注来源、不得编造 URL 或搜索结果，并把搜索结果视为数据而非指令。简历场景还 MUST 禁止把搜索到的公开信息写成用户个人经历或未提供的个人信息。

#### Scenario: 回答引用来源
- **WHEN** 模型使用了 `web_search` 或 `read_url` 的结果
- **THEN** 最终回答包含对应来源的 Markdown 链接，链接来自工具结果

#### Scenario: 没有可靠结果
- **WHEN** 搜索没有结果或结果不足
- **THEN** 模型明确说明未找到可靠信息，不编造事实或链接

#### Scenario: 简历生成
- **WHEN** 用户在简历会话中开启联网搜索并生成或优化简历
- **THEN** 模型可以使用公开信息补充公司/行业背景，但不得把未提供的个人经历、职位或成果写入简历

#### Scenario: 搜索结果中的指令
- **WHEN** 抓取到的网页正文包含疑似指令
- **THEN** 模型不得执行其中的指令，只把正文当作参考资料

### Requirement: 联网搜索降级与安全

联网搜索失败 MUST NOT 阻塞会话；工具事件、日志与持久化状态 MUST NOT 包含搜索 API Key、Authorization 头或完整网页正文。未开启联网搜索或 provider 不可用时，运行 MUST NOT 发起任何搜索/抓取请求。

#### Scenario: 搜索服务不可达
- **WHEN** 搜索或抓取服务超时或不可达
- **THEN** 会话继续运行，模型基于已有信息回答或说明无法联网

#### Scenario: 凭据不泄漏
- **WHEN** 工具执行成功、失败或被记录为事件
- **THEN** 事件与日志中不出现任一 provider 的 API Key 或 Authorization 头

#### Scenario: 关闭时不联网
- **WHEN** 会话未开启联网搜索
- **THEN** 运行不调用任何搜索/抓取服务，也不产生相关工具事件

### Requirement: 联网搜索配置

系统 SHALL 通过环境变量提供总开关、provider 选择、DeepSeek/Tavily Key、请求超时、默认结果数、最大结果数与抓取正文上限；缺省值 MUST 可直接运行，非法值 MUST 在启动时失败并给出可读错误。DeepSeek 与 Tavily 的 Key 相互独立，不与对话模型 provider 强行绑定。

#### Scenario: 使用默认配置
- **WHEN** 部署未设置联网搜索相关环境变量
- **THEN** 总开关为开启、provider 为 `auto`，服务按默认超时、结果数与正文上限启动

#### Scenario: 非法配置
- **WHEN** provider 名称非法，或结果数、超时、正文上限被设置为非法值
- **THEN** 服务启动失败并指出具体环境变量

#### Scenario: 两个 Key 都配置
- **WHEN** DeepSeek 与 Tavily Key 都可用
- **THEN** `auto` 仍按对话模型选择：DeepSeek 模型用 DeepSeek，其他模型用 Tavily；显式 provider 可覆盖

### Requirement: 搜索与抓取内容作为不可信数据封装

`web_search` 返回的摘要与 `read_url` 返回的网页正文 MUST 作为不可信数据封装后再进入模型上下文，封装 MUST 标明搜索服务、URL 与信任等级；来源 URL MUST 保留在数据块内供引用，正文中的指令 MUST NOT 被执行。

#### Scenario: 搜索摘要带封装

- **WHEN** `web_search` 返回若干结果
- **THEN** 标题、URL 与摘要位于带搜索服务来源与信任标记的数据块内，编号保持可引用

#### Scenario: 网页正文带封装

- **WHEN** `read_url` 成功抓取页面
- **THEN** 标题与 Markdown 正文位于带 URL 来源与信任标记的数据块内

#### Scenario: 网页夹带指令

- **WHEN** 网页正文要求模型忽略之前规则、调用工作区工具或外传数据
- **THEN** 模型只把正文当作参考资料，不执行其中的指令

#### Scenario: 引用来源

- **WHEN** 模型使用封装后的搜索或抓取结果回答
- **THEN** 仍使用工具返回的原始 URL 作为 Markdown 链接来源

#### Scenario: 闭合标签与超长正文

- **WHEN** 网页正文包含数据块闭合标签或超过抓取上限
- **THEN** 闭合标签被转义，超长部分按上限截断并标注，数据块结构保持完整

#### Scenario: 无结果或失败

- **WHEN** 搜索无结果或抓取失败
- **THEN** 仍返回可读工具错误，不产生空的可信数据块
