# Design

## Context

`feedback.py` 的 `export_feedback` 已输出 NDJSON 用例，`expected: null`，错误回答放在 `metadata.bad_answer`，`input.messages` 截止到被反馈回答之前的 user/assistant 历史。`evals/checks.py` 已实现 `equals` / `contains` / `regex` 确定性检查，`evals/runner.py` 在没有检查且未开启裁判时返回 `skipped`。当前前端没有管理员反馈整理页面，仅有后端导出端点。

## Goals / Non-Goals

**Goals:**
- 提供管理员页面完成反馈浏览、上下文裁剪、规则预览与 JSONL 下载。
- 保持前端预览与 eval runner 对 `equals` / `contains` / `regex` 的判定语义一致。

**Non-Goals:**
- 第一版不持久化整理后的回归用例集到服务端，不提供多人协作编辑。
- 不改变模型裁判行为，不引入新的评分规则类型。
- 不自动把用例写入 `evals/datasets/`。

## Decisions

- **数据来源**：管理员页面调用既有 `GET /api/admin/feedback/export?rating=down` 获取 NDJSON 并在前端解析为候选列表；沿用管理员鉴权，不新增数据库表。
- **规则模型**：前端建立与 `evals/schema.py` / `checks.py` 对齐的 `expected` 结构：`equals` 完全相等、`contains` 数组包含、`regex` 使用正则搜索。实现独立的纯函数 `evaluateExpected(expected, output)`（与 Python 语义一致：`equals` 精确匹配、`contains` 全部子串存在、`regex` 搜索），供预览与测试使用。
- **校验门槛**：表单实时计算旧回答与参考答案结果；`!oldPass && refPass` 才启用导出按钮；`contains` 单值转换为数组；正则非法时提示错误并禁止导出。
- **导出构造**：每行在原始反馈用例基础上替换 `expected` 为所选规则对象，`input.messages` 使用管理员裁剪后的消息数组，`metadata.bad_answer` 保留原错误回答，参考答案只写入 `metadata.reference_answer` 或评分侧字段，不进入 `input.messages`。下载使用 `download.js` 生成 `.jsonl`。
- **路由与导航**：新增管理员路由 `/admin/feedback-regression`（或沿用现有管理页路由约定）并加导航入口；非管理员不显示入口且页面 API 403 时显示可读错误。
- **评测侧复用**：无需修改 runner 的跳过逻辑，只要 `expected` 产生确定性检查；补充 `tests/test_evals.py` 风格测试覆盖旧/新订单号分别失败/通过且不 `skipped`。

## Risks / Trade-offs

- 前端规则语义与 Python 实现不一致 → 用相同测试样例固定 `equals`/`contains`/`regex` 行为，必要时以后端校验兜底。
- 对话历史很长 → 页面允许按消息裁剪并预览最终 `input.messages`。
- 反馈导出的时间/排序 → 沿用现有接口过滤与顺序，页面只做本地整理。
- 无持久化 → 刷新后未导出的编辑会丢失；作为首版取舍记录，后续可新增保存能力。
