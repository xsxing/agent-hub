<script setup>
// 只读分享链接弹窗：创建（带可选过期时间）、复制、查看与撤销。
// 链接是持有者能力；明文 token 只在创建响应返回一次，列表接口仅返回脱敏元数据。
import { computed, ref, watch } from "vue";
import {
  createShareLink,
  listShareLinks,
  revokeShareLink,
} from "../api/agent";

const props = defineProps({
  open: { type: Boolean, default: false },
  agent: { type: String, default: "" },
  sessionId: { type: String, default: "" },
});

const emit = defineEmits(["close"]);

const links = ref([]);
const loading = ref(false);
const error = ref("");
const creating = ref(false);
const revokingId = ref(null);
const expiresInHours = ref("");
const created = ref(null);
const copyStatus = ref("");

const EXPIRY_OPTIONS = [
  { value: "", label: "永不过期" },
  { value: "1", label: "1 小时" },
  { value: "24", label: "24 小时" },
  { value: "168", label: "7 天" },
];

const createdUrl = computed(() => {
  const item = created.value;
  if (!item) return "";
  if (typeof item.url === "string" && item.url.startsWith("http")) return item.url;
  if (typeof item.url === "string" && item.url) {
    const origin =
      typeof window !== "undefined" && window.location
        ? window.location.origin
        : "";
    return `${origin}${item.url}`;
  }
  if (typeof item.token === "string" && item.token) {
    const origin =
      typeof window !== "undefined" && window.location
        ? window.location.origin
        : "";
    return `${origin}/shared/${item.token}`;
  }
  return "";
});

function errorText(err, fallback) {
  return err && err.message ? err.message : fallback;
}

function formatTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString("zh-CN", { hour12: false });
}

function linkStatus(link) {
  if (!link) return "";
  if (link.revoked_at) return "revoked";
  if (link.expires_at && Date.parse(link.expires_at) <= Date.now()) return "expired";
  return "active";
}

function statusLabel(link) {
  const status = linkStatus(link);
  if (status === "revoked") return "已撤销";
  if (status === "expired") return "已过期";
  return "有效";
}

async function loadLinks() {
  if (!props.agent || !props.sessionId) return;
  loading.value = true;
  error.value = "";
  try {
    const data = await listShareLinks(props.agent, props.sessionId, {
      includeRevoked: true,
    });
    links.value = Array.isArray(data) ? data : [];
  } catch (err) {
    error.value = errorText(err, "分享链接加载失败");
    links.value = [];
  } finally {
    loading.value = false;
  }
}

function reset() {
  links.value = [];
  error.value = "";
  created.value = null;
  copyStatus.value = "";
  creating.value = false;
  revokingId.value = null;
  loading.value = false;
}

watch(
  () => [props.open, props.agent, props.sessionId],
  ([open]) => {
    if (open) {
      reset();
      void loadLinks();
    } else {
      reset();
    }
  },
  { immediate: true }
);

async function createLink() {
  if (creating.value || !props.agent || !props.sessionId) return;
  creating.value = true;
  error.value = "";
  copyStatus.value = "";
  try {
    const hours = expiresInHours.value === "" ? null : Number(expiresInHours.value);
    const data = await createShareLink(props.agent, props.sessionId, hours);
    if (!data || typeof data !== "object") {
      throw new Error("创建分享链接响应异常");
    }
    created.value = data;
    // 列表项只保留脱敏字段，明文 token 仅存在于 created 中
    const { token: _token, url: _url, ...rest } = data;
    links.value = [
      rest,
      ...links.value.filter((item) => item && item.id !== data.id),
    ];
  } catch (err) {
    error.value = errorText(err, "创建分享链接失败");
  } finally {
    creating.value = false;
  }
}

async function copyLink() {
  const text = createdUrl.value;
  if (!text) return;
  copyStatus.value = "";
  try {
    if (
      typeof navigator !== "undefined" &&
      navigator.clipboard &&
      typeof navigator.clipboard.writeText === "function"
    ) {
      await navigator.clipboard.writeText(text);
    } else if (typeof document !== "undefined") {
      const input = document.createElement("textarea");
      input.value = text;
      input.setAttribute("readonly", "");
      input.style.position = "fixed";
      input.style.opacity = "0";
      document.body.appendChild(input);
      input.select();
      document.execCommand("copy");
      input.remove();
    }
    copyStatus.value = "已复制";
  } catch {
    copyStatus.value = "复制失败，请手动复制";
  }
}

async function revoke(link) {
  if (!link || revokingId.value != null) return;
  revokingId.value = link.id;
  error.value = "";
  try {
    const data = await revokeShareLink(props.agent, props.sessionId, link.id);
    const updated = data && typeof data === "object" ? data : { ...link, revoked_at: new Date().toISOString() };
    links.value = links.value.map((item) =>
      item && item.id === link.id ? { ...item, ...updated } : item
    );
    if (created.value && created.value.id === link.id) {
      created.value = null;
      copyStatus.value = "";
    }
  } catch (err) {
    error.value = errorText(err, "撤销分享链接失败");
  } finally {
    revokingId.value = null;
  }
}
</script>

