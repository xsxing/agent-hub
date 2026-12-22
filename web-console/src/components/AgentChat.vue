<script setup>
// 通用 agent 对话面板：会话通过 ?workspace=&session= 恢复。
// 由 AgentView 以 :key="agent" 渲染，切换 agent 时整体重建，避免串会话。
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import MessageBubble from "./MessageBubble.vue";
import ChatControlsBar from "./ChatControlsBar.vue";
import ApprovalCard from "./ApprovalCard.vue";
import ActionStep from "./ActionStep.vue";
import CheckpointPanel from "./CheckpointPanel.vue";
import ContextPanel from "./ContextPanel.vue";
import UsagePanel from "./UsagePanel.vue";
import SkillCommandMenu from "./SkillCommandMenu.vue";
import FileReferencePicker from "./FileReferencePicker.vue";
import SuggestedActions from "./SuggestedActions.vue";
import FilePreviewDrawer from "./FilePreviewDrawer.vue";
import SessionRefPreview from "./SessionRefPreview.vue";
import QuoteTargetDialog from "./QuoteTargetDialog.vue";
import ComposerAttachments from "./ComposerAttachments.vue";
import ComposerImages from "./ComposerImages.vue";
import { useConversation } from "../composables/useConversation";
import { useSkillCommand } from "../composables/useSkillCommand";
import { useFileMention } from "../useFileMention";
import { usePasteAttachment } from "../composables/usePasteAttachment";
import { useStickyScroll } from "../composables/useStickyScroll";
import { useImageAttachments } from "../composables/useImageAttachments";
import { extractSessionRefs, pastedSessionId } from "../fileMention";
import { useWorkspaceShell, sessionRoute } from "../composables/useWorkspaceShell";
import { useSessionRefPreview } from "../composables/useSessionRefPreview";
import {
  matchApprovalCheckpoint,
  parseApprovalMessage,
  toolStepMeta,
  toolStepsForMessage,
  trailingToolSteps,
} from "../checkpointSteps";
import { shouldSendOnEnter } from "../composables/enterToSend";
import {
  sendAgentMessage,
  streamAgentMessage,
  getAgentMessages,
  getAgentResources,
  updateAgentResources,
  listSteerings,
  submitSteering as submitSteeringApi,
  withdrawSteering as withdrawSteeringApi,
} from "../api/agent";
import { listSkills } from "../api/skills";
import { listKnowledgeBases } from "../api/knowledge";
import { listAnswerWatches } from "../api/answerWatches";
import { useWorkspaceStore } from "../stores/workspace";

const props = defineProps({
  agent: { type: String, required: true },
  title: { type: String, default: "" },
  sessionTitle: { type: String, default: "" },
  capabilities: { type: Object, default: () => ({}) },
});

const workspaceStore = useWorkspaceStore();
const draft = ref("");
const draftInput = ref(null);
const imageInput = ref(null);
const pendingFileRefs = ref([]);
// 粘贴附件的草稿会话 id；首次发送时作为 draft_session_id 交给后端建会话。
const pasteDraftSessionId = ref("");
// 仅用于界面/落库展示的原始输入（含 `/skill-name`）；请求正文仍是剥离后的消息。
const pendingDisplayMessage = ref("");
const sessionRefSelections = ref({});
const quoteDialog = ref({ open: false, sessionId: "", messageId: null });
const route = useRoute();
const router = useRouter();
const listEl = ref(null);

// `@` 文件引用：输入识别、选择回填与发送前提取
const {
  pickerOpen,
  pickerQuery,
  handleInput,
  selectFile,
  selectSession,
  closePicker,
  extractRefs,
} = useFileMention({ draft, textarea: draftInput });
const skills = ref([]);
const selectedSkillIds = ref([]);
const skillError = ref("");
const skillsEnabled = computed(() => Boolean(props.capabilities?.skills));
const knowledgeBases = ref([]);
const selectedKbIds = ref([]);
const kbError = ref("");
const knowledgeEnabled = computed(() => Boolean(props.capabilities?.knowledge));
const webSearchEnabled = computed(() => Boolean(props.capabilities?.web_search));
const webSearchProviders = computed(() =>
  Array.isArray(props.capabilities?.web_search_providers)
    ? props.capabilities.web_search_providers
    : []
);
const webSearchDefaultProvider = computed(
  () => props.capabilities?.web_search_default_provider || ""
);
const webSearch = ref(false);
const webSearchProvider = ref("");
const webSearchSaving = ref(false);
const webSearchProviderSaving = ref(false);
const webSearchError = ref("");
const webSearchProviderError = ref("");
const skillHint = ref("");
const selectedSkills = computed(() =>
  skills.value.filter((skill) => selectedSkillIds.value.includes(skill.id))
);
const skillNames = computed(() => skills.value.map((skill) => skill.name));

// `/` 自动补全：命中技能时写入会话选择，发送前剥离前缀
const { menuOpen, filteredSkills, selectSkill, consume, needsTextHint } =
  useSkillCommand({
    draft,
    skills,
    onAddSkill: (id) => {
      if (id && !selectedSkillIds.value.includes(id)) selectedSkillIds.value.push(id);
    },
  });

function selectedSessionRefMessages(ids) {
  const selected = {};
  const map = sessionRefSelections.value || {};
  for (const id of ids) {
    const messageIds = map[id];
    if (Array.isArray(messageIds) && messageIds.length) {
      selected[id] = [...messageIds];
    }
  }
  return selected;
}

