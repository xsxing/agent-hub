# Design

## Context

当前 `knowledge/ingestion.py` 只做一件事：按 UTF-8 解码上传内容，然后切块、embedding、写 `kb_chunks`。`kb_documents.content` 已按 `bytea` 保存原始文件，`kb_chunks.heading_path` 已能承载标题路径；检索、会话绑定、引用链路不需要改。当前限制是 2MB / 2000 切块，nginx 12m、代理读超时 120s，gunicorn 120s，前端只允许 `.md/.txt`。动机和外部行为见 `proposal.md` 与 `specs/knowledge-ingestion/spec.md`。

## Goals / Non-Goals

**Goals:**

- 用统一的“文件 -> 结构化文本”抽取层替换当前 UTF-8 直读，后续切块 / embedding / 检索保持不变。
- 支持 PDF（文本层）、DOCX、Markdown、XLSX、CSV/TSV、HTML、JSON、纯文本与代码/配置文件。
- 把页、sheet、标题保留到 `heading_path`，让引用能定位到原文件位置。
- 对不支持格式、旧版格式、扫描版 PDF、损坏文件给出可读 4xx 错误，不产生 500。
- 用明确的文件大小、页/行/列/块数和切块上限约束同步解析的资源消耗。

**Non-Goals:**

- OCR、音频/视频转写、压缩包解包、邮件解析、ODT/ODS/ODP、旧版 `.doc`/`.xls`。
- 异步入库 worker；本次仍同步入库，靠上限与超时控制。
- 改变检索、引用格式、权限、会话绑定或数据库结构。
- 前端整体重做；只更新上传格式、提示和错误展示。

## Decisions

### 1. 统一抽取契约，复用现有切块

新增 `extract_document(filename, data, settings) -> ExtractedDocument`，返回 `text`（Markdown 风格）、`content_type`、`format`。`ingest_document` 只负责：校验扩展名/大小 -> 建 `ingesting` 文档 -> 调用抽取 -> `chunk_text` -> embedding -> 写 chunks。

- 各格式都用合成标题表达结构：PDF 页用 `## 第 N 页`，Excel 用 `## Sheet: <名称>`，DOCX/HTML 用 `#`/`##` 标题，CSV/TSV 用 `## CSV`/`## TSV`，JSON 用 `## JSON`。
- **替代方案**：每种格式单独切块。放弃，原因是重复实现、引用格式不一致、后续加格式成本高。

### 2. 扩展名白名单，不做 MIME 猜测

按扩展名选择解析器，白名单：

```
.pdf
.docx
.md .markdown
.xlsx
.csv .tsv
.html .htm
.json
.txt .log .yaml .yml .xml .ini .conf .toml
.py .js .ts .jsx .tsx .java .go .rs .c .h .cpp .hpp .cs .php .rb .sh .sql .css .scss .vue
```

- `.doc` / `.xls` 明确返回 `legacy_format`，提示另存为 `.docx` / `.xlsx`。
- 图片 / 音视频 / 压缩包 / 邮件 / 未知扩展名返回 `unsupported_file_type`。
- **替代方案**：按 MIME sniffing 决定。放弃，MIME 常被浏览器/网关改写，且 Office/PDF 容器识别需要额外依赖；扩展名 + 解析器校验更可预测。

### 3. 解析库选择

| 格式 | 选择 | 理由 / 放弃的方案 |
|---|---|---|
| PDF | `pypdf` | 纯 Python、无系统依赖；`pdfminer.six` 文本质量更好但更重，LibreOffice 过重 |
| DOCX | `python-docx` | 只读 docx，忽略宏；`antiword`/LibreOffice 可读 `.doc` 但引入系统包或容器，v1 不做 |
| XLSX | `openpyxl`（`read_only=True`） | 支持多 sheet、按需读取；`pandas` 依赖过重 |
| CSV/TSV | 标准库 `csv` | 无额外依赖；方言按扩展名选择 |
| HTML | 标准库 `HTMLParser` 预清洗 + `html2text` | 先移除 script/style/iframe/object/noscript，再转 Markdown；不引入 `lxml` 二进制 |
| JSON | 标准库 `json` | 校验后 `indent=2` 输出 |
| 纯文本 | 标准库 UTF-8 解码 | NUL/解码失败视为二进制 |

