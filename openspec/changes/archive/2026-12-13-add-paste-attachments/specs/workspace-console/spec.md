# Spec Delta

## ADDED Requirements

### Requirement: 粘贴大文本转为工作区附件

在 `/agents/chat` 与 `/resume` 输入框粘贴 `text/plain` 且达到阈值（默认 1,000 字符或 20 行）时，若无当前会话 MUST 生成一个 UUID 草稿 session id，保存到 `pasted/<draft_session_id>/`；MUST NOT 提前创建空会话。已有会话使用当前 `session_id`。输入框上方 MUST 显示附件 chip（内容标题 + “文档”），MUST NOT 把 `@pasted/<...>/...` 内部路径写入输入框。发送时 MUST 通过 `file_refs` 携带路径、新会话 MUST 携带 `draft_session_id`，并构造含 `@path` 的 `display_message` 供历史/消息卡片渲染；MUST NOT 把原文原样插入输入框或消息正文。低于阈值 MUST 保持默认内联；超过 64 KiB 或上传失败 MUST 显示可读错误且不发送附件。

#### Scenario: 大段文本粘贴

- **WHEN** 用户粘贴 1,000 字符以上的文本并发送消息
- **THEN** 输入框不包含 `pasted/` 内部路径，上方显示附件 chip；请求携带对应 `file_refs`，`display_message` 含 `@path` 以渲染附件卡片，消息正文不包含整段原文

#### Scenario: 粘贴不创建空会话

- **WHEN** 用户在没有会话的新对话中粘贴附件但尚未发送
- **THEN** 侧栏不出现新的空会话，URL 不出现 `session`，附件 chip 正常显示

#### Scenario: 只有附件没有文字

- **WHEN** 用户只粘贴附件、未输入问题就点击发送
- **THEN** 输入框保持为空，消息仍发送附件并在气泡中显示附件卡片

#### Scenario: 短文本粘贴

- **WHEN** 用户粘贴少于阈值的短文本
- **THEN** 文本按默认行为内联到草稿，不创建附件文件

#### Scenario: 超过大小上限

- **WHEN** 粘贴内容超过 64 KiB
- **THEN** 输入框显示可读错误并提示使用文件上传，不创建附件、不插入引用

#### Scenario: 上传失败

- **WHEN** 工作区文件上传失败或配额超限
- **THEN** 显示可读错误，草稿不插入 `@path`，用户可以重试或继续发送普通文本

### Requirement: 粘贴附件卡片与预览

用户消息与历史消息中的 `@pasted/<session_id>/...` MUST 渲染为文档附件卡片：卡片 MUST 显示内容标题（首个 Markdown 标题或首行有效文本，截断；无可用标题回退“文档”），MUST NOT 显示“粘贴的”等实现措辞或 `pasted/<session_id>/...` 内部路径。点击 MUST 打开右侧预览抽屉，通过带 `session_id` 的工作区文件内容接口读取并展示文本，提供复制与下载；抽屉 MUST NOT 展示内部路径或会话 id。加载中、文件缺失或读取失败 MUST 显示可读状态；多个附件 MUST 分别渲染。

#### Scenario: 消息内附件卡片

- **WHEN** 用户消息包含 `@pasted/<session_id>/浏览器粘贴测试.md`
- **THEN** 消息显示带文档图标和内容标题“浏览器粘贴测试”的附件卡片，不显示“粘贴的”字样或内部路径

#### Scenario: 打开预览

- **WHEN** 用户点击附件卡片
- **THEN** 右侧抽屉打开并展示该文件内容，提供复制与下载操作；抽屉只显示标题与“本会话附件”，不显示 `pasted/` 路径或会话 id

#### Scenario: 刷新历史

- **WHEN** 用户刷新页面并重新打开该会话
- **THEN** 附件卡片仍按持久化的 `@path` 渲染，点击仍可打开预览

#### Scenario: 文件缺失

- **WHEN** 历史附件对应的文件已被删除
- **THEN** 卡片仍显示，预览抽屉显示可读的“文件不存在”错误，不影响其他消息

#### Scenario: 多个附件

- **WHEN** 一条消息包含多个 `@pasted/...` 引用
- **THEN** 每个附件分别渲染为独立卡片，并可分别打开预览

