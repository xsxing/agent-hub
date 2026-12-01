// HTTP 请求封装：相对路径 + Bearer 令牌 + 401 自动刷新（单飞）后重放一次
//
// 与 auth store / router 之间用注入解耦，避免循环 import：
// - 本模块不 import store 和 router；
// - main.js 在启动时用 setTokenProvider / setAuthHooks / setUnauthorizedHandler
//   把"取 token、读写 token、清登录态并跳 /login"接进来。

let getToken = () => null;
let onUnauthorized = () => {};

/** main.js 调用：注入"取当前 access token"的函数 */
export function setTokenProvider(fn) {
  getToken = fn;
}

/** main.js 调用：注入"登录态失效后清状态并跳 /login"的函数 */
export function setUnauthorizedHandler(fn) {
  onUnauthorized = fn;
}

/** 服务端返回的 Error，带 HTTP 状态码与业务错误码 */
export class ApiError extends Error {
  constructor(message, status, code) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

/** 从 FastAPI 标准错误体提取可读 message 与业务 code。 */
export function extractError(data) {
  let message = "";
  let code = "";
  if (!data || typeof data !== "object") return { message, code };

  const detail = data.detail;
  if (typeof detail === "string" && detail) {
    // HTTPException(detail="...")
    message = detail;
  } else if (Array.isArray(detail)) {
    // FastAPI 请求校验失败：422 {"detail": [{loc, msg, type}]}
    const parts = detail
      .map((item) => {
        if (!item || typeof item !== "object" || typeof item.msg !== "string") return "";
        const loc = Array.isArray(item.loc)
          ? item.loc.filter((seg) => seg !== "body" && seg !== "query" && seg !== "path").join(".")
          : "";
        return loc ? `${loc}: ${item.msg}` : item.msg;
      })
      .filter(Boolean);
    if (parts.length) {
      message = parts.join("；");
      code = "validation_error";
    }
  } else if (detail && typeof detail === "object") {
    // HTTPException(detail={"code": "...", "message": "..."})
    if (typeof detail.message === "string" && detail.message) message = detail.message;
    if (typeof detail.code === "string" && detail.code) code = detail.code;
  }

  // 兼容迁移期尚未切换的服务：旧 {"error", "message"} 信封
  if (!message && typeof data.message === "string" && data.message) message = data.message;
  if (!code && typeof data.error === "string" && data.error) code = data.error;
  return { message, code };
}

/** 提取服务端的可读错误信息与业务码。 */
async function toApiError(response) {
  let message = `请求失败（HTTP ${response.status}）`;
  let code = "";
  try {
    const data = await response.json();
    const extracted = extractError(data);
    if (extracted.message) message = extracted.message;
    if (extracted.code) code = extracted.code;
  } catch {
    // 响应体不是 JSON：用默认消息
  }
  return new ApiError(message, response.status, code);
}

async function parseBody(response) {
  if (response.status === 204) return null;
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

function buildHeaders(withAuth) {
  const headers = {};
  if (withAuth) {
    const token = getToken();
    if (token) headers.Authorization = `Bearer ${token}`;
  }
  return headers;
}

/** 执行一次请求（不含刷新逻辑） */
async function doRequest(path, { method, body, auth }) {
  const headers = buildHeaders(auth);
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(path, {
      method: method || "GET",
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError("网络异常，请稍后重试", 0, "network_error");
  }
  if (!response.ok) throw await toApiError(response);
  return parseBody(response);
}

// —— 令牌刷新：所有 401 共享同一个进行中的 Promise（refresh token 一次一换） ——
let refreshInFlight = null;

async function refreshTokens() {
  const refreshToken = getRefreshToken();
  if (!refreshToken) throw new ApiError("登录已过期，请重新登录", 401, "unauthorized");
  let response;
  try {
    response = await fetch("/api/auth/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refreshToken }),
    });
  } catch {
    throw new ApiError("网络异常，请稍后重试", 0, "network_error");
  }
  if (!response.ok) throw await toApiError(response);
  const data = await response.json();
  applyTokens(data);
  return data;
}

function refreshShared() {
  if (!refreshInFlight) {
    refreshInFlight = refreshTokens().finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}

let getRefreshToken = () => null;
let applyTokens = () => {};
let clearAuth = () => {};

/** main.js 调用：注入 refresh token 的读取/写入/清空 */
export function setAuthHooks({ readRefreshToken, writeTokens, wipe }) {
  getRefreshToken = readRefreshToken;
  applyTokens = writeTokens;
  clearAuth = wipe;
}

function forceLogout() {
  clearAuth();
  onUnauthorized();
}

/**
 * 发起请求。
 * @param {string} path 相对路径，如 "/api/agents/chat/chat"（同源，走 dev 代理或 nginx）
 * @param {{method?: string, body?: object, auth?: boolean}} options
 *   auth 默认 true：带 `Authorization: Bearer <accessToken>`；
 *   遇 401 时刷新一次令牌并重放一次，仍失败则清登录态跳 /login。
 * @returns {Promise<any>} 2xx 时解析响应 JSON（204 为 null）
 */
export async function request(path, { method, body, auth = true } = {}) {
  let response;
  try {
    const headers = buildHeaders(auth);
    if (body !== undefined) headers["Content-Type"] = "application/json";
    response = await fetch(path, {
      method: method || "GET",
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError("网络异常，请稍后重试", 0, "network_error");
  }

  if (response.status !== 401 || !auth) {
    if (!response.ok) throw await toApiError(response);
    return parseBody(response);
  }

  // 401 且是认证请求：刷新一次（并发共享），重放一次；仍 401 则登出
  try {
    await refreshShared();
  } catch (error) {
    forceLogout();
    throw error instanceof ApiError
      ? error
      : new ApiError("登录已过期，请重新登录", 401, "unauthorized");
  }

  let replay;
  try {
    const headers = buildHeaders(auth);
    if (body !== undefined) headers["Content-Type"] = "application/json";
    replay = await fetch(path, {
      method: method || "GET",
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    forceLogout();
    throw new ApiError("网络异常，请稍后重试", 0, "network_error");
  }
  if (replay.status === 401) {
    forceLogout();
    throw new ApiError("登录已过期，请重新登录", 401, "unauthorized");
  }
  if (!replay.ok) throw await toApiError(replay);
  return parseBody(replay);
}

/**
 * 上传 FormData（技能包等）。与 request 相同：带 Bearer，401 刷新一次并重放。
 * 不手动设置 Content-Type，交给浏览器生成 multipart boundary。
 */
export async function requestForm(path, formData, { method = "POST", auth = true } = {}) {
  const send = () =>
    fetch(path, { method, headers: buildHeaders(auth), body: formData });

  let response;
  try {
    response = await send();
  } catch {
    throw new ApiError("网络异常，请稍后重试", 0, "network_error");
  }
  if (response.status !== 401 || !auth) {
    if (!response.ok) throw await toApiError(response);
    return parseBody(response);
  }

  try {
    await refreshShared();
  } catch (error) {
    forceLogout();
    throw error instanceof ApiError
      ? error
      : new ApiError("登录已过期，请重新登录", 401, "unauthorized");
  }

  let replay;
  try {
    replay = await send();
  } catch {
    forceLogout();
    throw new ApiError("网络异常，请稍后重试", 0, "network_error");
  }
  if (replay.status === 401) {
    forceLogout();
    throw new ApiError("登录已过期，请重新登录", 401, "unauthorized");
  }
  if (!replay.ok) throw await toApiError(replay);
  return parseBody(replay);
}

/**
 * 从 Content-Disposition 解析下载文件名（优先 RFC 5987 的 filename*）。
 */
function filenameFromDisposition(header) {
  if (!header) return "";
  const utf8 = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(header);
  if (utf8) {
    try {
      return decodeURIComponent(utf8[1].trim());
    } catch {
      return utf8[1].trim();
    }
  }
  const plain = /filename\s*=\s*"?([^";]+)"?/i.exec(header);
  return plain ? plain[1].trim() : "";
}

/**
 * 下载二进制内容（工作区文件）。鉴权 / 401 刷新重放与 request 一致，
 * 但成功时返回 `{blob, filename}` 而不是解析 JSON。
 */
export async function requestBlob(path, { auth = true } = {}) {
  const send = () => fetch(path, { method: "GET", headers: buildHeaders(auth) });

  let response;
  try {
    response = await send();
  } catch {
    throw new ApiError("网络异常，请稍后重试", 0, "network_error");
  }

  if (response.status === 401 && auth) {
    try {
      await refreshShared();
    } catch (error) {
      forceLogout();
      throw error instanceof ApiError
        ? error
        : new ApiError("登录已过期，请重新登录", 401, "unauthorized");
    }
    try {
      response = await send();
    } catch {
      forceLogout();
      throw new ApiError("网络异常，请稍后重试", 0, "network_error");
    }
    if (response.status === 401) {
      forceLogout();
      throw new ApiError("登录已过期，请重新登录", 401, "unauthorized");
    }
  }

  if (!response.ok) throw await toApiError(response);
  return {
    blob: await response.blob(),
    filename: filenameFromDisposition(response.headers.get("Content-Disposition")),
  };
}

// —— 认证接口（auth store 静态 import 这些函数，无循环依赖） ——

/** POST /api/auth/register → 201 {id, username, role} */
export function registerRequest(username, password) {
  return doRequest("/api/auth/register", {
    method: "POST",
    body: { username, password },
    auth: false,
  });
}

/** POST /api/auth/login → 200 {access_token, refresh_token, user, ...} */
export function loginRequest(username, password) {
  return doRequest("/api/auth/login", {
    method: "POST",
    body: { username, password },
    auth: false,
  });
}

/** POST /api/auth/logout → 204 */
export function logoutRequest(refreshToken) {
  return doRequest("/api/auth/logout", {
    method: "POST",
    body: { refresh_token: refreshToken },
    auth: false,
  });
}
