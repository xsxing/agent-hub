<script setup>
// 对话流中的单个动作步骤：工具或审批。轻量一行，不占卡片。
// 有 checkpoint id 时提供 `⋯` 菜单，确认后 emit restore（回退到此前/审批前）。
import { computed, ref } from "vue";

const props = defineProps({
  kind: { type: String, default: "tool" },
  title: { type: String, default: "" },
  status: { type: String, default: "" },
  reason: { type: String, default: "" },
  checkpointId: { type: String, default: "" },
  restoring: { type: Boolean, default: false },
  // 工具结果信任等级与来源（design.md D8）；旧事件/旧 checkpoint 为空时不显示徽标。
  trust: { type: String, default: "" },
  source: { type: String, default: "" },
});

const emit = defineEmits(["restore"]);

const menuOpen = ref(false);

const kindLabel = computed(() =>
  props.kind === "approval" ? "审批" : "工具"
);
const restoreLabel = computed(() =>
  props.kind === "approval" ? "回退到审批前" : "回退到此前"
);
const statusClass = computed(() => {
  if (props.status === "已批准") return "approved";
  if (props.status === "已拒绝") return "rejected";
  return "";
});

// 只给非可信来源显示徽标；trusted/unknown/缺失一律不标记。
const TRUST_LABELS = {
  untrusted: "外部内容",
  user_provided: "用户技能",
  user_context: "用户记忆",
  derived: "历史摘要",
};
const trustLabel = computed(() => TRUST_LABELS[props.trust] || "");
const sourceLabel = computed(() =>
  trustLabel.value && props.source ? props.source : ""
);
const trustTitle = computed(() =>
  sourceLabel.value ? `${trustLabel.value}（来源：${sourceLabel.value}）` : trustLabel.value
);

function onRestore() {
  if (!props.checkpointId || props.restoring) return;
  emit("restore", props.checkpointId);
}
</script>

<template>
  <div class="action-step" :class="[kind, statusClass]">
    <span class="step-label">{{ kindLabel }} · {{ title }}</span>
    <span
      v-if="trustLabel"
      class="step-trust"
      :class="`trust-${trust}`"
      :title="trustTitle"
      :aria-label="trustTitle"
    >
      {{ trustLabel }}<template v-if="sourceLabel"> · {{ sourceLabel }}</template>
    </span>
    <span v-if="status" class="step-status" :class="statusClass">{{ status }}</span>
    <span v-if="reason" class="step-reason">原因：{{ reason }}</span>

    <div v-if="checkpointId" class="step-menu">
      <button
        type="button"
        class="step-menu-toggle"
        aria-label="步骤操作"
        :aria-expanded="menuOpen"
        @click="menuOpen = !menuOpen"
      >
        ⋯
      </button>
      <button
        v-if="menuOpen"
        type="button"
        class="step-menu-item"
        :disabled="restoring"
        @click="onRestore"
      >
        {{ restoring ? "回退中…" : restoreLabel }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.action-step {
  display: flex;
  align-items: center;
  gap: 8px;
  width: fit-content;
  max-width: 100%;
  margin: 2px 0 2px 2px;
  padding: 1px 2px;
  color: var(--text-muted, #8a919f);
  font-size: 12px;
  line-height: 1.7;
}

.action-step::before {
  content: "";
  flex-shrink: 0;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: #c4c9d2;
}

.step-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.step-trust {
  flex-shrink: 0;
  padding: 0 7px;
  border-radius: 999px;
  font-size: 11px;
  line-height: 17px;
  background: #fff7e6;
  color: #b45309;
}

.step-trust.trust-user_provided {
  background: #eff4ff;
  color: #245bdb;
}

.step-trust.trust-user_context {
  background: #f4f0ff;
  color: #6938ef;
}

.step-trust.trust-derived {
  background: #eef2f6;
  color: #5b6472;
}

.step-status {
  flex-shrink: 0;
  padding: 0 7px;
  border-radius: 999px;
  font-size: 11px;
  line-height: 17px;
  background: #eef2f6;
  color: #5b6472;
}

.step-status.approved {
  background: #ecfdf3;
  color: #027a48;
}

.step-status.rejected {
  background: #fdf0f1;
  color: #b42318;
}

.step-reason {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: #98a2b3;
}

.step-menu {
  position: relative;
  flex-shrink: 0;
}

.step-menu-toggle {
  padding: 0 5px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: #98a2b3;
  font-size: 13px;
  line-height: 18px;
  cursor: pointer;
}

.step-menu-toggle:hover,
.step-menu-toggle[aria-expanded="true"] {
  background: #f0f1f3;
  color: #5b6472;
}

.step-menu-item {
  position: absolute;
  top: 22px;
  left: 0;
  z-index: 20;
  padding: 5px 10px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
  color: #374151;
  font-size: 12px;
  white-space: nowrap;
  box-shadow: 0 6px 16px rgba(15, 23, 42, 0.12);
  cursor: pointer;
}

.step-menu-item:hover:not(:disabled) {
  border-color: #3370ff;
  color: #3370ff;
}

.step-menu-item:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
</style>
