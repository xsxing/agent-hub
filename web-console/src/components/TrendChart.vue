<script setup>
// 轻量 SVG 折线趋势图（单序列，无图表库依赖）。
// 遵循数据可视化规范：单序列不用图例、2px 线、细网格、端点直接标注、
// 悬停/键盘 tooltip、可展开数据表、浅色/深色两套已验证配色。
import { computed, ref } from "vue";

const props = defineProps({
  title: { type: String, required: true },
  subtitle: { type: String, default: "" },
  // [{ label: "2026-12-20", value: 123, detail?: "输入 100 · 输出 23" }]
  points: { type: Array, default: () => [] },
  valueFormatter: { type: Function, default: (value) => String(value) },
  tickFormatter: { type: Function, default: (value) => String(value) },
  ariaLabel: { type: String, default: "" },
});

const WIDTH = 640;
const HEIGHT = 230;
const MARGIN = { top: 20, right: 24, bottom: 36, left: 64 };
const PLOT_WIDTH = WIDTH - MARGIN.left - MARGIN.right;
const PLOT_HEIGHT = HEIGHT - MARGIN.top - MARGIN.bottom;

const activeIndex = ref(null);
const focused = ref(false);
const showTable = ref(false);

const normalizedPoints = computed(() =>
  (props.points || []).map((point, index) => ({
    label: String(point?.label ?? index),
    value: Number(point?.value) || 0,
    detail: point?.detail ? String(point.detail) : "",
  }))
);

function niceStep(raw) {
  if (!Number.isFinite(raw) || raw <= 0) return 1;
  const exponent = Math.floor(Math.log10(raw));
  const power = 10 ** exponent;
  const fraction = raw / power;
  let nice;
  if (fraction <= 1) nice = 1;
  else if (fraction <= 2) nice = 2;
  else if (fraction <= 2.5) nice = 2.5;
  else if (fraction <= 5) nice = 5;
  else nice = 10;
  return nice * power;
}

const yTicks = computed(() => {
  const values = normalizedPoints.value.map((point) => point.value);
  const maxValue = Math.max(1, ...values, 0);
  const step = niceStep(maxValue / 4);
  const top = Math.ceil(maxValue / step) * step;
  const ticks = [];
  for (let value = 0; value <= top + step * 1e-9; value += step) {
    ticks.push(Number(value.toFixed(10)));
  }
  return ticks;
});

const yMax = computed(() => yTicks.value[yTicks.value.length - 1] || 1);

function xFor(index) {
  const count = normalizedPoints.value.length;
  if (count <= 1) return MARGIN.left + PLOT_WIDTH / 2;
  return MARGIN.left + (index / (count - 1)) * PLOT_WIDTH;
}

function yFor(value) {
  return MARGIN.top + PLOT_HEIGHT - (value / yMax.value) * PLOT_HEIGHT;
}

const coordinates = computed(() =>
  normalizedPoints.value.map((point, index) => ({
    ...point,
    x: xFor(index),
    y: yFor(point.value),
  }))
);

const linePath = computed(() => {
  const coords = coordinates.value;
  if (!coords.length) return "";
  if (coords.length === 1) {
    return `M ${coords[0].x} ${coords[0].y}`;
  }
  return coords
    .map((point, index) => `${index === 0 ? "M" : "L"} ${point.x} ${point.y}`)
    .join(" ");
});

const areaPath = computed(() => {
  const coords = coordinates.value;
  if (!coords.length) return "";
  const baseline = yFor(0);
  const first = coords[0];
  const last = coords[coords.length - 1];
  const line = coords
    .map((point, index) => `${index === 0 ? "M" : "L"} ${point.x} ${point.y}`)
    .join(" ");
  return `${line} L ${last.x} ${baseline} L ${first.x} ${baseline} Z`;
});

const xTickIndexes = computed(() => {
  const count = normalizedPoints.value.length;
  if (count <= 7) return normalizedPoints.value.map((_, index) => index);
  const step = Math.ceil(count / 6);
  const indexes = [];
  for (let index = 0; index < count; index += step) indexes.push(index);
  if (indexes[indexes.length - 1] !== count - 1) indexes.push(count - 1);
  return indexes;
});

function shortLabel(label) {
  return label.length >= 10 ? label.slice(5) : label;
}

const activePoint = computed(() => {
  if (activeIndex.value === null) return null;
  return coordinates.value[activeIndex.value] || null;
});

const lastIndex = computed(() => normalizedPoints.value.length - 1);
const lastPoint = computed(() =>
  lastIndex.value >= 0 ? coordinates.value[lastIndex.value] : null
);

const endLabelPosition = computed(() => {
  if (!lastPoint.value) return { x: 0, y: 0 };
  return {
    x: Math.min(WIDTH - MARGIN.right - 4, Math.max(MARGIN.left + 16, lastPoint.value.x)),
    y: Math.max(MARGIN.top + 12, lastPoint.value.y - 10),
  };
});

