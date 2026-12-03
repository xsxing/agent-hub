// 简历照片关联用的事件分页工具（纯函数，无 DOM / Vue 依赖）。
//
// 后端 /api/agents/<agent>/chat/<sid>/events 按 id 升序返回，limit 最大 500。
// 一次只取一页会把长会话里的旧 save_resume 当成当前 run 的结果，进而把
// pending 照片写到错误简历；这里按页拉到最后一页再交给调用方扫描。

/** 后端单页上限（agent-runtime app.py 的 limit le=500）。 */
export const EVENTS_PAGE_LIMIT = 500;

/**
 * 从 afterId 起分页拉取事件，直到某页不足 pageLimit、空页或 id 不再推进。
 * 每次 await 后调用 isStale()；会话已切换时返回 null，调用方丢弃整个结果。
 *
 * @param {{
 *   fetchPage: (cursor: number, limit: number) => Promise<Array>,
 *   isStale: () => boolean,
 *   afterId?: number,
 *   pageLimit?: number,
 * }} options
 * @returns {Promise<Array|null>}
 */
export async function fetchAllEvents({
  fetchPage,
  isStale,
  afterId = 0,
  pageLimit = EVENTS_PAGE_LIMIT,
}) {
  const all = [];
  let cursor = afterId;
  for (;;) {
    const page = await fetchPage(cursor, pageLimit);
    if (isStale()) return null;
    if (!Array.isArray(page) || page.length === 0) break;
    all.push(...page);
    const lastId = Number(page[page.length - 1] && page[page.length - 1].id);
    if (!Number.isFinite(lastId) || lastId <= cursor) break;
    cursor = lastId;
    if (page.length < pageLimit) break;
  }
  return all;
}

/**
 * 返回事件里最大的 id（不低于 floor）。用于推进增量游标。
 *
 * @param {Array} events
 * @param {number} floor
 * @returns {number}
 */
export function maxEventId(events, floor = 0) {
  let max = Number.isFinite(floor) ? floor : 0;
  for (const event of Array.isArray(events) ? events : []) {
    const id = Number(event && event.id);
    if (Number.isFinite(id) && id > max) max = id;
  }
  return max;
}

/**
 * 在文本的选区位置插入 snippet（有选区时替换选区）；start/end 非法时追加到末尾。
 *
 * @param {string} text
 * @param {number|null} start
 * @param {number|null} end
 * @param {string} snippet
 * @returns {{text: string, cursor: number}}
 */
export function insertAtSelection(text, start, end, snippet) {
  const base = typeof text === "string" ? text : "";
  const valid =
    Number.isInteger(start) &&
    Number.isInteger(end) &&
    start >= 0 &&
    end >= start &&
    end <= base.length;
  if (!valid) {
    const prefix = base ? `${base}\n` : "";
    return { text: `${prefix}${snippet}`, cursor: prefix.length + snippet.length };
  }
  return {
    text: `${base.slice(0, start)}${snippet}${base.slice(end)}`,
    cursor: start + snippet.length,
  };
}
