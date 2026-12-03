import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import MessageBubble from "./MessageBubble.vue";

const MarkdownViewStub = {
  name: "MarkdownView",
  props: ["text", "workspaceId"],
  template: "<div class='markdown-stub' />",
};

describe("MessageBubble", () => {
  it("renders assistant content through MarkdownView with workspace id", () => {
    const wrapper = mount(MessageBubble, {
      props: { role: "assistant", content: "hello", workspaceId: "w-1" },
      global: { stubs: { MarkdownView: MarkdownViewStub } },
    });

    const markdown = wrapper.findComponent(MarkdownViewStub);
    expect(markdown.exists()).toBe(true);
    expect(markdown.props("text")).toBe("hello");
    expect(markdown.props("workspaceId")).toBe("w-1");
  });

  it("renders user content as plain text, never as Markdown", () => {
    const wrapper = mount(MessageBubble, {
      props: { role: "user", content: "**not bold**" },
      global: { stubs: { MarkdownView: MarkdownViewStub } },
    });

    expect(wrapper.findComponent(MarkdownViewStub).exists()).toBe(false);
    expect(wrapper.text()).toContain("**not bold**");
    expect(wrapper.find("strong").exists()).toBe(false);
  });
});
