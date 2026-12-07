<script setup>
// 会话级联网搜索开关：纯展示组件，状态与持久化由父组件负责。
// - modelValue：当前会话的开关状态；
// - disabled：发送中或工作区未就绪时禁用；
// - saving：PATCH 会话资源进行中；
// - hint：服务端错误或补充说明，显示在 title 上。
const props = defineProps({
  modelValue: { type: Boolean, default: false },
  disabled: { type: Boolean, default: false },
  saving: { type: Boolean, default: false },
  title: { type: String, default: "联网搜索" },
  hint: { type: String, default: "" },
});

const emit = defineEmits(["update:modelValue"]);

function onChange(event) {
  if (props.disabled || props.saving) return;
  emit("update:modelValue", Boolean(event.target.checked));
}
</script>

<template>
  <label
    class="web-search-control"
    :class="{ active: modelValue, disabled: disabled || saving }"
    :title="hint || title"
  >
    <input
      type="checkbox"
      class="web-search-input"
      :checked="modelValue"
      :disabled="disabled || saving"
      @change="onChange"
    />
    <span class="web-search-dot" aria-hidden="true"></span>
    <span class="web-search-label">{{ saving ? "保存中…" : title }}</span>
  </label>
</template>

<style scoped>
.web-search-control {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  border: 1px solid #d0d3d9;
  border-radius: 6px;
  background: #fff;
  color: #3d4451;
  font-size: 13px;
  cursor: pointer;
  user-select: none;
  white-space: nowrap;
}

.web-search-control.active {
  border-color: #2563eb;
  background: #eff6ff;
  color: #1d4ed8;
}

.web-search-control.disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.web-search-input {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  pointer-events: none;
}

.web-search-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #b6bcc6;
}

.web-search-control.active .web-search-dot {
  background: #2563eb;
  box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.15);
}

.web-search-input:focus-visible + .web-search-dot {
  outline: 2px solid #2563eb;
  outline-offset: 2px;
}
</style>
