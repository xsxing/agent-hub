import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

const searchSessionsMock = vi.hoisted(() => vi.fn());
vi.mock("../api/agent", () => ({ searchSessions: searchSessionsMock }));

import WorkspaceSidebar from "./WorkspaceSidebar.vue";

const workspaces = [{ id: "w1", name: "默认工作区", isDefault: true }];
const sessions = [
  {
    sessionId: "s-chat",
    agent: "chat",
    title: "聊天会话",
    updatedAt: "2026-12-09T10:00:00Z",
  },
  {
    sessionId: "s-resume",
    agent: "resume",
    title: "简历会话",
    updatedAt: "2026-12-09T11:00:00Z",
  },
  {
    sessionId: "s-general",
    agent: "general",
    title: "通用会话",
    updatedAt: "2026-12-09T12:00:00Z",
  },
];

function mountSidebar(props = {}) {
  return mount(WorkspaceSidebar, {
    props: {
      workspaces,
      selectedId: "w1",
      sessions,
      ...props,
    },
  });
}

function titles(wrapper) {
  return wrapper.findAll(".ws-session-title").map((item) => item.text());
}

describe("WorkspaceSidebar 按 agent 过滤会话", () => {
  it("chat 页只显示 chat 会话", () => {
    const wrapper = mountSidebar({ agent: "chat" });

    expect(titles(wrapper)).toEqual(["聊天会话"]);
    expect(wrapper.find(".ws-agent-badge").exists()).toBe(false);
  });

  it("resume 页只显示 resume 会话", () => {
    const wrapper = mountSidebar({ agent: "resume" });

    expect(titles(wrapper)).toEqual(["简历会话"]);
    expect(wrapper.find(".ws-agent-badge").exists()).toBe(false);
  });

  it("未指定 agent 时显示全部会话", () => {
    const wrapper = mountSidebar({ agent: "" });

    expect(titles(wrapper)).toEqual(["聊天会话", "简历会话", "通用会话"]);
  });

  it("当前 agent 没有会话时显示空状态，不借用其他 agent 的会话", () => {
    const wrapper = mountSidebar({ agent: "planner" });

    expect(titles(wrapper)).toEqual([]);
    expect(wrapper.find(".ws-session").exists()).toBe(false);
    expect(wrapper.find(".ws-empty").text()).toContain("当前 agent 还没有会话");
    expect(wrapper.find(".ws-empty").text()).toContain("点击上方「+ 新建会话」");
    // 顶部常驻入口保留，空状态内部不再重复渲染按钮。
    expect(wrapper.find(".ws-new-session").exists()).toBe(true);
    expect(wrapper.find(".ws-empty button").exists()).toBe(false);
  });

  it("隐藏没有消息的非当前会话，保留当前空会话", () => {
    const wrapper = mountSidebar({
      agent: "chat",
      activeSessionId: "s-active-empty",
      sessions: [
        ...sessions,
        {
          sessionId: "s-empty",
          agent: "chat",
          title: "空会话",
          updatedAt: "2026-12-09T13:00:00Z",
          messageCount: 0,
        },
        {
          sessionId: "s-active-empty",
          agent: "chat",
          title: "当前空会话",
          updatedAt: "2026-12-09T14:00:00Z",
          messageCount: 0,
        },
      ],
    });

    expect(titles(wrapper)).toEqual(["聊天会话", "当前空会话"]);
  });

  it("切换 agent 后列表响应式收窄", async () => {
    const wrapper = mountSidebar({ agent: "chat" });
    expect(titles(wrapper)).toEqual(["聊天会话"]);

    await wrapper.setProps({ agent: "resume" });

    expect(titles(wrapper)).toEqual(["简历会话"]);
  });

  it("切到全部会话时显示所有会话与 agent 徽标", async () => {
    const wrapper = mountSidebar({ agent: "chat" });
    expect(titles(wrapper)).toEqual(["聊天会话"]);
    expect(wrapper.find(".ws-agent-badge").exists()).toBe(false);

    await wrapper.findAll(".ws-session-scope button")[1].trigger("click");

    expect(titles(wrapper)).toEqual(["聊天会话", "简历会话", "通用会话"]);
    expect(wrapper.findAll(".ws-agent-badge")).toHaveLength(3);
    expect(wrapper.findAll(".ws-agent-badge").map((b) => b.text())).toEqual([
      "聊天",
      "简历",
      "general",
    ]);
  });

  it("从全部会话切回当前 agent", async () => {
    const wrapper = mountSidebar({ agent: "chat" });
    await wrapper.findAll(".ws-session-scope button")[1].trigger("click");
    expect(titles(wrapper)).toHaveLength(3);

    await wrapper.findAll(".ws-session-scope button")[0].trigger("click");

    expect(titles(wrapper)).toEqual(["聊天会话"]);
    expect(wrapper.find(".ws-agent-badge").exists()).toBe(false);
  });
});

