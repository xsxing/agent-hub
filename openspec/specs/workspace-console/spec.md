# workspace-console Specification

## Purpose

定义聊天、简历与通用 agent 页面围绕工作区组织会话与文件的前端行为，包括工作区侧栏、会话列表、文件浏览器、删除确认与移动会话。

## Requirements

### Requirement: 工作区侧栏与切换

`/agents/chat`（统一对话页）与 `/resume` SHALL 显示工作区侧栏；`/chat` MUST 重定向到 `/agents/chat`。侧栏列出当前用户的工作区并明确标记默认工作区。切换工作区 MUST 只展示该工作区的会话；当前选择 MUST 在刷新后恢复。

#### Scenario: 切换工作区
- **WHEN** 用户在侧栏选择另一个工作区
- **THEN** 会话列表与工作区文件视图切换到该工作区

#### Scenario: 刷新恢复
- **WHEN** 用户刷新页面
- **THEN** 仍然停留在刷新前选择的工作区

#### Scenario: 默认工作区标识
- **WHEN** 侧栏渲染工作区列表
- **THEN** 默认工作区有明确标识且始终可见

#### Scenario: 新建工作区后选中
- **WHEN** 用户创建新工作区成功
- **THEN** 侧栏自动选中新工作区并显示空会话状态

### Requirement: 按 agent 隔离的会话列表

侧栏 SHALL 默认只列出所选工作区中当前 agent 的会话（`/agents/{name}` 按该 agent，`/resume` 按 resume，其余 agent 同理），至少展示标题或首条用户消息摘要与更新时间；顶部 SHALL 提供「当前 agent / 全部」切换，切到「全部」时显示当前工作区所有 agent 的会话，并在会话项显示 agent 标识。默认视图 MUST NOT 显示其他 agent 的会话，也 MUST NOT 在会话项中重复展示当前 agent 标识。点击会话 MUST 打开其历史；新建会话 MUST 落在当前工作区，并在首次发送时携带 `workspace_id`。

#### Scenario: 只显示当前 agent

- **WHEN** 同一工作区存在 chat、resume 与通用 agent 的会话，用户打开 `/agents/chat`
- **THEN** 侧栏只显示 chat 会话，不显示 resume 或通用 agent 的会话

#### Scenario: 查看全部会话

- **WHEN** 用户在侧栏顶部切换到「全部」
- **THEN** 侧栏显示当前工作区所有 agent 的会话，并为每条会话显示 agent 标识

#### Scenario: 切回当前 agent

- **WHEN** 用户在「全部」视图切回「当前 agent」
- **THEN** 侧栏重新只显示当前 agent 的会话，agent 标识隐藏

#### Scenario: 打开历史会话

- **WHEN** 用户点击侧栏中的会话
- **THEN** 主区域加载该会话的完整历史

#### Scenario: 在当前工作区新建会话

- **WHEN** 用户在当前工作区点击新建会话并发送第一条消息
- **THEN** 新会话归属该工作区，并出现在当前 agent 的侧栏会话列表中

#### Scenario: 切换 agent 刷新列表

- **WHEN** 用户在聊天页切换 Agent 下拉选择
- **THEN** 侧栏立即改为新 agent 的会话列表，不保留上一个 agent 的会话项

#### Scenario: 其他 agent 的会话不出现

- **WHEN** 当前 agent 有历史会话，同时工作区中还有简历或通用 agent 的会话
- **THEN** 侧栏不显示其他 agent 的会话项，也不显示其 agent 徽标

#### Scenario: 当前 agent 无会话

- **WHEN** 所选工作区没有当前 agent 的会话，但存在其他 agent 的会话
- **THEN** 侧栏显示当前 agent 的空状态与新建会话入口，不借用其他 agent 的会话填充

### Requirement: 工作区文件浏览器

工作区详情 SHALL 提供文件与目录列表、上传、下载、删除与目录导航，并显示文件大小与修改时间。上传中、空目录、配额超限、路径错误与 404 MUST 以可读状态呈现；删除文件或非空目录 MUST 二次确认。

#### Scenario: 上传后可见
- **WHEN** 用户上传一个文件成功
- **THEN** 文件出现在当前目录列表，大小与时间正确

