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
  createCheckpoint: vi.fn(),
}));

import { decideApproval, getAgentUsage } from "../api/agent";
import { useConversation } from "./useConversation";

function makeConversation(overrides = {}) {
  return useConversation({
    agent: "resume",
    send: vi.fn(),
    fetchMessages: vi.fn().mockResolvedValue([]),
    ...overrides,
  });
}

beforeEach(() => {
  vi.clearAllMocks();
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

describe("useConversation.usage", () => {
  it("normalizes token, cost and cache fields", async () => {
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
      cost: 0.0123,
      costBasis: "cache_aware",
      latencyMs: 1500,
      llmCalls: 3,
      runs: 2,
      cacheHitTokens: 400,
      cacheMissTokens: 600,
      cacheWriteTokens: 50,
      cacheHitRate: 0.4,
      hasCacheReport: true,
    });
    expect(conversation.usage.value.resetReasons).toEqual([
      { key: "compression", count: 1 },
      { key: "memory_changed", count: 2 },
    ]);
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
