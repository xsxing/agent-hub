<script setup>
// 模型配置（管理员）：全局一份，测试连接从供应商拉取模型列表，保存后即时生效。
// - Key 只写不读：输入框不回填，占位显示脱敏值；留空保存 = 沿用旧 Key。
// - "测试连接并拉取模型"要求先填 Key（符合"填了 Key 才能拉取"的约定）。
// - 拉到的模型列表写入 Pinia，供聊天/简历页的会话级切换控件使用。
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import { useAuthStore } from "../stores/auth";
import { useModelStore } from "../stores/model";
import { getAdminModelConfig, saveAdminModelConfig, testModelConnection } from "../api/model";
import { ApiError } from "../api";

const router = useRouter();
const auth = useAuthStore();
const modelStore = useModelStore();

const loading = ref(true);
const testing = ref(false);
const saving = ref(false);
const errorMessage = ref("");
const successMessage = ref("");

const baseUrl = ref("");
const apiKey = ref("");
const model = ref("");
const effort = ref("");
const savedContextWindow = ref(null); // 已保存配置里的自动上下文窗口
const savedModel = ref(""); // 保存时对应的模型，避免把旧模型的窗口带到新模型
const maskedKey = ref("");
const provider = ref("custom"); // 当前下拉选择
const savedProvider = ref("custom"); // 已保存的供应商，用于判断是否换了供应商

function msg(error, fallback) {
  return error instanceof ApiError ? error.message : fallback;
}

const selectedPreset = computed(() =>
  modelStore.providers.find((preset) => preset.id === provider.value)
);
/** 预设供应商的地址由系统提供，不允许手改；自定义可编辑 */
const baseUrlReadonly = computed(() => provider.value !== "custom");
/** GLM 等预设不支持 reasoning_effort：隐藏思考等级 */
const supportsEffort = computed(() =>
  selectedPreset.value ? selectedPreset.value.supports_effort : true
);
/** 换了供应商后旧 Key 很可能无效，需要重新填写 */
const providerChanged = computed(() => provider.value !== savedProvider.value);

/** Key 输入框占位：已保存时显示脱敏值；换供应商时提示重填 */
const apiKeyPlaceholder = computed(() => {
  if (providerChanged.value) return "更换供应商后请重新填写 API Key";
  return maskedKey.value ? `已保存：${maskedKey.value}（留空保持不变）` : "请输入 API Key";
});

/** 模型下拉选项：优先用已拉取的列表，并保证当前值在选项中 */
const modelOptions = computed(() => {
  const options = modelStore.modelChoices.map((m) => ({
    id: m.id,
    label: m.name && m.name !== m.id ? `${m.name}（${m.id}）` : m.id,
  }));
  if (model.value && !options.some((o) => o.id === model.value)) {
    options.unshift({ id: model.value, label: model.value });
  }
  return options;
});

/** 上下文窗口：优先用当前模型从 /models 自动解析的值，其次用同模型已保存值 */
const selectedContextWindow = computed(() => {
  const fromModel = modelStore.contextWindowFor(model.value);
  if (fromModel) return fromModel;
  if (savedModel.value && savedModel.value === model.value && savedContextWindow.value) {
    return savedContextWindow.value;
  }
  return null;
});

const contextWindowLabel = computed(() => {
  const value = selectedContextWindow.value;
  return value
    ? `${value.toLocaleString()} tokens（自动获取）`
    : "自动获取（供应商未提供，使用预设/默认）";
});

/** 思考等级单选：模型声明的等级优先，缺省固定三档；当前值必须在选项中 */
const effortChoices = computed(() => {
  const declared = modelStore.effortLevelsFor(model.value);
  const values = declared.includes(effort.value) || !effort.value
    ? declared
    : [...declared, effort.value];
  return [{ value: "", label: "默认" }, ...values.map((v) => ({ value: v, label: v }))];
});

async function loadOptions() {
  try {
    await modelStore.loadOptions();
  } catch {
    // 选项加载失败不阻塞表单；保存后还会再刷新
  }
}