#### Scenario: 下载文件
- **WHEN** 用户点击文件下载
- **THEN** 浏览器下载该文件，内容与工作区中的一致

#### Scenario: 删除确认
- **WHEN** 用户删除文件或非空目录
- **THEN** 必须先在确认框确认，取消时不发送删除请求

#### Scenario: 配额错误呈现
- **WHEN** 上传超过配额
- **THEN** 页面显示可读的配额错误，已上传文件列表不变

#### Scenario: 空目录
- **WHEN** 目录中没有文件
- **THEN** 显示空状态，不显示错误

### Requirement: 删除工作区确认

非默认工作区 SHALL 提供删除入口；确认弹窗 MUST 显示将删除的会话数与文件数，并要求输入工作区名称。默认工作区 MUST 不提供可用删除入口并说明原因。删除成功后 MUST 从侧栏移除并切换到默认工作区。

#### Scenario: 名称不匹配
- **WHEN** 用户输入的确认名称与工作区名称不一致
- **THEN** 删除按钮保持禁用或请求被拒绝，工作区保持不变

#### Scenario: 默认工作区
- **WHEN** 用户查看默认工作区的操作菜单
- **THEN** 删除入口不可用，并说明默认工作区不能删除

#### Scenario: 删除成功后切换
- **WHEN** 非默认工作区删除成功
- **THEN** 侧栏移除该工作区并自动切换到默认工作区

#### Scenario: 会话未移动提示
- **WHEN** 待删除工作区仍有会话
- **THEN** 弹窗提示可以先移动会话，并展示受影响的会话数量

### Requirement: 移动会话

界面 SHALL 支持把会话移动到另一个工作区；移动完成后侧栏与当前打开的会话 MUST 反映新的工作区归属，失败 MUST 显示可读错误。

#### Scenario: 移动成功
- **WHEN** 用户把会话移动到另一个工作区
- **THEN** 该会话从原工作区侧栏消失并出现在目标工作区

#### Scenario: 移动失败
- **WHEN** 移动请求因权限或网络失败
- **THEN** 页面显示错误，原归属保持不变

### Requirement: 侧栏故障降级

工作区或会话列表加载失败时，页面 MUST 显示可读错误；已打开的聊天输入与历史会话 MUST 不因侧栏故障而完全不可用，并 SHOULD 提供重试或回退到默认工作区。

#### Scenario: 侧栏加载失败
- **WHEN** 工作区列表接口返回错误
- **THEN** 侧栏显示错误与重试入口，主聊天区域仍可显示已加载内容

#### Scenario: 回退默认工作区
- **WHEN** 当前选择的工作区已不存在
- **THEN** 页面回退到默认工作区或给出明确提示，不进入不可恢复状态

### Requirement: 聊天与简历增量渲染
`/agents/chat` 与 `/resume` SHALL 通过流式端点发送消息，并在运行过程中逐段渲染助手文本；等待首个增量、空回复、Markdown 渲染与自动滚动 MUST 与非流式体验一致。运行完成时 MUST 展示最终 `reply` 与 `suggested_actions`，并刷新会话列表、checkpoint 与上下文用量。

#### Scenario: 增量可见
- **WHEN** 客户端收到 `delta` 事件
- **THEN** 助手气泡文本随增量增长，用户无需等待运行结束即可阅读

#### Scenario: 完成后一致
- **WHEN** 客户端收到 `done` 事件
- **THEN** 气泡内容与 `done.reply` 一致，建议操作、会话标题与上下文用量按既有逻辑刷新

#### Scenario: 流失败
- **WHEN** 流以 `error` 事件结束或连接异常中断
- **THEN** 页面展示可读错误，已产生的部分回复保留，用户消息不丢失

#### Scenario: 会话失效重试
- **WHEN** 流式请求因会话不存在返回 404 且存在本地会话 id
- **THEN** 客户端沿用现有语义清空本地会话并在不带 id 的情况下重试一次

### Requirement: 流式工具状态与审批
聊天与简历界面 SHALL 在工具执行期间展示轻量状态（工具名及开始/结束），并在工具结束、运行完成或出现审批时移除该状态。收到 `approval` 事件时 MUST 复用现有审批卡片，不得显示为已完成；用户取消运行时 MUST 中止事件流并调用现有取消接口，保留已产生的部分回复。

