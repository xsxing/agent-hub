<script setup>
// 管理员「提示词版本与实验」：按 agent 管理草稿/发布/回滚与 A/B 实验。
// 非管理员由路由守卫与页面双重拦截。
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { useAuthStore } from "../stores/auth";
import { ApiError } from "../api";
import {
  createPromptExperiment,
  createPromptVersion,
  deletePromptExperiment,
  deletePromptVersion,
  getPromptOverview,
  listPromptExperiments,
  listPromptVersions,
  publishPromptVersion,
  rollbackPromptVersion,
  startPromptExperiment,
  stopPromptExperiment,
  updatePromptVersion,
} from "../api/prompts";

const router = useRouter();
const auth = useAuthStore();

const loading = ref(true);
const busy = ref(false);
const errorMessage = ref("");
const successMessage = ref("");
const agents = ref([]);
const selectedAgent = ref("");
const versions = ref([]);
const experiments = ref([]);

const draftForm = ref({
  system_prompt: "",
  label: "",
  notes: "",
});
const editingVersion = ref(null);
const experimentForm = ref({
  name: "",
  variant_a_version_id: "",
  variant_b_version_id: "",
  traffic_b_percent: 50,
});

const statusLabelsVersion = {
  draft: "草稿",
  published: "已发布",
  archived: "已归档",
  active: "进行中",
  stopped: "已停止",
};
const statusLabelsExperiment = {
  draft: "草稿",
  active: "进行中",
  stopped: "已停止",
};

function msg(error, fallback) {
  return error instanceof ApiError ? error.message : fallback;
}

const selectedSummary = computed(
  () => agents.value.find((item) => item.agent_name === selectedAgent.value) || null
);
const versionOptions = computed(() =>
  versions.value.filter((item) => item.status !== "draft")
);

function resetMessages() {
  errorMessage.value = "";
  successMessage.value = "";
}

function resetDraftForm() {
  editingVersion.value = null;
  draftForm.value = {
    system_prompt: selectedSummary.value?.preset_system_prompt || "",
    label: "",
    notes: "",
  };
}

async function refreshOverview() {
  const data = await getPromptOverview();
  agents.value = Array.isArray(data?.agents) ? data.agents : [];
  if (!selectedAgent.value && agents.value.length) {
    selectedAgent.value = agents.value[0].agent_name;
  }
  if (
    selectedAgent.value &&
    !agents.value.some((item) => item.agent_name === selectedAgent.value)
  ) {
    selectedAgent.value = agents.value[0]?.agent_name || "";
  }
}

async function refreshAgentData() {
  const agent = selectedAgent.value;
  if (!agent) {
    versions.value = [];
    experiments.value = [];
    return;
  }
  const [versionData, experimentData] = await Promise.all([
    listPromptVersions(agent),
    listPromptExperiments(agent),
  ]);
  if (agent !== selectedAgent.value) return;
  versions.value = Array.isArray(versionData) ? versionData : [];
  experiments.value = Array.isArray(experimentData) ? experimentData : [];
  if (
    experimentForm.value.variant_a_version_id &&
    !versionOptions.value.some(
      (item) => item.id === Number(experimentForm.value.variant_a_version_id)
    )
  ) {
    experimentForm.value.variant_a_version_id = "";
  }
  if (
    experimentForm.value.variant_b_version_id &&
    !versionOptions.value.some(
      (item) => item.id === Number(experimentForm.value.variant_b_version_id)
    )
  ) {
    experimentForm.value.variant_b_version_id = "";
  }
}

async function refreshAll() {
  await refreshOverview();
  await refreshAgentData();
}

async function load() {
  loading.value = true;
  resetMessages();
  try {
    await refreshOverview();
    resetDraftForm();
    await refreshAgentData();
  } catch (error) {
    errorMessage.value = msg(error, "加载提示词配置失败");
  } finally {
    loading.value = false;
  }
}

async function selectAgent(name) {
  if (name === selectedAgent.value) return;
  selectedAgent.value = name;
  resetMessages();
  resetExperimentForm();
  resetDraftForm();
  try {
    await refreshAgentData();
  } catch (error) {
    errorMessage.value = msg(error, "加载提示词版本失败");
  }
}

function resetExperimentForm() {
  experimentForm.value = {
    name: "",
    variant_a_version_id: "",
    variant_b_version_id: "",
    traffic_b_percent: 50,
  };
}

async function runAction(fn, successText, fallbackError) {
  resetMessages();
  busy.value = true;
  try {
    await fn();
    await refreshAll();
    successMessage.value = successText;
  } catch (error) {
    errorMessage.value = msg(error, fallbackError);
  } finally {
    busy.value = false;
  }
}

