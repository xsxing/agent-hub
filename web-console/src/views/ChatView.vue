<script setup>
// 聊天页：工作区侧栏 + 对话主区（max-width ~800px 居中），底部固定输入区。
// - 工作区与会话通过 ?workspace=&session= 恢复，不再读写旧 localStorage 会话 id；
// - Enter 发送 / Shift+Enter 换行；发送中禁用输入按钮；
// - "新建会话"清空当前对话，首次发送时带 workspace_id；
// - 错误内联展示（不用 alert()）。
import { computed, nextTick, onMounted, ref, watch } from "vue";
import MessageBubble from "../components/MessageBubble.vue";
import SessionModelControls from "../components/SessionModelControls.vue";
import SkillPicker from "../components/SkillPicker.vue";
import KnowledgePicker from "../components/KnowledgePicker.vue";
import SkillCommandMenu from "../components/SkillCommandMenu.vue";
import ApprovalCard from "../components/ApprovalCard.vue";
import CheckpointPanel from "../components/CheckpointPanel.vue";
import ContextPanel from "../components/ContextPanel.vue";
import WorkspaceSidebar from "../components/WorkspaceSidebar.vue";
import WorkspaceFilesDrawer from "../components/WorkspaceFilesDrawer.vue";
import WorkspaceDeleteDialog from "../components/WorkspaceDeleteDialog.vue";
import MoveSessionDialog from "../components/MoveSessionDialog.vue";
import SessionRenameDialog from "../components/SessionRenameDialog.vue";
import { useConversation } from "../composables/useConversation";
import { useWorkspaceShell } from "../composables/useWorkspaceShell";
import { useWorkspacePanels } from "../composables/useWorkspacePanels";
import { useSkillCommand } from "../composables/useSkillCommand";
import { shouldSendOnEnter } from "../composables/enterToSend";
import {
  sendChatMessage,
  getChatMessages,
  getAgentResources,
} from "../api/agent";
import { listSkills } from "../api/skills";
import { listKnowledgeBases } from "../api/knowledge";
import { useAuthStore } from "../stores/auth";
import { useWorkspaceStore } from "../stores/workspace";

const auth = useAuthStore();
const workspaceStore = useWorkspaceStore();
const draft = ref("");
const listEl = ref(null);

// —— 会话级技能 / 知识库选择 ——
const skills = ref([]);
const selectedSkillIds = ref([]);
const skillError = ref("");
const knowledgeBases = ref([]);
const selectedKbIds = ref([]);
const kbError = ref("");
const skillHint = ref("");

const conversation = useConversation({
  agent: "chat",
  // 始终提交资源数组；空数组表示清除，避免取消选择后后端沿用旧绑定。
  // 新会话首次发送时带 workspace_id（design.md D3）。
  send: (sid, message) =>
    sendChatMessage(sid, message, {
      ...buildResourceExtra(),
      workspace_id: workspaceStore.selectedWorkspaceId,
    }),
  fetchMessages: getChatMessages,
});

const {
  messages,
  sessionId,
  loading,
  sending,
  deciding,
  busy,
  errorMessage,
  pendingApproval,
  checkpoints,
  checkpointsLoading,
  checkpointCreating,
  restoringCheckpointId,
  context,
  contextLoading,
  sendUserMessage,
  sendApprovalDecision,
  loadCheckpoints,
  createCheckpoint,
  restoreCheckpoint,
} = conversation;

