// 每轮技能标识的展示规则（纯函数，无 Vue 依赖）。
//
// 输入是用户消息的展示文本与该轮技能快照（[{id, name, title}]）：
// - 消息中任意位置显式调用了快照内的技能 → 只返回显式调用的技能（按出现顺序去重）；
// - 没有显式调用 → 返回完整快照；
// - 快照为空/形状不符 → 返回空数组。
// 该规则同时用于实时消息与历史恢复，保证刷新前后一致。

import { scanSkillTokens } from "./skillCommand.js";

/**
 * 规范化技能快照：只保留对象、name 非空的项，按 id（或 name）去重。
 * @param {Array<{id?: string, name?: string, title?: string}>|null|undefined} skills
 * @returns {Array<{id: string, name: string, title: string}>}
 */
export function normalizeSkillSnapshot(skills) {
  if (!Array.isArray(skills)) return [];
  const result = [];
  const seen = new Set();
  for (const skill of skills) {
    if (!skill || typeof skill !== "object") continue;
    const name = typeof skill.name === "string" ? skill.name.trim() : "";
    if (!name) continue;
    const key = typeof skill.id === "string" && skill.id ? skill.id : name;
    if (seen.has(key)) continue;
    seen.add(key);
    result.push({
      id: typeof skill.id === "string" ? skill.id : "",
      name,
      title: typeof skill.title === "string" ? skill.title : "",
    });
  }
  return result;
}

/**
 * 计算一条 assistant 回答前应显示的技能。
 * @param {string} displayText 该轮用户消息展示文本（可含任意位置的 /skill-name）
 * @param {Array<{id?: string, name?: string, title?: string}>|null|undefined} skills 该轮技能快照
 * @returns {Array<{id: string, name: string, title: string}>}
 */
export function resolveTurnSkills(displayText, skills) {
  const snapshot = normalizeSkillSnapshot(skills);
  if (snapshot.length === 0) return [];
  const text = typeof displayText === "string" ? displayText : "";
  const tokens = scanSkillTokens(text, snapshot);
  if (tokens.length === 0) return snapshot;

  const explicit = [];
  const seen = new Set();
  for (const token of tokens) {
    const key = token.skill.id || token.skill.name;
    if (seen.has(key)) continue;
    seen.add(key);
    explicit.push(token.skill);
  }
  return explicit;
}
