# knowledge-retrieval Specification

## Purpose

提供独立于 agent 的向量检索入口，让用户直接查询可读知识库的片段与相似度，并为聊天/简历会话的检索提供统一的 API 契约。

## Requirements

### Requirement: 直接检索可读知识库

系统 SHALL 提供 `POST /api/knowledge/search`，接收知识库 ID 列表、查询文本、可选 `top_k` 与可选 `candidate_limit`；请求 MUST 经过登录鉴权，且只能检索当前用户可读的知识库（自己的、共享的，或管理员可读的私有库）。检索 MUST 使用混合召回、候选多样性配额与可选重排，并返回按最终排序分降序的片段。

#### Scenario: 检索自己的知识库
- **WHEN** 用户对自己的知识库发起检索且 embedding 可用
- **THEN** 系统返回该库的片段，包含文件名、最终排序分、标题路径与正文，且按最终排序分降序排列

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

直接检索 MUST 校验 `kb_ids` 为非空字符串数组、`query` 为非空字符串、`top_k` 在 1-10 之间、`candidate_limit` 在 1-100 之间；schema 校验失败 MUST 返回 422，业务校验失败 MUST 返回 400；多库检索 MUST 去重并保持用户选择顺序；`candidate_limit` 小于 `top_k` 时 MUST 以 `top_k` 作为有效候选数。

#### Scenario: 缺少查询文本
- **WHEN** 请求的 `query` 为空或不是字符串
- **THEN** 系统返回 422，不执行 embedding 或数据库检索

#### Scenario: 空知识库列表
- **WHEN** 请求的 `kb_ids` 为空数组
- **THEN** 系统返回 400，提示至少选择一个知识库

#### Scenario: top_k 越界
- **WHEN** `top_k` 小于 1 或大于 10
- **THEN** 系统返回 422，不静默截断

#### Scenario: candidate_limit 越界
- **WHEN** `candidate_limit` 小于 1 或大于 100
- **THEN** 系统返回 422，不静默截断

#### Scenario: candidate_limit 小于 top_k
- **WHEN** `candidate_limit` 为 3 且 `top_k` 为 5
- **THEN** 系统以 5 作为有效候选数，返回最多 5 条结果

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

检索成功但无命中时 MUST 返回 200 与空片段数组；每个片段 MUST 包含 `chunk_id`、`kb_id`、`document_id`、`filename`、`seq`、`heading_path`、`content`、`score`，MAY 包含可空的 `vector_score`、`lexical_score`、`rerank_score`；顶层 MUST 包含 `retrieval` 元信息，且 `score` 与 `retrieval.score_kind` 的语义一致。

#### Scenario: 无命中
- **WHEN** 查询与知识库内容没有达到阈值的片段
- **THEN** 系统返回 200，`chunks` 为空数组，且仍包含 `retrieval` 元信息

#### Scenario: 命中片段形状
- **WHEN** 检索命中至少一个片段
- **THEN** 每个片段包含文档名、序号、标题路径、正文与 0-1 的最终排序分 `score`，并可按阶段携带可空的分数字段

#### Scenario: 检索元信息
- **WHEN** 检索成功返回
- **THEN** 顶层 `retrieval.mode` 为 `hybrid_rerank` / `hybrid` / `vector_rerank` / `vector` 之一，`retrieval.rerank` 为 `applied` / `disabled` / `unavailable` 之一，`retrieval.score_kind` 为 `rerank` / `rrf` / `cosine` 之一，`retrieval.exhaustive` 为布尔值，`retrieval.candidates` 为非负整数

### Requirement: 知识库页直接检索

知识库详情页 SHALL 提供检索输入、可选 `top_k`、可选候选数（1-100）与结果列表；结果 MUST 展示文件名、排序分与片段正文，并 MUST 在加载、空结果、重排降级、穷举重排与错误（含 503）时给出可读状态。

#### Scenario: 抽屉内检索
- **WHEN** 用户在某个知识库详情里输入查询、可选的候选数并提交
- **THEN** 页面显示该库的检索结果，按最终排序分排序，并展示当前检索模式与候选数

#### Scenario: 候选数校验
- **WHEN** 用户输入的候选数不是 1-100 之间的整数
- **THEN** 页面给出可读校验提示，不发送检索请求

#### Scenario: 空结果状态
- **WHEN** 检索没有命中
- **THEN** 页面显示“没有找到相关片段”，而不是空白或报错

#### Scenario: 重排降级状态
- **WHEN** 检索返回 `retrieval.rerank = unavailable`
- **THEN** 页面保留结果并提示“重排服务暂不可用，已返回融合检索结果”

