# Proposal

## Why

上一轮已经把所有外部内容标记为不可信数据，并在受影响运行中对终端、文件编辑与删除类工具强制审批。但“标记”还不等于“约束”：不可信内容仍可能诱导模型把数据写进 `terminal` 命令、`read_url` 地址或 `web_search` 查询，形成外传；`read_url` 也可能访问私网、云元数据等内部地址。需要把工具调用前的策略判断从“按工具名审批”升级为“按工具 sink + 运行上下文 + 参数模式”的确定性策略。

## What Changes

- 新增 `agent-sink-policy` 能力：工具执行前统一评估 `allow` / `require_approval` / `block`，返回风险等级与命中原因。
- 终端 sink 规则：受影响运行中命中网络外传工具、管道下载执行、敏感路径等模式时提升审批或直接阻断。
- 出口治理：`read_url` 阻断私网 IP、云元数据地址、非 http/https、用户名密码与可配置的域名 deny/allow；`web_search` 对受影响运行中夹带 URL/长 token 的查询提升审批。
- MCP 写工具：受影响运行中写工具强制审批，并标记“参数可能来自外部内容”。
- 审批载荷增加 `risk_level`、`risk_reason`、`sink_decision`；前端审批卡片展示风险等级与原因。
- 新增红队用例与可观测性：固定恶意文档、网页、工作区文件、会话引用与工具参数样本，断言不审批不执行高危工具、出口地址被阻断、封装不逃逸。
- 默认开启、确定性、不引入分类器/新依赖；提供 `AGENT_SINK_POLICY_ENABLED` 等回滚开关。

## Capabilities

### New Capabilities

- `agent-sink-policy`: 工具 sink 的确定性策略评估、出口治理、风险分级与红队验证。

### Modified Capabilities

- `agent-runtime`: 运行时在工具执行前调用 sink 策略，阻断或升级审批，并把风险信息带入审批载荷。
- `tool-approval`: 审批载荷与界面展示风险等级、命中原因与 sink 决策。

## Impact

- 代码：`agent-runtime/agent_runtime/sink_policy/`（新增）、`framework/{agent,config}.py`、`app.py`、`approvals/*`；`web-console` 审批卡片与测试；红队测试。
- 接口：审批响应增加风险字段；工具业务参数不变。
- 数据：复用 `agent_approvals.arguments` JSONB 与 checkpoint state，无需迁移。
- 依赖：不新增模型或第三方依赖。
