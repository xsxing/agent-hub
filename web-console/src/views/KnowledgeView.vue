<script setup>
// 知识库页：创建私有/共享库，多文件异步入库，查看切块/任务状态。
import { computed, onMounted, ref } from "vue";
import { useRoute } from "vue-router";
import { useAuthStore } from "../stores/auth";
import {
  exhaustiveLabel,
  formatScore,
  retrievalModeLabel,
  scoreLabel,
} from "../knowledgeDisplay";
import {
  createKnowledgeBase,
  deleteKbDocument,
  deleteKnowledgeBase,
  getKnowledgeBase,
  getKnowledgeStatus,
  listKnowledgeBases,
  publishKnowledgeBase,
  searchKnowledge,
  uploadKbDocuments,
} from "../api/knowledge";

const route = useRoute();
const auth = useAuthStore();
const isAdmin = computed(() => auth.user?.role === "admin");

const kbs = ref([]);
const loading = ref(true);
const errorMessage = ref("");
const embedding = ref({ configured: true, model: "", dim: null });

const name = ref("");
const description = ref("");
const shared = ref(false);
const creating = ref(false);

const detail = ref(null);
const detailLoading = ref(false);
const uploading = ref(false);
const taskNotice = ref("");

// 详情抽屉内的直接检索
const searchQuery = ref("");
const searchTopK = ref(5);
const searchCandidateLimit = ref(20);
const searching = ref(false);
const searchError = ref("");
const searchChunks = ref([]);
const searchRetrieval = ref(null);
const searchPerformed = ref(false);

const mine = computed(() => kbs.value.filter((kb) => kb.owned));
const sharedKbs = computed(() => kbs.value.filter((kb) => kb.shared));
const others = computed(() =>
  kbs.value.filter((kb) => !kb.owned && !kb.shared)
);

async function load() {
  loading.value = true;
  errorMessage.value = "";
  try {
    const data = await listKnowledgeBases();
    kbs.value = Array.isArray(data) ? data : [];
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "加载知识库失败";
  } finally {
    loading.value = false;
  }
  try {
    embedding.value = await getKnowledgeStatus();
  } catch {
    embedding.value = { configured: false, model: "", dim: null };
  }
}

async function create() {
  const value = name.value.trim();
  if (!value || creating.value) return;
  creating.value = true;
  errorMessage.value = "";
  try {
    await createKnowledgeBase({
      name: value,
      description: description.value.trim(),
      visibility: isAdmin.value && shared.value ? "shared" : "private",
    });
    name.value = "";
    description.value = "";
    shared.value = false;
    await load();
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "创建失败";
  } finally {
    creating.value = false;
  }
}

// 递增后旧请求的结果会被丢弃，避免切换知识库后串结果
let searchRequestId = 0;

function resetSearch() {
  searchRequestId += 1;
  searchQuery.value = "";
  searchTopK.value = 5;
  searchCandidateLimit.value = 20;
  searching.value = false;
  searchError.value = "";
  searchChunks.value = [];
  searchRetrieval.value = null;
  searchPerformed.value = false;
}

async function open(kb) {
  resetSearch();
  detailLoading.value = true;
  try {
    detail.value = await getKnowledgeBase(kb.id);
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "读取知识库失败";
  } finally {
    detailLoading.value = false;
  }
}

function closeDetail() {
  resetSearch();
  detail.value = null;
}

async function refreshDetail() {
  if (!detail.value) return;
  detail.value = await getKnowledgeBase(detail.value.id);
}

function searchErrorText(error) {
  if (error && error.status === 503) {
    if (error.code === "embedding_not_configured") {
      return "检索不可用：未配置 embedding 服务，请启动 embedding 服务后重试。";
    }
    return "检索不可用：embedding 服务暂不可达，请稍后重试。";
  }
  return error && error.message ? error.message : "检索失败，请稍后重试";
}

