// useSkillCommand：把 skillCommand.js 的纯函数接到 Vue 的 ref/computed 上。
//
// 纯逻辑（任意位置识别、多技能匹配、剥离、未知回退、空正文）全部在
// ../skillCommand.js；这里只负责响应式包装，并提供两个页面接入时常用的动作：
// - selectSkill(skill)：自动补全选中后，把技能写入会话选择，并把末尾 `/query`
//   替换成 `/name `（保留前面的文本）；
// - consume()：发送前调用，解析当前草稿，命中技能时写入会话选择；返回解析结果。
//
// 用法（AgentChat.vue / ResumeView.vue）：
//
//   const draft = ref("");
//   const skills = ref([]); // 已按 active + owned/shared 过滤
//   const selectedSkillIds = ref([]);
//   const { menuOpen, filteredSkills, selectSkill, consume, needsTextHint } =
//     useSkillCommand({
//       draft,
//       skills,
//       onAddSkill: (id) => {
//         if (!selectedSkillIds.value.includes(id)) selectedSkillIds.value.push(id);
//       },
//     });
//
//   function submit() {
//     const result = consume();
//     if (result.needsText) {
//       hint.value = needsTextHint; // “请在技能后输入问题”，不发送
//       return;
//     }
//     draft.value = "";
//     send(result.message); // 请求仍带 selectedSkillIds
//   }
//
// 菜单渲染：v-if="menuOpen"，再 v-for="skill in filteredSkills"，
// 点击项调用 selectSkill(skill)。

import { computed, unref } from "vue";
import {
  NEEDS_TEXT_HINT,
  getSkillMenuState,
  parseSkillCommand,
  replaceTrailingSkillToken,
} from "../skillCommand";

/**
 * @param {object} options
 * @param {import("vue").Ref<string>|string} options.draft 输入框草稿（传 ref 才能在 selectSkill 后回写）
 * @param {import("vue").Ref<Array<object>>|Array<object>} options.skills 可用技能列表
 * @param {(skillId: string) => void} [options.onAddSkill] 命中技能时写入会话选择
 * @returns {object} 响应式菜单状态 + 解析动作
 */
export function useSkillCommand({ draft, skills, onAddSkill } = {}) {
  const text = computed(() => {
    const value = unref(draft);
    return typeof value === "string" ? value : "";
  });

  const skillList = computed(() => {
    const value = unref(skills);
    return Array.isArray(value) ? value : [];
  });

  const menu = computed(() => getSkillMenuState(text.value, skillList.value));
  const menuOpen = computed(() => menu.value.open);
  const menuQuery = computed(() => menu.value.query);
  const filteredSkills = computed(() => menu.value.filteredSkills);

  // 当前草稿的解析结果（命令命中的技能 / 剥离后的正文 / 是否缺正文）
  const command = computed(() => parseSkillCommand(text.value, skillList.value));
  const needsText = computed(() => command.value.needsText);

  /**
   * 解析一条消息（默认当前草稿），只做纯解析，不写入技能选择。
   * @param {string} [message]
   */
  function resolveMessage(message) {
    const source = typeof message === "string" ? message : text.value;
    return parseSkillCommand(source, skillList.value);
  }

  /**
   * 自动补全选中：写入会话选择，并把末尾 `/query` 替换为 `/name `
   *（保留消息前面的文本），等待用户输入正文。
   * @param {{id: string, name: string}} skill
   */
  function selectSkill(skill) {
    if (!skill || !skill.id) return command.value;
    if (typeof onAddSkill === "function") onAddSkill(skill.id);
    // 只有传入的是 ref 时才回写草稿；普通字符串由调用方自行处理
    if (draft && typeof draft === "object" && "value" in draft) {
      draft.value = replaceTrailingSkillToken(text.value, skill.name);
    }
    return parseSkillCommand(
      draft && typeof draft === "object" && "value" in draft
        ? draft.value
        : `/${skill.name} `,
      skillList.value
    );
  }

  /**
   * 发送前消费当前草稿：命中技能时把所有命中技能写入会话选择，返回解析结果。
   * 调用方先检查 `needsText`——为 true 时展示 needsTextHint 且不要发送。
   * @param {string} [message] 可选覆盖当前草稿
   */
  function consume(message) {
    const result = resolveMessage(message);
    if (result.matched && typeof onAddSkill === "function") {
      for (const skillId of result.skillIds) onAddSkill(skillId);
    }
    return result;
  }

  return {
    // 解析与菜单状态
    command,
    needsText,
    menuOpen,
    menuQuery,
    filteredSkills,
    // 动作
    resolveMessage,
    selectSkill,
    consume,
    // 文案常量
    needsTextHint: NEEDS_TEXT_HINT,
  };
}