const tooltipStyle = computed(() => {
  if (!activePoint.value) return {};
  const left = Math.min(
    88,
    Math.max(12, (activePoint.value.x / WIDTH) * 100)
  );
  const top = Math.max(4, (activePoint.value.y / HEIGHT) * 100 - 2);
  return { left: `${left}%`, top: `${top}%` };
});

function setActiveFromEvent(event) {
  const count = normalizedPoints.value.length;
  if (!count) return;
  const rect = event.currentTarget.getBoundingClientRect();
  if (!rect.width) return;
  const ratio = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
  activeIndex.value = Math.round(ratio * (count - 1));
}

function onPointerMove(event) {
  setActiveFromEvent(event);
}

function onPointerLeave() {
  if (!focused.value) activeIndex.value = null;
}

function onFocus() {
  focused.value = true;
  if (activeIndex.value === null && normalizedPoints.value.length) {
    activeIndex.value = Math.min(1, normalizedPoints.value.length - 1);
  }
}

function onBlur() {
  focused.value = false;
  activeIndex.value = null;
}

function onKeydown(event) {
  const count = normalizedPoints.value.length;
  if (!count) return;
  if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
  event.preventDefault();
  const current = activeIndex.value === null ? 0 : activeIndex.value;
  if (event.key === "ArrowLeft") activeIndex.value = Math.max(0, current - 1);
  else if (event.key === "ArrowRight") activeIndex.value = Math.min(count - 1, current + 1);
  else if (event.key === "Home") activeIndex.value = 0;
  else activeIndex.value = count - 1;
}
</script>

<template>
  <figure class="viz-root trend-chart">
    <figcaption class="chart-head">
      <div>
        <h3>{{ title }}</h3>
        <p v-if="subtitle" class="chart-subtitle">{{ subtitle }}</p>
      </div>
      <button
        v-if="normalizedPoints.length"
        type="button"
        class="table-toggle"
        :aria-expanded="showTable"
        @click="showTable = !showTable"
      >
        {{ showTable ? "隐藏数据表" : "查看数据表" }}
      </button>
    </figcaption>

    <p v-if="!normalizedPoints.length" class="chart-empty">暂无数据</p>
    <div v-else class="chart-shell">
      <svg
        class="chart-svg"
        :viewBox="`0 0 ${WIDTH} ${HEIGHT}`"
        role="img"
        :aria-label="ariaLabel || `${title}趋势图`"
        tabindex="0"
        @keydown="onKeydown"
        @focus="onFocus"
        @blur="onBlur"
      >
        <title>{{ title }}</title>
        <g class="grid">
          <template v-for="tick in yTicks" :key="tick">
            <line
              :x1="MARGIN.left"
              :x2="WIDTH - MARGIN.right"
              :y1="yFor(tick)"
              :y2="yFor(tick)"
            />
            <text
              class="axis-text y-tick"
              :x="MARGIN.left - 8"
              :y="yFor(tick)"
              text-anchor="end"
              dominant-baseline="middle"
            >
              {{ tickFormatter(tick) }}
            </text>
          </template>
        </g>
        <line
          class="axis-line"
          :x1="MARGIN.left"
          :x2="WIDTH - MARGIN.right"
          :y1="yFor(0)"
          :y2="yFor(0)"
        />
        <path v-if="areaPath" class="series-area" :d="areaPath" />
        <path v-if="linePath" class="series-line" :d="linePath" />
        <g class="x-ticks">
          <template v-for="index in xTickIndexes" :key="index">
            <text
              class="axis-text x-tick"
              :x="xFor(index)"
              :y="HEIGHT - 12"
              text-anchor="middle"
            >
              {{ shortLabel(normalizedPoints[index].label) }}
            </text>
          </template>
        </g>
        <line
          v-if="activePoint"
          class="crosshair"
          :x1="activePoint.x"
          :x2="activePoint.x"
          :y1="MARGIN.top"
          :y2="MARGIN.top + PLOT_HEIGHT"
        />
        <template v-if="lastPoint">
          <circle
            class="end-dot"
            :cx="lastPoint.x"
            :cy="lastPoint.y"
            r="4"
          />
          <text
            class="end-label"
            :x="endLabelPosition.x"
            :y="endLabelPosition.y"
            text-anchor="middle"
          >
            {{ valueFormatter(lastPoint.value) }}
          </text>
        </template>
        <circle
          v-if="activePoint"
          class="active-dot"
          :cx="activePoint.x"
          :cy="activePoint.y"
          r="4"
        />
        <rect
          class="plot-hit"
          :x="MARGIN.left"
          :y="MARGIN.top"
          :width="PLOT_WIDTH"
          :height="PLOT_HEIGHT"
          @pointermove="onPointerMove"
          @pointerleave="onPointerLeave"
        />
      </svg>

      <div
        v-if="activePoint"
        class="chart-tooltip"
        role="status"
        :style="tooltipStyle"
      >
        <span class="tooltip-value">{{ valueFormatter(activePoint.value) }}</span>
        <span class="tooltip-label">{{ activePoint.label }}</span>
        <span v-if="activePoint.detail" class="tooltip-detail">
          {{ activePoint.detail }}
        </span>
      </div>
    </div>

    <table v-if="showTable && normalizedPoints.length" class="chart-table">
      <caption>{{ title }}数据表</caption>
      <thead>
        <tr>
          <th scope="col">日期</th>
          <th scope="col">数值</th>
          <th v-if="normalizedPoints.some((point) => point.detail)" scope="col">明细</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="point in normalizedPoints" :key="point.label">
          <td>{{ point.label }}</td>
          <td class="numeric">{{ valueFormatter(point.value) }}</td>
          <td v-if="normalizedPoints.some((item) => item.detail)">
            {{ point.detail || "—" }}
          </td>
        </tr>
      </tbody>
    </table>
  </figure>