async function loadConfig() {
  try {
    const cfg = await getAdminModelConfig();
    provider.value = cfg.provider || "custom";
    savedProvider.value = provider.value;
    baseUrl.value = cfg.base_url || "";
    model.value = cfg.model || "";
    effort.value = cfg.reasoning_effort || "";
    savedModel.value = cfg.model || "";
    savedContextWindow.value =
      Number.isInteger(cfg.context_window) && cfg.context_window > 0
        ? cfg.context_window
        : null;
    maskedKey.value = cfg.api_key_masked || "";
  } catch (error) {
    errorMessage.value = msg(error, "加载模型配置失败");
  }
}

/** 切换供应商：地址自动带出/恢复可编辑，清掉上一个供应商的模型列表 */
function onProviderChange() {
  const preset = modelStore.providers.find((item) => item.id === provider.value);
  model.value = "";
  modelStore.setPulledModels([]);
  errorMessage.value = "";
  successMessage.value = "";
  if (preset && preset.id !== "custom") {
    baseUrl.value = preset.base_url;
  }
  if (preset && preset.supports_effort === false) {
    effort.value = "";
  }
}

async function onTest() {
  errorMessage.value = "";
  successMessage.value = "";
  if (!baseUrl.value.trim()) {
    errorMessage.value = "请先填写 Base URL";
    return;
  }
  if (!apiKey.value.trim()) {
    errorMessage.value = "请先填写 API Key";
    return;
  }
  testing.value = true;
  try {
    const data = await testModelConnection({
      baseUrl: baseUrl.value.trim(),
      apiKey: apiKey.value.trim(),
      provider: provider.value,
    });
    const models = data && Array.isArray(data.models) ? data.models : [];
    modelStore.setPulledModels(models);
    if (models.length && !models.some((m) => m.id === model.value)) {
      model.value = models[0].id;
    }
    if (data && data.source === "preset") {
      successMessage.value = `连接成功（供应商未提供模型列表，已使用内置清单，共 ${models.length} 个）`;
    } else {
      successMessage.value = models.length
        ? `连接成功，拉取到 ${models.length} 个模型`
        : "连接成功，但供应商未返回模型";
    }
  } catch (error) {
    errorMessage.value = msg(error, "测试连接失败");
  } finally {
    testing.value = false;
  }
}

async function onSave() {
  errorMessage.value = "";
  successMessage.value = "";
  const url = baseUrl.value.trim();
  const selected = model.value.trim();
  if (!url) {
    errorMessage.value = "请填写 Base URL";
    return;
  }
  if (!selected) {
    errorMessage.value = "请选择模型（先测试连接拉取模型列表）";
    return;
  }
  if (providerChanged.value && !apiKey.value.trim()) {
    errorMessage.value = "更换供应商后请重新填写 API Key";
    return;
  }
  saving.value = true;
  try {
    const payload = {
      provider: provider.value,
      base_url: url,
      model: selected,
      reasoning_effort: supportsEffort.value ? effort.value || null : null,
      context_window: selectedContextWindow.value,
    };
    if (apiKey.value.trim()) payload.api_key = apiKey.value.trim();
    const cfg = await saveAdminModelConfig(payload);
    apiKey.value = "";
    provider.value = cfg.provider || "custom";
    savedProvider.value = provider.value;
    baseUrl.value = cfg.base_url || "";
    model.value = cfg.model || "";
    effort.value = cfg.reasoning_effort || "";
    savedModel.value = cfg.model || model.value;
    savedContextWindow.value =
      Number.isInteger(cfg.context_window) && cfg.context_window > 0
        ? cfg.context_window
        : selectedContextWindow.value;
    maskedKey.value = cfg.api_key_masked || "";
    await loadOptions();
    successMessage.value = "已保存，配置即时生效";
  } catch (error) {
    errorMessage.value = msg(error, "保存失败");
  } finally {
    saving.value = false;
  }
}

onMounted(async () => {
  if (auth.user && auth.user.role !== "admin") {
    router.replace("/agents/chat");
    return;
  }
  await Promise.all([modelStore.loadProviders(), loadConfig(), loadOptions()]);
  loading.value = false;
});
</script>

