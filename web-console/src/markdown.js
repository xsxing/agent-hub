// Markdown 渲染共享工具：marked 解析 + DOMPurify 消毒，全站唯一入口
//
// LLM 输出的 Markdown 属于不可信内容，任何 v-html 之前都必须经过这里，
// 不允许组件里直接调 marked.parse 后绕过 DOMPurify。

import { marked } from "marked";
import DOMPurify from "dompurify";
import { isTrustedImageSrc } from "./trustedImages.js";

marked.setOptions({ async: false, breaks: true, gfm: true });

// 不可信 Markdown 一律禁止的标签。除 UI 伪造面（表单/按钮/输入）、嵌入
// （iframe/object/embed）与 <style> 外，还禁止所有可自动发起外部请求的媒体
// 标签——只允许经 hook 校验的 `<img src="/api/assets/<token>">`，其余图片/
// 媒体加载途径（picture/source/svg/video/audio/meta/link/base...）一律移除。
// 链接保留——javascript: 已被默认配置剔除。
const FORBID_TAGS = [
  "form", "input", "button", "select", "textarea",
  "iframe", "object", "embed", "style",
  "picture", "source", "video", "audio", "track",
  "svg", "math", "link", "meta", "base",
];

// 禁止一切可触发外部请求或 CSS 注入的属性：内联样式（background-image: url()）、
// 响应式图片（srcset/imagesrcset）、视频封面（poster）、SVG xlink、链接 ping、
// 旧式 background、长描述与 manifest 等。
const FORBID_ATTR = [
  "style", "srcset", "imagesrcset", "poster", "background",
  "xlink:href", "ping", "longdesc", "manifest",
];

/**
 * 消毒策略：导出以便在 Node 中断言（DOMPurify 本身仅浏览器可用）。
 * img 不在此列——其 src 由 afterSanitizeAttributes hook 单独校验。
 */
export const SANITIZE_CONFIG = { FORBID_TAGS, FORBID_ATTR };

// 模块级只安装一次：所有 sanitize 之后统一约束 img。
// - src 不是 `/api/assets/<token>`：整节点移除（覆盖 http(s)/data:/javascript:/
//   相对路径等外链，防止探测内网或加载不可信内容）；
// - 签名地址：去掉 srcset，补上惰性加载与不发送 Referer。
// 仅在 DOMPurify 可用（浏览器）时安装，使本模块可在 Node 中被导入以断言配置。
if (DOMPurify.isSupported) {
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
}

/**
 * 把（不可信的）Markdown 文本渲染为可安全插入 innerHTML 的 HTML。
 * @param {string} text
 * @returns {string} 消毒后的 HTML
 */
export function renderMarkdown(text) {
  if (typeof text !== "string" || !text) return "";
  return DOMPurify.sanitize(marked.parse(text), SANITIZE_CONFIG);
}
