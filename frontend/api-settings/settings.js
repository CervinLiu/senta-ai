import { ApiSettingsClient, EMPTY_SETTINGS, settingsBody, redactMessage } from "./client.js";
import { copies, copy } from "./copy.js";

const nodes = Object.fromEntries([
  "locale", "accountSummary", "reload", "settingsForm", "configFields", "baseUrl", "model", "profile", "apiKey", "enabled", "keyState", "savedSummary", "save", "delete", "status", "deleteDialog",
].map((id) => [id, document.getElementById(id)]));
let locale = "zh-CN";
try {
  const savedLocale = localStorage.getItem("senta.locale.v1");
  if (copies[savedLocale]) locale = savedLocale;
} catch { /* Account storage may be unavailable; shared auth will report it. */ }
let account = null;
let saved = { ...EMPTY_SETTINGS };
let loaded = false;
let busy = false;
const client = new ApiSettingsClient({ onAuthLost: () => invalidateAccount() });
const text = (key, values) => copy(locale, key, values);

function status(key, values = {}, kind = "info") {
  nodes.status.textContent = text(key, values);
  nodes.status.dataset.kind = kind;
}
function render() {
  nodes.configFields.disabled = busy || !account || !loaded;
  nodes.reload.disabled = busy;
  nodes.delete.disabled = busy || !loaded || (!saved.configured && !saved.key_set);
  nodes.accountSummary.textContent = account
    ? text("account", { mode: text(account.mode), id: account.login_masked || account.account_id })
    : text("noAccount");
  nodes.keyState.textContent = text(saved.key_set ? "keySet" : "keyMissing");
  nodes.savedSummary.textContent = loaded ? text("summary", {
    state: text(saved.enabled ? "active" : "inactive"), configured: text(saved.configured ? "configured" : "unconfigured"), profile: saved.profile,
  }) : "";
}
function applyLocale() {
  document.documentElement.lang = locale;
  document.title = `${text("title")} · Senta AI by FromAlpha`;
  nodes.locale.value = locale;
  document.querySelectorAll("[data-copy]").forEach((node) => { node.textContent = text(node.dataset.copy); });
  render();
}
function applySaved(next) {
  saved = next;
  nodes.baseUrl.value = saved.base_url;
  nodes.model.value = saved.model;
  nodes.profile.value = saved.profile;
  nodes.enabled.checked = saved.enabled;
  // Never use any server-provided API key or key fragment, even as a placeholder.
  nodes.apiKey.value = "";
  render();
}
function invalidateAccount() {
  account = null;
  loaded = false;
  applySaved({ ...EMPTY_SETTINGS });
  nodes.deleteDialog.close();
}
function reportError(error) {
  const code = error?.code;
  if (code === "auth_retry_required") {
    loaded = false;
    render();
    status(code, {}, "error");
  } else if (error?.status === 401 || code === "account_changed") {
    invalidateAccount();
    status("auth_lost", {}, "error");
  } else if (copies[locale][code]) {
    status(code, {}, "error");
  } else {
    status("failed", { message: redactMessage(error?.message, nodes.apiKey.value.trim()) }, "error");
  }
}
async function load() {
  if (busy) return;
  busy = true;
  invalidateAccount();
  render();
  status("checking");
  try {
    account = await client.account();
    if (!account) { status("noAccount"); return; }
    const next = await client.get();
    loaded = true;
    applySaved(next);
    status("loaded", {}, "success");
  } catch (error) { reportError(error); }
  finally { busy = false; render(); }
}
async function save(event) {
  event.preventDefault();
  if (busy || !account || !loaded) return;
  let body;
  try {
    body = settingsBody({
      base_url: nodes.baseUrl.value, model: nodes.model.value, profile: nodes.profile.value,
      enabled: nodes.enabled.checked, api_key: nodes.apiKey.value,
    }, saved.key_set);
  } catch (error) { reportError(error); return; }
  // Keep the submitted key only in the pending request; do not persist it or show its suffix.
  nodes.apiKey.value = "";
  busy = true;
  render();
  status("busy");
  try {
    applySaved(await client.save(body));
    status("saved", { key: text(saved.key_set ? "keySet" : "keyMissing"), state: text(saved.enabled ? "active" : "inactive") }, "success");
  } catch (error) { reportError(error); }
  finally { delete body.api_key; nodes.apiKey.value = ""; busy = false; render(); }
}
async function remove() {
  if (busy || !account || !loaded) return;
  busy = true;
  nodes.apiKey.value = "";
  render();
  status("busy");
  try { applySaved(await client.delete()); status("removed", {}, "success"); }
  catch (error) { reportError(error); }
  finally { busy = false; render(); }
}

nodes.settingsForm.addEventListener("submit", save);
nodes.reload.addEventListener("click", load);
nodes.locale.addEventListener("change", () => {
  locale = nodes.locale.value;
  applyLocale();
  nodes.status.textContent = "";
});
nodes.delete.addEventListener("click", () => {
  if (busy || !account || !loaded) return;
  nodes.deleteDialog.returnValue = "cancel";
  nodes.deleteDialog.showModal();
});
nodes.deleteDialog.addEventListener("close", () => {
  if (nodes.deleteDialog.returnValue === "confirm") void remove();
});
window.addEventListener("pagehide", () => { nodes.apiKey.value = ""; });
window.addEventListener("pageshow", (event) => { if (event.persisted) void load(); });
window.addEventListener("storage", (event) => {
  // A login change in the main app must not let this tab edit the previous account’s settings.
  if (event.key === "senta.anonymous.credentials.v1" || event.key === null) {
    invalidateAccount();
    status("noAccount");
  }
});
applyLocale();
void load();
