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

  it("renders a middle /skill-name as a skill chip in place", () => {
    const wrapper = mount(UserMessageText, {
      props: {
        text: "请用 /backend-interviewer 出题",
        skillNames: ["backend-interviewer"],
      },
    });

    const chip = wrapper.find(".skill-chip");
    expect(chip.exists()).toBe(true);
    expect(chip.text()).toContain("/backend-interviewer");
    const text = wrapper.text();
    expect(text.indexOf("请用")).toBeLessThan(text.indexOf("/backend-interviewer"));
    expect(text.indexOf("/backend-interviewer")).toBeLessThan(text.indexOf("出题"));
  });

  it("renders an end /skill-name as a skill chip", () => {
    const wrapper = mount(UserMessageText, {
      props: {
        text: "请解释一下 /backend-interviewer",
        skillNames: ["backend-interviewer"],
      },
    });

    expect(wrapper.find(".skill-chip").text()).toContain("/backend-interviewer");
    expect(wrapper.text().indexOf("请解释一下")).toBeLessThan(
      wrapper.text().indexOf("/backend-interviewer")
    );
  });

  it("renders multiple skill chips in any position", () => {
    const wrapper = mount(UserMessageText, {
      props: {
        text: "/refund-policy 请用 /backend-interviewer 出题",
        skillNames: ["refund-policy", "backend-interviewer"],
      },
    });

    const chips = wrapper.findAll(".skill-chip");
    expect(chips).toHaveLength(2);
    expect(chips[0].text()).toContain("/refund-policy");
    expect(chips[1].text()).toContain("/backend-interviewer");
  });

  it("keeps an unknown slash command in the middle as plain text", () => {
    const wrapper = mount(UserMessageText, {
      props: {
        text: "请用 /not-a-skill 解释",
        skillNames: ["backend-interviewer"],
      },
    });
    expect(wrapper.find(".skill-chip").exists()).toBe(false);
    expect(wrapper.text()).toContain("/not-a-skill");
  });

  it("renders skill and file chips together in order", () => {
    const wrapper = mount(UserMessageText, {
      props: {
        text: "请用 /backend-interviewer 参考 @notes/a.md 出题",
        skillNames: ["backend-interviewer"],
      },
    });

    expect(wrapper.find(".skill-chip").text()).toContain("/backend-interviewer");
    expect(wrapper.find(".file-chip").text()).toBe("@notes/a.md");
    const text = wrapper.text();
    expect(text.indexOf("/backend-interviewer")).toBeLessThan(
      text.indexOf("@notes/a.md")
    );
    expect(text.indexOf("@notes/a.md")).toBeLessThan(text.indexOf("出题"));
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
