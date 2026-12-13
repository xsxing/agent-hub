import { describe, expect, it } from "vitest";
import {
  matchApprovalCheckpoint,
  parseApprovalMessage,
  toolStepMeta,
  toolStepsForMessage,
  trailingToolSteps,
} from "./checkpointSteps";

function approval(content, overrides = {}) {
  return {
    role: "tool",
    content,
    created_at: "2026-12-10T09:00:00",
    ...overrides,
  };
}

function checkpoint(overrides = {}) {
  return {
    id: "cp-1",
    kind: "auto",
    stage: "before_approval",
    label: "审批 save_resume",
    created_at: "2026-12-10T08:59:00",
    message_id: 1,
    restorable: true,
    ...overrides,
  };
}

describe("parseApprovalMessage", () => {
  it("parses an approved tool message", () => {
    expect(parseApprovalMessage("审批 save_resume：已批准")).toEqual({
      title: "save_resume",
      status: "已批准",
      reason: "",
    });
  });

  it("parses a rejected tool message with a reason", () => {
    expect(
      parseApprovalMessage("审批 save_resume：已拒绝（原因：参数不合适）")
    ).toEqual({
      title: "save_resume",
      status: "已拒绝",
      reason: "参数不合适",
    });
  });

  it("returns null for non-approval and empty content", () => {
    expect(parseApprovalMessage("工具 list_resumes 执行完成")).toBeNull();
    expect(parseApprovalMessage("")).toBeNull();
    expect(parseApprovalMessage(null)).toBeNull();
  });
});

describe("matchApprovalCheckpoint", () => {
  it("matches the latest before_approval checkpoint at or before the message time", () => {
    const checkpoints = [
      checkpoint({ id: "cp-late", created_at: "2026-12-10T09:05:00" }),
      checkpoint({ id: "cp-old", created_at: "2026-12-10T08:00:00" }),
      checkpoint({ id: "cp-new", created_at: "2026-12-10T08:59:00" }),
    ];

    expect(
      matchApprovalCheckpoint(approval("审批 save_resume：已批准"), checkpoints)
    ).toEqual(checkpoints[2]);
  });

  it("ignores approvals for other tools and other stages", () => {
    const checkpoints = [
      checkpoint({ id: "cp-other-tool", label: "审批 delete_resume" }),
      checkpoint({ id: "cp-tool-result", stage: "tool_result", label: "审批 save_resume" }),
    ];

    expect(
      matchApprovalCheckpoint(approval("审批 save_resume：已批准"), checkpoints)
    ).toBeNull();
  });

  it("falls back to the last matching by order when timestamps are missing", () => {
    const checkpoints = [
      checkpoint({ id: "cp-a", created_at: "" }),
      checkpoint({ id: "cp-b", created_at: "" }),
    ];

    expect(
      matchApprovalCheckpoint(
        approval("审批 save_resume：已批准", { created_at: "" }),
        checkpoints
      )
    ).toBe(checkpoints[1]);
  });

  it("returns null when the message is not an approval", () => {
    expect(
      matchApprovalCheckpoint(approval("工具 list_resumes"), [checkpoint()])
    ).toBeNull();
  });
});

describe("toolStepsForMessage", () => {
  it("returns matching tool_result checkpoints in server order", () => {
    const checkpoints = [
      checkpoint({
        id: "a",
        stage: "tool_result",
        label: "工具 list_resumes",
        message_id: 7,
      }),
      checkpoint({
        id: "b",
        stage: "before_approval",
        label: "审批 save_resume",
        message_id: 7,
      }),
      checkpoint({
        id: "c",
        stage: "tool_result",
        label: "工具 read_file",
        message_id: "7",
      }),
      checkpoint({
        id: "d",
        stage: "tool_result",
        label: "工具 read_file",
        message_id: 8,
      }),
    ];

    expect(toolStepsForMessage(checkpoints, 7).map((cp) => cp.id)).toEqual([
      "a",
      "c",
    ]);
    expect(toolStepsForMessage(checkpoints, null)).toEqual([]);
  });
});

describe("toolStepMeta", () => {
  it("reads trust and source from checkpoint.state", () => {
    expect(
      toolStepMeta(
        checkpoint({
          stage: "tool_result",
          state: { tool: "read_file", trust: "untrusted", source: "file_editor" },
        })
      )
    ).toEqual({ trust: "untrusted", source: "file_editor" });
  });

  it("returns empty strings for old checkpoints without state", () => {
    expect(toolStepMeta(checkpoint())).toEqual({ trust: "", source: "" });
    expect(toolStepMeta(null)).toEqual({ trust: "", source: "" });
  });

  it("ignores malformed state values instead of throwing", () => {
    expect(toolStepMeta({ state: "untrusted" })).toEqual({
      trust: "",
      source: "",
    });
    expect(
      toolStepMeta({ state: { trust: 1, source: { name: "web" } } })
    ).toEqual({ trust: "", source: "" });
  });

  it("keeps the checkpoint available to toolStepsForMessage unchanged", () => {
    const cp = checkpoint({
      id: "cp-state",
      stage: "tool_result",
      message_id: 9,
      state: { tool: "search_knowledge", trust: "untrusted", source: "knowledge" },
    });

    const steps = toolStepsForMessage([cp], 9);
    expect(steps.map((step) => step.id)).toEqual(["cp-state"]);
    expect(toolStepMeta(steps[0])).toEqual({
      trust: "untrusted",
      source: "knowledge",
    });
  });
});

describe("trailingToolSteps", () => {
  it("returns tool_result checkpoints with null or unknown message ids in server order", () => {
    const checkpoints = [
      checkpoint({ id: "a", stage: "tool_result", message_id: null }),
      checkpoint({ id: "b", stage: "tool_result", message_id: 1 }),
      checkpoint({ id: "c", stage: "tool_result", message_id: 42 }),
      checkpoint({ id: "d", stage: "before_approval", message_id: null }),
      checkpoint({ id: "e", stage: "tool_result", message_id: undefined }),
    ];

    expect(trailingToolSteps(checkpoints, [1]).map((cp) => cp.id)).toEqual([
      "a",
      "c",
      "e",
    ]);
  });
});