async function runSearch() {
  if (!detail.value || searching.value) return;
  const query = searchQuery.value.trim();
  if (!query) {
    searchError.value = "请输入查询内容";
    return;
  }
  const topK = Number(searchTopK.value);
  if (!Number.isInteger(topK) || topK < 1 || topK > 10) {
    searchError.value = "top_k 需为 1-10 之间的整数";
    return;
  }
  const candidateLimit = Number(searchCandidateLimit.value);
  if (!Number.isInteger(candidateLimit) || candidateLimit < 1 || candidateLimit > 100) {
    searchError.value = "候选数需为 1-100 之间的整数";
    return;
  }
  const requestId = ++searchRequestId;
  searching.value = true;
  searchError.value = "";
  searchChunks.value = [];
  searchRetrieval.value = null;
  searchPerformed.value = false;
  try {
    const data = await searchKnowledge({
      kbIds: [detail.value.id],
      query,
      topK,
      candidateLimit,
    });
    if (requestId !== searchRequestId) return;
    searchChunks.value = data && Array.isArray(data.chunks) ? data.chunks : [];
    searchRetrieval.value = data && data.retrieval ? data.retrieval : null;
    searchPerformed.value = true;
  } catch (error) {
    if (requestId !== searchRequestId) return;
    searchError.value = searchErrorText(error);
  } finally {
    if (requestId === searchRequestId) searching.value = false;
  }
}

async function onFile(event) {
  const files = Array.from(event.target.files || []);
  event.target.value = "";
  if (files.length === 0 || !detail.value) return;
  uploading.value = true;
  errorMessage.value = "";
  taskNotice.value = "";
  try {
    const result = await uploadKbDocuments(detail.value.id, files);
    const created = result && Array.isArray(result.jobs) ? result.jobs.length : 0;
    const skipped = result && Array.isArray(result.skipped) ? result.skipped.length : 0;
    taskNotice.value = `已创建 ${created} 个任务${skipped ? `，跳过 ${skipped} 个已存在文件` : ""}。`;
    await refreshDetail();
    await load();
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "创建入库任务失败";
  } finally {
    uploading.value = false;
  }
}

async function removeDoc(doc) {
  if (!window.confirm(`删除文档「${doc.filename}」及其切块？`)) return;
  try {
    await deleteKbDocument(detail.value.id, doc.id);
    await refreshDetail();
    await load();
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "删除失败";
  }
}

async function removeKb(kb) {
  if (!window.confirm(`删除知识库「${kb.name}」及其全部文档？`)) return;
  try {
    await deleteKnowledgeBase(kb.id);
    if (detail.value && detail.value.id === kb.id) closeDetail();
    await load();
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "删除失败";
  }
}

async function publish(kb) {
  if (!window.confirm(`把「${kb.name}」发布为共享知识库？`)) return;
  try {
    await publishKnowledgeBase(kb.id);
    await load();
  } catch (error) {
    errorMessage.value = error && error.message ? error.message : "发布失败";
  }
}

function docStatusLabel(status) {
  return {
    queued: "排队中",
    ingesting: "入库中",
    ready: "已索引",
    failed: "失败",
    cancelled: "已取消",
  }[status] || status;
}

onMounted(async () => {
  await load();
  const kbId = route.query.kb;
  if (typeof kbId === "string" && kbId) {
    const found = kbs.value.find((item) => item.id === kbId);
    if (found) await open(found);
  }
});
</script>

