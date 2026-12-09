# Proposal

## Why

知识库检索目前只有纯向量 top-k（pgvector 余弦），`docs/operations.md` 的「已知限制」明确记录“没有 rerank、混合检索或 OCR”。纯向量在中文短查询、专有名词、编号/型号等场景召回不稳定，也没有第二段精排；上传资料越多，回答引用的片段越容易“看起来相关但不准确”。本变更补上中文词法召回、RRF 融合、可选重排和候选多样性控制，直接提升知识库页面检索与会话内 `search_knowledge` 的命中质量。

## What Changes

- **混合召回**：向量腿（pgvector 余弦，沿用现有 HNSW 索引）+ 全文腿（jieba 分词，索引文本包含标题路径与正文，写入 `kb_chunks.search_text`；PostgreSQL `simple` tsvector + GIN 表达式索引）。查询侧用 jieba IDF 选词、停用词过滤与 token 上限（默认 32），两腿结果用 RRF（默认 k=60）融合去重。
- **候选多样性**：融合后、重排前按文档/标题做软配额（默认每文档 3 条、每标题 2 条，0=不限）并对完全相同的切块去重；名额不足时用剩余候选补满。
- **小规模穷举重排**：新增可选阈值（默认 0=关闭）；当选中知识库的 `ready` 切块总数不超过阈值且已配置重排时，跳过 top-N 召回，直接对全部切块重排，消除小库的召回上限。
- **可选自托管重排**：TEI 或 Infinity 重排服务（默认模型 `BAAI/bge-reranker-v2-m3`）作为 compose 可选叠加服务；对融合/穷举候选做 cross-encoder 重排，输入包含文件名、标题路径与正文；支持最小重排分数阈值。`AGENT_RERANK_PROVIDER` 选择 `tei`（默认）或 `infinity`，同一模型下排序效果一致；未配置 `AGENT_RERANK_BASE_URL` 时跳过；不可达或超时降级为融合结果。
- **统一入口与页面候选数**：`POST /api/knowledge/search` 与 agent 的 `search_knowledge` 共用同一流程；直接检索新增可选 `candidate_limit`（1-100，默认 `AGENT_KB_HYBRID_CANDIDATES=20`），知识库检索页提供“候选数”输入。
- **响应可观测性**：每个片段保留 `score` 作为最终排序分（0-1），新增可空 `vector_score`、`lexical_score`、`rerank_score`；顶层 `retrieval` 增加 `score_kind`（`rerank` / `rrf` / `cosine`）与 `exhaustive`。**BREAKING（语义）**：`score` 从“纯余弦相似度”变为“最终排序分”，字段集合只增不减。
- **数据迁移（BREAKING，数据）**：升级迁移清空知识库内容表 `kb_chunks` / `kb_documents` / `kb_jobs`，保留 `knowledge_bases` 定义与 `session_knowledge_bases` 绑定；为切块增加 `search_text`、`tokenizer_version` 列与 GIN/版本索引。不做回填、不提供 reindex 脚本，文档需重新上传。
- **配置与部署**：新增 `AGENT_KB_HYBRID_ENABLED`、`AGENT_KB_HYBRID_CANDIDATES`、`AGENT_KB_RRF_K`、`AGENT_KB_QUERY_TOP_TOKENS`、`AGENT_KB_MAX_CHUNKS_PER_DOCUMENT`、`AGENT_KB_MAX_CHUNKS_PER_HEADING`、`AGENT_KB_EXHAUSTIVE_RERANK_MAX_CHUNKS`、`AGENT_RERANK_PROVIDER`、`AGENT_RERANK_BASE_URL`、`AGENT_RERANK_MODEL`、`AGENT_RERANK_TIMEOUT`、`AGENT_RERANK_MIN_SCORE`；在 `deploy/docker-compose.embedding.yml` 增加 TEI `rerank` 服务，在 `deploy/docker-compose.infinity.yml` 增加 Infinity 服务，并接到 `agent-runtime` 与 `kb-worker`。
- **前端与文档**：知识库检索页增加候选数输入、检索模式/分数类型/穷举提示，把“相似度”改为“相关度”或“排序分”；`/api/knowledge/status` 增加词法索引版本与 stale 计数。更新 `docs/operations.md`、`docs/api-reference.md`、`docs/agent-framework.md`。
- **测试**：新增 jieba 分词/查询选词、RRF 固定归一化、配额与去重、穷举重排、重排 provider、降级、迁移清空与版本状态的单元/集成测试；更新现有检索响应字段与排序断言。

## Capabilities

### New Capabilities

（无——本次是对既有知识库检索能力的增强，不新增独立能力。）

### Modified Capabilities

- `knowledge-retrieval`: 直接检索改为“jieba 混合召回 + RRF + 多样性配额 + 可选重排/穷举重排”；新增 `candidate_limit` 参数与页面输入；响应增加分数类型与检索元信息；新增词法索引版本、stale 可观测与重排阈值要求。
- `conversational-knowledge`: `search_knowledge` 使用同一混合召回/配额/重排流程，引用文案改为“相关度”；重排不可用或阈值过滤后无结果时降级为可读结果，不得使会话失败。

## Impact

- **代码**：`agent-runtime/agent_runtime/knowledge/{lexical,rerank,retrieval,tool,api,models,ingestion}.py`、`framework/config.py`、新增 Alembic 迁移；`web-console/src/views/KnowledgeView.vue`、`web-console/src/api/knowledge.js`、新增 `web-console/src/knowledgeDisplay.js`；`tests/test_knowledge_*.py`、`tests/test_agent_framework_config.py`。
- **数据库**：升级迁移清空 `kb_chunks` / `kb_documents` / `kb_jobs` 中的测试内容；保留 `knowledge_bases` 与 `session_knowledge_bases`；新增 `search_text`、`tokenizer_version` 列及 GIN/版本索引。文档需重新上传。
- **依赖/部署**：新增 Python 依赖 `jieba==0.42.1`，需重新生成 `uv.lock` 与哈希锁定的 `agent-runtime/requirements.txt`；新增可选 TEI/Infinity 容器与模型（`BAAI/bge-reranker-v2-m3`），未配置时检索仍走混合召回。embedding 仍是硬依赖，未配置时维持 503。
- **接口**：`POST /api/knowledge/search` 新增 `candidate_limit`；响应新增 `score_kind`、`exhaustive`、阶段分数字段；`GET /api/knowledge/status` 新增 `lexical_index`。
- **文档**：`docs/operations.md`、`docs/api-reference.md`、`docs/agent-framework.md`。