#### Scenario: 工具状态展示
- **WHEN** 客户端收到 `tool_status` 开始事件
- **THEN** 界面显示正在执行的工具名；收到对应结束事件后移除或标记完成

#### Scenario: 审批卡片
- **WHEN** 流式运行因审批而中断
- **THEN** 界面显示既有审批卡片，且不展示“已完成”状态

#### Scenario: 取消运行
- **WHEN** 用户在流式输出过程中取消
- **THEN** 客户端中止事件流、调用取消接口，并保留已渲染的部分回复

### Requirement: 思考过程展示

`/agents/chat` 与 `/resume` 的助手气泡 SHALL 在存在思考内容时展示可折叠的「思考过程」区块。流式运行中思考内容 MUST 增量更新；正文开始或运行完成后 MAY 自动收起，但 MUST 保持可展开。历史消息 MUST 展示已持久化的思考内容；没有思考内容时 MUST NOT 渲染该区块。思考区块 MUST NOT 阻塞正文、Markdown 渲染或输入。

#### Scenario: 流式展示思考

- **WHEN** 客户端收到 `reasoning` 事件
- **THEN** 助手气泡的思考区块增量显示文本，正文尚未开始时保持展开

#### Scenario: 完成后与历史展示

- **WHEN** 运行完成或重新打开已有会话
- **THEN** 思考区块可展开查看完整思考内容，默认收起或被用户手动展开

#### Scenario: 没有思考内容

- **WHEN** 模型未返回思考内容
- **THEN** 助手气泡不显示思考区块，布局与现有行为一致

#### Scenario: 简历页同样展示

- **WHEN** 用户在 `/resume` 的会话中收到思考内容
- **THEN** 简历页展示与聊天页一致的思考区块

#### Scenario: 取消运行保留部分思考

- **WHEN** 用户在流式运行中取消
- **THEN** 已收到的思考内容保留在气泡中，与已产生的部分正文一致

### Requirement: 会话用量摘要与明细

`/agents/chat` 与 `/resume` SHALL 展示会话用量面板。紧凑摘要 MUST 展示输入 token、输出 token 与缓存命中率（可用时）；展开明细 MUST 展示总 token、缓存命中/未命中/写入 token、耗时、模型调用次数、运行数与缓存重置原因。面板 MUST NOT 展示金额或成本口径，MUST NOT 阻塞对话输入或历史浏览。

#### Scenario: 展示摘要

- **WHEN** 会话用量接口返回 token、缓存用量与缓存命中率
- **THEN** 面板摘要显示输入/输出 token 与命中率，不显示金额

#### Scenario: 展开明细

- **WHEN** 用户展开用量面板
- **THEN** 显示缓存命中/未命中/写入 token、耗时、调用次数、运行数与重置原因，不显示金额或成本口径

#### Scenario: 简历页同样展示

- **WHEN** 用户在 `/resume` 打开一个已运行的会话
- **THEN** 简历页展示与聊天页一致的使用量面板

#### Scenario: 不展示金额

- **WHEN** 用量响应包含 `cost` 或 `cost_basis`
- **THEN** 面板不渲染金额与成本口径文案

### Requirement: 用量刷新与降级

面板 MUST 在会话加载、成功运行结束、审批决策结束与 checkpoint 恢复后自动刷新，MUST NOT 提供手动刷新控件。供应商未上报缓存字段时 MUST 显示“未上报”而不是 0% 命中率；没有运行数据时 MUST 显示空状态；自动刷新失败 MUST 显示可读错误且不阻塞对话。

#### Scenario: 运行完成后刷新

- **WHEN** 一次聊天或简历运行以 completed 结束
- **THEN** 面板重新读取并展示最新用量

#### Scenario: 无手动刷新控件

- **WHEN** 用户在 `/agents/chat` 或 `/resume` 打开一个已加载的会话
- **THEN** 用量面板不显示「刷新」按钮，用量仍随会话加载、运行完成、审批决策与 checkpoint 恢复自动更新

#### Scenario: 缓存未上报

- **WHEN** 用量响应没有缓存命中率或缓存 token 全为 0 且没有上报标记
- **THEN** 面板显示“未上报”，不显示 0%

#### Scenario: 空会话

