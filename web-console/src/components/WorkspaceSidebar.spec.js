import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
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
