<script setup>
// 长期记忆管理页（/memories）：总开关、筛选、手动新增、编辑、启停与删除。
// 数据形状见 design.md D4 的 Store item value 与 agent-memory spec。
import { computed, onMounted, ref } from "vue";
import {
  createMemory,
  deleteMemory,
  getMemorySettings,
  listMemories,
  updateMemory,
  updateMemorySettings,
} from "../api/memory";

const KIND_OPTIONS = [
  { value: "preference", label: "偏好" },
  { value: "fact", label: "事实" },
  { value: "instruction", label: "长期指令" },
];

const memories = ref([]);
const loading = ref(true);
const errorMessage = ref("");
const successMessage = ref("");

const settings = ref({ enabled: true });
const savingSettings = ref(false);

const newKind = ref("preference");
const newContent = ref("");
const creating = ref(false);

const kindFilter = ref("");
const statusFilter = ref("");
const search = ref("");

const editingId = ref("");
const editKind = ref("preference");
const editContent = ref("");
const savingEditId = ref("");
const togglingId = ref("");
const deletingId = ref("");

function msg(error, fallback) {
  return error && error.message ? error.message : fallback;
}

function unwrapMemories(data) {
  if (Array.isArray(data)) return data;
  if (data && Array.isArray(data.memories)) return data.memories;
  if (data && Array.isArray(data.items)) return data.items;
  if (data && Array.isArray(data.data)) return data.data;
  return [];
}

function normalizeMemory(raw) {
  if (!raw || typeof raw !== "object") return null;
  const id = raw.id || raw.memory_id;
  if (!id) return null;
  return {
    id: String(id),
    kind: raw.kind || raw.type || "fact",
    content: typeof raw.content === "string" ? raw.content : "",
    confidence:
      typeof raw.confidence === "number" && Number.isFinite(raw.confidence)
        ? raw.confidence
        : null,
    status: raw.status || "active",
    sourceSessionId: raw.source_session_id || raw.sourceSessionId || "",
    sourceRunId: raw.source_run_id || "",
    createdAt: raw.created_at || "",
    updatedAt: raw.updated_at || raw.created_at || "",
  };
}

function readEnabled(data, fallback = true) {
  if (data && typeof data === "object") {
    if (typeof data.enabled === "boolean") return data.enabled;
    if (typeof data.memory_enabled === "boolean") return data.memory_enabled;
  }
  return fallback;
}

function isActive(memory) {
  return memory.status === "active";
}

function kindLabel(kind) {
  const found = KIND_OPTIONS.find((item) => item.value === kind);
  return found ? found.label : kind || "未分类";
}

function confidenceText(value) {
  if (value == null) return "";
  const pct = value <= 1 ? value * 100 : value;
  return `${Math.round(pct)}%`;
}

function shortId(value) {
  if (!value) return "";
  return value.length > 12 ? `${value.slice(0, 8)}…` : value;
}

