<script setup>
// 简历 Markdown 预览：props {markdown, photoAssetId}。
// - 正文来自 LLM 输出（不可信），交给 MarkdownView：只签名 asset:// 引用，
//   workspace: 引用在简历预览中不会被签发/渲染（assetsOnly）。
// - 照片是用户上传的资产：用 signAssetRefs(undefined, [asset://id]) 单独签发，
//   在预览头部用独立 <img> 渲染（不经过 Markdown，不接受任意 URL）。
// 空 markdown 显示占位。顶部"复制 Markdown"：clipboard API 优先，非安全上下文回退
// 隐藏 textarea + execCommand，成功后短暂显示"已复制"。
import { ref, watch } from "vue";
import MarkdownView from "./MarkdownView.vue";
import { signAssetRefs } from "../api/assets";

const props = defineProps({
  markdown: { type: String, default: "" },
  photoAssetId: { type: String, default: "" },
});

// —— 照片签名：prop 变化时重新签发，过期/失败只展示降级状态 ——
const photoUrl = ref("");
const photoLoading = ref(false);
const photoError = ref("");
// 递增代号：切换照片时作废旧请求，避免迟到响应覆盖当前照片
let photoGeneration = 0;

function assetRef(id) {
  return `asset://${id}`;
}

async function loadPhoto() {
  const id = (props.photoAssetId || "").trim();
  const current = ++photoGeneration;
  photoUrl.value = "";
  photoError.value = "";
  if (!id) {
    photoLoading.value = false;
    return;
  }
  const ref = assetRef(id);
  photoLoading.value = true;
  try {
    const response = await signAssetRefs(undefined, [ref]);
    if (current !== photoGeneration) return;
    const items = response && Array.isArray(response.items) ? response.items : [];
    const item = items.find((it) => it && it.ref === ref);
    if (item && typeof item.url === "string" && item.url) {
      photoUrl.value = item.url;
    } else {
      photoError.value = (item && item.error) || "照片签名失败";
    }
  } catch (error) {
    if (current !== photoGeneration) return;
    photoError.value = error && error.message ? error.message : "照片加载失败";
  } finally {
    if (current === photoGeneration) photoLoading.value = false;
  }
}

function onPhotoLoadError() {
  // 签名 URL 过期 / 网络错误：隐藏图片并展示降级提示
  photoUrl.value = "";
  photoError.value = "照片加载失败";
}

watch(() => props.photoAssetId, loadPhoto, { immediate: true });

const copied = ref(false);
let copiedTimer = null;

async function copyMarkdown() {
  if (!props.markdown) return;
  let ok = false;
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(props.markdown);
      ok = true;
    } catch {
      ok = false;
    }
  }
  if (!ok) {
    // 非安全上下文（http）回退：隐藏 textarea + execCommand
    try {
      const textarea = document.createElement("textarea");
      textarea.value = props.markdown;
      textarea.setAttribute("readonly", "");
      textarea.style.position = "fixed";
      textarea.style.left = "-9999px";
      document.body.appendChild(textarea);
      textarea.select();
      ok = document.execCommand("copy");
      document.body.removeChild(textarea);
    } catch {
      ok = false;
    }
  }
  if (ok) {
    copied.value = true;
    if (copiedTimer) clearTimeout(copiedTimer);
    copiedTimer = setTimeout(() => {
      copied.value = false;
    }, 1500);
  }
}
</script>

<template>
  <section class="preview">
    <header class="preview-head">
      <div class="preview-head-main">
        <div
          v-if="photoAssetId"
          class="preview-photo"
          :aria-busy="photoLoading ? 'true' : 'false'"
        >
          <img
            v-if="photoUrl"
            class="preview-photo-img"
            :src="photoUrl"
            alt="简历照片"
            @error="onPhotoLoadError"
          />
          <span v-else-if="photoLoading" class="photo-hint">照片加载中…</span>
          <span v-else class="photo-hint photo-hint-error" :title="photoError || '照片不可用'">照片不可用</span>
        </div>
        <h2>简历预览</h2>
      </div>
      <button
        type="button"
        class="btn btn-secondary btn-copy"
        :disabled="!markdown"
        @click="copyMarkdown"
      >
        {{ copied ? "已复制" : "复制 Markdown" }}
      </button>
    </header>

    <div v-if="markdown" class="preview-body">
      <MarkdownView :text="markdown" assets-only />
    </div>
    <div v-else class="preview-empty">暂无简历内容——发送素材或打开左侧简历后，这里显示生成的 Markdown。</div>
  </section>
</template>

<style scoped>
.preview {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

.preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 14px;
  border-bottom: 1px solid #e5e7eb;
  background: #fafbfc;
}

.preview-head-main {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.preview-head h2 {
  font-size: 14px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.preview-photo {
  flex-shrink: 0;
  display: grid;
  place-items: center;
  min-width: 42px;
  min-height: 52px;
}

.preview-photo-img {
  display: block;
  width: 42px;
  height: 52px;
  object-fit: cover;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  background: #fff;
}

.photo-hint {
  font-size: 11px;
  line-height: 1.3;
  color: #8a919f;
  text-align: center;
}

.photo-hint-error {
  color: #b42318;
}

.btn-copy {
  padding: 5px 12px;
  font-size: 13px;
}

.preview-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 14px 16px;
  background: #fff;
}

.preview-empty {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  color: #8a919f;
  font-size: 13px;
  text-align: center;
  background: #fff;
}

/* Markdown 内容样式（scoped 下 :deep 穿透） */
.md :deep(h1),
.md :deep(h2),
.md :deep(h3) {
  margin: 14px 0 8px;
}

.md :deep(h1:first-child),
.md :deep(h2:first-child),
.md :deep(h3:first-child) {
  margin-top: 0;
}

.md :deep(p) {
  margin: 8px 0;
}

.md :deep(ul),
.md :deep(ol) {
  margin: 8px 0;
  padding-left: 22px;
}

.md :deep(li) {
  margin: 3px 0;
}

.md :deep(pre) {
  margin: 10px 0;
  padding: 10px 12px;
  background: #f5f6f8;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  overflow-x: auto;
  font-size: 13px;
}

.md :deep(code) {
  font-family: "SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace;
  font-size: 0.92em;
}

.md :deep(:not(pre) > code) {
  background: #f0f1f3;
  padding: 1px 5px;
  border-radius: 4px;
}

.md :deep(table) {
  border-collapse: collapse;
  margin: 10px 0;
  width: 100%;
}

.md :deep(th),
.md :deep(td) {
  border: 1px solid #e5e7eb;
  padding: 5px 9px;
  text-align: left;
}

.md :deep(th) {
  background: #fafbfc;
}

.md :deep(blockquote) {
  margin: 8px 0;
  padding: 2px 12px;
  border-left: 3px solid #d0d3d9;
  color: #5b6472;
}

.md :deep(hr) {
  border: none;
  border-top: 1px solid #e5e7eb;
  margin: 12px 0;
}
</style>
