<script setup>
// `@` 文件引用选择器（design.md D4 / tasks 2.2）。
//
// - 仅在 open 且存在 workspaceId 时懒加载当前目录（listWorkspaceFiles）；
// - 目录点击进入下一层，文件点击 emit 工作区相对路径；
// - query（`@` 之后的文字）在已加载目录内做大小写不敏感过滤；
// - 覆盖加载 / 空目录 / 无匹配 / 读取失败 / 无工作区状态；
// - 绝对定位在输入框上方，自身滚动，不占用 composer 布局、不阻塞输入。
import { computed, ref, watch } from "vue";
import { listWorkspaceFiles } from "../api/workspaces";
import { getAgentMessages } from "../api/agent";
import { isPastedRef } from "../fileMention";

const props = defineProps({
  open: { type: Boolean, default: false },
  workspaceId: { type: String, default: "" },
  query: { type: String, default: "" },
  // 当前工作区所有会话（含 agent 与标题），用于「会话」tab。
  sessions: { type: Array, default: () => [] },
  currentSessionId: { type: String, default: "" },
});

const emit = defineEmits(["select", "select-session", "close"]);
const tab = ref("files");

const entries = ref([]);
const currentPath = ref("");
const loading = ref(false);
const error = ref("");
const truncated = ref(false);

// 会话引用的二级面板：选择「最近对话」或自定义勾选历史消息。
const selectedSession = ref(null);
const sessionMode = ref("recent");
const sessionMessages = ref([]);
const selectedMessageIds = ref([]);
const sessionMessagesLoading = ref(false);
const sessionMessagesError = ref("");
let detailToken = 0;

// 请求代次：切换目录 / 关闭后丢弃迟到的响应。
let requestToken = 0;

function asPath(value) {
  return value === "." || value === null || value === undefined
    ? ""
    : String(value);
}

/** 后端条目 → {name, path, isDir}，兼容 snake_case / camelCase 与不同 type/kind。 */
function normalizeEntry(raw, basePath) {
  if (!raw || typeof raw !== "object") return null;
  const rawPath = asPath(raw.path);
  const name = String(
    raw.name || raw.filename || (rawPath ? rawPath.split("/").pop() : "")
  );
  if (!name) return null;
  const isDir =
    raw.is_dir === true ||
    raw.isDir === true ||
    raw.type === "dir" ||
    raw.type === "directory" ||
    raw.kind === "dir" ||
    raw.kind === "directory";
  const path = rawPath || (basePath ? `${basePath}/${name}` : name);
  return { name, path, isDir };
}

function sortEntries(list) {
  return list.sort((a, b) => {
    if (a.isDir !== b.isDir) return a.isDir ? -1 : 1;
    return a.name.localeCompare(b.name, "zh-CN");
  });
}

async function load(path) {
  if (!props.workspaceId) {
    entries.value = [];
    currentPath.value = "";
    loading.value = false;
    error.value = "";
    truncated.value = false;
    return;
  }
  const normalizedPath = asPath(path);
  const token = ++requestToken;
  loading.value = true;
  error.value = "";
  try {
    const data = await listWorkspaceFiles(props.workspaceId, normalizedPath);
    if (token !== requestToken) return;
    const rawEntries = Array.isArray(data)
      ? data
      : (data && (data.entries || data.items)) || [];
    currentPath.value = asPath((data && data.path) || normalizedPath);
    entries.value = sortEntries(
      rawEntries
        .map((item) => normalizeEntry(item, currentPath.value))
        .filter(Boolean)
    );
    truncated.value = Boolean(data && data.truncated);
  } catch (err) {
    if (token !== requestToken) return;
    entries.value = [];
    truncated.value = false;
    error.value =
      err && err.message ? err.message : "文件列表加载失败，请稍后重试";
  } finally {
    if (token === requestToken) loading.value = false;
  }
}

