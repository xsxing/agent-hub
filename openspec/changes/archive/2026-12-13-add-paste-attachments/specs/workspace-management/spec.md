# Spec Delta

## MODIFIED Requirements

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

## ADDED Requirements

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
