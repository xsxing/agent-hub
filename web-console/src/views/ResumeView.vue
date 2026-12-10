<script setup>
// 简历工作台：工作区侧栏 + 三栏 grid（左 230px 简历列表 / 中 flexible 对话 / 右 36% 预览）。
// - 左栏：GET /api/resume/list；点击 → GET /api/resume/<id> → 新建会话并以
//   "这是我的简历《title》，以下是内容，请基于它继续优化：\n\n<content>" 作为首条消息发送
//   （走同一条发送代码路径）；每项带删除按钮（confirm → DELETE → 刷新列表）。
// - 中栏：与统一对话页相同的对话逻辑；会话通过 ?workspace=&session= 恢复。
// - 右栏：ResumePreview；Markdown 从最新 assistant 消息提取（extractResumeMarkdown），
//   注入的简历内容是 user 消息，所以在收到带简历的 assistant 消息之前，
//   预览用已打开简历的 content 做种子。
// 低于 960px 时纵向堆叠：列表（横向条）→ 对话 → 预览；侧栏在窄屏折叠为抽屉。
import { computed, nextTick, onMounted, ref, watch } from "vue";
import MessageBubble from "../components/MessageBubble.vue";
import ResumePreview from "../components/ResumePreview.vue";
import SessionModelControls from "../components/SessionModelControls.vue";
import SkillPicker from "../components/SkillPicker.vue";
import KnowledgePicker from "../components/KnowledgePicker.vue";
import WebSearchToggle from "../components/WebSearchToggle.vue";
import WebSearchProviderSelect from "../components/WebSearchProviderSelect.vue";
import SkillCommandMenu from "../components/SkillCommandMenu.vue";
import FileReferencePicker from "../components/FileReferencePicker.vue";
import SuggestedActions from "../components/SuggestedActions.vue";
import ApprovalCard from "../components/ApprovalCard.vue";
import ActionStep from "../components/ActionStep.vue";
import CheckpointPanel from "../components/CheckpointPanel.vue";
import ContextPanel from "../components/ContextPanel.vue";
import UsagePanel from "../components/UsagePanel.vue";
import WorkspaceSidebar from "../components/WorkspaceSidebar.vue";
import WorkspaceFilesDrawer from "../components/WorkspaceFilesDrawer.vue";
import WorkspaceDeleteDialog from "../components/WorkspaceDeleteDialog.vue";
import MoveSessionDialog from "../components/MoveSessionDialog.vue";
import SessionRenameDialog from "../components/SessionRenameDialog.vue";
import { useConversation } from "../composables/useConversation";
import { useWorkspaceShell } from "../composables/useWorkspaceShell";
import { useWorkspacePanels } from "../composables/useWorkspacePanels";
import {
  matchApprovalCheckpoint,
  parseApprovalMessage,
  toolStepsForMessage,
  trailingToolSteps,
} from "../checkpointSteps";
import { useSkillCommand } from "../composables/useSkillCommand";
import { useFileMention } from "../useFileMention";
import { extractSessionRefs } from "../fileMention";
import { shouldSendOnEnter } from "../composables/enterToSend";
import {
  sendResumeChatMessage,
  streamAgentMessage,
  getResumeChatMessages,
  getAgentResources,
  getAgentEvents,
  listAgents,
  updateAgentResources,
  listResumes,
  getResume,
  deleteResume,
  setResumePhoto,
} from "../api/agent";
import { listSkills } from "../api/skills";
import { listKnowledgeBases } from "../api/knowledge";
import { uploadAsset } from "../api/assets";
import { extractResumeMarkdown } from "../resume_markdown";
import { eventsForRun, findSavedResume } from "../trustedImages";
import { fetchAllEvents, insertAtSelection, maxEventId } from "../resumeEvents";
import { useWorkspaceStore } from "../stores/workspace";

const workspaceStore = useWorkspaceStore();

// —— 中栏对话 ——
const draft = ref("");
const listEl = ref(null);
const draftInput = ref(null);
const pendingFileRefs = ref([]);
// 仅用于界面/落库展示的原始输入（含 `/skill-name`）；请求正文仍是剥离后的消息。
const pendingDisplayMessage = ref("");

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

// —— 会话级技能 / 知识库选择 ——
const skills = ref([]);
const selectedSkillIds = ref([]);
const skillError = ref("");
const knowledgeBases = ref([]);
const selectedKbIds = ref([]);
const kbError = ref("");
const webSearchEnabled = ref(false);
const webSearchProviders = ref([]);
const webSearchDefaultProvider = ref("");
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

const conversation = useConversation({
  agent: "resume",
  // 始终提交资源数组；空数组表示清除，避免取消选择后后端沿用旧绑定。
  // 新会话首次发送时带 workspace_id（design.md D3）。
  send: (sid, message) =>
    sendResumeChatMessage(sid, message, {
      ...buildResourceExtra(sid),
      workspace_id: workspaceStore.selectedWorkspaceId,
    }),
  stream: (sid, message, options) =>
    streamAgentMessage(
      "resume",
      sid,
      message,
      {
        ...buildResourceExtra(sid),
        workspace_id: workspaceStore.selectedWorkspaceId,
      },
      options
    ),
  fetchMessages: getResumeChatMessages,
  // 每次 run 完成（发送或审批恢复）后同步 save_resume 事件：
  // 拿新简历 id / 应用暂存照片（见 handleRunCompleted）。
  onRunCompleted: handleRunCompleted,
});

