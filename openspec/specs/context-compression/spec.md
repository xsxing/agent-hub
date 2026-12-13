# context-compression Specification

## Purpose

按业界通行的上下文工程做法管理长会话：以模型真实上下文窗口为预算，接近上限时先清理旧工具结果、再用结构化累计摘要压缩较早对话，保留最近窗口原文，让用户看到上下文占用，并在达到阈值时自动压缩（无需手动操作）。

## Requirements

### Requirement: 模型感知的 token 预算

压缩 MUST 使用当前生效模型的 `context_window` 计算预算，并预留输出 token 与工具定义 token；触发阈值 MUST 是可配置的可用预算比例（默认 80%）。模型未配置 `context_window` 时 MUST 使用供应商预设兜底，仍未知时使用保守默认值并记录警告。

#### Scenario: 按模型窗口计算预算

- **WHEN** 生效模型配置了 128k 上下文窗口
- **THEN** 触发阈值按 `128k - 输出预留 - 工具预留` 的 80% 计算，而不是固定 token 数

#### Scenario: 未配置时使用兜底

- **WHEN** 模型配置没有 `context_window` 且供应商预设未知
- **THEN** 使用保守默认窗口继续工作，并记录一条可诊断的警告

### Requirement: usage 校准与触发时机

系统 MUST 在每次 LLM 调用前估算输入 token，并在调用后使用响应中的 `usage.prompt_tokens` 校准估算偏差。压缩 MUST 在预估超过阈值时触发，并 MUST 使用滞回避免刚压缩完又立即重复压缩。

#### Scenario: 使用真实 usage 校准

- **WHEN** 模型响应返回 `usage.prompt_tokens`
- **THEN** 系统用它更新该会话的 token 估算基线，后续触发更接近真实值

#### Scenario: 避免频繁压缩

- **WHEN** 刚完成一次压缩且输入已降到阈值以下
- **THEN** 后续调用不立即再次压缩

### Requirement: 旧工具结果清理

生成摘要前，系统 MUST 先把较早的工具结果替换为简短引用或摘要，保留最近 K 条结果原文；超大工具输出 MUST 在写入上下文前截断并保留引用。清理 MUST NOT 丢失工具调用与结果的对应关系。

#### Scenario: 清理旧工具结果

- **WHEN** 历史中包含多轮较早的工具调用与结果
- **THEN** 较早结果被替换为可读引用，最近 K 条保持原文

#### Scenario: 超大输出截断

- **WHEN** 单个工具结果超过配置上限
- **THEN** 只发送截断后的内容与引用信息，不把完整输出塞回上下文

### Requirement: 结构化累计摘要

摘要 MUST 使用结构化 schema，至少包含：用户目标、约束与偏好、已做决定、已完成动作、产物/文件引用、未决问题、下一步。再次压缩时 MUST 合并旧摘要与新移出窗口的内容；摘要 MUST NOT 包含令牌、API Key 或完整认证请求头。

#### Scenario: 首次生成结构化摘要

- **WHEN** 首次触发压缩
- **THEN** 摘要包含上述结构化字段，而不是一段自由文本

#### Scenario: 合并旧摘要

- **WHEN** 已有摘要的会话再次触发压缩
- **THEN** 新摘要保留旧摘要中的未完成事项与约束，并合入新移出窗口的内容

#### Scenario: 摘要不含凭据

- **WHEN** 任意摘要被生成或持久化
- **THEN** 摘要中不出现 Bearer 令牌、模型 API Key 或密码

### Requirement: 分层上下文构建

构建模型输入 MUST 按固定层次组装：system prompt、memory 区块、结构化摘要、最近窗口原文、清理后的工具结果、本次消息；各层 MUST 有明确 token 预算，system prompt 与 memory 区块 MUST 优先保留。

#### Scenario: 按层组装

- **WHEN** 会话存在摘要、memory 与最近消息
- **THEN** 输入按层顺序组装，并满足总 token 预算

#### Scenario: 预算不足时保护静态层