<template>
  <main class="kb-page">
    <header class="kb-head">
      <div>
        <h1>知识库</h1>
        <p class="sub">
          上传 PDF、Word、Excel、CSV/TSV、HTML、JSON、Markdown 或纯文本，后台任务完成切块与
          BGE-M3 向量化；在助手会话里绑定后，agent 会通过 <code>search_knowledge</code> 检索并引用来源。
        </p>
      </div>
      <router-link to="/knowledge/tasks" class="btn btn-secondary">任务管理</router-link>
    </header>

    <div v-if="!embedding.configured" class="warn-bar" role="alert">
      未配置 embedding 服务，上传文档会返回 503。请启动
      <code>docker-compose.embedding.yml</code> 并设置
      <code>AGENT_EMBEDDING_BASE_URL</code>。
    </div>
    <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>

    <section class="create-card">
      <h2>新建知识库</h2>
      <div class="create-row">
        <input v-model="name" maxlength="100" placeholder="名称（如：退款政策）" />
        <input v-model="description" maxlength="1000" placeholder="描述（可选）" />
        <label v-if="isAdmin" class="shared">
          <input v-model="shared" type="checkbox" />
          共享
        </label>
        <button type="button" class="btn btn-primary" :disabled="creating || !name.trim()" @click="create">
          {{ creating ? "创建中…" : "创建" }}
        </button>
      </div>
    </section>

    <div v-if="loading" class="hint">正在加载知识库…</div>
    <template v-else>
      <section class="kb-section">
        <h2>我的知识库 <span class="count">{{ mine.length }}</span></h2>
        <div v-if="mine.length === 0" class="hint">还没有知识库，先创建一个。</div>
        <article v-for="kb in mine" :key="kb.id" class="kb-card">
          <div class="kb-main">
            <div class="kb-title">
              <strong>{{ kb.name }}</strong>
              <span class="badge">{{ kb.shared ? "共享" : "私有" }}</span>
              <span v-if="kb.status === 'disabled'" class="badge disabled">已停用</span>
              <code>{{ kb.embedding_model }} · {{ kb.embedding_dim }}d</code>
            </div>
            <p class="kb-desc">{{ kb.description || "无描述" }}</p>
          </div>
          <div class="kb-actions">
            <button type="button" class="btn btn-secondary" @click="open(kb)">文档</button>
            <button
              v-if="isAdmin && !kb.shared && kb.status === 'active'"
              type="button"
              class="btn btn-secondary"
              @click="publish(kb)"
            >
              发布共享
            </button>
            <button type="button" class="btn btn-secondary danger" @click="removeKb(kb)">
              删除
            </button>
          </div>
        </article>
      </section>

      <section class="kb-section">
        <h2>共享知识库 <span class="count">{{ sharedKbs.length }}</span></h2>
        <div v-if="sharedKbs.length === 0" class="hint">暂无共享知识库。</div>
        <article v-for="kb in sharedKbs" :key="kb.id" class="kb-card">
          <div class="kb-main">
            <div class="kb-title">
              <strong>{{ kb.name }}</strong>
              <span class="badge shared">共享</span>
              <code>{{ kb.embedding_model }} · {{ kb.embedding_dim }}d</code>
            </div>
            <p class="kb-desc">{{ kb.description || "无描述" }}</p>
          </div>
          <div class="kb-actions">
            <button type="button" class="btn btn-secondary" @click="open(kb)">文档</button>
            <button v-if="isAdmin" type="button" class="btn btn-secondary danger" @click="removeKb(kb)">
              删除
            </button>
          </div>
        </article>
      </section>

      <section v-if="isAdmin && others.length" class="kb-section">
        <h2>其他用户的私有知识库 <span class="count">{{ others.length }}</span></h2>
        <article v-for="kb in others" :key="kb.id" class="kb-card">
          <div class="kb-main">
            <div class="kb-title">
              <strong>{{ kb.name }}</strong>
              <span class="badge">私有</span>
            </div>
            <p class="kb-desc">{{ kb.description || "无描述" }}</p>
          </div>
          <div class="kb-actions">
            <button type="button" class="btn btn-secondary" @click="open(kb)">文档</button>
            <button
              v-if="kb.status === 'active'"
              type="button"
              class="btn btn-secondary"
              @click="publish(kb)"
            >
              发布共享
            </button>
            <button type="button" class="btn btn-secondary danger" @click="removeKb(kb)">
              删除
            </button>
          </div>
        </article>
      </section>
    </template>

    <div v-if="detail || detailLoading" class="drawer-backdrop" @click.self="closeDetail">
      <aside class="drawer">
        <header class="drawer-head">
          <div>
            <h2>{{ detail ? detail.name : "加载中…" }}</h2>
            <p v-if="detail" class="sub">
              {{ detail.shared ? "共享" : "私有" }} ·
              {{ detail.embedding_model }} · {{ detail.embedding_dim }} 维
            </p>
          </div>
          <button type="button" class="btn btn-secondary" @click="closeDetail">关闭</button>
        </header>
        <div v-if="detailLoading" class="hint">正在读取…</div>
        <template v-else-if="detail">
          <p class="kb-desc">{{ detail.description || "无描述" }}</p>
          <div class="upload-row">
            <input
              id="kb-file-input"
              class="file-input"
              type="file"
              multiple
              :disabled="uploading || detail.status !== 'active'"
              accept=".pdf,.docx,.md,.markdown,.xlsx,.csv,.tsv,.html,.htm,.json,.txt,.log,.yaml,.yml,.xml,.ini,.conf,.toml,.py,.js,.ts,.jsx,.tsx,.java,.go,.rs,.c,.h,.cpp,.hpp,.cs,.php,.rb,.sh,.sql,.css,.scss,.vue"
              @change="onFile"
            />
            <label
              for="kb-file-input"
              class="btn btn-primary upload-label"
              :class="{ disabled: uploading || detail.status !== 'active' }"
              :aria-disabled="uploading || detail.status !== 'active'"
            >
              {{ uploading ? "创建任务中…" : "上传文档" }}
            </label>
            <span class="hint-inline">
              支持 PDF/DOCX/Markdown/XLSX/CSV/TSV/HTML/JSON/纯文本，单文件 ≤20MB；
              可多选，后台任务入库；扫描 PDF 需先 OCR
            </span>
          </div>
          <div v-if="taskNotice" class="task-notice">
            {{ taskNotice }}
            <router-link to="/knowledge/tasks">查看任务</router-link>
          </div>
          <div v-if="errorMessage" class="error-bar" role="alert">{{ errorMessage }}</div>

          <section class="search-section">
            <h3>检索片段</h3>
            <form class="search-row" novalidate @submit.prevent="runSearch">
              <input
                v-model="searchQuery"
                type="text"
                maxlength="500"
                placeholder="输入查询，如：退款政策"
                :disabled="searching"
              />
              <label class="topk">
                <span>top_k</span>
                <input
                  v-model.number="searchTopK"
                  type="number"
                  min="1"
                  max="10"
                  step="1"
                  :disabled="searching"
                />
              </label>
              <label class="topk">
                <span>候选数</span>
                <input
                  v-model.number="searchCandidateLimit"
                  type="number"
                  min="1"
                  max="100"
                  step="1"
                  :disabled="searching"
                />
              </label>
              <button
                type="submit"
                class="btn btn-primary"
                :disabled="searching || !searchQuery.trim()"
              >
                {{ searching ? "检索中…" : "检索" }}
              </button>
            </form>
            <div v-if="searchError" class="error-bar" role="alert">{{ searchError }}</div>
            <div v-else-if="searching" class="hint">正在检索…</div>
            <template v-else-if="searchPerformed">
              <div v-if="searchRetrieval" class="retrieval-meta">
                <span class="badge mode">
                  {{ retrievalModeLabel(searchRetrieval.mode) }}
                </span>
                <span
                  v-if="Number.isInteger(searchRetrieval.candidates)"
                  class="retrieval-count"
                >
                  候选数 {{ searchRetrieval.candidates }}
                </span>
                <span v-if="exhaustiveLabel(searchRetrieval.exhaustive)" class="badge exhaustive">
                  {{ exhaustiveLabel(searchRetrieval.exhaustive) }}
                </span>
              </div>
              <div
                v-if="searchRetrieval && searchRetrieval.rerank === 'unavailable'"
                class="warn-bar"
                role="status"
              >
                重排服务暂不可用，已返回融合检索结果
              </div>
              <div v-if="searchChunks.length === 0" class="hint">
                没有找到相关片段。
              </div>
              <article
                v-for="chunk in searchChunks"
                :key="chunk.chunk_id"
                class="chunk-card"
              >
                <div class="chunk-head">
                  <strong>{{ chunk.filename }}</strong>
                  <span class="badge score">
                    {{ scoreLabel(searchRetrieval && searchRetrieval.score_kind) }}
                    {{ formatScore(chunk.score) }}
                  </span>
                </div>
                <div v-if="chunk.heading_path" class="chunk-heading">
                  {{ chunk.heading_path }}
                </div>
                <p class="chunk-content">{{ chunk.content }}</p>
              </article>
            </template>
          </section>

          <h3>文档 <span class="count">{{ detail.document_count }}</span></h3>
          <div v-if="!detail.documents || detail.documents.length === 0" class="hint">还没有文档。</div>
          <article v-for="doc in detail.documents" :key="doc.id" class="doc-card">
            <div>
              <strong>{{ doc.filename }}</strong>
              <div class="doc-meta">
                {{ docStatusLabel(doc.status) }} · {{ doc.chunk_count }} 块 · {{ doc.size }} 字节
              </div>
              <p v-if="doc.error" class="doc-error">{{ doc.error }}</p>
            </div>
            <button type="button" class="btn btn-secondary danger" @click="removeDoc(doc)">删除</button>
          </article>
        </template>
      </aside>
    </div>
  </main>
