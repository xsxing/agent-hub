<script setup>
// assistant 消息反馈操作区：👍/👎 + 可选备注。
// - 点击即提交；再次点击同一方向撤回（DELETE）；可随时切换方向；
// - 从消息历史的 feedback 初始化，提交成功后 emit("updated", feedback|null)
//   让父层免刷新更新状态；失败只展示轻量错误，不打断对话。
import { ref, watch } from "vue";
import { deleteMessageFeedback, setMessageFeedback } from "../api/feedback";

const props = defineProps({
  agent: { type: String, default: "" },
  sessionId: { type: String, default: "" },
  messageId: { type: [Number, String], default: null },
  // {rating: "up"|"down", comment: string|null} | null
  feedback: { type: Object, default: null },
  disabled: { type: Boolean, default: false },
});

const emit = defineEmits(["updated"]);

function normalizeFeedback(raw) {
  if (!raw || typeof raw !== "object") return null;
  if (raw.rating !== "up" && raw.rating !== "down") return null;
  const comment =
    typeof raw.comment === "string" && raw.comment.trim()
      ? raw.comment.trim()
      : null;
  return { rating: raw.rating, comment };
}

const current = ref(normalizeFeedback(props.feedback));
const commentDraft = ref(current.value?.comment || "");
const commentOpen = ref(
  current.value?.rating === "down" || Boolean(current.value?.comment)
);
const busy = ref(false);
const error = ref("");

watch(
  () => props.feedback,
  (value) => {
    const next = normalizeFeedback(value);
    current.value = next;
    if (!busy.value) {
      commentDraft.value = next?.comment || "";
      commentOpen.value = next?.rating === "down" || Boolean(next?.comment);
    }
  }
);

function errorText(err, fallback) {
  return err && err.message ? err.message : fallback;
}

async function save(rating, comment) {
  if (busy.value || props.disabled) return;
  busy.value = true;
  error.value = "";
  try {
    const result = await setMessageFeedback(
      props.agent,
      props.sessionId,
      props.messageId,
      rating,
      comment
    );
    const next = normalizeFeedback({
      rating: (result && result.rating) || rating,
      comment: result && result.comment !== undefined ? result.comment : comment,
    }) || { rating, comment: null };
    current.value = next;
    commentDraft.value = next.comment || "";
    commentOpen.value = next.rating === "down" || Boolean(next.comment);
    emit("updated", next);
  } catch (err) {
    error.value = errorText(err, "反馈提交失败，请稍后重试");
  } finally {
    busy.value = false;
  }
}

async function remove() {
  if (busy.value || props.disabled) return;
  busy.value = true;
  error.value = "";
  try {
    await deleteMessageFeedback(props.agent, props.sessionId, props.messageId);
    current.value = null;
    commentDraft.value = "";
    commentOpen.value = false;
    emit("updated", null);
  } catch (err) {
    error.value = errorText(err, "撤销反馈失败，请稍后重试");
  } finally {
    busy.value = false;
  }
}

async function choose(rating) {
  if (current.value?.rating === rating) {
    await remove();
    return;
  }
  if (rating === "down") commentOpen.value = true;
  const comment =
    rating === "down" ? commentDraft.value.trim() || null : null;
  await save(rating, comment);
}

async function submitComment() {
  if (!current.value) return;
  await save(current.value.rating, commentDraft.value.trim() || null);
}
</script>

<template>
  <div class="message-feedback" @click.stop>
    <div class="feedback-actions">
      <button
        type="button"
        class="feedback-btn feedback-up"
        :class="{ active: current?.rating === 'up' }"
        :aria-pressed="current?.rating === 'up'"
        aria-label="有用"
        title="有用"
        :disabled="busy || disabled"
        @click="choose('up')"
      >
        👍
      </button>
      <button
        type="button"
        class="feedback-btn feedback-down"
        :class="{ active: current?.rating === 'down' }"
        :aria-pressed="current?.rating === 'down'"
        aria-label="没用"
        title="没用"
        :disabled="busy || disabled"
        @click="choose('down')"
      >
        👎
      </button>
      <span v-if="busy" class="feedback-status">提交中…</span>
      <span v-else-if="error" class="feedback-error" role="alert">{{ error }}</span>
    </div>
    <div v-if="commentOpen || current?.rating === 'down'" class="feedback-comment">
      <textarea
        v-model="commentDraft"
        class="feedback-input"
        rows="2"
        maxlength="1000"
        placeholder="可选：补充反馈（最多 1000 字）"
        aria-label="反馈备注"
        :disabled="busy || disabled"
      />
      <button
        type="button"
        class="feedback-submit"
        :disabled="busy || disabled"
        @click="submitComment"
      >
        提交备注
      </button>
    </div>
  </div>
</template>

<style scoped>
.message-feedback {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px solid var(--border);
}

.feedback-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.feedback-btn {
  display: inline-grid;
  place-items: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface-soft);
  font-size: 14px;
  line-height: 1;
  cursor: pointer;
  opacity: 0.75;
  transition: border-color 0.15s ease, background 0.15s ease, opacity 0.15s ease;
}

.feedback-btn:hover:not(:disabled) {
  border-color: var(--brand-200, #c7d7ff);
  opacity: 1;
}

.feedback-btn.active {
  border-color: var(--brand-600);
  background: #eef4ff;
  opacity: 1;
}

.feedback-btn:focus-visible {
  outline: 2px solid var(--brand-200, #c7d7ff);
  outline-offset: 2px;
}

.feedback-btn:disabled {
  cursor: default;
  opacity: 0.5;
}

.feedback-status,
.feedback-error {
  font-size: 12px;
  line-height: 1.4;
}

.feedback-status {
  color: var(--text-muted);
}

.feedback-error {
  color: #c0392b;
}

.feedback-comment {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 8px;
}

.feedback-input {
  width: 100%;
  box-sizing: border-box;
  padding: 7px 9px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text);
  font: inherit;
  font-size: 13px;
  line-height: 1.5;
  resize: vertical;
}

.feedback-input:focus {
  outline: none;
  border-color: var(--brand-400, #7aa0ff);
}

.feedback-submit {
  align-self: flex-start;
  padding: 5px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  color: var(--brand-600);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}

.feedback-submit:hover:not(:disabled) {
  border-color: var(--brand-200, #c7d7ff);
  background: var(--surface-soft);
}

.feedback-submit:disabled {
  cursor: default;
  opacity: 0.5;
}
</style>
