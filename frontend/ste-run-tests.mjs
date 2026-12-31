import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';
const source = fs.readFileSync(new URL('./app.js', import.meta.url), 'utf8');
const helpers = source.slice(source.indexOf('// Optional local run state'), source.indexOf('function hasPendingTask'));
const calls = [];
let configured = false;
const context = vm.createContext({
  AbortController, window: { setTimeout, clearTimeout },
  api: { credentials: { access_token: 'offline-access' } },
  fetch: async (path, options = {}) => {
    calls.push({ path, options });
    const value = path === '/api/ste/status' ? { local_run_configured: configured }
      : path === '/api/ste/runs/start' ? { run_id: 'offline-run' } : { ok: true, data: { status: 'accepted' } };
    return { ok: true, json: async () => value };
  }
});
vm.runInContext(helpers, context);
assert.equal(await vm.runInContext('steRunStart()', context), null);
assert.equal(calls.length, 1); // No unconfigured local POST and no GPIO action.
configured = true;
assert.equal(await vm.runInContext('steRunStart()', context), 'offline-run');
assert.match(calls.at(-1).options.headers.Authorization, /^Bearer offline-access$/);
assert.equal(JSON.parse(calls.at(-1).options.body).preflight, true);
vm.runInContext('var one = {steRunId: "run-one"}; var two = {steRunId: "run-two"};', context);
await vm.runInContext('steRunState(one, {status: "running", stage: "model_call", progress: 30})', context);
const count = calls.length;
await vm.runInContext('steRunState(one, {status: "running", stage: "model_call", progress: 40})', context);
assert.equal(calls.length, count); // Same stage is not repeatedly posted on each poll.
await vm.runInContext('steRunFinish(one, "failed", "offline error")', context);
assert.equal(calls.at(-1).path, '/api/ste/runs/run-one/finish');
assert.equal(JSON.parse(calls.at(-1).options.body).result.message, 'offline error');
assert.equal('board_device_id' in JSON.parse(calls.at(-1).options.body), false);
assert.equal(vm.runInContext('two.steRunId', context), 'run-two');
assert.equal(vm.runInContext('one.steRunId', context), null);
assert.equal(source.includes('await steRunStart()'), false); // Chat never waits for local preflight.
console.log('STE run lifecycle: 5 focused checks passed (mocks only).');
