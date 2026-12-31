import { SentaApi, ApiError, makeIdempotencyKey } from "./api.js";
import { SUPPORTED_LOCALES, applyTranslations, t } from "./i18n.js";
import { localAccount, getInviteCode, setInviteCode, setDeviceId, APP_META } from "./identity.js";

// The implementation is intentionally DOM-first: all business text is inserted with textContent
// or form properties, never interpolated into HTML. This keeps server and user content inert.

const STORAGE = {
  locale: "senta.locale.v1",
  drafts: "senta.message-drafts.v1",
  contextDrafts: "senta.context-drafts.v1",
  tasks: "senta.pending-tasks.v1",
  sidebar: "senta.sidebar-collapsed.v1",
  panels: "senta.right-panels.v1",
};

const state = {
  locale: safeGet(STORAGE.locale) || "zh-CN",
  credentials: null,
  capabilities: {},
  projects: [],
  workspace: null,
  projectId: null,
  conversationId: null,
  decisionId: null,
  channel: "rational",
  compareMode: "quick",
  search: "",
  activePane: "chat",
  network: "connecting",
  tasks: readJson(STORAGE.tasks, {}),
  contextDrafts: readJson(STORAGE.contextDrafts, {}),
  pendingMessages: {},
  plans: {},
  versionPreviews: {},
  profileEditing: {},
  panels: readJson(STORAGE.panels, { context: true, result: true }),
  automations: [],
  confirmationAction: null,
  accountTab: "local",
  // 背景保存后旧结论失效的标记：decision_id -> {from, to}
  staleResults: {},
};

const elements = {};
let api;
let pollTimer = null;
let pollInFlight = null;
let workspaceLoadSequence = 0;
let autoWorkspacePromise = null;
const resolvingTaskIds = new Set();
const taskPollControllers = new Map();
const compareSubmissions = new Set();
let chatSubmitting = false;

function safeGet(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}

function safeSet(key, value) {
  try { localStorage.setItem(key, value); } catch { /* local persistence may be disabled */ }
}

function safeRemove(key) {
  try { localStorage.removeItem(key); } catch { /* local persistence may be disabled */ }
}

function readJson(key, fallback) {
  try {
    const value = localStorage.getItem(key);
    return value ? JSON.parse(value) : fallback;
  } catch {
    return fallback;
  }
}

function writeJson(key, value) {
  safeSet(key, JSON.stringify(value));
}

function q(id) { return document.getElementById(id); }

function localize(key, values) { return t(state.locale, key, values); }

function uiText(zh, en) { return state.locale.startsWith("zh") ? zh : en; }

function initialEntity(prefix) {
  const raw = makeIdempotencyKey().replaceAll("-", "").slice(0, 18);
  return `${prefix}_${raw}`;
}

function text(value) {
  return value === null || value === undefined ? "" : String(value);
}

function array(value) { return Array.isArray(value) ? value : []; }

function clone(value) {
  return value === undefined ? undefined : JSON.parse(JSON.stringify(value));
}

function getProject(projectId = state.projectId) {
  return state.projects.find((project) => project.project_id === projectId) || null;
}

function getConversations() { return array(state.workspace?.conversations); }
function getMessages() { return array(state.workspace?.messages); }
function getDecisions() { return array(state.workspace?.decisions); }
function getEvidence() { return array(state.workspace?.evidence); }

function activeDecision() {
  const decision = getDecisions().find((entry) => entry.decision_id === state.decisionId) || null;
  const local = state.contextDrafts[state.decisionId];
  return local?.context || decision;
}

function activeServerDecision() {
  return getDecisions().find((entry) => entry.decision_id === state.decisionId) || null;
}

function resultDecisionId(entry) {
  return entry?.decision_id || entry?.context?.decision_id || entry?.currentDecisionResult?.decision_id || entry?.result?.decision_id;
}

function resultVersion(entry) {
  return entry?.currentDecisionResult?.context_version ?? entry?.result?.context_version ?? entry?.source_version ?? entry?.context_version ?? entry?.context?.version ?? entry?.version;
}

function decisionResultEntries() {
  const decision = activeServerDecision();
  const entries = array(state.workspace?.results).filter((entry) => resultDecisionId(entry) === state.decisionId);
  const analysis = state.workspace?.analysis_bydecision?.[state.decisionId];
  if (analysis) entries.push(analysis);
  if (decision?.result) entries.push({ decision_id: state.decisionId, context_version: decision.version, result: decision.result });
  const single = state.workspace?.result;
  if (single && (resultDecisionId(single) === state.decisionId || (!resultDecisionId(single) && getDecisions().length === 1))) entries.push(single);
  array(state.workspace?.versions?.[state.decisionId]).forEach((version) => {
    if (version.result || version.currentDecisionResult) entries.push({ ...version, decision_id: state.decisionId });
  });
  return entries;
}

function activeResult() {
  const context = activeServerDecision() || activeDecision();
  const contextVersion = context?.version;
  for (const entry of decisionResultEntries()) {
    const version = resultVersion(entry);
    const result = resultWithAnalysis(entry);
    if (!result) continue;
    if (entry.result_stale === true || result.result_stale === true) continue;
    if (version !== undefined && contextVersion !== undefined && String(version) !== String(contextVersion)) continue;
    if (version === undefined && state.staleResults[state.decisionId]) continue;
    return result;
  }
  return null;
}

function historicalResults() {
  const currentVersion = (activeServerDecision() || activeDecision())?.version;
  const seen = new Set();
  return decisionResultEntries().filter((entry) => {
    const version = resultVersion(entry);
    if (!resultWithAnalysis(entry) || version === undefined || String(version) === String(currentVersion) || seen.has(String(version))) return false;
    seen.add(String(version));
    return true;
  }).sort((a, b) => Number(resultVersion(b)) - Number(resultVersion(a)));
}

function resultWithAnalysis(entry) {
  if (!entry || typeof entry !== "object") return null;
  if (Object.hasOwn(entry, "currentDecisionResult") && !entry.currentDecisionResult && !entry.model_analysis && !entry.deliberation) return null;
  const result = entry.currentDecisionResult && typeof entry.currentDecisionResult === "object"
    ? entry.currentDecisionResult
    : entry.result && typeof entry.result === "object" ? entry.result : entry;
  return {
    ...result,
    ...(entry.analysis_summary !== undefined && result.analysis_summary === undefined ? { analysis_summary: entry.analysis_summary } : {}),
    ...(entry.model_analysis !== undefined && result.model_analysis === undefined ? { model_analysis: entry.model_analysis } : {}),
    ...(entry.deliberation !== undefined && result.deliberation === undefined ? { deliberation: entry.deliberation } : {}),
    ...(entry.usage !== undefined && result.usage === undefined ? { usage: entry.usage } : {}),
    ...(entry.degraded !== undefined && result.degraded === undefined ? { degraded: entry.degraded } : {}),
    ...(entry.model_switch !== undefined && result.model_switch === undefined ? { model_switch: entry.model_switch } : {}),
    ...(entry.context_version !== undefined && result.context_version === undefined ? { context_version: entry.context_version } : {}),
    ...(entry.decision_id !== undefined && result.decision_id === undefined ? { decision_id: entry.decision_id } : {}),
    ...(entry.model_error !== undefined && result.model_error === undefined ? { model_error: entry.model_error } : {}),
    ...(entry.result_stale !== undefined && result.result_stale === undefined ? { result_stale: entry.result_stale } : {}),
    ...(entry.source_version !== undefined && result.source_version === undefined ? { source_version: entry.source_version } : {}),
    ...(entry.current_context_version !== undefined && result.current_context_version === undefined ? { current_context_version: entry.current_context_version } : {}),
  };
}

function isContextDirty() { return Boolean(state.contextDrafts[state.decisionId]?.dirty); }

function contextDraftKey(decisionId = state.decisionId) { return decisionId ? decisionId : ""; }

function preserveContextDraft(context, dirty = true) {
  const decisionId = context?.decision_id || state.decisionId;
  if (!decisionId) return;
  state.contextDrafts[decisionId] = { context: clone(context), dirty, updatedAt: new Date().toISOString() };
  writeJson(STORAGE.contextDrafts, state.contextDrafts);
}

function clearContextDraft(decisionId = state.decisionId) {
  if (!decisionId) return;
  delete state.contextDrafts[decisionId];
  writeJson(STORAGE.contextDrafts, state.contextDrafts);
}

function draftKey({ projectId = state.projectId, conversationId = state.conversationId } = {}) {
  return `${projectId || "none"}:${conversationId || "none"}`;
}

function loadMessageDraft(target) {
  const drafts = readJson(STORAGE.drafts, {});
  return drafts[draftKey(target)] || "";
}

function saveMessageDraft(content, target) {
  const drafts = readJson(STORAGE.drafts, {});
  const key = draftKey(target);
  if (content) drafts[key] = content;
  else delete drafts[key];
  writeJson(STORAGE.drafts, drafts);
}

function persistTasks() { writeJson(STORAGE.tasks, state.tasks); }

function setNetwork(status) {
  state.network = status;
  if (!elements.networkState) return;
  const phrases = { connecting: localize("statusConnecting"), connected: localize("statusConnected"), offline: localize("statusOffline") };
  elements.networkState.textContent = phrases[status] || "";
  elements.networkState.className = `network-state ${status === "connected" ? "is-ok" : status === "offline" ? "is-error" : ""}`;
}

const TOAST_LIMIT = 3;
function toast(message, kind = "info") {
  const region = elements.toastRegion;
  const key = JSON.stringify([kind, message]);
  // 2026-11-07 修复：同类同文案只保留一条并重置计时器，避免连点（如反复切语言）
  // 追加出一列提示，在移动端盖住输入框。
  const existing = Array.from(region.children).find((node) => node.dataset.toastKey === key);
  if (existing) {
    window.clearTimeout(Number(existing.dataset.toastTimer));
    existing.dataset.toastTimer = String(window.setTimeout(() => existing.remove(), 4800));
    return;
  }
  const item = document.createElement("div");
  item.className = `toast ${kind}`;
  item.textContent = message;
  item.dataset.toastKey = key;
  region.append(item);
  item.dataset.toastTimer = String(window.setTimeout(() => item.remove(), 4800));
  // 上限：超出即移除最旧的，不让提示堆叠成墙。
  while (region.children.length > TOAST_LIMIT) region.firstElementChild.remove();
}

function closeMobileNav() {
  elements.appShell.classList.remove("mobile-nav-open");
  elements.mobileProjectNavButton?.setAttribute("aria-expanded", "false");
}

function formatError(error) {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  if (error && typeof error === "object" && typeof error.message === "string") return error.message;
  return text(error) || localize("serverUnavailable");
}

function taskErrorMessage(error) {
  if (!error) return "";
  if (typeof error === "object") return text(error.message || error.detail || error.error?.message || "");
  return text(error);
}

function showActionError(error) {
  const message = formatError(error);
  toast(localize("actionFailed", { message }), "error");
}

function element(tag, { className, textContent, attrs = {}, dataset = {} } = {}) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (textContent !== undefined) node.textContent = textContent;
  for (const [key, value] of Object.entries(attrs)) {
    if (value === false || value === null || value === undefined) continue;
    if (value === true) node.setAttribute(key, "");
    else node.setAttribute(key, String(value));
  }
  for (const [key, value] of Object.entries(dataset)) node.dataset[key] = String(value);
  return node;
}

function button(label, action, { className = "subtle-button", dataset = {}, disabled = false, title = "" } = {}) {
  const node = element("button", { className, textContent: label, dataset: { action, ...dataset }, attrs: { type: "button", title: title || undefined } });
  node.disabled = disabled;
  return node;
}

function field(labelText, control) {
  const label = element("label", { textContent: labelText });
  label.append(control);
  return label;
}

function input(value, { type = "text", placeholder = "", min, max, step, className = "", checked } = {}) {
  const node = element("input", { className, attrs: { type, placeholder, min, max, step } });
  if (type === "checkbox") node.checked = Boolean(checked);
  else node.value = text(value);
  return node;
}

function textarea(value, { placeholder = "", rows = 2, className = "" } = {}) {
  const node = element("textarea", { className, attrs: { placeholder, rows } });
  node.value = text(value);
  return node;
}

function select(value, options, { className = "" } = {}) {
  const node = element("select", { className });
  options.forEach(({ value: optionValue, label }) => {
    const option = element("option", { textContent: label, attrs: { value: optionValue } });
    option.selected = String(value) === String(optionValue);
    node.append(option);
  });
  return node;
}

function removeChildren(node) { while (node.firstChild) node.removeChild(node.firstChild); }

function initElements() {
  [
    "contextTaskRegion", "resultTaskRegion",
    "appShell", "projectSearch", "projectCount", "projectList", "projectEyebrow", "projectTitle", "projectDescription", "networkState", "conversationSelect", "newConversationButton", "uploadButton", "evidenceInput", "messageList", "emptyConversation", "taskRegion", "chatForm", "chatInput", "sendButton", "composerNote", "contextPane", "resultPane", "contextPanelToggle", "resultPanelToggle", "contextContent", "resultContent", "createDecisionButton", "projectDialog", "projectForm", "newProjectName", "newProjectDescription", "decisionDialog", "decisionForm", "decisionProblem", "projectMenuDialog", "menuProjectTitle", "confirmDialog", "confirmForm", "confirmEyebrow", "confirmTitle", "confirmDescription", "confirmNoteWrap", "confirmNote", "confirmButton", "settingsDialog", "capabilitiesContent", "profileEnabled", "profileContent", "profileForm", "profileStatement", "automationContent", "automationDialog", "automationForm",     "automationName", "automationTrigger", "automationSpec", "toastRegion", "mobileProjectNavButton",
    "deviceIdValue", "inviteCodeInput", "appVersion", "localAccountSection", "aboutSection",
    "accountIdValue", "recoverInput", "accountStatus", "emailInput", "emailPasswordInput",
    "accountModeValue",
  ].forEach((id) => { elements[id] = q(id); });
}

function applyLocale() {
  if (!SUPPORTED_LOCALES.includes(state.locale)) state.locale = "zh-CN";
  safeSet(STORAGE.locale, state.locale);
  applyTranslations(state.locale);
  renderAll();
}

function initialRender() {
  applyTranslations(state.locale);
  elements.appShell.classList.toggle("sidebar-collapsed", safeGet(STORAGE.sidebar) === "true");
  setNetwork(state.network);
  renderAll();
}

function renderAll() {
  renderProjects();
  renderHeader();
  renderConversationChoice();
  renderConversation();
  renderTasks();
  renderContext();
  renderResult();
  renderCapabilities();
  renderLocalAccount();
  renderProfiles();
  renderAutomations();
  renderPanelState();
  updateControlState();
  applyMobilePane();
  document.querySelectorAll(".language-options button[data-locale]").forEach((node) => {
    node.classList.toggle("active", node.dataset.locale === state.locale);
  });
}

