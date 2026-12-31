import {
  getAccountMode, getOrCreateDeviceId, getOrCreateDeviceSecret, isLoggedOut,
  setAccountMode, setLoggedOut,
} from "./identity.js";

const STORAGE_KEY = "senta.anonymous.credentials.v1";

export class ApiError extends Error {
  constructor(message, { status = 0, code = "network_error", payload = null } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.payload = payload;
  }
}

function asErrorMessage(payload, fallback) {
  const error = payload?.error;
  if (typeof error === "string" && error.trim()) return error;
  if (error && typeof error.message === "string" && error.message.trim()) return error.message;
  if (error && typeof error.detail === "string" && error.detail.trim()) return error.detail;
  if (typeof payload?.detail === "string" && payload.detail.trim()) return payload.detail;
  if (typeof payload?.message === "string" && payload.message.trim()) return payload.message;
  return fallback;
}

function filenameFromDisposition(value) {
  if (!value) return "";
  const encoded = value.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  if (encoded) {
    try { return decodeURIComponent(encoded); } catch { return encoded; }
  }
  const quoted = value.match(/filename="([^"]+)"/i)?.[1];
  return quoted || value.match(/filename=([^;\s]+)/i)?.[1] || "";
}

export class SentaApi {
  constructor({ onAuthLost = () => {}, onNetworkState = () => {} } = {}) {
    this.onAuthLost = onAuthLost;
    this.onNetworkState = onNetworkState;
    this.refreshPromise = null;
    this.credentials = this.readCredentials();
  }

  readCredentials() {
    try {
      const value = localStorage.getItem(STORAGE_KEY);
      return value ? JSON.parse(value) : null;
    } catch {
      return null;
    }
  }

  persistCredentials(credentials) {
    this.credentials = credentials;
    localStorage.setItem(STORAGE_KEY, JSON.stringify(credentials));
  }

  clearCredentials() {
    this.credentials = null;
    localStorage.removeItem(STORAGE_KEY);
  }

  async bootstrap() {
    if (this.credentials?.access_token) return this.credentials;
    // 2.0.0：未登录时进入匿名工作区；登录/注册走 /api/client/auth/*（见下）。
    const payload = await this.rawRequest("/api/client/bootstrap", {
      method: "POST",
      body: {},
      auth: false,
      retryOn401: false,
    });
    const data = this.unwrap(payload, 200);
    return this.persistSession(data);
  }

  persistSession(data) {
    this.persistCredentials({
      access_token: data.access_token,
      refresh_token: data.refresh_token,
      expires_in: data.expires_in,
      user_id: data.user_id,
      capabilities: data.capabilities || {},
      account: data.account || null,
    });
    return this.credentials;
  }

  /**
   * 三种登录方式的统一入口：
   * register 走普通账户注册（本机 / 邮箱），guest 走内测码（游客）。
   * 成功后只保存令牌与账号摘要，密码与设备指纹不会回传。
   */
  async authenticate(path, body) {
    const payload = await this.rawRequest(path, {
      method: "POST", body, auth: false, retryOn401: false,
    });
    const data = this.unwrap(payload, 200);
    const credentials = this.persistSession(data);
    // 记住登录方式，重开页面时只自动恢复本机登录；邮箱/内测码需要重新输入。
    setAccountMode(data.account?.mode || body.mode || "");
    setLoggedOut(false);
    return credentials;
  }

  registerAccount({ mode, login, password, deviceSecret }) {
    return this.authenticate("/api/client/auth/register", {
      mode, login, password: password || "", device_secret: deviceSecret || "",
    });
  }

  loginAccount({ mode, login, password, deviceSecret, autoRegister = false }) {
    return this.authenticate("/api/client/auth/login", {
      mode, login, password: password || "", device_secret: deviceSecret || "",
      auto_register: Boolean(autoRegister),
    });
  }

  loginGuest(code) {
    return this.authenticate("/api/client/auth/guest", { code });
  }

  async accountProfile() {
    return this.request("/api/client/auth/me");
  }