const {
  messages,
  sessionId,
  loading,
  sending,
  deciding,
  busy: conversationBusy,
  errorMessage,
  suggestedActions,
  pendingApproval,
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
  startNew: clearConversation,
  sendApprovalDecision,
  loadCheckpoints,
  restoreCheckpoint,
} = conversation;

// —— 简历照片关联状态 ——
// currentResumeId：当前已知的已保存简历 id（打开简历或 save_resume 事件得到）；
// pendingPhotoAssetId：草稿阶段上传的照片，等简历保存后再落到服务端。
const currentResumeId = ref("");
const currentPhotoAssetId = ref("");
const pendingPhotoAssetId = ref("");
const lastEventId = ref(0); // 已消费的最大事件 id（增量拉取 save_resume）
const photoBusy = ref(false);
const photoError = ref("");
const photoInput = ref(null);

// —— “插入图片”上传并插入 `![说明](asset://<id>)` ——
const insertBusy = ref(false);
const insertError = ref("");
const insertInput = ref(null);

const hasPhoto = computed(
  () => Boolean(currentPhotoAssetId.value || pendingPhotoAssetId.value)
);

// 照片操作代次：resetPhotoState() 递增，使进行中的上传/清除结果作废，
// 避免切换会话后把照片写到新会话的简历上或污染新会话的界面状态。
let photoFlowGeneration = 0;

/** 重置简历照片关联状态（新草稿 / 切换会话都必须清掉，避免跨会话串数据）。 */
function resetPhotoState() {
  photoFlowGeneration += 1;
  currentResumeId.value = "";
  currentPhotoAssetId.value = "";
  pendingPhotoAssetId.value = "";
  lastEventId.value = 0;
  photoError.value = "";
  photoBusy.value = false;
}

/**
 * 会话加载后把事件游标推进到当前最大 id：只取事件、不扫描 save_resume，
 * 保证历史里的旧保存不会被当成当前 run 的结果（也不会把 pending 照片写到旧简历）。
 */
async function advanceLastEventId(sid) {
  let events;
  try {
    events = await fetchAllEvents({
      fetchPage: (cursor, limit) =>
        getAgentEvents("resume", sid, { afterId: cursor, limit }),
      isStale: () => sid !== sessionId.value,
      afterId: lastEventId.value,
    });
  } catch {
    return; // 游标初始化失败不阻塞会话加载
  }
  if (events === null || sid !== sessionId.value) return;
  lastEventId.value = maxEventId(events, lastEventId.value);
}

/** 新建草稿：清空对话并重置简历/照片关联（工作区壳层也走这里）。 */
function startNew() {
  clearConversation();
  resetPhotoState();
}

/**
 * 加载已有会话：先重置照片关联（pending 照片不能写到错简历），加载成功后把
 * lastEventId 推进到该会话当前最大事件 id，后续 run 只消费增量事件。
 */
async function loadSessionAndReset(id) {
  resetPhotoState();
  const result = await conversation.loadSession(id);
  if (id && sessionId.value === id) await advanceLastEventId(id);
  return result;
}

// —— 工作区壳层：侧栏、会话列表、query/本地存储恢复（tasks 5.1/5.2/5.5） ——
const shell = useWorkspaceShell({
  agent: "resume",
  // 包装 startNew / loadSession：壳层内部的切换工作区、新会话、无效会话回退、
  // 以及侧栏/URL 加载已有会话，都同步重置简历照片状态。
  conversation: { ...conversation, startNew, loadSession: loadSessionAndReset },
});
const {
  workspaces,
  sessions,
  selectedWorkspaceId,
  selectedWorkspace,
  loadingWorkspaces,
  loadingSessions,
  workspacesError,
  sessionsError,
  actionError: shellActionError,
  sessionError,
  initialize: initializeWorkspace,
  selectWorkspace: selectWorkspaceById,
  openSession: openWorkspaceSession,
  newSession: startWorkspaceSession,
  refreshSessions,
  retryWorkspaces,
  retrySessions,
} = shell;

// —— 工作区弹窗（删除确认 / 移动会话 / 文件抽屉） ——
const panels = useWorkspacePanels({
  agent: "resume",
  currentSessionId: () => conversation.sessionId.value,
});
const {
  actionError: panelsActionError,
  deleteTarget,
  deleteBusy,
  deleteError,
  deleteSessions,
  moveTarget,
  moveBusy,
  moveError,
  renameTarget,
  renameBusy,
  renameError,
  filesOpen,
  createWorkspace: createWorkspaceAction,
  renameWorkspace: renameWorkspaceAction,
  requestDelete,
  closeDelete,
  confirmDelete: confirmWorkspaceDelete,
  requestMove,
  closeMove,
  confirmMove,
  requestRename,
  closeRename,
  confirmRename,
  openFiles,
  closeFiles,
} = panels;

const sidebarError = computed(
  () => shellActionError.value || panelsActionError.value
);

