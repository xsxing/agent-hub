<script setup>
// 工作区侧栏（design.md D8，tasks 5.2）：
// - 工作区切换（默认工作区有标识）、新建 / 重命名 / 删除入口
// - 当前工作区的会话列表（agent 标识 + 标题 + 更新时间）、新建会话、移动会话
// - 工作区文件抽屉入口
// - 窄屏（<=900px）折叠为抽屉，通过浮动按钮展开
//
// 纯展示组件：数据与动作由页面通过 props / emits 注入；会话搜索在侧栏内
// 使用防抖组合式函数调用 GET /api/sessions/search，点击结果沿用 open-session。
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { searchSessions } from "../api/agent";
import { useSessionSearch } from "../composables/useSessionSearch";

const props = defineProps({
  workspaces: { type: Array, default: () => [] },
  selectedId: { type: String, default: "" },
  sessions: { type: Array, default: () => [] },
  // 当前页面 agent：侧栏只展示该 agent 的会话；为空时回退全部。
  agent: { type: String, default: "" },
  activeSessionId: { type: String, default: "" },
  loadingWorkspaces: { type: Boolean, default: false },
  loadingSessions: { type: Boolean, default: false },
  workspacesError: { type: String, default: "" },
  sessionsError: { type: String, default: "" },
  actionError: { type: String, default: "" },
  busy: { type: Boolean, default: false },
});

const emit = defineEmits([
  "select-workspace",
  "create-workspace",
  "rename-workspace",
  "delete-workspace",
  "open-session",
  "new-session",
  "move-session",
  "rename-session",
  "open-files",
  "retry-workspaces",
  "retry-sessions",
]);

const mobileOpen = ref(false);
const creating = ref(false);
const newName = ref("");
const renaming = ref(false);
const renameName = ref("");
const menuOpen = ref(false);
// 默认只看当前 agent；用户可显式切到「全部」查看同工作区的跨 agent 会话。
const showAll = ref(false);

const selectedWorkspace = computed(
  () => props.workspaces.find((item) => item.id === props.selectedId) || null
);
const isDefaultSelected = computed(
  () => Boolean(selectedWorkspace.value && selectedWorkspace.value.isDefault)
);
const visibleSessions = computed(() => {
  const list = Array.isArray(props.sessions) ? props.sessions : [];
  const scoped = showAll.value
    ? list
    : (() => {
        const agent = typeof props.agent === "string" ? props.agent : "";
        return agent ? list.filter((session) => session.agent === agent) : list;
      })();
  // 没有消息的空会话（预创建/草稿遗留）默认不展示；当前会话始终保留。
  return scoped.filter(
    (session) =>
      session.sessionId === props.activeSessionId ||
      typeof session.messageCount !== "number" ||
      session.messageCount > 0
  );
});
const emptyLabel = computed(() =>
  showAll.value ? "当前工作区还没有会话" : "当前 agent 还没有会话"
);

// 会话搜索：300ms 防抖，按当前工作区 + 当前 agent 范围（“全部”时不限 agent）。
const {
  query: searchQuery,
  results: searchResults,
  total: searchTotal,
  loading: searchLoading,
  error: searchError,
  active: searchActive,
  retry: retrySearch,
  clear: clearSearch,
  dispose: disposeSearch,
} = useSessionSearch({
  search: searchSessions,
  getWorkspaceId: () => props.selectedId,
  getAgent: () => (showAll.value ? "" : props.agent),
});

onBeforeUnmount(disposeSearch);

watch(
  () => props.selectedId,
  () => {
    renaming.value = false;
    menuOpen.value = false;
    if (searchActive.value) clearSearch();
  }
);

watch(
  () => props.agent,
  () => {
    if (searchActive.value) clearSearch();
  }
);

function setShowAll(value) {
  if (showAll.value === value) return;
  showAll.value = value;
  if (searchActive.value) retrySearch();
}

function pad(n) {
  return String(n).padStart(2, "0");
}

function formatTime(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  const now = new Date();
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate();
  const time = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  return sameDay ? time : `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${time}`;
}

function agentLabel(agent) {
  if (agent === "chat") return "聊天";
  if (agent === "resume") return "简历";
  return agent || "助手";
}

