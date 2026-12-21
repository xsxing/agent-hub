<script setup>
// 管理员「观测与成本」看板：指标卡 + 按天趋势 + 成本/工具/状态明细。
// 所有数据来自 Agent Runtime 管理聚合接口；非管理员由路由守卫与页面双重拦截。
import { computed, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import TrendChart from "../components/TrendChart.vue";
import { ApiError } from "../api";
import {
  getObservabilityOverview,
  getUsageTimeseries,
} from "../api/observability";
import {
  aggregateByGroup,
  aggregateDaily,
  formatCompact,
  formatMs,
  formatNumber,
  formatPercent,
  formatUsd,
  formatUsdTick,
  rangeForDays,
  toolSummary,
} from "../observabilityFormat";
import { useAuthStore } from "../stores/auth";

const RANGES = [
  { days: 7, label: "近 7 天" },
  { days: 30, label: "近 30 天" },
];

const STATUS_LABELS = [
  ["completed", "成功"],
  ["error", "失败"],
  ["cancelled", "已取消"],
  ["loop_cap", "工具循环上限"],
  ["quota_exceeded", "配额超限"],
];

const router = useRouter();
const auth = useAuthStore();

const selectedDays = ref(7);
const loading = ref(true);
const refreshing = ref(false);
const errorMessage = ref("");
const overview = ref(null);
const modelRows = ref([]);
const agentRows = ref([]);

let requestSeq = 0;

async function load() {
  const seq = ++requestSeq;
  if (overview.value === null) loading.value = true;
  else refreshing.value = true;
  errorMessage.value = "";
  const { from, to } = rangeForDays(selectedDays.value);
  try {
    const [overviewData, modelData, agentData] = await Promise.all([
      getObservabilityOverview({ from, to }),
      getUsageTimeseries({ from, to, interval: "day", groupBy: "model" }),
      getUsageTimeseries({ from, to, interval: "day", groupBy: "agent" }),
    ]);
    if (seq !== requestSeq) return;
    overview.value = overviewData;
    modelRows.value = Array.isArray(modelData?.rows) ? modelData.rows : [];
    agentRows.value = Array.isArray(agentData?.rows) ? agentData.rows : [];
  } catch (error) {
    if (seq !== requestSeq) return;
    errorMessage.value =
      error instanceof ApiError ? error.message : "加载观测数据失败";
  } finally {
    if (seq === requestSeq) {
      loading.value = false;
      refreshing.value = false;
    }
  }
}

function selectRange(days) {
  if (selectedDays.value === days) return;
  selectedDays.value = days;
}

watch(selectedDays, () => {
  load();
});

onMounted(async () => {
  if (auth.user && auth.user.role !== "admin") {
    router.replace("/agents/chat");
    return;
  }
  await load();
});

const runs = computed(() => overview.value?.runs || {});
const tokens = computed(() => overview.value?.tokens || {});
const latency = computed(() => overview.value?.latency_ms || {});
const approvals = computed(() => overview.value?.approvals || {});
const tools = computed(() => overview.value?.tools || []);
const toolStats = computed(() => toolSummary(tools.value));
const totalTokens = computed(
  () => Number(tokens.value.prompt || 0) + Number(tokens.value.completion || 0)
);

const cards = computed(() => [
  {
    key: "runs",
    label: "总运行",
    value: formatNumber(runs.value.total || 0),
    sub: `成功 ${formatNumber(runs.value.completed || 0)} · 失败 ${formatNumber(runs.value.error || 0)}`,
  },
  {
    key: "error_rate",
    label: "错误率",
    value: formatPercent(overview.value?.error_rate || 0),
    sub: "失败运行 / 总运行",
  },
  {
    key: "latency",
    label: "平均延迟",
    value: formatMs(latency.value.avg),
    sub: `P95 ${formatMs(latency.value.p95)}`,
  },
  {
    key: "tokens",
    label: "总 Token",
    value: formatNumber(totalTokens.value),
    sub: `缓存命中 ${formatNumber(tokens.value.cached || 0)}`,
  },
  {
    key: "cost",
    label: "总费用",
    value: formatUsd(overview.value?.cost_usd || 0),
    sub: "区间内 llm_usage 费用",
  },
  {
    key: "resilience",
    label: "重试 / Fallback",
    value: `${formatNumber(overview.value?.llm_retries || 0)} / ${formatNumber(
      overview.value?.llm_fallbacks || 0
    )}`,
    sub: "重试次数 / fallback 次数",
  },
  {
    key: "tool_failure",
    label: "工具失败率",
    value: formatPercent(toolStats.value.failureRate),
    sub: `${formatNumber(toolStats.value.failures)} 失败 / ${formatNumber(
      toolStats.value.calls
    )} 调用`,
  },
]);

const dailyRows = computed(() => aggregateDaily(modelRows.value));
const tokenPoints = computed(() =>
  dailyRows.value.map((day) => ({
    label: day.date,
    value: day.tokens,
    detail: `输入 ${formatNumber(day.prompt_tokens)} · 输出 ${formatNumber(
      day.completion_tokens
    )}`,
  }))
);
const costPoints = computed(() =>
  dailyRows.value.map((day) => ({
    label: day.date,
    value: day.cost_usd,
    detail: `${formatNumber(day.calls)} 次调用`,
  }))
);

const modelCostRows = computed(() => aggregateByGroup(modelRows.value));
const agentCostRows = computed(() => aggregateByGroup(agentRows.value));
const statusRows = computed(() =>
  STATUS_LABELS.map(([key, label]) => ({
    key,
    label,
    count: Number(runs.value[key] || 0),
  }))
);

const hasData = computed(
  () =>
    Number(runs.value.total || 0) > 0 ||
    totalTokens.value > 0 ||
    Number(overview.value?.cost_usd || 0) > 0 ||
    tools.value.length > 0 ||
    dailyRows.value.length > 0
);
</script>

<template>
  <main class="observability-page">
    <header class="page-head">
      <div>
        <h2>观测与成本</h2>
        <p class="subtitle">
          运行、模型调用、工具与审批的可观测性概览；数据来源于 agent_runs / agent_events / llm_usage 聚合。
        </p>
      </div>
      <div class="range-switch" role="group" aria-label="时间范围">
        <button
          v-for="range in RANGES"
          :key="range.days"
          type="button"
          class="range-btn"
          :class="{ active: selectedDays === range.days }"
          :aria-pressed="selectedDays === range.days"
          @click="selectRange(range.days)"
        >
          {{ range.label }}
        </button>
      </div>
    </header>

    <div v-if="errorMessage" class="error-bar" role="alert">
      <span>{{ errorMessage }}</span>
      <button type="button" class="retry-btn" @click="load">重试</button>
    </div>

    <div v-if="loading" class="hint">加载中…</div>

    <div
      v-else-if="overview"
      class="dashboard"
      :class="{ refreshing }"
      :aria-busy="refreshing"
    >
      <div v-if="!hasData" class="empty-state" role="status">
        该时间范围内暂无运行或用量数据。
      </div>

      <section class="metric-grid" aria-label="核心指标">
        <article v-for="card in cards" :key="card.key" class="metric-card">
          <span class="metric-label">{{ card.label }}</span>
          <strong class="metric-value">{{ card.value }}</strong>
          <span class="metric-sub">{{ card.sub }}</span>
        </article>
      </section>

      <section class="charts-grid" aria-label="按天趋势">
        <TrendChart
          title="每日 Token"
          subtitle="输入 + 输出 token 总量"
          :points="tokenPoints"
          :value-formatter="formatNumber"
          :tick-formatter="formatCompact"
          aria-label="每日 Token 趋势图"
        />
        <TrendChart
          title="每日费用（USD）"
          subtitle="按模型单价计算的每日费用"
          :points="costPoints"
          :value-formatter="(value) => formatUsd(value)"
          :tick-formatter="formatUsdTick"
          aria-label="每日费用趋势图"
        />
      </section>

      <section class="tables-grid" aria-label="成本明细">
        <div class="panel">
          <h3>按模型成本</h3>
          <div class="table-wrap">
            <table v-if="modelCostRows.length" class="data-table">
              <thead>
                <tr>
                  <th scope="col">模型</th>
                  <th scope="col" class="num">输入 Token</th>
                  <th scope="col" class="num">输出 Token</th>
                  <th scope="col" class="num">调用</th>
                  <th scope="col" class="num">费用</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in modelCostRows" :key="row.group">
                  <td>{{ row.group }}</td>
                  <td class="num">{{ formatNumber(row.prompt_tokens) }}</td>
                  <td class="num">{{ formatNumber(row.completion_tokens) }}</td>
                  <td class="num">{{ formatNumber(row.calls) }}</td>
                  <td class="num">{{ formatUsd(row.cost_usd) }}</td>
                </tr>
              </tbody>
            </table>
            <p v-else class="table-empty">暂无模型用量。</p>
          </div>
        </div>

        <div class="panel">
          <h3>按 Agent 成本</h3>
          <div class="table-wrap">
            <table v-if="agentCostRows.length" class="data-table">
              <thead>
                <tr>
                  <th scope="col">Agent</th>
                  <th scope="col" class="num">输入 Token</th>
                  <th scope="col" class="num">输出 Token</th>
                  <th scope="col" class="num">调用</th>
                  <th scope="col" class="num">费用</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in agentCostRows" :key="row.group">
                  <td>{{ row.group }}</td>
                  <td class="num">{{ formatNumber(row.prompt_tokens) }}</td>
                  <td class="num">{{ formatNumber(row.completion_tokens) }}</td>
                  <td class="num">{{ formatNumber(row.calls) }}</td>
                  <td class="num">{{ formatUsd(row.cost_usd) }}</td>
                </tr>
              </tbody>
            </table>
            <p v-else class="table-empty">暂无 Agent 用量。</p>
          </div>
        </div>
      </section>

      <section class="tables-grid" aria-label="工具与运行状态">
        <div class="panel">
          <h3>工具失败率</h3>
          <div class="table-wrap">
            <table v-if="tools.length" class="data-table">
              <thead>
                <tr>
                  <th scope="col">工具</th>
                  <th scope="col" class="num">调用</th>
                  <th scope="col" class="num">失败</th>
                  <th scope="col" class="num">失败率</th>
                  <th scope="col" class="num">平均耗时</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in tools" :key="row.tool">
                  <td>{{ row.tool }}</td>
                  <td class="num">{{ formatNumber(row.calls) }}</td>
                  <td class="num">{{ formatNumber(row.failures) }}</td>
                  <td class="num">{{ formatPercent(row.failure_rate) }}</td>
                  <td class="num">{{ formatMs(row.avg_duration_ms) }}</td>
                </tr>
              </tbody>
            </table>
            <p v-else class="table-empty">暂无工具调用记录。</p>
          </div>
        </div>

        <div class="panel">
          <h3>运行状态分布</h3>
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th scope="col">状态</th>
                  <th scope="col" class="num">运行数</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in statusRows" :key="row.key">
                  <td>{{ row.label }}</td>
                  <td class="num">{{ formatNumber(row.count) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <h3 class="sub-heading">审批与容错</h3>
          <dl class="summary-list">
            <div>
              <dt>审批通过 / 拒绝 / 取消</dt>
              <dd>
                {{ formatNumber(approvals.approved || 0) }} /
                {{ formatNumber(approvals.rejected || 0) }} /
                {{ formatNumber(approvals.cancelled || 0) }}
              </dd>
            </div>
            <div>
              <dt>模型重试 / fallback</dt>
              <dd>
                {{ formatNumber(overview.llm_retries || 0) }} /
                {{ formatNumber(overview.llm_fallbacks || 0) }}
              </dd>
            </div>
          </dl>
        </div>
      </section>
    </div>
  </main>
</template>

<style scoped>
.observability-page {
  max-width: 1120px;
  margin: 0 auto;
  padding: 24px 16px 48px;
}

.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  margin-bottom: 16px;
}

.page-head h2 {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
}

.subtitle {
  margin: 6px 0 0;
  color: var(--text-secondary, #6b7280);
  font-size: 13px;
  line-height: 1.5;
}

.range-switch {
  display: inline-flex;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 8px;
  overflow: hidden;
  background: var(--surface, #fff);
}

.range-btn {
  border: none;
  background: transparent;
  padding: 8px 14px;
  font-size: 13px;
  color: #5b6472;
  cursor: pointer;
}

.range-btn + .range-btn {
  border-left: 1px solid var(--border, #e5e7eb);
}

.range-btn.active {
  background: #257de0;
  color: #fff;
  font-weight: 600;
}

.range-btn:hover:not(.active) {
  background: rgba(37, 125, 224, 0.08);
}

.hint {
  padding: 24px 0;
  color: #6b7280;
  text-align: center;
}

.error-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin: 12px 0;
  padding: 10px 12px;
  border-radius: 8px;
  background: #fef2f2;
  color: #b91c1c;
  font-size: 13px;
}

.retry-btn {
  border: 1px solid currentColor;
  border-radius: 6px;
  background: transparent;
  color: inherit;
  padding: 4px 10px;
  cursor: pointer;
}

.empty-state {
  margin-bottom: 16px;
  padding: 14px 16px;
  border: 1px dashed var(--border, #e5e7eb);
  border-radius: 10px;
  color: #6b7280;
  font-size: 13px;
  text-align: center;
}

.dashboard {
  transition: opacity 0.15s ease;
}

.dashboard.refreshing {
  opacity: 0.65;
}

.metric-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 12px;
  margin-bottom: 18px;
}

.metric-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 14px 16px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 12px;
  background: var(--surface, #fff);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
}

.metric-label {
  font-size: 12px;
  color: #6b7280;
}

.metric-value {
  font-size: 22px;
  font-weight: 650;
  color: #191919;
  line-height: 1.2;
}

.metric-sub {
  font-size: 11px;
  color: #8a919f;
}

.charts-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
  gap: 16px;
  margin-bottom: 18px;
}

.tables-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
  gap: 16px;
  margin-bottom: 16px;
}

.panel {
  padding: 16px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 12px;
  background: var(--surface, #fff);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
}

.panel h3 {
  margin: 0 0 12px;
  font-size: 15px;
  font-weight: 600;
  color: #191919;
}

.sub-heading {
  margin-top: 18px !important;
}

.table-wrap {
  overflow-x: auto;
}

.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.data-table th,
.data-table td {
  padding: 7px 8px;
  border-bottom: 1px solid var(--border, #e5e7eb);
  text-align: left;
  white-space: nowrap;
}

.data-table th {
  color: #6b7280;
  font-size: 12px;
  font-weight: 600;
}

.data-table .num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.table-empty {
  margin: 8px 0;
  color: #8a919f;
  font-size: 13px;
}

.summary-list {
  display: grid;
  gap: 8px;
  margin: 0;
}

.summary-list > div {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  font-size: 13px;
}

.summary-list dt {
  color: #6b7280;
}

.summary-list dd {
  margin: 0;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
</style>
