# Tasks

并行实施建议：组 1、组 2 是基础，需先完成；组 3（后端检索）、组 4（前端）、组 5（部署/文档）在响应契约与环境变量名确定后可以并行；组 6 在全部完成后统一验证。组 3 内部按 3.1 → 3.3 → 3.4/3.5 的文件依赖顺序执行，3.2 可与 3.1 并行。

## 1. 依赖、词法、配置与模型

- [x] 1.1 在 `agent-runtime/pyproject.toml` 添加 `jieba==0.42.1`，运行 `uv lock` 与 `bash scripts/requirements.sh` 重新生成锁文件；验证 `uv run python -c "import jieba; print(jieba.__version__, jieba.lcut('退款政策'))"` 在 Python 3.14 下输出 `0.42.1` 且分词正常。
- [x] 1.2 新增 `agent-runtime/agent_runtime/knowledge/lexical.py`：`TOKENIZER_VERSION="jieba-v1"`、`tokenize_for_index(text)`（`cut_for_search`、停用词/标点/单字过滤、去重）、`tokenize_for_query(text)`（`analyse.extract_tags` IDF 选词、回退 `cut_for_search`、token 上限）、`build_tsquery(tokens)`（转义、`|` 连接）；新增 `tests/test_knowledge_lexical.py` 覆盖中文、英文、中英混排、停用词、长短查询与空输入，运行 `uv run pytest tests/test_knowledge_lexical.py -q` 通过。
- [x] 1.3 在 `agent-runtime/agent_runtime/framework/config.py` 增加 `kb_hybrid_enabled`、`kb_hybrid_candidates`、`kb_rrf_k`、`kb_query_top_tokens`、`kb_max_chunks_per_document`、`kb_max_chunks_per_heading`、`kb_exhaustive_rerank_max_chunks`、`rerank_base_url`、`rerank_model`、`rerank_timeout`、`rerank_min_score` 字段与 `_env_*` 解析、范围钳制（候选 1-100、query tokens 1-64、配额 ≥0、阈值 ≥0、rrf_k ≥1、timeout ≥1、min_score 0-1）；在 `tests/test_agent_framework_config.py` 断默认值与越界钳制，运行该测试通过。
- [x] 1.4 在 `agent-runtime/agent_runtime/knowledge/models.py` 为 `KbChunk` 增加 `search_text`、`tokenizer_version` 列与 GIN 表达式索引、`tokenizer_version` btree 索引；运行 `uv run python -c "from agent_runtime.knowledge.models import KbChunk; assert {'search_text','tokenizer_version'} <= set(KbChunk.__table__.c)"` 并确认索引存在。

## 2. 迁移（清空知识库内容）

- [x] 2.1 新增 Alembic 迁移（`agent-runtime/agent_runtime/alembic/versions/`）：`TRUNCATE kb_chunks, kb_documents, kb_jobs RESTART IDENTITY`，新增 `search_text`、`tokenizer_version` 列与 GIN/btree 索引，保留 `knowledge_bases` 与 `session_knowledge_bases`；downgrade 删除索引与列。新增 `tests/test_knowledge_migration.py`：预置知识库文档/切块后执行 upgrade，断言三张内容表为空、`knowledge_bases` 保留、列与索引存在，再 downgrade/upgrade 验证可逆，运行通过。
- [x] 2.2 在 `deploy/docker-compose.yml` 的迁移服务说明中补充“先停旧 agent-runtime/kb-worker”的升级顺序；运行 `cd deploy && docker compose config` 校验通过。

## 3. 入库与检索管线

- [x] 3.1 在 `agent-runtime/agent_runtime/knowledge/ingestion.py` 写切块时保存 `search_text=tokenize_for_index(f"{heading_path}\n{content}")` 与 `tokenizer_version=TOKENIZER_VERSION`；在 `tests/test_knowledge_api.py` 上传文档后查询 `kb_chunks`，断言两列非空/等于当前版本且 `search_text` 包含标题与正文 token，运行通过。
- [x] 3.2 新增 `agent-runtime/agent_runtime/knowledge/rerank.py`：`RerankProvider` 协议、`TEIRerankProvider`（兼容两种响应）、`RerankUnavailable`、`get_reranker`（测试注入优先）、重排输入构造（文件名/标题/正文）与 `rerank_min_score` 过滤；新增 `tests/test_knowledge_rerank.py` 覆盖两种响应、超时/5xx/长度不符、未配置、输入上下文与阈值过滤，运行通过。
- [x] 3.3 重构 `agent-runtime/agent_runtime/knowledge/retrieval.py`：向量腿 + 全文腿（版本过滤）、`rrf_fuse` 固定分母归一化、每文档/每标题配额与内容 hash 去重、补满机制、`candidate_limit`、穷举重排、可选重排、降级；新增 `tests/test_knowledge_retrieval.py` 覆盖两腿去重、单腿、无 token、配额、补满、穷举/超阈值/未配置重排、单腿单候选不超过 0.5、降级与关闭混合，运行通过。
- [x] 3.4 更新 `agent-runtime/agent_runtime/knowledge/api.py`：`SearchBody` 增加 `candidate_limit`（1-100）、响应增加可空阶段分数与 `retrieval {mode,rerank,score_kind,exhaustive,candidates}`；`GET /api/knowledge/status` 增加 best-effort `lexical_index {tokenizer_version,stale_chunks}`；更新 `tests/test_knowledge_api.py` 的字段集合、参数校验、四种 mode、三种 rerank、三种 score_kind、exhaustive 与状态接口断言，运行通过。
- [x] 3.5 更新 `agent-runtime/agent_runtime/knowledge/tool.py`：把 reranker 传入检索、`format_citations` 文案改为“相关度”、`Observation.meta` 带 `retrieval`；更新 `tests/test_knowledge_runtime.py` 断言引用包含“相关度”、重排不可用仍返回片段、重排阈值过滤全部时返回“没有找到相关内容”，运行通过。
- [x] 3.6 新增 `InfinityRerankProvider` 与 `AGENT_RERANK_PROVIDER`（`tei`/`infinity`）选择；`tests/test_knowledge_rerank.py` 覆盖两种 provider 的请求/响应与错误路径，`tests/test_agent_framework_config.py` 覆盖默认值/自定义/非法值；运行相关测试通过，并用本地 Infinity 容器验证真实分数。