function agentClass(agent) {
  if (agent === "chat") return "chat";
  if (agent === "resume") return "resume";
  return "agent";
}

function onWorkspaceSelect(event) {
  const id = event.target.value;
  mobileOpen.value = false;
  emit("select-workspace", id);
}

function startCreate() {
  creating.value = true;
  renaming.value = false;
  menuOpen.value = false;
  newName.value = "";
}

function submitCreate() {
  const name = newName.value.trim();
  if (!name) return;
  emit("create-workspace", name);
  creating.value = false;
  newName.value = "";
}

function startRename() {
  if (!selectedWorkspace.value) return;
  renaming.value = true;
  creating.value = false;
  menuOpen.value = false;
  renameName.value = selectedWorkspace.value.name;
}

function submitRename() {
  const name = renameName.value.trim();
  if (!name || !selectedWorkspace.value) return;
  emit("rename-workspace", { id: selectedWorkspace.value.id, name });
  renaming.value = false;
}

function onDelete() {
  if (!selectedWorkspace.value || isDefaultSelected.value) return;
  menuOpen.value = false;
  emit("delete-workspace", selectedWorkspace.value);
}

function onOpenFiles() {
  menuOpen.value = false;
  emit("open-files");
}

function onOpenSession(session) {
  mobileOpen.value = false;
  emit("open-session", session);
}

function onNewSession() {
  mobileOpen.value = false;
  emit("new-session");
}

function onMove(session, event) {
  if (event) event.stopPropagation();
  emit("move-session", session);
}

function onRename(session, event) {
  if (event) event.stopPropagation();
  emit("rename-session", session);
}
</script>

