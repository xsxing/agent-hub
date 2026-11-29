<script setup>
// 通用 agent 对话面板：按 agent 名称使用独立的 localStorage 会话 key。
// 由 AgentView 以 :key="agent" 渲染，切换 agent 时整体重建，避免串会话。
import { computed, nextTick, onMounted, ref, watch } from "vue";
import MessageBubble from "./MessageBubble.vue";
import SessionModelControls from "./SessionModelControls.vue";
import { useConversation } from "../composables/useConversation";
import { shouldSendOnEnter } from "../composables/enterToSend";
import {
  sendAgentMessage,
  getAgentMessages,
  getAgentResources,
} from "../api/agent";
import { listSkills } from "../api/skills";
import { listKnowledgeBases } from "../api/knowledge";

const props = defineProps({
  agent: { type: String, required: true },
  title: { type: String, default: "" },
  capabilities: { type: Object, default: () => ({}) },
});

const draft = ref("");
const listEl = ref(null);
const skills = ref([]);
const selectedSkillIds = ref([]);
const skillPanelOpen = ref(false);
const skillError = ref("");
const skillsEnabled = computed(() => Boolean(props.capabilities?.skills));
const knowledgeBases = ref([]);
const selectedKbIds = ref([]);
const kbPanelOpen = ref(false);
const kbError = ref("");
const knowledgeEnabled = computed(() => Boolean(props.capabilities?.knowledge));

const { messages, sessionId, loading, sending, errorMessage, restore, sendUserMessage, startNew } =
  useConversation({
    storageKey: `agent_runtime_agent_session_${props.agent}`,
    send: (sid, message) =>
      sendAgentMessage(props.agent, sid, message, {
        skill_ids: selectedSkillIds.value,
        kb_ids: selectedKbIds.value,
      }),
    fetchMessages: (sid) => getAgentMessages(props.agent, sid),
  });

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
  restore();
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

function submit() {
  const text = draft.value;
  if (!text.trim() || sending.value) return;
  draft.value = "";
  sendUserMessage(text);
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
          :disabled="sending"
        />
        <div v-if="skillsEnabled" class="skill-control">
          <button
            type="button"
            class="btn btn-secondary"
            :disabled="sending"
            @click="skillPanelOpen = !skillPanelOpen"
          >
            技能{{ selectedSkillIds.length ? ` (${selectedSkillIds.length})` : "" }}
          </button>
          <div v-if="skillPanelOpen" class="skill-popover">
            <div v-if="skillError" class="error-bar" role="alert">{{ skillError }}</div>
            <div v-else-if="skills.length === 0" class="hint">
              还没有技能，去“技能”页上传。
            </div>
            <label v-for="skill in skills" :key="skill.id" class="skill-row">
              <input v-model="selectedSkillIds" type="checkbox" :value="skill.id" />
              <span class="skill-name">{{ skill.title || skill.name }}</span>
              <span class="skill-desc">{{ skill.description }}</span>
            </label>
            <div class="skill-actions">
              <router-link
                to="/skills"
                class="btn btn-secondary"
                @click="skillPanelOpen = false"
              >
                管理技能
              </router-link>
              <button
                type="button"
                class="btn btn-secondary"
                @click="skillPanelOpen = false"
              >
                关闭
              </button>
            </div>
          </div>
        </div>
        <div v-if="knowledgeEnabled" class="skill-control">
          <button
            type="button"
            class="btn btn-secondary"
            :disabled="sending"
            @click="kbPanelOpen = !kbPanelOpen"
          >
            知识库{{ selectedKbIds.length ? ` (${selectedKbIds.length})` : "" }}
          </button>
          <div v-if="kbPanelOpen" class="skill-popover">
            <div v-if="kbError" class="error-bar" role="alert">{{ kbError }}</div>
            <div v-else-if="knowledgeBases.length === 0" class="hint">
              还没有知识库，去“知识库”页创建并上传文档。
            </div>
            <label v-for="kb in knowledgeBases" :key="kb.id" class="skill-row">
              <input v-model="selectedKbIds" type="checkbox" :value="kb.id" />
              <span class="skill-name">{{ kb.name }}</span>
              <span class="skill-desc">{{ kb.description || "无描述" }}</span>
            </label>
            <div class="skill-actions">
              <router-link
                to="/knowledge"
                class="btn btn-secondary"
                @click="kbPanelOpen = false"
              >
                管理知识库
              </router-link>
              <button
                type="button"
                class="btn btn-secondary"
                @click="kbPanelOpen = false"
              >
                关闭
              </button>
            </div>
          </div>
        </div>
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
        开始新对话吧——给 {{ title || agent }} 发一条消息。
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
.skill-control {
  position: relative;
}

.skill-popover {
  position: absolute;
  right: 0;
  top: calc(100% + 6px);
  z-index: 20;
  width: 320px;
  max-height: 360px;
  overflow-y: auto;
  padding: 10px;
  border: 1px solid #d0d3d9;
  border-radius: 8px;
  background: #fff;
  box-shadow: 0 8px 24px rgba(15, 23, 42, 0.12);
}

.skill-row {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 2px 8px;
  padding: 7px 4px;
  border-radius: 6px;
  cursor: pointer;
}

.skill-row:hover {
  background: #f5f6f8;
}

.skill-row input {
  grid-row: span 2;
  margin-top: 3px;
}

.skill-name {
  color: #374151;
  font-size: 13px;
  font-weight: 600;
}

.skill-desc {
  color: #8a919f;
  font-size: 12px;
  line-height: 1.4;
}

.skill-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px solid #eef0f3;
}

</style>
