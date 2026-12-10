# Design

## Context

当前产品级 checkpoint 只在一次运行成功结束后创建（`_run_agent_turn` 或审批恢复的 `_resume_run` 收尾），记录消息/事件游标、快照状态与 LangGraph thread/checkpoint id；回退时按游标截断业务表并从目标 LangGraph checkpoint fork。LangGraph 自身在每个图步骤都有内部 checkpoint，但不进入产品列表。动机见 `proposal.md`，行为契约见 delta spec。

## Goals / Non-Goals

**Goals:**

- 移除手动创建入口与接口。
- 在工具调用后、上下文压缩前、审批中断前、轮末自动创建产品级 checkpoint。
- 每个 checkpoint 带阶段标识与可读标签，列表可见、可回退。
- 不改变快照范围、权限校验、LangGraph append-only 历史与现有回退恢复逻辑。
- 无数据库 schema 迁移。

**Non-Goals:**

- 不为每次模型调用单独创建 checkpoint（列表噪音大，且工具调用后的边界已覆盖）。
- 不暴露 LangGraph 每个内部 super-step 到产品列表。
- 不改变“运行中禁止回退（409）”的约束。
- 不重写简历/资源/摘要的恢复算法。

## Decisions

### D1：触发点与时机

- **工具调用后**：在运行事件 sink 中，`tool_result` 事件成功写入事件表之后创建；阶段 `tool_result`，标签包含工具名。事件游标覆盖本次工具结果。
- **上下文压缩前**：在 `_make_prepare_hook` 中，`compress_context` 返回且 `stats.compressed` 为真后、`save_summary` 与 `context_compressed` 事件之前创建；阶段 `before_compression`。此时图状态尚未应用压缩结果，快照读取的是压缩前摘要与游标。
- **审批中断前**：在捕获 `AgentInterrupted` 后、写入 `approval_requested` 事件之前创建；阶段 `before_approval`。审批行与后续审批事件都在 checkpoint 之后，回退时会被截断。
- **轮末**：保留现有成功运行结束后的创建逻辑，阶段 `turn_end`。
- 失败、取消、被拒绝的运行仍不创建 checkpoint；`requires_approval` 中断本身只创建 `before_approval`，不创建轮末 checkpoint。

### D2：独立会话、尽力而为

轮内创建发生在图运行或审批收尾过程中，不能提交运行主会话的事务。checkpoint 创建统一使用 `app.state.sessionmaker()` 打开独立会话，并复用 `_create_checkpoint` 的快照逻辑。创建失败只记录 warning，不阻断模型调用、工具执行或审批返回。

工具结果事件由 `EventStore.append` 自行 commit，独立会话可读到最新事件与游标；压缩前与审批前的创建点也位于对应事件写入之前。

### D3：阶段元数据写入现有 `state` JSON

`agent_checkpoints` 表不新增列。`stage` 写入 checkpoint 的 `state` JSON（例如 `state["stage"] = "tool_result"`），`label` 使用现有列。列表接口在 `_public` 中从 `state` 读取 `stage` 返回；历史 checkpoint 没有 `stage` 时返回空值，前端按旧行为展示。

阶段取值固定为 `turn_end`、`tool_result`、`before_compression`、`before_approval`；历史 `kind=manual` 仍保留其类型与标签。

### D4：轮内回退复用现有截断与 fork

回退仍要求会话没有 running run。`delete_after` 按消息/事件游标删除之后的消息、事件、审批与后续 checkpoint；轮内 checkpoint 所属 run 的 `started_at` 早于 checkpoint，因此 run 记录保留作为审计（token 消耗仍可在用量中体现），但该 run 后续的 assistant 消息与事件会被截断。回退后追加“已回退到检查点”的消息，并将会话活动 thread 指向从目标 LangGraph checkpoint fork 出的新 thread；下一次运行从该 thread 继续。

### D5：前端展示

`CheckpointPanel` 删除创建行、标签输入、`creating` 与 `create` 事件；列表继续按时间倒序展示自动/历史手动类型、可读标签（「工具 list_resumes」「审批 save_resume」「上下文压缩」「本轮结束」）、时间与回退按钮，不再使用「工具后 / 审批前」这类阶段后缀。空状态文案改为“成功运行、工具调用、压缩或审批前后会自动创建”。轮内 checkpoint 与轮末 checkpoint 使用同一回退入口。

