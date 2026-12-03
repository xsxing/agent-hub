import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

vi.mock("../api/assets", () => ({ signAssetRefs: vi.fn() }));
vi.mock("../stores/auth", () => ({
  useAuthStore: () => ({ user: { id: 7 } }),
}));

import { signAssetRefs } from "../api/assets";
import MarkdownView from "./MarkdownView.vue";
import ResumePreview from "./ResumePreview.vue";

beforeEach(() => {
  vi.clearAllMocks();
});

describe("ResumePreview", () => {
  it("renders the photo from a signed asset URL and uses assetsOnly Markdown", async () => {
    signAssetRefs.mockResolvedValue({
      items: [
        {
          ref: "asset://photo-1",
          url: "/api/assets/photo-token",
          expires_at: new Date(Date.now() + 60_000).toISOString(),
        },
      ],
    });

    const wrapper = mount(ResumePreview, {
      props: { markdown: "# 简历", photoAssetId: "photo-1" },
    });
    await flushPromises();

    expect(signAssetRefs).toHaveBeenCalledWith(undefined, ["asset://photo-1"]);
    const photo = wrapper.find("img.preview-photo-img");
    expect(photo.exists()).toBe(true);
    expect(photo.attributes("src")).toBe("/api/assets/photo-token");

    const markdown = wrapper.findComponent(MarkdownView);
    expect(markdown.props("assetsOnly")).toBe(true);
  });

  it("shows no photo image when photoAssetId is empty", () => {
    const wrapper = mount(ResumePreview, { props: { markdown: "# 简历" } });
    expect(wrapper.find("img.preview-photo-img").exists()).toBe(false);
    expect(signAssetRefs).not.toHaveBeenCalled();
  });
});
