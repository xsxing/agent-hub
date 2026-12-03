import test from "node:test";
import assert from "node:assert/strict";
import { SANITIZE_CONFIG } from "./markdown.js";

const forbidTags = new Set(SANITIZE_CONFIG.FORBID_TAGS);
const forbidAttrs = new Set(SANITIZE_CONFIG.FORBID_ATTR);

test("sanitize policy forbids every non-img media/load tag", () => {
  for (const tag of [
    // 原有 UI 伪造面 / 嵌入 / 样式
    "form", "input", "button", "select", "textarea",
    "iframe", "object", "embed", "style",
    // 其他可自动加载图片/媒体的标签
    "picture", "source", "video", "audio", "track",
    "svg", "math", "link", "meta", "base",
  ]) {
    assert.ok(forbidTags.has(tag), `FORBID_TAGS should include <${tag}>`);
  }
  // img 仍允许，只是 src 由 hook 逐张校验
  assert.equal(forbidTags.has("img"), false);
});

test("sanitize policy forbids image-loading attributes", () => {
  for (const attr of [
    "style", "srcset", "imagesrcset", "poster", "background",
    "xlink:href", "ping", "longdesc", "manifest",
  ]) {
    assert.ok(forbidAttrs.has(attr), `FORBID_ATTR should include ${attr}`);
  }
});
