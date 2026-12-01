// 工作区壳层逻辑（design.md D8/D9，tasks 5.1–5.4）：
// - 初始化工作区列表并决定当前工作区（query > 默认工作区）
// - 仅从 ?workspace=&session= 恢复会话（不做旧 localStorage 会话兼容）
// - URL 中的会话不存在 / 属于其他工作区 / 其他 agent 时，展示明确错误并回退到新会话
// - 切换工作区时清空当前会话；会话创建/清空时同步 ?workspace=&session=
// - 侧栏加载失败不阻塞主聊天区（错误由 store 暴露给侧栏展示）
import { computed, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ApiError } from "../api";
import { getSessionMeta } from "../api/workspaces";
import { useWorkspaceStore } from "../stores/workspace";

/** 由 agent 名称得到页面路由（chat/resume 是固定页面，其余走 /agents/:name） */
export function sessionRoute(agent, workspaceId = "", sessionId = "") {
  const path =
    agent === "chat"
      ? "/chat"
      : agent === "resume"
        ? "/resume"
        : `/agents/${encodeURIComponent(agent || "")}`;
  const query = {};
  if (workspaceId) query.workspace = workspaceId;
  if (sessionId) query.session = sessionId;
  return { path, query };
}

function queryString(value) {
  return typeof value === "string" ? value : "";
}

/**
 * @param {object} options
 * @param {string} options.agent 当前页面的 agent 名称
 * @param {object} options.conversation useConversation() 的返回值
 */
