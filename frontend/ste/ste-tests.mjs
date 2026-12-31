import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';

const stored = new Map();
globalThis.localStorage = {
  getItem: (key) => stored.get(key) ?? null,
  setItem: (key, value) => stored.set(key, String(value)),
  removeItem: (key) => stored.delete(key),
};
const { SteClient, parseInstruction, originValue, opaqueId, safeMessage, steStatusText } = await import('./client.js');
const valid = { tool: 'browser_open', arguments: { session_id: 'senta-own-browser-1', url: 'https://example.com' } };
assert.deepEqual(parseInstruction(JSON.stringify(valid)), valid);
assert.deepEqual(parseInstruction(`说明\n\`\`\`json\n${JSON.stringify(valid)}\n\`\`\`\n核对后执行`, true), valid);
for (const value of ['[]', '{"tool":"x","arguments":[]}', '{"tool":"x","arguments":{},"confirmed":true}', 'not json']) {
  assert.throws(() => parseInstruction(value));
}
assert.equal(originValue('untrusted'), 'manual');
assert.equal(opaqueId('opaque_draft-123'), 'opaque_draft-123');
assert.equal(opaqueId('abc&secret=bad'), null);
assert.match(steStatusText({ connected: true }), /已连接，执行前需确认/);
assert.doesNotMatch(safeMessage('Bearer example-token api_key=example-key'), /example-token|example-key/);

const response = (value, status = 200) => new Response(JSON.stringify(value), { status });
const client = new SteClient();
let calls = [];
globalThis.fetch = async (path, options) => { calls.push([path, options]); return response({ ok: true, data: { account: { mode: 'email', account_id: 'account-a' } } }); };
assert.equal(await client.account(), null);
assert.equal(calls.length, 0, 'no token must not bootstrap or register');
stored.set('senta.anonymous.credentials.v1', JSON.stringify({ access_token: 'offline-access', refresh_token: 'offline-refresh', user_id: 'user-a' }));
await client.account();
assert.equal(calls[0][0], '/api/client/auth/me');
globalThis.fetch = async () => response({ tools: [], constraints: [], account_prefix: 'senta-own-' });
assert.deepEqual((await client.request('/api/ste/tools')).tools, []);
globalThis.fetch = async () => response({ ok: true, data: { tools: [] } });
assert.deepEqual((await client.request('/api/ste/tools')).tools, []);
globalThis.fetch = async () => response({ status: 'failed', result: null, error: 'remote tool failed' });
assert.equal((await client.request('/api/ste/execute', { method: 'POST', body: { draft_id: 'draft-a', confirmed: true } })).status, 'failed');
let writes = 0;
client.auth.refresh = async () => client.auth.credentials;
globalThis.fetch = async () => { writes += 1; return response({ detail: 'expired' }, 401); };
await assert.rejects(client.request('/api/ste/execute', { method: 'POST', body: { draft_id: 'draft-a', confirmed: true } }), (error) => error.code === 'auth_retry_required');
assert.equal(writes, 1, 'POST must not repeat after a refresh');
stored.set('senta.anonymous.credentials.v1', JSON.stringify({ access_token: 'different', user_id: 'user-b' }));
await assert.rejects(client.request('/api/ste/tools'), (error) => error.code === 'account_changed');

