<script setup>
// 聊天气泡：user 右侧渐变蓝底、assistant 左侧白色卡片。
// assistant 内容是 LLM 输出的 Markdown（不可信）——交给 MarkdownView（签名可信图片 +
// marked + DOMPurify → v-html）；user 内容按纯文本 pre-wrap 展示，绝不走 v-html。
import { computed } from "vue";
import MarkdownView from "./MarkdownView.vue";
import ThinkingBlock from "./ThinkingBlock.vue";
import UserMessageText from "./UserMessageText.vue";
import UserImageAttachments from "./UserImageAttachments.vue";
import LoadedSkills from "./LoadedSkills.vue";
import MessageFeedback from "./MessageFeedback.vue";
import CitationSources from "./CitationSources.vue";
import AnswerWatchControl from "./AnswerWatchControl.vue";

const props = defineProps({
  role: { type: String, required: true }, // "user" | "assistant"
  content: { type: String, required: true },
  reasoning: { type: String, default: "" },
  streaming: { type: Boolean, default: false },
  workspaceId: { type: String, default: "" },
  // 用户消息中命中这些 `/name` 时渲染为技能调用 chip。
  skillNames: { type: Array, default: () => [] },
  // 用户消息的会话引用快照；支持旧形状 [{session_id,title}] 与含实际引用消息的扩展快照。
  sessionRefs: { type: Array, default: () => [] },
  // 用户消息的图片附件元数据 [{asset_id, mime, size, detail, previewUrl?}]。
  imageAttachments: { type: Array, default: () => [] },
  // 该轮回答前显示的技能（由 useConversation 从用户消息快照/显式调用推导）。
  turnSkills: { type: Array, default: () => [] },
  // assistant 消息反馈：仅持久化消息（有 id）且非流式时渲染操作区。
  agent: { type: String, default: "" },
  sessionId: { type: String, default: "" },
  messageId: { type: [Number, String], default: null },
  feedback: { type: Object, default: null },
  // 知识库引用来源元数据；与 citationKey 一起生成唯一锚点 id。
  citations: { type: Array, default: () => [] },
  citationKey: { type: String, default: "" },
  // 该回答的「有答案时提醒我」关注与当前会话绑定知识库
  answerWatch: { type: Object, default: null },
  answerWatchKbs: { type: Array, default: () => [] },
  question: { type: String, default: "" },
});

const emit = defineEmits([
  "open-file",
  "feedback-updated",
  "quote-message",
  "answer-watch-updated",
  "answer-watch-reanswer",
]);

const isUser = computed(() => props.role === "user");
const hasContent = computed(
  () => typeof props.content === "string" && props.content.trim() !== ""
);
const resolvedCitationKey = computed(
  () =>
    props.citationKey ||
    (props.messageId != null ? `msg-${props.messageId}` : "assistant")
);

const sessionRefSnapshots = computed(() =>
  (Array.isArray(props.sessionRefs) ? props.sessionRefs : []).filter(
    (ref) =>
      ref &&
      typeof ref === "object" &&
      Array.isArray(ref.messages) &&
      ref.messages.length > 0
  )
);
</script>

