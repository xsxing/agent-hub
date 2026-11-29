# user-management Specification

## Purpose

定义管理员专属的用户管理能力：列出用户、修改角色、删除用户及其关联会话与简历数据，拒绝非管理员访问，并确保密码哈希等敏感字段不出现在响应中。

## Requirements

### Requirement: 管理员管理用户

Hub Server MUST 提供管理员专属的用户管理 API（角色非 `admin` 的请求一律 403）：列出所有用户（id、用户名、角色、创建时间，不含密码哈希）；修改指定用户的角色（user/admin 二值）；删除指定用户（数据库级联删除其会话、简历等数据）。删除用户与其 refresh token 一并失效。

#### Scenario: 非管理员访问被拒
- **WHEN** 角色为 user 的用户调用任何用户管理接口
- **THEN** 返回 403，响应体含 `{"error": "forbidden"}`

#### Scenario: 修改角色
- **WHEN** 管理员把某用户角色从 user 改为 admin（或反之）
- **THEN** 返回 200 与该用户的新信息；下次该用户登录后 `/api/auth/me` 反映新角色

#### Scenario: 不能对自己操作
- **WHEN** 管理员尝试修改自己的角色或删除自己
- **THEN** 返回 400，响应体含中文原因

#### Scenario: 最后一个管理员受保护
- **WHEN** 系统中只剩一个管理员，管理员尝试把自己降级、把该管理员降级为 user 或删除该管理员
- **THEN** 返回 400，响应体含中文原因（"至少保留一个管理员"）

#### Scenario: 删除用户
- **WHEN** 管理员删除一个普通用户
- **THEN** 200；该用户的会话、消息、简历、令牌全部删除；该用户已签发的 access token 立即失效（`/api/auth/me` 返回 401）

### Requirement: 全局模型配置（单份）

系统 MUST 支持一份全局模型配置，持久化在 PostgreSQL（Hub Server新增 `model_configs` 表，单一行）：`base_url`、`api_key`（加密存储）、`model`、`reasoning_effort`（low/high/max，或空表示模型默认）。API 响应 MUST 永不回传完整 api_key（仅脱敏摘要）。无任何配置时，agent MUST 回退到部署环境变量（`DEEPSEEK_API_KEY`）与默认模型 `deepseek-chat`，行为与现状一致。

#### Scenario: 管理员保存配置
- **WHEN** 管理员提交 base_url / api_key / model / reasoning_effort
- **THEN** 保存成功；api_key 以 Fernet 加密（密钥从 `JWT_SECRET` 派生）落库；读取接口返回 api_key 为脱敏形式（前 4 位 + `***`，未设置时为空）

#### Scenario: 未配置时回退
- **WHEN** 从未保存过配置（或配置缺 api_key）
- **THEN** agent 用环境变量 `DEEPSEEK_API_KEY` + `deepseek-chat` 调用，与现有行为一致

#### Scenario: 保存后立即生效
- **WHEN** 管理员保存新配置后，任意用户发起聊天
- **THEN** agent 使用新配置（新 base_url / model / effort）调用，无需重启服务

### Requirement: 从供应商拉取模型列表

系统 MUST 提供"测试连接 + 拉取模型列表"接口：管理员提交 base_url 与 api_key，服务端以该凭证请求供应商的 OpenAI 兼容 `/models` 端点；成功返回模型 id 列表（含供应商提供的显示名与支持的 reasoning effort 等级，若提供）；凭证无效或不可达返回带中文原因的错误。api_key 未填写时 MUST 拒绝拉取并提示先填 Key。

#### Scenario: 拉取模型列表
- **WHEN** 管理员填好 base_url 与 api_key 并点击"测试连接"
- **THEN** 服务端请求 `{base_url}/models`，返回模型列表（如 `deepseek-flash` / `deepseek-v4-pro`，附 `name` 与 `effort.supported_levels`，字段缺失时容忍）；页面以下拉框呈现模型

#### Scenario: Key 错误
- **WHEN** api_key 无效
- **THEN** 返回错误（供应商 401 → 中文提示"密钥无效或无权限"），页面不更新模型列表

#### Scenario: 未填 Key
- **WHEN** api_key 为空时点击拉取
- **THEN** 前端阻止请求并提示"请先填写 API Key"

### Requirement: 聊天与简历会话支持模型覆盖

聊天与简历的每个会话 MAY 覆盖全局模型配置中的 `model` 与 `reasoning_effort`（不支持会话级改 base_url / api_key）；未覆盖时会话 MUST 使用全局配置。覆盖保存在会话上（新增迁移列），"新建会话"后回退全局值。会话的每次 LLM 调用（含工具循环的中间调用）MUST 使用同一份生效配置（全局值与会话覆盖合并后的结果）。

#### Scenario: 会话内切换模型
- **WHEN** 用户在某个会话中选择另一个模型（页面提供模型切换控件，选项来自已拉取的模型列表）
- **THEN** 该会话后续的所有 LLM 调用使用新模型；其他会话与全局配置不受影响

#### Scenario: 会话级思考等级
- **WHEN** 用户在会话内选择思考等级（low/high/max/默认）
- **THEN** 该会话后续调用的 `reasoning_effort` 使用所选值；选"默认"时回到全局配置值

#### Scenario: 新开会话回退全局
- **WHEN** 用户点击"新建会话"
- **THEN** 新会话不带覆盖，使用全局模型配置

#### Scenario: 配置读取时机
- **WHEN** 任一聊天/简历请求到达
- **THEN** 服务端按当前全局配置 + 该会话覆盖合并出生效配置并构造调用（不缓存旧配置），配置变更无需重启
