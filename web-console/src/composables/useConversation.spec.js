import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api", () => ({
  ApiError: class ApiError extends Error {},
}));

vi.mock("../api/agent", () => ({
  decideApproval: vi.fn(),
  getAgentContext: vi.fn().mockResolvedValue({}),
  getAgentUsage: vi.fn().mockResolvedValue({}),
  listApprovals: vi.fn().mockResolvedValue([]),
  listCheckpoints: vi.fn().mockResolvedValue([]),
  restoreCheckpoint: vi.fn(),
}));

import { decideApproval, getAgentUsage, listCheckpoints } from "../api/agent";
import { useConversation } from "./useConversation";

function makeConversation(overrides = {}) {
  return useConversation({
    agent: "resume",
    send: vi.fn(),
    fetchMessages: vi.fn().mockResolvedValue([]),
    ...overrides,
  });
}

/** 构造一个按顺序同步回调事件的假 stream。 */
function streamEvents(events) {
  return vi.fn(async (sid, message, options = {}) => {
    for (const event of events) options.onEvent(event);
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  getAgentUsage.mockResolvedValue({});
});

describe("useConversation.adoptSession", () => {
  it("adopts a pre-created session when none is current", () => {
    const conversation = makeConversation();

    conversation.adoptSession("s-new");

    expect(conversation.sessionId.value).toBe("s-new");
  });

  it("does not overwrite an existing session or accept an empty id", () => {
    const conversation = makeConversation();
    conversation.adoptSession("s-new");

    conversation.adoptSession("s-other");
    conversation.adoptSession("");

    expect(conversation.sessionId.value).toBe("s-new");
  });
});

describe("useConversation.onRunCompleted", () => {
  it("fires after a completed send with the run id", async () => {
    const send = vi.fn().mockResolvedValue({
      status: "completed",
      session_id: "s-1",
      run_id: "run-1",
      reply: "ok",
    });
    const onRunCompleted = vi.fn();
    const conversation = makeConversation({ send, onRunCompleted });

    await conversation.sendUserMessage("hi");

    expect(onRunCompleted).toHaveBeenCalledWith({
      sessionId: "s-1",
      runId: "run-1",
    });
  });

  it("fires after an approval decision completes the run", async () => {
    const send = vi.fn().mockResolvedValue({
      status: "requires_approval",
      session_id: "s-1",
      run_id: "run-1",
      approval: { id: "a-1", tool: "save_resume", arguments_summary: "{}" },
    });
    decideApproval.mockResolvedValue({
      status: "completed",
      session_id: "s-1",
      run_id: "run-2",
      reply: "done",
    });
    const onRunCompleted = vi.fn();
    const conversation = makeConversation({ send, onRunCompleted });

    await conversation.sendUserMessage("hi");
    expect(conversation.pendingApproval.value).toBeTruthy();
    await conversation.sendApprovalDecision("approve");

    expect(onRunCompleted).toHaveBeenCalledWith({
      sessionId: "s-1",
      runId: "run-2",
    });
  });
});

describe("useConversation.displayMessage", () => {
  it("shows displayText in the user bubble but sends the stripped message", async () => {
    const send = vi.fn().mockResolvedValue({
      status: "completed",
      session_id: "s-1",
      reply: "ok",
    });
    const fetchMessages = vi.fn().mockResolvedValue([
      { id: 1, role: "user", content: "/refund-policy 怎么退款" },
      { id: 2, role: "assistant", content: "ok" },
    ]);
    const conversation = makeConversation({ send, fetchMessages });

    await conversation.sendUserMessage("怎么退款", {
      displayText: "/refund-policy 怎么退款",
    });

    expect(send).toHaveBeenCalledWith("", "怎么退款");
    expect(conversation.messages.value[0]).toMatchObject({
      role: "user",
      content: "/refund-policy 怎么退款",
    });
  });
});

describe("useConversation.reasoning", () => {
  it("maps history reasoning to a string and defaults missing/null to empty", async () => {
    const fetchMessages = vi.fn().mockResolvedValue([
      { role: "assistant", content: "a", reasoning: "思考一" },
      { role: "assistant", content: "b", reasoning: null },
      { role: "user", content: "u" },
    ]);
    const conversation = makeConversation({ fetchMessages });

    await conversation.loadSession("s-1");

    expect(conversation.messages.value).toHaveLength(3);
    expect(conversation.messages.value[0]).toMatchObject({
      role: "assistant",
      content: "a",
      reasoning: "思考一",
    });
    expect(conversation.messages.value[1].reasoning).toBe("");
    expect(conversation.messages.value[2].reasoning).toBe("");
  });

  it("maps tool approval result messages without treating them as user messages", async () => {
    const fetchMessages = vi.fn().mockResolvedValue([
      { id: 1, role: "user", content: "保存" },
      { id: 2, role: "tool", content: "审批 save_resume：已批准" },
      { id: 3, role: "assistant", content: "已保存。" },
    ]);
    const conversation = makeConversation({ fetchMessages });

    await conversation.loadSession("s-1");

    expect(conversation.messages.value.map((m) => m.role)).toEqual([
      "user",
      "tool",
      "assistant",
    ]);
    expect(conversation.messages.value[1]).toMatchObject({
      id: 2,
      role: "tool",
      content: "审批 save_resume：已批准",
    });
  });

  it("stores reasoning from a synchronous completed run", async () => {
    const send = vi.fn().mockResolvedValue({
      status: "completed",
      session_id: "s-1",
      reply: "答案",
      reasoning: "同步思考",
    });
    const fetchMessages = vi.fn().mockResolvedValue([
      { id: 1, role: "user", content: "hi" },
      { id: 2, role: "assistant", content: "答案", reasoning: "同步思考" },
    ]);
    const conversation = makeConversation({ send, fetchMessages });

    await conversation.sendUserMessage("hi");

    expect(conversation.messages.value.map((m) => m.role)).toEqual([
      "user",
      "assistant",
    ]);
    expect(conversation.messages.value[1]).toMatchObject({
      content: "答案",
      reasoning: "同步思考",
    });
  });

  it("defaults reasoning to empty when a completed run has none", async () => {
    const send = vi.fn().mockResolvedValue({
      status: "completed",
      session_id: "s-1",
      reply: "答案",
    });
    const fetchMessages = vi.fn().mockResolvedValue([
      { id: 1, role: "user", content: "hi" },
      { id: 2, role: "assistant", content: "答案" },
    ]);
    const conversation = makeConversation({ send, fetchMessages });

    await conversation.sendUserMessage("hi");

    expect(conversation.messages.value[1].reasoning).toBe("");
  });
});

describe("useConversation.feedback", () => {
  it("maps assistant feedback from history and ignores malformed values", async () => {
    const fetchMessages = vi.fn().mockResolvedValue([
      { id: 1, role: "user", content: "问题" },
      {
        id: 2,
        role: "assistant",
        content: "回答",
        feedback: { rating: "down", comment: " 不准确 " },
      },
      { id: 3, role: "assistant", content: "无反馈", feedback: null },
      { id: 4, role: "assistant", content: "脏数据", feedback: { rating: "x" } },
    ]);
    const conversation = makeConversation({ fetchMessages });

    await conversation.loadSession("s-1");

    expect(conversation.messages.value[0].feedback).toBeUndefined();
    expect(conversation.messages.value[1].feedback).toEqual({
      rating: "down",
      comment: "不准确",
    });
    expect(conversation.messages.value[2].feedback).toBeNull();
    expect(conversation.messages.value[3].feedback).toBeNull();
  });
});

describe("useConversation.checkpoints", () => {
  it("preserves the stage returned by the API and keeps server order", async () => {
    listCheckpoints.mockResolvedValue([
      {
        id: "cp-new",
        kind: "auto",
        stage: "tool_result",
        label: "工具 list_resumes 后",
        created_at: "2026-12-10T09:00:00",
        restorable: true,
      },
      {
        id: "cp-old",
        kind: "auto",
        stage: "turn_end",
        label: "本轮结束",
        created_at: "2026-12-10T08:00:00",
        restorable: true,
      },
    ]);
    const conversation = makeConversation();
    conversation.sessionId.value = "s-1";

    await conversation.loadCheckpoints();

    expect(conversation.checkpoints.value.map((cp) => cp.id)).toEqual([
      "cp-new",
      "cp-old",
    ]);
    expect(conversation.checkpoints.value.map((cp) => cp.stage)).toEqual([
      "tool_result",
      "turn_end",
    ]);
  });

  it("defaults a missing stage to an empty string", async () => {
    listCheckpoints.mockResolvedValue([
      { id: "cp-1", kind: "manual", label: "手动标记" },
    ]);
    const conversation = makeConversation();
    conversation.sessionId.value = "s-1";

    await conversation.loadCheckpoints();

    expect(conversation.checkpoints.value[0].stage).toBe("");
  });

  it("preserves checkpoint state for trust/source badges and defaults missing to null", async () => {
    listCheckpoints.mockResolvedValue([
      {
        id: "cp-state",
        stage: "tool_result",
        label: "工具 read_file",
        state: {
          tool: "read_file",
          trust: "untrusted",
          source: "file_editor",
        },
      },
      {
        id: "cp-old",
        stage: "tool_result",
        label: "工具 list_resumes",
      },
    ]);
    const conversation = makeConversation();
    conversation.sessionId.value = "s-1";

    await conversation.loadCheckpoints();

    expect(conversation.checkpoints.value[0].state).toEqual({
      tool: "read_file",
      trust: "untrusted",
      source: "file_editor",
    });
    expect(conversation.checkpoints.value[1].state).toBeNull();
  });

  it("no longer exposes manual checkpoint creation", () => {
    const conversation = makeConversation();

    expect(conversation).not.toHaveProperty("createCheckpoint");
    expect(conversation).not.toHaveProperty("checkpointCreating");
  });
});

describe("useConversation.approvalDetails", () => {
  it("keeps detail and influenced_by_untrusted from a new approval payload", async () => {
    const send = vi.fn().mockResolvedValue({
      status: "requires_approval",
      session_id: "s-1",
      run_id: "run-1",
      approval: {
        id: "a-1",
        tool: "terminal",
        arguments_summary: "python ...",
        detail: {
          command: "python scripts/migrate.py --dry-run",
          path: "scripts/migrate.py",
          action: "create",
          content: "line 1\nline 2",
          arguments: { api_key: "***" },
        },
        influenced_by_untrusted: true,
      },
    });
    const conversation = makeConversation({ send });

    await conversation.sendUserMessage("hi");

    expect(conversation.pendingApproval.value).toMatchObject({
      id: "a-1",
      tool: "terminal",
      arguments_summary: "python ...",
      influenced_by_untrusted: true,
      detail: {
        command: "python scripts/migrate.py --dry-run",
        path: "scripts/migrate.py",
        action: "create",
        content: "line 1\nline 2",
        arguments: { api_key: "***" },
      },
    });
  });

  it("keeps old approval payloads safe with no detail and no warning", async () => {
    const send = vi.fn().mockResolvedValue({
      status: "requires_approval",
      session_id: "s-1",
      run_id: "run-1",
      approval: { id: "a-old", tool: "save_resume", arguments_summary: "{}" },
    });
    const conversation = makeConversation({ send });

    await conversation.sendUserMessage("hi");

    expect(conversation.pendingApproval.value).toMatchObject({
      id: "a-old",
      influenced_by_untrusted: false,
      detail: null,
    });
  });

  it("supports the stored JSONB shape {summary, detail, influenced_by_untrusted}", async () => {
    const send = vi.fn().mockResolvedValue({
      status: "requires_approval",
      session_id: "s-1",
      run_id: "run-1",
      approval: {
        id: "a-record",
        tool: "file_editor",
        arguments: {
          summary: "path=...",
          detail: { path: "/workspace/a.txt", action: "str_replace" },
          influenced_by_untrusted: true,
        },
      },
    });
    const conversation = makeConversation({ send });

    await conversation.sendUserMessage("hi");

    expect(conversation.pendingApproval.value).toMatchObject({
      id: "a-record",
      arguments_summary: "path=...",
      influenced_by_untrusted: true,
      detail: { path: "/workspace/a.txt", action: "str_replace" },
    });
  });
});

describe("useConversation.messageIds", () => {
  it("preserves server message ids when mapping history", async () => {
    const fetchMessages = vi.fn().mockResolvedValue([
      { id: 10, role: "user", content: "u" },
      { id: 11, role: "assistant", content: "a" },
      { role: "user", content: "no-id" },
    ]);
    const conversation = makeConversation({ fetchMessages });

    await conversation.loadSession("s-1");

    expect(conversation.messages.value.map((m) => m.id)).toEqual([
      10,
      11,
      null,
    ]);
  });

  it("reloads messages after a completed run so optimistic messages get server ids", async () => {
    const stream = streamEvents([
      {
        event: "done",
        data: {
          status: "completed",
          session_id: "s-1",
          run_id: "run-1",
          reply: "ok",
        },
      },
    ]);
    const fetchMessages = vi.fn().mockResolvedValue([
      { id: 101, role: "user", content: "hi" },
      { id: 102, role: "assistant", content: "ok" },
    ]);
    const conversation = makeConversation({ stream, fetchMessages });

    await conversation.sendUserMessage("hi");

    await vi.waitFor(() => {
      expect(fetchMessages).toHaveBeenCalledWith("s-1");
      expect(conversation.messages.value.map((m) => m.id)).toEqual([101, 102]);
    });
  });

  it("does not reload messages on requires_approval so partial assistant content is kept", async () => {
    const stream = streamEvents([
      { event: "delta", data: { text: "部分回复" } },
      {
        event: "approval",
        data: {
          status: "requires_approval",
          session_id: "s-1",
          run_id: "run-1",
          approval: { id: "a-1", tool: "save_resume" },
        },
      },
    ]);
    const fetchMessages = vi.fn().mockResolvedValue([
      { id: 1, role: "user", content: "hi" },
      { id: 2, role: "assistant", content: "whatever" },
    ]);
    const conversation = makeConversation({ stream, fetchMessages });
    listCheckpoints.mockClear();

    await conversation.sendUserMessage("hi");
    await Promise.resolve();

    expect(fetchMessages).not.toHaveBeenCalled();
    expect(listCheckpoints).toHaveBeenCalledWith("resume", "s-1");
    expect(conversation.messages.value).toHaveLength(2);
    expect(conversation.messages.value[1]).toMatchObject({
      role: "assistant",
      content: "部分回复",
    });
    expect(conversation.messages.value[1].streaming).toBeUndefined();
  });
});

describe("useConversation.usage", () => {
  it("normalizes token and cache fields without cost", async () => {
    getAgentUsage.mockResolvedValue({
      session_id: "s-1",
      prompt_tokens: 1000,
      completion_tokens: 200,
      total_tokens: 1200,
      cost: 0.0123,
      cost_basis: "cache_aware",
      latency_ms: 1500,
      llm_calls: 3,
      runs: 2,
      cache_hit_tokens: 400,
      cache_miss_tokens: 600,
      cache_write_tokens: 50,
      cache_hit_rate: 0.4,
      cache_reset_reasons: { compression: 1, memory_changed: 2, ignored: 0 },
    });
    const conversation = makeConversation();
    conversation.sessionId.value = "s-1";

    await conversation.loadUsage();

    expect(conversation.usage.value).toMatchObject({
      promptTokens: 1000,
      completionTokens: 200,
      totalTokens: 1200,
      latencyMs: 1500,
      llmCalls: 3,
      runs: 2,
      cacheHitTokens: 400,
      cacheMissTokens: 600,
      cacheWriteTokens: 50,
      cacheHitRate: 0.4,
      hasCacheReport: true,
    });
    expect(conversation.usage.value).not.toHaveProperty("cost");
    expect(conversation.usage.value).not.toHaveProperty("costBasis");
    expect(conversation.usage.value.resetReasons).toEqual([
      { key: "compression", count: 1 },
      { key: "memory_changed", count: 2 },
    ]);
  });

  it("applies a streamed usage event to the live snapshot without cost", async () => {
    const stream = streamEvents([
      {
        event: "usage",
        data: {
          prompt_tokens: 500,
          completion_tokens: 80,
          total_tokens: 580,
          cache_hit_tokens: 200,
          cache_miss_tokens: 300,
          cache_hit_rate: 0.4,
          cost: 0.5,
          cost_basis: "cache_aware",
        },
      },
      {
        event: "approval",
        data: {
          status: "requires_approval",
          session_id: "s-1",
          run_id: "run-1",
          approval: { id: "a-1", tool: "save_resume", arguments_summary: "{}" },
        },
      },
    ]);
    const conversation = makeConversation({ stream });

    await conversation.sendUserMessage("hi");

    expect(conversation.usage.value).toMatchObject({
      promptTokens: 500,
      completionTokens: 80,
      totalTokens: 580,
      cacheHitTokens: 200,
      cacheMissTokens: 300,
      cacheHitRate: 0.4,
      hasCacheReport: true,
    });
    expect(conversation.usage.value).not.toHaveProperty("cost");
    expect(conversation.usage.value).not.toHaveProperty("costBasis");
  });

  it("keeps the live snapshot on requires_approval without reloading usage", async () => {
    const stream = streamEvents([
      {
        event: "usage",
        data: {
          prompt_tokens: 123,
          runs: 1,
          cache_hit_tokens: 45,
          cache_hit_rate: 0.3,
        },
      },
      {
        event: "approval",
        data: {
          status: "requires_approval",
          session_id: "s-1",
          run_id: "run-1",
          approval: { id: "a-1", tool: "save_resume" },
        },
      },
    ]);
    const conversation = makeConversation({ stream });

    await conversation.sendUserMessage("hi");

    expect(getAgentUsage).not.toHaveBeenCalled();
    expect(conversation.usage.value).toMatchObject({
      promptTokens: 123,
      runs: 1,
      cacheHitTokens: 45,
      cacheHitRate: 0.3,
    });
  });

  it("surfaces a readable usage error and resets loading", async () => {
    getAgentUsage.mockRejectedValue(new Error("用量服务不可用"));
    const conversation = makeConversation();
    conversation.sessionId.value = "s-1";

    await conversation.loadUsage();

    expect(conversation.usageError.value).toBe("用量服务不可用");
    expect(conversation.usageLoading.value).toBe(false);
  });

  it("marks cache as unreported when the provider returns no cache fields", async () => {
    getAgentUsage.mockResolvedValue({
      prompt_tokens: 10,
      completion_tokens: 2,
      runs: 1,
    });
    const conversation = makeConversation();
    conversation.sessionId.value = "s-1";

    await conversation.loadUsage();

    expect(conversation.usage.value.cacheHitRate).toBeNull();
    expect(conversation.usage.value.hasCacheReport).toBe(false);
  });

  it("refreshes usage after a completed run", async () => {
    const send = vi.fn().mockResolvedValue({
      status: "completed",
      session_id: "s-1",
      run_id: "run-1",
      reply: "ok",
    });
    getAgentUsage.mockResolvedValue({ prompt_tokens: 10, runs: 1 });
    const conversation = makeConversation({ send });

    await conversation.sendUserMessage("hi");

    expect(getAgentUsage).toHaveBeenCalledWith("resume", "s-1");
  });

  it("clears usage on startNew", async () => {
    getAgentUsage.mockResolvedValue({ prompt_tokens: 10, runs: 1 });
    const conversation = makeConversation();
    conversation.sessionId.value = "s-1";
    await conversation.loadUsage();
    expect(conversation.usage.value).not.toBeNull();

    conversation.startNew();

    expect(conversation.usage.value).toBeNull();
    expect(conversation.usageError.value).toBe("");
  });
});
