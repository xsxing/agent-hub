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
  cancelAgentRun,
  decideApproval,
  getAgentContext,
  getAgentUsage,
  listApprovals,
  listCheckpoints as listAgentCheckpoints,
  restoreCheckpoint as restoreAgentCheckpoint,
} from "../api/agent";
import { normalizeSkillSnapshot, resolveTurnSkills } from "../turnSkills";
import { normalizeCitations } from "../citations";

/**
 * @param {object} options
 * @param {string} options.agent agent 名称（"chat" / "resume" / 自定义 agent）
 * @param {(sessionId: string, message: string) => Promise<object>} options.send
 *   同步发送（返回统一 run 结果）；保留给未注入 stream 的场景与既有语义。
 * @param {(sessionId: string, message: string, options: {
 *   signal: AbortSignal,
 *   onEvent: (event: {event: string, data: any}) => void,
 * }) => Promise<unknown>} [options.stream]
 *   流式发送。注入后 `sendUserMessage` 改走流式分支；未注入时保持同步发送。
 * @param {(sessionId: string) => Promise<Array<{role: string, content: string}>>} options.fetchMessages
 * @param {(payload: {sessionId: string, runId: string}) => Promise<void>|void} [options.onRunCompleted]
 *   一次 run 以 completed 结束后调用（发送与审批两条路径都调用）；回调错误被吞掉，
 *   不影响本次运行结果。
 */
