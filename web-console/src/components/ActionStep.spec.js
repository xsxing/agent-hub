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

describe("ActionStep 来源徽标", () => {
  it.each([
    ["untrusted", "外部内容"],
    ["user_provided", "用户技能"],
    ["user_context", "用户记忆"],
    ["derived", "历史摘要"],
  ])("shows the %s badge with its label", (trust, label) => {
    const wrapper = mount(ActionStep, {
      props: { kind: "tool", title: "search_knowledge", trust, source: "knowledge" },
    });

    const badge = wrapper.get(".step-trust");
    expect(badge.text()).toContain(label);
    // 来源类型可见，并进入 aria-label
    expect(badge.text()).toContain("knowledge");
    expect(badge.attributes("aria-label")).toContain(label);
    expect(badge.attributes("aria-label")).toContain("knowledge");
  });

  it("renders no badge for trusted or unknown trust levels", () => {
    for (const trust of ["trusted", "unknown"]) {
      const wrapper = mount(ActionStep, {
        props: { kind: "tool", title: "create_file", trust, source: "file_editor" },
      });
      expect(wrapper.find(".step-trust").exists()).toBe(false);
    }
  });

  it("renders no badge when trust/source are absent (old events)", () => {
    const wrapper = mount(ActionStep, {
      props: { kind: "tool", title: "list_resumes" },
    });

    expect(wrapper.find(".step-trust").exists()).toBe(false);
  });

  it("keeps the restore menu behavior while showing a badge", async () => {
    const wrapper = mount(ActionStep, {
      props: {
        kind: "tool",
        title: "read_file",
        checkpointId: "cp-1",
        trust: "untrusted",
        source: "file_editor",
      },
    });

    expect(wrapper.get(".step-trust").text()).toContain("外部内容");
    await wrapper.get(".step-menu-toggle").trigger("click");
    await wrapper.get(".step-menu-item").trigger("click");

    expect(wrapper.emitted("restore")).toEqual([["cp-1"]]);
  });
});
