# knowledge-retrieval Specification

## Purpose

提供独立于 agent 的向量检索入口，让用户直接查询可读知识库的片段与相似度，并为聊天/简历会话的检索提供统一的 API 契约。

## Requirements

### Requirement: 直接检索可读知识库

系统 SHALL 提供 `POST /api/knowledge/search`，接收知识库 ID 列表、查询文本与可选 `top_k`，返回按相似度降序的片段；请求 MUST 经过登录鉴权，且只能检索当前用户可读的知识库（自己的、共享的，或管理员可读的私有库）。

#### Scenario: 检索自己的知识库
- **WHEN** 用户对自己的知识库发起检索且 embedding 可用
- **THEN** 系统返回该库的片段，包含文件名、相似度、标题路径与正文，且按相似度降序排列

#### Scenario: 检索共享知识库
- **WHEN** 普通用户对管理员发布的共享知识库发起检索
- **THEN** 系统返回该库的片段，不要求用户是库的 owner

#### Scenario: 检索无权限的私有库
- **WHEN** 普通用户检索其他用户的私有知识库
- **THEN** 系统返回 400 `knowledge_not_available`，且不返回任何片段内容

#### Scenario: 管理员检索私有库
- **WHEN** 管理员检索任意用户的私有知识库
- **THEN** 系统按可读权限返回片段

### Requirement: 检索参数校验

直接检索 MUST 校验 `kb_ids` 为非空字符串数组、`query` 为非空字符串、`top_k` 在 1-10 之间；不合法请求 MUST 返回 400 结构化错误；多库检索 MUST 去重并保持用户选择顺序。

#### Scenario: 缺少查询文本
- **WHEN** 请求的 `query` 为空或不是字符串
- **THEN** 系统返回 400，不执行 embedding 或数据库检索

#### Scenario: 空知识库列表
- **WHEN** 请求的 `kb_ids` 为空数组
- **THEN** 系统返回 400，提示至少选择一个知识库

#### Scenario: top_k 越界
- **WHEN** `top_k` 小于 1 或大于 10
- **THEN** 系统返回 400，不静默截断

#### Scenario: 多库去重
- **WHEN** 请求包含重复的知识库 ID
- **THEN** 系统去重后检索，结果不重复

### Requirement: embedding 不可用时返回 503

当 embedding 服务未配置或不可达时，直接检索 MUST 返回 503 `embedding_not_configured` / `embedding_unavailable`，不得返回空结果伪装成功。

#### Scenario: embedding 未配置
- **WHEN** 平台未配置 embedding 地址
- **THEN** 检索返回 503，错误码为 `embedding_not_configured`

#### Scenario: embedding 调用失败
- **WHEN** embedding 服务不可达或返回错误
- **THEN** 检索返回 503，错误码为 `embedding_unavailable`

### Requirement: 空结果与结果形状

检索成功但无命中时 MUST 返回 200 与空片段数组；每个片段 MUST 包含 `chunk_id`、`kb_id`、`document_id`、`filename`、`seq`、`heading_path`、`content`、`score`。

#### Scenario: 无命中
- **WHEN** 查询与知识库内容没有达到阈值的片段
- **THEN** 系统返回 200，`chunks` 为空数组

#### Scenario: 命中片段形状
- **WHEN** 检索命中至少一个片段
- **THEN** 每个片段包含文档名、序号、标题路径、正文与 0-1 的相似度分数

### Requirement: 知识库页直接检索

知识库详情页 SHALL 提供检索输入、可选 `top_k` 与结果列表；结果 MUST 展示文件名、相似度与片段正文，并 MUST 在加载、空结果与错误（含 503）时给出可读状态。

#### Scenario: 抽屉内检索
- **WHEN** 用户在某个知识库详情里输入查询并提交
- **THEN** 页面显示该库的检索结果，按相似度排序

#### Scenario: 空结果状态
- **WHEN** 检索没有命中
- **THEN** 页面显示“没有找到相关片段”，而不是空白或报错

#### Scenario: embedding 不可用状态
- **WHEN** 检索返回 503
- **THEN** 页面显示 embedding 未配置/不可用的提示，保留输入框可重试