<template>
  <div v-if="open" class="share-overlay" @click.self="emit('close')">
    <section
      class="share-dialog"
      role="dialog"
      aria-modal="true"
      aria-labelledby="share-dialog-title"
      tabindex="-1"
      @keydown.esc="emit('close')"
    >
      <header class="share-head">
        <h3 id="share-dialog-title">分享会话（只读）</h3>
        <button
          type="button"
          class="share-close"
          aria-label="关闭分享弹窗"
          @click="emit('close')"
        >
          ×
        </button>
      </header>

      <p class="share-hint">
        任何持有链接的人都可以只读查看该对话；明文链接仅在创建时显示一次，请立即复制。
      </p>

      <form class="share-create" @submit.prevent="createLink">
        <label class="share-expiry">
          <span>有效期</span>
          <select v-model="expiresInHours" :disabled="creating">
            <option v-for="option in EXPIRY_OPTIONS" :key="option.value" :value="option.value">
              {{ option.label }}
            </option>
          </select>
        </label>
        <button
          type="submit"
          class="btn btn-primary"
          :disabled="creating || !sessionId"
        >
          {{ creating ? "创建中…" : "创建分享链接" }}
        </button>
      </form>

      <div v-if="created" class="share-created">
        <div class="share-created-title">新链接（只显示一次）</div>
        <div class="share-created-row">
          <input
            class="share-url"
            type="text"
            readonly
            :value="createdUrl"
            aria-label="分享链接 URL"
            @focus="$event.target.select()"
          />
          <button type="button" class="btn btn-secondary" @click="copyLink">
            {{ copyStatus === "已复制" ? "已复制" : "复制" }}
          </button>
        </div>
        <p v-if="copyStatus" class="share-copy-status" role="status">
          {{ copyStatus }}
        </p>
      </div>

      <div v-if="error" class="share-error" role="alert">{{ error }}</div>

      <section class="share-links" aria-label="已创建的分享链接">
        <h4>已有链接</h4>
        <div v-if="loading" class="share-empty">加载中…</div>
        <div v-else-if="links.length === 0" class="share-empty">
          还没有分享链接。
        </div>
        <ul v-else class="share-list">
          <li v-for="link in links" :key="link.id" class="share-item">
            <div class="share-item-main">
              <span class="share-status" :class="linkStatus(link)">
                {{ statusLabel(link) }}
              </span>
              <span class="share-item-meta">
                创建于 {{ formatTime(link.created_at) }}
                <template v-if="link.expires_at">
                  · 到期 {{ formatTime(link.expires_at) }}
                </template>
                <template v-else> · 永不过期</template>
              </span>
            </div>
            <button
              v-if="linkStatus(link) !== 'revoked'"
              type="button"
              class="btn btn-secondary share-revoke"
              :disabled="revokingId === link.id"
              @click="revoke(link)"
            >
              {{ revokingId === link.id ? "撤销中…" : "撤销" }}
            </button>
          </li>
        </ul>
      </section>
    </section>
  </div>
</template>

<style scoped>
.share-overlay {
  position: fixed;
  inset: 0;
  z-index: 80;
  display: grid;
  place-items: center;
  padding: 20px;
  background: rgba(15, 23, 42, 0.42);
}

.share-dialog {
  width: min(520px, 100%);
  max-height: min(80vh, 640px);
  overflow-y: auto;
  padding: 18px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 16px;
  background: var(--surface, #fff);
  box-shadow: 0 20px 50px rgba(15, 23, 42, 0.22);
}

.share-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.share-head h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
}

.share-close {
  width: 28px;
  height: 28px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 8px;
  background: transparent;
  color: var(--text-muted, #8a919f);
  font-size: 18px;
  line-height: 1;
  cursor: pointer;
}

.share-hint {
  margin: 10px 0 14px;
  color: var(--text-secondary, #5b6472);
  font-size: 12.5px;
  line-height: 1.6;
}

.share-create {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.share-expiry {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--text-secondary, #5b6472);
  font-size: 12.5px;
}

.share-expiry select {
  height: 32px;
  padding: 0 8px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 8px;
  background: var(--surface, #fff);
  font-size: 12.5px;
}

.share-created {
  margin-top: 14px;
  padding: 10px;
  border: 1px solid var(--brand-100, #dbe8ff);
  border-radius: 10px;
  background: var(--brand-50, #eef4ff);
}

.share-created-title {
  margin-bottom: 6px;
  color: var(--brand-700, #1f4fc4);
  font-size: 12px;
  font-weight: 600;
}

.share-created-row {
  display: flex;
  gap: 8px;
}

.share-url {
  flex: 1;
  min-width: 0;
  height: 32px;
  padding: 0 8px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 8px;
  background: #fff;
  font-size: 12px;
}

.share-copy-status {
  margin: 6px 0 0;
  color: var(--brand-600, #245bdb);
  font-size: 12px;
}

.share-error {
  margin-top: 10px;
  padding: 7px 10px;
  border: 1px solid #f5c2c7;
  border-radius: 8px;
  background: #fdf0f1;
  color: #b42318;
  font-size: 12.5px;
}

.share-links {
  margin-top: 16px;
}

.share-links h4 {
  margin: 0 0 8px;
  color: var(--text-muted, #8a919f);
  font-size: 12px;
  font-weight: 600;
}

.share-empty {
  padding: 10px 0;
  color: var(--text-muted, #8a919f);
  font-size: 12.5px;
}

.share-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.share-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--border, #e5e7eb);
  border-radius: 10px;
  background: var(--surface-soft, #f8f9fb);
}

.share-item-main {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.share-status {
  align-self: flex-start;
  padding: 0 7px;
  border-radius: 999px;
  background: #ecfdf3;
  color: #027a48;
  font-size: 11px;
  line-height: 18px;
}

.share-status.revoked,
.share-status.expired {
  background: #eef2f6;
  color: #5b6472;
}

.share-item-meta {
  color: var(--text-muted, #8a919f);
  font-size: 11.5px;
}

.share-revoke {
  flex-shrink: 0;
  padding: 4px 10px;
  font-size: 12px;
}
</style>
