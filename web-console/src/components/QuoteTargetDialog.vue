<script setup>
// 「引用到已有会话」目标选择弹窗：列出当前工作区其他会话。
import { computed } from "vue";

const props = defineProps({
  open: { type: Boolean, default: false },
  sessions: { type: Array, default: () => [] },
  excludeSessionId: { type: String, default: "" },
});

const emit = defineEmits(["select", "close"]);

const candidates = computed(() =>
  (Array.isArray(props.sessions) ? props.sessions : []).filter(
    (session) =>
      session && session.sessionId && session.sessionId !== props.excludeSessionId
  )
);

function agentLabel(agent) {
  if (agent === "chat") return "聊天";
  if (agent === "resume") return "简历";
  return agent || "助手";
}
</script>

<template>
  <div v-if="open" class="quote-dialog-backdrop" @click.self="emit('close')">
    <div class="quote-dialog" role="dialog" aria-label="选择目标会话">
      <header class="quote-dialog-head">
        <strong>引用到已有会话</strong>
        <button type="button" class="quote-close" @click="emit('close')">关闭</button>
      </header>
      <div v-if="!candidates.length" class="quote-hint">暂无可选择的会话。</div>
      <ul v-else class="quote-list">
        <li v-for="session in candidates" :key="session.sessionId">
          <button
            type="button"
            class="quote-target"
            @click="emit('select', session)"
          >
            <span class="quote-agent">{{ agentLabel(session.agent) }}</span>
            <span class="quote-title">{{ session.title || "未命名会话" }}</span>
          </button>
        </li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
.quote-dialog-backdrop {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: grid;
  place-items: center;
  background: rgba(15, 23, 42, 0.35);
}
.quote-dialog {
  width: min(420px, calc(100vw - 32px));
  max-height: 70vh;
  display: flex;
  flex-direction: column;
  padding: 14px;
  border-radius: 12px;
  background: #fff;
  box-shadow: 0 18px 44px rgba(15, 23, 42, 0.2);
}
.quote-dialog-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
}
.quote-close {
  border: 0;
  background: transparent;
  color: #6b7280;
  cursor: pointer;
}
.quote-list {
  list-style: none;
  margin: 0;
  padding: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.quote-target {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
  text-align: left;
  cursor: pointer;
}
.quote-target:hover {
  background: #f5f8ff;
}
.quote-agent {
  flex-shrink: 0;
  padding: 1px 6px;
  border-radius: 4px;
  background: #eef2ff;
  color: #3730a3;
  font-size: 12px;
}
.quote-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.quote-hint {
  color: #6b7280;
  font-size: 13px;
  padding: 10px 0;
}
</style>
