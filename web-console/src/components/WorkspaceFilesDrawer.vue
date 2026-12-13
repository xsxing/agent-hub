<script setup>
// 工作区文件浏览器（design.md D4/D8，task 5.3）：
// - 面包屑 + 目录列表（目录在前）
// - 多文件上传（按钮 / 拖拽）、下载、删除（文件与非空目录二次确认）
// - 配额用量、空目录、路径错误与加载失败状态
// 数据与动作由 workspace store 提供。
import { computed, ref, watch } from "vue";
import { useWorkspaceStore } from "../stores/workspace";
import { isPastedRef } from "../fileMention";

const props = defineProps({
  open: { type: Boolean, default: false },
  workspaceId: { type: String, default: "" },
  workspaceName: { type: String, default: "" },
  // 当前会话 id：用于「粘贴附件」入口（pasted/<session_id>/）。
  sessionId: { type: String, default: "" },
});

const emit = defineEmits(["close"]);

const store = useWorkspaceStore();

const fileInput = ref(null);
const uploadError = ref("");
const actionError = ref("");
const dragActive = ref(false);
// 普通文件浏览默认隐藏 pasted/；该开关进入当前会话的粘贴附件目录。
const pasteMode = ref(false);

const segments = computed(() =>
  (store.filesPath || "").split("/").filter(Boolean)
);

const parentPath = computed(() => {
  const list = segments.value;
  return list.length > 1 ? list.slice(0, -1).join("/") : "";
});

const pasteDirectory = computed(() =>
  props.sessionId ? `pasted/${props.sessionId}` : ""
);

// 普通浏览隐藏顶层 pasted/ 及其内容；粘贴附件模式显示目录本身。
const visibleFiles = computed(() => {
  if (pasteMode.value) return store.files;
  return store.files.filter((entry) => !isPastedRef(entry.path));
});

const usageText = computed(() => {
  const usage = store.filesUsage || {};
  const parts = [];
  if (usage.files !== null && usage.files !== undefined) {
    parts.push(
      `文件 ${usage.files}${usage.maxFiles ? ` / ${usage.maxFiles}` : ""}`
    );
  }
  if (usage.bytes !== null && usage.bytes !== undefined) {
    parts.push(
      `已用 ${formatBytes(usage.bytes)}${usage.maxBytes ? ` / ${formatBytes(usage.maxBytes)}` : ""}`
    );
  }
  return parts.join(" · ");
});

watch(
  () => [props.open, props.workspaceId, props.sessionId],
  ([open, workspaceId]) => {
    // 每次打开或切换工作区/会话都回到普通文件浏览（pasted/ 默认隐藏）。
    pasteMode.value = false;
    if (!open || !workspaceId) return;
    uploadError.value = "";
    actionError.value = "";
    store.loadFiles(workspaceId, "");
  },
  { immediate: true }
);

function errorText(error, fallback) {
  if (error && error.code === "workspace_quota_exceeded") {
    return error.message || "已超出工作区配额";
  }
  return error && error.message ? error.message : fallback;
}

function pad(n) {
  return String(n).padStart(2, "0");
}

