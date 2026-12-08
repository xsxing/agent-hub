// Sanitizer tests: run the real DOMPurify + hook inside jsdom.
//
// DOMPurify resolves `window` once at import time, so the DOM globals must be
// installed BEFORE `./markdown.js` (and therefore `dompurify`) is evaluated —
// hence the dynamic import below. Trusted images must survive; every other
// image-loading vector must be removed.
import test from "node:test";
import assert from "node:assert/strict";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!DOCTYPE html><html><body></body></html>", {
  url: "http://localhost/",
});

globalThis.window = dom.window;
globalThis.document = dom.window.document;
// Node 24 的内置 navigator 是只读 getter，直接赋值会 TypeError；用 defineProperty 覆盖。
Object.defineProperty(globalThis, "navigator", {
  value: dom.window.navigator,
  configurable: true,
  writable: true,
});
globalThis.Node = dom.window.Node;
globalThis.Element = dom.window.Element;
globalThis.HTMLElement = dom.window.HTMLElement;
globalThis.NodeFilter = dom.window.NodeFilter;
globalThis.DOMParser = dom.window.DOMParser;

// Dynamic import so dompurify sees the globals above.
const { renderMarkdown, SANITIZE_CONFIG } = await import("./markdown.js");

const forbidTags = new Set(SANITIZE_CONFIG.FORBID_TAGS);
const forbidAttrs = new Set(SANITIZE_CONFIG.FORBID_ATTR);

/** renderMarkdown → 解析为 DOM，便于按选择器断言。 */
function sanitizeToContainer(html) {
  const container = document.createElement("div");
  container.innerHTML = renderMarkdown(html);
  return container;
}

// —— 静态策略断言：防止配置被误删（行为由下方 jsdom 测试覆盖） ——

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

// —— 真实 DOMPurify sanitize + afterSanitizeAttributes hook 行为 ——

test("picture/source are removed; trusted img survives with hardening attrs", () => {
  const container = sanitizeToContainer(
    '<picture><source srcset="https://evil/x.png"><img src="/api/assets/abc"></picture>'
  );

  assert.equal(container.querySelector("picture"), null, "picture must be removed");
  assert.equal(container.querySelector("source"), null, "source must be removed");

  const img = container.querySelector('img[src="/api/assets/abc"]');
  assert.ok(img, "trusted img must survive");
  assert.equal(img.getAttribute("loading"), "lazy");
  assert.equal(img.getAttribute("decoding"), "async");
  assert.equal(img.getAttribute("referrerpolicy"), "no-referrer");
  assert.equal(img.hasAttribute("srcset"), false);
});

test("svg and its external image child are removed", () => {
  const container = sanitizeToContainer(
    '<svg><image href="https://evil/x.png"></image></svg>'
  );

  assert.equal(container.querySelector("svg"), null, "svg must be removed");
  assert.equal(container.querySelector("image"), null, "svg image must be removed");
  // 防止 <image> 被 HTML 解析器改写成 <img> 后逃逸
  assert.equal(container.querySelector("img"), null, "no img must appear");
});

test("video (poster vector) is removed", () => {
  const container = sanitizeToContainer('<video poster="https://evil/x.png"></video>');
  assert.equal(container.querySelector("video"), null, "video must be removed");
});

test("inline style attribute is removed", () => {
  const container = sanitizeToContainer(
    '<div style="background-image:url(https://evil/x.png)">x</div>'
  );
  const div = container.querySelector("div");
  assert.ok(div, "plain div should survive");
  assert.equal(div.hasAttribute("style"), false, "style attribute must be removed");
  assert.equal(div.textContent, "x");
});

test("external, data: and javascript: img sources are removed", () => {
  assert.equal(
    sanitizeToContainer('<img src="https://evil/x.png" alt="e">').querySelector("img"),
    null,
    "external img must be removed"
  );
  assert.equal(
    sanitizeToContainer('<img src="data:image/png;base64,xx" alt="d">').querySelector("img"),
    null,
    "data: img must be removed"
  );
  assert.equal(
    sanitizeToContainer('<img src="javascript:alert(1)" alt="j">').querySelector("img"),
    null,
    "javascript: img must be removed"
  );
});

test("trusted img keeps src but drops event handlers", () => {
  const container = sanitizeToContainer(
    '<img src="/api/assets/abc" onerror="alert(1)" alt="t">'
  );
  const img = container.querySelector('img[src="/api/assets/abc"]');
  assert.ok(img, "trusted img must survive");
  assert.equal(img.hasAttribute("onerror"), false, "event handler must be removed");
  assert.equal(img.getAttribute("loading"), "lazy");
  assert.equal(img.getAttribute("decoding"), "async");
  assert.equal(img.getAttribute("referrerpolicy"), "no-referrer");
});
