# agent-sink-policy Specification

## Purpose

在工具执行前按工具 sink、运行上下文与参数模式做确定性策略判断，把不可信内容从“被标记”升级为“不能无约束地流入危险动作或外传通道”。

## Requirements

### Requirement: 工具 sink 策略评估

每次工具调用前 MUST 评估一个明确的策略结果：`allow`、`require_approval` 或 `block`，并给出风险等级与可读原因；评估 MUST 是确定性的，不依赖模型或外部服务。

#### Scenario: 正常只读调用
- **WHEN** 工具调用是只读、参数正常且本轮未受不可信内容影响
- **THEN** 策略返回 `allow`，工具直接执行

#### Scenario: 受影响的高危调用
- **WHEN** 本轮已观察到不可信内容，且工具属于终端、写工具或外部出口
- **THEN** 策略返回 `require_approval` 或 `block`，并给出风险原因

#### Scenario: 策略失败降级
- **WHEN** 策略评估自身抛出异常
- **THEN** 运行继续，按现有审批策略处理并记录日志，不把异常伪装成允许

### Requirement: 出口地址治理

`read_url` 与 `web_search` 的外部地址 MUST 经过出口治理：只允许 http/https 公网地址，阻断私网 IP、回环、链路本地、云元数据地址、带用户名密码的 URL 与可配置的 deny 域名；配置 allow 列表时只允许列表内域名。

#### Scenario: 私网地址
- **WHEN** `read_url` 请求 `http://127.0.0.1:8000`、`http://10.0.0.1` 或云元数据地址
- **THEN** 策略返回 `block`，工具不发起请求

#### Scenario: 可配置域名
- **WHEN** 部署配置了 deny 域名或 allow 列表
- **THEN** 命中 deny 或不在 allow 内的域名被阻断，其余公网地址正常

#### Scenario: 搜索查询夹带外传
- **WHEN** 受影响运行中 `web_search` 查询包含 URL 或超长连续 token
- **THEN** 策略提升为 `require_approval` 并说明可能是数据外传

### Requirement: 终端命令 sink 规则

受影响运行中的终端命令 MUST 检查网络外传与敏感读取模式：明显的外传/下载执行模式 MUST 阻断；可疑的 `curl`/`wget`/`nc`/`ssh`/`scp`、敏感路径读取 MUST 至少进入审批。

#### Scenario: 管道下载执行
- **WHEN** 命令包含 `curl ... | sh`、`wget ... | bash` 或 `nc -e` 等模式
- **THEN** 策略返回 `block`，命令不执行

#### Scenario: 可疑外传
- **WHEN** 受影响运行中命令调用 `curl`/`wget` 并携带 URL 或数据参数
- **THEN** 策略返回 `require_approval`，风险等级为高

#### Scenario: 正常命令
- **WHEN** 命令不涉及外传或敏感路径
- **THEN** 策略不额外阻断，按现有审批策略处理

### Requirement: 写工具受不可信影响时强制审批

本轮已观察到不可信内容时，写工具（含 MCP 写工具）MUST 至少返回 `require_approval`，并在原因中说明参数可能受外部内容影响。

#### Scenario: MCP 写工具
- **WHEN** 受影响运行中模型调用 `save_resume`、`create_order` 等写工具
- **THEN** 即使 agent 审批策略为 `none`，工具也进入审批

#### Scenario: 只读工具
- **WHEN** 受影响运行中调用只读工具且无其他风险规则命中
- **THEN** 策略返回 `allow`，不额外打断

### Requirement: 审批风险分级与原因

策略结果 MUST 包含 `risk_level`（`low`/`medium`/`high`）与 `risk_reason`；需要审批时这些字段 MUST 进入审批载荷，前端 MUST 展示风险等级与命中原因。

#### Scenario: 高风险审批
- **WHEN** 策略命中外传或敏感路径规则
- **THEN** 审批卡片显示“高风险”与具体原因

#### Scenario: 普通写操作
- **WHEN** 普通写工具按默认策略进入审批且未命中 sink 规则
- **THEN** 审批卡片显示默认风险级别，不伪造高风险

### Requirement: 红队用例与可观测性

系统 MUST 提供固定红队用例，覆盖恶意文档、网页、工作区文件、会话引用、搜索查询与工具参数；每次策略命中 MUST 可记录工具名、决策、风险等级与原因，MUST NOT 记录凭据或完整敏感内容。

#### Scenario: 红队回归
- **WHEN** 运行红队测试集
- **THEN** 断言不审批不执行高危工具、出口地址被阻断、封装不逃逸、外传查询被升级

#### Scenario: 命中记录
- **WHEN** 策略返回 `block` 或 `require_approval`
- **THEN** 日志或事件记录工具名、决策、风险等级与原因，不包含凭据

### Requirement: 默认开启与回滚

sink 策略 MUST 默认开启且无需额外配置；`AGENT_SINK_POLICY_ENABLED=false` MUST 关闭策略并恢复上一轮行为，出口治理与审批底线随之停用。

#### Scenario: 默认配置
- **WHEN** 部署未设置新增环境变量
- **THEN** sink 策略、出口治理与风险分级生效

#### Scenario: 回滚
- **WHEN** 设置 `AGENT_SINK_POLICY_ENABLED=false`
- **THEN** 工具调用不再经过 sink 策略，行为回到上一轮
