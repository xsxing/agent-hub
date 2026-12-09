// useFileMention：把 fileMention.js 的纯函数接到 Vue 的 ref 上（design.md D4）。
//
// 两个对话页共用同一套交互：
// - 输入触发 handleInput(event)：从 textarea 的 value / selectionStart 识别 `@query`，
//   维护 pickerOpen / pickerQuery；
// - 选择文件 selectFile(path)：把引用插回草稿、关闭 picker，并在 nextTick 后恢复光标；
// - 发送前 extractRefs(value) 提取去重后的相对路径，交给 `file_refs`。
import { nextTick, ref } from "vue";
import {
  extractFileRefs,
  findMention,
  insertMention,
} from "./fileMention";

function asText(value) {
  return typeof value === "string" ? value : "";
}

/** textarea 既支持传模板 ref，也支持直接传 DOM 元素。 */
function resolveTextarea(textarea) {
  if (!textarea) return null;
  if (typeof textarea.focus === "function") return textarea;
  const element = textarea.value;
  return element && typeof element.focus === "function" ? element : null;
}

/**
 * @param {object} options
 * @param {import("vue").Ref<string>} options.draft 输入框草稿
 * @param {import("vue").Ref<HTMLTextAreaElement|null>|HTMLTextAreaElement} [options.textarea]
 *   输入框 ref（选择文件后聚焦并恢复光标）
 */
export function useFileMention({ draft, textarea } = {}) {
  const pickerOpen = ref(false);
  const pickerQuery = ref("");
  const range = ref(null);

  function closePicker() {
    pickerOpen.value = false;
    pickerQuery.value = "";
    range.value = null;
  }

  /**
   * textarea @input 处理：根据事件里的当前值与光标位置更新 picker 状态。
   * 返回识别到的 mention（没有则 null），便于调用方扩展。
   */
  function handleInput(event) {
    const target = event && event.target;
    const value =
      target && typeof target.value === "string"
        ? target.value
        : asText(draft && draft.value);
    const cursor =
      target && Number.isInteger(target.selectionStart)
        ? target.selectionStart
        : value.length;
    const mention = findMention(value, cursor);
    if (!mention) {
      closePicker();
      return null;
    }
    pickerOpen.value = true;
    pickerQuery.value = mention.query;
    range.value = mention;
    return mention;
  }

  /**
   * 选中文件：把当前 `@query` 替换为 `@path `（含空白路径自动加引号），
   * 关闭 picker 并在 nextTick 后把光标放到插入内容之后。
   */
  async function selectFile(path) {
    if (typeof path !== "string" || !path) return null;
    const value = asText(draft && draft.value);
    const target = range.value || { start: value.length, end: value.length };
    const result = insertMention(value, target, path);
    if (draft && typeof draft === "object" && "value" in draft) {
      draft.value = result.value;
    }
    closePicker();
    await nextTick();
    const element = resolveTextarea(textarea);
    if (element) {
      element.focus();
      element.setSelectionRange(result.cursor, result.cursor);
    }
    return result;
  }

  /**
   * 选中会话：把当前 `@query` 替换为 `@session:<id> `，关闭 picker 并恢复光标。
   * @param {{sessionId?: string, session_id?: string, id?: string}} session
   */
  async function selectSession(session) {
    const id =
      session &&
      (session.sessionId || session.session_id || session.id || "");
    if (typeof id !== "string" || !id) return null;
    const value = asText(draft && draft.value);
    const target = range.value || { start: value.length, end: value.length };
    const result = insertMention(value, target, `session:${id}`);
    if (draft && typeof draft === "object" && "value" in draft) {
      draft.value = result.value;
    }
    closePicker();
    await nextTick();
    const element = resolveTextarea(textarea);
    if (element) {
      element.focus();
      element.setSelectionRange(result.cursor, result.cursor);
    }
    return result;
  }

  /** 发送前提取引用；不传 value 时使用当前草稿。 */
  function extractRefs(value) {
    const source =
      typeof value === "string"
        ? value
        : asText(draft && draft.value);
    return extractFileRefs(source);
  }

  return {
    pickerOpen,
    pickerQuery,
    range,
    handleInput,
    selectFile,
    selectSession,
    closePicker,
    extractRefs,
  };
}
