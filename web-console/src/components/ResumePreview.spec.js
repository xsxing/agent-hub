import { beforeEach, describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";

vi.mock("../api/assets", () => ({ signAssetRefs: vi.fn() }));
vi.mock("../stores/auth", () => ({
  useAuthStore: () => ({ user: { id: 7 } }),
}));

import MarkdownView from "./MarkdownView.vue";
import ResumePreview from "./ResumePreview.vue";

beforeEach(() => {
  vi.clearAllMocks();
});

describe("ResumePreview", () => {
  it("renders one MarkdownView per top-level section", () => {
    const wrapper = mount(ResumePreview, {
      props: { markdown: "# 张三\n\n联系方式\n\n## 经历\n\n项目 A" },
    });

    expect(wrapper.findAllComponents(MarkdownView)).toHaveLength(2);
    expect(wrapper.get(".btn-copy").text()).toBe("复制");
  });

  it("renders insertion anchors before each section and at the end", async () => {
    const markdown = "# 张三\n\n## 经历\n\n项目 A";
    const wrapper = mount(ResumePreview, {
      props: { markdown, insertMode: true },
    });

    const anchors = wrapper.findAll(".insert-anchor");
    expect(anchors).toHaveLength(3);

    await anchors[1].trigger("click");
    expect(wrapper.emitted("insert-image")[0]).toEqual([
      markdown.indexOf("## 经历"),
    ]);

    await anchors[2].trigger("click");
    expect(wrapper.emitted("insert-image")[1]).toEqual([markdown.length]);
  });

  it("does not render anchors outside insertion mode", () => {
    const wrapper = mount(ResumePreview, {
      props: { markdown: "# 张三" },
    });
    expect(wrapper.find(".insert-anchor").exists()).toBe(false);
  });
});
