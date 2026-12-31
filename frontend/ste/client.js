import { ApiError } from '../api.js';
import { ApiSettingsClient, redactMessage } from '../api-settings/client.js';
import { isLoggedOut } from '../identity.js';

export const isObject = (value) => !!value && typeof value === 'object' && !Array.isArray(value);
export const originValue = (value) => ['main', 'beta', 'manual'].includes(value) ? value : 'manual';
export const opaqueId = (value) => typeof value === 'string' && /^[A-Za-z0-9_-]{1,256}$/.test(value) ? value : null;

export function parseInstruction(content, allowFence = false) {
  let text = String(content || '').trim();
  if (allowFence) {
    const fenced = [...text.matchAll(/```json[ \t]*\r?\n([\s\S]*?)\r?\n```/gi)];
    if (fenced.length === 1) text = fenced[0][1].trim();
  }
  let data;
  try { data = JSON.parse(text); } catch { throw new ApiError('请输入完整的 JSON 对象。', { code: 'invalid_instruction' }); }
  if (!isObject(data) || typeof data.tool !== 'string' || !data.tool.trim() || !isObject(data.arguments) ||
      Object.keys(data).some((key) => !['tool', 'arguments'].includes(key))) {
    throw new ApiError('指令只包含 tool（工具名）与 arguments（参数对象）；请核对工具参数。', { code: 'invalid_instruction' });
  }
  return { tool: data.tool, arguments: data.arguments };
}

export function safeMessage(value) {
  return redactMessage(value).replace(/((?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|password|secret)\s*[=:]\s*)[^\s,;]+/gi, '$1[redacted]')
    .replace(/https?:\/\/[^\s/@]+:[^\s/@]+@/gi, 'https://[redacted]@');
}

export function steStatusText(data) {
  if (data?.connected === true) return 'STE · 已连接，执行前需确认';
  if (data?.connected === false) return 'STE · 未连接，无法执行';
  return 'STE · 状态未知，不表示已连接';
}

export async function publicStatus() {
  let response;
  try { response = await fetch('/api/ste/status', { cache: 'no-store', credentials: 'omit', redirect: 'error', referrerPolicy: 'no-referrer', headers: { Accept: 'application/json' } }); }
  catch { throw new ApiError('无法读取 STE 连接声明。', { code: 'network_error' }); }
  let payload;
  try { payload = await response.json(); } catch { throw new ApiError('STE 状态响应格式无效。', { code: 'invalid_response' }); }
  if (!response.ok || payload?.ok === false) throw new ApiError('无法读取 STE 状态。', { status: response.status });
  return payload?.ok === true ? payload.data : payload;
}

export class SteClient extends ApiSettingsClient {
  constructor(options = {}) { super(options); this.owner = null; }

  async account() {
    this.owner = null;
    if (isLoggedOut()) return null;
    const account = await super.account();
    if (account) this.owner = this.auth.credentials?.user_id;
    return account;
  }

  checkAccount() {
    const current = this.auth.readCredentials();
    if (isLoggedOut() || !this.owner || !current?.access_token || current.user_id !== this.owner) {
      throw new ApiError('账号已切换或未登录，请重新读取账号。', { status: 401, code: 'account_changed' });
    }
    return current;
  }

  async request(path, { method = 'GET', body, retried = false } = {}) {
    this.auth.credentials = this.checkAccount();
    const owner = this.owner;
    const headers = { Accept: 'application/json', Authorization: `Bearer ${this.auth.credentials.access_token}` };
    const options = { method, headers, cache: 'no-store', credentials: 'same-origin', redirect: 'error', referrerPolicy: 'no-referrer' };
    if (body !== undefined) { headers['Content-Type'] = 'application/json'; options.body = JSON.stringify(body); }
    let response;
    try { response = await fetch(path, options); }
    catch { throw new ApiError('网络请求未完成。执行请求可能已送达，勿重复提交。', { code: 'network_error' }); }
    this.checkAccount();
    if (owner !== this.owner) throw new ApiError('账号已切换，请重新读取。', { status: 401, code: 'account_changed' });
    if (response.status === 401 && !retried) {
      await this.auth.refresh();
      this.checkAccount();
      if (method === 'GET') return this.request(path, { method, retried: true });
      throw new ApiError('账号已刷新；原操作没有自动重发，请先读取草稿核对。', { status: 401, code: 'auth_retry_required' });
    }
    let payload;
    try { payload = await response.json(); } catch { throw new ApiError('服务器响应不是有效 JSON，请先核对记录。', { status: response.status, code: 'invalid_response' }); }
    this.checkAccount();
    if (owner !== this.owner) throw new ApiError('账号已切换，请重新读取。', { status: 401, code: 'account_changed' });
    if (!response.ok || payload?.ok === false) {
      // Do not echo arbitrary server errors, request headers or remote exception detail.
      throw new ApiError('请求未完成，请核对输入、权限和连接状态。', {
        status: response.status, code: payload?.error?.code || payload?.code || 'request_failed',
      });
    }
    return payload?.ok === true ? this.auth.unwrap(payload, response.status) : payload;
  }
}
