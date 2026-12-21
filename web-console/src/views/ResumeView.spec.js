import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";

const routerMock = vi.hoisted(() => ({
  route: { query: {}, params: {} },
  replace: vi.fn(),
  push: vi.fn(),
}));

vi.mock("vue-router", () => ({
  useRoute: () => routerMock.route,
  useRouter: () => ({ replace: routerMock.replace, push: routerMock.push }),
}));

vi.mock("../api/agent", () => ({
  listAgents: vi.fn(),
  listResumes: vi.fn(),
  getResume: vi.fn(),
  deleteResume: vi.fn(),
  updateResumeContent: vi.fn(),
  sendAgentMessage: vi.fn(),
  sendResumeChatMessage: vi.fn(),
  streamAgentMessage: vi.fn(),
  getAgentMessages: vi.fn(),
  getResumeChatMessages: vi.fn(),
  getAgentResources: vi.fn(),
  getAgentEvents: vi.fn(),
  updateAgentResources: vi.fn(),
  createAgentSession: vi.fn(),
  cancelAgentRun: vi.fn(),
  decideApproval: vi.fn(),
  getAgentContext: vi.fn(),
  getAgentUsage: vi.fn(),
  listApprovals: vi.fn(),
  listCheckpoints: vi.fn(),
  restoreCheckpoint: vi.fn(),
  renameSession: vi.fn(),
  searchSessions: vi.fn(),
  exportSession: vi.fn(),
  createShareLink: vi.fn(),
  listShareLinks: vi.fn(),
  revokeShareLink: vi.fn(),
  getSharedSession: vi.fn(),
}));

vi.mock("../api/workspaces", () => ({
  listWorkspaces: vi.fn(),
  createWorkspace: vi.fn(),
  renameWorkspace: vi.fn(),
  deleteWorkspace: vi.fn(),
  listWorkspaceSessions: vi.fn(),
  moveSessionToWorkspace: vi.fn(),
  getSessionMeta: vi.fn(),
  listWorkspaceFiles: vi.fn(),
  uploadWorkspaceFiles: vi.fn(),
  downloadWorkspaceFile: vi.fn(),
  deleteWorkspaceFile: vi.fn(),
}));

vi.mock("../api/skills", () => ({ listSkills: vi.fn() }));
vi.mock("../api/knowledge", () => ({ listKnowledgeBases: vi.fn() }));
vi.mock("../api/assets", () => ({ uploadAsset: vi.fn() }));

import {
  createAgentSession,
  getAgentContext,
  getAgentEvents,
  getAgentResources,
  getAgentUsage,
  getResumeChatMessages,
  listAgents,
  listApprovals,
  listCheckpoints,
  listResumes,
  streamAgentMessage,
} from "../api/agent";
import {
  downloadWorkspaceFile,
  getSessionMeta,
  listWorkspaceFiles,
  listWorkspaces,
  listWorkspaceSessions,
  uploadWorkspaceFiles,
} from "../api/workspaces";
import { listKnowledgeBases } from "../api/knowledge";
import { listSkills } from "../api/skills";
import { extractFileRefs } from "../fileMention";
import ResumeView from "./ResumeView.vue";

const mounted = [];

function setDefaults() {
  routerMock.route = { query: {}, params: {} };
  listAgents.mockResolvedValue([{ name: "resume", capabilities: {} }]);
  listResumes.mockResolvedValue({ success: true, data: [] });
  listSkills.mockResolvedValue([]);
  listKnowledgeBases.mockResolvedValue([]);
  listWorkspaces.mockResolvedValue([
    { id: "w-1", name: "默认工作区", is_default: true },
  ]);
  listWorkspaceSessions.mockResolvedValue([]);
  getSessionMeta.mockResolvedValue({
    session_id: "s-1",
    agent: "resume",
    workspace_id: "w-1",
  });
  getAgentResources.mockResolvedValue({});
  getAgentContext.mockResolvedValue({});
  getAgentUsage.mockResolvedValue({});
  listApprovals.mockResolvedValue([]);
  listCheckpoints.mockResolvedValue([]);
  getAgentEvents.mockResolvedValue([]);
  getResumeChatMessages.mockResolvedValue([]);
  listWorkspaceFiles.mockResolvedValue({ entries: [] });
  uploadWorkspaceFiles.mockResolvedValue({ success: true });
  downloadWorkspaceFile.mockResolvedValue({
    blob: { text: vi.fn().mockResolvedValue("附件正文") },
    filename: "粘贴的 Markdown (1).md",
  });
}

