import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import ActionStep from "./ActionStep.vue";

describe("ActionStep", () => {
  it("renders a lightweight tool row", () => {
    const wrapper = mount(ActionStep, {
      props: { kind: "tool", title: "list_resumes" },
    });

    expect(wrapper.get(".step-label").text()).toBe("工具 · list_resumes");
    expect(wrapper.find(".step-status").exists()).toBe(false);
    expect(wrapper.find(".step-reason").exists()).toBe(false);
  });

  it("renders approval status and reason", () => {
    const wrapper = mount(ActionStep, {
      props: {
        kind: "approval",
        title: "save_resume",
        status: "已拒绝",
        reason: "参数不合适",
      },
    });

    expect(wrapper.get(".step-label").text()).toBe("审批 · save_resume");
    expect(wrapper.get(".step-status").text()).toBe("已拒绝");
    expect(wrapper.get(".step-reason").text()).toBe("原因：参数不合适");
  });

  it("reveals the restore menu and emits the checkpoint id", async () => {
    const wrapper = mount(ActionStep, {
      props: { kind: "tool", title: "list_resumes", checkpointId: "cp-1" },
    });

    expect(wrapper.find(".step-menu-item").exists()).toBe(false);
    await wrapper.get(".step-menu-toggle").trigger("click");

    const item = wrapper.get(".step-menu-item");
    expect(item.text()).toBe("回退到此前");
    await item.trigger("click");

    expect(wrapper.emitted("restore")).toEqual([["cp-1"]]);
  });

  it("uses approval wording for the restore menu", async () => {
    const wrapper = mount(ActionStep, {
      props: {
        kind: "approval",
        title: "save_resume",
        status: "已批准",
        checkpointId: "cp-2",
      },
    });

    await wrapper.get(".step-menu-toggle").trigger("click");
    expect(wrapper.get(".step-menu-item").text()).toBe("回退到审批前");
  });

  it("renders no menu when no checkpoint id is available", () => {
    const wrapper = mount(ActionStep, {
      props: { kind: "tool", title: "list_resumes" },
    });

    expect(wrapper.find(".step-menu-toggle").exists()).toBe(false);
    expect(wrapper.find(".step-menu-item").exists()).toBe(false);
  });
});