</template>

<style scoped>
.kb-page {
  max-width: 960px;
  margin: 0 auto;
  padding: 18px 16px 40px;
}

.kb-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.kb-head h1 {
  font-size: 18px;
  font-weight: 600;
}

.sub {
  margin-top: 4px;
  color: #8a919f;
  font-size: 12px;
  line-height: 1.5;
}

.create-card {
  margin: 14px 0 20px;
  padding: 12px 14px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
}

.create-card h2 {
  font-size: 14px;
  font-weight: 600;
  margin-bottom: 8px;
}

.create-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

.create-row input[type="text"],
.create-row input:not([type]) {
  flex: 1;
  min-width: 160px;
}

input {
  padding: 6px 9px;
  border: 1px solid #d0d3d9;
  border-radius: 6px;
  font-size: 13px;
}

.shared {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: #6b7280;
  font-size: 12px;
}

.kb-section {
  margin-top: 20px;
}

.kb-section h2 {
  font-size: 14px;
  font-weight: 600;
  margin-bottom: 8px;
}

.count {
  margin-left: 4px;
  color: #8a919f;
  font-weight: 400;
  font-size: 12px;
}

.kb-card {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 14px;
  margin-bottom: 8px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
}

.kb-main {
  min-width: 0;
}

.kb-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.kb-title code {
  color: #8a919f;
  font-size: 11px;
}