### Requirement: 附件命名与普通引用兼容

粘贴附件 MUST 以清洗后的内容标题命名：Markdown 风格用 `<标题>.md`，其余用 `<标题>.txt`；无可用标题时回退“文档”；同名时追加 ` (2)`、` (3)`，不覆盖已有附件；MUST NOT 使用“粘贴的 Markdown”等实现措辞。普通 `@path` 文件 chip、`@session` chip 与 `/skill` 触发 MUST 保持不变；消息持久化 MUST 只保留 `@path` 文本，不新增数据库字段。

#### Scenario: 同名标题追加序号

- **WHEN** 同一会话连续粘贴两个标题相同的文档
- **THEN** 文件名分别为 `<标题>.md/.txt` 与 `<标题> (2).md/.txt`，不覆盖已有附件

#### Scenario: 无可用标题

- **WHEN** 粘贴内容没有 Markdown 标题或有效首行
- **THEN** 使用“文档”作为回退标题，并按同名规则追加序号

#### Scenario: Markdown 判定

- **WHEN** 粘贴内容包含 Markdown 标题、代码块、列表或表格
- **THEN** 使用 `.md` 扩展名，否则使用 `.txt`

#### Scenario: 普通引用不变

- **WHEN** 用户通过 `@` 选择器引用普通工作区文件或会话
- **THEN** 仍按原有文件 chip / 会话 chip 展示，不转为附件卡片

#### Scenario: 历史持久化

- **WHEN** 消息保存并在之后读取
- **THEN** 只持久化包含 `@path` 的用户消息文本，不新增附件数据库字段

### Requirement: 粘贴附件的可见范围

粘贴附件 MUST 存放在 `pasted/<session_id>/`；后端 MUST 在 `file_refs`、文件列表、下载、删除接口校验路径前缀与当前 `session_id`；`@` 文件选择器 MUST NOT 列出 `pasted/` 及其内容；普通工作区文件浏览 MUST 默认隐藏该目录，并提供独立的「粘贴附件」入口（携带当前 `session_id`）用于查看/删除；消息中的显式 `@pasted/<session_id>/...` 引用 MUST 仍可解析、注入模型并打开预览，但只对所属会话有效。可见性 MUST 由后端前缀校验保证，而不仅是 UI 过滤。

#### Scenario: @ 选择器不列出粘贴附件

- **WHEN** 用户在输入框输入 `@` 浏览工作区文件
- **THEN** 选择器不显示 `pasted/` 目录或其中的附件

#### Scenario: 工作区文件浏览默认隐藏

- **WHEN** 用户打开工作区文件浏览器
- **THEN** 默认不显示 `pasted/`，但可通过「粘贴附件」入口查看与删除

#### Scenario: 显式引用仍可用

- **WHEN** 历史消息包含 `@pasted/<session_id>/粘贴的 Markdown (1)(2).md`
- **THEN** 该消息仍渲染附件卡片、可打开预览，并可作为 `file_refs` 注入模型

#### Scenario: 其他会话不可发现

- **WHEN** 同一工作区的另一个会话打开 `@` 文件选择器
- **THEN** 看不到前一个会话的粘贴附件

#### Scenario: 其他会话直接访问被拒绝

- **WHEN** 另一个会话直接请求 `pasted/<其他 session_id>/...` 路径（`file_refs`、文件列表、下载或删除）
- **THEN** 后端返回 400/404，不注入、不返回、不删除该附件

### Requirement: 空会话默认隐藏

侧栏会话列表 MUST 隐藏没有消息且不是当前会话的空会话；当前会话即使没有消息 MUST 保留；有消息的会话 MUST 正常展示。该规则同时适用于普通对话页与简历页。

#### Scenario: 隐藏非当前空会话

- **WHEN** 当前 agent 有一个有消息的会话和一个没有消息的非当前会话
- **THEN** 侧栏只显示有消息的会话

#### Scenario: 保留当前空会话

- **WHEN** 新建会话后尚未发送消息，且它正是当前打开的会话
- **THEN** 该空会话仍显示在侧栏，便于用户继续输入

#### Scenario: 有消息的会话正常展示

- **WHEN** 会话已有至少一条消息
- **THEN** 不论是否为当前会话都正常显示
