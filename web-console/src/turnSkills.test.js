import test from "node:test";
import assert from "node:assert/strict";

import { resolveTurnSkills } from "./turnSkills.js";

const A = { id: "s1", name: "refund-policy", title: "退款政策" };
const B = { id: "s2", name: "backend-interviewer", title: "后端面试官" };
const snapshot = [A, B];

test("显式调用优先于快照", () => {
  assert.deepEqual(resolveTurnSkills("/refund-policy 怎么退款", snapshot), [A]);
});

test("中间和末尾的显式调用都能识别", () => {
  assert.deepEqual(resolveTurnSkills("请用 /backend-interviewer 出题", snapshot), [B]);
  assert.deepEqual(resolveTurnSkills("请解释一下 /backend-interviewer", snapshot), [B]);
});

test("没有显式调用时返回完整快照", () => {
  assert.deepEqual(resolveTurnSkills("普通消息", snapshot), snapshot);
});

test("多个显式调用按出现顺序返回", () => {
  assert.deepEqual(
    resolveTurnSkills("/backend-interviewer 请 /refund-policy 回答", snapshot),
    [B, A]
  );
});

test("重复的显式调用去重", () => {
  assert.deepEqual(resolveTurnSkills("/refund-policy /refund-policy", snapshot), [A]);
});

test("未知斜杠回退到完整快照", () => {
  assert.deepEqual(resolveTurnSkills("/not-a-skill 你好", snapshot), snapshot);
});

test("URL 中的技能名不算显式调用", () => {
  assert.deepEqual(
    resolveTurnSkills("https://example.com/refund-policy", snapshot),
    snapshot
  );
});

test("空快照返回空数组", () => {
  assert.deepEqual(resolveTurnSkills("/refund-policy 你好", []), []);
  assert.deepEqual(resolveTurnSkills("/refund-policy 你好", null), []);
  assert.deepEqual(resolveTurnSkills("普通消息", undefined), []);
});

test("过滤形状不符的快照项", () => {
  assert.deepEqual(resolveTurnSkills("普通消息", [null, { name: "" }, A]), [A]);
});

test("空文本且无快照返回空数组", () => {
  assert.deepEqual(resolveTurnSkills("", null), []);
});