function renderProjects() {
  removeChildren(elements.projectList);
  const query = state.search.trim().toLocaleLowerCase();
  const projects = state.projects.filter((project) => {
    if (!query) return true;
    return `${project.name || ""} ${project.description || ""}`.toLocaleLowerCase().includes(query);
  });
  // 决策行只在有查询词时出现，但必须和项目行一起渲染：早期版本在"没有匹配项目名"时
  // 提前 return，导致只匹配决策问题（而非项目名）的搜索永远搜不到决策，历史决策无法切换。
  const matchedDecisions = (query && state.workspace)
    ? getDecisions().filter((decision) => text(decision.problem).toLocaleLowerCase().includes(query))
    : [];
  elements.projectCount.textContent = String(state.projects.length);
  projects.forEach((project) => {
    const row = element("button", { className: `project-row ${project.project_id === state.projectId ? "active" : ""}`, dataset: { action: "select-project", projectId: project.project_id }, attrs: { type: "button" } });
    row.append(element("span", { className: "project-row-mark", attrs: { "aria-hidden": "true" } }));
    const copy = element("span", { className: "project-row-text" });
    copy.append(element("span", { className: "project-row-name", textContent: text(project.name) || localize("untitledWorkspace") }));
    if (project.description) copy.append(element("span", { className: "project-row-meta", textContent: text(project.description) }));
    row.append(copy);
    elements.projectList.append(row);
  });
  matchedDecisions.forEach((decision) => {
    const row = element("button", { className: `project-row ${decision.decision_id === state.decisionId ? "active" : ""}`, dataset: { action: "select-decision", decisionId: decision.decision_id }, attrs: { type: "button" } });
    row.append(element("span", { className: "project-row-mark", attrs: { "aria-hidden": "true" } }));
    const copy = element("span", { className: "project-row-text" });
    copy.append(element("span", { className: "project-row-name", textContent: text(decision.problem) || localize("newDecision") }));
    copy.append(element("span", { className: "project-row-meta", textContent: `${localize("result")} · ${text(decision.status) || "draft"}` }));
    row.append(copy);
    elements.projectList.append(row);
  });
  if (!projects.length && !matchedDecisions.length) {
    elements.projectList.append(element("p", { className: "project-list-empty", textContent: state.projects.length ? localize("noMatchingProjects") : localize("noProjects") }));
  }
}

function renderHeader() {
  const project = getProject();
  elements.projectEyebrow.textContent = localize("workspace");
  elements.projectTitle.textContent = project?.name || localize("untitledWorkspace");
  elements.projectDescription.textContent = project?.description || "";
  elements.menuProjectTitle.textContent = project?.name || "—";
}

function conversationLabel(conversation, index) {
  const title = text(conversation?.title || conversation?.name).trim();
  if (title) return title;
  const createdAt = text(conversation?.created_at || conversation?.createdAt).trim();
  return createdAt ? `${localize("conversation")} · ${createdAt.slice(0, 16).replace("T", " ")}` : `${localize("conversation")} ${index + 1}`;
}

function renderConversationChoice() {
  if (!elements.conversationSelect) return;
  elements.conversationSelect.setAttribute("aria-label", localize("chooseConversation"));
  removeChildren(elements.conversationSelect);
  const conversations = getConversations();
  if (!conversations.length) {
    elements.conversationSelect.append(element("option", { textContent: localize("noConversation"), attrs: { value: "" } }));
    elements.conversationSelect.disabled = true;
    return;
  }
  conversations.forEach((conversation, index) => {
    const option = element("option", {
      textContent: conversationLabel(conversation, index),
      attrs: { value: conversation.conversation_id },
    });
    option.selected = conversation.conversation_id === state.conversationId;
    elements.conversationSelect.append(option);
  });
  elements.conversationSelect.disabled = false;
}

function renderPanelState() {
  const panels = state.panels && typeof state.panels === "object" ? state.panels : { context: false, result: true };
  state.panels = panels;
  [["context", elements.contextPane, elements.contextPanelToggle], ["result", elements.resultPane, elements.resultPanelToggle]].forEach(([name, pane, toggle]) => {
    const collapsed = Boolean(panels[name]);
    pane?.classList.toggle("is-collapsed", collapsed);
    if (toggle) {
      toggle.textContent = collapsed ? "‹" : "›";
      toggle.setAttribute("aria-label", localize(collapsed ? "expandPanel" : "collapsePanel"));
      toggle.setAttribute("title", localize(collapsed ? "expandPanel" : "collapsePanel"));
    }
  });
}

function displayMessageRole(role) {
  const value = text(role).toLowerCase();
  if (value === "user") return "user";
  if (value === "assistant") return "assistant";
  return "system";
}

function messageLabel(message) {
  const role = displayMessageRole(message.role);
  if (role === "user") return localize("userSource");
  if (role === "assistant") return "Senta";
  return text(message.channel) || "Senta";
}

function appendMessage({ content, role, channel, pending = false, failed = false, messageId, message_id }) {
  const normalizedRole = displayMessageRole(role);
  const item = element("article", { className: `message ${normalizedRole}${pending ? " pending" : ""}${failed ? " failed" : ""}`, attrs: { "data-message-id": messageId || message_id || undefined } });
  item.append(element("span", { className: "message-meta", textContent: messageLabel({ role, channel }) }));
  const fullText = text(content);
  if (fullText.length > 1000 || fullText.split("\n").length > 12) {
    const fold = element("details", { className: "message-bubble" });
    const summary = element("summary", { textContent: `${fullText.slice(0, 180).trimEnd()}… · ${uiText("展开全文", "Read full message")}` });
    fold.append(summary, element("div", { textContent: fullText }));
    fold.addEventListener("toggle", () => { summary.textContent = fold.open ? uiText("收起全文", "Collapse message") : `${fullText.slice(0, 180).trimEnd()}… · ${uiText("展开全文", "Read full message")}`; });
    item.append(fold);
  } else item.append(element("div", { className: "message-bubble", textContent: fullText }));
  return item;
}

function renderConversation() {
  const scrollTop = elements.messageList.scrollTop;
  const atBottom = elements.messageList.scrollHeight - elements.messageList.clientHeight - scrollTop < 80;
  const expanded = new Set(Array.from(elements.messageList.querySelectorAll("[data-message-id] details[open]")).map((node) => node.closest("[data-message-id]").dataset.messageId));
  removeChildren(elements.messageList);
  const messages = getMessages().filter((message) => !state.conversationId || message.conversation_id === state.conversationId);
  messages.forEach((message) => elements.messageList.append(appendMessage(message)));
  Object.values(state.pendingMessages)
    .filter((message) => message.projectId === state.projectId && message.conversationId === state.conversationId)
    .forEach((message) => elements.messageList.append(appendMessage(message)));
  const hasMessages = messages.length > 0 || Object.values(state.pendingMessages).some((entry) => entry.projectId === state.projectId && entry.conversationId === state.conversationId);
  // 2026-11-07 修复：项目内空会话也要有下一步引导，不再因为有项目就整块隐藏空态。
  // 无项目 → "开始一个项目"；有项目但无消息 → "写下问题 / 添加资料 / 建立背景"。
  elements.emptyConversation.classList.toggle("hidden", hasMessages);
  elements.emptyConversation.classList.toggle("is-in-project", Boolean(state.projectId) && !hasMessages);
  elements.messageList.classList.toggle("hidden", !hasMessages);
  elements.messageList.querySelectorAll("[data-message-id]").forEach((node) => {
    if (expanded.has(node.dataset.messageId) && node.querySelector("details")) node.querySelector("details").open = true;
  });
  requestAnimationFrame(() => { elements.messageList.scrollTop = atBottom ? elements.messageList.scrollHeight : scrollTop; });
}

function statusForTask(task) {
  switch (task.status) {
    case "queued": return localize("taskQueued");
    case "running": return localize("taskRunning");
    case "cancel_requested": return localize("taskCancelling");
    case "completed": return localize("taskCompleted");
    case "cancelled": return localize("taskCancelled");
    case "failed": return localize("taskFailed");
    default: return localize("taskRestored");
  }
}

function renderTasks() {
  [elements.taskRegion, elements.contextTaskRegion, elements.resultTaskRegion].filter(Boolean).forEach((region) => {
    removeChildren(region);
    Object.values(state.tasks)
      .filter((task) => task.projectId === state.projectId && (region === elements.taskRegion ? task.kind === "compare" || task.conversationId === state.conversationId : task.kind === "compare" && task.decisionId === state.decisionId))
      .forEach((task) => {
      const visualStatus = task.waitingStopped ? "waiting-stopped" : task.status === "cancel_requested" ? "cancel-requested" : task.status || "queued";
      const card = element("div", { className: `task-card ${visualStatus}` });
      const copy = element("div", { className: "task-copy" });
      const label = task.kind === "compare" ? localize("compareTask") : localize("chatTask");
      copy.append(element("strong", { textContent: `${label} · ${task.waitingStopped ? uiText("已停止等待", "Waiting stopped") : statusForTask(task)}` }));
      if (task.stage) copy.append(element("span", { className: "task-stage", textContent: localize("taskStage", { stage: task.stage }) }));
      const elapsed = Math.max(0, Math.floor((Date.now() - (Number(task.createdAt) || Date.now())) / 1000));
      const hint = task.waitingStopped
        ? uiText("仅停止状态查询；服务端可能仍在处理。继续查询不会重新提交。", "Only status checks stopped; the server may still be working. Resume checks without resubmitting.")
        : uiText(`已等待 ${elapsed} 秒；${elapsed >= 60 ? "处理较久，可能在排队或等待模型。" : "正在查询服务端状态。"}不会自动重新提交。`, `Waiting ${elapsed}s; ${elapsed >= 60 ? "processing may be queued or waiting for a model. " : "checking server status. "}No automatic resubmission.`);
      copy.append(element("span", { className: "task-hint", textContent: hint }));
      if (task.error) copy.append(element("span", { className: "task-error", textContent: taskErrorMessage(task.error) }));
      card.append(copy);
      const actions = element("div", { className: "task-buttons" });
      actions.append(button(task.waitingStopped ? uiText("继续查询", "Resume checks") : uiText("停止等待", "Stop waiting"), task.waitingStopped ? "resume-waiting" : "stop-waiting", { className: "cancel-task", dataset: { taskId: task.taskId } }));
      if (["queued", "running"].includes(task.status)) actions.append(button(localize("cancelTask"), "cancel-task", { className: "cancel-task", dataset: { taskId: task.taskId } }));
      card.append(actions);
      region.append(card);
    });
  });
  updateControlState();
}

function sourceLabel(source) {
  const value = text(source).toLowerCase();
  if (["model", "inference", "ai"].includes(value) || value.includes("model")) return localize("inferenceSource");
  if (value.includes("import") || value.includes("evidence")) return localize("importedSource");
  if (value === "user" || value.includes("user") || value.includes("api:user")) return localize("userSource");
  return text(source) || localize("unknownSource");
}

function sourceLine(source) {
  const inference = /model|inference|ai/i.test(text(source));
  const line = element("div", { className: "source-line" });
  line.append(element("span", { textContent: localize("source") }));
  line.append(element("span", { className: `source-tag${inference ? " inference" : ""}`, textContent: sourceLabel(source) }));
  return line;
}

function contextSection(title, count, content, { open = false } = {}) {
  const details = element("details", { className: "context-section", attrs: { open } });
  const summary = element("summary");
  summary.append(element("span", { textContent: title }));
  summary.append(element("span", { className: "context-section-count", textContent: String(count) }));
  details.append(summary);
  const body = element("div", { className: "context-section-body" });
  body.append(content);
  details.append(body);
  return details;
}

function bindContextInput(node, mutate) {
  node.addEventListener("input", () => {
    const context = activeDecision();
    if (!context) return;
    mutate(context, node);
    preserveContextDraft(context, true);
    renderContextToolbarOnly();
  });
  node.addEventListener("change", () => {
    const context = activeDecision();
    if (!context) return;
    mutate(context, node);
    preserveContextDraft(context, true);
    renderContext();
  });
}

function addRemoveButton(item, collectionKey, itemIdKey, id) {
  const remove = button("×", "remove-context-item", { className: "remove-item", dataset: { collection: collectionKey, idKey: itemIdKey, id } });
  remove.setAttribute("aria-label", "Remove");
  item.classList.add("has-remove");
  item.append(remove);
}

function renderContextToolbarOnly() {
  const toolbar = elements.contextContent.querySelector(".context-toolbar");
  if (!toolbar) return;
  const status = toolbar.querySelector(".context-status");
  if (status) {
    removeChildren(status);
    status.append(element("span", { className: `status-dot ${isContextDirty() ? "dirty" : "saved"}` }));
    status.append(document.createTextNode(isContextDirty() ? localize("unsavedBackground") : localize("savedBackground")));
  }
}

function renderContext() {
  removeChildren(elements.contextContent);
  const context = activeDecision();
  if (!state.projectId) {
    elements.contextContent.append(element("p", { className: "panel-empty", textContent: localize("noProjectSelected") }));
    return;
  }
  if (!context) {
    const wrap = element("div", { className: "panel-empty" });
    wrap.append(document.createTextNode(localize("noDecision")));
    wrap.append(button(localize("createDecisionShort"), "create-decision", { className: "text-button" }));
    elements.contextContent.append(wrap);
    return;
  }

  const toolbar = element("div", { className: "context-toolbar" });
  const status = element("div", { className: "context-status" });
  status.append(element("span", { className: `status-dot ${isContextDirty() ? "dirty" : "saved"}` }));
  status.append(document.createTextNode(isContextDirty() ? localize("unsavedBackground") : localize("savedBackground")));
  toolbar.append(status);
  const save = button(localize("saveBackground"), "save-context", { className: "subtle-button" });
  const compare = button(localize("saveAndCompare"), "request-compare", { className: "primary-button" });
  const mode = select(state.compareMode, [
    { value: "quick", label: localize("quickComparison") },
    { value: "deep", label: localize("deepComparison") },
  ]);
  mode.setAttribute("aria-label", localize("comparisonMode"));
  mode.addEventListener("change", () => { state.compareMode = mode.value; });
  toolbar.append(mode, save, compare);
  elements.contextContent.append(toolbar);

  const confirmation = element("div", { className: "context-confirmation" });
  const label = element("label");
  const approved = input("", { type: "checkbox", checked: Boolean(state.contextDrafts[context.decision_id]?.approved) });
  approved.addEventListener("change", () => {
    const entry = state.contextDrafts[context.decision_id] || { context: clone(context), dirty: false };
    entry.approved = approved.checked;
    state.contextDrafts[context.decision_id] = entry;
    writeJson(STORAGE.contextDrafts, state.contextDrafts);
  });
  label.append(approved, document.createTextNode(localize("confirmUnderstanding")));
  confirmation.append(label, element("p", { textContent: localize("confirmationNote") }));
  elements.contextContent.append(confirmation);

  const problemBody = element("div");
  const problem = textarea(context.problem, { className: "edit-problem", rows: 3 });
  bindContextInput(problem, (draft) => { draft.problem = problem.value; });
  problemBody.append(problem);
  elements.contextContent.append(contextSection(localize("problem"), context.problem ? 1 : 0, problemBody, { open: true }));

  elements.contextContent.append(renderGoals(context));
  elements.contextContent.append(renderOptions(context));
  elements.contextContent.append(renderConstraints(context));
  elements.contextContent.append(renderPreferences(context));
  elements.contextContent.append(renderFacts(context));
  elements.contextContent.append(renderUnknowns(context));
  elements.contextContent.append(renderEvidence());
}

function renderGoals(context) {
  const body = element("div");
  array(context.goals).forEach((goal) => {
    const item = element("div", { className: "context-item" });
    const grid = element("div", { className: "context-item-grid" });
    const statement = input(goal.statement, { placeholder: localize("goalStatement") });
    const priority = input(goal.priority ?? 1, { type: "number", min: 1, max: 10 });
    bindContextInput(statement, (draft) => { findEntity(draft.goals, "goal_id", goal.goal_id).statement = statement.value; });
    bindContextInput(priority, (draft) => { findEntity(draft.goals, "goal_id", goal.goal_id).priority = Number(priority.value) || 1; });
    grid.append(field(localize("goalStatement"), statement), field(localize("priority"), priority));
    item.append(grid, sourceLine(goal.source));
    addRemoveButton(item, "goals", "goal_id", goal.goal_id);
    body.append(item);
  });
  body.append(button(`+ ${localize("addGoal")}`, "add-context-item", { className: "add-inline", dataset: { collection: "goals" } }));
  return contextSection(localize("goals"), array(context.goals).length, body);
}

