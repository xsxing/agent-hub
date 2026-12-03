import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api", () => ({
  ApiError: class ApiError extends Error {},
}));

vi.mock("../api/agent", () => ({
  decideApproval: vi.fn(),
  getAgentContext: vi.fn().mockResolvedValue({}),
  listApprovals: vi.fn().mockResolvedValue([]),
  listCheckpoints: vi.fn().mockResolvedValue([]),
  restoreCheckpoint: vi.fn(),
  createCheckpoint: vi.fn(),
}));

import { decideApproval } from "../api/agent";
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
