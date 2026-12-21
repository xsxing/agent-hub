import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import CitationSources from "./CitationSources.vue";

describe("CitationSources", () => {
  it("renders numbered sources with stable anchors and focusable items", () => {
    const wrapper = mount(CitationSources, {
      props: {
        citationKey: "msg-9",
        citations: [
          {
            index: 1,
            filename: "refund.md",
            heading_path: "退款政策",
            seq: 2,
            content: "商品完好可退",
            score: 0.8123,
          },
          {
            index: 2,
            filename: "faq.md",
            heading_path: "",
            content: "七天无理由",
            score: null,
          },
        ],
      },
    });

    expect(wrapper.find('[aria-label="回答来源"]').exists()).toBe(true);
    const items = wrapper.findAll(".citation-source");
    expect(items).toHaveLength(2);
    expect(items[0].attributes("id")).toBe("citation-msg-9-1");
    expect(items[0].attributes("tabindex")).toBe("-1");
    expect(items[0].attributes("data-citation-index")).toBe("1");
    expect(items[0].text()).toContain("《refund.md》");
    expect(items[0].text()).toContain("§退款政策");
    expect(items[0].text()).toContain("片段 2");
    expect(items[0].text()).toContain("相关度 0.81");
    expect(items[0].text()).toContain("商品完好可退");
    expect(items[1].attributes("id")).toBe("citation-msg-9-2");
    expect(items[1].text()).not.toContain("相关度");
  });

  it("renders nothing when there are no citations", () => {
    const wrapper = mount(CitationSources, { props: { citations: [] } });
    expect(wrapper.find(".citation-sources").exists()).toBe(false);
  });
});
