<script setup>
// 知识库异步入库任务中心：筛选/分页/进度、自动刷新、重试/取消。
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import {
  cancelKbJob,
  listKbJobs,
  listKnowledgeBases,
  retryKbJob,
} from "../api/knowledge";

const router = useRouter();
const LIMIT = 20;

const jobs = ref([]);
const total = ref(0);
const loading = ref(true);
const refreshing = ref(false);
const errorMessage = ref("");
const status = ref("");
const kbId = ref("");
const query = ref("");
const offset = ref(0);
const kbs = ref([]);
const selected = ref([]);
let timer = null;

const hasActive = computed(() =>
  jobs.value.some((job) => job.status === "queued" || job.status === "running")
);
const pages = computed(() => Math.max(1, Math.ceil(total.value / LIMIT)));
const currentPage = computed(() => Math.floor(offset.value / LIMIT) + 1);
const allSelected = computed(
  () => jobs.value.length > 0 && selected.value.length === jobs.value.length
);

const statusOptions = [
  ["queued", "排队中"],
  ["running", "运行中"],
  ["ready", "已完成"],
  ["failed", "失败"],
  ["cancelled", "已取消"],
];

async function loadKbs() {
  try {
    const data = await listKnowledgeBases();
    kbs.value = Array.isArray(data) ? data : [];
  } catch {
    kbs.value = [];
  }
}

async function load(silent = false) {
  if (!silent) loading.value = true;
  refreshing.value = true;
  errorMessage.value = "";
  try {
    const data = await listKbJobs({
      status: status.value || undefined,
      kbId: kbId.value || undefined,
      q: query.value.trim() || undefined,
      limit: LIMIT,
      offset: offset.value,
    });
    jobs.value = Array.isArray(data.items) ? data.items : [];
    total.value = Number(data.total || 0);
    selected.value = selected.value.filter((id) =>
      jobs.value.some((job) => job.id === id)
    );
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "加载任务失败";
  } finally {
    loading.value = false;
    refreshing.value = false;
    schedule();
  }
}

function schedule() {
  if (timer) clearTimeout(timer);
  timer = null;
  if (hasActive.value && document.visibilityState !== "hidden") {
    timer = setTimeout(() => load(true), 3000);
  }
}

function applyFilters() {
  offset.value = 0;
  load();
}

function previousPage() {
  if (offset.value > 0) {
    offset.value = Math.max(0, offset.value - LIMIT);
    load();
  }
}

function nextPage() {
  if (offset.value + LIMIT < total.value) {
    offset.value += LIMIT;
    load();
  }
}

function toggleAll(event) {
  selected.value = event.target.checked
    ? jobs.value.map((job) => job.id)
    : [];
}

async function retry(job) {
  try {
    await retryKbJob(job.id);
    await load();
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "重试失败";
  }
}

async function cancel(job) {
  if (!window.confirm(`取消任务「${job.filename}」？`)) return;
  try {
    await cancelKbJob(job.id);
    await load();
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "取消失败";
  }
}

async function bulkRetry() {
  if (selected.value.length === 0) return;
  errorMessage.value = "";
  for (const id of selected.value) {
    try {
      await retryKbJob(id);
    } catch (error) {
      errorMessage.value = error && error.message ? error.message : "部分任务重试失败";
    }
  }
  selected.value = [];
  await load();
}

async function bulkCancel() {
  if (selected.value.length === 0) return;
  if (!window.confirm(`取消选中的 ${selected.value.length} 个任务？`)) return;
  errorMessage.value = "";
  for (const id of selected.value) {
    try {
      await cancelKbJob(id);
    } catch (error) {
      errorMessage.value = error && error.message ? error.message : "部分任务取消失败";
    }
  }
  selected.value = [];
  await load();
}

function goKb(job) {
  router.push({ path: "/knowledge", query: { kb: job.kb_id } });
}

function statusLabel(value) {
  return Object.fromEntries(statusOptions)[value] || value;
}

function statusClass(value) {
  return `status status-${value}`;
}

function progressText(job) {
  if (!job.progress_total) return "-";
  return `${job.progress_current}/${job.progress_total}`;
}

function onVisibility() {
  if (document.visibilityState === "visible") load(true);
  else if (timer) {
    clearTimeout(timer);
    timer = null;
  }
}

onMounted(async () => {
  await loadKbs();
  await load();
  document.addEventListener("visibilitychange", onVisibility);
});

onBeforeUnmount(() => {
  if (timer) clearTimeout(timer);
  document.removeEventListener("visibilitychange", onVisibility);
});
</script>

