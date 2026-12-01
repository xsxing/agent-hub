<script setup>
// 通用 agent 对话面板：会话通过 ?workspace=&session= 恢复。
// 由 AgentView 以 :key="agent" 渲染，切换 agent 时整体重建，避免串会话。
import { computed, nextTick, onMounted, ref, watch } from "vue";
import MessageBubble from "./MessageBubble.vue";
import SessionModelControls from "./SessionModelControls.vue";
import SkillPicker from "./SkillPicker.vue";
import KnowledgePicker from "./KnowledgePicker.vue";
import ApprovalCard from "./ApprovalCard.vue";
import CheckpointPanel from "./CheckpointPanel.vue";
import ContextPanel from "./ContextPanel.vue";
import { useConversation } from "../composables/useConversation";
import { useWorkspaceShell } from "../composables/useWorkspaceShell";
import { shouldSendOnEnter } from "../composables/enterToSend";
import {
  sendAgentMessage,
  getAgentMessages,
  getAgentResources,
} from "../api/agent";
import { listSkills } from "../api/skills";
import { listKnowledgeBases } from "../api/knowledge";
import { useWorkspaceStore } from "../stores/workspace";

const props = defineProps({
  agent: { type: String, required: true },
  title: { type: String, default: "" },
  capabilities: { type: Object, default: () => ({}) },
});

const workspaceStore = useWorkspaceStore();
const draft = ref("");
const listEl = ref(null);
const skills = ref([]);
const selectedSkillIds = ref([]);
const skillError = ref("");
const skillsEnabled = computed(() => Boolean(props.capabilities?.skills));
const knowledgeBases = ref([]);
const selectedKbIds = ref([]);
const kbError = ref("");
const knowledgeEnabled = computed(() => Boolean(props.capabilities?.knowledge));

const conversation = useConversation({
  agent: props.agent,
  send: (sid, message) =>
    sendAgentMessage(props.agent, sid, message, {
      skill_ids: selectedSkillIds.value,
      kb_ids: selectedKbIds.value,
      // 新会话首次发送必须带 workspace_id（design.md D3）
      workspace_id: workspaceStore.selectedWorkspaceId,
    }),
  fetchMessages: (sid) => getAgentMessages(props.agent, sid),
});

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
  sendUserMessage,
  sendApprovalDecision,
  loadCheckpoints,
  createCheckpoint,
  restoreCheckpoint,
  compactContext,
} = conversation;

// 工作区壳层：会话列表与 ?workspace=&session= 恢复（不做旧 localStorage 兼容）
const shell = useWorkspaceShell({ agent: props.agent, conversation });
const {
  sessionError,
  initialize: initializeWorkspace,
  newSession: startWorkspaceSession,
  refreshSessions,
} = shell;

const showCheckpoints = ref(false);

function onApprovalDecide({ decision, reason }) {
  sendApprovalDecision(decision, reason);
}

function toggleCheckpoints() {
  showCheckpoints.value = !showCheckpoints.value;
  if (showCheckpoints.value) loadCheckpoints();
}

async function loadSkills() {
  try {
    const data = await listSkills();
    skills.value = Array.isArray(data)
      ? data.filter(
          (skill) =>
            skill &&
            skill.status === "active" &&
            (skill.owned || skill.shared)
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
          (kb) =>
            kb &&
            kb.status === "active" &&
            (kb.owned || kb.shared)
        )
      : [];
  } catch (error) {
    kbError.value =
      error && error.message ? error.message : "加载知识库失败";
  }
}

onMounted(() => {
  // 工作区壳层负责按 ?workspace=&session= 恢复会话
  initializeWorkspace();
  if (skillsEnabled.value) loadSkills();
  if (knowledgeEnabled.value) loadKnowledgeBases();
});

// 恢复/切换会话后同步该会话已绑定的技能与知识库
watch(sessionId, async (sid) => {
  if (!sid || (!skillsEnabled.value && !knowledgeEnabled.value)) return;
  try {
    const data = await getAgentResources(props.agent, sid);
    if (skillsEnabled.value) {
      selectedSkillIds.value = Array.isArray(data.skill_ids)
        ? data.skill_ids
        : [];
    }
    if (knowledgeEnabled.value) {
      selectedKbIds.value = Array.isArray(data.kb_ids) ? data.kb_ids : [];
    }
  } catch {
    // 资源读取失败不阻塞对话
  }
});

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

async function submit() {
  const text = draft.value;
  if (!text.trim() || busy.value) return;
  // 新会话首次发送必须带 workspace_id；工作区尚未就绪时不发送
  // （已有会话由后端按会话所属工作区校验，侧栏故障时仍可继续对话）
  if (!sessionId.value && !workspaceStore.selectedWorkspaceId) {
    sessionError.value = "工作区尚未加载完成，请稍后重试。";
    return;
  }
  sessionError.value = "";
  draft.value = "";
  await sendUserMessage(text);
  refreshSessions();
}
</script>

<template>
  <main class="agent-chat">
    <header class="chat-head">
      <h2>{{ title || agent }}</h2>
      <div class="head-actions">
        <SessionModelControls
          kind="agent"
          :agent="agent"
          :session-id="sessionId"
          :disabled="busy"
        />
        <SkillPicker
          v-if="skillsEnabled"
          v-model="selectedSkillIds"
          :skills="skills"
          :disabled="busy"
          :error="skillError"
        />
        <KnowledgePicker
          v-if="knowledgeEnabled"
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
      </div>
    </header>

    <div v-if="sessionError" class="error-bar" role="alert">{{ sessionError }}</div>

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
        开始新对话吧——给 {{ title || agent }} 发一条消息。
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
.agent-chat {
  height: 100%;
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.chat-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 0;
}

.chat-head h2 {
  font-size: 15px;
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
</style>