describe("WorkspaceSidebar 会话搜索", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    searchSessionsMock.mockReset();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("debounces search input and shows snippet results", async () => {
    searchSessionsMock.mockResolvedValue({
      items: [
        {
          session_id: "s-hit",
          agent: "chat",
          workspace_id: "w1",
          title: "退款政策讨论",
          snippet: "…商品完好七天内可退…",
          match_count: 2,
          updated_at: "2026-12-09T10:00:00Z",
        },
      ],
      total: 3,
    });
    const wrapper = mountSidebar({ agent: "chat" });

    const input = wrapper.find(".ws-search-input");
    expect(input.exists()).toBe(true);
    await input.setValue("退款");
    expect(searchSessionsMock).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(299);
    expect(searchSessionsMock).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    await flushPromises();

    expect(searchSessionsMock).toHaveBeenCalledTimes(1);
    expect(searchSessionsMock).toHaveBeenCalledWith({
      q: "退款",
      workspace_id: "w1",
      agent: "chat",
    });
    expect(wrapper.findAll(".ws-search-item")).toHaveLength(1);
    expect(wrapper.find(".ws-search-snippet").text()).toContain("商品完好七天内可退");
    expect(wrapper.find(".ws-search-count").text()).toContain("命中 2 处");
    expect(wrapper.text()).toContain("共 3 条结果");

    await wrapper.find(".ws-search-item .ws-session-open").trigger("click");
    const emitted = wrapper.emitted("open-session");
    expect(emitted).toHaveLength(1);
    expect(emitted[0][0]).toMatchObject({
      sessionId: "s-hit",
      agent: "chat",
      workspaceId: "w1",
      title: "退款政策讨论",
    });
  });

  it("clearing search restores the normal session list", async () => {
    searchSessionsMock.mockResolvedValue({
      items: [
        {
          session_id: "s-hit",
          agent: "chat",
          title: "退款政策讨论",
          snippet: "退款",
        },
      ],
      total: 1,
    });
    const wrapper = mountSidebar({ agent: "chat" });

    await wrapper.find(".ws-search-input").setValue("退款");
    await vi.advanceTimersByTimeAsync(300);
    await flushPromises();
    expect(wrapper.find(".ws-search-item").exists()).toBe(true);
    expect(wrapper.find(".ws-session-list:not(.ws-search-list)").exists()).toBe(false);

    await wrapper.find(".ws-search-clear").trigger("click");
    expect(wrapper.find(".ws-search-input").element.value).toBe("");
    expect(wrapper.find(".ws-search-item").exists()).toBe(false);
    expect(titles(wrapper)).toEqual(["聊天会话"]);
  });

  it("searches across all agents when the scope is switched to all", async () => {
    searchSessionsMock.mockResolvedValue({ items: [], total: 0 });
    const wrapper = mountSidebar({ agent: "chat" });

    await wrapper.findAll(".ws-session-scope button")[1].trigger("click");
    await wrapper.find(".ws-search-input").setValue("alpha");
    await vi.advanceTimersByTimeAsync(300);
    await flushPromises();

    expect(searchSessionsMock).toHaveBeenCalledWith({
      q: "alpha",
      workspace_id: "w1",
    });
    expect(wrapper.find(".ws-search-empty").text()).toContain("未找到");
  });

  it("shows search errors with retry", async () => {
    searchSessionsMock
      .mockRejectedValueOnce(new Error("搜索失败"))
      .mockResolvedValueOnce({
        items: [{ session_id: "s1", agent: "chat", title: "命中" }],
        total: 1,
      });
    const wrapper = mountSidebar({ agent: "chat" });

    await wrapper.find(".ws-search-input").setValue("alpha");
    await vi.advanceTimersByTimeAsync(300);
    await flushPromises();
    expect(wrapper.find(".ws-error").text()).toContain("搜索失败");

    await wrapper.find(".ws-error .link-btn").trigger("click");
    await flushPromises();
    expect(searchSessionsMock).toHaveBeenCalledTimes(2);
    expect(wrapper.find(".ws-search-item").exists()).toBe(true);
  });
});
