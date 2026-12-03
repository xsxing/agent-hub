// 可信图片引用工具（纯函数，无 DOM / Vue 依赖，便于 Node 单测）。
//
// 规则（对应 design.md 的受信图片方案）：
// - 只认可 `workspace:<path>` 与 `asset://<id>` 两种图片引用；
// - `http(s)`、`data:`、相对路径等一律不作为可信引用；
// - 渲染时只允许后端签发的 `/api/assets/<token>` 地址进入 <img src>。

// Markdown 图片语法 `![alt](ref)`，ref 仅匹配受信的 workspace/asset 引用。
// workspace 路径不含空白和右括号；asset id 仅允许 [A-Za-z0-9._-]。
const IMAGE_REF_PATTERN = /!\[([^\]]*)\]\((workspace:[^\s)]+|asset:\/\/[A-Za-z0-9._-]+)\)/g;

// 后端签发的资源地址：/api/assets/<token>。
const TRUSTED_SRC_PATTERN = /^\/api\/assets\/[A-Za-z0-9._-]+$/;

/** alt 为空时的占位文案。 */
export const UNAVAILABLE_IMAGE_TEXT = "图片不可用";

/**
 * 提取文本中的可信图片引用，按出现顺序去重。
 * @param {string} text
 * @returns {string[]}
 */
export function extractImageRefs(text) {
  if (typeof text !== "string" || !text) return [];
  const refs = [];
  const seen = new Set();
  IMAGE_REF_PATTERN.lastIndex = 0;
  let match;
  while ((match = IMAGE_REF_PATTERN.exec(text)) !== null) {
    const ref = match[2];
    if (seen.has(ref)) continue;
    seen.add(ref);
    refs.push(ref);
  }
  return refs;
}

/**
 * 判断 src 是否为后端签发的可信资源地址。
 * @param {string} src
 * @returns {boolean}
 */
export function isTrustedImageSrc(src) {
  return typeof src === "string" && TRUSTED_SRC_PATTERN.test(src);
}

/**
 * 按 ref → url 映射重写图片语法：
 * - 映射到 URL 时替换 src；
 * - 缺失时整段图片语法降级为 alt 文本（alt 为空用 `图片不可用`）；
 * - 其余文本原样保留。
 * @param {string} text
 * @param {Record<string, string>} urlByRef
 * @returns {string}
 */
export function rewriteImageRefs(text, urlByRef = {}) {
  if (typeof text !== "string" || !text) return typeof text === "string" ? text : "";
  const urls = urlByRef && typeof urlByRef === "object" ? urlByRef : {};
  IMAGE_REF_PATTERN.lastIndex = 0;
  return text.replace(IMAGE_REF_PATTERN, (whole, alt, ref) => {
    const url = urls[ref];
    if (typeof url === "string" && url) {
      return `![${alt}](${url})`;
    }
    return alt || UNAVAILABLE_IMAGE_TEXT;
  });
}

/**
 * 从事件流中取最后一次成功的 save_resume 结果。
 * @param {Array<object>} events
 * @returns {{id: string, title?: string} | null}
 */
export function findSavedResume(events) {
  if (!Array.isArray(events)) return null;
  let found = null;
  for (const event of events) {
    if (!event || event.kind !== "tool_result") continue;
    if (event.tool_name !== "save_resume" || event.ok !== true) continue;
    const data = event.meta && event.meta.data;
    if (!data || data.id === undefined || data.id === null) continue;
    const saved = { id: String(data.id) };
    if (data.title !== undefined && data.title !== null) saved.title = data.title;
    found = saved;
  }
  return found;
}
