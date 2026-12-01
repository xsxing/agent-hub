<script setup>
// 删除工作区确认（design.md D6/D8，task 5.4）：
// - 展示将删除的会话数 / 文件数
// - 必须输入工作区名称才能启用删除
// - 默认工作区不提供可用删除入口，并说明原因
// - 有会话时提供“先移动会话”入口（逐条移动到其他工作区）
import { computed, ref, watch } from "vue";

const props = defineProps({
  open: { type: Boolean, default: false },
  workspace: { type: Object, default: null },
  sessions: { type: Array, default: () => [] },
  busy: { type: Boolean, default: false },
  error: { type: String, default: "" },
});

const emit = defineEmits(["close", "confirm", "move-session"]);

const typedName = ref("");

const isDefault = computed(
  () => Boolean(props.workspace && props.workspace.isDefault)
);

const sessionCount = computed(() => {
  if (!props.workspace) return null;
  // 当前工作区会话列表是弹窗打开时最即时的数据；workspace.sessionCount
  // 来自列表接口，可能早于本页新建的会话，不能优先使用。
  if (Array.isArray(props.sessions) && props.sessions.length > 0) {
    return props.sessions.length;
  }
  if (
    props.workspace.sessionCount !== null &&
    props.workspace.sessionCount !== undefined
  ) {
    return props.workspace.sessionCount;
  }
  return props.sessions.length;
});

const fileCount = computed(() => {
  if (!props.workspace) return null;
  return props.workspace.fileCount === null ||
    props.workspace.fileCount === undefined
    ? null
    : props.workspace.fileCount;
});

const countLabel = computed(() => {
  const sessions =
    sessionCount.value === null ? "—" : String(sessionCount.value);
  const files = fileCount.value === null ? "—" : String(fileCount.value);
  return `将永久删除 ${sessions} 个会话、${files} 个文件及其内容，且无法恢复。`;
});

const nameMatches = computed(() => {
  if (!props.workspace) return false;
  return (
    typedName.value.trim() === String(props.workspace.name || "").trim() &&
    typedName.value.trim().length > 0
  );
});

const canDelete = computed(
  () => Boolean(props.workspace) && !isDefault.value && nameMatches.value && !props.busy
);

watch(
  () => [props.open, props.workspace && props.workspace.id],
  () => {
    typedName.value = "";
  }
);

function submit() {
  if (!canDelete.value) return;
  emit("confirm", typedName.value.trim());
}
</script>

<template>
  <template v-if="open && workspace">
    <div class="dlg-backdrop" @click="emit('close')"></div>
    <div class="dlg" role="dialog" aria-modal="true" aria-label="删除工作区">
      <header class="dlg-head">
        <h3>删除工作区</h3>
        <button type="button" class="link-btn" @click="emit('close')">关闭</button>
      </header>

      <div class="dlg-body">
        <p class="warn">
          即将删除工作区 <strong>「{{ workspace.name }}」</strong>。
          {{ countLabel }}
        </p>

        <div v-if="isDefault" class="notice" role="alert">
          默认工作区不能删除。请新建或选择其他工作区。
        </div>

        <template v-else>
          <div v-if="sessions.length" class="move-block">
            <p class="move-title">
              该工作区仍有 {{ sessions.length }} 个会话，可以先移动到其他工作区再删除：
            </p>
            <ul class="move-list">
              <li v-for="session in sessions" :key="session.sessionId" class="move-item">
                <span class="move-name">{{ session.title }}</span>
                <button
                  type="button"
                  class="btn btn-secondary btn-sm"
                  :disabled="busy"
                  @click="emit('move-session', session)"
                >
                  移动
                </button>
              </li>
            </ul>
          </div>

          <label class="confirm-field">
            <span>请输入工作区名称「{{ workspace.name }}」以确认删除：</span>
            <input
              v-model="typedName"
              type="text"
              :placeholder="workspace.name"
              :disabled="busy"
              autocomplete="off"
              @keydown.enter.prevent="submit"
            />
          </label>
          <p
            v-if="typedName && !nameMatches"
            class="mismatch"
            role="alert"
          >
            名称不一致，删除按钮保持禁用。
          </p>
        </template>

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
          class="btn btn-danger"
          :disabled="!canDelete"
          @click="submit"
        >
          {{ busy ? "删除中…" : "永久删除" }}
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
  width: 480px;
  max-width: calc(100vw - 32px);
  max-height: calc(100vh - 96px);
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
  overflow-y: auto;
}

.warn {
  margin: 0 0 10px;
  color: #b42318;
  font-size: 13px;
  line-height: 1.6;
}

.notice {
  padding: 8px 10px;
  border: 1px solid #fde68a;
  border-radius: 6px;
  background: #fffbeb;
  color: #92400e;
  font-size: 12px;
}

.move-block {
  margin-bottom: 12px;
  padding: 8px 10px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fafbfc;
}

.move-title {
  margin: 0 0 6px;
  color: #5b6472;
  font-size: 12px;
}

.move-list {
  list-style: none;
  margin: 0;
  padding: 0;
  max-height: 140px;
  overflow-y: auto;
}

.move-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 4px 0;
  border-top: 1px solid #eef0f3;
}

.move-item:first-child {
  border-top: none;
}

.move-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: #374151;
}

.confirm-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12px;
  color: #5b6472;
}

.confirm-field input {
  padding: 7px 10px;
  border: 1px solid #d0d3d9;
  border-radius: 6px;
  background: #fff;
  font-size: 13px;
  outline: none;
}

.confirm-field input:focus {
  border-color: #3370ff;
}

.mismatch {
  margin: 6px 0 0;
  color: #b42318;
  font-size: 12px;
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

.btn-sm {
  padding: 4px 9px;
  font-size: 12px;
  flex-shrink: 0;
}

.btn-danger {
  color: #fff;
  background: #d92d20;
  border-color: transparent;
}

.btn-danger:hover:not(:disabled) {
  background: #b42318;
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
  width: 500px;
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

.confirm-field input {
  height: 42px;
  border-radius: 10px;
}

.notice,
.move-block {
  border-radius: 12px;
}

.btn-danger {
  border-color: transparent;
  background: linear-gradient(135deg, #ef4444, var(--danger));
}

.btn-danger:hover:not(:disabled) {
  background: linear-gradient(135deg, #dc2626, #b91c1c);
}
</style>
