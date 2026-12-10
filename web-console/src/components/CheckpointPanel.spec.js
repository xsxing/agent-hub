import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import CheckpointPanel from "./CheckpointPanel.vue";

function checkpoint(overrides = {}) {
  return {
    id: "cp-1",
    kind: "auto",
    stage: "before_compression",
    label: "上下文压缩",
    created_at: "2026-12-10T08:30:00",
    restorable: true,
    ...overrides,
  };
}

function findButton(wrapper, text) {
  return wrapper.findAll("button").find((button) => button.text() === text);
}

describe("CheckpointPanel", () => {
  it("does not render manual creation controls or a panel header", () => {
    const wrapper = mount(CheckpointPanel, {
      props: { checkpoints: [checkpoint()] },
    });

    expect(wrapper.find("input").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("创建检查点");
    expect(wrapper.text()).not.toContain("标记名称");
    expect(wrapper.find(".cp-head").exists()).toBe(false);
    expect(wrapper.text()).not.toContain("收起");
  });

  it("splits tools and approvals into separate rows", () => {
    const wrapper = mount(CheckpointPanel, {
      props: {
        checkpoints: [
          checkpoint({
            id: "cp-tool",
            stage: "tool_result",
            label: "工具 list_resumes",
          }),
          checkpoint({
            id: "cp-approval",
            stage: "before_approval",
            label: "审批 save_resume",
          }),
        ],
      },
    });

    const rows = wrapper.findAll(".cp-group");
    expect(rows).toHaveLength(2);
    expect(rows[0].get(".cp-toggle-label").text()).toBe("工具 · list_resumes");
    expect(rows[1].get(".cp-toggle-label").text()).toBe("审批 · save_resume");
    expect(wrapper.text()).not.toContain("工具后");
    expect(wrapper.text()).not.toContain("审批前");
  });

  it("expands each category row independently", async () => {
    const wrapper = mount(CheckpointPanel, {
      props: {
        checkpoints: [
          checkpoint({ id: "cp-tool", stage: "tool_result", label: "工具 list_resumes" }),
          checkpoint({
            id: "cp-approval",
            stage: "before_approval",
            label: "审批 save_resume",
          }),
        ],
      },
    });

    await wrapper.findAll(".cp-group")[0].get(".cp-toggle").trigger("click");

    const rows = wrapper.findAll(".cp-group");
    expect(rows[0].find(".cp-list").exists()).toBe(true);
    expect(rows[1].find(".cp-list").exists()).toBe(false);
    expect(rows[0].findAll(".cp-item")).toHaveLength(1);
  });

  it("renders auto badge, label and time without stage suffixes", async () => {
    const wrapper = mount(CheckpointPanel, {
      props: { checkpoints: [checkpoint({ label: "工具 list_resumes" })] },
    });

    await wrapper.get(".cp-toggle").trigger("click");

    expect(wrapper.get(".cp-badge").text()).toBe("自动");
    expect(wrapper.get(".cp-label").text()).toBe("工具 list_resumes");
    expect(wrapper.get(".cp-time").text()).toBe("2026-12-10 08:30");
    expect(wrapper.find(".cp-stage").exists()).toBe(false);
  });

  it("lists all tool names in the tool row", () => {
    const wrapper = mount(CheckpointPanel, {
      props: {
        checkpoints: [
          checkpoint({ id: "cp-1", stage: "tool_result", label: "工具 list_resumes" }),
          checkpoint({ id: "cp-2", stage: "tool_result", label: "工具 read_file" }),
        ],
      },
    });

    expect(wrapper.get(".cp-toggle-label").text()).toBe(
      "工具 · list_resumes, read_file"
    );
  });

  it("keeps the server order within each category", async () => {
    const wrapper = mount(CheckpointPanel, {
      props: {
        checkpoints: [
          checkpoint({ id: "cp-new", stage: "tool_result", label: "工具 read_file" }),
          checkpoint({ id: "cp-old", stage: "tool_result", label: "工具 list_resumes" }),
        ],
      },
    });

    await wrapper.get(".cp-toggle").trigger("click");

    expect(wrapper.findAll(".cp-label").map((el) => el.text())).toEqual([
      "工具 read_file",
      "工具 list_resumes",
    ]);
  });

  it("emits restore only after the user confirms", async () => {
    const wrapper = mount(CheckpointPanel, {
      props: { checkpoints: [checkpoint()] },
    });

    await wrapper.get(".cp-toggle").trigger("click");
    await findButton(wrapper, "回退").trigger("click");
    expect(wrapper.emitted("restore")).toBeFalsy();

    await findButton(wrapper, "确认回退").trigger("click");
    expect(wrapper.emitted("restore")).toEqual([["cp-1"]]);
  });
});
