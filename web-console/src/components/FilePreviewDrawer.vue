<script setup>
// 粘贴附件预览抽屉（design.md D6）：
// - 按 workspaceId + sessionId + path 读取带 session_id 的文件内容；
// - 文本只在 <pre> 中展示，绝不 v-html，避免历史内容注入；
// - 覆盖加载中、文件缺失（404）、读取失败与复制/下载操作。
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { downloadWorkspaceFile } from "../api/workspaces";
import { pastedSessionId } from "../fileMention";

const props = defineProps({
  open: { type: Boolean, default: false },
  workspaceId: { type: String, default: "" },
  sessionId: { type: String, default: "" },
  path: { type: String, default: "" },
  title: { type: String, default: "" },
});

const emit = defineEmits(["close"]);

const loading = ref(false);
const errorKind = ref(""); // "" | "not_found" | "error"
const errorText = ref("");
const content = ref("");
const blob = ref(null);
const filename = ref("");
const copied = ref(false);
const copyError = ref("");
const actionError = ref("");

// 请求代次：切换附件/关闭后丢弃迟到结果
let requestToken = 0;

const displayTitle = computed(
  () =>
    props.title ||
    filename.value ||
    (props.path ? props.path.split("/").pop() : "") ||
    "附件"
);

// `pasted/<session_id>/...` 的路径自带作用域；普通文件回退到当前会话。
const scopeSessionId = computed(
  () => pastedSessionId(props.path) || props.sessionId || ""
);

function isNotFound(error) {
  return Boolean(
    error &&
      (error.status === 404 ||
        error.code === "not_found" ||
        error.code === "file_not_found")
  );
}

async function load() {
  const token = ++requestToken;
  loading.value = false;
  errorKind.value = "";
  errorText.value = "";
  content.value = "";
  blob.value = null;
  filename.value = "";
  copied.value = false;
  copyError.value = "";
  actionError.value = "";

  if (!props.open || !props.workspaceId || !props.path) return;

  loading.value = true;
  try {
    const result = await downloadWorkspaceFile(props.workspaceId, props.path, {
      sessionId: scopeSessionId.value,
    });
    if (token !== requestToken) return;
    blob.value = result.blob;
    filename.value =
      result.filename || props.path.split("/").pop() || "";
    content.value = await result.blob.text();
  } catch (error) {
    if (token !== requestToken) return;
    if (isNotFound(error)) {
      errorKind.value = "not_found";
      errorText.value = "文件不存在或已被删除。";
    } else {
      errorKind.value = "error";
      errorText.value =
        error && error.message ? error.message : "文件读取失败，请稍后重试。";
    }
  } finally {
    if (token === requestToken) loading.value = false;
  }
}

watch(
  () => [props.open, props.workspaceId, props.sessionId, props.path],
  load,
  { immediate: true }
);

function fallbackCopy(text) {
  if (typeof document === "undefined") throw new Error("copy unsupported");
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.select();
  const ok = document.execCommand && document.execCommand("copy");
  area.remove();
  if (!ok) throw new Error("copy failed");
}

async function copyContent() {
  copyError.value = "";
  copied.value = false;
  try {
    if (
      typeof navigator !== "undefined" &&
      navigator.clipboard &&
      typeof navigator.clipboard.writeText === "function"
    ) {
      await navigator.clipboard.writeText(content.value);
    } else {
      fallbackCopy(content.value);
    }
    copied.value = true;
  } catch {
    copyError.value = "复制失败，请手动选择文本。";
  }
}

