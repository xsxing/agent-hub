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
// 默认展开：受不可信内容影响时先让用户看到完整操作，可手动收起。
const detailOpen = ref(true);

const toolName = computed(() =>
  (props.approval && props.approval.tool) || "未知工具"
);
const summary = computed(() =>
  (props.approval && props.approval.arguments_summary) || ""
);
// 受不可信内容影响警告只认显式 true；旧载荷缺失该字段时不显示。
const influenced = computed(
  () => Boolean(props.approval && props.approval.influenced_by_untrusted === true)
);
const RISK_LABELS = { low: "低风险", medium: "中风险", high: "高风险" };
const riskLevel = computed(() => {
  const value = props.approval && props.approval.risk_level;
  return typeof value === "string" && RISK_LABELS[value] ? value : "";
});
const riskLabel = computed(() => (riskLevel.value ? RISK_LABELS[riskLevel.value] : ""));
const riskReason = computed(() => {
  const value = props.approval && props.approval.risk_reason;
  return typeof value === "string" ? value : "";
});
const detail = computed(() => {
  const value = props.approval && props.approval.detail;
  return value && typeof value === "object" && !Array.isArray(value) ? value : null;
});
// 逐项展示完整命令 / 路径 / 操作 / 内容预览；空字段直接跳过。
const detailFields = computed(() => {
  const value = detail.value;
  if (!value) return [];
  const fields = [];
  const push = (label, text) => {
    if (typeof text === "string" && text) fields.push({ label, text });
  };
  push("完整命令", value.command);
  push("目标路径", value.path);
  push("操作类型", value.action);
  push("内容预览", value.content);
  return fields;
});
// 完整参数（后端已脱敏）；旧载荷可能只有 summary。
const detailArguments = computed(() => {
  const args = detail.value && detail.value.arguments;
  if (!args) return "";
  if (typeof args === "string") return args;
  if (typeof args !== "object") return "";
  try {
    return JSON.stringify(args, null, 2);
  } catch {
    return "";
  }
});
const hasDetail = computed(
  () => detailFields.value.length > 0 || Boolean(detailArguments.value)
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
      <span
        v-if="riskLevel"
        class="risk-badge"
        :class="`risk-${riskLevel}`"
        aria-label="风险等级"
      >
        {{ riskLabel }}
      </span>
    </header>

    <div
      v-if="influenced"
      class="untrusted-warning"
      role="alert"
      aria-label="外部内容影响警告"
    >
      ⚠ 该操作可能受外部内容影响，请核对完整内容后再决定。
    </div>

    <div v-if="riskReason" class="risk-reason" role="status">
      <span class="risk-reason-label">风险原因</span>
      <span>{{ riskReason }}</span>
    </div>

    <div v-if="summary" class="summary">
      <div class="summary-label">参数摘要</div>
      <pre class="summary-body">{{ summary }}</pre>
    </div>
    <div v-else class="summary-empty">该工具没有可展示的参数摘要。</div>

    <div v-if="hasDetail" class="detail">
      <button
        type="button"
        class="detail-toggle"
        :aria-expanded="detailOpen"
        aria-controls="approval-detail"
        @click="detailOpen = !detailOpen"
      >
        {{ detailOpen ? "收起完整操作内容" : "查看完整操作内容" }}
      </button>
      <div
        v-show="detailOpen"
        id="approval-detail"
        class="detail-body"
        tabindex="0"
        role="region"
        aria-label="完整操作内容"
      >
        <div v-for="field in detailFields" :key="field.label" class="detail-field">
          <div class="detail-label">{{ field.label }}</div>
          <pre class="detail-value">{{ field.text }}</pre>
        </div>
        <div v-if="detailArguments" class="detail-field">
          <div class="detail-label">完整参数（已脱敏）</div>
          <pre class="detail-value">{{ detailArguments }}</pre>
        </div>
      </div>
    </div>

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

.risk-badge {
  margin-left: auto;
  flex-shrink: 0;
  padding: 1px 8px;
  border-radius: 999px;
  border: 1px solid transparent;
  font-size: 11px;
  font-weight: 600;
}

.risk-low {
  background: #eef2f6;
  color: #5b6472;
}

.risk-medium {
  border-color: #fec84b;
  background: #fffaeb;
  color: #b54708;
}

.risk-high {
  border-color: #f04438;
  background: #fef3f2;
  color: #b42318;
}

.risk-reason {
  display: flex;
  gap: 6px;
  margin-bottom: 8px;
  padding: 6px 10px;
  border-radius: 6px;
  background: #fff7ed;
  color: #92400e;
  font-size: 12px;
  line-height: 1.6;
}

.risk-reason-label {
  flex-shrink: 0;
  font-weight: 600;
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

.untrusted-warning {
  margin-bottom: 8px;
  padding: 8px 10px;
  border: 1px solid #f04438;
  border-radius: 8px;
  background: #fef3f2;
  color: #b42318;
  font-size: 12px;
  font-weight: 600;
  line-height: 1.6;
}

.detail {
  margin-top: 8px;
}

.detail-toggle {
  padding: 4px 10px;
  border: 1px solid #f5c26b;
  border-radius: 6px;
  background: #fff;
  color: #92400e;
  font-size: 12px;
  cursor: pointer;
}

.detail-toggle:hover {
  border-color: #d97706;
  color: #b45309;
}

.detail-body {
  margin-top: 6px;
  max-height: 320px;
  overflow-y: auto;
  padding: 8px 10px;
  border: 1px solid #f3d19e;
  border-radius: 8px;
  background: #fff;
}

.detail-body:focus-visible {
  outline: 2px solid #d97706;
  outline-offset: 1px;
}

.detail-field + .detail-field {
  margin-top: 8px;
}

.detail-label {
  margin-bottom: 2px;
  font-size: 11px;
  font-weight: 600;
  color: #92400e;
}

.detail-value {
  margin: 0;
  padding: 6px 8px;
  border-radius: 5px;
  background: #fffbeb;
  color: #374151;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 180px;
  overflow-y: auto;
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
