<script setup>
// 简历 Markdown 预览：按顶层标题分节渲染；插入模式在每节前与末尾显示插入点。
// 正文来自 LLM 输出（不可信），交给 MarkdownView 消毒并只签名 asset:// 引用。
import { computed, ref } from "vue";
import MarkdownView from "./MarkdownView.vue";
import { splitMarkdownSections } from "../resumeMarkdown";

const props = defineProps({
  markdown: { type: String, default: "" },
  insertMode: { type: Boolean, default: false },
});

const emit = defineEmits(["insert-image"]);

const sections = computed(() => splitMarkdownSections(props.markdown));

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
        <h2>简历预览</h2>
      </div>
      <div class="preview-head-actions">
        <slot name="actions" />
        <button
          type="button"
          class="btn btn-secondary btn-copy"
          title="复制 Markdown"
          :disabled="!markdown"
          @click="copyMarkdown"
        >
          {{ copied ? "已复制" : "复制" }}
        </button>
      </div>
    </header>

    <div v-if="$slots.notice" class="preview-notice">
      <slot name="notice" />
    </div>

    <div v-if="markdown" class="preview-body">
      <template v-for="(section, index) in sections" :key="`${section.start}-${index}`">
        <button
          v-if="insertMode"
          type="button"
          class="insert-anchor"
          @click="emit('insert-image', section.start)"
        >
          <span aria-hidden="true">+</span> 插入图片
        </button>
        <MarkdownView :text="section.text" assets-only />
      </template>
      <button
        v-if="insertMode"
        type="button"
        class="insert-anchor insert-anchor-end"
        @click="emit('insert-image', markdown.length)"
      >
        <span aria-hidden="true">+</span> 插入图片
      </button>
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
  flex-wrap: nowrap;
  gap: 8px;
  padding: 8px 14px;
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

.preview-head-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.preview-notice {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px 14px;
  border-bottom: 1px solid #e5e7eb;
  background: #fdf0f1;
  font-size: 12px;
}

.btn-copy {
  padding: 5px 10px;
  font-size: 12.5px;
}

.preview-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 14px 16px;
  background: #fff;
}

.insert-anchor {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  width: 100%;
  margin: 6px 0;
  padding: 4px 8px;
  border: 1px dashed #c7d2fe;
  border-radius: 6px;
  background: #f5f8ff;
  color: #3370ff;
  font-size: 12px;
  cursor: pointer;
}

.insert-anchor:hover {
  border-color: #3370ff;
  background: #eef4ff;
}

.insert-anchor-end {
  margin-bottom: 0;
}

.insert-anchor span {
  font-size: 14px;
  line-height: 1;
}

.preview-empty {
  flex: 1;
  display: grid;
  place-items: center;
  padding: 20px;
  color: #8a919f;
  font-size: 13px;
  text-align: center;
}
</style>
