# Design

## Context

- 现有检索只有一次 SQL：`agent_runtime/knowledge/retrieval.py` 把 query 交给 embedding，按 `KbChunk.embedding.cosine_distance` 排序，`kb_search_min_score` 过滤后取 `top_k`；`kb_chunks` 只有 HNSW 余弦索引，没有词法索引。
- 入库在 `knowledge/ingestion.py` 的 `process_document` 中分批写 `KbChunk`；切块时标题行不进入正文，但 `heading_path` 单独保存，适合并入词法索引与重排输入。
- 配置集中在 `framework/config.py` 的 `Settings` + `_env_*` 解析；`deploy/docker-compose.yml` 需要同时给 `agent-runtime` 与 `kb-worker` 注入知识库环境变量。
- 依赖通过 `uv.lock` 导出带哈希的 `requirements.txt`。本次新增 `jieba==0.42.1`；已在 Python 3.14.10 验证可安装，`cut_for_search` 与 `analyse.extract_tags` 正常。
- Alembic 使用异步 `env.py`，迁移通过 `run_sync` 执行。知识库内容均为测试数据，可在升级时清空，因此迁移不需要回填或重建脚本。
- 测试用 `app.config["EMBEDDING_PROVIDER"]` 注入 `FakeEmbeddingProvider`，并对检索片段的字段集合做精确断言；重排采用同样的 `app.config["RERANK_PROVIDER"]` 注入方式，现有断言需随契约更新。
- 动机与需求见 `proposal.md` 与 `specs/`；本文只记录实现取舍。

## Goals / Non-Goals

**Goals:**

- 用一条可回滚的管线替换单次向量检索：jieba 词法腿 + 向量腿 → RRF → 候选多样性与配额 → 可选 TEI/Infinity 重排/小库穷举重排。
- 让 `/api/knowledge/search` 与 `search_knowledge` 共享同一实现，避免两套排序逻辑漂移。
- 重排是可选增强：未配置时行为可预期，故障时只降级、不阻断检索。
- 用 `tokenizer_version` 防止新旧分词结果混用；用 `/api/knowledge/status` 暴露 stale 切块数。
- 保持权限、参数校验、embedding 503 语义不变；候选数在页面可配置。

**Non-Goals:**

- 不引入 OCR、查询改写/扩展、知识图谱、MMR 或 rerank 训练。
- 不引入 ParadeDB/`pg_bm25`/Elasticsearch 等外部检索系统；全文腿使用 PostgreSQL 内置能力。
- 不接入第三方 rerank API（Cohere/Jina/Voyage）；provider 抽象保留扩展点但不实现。
- 不提供按知识库粒度的 rerank 开关或管理页配置；只做部署级配置与检索页候选数。
- 不保留旧知识库数据、不做回填、不提供 reindex 脚本；升级后重新上传文档。

## Decisions

### 1. 词法切分用 jieba + IDF 选词，而不是二元组

- `knowledge/lexical.py` 暴露 `TOKENIZER_VERSION = "jieba-v1"`、`tokenize_for_index(text)`、`tokenize_for_query(text)`、`build_tsquery(tokens)`。
- 索引侧：对 `f"{heading_path}\n{content}"` 使用 `jieba.cut_for_search`，过滤标点、空白、停用词与单字 token（拉丁/数字要求长度 ≥2），去重后以空格连接。
- 查询侧：用 `jieba.analyse.extract_tags(query, topK=AGENT_KB_QUERY_TOP_TOKENS, withWeight=True)` 选高 IDF 词，再过滤停用词；不足 1 个 token 时回退到 `cut_for_search`。默认最多 32 个 token。
- `build_tsquery` 对 token 做转义后用 `|` 连接，避免 `&`/`|`/`!` 改变查询语义；查询不超长。
- **理由**：二进制组没有 IDF，常见二元组会压过稀有术语；jieba 的 TF-IDF 选词能去掉“如何/什么/我们”等词，分词质量也更好。停用词表内置常见中文功能词与疑问词。
- **备选**：二元组（无依赖但质量上限低）、`pg_jieba`/`zhparser`（需自定义数据库镜像）、`pg_trgm`（对 2 字中文与术语排序弱）。
- **代价**：新增 jieba 依赖，需 `uv lock` 与 `scripts/requirements.sh` 重新导出哈希锁文件；首次分词约 0.2s，按 worker 惰性加载。
- **接口隔离**：`retrieval.py` 只依赖 `tokenize_for_query` 与 `build_tsquery`，将来换分词器只需提升版本并重新入库。

### 2. `search_text` + `tokenizer_version` + GIN 索引