export function useWorkspaceShell({ agent, conversation }) {
  const store = useWorkspaceStore();
  const route = useRoute();
  const router = useRouter();

  const initializing = ref(true);
  const resolving = ref(false);
  const actionError = ref("");
  const sessionError = ref("");

  const workspaces = computed(() => store.workspaces);
  const sessions = computed(() => store.sessions);
  const selectedWorkspaceId = computed(() => store.selectedWorkspaceId);
  const selectedWorkspace = computed(() => store.selectedWorkspace);
  const loadingWorkspaces = computed(() => store.loadingWorkspaces);
  const loadingSessions = computed(() => store.loadingSessions);
  const workspacesError = computed(() => store.workspacesError);
  const sessionsError = computed(() => store.sessionsError);

  function setActionError(error, fallback) {
    actionError.value =
      error && error.message ? error.message : fallback || "操作失败";
  }

  function clearActionError() {
    actionError.value = "";
  }

  /**
   * 无效 URL 会话的统一降级：提示错误、清空当前会话、保留工作区并移除 ?session=。
   */
  function fallbackToNewSession(message) {
    sessionError.value = message;
    conversation.startNew();
    store.syncUrl("");
  }

  /**
   * 解析并加载 URL / 侧栏指定的会话。
   * 会话必须属于当前选中的工作区且 agent 匹配；否则回退到新会话。
   */
  async function resolveAndLoad(sessionId) {
    const sid = typeof sessionId === "string" ? sessionId : "";
    if (!sid) return;
    resolving.value = true;
    sessionError.value = "";
    let meta = null;
    try {
      const data = await getSessionMeta(agent, sid);
      meta =
        data && data.session && typeof data.session === "object"
          ? data.session
          : data;
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        fallbackToNewSession("会话不存在或已被删除，已开始新会话。");
      } else {
        fallbackToNewSession("会话信息读取失败，已开始新会话。");
      }
      resolving.value = false;
      return;
    }

    const metaAgent =
      meta && typeof meta.agent === "string" ? meta.agent : "";
    const workspaceId =
      meta && (meta.workspace_id || meta.workspaceId)
        ? String(meta.workspace_id || meta.workspaceId)
        : "";

    if (metaAgent && metaAgent !== agent) {
      fallbackToNewSession("该会话属于其他助手，已开始新会话。");
      resolving.value = false;
      return;
    }
    if (
      workspaceId &&
      workspaceId !== store.selectedWorkspaceId
    ) {
      fallbackToNewSession("该会话不属于当前工作区，已开始新会话。");
      resolving.value = false;
      return;
    }

    store.syncUrl(sid);
    if (conversation.sessionId.value !== sid) {
      await conversation.loadSession(sid);
      // loadSession 遇到 404 会清空 sessionId：给出明确提示并回到新会话
      if (conversation.sessionId.value !== sid) {
        fallbackToNewSession("会话不存在或已被删除，已开始新会话。");
      }
    }
    resolving.value = false;
  }

  /** 首次挂载：加载工作区 → 选定工作区 → 仅按 query 恢复会话 */
  async function initialize() {
    initializing.value = true;
    try {
      await store.loadWorkspaces();
      const wsQuery = queryString(route.query.workspace);
      if (wsQuery && store.hasWorkspace(wsQuery)) {
        if (wsQuery !== store.selectedWorkspaceId) {
          await store.selectWorkspace(wsQuery, { syncUrl: false });
        } else if (!store.sessions.length) {
          await store.loadSessions({ silent: true });
        }
      } else {
        // 无 query 或工作区已失效：回退默认工作区
        const fallback = store.resolveInitialWorkspace("");
        if (fallback && fallback !== store.selectedWorkspaceId) {
          await store.selectWorkspace(fallback, { syncUrl: false });
        } else if (fallback) {
          await store.loadSessions({ silent: true });
        }
      }

      const sid = queryString(route.query.session);
      if (sid) {
        await resolveAndLoad(sid);
      } else if (store.selectedWorkspaceId) {
        store.syncUrl("");
      }
    } finally {
      initializing.value = false;
    }
  }

  /** 侧栏切换工作区：清空当前会话，刷新会话列表并同步 URL */
  async function selectWorkspace(id) {
    if (!id) return;
    clearActionError();
    sessionError.value = "";
    if (id === store.selectedWorkspaceId) {
      store.syncUrl("");
      return;
    }
    conversation.startNew();
    const ok = await store.selectWorkspace(id);
    if (!ok) actionError.value = "工作区不存在或已删除";
  }

  /** 侧栏点击会话：同 agent 直接加载，跨 agent 跳转到对应页面 */
  async function openSession(session) {
    const sid =
      typeof session === "string"
        ? session
        : session && (session.sessionId || session.session_id);
    if (!sid) return;
    const targetAgent =
      session && typeof session.agent === "string" && session.agent
        ? session.agent
        : agent;
    const targetWorkspace =
      (session && (session.workspaceId || session.workspace_id)) || "";
    if (targetAgent !== agent) {
      router.push(
        sessionRoute(
          targetAgent,
          targetWorkspace || store.selectedWorkspaceId,
          sid
        )
      );
      return;
    }
    clearActionError();
    sessionError.value = "";
    const wsId = targetWorkspace || store.selectedWorkspaceId;
    if (wsId && wsId !== store.selectedWorkspaceId) {
      // 侧栏只列出当前工作区的会话；出现不一致说明数据已过期
      fallbackToNewSession("该会话不属于当前工作区，已开始新会话。");
      return;
    }
    // 统一走元数据校验：确认会话仍存在且属于当前工作区
    await resolveAndLoad(sid);
  }

  /** 新建会话：只清空当前会话，首次发送时再带 workspace_id 建库 */
  function newSession() {
    clearActionError();
    sessionError.value = "";
    conversation.startNew();
    store.syncUrl("");
  }

  async function refreshSessions({ silent = true } = {}) {
    await store.loadSessions({ silent });
  }

  async function refreshWorkspaces() {
    await store.loadWorkspaces();
  }

  function retryWorkspaces() {
    sessionError.value = "";
    return store.loadWorkspaces();
  }

  function retrySessions() {
    return store.loadSessions();
  }

  // 会话 id 变化（首次发送建库 / 清空）→ 同步 query 并刷新侧栏
  watch(
    () => conversation.sessionId.value,
    (sid) => {
      if (initializing.value) return;
      if (sid) {
        store.syncUrl(sid);
        store.loadSessions({ silent: true });
      } else {
        store.syncUrl("");
      }
    }
  );

  // 浏览器前进/后退或外部链接改变 query → 应用对应工作区与会话
  watch(
    () => [route.query.workspace, route.query.session],
    async () => {
      if (initializing.value) return;
      const wsQuery = queryString(route.query.workspace);
      const sid = queryString(route.query.session);
      if (wsQuery && wsQuery !== store.selectedWorkspaceId) {
        // 用户切换工作区：清除上一次会话错误
        sessionError.value = "";
        if (store.hasWorkspace(wsQuery)) {
          if (conversation.sessionId.value) conversation.startNew();
          await store.selectWorkspace(wsQuery, { syncUrl: false });
        } else {
          // 工作区不存在：回退默认工作区并清掉可能残留的 session
          const fallback = store.resolveInitialWorkspace("");
          if (fallback) {
            await store.selectWorkspace(fallback, { syncUrl: false });
            if (sid) {
              fallbackToNewSession(
                "该工作区不存在，已回到默认工作区并开始新会话。"
              );
            } else {
              store.syncUrl("");
            }
          }
          return;
        }
      } else if (!wsQuery && store.selectedWorkspaceId) {
        // 无 query（例如顶部导航进入）：补全为当前选择
        if (!sid) store.syncUrl("");
      }
      if (sid) {
        if (sid !== conversation.sessionId.value) await resolveAndLoad(sid);
      } else if (conversation.sessionId.value) {
        conversation.startNew();
      }
    }
  );

  return {
    store,
    workspaces,
    sessions,
    selectedWorkspaceId,
    selectedWorkspace,
    loadingWorkspaces,
    loadingSessions,
    workspacesError,
    sessionsError,
    initializing,
    resolving,
    actionError,
    sessionError,
    clearActionError,
    initialize,
    selectWorkspace,
    openSession,
    newSession,
    resolveAndLoad,
    refreshSessions,
    refreshWorkspaces,
    retryWorkspaces,
    retrySessions,
    setActionError,
  };
}
