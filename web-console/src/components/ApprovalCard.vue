<script setup>
// 工具审批卡片：展示工具名、参数摘要、过期时间，提供批准 / 拒绝。
// 只提交 decision 与可选 reason，不支持编辑工具参数（design.md 非目标）。
import { computed, ref } from "vue";

const props = defineProps({
  approval: { type: Object, required: true },
  busy: { type: Boolean, default: false },
});

const emit = defineEmits(["decide"]);

const reason = ref("");

const toolName = computed(() =>
  (props.approval && props.approval.tool) || "未知工具"
);
const summary = computed(() =>
  (props.approval && props.approval.arguments_summary) || ""
);
const expiresText = computed(() => formatTime(props.approval && props.approval.expires_at));

function formatTime(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function decide(decision) {
  if (props.busy) return;
  emit("decide", { decision, reason: reason.value });
}
</script>

<template>
  <section class="approval-card" role="alertdialog" aria-label="工具调用待审批">
    <header class="approval-head">
      <span class="badge">待审批</span>
      <strong class="tool">{{ toolName }}</strong>
    </header>

    <div v-if="summary" class="summary">
      <div class="summary-label">参数摘要</div>
      <pre class="summary-body">{{ summary }}</pre>
    </div>
    <div v-else class="summary-empty">该工具没有可展示的参数摘要。</div>

    <div v-if="expiresText" class="expires">请在 {{ expiresText }} 前处理</div>

    <input
      v-model="reason"
      class="reason"
      type="text"
      maxlength="500"
      placeholder="可选：说明批准 / 拒绝原因"
      :disabled="busy"
    />

    <div class="actions">
      <button
        type="button"
        class="btn btn-primary"
        :disabled="busy"
        @click="decide('approve')"
      >
        {{ busy ? "处理中…" : "批准" }}
      </button>
      <button
        type="button"
        class="btn btn-danger"
        :disabled="busy"
        @click="decide('reject')"
      >
        拒绝
      </button>
    </div>
  </section>
</template>

<style scoped>
.approval-card {
  margin: 10px 0;
  padding: 12px 14px;
  border: 1px solid #f59e0b;
  border-radius: 10px;
  background: #fffbeb;
}

.approval-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.badge {
  padding: 1px 8px;
  border-radius: 999px;
  background: #f59e0b;
  color: #fff;
  font-size: 12px;
  font-weight: 600;
}

.tool {
  font-size: 14px;
  color: #92400e;
  word-break: break-all;
}

.summary-label {
  font-size: 12px;
  color: #92400e;
  margin-bottom: 2px;
}

.summary-body {
  margin: 0;
  padding: 8px 10px;
  border-radius: 6px;
  background: #fff;
  color: #374151;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 180px;
  overflow-y: auto;
}

.summary-empty {
  font-size: 12px;
  color: #92400e;
}

.expires {
  margin-top: 6px;
  font-size: 12px;
  color: #b45309;
}

.reason {
  width: 100%;
  margin-top: 10px;
  padding: 7px 10px;
  border: 1px solid #d0d3d9;
  border-radius: 6px;
  background: #fff;
  font-size: 13px;
  outline: none;
}

.reason:focus {
  border-color: #3370ff;
}

.actions {
  display: flex;
  gap: 8px;
  margin-top: 10px;
}

.actions .btn {
  padding: 6px 16px;
  font-size: 13px;
}

.btn-danger {
  color: #fff;
  background: #d92d20;
}

.btn-danger:hover:not(:disabled) {
  background: #b42318;
}
</style>
