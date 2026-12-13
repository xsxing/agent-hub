// usePasteAttachment：把输入框里的大段文本粘贴转换成工作区附件（paste-attachments）。
//
// 规则（design.md D2/D5）：
// - 仅处理 `text/plain`；低于阈值（默认 1,000 字符或 20 行）保持默认内联；
// - 超过 64 KiB 时不创建附件，给出可读错误并提示改用文件上传；
// - 没有当前会话时先调用 createAgentSession 预创建会话，再采用它；
// - 附件保存到 `pasted/<session_id>/<内容标题>.md` 或 `.txt`，同名追加序号；
// - 上传成功后只记录附件状态，不把内部路径插入输入框；发送时由 file_refs 携带，
//   并单独构造含 `@path` 的 display_message 供历史卡片渲染。
import { ref, watch } from "vue";
import { listWorkspaceFiles, uploadWorkspaceFiles } from "../api/workspaces";
import { attachmentDisplayName } from "../fileMention";

export const PASTE_THRESHOLD_CHARS = 1000;
export const PASTE_THRESHOLD_LINES = 20;
export const PASTE_MAX_BYTES = 64 * 1024;

// 对用户展示的内容标题：首个 Markdown 标题或首个非空行，清洗后截断。
const TITLE_MAX_CHARS = 40;
const FILENAME_MAX_CHARS = 60;

function cleanTitle(value) {
  const text = String(value || "")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/[*_`~]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  if (!text) return "文档";
  return text.length > TITLE_MAX_CHARS
    ? `${text.slice(0, TITLE_MAX_CHARS).trimEnd()}…`
    : text;
}

/** 从粘贴内容提取一个对用户友好的标题；没有可用文本时回退“文档”。 */
export function attachmentTitle(text) {
  if (typeof text !== "string" || !text.trim()) return "文档";
  for (const line of text.split(/\r\n|\r|\n/)) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const heading = /^#{1,6}\s+(.+?)\s*#*$/.exec(trimmed);
    if (heading) return cleanTitle(heading[1]);
    return cleanTitle(trimmed.replace(/^(?:[-*+>]|\d+\.)\s+/, "").trim());
  }
  return "文档";
}

/** 把标题清洗成工作区文件名（保留中文与空格，去掉路径/控制字符）。 */
export function sanitizeAttachmentName(title) {
  const text = String(title || "")
    .replace(/[\\/:*?"<>|\u0000-\u001f]/g, "_")
    .replace(/\s+/g, " ")
    .replace(/^[.\s]+|[.\s]+$/g, "")
    .trim();
  const safe = text || "文档";
  return safe.length > FILENAME_MAX_CHARS
    ? safe.slice(0, FILENAME_MAX_CHARS).trimEnd()
    : safe;
}

/** 在已有目录条目中生成不冲突的 `<标题>.<扩展名>` / `<标题> (n).<扩展名>`。 */
export function uniqueAttachmentName(entries, title, extension) {
  const base = sanitizeAttachmentName(title);
  const ext = extension === "md" ? "md" : "txt";
  const names = new Set(
    (Array.isArray(entries) ? entries : []).map(entryName).filter(Boolean)
  );
  let candidate = `${base}.${ext}`;
  let index = 2;
  while (names.has(candidate)) {
    candidate = `${base} (${index}).${ext}`;
    index += 1;
  }
  return candidate;
}

/** UTF-8 字节数（浏览器与 Node 都提供 TextEncoder）。 */
function utf8Bytes(text) {
  if (typeof TextEncoder !== "undefined") {
    return new TextEncoder().encode(text).length;
  }
  try {
    return encodeURIComponent(text).replace(/%[0-9A-F]{2}/gi, "x").length;
  } catch {
    return text.length;
  }
}

/** 粘贴文本是否达到转为附件的阈值。 */
export function shouldPasteAsAttachment(text) {
  if (typeof text !== "string" || !text) return false;
  if (text.length >= PASTE_THRESHOLD_CHARS) return true;
  return text.split(/\r\n|\r|\n/).length >= PASTE_THRESHOLD_LINES;
}

/** 简易 Markdown 风格判定：标题、代码块、列表或表格。 */
export function looksLikeMarkdown(text) {
  if (typeof text !== "string" || !text) return false;
  if (/^#{1,6}\s+\S/m.test(text)) return true;
  if (/```|~~~/.test(text)) return true;
  if (/^\s*(?:[-*+]|\d+\.)\s+\S/m.test(text)) return true;
  // 表格：至少有分隔行（|---|:--:|）与一个带竖线的表头/数据行
  if (/^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/m.test(text)) {
    return true;
  }
  return /^\s*\|.+\|/m.test(text);
}

function asText(value) {
  return typeof value === "string" ? value : "";
}

function resolveWorkspaceId(workspaceId) {
  if (typeof workspaceId === "function") return asText(workspaceId());
  if (workspaceId && typeof workspaceId === "object" && "value" in workspaceId) {
    return asText(workspaceId.value);
  }
  return asText(workspaceId);
}

/** 从目录条目中读取文件名（兼容 name / filename / path）。 */
function entryName(entry) {
  if (!entry || typeof entry !== "object") return "";
  if (typeof entry.name === "string" && entry.name) return entry.name;
  if (typeof entry.filename === "string" && entry.filename) return entry.filename;
  if (typeof entry.path === "string" && entry.path) {
    return entry.path.split("/").pop() || "";
  }
  return "";
}

