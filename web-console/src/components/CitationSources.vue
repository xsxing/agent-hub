<script setup>
// 回答来源列表：正文中的 [n] 引用链接跳转到这里的对应锚点，
// 锚点带 tabindex=-1 以获得可访问焦点，点击后短暂高亮。
import { computed } from "vue";
import { citationAnchorId, normalizeCitations } from "../citations";

const props = defineProps({
  citations: { type: Array, default: () => [] },
  citationKey: { type: String, default: "msg" },
});

const items = computed(() => normalizeCitations(props.citations));

function anchorId(index) {
  return citationAnchorId(props.citationKey, index);
}

function formatScore(score) {
  return typeof score === "number" && Number.isFinite(score)
    ? score.toFixed(2)
    : "";
}

function metaText(citation) {
  const parts = [];
  if (citation.seq != null) parts.push(`片段 ${citation.seq}`);
  const score = formatScore(citation.score);
  if (score) parts.push(`相关度 ${score}`);
  return parts.join("，");
}
</script>

<template>
  <section v-if="items.length" class="citation-sources" aria-label="回答来源">
    <h4 class="citation-sources-title">参考来源</h4>
    <ol class="citation-sources-list">
      <li
        v-for="citation in items"
        :id="anchorId(citation.index)"
        :key="citation.index"
        class="citation-source"
        tabindex="-1"
        :data-citation-index="citation.index"
      >
        <div class="citation-source-head">
          <span class="citation-index">[{{ citation.index }}]</span>
          <span class="citation-file">
            《{{ citation.filename || "未命名来源" }}》
            <template v-if="citation.heading_path">§{{ citation.heading_path }}</template>
          </span>
          <span v-if="metaText(citation)" class="citation-meta">
            {{ metaText(citation) }}
          </span>
        </div>
        <p v-if="citation.content" class="citation-content">
          {{ citation.content }}
        </p>
      </li>
    </ol>
  </section>
</template>

<style scoped>
.citation-sources {
  margin-top: 10px;
  padding: 8px 10px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 10px;
  background: var(--surface-soft, #f8f9fb);
}

.citation-sources-title {
  margin: 0 0 6px;
  color: var(--text-muted, #8a919f);
  font-size: 12px;
  font-weight: 600;
}

.citation-sources-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.citation-source {
  padding: 6px 8px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: var(--surface, #fff);
  outline: none;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.citation-source:focus,
.citation-source.citation-highlight {
  border-color: var(--brand-500, #3370ff);
  box-shadow: 0 0 0 3px var(--brand-100, #dbe8ff);
}

.citation-source-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  font-size: 12.5px;
  color: var(--text, #1f2329);
}

.citation-index {
  color: var(--brand-600, #245bdb);
  font-weight: 600;
}

.citation-file {
  font-weight: 600;
}

.citation-meta {
  color: var(--text-muted, #8a919f);
  font-size: 11.5px;
}

.citation-content {
  margin: 4px 0 0;
  color: var(--text-secondary, #5b6472);
  font-size: 12.5px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
