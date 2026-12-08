<script setup>
// 用户消息正文：把 `@path` / `@"path with spaces"` 渲染为文件引用 chip，
// 并把消息开头的 `/skill-name` 渲染为技能调用 chip（与 Claude Code 的斜杠调用一致）。
// - 文本仍用插值（不是 v-html），保留 pre-wrap 换行；
// - chip 展示可读的 `@path`（引号语法只用于输入/存储，不在界面上暴露）。
import { computed } from "vue";
import { splitMentionSegments } from "../fileMention";

const props = defineProps({
  text: { type: String, default: "" },
  // 只把已加载技能列表里的 `/name` 识别为技能调用，未知斜杠命令按普通文本展示。
  skillNames: { type: Array, default: () => [] },
});

const leadingSkill = computed(() => {
  const match = /^\s*\/([^\s]+)/.exec(props.text);
  if (!match) return null;
  const name = match[1];
  if (!props.skillNames.includes(name)) return null;
  return { name, length: match[0].length };
});

const bodyText = computed(() => {
  if (!leadingSkill.value) return props.text;
  return props.text.slice(leadingSkill.value.length).replace(/^\s+/, "");
});

const segments = computed(() => splitMentionSegments(bodyText.value));
</script>

<template>
  <p class="user-message-text">
    <span
      v-if="leadingSkill"
      class="skill-chip"
      :title="`技能 /${leadingSkill.name}`"
    >✦ /{{ leadingSkill.name }}</span>
    <template v-for="(segment, index) in segments" :key="index">
      <span v-if="segment.type === 'text'">{{ segment.text }}</span>
      <span v-else class="file-chip" :title="segment.path">@{{ segment.path }}</span>
    </template>
  </p>
</template>

<style scoped>
.user-message-text {
  margin: 0;
  white-space: pre-wrap;
  overflow-wrap: break-word;
  word-break: break-word;
}

.file-chip {
  display: inline-block;
  margin: 0 1px;
  padding: 0 6px;
  border: 1px solid rgba(255, 255, 255, 0.45);
  border-radius: 6px;
  background: rgba(255, 255, 255, 0.18);
  color: #fff;
  font-weight: 600;
  line-height: 1.5;
  white-space: pre-wrap;
}

/* 消息开头的 `/skill-name`：与正文区分，像一次明确的技能调用。 */
.skill-chip {
  display: inline-block;
  margin-right: 6px;
  padding: 0 8px;
  border: 1px solid rgba(255, 255, 255, 0.65);
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.26);
  color: #fff;
  font-weight: 700;
  line-height: 1.6;
  white-space: nowrap;
}
</style>
