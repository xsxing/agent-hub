# knowledge-ingestion Specification

## Purpose

让知识库接受常见文档、表格与文本格式，并在检索引用中保留页、sheet、标题等结构信息，使用户的 PDF、Word、Excel、HTML、JSON 资料可以直接参与 RAG。

## Requirements

### Requirement: 支持常见文档与表格格式

知识库 SHALL 接受 PDF（文本层）、DOCX、Markdown、XLSX、CSV、TSV、HTML、JSON、纯文本与常见代码/配置文件，并在入库成功后生成可检索切块。

#### Scenario: 上传 PDF

- **WHEN** 用户上传一个含文本层的 `.pdf`
- **THEN** 系统解析文本、生成切块并将文档状态置为 `ready`

#### Scenario: 上传 Word 与表格

- **WHEN** 用户上传一个 `.docx`、`.xlsx`、`.csv` 或 `.tsv`
- **THEN** 系统抽取段落、标题或表格行，生成切块并将文档状态置为 `ready`

#### Scenario: 上传 Markdown、HTML、JSON 与纯文本

- **WHEN** 用户上传 `.md`、`.html`、`.json`、`.txt` 或白名单内的代码/配置文件
- **THEN** 系统生成可检索切块并将文档状态置为 `ready`

### Requirement: 拒绝非文档与旧版格式

知识库 MUST 拒绝图片、音频、视频、压缩包、邮件、旧版 `.doc` / `.xls` 以及未列入白名单的扩展名；错误响应 MUST 说明可用的替代做法。

#### Scenario: 上传图片

- **WHEN** 用户上传 `.jpg`、`.png`、`.gif` 或其它图片
- **THEN** 系统返回 400 `unsupported_file_type`，且不创建文档

#### Scenario: 上传旧版 Office 文件

- **WHEN** 用户上传 `.doc` 或 `.xls`
- **THEN** 系统返回 400 `legacy_format`，提示另存为 `.docx` / `.xlsx` 后重试

#### Scenario: 上传音频、视频或压缩包

- **WHEN** 用户上传音频、视频、`.zip` 或其它未支持格式
- **THEN** 系统返回 400 `unsupported_file_type`，且不进入解析队列

### Requirement: PDF 文本层抽取

PDF SHALL 按页抽取文本层，并为每页保留页级结构信息；解析器 MUST NOT 执行 OCR、JavaScript 或外部资源请求。

#### Scenario: PDF 正常抽取

- **WHEN** PDF 含可提取文本
- **THEN** 系统为每页生成文本，切块的引用路径包含页标识（如“第 3 页”）

#### Scenario: 扫描版或空 PDF

- **WHEN** PDF 没有可提取文本（通常是扫描件）
- **THEN** 系统返回 400 `no_text`，并提示需要先转换为带文本层的 PDF 或自行 OCR

#### Scenario: 加密或损坏 PDF

- **WHEN** PDF 加密、损坏或无法读取
- **THEN** 系统返回 400 `parse_failed`，不创建可检索切块

### Requirement: Word 文档抽取

DOCX SHALL 按正文顺序抽取段落、标题样式与表格，并保留标题层级；旧版 `.doc` 不属于本要求。

#### Scenario: Word 标题与表格

- **WHEN** DOCX 包含标题样式和表格
- **THEN** 标题转换为层级结构，表格转换为可读文本，切块引用路径包含标题路径

#### Scenario: 无正文 DOCX

- **WHEN** DOCX 只有空白页或没有可读文本
- **THEN** 系统返回 400 `no_text`，不创建可检索切块

### Requirement: 表格抽取

XLSX SHALL 按 sheet 抽取单元格文本，CSV/TSV SHALL 按行抽取；每个 sheet 或表格 MUST 以可读标题区分，并跳过完全空白的 sheet。

#### Scenario: 多 sheet Excel

- **WHEN** 用户上传包含多个 sheet 的 `.xlsx`
- **THEN** 每个非空 sheet 生成独立章节，引用路径包含 `Sheet: <名称>`

#### Scenario: CSV 表格

- **WHEN** 用户上传 `.csv` 或 `.tsv`
- **THEN** 行与列转换为可读文本，切块可被检索

### Requirement: HTML、JSON 与纯文本抽取

HTML SHALL 转换为可读文本并移除脚本、样式与嵌入对象；JSON SHALL 校验并格式化；纯文本 MUST 是 UTF-8，二进制内容不得进入切块。

#### Scenario: HTML 去脚本

- **WHEN** 用户上传含 `<script>` 或 `<style>` 的 HTML
- **THEN** 这些内容不进入切块，正文与标题保留

#### Scenario: 非法 JSON

- **WHEN** 用户上传无法解析的 `.json`
- **THEN** 系统返回 400 `parse_failed`，不创建可检索切块

#### Scenario: 二进制冒充文本

- **WHEN** 白名单扩展名的内容不是可解码的 UTF-8 文本
- **THEN** 系统返回 400 `parse_failed` 或 `unsupported_file_type`，不生成切块

### Requirement: 内容限制与错误契约

单个文档 MUST 不超过 20MB、最多 5000 个切块；超限或解析失败 MUST 返回明确的 4xx 错误，失败的文档 MUST 记录 `failed` 状态与可读原因，且不得留下部分切块。

#### Scenario: 文件过大

- **WHEN** 上传文件超过 20MB
- **THEN** 系统返回 413 `payload_too_large`，不创建文档

#### Scenario: 切块过多

- **WHEN** 文档解析后切块数超过 5000
- **THEN** 系统返回 400，提示拆分文件，文档状态为 `failed`

#### Scenario: 解析中途失败

- **WHEN** 解析或 embedding 阶段抛出异常
- **THEN** 文档状态为 `failed` 并记录原因，已写入的部分切块被清理

### Requirement: 结构信息与引用

抽取出的页、sheet、标题 MUST 保留在切块的结构路径中，检索工具返回的引用 MUST 让用户能定位到原文件的大致位置。

#### Scenario: 检索 PDF 片段

- **WHEN** 用户对 PDF 知识库提问且命中某页切块
- **THEN** `search_knowledge` 的引用包含文件名与页标识

#### Scenario: 检索 Excel 片段

- **WHEN** 用户对 Excel 知识库提问且命中某个 sheet
- **THEN** 引用包含文件名与 `Sheet: <名称>`

### Requirement: 解析安全

解析 MUST 只读取文件内容，MUST NOT 执行宏、脚本、嵌入对象或外部请求；HTML 的脚本/样式、Office 宏与 PDF 嵌入动作不得影响解析结果。

#### Scenario: 带宏的 Word 文件

- **WHEN** DOCX 含宏或外部链接
- **THEN** 系统只抽取正文文本，不执行宏、不访问链接

#### Scenario: 恶意 HTML

- **WHEN** HTML 包含脚本或 iframe
- **THEN** 脚本与 iframe 不进入切块，只保留可读正文

### Requirement: 上传接口与前端契约

上传接口 MUST 继续使用 `POST /api/knowledge/bases/<id>/documents` 的 multipart `file` 字段；成功返回文档对象（含 `status` / `chunk_count`），失败返回 4xx JSON；前端 MUST 展示支持格式、大小提示与失败原因。

#### Scenario: 前端选择文件

- **WHEN** 用户打开知识库文档上传框
- **THEN** 只能选择白名单格式，页面显示支持格式与大小说明

#### Scenario: 入库失败展示

- **WHEN** 上传返回 `no_text` 或 `parse_failed`
- **THEN** 前端展示可读错误，用户可换文件或修正后重试
