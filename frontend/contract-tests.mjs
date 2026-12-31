import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

function makeStorage() {
  const values = new Map();
  return {
    getItem(key) { return values.has(key) ? values.get(key) : null; },
    setItem(key, value) { values.set(key, String(value)); },
    removeItem(key) { values.delete(key); },
    clear() { values.clear(); },
  };
}

globalThis.localStorage = makeStorage();

const { SentaApi, ApiError } = await import("./api.js");

function jsonResponse(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "content-type": "application/json" },
  });
}

async function testRefreshSingleFlight() {
  const api = new SentaApi();
  api.persistCredentials({ access_token: "expired", refresh_token: "refresh-token" });
  let refreshCalls = 0;
  globalThis.fetch = async (path, options) => {
    assert.equal(path, "/api/client/refresh");
    assert.equal(options.method, "POST");
    assert.equal(options.headers.Authorization, undefined);
    refreshCalls += 1;
    await new Promise((resolve) => setTimeout(resolve, 10));
    return jsonResponse({ ok: true, data: { access_token: "fresh", refresh_token: "rotated", expires_in: 3600 } });
  };

  const [first, second] = await Promise.all([api.refresh(), api.refresh()]);
  assert.equal(refreshCalls, 1, "concurrent refresh calls must share one request");
  assert.equal(first.access_token, "fresh");
  assert.equal(second.refresh_token, "rotated");
}

async function testRawDownloadError() {
  const api = new SentaApi();
  api.persistCredentials({ access_token: "download-token", refresh_token: "refresh-token" });
  globalThis.fetch = async (path, options) => {
    assert.equal(path, "/v2/decisions/decision_1/export?format=json");
    assert.equal(options.headers.Authorization, "Bearer download-token");
    return jsonResponse({ ok: false, error: { code: "export_unavailable", message: "Export is unavailable" } }, 503);
  };

  await assert.rejects(
    () => api.download("/v2/decisions/decision_1/export?format=json"),
    (error) => error instanceof ApiError
      && error.status === 503
      && error.code === "export_unavailable"
      && error.message === "Export is unavailable",
  );
}

async function testNoSecretDirectModelRequest() {
  const apiSource = await readFile(new URL("./api.js", import.meta.url), "utf8");
  assert.doesNotMatch(apiSource, /https?:\/\/[^\s"']*(?:deepseek|moonshot|kimi)/i, "browser API layer must not call a model provider directly");
  assert.doesNotMatch(apiSource, /(?:DEEPSEEK_API_KEY|KIMI_API_KEY|process\.env)/, "browser API layer must not contain provider secrets");

  globalThis.localStorage.clear();
  const api = new SentaApi();
  let request;
  globalThis.fetch = async (path, options) => {
    request = { path, options };
    return jsonResponse({ ok: true, data: { project_id: "project_1" } });
  };
  await api.get("/api/client/workspace/project_1");
  assert.equal(request.path, "/api/client/workspace/project_1");
  assert.equal(request.options.headers.Authorization, undefined, "a missing anonymous credential must not trigger a secret fallback");
}

await testRefreshSingleFlight();
await testRawDownloadError();
await testNoSecretDirectModelRequest();
console.log("frontend offline API contract tests: passed");
