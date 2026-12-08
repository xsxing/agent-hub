# Spec Delta

## ADDED Requirements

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
流式响应 MUST 把分片的工具调用聚合为与同步响应相同的 `tool_calls` 结构（id、name、arguments 对象）；`arguments` 分片拼接后不是合法 JSON 对象时 MUST 按 API 错误处理。usage、成本与耗时 MUST 在流结束后按可用信息记录；供应商未提供 usage 时 MUST 至少记录耗时。

#### Scenario: 工具调用分片
- **WHEN** 模型在流式中分多片返回一个工具调用
- **THEN** 网关输出一个完整工具调用，`name` 与 `id` 正确，`arguments` 为解析后的对象

#### Scenario: 非法工具参数
- **WHEN** 拼接后的工具参数不是合法 JSON 对象
- **THEN** 网关归类为 API 错误，不把空参数当成合法调用

#### Scenario: 用量记录
- **WHEN** 流式响应结束
- **THEN** 运行记录可查询到 token 与耗时；供应商未返回 usage 时仍记录耗时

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