function renderOptions(context) {
  const body = element("div");
  array(context.options).forEach((option) => {
    const item = element("div", { className: "context-item" });
    const name = input(option.name, { placeholder: localize("optionName") });
    const description = textarea(option.description, { placeholder: localize("optionDescription"), rows: 2 });
    bindContextInput(name, (draft) => { findEntity(draft.options, "option_id", option.option_id).name = name.value; });
    bindContextInput(description, (draft) => { findEntity(draft.options, "option_id", option.option_id).description = description.value; });
    item.append(field(localize("optionName"), name), field(localize("optionDescription"), description));
    const attrs = element("div", { className: "attribute-grid" });
    [["cost", localize("cost")], ["time_days", localize("timeDays")], ["risk", localize("risk")], ["benefit", localize("benefit")]].forEach(([key, label]) => {
      const attr = input(option.attributes?.[key] ?? "", { type: "number", step: "any" });
      bindContextInput(attr, (draft) => {
        const target = findEntity(draft.options, "option_id", option.option_id);
        target.attributes ||= {};
        if (attr.value === "") delete target.attributes[key];
        else target.attributes[key] = Number(attr.value);
      });
      attrs.append(field(label, attr));
    });
    item.append(attrs, sourceLine(option.source));
    addRemoveButton(item, "options", "option_id", option.option_id);
    body.append(item);
  });
  body.append(button(`+ ${localize("addOption")}`, "add-context-item", { className: "add-inline", dataset: { collection: "options" } }));
  return contextSection(localize("options"), array(context.options).length, body, { open: array(context.options).length > 0 });
}

function renderConstraints(context) {
  const body = element("div");
  array(context.constraints).forEach((constraint) => {
    const item = element("div", { className: `context-item constraint-item ${constraint.kind === "hard" ? "hard" : ""}` });
    const kind = select(constraint.kind || "hard", [{ value: "hard", label: localize("hard") }, { value: "soft", label: localize("soft") }], { className: "constraint-kind" });
    const statement = input(constraint.statement, { placeholder: localize("constraintStatement") });
    bindContextInput(kind, (draft) => { findEntity(draft.constraints, "constraint_id", constraint.constraint_id).kind = kind.value; });
    bindContextInput(statement, (draft) => { findEntity(draft.constraints, "constraint_id", constraint.constraint_id).statement = statement.value; });
    item.append(kind, field(localize("constraintStatement"), statement));
    const pair = element("div", { className: "inline-pair" });
    const attribute = input(constraint.check?.attribute ?? "", { placeholder: localize("checkAttribute") });
    // 后端统一用 ==；历史草稿里可能存着 "="，渲染时归一，避免同一规则出现两种写法。
    const rawOp = constraint.check?.op === "=" ? "==" : constraint.check?.op ?? "<=";
    const operator = select(rawOp, [{ value: "<=", label: "≤" }, { value: ">=", label: "≥" }, { value: "==", label: "=" }, { value: "!=", label: "≠" }]);
    const rawValue = constraint.check?.value;
    // 阈值必须是数字控件：预算这类硬限制按字符串传上去，后端比较会变成
    // "类型不兼容"，超预算方案反而逃过淘汰。
    const threshold = input(rawValue ?? "", { type: "number", step: "any", placeholder: localize("checkValue") });

    const setCheck = (draft) => {
      const target = findEntity(draft.constraints, "constraint_id", constraint.constraint_id);
      const raw = threshold.value;
      const numeric = raw === "" ? "" : Number(raw);
      const check = {
        attribute: attribute.value.trim(),
        op: operator.value,
        value: raw === "" ? "" : Number.isFinite(numeric) ? numeric : raw,
      };
      if (!check.attribute && check.value === "") delete target.check;
      else target.check = check;
    };
    bindContextInput(attribute, setCheck);
    bindContextInput(operator, setCheck);
    bindContextInput(threshold, setCheck);
    pair.append(field(localize("checkAttribute"), attribute), field(localize("checkOperator"), operator));
    item.append(pair, field(localize("checkValue"), threshold), sourceLine(constraint.source));
    addRemoveButton(item, "constraints", "constraint_id", constraint.constraint_id);
    body.append(item);
  });
  body.append(button(`+ ${localize("addConstraint")}`, "add-context-item", { className: "add-inline", dataset: { collection: "constraints" } }));
  return contextSection(localize("constraints"), array(context.constraints).length, body, { open: array(context.constraints).length > 0 });
}

function renderPreferences(context) {
  const body = element("div");
  array(context.preferences).forEach((preference) => {
    const item = element("div", { className: "context-item" });
    const dimension = input(preference.dimension, { placeholder: localize("dimension") });
    const weight = input(preference.weight ?? "", { type: "number", min: 0, max: 10, step: "0.1" });
    const direction = select(preference.direction || "max", [
      { value: "max", label: localize("maximize") },
      { value: "min", label: localize("minimize") },
    ]);
    bindContextInput(dimension, (draft) => { findEntity(draft.preferences, "preference_id", preference.preference_id).dimension = dimension.value; });
    bindContextInput(weight, (draft) => {
      const target = findEntity(draft.preferences, "preference_id", preference.preference_id);
      if (weight.value === "") delete target.weight;
      else target.weight = Number(weight.value);
    });
    bindContextInput(direction, (draft) => { findEntity(draft.preferences, "preference_id", preference.preference_id).direction = direction.value; });
    const pair = element("div", { className: "inline-pair" });
    pair.append(field(localize("dimension"), dimension), field(localize("weight"), weight));
    item.append(pair, field(localize("direction"), direction), sourceLine(preference.source));
    addRemoveButton(item, "preferences", "preference_id", preference.preference_id);
    body.append(item);
  });
  body.append(button(`+ ${localize("addPreference")}`, "add-context-item", { className: "add-inline", dataset: { collection: "preferences" } }));
  return contextSection(localize("preferences"), array(context.preferences).length, body, { open: array(context.preferences).length > 0 });
}

function renderFacts(context) {
  const body = element("div");
  array(context.facts).forEach((fact) => {
    const item = element("div", { className: "context-item" });
    const statement = textarea(fact.statement, { placeholder: localize("factStatement"), rows: 2 });
    bindContextInput(statement, (draft) => { findEntity(draft.facts, "fact_id", fact.fact_id).statement = statement.value; });
    item.append(field(localize("factStatement"), statement), sourceLine(fact.source || fact.kind));
    addRemoveButton(item, "facts", "fact_id", fact.fact_id);
    body.append(item);
  });
  body.append(button(`+ ${localize("addFact")}`, "add-context-item", { className: "add-inline", dataset: { collection: "facts" } }));
  return contextSection(localize("facts"), array(context.facts).length, body);
}

function renderUnknowns(context) {
  const body = element("div");
  array(context.unknowns).forEach((unknown) => {
    const item = element("div", { className: "context-item unknown-item" });
    const question = textarea(unknown.question, { placeholder: localize("unknownQuestion"), rows: 2 });
    const impact = input(unknown.impact, { placeholder: localize("unknownImpact") });
    const blocking = input("", { type: "checkbox", checked: Boolean(unknown.blocking) });
    bindContextInput(question, (draft) => { findEntity(draft.unknowns, "unknown_id", unknown.unknown_id).question = question.value; });
    bindContextInput(impact, (draft) => { findEntity(draft.unknowns, "unknown_id", unknown.unknown_id).impact = impact.value; });
    bindContextInput(blocking, (draft) => { findEntity(draft.unknowns, "unknown_id", unknown.unknown_id).blocking = blocking.checked; });
    const blockLabel = element("label");
    blockLabel.append(blocking, document.createTextNode(` ${localize("blocking")}`));
    item.append(field(localize("unknownQuestion"), question), field(localize("unknownImpact"), impact), blockLabel);
    addRemoveButton(item, "unknowns", "unknown_id", unknown.unknown_id);
    body.append(item);
  });
  body.append(button(`+ ${localize("addUnknown")}`, "add-context-item", { className: "add-inline", dataset: { collection: "unknowns" } }));
  return contextSection(localize("unknowns"), array(context.unknowns).length, body);
}

function evidenceId(entry) { return entry?.evidence_id || entry?.id || entry?.internal_id || ""; }

function renderEvidence() {
  const evidence = getEvidence();
  const body = element("div");
  if (!evidence.length) {
    body.append(element("p", { className: "settings-empty", textContent: localize("noMaterials") }));
  } else {
    evidence.forEach((entry) => {
      const item = element("div", { className: "context-item has-remove" });
      item.append(element("strong", { textContent: text(entry.title) || text(entry.filename) || evidenceId(entry) }));
      item.append(element("div", { className: "source-line", textContent: localize("materialStatus", { status: text(entry.status) || "—" }) }));
      const id = evidenceId(entry);
      const source = text(entry.source_url || entry.source || entry.origin || entry.filename || "");
      if (source) item.append(element("div", { className: "source-line", textContent: `${localize("sourceReference")}：${source}` }));
      if (id) {
        const actions = element("div", { className: "evidence-actions" });
        actions.append(button(localize("downloadOriginal"), "download-evidence", { className: "text-button", dataset: { evidenceId: id, filename: entry.filename || entry.title || "" } }));
        item.append(actions, button("×", "request-delete-evidence", { className: "remove-item", dataset: { evidenceId: id } }));
      }
      body.append(item);
    });
  }
  const voice = element("p", { className: "context-warning", textContent: localize("speechUnavailable") });
  body.append(voice);
  return contextSection(localize("materialTitle"), evidence.length, body);
}

function findEntity(collection, idKey, id) {
  const entity = array(collection).find((entry) => entry?.[idKey] === id);
  if (!entity) throw new Error("Background item not found");
  return entity;
}

function addContextItem(collection) {
  const context = activeDecision();
  if (!context) return;
  context[collection] ||= [];
  const items = context[collection];
  const templates = {
    goals: { goal_id: initialEntity("goal"), statement: "", source: "user" },
    options: { option_id: initialEntity("option"), name: "", description: "", attributes: {}, source: "user" },
    constraints: { constraint_id: initialEntity("constraint"), kind: "hard", statement: "", source: "user" },
    preferences: { preference_id: initialEntity("preference"), dimension: "", direction: "max", kind: "explicit", source: "user" },
    facts: { fact_id: initialEntity("fact"), statement: "", kind: "fact", source: "user", source_ids: [] },
    unknowns: { unknown_id: initialEntity("unknown"), question: "", impact: "", blocking: false },
  };
  if (!templates[collection]) return;
  items.push(templates[collection]);
  preserveContextDraft(context, true);
  renderContext();
}

function removeContextItem(collection, idKey, id) {
  const context = activeDecision();
  if (!context || !Array.isArray(context[collection])) return;
  context[collection] = context[collection].filter((item) => item?.[idKey] !== id);
  preserveContextDraft(context, true);
  renderContext();
}

function cleanContext(context) {
  // Context objects returned by the server also carry identity, version and audit fields.
  // Only editable business fields are ever sent back to the context PATCH endpoint.
  const next = {};
  const editableFields = ["problem", "goals", "options", "constraints", "preferences", "unknowns", "facts", "participants", "metadata"];
  editableFields.forEach((field) => {
    if (Object.prototype.hasOwnProperty.call(context || {}, field)) next[field] = clone(context[field]);
  });
  next.goals = array(next.goals).map((goal) => {
    if (goal.priority === "" || goal.priority === null || goal.priority === undefined) delete goal.priority;
    return goal;
  });
  next.preferences = array(next.preferences).map((preference) => {
    if (preference.weight === "" || preference.weight === null || preference.weight === undefined) delete preference.weight;
    return preference;
  });
  next.constraints = array(next.constraints).map((constraint) => {
    if (constraint.check) {
      if (constraint.check.op === "=") constraint.check.op = "==";
      const raw = constraint.check.value;
      if (typeof raw === "string" && raw.trim() !== "" && Number.isFinite(Number(raw))) {
        constraint.check.value = Number(raw);
      }
    }
    if (constraint.check && (constraint.check.value === "" || constraint.check.value === null || constraint.check.value === undefined)) {
      const { value, ...withoutValue } = constraint.check;
      constraint.check = withoutValue.attribute ? withoutValue : undefined;
      if (!constraint.check) delete constraint.check;
    }
    return constraint;
  });
  return next;
}

function staleMessage(stale) {
  return localize("staleResult", { from: stale?.from ?? "?", to: stale?.to ?? "?" });
}

function invalidateDecisionResult(decisionId, from, to) {
  if (!decisionId) return;
  state.staleResults[decisionId] = { from, to };
  // Keep snapshots and old results. activeResult filters by their actual version.
}

async function saveContext({ quiet = false } = {}) {
  const context = activeDecision();
  if (!context?.decision_id) return null;
  if (!isContextDirty()) return activeServerDecision() || context;
  const previousVersion = activeServerDecision()?.version;
  const submitted = clone(context);
  try {
    const saved = await api.patch(`/v2/decisions/${encodeURIComponent(context.decision_id)}/context`, cleanContext(submitted));
    const draft = state.contextDrafts[context.decision_id];
    const editedWhileSaving = draft && JSON.stringify(draft.context) !== JSON.stringify(submitted);
    if (editedWhileSaving) preserveContextDraft({ ...draft.context, version: saved.version }, true);
    else if (draft) {
      state.contextDrafts[context.decision_id] = { ...draft, context: clone(saved), dirty: false };
      writeJson(STORAGE.contextDrafts, state.contextDrafts);
    }
    replaceWorkspaceDecision(saved);
    // 版本真的变了 → 旧结论立即失效；不只是"没刷新"。
    if (saved?.version !== undefined && String(saved.version) !== String(previousVersion)) {
      invalidateDecisionResult(saved.decision_id, previousVersion ?? "?", saved.version);
    }
    if (!quiet) toast(localize("backgroundSaved"), "success");
    renderContext();
    renderResult();
    return saved;
  } catch (error) {
    preserveContextDraft(state.contextDrafts[context.decision_id]?.context || context, true);
    toast(`${localize("backgroundSaveFailed")} ${formatError(error)}`, "error");
    renderContextToolbarOnly();
    throw error;
  }
}

function replaceWorkspaceDecision(context, result) {
  if (!state.workspace) return;
  const items = array(state.workspace.decisions);
  const index = items.findIndex((entry) => entry?.decision_id === context?.decision_id);
  const next = { ...context };
  const previous = items[index];
  if (previous && String(previous.version) !== String(context.version)) {
    state.workspace.versions ||= {};
    const versions = state.workspace.versions[context.decision_id] ||= [];
    const oldResult = array(state.workspace.results).find((entry) => resultDecisionId(entry) === context.decision_id && String(resultVersion(entry)) === String(previous.version));
    const snapshot = { version: previous.version, context: clone(previous), result: resultWithAnalysis(oldResult) || previous.result || null };
    const oldIndex = versions.findIndex((entry) => String(entry.version ?? entry.context?.version) === String(previous.version));
    if (oldIndex < 0) versions.push(snapshot);
    else versions[oldIndex] = { ...versions[oldIndex], ...snapshot };
    next.result = undefined;
  }
  if (result !== undefined) next.result = result;
  if (index >= 0) items[index] = { ...items[index], ...next };
  else items.push(next);
  state.workspace.decisions = items;
}

