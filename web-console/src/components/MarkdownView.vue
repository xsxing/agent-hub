<script setup>
// 可信图片 Markdown 视图：提取 workspace:/asset:// 引用 → 批量签名 → 重写为
// 后端签发的 /api/assets/<token> → 经 renderMarkdown 消毒后用 v-html 渲染。
//
// 安全：不可信文本仍走 markdown.js 的统一入口（DOMPurify hook 只放行签名地址）。
// 签名失败只降级为 alt 文本，不向界面抛错；过期前 30 秒内复用模块级缓存。
import { nextTick, onMounted, ref, watch } from "vue";
import { renderMarkdown } from "../markdown";
import { extractImageRefs, rewriteImageRefs } from "../trustedImages";
import { signAssetRefs } from "../api/assets";
import { useAuthStore } from "../stores/auth";
import { enhanceCitationMarkers, handleCitationClick } from "../citations";

const props = defineProps({
  text: { type: String, default: "" },
  workspaceId: { type: String, default: "" },
  assetsOnly: { type: Boolean, default: false },
  // 该条回答的来源列表；非空时把正文中的 [n] 变为可点击引用链接。
  citations: { type: Array, default: () => [] },
  citationKey: { type: String, default: "msg" },
});

const auth = useAuthStore();

// 缓存有效期余量：距离过期不足 30 秒即视为失效，重新签名。
const EXPIRY_MARGIN_MS = 30 * 1000;

// 后端单次签名上限 50 条（agent_runtime.assets.api.MAX_SIGN_REFS）。
// 超出时按批签发并合并结果，避免 >50 张图整批失败后全部降级为 alt。
const SIGN_BATCH_SIZE = 50;

// 模块级缓存：`${workspaceId || ""}|${ref}` → {url, expiresAt(ms)}
const urlCache = new Map();

const html = ref("");
const rootEl = ref(null);
// 递增代号：watch 触发的新一轮渲染会作废旧响应，避免竞态覆盖。
let generation = 0;

function cacheKey(ref) {
  // 加入当前用户 id：同标签页登出/换账号后，不会复用上一个用户的签名 URL。
  return `${auth.user?.id || ""}|${props.workspaceId || ""}|${ref}`;
}

function readCache(ref) {
  const key = cacheKey(ref);
  const entry = urlCache.get(key);
  if (!entry) return "";
  if (entry.expiresAt - EXPIRY_MARGIN_MS > Date.now()) return entry.url;
  urlCache.delete(key);
  return "";
}

function writeCache(ref, url, expiresAt) {
  urlCache.set(cacheKey(ref), { url, expiresAt });
}

async function update() {
  const current = ++generation;
  const text = typeof props.text === "string" ? props.text : "";

  let refs = extractImageRefs(text);
  // assetsOnly：只处理用户上传的资产引用，忽略 workspace: 引用。
  if (props.assetsOnly) refs = refs.filter((ref) => ref.startsWith("asset://"));
  // 未登录（如公开只读分享页）不发起签名请求，避免 401 触发登录跳转；图片降级为 alt。
  if (!auth || !auth.accessToken) refs = [];

  const urlByRef = {};
  const missing = [];
  for (const ref of refs) {
    const cached = readCache(ref);
    if (cached) urlByRef[ref] = cached;
    else missing.push(ref);
  }

  for (let offset = 0; offset < missing.length; offset += SIGN_BATCH_SIZE) {
    const chunk = missing.slice(offset, offset + SIGN_BATCH_SIZE);
    try {
      const response = await signAssetRefs(props.workspaceId || undefined, chunk);
      if (current !== generation) return; // 已有更新的请求，丢弃本次结果
      const items = response && Array.isArray(response.items) ? response.items : [];
      for (const item of items) {
        if (!item || typeof item.ref !== "string") continue;
        if (typeof item.url !== "string" || !item.url) continue; // 单条失败：不写入映射，降级 alt
        const parsed = Date.parse(item.expires_at);
        const expiresAt = Number.isFinite(parsed) ? parsed : 0; // 未知过期时间时不缓存
        if (expiresAt > 0) writeCache(item.ref, item.url, expiresAt);
        urlByRef[item.ref] = item.url;
      }
    } catch {
      if (current !== generation) return;
      // 该批签名失败：继续处理后续批次；本批引用保持无 URL，降级为 alt 文本。
    }
  }

  if (current !== generation) return;
  html.value = renderMarkdown(rewriteImageRefs(text, urlByRef));
  await nextTick();
  if (current !== generation) return;
  enhanceCitationMarkers(rootEl.value, {
    citationKey: props.citationKey,
    citations: props.citations,
  });
}

async function refreshCitations() {
  await nextTick();
  const el = rootEl.value;
  if (!el) return;
  // 引用列表/消息 key 变化时重置已注入的链接，避免旧锚点残留。
  if (el.querySelector("a.citation-link")) {
    const rendered = html.value;
    html.value = "";
    await nextTick();
    html.value = rendered;
    await nextTick();
  }
  enhanceCitationMarkers(rootEl.value, {
    citationKey: props.citationKey,
    citations: props.citations,
  });
}

function onClick(event) {
  handleCitationClick(event);
}

onMounted(update);
watch(() => [props.text, props.workspaceId, props.assetsOnly], update);
watch(() => [props.citations, props.citationKey], refreshCitations);
</script>

<template>
  <div ref="rootEl" class="md" v-html="html" @click="onClick"></div>
</template>

<style scoped>
/* Markdown 内容样式（scoped 下用 :deep 穿透） */
.md :deep(:first-child) {
  margin-top: 0;
}

.md :deep(:last-child) {
  margin-bottom: 0;
}

.md :deep(p) {
  margin: 6px 0;
}

.md :deep(pre) {
  margin: 8px 0;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface-soft);
  overflow-x: auto;
  font-size: 13px;
}

.md :deep(code) {
  font-family: var(--font-mono);
  font-size: 0.92em;
}

.md :deep(:not(pre) > code) {
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--surface-soft);
}

.md :deep(table) {
  border-collapse: collapse;
  margin: 8px 0;
}

.md :deep(th),
.md :deep(td) {
  border: 1px solid var(--border);
  padding: 4px 8px;
}

.md :deep(img) {
  max-width: 100%;
  height: auto;
  border-radius: 8px;
}

.md :deep(.citation-link) {
  display: inline-block;
  margin: 0 1px;
  padding: 0 3px;
  border-radius: 4px;
  background: var(--brand-50, #eef4ff);
  color: var(--brand-600, #245bdb);
  font-size: 0.9em;
  font-weight: 600;
  text-decoration: none;
  vertical-align: baseline;
}

.md :deep(.citation-link:hover),
.md :deep(.citation-link:focus-visible) {
  background: var(--brand-100, #dbe8ff);
  outline: 2px solid var(--brand-200, #c7d9ff);
  outline-offset: 1px;
}
</style>
