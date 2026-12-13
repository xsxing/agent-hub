// 工作区 Pinia store（design.md D8）：
// - 工作区列表 / 当前选中工作区（localStorage + URL query 同步）
// - 当前工作区的会话列表与加载/错误状态
// - 工作区 CRUD、会话移动、文件列表/上传/下载/删除的封装
//
// URL 同步通过 configureWorkspaceRouter 注入 vue-router 实例完成，
// 避免 store 与 router 之间的静态循环 import。
import { defineStore } from "pinia";
import {
  createWorkspace as createWorkspaceApi,
  deleteWorkspace as deleteWorkspaceApi,
  deleteWorkspaceFile as deleteWorkspaceFileApi,
  downloadWorkspaceFile,
  listWorkspaceFiles,
  listWorkspaceSessions,
  listWorkspaces as listWorkspacesApi,
  moveSessionToWorkspace,
  renameWorkspace as renameWorkspaceApi,
  uploadWorkspaceFiles,
} from "../api/workspaces";
import { renameSession as renameSessionApi } from "../api/agent";

export const WORKSPACE_STORAGE_KEY = "agent_runtime_workspace_id";

let routerRef = null;
// 并发加载工作区时共享同一个 Promise，避免侧栏与页面各自触发重复请求
let workspacesInFlight = null;
// 会话列表请求代次：切换工作区后丢弃迟到响应
let sessionsToken = 0;

/** main.js 在路由创建后注入：让 store 能同步 ?workspace=&session= */
export function configureWorkspaceRouter(router) {
  routerRef = router;
}