/**
 * @param {object} options
 * @param {string} options.agent agent 名称（"chat" / "resume" / 自定义）
 * @param {string|import("vue").Ref<string>|(() => string)} options.workspaceId
 *   当前工作区 id（预创建会话与上传都使用它）
 * @param {import("vue").Ref<string>} options.sessionId 当前会话 id
 * @param {(sessionId: string) => void} [options.adoptSession]
 *   预创建会话后由 useConversation.adoptSession 接管当前会话
 */
function newDraftSessionId() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  // 测试/旧浏览器兜底：生成 UUID v4 形状的字符串。
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (char) => {
    const value = (Math.random() * 16) | 0;
    const digit = char === "x" ? value : (value & 0x3) | 0x8;
    return digit.toString(16);
  });
}

export function usePasteAttachment({
  agent,
  workspaceId,
  sessionId,
} = {}) {
  const pending = ref(false);
  const error = ref("");
  // 待发送附件：只保存路径与展示标题，不把内部路径写进输入框。
  const attachments = ref([]);
  // 新会话的草稿 id：上传目录 pasted/<draftSessionId>/，首次发送时交给后端建会话。
  const draftSessionId = ref("");
  // 上传代次：reset() 后丢弃在途上传的结果，避免附件落到新会话。
  let generation = 0;

  function clearError() {
    error.value = "";
  }

  function removeAttachment(path) {
    attachments.value = attachments.value.filter((item) => item.path !== path);
  }

  function clearAttachments() {
    attachments.value = [];
  }

  /** 新建会话时彻底丢弃草稿附件、草稿 id 与在途上传结果。 */
  function reset() {
    generation += 1;
    pending.value = false;
    error.value = "";
    attachments.value = [];
    draftSessionId.value = "";
  }

  /** 构造用户消息展示文本：`@path` 标记在前，用户问题在后。 */
  function buildDisplayMessage(text) {
    const markers = attachments.value
      .map((item) => `@"${item.path.replace(/"/g, '\\"')}"`)
      .join(" ");
    const body = typeof text === "string" ? text.trim() : "";
    return [markers, body].filter(Boolean).join(" ");
  }

  // 切换会话时丢弃旧会话的附件与草稿 id，避免路径与当前 session 不匹配。
  if (sessionId && typeof sessionId === "object" && "value" in sessionId) {
    watch(sessionId, (next, previous) => {
      if (next !== previous) {
        attachments.value = [];
        draftSessionId.value = "";
      }
    });
  }

  /**
   * textarea @paste 处理。返回 true 表示事件已被接管（已 preventDefault），
   * 调用方无需再处理；false 表示保持浏览器默认内联粘贴。
   */
  async function handlePaste(event) {
    const clipboard = event && event.clipboardData;
    if (!clipboard || typeof clipboard.getData !== "function") return false;
    const text = clipboard.getData("text/plain");
    if (typeof text !== "string" || !text) return false;
    // 低于阈值：不接管，保持默认内联
    if (!shouldPasteAsAttachment(text)) return false;

    // 大段文本无论成功与否都不再原样进入草稿
    if (typeof event.preventDefault === "function") event.preventDefault();
    if (pending.value) return true;

    error.value = "";

    if (utf8Bytes(text) > PASTE_MAX_BYTES) {
      error.value = "粘贴内容超过 64 KiB，请改用文件上传。";
      return true;
    }

    const gen = generation;
    pending.value = true;
    try {
      const wsId = resolveWorkspaceId(workspaceId);
      if (!wsId) {
        error.value = "工作区尚未加载完成，请稍后重试。";
        return true;
      }
      // 已有会话用 session_id；新会话用草稿 id 作为 pasted/<id>/ 目录，
      // 首次发送时后端用同一个 id 建会话，不会提前留下空会话。
      const sid =
        (sessionId && typeof sessionId.value === "string" && sessionId.value) ||
        (draftSessionId.value || (draftSessionId.value = newDraftSessionId()));

      const directory = `pasted/${sid}`;
      let entries = [];
      try {
        const data = await listWorkspaceFiles(wsId, directory, { sessionId: sid });
        entries = Array.isArray(data)
          ? data
          : (data && (data.entries || data.items)) || [];
      } catch {
        // 目录尚不存在时列表失败是正常的：从 (1) 开始尝试
        entries = [];
      }

      const markdown = looksLikeMarkdown(text);
      const filename = uniqueAttachmentName(
        entries,
        attachmentTitle(text),
        markdown ? "md" : "txt"
      );
      const path = `${directory}/${filename}`;
      const file = new File([text], filename, { type: "text/plain" });
      await uploadWorkspaceFiles(wsId, directory, [file], { sessionId: sid });

      // 上传期间用户可能新建/切换了会话：附件属于旧会话，不再加入当前附件列表。
      if (gen !== generation) return true;
      const current =
        (sessionId && typeof sessionId.value === "string" && sessionId.value) ||
        draftSessionId.value;
      if (current && current !== sid) {
        error.value = "会话已切换，粘贴附件未加入，请重新粘贴。";
        return true;
      }

      if (!attachments.value.some((item) => item.path === path)) {
        attachments.value = [
          ...attachments.value,
          { path, title: attachmentDisplayName(path) },
        ];
      }
      return true;
    } catch (err) {
      error.value =
        err && err.message ? err.message : "粘贴附件上传失败，请稍后重试。";
      return true;
    } finally {
      if (gen === generation) pending.value = false;
    }
  }

  return {
    pending,
    error,
    attachments,
    draftSessionId,
    handlePaste,
    clearError,
    removeAttachment,
    clearAttachments,
    reset,
    buildDisplayMessage,
  };
}
