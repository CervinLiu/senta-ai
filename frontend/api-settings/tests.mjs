import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { fileURLToPath } from "node:url";
import { ApiSettingsClient, EMPTY_SETTINGS, publicSettings, validateBaseUrl, settingsBody, redactMessage } from "./client.js";
import { copies } from "./copy.js";
import { APP_META } from "../identity.js";
import { t } from "../i18n.js";

const here = fileURLToPath(new URL(".", import.meta.url));
const credentialKey = "senta.anonymous.credentials.v1";
const store = new Map();
const storageWrites = [];
globalThis.localStorage = {
  getItem(key) { return store.get(key) ?? null; },
  setItem(key, value) { storageWrites.push([key, value]); store.set(key, value); },
  removeItem(key) { storageWrites.push([key, null]); store.delete(key); },
};
const credentials = { user_id: "test-account", access_token: "test-access", refresh_token: "test-refresh", account: { mode: "email", account_id: "test-account" } };
function resetSession() { store.set(credentialKey, JSON.stringify(credentials)); }
function response(data, status = 200) { return { status, ok: status >= 200 && status < 300, async json() { return data; } }; }
const configured = { enabled: true, configured: true, base_url: "https://api.example.com/v1", model: "model-test", profile: "deepseek", key_set: true };

assert.equal(validateBaseUrl(" https://api.example.com/v1/ "), "https://api.example.com/v1");
for (const url of ["http://api.example.com/v1", "https://localhost/v1", "https://127.1/v1", "https://10.0.0.1/v1", "https://169.254.169.254/v1", "https://172.16.0.1/v1", "https://192.168.1.1/v1", "https://[::1]/v1", "https://api.internal/v1", "https://u:p@api.example.com/v1", "https://api.example.com/v1?api_key=x", "https://api.example.com/v1#x", "https://api.example.com/v1/chat/completions"]) {
  assert.throws(() => validateBaseUrl(url), { code: "invalid_base_url" }, url);
}
for (const profile of ["generic", "deepseek", "kimi"]) {
  assert.equal(settingsBody({ ...configured, profile, api_key: "test-personal-key" }).profile, profile);
}
assert.throws(() => settingsBody({ ...configured, api_key: "" }), { code: "missing_key" });
assert.throws(() => settingsBody({ ...configured, profile: "native" }, true), { code: "invalid_profile" });
assert.throws(() => settingsBody({ ...configured, model: " " }, true), { code: "invalid_model" });
assert.equal("api_key" in settingsBody({ ...configured, api_key: "" }, true), false);
assert.equal("api_key" in publicSettings({ ...configured, api_key: "must-not-return" }), false);
assert.equal(redactMessage("key=test-personal-key", "test-personal-key"), "key=[redacted]");
console.log("PASS validation, protocol options and key allowlist");

resetSession();
let calls = [];
globalThis.fetch = async (path, options) => { calls.push([path, options]); return response(configured); };
let client = new ApiSettingsClient();
assert.deepEqual(await client.get(), configured);
assert.equal(calls[0][1].headers.Authorization, "Bearer test-access");
assert.equal(calls[0][1].cache, "no-store");
assert.equal(calls[0][1].redirect, "error");
globalThis.fetch = async () => response({ ok: true, data: configured });
assert.deepEqual(await client.get(), configured);
globalThis.fetch = async () => response({ ok: false, error: { code: "bad_config", message: "Rejected test-personal-key" } }, 400);
const body = settingsBody({ ...configured, api_key: "test-personal-key" });
await assert.rejects(() => client.save(body), (error) => error.code === "bad_config" && !error.message.includes("test-personal-key") && error.payload === null);
assert.equal("api_key" in body, false);
globalThis.fetch = async () => ({ ok: true, status: 200, async json() { throw new Error(); } });
await assert.rejects(() => client.get(), { code: "invalid_response" });
console.log("PASS raw JSON, app envelopes, error redaction and non-JSON failure");

