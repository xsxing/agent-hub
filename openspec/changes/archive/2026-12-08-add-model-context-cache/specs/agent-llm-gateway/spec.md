# Spec Delta

## MODIFIED Requirements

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
