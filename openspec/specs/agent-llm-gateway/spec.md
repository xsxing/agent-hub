# agent-llm-gateway Specification

## Purpose

定义模型网关的行为契约：把现有 DeepSeek / GLM / 自定义供应商统一映射到可替换的 LLM 网关，解析全局与会话级覆盖，正确处理思考等级、工具调用、错误分类与用量指标，保证旧的 502/401 语义不变。

## Requirements

### Requirement: 供应商与模型映射

网关 SHALL 根据全局配置中的 `provider`、`base_url` 与 `model` 构造模型调用：DeepSeek 使用可识别的官方前缀，GLM 与自定义供应商使用 OpenAI 兼容前缀并携带配置的 `base_url`；映射规则 MUST 集中管理，不散落在业务代码中。

#### Scenario: DeepSeek 配置
- **WHEN** 全局配置的 provider 为 deepseek、模型为 deepseek-chat
- **THEN** 网关以 DeepSeek 协议调用该模型，并使用配置的 API Key

#### Scenario: GLM 配置
- **WHEN** 全局配置的 provider 为 glm、base_url 为智谱地址
- **THEN** 网关以 OpenAI 兼容方式携带该 base_url 调用所选模型

#### Scenario: 自定义 OpenAI 兼容供应商
- **WHEN** 全局配置的 provider 为 custom 且提供了 base_url 与模型
- **THEN** 网关以 OpenAI 兼容方式调用该地址，不使用任何预设供应商地址覆盖它

### Requirement: 生效配置按请求解析

每次模型调用前，网关 MUST 解析"全局配置 + 会话级覆盖 + 环境变量回退"的生效配置；会话覆盖只允许 `model` 与 `reasoning_effort`；没有可用 API Key 时 MUST 拒绝调用并给出可操作的错误，而不是静默失败。

#### Scenario: 会话覆盖模型
- **WHEN** 会话设置了不同于全局的 model
- **THEN** 本次调用使用会话的 model，其他会话与全局配置不受影响

#### Scenario: 无可用 Key
- **WHEN** 全局配置未保存 Key 且未设置环境变量回退
- **THEN** 网关返回未配置类错误，应用层返回 502 并提示去管理页配置

#### Scenario: 配置读取失败
- **WHEN** Tool Bridge或Hub Server在读取模型配置时不可达
- **THEN** 网关归类为 network 错误，应用层返回 502，不清除用户令牌

### Requirement: 思考等级遵循供应商能力

网关 MUST 只在供应商支持思考等级且值属于 low/high/max 时下发 `reasoning_effort`；对不支持的供应商（如 GLM）MUST 强制不下发，并清空会话覆盖。

#### Scenario: 支持思考等级
- **WHEN** 供应商支持思考等级且会话覆盖为 high
- **THEN** 请求携带 high 的思考等级

#### Scenario: 不支持思考等级
- **WHEN** 供应商不支持思考等级但会话仍保存了覆盖值
- **THEN** 请求不携带该字段，系统按供应商能力处理，不因该字段报错

### Requirement: 工具调用协议

网关 MUST 以 OpenAI function calling 格式发送工具定义，并解析模型返回的 `tool_calls`；`arguments` MUST 解析为 JSON 对象，解析失败 MUST 归类为 API 错误而不是静默丢弃。

#### Scenario: 正常工具调用
- **WHEN** 模型返回一个带合法 JSON 参数的工具调用
- **THEN** 网关注返回工具名、参数字典与调用 id，供运行时执行

#### Scenario: 非法工具参数
- **WHEN** 模型返回的 `arguments` 不是合法 JSON 对象
- **THEN** 网关抛出 API 类错误，应用层返回 502，不把空参数当成合法调用

### Requirement: 错误分类与 HTTP 映射

网关 MUST 把模型调用失败归类为 auth、network 或 api：认证失败对应 401 语义，连接/超时与其他 API 错误对应 502；错误信息 MUST NOT 包含 API Key 或完整请求头。

#### Scenario: 认证失败
- **WHEN** 供应商返回 401/403 或认证异常
- **THEN** 应用层返回 502 `llm_unavailable`（与现有行为一致），不向客户端泄漏上游细节

#### Scenario: 网络不可达
- **WHEN** 模型服务连接失败或超时
- **THEN** 应用层返回 502，错误日志只记录类别与安全摘要

### Requirement: 用量指标

网关 SHALL 记录每次调用的输入/输出 token、供应商上报的缓存命中/未命中/写入 token、估算成本与耗时；取不到成本时 MUST 至少记录 token 与耗时；指标 MUST 可随运行结束写入持久化，并可按会话聚合查询缓存命中率。

#### Scenario: 正常返回用量

- **WHEN** 供应商响应包含 usage
- **THEN** 运行结束记录 token、缓存 token（供应商提供时）、成本（可获取时）与耗时，`GET /api/agents/<name>/chat/<sid>/usage` 能返回聚合结果

#### Scenario: 供应商返回缓存用量

- **WHEN** 供应商响应 usage 包含缓存命中、未命中或写入 token
- **THEN** 这些字段随运行指标持久化，并参与会话用量聚合

#### Scenario: 供应商不支持缓存

- **WHEN** 供应商没有缓存能力或响应不含缓存字段
- **THEN** 运行正常结束，指标只记录普通 usage，不输出缓存键

#### Scenario: 供应商不返回用量

