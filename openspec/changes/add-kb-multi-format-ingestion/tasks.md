# Tasks

## 1. 依赖与配置

- [x] 1.1 在 `agent-runtime/pyproject.toml` 增加运行时依赖 `pypdf`、`python-docx`、`openpyxl`、`html2text`，在 dev 组增加 `reportlab`；运行 `uv lock` 与 `uv sync`，验证这些包可导入且 `agent-runtime/requirements.txt` 已重新生成（不含 dev 依赖）
- [x] 1.2 在 `framework/config.py` 增加解析限制配置与 `AGENT_KB_*` 环境变量：单文档 20MB、切块 5000、PDF 500 页、每 sheet 2000 行 / 50 列 / 50 sheet、DOCX 20000 块；验证 `Settings.from_env()` 能读取覆盖值且非法值 fail fast
- [x] 1.3 调整上传链路限制：Flask `MAX_CONTENT_LENGTH` 25MB、nginx `client_max_body_size 25m`、`proxy_read_timeout` / `proxy_send_timeout` 300s、gunicorn `--timeout 300`；验证 `docker compose config` 与 nginx/web 构建通过

## 2. 解析器层

- [x] 2.1 新增 `agent-runtime/agent_runtime/knowledge/parsers/`：定义 `ExtractedDocument`、扩展名白名单、解析器注册表与 `extract_document()`；验证白名单格式被路由、未知扩展名返回 `unsupported_file_type`、`.doc`/`.xls` 返回 `legacy_format`
- [x] 2.2 实现 Markdown / 纯文本 / JSON / HTML 解析：UTF-8 与 NUL 检查、JSON 格式校验、HTML 预清洗移除 script/style/iframe/object；验证对应单元测试（非法 JSON、二进制文本、HTML 去脚本）
- [x] 2.3 实现 PDF 解析：逐页抽取并生成 `## 第 N 页`、页数上限、加密/损坏与无文本错误；用 `reportlab` 生成夹具，验证正常页、空文本 PDF、超页数测试
- [x] 2.4 实现 DOCX 解析：按正文顺序处理段落、标题样式、表格，保留标题层级；验证标题/表格、空文档、损坏文件测试
- [x] 2.5 实现 XLSX / CSV / TSV 解析：按 sheet / 行转可读文本、跳过空 sheet、行列与 sheet 上限；验证多 sheet、空表、超行列测试
- [x] 2.6 为各解析器补齐结构信息（页 / sheet / 标题）与错误映射测试，验证失败不会返回 500、错误码符合设计

## 3. 入库集成

- [x] 3.1 重构 `knowledge/ingestion.py`：校验扩展名/大小后再建 `ingesting` 文档，调用 `extract_document`，再切块 / embedding；解析失败标记 `failed` 并保留可读原因，embedding / 切块失败清理部分 chunks；验证 API 成功与失败用例
- [x] 3.2 落地 20MB / 5000 切块限制与 `content_type` 映射，保持 checksum 去重与原始 bytes 保存；验证超大小 413、超切块 400、失败文档无残留 chunks
- [x] 3.3 接入 `unsupported_file_type` / `legacy_format` / `no_text` / `parse_failed` / `chunk_limit` 错误契约；验证每种错误的 HTTP 状态码、error 码与中文 message
- [x] 3.4 用 PDF 与 Excel 文档验证切块 `heading_path` 与 `search_knowledge` 引用包含页 / `Sheet: <名称>`；验证运行时测试或新增引用断言通过
- [x] 3.5 扩展 `tests/test_knowledge_api.py`：用 fake embedding 上传 PDF/DOCX/XLSX/CSV/HTML/JSON/TXT，断言 `ready` / `chunk_count`；验证完整 API 测试集通过

## 4. 前端

- [x] 4.1 更新 `KnowledgeView.vue` 的 `accept` 白名单、支持格式/大小提示与“解析并入库中…”状态；验证 `docker compose build web` 或 `vite build` 通过
- [x] 4.2 前端展示 `no_text` / `parse_failed` / `legacy_format` 等错误原因，并验证上传失败时不误报成功、可重新选择文件

## 5. 文档与部署

- [x] 5.1 更新 `README.md` 与 `docs/agent-framework.md`：支持格式、限制、错误码、环境变量、`docker-compose` / nginx / gunicorn 变更，以及“不做 OCR/音视频/压缩包/邮件/旧版 Office”的边界；验证文档中的命令与实际配置一致
- [x] 5.2 重建并部署 agent/web，确认数据库无需迁移、现有知识库数据保留；在远程依次上传 PDF/DOCX/XLSX/CSV/HTML/JSON/TXT 并验证 `ready` 与引用，验证图片、`.doc`、扫描 PDF、非法 JSON 的 4xx 错误

## 6. 集成验证

- [x] 6.1 运行全量测试（现有 437 个 + 新增解析/API/运行时用例），验证全部通过
- [x] 6.2 从 GitHub 干净克隆 `main` 后重新 `uv sync` 并跑全量测试，验证仓库自包含、迁移可重复
- [x] 6.3 在远程用真实 BGE-M3 做一次 PDF 与 Excel 的知识库问答，验证 `search_knowledge` 引用含页 / sheet，且失败路径不影响平台其他功能
- [x] 6.4 验证回滚步骤：回退 agent 镜像与 nginx/gunicorn 配置后，旧 `.md`/`.txt` 文档仍可检索，已入库的新格式文档仍作为普通切块可用

## Workflow follow-up

- 评审通过后按项目流程归档本 change，并同步 `knowledge-ingestion` 主 spec。
- 后续独立变更再评估 OCR、音视频转写、压缩包、邮件、旧版 `.doc`/`.xls` 与异步入库 worker。
