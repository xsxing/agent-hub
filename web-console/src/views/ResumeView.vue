<script setup>
// 简历工作台：三栏 grid（左 260px 简历列表 / 中 flexible 对话 / 右 40% 预览）。
// - 左栏：GET /api/resume/list；点击 → GET /api/resume/<id> → 新建会话并以
//   "这是我的简历《title》，以下是内容，请基于它继续优化：\n\n<content>" 作为首条消息发送
//   （走同一条发送代码路径）；每项带删除按钮（confirm → DELETE → 刷新列表）。
// - 中栏：与 ChatView 相同的对话逻辑（session key：agent_runtime_resume_session）。
// - 右栏：ResumePreview；Markdown 从最新 assistant 消息提取（extractResumeMarkdown），
//   注入的简历内容是 user 消息，所以在收到带简历的 assistant 消息之前，
//   预览用已打开简历的 content 做种子。
// 低于 960px 时纵向堆叠：列表（横向条）→ 对话 → 预览。
import { computed, nextTick, onMounted, ref, watch } from "vue";
import MessageBubble from "../components/MessageBubble.vue";
import ResumePreview from "../components/ResumePreview.vue";
import SessionModelControls from "../components/SessionModelControls.vue";
import { useConversation } from "../composables/useConversation";
import { shouldSendOnEnter } from "../composables/enterToSend";
import {
  sendResumeChatMessage,
  getResumeChatMessages,
  listResumes,
  getResume,
  deleteResume,
} from "../api/agent";
import { extractResumeMarkdown } from "../resume_markdown";

const STORAGE_KEY = "agent_runtime_resume_session";

// —— 中栏对话 ——
const draft = ref("");
const listEl = ref(null);
const {
  messages,
  sessionId,
  loading,
  sending,
  errorMessage,
  suggestedActions,
  restore,
  sendUserMessage,
  startNew,
} = useConversation({
    storageKey: STORAGE_KEY,
    send: sendResumeChatMessage,
    fetchMessages: getResumeChatMessages,
  });

// —— 左栏简历列表 ——
const resumes = ref([]);
const resumeListError = ref("");
const listLoading = ref(false);
const openingId = ref(""); // 正在打开的简历 id
const deletingId = ref(""); // 正在删除的简历 id

// 打开简历序列（getResume → startNew → 注入首条消息）期间整体置忙：
// 输入框与发送禁用，避免交错场景（取详情期间手动发送 / 打开期间再点击）静默丢消息
const busy = computed(() => sending.value || !!openingId.value);

// 当前打开的简历（用于预览种子与"删除后重置工作台"判断）
const openResume = ref(null); // {id, title, content}
const openError = ref("");

// —— 右栏预览 ——
const previewMarkdown = computed(() => {
  const extracted = extractResumeMarkdown(messages.value);
  if (extracted) return extracted;
  // 注入的简历内容是 user 角色：在 assistant 产出新简历之前，预览显示已打开的简历
  return openResume.value ? openResume.value.content : "";
});

watch(
  () => messages.value.length,
  async () => {
    await nextTick();
    if (listEl.value) listEl.value.scrollTop = listEl.value.scrollHeight;
  }
);

async function refreshResumes() {
  listLoading.value = true;
  resumeListError.value = "";
  try {
    const data = await listResumes();
    resumes.value = Array.isArray(data && data.data) ? data.data : [];
  } catch (error) {
    resumeListError.value = error && error.message ? error.message : "简历列表加载失败";
  } finally {
    listLoading.value = false;
  }
}

async function onKeydown(event) {
  if (shouldSendOnEnter(event)) {
    event.preventDefault();
    submit();
  }
}

function submit() {
  const text = draft.value;
  if (!text.trim() || sending.value) return;
  draft.value = "";
  sendResumeMessage(text);
}

/** 点击建议动作按钮：message 走同一条发送路径，按钮随发送消失 */
function onSuggested(action) {
  if (busy.value || !action || !action.message) return;
  sendResumeMessage(action.message);
}

/**
 * 发送包装：复用共享发送逻辑，成功结束后刷新左栏列表——
 * "对话让它保存 → 左栏出现"不刷新页面即可成立。
 */
async function sendResumeMessage(text) {
  await sendUserMessage(text);
  refreshResumes();
}

/**
 * 打开一份简历：取全文 → 新建会话 → 首条消息走同一条发送路径。
 * 预览立即用简历全文做种子（openResume）。
 * busy（= sending || openingId）保证整个序列互斥：
 * - 点击时若有发送进行中，按钮已禁用 + 入口守卫，不会与手动发送交错；
 * - 取详情期间输入框与发送禁用，startNew() 清空不会打断任何请求；
 * - 注入的首条消息一定被发出，不会静默丢弃。
 */