function buildMessageExtra(sid) {
  const sessionRefIds = extractSessionRefs(pendingDisplayMessage.value);
  const sessionRefMessages = selectedSessionRefMessages(sessionRefIds);
  return {
    skill_ids: selectedSkillIds.value,
    image_attachments: buildImageRequest(),
    kb_ids: selectedKbIds.value,
    // 新会话随首条消息提交；已有会话的切换已经 PATCH 到资源接口，
    // 不再重复携带，避免资源尚未读回时把服务端状态覆盖成 false。
    // 能力不可用时也不提交，由后端保持默认关闭。
    web_search:
      sid || !webSearchEnabled.value ? undefined : webSearch.value,
    web_search_provider:
      sid || !webSearchProvider.value ? undefined : webSearchProvider.value,
    // 新会话首次发送必须带 workspace_id（design.md D3）
    workspace_id: workspaceStore.selectedWorkspaceId,
    // 本轮消息中 `@path` 提取出的工作区相对路径（design.md D1）
    file_refs: pendingFileRefs.value,
    // 新会话的附件草稿 id：后端用它创建会话，避免预创建空会话。
    draft_session_id: sid ? undefined : pasteDraftSessionId.value,
    // 本轮消息中 `@session:<id>` 提取出的会话引用。
    session_refs: sessionRefIds,
    session_ref_messages: Object.keys(sessionRefMessages).length
      ? sessionRefMessages
      : undefined,
    // 保留 `/skill-name` 的用户消息展示；模型输入仍用剥离后的 message。
    display_message: pendingDisplayMessage.value,
  };
}

/** 从展示文本提取会话 id，并用工作区会话标题组成乐观消息快照。 */
function sessionRefsFromDisplay(text) {
  return extractSessionRefs(text).map((id) => {
    const found = workspaceStore.sessions.find((item) => item.sessionId === id);
    return { session_id: id, title: (found && found.title) || "会话" };
  });
}

/** 引用选择器选中会话：记录「最近对话 / 自定义消息」选择并插入 @session 标记。 */
function onSelectSession(payload) {
  const session = payload && payload.session ? payload.session : payload;
  const messageIds =
    payload && Array.isArray(payload.messageIds) ? payload.messageIds : null;
  const id =
    session && (session.sessionId || session.session_id || session.id);
  if (id) {
    const next = { ...(sessionRefSelections.value || {}) };
    if (messageIds && messageIds.length) next[id] = [...messageIds];
    else delete next[id];
    sessionRefSelections.value = next;
  }
  selectSession(session);
}

function sessionTitleFor(id) {
  const found = workspaceStore.sessions.find((item) => item.sessionId === id);
  if (found && found.title) return found.title;
  if (props.sessionTitle && id === sessionId.value) return props.sessionTitle;
  return "会话";
}

function applyQuoteToComposer(originSessionId, messageId) {
  const numericId = Number(messageId);
  if (!originSessionId || !Number.isInteger(numericId)) return;
  sessionRefSelections.value = {
    ...(sessionRefSelections.value || {}),
    [originSessionId]: [numericId],
  };
  draft.value = `@session:${originSessionId} `;
  nextTick(() => {
    if (draftInput.value && typeof draftInput.value.focus === "function") {
      draftInput.value.focus();
    }
  });
}

function onQuoteMessage(payload) {
  const action = payload && payload.action;
  const originSid = (payload && payload.sessionId) || sessionId.value;
  const messageId = payload && payload.messageId;
  if (!originSid || messageId == null) return;
  if (action === "new") {
    newSession();
    applyQuoteToComposer(originSid, messageId);
    return;
  }
  quoteDialog.value = { open: true, sessionId: originSid, messageId };
}

function closeQuoteDialog() {
  quoteDialog.value = { open: false, sessionId: "", messageId: null };
}

function selectQuoteTarget(target) {
  if (!target || !target.sessionId) return;
  const origin = quoteDialog.value.sessionId;
  const messageId = quoteDialog.value.messageId;
  const targetAgent = target.agent || props.agent;
  const targetWorkspace =
    target.workspaceId || workspaceStore.selectedWorkspaceId;
  const routeTarget = sessionRoute(targetAgent, targetWorkspace, target.sessionId);
  closeQuoteDialog();
  router.push({
    path: routeTarget.path,
    query: {
      ...routeTarget.query,
      quote_session: origin,
      quote_message: String(messageId),
    },
  });
}

const conversation = useConversation({
  agent: props.agent,
  // 同步发送保留（流式不可用时/既有语义）；实际发送走下方 stream。
  send: (sid, message) =>
    sendAgentMessage(props.agent, sid, message, buildMessageExtra(sid)),
  stream: (sid, message, options) =>
    streamAgentMessage(
      props.agent,
      sid,
      message,
      buildMessageExtra(sid),
      options
    ),
  fetchMessages: (sid) => getAgentMessages(props.agent, sid),
  onSteeringEvent: (kind, data) => handleSteeringEvent(kind, data),
});

const {
  messages,
  sessionId,
  loading,
  sending,
  deciding,
  busy,
  errorMessage,
  suggestedActions,
  pendingApproval,
  runId,
  activeTool,
  checkpoints,
  restoringCheckpointId,
  context,
  contextLoading,
  usage,
  usageLoading,
  usageError,
  sendUserMessage,
  cancelStream,
  sendApprovalDecision,
  loadCheckpoints,
  restoreCheckpoint,
} = conversation;

const {
  references: refPreviewReferences,
  loading: refPreviewLoading,
  error: refPreviewError,
} = useSessionRefPreview({
  agent: computed(() => props.agent),
  draft,
  sessionId,
  workspaceId: computed(() => workspaceStore.selectedWorkspaceId),
  selections: sessionRefSelections,
});

const answerWatches = ref([]);
const boundKnowledgeBases = computed(() =>
  knowledgeBases.value.filter((kb) => selectedKbIds.value.includes(kb.id))
);
const watchesByMessage = computed(() => {
  const map = {};
  for (const watch of answerWatches.value) {
    if (watch && watch.message_id != null) map[watch.message_id] = watch;
  }
  return map;
});

async function loadAnswerWatches(sid = sessionId.value) {
  if (!sid) {
    answerWatches.value = [];
    return;
  }
  try {
    const data = await listAnswerWatches(props.agent, sid);
    if (sid !== sessionId.value) return;
    answerWatches.value = Array.isArray(data) ? data : [];
  } catch {
    // 关注状态加载失败不阻塞对话
  }
}

