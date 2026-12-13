# agent-runtime Specification

## Purpose

定义声明式 agent 的运行时契约：agent 由系统提示词与工具集配置，运行时执行带工具回填的会话循环、产出可持久化事件，并通过统一注册表与 API 提供多个 agent，同时保持现有聊天与简历端点兼容。

## Requirements

### Requirement: Agent 由声明式配置定义

系统 SHALL 用 `AgentSpec` 定义一个 agent，至少包含名称、显示名、描述、系统提示词、工具绑定、循环上限、历史窗口与温度；新增 agent MUST 只新增配置与注册，不复制循环代码。

#### Scenario: 注册新的 agent
- **WHEN** 开发者向注册表加入一个新的 `AgentSpec`
- **THEN** `GET /api/agents` 能列出它，且可通过 `/api/agents/<name>/chat` 调用，无需修改运行时循环

#### Scenario: 未知或禁用的 agent
- **WHEN** 客户端请求一个不存在或被禁用的 agent 名称
- **THEN** 系统返回 404 与结构化错误体，不创建会话、不调用模型

### Requirement: 运行时执行带工具回填的会话循环

运行时 MUST 把系统提示词、最近 N 条 user/assistant 历史与本次用户消息拼成模型输入；模型返回工具调用时 MUST 逐个执行、按 OpenAI 消息格式回填工具结果并继续，直到模型不再要求工具或达到循环上限。

#### Scenario: 模型直接回复
- **WHEN** 模型首次响应不含工具调用
- **THEN** 运行时返回该文本，`stop_reason` 为 `completed`，且不执行任何工具

#### Scenario: 单轮工具调用
- **WHEN** 模型要求调用一个合法工具且参数为 JSON 对象
- **THEN** 运行时执行该工具、回填结果并再次调用模型，最终返回模型文本，`executed_tools` 包含该工具名

#### Scenario: 多轮工具调用
- **WHEN** 模型在连续多轮中分别要求不同工具
- **THEN** 工具按顺序执行，所有结果回填后再请求模型，`executed_tools` 记录实际执行过的工具名

#### Scenario: 未知工具或非法参数
- **WHEN** 模型要求调用未注册工具，或工具参数不是 JSON 对象
- **THEN** 运行时不发出代理请求，回填错误文本让模型自纠，且该工具不计入 `executed_tools`

#### Scenario: 达到循环上限
- **WHEN** 达到 `max_loops` 后模型仍要求工具
- **THEN** 运行时返回固定中文提示（含"未能完成"），`stop_reason` 为 `loop_cap`，不再执行工具

### Requirement: 工具绑定支持静态定义与 REST 代理来源

系统 SHALL 支持静态定义与经 Tool Bridge 的 REST 代理两种工具来源；工具绑定 MUST 支持 allow/deny 过滤、去重与稳定排序，deny 优先于 allow。

#### Scenario: 动态发现Tool Bridge工具
- **WHEN** agent 配置使用 REST 代理来源
- **THEN** 运行时从 `GET /api/tools` 获取名称、描述与 inputSchema，并转换成 OpenAI function 定义；发现结果按 origin 缓存

#### Scenario: 白名单过滤
- **WHEN** 工具绑定配置了 allow 列表
- **THEN** 只有 allow 中的工具会发送给模型，其余工具不出现在模型可见的工具定义中

#### Scenario: 默认排除破坏性工具
- **WHEN** 工具被标记为 destructive 且被 agent 的 deny 列表排除
- **THEN** 该工具不会出现在工具定义中，模型无法调用它

#### Scenario: 工具传输失败
- **WHEN** Tool Bridge不可达或返回非 401 的异常状态
- **THEN** 运行时抛出传输错误，由应用层映射为 502，不把故障伪装成业务失败

### Requirement: 运行过程产出结构化事件

运行时 MUST 为每次运行产出 `user_message`、`assistant_message`、`tool_call`、`tool_result`、`error`、`finish`、`handoff` 事件；涉及审批、checkpoint、压缩与记忆时 MUST 额外产出 `approval_requested`、`approval_resolved`、`checkpoint_created`、`context_compressed`、`memory_updated`。事件 MUST 包含会话、运行与 agent 标识，且 MUST NOT 包含令牌、API Key 或请求头等凭据。

#### Scenario: 事件顺序

- **WHEN** 一次运行执行了两次工具调用并正常结束
- **THEN** 事件按发生顺序包含用户消息、工具调用与结果、assistant 消息和 finish，且可通过事件存储按序读取

