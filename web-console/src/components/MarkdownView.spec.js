import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

vi.mock("../api/assets", () => ({ signAssetRefs: vi.fn() }));
vi.mock("../stores/auth", () => ({
  useAuthStore: () => ({ user: { id: 7 }, accessToken: "test-token" }),
}));

import { signAssetRefs } from "../api/assets";
import MarkdownView from "./MarkdownView.vue";

function future() {
  return new Date(Date.now() + 60_000).toISOString();
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("MarkdownView", () => {
  it("signs trusted refs and renders a trusted img", async () => {
    signAssetRefs.mockResolvedValue({
      items: [
        {
          ref: "workspace:/spec-a.png",
          url: "/api/assets/spec-token-a",
          expires_at: future(),
        },
      ],
    });
    const wrapper = mount(MarkdownView, {
      props: { text: "![x](workspace:/spec-a.png)", workspaceId: "w-spec" },
    });
    await flushPromises();

    expect(signAssetRefs).toHaveBeenCalledWith("w-spec", ["workspace:/spec-a.png"]);
    const img = wrapper.find("img");
    expect(img.exists()).toBe(true);
    expect(img.attributes("src")).toBe("/api/assets/spec-token-a");
    expect(img.attributes("loading")).toBe("lazy");
    expect(img.attributes("decoding")).toBe("async");
  });

  it("degrades external images to alt text without signing", async () => {
    const wrapper = mount(MarkdownView, {
      props: { text: "![ext](https://evil.example/x.png)" },
    });
    await flushPromises();

    expect(signAssetRefs).not.toHaveBeenCalled();
    expect(wrapper.find("img").exists()).toBe(false);
    expect(wrapper.text()).toContain("ext");
  });

  it("batches more than 50 refs", async () => {
    const refs = Array.from({ length: 51 }, (_, i) => `asset://batch-${i}`);
    const text = refs.map((ref, i) => `![p${i}](${ref})`).join(" ");
    signAssetRefs.mockImplementation(async (_workspaceId, chunk) => ({
      items: chunk.map((ref) => ({
        ref,
        url: `/api/assets/${ref.slice("asset://".length)}`,
        expires_at: future(),
      })),
    }));

    mount(MarkdownView, { props: { text } });
    await flushPromises();

    expect(signAssetRefs).toHaveBeenCalledTimes(2);
    expect(signAssetRefs.mock.calls[0][1]).toHaveLength(50);
    expect(signAssetRefs.mock.calls[1][1]).toHaveLength(1);
  });

  it("assetsOnly ignores workspace refs", async () => {
    signAssetRefs.mockResolvedValue({ items: [] });
    const wrapper = mount(MarkdownView, {
      props: {
        text: "![w](workspace:/spec-b.png) ![a](asset://spec-asset)",
        assetsOnly: true,
      },
    });
    await flushPromises();

    expect(signAssetRefs).toHaveBeenCalledWith(undefined, ["asset://spec-asset"]);
    expect(wrapper.find("img").exists()).toBe(false);
  });

  it("turns citation markers into anchor links and updates when citations change", async () => {
    const wrapper = mount(MarkdownView, {
      props: {
        text: "答案 [1] 与 `[1]`",
        citations: [{ index: 1, filename: "a.md", content: "A" }],
        citationKey: "msg-3",
      },
    });
    await flushPromises();
    await flushPromises();

    const link = wrapper.find("a.citation-link");
    expect(link.exists()).toBe(true);
    expect(link.attributes("href")).toBe("#citation-msg-3-1");
    expect(link.text()).toBe("[1]");
    expect(wrapper.find("code").text()).toBe("[1]");

    await wrapper.setProps({
      citations: [{ index: 2, filename: "b.md", content: "B" }],
    });
    await flushPromises();
    await flushPromises();
    expect(wrapper.find("a.citation-link").exists()).toBe(false);
    expect(wrapper.text()).toContain("[1]");
  });
});