#### Scenario: 穷举重排状态
- **WHEN** 检索返回 `retrieval.exhaustive = true`
- **THEN** 页面提示本次为“全量重排”，并保留结果列表

#### Scenario: embedding 不可用状态
- **WHEN** 检索返回 503
- **THEN** 页面显示 embedding 未配置/不可用的提示，保留输入框可重试

### Requirement: 混合召回与倒数排名融合

检索 SHALL 同时执行向量召回（pgvector 余弦相似度）与全文召回（jieba 分词、标题路径并入索引文本、停用词过滤、查询 IDF 选词与 token 上限）；两腿各取候选后 MUST 用倒数排名融合（RRF）合并去重，融合结果 MUST 作为配额、重排与最终排序的输入。

#### Scenario: 两腿都有命中
- **WHEN** 查询同时命中向量腿与全文腿
- **THEN** 结果按 RRF 融合排序，同一 `chunk_id` 只出现一次

#### Scenario: 仅一腿命中
- **WHEN** 只有向量腿或只有全文腿命中
- **THEN** 系统仍返回该腿的候选，不因另一腿为空而失败

#### Scenario: 查询无有效词法 token
- **WHEN** 查询切分并过滤停用词后没有可检索的 token
- **THEN** 系统跳过全文腿，仅使用向量腿结果

#### Scenario: 长查询 token 上限
- **WHEN** 查询产生的词法 token 超过配置上限
- **THEN** 系统只使用 IDF 最高的前 N 个 token 构建全文查询

#### Scenario: 关闭混合检索
- **WHEN** 混合检索被配置关闭
- **THEN** 系统仅使用向量腿召回；是否重排仍由重排配置决定，用于回滚或排障

### Requirement: 候选多样性与配额

融合后、重排前 MUST 按文档与标题应用软配额（默认每文档 3 条、每标题 2 条，0=不限）并对内容完全相同的切块去重；配额导致候选少于 `top_k` 时 MUST 用剩余候选按融合顺序补满。

#### Scenario: 单文档占满候选
- **WHEN** 融合结果的前若干名大多来自同一文档
- **THEN** 配额限制该文档的候选数，其他文档的候选进入结果

#### Scenario: 配额关闭
- **WHEN** 每文档或每标题配额配置为 0
- **THEN** 对应维度不做限制

#### Scenario: 配额后补满
- **WHEN** 应用配额后候选数少于 `top_k`
- **THEN** 系统用剩余候选按融合顺序补满到 `top_k`

#### Scenario: 完全相同切块
- **WHEN** 多个候选的正文完全相同
- **THEN** 只保留排序最靠前的一个

### Requirement: 小规模穷举重排

当 `AGENT_KB_EXHAUSTIVE_RERANK_MAX_CHUNKS > 0`、已配置重排、且选中知识库的 `ready` 切块总数不超过阈值时，检索 MUST 跳过 top-N 召回，对全部切块应用配额与去重后重排；否则 MUST 使用混合召回。

#### Scenario: 小库穷举
- **WHEN** 选中库的切块总数不超过阈值且重排可用
- **THEN** 全部切块参与配额与重排，`retrieval.exhaustive` 为 `true`

#### Scenario: 超过阈值
- **WHEN** 选中库的切块总数超过阈值
- **THEN** 系统使用混合召回，`retrieval.exhaustive` 为 `false`

#### Scenario: 未配置重排
- **WHEN** 未配置重排服务但穷举阈值大于 0
- **THEN** 系统跳过穷举路径，使用混合召回与最终排序

#### Scenario: 阈值关闭
- **WHEN** 穷举阈值为 0
- **THEN** 系统始终使用混合召回，不执行全量重排

### Requirement: 交叉编码器重排

当配置了重排服务时，系统 SHALL 对候选（默认最多 20 条，可由 `candidate_limit` 覆盖）调用自托管交叉编码器重排；重排服务类型 MUST 可配置为 TEI 或 Infinity，同一模型下两种服务 MUST 返回等价的排序语义；重排输入 MUST 包含文件名、标题路径与正文；片段 `score` MUST 为重排分数。重排 MUST NOT 扩大可检索的知识库范围。

#### Scenario: 重排生效
- **WHEN** 重排服务可用且返回有效分数
- **THEN** 返回 `top_k` 片段按重排分数降序，`retrieval.rerank` 为 `applied`

#### Scenario: 候选少于上限
- **WHEN** 候选数量少于有效候选上限
- **THEN** 全部候选参与重排，不补齐也不重复

