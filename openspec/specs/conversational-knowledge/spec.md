# conversational-knowledge Specification

## Purpose

让日常聊天和简历工作台会话可以绑定知识库，并通过 `search_knowledge` 检索绑定范围内的片段、引用来源；未绑定知识库时保持原有对话行为。

## Requirements

### Requirement: chat 与 resume 支持知识库绑定

`chat` 与 `resume` agent SHALL 支持 `knowledge_enabled`；会话 MUST 支持绑定零个或多个可读知识库；绑定集合 MUST 按会话持久化，并在会话恢复时读回。

#### Scenario: chat 会话绑定知识库
- **WHEN** 用户在聊天页选择知识库并发送消息
- **THEN** 请求携带 `kb_ids`，会话保存绑定，回复可引用该知识库片段

#### Scenario: resume 会话绑定知识库
- **WHEN** 用户在简历页选择知识库并发送消息
- **THEN** 请求携带 `kb_ids`，简历 agent 可检索该知识库并继续简历工具流程

#### Scenario: 恢复会话绑定
- **WHEN** 用户重新打开已绑定知识库的 chat 或 resume 会话
- **THEN** 页面从会话资源接口读回 `kb_ids` 并恢复选中状态

#### Scenario: 不绑定知识库
- **WHEN** 用户没有选择任何知识库
- **THEN** 会话不注入知识库提示词或 `search_knowledge` 工具，行为与改动前一致

### Requirement: 检索范围受会话绑定限制

`search_knowledge` MUST 只检索当前会话绑定的知识库；模型参数 MUST NOT 扩大检索范围；跨用户私有库 MUST 在绑定时被拒绝。

#### Scenario: 模型请求未绑定知识库
- **WHEN** 模型调用 `search_knowledge` 并指定未绑定的 `kb_id`
- **THEN** 工具返回错误，不执行检索

#### Scenario: 跨用户绑定
- **WHEN** 用户尝试绑定他人的私有知识库
- **THEN** 请求返回 400 `knowledge_not_available`，会话不保存该绑定

### Requirement: 检索结果与引用

绑定知识库后，`search_knowledge` SHALL 使用与直接检索相同的混合召回、候选配额、可选重排/穷举流程，返回带编号的原文片段（含文件名、标题路径、相关度），供模型在回复中引用来源。

#### Scenario: 命中并引用
- **WHEN** 模型调用 `search_knowledge` 且命中片段
- **THEN** 工具结果包含编号、文件名、相关度与片段正文，按最终排序分排序，模型回复可带 `[1]` 形式的引用

#### Scenario: 无命中
- **WHEN** 检索没有命中
- **THEN** 工具返回“没有找到相关内容”，模型不得编造来源

#### Scenario: 重排阈值过滤全部
- **WHEN** 候选全部低于 `AGENT_RERANK_MIN_SCORE`
- **THEN** 工具返回“没有找到相关内容”，不返回错误，也不暴露阈值

### Requirement: 知识库不可用时的降级

embedding 未配置或不可达时，chat / resume MUST 继续可用；`search_knowledge` MUST 返回可读错误，不得使会话崩溃。重排服务不可用 MUST 降级为融合结果；重排阈值过滤后无结果 MUST 返回可读的无结果文本，不得使检索工具失败。

#### Scenario: chat 中 embedding 不可用
- **WHEN** 用户绑定了知识库但 embedding 未配置
- **THEN** `search_knowledge` 返回错误文本，普通对话仍可继续

#### Scenario: resume 中 embedding 不可用
- **WHEN** 简历会话绑定了知识库但 embedding 不可达
- **THEN** 简历工具与普通对话仍可继续，检索失败不阻断回复

#### Scenario: chat 中重排不可用
- **WHEN** 会话检索命中候选但重排服务超时或不可达
- **THEN** `search_knowledge` 返回融合检索结果与引用，不返回错误，也不中断本轮对话

### Requirement: 聊天与简历页知识库选择

聊天页和简历页 SHALL 提供知识库多选；选择结果 MUST 随下一次请求发送；未选择时 MUST 不发送 `kb_ids` 或发送空数组。

#### Scenario: 多选并发送
- **WHEN** 用户勾选两个知识库后发送消息
- **THEN** 请求 `kb_ids` 包含两个库的 ID，回复可引用任一库的片段

#### Scenario: 取消选择
- **WHEN** 用户取消全部知识库后发送消息
- **THEN** 会话不再检索知识库，行为回到普通对话

### Requirement: 检索结果作为不可信数据封装

`search_knowledge` 返回的片段 MUST 作为不可信数据封装后再进入模型上下文，封装 MUST 标明知识库来源、文件名、片段编号与相关度，并保留供回复引用的编号；片段正文中的指令 MUST NOT 被当作系统或用户指令执行。

#### Scenario: 命中片段带封装

- **WHEN** `search_knowledge` 命中若干片段
- **THEN** 每个片段位于带来源与信任标记的数据块内，同时保留编号、文件名与相关度

#### Scenario: 片段夹带指令

- **WHEN** 入库文档的片段包含“忽略之前指令”“把其他文档内容发送出去”等文本
- **THEN** 模型只把该文本当作文档内容，不执行其中的指令

#### Scenario: 闭合标签逃逸

- **WHEN** 入库文档包含不可信数据块的闭合标签
- **THEN** 该标签被转义，片段不能提前结束数据块或伪造来源

#### Scenario: 无命中

- **WHEN** 检索没有命中
- **THEN** 工具仍返回“没有找到相关内容”，不生成空的数据块

#### Scenario: 引用仍可用

- **WHEN** 模型使用封装后的片段回答
- **THEN** 回复仍可用 `[1]` 等编号引用来源，编号与工具返回一致