- `KbChunk` 新增：
  - `search_text Text NOT NULL DEFAULT ''`：标题路径 + 正文的 jieba 词法 token。
  - `tokenizer_version Text NOT NULL DEFAULT ''`：写入时的分词器版本。
- 索引：
  - GIN 表达式索引 `to_tsvector('simple', search_text)`。
  - btree 索引 `tokenizer_version`，用于过滤与 stale 统计。
- 入库写切块时同时写 `search_text=tokenize_for_index(f"{heading_path}\n{content}")` 与 `tokenizer_version=CURRENT_TOKENIZER_VERSION`。
- 全文腿查询必须带 `KbChunk.tokenizer_version == CURRENT_TOKENIZER_VERSION`；旧版本切块不参与词法检索，向量腿仍可用。
- **理由**：中文默认 parser 会把整段当成一个 token，必须在写入前切分；版本过滤避免新旧 token 混用导致全文腿静默失效。
- **版本变更策略**：提升 `TOKENIZER_VERSION` 后，旧切块自动退出全文腿；用户重新上传文档即可。`/api/knowledge/status` 的 `stale_chunks` 用于发现未重建数据。
- **备选**：不存版本、依赖全量重建；在测试数据可清空的前提下也可行，但会把“忘了重建”变成静默错误。

### 3. RRF、候选数、配额与穷举重排

- 两腿各取 `candidate_limit`（请求可选，默认 `AGENT_KB_HYBRID_CANDIDATES=20`，限制 1-100；有效值 `max(candidate_limit, top_k)`）。
- 按 `chunk_id` 去重，RRF 分数 `rrf = Σ 1/(k + rank)`，默认 `k=60`。
- **固定分母归一化**：`score = rrf / (2/(k+1))`，单腿 rank-1 最高 0.5，避免“只有一个弱候选就 1.0”。
- **候选多样性配额**（融合后、重排前）：
  - 每文档最多 `AGENT_KB_MAX_CHUNKS_PER_DOCUMENT`（默认 3，0=不限）。
  - 每标题最多 `AGENT_KB_MAX_CHUNKS_PER_HEADING`（默认 2，0=不限）。
  - 内容完全相同的切块按 `sha256(content)` 去重，保留排序最靠前者。
  - 配额导致候选少于 `top_k` 时，用剩余候选按融合顺序补满。
- **小库穷举重排**：`AGENT_KB_EXHAUSTIVE_RERANK_MAX_CHUNKS`（默认 0=关闭）。当阈值 >0、已配置重排、且选中库 `ready` 切块总数 ≤ 阈值时，跳过 top-N 召回，取出全部切块，应用配额/去重后全部送重排；`retrieval.exhaustive=true`。小库因此没有召回上限；大库仍走混合召回。
- **理由**：RRF 只用名次，避免余弦与 `ts_rank_cd` 量纲不可比；固定分母让 `score` 不随候选数量漂移；配额与穷举分别解决“多样性”和“小库召回上限”。
- **备选**：加权分数融合（需要调权重）、MMR（需要额外计算，暂不做）、只靠候选数调大（无法解决单文档占满）。

### 4. 重排通过 TEI / Infinity `/rerank`，输入带上下文

- 新增 `knowledge/rerank.py`：
  - `RerankProvider` 协议：`async rerank(query: str, documents: list[str]) -> list[float]`。
  - `TEIRerankProvider`：`POST {base_url}/rerank`，请求体 `{model, query, texts, raw_scores: false}`；兼容 `[{index, score}]` 与 `{results: [...]}`；任何异常/超时/长度不符抛 `RerankUnavailable`，错误信息不含 URL/密钥。
  - `get_reranker(app_config, settings)`：测试注入 `app.config["RERANK_PROVIDER"]` 优先；`AGENT_RERANK_BASE_URL` 为空返回 `None`。
  - `InfinityRerankProvider`：`POST {base_url}/rerank`，请求体 `{model, query, documents, top_n}`，解析 `results[].relevance_score`；同一模型下与 TEI 排序语义一致。
  - `AGENT_RERANK_PROVIDER`：`tei`（默认）或 `infinity`；`get_reranker` 按配置返回对应 provider。
- 重排输入：`f"文档：{filename}\n章节：{heading_path}\n{content}"`（无标题时省略章节行）。
- 重排候选数由 `candidate_limit` 控制，不再单独设置 `AGENT_RERANK_TOP_N`。
- 重排后按 `AGENT_RERANK_MIN_SCORE`（默认 0.0，0=不过滤）丢弃低分片段；全部丢弃时返回空 200。
- **理由**：TEI/Infinity 都是自托管、无外发；带文件名/标题能显著改善“这段到底属于哪个主题”的判断。