function fmtDate(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

const filteredMemories = computed(() => {
  const q = search.value.trim().toLowerCase();
  return memories.value.filter((memory) => {
    if (kindFilter.value && memory.kind !== kindFilter.value) return false;
    if (statusFilter.value === "active" && !isActive(memory)) return false;
    if (statusFilter.value === "disabled" && isActive(memory)) return false;
    if (q && !memory.content.toLowerCase().includes(q)) return false;
    return true;
  });
});

const totalText = computed(() => {
  const total = memories.value.length;
  const shown = filteredMemories.value.length;
  return shown === total ? `共 ${total} 条` : `显示 ${shown} / ${total} 条`;
});

async function loadSettings() {
  try {
    const data = await getMemorySettings();
    settings.value = { enabled: readEnabled(data, true) };
  } catch {
    // 开关读取失败不阻塞列表
  }
}

async function loadMemories({ silent = false } = {}) {
  loading.value = true;
  if (!silent) errorMessage.value = "";
  try {
    const data = await listMemories();
    memories.value = unwrapMemories(data).map(normalizeMemory).filter(Boolean);
  } catch (error) {
    if (!silent) errorMessage.value = msg(error, "记忆加载失败");
  } finally {
    loading.value = false;
  }
}

async function onToggleSettings(event) {
  if (savingSettings.value) return;
  const next = Boolean(event.target.checked);
  const prev = settings.value.enabled;
  settings.value = { enabled: next };
  savingSettings.value = true;
  errorMessage.value = "";
  successMessage.value = "";
  try {
    const data = await updateMemorySettings(next);
    settings.value = { enabled: readEnabled(data, next) };
    successMessage.value = next ? "已开启长期记忆" : "已关闭长期记忆";
  } catch (error) {
    settings.value = { enabled: prev }; // 失败回滚开关
    errorMessage.value = msg(error, "保存记忆开关失败");
  } finally {
    savingSettings.value = false;
  }
}

async function onCreate() {
  const content = newContent.value.trim();
  if (!content || creating.value) return;
  creating.value = true;
  errorMessage.value = "";
  successMessage.value = "";
  try {
    await createMemory({ kind: newKind.value, content });
    newContent.value = "";
    successMessage.value = "已新增记忆";
    await loadMemories({ silent: true });
  } catch (error) {
    errorMessage.value = msg(error, "新增记忆失败");
  } finally {
    creating.value = false;
  }
}

function startEdit(memory) {
  editingId.value = memory.id;
  editKind.value = memory.kind;
  editContent.value = memory.content;
  errorMessage.value = "";
  successMessage.value = "";
}

function cancelEdit() {
  editingId.value = "";
  editKind.value = "";
  editContent.value = "";
}

async function saveEdit(memory) {
  const content = editContent.value.trim();
  if (!content || savingEditId.value) return;
  savingEditId.value = memory.id;
  errorMessage.value = "";
  successMessage.value = "";
  try {
    await updateMemory(memory.id, { kind: editKind.value, content });
    cancelEdit();
    successMessage.value = "已保存修改";
    await loadMemories({ silent: true });
  } catch (error) {
    errorMessage.value = msg(error, "保存记忆失败");
  } finally {
    savingEditId.value = "";
  }
}

async function onToggleStatus(memory) {
  if (togglingId.value) return;
  const next = isActive(memory) ? "disabled" : "active";
  togglingId.value = memory.id;
  errorMessage.value = "";
  successMessage.value = "";
  try {
    await updateMemory(memory.id, { status: next });
    successMessage.value = next === "active" ? "已启用该记忆" : "已停用该记忆";
    await loadMemories({ silent: true });
  } catch (error) {
    errorMessage.value = msg(error, next === "active" ? "启用失败" : "停用失败");
  } finally {
    togglingId.value = "";
  }
}

async function onDelete(memory) {
  if (deletingId.value) return;
  if (!window.confirm("确定删除这条记忆吗？删除后将不再注入到对话中。")) return;
  deletingId.value = memory.id;
  errorMessage.value = "";
  successMessage.value = "";
  try {
    await deleteMemory(memory.id);
    if (editingId.value === memory.id) cancelEdit();
    successMessage.value = "已删除记忆";
    await loadMemories({ silent: true });
  } catch (error) {
    errorMessage.value = msg(error, "删除记忆失败");
  } finally {
    deletingId.value = "";
  }
}

onMounted(async () => {
  await Promise.all([loadSettings(), loadMemories()]);
});
</script>

<template>
  <main class="memory-page">
    <header class="page-head">
      <h2>长期记忆</h2>
      <p class="subtitle">
        AI 会从对话中提炼稳定的偏好、事实与长期指令，并在后续对话中按需注入。
        所有记忆按你的账号隔离，可随时编辑、停用或删除。
      </p>

      <div class="master-switch">
        <label class="switch">
          <input
            type="checkbox"
            :checked="settings.enabled"
            :disabled="savingSettings"
            @change="onToggleSettings"
          />
          <span>{{ settings.enabled ? "长期记忆已开启" : "长期记忆已关闭" }}</span>
        </label>
        <span class="help">
          关闭后不再提炼新记忆，也不会注入已有记忆；已有条目会保留。
        </span>
      </div>
    </header>

    <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>
    <div v-if="successMessage" class="success-bar" role="status">{{ successMessage }}</div>

    <section class="create-card">
      <div class="create-row">
        <select v-model="newKind" :disabled="creating">
          <option v-for="option in KIND_OPTIONS" :key="option.value" :value="option.value">
            {{ option.label }}
          </option>
        </select>
        <textarea
          v-model="newContent"
          rows="2"
          maxlength="2000"
          placeholder="例如：我偏好简洁、直接、带结论的回答。"
          :disabled="creating"
        ></textarea>
      </div>
      <div class="create-actions">
        <button
          type="button"
          class="btn btn-primary"
          :disabled="creating || !newContent.trim()"
          @click="onCreate"
        >
          {{ creating ? "新增中…" : "新增记忆" }}
        </button>
      </div>
    </section>

    <section class="toolbar">
      <select v-model="kindFilter">
        <option value="">全部类型</option>
        <option v-for="option in KIND_OPTIONS" :key="option.value" :value="option.value">
          {{ option.label }}
        </option>
      </select>
      <select v-model="statusFilter">
        <option value="">全部状态</option>
        <option value="active">生效中</option>
        <option value="disabled">已停用</option>
      </select>
      <input v-model="search" type="search" placeholder="搜索记忆内容" />
      <span class="total">{{ totalText }}</span>
      <button
        type="button"
        class="btn btn-secondary btn-refresh"
        :disabled="loading"
        @click="loadMemories()"
      >
        {{ loading ? "刷新中…" : "刷新" }}
      </button>
    </section>

    <div v-if="loading" class="hint">加载中…</div>
    <div v-else-if="memories.length === 0" class="hint">
      还没有长期记忆。进行几轮对话后，AI 会自动提炼；也可以在上方手动新增。
    </div>
    <div v-else-if="filteredMemories.length === 0" class="hint">
      没有符合筛选条件的记忆。
    </div>

    <ul v-else class="memory-list">
      <li v-for="memory in filteredMemories" :key="memory.id" class="memory-item">
        <template v-if="editingId === memory.id">
          <div class="edit-row">
            <select v-model="editKind" :disabled="savingEditId === memory.id">
              <option v-for="option in KIND_OPTIONS" :key="option.value" :value="option.value">
                {{ option.label }}
              </option>
            </select>
            <textarea
              v-model="editContent"
              rows="3"
              maxlength="2000"
              :disabled="savingEditId === memory.id"
            ></textarea>
          </div>
          <div class="actions">
            <button
              type="button"
              class="btn btn-primary btn-sm"
              :disabled="savingEditId === memory.id || !editContent.trim()"
              @click="saveEdit(memory)"
            >
              {{ savingEditId === memory.id ? "保存中…" : "保存" }}
            </button>
            <button
              type="button"
              class="btn btn-secondary btn-sm"
              :disabled="savingEditId === memory.id"
              @click="cancelEdit"
            >
              取消
            </button>
          </div>
        </template>

        <template v-else>
          <div class="memory-head">
            <span class="kind-badge" :class="memory.kind">{{ kindLabel(memory.kind) }}</span>
            <span class="status" :class="isActive(memory) ? 'on' : 'off'">
              {{ isActive(memory) ? "生效中" : "已停用" }}
            </span>
            <span v-if="memory.confidence != null" class="confidence">
              置信度 {{ confidenceText(memory.confidence) }}
            </span>
            <span class="time">{{ fmtDate(memory.updatedAt) }}</span>
          </div>

          <p class="memory-content">{{ memory.content }}</p>
          <div v-if="memory.sourceSessionId" class="source">
            来源会话：{{ shortId(memory.sourceSessionId) }}
          </div>

          <div class="actions">
            <button
              type="button"
              class="btn btn-secondary btn-sm"
              :disabled="!!togglingId || !!deletingId"
              @click="startEdit(memory)"
            >
              编辑
            </button>
            <button
              type="button"
              class="btn btn-secondary btn-sm"
              :disabled="!!togglingId || !!deletingId"
              @click="onToggleStatus(memory)"
            >
              {{ togglingId === memory.id ? "处理中…" : isActive(memory) ? "停用" : "启用" }}
            </button>
            <button
              type="button"
              class="btn btn-danger btn-sm"
              :disabled="!!togglingId || !!deletingId"
              @click="onDelete(memory)"
            >
              {{ deletingId === memory.id ? "删除中…" : "删除" }}
            </button>
          </div>
        </template>
      </li>
    </ul>
  </main>
</template>

<style scoped>
.memory-page {
  max-width: 820px;
  margin: 0 auto;
  padding: 24px 16px 40px;
}

.page-head h2 {
  font-size: 18px;
  font-weight: 600;
}

.subtitle {
  margin-top: 6px;
  font-size: 13px;
  color: #6b7280;
  line-height: 1.6;
}

.master-switch {
  margin-top: 14px;
  padding: 12px 14px;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  background: #fff;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.switch {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  font-weight: 600;
  color: #374151;
  cursor: pointer;
}

.switch input {
  width: 16px;
  height: 16px;
  accent-color: #3370ff;
}

.help {
  font-size: 12px;
  color: #8a919f;
  line-height: 1.5;
}

.error-bar,
.success-bar {
  margin: 12px 0;
  padding: 8px 12px;
  border-radius: 6px;
  font-size: 13px;
}

.error-bar {
  background: #fef2f2;
  color: #b91c1c;
}

.success-bar {
  background: #f0fdf4;
  color: #15803d;
}

.create-card {
  margin-top: 16px;
  padding: 12px 14px;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  background: #fff;
}

.create-row {
  display: flex;
  gap: 10px;
  align-items: flex-start;
}

.create-row select {
  flex-shrink: 0;
  padding: 8px 10px;
  border: 1px solid #d0d3d9;
  border-radius: 8px;
  background: #fff;
  font-size: 13px;
  outline: none;
}

.create-row textarea {
  flex: 1;
  min-width: 0;
  resize: vertical;
  padding: 8px 10px;
  border: 1px solid #d0d3d9;
  border-radius: 8px;
  background: #fff;
  font-size: 13px;
  outline: none;
}

.create-row select:focus,
.create-row textarea:focus {
  border-color: #3370ff;
}

.create-actions {
  display: flex;
  justify-content: flex-end;
  margin-top: 8px;
}

.create-actions .btn {
  padding: 6px 16px;
  font-size: 13px;
}

.toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin: 16px 0 10px;
}

