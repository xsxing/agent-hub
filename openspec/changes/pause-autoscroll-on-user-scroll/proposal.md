# Proposal

## Why

流式回答期间，聊天页与简历工作台都会在消息或正文长度变化时直接滚动到底部（见 issue #5）。用户上翻查看需求或复制前文时，后续输出会把阅读位置拉走，无法稳定阅读。

## What Changes

- 用户位于底部时保持自动跟随流式输出。
- 用户主动上翻离开底部后暂停自动滚动，并在消息区右下角显示「↓ 回到最新」。
- 点击「回到最新」或手动滚回底部后隐藏按钮并恢复自动跟随。
- 即使本轮回答结束也不强制跳到底部；聊天页与简历工作台行为一致。

## Capabilities

### New Capabilities

### Modified Capabilities

- `workspace-console`: 增加流式输出的滚动跟随、上翻暂停与「回到最新」交互要求。

## Impact

- 前端：`web-console` 的聊天页、简历工作台消息滚动逻辑与共享 composable。
- 测试：新增滚动跟随 composable 测试，运行前端 vitest 与构建。
