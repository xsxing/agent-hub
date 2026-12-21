<script setup>
// 输入框上方的待发送图片预览：本地 blob 缩略图 + 文件名 + 移除按钮。
// 只展示已上传到可信资产表（或上传中）的图片；不暴露本地文件路径。
defineProps({
  images: { type: Array, default: () => [] },
  uploading: { type: Boolean, default: false },
});

defineEmits(["remove"]);
</script>

<template>
  <div
    v-if="images.length || uploading"
    class="composer-images"
    aria-label="待发送图片"
  >
    <div
      v-for="item in images"
      :key="item.asset_id"
      class="composer-image"
      :title="item.name || '图片'"
    >
      <img
        v-if="item.previewUrl"
        :src="item.previewUrl"
        class="composer-image-thumb"
        alt=""
      />
      <span v-else class="composer-image-fallback">
        {{ (item.name || "图片").slice(0, 12) }}
      </span>
      <button
        type="button"
        class="composer-image-remove"
        aria-label="移除图片"
        @click="$emit('remove', item.asset_id)"
      >
        ×
      </button>
    </div>
    <span v-if="uploading" class="composer-image-uploading" role="status">
      图片上传中…
    </span>
  </div>
</template>

<style scoped>
.composer-images {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 0 2px 8px;
}

.composer-image {
  position: relative;
  width: 58px;
  height: 58px;
  border: 1px solid #dbe3f0;
  border-radius: 10px;
  background: #f7f9fd;
  overflow: hidden;
}

.composer-image-thumb {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.composer-image-fallback {
  display: grid;
  place-items: center;
  width: 100%;
  height: 100%;
  padding: 4px;
  color: #6b7280;
  font-size: 10px;
  text-align: center;
  overflow: hidden;
}

.composer-image-remove {
  position: absolute;
  top: 2px;
  right: 2px;
  width: 18px;
  height: 18px;
  border: 0;
  border-radius: 50%;
  background: rgba(31, 35, 41, 0.72);
  color: #fff;
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
}

.composer-image-remove:hover {
  background: #b42318;
}

.composer-image-uploading {
  color: #8a919f;
  font-size: 12px;
}
</style>