## 4. 前端

- [x] 4.1 抽取 `web-console/src/knowledgeDisplay.js`（`formatScore`、`retrievalModeLabel(mode)`、`scoreLabel(scoreKind)`、`exhaustiveLabel`）并新增 `knowledgeDisplay.spec.js` 覆盖四种 mode、三种 score_kind、穷举与降级文案，运行 `cd web-console && npx vitest run src/knowledgeDisplay.spec.js` 通过。
- [x] 4.2 更新 `KnowledgeView.vue`：`top_k` 旁增加“候选数”输入（1-100，默认 20）与校验；结果徽标按 `score_kind` 显示“相关度/排序分”；展示检索模式、候选数、`exhaustive` 与 `rerank=unavailable` 提示；运行 `cd web-console && npm run build` 通过。
- [x] 4.3 更新 `web-console/src/api/knowledge.js`：`searchKnowledge` 增加 `candidate_limit`，注释返回形状（`retrieval`、阶段分数）；新增/更新 `api/knowledge.spec.js` 断言请求体包含 `candidate_limit`，运行 `cd web-console && npx vitest run src/api/knowledge.spec.js` 通过。

## 5. 部署与文档

- [x] 5.1 在 `deploy/docker-compose.embedding.yml` 增加 `rerank` 服务（固定 TEI 小版本、模型卷、GPU reservation、不发布宿主机端口），在 `deploy/docker-compose.yml` 的 `agent-runtime` 与 `kb-worker` 两处注入 12 个新变量，在 `deploy/.env.example` 增加示例；运行 `cd deploy && docker compose -f docker-compose.yml -f docker-compose.embedding.yml config` 通过。
- [x] 5.2 更新 `docs/operations.md`：环境变量表新增 12 个变量、embedding 章节增加 rerank 服务启动/模型准备/CPU 备选、升级清空知识库内容与停旧 worker 的顺序、`/api/knowledge/status` 的 `lexical_index` 说明，并修订「已知限制」中“没有 rerank、混合检索”的表述；核对命令与服务名一致。
- [x] 5.3 更新 `docs/api-reference.md` 的 `/api/knowledge/search` 行与 `docs/agent-framework.md` 的检索章节：说明 `candidate_limit`、混合召回/配额/穷举、`retrieval` 元信息、阶段分数与重排降级；确认字段名与实现一致。
- [x] 5.4 新增 `deploy/docker-compose.infinity.yml`，在 `deploy/docker-compose.yml` 的 `agent-runtime`/`kb-worker` 注入 `AGENT_RERANK_PROVIDER`，更新 `.env.example`、`docs/operations.md`、`docs/agent-framework.md`；运行 `docker compose -f docker-compose.yml -f docker-compose.infinity.yml config` 通过。

## 6. 集成验证

- [x] 6.1 运行 `uv run pytest tests/test_knowledge_*.py tests/test_agent_framework_config.py -q`，确认权限、参数校验、embedding 503 与全部新增用例通过。
- [x] 6.2 运行 `uv run ruff check agent-runtime tests` 与 `uv run mypy agent-runtime/agent_runtime`，确认无新增错误。
- [x] 6.3 手工冒烟：停旧服务后 `cd deploy && docker compose -f docker-compose.yml -f docker-compose.embedding.yml up -d --build`；重新上传文档，分别用默认候选、`candidate_limit=1`、`candidate_limit=100` 检索，确认 `retrieval` 元信息、配额、`score_kind` 与页面文案；停止 `rerank` 容器后确认降级为 `hybrid` + `rerank=unavailable`；设置穷举阈值后确认 `exhaustive=true`。（已完成本机浏览器冒烟：候选数 1/100、空结果、重排降级/恢复、穷举与页面文案；部署机复核可选。）
- [x] 6.4 运行 `cd web-console && npm test` 与 `npm run build`，确认前端测试与构建通过。

## Workflow follow-up

- 实现完成并通过评审后，按项目流程归档本变更。
