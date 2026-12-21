// 会话侧栏搜索组合式函数：
// - 输入防抖（默认 300ms）后调用 GET /api/sessions/search；
// - 请求代次防竞态：清空/继续输入/切换工作区后丢弃迟到响应；
// - 清空查询立即恢复普通会话列表（结果、错误、加载态一并复位）。
import { computed, ref, watch } from "vue";

export const SEARCH_DEBOUNCE_MS = 300;

/** 归一化搜索响应（兼容直接数组 / items / results 形状）。 */
export function normalizeSearchResponse(data) {
  const raw = Array.isArray(data)
    ? data
    : data && Array.isArray(data.items)
      ? data.items
      : data && Array.isArray(data.results)
        ? data.results
        : [];
  const items = raw.map(normalizeSearchResult).filter(Boolean);
  const totalValue = Number(data && data.total);
  const total = Number.isFinite(totalValue) && totalValue >= 0 ? totalValue : items.length;
  return { items, total };
}

/** 单条搜索结果归一化；id 缺失返回 null。 */
export function normalizeSearchResult(raw) {
  if (!raw || typeof raw !== "object") return null;
  const id = raw.session_id || raw.sessionId || raw.id;
  if (!id) return null;
  const matchCount = Number(raw.match_count ?? raw.matchCount);
  return {
    sessionId: String(id),
    agent: typeof raw.agent === "string" ? raw.agent : "",
    workspaceId:
      typeof raw.workspace_id === "string"
        ? raw.workspace_id
        : typeof raw.workspaceId === "string"
          ? raw.workspaceId
          : "",
    title: typeof raw.title === "string" && raw.title ? raw.title : "新会话",
    snippet: typeof raw.snippet === "string" ? raw.snippet : "",
    matchCount: Number.isFinite(matchCount) ? matchCount : 0,
    updatedAt: raw.updated_at || raw.updatedAt || "",
  };
}

/**
 * @param {object} options
 * @param {(params: object) => Promise<any>} options.search
 * @param {() => string} [options.getWorkspaceId]
 * @param {() => string} [options.getAgent]
 * @param {number} [options.debounceMs]
 */
export function useSessionSearch({
  search,
  getWorkspaceId,
  getAgent,
  debounceMs = SEARCH_DEBOUNCE_MS,
} = {}) {
  const query = ref("");
  const results = ref([]);
  const total = ref(0);
  const loading = ref(false);
  const error = ref("");
  const active = computed(() => query.value.trim().length > 0);

  let timer = null;
  let token = 0;
  let disposed = false;

  function cancelPending() {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  }

  async function execute(text, requestToken) {
    if (typeof search !== "function") {
      if (requestToken === token) {
        loading.value = false;
        error.value = "搜索服务不可用";
      }
      return;
    }
    const params = { q: text };
    const workspaceId =
      typeof getWorkspaceId === "function" ? getWorkspaceId() : "";
    if (typeof workspaceId === "string" && workspaceId) {
      params.workspace_id = workspaceId;
    }
    const agent = typeof getAgent === "function" ? getAgent() : "";
    if (typeof agent === "string" && agent) params.agent = agent;
    try {
      const data = await search(params);
      if (disposed || requestToken !== token) return;
      const normalized = normalizeSearchResponse(data);
      results.value = normalized.items;
      total.value = normalized.total;
      error.value = "";
    } catch (err) {
      if (disposed || requestToken !== token) return;
      error.value = err && err.message ? err.message : "会话搜索失败";
      results.value = [];
      total.value = 0;
    } finally {
      if (!disposed && requestToken === token) loading.value = false;
    }
  }

  function schedule() {
    cancelPending();
    token += 1;
    const requestToken = token;
    const text = query.value.trim();
    if (!text) {
      results.value = [];
      total.value = 0;
      loading.value = false;
      error.value = "";
      return;
    }
    loading.value = true;
    error.value = "";
    timer = setTimeout(() => {
      timer = null;
      void execute(text, requestToken);
    }, debounceMs);
  }

  /** 立即重试当前查询（跳过防抖）。 */
  function retry() {
    const text = query.value.trim();
    if (!text) return;
    cancelPending();
    token += 1;
    loading.value = true;
    error.value = "";
    void execute(text, token);
  }

  function clear() {
    query.value = "";
  }

  function dispose() {
    disposed = true;
    cancelPending();
    token += 1;
  }

  watch(query, schedule, { flush: "sync" });

  return {
    query,
    results,
    total,
    loading,
    error,
    active,
    retry,
    clear,
    dispose,
  };
}