async function onCreateDraft() {
  const text = draftForm.value.system_prompt;
  if (!text || !text.trim()) {
    errorMessage.value = "提示词内容不能为空";
    return;
  }
  await runAction(
    async () => {
      await createPromptVersion(selectedAgent.value, {
        system_prompt: text,
        label: draftForm.value.label.trim() || null,
        notes: draftForm.value.notes.trim() || null,
      });
      resetDraftForm();
    },
    "已创建草稿版本",
    "创建草稿失败",
  );
}

async function onCreateFromPreset() {
  await runAction(
    async () => {
      await createPromptVersion(selectedAgent.value, {
        from_preset: true,
        label: draftForm.value.label.trim() || null,
        notes: draftForm.value.notes.trim() || null,
      });
      resetDraftForm();
    },
    "已从 preset 创建草稿版本",
    "从 preset 创建草稿失败",
  );
}

function onEditDraft(version) {
  editingVersion.value = version.version;
  draftForm.value = {
    system_prompt: version.system_prompt || "",
    label: version.label || "",
    notes: version.notes || "",
  };
  errorMessage.value = "";
  successMessage.value = "";
}

function onCancelEdit() {
  resetDraftForm();
}

async function onSaveDraft() {
  if (!editingVersion.value) return;
  if (!draftForm.value.system_prompt || !draftForm.value.system_prompt.trim()) {
    errorMessage.value = "提示词内容不能为空";
    return;
  }
  const version = editingVersion.value;
  await runAction(
    async () => {
      await updatePromptVersion(selectedAgent.value, version, {
        system_prompt: draftForm.value.system_prompt,
        label: draftForm.value.label.trim() || null,
        notes: draftForm.value.notes.trim() || null,
      });
      resetDraftForm();
    },
    `已更新草稿 v${version}`,
    "更新草稿失败",
  );
}

async function onDeleteDraft(version) {
  if (
    !window.confirm(
      `确定删除草稿 v${version.version}${version.label ? `（${version.label}）` : ""}？`
    )
  ) {
    return;
  }
  await runAction(
    () => deletePromptVersion(selectedAgent.value, version.version),
    `已删除草稿 v${version.version}`,
    "删除草稿失败",
  );
}

async function onPublish(version) {
  await runAction(
    () => publishPromptVersion(selectedAgent.value, version.version),
    `已发布 v${version.version}`,
    "发布失败",
  );
}

async function onRollback(version) {
  if (
    !window.confirm(
      `确定回滚到 v${version.version}？当前发布版本会被归档，进行中的实验会停止。`
    )
  ) {
    return;
  }
  await runAction(
    () => rollbackPromptVersion(selectedAgent.value, version.version),
    `已回滚到 v${version.version}`,
    "回滚失败",
  );
}

async function onCreateExperiment() {
  const form = experimentForm.value;
  if (!form.name.trim()) {
    errorMessage.value = "请填写实验名称";
    return;
  }
  const a = Number(form.variant_a_version_id);
  const b = Number(form.variant_b_version_id);
  const traffic = Number(form.traffic_b_percent);
  if (!a || !b) {
    errorMessage.value = "请选择变体 A 与变体 B 的版本";
    return;
  }
  if (a === b) {
    errorMessage.value = "变体 A 与变体 B 不能是同一个版本";
    return;
  }
  if (!Number.isInteger(traffic) || traffic < 0 || traffic > 100) {
    errorMessage.value = "变体 B 流量百分比必须是 0..100 的整数";
    return;
  }
  await runAction(
    async () => {
      await createPromptExperiment(selectedAgent.value, {
        name: form.name.trim(),
        variant_a_version_id: a,
        variant_b_version_id: b,
        traffic_b_percent: traffic,
      });
      resetExperimentForm();
    },
    "已创建实验草稿",
    "创建实验失败",
  );
}

async function onStartExperiment(exp) {
  await runAction(
    () => startPromptExperiment(selectedAgent.value, exp.id),
    `实验「${exp.name}」已启动`,
    "启动实验失败",
  );
}

async function onStopExperiment(exp) {
  await runAction(
    () => stopPromptExperiment(selectedAgent.value, exp.id),
    `实验「${exp.name}」已停止`,
    "停止实验失败",
  );
}

async function onDeleteExperiment(exp) {
  if (!window.confirm(`确定删除实验「${exp.name}」？`)) return;
  await runAction(
    () => deletePromptExperiment(selectedAgent.value, exp.id),
    `已删除实验「${exp.name}」`,
    "删除实验失败",
  );
}