<template>
  <div class="bubble-row" :class="isUser ? 'row-user' : 'row-assistant'">
    <div v-if="!isUser" class="avatar avatar-ai" aria-hidden="true">✦</div>
    <div class="bubble" :class="isUser ? 'bubble-user' : 'bubble-assistant'">
      <!-- user：图片附件 + 纯文本（插值，无注入风险）+ @文件引用 chip -->
      <UserImageAttachments
        v-if="isUser && imageAttachments.length"
        :attachments="imageAttachments"
      />
      <UserMessageText
        v-if="isUser"
        :text="content"
        :skill-names="skillNames"
        :session-refs="sessionRefs"
        @open-file="emit('open-file', $event)"
      />
      <details v-if="isUser && sessionRefSnapshots.length" class="session-ref-snapshot">
        <summary>查看引用内容（{{ sessionRefSnapshots.length }} 个会话）</summary>
        <div
          v-for="ref in sessionRefSnapshots"
          :key="ref.session_id || ref.sessionId"
          class="snapshot-ref"
        >
          <div class="snapshot-title">
            会话：{{ ref.title || "会话" }}
            <span v-if="ref.truncated" class="snapshot-truncated">存在截断</span>
          </div>
          <div
            v-for="(message, index) in ref.messages"
            :key="message.id ?? index"
            class="snapshot-message"
          >
            <span class="snapshot-role">{{ message.role === "assistant" ? "助手" : "用户" }}</span>
            <span class="snapshot-content">{{ message.content }}</span>
          </div>
        </div>
      </details>
      <!-- assistant：该轮技能标识在思考过程与正文上方 -->
      <LoadedSkills v-if="!isUser" :skills="turnSkills" compact />
      <!-- assistant：可折叠思考过程（有 reasoning 时才渲染）在正文上方 -->
      <ThinkingBlock
        v-if="!isUser"
        :reasoning="reasoning"
        :streaming="streaming"
        :has-content="hasContent"
        :workspace-id="workspaceId"
      />
      <!-- assistant：Markdown（可信图片签名 + marked + DOMPurify 消毒） -->
      <MarkdownView
        v-if="!isUser"
        :text="content"
        :workspace-id="workspaceId"
        :citations="citations"
        :citation-key="resolvedCitationKey"
      />
      <CitationSources
        v-if="!isUser"
        :citations="citations"
        :citation-key="resolvedCitationKey"
      />
      <MessageFeedback
        v-if="!isUser && messageId != null && !streaming && agent && sessionId"
        :agent="agent"
        :session-id="sessionId"
        :message-id="messageId"
        :feedback="feedback"
        @updated="emit('feedback-updated', $event)"
      />
      <AnswerWatchControl
        v-if="!isUser && messageId != null && !streaming && agent && sessionId"
        :agent="agent"
        :session-id="sessionId"
        :message-id="messageId"
        :watch-data="answerWatch"
        :knowledge-bases="answerWatchKbs"
        :question="question"
        @updated="emit('answer-watch-updated', $event)"
        @reanswer="emit('answer-watch-reanswer', $event)"
      />
      <div
        v-if="messageId != null && !streaming && agent && sessionId"
        class="quote-actions"
      >
        <button
          type="button"
          class="quote-btn quote-new"
          @click.stop="emit('quote-message', { action: 'new', messageId, sessionId, agent })"
        >
          引用到新会话
        </button>
        <button
          type="button"
          class="quote-btn quote-existing"
          @click.stop="emit('quote-message', { action: 'existing', messageId, sessionId, agent })"
        >
          引用到已有会话
        </button>
      </div>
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

/* Markdown 内容样式由 MarkdownView 自己持有（其渲染 .md 容器） */


.quote-actions {
  display: flex;
  gap: 6px;
  margin-top: 6px;
}
.quote-btn {
  padding: 2px 8px;
  border: 1px solid #e5e7eb;
  border-radius: 999px;
  background: #fff;
  color: #4b5563;
  font-size: 11.5px;
  cursor: pointer;
}
.quote-btn:hover {
  background: #f3f4f6;
}


.session-ref-snapshot {
  margin-top: 6px;
  padding: 6px 8px;
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.16);
  color: #fff;
  font-size: 12px;
}
.session-ref-snapshot summary {
  cursor: pointer;
  font-weight: 600;
}
.snapshot-ref + .snapshot-ref {
  margin-top: 6px;
  padding-top: 6px;
  border-top: 1px dashed rgba(255, 255, 255, 0.4);
}
.snapshot-title {
  margin-bottom: 3px;
}
.snapshot-truncated {
  margin-left: 6px;
  padding: 0 5px;
  border-radius: 999px;
  background: rgba(254, 243, 199, 0.9);
  color: #92400e;
}
.snapshot-message {
  display: flex;
  gap: 6px;
  line-height: 1.45;
  margin-top: 2px;
}
.snapshot-role {
  flex-shrink: 0;
  font-weight: 600;
}
.snapshot-content {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

@media (max-width: 640px) {
  .bubble {
    max-width: 82%;
  }
}
</style>
