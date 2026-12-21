import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

vi.mock("../api/feedback", () => ({
  setMessageFeedback: vi.fn(),
  deleteMessageFeedback: vi.fn(),
}));

import { deleteMessageFeedback, setMessageFeedback } from "../api/feedback";
import MessageFeedback from "./MessageFeedback.vue";

function mountFeedback(props = {}) {
  return mount(MessageFeedback, {
    props: {
      agent: "chat",
      sessionId: "s-1",
      messageId: 42,
      feedback: null,
      ...props,
    },
  });
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("MessageFeedback", () => {
  it("initializes active state and comment from existing feedback", () => {
    const wrapper = mountFeedback({
      feedback: { rating: "down", comment: "答案不准确" },
    });

    expect(wrapper.find(".feedback-down").classes()).toContain("active");
    expect(wrapper.find(".feedback-down").attributes("aria-pressed")).toBe(
      "true"
    );
    expect(wrapper.find(".feedback-up").classes()).not.toContain("active");
    expect(wrapper.find(".feedback-input").element.value).toBe("答案不准确");
  });

  it("submits up vote and emits updated feedback", async () => {
    setMessageFeedback.mockResolvedValue({
      message_id: 42,
      rating: "up",
      comment: null,
    });
    const wrapper = mountFeedback();

    await wrapper.find(".feedback-up").trigger("click");
    await flushPromises();

    expect(setMessageFeedback).toHaveBeenCalledWith(
      "chat",
      "s-1",
      42,
      "up",
      null
    );
    expect(wrapper.emitted("updated")).toEqual([
      [{ rating: "up", comment: null }],
    ]);
    expect(wrapper.find(".feedback-up").classes()).toContain("active");
  });

  it("removes feedback when clicking the active thumb again", async () => {
    deleteMessageFeedback.mockResolvedValue({ deleted: true });
    const wrapper = mountFeedback({
      feedback: { rating: "up", comment: null },
    });

    await wrapper.find(".feedback-up").trigger("click");
    await flushPromises();

    expect(deleteMessageFeedback).toHaveBeenCalledWith("chat", "s-1", 42);
    expect(wrapper.emitted("updated")).toEqual([[null]]);
    expect(wrapper.find(".feedback-up").classes()).not.toContain("active");
  });

  it("opens the comment box for down votes and submits trimmed comments", async () => {
    setMessageFeedback
      .mockResolvedValueOnce({ message_id: 42, rating: "down", comment: null })
      .mockResolvedValueOnce({
        message_id: 42,
        rating: "down",
        comment: "答案错误",
      });
    const wrapper = mountFeedback();

    await wrapper.find(".feedback-down").trigger("click");
    await flushPromises();
    expect(setMessageFeedback).toHaveBeenNthCalledWith(
      1,
      "chat",
      "s-1",
      42,
      "down",
      null
    );
    expect(wrapper.find(".feedback-input").exists()).toBe(true);

    await wrapper.find(".feedback-input").setValue("  答案错误  ");
    await wrapper.find(".feedback-submit").trigger("click");
    await flushPromises();

    expect(setMessageFeedback).toHaveBeenNthCalledWith(
      2,
      "chat",
      "s-1",
      42,
      "down",
      "答案错误"
    );
    expect(wrapper.emitted("updated")).toEqual([
      [{ rating: "down", comment: null }],
      [{ rating: "down", comment: "答案错误" }],
    ]);
  });

  it("switches rating from up to down", async () => {
    setMessageFeedback.mockResolvedValue({
      message_id: 42,
      rating: "down",
      comment: null,
    });
    const wrapper = mountFeedback({
      feedback: { rating: "up", comment: null },
    });

    await wrapper.find(".feedback-down").trigger("click");
    await flushPromises();

    expect(setMessageFeedback).toHaveBeenCalledWith(
      "chat",
      "s-1",
      42,
      "down",
      null
    );
    expect(wrapper.emitted("updated")).toEqual([
      [{ rating: "down", comment: null }],
    ]);
    expect(wrapper.find(".feedback-input").exists()).toBe(true);
  });

  it("submits null comment when the textarea is blank", async () => {
    setMessageFeedback.mockResolvedValue({
      message_id: 42,
      rating: "down",
      comment: null,
    });
    const wrapper = mountFeedback({
      feedback: { rating: "down", comment: "旧备注" },
    });

    await wrapper.find(".feedback-input").setValue("   ");
    await wrapper.find(".feedback-submit").trigger("click");
    await flushPromises();

    expect(setMessageFeedback).toHaveBeenCalledWith(
      "chat",
      "s-1",
      42,
      "down",
      null
    );
  });

  it("shows a lightweight error and keeps state on failure", async () => {
    setMessageFeedback.mockRejectedValue(new Error("服务暂时不可用"));
    const wrapper = mountFeedback();

    await wrapper.find(".feedback-up").trigger("click");
    await flushPromises();

    expect(wrapper.find(".feedback-error").text()).toBe("服务暂时不可用");
    expect(wrapper.emitted("updated")).toBeUndefined();
    expect(wrapper.find(".feedback-up").classes()).not.toContain("active");
  });
});
