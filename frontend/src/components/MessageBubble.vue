<script setup>
// 聊天气泡：user 右侧蓝底、assistant 左侧白底。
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
    <div class="bubble" :class="isUser ? 'bubble-user' : 'bubble-assistant'">
      <!-- user：纯文本（插值，无注入风险） -->
      <p v-if="isUser" class="plain">{{ content }}</p>
      <!-- assistant：Markdown 经 marked + DOMPurify 消毒 -->
      <div v-else class="md" v-html="html"></div>
    </div>
  </div>
</template>

<style scoped>
.bubble-row {
  display: flex;
  margin-bottom: 12px;
}

.row-user {
  justify-content: flex-end;
}

.row-assistant {
  justify-content: flex-start;
}

.bubble {
  max-width: 78%;
  padding: 9px 13px;
  border-radius: 12px;
  overflow-wrap: break-word;
  word-break: break-word;
}

.bubble-user {
  background: #3370ff;
  color: #fff;
  border-bottom-right-radius: 4px;
}

.bubble-assistant {
  background: #fff;
  color: #1f2329;
  border: 1px solid #e5e7eb;
  border-bottom-left-radius: 4px;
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
  background: #f5f6f8;
  border-radius: 6px;
  overflow-x: auto;
  font-size: 13px;
}

.md :deep(code) {
  font-family: "SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace;
  font-size: 0.92em;
}

.md :deep(:not(pre) > code) {
  background: #f0f1f3;
  padding: 1px 5px;
  border-radius: 4px;
}

.md :deep(table) {
  border-collapse: collapse;
  margin: 8px 0;
}

.md :deep(th),
.md :deep(td) {
  border: 1px solid #e5e7eb;
  padding: 4px 8px;
}
</style>
