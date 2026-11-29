// `/技能名` 输入解析（纯函数，无 Vue 依赖，便于 Node 单测）。
//
// 规则（对应 design.md 决策 3）：
// - 只识别输入开头的 `/name`，允许前导空白；
// - name 必须精确匹配一个可用技能的 `name`；
// - 匹配成功：返回剥离前缀后的正文与技能 id；只有 `/name` 没有正文时 needsText=true；
// - 未知 `/xxx` / 非斜杠文本：原样返回 message，不带技能 id；
// - 同名技能优先 owned，其次 shared（选择器按 id 绑定）。
// - 另外提供自动补全菜单状态：输入仍停留在 `/query`（尚未输入空格）时 open=true。

/** 只有技能命令、没有正文时的提示文案（页面接入时直接展示）。 */
export const NEEDS_TEXT_HINT = "请在技能后输入问题";

// 开头的 /name，name 到空白为止；其余部分作为正文。
const COMMAND_PATTERN = /^\s*\/([^\s]+)(?:\s+([\s\S]*))?$/;

// 自动补全：整段输入只有 `/query`，query 内不能再有空白。
const MENU_PATTERN = /^\s*\/([^\s]*)$/;

/**
 * 按 name 查找技能；同名时优先 owned，再回退到第一个 shared/其他匹配。
 * @param {Array<{id: string, name: string, owned?: boolean}>} skills
 * @param {string} name
 * @returns {object|null}
 */
export function findSkillByName(skills, name) {
  if (!name || !Array.isArray(skills)) return null;
  let fallback = null;
  for (const skill of skills) {
    if (!skill || skill.name !== name) continue;
    if (skill.owned) return skill;
    if (!fallback) fallback = skill;
  }
  return fallback;
}

/**
 * 解析输入开头的 `/name`。
 * @param {string} message 原始输入
 * @param {Array<{id: string, name: string, owned?: boolean}>} skills 可用技能
 * @returns {{
 *   message: string,   // 剥离 /name 后的正文；未知/非斜杠为原文
 *   skillId: string,   // 命中的技能 id；未命中为 ""
 *   skill: object|null,// 命中的技能对象；未命中为 null
 *   matched: boolean,  // 是否命中可用技能
 *   needsText: boolean,// 命中技能但只有 /name、没有正文
 *   command: string    // 斜杠后的命令名；非斜杠输入为 ""
 * }}
 */
export function parseSkillCommand(message, skills = []) {
  const original = typeof message === "string" ? message : "";
  const match = COMMAND_PATTERN.exec(original);
  if (!match) {
    return {
      message: original,
      skillId: "",
      skill: null,
      matched: false,
      needsText: false,
      command: "",
    };
  }

  const name = match[1];
  const skill = findSkillByName(skills, name);
  if (!skill) {
    // 未知斜杠命令：按普通文本原样发送，不绑定技能。
    return {
      message: original,
      skillId: "",
      skill: null,
      matched: false,
      needsText: false,
      command: name,
    };
  }

  const body = (match[2] || "").trim();
  return {
    message: body,
    skillId: skill.id,
    skill,
    matched: true,
    needsText: body.length === 0,
    command: name,
  };
}

/**
 * 自动补全菜单状态：输入是否处于 `/query` 阶段、query 文本、过滤后的技能列表。
 * 过滤按 name / title 不区分大小写包含匹配；query 为空时返回全部技能。
 * @param {string} input 当前输入
 * @param {Array<{name: string, title?: string}>} skills 可用技能
 * @returns {{open: boolean, query: string, filteredSkills: Array<object>}}
 */
export function getSkillMenuState(input, skills = []) {
  const text = typeof input === "string" ? input : "";
  const match = MENU_PATTERN.exec(text);
  if (!match) {
    return { open: false, query: "", filteredSkills: [] };
  }

  const query = match[1];
  const needle = query.toLowerCase();
  const filteredSkills = (Array.isArray(skills) ? skills : []).filter((skill) => {
    if (!skill || typeof skill.name !== "string") return false;
    if (!needle) return true;
    const name = skill.name.toLowerCase();
    const title = typeof skill.title === "string" ? skill.title.toLowerCase() : "";
    return name.includes(needle) || title.includes(needle);
  });

  return { open: true, query, filteredSkills };
}