function formatTime(value) {
  if (value === null || value === undefined || value === "") return "";
  // 后端文件列表的 modified_at 是 Unix 秒；会话时间是 ISO 字符串
  let d;
  if (typeof value === "number") {
    d = new Date(value < 1e12 ? value * 1000 : value);
  } else if (typeof value === "string" && /^\d+(\.\d+)?$/.test(value)) {
    const n = Number(value);
    d = new Date(n < 1e12 ? n * 1000 : n);
  } else {
    d = new Date(value);
  }
  if (Number.isNaN(d.getTime())) return String(value);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function formatBytes(value) {
  if (value === null || value === undefined) return "—";
  const n = Number(value);
  if (!Number.isFinite(n)) return "—";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

function pathAt(index) {
  return segments.value.slice(0, index + 1).join("/");
}

function navigate(path) {
  if (!props.workspaceId || pasteMode.value) return;
  uploadError.value = "";
  actionError.value = "";
  store.loadFiles(props.workspaceId, path || "", "");
}

function enterPasteMode() {
  if (!props.workspaceId || !props.sessionId) return;
  uploadError.value = "";
  actionError.value = "";
  pasteMode.value = true;
  store.loadFiles(props.workspaceId, pasteDirectory.value, props.sessionId);
}

function exitPasteMode() {
  uploadError.value = "";
  actionError.value = "";
  pasteMode.value = false;
  store.loadFiles(props.workspaceId, "", "");
}

function reload() {
  if (pasteMode.value) {
    store.loadFiles(props.workspaceId, pasteDirectory.value, props.sessionId);
    return;
  }
  navigate(store.filesPath);
}

function triggerUpload() {
  if (fileInput.value) fileInput.value.click();
}

async function uploadFiles(fileList) {
  if (pasteMode.value) return;
  const files = Array.from(fileList || []);
  if (!files.length || !props.workspaceId) return;
  uploadError.value = "";
  actionError.value = "";
  try {
    await store.uploadFiles(props.workspaceId, store.filesPath, files);
  } catch (error) {
    uploadError.value = errorText(error, "上传失败，请稍后重试");
  } finally {
    if (fileInput.value) fileInput.value.value = "";
  }
}

function onInputChange(event) {
  uploadFiles(event.target.files);
}

function onDragOver() {
  if (!pasteMode.value) dragActive.value = true;
}

function onDragLeave() {
  dragActive.value = false;
}

function onDrop(event) {
  dragActive.value = false;
  if (pasteMode.value) return;
  uploadFiles(event.dataTransfer && event.dataTransfer.files);
}

async function download(entry) {
  actionError.value = "";
  try {
    await store.downloadFile(
      props.workspaceId,
      entry.path,
      entry.name,
      pasteMode.value ? props.sessionId : ""
    );
  } catch (error) {
    actionError.value = errorText(error, "下载失败");
  }
}

async function confirmDelete(entry) {
  const label = entry.isDir
    ? `目录「${entry.name}」及其中的所有内容`
    : `文件「${entry.name}」`;
  if (!window.confirm(`确定删除${label}吗？删除后不可恢复。`)) return;
  actionError.value = "";
  try {
    await store.deleteFile(
      props.workspaceId,
      entry.path,
      entry.isDir,
      pasteMode.value ? props.sessionId : ""
    );
  } catch (error) {
    actionError.value = errorText(error, "删除失败");
  }
}
</script>

<template>
  <template v-if="open">
    <div class="drawer-backdrop" @click="emit('close')"></div>
    <aside
      class="files-drawer"
      role="dialog"
      aria-modal="true"
      aria-label="工作区文件"
    >
      <header class="drawer-head">
        <div class="drawer-title">
          <h3>{{ pasteMode ? "粘贴附件" : "工作区文件" }}</h3>
          <p class="drawer-sub">
            {{ pasteMode ? "仅当前会话可见" : workspaceName || "当前工作区" }}
          </p>
        </div>
        <button type="button" class="link-btn" @click="emit('close')">
          关闭
        </button>
      </header>

      <div class="file-toolbar">
        <nav v-if="!pasteMode" class="breadcrumb" aria-label="目录路径">
          <button type="button" @click="navigate('')">根目录</button>
          <template v-for="(segment, index) in segments" :key="index">
            <span class="sep">/</span>
            <button type="button" @click="navigate(pathAt(index))">
              {{ segment }}
            </button>
          </template>
        </nav>
        <span v-else class="paste-banner">当前会话的粘贴附件</span>
        <div class="toolbar-actions">
          <button
            v-if="!pasteMode && segments.length"
            type="button"
            class="btn btn-secondary btn-sm"
            :disabled="store.filesLoading"
            @click="navigate(parentPath)"
          >
            上一级
          </button>
          <input
            ref="fileInput"
            type="file"
            multiple
            class="hidden-input"
            @change="onInputChange"
          />
          <button
            v-if="!pasteMode"
            type="button"
            class="btn btn-secondary btn-sm"
            :disabled="store.uploading || !workspaceId"
            @click="triggerUpload"
          >
            {{ store.uploading ? "上传中…" : "上传文件" }}
          </button>
          <button
            v-if="pasteMode"
            type="button"
            class="btn btn-secondary btn-sm"
            :disabled="store.filesLoading"
            @click="exitPasteMode"
          >
            返回文件
          </button>
          <button
            v-else-if="sessionId"
            type="button"
            class="btn btn-secondary btn-sm"
            :disabled="store.filesLoading || !workspaceId"
            @click="enterPasteMode"
          >
            粘贴附件
          </button>
        </div>
      </div>

      <div v-if="usageText && !pasteMode" class="usage">{{ usageText }}</div>
      <div v-if="store.filesTruncated" class="warn">
        当前目录条目过多，仅显示前 500 项。
      </div>
      <div v-if="uploadError" class="error-bar" role="alert">{{ uploadError }}</div>
      <div v-if="actionError" class="error-bar" role="alert">{{ actionError }}</div>
      <div v-if="store.filesError" class="error-bar" role="alert">
        <span>{{ store.filesError }}</span>
        <button type="button" class="link-btn" @click="reload">重试</button>
      </div>

      <div
        class="drop-zone"
        :class="{ active: dragActive && !pasteMode }"
        @dragover.prevent="onDragOver"
        @dragleave.prevent="onDragLeave"
        @drop.prevent="onDrop"
      >
        <div v-if="store.filesLoading" class="hint">文件加载中…</div>
        <div v-else-if="visibleFiles.length === 0" class="hint">
          {{ pasteMode ? "当前会话还没有粘贴附件。" : "此目录为空，拖拽文件到这里或点击“上传文件”。" }}
        </div>
        <ul v-else class="file-list">
          <li v-for="entry in visibleFiles" :key="entry.path" class="file-row">
            <button
              v-if="entry.isDir"
              type="button"
              class="file-main"
              @click="navigate(entry.path)"
            >
              <span class="file-kind dir">目录</span>
              <span class="file-name">{{ entry.name }}</span>
              <span class="file-meta">{{ formatTime(entry.modifiedAt) }}</span>
            </button>
            <div v-else class="file-main static">
              <span class="file-kind">文件</span>
              <span class="file-name">{{ entry.name }}</span>
              <span class="file-size">{{ formatBytes(entry.size) }}</span>
              <span class="file-meta">{{ formatTime(entry.modifiedAt) }}</span>
            </div>
            <div class="file-actions">
              <button
                v-if="!entry.isDir"
                type="button"
                class="btn btn-secondary btn-sm"
                @click="download(entry)"
              >
                下载
              </button>
              <button
                type="button"
                class="btn btn-danger btn-sm"
                :disabled="store.filesLoading"
                @click="confirmDelete(entry)"
              >
                删除
              </button>
            </div>
          </li>
        </ul>
      </div>

      <footer class="drawer-foot">
        <span class="hint-inline">
          {{ pasteMode ? "粘贴附件按会话隔离，其他会话不可见。" : "上传受单文件、总字节与文件数配额限制。" }}
        </span>
        <button type="button" class="link-btn" @click="emit('close')">
          关闭
        </button>
      </footer>
    </aside>
  </template>
</template>

<style scoped>
.drawer-backdrop {
  position: fixed;
  inset: var(--topbar-h) 0 0 0;
  z-index: 45;
  background: rgba(15, 23, 42, 0.35);
}

.files-drawer {
  position: fixed;
  top: var(--topbar-h);
  right: 0;
  bottom: 0;
  z-index: 46;
  width: 480px;
  max-width: 100vw;
  display: flex;
  flex-direction: column;
  background: #fff;
  box-shadow: -8px 0 24px rgba(15, 23, 42, 0.16);
}

.drawer-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid #e5e7eb;
}

.drawer-title h3 {
  font-size: 15px;
  font-weight: 600;
}

.drawer-sub {
  margin: 2px 0 0;
  color: #8a919f;
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 16px;
  border-bottom: 1px solid #eef0f3;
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
  border: none;
  background: none;
  color: #3370ff;
  padding: 2px 4px;
  border-radius: 4px;
  font-size: 12px;
  max-width: 140px;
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

.toolbar-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.paste-banner {
  color: var(--brand-600, #3370ff);
  font-size: 12px;
  font-weight: 600;
}

.hidden-input {
  display: none;
}

.btn-sm {
  padding: 4px 9px;
  font-size: 12px;
  flex-shrink: 0;
}

.btn-danger {
  color: #fff;
  background: #d92d20;
  border-color: transparent;
}

.btn-danger:hover:not(:disabled) {
  background: #b42318;
}

.usage {
  padding: 6px 16px;
  color: #5b6472;
  font-size: 12px;
  background: #fafbfc;
  border-bottom: 1px solid #eef0f3;
}

.warn {
  margin: 8px 16px 0;
  padding: 6px 10px;
  border: 1px solid #fde68a;
  border-radius: 6px;
  background: #fffbeb;
  color: #92400e;
  font-size: 12px;
}

.error-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin: 8px 16px 0;
  padding: 7px 10px;
  border: 1px solid #f5c2c7;
  border-radius: 6px;
  background: #fdf0f1;
  color: #b42318;
  font-size: 12px;
}

.drop-zone {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 8px 12px;
  border: 2px dashed transparent;
  transition: border-color 0.15s ease;
}

.drop-zone.active {
  border-color: #3370ff;
  background: #f7f9ff;
}

.file-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.file-row {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 4px;
  border-bottom: 1px solid #f0f1f3;
}

.file-main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 6px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: none;
  text-align: left;
  font-size: 13px;
}

button.file-main:hover {
  background: #f5f6f8;
}

.file-kind {
  flex-shrink: 0;
  padding: 0 6px;
  border-radius: 999px;
  background: #f3f4f6;
  color: #5b6472;
  font-size: 10px;
  line-height: 16px;
}

.file-kind.dir {
  background: #eef2ff;
  color: #4338ca;
}

.file-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: #1f2329;
}

