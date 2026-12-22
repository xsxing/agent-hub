# Design

## Context

`AgentChat.vue` 与 `ResumeView.vue` 各自复制了一份 watch：消息数量、最后一条正文长度或思考内容长度变化后执行 `scrollTop = scrollHeight`，没有判断用户是否停留底部。

## Goals / Non-Goals

**Goals:**
- 用一个共享 composable 统一两处滚动逻辑，避免行为漂移。
- 以滚动距离阈值区分「贴底」与「用户上翻」，提供一键回到底部。

**Non-Goals:**
- 不改动消息渲染、虚拟列表或后端事件流。
- 不实现内容锚点保持或复杂平滑滚动动画。

## Decisions

- **共享 composable**：新增 `useStickyScroll`，接收 `listEl`、滚动触发源（消息数/最后正文/思考长度）与 `resetKey`（会话 id）。内部维护 `following`（是否贴底）与 `showJump`（是否显示按钮）。
- **贴底判定**：监听列表 `scroll` 事件，当 `scrollHeight - scrollTop - clientHeight <= 48px` 视为贴底；贴底时 `following=true` 且隐藏按钮，否则暂停跟随并显示按钮。
- **自动滚动条件**：仅当 `following=true` 且触发源变化时，在 `nextTick` 后滚到底部；用户上翻后不再触发。程序滚动到底部会触达贴底判定，保持 `following=true`。
- **会话切换**：监听 `resetKey`，重置 `following=true`、隐藏按钮并滚动到底部。
- **布局**：消息列表外包一层 `position: relative` 的容器，按钮绝对定位在右下角；保留原 `.chat-list` 滚动属性。

## Risks / Trade-offs

- 流式 DOM 高度变化触发多次 watch → 仅在贴底时执行一次赋值，开销与现有实现相当。
- 内容高度在 `nextTick` 后仍未稳定 → 后续触发源变化会再次滚动，且 48px 阈值容忍轻微偏差。
- jsdom 无真实布局 → 通过可注入的 scroll 尺寸测试状态机与按钮行为。
