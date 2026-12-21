import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";

const routeMock = vi.hoisted(() => ({ params: { token: "share-token-1" } }));
vi.mock("vue-router", () => ({ useRoute: () => routeMock }));

const apiMock = vi.hoisted(() => ({ getSharedSession: vi.fn() }));
vi.mock("../api/agent", () => apiMock);

import SharedSessionView from "./SharedSessionView.vue";

beforeEach(() => {
  vi.clearAllMocks();
  routeMock.params = { token: "share-token-1" };
  setActivePinia(createPinia());
});

afterEach(() => {
  document.body.innerHTML = "";
});

function mountView() {
  return mount(SharedSessionView, {
    attachTo: document.body,
    global: { plugins: [createPinia()] },
  });
}

describe("SharedSessionView", () => {
  it("loads and renders the read-only transcript with citation jumps", async () => {
    apiMock.getSharedSession.mockResolvedValue({
      session: {
        title: "退款政策",
        agent: "chat",
        created_at: "2026-12-22T00:00:00Z",
        updated_at: "2026-12-22T01:00:00Z",
      },
      expires_at: null,
      messages: [
        { role: "user", content: "怎么退款？", created_at: "2026-12-22T00:00:00Z" },
        {
          role: "assistant",
          content: "商品完好可退 [1]。",
          created_at: "2026-12-22T00:00:01Z",
          citations: [
            {
              index: 1,
              filename: "refund.md",
              heading_path: "退款政策",
              seq: 1,
              content: "商品完好且七天内可退",
              score: 0.9,
            },
          ],
        },
      ],
    });
    const wrapper = mountView();
    await flushPromises();
    await flushPromises();

    expect(apiMock.getSharedSession).toHaveBeenCalledWith("share-token-1");
    expect(wrapper.find("h1").text()).toBe("退款政策");
    expect(wrapper.find(".shared-user-bubble").text()).toContain("怎么退款");
    expect(wrapper.text()).toContain("只读分享");
    expect(wrapper.text()).toContain("商品完好可退");
    const link = wrapper.find("a.citation-link");
    expect(link.exists()).toBe(true);
    expect(link.attributes("href")).toBe("#citation-shared-1-1");
    const source = wrapper.find("#citation-shared-1-1");
    expect(source.exists()).toBe(true);
    expect(source.attributes("tabindex")).toBe("-1");
    expect(source.text()).toContain("《refund.md》");

    await link.trigger("click");
    expect(source.classes()).toContain("citation-highlight");
  });

  it("shows a friendly error for an invalid or expired link", async () => {
    const error = new Error("分享链接不存在或已失效");
    error.status = 404;
    apiMock.getSharedSession.mockRejectedValue(error);
    const wrapper = mountView();
    await flushPromises();

    expect(wrapper.find('[role="alert"]').text()).toContain("无法查看该分享");
    expect(wrapper.find('[role="alert"]').text()).toContain("不存在或已失效");
  });
});
