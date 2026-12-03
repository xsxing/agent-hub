// Markdown 渲染共享工具：marked 解析 + DOMPurify 消毒，全站唯一入口
//
// LLM 输出的 Markdown 属于不可信内容，任何 v-html 之前都必须经过这里，
// 不允许组件里直接调 marked.parse 后绕过 DOMPurify。

import { marked } from "marked";
import DOMPurify from "dompurify";
import { isTrustedImageSrc } from "./trustedImages";

marked.setOptions({ async: false, breaks: true, gfm: true });

// 不可信 Markdown 一律禁止的标签：UI 伪造面（表单/按钮/输入）、嵌入（iframe/
// object/embed）、样式覆盖（style）。图片（img）不再整体禁用——只允许后端签发的
// `/api/assets/<token>` 地址，由下方 afterSanitizeAttributes hook 逐张校验。
// 链接保留——javascript: 已被默认配置剔除。
const FORBID_TAGS = [
  "form", "input", "button", "select", "textarea",
  "iframe", "object", "embed", "style",
];

// 模块级只安装一次：所有 sanitize 之后统一约束 img。
// - src 不是 `/api/assets/<token>`：整节点移除（覆盖 http(s)/data:/javascript:/
//   相对路径等外链，防止探测内网或加载不可信内容）；
// - 签名地址：去掉 srcset，补上惰性加载与不发送 Referer。
DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (!node || !node.tagName || node.tagName.toUpperCase() !== "IMG") return;
  const src = node.getAttribute("src");
  if (!isTrustedImageSrc(src)) {
    node.remove();
    return;
  }
  node.removeAttribute("srcset");
  node.setAttribute("loading", "lazy");
  node.setAttribute("decoding", "async");
  node.setAttribute("referrerpolicy", "no-referrer");
});

/**
 * 把（不可信的）Markdown 文本渲染为可安全插入 innerHTML 的 HTML。
 * @param {string} text
 * @returns {string} 消毒后的 HTML
 */
export function renderMarkdown(text) {
  if (typeof text !== "string" || !text) return "";
  return DOMPurify.sanitize(marked.parse(text), { FORBID_TAGS });
}
