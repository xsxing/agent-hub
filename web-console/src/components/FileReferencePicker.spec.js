import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

vi.mock("../api/workspaces", () => ({
  listWorkspaceFiles: vi.fn(),
}));

vi.mock("../api/agent", () => ({
  getAgentMessages: vi.fn(),
}));

import { listWorkspaceFiles } from "../api/workspaces";
import { getAgentMessages } from "../api/agent";
import FileReferencePicker from "./FileReferencePicker.vue";

function mountPicker(props = {}) {
  return mount(FileReferencePicker, {
    props: { open: true, workspaceId: "w-1", query: "", ...props },
  });
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("FileReferencePicker", () => {
  it("lazy-loads the current directory and normalizes entries", async () => {
    listWorkspaceFiles.mockResolvedValue({
      entries: [
        { name: "docs", is_dir: true },
        { name: "a.txt", type: "file" },
        { name: "b.md", kind: "file", path: "b.md" },
      ],
    });

    const wrapper = mountPicker();
    await flushPromises();

    expect(listWorkspaceFiles).toHaveBeenCalledWith("w-1", "");
    const rows = wrapper.findAll(".picker-row");
    // 目录排在文件前
    expect(rows).toHaveLength(3);
    expect(rows[0].text()).toContain("docs");
    expect(rows[0].text()).toContain("目录");
    expect(rows[1].text()).toContain("a.txt");
    expect(rows[2].text()).toContain("b.md");
  });

  it("filters entries by query case-insensitively", async () => {
    listWorkspaceFiles.mockResolvedValue({
      entries: [
        { name: "docs", is_dir: true },
        { name: "a.txt", type: "file" },
        { name: "B.MD", type: "file" },
      ],
    });

    const wrapper = mountPicker({ query: "b" });
    await flushPromises();

    const rows = wrapper.findAll(".picker-row");
    expect(rows).toHaveLength(1);
    expect(rows[0].text()).toContain("B.MD");
  });

  it("navigates into directories and builds child paths", async () => {
    listWorkspaceFiles
      .mockResolvedValueOnce({
        entries: [{ name: "docs", is_dir: true }],
      })
      .mockResolvedValueOnce({
        path: "docs",
        entries: [{ name: "spec.md", type: "file" }],
      });

    const wrapper = mountPicker();
    await flushPromises();

    await wrapper.find(".picker-row.dir").trigger("click");
    await flushPromises();

    expect(listWorkspaceFiles).toHaveBeenLastCalledWith("w-1", "docs");
    const row = wrapper.find(".picker-row");
    expect(row.text()).toContain("spec.md");
    // 响应里只有 name：path 由当前目录拼接
    expect(wrapper.find(".breadcrumb").text()).toContain("docs");
  });

  it("emits the relative path when a file is selected", async () => {
    listWorkspaceFiles.mockResolvedValue({
      entries: [{ name: "spec.md", type: "file", path: "docs/spec.md" }],
    });

    const wrapper = mountPicker();
    await flushPromises();

    await wrapper.find(".picker-row").trigger("click");
    expect(wrapper.emitted("select")).toEqual([["docs/spec.md"]]);
  });

  it("shows an empty state when the directory has no entries", async () => {
    listWorkspaceFiles.mockResolvedValue({ entries: [] });

    const wrapper = mountPicker();
    await flushPromises();

    expect(wrapper.find(".picker-hint").text()).toContain("此目录为空");
  });

  it("shows the API error and can retry", async () => {
    listWorkspaceFiles
      .mockRejectedValueOnce(new Error("boom"))
      .mockResolvedValueOnce({
        entries: [{ name: "a.txt", type: "file" }],
      });

    const wrapper = mountPicker();
    await flushPromises();

    expect(wrapper.find(".picker-error").text()).toContain("boom");

    await wrapper.find(".picker-error .retry").trigger("click");
    await flushPromises();

    expect(wrapper.findAll(".picker-row")).toHaveLength(1);
  });

  it("shows a no-workspace state without calling the API", async () => {
    const wrapper = mountPicker({ workspaceId: "" });
    await flushPromises();

    expect(wrapper.find(".picker-hint").text()).toContain("当前没有工作区");
    expect(listWorkspaceFiles).not.toHaveBeenCalled();
  });

  it("emits close from the close button", async () => {
    listWorkspaceFiles.mockResolvedValue({ entries: [] });

    const wrapper = mountPicker();
    await flushPromises();

    await wrapper.find(".picker-close").trigger("click");
    expect(wrapper.emitted("close")).toHaveLength(1);
  });

  it("does not render when closed", () => {
    const wrapper = mountPicker({ open: false });
    expect(wrapper.find(".file-picker").exists()).toBe(false);
    expect(listWorkspaceFiles).not.toHaveBeenCalled();
  });

  it("lists workspace sessions in the 会话 tab and excludes the current session", async () => {
    listWorkspaceFiles.mockResolvedValue({ entries: [] });
    const sessions = [
      { sessionId: "s1", agent: "chat", title: "当前会话", updatedAt: "2026-12-09T10:00:00Z" },
      { sessionId: "s2", agent: "chat", title: "目标公司调研", updatedAt: "2026-12-09T11:00:00Z" },
      { sessionId: "s3", agent: "resume", title: "简历初稿", updatedAt: "2026-12-08T11:00:00Z" },
    ];
    const wrapper = mountPicker({ sessions, currentSessionId: "s1" });
    await flushPromises();

    await wrapper.findAll(".picker-tabs button")[1].trigger("click");

    const rows = wrapper.findAll(".picker-row.session");
    expect(rows).toHaveLength(2);
    expect(rows[0].text()).toContain("目标公司调研");
    expect(rows[0].text()).toContain("聊天");
    expect(rows[1].text()).toContain("简历初稿");
    expect(rows[1].text()).toContain("简历");
    expect(wrapper.text()).not.toContain("当前会话");
  });

  it("offers recent and custom message modes after a session is chosen", async () => {
    listWorkspaceFiles.mockResolvedValue({ entries: [] });
    const sessions = [
      { sessionId: "s2", agent: "chat", title: "目标公司调研", updatedAt: "2026-12-09T11:00:00Z" },
    ];
    const wrapper = mountPicker({ sessions, currentSessionId: "s1" });
    await flushPromises();

    await wrapper.findAll(".picker-tabs button")[1].trigger("click");
    await wrapper.find(".picker-row.session").trigger("click");

    expect(wrapper.text()).toContain("引用最近对话");
    expect(wrapper.text()).toContain("自定义选择历史消息");

    await wrapper.find(".use-recent").trigger("click");
    expect(wrapper.emitted("select-session")).toEqual([
      [{ session: sessions[0], messageIds: null }],
    ]);
  });

  it("loads history messages and emits selected message ids in custom mode", async () => {
    listWorkspaceFiles.mockResolvedValue({ entries: [] });
    getAgentMessages.mockResolvedValue([
      { id: 1, role: "user", content: "第一条" },
      { id: 2, role: "assistant", content: "第二条" },
      { id: 3, role: "tool", content: "工具消息" },
      { id: 4, role: "user", content: "第三条" },
    ]);
    const sessions = [
      { sessionId: "s2", agent: "chat", title: "目标公司调研", updatedAt: "" },
    ];
    const wrapper = mountPicker({ sessions, currentSessionId: "s1" });
    await flushPromises();

    await wrapper.findAll(".picker-tabs button")[1].trigger("click");
    await wrapper.find(".picker-row.session").trigger("click");
    await wrapper.find(".session-mode-custom").trigger("click");
    await flushPromises();

    expect(getAgentMessages).toHaveBeenCalledWith("chat", "s2");
    const rows = wrapper.findAll(".session-message");
    expect(rows).toHaveLength(3);
    expect(wrapper.find(".use-selected").attributes("disabled")).toBeDefined();

    await rows[0].find("input").setValue(true);
    await rows[2].find("input").setValue(true);
    await wrapper.find(".use-selected").trigger("click");
    expect(wrapper.emitted("select-session")).toEqual([
      [{ session: sessions[0], messageIds: [1, 4] }],
    ]);
  });

  it("shows a readable error when session messages fail to load", async () => {
    listWorkspaceFiles.mockResolvedValue({ entries: [] });
    getAgentMessages.mockRejectedValue(new Error("加载失败"));
    const sessions = [{ sessionId: "s2", agent: "chat", title: "会话", updatedAt: "" }];
    const wrapper = mountPicker({ sessions, currentSessionId: "s1" });
    await flushPromises();
    await wrapper.findAll(".picker-tabs button")[1].trigger("click");
    await wrapper.find(".picker-row.session").trigger("click");
    await wrapper.find(".session-mode-custom").trigger("click");
    await flushPromises();
    expect(wrapper.find(".picker-error").text()).toContain("加载失败");
  });

  it("filters sessions by title and agent", async () => {
    listWorkspaceFiles.mockResolvedValue({ entries: [] });
    const sessions = [
      { sessionId: "s2", agent: "chat", title: "目标公司调研", updatedAt: "" },
      { sessionId: "s3", agent: "resume", title: "简历初稿", updatedAt: "" },
    ];
    const wrapper = mountPicker({ sessions, query: "调研" });
    await flushPromises();

    await wrapper.findAll(".picker-tabs button")[1].trigger("click");

    const rows = wrapper.findAll(".picker-row.session");
    expect(rows).toHaveLength(1);
    expect(rows[0].text()).toContain("目标公司调研");
  });

  it("shows a no-session state in the 会话 tab", async () => {
    listWorkspaceFiles.mockResolvedValue({ entries: [] });
    const wrapper = mountPicker({ sessions: [], currentSessionId: "s1" });
    await flushPromises();

    await wrapper.findAll(".picker-tabs button")[1].trigger("click");

    expect(wrapper.find(".picker-hint").text()).toContain("暂无可引用的会话");
  });

  it("does not list the pasted directory or its contents", async () => {
    listWorkspaceFiles.mockResolvedValue({
      entries: [
        { name: "pasted", is_dir: true },
        { name: "notes.md", type: "file" },
        { name: "粘贴的文本 (1).txt", type: "file", path: "pasted/s1/粘贴的文本 (1).txt" },
      ],
    });

    const wrapper = mountPicker();
    await flushPromises();

    const rows = wrapper.findAll(".picker-row");
    expect(rows).toHaveLength(1);
    expect(rows[0].text()).toContain("notes.md");
    expect(wrapper.text()).not.toContain("pasted");
    expect(wrapper.text()).not.toContain("粘贴的文本");
  });

  it("shows an empty state when only pasted entries exist", async () => {
    listWorkspaceFiles.mockResolvedValue({
      entries: [{ name: "pasted", is_dir: true }],
    });

    const wrapper = mountPicker();
    await flushPromises();

    expect(wrapper.find(".picker-hint").text()).toContain("此目录为空");
  });
});
