import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";

const routerMock = vi.hoisted(() => ({
  replace: vi.fn(),
  push: vi.fn(),
}));

vi.mock("vue-router", () => ({
  useRouter: () => ({ replace: routerMock.replace, push: routerMock.push }),
}));

vi.mock("../api/feedback", () => ({
  exportFeedbackJsonl: vi.fn(),
}));

vi.mock("../download", () => ({
  triggerDownload: vi.fn(),
}));

import { exportFeedbackJsonl } from "../api/feedback";
import { triggerDownload } from "../download";
import { useAuthStore } from "../stores/auth";
import FeedbackRegressionView from "./FeedbackRegressionView.vue";

const CASE = {
  id: "feedback-7",
  kind: "agent",
  agent: "chat",
  input: {
    messages: [
      { role: "user", content: "订单 ORD-042 已作废，改发 ORD-057。只输出有效订单号。" },
    ],
  },
  expected: null,
  metadata: {
    source: "feedback",
    rating: "down",
    comment: "答错了",
    bad_answer: "ORD-042",
  },
};

function setupAdmin() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const auth = useAuthStore();
  auth.user = { id: 1, username: "admin", role: "admin" };
  return pinia;
}

beforeEach(() => {
  vi.clearAllMocks();
  exportFeedbackJsonl.mockResolvedValue(`${JSON.stringify(CASE)}\n`);
});

describe("FeedbackRegressionView", () => {
  it("blocks export for a rule that is too wide and allows it once exact", async () => {
    const pinia = setupAdmin();
    const wrapper = mount(FeedbackRegressionView, { global: { plugins: [pinia] } });
    await flushPromises();

    expect(wrapper.text()).toContain("ORD-042");
    const refInput = wrapper.find("#reference-answer");
    await refInput.setValue("ORD-057");
    await wrapper.find("#rule-value").setValue("^ORD-\\d+$");
    await wrapper.find("#rule-select").setValue("regex");
    expect(wrapper.find(".btn-primary").attributes("disabled")).toBeDefined();
    expect(wrapper.text()).toContain("规则太宽");

    await wrapper.find("#rule-select").setValue("equals");
    await wrapper.find("#rule-value").setValue("");
    await refInput.setValue("ORD-057");
    expect(wrapper.find(".btn-primary").attributes("disabled")).toBeUndefined();
    expect(wrapper.text()).toContain("可以加入回归集");

    await wrapper.find(".btn-primary").trigger("click");
    expect(triggerDownload).toHaveBeenCalledTimes(1);
    const [, filename] = triggerDownload.mock.calls[0];
    expect(filename).toBe("feedback-7.jsonl");
    const blob = triggerDownload.mock.calls[0][0];
    const text = await blob.text();
    expect(JSON.parse(text.trim()).expected).toEqual({ equals: "ORD-057" });
  });

  it("allows trimming context messages before export", async () => {
    exportFeedbackJsonl.mockResolvedValue(
      `${JSON.stringify({
        ...CASE,
        input: {
          messages: [
            { role: "user", content: "无关旧问题" },
            { role: "user", content: "订单 ORD-042 已作废，改发 ORD-057。" },
          ],
        },
      })}\n`
    );
    const pinia = setupAdmin();
    const wrapper = mount(FeedbackRegressionView, { global: { plugins: [pinia] } });
    await flushPromises();

    const checkboxes = wrapper.findAll(".context-item input");
    await checkboxes[0].setValue(false);
    await wrapper.find("#reference-answer").setValue("ORD-057");
    await wrapper.find(".btn-primary").trigger("click");
    const blob = triggerDownload.mock.calls[0][0];
    const exported = JSON.parse((await blob.text()).trim());
    expect(exported.input.messages).toHaveLength(1);
    expect(exported.input.messages[0].content).toContain("ORD-042");
  });

  it("shows an error when loading feedback fails", async () => {
    exportFeedbackJsonl.mockRejectedValue(new Error("服务不可用"));
    const pinia = setupAdmin();
    const wrapper = mount(FeedbackRegressionView, { global: { plugins: [pinia] } });
    await flushPromises();
    expect(wrapper.find(".error-bar").exists()).toBe(true);
  });
});