function decisionResultFromPayload(payload) {
  if (!payload) return null;
  if (payload.result && (payload.context || payload.result.score_rows || payload.result.model_analysis)) return payload.result;
  return payload;
}

function getOptionName(optionId, context = activeDecision()) {
  const option = array(context?.options).find((entry) => entry.option_id === optionId);
  return option?.name || optionId || localize("noRecommendation");
}

function renderResult() {
  removeChildren(elements.resultContent);
  const context = activeDecision();
  const result = activeResult();
  if (!context) {
    elements.resultContent.append(element("p", { className: "panel-empty", textContent: localize("noDecision") }));
    return;
  }
  if (!result) {
    const history = historicalResults();
    const stale = state.staleResults?.[state.decisionId] || (history.length ? { from: resultVersion(history[0]), to: context.version } : null);
    if (stale) {
      // 背景已保存成新版本：旧结论必须明确失效，不能继续冒充“当前建议”。
      const box = element("div", { className: "result-stale" });
      box.append(element("p", { className: "panel-empty", textContent: staleMessage(stale) }));
      box.append(button(localize("recompareNow"), "request-compare", { className: "primary-button" }));
      elements.resultContent.append(box);
    } else elements.resultContent.append(element("p", { className: "panel-empty", textContent: localize("noResult") }));
    history.forEach((entry) => elements.resultContent.append(renderHistoricalResult(entry)));
    elements.resultContent.append(renderVersions());
    foldResultSections();
    return;
  }

  const rows = array(result.score_rows);
  const recommended = result.recommended_option_id;
  const hasScorableResult = Boolean(recommended) && rows.some((row) => Number.isFinite(Number(row.total_score)));

  elements.resultContent.append(element("span", { className: "result-version", textContent: `${uiText("结果基于已保存背景", "Result based on saved background")} v${result.context_version ?? context.version ?? "—"}${isContextDirty() ? uiText(" · 本地草稿尚未比较", " · Local draft not compared") : ""}` }));
  appendDegradationNotice(elements.resultContent, result);
  const intro = element("section", { className: "result-intro" });
  intro.append(element("div", { className: "result-label", textContent: localize("recommendation") }));
  if (hasScorableResult) {
    intro.append(element("div", { className: "result-recommendation", textContent: getOptionName(recommended, context) }));
    const premise = array(result.pending_confirmations)[0] || array(result.unknown_ids).length ? localize("supportMeaning") : localize("supportMeaning");
    intro.append(element("p", { textContent: premise }));
  } else {
    intro.append(element("div", { className: "result-recommendation", textContent: localize("noRecommendation") }));
    intro.append(element("p", { textContent: localize("noRanking") }));
  }
  elements.resultContent.append(intro);

  if (hasScorableResult) elements.resultContent.append(renderScoreRows(rows));
  if (array(result.reasons).length) elements.resultContent.append(renderBulletSection(localize("reasons"), result.reasons));
  if (array(result.risks).length || array(result.pending_confirmations).length) elements.resultContent.append(renderBulletSection(localize("risks"), [...array(result.risks), ...array(result.pending_confirmations)], { risk: true }));
  if (array(result.evidence_refs).length) elements.resultContent.append(renderEvidenceRefs(result.evidence_refs));
  if (array(result.unknown_ids).length) elements.resultContent.append(renderUnknownRefs(result.unknown_ids, context));
  elements.resultContent.append(renderThirdOption(result, context));
  if (result.model_analysis || result.analysis_summary) elements.resultContent.append(renderModelAnalysis(result));
  if (result.deliberation || result.deliberation_summary) elements.resultContent.append(renderDeliberation(result.deliberation || result.deliberation_summary));
  elements.resultContent.append(renderVersions());
  elements.resultContent.append(renderResultActions());
  elements.resultContent.append(renderReview());
  historicalResults().forEach((entry) => elements.resultContent.append(renderHistoricalResult(entry)));
  foldResultSections();
}

function appendDegradationNotice(parent, result) {
  const degraded = result?.degraded;
  const switched = result?.model_switch;
  if (!degraded && !switched && !result?.model_error) return;
  const describe = (value) => {
    if (typeof value === "string") return value;
    if (!value || typeof value !== "object") return "";
    const from = value.from || value.from_model || value.requested_model;
    const to = value.to || value.to_model || value.actual_model;
    return [from || to ? `${text(from) || "—"} → ${text(to) || "—"}` : "", value.reason || value.message || value.detail || ""].filter(Boolean).join("；");
  };
  const detail = [describe(degraded), describe(switched), taskErrorMessage(result.model_error)].filter(Boolean).join("；");
  const notice = result.model_error
    ? uiText("本次 AI 分析不可用，已保留规则比较结果；这不表示 AI 已恢复。", "AI analysis was unavailable. The rule-based comparison is preserved; AI availability is not confirmed.")
    : uiText("服务端报告了模型降级或切换；请核对本次结果。", "The server reported a model fallback or switch; review this result.");
  parent.append(element("p", { className: "result-notice", textContent: `${notice}${detail ? `\n${detail}` : ""}` }));
}

function foldResultSections() {
  Array.from(elements.resultContent.children).forEach((section) => {
    if (!section.classList.contains("result-section") || section.classList.contains("result-actions") || section.querySelector("textarea")) return;
    const heading = section.querySelector(":scope > .result-section-heading");
    if (!heading) return;
    const fold = element("details", { className: `${section.className} result-fold`, attrs: { open: section.textContent.length < 900 || Boolean(section.querySelector(".version-row.selected")) } });
    const summary = element("summary", { className: "result-section-heading" });
    while (heading.firstChild) summary.append(heading.firstChild);
    heading.remove();
    fold.append(summary);
    while (section.firstChild) fold.append(section.firstChild);
    section.replaceWith(fold);
  });
}

function renderHistoricalResult(entry) {
  const result = resultWithAnalysis(entry);
  const historical = entry.context || array(state.workspace?.versions?.[state.decisionId]).find((version) => String(version.version ?? version.context?.version) === String(resultVersion(entry)))?.context;
  const fold = element("details", { className: "result-section historical-result" });
  fold.append(element("summary", { textContent: `${uiText("旧版本结果", "Previous result")} v${resultVersion(entry)} · ${uiText("已过期，仅供回看", "Outdated, for reference only")}` }));
  fold.append(element("p", { className: "analysis-summary", textContent: `${localize("versionRecommendation")}：${getOptionName(result.recommended_option_id, historical)}` }));
  appendDegradationNotice(fold, result);
  if (array(result.reasons).length) fold.append(renderBulletSection(localize("reasons"), result.reasons));
  if (array(result.risks).length) fold.append(renderBulletSection(localize("risks"), result.risks, { risk: true }));
  if (array(result.score_rows).length) fold.append(renderScoreRows(result.score_rows, historical));
  if (result.analysis_summary || result.model_analysis) fold.append(renderModelAnalysis(result));
  if (result.deliberation || result.deliberation_summary) fold.append(renderDeliberation(result.deliberation || result.deliberation_summary));
  return fold;
}

function renderScoreRows(rows, context = activeDecision()) {
  const section = element("section", { className: "result-section" });
  const heading = element("div", { className: "result-section-heading" });
  heading.append(element("h3", { textContent: localize("relativeSupport") }));
  heading.append(element("span", { textContent: localize("supportMeaning") }));
  section.append(heading, element("p", { className: "support-note", textContent: localize("supportMeaning") }));
  const valid = rows.filter((row) => !row.eliminated && Number.isFinite(Number(row.total_score)));
  const max = Math.max(...valid.map((row) => Number(row.total_score)), 0);
  const list = element("div", { className: "score-list" });
  rows.forEach((row) => {
    const item = element("div", { className: `score-row${row.eliminated ? " eliminated" : ""}` });
    const head = element("div", { className: "score-row-head" });
    head.append(element("strong", { textContent: text(row.option_name) || getOptionName(row.option_id, context) }));
    // Scores are rendered only as server-returned score units. No score is formatted as a probability.
    head.append(element("span", { textContent: Number.isFinite(Number(row.total_score)) ? text(row.total_score) : "—" }));
    item.append(head);
    if (!row.eliminated && max > 0 && Number.isFinite(Number(row.total_score))) {
      const track = element("div", { className: "support-track" });
      const fill = element("div", { className: "support-fill" });
      fill.style.width = `${Math.max(0, Math.min(100, (Number(row.total_score) / max) * 100))}%`;
      track.append(fill);
      item.append(track);
    }
    if (row.eliminated) item.append(element("p", { className: "elimination-note", textContent: `${localize("eliminated")}：${text(row.elimination_reason)}` }));
    list.append(item);
  });
  section.append(list);
  return section;
}

function renderBulletSection(title, items, { risk = false } = {}) {
  const section = element("section", { className: "result-section" });
  const heading = element("div", { className: "result-section-heading" });
  heading.append(element("h3", { textContent: title }));
  section.append(heading);
  const list = element("ul", { className: `bullet-list${risk ? " risk-list" : ""}` });
  array(items).forEach((item) => list.append(element("li", { textContent: text(item) })));
  section.append(list);
  return section;
}

function renderEvidenceRefs(references) {
  const section = element("section", { className: "result-section" });
  const heading = element("div", { className: "result-section-heading" });
  heading.append(element("h3", { textContent: localize("evidence") }));
  section.append(heading);
  const list = element("div", { className: "evidence-list" });
  array(references).forEach((reference) => {
    const entry = getEvidence().find((evidence) => evidenceId(evidence) === reference || evidence.internal_id === reference);
    list.append(element("span", { className: "evidence-chip", textContent: entry?.title || text(reference) }));
  });
  section.append(list);
  return section;
}

function renderUnknownRefs(unknownIds, context) {
  const mapped = unknownIds.map((id) => array(context?.unknowns).find((item) => item.unknown_id === id)?.question || id);
  return renderBulletSection(localize("unknownsAffecting"), mapped, { risk: true });
}

function renderThirdOption(result, context) {
  const section = element("section", { className: "result-section" });
  const heading = element("div", { className: "result-section-heading" });
  heading.append(element("h3", { textContent: localize("thirdOption") }));
  section.append(heading);
  const third = result.third_option;
  if (!third) {
    section.append(element("p", { className: "analysis-summary", textContent: localize("noThirdOption") }));
    return section;
  }
  const body = element("div", { className: "third-option" });
  body.append(element("h4", { textContent: text(third.name) }));
  body.append(element("p", { textContent: text(third.description) }));
  const details = element("div", { className: "third-option-grid" });
  [["cost", localize("cost")], ["applicable_when", "适用条件"], ["fails_when", "失效条件"], ["resolves_conflict", "处理的冲突"]].forEach(([key, label]) => {
    if (!third[key]) return;
    const cell = element("div");
    cell.append(element("strong", { textContent: label }), document.createTextNode(text(third[key])));
    details.append(cell);
  });
  body.append(details);
  const exists = array(context.options).some((option) => option.name === third.name || option.option_id === third.option_id);
  if (!exists) body.append(button(localize("addThirdOption"), "add-third-option", { className: "subtle-button" }));
  section.append(body);
  return section;
}

function renderModelAnalysis(result) {
  const section = element("section", { className: "result-section" });
  const heading = element("div", { className: "result-section-heading" });
  heading.append(element("h3", { textContent: localize("modelAnalysis") }));
  heading.append(element("span", { textContent: localize("modelAnalysisNote") }));
  section.append(heading);
  const model = result.model_analysis || {};
  const parts = [];
  if (result.analysis_summary) parts.push(text(result.analysis_summary));
  if (model.recommendation) parts.push(`建议：${text(model.recommendation)}`);
  if (array(model.assumptions).length) parts.push(`假设：${array(model.assumptions).join("；")}`);
  if (array(model.questions).length) parts.push(`待补问题：${array(model.questions).join("；")}`);
  if (model.option_analysis && typeof model.option_analysis === "object") {
    Object.entries(model.option_analysis).forEach(([name, summary]) => parts.push(`${name}：${typeof summary === "string" ? summary : JSON.stringify(summary)}`));
  }
  section.append(element("p", { className: "analysis-summary", textContent: parts.join("\n") || localize("noAnalysis") }));
  if (array(model.evidence_refs).length) section.append(renderEvidenceRefs(model.evidence_refs));
  return section;
}

function renderDeliberation(raw) {
  const deliberation = raw && typeof raw === "object" ? raw : {};
  const section = element("section", { className: "result-section" });
  const heading = element("div", { className: "result-section-heading" });
  heading.append(element("h3", { textContent: localize("deepReviewSummary") }));
  heading.append(element("span", { textContent: localize("notChainOfThought") }));
  section.append(heading);
  const details = element("details");
  details.append(element("summary", { className: "details-summary", textContent: localize("viewConsensus") }));
  const body = element("div", { className: "analysis-summary" });
  const minorityLines = (list) => array(list).map((item) => {
    if (typeof item === "string") return item;
    const reasoning = array(item?.reasoning).map((x) => String(x)).join("；");
    return [item?.option_id, reasoning || item?.reason].filter(Boolean).join("：");
  }).filter(Boolean);
  if (deliberation.consensus) {
    const consensus = deliberation.consensus;
    if (consensus && typeof consensus === "object") {
      const lines = [];
      if (consensus.recommended_option_id) lines.push(`${localize("recommendation")}：${getOptionName(consensus.recommended_option_id)}`);
      if (Number.isFinite(Number(consensus.consensus_level))) lines.push(`${localize("consensus")}：${Math.round(Number(consensus.consensus_level) * 100)}%`);
      array(consensus.agreements).forEach((item) => lines.push(`${localize("consensus")}：${text(item)}`));
      array(consensus.disagreements).forEach((item) => lines.push(`${localize("dissent")}：${text(item)}`));
      minorityLines(consensus.minority_opinions).forEach((item) => lines.push(`${localize("dissent")}：${item}`));
      body.append(element("p", { textContent: lines.join("\n") || localize("noAnalysis") }));
    } else {
      body.append(element("p", { textContent: `${localize("consensus")}：${text(consensus)}` }));
    }
  }
  if (deliberation.dissent) {
    const dissent = deliberation.dissent;
    if (dissent && typeof dissent === "object" && !Array.isArray(dissent)) {
      const lines = minorityLines(dissent.minority_opinions);
      body.append(element("p", { textContent: `${localize("dissent")}：${lines.join("；") || (dissent.preserved ? localize("noAnalysis") : "")}` }));
    } else {
      body.append(element("p", { textContent: `${localize("dissent")}：${Array.isArray(dissent) ? dissent.join("；") : text(dissent)}` }));
    }
  }
  const responses = array(deliberation.responses);
  responses.forEach((response, index) => {
    const responseSummary = typeof response === "string" ? response : response?.summary || response?.review || response?.content || JSON.stringify(response);
    body.append(element("p", { textContent: `${localize("reviewer")} ${index + 1}：${text(responseSummary)}` }));
  });
  if (!body.childNodes.length) body.append(document.createTextNode(localize("noAnalysis")));
  details.append(body);
  section.append(details);
  return section;
}

