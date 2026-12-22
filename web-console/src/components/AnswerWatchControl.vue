<script setup>
// assistant 回答旁的「有答案时提醒我」控制与提醒依据卡片。
// - 未关注/已取消：可改写为完整问题并选择一个已绑定知识库；
// - pending：展示等待状态并可随时取消；
// - notified：展示文档/章节/原文依据，支持查看原文与「根据新资料重新回答」。
import { computed, ref, watch } from "vue";
import {
  deleteAnswerWatch,
  putAnswerWatch,
} from "../api/answerWatches";

const props = defineProps({
  agent: { type: String, default: "" },
  sessionId: { type: String, default: "" },
  messageId: { type: [Number, String], default: null },
  // 该消息对应的关注：null 或 {id, kb_id, kb_name, question, status, evidence}
  watchData: { type: Object, default: null },
  // 当前会话已绑定的知识库
  knowledgeBases: { type: Array, default: () => [] },
  // 触发该回答的用户问题（默认填入完整问题输入框）
  question: { type: String, default: "" },
});

const emit = defineEmits(["updated", "reanswer"]);

const local = ref(props.watchData);
const formOpen = ref(false);
const questionDraft = ref("");
const kbId = ref("");
const busy = ref(false);
const error = ref("");
const showSource = ref(false);

watch(
  () => props.watchData,
  (value) => {
    local.value = value && typeof value === "object" ? value : null;
  }
);

const normalizedStatus = computed(() => {
  const status = local.value && local.value.status;
  return status === "pending" || status === "notified" ? status : "none";
});

const evidence = computed(() => {
  const data = local.value && local.value.evidence;
  return data && typeof data === "object" ? data : null;
});

const boundKbs = computed(() =>
  Array.isArray(props.knowledgeBases) ? props.knowledgeBases.filter(Boolean) : []
);

function openForm() {
  error.value = "";
  questionDraft.value = props.question || (local.value && local.value.question) || "";
  kbId.value =
    (local.value && local.value.kb_id) ||
    (boundKbs.value[0] && boundKbs.value[0].id) ||
    "";
  formOpen.value = true;
}

function closeForm() {
  formOpen.value = false;
  error.value = "";
}

async function submitWatch() {
  if (busy.value) return;
  const question = questionDraft.value.trim();
  if (!question) {
    error.value = "请填写完整问题";
    return;
  }
  if (!kbId.value) {
    error.value = "请选择已绑定的知识库";
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    const created = await putAnswerWatch(
      props.agent,
      props.sessionId,
      props.messageId,
      question,
      kbId.value
    );
    local.value = created;
    formOpen.value = false;
    emit("updated", created);
  } catch (err) {
    error.value = err && err.message ? err.message : "创建提醒失败，请稍后重试";
  } finally {
    busy.value = false;
  }
}

async function cancelWatch() {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await deleteAnswerWatch(props.agent, props.sessionId, props.messageId);
    const next = { ...(local.value || {}), status: "cancelled" };
    local.value = next;
    emit("updated", next);
  } catch (err) {
    error.value = err && err.message ? err.message : "取消提醒失败，请稍后重试";
  } finally {
    busy.value = false;
  }
}

function reanswer() {
  const question = (local.value && local.value.question) || props.question;
  if (!question) return;
  emit("reanswer", {
    question,
    evidence: evidence.value,
  });
}
</script>