async function mountView() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const wrapper = mount(ResumeView, { global: { plugins: [pinia] } });
  mounted.push(wrapper);
  await flushPromises();
  await flushPromises();
  return wrapper;
}

/** 构造并派发一个带 text/plain 的 paste 事件（jsdom 没有 ClipboardEvent 数据）。 */
function dispatchPaste(textarea, text) {
  const event = new Event("paste", { bubbles: true, cancelable: true });
  Object.defineProperty(event, "clipboardData", {
    value: { getData: (type) => (type === "text/plain" ? text : "") },
  });
  textarea.dispatchEvent(event);
  return event;
}

beforeEach(() => {
  vi.clearAllMocks();
  setDefaults();
});

afterEach(() => {
  while (mounted.length) mounted.pop().unmount();
});

describe("ResumeView paste attachments", () => {
  it("pre-creates a resume session, uploads the paste and sends the @path as file_refs", async () => {
    const text = `简历素材\n${"a".repeat(1200)}`;
    streamAgentMessage.mockImplementation(async (agent, sid, message, extra, options) => {
      options.onEvent({
        event: "done",
        data: {
          status: "completed",
          session_id: extra.draft_session_id || sid || "s-new",
          reply: "已收到",
        },
      });
    });

    const wrapper = await mountView();
    const textarea = wrapper.find("textarea").element;

    dispatchPaste(textarea, text);
    await vi.waitFor(() => {
      expect(wrapper.find(".composer-attachment").exists()).toBe(true);
    });

    expect(createAgentSession).not.toHaveBeenCalled();
    expect(uploadWorkspaceFiles).toHaveBeenCalledTimes(1);
    const draftDir = uploadWorkspaceFiles.mock.calls[0][1];
    const draftId = draftDir.split("/")[1];
    expect(draftId).toMatch(/^[0-9a-f-]{36}$/);
    expect(uploadWorkspaceFiles.mock.calls[0][3]).toEqual({
      sessionId: draftId,
    });
    // 输入框不出现内部路径；附件以 chip 形式展示在输入框上方。
    expect(textarea.value).not.toContain(text);
    expect(textarea.value).not.toContain("pasted/");
    expect(extractFileRefs(textarea.value)).toHaveLength(0);
    expect(wrapper.find(".composer-attachment").text()).toContain("简历素材");

    await wrapper.find(".btn-send").trigger("click");
    await flushPromises();

    expect(streamAgentMessage).toHaveBeenCalledTimes(1);
    const call = streamAgentMessage.mock.calls[0];
    expect(call[0]).toBe("resume");
    expect(call[3].draft_session_id).toBe(draftId);
    expect(call[3].file_refs).toEqual([`pasted/${draftId}/简历素材.txt`]);
    expect(call[3].display_message).toContain(
      `@"pasted/${draftId}/简历素材.txt"`
    );
    expect(call[2]).not.toContain(text);
  });

  it("clears the draft text and pasted attachments when starting a new session", async () => {
    const wrapper = await mountView();
    const textarea = wrapper.find("textarea");
    await textarea.setValue("还没发送的草稿");

    dispatchPaste(textarea.element, `新附件\n${"b".repeat(1200)}`);
    await vi.waitFor(() => {
      expect(wrapper.find(".composer-attachment").exists()).toBe(true);
    });

    await wrapper.find(".ws-new-session").trigger("click");
    await flushPromises();

    expect(wrapper.find("textarea").element.value).toBe("");
    expect(wrapper.find(".composer-attachment").exists()).toBe(false);
  });

  it("opens the shared preview drawer from a historical attachment card", async () => {
    routerMock.route = { query: { workspace: "w-1", session: "s-1" }, params: {} };
    getResumeChatMessages.mockResolvedValue([
      {
        id: 1,
        role: "user",
        content: '参考 @"pasted/s-1/粘贴的 Markdown (1).md"',
      },
      { id: 2, role: "assistant", content: "好的" },
    ]);

    const wrapper = await mountView();

    const card = wrapper.find(".attachment-card");
    expect(card.exists()).toBe(true);
    await card.trigger("click");
    await flushPromises();

    expect(downloadWorkspaceFile).toHaveBeenCalledWith(
      "w-1",
      "pasted/s-1/粘贴的 Markdown (1).md",
      { sessionId: "s-1" }
    );
    const drawer = wrapper.find(".file-preview-drawer");
    expect(drawer.exists()).toBe(true);
    expect(drawer.find(".preview-content").text()).toBe("附件正文");
  });
});