.toolbar select,
.toolbar input[type="search"] {
  padding: 6px 10px;
  border: 1px solid #d0d3d9;
  border-radius: 8px;
  background: #fff;
  font-size: 13px;
  outline: none;
}

.toolbar input[type="search"] {
  flex: 1;
  min-width: 140px;
}

.toolbar select:focus,
.toolbar input[type="search"]:focus {
  border-color: #3370ff;
}

.toolbar .total {
  font-size: 12px;
  color: #8a919f;
}

.btn-refresh {
  padding: 5px 12px;
  font-size: 13px;
}

.hint {
  text-align: center;
  color: #8a919f;
  font-size: 13px;
  padding: 24px 0;
}

.memory-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.memory-item {
  padding: 12px 14px;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  background: #fff;
}

.memory-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.kind-badge {
  padding: 0 8px;
  border-radius: 999px;
  font-size: 12px;
  line-height: 20px;
  background: #eef2ff;
  color: #4338ca;
}

.kind-badge.fact {
  background: #ecfdf3;
  color: #027a48;
}

.kind-badge.instruction {
  background: #fff7ed;
  color: #b45309;
}

.status {
  font-size: 12px;
}

.status.on {
  color: #027a48;
}

.status.off {
  color: #8a919f;
}

.confidence,
.time {
  font-size: 12px;
  color: #8a919f;
}

