# Spec Delta

## ADDED Requirements

### Requirement: 已知模型补充

当供应商 `/models` 成功返回但缺少内置清单中的已知模型时，系统 SHALL 在实时列表之后补充这些模型；已保存的模型选项接口 SHALL 做同样补充。同 id 的供应商条目 MUST 保留原样且 MUST NOT 重复；补充 MUST NOT 改变实时来源标记。

#### Scenario: 实时列表缺少推理模型

- **WHEN** DeepSeek `/models` 返回的列表不含 `deepseek-reasoner`
- **THEN** 拉取结果在实时模型之后补充 `deepseek-reasoner`，来源仍标记为实时拉取

#### Scenario: 已保存列表补齐

- **WHEN** 会话模型切换控件读取历史保存的模型列表
- **THEN** 返回列表包含 `deepseek-reasoner` 等已知模型，供用户选择

#### Scenario: 同 id 不覆盖

- **WHEN** 供应商返回的模型与内置清单存在相同 id
- **THEN** 保留供应商条目的名称、思考等级与上下文窗口，不追加重复项
