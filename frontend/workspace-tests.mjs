import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('./app.js', import.meta.url), 'utf8');
const values = new Map();
const storage = { getItem: key => values.get(key) || null, setItem: (key, value) => values.set(key, String(value)), removeItem: key => values.delete(key) };
const sandbox = { console, localStorage: storage, AbortController, Date, setTimeout, clearTimeout,
  window: { setTimeout, clearTimeout, setInterval: () => 1, clearInterval: () => {} },
  ApiError: class extends Error {}, makeIdempotencyKey: () => 'test-key',
  t: (_locale, key) => key,
};
vm.createContext(sandbox);
vm.runInContext(source.replace(/^import .*;\n/gm, '').replace(/\ninitialize\(\);\s*$/, '') + `
  globalThis.test = { state, elements, activeResult, historicalResults, resultWithAnalysis,
    replaceWorkspaceDecision, invalidateDecisionResult, loadVersions, resolveTask,
    submitChat, requestCompare, stopWaiting, resumeWaiting, saveContext, pollTasksOnce };
  toast = () => {}; renderAll = () => {}; renderContext = () => {}; renderResult = () => {};
  renderTasks = () => {}; renderConversation = () => {}; updateControlState = () => {};
  openResult = () => {}; showActionError = () => {}; renderContextToolbarOnly = () => {};
`, sandbox);
const { state, elements } = sandbox.test;
elements.chatInput = { value: '', style: {}, scrollHeight: 30 };
const result = { decision_id: 'D', context_version: 1, recommended_option_id: 'A', reasons: ['saved reason'], analysis_summary: 'saved summary' };
const context = { project_id: 'P', decision_id: 'D', version: 1, problem: 'original', options: [{ option_id: 'A', name: 'A' }] };
function reset() {
  Object.assign(state, { projectId: 'P', decisionId: 'D', conversationId: 'C', workspace: { decisions: [structuredClone(context)], results: [{ decision_id: 'D', context_version: 1, currentDecisionResult: structuredClone(result) }] }, tasks: {}, contextDrafts: {}, staleResults: {}, pendingMessages: {} });
  values.clear(); elements.chatInput.value = '';
}
let checks = 0;
function check(fn) { fn(); checks++; }
reset();
check(() => assert.equal(sandbox.test.activeResult().analysis_summary, 'saved summary'));
state.workspace.results[0].degraded = { reason: 'unavailable' };
state.workspace.results[0].model_switch = { from: 'primary', to: 'fallback' };
check(() => assert.equal(sandbox.test.activeResult().model_switch.to, 'fallback'));
check(() => assert.equal(sandbox.test.activeResult().degraded.reason, 'unavailable'));
sandbox.test.replaceWorkspaceDecision({ ...context, version: 2, problem: 'new background' });
sandbox.test.invalidateDecisionResult('D', 1, 2);
check(() => assert.equal(sandbox.test.activeResult(), null));
check(() => assert.equal(state.workspace.results.length, 1));
check(() => assert.equal(sandbox.test.historicalResults()[0].currentDecisionResult.analysis_summary, 'saved summary'));
check(() => assert.equal(state.workspace.versions.D[0].context.problem, 'original'));
// A mislabeled outer DTO must never turn an old inner result into a current one.
state.workspace.results[0].context_version = 2;
check(() => assert.equal(sandbox.test.activeResult(), null));
vm.runInContext(`api = { get: async () => ({ versions: [{ version: 1, context: ${JSON.stringify(context)} }, { version: 2, context: { ...${JSON.stringify(context)}, version: 2 } }] }) };`, sandbox);
await sandbox.test.loadVersions();
check(() => assert.equal(state.workspace.versions.D[0].result.analysis_summary, 'saved summary'));
// Restore an explicitly versioned result supplied by the versions endpoint.
state.workspace.versions.D[1].result = { ...result, context_version: 2, analysis_summary: 'restored current' };
check(() => assert.equal(sandbox.test.activeResult().analysis_summary, 'restored current'));
state.workspace.result = { ...result, decision_id: 'OTHER' };
state.workspace.versions.D[1].result = null;
check(() => assert.equal(sandbox.test.activeResult(), null));

reset();
state.contextDrafts.D = { context: { ...context, problem: 'new draft' }, dirty: true, approved: true };
let completeSave;
sandbox.saveMock = () => new Promise(resolve => completeSave = resolve);
vm.runInContext('api = { patch: () => saveMock() };', sandbox);
const saving = sandbox.test.saveContext({ quiet: true });
state.contextDrafts.D.context.problem = 'typed during save';
completeSave({ ...context, version: 2, problem: 'new draft' });
await saving;
check(() => assert.equal(state.contextDrafts.D.context.problem, 'typed during save'));
check(() => assert.equal(state.contextDrafts.D.dirty, true));
check(() => assert.equal(state.contextDrafts.D.context.version, 2));