function onAnswerWatchUpdated(messageId, watch) {
  const next = answerWatches.value.filter(
    (item) => item && item.message_id !== messageId
  );
  if (watch) next.push({ ...watch, message_id: messageId });
  answerWatches.value = next;
}

async function onAnswerWatchReanswer(payload) {
  const question = payload && payload.question;
  if (!question || busy.value) return;
  const evidence = payload && payload.evidence;
  const modelMessage =
    evidence && evidence.quote
      ? `${question}\n\n（根据新资料《${evidence.filename || "文档"}》${
          evidence.heading_path ? " › " + evidence.heading_path : ""
        }：${evidence.quote}，请重新回答）`
      : question;
  await sendUserMessage(modelMessage, {
    displayText: modelMessage,
    skills: selectedSkills.value,
    sessionRefs: [],
  });
  loadAnswerWatches();
  refreshSessions();
}

function previousUserQuestion(index) {
  for (let cursor = index - 1; cursor >= 0; cursor -= 1) {
    const item = messages.value[cursor];
    if (item && item.role === "user") return item.content || "";
  }
  return "";
}

// —— 运行中补充要求（mid-run steering）——
const steerings = ref([]);
const steeringSubmitting = ref(false);
const steeringWithdrawingId = ref(null);
const steeringError = ref("");

const canSteer = computed(
  () =>
    Boolean(runId.value) &&
    (sending.value || Boolean(pendingApproval.value)) &&
    !deciding.value
);

const pendingSteerings = computed(() =>
  steerings.value.filter(
    (item) => item && item.status === "pending" && item.run_id === runId.value
  )
);

const timelineSteerings = computed(() =>
  steerings.value.filter(
    (item) => item && (item.status === "applied" || item.status === "unapplied")
  )
);

function upsertSteering(row) {
  if (!row || row.id == null) return;
  const next = steerings.value.filter((item) => item && item.id !== row.id);
  next.push(row);
  next.sort((a, b) => Number(a.id) - Number(b.id));
  steerings.value = next;
}

async function loadSteerings(sid = sessionId.value) {
  if (!sid) {
    steerings.value = [];
    return;
  }
  try {
    const data = await listSteerings(props.agent, sid);
    if (sid !== sessionId.value) return;
    steerings.value = Array.isArray(data) ? data : [];
  } catch {
    // 补充要求记录加载失败不阻塞对话
  }
}

function handleSteeringEvent(kind, data) {
  if (!data || typeof data !== "object") return;
  const id = data.steering_id;
  if (id == null) return;
  const existing = steerings.value.find((item) => item && item.id === id);
  if (kind === "steering_applied") {
    upsertSteering({
      ...(existing || {}),
      id,
      content: data.content || (existing && existing.content) || "",
      run_id: data.run_id || (existing && existing.run_id) || runId.value,
      status: "applied",
      applied_step: data.step ?? (existing && existing.applied_step) ?? null,
    });
  } else if (kind === "steering_withdrawn") {
    upsertSteering({
      ...(existing || {}),
      id,
      content: data.content || (existing && existing.content) || "",
      run_id: data.run_id || (existing && existing.run_id) || runId.value,
      status: "withdrawn",
    });
  } else if (kind === "steering_unapplied") {
    upsertSteering({
      ...(existing || {}),
      id,
      content: data.content || (existing && existing.content) || "",
      run_id: data.run_id || (existing && existing.run_id) || runId.value,
      status: "unapplied",
    });
  } else if (kind === "steering_submitted") {
    if (!existing) {
      upsertSteering({
        id,
        content: data.content || "",
        run_id: data.run_id || runId.value,
        status: "pending",
      });
    }
  }
}

async function submitSteeringMessage() {
  const content = draft.value.trim();
  if (!content || !runId.value || !canSteer.value || steeringSubmitting.value) {
    return;
  }
  steeringSubmitting.value = true;
  steeringError.value = "";
  try {
    const created = await submitSteeringApi(
      props.agent,
      sessionId.value,
      runId.value,
      content
    );
    upsertSteering(created);
    draft.value = "";
    nextTick(() => {
      if (draftInput.value && typeof draftInput.value.focus === "function") {
        draftInput.value.focus();
      }
    });
  } catch (error) {
    steeringError.value =
      error && error.message ? error.message : "补充要求提交失败，请稍后重试";
  } finally {
    steeringSubmitting.value = false;
  }
}

async function withdrawSteeringItem(item) {
  if (
    !item ||
    !item.id ||
    steeringWithdrawingId.value != null ||
    !item.run_id
  ) {
    return;
  }
  steeringWithdrawingId.value = item.id;
  steeringError.value = "";
  try {
    const updated = await withdrawSteeringApi(
      props.agent,
      sessionId.value,
      item.run_id,
      item.id
    );
    upsertSteering(updated);
  } catch (error) {
    steeringError.value =
      error && error.message ? error.message : "撤回失败，请稍后重试";
    loadSteerings();
  } finally {
    steeringWithdrawingId.value = null;
  }
}

async function resendUnappliedSteering(item) {
  if (!item || !item.content || busy.value) return;
  await sendUserMessage(item.content, {
    skills: selectedSkills.value,
    sessionRefs: [],
  });
  loadAnswerWatches();
  refreshSessions();
}

// 大段文本粘贴 → pasted/<session_id>/ 附件；无会话时先预创建会话。
const {
  pending: pastePending,
  error: pasteError,
  attachments: pasteAttachments,
  draftSessionId: pasteDraftSessionIdSource,
  handlePaste,
  removeAttachment: removePasteAttachment,
  clearAttachments: clearPasteAttachments,
  reset: resetPasteAttachments,
  buildDisplayMessage: buildPasteDisplayMessage,
} = usePasteAttachment({
  agent: props.agent,
  workspaceId: () => workspaceStore.selectedWorkspaceId,
  sessionId,
});

watch(
  () => pasteDraftSessionIdSource.value,
  (value) => {
    pasteDraftSessionId.value = value || "";
  },
  { immediate: true }
);

