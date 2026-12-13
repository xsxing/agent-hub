<script setup>
// 通用 agent 页：从 GET /api/agents 加载可用 agent，切换后按 agent 隔离会话。
// 选择持久化在 localStorage（agent_runtime_agent_name）；路由 /agents/:name? 可直达。
import { computed, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import AgentChat from "../components/AgentChat.vue";
import WorkspaceSidebar from "../components/WorkspaceSidebar.vue";
import WorkspaceFilesDrawer from "../components/WorkspaceFilesDrawer.vue";
import WorkspaceDeleteDialog from "../components/WorkspaceDeleteDialog.vue";
import MoveSessionDialog from "../components/MoveSessionDialog.vue";
import SessionRenameDialog from "../components/SessionRenameDialog.vue";
import { listAgents } from "../api/agent";
import { useWorkspaceStore } from "../stores/workspace";
import { useWorkspacePanels } from "../composables/useWorkspacePanels";
import { sessionRoute } from "../composables/useWorkspaceShell";

const route = useRoute();
const router = useRouter();
const store = useWorkspaceStore();
// 子组件暴露 newSession()：即使 URL 已经无 session，也要清空输入框与附件。
const chatRef = ref(null);

const {
  actionError,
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
  createWorkspace,
  renameWorkspace,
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
} = useWorkspacePanels({
  agent: () => selected.value || selectedAgentName(),
  currentSessionId: () =>
    typeof route.query.session === "string" ? route.query.session : "",
});

// 侧栏高亮：直接来自可分享的 URL 状态
const activeSessionId = computed(() =>
  typeof route.query.session === "string" ? route.query.session : ""
);

// 当前会话标题：侧栏会话列表里已有 AI 标题/回退标题
const activeSessionTitle = computed(() => {
  const sid = activeSessionId.value;
  if (!sid) return "";
  const found = store.sessions.find((session) => session.sessionId === sid);
  return found ? found.title : "";
});

function selectedAgentName() {
  return typeof route.params.name === "string" ? route.params.name : "";
}

function onRenameWorkspace({ id, name }) {
  renameWorkspace(id, name);
}

async function onSelectWorkspace(id) {
  // store 会持久化选择并同步 ?workspace=（并移除 ?session=）
  await store.selectWorkspace(id);
}

function onNewSession() {
  if (chatRef.value && typeof chatRef.value.newSession === "function") {
    chatRef.value.newSession();
    return;
  }
  store.syncUrl("");
}

function onOpenSession(session) {
  if (!session) return;
  const targetAgent = session.agent || selected.value;
  if (!targetAgent) return;
  router.push(
    sessionRoute(
      targetAgent,
      session.workspaceId || store.selectedWorkspaceId,
      session.sessionId
    )
  );
}

async function retryWorkspaces() {
  await store.loadWorkspaces();
}

async function retrySessions() {
  await store.loadSessions();
}

const agents = ref([]);
const selected = ref("");
const loading = ref(true);
const errorMessage = ref("");

const STORAGE_KEY = "agent_runtime_agent_name";

function readStored() {
  try {
    return window.localStorage.getItem(STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

function storeAgent(name) {
  try {
    if (name) window.localStorage.setItem(STORAGE_KEY, name);
    else window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // localStorage 不可用时只保留内存态
  }
}

function currentTitle() {
  const found = agents.value.find((item) => item.name === selected.value);
  return found ? found.title : "";
}

function currentCapabilities() {
  const found = agents.value.find((item) => item.name === selected.value);
  return (found && found.capabilities) || {};
}

async function load() {
  try {
    const data = await listAgents();
    agents.value = Array.isArray(data) ? data : [];
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "加载 agent 列表失败";
  } finally {
    loading.value = false;
  }
  const candidates = [
    typeof route.params.name === "string" ? route.params.name : "",
    readStored(),
    ...agents.value.map((item) => item.name),
  ];
  selected.value = candidates.find((name) =>
    agents.value.some((item) => item.name === name)
  ) || "";
}

function selectAgent(event) {
  selected.value = event.target.value;
  storeAgent(selected.value);
  if (!selected.value) return;
  // 切 agent 时保留当前工作区上下文；不带 session（新会话）
  const query = store.selectedWorkspaceId
    ? { workspace: store.selectedWorkspaceId }
    : {};
  router.replace({
    path: `/agents/${encodeURIComponent(selected.value)}`,
    query,
  });
}

/** 初始化侧栏工作区：query 优先，否则默认工作区 */
async function initializeWorkspaceUi() {
  await store.loadWorkspaces();
  const wsQuery =
    typeof route.query.workspace === "string" ? route.query.workspace : "";
  const initial = store.resolveInitialWorkspace(wsQuery);
  if (initial && initial !== store.selectedWorkspaceId) {
    await store.selectWorkspace(initial, { syncUrl: false });
  } else if (initial) {
    await store.loadSessions({ silent: true });
  }
}

// /agents/:name 在同一组件实例内切换：同步下拉选择
watch(
  () => route.params.name,
  (name) => {
    if (
      typeof name === "string" &&
      name &&
      selected.value !== name &&
      agents.value.some((item) => item.name === name)
    ) {
      selected.value = name;
      storeAgent(name);
    }
  }
);

onMounted(() => {
  initializeWorkspaceUi();
  load();
});
</script>

<template>
  <div class="workspace-layout">
    <WorkspaceSidebar
      :workspaces="store.workspaces"
      :selected-id="store.selectedWorkspaceId"
      :sessions="store.sessions"
      :agent="selected"
      :active-session-id="activeSessionId"
      :loading-workspaces="store.loadingWorkspaces"
      :loading-sessions="store.loadingSessions"
      :workspaces-error="store.workspacesError"
      :sessions-error="store.sessionsError"
      :action-error="actionError"
      :busy="false"
      @select-workspace="onSelectWorkspace"
      @create-workspace="createWorkspace"
      @rename-workspace="onRenameWorkspace"
      @delete-workspace="requestDelete"
      @open-session="onOpenSession"
      @new-session="onNewSession"
      @move-session="requestMove"
      @rename-session="requestRename"
      @open-files="openFiles"
      @retry-workspaces="retryWorkspaces"
      @retry-sessions="retrySessions"
    />

    <main class="agent-page">
    <header class="agent-head">
      <div class="agent-title">
        <h1>对话</h1>
        <p class="agent-subtitle">选择 agent，在当前工作区对话</p>
      </div>
      <label class="agent-picker">
        <span>Agent</span>
        <select :value="selected" :disabled="loading || agents.length === 0" @change="selectAgent">
          <option v-for="item in agents" :key="item.name" :value="item.name">
            {{ item.title || item.name }}（{{ item.name }}）
          </option>
        </select>
      </label>
    </header>

    <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>
    <div v-else-if="loading" class="hint">正在加载 agent 列表…</div>
    <div v-else-if="agents.length === 0" class="hint">暂无可用 agent。</div>
    <AgentChat
      v-else-if="selected"
      ref="chatRef"
      :key="selected"
      :agent="selected"
      :title="currentTitle()"
      :session-title="activeSessionTitle"
      :capabilities="currentCapabilities()"
    />
    </main>
  </div>

  <WorkspaceFilesDrawer
    :open="filesOpen"
    :workspace-id="store.selectedWorkspaceId"
    :workspace-name="store.selectedWorkspace ? store.selectedWorkspace.name : ''"
    :session-id="activeSessionId"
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
    :workspaces="store.workspaces"
    :current-workspace-id="store.selectedWorkspaceId"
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
  height: calc(100vh - var(--topbar-h));
  display: flex;
  min-width: 0;
}

.agent-page {
  flex: 1;
  height: 100%;
  max-width: 860px;
  margin: 0 auto;
  padding: 0 16px;
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.agent-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 18px 0 8px;
}

.agent-title h1 {
  font-size: 20px;
  font-weight: 700;
  letter-spacing: -0.02em;
}

.agent-subtitle {
  margin: 2px 0 0;
  color: var(--text-muted);
  font-size: 12.5px;
}

.agent-head h1 {
  font-size: 16px;
  font-weight: 600;
}

.agent-picker {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: #8a919f;
  font-size: 12px;
}

.agent-picker select {
  max-width: 220px;
  padding: 5px 8px;
  border: 1px solid #d0d3d9;
  border-radius: 6px;
  background: #fff;
  color: #374151;
  font-size: 13px;
}

.hint {
  text-align: center;
  color: #8a919f;
  font-size: 13px;
  padding: 20px 0;
}

.error-bar {
  margin: 12px 0;
  padding: 8px 12px;
  border: 1px solid #f5c2c7;
  border-radius: 6px;
  background: #fdf0f1;
  color: #b42318;
  font-size: 13px;
}

/* 窄屏：工作区侧栏改为抽屉，主区占满宽度 */
@media (max-width: 900px) {
  .workspace-layout {
    display: block;
    height: auto;
  }

  .agent-page {
    height: auto;
    min-height: calc(100vh - var(--topbar-h));
  }
}

@media (max-width: 640px) {
  .agent-page {
    padding: 0 12px;
  }

  .agent-head {
    align-items: flex-start;
    flex-direction: column;
  }
}
</style>