测试用 `reportlab`（dev 依赖）生成 PDF 夹具；DOCX/XLSX 用运行时库生成。

### 4. 各格式抽取规则

- **PDF**：逐页 `extract_text()`；空页跳过；每页加 `## 第 N 页`；最多 500 页。所有页都无文本 -> `no_text`；加密/损坏 -> `parse_failed`。
- **DOCX**：按正文顺序遍历段落与表格；`Title`/`Heading 1-6` 转对应 `#` 层级；表格转 Markdown 行（`| a | b |`）。最多 20000 个段落/表格块；无正文 -> `no_text`。
- **XLSX**：每个非空 sheet 加 `## Sheet: <名称>`，行转 `| cell | cell |`；最多 50 个 sheet、每 sheet 2000 行、50 列；全空 -> `no_text`。
- **CSV/TSV**：用 `csv.reader`；首行不是标题也按数据行处理；行转 `|` 分隔；最多 2000 行、50 列；全空 -> `no_text`。
- **HTML**：预清洗移除 `script/style/iframe/object/noscript/template`，`html2text` 设置 `body_width=0`、忽略图片/链接；无正文 -> `no_text`。
- **JSON**：`json.loads`，`json.dumps(ensure_ascii=False, indent=2)`；解析失败 -> `parse_failed`；空对象仍作为文本入库。
- **纯文本/代码**：UTF-8 解码，拒绝 NUL 字节；空内容 -> `no_text`。

### 5. 解析、入库顺序与失败状态

```
校验大小 / 扩展名（不建文档，直接 4xx）
      ↓
按 checksum 去重（ready 直接返回；failed 删除重试）
      ↓
创建 ingesting 文档
      ↓
extract_document -> 失败则标记 failed 并返回 4xx
      ↓
chunk_text -> embedding -> 写 chunks -> ready
      ↓
任一步失败：清理该文档 chunks，标记 failed，返回 4xx/503
```

- 不支持格式 / 旧版格式 / 超大小在创建文档前拒绝，不留下记录。
- 支持格式但无文本 / 解析失败 / 切块超限 / embedding 失败：文档保留为 `failed`，`error` 存可读原因，前端可看到并重试。
- **替代方案**：解析前不建文档。放弃，用户看不到失败原因；现有文档列表需要状态。

### 6. 限制与超时

| 配置 | 新默认 | 说明 |
|---|---|---|
| `AGENT_KB_MAX_DOCUMENT_BYTES` | 20MB | 单文件上限；nginx / Flask 同步调整 |
| `AGENT_KB_MAX_CHUNKS` | 5000 | 单文档切块上限 |
| `AGENT_KB_PDF_MAX_PAGES` | 500 | PDF 页数上限 |
| `AGENT_KB_SHEET_MAX_ROWS` | 2000 | 每 sheet / 表格行数 |
| `AGENT_KB_SHEET_MAX_COLS` | 50 | 每行最多列数 |
| `AGENT_KB_MAX_SHEETS` | 50 | 单工作簿 sheet 数 |
| `AGENT_KB_DOCX_MAX_BLOCKS` | 20000 | Word 段落/表格块上限 |

- nginx `client_max_body_size` 25m，`proxy_read_timeout` / `proxy_send_timeout` 300s。
- Flask `MAX_CONTENT_LENGTH` 25MB。
- gunicorn `--timeout 300`；首次 embedding 冷启动可能几十秒，5000 切块批量 embedding 仍在 300s 内。
- **取舍**：同步入库会占用一个 gunicorn worker 较长时间；这是 v1 可接受的上限。大文件/批量上传后续用独立 worker 解决，不在本次范围。

### 7. 错误契约

| 场景 | HTTP | error |
|---|---|---|
| 图片 / 音视频 / 压缩包 / 邮件 / 未知扩展名 | 400 | `unsupported_file_type` |
| `.doc` / `.xls` | 400 | `legacy_format` |
| 支持格式但无文本（扫描 PDF、空 docx） | 400 | `no_text` |
| 损坏 / 加密 / 无法解析 | 400 | `parse_failed` |
| 超过 20MB | 413 | `payload_too_large` |
| 切块超过 5000 | 400 | `chunk_limit` |
| embedding 未配置 / 不可达 | 503 | `embedding_not_configured` / `embedding_unavailable` |

