import test from "node:test";
import assert from "node:assert/strict";

import {
  getSkillMenuState,
  parseSkillCommand,
  replaceTrailingSkillToken,
} from "./skillCommand.js";

const skills = [
  { id: "s1", name: "refund-policy", title: "退款政策", owned: true },
  { id: "s2", name: "backend-interviewer", title: "后端面试官", owned: true },
];

test("解析开头的技能标记并剥离", () => {
  const result = parseSkillCommand("/refund-policy 怎么退款", skills);
  assert.equal(result.message, "怎么退款");
  assert.deepEqual(result.skillIds, ["s1"]);
  assert.equal(result.matched, true);
  assert.equal(result.needsText, false);
});

test("解析中间的技能标记并剥离", () => {
  const result = parseSkillCommand("请用 /refund-policy 解释", skills);
  assert.equal(result.message, "请用 解释");
  assert.deepEqual(result.skillIds, ["s1"]);
  assert.equal(result.matched, true);
});

test("解析末尾的技能标记并剥离", () => {
  const result = parseSkillCommand("请解释一下 /refund-policy", skills);
  assert.equal(result.message, "请解释一下");
  assert.deepEqual(result.skillIds, ["s1"]);
  assert.equal(result.matched, true);
});

test("解析多个技能标记并全部剥离", () => {
  const result = parseSkillCommand(
    "/refund-policy 请 /backend-interviewer 出题",
    skills
  );
  assert.equal(result.message, "请 出题");
  assert.deepEqual(result.skillIds, ["s1", "s2"]);
  assert.equal(result.matched, true);
});

test("未知斜杠命令按普通文本保留", () => {
  const result = parseSkillCommand("/etc/passwd 是什么", skills);
  assert.equal(result.message, "/etc/passwd 是什么");
  assert.deepEqual(result.skillIds, []);
  assert.equal(result.matched, false);
});

test("URL/路径中的技能名不被误剥离", () => {
  const result = parseSkillCommand(
    "https://example.com/refund-policy 请看看",
    skills
  );
  assert.equal(result.message, "https://example.com/refund-policy 请看看");
  assert.deepEqual(result.skillIds, []);
});

test("只有技能没有正文时需要提示", () => {
  const result = parseSkillCommand("/refund-policy", skills);
  assert.equal(result.message, "");
  assert.equal(result.needsText, true);
});

test("多个技能且没有正文时需要提示", () => {
  const result = parseSkillCommand("/refund-policy /backend-interviewer", skills);
  assert.equal(result.message, "");
  assert.equal(result.needsText, true);
});

test("自动补全识别消息末尾的 /query", () => {
  const state = getSkillMenuState("请用 /ref", skills);
  assert.equal(state.open, true);
  assert.equal(state.query, "ref");
  assert.deepEqual(state.filteredSkills.map((s) => s.id), ["s1"]);
});

test("自动补全识别开头的 /query", () => {
  const state = getSkillMenuState("/back", skills);
  assert.equal(state.open, true);
  assert.deepEqual(state.filteredSkills.map((s) => s.id), ["s2"]);
});

test("普通文本不打开自动补全", () => {
  const state = getSkillMenuState("普通消息", skills);
  assert.equal(state.open, false);
});

test("URL 不打开自动补全", () => {
  const state = getSkillMenuState("https://example.com/", skills);
  assert.equal(state.open, false);
});

test("替换末尾技能 token 时保留前面的文本", () => {
  assert.equal(
    replaceTrailingSkillToken("请用 /ref", "refund-policy"),
    "请用 /refund-policy "
  );
});

test("替换开头技能 token", () => {
  assert.equal(replaceTrailingSkillToken("/ref", "refund-policy"), "/refund-policy ");
});

test("没有可替换 token 时回退为完整技能命令", () => {
  assert.equal(
    replaceTrailingSkillToken("普通文本", "refund-policy"),
    "/refund-policy "
  );
});
