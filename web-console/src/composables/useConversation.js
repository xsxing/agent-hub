// 三个对话页共享的对话逻辑：恢复历史、发送、审批恢复、checkpoint、上下文状态。
//
// 聊天响应统一为 run 结果（design.md D6）：
// - `status=completed`        → 写入 assistant 消息、刷新 checkpoint/上下文；
// - `status=requires_approval`→ 保留用户消息、展示审批卡片、不写 assistant 消息；
// - 审批决策返回同一结构，可完成或继续进入下一次审批。
//
// - session_id 由页面通过 ?session= 恢复（工作区壳层负责），组件内不再读写
//   localStorage 里的旧会话 id。
// - 存储里的 id 可能已失效：拉历史 404 → 清空会话；发送 404 → 清界面，把同一条
//   消息不带 session_id 重发一次（仅一次）。
// - 代次（generation）防竞态：clear()/startNew() 会 +1。loadSession/send/审批/回退的
//   每个 await 之后如果代次已变，说明用户在此期间清空/切换了会话——迟到响应一律丢弃。
// - 页面刷新后通过 GET .../approvals?status=pending 恢复待审批卡片。
import { computed, ref } from "vue";
import { ApiError } from "../api";
import {
  compactAgentContext,
  createCheckpoint as createAgentCheckpoint,
  decideApproval,
  getAgentContext,
  listApprovals,
  listCheckpoints as listAgentCheckpoints,
  restoreCheckpoint as restoreAgentCheckpoint,
} from "../api/agent";

/**
 * @param {object} options
 * @param {string} options.agent agent 名称（"chat" / "resume" / 自定义 agent）
 * @param {(sessionId: string, message: string) => Promise<object>} options.send
 *   返回统一 run 结果（completed / requires_approval）
 * @param {(sessionId: string) => Promise<Array<{role: string, content: string}>>} options.fetchMessages
 */
