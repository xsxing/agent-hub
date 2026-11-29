<script setup>
// 知识库多选选择器：按钮 + popover + checkbox 列表 + 管理入口。
// 纯展示组件：知识库列表与选中 id 由父组件持有，本组件只通过 update:modelValue 回传。
import { computed, ref, watch } from "vue";

const props = defineProps({
  knowledgeBases: { type: Array, default: () => [] },
  modelValue: { type: Array, default: () => [] },
  disabled: { type: Boolean, default: false },
  error: { type: String, default: "" },
});

const emit = defineEmits(["update:modelValue"]);

const open = ref(false);

const selectedIds = computed(() =>
  Array.isArray(props.modelValue) ? props.modelValue : []
);

const buttonLabel = computed(() =>
  selectedIds.value.length ? `知识库 (${selectedIds.value.length})` : "知识库"
);

const kbList = computed(() =>
  Array.isArray(props.knowledgeBases) ? props.knowledgeBases : []
);

// 发送中禁止操作：已经打开的面板也一并收起
watch(
  () => props.disabled,
  (disabled) => {
    if (disabled) open.value = false;
  }
);

function toggle(id) {
  if (props.disabled) return;
  const selected = selectedIds.value;
  const next = selected.includes(id)
    ? selected.filter((item) => item !== id)
    : [...selected, id];
  emit("update:modelValue", next);
}

function close() {
  open.value = false;
}
</script>

<template>
  <div class="skill-control">
    <button
      type="button"
      class="btn btn-secondary"
      :disabled="disabled"
      aria-haspopup="true"
      :aria-expanded="open"
      @click="open = !open"
    >
      {{ buttonLabel }}
    </button>
    <div v-if="open" class="skill-popover">
      <div v-if="error" class="error-bar" role="alert">{{ error }}</div>
      <div v-else-if="kbList.length === 0" class="hint">
        还没有知识库，去“知识库”页创建并上传文档。
      </div>
      <label v-for="kb in kbList" :key="kb.id" class="skill-row">
        <input
          type="checkbox"
          :checked="selectedIds.includes(kb.id)"
          :disabled="disabled"
          @change="toggle(kb.id)"
        />
        <span class="skill-name">{{ kb.name }}</span>
        <span class="skill-desc">{{ kb.description || "无描述" }}</span>
      </label>
      <div class="skill-actions">
        <router-link to="/knowledge" class="btn btn-secondary" @click="close">
          管理知识库
        </router-link>
        <button type="button" class="btn btn-secondary" @click="close">
          关闭
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.skill-control {
  position: relative;
}

.skill-popover {
  position: absolute;
  right: 0;
  top: calc(100% + 6px);
  z-index: 20;
  width: 320px;
  max-height: 360px;
  overflow-y: auto;
  padding: 10px;
  border: 1px solid #d0d3d9;
  border-radius: 8px;
  background: #fff;
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.12);
}

.hint {
  text-align: center;
  color: #8a919f;
  font-size: 13px;
  padding: 10px 0;
}

.error-bar {
  margin-bottom: 8px;
  padding: 8px 12px;
  border: 1px solid #f5c2c7;
  border-radius: 6px;
  background: #fdf0f1;
  color: #b42318;
  font-size: 13px;
}

.skill-row {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 2px 8px;
  padding: 7px 4px;
  border-radius: 6px;
  cursor: pointer;
}

.skill-row:hover {
  background: #f5f6f8;
}

.skill-row input {
  grid-row: span 2;
  margin-top: 3px;
}

.skill-name {
  color: #374151;
  font-size: 13px;
  font-weight: 600;
}

.skill-desc {
  color: #8a919f;
  font-size: 12px;
  line-height: 1.4;
}

.skill-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px solid #eef0f3;
}
</style>
