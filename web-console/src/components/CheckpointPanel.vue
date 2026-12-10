<script setup>
// 内联 checkpoint 分组：按所属消息嵌在对话流里，按工具/审批/压缩/轮末分行展示，
// 每行独立展开与回退二次确认（design.md D7/D8）。
import { computed, ref } from "vue";

const props = defineProps({
  checkpoints: { type: Array, default: () => [] },
  restoringId: { type: String, default: "" },
});

const emit = defineEmits(["restore"]);

const expanded = ref({});
const confirmingId = ref("");

const CATEGORY_ORDER = [
  "tool_result",
  "before_approval",
  "before_compression",
  "turn_end",
];
const CATEGORY_LABELS = {
  tool_result: "工具",
  before_approval: "审批",
  before_compression: "压缩",
  turn_end: "轮末",
};

function labelDetail(label, prefix) {
  const text = (label || "").trim();
  if (!text) return "";
  return text.startsWith(prefix) ? text.slice(prefix.length).trim() : text;
}

function groupTitle(key, items) {
  if (key === "tool_result" || key === "before_approval") {
    const prefix = CATEGORY_LABELS[key];
    const names = [
      ...new Set(items.map((cp) => labelDetail(cp.label, prefix)).filter(Boolean)),
    ];
    return `${prefix} · ${names.join(", ")}`;
  }
  if (key === "before_compression") return "上下文压缩";
  if (key === "turn_end") return "本轮结束";
  return (items[0] && items[0].label) || key;
}

// 同一消息下按类别分行；工具和审批不再合并成一行。
const categoryGroups = computed(() => {
  const groups = new Map();
  for (const cp of props.checkpoints) {
    const key =
      cp && typeof cp.stage === "string" && cp.stage ? cp.stage : "other";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(cp);
  }
  const keys = [
    ...CATEGORY_ORDER,
    ...[...groups.keys()].filter((key) => !CATEGORY_ORDER.includes(key)),
  ];
  return keys
    .filter((key) => groups.has(key))
    .map((key) => ({
      key,
      title: groupTitle(key, groups.get(key)),
      checkpoints: groups.get(key),
    }));
});

function formatTime(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function toggleGroup(key) {
  expanded.value = { ...expanded.value, [key]: !expanded.value[key] };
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
  <section v-if="checkpoints.length" class="cp-groups">
    <div v-for="group in categoryGroups" :key="group.key" class="cp-group">
      <button
        type="button"
        class="cp-toggle"
        :aria-expanded="!!expanded[group.key]"
        @click="toggleGroup(group.key)"
      >
        <span
          class="cp-chevron"
          :class="{ open: expanded[group.key] }"
          aria-hidden="true"
          >›</span
        >
        <span class="cp-toggle-label">{{ group.title }}</span>
      </button>

      <ul v-if="expanded[group.key]" class="cp-list">
        <li v-for="cp in group.checkpoints" :key="cp.id" class="cp-item">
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
    </div>
  </section>
</template>

<style scoped>
.cp-groups {
  margin: 6px 0;
  padding: 2px 10px;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  background: #fff;
}

.cp-group {
  padding: 5px 0;
}

.cp-group + .cp-group {
  border-top: 1px solid #f0f1f3;
}

.cp-toggle {
  display: flex;
  align-items: center;
  gap: 4px;
  width: 100%;
  padding: 0;
  border: none;
  background: none;
  color: #5b6472;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}

.cp-toggle:hover {
  color: #3370ff;
}

.cp-chevron {
  display: inline-block;
  font-size: 14px;
  line-height: 1;
  transition: transform 0.15s ease;
}

.cp-chevron.open {
  transform: rotate(90deg);
}

.cp-toggle-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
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

.cp-list {
  list-style: none;
  margin: 6px 0 0;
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
  color: #98a2b3;
  font-size: 11px;
  flex-shrink: 0;
}

.cp-confirm {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 6px;
  font-size: 12px;
}

.cp-actions {
  display: flex;
  justify-content: flex-end;
  margin-top: 6px;
}

.warn {
  color: #b42318;
  font-size: 12px;
}
</style>