function onRenameWorkspace({ id, name }) {
  renameWorkspaceAction(id, name);
}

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
  return { ...parsed, checkpointId: checkpoint ? checkpoint.id : "" };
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

function buildResourceExtra(sid) {
  return {
    skill_ids: selectedSkillIds.value,
    kb_ids: selectedKbIds.value,
    // 新会话随首条消息提交；已有会话的切换已经 PATCH 到资源接口。
    // 能力不可用时也不提交，由后端保持默认关闭。
    web_search:
      sid || !webSearchEnabled.value ? undefined : webSearch.value,
    web_search_provider:
      sid || !webSearchProvider.value ? undefined : webSearchProvider.value,
    // 本轮消息中 `@path` 提取出的工作区相对路径（design.md D1）
    file_refs: pendingFileRefs.value,
    // 本轮消息中 `@session:<id>` 提取出的会话引用。
    session_refs: extractSessionRefs(pendingDisplayMessage.value),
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

// `/` 自动补全：命中技能时写入会话选择，发送前剥离前缀
const { menuOpen, filteredSkills, selectSkill, consume, needsTextHint } =
  useSkillCommand({
    draft,
    skills,
    onAddSkill: (id) => {
      if (id && !selectedSkillIds.value.includes(id)) selectedSkillIds.value.push(id);
    },
  });

async function loadSkills() {
  try {
    const data = await listSkills();
    skills.value = Array.isArray(data)
      ? data.filter(
          (skill) =>
            skill && skill.status === "active" && (skill.owned || skill.shared)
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
          (kb) => kb && kb.status === "active" && (kb.owned || kb.shared)
        )
      : [];
  } catch (error) {
    kbError.value =
      error && error.message ? error.message : "加载知识库失败";
  }
}

// 恢复/切换会话后同步该会话已绑定的技能、知识库与联网搜索（以服务端为准）
watch(sessionId, async (sid) => {
  if (!sid) return;
  try {
    const data = await getAgentResources("resume", sid);
    if (sid !== sessionId.value) return; // 期间又切换了会话：丢弃迟到结果
    selectedSkillIds.value = Array.isArray(data && data.skill_ids)
      ? data.skill_ids
      : [];
    selectedKbIds.value = Array.isArray(data && data.kb_ids) ? data.kb_ids : [];
    webSearch.value = Boolean(data && data.web_search);
    webSearchProvider.value = (data && data.web_search_provider) || "";
    webSearchError.value = "";
    webSearchProviderError.value = "";
  } catch {
    // 资源读取失败不阻塞对话
  }
});

watch(webSearchEnabled, async (enabled) => {
  if (!enabled) {
    webSearch.value = false;
    webSearchProvider.value = "";
    return;
  }
  if (!sessionId.value) return;
  try {
    const sid = sessionId.value;
    const data = await getAgentResources("resume", sid);
    if (sid !== sessionId.value) return;
    webSearch.value = Boolean(data && data.web_search);
    webSearchProvider.value = (data && data.web_search_provider) || "";
  } catch {
    // 能力刚可用时读取失败不阻塞对话
  }
});

async function loadWebSearchCapability() {
  try {
    const agents = await listAgents();
    const resume = Array.isArray(agents)
      ? agents.find((item) => item && item.name === "resume")
      : null;
    webSearchEnabled.value = Boolean(
      resume && resume.capabilities && resume.capabilities.web_search
    );
    webSearchProviders.value =
      resume &&
      resume.capabilities &&
      Array.isArray(resume.capabilities.web_search_providers)
        ? resume.capabilities.web_search_providers
        : [];
    webSearchDefaultProvider.value =
      (resume &&
        resume.capabilities &&
        resume.capabilities.web_search_default_provider) ||
      "";
  } catch {
    webSearchEnabled.value = false;
    webSearchProviders.value = [];
    webSearchDefaultProvider.value = "";
  }
}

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
    const data = await updateAgentResources("resume", sid, {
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
    const data = await updateAgentResources("resume", sid, {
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

// 用户继续输入时清掉"/技能后需要正文"的提示
watch(draft, () => {
  if (skillHint.value) skillHint.value = "";
});

// —— 左栏简历列表 ——
const resumes = ref([]);
const resumeListError = ref("");
const listLoading = ref(false);
const openingId = ref(""); // 正在打开的简历 id
const deletingId = ref(""); // 正在删除的简历 id

// 打开简历序列（getResume → startNew → 注入首条消息）期间整体置忙：
// 输入框与发送禁用，避免交错场景（取详情期间手动发送 / 打开期间再点击）静默丢消息
const busy = computed(() => conversationBusy.value || !!openingId.value);

// 当前打开的简历（用于预览种子与"删除后重置工作台"判断）
const openResume = ref(null); // {id, title, content}
const openError = ref("");

// —— 右栏预览 ——
const previewMarkdown = computed(() => {
  const extracted = extractResumeMarkdown(messages.value);
  if (extracted) return extracted;
  // 注入的简历内容是 user 角色：在 assistant 产出新简历之前，预览显示已打开的简历
  return openResume.value ? openResume.value.content : "";
});

// —— 简历照片：上传 / 清除 ——
function triggerPhotoPick() {
  if (busy.value || photoBusy.value) return;
  photoError.value = "";
  if (photoInput.value) photoInput.value.click();
}

async function onPhotoSelected(event) {
  const input = event && event.target;
  const file = input && input.files && input.files[0];
  // 清空 input，允许重复选择同一文件
  if (input) input.value = "";
  if (!file || photoBusy.value) return;
  // 在第一个 await 之前固定目标：期间切换会话（reset 递增代次）就整体丢弃
  const generation = photoFlowGeneration;
  const resumeId = currentResumeId.value;
  photoBusy.value = true;
  photoError.value = "";
  try {
    const asset = await uploadAsset(file);
    if (generation !== photoFlowGeneration) return;
    const id = asset && asset.id;
    if (!id) throw new Error("上传失败：未返回资产 id");
    // 开始时没有简历、但上传期间 save_resume 已完成（currentResumeId 变已知）：
    // 直接写入该简历，不再只在界面上暂存（否则刷新/后处理时机不对会丢照片）。
    // 开始时已有简历则沿用捕获的 id，绝不写切换后的新会话简历。
    const targetResumeId = resumeId || currentResumeId.value;
    if (targetResumeId) {
      await setResumePhoto(targetResumeId, id);
      if (generation !== photoFlowGeneration) return;
      currentPhotoAssetId.value = id;
      pendingPhotoAssetId.value = "";
    } else {
      // 草稿：先暂存，预览用本地签发 URL，等 save_resume 事件后再落地
      pendingPhotoAssetId.value = id;
    }
  } catch (error) {
    if (generation !== photoFlowGeneration) return;
    photoError.value = error && error.message ? error.message : "照片上传失败";
  } finally {
    // 只有本代次仍是当前代次时才解除忙碌，避免覆盖新会话的进行中操作
    if (generation === photoFlowGeneration) photoBusy.value = false;
  }
}

// —— “插入图片”：上传作品图并把受控引用写进输入框 ——
function triggerInsertPick() {
  if (busy.value || insertBusy.value) return;
  insertError.value = "";
  if (insertInput.value) insertInput.value.click();
}

/** 在输入框光标处插入引用（有选区时替换选区）；没有输入框时追加到草稿。 */
function insertAssetRef(id) {
  const snippet = `![说明](asset://${id})`;
  const el = draftInput.value;
  const start =
    el && typeof el.selectionStart === "number" ? el.selectionStart : null;
  const end = el && typeof el.selectionEnd === "number" ? el.selectionEnd : null;
  const result = insertAtSelection(draft.value, start, end, snippet);
  draft.value = result.text;
  if (el) {
    nextTick(() => {
      el.focus();
      el.setSelectionRange(result.cursor, result.cursor);
    });
  }
}

async function onInsertImageSelected(event) {
  const input = event && event.target;
  const file = input && input.files && input.files[0];
  // 清空 input，允许重复选择同一文件
  if (input) input.value = "";
  if (!file || insertBusy.value) return;
  insertBusy.value = true;
  insertError.value = "";
  try {
    const asset = await uploadAsset(file);
    const id = asset && asset.id;
    if (!id) throw new Error("上传失败：未返回资产 id");
    insertAssetRef(id);
  } catch (error) {
    insertError.value = error && error.message ? error.message : "图片插入失败";
  } finally {
    insertBusy.value = false;
  }
}

async function clearPhoto() {
  if (photoBusy.value) return;
  const generation = photoFlowGeneration;
  const resumeId = currentResumeId.value;
  photoError.value = "";
  if (!resumeId) {
    // 草稿：只是丢掉暂存照片
    pendingPhotoAssetId.value = "";
    return;
  }
  photoBusy.value = true;
  try {
    await setResumePhoto(resumeId, "");
    if (generation !== photoFlowGeneration) return;
    currentPhotoAssetId.value = "";
  } catch (error) {
    if (generation !== photoFlowGeneration) return;
    photoError.value = error && error.message ? error.message : "清除照片失败";
  } finally {
    if (generation === photoFlowGeneration) photoBusy.value = false;
  }
}

/**
 * 一次 run 完成后增量拉取事件：发现成功的 save_resume 就更新 currentResumeId，
 * 并把草稿阶段暂存的照片写到该简历上。
 */
async function handleRunCompleted({ sessionId: sid, runId } = {}) {
  // 只处理当前会话，避免切换会话后迟到回调污染状态
  if (!sid || sid !== sessionId.value) return;
  let events;
  try {
    // 分页拉全增量：一次只取一页时，长会话会把旧的 save_resume 当成当前结果，
    // 从而把 pending 照片写到错误简历。
    events = await fetchAllEvents({
      fetchPage: (cursor, limit) =>
        getAgentEvents("resume", sid, { afterId: cursor, limit }),
      isStale: () => sid !== sessionId.value,
      afterId: lastEventId.value,
    });
  } catch {
    return; // 事件拉取失败不影响对话
  }
  // fetchAllEvents 在切换会话时返回 null
  if (events === null || sid !== sessionId.value) return;
  lastEventId.value = maxEventId(events, lastEventId.value);

  // 有 runId 时只看本次 run 的事件：即使游标初始化失败/从 0 拉取，
  // 也不会把历史里的旧 save_resume 当成本次结果。
  const saved = findSavedResume(runId ? eventsForRun(events, runId) : events);
  if (!saved) return;
  currentResumeId.value = saved.id;

  const pending = pendingPhotoAssetId.value;
  if (!pending) return;
  try {
    await setResumePhoto(saved.id, pending);
    if (sid !== sessionId.value) return;
    currentPhotoAssetId.value = pending;
    pendingPhotoAssetId.value = "";
    photoError.value = "";
  } catch (error) {
    if (sid !== sessionId.value) return;
    photoError.value = error && error.message ? error.message : "照片保存失败";
  }
}

watch(
  // 消息数变化或最后一条正文/思考增长（流式增量）都滚到底部
  () => [
    messages.value.length,
    messages.value[messages.value.length - 1]?.content?.length || 0,
    messages.value[messages.value.length - 1]?.reasoning?.length || 0,
  ],
  async () => {
    await nextTick();
    if (listEl.value) listEl.value.scrollTop = listEl.value.scrollHeight;
  }
);

async function refreshResumes() {
  listLoading.value = true;
  resumeListError.value = "";
  try {
    const data = await listResumes();
    resumes.value = Array.isArray(data && data.data) ? data.data : [];
  } catch (error) {
    resumeListError.value = error && error.message ? error.message : "简历列表加载失败";
  } finally {
    listLoading.value = false;
  }
}

async function onKeydown(event) {
  if (shouldSendOnEnter(event)) {
    event.preventDefault();
    submit();
  }
}

function submit() {
  const text = draft.value;
  // 照片上传/写入未完成时不发送：避免 run 完成事件先落地、照片却还没关联。
  if (!text.trim() || busy.value || photoBusy.value) return;
  // 新会话首次发送必须带 workspace_id；工作区尚未就绪时不发送
  // （已有会话由后端按会话所属工作区校验，侧栏故障时仍可继续对话）
  if (!sessionId.value && !workspaceStore.selectedWorkspaceId) {
    sessionError.value = "工作区尚未加载完成，请稍后重试。";
    return;
  }
  sessionError.value = "";
  const result = consume();
  if (result.needsText) {
    // 只有 `/技能名`、没有正文：提示且不发送
    skillHint.value = needsTextHint;
    return;
  }
  skillHint.value = "";
  // 先记录本轮引用与展示文本再清空草稿（buildResourceExtra 在发送时读取）。
  // 原始输入用于消息气泡（技能/文件/会话引用 chip）；请求正文仍用 result.message。
  pendingDisplayMessage.value = text.trim();
  pendingFileRefs.value = extractRefs(draft.value);
  closePicker();
  draft.value = "";
  sendResumeMessage(result.message, {
    displayText: pendingDisplayMessage.value,
    skills: selectedSkills.value,
    sessionRefs: sessionRefsFromDisplay(pendingDisplayMessage.value),
  });
}

/** 点击建议动作按钮：message 走同一条发送路径，按钮随发送消失 */
function onSuggested(action) {
  if (busy.value || !action || !action.message) return;
  sendResumeMessage(action.message, { skills: selectedSkills.value });
}

/**
 * 发送包装：复用共享发送逻辑，成功结束后刷新左栏列表——
 * "对话让它保存 → 左栏出现"不刷新页面即可成立。
 */
async function sendResumeMessage(text, { displayText, skills, sessionRefs } = {}) {
  try {
    await sendUserMessage(text, { displayText, skills, sessionRefs });
  } finally {
    pendingFileRefs.value = [];
    pendingDisplayMessage.value = "";
  }
  refreshResumes();
  // 首次发送后侧栏出现新会话；已有会话则刷新更新时间排序
  refreshSessions();
}

/**
 * 打开一份简历：取全文 → 新建会话 → 首条消息走同一条发送路径。
 * 预览立即用简历全文做种子（openResume）。
 * busy（= sending || openingId）保证整个序列互斥：
 * - 点击时若有发送进行中，按钮已禁用 + 入口守卫，不会与手动发送交错；
 * - 取详情期间输入框与发送禁用，startNew() 清空不会打断任何请求；
 * - 注入的首条消息一定被发出，不会静默丢弃。
 */
async function openResumeItem(item) {
  if (openingId.value || busy.value) return;
  // 新会话首次发送必须带 workspace_id；工作区尚未就绪时不发送
  if (!workspaceStore.selectedWorkspaceId) {
    openError.value = "工作区尚未加载完成，请稍后重试。";
    return;
  }
  sessionError.value = "";
  openError.value = "";
  errorMessage.value = "";
  skillHint.value = "";
  openingId.value = item.id;
  try {
    const data = await getResume(item.id);
    if (!data || data.success === false) {
      openError.value = (data && data.error) || "简历内容加载失败";
      return;
    }
    const detail = data.data;
    if (!detail || typeof detail.content !== "string") {
      openError.value = "简历内容为空";
      return;
    }
    openResume.value = { id: detail.id, title: detail.title, content: detail.content };
    // 新会话：清掉旧对话（含存储 key）。
    // busy 已保证进入这里时没有进行中的手动发送（sending=false）；
    // 取详情期间输入与发送都被禁用，clear() 不会与任何发送交错。
    startNew();
    // 照片关联必须在 startNew()（会重置这些 refs）之后设置
    currentResumeId.value = detail.id;
    currentPhotoAssetId.value = detail.photo_asset_id || "";
    pendingPhotoAssetId.value = "";
    // 首条消息与用户手动输入走完全相同的路径（乐观气泡 → 发送 → 回复）
    const first = `这是我的简历《${detail.title}》，以下是内容，请基于它继续优化：\n\n${detail.content}`;
    await sendUserMessage(first, { skills: selectedSkills.value });
  } catch (error) {
    openError.value = error && error.message ? error.message : "简历打开失败";
  } finally {
    openingId.value = "";
  }
}

function confirmDelete(item) {
  if (deleteDisabled(item)) return;
  // confirm 是 brief 明确要求的交互
  if (!window.confirm(`确定删除简历《${item.title}》吗？`)) return;
  doDelete(item);
}

async function doDelete(item) {
  deletingId.value = item.id;
  try {
    const data = await deleteResume(item.id);
    if (data && data.success === false) {
      resumeListError.value = data.error || "删除失败";
      return;
    }
    // 刷新列表；删的是当前打开的简历则重置工作台
    await refreshResumes();
    if (openResume.value && openResume.value.id === item.id) {
      openResume.value = null;
      startNew();
    }
  } catch (error) {
    resumeListError.value = error && error.message ? error.message : "删除失败";
  } finally {
    deletingId.value = "";
  }
}

/** 删除按钮禁用条件：整体置忙（发送/打开进行中），或删除进行中 */
function deleteDisabled(item) {
  return busy.value || !!deletingId.value;
}

function fmtDate(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

onMounted(() => {
  // 工作区壳层负责从 ?workspace=&session= 恢复会话（含 workspace_id 校验）
  initializeWorkspace();
  refreshResumes();
  loadSkills();
  loadKnowledgeBases();
  loadWebSearchCapability();
});
</script>

<template>
  <div class="workspace-layout">
    <WorkspaceSidebar
      :workspaces="workspaces"
      :selected-id="selectedWorkspaceId"
      :sessions="sessions"
      agent="resume"
      :active-session-id="sessionId"
      :loading-workspaces="loadingWorkspaces"
      :loading-sessions="loadingSessions"
      :workspaces-error="workspacesError"
      :sessions-error="sessionsError"
      :action-error="sidebarError"
      :busy="busy"
      @select-workspace="selectWorkspaceById"
      @create-workspace="createWorkspaceAction"
      @rename-workspace="onRenameWorkspace"
      @delete-workspace="requestDelete"
      @open-session="openWorkspaceSession"
      @new-session="startWorkspaceSession"
      @move-session="requestMove"
      @rename-session="requestRename"
      @open-files="openFiles"
      @retry-workspaces="retryWorkspaces"
      @retry-sessions="retrySessions"
    />

    <main class="resume-page">
    <!-- 左栏：简历列表 -->
    <aside class="col-list">
      <header class="col-head">
        <h2>我的简历</h2>
      </header>

      <div v-if="listLoading" class="hint">加载中…</div>
      <div v-else-if="resumeListError" class="hint error-text">{{ resumeListError }}</div>
      <div v-else-if="resumes.length === 0" class="hint">还没有简历。在右侧对话中让 AI 保存简历后，这里会出现列表。</div>

      <ul v-else class="resume-items">
        <li
          v-for="item in resumes"
          :key="item.id"
          class="resume-item"
          :class="{ active: openResume && openResume.id === item.id }"
        >
          <button
            type="button"
            class="resume-open"
            :disabled="busy"
            @click="openResumeItem(item)"
          >
            <span class="resume-title">{{ item.title }}</span>
            <span class="resume-date">{{ fmtDate(item.updated_at || item.created_at) }}</span>
          </button>
          <button
            type="button"
            class="resume-delete"
            :disabled="deleteDisabled(item)"
            :title="deletingId === item.id ? '删除中…' : '删除'"
            @click="confirmDelete(item)"
          >
            {{ deletingId === item.id ? "…" : "删" }}
          </button>
        </li>
      </ul>
    </aside>

    <!-- 中栏：对话 -->
    <section class="col-chat">
      <header class="col-head chat-title">
        <h2>
          对话
          <span v-if="openResume" class="open-tag">《{{ openResume.title }}》</span>
        </h2>
        <div class="chat-head-actions">
          <SessionModelControls kind="resume" :session-id="sessionId" :disabled="busy" />
          <SkillPicker
            v-model="selectedSkillIds"
            :skills="skills"
            :disabled="busy"
            :error="skillError"
          />
          <KnowledgePicker
            v-model="selectedKbIds"
            :knowledge-bases="knowledgeBases"
            :disabled="busy"
            :error="kbError"
          />
          <WebSearchToggle
            v-if="webSearchEnabled"
            :model-value="webSearch"
            :disabled="busy"
            :saving="webSearchSaving"
            :hint="webSearchError"
            @update:model-value="onWebSearchToggle"
          />
          <WebSearchProviderSelect
            v-if="webSearchEnabled && webSearchProviders.length > 1"
            :model-value="webSearchProvider"
            :providers="webSearchProviders"
            :default-provider="webSearchDefaultProvider"
            :disabled="busy"
            :saving="webSearchProviderSaving"
            :hint="webSearchProviderError"
            @update:model-value="onWebSearchProviderChange"
          />
          <button
            type="button"
            class="btn btn-secondary btn-new"
            :disabled="busy"
            @click="toggleCheckpoints"
          >
            检查点
          </button>
        </div>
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
      <div ref="listEl" class="chat-list">
        <div v-if="loading" class="hint">正在加载历史会话…</div>
        <div v-else-if="messages.length === 0" class="hint">
          从左侧选择一份简历继续优化，或直接粘贴简历素材让 AI 生成 Markdown。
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
            :turn-skills="m.turnSkills"
          />
          <ActionStep
            v-for="cp in toolStepsForMessage(checkpoints, m.id)"
            :key="cp.id"
            kind="tool"
            :title="toolStepTitle(cp)"
            :checkpoint-id="cp.id"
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
          :restoring="restoringCheckpointId === cp.id"
          @restore="restoreCheckpoint"
        />
        <ApprovalCard
          v-if="pendingApproval"
          :approval="pendingApproval"
          :busy="deciding"
          @decide="onApprovalDecide"
        />
        <div v-if="activeTool" class="hint thinking tool-status">
          正在执行 {{ activeTool.tool || "工具" }}…
        </div>
        <div v-else-if="sending" class="hint thinking">对方正在输入…</div>
        <div v-else-if="deciding" class="hint thinking">正在恢复运行…</div>
      </div>

      <div v-if="openError" class="error-bar" role="alert">{{ openError }}</div>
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

      <footer class="composer">
        <FileReferencePicker
          :open="pickerOpen"
          :workspace-id="workspaceStore.selectedWorkspaceId"
          :query="pickerQuery"
          :sessions="workspaceStore.sessions"
          :current-session-id="sessionId"
          @select="selectFile"
          @select-session="selectSession"
          @close="closePicker"
        />
        <textarea
          ref="draftInput"
          v-model="draft"
          rows="2"
          placeholder="输入消息，Enter 发送，Shift+Enter 换行"
          :disabled="busy"
          @input="handleInput"
          @keydown="onKeydown"
        ></textarea>
        <button
          v-if="sending"
          type="button"
          class="btn btn-secondary btn-cancel"
          :disabled="photoBusy"
          @click="cancelStream"
        >
          取消
        </button>
        <button
          type="button"
          class="btn btn-primary btn-send"
          :disabled="busy || photoBusy || !draft.trim()"
          @click="submit"
        >
          {{ sending ? "发送中…" : deciding ? "处理中…" : "发送" }}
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
    </section>

    <!-- 右栏：Markdown 预览 + 照片关联 -->
    <section class="col-preview">
      <div class="photo-bar">
        <span class="photo-bar-label">照片</span>
        <button
          type="button"
          class="btn btn-secondary btn-photo"
          :disabled="busy || photoBusy"
          @click="triggerPhotoPick"
        >
          {{ photoBusy ? "处理中…" : hasPhoto ? "更换照片" : "上传照片" }}
        </button>
        <button
          v-if="hasPhoto"
          type="button"
          class="btn btn-secondary btn-photo"
          :disabled="busy || photoBusy"
          @click="clearPhoto"
        >
          清除
        </button>
        <button
          type="button"
          class="btn btn-secondary btn-photo"
          :disabled="busy || insertBusy"
          @click="triggerInsertPick"
        >
          {{ insertBusy ? "插入中…" : "插入图片" }}
        </button>
        <span v-if="photoError" class="photo-bar-error" role="alert">{{ photoError }}</span>
        <span v-if="insertError" class="photo-bar-error" role="alert">{{ insertError }}</span>
        <input
          ref="photoInput"
          type="file"
          class="photo-input"
          accept="image/png,image/jpeg,image/webp,image/gif"
          @change="onPhotoSelected"
        />
        <input
          ref="insertInput"
          type="file"
          class="photo-input"
          accept="image/png,image/jpeg,image/webp,image/gif"
          @change="onInsertImageSelected"
        />
      </div>
      <div class="preview-host">
        <ResumePreview
          :markdown="previewMarkdown"
          :photo-asset-id="currentPhotoAssetId || pendingPhotoAssetId"
        />
      </div>
    </section>
    </main>
  </div>

  <WorkspaceFilesDrawer
    :open="filesOpen"
    :workspace-id="selectedWorkspaceId"
    :workspace-name="selectedWorkspace ? selectedWorkspace.name : ''"
    @close="closeFiles"
  />
  <WorkspaceDeleteDialog
    :open="Boolean(deleteTarget)"
    :workspace="deleteTarget"
    :sessions="deleteSessions"
    :busy="deleteBusy"
    :error="deleteError"
    @close="closeDelete"
    @confirm="confirmWorkspaceDelete"
    @move-session="requestMove"
  />
  <MoveSessionDialog
    :open="Boolean(moveTarget)"
    :session="moveTarget"
    :workspaces="workspaces"
    :current-workspace-id="selectedWorkspaceId"
    :busy="moveBusy"
    :error="moveError"
    @close="closeMove"
    @confirm="confirmMove"
  />
  <SessionRenameDialog
    :open="Boolean(renameTarget)"
    :session="renameTarget"
    :busy="renameBusy"
    :error="renameError"
    @close="closeRename"
    @confirm="confirmRename"
  />
</template>

<style scoped>
.workspace-layout {
  height: calc(100vh - var(--topbar-h)); /* 顶栏 48px + 1px 边框 */
  display: flex;
  min-width: 0;
}

.resume-page {
  flex: 1;
  height: 100%;
  display: grid;
  grid-template-columns: 230px minmax(0, 1fr) 36%;
  min-width: 0;
}

.col-list {
  border-right: 1px solid #e5e7eb;
  background: #fff;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.col-chat {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  padding: 0 16px;
}

.col-preview {
  border-left: 1px solid #e5e7eb;
  background: #fff;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

/* 照片工具栏：与预览头部同底色，视觉上合并为一条 */
.photo-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 14px;
  background: #fafbfc;
}

.photo-bar-label {
  font-size: 13px;
  font-weight: 600;
  color: #1f2329;
}

.btn-photo {
  padding: 4px 10px;
  font-size: 12px;
  flex-shrink: 0;
}

.photo-input {
  display: none;
}

.photo-bar-error {
  flex: 1 1 100%;
  font-size: 12px;
  color: #b42318;
}

.preview-host {
  flex: 1;
  min-height: 0;
}

.col-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 14px;
  border-bottom: 1px solid #e5e7eb;
  background: #fafbfc;
}

.col-head h2 {
  font-size: 14px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.btn-new {
  padding: 5px 12px;
  font-size: 13px;
  flex-shrink: 0;
}

.open-tag {
  font-weight: 400;
  color: #6b7280;
  font-size: 13px;
}

.hint {
  text-align: center;
  color: #8a919f;
  font-size: 13px;
  padding: 10px 0;
}

.error-text {
  color: #b42318;
}

/* 简历列表 */
.resume-items {
  list-style: none;
  margin: 0;
  padding: 8px;
  overflow-y: auto;
  flex: 1;
}

.resume-item {
  display: flex;
  align-items: stretch;
  gap: 6px;
  margin-bottom: 6px;
}

.resume-item.active .resume-open {
  border-color: #3370ff;
  background: #f0f5ff;
}

.resume-open {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  padding: 8px 10px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
  text-align: left;
  transition: border-color 0.15s ease;
}

.resume-open:hover:not(:disabled) {
  border-color: #3370ff;
}

.resume-open:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.resume-title {
  font-size: 14px;
  color: #1f2329;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.resume-date {
  font-size: 12px;
  color: #8a919f;
}

.resume-delete {
  flex-shrink: 0;
  width: 32px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
  color: #b42318;
  font-size: 12px;
  transition: border-color 0.15s ease;
}

.resume-delete:hover:not(:disabled) {
  border-color: #b42318;
  background: #fdf0f1;
}

.resume-delete:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

/* 中栏对话（与统一对话页相同的结构） */
.chat-title {
  justify-content: space-between;
  flex-wrap: wrap;
  border-bottom: 1px solid #e5e7eb;
}

.chat-head-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.chat-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 8px 0 16px;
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

.error-bar {
  margin-bottom: 8px;
  padding: 8px 12px;
  border: 1px solid #f5c2c7;
  border-radius: 6px;
  background: #fdf0f1;
  color: #b42318;
  font-size: 13px;
}

.skill-hint {
  margin-bottom: 8px;
  padding: 6px 12px;
  border: 1px solid #fde68a;
  border-radius: 6px;
  background: #fffbeb;
  color: #92400e;
  font-size: 13px;
}

.composer {
  position: relative;
  display: flex;
  align-items: flex-end;
  gap: 10px;
  padding: 10px 0 14px;
  border-top: 1px solid #e5e7eb;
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

.btn-cancel {
  min-width: 64px;
}

.tool-status {
  color: var(--brand-600);
}

/* 窄屏：工作区侧栏改为抽屉，主区占满宽度 */
@media (max-width: 900px) {
  .workspace-layout {
    display: block;
    height: auto;
  }
}

/* 低于 960px：纵向堆叠（列表横条 → 对话 → 预览） */
@media (max-width: 960px) {
  .resume-page {
    display: flex;
    flex-direction: column;
    height: auto;
    min-height: calc(100vh - var(--topbar-h));
  }

  .col-list {
    border-right: none;
    border-bottom: 1px solid #e5e7eb;
    max-height: 220px;
  }

  .resume-items {
    display: flex;
    gap: 8px;
    overflow-x: auto;
    overflow-y: hidden;
    padding: 8px 12px;
  }

  .resume-item {
    flex-shrink: 0;
    width: 180px;
    margin-bottom: 0;
  }

  .col-chat {
    min-height: 60vh;
    padding: 0 12px;
  }

  .col-preview {
    border-left: none;
    border-top: 1px solid #e5e7eb;
    min-height: 320px;
  }

  .preview-body,
  .preview-empty {
    max-height: 60vh;
  }
}
</style>
