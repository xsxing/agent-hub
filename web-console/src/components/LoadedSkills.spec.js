import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import LoadedSkills from "./LoadedSkills.vue";

describe("LoadedSkills", () => {
  it("renders the skill title and slash name", () => {
    const wrapper = mount(LoadedSkills, {
      props: {
        skills: [
          { id: "s-1", name: "backend-interviewer", title: "后端面试官" },
        ],
      },
    });

    expect(wrapper.get('[role="status"]').attributes("aria-label")).toBe(
      "已加载技能"
    );
    expect(wrapper.text()).toContain("已加载技能");
    expect(wrapper.text()).toContain("后端面试官");
    expect(wrapper.text()).toContain("/backend-interviewer");
  });

  it("renders every bound skill", () => {
    const wrapper = mount(LoadedSkills, {
      props: {
        skills: [
          { id: "s-1", name: "backend-interviewer", title: "后端面试官" },
          { id: "s-2", name: "code-review", title: "代码审查" },
        ],
      },
    });

    expect(wrapper.text()).toContain("/backend-interviewer");
    expect(wrapper.text()).toContain("/code-review");
  });

  it("renders nothing when no skill is bound", () => {
    const wrapper = mount(LoadedSkills, { props: { skills: [] } });

    expect(wrapper.find('[role="status"]').exists()).toBe(false);
  });

  it("renders the compact variant for per-turn display", () => {
    const wrapper = mount(LoadedSkills, {
      props: {
        skills: [{ id: "s-1", name: "backend-interviewer", title: "后端面试官" }],
        compact: true,
      },
    });

    expect(wrapper.get(".loaded-skills").classes()).toContain("compact");
    expect(wrapper.text()).toContain("后端面试官");
    expect(wrapper.text()).toContain("/backend-interviewer");
  });
});
