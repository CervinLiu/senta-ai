import { SteClient, isObject, opaqueId, originValue, parseInstruction, publicStatus, safeMessage, steStatusText } from './client.js';

const nodes = Object.fromEntries([
  'steStatus', 'connectionDetail', 'accountSummary', 'reload', 'contextPanel', 'decisionContext', 'useContext',
  'toolSummary', 'accountPrefix', 'constraints', 'toolList', 'instructionForm', 'instructionFields', 'toolSelect', 'instruction', 'prepare',
  'draftPanel', 'draftMeta', 'finalJson', 'warning', 'confirmation', 'execute', 'readDraft', 'resultPanel', 'resultState', 'result', 'status',
].map((id) => [id, document.getElementById(id)]));
const query = new URLSearchParams(window.location.search);
const decisionId = opaqueId(query.get('decision'));
const origin = originValue(query.get('origin') || (decisionId ? 'main' : 'manual'));
let initialDraftId = opaqueId(query.get('draft'));
let account = null;
let loaded = false;
let busy = false;
let generation = 0;
let draft = null;
let contextLoaded = false;
let uncertain = false;
let expiryTimer;
const attempted = new Set();
const client = new SteClient({ onAuthLost: () => invalidateAccount() });
const json = (value) => typeof value === 'string' ? value : JSON.stringify(value, null, 2);

