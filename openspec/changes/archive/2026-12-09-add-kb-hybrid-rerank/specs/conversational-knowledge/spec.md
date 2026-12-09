# Spec Delta

## MODIFIED Requirements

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
