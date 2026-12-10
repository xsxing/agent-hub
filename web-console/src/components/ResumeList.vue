<script setup>
// 简历列表：紧凑行 + `⋯` 操作菜单。
// 纯展示组件：打开/删除由父组件处理（父组件保留 confirm 与删除请求流程）。
import { ref } from "vue";

const props = defineProps({
  resumes: { type: Array, default: () => [] },
  loading: { type: Boolean, default: false },
  error: { type: String, default: "" },
  openResumeId: { type: String, default: "" },
  busy: { type: Boolean, default: false },
  deletingId: { type: String, default: "" },
});

const emit = defineEmits(["open", "delete"]);

const menuOpenId = ref("");

const items = () => (Array.isArray(props.resumes) ? props.resumes : []);

function toggleMenu(item) {
  menuOpenId.value = menuOpenId.value === item.id ? "" : item.id;
}

function deleteDisabled(item) {
  return props.busy || !!props.deletingId;
}

function onDelete(item) {
  if (deleteDisabled(item)) return;
  menuOpenId.value = "";
  emit("delete", item);
}

function fmtDate(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
</script>

<template>
  <div class="resume-list-wrap">
    <div v-if="loading" class="resume-list-hint">加载中…</div>
    <div v-else-if="error" class="resume-list-hint error-text" role="alert">
      {{ error }}
    </div>
    <div v-else-if="items().length === 0" class="resume-list-hint">
      还没有简历。在右侧对话中让 AI 保存简历后，这里会出现列表。
    </div>

    <ul v-else class="resume-list">
      <li
        v-for="item in items()"
        :key="item.id"
        class="resume-row"
        :class="{ active: openResumeId && openResumeId === item.id }"
      >
        <button
          type="button"
          class="resume-row-main"
          :disabled="busy"
          @click="emit('open', item)"
        >
          <span class="resume-title">{{ item.title }}</span>
          <span class="resume-time">{{
            fmtDate(item.updated_at || item.created_at)
          }}</span>
        </button>

        <div class="row-actions">
          <button
            type="button"
            class="row-menu-btn"
            aria-label="简历操作"
            aria-haspopup="true"
            :aria-expanded="menuOpenId === item.id"
            @click.stop="toggleMenu(item)"
          >
            ⋯
          </button>
          <div v-if="menuOpenId === item.id" class="row-menu">
            <button
              type="button"
              class="row-delete"
              :disabled="deleteDisabled(item)"
              @click.stop="onDelete(item)"
            >
              {{ deletingId === item.id ? "删除中…" : "删除" }}
            </button>
          </div>
        </div>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.resume-list-wrap {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
}

.resume-list-hint {
  padding: 12px;
  color: var(--text-muted);
  font-size: 13px;
  line-height: 1.6;
  text-align: center;
}

.error-text {
  color: var(--danger);
}

.resume-list {
  flex: 1;
  min-height: 0;
  margin: 0;
  padding: 4px 6px 8px;
  overflow-y: auto;
  list-style: none;
}

.resume-row {
  display: flex;
  align-items: center;
  gap: 2px;
  border-left: 3px solid transparent;
  border-radius: 6px;
}

.resume-row + .resume-row {
  border-top: 1px solid var(--border);
}

.resume-row:hover {
  background: var(--surface-soft);
}

.resume-row.active {
  border-left-color: var(--brand-500);
  background: var(--brand-50);
}

.resume-row-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 1px;
  padding: 8px 6px 8px 10px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: inherit;
  text-align: left;
  cursor: pointer;
}

.resume-row-main:hover:not(:disabled) .resume-title {
  color: var(--brand-600);
}

.resume-row-main:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.resume-title {
  max-width: 100%;
  overflow: hidden;
  color: var(--text);
  font-size: 13.5px;
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.resume-time {
  color: var(--text-muted);
  font-size: 11.5px;
}

.row-actions {
  position: relative;
  flex: 0 0 auto;
}

.row-menu-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-muted);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
}

.row-menu-btn:hover:not(:disabled) {
  background: var(--surface);
  color: var(--text-secondary);
}

.row-menu-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.row-menu {
  position: absolute;
  right: 0;
  top: calc(100% + 4px);
  z-index: 20;
  min-width: 96px;
  padding: 4px;
  border: 1px solid var(--border-strong);
  border-radius: 8px;
  background: var(--surface);
  box-shadow: var(--shadow);
}

.row-delete {
  width: 100%;
  padding: 6px 10px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--danger);
  font-size: 13px;
  text-align: left;
  white-space: nowrap;
  cursor: pointer;
}

.row-delete:hover:not(:disabled) {
  background: var(--danger-soft);
}

.row-delete:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
</style>