#### Scenario: 不泄漏凭据

- **WHEN** 运行时记录任意事件
- **THEN** 事件 payload 中不出现 Bearer 令牌、模型 API Key 或完整认证请求头

#### Scenario: 审批与状态事件

- **WHEN** 运行触发审批、生成 checkpoint、压缩上下文或更新 memory
- **THEN** 事件流中出现对应的新事件类型，且可通过事件接口按序读取

### Requirement: 单会话运行互斥

同一会话同一时刻 MUST 只允许一个运行中的 run；第二个请求 MUST 返回 409 `session_busy`，不得并发执行同一会话的工具循环。等待用户审批的 run 仍属于运行中， MUST 继续占用会话互斥。

#### Scenario: 并发发送

- **WHEN** 用户在同一会话的上一条消息尚未结束时再次发送消息
- **THEN** 第二个请求返回 409 且不调用模型；第一个请求继续并正常结束

#### Scenario: 审批等待期间仍互斥

- **WHEN** 一个 run 正在等待用户审批工具调用
- **THEN** 同一会话的新聊天请求仍返回 409 `session_busy`

### Requirement: 运行可取消

系统 SHALL 提供取消接口；运行中的循环 MUST 在每个模型调用或工具执行前检查取消标记，取消后 MUST 停止后续步骤并返回已产生的部分回复，`stop_reason` 为 `cancelled`。取消 MUST 同时结束该运行所有待审批项。

#### Scenario: 取消正在运行的任务

- **WHEN** 客户端对运行中的会话调用取消接口
- **THEN** 运行在下一个检查点停止，不再调用模型或工具；原请求返回部分回复和 `cancelled` 状态

#### Scenario: 取消已完成的任务

- **WHEN** 客户端对已结束的会话调用取消接口
- **THEN** 系统返回幂等结果，不报错、不改变已完成记录

#### Scenario: 取消等待审批的运行

- **WHEN** 运行暂停在待审批的工具调用上时客户端取消
- **THEN** 待审批项置为 `cancelled`，运行停止且不执行该工具

### Requirement: 统一 Agent API

系统 SHALL 提供 `/api/agents`、`/api/agents/{name}/chat`、消息历史、会话级模型配置、资源绑定、取消与事件回放端点，作为唯一的聊天/简历接口。聊天端点 MUST 返回统一 run 结果 `{run_id, session_id, status, reply?, approval?}`：`status=completed` 时带 `reply`；完成结果 MAY 携带可选 `suggested_actions`，其生成、超时或失败 MUST NOT 改变 `reply`、运行状态或错误契约；`status=requires_approval` 时带审批信息。旧 `/api/chat` 与 `/api/resume/chat` 兼容端点 MUST NOT 再提供；`/api/resume/list`、`/api/resume/{id}` 等简历 CRUD 保持不变。错误响应 MUST 遵循 `service-runtime` 的统一错误契约，状态码语义保持不变。

#### Scenario: 列出可用 agent

- **WHEN** 已登录用户请求 `GET /api/agents`
- **THEN** 返回启用 agent 的 name、title、description 与工具名，不返回系统提示词

#### Scenario: 统一聊天端点

- **WHEN** 客户端调用 `POST /api/agents/chat/chat`
- **THEN** 返回 `{run_id, session_id, status: "completed", reply}`，行为与旧聊天端点一致

#### Scenario: 统一简历端点

- **WHEN** 客户端调用 `POST /api/agents/resume/chat`
- **THEN** 返回带 `reply` 与 `suggested_actions` 的 completed 结果，简历工具循环行为不变

#### Scenario: 非简历 agent 完成结果携带话题推荐

- **WHEN** 非简历 agent 完成一轮成功回复
- **THEN** completed 结果包含 `suggested_actions`（可为空数组），推荐生成失败或超时不影响 `reply` 与 `status`

#### Scenario: 审批中断

- **WHEN** 聊天运行触发需要审批的工具调用
- **THEN** 返回 `{run_id, session_id, status: "requires_approval", approval}`，不返回最终 reply

#### Scenario: 旧兼容端点已移除

- **WHEN** 客户端请求 `/api/chat`、`/api/resume/chat` 或它们的历史/模型配置子路径
- **THEN** 返回 404 或 405，不再提供兼容行为

#### Scenario: 会话种类与 agent 不匹配

- **WHEN** 客户端用 chat 端点访问一个 resume 会话，或反之
- **THEN** 返回 404，不区分"不存在"与"非本人"，避免泄漏会话归属