<template>
  <main class="settings-page">
    <header class="page-head">
      <h2>模型配置</h2>
      <p class="subtitle">
        全局一份，保存后所有用户与新建会话立即使用；会话内可在聊天/简历页单独切换模型与思考等级。
      </p>
    </header>

    <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>
    <div v-if="successMessage" class="success-bar" role="status">{{ successMessage }}</div>
    <div v-if="loading" class="hint">加载中…</div>

    <form v-else class="config-form" @submit.prevent="onSave">
      <label class="field">
        <span class="label">供应商</span>
        <select v-model="provider" @change="onProviderChange">
          <option v-for="preset in modelStore.providers" :key="preset.id" :value="preset.id">
            {{ preset.name }}
          </option>
        </select>
        <span class="help">选 DeepSeek / GLM 会自动带出地址；自定义可填任意 OpenAI 兼容地址。</span>
      </label>

      <label class="field">
        <span class="label">Base URL</span>
        <input
          v-model="baseUrl"
          type="url"
          placeholder="https://api.deepseek.com"
          autocomplete="off"
          :readonly="baseUrlReadonly"
          :class="{ readonly: baseUrlReadonly }"
          required
        />
        <span v-if="baseUrlReadonly" class="help">预设供应商的地址由系统提供，不可编辑。</span>
        <span v-else class="help">OpenAI 兼容协议的根地址；测试连接与调用会请求该地址下的 /models。</span>
      </label>

      <label class="field">
        <span class="label">API Key</span>
        <input
          v-model="apiKey"
          type="password"
          autocomplete="new-password"
          :placeholder="apiKeyPlaceholder"
        />
        <span v-if="providerChanged" class="help warn">
          更换供应商后请重新填写 API Key（旧 Key 通常对新供应商无效）。
        </span>
        <span v-else class="help">仅加密写入、接口不回传明文；留空保存表示沿用已保存的 Key。</span>
      </label>

      <label class="field">
        <span class="label">模型</span>
        <select v-model="model" required>
          <option v-if="!modelOptions.length" value="" disabled>请先测试连接拉取模型</option>
          <option v-for="option in modelOptions" :key="option.id" :value="option.id">
            {{ option.label }}
          </option>
        </select>
      </label>

      <div class="field">
        <span class="label">上下文窗口</span>
        <div class="auto-value">{{ contextWindowLabel }}</div>
        <span class="help">
          由供应商 /models 自动获取；取不到时按模型/供应商预设兜底，无需手动填写。
        </span>
      </div>

      <fieldset v-if="supportsEffort" class="field effort">
        <legend class="label">思考等级</legend>
        <label v-for="choice in effortChoices" :key="choice.value" class="radio">
          <input v-model="effort" type="radio" :value="choice.value" />
          <span>{{ choice.label }}</span>
        </label>
      </fieldset>

      <div class="actions">
        <button
          type="button"
          class="btn btn-secondary"
          :disabled="testing || !apiKey.trim()"
          :title="!apiKey.trim() ? (providerChanged ? '更换供应商后请重新填写 API Key' : '请先填写 API Key') : ''"
          @click="onTest"
        >
          {{ testing ? "测试中…" : "测试连接并拉取模型" }}
        </button>
        <button type="submit" class="btn btn-primary" :disabled="saving">
          {{ saving ? "保存中…" : "保存配置" }}
        </button>
      </div>
    </form>
  </main>
</template>

<style scoped>
.settings-page {
  max-width: 640px;
  margin: 0 auto;
  padding: 24px 16px;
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

.config-form {
  margin-top: 18px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  border: none;
  margin: 0;
  padding: 0;
}

.label {
  font-size: 13px;
  font-weight: 600;
  color: #374151;
}

.field input[type="url"],
.field input[type="password"],
.field input[type="number"],
.field select {
  padding: 8px 10px;
  border: 1px solid #d0d3d9;
  border-radius: 8px;
  background: #fff;
  color: inherit;
  font-size: 14px;
  outline: none;
}

.field input:focus,
.field select:focus {
  border-color: #3370ff;
}

.field input[type="url"].readonly {
  background: #f5f6f8;
  color: #6b7280;
  cursor: not-allowed;
}

.help.warn {
  color: #b45309;
}

.auto-value {
  padding: 9px 11px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface-muted);
  color: var(--text-secondary);
  font-size: 13px;
}

.help {
  font-size: 12px;
  color: #8a919f;
  line-height: 1.5;
}

.effort {
  flex-direction: row;
  flex-wrap: wrap;
  align-items: center;
  gap: 14px;
}

.effort .label {
  width: 100%;
}

.radio {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 14px;
  color: #374151;
}

.actions {
  display: flex;
  gap: 10px;
  margin-top: 4px;
}

.hint {
  padding: 16px 0;
  color: #6b7280;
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
</style>