reset();
state.tasks.T = { taskId: 'T', kind: 'compare', projectId: 'P', decisionId: 'D' };
await sandbox.test.resolveTask(state.tasks.T, { status: 'failed', error: 'provider unavailable' });
check(() => assert.equal(sandbox.test.activeResult().analysis_summary, 'saved summary'));
state.tasks.T = { taskId: 'T', kind: 'chat', projectId: 'P', conversationId: 'C', content: 'old submitted text' };
values.set('senta.message-drafts.v1', JSON.stringify({ 'P:C': 'new unsent text' }));
vm.runInContext('loadWorkspace = async () => {};', sandbox);
await sandbox.test.resolveTask(state.tasks.T, { status: 'failed' });
check(() => assert.equal(JSON.parse(values.get('senta.message-drafts.v1'))['P:C'], 'new unsent text'));
state.tasks.T = { taskId: 'T', kind: 'compare', projectId: 'P', decisionId: 'D' };
sandbox.test.stopWaiting('T');
check(() => assert.equal(state.tasks.T.waitingStopped, true));
check(() => assert.equal(JSON.parse(values.get('senta.message-drafts.v1'))['P:C'], 'new unsent text'));
let gets = 0;
sandbox.getMock = async () => { gets++; return { status: 'running', stage: 'analysis' }; };
vm.runInContext('api = { get: () => getMock() };', sandbox);
await sandbox.test.pollTasksOnce();
check(() => assert.equal(gets, 0));
state.tasks.T.waitingStopped = false;
await sandbox.test.pollTasksOnce();
check(() => assert.equal(gets, 1));
check(() => assert.equal(state.tasks.T.stage, 'analysis'));

reset();
elements.chatInput.value = 'one submission';
let acceptChat, posts = 0;
sandbox.postMock = () => { posts++; return new Promise(resolve => acceptChat = resolve); };
vm.runInContext('api = { post: () => postMock(), get: async () => ({ status: "running" }) }; ensureChatTarget = async () => ({ projectId: "P", conversationId: "C" });', sandbox);
const first = sandbox.test.submitChat();
await Promise.resolve();
const second = sandbox.test.submitChat();
await Promise.resolve();
check(() => assert.equal(posts, 1));
acceptChat({ task_id: 'CHAT', status: 'queued' });
await Promise.all([first, second]);
elements.chatInput.value = 'new draft';
await sandbox.test.submitChat();
check(() => assert.equal(posts, 1));
check(() => assert.equal(elements.chatInput.value, 'new draft'));
sandbox.test.stopWaiting('CHAT');
await sandbox.test.submitChat();
check(() => assert.equal(posts, 1));

reset();
state.contextDrafts.D = { context: structuredClone(context), dirty: false, approved: true };
let compareCalls = 0;
sandbox.compareMock = async path => { if (path.includes('/compare/')) { compareCalls++; return { task_id: 'COMPARE', status: 'queued' }; } return {}; };
vm.runInContext('api = { post: path => compareMock(path), get: async () => ({ status: "running" }), patch: () => { throw Error("unchanged context must not be saved again"); } };', sandbox);
await Promise.all([sandbox.test.requestCompare(), sandbox.test.requestCompare()]);
check(() => assert.equal(compareCalls, 1));
check(() => assert.equal(sandbox.test.activeResult().analysis_summary, 'saved summary'));
sandbox.test.stopWaiting('COMPARE');
await sandbox.test.requestCompare();
check(() => assert.equal(compareCalls, 1));

// Refresh credentials, but never replay a write request automatically.
globalThis.localStorage = storage;
const { SentaApi } = await import('./api.js');
const api = new SentaApi();
api.persistCredentials({ access_token: 'expired', refresh_token: 'refresh' });
let taskPosts = 0;
globalThis.fetch = async path => {
  if (path === '/api/client/refresh') return new Response(JSON.stringify({ ok: true, data: { access_token: 'fresh' } }), { status: 200 });
  taskPosts++;
  return new Response(JSON.stringify({ ok: false, error: 'expired' }), { status: 401 });
};
await assert.rejects(api.post('/api/client/compare/D', {}), error => error.code === 'auth_retry_required');
check(() => assert.equal(taskPosts, 1));
console.log(`frontend focused workspace/result/wait/draft regressions: ${checks} checks passed`);

reset();
vm.runInContext('globalThis.mergeMetadata = mergeTaskResultMetadata;', sandbox);
sandbox.mergeMetadata({ projectId: 'P', decisionId: 'D', contextVersion: 1 }, { degraded: true, model_switch: { from: 'primary', to: 'fallback' }, model_error: 'provider 401', recommended_option_id: 'WRONG' });
assert.equal(sandbox.test.activeResult().degraded, true);
assert.equal(sandbox.test.activeResult().model_switch.to, 'fallback');
assert.equal(sandbox.test.activeResult().recommended_option_id, 'A');
sandbox.mergeMetadata({ projectId: 'P', decisionId: 'D', contextVersion: 0 }, { model_switch: { to: 'old' } });
assert.equal(sandbox.test.activeResult().model_switch.to, 'fallback');
state.workspace.results[0].result_stale = true;
assert.equal(sandbox.test.activeResult(), null);
state.workspace.results[0].source_version = 0;
delete state.workspace.results[0].context_version;
delete state.workspace.results[0].currentDecisionResult.context_version;
assert.equal(sandbox.test.historicalResults().length, 1);
console.log('frontend focused fallback/source-version metadata regressions: 6 checks passed');

reset();
state.contextDrafts.D = { context: { ...context, problem: 'submitted draft' }, dirty: true };
let rejectSave;
sandbox.failedSave = () => new Promise((_resolve, reject) => rejectSave = reject);
vm.runInContext('api = { patch: () => failedSave() };', sandbox);
const failedSave = sandbox.test.saveContext({ quiet: true });
state.contextDrafts.D.context.problem = 'new draft during failed save';
rejectSave(Error('network unavailable'));
await assert.rejects(failedSave);
assert.equal(state.contextDrafts.D.context.problem, 'new draft during failed save');
assert.equal(state.contextDrafts.D.dirty, true);
console.log('frontend focused failed-save draft preservation: 2 checks passed');
