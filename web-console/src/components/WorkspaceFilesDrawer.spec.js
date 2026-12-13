import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";

import { useWorkspaceStore } from "../stores/workspace";
import WorkspaceFilesDrawer from "./WorkspaceFilesDrawer.vue";

function mountDrawer(props = {}) {
  const pinia = createPinia();
  setActivePinia(pinia);
  const store = useWorkspaceStore();
  store.files = [];
  store.filesPath = "";
  store.filesLoading = false;
  store.uploading = false;
  store.loadFiles = vi.fn().mockResolvedValue(undefined);
  store.uploadFiles = vi.fn().mockResolvedValue(undefined);
  store.deleteFile = vi.fn().mockResolvedValue(undefined);
  store.downloadFile = vi.fn().mockResolvedValue(undefined);

  const wrapper = mount(WorkspaceFilesDrawer, {
    props: {
      open: true,
      workspaceId: "w-1",
      workspaceName: "项目",
      sessionId: "s1",
      ...props,
    },
    global: { plugins: [pinia] },
  });
  return { wrapper, store };
}

function buttonByText(wrapper, text) {
  return wrapper.findAll("button").find((button) => button.text() === text);
}

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("WorkspaceFilesDrawer", () => {
  it("hides the pasted directory from ordinary file browsing", async () => {
    const { wrapper, store } = mountDrawer();
    store.files = [
      { name: "pasted", path: "pasted", isDir: true },
      { name: "notes.md", path: "notes.md", isDir: false },
    ];
    await flushPromises();

    const rows = wrapper.findAll(".file-row");
    expect(rows).toHaveLength(1);
    expect(rows[0].text()).toContain("notes.md");
    expect(wrapper.text()).not.toContain("pasted");
  });

  it("lists only the current session's pasted attachments through the dedicated entry", async () => {
    const { wrapper, store } = mountDrawer();
    await flushPromises();
    expect(store.loadFiles).toHaveBeenCalledWith("w-1", "");

    await buttonByText(wrapper, "粘贴附件").trigger("click");
    expect(store.loadFiles).toHaveBeenCalledWith("w-1", "pasted/s1", "s1");

    store.files = [
      {
        name: "粘贴的 Markdown (1).md",
        path: "pasted/s1/粘贴的 Markdown (1).md",
        isDir: false,
      },
    ];
    await flushPromises();

    const rows = wrapper.findAll(".file-row");
    expect(rows).toHaveLength(1);
    expect(rows[0].text()).toContain("粘贴的 Markdown (1).md");
    expect(buttonByText(wrapper, "返回文件")).toBeTruthy();
    // 粘贴附件模式只查看/删除，不提供上传入口
    expect(buttonByText(wrapper, "上传文件")).toBeFalsy();
    expect(wrapper.find(".paste-banner").text()).toContain("当前会话");
  });

  it("deletes the selected pasted attachment with the session id", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const { wrapper, store } = mountDrawer();
    await flushPromises();

    await buttonByText(wrapper, "粘贴附件").trigger("click");
    store.files = [
      {
        name: "粘贴的文本 (1).txt",
        path: "pasted/s1/粘贴的文本 (1).txt",
        isDir: false,
      },
    ];
    await flushPromises();

    await wrapper.find(".btn-danger").trigger("click");
    await flushPromises();

    expect(store.deleteFile).toHaveBeenCalledWith(
      "w-1",
      "pasted/s1/粘贴的文本 (1).txt",
      false,
      "s1"
    );
  });

  it("returns to ordinary browsing from paste mode", async () => {
    const { wrapper, store } = mountDrawer();
    await flushPromises();

    await buttonByText(wrapper, "粘贴附件").trigger("click");
    store.loadFiles.mockClear();
    await buttonByText(wrapper, "返回文件").trigger("click");

    expect(store.loadFiles).toHaveBeenCalledWith("w-1", "", "");
    expect(buttonByText(wrapper, "粘贴附件")).toBeTruthy();
  });

  it("does not offer the paste entry without a current session", async () => {
    const { wrapper } = mountDrawer({ sessionId: "" });
    await flushPromises();

    expect(buttonByText(wrapper, "粘贴附件")).toBeFalsy();
  });
});
