# workspace-management Specification

## Purpose

定义用户可见的一级工作区：所有权与默认工作区、工作区与会话的强制归属、工作区文件管理、配额与路径安全，以及删除级联与旧会话回填/旧目录下线的对外契约。

## Requirements

### Requirement: 工作区实体与默认工作区

系统 MUST 为每个用户维护一个不可删除的默认工作区；用户 SHALL 能创建、重命名并列出自己的工作区。工作区名称 MUST 在用户范围内唯一，跨用户私有的工作区 MUST 不可见。

#### Scenario: 首次使用自动创建默认工作区
- **WHEN** 用户第一次访问工作区列表或第一次发起聊天且没有默认工作区
- **THEN** 系统自动创建并返回该用户的默认工作区，标记为默认

#### Scenario: 默认工作区不可删除
- **WHEN** 用户尝试删除默认工作区
- **THEN** 请求返回 409 `default_workspace_undeletable`，工作区保持不变

#### Scenario: 跨用户不可见
- **WHEN** 用户读取或修改另一个用户的工作区
- **THEN** 请求返回 404，不泄漏该工作区是否存在

#### Scenario: 重名与重命名
- **WHEN** 用户创建或重命名工作区时名称与自己的其他工作区重复
- **THEN** 请求返回 400 `workspace_name_conflict`，原名称保持不变

### Requirement: 会话强制归属工作区

每个会话 MUST 恰好属于一个工作区；创建会话时 MAY 指定 `workspace_id`，未指定时 MUST 落到该用户的默认工作区。会话 MUST 能在用户自己的工作区之间移动，MUST NOT 存在无工作区的会话。

#### Scenario: 未指定工作区创建会话
- **WHEN** 聊天请求不包含 `workspace_id` 且没有现存 `session_id`
- **THEN** 新会话归属默认工作区，并可用同一工作区内的文件

#### Scenario: 指定自己的工作区
- **WHEN** 聊天请求包含自己的 `workspace_id`
- **THEN** 新会话归属该工作区；已存在会话的请求必须与该会话当前工作区一致

#### Scenario: 指定他人的工作区
- **WHEN** 聊天请求包含其他用户的 `workspace_id`
- **THEN** 请求返回 404，不创建会话、不读写对方工作区

#### Scenario: 移动会话
- **WHEN** 用户把一个会话移动到自己的另一个工作区
- **THEN** 会话归属改为目标工作区，后续读取使用目标工作区的文件

### Requirement: 工作区文件管理

系统 SHALL 提供工作区目录列表、文件上传、下载与删除接口；路径 MUST 按工作区相对路径解析并拒绝绝对路径、`..` 与越界符号链接。上传 MUST 遵守单文件大小、工作区总大小与文件数配额；所有文件操作 MUST 只作用于当前用户自己的工作区。

#### Scenario: 列目录
- **WHEN** 用户请求某个工作区目录
- **THEN** 返回该目录下的文件与子目录名称、类型、大小与修改时间

#### Scenario: 上传与下载
- **WHEN** 用户上传一个未超配额的文件并随后下载
- **THEN** 上传写入该工作区，下载返回与上传一致的内容

#### Scenario: 删除文件或目录
- **WHEN** 用户删除工作区内一个文件或目录
- **THEN** 目标被删除；删除非空目录必须显式确认递归删除

#### Scenario: 路径穿越
- **WHEN** 文件请求的路径是绝对路径、包含 `..` 或通过符号链接指向工作区外
- **THEN** 请求返回路径安全错误，不读取、不写入工作区外内容

#### Scenario: 配额超限
- **WHEN** 上传会使单文件、工作区总大小或文件数超过配额
- **THEN** 本次上传失败并返回可读的配额错误，已有文件不受影响

#### Scenario: 跨用户文件访问
- **WHEN** 用户请求另一个用户工作区中的文件
- **THEN** 请求返回 404，不返回任何文件内容

### Requirement: 工作区文件在会话间共享

同一工作区的所有会话 MUST 看到同一份普通工作区文件；一个会话创建或修改的普通文件 MUST 对同工作区的其他会话可见。`pasted/<session_id>/` 下的粘贴附件 MUST 仅对所属会话可见、可引用，作为共享规则的例外。工作区工具是否可用 MUST 继续由全局开关与 agent 配置决定，不得仅因会话归属工作区而自动开启。

#### Scenario: 同工作区跨会话共享
- **WHEN** 会话 A 在工作区中创建一个普通文件，随后会话 B 在同一工作区中列出文件
- **THEN** 会话 B 能看到会话 A 创建的文件

#### Scenario: 工具关闭时的文件能力
- **WHEN** 工作区工具全局关闭但用户打开工作区文件浏览器
- **THEN** 文件列表、上传、下载与删除仍可用，agent 工具定义中不出现 Terminal/FileEditor/Glob/Grep

#### Scenario: 不同工作区隔离
- **WHEN** 两个会话分别属于不同工作区
- **THEN** 它们看到各自工作区的文件，互不可见

#### Scenario: 粘贴附件不共享
- **WHEN** 会话 A 拥有 `pasted/<A>/` 下的附件，会话 B 在同一工作区打开 `@` 文件选择器、文件列表或直接请求该路径
- **THEN** 会话 B 看不到该附件；直接请求返回 400/404，不返回内容

### Requirement: 工作区删除与级联

删除非默认工作区 MUST 是永久的：其会话、消息、运行、事件、checkpoint、审批、摘要、LangGraph thread 与工作区文件 MUST 一并删除。接口 MUST 要求显式的删除确认；默认工作区 MUST 返回 409。删除前用户 SHOULD 能把会话移动到其他工作区。

