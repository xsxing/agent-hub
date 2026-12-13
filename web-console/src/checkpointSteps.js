/**
 * 对话流里的“动作步骤”纯函数：把服务端 checkpoint / tool 消息
 * 映射成工具步骤、审批步骤与回退目标。
 *
 * 审批结果消息由后端写入 `role="tool"` 的消息，格式为：
 *   审批 <tool>：已批准
 *   审批 <tool>：已拒绝（原因：…）
 * 工具步骤来自 `stage="tool_result"` 的 checkpoint；审批步骤的回退点来自
 * 同工具、时间不晚于该消息的 `stage="before_approval"` checkpoint。
 */

const APPROVAL_PATTERN =
  /^\s*审批\s+(.+?)\s*[：:]\s*(已批准|已拒绝)\s*(?:[（(]\s*原因\s*[：:]\s*([\s\S]*?)\s*[)）])?\s*$/;

/**
 * 解析审批结果消息。
 * @param {string} content
 * @returns {{title: string, status: "已批准"|"已拒绝", reason: string}|null}
 */
export function parseApprovalMessage(content) {
  if (typeof content !== "string") return null;
  const match = APPROVAL_PATTERN.exec(content);
  if (!match) return null;
  const title = match[1].trim();
  if (!title) return null;
  return {
    title,
    status: match[2],
    reason: (match[3] || "").trim(),
  };
}

/**
 * 找到审批消息对应的 `before_approval` checkpoint。
 *
 * 规则：label 为 `审批 <tool>`；在 `created_at` 不晚于消息时间的候选里取最新。
 * 时间戳缺失（消息或所有候选都没有有效时间）时退回“匹配项中按顺序最后一个”。
 *
 * @param {{content?: string, created_at?: string}} message
 * @param {Array<object>} checkpoints
 * @returns {object|null}
 */
export function matchApprovalCheckpoint(message, checkpoints) {
  const parsed = parseApprovalMessage(message && message.content);
  if (!parsed) return null;
  const expectedLabel = `审批 ${parsed.title}`;
  const matching = (Array.isArray(checkpoints) ? checkpoints : []).filter(
    (checkpoint) =>
      checkpoint &&
      checkpoint.stage === "before_approval" &&
      normalizeLabel(checkpoint.label) === expectedLabel
  );
  if (!matching.length) return null;

  const messageTime = parseTime(message && message.created_at);
  if (messageTime == null) return matching[matching.length - 1];

  let best = null;
  let bestTime = -Infinity;
  let sawTime = false;
  for (const checkpoint of matching) {
    const time = parseTime(checkpoint.created_at);
    if (time == null) continue;
    sawTime = true;
    if (time <= messageTime && time >= bestTime) {
      best = checkpoint;
      bestTime = time;
    }
  }
  if (!sawTime) return matching[matching.length - 1];
  return best;
}

/**
 * 某条消息之后的工具步骤：`stage="tool_result"` 且 `message_id` 匹配的
 * checkpoint，保持服务端顺序。
 *
 * @param {Array<object>} checkpoints
 * @param {number|string|null|undefined} messageId
 * @returns {object[]}
 */
export function toolStepsForMessage(checkpoints, messageId) {
  const id = toNumber(messageId);
  if (id == null) return [];
  return (Array.isArray(checkpoints) ? checkpoints : []).filter(
    (checkpoint) =>
      checkpoint &&
      checkpoint.stage === "tool_result" &&
      toNumber(checkpoint.message_id) === id
  );
}

/**
 * 读取工具步骤的信任等级与来源。
 *
 * 后端把工具结果 checkpoint 的 `{tool, trust, source}` 写入 `checkpoint.state`；
 * 旧 checkpoint 没有 `state` 或字段缺失时返回空字符串，界面据此不显示徽标
 * （design.md D8：缺失字段按 unknown 容错）。
 *
 * @param {object|null|undefined} checkpoint
 * @returns {{trust: string, source: string}}
 */
export function toolStepMeta(checkpoint) {
  const state =
    checkpoint && checkpoint.state && typeof checkpoint.state === "object"
      ? checkpoint.state
      : {};
  const trust =
    typeof checkpoint?.trust === "string"
      ? checkpoint.trust
      : typeof state.trust === "string"
        ? state.trust
        : "";
  const source =
    typeof checkpoint?.source === "string"
      ? checkpoint.source
      : typeof state.source === "string"
        ? state.source
        : "";
  return { trust, source };
}

/**
 * 无法归属到当前消息的工具步骤：`stage="tool_result"` 且 `message_id`
 * 为空或不在已知消息 id 集合里，保持服务端顺序。
 *
 * @param {Array<object>} checkpoints
 * @param {Iterable<number|string>} messageIds
 * @returns {object[]}
 */
export function trailingToolSteps(checkpoints, messageIds) {
  const known = new Set();
  if (messageIds && typeof messageIds[Symbol.iterator] === "function") {
    for (const id of messageIds) {
      const numeric = toNumber(id);
      if (numeric != null) known.add(numeric);
    }
  }
  return (Array.isArray(checkpoints) ? checkpoints : []).filter((checkpoint) => {
    if (!checkpoint || checkpoint.stage !== "tool_result") return false;
    const id = toNumber(checkpoint.message_id);
    return id == null || !known.has(id);
  });
}

function normalizeLabel(label) {
  return typeof label === "string" ? label.trim() : "";
}

function parseTime(value) {
  if (!value) return null;
  if (value instanceof Date) {
    const time = value.getTime();
    return Number.isFinite(time) ? time : null;
  }
  const time = Date.parse(value);
  return Number.isNaN(time) ? null : time;
}

function toNumber(value) {
  if (value === null || value === undefined || value === "") return null;
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}