- **WHEN** 会话还没有任何运行
- **THEN** 面板显示“暂无用量”空状态，不显示错误

#### Scenario: 加载失败

- **WHEN** 自动刷新时用量接口失败
- **THEN** 面板显示可读错误（不提供重试按钮），聊天输入与历史仍可用

### Requirement: 输入框 @ 文件与会话引用

`/agents/chat` 与 `/resume` 的输入框 SHALL 支持 `@` 引用当前工作区文件或同一工作区的其他会话：选择器 MUST 提供「文件 / 会话」切换；文件选择 MUST 插入 `@path` 并携带 `file_refs`；会话选择 MUST 插入 `@session:<id>` 并携带 `session_refs`；用户消息与历史消息 MUST 把 `@path` 渲染为文件 chip、把 `@session:<id>` 渲染为会话 chip（标题来自持久化快照）。无工作区、空目录/无会话、加载失败时 MUST 显示可读状态；`@` 引用 MUST NOT 影响 `/` 技能触发。

#### Scenario: @ 打开引用选择器

- **WHEN** 用户在输入框输入 `@`
- **THEN** 页面弹出引用选择器，可在「文件」与「会话」之间切换

#### Scenario: 选择文件并发送

- **WHEN** 用户从选择器选中 `docs/spec.md` 并发送消息
- **THEN** 草稿包含 `@docs/spec.md`，请求携带 `file_refs=["docs/spec.md"]`

#### Scenario: 选择会话并发送

- **WHEN** 用户在「会话」中选择同一工作区的另一个会话并发送
- **THEN** 草稿包含该会话的 `@session:<id>` 标记，请求携带对应的 `session_refs`

#### Scenario: 消息内文件引用

- **WHEN** 用户消息或历史消息包含 `@docs/spec.md`
- **THEN** 页面把它显示为文件引用 chip，而不是普通文本

#### Scenario: 消息内会话引用

- **WHEN** 用户消息或历史消息包含 `@session:<id>`
- **THEN** 页面把它显示为「会话：标题」chip，标题来自该消息的持久化引用快照

#### Scenario: 会话列表排除当前会话

- **WHEN** 用户打开「会话」列表
- **THEN** 列出当前工作区所有 agent 的会话，但排除当前正在打开的会话

#### Scenario: 简历页同样支持

- **WHEN** 用户在 `/resume` 输入 `@` 并选择文件或会话
- **THEN** 简历页与聊天页行为一致

#### Scenario: 无工作区或读取失败

- **WHEN** 当前没有工作区，或文件/会话列表加载失败
- **THEN** 选择器显示可读提示，不阻塞用户继续输入或发送普通文本

#### Scenario: 与 / 技能共存

- **WHEN** 用户在输入框同时使用 `/skill-name` 和 `@` 引用
- **THEN** 技能绑定、文件引用与会话引用都生效，互不覆盖

### Requirement: 流式运行中的用量实时更新

`/agents/chat` 与 `/resume` 的用量面板 SHALL 在流式运行过程中消费服务端 `usage` 事件并更新；每次模型调用结束后 MUST 展示包含本次运行已产生用量的会话累计值，MUST NOT 等到运行结束才显示。运行以 completed 结束后 MUST 以 `/usage` 聚合结果为准；审批中断时 MUST 保留最后一次实时快照，不得回退为不含本次运行的旧值。

#### Scenario: 流式更新

- **WHEN** 流式运行中一次模型调用结束并收到 `usage` 事件
- **THEN** 面板显示更新后的累计 token、缓存用量与缓存命中率，无需手动刷新

#### Scenario: 完成校正

- **WHEN** 一次聊天或简历运行以 completed 结束
- **THEN** 面板以 `/usage` 聚合结果重新加载并覆盖实时快照

#### Scenario: 审批中断保留快照

- **WHEN** 流式运行以 requires_approval 中断
- **THEN** 面板保留最后一次实时快照，不回退到不含本次运行的聚合值

### Requirement: 缓存重置原因可读

面板 MUST 把 `cache_reset_reasons` 的键映射为可读标签；没有重置原因时 MUST 隐藏该区块。

#### Scenario: 重置原因

- **WHEN** 用量响应返回压缩、memory、前缀、模型或供应商变化的重置计数
- **THEN** 面板以可读标签展示计数

