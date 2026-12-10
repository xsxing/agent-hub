<script setup>
// 会话级模型 / 思考等级切换控件（聊天页与简历页共用）。
//
// - 只有全局配置已保存（/api/model-config/options 的 configured=true）才显示；
//   未配置时隐藏，避免给用户一个点了没用的控件。
// - 选中值的语义：空 = 用全局；非空 = 写入该会话的覆盖（PATCH 会话 model-config）。
// - 没有会话（尚未发第一条消息）时控件禁用并显示"全局"：覆盖必须挂在会话上。
// - "新建会话"把 sessionId 清空 → watch 重置为全局显示；新会话自然不带覆盖。
import { computed, onMounted, ref, watch } from "vue";
import { useModelStore } from "../stores/model";
import { getSessionModelConfig, patchSessionModelConfig } from "../api/model";
import { ApiError } from "../api";

const props = defineProps({
  kind: { type: String, required: true }, // "chat" | "resume" | "agent"
  agent: { type: String, default: "" }, // 通用 agent 名称；为空时用旧端点
  sessionId: { type: String, default: "" },
  disabled: { type: Boolean, default: false },
});

const store = useModelStore();

const model = ref("");
const effort = ref("");
const saving = ref(false);
const errorMessage = ref("");
// 最近一次与服务端一致的值：PATCH 失败时回滚到这里
const lastSaved = ref({ model: "", effort: "" });

const visible = computed(() => store.configured);

const modelOptions = computed(() => {
  const options = store.modelChoices.map((m) => ({
    id: m.id,
    label: m.name && m.name !== m.id ? `${m.name}（${m.id}）` : m.id,
  }));
  if (model.value && !options.some((o) => o.id === model.value)) {
    options.unshift({ id: model.value, label: model.value });
  }
  return options;
});

const globalModelLabel = computed(() => store.globalModel || "默认");
const globalEffortLabel = computed(() =>
  store.globalEffort ? `默认（全局 ${store.globalEffort}）` : "默认（模型默认）"
);

/** 思考等级：优先按所选模型声明的等级，并保证当前值在选项中 */
const effortLevels = computed(() => {
  const levels = store.effortLevelsFor(model.value || store.globalModel);
  if (effort.value && !levels.includes(effort.value)) {
    return [...levels, effort.value];
  }
  return levels;
});

const locked = computed(() => !props.sessionId || props.disabled || saving.value);
const lockedHint = computed(() =>
  !props.sessionId ? "发送第一条消息后可切换（新会话使用全局配置）" : ""
);

function setState(data) {
  model.value = (data && data.model_override) || "";
  effort.value = (data && data.reasoning_effort_override) || "";
  lastSaved.value = { model: model.value, effort: effort.value };
}

/** 按当前 sessionId 拉取覆盖；404/网络失败按"无覆盖"处理，不阻塞页面 */
async function syncFromServer() {
  errorMessage.value = "";
  if (!props.sessionId) {
    setState(null);
    return;
  }
  const sid = props.sessionId;
  try {
    const data = await getSessionModelConfig(props.kind, sid, props.agent);
    if (props.sessionId !== sid) return;
    setState(data);
  } catch {
    if (props.sessionId !== sid) return;
    setState(null);
  }
}

watch(() => props.sessionId, syncFromServer, { immediate: true });

// 全局供应商不支持思考等级（如 GLM）时，把本地值清掉，避免切换回支持时带出旧值
watch(
  () => store.supportsEffort,
  (supported) => {
    if (!supported) effort.value = "";
  }
);

onMounted(async () => {
  if (!store.loaded) {
    try {
      await store.loadOptions();
    } catch {
      // 选项加载失败：控件保持隐藏
    }
  }
});

/** 把当前选择 PATCH 到会话；失败回滚显示并给出内联错误 */
async function apply() {
  const sid = props.sessionId;
  if (!sid) return;
  const previous = lastSaved.value;
  saving.value = true;
  errorMessage.value = "";
  try {
    const data = await patchSessionModelConfig(props.kind, sid, {
      model: model.value,
      // 不支持思考等级的供应商：显式清空，避免把旧覆盖带给 GLM
      reasoningEffort: store.supportsEffort ? effort.value : "",
    }, props.agent);
    if (props.sessionId !== sid) return;
    setState(data);
  } catch (error) {
    if (props.sessionId !== sid) return;
    model.value = previous.model;
    effort.value = previous.effort;
    errorMessage.value = error instanceof ApiError ? error.message : "保存会话模型失败";
  } finally {
    saving.value = false;
  }
}

function onModelSelect(event) {
  model.value = event.target.value;
  // 新模型可能不支持当前思考等级：不在声明列表里就回到"默认"
  if (effort.value && !store.effortLevelsFor(model.value || store.globalModel).includes(effort.value)) {
    effort.value = "";
  }
  apply();
}

function onEffortSelect(event) {
  effort.value = event.target.value;
  apply();
}
</script>

<template>
  <div v-if="visible" class="session-model-controls" role="group" aria-label="会话模型配置">
    <label class="control">
      <span class="control-label">模型</span>
      <select
        :value="model"
        :disabled="locked"
        :title="lockedHint || `全局模型：${globalModelLabel}`"
        @change="onModelSelect"
      >
        <option value="">全局</option>
        <option v-for="option in modelOptions" :key="option.id" :value="option.id">
          {{ option.label }}
        </option>
      </select>
    </label>
    <label v-if="store.supportsEffort" class="control">
      <span class="control-label">思考</span>
      <select
        :value="effort"
        :disabled="locked"
        :title="lockedHint || globalEffortLabel"
        @change="onEffortSelect"
      >
        <option value="">默认</option>
        <option v-for="level in effortLevels" :key="level" :value="level">{{ level }}</option>
      </select>
    </label>
    <span v-if="saving" class="control-status">保存中…</span>
    <span v-if="errorMessage" class="control-error" role="alert">{{ errorMessage }}</span>
  </div>
</template>

<style scoped>
.session-model-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 12px;
}

.control {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.control-label {
  color: #8a919f;
  white-space: nowrap;
}

.control select {
  max-width: 160px;
  padding: 3px 6px;
  border: 1px solid #d0d3d9;
  border-radius: 6px;
  background: #fff;
  color: #374151;
  font-size: 12px;
  outline: none;
}

.control select:focus {
  border-color: #3370ff;
}

.control select:disabled {
  opacity: 0.65;
  cursor: not-allowed;
}

.control-status {
  color: #8a919f;
}

.control-error {
  color: #b42318;
}
</style>
