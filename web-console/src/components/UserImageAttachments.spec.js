import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

vi.mock("../api/assets", () => ({
  signAssetRefs: vi.fn(),
}));

import { signAssetRefs } from "../api/assets";
import UserImageAttachments from "./UserImageAttachments.vue";

beforeEach(() => {
  vi.clearAllMocks();
  signAssetRefs.mockResolvedValue({
    items: [{ ref: "asset://a1", url: "/api/assets/signed-token" }],
  });
});

describe("UserImageAttachments", () => {
  it("signs asset ids and renders trusted signed urls", async () => {
    const wrapper = mount(UserImageAttachments, {
      props: {
        attachments: [{ asset_id: "a1", mime: "image/png", size: 10, detail: "auto" }],
      },
    });
    await flushPromises();

    expect(signAssetRefs).toHaveBeenCalledWith(undefined, ["asset://a1"]);
    const img = wrapper.find("img");
    expect(img.exists()).toBe(true);
    expect(img.attributes("src")).toBe("/api/assets/signed-token");
    expect(img.attributes("referrerpolicy")).toBe("no-referrer");
  });

  it("uses local blob preview without signing", async () => {
    const wrapper = mount(UserImageAttachments, {
      props: {
        attachments: [
          { asset_id: "a2", previewUrl: "blob:http://localhost/preview", name: "p.png" },
        ],
      },
    });
    await flushPromises();
    expect(signAssetRefs).not.toHaveBeenCalled();
    expect(wrapper.find("img").attributes("src")).toBe(
      "blob:http://localhost/preview"
    );
  });

  it("drops untrusted urls and shows unavailable placeholder", async () => {
    signAssetRefs.mockResolvedValue({
      items: [{ ref: "asset://a1", url: "http://evil.example/image.png" }],
    });
    const wrapper = mount(UserImageAttachments, {
      props: { attachments: [{ asset_id: "a1" }] },
    });
    await flushPromises();
    expect(wrapper.find("img").exists()).toBe(false);
    expect(wrapper.text()).toContain("图片不可用");
  });

  it("renders nothing without valid attachments", () => {
    const wrapper = mount(UserImageAttachments, {
      props: { attachments: [{ url: "http://evil" }] },
    });
    expect(wrapper.find(".user-images").exists()).toBe(false);
    expect(signAssetRefs).not.toHaveBeenCalled();
  });
});
