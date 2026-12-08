<script setup>
// 会话用量与缓存面板：token / 成本 / 缓存命中率 / 重置原因。
// 只展示服务端 /usage 聚合结果；缓存未上报时显示“未上报”，不伪造 0%。
import { computed, ref } from "vue";

const props = defineProps({
  // useConversation.normalizeUsage 的输出；null 表示尚未获取
  usage: { type: Object, default: null },
  loading: { type: Boolean, default: false },
  error: { type: String, default: "" },
});

const emit = defineEmits(["refresh"]);
const expanded = ref(false);

const RESET_LABELS = {
  compression: "上下文压缩",
  memory_changed: "memory 变化",
  prefix_changed: "前缀变化",
  model_changed: "模型切换",
  provider_changed: "供应商切换",
};

const COST_BASIS_LABELS = {
  cache_aware: "已按缓存价",
  upper_bound: "未计缓存优惠（上限估算）",
};

function formatTokens(value) {
  if (value == null || !Number.isFinite(value)) return "—";
  return value.toLocaleString();
}

function formatCost(value) {
  if (value == null || !Number.isFinite(value)) return "—";
  if (value > 0 && value < 0.0001) return `$${value.toExponential(2)}`;
  return `$${value.toFixed(4)}`;
}

function formatLatency(value) {
  if (value == null || !Number.isFinite(value)) return "—";
  if (value >= 1000) return `${(value / 1000).toFixed(2)} s`;
  return `${Math.round(value)} ms`;
}

const showPanel = computed(() => Boolean(props.usage || props.loading || props.error));
const hasUsage = computed(() => Boolean(props.usage));
const hasRuns = computed(() => Number(props.usage?.runs || 0) > 0);

const cachePercent = computed(() => {
  const rate = props.usage?.cacheHitRate;
  if (rate == null || !Number.isFinite(rate)) return null;
  return Math.max(0, Math.min(100, Math.round(rate * 100)));
});

const cacheReported = computed(() => Boolean(props.usage?.hasCacheReport));
const cacheText = computed(() => {
  if (!cacheReported.value || cachePercent.value == null) return "未上报";
  return `${cachePercent.value}%`;
});

const summaryText = computed(() => {
  if (!hasUsage.value) return "";
  return [
    `输入 ${formatTokens(props.usage.promptTokens)}`,
    `输出 ${formatTokens(props.usage.completionTokens)}`,
    `成本 ${formatCost(props.usage.cost)}`,
  ].join(" · ");
});

const costBasisText = computed(() => {
  const basis = props.usage?.costBasis;
  if (!basis) return "";
  return COST_BASIS_LABELS[basis] || basis;
});

const resetReasons = computed(() =>
  (props.usage?.resetReasons || []).map((entry) => ({
    ...entry,
    label: RESET_LABELS[entry.key] || entry.key,
  }))
);
</script>