watch(
  () => [props.open, props.workspaceId, tab.value],
  ([open, , currentTab]) => {
    // 关闭或切到会话 tab 时让在途文件请求作废；文件 tab 重新打开时从根目录加载。
    requestToken += 1;
    detailToken += 1;
    loading.value = false;
    selectedSession.value = null;
    sessionMode.value = "recent";
    sessionMessages.value = [];
    selectedMessageIds.value = [];
    sessionMessagesLoading.value = false;
    sessionMessagesError.value = "";
    if (!open || currentTab !== "files") return;
    entries.value = [];
    currentPath.value = "";
    error.value = "";
    truncated.value = false;
    if (props.workspaceId) load("");
  },
  { immediate: true }
);

const segments = computed(() =>
  currentPath.value.split("/").filter(Boolean)
);

const parentPath = computed(() => {
  const list = segments.value;
  return list.length > 1 ? list.slice(0, -1).join("/") : "";
});

const normalizedQuery = computed(() =>
  props.query.replace(/^"/, "").trim().toLowerCase()
);

// 粘贴附件（pasted/）不在 `@` 选择器里暴露：入口统一走工作区文件的「粘贴附件」。
const visibleEntries = computed(() =>
  entries.value.filter((entry) => !isPastedRef(entry.path))
);

const filteredEntries = computed(() => {
  const query = normalizedQuery.value;
  if (!query) return visibleEntries.value;
  return visibleEntries.value.filter(
    (entry) =>
      entry.name.toLowerCase().includes(query) ||
      entry.path.toLowerCase().includes(query)
  );
});

function pathAt(index) {
  return segments.value.slice(0, index + 1).join("/");
}

function navigate(path) {
  load(path);
}

function reload() {
  load(currentPath.value);
}

function pick(entry) {
  if (!entry || entry.isDir) return;
  emit("select", entry.path);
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

function formatTime(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

const availableSessions = computed(() =>
  (Array.isArray(props.sessions) ? props.sessions : []).filter(
    (session) =>
      session && session.sessionId !== props.currentSessionId
  )
);

const filteredSessions = computed(() => {
  const query = normalizedQuery.value;
  if (!query) return availableSessions.value;
  return availableSessions.value.filter((session) => {
    const title = String(session.title || "").toLowerCase();
    const agent = agentLabel(session.agent).toLowerCase();
    const rawAgent = String(session.agent || "").toLowerCase();
    return title.includes(query) || agent.includes(query) || rawAgent.includes(query);
  });
});

function sessionIdOf(session) {
  return session && (session.sessionId || session.session_id || session.id) || "";
}

function openSessionDetail(session) {
  if (!session) return;
  selectedSession.value = session;
  sessionMode.value = "recent";
  sessionMessages.value = [];
  selectedMessageIds.value = [];
  sessionMessagesError.value = "";
  sessionMessagesLoading.value = false;
  detailToken += 1;
}

function closeSessionDetail() {
  detailToken += 1;
  selectedSession.value = null;
  sessionMessages.value = [];
  selectedMessageIds.value = [];
  sessionMessagesLoading.value = false;
  sessionMessagesError.value = "";
}

function confirmRecent() {
  if (!selectedSession.value) return;
  emit("select-session", { session: selectedSession.value, messageIds: null });
}

function confirmCustom() {
  if (!selectedSession.value || !selectedMessageIds.value.length) return;
  emit("select-session", {
    session: selectedSession.value,
    messageIds: [...selectedMessageIds.value],
  });
}

async function loadSessionMessages() {
  const session = selectedSession.value;
  const sid = sessionIdOf(session);
  if (!sid) return;
  const token = ++detailToken;
  sessionMessagesLoading.value = true;
  sessionMessagesError.value = "";
  try {
    const agent = session.agent || "chat";
    const data = await getAgentMessages(agent, sid);
    if (token !== detailToken) return;
    const rows = Array.isArray(data) ? data : [];
    sessionMessages.value = rows
      .filter(
        (row) =>
          row &&
          row.id != null &&
          (row.role === "user" || row.role === "assistant")
      )
      .map((row) => ({
        id: row.id,
        role: row.role,
        content: typeof row.content === "string" ? row.content : "",
      }));
  } catch (err) {
    if (token !== detailToken) return;
    sessionMessages.value = [];
    sessionMessagesError.value =
      err && err.message ? err.message : "历史消息加载失败";
  } finally {
    if (token === detailToken) sessionMessagesLoading.value = false;
  }
}

function switchSessionMode(mode) {
  sessionMode.value = mode;
  if (mode === "custom" && !sessionMessages.value.length && !sessionMessagesLoading.value) {
    loadSessionMessages();
  }
}

function toggleSessionMessage(id) {
  const index = selectedMessageIds.value.indexOf(id);
  if (index >= 0) selectedMessageIds.value.splice(index, 1);
  else selectedMessageIds.value.push(id);
}

function isSessionMessageSelected(id) {
  return selectedMessageIds.value.includes(id);
}
</script>

<template>
  <div
    v-if="open"
    class="file-picker"
    role="dialog"
    aria-label="引用选择器"
  >
    <header class="picker-head">
      <nav v-if="tab === 'files'" class="breadcrumb" aria-label="目录路径">
        <button type="button" @mousedown.prevent @click="navigate('')">
          根目录
        </button>
        <template v-for="(segment, index) in segments" :key="index">
          <span class="sep">/</span>
          <button
            type="button"
            @mousedown.prevent
            @click="navigate(pathAt(index))"
          >
            {{ segment }}
          </button>
        </template>
      </nav>
      <span v-else class="picker-title">引用会话</span>
      <button
        type="button"
        class="picker-close"
        aria-label="关闭引用选择器"
        @mousedown.prevent
        @click="emit('close')"
      >
        关闭
      </button>
    </header>

    <div class="picker-tabs" role="tablist" aria-label="引用类型">
      <button
        type="button"
        role="tab"
        :aria-selected="tab === 'files'"
        :class="{ active: tab === 'files' }"
        @mousedown.prevent
        @click="tab = 'files'"
      >
        文件
      </button>
      <button
        type="button"
        role="tab"
        :aria-selected="tab === 'sessions'"
        :class="{ active: tab === 'sessions' }"
        @mousedown.prevent
        @click="tab = 'sessions'"
      >
        会话
      </button>
    </div>

    <div class="picker-body">
      <template v-if="tab === 'files'">
        <div v-if="!workspaceId" class="picker-hint">
          当前没有工作区，无法引用文件。
        </div>
        <div v-else-if="loading" class="picker-hint">文件加载中…</div>
        <div v-else-if="error" class="picker-error" role="alert">
          <span>{{ error }}</span>
          <button type="button" class="retry" @click="reload">重试</button>
        </div>
        <div v-else-if="visibleEntries.length === 0" class="picker-hint">
          此目录为空。
        </div>
        <div v-else-if="filteredEntries.length === 0" class="picker-hint">
          没有匹配的文件。
        </div>
        <ul v-else class="picker-list">
          <li
            v-for="entry in filteredEntries"
            :key="entry.path"
            class="picker-item"
          >
            <button
              v-if="entry.isDir"
              type="button"
              class="picker-row dir"
              @mousedown.prevent
              @click="navigate(entry.path)"
            >
              <span class="kind">目录</span>
              <span class="name">{{ entry.name }}</span>
              <span class="go">进入</span>
            </button>
            <button
              v-else
              type="button"
              class="picker-row"
              @mousedown.prevent
              @click="pick(entry)"
            >
              <span class="kind">文件</span>
              <span class="name">{{ entry.name }}</span>
            </button>
          </li>
        </ul>
      </template>

      <template v-else>
        <div v-if="selectedSession" class="session-detail">
          <div class="session-detail-head">
            <button
              type="button"
              class="session-back"
              @mousedown.prevent
              @click="closeSessionDetail"
            >
              ← 返回
            </button>
            <span class="session-detail-title">{{ selectedSession.title }}</span>
          </div>
          <div class="session-modes" role="tablist" aria-label="引用方式">
            <button
              type="button"
              role="tab"
              class="session-mode-recent"
              :aria-selected="sessionMode === 'recent'"
              :class="{ active: sessionMode === 'recent' }"
              @mousedown.prevent
              @click="switchSessionMode('recent')"
            >
              引用最近对话
            </button>
            <button
              type="button"
              role="tab"
              class="session-mode-custom"
              :aria-selected="sessionMode === 'custom'"
              :class="{ active: sessionMode === 'custom' }"
              @mousedown.prevent
              @click="switchSessionMode('custom')"
            >
              自定义选择历史消息
            </button>
          </div>
          <template v-if="sessionMode === 'recent'">
            <p class="picker-hint">将引用该会话最近的消息（受预算限制）。</p>
            <button
              type="button"
              class="confirm-session use-recent"
              @mousedown.prevent
              @click="confirmRecent"
            >
              引用最近对话
            </button>
          </template>
          <template v-else>
            <div v-if="sessionMessagesLoading" class="picker-hint">消息加载中…</div>
            <div v-else-if="sessionMessagesError" class="picker-error" role="alert">
              <span>{{ sessionMessagesError }}</span>
              <button type="button" class="retry" @click="loadSessionMessages">重试</button>
            </div>
            <div v-else-if="sessionMessages.length === 0" class="picker-hint">
              该会话没有可引用的消息。
            </div>
            <ul v-else class="picker-list session-message-list">
              <li
                v-for="message in sessionMessages"
                :key="message.id"
                class="picker-item session-message"
              >
                <label class="session-message-row">
                  <input
                    type="checkbox"
                    :checked="isSessionMessageSelected(message.id)"
                    @change="toggleSessionMessage(message.id)"
                  />
                  <span class="kind">{{ message.role === "assistant" ? "助手" : "用户" }}</span>
                  <span class="name">{{ message.content }}</span>
                </label>
              </li>
            </ul>
            <button
              type="button"
              class="confirm-session use-selected"
              :disabled="!selectedMessageIds.length"
              @mousedown.prevent
              @click="confirmCustom"
            >
              引用所选消息（{{ selectedMessageIds.length }}）
            </button>
          </template>
        </div>
        <template v-else>
          <div v-if="!workspaceId" class="picker-hint">
            当前没有工作区，无法引用会话。
          </div>
          <div v-else-if="availableSessions.length === 0" class="picker-hint">
            暂无可引用的会话。
          </div>
          <div v-else-if="filteredSessions.length === 0" class="picker-hint">
            没有匹配的会话。
          </div>
          <ul v-else class="picker-list">
            <li
              v-for="session in filteredSessions"
              :key="session.sessionId"
              class="picker-item"
            >
              <button
                type="button"
                class="picker-row session"
                @mousedown.prevent
                @click="openSessionDetail(session)"
              >
                <span class="kind" :class="agentClass(session.agent)">
                  {{ agentLabel(session.agent) }}
                </span>
                <span class="name">{{ session.title }}</span>
                <span class="go">
                  {{ formatTime(session.updatedAt || session.createdAt) }}
                </span>
              </button>
            </li>
          </ul>
        </template>
      </template>
    </div>

    <footer v-if="tab === 'files'" class="picker-foot">
      <span class="count">
        {{ filteredEntries.length }} 项
        <template v-if="normalizedQuery">
          / 共 {{ visibleEntries.length }} 项
        </template>
      </span>
      <button
        v-if="segments.length"
        type="button"
        class="up"
        :disabled="loading"
        @mousedown.prevent
        @click="navigate(parentPath)"
      >
        上一级
      </button>
    </footer>
    <footer v-else class="picker-foot">
      <span class="count">{{ filteredSessions.length }} 项</span>
    </footer>

    <div v-if="tab === 'files' && truncated" class="picker-truncated">
      当前目录条目过多，仅显示部分内容。
    </div>
  </div>
</template>

<style scoped>
.file-picker {
  position: absolute;
  left: 8px;
  right: 8px;
  bottom: calc(100% + 8px);
  z-index: 30;
  display: flex;
  flex-direction: column;
  max-height: 300px;
  border: 1px solid var(--border, #d0d3d9);
  border-radius: 12px;
  background: var(--surface, #fff);
  box-shadow: 0 -8px 24px rgba(15, 23, 42, 0.16);
  overflow: hidden;
}

.picker-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  border-bottom: 1px solid #eef0f3;
  background: #fafbfc;
}

.breadcrumb {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 2px;
  min-width: 0;
  font-size: 12px;
}

.breadcrumb button {
  max-width: 140px;
  padding: 2px 5px;
  border: none;
  border-radius: 5px;
  background: none;
  color: #3370ff;
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.breadcrumb button:hover {
  background: #f0f5ff;
}

.breadcrumb .sep {
  color: #b7bcc5;
}

.picker-close {
  flex-shrink: 0;
  border: none;
  background: none;
  color: #5b6472;
  font-size: 12px;
  padding: 2px 4px;
}

.picker-close:hover {
  color: #3370ff;
}

.picker-title {
  color: #5b6472;
  font-size: 12px;
}

.picker-tabs {
  display: flex;
  gap: 4px;
  padding: 6px 10px 0;
  border-bottom: 1px solid #eef0f3;
  background: #fafbfc;
}

.picker-tabs button {
  flex: 1;
  padding: 4px 8px;
  border: none;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: #8a919f;
  font-size: 12px;
  cursor: pointer;
}

.picker-tabs button.active {
  border-bottom-color: #3370ff;
  color: #1f2329;
  font-weight: 600;
}

.picker-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 4px;
}

.picker-hint {
  padding: 18px 10px;
  text-align: center;
  color: #8a919f;
  font-size: 13px;
}

.picker-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin: 6px;
  padding: 8px 10px;
  border: 1px solid #f5c2c7;
  border-radius: 8px;
  background: #fdf0f1;
  color: #b42318;
  font-size: 12px;
}

.picker-error .retry {
  flex-shrink: 0;
  border: none;
  background: none;
  color: #3370ff;
  font-size: 12px;
  padding: 0;
}

.picker-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.picker-item {
  margin: 0;
}

.picker-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 7px 8px;
  border: none;
  border-radius: 7px;
  background: transparent;
  text-align: left;
  cursor: pointer;
}

.picker-row:hover {
  background: #f5f6f8;
}

.picker-row .kind {
  flex-shrink: 0;
  padding: 0 6px;
  border-radius: 999px;
  background: #f3f4f6;
  color: #5b6472;
  font-size: 10px;
  line-height: 16px;
}

.picker-row.dir .kind {
  background: #eef2ff;
  color: #4338ca;
}

.picker-row .kind.chat {
  background: #eef2ff;
  color: #4338ca;
}

.picker-row .kind.resume {
  background: #ecfdf3;
  color: #027a48;
}

.picker-row .kind.agent {
  background: #fef3c7;
  color: #92400e;
}

.picker-row .name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: #1f2329;
  font-size: 13px;
}

.picker-row .go {
  flex-shrink: 0;
  color: #8a919f;
  font-size: 11px;
}

.picker-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 10px;
  border-top: 1px solid #eef0f3;
  background: #fafbfc;
}

