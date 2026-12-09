// `/技能名` 输入解析（纯函数，无 Vue 依赖，便于 Node 单测）。
//
// 规则（对应 design.md 决策 3）：
// - 识别消息中任意位置、可多个的 `/name`；`/` 前必须是字符串开头或空白，
//   `name` 必须是可用技能名（小写 kebab-case），且后面不能紧跟名字字符或 `/`；
// - 命中技能：从模型消息中剥离该标记，保留周围正文；
// - 未知 `/xxx` / 非斜杠文本：原样保留，不绑定技能；
// - 同名技能优先 owned，其次 shared（选择器按 id 绑定）；
// - 自动补全：输入末尾停在 `/query`（前面是开头或空白）时 open=true。

/** 只有技能命令、没有正文时的提示文案（页面接入时直接展示）。 */
export const NEEDS_TEXT_HINT = "请在技能后输入问题";

// 消息中任意位置、前面是开头或空白的 /name；name 为小写 kebab-case。
// 后面的负向前瞻避免把 /a/b、/skillExtra 这类路径/长 token 当成技能标记。
const SKILL_TOKEN_PATTERN = /(^|\s)\/([a-z0-9-]+)(?![A-Za-z0-9_/-])/g;

// 自动补全：输入末尾的 `/query`，前面是开头或空白。
const MENU_PATTERN = /(^|\s)\/([^\s/]*)$/;

function normalizeStrippedText(text) {
  return text.replace(/[ \t]{2,}/g, " ").trim();
}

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
 * 扫描消息中任意位置、命中可用技能的 `/name` token。
 * 返回的 start/end 指向 `/name` 本身，不包含前面的空白。
 * @param {string} text
 * @param {Array<{id?: string, name: string, owned?: boolean}>} skills
 * @returns {Array<{start: number, end: number, name: string, skill: object}>}
 */
export function scanSkillTokens(text, skills = []) {
  const source = typeof text === "string" ? text : "";
  const matches = [];
  const pattern = new RegExp(SKILL_TOKEN_PATTERN.source, "g");
  let match;
  while ((match = pattern.exec(source)) !== null) {
    const name = match[2];
    const skill = findSkillByName(skills, name);
    if (!skill) continue;
    // match[0] 含前面的空白；只标记 `/name` 的范围，保留这段空白。
    matches.push({
      start: match.index + match[1].length,
      end: match.index + match[0].length,
      name,
      skill,
    });
  }
  return matches;
}

/**
 * 解析消息中任意位置、可多个的 `/name`，返回命中技能与剥离后的正文。
 * @param {string} message 原始输入
 * @param {Array<{id: string, name: string, owned?: boolean}>} skills 可用技能
 * @returns {{
 *   message: string,   // 剥离全部命中技能标记后的正文；未知/非斜杠为原文
 *   skillIds: string[],// 命中的技能 id，按出现顺序去重；未命中为 []
 *   skills: object[],  // 命中的技能对象，按出现顺序去重；未命中为 []
 *   skillId: string,   // 第一个命中技能 id；未命中为 ""
 *   skill: object|null,// 第一个命中技能对象；未命中为 null
 *   matched: boolean,  // 是否至少命中一个可用技能
 *   needsText: boolean,// 命中技能但剥离后没有正文
 *   command: string    // 第一个命中技能名；未命中为 ""
 * }}
 */
export function parseSkillCommand(message, skills = []) {
  const original = typeof message === "string" ? message : "";
  const matches = scanSkillTokens(original, skills);

  if (matches.length === 0) {
    return {
      message: original,
      skillIds: [],
      skills: [],
      skillId: "",
      skill: null,
      matched: false,
      needsText: false,
      command: "",
    };
  }

  // 从后往前删除，避免前面的删除影响后面的下标。
  let stripped = original;
  for (let i = matches.length - 1; i >= 0; i -= 1) {
    stripped = stripped.slice(0, matches[i].start) + stripped.slice(matches[i].end);
  }
  stripped = normalizeStrippedText(stripped);

  const matchedSkills = [];
  const seen = new Set();
  for (const item of matches) {
    if (seen.has(item.skill.id)) continue;
    seen.add(item.skill.id);
    matchedSkills.push(item.skill);
  }

  return {
    message: stripped,
    skillIds: matchedSkills.map((skill) => skill.id),
    skills: matchedSkills,
    skillId: matchedSkills[0] ? matchedSkills[0].id : "",
    skill: matchedSkills[0] || null,
    matched: matchedSkills.length > 0,
    needsText: stripped.length === 0,
    command: matchedSkills[0] ? matchedSkills[0].name : "",
  };
}

/**
 * 替换输入末尾的 `/query` token 为 `/name `，保留前面的文本。
 * 没有可替换 token 时回退为完整技能命令（与旧的“整段替换”行为一致）。
 * @param {string} text 当前输入
 * @param {string} name 技能名
 * @returns {string}
 */
export function replaceTrailingSkillToken(text, name) {
  const source = typeof text === "string" ? text : "";
  const match = MENU_PATTERN.exec(source);
  if (!match) return `/${name} `;
  const start = match.index + match[1].length;
  return `${source.slice(0, start)}/${name} `;
}

/**
 * 自动补全菜单状态：输入末尾是否处于 `/query` 阶段、query 文本、过滤后的技能列表。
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

  const query = match[2];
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