<template>
  <section v-if="showPanel" class="usage-panel" aria-label="会话用量">
    <div class="usage-top">
      <span class="usage-title">用量</span>
      <span v-if="loading" class="usage-muted">加载中…</span>
      <template v-else-if="hasUsage && hasRuns">
        <span class="usage-summary">{{ summaryText }}</span>
        <span
          class="usage-cache"
          :title="cacheReported ? '供应商上报的缓存命中率' : '供应商未上报缓存用量'"
        >
          缓存命中
          <strong :class="{ muted: !cacheReported }">{{ cacheText }}</strong>
        </span>
        <button type="button" class="link-btn" @click="expanded = !expanded">
          {{ expanded ? "收起" : "详情" }}
        </button>
      </template>
      <span v-else-if="hasUsage" class="usage-muted">暂无用量</span>
      <span v-if="error" class="usage-error" role="alert">{{ error }}</span>
      <button
        type="button"
        class="link-btn usage-refresh"
        :disabled="loading"
        @click="emit('refresh')"
      >
        刷新
      </button>
    </div>

    <div
      v-if="cachePercent != null"
      class="usage-bar"
      role="progressbar"
      :aria-valuenow="cachePercent"
      aria-valuemin="0"
      aria-valuemax="100"
      aria-label="缓存命中率"
    >
      <div class="usage-fill" :style="{ width: cachePercent + '%' }"></div>
    </div>

    <div v-if="expanded && hasUsage" class="usage-details">
      <dl class="usage-grid">
        <dt>Token</dt>
        <dd>
          输入 {{ formatTokens(usage.promptTokens) }} · 输出
          {{ formatTokens(usage.completionTokens) }} · 总计
          {{ formatTokens(usage.totalTokens) }}
        </dd>
        <dt>缓存</dt>
        <dd>
          命中 {{ formatTokens(usage.cacheHitTokens) }} · 未命中
          {{ formatTokens(usage.cacheMissTokens) }} · 写入
          {{ formatTokens(usage.cacheWriteTokens) }}
        </dd>
        <dt>成本</dt>
        <dd>
          {{ formatCost(usage.cost) }}
          <span v-if="costBasisText" class="usage-note">{{ costBasisText }}</span>
        </dd>
        <dt>耗时</dt>
        <dd>{{ formatLatency(usage.latencyMs) }}</dd>
        <dt>调用</dt>
        <dd>{{ formatTokens(usage.llmCalls) }} 次 · {{ formatTokens(usage.runs) }} 次运行</dd>
      </dl>
      <div v-if="resetReasons.length" class="usage-resets">
        <span class="usage-resets-title">缓存重置</span>
        <span v-for="entry in resetReasons" :key="entry.key" class="usage-chip">
          {{ entry.label }} ×{{ entry.count }}
        </span>
      </div>
      <p v-if="!cacheReported" class="usage-hint">
        供应商未上报缓存用量；命中率仅在有上报时展示。
      </p>
    </div>
  </section>
</template>

<style scoped>
.usage-panel {
  margin-bottom: 8px;
  padding: 8px 12px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: var(--radius, 12px);
  background: var(--surface, #fff);
  box-shadow: var(--shadow-xs, none);
}

.usage-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.usage-title {
  font-size: 13px;
  font-weight: 600;
  color: #374151;
}

.usage-muted {
  font-size: 12px;
  color: #8a919f;
}

.usage-summary {
  flex: 1;
  min-width: 0;
  font-size: 12px;
  color: #5b6472;
}

.usage-cache {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
  font-size: 12px;
  color: #5b6472;
  white-space: nowrap;
}

.usage-cache strong {
  color: #374151;
  font-weight: 600;
}

.usage-cache strong.muted {
  color: #8a919f;
  font-weight: 500;
}

.usage-error {
  font-size: 12px;
  color: #b42318;
}

.usage-refresh {
  margin-left: auto;
}

.link-btn {
  border: none;
  background: none;
  color: var(--brand-600, #3370ff);
  font-size: 12px;
  padding: 0;
  cursor: pointer;
}

.link-btn:disabled {
  color: #b0b6c0;
  cursor: default;
}

.usage-bar {
  margin-top: 6px;
  height: 4px;
  border-radius: 999px;
  background: #eef0f3;
  overflow: hidden;
}

.usage-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--brand-500, #3370ff);
  transition: width 0.2s ease;
}

.usage-details {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px solid #f0f1f3;
}

.usage-grid {
  margin: 0;
  display: grid;
  grid-template-columns: 56px minmax(0, 1fr);
  gap: 4px 10px;
  font-size: 12px;
  line-height: 1.55;
}

.usage-grid dt {
  color: #8a919f;
}

.usage-grid dd {
  margin: 0;
  color: #374151;
  word-break: break-word;
}

.usage-note {
  color: #8a919f;
}

.usage-resets {
  margin-top: 8px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 11px;
}

.usage-resets-title {
  color: #8a919f;
}

.usage-chip {
  padding: 0 8px;
  border: 1px solid #e5e7eb;
  border-radius: 999px;
  background: #f8f9fb;
  color: #5b6472;
  line-height: 20px;
}

.usage-hint {
  margin: 8px 0 0;
  font-size: 11px;
  line-height: 1.5;
  color: #8a919f;
}
</style>
