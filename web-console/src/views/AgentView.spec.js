import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { h } from "vue";

const routerMock = vi.hoisted(() => ({
  route: { query: {}, params: { name: "chat" } },
  replace: vi.fn(),
  push: vi.fn(),
}));

vi.mock("vue-router", () => ({
  useRoute: () => routerMock.route,
  useRouter: () => ({ replace: routerMock.replace, push: routerMock.push }),
}));

vi.mock("../api/agent", () => ({
  listAgents: vi.fn(),
  renameSession: vi.fn(),
  searchSessions: vi.fn(),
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

import { listAgents } from "../api/agent";
import { listWorkspaces, listWorkspaceSessions } from "../api/workspaces";
import AgentView from "./AgentView.vue";

const newSession = vi.fn();

const AgentChatStub = {
  name: "AgentChat",
  props: {
    agent: { type: String, default: "" },
    title: { type: String, default: "" },
    sessionTitle: { type: String, default: "" },
    capabilities: { type: Object, default: () => ({}) },
  },
  setup(props, { expose }) {
    expose({ newSession });
    return () => h("div", { class: "agent-chat-stub" });
  },
};

beforeEach(() => {
  vi.clearAllMocks();
  routerMock.route = { query: {}, params: { name: "chat" } };
  listAgents.mockResolvedValue([
    { name: "chat", title: "日常聊天", capabilities: {} },
  ]);
  listWorkspaces.mockResolvedValue([
    { id: "w-1", name: "默认工作区", is_default: true },
  ]);
  listWorkspaceSessions.mockResolvedValue([]);
});

describe("AgentView new session", () => {
  it("resets the chat composer even when the URL has no session", async () => {
    const pinia = createPinia();
    setActivePinia(pinia);
    const wrapper = mount(AgentView, {
      global: { plugins: [pinia], stubs: { AgentChat: AgentChatStub } },
    });
    await flushPromises();
    await flushPromises();

    await wrapper.find(".ws-new-session").trigger("click");

    expect(newSession).toHaveBeenCalledTimes(1);
    wrapper.unmount();
  });
});
