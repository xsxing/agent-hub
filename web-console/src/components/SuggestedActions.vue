<script setup>
// 建议动作按钮组：简历对话与普通对话共用。
// - 只在 actions 为非空数组且至少有一项形状正确时渲染；
// - 元素必须是对象且有非空 label 与 message 才渲染按钮（缺任一字段不渲染）；
// - 点击 emit("select", action)，由父层决定是否发送。
import { computed } from "vue";

const props = defineProps({
  actions: { type: Array, default: () => [] },
  disabled: { type: Boolean, default: false },
});

defineEmits(["select"]);

/** 过滤出可渲染的项：对象且 label/message 都是非空字符串。 */
const items = computed(() => {
  if (!Array.isArray(props.actions)) return [];
  return props.actions.filter(
    (action) =>
      action &&
      typeof action === "object" &&
      typeof action.label === "string" &&
      action.label.trim() !== "" &&
      typeof action.message === "string" &&
      action.message.trim() !== ""
  );
});
</script>

<template>
  <div
    v-if="items.length"
    class="suggested-actions"
    role="group"
    aria-label="建议操作"
  >
    <button
      v-for="(action, index) in items"
      :key="action.action || index"
      type="button"
      class="btn btn-secondary suggested"
      :disabled="disabled"
      @click="$emit('select', action)"
    >
      {{ action.label }}
    </button>
  </div>
</template>

<style scoped>
.suggested-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 0 16px 8px;
}

.suggested {
  font-size: 13px;
  padding: 6px 12px;
}
</style>
