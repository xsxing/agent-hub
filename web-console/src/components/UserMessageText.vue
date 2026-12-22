<script setup>
// 用户消息正文：把 `@path` / `@"path with spaces"` 渲染为文件引用 chip，
// 并把消息中任意位置、命中已加载技能的 `/skill-name` 渲染为技能调用 chip。
// - 文本仍用插值（不是 v-html），保留 pre-wrap 换行；
// - chip 展示可读的 `@path`（引号语法只用于输入/存储，不在界面上暴露）。
import { computed } from "vue";
import {
  attachmentDisplayName,
  isPastedRef,
  scanSessionMentions,
  splitMentionSegments,
} from "../fileMention";
import { scanSkillTokens } from "../skillCommand";

const props = defineProps({
  text: { type: String, default: "" },
  // 只把已加载技能列表里的 `/name` 识别为技能调用，未知斜杠命令按普通文本展示。
  skillNames: { type: Array, default: () => [] },
  // 用户消息的会话引用快照（兼容旧 [{session_id,title}] 与扩展快照），用于渲染「会话：标题」chip。
  sessionRefs: { type: Array, default: () => [] },
});

const emit = defineEmits(["open-file"]);

/** `@pasted/<session_id>/...` 渲染为附件卡片；其余 `@path` 仍是普通文件 chip。 */
function decorateFileSegment(segment) {
  if (!segment || segment.type !== "file" || !isPastedRef(segment.path)) {
    return segment;
  }
  return {
    ...segment,
    pasted: true,
    displayName: attachmentDisplayName(segment.path),
  };
}

const sessionTitles = computed(() => {
  const map = new Map();
  const refs = Array.isArray(props.sessionRefs) ? props.sessionRefs : [];
  for (const ref of refs) {
    if (!ref || typeof ref !== "object") continue;
    const id = ref.session_id || ref.sessionId;
    const title = typeof ref.title === "string" ? ref.title : "";
    if (typeof id === "string" && id && title) map.set(id, title);
  }
  return map;
});

/** 先拆会话引用，再把剩余文本拆成 @file 片段；没有标题快照的标记按文本保留。 */
function splitSessionSegments(text) {
  const tokens = scanSessionMentions(text);
  if (tokens.length === 0) return splitMentionSegments(text);
  const result = [];
  let cursor = 0;
  for (const token of tokens) {
    if (!sessionTitles.value.has(token.id)) continue;
    if (token.start > cursor) {
      result.push(...splitMentionSegments(text.slice(cursor, token.start)));
    }
    result.push({
      type: "session",
      id: token.id,
      title: sessionTitles.value.get(token.id),
    });
    cursor = token.end;
  }
  if (cursor < text.length) {
    result.push(...splitMentionSegments(text.slice(cursor)));
  }
  return result;
}

const segments = computed(() => {
  const text = typeof props.text === "string" ? props.text : "";
  const skillNames = Array.isArray(props.skillNames) ? props.skillNames : [];
  const tokens = scanSkillTokens(
    text,
    skillNames.map((name) => ({ name }))
  );
  const result = [];
  let cursor = 0;
  for (const token of tokens) {
    if (token.start > cursor) {
      result.push(...splitSessionSegments(text.slice(cursor, token.start)));
    }
    result.push({ type: "skill", name: token.name });
    cursor = token.end;
  }
  if (cursor < text.length) {
    result.push(...splitSessionSegments(text.slice(cursor)));
  }
  return result.map(decorateFileSegment);
});
</script>

<template>
  <p class="user-message-text">
    <template v-for="(segment, index) in segments" :key="index">
      <span v-if="segment.type === 'text'">{{ segment.text }}</span>
      <span
        v-else-if="segment.type === 'skill'"
        class="skill-chip"
        :title="`技能 /${segment.name}`"
      >✦ /{{ segment.name }}</span>
      <span
        v-else-if="segment.type === 'session'"
        class="session-chip"
        :title="`会话：${segment.title}`"
      >会话：{{ segment.title }}</span>
      <button
        v-else-if="segment.type === 'file' && segment.pasted"
        type="button"
        class="attachment-card"
        :title="segment.displayName"
        @click="emit('open-file', { path: segment.path, title: segment.displayName })"
      >
        <span class="attachment-icon" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="18" height="18">
            <path d="M6 3h8l4 4v14H6z" />
            <path d="M14 3v4h4" />
            <path d="M9 12h6M9 15h6M9 18h4" />
          </svg>
        </span>
        <span class="attachment-meta">
          <span class="attachment-name">{{ segment.displayName }}</span>
          <span class="attachment-type">文档</span>
        </span>
      </button>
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

/* 会话引用 chip：与文件 chip 区分，使用虚线边框。 */
.session-chip {
  display: inline-block;
  margin: 0 1px;
  padding: 0 8px;
  border: 1px dashed rgba(255, 255, 255, 0.7);
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.16);
  color: #fff;
  font-weight: 600;
  line-height: 1.6;
  white-space: nowrap;
}

/* 粘贴附件卡片：文档图标 + 显示名 + 类型，点击打开预览抽屉。 */
.attachment-card {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  max-width: 100%;
  margin: 3px 2px;
  padding: 6px 10px;
  border: 1px solid rgba(255, 255, 255, 0.6);
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.94);
  color: #1f2329;
  font: inherit;
  text-align: left;
  cursor: pointer;
  vertical-align: middle;
}

.attachment-card:hover {
  background: #fff;
}

.attachment-icon {
  display: grid;
  place-items: center;
  flex-shrink: 0;
  width: 30px;
  height: 30px;
  border-radius: 8px;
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
  line-height: 1.35;
}

.attachment-name {
  max-width: 240px;
  overflow: hidden;
  color: #1f2329;
  font-size: 13px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.attachment-type {
  color: #8a919f;
  font-size: 11px;
}
</style>