function triggerDownload(data, name) {
  if (typeof URL === "undefined" || typeof document === "undefined") return;
  const url = URL.createObjectURL(data);
  const link = document.createElement("a");
  link.href = url;
  link.download = name || "附件";
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function downloadContent() {
  actionError.value = "";
  try {
    let data = blob.value;
    let name = filename.value || props.path.split("/").pop() || "附件";
    if (!data) {
      const result = await downloadWorkspaceFile(props.workspaceId, props.path, {
        sessionId: scopeSessionId.value,
      });
      data = result.blob;
      name = result.filename || name;
    }
    triggerDownload(data, name);
  } catch (error) {
    actionError.value =
      error && error.message ? error.message : "下载失败，请稍后重试。";
  }
}

function onKeydown(event) {
  if (event && event.key === "Escape" && props.open) emit("close");
}

onMounted(() => {
  if (typeof window !== "undefined") {
    window.addEventListener("keydown", onKeydown);
  }
});

onBeforeUnmount(() => {
  if (typeof window !== "undefined") {
    window.removeEventListener("keydown", onKeydown);
  }
});
</script>

<template>
  <template v-if="open">
    <div class="preview-backdrop" @click="emit('close')"></div>
    <aside
      class="file-preview-drawer"
      role="dialog"
      aria-modal="true"
      aria-label="附件预览"
    >
      <header class="preview-head">
        <div class="preview-title">
          <h3>{{ displayTitle }}</h3>
          <p class="preview-path">本会话附件</p>
        </div>
        <button
          type="button"
          class="preview-close"
          aria-label="关闭附件预览"
          @click="emit('close')"
        >
          ×
        </button>
      </header>

      <div class="preview-body">
        <div v-if="loading" class="preview-hint">正在加载附件…</div>
        <div
          v-else-if="errorKind === 'not_found'"
          class="preview-error missing"
          role="alert"
        >
          {{ errorText }}
        </div>
        <div
          v-else-if="errorKind === 'error'"
          class="preview-error"
          role="alert"
        >
          {{ errorText }}
        </div>
        <pre v-else class="preview-content">{{ content }}</pre>
      </div>

      <footer class="preview-foot">
        <span v-if="copyError || actionError" class="preview-action-error" role="alert">
          {{ copyError || actionError }}
        </span>
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          :disabled="loading || Boolean(errorKind)"
          @click="copyContent"
        >
          {{ copied ? "已复制" : "复制" }}
        </button>
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          :disabled="loading || Boolean(errorKind)"
          @click="downloadContent"
        >
          下载
        </button>
      </footer>
    </aside>
  </template>
</template>

<style scoped>
.preview-backdrop {
  position: fixed;
  inset: var(--topbar-h, 0) 0 0 0;
  z-index: 60;
  background: rgba(15, 23, 42, 0.32);
}

.file-preview-drawer {
  position: fixed;
  top: var(--topbar-h, 0);
  right: 0;
  bottom: 0;
  z-index: 61;
  width: min(560px, 100vw);
  display: flex;
  flex-direction: column;
  border-left: 1px solid var(--border, #e5e7eb);
  background: #fff;
  box-shadow: -8px 0 28px rgba(15, 23, 42, 0.18);
}

.preview-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 18px;
  border-bottom: 1px solid #e5e7eb;
}

.preview-title {
  min-width: 0;
}

.preview-title h3 {
  margin: 0;
  overflow: hidden;
  color: #1f2329;
  font-size: 15px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview-path {
  margin: 3px 0 0;
  overflow: hidden;
  color: #8a919f;
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview-close {
  flex-shrink: 0;
  width: 28px;
  height: 28px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
  color: #5b6472;
  font-size: 17px;
  line-height: 1;
  cursor: pointer;
}

.preview-close:hover {
  border-color: #3370ff;
  color: #3370ff;
}

.preview-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 14px 18px;
  background: #fafbfc;
}

.preview-content {
  margin: 0;
  padding: 12px 14px;
  border: 1px solid #e5e7eb;
  border-radius: 10px;
  background: #fff;
  color: #1f2329;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: break-word;
  word-break: break-word;
}

.preview-hint,
.preview-error {
  padding: 28px 10px;
  text-align: center;
  font-size: 13px;
}

.preview-hint {
  color: #8a919f;
}

.preview-error {
  color: #b42318;
}

.preview-error.missing {
  color: #92400e;
}

.preview-foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  padding: 10px 18px;
  border-top: 1px solid #e5e7eb;
  background: #fafbfc;
}

.preview-action-error {
  flex: 1;
  color: #b42318;
  font-size: 12px;
}

.btn-sm {
  padding: 4px 10px;
  font-size: 12px;
}

@media (max-width: 640px) {
  .file-preview-drawer {
    width: 100vw;
  }
}
</style>