#### Scenario: 无重置原因

- **WHEN** 响应没有缓存重置原因
- **THEN** 面板不展示重置原因区块

### Requirement: 对话控制栏统一布局

`/agents/chat` 与 `/resume` SHALL 使用同一条单行控制栏承载模型/思考、技能、知识库、联网搜索与历史入口。控制栏 MUST 保持单行，不因控件宽度产生参差换行；技能、知识库、联网搜索 MUST 以同高 chip 常驻可见；搜索源 MUST 通过联网搜索 chip 的附加下拉访问；检查点 MUST 通过始终可见的「历史」按钮访问。MUST NOT 把主功能收进通用「更多」菜单。窄屏时控制栏 MAY 横向滚动，但 MUST 保留全部主功能且顺序不变。

#### Scenario: 单行展示

- **WHEN** 用户打开 `/agents/chat` 或 `/resume`
- **THEN** 模型/思考、技能、知识库、联网搜索与「历史」按钮在同一行展示，主功能常驻可见，不出现第二行参差控件

#### Scenario: 搜索源下拉

- **WHEN** 联网搜索可用且存在多个搜索源
- **THEN** 用户可从联网搜索 chip 旁的 `▾` 下拉选择搜索源，主开关与 chip 仍保持可见

#### Scenario: 历史入口

- **WHEN** 用户点击「历史」按钮
- **THEN** 打开历史 / 回退抽屉，主功能控件仍保留在控制栏

#### Scenario: 窄屏不换行

- **WHEN** 可用宽度不足
- **THEN** 控制栏在栏内横向滚动，主功能控件不换成第二行、不被隐藏，顺序保持不变

#### Scenario: 控件行为不变

- **WHEN** 用户在控制栏切换模型、思考等级、技能、知识库或联网搜索
- **THEN** 仍使用既有接口持久化并立即生效，与改动前一致

### Requirement: 简历列表紧凑布局

`/resume` 的「我的简历」SHALL 以紧凑列表展示，至少显示标题与更新时间；选中项 MUST 有明确的选中态。每行的删除入口 MUST 收进 `⋯` 菜单并要求二次确认，MUST NOT 常驻红色删除按钮。列表标题栏 SHOULD 显示简历数量。

#### Scenario: 紧凑列表

- **WHEN** 用户有多份简历
- **THEN** 列表以紧凑行展示标题与更新时间，当前打开的简历有左侧高亮选中态

#### Scenario: 删除入口

- **WHEN** 用户点击某行的 `⋯` 并选择删除
- **THEN** 仍要求二次确认，确认后删除并刷新列表

#### Scenario: 空列表

- **WHEN** 用户还没有简历
- **THEN** 列表显示引导文案，提示在对话中让 AI 保存简历

#### Scenario: 数量展示

- **WHEN** 简历列表加载完成
- **THEN** 「我的简历」标题旁显示当前简历数量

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

### Requirement: 空状态不重复新建入口

当前 agent 没有会话时，侧栏 MUST 显示空状态，并保留会话列表上方的常驻「+ 新建会话」入口；空状态内部 MUST NOT 再渲染重复的「新建会话」按钮。点击常驻入口 MUST 继续执行原有的新建会话行为：清空当前对话与输入草稿，即使 URL 已经没有 `session` 也必须生效。

#### Scenario: 空状态只有顶部入口

- **WHEN** 当前 agent 在所选工作区没有任何会话
- **THEN** 侧栏显示空状态，但空状态内不出现第二个「新建会话」按钮；顶部「+ 新建会话」仍可用

#### Scenario: 有会话时入口不变

- **WHEN** 当前 agent 已有会话
- **THEN** 顶部「+ 新建会话」保持可用，会话列表正常展示

#### Scenario: 点击顶部入口

- **WHEN** 用户点击顶部「+ 新建会话」
- **THEN** 当前会话被清空，首次发送时按原有流程创建新会话

#### Scenario: 已在无会话状态点击入口

- **WHEN** URL 已经没有 `session`，但输入框中仍有草稿文本或粘贴附件
- **THEN** 点击顶部入口 MUST 清空输入框与附件、丢弃在途粘贴上传，并让输入框获得焦点；MUST NOT 因 URL 未变化而静默无响应
