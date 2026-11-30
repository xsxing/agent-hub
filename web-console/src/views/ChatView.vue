<script setup>
// 聊天页：单列对话（max-width ~800px 居中），底部固定输入区。
// - session_id 存 localStorage（key：agent_runtime_chat_session），挂载时拉历史恢复；
// - Enter 发送 / Shift+Enter 换行；发送中禁用输入按钮；
// - "新建会话"清 localStorage 与界面；
// - 错误内联展示（不用 alert()）。
import { nextTick, onMounted, ref, watch } from "vue";
import MessageBubble from "../components/MessageBubble.vue";
import SessionModelControls from "../components/SessionModelControls.vue";
import SkillPicker from "../components/SkillPicker.vue";
import KnowledgePicker from "../components/KnowledgePicker.vue";
import SkillCommandMenu from "../components/SkillCommandMenu.vue";
import ApprovalCard from "../components/ApprovalCard.vue";
import CheckpointPanel from "../components/CheckpointPanel.vue";
import ContextPanel from "../components/ContextPanel.vue";
import { useConversation } from "../composables/useConversation";
import { useSkillCommand } from "../composables/useSkillCommand";
import { shouldSendOnEnter } from "../composables/enterToSend";
import {
  sendChatMessage,
  getChatMessages,
  getAgentResources,
} from "../api/agent";
import { listSkills } from "../api/skills";
import { listKnowledgeBases } from "../api/knowledge";
import { useAuthStore } from "../stores/auth";

const STORAGE_KEY = "agent_runtime_chat_session";

const auth = useAuthStore();
const draft = ref("");
const listEl = ref(null);

// —— 会话级技能 / 知识库选择 ——
const skills = ref([]);
const selectedSkillIds = ref([]);
const skillError = ref("");
const knowledgeBases = ref([]);
const selectedKbIds = ref([]);
const kbError = ref("");
const skillHint = ref("");

const {
  messages,
  sessionId,
  loading,
  sending,
  deciding,
  busy,
  errorMessage,
  pendingApproval,
  checkpoints,
  checkpointsLoading,
  checkpointCreating,
  restoringCheckpointId,
  context,
  contextLoading,
  compacting,
  restore,
  sendUserMessage,
  startNew,
  sendApprovalDecision,
  loadCheckpoints,
  createCheckpoint,
  restoreCheckpoint,
  compactContext,
} = useConversation({
  agent: "chat",
  storageKey: STORAGE_KEY,
  // 始终提交资源数组；空数组表示清除，避免取消选择后后端沿用旧绑定
  send: (sid, message) => sendChatMessage(sid, message, buildResourceExtra()),
  fetchMessages: getChatMessages,
});

const showCheckpoints = ref(false);

function onApprovalDecide({ decision, reason }) {
  sendApprovalDecision(decision, reason);
}

function toggleCheckpoints() {
  showCheckpoints.value = !showCheckpoints.value;
  if (showCheckpoints.value) loadCheckpoints();
}

function buildResourceExtra() {
  return {
    skill_ids: selectedSkillIds.value,
    kb_ids: selectedKbIds.value,
  };
}

// `/` 自动补全：命中技能时写入会话选择，发送前剥离前缀
const { menuOpen, filteredSkills, selectSkill, consume, needsTextHint } =
  useSkillCommand({
    draft,
    skills,
    onAddSkill: (id) => {
      if (id && !selectedSkillIds.value.includes(id)) selectedSkillIds.value.push(id);
    },
  });

async function loadSkills() {
  try {
    const data = await listSkills();
    skills.value = Array.isArray(data)
      ? data.filter(
          (skill) =>
            skill && skill.status === "active" && (skill.owned || skill.shared)
        )
      : [];
  } catch (error) {
    skillError.value =
      error && error.message ? error.message : "加载技能失败";
  }
}

async function loadKnowledgeBases() {
  try {
    const data = await listKnowledgeBases();
    knowledgeBases.value = Array.isArray(data)
      ? data.filter(
          (kb) => kb && kb.status === "active" && (kb.owned || kb.shared)
        )
      : [];
  } catch (error) {
    kbError.value =
      error && error.message ? error.message : "加载知识库失败";
  }
}

onMounted(() => {
  restore();
  loadSkills();
  loadKnowledgeBases();
});

// 恢复/切换会话后同步该会话已绑定的技能与知识库（以服务端绑定为准）
watch(sessionId, async (sid) => {
  if (!sid) return;
  try {
    const data = await getAgentResources("chat", sid);
    if (sid !== sessionId.value) return; // 期间又切换了会话：丢弃迟到结果
    selectedSkillIds.value = Array.isArray(data && data.skill_ids)
      ? data.skill_ids
      : [];
    selectedKbIds.value = Array.isArray(data && data.kb_ids) ? data.kb_ids : [];
  } catch {
    // 资源读取失败不阻塞对话
  }
});

// 用户继续输入时清掉"/技能后需要正文"的提示
watch(draft, () => {
  if (skillHint.value) skillHint.value = "";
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
  if (!text.trim() || busy.value) return;
  const result = consume();
  if (result.needsText) {
    // 只有 `/技能名`、没有正文：提示且不发送
    skillHint.value = needsTextHint;
    return;
  }
  skillHint.value = "";
  draft.value = "";
  sendUserMessage(result.message);
}
</script>

<template>
  <main class="chat-page">
    <header class="chat-head">
      <h1>聊天</h1>
      <div class="head-actions">
        <SessionModelControls kind="chat" :session-id="sessionId" :disabled="busy" />
        <SkillPicker
          v-model="selectedSkillIds"
          :skills="skills"
          :disabled="busy"
          :error="skillError"
        />
        <KnowledgePicker
          v-model="selectedKbIds"
          :knowledge-bases="knowledgeBases"
          :disabled="busy"
          :error="kbError"
        />
        <button
          type="button"
          class="btn btn-secondary btn-new"
          :disabled="busy"
          @click="toggleCheckpoints"
        >
          检查点
        </button>
        <button
          type="button"
          class="btn btn-secondary btn-new"
          :disabled="busy"
          @click="startNew"
        >
          新建会话
        </button>
      </div>
    </header>

    <ContextPanel
      :context="context"
      :loading="contextLoading"
      :compacting="compacting"
      @compact="compactContext"
    />
    <CheckpointPanel
      v-if="showCheckpoints"
      :checkpoints="checkpoints"
      :loading="checkpointsLoading"
      :creating="checkpointCreating"
      :restoring-id="restoringCheckpointId"
      @create="createCheckpoint"
      @restore="restoreCheckpoint"
      @close="showCheckpoints = false"
    />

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
      <ApprovalCard
        v-if="pendingApproval"
        :approval="pendingApproval"
        :busy="deciding"
        @decide="onApprovalDecide"
      />
      <div v-if="sending" class="hint thinking">对方正在输入…</div>
      <div v-else-if="deciding" class="hint thinking">正在恢复运行…</div>
    </div>

    <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>

    <div v-if="skillHint" class="skill-hint" role="alert">{{ skillHint }}</div>
    <SkillCommandMenu
      :open="menuOpen"
      :skills="filteredSkills"
      @select="selectSkill"
    />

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
        {{ sending ? "发送中…" : deciding ? "处理中…" : "发送" }}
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

.skill-hint {
  margin-bottom: 8px;
  padding: 6px 12px;
  border: 1px solid #fde68a;
  border-radius: 6px;
  background: #fffbeb;
  color: #92400e;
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