// 图片附件：选择/粘贴后立即上传为可信资产，发送时只携带 asset_id + detail。
const {
  images: pendingImages,
  pending: imagePending,
  error: imageError,
  handleFileInput: handleImageFileInput,
  handlePaste: handleImagePaste,
  removeImage: removePendingImage,
  clearImages: clearPendingImages,
  buildImageRequest,
} = useImageAttachments({ sessionId });

// 附件预览抽屉：点击消息中的 `@pasted/...` 卡片打开。
const filePreview = ref({ open: false, path: "", title: "", sessionId: "" });

function openFile(payload = {}) {
  const path = typeof payload.path === "string" ? payload.path : "";
  if (!path) return;
  filePreview.value = {
    open: true,
    path,
    title: typeof payload.title === "string" ? payload.title : "",
    sessionId: pastedSessionId(path) || sessionId.value,
  };
}

/** 反馈提交/撤销后按消息 id 就地更新，无需重载历史。 */
function applyFeedback(messageId, feedback) {
  const target = messages.value.find(
    (item) => item && item.id === messageId
  );
  if (target) target.feedback = feedback;
}

function closeFilePreview() {
  filePreview.value = { ...filePreview.value, open: false };
}

// 工作区壳层：会话列表与 ?workspace=&session= 恢复（不做旧 localStorage 兼容）
const shell = useWorkspaceShell({ agent: props.agent, conversation });
const {
  sessionError,
  initialize: initializeWorkspace,
  newSession: startWorkspaceSession,
  refreshSessions,
} = shell;

/** 清空输入框、附件与草稿 id；新建会话和切换会话时复用。 */
function resetComposer() {
  draft.value = "";
  pendingFileRefs.value = [];
  pendingDisplayMessage.value = "";
  pasteDraftSessionId.value = "";
  sessionRefSelections.value = {};
  resetPasteAttachments();
  nextTick(() => {
    if (draftInput.value && typeof draftInput.value.focus === "function") {
      draftInput.value.focus();
    }
  });
}

/** 侧栏「新建会话」：即使当前 URL 已经没有 session，也要清空本地草稿。 */
function newSession() {
  startWorkspaceSession();
  resetComposer();
}

const quoteApplied = ref("");
watch(
  () => [
    route.query.quote_session,
    route.query.quote_message,
    route.query.session,
    loading.value,
    sessionId.value,
  ],
  ([originRaw, midRaw, targetRaw]) => {
    if (typeof originRaw !== "string" || !originRaw) return;
    const numericId = Number(midRaw);
    if (!Number.isInteger(numericId)) return;
    if (loading.value) return;
    if (typeof targetRaw === "string" && targetRaw && sessionId.value !== targetRaw) return;
    const key = `${originRaw}:${numericId}:${targetRaw || ""}`;
    if (quoteApplied.value === key) return;
    quoteApplied.value = key;
    applyQuoteToComposer(originRaw, numericId);
    const query = { ...route.query };
    delete query.quote_session;
    delete query.quote_message;
    router.replace({ path: route.path, query });
  },
  { immediate: true }
);

defineExpose({ newSession });

const showCheckpoints = ref(false);

// 无法归属到具体消息的工具步骤（如审批暂停时历史尚未重载）渲染在消息流末尾。
const trailingSteps = computed(() =>
  trailingToolSteps(
    checkpoints.value,
    messages.value.map((m) => m && m.id).filter((id) => id != null)
  )
);

/** 审批结果消息 → ActionStep 数据；不是审批消息返回 null。 */
function approvalStepFor(message) {
  const parsed = parseApprovalMessage(message && message.content);
  if (!parsed) return null;
  const checkpoint = matchApprovalCheckpoint(message, checkpoints.value);
  const meta = toolStepMeta(checkpoint);
  return {
    ...parsed,
    checkpointId: checkpoint ? checkpoint.id : "",
    trust: meta.trust,
    source: meta.source,
  };
}

/** 工具步骤标题：去掉 checkpoint label 的「工具 」前缀。 */
function toolStepTitle(checkpoint) {
  const text = ((checkpoint && checkpoint.label) || "").trim();
  return text.startsWith("工具 ") ? text.slice("工具 ".length).trim() : text;
}

function onApprovalDecide({ decision, reason }) {
  sendApprovalDecision(decision, reason);
}

function toggleCheckpoints() {
  showCheckpoints.value = !showCheckpoints.value;
  if (showCheckpoints.value) loadCheckpoints();
}

async function loadSkills() {
  try {
    const data = await listSkills();
    skills.value = Array.isArray(data)
      ? data.filter(
          (skill) =>
            skill &&
            skill.status === "active" &&
            (skill.owned || skill.shared)
        )
      : [];
  } catch (error) {
    skillError.value =
      error && error.message ? error.message : "加载技能失败";
  }
}

async function loadKnowledgeBases() {
  try {
    const data = await listKnowledgeBases();
    knowledgeBases.value = Array.isArray(data)
      ? data.filter(
          (kb) =>
            kb &&
            kb.status === "active" &&
            (kb.owned || kb.shared)
        )
      : [];
  } catch (error) {
    kbError.value =
      error && error.message ? error.message : "加载知识库失败";
  }
}

onMounted(() => {
  // 工作区壳层负责按 ?workspace=&session= 恢复会话
  initializeWorkspace();
  if (skillsEnabled.value) loadSkills();
  if (knowledgeEnabled.value) loadKnowledgeBases();
});

// 恢复/切换会话后同步该会话已绑定的技能、知识库与联网搜索
async function syncSessionResources(sid) {
  if (!sid) return;
  if (!skillsEnabled.value && !knowledgeEnabled.value && !webSearchEnabled.value) {
    return;
  }
  try {
    const data = await getAgentResources(props.agent, sid);
    if (sid !== sessionId.value) return; // 期间切换了会话：丢弃迟到结果
    if (skillsEnabled.value) {
      selectedSkillIds.value = Array.isArray(data.skill_ids)
        ? data.skill_ids
        : [];
    }
    if (knowledgeEnabled.value) {
      selectedKbIds.value = Array.isArray(data.kb_ids) ? data.kb_ids : [];
    }
    if (webSearchEnabled.value) {
      webSearch.value = Boolean(data && data.web_search);
      webSearchProvider.value = (data && data.web_search_provider) || "";
    }
    webSearchError.value = "";
    webSearchProviderError.value = "";
  } catch {
    // 资源读取失败不阻塞对话
  }
}

