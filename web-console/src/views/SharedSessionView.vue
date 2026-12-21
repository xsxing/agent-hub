<script setup>
// 公开只读分享页：/shared/:token，无需登录（router meta.public 放行，无顶栏）。
// 只展示 user/assistant 消息正文与引用来源；不渲染反馈、工具、审批或元数据。
import { computed, ref, watch } from "vue";
import { useRoute } from "vue-router";
import { getSharedSession } from "../api/agent";
import MessageBubble from "../components/MessageBubble.vue";

const route = useRoute();
const loading = ref(true);
const error = ref("");
const transcript = ref(null);

const token = computed(() =>
  typeof route.params.token === "string" ? route.params.token : ""
);
const session = computed(() =>
  transcript.value && transcript.value.session ? transcript.value.session : null
);
const messages = computed(() =>
  transcript.value && Array.isArray(transcript.value.messages)
    ? transcript.value.messages
    : []
);

function agentLabel(agent) {
  if (agent === "chat") return "聊天";
  if (agent === "resume") return "简历";
  return agent || "助手";
}

function formatTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString("zh-CN", { hour12: false });
}

async function load(tokenValue) {
  transcript.value = null;
  error.value = "";
  if (!tokenValue) {
    loading.value = false;
    error.value = "分享链接不存在或已失效";
    return;
  }
  loading.value = true;
  try {
    const data = await getSharedSession(tokenValue);
    transcript.value = data && typeof data === "object" ? data : null;
  } catch (err) {
    error.value =
      err && err.status === 404
        ? "分享链接不存在或已失效"
        : err && err.message
          ? err.message
          : "分享内容加载失败";
  } finally {
    loading.value = false;
  }
}

watch(token, load, { immediate: true });
</script>

<template>
  <main class="shared-page">
    <header class="shared-top">
      <span class="shared-brand">
        <span class="shared-brand-mark" aria-hidden="true">✦</span>
        Agent Hub
      </span>
      <span class="shared-badge">只读分享</span>
    </header>

    <div v-if="loading" class="shared-state" role="status">正在加载分享内容…</div>
    <div v-else-if="error" class="shared-state shared-error" role="alert">
      <h1>无法查看该分享</h1>
      <p>{{ error }}</p>
    </div>
    <article v-else-if="session" class="shared-card">
      <header class="shared-head">
        <h1>{{ session.title || "共享会话" }}</h1>
        <p class="shared-meta">
          <span>{{ agentLabel(session.agent) }}</span>
          <span v-if="session.created_at">创建于 {{ formatTime(session.created_at) }}</span>
          <span v-if="session.updated_at">更新于 {{ formatTime(session.updated_at) }}</span>
          <span v-if="transcript && transcript.expires_at">
            链接到期 {{ formatTime(transcript.expires_at) }}
          </span>
        </p>
      </header>

      <div class="shared-transcript">
        <div v-if="messages.length === 0" class="shared-state">该会话暂无消息。</div>
        <template v-for="(m, i) in messages" :key="i">
          <div v-if="m.role === 'user'" class="shared-user-row">
            <div class="shared-user-bubble">{{ m.content }}</div>
            <span class="shared-user-avatar" aria-hidden="true">我</span>
          </div>
          <MessageBubble
            v-else
            role="assistant"
            :content="m.content || ''"
            :citations="m.citations || []"
            :citation-key="'shared-' + i"
          />
        </template>
      </div>
    </article>
  </main>
</template>

<style scoped>
.shared-page {
  min-height: 100vh;
  padding: 0 16px 40px;
  background: var(--bg, #f5f7fb);
}

.shared-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  max-width: 860px;
  margin: 0 auto;
  padding: 16px 0;
}

.shared-brand {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-weight: 700;
  color: var(--text, #1f2329);
}

.shared-brand-mark {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border-radius: 9px;
  background: var(--brand-600, #3370ff);
  color: #fff;
  font-size: 12px;
}

.shared-badge {
  padding: 2px 9px;
  border: 1px solid var(--brand-100, #dbe8ff);
  border-radius: 999px;
  background: var(--brand-50, #eef4ff);
  color: var(--brand-700, #1f4fc4);
  font-size: 11.5px;
  font-weight: 600;
}

.shared-state {
  max-width: 520px;
  margin: 48px auto;
  padding: 20px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 14px;
  background: var(--surface, #fff);
  color: var(--text-secondary, #5b6472);
  text-align: center;
  font-size: 13.5px;
}

.shared-error h1 {
  margin: 0 0 8px;
  color: var(--text, #1f2329);
  font-size: 17px;
}

.shared-error p {
  margin: 0;
}

.shared-card {
  max-width: 860px;
  margin: 0 auto;
  padding: 20px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 18px;
  background: var(--surface, #fff);
  box-shadow: var(--shadow-sm, 0 6px 18px rgba(15, 23, 42, 0.06));
}

.shared-head {
  padding-bottom: 12px;
  border-bottom: 1px solid var(--border, #e5e7eb);
}

.shared-head h1 {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  overflow-wrap: anywhere;
}

.shared-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin: 8px 0 0;
  color: var(--text-muted, #8a919f);
  font-size: 12px;
}

.shared-transcript {
  padding-top: 16px;
}

.shared-user-row {
  display: flex;
  align-items: flex-end;
  justify-content: flex-end;
  gap: 10px;
  margin-bottom: 16px;
}

.shared-user-bubble {
  max-width: 76%;
  padding: 11px 15px;
  border-radius: 16px;
  border-bottom-right-radius: 6px;
  background: linear-gradient(135deg, #4f86ff 0%, var(--brand-500, #3370ff) 100%);
  color: #fff;
  font-size: 14.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: break-word;
  word-break: break-word;
}

.shared-user-avatar {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  flex-shrink: 0;
  border-radius: 10px;
  background: linear-gradient(135deg, #4f86ff, var(--brand-600, #3370ff));
  color: #fff;
  font-size: 12px;
  font-weight: 700;
}

@media (max-width: 640px) {
  .shared-card {
    padding: 14px;
  }

  .shared-user-bubble {
    max-width: 82%;
  }
}
</style>