### 5. 重排故障降级为融合结果

- 重排未配置：跳过，`retrieval.rerank="disabled"`。
- 重排调用失败/超时：捕获 `RerankUnavailable`，记录 warning，返回融合结果，`retrieval.rerank="unavailable"`，HTTP 仍 200。
- 穷举模式下重排失败：同样降级为全量切块的融合/配额结果，不返回 5xx。
- 只有 embedding 不可用仍返回 503，因为向量腿是混合召回的必要输入；本次不把“仅词法检索”作为降级路径。
- **理由**：重排是质量增强而非正确性依赖；降级保证页面与聊天工具在重排服务故障时仍可用。

### 6. 分数字段与响应契约

每个片段：

- `score`：最终排序分，0-1。重排生效时为 sigmoid 重排分数；混合召回无重排时为固定分母归一化 RRF；仅向量时为余弦相似度。
- `vector_score`：余弦相似度，0-1，未进入向量腿时为 `null`。
- `lexical_score`：`ts_rank_cd(...,32)` 的 0-1 分数，未进入全文腿时为 `null`。
- `rerank_score`：重排分数，0-1，未重排时为 `null`。

顶层 `retrieval`：`{"mode": "hybrid_rerank"|"hybrid"|"vector_rerank"|"vector", "rerank": "applied"|"disabled"|"unavailable", "score_kind": "rerank"|"rrf"|"cosine", "exhaustive": bool, "candidates": int}`。

- **理由**：保留 `score` 作为唯一排序依据；`score_kind` 让前端与调用方知道该数字是重排分、RRF 排序分还是余弦相似度，避免把“排序分”误读为概率。
- **代价**：`score` 语义从“余弦相似度”变为“最终排序分”，属于契约上的 **BREAKING（语义）**，需同步 UI 文案与文档。

### 7. 配置默认值与部署方式

| 变量 | 默认 | 说明 |
|---|---|---|
| `AGENT_KB_HYBRID_ENABLED` | `true` | 关闭后仅使用向量腿；重排若已配置仍生效 |
| `AGENT_KB_HYBRID_CANDIDATES` | `20` | 每腿候选数默认值，限制 1-100；请求 `candidate_limit` 可覆盖 |
| `AGENT_KB_RRF_K` | `60` | RRF 常数，≥1 |
| `AGENT_KB_QUERY_TOP_TOKENS` | `32` | 查询侧 IDF 选词上限，限制 1-64 |
| `AGENT_KB_MAX_CHUNKS_PER_DOCUMENT` | `3` | 每文档候选配额，0=不限 |
| `AGENT_KB_MAX_CHUNKS_PER_HEADING` | `2` | 每标题候选配额，0=不限 |
| `AGENT_KB_EXHAUSTIVE_RERANK_MAX_CHUNKS` | `0` | 小库穷举重排阈值，0=关闭 |
| `AGENT_RERANK_PROVIDER` | `tei` | `tei` 或 `infinity`；同一模型下排序效果一致 |
| `AGENT_RERANK_BASE_URL` | 空 | 为空表示不重排；TEI `http://rerank:80` / Infinity `http://infinity:7997` |
| `AGENT_RERANK_MODEL` | `BAAI/bge-reranker-v2-m3` | 重排模型名 |
| `AGENT_RERANK_TIMEOUT` | `15` | 单次重排超时（秒），≥1 |
| `AGENT_RERANK_MIN_SCORE` | `0.0` | 重排最低分数，0=不过滤 |

- `deploy/docker-compose.embedding.yml` 增加 TEI `rerank` 服务：固定小版本镜像、模型卷、不发布宿主机端口、GPU reservation；`deploy/docker-compose.infinity.yml` 增加可选的 Infinity 服务（arm64/CPU 可跑）；`agent-runtime` 与 `kb-worker` 都注入上述变量。
- `deploy/.env.example` 增加示例；未启用 rerank 时留空。
- 受限网络下 TEI/Infinity 首次启动需要拉取模型；由运维预先准备网络/模型卷，拉取失败时重排降级，不影响启动。

### 8. 迁移：清空知识库内容，不做回填

新增 Alembic 迁移：

