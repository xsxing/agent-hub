import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

const apiMock = vi.hoisted(() => ({
  exportSession: vi.fn(),
  createShareLink: vi.fn(),
  listShareLinks: vi.fn(),
  revokeShareLink: vi.fn(),
}));
vi.mock("../api/agent", () => apiMock);
const triggerDownloadMock = vi.hoisted(() => vi.fn());
vi.mock("../download", () => ({ triggerDownload: triggerDownloadMock }));

import SessionActions from "./SessionActions.vue";

function mountActions(props = {}) {
  return mount(SessionActions, {
    props: { agent: "chat", sessionId: "s-1", disabled: false, ...props },
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  apiMock.listShareLinks.mockResolvedValue([]);
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText: vi.fn().mockResolvedValue(undefined) },
    configurable: true,
  });
});

describe("SessionActions export", () => {
  it("downloads markdown and json exports from the header menu", async () => {
    const blob = new Blob(["# title"], { type: "text/markdown" });
    apiMock.exportSession.mockResolvedValue({ blob, filename: "session.md" });
    const wrapper = mountActions({ disabled: true });
    expect(wrapper.find('[aria-label="导出会话"]').attributes("disabled")).toBeDefined();

    await wrapper.setProps({ disabled: false });
    await wrapper.find('[aria-label="导出会话"]').trigger("click");
    expect(wrapper.find('[role="menu"]').exists()).toBe(true);
    await wrapper
      .findAll('[role="menuitem"]')
      .find((item) => item.text().includes("Markdown"))
      .trigger("click");
    await flushPromises();

    expect(apiMock.exportSession).toHaveBeenCalledWith("chat", "s-1", "md");
    expect(triggerDownloadMock).toHaveBeenCalledWith(blob, "session.md");
    expect(wrapper.find('[role="menu"]').exists()).toBe(false);

    apiMock.exportSession.mockResolvedValue({
      blob: new Blob(["{}"], { type: "application/json" }),
      filename: "",
    });
    await wrapper.find('[aria-label="导出会话"]').trigger("click");
    await wrapper
      .findAll('[role="menuitem"]')
      .find((item) => item.text().includes("JSON"))
      .trigger("click");
    await flushPromises();
    expect(apiMock.exportSession).toHaveBeenLastCalledWith("chat", "s-1", "json");
    expect(triggerDownloadMock).toHaveBeenLastCalledWith(expect.any(Blob), "session.json");
  });

  it("shows export errors without downloading", async () => {
    apiMock.exportSession.mockRejectedValue(new Error("导出失败"));
    const wrapper = mountActions();
    await wrapper.find('[aria-label="导出会话"]').trigger("click");
    await wrapper
      .findAll('[role="menuitem"]')
      .find((item) => item.text().includes("Markdown"))
      .trigger("click");
    await flushPromises();

    expect(wrapper.find('[role="alert"]').text()).toContain("导出失败");
    expect(triggerDownloadMock).not.toHaveBeenCalled();
  });

  it("disables export and share when no session is open", () => {
    const wrapper = mountActions({ sessionId: "" });
    expect(wrapper.find('[aria-label="导出会话"]').attributes("disabled")).toBeDefined();
    expect(wrapper.find('[aria-label="分享会话"]').attributes("disabled")).toBeDefined();
  });
});

describe("SessionActions share dialog", () => {
  it("creates a one-time link, copies it, lists redacted entries and revokes", async () => {
    const createdAt = "2026-12-22T00:00:00+00:00";
    const revokedAt = "2026-12-22T01:00:00+00:00";
    apiMock.createShareLink.mockResolvedValue({
      id: 7,
      session_id: "s-1",
      created_by: 3,
      token: "plain-token-once",
      url: "/shared/plain-token-once",
      created_at: createdAt,
      expires_at: null,
      revoked_at: null,
      active: true,
    });
    apiMock.revokeShareLink.mockResolvedValue({
      id: 7,
      session_id: "s-1",
      created_by: 3,
      created_at: createdAt,
      expires_at: null,
      revoked_at: revokedAt,
      active: false,
    });
    const wrapper = mountActions();

    await wrapper.find('[aria-label="分享会话"]').trigger("click");
    await flushPromises();
    expect(apiMock.listShareLinks).toHaveBeenCalledWith("chat", "s-1", {
      includeRevoked: true,
    });
    const dialog = wrapper.find('[role="dialog"]');
    expect(dialog.exists()).toBe(true);
    expect(dialog.text()).toContain("只读");

    await wrapper.find(".share-expiry select").setValue("24");
    await wrapper.find(".share-create").trigger("submit");
    await flushPromises();
    expect(apiMock.createShareLink).toHaveBeenCalledWith("chat", "s-1", 24);
    const urlInput = wrapper.find(".share-url");
    expect(urlInput.element.value).toContain("/shared/plain-token-once");
    expect(wrapper.text()).toContain("新链接（只显示一次）");

    await wrapper
      .findAll(".share-created button")
      .find((button) => button.text().includes("复制"))
      .trigger("click");
    await flushPromises();
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
      urlInput.element.value
    );
    expect(wrapper.text()).toContain("已复制");

    const item = wrapper.find(".share-item");
    expect(item.text()).toContain("有效");
    expect(item.text()).not.toContain("plain-token-once");

    await wrapper.find(".share-revoke").trigger("click");
    await flushPromises();
    expect(apiMock.revokeShareLink).toHaveBeenCalledWith("chat", "s-1", 7);
    expect(wrapper.find(".share-item").text()).toContain("已撤销");
    expect(wrapper.find(".share-created").exists()).toBe(false);
  });

  it("closes the dialog when the close button is clicked", async () => {
    const wrapper = mountActions();
    await wrapper.find('[aria-label="分享会话"]').trigger("click");
    await flushPromises();
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true);
    await wrapper.find(".share-close").trigger("click");
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false);
  });
});