<template>
  <!-- 窄屏：侧栏收起时的浮动入口 / 展开后的遮罩 -->
  <button
    v-if="!mobileOpen"
    type="button"
    class="ws-fab"
    aria-label="打开工作区侧栏"
    @click="mobileOpen = true"
  >
    工作区
  </button>
  <div v-if="mobileOpen" class="ws-backdrop" @click="mobileOpen = false"></div>

  <aside class="ws-sidebar" :class="{ open: mobileOpen }" aria-label="工作区侧栏">
    <header class="ws-head">
      <h2><span class="ws-head-icon" aria-hidden="true">▦</span>工作区</h2>
      <button
        type="button"
        class="link-btn ws-collapse"
        @click="mobileOpen = false"
      >
        收起
      </button>
    </header>

    <div v-if="workspacesError" class="ws-error" role="alert">
      <span>{{ workspacesError }}</span>
      <button type="button" class="link-btn" @click="emit('retry-workspaces')">
        重试
      </button>
    </div>
    <div
      v-else-if="loadingWorkspaces && workspaces.length === 0"
      class="hint"
    >
      工作区加载中…
    </div>
    <div v-else-if="workspaces.length === 0" class="hint">
      <p>还没有工作区，请新建一个。</p>
      <form
        v-if="creating"
        class="ws-inline-form"
        @submit.prevent="submitCreate"
      >
        <input
          v-model="newName"
          type="text"
          maxlength="80"
          placeholder="工作区名称"
          :disabled="busy"
        />
        <button
          type="submit"
          class="btn btn-primary btn-sm"
          :disabled="busy || !newName.trim()"
        >
          创建
        </button>
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          @click="creating = false"
        >
          取消
        </button>
      </form>
      <button
        v-else
        type="button"
        class="btn btn-secondary btn-sm"
        :disabled="busy"
        @click="startCreate"
      >
        新建工作区
      </button>
      <div v-if="actionError" class="ws-error" role="alert">
        {{ actionError }}
      </div>
    </div>

    <template v-else>
      <div class="ws-switch-row">
        <select
          class="ws-select"
          :value="selectedId"
          :disabled="busy"
          aria-label="切换工作区"
          @change="onWorkspaceSelect"
        >
          <option v-for="ws in workspaces" :key="ws.id" :value="ws.id">
            {{ ws.name }}{{ ws.isDefault ? "（默认）" : "" }}
          </option>
        </select>
        <button
          type="button"
          class="icon-btn"
          title="新建工作区"
          aria-label="新建工作区"
          @click="startCreate"
        >
          +
        </button>
        <div class="menu-wrap">
          <button
            type="button"
            class="icon-btn"
            title="更多操作"
            aria-label="更多工作区操作"
            @click="menuOpen = !menuOpen"
          >
            ⋯
          </button>
          <div v-if="menuOpen" class="ws-menu">
            <button type="button" @click="startRename">重命名</button>
            <button type="button" @click="onOpenFiles">工作区文件</button>
            <button
              type="button"
              :disabled="isDefaultSelected"
              :title="isDefaultSelected ? '默认工作区不能删除' : ''"
              @click="onDelete"
            >
              删除工作区
            </button>
            <p v-if="isDefaultSelected" class="ws-menu-note">
              默认工作区不能删除
            </p>
          </div>
        </div>
      </div>

      <div v-if="isDefaultSelected" class="ws-default-badge">默认工作区</div>

      <form v-if="creating" class="ws-inline-form" @submit.prevent="submitCreate">
        <input
          v-model="newName"
          type="text"
          maxlength="80"
          placeholder="工作区名称"
          :disabled="busy"
        />
        <button
          type="submit"
          class="btn btn-primary btn-sm"
          :disabled="busy || !newName.trim()"
        >
          创建
        </button>
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          @click="creating = false"
        >
          取消
        </button>
      </form>

      <form v-if="renaming" class="ws-inline-form" @submit.prevent="submitRename">
        <input
          v-model="renameName"
          type="text"
          maxlength="80"
          placeholder="新名称"
          :disabled="busy"
        />
        <button
          type="submit"
          class="btn btn-primary btn-sm"
          :disabled="busy || !renameName.trim()"
        >
          保存
        </button>
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          @click="renaming = false"
        >
          取消
        </button>
      </form>

      <div v-if="actionError" class="ws-error" role="alert">
        {{ actionError }}
      </div>

      <div class="ws-actions">
        <button
          type="button"
          class="btn btn-primary ws-new-session"
          :disabled="!selectedId || busy"
          @click="onNewSession"
        >
          + 新建会话
        </button>
      </div>

      <div class="ws-section-title">
        <span>会话</span>
        <button
          v-if="sessionsError"
          type="button"
          class="link-btn"
          @click="emit('retry-sessions')"
        >
          重试
        </button>
      </div>

      <div class="ws-session-scope" role="group" aria-label="会话范围">
        <button
          type="button"
          :class="{ active: !showAll }"
          @click="setShowAll(false)"
        >
          当前 agent
        </button>
        <button
          type="button"
          :class="{ active: showAll }"
          @click="setShowAll(true)"
        >
          全部
        </button>
      </div>

      <form class="ws-search" role="search" @submit.prevent="retrySearch">
        <input
          v-model="searchQuery"
          type="search"
          class="ws-search-input"
          maxlength="200"
          placeholder="搜索会话标题或内容…"
          aria-label="搜索会话"
          autocomplete="off"
          @keydown.esc="clearSearch"
        />
        <button
          v-if="searchQuery"
          type="button"
          class="ws-search-clear"
          aria-label="清除搜索"
          title="清除搜索"
          @click="clearSearch"
        >
          ×
        </button>
      </form>

      <template v-if="searchActive">
        <div
          v-if="searchLoading && searchResults.length === 0"
          class="hint"
          role="status"
        >
          搜索中…
        </div>
        <div v-else-if="searchError" class="ws-error" role="alert">
          <span>{{ searchError }}</span>
          <button type="button" class="link-btn" @click="retrySearch">
            重试
          </button>
        </div>
        <div v-else-if="searchResults.length === 0" class="ws-empty ws-search-empty">
          <p>未找到匹配的会话。</p>
        </div>
        <ul v-else class="ws-session-list ws-search-list" aria-label="搜索结果">
          <li
            v-for="result in searchResults"
            :key="result.sessionId"
            class="ws-session ws-search-item"
            :class="{ active: result.sessionId === activeSessionId }"
          >
            <button
              type="button"
              class="ws-session-open"
              :disabled="busy"
              @click="onOpenSession(result)"
            >
              <span class="ws-session-top">
                <span
                  class="ws-agent-badge"
                  :class="agentClass(result.agent)"
                >
                  {{ agentLabel(result.agent) }}
                </span>
                <span class="ws-session-time">
                  {{ formatTime(result.updatedAt) }}
                </span>
              </span>
              <span class="ws-session-title">{{ result.title }}</span>
              <span v-if="result.snippet" class="ws-search-snippet">
                {{ result.snippet }}
              </span>
              <span v-if="result.matchCount > 0" class="ws-search-count">
                命中 {{ result.matchCount }} 处
              </span>
            </button>
          </li>
        </ul>
        <div
          v-if="searchTotal > searchResults.length && !searchError"
          class="hint ws-search-total"
        >
          共 {{ searchTotal }} 条结果，显示前 {{ searchResults.length }} 条
        </div>
      </template>

      <template v-else>
        <div v-if="sessionsError" class="ws-error" role="alert">
          {{ sessionsError }}
        </div>
        <div
          v-else-if="loadingSessions && sessions.length === 0"
          class="hint"
        >
          会话加载中…
        </div>
        <div v-else-if="visibleSessions.length === 0" class="ws-empty">
          <div class="ws-empty-icon" aria-hidden="true">✦</div>
          <p>{{ emptyLabel }}，点击上方「+ 新建会话」开始。</p>
        </div>

        <ul v-else class="ws-session-list">
          <li
            v-for="session in visibleSessions"
            :key="session.sessionId"
            class="ws-session"
            :class="{ active: session.sessionId === activeSessionId }"
          >
            <button
              type="button"
              class="ws-session-open"
              :disabled="busy"
              @click="onOpenSession(session)"
            >
              <span class="ws-session-top">
                <span
                  v-if="showAll"
                  class="ws-agent-badge"
                  :class="agentClass(session.agent)"
                >
                  {{ agentLabel(session.agent) }}
                </span>
                <span class="ws-session-time">
                  {{ formatTime(session.updatedAt || session.createdAt) }}
                </span>
              </span>
              <span class="ws-session-title">{{ session.title }}</span>
            </button>
            <div class="ws-session-actions">
              <button
                type="button"
                class="ws-session-action"
                :disabled="busy"
                title="重命名会话标题"
                @click="onRename(session, $event)"
              >
                改名
              </button>
              <button
                type="button"
                class="ws-session-action"
                :disabled="busy"
                title="移动到其他工作区"
                @click="onMove(session, $event)"
              >
                移动
              </button>
            </div>
          </li>
        </ul>
      </template>
    </template>

    <footer class="ws-foot">
      <button
        type="button"
        class="btn btn-ghost ws-files-btn"
        :disabled="!selectedId"
        @click="onOpenFiles"
      >
        <span aria-hidden="true">▤</span> 工作区文件
      </button>
    </footer>
  </aside>
