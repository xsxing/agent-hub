<script setup>
// 会话操作入口：导出（Markdown / JSON 下载）与只读分享链接弹窗。
// 所有权限由后端校验（导出 viewer+，创建/撤销分享 editor+），失败就地展示错误。
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import { exportSession } from "../api/agent";
import { triggerDownload } from "../download";
import ShareDialog from "./ShareDialog.vue";

const props = defineProps({
  agent: { type: String, default: "" },
  sessionId: { type: String, default: "" },
  disabled: { type: Boolean, default: false },
});

const menuOpen = ref(false);
const exporting = ref("");
const error = ref("");
const shareOpen = ref(false);
const rootRef = ref(null);

function sessionReady() {
  return Boolean(props.agent && props.sessionId) && !props.disabled;
}

function closeMenu() {
  menuOpen.value = false;
}

function onDocumentClick(event) {
  if (!menuOpen.value) return;
  if (rootRef.value && rootRef.value.contains(event.target)) return;
  closeMenu();
}

function onDocumentKeydown(event) {
  if (event.key === "Escape") closeMenu();
}

onMounted(() => {
  document.addEventListener("click", onDocumentClick);
  document.addEventListener("keydown", onDocumentKeydown);
});

onBeforeUnmount(() => {
  document.removeEventListener("click", onDocumentClick);
  document.removeEventListener("keydown", onDocumentKeydown);
});

watch(
  () => [props.agent, props.sessionId],
  () => {
    closeMenu();
    error.value = "";
    shareOpen.value = false;
  }
);

watch(
  () => props.disabled,
  (disabled) => {
    if (disabled) closeMenu();
  }
);

async function download(format) {
  if (!sessionReady() || exporting.value) return;
  closeMenu();
  error.value = "";
  exporting.value = format;
  try {
    const { blob, filename } = await exportSession(
      props.agent,
      props.sessionId,
      format
    );
    const fallback = `session.${format === "json" ? "json" : "md"}`;
    triggerDownload(blob, filename || fallback);
  } catch (err) {
    error.value = err && err.message ? err.message : "导出失败，请稍后重试";
  } finally {
    exporting.value = "";
  }
}

function openShare() {
  if (!sessionReady()) return;
  closeMenu();
  error.value = "";
  shareOpen.value = true;
}
</script>

<template>
  <div ref="rootRef" class="session-actions">
    <div class="session-action-menu">
      <button
        type="button"
        class="session-action-btn"
        aria-haspopup="menu"
        :aria-expanded="menuOpen"
        aria-label="导出会话"
        title="导出会话"
        :disabled="!sessionReady() || Boolean(exporting)"
        @click="menuOpen = !menuOpen"
      >
        {{ exporting ? "导出中…" : "导出" }}
      </button>
      <div v-if="menuOpen" class="session-action-popover" role="menu" aria-label="导出格式">
        <button type="button" role="menuitem" @click="download('md')">
          导出 Markdown (.md)
        </button>
        <button type="button" role="menuitem" @click="download('json')">
          导出 JSON (.json)
        </button>
      </div>
    </div>
    <button
      type="button"
      class="session-action-btn"
      aria-label="分享会话"
      title="分享只读链接"
      :disabled="!sessionReady()"
      @click="openShare"
    >
      分享
    </button>
    <span v-if="error" class="session-action-error" role="alert">{{ error }}</span>

    <ShareDialog
      :open="shareOpen"
      :agent="agent"
      :session-id="sessionId"
      @close="shareOpen = false"
    />
  </div>
</template>

<style scoped>
.session-actions {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
}

.session-action-menu {
  position: relative;
}

.session-action-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 30px;
  padding: 0 12px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 8px;
  background: var(--surface, #fff);
  color: var(--text-secondary, #5b6472);
  font-size: 12.5px;
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
}

.session-action-btn:hover:not(:disabled) {
  color: var(--brand-600, #245bdb);
  border-color: var(--brand-200, #c7d9ff);
  background: var(--brand-50, #eef4ff);
}

.session-action-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.session-action-popover {
  position: absolute;
  right: 0;
  top: calc(100% + 6px);
  z-index: 30;
  min-width: 168px;
  padding: 5px;
  border: 1px solid var(--border-strong, #d0d3d9);
  border-radius: 10px;
  background: var(--surface, #fff);
  box-shadow: var(--shadow, 0 10px 28px rgba(15, 23, 42, 0.14));
}

.session-action-popover button {
  display: block;
  width: 100%;
  padding: 7px 10px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--text, #1f2329);
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
}

.session-action-popover button:hover {
  background: var(--brand-50, #eef4ff);
  color: var(--brand-600, #245bdb);
}

.session-action-error {
  max-width: 180px;
  overflow: hidden;
  color: #b42318;
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
