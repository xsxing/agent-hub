# 变更 D：用户反馈闭环设计

- 日期：2026-12-21
- 状态：待评审
- 依赖：A 的 `agent_runtime` 迁移链（最新 revision `a2b3c4d5e6f7`）与消息表 `messages`

## 1. 意图与原因

AI 应用需要把用户对回答的评价沉淀为可改进的数据：点赞/点踩、文字备注、把低分会话导出为评测集（交给变更 C 的 eval harness 消费）。当前系统只有消息历史与建议动作，没有反馈入口。

## 2. 目标

- 助手消息支持点赞（up）/点踩（down）+ 可选备注；每个用户对同一条消息只有一条反馈（可修改/撤回）；只能对当前用户自己会话中的 assistant 消息反馈。
- 会话消息历史接口返回每条 assistant 消息的当前用户反馈（`feedback: {rating, comment} | null`）。
- 管理员可导出反馈为 JSONL 评测用例：支持按 rating、时间范围过滤，格式与评测 harness 约定一致。
- Web Console 对话页在 assistant 消息上展示 👍/👎 按钮与备注输入，提交后实时更新状态；刷新后从历史恢复。
- 数据库迁移、API 文档、后端测试与前端构建全部通过。

## 3. 非目标

- 不做反馈回复通知/工作流；
- 不做模型自动打分；
- 不做跨用户公开反馈墙；
- 不自动把反馈写入 memory/knowledge。

## 4. 设计

### 4.1 数据表（agent-runtime 迁移，revision `a3b4c5d6e7f8`，down_revision `a2b3c4d5e6f7`）

```text
message_feedback
  id BIGSERIAL PK
  user_id INTEGER NOT NULL
  session_id TEXT NOT NULL           -- FK sessions.session_id ON DELETE CASCADE
  message_id BIGINT NOT NULL         -- FK messages.id ON DELETE CASCADE
  rating TEXT NOT NULL               -- 'up' | 'down'
  comment TEXT NULL                  -- 最多 1000 字符，trim 后空存 NULL
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
  UNIQUE (message_id, user_id)
  INDEX (user_id, created_at)
  INDEX (session_id)
```

ORM 模型 `MessageFeedback` 加在 `agent_runtime/models.py`。

### 4.2 API（Agent Runtime）

- `PUT /api/agents/{agent_name}/chat/{session_id}/messages/{message_id}/feedback`
  - 登录用户；校验会话属于当前用户且 kind == agent_name；消息属于该会话且 `role == "assistant"`，否则 404。
  - body `{rating: "up"|"down", comment?: string|null}`；rating 非法或 comment 超过 1000 字符返回 400（FastAPI 校验错误可 422，但需稳定可读；建议显式 400）。
  - upsert：同一 (message_id, user_id) 更新 rating/comment/updated_at。
  - 返回 `{message_id, rating, comment, updated_at}`。
- `DELETE /api/agents/{agent_name}/chat/{session_id}/messages/{message_id}/feedback`
  - 撤回当前用户反馈；不存在也返回 200 `{deleted: true}`（幂等）；校验同上。
- `GET /api/agents/{agent_name}/chat/{session_id}/messages`（既有接口）：
  - 每条 `role == "assistant"` 的消息增加 `feedback: {"rating": "up"|"down", "comment": string|null} | null`（当前用户视角）；其他角色不增加该字段或为 null（实现时二选一，需与现有前端兼容；推荐仅 assistant 带字段）。
  - 注意简历页面共用消息接口：`/api/resume/chat/{sid}/messages` 同样返回 feedback 字段（或共用实现）。
- 管理员导出：`GET /api/admin/feedback/export?format=jsonl&rating=down&from=&to=`
  - 管理员依赖复用 `get_admin_user`。
  - 过滤 `message_feedback`（可按 rating、`created_at` 区间）、关联 session 与消息历史；
  - 每行一个 JSON 评测用例：

    ```json
    {
      "id": "feedback-<feedback_id>",
      "kind": "agent",
      "agent": "chat",
      "input": {
        "messages": [
          {"role": "user", "content": "..."},
          {"role": "assistant", "content": "..."},
          {"role": "user", "content": "..."}
        ]
      },
      "expected": null,
      "metadata": {
        "source": "feedback",
        "rating": "down",
        "comment": "答案引用了错误文档",
        "session_id": "...",
        "message_id": 123,
        "feedback_id": 45,
        "created_at": "..."
      }
    }
    ```

    `input.messages` 取该 assistant 消息之前（含被反馈 assistant 消息？导出用于回归：应包含到被反馈 assistant 消息为止的对话，让 eval 重放同一输入并比较新回答；建议包含被反馈消息之前的全部 user/assistant 历史 + 将该 assistant 消息内容放入 `metadata.bad_answer`，`input.messages` 只到触发该回答的 user 消息为止）。实现按后者：`input.messages` 截止到被反馈 assistant 消息之前的所有消息；`metadata.bad_answer` 存被反馈回答文本。
  - 响应 `Content-Type: application/x-ndjson; charset=utf-8`（或 text/plain）；无数据返回空 body。
  - `format` 目前仅支持 `jsonl`，其他 400。

### 4.3 前端（Web Console）

- 在 assistant 消息操作区（现有消息气泡/步骤区，查看 `AgentChat.vue`/聊天组件）增加 👍 👎 按钮：
  - 点击即调用 PUT 提交；再次点击同方向可取消（DELETE）或保持；支持点踩时展开可选备注输入并提交。
  - 显示当前选中态；从消息历史加载的 `feedback` 初始化。
  - 失败时给出轻量错误提示，不打断对话。
- 简历页与聊天页尽量复用同一组件；若简历页结构不同，至少统一对话页 `/agents/chat`，简历页按现有结构补齐。
- API 封装加到 `web-console/src/api/agent.js`（或新 `feedback.js`）。

### 4.4 文档

- `docs/api-reference.md` 增加 feedback 端点与导出端点；
- `docs/agent-framework.md` 增加反馈数据说明（可放数据表/运行流程后）。

## 5. 测试

- 后端 `tests/test_feedback.py`（使用 `agent_client` / hub `client` fixtures 模式）：
  - 用户对自己的 assistant 消息 PUT up/down → GET messages 返回 feedback；upsert 修改 rating/comment；DELETE 后 null；
  - 对 user 消息/不存在消息/他人会话/跨 agent → 404；未登录 401；
  - comment 超长/rating 非法 → 400；
  - 管理员导出 jsonl：按 rating/time 过滤，每行可 JSON 解析且字段含 kind/agent/input/metadata/bad_answer；非管理员 403；
  - 迁移 upgrade/downgrade roundtrip。
- 前端：`npm run build` 通过；如新增组件，补 vitest 单测（可选但推荐）。
- 全量 `uv run pytest` 通过（合并前至少跑相关文件）。

## 6. 默认取舍

- 反馈仅针对 assistant 消息，且仅本人可写；管理员导出不限制本人；
- upsert 语义（无历史记录表）；
- 导出格式为 NDJSON，`input.messages` 截止到被反馈回答之前，`metadata.bad_answer` 保存原回答；
- 迁移当前基于 `a2b3c4d5e6f7`（集成时若 B 先合入产生新 head，由集成分支重新串接）。
