<script setup>
// 管理员「反馈回归用例」：从点踩反馈中裁剪上下文、填写参考答案与确定性规则，
// 本地实时验证旧回答失败且参考答案通过后，导出带 expected 的 JSONL。
import { computed, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { useAuthStore } from "../stores/auth";
import { ApiError } from "../api";
import { exportFeedbackJsonl } from "../api/feedback";
import { triggerDownload } from "../download";
import {
  RULE_OPTIONS,
  buildRegressionCase,
  buildRegressionJsonl,
  evaluateRegressionDraft,
  feedbackSummary,
  parseFeedbackExport,
} from "../feedbackRegression";

const router = useRouter();
const auth = useAuthStore();

const loading = ref(true);
const errorMessage = ref("");
const candidates = ref([]);
const selectedId = ref("");
const selected = ref(null);

// 编辑态：被选中的上下文消息索引 + 规则 + 参考答案
const includedIndexes = ref([]);
const rule = ref("equals");
const ruleValue = ref("");
const referenceAnswer = ref("");
const exportStatus = ref("");

const summaries = computed(() =>
  candidates.value.map((item) => ({ ...feedbackSummary(item), raw: item }))
);

const selectedPending = computed(
  () => selected.value && selected.value.metadata?.rating === "down"
);

const contextMessages = computed(() => {
  const messages = selected.value?.input?.messages;
  return Array.isArray(messages) ? messages : [];
});

const selectedMessages = computed(() =>
  contextMessages.value.filter((_, index) => includedIndexes.value.includes(index))
);

const draft = computed(() => {
  if (!selected.value) return null;
  const badAnswer = selected.value.metadata?.bad_answer || "";
  return evaluateRegressionDraft({
    rule: rule.value,
    referenceAnswer: referenceAnswer.value,
    ruleValue: ruleValue.value,
    badAnswer,
  });
});

const previewCase = computed(() => {
  if (!selected.value || !draft.value || !draft.value.canExport) return null;
  return buildRegressionCase(selected.value, {
    messages: selectedMessages.value,
    rule: rule.value,
    referenceAnswer: referenceAnswer.value,
    ruleValue: ruleValue.value,
  });
});

function resetEditor(item) {
  selected.value = item;
  const messages = Array.isArray(item?.input?.messages) ? item.input.messages : [];
  includedIndexes.value = messages.map((_, index) => index);
  rule.value = "equals";
  ruleValue.value = "";
  referenceAnswer.value = "";
  exportStatus.value = "";
}

function selectItem(id) {
  const item = candidates.value.find((entry) => entry.id === id) || null;
  selectedId.value = item ? item.id : "";
  resetEditor(item);
}

function toggleMessage(index) {
  const next = new Set(includedIndexes.value);
  if (next.has(index)) next.delete(index);
  else next.add(index);
  includedIndexes.value = [...next].sort((a, b) => a - b);
}

function toggleAll() {
  if (includedIndexes.value.length === contextMessages.value.length) {
    includedIndexes.value = [];
  } else {
    includedIndexes.value = contextMessages.value.map((_, index) => index);
  }
}

async function refresh() {
  loading.value = true;
  errorMessage.value = "";
  try {
    const raw = await exportFeedbackJsonl({ rating: "down" });
    candidates.value = parseFeedbackExport(raw);
    if (candidates.value.length) {
      if (!selectedId.value || !candidates.value.some((item) => item.id === selectedId.value)) {
        selectItem(candidates.value[0].id);
      }
    } else {
      selectedId.value = "";
      resetEditor(null);
    }
  } catch (error) {
    errorMessage.value = error instanceof ApiError ? error.message : "加载反馈失败";
  } finally {
    loading.value = false;
  }
}

function exportCurrent() {
  if (!previewCase.value) return;
  const text = buildRegressionJsonl([previewCase.value]);
  const blob = new Blob([text], { type: "application/x-ndjson;charset=utf-8" });
  const filename = `${previewCase.value.id || "feedback-case"}.jsonl`;
  triggerDownload(blob, filename);
  exportStatus.value = `已导出 ${filename}`;
}

watch(
  () => referenceAnswer.value,
  () => {
    exportStatus.value = "";
  }
);

watch(
  () => [rule.value, ruleValue.value],
  () => {
    exportStatus.value = "";
  }
);

onMounted(async () => {
  if (auth.user && auth.user.role !== "admin") {
    router.replace("/agents/chat");
    return;
  }
  await refresh();
});
</script>

<template>
  <main class="feedback-regression-page">
    <header class="page-head">
      <h2>反馈回归用例</h2>
      <p class="subtitle">
        从点踩反馈中挑选用例：裁剪上下文、填写参考答案与确定性规则，确认能抓住原错误后再导出 JSONL。
      </p>
    </header>

    <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>
    <div v-if="loading" class="hint">加载点踩反馈中…</div>

    <div v-else-if="!candidates.length" class="empty-state">
      暂无点踩反馈。
    </div>

    <div v-else class="layout">
      <aside class="candidate-list" aria-label="点踩反馈列表">
        <button
          v-for="item in summaries"
          :key="item.id"
          type="button"
          class="candidate-item"
          :class="{ active: item.id === selectedId }"
          @click="selectItem(item.id)"
        >
          <span class="candidate-id">{{ item.id }}</span>
          <span class="candidate-bad">{{ item.badAnswerPreview || "（无回答）" }}</span>
          <span v-if="item.comment" class="candidate-comment">{{ item.comment }}</span>
        </button>
      </aside>

      <section v-if="selected" class="editor">
        <div class="section-head">
          <h3>对话上下文</h3>
          <button type="button" class="btn btn-secondary" @click="toggleAll">
            {{ includedIndexes.length === contextMessages.length ? "取消全选" : "全选" }}
          </button>
        </div>
        <p class="hint">
          仅勾选的消息会进入模型输入；旧回答与参考答案不进入模型输入。
        </p>
        <ul class="context-list">
          <li
            v-for="(message, index) in contextMessages"
            :key="index"
            class="context-item"
          >
            <label>
              <input
                type="checkbox"
                :checked="includedIndexes.includes(index)"
                @change="toggleMessage(index)"
              />
              <span class="role-tag">{{ message.role }}</span>
              <span class="context-content">{{ message.content }}</span>
            </label>
          </li>
        </ul>

        <div class="old-answer">
          <span class="label">旧回答（错误）</span>
          <pre>{{ selected.metadata?.bad_answer || "" }}</pre>
        </div>

        <div class="form-row">
          <label for="reference-answer">参考答案</label>
          <textarea
            id="reference-answer"
            v-model="referenceAnswer"
            rows="2"
            placeholder="填写正确答案，例如 ORD-057"
          ></textarea>
        </div>

        <div class="form-row">
          <label for="rule-select">判定规则</label>
          <select id="rule-select" v-model="rule">
            <option v-for="option in RULE_OPTIONS" :key="option.value" :value="option.value">
              {{ option.label }}
            </option>
          </select>
        </div>

        <div class="form-row">
          <label for="rule-value">
            {{ rule === "regex" ? "正则表达式" : rule === "contains" ? "包含内容" : "期望文本" }}
          </label>
          <input
            id="rule-value"
            v-model="ruleValue"
            type="text"
            :placeholder="rule === 'regex' ? '例如 ^ORD-\\d+$' : '留空则使用参考答案'"
          />
        </div>

        <table v-if="draft" class="preview-table">
          <thead>
            <tr>
              <th>规则</th>
              <th>旧回答：{{ selected.metadata?.bad_answer || "" }}</th>
              <th>参考答案：{{ referenceAnswer.trim() || "（未填写）" }}</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>{{ RULE_OPTIONS.find((option) => option.value === rule)?.label }}</td>
              <td :class="draft.old.passed ? 'pass' : 'fail'">
                {{ draft.old.passed ? "通过" : "失败" }}
                <span class="detail">{{ draft.old.detail }}</span>
              </td>
              <td :class="draft.reference.passed ? 'pass' : 'fail'">
                {{ draft.reference.passed ? "通过" : "失败" }}
                <span class="detail">{{ draft.reference.detail }}</span>
              </td>
            </tr>
          </tbody>
        </table>

        <p
          v-if="draft"
          class="draft-hint"
          :class="{ ok: draft.canExport, warn: !draft.canExport }"
          role="status"
        >
          {{ draft.hint }}
        </p>

        <div class="actions">
          <button
            type="button"
            class="btn btn-primary"
            :disabled="!previewCase"
            @click="exportCurrent"
          >
            导出 JSONL
          </button>
          <span v-if="exportStatus" class="export-status" role="status">{{ exportStatus }}</span>
        </div>

        <div v-if="previewCase" class="preview-json">
          <h4>导出预览</h4>
          <pre>{{ JSON.stringify(previewCase, null, 2) }}</pre>
        </div>
      </section>
    </div>
  </main>
</template>

<style scoped>
.feedback-regression-page {
  max-width: 1100px;
  margin: 0 auto;
  padding: 24px 16px;
}
.page-head h2 {
  margin: 0 0 6px;
}
.subtitle {
  margin: 0 0 18px;
  color: #6b7280;
  font-size: 14px;
}
.layout {
  display: grid;
  grid-template-columns: 260px 1fr;
  gap: 18px;
}
.candidate-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.candidate-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 10px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 8px;
  background: #fff;
  text-align: left;
  cursor: pointer;
}
.candidate-item.active {
  border-color: var(--brand-500, #3b82f6);
  box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.12);
}
.candidate-id {
  font-size: 12px;
  color: #6b7280;
}
.candidate-bad {
  font-size: 13px;
  color: #111827;
}
.candidate-comment {
  font-size: 12px;
  color: #b45309;
}
.editor {
  padding: 16px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 10px;
  background: #fff;
}
.section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.section-head h3 {
  margin: 0;
}
.context-list {
  list-style: none;
  margin: 0 0 14px;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.context-item label {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 8px;
  border: 1px solid #eef0f4;
  border-radius: 6px;
  font-size: 13px;
}
.role-tag {
  flex-shrink: 0;
  padding: 1px 6px;
  border-radius: 4px;
  background: #eef2ff;
  color: #3730a3;
  font-size: 12px;
}
.context-content {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.old-answer {
  margin-bottom: 12px;
}
.label {
  display: block;
  margin-bottom: 4px;
  font-size: 13px;
  color: #6b7280;
}
.old-answer pre,
.preview-json pre {
  margin: 0;
  padding: 10px;
  border-radius: 6px;
  background: #f8f9fb;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: 13px;
}
.form-row {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-bottom: 12px;
}
.form-row label {
  font-size: 13px;
  color: #374151;
}
.form-row textarea,
.form-row select,
.form-row input {
  padding: 8px;
  border: 1px solid #d1d5db;
  border-radius: 6px;
  font: inherit;
}
.preview-table {
  width: 100%;
  border-collapse: collapse;
  margin: 10px 0;
  font-size: 13px;
}
.preview-table th,
.preview-table td {
  padding: 8px;
  border: 1px solid #e5e7eb;
  text-align: left;
  vertical-align: top;
}
.pass {
  color: #047857;
}
.fail {
  color: #b91c1c;
}
.detail {
  display: block;
  margin-top: 3px;
  color: #6b7280;
  font-size: 12px;
}
.draft-hint.warn {
  color: #b45309;
}
.draft-hint.ok {
  color: #047857;
  font-weight: 600;
}
.actions {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 12px 0;
}
.btn-primary {
  padding: 8px 14px;
  border: 0;
  border-radius: 6px;
  background: var(--brand-600, #2563eb);
  color: #fff;
  cursor: pointer;
}
.btn-primary:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.btn-secondary {
  padding: 5px 10px;
  border: 1px solid #d1d5db;
  border-radius: 6px;
  background: #fff;
  cursor: pointer;
}
.export-status {
  color: #047857;
  font-size: 13px;
}
.preview-json h4 {
  margin: 12px 0 6px;
}
.hint {
  color: #6b7280;
  font-size: 13px;
}
.empty-state {
  padding: 24px 0;
  color: #6b7280;
}
.error-bar {
  margin: 12px 0;
  padding: 8px 12px;
  border-radius: 6px;
  background: #fef2f2;
  color: #b91c1c;
}
@media (max-width: 760px) {
  .layout {
    grid-template-columns: 1fr;
  }
}
</style>
