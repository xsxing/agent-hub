import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import UserMessageText from "./UserMessageText.vue";

describe("UserMessageText", () => {
  it("renders plain text without chips", () => {
    const wrapper = mount(UserMessageText, { props: { text: "普通消息" } });
    expect(wrapper.text()).toBe("普通消息");
    expect(wrapper.find(".file-chip").exists()).toBe(false);
  });

  it("renders @path as a file chip and keeps surrounding text", () => {
    const wrapper = mount(UserMessageText, {
      props: { text: "请阅读 @docs/spec.md 后回答" },
    });

    const chip = wrapper.find(".file-chip");
    expect(chip.exists()).toBe(true);
    expect(chip.text()).toBe("@docs/spec.md");
    expect(chip.attributes("title")).toBe("docs/spec.md");
    expect(wrapper.text()).toContain("请阅读");
    expect(wrapper.text()).toContain("后回答");
  });

  it("renders quoted paths without the quote syntax", () => {
    const wrapper = mount(UserMessageText, {
      props: { text: '参考 @"my notes/a b.md" 完成' },
    });

    const chip = wrapper.find(".file-chip");
    expect(chip.text()).toBe("@my notes/a b.md");
    expect(chip.attributes("title")).toBe("my notes/a b.md");
  });

  it("renders a leading /skill-name as a skill chip", () => {
    const wrapper = mount(UserMessageText, {
      props: {
        text: "/backend-interviewer 根据 @notes/a.md 出题",
        skillNames: ["backend-interviewer"],
      },
    });

    const chip = wrapper.find(".skill-chip");
    expect(chip.exists()).toBe(true);
    expect(chip.text()).toContain("/backend-interviewer");
    expect(wrapper.find(".file-chip").text()).toBe("@notes/a.md");
    expect(wrapper.text()).toContain("根据");
    expect(wrapper.text()).toContain("出题");
  });

  it("keeps an unknown slash command as plain text", () => {
    const wrapper = mount(UserMessageText, {
      props: { text: "/etc/passwd 是什么", skillNames: ["backend-interviewer"] },
    });
    expect(wrapper.find(".skill-chip").exists()).toBe(false);
    expect(wrapper.text()).toContain("/etc/passwd 是什么");
  });

  it("does not turn emails into chips", () => {
    const wrapper = mount(UserMessageText, {
      props: { text: "联系 a@b.com" },
    });
    expect(wrapper.find(".file-chip").exists()).toBe(false);
    expect(wrapper.text()).toContain("a@b.com");
  });

  it("preserves newlines via pre-wrap", () => {
    const wrapper = mount(UserMessageText, {
      props: { text: "第一行\n第二行" },
    });
    expect(wrapper.find(".user-message-text").exists()).toBe(true);
    expect(wrapper.text()).toContain("第一行\n第二行");
  });
});
