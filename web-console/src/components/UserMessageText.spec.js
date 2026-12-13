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

  it("renders a session reference chip with the snapshot title", () => {
    const wrapper = mount(UserMessageText, {
      props: {
        text: "请参考 @session:s1 回答",
        sessionRefs: [{ session_id: "s1", title: "目标公司调研" }],
      },
    });

    const chip = wrapper.find(".session-chip");
    expect(chip.exists()).toBe(true);
    expect(chip.text()).toContain("会话：目标公司调研");
    const text = wrapper.text();
    expect(text.indexOf("请参考")).toBeLessThan(text.indexOf("会话：目标公司调研"));
    expect(text.indexOf("会话：目标公司调研")).toBeLessThan(text.indexOf("回答"));
  });

  it("renders multiple session chips", () => {
    const wrapper = mount(UserMessageText, {
      props: {
        text: "@session:s1 和 @session:s2",
        sessionRefs: [
          { session_id: "s1", title: "目标公司调研" },
          { session_id: "s2", title: "面试笔记" },
        ],
      },
    });

    expect(wrapper.findAll(".session-chip")).toHaveLength(2);
    expect(wrapper.text()).toContain("会话：目标公司调研");
    expect(wrapper.text()).toContain("会话：面试笔记");
  });

  it("keeps a session marker as text when there is no snapshot", () => {
    const wrapper = mount(UserMessageText, {
      props: { text: "请参考 @session:s1 回答", sessionRefs: [] },
    });

    expect(wrapper.find(".session-chip").exists()).toBe(false);
    expect(wrapper.text()).toContain("@session:s1");
  });

  it("renders skill, session and file chips together in order", () => {
    const wrapper = mount(UserMessageText, {
      props: {
        text: "/backend-interviewer 参考 @session:s1 和 @notes/a.md 出题",
        skillNames: ["backend-interviewer"],
        sessionRefs: [{ session_id: "s1", title: "目标公司调研" }],
      },
    });

    expect(wrapper.find(".skill-chip").text()).toContain("/backend-interviewer");
    expect(wrapper.find(".session-chip").text()).toContain("会话：目标公司调研");
    expect(wrapper.find(".file-chip").text()).toBe("@notes/a.md");
    const text = wrapper.text();
    expect(text.indexOf("/backend-interviewer")).toBeLessThan(
      text.indexOf("会话：目标公司调研")
    );
    expect(text.indexOf("会话：目标公司调研")).toBeLessThan(
      text.indexOf("@notes/a.md")
    );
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

  it("renders a pasted attachment as a document card, not a file chip", () => {
    const wrapper = mount(UserMessageText, {
      props: {
        text: '请参考 @"pasted/s-1/浏览器粘贴测试.md" 总结',
      },
    });

    const card = wrapper.find(".attachment-card");
    expect(card.exists()).toBe(true);
    expect(card.text()).toContain("浏览器粘贴测试");
    expect(card.text()).toContain("文档");
    expect(card.attributes("title")).toBe("浏览器粘贴测试");
    expect(wrapper.find(".file-chip").exists()).toBe(false);
    expect(wrapper.text()).toContain("请参考");
    expect(wrapper.text()).toContain("总结");
  });

  it("emits open-file with the path and display name when clicked", async () => {
    const wrapper = mount(UserMessageText, {
      props: {
        text: '参考 @"pasted/s-1/粘贴的文本 (2).txt"',
      },
    });

    await wrapper.find(".attachment-card").trigger("click");

    expect(wrapper.emitted("open-file")).toEqual([
      [
        {
          path: "pasted/s-1/粘贴的文本 (2).txt",
          title: "粘贴的文本 (2)",
        },
      ],
    ]);
  });

  it("renders multiple attachments as independent cards", () => {
    const wrapper = mount(UserMessageText, {
      props: {
        text:
          '对比 @"pasted/s-1/粘贴的 Markdown (1).md" 和 @"pasted/s-1/粘贴的文本 (2).txt"',
      },
    });

    const cards = wrapper.findAll(".attachment-card");
    expect(cards).toHaveLength(2);
    expect(cards[0].text()).toContain("粘贴的 Markdown (1)");
    expect(cards[1].text()).toContain("粘贴的文本 (2)");
  });

  it("keeps ordinary @paths as file chips next to attachment cards", () => {
    const wrapper = mount(UserMessageText, {
      props: {
        text:
          '参考 @docs/spec.md 和 @"pasted/s-1/粘贴的 Markdown (1).md"',
      },
    });

    expect(wrapper.find(".file-chip").text()).toBe("@docs/spec.md");
    expect(wrapper.find(".attachment-card").exists()).toBe(true);
  });
});