function toCount(value) {
  if (value === null || value === undefined || value === "") return null;
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

function unwrap(data, key) {
  if (data && typeof data === "object" && data[key] && typeof data[key] === "object") {
    return data[key];
  }
  return data;
}

/** 工作区归一化：兼容 snake_case / camelCase / usage 嵌套字段 */
export function normalizeWorkspace(raw) {
  if (!raw || typeof raw !== "object") return null;
  const id = raw.id || raw.workspace_id || raw.workspaceId;
  if (!id) return null;
  const usage = raw.usage && typeof raw.usage === "object" ? raw.usage : {};
  return {
    id: String(id),
    name: typeof raw.name === "string" && raw.name ? raw.name : "未命名工作区",
    isDefault:
      raw.is_default === true || raw.isDefault === true || raw.default === true,
    sessionCount: toCount(
      raw.session_count ?? raw.sessionCount ?? usage.session_count ?? usage.sessions
    ),
    fileCount: toCount(
      raw.file_count ?? raw.fileCount ?? usage.file_count ?? usage.files
    ),
    bytesUsed: toCount(
      raw.bytes_used ??
        raw.bytesUsed ??
        raw.bytes ??
        usage.bytes_used ??
        usage.bytes ??
        usage.total_bytes
    ),
    createdAt: raw.created_at || raw.createdAt || "",
    updatedAt: raw.updated_at || raw.updatedAt || "",
  };
}

/** 会话列表项归一化 */
export function normalizeSession(raw) {
  if (!raw || typeof raw !== "object") return null;
  const id = raw.session_id || raw.sessionId || raw.id;
  if (!id) return null;
  return {
    sessionId: String(id),
    agent: typeof raw.agent === "string" ? raw.agent : "",
    workspaceId: raw.workspace_id || raw.workspaceId || "",
    title: typeof raw.title === "string" && raw.title ? raw.title : "新会话",
    createdAt: raw.created_at || raw.createdAt || "",
    updatedAt: raw.updated_at || raw.updatedAt || raw.created_at || "",
    messageCount: toCount(raw.message_count ?? raw.messageCount),
  };
}

function normalizeEntry(raw, basePath) {
  if (!raw || typeof raw !== "object") return null;
  const name = String(raw.name || raw.filename || "");
  if (!name) return null;
  const isDir =
    raw.is_dir === true ||
    raw.isDir === true ||
    raw.type === "dir" ||
    raw.type === "directory" ||
    raw.kind === "dir" ||
    raw.kind === "directory";
  const rel = raw.path || (basePath ? `${basePath}/${name}` : name);
  return {
    name,
    path: String(rel),
    isDir,
    size: isDir ? null : toCount(raw.size),
    modifiedAt:
      raw.modified_at ||
      raw.modifiedAt ||
      raw.mtime ||
      raw.updated_at ||
      "",
  };
}

function normalizeFiles(data, fallbackPath) {
  const payload = unwrap(data, "files");
  const rawEntries = Array.isArray(payload)
    ? payload
    : (payload && (payload.entries || payload.items)) || [];
  const usage = (payload && payload.usage) || {};
  const rawPath = (payload && payload.path) || fallbackPath || "";
  // 后端根目录返回 "."，前端统一用空字符串表示根
  const path = rawPath === "." ? "" : String(rawPath);
  return {
    path,
    truncated: Boolean(payload && payload.truncated),
    entries: rawEntries
      .map((item) => normalizeEntry(item, path))
      .filter(Boolean),
    usage: {
      files: toCount(
        usage.files ?? usage.file_count ?? usage.count ?? payload?.file_count
      ),
      bytes: toCount(
        usage.bytes ??
          usage.bytes_used ??
          usage.total_bytes ??
          usage.used_bytes ??
          payload?.bytes_used
      ),
      maxFiles: toCount(
        usage.max_files ??
          usage.maxFiles ??
          usage.file_limit ??
          payload?.max_files ??
          payload?.max_workspace_files
      ),
      maxBytes: toCount(
        usage.max_bytes ??
          usage.maxBytes ??
          usage.byte_limit ??
          payload?.max_bytes ??
          payload?.max_workspace_bytes
      ),
    },
  };
}

function readStoredWorkspaceId() {
  try {
    return window.localStorage.getItem(WORKSPACE_STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

function persistWorkspaceId(id) {
  try {
    if (id) window.localStorage.setItem(WORKSPACE_STORAGE_KEY, id);
    else window.localStorage.removeItem(WORKSPACE_STORAGE_KEY);
  } catch {
    // localStorage 不可用时只保留内存态
  }
}

function triggerDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename || "download";
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export const useWorkspaceStore = defineStore("workspace", {
  state: () => ({
    workspaces: [],
    selectedWorkspaceId: "",
    sessions: [],

    loadingWorkspaces: false,
    workspacesLoaded: false,
    workspacesError: "",

    loadingSessions: false,
    sessionsError: "",

    // 文件浏览器状态（同一时刻只展示一个工作区的一个目录）
    files: [],
    filesPath: "",
    // 当前文件列表的会话作用域：粘贴附件（pasted/<session_id>/）需要带到
    // 列表/下载/删除请求里；普通目录为空字符串。
    filesSessionId: "",
    filesTruncated: false,
    filesUsage: null,
    filesLoading: false,
    filesError: "",
    uploading: false,
  }),

  getters: {
    selectedWorkspace(state) {
      return (
        state.workspaces.find((item) => item.id === state.selectedWorkspaceId) ||
        null
      );
    },
    defaultWorkspace(state) {
      return state.workspaces.find((item) => item.isDefault) || null;
    },
  },

  actions: {
    hasWorkspace(id) {
      return this.workspaces.some((item) => item.id === id);
    },

    readStoredWorkspaceId() {
      return readStoredWorkspaceId();
    },

    /** 无 query / localStorage 命中时依次回退到默认工作区、列表第一项 */
    resolveInitialWorkspace(queryWorkspaceId = "") {
      const candidates = [
        queryWorkspaceId,
        readStoredWorkspaceId(),
        this.defaultWorkspace ? this.defaultWorkspace.id : "",
        this.workspaces.length ? this.workspaces[0].id : "",
      ];
      return candidates.find((id) => id && this.hasWorkspace(id)) || "";
    },

    /** 同步 ?workspace=&session=，保留其他 query 参数；相同则不作导航 */
    syncUrl(sessionId = "") {
      if (!routerRef) return;
      const current = routerRef.currentRoute.value;
      if (!current) return;
      const currentQuery = { ...(current.query || {}) };
      const next = { ...currentQuery };
      if (this.selectedWorkspaceId) next.workspace = this.selectedWorkspaceId;
      else delete next.workspace;
      if (sessionId) next.session = String(sessionId);
      else delete next.session;
      const same =
        String(currentQuery.workspace || "") === String(next.workspace || "") &&
        String(currentQuery.session || "") === String(next.session || "");
      if (same) return;
      routerRef
        .replace({ path: current.path, hash: current.hash, query: next })
        .catch(() => {
          // 重复导航等错误忽略：状态已经同步
        });
    },

    async loadWorkspaces({ silent = false } = {}) {
      if (workspacesInFlight) return workspacesInFlight;
      this.loadingWorkspaces = true;
      if (!silent) this.workspacesError = "";
      workspacesInFlight = (async () => {
        try {
          const data = await listWorkspacesApi();
          const raw = Array.isArray(data)
            ? data
            : (data && (data.workspaces || data.items)) || [];
          this.workspaces = raw.map(normalizeWorkspace).filter(Boolean);
          this.workspacesLoaded = true;
          // 选中的工作区已不存在：清空，由调用方回退默认
          if (
            this.selectedWorkspaceId &&
            !this.hasWorkspace(this.selectedWorkspaceId)
          ) {
            this.selectedWorkspaceId = "";
          }
        } catch (error) {
          this.workspacesError =
            error && error.message ? error.message : "工作区加载失败";
        } finally {
          this.loadingWorkspaces = false;
        }
      })();
      try {
        await workspacesInFlight;
      } finally {
        workspacesInFlight = null;
      }
    },

    /**
     * 选中工作区：持久化、加载会话列表并（默认）同步 URL。
     * @param {string} id
     * @param {{persist?: boolean, syncUrl?: boolean, sessionId?: string}} options
     */
    async selectWorkspace(
      id,
      { persist = true, syncUrl = true, sessionId = "" } = {}
    ) {
      if (!id || !this.hasWorkspace(id)) return false;
      const changed = this.selectedWorkspaceId !== id;
      this.selectedWorkspaceId = id;
      if (persist) persistWorkspaceId(id);
      if (changed) {
        this.sessions = [];
        this.sessionsError = "";
        this.clearFiles();
      }
      await this.loadSessions();
      if (syncUrl) this.syncUrl(sessionId);
      return true;
    },

    async loadSessions({ silent = false } = {}) {
      const workspaceId = this.selectedWorkspaceId;
      if (!workspaceId) {
        this.sessions = [];
        this.sessionsError = "";
        return;
      }
      const token = ++sessionsToken;
      this.loadingSessions = true;
      if (!silent) this.sessionsError = "";
      try {
        const data = await listWorkspaceSessions(workspaceId);
        if (token !== sessionsToken || this.selectedWorkspaceId !== workspaceId) {
          return;
        }
        const raw = Array.isArray(data)
          ? data
          : (data && (data.sessions || data.items)) || [];
        this.sessions = raw
          .map(normalizeSession)
          .filter(Boolean)
          .sort((a, b) => {
            const at = Date.parse(a.updatedAt) || 0;
            const bt = Date.parse(b.updatedAt) || 0;
            return bt - at;
          });
      } catch (error) {
        if (token !== sessionsToken) return;
        this.sessionsError =
          error && error.message ? error.message : "会话列表加载失败";
        this.sessions = [];
      } finally {
        if (token === sessionsToken) this.loadingSessions = false;
      }
    },

    async createWorkspace(name) {
      const trimmed = String(name || "").trim();
      if (!trimmed) throw new Error("工作区名称不能为空");
      const data = await createWorkspaceApi(trimmed);
      const normalized = normalizeWorkspace(unwrap(data, "workspace"));
      const workspace =
        normalized || { id: "", name: trimmed, isDefault: false };
      // 新建工作区必然是空的；后端创建响应不含计数
      if (workspace.sessionCount === null || workspace.sessionCount === undefined) {
        workspace.sessionCount = 0;
      }
      if (workspace.fileCount === null || workspace.fileCount === undefined) {
        workspace.fileCount = 0;
      }
      if (workspace.bytesUsed === null || workspace.bytesUsed === undefined) {
        workspace.bytesUsed = 0;
      }
      if (workspace.id && !this.hasWorkspace(workspace.id)) {
        this.workspaces.push(workspace);
      }
      if (workspace.id) {
        await this.selectWorkspace(workspace.id);
      }
      return workspace;
    },

    async renameWorkspace(id, name) {
      const trimmed = String(name || "").trim();
      if (!trimmed) throw new Error("工作区名称不能为空");
      const data = await renameWorkspaceApi(id, trimmed);
      const normalized =
        normalizeWorkspace(unwrap(data, "workspace")) || {};
      this.workspaces = this.workspaces.map((item) => {
        if (item.id !== id) return item;
        // 重命名响应不含计数：保留列表已知的会话/文件用量
        return {
          ...item,
          ...normalized,
          id: item.id,
          name: normalized.name || trimmed,
          sessionCount: normalized.sessionCount ?? item.sessionCount,
          fileCount: normalized.fileCount ?? item.fileCount,
          bytesUsed: normalized.bytesUsed ?? item.bytesUsed,
        };
      });
      return this.workspaces.find((item) => item.id === id);
    },

    async deleteWorkspace(id, confirmName) {
      const target = this.workspaces.find((item) => item.id === id);
      if (target && target.isDefault) {
        throw new Error("默认工作区不能删除");
      }
      const data = await deleteWorkspaceApi(id, confirmName);
      this.workspaces = this.workspaces.filter((item) => item.id !== id);
      if (this.selectedWorkspaceId === id) {
        const fallback = this.defaultWorkspace;
        if (fallback) {
          await this.selectWorkspace(fallback.id);
        } else {
          this.selectedWorkspaceId = "";
          this.sessions = [];
          persistWorkspaceId("");
          this.syncUrl("");
        }
      } else {
        await this.loadSessions();
      }
      return data;
    },

    /** 移动会话：成功后当前会话列表移除该项（目标工作区由侧栏在下次加载时看到） */
    async moveSession(agent, sessionId, workspaceId) {
      const sourceWorkspaceId = this.selectedWorkspaceId;
      const data = await moveSessionToWorkspace(agent, sessionId, workspaceId);
      this.sessions = this.sessions.filter(
        (item) => item.sessionId !== sessionId
      );
      // 就地修正计数：删除确认弹窗持有的 workspace 对象与列表中同一引用
      const source = this.workspaces.find(
        (item) => item.id === sourceWorkspaceId
      );
      const target = this.workspaces.find((item) => item.id === workspaceId);
      if (source && source.sessionCount !== null && source.sessionCount !== undefined) {
        source.sessionCount = Math.max(0, source.sessionCount - 1);
      }
      if (target && target.sessionCount !== null && target.sessionCount !== undefined) {
        target.sessionCount += 1;
      }
      if (workspaceId === this.selectedWorkspaceId) {
        await this.loadSessions();
      }
      return data;
    },

    /**
     * 重命名会话标题（PATCH .../title）：成功后就地更新本地会话列表标题。
     * 标题 trim 后 1..80 字符；标题不参与排序，因此不调整会话顺序。
     */
    async renameSession(agent, sessionId, title) {
      const trimmed = String(title || "").trim();
      if (!trimmed) throw new Error("会话标题不能为空");
      if (trimmed.length > 80) throw new Error("会话标题不能超过 80 个字符");
      const data = await renameSessionApi(agent, sessionId, trimmed);
      const payload =
        data && data.session && typeof data.session === "object"
          ? data.session
          : data;
      const savedTitle =
        payload && typeof payload.title === "string" && payload.title
          ? payload.title
          : trimmed;
      this.sessions = this.sessions.map((item) =>
        item.sessionId === sessionId ? { ...item, title: savedTitle } : item
      );
      return data;
    },

    // —— 文件操作 ——

    clearFiles() {
      this.files = [];
      this.filesPath = "";
      this.filesSessionId = "";
      this.filesTruncated = false;
      this.filesUsage = null;
      this.filesError = "";
    },

    async loadFiles(workspaceId, path = "", sessionId = "") {
      if (!workspaceId) {
        this.clearFiles();
        return;
      }
      const scopedSessionId =
        typeof sessionId === "string" ? sessionId : "";
      this.filesLoading = true;
      this.filesError = "";
      this.filesPath = path || "";
      this.filesSessionId = scopedSessionId;
      try {
        const data = await listWorkspaceFiles(workspaceId, path || "", {
          sessionId: scopedSessionId,
        });
        // 期间切换了工作区：丢弃迟到结果
        if (workspaceId !== this.selectedWorkspaceId) return;
        const normalized = normalizeFiles(data, path);
        // 目录排在文件前（design.md D4）
        this.files = normalized.entries.sort((a, b) => {
          if (a.isDir !== b.isDir) return a.isDir ? -1 : 1;
          return a.name.localeCompare(b.name, "zh-CN");
        });
        this.filesPath = normalized.path || path || "";
        this.filesTruncated = normalized.truncated;
        this.filesUsage = normalized.usage;
      } catch (error) {
        this.files = [];
        this.filesError =
          error && error.message ? error.message : "文件列表加载失败";
      } finally {
        this.filesLoading = false;
      }
    },

    async uploadFiles(workspaceId, path, files, sessionId = "") {
      const list = Array.isArray(files) ? files.filter(Boolean) : [];
      if (!workspaceId || list.length === 0) return null;
      const scopedSessionId =
        typeof sessionId === "string" ? sessionId : "";
      this.uploading = true;
      try {
        const data = await uploadWorkspaceFiles(
          workspaceId,
          path || "",
          list,
          { sessionId: scopedSessionId }
        );
        await this.loadFiles(workspaceId, path || "", scopedSessionId);
        // 文件/字节用量变化 → 静默刷新工作区计数（供删除确认弹窗展示）
        this.loadWorkspaces({ silent: true });
        return data;
      } finally {
        this.uploading = false;
      }
    },

    async deleteFile(workspaceId, path, recursive = false, sessionId = null) {
      const scopedSessionId =
        typeof sessionId === "string" ? sessionId : this.filesSessionId;
      const data = await deleteWorkspaceFileApi(workspaceId, path, recursive, {
        sessionId: scopedSessionId,
      });
      await this.loadFiles(workspaceId, this.filesPath, scopedSessionId);
      this.loadWorkspaces({ silent: true });
      return data;
    },

    async downloadFile(workspaceId, path, fallbackName = "", sessionId = null) {
      const scopedSessionId =
        typeof sessionId === "string" ? sessionId : this.filesSessionId;
      const { blob, filename } = await downloadWorkspaceFile(workspaceId, path, {
        sessionId: scopedSessionId,
      });
      triggerDownload(blob, filename || fallbackName || path.split("/").pop());
      return true;
    },
  },
});
