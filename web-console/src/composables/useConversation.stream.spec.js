import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api", () => ({
  ApiError: class ApiError extends Error {
    constructor(message, status, code) {
      super(message);
      this.name = "ApiError";
      this.status = status;
      this.code = code;
    }
  },
}));

vi.mock("../api/agent", () => ({
  cancelAgentRun: vi.fn().mockResolvedValue({ cancelled: true }),
  decideApproval: vi.fn(),
  getAgentContext: vi.fn().mockResolvedValue({}),
  getAgentUsage: vi.fn().mockResolvedValue({}),
  listApprovals: vi.fn().mockResolvedValue([]),
  listCheckpoints: vi.fn().mockResolvedValue([]),
  restoreCheckpoint: vi.fn(),
}));

import { ApiError } from "../api";
import { cancelAgentRun, restoreCheckpoint } from "../api/agent";
import { useConversation } from "./useConversation";

function tick() {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

/** 构造一个按顺序同步回调事件的假 stream。 */
function streamEvents(events) {
  return vi.fn(async (sid, message, options = {}) => {
    for (const event of events) options.onEvent(event);
  });
}

function makeConversation(overrides = {}) {
  const stream = overrides.stream || vi.fn().mockResolvedValue(undefined);
  const conversation = useConversation({
    agent: "chat",
    send: vi.fn(),
    // 未提供历史时完成后的 reloadMessages 保留流式写入的消息；
    // 需要验证服务端回填的用例显式传入 fetchMessages。
    fetchMessages: vi.fn().mockResolvedValue(undefined),
    stream,
    ...overrides,
  });
  return { conversation, stream };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("useConversation 流式状态迁移", () => {
  it("delta 追加到占位消息，done 用最终 reply 收尾并通知 onRunCompleted", async () => {
    const stream = streamEvents([
      { event: "delta", data: { agent: "chat", text: "你" } },
      { event: "delta", data: { agent: "chat", text: "好" } },
      {
        event: "done",
        data: {
          run_id: "run-1",
          session_id: "s-1",
          status: "completed",
          reply: "你好！",
          suggested_actions: [
            { action: "more", label: "继续", message: "继续" },
          ],
        },
      },
    ]);
    const onRunCompleted = vi.fn();
    const { conversation } = makeConversation({ stream, onRunCompleted });

    await conversation.sendUserMessage("hi");

    expect(conversation.messages.value.map((m) => m.role)).toEqual([
      "user",
      "assistant",
    ]);
    expect(conversation.messages.value[0].content).toBe("hi");
    expect(conversation.messages.value[1].content).toBe("你好！");
    expect("streaming" in conversation.messages.value[1]).toBe(false);
    expect(conversation.sessionId.value).toBe("s-1");
    expect(conversation.suggestedActions.value).toHaveLength(1);
    expect(conversation.sending.value).toBe(false);
    expect(conversation.activeTool.value).toBeNull();
    expect(onRunCompleted).toHaveBeenCalledWith({
      sessionId: "s-1",
      runId: "run-1",
    });
  });

  it("实时发送携带技能快照，并按显式调用生成 turnSkills", async () => {
    const stream = streamEvents([
      {
        event: "done",
        data: {
          run_id: "run-1",
          session_id: "s-1",
          status: "completed",
          reply: "ok",
        },
      },
    ]);
    const { conversation } = makeConversation({ stream });
    const A = { id: "s1", name: "refund-policy", title: "退款政策" };
    const B = { id: "s2", name: "backend-interviewer", title: "后端面试官" };

    await conversation.sendUserMessage("/refund-policy 怎么退款", {
      skills: [A, B],
    });

    expect(conversation.messages.value[0].skills).toEqual([A, B]);
    expect(conversation.messages.value[1].turnSkills).toEqual([A]);
  });

  it("实时发送没有显式技能时使用完整快照", async () => {
    const stream = streamEvents([
      {
        event: "done",
        data: {
          run_id: "run-1",
          session_id: "s-1",
          status: "completed",
          reply: "ok",
        },
      },
    ]);
    const { conversation } = makeConversation({ stream });
    const A = { id: "s1", name: "refund-policy", title: "退款政策" };
    const B = { id: "s2", name: "backend-interviewer", title: "后端面试官" };

    await conversation.sendUserMessage("普通消息", { skills: [A, B] });

    expect(conversation.messages.value[1].turnSkills).toEqual([A, B]);
  });

  it("历史恢复按用户消息快照与显式调用恢复 turnSkills", async () => {
    const A = { id: "s1", name: "refund-policy", title: "退款政策" };
    const B = { id: "s2", name: "backend-interviewer", title: "后端面试官" };
    const fetchMessages = vi.fn().mockResolvedValue([
      { role: "user", content: "普通消息", skills: [A, B] },
      { role: "assistant", content: "回答 1" },
      { role: "user", content: "请用 /backend-interviewer 出题", skills: [A, B] },
      { role: "assistant", content: "回答 2" },
    ]);
    const { conversation } = makeConversation({ fetchMessages });

    await conversation.loadSession("s-1");

    expect(conversation.messages.value[0].skills).toEqual([A, B]);
    expect(conversation.messages.value[1].turnSkills).toEqual([A, B]);
    expect(conversation.messages.value[3].turnSkills).toEqual([B]);
  });

  it("没有技能快照时 turnSkills 为空", async () => {
    const stream = streamEvents([
      {
        event: "done",
        data: {
          run_id: "run-1",
          session_id: "s-1",
          status: "completed",
          reply: "ok",
        },
      },
    ]);
    const { conversation } = makeConversation({ stream });

    await conversation.sendUserMessage("hi");

    expect(conversation.messages.value[1].turnSkills).toEqual([]);
  });

  it("历史恢复最近一条 assistant 的建议动作", async () => {
    const suggestions = [{ action: "a1", label: "继续", message: "继续" }];
    const fetchMessages = vi.fn().mockResolvedValue([
      { role: "user", content: "hi" },
      { role: "assistant", content: "answer", suggested_actions: suggestions },
    ]);
    const { conversation } = makeConversation({ fetchMessages });

    await conversation.loadSession("s-1");

    expect(conversation.suggestedActions.value).toEqual(suggestions);
    expect(conversation.messages.value[1].suggestedActions).toEqual(suggestions);
  });

  it("历史最后一条是用户消息时不显示建议动作", async () => {
    const fetchMessages = vi.fn().mockResolvedValue([
      { role: "user", content: "hi" },
      {
        role: "assistant",
        content: "answer",
        suggested_actions: [{ action: "a1", label: "继续", message: "继续" }],
      },
      { role: "user", content: "新消息" },
    ]);
    const { conversation } = makeConversation({ fetchMessages });

    await conversation.loadSession("s-1");

    expect(conversation.suggestedActions.value).toEqual([]);
  });

  it("历史建议动作形状不符时不显示", async () => {
    const fetchMessages = vi.fn().mockResolvedValue([
      { role: "user", content: "hi" },
      {
        role: "assistant",
        content: "answer",
        suggested_actions: [{ label: "缺 message" }, { action: "a2", label: "有效", message: "有效" }],
      },
    ]);
    const { conversation } = makeConversation({ fetchMessages });

    await conversation.loadSession("s-1");

    expect(conversation.suggestedActions.value).toEqual([
      { action: "a2", label: "有效", message: "有效" },
    ]);
  });

  it("checkpoint 回退后恢复建议动作", async () => {
    const suggestions = [{ action: "a1", label: "继续", message: "继续" }];
    const fetchMessages = vi.fn().mockResolvedValue([
      { role: "user", content: "hi" },
      { role: "assistant", content: "answer", suggested_actions: suggestions },
    ]);
    restoreCheckpoint.mockResolvedValue({});
    const { conversation } = makeConversation({ fetchMessages });
    await conversation.loadSession("s-1");

    await conversation.restoreCheckpoint("cp-1");

    expect(conversation.suggestedActions.value).toEqual(suggestions);
  });

  it("实时完成把建议动作挂到 assistant 消息", async () => {
    const suggestions = [{ action: "a1", label: "继续", message: "继续" }];
    const stream = streamEvents([
      {
        event: "done",
        data: {
          run_id: "run-1",
          session_id: "s-1",
          status: "completed",
          reply: "ok",
          suggested_actions: suggestions,
        },
      },
    ]);
    const { conversation } = makeConversation({ stream });

    await conversation.sendUserMessage("hi");

    expect(conversation.messages.value[1].suggestedActions).toEqual(suggestions);
    expect(conversation.suggestedActions.value).toEqual(suggestions);
  });

  it("实时发送携带会话引用快照", async () => {
    const stream = streamEvents([
      {
        event: "done",
        data: {
          run_id: "run-1",
          session_id: "s-1",
          status: "completed",
          reply: "ok",
        },
      },
    ]);
    const { conversation } = makeConversation({ stream });
    const refs = [{ session_id: "s1", title: "目标公司调研" }];

    await conversation.sendUserMessage("参考一下", { sessionRefs: refs });

    expect(conversation.messages.value[0].sessionRefs).toEqual(refs);
  });

  it("历史恢复会话引用快照", async () => {
    const refs = [{ session_id: "s1", title: "目标公司调研" }];
    const fetchMessages = vi.fn().mockResolvedValue([
      { role: "user", content: "参考 @session:s1", session_refs: refs },
      { role: "assistant", content: "回答" },
    ]);
    const { conversation } = makeConversation({ fetchMessages });

    await conversation.loadSession("s-1");

    expect(conversation.messages.value[0].sessionRefs).toEqual(refs);
  });

  it("tool_status start 暴露 activeTool，end 后清除", async () => {
    let release;
    const stream = vi.fn(async (sid, message, { onEvent }) => {
      onEvent({
        event: "tool_status",
        data: { agent: "chat", tool: "search_knowledge", phase: "start" },
      });
      await new Promise((resolve) => {
        release = resolve;
      });
      onEvent({
        event: "tool_status",
        data: { agent: "chat", tool: "search_knowledge", phase: "end", ok: true },
      });
      onEvent({
        event: "done",
        data: {
          run_id: "run-1",
          session_id: "s-1",
          status: "completed",
          reply: "ok",
        },
      });
    });
    const { conversation } = makeConversation({ stream });

    const pending = conversation.sendUserMessage("hi");
    await tick();
    expect(conversation.activeTool.value).toEqual({
      tool: "search_knowledge",
      agent: "chat",
    });

    release();
    await pending;
    expect(conversation.activeTool.value).toBeNull();
  });

  it("tool_status start 透传 trust/source；旧事件缺失时保持原形状", async () => {
    let release;
    const stream = vi.fn(async (sid, message, { onEvent }) => {
      onEvent({
        event: "tool_status",
        data: {
          agent: "chat",
          tool: "search_knowledge",
          phase: "start",
          trust: "untrusted",
          source: "knowledge",
        },
      });
      await new Promise((resolve) => {
        release = resolve;
      });
      onEvent({
        event: "tool_status",
        data: { agent: "chat", tool: "search_knowledge", phase: "end", ok: true },
      });
      onEvent({
        event: "done",
        data: {
          run_id: "run-1",
          session_id: "s-1",
          status: "completed",
          reply: "ok",
        },
      });
    });
    const { conversation } = makeConversation({ stream });

    const pending = conversation.sendUserMessage("hi");
    await tick();
    expect(conversation.activeTool.value).toEqual({
      tool: "search_knowledge",
      agent: "chat",
      trust: "untrusted",
      source: "knowledge",
    });

    release();
    await pending;
    expect(conversation.activeTool.value).toBeNull();
  });

  it("approval 复用 normalizeApproval、移除空占位气泡且不显示为完成", async () => {
    const stream = streamEvents([
      {
        event: "approval",
        data: {
          run_id: "run-1",
          session_id: "s-1",
          status: "requires_approval",
          approval: {
            id: "a-1",
            tool: "save_resume",
            arguments_summary: "{}",
            expires_at: "2026-01-01T00:00:00Z",
          },
        },
      },
    ]);
    const { conversation } = makeConversation({ stream });

    await conversation.sendUserMessage("hi");

    expect(conversation.messages.value.map((m) => m.role)).toEqual(["user"]);
    expect(conversation.pendingApproval.value).toMatchObject({
      id: "a-1",
      tool: "save_resume",
    });
    expect(conversation.sending.value).toBe(false);
  });

  it("approval 前已产生文本时保留部分回复", async () => {
    const stream = streamEvents([
      { event: "delta", data: { text: "先查一下" } },
      {
        event: "approval",
        data: {
          run_id: "run-1",
          session_id: "s-1",
          status: "requires_approval",
          approval: { id: "a-1", tool: "save_resume" },
        },
      },
    ]);
    const { conversation } = makeConversation({ stream });

    await conversation.sendUserMessage("hi");

    expect(conversation.messages.value.map((m) => m.content)).toEqual([
      "hi",
      "先查一下",
    ]);
    expect("streaming" in conversation.messages.value[1]).toBe(false);
    expect(conversation.pendingApproval.value.id).toBe("a-1");
  });

  it("error 事件展示可读错误并保留已产生文本", async () => {
    const stream = streamEvents([
      { event: "delta", data: { text: "部分回复" } },
      { event: "error", data: { code: "model_error", message: "模型调用失败" } },
    ]);
    const { conversation } = makeConversation({ stream });

    await conversation.sendUserMessage("hi");

    expect(conversation.messages.value.map((m) => m.content)).toEqual([
      "hi",
      "部分回复",
    ]);
    expect("streaming" in conversation.messages.value[1]).toBe(false);
    expect(conversation.errorMessage.value).toBe("模型调用失败");
    expect(conversation.sending.value).toBe(false);
    expect(conversation.activeTool.value).toBeNull();
  });

  it("error 前没有文本时移除助手占位气泡", async () => {
    const stream = streamEvents([
      { event: "error", data: { code: "boom", message: "运行失败" } },
    ]);
    const { conversation } = makeConversation({ stream });

    await conversation.sendUserMessage("hi");

    expect(conversation.messages.value.map((m) => m.role)).toEqual(["user"]);
    expect(conversation.errorMessage.value).toBe("运行失败");
    expect(conversation.sending.value).toBe(false);
  });

  it("首个文本前 404 且存在本地会话：清空后不带 session_id 重试一次", async () => {
    const stream = vi
      .fn()
      .mockRejectedValueOnce(new ApiError("会话不存在", 404, "not_found"))
      .mockImplementationOnce(async (sid, message, { onEvent }) => {
        onEvent({
          event: "done",
          data: {
            run_id: "run-2",
            session_id: "s-new",
            status: "completed",
            reply: "ok",
          },
        });
      });
    const { conversation } = makeConversation({ stream });
    conversation.sessionId.value = "s-old";

    await conversation.sendUserMessage("hi");

    expect(stream).toHaveBeenCalledTimes(2);
    expect(stream.mock.calls[0][0]).toBe("s-old");
    expect(stream.mock.calls[1][0]).toBe("");
    expect(conversation.sessionId.value).toBe("s-new");
    expect(conversation.messages.value.map((m) => m.content)).toEqual([
      "hi",
      "ok",
    ]);
    expect(conversation.errorMessage.value).toBe("");
    expect(conversation.sending.value).toBe(false);
  });

  it("已产生文本后的 404 不重试，保留部分回复并提示错误", async () => {
    const stream = vi.fn(async (sid, message, { onEvent }) => {
      onEvent({ event: "delta", data: { text: "部分" } });
      throw new ApiError("会话不存在", 404, "not_found");
    });
    const { conversation } = makeConversation({ stream });
    conversation.sessionId.value = "s-old";

    await conversation.sendUserMessage("hi");

    expect(stream).toHaveBeenCalledTimes(1);
    expect(conversation.messages.value.map((m) => m.content)).toEqual([
      "hi",
      "部分",
    ]);
    expect(conversation.errorMessage.value).toBe("会话不存在");
    expect(conversation.sending.value).toBe(false);
  });

  it("cancelStream 中止读取、调用取消接口并保留部分回复", async () => {
    let capturedSignal;
    const stream = vi.fn((sid, message, { signal, onEvent }) => {
      capturedSignal = signal;
      onEvent({ event: "delta", data: { text: "部分回复" } });
      return new Promise((resolve, reject) => {
        signal.addEventListener("abort", () => {
          const error = new Error("aborted");
          error.name = "AbortError";
          reject(error);
        });
      });
    });
    const { conversation } = makeConversation({ stream });
    conversation.sessionId.value = "s-1";

    const pending = conversation.sendUserMessage("hi");
    await tick();
    expect(conversation.sending.value).toBe(true);

    const cancelled = conversation.cancelStream();
    expect(capturedSignal.aborted).toBe(true);
    expect(cancelAgentRun).toHaveBeenCalledWith("chat", "s-1");
    await cancelled;
    await pending;

    expect(conversation.sending.value).toBe(false);
    expect(conversation.errorMessage.value).toBe("");
    expect(conversation.messages.value.map((m) => m.content)).toEqual([
      "hi",
      "部分回复",
    ]);
    expect("streaming" in conversation.messages.value[1]).toBe(false);
  });

  it("切换/清空会话后丢弃迟到事件", async () => {
    let release;
    const stream = vi.fn((sid, message, { onEvent }) => {
      onEvent({ event: "delta", data: { text: "old" } });
      return new Promise((resolve) => {
        release = () => {
          onEvent({ event: "delta", data: { text: "late" } });
          onEvent({
            event: "done",
            data: {
              run_id: "run-1",
              session_id: "s-1",
              status: "completed",
              reply: "late",
            },
          });
          resolve();
        };
      });
    });
    const { conversation } = makeConversation({ stream });

    const pending = conversation.sendUserMessage("hi");
    await tick();
    expect(conversation.messages.value).toHaveLength(2);

    conversation.startNew();
    release();
    await pending;

    expect(conversation.messages.value).toEqual([]);
    expect(conversation.sessionId.value).toBe("");
    expect(conversation.errorMessage.value).toBe("");
    expect(conversation.sending.value).toBe(false);
    expect(conversation.activeTool.value).toBeNull();
  });

  it("meta 提前写入 session_id，cancelStream 调用取消接口并保留部分文本", async () => {
    let release;
    const stream = vi.fn(async (sid, message, options = {}) => {
      options.onEvent({
        event: "meta",
        data: { run_id: "run-meta", session_id: "s-meta" },
      });
      options.onEvent({ event: "delta", data: { agent: "chat", text: "部分" } });
      await new Promise((resolve) => {
        release = resolve;
        options.signal.addEventListener("abort", resolve, { once: true });
      });
      throw Object.assign(new Error("aborted"), { name: "AbortError" });
    });
    const { conversation } = makeConversation({ stream });

    const pending = conversation.sendUserMessage("hi");
    await tick();
    expect(conversation.sessionId.value).toBe("s-meta");

    await conversation.cancelStream();
    release();
    await pending;

    expect(cancelAgentRun).toHaveBeenCalledWith("chat", "s-meta");
    expect(conversation.messages.value.map((m) => m.role)).toEqual([
      "user",
      "assistant",
    ]);
    expect(conversation.messages.value[1].content).toBe("部分");
    expect(conversation.sending.value).toBe(false);
  });
});

describe("useConversation 思考过程", () => {
  it("reasoning 事件增量追加，且不混入正文", async () => {
    const stream = streamEvents([
      { event: "reasoning", data: { agent: "chat", text: "先" } },
      { event: "reasoning", data: { agent: "chat", text: "想一想" } },
      { event: "delta", data: { agent: "chat", text: "答案" } },
      {
        event: "done",
        data: {
          run_id: "run-1",
          session_id: "s-1",
          status: "completed",
          reply: "答案",
        },
      },
    ]);
    const { conversation } = makeConversation({ stream });

    await conversation.sendUserMessage("hi");

    const assistant = conversation.messages.value[1];
    expect(assistant.content).toBe("答案");
    // done 未携带 reasoning 时保留流式已收到的内容
    expect(assistant.reasoning).toBe("先想一想");
    expect("streaming" in assistant).toBe(false);
  });

  it("done 用完整 reasoning 覆盖流式增量", async () => {
    const stream = streamEvents([
      { event: "reasoning", data: { text: "部分" } },
      { event: "delta", data: { text: "答案" } },
      {
        event: "done",
        data: {
          run_id: "run-1",
          session_id: "s-1",
          status: "completed",
          reply: "答案",
          reasoning: "完整的思考内容",
        },
      },
    ]);
    const { conversation } = makeConversation({ stream });

    await conversation.sendUserMessage("hi");

    expect(conversation.messages.value[1]).toMatchObject({
      content: "答案",
      reasoning: "完整的思考内容",
    });
  });

  it("没有思考内容时 reasoning 为空串", async () => {
    const stream = streamEvents([
      { event: "delta", data: { text: "答案" } },
      {
        event: "done",
        data: {
          run_id: "run-1",
          session_id: "s-1",
          status: "completed",
          reply: "答案",
        },
      },
    ]);
    const { conversation } = makeConversation({ stream });

    await conversation.sendUserMessage("hi");

    expect(conversation.messages.value[1].reasoning).toBe("");
  });

  it("取消运行保留已收到的思考内容（即使正文为空）", async () => {
    const stream = vi.fn((sid, message, { signal, onEvent }) => {
      onEvent({ event: "reasoning", data: { text: "部分思考" } });
      return new Promise((resolve, reject) => {
        signal.addEventListener("abort", () => {
          const error = new Error("aborted");
          error.name = "AbortError";
          reject(error);
        });
      });
    });
    const { conversation } = makeConversation({ stream });
    conversation.sessionId.value = "s-1";

    const pending = conversation.sendUserMessage("hi");
    await tick();
    await conversation.cancelStream();
    await pending;

    expect(conversation.messages.value.map((m) => m.role)).toEqual([
      "user",
      "assistant",
    ]);
    expect(conversation.messages.value[1].content).toBe("");
    expect(conversation.messages.value[1].reasoning).toBe("部分思考");
    expect("streaming" in conversation.messages.value[1]).toBe(false);
  });

  it("404 重试时重置先前收到的思考内容", async () => {
    const stream = vi
      .fn()
      .mockImplementationOnce(async (sid, message, { onEvent }) => {
        onEvent({ event: "reasoning", data: { text: "旧会话思考" } });
        throw new ApiError("会话不存在", 404, "not_found");
      })
      .mockImplementationOnce(async (sid, message, { onEvent }) => {
        onEvent({
          event: "done",
          data: {
            run_id: "run-2",
            session_id: "s-new",
            status: "completed",
            reply: "ok",
            reasoning: "新会话思考",
          },
        });
      });
    const { conversation } = makeConversation({ stream });
    conversation.sessionId.value = "s-old";

    await conversation.sendUserMessage("hi");

    expect(stream).toHaveBeenCalledTimes(2);
    expect(conversation.messages.value.map((m) => m.content)).toEqual([
      "hi",
      "ok",
    ]);
    expect(conversation.messages.value[1].reasoning).toBe("新会话思考");
    expect(conversation.messages.value[1].reasoning).not.toContain("旧会话");
  });
});

describe("useConversation 运行中补充要求事件", () => {
  it("meta 写入 runId，steering 事件转交回调且 done 后保留 runId", async () => {
    const stream = streamEvents([
      { event: "meta", data: { run_id: "run-steer", session_id: "s-steer" } },
      {
        event: "steering_applied",
        data: {
          run_id: "run-steer",
          session_id: "s-steer",
          steering_id: 7,
          content: "改用 final.md",
          step: 3,
        },
      },
      {
        event: "done",
        data: {
          run_id: "run-steer",
          session_id: "s-steer",
          status: "completed",
          reply: "完成",
        },
      },
    ]);
    const onSteeringEvent = vi.fn();
    const { conversation } = makeConversation({ stream, onSteeringEvent });

    await conversation.sendUserMessage("读文件");

    expect(conversation.runId.value).toBe("run-steer");
    expect(onSteeringEvent).toHaveBeenCalledWith("steering_applied", {
      run_id: "run-steer",
      session_id: "s-steer",
      steering_id: 7,
      content: "改用 final.md",
      step: 3,
    });
    expect(conversation.sending.value).toBe(false);
  });
});
