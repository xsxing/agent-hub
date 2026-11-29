// 从对话消息中提取简历 Markdown 的纯函数（无 Vue、无 DOM 依赖，便于 Node 直接验证）。
//
// 规则（按顺序）：
// 1. 取"最新"一条包含 ```markdown 围栏代码块的 assistant 消息，返回该块内容；
// 2. 否则在"最新"一条含有以 `# ` 开头行的 assistant 消息中，
//    从该行取到消息末尾（若消息里还有围栏闭合记号则在其前截断）；
// 3. 都没有则返回 ""。

/**
 * @typedef {{role: string, content: string}} ChatMessage
 */

/** 匹配 ```markdown 围栏的开头（允许 fence 前有空格、语言标记前后有空格） */
const FENCE_OPEN = /^[ \t]*```[ \t]*markdown[ \t]*\r?\n?/i;
/** 匹配任意围栏的闭合（或再开）记号 */
const FENCE_MARK = /^[ \t]*```/;

/**
 * 从单条消息中提取 ```markdown 围栏块内容；没有则返回 null。
 * 取第一个 markdown 围栏块（即 LLM 通常输出的"最终简历"块）。
 * @param {string} content
 * @returns {string|null}
 */
function extractFencedMarkdown(content) {
  if (typeof content !== "string") return null;
  const lines = content.split(/\r?\n/);
  for (let i = 0; i < lines.length; i += 1) {
    if (!FENCE_OPEN.test(lines[i])) continue;
    const body = [];
    let closed = false;
    for (let j = i + 1; j < lines.length; j += 1) {
      if (FENCE_MARK.test(lines[j])) {
        closed = true;
        break;
      }
      body.push(lines[j]);
    }
    const text = body.join("\n");
    // 空块不算提取成功，继续找后面的围栏
    if (text.trim()) return text;
    if (closed) continue;
    // 围栏未闭合：把开头之后的所有内容都当作块内容
    return text;
  }
  return null;
}

/**
 * 从单条消息中提取 `# ` 起头的正文段落（该行到消息末尾，
 * 遇到围栏记号则截断）；没有则返回 null。
 * @param {string} content
 * @returns {string|null}
 */
function extractHashParagraph(content) {
  if (typeof content !== "string") return null;
  const lines = content.split(/\r?\n/);
  for (let i = 0; i < lines.length; i += 1) {
    if (!/^# /.test(lines[i])) continue;
    const body = [lines[i]];
    for (let j = i + 1; j < lines.length; j += 1) {
      if (FENCE_MARK.test(lines[j])) break;
      body.push(lines[j]);
    }
    return body.join("\n").trim();
  }
  return null;
}

/**
 * 从对话消息列表中提取简历 Markdown。
 * @param {ChatMessage[]} messages 按时间顺序的消息（role: "user"|"assistant"）
 * @returns {string} 提取到的 Markdown；没有则 ""
 */
export function extractResumeMarkdown(messages) {
  if (!Array.isArray(messages)) return "";
  const assistants = messages.filter(
    (m) => m && m.role === "assistant" && typeof m.content === "string"
  );
  // 最新 → 最旧倒序找
  for (let i = assistants.length - 1; i >= 0; i -= 1) {
    const fenced = extractFencedMarkdown(assistants[i].content);
    if (fenced !== null) return fenced;
  }
  for (let i = assistants.length - 1; i >= 0; i -= 1) {
    const hash = extractHashParagraph(assistants[i].content);
    if (hash !== null) return hash;
  }
  return "";
}