function renderVersions() {
  const context = activeServerDecision() || activeDecision();
  const versions = array(state.workspace?.versions?.[state.decisionId]);
  const section = element("section", { className: "result-section" });
  const heading = element("div", { className: "result-section-heading" });
  heading.append(element("h3", { textContent: localize("versions") }));
  section.append(heading);
  if (!versions.length) {
    section.append(element("p", { className: "analysis-summary", textContent: localize("noVersions") }));
    return section;
  }
  const list = element("div", { className: "version-list" });
  versions.slice().reverse().forEach((version, index) => {
    const versionNumber = version.version ?? version.context?.version ?? "—";
    const selected = String(state.versionPreviews[state.decisionId]) === String(versionNumber);
    const row = button("", "preview-version", { className: `version-row${selected ? " selected" : ""}`, dataset: { version: versionNumber } });
    removeChildren(row);
    row.append(element("strong", { textContent: `${uiText("背景版本", "Background version")} v${versionNumber}${String(versionNumber) === String(context?.version) ? uiText(" · 当前背景", " · Current background") : uiText(" · 旧版本", " · Previous version")}` }));
    const before = versions[versions.length - index - 2];
    const change = versionDifference(version, before);
    row.append(element("p", { textContent: change || localize("noVersionChange") }));
    if (version.created_at) row.append(element("small", { textContent: `${localize("versionCreatedAt")}：${text(version.created_at).slice(0, 19).replace("T", " ")}` }));
    list.append(row);
  });
  section.append(list);
  const selectedVersion = versions.find((version) => String(version.version ?? version.context?.version) === String(state.versionPreviews[state.decisionId]));
  if (selectedVersion) section.append(renderVersionPreview(selectedVersion, context));
  return section;
}

function versionDifference(version, before) {
  const diff = version?.diff ?? version?.delta_explanation ?? version?.change_summary;
  if (typeof diff === "string" && diff.trim()) return diff;
  if (diff && typeof diff === "object") {
    const summary = text(diff.summary || diff.description || diff.message || "");
    if (summary) return summary;
    const changed = array(diff.changed_fields || diff.changed || diff.fields);
    if (changed.length) return `${localize("versionChange")}：${changed.map(text).join("、")}`;
  }
  return before ? summarizeDifference(before.context || before, version.context || version) : "";
}

function renderVersionPreview(version, currentContext) {
  const preview = element("div", { className: "version-preview" });
  const historical = version.context && typeof version.context === "object" ? version.context : null;
  const result = resultWithAnalysis(version.result);
  preview.append(element("strong", { textContent: localize("versionPreview") }));
  preview.append(element("p", { textContent: localize("versionPreviewOnly") }));
  const difference = versionDifference(version, null) || summarizeDifference(currentContext, historical);
  if (difference) preview.append(element("p", { textContent: `${localize("versionChange")}：${difference}` }));
  if (historical) {
    if (historical.problem) preview.append(element("p", { textContent: `${localize("problem")}：${text(historical.problem)}` }));
    const options = array(historical.options).map((option) => text(option.name)).filter(Boolean);
    if (options.length) preview.append(element("p", { textContent: `${localize("options")}：${options.join("、")}` }));
  } else {
    preview.append(element("p", { textContent: localize("versionNoContext") }));
  }
  if (result?.recommended_option_id) {
    const option = array(historical?.options).find((entry) => entry.option_id === result.recommended_option_id);
    preview.append(element("p", { textContent: `${localize("versionRecommendation")}：${text(option?.name || result.recommended_option_id)}` }));
  }
  if (result) {
    appendDegradationNotice(preview, result);
    if (array(result.reasons).length) preview.append(renderBulletSection(localize("reasons"), result.reasons));
    if (array(result.risks).length) preview.append(renderBulletSection(localize("risks"), result.risks, { risk: true }));
    if (result.analysis_summary || result.model_analysis) preview.append(renderModelAnalysis(result));
  }
  return preview;
}

function summarizeDifference(before, after) {
  if (!before || !after || typeof before !== "object" || typeof after !== "object") return "";
  const watched = ["problem", "goals", "options", "constraints", "preferences", "facts", "unknowns"];
  const changed = watched.filter((key) => JSON.stringify(before[key] || []) !== JSON.stringify(after[key] || []));
  return changed.length ? `${localize("versionChange")}：${changed.join("、")}` : "";
}

function renderResultActions() {
  const wrap = element("section", { className: "result-section result-actions" });
  wrap.append(
    button(localize("exportJson"), "export-json", { className: "subtle-button" }),
    button(localize("exportMarkdown"), "export-markdown", { className: "subtle-button" }),
    button(localize("createPlan"), "request-create-plan", { className: "primary-button full" }),
  );
  const savedDecision = getDecisions().find((entry) => entry.decision_id === state.decisionId);
  if (savedDecision?.decision_id) {
    const steLink = element("a", { className: "subtle-button full", textContent: uiText("交给STE准备", "Prepare with STE") });
    steLink.href = `/ste/?decision=${encodeURIComponent(savedDecision.decision_id)}&origin=main`;
    steLink.target = "_blank";
    steLink.rel = "noopener noreferrer";
    steLink.title = uiText("仅分享已保存的当前决策编号；在共享页核对背景并手动填写工具参数，不会自动执行。", "Share only the saved current decision ID; verify context and enter tool arguments manually. Nothing executes automatically.");
    wrap.append(steLink);
  }
  const plan = state.plans[state.decisionId];
  if (plan) wrap.append(button(localize("copyPlan"), "copy-plan", { className: "subtle-button full" }));
  return wrap;
}

function renderReview() {
  const section = element("section", { className: "result-section" });
  const heading = element("div", { className: "result-section-heading" });
  heading.append(element("h3", { textContent: localize("review") }));
  section.append(heading);
  const box = element("div", { className: "review-box" });
  const content = textarea("", { placeholder: localize("reviewPlaceholder"), rows: 3 });
  content.id = "reviewInput";
  box.append(content, button(localize("saveReview"), "save-review", { className: "subtle-button" }));
  section.append(box);
  return section;
}

function updateControlState() {
  const hasProject = Boolean(state.projectId);
  // A first message creates the smallest possible project and conversation on demand.
  elements.chatInput.disabled = false;
  elements.sendButton.disabled = chatSubmitting || hasPendingTask("chat", state.conversationId);
  elements.newConversationButton.disabled = !hasProject;
  elements.uploadButton.disabled = !hasProject;
  elements.createDecisionButton.disabled = !hasProject;
  elements.chatInput.placeholder = localize("composerPlaceholder");
  const savedDraft = loadMessageDraft();
  if (document.activeElement !== elements.chatInput && elements.chatInput.value !== savedDraft) elements.chatInput.value = savedDraft;
}

function applyMobilePane() {
  document.querySelectorAll("[data-pane-section]").forEach((node) => node.classList.toggle("pane-active", node.dataset.paneSection === state.activePane));
  document.querySelectorAll(".mobile-tab").forEach((node) => node.classList.toggle("active", node.dataset.pane === state.activePane));
}

async function loadProjects({ openFirst = true } = {}) {
  state.projects = array(await api.get("/v2/projects"));
  if (openFirst && state.projects.length && !state.projectId) await selectProject(state.projects[0].project_id);
  renderProjects();
}

async function selectProject(projectId) {
  state.projectId = projectId;
  state.workspace = null;
  state.conversationId = null;
  state.decisionId = null;
  state.automations = [];
  await loadWorkspace();
  renderAll();
}

async function selectConversation(conversationId) {
  if (!conversationId || conversationId === state.conversationId) return;
  state.conversationId = conversationId;
  state.decisionId = null;
  await loadWorkspace();
  renderAll();
}

async function loadWorkspace() {
  if (!state.projectId) return;
  const projectId = state.projectId;
  const requestedConversationId = state.conversationId;
  const sequence = ++workspaceLoadSequence;
  const conversationParam = requestedConversationId ? `?conversation_id=${encodeURIComponent(requestedConversationId)}` : "";
  const workspace = await api.get(`/api/client/workspace/${encodeURIComponent(projectId)}${conversationParam}`);
  if (sequence !== workspaceLoadSequence || state.projectId !== projectId) return;
  const previous = state.workspace;
  state.workspace = workspace || {};
  if (previous) {
    state.workspace.versions = { ...previous.versions, ...state.workspace.versions };
    const historical = array(previous.results).filter((entry) => {
      const decision = array(state.workspace.decisions).find((item) => item.decision_id === resultDecisionId(entry));
      return decision && resultVersion(entry) !== undefined && String(resultVersion(entry)) !== String(decision.version);
    });
    state.workspace.results = [...array(state.workspace.results), ...historical];
  }
  const conversations = getConversations();
  const serverConversationId = workspace?.conversation_id;
  if (serverConversationId && conversations.some((conversation) => conversation.conversation_id === serverConversationId)) {
    state.conversationId = serverConversationId;
  } else if (!state.conversationId || !conversations.some((conversation) => conversation.conversation_id === state.conversationId)) {
    state.conversationId = conversations[0]?.conversation_id || null;
  }
  const decisions = getDecisions();
  if (!state.decisionId || !decisions.some((decision) => decision.decision_id === state.decisionId)) state.decisionId = decisions[0]?.decision_id || null;
  await loadVersions().catch(() => {});
}

async function loadVersions() {
  if (!state.decisionId) return;
  const decisionId = state.decisionId;
  const response = await api.get(`/api/client/decisions/${encodeURIComponent(decisionId)}/versions`);
  if (decisionId !== state.decisionId) return;
  state.workspace ||= {};
  state.workspace.versions ||= {};
  const previous = array(state.workspace.versions[decisionId]);
  const received = array(response?.items || response?.versions || response);
  state.workspace.versions[decisionId] = received.map((version) => {
    const number = version.version ?? version.context?.version;
    const old = previous.find((entry) => String(entry.version ?? entry.context?.version) === String(number));
    return { ...old, ...version, result: version.result || version.currentDecisionResult || old?.result || null };
  });
  previous.forEach((version) => {
    if (!received.some((entry) => String(entry.version ?? entry.context?.version) === String(version.version ?? version.context?.version))) state.workspace.versions[decisionId].push(version);
  });
  state.workspace.versions[decisionId].sort((a, b) => Number(a.version ?? a.context?.version) - Number(b.version ?? b.context?.version));
}

async function loadDecision(decisionId = state.decisionId) {
  if (!decisionId) return;
  const projectId = state.projectId;
  const response = await api.get(`/v2/decisions/${encodeURIComponent(decisionId)}`);
  if (state.projectId !== projectId || response?.context?.project_id !== projectId) return;
  state.decisionId = decisionId;
  if (response?.context) replaceWorkspaceDecision(response.context, response.result);
  await loadVersions().catch(() => {});
}

async function selectDecision(decisionId) {
  if (!decisionId) return;
  closeMobileNav();
  const projectId = state.projectId;
  if (decisionId !== state.decisionId) {
    try {
      await loadDecision(decisionId);
    } catch (error) {
      toast(`${localize("actionFailed", { message: formatError(error) })}`, "error");
      return;
    }
  }
  if (state.projectId !== projectId) return;
  // 切换后必须整体重画：问题、背景、结果、导出动作都要跟着新选中的决策走。
  renderProjects();
  renderContext();
  renderResult();
  updateControlState();
}

async function createProject(name, description) {
  const project = await api.post("/v2/projects", { name, description });
  state.projects.unshift(project);
  state.projectId = project.project_id;
  const conversation = await api.post(`/v2/projects/${encodeURIComponent(project.project_id)}/conversations`, { title: "" });
  state.conversationId = conversation.conversation_id;
  await loadWorkspace();
  toast(localize("projectCreated"), "success");
  renderAll();
}

async function createConversation() {
  if (!state.projectId) return;
  const conversation = await api.post(`/v2/projects/${encodeURIComponent(state.projectId)}/conversations`, { title: "" });
  state.conversationId = conversation.conversation_id;
  await loadWorkspace();
  elements.chatInput.value = loadMessageDraft();
  toast(localize("conversationCreated"), "success");
  renderAll();
}

function lightweightProjectName(content) {
  return text(content).trim().replace(/\s+/g, " ").slice(0, 20) || localize("untitledWorkspace");
}

async function ensureChatTarget(content) {
  if (state.projectId && state.conversationId) return { projectId: state.projectId, conversationId: state.conversationId };
  if (autoWorkspacePromise) return autoWorkspacePromise;
  autoWorkspacePromise = (async () => {
    if (!state.projectId) {
      const project = await api.post("/v2/projects", { name: lightweightProjectName(content), description: "" });
      state.projects.unshift(project);
      state.projectId = project.project_id;
      state.workspace = null;
      state.decisionId = null;
    }
    if (!state.conversationId) {
      const conversation = await api.post(`/v2/projects/${encodeURIComponent(state.projectId)}/conversations`, { title: "" });
      state.conversationId = conversation.conversation_id;
    }
    await loadWorkspace();
    renderAll();
    return { projectId: state.projectId, conversationId: state.conversationId };
  })();
  try {
    return await autoWorkspacePromise;
  } finally {
    autoWorkspacePromise = null;
  }
}

async function createDecision(problem) {
  if (!state.projectId) return;
  const decision = await api.post(`/v2/projects/${encodeURIComponent(state.projectId)}/decisions`, {
    problem,
    conversation_id: state.conversationId || undefined,
  });
  state.decisionId = decision.decision_id;
  state.workspace ||= {};
  state.workspace.decisions = [...getDecisions(), decision];
  preserveContextDraft(decision, false);
  toast(localize("decisionCreated"), "success");
  renderContext();
  renderResult();
}

// Optional local run state belongs to each task, never to a global "current run".
async function steRunRequest(path, body) {
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 6000);
  try {
    const headers = { "Content-Type": "application/json", Accept: "application/json" };
    if (api.credentials?.access_token) headers.Authorization = `Bearer ${api.credentials.access_token}`;
    const response = await fetch(path, { method: "POST", headers, body: JSON.stringify(body), signal: controller.signal });
    const payload = await response.json();
    if (!response.ok || payload?.ok === false) throw new Error("Local STE run was not confirmed.");
    return payload?.ok === true && payload.data ? payload.data : payload;
  }
  finally { window.clearTimeout(timeout); }
}
async function steRunStart() {
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 6000);
  try {
    const response = await fetch("/api/ste/status", { signal: controller.signal });
    const payload = await response.json();
    const status = payload?.ok === true ? payload.data : payload;
    if (!response.ok || !status?.local_run_configured) return null;
    const run = await steRunRequest("/api/ste/runs/start", { camera_url: "http://127.0.0.1:8790", preflight: true });
    return typeof run?.run_id === "string" && /^[A-Za-z0-9_-]{1,150}$/.test(run.run_id) ? run.run_id : null;
  } catch { return null; } // No local bridge is normal for the cloud deployment.
  finally { window.clearTimeout(timeout); }
}
async function steRunState(task, response) {
  if (!task.steRunId) return;
  const stage = String(response.stage || response.status || "running");
  const nextState = response.status === "queued" ? "queued"
    : /wait.*user|need.*input|confirm/i.test(stage) ? "waiting_user"
    : /model|llm|provider/i.test(stage) ? "model_call" : "running";
  const numericProgress = Number(response.progress);
  const progress = Number.isFinite(numericProgress) ? Math.max(0, Math.min(100, numericProgress)) : 0;
  const marker = `${nextState}:${stage}`;
  if (task.steLastState === marker) return;
  task.steLastState = marker; // Report stage transitions, not every poll; do not retry automatically.
  try { await steRunRequest(`/api/ste/runs/${encodeURIComponent(task.steRunId)}/state`, { state: nextState, stage: stage.slice(0, 200), progress }); }
  catch { /* The Senta task is authoritative and is never resubmitted. */ }
}
async function steRunFinish(task, status, result) {
  if (!task.steRunId) return;
  const runId = task.steRunId;
  task.steRunId = null;
  const payload = { status, result: result && typeof result === "object" && !Array.isArray(result) ? result : { message: String(result || status) } };
  // Do not send a hard-coded board_device_id: normal chat must not imply GPIO authorization.
  try { await steRunRequest(`/api/ste/runs/${encodeURIComponent(runId)}/finish`, payload); }
  catch { /* Never replace the real Senta result with an assumed hardware result. */ }
}

