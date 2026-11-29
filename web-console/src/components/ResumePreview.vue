<script setup>
// 简历 Markdown 预览：props {markdown}。
// markdown 来自 LLM 输出（不可信）——renderMarkdown（marked + DOMPurify）消毒后 v-html。
// 空 markdown 显示占位。顶部"复制 Markdown"：clipboard API 优先，非安全上下文回退
// 隐藏 textarea + execCommand，成功后短暂显示"已复制"。
import { computed, ref } from "vue";
import { renderMarkdown } from "../markdown";

const props = defineProps({
  markdown: { type: String, default: "" },
});

const html = computed(() => renderMarkdown(props.markdown));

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
      <h2>简历预览</h2>
      <button
        type="button"
        class="btn btn-secondary btn-copy"
        :disabled="!markdown"
        @click="copyMarkdown"
      >
        {{ copied ? "已复制" : "复制 Markdown" }}
      </button>
    </header>

    <div v-if="markdown" class="preview-body md" v-html="html"></div>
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

.preview-head h2 {
  font-size: 14px;
  font-weight: 600;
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
