<script setup>
// 用户消息中的图片附件：历史/刷新后按 asset_id 向 /api/assets/sign 换取
// 后端签发的短期 URL 再渲染；本地待发送预览仅接受 blob: 地址。
// 任何外部 URL / data: 地址都不会进入 <img src>，与 MarkdownView 的
// 可信图片策略保持一致。
import { computed, onMounted, ref, watch } from "vue";
import { signAssetRefs } from "../api/assets";
import { isTrustedImageSrc } from "../trustedImages";

const props = defineProps({
  attachments: { type: Array, default: () => [] },
});

const signedUrls = ref({});
let generation = 0;

function usablePreview(item) {
  if (!item || typeof item.previewUrl !== "string") return "";
  return item.previewUrl.startsWith("blob:") ? item.previewUrl : "";
}

function displayItems() {
  return (Array.isArray(props.attachments) ? props.attachments : [])
    .map((item, index) => {
      if (!item || typeof item !== "object") return null;
      const assetId = typeof item.asset_id === "string" ? item.asset_id : "";
      const token = typeof item.asset_token === "string" ? item.asset_token : "";
      if (!assetId && !token) return null;
      let src = usablePreview(item);
      if (!src && assetId) {
        const signed = signedUrls.value[assetId];
        src = isTrustedImageSrc(signed) ? signed : "";
      }
      return {
        key: assetId || `token-${index}`,
        assetId,
        token,
        src,
        alt: typeof item.name === "string" && item.name ? item.name : "图片",
      };
    })
    .filter(Boolean);
}

const items = computed(displayItems);

async function update() {
  const current = ++generation;
  const refs = (Array.isArray(props.attachments) ? props.attachments : [])
    .filter(
      (item) =>
        item &&
        typeof item === "object" &&
        typeof item.asset_id === "string" &&
        item.asset_id &&
        !usablePreview(item)
    )
    .map((item) => `asset://${item.asset_id}`);
  if (!refs.length) {
    signedUrls.value = {};
    return;
  }
  try {
    const response = await signAssetRefs(undefined, refs);
    if (current !== generation) return;
    const next = {};
    const list = response && Array.isArray(response.items) ? response.items : [];
    for (const item of list) {
      if (!item || typeof item.ref !== "string") continue;
      if (typeof item.url !== "string" || !isTrustedImageSrc(item.url)) continue;
      if (item.ref.startsWith("asset://")) {
        next[item.ref.slice("asset://".length)] = item.url;
      }
    }
    signedUrls.value = next;
  } catch {
    if (current !== generation) return;
    signedUrls.value = {};
  }
}

onMounted(update);
watch(
  () => props.attachments,
  update,
  { deep: true }
);
</script>

<template>
  <div v-if="items.length" class="user-images" aria-label="消息图片">
    <figure v-for="item in items" :key="item.key" class="user-image">
      <img
        v-if="item.src"
        :src="item.src"
        :alt="item.alt"
        loading="lazy"
        decoding="async"
        referrerpolicy="no-referrer"
      />
      <span v-else class="user-image-unavailable">图片不可用</span>
    </figure>
  </div>
</template>

<style scoped>
.user-images {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
}

.user-image {
  margin: 0;
  max-width: 220px;
  max-height: 180px;
  border-radius: 10px;
  overflow: hidden;
  border: 1px solid rgba(255, 255, 255, 0.35);
  background: rgba(255, 255, 255, 0.16);
}

.user-image img {
  display: block;
  max-width: 220px;
  max-height: 180px;
  width: auto;
  height: auto;
  object-fit: contain;
}

.user-image-unavailable {
  display: inline-block;
  padding: 10px 12px;
  color: rgba(255, 255, 255, 0.85);
  font-size: 12px;
}
</style>