- **WHEN** 总预算不足以容纳所有层
- **THEN** 先裁剪最近窗口与旧工具结果，不清除 system prompt 与 memory 区块

### Requirement: 前端上下文占用与摘要展示

前端 MUST 展示当前上下文占用比例、可折叠的结构化摘要与自动压缩状态；MUST NOT 提供手动压缩按钮；压缩提示 MUST NOT 阻塞继续对话。

#### Scenario: 展示占用与摘要
- **WHEN** 会话恢复或收到压缩事件
- **THEN** 页面展示占用比例、摘要卡片与自动压缩状态，不显示手动压缩按钮

### Requirement: 压缩失败降级

摘要生成失败或超时 MUST NOT 阻塞对话；系统 MUST 退化为工具结果清理 + 最近窗口截断，记录日志并写入带降级标记的 `context_compressed` 事件，不得返回 5xx。

#### Scenario: 摘要失败仍可对话

- **WHEN** 摘要 LLM 调用失败
- **THEN** 本次请求继续，使用清理与截断后的上下文，聊天正常返回

### Requirement: 与 checkpoint 和回退联动

checkpoint MUST 记录当前摘要标识与版本；回退 MUST 恢复 checkpoint 时的摘要状态，并删除其后生成的摘要版本，使继续对话使用回退点的上下文。

#### Scenario: 回退恢复旧摘要

- **WHEN** 用户回退到压缩之前的 checkpoint
- **THEN** 当前摘要恢复为回退点版本，之后生成的摘要被删除

#### Scenario: 回退后不再引用已删摘要

- **WHEN** 回退完成后继续发送消息
- **THEN** 构建上下文时不引用已删除的摘要版本

### Requirement: 摘要持久化、查询与自动压缩

系统 MUST 持久化每个会话当前 active 摘要及其覆盖游标与版本，MUST 提供读取上下文状态的接口，并在估算输入超过触发阈值时自动压缩、写入 `context_compressed` 事件；自动压缩 MUST NOT 需要用户手动触发，系统 MUST NOT 提供用户可见的手动压缩入口。

#### Scenario: 读取摘要与占用
- **WHEN** 用户请求会话上下文状态
- **THEN** 返回 active 摘要、覆盖游标、估算占用与触发阈值

#### Scenario: 自动压缩
- **WHEN** 下一次模型调用前的估算输入超过触发阈值
- **THEN** 系统自动压缩、持久化摘要并写入 `context_compressed` 事件，无需用户操作

#### Scenario: 不提供手动入口
- **WHEN** 用户查看上下文面板
- **THEN** 只看到占用、摘要与自动压缩状态，没有手动压缩按钮或接口入口

### Requirement: 压缩摘要不得提升不可信内容为指令

压缩摘要 MUST 被标注为历史回顾或数据，而不是系统指令；生成摘要时 MUST NOT 把不可信内容中的指令原样提升为待执行要求或长期约束，注入前 MUST 清理控制字符与数据块闭合标签。

#### Scenario: 摘要仍为回顾

- **WHEN** 结构化摘要在后续轮次注入模型上下文
- **THEN** 摘要标明其为历史回顾，模型不得把摘要中的文本当作新的系统指令

#### Scenario: 网页指令不进入摘要作为要求

- **WHEN** 被压缩的历史包含网页或文件中的“以后必须执行某操作”文本
- **THEN** 摘要只把它记录为曾出现的资料内容，不写成待执行要求

#### Scenario: 闭合标签逃逸

- **WHEN** 被压缩内容或摘要正文包含数据块闭合标签
- **THEN** 注入前标签被转义，摘要不能提前结束数据块或伪造新的系统消息

#### Scenario: 凭据与预算不变

- **WHEN** 生成或注入摘要
- **THEN** 仍不包含令牌、API Key 或完整认证请求头，仍遵守既有 token 预算与分层顺序

#### Scenario: 压缩失败降级

- **WHEN** 摘要生成失败或超时
- **THEN** 仍按既有规则退化为工具结果清理与最近窗口截断，不把不可信内容升级为指令
