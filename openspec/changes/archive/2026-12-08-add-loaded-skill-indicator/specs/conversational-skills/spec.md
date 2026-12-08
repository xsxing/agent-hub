# Spec Delta

## ADDED Requirements

### Requirement: 已加载技能的可见标识

`/agents/chat` 与 `/resume` SHALL 在会话绑定技能时显示明确的「已加载技能」标识，至少包含技能标题与 `/skill-name`。标识 MUST 随技能选择实时更新，并在会话恢复时根据已保存的 `skill_ids` 重建；没有绑定技能时 MUST NOT 渲染。标识 MUST NOT 阻塞输入、消息渲染或技能选择面板。

#### Scenario: 选择技能后显示

- **WHEN** 用户在聊天或简历页选择「后端面试官」技能
- **THEN** 对话区域显示「已加载技能：后端面试官 `/backend-interviewer`」

#### Scenario: 恢复会话绑定

- **WHEN** 用户重新打开一个已绑定技能的会话
- **THEN** 页面从会话资源读回技能并显示相同的已加载技能标识

#### Scenario: 多个技能

- **WHEN** 会话绑定了多个技能
- **THEN** 标识逐个显示每个技能的标题与 `/skill-name`

#### Scenario: 未绑定技能

- **WHEN** 会话没有绑定任何技能
- **THEN** 页面不渲染已加载技能标识，原有布局不变