function status(message, kind = 'info') { nodes.status.textContent = safeMessage(message); nodes.status.dataset.kind = kind; }
function expiresAt(value) {
  if (typeof value === 'number') return value < 1e12 ? value * 1000 : value;
  return Date.parse(value);
}
function isExpired() { return !draft || !Number.isFinite(expiresAt(draft.expires_at)) || expiresAt(draft.expires_at) <= Date.now(); }
function controls() {
  nodes.instructionFields.disabled = busy || !account || !loaded || uncertain;
  nodes.reload.disabled = busy;
  nodes.useContext.disabled = busy || !account || !contextLoaded || uncertain;
  const locked = busy || !account || !draft || isExpired() || attempted.has(draft?.draft_id);
  nodes.confirmation.disabled = locked;
  nodes.execute.disabled = locked || !nodes.confirmation.checked;
  nodes.readDraft.disabled = busy || !account || !draft;
}
function clearDraft() {
  clearTimeout(expiryTimer);
  draft = null;
  nodes.confirmation.checked = false;
  nodes.draftPanel.hidden = true;
  nodes.finalJson.textContent = '';
  nodes.draftMeta.textContent = '';
  nodes.warning.textContent = '';
  nodes.resultPanel.hidden = true;
  nodes.result.textContent = '';
  controls();
}
function invalidateAccount() {
  generation += 1;
  account = null; loaded = false; contextLoaded = false; uncertain = false; busy = false;
  client.owner = null;
  clearDraft();
  nodes.accountSummary.textContent = '未登录或账号已切换；请在主界面登录后重新读取。';
  nodes.instruction.value = nodes.instruction.defaultValue;
  nodes.toolList.replaceChildren();
  nodes.toolSelect.replaceChildren(new Option('手动填写 JSON', ''));
  nodes.toolSummary.textContent = '仅登录后读取当前账号可用的完整工具清单。';
  nodes.accountPrefix.textContent = '登录后读取';
  nodes.constraints.textContent = ''; nodes.constraints.hidden = true;
  nodes.contextPanel.hidden = true; nodes.decisionContext.textContent = '';
  nodes.useContext.checked = false;
  controls();
}
function reportError(error) {
  if (error?.status === 401 && error?.code !== 'auth_retry_required') invalidateAccount();
  status(error?.code === 'invalid_instruction' ? error.message : error?.code === 'auth_retry_required'
    ? '登录已刷新，原操作未自动重发；请读取草稿核对。'
    : '请求未完成，请核对账号、完整参数、权限和连接状态后手动读取。', 'error');
}
function renderTools(data) {
  if (!Array.isArray(data?.tools)) throw new Error('Invalid tools response');
  nodes.toolSummary.textContent = `共 ${data.tools.length} 个远端工具；禁用项仍展示说明与参数结构。`;
  nodes.accountPrefix.textContent = typeof data.account_prefix === 'string' ? data.account_prefix : '未返回前缀，请勿猜测资源归属';
  if (typeof data.account_prefix === 'string' && /^senta-[A-Za-z0-9_-]+-$/.test(data.account_prefix)) {
    nodes.instruction.value = JSON.stringify({ tool: 'browser_open', arguments: {
      session_id: `${data.account_prefix}browser-1`, url: 'https://example.com',
    } }, null, 2);
  }
  nodes.constraints.hidden = data.constraints === undefined;
  nodes.constraints.textContent = data.constraints === undefined ? '' : json(data.constraints);
  nodes.toolList.replaceChildren();
  nodes.toolSelect.replaceChildren(new Option('手动填写 JSON', ''));
  for (const tool of data.tools) {
    if (typeof tool?.name !== 'string') continue;
    const allowed = tool.allowed === true;
    const option = new Option(`${tool.name}${allowed ? '' : ' · 禁用'}`, tool.name);
    option.disabled = !allowed; nodes.toolSelect.append(option);
    const details = document.createElement('details');
    const summary = document.createElement('summary'); summary.textContent = `${tool.name} · ${allowed ? '允许准备（仍需后台校验）' : '禁用'}`;
    const description = document.createElement('p'); description.textContent = String(tool.description || '无说明');
    const message = document.createElement('p'); message.textContent = tool.message ? safeMessage(tool.message) : '';
    const schema = document.createElement('pre'); schema.textContent = json(tool.inputSchema ?? {}); schema.tabIndex = 0;
    details.append(summary, description, message, schema); nodes.toolList.append(details);
  }
}
function showResult(data) {
  const state = ['completed', 'failed', 'uncertain'].includes(data?.status) ? data.status : 'uncertain';
  uncertain = state === 'uncertain';
  nodes.resultPanel.hidden = false;
  nodes.resultState.dataset.kind = state;
  nodes.resultState.textContent = state === 'completed' ? '已完成 · 服务端返回的真实结果'
    : state === 'failed' ? '执行失败 · 不会自动重试'
    : '结果未知 / 仍在处理 · 勿重复执行或重新准备相同动作';
  // Plain text only, including remote content; no Markdown or HTML rendering.
  nodes.result.textContent = json({
    status: state, result: data?.result ?? null,
    error: data?.error == null ? null : safeMessage(typeof data.error === 'string' ? data.error : json(data.error)),
    record_id: data?.record_id ?? null,
  });
  nodes.confirmation.checked = false;
  controls();
}
function applyDraft(data) {
  const value = isObject(data?.draft) ? data.draft : data;
  if (!opaqueId(value?.draft_id) || typeof value.tool !== 'string' || !isObject(value.arguments) || !Number.isFinite(expiresAt(value.expires_at))) {
    throw new Error('Invalid draft response');
  }
  clearDraft();
  draft = { draft_id: value.draft_id, tool: value.tool, arguments: value.arguments, expires_at: value.expires_at };
  nodes.draftPanel.hidden = false;
  const exact = JSON.stringify({ tool: draft.tool, arguments: draft.arguments }, null, 2);
  nodes.finalJson.textContent = exact;
  nodes.instruction.value = exact;
  nodes.draftMeta.textContent = `草稿 ${draft.draft_id} · 到期 ${new Date(expiresAt(draft.expires_at)).toLocaleString()}`;
  nodes.warning.textContent = value.warning ? safeMessage(typeof value.warning === 'string' ? value.warning : json(value.warning)) : '请确认目标与任务归属；工具返回允许不等于本次执行已成功。';
  const outcome = data?.execution || data?.record || (data?.status ? data : value);
  if (['completed', 'failed', 'uncertain', 'executing', 'pending'].includes(outcome?.status) || value.executed === true || value.consumed === true) {
    attempted.add(draft.draft_id);
    showResult(outcome);
  } else if (attempted.has(draft.draft_id)) {
    showResult({ status: 'uncertain', error: '本页已提交此草稿，尚未读到明确结果；不会重复提交。' });
  } else {
    uncertain = false;
  }
  expiryTimer = setTimeout(() => {
    nodes.confirmation.checked = false; controls();
    if (!attempted.has(draft?.draft_id)) status('草稿已到期；请重新准备并核对完整参数。', 'error');
  }, Math.min(Math.max(0, expiresAt(draft.expires_at) - Date.now()), 2147483647));
  controls();
}
async function loadContext(scope) {
  if (!decisionId) return;
  nodes.contextPanel.hidden = false;
  nodes.decisionContext.textContent = '正在读取此账号的已保存决策…';
  try {
    const data = await client.request(`/api/ste/decision-context/${encodeURIComponent(decisionId)}`);
    if (scope !== generation) return;
    if (!isObject(data)) throw new Error('Invalid context response');
    const returnedId = data.decision_id || data.context?.decision_id || data.decision?.decision_id;
    if (returnedId && returnedId !== decisionId) throw new Error('Context mismatch');
    nodes.decisionContext.textContent = json(data);
    contextLoaded = true;
  } catch {
    if (scope === generation) nodes.decisionContext.textContent = '无法读取此决策（可能不存在或不属于当前账号）。不会将链接中的编号直接提交为上下文。';
  }
}
async function load() {
  if (busy) return;
  const requestedId = draft?.draft_id || initialDraftId;
  void refreshStatus();
  invalidateAccount();
  const scope = generation;
  busy = true; controls(); status('正在读取账号与工具…');
  try {
    const next = await client.account();
    if (scope !== generation) return;
    account = next;
    if (!account) { status('请到主界面登录，再回到本页重新读取。'); return; }
    nodes.accountSummary.textContent = `当前账号 · ${account.mode} · ${account.login_masked || account.account_id || '已验证'}`;
    let toolsError = null;
    try {
      const tools = await client.request('/api/ste/tools');
      if (scope !== generation) return;
      renderTools(tools); loaded = true;
    } catch (error) {
      if (scope !== generation) return;
      if (error?.status === 401) throw error;
      toolsError = error;
      nodes.toolSummary.textContent = '当前无法读取工具清单；不能准备新指令，但仍可读取账号拥有的已有草稿。';
    }
    await loadContext(scope);
    if (scope !== generation) return;
    if (requestedId) {
      const data = await client.request(`/api/ste/drafts/${encodeURIComponent(requestedId)}`);
      if (scope !== generation) return;
      applyDraft(data); initialDraftId = requestedId;
      status(`已读取账号拥有的草稿；授权勾选不会从链接或旧页面恢复。${toolsError ? '工具清单暂不可用；执行前请核对连接与工具状态。' : ''}`);
    } else if (toolsError) reportError(toolsError);
    else status('工具已读取。填写完整 JSON 后准备指令；此时不会执行。');
  } catch (error) { if (scope === generation) reportError(error); }
  finally { if (scope === generation) { busy = false; controls(); } }
}
async function prepare(event) {
  event.preventDefault();
  if (busy || !account || !loaded || uncertain) return;
  let instruction;
  try { instruction = parseInstruction(nodes.instruction.value); } catch (error) { reportError(error); return; }
  const scope = generation;
  clearDraft(); busy = true; controls(); status('正在由后端校验指令；尚未执行…');
  try {
    const body = { ...instruction, origin };
    if (contextLoaded && nodes.useContext.checked) body.context = { decision_id: decisionId };
    const data = await client.request('/api/ste/prepare', { method: 'POST', body });
    if (scope !== generation) return;
    applyDraft(data);
    initialDraftId = draft.draft_id;
    const url = new URL('/ste/', window.location.origin);
    url.searchParams.set('draft', draft.draft_id); url.searchParams.set('origin', origin);
    window.history.replaceState(null, '', url.pathname + url.search);
    status('已准备，尚未执行。请逐项核对后端返回的完整 JSON，再勾选授权。');
  } catch (error) { if (scope === generation) reportError(error); }
  finally { if (scope === generation) { busy = false; controls(); } }
}
async function execute() {
  if (nodes.execute.disabled || busy || !draft || !nodes.confirmation.checked || isExpired() || attempted.has(draft.draft_id)) return;
  const scope = generation; const id = draft.draft_id;
  attempted.add(id); busy = true; nodes.confirmation.checked = false; controls();
  status('正在执行这一条指令；请勿重复提交。');
  try {
    const data = await client.request('/api/ste/execute', { method: 'POST', body: { draft_id: id, confirmed: true } });
    if (scope !== generation) return;
    showResult(data);
    status(data?.status === 'completed' ? '服务端返回已完成。' : data?.status === 'failed' ? '服务端返回失败；未自动重试。' : '结果未知，先读取草稿或到 STE 主站核对。', data?.status === 'completed' ? 'success' : 'error');
  } catch (error) {
    if (scope !== generation) return;
    if (error?.code === 'account_changed' || (error?.status === 401 && error?.code !== 'auth_retry_required')) {
      reportError(error); return;
    }
    showResult({ status: 'uncertain', error: '未收到明确执行结果；请求可能已送达。请核对记录，勿重复执行。' });
    status('结果未知，不会自动重试。请读取此草稿与结果，或打开 STE 主站核对。', 'error');
  } finally { if (scope === generation) { busy = false; controls(); } }
}
async function readDraft() {
  if (busy || !account || !draft) return;
  const scope = generation; const id = draft.draft_id;
  busy = true; controls(); status('正在读取草稿与结果；不会重新执行…');
  try {
    const data = await client.request(`/api/ste/drafts/${encodeURIComponent(id)}`);
    if (scope !== generation) return;
    applyDraft(data); status('已读取服务端草稿与结果；不会自动轮询或重试。');
  } catch (error) { if (scope === generation) reportError(error); }
  finally { if (scope === generation) { busy = false; controls(); } }
}
function instructionChanged() {
  if (busy || uncertain) return;
  clearDraft(); initialDraftId = null;
  const url = new URL('/ste/', window.location.origin);
  url.searchParams.set('origin', origin);
  if (decisionId) url.searchParams.set('decision', decisionId);
  window.history.replaceState(null, '', url.pathname + url.search);
  status('参数已修改；旧授权已清除，请重新准备指令。');
}
nodes.reload.addEventListener('click', () => void load());
nodes.instructionForm.addEventListener('submit', prepare);
nodes.execute.addEventListener('click', () => void execute());
nodes.readDraft.addEventListener('click', () => void readDraft());
nodes.confirmation.addEventListener('change', controls);
nodes.instruction.addEventListener('input', instructionChanged);
nodes.useContext.addEventListener('change', instructionChanged);
nodes.toolSelect.addEventListener('change', () => {
  if (nodes.toolSelect.value) nodes.instruction.value = JSON.stringify({ tool: nodes.toolSelect.value, arguments: {} }, null, 2);
  instructionChanged();
});
window.addEventListener('storage', (event) => {
  if (['senta.anonymous.credentials.v1', 'senta.account.loggedout.v2', null].includes(event.key)) {
    invalidateAccount(); status('账号凭据已变化，旧内容已清除；请重新读取账号。');
  }
});
window.addEventListener('pagehide', invalidateAccount);
window.addEventListener('pageshow', (event) => { if (event.persisted) window.location.reload(); });
async function refreshStatus() {
  try {
    const data = await publicStatus();
    nodes.steStatus.textContent = steStatusText(data);
    nodes.connectionDetail.textContent = `${data?.message ? safeMessage(data.message) + ' · ' : ''}连接声明不等于本轮工具已验证${Number.isInteger(data?.tool_count) ? ` · 声明工具数 ${data.tool_count}` : ''}。`;
  } catch {
    nodes.steStatus.textContent = steStatusText(null);
    nodes.connectionDetail.textContent = '当前无法读取连接声明；不表示已验证工具运行。';
  }
}
controls(); void load();