<template>
  <div class="answer-watch" @click.stop>
    <template v-if="normalizedStatus === 'notified' && evidence">
      <div class="watch-card notified">
        <div class="watch-head">
          <span class="watch-badge">找到了新依据</span>
          <span class="watch-source">
            《{{ evidence.filename || "文档" }}》
            <template v-if="evidence.heading_path"> › {{ evidence.heading_path }}</template>
          </span>
        </div>
        <blockquote class="watch-quote">{{ evidence.quote || evidence.content }}</blockquote>
        <div class="watch-actions">
          <button type="button" class="watch-link view-source" @click="showSource = !showSource">
            {{ showSource ? "收起原文" : "查看原文" }}
          </button>
          <button type="button" class="watch-reanswer" @click="reanswer">
            根据新资料重新回答
          </button>
          <span v-if="local && local.notified_at" class="watch-time">
            {{ local.notified_at.slice(0, 19).replace("T", " ") }}
          </span>
        </div>
        <div v-if="showSource" class="watch-source-content">
          <p class="source-location">
            来源：{{ evidence.filename || "文档" }}
            <template v-if="evidence.heading_path"> › {{ evidence.heading_path }}</template>
          </p>
          <pre>{{ evidence.content || evidence.quote }}</pre>
        </div>
      </div>
    </template>

    <template v-else-if="normalizedStatus === 'pending'">
      <div class="watch-card pending">
        <span class="watch-badge">已关注</span>
        <span class="watch-question">{{ local.question }}</span>
        <span v-if="local.kb_name" class="watch-kb">知识库：{{ local.kb_name }}</span>
        <button type="button" class="watch-cancel" :disabled="busy" @click="cancelWatch">
          取消提醒
        </button>
      </div>
    </template>

    <template v-else>
      <button type="button" class="watch-trigger" :disabled="busy" @click="openForm">
        有答案时提醒我
      </button>
      <div v-if="formOpen" class="watch-form" role="dialog" aria-label="有答案时提醒我">
        <label class="watch-field">
          <span>完整问题</span>
          <textarea
            v-model="questionDraft"
            class="watch-question-input"
            rows="2"
            maxlength="1000"
            placeholder="把追问改写为完整问题"
          ></textarea>
        </label>
        <label v-if="boundKbs.length" class="watch-field">
          <span>知识库</span>
          <select v-model="kbId" class="watch-kb-select">
            <option v-for="kb in boundKbs" :key="kb.id" :value="kb.id">
              {{ kb.name }}
            </option>
          </select>
        </label>
        <p v-else class="watch-hint">当前会话尚未绑定知识库，请先绑定后再开启提醒。</p>
        <div class="watch-form-actions">
          <button
            type="button"
            class="watch-submit"
            :disabled="busy || !boundKbs.length"
            @click="submitWatch"
          >
            {{ busy ? "提交中…" : "开启提醒" }}
          </button>
          <button type="button" class="watch-form-cancel" @click="closeForm">取消</button>
        </div>
      </div>
    </template>

    <div v-if="error" class="watch-error" role="alert">{{ error }}</div>
  </div>
</template>

<style scoped>
.answer-watch {
  margin-top: 6px;
  font-size: 12.5px;
}
.watch-trigger,
.watch-link,
.watch-form-cancel,
.watch-cancel {
  padding: 2px 8px;
  border: 1px solid #e5e7eb;
  border-radius: 999px;
  background: #fff;
  color: #4b5563;
  font-size: 11.5px;
  cursor: pointer;
}
.watch-trigger:hover {
  background: #f3f4f6;
}
.watch-card {
  padding: 8px 10px;
  border: 1px solid #dbe4ff;
  border-radius: 8px;
  background: #f7f9ff;
}
.watch-card.notified {
  border-color: #bbf7d0;
  background: #f0fdf4;
}
.watch-card.pending {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.watch-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: 4px;
}
.watch-badge {
  padding: 0 6px;
  border-radius: 999px;
  background: #dcfce7;
  color: #166534;
  font-weight: 600;
}
.watch-card.pending .watch-badge {
  background: #e0e7ff;
  color: #3730a3;
}
.watch-source {
  color: #374151;
  font-weight: 600;
}
.watch-quote {
  margin: 4px 0 6px;
  padding-left: 8px;
  border-left: 3px solid #86efac;
  color: #1f2937;
  white-space: pre-wrap;
}
.watch-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.watch-reanswer {
  padding: 2px 10px;
  border: 0;
  border-radius: 999px;
  background: #16a34a;
  color: #fff;
  font-size: 11.5px;
  cursor: pointer;
}
.watch-time,
.watch-kb {
  color: #6b7280;
  font-size: 11.5px;
}
.watch-source-content {
  margin-top: 6px;
  padding-top: 6px;
  border-top: 1px dashed #bbf7d0;
}
.source-location {
  margin: 0 0 4px;
  color: #4b5563;
}
.watch-source-content pre {
  margin: 0;
  padding: 6px;
  border-radius: 6px;
  background: #fff;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.watch-form {
  margin-top: 6px;
  padding: 8px 10px;
  border: 1px solid #dbe4ff;
  border-radius: 8px;
  background: #f7f9ff;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.watch-field {
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.watch-field textarea,
.watch-field select {
  padding: 5px 6px;
  border: 1px solid #d1d5db;
  border-radius: 6px;
  font: inherit;
}
.watch-form-actions {
  display: flex;
  gap: 6px;
}
.watch-submit {
  padding: 3px 10px;
  border: 0;
  border-radius: 999px;
  background: #2563eb;
  color: #fff;
  font-size: 12px;
  cursor: pointer;
}
.watch-submit:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.watch-hint,
.watch-error {
  color: #b45309;
}
.watch-error {
  color: #b42318;
  margin-top: 4px;
}
</style>