.time {
  margin-left: auto;
}

.memory-content {
  margin: 8px 0 0;
  font-size: 14px;
  color: #1f2329;
  white-space: pre-wrap;
  word-break: break-word;
}

.source {
  margin-top: 6px;
  font-size: 12px;
  color: #8a919f;
}

.actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 10px;
}

.btn-sm {
  padding: 4px 12px;
  font-size: 12px;
}

.btn-danger {
  color: #fff;
  background: #d92d20;
  border-color: transparent;
}

.btn-danger:hover:not(:disabled) {
  background: #b42318;
}

.edit-row {
  display: flex;
  gap: 10px;
  align-items: flex-start;
}

.edit-row select {
  flex-shrink: 0;
  padding: 7px 10px;
  border: 1px solid #d0d3d9;
  border-radius: 8px;
  background: #fff;
  font-size: 13px;
  outline: none;
}

.edit-row textarea {
  flex: 1;
  min-width: 0;
  resize: vertical;
  padding: 7px 10px;
  border: 1px solid #d0d3d9;
  border-radius: 8px;
  background: #fff;
  font-size: 13px;
  outline: none;
}

.edit-row select:focus,
.edit-row textarea:focus {
  border-color: #3370ff;
}

@media (max-width: 640px) {
  .create-row,
  .edit-row {
    flex-direction: column;
  }

  .create-row select,
  .edit-row select {
    width: 100%;
  }
}
</style>
