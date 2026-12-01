<script setup>
// 会话重命名弹窗（design.md D6，task 5.2）：
// 预填当前标题，保存时 PATCH /api/agents/{name}/chat/{sid}/title。
// 标题按纯文本处理，长度 1..80 字符；成功后由父组件通过 store 更新侧栏。
import { computed, ref, watch } from "vue";

const props = defineProps({
  open: { type: Boolean, default: false },
  session: { type: Object, default: null },
  busy: { type: Boolean, default: false },
  error: { type: String, default: "" },
});

const emit = defineEmits(["close", "confirm"]);

const draft = ref("");

const trimmed = computed(() => draft.value.trim());
const length = computed(() => trimmed.value.length);
const canSave = computed(
  () => !props.busy && Boolean(props.session) && length.value >= 1 && length.value <= 80
);

watch(
  () => [props.open, props.session && props.session.sessionId],
  ([open]) => {
    if (!open) return;
    draft.value = (props.session && props.session.title) || "";
  }
);

function submit() {
  if (!canSave.value) return;
  emit("confirm", trimmed.value);
}
</script>

<template>
  <template v-if="open && session">
    <div class="dlg-backdrop" @click="emit('close')"></div>
    <div class="dlg" role="dialog" aria-modal="true" aria-label="重命名会话">
      <header class="dlg-head">
        <h3>重命名会话</h3>
        <button type="button" class="link-btn" @click="emit('close')">关闭</button>
      </header>

      <div class="dlg-body">
        <label class="field">
          <span>会话标题</span>
          <input
            v-model="draft"
            type="text"
            maxlength="80"
            placeholder="输入会话标题"
            :disabled="busy"
            autocomplete="off"
            @keydown.enter.prevent="submit"
          />
        </label>
        <p class="hint">
          <span>{{ length }} / 80</span>
          <span>标题将以纯文本展示，首尾空白会被去除。</span>
        </p>

        <div v-if="error" class="error-bar" role="alert">{{ error }}</div>
      </div>

      <footer class="dlg-foot">
        <button
          type="button"
          class="btn btn-secondary"
          :disabled="busy"
          @click="emit('close')"
        >
          取消
        </button>
        <button
          type="button"
          class="btn btn-primary"
          :disabled="!canSave"
          @click="submit"
        >
          {{ busy ? "保存中…" : "保存" }}
        </button>
      </footer>
    </div>
  </template>
</template>

<style scoped>
.dlg-backdrop {
  position: fixed;
  inset: 0;
  z-index: 55;
  background: rgba(15, 23, 42, 0.45);
  backdrop-filter: blur(4px);
}

.dlg {
  position: fixed;
  top: 50%;
  left: 50%;
  z-index: 56;
  width: 440px;
  max-width: calc(100vw - 32px);
  transform: translate(-50%, -50%);
  display: flex;
  flex-direction: column;
  border-radius: var(--radius-lg, 16px);
  background: var(--surface, #fff);
  box-shadow: var(--shadow-lg, 0 20px 50px rgba(15, 23, 42, 0.14));
}

.dlg-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 18px 20px;
  border-bottom: 1px solid var(--border, #e5e7eb);
}

.dlg-head h3 {
  font-size: 16px;
  font-weight: 700;
}

.dlg-body {
  padding: 18px 20px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  color: var(--text-secondary, #5b6472);
  font-size: 12px;
}

.field input {
  height: 42px;
  padding: 0 12px;
  border: 1px solid var(--border-strong, #d0d3d9);
  border-radius: 10px;
  background: var(--surface, #fff);
  color: var(--text, #111827);
  font-size: 14px;
  outline: none;
  transition:
    border-color 0.15s ease,
    box-shadow 0.15s ease;
}

.field input:focus {
  border-color: var(--brand-500, #3370ff);
  box-shadow: 0 0 0 3px var(--brand-100, #dbe8ff);
}

.field input:disabled {
  opacity: 0.65;
  cursor: not-allowed;
}

.hint {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  margin: 8px 0 0;
  color: var(--text-muted, #8a919f);
  font-size: 11.5px;
}

.error-bar {
  margin-top: 12px;
  padding: 7px 10px;
  border: 1px solid var(--danger-border, #fecaca);
  border-radius: 10px;
  background: var(--danger-soft, #fdf0f1);
  color: #b42318;
  font-size: 12px;
}

.dlg-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 14px 20px;
  border-top: 1px solid var(--border, #e5e7eb);
  border-radius: 0 0 var(--radius-lg, 16px) var(--radius-lg, 16px);
  background: var(--surface-muted, #f9fafc);
}

.link-btn {
  border: none;
  background: none;
  color: var(--text-secondary, #5b6472);
  font-size: 12px;
  padding: 0;
}

.link-btn:hover {
  color: var(--brand-600, #3370ff);
}
</style>
