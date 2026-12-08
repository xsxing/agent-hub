# model-provider-presets Specification

## Purpose

让管理员按供应商（DeepSeek / GLM / 自定义）快速完成模型配置：地址自动带出、模型列表可实时拉取或在端点不可用时用内置清单兜底，并按供应商处理思考等级兼容性。

## Requirements

### Requirement: 供应商预设目录

系统 SHALL 提供一份供应商预设目录，至少包含 `deepseek`、`glm` 与 `custom` 三项；每个预设 MUST 声明 id、显示名、默认 `base_url`、是否支持 `reasoning_effort`、内置模型清单。预设目录 SHALL 由后端作为单一来源提供，前端 MUST NOT 各自硬编码一份副本。

#### Scenario: 读取预设目录
- **WHEN** 登录用户请求供应商预设目录
- **THEN** 返回 `deepseek`、`glm`、`custom` 三项及其显示名、默认 `base_url`、思考等级支持标记与内置模型清单，且不包含任何 API Key

#### Scenario: 自定义不受预设约束
- **WHEN** 管理员选择 `custom`
- **THEN** 系统不强制任何 `base_url`，允许填写任意 OpenAI 兼容地址

### Requirement: 选择预设自动带出 base_url

管理员选择 DeepSeek 或 GLM 时，系统 SHALL 自动填入该预设的默认 `base_url` 并禁止手工编辑；选择自定义时 SHALL 允许手工填写。打开已保存配置时，系统 SHALL 按保存的 `base_url` 回显对应预设，匹配不到则回显自定义。

#### Scenario: 选择 DeepSeek
- **WHEN** 管理员在供应商下拉中选择 DeepSeek
- **THEN** `base_url` 自动变为 `https://api.deepseek.com` 且输入框只读

#### Scenario: 选择 GLM
- **WHEN** 管理员在供应商下拉中选择 GLM
- **THEN** `base_url` 自动变为 `https://open.bigmodel.cn/api/paas/v4` 且输入框只读

#### Scenario: 切回自定义
- **WHEN** 管理员从预设切换到自定义
- **THEN** `base_url` 变为可编辑，且默认保留当前地址供修改

#### Scenario: 已保存配置回显
- **WHEN** 打开已保存的模型配置
- **THEN** `base_url` 与某个预设匹配时回显该预设，否则回显自定义

### Requirement: provider 持久化与历史兼容

模型配置 MUST 持久化所选的 `provider`，读取接口 SHALL 返回该字段。对于没有 `provider` 的历史配置，系统 SHALL 按 `base_url` 识别预设，匹配不到时视为 `custom`，且 MUST NOT 因缺少该字段而报错或要求重新配置。

#### Scenario: 保存后回显 provider
- **WHEN** 管理员保存配置并再次读取
- **THEN** 返回的 `provider` 与保存时一致

#### Scenario: 历史 DeepSeek 配置
- **WHEN** 读取一条没有 `provider`、`base_url` 为 `https://api.deepseek.com` 的历史配置
- **THEN** 系统按 `deepseek` 预设回显，且无需管理员重新保存

#### Scenario: 历史自定义配置
- **WHEN** 读取一条没有 `provider`、`base_url` 不匹配任何预设的历史配置
- **THEN** 系统按 `custom` 回显，配置仍可正常使用

#### Scenario: 更换供应商需要新 Key
- **WHEN** 管理员把已保存配置的供应商从 A 改为 B，且没有提供新的 API Key
- **THEN** 保存被拒绝（400，中文提示重新填写 API Key），原配置保持不变

### Requirement: 按预设拉取模型列表与兜底

管理员获取模型列表时，系统 SHALL 请求 `{base_url}/models`。供应商返回 `401` 或 `403` 时 MUST 报"密钥无效或无权限"且 MUST NOT 使用内置清单兜底；返回 `404` 或 `405`（端点不可用）或 `200` 但列表为空时，系统 SHALL 回退到该预设的内置模型清单；网络失败或 `5xx` 时 SHALL 报错且 MUST NOT 兜底。成功响应 MUST 标明模型来源（实时拉取或内置预设）；内置清单中的已知模型 SHALL 同时提供 `context_window` 兜底值，避免要求用户手填。

