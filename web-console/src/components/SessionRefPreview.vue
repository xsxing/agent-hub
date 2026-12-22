<script setup>
// 发送前引用预览卡片：展示将被注入的消息、字符数、预计 Token 与截断标记。
defineProps({
  references: { type: Array, default: () => [] },
  loading: { type: Boolean, default: false },
  error: { type: String, default: "" },
});
</script>

<template>
  <section
    v-if="loading || error || references.length"
    class="session-ref-preview"
    aria-label="引用预览"
  >
    <header class="preview-head">
      <strong>引用预览</strong>
      <span v-if="loading" class="preview-status">计算中…</span>
    </header>
    <div v-if="error" class="preview-error" role="alert">{{ error }}</div>
    <div v-for="ref in references" :key="ref.session_id" class="preview-ref">
      <div class="preview-ref-head">
        <span class="ref-title">会话：{{ ref.title || "会话" }}</span>
        <span class="ref-meta">
          {{ ref.chars || 0 }} 字符 · 约 {{ ref.tokens || 0 }} Token
        </span>
        <span v-if="ref.truncated" class="truncated-tag">存在截断</span>
      </div>
      <ul class="preview-messages">
        <li v-for="(message, index) in ref.messages || []" :key="message.id ?? index">
          <span class="role">{{ message.role === "assistant" ? "助手" : "用户" }}</span>
          <span class="content">{{ message.content }}</span>
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.session-ref-preview {
  margin: 6px 0;
  padding: 8px 10px;
  border: 1px solid #dbe4ff;
  border-radius: 10px;
  background: #f7f9ff;
  font-size: 12.5px;
}
.preview-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
}
.preview-status {
  color: #6b7280;
}
.preview-error {
  color: #b42318;
}
.preview-ref + .preview-ref {
  margin-top: 6px;
  padding-top: 6px;
  border-top: 1px dashed #dbe4ff;
}
.preview-ref-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.ref-title {
  font-weight: 600;
  color: #1f2329;
}
.ref-meta {
  color: #6b7280;
}
.truncated-tag {
  padding: 0 6px;
  border-radius: 999px;
  background: #fef3c7;
  color: #92400e;
}
.preview-messages {
  list-style: none;
  margin: 4px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
  max-height: 160px;
  overflow-y: auto;
}
.preview-messages li {
  display: flex;
  gap: 6px;
  line-height: 1.45;
}
.role {
  flex-shrink: 0;
  color: #4b5563;
  font-weight: 600;
}
.content {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  color: #374151;
}
</style>
