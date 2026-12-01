# session-titles Specification

## Purpose

让每个会话在首轮对话后获得一个由模型生成的简短、可读标题，并允许用户手动修正；标题持久化在会话记录上，生成失败或无标题时回退到首条用户消息。

## Requirements

### Requirement: AI 自动生成会话标题

首轮成功运行后，系统 MUST 使用当前生效模型，根据首条用户消息与助手回复生成短标题；标题 MUST 使用对话主要语言，去除引号、Markdown 与换行，长度 MUST 不超过配置上限（默认 30 字符）；生成 MUST NOT 阻塞或改变聊天回复；失败或超时 MUST 保留首条消息回退，不得返回 5xx。

#### Scenario: 首轮完成生成
- **WHEN** 会话首轮运行成功且当前没有标题
- **THEN** 系统生成并保存短标题，聊天回复正常返回

#### Scenario: 生成失败
- **WHEN** 标题模型调用失败或超时
- **THEN** 聊天回复仍成功返回，标题保持为空并回退到首条用户消息

#### Scenario: 关闭生成
- **WHEN** `AGENT_SESSION_TITLE_ENABLED=false`
- **THEN** 系统不调用标题模型，回退标题与手动改名仍可用

### Requirement: 标题持久化与读取回退

会话标题 MUST 持久化在会话记录上且可为空；会话列表与会话元数据 MUST 优先返回已存标题，标题为空时 MUST 回退到首条用户消息的空白归一化截断，没有用户消息时返回“新会话”；已有会话没有标题时 MUST 继续可用。

#### Scenario: 读取已存标题
- **WHEN** 会话已有持久化标题
- **THEN** 会话列表与会话元数据返回该标题

#### Scenario: 无标题回退
- **WHEN** 会话没有持久化标题但有用户消息
- **THEN** 返回首条用户消息经空白归一化后的截断文本

#### Scenario: 旧会话无标题
- **WHEN** 升级前创建的会话没有标题
- **THEN** 会话仍可打开与继续对话，列表显示回退标题

### Requirement: 手动重命名会话标题

系统 SHALL 提供 `PATCH /api/agents/{name}/chat/{session_id}/title`，请求体为 `{title}`；MUST 校验会话所有权，跨用户或不存在返回 404；标题 trim 后 MUST 为 1..80 字符，非法返回 400；成功后会话列表与会话元数据 MUST 立即返回新标题。

#### Scenario: 改名成功
- **WHEN** 用户提交合法的会话标题
- **THEN** 会话标题被更新，列表与元数据返回新标题

#### Scenario: 非法标题
- **WHEN** 用户提交空标题、纯空白或超过 80 字符的标题
- **THEN** 请求返回 400，原标题保持不变

#### Scenario: 跨用户改名
- **WHEN** 用户尝试修改他人的会话标题
- **THEN** 请求返回 404，不泄漏会话是否存在

### Requirement: 自动生成不得覆盖已存在标题

自动生成 MUST 仅在会话标题为空时写入；手动重命名或已生成的标题 MUST NOT 被迟到的自动生成覆盖；系统 MUST 使用条件更新保证并发下最多写入一次。

#### Scenario: 手动先改
- **WHEN** 用户在自动生成完成前手动重命名会话
- **THEN** 随后的自动生成不覆盖手动标题

#### Scenario: 自动迟到
- **WHEN** 自动生成任务在会话已有标题后才完成
- **THEN** 数据库条件更新影响 0 行，响应与列表保持已有标题

#### Scenario: 只写一次
- **WHEN** 同一会话的自动生成被重复触发
- **THEN** 只有第一次在标题为空时的写入生效

### Requirement: 标题生成配置与单次尝试

系统 MUST 支持 `AGENT_SESSION_TITLE_ENABLED`（默认 true）、`AGENT_SESSION_TITLE_MAX_CHARS`（默认 30）与 `AGENT_SESSION_TITLE_TIMEOUT`（默认 10 秒）；关闭时 MUST NOT 自动调用模型；每个会话 SHOULD 最多自动尝试一次，失败后由回退与手动改名兜底。

#### Scenario: 超时降级
- **WHEN** 标题模型调用超过配置超时
- **THEN** 系统停止等待并保留回退标题，聊天不受影响

#### Scenario: 不重复尝试
- **WHEN** 首轮标题生成已经尝试过但失败
- **THEN** 后续轮次不再自动调用标题模型，除非用户手动改名

### Requirement: 前端展示与改名

工作区侧栏与聊天标题 MUST 展示会话列表或元数据返回的标题；无标题时 MUST 展示回退标题；界面 MUST 提供手动改名入口，保存成功后 MUST 更新侧栏与当前聊天标题，失败 MUST 显示可读错误；标题 MUST 以纯文本渲染，不得执行 HTML。

#### Scenario: 展示 AI 标题
- **WHEN** 会话生成或保存了标题
- **THEN** 侧栏会话项与聊天标题展示该标题

#### Scenario: 改名成功
- **WHEN** 用户在改名入口提交新标题并保存
- **THEN** 侧栏与当前聊天标题立即更新

#### Scenario: 改名失败
- **WHEN** 改名请求失败
- **THEN** 页面显示可读错误，原标题保持不变

#### Scenario: 长标题截断
- **WHEN** 标题超过展示宽度
- **THEN** 界面按纯文本做省略或截断，不破坏布局