### D6：为什么不为每次模型调用创建

一次模型调用结束后通常紧接工具执行；工具结果后的 checkpoint 已经覆盖该执行边界。单独按模型调用创建会让一轮内的 checkpoint 数量翻倍，增加快照开销与列表噪音，且没有额外的回退价值。

### D7：检查点按消息位置内联到对话流

产品级 checkpoint 的 `message_id` 与消息 id 对齐：前端 `mapHistory` 保留消息 `id`，并在运行完成后重新拉取历史，让本轮乐观插入的消息也拿到 id。前端按 `message_id` 分组展示：工具后/压缩前/审批前的 checkpoint 挂在用户消息之后，轮末 checkpoint 挂在 assistant 消息之后；同一消息下按类别分行展示——「工具 · <工具名>」一行、「审批 · <工具名>」一行，压缩与轮末各自一行，不再把工具和审批合并成同一行。找不到匹配消息的 checkpoint（例如审批暂停时历史尚未重载）统一放在对话末尾，避免丢失。对话顶部不再放独立检查点面板；工具栏「检查点」按钮只切换内联标记的显示。审批卡片保持在暂停的对话轮次内（chat-list 中最后一条消息之后、工具状态与建议动作之前），不移动到顶部或输入区；如界面需要，添加「本轮暂停」步骤标识。

### D8：审批结果作为持久化 tool 消息回显

`_decide_approval` 在决策成功、恢复运行之前追加一条 `role="tool"` 的消息：批准为「审批 save_resume：已批准」，拒绝为「审批 save_resume：已拒绝（原因：…）」。模型上下文构建只取 user/assistant，tool 消息不进入模型输入；前端 `mapHistory` 将 tool 角色映射为对话内的审批结果提示，不当作普通 user/assistant 气泡。该消息位于 `before_approval` checkpoint 之后，回退到审批前 checkpoint 时由 `delete_after` 一并删除；轮末 checkpoint 则包含它。

### D9：工具/审批展示为步骤，检查点退到二级历史

对话流只展示动作步骤：工具步骤（`工具 · list_resumes`）与审批步骤（`审批 · save_resume · 已批准/已拒绝`）。审批步骤由 `role="tool"` 的审批结果消息渲染，并从同工具、时间不晚于该消息的 `before_approval` checkpoint 取回退点；工具步骤由 `tool_result` checkpoint 按 `message_id` 渲染。每个步骤提供 `⋯` 菜单「回退到此前」，调用现有回退接口，不再把 checkpoint 作为独立行展示。工具栏「检查点」按钮改为打开右侧历史抽屉，展示全部 checkpoint（含压缩与轮末）；轮内步骤不重复列出这些行。待审批的 `ApprovalCard` 继续保持内联。

## Risks / Trade-offs

- **快照开销**：每个工具结果后都做完整快照（含简历/资源/memory 查询）会增加运行延迟。缓解：独立会话、尽力而为、失败不阻断；如实际过重，可在后续把轮内快照裁剪为恢复所需的最小集合。
- **半轮状态回退**：轮内 checkpoint 可能没有 assistant 消息，回退后界面只保留用户消息与“已回退”消息；下一次运行从 fork 的图状态继续。需要用集成测试覆盖工具后、压缩前、审批前三类回退。
- **审批回退的重复审批**：回退到 `before_approval` 会删除审批记录，下一次运行经过同一工具时可能重新发起审批；这是“回到审批前”的预期行为。
- **列表变长**：一轮内多个 checkpoint 会让列表明显变长；通过阶段标签区分，必要时后续再按轮次分组。
- **历史数据兼容**：旧 checkpoint 没有 `stage`，按 `kind`/`label` 展示；无需迁移。
- **手动接口移除是破坏性变更**：依赖 `POST .../checkpoints` 的调用方需要改用自动 checkpoint。

## Migration Plan

无数据库迁移。后端与前端一起发布会立即启用轮内自动 checkpoint；旧 checkpoint 继续可读可回退。回滚时可保留已产生的轮内 checkpoint 数据，不影响现有列表与回退逻辑。