.picker-foot .count {
  color: #8a919f;
  font-size: 11px;
}

.picker-foot .up {
  border: none;
  background: none;
  color: #3370ff;
  font-size: 12px;
  padding: 0;
}

.picker-foot .up:disabled {
  color: #b7bcc5;
  cursor: not-allowed;
}

.picker-truncated {
  padding: 4px 10px 6px;
  color: #92400e;
  background: #fffbeb;
  font-size: 11px;
}

.session-detail {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.session-detail-head {
  display: flex;
  align-items: center;
  gap: 8px;
}
.session-detail-title {
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.session-modes {
  display: flex;
  gap: 6px;
}
.session-modes button {
  padding: 4px 8px;
  border: 1px solid #dbe4ff;
  border-radius: 999px;
  background: #fff;
  font-size: 12px;
  cursor: pointer;
}
.session-modes button.active {
  background: #eef4ff;
  color: var(--brand-600, #3370ff);
  font-weight: 600;
}
.session-message-row {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  padding: 6px 8px;
  cursor: pointer;
}
.session-message-row .name {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: 12.5px;
  max-height: 96px;
  overflow-y: auto;
}
.confirm-session {
  align-self: flex-end;
  padding: 6px 12px;
  border: 0;
  border-radius: 6px;
  background: var(--brand-600, #3370ff);
  color: #fff;
  cursor: pointer;
}
.confirm-session:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
</style>
