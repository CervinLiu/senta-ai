import { SentaApi, makeIdempotencyKey } from '../api.js';
import { getOrCreateDeviceId, getOrCreateDeviceSecret, isLoggedOut } from '../identity.js';
import { opaqueId, parseInstruction, publicStatus, steStatusText } from '../ste/client.js';

// These imports are used ONLY for login/register/refresh and credential storage.
// Never bootstrap an anonymous workspace or call any main decision/project API.
const $ = (id) => document.getElementById(id);
const elements = {
  form: $('chatForm'), input: $('chatInput'), provider: $('providerSelect'),
  send: $('sendButton'), stop: $('stopButton'), new: $('newButton'),
  open: $('openButton'), reload: $('reloadButton'), delete: $('deleteButton'),
  select: $('conversationSelect'), messages: $('messages'), empty: $('emptyState'),
  scroller: $('messageScroller'), session: $('sessionStatus'), ste: $('steStatus'),
  status: $('requestStatus'), login: $('loginPanel'), loginForm: $('loginForm'),
  mode: $('loginMode'), name: $('loginName'), nameLabel: $('loginNameLabel'),
  password: $('loginPassword'), passwordLabel: $('passwordLabel'),
  loginButton: $('loginButton'), register: $('registerButton'), hint: $('loginHint'),
  loginStatus: $('loginStatus'), logout: $('logoutButton'),
};
let account = null;
let current = null;
let generation = 0;
let loading = false;
let activeRequest = null;
let unresolved = null;
const api = new SentaApi({ onAuthLost: () => loseAccount('登录已失效，请重新登录。') });

function updateControls() {
  const busy = loading || !!activeRequest;
  const pending = current?.last_request?.status === 'pending';
  const last = current?.messages?.at(-1);
  const retry = last?.role === 'user' && last.status === 'failed' && last.content === elements.input.value.trim();
  elements.send.textContent = retry ? '重试上一条' : '发送';
  elements.send.disabled = busy || !account || pending || !elements.input.value.trim();
  elements.provider.disabled = busy || !account;
  elements.stop.hidden = !activeRequest;
  elements.new.disabled = busy || !account;
  elements.select.disabled = busy || !account;
  elements.open.disabled = busy || !account || !elements.select.value;
  elements.reload.disabled = busy || !account;
  elements.delete.disabled = busy || !current;
  elements.logout.hidden = !account;
  elements.logout.disabled = busy;
  elements.messages.setAttribute('aria-busy', String(busy));
}
function showStatus(text, error = false) {
  elements.status.textContent = text;
  elements.status.classList.toggle('is-error', error);
}
function errorText(error) {
  if (error?.name === 'AbortError') return '已停止本页等待；服务端和供应商可能仍在处理。';
  if (error instanceof TypeError) return '网络不可用，请检查连接后刷新记录。';
  return error?.message || '请求未完成。';
}
function clearVisibleAccount() {
  generation += 1;
  activeRequest?.controller.abort();
  activeRequest = null;
  unresolved = null;
  account = null;
  current = null;
  loading = false;
  elements.messages.replaceChildren();
  elements.empty.hidden = false;
  elements.select.replaceChildren(new Option('暂无对话', ''));
  // Account changes must not carry a previous account's draft into a new account.
  elements.input.value = '';
  updateControls();
}
function loseAccount(message, preserveDraft = true) {
  const draft = preserveDraft ? elements.input.value : '';
  clearVisibleAccount();
  elements.input.value = draft;
  elements.login.hidden = false;
  elements.session.textContent = message;
  showStatus(message, true);
  updateControls();
}