#### Scenario: 确认后删除
- **WHEN** 用户以匹配的工作区名称确认删除一个非默认工作区
- **THEN** 工作区及其会话和文件被永久删除，后续请求返回 404

#### Scenario: 确认不匹配
- **WHEN** 删除请求的确认名称与工作区名称不一致
- **THEN** 请求返回 400，工作区与会话保持不变

#### Scenario: 删除默认工作区
- **WHEN** 用户尝试删除默认工作区
- **THEN** 请求返回 409 `default_workspace_undeletable`，不删除任何数据

#### Scenario: 删除前移动会话
- **WHEN** 用户在删除前把工作区内的会话移动到另一个工作区
- **THEN** 被移动的会话及其历史在删除后仍然可访问

### Requirement: 旧会话回填与旧目录下线

升级 MUST 为存在会话的每个用户创建默认工作区并回填已有会话的 `workspace_id`；旧按会话目录 MUST NOT 被新版本读取或迁移，系统 MUST NOT 提供旧目录兼容路径；运维 MAY 手动清理旧目录。

#### Scenario: 旧会话继续对话
- **WHEN** 升级后用户打开一个旧会话并发送消息
- **THEN** 该会话归属默认工作区，对话与历史正常继续

#### Scenario: 旧目录不再读取
- **WHEN** 旧按会话目录中存在文件且升级后打开对应会话
- **THEN** 新工作区看不到这些旧文件，也不会写入旧目录

#### Scenario: 不迁移旧文件
- **WHEN** 执行升级或部署
- **THEN** 系统不创建 `legacy/<session_id>/`、不复制旧文件，旧目录保持原状

### Requirement: 工作区所有权与权限

所有工作区接口 MUST 要求有效用户令牌，并按工作区所有者做数据隔离；管理员 MUST NOT 因管理员身份自动获得其他用户私有工作区及其文件的读取或写入权限。

#### Scenario: 未认证访问
- **WHEN** 请求未携带有效令牌
- **THEN** 返回 401，不返回工作区数据

#### Scenario: 管理员访问他人工作区
- **WHEN** 管理员请求普通用户的私有工作区或文件
- **THEN** 返回 404，与普通用户越权行为一致

### Requirement: 会话列表与元数据标题

`GET /api/workspaces/{id}/sessions` 与 `GET /api/agents/{name}/chat/{session_id}` MUST 优先返回会话已存标题；标题为空时 MUST 回退到首条用户消息的空白归一化截断，没有用户消息时返回“新会话”；标题更新 MUST 在下一次读取时可见，且 MUST NOT 改变会话的工作区归属。

#### Scenario: AI 标题
- **WHEN** 会话已有持久化的 AI 标题
- **THEN** 工作区会话列表与会话元数据返回该标题

#### Scenario: 无标题回退
- **WHEN** 会话没有持久化标题但存在用户消息
- **THEN** 返回首条用户消息经空白归一化后的截断文本

#### Scenario: 改名或移动后
- **WHEN** 用户重命名会话，或把会话移动到另一个工作区
- **THEN** 后续读取返回新标题，且会话的工作区归属与移动结果一致

### Requirement: 粘贴附件的文件 API 会话校验

工作区文件列表、下载、删除接口 SHALL 接受 `session_id`；对 `pasted/` 路径 MUST 要求 `session_id` 且路径位于 `pasted/<session_id>/` 下，否则返回 404。若 `session_id` 是 UUID 且会话尚未创建，MAY 在用户自己的工作区内访问该草稿目录；会话创建后按正常归属校验。普通根目录列表 MUST NOT 暴露 `pasted/`；上传到 `pasted/` MUST 要求 `session_id`、路径前缀匹配，且 MUST NOT 覆盖已存在文件。

#### Scenario: 草稿会话 id

- **WHEN** 用户在新会话创建前上传/列出/下载 `pasted/<draft_uuid>/...`
- **THEN** 在自己的工作区内允许访问；会话以该 UUID 创建后按正常会话归属校验

#### Scenario: 列出本会话附件
- **WHEN** 用户携带当前会话的 `session_id` 请求 `pasted/` 目录
- **THEN** 只返回 `pasted/<session_id>/` 下的附件

#### Scenario: 其他会话访问被拒绝
- **WHEN** 会话 B 携带自己的 `session_id` 请求会话 A 的 `pasted/<A>/` 文件内容或删除该文件
- **THEN** 请求返回 404，不返回内容、不删除文件

#### Scenario: 普通列表隐藏
- **WHEN** 用户不带 `session_id` 列出工作区根目录
- **THEN** 列表不包含 `pasted/` 目录

#### Scenario: 上传前缀与覆盖
- **WHEN** 上传的 `session_id` 与 `pasted/<session_id>/` 前缀不一致，或目标路径已存在
- **THEN** 上传被拒绝，已有文件保持不变

### Requirement: 带粘贴附件的会话移动

移动会话时，系统 MUST 把旧工作区的 `pasted/<session_id>/` 目录复制到目标工作区；复制失败时 MUST 整体失败并回滚移动，MUST NOT 留下半迁移状态。没有粘贴附件的会话移动行为 MUST 保持不变。

#### Scenario: 移动带附件的会话
- **WHEN** 用户把拥有 `pasted/<session_id>/` 附件的会话移动到另一个工作区
- **THEN** 附件目录被复制到目标工作区，会话历史中的 `@pasted/<session_id>/...` 仍可预览

#### Scenario: 复制失败回滚
- **WHEN** 复制附件目录失败
- **THEN** 会话仍归属原工作区，目标工作区不留下部分附件

#### Scenario: 无附件移动不变
- **WHEN** 用户移动没有粘贴附件的会话
- **THEN** 会话按原有行为移动到目标工作区
