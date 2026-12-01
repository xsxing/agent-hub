// 工作区相关弹窗（删除确认 / 移动会话 / 文件抽屉）的共享状态与动作。
// ChatView、ResumeView、AgentView 复用，避免三处重复实现（tasks 5.2–5.4）。
import { computed, ref } from "vue";
import { useWorkspaceStore } from "../stores/workspace";

/**
 * @param {object} options
 * @param {string} options.agent 当前页面的 agent（移动会话时作为默认 agent）
 * @param {() => string} options.currentSessionId 当前打开会话 id（用于移动后的上下文同步）
 */
export function useWorkspacePanels({ agent, currentSessionId }) {
  const store = useWorkspaceStore();
  // agent 支持传入函数：/agents/:name 在同一组件实例内切换时取最新值
  const resolveAgent = () => (typeof agent === "function" ? agent() : agent);

  const actionError = ref("");

  const deleteTarget = ref(null);
  const deleteBusy = ref(false);
  const deleteError = ref("");

  const moveTarget = ref(null);
  const moveBusy = ref(false);
  const moveError = ref("");

  const renameTarget = ref(null);
  const renameBusy = ref(false);
  const renameError = ref("");

  const filesOpen = ref(false);

  // 删除弹窗里展示待删除工作区的会话（仅当它就是当前选中的工作区时可用）
  const deleteSessions = computed(() => {
    if (!deleteTarget.value) return [];
    return deleteTarget.value.id === store.selectedWorkspaceId
      ? store.sessions
      : [];
  });

  function errorText(error, fallback) {
    return error && error.message ? error.message : fallback;
  }

  async function createWorkspace(name) {
    actionError.value = "";
    try {
      await store.createWorkspace(name);
      return true;
    } catch (error) {
      actionError.value = errorText(error, "新建工作区失败");
      return false;
    }
  }

  async function renameWorkspace(id, name) {
    actionError.value = "";
    try {
      await store.renameWorkspace(id, name);
      return true;
    } catch (error) {
      actionError.value = errorText(error, "重命名工作区失败");
      return false;
    }
  }

  // —— 删除工作区 ——

  function requestDelete(workspace) {
    if (!workspace || workspace.isDefault) return;
    deleteError.value = "";
    deleteTarget.value = workspace;
  }

  function closeDelete() {
    if (deleteBusy.value) return;
    deleteTarget.value = null;
    deleteError.value = "";
  }

  async function confirmDelete(confirmName) {
    const target = deleteTarget.value;
    if (!target || deleteBusy.value) return;
    deleteBusy.value = true;
    deleteError.value = "";
    try {
      await store.deleteWorkspace(target.id, confirmName);
      deleteTarget.value = null;
    } catch (error) {
      deleteError.value = errorText(error, "删除工作区失败");
    } finally {
      deleteBusy.value = false;
    }
  }

  // —— 移动会话 ——

  function requestMove(session) {
    if (!session) return;
    moveError.value = "";
    moveTarget.value = session;
  }

  function closeMove() {
    if (moveBusy.value) return;
    moveTarget.value = null;
    moveError.value = "";
  }

  async function confirmMove(workspaceId) {
    const session = moveTarget.value;
    if (!session || !workspaceId || moveBusy.value) return;
    const sid = session.sessionId || session.session_id;
    moveBusy.value = true;
    moveError.value = "";
    try {
      await store.moveSession(session.agent || resolveAgent(), sid, workspaceId);
      moveTarget.value = null;
      // 移动的是当前打开的会话：保持它打开，并把 URL 切到目标工作区
      const active = typeof currentSessionId === "function" ? currentSessionId() : "";
      if (active && active === sid) {
        await store.selectWorkspace(workspaceId, { syncUrl: false });
        store.syncUrl(sid);
      } else {
        await store.loadSessions();
      }
    } catch (error) {
      moveError.value = errorText(error, "移动会话失败");
    } finally {
      moveBusy.value = false;
    }
  }

  // —— 重命名会话 ——

  function requestRename(session) {
    if (!session) return;
    renameError.value = "";
    renameTarget.value = session;
  }

  function closeRename() {
    if (renameBusy.value) return;
    renameTarget.value = null;
    renameError.value = "";
  }

  async function confirmRename(title) {
    const session = renameTarget.value;
    if (!session || renameBusy.value) return;
    const sid = session.sessionId || session.session_id;
    const trimmed = String(title || "").trim();
    if (!sid || !trimmed || trimmed.length > 80) {
      renameError.value = "标题需为 1..80 个字符";
      return;
    }
    renameBusy.value = true;
    renameError.value = "";
    try {
      await store.renameSession(session.agent || resolveAgent(), sid, trimmed);
      renameTarget.value = null;
    } catch (error) {
      renameError.value = errorText(error, "重命名会话失败");
    } finally {
      renameBusy.value = false;
    }
  }

  // —— 文件抽屉 ——

  function openFiles() {
    if (!store.selectedWorkspaceId) return;
    filesOpen.value = true;
  }

  function closeFiles() {
    filesOpen.value = false;
  }

  return {
    store,
    actionError,
    deleteTarget,
    deleteBusy,
    deleteError,
    deleteSessions,
    moveTarget,
    moveBusy,
    moveError,
    renameTarget,
    renameBusy,
    renameError,
    filesOpen,
    createWorkspace,
    renameWorkspace,
    requestDelete,
    closeDelete,
    confirmDelete,
    requestMove,
    closeMove,
    confirmMove,
    requestRename,
    closeRename,
    confirmRename,
    openFiles,
    closeFiles,
  };
}
