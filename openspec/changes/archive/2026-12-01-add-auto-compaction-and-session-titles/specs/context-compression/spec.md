# Spec Delta

## ADDED Requirements

### Requirement: 摘要持久化、查询与自动压缩

系统 MUST 持久化每个会话当前 active 摘要及其覆盖游标与版本，MUST 提供读取上下文状态的接口，并在估算输入超过触发阈值时自动压缩、写入 `context_compressed` 事件；自动压缩 MUST NOT 需要用户手动触发，系统 MUST NOT 提供用户可见的手动压缩入口。

#### Scenario: 读取摘要与占用
- **WHEN** 用户请求会话上下文状态
- **THEN** 返回 active 摘要、覆盖游标、估算占用与触发阈值

#### Scenario: 自动压缩
- **WHEN** 下一次模型调用前的估算输入超过触发阈值
- **THEN** 系统自动压缩、持久化摘要并写入 `context_compressed` 事件，无需用户操作

#### Scenario: 不提供手动入口
- **WHEN** 用户查看上下文面板
- **THEN** 只看到占用、摘要与自动压缩状态，没有手动压缩按钮或接口入口

## MODIFIED Requirements

### Requirement: 前端上下文占用与摘要展示

前端 MUST 展示当前上下文占用比例、可折叠的结构化摘要与自动压缩状态；MUST NOT 提供手动压缩按钮；压缩提示 MUST NOT 阻塞继续对话。

#### Scenario: 展示占用与摘要
- **WHEN** 会话恢复或收到压缩事件
- **THEN** 页面展示占用比例、摘要卡片与自动压缩状态，不显示手动压缩按钮

## REMOVED Requirements

### Requirement: 摘要持久化、查询与手动压缩

**Reason**: 用户要求上下文压缩纯自动执行，手动按钮与手动接口会造成“必须手动操作”的误解和重复路径。

**Migration**: 使用自动压缩，保留内部压缩服务；删除 `POST /api/agents/{name}/chat/{sid}/compact` 与前端「立即压缩」按钮。`GET /api/agents/{name}/chat/{sid}/context` 继续用于读取占用与摘要。