async function openResumeItem(item) {
  if (openingId.value || sending.value) return;
  openError.value = "";
  errorMessage.value = "";
  openingId.value = item.id;
  try {
    const data = await getResume(item.id);
    if (!data || data.success === false) {
      openError.value = (data && data.error) || "简历内容加载失败";
      return;
    }
    const detail = data.data;
    if (!detail || typeof detail.content !== "string") {
      openError.value = "简历内容为空";
      return;
    }
    openResume.value = { id: detail.id, title: detail.title, content: detail.content };
    // 新会话：清掉旧对话（含存储 key）。
    // busy 已保证进入这里时没有进行中的手动发送（sending=false）；
    // 取详情期间输入与发送都被禁用，clear() 不会与任何发送交错。
    startNew();
    // 首条消息与用户手动输入走完全相同的路径（乐观气泡 → 发送 → 回复）
    const first = `这是我的简历《${detail.title}》，以下是内容，请基于它继续优化：\n\n${detail.content}`;
    await sendUserMessage(first);
  } catch (error) {
    openError.value = error && error.message ? error.message : "简历打开失败";
  } finally {
    openingId.value = "";
  }
}

function confirmDelete(item) {
  if (deleteDisabled(item)) return;
  // confirm 是 brief 明确要求的交互
  if (!window.confirm(`确定删除简历《${item.title}》吗？`)) return;
  doDelete(item);
}

async function doDelete(item) {
  deletingId.value = item.id;
  try {
    const data = await deleteResume(item.id);
    if (data && data.success === false) {
      resumeListError.value = data.error || "删除失败";
      return;
    }
    // 刷新列表；删的是当前打开的简历则重置工作台
    await refreshResumes();
    if (openResume.value && openResume.value.id === item.id) {
      openResume.value = null;
      startNew();
    }
  } catch (error) {
    resumeListError.value = error && error.message ? error.message : "删除失败";
  } finally {
    deletingId.value = "";
  }
}

/** 删除按钮禁用条件：整体置忙（发送/打开进行中），或删除进行中 */
function deleteDisabled(item) {
  return busy.value || !!deletingId.value;
}

function fmtDate(value) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

onMounted(() => {
  restore();
  refreshResumes();
});
</script>

<template>
  <main class="resume-page">
    <!-- 左栏：简历列表 -->
    <aside class="col-list">
      <header class="col-head">
        <h2>我的简历</h2>
        <button
          type="button"
          class="btn btn-secondary btn-new"
          :disabled="busy"
          @click="startNew"
        >
          新建会话
        </button>
      </header>

      <div v-if="listLoading" class="hint">加载中…</div>
      <div v-else-if="resumeListError" class="hint error-text">{{ resumeListError }}</div>
      <div v-else-if="resumes.length === 0" class="hint">还没有简历。在右侧对话中让 AI 保存简历后，这里会出现列表。</div>

      <ul v-else class="resume-items">
        <li
          v-for="item in resumes"
          :key="item.id"
          class="resume-item"
          :class="{ active: openResume && openResume.id === item.id }"
        >
          <button
            type="button"
            class="resume-open"
            :disabled="busy"
            @click="openResumeItem(item)"
          >
            <span class="resume-title">{{ item.title }}</span>
            <span class="resume-date">{{ fmtDate(item.updated_at || item.created_at) }}</span>
          </button>
          <button
            type="button"
            class="resume-delete"
            :disabled="deleteDisabled(item)"
            :title="deletingId === item.id ? '删除中…' : '删除'"
            @click="confirmDelete(item)"
          >
            {{ deletingId === item.id ? "…" : "删" }}
          </button>
        </li>
      </ul>
    </aside>

    <!-- 中栏：对话 -->
    <section class="col-chat">
      <header class="col-head chat-title">
        <h2>
          对话
          <span v-if="openResume" class="open-tag">《{{ openResume.title }}》</span>
        </h2>
        <SessionModelControls kind="resume" :session-id="sessionId" :disabled="busy" />
      </header>

      <div ref="listEl" class="chat-list">
        <div v-if="loading" class="hint">正在加载历史会话…</div>
        <div v-else-if="messages.length === 0" class="hint">
          从左侧选择一份简历继续优化，或直接粘贴简历素材让 AI 生成 Markdown。
        </div>
        <MessageBubble
          v-for="(m, i) in messages"
          :key="i"
          :role="m.role"
          :content="m.content"
        />
        <div v-if="sending" class="hint thinking">对方正在输入…</div>
      </div>

      <div v-if="openError" class="error-bar" role="alert">{{ openError }}</div>
      <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>
      <div v-if="suggestedActions.length" class="suggested-actions" role="group" aria-label="建议操作">
        <button
          v-for="action in suggestedActions"
          :key="action.action"
          type="button"
          class="btn btn-secondary suggested"
          :disabled="busy"
          @click="onSuggested(action)"
        >
          {{ action.label }}
        </button>
      </div>

      <footer class="composer">
        <textarea
          v-model="draft"
          rows="2"
          placeholder="输入消息，Enter 发送，Shift+Enter 换行"
          :disabled="busy"
          @keydown="onKeydown"
        ></textarea>
        <button
          type="button"
          class="btn btn-primary btn-send"
          :disabled="busy || !draft.trim()"
          @click="submit"
        >
          {{ sending ? "发送中…" : "发送" }}
        </button>
      </footer>
    </section>

    <!-- 右栏：Markdown 预览 -->
    <section class="col-preview">
      <ResumePreview :markdown="previewMarkdown" />
    </section>
  </main>