</template>

<style scoped>
.viz-root {
  --surface-1: #ffffff;
  --text-primary: #191919;
  --text-secondary: #666666;
  --grid: #e7e7e7;
  --axis: #c2c2c2;
  --series-1: #257de0;
  --border: rgba(11, 11, 11, 0.1);
  margin: 0;
  padding: 16px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--surface-1);
  color: var(--text-primary);
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
}

@media (prefers-color-scheme: dark) {
  .viz-root {
    --surface-1: #191919;
    --text-primary: #efefef;
    --text-secondary: #9c9c9c;
    --grid: #303030;
    --axis: #474747;
    --series-1: #338ced;
    --border: rgba(255, 255, 255, 0.1);
  }
}

:root[data-theme="dark"] .viz-root {
  --surface-1: #191919;
  --text-primary: #efefef;
  --text-secondary: #9c9c9c;
  --grid: #303030;
  --axis: #474747;
  --series-1: #338ced;
  --border: rgba(255, 255, 255, 0.1);
}

.chart-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
}

.chart-head h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.chart-subtitle {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--text-secondary);
}

.table-toggle {
  border: 1px solid var(--border);
  border-radius: 6px;
  background: transparent;
  color: var(--text-secondary);
  font-size: 12px;
  padding: 4px 8px;
  cursor: pointer;
  white-space: nowrap;
}

.table-toggle:hover {
  color: var(--text-primary);
  background: rgba(127, 127, 127, 0.08);
}

.chart-empty {
  margin: 24px 0;
  color: var(--text-secondary);
  font-size: 13px;
  text-align: center;
}

.chart-shell {
  position: relative;
}

.chart-svg {
  display: block;
  width: 100%;
  height: auto;
  overflow: visible;
  outline: none;
}

.chart-svg:focus-visible {
  outline: 2px solid var(--series-1);
  outline-offset: 2px;
  border-radius: 6px;
}

.grid line {
  stroke: var(--grid);
  stroke-width: 1;
  shape-rendering: crispEdges;
}

.axis-line {
  stroke: var(--axis);
  stroke-width: 1;
  shape-rendering: crispEdges;
}

.axis-text {
  fill: var(--text-secondary);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.series-line {
  fill: none;
  stroke: var(--series-1);
  stroke-width: 2;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.series-area {
  fill: var(--series-1);
  fill-opacity: 0.1;
}

.crosshair {
  stroke: var(--text-secondary);
  stroke-width: 1;
  stroke-opacity: 0.45;
}

.end-dot,
.active-dot {
  fill: var(--series-1);
  stroke: var(--surface-1);
  stroke-width: 2;
}

.end-label {
  fill: var(--text-primary);
  font-size: 12px;
  font-weight: 600;
}

.plot-hit {
  fill: transparent;
  cursor: crosshair;
}

.chart-tooltip {
  position: absolute;
  transform: translate(-50%, -110%);
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface-1);
  color: var(--text-primary);
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.12);
  pointer-events: none;
  white-space: nowrap;
  font-size: 12px;
  z-index: 2;
}

.tooltip-value {
  font-weight: 600;
  font-size: 13px;
}

.tooltip-label,
.tooltip-detail {
  color: var(--text-secondary);
}

.chart-table {
  width: 100%;
  border-collapse: collapse;
  margin-top: 12px;
  font-size: 12px;
}

.chart-table caption {
  caption-side: top;
  text-align: left;
  color: var(--text-secondary);
  padding-bottom: 4px;
}

.chart-table th,
.chart-table td {
  padding: 6px 8px;
  border-bottom: 1px solid var(--grid);
  text-align: left;
}

.chart-table th {
  color: var(--text-secondary);
  font-weight: 600;
}

.chart-table .numeric {
  font-variant-numeric: tabular-nums;
  text-align: right;
}
</style>
