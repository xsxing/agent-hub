# Proposal

## Why

知识库目前只正式支持 `.md` / `.txt`，而用户的实际资料大量是 PDF、Word、Excel、HTML 和 JSON。不能上传这些格式，知识库只能当纯文本笔记用，无法覆盖真实的文档问答场景。

## What Changes

- 新增统一的文档抽取层：按扩展名选择解析器，把文件转成带章节标记的 Markdown 风格文本，再复用现有切块 / embedding / pgvector 检索链路。
- 正式支持：
  - `.pdf`（仅文本层；不做 OCR）
  - `.docx`（Word 段落、标题样式、表格）
  - `.md` / `.markdown`
  - `.xlsx`、`.csv`、`.tsv`（表格转成按 sheet / 行组织的文本）
  - `.html` / `.htm`（转 Markdown，去除脚本和样式）
  - `.json`
  - `.txt`、`.log` 以及常见代码 / 配置纯文本扩展名
- 为引用保留结构信息：PDF 页、Word 标题、Excel sheet、HTML 标题在切块 `heading_path` 中保留（如 `第 3 页`、`Sheet: 退款规则`）。
- 新增明确的错误码：`unsupported_file_type`、`no_text`、`parse_failed`、`legacy_format`，用于图片、扫描版 PDF、损坏文件、旧版 `.doc` / `.xls` 等场景。
- 提高单文档上限并同步调整超时：单文档 20MB、单文档最多 5000 个切块；nginx 请求体 25m、代理读超时 300s、gunicorn 超时 300s。
- 前端知识库上传框更新可接受格式与提示；文档状态、错误原因继续展示在文档列表。
- 新增依赖：`pypdf`、`python-docx`、`openpyxl`、`html2text`；测试额外使用 `reportlab` 生成 PDF 夹具。
- **BREAKING**：非白名单扩展名不再“按 UTF-8 文本直接接收”，而是返回 400 `unsupported_file_type`；旧版 `.doc` / `.xls` 返回 400 `legacy_format`，提示另存为 `.docx` / `.xlsx`。
- 不做数据库迁移：`kb_documents.content` 已经按 `bytea` 保存原始文件，新增的是解析层。

**不做**：图片 / 扫描件 OCR、音频 / 视频转写、压缩包自动解包、邮件（`.eml` / `.msg`）、旧版 `.doc` / `.xls`、ODT / ODS / ODP、异步入库 worker（作为后续独立变更）。

## Capabilities

### New Capabilities

- `knowledge-ingestion`: 知识库文档格式白名单、各格式文本抽取、页 / sheet / 标题等结构信息、大小与切块限制，以及不支持格式和解析失败的错误契约。

### Modified Capabilities

（无。现有 `resume-suggested-actions` 与本变更无关；知识库检索行为不变。）

## Impact

- 代码：`agent-runtime/agent_runtime/knowledge/` 新增解析器与格式检测；`ingestion.py` 改为“抽取文本后入库”；`framework/config.py` 新增格式 / 解析限制；`app.py` 的 `MAX_CONTENT_LENGTH` 调整。
- 依赖：`agent-runtime/pyproject.toml`、`agent-runtime/requirements.txt`、`uv.lock` 新增解析库；agent 镜像体积增加（`python-docx` 依赖 `lxml`）。
- 部署：`gateway/nginx/default.conf.template` 的请求体与超时；`agent-runtime/Dockerfile` 的 gunicorn `--timeout`；compose 的 `AGENT_KB_MAX_DOCUMENT_BYTES` / `AGENT_KB_MAX_CHUNKS` 默认值。
- API：`POST /api/knowledge/bases/<id>/documents` 接受新格式；新增错误码；成功响应结构不变。
- 前端：`KnowledgeView.vue` 的 `accept` 列表、格式提示与错误展示。
- 数据：无 schema 迁移；现有知识库 / 文档 / 切块数据保留。
- 测试：新增各格式解析、API 上传、错误契约、结构元数据测试；现有 437 个用例保持通过。
- 兼容性：旧 `.md` / `.txt` 行为不变；未列入白名单的文本扩展名从“接受”变为 400（已标记 BREAKING）。
