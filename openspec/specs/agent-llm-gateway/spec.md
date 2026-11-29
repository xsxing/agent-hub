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

网关 SHOULD 记录每次调用的输入/输出 token、估算成本与耗时；取不到成本时 MUST 至少记录 token 与耗时；指标 MUST 可随运行结束写入持久化，并可按会话聚合查询。

#### Scenario: 正常返回用量
- **WHEN** 供应商响应包含 usage
- **THEN** 运行结束记录 token、成本（可获取时）与耗时，`GET /api/agents/<name>/chat/<sid>/usage` 能返回聚合结果

#### Scenario: 供应商不返回用量
- **WHEN** 响应没有 usage 字段
- **THEN** 运行仍正常结束，指标中 token 为空或零，但耗时可查

### Requirement: 网关可替换

系统 SHALL 通过 `LLMGateway` 协议隔离模型实现；测试 MUST 能注入假网关，生产默认实现与兜底实现 MUST 满足同一协议，切换实现不改变 agent 运行时与 API 行为。

#### Scenario: 测试注入假网关
- **WHEN** 测试注入一个按脚本返回文本与工具调用的假网关
- **THEN** agent 运行时、端点与事件行为与真实网关一致，不发起外部网络请求
