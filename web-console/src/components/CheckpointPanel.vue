<script setup>
// Checkpoint 时间线：手动创建、列表展示、回退二次确认（design.md D2/D7）。
import { ref } from "vue";

defineProps({
  checkpoints: { type: Array, default: () => [] },
  loading: { type: Boolean, default: false },
  creating: { type: Boolean, default: false },
  restoringId: { type: String, default: "" },
});

const emit = defineEmits(["create", "restore", "close"]);

const label = ref("");
const confirmingId = ref("");

function formatTime(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function onCreate() {
  emit("create", label.value);
  label.value = "";
}

function startConfirm(cp) {
  confirmingId.value = cp.id;
}

function cancelConfirm() {
  confirmingId.value = "";
}

function confirmRestore(cp) {
  confirmingId.value = "";
  emit("restore", cp.id);
}
</script>

<template>
  <section class="cp-panel">
    <header class="cp-head">
      <h3>检查点</h3>
      <button type="button" class="link-btn" @click="emit('close')">收起</button>
    </header>

    <div class="create-row">
      <input
        v-model="label"
        type="text"
        maxlength="120"
        placeholder="标记名称（可选）"
        :disabled="creating"
        @keydown.enter.prevent="onCreate"
      />
      <button
        type="button"
        class="btn btn-secondary btn-sm"
        :disabled="creating || !label.trim()"
        @click="onCreate"
      >
        {{ creating ? "创建中…" : "创建检查点" }}
      </button>
    </div>

    <div v-if="loading" class="hint">检查点加载中…</div>
    <div v-else-if="checkpoints.length === 0" class="hint">暂无检查点，成功完成一轮对话后会自动创建。</div>

    <ul v-else class="cp-list">
      <li v-for="cp in checkpoints" :key="cp.id" class="cp-item">
        <div class="cp-main">
          <span class="cp-badge" :class="cp.kind">
            {{ cp.kind === "manual" ? "手动" : "自动" }}
          </span>
          <span class="cp-label">{{ cp.label || "未命名检查点" }}</span>
          <span class="cp-time">{{ formatTime(cp.created_at) }}</span>
        </div>

        <div v-if="confirmingId === cp.id" class="cp-confirm">
          <span class="warn">确认回退？该点之后的消息与审批将被删除。</span>
          <button
            type="button"
            class="btn btn-danger btn-sm"
            :disabled="!!restoringId"
            @click="confirmRestore(cp)"
          >
            {{ restoringId === cp.id ? "回退中…" : "确认回退" }}
          </button>
          <button type="button" class="btn btn-secondary btn-sm" @click="cancelConfirm">
            取消
          </button>
        </div>
        <div v-else class="cp-actions">
          <button
            type="button"
            class="btn btn-secondary btn-sm"
            :disabled="!cp.restorable || !!restoringId"
            :title="cp.restorable ? '' : '该检查点不可回退'"
            @click="startConfirm(cp)"
          >
            回退
          </button>
        </div>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.cp-panel {
  margin-bottom: 8px;
  padding: 10px 12px;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  background: #fff;
  max-height: 280px;
  overflow-y: auto;
}

.cp-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.cp-head h3 {
  font-size: 14px;
  font-weight: 600;
}

.link-btn {
  border: none;
  background: none;
  color: #5b6472;
  font-size: 13px;
  padding: 0;
}

.link-btn:hover {
  color: #3370ff;
}

.create-row {
  display: flex;
  gap: 8px;
  margin-bottom: 8px;
}

.create-row input {
  flex: 1;
  min-width: 0;
  padding: 6px 10px;
  border: 1px solid #d0d3d9;
  border-radius: 6px;
  background: #fff;
  font-size: 13px;
  outline: none;
}

.create-row input:focus {
  border-color: #3370ff;
}

.btn-sm {
  padding: 5px 10px;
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

.hint {
  color: #8a919f;
  font-size: 13px;
  padding: 6px 0;
}

.cp-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.cp-item {
  padding: 7px 0;
  border-top: 1px solid #f0f1f3;
}

.cp-main {
  display: flex;
  align-items: center;
  gap: 8px;
}

.cp-badge {
  padding: 0 7px;
  border-radius: 999px;
  font-size: 11px;
  line-height: 18px;
  flex-shrink: 0;
}

.cp-badge.auto {
  background: #eef2ff;
  color: #4338ca;
}

.cp-badge.manual {
  background: #ecfdf3;
  color: #027a48;
}

.cp-label {
  flex: 1;
  min-width: 0;
  font-size: 13px;
  color: #1f2329;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.cp-time {
  font-size: 12px;
  color: #8a919f;
  flex-shrink: 0;
}

.cp-actions {
  display: flex;
  justify-content: flex-end;
  margin-top: 4px;
}

.cp-confirm {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 5px;
}

.cp-confirm .warn {
  flex: 1;
  min-width: 160px;
  font-size: 12px;
  color: #b42318;
}
</style>