function hasPendingTask(kind, targetId) {
  return Object.values(state.tasks).some((task) => task.kind === kind && task.projectId === state.projectId && (kind === "chat" ? task.conversationId === targetId : task.decisionId === targetId));
}

async function submitChat() {
  const content = elements.chatInput.value.trim();
  if (!content || chatSubmitting) return;
  if (hasPendingTask("chat", state.conversationId)) {
    toast(uiText("已有对话任务，先查询其状态；草稿已保留。", "A chat task already exists. Check its status; your draft is preserved."));
    return;
  }
  chatSubmitting = true;
  updateControlState();
  try { await submitChatContent(content); }
  finally { chatSubmitting = false; updateControlState(); }
}

async function submitChatContent(content) {
  const originalTarget = { projectId: state.projectId, conversationId: state.conversationId };
  let target;
  try {
    target = await ensureChatTarget(content);
  } catch (error) {
    saveMessageDraft(elements.chatInput.value || loadMessageDraft(originalTarget) || content, originalTarget);
    showActionError(error);
    return;
  }
  const pendingId = `pending_${makeIdempotencyKey()}`;
  state.pendingMessages[pendingId] = { messageId: pendingId, content, role: "user", channel: state.channel, pending: true, projectId: target.projectId, conversationId: target.conversationId };
  renderConversation();
  try {
    const queued = await api.post(`/api/client/chat/${encodeURIComponent(target.conversationId)}`, {
      content,
      locale: state.locale,
      channel: state.channel,
      idempotency_key: makeIdempotencyKey(),
    });
    if (state.tasks[queued.task_id]) {
      delete state.pendingMessages[pendingId];
      renderConversation();
      return; // Existing accepted task remains authoritative; don't replace its draft.
    }
    const sameTarget = state.projectId === target.projectId && state.conversationId === target.conversationId;
    const stillSubmittedText = sameTarget && elements.chatInput.value.trim() === content;
    if (stillSubmittedText) {
      elements.chatInput.value = "";
      saveMessageDraft("", target);
    } else if (sameTarget) {
      saveMessageDraft(elements.chatInput.value, target);
    } else if (loadMessageDraft(target).trim() === content) {
      saveMessageDraft("", target);
    }
    if (draftKey(originalTarget) !== draftKey(target) && loadMessageDraft(originalTarget).trim() === content) saveMessageDraft("", originalTarget);
    state.tasks[queued.task_id] = { taskId: queued.task_id, kind: "chat", status: queued.status || "queued", projectId: target.projectId, conversationId: target.conversationId, pendingId, content, steRunId: null, createdAt: Date.now() };
    // Never await hardware/preflight before submitting or polling normal chat.
    void steRunStart().then((runId) => {
      const task = state.tasks[queued.task_id];
      if (!runId) return;
      if (!task) { void steRunFinish({ steRunId: runId }, "failed", { message: "Senta task finished before local run binding." }); return; }
      task.steRunId = runId;
      persistTasks();
      void steRunState(task, { status: task.status, stage: task.stage || "task_queued", progress: 15 });
    });
    persistTasks();
    startPolling();
    renderTasks();
  } catch (error) {
    state.pendingMessages[pendingId].pending = false;
    state.pendingMessages[pendingId].failed = true;
    const sameTarget = state.projectId === target.projectId && state.conversationId === target.conversationId;
    saveMessageDraft((sameTarget ? elements.chatInput.value : loadMessageDraft(target)) || content, target);
    renderConversation();
    showActionError(error);
  }
}

async function requestCompare() {
  const context = activeDecision();
  if (!context?.decision_id) return;
  const decisionId = context.decision_id;
  const projectId = state.projectId;
  if (compareSubmissions.has(decisionId) || hasPendingTask("compare", decisionId)) {
    toast(uiText("已有比较任务；请查询或停止等待，不会重复提交。", "A comparison task already exists. Check it or stop waiting; it will not be resubmitted."));
    return;
  }
  const entry = state.contextDrafts[context.decision_id];
  if (!entry?.approved) {
    toast(localize("confirmUnderstanding"), "error");
    return;
  }
  compareSubmissions.add(decisionId);
  try {
    await saveContext({ quiet: true });
    if (state.projectId !== projectId || state.decisionId !== decisionId || isContextDirty()) {
      toast(uiText("背景或所选决策已变化，草稿保留；请核对后再比较。", "The background or selected decision changed. Draft preserved; review it before comparing."));
      return;
    }
    await api.post(`/v2/decisions/${encodeURIComponent(decisionId)}/understand`, { approved: true });
    if (state.projectId !== projectId || state.decisionId !== decisionId || isContextDirty()) return;
    const contextVersion = activeServerDecision()?.version;
    const queued = await api.post(`/api/client/compare/${encodeURIComponent(decisionId)}`, {
      mode: state.compareMode,
      locale: state.locale,
      idempotency_key: makeIdempotencyKey(),
    });
    if (!state.tasks[queued.task_id]) state.tasks[queued.task_id] = { taskId: queued.task_id, kind: "compare", status: queued.status || "queued", projectId, decisionId, contextVersion, createdAt: Date.now() };
    persistTasks();
    if (state.projectId === projectId && state.decisionId === decisionId) {
      state.activePane = "result";
      openResult();
    }
    startPolling();
    renderTasks();
    renderContext();
  } catch (error) {
    showActionError(error);
  } finally {
    compareSubmissions.delete(decisionId);
  }
}

function startPolling() {
  if (pollTimer || !Object.values(state.tasks).some((task) => !task.waitingStopped)) return;
  void pollTasks();
  pollTimer = window.setInterval(() => { void pollTasks(); }, 2000);
}

function stopPollingIfIdle() {
  if (Object.values(state.tasks).some((task) => !task.waitingStopped) || !pollTimer) return;
  window.clearInterval(pollTimer);
  pollTimer = null;
}

async function pollTasks() {
  if (pollInFlight) return pollInFlight;
  pollInFlight = pollTasksOnce().finally(() => { pollInFlight = null; });
  return pollInFlight;
}

async function pollTasksOnce() {
  const entries = Object.values(state.tasks).filter((task) => !task.waitingStopped);
  if (!entries.length) { stopPollingIfIdle(); return; }
  await Promise.all(entries.map(async (task) => {
    if (!state.tasks[task.taskId] || task.waitingStopped) return;
    const controller = new AbortController();
    taskPollControllers.set(task.taskId, controller);
    const timeout = window.setTimeout(() => controller.abort(), 15000);
    try {
      const response = await api.get(`/api/client/tasks/${encodeURIComponent(task.taskId)}`, { signal: controller.signal });
      if (!state.tasks[task.taskId] || task.waitingStopped) return;
      task.status = response.status || task.status;
      task.stage = response.stage || "";
      task.error = taskErrorMessage(response.error);
      task.cancel_requested = Boolean(response.cancel_requested);
      if (task.cancel_requested && !["completed", "failed", "cancelled"].includes(task.status)) task.status = "cancel_requested";
      if (!["completed", "failed", "cancelled"].includes(response.status) && task.kind === "chat") void steRunState(task, response);
      if (["completed", "failed", "cancelled"].includes(response.status)) await resolveTask(task, response);
    } catch (error) {
      if (task.waitingStopped || !state.tasks[task.taskId]) return;
      task.error = error.name === "AbortError" ? uiText("状态查询超时；不会重新提交任务，可停止等待后稍后继续查询。", "Status query timed out. The task will not be resubmitted; stop waiting and resume checks later.") : formatError(error);
      if (error.status === 401) task.waitingStopped = true;
      if (error.status === 404 || error.status === 403) {
        task.status = "failed";
        await resolveTask(task, { status: "failed", error });
      }
    } finally {
      window.clearTimeout(timeout);
      taskPollControllers.delete(task.taskId);
    }
  }));
  persistTasks();
  renderTasks();
  stopPollingIfIdle();
}

async function resolveTask(task, response) {
  if (!task?.taskId || resolvingTaskIds.has(task.taskId) || !state.tasks[task.taskId]) return;
  resolvingTaskIds.add(task.taskId);
  delete state.tasks[task.taskId];
  try {
    if (task.kind === "chat") {
      void steRunFinish(task, response.status === "completed" ? "completed" : "failed", response.status === "completed" ? resultWithAnalysis(response.result) : response.error);
      delete state.pendingMessages[task.pendingId];
      if (response.status === "failed" || response.status === "cancelled") {
        const target = { projectId: task.projectId, conversationId: task.conversationId };
        const draft = loadMessageDraft(target) || task.content;
        saveMessageDraft(draft, target);
        if (state.projectId === target.projectId && state.conversationId === target.conversationId && !elements.chatInput.value.trim()) {
          elements.chatInput.value = loadMessageDraft(target);
          elements.chatInput.style.height = "auto";
          elements.chatInput.style.height = `${Math.min(elements.chatInput.scrollHeight, 150)}px`;
        }
        const status = response.status === "cancelled" ? localize("taskCancelled") : localize("taskFailed");
        toast(`${status}${taskErrorMessage(response.error) ? ` ${taskErrorMessage(response.error)}` : ""} ${localize("retryBySending")}`, response.status === "cancelled" ? "info" : "error");
      }
      if (task.projectId === state.projectId) await loadWorkspace().catch((error) => showActionError(error));
      const completedResult = resultWithAnalysis(response.result);
      if (response.status === "completed" && (completedResult?.degraded || completedResult?.model_switch)) {
        const notice = element("div");
        appendDegradationNotice(notice, completedResult);
        if (notice.textContent) toast(notice.textContent, "info");
      }
      renderAll();
      return;
    }
    if (task.kind === "compare") {
      if (response.status === "completed") {
        // Completion can arrive after switching projects or editing the background.
        // Read current server snapshots; never overwrite them with an older task payload.
        if (task.projectId === state.projectId) {
          await loadWorkspace().catch((error) => showActionError(error));
          mergeTaskResultMetadata(task, response.result);
          if (task.projectId === state.projectId && task.decisionId === state.decisionId) {
            await loadVersions().catch(() => {});
          }
        }
        toast(localize("taskCompleted"), "success");
      } else {
        toast(`${response.status === "cancelled" ? localize("taskCancelled") : localize("taskFailed")} ${taskErrorMessage(response.error)}`, "error");
      }
      renderAll();
    }
  } finally {
    resolvingTaskIds.delete(task.taskId);
  }
}

function mergeTaskResultMetadata(task, payload) {
  if (!payload || task.projectId !== state.projectId) return;
  const result = resultWithAnalysis(payload);
  if (!result) return;
  const version = resultVersion(payload) ?? task.contextVersion;
  const decision = getDecisions().find((entry) => entry.decision_id === task.decisionId);
  if (version === undefined || String(version) !== String(decision?.version)) return;
  const entry = array(state.workspace?.results).find((entry) => resultDecisionId(entry) === task.decisionId && String(resultVersion(entry)) === String(version));
  if (!entry || entry.result_stale) return;
  // Never replace context, scores or recommendation using a late task response.
  ["degraded", "model_switch", "model_error"].forEach((key) => {
    if (result[key] !== undefined) {
      entry[key] = result[key];
      if (entry.currentDecisionResult) entry.currentDecisionResult[key] = result[key];
    }
  });
}

async function cancelTask(taskId) {
  const task = state.tasks[taskId];
  if (!task) return;
  try {
    const response = await api.post(`/api/client/tasks/${encodeURIComponent(taskId)}/cancel`, {});
    task.cancel_requested = Boolean(response.cancel_requested);
    task.status = "cancel_requested";
    persistTasks();
    renderTasks();
  } catch (error) {
    showActionError(error);
  }
}

function stopWaiting(taskId) {
  const task = state.tasks[taskId];
  if (!task) return;
  task.waitingStopped = true;
  taskPollControllers.get(taskId)?.abort();
  persistTasks();
  stopPollingIfIdle();
  renderTasks();
}

function resumeWaiting(taskId) {
  const task = state.tasks[taskId];
  if (!task) return;
  task.waitingStopped = false;
  task.error = "";
  persistTasks();
  startPolling();
  renderTasks();
}

async function uploadEvidence(file) {
  if (!state.projectId || !file) return;
  toast(localize("uploadStatus"), "info");
  try {
    await api.uploadEvidence(state.projectId, file, file.name);
    await loadWorkspace();
    toast(localize("uploadComplete"), "success");
    renderAll();
  } catch (error) {
    toast(`${localize("uploadFailed")} ${formatError(error)}`, "error");
  } finally {
    elements.evidenceInput.value = "";
  }
}

function addThirdOption() {
  const result = activeResult();
  const context = activeDecision();
  const third = result?.third_option;
  if (!context || !third) return;
  context.options ||= [];
  context.options.push({
    option_id: initialEntity("third_option"),
    name: text(third.name),
    description: text(third.description),
    attributes: {},
    source: "third_option_template",
    provenance: {
      kind: third.kind,
      source_option_ids: array(third.source_option_ids),
      cost: text(third.cost),
      applicable_when: text(third.applicable_when),
      fails_when: text(third.fails_when),
      resolves_conflict: text(third.resolves_conflict),
    },
  });
  preserveContextDraft(context, true);
  toast(localize("thirdOptionAdded"), "success");
  renderContext();
  state.activePane = "background";
  applyMobilePane();
}

async function downloadEvidence(evidenceId, filename = "") {
  if (!evidenceId) return;
  try {
    const file = await api.download(`/api/client/evidence/${encodeURIComponent(evidenceId)}/download`);
    downloadBlob(file.filename || filename || `evidence-${safeFilename(evidenceId)}`, file.blob);
    toast(localize("downloadStarted"), "success");
  } catch (error) {
    showActionError(error);
  }
}

async function downloadServerExport(format) {
  if (!state.decisionId) return;
  const file = await api.download(`/v2/decisions/${encodeURIComponent(state.decisionId)}/export?format=${encodeURIComponent(format)}`);
  const projectName = safeFilename(getProject()?.name || "senta");
  const extension = format === "markdown" ? "md" : "json";
  downloadBlob(file.filename || `${projectName}.${extension}`, file.blob);
  if (isContextDirty()) toast(localize("serverExportSavedOnly"), "info");
  else toast(localize("downloadStarted"), "success");
}

async function exportJson() {
  try {
    await downloadServerExport("json");
  } catch (error) {
    showActionError(error);
  }
}

