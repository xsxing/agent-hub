<script setup>
// 输入框上方的待发送附件：只展示内容标题与类型，不暴露内部 pasted 路径。
// 附件由 usePasteAttachment 维护；点击 × 仅移除本轮待发送附件。
defineProps({
  attachments: { type: Array, default: () => [] },
});

defineEmits(["remove"]);
</script>

<template>
  <div v-if="attachments.length" class="composer-attachments" aria-label="待发送附件">
    <div
      v-for="item in attachments"
      :key="item.path"
      class="composer-attachment"
      :title="item.title"
    >
      <span class="attachment-icon" aria-hidden="true">
        <svg viewBox="0 0 24 24" width="16" height="16">
          <path d="M6 3h8l4 4v14H6z" />
          <path d="M14 3v4h4" />
          <path d="M9 12h6M9 15h6M9 18h4" />
        </svg>
      </span>
      <span class="attachment-meta">
        <span class="attachment-name">{{ item.title }}</span>
        <span class="attachment-type">文档</span>
      </span>
      <button
        type="button"
        class="attachment-remove"
        aria-label="移除附件"
        @click="$emit('remove', item.path)"
      >
        ×
      </button>
    </div>
  </div>
</template>

<style scoped>
.composer-attachments {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 0 2px 8px;
}

.composer-attachment {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  max-width: min(320px, 100%);
  padding: 5px 8px 5px 6px;
  border: 1px solid #dbe3f0;
  border-radius: 10px;
  background: #f7f9fd;
  color: #1f2329;
}

.attachment-icon {
  display: grid;
  place-items: center;
  flex-shrink: 0;
  width: 26px;
  height: 26px;
  border-radius: 7px;
  background: #eef4ff;
  color: var(--brand-600, #3370ff);
}

.attachment-icon svg {
  fill: none;
  stroke: currentColor;
  stroke-width: 1.7;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.attachment-meta {
  display: flex;
  flex-direction: column;
  min-width: 0;
  line-height: 1.3;
}

.attachment-name {
  max-width: 220px;
  overflow: hidden;
  font-size: 12.5px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.attachment-type {
  color: #8a919f;
  font-size: 10.5px;
}

.attachment-remove {
  flex-shrink: 0;
  width: 20px;
  height: 20px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: #6b7280;
  font-size: 15px;
  line-height: 1;
  cursor: pointer;
}

.attachment-remove:hover {
  background: #fee4e2;
  color: #b42318;
}
</style>
