// Markdown 渲染共享工具：marked 解析 + DOMPurify 消毒，全站唯一入口
//
// LLM 输出的 Markdown 属于不可信内容，任何 v-html 之前都必须经过这里，
// 不允许组件里直接调 marked.parse 后绕过 DOMPurify。

import { marked } from "marked";
import DOMPurify from "dompurify";

marked.setOptions({ async: false, breaks: true, gfm: true });

/**
 * 把（不可信的）Markdown 文本渲染为可安全插入 innerHTML 的 HTML。
 * @param {string} text
 * @returns {string} 消毒后的 HTML
 */
export function renderMarkdown(text) {
  if (typeof text !== "string" || !text) return "";
  return DOMPurify.sanitize(marked.parse(text));
}