.file-size,
.file-meta {
  flex-shrink: 0;
  color: #8a919f;
  font-size: 11px;
}

.file-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}

.hint {
  padding: 24px 16px;
  text-align: center;
  color: #8a919f;
  font-size: 13px;
}

.drawer-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 16px;
  border-top: 1px solid #eef0f3;
  background: #fafbfc;
}

.hint-inline {
  color: #8a919f;
  font-size: 11px;
}

.link-btn {
  border: none;
  background: none;
  color: #5b6472;
  font-size: 12px;
  padding: 0;
}

.link-btn:hover {
  color: #3370ff;
}

@media (max-width: 640px) {
  .files-drawer {
    width: 100vw;
  }

  .file-row {
    flex-wrap: wrap;
  }

  .file-actions {
    width: 100%;
    justify-content: flex-end;
    padding: 0 4px 4px;
  }
}

/* ---------- 视觉刷新 ---------- */
.drawer-backdrop {
  background: rgba(15, 23, 42, 0.42);
  backdrop-filter: blur(3px);
}

.files-drawer {
  width: 420px;
  border-left: 1px solid var(--border);
  background: var(--surface);
  box-shadow: var(--shadow-lg);
}

.drawer-head {
  padding: 18px 20px;
  border-bottom: 1px solid var(--border);
}

.drawer-title h3 {
  font-size: 16px;
  font-weight: 700;
}

.drawer-sub {
  color: var(--text-muted);
  font-size: 12px;
}

.file-toolbar {
  padding: 10px 20px;
}

.breadcrumb button {
  padding: 3px 6px;
  border-radius: 6px;
}

.usage {
  color: var(--text-muted);
  font-size: 12px;
}

.file-row {
  padding: 8px 10px;
  border-radius: 10px;
}

.file-row:hover {
  background: var(--surface-muted);
}

.file-name {
  font-weight: 500;
}

.drop-zone {
  border-color: var(--border-strong);
  border-radius: 14px;
  background: var(--surface-muted);
}

.drawer-foot {
  padding: 12px 20px;
  border-top: 1px solid var(--border);
}

.btn-sm {
  min-height: 30px;
  border-radius: 8px;
}

.btn-danger {
  border-color: transparent;
  background: linear-gradient(135deg, #ef4444, var(--danger));
}

.btn-danger:hover:not(:disabled) {
  background: linear-gradient(135deg, #dc2626, #b91c1c);
}
</style>
