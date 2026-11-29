<script setup>
// 通用 agent 页：从 GET /api/agents 加载可用 agent，切换后按 agent 隔离会话。
// 选择持久化在 localStorage（agent_runtime_agent_name）；路由 /agents/:name? 可直达。
import { onMounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import AgentChat from "../components/AgentChat.vue";
import { listAgents } from "../api/agent";

const route = useRoute();
const router = useRouter();

const agents = ref([]);
const selected = ref("");
const loading = ref(true);
const errorMessage = ref("");

const STORAGE_KEY = "agent_runtime_agent_name";

function readStored() {
  try {
    return window.localStorage.getItem(STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

function storeAgent(name) {
  try {
    if (name) window.localStorage.setItem(STORAGE_KEY, name);
    else window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // localStorage 不可用时只保留内存态
  }
}

function currentTitle() {
  const found = agents.value.find((item) => item.name === selected.value);
  return found ? found.title : "";
}

function currentCapabilities() {
  const found = agents.value.find((item) => item.name === selected.value);
  return (found && found.capabilities) || {};
}

async function load() {
  try {
    const data = await listAgents();
    agents.value = Array.isArray(data) ? data : [];
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "加载 agent 列表失败";
  } finally {
    loading.value = false;
  }
  const candidates = [
    typeof route.params.name === "string" ? route.params.name : "",
    readStored(),
    ...agents.value.map((item) => item.name),
  ];
  selected.value = candidates.find((name) =>
    agents.value.some((item) => item.name === name)
  ) || "";
}

function selectAgent(event) {
  selected.value = event.target.value;
  storeAgent(selected.value);
  if (selected.value) router.replace(`/agents/${selected.value}`);
}

onMounted(load);
</script>

<template>
  <main class="agent-page">
    <header class="agent-head">
      <h1>助手</h1>
      <label class="agent-picker">
        <span>Agent</span>
        <select :value="selected" :disabled="loading || agents.length === 0" @change="selectAgent">
          <option v-for="item in agents" :key="item.name" :value="item.name">
            {{ item.title || item.name }}（{{ item.name }}）
          </option>
        </select>
      </label>
    </header>

    <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>
    <div v-else-if="loading" class="hint">正在加载 agent 列表…</div>
    <div v-else-if="agents.length === 0" class="hint">暂无可用 agent。</div>
    <AgentChat
      v-else-if="selected"
      :key="selected"
      :agent="selected"
      :title="currentTitle()"
      :capabilities="currentCapabilities()"
    />
  </main>
</template>

<style scoped>
.agent-page {
  height: calc(100vh - 49px);
  max-width: 860px;
  margin: 0 auto;
  padding: 0 16px;
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.agent-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 0 0;
}

.agent-head h1 {
  font-size: 16px;
  font-weight: 600;
}

.agent-picker {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: #8a919f;
  font-size: 12px;
}

.agent-picker select {
  max-width: 220px;
  padding: 5px 8px;
  border: 1px solid #d0d3d9;
  border-radius: 6px;
  background: #fff;
  color: #374151;
  font-size: 13px;
}

.hint {
  text-align: center;
  color: #8a919f;
  font-size: 13px;
  padding: 20px 0;
}

.error-bar {
  margin: 12px 0;
  padding: 8px 12px;
  border: 1px solid #f5c2c7;
  border-radius: 6px;
  background: #fdf0f1;
  color: #b42318;
  font-size: 13px;
}

@media (max-width: 640px) {
  .agent-page {
    padding: 0 12px;
  }

  .agent-head {
    align-items: flex-start;
    flex-direction: column;
  }
}
</style>