<template>
  <main class="tasks-page">
    <header class="tasks-head">
      <div>
        <h1>入库任务</h1>
        <p class="sub">
          异步上传后的解析、切块和 embedding 任务；运行中每 3 秒自动刷新。
        </p>
      </div>
      <div class="head-actions">
        <button type="button" class="btn btn-secondary" :disabled="refreshing" @click="load()">
          {{ refreshing ? "刷新中…" : "刷新" }}
        </button>
        <router-link to="/knowledge" class="btn btn-secondary">返回知识库</router-link>
      </div>
    </header>

    <div class="filters">
      <select v-model="status" @change="applyFilters">
        <option value="">全部状态</option>
        <option v-for="[value, label] in statusOptions" :key="value" :value="value">
          {{ label }}
        </option>
      </select>
      <select v-model="kbId" @change="applyFilters">
        <option value="">全部知识库</option>
        <option v-for="kb in kbs" :key="kb.id" :value="kb.id">{{ kb.name }}</option>
      </select>
      <input
        v-model="query"
        type="search"
        placeholder="按文件名搜索"
        @keydown.enter.prevent="applyFilters"
      />
      <button type="button" class="btn btn-secondary" @click="applyFilters">搜索</button>
    </div>

    <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>

    <div v-if="selected.length" class="bulk-bar">
      已选 {{ selected.length }} 项
      <button type="button" class="btn btn-secondary" @click="bulkRetry">批量重试</button>
      <button type="button" class="btn btn-secondary danger" @click="bulkCancel">批量取消</button>
    </div>

    <div v-if="loading" class="hint">正在加载任务…</div>
    <div v-else-if="jobs.length === 0" class="hint">没有匹配的任务。</div>
    <div v-else class="table-wrap">
      <table>
        <thead>
          <tr>
            <th class="check">
              <input type="checkbox" :checked="allSelected" @change="toggleAll" />
            </th>
            <th>文件</th>
            <th>知识库</th>
            <th>状态</th>
            <th>进度</th>
            <th>切块</th>
            <th>尝试</th>
            <th>错误</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="job in jobs" :key="job.id">
            <td class="check">
              <input v-model="selected" type="checkbox" :value="job.id" />
            </td>
            <td>
              <strong>{{ job.filename }}</strong>
              <div class="muted">{{ job.size }} 字节 · {{ job.created_at }}</div>
            </td>
            <td>{{ job.kb_name }}</td>
            <td>
              <span :class="statusClass(job.status)">{{ statusLabel(job.status) }}</span>
              <div v-if="job.cancel_requested" class="muted">取消中…</div>
            </td>
            <td>{{ progressText(job) }}</td>
            <td>{{ job.chunk_count }}</td>
            <td>{{ job.attempts }}</td>
            <td class="error-cell">{{ job.error || "" }}</td>
            <td class="row-actions">
              <button
                v-if="job.status === 'failed' || job.status === 'cancelled'"
                type="button"
                class="btn btn-secondary small"
                @click="retry(job)"
              >
                重试
              </button>
              <button
                v-if="job.status === 'queued' || job.status === 'running'"
                type="button"
                class="btn btn-secondary small danger"
                @click="cancel(job)"
              >
                取消
              </button>
              <button type="button" class="btn btn-secondary small" @click="goKb(job)">
                知识库
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <footer v-if="!loading && total > 0" class="pager">
      <button type="button" class="btn btn-secondary" :disabled="offset === 0" @click="previousPage">
        上一页
      </button>
      <span>第 {{ currentPage }} / {{ pages }} 页 · 共 {{ total }} 个任务</span>
      <button
        type="button"
        class="btn btn-secondary"
        :disabled="offset + LIMIT >= total"
        @click="nextPage"
      >
        下一页
      </button>
    </footer>
  </main>
</template>

<style scoped>
.tasks-page {
  max-width: 1100px;
  margin: 0 auto;
  padding: 18px 16px 40px;
}

.tasks-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 14px;
}

.tasks-head h1 {
  font-size: 18px;
  font-weight: 600;
}

.sub {
  margin-top: 4px;
  color: #8a919f;
  font-size: 12px;
}

.head-actions {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}

.filters {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}

.filters select,
.filters input {
  padding: 6px 9px;
  border: 1px solid #d0d3d9;
  border-radius: 6px;
  background: #fff;
  font-size: 13px;
}

.filters input {
  min-width: 220px;
}

.bulk-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 8px 0;
  padding: 8px 12px;
  border: 1px solid #e0e7ff;
  border-radius: 6px;
  background: #eef2ff;
  color: #3730a3;
  font-size: 13px;
}

.table-wrap {
  overflow-x: auto;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
}

table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

th,
td {
  padding: 9px 10px;
  border-bottom: 1px solid #eef0f3;
  text-align: left;
  vertical-align: top;
}

th {
  background: #fafbfc;
  color: #6b7280;
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
}

tbody tr:last-child td {
  border-bottom: none;
}

.check {
  width: 30px;
}

.muted {
  margin-top: 2px;
  color: #8a919f;
  font-size: 11px;
}

.status {
  padding: 1px 7px;
  border-radius: 999px;
  background: #f3f4f6;
  color: #4b5563;
  font-size: 11px;
  white-space: nowrap;
}

.status-running {
  background: #eff6ff;
  color: #1d4ed8;
}

.status-ready {
  background: #ecfdf3;
  color: #027a48;
}

.status-failed {
  background: #fef3f2;
  color: #b42318;
}

.status-cancelled {
  background: #f3f4f6;
  color: #6b7280;
}

.error-cell {
  max-width: 260px;
  color: #b42318;
  overflow-wrap: anywhere;
}

.row-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.btn.small {
  padding: 3px 8px;
  font-size: 11px;
}

.danger {
  color: #b42318;
  border-color: #f5c2c7;
}

.hint {
  text-align: center;
  color: #8a919f;
  font-size: 13px;
  padding: 18px 0;
}

.error-bar {
  margin: 8px 0;
  padding: 8px 12px;
  border: 1px solid #f5c2c7;
  border-radius: 6px;
  background: #fdf0f1;
  color: #b42318;
  font-size: 13px;
}

.pager {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
  margin-top: 14px;
  color: #8a919f;
  font-size: 12px;
}
</style>