watch(sessionId, (sid) => {
  if (sid) syncSessionResources(sid);
});

watch(
  [sessionId, () => messages.value.length],
  ([sid]) => {
    if (sid) loadAnswerWatches(sid);
    else answerWatches.value = [];
  },
  { immediate: true }
);

watch(
  sessionId,
  (sid) => {
    if (sid) loadSteerings(sid);
    else steerings.value = [];
  },
  { immediate: true }
);

watch(sending, (now, previous) => {
  if (previous && !now && sessionId.value) {
    loadSteerings(sessionId.value);
  }
});

watch([skillsEnabled, knowledgeEnabled, webSearchEnabled], () => {
  if (sessionId.value) syncSessionResources(sessionId.value);
});

// 能力不可用时清掉本地的开启状态，避免新会话误提交 web_search=true
watch(webSearchEnabled, (enabled) => {
  if (!enabled) {
    webSearch.value = false;
    webSearchProvider.value = "";
  }
});

/** 切换联网搜索：已有会话立即 PATCH；新会话随首条消息提交。 */
async function onWebSearchToggle(value) {
  if (!webSearchEnabled.value || webSearchSaving.value) return;
  const sid = sessionId.value;
  const previous = webSearch.value;
  webSearch.value = Boolean(value);
  webSearchError.value = "";
  if (!sid) return;
  webSearchSaving.value = true;
  try {
    const data = await updateAgentResources(props.agent, sid, {
      web_search: webSearch.value,
    });
    if (sid !== sessionId.value) return;
    webSearch.value = Boolean(data && data.web_search);
  } catch (error) {
    if (sid !== sessionId.value) return;
    webSearch.value = previous;
    webSearchError.value =
      error && error.message ? error.message : "保存联网搜索失败";
  } finally {
    webSearchSaving.value = false;
  }
}

/** 切换搜索源：已有会话立即 PATCH；新会话随首条消息提交。 */
async function onWebSearchProviderChange(value) {
  if (!webSearchEnabled.value || webSearchProviderSaving.value) return;
  const sid = sessionId.value;
  const previous = webSearchProvider.value;
  webSearchProvider.value = value || "";
  webSearchProviderError.value = "";
  if (!sid) return;
  webSearchProviderSaving.value = true;
  try {
    const data = await updateAgentResources(props.agent, sid, {
      web_search_provider: webSearchProvider.value || null,
    });
    if (sid !== sessionId.value) return;
    webSearchProvider.value = (data && data.web_search_provider) || "";
  } catch (error) {
    if (sid !== sessionId.value) return;
    webSearchProvider.value = previous;
    webSearchProviderError.value =
      error && error.message ? error.message : "保存搜索源失败";
  } finally {
    webSearchProviderSaving.value = false;
  }
}

// 自动跟随滚动：用户上翻后暂停，可一键回到最新
const { showJump: showScrollToBottom, jumpToLatest } = useStickyScroll({
  listEl,
  source: () => [
    messages.value.length,
    messages.value[messages.value.length - 1]?.content?.length || 0,
    messages.value[messages.value.length - 1]?.reasoning?.length || 0,
  ],
  resetKey: sessionId,
});

watch(draft, () => {
  if (skillHint.value) skillHint.value = "";
});

function onKeydown(event) {
  if (shouldSendOnEnter(event)) {
    event.preventDefault();
    submit();
  }
}

/** 点击话题推荐：与手工输入走同一条发送路径，发送后刷新会话列表。 */
async function onSuggested(action) {
  if (busy.value || !action || !action.message) return;
  await sendUserMessage(action.message, { skills: selectedSkills.value });
  refreshSessions();
}

function onComposerPaste(event) {
  // 剪贴板含图片时同步由图片附件接管（preventDefault）；否则回退到文本粘贴转附件。
  if (handleImagePaste(event)) return;
  handlePaste(event);
}

async function submit() {
  if (canSteer.value) {
    await submitSteeringMessage();
    return;
  }
  const text = draft.value;
  const hasAttachments = pasteAttachments.value.length > 0;
  const hasImages = pendingImages.value.length > 0;
  // 上传中不允许发送；只有附件/图片、没有文字时也允许发送。
  if (
    (!text.trim() && !hasAttachments && !hasImages) ||
    busy.value ||
    pastePending.value ||
    imagePending.value
  ) {
    return;
  }
  // 新会话首次发送必须带 workspace_id；工作区尚未就绪时不发送
  // （已有会话由后端按会话所属工作区校验，侧栏故障时仍可继续对话）
  if (!sessionId.value && !workspaceStore.selectedWorkspaceId) {
    sessionError.value = "工作区尚未加载完成，请稍后重试。";
    return;
  }
  sessionError.value = "";
  const result = consume();
  if (result.needsText) {
    skillHint.value = needsTextHint;
    return;
  }
  skillHint.value = "";
  // 附件/图片不写入草稿：展示文本由附件标记 + 用户问题组成，输入框只保留问题。
  const bodyText = text.trim();
  const fallbackText = !bodyText && hasImages ? "请查看图片。" : "";
  pendingDisplayMessage.value = buildPasteDisplayMessage(bodyText || fallbackText);
  pendingFileRefs.value = [
    ...new Set([
      ...extractRefs(draft.value),
      ...pasteAttachments.value.map((item) => item.path),
    ]),
  ];
  // 乐观消息不携带本地 blob 预览：清空输入框会释放 blob URL，改由消息组件
  // 按已上传的 asset_id 向后端签名获取可信 URL。
  const imageSnapshot = pendingImages.value.map((item) => {
    const copy = { ...item };
    delete copy.previewUrl;
    return copy;
  });
  closePicker();
  draft.value = "";
  const modelMessage =
    result.message ||
    (hasImages ? "请查看图片。" : hasAttachments ? "请查看附件。" : "");
  try {
    await sendUserMessage(modelMessage, {
      displayText: pendingDisplayMessage.value,
      skills: selectedSkills.value,
      sessionRefs: sessionRefsFromDisplay(pendingDisplayMessage.value),
      images: imageSnapshot,
    });
  } finally {
    pendingFileRefs.value = [];
    pendingDisplayMessage.value = "";
    clearPasteAttachments();
    clearPendingImages();
  }
  refreshSessions();
}
</script>