解析器的内部异常统一转成 `parse_failed`，不把堆栈、库名或文件路径返回给客户端；日志可记录可读原因。

### 8. 结构信息与引用

- `heading_path` 直接沿用现有字段：PDF -> `第 N 页`；Excel -> `Sheet: <名称>`；DOCX/HTML -> `标题 > 子标题`；CSV/TSV -> `CSV` / `TSV`；JSON -> `JSON`。
- `chunk_metadata` 增加 `format`（调试用）；不新增数据库列。
- `search_knowledge` 的引用格式不变，仍然输出 `[n] 《文件名》§heading（片段，相似度）`，只是 heading 现在可能是页或 sheet。

### 9. 前端与 API

- `KnowledgeView.vue` 的 `accept` 扩展为白名单；上传区显示“支持 PDF/DOCX/Markdown/XLSX/CSV/TSV/HTML/JSON/纯文本，单文件 ≤20MB；扫描 PDF 需先 OCR”。
- 上传按钮文案在请求期间为“解析并入库中…”，错误直接展示后端 `message`。
- API 路径、multipart 字段、成功响应结构不变；`GET /api/knowledge/status` 不变。
- 文档列表继续展示 `status` / `chunk_count` / `error`。

### 10. 测试策略

- 解析器单测：每种格式一个正例；PDF 页标题、DOCX 标题/表格、XLSX 多 sheet、CSV/TSV 行、HTML 去脚本、JSON 格式化、文本/代码。
- 负例：图片、`.doc`/`.xls`、扫描/空 PDF、损坏 PDF、非法 JSON、空 DOCX、超页/超行/超列、切块超限、非 UTF-8。
- API 测试：用 fake embedding 上传每种格式，断言 `ready` / `chunk_count`；断言错误码；断言失败文档 `failed` 且无 chunks。
- 运行时测试：PDF/Excel 片段检索的引用包含页 / sheet。
- 回归：现有 437 个用例保持通过；前端 `vite build` 通过。

## Risks / Trade-offs

- [pypdf 对复杂排版/多栏/表格 PDF 文本质量有限] → 页级标题保留可定位；扫描/空 PDF 明确 `no_text`；后续可换 `pdfminer.six` 或 OCR，不影响上层契约。
- [DOCX 只支持 `.docx`，旧 `.doc` 用户会碰壁] → 明确 `legacy_format` 并提示另存；后续再评估 LibreOffice/antiword。
- [大 Excel / 大量行导致内存或切块膨胀] → `read_only=True`、sheet/行/列/切块上限；超限 400 并提示拆分。
- [同步解析 + embedding 可能接近 300s] → 限制 20MB/5000 切块；监控慢请求；后续独立异步 worker。
- [扩展名伪造 / 二进制伪装文本] → 解析器校验 + UTF-8/NUL 检查 + `parse_failed`；不执行宏/脚本/外部请求。
- [新增解析库增大镜像] → `python-docx` 引入 `lxml`；可接受；后续可评估按需安装或独立解析服务。
- [扫描 PDF 用户以为能入库] → 前端提示“扫描件需先 OCR”；后端 `no_text` 明确说明。
- [同内容不同文件名按 checksum 去重] → 沿用现有行为；如需保留多文件名，后续扩展。

## Migration Plan

1. 增加运行时依赖并重新生成 `agent-runtime/requirements.txt` / `uv.lock`；重建 agent 镜像。
2. 更新 `kb_max_document_bytes`、`kb_max_chunks` 与新增解析限制的默认值/环境变量。
3. 调整 nginx 请求体 25m、代理超时 300s；调整 Flask `MAX_CONTENT_LENGTH` 25MB；调整 gunicorn `--timeout 300`。
4. 无数据库迁移；现有 `kb_documents` / `kb_chunks` / 知识库数据保留。
5. 部署后冒烟：依次上传 PDF、DOCX、XLSX、CSV、HTML、JSON、TXT，确认 `ready` 与引用；再验证图片、`.doc`、扫描 PDF、非法 JSON 的错误码。
6. 回滚：回退 agent 镜像与 nginx/gunicorn 配置即可；已入库的旧格式文档仍是普通切块，不受影响。