  /** 退出登录：只清本机凭据，不删除服务端记录。 */
  logoutAccount() {
    this.clearCredentials();
    setAccountMode("");
    setLoggedOut(true);
  }

  /**
   * 打开页面时恢复会话：
   * 1) 已有 access/refresh 令牌 → 直接复用/刷新；
   * 2) 上次是本机登录 → 用本机校验码 + 设备指纹静默登录（未注册则注册）；
   * 3) 其他情况 → 匿名工作区，提示用户重新登录以查看既有记录。
   */
  async restoreOrCreateSession() {
    if (this.credentials?.access_token) return this.credentials;
    if (this.credentials?.refresh_token) {
      try { return await this.refresh(); } catch { /* fall through */ }
    }
    if (getAccountMode() === "local" && !isLoggedOut()) {
      try { return await this.ensureLocalSession(); } catch { /* fall through */ }
    }
    // 首次进入：默认用本机校验码建立可持久化的账户（换设备仍受设备绑定限制）。
    if (!getAccountMode() && !isLoggedOut()) {
      try { return await this.ensureLocalSession(); } catch { /* fall through */ }
    }
    return this.bootstrap();
  }

  /** 本机登录：登录即注册（同一台设备首次进入），换设备时后端返回 403。 */
  async ensureLocalSession() {
    const login = getOrCreateDeviceId();
    const deviceSecret = getOrCreateDeviceSecret();
    return this.loginAccount({ mode: "local", login, password: login, deviceSecret, autoRegister: true });
  }

  /** 应用/浏览器数据清除后：凭用户保存的标识恢复（内测码 → 游客；本机码 → 同设备校验）。 */
  async recoverAccount(key, mode) {
    // 先保住当前凭据：恢复失败时不能让界面显示旧账号、请求却没有凭据。
    const previous = this.credentials?.access_token ? { ...this.credentials } : null;
    this.clearCredentials();
    try {
      if (mode === "invite" || mode === "guest") {
        return await this.loginGuest(key);
      }
      const login = String(key || "").trim();
      const deviceSecret = getOrCreateDeviceSecret();
      return await this.loginAccount({ mode: "local", login, password: login, deviceSecret });
    } catch (error) {
      if (previous) this.persistCredentials(previous);
      throw error;
    }
  }

  async refresh() {
    if (this.refreshPromise) return this.refreshPromise;
    this.refreshPromise = (async () => {
      const refreshToken = this.credentials?.refresh_token;
      if (!refreshToken) throw new ApiError("No refresh token", { status: 401, code: "missing_refresh" });
      const payload = await this.rawRequest("/api/client/refresh", {
        method: "POST",
        body: { refresh_token: refreshToken },
        auth: false,
        retryOn401: false,
      });
      const data = this.unwrap(payload, 200);
      this.persistCredentials({
        ...this.credentials,
        access_token: data.access_token,
        refresh_token: data.refresh_token || refreshToken,
        expires_in: data.expires_in,
      });
      return this.credentials;
    })();

    try {
      return await this.refreshPromise;
    } catch (error) {
      this.clearCredentials();
      this.onAuthLost(error);
      throw error;
    } finally {
      this.refreshPromise = null;
    }
  }

  unwrap(payload, status) {
    if (!payload || typeof payload !== "object") {
      throw new ApiError("服务器返回了无法读取的响应。", { status, code: "invalid_response", payload });
    }
    if (payload.ok !== true) {
      throw new ApiError(asErrorMessage(payload, `请求未完成（HTTP ${status}）。`), {
        status,
        code: payload?.error?.code || payload?.code || "request_failed",
        payload,
      });
    }
    return payload.data;
  }

  async rawRequest(path, { method = "GET", body, formData, auth = true, retryOn401 = true, signal } = {}) {
    const headers = { Accept: "application/json" };
    if (auth && this.credentials?.access_token) {
      headers.Authorization = `Bearer ${this.credentials.access_token}`;
    }
    const options = { method, headers, signal };
    if (formData) {
      options.body = formData;
    } else if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }

    let response;
    try {
      this.onNetworkState("connecting");
      response = await fetch(path, options);
    } catch (error) {
      if (error.name === "AbortError") throw error;
      this.onNetworkState("offline");
      throw new ApiError("无法连接服务端，请检查网络后重试。", { code: "network_error" });
    }

    let payload = null;
    try {
      payload = await response.json();
    } catch {
      payload = { ok: false, error: `服务器返回非 JSON 响应（HTTP ${response.status}）。` };
    }

    if (response.status === 401 && auth && retryOn401) {
      try {
        await this.refresh();
      } catch (error) {
        throw new ApiError("匿名凭据已失效，无法自动刷新。", { status: 401, code: "auth_lost", payload });
      }
      if (!["GET", "HEAD"].includes(method.toUpperCase())) {
        throw new ApiError("登录已刷新，原操作未自动重复提交。请先核对任务状态，再手动操作。", { status: 401, code: "auth_retry_required", payload });
      }
      return this.rawRequest(path, { method, body, formData, auth, retryOn401: false, signal });
    }

    if (!response.ok || payload?.ok !== true) {
      this.onNetworkState(response.status >= 500 ? "offline" : "connected");
      throw new ApiError(asErrorMessage(payload, `请求未完成（HTTP ${response.status}）。`), {
        status: response.status,
        code: payload?.error?.code || payload?.code || "request_failed",
        payload,
      });
    }

    this.onNetworkState("connected");
    return payload;
  }

  async request(path, options = {}) {
    const payload = await this.rawRequest(path, options);
    return this.unwrap(payload, 200);
  }

  async download(path, { signal, retryOn401 = true } = {}) {
    const headers = { Accept: "application/octet-stream, application/json" };
    if (this.credentials?.access_token) headers.Authorization = `Bearer ${this.credentials.access_token}`;

    let response;
    try {
      this.onNetworkState("connecting");
      response = await fetch(path, { method: "GET", headers, signal });
    } catch (error) {
      this.onNetworkState("offline");
      if (error.name === "AbortError") throw error;
      throw new ApiError("无法连接服务端，请检查网络后重试。", { code: "network_error" });
    }

    if (response.status === 401 && retryOn401) {
      try {
        await this.refresh();
      } catch (error) {
        throw new ApiError("匿名凭据已失效，无法自动刷新。", { status: 401, code: "auth_lost" });
      }
      return this.download(path, { signal, retryOn401: false });
    }

    if (!response.ok) {
      let payload = null;
      try { payload = await response.clone().json(); } catch { /* raw error body has no usable envelope */ }
      this.onNetworkState(response.status >= 500 ? "offline" : "connected");
      throw new ApiError(asErrorMessage(payload, `请求未完成（HTTP ${response.status}）。`), {
        status: response.status,
        code: payload?.error?.code || payload?.code || "download_failed",
        payload,
      });
    }

    this.onNetworkState("connected");
    return {
      blob: await response.blob(),
      filename: filenameFromDisposition(response.headers.get("content-disposition")),
      contentType: response.headers.get("content-type") || "application/octet-stream",
    };
  }

  get(path, options = {}) { return this.request(path, { ...options, method: "GET" }); }
  post(path, body) { return this.request(path, { method: "POST", body }); }
  patch(path, body) { return this.request(path, { method: "PATCH", body }); }
  delete(path) { return this.request(path, { method: "DELETE" }); }

  uploadEvidence(projectId, file, title = "") {
    const formData = new FormData();
    formData.append("file", file, file.name);
    formData.append("title", title || file.name);
    return this.request(`/v2/projects/${encodeURIComponent(projectId)}/evidence`, { method: "POST", formData });
  }
}

export function makeIdempotencyKey() {
  if (globalThis.crypto?.randomUUID) return crypto.randomUUID();
  const bytes = new Uint8Array(16);
  globalThis.crypto?.getRandomValues?.(bytes);
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("") || `${Date.now()}-${Math.random()}`;
}

export function isReadableRequestError(error) {
  return error instanceof ApiError && [400, 403, 429, 503].includes(error.status);
}