#### Scenario: 未配置重排
- **WHEN** 未配置重排服务地址
- **THEN** 系统跳过重排，返回混合召回结果，`retrieval.rerank` 为 `disabled`

#### Scenario: 重排输入包含上下文
- **WHEN** 系统调用重排服务
- **THEN** 每个候选的输入文本包含文件名、标题路径与正文

#### Scenario: 切换重排服务
- **WHEN** 同一模型下把重排服务从 TEI 切换为 Infinity（或反向）
- **THEN** 片段排序语义保持一致，响应仍按重排分数降序，不改变检索范围

### Requirement: 重排降级

重排服务不可达、超时或返回非法响应时，检索 MUST 降级为融合结果并继续返回 200，MUST NOT 返回 5xx 或用空结果伪装成功；降级状态 MUST 在响应元信息与日志中可见。

#### Scenario: 重排服务超时
- **WHEN** 重排调用超过配置超时
- **THEN** 系统返回融合结果，`retrieval.rerank` 为 `unavailable`

#### Scenario: 重排服务返回错误
- **WHEN** 重排服务返回 5xx 或响应无法解析
- **THEN** 系统记录降级原因并返回融合结果，不向客户端泄漏服务地址或密钥

### Requirement: 分数字段与阈值语义

`score` MUST 是最终排序分：重排生效时为重排分数；混合召回无重排时为固定分母归一化的 RRF 分数（单腿 rank-1 不超过 0.5）；仅向量时为余弦相似度。`retrieval.score_kind` MUST 标识三者之一；`lexical_score` MUST 为 `ts_rank_cd(...,32)` 的 0-1 分数。

#### Scenario: score_kind 与 score 一致
- **WHEN** 检索返回片段
- **THEN** `retrieval.score_kind` 为 `rerank` 时 `score` 为重排分数，为 `rrf` 时为固定分母归一化 RRF，为 `cosine` 时为余弦相似度

#### Scenario: 单腿单候选
- **WHEN** 混合召回只有一条腿返回且只有一个候选
- **THEN** `score` 不超过 0.5，不得归一化为 1.0

#### Scenario: 重排最小分数
- **WHEN** `AGENT_RERANK_MIN_SCORE` 大于 0 且部分重排分数低于阈值
- **THEN** 系统丢弃低于阈值的片段；若全部低于阈值，返回 200 与空片段数组

#### Scenario: lexical_score 范围
- **WHEN** 片段来自全文腿
- **THEN** `lexical_score` 为 0-1 的 `ts_rank_cd` 分数

### Requirement: 全文索引写入与版本

文档切块入库时 MUST 生成 `search_text`（标题路径与正文的 jieba 词法 token）与 `tokenizer_version` 并随切块持久化；全文腿 MUST 只检索 `tokenizer_version` 等于当前版本的切块；版本变更后 MUST 重新入库或重建索引，不得混用新旧 token。

#### Scenario: 新文档入库
- **WHEN** 文档切块成功写入数据库
- **THEN** 每个切块都带有非空 `search_text` 与当前 `tokenizer_version`，可被全文腿检索

#### Scenario: 旧版本切块
- **WHEN** 切块的 `tokenizer_version` 不等于当前版本
- **THEN** 该切块不参与全文腿检索，但仍可被向量腿检索

#### Scenario: 版本变更后重新入库
- **WHEN** 分词器版本升级后重新上传文档
- **THEN** 新切块使用新版本并可被全文腿检索，旧版本切块在重建前不再参与全文检索

#### Scenario: 升级清空旧内容
- **WHEN** 从旧版本升级到本版本
- **THEN** 迁移清空旧文档与切块，检索返回空结果，用户需要重新上传文档

### Requirement: 索引版本可观测

`GET /api/knowledge/status` SHALL 返回 `lexical_index.tokenizer_version` 与 `stale_chunks`（版本不等于当前值的切块数）；该查询失败 MUST NOT 使 embedding 状态接口失败。

#### Scenario: 版本一致
- **WHEN** 所有切块使用当前分词器版本
- **THEN** `lexical_index.stale_chunks` 为 0

#### Scenario: 存在旧版本切块
- **WHEN** 存在版本不等于当前值的切块
- **THEN** `lexical_index.stale_chunks` 为对应数量，提示需要重新入库或重建

#### Scenario: 查询失败
- **WHEN** 统计 stale 切块时数据库查询失败
- **THEN** 接口仍返回 embedding 配置状态，`lexical_index` 标记为不可用，不返回 5xx
