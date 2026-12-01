# Spec Delta

## MODIFIED Requirements

### Requirement: 全局模型配置（单份）

系统 MUST 支持一份全局模型配置，持久化在 PostgreSQL（Hub Server 新增 `model_configs` 表，单一行）：`base_url`、`api_key`（加密存储）、`model`、`reasoning_effort`（low/high/max，或空表示模型默认），以及可选的 `context_window`（正整数，表示该模型的上下文 token 上限；由服务端从供应商 `/models` 或内置模型/供应商预设自动解析，界面 MUST NOT 要求用户手填）。API 响应 MUST 永不回传完整 api_key（仅脱敏摘要）。无任何配置时，agent MUST 回退到部署环境变量（`DEEPSEEK_API_KEY`）与默认模型 `deepseek-chat`，行为与现状一致。

#### Scenario: 管理员保存配置

- **WHEN** 管理员提交 base_url / api_key / model / reasoning_effort
- **THEN** 保存成功；api_key 以 Fernet 加密（密钥从 `JWT_SECRET` 派生）落库；读取接口返回 api_key 为脱敏形式（前 4 位 + `***`，未设置时为空），context_window 为服务端自动解析并保存的值（或为空）

#### Scenario: 未配置时回退

- **WHEN** 从未保存过配置（或配置缺 api_key）
- **THEN** agent 用环境变量 `DEEPSEEK_API_KEY` + `deepseek-chat` 调用，与现有行为一致

#### Scenario: 保存后立即生效

- **WHEN** 管理员保存新配置后，任意用户发起聊天
- **THEN** agent 使用新配置（新 base_url / model / effort / context_window）调用，无需重启服务

#### Scenario: 上下文窗口用于压缩预算

- **WHEN** 模型配置包含服务端自动解析的 `context_window`
- **THEN** agent 的上下文压缩按该窗口计算预算；未配置时使用已知模型窗口、供应商预设或保守默认值

### Requirement: 从供应商拉取模型列表

系统 MUST 提供"测试连接 + 拉取模型列表"接口：管理员提交 base_url 与 api_key，服务端以该凭证请求供应商的 OpenAI 兼容 `/models` 端点；成功返回模型 id 列表（含供应商提供的显示名、支持的 reasoning effort 等级与 `context_window`，若提供）；字段缺失时按已知模型/供应商预设兜底，不要求用户手填。凭证无效或不可达返回带中文原因的错误。api_key 未填写时 MUST 拒绝拉取并提示先填 Key。

#### Scenario: 拉取模型列表
- **WHEN** 管理员填好 base_url 与 api_key 并点击"测试连接"
- **THEN** 服务端请求 `{base_url}/models`，返回模型列表（如 `deepseek-flash` / `deepseek-v4-pro`，附 `name`、`effort.supported_levels` 与 `context_window`，字段缺失时容忍）；页面以下拉框呈现模型

#### Scenario: 自动解析上下文窗口
- **WHEN** 供应商 `/models` 返回 `context_window`（或 `context_length` 等扩展字段）
- **THEN** 系统随模型选项保存该值，设置页以只读方式展示，不要求用户手动填写

#### Scenario: Key 错误
- **WHEN** api_key 无效
- **THEN** 返回错误（供应商 401 → 中文提示"密钥无效或无权限"），页面不更新模型列表

#### Scenario: 未填 Key
- **WHEN** api_key 为空时点击拉取
- **THEN** 前端阻止请求并提示"请先填写 API Key"