</template>

<style scoped>
.resume-page {
  height: calc(100vh - 49px); /* 顶栏 48px + 1px 边框 */
  display: grid;
  grid-template-columns: 260px minmax(0, 1fr) 40%;
  min-width: 0;
}

.col-list {
  border-right: 1px solid #e5e7eb;
  background: #fff;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.col-chat {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  padding: 0 16px;
}

.col-preview {
  border-left: 1px solid #e5e7eb;
  background: #fff;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}

.col-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 14px;
  border-bottom: 1px solid #e5e7eb;
  background: #fafbfc;
}

.col-head h2 {
  font-size: 14px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.btn-new {
  padding: 5px 12px;
  font-size: 13px;
  flex-shrink: 0;
}

.open-tag {
  font-weight: 400;
  color: #6b7280;
  font-size: 13px;
}

.hint {
  text-align: center;
  color: #8a919f;
  font-size: 13px;
  padding: 10px 0;
}

.error-text {
  color: #b42318;
}

/* 简历列表 */
.resume-items {
  list-style: none;
  margin: 0;
  padding: 8px;
  overflow-y: auto;
  flex: 1;
}

.resume-item {
  display: flex;
  align-items: stretch;
  gap: 6px;
  margin-bottom: 6px;
}

.resume-item.active .resume-open {
  border-color: #3370ff;
  background: #f0f5ff;
}

.resume-open {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  padding: 8px 10px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
  text-align: left;
  transition: border-color 0.15s ease;
}

.resume-open:hover:not(:disabled) {
  border-color: #3370ff;
}

.resume-open:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.resume-title {
  font-size: 14px;
  color: #1f2329;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.resume-date {
  font-size: 12px;
  color: #8a919f;
}

.resume-delete {
  flex-shrink: 0;
  width: 32px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
  color: #b42318;
  font-size: 12px;
  transition: border-color 0.15s ease;
}

.resume-delete:hover:not(:disabled) {
  border-color: #b42318;
  background: #fdf0f1;
}

.resume-delete:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

/* 中栏对话（与 ChatView 相同的结构） */
.chat-title {
  justify-content: space-between;
  flex-wrap: wrap;
  border-bottom: 1px solid #e5e7eb;
}

.chat-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 8px 0 16px;
}

.suggested-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 0 16px 8px;
}

.suggested {
  font-size: 13px;
  padding: 6px 12px;
}

.error-bar {
  margin-bottom: 8px;
  padding: 8px 12px;
  border: 1px solid #f5c2c7;
  border-radius: 6px;
  background: #fdf0f1;
  color: #b42318;
  font-size: 13px;
}

.composer {
  display: flex;
  align-items: flex-end;
  gap: 10px;
  padding: 10px 0 14px;
  border-top: 1px solid #e5e7eb;
}

.composer textarea {
  flex: 1;
  resize: none;
  padding: 9px 11px;
  border: 1px solid #d0d3d9;
  border-radius: 8px;
  background: #fff;
  color: inherit;
  outline: none;
  min-height: 44px;
  max-height: 140px;
  transition: border-color 0.15s ease;
}

.composer textarea:focus {
  border-color: #3370ff;
}

.btn-send {
  min-width: 76px;
}

/* 低于 960px：纵向堆叠（列表横条 → 对话 → 预览） */
@media (max-width: 960px) {
  .resume-page {
    display: flex;
    flex-direction: column;
    height: auto;
    min-height: calc(100vh - 49px);
  }

  .col-list {
    border-right: none;
    border-bottom: 1px solid #e5e7eb;
    max-height: 220px;
  }

  .resume-items {
    display: flex;
    gap: 8px;
    overflow-x: auto;
    overflow-y: hidden;
    padding: 8px 12px;
  }

  .resume-item {
    flex-shrink: 0;
    width: 180px;
    margin-bottom: 0;
  }

  .col-chat {
    min-height: 60vh;
    padding: 0 12px;
  }

  .col-preview {
    border-left: none;
    border-top: 1px solid #e5e7eb;
    min-height: 320px;
  }

  .preview-body,
  .preview-empty {
    max-height: 60vh;
  }
}
</style>
