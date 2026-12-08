import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

vi.mock("../api/workspaces", () => ({
  listWorkspaceFiles: vi.fn(),
}));

import { listWorkspaceFiles } from "../api/workspaces";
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
});
