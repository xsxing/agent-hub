<script setup>
// 聊天页：单列对话（max-width ~800px 居中），底部固定输入区。
// - session_id 存 localStorage（key：agent_runtime_chat_session），挂载时拉历史恢复；
// - Enter 发送 / Shift+Enter 换行；发送中禁用输入按钮；
// - "新建会话"清 localStorage 与界面；
// - 错误内联展示（不用 alert()）。
import { nextTick, onMounted, ref, watch } from "vue";
import MessageBubble from "../components/MessageBubble.vue";
import SessionModelControls from "../components/SessionModelControls.vue";
import { useConversation } from "../composables/useConversation";
import { shouldSendOnEnter } from "../composables/enterToSend";
import { sendChatMessage, getChatMessages } from "../api/agent";
import { useAuthStore } from "../stores/auth";

const STORAGE_KEY = "agent_runtime_chat_session";

const auth = useAuthStore();
const draft = ref("");
const listEl = ref(null);

const { messages, sessionId, loading, sending, errorMessage, restore, sendUserMessage, startNew } =
  useConversation({
    storageKey: STORAGE_KEY,
    send: sendChatMessage,
    fetchMessages: getChatMessages,
  });

onMounted(() => {
  restore();
});

// 新消息（含乐观插入的用户气泡）到达时滚到底部
watch(
  () => messages.value.length,
  async () => {
    await nextTick();
    if (listEl.value) listEl.value.scrollTop = listEl.value.scrollHeight;
  }
);

function onKeydown(event) {
  if (shouldSendOnEnter(event)) {
    event.preventDefault();
    submit();
  }
}

function submit() {
  const text = draft.value;
  if (!text.trim() || sending.value) return;
  draft.value = "";
  sendUserMessage(text);
}
</script>

<template>
  <main class="chat-page">
    <header class="chat-head">
      <h1>聊天</h1>
      <div class="head-actions">
        <SessionModelControls kind="chat" :session-id="sessionId" :disabled="sending" />
        <button
          type="button"
          class="btn btn-secondary btn-new"
          :disabled="sending"
          @click="startNew"
        >
          新建会话
        </button>
      </div>
    </header>

    <div ref="listEl" class="chat-list">
      <div v-if="loading" class="hint">正在加载历史会话…</div>
      <div v-else-if="messages.length === 0" class="hint">
        开始新对话吧——给 AI 助手发一条消息。
      </div>
      <MessageBubble
        v-for="(m, i) in messages"
        :key="i"
        :role="m.role"
        :content="m.content"
      />
      <div v-if="sending" class="hint thinking">对方正在输入…</div>
    </div>

    <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>

    <footer class="composer">
      <textarea
        v-model="draft"
        rows="2"
        placeholder="输入消息，Enter 发送，Shift+Enter 换行"
        :disabled="sending"
        @keydown="onKeydown"
      ></textarea>
      <button
        type="button"
        class="btn btn-primary btn-send"
        :disabled="sending || !draft.trim()"
        @click="submit"
      >
        {{ sending ? "发送中…" : "发送" }}
      </button>
    </footer>
  </main>
</template>

<style scoped>
.chat-page {
  height: calc(100vh - 49px); /* 顶栏高度 48px + 1px 边框 */
  display: flex;
  flex-direction: column;
  max-width: 800px;
  margin: 0 auto;
  padding: 0 16px;
  min-width: 0;
}

.chat-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 0;
}

.chat-head h1 {
  font-size: 16px;
  font-weight: 600;
}

.head-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 10px;
}

.btn-new {
  padding: 5px 12px;
  font-size: 13px;
}

.chat-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 8px 0 16px;
}

.hint {
  text-align: center;
  color: #8a919f;
  font-size: 13px;
  padding: 10px 0;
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
  background: #f5f6f8;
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

/* 手机宽度 */
@media (max-width: 640px) {
  .chat-page {
    padding: 0 12px;
  }

  .bubble-row .bubble {
    max-width: 88%;
  }
}
</style>