function formatTime(value) {
  if (!value) return "—";
  return String(value).slice(0, 19).replace("T", " ");
}

function versionStatusLabel(status) {
  return statusLabelsVersion[status] || status;
}

function experimentStatusLabel(status) {
  return statusLabelsExperiment[status] || status;
}

function versionLabel(versionId) {
  const found = versions.value.find((item) => item.id === Number(versionId));
  if (!found) return `#${versionId}`;
  return `v${found.version}${found.label ? `（${found.label}）` : ""}`;
}

onMounted(async () => {
  if (auth.user && auth.user.role !== "admin") {
    router.replace("/agents/chat");
    return;
  }
  await load();
});
</script>

<template>
  <main class="prompts-page">
    <header class="page-head">
      <h2>提示词版本与实验</h2>
      <p class="subtitle">
        每个 agent 可维护多份 system prompt 版本：发布后立即生效，回滚等价于重新发布历史版本；
        A/B 实验按会话确定性分流，同一会话稳定命中同一变体。
      </p>
    </header>

    <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>
    <div v-if="successMessage" class="success-bar" role="status">{{ successMessage }}</div>
    <div v-if="loading" class="hint">加载中…</div>

    <template v-else>
      <section class="agent-tabs" aria-label="选择 agent">
        <button
          v-for="agent in agents"
          :key="agent.agent_name"
          type="button"
          class="agent-tab"
          :class="{ active: agent.agent_name === selectedAgent }"
          @click="selectAgent(agent.agent_name)"
        >
          <span class="agent-title">{{ agent.title || agent.agent_name }}</span>
          <span class="agent-name">{{ agent.agent_name }}</span>
          <span class="agent-badges">
            <span v-if="agent.published_version" class="badge badge-published">
              v{{ agent.published_version.version }}
            </span>
            <span v-else class="badge badge-muted">preset</span>
            <span v-if="agent.active_experiment" class="badge badge-active">A/B</span>
          </span>
        </button>
      </section>

      <section v-if="selectedSummary" class="summary-card">
        <div>
          <h3>{{ selectedSummary.title || selectedSummary.agent_name }}</h3>
          <p class="help">{{ selectedSummary.description || "—" }}</p>
        </div>
        <div class="summary-meta">
          <div>
            <span class="label">当前发布</span>
            <strong v-if="selectedSummary.published_version">
              v{{ selectedSummary.published_version.version }}
              <span v-if="selectedSummary.published_version.label">
                · {{ selectedSummary.published_version.label }}
              </span>
            </strong>
            <span v-else class="muted">未发布（使用 preset）</span>
          </div>
          <div>
            <span class="label">进行中实验</span>
            <strong v-if="selectedSummary.active_experiment">
              {{ selectedSummary.active_experiment.name }}（B 占
              {{ selectedSummary.active_experiment.traffic_b_percent }}%）
            </strong>
            <span v-else class="muted">无</span>
          </div>
        </div>
      </section>

      <section v-if="selectedSummary" class="panel">
        <header class="panel-head">
          <h3>{{ editingVersion ? `编辑草稿 v${editingVersion}` : "新建草稿版本" }}</h3>
          <span class="help">草稿可编辑/删除；发布或回滚后版本内容不可再修改。</span>
        </header>
        <label class="field">
          <span class="label">System Prompt 正文</span>
          <textarea
            v-model="draftForm.system_prompt"
            class="prompt-textarea"
            rows="8"
            placeholder="输入 system prompt 正文，或点击「从 preset 创建草稿」复用当前预设"
          ></textarea>
        </label>
        <div class="form-row">
          <label class="field">
            <span class="label">标签（可选）</span>
            <input v-model="draftForm.label" type="text" maxlength="120" placeholder="如 v2-精简版" />
          </label>
          <label class="field">
            <span class="label">备注（可选）</span>
            <input
              v-model="draftForm.notes"
              type="text"
              maxlength="2000"
              placeholder="改动说明或评测记录"
            />
          </label>
        </div>
        <div class="actions">
          <template v-if="editingVersion">
            <button type="button" class="btn btn-primary" :disabled="busy" @click="onSaveDraft">
              保存草稿修改
            </button>
            <button type="button" class="btn btn-secondary" :disabled="busy" @click="onCancelEdit">
              取消编辑
            </button>
          </template>
          <template v-else>
            <button type="button" class="btn btn-primary" :disabled="busy" @click="onCreateDraft">
              从当前文本创建草稿
            </button>
            <button
              type="button"
              class="btn btn-secondary"
              :disabled="busy"
              @click="onCreateFromPreset"
            >
              从 preset 创建草稿
            </button>
          </template>
        </div>
      </section>

      <section v-if="selectedSummary" class="panel">
        <header class="panel-head">
          <h3>版本历史（{{ versions.length }}）</h3>
          <span class="help">同一 agent 仅一个已发布版本；发布新版本会归档旧版本。</span>
        </header>
        <table v-if="versions.length" class="data-table">
          <thead>
            <tr>
              <th>版本</th>
              <th>状态</th>
              <th>标签 / 备注</th>
              <th>创建 / 发布</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="version in versions" :key="version.id">
              <td>v{{ version.version }}</td>
              <td>
                <span class="badge" :class="`badge-${version.status}`">
                  {{ versionStatusLabel(version.status) }}
                </span>
              </td>
              <td>
                <div>{{ version.label || "—" }}</div>
                <div v-if="version.notes" class="help">{{ version.notes }}</div>
              </td>
              <td class="help">
                <div>创建：{{ formatTime(version.created_at) }}</div>
                <div v-if="version.published_at">发布：{{ formatTime(version.published_at) }}</div>
              </td>
              <td class="row-actions">
                <button
                  v-if="version.status !== 'published'"
                  type="button"
                  class="btn btn-secondary"
                  :disabled="busy"
                  @click="version.status === 'archived' ? onRollback(version) : onPublish(version)"
                >
                  {{ version.status === "archived" ? "回滚到此版本" : "发布" }}
                </button>
                <template v-if="version.status === 'draft'">
                  <button
                    type="button"
                    class="btn btn-secondary"
                    :disabled="busy"
                    @click="onEditDraft(version)"
                  >
                    编辑
                  </button>
                  <button
                    type="button"
                    class="btn btn-secondary btn-danger"
                    :disabled="busy"
                    @click="onDeleteDraft(version)"
                  >
                    删除
                  </button>
                </template>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-else class="help">暂无版本，运行时使用 preset 提示词。</p>
      </section>

      <section v-if="selectedSummary" class="panel">
        <header class="panel-head">
          <h3>A/B 实验（{{ experiments.length }}）</h3>
          <span class="help">
            变体只能引用已发布过的版本；同一 agent 同时只能有一个进行中的实验，启动/停止后立即生效。
          </span>
        </header>
        <div class="experiment-form">
          <label class="field">
            <span class="label">实验名称</span>
            <input v-model="experimentForm.name" type="text" maxlength="120" placeholder="如 精简提示词 A/B" />
          </label>
          <label class="field">
            <span class="label">变体 A 版本</span>
            <select v-model="experimentForm.variant_a_version_id">
              <option value="">请选择</option>
              <option v-for="option in versionOptions" :key="option.id" :value="option.id">
                v{{ option.version }}（{{ versionStatusLabel(option.status) }}）{{
                  option.label ? ` · ${option.label}` : ""
                }}
              </option>
            </select>
          </label>
          <label class="field">
            <span class="label">变体 B 版本</span>
            <select v-model="experimentForm.variant_b_version_id">
              <option value="">请选择</option>
              <option v-for="option in versionOptions" :key="option.id" :value="option.id">
                v{{ option.version }}（{{ versionStatusLabel(option.status) }}）{{
                  option.label ? ` · ${option.label}` : ""
                }}
              </option>
            </select>
          </label>
          <label class="field small">
            <span class="label">B 流量 %</span>
            <input v-model.number="experimentForm.traffic_b_percent" type="number" min="0" max="100" />
          </label>
          <button type="button" class="btn btn-primary" :disabled="busy" @click="onCreateExperiment">
            创建实验草稿
          </button>
        </div>
        <p v-if="!versionOptions.length" class="help">
          至少需要两个已发布过的版本（可先发布两个版本，旧版本会保留为已归档）才能创建实验。
        </p>
        <table v-if="experiments.length" class="data-table">
          <thead>
            <tr>
              <th>名称</th>
              <th>状态</th>
              <th>变体 A</th>
              <th>变体 B（流量 %）</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="exp in experiments" :key="exp.id">
              <td>{{ exp.name }}</td>
              <td>
                <span class="badge" :class="`badge-${exp.status}`">
                  {{ experimentStatusLabel(exp.status) }}
                </span>
              </td>
              <td>{{ versionLabel(exp.variant_a_version_id) }}</td>
              <td>
                {{ versionLabel(exp.variant_b_version_id) }}（{{ exp.traffic_b_percent }}%）
              </td>
              <td class="row-actions">
                <button
                  v-if="exp.status !== 'active'"
                  type="button"
                  class="btn btn-secondary"
                  :disabled="busy"
                  @click="onStartExperiment(exp)"
                >
                  {{ exp.status === "stopped" ? "重新启动" : "启动" }}
                </button>
                <button
                  v-else
                  type="button"
                  class="btn btn-secondary"
                  :disabled="busy"
                  @click="onStopExperiment(exp)"
                >
                  停止
                </button>
                <button
                  v-if="exp.status !== 'active'"
                  type="button"
                  class="btn btn-secondary btn-danger"
                  :disabled="busy"
                  @click="onDeleteExperiment(exp)"
                >
                  删除
                </button>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-else class="help">暂无实验。</p>
      </section>
    </template>
  </main>