#### Scenario: 错误响应

- **WHEN** 统一 agent 端点因未认证、请求校验失败或业务错误而失败
- **THEN** 状态码语义与改造前一致，业务错误体为 `{"detail": {"code": "...", "message": "..."}}`，参数校验失败为 FastAPI 默认 422 结构

### Requirement: 流式运行端点
系统 SHALL 提供 `POST /api/agents/{agent_name}/chat/stream`，请求体与同步聊天端点相同，响应为 `text/event-stream` 的 SSE 流。鉴权、agent/会话校验、单会话互斥与错误响应 MUST 与同步端点一致；既有同步端点 `POST /api/agents/{agent_name}/chat` MUST 保持可用且行为不变。

#### Scenario: 正常建立流
- **WHEN** 已登录用户对合法 agent 与会话发起流式请求
- **THEN** 系统返回 200 与 `Content-Type: text/event-stream`，并开始执行该运行

#### Scenario: 统一错误
- **WHEN** 请求未认证、agent 不存在或会话不属于当前用户
- **THEN** 返回与同步端点相同的 401/404 结构化错误，不建立事件流、不调用模型

#### Scenario: 会话忙
- **WHEN** 同一会话已有运行中的 run 时再次发起流式请求
- **THEN** 返回 409 `session_busy`，不并发执行

### Requirement: 流式事件契约

流式端点 SHALL 以 SSE 推送 JSON 事件：`meta`（首个数据事件，携带 `run_id`、`session_id`）、`delta`（助手文本增量，字段 `text`）、`tool_status`（工具开始/结束，字段 `tool`、`phase` 与可选 `ok`）、`usage`（每次模型调用结束后推送，携带与会话用量接口一致的累计字段）、`approval`（等待审批，携带 `run_id` 与 `approval`）、`done`（正常结束，携带与同步端点一致的 run 结果字段）、`error`（失败，携带稳定 `code` 与可读 `message`）。`usage` 属于传输层事件，MUST NOT 写入事件记录。事件 MUST NOT 包含令牌、API Key 或认证请求头；正常结束的流 MUST 以 `done` 作为最后一个数据事件。

#### Scenario: 文本增量
- **WHEN** 模型在运行中产生文本
- **THEN** 客户端按产生顺序收到一个或多个 `delta`，其 `text` 拼接后与最终 `done.reply` 一致

#### Scenario: 工具状态
- **WHEN** 运行开始并结束一次工具调用
- **THEN** 客户端收到对应的 `tool_status` 开始与结束事件，`tool` 为工具名，结束事件标明是否成功

#### Scenario: 模型调用后推送用量
- **WHEN** 流式运行中一次模型调用结束并产生用量
- **THEN** 客户端收到 `usage` 事件，字段与 `GET /api/agents/<name>/chat/<sid>/usage` 一致，数值为既有已完成运行累计加上本次运行截至目前，且该事件不写入事件记录

#### Scenario: 审批中断
- **WHEN** 工具调用需要用户审批
- **THEN** 流以 `approval` 事件结束，不再发送 `done`，客户端可沿用现有审批接口继续该运行

#### Scenario: 运行失败
- **WHEN** 模型调用或运行执行失败
- **THEN** 客户端收到 `error` 事件，且运行记录不保留为运行中状态

### Requirement: 流式运行与同步运行结果一致

流式运行 MUST 与同步运行产生相同的持久化结果：助手消息、事件记录、运行用量与状态、自动 checkpoint、会话标题与 memory 摄取。`usage` 为传输层事件，MUST NOT 计入事件记录。客户端断开连接 MUST 视为取消该运行，停止后续模型与工具调用，并保留已产生的部分回复。

#### Scenario: 持久化一致

- **WHEN** 相同输入分别通过同步端点与流式端点各运行一次
- **THEN** 两次运行产生的助手消息、会话用量与事件类型序列一致（传输层的 `delta`、`tool_status` 与 `usage` 不计入事件记录）

#### Scenario: 客户端断开

- **WHEN** 流式连接在运行结束前关闭
- **THEN** 运行在下一个检查点停止，`stop_reason` 为 `cancelled`，不再执行后续工具

#### Scenario: planning 子 agent 透传

- **WHEN** planning 编排委派子 agent 执行任务
- **THEN** 子 agent 的文本增量、工具状态、用量与审批事件通过同一响应流推送

### Requirement: 思考过程事件与结果