<template>
  <main class="agent-chat">
    <header class="chat-head">
      <h2>{{ sessionTitle || title || agent }}</h2>
      <ChatControlsBar
        kind="agent"
        :agent="agent"
        :session-id="sessionId"
        :disabled="busy"
        :skills="skills"
        :selected-skill-ids="selectedSkillIds"
        :skill-error="skillError"
        :knowledge-bases="knowledgeBases"
        :selected-kb-ids="selectedKbIds"
        :kb-error="kbError"
        :web-search-enabled="webSearchEnabled"
        :web-search="webSearch"
        :web-search-saving="webSearchSaving"
        :web-search-error="webSearchError"
        :web-search-providers="webSearchProviders"
        :web-search-provider="webSearchProvider"
        :web-search-default-provider="webSearchDefaultProvider"
        :web-search-provider-saving="webSearchProviderSaving"
        :web-search-provider-error="webSearchProviderError"
        :skills-enabled="skillsEnabled"
        :knowledge-enabled="knowledgeEnabled"
        @update:selected-skill-ids="selectedSkillIds = $event"
        @update:selected-kb-ids="selectedKbIds = $event"
        @update:web-search="onWebSearchToggle"
        @update:web-search-provider="onWebSearchProviderChange"
        @open-history="toggleCheckpoints"
      />
    </header>

    <div v-if="sessionError" class="error-bar" role="alert">{{ sessionError }}</div>
    <div v-if="webSearchError" class="error-bar" role="alert">{{ webSearchError }}</div>
    <div v-if="webSearchProviderError" class="error-bar" role="alert">{{ webSearchProviderError }}</div>

    <ContextPanel :context="context" :loading="contextLoading" />
    <UsagePanel
      :usage="usage"
      :loading="usageLoading"
      :error="usageError"
    />
    <div class="chat-list-wrap">
      <div ref="listEl" class="chat-list">
      <div v-if="loading" class="hint">正在加载历史会话…</div>
      <div v-else-if="messages.length === 0" class="chat-empty">
        <div class="chat-empty-icon" aria-hidden="true">✦</div>
        <h2>开始新的对话</h2>
        <p>在左侧工作区里新建会话；同一工作区的文件会在这里共享。</p>
      </div>
      <template v-for="(m, i) in messages" :key="m.id ?? i">
        <template v-if="m.role === 'tool'">
          <ActionStep
            v-if="approvalStepFor(m)"
            kind="approval"
            :title="approvalStepFor(m).title"
            :status="approvalStepFor(m).status"
            :reason="approvalStepFor(m).reason"
            :checkpoint-id="approvalStepFor(m).checkpointId"
            :trust="approvalStepFor(m).trust"
            :source="approvalStepFor(m).source"
            :restoring="restoringCheckpointId === approvalStepFor(m).checkpointId"
            @restore="restoreCheckpoint"
          />
          <div v-else class="tool-note">{{ m.content }}</div>
        </template>
        <MessageBubble
          v-else
          :role="m.role"
          :content="m.content"
          :reasoning="m.reasoning"
          :streaming="!!m.streaming"
          :workspace-id="workspaceStore.selectedWorkspaceId"
          :skill-names="skillNames"
          :session-refs="m.sessionRefs"
          :image-attachments="m.imageAttachments"
          :turn-skills="m.turnSkills"
          :agent="agent"
          :session-id="sessionId"
          :message-id="m.id"
          :feedback="m.feedback"
          :citations="m.citations"
          :citation-key="m.id != null ? 'msg-' + m.id : 'msg-' + i"
          :answer-watch="m.id != null ? watchesByMessage[m.id] || null : null"
          :answer-watch-kbs="boundKnowledgeBases"
          :question="previousUserQuestion(i)"
          @open-file="openFile"
          @feedback-updated="applyFeedback(m.id, $event)"
          @quote-message="onQuoteMessage"
          @answer-watch-updated="onAnswerWatchUpdated(m.id, $event)"
          @answer-watch-reanswer="onAnswerWatchReanswer"
        />
        <ActionStep
          v-for="cp in toolStepsForMessage(checkpoints, m.id)"
          :key="cp.id"
          kind="tool"
          :title="toolStepTitle(cp)"
          :checkpoint-id="cp.id"
          :trust="toolStepMeta(cp).trust"
          :source="toolStepMeta(cp).source"
          :restoring="restoringCheckpointId === cp.id"
          @restore="restoreCheckpoint"
        />
      </template>
      <ActionStep
        v-for="cp in trailingSteps"
        :key="cp.id"
        kind="tool"
        :title="toolStepTitle(cp)"
        :checkpoint-id="cp.id"
        :trust="toolStepMeta(cp).trust"
        :source="toolStepMeta(cp).source"
        :restoring="restoringCheckpointId === cp.id"
        @restore="restoreCheckpoint"
      />
      <ApprovalCard
        v-if="pendingApproval"
        :approval="pendingApproval"
        :busy="deciding"
        @decide="onApprovalDecide"
      />
      <ActionStep
        v-if="activeTool"
        kind="tool"
        :title="activeTool.tool || '工具'"
        status="执行中"
        :trust="activeTool.trust || ''"
        :source="activeTool.source || ''"
      />
      <div v-else-if="sending" class="hint thinking">对方正在输入…</div>
      <div v-else-if="deciding" class="hint thinking">正在恢复运行…</div>
      <div
        v-for="item in timelineSteerings"
        :key="'steering-' + item.id"
        class="steering-timeline"
        :class="item.status"
      >
        <template v-if="item.status === 'applied'">
          从第 {{ item.applied_step }} 步起已加入补充要求：{{ item.content }}
        </template>
        <template v-else>
          <span class="steering-unapplied-tag">未应用</span>
          {{ item.content }}
          <button
            type="button"
            class="steering-resend"
            @click="resendUnappliedSteering(item)"
          >
            作为下一条消息发送
          </button>
        </template>
      </div>
    </div>

      <button
        v-if="showScrollToBottom"
        type="button"
        class="scroll-to-bottom"
        aria-label="回到最新"
        @click="jumpToLatest"
      >
        ↓ 回到最新
      </button>
    </div>

    <div v-if="imageError" class="error-bar" role="alert">{{ imageError }}</div>
    <div v-if="pasteError" class="error-bar" role="alert">{{ pasteError }}</div>
    <div v-if="pastePending" class="paste-pending" role="status">
      正在上传粘贴附件…
    </div>
    <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>

    <SuggestedActions
      :actions="suggestedActions"
      :disabled="busy"
      @select="onSuggested"
    />

    <div v-if="skillHint" class="skill-hint" role="alert">{{ skillHint }}</div>
    <SkillCommandMenu
      :open="menuOpen"
      :skills="filteredSkills"
      @select="selectSkill"
    />

    <ComposerImages
      :images="pendingImages"
      :uploading="imagePending"
      @remove="removePendingImage"
    />
    <ComposerAttachments
      :attachments="pasteAttachments"
      @remove="removePasteAttachment"
    />

    <div v-if="pendingSteerings.length" class="steering-pending" role="status">
      <div v-for="item in pendingSteerings" :key="item.id" class="steering-pending-row">
        <span>已收到，等当前步骤结束：{{ item.content }}</span>
        <button
          type="button"
          class="steering-withdraw"
          :disabled="steeringWithdrawingId === item.id"
          @click="withdrawSteeringItem(item)"
        >
          撤回
        </button>
      </div>
    </div>
    <div v-if="steeringError" class="error-bar" role="alert">{{ steeringError }}</div>

    <SessionRefPreview
      :references="refPreviewReferences"
      :loading="refPreviewLoading"
      :error="refPreviewError"
    />

    <footer class="composer">
      <FileReferencePicker
        :open="pickerOpen"
        :workspace-id="workspaceStore.selectedWorkspaceId"
        :query="pickerQuery"
        :sessions="workspaceStore.sessions"
        :current-session-id="sessionId"
        @select="selectFile"
        @select-session="onSelectSession"
        @close="closePicker"
      />
      <textarea
        ref="draftInput"
        v-model="draft"
        rows="2"
        :placeholder="canSteer ? '输入补充要求，调整接下来的任务' : '输入消息，Enter 发送，Shift+Enter 换行'"
        :disabled="deciding || (busy && !canSteer)"
        @input="handleInput"
        @keydown="onKeydown"
        @paste="onComposerPaste"
      ></textarea>
      <input
        ref="imageInput"
        type="file"
        class="image-file-input"
        accept="image/png,image/jpeg,image/gif,image/webp"
        multiple
        @change="handleImageFileInput"
      />
      <button
        type="button"
        class="btn btn-secondary btn-attach-image"
        :disabled="busy || pastePending || imagePending"
        title="添加图片"
        aria-label="添加图片"
        @click="imageInput && imageInput.click()"
      >
        图片
      </button>
      <button
        v-if="sending"
        type="button"
        class="btn btn-secondary btn-cancel"
        @click="cancelStream"
      >
        取消
      </button>
      <button
        type="button"
        class="btn btn-primary btn-send"
        :disabled="
          canSteer
            ? steeringSubmitting || !draft.trim()
            : busy || pastePending || imagePending || (!draft.trim() && !pasteAttachments.length && !pendingImages.length)
        "
        @click="submit"
      >
        {{
          canSteer
            ? steeringSubmitting
              ? "提交中…"
              : "补充要求"
            : pastePending || imagePending
              ? "上传中…"
              : sending
                ? "发送中…"
                : deciding
                  ? "处理中…"
                  : "发送"
        }}
      </button>
    </footer>

    <aside v-if="showCheckpoints" class="cp-drawer">
      <header class="cp-drawer-head">
        <h3>历史 / 回退</h3>
        <button
          type="button"
          class="cp-drawer-close"
          aria-label="关闭历史抽屉"
          @click="toggleCheckpoints"
        >
          ×
        </button>
      </header>
      <CheckpointPanel
        :checkpoints="checkpoints"
        :restoring-id="restoringCheckpointId"
        @restore="restoreCheckpoint"
      />
    </aside>

    <FilePreviewDrawer
      :open="filePreview.open"
      :workspace-id="workspaceStore.selectedWorkspaceId"
      :session-id="filePreview.sessionId"
      :path="filePreview.path"
      :title="filePreview.title"
      @close="closeFilePreview"
    />
    <QuoteTargetDialog
      :open="quoteDialog.open"
      :sessions="workspaceStore.sessions"
      :exclude-session-id="sessionId"
      @select="selectQuoteTarget"
      @close="closeQuoteDialog"
    />
  </main>