- **WHEN** 响应没有 usage 字段
- **THEN** 运行仍正常结束，指标中 token 为空或零，但耗时可查

#### Scenario: 缓存成本口径

- **WHEN** 供应商提供缓存 token 且定价信息包含缓存价格
- **THEN** 记录的成本按缓存价格计算；无法获取缓存价格时，记录的成本标注为未计缓存优惠的上限估算

### Requirement: 网关可替换

系统 SHALL 通过 `LLMGateway` 协议隔离模型实现；测试 MUST 能注入假网关，生产默认实现与兜底实现 MUST 满足同一协议，切换实现不改变 agent 运行时与 API 行为。

#### Scenario: 测试注入假网关
- **WHEN** 测试注入一个按脚本返回文本与工具调用的假网关
- **THEN** agent 运行时、端点与事件行为与真实网关一致，不发起外部网络请求

### Requirement: 流式模型调用
网关 SHALL 提供与现有 `chat` 并列的流式调用能力，按供应商映射以流式方式请求模型并逐段产出文本增量；DeepSeek、GLM 与自定义 OpenAI 兼容供应商 MUST 使用各自既有映射规则。非流式调用 MUST 保持现有行为不变；供应商不支持流式时 MAY 在开始输出前回退为非流式并一次性给出全文。

#### Scenario: DeepSeek 流式
- **WHEN** 生效配置为 DeepSeek 且调用方请求流式
- **THEN** 网关以 DeepSeek 协议发起流式请求，并按到达顺序产出文本分片

#### Scenario: OpenAI 兼容流式
- **WHEN** 生效配置为 GLM 或自定义供应商并请求流式
- **THEN** 网关携带既有 `base_url` 以 OpenAI 兼容方式流式调用，供应商映射与非流式一致

#### Scenario: 供应商回退
- **WHEN** 供应商不支持流式或流式握手立即失败且尚未输出任何文本
- **THEN** 网关可以改用非流式调用，最终文本与用量语义保持一致

### Requirement: 流式工具调用与用量聚合

流式响应 MUST 把分片的工具调用聚合为与同步响应相同的 `tool_calls` 结构（id、name、arguments 对象）；`arguments` 分片拼接后不是合法 JSON 对象时 MUST 按 API 错误处理。usage（含供应商上报的缓存命中/未命中/写入 token）、成本与耗时 MUST 在流结束后按可用信息记录；供应商未提供 usage 时 MUST 至少记录耗时。

#### Scenario: 工具调用分片

- **WHEN** 模型在流式中分多片返回一个工具调用
- **THEN** 网关输出一个完整工具调用，`name` 与 `id` 正确，`arguments` 为解析后的对象

#### Scenario: 非法工具参数

- **WHEN** 拼接后的工具参数不是合法 JSON 对象
- **THEN** 网关归类为 API 错误，不把空参数当成合法调用

#### Scenario: 用量记录

- **WHEN** 流式响应结束
- **THEN** 运行记录可查询到 token 与耗时；供应商未返回 usage 时仍记录耗时

#### Scenario: 流式缓存用量记录

- **WHEN** 流式响应的 usage 分片包含缓存字段
- **THEN** 流结束后的运行指标包含与同步调用一致的缓存命中/未命中/写入 token

### Requirement: 流式错误分类
流式过程中出现的错误 MUST 沿用 auth、network、api 分类与既有 HTTP 映射，错误文本 MUST NOT 包含 API Key 或完整请求头。尚未输出任何文本时的错误 MUST 以与同步调用一致的状态码返回；已经开始输出后发生的错误 MUST 通过流内 `error` 事件传递，不得伪装成成功完成。

#### Scenario: 输出前认证失败
- **WHEN** 流式请求在输出任何文本前因 API Key 无效失败
- **THEN** 应用层返回与同步调用一致的 502 `llm_unavailable`，不建立成功完成的流

#### Scenario: 输出中断网
- **WHEN** 已经输出部分文本后上游连接中断
- **THEN** 流以 `error` 事件结束，已输出文本不被回滚，错误日志只记录安全摘要

#### Scenario: 不泄漏凭据
- **WHEN** 流式调用失败并记录日志或返回错误
- **THEN** 日志与错误中不出现模型 API Key 或完整认证请求头

### Requirement: 思考内容解析与流式输出

网关 MUST 从供应商响应与流式分片中提取思考内容，至少兼容 `reasoning_content` 与 `reasoning` 字段，并放入 `LLMResponse.reasoning` / `LLMStreamEvent.reasoning`。思考内容 MUST NOT 混入 `content`；供应商未返回思考内容时 MUST 为空，而不是报错或伪造。

#### Scenario: 非流式思考内容

- **WHEN** 响应 message 包含 `reasoning_content` 或 `reasoning`
- **THEN** `LLMResponse.reasoning` 返回该文本，`content` 只包含最终正文

#### Scenario: 流式思考内容

- **WHEN** 流式分片的 delta 包含思考内容
- **THEN** 网关先产出只带 `reasoning` 的事件，再产出正文 `text` 事件；结束响应包含完整 `reasoning`

#### Scenario: 思考与正文分离

- **WHEN** 同一分片同时包含思考与正文
- **THEN** 二者分别进入 `reasoning` 与 `text`，客户端不会在正文里看到思考内容

#### Scenario: 未返回思考内容

- **WHEN** 响应与分片都没有思考字段
- **THEN** `reasoning` 为空，正文、工具调用与用量解析保持原行为