export function useConversation({ agent, send, stream, fetchMessages, onRunCompleted, onSteeringEvent }) {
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

  // 当前（或最近一次）运行 id：用于运行中补充要求
  const runId = ref("");

  // 流式运行中正在执行的工具：null 或 {tool, agent}（tool_status start 设置、end 清除）
  const activeTool = ref(null);

  // checkpoint 时间线
  const checkpoints = ref([]);
  const checkpointsLoading = ref(false);
  const restoringCheckpointId = ref("");

  // 上下文占用 / 摘要（压缩由服务端自动执行，前端只读取状态）
  const context = ref(null);
  const contextLoading = ref(false);

  // 会话用量 / 缓存命中率（服务端聚合；读取失败不阻塞对话）
  const usage = ref(null);
  const usageLoading = ref(false);
  const usageError = ref("");

  // 输入区整体忙碌：发送中或审批处理中都不应再发消息
  const busy = computed(() => sending.value || deciding.value);

  // 会话代次：每次清空 +1；异步操作在 await 后核对，代次变了就丢弃结果
  let generation = 0;

  // 当前流式请求：{controller, cancelled}；同一时刻只允许一个（busy 已做互斥）
  let activeStream = null;

  function beginStream() {
    const record = { controller: new AbortController(), cancelled: false };
    activeStream = record;
    return record;
  }

  /** 丢弃进行中的流（清空/切换会话时调用）：不提示错误，也不调用服务端取消。 */
  function discardActiveStream() {
    const record = activeStream;
    activeStream = null;
    if (!record) return;
    record.cancelled = true;
    try {
      record.controller.abort();
    } catch {
      // AbortController 异常不影响界面状态
    }
  }

  function clearSideState() {
    pendingApproval.value = null;
    checkpoints.value = [];
    checkpointsLoading.value = false;
    restoringCheckpointId.value = "";
    context.value = null;
    contextLoading.value = false;
    usage.value = null;
    usageLoading.value = false;
    usageError.value = "";
  }

  function clear() {
    generation += 1;
    discardActiveStream();
    messages.value = [];
    sessionId.value = "";
    errorMessage.value = "";
    suggestedActions.value = [];
    activeTool.value = null;
    runId.value = "";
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

  function normalizeSessionRefs(raw) {
    if (!Array.isArray(raw)) return [];
    const seen = new Set();
    const refs = [];
    for (const item of raw) {
      if (!item || typeof item !== "object") continue;
      const id =
        typeof item.session_id === "string"
          ? item.session_id
          : typeof item.sessionId === "string"
            ? item.sessionId
            : "";
      const title = typeof item.title === "string" ? item.title : "";
      if (!id || !title || seen.has(id)) continue;
      seen.add(id);
      const entry = { session_id: id, title };
      if (Array.isArray(item.messages)) {
        entry.messages = item.messages
          .filter((message) => message && typeof message === "object")
          .map((message) => ({
            id: message.id ?? null,
            role: message.role === "assistant" ? "assistant" : "user",
            content: typeof message.content === "string" ? message.content : "",
          }));
      }
      if (typeof item.chars === "number" && Number.isFinite(item.chars)) {
        entry.chars = item.chars;
      }
      if (typeof item.tokens === "number" && Number.isFinite(item.tokens)) {
        entry.tokens = item.tokens;
      }
      if (item.truncated === true) entry.truncated = true;
      refs.push(entry);
    }
    return refs;
  }

  function normalizeImageAttachments(raw) {
    if (!Array.isArray(raw)) return [];
    const result = [];
    for (const item of raw) {
      if (!item || typeof item !== "object") continue;
      const assetId =
        typeof item.asset_id === "string" && item.asset_id ? item.asset_id : "";
      const assetToken =
        typeof item.asset_token === "string" && item.asset_token
          ? item.asset_token
          : "";
      if (!assetId && !assetToken) continue;
      const entry = assetId ? { asset_id: assetId } : { asset_token: assetToken };
      if (typeof item.mime === "string" && item.mime) entry.mime = item.mime;
      if (typeof item.size === "number" && Number.isFinite(item.size)) {
        entry.size = item.size;
      }
      if (typeof item.detail === "string" && item.detail) entry.detail = item.detail;
      if (typeof item.name === "string" && item.name) entry.name = item.name;
      if (typeof item.previewUrl === "string" && item.previewUrl) {
        entry.previewUrl = item.previewUrl;
      }
      result.push(entry);
    }
    return result;
  }

  function normalizeFeedback(raw) {
    if (!raw || typeof raw !== "object") return null;
    if (raw.rating !== "up" && raw.rating !== "down") return null;
    const comment =
      typeof raw.comment === "string" && raw.comment.trim()
        ? raw.comment.trim()
        : null;
    return { rating: raw.rating, comment };
  }

  function mapHistory(history) {
    let pendingText = "";
    let pendingSkills = [];
    return (Array.isArray(history) ? history : []).map((m) => {
      const rawRole = m && m.role;
      const role =
        rawRole === "assistant" ? "assistant" : rawRole === "tool" ? "tool" : "user";
      const content = typeof (m && m.content) === "string" ? m.content : "";
      // reasoning 可能为 null/缺失（旧消息或非推理模型）：统一映射为空串
      const reasoning =
        typeof (m && m.reasoning) === "string" ? m.reasoning : "";
      if (role === "tool") {
        // 审批结果等工具侧提示：在对话流中单独展示，不当作 user/assistant 气泡。
        return {
          id: m && m.id != null ? m.id : null,
          role,
          content,
          created_at: m && m.created_at,
        };
      }
      if (role === "user") {
        const skills = normalizeSkillSnapshot(m && m.skills);
        pendingText = content;
        pendingSkills = skills;
        return {
          id: m && m.id != null ? m.id : null,
          role,
          content,
          reasoning,
          skills,
          sessionRefs: normalizeSessionRefs(m && m.session_refs),
          imageAttachments: normalizeImageAttachments(m && m.image_attachments),
          suggestedActions: [],
          created_at: m && m.created_at,
        };
      }
      return {
        id: m && m.id != null ? m.id : null,
        role,
        content,
        reasoning,
        turnSkills: resolveTurnSkills(pendingText, pendingSkills),
        suggestedActions: normalizeActions(m && m.suggested_actions),
        feedback: normalizeFeedback(m && m.feedback),
        structuredOutput:
          m && typeof m === "object" && m.structured_output !== undefined
            ? m.structured_output
            : null,
        citations: normalizeCitations(m && m.citations),
        created_at: m && m.created_at,
      };
    });
  }

  /** 历史/checkpoint 恢复：只展示最近一条 assistant 消息的建议动作。 */
  function restoreSuggestedActionsFromMessages() {
    const last = messages.value[messages.value.length - 1];
    suggestedActions.value =
      last && last.role === "assistant"
        ? normalizeActions(last.suggestedActions)
        : [];
  }

  /**
   * 重新拉取当前会话消息，把服务端 id 回填到消息上（乐观插入的消息本来没有 id，
   * checkpoint 需要按 message_id 内联分组）。失败时保留现有消息，界面照常可用。
   * 不重置流/代次：仅用代次与会话 id 丢弃迟到结果。
   */
  async function reloadMessages() {
    const sid = sessionId.value;
    if (!sid) return;
    const gen = generation;
    try {
      const history = await fetchMessages(sid);
      if (gen !== generation || sid !== sessionId.value) return;
      if (!Array.isArray(history)) return;
      messages.value = mapHistory(history);
      restoreSuggestedActionsFromMessages();
    } catch {
      // 刷新失败不覆盖已有消息；completed 的回复已经写入界面
    }
  }

  // —— 统一 run 结果处理 ——

  /** 审批详情只保留约定字段，避免把未知结构透传到界面。 */
  function normalizeApprovalDetail(raw) {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
    const detail = {};
    for (const key of ["command", "path", "action", "content"]) {
      if (typeof raw[key] === "string" && raw[key]) detail[key] = raw[key];
    }
    if (raw.arguments && typeof raw.arguments === "object" && !Array.isArray(raw.arguments)) {
      detail.arguments = raw.arguments;
    }
    return Object.keys(detail).length ? detail : null;
  }

  function normalizeApproval(raw) {
    if (!raw || typeof raw !== "object") return null;
    const id = raw.id || raw.approval_id;
    if (!id) return null;
    // 审批记录可能整体放在 arguments（旧 JSONB 形状）或平铺返回：
    // 兼容 {summary, detail, influenced_by_untrusted} 与纯工具参数。
    const record =
      raw.arguments && typeof raw.arguments === "object" && !Array.isArray(raw.arguments)
        ? raw.arguments
        : null;
    let summary = raw.arguments_summary;
    if (summary === null || summary === undefined) {
      summary = record && typeof record.summary === "string" ? record.summary : raw.arguments;
    }
    if (summary && typeof summary === "object") summary = JSON.stringify(summary);
    const detailSource = raw.detail !== undefined ? raw.detail : record && record.detail;
    const influenced =
      raw.influenced_by_untrusted === true ||
      Boolean(record && record.influenced_by_untrusted === true);
    return {
      id: String(id),
      tool: typeof raw.tool === "string" ? raw.tool : "",
      arguments_summary:
        typeof summary === "string" && summary ? summary : "",
      detail: normalizeApprovalDetail(detailSource),
      influenced_by_untrusted: influenced,
      expires_at: raw.expires_at || "",
      run_id: raw.run_id || "",
    };
  }

  /** 找出最近一条用户消息（用于审批恢复/同步路径计算本轮技能）。 */
  function lastUserMessage() {
    for (let i = messages.value.length - 1; i >= 0; i -= 1) {
      const message = messages.value[i];
      if (message && message.role === "user") return message;
    }
    return null;
  }

  /**
   * 应用一次统一的 run 结果。
   * @param {object} data
   * @param {{assistantMessage?: object, turnSkills?: Array<object>}} [options]
   *   流式分支传入已存在的助手占位消息：completed 时用 reply 覆盖其内容
   *   （而不是再 push 一条，避免出现重复气泡）。`turnSkills` 缺省时从最近一条
   *   用户消息的快照与显式调用推导。
   * @returns {"completed"|"requires_approval"}
   */
  function applyRunResult(data, { assistantMessage, turnSkills } = {}) {
    if (!data || typeof data !== "object") {
      throw new Error("响应格式异常");
    }
    if (typeof data.session_id === "string" && data.session_id) {
      sessionId.value = data.session_id;
    }
    if (typeof data.run_id === "string" && data.run_id) {
      runId.value = data.run_id;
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
      const lastUser = lastUserMessage();
      const resolvedTurnSkills = Array.isArray(turnSkills)
        ? turnSkills
        : resolveTurnSkills(
            (lastUser && lastUser.content) || "",
            (lastUser && lastUser.skills) || []
          );
      const resolvedSuggestions = normalizeActions(data.suggested_actions);
      if (assistantMessage) {
        assistantMessage.turnSkills = resolvedTurnSkills;
        assistantMessage.suggestedActions = resolvedSuggestions;
      }
      // done/同步结果携带完整思考内容；字段缺失时保留流式已收到的部分
      const finalReasoning =
        typeof data.reasoning === "string" ? data.reasoning : null;
      if (assistantMessage && finalReasoning !== null) {
        assistantMessage.reasoning = finalReasoning;
      }
      if (typeof data.reply === "string") {
        if (assistantMessage) {
          assistantMessage.content = data.reply;
          delete assistantMessage.streaming;
        } else {
          messages.value.push({
            role: "assistant",
            content: data.reply,
            reasoning: finalReasoning || "",
            turnSkills: resolvedTurnSkills,
            suggestedActions: resolvedSuggestions,
          });
        }
      } else if (assistantMessage) {
        // 没有最终 reply：有正文或思考内容就保留，否则移除空气泡（与同步路径不 push 一致）
        if (hasAssistantPayload(assistantMessage)) {
          delete assistantMessage.streaming;
        } else {
          removeMessage(assistantMessage);
        }
      }
      suggestedActions.value = resolvedSuggestions;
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
          stage: typeof item.stage === "string" ? item.stage : "",
          label: typeof item.label === "string" ? item.label : "",
          // 所属消息 id：对话流内联分组用；缺失时为 null。
          message_id: num(item.message_id ?? item.messageId),
          // 工具结果 checkpoint 的 {tool, trust, source}；旧 checkpoint 无此字段。
          state:
            item.state && typeof item.state === "object" && !Array.isArray(item.state)
              ? item.state
              : null,
          trust: typeof item.trust === "string" ? item.trust : "",
          source: typeof item.source === "string" ? item.source : "",
          citations: normalizeCitations(item.citations),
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
    };
  }

  function normalizeResetReasons(raw) {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return [];
    return Object.entries(raw)
      .map(([key, value]) => ({ key, count: num(value) }))
      .filter((entry) => entry.count != null && entry.count > 0);
  }

  /**
   * 归一化 /usage 响应。缓存命中率只在服务端明确返回时才展示；
   * 没有缓存字段时保持 null，由面板显示“未上报”，不伪造 0%。
   */
  function normalizeUsage(data) {
    if (!data || typeof data !== "object") return null;
    const raw =
      data.usage && typeof data.usage === "object" && !Array.isArray(data.usage)
        ? data.usage
        : data;
    const cacheHitTokens = num(raw.cache_hit_tokens ?? raw.cacheHitTokens);
    const cacheMissTokens = num(raw.cache_miss_tokens ?? raw.cacheMissTokens);
    const cacheWriteTokens = num(raw.cache_write_tokens ?? raw.cacheWriteTokens);
    let cacheHitRate = num(raw.cache_hit_rate ?? raw.cacheHitRate);
    if (cacheHitRate != null && cacheHitRate > 1.5) cacheHitRate /= 100;
    const hasCacheReport =
      cacheHitRate != null ||
      (cacheHitTokens != null && cacheHitTokens > 0) ||
      (cacheMissTokens != null && cacheMissTokens > 0) ||
      (cacheWriteTokens != null && cacheWriteTokens > 0);
    return {
      promptTokens: num(raw.prompt_tokens ?? raw.promptTokens),
      completionTokens: num(raw.completion_tokens ?? raw.completionTokens),
      totalTokens: num(raw.total_tokens ?? raw.totalTokens),
      latencyMs: num(raw.latency_ms ?? raw.latencyMs),
      llmCalls: num(raw.llm_calls ?? raw.llmCalls),
      runs: num(raw.runs),
      cacheHitTokens,
      cacheMissTokens,
      cacheWriteTokens,
      cacheHitRate,
      hasCacheReport,
      resetReasons: normalizeResetReasons(
        raw.cache_reset_reasons ?? raw.cacheResetReasons
      ),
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
      if (pending.length && pending[0].run_id) runId.value = String(pending[0].run_id);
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

  async function loadUsage() {
    const sid = sessionId.value;
    if (!sid || !agent) {
      usage.value = null;
      usageError.value = "";
      return;
    }
    const gen = generation;
    usageLoading.value = true;
    usageError.value = "";
    try {
      const data = await getAgentUsage(agent, sid);
      if (gen !== generation || sid !== sessionId.value) return;
      usage.value = normalizeUsage(data);
      usageError.value = "";
    } catch (error) {
      if (gen !== generation || sid !== sessionId.value) return;
      usageError.value = errorText(error, "用量加载失败");
    } finally {
      if (gen === generation) usageLoading.value = false;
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
    if (status === "completed") {
      loadCheckpoints();
      loadUsage();
      // 乐观消息回填服务端 id，checkpoint 才能按 message_id 内联分组。
      reloadMessages();
    } else if (status === "requires_approval") {
      // 审批中断会新增 before_approval checkpoint，需要刷新内联标记；
      // usage 保留流式快照，消息不重拉，避免覆盖部分 assistant 内容。
      loadCheckpoints();
    }
    loadContext();
  }

  /**
   * completed 后通知调用方（简历页用它同步 save_resume 事件）。
   * 回调自身抛错不影响 run 结果；是否已过期由代次检查在调用处保证。
   */
  async function notifyRunCompleted(data) {
    if (typeof onRunCompleted !== "function") return;
    try {
      await onRunCompleted({
        sessionId: sessionId.value,
        runId: (data && data.run_id) || "",
      });
    } catch {
      // 回调错误吞掉：对话结果已经成功，不应因此报错
    }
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
    discardActiveStream();
    const gen = generation;
    loading.value = true;
    errorMessage.value = "";
    suggestedActions.value = [];
    activeTool.value = null;
    messages.value = [];
    sessionId.value = sid;
    runId.value = "";
    clearSideState();
    try {
      const history = await fetchMessages(sid);
      if (gen !== generation) return; // 期间被清空/切换：丢弃迟到结果
      if (Array.isArray(history)) messages.value = mapHistory(history);
      restoreSuggestedActionsFromMessages();
      // 页面刷新后恢复待审批卡片，并加载 checkpoint / 上下文
      await Promise.all([
        loadPendingApprovals(true),
        loadCheckpoints(),
        loadContext(),
        loadUsage(),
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

  function hasAssistantText(message) {
    return Boolean(
      message &&
        typeof message.content === "string" &&
        message.content.trim()
    );
  }

  function hasAssistantReasoning(message) {
    return Boolean(
      message &&
        typeof message.reasoning === "string" &&
        message.reasoning.trim()
    );
  }

  /** 正文或思考内容任一非空：用于决定是否保留占位气泡。 */
  function hasAssistantPayload(message) {
    return hasAssistantText(message) || hasAssistantReasoning(message);
  }

  function removeMessage(message) {
    const index = messages.value.indexOf(message);
    if (index >= 0) messages.value.splice(index, 1);
  }

  /** 取消/清空后收尾占位消息：有部分正文或思考内容就保留并去掉 streaming 标记，否则移除空气泡。 */
  function finalizePartial(message, gen) {
    if (gen !== generation) return; // 已切换会话，界面已经重置
    if (hasAssistantPayload(message)) {
      delete message.streaming;
    } else {
      removeMessage(message);
    }
    activeTool.value = null;
  }

  /**
   * 消费一次流式运行：把 SSE 事件映射到界面状态。
   * @returns {Promise<null|{type: "approval"|"done"|"error", data: object}>}
   *   终止事件；连接提前结束时返回 null。
   */
  async function consumeStream(sid, message, assistantMessage, record, gen) {
    let terminal = null;
    await stream(sid, message, {
      signal: record.controller.signal,
      onEvent(event) {
        if (gen !== generation) return; // 切换会话后到达的迟到事件：丢弃
        if (!event || typeof event !== "object") return;
        const data =
          event.data && typeof event.data === "object" ? event.data : {};
        switch (event.event) {
          case "delta": {
            const piece = typeof data.text === "string" ? data.text : "";
            if (piece) assistantMessage.content += piece;
            break;
          }
          case "reasoning": {
            // 思考增量与正文严格分开；done 会再用完整内容覆盖
            const piece = typeof data.text === "string" ? data.text : "";
            if (piece) assistantMessage.reasoning += piece;
            break;
          }
          case "tool_status": {
            const tool = typeof data.tool === "string" ? data.tool : "";
            if (data.phase === "start") {
              const live = {
                tool,
                agent: typeof data.agent === "string" ? data.agent : "",
              };
              // 实时工具状态可能携带 trust/source；存在才透传，旧事件保持原形状。
              if (typeof data.trust === "string" && data.trust) live.trust = data.trust;
              if (typeof data.source === "string" && data.source) live.source = data.source;
              activeTool.value = live;
            } else if (data.phase === "end") {
              // 结束事件只清掉对应的工具，避免迟到事件误清新工具
              if (!activeTool.value || !tool || activeTool.value.tool === tool) {
                activeTool.value = null;
              }
            }
            break;
          }
          case "meta":
            // 首个 token 前拿到会话 id：新会话也能立即调用取消接口。
            if (typeof data.session_id === "string" && data.session_id) {
              sessionId.value = data.session_id;
            }
            if (typeof data.run_id === "string" && data.run_id) {
              runId.value = data.run_id;
            }
            break;
          case "steering_submitted":
          case "steering_applied":
          case "steering_withdrawn":
          case "steering_unapplied":
            if (typeof onSteeringEvent === "function") {
              onSteeringEvent(event.event, data);
            }
            break;
          case "usage": {
            const next = normalizeUsage(data);
            if (next) usage.value = next;
            break;
          }
          case "approval":
            terminal = { type: "approval", data };
            break;
          case "done":
            terminal = { type: "done", data };
            break;
          case "error":
            terminal = { type: "error", data };
            break;
          default:
            break;
        }
      },
    });
    return terminal;
  }

  /**
   * 发送一条消息：注入 stream 时走流式，否则保持原有同步行为。
   * `displayText` 只影响界面气泡与落库展示（例如保留 `/skill-name`），
   * 请求仍发送剥离命令后的 `text`。
   */
  async function sendUserMessage(
    text,
    { displayText, skills, sessionRefs, images } = {}
  ) {
    const trimmed = text.trim();
    const imageSnapshot = normalizeImageAttachments(images);
    if ((!trimmed && !imageSnapshot.length) || busy.value) return;
    const display =
      typeof displayText === "string" && displayText.trim()
        ? displayText.trim()
        : trimmed;
    const snapshot = normalizeSkillSnapshot(skills);
    const sessionSnapshot = normalizeSessionRefs(sessionRefs);
    if (typeof stream === "function") {
      await sendUserMessageStreaming(
        trimmed,
        display,
        snapshot,
        sessionSnapshot,
        imageSnapshot
      );
      return;
    }
    await sendUserMessageSync(
      trimmed,
      display,
      snapshot,
      sessionSnapshot,
      imageSnapshot
    );
  }

  /**
   * 流式发送：
   * - 乐观插入用户消息与 streaming 助手占位消息；
   * - delta 追加、tool_status 更新 activeTool；
   * - approval / done / error 终止并按既有 run 结果语义收尾；
   * - 首个文本前 404 且存在本地 session 时清空并重试一次（不带 session_id）。
   */
  async function sendUserMessageStreaming(
    trimmed,
    display = trimmed,
    skills = [],
    sessionRefs = [],
    images = []
  ) {
    let gen = generation;
    const snapshot = normalizeSkillSnapshot(skills);
    const sessionSnapshot = normalizeSessionRefs(sessionRefs);
    const imageSnapshot = normalizeImageAttachments(images);
    const turnSkills = resolveTurnSkills(display, snapshot);
    errorMessage.value = "";
    suggestedActions.value = [];
    activeTool.value = null;
    sending.value = true;
    messages.value.push({
      role: "user",
      content: display,
      skills: snapshot,
      sessionRefs: sessionSnapshot,
      imageAttachments: imageSnapshot,
    });
    let assistant = {
      role: "assistant",
      content: "",
      reasoning: "",
      turnSkills,
      streaming: true,
    };
    messages.value.push(assistant);
    let record = beginStream();

    try {
      let terminal;
      try {
        terminal = await consumeStream(
          sessionId.value,
          trimmed,
          assistant,
          record,
          gen
        );
      } catch (error) {
        if (record.cancelled) {
          finalizePartial(assistant, gen);
          return;
        }
        if (gen !== generation) return;
        if (
          isNotFound(error) &&
          sessionId.value &&
          !hasAssistantText(assistant)
        ) {
          // 存储的会话已失效：与同步发送一致，清空后不带 id 重试一次。
          clear();
          gen = generation;
          activeTool.value = null;
          errorMessage.value = "";
          assistant = {
            role: "assistant",
            content: "",
            reasoning: "",
            turnSkills,
            streaming: true,
          };
          messages.value.push({
            role: "user",
            content: display,
            skills: snapshot,
            sessionRefs: sessionSnapshot,
            imageAttachments: imageSnapshot,
          });
          messages.value.push(assistant);
          record = beginStream();
          terminal = await consumeStream("", trimmed, assistant, record, gen);
        } else {
          throw error;
        }
      }

      if (record.cancelled) {
        finalizePartial(assistant, gen);
        return;
      }
      if (gen !== generation) return;

      if (terminal && terminal.type === "error") {
        const message =
          terminal.data &&
          typeof terminal.data.message === "string" &&
          terminal.data.message
            ? terminal.data.message
            : "运行失败，请稍后重试";
        throw new Error(message);
      }

      if (terminal && terminal.type === "approval") {
        // 审批中断不是完成：有已产生正文或思考内容则保留，否则移除空占位气泡
        if (hasAssistantPayload(assistant)) {
          delete assistant.streaming;
        } else {
          removeMessage(assistant);
        }
        const status = applyRunResult({
          ...terminal.data,
          status: terminal.data.status || "requires_approval",
        });
        refreshAfterRun(status);
        return;
      }

      if (terminal && terminal.type === "done") {
        // 与同步完成收尾一致：用最终 reply 覆盖气泡，再刷新旁路状态并通知调用方
        const status = applyRunResult(terminal.data, {
          assistantMessage: assistant,
        });
        refreshAfterRun(status);
        if (status === "completed") await notifyRunCompleted(terminal.data);
        return;
      }

      // 没有终止帧也没有被取消：连接提前结束
      throw new Error(
        hasAssistantText(assistant)
          ? "连接中断，回复可能不完整"
          : "连接中断，请稍后重试"
      );
    } catch (error) {
      if (record.cancelled) {
        finalizePartial(assistant, gen);
        return;
      }
      if (gen !== generation) return;
      if (hasAssistantPayload(assistant)) {
        delete assistant.streaming;
      } else {
        removeMessage(assistant);
      }
      activeTool.value = null;
      errorMessage.value = errorText(error, "发送失败，请稍后重试");
      suggestedActions.value = [];
    } finally {
      if (activeStream === record) activeStream = null;
      // 解除发送锁：即使期间被清空也要复位，避免 sending 永久卡住
      sending.value = false;
      activeTool.value = null;
    }
  }

  /** 同步发送（未注入 stream 时的既有路径）。 */
  async function sendUserMessageSync(
    trimmed,
    display = trimmed,
    skills = [],
    sessionRefs = [],
    images = []
  ) {
    let gen = generation;
    const snapshot = normalizeSkillSnapshot(skills);
    const sessionSnapshot = normalizeSessionRefs(sessionRefs);
    const imageSnapshot = normalizeImageAttachments(images);
    errorMessage.value = "";
    sending.value = true;
    messages.value.push({
      role: "user",
      content: display,
      skills: snapshot,
      sessionRefs: sessionSnapshot,
      imageAttachments: imageSnapshot,
    });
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
        messages.value.push({
          role: "user",
          content: display,
          skills: snapshot,
          sessionRefs: sessionSnapshot,
          imageAttachments: imageSnapshot,
        });
        data = await send("", trimmed);
      }
      if (gen !== generation) return; // 迟到的响应：丢弃，不写界面与存储
      const status = applyRunResult(data);
      refreshAfterRun(status);
      if (status === "completed") await notifyRunCompleted(data);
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
   * 用户取消流式运行：中止本地读取、调用现有取消接口，并保留已产生的部分回复。
   * sending 由发送流程的 finally 复位。
   */
  async function cancelStream() {
    const record = activeStream;
    if (!record) return false;
    record.cancelled = true;
    try {
      record.controller.abort();
    } catch {
      // 中止失败时仍继续调用服务端取消
    }
    const sid = sessionId.value;
    if (agent && sid) {
      try {
        await cancelAgentRun(agent, sid);
      } catch {
        // 取消失败不阻塞本地中止；界面按已取消处理
      }
    }
    activeTool.value = null;
    return true;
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
      if (status === "completed") await notifyRunCompleted(data);
    } catch (error) {
      if (gen !== generation) return;
      errorMessage.value = errorText(error, "审批提交失败，请稍后重试");
      // 审批可能已过期/被取消：与服务端对账，避免卡片永久停留在过期状态
      loadPendingApprovals(true);
    } finally {
      deciding.value = false;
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
        restoreSuggestedActionsFromMessages();
      } catch {
        if (gen !== generation) return;
        messages.value = [];
        errorMessage.value = "回退成功，但历史刷新失败，请刷新页面";
      }
      await Promise.all([
        loadCheckpoints({ silent: false }),
        loadContext(),
        loadUsage(),
      ]);
    } catch (error) {
      if (gen !== generation) return;
      errorMessage.value = errorText(error, "回退失败");
    } finally {
      if (gen === generation) restoringCheckpointId.value = "";
    }
  }

  /** "新建会话"：清存储与界面（并使进行中的发送/恢复结果作废） */
  function startNew() {
    clear();
  }

  /**
   * 采用预创建会话（粘贴附件前尚无当前会话时调用）。
   * 只在当前没有会话时生效：已有的会话不会被覆盖；session id 变化后
   * 工作区壳层的 watch 会同步 ?session= 并刷新侧栏，沿用现有流程。
   */
  function adoptSession(id) {
    const sid = typeof id === "string" ? id : "";
    if (!sid || sessionId.value) return;
    // 使任何迟到的历史/发送结果作废（与 loadSession 的代次语义一致）
    generation += 1;
    discardActiveStream();
    sessionId.value = sid;
    errorMessage.value = "";
    suggestedActions.value = [];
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
    runId,
    activeTool,
    checkpoints,
    checkpointsLoading,
    restoringCheckpointId,
    context,
    contextLoading,
    usage,
    usageLoading,
    usageError,
    loadSession,
    adoptSession,
    sendUserMessage,
    cancelStream,
    startNew,
    sendApprovalDecision,
    loadCheckpoints,
    loadContext,
    loadUsage,
    reloadMessages,
    restoreCheckpoint,
  };
}