</template>

<style scoped>
.agent-chat {
  height: 100%;
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.chat-head {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 8px;
  min-width: 0;
  padding: 10px 0;
}

.chat-head > h2 {
  min-width: 0;
}

.chat-list-wrap {
  position: relative;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.chat-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 8px 0 16px;
}

.scroll-to-bottom {
  position: absolute;
  right: 16px;
  bottom: 12px;
  z-index: 10;
  padding: 6px 12px;
  border: 1px solid #dbe4ff;
  border-radius: 999px;
  background: #fff;
  color: var(--brand-600, #2f6bff);
  font-size: 12px;
  box-shadow: 0 4px 12px rgba(15, 23, 42, 0.12);
  cursor: pointer;
}

.scroll-to-bottom:hover {
  background: #f4f7ff;
}

.tool-note {
  width: fit-content;
  margin: 4px auto;
  padding: 3px 10px;
  border: 1px solid #e5e7eb;
  border-radius: 999px;
  background: #f8f9fb;
  color: #5b6472;
  font-size: 12px;
  line-height: 1.6;
  text-align: center;
}

.cp-drawer {
  position: fixed;
  top: 72px;
  right: 16px;
  bottom: 16px;
  z-index: 40;
  width: min(340px, calc(100vw - 32px));
  overflow-y: auto;
  padding: 14px;
  border: 1px solid #e5e7eb;
  border-left: 3px solid #dbe4ff;
  border-radius: 14px;
  background: #fff;
  box-shadow: 0 18px 44px rgba(15, 23, 42, 0.16);
}

.cp-drawer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}

.cp-drawer-head h3 {
  font-size: 14px;
  font-weight: 600;
  color: #1f2329;
}

.cp-drawer-close {
  width: 26px;
  height: 26px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
  color: #5b6472;
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
}

.cp-drawer-close:hover {
  border-color: #3370ff;
  color: #3370ff;
}

.cp-drawer :deep(.cp-groups) {
  margin: 0;
  padding: 0;
  border: 0;
  background: transparent;
}

.hint {
  text-align: center;
  color: #8a919f;
  font-size: 13px;
  padding: 10px 0;
}

.error-bar {
  margin-bottom: 8px;
  padding: 8px 12px;
  border: 1px solid #f5c2c7;
  border-radius: 6px;
  background: #fdf0f1;
  color: #b42318;
  font-size: 13px;
}

.composer {
  position: relative;
  display: flex;
  align-items: flex-end;
  gap: 10px;
  padding: 10px 0 14px;
  border-top: 1px solid #e5e7eb;
  background: #f5f6f8;
}

.image-file-input {
  display: none;
}

.btn-attach-image {
  flex-shrink: 0;
}

.composer textarea {
  flex: 1;
  resize: none;
  padding: 9px 11px;
  border: 1px solid #d0d3d9;
  border-radius: 8px;
  background: #fff;
  color: inherit;
  outline: none;
  min-height: 44px;
  max-height: 140px;
  transition: border-color 0.15s ease;
}

.composer textarea:focus {
  border-color: #3370ff;
}

.btn-send {
  min-width: 76px;
}

/* 与统一对话页视觉保持一致 */
.chat-head h2 {
  font-size: 18px;
  font-weight: 700;
  letter-spacing: -0.01em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: 46vh;
  text-align: center;
  color: var(--text-secondary);
}

.chat-empty-icon {
  display: grid;
  place-items: center;
  width: 64px;
  height: 64px;
  margin-bottom: 16px;
  border: 1px solid var(--brand-100);
  border-radius: 20px;
  background: linear-gradient(135deg, var(--brand-50), #fff);
  color: var(--brand-500);
  font-size: 26px;
  box-shadow: var(--shadow-sm);
}

.chat-empty h2 {
  color: var(--text);
  font-size: 18px;
  font-weight: 700;
}

.chat-empty p {
  max-width: 380px;
  margin: 8px 0 0;
  color: var(--text-muted);
  font-size: 13px;
  line-height: 1.7;
}

.skill-hint {
  margin-bottom: 8px;
  padding: 6px 12px;
  border: 1px solid var(--warning-border);
  border-radius: 10px;
  background: var(--warning-soft);
  color: var(--warning-text);
  font-size: 13px;
}

.composer {
  align-items: flex-end;
  gap: 10px;
  margin: 0 0 16px;
  padding: 8px;
  border: 1px solid var(--border);
  border-radius: 18px;
  background: var(--surface);
  box-shadow: var(--shadow-sm);
}

.composer:focus-within {
  border-color: var(--brand-200);
  box-shadow:
    0 0 0 3px var(--brand-50),
    var(--shadow-sm);
}

.composer textarea {
  min-height: 44px;
  max-height: 160px;
  padding: 10px 12px;
  border: 0;
  border-radius: 12px;
  background: transparent;
  box-shadow: none;
  font-size: 14.5px;
  line-height: 1.6;
}

.composer textarea:focus {
  border: 0;
  box-shadow: none;
}

.btn-send {
  min-width: 84px;
  min-height: 44px;
  border-radius: 12px;
}

.btn-cancel {
  min-height: 44px;
  border-radius: 12px;
}

.tool-status {
  color: var(--brand-600);
}

.paste-pending {
  margin-bottom: 8px;
  padding: 6px 12px;
  border: 1px solid var(--brand-100);
  border-radius: 10px;
  background: var(--brand-50);
  color: var(--brand-600);
  font-size: 13px;
}

.steering-timeline {
  margin: 6px auto;
  padding: 4px 10px;
  width: fit-content;
  max-width: 92%;
  border-radius: 999px;
  background: #eef4ff;
  color: #2f4a8a;
  font-size: 12px;
  text-align: center;
}
.steering-timeline.unapplied {
  background: #fff7ed;
  color: #9a3412;
}
.steering-unapplied-tag {
  font-weight: 700;
  margin-right: 4px;
}
.steering-resend {
  margin-left: 6px;
  padding: 1px 8px;
  border: 1px solid #fdba74;
  border-radius: 999px;
  background: #fff;
  color: #9a3412;
  font-size: 11.5px;
  cursor: pointer;
}
.steering-pending {
  margin: 6px 0;
  padding: 6px 10px;
  border: 1px solid #c7d2fe;
  border-radius: 8px;
  background: #eef2ff;
  color: #3730a3;
  font-size: 12.5px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.steering-pending-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.steering-withdraw {
  padding: 1px 8px;
  border: 1px solid #a5b4fc;
  border-radius: 999px;
  background: #fff;
  color: #3730a3;
  font-size: 11.5px;
  cursor: pointer;
}
.steering-withdraw:disabled {
  opacity: 0.5;
}

</style>