#### Scenario: 实时拉取成功
- **WHEN** 管理员点击获取模型列表且供应商 `/models` 返回非空列表
- **THEN** 页面展示供应商返回的模型，来源标记为实时拉取

#### Scenario: 密钥无效
- **WHEN** 供应商返回 `401` 或 `403`
- **THEN** 页面提示"密钥无效或无权限"，模型列表不更新，且不展示内置清单

#### Scenario: 端点不可用兜底
- **WHEN** 供应商返回 `404` 或 `405`
- **THEN** 系统返回该预设的内置模型清单，来源标记为内置预设，页面提示使用的是内置清单

#### Scenario: 空列表兜底
- **WHEN** 供应商 `/models` 返回 `200` 但列表为空
- **THEN** 系统返回该预设的内置模型清单，来源标记为内置预设

#### Scenario: 网络失败不兜底
- **WHEN** 请求供应商发生网络错误或返回 `5xx`
- **THEN** 系统返回错误提示，不使用内置清单，页面模型列表不更新

### Requirement: 预设的 reasoning_effort 兼容

预设 MUST 声明是否支持 `reasoning_effort`。当前全局预设不支持时，系统 SHALL 在配置页隐藏思考等级，并在保存配置与会话覆盖时清空该值；支持时 SHALL 保持现有的 low/high/max（或默认）选择。

#### Scenario: GLM 隐藏并清空思考等级
- **WHEN** 管理员选择 GLM 并保存
- **THEN** 配置页不展示思考等级，保存请求的 `reasoning_effort` 为空

#### Scenario: DeepSeek 保留思考等级
- **WHEN** 管理员选择 DeepSeek
- **THEN** 配置页展示思考等级（默认 / low / high / max），保存后按所选值生效

#### Scenario: 切换到不支持思考等级的预设
- **WHEN** 管理员从 DeepSeek 切换到 GLM，且此前已选过思考等级
- **THEN** 已选的思考等级被清空，且不会随保存或会话覆盖下发给供应商

### Requirement: 会话切换控件按预设适配

会话级模型切换控件的模型选项 SHALL 来自已保存的模型列表；当前全局预设不支持 `reasoning_effort` 时，控件 MUST NOT 展示思考等级下拉，已有会话覆盖中的思考等级也 MUST 被视为空。

#### Scenario: GLM 下不展示思考等级
- **WHEN** 全局配置为 GLM 且用户打开聊天或简历页
- **THEN** 模型切换控件只展示模型选择，不展示思考等级

#### Scenario: DeepSeek 下保留思考等级
- **WHEN** 全局配置为 DeepSeek 且用户打开聊天或简历页
- **THEN** 模型切换控件同时展示模型与思考等级

### Requirement: 已知模型补充

当供应商 `/models` 成功返回但缺少内置清单中的已知模型时，系统 SHALL 在实时列表之后补充这些模型；已保存的模型选项接口 SHALL 做同样补充。同 id 的供应商条目 MUST 保留原样且 MUST NOT 重复；补充 MUST NOT 改变实时来源标记。

#### Scenario: 实时列表缺少推理模型

- **WHEN** DeepSeek `/models` 返回的列表不含 `deepseek-reasoner`
- **THEN** 拉取结果在实时模型之后补充 `deepseek-reasoner`，来源仍标记为实时拉取

#### Scenario: 已保存列表补齐

- **WHEN** 会话模型切换控件读取历史保存的模型列表
- **THEN** 返回列表包含 `deepseek-reasoner` 等已知模型，供用户选择

#### Scenario: 同 id 不覆盖

- **WHEN** 供应商返回的模型与内置清单存在相同 id
- **THEN** 保留供应商条目的名称、思考等级与上下文窗口，不追加重复项