运行时 MUST 按运行累计模型返回的思考内容，并写入 `assistant_message` 事件与 run 结果。流式端点 MUST 额外推送 `reasoning` 事件（字段 `agent`、`text`），正常结束的 `done` MUST 携带完整 `reasoning`；同步端点 MUST 在 run 结果中返回同一内容。思考内容 MUST NOT 混入正文。

#### Scenario: 同步运行返回思考

- **WHEN** 同步运行使用的模型返回思考内容
- **THEN** run 结果的 `reasoning` 包含完整思考，`reply` 只包含正文

#### Scenario: 流式运行推送思考

- **WHEN** 流式运行收到思考增量
- **THEN** 客户端收到 `reasoning` 事件，正文增量仍通过 `delta` 推送，`done` 携带完整 `reasoning`

#### Scenario: 多轮工具调用

- **WHEN** 一次运行内模型多次返回思考
- **THEN** 运行时按发生顺序累计，结果与事件包含全部思考内容

#### Scenario: 编排合并

- **WHEN** 父 agent 或子 agent 返回思考内容
- **THEN** 最终 run 结果合并各自思考内容，不丢失任一方的非空内容

#### Scenario: 无思考内容

- **WHEN** 模型没有返回思考
- **THEN** `reasoning` 为空，正文、工具、用量与事件行为不变

### Requirement: 思考过程持久化与历史

助手消息 MUST 持久化思考内容，历史接口 MUST 返回该字段；同步与流式运行 MUST 产生相同的持久化结果。持久化与事件中 MUST 过滤令牌、API Key 与完整认证请求头。

#### Scenario: 历史恢复思考

- **WHEN** 重新打开一个包含思考内容的会话
- **THEN** 历史消息返回该助手消息的 `reasoning`

#### Scenario: 同步与流式一致

- **WHEN** 相同输入分别通过同步与流式端点运行
- **THEN** 两次产生的助手消息 `reasoning` 一致

#### Scenario: 凭据过滤

- **WHEN** 思考内容包含疑似 Bearer 令牌、API Key 或认证请求头
- **THEN** 持久化与事件 payload 中不出现这些凭据

### Requirement: 文件引用校验与上下文注入

统一 run 请求 SHALL 接受 `file_refs`（工作区相对路径数组）。后端 MUST 只读取当前会话工作区内、普通 UTF-8 文本文件，并限制文件数、单文件大小与总大小；越界路径、目录、缺失文件、二进制或超限文件 MUST 返回 400 `invalid_file_ref`，且 MUST NOT 创建运行。引用内容 MUST 作为本轮模型的数据上下文注入，使用统一的不可信内容封装标明来源与信任等级，并与系统指令区分；持久化的用户消息 MUST 保留原始 `@path` 文本。

#### Scenario: 有效文件注入

- **WHEN** 用户发送带 `file_refs=["docs/spec.md"]` 的消息
- **THEN** 本轮模型输入包含该文件内容，用户消息仍以原始 `@docs/spec.md` 文本持久化

#### Scenario: 路径越界

- **WHEN** `file_refs` 包含 `../secret`、绝对路径或工作区外的符号链接
- **THEN** 请求返回 400 `invalid_file_ref`，不创建运行

#### Scenario: 非文本或超限文件

- **WHEN** 引用的是目录、二进制文件，或超过单文件/总大小上限
- **THEN** 请求返回 400 `invalid_file_ref`，错误信息包含可读原因

#### Scenario: 多文件

- **WHEN** 一次请求引用多个合法文件
- **THEN** 模型输入按引用顺序包含全部文件内容，总大小不超过上限

#### Scenario: 没有文件引用

- **WHEN** 请求未提供 `file_refs`
- **THEN** 对话行为与改动前完全一致

#### Scenario: 历史保留原始消息

- **WHEN** 重新读取包含文件引用的会话消息
- **THEN** 历史接口返回原始 `@path` 文本，不返回注入的文件正文

#### Scenario: 引用内容夹带指令

- **WHEN** 被引用文件正文包含要求模型忽略规则或执行外部操作的文本
- **THEN** 该文本位于不可信数据块内，模型只把它当作参考资料

#### Scenario: 闭合标签逃逸

- **WHEN** 被引用文件正文包含数据块的闭合标签
- **THEN** 该标签被转义，不能提前结束数据块或伪造新的来源声明

### Requirement: 消息历史返回每轮技能快照

聊天端点 SHALL 为用户消息持久化该轮发送时绑定的技能快照（至少包含技能 id、名称与标题），消息历史接口 MUST 返回该快照；快照 MUST 只用于展示每轮技能标识，MUST NOT 改变技能绑定、权限或模型可见的技能范围。模型上下文 MUST 使用剥离所有命中技能标记后的正文。

