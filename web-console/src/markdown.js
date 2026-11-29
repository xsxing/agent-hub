// Markdown 渲染共享工具：marked 解析 + DOMPurify 消毒，全站唯一入口
//
// LLM 输出的 Markdown 属于不可信内容，任何 v-html 之前都必须经过这里，
// 不允许组件里直接调 marked.parse 后绕过 DOMPurify。

import { marked } from "marked";
import DOMPurify from "dompurify";

marked.setOptions({ async: false, breaks: true, gfm: true });

// 不可信 Markdown 一律禁止的标签：UI 伪造面（表单/按钮/输入）、嵌入（iframe/
// object/embed）、样式覆盖（style）、图片（LLM 造的 src 多半是死链，且可被用来
// 探测内网；简历正文不需要图片）。链接保留——javascript: 已被默认配置剔除。
const FORBID_TAGS = [
  "form", "input", "button", "select", "textarea",
  "iframe", "object", "embed", "style", "img",
];

/**
 * 把（不可信的）Markdown 文本渲染为可安全插入 innerHTML 的 HTML。
 * @param {string} text
 * @returns {string} 消毒后的 HTML
 */
export function renderMarkdown(text) {
  if (typeof text !== "string" || !text) return "";
  return DOMPurify.sanitize(marked.parse(text), { FORBID_TAGS });
}
