# Spec Delta

## MODIFIED Requirements

### Requirement: 保留与清理

系统 SHALL 支持可配置的保留天数，并提供清理命令删除过期的事件、运行记录、FileStore 文件与过期会话数据；清理 MUST NOT 删除仍存在的用户工作区及其文件，MUST 只删除过期数据，不得影响未过期会话。已删除工作区的残留 MAY 被清理。

#### Scenario: 清理过期数据
- **WHEN** 管理员按保留天数运行清理命令
- **THEN** 超过保留期的运行、事件、FileStore 文件与过期会话数据被删除，仍存在的用户工作区及其文件保留，未过期会话保持不变

#### Scenario: 保留期未到
- **WHEN** 数据仍在保留期内
- **THEN** 清理命令不删除它们
