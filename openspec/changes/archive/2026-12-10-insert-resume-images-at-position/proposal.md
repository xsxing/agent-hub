# Proposal

## Why

简历工作台原来的「上传照片」只把图片写进 `photo_asset_id`，预览在头部显示缩略图，用户无法决定图片出现在简历正文的什么位置；用户需要更自由的简历排版，能在预览里自己选择插入点。固定照片字段还带来一条独立的保存 / 清空 / 内部接口链路，和 Markdown 正文的图片能力重复。

## What Changes

- **预览内按位置插入图片**：`/resume` 预览头部提供「插入图片」；进入插入模式后，在每个 `##` 标题、`【章节】` 区块前和文末显示「+ 插入图片」插入点。点击插入点选图，图片以 `![图片](asset://<id>)` 写入该位置的 Markdown 并立即保存。
- **新增正文保存接口**：`PATCH /api/resume/{id}` 接收 `{content}`，复用现有 `get_resume` + `save_resume` 工具按标题整体保存；不新增数据库字段。
- **移除固定简历照片**：移除预览头部的上传/更换/清除入口、前端照片状态、agent-runtime `POST /api/resume/{id}/photo`、hub-server `/internal/resumes/{id}/photo` 及 `resumes.photo_asset_id` 字段；新增 Alembic 迁移删除该列（历史数据一并删除）。
- **对话图片入口**：对话输入区保留图标式「上传图片并插入对话」按钮，不带文字；与简历正文插入分开。
- **预览一致性**：直接插入图片后，预览优先显示刚保存的正文，直到下一轮 AI 输出；插入偏移基于当前预览文本，避免写入错误位置。
- 更新 README 简历效果图与相关文档。

## Capabilities

### New Capabilities

（无。）

### Modified Capabilities

- `workspace-console`: 新增简历正文按位置插入图片、移除固定照片、对话输入区图标式图片入口的要求；既有工作区、会话、用量、思考过程、checkpoint 等行为不变。

## Impact

- 后端：`agent-runtime` 新增 `PATCH /api/resume/{id}`；删除照片转发端点与 `AssetIdBody`。`hub-server` 删除 internal 照片路由、`Resume.photo_asset_id` 与对应序列化字段，并新增 drop column 迁移。
- 前端：新增 Markdown 分节 / 偏移插入工具；`ResumePreview` 分节渲染与插入点；`ResumeView` 插入流程、保存与预览覆盖；移除固定照片状态与 UI；对话输入区图标按钮。
- 测试：新增 `PATCH` 端点、分节/偏移工具、预览插入点测试；删除照片端点与字段相关测试；更新简历 MCP 输出字段断言。
- 数据：迁移删除 `resumes.photo_asset_id`，历史照片引用不再保留。
- 文档/截图：README 简历工作台截图与插入图片示例更新，`docs/operations.md` 更新图片说明。