function exportLocalDraftMarkdown() {
  const context = activeDecision();
  if (!context) return false;
  const result = activeResult();
  const project = getProject();
  const lines = [
    `# ${text(project?.name) || "Senta"} — ${localize("localDraftTitle")}`,
    "",
    localize("localDraftNotice"),
    "",
    "## 问题",
    text(context.problem),
    "",
    "## 当前背景",
    `- 目标：${array(context.goals).map((item) => text(item.statement)).filter(Boolean).join("；") || "—"}`,
    `- 候选方案：${array(context.options).map((item) => text(item.name)).filter(Boolean).join("；") || "—"}`,
    `- 硬约束：${array(context.constraints).filter((item) => item.kind === "hard").map((item) => text(item.statement)).filter(Boolean).join("；") || "—"}`,
    `- 偏好：${array(context.preferences).map((item) => `${text(item.dimension)} ${item.weight ?? ""}`.trim()).filter(Boolean).join("；") || "—"}`,
    `- 未知：${array(context.unknowns).map((item) => text(item.question)).filter(Boolean).join("；") || "—"}`,
    "",
    "## 结果",
  ];
  if (!result || !result.recommended_option_id) lines.push("资料不足，暂不排序。未填写的数值未被补成默认值。\n");
  else {
    lines.push(`- 当前建议：${getOptionName(result.recommended_option_id, context)}`);
    lines.push("- 相对支持度只表示当前证据、约束和权重下的相对比较，不是现实成功概率。");
    lines.push(`- 理由：${array(result.reasons).map(text).join("；") || "—"}`);
    lines.push(`- 风险：${array(result.risks).map(text).join("；") || "—"}`);
    if (result.third_option) lines.push(`- 第三选择：${text(result.third_option.name)} — ${text(result.third_option.description)}`);
  }
  if (result?.model_analysis || result?.analysis_summary) {
    lines.push("", "## 模型分析，待核对", text(result.analysis_summary || result.model_analysis?.recommendation || "—"));
  }
  lines.push("", "## 资料来源", ...array(result?.evidence_refs).map((id) => `- ${text(id)}`));
  downloadBlob(`senta-${safeFilename(project?.name || "report")}-local-draft.md`, new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" }));
  return true;
}

async function exportMarkdown() {
  try {
    await downloadServerExport("markdown");
  } catch (error) {
    if (exportLocalDraftMarkdown()) toast(localize("localDraftDownloaded"), "info");
    else showActionError(error);
  }
}

function safeFilename(value) {
  return text(value).replace(/[\\/:*?"<>|\u0000-\u001F]/g, "-").slice(0, 80) || "senta";
}

function downloadBlob(filename, blob) {
  const url = URL.createObjectURL(blob);
  const anchor = element("a", { attrs: { href: url, download: filename } });
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function buildPlanText(plan) {
  const lines = [`# ${text(plan.title) || "Senta 行动计划"}`, ""];
  array(plan.tasks).forEach((task) => {
    lines.push(`- [${text(task.status) || "pending"}] ${text(task.title)}`);
    if (task.description) lines.push(`  ${text(task.description)}`);
    if (task.stop_condition) lines.push(`  停止条件：${text(task.stop_condition)}`);
    if (task.approval_required) lines.push("  需要明确审批后才可执行。");
  });
  if (array(plan.stop_conditions).length) lines.push("", "停止条件", ...array(plan.stop_conditions).map((item) => `- ${text(item)}`));
  return lines.join("\n");
}

async function createPlan() {
  if (!state.decisionId) return;
  try {
    const plan = await api.post(`/v2/decisions/${encodeURIComponent(state.decisionId)}/plan`, {});
    state.plans[state.decisionId] = plan;
    toast(localize("planGenerated"), "success");
    renderResult();
  } catch (error) {
    showActionError(error);
  }
}

async function copyPlan() {
  const plan = state.plans[state.decisionId];
  if (!plan) { toast(localize("planUnavailable"), "info"); return; }
  try {
    await navigator.clipboard.writeText(buildPlanText(plan));
    toast(localize("copied"), "success");
  } catch {
    toast(localize("copyUnavailable"), "error");
  }
}

async function saveReview() {
  const content = q("reviewInput")?.value.trim();
  if (!state.decisionId || !content) return;
  try {
    await api.post(`/v2/decisions/${encodeURIComponent(state.decisionId)}/review`, { outcome: "user_recorded", actual_result: content, observations: [content] });
    q("reviewInput").value = "";
    toast(localize("reviewSaved"), "success");
  } catch (error) {
    showActionError(error);
  }
}

function profileItems() {
  const profile = state.workspace?.profile;
  if (Array.isArray(profile?.items)) return profile.items;
  if (Array.isArray(profile)) return profile;
  return [];
}

function modelStatusEntries(capabilities) {
  const models = capabilities?.models;
  if (Array.isArray(models)) {
    return models.map((model, index) => ({
      name: text(model?.name || model?.id || model?.model || `Model ${index + 1}`),
      detail: model || {},
    }));
  }
  if (models && typeof models === "object") {
    return Object.entries(models).map(([name, detail]) => ({ name, detail: {
      ...(typeof detail === "string" ? { verification_status: detail } : detail || {}),
      ...(capabilities.model_details?.[name] || {}),
    } }));
  }
  return [];
}

function normalizedModelStatus(detail) {
  const raw = (typeof detail === "string" ? detail : text(detail?.verification_status || detail?.status || detail?.connection_status || detail?.state)).toLowerCase();
  if (detail?.verified === true || ["verified", "active", "available", "connected", "ok"].includes(raw)) {
    const age = Date.now() - Date.parse(detail?.last_checked || "");
    return Number.isFinite(age) && age >= 0 && age <= 600000 && !detail?.verification_expired ? "verified" : "configured";
  }
  if (detail?.authentication_failed === true || /auth|credential|unauthori[sz]ed|401|invalid.*key/.test(raw)) return "auth_failed";
  if (detail?.configured === true || /config|pending|unverified|not_yet_verified/.test(raw)) return "configured";
  return "unavailable";
}

function renderCapabilities() {
  if (!elements.capabilitiesContent) return;
  removeChildren(elements.capabilitiesContent);
  const entries = modelStatusEntries(state.capabilities);
  if (!entries.length) {
    elements.capabilitiesContent.append(element("p", { className: "settings-empty", textContent: localize("modelUnavailable") }));
    return;
  }
  entries.forEach(({ name, detail }) => {
    const status = normalizedModelStatus(detail);
    // 2.0.0：更准确地区分「已配置待首次验证」与「已验证」，不把配置说成可用
    const labels = {
      verified: localize("capVerified"),
      auth_failed: localize("modelAuthFailed"),
      configured: localize("capConfiguredNotVerified"),
      unavailable: localize("capUnavailable"),
    };
    const row = element("div", { className: `model-status-row is-${status.replaceAll("_", "-")}` });
    const detailBox = element("div", { className: "model-status-detail" });
    detailBox.append(element("span", { textContent: labels[status] }));
    const checked = new Date(detail?.last_checked || "");
    if (Number.isFinite(checked.getTime())) detailBox.append(element("small", {
      textContent: `${localize("modelLastChecked")} ${checked.toLocaleString(state.locale)}`,
    }));
    row.append(element("strong", { textContent: name }), detailBox);
    elements.capabilitiesContent.append(row);
  });
}

// 2.0.0（2026-11-08 修订）：三种登录方式。账号校验在后端，数据按租户持久化。
// 本机（校验码=账号=密码+设备绑定）、邮箱（邮箱+密码即注册）、内测码（游客，上限 20）。
function setAccountTab(mode) {
  const target = ["local", "email", "guest"].includes(mode) ? mode : "local";
  state.accountTab = target;
  document.querySelectorAll(".account-tab").forEach((tab) => {
    const active = tab.dataset.mode === target;
    tab.classList.toggle("is-active", active);
    tab.setAttribute("aria-selected", active ? "true" : "false");
  });
  document.querySelectorAll("[data-account-pane]").forEach((pane) => {
    pane.hidden = pane.dataset.accountPane !== target;
  });
}

async function afterAuth(credentials) {
  state.credentials = credentials;
  state.capabilities = credentials.capabilities || {};
  // 换账号必须清空上一个账号的项目上下文，避免把他人记录显示在当前租户下。
  state.projectId = null;
  state.workspace = null;
  state.conversationId = null;
  state.decisionId = null;
  state.projects = [];
  await loadProjects();
  renderAll();
}

async function doLocalLogin() {
  try {
    const credentials = await api.ensureLocalSession();
    await afterAuth(credentials);
    toast(localize("loginSuccess"), "success");
  } catch (error) {
    const reason = error?.payload?.error?.details?.reason;
    toast(`${reason === "device_mismatch" ? localize("deviceMismatch") : localize("loginFailed")} ${formatError(error)}`, "error");
  }
}

async function doEmailAuth(kind) {
  const email = String(elements.emailInput?.value || "").trim();
  const password = String(elements.emailPasswordInput?.value || "");
  if (!email || !password) { toast(localize("enterEmailPassword"), "error"); return; }
  try {
    const credentials = kind === "register"
      ? await api.registerAccount({ mode: "email", login: email, password })
      : await api.loginAccount({ mode: "email", login: email, password });
    await afterAuth(credentials);
    toast(localize(kind === "register" ? "registerSuccess" : "loginSuccess"), "success");
  } catch (error) {
    toast(`${error?.status === 409 ? localize("registerConflict") : localize("loginFailed")} ${formatError(error)}`, "error");
  }
}

async function doGuestLogin() {
  const code = setInviteCode(elements.inviteCodeInput?.value || "");
  if (elements.inviteCodeInput) elements.inviteCodeInput.value = code;
  if (!code) { toast(localize("recoverNeedKey"), "error"); return; }
  try {
    await afterAuth(await api.loginGuest(code));
    toast(localize("guestLoginSuccess"), "success");
  } catch (error) {
    toast(`${localize("loginFailed")} ${formatError(error)}`, "error");
  }
}

async function doLogout() {
  api.logoutAccount();
  state.credentials = null;
  state.projects = [];
  state.workspace = null;
  state.projectId = null;
  state.conversationId = null;
  state.decisionId = null;
  try {
    const credentials = await api.bootstrap();
    state.credentials = credentials;
    state.capabilities = credentials.capabilities || {};
    await loadProjects();
  } catch { /* stay offline; the UI already shows the disconnected state */ }
  renderAll();
  toast(localize("logoutDone"), "success");
}

async function copyDeviceCode() {
  const code = localAccount().deviceId;
  try {
    await navigator.clipboard.writeText(code);
    toast(localize("deviceCodeCopied"), "success");
  } catch {
    toast(code, "info");
  }
}

function renderLocalAccount() {
  const account = localAccount();
  if (elements.deviceIdValue) elements.deviceIdValue.textContent = account.deviceId;
  if (elements.inviteCodeInput) {
    // 只在初次或为空时填充，避免打断用户正在输入的内测码
    if (!elements.inviteCodeInput.value) elements.inviteCodeInput.value = getInviteCode();
  }
  if (elements.appVersion) elements.appVersion.textContent = `v${APP_META.version}`;
  const serverAccount = state.credentials?.account;
  if (elements.accountIdValue) {
    elements.accountIdValue.textContent = serverAccount?.account_id || state.credentials?.user_id || "—";
  }
  if (elements.accountModeValue) {
    const key = { local: "modeLocal", email: "modeEmail", guest: "modeGuest" }[serverAccount?.mode];
    elements.accountModeValue.textContent = key ? localize(key) : localize("modeAnonymous");
  }
  if (elements.accountStatus) {
    elements.accountStatus.textContent = serverAccount
      ? `${localize("loginSuccess")} · ${serverAccount.login_masked || serverAccount.account_id}`
      : localize("accountStatusNote");
  }
  setAccountTab(state.accountTab);
}

function renderProfiles() {
  if (!elements.profileContent) return;
  removeChildren(elements.profileContent);
  if (elements.profileEnabled) {
    elements.profileEnabled.checked = Boolean(state.workspace?.profile_enabled);
    elements.profileEnabled.disabled = !state.projectId;
  }
  if (!state.projectId) {
    elements.profileContent.append(element("p", { className: "settings-empty", textContent: localize("noProjectSelected") }));
    return;
  }
  const entries = profileItems();
  if (!entries.length) elements.profileContent.append(element("p", { className: "settings-empty", textContent: localize("profileEmpty") }));
  entries.forEach((entry) => {
    const id = entry.item_id || entry.profile_item_id || entry.id;
    const row = element("div", { className: "profile-row" });
    const editing = id && state.profileEditing[id];
    if (editing) {
      const editor = element("div", { className: "profile-editor" });
      editor.append(input(editing.statement, { className: "profile-edit-statement", placeholder: localize("profileAddPlaceholder") }));
      editor.lastChild.id = `profile-edit-statement-${id}`;
      const confirmed = input("", { type: "checkbox", checked: Boolean(editing.confirmed) });
      confirmed.id = `profile-edit-confirmed-${id}`;
      const confirmLabel = element("label", { className: "profile-confirm-control" });
      confirmLabel.append(confirmed, document.createTextNode(localize("profileConfirmed")));
      editor.append(confirmLabel);
      const actions = element("div", { className: "profile-actions" });
      actions.append(button(localize("save"), "save-profile", { className: "text-button", dataset: { profileId: id } }));
      actions.append(button(localize("cancel"), "cancel-edit-profile", { className: "text-button", dataset: { profileId: id } }));
      editor.append(actions);
      row.append(editor);
    } else {
      const copy = element("div");
      copy.append(element("p", { textContent: text(entry.statement) }));
      copy.append(element("small", { textContent: `${sourceLabel(entry.source)} · ${text(entry.kind)} · ${entry.confirmed ? localize("profileConfirmed") : localize("profileUnconfirmed")}` }));
      row.append(copy);
      if (id) {
        const actions = element("div", { className: "profile-actions" });
        actions.append(button(localize("edit"), "edit-profile", { className: "text-button", dataset: { profileId: id } }));
        actions.append(button("×", "delete-profile", { className: "icon-button", dataset: { profileId: id } }));
        row.append(actions);
      }
    }
    elements.profileContent.append(row);
  });
}

async function refreshProfiles() {
  if (!state.projectId) return;
  const response = await api.get(`/v2/projects/${encodeURIComponent(state.projectId)}/profile/items`);
  state.workspace ||= {};
  state.workspace.profile = { ...(state.workspace.profile || {}), items: array(response?.items) };
}

async function createProfile(statement) {
  if (!state.projectId || !statement) return;
  try {
    await api.post(`/v2/projects/${encodeURIComponent(state.projectId)}/profile/items`, {
      kind: "explicit_preference",
      statement,
      source: "api:user",
      confidence: 1,
      editable: true,
      confirmed: true,
    });
    elements.profileStatement.value = "";
    await refreshProfiles();
    renderProfiles();
    toast(localize("profileAdded"), "success");
  } catch (error) { showActionError(error); }
}

async function deleteProfile(id) {
  try {
    await api.delete(`/v2/profile/items/${encodeURIComponent(id)}`);
    delete state.profileEditing[id];
    await refreshProfiles();
    renderProfiles();
    toast(localize("profileDeleted"), "success");
  } catch (error) { showActionError(error); }
}

function beginProfileEdit(id) {
  const entry = profileItems().find((item) => (item.item_id || item.profile_item_id || item.id) === id);
  if (!entry) return;
  state.profileEditing[id] = { statement: text(entry.statement), confirmed: Boolean(entry.confirmed) };
  renderProfiles();
}

function cancelProfileEdit(id) {
  delete state.profileEditing[id];
  renderProfiles();
}

async function saveProfile(id) {
  const statement = q(`profile-edit-statement-${id}`)?.value.trim();
  const confirmed = Boolean(q(`profile-edit-confirmed-${id}`)?.checked);
  if (!statement) return;
  try {
    await api.patch(`/v2/profile/items/${encodeURIComponent(id)}`, { statement, confirmed });
    delete state.profileEditing[id];
    await refreshProfiles();
    renderProfiles();
    toast(localize("profileUpdated"), "success");
  } catch (error) { showActionError(error); }
}

async function setProfileEnabled(enabled) {
  if (!state.projectId) return;
  try {
    const response = await api.patch(`/api/client/projects/${encodeURIComponent(state.projectId)}/preferences`, { profile_enabled: Boolean(enabled) });
    state.workspace ||= {};
    state.workspace.profile_enabled = response?.profile_enabled ?? Boolean(enabled);
    renderProfiles();
  } catch (error) {
    renderProfiles();
    showActionError(error);
  }
}

function renderAutomations() {
  if (!elements.automationContent) return;
  removeChildren(elements.automationContent);
  if (!state.projectId) {
    elements.automationContent.append(element("p", { className: "settings-empty", textContent: localize("noProjectSelected") }));
    return;
  }
  if (!state.automations.length) elements.automationContent.append(element("p", { className: "settings-empty", textContent: localize("automationEmpty") }));
  state.automations.forEach((automation) => {
    const row = element("div", { className: "automation-row" });
    row.append(element("strong", { textContent: text(automation.name) }), element("span", { textContent: `${text(automation.trigger?.kind)} · ${automation.status === "paused" ? localize("statusPaused") : localize("statusActive")}` }));
    const action = automation.status === "paused" ? "resume-automation" : "pause-automation";
    row.append(button(automation.status === "paused" ? localize("resume") : localize("pause"), action, { className: "text-button", dataset: { automationId: automation.automation_id } }));
    elements.automationContent.append(row);
  });
}

async function refreshAutomations() {
  if (!state.projectId) return;
  state.automations = array(await api.get(`/v2/automations?project_id=${encodeURIComponent(state.projectId)}`));
}

async function createAutomation() {
  if (!state.projectId) return;
  if (!state.decisionId) { toast(localize("needsDecisionForAutomation"), "error"); return; }
  const name = elements.automationName.value.trim();
  if (!name) return;
  const specText = elements.automationSpec.value.trim();
  const triggerKind = elements.automationTrigger.value;
  const supportedTriggers = ["schedule", "condition", "file_change", "new_information", "resource_change", "task_failure"];
  if (!supportedTriggers.includes(triggerKind)) { toast(localize("automationInvalidTrigger"), "error"); return; }
  const trigger = { kind: triggerKind, spec: specText ? { note: specText } : {} };
  if (triggerKind === "schedule") {
    const interval = Number(document.getElementById("automationIntervalSeconds")?.value ?? "3600");
    if (!Number.isSafeInteger(interval) || interval <= 0) { toast(localize("automationInvalidInterval"), "error"); return; }
    trigger.spec.interval_seconds = interval;
  }
  try {
    await api.post("/v2/automations", { project_id: state.projectId, name, trigger, action: { kind: "re_evaluate", decision_id: state.decisionId } });
    elements.automationDialog.close();
    await refreshAutomations();
    renderAutomations();
    toast(localize("automationCreatedManualTick"), "success");
  } catch (error) { showActionError(error); }
}

async function toggleAutomation(id, action) {
  try {
    await api.patch(`/v2/automations/${encodeURIComponent(id)}`, { action });
    await refreshAutomations();
    renderAutomations();
    toast(action === "pause" ? localize("automationPaused") : localize("automationResumed"), "success");
  } catch (error) { showActionError(error); }
}

async function requestAutomationTick() {
  if (!state.projectId) return;
  try {
    await api.post("/v2/automations/tick", {});
    await refreshAutomations();
    renderAutomations();
    toast(localize("automationTicked"), "success");
  } catch (error) { showActionError(error); }
}

function openDialog(dialog) {
  if (!dialog.open) dialog.showModal();
}

function closeAllDialogs() {
  document.querySelectorAll("dialog[open]").forEach((dialog) => dialog.close());
}

function configureConfirm({ eyebrow, title, description, label, note = false, action }) {
  elements.confirmEyebrow.textContent = eyebrow;
  elements.confirmTitle.textContent = title;
  elements.confirmDescription.textContent = description;
  elements.confirmButton.textContent = label;
  elements.confirmNote.value = "";
  elements.confirmNoteWrap.classList.toggle("hidden", !note);
  state.confirmationAction = action;
  openDialog(elements.confirmDialog);
}

async function requestDeleteProject() {
  if (!state.projectId) return;
  elements.projectMenuDialog.close();
  configureConfirm({ eyebrow: localize("deleteProject"), title: localize("deleteProjectTitle"), description: localize("deleteProjectDescription"), label: localize("confirmDelete"), action: async () => {
    const projectId = state.projectId;
    await api.delete(`/v2/projects/${encodeURIComponent(projectId)}`);
    state.projects = state.projects.filter((project) => project.project_id !== projectId);
    state.projectId = null;
    state.conversationId = null;
    state.decisionId = null;
    state.workspace = null;
    renderAll();
  } });
}

function requestClearLocal() {
  configureConfirm({ eyebrow: localize("localData"), title: localize("clearLocalTitle"), description: localize("clearLocalDescription"), label: localize("confirmClear"), action: async () => {
    Object.values(STORAGE).forEach((key) => safeRemove(key));
    api.clearCredentials();
    state.tasks = {};
    state.contextDrafts = {};
    state.pendingMessages = {};
    state.credentials = null;
    toast(localize("clearLocalRecovery"), "success");
  } });
}

function requestPlan() {
  configureConfirm({ eyebrow: localize("createPlan"), title: localize("planTitle"), description: localize("planDescription"), label: localize("confirmPlan"), action: createPlan });
}

function requestDeleteEvidence(id) {
  configureConfirm({ eyebrow: localize("materialDelete"), title: localize("materialDelete"), description: text(id), label: localize("confirm"), action: async () => {
    await api.delete(`/v2/evidence/${encodeURIComponent(id)}`);
    await loadWorkspace();
    toast(localize("materialDeleted"), "success");
    renderAll();
  } });
}

function openSettings() {
  openDialog(elements.settingsDialog);
  renderCapabilities();
  api.get("/api/client/capabilities").then((fresh) => {
    state.capabilities = fresh;
    renderCapabilities();
  }).catch((error) => showActionError(error));
  if (state.projectId) {
    Promise.all([refreshProfiles(), refreshAutomations()])
      .then(() => { renderProfiles(); renderAutomations(); })
      .catch((error) => showActionError(error));
  }
}

function openResult() {
  const pane = document.querySelector(".result-pane");
  state.panels.result = false;
  writeJson(STORAGE.panels, state.panels);
  renderPanelState();
  pane?.classList.add("drawer-open");
  applyMobilePane();
}

async function actionHandler(actionNode) {
  const action = actionNode.dataset.action;
  switch (action) {
    case "toggle-sidebar": {
      const collapsed = !elements.appShell.classList.contains("sidebar-collapsed");
      elements.appShell.classList.toggle("sidebar-collapsed", collapsed);
      safeSet(STORAGE.sidebar, String(collapsed));
      break;
    }
    case "toggle-mobile-nav": {
      const open = !elements.appShell.classList.contains("mobile-nav-open");
      elements.appShell.classList.toggle("mobile-nav-open", open);
      elements.mobileProjectNavButton?.setAttribute("aria-expanded", String(open));
      break;
    }
    case "open-project-dialog":
      closeMobileNav(); elements.projectForm.reset(); openDialog(elements.projectDialog); elements.newProjectName.focus(); break;
    case "close-dialog":
      actionNode.closest("dialog")?.close(); break;
    case "open-project-menu":
      closeMobileNav(); if (state.projectId) openDialog(elements.projectMenuDialog); break;
    case "open-settings": closeMobileNav(); openSettings(); break;
    case "select-project": closeMobileNav(); await selectProject(actionNode.dataset.projectId); break;
    case "select-decision": await selectDecision(actionNode.dataset.decisionId); break;
    case "new-conversation": await createConversation(); break;
    case "toggle-context-panel":
      state.panels.context = !state.panels.context;
      writeJson(STORAGE.panels, state.panels);
      renderPanelState();
      break;
    case "toggle-result-panel":
      state.panels.result = !state.panels.result;
      writeJson(STORAGE.panels, state.panels);
      renderPanelState();
      break;
    case "create-decision":
      if (state.projectId) { elements.decisionForm.reset(); openDialog(elements.decisionDialog); elements.decisionProblem.focus(); }
      break;
    case "choose-upload": elements.evidenceInput.click(); break;
    case "save-context": await saveContext(); break;
    case "request-compare": await requestCompare(); break;
    case "add-context-item": addContextItem(actionNode.dataset.collection); break;
    case "remove-context-item": removeContextItem(actionNode.dataset.collection, actionNode.dataset.idKey, actionNode.dataset.id); break;
    case "cancel-task": await cancelTask(actionNode.dataset.taskId); break;
    case "stop-waiting": stopWaiting(actionNode.dataset.taskId); break;
    case "resume-waiting": resumeWaiting(actionNode.dataset.taskId); break;
    case "add-third-option": addThirdOption(); break;
    case "preview-version":
      state.versionPreviews[state.decisionId] = actionNode.dataset.version;
      renderResult();
      break;
    case "download-evidence": await downloadEvidence(actionNode.dataset.evidenceId, actionNode.dataset.filename); break;
    case "export-json": elements.projectMenuDialog.close(); await exportJson(); break;
    case "export-markdown": elements.projectMenuDialog.close(); await exportMarkdown(); break;
    case "request-delete-project": requestDeleteProject(); break;
    case "request-delete-evidence": requestDeleteEvidence(actionNode.dataset.evidenceId); break;
    case "request-create-plan": requestPlan(); break;
    case "copy-plan": await copyPlan(); break;
    case "save-review": await saveReview(); break;
    case "edit-profile": beginProfileEdit(actionNode.dataset.profileId); break;
    case "cancel-edit-profile": cancelProfileEdit(actionNode.dataset.profileId); break;
    case "save-profile": await saveProfile(actionNode.dataset.profileId); break;
    case "delete-profile": await deleteProfile(actionNode.dataset.profileId); break;
    case "open-automation-create":
      if (!state.decisionId) { toast(localize("needsDecisionForAutomation"), "error"); break; }
      elements.automationForm.reset(); openDialog(elements.automationDialog); break;
    case "automation-tick": await requestAutomationTick(); break;
    case "pause-automation": await toggleAutomation(actionNode.dataset.automationId, "pause"); break;
    case "resume-automation": await toggleAutomation(actionNode.dataset.automationId, "resume"); break;
    case "request-clear-local": requestClearLocal(); break;
    case "set-locale": state.locale = actionNode.dataset.locale; applyLocale(); toast(localize("languageChanged"), "success"); break;
    case "save-invite-code":
      await doGuestLogin();
      break;
    case "account-tab": setAccountTab(actionNode.dataset.mode); break;
    case "copy-device-id": await copyDeviceCode(); break;
    case "local-login": await doLocalLogin(); break;
    case "email-register": await doEmailAuth("register"); break;
    case "email-login": await doEmailAuth("login"); break;
    case "guest-login": await doGuestLogin(); break;
    case "logout-account": await doLogout(); break;
    case "recover-account": {
      const raw = String(elements.recoverInput?.value || "").trim();
      if (!raw) { toast(localize("recoverNeedKey"), "error"); break; }
      // 内测码 → 游客账号；SENTA- 开头的本机码 → 同设备校验（换设备会被后端拒绝）。
      const isGuest = /^SENTA-GUEST-/i.test(raw);
      // 恢复成功后我才改本机标识；失败则保留当前账号与当前凭据
      try {
        const credentials = await api.recoverAccount(raw, isGuest ? "guest" : "local");
        if (isGuest) setInviteCode(raw); else setDeviceId(raw);
        await afterAuth(credentials);
        toast(localize("recoverSuccess"), "success");
      } catch (error) {
        const reason = error?.payload?.error?.details?.reason;
        toast(`${reason === "device_mismatch" ? localize("deviceMismatch") : localize("recoverFailed")} ${formatError(error)}`, "error");
        renderLocalAccount();
      }
      break;
    }
    case "close-result":
      state.panels.result = true;
      writeJson(STORAGE.panels, state.panels);
      document.querySelector(".result-pane")?.classList.remove("drawer-open");
      state.activePane = "chat";
      renderPanelState();
      applyMobilePane();
      break;
    default: break;
  }
}

function bindEvents() {
  document.addEventListener("click", (event) => {
    const actionNode = event.target.closest("[data-action]");
    if (actionNode) void actionHandler(actionNode);
    // 点侧栏以外区域收起移动端项目面板（快捷按钮本身在侧栏内，不会误关）
    if (elements.appShell.classList.contains("mobile-nav-open") && !event.target.closest(".sidebar")) closeMobileNav();
    const pane = event.target.closest("[data-pane]");
    if (pane && pane.classList.contains("mobile-tab")) {
      state.activePane = pane.dataset.pane;
      applyMobilePane();
    }
  });

  elements.projectSearch.addEventListener("input", () => { state.search = elements.projectSearch.value; renderProjects(); });
  elements.conversationSelect.addEventListener("change", () => { void selectConversation(elements.conversationSelect.value).catch(showActionError); });
  elements.chatInput.addEventListener("input", () => {
    saveMessageDraft(elements.chatInput.value);
    elements.chatInput.style.height = "auto";
    elements.chatInput.style.height = `${Math.min(elements.chatInput.scrollHeight, 150)}px`;
  });
  elements.chatForm.addEventListener("submit", (event) => { event.preventDefault(); void submitChat(); });
  elements.chatInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); void submitChat(); }
  });
  document.querySelectorAll(".channel-option").forEach((node) => node.addEventListener("click", () => {
    state.channel = node.dataset.channel;
    document.querySelectorAll(".channel-option").forEach((option) => option.classList.toggle("active", option === node));
  }));
  elements.evidenceInput.addEventListener("change", () => { void uploadEvidence(elements.evidenceInput.files?.[0]); });
  elements.projectForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const name = elements.newProjectName.value.trim();
    if (!name) return;
    void createProject(name, elements.newProjectDescription.value.trim()).then(() => elements.projectDialog.close()).catch(showActionError);
  });
  elements.decisionForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const problem = elements.decisionProblem.value.trim();
    if (!problem) return;
    void createDecision(problem).then(() => elements.decisionDialog.close()).catch(showActionError);
  });
  elements.confirmForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const action = state.confirmationAction;
    elements.confirmDialog.close();
    state.confirmationAction = null;
    if (action) void Promise.resolve(action(elements.confirmNote.value.trim())).catch(showActionError);
  });
  elements.profileForm.addEventListener("submit", (event) => { event.preventDefault(); void createProfile(elements.profileStatement.value.trim()); });
  elements.profileEnabled.addEventListener("change", () => { void setProfileEnabled(elements.profileEnabled.checked); });
  elements.automationForm.addEventListener("submit", (event) => { event.preventDefault(); void createAutomation(); });
  window.addEventListener("online", () => setNetwork("connecting"));
  window.addEventListener("offline", () => setNetwork("offline"));
  const updateViewportHeight = () => document.documentElement.style.setProperty("--app-height", `${window.visualViewport?.height || window.innerHeight}px`);
  updateViewportHeight();
  window.addEventListener("resize", updateViewportHeight);
  window.visualViewport?.addEventListener("resize", updateViewportHeight);
}

async function initialize() {
  initElements();
  api = new SentaApi({
    onAuthLost: () => { setNetwork("offline"); toast(localize("authFailed"), "error"); },
    onNetworkState: setNetwork,
  });
  bindEvents();
  initialRender();
  try {
    const credentials = await api.restoreOrCreateSession();
    state.credentials = credentials;
    state.capabilities = credentials.capabilities || {};
    await loadProjects();
    setNetwork("connected");
  } catch (error) {
    setNetwork("offline");
    toast(`${localize("serverUnavailable")} ${formatError(error)}`, "error");
  }
  // Stored server task IDs are not synthetic progress: they are re-polled after a page reopen.
  if (Object.keys(state.tasks).length) startPolling();
  renderAll();
}

initialize();
