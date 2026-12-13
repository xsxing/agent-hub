import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

vi.mock("../api/workspaces", () => ({
  downloadWorkspaceFile: vi.fn(),
}));

import { downloadWorkspaceFile } from "../api/workspaces";
import FilePreviewDrawer from "./FilePreviewDrawer.vue";

const PATH = "pasted/s-1/浏览器粘贴测试.md";

function textBlob(text) {
  return { text: vi.fn().mockResolvedValue(text) };
}

function mountDrawer(props = {}) {
  return mount(FilePreviewDrawer, {
    props: {
      open: true,
      workspaceId: "w-1",
      sessionId: "s-1",
      path: PATH,
      title: "浏览器粘贴测试",
      ...props,
    },
  });
}

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("FilePreviewDrawer", () => {
  it("loads text with the session id encoded in the pasted path", async () => {
    downloadWorkspaceFile.mockResolvedValue({
      blob: textBlob("# 正文"),
      filename: "浏览器粘贴测试.md",
    });

    const wrapper = mountDrawer({ sessionId: "other" });
    await flushPromises();

    expect(downloadWorkspaceFile).toHaveBeenCalledWith("w-1", PATH, {
      sessionId: "s-1",
    });
    expect(wrapper.find(".preview-content").text()).toBe("# 正文");
    expect(wrapper.find(".preview-title h3").text()).toBe("浏览器粘贴测试");
    expect(wrapper.text()).toContain("本会话附件");
    expect(wrapper.text()).not.toContain("pasted/s-1");
    expect(wrapper.text()).not.toContain("s-1/");
  });

  it("shows a loading state while the file is being read", async () => {
    let resolve;
    downloadWorkspaceFile.mockReturnValue(
      new Promise((r) => {
        resolve = r;
      })
    );

    const wrapper = mountDrawer();
    await Promise.resolve();

    expect(wrapper.find(".preview-hint").text()).toContain("正在加载附件");

    resolve({ blob: textBlob("done"), filename: "x.md" });
    await flushPromises();

    expect(wrapper.find(".preview-content").text()).toBe("done");
  });

  it("renders a readable missing-file state on 404", async () => {
    downloadWorkspaceFile.mockRejectedValue({ status: 404 });

    const wrapper = mountDrawer();
    await flushPromises();

    expect(wrapper.find(".preview-error.missing").text()).toContain(
      "文件不存在"
    );
    expect(wrapper.find(".preview-foot button").attributes("disabled")).toBeDefined();
  });

  it("renders a generic read error", async () => {
    downloadWorkspaceFile.mockRejectedValue(new Error("读取超时"));

    const wrapper = mountDrawer();
    await flushPromises();

    expect(wrapper.find(".preview-error").text()).toContain("读取超时");
  });

  it("copies content and reports success", async () => {
    downloadWorkspaceFile.mockResolvedValue({
      blob: textBlob("复制我"),
      filename: "a.md",
    });
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    const wrapper = mountDrawer();
    await flushPromises();
    await wrapper.findAll(".preview-foot button")[0].trigger("click");
    await flushPromises();

    expect(writeText).toHaveBeenCalledWith("复制我");
    expect(wrapper.findAll(".preview-foot button")[0].text()).toBe("已复制");
  });

  it("closes on Escape and backdrop click", async () => {
    downloadWorkspaceFile.mockResolvedValue({
      blob: textBlob("x"),
      filename: "a.md",
    });

    const wrapper = mountDrawer();
    await flushPromises();

    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    await wrapper.vm.$nextTick();
    expect(wrapper.emitted("close")).toHaveLength(1);

    await wrapper.find(".preview-backdrop").trigger("click");
    expect(wrapper.emitted("close")).toHaveLength(2);
  });

  it("does not render or fetch when closed", async () => {
    const wrapper = mountDrawer({ open: false });
    await flushPromises();

    expect(wrapper.find(".file-preview-drawer").exists()).toBe(false);
    expect(downloadWorkspaceFile).not.toHaveBeenCalled();
  });
});
