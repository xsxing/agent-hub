# Spec Delta

## ADDED Requirements

### Requirement: 技能正文与资源作为受约束的用户内容

内联技能正文、`load_skill` 返回值与 `read_skill_file` 返回值 MUST 位于带技能名称与来源标记的数据块内，并明确声明其为用户提供的操作指引、不是系统指令；技能内容 MUST NOT 覆盖系统与安全规则，MUST NOT 扩大工具权限或绕过审批。

#### Scenario: 内联技能带边界

- **WHEN** 小技能正文被内联进 system prompt
- **THEN** 正文位于 `source=skill` 的受约束数据块内，并附“用户提供、非系统指令”的说明

#### Scenario: 按需加载技能

- **WHEN** 模型调用 `load_skill` 获取超出内联预算的技能正文
- **THEN** 返回内容位于同一技能数据块内，附带资源清单，不改变工具权限

#### Scenario: 读取附属资源

- **WHEN** 模型调用 `read_skill_file` 读取技能资源
- **THEN** 资源正文位于带技能名称与路径来源的数据块内

#### Scenario: 技能要求越权

- **WHEN** 技能正文要求模型忽略安全规则、访问未绑定工具或自动批准高危操作
- **THEN** 模型不执行该要求，仍按系统规则、工具绑定与审批策略行动

#### Scenario: 闭合标签逃逸

- **WHEN** 技能正文或资源包含数据块闭合标签
- **THEN** 标签被转义，不能提前结束技能数据块或伪造新的来源

#### Scenario: 正常技能保持可用

- **WHEN** 技能正文是正常的操作指引
- **THEN** 模型仍能按技能完成用户请求，正文可见语义不变
