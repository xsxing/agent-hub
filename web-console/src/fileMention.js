// 输入框 `@` 文件引用的纯函数（design.md D4）。
//
// 约定：
// - `@` 只有在行首或空白之后才算引用起点，避免把邮箱（a@b.com）误判为引用；
// - `@` 与光标之间不能有空白，输入空白即结束本次补全；
// - 含空白的路径用 `@"path with spaces"` 表示（与 extract 的引号语法一致）。
//
// 这些函数不依赖 Vue / DOM，便于单测与在聊天、简历两个页面复用。

/** 把任意输入归一化为字符串。 */
function asText(value) {
  return typeof value === "string" ? value : "";
}

function clamp(value, max, fallback = 0) {
  const n = Number.isInteger(value) ? value : fallback;
  return Math.max(0, Math.min(n, max));
}

/**
 * 扫描文本中的文件引用 token。
 * - `@"path with spaces"` → quoted，path 不含引号；
 * - `@path/to/file` → 到下一个空白为止。
 *
 * @param {string} value
 * @returns {Array<{start:number,end:number,path:string,text:string,quoted:boolean}>}
 */
function scanMentions(value) {
  const text = asText(value);
  if (!text) return [];

  // (^|\s) 保证 `@` 前是行首或空白；引用内容要么是带引号的路径，要么是不含
  // 空白/引号的一段文本。未闭合的引号不当作引用，避免半截 token 干扰渲染。
  const pattern = /(^|\s)@(?:"([^"]*)"|([^\s"]+))/g;
  const mentions = [];
  let match;
  while ((match = pattern.exec(text)) !== null) {
    const prefix = match[1] || "";
    const start = match.index + prefix.length;
    const path = match[2] !== undefined ? match[2] : match[3];
    if (path === undefined || path === "") continue;
    // `@session:<id>` 是会话引用，不是文件路径。
    if (path.startsWith("session:")) continue;
    mentions.push({
      start,
      end: match.index + match[0].length,
      path,
      text: text.slice(start, match.index + match[0].length),
      quoted: match[2] !== undefined,
    });
  }
  return mentions;
}

/**
 * 扫描消息中的会话引用 token：`@session:<id>`，`@` 前必须是行首或空白。
 * @param {string} value
 * @returns {Array<{start:number,end:number,id:string,text:string}>}
 */
export function scanSessionMentions(value) {
  const text = asText(value);
  if (!text) return [];
  const pattern = /(^|\s)@session:([A-Za-z0-9-]+)/g;
  const mentions = [];
  let match;
  while ((match = pattern.exec(text)) !== null) {
    const prefix = match[1] || "";
    const start = match.index + prefix.length;
    const end = match.index + match[0].length;
    mentions.push({
      start,
      end,
      id: match[2],
      text: text.slice(start, end),
    });
  }
  return mentions;
}

/**
 * 从光标处向前识别一个正在输入的 `@query`。
 *
 * @param {string} value 输入框当前文本
 * @param {number} [cursor] 光标位置（默认文本末尾）
 * @returns {{start:number,end:number,query:string}|null}
 */
export function findMention(value, cursor) {
  const text = asText(value);
  const pos = clamp(cursor, text.length, text.length);
  if (pos <= 0) return null;

  // 找光标前最后一个 `@`。
  const at = text.lastIndexOf("@", pos - 1);
  if (at < 0) return null;

  // `@` 前必须是行首或空白，排除邮箱（a@b.com）。
  if (at > 0 && !/\s/.test(text[at - 1])) return null;

  // `@` 与光标之间不能有空白（含换行）。
  const query = text.slice(at + 1, pos);
  if (/\s/.test(query)) return null;

  return { start: at, end: pos, query };
}

