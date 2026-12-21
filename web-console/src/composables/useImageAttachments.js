// useImageAttachments：把用户在聊天输入框选择/粘贴的图片上传为可信资产。
//
// 规则：
// - 只接受 PNG / JPEG / GIF / WebP，单张不超过 2 MiB（与后端 ASSET_MAX_FILE_BYTES 对齐）；
// - 单条消息最多 4 张（与后端默认 AGENT_CHAT_IMAGE_MAX_COUNT 对齐）；
// - 立即调用 POST /api/assets 上传，等待发送时只携带 asset_id + detail；
// - 预览使用本地 blob URL，不把本地路径或 base64 放进请求体；移除/清空/切换会话时释放。
import { ref, watch } from "vue";
import { uploadAsset } from "../api/assets";

export const IMAGE_MAX_COUNT = 4;
export const IMAGE_MAX_BYTES = 2 * 1024 * 1024;
export const IMAGE_MIME_TYPES = [
  "image/png",
  "image/jpeg",
  "image/gif",
  "image/webp",
];

const IMAGE_MIME_SET = new Set(IMAGE_MIME_TYPES);

function isBlobUrl(value) {
  return typeof value === "string" && value.startsWith("blob:");
}

function makePreviewUrl(file) {
  if (
    typeof URL !== "undefined" &&
    typeof URL.createObjectURL === "function" &&
    typeof Blob !== "undefined" &&
    file instanceof Blob
  ) {
    try {
      return URL.createObjectURL(file);
    } catch {
      return "";
    }
  }
  return "";
}

function revokePreviewUrl(url) {
  if (!isBlobUrl(url)) return;
  if (typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
    try {
      URL.revokeObjectURL(url);
    } catch {
      // 已释放或环境不支持：忽略
    }
  }
}

function errorMessage(err, fallback) {
  return err && typeof err.message === "string" && err.message
    ? err.message
    : fallback;
}

export function useImageAttachments({ sessionId } = {}) {
  const images = ref([]);
  const pending = ref(false);
  const error = ref("");
  let generation = 0;

  function clearError() {
    error.value = "";
  }

  function disposeItems(items) {
    for (const item of items) {
      if (item && item.previewUrl) revokePreviewUrl(item.previewUrl);
    }
  }

  function removeImage(assetId) {
    const target = images.value.find((item) => item.asset_id === assetId);
    if (target) revokePreviewUrl(target.previewUrl);
    images.value = images.value.filter((item) => item.asset_id !== assetId);
  }

  function clearImages() {
    disposeItems(images.value);
    images.value = [];
  }

  function reset() {
    generation += 1;
    pending.value = false;
    error.value = "";
    clearImages();
  }

  if (sessionId && typeof sessionId === "object" && "value" in sessionId) {
    watch(sessionId, (next, previous) => {
      if (next !== previous) reset();
    });
  }

  async function addFiles(fileList) {
    const files = Array.from(fileList || []).filter(Boolean);
    if (!files.length) return [];
    clearError();

    const remaining = IMAGE_MAX_COUNT - images.value.length;
    if (files.length > remaining) {
      error.value = `单条消息最多添加 ${IMAGE_MAX_COUNT} 张图片。`;
      return [];
    }

    const accepted = [];
    for (const file of files) {
      const mime = typeof file.type === "string" ? file.type : "";
      if (mime && !IMAGE_MIME_SET.has(mime)) {
        error.value = "仅支持 PNG / JPEG / GIF / WebP 图片。";
        continue;
      }
      if (Number.isFinite(file.size) && file.size > IMAGE_MAX_BYTES) {
        error.value = "单张图片不能超过 2MB。";
        continue;
      }
      accepted.push(file);
    }
    if (!accepted.length) return [];

    const gen = generation;
    pending.value = true;
    const added = [];
    try {
      for (const file of accepted) {
        try {
          const data = await uploadAsset(file);
          if (gen !== generation) {
            // 上传期间会话切换/清空：结果丢弃（资产由后端配额回收）。
            return added;
          }
          const assetId = data && typeof data.id === "string" ? data.id : "";
          if (!assetId) {
            error.value = "图片上传失败，请稍后重试。";
            continue;
          }
          if (images.value.some((item) => item.asset_id === assetId)) continue;
          const item = {
            asset_id: assetId,
            mime:
              data && typeof data.mime === "string"
                ? data.mime
                : file.type || "image/png",
            size:
              data && Number.isFinite(data.size)
                ? data.size
                : Number.isFinite(file.size)
                  ? file.size
                  : 0,
            detail: "auto",
            name: typeof file.name === "string" && file.name ? file.name : "图片",
            previewUrl: makePreviewUrl(file),
          };
          images.value = [...images.value, item];
          added.push(item);
        } catch (err) {
          if (gen !== generation) return added;
          error.value = errorMessage(err, "图片上传失败，请稍后重试。");
        }
      }
      return added;
    } finally {
      if (gen === generation) pending.value = false;
    }
  }

  /** 文件输入 change 事件：读取后立即清空 value，允许重复选择同一文件。 */
  async function handleFileInput(event) {
    const target = event && event.target;
    const files = target && target.files ? Array.from(target.files) : [];
    if (target && "value" in target) target.value = "";
    return addFiles(files);
  }

  /** textarea @paste：剪贴板含图片时同步接管事件并启动上传（返回是否接管）。 */
  function handlePaste(event) {
    const clipboard = event && event.clipboardData;
    if (!clipboard) return false;
    const files = [];
    if (clipboard.items && typeof clipboard.items.length === "number") {
      for (const item of Array.from(clipboard.items)) {
        if (!item || item.kind !== "file") continue;
        if (typeof item.type !== "string" || !item.type.startsWith("image/")) continue;
        const file = typeof item.getAsFile === "function" ? item.getAsFile() : null;
        if (file) files.push(file);
      }
    }
    if (!files.length && clipboard.files && typeof clipboard.files.length === "number") {
      for (const file of Array.from(clipboard.files)) {
        if (file && typeof file.type === "string" && file.type.startsWith("image/")) {
          files.push(file);
        }
      }
    }
    if (!files.length) return false;
    if (typeof event.preventDefault === "function") event.preventDefault();
    // 上传在后台进行；调用方通过 pending/images/error 观察状态。
    void addFiles(files);
    return true;
  }

  /** 构造请求体 image_attachments：只包含后端可校验的资产引用与 detail。 */
  function buildImageRequest() {
    return images.value.map((item) => ({
      asset_id: item.asset_id,
      detail: item.detail || "auto",
    }));
  }

  return {
    images,
    pending,
    error,
    addFiles,
    handleFileInput,
    handlePaste,
    removeImage,
    clearImages,
    clearError,
    reset,
    buildImageRequest,
  };
}
