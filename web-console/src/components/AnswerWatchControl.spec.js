import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";

vi.mock("../api/answerWatches", () => ({
  putAnswerWatch: vi.fn(),
  deleteAnswerWatch: vi.fn(),
}));

import { deleteAnswerWatch, putAnswerWatch } from "../api/answerWatches";
import AnswerWatchControl from "./AnswerWatchControl.vue";

const KBS = [
  { id: "kb-1", name: "接口文档" },
  { id: "kb-2", name: "其他库" },
];

function mountControl(props = {}) {
  return mount(AnswerWatchControl, {
    props: {
      agent: "chat",
      sessionId: "s-1",
      messageId: 42,
      watchData: null,
      knowledgeBases: KBS,
      question: "那 V2 呢？",
      ...props,
    },
  });
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("AnswerWatchControl", () => {
  it("creates a watch after editing full question and selecting bound kb", async () => {
    putAnswerWatch.mockResolvedValue({
      id: 1,
      message_id: 42,
      kb_id: "kb-1",
      kb_name: "接口文档",
      question: "V2 接口一次最多上传几个附件？",
      status: "pending",
    });
    const wrapper = mountControl();
    await wrapper.find(".watch-trigger").trigger("click");
    expect(wrapper.find(".watch-question-input").element.value).toBe("那 V2 呢？");

    await wrapper.find(".watch-question-input").setValue("V2 接口一次最多上传几个附件？");
    await wrapper.find(".watch-kb-select").setValue("kb-1");
    await wrapper.find(".watch-submit").trigger("click");
    await flushPromises();

    expect(putAnswerWatch).toHaveBeenCalledWith(
      "chat",
      "s-1",
      42,
      "V2 接口一次最多上传几个附件？",
      "kb-1"
    );
    expect(wrapper.emitted("updated")[0][0].status).toBe("pending");
    expect(wrapper.text()).toContain("已关注");
  });

  it("shows hint and disables form when no bound knowledge base", async () => {
    const wrapper = mountControl({ knowledgeBases: [] });
    await wrapper.find(".watch-trigger").trigger("click");
    expect(wrapper.text()).toContain("尚未绑定知识库");
    expect(wrapper.find(".watch-submit").attributes("disabled")).toBeDefined();
  });

  it("cancels a pending watch", async () => {
    deleteAnswerWatch.mockResolvedValue({ cancelled: true });
    const wrapper = mountControl({
      watchData: {
        id: 1,
        message_id: 42,
        kb_id: "kb-1",
        kb_name: "接口文档",
        question: "问题",
        status: "pending",
      },
    });
    await wrapper.find(".watch-cancel").trigger("click");
    await flushPromises();
    expect(deleteAnswerWatch).toHaveBeenCalledWith("chat", "s-1", 42);
    expect(wrapper.emitted("updated")[0][0].status).toBe("cancelled");
  });

  it("renders evidence with source and emits reanswer", async () => {
    const wrapper = mountControl({
      watchData: {
        id: 1,
        message_id: 42,
        kb_id: "kb-1",
        kb_name: "接口文档",
        question: "V2 接口一次最多上传几个附件？",
        status: "notified",
        notified_at: "2026-12-22T10:00:00+00:00",
        evidence: {
          document_id: "doc-1",
          chunk_id: 7,
          filename: "V2 接口文档",
          heading_path: "附件限制",
          quote: "单次请求最多可上传 10 个附件。",
          content: "附件限制\n\n单次请求最多可上传 10 个附件。",
        },
      },
    });
    expect(wrapper.text()).toContain("找到了新依据");
    expect(wrapper.text()).toContain("V2 接口文档");
    expect(wrapper.text()).toContain("附件限制");
    expect(wrapper.text()).toContain("单次请求最多可上传 10 个附件。");

    await wrapper.find(".view-source").trigger("click");
    expect(wrapper.find(".watch-source-content").exists()).toBe(true);

    await wrapper.find(".watch-reanswer").trigger("click");
    const payload = wrapper.emitted("reanswer")[0][0];
    expect(payload.question).toBe("V2 接口一次最多上传几个附件？");
    expect(payload.evidence.filename).toBe("V2 接口文档");
  });
});
