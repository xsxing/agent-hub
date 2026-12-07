import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import WebSearchProviderSelect from "./WebSearchProviderSelect.vue";

describe("WebSearchProviderSelect", () => {
  it("renders auto plus available providers", () => {
    const wrapper = mount(WebSearchProviderSelect, {
      props: {
        modelValue: "",
        providers: ["deepseek", "tavily"],
        defaultProvider: "deepseek",
      },
    });
    const options = wrapper.findAll("option");
    expect(options.map((option) => option.text())).toEqual([
      "自动（DeepSeek）",
      "DeepSeek",
      "Tavily",
    ]);
  });

  it("emits the selected provider", async () => {
    const wrapper = mount(WebSearchProviderSelect, {
      props: { modelValue: "", providers: ["deepseek", "tavily"] },
    });
    await wrapper.find("select").setValue("tavily");
    expect(wrapper.emitted("update:modelValue")[0]).toEqual(["tavily"]);
  });

  it("does not emit when disabled and shows saving state", async () => {
    const wrapper = mount(WebSearchProviderSelect, {
      props: {
        modelValue: "",
        providers: ["deepseek", "tavily"],
        disabled: true,
        saving: true,
      },
    });
    await wrapper.find("select").setValue("tavily");
    expect(wrapper.emitted("update:modelValue")).toBeUndefined();
    expect(wrapper.text()).toContain("保存中");
  });
});
