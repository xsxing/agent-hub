import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import WebSearchToggle from "./WebSearchToggle.vue";

describe("WebSearchToggle", () => {
  it("emits update:modelValue when toggled", async () => {
    const wrapper = mount(WebSearchToggle, { props: { modelValue: false } });
    await wrapper.find("input").setValue(true);
    expect(wrapper.emitted("update:modelValue")[0]).toEqual([true]);
  });

  it("does not emit when disabled", async () => {
    const wrapper = mount(WebSearchToggle, {
      props: { modelValue: false, disabled: true },
    });
    const input = wrapper.find("input");
    input.element.checked = true;
    await input.trigger("change");
    expect(wrapper.emitted("update:modelValue")).toBeUndefined();
  });

  it("shows active, saving and hint states", () => {
    const wrapper = mount(WebSearchToggle, {
      props: {
        modelValue: true,
        saving: true,
        hint: "保存联网搜索失败",
      },
    });
    expect(wrapper.classes()).toContain("active");
    expect(wrapper.text()).toContain("保存中");
    expect(wrapper.attributes("title")).toBe("保存联网搜索失败");
  });

  it("uses the default title when no hint is provided", () => {
    const wrapper = mount(WebSearchToggle, { props: { modelValue: false } });
    expect(wrapper.attributes("title")).toBe("联网搜索");
  });
});