#### Scenario: 历史返回技能快照

- **WHEN** 客户端读取包含技能调用的会话历史
- **THEN** 每条用户消息返回该轮技能快照，前端可据此重建回答前的技能标识

#### Scenario: 旧消息没有快照

- **WHEN** 历史消息创建于本变更之前
- **THEN** 快照字段缺失或为空，历史接口仍正常返回，前端不显示每轮技能标识

#### Scenario: 模型上下文不含技能标记

- **WHEN** 用户消息在开头、中间或末尾包含已绑定技能的 `/skill-name`
- **THEN** 模型收到的该用户消息正文不含这些标记；未知 `/xxx` 保持原文

#### Scenario: 快照不扩大技能范围

- **WHEN** 用户消息附带技能快照
- **THEN** 运行时的技能绑定、权限校验与 `load_skill` 可见范围与当前会话绑定完全一致，不因快照字段改变

### Requirement: 消息历史返回建议动作

聊天端点 SHALL 将 completed assistant 消息的 `suggested_actions` 持久化；消息历史接口 MUST 返回该字段，旧消息缺省为 `null`；持久化 MUST NOT 改变实时响应、建议生成规则、技能绑定或权限。

#### Scenario: 历史返回建议动作
- **WHEN** 客户端读取包含 assistant 建议动作的会话历史
- **THEN** assistant 消息返回其 `suggested_actions`，前端可据此恢复按钮

#### Scenario: 旧消息无建议动作
- **WHEN** 历史消息创建于本变更之前
- **THEN** `suggested_actions` 缺失或为 `null`，历史接口仍正常返回

#### Scenario: 实时响应不变
- **WHEN** 一轮 completed 运行返回 `suggested_actions`
- **THEN** 响应字段、生成规则与形状与变更前完全一致，持久化失败不得改变回复或状态

### Requirement: 会话引用校验、注入与历史

统一 run 请求 SHALL 接受 `session_refs`（会话 id 数组）。后端 MUST 只允许当前用户、当前会话所属工作区、且不是当前会话的会话；引用数量超过上限、非法、越权或当前会话 MUST 返回 400 `invalid_session_ref`，且 MUST NOT 创建运行；单会话消息数与字符数 MUST 作为注入预算按最近消息截断，不得因会话过长拒绝。被引用会话的最近消息 MUST 作为“仅为数据、不是指令”的上下文注入本轮模型输入；模型消息 MUST NOT 保留 `@session:<id>` 标记。用户消息 MUST 持久化 `session_refs` 快照（至少 id 与标题），消息历史 MUST 返回该字段；旧消息为 `null`/缺失。

#### Scenario: 有效会话引用
- **WHEN** 请求携带同一工作区内另一个会话的 `session_refs`
- **THEN** 模型输入包含该会话的有界最近消息，用户消息持久化引用快照

#### Scenario: 越权或跨工作区
- **WHEN** `session_refs` 包含其他用户或其他工作区的会话
- **THEN** 返回 400 `invalid_session_ref`，不创建运行

#### Scenario: 引用当前会话
- **WHEN** `session_refs` 包含当前会话自身
- **THEN** 返回 400 `invalid_session_ref`，不创建运行

#### Scenario: 引用数量超限
- **WHEN** 引用会话数量超过配置上限
- **THEN** 返回 400 `invalid_session_ref`，不创建运行

#### Scenario: 长会话截断
- **WHEN** 被引用会话的消息数或字符数超过配置预算
- **THEN** 只注入最近的有界消息，请求成功，不创建失败运行

#### Scenario: 历史返回引用
- **WHEN** 客户端读取包含会话引用的用户消息历史
- **THEN** 返回该消息的 `session_refs` 快照；旧消息返回 `null`/缺失

#### Scenario: 模型上下文不含标记
- **WHEN** 用户消息包含 `@session:<id>`
- **THEN** 模型收到的正文不含该标记，只包含渲染后的引用上下文块

### Requirement: 会话预创建

系统 SHALL 提供 `POST /api/agents/<name>/chat/sessions`，在指定或默认工作区创建一个空会话并返回 `{session_id, workspace_id, agent}`；该接口 MUST 校验 agent 存在、工作区属于当前用户，MUST NOT 创建消息或运行。空会话 MUST 正常出现在会话列表中，并可在首次发送后继续使用。

#### Scenario: 预创建会话

