// 可信图片引用工具（纯函数，无 DOM / Vue 依赖，便于 Node 单测）。
//
// 规则（对应 design.md 的受信图片方案）：
// - 只认可 `workspace:<path>` 与 `asset://<id>` 两种图片引用；
// - `http(s)`、`data:`、相对路径等一律不作为可信引用；
// - 渲染时只允许后端签发的 `/api/assets/<token>` 地址进入 <img src>。

// Markdown 图片语法 `![alt](ref)`，ref 仅匹配受信的 workspace/asset 引用。
// workspace 路径不含空白和右括号；asset id 仅允许 [A-Za-z0-9._-]。
const IMAGE_REF_PATTERN = /!\[([^\]]*)\]\((workspace:[^\s)]+|asset:\/\/[A-Za-z0-9._-]+)\)/g;

// 任意 Markdown 图片语法（含不可信 src）：渲染前统一处理，避免外部 URL /
// data: / 相对路径落到 marked 后只剩一个被 DOMPurify 移除的空节点。
// src 不含换行与右括号——与 extractImageRefs 支持的引用形态一致。
const ANY_IMAGE_PATTERN = /!\[([^\]]*)\]\(([^)\n]*)\)/g;

// 可信引用：workspace:<path> 或 asset://<id>（与 IMAGE_REF_PATTERN 的分支一致）。
const TRUSTED_REF_PATTERN = /^(?:workspace:[^\s)]+|asset:\/\/[A-Za-z0-9._-]+)$/;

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
 * - 可信引用映射到 URL 时替换 src；
 * - 可信引用缺失 URL，或 src 是外部 http(s)/data:/相对路径时，整段图片语法
 *   降级为 alt 文本（alt 为空用 `图片不可用`）；
 * - 其余文本原样保留。
 * @param {string} text
 * @param {Record<string, string>} urlByRef
 * @returns {string}
 */
export function rewriteImageRefs(text, urlByRef = {}) {
  if (typeof text !== "string" || !text) return typeof text === "string" ? text : "";
  const urls = urlByRef && typeof urlByRef === "object" ? urlByRef : {};
  ANY_IMAGE_PATTERN.lastIndex = 0;
  return text.replace(ANY_IMAGE_PATTERN, (whole, alt, src) => {
    const url = urls[src];
    // 只有可信引用且拿到签名 URL 才生成 <img>；其余一律降级为 alt 文本，
    // 既保留可读说明，也不把外部 src 交给 marked/DOMPurify。
    if (TRUSTED_REF_PATTERN.test(src) && typeof url === "string" && url) {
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