</template>

<style scoped>
.prompts-page {
  max-width: 1040px;
  margin: 0 auto;
  padding: 24px 16px 48px;
}
.page-head h2 {
  font-size: 18px;
  font-weight: 600;
}
.subtitle {
  margin-top: 6px;
  font-size: 13px;
  color: #6b7280;
  line-height: 1.6;
}
.hint {
  padding: 16px 0;
  color: #6b7280;
}
.help {
  font-size: 12px;
  color: #8a919f;
  line-height: 1.5;
}
.muted {
  color: #8a919f;
  font-size: 13px;
}
.label {
  font-size: 13px;
  font-weight: 600;
  color: #374151;
}
.error-bar {
  margin: 12px 0;
  padding: 8px 12px;
  border-radius: 6px;
  background: #fef2f2;
  color: #b91c1c;
  font-size: 13px;
}
.success-bar {
  margin: 12px 0;
  padding: 8px 12px;
  border-radius: 6px;
  background: #f0fdf4;
  color: #15803d;
  font-size: 13px;
}
.agent-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 16px;
}
.agent-tab {
  display: flex;
  flex-direction: column;
  gap: 2px;
  align-items: flex-start;
  padding: 8px 12px;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  background: #fff;
  cursor: pointer;
  min-width: 128px;
}
.agent-tab.active {
  border-color: #3370ff;
  box-shadow: 0 0 0 2px rgba(51, 112, 255, 0.12);
}
.agent-title {
  font-size: 13px;
  font-weight: 600;
  color: #1f2937;
}
.agent-name {
  font-size: 11px;
  color: #8a919f;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.agent-badges {
  display: flex;
  gap: 4px;
  margin-top: 2px;
}
.summary-card {
  margin-top: 16px;
  padding: 14px 16px;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 16px;
}
.summary-card h3 {
  font-size: 15px;
  font-weight: 600;
}
.summary-meta {
  display: flex;
  gap: 24px;
  flex-wrap: wrap;
}
.summary-meta > div {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
}
.panel {
  margin-top: 18px;
  padding: 16px;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.panel-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: baseline;
  gap: 8px;
}
.panel-head h3 {
  font-size: 14px;
  font-weight: 600;
  color: #374151;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.field.small {
  max-width: 100px;
}
.field input,
.field select,
.prompt-textarea {
  padding: 8px 10px;
  border: 1px solid #d0d3d9;
  border-radius: 8px;
  background: #fff;
  color: inherit;
  font-size: 13px;
  font-family: inherit;
  outline: none;
}
.prompt-textarea {
  resize: vertical;
  line-height: 1.5;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.field input:focus,
.field select:focus,
.prompt-textarea:focus {
  border-color: #3370ff;
}
.form-row {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px;
}
.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}
.experiment-form {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
}
.experiment-form .field {
  min-width: 160px;
  flex: 1;
}
.experiment-form .field.small {
  flex: 0 0 90px;
  min-width: 90px;
}
.data-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.data-table th,
.data-table td {
  text-align: left;
  padding: 8px 8px;
  border-bottom: 1px solid #f0f1f3;
  vertical-align: top;
}
.data-table th {
  font-size: 12px;
  color: #6b7280;
  font-weight: 600;
}
.row-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.btn {
  padding: 7px 12px;
  border-radius: 8px;
  font-size: 13px;
  border: 1px solid transparent;
  cursor: pointer;
}
.btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.btn-primary {
  background: #3370ff;
  color: #fff;
}
.btn-secondary {
  background: #fff;
  border-color: #d0d3d9;
  color: #374151;
}
.btn-danger {
  color: #b91c1c;
}
.badge {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  background: #f3f4f6;
  color: #374151;
}
.badge-published,
.badge-active {
  background: #eaf2ff;
  color: #1d4ed8;
}
.badge-archived,
.badge-stopped,
.badge-muted {
  background: #f3f4f6;
  color: #6b7280;
}
.badge-draft {
  background: #fff7ed;
  color: #b45309;
}
</style>
