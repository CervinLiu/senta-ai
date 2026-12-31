import { SentaApi, ApiError } from "../api.js";

const ENDPOINT = "/api/user-api";
export const EMPTY_SETTINGS = Object.freeze({
  enabled: false, configured: false, base_url: "", model: "", profile: "generic", key_set: false,
});

export function publicSettings(data) {
  // Explicit allowlist: even a misbehaving server must not populate the password field.
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    throw new ApiError("Invalid settings response", { code: "invalid_response" });
  }
  return {
    enabled: data.enabled === true,
    configured: data.configured === true,
    base_url: typeof data.base_url === "string" ? data.base_url : "",
    model: typeof data.model === "string" ? data.model : "",
    profile: ["generic", "deepseek", "kimi"].includes(data.profile) ? data.profile : "generic",
    key_set: data.key_set === true,
  };
}

export function validateBaseUrl(value) {
  let url;
  try { url = new URL(String(value).trim()); } catch {
    throw new ApiError("Invalid base URL", { code: "invalid_base_url" });
  }
  const host = url.hostname.toLowerCase();
  const ipv4 = /^\d+\.\d+\.\d+\.\d+$/.test(host);
  const parts = ipv4 ? host.split(".").map(Number) : [];
  const privateIp = ipv4 && (
    parts[0] === 0 || parts[0] === 10 || parts[0] === 127 || parts[0] >= 224 ||
    (parts[0] === 100 && parts[1] >= 64 && parts[1] <= 127) ||
    (parts[0] === 169 && parts[1] === 254) ||
    (parts[0] === 172 && parts[1] >= 16 && parts[1] <= 31) ||
    (parts[0] === 192 && (parts[1] === 168 || parts[1] === 0 || parts[1] === 2)) ||
    (parts[0] === 198 && [18, 19, 51].includes(parts[1])) ||
    (parts[0] === 203 && parts[1] === 0 && parts[2] === 113)
  );
  const invalidHost = !host.includes(".") || host.includes(":") || host.endsWith(".") ||
    /\.(localhost|local|internal|lan|home|test|invalid|example|onion)$/.test(host);
  if (String(value).trim().length > 500 || url.protocol !== "https:" || (url.port && url.port !== "443") ||
      url.username || url.password || url.search || url.hash || /[?#]/.test(String(value)) ||
      privateIp || invalidHost || /\/chat\/completions\/?$/i.test(url.pathname)) {
    throw new ApiError("Use a public HTTPS base URL without credentials, query or fragment", { code: "invalid_base_url" });
  }
  return url.href.replace(/\/$/, "");
}

export function settingsBody({ base_url, model, profile, enabled, api_key }, keySet = false) {
  const baseUrl = validateBaseUrl(base_url);
  const modelId = String(model || "").trim();
  if (!modelId || modelId.length > 200 || /[\x00-\x1f\x7f]/.test(modelId)) {
    throw new ApiError("Model ID required", { code: "invalid_model" });
  }
  if (!["generic", "deepseek", "kimi"].includes(profile)) {
    throw new ApiError("Unknown compatible protocol", { code: "invalid_profile" });
  }
  const key = String(api_key || "").trim();
  if (key.length > 4096 || /[\x00-\x1f\x7f]/.test(key)) {
    throw new ApiError("Invalid API key format", { code: "invalid_key" });
  }
  if (!key && !keySet) throw new ApiError("An API key is required for the first save", { code: "missing_key" });
  const body = { base_url: baseUrl, model: modelId, profile, enabled: Boolean(enabled) };
  // Omission has the same contract as blank: keep the existing server-side key.
  if (key) body.api_key = key;
  return body;
}

function errorText(payload, fallback) {
  const error = payload?.error;
  const values = [typeof error === "string" ? error : null, error?.message, error?.detail, payload?.detail, payload?.message];
  return values.find((value) => typeof value === "string" && value.trim()) || fallback;
}

export function redactMessage(message, secret = "") {
  let safe = String(message || "Request failed");
  if (secret) safe = safe.split(secret).join("[redacted]");
  return safe.replace(/Bearer\s+\S+/gi, "Bearer [redacted]")
    .replace(/\bsk-[A-Za-z0-9_-]+/g, "[redacted]").slice(0, 500);
}

export class ApiSettingsClient {
  constructor(options = {}) { this.auth = new SentaApi(options); }

  async account() {
    // Do not bootstrap, restoreOrCreateSession, create a project, or silently switch accounts.
    this.auth.credentials = this.auth.readCredentials();
    if (!this.auth.credentials?.access_token && this.auth.credentials?.refresh_token) await this.auth.refresh();
    if (!this.auth.credentials?.access_token) return null;
    const data = await this.auth.accountProfile();
    return ["local", "email", "guest"].includes(data?.account?.mode) ? data.account : null;
  }

  async request(method = "GET", body, retryOn401 = true) {
    if (!this.auth.credentials?.access_token) {
      throw new ApiError("Sign in first", { status: 401, code: "account_required" });
    }
    const current = this.auth.readCredentials();
    if (!current?.access_token || current.user_id !== this.auth.credentials.user_id) {
      throw new ApiError("Account changed; reload settings", { status: 401, code: "account_changed" });
    }
    this.auth.credentials = current;
    const headers = { Accept: "application/json", Authorization: `Bearer ${this.auth.credentials.access_token}` };
    const options = { method, headers, cache: "no-store", credentials: "same-origin", redirect: "error", referrerPolicy: "no-referrer" };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    let response;
    try { response = await fetch(ENDPOINT, options); } catch {
      throw new ApiError("Cannot connect to the server", { code: "network_error" });
    }
    if (response.status === 401 && retryOn401) {
      await this.auth.refresh();
      if (method === "GET") return this.request(method, undefined, false);
      // Like SentaApi.rawRequest, do not automatically repeat writes after refresh.
      throw new ApiError("Session refreshed; check the saved configuration before submitting again", { status: 401, code: "auth_retry_required" });
    }
    let payload;
    try { payload = await response.json(); } catch {
      throw new ApiError("Non-JSON response", { status: response.status, code: "invalid_response" });
    }
    if (!response.ok || payload?.ok === false || payload?.error) {
      throw new ApiError(redactMessage(errorText(payload, `HTTP ${response.status}`), body?.api_key), {
        status: response.status, code: payload?.error?.code || payload?.code || "request_failed",
      });
    }
    // Auth APIs are envelopes; this endpoint is raw JSON, with envelope compatibility.
    const data = payload?.ok === true ? this.auth.unwrap(payload, response.status) : payload;
    if (method === "DELETE") return { ...EMPTY_SETTINGS };
    if (!["enabled", "configured", "key_set"].every((key) => typeof data?.[key] === "boolean")) {
      throw new ApiError("Invalid settings response", { status: response.status, code: "invalid_response" });
    }
    return publicSettings(data);
  }

  get() { return this.request("GET"); }
  async save(body) {
    try { return await this.request("PUT", body); }
    finally { if (body) delete body.api_key; }
  }
  delete() { return this.request("DELETE"); }
}