// —— 工作区壳层：侧栏、会话列表、query/本地存储恢复（tasks 5.1/5.2/5.5） ——
const shell = useWorkspaceShell({
  agent: "chat",
  conversation,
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
  agent: "chat",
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
  confirmDelete,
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

// 聊天页标题：优先展示当前会话在工作区列表里的标题，缺失时回退「聊天」。
const activeSessionTitle = computed(() => {
  if (!sessionId.value) return "聊天";
  const found = sessions.value.find(
    (item) => item.sessionId === sessionId.value
  );
  return found && found.title ? found.title : "聊天";
});

function onRenameWorkspace({ id, name }) {
  renameWorkspaceAction(id, name);
}

const showCheckpoints = ref(false);

function onApprovalDecide({ decision, reason }) {
  sendApprovalDecision(decision, reason);
}

function toggleCheckpoints() {
  showCheckpoints.value = !showCheckpoints.value;
  if (showCheckpoints.value) loadCheckpoints();
}

function buildResourceExtra() {
  return {
    skill_ids: selectedSkillIds.value,
    kb_ids: selectedKbIds.value,
  };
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

onMounted(() => {
  // 工作区壳层负责从 ?workspace=&session= 恢复会话（含 workspace_id 校验）
  initializeWorkspace();
  loadSkills();
  loadKnowledgeBases();
});

// 恢复/切换会话后同步该会话已绑定的技能与知识库（以服务端绑定为准）
watch(sessionId, async (sid) => {
  if (!sid) return;
  try {
    const data = await getAgentResources("chat", sid);
    if (sid !== sessionId.value) return; // 期间又切换了会话：丢弃迟到结果
    selectedSkillIds.value = Array.isArray(data && data.skill_ids)
      ? data.skill_ids
      : [];
    selectedKbIds.value = Array.isArray(data && data.kb_ids) ? data.kb_ids : [];
  } catch {
    // 资源读取失败不阻塞对话
  }
});

// 用户继续输入时清掉"/技能后需要正文"的提示
watch(draft, () => {
  if (skillHint.value) skillHint.value = "";
});

// 新消息（含乐观插入的用户气泡）到达时滚到底部
watch(
  () => messages.value.length,
  async () => {
    await nextTick();
    if (listEl.value) listEl.value.scrollTop = listEl.value.scrollHeight;
  }
);

function onKeydown(event) {
  if (shouldSendOnEnter(event)) {
    event.preventDefault();
    submit();
  }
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
    // 只有 `/技能名`、没有正文：提示且不发送
    skillHint.value = needsTextHint;
    return;
  }
  skillHint.value = "";
  draft.value = "";
  await sendUserMessage(result.message);
  // 首次发送后侧栏出现新会话；已有会话则刷新更新时间排序
  refreshSessions();
}
</script>

<template>
  <div class="workspace-layout">
    <WorkspaceSidebar
      :workspaces="workspaces"
      :selected-id="selectedWorkspaceId"
      :sessions="sessions"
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

    <main class="chat-page">
      <header class="chat-head">
      <div class="chat-head-text">
        <h1 :title="activeSessionTitle">{{ activeSessionTitle }}</h1>
        <p class="chat-subtitle">在当前工作区与 AI 对话</p>
      </div>
      <div class="head-actions">
        <SessionModelControls kind="chat" :session-id="sessionId" :disabled="busy" />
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

    <ContextPanel :context="context" :loading="contextLoading" />
    <CheckpointPanel
      v-if="showCheckpoints"
      :checkpoints="checkpoints"
      :loading="checkpointsLoading"
      :creating="checkpointCreating"
      :restoring-id="restoringCheckpointId"
      @create="createCheckpoint"
      @restore="restoreCheckpoint"
      @close="showCheckpoints = false"
    />

    <div ref="listEl" class="chat-list">
      <div v-if="loading" class="hint">正在加载历史会话…</div>
      <div v-else-if="messages.length === 0" class="chat-empty">
        <div class="chat-empty-icon" aria-hidden="true">✦</div>
        <h2>开始新的对话</h2>
        <p>在左侧工作区里新建会话；同一工作区的文件会在这里共享。</p>
      </div>
      <MessageBubble
        v-for="(m, i) in messages"
        :key="i"
        :role="m.role"
        :content="m.content"
      />
      <ApprovalCard
        v-if="pendingApproval"
        :approval="pendingApproval"
        :busy="deciding"
        @decide="onApprovalDecide"
      />
      <div v-if="sending" class="hint thinking">对方正在输入…</div>
      <div v-else-if="deciding" class="hint thinking">正在恢复运行…</div>
    </div>

    <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>

    <div v-if="skillHint" class="skill-hint" role="alert">{{ skillHint }}</div>
    <SkillCommandMenu
      :open="menuOpen"
      :skills="filteredSkills"
      @select="selectSkill"
    />

    <footer class="composer">
      <textarea
        v-model="draft"
        rows="2"
        placeholder="输入消息，Enter 发送，Shift+Enter 换行"
        :disabled="busy"
        @keydown="onKeydown"
      ></textarea>
      <button
        type="button"
        class="btn btn-primary btn-send"
        :disabled="busy || !draft.trim()"
        @click="submit"
      >
        {{ sending ? "发送中…" : deciding ? "处理中…" : "发送" }}
      </button>
    </footer>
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
    @confirm="confirmDelete"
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
  height: calc(100vh - var(--topbar-h)); /* 顶栏高度 48px + 1px 边框 */
  display: flex;
  min-width: 0;
}

.chat-page {
  flex: 1;
  height: 100%;
  display: flex;
  flex-direction: column;
  max-width: 800px;
  margin: 0 auto;
  padding: 0 16px;
  min-width: 0;
}

.chat-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 0;
}

.chat-head h1 {
  font-size: 16px;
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

/* 窄屏：工作区侧栏改为抽屉，主区占满宽度 */
@media (max-width: 900px) {
  .workspace-layout {
    display: block;
    height: auto;
  }

  .chat-page {
    height: calc(100vh - var(--topbar-h));
  }
}

/* 手机宽度 */
@media (max-width: 640px) {
  .chat-page {
    padding: 0 12px;
  }

  .bubble-row .bubble {
    max-width: 88%;
  }
}

/* ---------- 视觉刷新 ---------- */
.chat-page {
  max-width: 900px;
  padding: 0 28px;
}

.chat-head {
  align-items: flex-start;
  gap: 16px;
  padding: 18px 0 12px;
}

.chat-head-text {
  flex: 1;
  min-width: 0;
}

.chat-head h1 {
  font-size: 20px;
  font-weight: 700;
  letter-spacing: -0.02em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-subtitle {
  margin: 2px 0 0;
  color: var(--text-muted);
  font-size: 12.5px;
}

.head-actions {
  gap: 8px;
  padding-top: 3px;
}

.btn-new {
  min-height: 32px;
  padding: 0 12px;
  border-radius: 9px;
  font-size: 12.5px;
}

.chat-list {
  padding: 14px 0 20px;
}

.chat-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: 52vh;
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

.error-bar {
  margin-bottom: 10px;
}

.skill-hint {
  border-radius: 10px;
}

.hint {
  padding: 14px 0;
}
</style>