resetSession();
client = new ApiSettingsClient();
calls = [];
globalThis.fetch = async (path, options) => {
  calls.push([path, options]);
  if (path === "/api/client/refresh") return response({ ok: true, data: { access_token: "new-access", refresh_token: "new-refresh" } });
  if (calls.length === 1) return response({ detail: "expired" }, 401);
  return response(configured);
};
assert.deepEqual(await client.get(), configured);
assert.deepEqual(calls.map(([path]) => path), ["/api/user-api", "/api/client/refresh", "/api/user-api"]);
assert.equal(calls[2][1].headers.Authorization, "Bearer new-access");
resetSession();
client = new ApiSettingsClient();
calls = [];
await assert.rejects(() => client.save(settingsBody({ ...configured, api_key: "test-personal-key" })), { code: "auth_retry_required" });
assert.deepEqual(calls.map(([path]) => path), ["/api/user-api", "/api/client/refresh"]);
store.set(credentialKey, JSON.stringify({ ...credentials, user_id: "other-account" }));
await assert.rejects(() => client.delete(), { code: "account_changed" });
console.log("PASS shared refresh, GET retry, no repeated writes and account-change guard");

resetSession();
client = new ApiSettingsClient();
for (const mode of ["local", "email", "guest"]) {
  globalThis.fetch = async (path) => {
    assert.equal(path, "/api/client/auth/me");
    return response({ ok: true, data: { account: { mode, account_id: "test-account" } } });
  };
  assert.equal((await client.account()).mode, mode);
}
globalThis.fetch = async () => response({ ok: true, data: { account: null } });
assert.equal(await client.account(), null);
store.delete(credentialKey);
globalThis.fetch = async () => { assert.fail("No-account page must not bootstrap or call a model"); };
assert.equal(await client.account(), null);
console.log("PASS existing account modes, account-only access and no anonymous bootstrap");

