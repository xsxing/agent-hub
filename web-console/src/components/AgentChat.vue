<script setup>
// 通用 agent 对话面板：会话通过 ?workspace=&session= 恢复。
// 由 AgentView 以 :key="agent" 渲染，切换 agent 时整体重建，避免串会话。
import { computed, nextTick, onMounted, ref, watch } from "vue";
import MessageBubble from "./MessageBubble.vue";
import SessionModelControls from "./SessionModelControls.vue";
import SkillPicker from "./SkillPicker.vue";
import KnowledgePicker from "./KnowledgePicker.vue";
import WebSearchToggle from "./WebSearchToggle.vue";
import WebSearchProviderSelect from "./WebSearchProviderSelect.vue";
import ApprovalCard from "./ApprovalCard.vue";
import ActionStep from "./ActionStep.vue";
import CheckpointPanel from "./CheckpointPanel.vue";
import ContextPanel from "./ContextPanel.vue";
import UsagePanel from "./UsagePanel.vue";
import SkillCommandMenu from "./SkillCommandMenu.vue";
import FileReferencePicker from "./FileReferencePicker.vue";
import SuggestedActions from "./SuggestedActions.vue";
import { useConversation } from "../composables/useConversation";
import { useSkillCommand } from "../composables/useSkillCommand";
import { useFileMention } from "../useFileMention";
import { extractSessionRefs } from "../fileMention";
import { useWorkspaceShell } from "../composables/useWorkspaceShell";
import {
  matchApprovalCheckpoint,
  parseApprovalMessage,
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
} from "../api/agent";
import { listSkills } from "../api/skills";
import { listKnowledgeBases } from "../api/knowledge";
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
const pendingFileRefs = ref([]);
// 仅用于界面/落库展示的原始输入（含 `/skill-name`）；请求正文仍是剥离后的消息。
const pendingDisplayMessage = ref("");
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

function buildMessageExtra(sid) {
  return {
    skill_ids: selectedSkillIds.value,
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

// 工作区壳层：会话列表与 ?workspace=&session= 恢复（不做旧 localStorage 兼容）
const shell = useWorkspaceShell({ agent: props.agent, conversation });
const {
  sessionError,
  initialize: initializeWorkspace,
  newSession: startWorkspaceSession,
  refreshSessions,
} = shell;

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

async function submit() {
  const text = draft.value;
  if (!text.trim() || busy.value) return;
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
  // 先记录本轮引用与展示文本再清空草稿（buildMessageExtra 在发送时读取）。
  // 原始输入用于消息气泡（技能/文件/会话引用 chip）；请求正文仍用 result.message。
  pendingDisplayMessage.value = text.trim();
  pendingFileRefs.value = extractRefs(draft.value);
  closePicker();
  draft.value = "";
  try {
    await sendUserMessage(result.message, {
      displayText: pendingDisplayMessage.value,
      skills: selectedSkills.value,
      sessionRefs: sessionRefsFromDisplay(pendingDisplayMessage.value),
    });
  } finally {
    pendingFileRefs.value = [];
    pendingDisplayMessage.value = "";
  }
  refreshSessions();
}
</script>

<template>
  <main class="agent-chat">
    <header class="chat-head">
      <h2>{{ sessionTitle || title || agent }}</h2>
      <div class="head-actions">
        <SessionModelControls
          kind="agent"
          :agent="agent"
          :session-id="sessionId"
          :disabled="busy"
        />
        <SkillPicker
          v-if="skillsEnabled"
          v-model="selectedSkillIds"
          :skills="skills"
          :disabled="busy"
          :error="skillError"
        />
        <KnowledgePicker
          v-if="knowledgeEnabled"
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
        @click="cancelStream"
      >
        取消
      </button>
      <button
        type="button"
        class="btn btn-primary btn-send"
        :disabled="busy || !draft.trim()"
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
  align-items: center;
  justify-content: space-between;
  padding: 10px 0;
}

.chat-head h2 {
  font-size: 15px;
  font-weight: 600;
}

.head-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 10px;
}

.btn-new {
  padding: 5px 12px;
  font-size: 13px;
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
</style>
