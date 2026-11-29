// 两个页面共享的对话逻辑：恢复历史、发送、stale session_id 单次重试
//
// - session_id 持久化在 localStorage（聊天页 `agent_runtime_chat_session`，简历页 `agent_runtime_resume_session`）；
// - 存储里的 id 可能已失效（后端重启 / 属于别的用户）：
//   - 拉历史 404 → 清 key、保持空会话（页面可用）；
//   - 发送 404 → 清 key、清界面历史，把同一条消息不带 session_id 重发一次（仅一次，不循环）。
// - 代次（generation）防竞态：clear()/startNew() 会 +1。restore/send 的每个 await
//   之后如果代次已变，说明用户在此期间清空/重开了会话——迟到的响应一律丢弃，
//   不写 messages、不写回 localStorage。
import { ref } from "vue";
import { ApiError } from "../api";

/**
 * @param {object} options
 * @param {string} options.storageKey localStorage 里的会话 key
 * @param {(sessionId: string, message: string) => Promise<{session_id: string, reply: string, suggested_actions?: Array<{action: string, label: string, message: string}>}>} options.send
 * @param {(sessionId: string) => Promise<Array<{role: string, content: string}>>} options.fetchMessages
 */
export function useConversation({ storageKey, send, fetchMessages }) {
  const messages = ref([]); // [{role, content, created_at?}]
  const sessionId = ref("");
  const loading = ref(false); // 恢复历史中
  const sending = ref(false); // 消息发送中
  const errorMessage = ref("");
  // 最近一条 assistant 回复附带的建议动作（形状不符一律视为无建议）
  const suggestedActions = ref([]);

  // 会话代次：每次清空 +1；异步操作在 await 后核对，代次变了就丢弃结果
  let generation = 0;

  function readStoredId() {
    try {
      return window.localStorage.getItem(storageKey) || "";
    } catch {
      return "";
    }
  }

  function storeId(id) {
    try {
      if (id) window.localStorage.setItem(storageKey, id);
      else window.localStorage.removeItem(storageKey);
    } catch {
      // localStorage 不可用时只保留内存态
    }
  }

  function clear() {
    generation += 1;
    messages.value = [];
    sessionId.value = "";
    errorMessage.value = "";
    suggestedActions.value = [];
    storeId("");
  }

  /** 建议动作形状防御：不是非空数组或元素缺 label/message → [] */
  function normalizeActions(raw) {
    if (!Array.isArray(raw)) return [];
    return raw.filter(
      (a) => a && typeof a === "object" && a.label && a.message
    );
  }

  /** 归一化 404 判断（ApiError.status === 404，兼容 code === "not_found"） */
  function isNotFound(error) {
    return error instanceof ApiError && error.status === 404;
  }

  /**
   * 挂载时恢复历史。失败（含 404）时清空会话，页面保持可用。
   * 期间发生 clear()/startNew() 的话，迟到的历史直接丢弃。
   */
  async function restore() {
    const gen = generation;
    const stored = readStoredId();
    if (!stored) return;
    loading.value = true;
    try {
      const history = await fetchMessages(stored);
      if (gen !== generation) return; // 期间被清空/重开：丢弃迟到结果
      if (Array.isArray(history) && history.length > 0) {
        sessionId.value = stored;
        messages.value = history.map((m) => ({
          role: m && m.role === "assistant" ? "assistant" : "user",
          content: typeof (m && m.content) === "string" ? m.content : "",
          created_at: m && m.created_at,
        }));
      } else {
        // 空历史：也视为有效会话，后续发送带上该 id
        sessionId.value = stored;
      }
    } catch (error) {
      if (gen !== generation) return; // 同上
      // 历史恢复失败不阻塞页面：清掉可能失效的 key，从空会话开始
      if (isNotFound(error)) {
        storeId("");
      }
      // 其他错误（网络等）保留 key，但同样空会话可用
    } finally {
      // loading 必须复位（clear() 不动 loading，不复位会永久显示"加载中"）；
      // 界面内容由上面的代次检查负责不被污染
      loading.value = false;
    }
  }

  /**
   * 发送一条消息。stale id（404）时清 key 清历史，不带 session_id 重试一次。
   * 期间发生用户侧 clear()/startNew() 的话，迟到的响应直接丢弃（不写界面、不写存储）。
   * 内部 404 恢复的 clear() 属于本条消息自己的处理流程：重试令牌（retryToken）
   * 在 clear() 后重新签发，使后续守卫区分"我自己清的"（继续）与"用户清的"（丢弃）。
   * @param {string} text
   */
  async function sendUserMessage(text) {
    const trimmed = text.trim();
    if (!trimmed || sending.value) return;
    let gen = generation;
    errorMessage.value = "";
    sending.value = true;
    messages.value.push({ role: "user", content: trimmed });
    try {
      let data;
      try {
        data = await send(sessionId.value, trimmed);
      } catch (error) {
        if (gen !== generation) return; // 期间被用户清空：丢弃
        if (!isNotFound(error) || !sessionId.value) throw error;
        // 存储的会话已失效：清 key、清界面，重试一次（不带 session_id）。
        // 这是本条消息自己的恢复动作——重新捕获代次，让重试不被自己的 clear() 拦下。
        clear();
        gen = generation;
        messages.value.push({ role: "user", content: trimmed });
        data = await send("", trimmed);
      }
      if (gen !== generation) return; // 迟到的响应：丢弃，不写界面与存储
      sessionId.value = data.session_id;
      storeId(data.session_id);
      messages.value.push({ role: "assistant", content: data.reply });
      suggestedActions.value = normalizeActions(data.suggested_actions);
    } catch (error) {
      if (gen !== generation) return; // 期间被用户清空：错误也一并丢弃
      // 发送失败：把乐观插入的用户气泡撤掉，错误就地展示
      if (messages.value.length > 0 && messages.value[messages.value.length - 1].role === "user") {
        messages.value.pop();
      }
      errorMessage.value = error && error.message ? error.message : "发送失败，请稍后重试";
      suggestedActions.value = [];
    } finally {
      // 解除发送锁：即使期间被清空也要复位，避免 sending 永久卡住
      sending.value = false;
    }
  }

  /** "新建会话"：清存储与界面（并使进行中的发送/恢复结果作废） */
  function startNew() {
    clear();
  }

  return {
    messages,
    sessionId,
    loading,
    sending,
    suggestedActions,
    errorMessage,
    restore,
    sendUserMessage,
    startNew,
  };
}
