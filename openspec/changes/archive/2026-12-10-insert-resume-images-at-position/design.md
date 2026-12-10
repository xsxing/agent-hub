# Design

## D1：按章节生成插入点

- 新增 `splitMarkdownSections(markdown)`：按顶层 `#`–`######` 标题和 `【...】` 段落标签切分，返回 `{start, text}`；代码围栏内的标题 / 标签不切分。
- `ResumePreview` 在插入模式下按分节渲染，并在每节前和文末渲染「+ 插入图片」按钮；按钮 emit 该节在原始 Markdown 中的字符偏移。
- 插入偏移来自当前预览文本（`previewMarkdown`），确保锚点与写入基准一致；`insertAtOffset` 负责补齐前后空行。

## D2：正文保存

- 新增 `PATCH /api/resume/{id}`，body `{content}`。
- 端点先通过现有 MCP `get_resume` 取标题并校验归属，再调用 `save_resume`（按 `(user_id,title)` upsert）保存正文；不新增数据库字段。
- 前端 `updateResumeContent` 调用该端点；成功后更新 `openResume`、简历列表标题/时间，并设置 `manualResumeContent` 预览覆盖。

## D3：移除固定照片

- 删除前端 `photo_asset_id` 状态、上传/清除入口、`setResumePhoto` API。
- 删除 agent-runtime `POST /api/resume/{id}/photo`、`AssetIdBody` 和对应测试。
- 删除 hub-server `internal.py` 照片路由、`Resume.photo_asset_id` 字段与序列化字段，并新增 Alembic 迁移 `drop_column("resumes","photo_asset_id")`。
- 历史照片引用随列删除；旧迁移保留为历史，新迁移负责清理。

## D4：预览覆盖与刷新

- `previewMarkdown` 优先级：`manualResumeContent` → 最新 assistant 简历 Markdown → `openResume.content`。
- 插入保存成功后设置 `manualResumeContent`；用户发送下一轮消息或 AI 成功保存新简历时清空，交还给 AI 输出。

## D5：对话图片入口

- 输入区图片按钮使用图片 SVG + `aria-label` / tooltip，不带文字。
- 上传后通过 `insertAtSelection` 把 `![说明](asset://<id>)` 插入输入框；与简历正文插入使用同一上传接口但不同的目标。

## D6：测试

- 后端：`PATCH` 端点测试（保存、读取、缺失简历）。
- 前端：`splitMarkdownSections` / `insertAtOffset` 单测；`ResumePreview` 分节与插入点 emit 测试；删除照片相关测试；更新简历字段断言。
- 视觉：插入模式与插入后效果截图更新 README。

## 风险与边界

- 分节只识别顶层标题与 `【章节】`，不是任意光标位置；如果后续需要逐字/段落插入，可在此工具上扩展分节粒度。
- `save_resume` 按标题 upsert；插入期间若标题被其他请求修改，最后一次写入生效。
- 历史 `photo_asset_id` 数据在迁移后不可恢复。
