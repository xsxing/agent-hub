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

// 代码段（围栏代码块 / 行内代码）：其中的图片语法是示例文本，不参与签名/改写。
const CODE_SEGMENT_PATTERN =
  /(^```[^\n]*\n[\s\S]*?^```[ \t]*$|^~~~[^\n]*\n[\s\S]*?^~~~[ \t]*$|`[^`\n]*`)/gm;

/**
 * 把文本切成代码段 / 非代码段；围栏未闭合时剩余部分按非代码处理。
 * @param {string} text
 * @returns {Array<{text: string, code: boolean}>}
 */
function splitCodeSegments(text) {
  const segments = [];
  let last = 0;
  const pattern = new RegExp(CODE_SEGMENT_PATTERN.source, "gm");
  let match;
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > last) {
      segments.push({ text: text.slice(last, match.index), code: false });
    }
    segments.push({ text: match[0], code: true });
    last = match.index + match[0].length;
  }
  if (last < text.length) segments.push({ text: text.slice(last), code: false });
  if (!segments.length) segments.push({ text, code: false });
  return segments;
}

// 后端签发的资源地址：/api/assets/<token>。
const TRUSTED_SRC_PATTERN = /^\/api\/assets\/(?!\.{1,2}$)[A-Za-z0-9._-]+$/;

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
  for (const segment of splitCodeSegments(text)) {
    if (segment.code) continue;
    IMAGE_REF_PATTERN.lastIndex = 0;
    let match;
    while ((match = IMAGE_REF_PATTERN.exec(segment.text)) !== null) {
      const ref = match[2];
      if (seen.has(ref)) continue;
      seen.add(ref);
      refs.push(ref);
    }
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
  const rewritePlain = (plain) => {
    ANY_IMAGE_PATTERN.lastIndex = 0;
    return plain.replace(ANY_IMAGE_PATTERN, (whole, alt, src) => {
      const url = urls[src];
      // 只有可信引用且拿到签名 URL 才生成 <img>；其余一律降级为 alt 文本，
      // 既保留可读说明，也不把外部 src 交给 marked/DOMPurify。
      if (TRUSTED_REF_PATTERN.test(src) && typeof url === "string" && url) {
        return `![${alt}](${url})`;
      }
      return alt || UNAVAILABLE_IMAGE_TEXT;
    });
  };
  return splitCodeSegments(text)
    .map((segment) => (segment.code ? segment.text : rewritePlain(segment.text)))
    .join("");
}

/**
 * 只保留属于某次 run 的事件；runId 为空时原样返回（调用方决定是否使用）。
 * 用于避免 cursor 初始化失败时把历史里的旧 save_resume 当成当前 run 的结果。
 * @param {Array<object>} events
 * @param {string} runId
 * @returns {Array<object>}
 */
export function eventsForRun(events, runId) {
  const list = Array.isArray(events) ? events : [];
  if (!runId) return list;
  const target = String(runId);
  return list.filter((event) => event && String(event.run_id || "") === target);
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
