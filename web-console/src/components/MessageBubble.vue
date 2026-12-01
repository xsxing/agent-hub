<script setup>
// 聊天气泡：user 右侧渐变蓝底、assistant 左侧白色卡片。
// assistant 内容是 LLM 输出的 Markdown（不可信）——经 renderMarkdown（marked + DOMPurify）
// 消毒后 v-html；user 内容按纯文本 pre-wrap 展示，绝不走 v-html。
import { computed } from "vue";
import { renderMarkdown } from "../markdown";

const props = defineProps({
  role: { type: String, required: true }, // "user" | "assistant"
  content: { type: String, required: true },
});

const isUser = computed(() => props.role === "user");
const html = computed(() => (isUser.value ? "" : renderMarkdown(props.content)));
</script>

<template>
  <div class="bubble-row" :class="isUser ? 'row-user' : 'row-assistant'">
    <div v-if="!isUser" class="avatar avatar-ai" aria-hidden="true">✦</div>
    <div class="bubble" :class="isUser ? 'bubble-user' : 'bubble-assistant'">
      <!-- user：纯文本（插值，无注入风险） -->
      <p v-if="isUser" class="plain">{{ content }}</p>
      <!-- assistant：Markdown 经 marked + DOMPurify 消毒 -->
      <div v-else class="md" v-html="html"></div>
    </div>
    <div v-if="isUser" class="avatar avatar-me" aria-hidden="true">我</div>
  </div>
</template>

<style scoped>
.bubble-row {
  display: flex;
  align-items: flex-end;
  gap: 10px;
  margin-bottom: 16px;
}

.row-user {
  justify-content: flex-end;
}

.row-assistant {
  justify-content: flex-start;
}

.avatar {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  flex-shrink: 0;
  border-radius: 10px;
  font-size: 12px;
  font-weight: 700;
  user-select: none;
}

.avatar-ai {
  border: 1px solid var(--brand-100);
  background: linear-gradient(135deg, #eef4ff, #dbe8ff);
  color: var(--brand-600);
}

.avatar-me {
  background: linear-gradient(135deg, #4f86ff, var(--brand-600));
  color: #fff;
}

.bubble {
  max-width: 76%;
  padding: 11px 15px;
  border-radius: 16px;
  overflow-wrap: break-word;
  word-break: break-word;
  font-size: 14.5px;
  line-height: 1.65;
}

.bubble-user {
  border-bottom-right-radius: 6px;
  background: linear-gradient(135deg, #4f86ff 0%, var(--brand-500) 100%);
  color: #fff;
  box-shadow: 0 6px 16px rgba(51, 112, 255, 0.18);
}

.bubble-assistant {
  border: 1px solid var(--border);
  border-bottom-left-radius: 6px;
  background: var(--surface);
  color: var(--text);
  box-shadow: var(--shadow-xs);
}

.plain {
  margin: 0;
  white-space: pre-wrap;
}

/* Markdown 内容的间距收敛（scoped 下用 :deep 穿透） */
.md :deep(:first-child) {
  margin-top: 0;
}

.md :deep(:last-child) {
  margin-bottom: 0;
}

.md :deep(p) {
  margin: 6px 0;
}

.md :deep(pre) {
  margin: 8px 0;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface-soft);
  overflow-x: auto;
  font-size: 13px;
}

.md :deep(code) {
  font-family: var(--font-mono);
  font-size: 0.92em;
}

.md :deep(:not(pre) > code) {
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--surface-soft);
}

.md :deep(table) {
  border-collapse: collapse;
  margin: 8px 0;
}

.md :deep(th),
.md :deep(td) {
  border: 1px solid var(--border);
  padding: 4px 8px;
}

@media (max-width: 640px) {
  .bubble {
    max-width: 82%;
  }
}
</style>