const html = fs.readFileSync(`${here}index.html`, "utf8");
const mainHtml = fs.readFileSync(`${here}../index.html`, "utf8");
const source = fs.readFileSync(`${here}settings.js`, "utf8");
const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map((match) => match[1]);
assert.equal(new Set(ids).size, ids.length);
for (const [, key] of html.matchAll(/data-copy="([^"]+)"/g)) {
  for (const [locale, dictionary] of Object.entries(copies)) assert.ok(dictionary[key], `${locale}/${key}`);
}
assert.match(html, /id="apiKey"[^>]*type="password"[^>]*autocomplete="off"/);
assert.match(html, /id="configFields" disabled/);
assert.doesNotMatch(source, /sessionStorage|localStorage\.setItem|console\.|["']\.\.\/app\.js/);
for (const [, attrs] of [...mainHtml.matchAll(/<a ([^>]*href="\/api-settings\/"[^>]*)>/g), ...html.matchAll(/<a ([^>]*)>/g)]) {
  assert.match(attrs, /target="_blank"/);
  assert.match(attrs, /rel="noopener noreferrer"/);
}
const routes = JSON.parse(fs.readFileSync(`${here}../manus-routes.json`, "utf8")).routes;
assert.deepEqual(routes.map(({ path }) => path), ["/", "/beta/", "/api-settings/"]);
assert.equal(APP_META.version, "2.0.2");
assert.match(mainHtml, /id="appVersion"[^>]*>v2\.0\.2</);
assert.equal(t("zh-CN", "appTitle"), "Senta AI by FromAlpha · 辅助决策人工智能");
for (const locale of ["zh-TW", "en", "ja"]) assert.match(t(locale, "appTitle"), /^Senta AI by FromAlpha · /);
console.log("PASS static privacy controls, four-language copy, isolated links, branding and routes");

// Minimal DOM harness exercises actual page event handlers without a browser or real HTTP.
const nodes = Object.fromEntries(ids.map((id) => [id, {
  value: "", textContent: "", dataset: {}, disabled: false, checked: false, listeners: {},
  addEventListener(type, handler) { this.listeners[type] = handler; },
  showModal() { this.open = true; },
  close() { const wasOpen = this.open; this.open = false; if (wasOpen) this.listeners.close?.(); },
}]));
nodes.profile.value = "generic";
const translatedNodes = [...html.matchAll(/data-copy="([^"]+)"/g)].map(([, key]) => ({ dataset: { copy: key }, textContent: "" }));
globalThis.document = { documentElement: {}, title: "", getElementById(id) { return nodes[id]; }, querySelectorAll() { return translatedNodes; } };
const windowEvents = {};
globalThis.window = { addEventListener(type, fn) { windowEvents[type] = fn; } };
resetSession();
store.set("senta.locale.v1", "en");
let apiState = { ...configured };
calls = [];
globalThis.fetch = async (path, options) => {
  calls.push([path, options]);
  if (path === "/api/client/auth/me") return response({ ok: true, data: { account: { mode: "email", account_id: "test-account", login_masked: "t***@example.com" } } });
  assert.equal(path, "/api/user-api");
  if (options.method === "PUT") {
    const submitted = JSON.parse(options.body);
    apiState = { ...configured, ...submitted, key_set: true };
  }
  if (options.method === "DELETE") { apiState = { ...EMPTY_SETTINGS }; return response({ deleted: true }); }
  return response({ ...apiState, api_key: "must-not-populate" });
};
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
await import("./settings.js");
await settle();
assert.equal(nodes.configFields.disabled, false);
assert.equal(nodes.apiKey.value, "");
assert.match(nodes.keyState.textContent, /••••••••/);
const writesBefore = storageWrites.length;
nodes.apiKey.value = "test-personal-key";
const saving = nodes.settingsForm.listeners.submit({ preventDefault() {} });
assert.equal(nodes.apiKey.value, "", "Clear password field while request is pending");
await saving;
assert.match(nodes.status.textContent, /Saved/);
assert.match(nodes.status.textContent, /••••••••/);
assert.doesNotMatch(nodes.status.textContent, /test-personal-key|must-not-populate/);
assert.equal(storageWrites.length, writesBefore, "Personal key never stored locally");
await nodes.settingsForm.listeners.submit({ preventDefault() {} });
const lastPut = calls.filter(([, options]) => options.method === "PUT").at(-1);
assert.equal("api_key" in JSON.parse(lastPut[1].body), false, "Blank preserves saved key");
const deletesBefore = calls.filter(([, options]) => options.method === "DELETE").length;
nodes.delete.listeners.click();
assert.equal(nodes.deleteDialog.open, true);
assert.equal(calls.filter(([, options]) => options.method === "DELETE").length, deletesBefore);
nodes.deleteDialog.returnValue = "cancel";
nodes.deleteDialog.close();
await settle();
assert.equal(calls.filter(([, options]) => options.method === "DELETE").length, deletesBefore);
nodes.delete.listeners.click();
nodes.deleteDialog.returnValue = "confirm";
nodes.deleteDialog.close();
await settle();
assert.equal(calls.filter(([, options]) => options.method === "DELETE").length, deletesBefore + 1);
assert.match(nodes.status.textContent, /deleted/);
assert.equal(nodes.enabled.checked, false);
nodes.apiKey.value = "unsaved-secret";
windowEvents.pagehide();
assert.equal(nodes.apiKey.value, "");
windowEvents.storage({ key: credentialKey });
assert.equal(nodes.configFields.disabled, true);
assert.equal(nodes.baseUrl.value, "");
assert.ok(calls.every(([path]) => ["/api/client/auth/me", "/api/user-api"].includes(path)));
console.log("PASS page load/save/masked confirmation/blank-key save/confirm-cancel delete/account invalidation/pagehide privacy");

let opened = 0;
let scrolled = 0;
let focused = 0;
const context = {
  window: { location: { hash: "#localAccountSection" }, addEventListener() {} },
  document: {
    readyState: "complete",
    querySelector(selector) { return selector.includes("local-login") ? { focus() { focused++; } } : { click() { opened++; } }; },
    getElementById() { return { scrollIntoView() { scrolled++; } }; },
  },
};
vm.runInNewContext(fs.readFileSync(`${here}main-sign-in.js`, "utf8"), context);
assert.equal(opened, 1);
assert.equal(scrolled, 1);
assert.equal(focused, 1);
context.window.location.hash = "";
vm.runInNewContext(fs.readFileSync(`${here}main-sign-in.js`, "utf8"), context);
assert.equal(opened, 1, "Ordinary main page loads are unaffected");
console.log("PASS existing main sign-in hash handoff; all targeted tests are offline");
