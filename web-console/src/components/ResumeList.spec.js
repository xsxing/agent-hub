import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";
import ResumeList from "./ResumeList.vue";

const resumes = [
  {
    id: "resume-1",
    title: "前端工程师简历",
    updated_at: "2026-12-10T08:30:00",
  },
  {
    id: "resume-2",
    title: "后端工程师简历",
    created_at: "2026-12-09T10:05:00",
  },
];

describe("ResumeList", () => {
  it("renders compact rows with titles and updated times", () => {
    const wrapper = mount(ResumeList, { props: { resumes } });

    const rows = wrapper.findAll(".resume-row");
    expect(rows).toHaveLength(2);
    expect(wrapper.text()).toContain("前端工程师简历");
    expect(wrapper.text()).toContain("2026-12-10 08:30");
    expect(wrapper.text()).toContain("后端工程师简历");
    expect(wrapper.text()).toContain("2026-12-09 10:05");
  });

  it("marks the open resume row as active", () => {
    const wrapper = mount(ResumeList, {
      props: { resumes, openResumeId: "resume-1" },
    });

    const rows = wrapper.findAll(".resume-row");
    expect(rows[0].classes()).toContain("active");
    expect(rows[1].classes()).not.toContain("active");
  });

  it("emits open when a row is clicked", async () => {
    const wrapper = mount(ResumeList, { props: { resumes } });
    await wrapper.findAll(".resume-row-main")[0].trigger("click");
    expect(wrapper.emitted("open")[0]).toEqual([resumes[0]]);
  });

  it("reveals delete from the row menu and emits delete", async () => {
    const wrapper = mount(ResumeList, { props: { resumes } });

    // 默认不渲染红色删除按钮，避免每行常驻危险操作
    expect(wrapper.text()).not.toContain("删除");
    expect(wrapper.find(".row-delete").exists()).toBe(false);

    await wrapper.findAll('[aria-label="简历操作"]')[0].trigger("click");
    const deleteButton = wrapper.find(".row-delete");
    expect(deleteButton.exists()).toBe(true);
    expect(deleteButton.text()).toContain("删除");

    await deleteButton.trigger("click");
    expect(wrapper.emitted("delete")[0]).toEqual([resumes[0]]);
  });

  it("disables the delete menu item while busy or deleting", async () => {
    const wrapper = mount(ResumeList, {
      props: { resumes, busy: true, deletingId: "resume-1" },
    });

    await wrapper.findAll('[aria-label="简历操作"]')[0].trigger("click");
    const deleteButton = wrapper.find(".row-delete");
    expect(deleteButton.attributes("disabled")).toBeDefined();
    expect(deleteButton.text()).toContain("删除中");
  });

  it("renders loading, error and empty states", () => {
    const loading = mount(ResumeList, { props: { loading: true } });
    expect(loading.text()).toContain("加载中");

    const error = mount(ResumeList, {
      props: { error: "简历列表加载失败" },
    });
    expect(error.text()).toContain("简历列表加载失败");

    const empty = mount(ResumeList, { props: { resumes: [] } });
    expect(empty.text()).toContain(
      "还没有简历。在右侧对话中让 AI 保存简历后，这里会出现列表。"
    );
  });
});
