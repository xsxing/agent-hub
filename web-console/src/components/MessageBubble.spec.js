import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import MessageBubble from "./MessageBubble.vue";

const MarkdownViewStub = {
  name: "MarkdownView",
  props: ["text", "workspaceId", "citations", "citationKey"],
  template: "<div class='markdown-stub' />",
};

const UserImageAttachmentsStub = {
  name: "UserImageAttachments",
  props: ["attachments"],
  template: "<div class='user-images-stub' />",
};

const MessageFeedbackStub = {
  name: "MessageFeedback",
  props: ["agent", "sessionId", "messageId", "feedback"],
  emits: ["updated"],
  template: "<div class='message-feedback-stub' />",
};

function mountBubble(props) {
  return mount(MessageBubble, {
    props,
    global: {
      stubs: {
        MarkdownView: MarkdownViewStub,
        MessageFeedback: MessageFeedbackStub,
        UserImageAttachments: UserImageAttachmentsStub,
      },
    },
  });
}

// v-show 的可见性直接体现在内联 display 上；jsdom 的 computed style 在
// 隐藏→显示切换后可能仍返回 none，因此断言内联样式。
function panelDisplay(wrapper) {
  return wrapper.find(".thinking-panel").element.style.display;
}

describe("MessageBubble", () => {
  it("renders assistant content through MarkdownView with workspace id", () => {
    const wrapper = mountBubble({
      role: "assistant",
      content: "hello",
      workspaceId: "w-1",
    });

    const markdown = wrapper.findComponent(MarkdownViewStub);
    expect(markdown.exists()).toBe(true);
    expect(markdown.props("text")).toBe("hello");
    expect(markdown.props("workspaceId")).toBe("w-1");
  });

  it("renders user content as plain text, never as Markdown", () => {
    const wrapper = mountBubble({ role: "user", content: "**not bold**" });

    expect(wrapper.findComponent(MarkdownViewStub).exists()).toBe(false);
    expect(wrapper.text()).toContain("**not bold**");
    expect(wrapper.find("strong").exists()).toBe(false);
  });

  it("does not render a thinking block when reasoning is empty", () => {
    const wrapper = mountBubble({
      role: "assistant",
      content: "answer",
      reasoning: "",
      streaming: false,
    });

    expect(wrapper.find(".thinking-block").exists()).toBe(false);
    expect(wrapper.findComponent(MarkdownViewStub).props("text")).toBe("answer");
  });

  it("renders reasoning through MarkdownView above the assistant answer", () => {
    const wrapper = mountBubble({
      role: "assistant",
      content: "最终答案",
      reasoning: "**先分析**用户意图",
      streaming: false,
      workspaceId: "w-1",
    });

    expect(wrapper.text()).toContain("思考过程");
    const markdowns = wrapper.findAllComponents(MarkdownViewStub);
    expect(markdowns).toHaveLength(2);
    expect(markdowns[0].props("text")).toBe("**先分析**用户意图");
    expect(markdowns[0].props("workspaceId")).toBe("w-1");
    expect(markdowns[1].props("text")).toBe("最终答案");
  });

  it("defaults expanded while streaming before any answer text", () => {
    const wrapper = mountBubble({
      role: "assistant",
      content: "",
      reasoning: "正在思考",
      streaming: true,
    });

    const toggle = wrapper.find(".thinking-toggle");
    expect(toggle.attributes("aria-expanded")).toBe("true");
    expect(panelDisplay(wrapper)).not.toBe("none");
  });

  it("defaults collapsed once answer text arrives", () => {
    const wrapper = mountBubble({
      role: "assistant",
      content: "正文",
      reasoning: "思考内容",
      streaming: true,
    });

    expect(wrapper.find(".thinking-toggle").attributes("aria-expanded")).toBe(
      "false"
    );
    expect(panelDisplay(wrapper)).toBe("none");
  });

  it("can be expanded and keeps the user's toggle choice", async () => {
    const wrapper = mountBubble({
      role: "assistant",
      content: "",
      reasoning: "思考内容",
      streaming: true,
    });

    // 正文出现后自动收起（用户尚未手动切换）
    await wrapper.setProps({ content: "正文" });
    expect(panelDisplay(wrapper)).toBe("none");

    // 用户手动展开
    await wrapper.find(".thinking-toggle").trigger("click");
    expect(wrapper.find(".thinking-toggle").attributes("aria-expanded")).toBe(
      "true"
    );
    expect(panelDisplay(wrapper)).not.toBe("none");

    // 流式结束不再覆盖用户选择
    await wrapper.setProps({ streaming: false });
    expect(panelDisplay(wrapper)).not.toBe("none");
  });

  it("renders turnSkills before the assistant answer", () => {
    const wrapper = mountBubble({
      role: "assistant",
      content: "answer",
      turnSkills: [
        { id: "s1", name: "refund-policy", title: "退款政策" },
        { id: "s2", name: "backend-interviewer", title: "后端面试官" },
      ],
    });

    const html = wrapper.html();
    expect(wrapper.find(".loaded-skills").exists()).toBe(true);
    expect(html.indexOf("loaded-skills")).toBeLessThan(html.indexOf("markdown-stub"));
    expect(wrapper.text()).toContain("退款政策");
    expect(wrapper.text()).toContain("/refund-policy");
    expect(wrapper.text()).toContain("/backend-interviewer");
  });

  it("does not render turnSkills for user messages", () => {
    const wrapper = mountBubble({
      role: "user",
      content: "hi",
      turnSkills: [{ id: "s1", name: "refund-policy", title: "退款政策" }],
    });

    expect(wrapper.find(".loaded-skills").exists()).toBe(false);
  });

  it("does not render an empty turnSkills strip", () => {
    const wrapper = mountBubble({
      role: "assistant",
      content: "answer",
      turnSkills: [],
    });

    expect(wrapper.find(".loaded-skills").exists()).toBe(false);
  });

  it("ignores reasoning for user messages", () => {
    const wrapper = mountBubble({
      role: "user",
      content: "hi",
      reasoning: "不应展示",
      streaming: true,
    });

    expect(wrapper.find(".thinking-block").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("思考过程");
  });

  it("forwards attachment open-file events from the user message", async () => {
    const wrapper = mountBubble({
      role: "user",
      content: '参考 @"pasted/s-1/粘贴的 Markdown (1).md"',
    });

    await wrapper.find(".attachment-card").trigger("click");

    expect(wrapper.emitted("open-file")).toEqual([
      [
        {
          path: "pasted/s-1/粘贴的 Markdown (1).md",
          title: "粘贴的 Markdown (1)",
        },
      ],
    ]);
  });

  it("renders feedback controls for persisted assistant messages and forwards updates", async () => {
    const feedback = { rating: "down", comment: "不准确" };
    const wrapper = mountBubble({
      role: "assistant",
      content: "answer",
      agent: "chat",
      sessionId: "s-1",
      messageId: 42,
      feedback,
    });

    const controls = wrapper.findComponent(MessageFeedbackStub);
    expect(controls.exists()).toBe(true);
    expect(controls.props()).toMatchObject({
      agent: "chat",
      sessionId: "s-1",
      messageId: 42,
      feedback,
    });

    controls.vm.$emit("updated", { rating: "up", comment: null });
    expect(wrapper.emitted("feedback-updated")).toEqual([
      [{ rating: "up", comment: null }],
    ]);
  });

  it("hides feedback controls for user, streaming, or id-less messages", () => {
    expect(
      mountBubble({
        role: "user",
        content: "hi",
        agent: "chat",
        sessionId: "s-1",
        messageId: 42,
      }).findComponent(MessageFeedbackStub).exists()
    ).toBe(false);
    expect(
      mountBubble({
        role: "assistant",
        content: "answer",
        agent: "chat",
        sessionId: "s-1",
        messageId: 42,
        streaming: true,
      }).findComponent(MessageFeedbackStub).exists()
    ).toBe(false);
    expect(
      mountBubble({
        role: "assistant",
        content: "answer",
        agent: "chat",
        sessionId: "s-1",
      }).findComponent(MessageFeedbackStub).exists()
    ).toBe(false);
  });

  it("renders user image attachments through UserImageAttachments", () => {
    const attachments = [{ asset_id: "a1", mime: "image/png", size: 4, detail: "auto" }];
    const wrapper = mountBubble({
      role: "user",
      content: "看图",
      imageAttachments: attachments,
    });
    const images = wrapper.findComponent(UserImageAttachmentsStub);
    expect(images.exists()).toBe(true);
    expect(images.props("attachments")).toEqual(attachments);
  });
});

describe("MessageBubble 引用来源", () => {
  it("passes citations to MarkdownView and renders the source list", () => {
    const citations = [
      {
        index: 1,
        filename: "refund.md",
        heading_path: "退款",
        content: "商品完好可退",
        score: 0.9,
      },
    ];
    const wrapper = mountBubble({
      role: "assistant",
      content: "答案 [1]",
      citations,
      citationKey: "msg-42",
      messageId: 42,
    });

    const markdown = wrapper.findComponent(MarkdownViewStub);
    expect(markdown.props("citations")).toEqual(citations);
    expect(markdown.props("citationKey")).toBe("msg-42");
    const source = wrapper.find("#citation-msg-42-1");
    expect(source.exists()).toBe(true);
    expect(source.attributes("tabindex")).toBe("-1");
    expect(source.text()).toContain("《refund.md》");
  });

  it("does not render sources for user messages or empty citations", () => {
    const citations = [{ index: 1, filename: "a.md", content: "A" }];
    expect(
      mountBubble({ role: "user", content: "[1]", citations }).find(
        ".citation-sources"
      ).exists()
    ).toBe(false);
    expect(
      mountBubble({ role: "assistant", content: "answer", citations: [] }).find(
        ".citation-sources"
      ).exists()
    ).toBe(false);
  });
});

describe("MessageBubble session reference snapshot and quote actions", () => {
  it("renders persisted reference content snapshot on user messages", () => {
    const wrapper = mountBubble({
      role: "user",
      content: "参考 @session:s-2 回答",
      sessionRefs: [
        {
          session_id: "s-2",
          title: "需求讨论",
          messages: [
            { id: 1, role: "user", content: "原始需求" },
            { id: 2, role: "assistant", content: "原始回答" },
          ],
          truncated: true,
        },
      ],
    });
    expect(wrapper.find(".session-ref-snapshot").exists()).toBe(true);
    expect(wrapper.text()).toContain("查看引用内容");
    expect(wrapper.text()).toContain("原始需求");
    expect(wrapper.text()).toContain("存在截断");
  });

  it("emits quote-message actions for persisted messages", async () => {
    const wrapper = mountBubble({
      role: "assistant",
      content: "answer",
      agent: "chat",
      sessionId: "s-1",
      messageId: 42,
    });
    await wrapper.find(".quote-new").trigger("click");
    await wrapper.find(".quote-existing").trigger("click");
    expect(wrapper.emitted("quote-message")).toEqual([
      [{ action: "new", messageId: 42, sessionId: "s-1", agent: "chat" }],
      [{ action: "existing", messageId: 42, sessionId: "s-1", agent: "chat" }],
    ]);
  });
});