.badge {
  padding: 1px 6px;
  border-radius: 999px;
  background: #eef2ff;
  color: #4f46e5;
  font-size: 11px;
}

.badge.shared {
  background: #ecfdf3;
  color: #027a48;
}

.badge.disabled {
  background: #f3f4f6;
  color: #6b7280;
}

.kb-desc {
  margin-top: 4px;
  color: #4b5563;
  font-size: 13px;
  line-height: 1.5;
}

.kb-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  flex-shrink: 0;
}

.kb-actions .btn {
  padding: 4px 10px;
  font-size: 12px;
}

.danger {
  color: #b42318;
  border-color: #f5c2c7;
}

.hint {
  text-align: center;
  color: #8a919f;
  font-size: 13px;
  padding: 14px 0;
}

.hint-inline {
  color: #8a919f;
  font-size: 12px;
}

.warn-bar {
  margin: 8px 0;
  padding: 8px 12px;
  border: 1px solid #fde68a;
  border-radius: 6px;
  background: #fffbeb;
  color: #92400e;
  font-size: 13px;
}

.task-notice {
  margin: 8px 0;
  padding: 8px 12px;
  border: 1px solid #bbf7d0;
  border-radius: 6px;
  background: #f0fdf4;
  color: #166534;
  font-size: 13px;
}

.task-notice a {
  margin-left: 8px;
  color: #15803d;
  text-decoration: underline;
}

.error-bar {
  margin: 8px 0;
  padding: 8px 12px;
  border: 1px solid #f5c2c7;
  border-radius: 6px;
  background: #fdf0f1;
  color: #b42318;
  font-size: 13px;
}

.drawer-backdrop {
  position: fixed;
  inset: 0;
  z-index: 50;
  display: flex;
  justify-content: flex-end;
  background: rgba(15, 23, 42, 0.3);
}

.drawer {
  width: min(560px, 100%);
  height: 100%;
  overflow-y: auto;
  padding: 18px 20px 40px;
  background: #fff;
  box-shadow: -8px 0 30px rgba(15, 23, 42, 0.18);
}

.drawer-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.drawer-head h2 {
  font-size: 16px;
  font-weight: 600;
}

.upload-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 14px 0;
}

.file-input {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

.upload-label {
  cursor: pointer;
}

.upload-label.disabled {
  opacity: 0.55;
  cursor: not-allowed;
  pointer-events: none;
}

.drawer h3 {
  font-size: 14px;
  font-weight: 600;
  margin-top: 16px;
}

.doc-card {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  margin-top: 8px;
  border: 1px solid #eef0f3;
  border-radius: 8px;
  background: #fafbfc;
}

.doc-meta {
  margin-top: 3px;
  color: #8a919f;
  font-size: 12px;
}

.doc-error {
  margin-top: 4px;
  color: #b42318;
  font-size: 12px;
}

.search-section {
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid #eef0f3;
}

.search-section h3 {
  margin-top: 0;
}

.search-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.search-row > input {
  flex: 1;
  min-width: 120px;
}

.topk {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: #6b7280;
  font-size: 12px;
  white-space: nowrap;
}

.topk input {
  width: 56px;
}

.chunk-card {
  padding: 10px 12px;
  margin-top: 8px;
  border: 1px solid #eef0f3;
  border-radius: 8px;
  background: #fafbfc;
}

.chunk-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.chunk-head strong {
  font-size: 13px;
  word-break: break-all;
}

.badge.score {
  background: #eef2ff;
  color: #4f46e5;
  flex-shrink: 0;
}

.badge.mode {
  background: #f3f4f6;
  color: #374151;
}

.badge.exhaustive {
  background: #fef3c7;
  color: #92400e;
}

.retrieval-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin: 8px 0;
  color: #6b7280;
  font-size: 12px;
}

.chunk-heading {
  margin-top: 4px;
  color: #8a919f;
  font-size: 12px;
}

.chunk-content {
  margin-top: 6px;
  color: #374151;
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