1. `TRUNCATE kb_chunks, kb_documents, kb_jobs RESTART IDENTITY`（保留 `knowledge_bases` 与 `session_knowledge_bases`）。
2. `ALTER TABLE kb_chunks ADD COLUMN search_text TEXT NOT NULL DEFAULT ''`。
3. `ALTER TABLE kb_chunks ADD COLUMN tokenizer_version TEXT NOT NULL DEFAULT ''`。
4. 创建 GIN 表达式索引与 `tokenizer_version` btree 索引。
5. downgrade 删除索引与两列。

- 空表建索引瞬间完成，不需要 `CONCURRENTLY`，也没有回填或 reindex 脚本。
- **升级顺序**：先停旧 `agent-runtime` / `kb-worker`，再跑迁移，避免旧 worker 在窗口内插入没有 `search_text` / version 的切块；测试环境也可 `docker compose down -v` 后全新启动。
- **代价**：知识库文档与切块全部丢失，需要重新上传；这是本项目测试数据可接受的取舍，不适用于有真实数据的生产库。

### 9. 前端展示

- `KnowledgeView.vue`：
  - `top_k` 旁增加“候选数”输入（1-100，默认 20）。
  - 结果徽标按 `retrieval.score_kind` 显示“相关度”（rerank/cosine）或“排序分”（rrf）。
  - 结果区展示 `retrieval.mode` 可读文案；`exhaustive=true` 时提示“全量重排”。
  - `retrieval.rerank === "unavailable"` 时显示“重排服务暂不可用，已返回融合检索结果”。
- 抽取 `web-console/src/knowledgeDisplay.js`（`formatScore`、`retrievalModeLabel`、`scoreLabel`），便于单测。
- `api/knowledge.js` 的检索请求增加 `candidate_limit`。
- 聊天引用文案 `format_citations` 的“相似度”改为“相关度”。

## Risks / Trade-offs

- **jieba 依赖与构建成本** → 固定 `0.42.1`，已在 Python 3.14.10 验证；需重新生成 `uv.lock` 与哈希锁文件，镜像构建需能访问 PyPI。
- **破坏性迁移** → 只清空知识库内容表，保留库定义；升级前先停旧 worker；测试环境可 `down -v`。生产库不适用。
- **tokenizer 版本升级后旧切块退出全文腿** → `/api/knowledge/status` 的 `stale_chunks` 可见；重新上传文档即可，不做兼容回填。
- **重排资源与延迟** → 候选数上限 100、超时 15s、失败降级；TEI 与 Ollama 争 GPU 时可能变慢，CPU 模式秒级延迟。
- **Infinity 的 arm64/CPU 支持** → 镜像有 arm64 变体，CPU 实测 20 个候选约 1.2s；同一模型排序效果与 TEI 一致，只影响延迟/吞吐。
- **小库穷举重排的成本** → 默认关闭；开启后耗时与切块数成正比，建议只在 GPU 且小库时启用。
- **配额可能挤掉同文档的相关片段** → 软配额 + 补满机制；默认每文档 3、每标题 2，可按库调整或设 0 关闭。
- **默认开启混合检索的回归风险** → 没有离线评测集；建议升级后先观察，必要时临时 `AGENT_KB_HYBRID_ENABLED=false`。
- **残余词法质量** → jieba 的 IDF 是通用语料，不是知识库语料；领域术语可能需要自定义词典，仍不是 BM25。
- **`score` 语义变化** → `score_kind` + UI 文案 + 文档同步；变更说明标注为语义 breaking。
- **embedding 仍是硬依赖** → 未配置时维持 503；不引入纯词法降级。
- **其他** → `search_text` 重复存储正文；文件名未进入词法索引；HNSW + `kb_id IN` 过滤的召回问题是既有的。

## Migration Plan

1. 停旧 `agent-runtime` / `kb-worker`（避免窗口内写入旧格式切块）。
2. 跑 `migrate-agent-runtime`：清空 `kb_chunks` / `kb_documents` / `kb_jobs`，新增 `search_text` / `tokenizer_version` 与索引。
3. 启动新服务，重新上传知识库文档；`/api/knowledge/status` 确认 `stale_chunks=0`。
4. 先只启用混合检索（`AGENT_RERANK_BASE_URL` 留空）观察；再启动 TEI 或 Infinity 服务并设置地址，按需设置 `AGENT_RERANK_MIN_SCORE` 与穷举阈值。
5. 回滚：`AGENT_KB_HYBRID_ENABLED=false`、清空 `AGENT_RERANK_BASE_URL` 即退回向量检索；数据已清空，必要时 Alembic downgrade 删除新列；也可以 `docker compose down -v` 全新开始。
6. 未来换分词器：提升 `TOKENIZER_VERSION`，重新上传文档或重建切块；`stale_chunks` 用于发现遗漏。
