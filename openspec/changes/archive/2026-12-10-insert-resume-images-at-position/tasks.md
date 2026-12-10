# Tasks

## 1. 后端正文保存

- [x] 1.1 新增 `PATCH /api/resume/{id}`，通过 `get_resume` 取标题后调用 `save_resume` 保存正文。
- [x] 1.2 增加 PATCH 端点测试（保存、读取、缺失简历）。

## 2. 移除固定照片

- [x] 2.1 删除 agent-runtime 照片端点、`AssetIdBody` 与照片端点测试。
- [x] 2.2 删除 hub-server internal 照片路由与 `Resume.photo_asset_id` 字段/序列化，删除对应测试。
- [x] 2.3 新增 Alembic 迁移删除 `resumes.photo_asset_id` 列。

## 3. 前端插入流程

- [x] 3.1 新增 `splitMarkdownSections` 与 `insertAtOffset`，覆盖标题、`【章节】`、代码围栏和空行测试。
- [x] 3.2 `ResumePreview` 分节渲染；插入模式显示每节前与文末插入点并 emit 偏移。
- [x] 3.3 `ResumeView` 接入插入模式、上传、PATCH 保存、列表刷新与 `manualResumeContent` 预览覆盖。
- [x] 3.4 移除前端固定照片状态、上传/清除入口与 `setResumePhoto`。
- [x] 3.5 对话输入区改为图标式「上传图片并插入对话」按钮。

## 4. 文档与验证

- [x] 4.1 更新 `docs/operations.md` 图片说明。
- [x] 4.2 更新 README 简历工作台截图与插入图片示例。
- [x] 4.3 运行前端测试/构建与后端全量测试。
- [x] 4.4 端到端验证：进入插入模式 → 选择位置 → 上传 → 保存 → 预览刷新。
