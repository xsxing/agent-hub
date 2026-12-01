<script setup>
// 移动会话（design.md D3/D8，task 5.2 的移动入口）：
// 选择目标工作区后 PATCH 会话归属；成功由父组件的 store 动作刷新侧栏。
import { computed, ref, watch } from "vue";

const props = defineProps({
  open: { type: Boolean, default: false },
  session: { type: Object, default: null },
  workspaces: { type: Array, default: () => [] },
  currentWorkspaceId: { type: String, default: "" },
  busy: { type: Boolean, default: false },
  error: { type: String, default: "" },
});

const emit = defineEmits(["close", "confirm"]);

const targetId = ref("");

const sourceWorkspaceId = computed(() => {
  if (!props.session) return props.currentWorkspaceId;
  return props.session.workspaceId || props.currentWorkspaceId;
});

const targets = computed(() =>
  props.workspaces.filter((item) => item.id !== sourceWorkspaceId.value)
);

const canConfirm = computed(
  () => Boolean(targetId.value) && !props.busy
);

watch(
  () => [props.open, props.session && props.session.sessionId],
  ([open]) => {
    if (!open) return;
    const first = targets.value.find((item) => item.id !== sourceWorkspaceId.value);
    targetId.value = first ? first.id : "";
  }
);

function confirm() {
  if (!canConfirm.value) return;
  emit("confirm", targetId.value);
}
</script>

<template>
  <template v-if="open && session">
    <div class="dlg-backdrop" @click="emit('close')"></div>
    <div class="dlg" role="dialog" aria-modal="true" aria-label="移动会话">
      <header class="dlg-head">
        <h3>移动会话</h3>
        <button type="button" class="link-btn" @click="emit('close')">关闭</button>
      </header>

      <div class="dlg-body">
        <p class="session-title">「{{ session.title }}」</p>
        <p class="hint">
          选择目标工作区。移动后该会话会从当前工作区消失，并出现在目标工作区。
        </p>

        <label v-if="targets.length" class="field">
          <span>目标工作区</span>
          <select v-model="targetId" :disabled="busy">
            <option v-for="item in targets" :key="item.id" :value="item.id">
              {{ item.name }}{{ item.isDefault ? "（默认）" : "" }}
            </option>
          </select>
        </label>
        <p v-else class="empty">
          没有其他工作区，请先在侧栏新建一个工作区。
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
          :disabled="!canConfirm"
          @click="confirm"
        >
          {{ busy ? "移动中…" : "移动" }}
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
  background: rgba(15, 23, 42, 0.4);
}

.dlg {
  position: fixed;
  top: 50%;
  left: 50%;
  z-index: 56;
  width: 420px;
  max-width: calc(100vw - 32px);
  transform: translate(-50%, -50%);
  display: flex;
  flex-direction: column;
  border-radius: 12px;
  background: #fff;
  box-shadow: 0 16px 48px rgba(15, 23, 42, 0.24);
}

.dlg-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 16px;
  border-bottom: 1px solid #e5e7eb;
}

.dlg-head h3 {
  font-size: 15px;
  font-weight: 600;
}

.dlg-body {
  padding: 14px 16px;
}

.session-title {
  margin: 0 0 4px;
  font-size: 14px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.hint {
  margin: 0 0 12px;
  color: #8a919f;
  font-size: 12px;
  line-height: 1.5;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12px;
  color: #5b6472;
}

.field select {
  padding: 7px 10px;
  border: 1px solid #d0d3d9;
  border-radius: 6px;
  background: #fff;
  font-size: 13px;
  outline: none;
}

.field select:focus {
  border-color: #3370ff;
}

.empty {
  margin: 0;
  color: #8a919f;
  font-size: 13px;
}

.error-bar {
  margin-top: 10px;
  padding: 7px 10px;
  border: 1px solid #f5c2c7;
  border-radius: 6px;
  background: #fdf0f1;
  color: #b42318;
  font-size: 12px;
}

.dlg-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 16px;
  border-top: 1px solid #e5e7eb;
}

.link-btn {
  border: none;
  background: none;
  color: #5b6472;
  font-size: 12px;
  padding: 0;
}

.link-btn:hover {
  color: #3370ff;
}

/* ---------- 视觉刷新 ---------- */
.dlg-backdrop {
  background: rgba(15, 23, 42, 0.45);
  backdrop-filter: blur(4px);
}

.dlg {
  border-radius: 20px;
  box-shadow: var(--shadow-lg);
}

.dlg-head {
  padding: 18px 20px;
  border-bottom: 1px solid var(--border);
}

.dlg-head h3 {
  font-size: 16px;
  font-weight: 700;
}

.dlg-body {
  padding: 18px 20px;
}

.dlg-foot {
  padding: 14px 20px;
  border-top: 1px solid var(--border);
  border-radius: 0 0 20px 20px;
  background: var(--surface-muted);
}

.field select {
  height: 42px;
  border-radius: 10px;
}

.field select:focus {
  border-color: var(--brand-500);
  box-shadow: 0 0 0 3px var(--brand-100);
}
</style>
