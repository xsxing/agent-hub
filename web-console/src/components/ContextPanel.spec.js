import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import ContextPanel from "./ContextPanel.vue";

function context(overrides = {}) {
  return {
    contextWindow: 131072,
    thresholdTokens: 99942,
    usedTokens: 173,
    ratio: 0.0017,
    ...overrides,
  };
}

describe("ContextPanel", () => {
  it("shows <1% instead of 0% for small non-zero usage", () => {
    const wrapper = mount(ContextPanel, { props: { context: context() } });

    expect(wrapper.get(".ctx-percent").text()).toContain("<1%");
    expect(wrapper.get(".ctx-percent").text()).not.toContain("0%");
  });

  it("shows 0% when the context is empty", () => {
    const wrapper = mount(ContextPanel, {
      props: { context: context({ usedTokens: 0, ratio: 0 }) },
    });

    expect(wrapper.get(".ctx-percent").text()).toContain("0%");
  });

  it("computes the percentage against the context window, not the compression threshold", () => {
    const wrapper = mount(ContextPanel, {
      props: {
        context: context({
          usedTokens: 50000,
          thresholdTokens: 99942,
          // 后端 ratio 是按阈值算的；文本展示的是 used / contextWindow。
          ratio: 0.5,
        }),
      },
    });

    expect(wrapper.get(".ctx-percent").text()).toContain("38%");
    expect(wrapper.get(".ctx-percent").text()).not.toContain("50%");
    expect(wrapper.text()).toContain("50,000 / 131,072 tokens");
  });
});
