<script setup>
// 上下文占用条 + 可折叠结构化摘要 + 手动压缩（design.md D5/D7）。
import { computed, ref } from "vue";

const props = defineProps({
  // useConversation.normalizeContext 的输出；null 表示尚未获取
  context: { type: Object, default: null },
  loading: { type: Boolean, default: false },
  compacting: { type: Boolean, default: false },
});

const emit = defineEmits(["compact"]);

const showSummary = ref(false);

const FIELD_ALIASES = [
  { label: "目标", keys: ["goal", "objective", "目标"] },
  {
    label: "约束与偏好",
    keys: ["constraints", "constraints_preferences", "preferences", "约束", "约束与偏好"],
  },
  { label: "已做决定", keys: ["decisions", "决定", "已做决定"] },
  {
    label: "已完成动作",
    keys: ["completed_actions", "completed", "done", "已完成动作"],
  },
  {
    label: "产物/引用",
    keys: ["artifacts", "references", "files", "产物", "产物引用"],
  },
  {
    label: "未决问题",
    keys: ["open_questions", "questions", "unresolved", "未决问题"],
  },
  { label: "下一步", keys: ["next_steps", "next", "下一步"] },
];

function pickValue(obj, keys) {
  for (const key of keys) {
    if (Object.prototype.hasOwnProperty.call(obj, key)) return obj[key];
  }
  const lower = Object.keys(obj).reduce((acc, key) => {
    acc[key.toLowerCase()] = obj[key];
    return acc;
  }, {});
  for (const key of keys) {
    const found = lower[key.toLowerCase()];
    if (found !== undefined) return found;
  }
  return undefined;
}

function renderValue(value) {
  if (value === null || value === undefined || value === "") return "";
  if (Array.isArray(value)) {
    return value
      .map((item) =>
        item && typeof item === "object" ? JSON.stringify(item) : String(item)
      )
      .join("；");
  }
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

const summaryEntries = computed(() => {
  const summary = props.context && props.context.summary;
  if (!summary) return [];
  if (typeof summary === "string") {
    return [{ label: "摘要", value: summary }];
  }
  if (typeof summary !== "object") return [];
  const entries = FIELD_ALIASES.map(({ label, keys }) => ({
    label,
    value: renderValue(pickValue(summary, keys)),
  })).filter((entry) => entry.value);
  if (!entries.length) {
    return [{ label: "摘要", value: JSON.stringify(summary) }];
  }
  return entries;
});

const hasSummary = computed(() => summaryEntries.value.length > 0);

const ratio = computed(() => {
  const ctx = props.context;
  if (!ctx) return null;
  if (typeof ctx.ratio === "number" && Number.isFinite(ctx.ratio)) {
    return Math.min(Math.max(ctx.ratio, 0), 1);
  }
  if (ctx.contextWindow && ctx.usedTokens != null) {
    return Math.min(Math.max(ctx.usedTokens / ctx.contextWindow, 0), 1);
  }
  if (ctx.thresholdTokens && ctx.usedTokens != null) {
    return Math.min(Math.max(ctx.usedTokens / ctx.thresholdTokens, 0), 1);
  }
  return null;
});

const percent = computed(() =>
  ratio.value == null ? null : Math.round(ratio.value * 100)
);

const level = computed(() => {
  if (percent.value == null) return "ok";
  if (percent.value >= 90) return "danger";
  if (percent.value >= 70) return "warn";
  return "ok";
});

const usageText = computed(() => {
  const ctx = props.context;
  if (!ctx) return "";
  const used = ctx.usedTokens != null ? ctx.usedTokens.toLocaleString() : "?";
  if (ctx.contextWindow) return `${used} / ${ctx.contextWindow.toLocaleString()} tokens`;
  return `已用 ${used} tokens`;
});
</script>

<template>
  <section v-if="context || loading" class="ctx-panel">
    <div class="ctx-top">
      <span class="ctx-title">上下文</span>
      <span v-if="loading" class="ctx-muted">加载中…</span>
      <span v-else class="ctx-usage">
        {{ usageText }}
        <span v-if="percent != null" class="ctx-percent" :class="level">（{{ percent }}%）</span>
      </span>
      <button
        v-if="hasSummary"
        type="button"
        class="link-btn"
        @click="showSummary = !showSummary"
      >
        {{ showSummary ? "收起摘要" : "查看摘要" }}
      </button>
      <button
        type="button"
        class="btn btn-secondary btn-sm"
        :disabled="compacting || loading || (context && context.canCompact === false)"
        @click="emit('compact')"
      >
        {{ compacting ? "压缩中…" : "立即压缩" }}
      </button>
    </div>

    <div v-if="ratio != null" class="ctx-bar" role="progressbar" :aria-valuenow="percent" aria-valuemin="0" aria-valuemax="100">
      <div class="ctx-fill" :class="level" :style="{ width: percent + '%' }"></div>
    </div>

    <div v-if="context && context.thresholdTokens" class="ctx-threshold">
      触发阈值 {{ context.thresholdTokens.toLocaleString() }} tokens
      <span v-if="context.summaryVersion">· 摘要版本 {{ context.summaryVersion }}</span>
    </div>

    <div v-if="showSummary && hasSummary" class="ctx-summary">
      <dl>
        <template v-for="entry in summaryEntries" :key="entry.label">
          <dt>{{ entry.label }}</dt>
          <dd>{{ entry.value }}</dd>
        </template>
      </dl>
    </div>
  </section>
</template>

<style scoped>
.ctx-panel {
  margin-bottom: 8px;
  padding: 8px 12px;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  background: #fff;
}

.ctx-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.ctx-title {
  font-size: 13px;
  font-weight: 600;
  color: #374151;
}

.ctx-muted {
  font-size: 12px;
  color: #8a919f;
}

.ctx-usage {
  flex: 1;
  min-width: 0;
  font-size: 12px;
  color: #5b6472;
}

.ctx-percent.ok {
  color: #027a48;
}

.ctx-percent.warn {
  color: #b45309;
}

.ctx-percent.danger {
  color: #b42318;
}

.link-btn {
  border: none;
  background: none;
  color: #3370ff;
  font-size: 12px;
  padding: 0;
}

.btn-sm {
  padding: 4px 10px;
  font-size: 12px;
  flex-shrink: 0;
}

.ctx-bar {
  margin-top: 6px;
  height: 6px;
  border-radius: 999px;
  background: #eef0f3;
  overflow: hidden;
}

.ctx-fill {
  height: 100%;
  border-radius: 999px;
  transition: width 0.2s ease;
}

.ctx-fill.ok {
  background: #12b76a;
}

.ctx-fill.warn {
  background: #f79009;
}

.ctx-fill.danger {
  background: #d92d20;
}

.ctx-threshold {
  margin-top: 5px;
  font-size: 11px;
  color: #8a919f;
}

.ctx-summary {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px solid #f0f1f3;
}

.ctx-summary dl {
  margin: 0;
  display: grid;
  grid-template-columns: 92px minmax(0, 1fr);
  gap: 4px 10px;
  font-size: 12px;
  line-height: 1.55;
}

.ctx-summary dt {
  color: #8a919f;
}

.ctx-summary dd {
  margin: 0;
  color: #374151;
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
