# Spec Delta

## ADDED Requirements

### Requirement: 简历正文按位置插入图片

`/resume` 的 Markdown 预览 SHALL 提供「插入图片」入口；进入插入模式后，MUST 在顶层 `#` 标题、`【章节】` 区块之前和文末显示可点击的「插入图片」插入点。用户点击插入点并选择图片后，系统 MUST 把该图片以 `![图片](asset://<id>)` 写入对应位置的简历 Markdown，并保存为当前简历正文。插入 MUST 保持图片前后空行，MUST NOT 覆盖或丢失未选中的正文内容。

#### Scenario: 显示插入点

- **WHEN** 用户打开一份简历并点击预览头部的「插入图片」
- **THEN** 预览在每个顶层标题 / `【章节】` 之前和文末显示「+ 插入图片」插入点，头部按钮变为「取消插入」

#### Scenario: 在指定位置插入并保存

- **WHEN** 用户点击「工作经历」前的插入点并选择一张图片
- **THEN** 图片 Markdown 写入 `## 工作经历` 之前，简历正文通过 `PATCH /api/resume/{id}` 保存，预览立即显示该图片

#### Scenario: 没有可编辑简历

- **WHEN** 用户尚未打开或保存任何简历
- **THEN** 「插入图片」入口禁用，不打开文件选择器

#### Scenario: 插入后预览不被旧草稿覆盖

- **WHEN** 用户刚在预览中插入图片并保存
- **THEN** 预览显示包含新图片的已保存正文，直到用户发送下一轮消息或 AI 保存新的简历

### Requirement: 移除固定简历照片

简历工作台 MUST NOT 提供固定的照片上传 / 更换 / 清除入口，MUST NOT 在预览头部单独显示 `photo_asset_id` 缩略图；简历图片统一通过正文插入点写入 Markdown。简历 API 响应 MUST NOT 包含 `photo_asset_id`，固定照片的 agent-runtime / hub-server 端点 MUST 移除，数据库列 MUST 通过迁移删除。

#### Scenario: 预览头部只有正文插入入口

- **WHEN** 用户打开简历工作台
- **THEN** 预览头部显示「插入图片」与「复制」，不显示固定照片上传或清除按钮

#### Scenario: 旧字段和接口不存在

- **WHEN** 客户端读取简历或调用已移除的照片端点
- **THEN** 简历响应不含 `photo_asset_id`，照片端点不再提供

### Requirement: 对话输入区图片入口

`/resume` 的对话输入区 SHALL 提供一个图标式「上传图片并插入对话」按钮；按钮 MUST NOT 使用文字标签，MUST 通过 tooltip / `aria-label` 说明用途。上传成功后 MUST 把 `![说明](asset://<id>)` 插入输入框，供用户继续编辑或发送；该入口 MUST NOT 修改简历正文。

#### Scenario: 图标上传到对话

- **WHEN** 用户点击输入区的图片图标并选择图片
- **THEN** 图片上传后以 Markdown 引用插入输入框，简历预览不变

#### Scenario: 与简历插入区分

- **WHEN** 用户使用输入区图片图标
- **THEN** 图片写入对话草稿；只有点击预览中的插入点才会写入简历正文