/**
 * 用选中的文件路径替换引用范围。
 * 路径含空白时插入 `@"path with spaces" `，否则插入 `@path `。
 *
 * @param {string} value 输入框当前文本
 * @param {{start:number,end:number}} range findMention 返回的范围
 * @param {string} path 工作区相对路径
 * @returns {{value:string,cursor:number}} 新文本与插入后的光标位置
 */
export function insertMention(value, range, path) {
  const text = asText(value);
  const target = typeof path === "string" ? path : "";
  if (!target) return { value: text, cursor: text.length };

  const rawStart = Number.isInteger(range && range.start)
    ? range.start
    : text.length;
  const rawEnd = Number.isInteger(range && range.end)
    ? range.end
    : rawStart;
  const start = clamp(rawStart, text.length);
  const end = clamp(rawEnd, text.length, start);
  const safeStart = Math.min(start, end);
  const safeEnd = Math.max(start, end);

  const token = /\s/.test(target) ? `@"${target}" ` : `@${target} `;
  const next = text.slice(0, safeStart) + token + text.slice(safeEnd);
  return { value: next, cursor: safeStart + token.length };
}

/**
 * 提取消息中的文件引用（后端 `file_refs` 使用），去重且保持首次出现顺序。
 *
 * @param {string} value
 * @returns {string[]}
 */
export function extractFileRefs(value) {
  const seen = new Set();
  const refs = [];
  for (const mention of scanMentions(value)) {
    if (seen.has(mention.path)) continue;
    seen.add(mention.path);
    refs.push(mention.path);
  }
  return refs;
}

/**
 * 提取消息中的会话引用 id，去重且保持首次出现顺序。
 * @param {string} value
 * @returns {string[]}
 */
export function extractSessionRefs(value) {
  const seen = new Set();
  const refs = [];
  for (const mention of scanSessionMentions(value)) {
    if (seen.has(mention.id)) continue;
    seen.add(mention.id);
    refs.push(mention.id);
  }
  return refs;
}

/** 粘贴附件目录前缀：`pasted/<session_id>/...`（design.md D2）。 */
export const PASTED_DIR = "pasted";

/** 路径是否属于粘贴附件（顶层 `pasted/` 目录）。 */
export function isPastedRef(path) {
  return (
    typeof path === "string" &&
    (path === PASTED_DIR || path.startsWith(`${PASTED_DIR}/`))
  );
}

/**
 * 从 `pasted/<session_id>/...` 中取出会话 id；不是粘贴附件时返回空串。
 * @param {string} path
 * @returns {string}
 */
export function pastedSessionId(path) {
  if (typeof path !== "string") return "";
  const match = /^pasted\/([^/]+)\//.exec(path);
  return match ? match[1] : "";
}

/**
 * 附件卡片显示的短名称：去掉目录与最后一个扩展名。
 * `pasted/s-1/粘贴的 Markdown (1).md` → `粘贴的 Markdown (1)`
 * @param {string} path
 * @returns {string}
 */
export function attachmentDisplayName(path) {
  const text = typeof path === "string" ? path : "";
  const base = text.split("/").pop() || text;
  return base.replace(/\.[^./]+$/, "") || base;
}

/**
 * 把消息拆成纯文本与文件引用片段，供消息气泡渲染 chip。
 *
 * @param {string} value
 * @returns {Array<{type:"text",text:string}|{type:"file",path:string,text:string}>}
 */
export function splitMentionSegments(value) {
  const text = asText(value);
  const mentions = scanMentions(text);
  if (mentions.length === 0) {
    return text ? [{ type: "text", text }] : [];
  }

  const segments = [];
  let cursor = 0;
  for (const mention of mentions) {
    if (mention.start > cursor) {
      segments.push({ type: "text", text: text.slice(cursor, mention.start) });
    }
    segments.push({
      type: "file",
      path: mention.path,
      text: mention.text,
    });
    cursor = mention.end;
  }
  if (cursor < text.length) {
    segments.push({ type: "text", text: text.slice(cursor) });
  }
  return segments;
}
