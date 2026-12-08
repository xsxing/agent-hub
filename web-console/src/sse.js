// SSE（Server-Sent Events）解析：纯 JS，无浏览器依赖，便于 node:test 单测。
//
// 协议要点（只实现后端实际会用到的子集）：
// - 帧以空行分隔（`\n\n`，兼容 `\r\n\r\n` 与 `\r\r`）；
// - 每行 `field: value`，同一帧可有多行 `data:`，按 `\n` 拼接后做一次 JSON.parse；
// - 以 `:` 开头的是注释（如心跳 `: ping`），整行忽略；
// - 没有 `event:` 的帧按 SSE 规范使用默认事件名 `message`；
// - 坏 JSON 不抛异常：返回 data=null 与 parseError，由调用方决定跳过或提示。
//
// 解析器按 chunk 增量喂入，内部保留未闭合的尾巴，因此网络分片落在任意位置都能正确分帧。

/**
 * 解析一个完整的 SSE 帧（不含末尾空行）。
 * @param {string} frame
 * @returns {{event: string, data: any, id: string, raw: string, parseError: Error|null}|null}
 *   没有 data 字段（例如只有注释/心跳）时返回 null。
 */
export function parseSseFrame(frame) {
  const source = typeof frame === "string" ? frame : String(frame ?? "");
  if (!source.trim()) return null;

  let eventName = "";
  let id = "";
  let hasData = false;
  const dataLines = [];

  for (const line of source.split(/\r\n|\n|\r/)) {
    if (!line) continue;
    if (line.startsWith(":")) continue; // 注释/心跳

    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    // SSE 规范：冒号后紧跟的一个空格不属于值
    if (value.startsWith(" ")) value = value.slice(1);

    if (field === "event") {
      eventName = value;
    } else if (field === "data") {
      hasData = true;
      dataLines.push(value);
    } else if (field === "id") {
      id = value;
    }
    // retry 等其余字段当前用不到，直接忽略
  }

  if (!hasData) return null;

  const raw = dataLines.join("\n");
  let data = null;
  let parseError = null;
  if (raw.trim()) {
    try {
      data = JSON.parse(raw);
    } catch (error) {
      // 保留可读错误信息；调用方可以选择跳过该帧，而不是让整条流崩溃
      parseError = new Error(`无法解析 SSE data：${raw.slice(0, 120)}`, {
        cause: error,
      });
    }
  }

  return {
    event: eventName || "message",
    data,
    id,
    raw,
    parseError,
  };
}

/**
 * 增量 SSE 解析器。
 *
 * ```js
 * const parser = new SseParser();
 * for (const event of parser.feed(chunk)) handle(event);
 * for (const event of parser.flush()) handle(event); // 连接结束时处理残留帧
 * ```
 */
export class SseParser {
  constructor() {
    this.buffer = "";
  }

  /**
   * 喂入一段文本，返回本次新解析出的完整帧。
   * @param {string} chunk
   * @returns {Array<{event: string, data: any, id: string, raw: string, parseError: Error|null}>}
   */
  feed(chunk) {
    if (chunk === null || chunk === undefined) return [];
    this.buffer += String(chunk);

    const events = [];
    // 只认真正的空行分隔符，避免把单个 CRLF 当成两个换行
    const separator = /\r\n\r\n|\n\n|\r\r/;
    while (true) {
      const match = separator.exec(this.buffer);
      if (!match) break;
      const frame = this.buffer.slice(0, match.index);
      this.buffer = this.buffer.slice(match.index + match[0].length);
      const event = parseSseFrame(frame);
      if (event) events.push(event);
    }
    return events;
  }

  /** 连接结束时调用：把缓冲区里最后一个没有空行结尾的帧也解析出来。 */
  flush() {
    const frame = this.buffer;
    this.buffer = "";
    const event = parseSseFrame(frame);
    return event ? [event] : [];
  }
}