</template>

<style scoped>
.ws-sidebar {
  width: 260px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: #fff;
  border-right: 1px solid #e5e7eb;
  position: relative;
}

.ws-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 14px;
  border-bottom: 1px solid #eef0f3;
}

.ws-head h2 {
  font-size: 14px;
  font-weight: 600;
}

.ws-collapse {
  display: none;
}

.ws-switch-row {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 12px 4px;
}

.ws-select {
  flex: 1;
  min-width: 0;
  padding: 6px 8px;
  border: 1px solid #d0d3d9;
  border-radius: 6px;
  background: #fff;
  color: #374151;
  font-size: 13px;
  outline: none;
}

.ws-select:focus {
  border-color: #3370ff;
}

.icon-btn {
  flex-shrink: 0;
  width: 28px;
  height: 28px;
  border: 1px solid #d0d3d9;
  border-radius: 6px;
  background: #fff;
  color: #5b6472;
  font-size: 15px;
  line-height: 1;
}

.icon-btn:hover:not(:disabled) {
  border-color: #3370ff;
  color: #3370ff;
}

.menu-wrap {
  position: relative;
}

.ws-menu {
  position: absolute;
  right: 0;
  top: calc(100% + 6px);
  z-index: 30;
  min-width: 150px;
  padding: 4px;
  border: 1px solid #d0d3d9;
  border-radius: 8px;
  background: #fff;
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.12);
}

