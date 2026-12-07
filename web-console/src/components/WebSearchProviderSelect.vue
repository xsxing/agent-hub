<script setup>
// 会话级搜索源选择：空字符串 = 自动（跟随全局 / 模型），否则强制 deepseek/tavily。
import { computed } from "vue";

const props = defineProps({
  modelValue: { type: String, default: "" },
  providers: { type: Array, default: () => [] },
  defaultProvider: { type: String, default: "" },
  disabled: { type: Boolean, default: false },
  saving: { type: Boolean, default: false },
  hint: { type: String, default: "" },
});

const emit = defineEmits(["update:modelValue"]);

const LABELS = { deepseek: "DeepSeek", tavily: "Tavily" };

const options = computed(() =>
  (Array.isArray(props.providers) ? props.providers : [])
    .filter((name) => name === "deepseek" || name === "tavily")
    .map((name) => ({ value: name, label: LABELS[name] || name }))
);

const autoLabel = computed(() => {
  const label = LABELS[props.defaultProvider];
  return label ? `自动（${label}）` : "自动";
});

const locked = computed(() => props.disabled || props.saving);

function onChange(event) {
  if (locked.value) return;
  emit("update:modelValue", event.target.value);
}
</script>

<template>
  <label class="web-search-provider" :title="hint || '选择本会话的联网搜索源'">
    <span class="web-search-provider-label">{{ saving ? "保存中…" : "搜索源" }}</span>
    <select
      :value="modelValue"
      :disabled="locked"
      aria-label="联网搜索源"
      @change="onChange"
    >
      <option value="">{{ autoLabel }}</option>
      <option v-for="option in options" :key="option.value" :value="option.value">
        {{ option.label }}
      </option>
    </select>
  </label>
</template>

<style scoped>
.web-search-provider {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 8px;
  border: 1px solid #d0d3d9;
  border-radius: 6px;
  background: #fff;
  color: #3d4451;
  font-size: 13px;
  white-space: nowrap;
}

.web-search-provider-label {
  color: #6b7280;
}

.web-search-provider select {
  border: none;
  background: transparent;
  color: inherit;
  font-size: 13px;
  outline: none;
  cursor: pointer;
}

.web-search-provider select:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}
</style>