class Node {
  constructor() { this.hidden = false; this.disabled = false; this.checked = false; this.value = ''; this.defaultValue = ''; this.textContent = ''; this.dataset = {}; this.children = []; this.events = {}; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  addEventListener(type, callback) { this.events[type] = callback; }
}
const source = await readFile(new URL('./ste.js', import.meta.url), 'utf8');
const nodes = new Map();
const getNode = (id) => { if (!nodes.has(id)) nodes.set(id, new Node()); return nodes.get(id); };
const requests = [];
let nextId = 0;
let remoteDraft = null;
let pendingExecute;
let executeMode = 'pending';
class FakeClient {
  async account() { this.owner = 'user-a'; return { mode: 'email', account_id: 'account-a' }; }
  async request(path, options = {}) {
    requests.push({ path, ...options });
    if (path === '/api/ste/tools') return { tools: [{ name: 'browser_open', allowed: true, inputSchema: {} }, { name: 'file_read', allowed: false, message: 'Disabled', inputSchema: {} }], constraints: [], account_prefix: 'senta-own-' };
    if (path.startsWith('/api/ste/decision-context/')) return { decision_id: 'decision-a', context: { problem: 'owned decision' } };
    if (path === '/api/ste/prepare') {
      remoteDraft = { draft_id: `draft-${++nextId}`, ...options.body, expires_at: Date.now() / 1000 + 900, status: 'prepared', account_prefix: 'senta-own-' };
      return remoteDraft;
    }
    if (path.startsWith('/api/ste/drafts/')) return remoteDraft;
    if (path === '/api/ste/execute') {
      if (executeMode === 'network_error') throw new Error('Network lost');
      return new Promise((resolve) => { pendingExecute = (value) => { remoteDraft = { ...remoteDraft, ...value }; resolve(value); }; });
    }
    throw new Error('Unexpected path');
  }
}
const windowEvents = {};
const history = [];
const timers = new Set();
const sandbox = {
  SteClient: FakeClient, isObject: (value) => !!value && typeof value === 'object' && !Array.isArray(value),
  opaqueId, originValue, parseInstruction, publicStatus: async () => ({ connected: true }), safeMessage, steStatusText,
  document: { getElementById: getNode, createElement: () => new Node() },
  window: { location: { search: '?decision=decision-a&origin=main', origin: 'https://offline.example' },
    history: { replaceState: (_, __, url) => history.push(url) }, addEventListener: (type, callback) => { windowEvents[type] = callback; } },
  URL, URLSearchParams, Option: class extends Node { constructor(label, value) { super(); this.textContent = label; this.value = value; } },
  setTimeout: (callback) => { timers.add(callback); return callback; }, clearTimeout: (timer) => timers.delete(timer), Date, console,
};
vm.runInNewContext(source.replace(/^import .*;\n/, ''), sandbox);
const tick = async () => { for (let i = 0; i < 10; i += 1) await Promise.resolve(); };
await tick();
assert.equal(getNode('accountPrefix').textContent, 'senta-own-');
assert.equal(getNode('toolList').children.length, 2, 'disabled tools are visible');
assert.equal(getNode('contextPanel').hidden, false);
assert.equal(getNode('useContext').checked, false, 'context association is never implicitly authorized');
getNode('useContext').checked = true;
getNode('instruction').value = JSON.stringify(valid);
await getNode('instructionForm').events.submit({ preventDefault() {} });
assert.equal(requests.find((item) => item.path === '/api/ste/prepare').body.context.decision_id, 'decision-a');
assert.equal(getNode('confirmation').checked, false);
assert.equal(getNode('execute').disabled, true);
assert.deepEqual(JSON.parse(getNode('finalJson').textContent), valid);
assert.match(history.at(-1), /^\/ste\/\?draft=draft-1&origin=main$/);
assert.doesNotMatch(history.at(-1), /url|arguments|owned/);
getNode('confirmation').checked = true;
getNode('confirmation').events.change();
assert.equal(getNode('execute').disabled, false);
getNode('execute').events.click();
getNode('execute').events.click();
assert.equal(requests.filter((item) => item.path === '/api/ste/execute').length, 1, 'pending repeat click cannot send a second POST');
assert.equal(getNode('execute').disabled, true);
pendingExecute({ status: 'completed', result: { content: [{ text: '<script>not HTML</script>' }] }, record_id: 'draft-1' });
await tick();
assert.match(getNode('resultState').textContent, /已完成/);
assert.match(getNode('result').textContent, /<script>not HTML<\/script>/);
assert.equal(getNode('execute').disabled, true, 'completed draft cannot execute again');
getNode('instruction').events.input();
assert.equal(getNode('draftPanel').hidden, true);
assert.equal(getNode('confirmation').checked, false);
await getNode('instructionForm').events.submit({ preventDefault() {} });
getNode('confirmation').checked = true; getNode('confirmation').events.change();
executeMode = 'network_error';
getNode('execute').events.click(); await tick();
assert.match(getNode('resultState').textContent, /结果未知/);
assert.equal(getNode('execute').disabled, true);
assert.equal(getNode('instructionFields').disabled, true, 'unknown outcome cannot be prepared again');
getNode('readDraft').events.click(); await tick();
assert.equal(getNode('execute').disabled, true, 'reading a still-prepared draft after uncertain POST must not unlock replay');
windowEvents.storage({ key: 'senta.anonymous.credentials.v1' });
assert.equal(getNode('draftPanel').hidden, true);
assert.equal(getNode('decisionContext').textContent, '');
assert.equal(getNode('instructionFields').disabled, true);
assert.doesNotMatch(source, /innerHTML|insertAdjacentHTML|localStorage|sessionStorage|setInterval/);
console.log('STE offline client + explicit-confirmation flow: passed (no server/model/browser calls)');