.ws-menu button {
  display: block;
  width: 100%;
  padding: 7px 10px;
  border: none;
  border-radius: 5px;
  background: none;
  color: #374151;
  font-size: 13px;
  text-align: left;
}

.ws-menu button:hover:not(:disabled) {
  background: #f5f6f8;
}

.ws-menu button:disabled {
  color: #b7bcc5;
  cursor: not-allowed;
}

.ws-menu-note {
  margin: 2px 10px 4px;
  color: #8a919f;
  font-size: 11px;
}

.ws-default-badge {
  align-self: flex-start;
  margin: 4px 12px 0;
  padding: 0 8px;
  border-radius: 999px;
  background: #eef2ff;
  color: #4338ca;
  font-size: 11px;
  line-height: 18px;
}

.ws-inline-form {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 8px 12px;
}

.ws-inline-form input {
  flex: 1;
  min-width: 90px;
  padding: 5px 8px;
  border: 1px solid #d0d3d9;
  border-radius: 6px;
  background: #fff;
  font-size: 13px;
  outline: none;
}

.ws-inline-form input:focus {
  border-color: #3370ff;
}

.btn-sm {
  padding: 4px 9px;
  font-size: 12px;
  flex-shrink: 0;
}

.ws-actions {
  padding: 8px 12px;
}

.ws-new-session {
  width: 100%;
  padding: 6px 10px;
  font-size: 13px;
}

.ws-section-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 14px;
  color: #8a919f;
  font-size: 12px;
}

.link-btn {
  border: none;
  background: none;
  color: #5b6472;
  font-size: 12px;
  padding: 0;
}

.link-btn:hover:not(:disabled) {
  color: #3370ff;
}

.link-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.ws-session-list {
  list-style: none;
  margin: 0;
  padding: 0 8px 8px;
  overflow-y: auto;
  flex: 1;
  min-height: 0;
}

.ws-session {
  display: flex;
  align-items: stretch;
  gap: 4px;
  margin-bottom: 4px;
}

.ws-session-open {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 7px 9px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: none;
  text-align: left;
}

.ws-session-open:hover:not(:disabled) {
  background: #f5f6f8;
}

.ws-session.active .ws-session-open {
  border-color: #3370ff;
  background: #f0f5ff;
}

.ws-session-open:disabled {
  opacity: 0.65;
  cursor: not-allowed;
}

.ws-session-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.ws-agent-badge {
  padding: 0 6px;
  border-radius: 999px;
  font-size: 10px;
  line-height: 16px;
  background: #eef2ff;
  color: #4338ca;
}

.ws-agent-badge.chat {
  background: #eef2ff;
  color: #4338ca;
}

.ws-agent-badge.resume {
  background: #ecfdf3;
  color: #027a48;
}

.ws-agent-badge.agent {
  background: #fef3c7;
  color: #92400e;
}

.ws-session-scope {
  display: flex;
  gap: 4px;
  margin: 0 12px 6px;
}

.ws-session-scope button {
  flex: 1;
  padding: 4px 8px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--text-muted, #8a919f);
  font-size: 11.5px;
  cursor: pointer;
}

