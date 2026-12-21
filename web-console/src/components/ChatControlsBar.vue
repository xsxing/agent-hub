<script setup>
// 对话页共用控制条：模型/思考、技能、知识库、联网搜索、搜索源与历史入口。
// 单行 nowrap + 横向滚动；主功能全部常驻，不用「更多」菜单收纳。
import { computed, ref, watch } from "vue";
import SessionModelControls from "./SessionModelControls.vue";
import SkillPicker from "./SkillPicker.vue";
import KnowledgePicker from "./KnowledgePicker.vue";
import WebSearchToggle from "./WebSearchToggle.vue";
import WebSearchProviderSelect from "./WebSearchProviderSelect.vue";
import SessionActions from "./SessionActions.vue";

const props = defineProps({
  kind: { type: String, required: true },
  agent: { type: String, default: "" },
  sessionId: { type: String, default: "" },
  disabled: { type: Boolean, default: false },
  skills: { type: Array, default: () => [] },
  selectedSkillIds: { type: Array, default: () => [] },
  skillError: { type: String, default: "" },
  knowledgeBases: { type: Array, default: () => [] },
  selectedKbIds: { type: Array, default: () => [] },
  kbError: { type: String, default: "" },
  webSearchEnabled: { type: Boolean, default: false },
  webSearch: { type: Boolean, default: false },
  webSearchSaving: { type: Boolean, default: false },
  webSearchError: { type: String, default: "" },
  webSearchProviders: { type: Array, default: () => [] },
  webSearchProvider: { type: String, default: "" },
  webSearchDefaultProvider: { type: String, default: "" },
  webSearchProviderSaving: { type: Boolean, default: false },
  webSearchProviderError: { type: String, default: "" },
  skillsEnabled: { type: Boolean, default: false },
  knowledgeEnabled: { type: Boolean, default: false },
});

const emit = defineEmits([
  "update:selectedSkillIds",
  "update:selectedKbIds",
  "update:webSearch",
  "update:webSearchProvider",
  "open-history",
]);

const providerOpen = ref(false);

const hasPickers = computed(
  () => props.skillsEnabled || props.knowledgeEnabled || props.webSearchEnabled
);

const multipleProviders = computed(
  () =>
    props.webSearchEnabled &&
    Array.isArray(props.webSearchProviders) &&
    props.webSearchProviders.length > 1
);

// 禁用或搜索源不再可选时收起 popover，避免留下无法操作的面板
watch(
  () => [props.disabled, multipleProviders.value],
  ([disabled, multiple]) => {
    if (disabled || !multiple) providerOpen.value = false;
  }
);
</script>

<template>
  <div class="controls-bar" role="toolbar" aria-label="对话控制">
    <div class="controls-scroll">
      <div class="controls-group model-group">
        <SessionModelControls
          :kind="kind"
          :agent="agent"
          :session-id="sessionId"
          :disabled="disabled"
        />
      </div>

      <div v-if="hasPickers" class="controls-group picker-group">
      <SkillPicker
        v-if="skillsEnabled"
        :model-value="selectedSkillIds"
        :skills="skills"
        :disabled="disabled"
        :error="skillError"
        @update:model-value="emit('update:selectedSkillIds', $event)"
      />
      <KnowledgePicker
        v-if="knowledgeEnabled"
        :model-value="selectedKbIds"
        :knowledge-bases="knowledgeBases"
        :disabled="disabled"
        :error="kbError"
        @update:model-value="emit('update:selectedKbIds', $event)"
      />
      <div v-if="webSearchEnabled" class="web-search-cluster">
        <WebSearchToggle
          :model-value="webSearch"
          :disabled="disabled"
          :saving="webSearchSaving"
          :hint="webSearchError"
          @update:model-value="emit('update:webSearch', $event)"
        />
        <button
          v-if="multipleProviders"
          type="button"
          class="search-source-btn"
          aria-label="选择搜索源"
          title="选择搜索源"
          aria-haspopup="true"
          :aria-expanded="providerOpen"
          @click="providerOpen = !providerOpen"
        >
          ▾
        </button>
        <div v-if="providerOpen" class="provider-popover">
          <WebSearchProviderSelect
            :model-value="webSearchProvider"
            :providers="webSearchProviders"
            :default-provider="webSearchDefaultProvider"
            :disabled="disabled"
            :saving="webSearchProviderSaving"
            :hint="webSearchProviderError"
            @update:model-value="emit('update:webSearchProvider', $event)"
          />
        </div>
      </div>
    </div>
    </div>

    <SessionActions
      :agent="agent"
      :session-id="sessionId"
      :disabled="disabled"
    />

    <button
      type="button"
      class="history-btn"
      title="历史 / 回退"
      aria-label="历史 / 回退"
      @click="emit('open-history')"
    >
      历史
    </button>
  </div>
</template>

<style scoped>
.controls-bar {
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.controls-scroll {
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  gap: 8px;
  flex: 1 1 auto;
  min-width: 0;
  overflow-x: auto;
  padding-bottom: 2px;
}

/* 打开 popover 时允许溢出，避免横向滚动容器把面板裁掉 */
.controls-scroll:has(.skill-popover),
.controls-scroll:has(.provider-popover) {
  overflow-x: visible;
}

.controls-group {
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  gap: 8px;
  flex: 0 0 auto;
}

/* 模型组有内容时才画分隔线，未配置模型时不留下空线 */
.controls-group.model-group:has(.session-model-controls) + .controls-group {
  padding-left: 8px;
  border-left: 1px solid var(--border);
}

.web-search-cluster {
  position: relative;
  display: flex;
  align-items: center;
  gap: 4px;
  flex: 0 0 auto;
}

.search-source-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 30px;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text-secondary);
  font-size: 12px;
  line-height: 1;
  cursor: pointer;
}

.search-source-btn:hover {
  color: var(--brand-600);
  border-color: var(--brand-200);
  background: var(--brand-50);
}

.provider-popover {
  position: absolute;
  right: 0;
  top: calc(100% + 6px);
  z-index: 20;
  padding: 8px;
  border: 1px solid var(--border-strong);
  border-radius: 10px;
  background: var(--surface);
  box-shadow: var(--shadow);
}

.history-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: 0 0 auto;
  min-height: 30px;
  padding: 0 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text-secondary);
  font-size: 12.5px;
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
}

.history-btn:hover {
  color: var(--brand-600);
  border-color: var(--brand-200);
  background: var(--brand-50);
}

/* 统一压到约 30px 高，并保持圆角一致 */
.controls-bar :deep(.session-model-controls) {
  flex-wrap: nowrap;
  font-size: 12px;
}

.controls-bar :deep(.session-model-controls .control select) {
  height: 30px;
  max-width: 110px;
  padding: 0 6px;
  border-radius: 8px;
}

.controls-bar :deep(.session-model-controls .control:nth-child(2) select) {
  max-width: 90px;
}

.controls-bar :deep(.skill-control > .btn) {
  height: 30px;
  min-height: 30px;
  padding: 0 10px;
  border-radius: 8px;
  font-size: 12.5px;
}

.controls-bar :deep(.web-search-control) {
  height: 30px;
  padding: 0 10px;
  border-radius: 8px;
  font-size: 12.5px;
}
</style>
