<script setup>
// 可折叠的「思考过程」区块：展示推理模型返回的 reasoning 内容。
// - 流式且正文尚未开始时默认展开，随 reasoning 增量更新；
// - 正文出现或运行结束后默认收起；用户一旦手动切换，就始终尊重用户选择；
// - 思考内容同样走 MarkdownView（marked + DOMPurify）消毒链路，绝不直接 v-html。
import { computed, ref, useId, watch } from "vue";
import MarkdownView from "./MarkdownView.vue";

const props = defineProps({
  reasoning: { type: String, default: "" },
  streaming: { type: Boolean, default: false },
  // 正文是否已有内容：决定自动收起时机
  hasContent: { type: Boolean, default: false },
  workspaceId: { type: String, default: "" },
});

const panelId = useId();

const hasReasoning = computed(
  () => typeof props.reasoning === "string" && props.reasoning.trim() !== ""
);

// null = 跟随自动状态；true/false = 用户显式展开/收起
const userOpen = ref(null);

// 流式且正文为空时自动展开；正文开始或运行结束后自动收起
const autoOpen = computed(() => props.streaming && !props.hasContent);

const isOpen = computed(() =>
  userOpen.value === null ? autoOpen.value : userOpen.value
);

function toggle() {
  userOpen.value = !isOpen.value;
}

// 思考内容被清空（切换会话 / 新消息复用组件）时回到自动状态
watch(
  () => props.reasoning,
  (value) => {
    if (typeof value !== "string" || value.trim() === "") userOpen.value = null;
  }
);
</script>

<template>
  <div v-if="hasReasoning" class="thinking-block">
    <button
      type="button"
      class="thinking-toggle"
      :aria-expanded="isOpen"
      :aria-controls="panelId"
      @click="toggle"
    >
      <span class="thinking-chevron" :class="{ open: isOpen }" aria-hidden="true">›</span>
      <span class="thinking-label">思考过程</span>
      <span v-if="streaming" class="thinking-live">思考中…</span>
    </button>
    <div v-show="isOpen" :id="panelId" class="thinking-panel">
      <MarkdownView :text="reasoning" :workspace-id="workspaceId" />
    </div>
  </div>
</template>

<style scoped>
.thinking-block {
  margin-bottom: 10px;
}

.thinking-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 8px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface-soft);
  color: var(--text-muted);
  font-size: 12.5px;
  font-weight: 600;
  line-height: 1.4;
  cursor: pointer;
  transition: border-color 0.15s ease, color 0.15s ease;
}

.thinking-toggle:hover {
  border-color: var(--brand-200);
  color: var(--brand-600);
}

.thinking-toggle:focus-visible {
  outline: 2px solid var(--brand-200);
  outline-offset: 2px;
}

.thinking-chevron {
  display: inline-block;
  font-size: 14px;
  line-height: 1;
  transition: transform 0.15s ease;
}

.thinking-chevron.open {
  transform: rotate(90deg);
}

.thinking-live {
  padding: 0 6px;
  border-radius: 999px;
  background: var(--brand-50);
  color: var(--brand-600);
  font-size: 11.5px;
  font-weight: 500;
}

.thinking-panel {
  margin-top: 6px;
  padding: 8px 10px;
  max-height: 260px;
  overflow-y: auto;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface-soft);
  color: var(--text-muted);
  font-size: 13.5px;
  line-height: 1.6;
}
</style>