.ws-session-scope button.active {
  border-color: var(--brand-100, #dbe8ff);
  background: var(--brand-50, #eef4ff);
  color: var(--brand-700, #1f4fc4);
  font-weight: 600;
}

.ws-search {
  position: relative;
  margin: 0 12px 8px;
}

.ws-search-input {
  width: 100%;
  height: 34px;
  padding: 0 30px 0 10px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 9px;
  background: var(--surface, #fff);
  color: var(--text, #1f2329);
  font-size: 12.5px;
  outline: none;
}

.ws-search-input:focus {
  border-color: var(--brand-500, #3370ff);
  box-shadow: 0 0 0 3px var(--brand-100, #dbe8ff);
}

.ws-search-clear {
  position: absolute;
  top: 50%;
  right: 4px;
  transform: translateY(-50%);
  width: 24px;
  height: 24px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-muted, #8a919f);
  font-size: 16px;
  line-height: 1;
}

.ws-search-clear:hover {
  background: var(--brand-50, #eef4ff);
  color: var(--brand-600, #245bdb);
}

.ws-search-snippet {
  display: -webkit-box;
  overflow: hidden;
  color: var(--text-secondary, #5b6472);
  font-size: 11.5px;
  line-height: 1.5;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.ws-search-count {
  color: var(--text-muted, #8a919f);
  font-size: 10.5px;
}

.ws-search-total {
  text-align: center;
}

.ws-session-time {
  margin-left: auto;
  color: #8a919f;
  font-size: 11px;
  flex-shrink: 0;
}

.ws-session-title {
  font-size: 13px;
  color: #1f2329;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ws-session-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}

.ws-session-action {
  flex-shrink: 0;
  align-self: center;
  padding: 4px 6px;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  background: #fff;
  color: #5b6472;
  font-size: 11px;
}

.ws-session-action:hover:not(:disabled) {
  border-color: #3370ff;
  color: #3370ff;
}

.ws-session-action:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.ws-empty {
  padding: 10px 14px;
  text-align: center;
  color: #8a919f;
  font-size: 13px;
}

.ws-empty p {
  margin: 0 0 8px;
}

.ws-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin: 6px 12px;
  padding: 7px 10px;
  border: 1px solid #f5c2c7;
  border-radius: 6px;
  background: #fdf0f1;
  color: #b42318;
  font-size: 12px;
}

.hint {
  padding: 10px 14px;
  color: #8a919f;
  font-size: 12px;
}

.ws-foot {
  padding: 8px 14px;
  border-top: 1px solid #eef0f3;
}

.ws-fab {
  display: none;
}

.ws-backdrop {
  display: none;
}

/* 窄屏：侧栏折叠为抽屉 */
@media (max-width: 900px) {
  .ws-sidebar {
    position: fixed;
    top: var(--topbar-h);
    bottom: 0;
    left: 0;
    z-index: 40;
    width: 280px;
    max-width: 86vw;
    transform: translateX(-100%);
    transition: transform 0.2s ease;
    box-shadow: 0 8px 24px rgba(15, 23, 42, 0.18);
  }

  .ws-sidebar.open {
    transform: translateX(0);
  }

  .ws-fab {
    display: inline-flex;
    position: fixed;
    top: 50%;
    left: 0;
    transform: translateY(-50%);
    z-index: 30;
    padding: 10px 6px;
    border: 1px solid #d0d3d9;
    border-left: none;
    border-radius: 0 8px 8px 0;
    background: #fff;
    color: #3370ff;
    font-size: 12px;
    letter-spacing: 2px;
    writing-mode: vertical-rl;
    box-shadow: 2px 0 8px rgba(15, 23, 42, 0.1);
  }

  .ws-backdrop {
    display: block;
    position: fixed;
    inset: var(--topbar-h) 0 0 0;
    z-index: 39;
    background: rgba(15, 23, 42, 0.35);
  }

  .ws-collapse {
    display: inline-block;
  }
}

/* ---------- 视觉刷新：更清晰的层级与卡片式会话 ---------- */
.ws-sidebar {
  width: 276px;
  background: linear-gradient(180deg, #fbfcff 0%, #f7f9fd 100%);
  border-right: 1px solid var(--border);
}

.ws-head {
  padding: 18px 18px 10px;
  border-bottom: 0;
}

.ws-head h2 {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--text-muted);
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.12em;
  text-transform: uppercase;
}

.ws-head-icon {
  display: grid;
  place-items: center;
  width: 20px;
  height: 20px;
  border-radius: 6px;
  background: var(--brand-50);
  color: var(--brand-600);
  font-size: 11px;
  letter-spacing: 0;
}

.ws-switch-row {
  padding: 12px 14px 6px;
  gap: 6px;
}

.ws-select {
  height: 40px;
  padding: 0 32px 0 12px;
  border: 1px solid var(--border);
  border-radius: 11px;
  background: var(--surface);
  box-shadow: var(--shadow-xs);
  color: var(--text);
  font-size: 13px;
  font-weight: 600;
}

.ws-select:focus {
  border-color: var(--brand-500);
  box-shadow: 0 0 0 3px var(--brand-100);
}

.icon-btn {
  width: 34px;
  height: 40px;
  border-color: var(--border);
  border-radius: 11px;
  background: var(--surface);
  box-shadow: var(--shadow-xs);
  font-size: 17px;
}

.ws-default-badge {
  margin: 4px 14px 0;
  padding: 0 9px;
  border: 1px solid var(--brand-100);
  background: var(--brand-50);
  color: var(--brand-700);
  font-weight: 600;
  line-height: 20px;
}

.ws-inline-form {
  padding: 8px 14px 10px;
}

.ws-inline-form input {
  height: 36px;
  padding: 0 10px;
  border-color: var(--border);
  border-radius: 9px;
  background: var(--surface);
}

.ws-actions {
  padding: 10px 14px 8px;
}

.ws-new-session {
  width: 100%;
  min-height: 38px;
  font-size: 13px;
}

.ws-section-title {
  padding: 12px 18px 6px;
  color: var(--text-muted);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.1em;
  text-transform: uppercase;
}

.ws-session-list {
  padding: 0 10px 10px;
}

.ws-session {
  position: relative;
  display: block;
  margin-bottom: 2px;
}

.ws-session-open {
  width: 100%;
  padding: 10px 100px 10px 11px;
  border: 1px solid transparent;
  border-radius: 11px;
  transition:
    background-color 0.18s ease,
    border-color 0.18s ease,
    box-shadow 0.18s ease;
}

.ws-session-open:hover:not(:disabled) {
  border-color: var(--border);
  background: var(--surface);
  box-shadow: var(--shadow-xs);
}

.ws-session.active .ws-session-open {
  border-color: var(--brand-100);
  background: var(--surface);
  box-shadow: 0 4px 12px rgba(51, 112, 255, 0.1);
}

.ws-session.active .ws-session-title {
  color: var(--brand-700);
}

.ws-session-time {
  font-size: 10.5px;
}

.ws-session-title {
  font-size: 13px;
  font-weight: 500;
}

.ws-session-actions {
  position: absolute;
  top: 50%;
  right: 8px;
  transform: translateY(-50%);
  display: flex;
  align-items: center;
  gap: 2px;
  opacity: 0;
  transition: opacity 0.15s ease;
}

.ws-session:hover .ws-session-actions,
.ws-session.active .ws-session-actions,
.ws-session:focus-within .ws-session-actions {
  opacity: 1;
}

.ws-session-action {
  flex-shrink: 0;
  padding: 3px 7px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text-muted);
  font-size: 11px;
  transition:
    background-color 0.15s ease,
    color 0.15s ease;
}

.ws-session-action:hover:not(:disabled) {
  background: var(--brand-50);
  color: var(--brand-600);
}

.ws-empty {
  margin: 8px 14px;
  padding: 20px 14px;
  border: 1px dashed var(--border-strong);
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.6);
}

.ws-empty-icon {
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  margin: 0 auto 8px;
  border-radius: 10px;
  background: var(--brand-50);
  color: var(--brand-500);
  font-size: 15px;
}

.ws-foot {
  padding: 10px 14px 16px;
  border-top: 1px solid var(--border);
}

.ws-files-btn {
  width: 100%;
  min-height: 36px;
  justify-content: flex-start;
  font-size: 12.5px;
}

.ws-error {
  border-color: var(--danger-border);
  border-radius: 10px;
  background: var(--danger-soft);
}

.ws-menu {
  padding: 6px;
  border-color: var(--border);
  border-radius: 12px;
  box-shadow: var(--shadow);
}

.ws-menu button {
  padding: 8px 10px;
  border-radius: 8px;
}

.ws-menu button:hover:not(:disabled) {
  background: var(--brand-50);
  color: var(--brand-600);
}

.ws-fab {
  border-color: var(--border);
  background: var(--surface);
  color: var(--brand-600);
  box-shadow: var(--shadow-sm);
}

@media (hover: none) {
  .ws-session-actions {
    opacity: 1;
  }
}
</style>
