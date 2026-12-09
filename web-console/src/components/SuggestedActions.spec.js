import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import SuggestedActions from "./SuggestedActions.vue";

describe("SuggestedActions", () => {
  it("renders every action's label inside a labelled button group", () => {
    const wrapper = mount(SuggestedActions, {
      props: {
        actions: [
          { action: "a1", label: "继续讲讲", message: "继续讲讲这个话题" },
          { action: "a2", label: "举个例子", message: "请举个例子" },
        ],
      },
    });

    const group = wrapper.get('[role="group"]');
    expect(group.classes()).toContain("suggested-actions");
    expect(group.attributes("aria-label")).toBe("建议操作");

    const buttons = wrapper.findAll("button.suggested");
    expect(buttons).toHaveLength(2);
    expect(buttons[0].text()).toBe("继续讲讲");
    expect(buttons[1].text()).toBe("举个例子");
    buttons.forEach((button) => {
      expect(button.attributes("type")).toBe("button");
    });
  });

  it("renders nothing for an empty array", () => {
    const wrapper = mount(SuggestedActions, { props: { actions: [] } });

    expect(wrapper.find(".suggested-actions").exists()).toBe(false);
    expect(wrapper.findAll("button")).toHaveLength(0);
  });

  it("renders nothing and does not throw for non-array or malformed actions", () => {
    const invalid = [
      null,
      undefined,
      "not-an-array",
      42,
      {},
      [null, "x", 7],
      [{ label: "" }],
      [{ action: "a", message: "没有 label" }],
      [{ action: "a", label: "没有 message" }],
      [{ label: "   ", message: "空白 label" }],
      [{ label: "只有 label" }],
    ];

    for (const actions of invalid) {
      const wrapper = mount(SuggestedActions, { props: { actions } });
      expect(wrapper.find(".suggested-actions").exists()).toBe(false);
      expect(wrapper.findAll("button")).toHaveLength(0);
    }
  });

  it("skips malformed items but keeps valid ones", () => {
    const wrapper = mount(SuggestedActions, {
      props: {
        actions: [
          null,
          { label: "" },
          { action: "a1", label: "有效按钮", message: "有效消息" },
          { action: "a2", label: "只有 label" },
          { action: "a3", message: "只有 message" },
        ],
      },
    });

    const buttons = wrapper.findAll("button.suggested");
    expect(buttons).toHaveLength(1);
    expect(buttons[0].text()).toBe("有效按钮");
  });

  it("emits select with the clicked action", async () => {
    const actions = [
      { action: "a1", label: "继续讲讲", message: "继续讲讲这个话题" },
      { action: "a2", label: "举个例子", message: "请举个例子" },
    ];
    const wrapper = mount(SuggestedActions, { props: { actions } });

    await wrapper.findAll("button.suggested")[1].trigger("click");

    expect(wrapper.emitted("select")).toHaveLength(1);
    expect(wrapper.emitted("select")[0][0]).toEqual(actions[1]);
  });

  it("disables every button when disabled", () => {
    const wrapper = mount(SuggestedActions, {
      props: {
        actions: [
          { action: "a1", label: "继续讲讲", message: "继续讲讲这个话题" },
          { action: "a2", label: "举个例子", message: "请举个例子" },
        ],
        disabled: true,
      },
    });

    wrapper.findAll("button.suggested").forEach((button) => {
      expect(button.attributes("disabled")).toBeDefined();
    });
  });

  it("keeps buttons enabled by default", () => {
    const wrapper = mount(SuggestedActions, {
      props: {
        actions: [{ action: "a1", label: "继续讲讲", message: "继续讲讲这个话题" }],
      },
    });

    expect(wrapper.get("button.suggested").attributes("disabled")).toBeUndefined();
  });
});
