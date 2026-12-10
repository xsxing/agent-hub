import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import { createPinia } from "pinia";
import ChatControlsBar from "./ChatControlsBar.vue";
import SkillPicker from "./SkillPicker.vue";
import KnowledgePicker from "./KnowledgePicker.vue";
import WebSearchToggle from "./WebSearchToggle.vue";
import WebSearchProviderSelect from "./WebSearchProviderSelect.vue";

function mountBar(overrides = {}) {
  return mount(ChatControlsBar, {
    props: {
      kind: "agent",
      agent: "resume",
      sessionId: "session-1",
      disabled: false,
      skillsEnabled: true,
      knowledgeEnabled: true,
      webSearchEnabled: true,
      skills: [{ id: "skill-1", name: "polish", title: "润色" }],
      selectedSkillIds: ["skill-1"],
      knowledgeBases: [{ id: "kb-1", name: "知识库一" }],
      selectedKbIds: [],
      webSearch: false,
      webSearchProviders: ["deepseek", "tavily"],
      webSearchProvider: "",
      webSearchDefaultProvider: "deepseek",
      ...overrides,
    },
    global: { plugins: [createPinia()] },
  });
}

describe("ChatControlsBar", () => {
  it("renders the primary controls in a single row without a generic more menu", () => {
    const wrapper = mountBar();

    expect(wrapper.find(".controls-bar").exists()).toBe(true);
    expect(wrapper.findComponent(SkillPicker).exists()).toBe(true);
    expect(wrapper.findComponent(KnowledgePicker).exists()).toBe(true);
    expect(wrapper.findComponent(WebSearchToggle).exists()).toBe(true);
    expect(wrapper.find('[aria-label="历史 / 回退"]').exists()).toBe(true);
    expect(wrapper.text()).toContain("联网搜索");
    expect(wrapper.text()).not.toContain("更多");
  });

  it("hides capability-gated controls while keeping the bar and history visible", () => {
    const wrapper = mountBar({
      skillsEnabled: false,
      knowledgeEnabled: false,
      webSearchEnabled: false,
      webSearchProviders: [],
    });

    expect(wrapper.findComponent(SkillPicker).exists()).toBe(false);
    expect(wrapper.findComponent(KnowledgePicker).exists()).toBe(false);
    expect(wrapper.findComponent(WebSearchToggle).exists()).toBe(false);
    expect(wrapper.find('[aria-label="历史 / 回退"]').exists()).toBe(true);
  });

  it("opens the provider select from the search-source caret when multiple providers exist", async () => {
    const wrapper = mountBar();
    expect(wrapper.findComponent(WebSearchProviderSelect).exists()).toBe(false);

    const caret = wrapper.find('[aria-label="选择搜索源"]');
    expect(caret.exists()).toBe(true);
    await caret.trigger("click");

    expect(wrapper.findComponent(WebSearchProviderSelect).exists()).toBe(true);
    // 主开关仍然可见，不是被"更多"菜单收起来
    expect(wrapper.findComponent(WebSearchToggle).exists()).toBe(true);
  });

  it("does not render the search-source caret for a single provider", () => {
    const wrapper = mountBar({ webSearchProviders: ["deepseek"] });
    expect(wrapper.find('[aria-label="选择搜索源"]').exists()).toBe(false);
  });

  it("emits open-history from the compact history button", async () => {
    const wrapper = mountBar();
    await wrapper.find('[aria-label="历史 / 回退"]').trigger("click");
    expect(wrapper.emitted("open-history")).toHaveLength(1);
  });

  it("forwards skill, knowledge, web search and provider updates", async () => {
    const wrapper = mountBar();

    wrapper.findComponent(SkillPicker).vm.$emit("update:modelValue", ["skill-2"]);
    wrapper.findComponent(KnowledgePicker).vm.$emit("update:modelValue", ["kb-1"]);
    wrapper.findComponent(WebSearchToggle).vm.$emit("update:modelValue", true);

    await wrapper.find('[aria-label="选择搜索源"]').trigger("click");
    wrapper
      .findComponent(WebSearchProviderSelect)
      .vm.$emit("update:modelValue", "tavily");

    expect(wrapper.emitted("update:selectedSkillIds")[0]).toEqual([["skill-2"]]);
    expect(wrapper.emitted("update:selectedKbIds")[0]).toEqual([["kb-1"]]);
    expect(wrapper.emitted("update:webSearch")[0]).toEqual([true]);
    expect(wrapper.emitted("update:webSearchProvider")[0]).toEqual(["tavily"]);
  });
});