async function requestJSON(path, { method = 'GET', body, signal, retried = false } = {}) {
  if (!api.credentials?.access_token) {
    const error = new Error('请先登录账号。'); error.status = 401; throw error;
  }
  const scopeGeneration = generation;
  const response = await fetch(path, {
    method, signal, credentials: 'same-origin', cache: 'no-store', referrerPolicy: 'no-referrer',
    headers: { Accept: 'application/json', Authorization: `Bearer ${api.credentials.access_token}`,
      ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  let data;
  try { data = await response.json(); } catch { throw new Error(`API返回非JSON响应（HTTP ${response.status}）。`); }
  if (scopeGeneration !== generation) throw new DOMException('账号已切换', 'AbortError');
  if (response.status === 401 && !retried && api.credentials?.refresh_token) {
    await api.refresh();
    if (scopeGeneration !== generation) throw new DOMException('账号已切换', 'AbortError');
    if (method === 'GET') return requestJSON(path, { method, body, signal, retried: true });
    const error = new Error('账号已刷新；为避免重复请求，原操作未自动重发，请先刷新记录。');
    error.status = 401; throw error;
  }
  if (!response.ok || data?.ok === false) {
    const detail = typeof data?.detail === 'string' ? data.detail
      : data?.error?.message || (Array.isArray(data?.detail) ? '输入格式无效。' : '请求失败。');
    const error = new Error(`${detail}（HTTP ${response.status}）`);
    error.status = response.status; throw error;
  }
  return data;
}
async function refreshSteStatus() {
  try { elements.ste.textContent = steStatusText(await publicStatus()); }
  catch { elements.ste.textContent = steStatusText(null); }
  elements.ste.title = '服务端连接声明不等于本轮工具已验证；只准备草稿，需在共享页核对完整参数并明确授权后执行。';
}
function appendSteDraftAction(message, item) {
  if (item.role !== 'assistant') return;
  let instruction;
  try { instruction = parseInstruction(item.content, true); } catch { return; }
  const action = document.createElement('button');
  action.type = 'button'; action.className = 'quiet-button'; action.textContent = '交给STE准备';
  action.title = '把这条结构化 JSON 交给后台校验并准备；不会自动执行，需在共享页核对参数并授权。';
  let preparedId = null;
  let submitting = false;
  action.addEventListener('click', async () => {
    if (submitting || loading || activeRequest || !account) return;
    if (preparedId) { window.location.assign(`/ste/?draft=${encodeURIComponent(preparedId)}&origin=beta`); return; }
    const scopeGeneration = generation;
    submitting = true; loading = true; action.disabled = true; updateControls();
    showStatus('正在由后端校验这条工具 JSON 并准备草稿；不会执行…');
    try {
      const payload = await requestJSON('/api/ste/prepare', {
        method: 'POST', body: { ...instruction, origin: 'beta' },
      });
      if (scopeGeneration !== generation) return;
      const data = payload?.ok === true ? payload.data : payload;
      preparedId = opaqueId(data?.draft_id);
      if (!preparedId) throw new Error('Invalid draft response');
      action.textContent = '打开STE草稿（尚未授权执行）';
      showStatus('已准备但尚未执行。请在 STE 共享页核对完整 JSON 后单条授权。');
      window.location.assign(`/ste/?draft=${encodeURIComponent(preparedId)}&origin=beta`);
    } catch {
      if (scopeGeneration === generation) showStatus('STE 草稿未能读取。请核对账号、工具参数、任务归属及连接状态；没有自动重发，也没有执行。', true);
    } finally {
      submitting = false;
      if (scopeGeneration === generation) { loading = false; action.disabled = false; updateControls(); }
    }
  });
  message.append(action);
}
function renderConversation(conversation) {
  current = conversation;
  elements.messages.replaceChildren();
  for (const item of conversation?.messages || []) {
    const message = document.createElement('article');
    message.className = `message ${item.role}${item.status === 'failed' ? ' failed' : ''}`;
    const meta = document.createElement('p'); meta.className = 'message-meta';
    meta.textContent = item.role === 'assistant' ? 'Senta AI · 已保存的真实API回复'
      : item.status === 'pending' ? '你 · 已保存，等待回复或结果未知'
      : item.status === 'failed' ? '你 · 已保存，本轮未完成（无助手回复）' : '你 · 已保存';
    const text = document.createElement('div'); text.className = 'message-text'; text.textContent = item.content;
    message.append(meta, text); appendSteDraftAction(message, item); elements.messages.append(message);
  }
  elements.empty.hidden = !!conversation?.messages?.length;
  elements.scroller.scrollTop = elements.scroller.scrollHeight;
  updateControls();
}
async function loadList(scopeGeneration = generation) {
  const data = await requestJSON('/api/beta/conversations');
  if (scopeGeneration !== generation) return [];
  elements.select.replaceChildren();
  for (const item of data.conversations || []) {
    elements.select.append(new Option(`${item.title} · ${item.message_count}条`, item.id));
  }
  if (!elements.select.options.length) elements.select.append(new Option('暂无对话 · 可新建', ''));
  if (current && [...elements.select.options].some((option) => option.value === current.id)) elements.select.value = current.id;
  updateControls();
  return data.conversations || [];
}
async function openById(id, scopeGeneration = generation) {
  const data = await requestJSON(`/api/beta/conversations/${encodeURIComponent(id)}`);
  if (scopeGeneration !== generation) return;
  renderConversation(data.conversation);
  elements.select.value = id;
  if (current.last_request?.status === 'pending') showStatus('上一轮已提交，仍在处理或结果未知。请刷新记录查看；不会自动重复调用。');
}
async function initializeAccount() {
  const scopeGeneration = generation;
  loading = true; updateControls();
  try {
    if (isLoggedOut() || (!api.credentials?.access_token && !api.credentials?.refresh_token)) {
      throw Object.assign(new Error('请选择本机、邮箱或内测码登录；旧对话保留在原账号。'), { status: 401 });
    }
    if (!api.credentials?.access_token) await api.refresh();
    const data = await requestJSON('/api/beta/session');
    if (scopeGeneration !== generation) return;
    if (!data?.account?.identity_id || !data?.account?.tenant_id) throw new Error('账号响应无效。');
    account = data.account;
    elements.login.hidden = true;
    elements.session.textContent = `账号 ${account.identity_id.slice(0, 14)}… · beta对话独立保留`;
    void refreshSteStatus();
    showStatus('新建对话不会删除旧记录。只读取当前beta对话的消息。');
    const conversations = await loadList(scopeGeneration);
    if (conversations.length && scopeGeneration === generation) await openById(conversations[0].id, scopeGeneration);
  } catch (error) {
    if (scopeGeneration !== generation) return;
    if (error.status === 401) loseAccount(errorText(error));
    else { elements.session.textContent = errorText(error); showStatus(errorText(error), true); }
  } finally {
    if (scopeGeneration === generation) { loading = false; updateControls(); }
  }
}
function updateLoginMode() {
  const mode = elements.mode.value;
  const local = mode === 'local'; const email = mode === 'email';
  elements.name.type = email ? 'email' : 'text';
  elements.nameLabel.textContent = email ? '邮箱' : local ? '本机校验码' : '内测码';
  elements.name.value = local ? getOrCreateDeviceId() : '';
  elements.name.readOnly = local; elements.name.required = true;
  elements.name.placeholder = email ? '邮箱地址' : 'SENTA-GUEST-…';
  elements.password.hidden = !email; elements.passwordLabel.hidden = !email;
  elements.password.required = email;
  elements.password.value = '';
  elements.register.hidden = !email;
  elements.loginButton.textContent = local ? '本机登录（首次即注册）' : '登录';
  elements.hint.textContent = email ? '邮箱+至少8位密码直接注册，无邮箱验证；密码不保存在本页。'
    : local ? '本机账号绑定当前浏览器设备；换机或清除浏览器数据后，仅有校验码不能登录。'
    : '使用已获得的内测码登录游客账号；不创建匿名主工作区。';
}
async function login(event) {
  event.preventDefault();
  if (loading || activeRequest) return;
  loading = true; elements.loginButton.disabled = true; elements.register.disabled = true;
  elements.loginStatus.textContent = '正在登录…';
  try {
    const mode = elements.mode.value;
    if (mode === 'local') {
      await api.loginAccount({ mode, login: getOrCreateDeviceId(), password: getOrCreateDeviceId(),
        deviceSecret: getOrCreateDeviceSecret(), autoRegister: true });
    } else if (mode === 'guest') await api.loginGuest(elements.name.value.trim());
    else {
      const value = { mode, login: elements.name.value.trim(), password: elements.password.value };
      if (event.submitter?.value === 'register') await api.registerAccount(value);
      else await api.loginAccount(value);
    }
    elements.password.value = '';
    elements.loginStatus.textContent = '';
    clearVisibleAccount();
    await initializeAccount();
  } catch (error) {
    elements.loginStatus.textContent = errorText(error);
  } finally {
    loading = false; elements.loginButton.disabled = false; elements.register.disabled = false; updateControls();
  }
}
async function manageConversation(action) {
  if (loading || activeRequest || !account) return;
  if ((action === 'new' || action === 'open') && elements.input.value.trim() &&
      !window.confirm('输入框还有未提交内容。切换对话将清空这份本页草稿，已保存消息不会删除。继续？')) return;
  if (action === 'delete' && (!current || !window.confirm(`仅删除当前账号的「${current.title}」beta对话及其中消息，无法撤销。确认删除？`))) return;
  const scopeGeneration = generation;
  loading = true; updateControls(); showStatus('正在读取账号beta记录…');
  try {
    if (action === 'new') {
      const data = await requestJSON('/api/beta/conversations', { method: 'POST', body: {} });
      if (scopeGeneration !== generation) return;
      elements.input.value = ''; unresolved = null; renderConversation(data.conversation);
      await loadList(scopeGeneration); showStatus('已新建对话；旧对话仍保留在列表中。');
    } else if (action === 'open') {
      await openById(elements.select.value, scopeGeneration);
      if (scopeGeneration === generation) { elements.input.value = ''; unresolved = null; }
    } else if (action === 'delete') {
      await requestJSON(`/api/beta/conversations/${encodeURIComponent(current.id)}?expected_version=${current.version}`, { method: 'DELETE' });
      if (scopeGeneration !== generation) return;
      elements.input.value = ''; unresolved = null; renderConversation(null);
      await loadList(scopeGeneration); showStatus('仅当前对话已删除；其他对话未改变。');
    } else {
      await loadList(scopeGeneration);
      if (current) await openById(current.id, scopeGeneration);
      else showStatus('列表已刷新，请打开或新建对话。');
    }
  } catch (error) {
    if (scopeGeneration === generation) showStatus(errorText(error), true);
  } finally {
    if (scopeGeneration === generation) { loading = false; updateControls(); }
  }
}
async function sendMessage(event) {
  event.preventDefault();
  const content = elements.input.value.trim();
  if (loading || activeRequest || !account || !content || current?.last_request?.status === 'pending') return;
  const request = { controller: new AbortController(), generation, content, id: current?.id };
  activeRequest = request; updateControls(); showStatus('正在提交消息；成功保存后才调用真实API…');
  try {
    if (!current) {
      const data = await requestJSON('/api/beta/conversations', { method: 'POST', body: {}, signal: request.controller.signal });
      if (activeRequest !== request || request.generation !== generation) return;
      renderConversation(data.conversation); request.id = current.id;
    }
    const last = current.messages.at(-1);
    const retryOf = last?.role === 'user' && last.status === 'failed' && last.content === content ? last.request_id : null;
    const body = unresolved?.conversation_id === current.id && unresolved.content === content &&
      unresolved.provider === elements.provider.value && !retryOf ? unresolved : {
      conversation_id: current.id, expected_version: current.version, request_id: makeIdempotencyKey(),
      content, provider: elements.provider.value, retry_of: retryOf,
    };
    unresolved = body;
    const data = await requestJSON('/api/beta/chat', { method: 'POST', body, signal: request.controller.signal });
    if (activeRequest !== request || request.generation !== generation) return;
    if (!data?.text?.trim() || !data?.conversation || typeof data?.provider !== 'string') throw new Error('回复响应无效，请刷新记录核对；不会生成示例回复。');
    renderConversation(data.conversation); unresolved = null;
    if (elements.input.value.trim() === content) elements.input.value = '';
    await loadList(request.generation);
    const label = data.provider === 'personal' ? '账号个人API（未使用平台）' : data.provider;
    showStatus(`回复已保存 · ${label}${data.switched ? ' · 本轮平台路由已切换' : ''}${data.replayed ? ' · 已有结果，未重复调用' : ''}`);
  } catch (error) {
    if (activeRequest !== request || request.generation !== generation) return;
    if (!elements.input.value) elements.input.value = content;
    // Reload to show the durable user message, never invent an assistant response.
    if (request.id && error.name !== 'AbortError') {
      try { await openById(request.id, request.generation); await loadList(request.generation); } catch { /* preserve draft and original error */ }
    }
    if (activeRequest === request) showStatus(`${errorText(error)} 输入已保留；请刷新记录核对。重试可能再次产生供应商费用。`, true);
  } finally {
    if (activeRequest === request) { activeRequest = null; updateControls(); }
  }
}
function stopRequest() {
  if (!activeRequest) return;
  const request = activeRequest; activeRequest = null; request.controller.abort();
  if (!elements.input.value) elements.input.value = request.content;
  showStatus('仅停止本页等待，没有撤销服务端请求。用户消息若已送达会保留；请刷新记录，勿重复发送。');
  updateControls();
}
function fitViewport() {
  document.documentElement.style.setProperty('--beta-height', `${window.visualViewport?.height || window.innerHeight}px`);
}
elements.form.addEventListener('submit', sendMessage);
elements.input.addEventListener('input', updateControls);
elements.input.addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing) {
    event.preventDefault(); if (!elements.send.disabled) elements.form.requestSubmit();
  }
});
elements.stop.addEventListener('click', stopRequest);
elements.new.addEventListener('click', () => void manageConversation('new'));
elements.open.addEventListener('click', () => void manageConversation('open'));
elements.reload.addEventListener('click', () => void manageConversation('reload'));
elements.delete.addEventListener('click', () => void manageConversation('delete'));
elements.select.addEventListener('change', updateControls);
elements.mode.addEventListener('change', updateLoginMode);
elements.loginForm.addEventListener('submit', login);
elements.logout.addEventListener('click', () => {
  api.logoutAccount(); loseAccount('已退出账号；服务端旧对话没有删除。', false);
});
window.addEventListener('storage', (event) => {
  if (event.key !== 'senta.anonymous.credentials.v1' && event.key !== 'senta.account.loggedout.v2' && event.key !== null) return;
  const before = api.credentials?.account?.account_id || api.credentials?.user_id;
  api.credentials = api.readCredentials();
  const after = api.credentials?.account?.account_id || api.credentials?.user_id;
  if (before !== after || !api.credentials?.access_token || isLoggedOut()) {
    clearVisibleAccount(); void initializeAccount();
  }
});
window.addEventListener('resize', fitViewport);
window.visualViewport?.addEventListener('resize', fitViewport);
window.addEventListener('pagehide', () => clearVisibleAccount());
window.addEventListener('pageshow', (event) => { if (event.persisted) window.location.reload(); });
updateLoginMode(); fitViewport(); updateControls(); void refreshSteStatus(); void initializeAccount();