export function useConversation({ agent, send, fetchMessages }) {
  const messages = ref([]); // [{role, content, created_at?}]
  const sessionId = ref("");
  const loading = ref(false); // 恢复历史中
  const sending = ref(false); // 消息发送中
  const deciding = ref(false); // 审批决策提交中
  const errorMessage = ref("");
  // 最近一条 assistant 回复附带的建议动作（形状不符一律视为无建议）
  const suggestedActions = ref([]);

  // 待审批项：null 或 {id, tool, arguments_summary, expires_at}
  const pendingApproval = ref(null);

  // checkpoint 时间线
  const checkpoints = ref([]);
  const checkpointsLoading = ref(false);
  const checkpointCreating = ref(false);
  const restoringCheckpointId = ref("");

  // 上下文占用 / 摘要
  const context = ref(null);
  const contextLoading = ref(false);
  const compacting = ref(false);

  // 输入区整体忙碌：发送中或审批处理中都不应再发消息
  const busy = computed(() => sending.value || deciding.value);

  // 会话代次：每次清空 +1；异步操作在 await 后核对，代次变了就丢弃结果
  let generation = 0;

  function clearSideState() {
    pendingApproval.value = null;
    checkpoints.value = [];
    checkpointsLoading.value = false;
    checkpointCreating.value = false;
    restoringCheckpointId.value = "";
    context.value = null;
    contextLoading.value = false;
    compacting.value = false;
  }

  function clear() {
    generation += 1;
    messages.value = [];
    sessionId.value = "";
    errorMessage.value = "";
    suggestedActions.value = [];
    clearSideState();
  }

  /** 建议动作形状防御：不是非空数组或元素缺 label/message → [] */
  function normalizeActions(raw) {
    if (!Array.isArray(raw)) return [];
    return raw.filter((a) => a && typeof a === "object" && a.label && a.message);
  }

  /** 归一化 404 判断（ApiError.status === 404，兼容 code === "not_found"） */
  function isNotFound(error) {
    return error instanceof ApiError && error.status === 404;
  }

  function errorText(error, fallback) {
    return error && error.message ? error.message : fallback;
  }

  function mapHistory(history) {
    return (Array.isArray(history) ? history : []).map((m) => ({
      role: m && m.role === "assistant" ? "assistant" : "user",
      content: typeof (m && m.content) === "string" ? m.content : "",
      created_at: m && m.created_at,
    }));
  }

  // —— 统一 run 结果处理 ——

  function normalizeApproval(raw) {
    if (!raw || typeof raw !== "object") return null;
    const id = raw.id || raw.approval_id;
    if (!id) return null;
    // 聊天响应契约为 arguments_summary；兼容审批存储直接返回的 arguments 字段。
    let summary = raw.arguments_summary;
    if (summary === null || summary === undefined) summary = raw.arguments;
    if (summary && typeof summary === "object") summary = JSON.stringify(summary);
    return {
      id: String(id),
      tool: typeof raw.tool === "string" ? raw.tool : "",
      arguments_summary:
        typeof summary === "string" && summary ? summary : "",
      expires_at: raw.expires_at || "",
      run_id: raw.run_id || "",
    };
  }

  /**
   * 应用一次统一的 run 结果。
   * @returns {"completed"|"requires_approval"}
   */
  function applyRunResult(data) {
    if (!data || typeof data !== "object") {
      throw new Error("响应格式异常");
    }
    if (typeof data.session_id === "string" && data.session_id) {
      sessionId.value = data.session_id;
    }
    const status = data.status;
    if (status === "requires_approval") {
      const approval = normalizeApproval(data.approval);
      if (!approval) throw new Error("审批信息缺失");
      pendingApproval.value = approval;
      suggestedActions.value = [];
      return "requires_approval";
    }
    if (status === "completed") {
      pendingApproval.value = null;
      if (typeof data.reply === "string") {
        messages.value.push({ role: "assistant", content: data.reply });
      }
      suggestedActions.value = normalizeActions(data.suggested_actions);
      return "completed";
    }
    // 后端已统一返回 status，这里不再兼容旧 {session_id, reply} 形状。
    throw new Error(`未知的运行状态：${status || "缺失"}`);
  }

  // —— checkpoint / context / 待审批项加载 ——

  function normalizeCheckpoints(data) {
    const raw = Array.isArray(data)
      ? data
      : data && Array.isArray(data.checkpoints)
        ? data.checkpoints
        : data && Array.isArray(data.items)
          ? data.items
          : [];
    return raw
      .map((item) => {
        if (!item || typeof item !== "object") return null;
        const id = item.id || item.checkpoint_id;
        if (!id) return null;
        let kind = item.kind || item.type;
        if (!kind && item.is_manual != null) kind = item.is_manual ? "manual" : "auto";
        return {
          id: String(id),
          kind: kind === "manual" ? "manual" : "auto",
          label: typeof item.label === "string" ? item.label : "",
          created_at: item.created_at || item.created || "",
          restorable:
            item.restorable !== false && item.can_restore !== false,
        };
      })
      .filter(Boolean);
  }

  function num(value) {
    if (value === null || value === undefined || value === "") return null;
    const n = typeof value === "number" ? value : Number(value);
    return Number.isFinite(n) ? n : null;
  }

  function normalizeContext(data) {
    if (!data || typeof data !== "object") return null;
    const contextWindow = num(data.context_window);
    const thresholdTokens = num(
      data.threshold_tokens ?? data.threshold ?? data.trigger_threshold
    );
    const usedTokens = num(
      data.estimated_tokens ??
        data.context_tokens ??
        data.used_tokens ??
        data.current_tokens
    );
    let ratio = num(data.ratio ?? data.usage_ratio ?? data.percent);
    if (ratio != null && ratio > 1.5) ratio /= 100; // 后端若给 0-100 百分比
    if (ratio == null && contextWindow && usedTokens != null) {
      ratio = usedTokens / contextWindow;
    }
    return {
      contextWindow,
      thresholdTokens,
      usedTokens,
      ratio,
      summary: data.summary ?? data.active_summary ?? null,
      summaryVersion: data.summary_version ?? null,
      coveredUntil: data.covered_until ?? data.summary_covers_until ?? null,
      lastPromptTokens: num(data.last_prompt_tokens),
      canCompact: data.can_compact !== false,
    };
  }

  function normalizeApprovals(data) {
    const raw = Array.isArray(data)
      ? data
      : data && Array.isArray(data.approvals)
        ? data.approvals
        : data && Array.isArray(data.items)
          ? data.items
          : [];
    return raw.map(normalizeApproval).filter(Boolean);
  }

  async function loadPendingApprovals(silent = true) {
    const sid = sessionId.value;
    if (!sid || !agent) return;
    const gen = generation;
    try {
      const data = await listApprovals(agent, sid, { status: "pending" });
      if (gen !== generation || sid !== sessionId.value) return;
      const pending = normalizeApprovals(data);
      pendingApproval.value = pending.length ? pending[0] : null;
    } catch (error) {
      if (gen !== generation || sid !== sessionId.value) return;
      if (!silent) {
        errorMessage.value = errorText(error, "待审批项加载失败");
      }
    }
  }

  async function loadCheckpoints({ silent = true } = {}) {
    const sid = sessionId.value;
    if (!sid || !agent) {
      checkpoints.value = [];
      return;
    }
    const gen = generation;
    checkpointsLoading.value = true;
    try {
      const data = await listAgentCheckpoints(agent, sid);
      if (gen !== generation || sid !== sessionId.value) return;
      checkpoints.value = normalizeCheckpoints(data);
    } catch (error) {
      if (gen !== generation || sid !== sessionId.value) return;
      if (!silent) {
        errorMessage.value = errorText(error, "检查点加载失败");
      }
    } finally {
      if (gen === generation) checkpointsLoading.value = false;
    }
  }

  async function loadContext() {
    const sid = sessionId.value;
    if (!sid || !agent) {
      context.value = null;
      return;
    }
    const gen = generation;
    contextLoading.value = true;
    try {
      const data = await getAgentContext(agent, sid);
      if (gen !== generation || sid !== sessionId.value) return;
      context.value = normalizeContext(
        data && data.context && typeof data.context === "object"
          ? data.context
          : data
      );
    } catch {
      // 上下文状态读取失败不阻塞对话
    } finally {
      if (gen === generation) contextLoading.value = false;
    }
  }

  /** 一次成功 run 之后刷新可能变化的旁路状态（失败静默） */
  function refreshAfterRun(status) {
    if (status === "completed") loadCheckpoints();
    loadContext();
  }

  /**
   * 加载指定会话（侧栏点击会话 / 从 ?session= 恢复）。
   * 会话 id 完全由调用方 / URL 提供；成功设置会话后顺带恢复待审批卡片、
   * checkpoint 与上下文状态。404 表示会话已失效：清空会话，回到空状态。
   */
  async function loadSession(id) {
    const sid = typeof id === "string" ? id : "";
    if (!sid) return;
    // 让进行中的发送 / 审批结果作废
    generation += 1;
    const gen = generation;
    loading.value = true;
    errorMessage.value = "";
    suggestedActions.value = [];
    messages.value = [];
    sessionId.value = sid;
    clearSideState();
    try {
      const history = await fetchMessages(sid);
      if (gen !== generation) return; // 期间被清空/切换：丢弃迟到结果
      if (Array.isArray(history)) messages.value = mapHistory(history);
      // 页面刷新后恢复待审批卡片，并加载 checkpoint / 上下文
      await Promise.all([
        loadPendingApprovals(true),
        loadCheckpoints(),
        loadContext(),
      ]);
    } catch (error) {
      if (gen !== generation) return;
      if (isNotFound(error)) {
        // 会话不存在：从空会话开始
        sessionId.value = "";
        messages.value = [];
        clearSideState();
      } else {
        // 网络等错误：保留会话 id，展示可读错误，用户可重试
        errorMessage.value = errorText(error, "历史会话加载失败");
      }
    } finally {
      // loading 必须复位（clear() 不动 loading，不复位会永久显示"加载中"）；
      // 界面内容由上面的代次检查负责不被污染
      if (gen === generation) loading.value = false;
    }
  }

  /**
   * 发送一条消息。stale id（404）时清历史，不带 session_id 重试一次。
   * `requires_approval` 时保留乐观插入的用户消息，只设置 pendingApproval。
   */
  async function sendUserMessage(text) {
    const trimmed = text.trim();
    if (!trimmed || busy.value) return;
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
        clear();
        gen = generation;
        messages.value.push({ role: "user", content: trimmed });
        data = await send("", trimmed);
      }
      if (gen !== generation) return; // 迟到的响应：丢弃，不写界面与存储
      const status = applyRunResult(data);
      refreshAfterRun(status);
    } catch (error) {
      if (gen !== generation) return; // 期间被用户清空：错误也一并丢弃
      // 发送失败：把乐观插入的用户气泡撤掉，错误就地展示
      const last = messages.value[messages.value.length - 1];
      if (last && last.role === "user") {
        messages.value.pop();
      }
      errorMessage.value = errorText(error, "发送失败，请稍后重试");
      suggestedActions.value = [];
    } finally {
      // 解除发送锁：即使期间被清空也要复位，避免 sending 永久卡住
      sending.value = false;
    }
  }

  /**
   * 提交审批决策。返回结果与发送一致：
   * - completed → 写入 assistant 回复；
   * - requires_approval → 换成下一次审批卡片。
   */
  async function sendApprovalDecision(decision, reason = "") {
    const approval = pendingApproval.value;
    if (!approval || !sessionId.value || busy.value) return;
    const gen = generation;
    errorMessage.value = "";
    deciding.value = true;
    try {
      const data = await decideApproval(
        agent,
        sessionId.value,
        approval.id,
        decision,
        reason
      );
      if (gen !== generation) return;
      const status = applyRunResult(data);
      refreshAfterRun(status);
    } catch (error) {
      if (gen !== generation) return;
      errorMessage.value = errorText(error, "审批提交失败，请稍后重试");
      // 审批可能已过期/被取消：与服务端对账，避免卡片永久停留在过期状态
      loadPendingApprovals(true);
    } finally {
      deciding.value = false;
    }
  }

  /** 手动创建 checkpoint（label 可空） */
  async function createCheckpoint(label = "") {
    const sid = sessionId.value;
    if (!sid || !agent || checkpointCreating.value) return;
    const gen = generation;
    checkpointCreating.value = true;
    errorMessage.value = "";
    try {
      await createAgentCheckpoint(agent, sid, label);
      if (gen !== generation) return;
      await loadCheckpoints({ silent: false });
    } catch (error) {
      if (gen !== generation) return;
      errorMessage.value = errorText(error, "创建检查点失败");
    } finally {
      if (gen === generation) checkpointCreating.value = false;
    }
  }

  /**
   * 回退到指定 checkpoint。成功后回退会截断消息与审批，
   * 因此重新拉取历史并刷新 checkpoint / 上下文。
   */
  async function restoreCheckpoint(checkpointId) {
    const sid = sessionId.value;
    if (!sid || !agent || restoringCheckpointId.value) return;
    const gen = generation;
    restoringCheckpointId.value = checkpointId;
    errorMessage.value = "";
    try {
      await restoreAgentCheckpoint(agent, sid, checkpointId);
      if (gen !== generation) return;
      pendingApproval.value = null;
      suggestedActions.value = [];
      try {
        const history = await fetchMessages(sid);
        if (gen !== generation) return;
        if (Array.isArray(history)) messages.value = mapHistory(history);
      } catch {
        if (gen !== generation) return;
        messages.value = [];
        errorMessage.value = "回退成功，但历史刷新失败，请刷新页面";
      }
      await Promise.all([loadCheckpoints({ silent: false }), loadContext()]);
    } catch (error) {
      if (gen !== generation) return;
      errorMessage.value = errorText(error, "回退失败");
    } finally {
      if (gen === generation) restoringCheckpointId.value = "";
    }
  }

  /** 手动压缩上下文；返回新的摘要与占用 */
  async function compactContext() {
    const sid = sessionId.value;
    if (!sid || !agent || compacting.value) return;
    const gen = generation;
    compacting.value = true;
    errorMessage.value = "";
    try {
      const data = await compactAgentContext(agent, sid);
      if (gen !== generation) return;
      // 兼容 `{...context}` 与 `{context:{...}}` 两种返回包裹
      const normalized = normalizeContext(
        data && data.context && typeof data.context === "object"
          ? data.context
          : data
      );
      if (normalized) context.value = normalized;
      else await loadContext();
    } catch (error) {
      if (gen !== generation) return;
      errorMessage.value = errorText(error, "上下文压缩失败");
    } finally {
      if (gen === generation) compacting.value = false;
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
    deciding,
    busy,
    suggestedActions,
    errorMessage,
    pendingApproval,
    checkpoints,
    checkpointsLoading,
    checkpointCreating,
    restoringCheckpointId,
    context,
    contextLoading,
    compacting,
    loadSession,
    sendUserMessage,
    startNew,
    sendApprovalDecision,
    loadCheckpoints,
    loadContext,
    createCheckpoint,
    restoreCheckpoint,
    compactContext,
  };
}