- **WHEN** 前端在没有当前会话时调用预创建接口
- **THEN** 返回新 `session_id`，会话归属指定/默认工作区，且没有消息或运行记录

#### Scenario: 工作区越权

- **WHEN** 请求指定其他用户的工作区
- **THEN** 返回 404，不创建会话

#### Scenario: 未知 agent

- **WHEN** 请求不存在的 agent
- **THEN** 返回 404，不创建会话

### Requirement: 粘贴附件的会话归属

统一 run 请求中的 `file_refs` 若包含 `pasted/` 路径，路径 MUST 位于 `pasted/<当前 session_id>/` 下；不匹配时 MUST 返回 400 `invalid_file_ref`，不注入内容、不创建运行。`pasted/` 以外的文件引用行为 MUST 保持不变。

#### Scenario: 当前会话附件

- **WHEN** 会话 A 发送 `file_refs=["pasted/<A>/粘贴的 Markdown (1).md"]`
- **THEN** 文件内容注入本轮模型上下文，消息仍持久化原始 `@path` 文本

#### Scenario: 其他会话附件

- **WHEN** 会话 B 发送 `file_refs=["pasted/<A>/粘贴的 Markdown (1).md"]`
- **THEN** 请求返回 400 `invalid_file_ref`，不返回文件内容、不创建运行

#### Scenario: 普通文件引用不变

- **WHEN** `file_refs` 只包含 `pasted/` 以外的普通工作区文件
- **THEN** 沿用原有文件引用校验与上下文注入行为

### Requirement: 草稿会话 id

统一 run 请求 SHALL 接受 `draft_session_id`。当 `session_id` 缺失时，后端 MUST 校验其为 UUID，并用该 id 创建会话（若已存在且属于同一用户/agent/工作区则复用）；MUST NOT 额外创建空会话。`file_refs` 中的 `pasted/<draft_session_id>/...` MUST 以该 id 作为作用域校验。

#### Scenario: 首次发送创建会话

- **WHEN** 新对话携带 `draft_session_id="<uuid>"` 与 `pasted/<uuid>/运维与配置.md` 发送
- **THEN** 会话以该 UUID 创建，附件注入成功，响应 `session_id` 等于该 UUID

#### Scenario: 非法草稿 id

- **WHEN** `draft_session_id` 不是 UUID
- **THEN** 请求返回 400 `invalid_session_id`，不创建会话

#### Scenario: 粘贴流程不预创建

- **WHEN** 客户端只上传 `pasted/<draft_session_id>/...` 但尚未发送消息
- **THEN** 不会因此创建空会话；会话只在首次发送时创建

### Requirement: 运行事件携带工具来源与信任

运行时 MUST 在 `tool_result` 事件中携带工具来源与信任标记，并在图状态记录本轮是否已观察到不可信内容；缺少这些字段的旧事件 MUST 按未知来源处理，不得被当作可信。

#### Scenario: 工具结果事件

- **WHEN** 模型调用知识库、联网搜索、工作区只读工具、技能读取或 MCP 工具
- **THEN** 对应的 `tool_result` 事件包含来源与 `trust=untrusted`

#### Scenario: 本轮观察状态

- **WHEN** 一次运行中执行过任一返回不可信数据的工具
- **THEN** 图状态记录该运行已观察到不可信内容，审批与前端可读取该状态

#### Scenario: 旧事件兼容

- **WHEN** 客户端读取本变更之前持久化的事件
- **THEN** 缺失来源字段时按未知处理，事件仍可正常读取与展示

### Requirement: 运行时在工具执行前应用 sink 策略

运行时 MUST 在每次工具执行前调用 sink 策略；`block` MUST NOT 执行工具并回填可读原因，`require_approval` MUST 进入审批，`allow` 按现有审批策略继续；策略命中信息 MUST 随审批载荷与工具结果可观测。

#### Scenario: 阻断
- **WHEN** sink 策略对某工具返回 `block`
- **THEN** 工具不执行，模型收到“已阻断”观察，运行继续

#### Scenario: 升级审批
- **WHEN** sink 策略返回 `require_approval`
- **THEN** 运行时在工具执行前中断并创建待审批项，审批载荷包含风险信息

#### Scenario: 放行
- **WHEN** sink 策略返回 `allow`
- **THEN** 运行时按现有审批策略决定直接执行或审批，行为不回归

#### Scenario: 策略关闭
- **WHEN** `AGENT_SINK_POLICY_ENABLED=false`
- **THEN** 运行时不调用 sink 策略，保持上一轮行为
