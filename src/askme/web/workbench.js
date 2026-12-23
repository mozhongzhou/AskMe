/* AskMe Workbench — live Panel UI */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const SVG_NS = "http://www.w3.org/2000/svg";
  const S = {
    csrf: null,
    tasks: [],
    workspaces: [],
    collapsedWorkspaces: new Set((() => {
      try { return JSON.parse(localStorage.getItem("askme.collapsedWorkspaces") || "[]"); } catch (_) { return []; }
    })()),
    leftCollapsed: (() => { try { return localStorage.getItem("askme.leftCollapsed") === "1"; } catch (_) { return false; } })(),
    rightCollapsed: (() => { try { return localStorage.getItem("askme.rightCollapsed") === "1"; } catch (_) { return false; } })(),
    taskId: null,
    detail: null,
    graph: null,
    branchInfo: null,
    binding: null,
    selectedInfo: new Set(),
    autoSelecting: new Set(),
    graphSpacing: (() => { try { const v = Number(localStorage.getItem("askme.graphSpacing")); return Number.isFinite(v) && v >= 0.9 && v <= 2 ? v : 1; } catch (_) { return 1; } })(),
    activeQuestion: null,
    activeOption: null,
    drafts: new Map(),
    pollTimer: null,
    refreshing: false,
    refreshSeq: 0,
    pollFailures: 0,
    pollErrorShown: false,
    renderErrorShown: false,
    panelMode: null,
    panelModeFailures: 0,
    entering: false,
    renderFingerprint: null,
    autoCandidatesShown: false,
    candidateSetsTaskId: null,
    seenCandidateSetIds: new Set(),
    freshCandidateSetIds: new Set(),
    resultOpen: false,
    resultRequestId: null,
    resultArtifacts: [],
    resultDetail: null,
    resultArtifactId: null,
    bindingOpen: false,
    bindingPoll: null,
    autoConnect: false,
    autoBindAttempted: new Set(),
    newTaskMode: "brainstorm",
    newTaskTaskMode: "handoff",
    atHome: false,
    methodCatalog: null,
    learningStrategies: null,
    defaultLearningStrategy: "adaptive",
    learningDraftId: null,
    rootPreviewMethod: null,
    rootCustomDraft: null,
    pendingNonAnswer: null,
    reanswerMode: false,
    supersedesAnswerId: null,
    infoKnownTaskId: null,
    knownInfoIds: null,
  };

  const I18n = window.AskMeI18n;
  const t = (key, params, fallback) => I18n.t(key, params, fallback);
  const tn = (key, count, params) => I18n.tn(key, count, params);
  function tErr(err, fallbackKey) {
    const translated = I18n.translateError(err);
    if (translated) return translated;
    return fallbackKey ? t(fallbackKey) : "";
  }

  const DEFAULT_WORKSPACE_IDS = ["ws_default_work", "ws_default_learn", "ws_default_create", "ws_default_life", "ws_default_other"];
  function workspaceDisplayName(ws) {
    const id = typeof ws === "string" ? ws : (ws && ws.workspace_id);
    const raw = typeof ws === "string" ? "" : (ws && ws.name);
    if (id && DEFAULT_WORKSPACE_IDS.includes(id)) {
      const key = "workspace.default." + id + ".name";
      if (I18n.has(key)) return t(key);
    }
    return raw || "";
  }
  function workspaceDisplayDescription(ws) {
    const id = typeof ws === "string" ? ws : (ws && ws.workspace_id);
    const raw = typeof ws === "string" ? "" : (ws && ws.description);
    if (id && DEFAULT_WORKSPACE_IDS.includes(id)) {
      const key = "workspace.default." + id + ".description";
      if (I18n.has(key)) return t(key);
    }
    return raw || "";
  }

  const DRAFT_KEY = "askme.drafts";
  function loadPersistedDrafts() {
    try {
      const raw = sessionStorage.getItem(DRAFT_KEY);
      if (!raw) return;
      const obj = JSON.parse(raw);
      if (!obj || typeof obj !== "object") return;
      for (const [qid, value] of Object.entries(obj)) {
        if (typeof value === "string" && value) S.drafts.set(qid, value);
      }
    } catch (_) { /* ignore */ }
  }
  function savePersistedDrafts() {
    try {
      const obj = {};
      S.drafts.forEach((value, qid) => { if (value) obj[qid] = value; });
      if (Object.keys(obj).length) sessionStorage.setItem(DRAFT_KEY, JSON.stringify(obj));
      else sessionStorage.removeItem(DRAFT_KEY);
    } catch (_) { /* ignore */ }
  }

  function statusLabel(status) { return t("question.status." + status, null, status || ""); }
  function exitLabel(kind) { return t("answer.exitKind." + kind, null, kind || t("answer.exitKind.ANSWER")); }
  function premiseLabel(status) { return t("premise.status." + status, null, status || t("checks.premise.fallback")); }
  function conflictKindLabel(kind) { return t("conflict.kind." + kind, null, kind || t("conflict.kindFallback")); }
  function conflictStatusLabel(status) { return t("conflict.status." + status, null, status || ""); }
  function taskModeLabel(taskMode) { return t("task.mode." + (taskMode === "coach" ? "coach" : "handoff")); }
  function modeLabel(mode) { return t("interview.mode." + (mode === "deliberation" ? "deliberation" : "brainstorm")); }
  function relationLabel(kind, fallback) { return t("question.relation." + kind, null, fallback || kind || ""); }

  const METHOD_SETS = {
    handoff: { handoff: true, custom: true },
    coach: { coach: true, custom: true },
  };
  const QUESTION_METHODS = { ...METHOD_SETS.handoff };
  let activeMethodMode = "handoff";
  function defaultMethodId() { return activeMethodMode === "coach" ? "coach" : "handoff"; }
  function syncMethodSet(mode) {
    activeMethodMode = mode === "coach" ? "coach" : "handoff";
    for (const key of Object.keys(QUESTION_METHODS)) delete QUESTION_METHODS[key];
    Object.assign(QUESTION_METHODS, METHOD_SETS[activeMethodMode]);
  }
  function methodInfo(id) {
    const mid = QUESTION_METHODS[id] ? id : defaultMethodId();
    return { label: methodLabel(mid), hint: methodHint(mid) };
  }
  function methodLabel(id) {
    const mid = QUESTION_METHODS[id] ? id : defaultMethodId();
    return t("questioning.method." + mid + ".label", null, id || "");
  }
  function methodHint(id) {
    const mid = QUESTION_METHODS[id] ? id : defaultMethodId();
    return t("questioning.method." + mid + ".hint", null, "");
  }

  // Local KaTeX conventions (see katex skill/local-conventions):
  // - Only $...$ (inline) and $$...$$ (display) are math delimiters.
  //   \[...\] is reserved for escaped year labels (e.g. \[2005-34-4分\]), not math.
  // - No whitespace just inside inline $...$; literal dollars are written \$.
  // - lim/sum/prod/max/min/sup/inf force \limits; integrals never use \limits.
  const { normalizeMathExpr, findMathSpans, plainMathText, renderMathText, measureMathHeight, HAS_MATH_RE } =
    window.AskMeMath.attach();

  function escapeText(value) {
    return String(value == null ? "" : value).replace(/\s+/g, " ").trim();
  }

  function toast(message) {
    const t = $("toast");
    t.textContent = message;
    t.hidden = false;
    window.clearTimeout(toast._timer);
    toast._timer = window.setTimeout(() => { t.hidden = true; }, 4200);
  }

  async function api(method, path, body, extra = {}) {
    const headers = { Accept: "application/json" };
    const opts = { method, headers, credentials: "same-origin" };
    if (body !== undefined && body !== null) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    if (method !== "GET" && S.csrf) headers["X-AskMe-CSRF"] = S.csrf;
    const timeoutMs = extra.timeoutMs || 15000;
    const controller = new AbortController();
    let timedOut = false;
    const timer = window.setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs);
    opts.signal = controller.signal;
    let res;
    try {
      res = await fetch(path, opts);
    } catch (err) {
      const e = new Error(timedOut ? t("error.network.timeout") : t("error.network.unreachable"));
      e.code = timedOut ? "TIMEOUT" : "NETWORK";
      throw e;
    } finally {
      window.clearTimeout(timer);
    }
    if (res.status === 401 && !extra.noAuthRedirect) {
      showWelcome(t("error.session.expired"));
      const err = new Error(t("error.unauthorized"));
      err.code = "UNAUTHORIZED";
      throw err;
    }
    let data = null;
    let text = "";
    try { text = await res.text(); } catch (_) { text = ""; }
    if (text) {
      try { data = JSON.parse(text); } catch (_) { data = null; }
    }
    if (!res.ok) {
      const errObj = (data && data.error) || {};
      const err = new Error(errObj.message || errObj.code || t("error.requestFailedWithStatus", { status: res.status }));
      err.code = errObj.code || `HTTP_${res.status}`;
      err.status = res.status;
      err.details = errObj.details || {};
      if (err.code === "ASKME_SESSION_INACTIVE") {
        S.panelMode = { active: false, active_sessions: 0 };
        updatePanelModeGate();
      }
      throw err;
    }
    if (extra.envelope && data && Object.prototype.hasOwnProperty.call(data, "result")) return data.result;
    return data;
  }

  function showWelcome(message = "") {
    $("boot").hidden = true;
    $("app").hidden = true;
    $("welcome-view").hidden = false;
    window.clearTimeout(S.pollTimer);
    S.renderFingerprint = null;
    $("panel-mode-gate").hidden = true;
    $("app").inert = false;
    document.body.classList.remove("panel-locked");
    $("welcome-title").textContent = t("welcome.title");
    $("welcome-note").textContent = message || "";
  }

  function showApp() {
    $("boot").hidden = true;
    $("welcome-view").hidden = true;
    $("app").hidden = false;
    updatePanelModeGate();
  }

  function updatePanelModeGate() {
    const gate = $("panel-mode-gate");
    const app = $("app");
    if (!gate || !app) return;
    const active = !!(S.panelMode && S.panelMode.active);
    const show = !app.hidden && !active;
    gate.hidden = !show;
    if ("inert" in app) app.inert = !active;
    document.body.classList.toggle("panel-locked", !active && !app.hidden);
  }

  async function refreshPanelMode() {
    try {
      const mode = await api("GET", "/api/v1/panel/mode", undefined, { noAuthRedirect: true });
      S.panelMode = mode;
      S.panelModeFailures = 0;
    } catch (_) {
      S.panelModeFailures += 1;
      // Consecutive failures mean the daemon stopped (e.g. after /askme-exit):
      // lock the UI instead of pretending the panel is still active.
      if (S.panelModeFailures >= 2) {
        S.panelMode = { active: false, active_sessions: 0, service_stopped: true };
      }
    }
    updatePanelModeGate();
  }

  function newKey(prefix) {
    const rand = (window.crypto && window.crypto.getRandomValues)
      ? Array.from(window.crypto.getRandomValues(new Uint8Array(8))).map(b => b.toString(16).padStart(2, "0")).join("")
      : String(Math.random()).slice(2, 12) + Date.now().toString(36);
    return `${prefix}-${Date.now().toString(36)}-${rand}`;
  }

  // ------------------------------------------------------------------ auth
  
  async function boot() {
    const frag = new URLSearchParams(location.hash.replace(/^#/, ""));
    const launchTicket = frag.get("launch");
    if (launchTicket) {
      try {
        const launched = await api("POST", "/api/v1/auth/launch", { ticket: launchTicket }, { noAuthRedirect: true });
        S.autoConnect = !!launched.auto_connect_available;
        const sess = await api("GET", "/api/v1/session");
        S.csrf = sess.csrf_token;
        S.autoConnect = S.autoConnect || !!sess.auto_connect_available;
        await refreshPanelMode();
        showApp();
        await loadTasks();
        await loadLearningCatalog();
        if (launched.task_id && S.tasks.some(t => t.task_id === launched.task_id)) {
          location.hash = `task=${launched.task_id}`;
          await selectTask(launched.task_id);
        } else {
          history.replaceState(null, "", location.pathname + location.search);
          await showHome();
        }
        schedulePoll(300);
        return;
      } catch (err) {
        location.hash = "";
        showWelcome(err.message || t("welcome.launchExpired"));
        return;
      }
    }
    try {
      let sess = null;
      try {
        sess = await api("GET", "/api/v1/session", undefined, { noAuthRedirect: true });
      } catch (err) {
        if (err.status !== 401) throw err;
        sess = { authenticated: false };
      }
      if (!sess.authenticated) {
        // Local-only workbench: mint a localhost session automatically; no welcome click.
        await api("POST", "/api/v1/auth/local-session", {}, { noAuthRedirect: true });
        sess = await api("GET", "/api/v1/session", undefined, { noAuthRedirect: true });
      }
      if (!sess.authenticated) throw new Error(t("error.localSession"));
      S.csrf = sess.csrf_token;
      S.autoConnect = !!sess.auto_connect_available;
      await refreshPanelMode();
      showApp();
      await loadTasks();
      await loadLearningCatalog();
      await showHome();
      schedulePoll(300);
    } catch (_) {
      showWelcome(t("welcome.unreachable"));
    }
  }

  async function enterLocalPanel() {
    if (S.entering) return;
    S.entering = true;
    const enterBtn = $("btn-enter-local");
    if (enterBtn) enterBtn.disabled = true;
    $("welcome-note").textContent = "";
    try {
      await api("POST", "/api/v1/auth/local-session", {}, { noAuthRedirect: true });
      const sess = await api("GET", "/api/v1/session");
      S.csrf = sess.csrf_token;
      S.autoConnect = !!sess.auto_connect_available;
      await refreshPanelMode();
      showApp();
      await loadTasks();
      await loadLearningCatalog();
      await showHome();
      schedulePoll(300);
    } catch (err) {
      $("welcome-note").textContent = err.message || t("error.enterWorkbench");
    } finally {
      S.entering = false;
      if (enterBtn) enterBtn.disabled = false;
    }
  }
  $("btn-enter-local").addEventListener("click", enterLocalPanel);

  $("btn-logout").addEventListener("click", async () => {
    try { await api("POST", "/api/v1/auth/logout"); } catch (_) { /* ignore */ }
    S.csrf = null;
    S.taskId = null;
    S.detail = null;
    S.graph = null;
    S.binding = null;
    showWelcome(t("welcome.loggedOut"));
  });

  // ------------------------------------------------------------------ tasks
  function applyPanelCollapse() {
    const layout = $("task-layout");
    if (!layout) return;
    layout.classList.toggle("left-collapsed", !!S.leftCollapsed);
    layout.classList.toggle("right-collapsed", !!S.rightCollapsed);
    const lt = $("btn-toggle-left");
    if (lt) {
      lt.classList.toggle("active", !S.leftCollapsed);
      lt.setAttribute("aria-expanded", String(!S.leftCollapsed));
      lt.title = S.leftCollapsed ? t("topbar.left.expandTitle") : t("topbar.left.collapseTitle");
    }
    const rt = $("btn-toggle-right");
    if (rt) {
      rt.classList.toggle("active", !S.rightCollapsed);
      rt.setAttribute("aria-expanded", String(!S.rightCollapsed));
      rt.title = S.rightCollapsed ? t("topbar.right.expandTitle") : t("topbar.right.collapseTitle");
    }
  }

  function setSidePanelCollapsed(side, collapsed) {
    if (side === "left") S.leftCollapsed = !!collapsed;
    else S.rightCollapsed = !!collapsed;
    try { localStorage.setItem(side === "left" ? "askme.leftCollapsed" : "askme.rightCollapsed", collapsed ? "1" : "0"); } catch (_) { /* ignore */ }
    applyPanelCollapse();
    // Stage width changed; re-center the graph after the CSS column transition.
    setTimeout(() => { try { fitGraph(); } catch (_) { /* ignore */ } }, 220);
  }

  function toggleSidePanel(side) {
    const current = side === "left" ? S.leftCollapsed : S.rightCollapsed;
    setSidePanelCollapsed(side, !current);
  }

  async function loadTasks() {
    const data = await api("GET", "/api/v1/panel/tasks");
    S.tasks = data.tasks || [];
    S.workspaces = data.workspaces || [];
    renderTaskList();
  }

  function saveCollapsedWorkspaces() {
    try { localStorage.setItem("askme.collapsedWorkspaces", JSON.stringify(Array.from(S.collapsedWorkspaces))); } catch (_) { /* ignore */ }
  }

  function visibleWorkspaces() {
    const known = new Map();
    for (const w of S.workspaces) known.set(w.workspace_id, { ...w });
    for (const task of S.tasks) {
      if (!known.has(task.workspace_id)) {
        known.set(task.workspace_id, {
          workspace_id: task.workspace_id, name: workspaceDisplayName({ workspace_id: task.workspace_id, name: task.workspace_name }) || t("workspace.other"),
          description: "", is_default: false, task_count: 0,
        });
      }
      known.get(task.workspace_id).task_count = S.tasks.filter(x => x.workspace_id === task.workspace_id).length;
    }
    const all = Array.from(known.values());
    all.sort((a, b) => {
      if (a.is_default !== b.is_default) return a.is_default ? -1 : 1;
      return 0;
    });
    return all;
  }

  async function showHome() {
    // Legacy name kept for callers: never show the extra landing page.
    // Jump straight into the last/recent task, or an empty panel with 新建 in the sidebar.
    const hashTask = new URLSearchParams(location.hash.replace(/^#/, "")).get("task");
    let preferred = null;
    try { preferred = localStorage.getItem("askme.lastTask"); } catch (_) { /* ignore */ }
    const target = S.tasks.find(t => t.task_id === hashTask)
      || (preferred && S.tasks.find(t => t.task_id === preferred))
      || S.tasks[0];
    if (target) {
      await selectTask(target.task_id);
      return;
    }
    await showEmptyPanel();
  }

  async function showEmptyPanel() {
    S.atHome = true;
    S.taskId = null;
    S.activeQuestion = null;
    S.activeOption = null;
    S.detail = null;
    S.graph = null;
    S.binding = null;
    $("app").hidden = false;
    $("task-layout").hidden = false;
    for (const id of ["btn-candidates", "btn-mode", "btn-binding", "btn-result", "btn-start-opening"]) {
      const el = $(id); if (el) el.hidden = true;
    }
    history.replaceState(null, "", location.pathname + location.search);
    renderTaskList();
    renderEmptyApp();
  }

  async function requestDeleteTask(task, ev) {
    if (ev) { ev.preventDefault(); ev.stopPropagation(); }
    if (!window.confirm(t("task.deleteConfirm", { question: task.head_question }))) return;
    try {
      await api("DELETE", `/api/v1/panel/tasks/${encodeURIComponent(task.task_id)}`);
      S.tasks = S.tasks.filter(x => x.task_id !== task.task_id);
      toast(t("task.deleted"));
      renderTaskList();
      if (S.taskId === task.task_id) await showHome();
    } catch (err) {
      toast(tErr(err, "task.deleteFailed"));
    }
  }

  async function moveTaskToWorkspace(taskId, workspaceId, workspaceName) {
    const task = S.tasks.find(t => t.task_id === taskId);
    if (!task || task.workspace_id === workspaceId) return;
    try {
      const res = await api("PUT", `/api/v1/panel/tasks/${encodeURIComponent(taskId)}/workspace`, { workspace_id: workspaceId });
      S.collapsedWorkspaces.delete(workspaceId);
      saveCollapsedWorkspaces();
      await loadTasks();
      if (S.taskId === taskId && S.detail && S.detail.task) {
        S.detail.task.workspace_id = workspaceId;
        S.detail.task.workspace_name = res.workspace_name || workspaceName;
      }
      toast(t("task.movedTo", { name: workspaceDisplayName({ workspace_id: workspaceId, name: res.workspace_name || workspaceName }) }));
    } catch (err) {
      toast(tErr(err, "task.moveFailed"));
    }
  }

  function renderTaskList() {
    const list = $("task-list");
    list.replaceChildren();
    const workspaces = visibleWorkspaces();
    if (!workspaces.length) {
      const empty = document.createElement("div");
      empty.className = "side-note";
      empty.textContent = t("sidebar.emptyNoTasks");
      list.appendChild(empty);
      return;
    }
    for (const ws of workspaces) {
      const collapsed = S.collapsedWorkspaces.has(ws.workspace_id);
      const group = document.createElement("div");
      group.className = "ws-group";
      group.dataset.workspaceId = ws.workspace_id;
      const headRow = document.createElement("div");
      headRow.className = "ws-folder-row";
      const head = document.createElement("button");
      head.type = "button";
      head.className = "ws-folder";
      head.setAttribute("aria-expanded", String(!collapsed));
      const chev = document.createElement("span");
      chev.className = "ws-chev";
      chev.textContent = collapsed ? "▸" : "▾";
      const name = document.createElement("span");
      name.className = "ws-name";
      const wsDisplayName = workspaceDisplayName(ws) || t("workspace.other");
      name.textContent = wsDisplayName;
      const count = document.createElement("span");
      count.className = "ws-count";
      const tasks = S.tasks.filter(t => t.workspace_id === ws.workspace_id);
      count.textContent = String(tasks.length);
      head.append(chev, name, count);
      head.title = workspaceDisplayDescription(ws) || wsDisplayName;
      head.addEventListener("click", () => {
        if (collapsed) S.collapsedWorkspaces.delete(ws.workspace_id);
        else S.collapsedWorkspaces.add(ws.workspace_id);
        saveCollapsedWorkspaces();
        renderTaskList();
      });
      const delWs = document.createElement("button");
      delWs.type = "button";
      delWs.className = "ws-del";
      delWs.title = t("workspace.deleteTitle");
      delWs.setAttribute("aria-label", t("workspace.deleteAria", { name: wsDisplayName }));
      delWs.textContent = "×";
      delWs.addEventListener("click", async (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        if (tasks.length > 0) {
          toast(tn("workspace.deleteNotEmpty", tasks.length));
          return;
        }
        if (!window.confirm(t("workspace.deleteConfirm", { name: wsDisplayName }))) return;
        try {
          await api("DELETE", `/api/v1/panel/workspaces/${encodeURIComponent(ws.workspace_id)}`);
          S.workspaces = S.workspaces.filter(w => w.workspace_id !== ws.workspace_id);
          S.collapsedWorkspaces.delete(ws.workspace_id);
          saveCollapsedWorkspaces();
          toast(t("workspace.deleted", { name: wsDisplayName }));
          renderTaskList();
        } catch (err) {
          toast(tErr(err, "workspace.deleteFailed"));
        }
      });
      headRow.append(head, delWs);
      group.appendChild(headRow);
      const children = document.createElement("div");
      children.className = "ws-children";
      children.hidden = collapsed;
      if (!tasks.length) {
        const empty = document.createElement("div");
        empty.className = "ws-empty";
        empty.textContent = t("task.noneInWorkspace");
        children.appendChild(empty);
      }
      for (const task of tasks) {
        const row = document.createElement("div");
        row.className = "task-row";
        row.draggable = true;
        row.dataset.taskId = task.task_id;
        row.title = t("task.dragTitle");
        row.addEventListener("dragstart", (ev) => {
          S.draggingTaskId = task.task_id;
          row.classList.add("dragging");
          if (ev.dataTransfer) {
            ev.dataTransfer.effectAllowed = "move";
            ev.dataTransfer.setData("text/plain", task.task_id);
          }
        });
        row.addEventListener("dragend", () => {
          S.draggingTaskId = null;
          row.classList.remove("dragging");
          document.querySelectorAll(".ws-group.drop-target").forEach(g => g.classList.remove("drop-target"));
        });
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "task-item" + (task.task_id === S.taskId ? " active" : "");
        const title = document.createElement("span");
        title.className = "tt";
        renderMathText(title, task.head_question);
        const meta = document.createElement("span");
        meta.className = "tm";
        meta.textContent = t("task.item.meta", { mode: taskModeLabel(task.task_mode), status: task.status });
        btn.append(title, meta);
        btn.addEventListener("click", () => selectTask(task.task_id));
        const del = document.createElement("button");
        del.type = "button";
        del.className = "task-del";
        del.title = t("task.deleteTitle");
        del.setAttribute("aria-label", t("task.deleteAria", { question: task.head_question }));
        del.textContent = "×";
        del.addEventListener("click", (ev) => requestDeleteTask(task, ev));
        row.append(btn, del);
        children.appendChild(row);
      }
      group.appendChild(children);
      group.addEventListener("dragover", (ev) => {
        if (!S.draggingTaskId) return;
        ev.preventDefault();
        if (ev.dataTransfer) ev.dataTransfer.dropEffect = "move";
        group.classList.add("drop-target");
      });
      group.addEventListener("dragleave", (ev) => {
        if (!group.contains(ev.relatedTarget)) group.classList.remove("drop-target");
      });
      group.addEventListener("drop", async (ev) => {
        ev.preventDefault();
        group.classList.remove("drop-target");
        let taskId = S.draggingTaskId;
        if (!taskId && ev.dataTransfer) taskId = ev.dataTransfer.getData("text/plain");
        S.draggingTaskId = null;
        if (!taskId) return;
        const task = S.tasks.find(x => x.task_id === taskId);
        if (task && task.workspace_id !== ws.workspace_id) {
          await moveTaskToWorkspace(taskId, ws.workspace_id, ws.name);
        }
      });
      list.appendChild(group);
    }
  }

  function renderEmptyApp() {
    $("task-title").textContent = t("empty.title");
    $("task-meta").textContent = t("empty.meta");
    const emptyEl = $("graph-empty");
    if (emptyEl) emptyEl.hidden = false;
    $("nodes-layer").replaceChildren();
    $("edges-layer").replaceChildren();
    $("info-list").replaceChildren();
    $("candidate-count").textContent = "0";
  }

  async function maybeAutoBind(taskId) {
    if (!S.autoConnect || !taskId || S.autoBindAttempted.has(taskId)) return;
    S.autoBindAttempted.add(taskId);
    try {
      const res = await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(taskId)}/host-binding/auto`, {});
      if (res && res.connected) {
        toast(t("binding.toast.autoConnected"));
        await loadBinding();
      } else if (res && res.reason === "TASK_ALREADY_BOUND") {
        toast(t("binding.toast.otherSession"));
        await loadBinding();
      }
    } catch (_) { /* auto-connect is best-effort; task remains usable standalone */ }
  }

  async function selectTask(taskId) {
    window.clearTimeout(S.pollTimer);
    try { closeFocus(); closeResult(); closeModeModal(); closeRootMethodModal(); closeLearningModal(); closeLearningPlanModal(); } catch (_) { /* overlays may not exist yet */ }
    S.atHome = false;
    S.taskId = taskId;
    S.pollFailures = 0;
    S.pollErrorShown = false;
    S.selectedInfo = new Set();
    S.activeQuestion = null;
    S.activeOption = null;
    S.autoCandidatesShown = false;
    S.candidateSetsTaskId = null;
    S.seenCandidateSetIds = new Set();
    S.freshCandidateSetIds = new Set();
    S.resultRequestId = null;
    S.resultArtifacts = [];
    S.resultDetail = null;
    S.resultArtifactId = null;
    S.infoKnownTaskId = null;
    S.knownInfoIds = null;
    $("task-layout").hidden = false;
    for (const id of ["btn-candidates", "btn-mode", "btn-learning", "btn-learning-plan", "btn-binding", "btn-result"]) {
      const el = $(id); if (el) el.hidden = false;
    }
    $("btn-start-opening").hidden = true;
    try { localStorage.setItem("askme.lastTask", taskId); } catch (_) { /* ignore */ }
    history.replaceState(null, "", `#task=${encodeURIComponent(taskId)}`);
    renderTaskList();
    await refreshBundle({ fit: true });
    if (!S.learningStrategies) await loadLearningCatalog();
    syncMethodUiForTaskMode(S.detail && S.detail.task && S.detail.task.task_mode);
    await loadMethodCatalog(taskId);
    await maybeAutoBind(taskId);
    await loadBinding();
    await pollAutoBind();
    await refreshUserLayerEntry();
    window.clearTimeout(S.pollTimer);
    schedulePoll(400);
  }

  // ------------------------------------------------------------- fetching
  async function retryAgentDelivery() {
    if (!S.taskId) return;
    const btn = $("btn-retry-agent");
    if (btn) btn.disabled = true;
    try {
      const res = await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/retry-delivery`, {});
      toast(res && res.requeued ? tn("binding.toast.requeued", res.requeued) : t("binding.toast.wakeRequested"));
      setTimeout(() => refreshBundle(), 600);
    } catch (err) {
      toast(t("binding.toast.retryFailed", { error: tErr(err, "") }));
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  const TRACE_KIND_KEYS = { progress: "trace.kind.progress", thinking: "trace.kind.thinking", assistant: "trace.kind.assistant" };
  const TRACE_VISIBLE_KINDS = new Set(["progress", "thinking", "assistant"]);

  function resetTraceView() {
    const body = $("agent-trace-body");
    if (body) body.replaceChildren();
    S.traceAfter = 0;
    S.traceQuestionId = null;
  }

  function renderTraceEvent(ev) {
    if (!TRACE_VISIBLE_KINDS.has(ev.kind)) return;
    const body = $("agent-trace-body");
    if (!body) return;
    const row = document.createElement("div");
    row.className = "trace-row kind-" + ev.kind;
    const tag = document.createElement("span");
    tag.className = "trace-tag";
    tag.textContent = t(TRACE_KIND_KEYS[ev.kind] || "trace.kind.process");
    const txt = document.createElement("div");
    txt.className = "trace-text";
    renderMathText(txt, ev.content || "");
    row.append(tag, txt);
    body.appendChild(row);
    while (body.children.length > 120) body.removeChild(body.firstChild);
    body.scrollTop = body.scrollHeight;
  }

  async function loadAgentTrace() {
    if (!S.taskId || !S.traceVisible) return;
    const taskId = S.taskId;
    const qid = S.activeQuestion || S.traceQuestionId || "";
    if (!qid) return;
    if (S.traceTaskId !== taskId || S.traceQuestionId !== qid) {
      S.traceTaskId = taskId;
      S.traceQuestionId = qid;
      S.traceAfter = 0;
      const body = $("agent-trace-body");
      if (body) body.replaceChildren();
    }
    try {
      const res = await api("GET", `/api/v1/panel/tasks/${encodeURIComponent(taskId)}/trace?after=${S.traceAfter || 0}&question_id=${encodeURIComponent(qid)}`);
      if (!res || !Array.isArray(res.events)) return;
      for (const ev of res.events) renderTraceEvent(ev);
      if (res.last_id) S.traceAfter = res.last_id;
      const body = $("agent-trace-body");
      if (body && !body.children.length) {
        const empty = document.createElement("div");
        empty.className = "trace-empty";
        empty.textContent = t("trace.empty");
        body.replaceChildren(empty);
      }
    } catch (_) { /* keep panel */ }
  }

  function openAgentTrace() {
    S.traceVisible = true;
    const panel = $("agent-trace-panel");
    if (panel) panel.hidden = false;
    loadAgentTrace();
    if (S.traceTimer) clearInterval(S.traceTimer);
    S.traceTimer = setInterval(loadAgentTrace, 1200);
  }

  function closeAgentTrace() {
    S.traceVisible = false;
    const panel = $("agent-trace-panel");
    if (panel) panel.hidden = true;
    if (S.traceTimer) { clearInterval(S.traceTimer); S.traceTimer = null; }
  }

  async function openInfoDetail(iid) {
    const node = S.graph && S.graph.nodes.find(n => n.type === "InfoNode" && n.data.info_node_id === iid);
    if (!node || !S.taskId) return;
    const backdrop = $("info-detail-backdrop");
    renderMathText($("info-detail-title"), node.label || "");
    const kindLabel = (typeof styleLabel === "function" ? styleLabel(node.data.kind) : node.data.kind) || "";
    $("info-detail-kind").textContent = kindLabel ? t("infoDetail.type", { kind: kindLabel }) : "";
    renderInfoNodeConflicts(node);
    const scope = node.data.scope || "TASK_LOCAL";
    const scopeEl = $("info-detail-scope");
    if (scopeEl) {
      scopeEl.hidden = false;
      scopeEl.textContent = scope === "WORKSPACE_REUSABLE"
        ? t("infoDetail.scopeUser")
        : t("infoDetail.scopeTask");
      scopeEl.className = "info-detail-scope " + (scope === "WORKSPACE_REUSABLE" ? "user-layer" : "task-layer");
    }
    const promoteBtn = $("btn-info-promote");
    if (promoteBtn) {
      const canPromote = scope !== "WORKSPACE_REUSABLE" && ["CAPABILITY","PREFERENCE","CONSTRAINT","VALUE","BELIEF","IDENTITY_STABLE"].includes(String(node.data.kind || ""));
      promoteBtn.hidden = !canPromote;
      promoteBtn.disabled = false;
      promoteBtn.textContent = t("infoDetail.promote");
      promoteBtn.onclick = async () => {
        if (!S.taskId) return;
        promoteBtn.disabled = true;
        try {
          await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/info-nodes/${encodeURIComponent(iid)}/promote`, {});
          node.data.scope = "WORKSPACE_REUSABLE";
          scopeEl.hidden = false;
          scopeEl.textContent = t("infoDetail.scopeUser");
          scopeEl.className = "info-detail-scope user-layer";
          promoteBtn.hidden = true;
          toast(t("infoDetail.savedUserLayer"));
        } catch (err) {
          promoteBtn.disabled = false;
          toast(t("infoDetail.promoteFailed", { error: tErr(err, "") }));
        }
      };
    }
    const sourcesEl = $("info-detail-sources");
    sourcesEl.textContent = t("infoDetail.loadingSource");
    const toggleBtn = $("btn-info-toggle");
    const syncBtn = () => {
      const on = S.selectedInfo.has(iid);
      toggleBtn.textContent = on ? t("infoDetail.toggleOn") : t("infoDetail.toggleOff");
      toggleBtn.className = on ? "" : "primary";
    };
    syncBtn();
    toggleBtn.onclick = async () => {
      await toggleInfo(iid);
      syncBtn();
    };
    backdrop.hidden = false;
    try {
      const res = await api("GET", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/info-nodes/${encodeURIComponent(iid)}/source`);
      sourcesEl.replaceChildren();
      const sources = (res && res.sources) || [];
      if (!sources.length) {
        const p = document.createElement("div");
        p.className = "muted small";
        p.textContent = t("infoDetail.noSource");
        sourcesEl.appendChild(p);
        return;
      }
      for (const src of sources) {
        const block = document.createElement("div");
        block.className = "info-source-block";
        const q = document.createElement("div");
        q.className = "info-source-q";
        renderMathText(q, t("infoDetail.sourceQuestion", { text: src.question_text || "" }));
        const a = document.createElement("div");
        a.className = "info-source-a";
        const raw = String(src.raw_text || "").trim();
        renderMathText(a, raw || t("infoDetail.nonAnswerOption", { kind: src.exit_kind || "" }));
        block.append(q, a);
        sourcesEl.appendChild(block);
      }
    } catch (err) {
      sourcesEl.textContent = t("infoDetail.loadSourceFailed", { error: tErr(err, "") });
    }
  }

  async function refreshUserLayerEntry() {
    const btn = $("btn-user-layer");
    if (!btn) return;
    const ws = (S.detail && S.detail.task && S.detail.task.workspace_id) || "";
    if (!ws) { btn.hidden = true; return; }
    try {
      const res = await api("GET", `/api/v1/panel/workspaces/${encodeURIComponent(ws)}/reusable-info`);
      const items = (res && res.items) || [];
      btn.hidden = !items.length;
    } catch (_) { btn.hidden = true; }
  }

  async function openUserLayer() {
    const backdrop = $("user-layer-backdrop");
    const list = $("user-layer-list");
    if (!backdrop || !list) return;
    backdrop.hidden = false;
    list.textContent = t("userLayer.loading");
    const ws = (S.detail && S.detail.task && S.detail.task.workspace_id) || "";
    if (!ws) { list.textContent = t("userLayer.missingWorkspace"); return; }
    try {
      const res = await api("GET", `/api/v1/panel/workspaces/${encodeURIComponent(ws)}/reusable-info`);
      const items = (res && res.items) || [];
      list.replaceChildren();
      if (!items.length) {
        const empty = document.createElement("div");
        empty.className = "muted small";
        empty.textContent = t("userLayer.empty");
        list.appendChild(empty);
        return;
      }
      const currentIds = new Set((S.graph && S.graph.nodes || []).filter(n => n.type === "InfoNode").map(n => n.data.info_node_id));
      for (const item of items) {
        const row = document.createElement("div");
        row.className = "user-layer-item";
        const head = document.createElement("div");
        head.className = "user-layer-item-head";
        const kind = document.createElement("span");
        kind.className = "user-layer-kind";
        kind.textContent = (typeof styleLabel === "function" ? styleLabel(item.kind) : item.kind) || t("info.kind.generic");
        const origin = document.createElement("span");
        origin.className = "user-layer-origin";
        renderMathText(origin, item.origin_question ? t("userLayer.from", { question: item.origin_question }) : "");
        head.append(kind, origin);
        const body = document.createElement("div");
        body.className = "user-layer-content";
        renderMathText(body, item.content || "");
        const addBtn = document.createElement("button");
        addBtn.type = "button";
        const already = currentIds.has(item.info_node_id);
        addBtn.textContent = already ? t("userLayer.inCurrentTask") : t("userLayer.addCurrentTask");
        addBtn.disabled = already;
        addBtn.onclick = async () => {
          if (!S.taskId) return;
          addBtn.disabled = true;
          try {
            await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/info-references`, { info_node_id: item.info_node_id });
            toast(t("userLayer.addedToast"));
            backdrop.hidden = true;
            await refreshBundle();
          } catch (err) {
            addBtn.disabled = false;
            toast(t("userLayer.addFailed", { error: tErr(err, "") }));
          }
        };
        row.append(head, body, addBtn);
        list.appendChild(row);
      }
    } catch (err) {
      list.textContent = t("userLayer.loadFailed", { error: tErr(err, "") });
    }
  }

  async function refreshAgentStatus() {
    const el = $("agent-context-line");
    if (!el) return;
    if (!S.taskId) { el.hidden = true; return; }
    try {
      const st = await api("GET", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/agent-status`);
      const parts = [];
      if (st.model) {
        parts.push(st.provider
          ? t("agentStatus.modelWithProvider", { model: st.model, provider: st.provider })
          : t("agentStatus.model", { model: st.model }));
      }
      if (st.thinking) parts.push(t("agentStatus.thinking", { level: st.thinking }));
      if (st.session_id) {
        parts.push(t("agentStatus.chat", { id: String(st.session_id).replace(/^local-/, "").slice(0, 10) }));
      }
      if (!parts.length) { el.hidden = true; return; }
      el.textContent = t("agentStatus.current", { parts: parts.join(" · ") });
      el.title = t("agentStatus.tooltip", {
        session: st.session_id || "",
        model: st.model || t("agentStatus.notReported"),
        thinking: st.thinking || t("agentStatus.notReported"),
      });
      el.hidden = false;
    } catch (_) { el.hidden = true; }
  }

  async function refreshBundle(opts = {}) {
    if (!S.taskId) return;
    refreshAgentStatus();
    if (S.traceVisible) loadAgentTrace();
    const taskId = S.taskId;
    const seq = ++S.refreshSeq;
    S.refreshing = true;
    const base = "/api/v1/panel/tasks/" + encodeURIComponent(taskId);
    try {
      const [detail, graph, branchInfo] = await Promise.all([
        api("GET", base), api("GET", base + "/graph"), api("GET", base + "/branches"),
      ]);
      if (seq !== S.refreshSeq || S.taskId !== taskId) return;
      S.detail = detail;
      S.graph = graph;
      S.branchInfo = branchInfo;
      const openSetIds = openCandidateSets().map(g => g.set.candidate_set_id);
      if (S.candidateSetsTaskId !== taskId) {
        S.candidateSetsTaskId = taskId;
        S.seenCandidateSetIds = new Set(openSetIds);
        S.freshCandidateSetIds = new Set();
      } else {
        for (const id of openSetIds) {
          if (!S.seenCandidateSetIds.has(id)) {
            S.seenCandidateSetIds.add(id);
            S.freshCandidateSetIds.add(id);
          }
        }
      }
      const infoNodes = graph.nodes.filter(n => n.type === "InfoNode");
      const infoIds = infoNodes.map(n => n.ref_id);
      const infoVisible = new Map(infoNodes.map(n => [n.ref_id, (n.data || {}).context_visible !== false]));
      const infoIid = new Map(infoNodes.map(n => [n.ref_id, (n.data || {}).info_node_id || n.ref_id]));
      if (S.infoKnownTaskId !== taskId) {
        S.infoKnownTaskId = taskId;
        S.knownInfoIds = new Set(infoIds);
        S.selectedInfo = new Set(infoIds.filter(id => infoVisible.get(id) !== false).map(id => infoIid.get(id)));
      } else {
        const fresh = infoIds.filter(id => S.knownInfoIds && !S.knownInfoIds.has(id));
        if (fresh.length) {
          fresh.forEach(id => S.knownInfoIds.add(id));
          // New info nodes are selected for later analysis by default.
          fresh.forEach(id => { if (infoVisible.get(id) !== false) S.selectedInfo.add(infoIid.get(id)); });
        }
      }
      S.pollFailures = 0;
      if (S.pollErrorShown) {
        S.pollErrorShown = false;
        toast(t("notice.reconnected"));
      }
      // Avoid rebuilding DOM/graph on every poll when nothing changed: keeps focus,
      // list scroll position and user zoom/pan stable.
      const fingerprint = JSON.stringify([
        taskId, detail.task && detail.task.revision, detail.task && detail.task.status,
        detail.task && detail.task.opening_request && detail.task.opening_request.status,
        detail.task && detail.task.opening_request && detail.task.opening_request.host_started_at,
        detail.interview_mode, graph.graph_revision, graph.nodes, graph.edges, branchInfo,
      ]);
      syncMethodUiForTaskMode(detail.task && detail.task.task_mode);
      if (opts.fit === true || fingerprint !== S.renderFingerprint) {
        S.renderFingerprint = fingerprint;
        try {
          renderAll(opts);
          S.renderErrorShown = false;
        } catch (renderErr) {
          // A UI render bug is not a backend outage; keep it out of the reconnect toast.
          console.error("[AskMe] renderAll failed", renderErr);
          window.__askmeLastError = {
            message: renderErr && renderErr.message, stack: renderErr && String(renderErr.stack || "").split("\n").slice(0, 4).join(" | "),
            at: Date.now(), taskId, kind: "render",
          };
          S.renderFingerprint = null;
          if (!S.renderErrorShown) {
            S.renderErrorShown = true;
            toast(t("error.renderRetry"));
          }
        }
      }
    } catch (err) {
      window.__askmeLastError = {
        message: err && err.message, name: err && err.name, code: err && err.code,
        status: err && err.status, stack: err && String(err.stack || "").split("\n").slice(0, 4).join(" | "),
        at: Date.now(), taskId,
      };
      if (seq !== S.refreshSeq || S.taskId !== taskId) return;
      if (err.code === "UNAUTHORIZED") return;
      if (err.status === 404 || err.code === "TASK_NOT_FOUND") {
        S.pollFailures += 1;
        if (!S.pollErrorShown) {
          S.pollErrorShown = true;
          toast(t("error.taskUnavailable"));
          try { await loadTasks(); } catch (_) { /* keep cached list */ }
        }
        return;
      }
      S.pollFailures += 1;
      // A single transient miss should not flash a reconnect toast; wait for 2 in a row.
      if (S.pollFailures >= 2 && !S.pollErrorShown) {
        S.pollErrorShown = true;
        toast(t("error.connectionLost"));
      }
    } finally {
      if (seq === S.refreshSeq) S.refreshing = false;
    }
  }

  function nextPollDelay(baseMs = 2600) {
    const backoff = Math.min(S.pollFailures, 3);
    return Math.min(baseMs * Math.pow(2, backoff), 12000);
  }

  function schedulePoll(delay) {
    window.clearTimeout(S.pollTimer);
    S.pollTimer = window.setTimeout(async () => {
      try {
        if (!document.hidden) {
          await refreshPanelMode();
          if (S.panelModeFailures >= 2) {
            // Daemon stopped; keep the lock screen, skip noisy read polling.
          } else if (S.taskId && !S.refreshing) {
            await pollAutoBind();
            await refreshBundle();
            maybeAutoActivateCandidates();
            if (S.resultOpen) await refreshResultModal(true);
            if (S.bindingOpen) await loadBinding();
          } else if (!S.taskId && S.atHome) {
            try { await loadTasks(); } catch (_) { /* keep home */ }
          }
        }
      } finally {
        schedulePoll(nextPollDelay(2600));
      }
    }, Math.max(0, delay));
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && (S.taskId || S.atHome)) {
      schedulePoll(80);
    }
  });

  function branchLabel(branchId) {
    if (!branchId) return t("branch.ungrouped");
    const b = (S.graph && S.graph.branches || []).find(x => x.branch_id === branchId);
    if (b && b.angle_tag && b.angle_tag !== "GENERAL") return b.angle_tag;
    if (S.graph) {
      const q = S.graph.nodes.find(n => n.type === "Question" && n.data.branch_id === branchId && n.data.angle_tag);
      if (q) return q.data.angle_tag;
    }
    if (!b) return t("branch.fallback");
    return b.label || t("branch.fallback");
  }

  function renderAll(opts = {}) {
    const task = S.detail.task;
    const graph = S.graph;
    renderMathText($("task-title"), task.head_question);
    const bcount = (graph.branches || []).length;
    const qCount = graph.nodes.filter(n => n.type === "Question").length;
    const infoCount = graph.nodes.filter(n => n.type === "InfoNode").length;
    const activeCount = graph.nodes.filter(n => n.type === "Question" && n.data.status === "ACTIVE").length;
    const compat = (S.branchInfo && S.branchInfo.compat_mode) || task.compat_mode || "NORMAL";
    const mode = S.detail.interview_mode || "brainstorm";
    const taskMode = task.task_mode === "coach" ? "coach" : "handoff";
    const taskModeName = taskModeLabel(taskMode);
    const resultBtn = $("btn-result");
    if (resultBtn) resultBtn.textContent = t("result.action." + taskMode);
    const opening = S.detail && S.detail.task && S.detail.task.opening_request;
    const openingBusy = !!(opening && ["OPEN", "CLAIMED", "DELIVERED", "RETRYABLE"].includes(opening.status));
    let emptyMeta = rootMethod() ? t("empty.meta.methodSet") : t("empty.meta.methodUnset");
    if (openingBusy) {
      emptyMeta = opening.status === "DELIVERED" ? t("empty.meta.generating") : t("empty.meta.waiting");
    } else if (opening && opening.status === "NEEDS_ATTENTION") {
      emptyMeta = t("empty.meta.interrupted");
    }
    let metaText = qCount === 0
      ? t("task.meta.empty", { mode: taskModeName, status: task.status, hint: emptyMeta })
      : t("task.meta.summary", {
          mode: taskModeName,
          status: task.status,
          branches: tn("task.meta.directions", bcount),
          active: tn("task.meta.awaiting", activeCount),
          questions: tn("task.meta.questions", qCount),
          info: tn("task.meta.infoCount", infoCount),
          interview: t("task.meta.interviewMode." + (mode === "deliberation" ? "deliberation" : "brainstorm")),
        });
    if (taskMode === "coach") {
      const mastered = graph.nodes.filter(n => n.type === "InfoNode" && n.data.kind === "CAPABILITY").length;
      const gaps = graph.nodes.filter(n => n.type === "InfoNode" && n.data.kind === "UNKNOWN").length;
      metaText += t("task.meta.coachStats", {
        mastered: tn("task.meta.coachMastered", mastered),
        gaps: tn("task.meta.coachGaps", gaps),
      });
    }
    if (compat === "LEGACY_READ_ONLY") metaText += t("task.meta.compat");
    $("task-meta").textContent = metaText;
    $("btn-mode").textContent = t("topbar.mode", { mode: modeLabel(mode) });
    renderLearningButton();
    $("compat-banner").hidden = compat !== "LEGACY_READ_ONLY";
    renderTaskList();
    renderGraph(opts);
    renderInfoShelf();
    renderQuestionShelf();
    updateStartButton();
    updateCandidateButton();
    updateBindingButton();
    if (S.activeQuestion && !$("focus-backdrop").hidden) updateFocusMeta();
    maybeAutoActivateCandidates();
  }

  function maybeAutoActivateCandidates() {
    if (!S.graph || !S.taskId || S.autoSelecting.size) return;
    const groups = openCandidateSets();
    if (!groups.length) return;
    const group = groups[0];
    const setId = group.set.candidate_set_id;
    if (!setId || S.autoSelecting.has(setId)) return;
    const allIds = (group.candidates || []).map(c => c.candidate_id).filter(Boolean);
    if (!allIds.length) return;
    const openCount = S.graph.nodes.filter(n => n.type === "Question"
      && (n.data.status === "ACTIVE" || n.data.status === "QUEUED")).length;
    const slots = Math.max(0, 6 - openCount);
    if (!slots) return;
    const ids = allIds.slice(0, slots);
    S.autoSelecting.add(setId);
    api("POST", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/select`, {
      candidate_set_id: setId, candidate_ids: ids,
      expected_revision: S.detail.task.revision,
    }).then(async () => {
      toast(ids.length > 1 ? tn("task.toast.autoExpanded", ids.length) : t("task.toast.expanded"));
      await refreshBundle({ fit: true });
    }).catch(async (err) => {
      const msg = String((err && (err.code || err.message)) || "");
      if (msg.includes("STALE_REVISION")) {
        await refreshBundle({ fit: false });
      } else {
        toast(t("task.error.expandFailed", { error: tErr(err, "common.tryLater") }));
      }
    }).finally(() => S.autoSelecting.delete(setId));
  }

  // --------------------------------------------------------- candidate data
  function openCandidateSets() {
    if (!S.graph) return [];
    const sets = S.graph.nodes.filter(n => n.type === "CandidateSet"
      && ["PROPOSED", "PARTIALLY_SELECTED", "DEFERRED"].includes(n.data.status));
    const cands = S.graph.nodes.filter(n => n.type === "QuestionCandidate");
    const out = [];
    for (const set of sets) {
      const items = cands.filter(c => c.data.candidate_set_id === set.ref_id
        && ["PROPOSED", "DEFERRED"].includes(c.data.status) && !c.data.created_question_id);
      if (items.length) out.push({ set: set.data, candidates: items.map(c => c.data) });
    }
    return out;
  }

  function updateStartButton() {
    const btn = $("btn-start-opening");
    if (!btn) return;
    const hasQuestions = !!(S.graph && S.graph.nodes.some(n => n.type === "Question" || n.type === "QuestionCandidate"));
    const method = rootMethod();
    const opening = S.detail && S.detail.task && S.detail.task.opening_request;
    const busy = !!(opening && ["OPEN", "CLAIMED", "DELIVERED", "RETRYABLE"].includes(opening.status));
    const failed = !!(opening && opening.status === "NEEDS_ATTENTION" && !hasQuestions);
    const show = !!(S.taskId && S.graph && !hasQuestions && !S.atHome);
    btn.hidden = !show;
    if (!show) return;
    if (busy) {
      btn.disabled = true;
      btn.textContent = opening.status === "DELIVERED" ? t("topbar.start.generating") : t("topbar.start.waiting");
      btn.title = t("topbar.start.queuedTitle");
      return;
    }
    btn.textContent = failed ? t("topbar.start.retry") : t("topbar.startAsking");
    btn.disabled = !method;
    btn.title = method
      ? (failed ? t("topbar.start.titleRetry") : t("topbar.start.titleReady"))
      : t("topbar.start.titleNeedMethod");
  }

  function updateCandidateButton() {
    // Directions are auto-activated into graph questions; manual selection drawer is retired.
    const btn = $("btn-candidates");
    if (btn) btn.hidden = true;
    const count = $("candidate-count");
    if (count) count.textContent = "0";
  }

  // ------------------------------------------------------------ graph SVG
  let currentBounds = { x: 0, y: 0, w: 1400, h: 900 };
  let baseBounds = { x: 0, y: 0, w: 1400, h: 900 };
  let graphView = null;
  let nodesLayerRef = null;
  const graphGeometry = { edges: [], bases: new Map() };
  let lastGraphStructureKey = null;
  let lastGraphFingerprint = null;
  const MAX_GRAPH_INFOS = 6;
  const NODE_GAP = 28;

  const { infoStyle, svgEl, textUnits, wrapByUnits, thinkElapsedSeconds, formatDuration,
          measureNode, addTextBlock, addNodeTitle, relaxCollisions } =
    window.AskMeGraphCore.attach({ escapeText, HAS_MATH_RE, measureMathHeight, renderMathText });

  function hideSpotlight() {
    const layer = $("spotlight-layer");
    if (layer) layer.setAttribute("hidden", "");
  }

  function showSpotlight(id) {
    const layer = $("spotlight-layer");
    const holes = $("spotlight-holes");
    if (!layer || !holes) return;
    holes.replaceChildren();
    const focusIds = new Set([id]);
    const activeEdges = new Set();
    for (const e of graphGeometry.edges) {
      if (e.from === id) { focusIds.add(e.to); activeEdges.add(e.from + "->" + e.to); }
      else if (e.to === id) { focusIds.add(e.from); activeEdges.add(e.from + "->" + e.to); }
    }
    const nodeEls = new Map();
    nodesLayerRef.querySelectorAll(".gnode").forEach(el => nodeEls.set(el.dataset.nodeId, el));
    for (const nid of focusIds) {
      const nodeEl = nodeEls.get(nid);
      const card = nodeEl && nodeEl.querySelector(".card");
      if (card) {
        // Cut the exact node card shape so the dark mask hugs its edge (no padding gap).
        if (card.tagName.toLowerCase() === "path") {
          holes.appendChild(svgEl("path", {
            d: card.getAttribute("d"),
            fill: "#000000", stroke: "#000000", "stroke-width": "2",
            "stroke-linejoin": "round",
          }));
        } else {
          holes.appendChild(svgEl("rect", {
            x: card.getAttribute("x"), y: card.getAttribute("y"),
            width: card.getAttribute("width"), height: card.getAttribute("height"),
            rx: card.getAttribute("rx") || "0",
            fill: "#000000", stroke: "#000000", "stroke-width": "2",
          }));
        }
        continue;
      }
      const base = graphGeometry.bases.get(nid);
      if (!base) continue;
      holes.appendChild(svgEl("rect", {
        x: base.x - base.w / 2, y: base.y - base.h / 2,
        width: base.w, height: base.h, rx: 16, fill: "#000000",
      }));
    }
    for (const e of graphGeometry.edges) {
      if (!activeEdges.has(e.from + "->" + e.to)) continue;
      const d = `M ${e.a.x.toFixed(1)} ${e.a.y.toFixed(1)} L ${e.b.x.toFixed(1)} ${e.b.y.toFixed(1)}`;
      holes.appendChild(svgEl("path", {
        d, fill: "none", stroke: "#000000", "stroke-width": "18",
        "stroke-linecap": "round", "stroke-linejoin": "round",
      }));
    }
    layer.removeAttribute("hidden");
  }

  function hideWhyTip() {
    const tip = $("node-why-tip");
    if (tip) tip.hidden = true;
  }

  function showWhyTip(id) {
    const tip = $("node-why-tip");
    if (!tip || !S.graph) return;
    const node = S.graph.nodes.find(n => n.id === id);
    if (!node || node.type !== "Question") { hideWhyTip(); return; }
    const why = node.data.why_asked || {};
    if (!why.purpose && !why.wanted_info && !why.helps_with) { hideWhyTip(); return; }
    tip.replaceChildren();
    const head = document.createElement("div");
    head.className = "why-title";
    head.textContent = t("why.title");
    tip.appendChild(head);
    const addRow = (label, value) => {
      if (!value) return;
      const row = document.createElement("div");
      row.className = "why-row";
      const b = document.createElement("b");
      b.textContent = label;
      const span = document.createElement("span");
      span.textContent = value;
      row.append(b, span);
      tip.appendChild(row);
    };
    addRow(t("why.purpose"), why.purpose);
    addRow(t("why.wantedInfo"), why.wanted_info);
    addRow(t("why.helpsWith"), why.helps_with);
    tip.hidden = false;
    let el = null;
    document.querySelectorAll("#nodes-layer .gnode").forEach(g => { if (g.dataset.nodeId === id) el = g; });
    const rect = el ? el.getBoundingClientRect() : null;
    const tw = tip.offsetWidth || 300, th = tip.offsetHeight || 100;
    let left = rect ? rect.right + 14 : 24;
    if (left + tw > window.innerWidth - 12) left = rect ? rect.left - tw - 14 : window.innerWidth - tw - 12;
    left = Math.max(12, left);
    let top = rect ? rect.top + rect.height / 2 - th / 2 : 80;
    top = Math.max(12, Math.min(window.innerHeight - th - 12, top));
    tip.style.left = `${left}px`;
    tip.style.top = `${top}px`;
  }

  function attachGraphHover(nodesLayer, edgesLayer) {
    const svg = $("graph-svg");
    if (!svg) return;
    const clear = (evt) => {
      svg.classList.remove("has-hover");
      nodesLayer.querySelectorAll(".gnode").forEach(el => el.classList.remove("hovered", "neighbor"));
      edgesLayer.querySelectorAll(".edge").forEach(el => el.classList.remove("active"));
      hideWhyTip();
      hideSpotlight();
    };
    const focus = (id) => {
      if (!id) { clear(); return; }
      const neighbors = new Set();
      const activeEdges = new Set();
      for (const el of edgesLayer.querySelectorAll(".edge")) {
        const from = el.dataset.from, to = el.dataset.to;
        if (from === id) { neighbors.add(to); activeEdges.add(from + "->" + to); }
        else if (to === id) { neighbors.add(from); activeEdges.add(from + "->" + to); }
      }
      svg.classList.add("has-hover");
      nodesLayer.querySelectorAll(".gnode").forEach(el => {
        const gid = el.dataset.nodeId;
        el.classList.toggle("hovered", gid === id);
        el.classList.toggle("neighbor", gid !== id && neighbors.has(gid));
      });
      edgesLayer.querySelectorAll(".edge").forEach(el => {
        el.classList.toggle("active", activeEdges.has(el.dataset.from + "->" + el.dataset.to));
      });
      showSpotlight(id);
      showWhyTip(id);
    };
    nodesLayer.querySelectorAll(".gnode").forEach(g => {
      const id = g.dataset.nodeId;
      g.addEventListener("mouseenter", () => focus(id));
      g.addEventListener("mouseleave", (ev) => clear(ev));
      g.addEventListener("focus", () => focus(id));
      g.addEventListener("blur", () => clear());
    });
  }

  function renderGraph(opts = {}) {
    const svg = $("graph-svg");
    if (!S.graph) return;
    const nodes = S.graph.nodes;
    const root = nodes.find(n => n.type === "TaskRoot");
    const questions = nodes.filter(n => n.type === "Question");
    const allInfos = nodes.filter(n => n.type === "InfoNode");
    const infosById = new Map(allInfos.map(n => [n.id, n]));
    const questionsById = new Map(questions.map(n => [n.id, n]));
    const questionsByRef = new Map(questions.map(n => [n.ref_id, n]));
    const answers = nodes.filter(n => n.type === "Answer");
    const analyses = nodes.filter(n => n.type === "Analysis");
    const answersById = new Map(answers.map(n => [n.id, n]));
    const analysesById = new Map(analyses.map(n => [n.id, n]));
    const candidatesById = new Map(nodes.filter(n => n.type === "QuestionCandidate").map(n => [n.id, n]));

    const sizes = new Map();
    if (root) sizes.set(root.id, measureNode(root));
    questions.forEach(q => sizes.set(q.id, measureNode(q)));
    allInfos.forEach(info => sizes.set(info.id, measureNode(info)));

    // ---- derive the conversation tree: root -> questions -> info nodes -> follow-up questions ----
    function latestAnswerForQuestion(q) {
      if (!q) return null;
      const preferredAns = q.data.latest_answer_id ? answersById.get("answer:" + q.data.latest_answer_id) : null;
      if (preferredAns) return preferredAns;
      const list = answers.filter(a => a.data.question_id === q.ref_id)
        .sort((a, b) => String(a.data.answered_at || "").localeCompare(String(b.data.answered_at || "")));
      return list.length ? list[list.length - 1] : null;
    }

    const infosByQuestion = new Map();
    const analysisByQuestion = new Map();
    for (const q of questions) {
      const ans = latestAnswerForQuestion(q);
      let infoList = [];
      let ana = null;
      if (ans) {
        const anaId = ans.data.latest_analysis_id;
        ana = (anaId && analysesById.get("analysis:" + anaId))
          || analyses.filter(a => a.data.answer_id === ans.ref_id)
            .sort((a, b) => String(a.data.created_at || "").localeCompare(String(b.data.created_at || ""))).pop();
        const ids = (ana && ana.data.produced_info_node_ids) || [];
        infoList = ids.map(id => infosById.get("info_node:" + id) || infosById.get(id)).filter(Boolean);
      }
      analysisByQuestion.set(q.id, ana);
      infosByQuestion.set(q.id, infoList);
    }

    // Transient "thinking" nodes: show real analysis progress from the analysis + work item row.
    function describeThink(ana) {
      const d = ana.data || {};
      const wi = d.work_item || {};
      const wst = wi.status || null;
      const made = {
        phase: "queued", tagKey: "think.tag.queued", titleKey: "think.title.queued",
        since: wi.created_at || d.created_at, elapsedLabelKey: "think.elapsed.waiting", detailKey: "think.detail.queued",
      };
      if (d.status === "FAILED") {
        return { ...made, phase: "failed", tagKey: "think.tag.failed", titleKey: "think.title.failed", since: wi.updated_at || d.created_at, detailKey: "think.detail.failed" };
      }
      if (wst === "CLAIMED") {
        return { ...made, phase: "claimed", tagKey: "think.tag.claimed", titleKey: "think.title.claimed", since: wi.claimed_at || wi.created_at || d.created_at, elapsedLabelKey: "think.elapsed.claimed", detailKey: "think.detail.claimed" };
      }
      if (wst === "DELIVERED") {
        if (wi.host_started_at) {
          return { ...made, phase: "thinking", tagKey: "think.tag.thinking", titleKey: "think.title.thinking", since: wi.host_started_at, elapsedLabelKey: "think.elapsed.thinking", detailKey: "think.detail.thinking" };
        }
        return { ...made, phase: "delivered", tagKey: "think.tag.delivered", titleKey: "think.title.delivered", since: wi.delivered_at || wi.created_at || d.created_at, elapsedLabelKey: "think.elapsed.delivered", detailKey: "think.detail.delivered" };
      }
      if (wst === "RETRYABLE") {
        return { ...made, phase: "retry", tagKey: "think.tag.retry", titleKey: "think.title.retry", since: wi.updated_at || wi.created_at || d.created_at, detailKey: "think.detail.retry" };
      }
      if (wst === "NEEDS_ATTENTION") {
        return { ...made, phase: "attention", tagKey: "think.tag.attention", titleKey: "think.title.attention", since: wi.updated_at || wi.created_at || d.created_at, detailKey: "think.detail.attention" };
      }
      if (wst === "COMPLETED") {
        return { ...made, phase: "committing", tagKey: "think.tag.committing", titleKey: "think.title.committing", since: wi.completed_at || d.created_at, elapsedLabelKey: "think.elapsed.committing", detailKey: "think.detail.committing" };
      }
      return made;
    }
    const thinkNodes = [];
    for (const q of questions) {
      const ana = analysisByQuestion.get(q.id);
      if (!ana || !["PENDING", "FAILED"].includes(ana.data.status)) continue;
      const info = describeThink(ana);
      thinkNodes.push({
        id: "think:" + ana.ref_id, type: "Think", ref_id: ana.ref_id,
        label: t(info.titleKey), subtitle: t(info.tagKey),
        data: {
          ...info, analysis_id: ana.ref_id, question_id: q.ref_id,
          analysis_status: ana.data.status,
          elapsed: formatDuration(thinkElapsedSeconds(info.since)),
        },
      });
    }
    thinkNodes.forEach(t => sizes.set(t.id, measureNode(t)));

    const children = new Map();
    const ensureChildren = (id) => { if (!children.has(id)) children.set(id, []); return children.get(id); };
    const attach = (parentId, childId) => {
      if (!parentId || parentId === childId) return;
      const list = ensureChildren(parentId);
      if (!list.includes(childId)) list.push(childId);
    };
    const parentOf = new Map();

    if (root) ensureChildren(root.id);
    const rootQuestions = questions.filter(q => !q.data.parent_question_id || !questionsByRef.has(q.data.parent_question_id))
      .sort((a, b) => String(a.data.created_at || "").localeCompare(String(b.data.created_at || "")));
    rootQuestions.forEach(q => { if (root) { attach(root.id, q.id); parentOf.set(q.id, root.id); } });

    // attach info nodes to their producing question (root connects ONLY to first-wave questions)
    const infoQuestion = new Map();
    for (const q of questions) {
      for (const info of infosByQuestion.get(q.id) || []) {
        if (!infoQuestion.has(info.id)) infoQuestion.set(info.id, q.id);
      }
    }
    const answerQuestion = new Map(answers.map(a => [a.ref_id, a.data.question_id]));
    for (const info of allInfos) {
      if (infoQuestion.has(info.id)) continue;
      for (const ref of (info.data.source_refs || [])) {
        const rid = String(ref || "");
        if (rid.startsWith("answer:")) {
          const qid = answerQuestion.get(rid.slice("answer:".length));
          const qg = qid ? "question:" + qid : null;
          if (qg && questionsById.has(qg)) { infoQuestion.set(info.id, qg); break; }
        }
      }
    }
    for (const info of allInfos) {
      if (!infoQuestion.has(info.id)) {
        const fallbackQ = rootQuestions[0] ? rootQuestions[0].id : (questions[0] ? questions[0].id : null);
        if (fallbackQ) infoQuestion.set(info.id, fallbackQ);
      }
    }
    for (const [iid, qg] of infoQuestion.entries()) {
      if (!parentOf.has(iid)) { attach(qg, iid); parentOf.set(iid, qg); }
    }

    // transient thinking nodes hang off their source question
    for (const t of thinkNodes) {
      const qg = "question:" + t.data.question_id;
      if (questionsById.has(qg)) { attach(qg, t.id); parentOf.set(t.id, qg); }
    }

    // attach follow-up questions directly to the answered question node (question is the hub;
    // InfoNode stays a leaf side branch so the graph stays readable).
    const childQuestionsByParent = new Map();
    questions.forEach(q => {
      const pid = q.data.parent_question_id;
      if (pid && questionsByRef.has(pid)) {
        if (!childQuestionsByParent.has(pid)) childQuestionsByParent.set(pid, []);
        childQuestionsByParent.get(pid).push(q);
      }
    });
    for (const [pid, kids] of childQuestionsByParent.entries()) {
      kids.sort((a, b) => String(a.data.created_at || "").localeCompare(String(b.data.created_at || "")));
      const parentGraphId = "question:" + pid;
      kids.forEach(kid => {
        if (!parentOf.has(kid.id)) { attach(parentGraphId, kid.id); parentOf.set(kid.id, parentGraphId); }
      });
    }

    // root may only connect to first-wave questions; never attach InfoNodes to the root
    if (root) {
      for (const q of questions) {
        if (!parentOf.has(q.id)) { attach(root.id, q.id); parentOf.set(q.id, root.id); }
      }
    }

    // ---- root-centered radial tree layout ----
    // Root stays at (0,0). Every other node sits on a ray from the root; subtree
    // weights divide the full circle into angular sectors, so each update fans
    // out from the root in all directions instead of packing below it.
    const positions = new Map();
    const rootId = root ? root.id : null;
    const GAP_R = 84;
    const GAP_X = 30, GAP_Y = 26;
    const TAU = Math.PI * 2;
    const sizeOf = (id) => sizes.get(id) || { w: 260, h: 80 };
    const kindOf = (id) => id === rootId ? "root"
      : (String(id).startsWith("question:") ? "question" : (String(id).startsWith("think:") ? "think" : "info"));
    const extentAt = (sz, angle) => (Math.abs(Math.cos(angle)) * sz.w + Math.abs(Math.sin(angle)) * sz.h) / 2;

    const layoutIds = [root, ...questions, ...allInfos, ...thinkNodes].filter(Boolean)
      .map(n => n.id).filter(id => sizes.has(id));
    const layoutSet = new Set(layoutIds);
    // Defensive: attach any orphan node to the root so nothing is left unplaced.
    if (rootId) {
      for (const id of layoutIds) {
        if (id === rootId) continue;
        if (!parentOf.has(id)) { attach(rootId, id); parentOf.set(id, rootId); }
      }
    }
    const weightCache = new Map();
    function subtreeWeight(id, visiting = new Set()) {
      if (weightCache.has(id)) return weightCache.get(id);
      if (visiting.has(id)) return 1;
      visiting.add(id);
      const kids = childrenOf(id);
      let w = kids.length ? 0 : 1;
      for (const k of kids) w += subtreeWeight(k, visiting);
      visiting.delete(id);
      const out = Math.max(1, w);
      weightCache.set(id, out);
      return out;
    }
    function childrenOf(id) {
      return (children.get(id) || []).filter(k => layoutSet.has(k) && k !== id);
    }
    function placeRadial(id, depth, parentRadius, angle, span, parentId) {
      const sz = sizeOf(id);
      const szParent = parentId ? sizeOf(parentId) : null;
      let radius;
      if (!parentId || parentId === rootId) {
        const rootExt = parentId ? extentAt(sizeOf(parentId), angle) : 0;
        radius = rootExt + GAP_R + extentAt(sz, angle);
      } else {
        radius = parentRadius + extentAt(szParent, angle) + GAP_R + extentAt(sz, angle);
      }
      positions.set(id, {
        x: Math.cos(angle) * radius, y: Math.sin(angle) * radius,
        kind: kindOf(id), outward: { x: Math.cos(angle), y: Math.sin(angle) },
        depth, angle, radius,
      });
      const kids = childrenOf(id);
      if (!kids.length) return;
      // Deeper fans never wrap more than ~215° around a parent; this keeps every
      // descendant visually outward from the root even when a root branch is alone.
      const fan = Math.min(span, Math.PI * 1.2);
      if (kids.length === 1) {
        placeRadial(kids[0], depth + 1, radius, angle, fan, id);
        return;
      }
      const totalW = kids.reduce((sum, k) => sum + subtreeWeight(k), 0);
      let cursor = angle - fan / 2;
      for (const kid of kids) {
        const w = subtreeWeight(kid);
        const kidSpan = fan * (w / totalW);
        const kidAngle = cursor + kidSpan / 2;
        placeRadial(kid, depth + 1, radius, kidAngle, kidSpan, id);
        cursor += kidSpan;
      }
    }

    if (rootId) {
      positions.set(rootId, { x: 0, y: 0, kind: "root", outward: { x: 0, y: 1 }, depth: 0, angle: 0, radius: 0 });
      const rootKids = childrenOf(rootId);
      if (rootKids.length) {
        const totalW = rootKids.reduce((sum, k) => sum + subtreeWeight(k), 0);
        // Start at the top (-90°) and allocate sectors clockwise around 360°.
        let cursor = -Math.PI / 2;
        for (const kid of rootKids) {
          const w = subtreeWeight(kid);
          const kidSpan = TAU * (w / totalW);
          const kidAngle = cursor + kidSpan / 2;
          placeRadial(kid, 1, 0, kidAngle, kidSpan, rootId);
          cursor += kidSpan;
        }
      }
    } else {
      const roots = layoutIds.slice();
      const totalW = Math.max(1, roots.reduce((sum, id) => sum + subtreeWeight(id), 0));
      let cursor = -Math.PI / 2;
      for (const id of roots) {
        if (positions.has(id)) continue;
        const w = subtreeWeight(id);
        const span = TAU * (w / totalW);
        placeRadial(id, 1, 0, cursor + span / 2, span, null);
        cursor += span;
      }
    }

    // Collision relief: keep root fixed; push overlapping nodes apart, then keep
    // every non-root node outside the root card.
    {
      const rIds = layoutIds.filter(id => positions.has(id));
      for (let iter = 0; iter < 420; iter += 1) {
        let moved = false;
        for (let i = 0; i < rIds.length; i += 1) {
          for (let j = i + 1; j < rIds.length; j += 1) {
            const idA = rIds[i], idB = rIds[j];
            const a = positions.get(idA), b = positions.get(idB);
            const sa = sizes.get(idA), sb = sizes.get(idB);
            if (!a || !b || !sa || !sb) continue;
            const dx = b.x - a.x, dy = b.y - a.y;
            const minX = (sa.w + sb.w) / 2 + GAP_X;
            const minY = (sa.h + sb.h) / 2 + GAP_Y;
            const ox = minX - Math.abs(dx), oy = minY - Math.abs(dy);
            if (ox <= 0 || oy <= 0) continue;
            moved = true;
            const aFixed = idA === rootId, bFixed = idB === rootId;
            const pushA = aFixed ? 0 : (bFixed ? 1 : 0.5);
            const pushB = bFixed ? 0 : (aFixed ? 1 : 0.5);
            if (ox < oy) {
              const dir = dx === 0 ? ((i + j) % 2 ? 1 : -1) : Math.sign(dx);
              const amt = ox * 0.7;
              a.x -= dir * amt * pushA; b.x += dir * amt * pushB;
            } else {
              const dir = dy === 0 ? ((i + j) % 2 ? 1 : -1) : Math.sign(dy);
              const amt = oy * 0.7;
              a.y -= dir * amt * pushA; b.y += dir * amt * pushB;
            }
          }
        }
        if (!moved) break;
      }
      if (rootId && positions.has(rootId)) {
        const rp = positions.get(rootId);
        const rs = sizeOf(rootId);
        for (const id of rIds) {
          if (id === rootId) continue;
          const q = positions.get(id), sz = sizeOf(id);
          const minDist = Math.max(rs.w, rs.h) / 2 + Math.min(sz.w, sz.h) / 2 + 36;
          const len = Math.hypot(q.x - rp.x, q.y - rp.y) || 1;
          if (len < minDist) {
            const k = minDist / len;
            q.x = rp.x + (q.x - rp.x) * k;
            q.y = rp.y + (q.y - rp.y) * k;
          }
        }
      }
    }

    // Spacing slider scales around the root (root stays fixed at the origin).
    const spacing = Math.max(0.9, Math.min(2, Number(S.graphSpacing) || 1));
    if (Math.abs(spacing - 1) > 0.001) {
      for (const p of positions.values()) {
        p.x *= spacing;
        p.y *= spacing;
      }
    }

    // ---- draw edges ----
    const edgesLayer = $("edges-layer");
    const nodesLayer = $("nodes-layer");
    nodesLayerRef = nodesLayer;
    edgesLayer.replaceChildren();
    nodesLayer.replaceChildren();
    graphGeometry.edges = [];
    graphGeometry.bases = new Map();
    const spotLayer = $("spotlight-layer");
    if (spotLayer) spotLayer.setAttribute("hidden", "");
    const seenEdges = new Set();
    const edgeDataByPair = new Map();
    for (const e of ((S.graph && S.graph.edges) || [])) {
      if (e && e.source && e.target && e.data) edgeDataByPair.set(`${e.source}->${e.target}`, e.data);
    }
    const drawEdge = (from, to, cls) => {
      const a = positions.get(from), b = positions.get(to);
      if (!a || !b) return;
      const key = `${from}->${to}`;
      if (seenEdges.has(key)) return;
      seenEdges.add(key);
      const d = `M ${a.x.toFixed(1)} ${a.y.toFixed(1)} L ${b.x.toFixed(1)} ${b.y.toFixed(1)}`;
      const edgeData = edgeDataByPair.get(key) || {};
      const path = svgEl("path", {
        d, class: cls + (edgeData.prerequisite ? " prereq" : ""), "marker-end": "url(#arrow)",
        "data-from": from, "data-to": to,
      });
      edgesLayer.appendChild(path);
      if (edgeData.label) {
        const midX = (a.x + b.x) / 2, midY = (a.y + b.y) / 2;
        const label = (edgeData.prerequisite ? t("graph.edge.prerequisite") : String(edgeData.label)).slice(0, 8);
        const w = Math.max(28, label.length * 12 + 12);
        const group = svgEl("g", { class: "edge-label-group", "data-from": from, "data-to": to });
        group.appendChild(svgEl("rect", { x: midX - w / 2, y: midY - 9, width: w, height: 18, rx: 9, class: "edge-label-bg" }));
        const txt = svgEl("text", { x: midX, y: midY + 0.5, class: "edge-label", "text-anchor": "middle", "dominant-baseline": "middle" });
        txt.textContent = label;
        group.appendChild(txt);
        edgesLayer.appendChild(group);
      }
      graphGeometry.edges.push({ from, to, path, a: { x: a.x, y: a.y }, b: { x: b.x, y: b.y } });
    };
    for (const [pid, kids] of children.entries()) {
      for (const cid of kids) {
        if (!positions.has(pid) || !positions.has(cid)) continue;
        const pType = String(pid).split(":")[0], cType = String(cid).split(":")[0];
        let cls = "edge parent";
        if (pid === rootId) cls = "edge parent";
        else if (pType === "question" && cType === "think") cls = "edge think-edge";
        else if (pType === "question" && cType === "info_node") cls = "edge info";
        else if (pType === "info_node" && cType === "question") cls = "edge followup";
        drawEdge(pid, cid, cls);
      }
    }

    // ---- semantic question↔question relations (short fixed labels only) ----
    const qrelEdges = ((S.graph && S.graph.edges) || [])
      .filter(e => e && e.relation === "question_relation" && e.source && e.target)
      .filter(e => positions.has(e.source) && positions.has(e.target))
      .slice(0, 24);
    for (const e of qrelEdges) {
      const a = positions.get(e.source), b = positions.get(e.target);
      const data = e.data || {};
      const kind = String(data.kind || "");
      const label = relationLabel(kind, String(data.label || "").trim());
      if (!label) continue;
      const dx = b.x - a.x, dy = b.y - a.y;
      const len = Math.hypot(dx, dy) || 1;
      let nx = -dy / len, ny = dx / len;
      const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2;
      // Bend the curve away from the root so semantic edges don't cross the center.
      if (nx * mx + ny * my < 0) { nx = -nx; ny = -ny; }
      const bend = Math.min(110, Math.max(30, len * 0.10));
      const cx = mx + nx * bend, cy = my + ny * bend;
      const d = `M ${a.x.toFixed(1)} ${a.y.toFixed(1)} Q ${cx.toFixed(1)} ${cy.toFixed(1)} ${b.x.toFixed(1)} ${b.y.toFixed(1)}`;
      const path = svgEl("path", {
        d, class: "edge qrel", "data-from": e.source, "data-to": e.target,
        "data-relation": kind, "data-label": label,
      });
      const title = svgEl("title");
      title.textContent = data.rationale
        ? t("question.relation.tooltip", { label, rationale: data.rationale })
        : label;
      path.appendChild(title);
      edgesLayer.appendChild(path);
      const lx = 0.25 * a.x + 0.5 * cx + 0.25 * b.x;
      const ly = 0.25 * a.y + 0.5 * cy + 0.25 * b.y;
      const group = svgEl("g", { class: "qrel-label-group", "data-from": e.source, "data-to": e.target });
      const w = Math.max(28, label.length * 12 + 12);
      group.appendChild(svgEl("rect", {
        x: lx - w / 2, y: ly - 9, width: w, height: 18, rx: 9, class: "qrel-label-bg",
      }));
      const text = svgEl("text", {
        x: lx, y: ly + 0.5, class: "qrel-label", "text-anchor": "middle", "dominant-baseline": "middle",
      });
      text.textContent = label;
      group.appendChild(text);
      edgesLayer.appendChild(group);
    }

    // ---- draw nodes ----
    function chamferRect(x, y, w, h, cut) {
      return [
        `M ${x + cut} ${y}`, `L ${x + w - cut} ${y}`, `L ${x + w} ${y + cut}`,
        `L ${x + w} ${y + h - cut}`, `L ${x + w - cut} ${y + h}`,
        `L ${x + cut} ${y + h}`, `L ${x} ${y + h - cut}`, `L ${x} ${y + cut}`, "Z",
      ].join(" ");
    }
    const ordered = [root, ...questions, ...allInfos, ...thinkNodes].filter(Boolean);
    for (const n of ordered) {
      const pos = positions.get(n.id);
      const sz = sizes.get(n.id);
      if (!pos || !sz) continue;
      const x0 = pos.x - sz.w / 2, y0 = pos.y - sz.h / 2;
      graphGeometry.bases.set(n.id, { x: pos.x, y: pos.y, w: sz.w, h: sz.h, root: n.type === "TaskRoot" });
      if (n.type === "TaskRoot") {
        const g = svgEl("g", {
          class: "gnode root", "data-kind": "root", "data-node-id": n.id,
          tabindex: "0", role: "button", "aria-label": t("node.root.aria"),
        });
        g.appendChild(svgEl("rect", { x: x0, y: y0, width: sz.w, height: sz.h, rx: 18, class: "card" }));
        const tag = svgEl("text", { x: x0 + sz.pad, y: y0 + sz.tagBase, class: "tag" });
        tag.style.fontSize = `${sz.tagFont}px`;
        const rm = rootMethod();
        tag.textContent = rm ? t("node.root.tagDefault", { method: methodLabel(rm) }) : t("node.root.tagUnset");
        g.appendChild(tag);
        addNodeTitle(g, n.label, sz, x0 + sz.pad, y0, "qtitle");
        const sub = svgEl("text", { x: x0 + sz.pad, y: y0 + sz.subBase, class: "sub" });
        sub.style.fontSize = `${sz.subFont}px`;
        sub.textContent = t("node.root.sub");
        g.appendChild(sub);
        const openMethod = () => openRootMethodModal();
        g.addEventListener("click", openMethod);
        g.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openMethod(); }
        });
        nodesLayer.appendChild(g);
      } else if (n.type === "Question") {
        const active = n.data.status === "ACTIVE";
        const answered = n.data.status === "ANSWERED";
        const selected = n.id === S.activeQuestion;
        const g = svgEl("g", {
          class: "gnode question" + (active ? " active" : "") + (answered ? " answered" : "") + (selected ? " selected" : ""),
          "data-kind": "question", "data-id": n.ref_id, "data-node-id": n.id,
          tabindex: "0", role: "button",
          "aria-label": t("node.question.ariaOpen", { label: escapeText(n.label) }),
        });
        g.appendChild(svgEl("path", { d: chamferRect(x0, y0, sz.w, sz.h, 16), class: "card" }));
        const tag = svgEl("text", { x: x0 + sz.pad, y: y0 + sz.tagBase, class: "tag" });
        tag.style.fontSize = `${sz.tagFont}px`;
        tag.textContent = t("node.question.tag", { method: methodLabel(n.data.questioning_method), status: statusLabel(n.data.status) });
        g.appendChild(tag);
        addNodeTitle(g, n.label, sz, x0 + sz.pad, y0, "qtitle");
        const hint = svgEl("text", { x: x0 + sz.pad, y: y0 + sz.subBase, class: "sub" });
        hint.style.fontSize = `${sz.subFont}px`;
        hint.textContent = active ? t("node.question.subActive") : (answered ? t("node.question.subAnswered") : t("node.question.subView"));
        g.appendChild(hint);
        const open = () => openFocus(n.ref_id);
        g.addEventListener("click", open);
        g.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); }
        });
        nodesLayer.appendChild(g);
      } else if (n.type === "Think") {
        const d = n.data;
        const warn = d.phase === "failed" || d.phase === "attention";
        const g = svgEl("g", {
          class: "gnode think" + (warn ? " warn" : ""),
          "data-kind": "think", "data-node-id": n.id, tabindex: "0", role: "button",
          "aria-label": t("node.think.aria", { tag: t(d.tagKey), title: t(d.titleKey) }),
        });
        g.appendChild(svgEl("rect", { x: x0, y: y0, width: sz.w, height: sz.h, rx: 16, class: "card" }));
        const dots = svgEl("g", { class: "think-dots", transform: `translate(${(x0 + sz.w - 44).toFixed(1)} ${(y0 + sz.tagBase - 4).toFixed(1)})` });
        [0, 1, 2].forEach(i => dots.appendChild(svgEl("circle", { cx: i * 10, cy: 0, r: 3.1, class: "think-dot d" + (i + 1) })));
        g.appendChild(dots);
        const tag = svgEl("text", { x: x0 + sz.pad, y: y0 + sz.tagBase, class: "tag" });
        tag.style.fontSize = `${sz.tagFont}px`;
        tag.textContent = t(d.tagKey);
        g.appendChild(tag);
        addNodeTitle(g, n.label, sz, x0 + sz.pad, y0, "qtitle");
        const sub = svgEl("text", { x: x0 + sz.pad, y: y0 + sz.subBase, class: "sub think-elapsed" });
        sub.style.fontSize = `${sz.subFont}px`;
        sub.dataset.since = d.since || "";
        sub.dataset.labelKey = d.elapsedLabelKey || "think.elapsed.waiting";
        sub.dataset.detailKey = d.detailKey || "think.detail.queued";
        sub.textContent = t("think.elapsedLine", {
          label: t(sub.dataset.labelKey),
          duration: d.elapsed,
          detail: t(sub.dataset.detailKey),
        });
        g.appendChild(sub);
        const open = () => openFocus(d.question_id);
        g.addEventListener("click", open);
        g.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); }
        });
        nodesLayer.appendChild(g);
      } else if (n.type === "InfoNode") {
        const iid = n.data.info_node_id;
        const selected = S.selectedInfo.has(iid);
        const style = infoStyle(n.data.kind);
        const g = svgEl("g", {
          class: "gnode info" + (selected ? " selected" : ""),
          "data-kind": String(n.data.kind || "INFO"),
          "data-id": iid, "data-node-id": n.id, tabindex: "0", role: "button",
          "aria-label": t("node.info.aria", { label: escapeText(n.label) }),
        });
        g.appendChild(svgEl("rect", { x: x0, y: y0, width: sz.w, height: sz.h, rx: 14, class: "card" }));
        g.appendChild(svgEl("rect", { x: x0 + 1, y: y0 + 8, width: 5, height: sz.h - 16, rx: 3, class: "kbar", fill: "#3b9eff" }));
        const tag = svgEl("text", { x: x0 + 18, y: y0 + sz.tagBase, class: "tag" });
        tag.style.fill = "#9fd3ff";
        tag.style.fontSize = `${sz.tagFont}px`;
        tag.textContent = t("node.info.tag", { kind: styleLabel(n.data.kind) });
        g.appendChild(tag);
        addNodeTitle(g, n.label, sz, x0 + 18, y0, "ititle");
        const openDetail = () => openInfoDetail(iid);
        g.addEventListener("click", openDetail);
        g.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openDetail(); }
        });
        nodesLayer.appendChild(g);
      }
    }
    attachGraphHover(nodesLayer, edgesLayer);

    // fit bounds to adaptive node sizes
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const [id, pos] of positions.entries()) {
      const sz = sizes.get(id) || { w: 260, h: 80 };
      minX = Math.min(minX, pos.x - sz.w / 2); maxX = Math.max(maxX, pos.x + sz.w / 2);
      minY = Math.min(minY, pos.y - sz.h / 2); maxY = Math.max(maxY, pos.y + sz.h / 2);
    }
    if (!Number.isFinite(minX)) { minX = 0; minY = 0; maxX = 960; maxY = 600; }
    const pad = 52;
    const rootPosForBounds = rootId ? positions.get(rootId) : null;
    if (rootPosForBounds) {
      // Symmetric bounds around the root: the fitted viewport centers the root
      // and leaves equal room for branches extending in every direction.
      const halfW = Math.max(rootPosForBounds.x - minX, maxX - rootPosForBounds.x) + pad;
      const halfH = Math.max(rootPosForBounds.y - minY, maxY - rootPosForBounds.y) + pad;
      currentBounds = {
        x: Math.floor(rootPosForBounds.x - halfW),
        y: Math.floor(rootPosForBounds.y - halfH),
        w: Math.ceil(halfW * 2), h: Math.ceil(halfH * 2),
      };
    } else {
      currentBounds = {
        x: Math.floor(minX - pad), y: Math.floor(minY - pad),
        w: Math.ceil(maxX - minX + pad * 2), h: Math.ceil(maxY - minY + pad * 2),
      };
    }
    baseBounds = { ...currentBounds };
    // Refit on task switch, explicit fit, or structural change (new/removed nodes,
    // labels/resize); status-only polling keeps the user's current zoom & pan.
    const structureKey = JSON.stringify([
      S.taskId, rootId, ordered.map(n => n.id),
      Array.from(parentOf.entries()).sort((a, b) => String(a[0]).localeCompare(String(b[0]))),
      layoutIds.map(id => { const z = sizes.get(id); return [id, z ? z.w : 0, z ? z.h : 0]; }),
    ]);
    const structureChanged = structureKey !== lastGraphStructureKey;
    lastGraphStructureKey = structureKey;
    if (!graphView || opts.fit === true || structureChanged) fitGraph();
    else applyGraphView();
  }

  function applyGraphView() {
    const svg = $("graph-svg");
    if (!graphView) return;
    svg.setAttribute("viewBox", `${graphView.x} ${graphView.y} ${graphView.w} ${graphView.h}`);
    svg.setAttribute("preserveAspectRatio", "xMidYMid meet");
    const label = $("zoom-label");
    if (label) {
      const pct = Math.round((baseBounds.w / graphView.w) * 100);
      label.textContent = `${pct}%`;
    }
  }

  function fitGraph() {
    graphView = { ...baseBounds };
    applyGraphView();
  }

  function screenToSvgPoint(clientX, clientY) {
    const svg = $("graph-svg");
    const pt = svg.createSVGPoint();
    pt.x = clientX; pt.y = clientY;
    const ctm = svg.getScreenCTM();
    return ctm ? pt.matrixTransform(ctm.inverse()) : { x: 0, y: 0 };
  }

  function zoomAt(factor, clientX, clientY) {
    if (!graphView) fitGraph();
    if (!graphView) return;
    const next = { ...graphView, w: graphView.w * factor, h: graphView.h * factor };
    const minW = baseBounds.w * 0.22, maxW = baseBounds.w * 4.5;
    if (next.w < minW || next.w > maxW) return;
    const anchor = clientX == null
      ? { x: graphView.x + graphView.w / 2, y: graphView.y + graphView.h / 2 }
      : screenToSvgPoint(clientX, clientY);
    const ratioX = (anchor.x - graphView.x) / graphView.w;
    const ratioY = (anchor.y - graphView.y) / graphView.h;
    next.x = anchor.x - ratioX * next.w;
    next.y = anchor.y - ratioY * next.h;
    graphView = next;
    applyGraphView();
  }

  function bindSpacingSlider() {
    const root = $("spacing-slider");
    const thumb = $("spacing-thumb");
    const fill = $("spacing-range-fill");
    const valueEl = $("spacing-value");
    if (!root || !thumb || !fill) return;
    const MIN = 90, MAX = 200, STEP = 5, INSET = 8;
    const clamp = (v) => Math.max(MIN, Math.min(MAX, Math.round(v / STEP) * STEP));
    const currentPct = () => clamp((Number(S.graphSpacing) || 1) * 100);

    function paint(pct) {
      const width = root.clientWidth || 120;
      const usable = Math.max(1, width - INSET * 2);
      const ratio = (pct - MIN) / (MAX - MIN);
      const x = INSET + ratio * usable;
      thumb.style.left = `${x}px`;
      fill.style.width = `${x}px`;
      root.setAttribute("aria-valuenow", String(pct));
      if (valueEl) valueEl.textContent = `${pct}%`;
    }

    function commit(pct) {
      S.graphSpacing = pct / 100;
      paint(pct);
      try { localStorage.setItem("askme.graphSpacing", String(S.graphSpacing)); } catch (_) { /* ignore */ }
      renderGraph({ fit: true });
    }

    function pctFromPointer(clientX) {
      const rect = root.getBoundingClientRect();
      const usable = Math.max(1, rect.width - INSET * 2);
      const ratio = Math.max(0, Math.min(1, (clientX - rect.left - INSET) / usable));
      return clamp(MIN + ratio * (MAX - MIN));
    }

    let dragging = false;
    root.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      dragging = true;
      try { root.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }
      const pct = pctFromPointer(e.clientX);
      S.graphSpacing = pct / 100;
      paint(pct);
    });
    root.addEventListener("pointermove", (e) => {
      if (!dragging) return;
      const pct = pctFromPointer(e.clientX);
      S.graphSpacing = pct / 100;
      paint(pct);
    });
    const finish = (e) => {
      if (!dragging) return;
      dragging = false;
      try { root.releasePointerCapture(e.pointerId); } catch (_) { /* ignore */ }
      commit(pctFromPointer(e.clientX));
    };
    root.addEventListener("pointerup", finish);
    root.addEventListener("pointercancel", finish);
    root.addEventListener("keydown", (e) => {
      let pct = currentPct();
      if (e.key === "ArrowLeft" || e.key === "ArrowDown") pct -= STEP;
      else if (e.key === "ArrowRight" || e.key === "ArrowUp") pct += STEP;
      else if (e.key === "PageDown") pct -= STEP * 2;
      else if (e.key === "PageUp") pct += STEP * 2;
      else if (e.key === "Home") pct = MIN;
      else if (e.key === "End") pct = MAX;
      else return;
      e.preventDefault();
      commit(clamp(pct));
    });
    window.addEventListener("resize", () => paint(currentPct()));
    paint(currentPct());
  }

  function bindGraphNavigation() {
    const svg = $("graph-svg");
    svg.addEventListener("wheel", (e) => {
      e.preventDefault();
      const factor = e.deltaY > 0 ? 1.14 : 1 / 1.14;
      zoomAt(factor, e.clientX, e.clientY);
    }, { passive: false });
    let drag = null;
    svg.addEventListener("pointerdown", (e) => {
      if (e.target && e.target.closest && e.target.closest(".gnode")) return;
      if (e.button !== 0 && e.button !== 1) return;
      drag = { x: e.clientX, y: e.clientY, moved: false, id: e.pointerId };
      try { svg.setPointerCapture(e.pointerId); } catch (_) {}
      svg.classList.add("panning");
    });
    svg.addEventListener("pointermove", (e) => {
      if (!drag || drag.id !== e.pointerId || !graphView) return;
      const dxPx = e.clientX - drag.x, dyPx = e.clientY - drag.y;
      if (!drag.moved && Math.abs(dxPx) + Math.abs(dyPx) < 4) return;
      drag.moved = true;
      const rect = svg.getBoundingClientRect();
      const scale = Math.min(rect.width / graphView.w, rect.height / graphView.h) || 1;
      graphView = {
        ...graphView,
        x: graphView.x - dxPx / scale,
        y: graphView.y - dyPx / scale,
      };
      drag.x = e.clientX; drag.y = e.clientY;
      applyGraphView();
    });
    const endDrag = (e) => {
      if (!drag) return;
      drag = null;
      svg.classList.remove("panning");
      try { svg.releasePointerCapture(e.pointerId); } catch (_) {}
    };
    svg.addEventListener("pointerup", endDrag);
    svg.addEventListener("pointercancel", endDrag);
    const zoomIn = $("btn-zoom-in"), zoomOut = $("btn-zoom-out");
    if (zoomIn) zoomIn.addEventListener("click", () => zoomAt(1 / 1.18));
    if (zoomOut) zoomOut.addEventListener("click", () => zoomAt(1.18));
    bindSpacingSlider();
  }

  // --------------------------------------------------------- info shelf
  function renderQuestionShelf() {
    if (!S.graph) return;
    const qs = S.graph.nodes.filter(n => n.type === "Question")
      .sort((a, b) => String(a.data.created_at || "").localeCompare(String(b.data.created_at || "")));
    const unanswered = [], answered = [];
    for (const q of qs) {
      const d = q.data || {};
      const isAnswered = d.status === "ANSWERED" || !!d.answered_at || !!d.latest_answer_id;
      (isAnswered ? answered : unanswered).push(q);
    }
    const fill = (listId, items, emptyText) => {
      const el = $(listId);
      if (!el) return;
      el.replaceChildren();
      if (!items.length) {
        const li = document.createElement("li");
        li.className = "shelf-empty";
        li.textContent = emptyText;
        el.appendChild(li);
        return;
      }
      for (const q of items) {
        const d = q.data || {};
        const li = document.createElement("li");
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "question-item" + (d.status === "ACTIVE" ? " active" : "");
        btn.title = q.label || d.text || "";
        const text = document.createElement("span");
        text.className = "question-item-text";
        text.textContent = q.label || d.text || "";
        const meta = document.createElement("span");
        meta.className = "question-item-meta";
        const answeredNow = d.status === "ANSWERED" || !!d.answered_at || !!d.latest_answer_id;
        meta.textContent = d.status === "ACTIVE" ? t("question.status.ACTIVE") : (answeredNow ? t("question.status.ANSWERED") : statusLabel(d.status));
        btn.append(text, meta);
        btn.addEventListener("click", () => openFocus(d.question_id));
        li.appendChild(btn);
        el.appendChild(li);
      }
    };
    fill("q-unanswered-list", unanswered, t("shelf.questions.emptyUnanswered"));
    fill("q-answered-list", answered, t("shelf.questions.emptyAnswered"));
    if ($("q-unanswered-count")) $("q-unanswered-count").textContent = String(unanswered.length);
    if ($("q-answered-count")) $("q-answered-count").textContent = String(answered.length);
    if ($("question-tab-count")) $("question-tab-count").textContent = String(qs.length);
  }

  function setShelfTab(tab) {
    S.shelfTab = tab === "questions" ? "questions" : "info";
    const infoPane = $("info-pane"), qPane = $("question-pane");
    if (infoPane) infoPane.hidden = S.shelfTab !== "info";
    if (qPane) qPane.hidden = S.shelfTab !== "questions";
    if ($("tab-info")) $("tab-info").classList.toggle("active", S.shelfTab === "info");
    if ($("tab-questions")) $("tab-questions").classList.toggle("active", S.shelfTab === "questions");
    if (S.shelfTab === "questions") renderQuestionShelf();
  }

  function renderInfoShelf() {
    if (!S.graph) return;
    const infos = S.graph.nodes.filter(n => n.type === "InfoNode")
      .sort((a, b) => String(a.data.created_at || "").localeCompare(String(b.data.created_at || "")));
    const validIds = new Set(infos.map(n => n.data.info_node_id));
    for (const id of Array.from(S.selectedInfo)) {
      if (!validIds.has(id)) S.selectedInfo.delete(id);
    }
    const list = $("info-list");
    list.replaceChildren();
    if (!infos.length) {
      const li = document.createElement("li");
      li.className = "shelf-empty";
      li.textContent = t("shelf.info.empty");
      list.appendChild(li);
    }
    const usage = new Map();
    for (const qn of S.graph.nodes.filter(x => x.type === "Question")) {
      const refs = new Set((qn.data.source_refs || []).filter(r => typeof r === "string" && r.startsWith("info_version:")).map(r => r.split(":")[1]));
      for (const inf of infos) {
        if (refs.has(inf.data.version_id)) usage.set(inf.data.info_node_id, (usage.get(inf.data.info_node_id) || 0) + 1);
      }
    }
    for (const n of infos) {
      const iid = n.data.info_node_id;
      const on = S.selectedInfo.has(iid);
      const li = document.createElement("li");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "info-card" + (on ? " selected" : "");
      btn.setAttribute("aria-pressed", on ? "true" : "false");
      const stripe = document.createElement("span");
      stripe.className = "stripe";
      stripe.style.background = infoStyle(n.data.kind).bar;
      const copy = document.createElement("span");
      copy.className = "copy";
      const title = document.createElement("span");
      title.className = "t";
      renderMathText(title, n.label);
      const sub = document.createElement("span");
      sub.className = "s";
      const used = usage.get(iid) || 0;
      sub.textContent = styleLabel(n.data.kind) + " · " + (used ? tn("shelf.info.usedBy", used) : t("shelf.info.notUsed"));
      copy.append(title, sub);
      const mark = document.createElement("span");
      mark.className = "mark";
      mark.textContent = on ? t("shelf.info.markIncluded") : t("shelf.info.markExcluded");
      btn.append(stripe, copy, mark);
      btn.addEventListener("click", () => openInfoDetail(iid));
      li.appendChild(btn);
      list.appendChild(li);
    }
    $("selected-count").textContent = String(S.selectedInfo.size);
    if ($("info-tab-count")) $("info-tab-count").textContent = String(infos.length);
  }

  function styleLabel(kind) {
    const key = infoStyle(kind).labelKey;
    if (key) return t(key);
    return kind || t("info.kind.generic");
  }

  async function toggleInfo(iid) {
    if (!S.taskId) return;
    const next = !S.selectedInfo.has(iid);
    const node = S.graph && S.graph.nodes.find(n => n.type === "InfoNode" && n.data.info_node_id === iid);
    if (!node) return;
    try {
      await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/info-nodes/${encodeURIComponent(iid)}/context-visibility`, { enabled: next });
      node.data.context_visible = next;
      if (next) S.selectedInfo.add(iid); else S.selectedInfo.delete(iid);
      renderGraph({ fit: false });
      renderInfoShelf();
      toast(next ? t("shelf.info.toastIncluded") : t("shelf.info.toastExcluded"));
    } catch (err) {
      toast(tErr(err, "shelf.info.toggleFailed"));
    }
  }

  // -------------------------------------------------------- focus view
  function questionNode(qid) {
    return S.graph && S.graph.nodes.find(n => n.type === "Question" && n.ref_id === qid);
  }

  function latestAnswerNode(qid) {
    if (!S.graph) return null;
    const answers = S.graph.nodes.filter(n => n.type === "Answer" && n.data.question_id === qid)
      .sort((a, b) => String(a.data.answered_at || "").localeCompare(String(b.data.answered_at || "")));
    return answers.length ? answers[answers.length - 1] : null;
  }

  function renderFocusEvidence(q) {
    const box = $("focus-evidence");
    if (!box) return;
    const refs = (q.source_refs || []).filter(r => typeof r === "string" && r.startsWith("info_version:"));
    const versionIds = new Set(refs.map(r => r.split(":")[1]));
    const infos = (S.graph && S.graph.nodes ? S.graph.nodes : []).filter(n =>
      n.type === "InfoNode" && (versionIds.has(n.data.version_id) || versionIds.has(n.data.info_node_id)));
    if (!infos.length) {
      box.hidden = true;
      box.replaceChildren();
      return;
    }
    box.replaceChildren();
    const label = document.createElement("span");
    label.className = "evidence-label";
    label.textContent = t("focus.evidence.label");
    box.appendChild(label);
    infos.forEach(n => {
      const chip = document.createElement("span");
      chip.className = "evidence-chip";
      renderMathText(chip, styleLabel(n.data.kind) + " · " + String(n.label || "").slice(0, 60));
      chip.title = String(n.label || "");
      box.appendChild(chip);
    });
    box.hidden = false;
  }

  function conflictRefLabel(ref) {
    const text = String(ref || "");
    const sep = text.indexOf(":");
    if (sep < 0) return text;
    const kind = text.slice(0, sep);
    const id = text.slice(sep + 1);
    const nodes = (S.graph && S.graph.nodes) || [];
    let node = null;
    if (kind === "info_node") {
      node = nodes.find(n => n.type === "InfoNode" && n.data.info_node_id === id);
    } else if (kind === "info_version") {
      node = nodes.find(n => n.type === "InfoNode" && n.data.version_id === id);
    }
    if (!node) {
      if (kind === "info_node" || kind === "info_version") return t("conflict.ref.infoNode", { id: id.slice(0, 12) });
      return text;
    }
    const kindLabel = (typeof styleLabel === "function" ? styleLabel(node.data.kind) : node.data.kind) || t("info.kind.generic");
    return kindLabel + " · " + String(node.label || "").slice(0, 40);
  }

  function buildConflictRow(cf, showRefs = true) {
    const row = document.createElement("div");
    row.className = "conflict-row";
    const meta = document.createElement("div");
    meta.className = "conflict-meta";
    const kindTag = document.createElement("span");
    kindTag.className = "check-tag conflict-kind";
    kindTag.textContent = conflictKindLabel(cf.conflict_kind);
    const statusTag = document.createElement("span");
    statusTag.className = "check-tag conflict-status " + String(cf.status || "").toLowerCase();
    statusTag.textContent = conflictStatusLabel(cf.status);
    meta.append(kindTag, statusTag);
    row.appendChild(meta);
    const desc = document.createElement("div");
    desc.className = "conflict-desc";
    renderMathText(desc, cf.description || "");
    row.appendChild(desc);
    if (cf.conditions) {
      const cond = document.createElement("div");
      cond.className = "conflict-note";
      cond.textContent = t("conflict.conditions", { conditions: cf.conditions });
      row.appendChild(cond);
    }
    if (showRefs) {
      const refs = Array.isArray(cf.node_refs) ? cf.node_refs : [];
      const refBox = document.createElement("div");
      refBox.className = "conflict-refs";
      const refText = refs.length
        ? refs.map(conflictRefLabel).join(t("conflict.refSeparator"))
        : t("conflict.noRefs");
      refBox.textContent = t("conflict.refs", { refs: refText });
      row.appendChild(refBox);
    }
    if (cf.resolution_note) {
      const res = document.createElement("div");
      res.className = "conflict-note";
      res.textContent = t("conflict.resolution", { note: cf.resolution_note });
      row.appendChild(res);
    }
    return row;
  }

  function renderAnalysisChecks(latestAna) {
    const data = latestAna && latestAna.data ? latestAna.data : {};
    const premises = Array.isArray(data.premise_checks) ? data.premise_checks : [];
    const conflicts = Array.isArray(data.conflicts) ? data.conflicts : [];
    const pcBox = $("focus-premise-checks");
    if (pcBox) {
      pcBox.replaceChildren();
      if (!premises.length) {
        pcBox.hidden = true;
      } else {
        const title = document.createElement("div");
        title.className = "checks-title";
        title.textContent = t("checks.premise.title", { count: premises.length });
        pcBox.appendChild(title);
        for (const pc of premises) {
          const row = document.createElement("div");
          row.className = "premise-row";
          const tag = document.createElement("span");
          tag.className = "check-tag premise-" + String(pc.status || "").toLowerCase();
          tag.textContent = premiseLabel(pc.status);
          const claim = document.createElement("div");
          claim.className = "premise-claim";
          renderMathText(claim, pc.claim_text || "");
          row.append(tag, claim);
          if (pc.explanation) {
            const exp = document.createElement("div");
            exp.className = "check-explain";
            renderMathText(exp, pc.explanation);
            row.appendChild(exp);
          }
          pcBox.appendChild(row);
        }
        pcBox.hidden = false;
      }
    }
    const cfBox = $("focus-conflicts");
    if (cfBox) {
      cfBox.replaceChildren();
      if (!conflicts.length) {
        cfBox.hidden = true;
      } else {
        const title = document.createElement("div");
        title.className = "checks-title";
        title.textContent = t("checks.conflict.title", { count: conflicts.length });
        cfBox.appendChild(title);
        for (const cf of conflicts) cfBox.appendChild(buildConflictRow(cf, true));
        cfBox.hidden = false;
      }
    }
  }

  function renderInfoNodeConflicts(node) {
    const section = $("info-detail-conflicts-section");
    const box = $("info-detail-conflicts");
    if (!section || !box) return;
    const wanted = new Set(["info_node:" + node.data.info_node_id, "info_version:" + node.data.version_id]);
    const all = (S.graph && Array.isArray(S.graph.conflicts)) ? S.graph.conflicts : [];
    const rows = [];
    const seen = new Set();
    for (const cf of all) {
      const refs = Array.isArray(cf.node_refs) ? cf.node_refs : [];
      if (!refs.some(r => wanted.has(r)) || seen.has(cf.conflict_id)) continue;
      seen.add(cf.conflict_id);
      rows.push(cf);
    }
    if (!all.length) {
      for (const n of (S.graph && S.graph.nodes) || []) {
        if (n.type !== "Analysis") continue;
        for (const cf of (n.data && n.data.conflicts) || []) {
          const refs = Array.isArray(cf.node_refs) ? cf.node_refs : [];
          if (!refs.some(r => wanted.has(r)) || seen.has(cf.conflict_id)) continue;
          seen.add(cf.conflict_id);
          rows.push(cf);
        }
      }
    }
    box.replaceChildren();
    if (!rows.length) {
      section.hidden = true;
      return;
    }
    for (const cf of rows) box.appendChild(buildConflictRow(cf, true));
    section.hidden = false;
  }

  function openFocus(qid) {
    const node = questionNode(qid);
    if (!node) return;
    S.activeQuestion = qid;
    if (S.traceQuestionId !== qid) { S.traceQuestionId = qid; S.traceAfter = 0; const tb = $("agent-trace-body"); if (tb) tb.replaceChildren(); }
    if (S.traceVisible) loadAgentTrace();
    S.activeOption = null;
    S.reanswerMode = false;
    S.supersedesAnswerId = null;
    const q = node.data;
    renderMathText($("focus-title"), q.text);
    const w = q.why_asked || {};
    renderMathText($("focus-why"), w.purpose
      ? t("focus.why.sentence", { purpose: w.purpose, wanted: w.wanted_info || "", helps: w.helps_with || "" })
      : "");
    renderFocusEvidence(q);
    $("focus-branch").textContent = branchLabel(q.branch_id);
    syncFocusMethod(q.questioning_method);
    const optionsEl = $("focus-options");
    optionsEl.replaceChildren();
    const optLabel = $("focus-options-label");
    if (optLabel) optLabel.hidden = !(q.options || []).length;
    (q.options || []).forEach((opt, idx) => {
      const b = document.createElement("button");
      b.type = "button";
      renderMathText(b, opt);
      b.dataset.index = String(idx);
      b.addEventListener("click", () => {
        if (!(q.status === "ACTIVE" || (q.status === "ANSWERED" && S.reanswerMode))) return;
        S.pendingNonAnswer = null;
        // Click the selected option again to deselect it (toggle).
        if (S.activeOption === idx) {
          S.activeOption = null;
          syncNonAnswerConfirm();
          syncOptionSelection();
          return;
        }
        const typed = ($("focus-answer").value || "").trim();
        if (typed) {
          toast(t("focus.toast.optionTextConflict"));
          $("focus-answer").focus();
          return;
        }
        S.activeOption = idx;
        syncNonAnswerConfirm();
        syncOptionSelection();
      });
      optionsEl.appendChild(b);
    });
    const answerEl = $("focus-answer");
    answerEl.value = S.drafts.get(qid) || "";
    S.pendingNonAnswer = null;
    updateFocusMeta();
    syncOptionSelection();
    $("focus-backdrop").hidden = false;
    if (q.status === "ACTIVE") answerEl.focus();
  }

  function syncFocusMethod(method, force = false) {
    const sel = $("focus-method");
    if (!sel) return;
    const info = methodInfo(method);
    if (force || document.activeElement !== sel) sel.value = QUESTION_METHODS[method] ? method : defaultMethodId();
    const custom = S.detail && S.detail.task && S.detail.task.questioning_method_instruction;
    $("focus-method-hint").textContent = (method === "custom" && custom) ? custom : info.hint;
  }

  function syncOptionSelection() {
    const optionsEl = $("focus-options");
    if (optionsEl) {
      optionsEl.querySelectorAll("button").forEach((b, i) => {
        const on = S.activeOption !== null && i === S.activeOption;
        b.classList.toggle("selected", on);
        b.setAttribute("aria-pressed", on ? "true" : "false");
      });
    }
    updateAnswerSummary();
  }

  function updateAnswerSummary() {
    const box = $("focus-answer-summary");
    if (!box) return;
    const node = S.activeQuestion ? questionNode(S.activeQuestion) : null;
    const q = node ? node.data : null;
    const editing = !!(q && (q.status === "ACTIVE" || (q.status === "ANSWERED" && S.reanswerMode)));
    if (!editing || S.pendingNonAnswer) {
      box.hidden = true;
      box.textContent = "";
      return;
    }
    const opts = q.options || [];
    const text = ($("focus-answer").value || "").trim();
    if (S.activeOption !== null && opts[S.activeOption] !== undefined) {
      box.hidden = false;
      box.className = "answer-summary choice";
      renderMathText(box, t("focus.summary.choice", { option: opts[S.activeOption] }));
    } else if (text) {
      box.hidden = false;
      box.className = "answer-summary free";
      box.textContent = t("focus.summary.free", { count: text.length });
    } else {
      box.hidden = false;
      box.className = "answer-summary empty";
      box.textContent = t("focus.summary.empty");
    }
  }

  function setPendingBox(box, text, retryable) {
    box.replaceChildren();
    const span = document.createElement("span");
    span.textContent = text;
    box.appendChild(span);
    if (retryable) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.id = "btn-retry-agent";
      btn.className = "tiny";
      btn.style.marginLeft = "8px";
      btn.textContent = t("focus.wakeAgain");
      btn.addEventListener("click", (e) => { e.stopPropagation(); retryAgentDelivery(); });
      box.appendChild(btn);
    }
  }

  function updateFocusMeta() {
    if (!S.activeQuestion) return;
    const node = questionNode(S.activeQuestion);
    if (!node) { closeFocus(); return; }
    const q = node.data;
    const status = q.status;
    $("focus-status").textContent = statusLabel(status);
    $("focus-branch").textContent = branchLabel(q.branch_id);
    const methodSel = $("focus-method");
    if (methodSel) methodSel.disabled = !(status === "ACTIVE" || status === "QUEUED" || (status === "ANSWERED" && S.reanswerMode));
    syncFocusMethod(q.questioning_method);
    const editing = status === "ACTIVE" || (status === "ANSWERED" && S.reanswerMode);
    const optionsEl = $("focus-options");
    optionsEl.querySelectorAll("button").forEach(b => { b.disabled = !editing; });
    const answerEl = $("focus-answer");
    answerEl.disabled = !editing;
    const buttons = document.querySelectorAll(".answers button");
    buttons.forEach(b => { b.disabled = !editing; });
    if (!editing && S.pendingNonAnswer) S.pendingNonAnswer = null;
    syncNonAnswerConfirm();
    if (S.activeOption !== null && !editing) S.activeOption = null;
    syncOptionSelection();
    const pendingBox = $("focus-pending");
    const abandonBtn = $("btn-abandon");
    const reanswerBtn = $("btn-reanswer");
    const cancelReBtn = $("btn-cancel-reanswer");
    reanswerBtn.hidden = !(status === "ANSWERED" && !S.reanswerMode);
    cancelReBtn.hidden = !(status === "ANSWERED" && S.reanswerMode);
    const submitBtn = document.querySelector('.answers button[data-action="submit"]');
    if (submitBtn) submitBtn.textContent = S.reanswerMode ? t("focus.submitNew") : t("focus.submit");
    const ans = latestAnswerNode(S.activeQuestion);
    const latestAna = ans && ans.data.latest_analysis_id
      ? S.graph.nodes.find(n => n.type === "Analysis" && n.ref_id === ans.data.latest_analysis_id)
      : null;
    const wiState = latestAna && latestAna.data.work_item ? latestAna.data.work_item : null;
    const clar = $("focus-clarification");
    if (clar) {
      const fb = latestAna && latestAna.data.feedback ? latestAna.data.feedback : null;
      const ansExit = ans && ans.data ? ans.data.exit_kind : null;
      const text = fb ? (fb.next_step_summary || fb.summary || "") : "";
      if (fb && text && (ansExit === "DONT_UNDERSTAND" || fb.next_step_summary)) {
        clar.replaceChildren();
        const h = document.createElement("div");
        h.className = "clar-title";
        h.textContent = ansExit === "DONT_UNDERSTAND" ? t("focus.clar.titleDontUnderstand") : t("focus.clar.title");
        const body = document.createElement("div");
        body.className = "clar-body";
        renderMathText(body, text);
        clar.append(h, body);
        clar.hidden = false;
      } else {
        clar.hidden = true;
        clar.replaceChildren();
      }
      const sigBox = $("focus-strategy-signal");
      const sig = fb && fb.strategy_signal;
      const verdictText = (v) => t("learning.verdict." + v, null, v);
      const moveText = (v) => t("learning.move." + v, null, v);
      if (sigBox) {
        if (sig && (sig.verdict || sig.next_move)) {
          const parts = [];
          if (sig.verdict) parts.push(t("focus.signal.mastery", { value: verdictText(sig.verdict) }));
          if (sig.next_move) parts.push(t("focus.signal.nextMove", { value: moveText(sig.next_move) }));
          if (sig.error_tag && sig.error_tag !== "NONE") parts.push(t("focus.signal.errorCause", { value: sig.error_tag }));
          if (sig.note) parts.push(sig.note);
          sigBox.textContent = parts.join(" · ");
          sigBox.hidden = false;
        } else {
          sigBox.hidden = true;
          sigBox.textContent = "";
        }
      }
    }
    renderAnalysisChecks(latestAna);
    const hint = $("focus-prereq-hint");
    const retryParent = $("btn-retry-parent");
    if (hint && retryParent) {
      const activeNode = (S.graph && S.graph.nodes || []).find(n => n.type === "Question" && n.ref_id === S.activeQuestion);
      const ls = activeNode && activeNode.data && activeNode.data.learning_state;
      const pid = activeNode && activeNode.data && activeNode.data.parent_question_id;
      if (currentLearningStrategyId() === "prereq_backward" && ls && ls.verdict === "MASTERED" && pid) {
        retryParent.dataset.parentId = pid;
        hint.hidden = false;
      } else {
        hint.hidden = true;
        retryParent.dataset.parentId = "";
      }
    }
    if (status === "ANSWERED" && S.reanswerMode) {
      pendingBox.hidden = true;
      abandonBtn.hidden = true;
    } else if (status === "ANSWERED") {
      pendingBox.hidden = false;
      abandonBtn.hidden = true;
      if (latestAna && latestAna.data.status === "CANCELLED") {
        pendingBox.textContent = t("focus.pending.cancelled");
      } else if (wiState && wiState.status === "NEEDS_ATTENTION") {
        setPendingBox(pendingBox, t("focus.pending.needsAttention"), true);
        abandonBtn.hidden = false;
        abandonBtn.dataset.answerId = ans.data.answer_id;
      } else if (wiState && wiState.status === "RETRYABLE") {
        setPendingBox(pendingBox, t("focus.pending.retryable"), true);
        abandonBtn.hidden = false;
        abandonBtn.dataset.answerId = ans.data.answer_id;
      } else if (ans && ans.data.analysis_status === "ANALYSIS_PENDING") {
        setPendingBox(pendingBox, t("focus.pending.waiting"), true);
        abandonBtn.hidden = false;
        abandonBtn.dataset.answerId = ans.data.answer_id;
      } else if (ans && ans.data.analysis_status === "ANALYSIS_FAILED") {
        setPendingBox(pendingBox, t("focus.pending.analysisFailed"), true);
        abandonBtn.hidden = false;
        abandonBtn.dataset.answerId = ans.data.answer_id;
      } else {
        pendingBox.textContent = t("focus.pending.answered", { exitKind: exitLabel(ans && ans.data.exit_kind) });
      }
    } else if (status === "ACTIVE") {
      pendingBox.hidden = true;
      abandonBtn.hidden = true;
    } else if (status === "QUEUED") {
      pendingBox.hidden = false;
      pendingBox.textContent = t("focus.pending.queued");
      abandonBtn.hidden = true;
    } else {
      pendingBox.hidden = false;
      pendingBox.textContent = t("focus.pending.closed");
      abandonBtn.hidden = true;
    }
    const note = $("focus-note");
    if (status === "ANSWERED" && S.reanswerMode) {
      note.textContent = t("focus.note.reanswer");
    } else if (status === "ACTIVE") {
      note.textContent = S.binding && S.binding.connected
        ? t("focus.note.activeConnected")
        : t("focus.note.activeDisconnected");
    } else {
      note.textContent = t("focus.note.saved");
    }
    // update selected question class in graph
    if (S.graph) {
      const nodesLayer = $("nodes-layer");
      nodesLayer.querySelectorAll(".gnode.question").forEach(el => {
        el.classList.toggle("selected", el.dataset.id === S.activeQuestion);
      });
    }
  }

  function syncNonAnswerConfirm() {
    const box = $("focus-confirm");
    const text = $("focus-confirm-text");
    const kind = S.pendingNonAnswer;
    const node = S.activeQuestion ? questionNode(S.activeQuestion) : null;
    const editable = !!(node && (node.data.status === "ACTIVE" || (node.data.status === "ANSWERED" && S.reanswerMode)));
    const chosen = editable ? kind : null;
    document.querySelectorAll(".answers button").forEach(btn => {
      const action = btn.dataset.action;
      const isNonAnswer = action === "skip" || action === "unsure" || action === "dont_understand";
      btn.classList.toggle("chosen", !!chosen && isNonAnswer && action.toUpperCase() === chosen);
    });
    if (!$("btn-confirm-nonanswer")) return;
    box.hidden = !chosen;
    if (chosen) {
      text.textContent = t("focus.nonAnswer." + chosen);
      $("btn-confirm-nonanswer").disabled = false;
      $("btn-cancel-nonanswer").disabled = false;
    }
  }

  function clearNonAnswerPending() {
    if (S.pendingNonAnswer) {
      S.pendingNonAnswer = null;
      syncNonAnswerConfirm();
    }
  }

  function selectedExitKind() {
    if (S.pendingNonAnswer) return S.pendingNonAnswer;
    const text = $("focus-answer").value;
    if (S.activeOption !== null) return "CHOICE";
    if (text.trim()) return "FREE";
    return null;
  }

  async function submitAnswer(exitKind) {
    if (!S.activeQuestion || !S.taskId) return;
    const node = questionNode(S.activeQuestion);
    const editable = node && (node.data.status === "ACTIVE" || (node.data.status === "ANSWERED" && S.reanswerMode));
    if (!editable) return;
    const wasReanswer = !!(S.reanswerMode && S.supersedesAnswerId);
    const answerEl = $("focus-answer");
    const isNonAnswer = exitKind === "SKIP" || exitKind === "UNSURE" || exitKind === "DONT_UNDERSTAND";
    // CHOICE submits only the selected option (backend fills raw_text from options);
    // FREE submits the user's own text. Typing in the textarea auto-deselects the option.
    const rawText = isNonAnswer ? "" : (exitKind === "CHOICE" ? "" : answerEl.value);
    if (exitKind === "FREE" && !rawText.trim()) {
      toast(t("focus.toast.needAnswer"));
      answerEl.focus();
      return;
    }
    if (exitKind === "CHOICE" && S.activeOption === null) {
      toast(t("focus.toast.needOption"));
      return;
    }
    const body = {
      schema_version: "1.0",
      idempotency_key: newKey("panel-ans"),
      expected_revision: S.detail.task.revision,
      question_id: S.activeQuestion,
      exit_kind: exitKind,
      raw_text: rawText,
    };
    if (exitKind === "CHOICE") body.selected_option_index = S.activeOption;
    if (wasReanswer) body.supersedes_answer_id = S.supersedesAnswerId;
    try {
      await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/answers`, body, { envelope: true });
      S.drafts.delete(S.activeQuestion);
      savePersistedDrafts();
      answerEl.value = "";
      S.activeOption = null;
      if (S.pendingNonAnswer) { S.pendingNonAnswer = null; syncNonAnswerConfirm(); }
      S.reanswerMode = false;
      S.supersedesAnswerId = null;
      if (isNonAnswer) {
        toast(wasReanswer ? t("focus.toast.nonAnswerReanswer") : t("focus.toast.nonAnswer"));
      } else {
        const base = wasReanswer ? t("focus.toast.reansweredSaved") : t("focus.toast.saved");
        toast(S.binding && S.binding.connected
          ? t("focus.toast.withAgent", { base })
          : t("focus.toast.withoutAgent", { base }));
      }
      if (!isNonAnswer) openAgentTrace();
      await refreshBundle();
      updateFocusMeta();
    } catch (err) {
      toast(tErr(err, "focus.error.submitFailed"));
      $("focus-note").textContent = t("focus.note.submitFailed", { message: tErr(err, "") || (err.code || "") });
    }
  }

  document.querySelectorAll(".answers button").forEach(btn => {
    btn.addEventListener("click", () => {
      const action = btn.dataset.action;
      if (action === "submit") {
        const kind = selectedExitKind();
        if (!kind) {
          if (S.activeOption === null && !$("focus-answer").value.trim()) {
            toast(t("focus.toast.needAnswer"));
            return;
          }
        }
        submitAnswer(kind || "SKIP");
      } else if (action === "skip" || action === "unsure" || action === "dont_understand") {
        const node = S.activeQuestion ? questionNode(S.activeQuestion) : null;
        if (!node) return;
        let editable = node.data.status === "ACTIVE" || (node.data.status === "ANSWERED" && S.reanswerMode);
        if (!editable && node.data.status === "ANSWERED") {
          const ans = latestAnswerNode(S.activeQuestion);
          const latestAna = ans && ans.data.latest_analysis_id
            ? S.graph.nodes.find(n => n.type === "Analysis" && n.ref_id === ans.data.latest_analysis_id)
            : null;
          const finished = !latestAna || latestAna.data.status === "CANCELLED" || latestAna.data.status === "FAILED";
          if (ans && finished) {
            S.reanswerMode = true;
            S.supersedesAnswerId = ans.data.answer_id;
            S.activeOption = null;
            $("focus-answer").value = "";
            editable = true;
          } else {
            toast(t("focus.toast.reanswerFirst"));
            return;
          }
        }
        if (!editable) return;
        S.pendingNonAnswer = action === "skip" ? "SKIP" : (action === "unsure" ? "UNSURE" : "DONT_UNDERSTAND");
        S.activeOption = null;
        syncOptionSelection();
        syncNonAnswerConfirm();
      }
    });
  });

  $("btn-confirm-nonanswer").addEventListener("click", () => {
    if (S.pendingNonAnswer) submitAnswer(S.pendingNonAnswer);
  });
  $("btn-cancel-nonanswer").addEventListener("click", () => {
    S.pendingNonAnswer = null;
    syncNonAnswerConfirm();
    updateAnswerSummary();
  });

  $("focus-answer").addEventListener("input", () => {
    clearNonAnswerPending();
    const value = $("focus-answer").value;
    if (S.activeOption !== null && value.trim()) {
      // Typing your own answer is an implicit switch from CHOICE to FREE.
      S.activeOption = null;
      syncOptionSelection();
    } else {
      updateAnswerSummary();
    }
    if (S.activeQuestion) { S.drafts.set(S.activeQuestion, value); savePersistedDrafts(); }
  });

  $("btn-abandon").addEventListener("click", async () => {
    const answerId = $("btn-abandon").dataset.answerId;
    if (!answerId || !S.taskId) return;
    try {
      await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/answers/${encodeURIComponent(answerId)}/abandon`, {
        idempotency_key: newKey("panel-abandon"), reason_code: "USER_CANCELLED",
      });
      toast(t("focus.toast.abandoned"));
      S.reanswerMode = true;
      S.supersedesAnswerId = answerId;
      S.activeOption = null;
      S.pendingNonAnswer = null;
      if (S.activeQuestion) S.drafts.delete(S.activeQuestion);
      savePersistedDrafts();
      $("focus-answer").value = "";
      await refreshBundle();
      updateFocusMeta();
    } catch (err) {
      toast(tErr(err, "focus.error.abandonFailed"));
    }
  });

  $("btn-reanswer").addEventListener("click", async () => {
    if (!S.activeQuestion || !S.taskId) return;
    let ans = latestAnswerNode(S.activeQuestion);
    if (!ans) { toast(t("focus.toast.answerMissing")); return; }
    const latestAna = ans.data.latest_analysis_id
      ? S.graph.nodes.find(n => n.type === "Analysis" && n.ref_id === ans.data.latest_analysis_id)
      : null;
    const analysisPending = !!(latestAna && (latestAna.data.status === "PENDING" || latestAna.data.status === "FAILED"));
    if (analysisPending) {
      if (!window.confirm(t("focus.confirm.abandonPending"))) return;
      try {
        await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/answers/${encodeURIComponent(ans.data.answer_id)}/abandon`, {
          idempotency_key: newKey("panel-abandon"), reason_code: "USER_CANCELLED",
        });
        await refreshBundle();
        ans = latestAnswerNode(S.activeQuestion);
        if (!ans) { toast(t("focus.toast.answerMissing")); return; }
      } catch (err) {
        toast(tErr(err, "focus.error.abandonFailed"));
        return;
      }
    }
    S.reanswerMode = true;
    S.supersedesAnswerId = ans.data.answer_id;
    S.activeOption = null;
    S.pendingNonAnswer = null;
    S.drafts.delete(S.activeQuestion);
    savePersistedDrafts();
    $("focus-answer").value = "";
    updateFocusMeta();
    $("focus-answer").focus();
  });

  $("btn-cancel-reanswer").addEventListener("click", () => {
    S.reanswerMode = false;
    S.supersedesAnswerId = null;
    S.activeOption = null;
    S.pendingNonAnswer = null;
    if (S.activeQuestion) S.drafts.delete(S.activeQuestion);
    savePersistedDrafts();
    $("focus-answer").value = "";
    updateFocusMeta();
  });

  function closeFocus() {
    if (S.activeQuestion) {
      S.drafts.set(S.activeQuestion, $("focus-answer").value);
      savePersistedDrafts();
    }
    S.activeQuestion = null;
    $("focus-backdrop").hidden = true;
    if (S.graph) {
      document.querySelectorAll(".gnode.question").forEach(el => el.classList.remove("selected"));
    }
  }

  function rootMethod() {
    if (S.detail && S.detail.task && S.detail.task.questioning_method && QUESTION_METHODS[S.detail.task.questioning_method]) return S.detail.task.questioning_method;
    const q = S.graph && S.graph.nodes.find(n => n.type === "Question" && n.data.questioning_method);
    if (q && QUESTION_METHODS[q.data.questioning_method]) return q.data.questioning_method;
    return null;
  }

  function methodCatalogEntry(mid) {
    const found = (S.methodCatalog || []).find(m => m.id === mid);
    const id = QUESTION_METHODS[mid] ? mid : defaultMethodId();
    const instruction = (found && found.instruction) ? found.instruction : methodHint(id);
    return { id, label: methodLabel(id), hint: methodHint(id), instruction, built_in: id !== "custom" };
  }

  async function loadMethodCatalog(taskId = "") {
    try {
      const qs = taskId ? `?task_id=${encodeURIComponent(taskId)}` : "";
      const data = await api("GET", `/api/v1/panel/questioning-methods${qs}`);
      if (data && Array.isArray(data.methods) && data.methods.length) S.methodCatalog = data.methods;
    } catch (_) { /* fallback to bundled labels/hints */ }
  }

  function populateFocusMethodOptions() {
    const sel = $("focus-method");
    if (!sel) return;
    const current = sel.value;
    sel.replaceChildren();
    for (const [mid, info] of Object.entries(QUESTION_METHODS)) {
      const opt = document.createElement("option");
      opt.value = mid; opt.textContent = info.label;
      sel.appendChild(opt);
    }
    if (current && QUESTION_METHODS[current]) sel.value = current;
  }

  function syncMethodUiForTaskMode(taskMode) {
    const mode = taskMode === "coach" ? "coach" : "handoff";
    if (activeMethodMode !== mode || !QUESTION_METHODS[defaultMethodId()]) {
      syncMethodSet(mode);
      populateFocusMethodOptions();
      S.methodCatalog = [];
    }
  }

  function renderRootMethodCards(focusCustom = false) {
    const box = $("root-method-cards");
    if (!box) return;
    box.replaceChildren();
    const current = rootMethod();
    const preview = (S.rootPreviewMethod && QUESTION_METHODS[S.rootPreviewMethod]) ? S.rootPreviewMethod : current;
    S.rootPreviewMethod = preview;
    for (const [mid, info] of Object.entries(QUESTION_METHODS)) {
      const card = document.createElement("button");
      card.type = "button";
      card.className = "mode-card" + (mid === preview ? " active" : "");
      card.dataset.method = mid;
      const b = document.createElement("b");
      b.textContent = info.label;
      const sp = document.createElement("span");
      sp.textContent = info.hint;
      card.append(b, sp);
      card.addEventListener("click", () => {
        if (S.rootPreviewMethod === "custom") S.rootCustomDraft = $("root-method-instruction").value;
        S.rootPreviewMethod = mid;
        renderRootMethodCards(mid === "custom");
        if (mid !== "custom") {
          const prev = $("root-method-preview");
          if (prev && !prev.hidden) prev.scrollIntoView({ block: "nearest" });
        }
      });
      box.appendChild(card);
    }
    const ta = $("root-method-instruction");
    const customPanel = $("root-method-custom");
    const previewPanel = $("root-method-preview");
    const actions = $("root-method-actions");
    const customText = S.rootCustomDraft != null ? S.rootCustomDraft : ((S.detail && S.detail.task && S.detail.task.questioning_method_instruction) || "");
    if (document.activeElement !== ta) ta.value = customText;
    ta.placeholder = t("rootMethod.customPlaceholder");
    const isCustom = preview === "custom";
    const hasPreview = !!preview && !isCustom;
    customPanel.hidden = !isCustom;
    previewPanel.hidden = !hasPreview;
    actions.hidden = !hasPreview;
    if (hasPreview) {
      const entry = methodCatalogEntry(preview);
      $("root-method-preview-name").textContent = entry.label;
      $("root-method-preview-text").textContent = entry.instruction || entry.hint;
      const applyBtn = $("btn-apply-root-method");
      const isCurrent = preview === current;
      applyBtn.textContent = isCurrent ? t("rootMethod.currentDefault") : t("rootMethod.apply");
      applyBtn.disabled = isCurrent;
    }
    if (focusCustom) {
      customPanel.scrollIntoView({ block: "nearest" });
      ta.focus();
    }
  }

  function copyTextFallback(text) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (_) { ok = false; }
    document.body.removeChild(ta);
    return ok;
  }

  async function copyRootQuestion() {
    const text = (S.detail && S.detail.task && S.detail.task.head_question)
      || (S.graph && S.graph.nodes && (S.graph.nodes.find(n => n.type === "TaskRoot") || {}).label) || "";
    if (!text) { toast(t("rootMethod.noCoreQuestion")); return; }
    let ok = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch (_) { ok = false; }
    if (!ok) ok = copyTextFallback(text);
    toast(ok ? t("rootMethod.copied") : t("rootMethod.copyFailed"));
  }

  function clearRootRecommendationUI(showHint = false) {
    const box = $("root-recommendation");
    if (!box) return;
    box.replaceChildren();
    box.hidden = !showHint;
  }

  function renderRootRecommendation(data) {
    const box = $("root-recommendation");
    if (!box) return;
    box.replaceChildren();
    box.hidden = false;
    if (data.status === "PENDING") {
      box.textContent = t("rootMethod.ai.pending");
      box.className = "root-recommendation pending";
      return;
    }
    if (data.status === "FAILED") {
      box.textContent = t("rootMethod.ai.failed", { error: data.error || t("common.tryLater") });
      box.className = "root-recommendation failed";
      return;
    }
    box.className = "root-recommendation done";
    const head = document.createElement("div");
    head.className = "rec-title";
    head.textContent = t("rootMethod.ai.recommended", { method: methodLabel(data.method) });
    const reason = document.createElement("div");
    reason.className = "rec-reason";
    reason.textContent = data.reason || "";
    const apply = document.createElement("button");
    apply.type = "button";
    apply.className = "primary";
    apply.textContent = t("rootMethod.ai.applyRec");
    apply.addEventListener("click", () => selectRootMethod(data.method));
    box.append(head, reason, apply);
  }

  async function pollMethodRecommendation(taskId, remaining = 20) {
    if (!S.taskId || S.taskId !== taskId) return;
    if (remaining <= 0) {
      renderRootRecommendation({ status: "FAILED", error: t("rootMethod.ai.timeout") });
      return;
    }
    try {
      const res = await api("GET", `/api/v1/panel/tasks/${encodeURIComponent(taskId)}/recommend-method`);
      if (res.status === "PENDING") {
        renderRootRecommendation({ status: "PENDING" });
        setTimeout(() => pollMethodRecommendation(taskId, remaining - 1), 1200);
        return;
      }
      if (res.status === "DONE" || res.status === "FAILED") {
        renderRootRecommendation(res);
        return;
      }
    } catch (_) { /* keep polling */ }
    setTimeout(() => pollMethodRecommendation(taskId, remaining - 1), 1200);
  }

  async function requestMethodRecommendation() {
    if (!S.taskId) return;
    const btn = $("btn-recommend-method");
    if (btn) btn.disabled = true;
    renderRootRecommendation({ status: "PENDING" });
    try {
      await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/recommend-method`, {});
      pollMethodRecommendation(S.taskId);
    } catch (err) {
      renderRootRecommendation({ status: "FAILED", error: tErr(err, "common.requestFailed") });
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function openRootMethodModal() {
    clearRootRecommendationUI(false);
    const full = $("root-question-full");
    if (full) {
      full.textContent = (S.detail && S.detail.task && S.detail.task.head_question)
        || (S.graph && S.graph.nodes && (S.graph.nodes.find(n => n.type === "TaskRoot") || {}).label) || "";
    }
    if (!S.methodCatalog) await loadMethodCatalog();
    S.rootPreviewMethod = rootMethod();
    S.rootCustomDraft = (S.detail && S.detail.task && S.detail.task.questioning_method_instruction) || "";
    renderRootMethodCards(false);
    $("root-method-backdrop").hidden = false;
    if (S.rootPreviewMethod === "custom") {
      $("root-method-custom").scrollIntoView({ block: "nearest" });
    } else {
      const prev = $("root-method-preview");
      if (prev && !prev.hidden) prev.scrollIntoView({ block: "nearest" });
    }
  }

  function closeRootMethodModal() {
    const el = $("root-method-backdrop");
    if (el) el.hidden = true;
  }

  async function selectRootMethod(method, instruction = "") {
    if (!S.taskId || !QUESTION_METHODS[method]) return;
    if (method === "custom" && !String(instruction || "").trim()) {
      toast(t("rootMethod.error.needCustom"));
      $("root-method-instruction").focus();
      return;
    }
    try {
      const payload = { method };
      if (method === "custom") payload.instruction = instruction;
      await api("PUT", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/questioning-method`, payload);
      if (S.detail && S.detail.task) {
        S.detail.task.questioning_method = method;
        if (method === "custom") S.detail.task.questioning_method_instruction = instruction;
      }
      if (S.graph) {
        for (const n of S.graph.nodes) {
          if (n.type === "Question" && (n.data.status === "ACTIVE" || n.data.status === "QUEUED")) {
            n.data.questioning_method = method;
          }
        }
      }
      S.rootPreviewMethod = method;
      S.rootCustomDraft = method === "custom" ? instruction : S.rootCustomDraft;
      closeRootMethodModal();
      toast(t("rootMethod.toast.defaultSet", { method: methodLabel(method) }));
      await refreshBundle({ fit: false });
    } catch (err) {
      toast(tErr(err, "rootMethod.error.setFailed"));
    }
  }

  $("root-method-instruction").addEventListener("input", () => {
    S.rootCustomDraft = $("root-method-instruction").value;
  });
  $("btn-apply-root-method").addEventListener("click", () => {
    if (S.rootPreviewMethod && S.rootPreviewMethod !== "custom") selectRootMethod(S.rootPreviewMethod);
  });
  $("btn-save-custom-method").addEventListener("click", () => {
    selectRootMethod("custom", $("root-method-instruction").value.trim());
  });
  $("btn-copy-root-question").addEventListener("click", copyRootQuestion);
  $("btn-recommend-method").addEventListener("click", requestMethodRecommendation);
  if ($("btn-close-trace")) $("btn-close-trace").addEventListener("click", closeAgentTrace);
  if ($("tab-info")) $("tab-info").addEventListener("click", () => setShelfTab("info"));
  if ($("tab-questions")) $("tab-questions").addEventListener("click", () => setShelfTab("questions"));
  if ($("btn-info-close")) $("btn-info-close").addEventListener("click", () => { $("info-detail-backdrop").hidden = true; });
  if ($("btn-user-layer")) $("btn-user-layer").addEventListener("click", openUserLayer);
  if ($("btn-user-layer-close")) $("btn-user-layer-close").addEventListener("click", () => { $("user-layer-backdrop").hidden = true; });
  if ($("user-layer-backdrop")) $("user-layer-backdrop").addEventListener("click", (e) => { if (e.target === $("user-layer-backdrop")) $("user-layer-backdrop").hidden = true; });
  if ($("info-detail-backdrop")) $("info-detail-backdrop").addEventListener("click", (e) => { if (e.target === $("info-detail-backdrop")) $("info-detail-backdrop").hidden = true; });
  $("btn-close-root-method").addEventListener("click", closeRootMethodModal);
  $("root-method-backdrop").addEventListener("click", (e) => { if (e.target === $("root-method-backdrop")) closeRootMethodModal(); });

  (function initFocusMethodSelect() {
    const sel = $("focus-method");
    if (!sel) return;
    I18n.ready.then(() => populateFocusMethodOptions());
    sel.addEventListener("change", async () => {
      const qid = S.activeQuestion, taskId = S.taskId;
      if (!qid || !taskId) return;
      const method = sel.value;
      try {
        await api("PUT", `/api/v1/panel/tasks/${encodeURIComponent(taskId)}/questions/${encodeURIComponent(qid)}/questioning-method`, { method });
        const node = questionNode(qid);
        if (node) node.data.questioning_method = method;
        $("focus-method-hint").textContent = methodInfo(method).hint;
        toast(t("rootMethod.toast.nodeSet", { method: methodLabel(method) }));
        await refreshBundle({ fit: false });
      } catch (err) {
        toast(tErr(err, "rootMethod.error.switchFailed"));
        const node = questionNode(qid);
        syncFocusMethod(node ? node.data.questioning_method : defaultMethodId(), true);
      }
    });
  })();

  $("btn-close-focus").addEventListener("click", closeFocus);
  $("focus-backdrop").addEventListener("click", (e) => { if (e.target === $("focus-backdrop")) closeFocus(); });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("focus-backdrop").hidden) closeFocus();
    else if (!$("candidates-backdrop").hidden) closeCandidates();
    else if (!$("binding-backdrop").hidden) closeBinding();
    else if (!$("result-backdrop").hidden) closeResult();
    else if (!$("root-method-backdrop").hidden) closeRootMethodModal();
    else if (!$("newtask-backdrop").hidden) $("newtask-backdrop").hidden = true;
  });

  // ------------------------------------------------------- candidate drawer
  function openCandidates() {
    renderCandidates();
    $("candidates-backdrop").hidden = false;
  }

  function closeCandidates() {
    $("candidates-backdrop").hidden = true;
  }

  function renderCandidates() {
    const groups = openCandidateSets();
    const box = $("cand-groups");
    box.replaceChildren();
    $("btn-start-candidates").hidden = true;
    if (!groups.length) {
      const note = document.createElement("div");
      note.className = "shelf-empty";
      note.textContent = t("candidates.empty");
      box.appendChild(note);
      return;
    }
    for (const group of groups) {
      const wrap = document.createElement("section");
      wrap.className = "cand-group";
      const head = document.createElement("div");
      head.className = "cand-group-head";
      const groupLabel = document.createElement("span");
      groupLabel.textContent = group.set.generation_mode === "initial" ? t("candidates.initial") : t("candidates.followup");
      const st = document.createElement("span");
      st.textContent = tn("candidates.available", group.candidates.length);
      head.append(groupLabel, st);
      wrap.appendChild(head);
      for (const c of group.candidates) {
        const label = document.createElement("label");
        label.className = "cand-card";
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.value = c.candidate_id;
        const copy = document.createElement("span");
        const ct = document.createElement("span");
        ct.className = "ct";
        ct.textContent = c.text;
        const cs = document.createElement("span");
        cs.className = "cs";
        cs.textContent = t("candidates.meta", { angle: c.angle_tag || t("branch.fallback"), purpose: c.why_asked ? c.why_asked.purpose : "" });
        copy.append(ct, cs);
        label.append(cb, copy);
        wrap.appendChild(label);
      }
      const action = document.createElement("div");
      action.className = "drawer-actions";
      const start = document.createElement("button");
      start.type = "button";
      start.className = "primary";
      start.textContent = t("candidates.start");
      start.addEventListener("click", async () => {
        const ids = Array.from(wrap.querySelectorAll("input:checked")).map(x => x.value);
        if (!ids.length) { toast(t("candidates.toast.selectAtLeastOne")); return; }
        try {
          await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/select`, {
            candidate_set_id: group.set.candidate_set_id,
            candidate_ids: ids,
            expected_revision: S.detail.task.revision,
          });
          closeCandidates();
          toast(ids.length > 1 ? tn("candidates.toast.startedMany", ids.length) : t("candidates.toast.started"));
          await refreshBundle({ fit: true });
        } catch (err) {
          toast(tErr(err, "candidates.error.startFailed"));
        }
      });
      action.appendChild(start);
      wrap.appendChild(action);
      box.appendChild(wrap);
    }
  }

  $("btn-candidates").addEventListener("click", openCandidates);
  $("btn-close-candidates").addEventListener("click", closeCandidates);
  $("candidates-backdrop").addEventListener("click", (e) => { if (e.target === $("candidates-backdrop")) closeCandidates(); });
  $("btn-start-candidates").hidden = true;

  // ----------------------------------------------------------- binding modal
  function openBinding() {
    S.bindingOpen = true;
    $("binding-backdrop").hidden = false;
    loadBinding();
  }

  function closeBinding() {
    S.bindingOpen = false;
    $("binding-backdrop").hidden = true;
  }

  async function pollAutoBind() {
    if (!S.taskId || S.autoBindBusy) return;
    try {
      const pending = await api("GET", "/api/v1/panel/auto-connect/pending");
      const hasPending = !!(pending && pending.available && pending.offer_id);
      const b = S.binding;
      const needsBind = !b || !b.connected || !!b.needs_reconnect;
      if (!hasPending && !needsBind) return;
      if (hasPending && !needsBind && S.lastAutoBindOffer === pending.offer_id) return;
      if (!hasPending) {
        const now = Date.now();
        if (S.lastAutoBindRetryAt && now - S.lastAutoBindRetryAt < 4000) return;
        S.lastAutoBindRetryAt = now;
      }
      S.autoBindBusy = true;
      const res = await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/host-binding/auto`, {});
      if (res && res.connected) {
        const changed = !b || !b.connected || !!b.needs_reconnect;
        S.autoBindAttempted.delete(S.taskId);
        if (hasPending) S.lastAutoBindOffer = pending.offer_id;
        if (changed) {
          toast(t("binding.toast.connected"));
          await loadBinding();
        }
      } else if (hasPending) {
        S.lastAutoBindOffer = null;
      }
    } catch (_) {
      S.lastAutoBindOffer = null;
    } finally {
      S.autoBindBusy = false;
    }
  }

  async function loadBinding() {
    if (!S.taskId) return;
    try {
      const info = await api("GET", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/host-binding`);
      S.binding = info;
      renderBinding();
      updateBindingButton();
    } catch (err) {
      $("binding-status").textContent = tErr(err, "binding.error.loadFailed");
    }
  }

  function renderBinding() {
    const info = S.binding || { connected: false, status: "disconnected" };
    const box = $("binding-status");
    box.replaceChildren();
    const big = document.createElement("div");
    big.className = "big";
    const pill = document.createElement("span");
    pill.className = "pill " + (info.connected ? "ok" : (info.needs_reconnect ? "warn" : "bad"));
    pill.textContent = t("binding.status." + info.status, null, info.status);
    big.appendChild(pill);
    if (info.friendly_name_key) {
      big.appendChild(document.createTextNode("  " + t(info.friendly_name_key, { surface: info.surface || "" })));
    } else if (info.friendly_name) {
      big.appendChild(document.createTextNode("  " + String(info.friendly_name)));
    }
    const sub = document.createElement("div");
    sub.className = "rm muted small";
    sub.textContent = info.connected
      ? t("binding.sub.connected")
      : (S.autoConnect ? t("binding.sub.auto") : t("binding.sub.manual"));
    box.append(big, sub);
    $("btn-bind-revoke").hidden = !info.connected && !info.needs_reconnect;
  }

  function updateBindingButton() {
    const info = S.binding;
    const btn = $("btn-binding");
    if (!info || info.status === "disconnected" || info.status === "expired") btn.textContent = t("binding.button.disconnected");
    else if (info.status === "stale") btn.textContent = t("binding.button.stale");
    else btn.textContent = t("binding.button.connected");
  }

  $("btn-binding").addEventListener("click", openBinding);
  $("btn-close-binding").addEventListener("click", closeBinding);
  $("binding-backdrop").addEventListener("click", (e) => { if (e.target === $("binding-backdrop")) closeBinding(); });

  $("btn-bind-revoke").addEventListener("click", async () => {
    if (!S.taskId) return;
    try {
      await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/host-binding/revoke`, {});
      toast(t("binding.toast.disconnected"));
      await loadBinding();
    } catch (err) {
      toast(tErr(err, "binding.error.disconnectFailed"));
    }
  });

  const resultsUI = window.AskMeResults.attach({ S, $, api, toast, renderMathText });
  function closeResult() { return resultsUI.closeResult(); }
  function refreshResultModal(silent) { return resultsUI.refreshResultModal(silent); }

  // ------------------------------------------------------------- interview mode
  function paintModeCards(container, activeMode) {
    if (!container) return;
    container.querySelectorAll(".mode-card").forEach(btn => {
      btn.classList.toggle("active", btn.dataset.mode === activeMode);
    });
  }

  function setNewTaskMode(mode) {
    S.newTaskMode = mode === "deliberation" ? "deliberation" : "brainstorm";
    paintModeCards($("newtask-mode-cards"), S.newTaskMode);
  }

  function openModeModal() {
    if (!S.detail) return;
    const mode = S.detail.interview_mode || "brainstorm";
    paintModeCards(document.querySelector("#mode-backdrop .mode-cards"), mode);
    $("mode-note").textContent = mode === "deliberation"
      ? t("mode.note.deliberation")
      : t("mode.note.brainstorm");
    $("mode-backdrop").hidden = false;
  }

  function closeModeModal() {
    $("mode-backdrop").hidden = true;
  }

  async function applyInterviewMode(mode) {
    if (!S.taskId || !S.detail) return;
    const current = S.detail.interview_mode || "brainstorm";
    if (mode === current) { closeModeModal(); return; }
    try {
      await api("PUT", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/interview-mode`, {
        mode, expected_revision: S.detail.task.revision,
      });
      closeModeModal();
      toast(t("mode.toast.switched", { mode: modeLabel(mode) }));
      await refreshBundle({ fit: false });
    } catch (err) {
      toast(tErr(err, "mode.error.switchFailed"));
      if (err.code === "STALE_REVISION") { closeModeModal(); await refreshBundle({ fit: false }); }
    }
  }

  $("btn-mode").addEventListener("click", openModeModal);
  $("btn-close-mode").addEventListener("click", closeModeModal);
  $("mode-backdrop").addEventListener("click", (e) => { if (e.target === $("mode-backdrop")) closeModeModal(); });
  document.querySelectorAll("#mode-backdrop .mode-card").forEach(btn => {
    btn.addEventListener("click", () => applyInterviewMode(btn.dataset.mode));
  });

  const learningUI = window.AskMeLearningUI.attach({ S, $, api, toast, openFocus, refreshBundle });
  function loadLearningCatalog() { return learningUI.loadLearningCatalog(); }
  function currentLearningStrategyId() { return learningUI.currentLearningStrategyId(); }
  function renderLearningButton() { return learningUI.renderLearningButton(); }
  function populateNewTaskLearningSelect() { return learningUI.populateNewTaskLearningSelect(); }
  function closeLearningModal() { return learningUI.closeLearningModal(); }
  function closeLearningPlanModal() { return learningUI.closeLearningPlanModal(); }
  function requestStrategyRecommendation(taskId, opts) { return learningUI.requestStrategyRecommendation(taskId, opts); }

  // ------------------------------------------------------------- workspace modal
  function openWorkspaceModal() {
    const backdrop = $("workspace-backdrop");
    if (!backdrop) return;
    $("workspace-name-input").value = "";
    $("workspace-desc-input").value = "";
    backdrop.hidden = false;
    $("workspace-name-input").focus();
  }

  function closeWorkspaceModal() {
    const backdrop = $("workspace-backdrop");
    if (backdrop) backdrop.hidden = true;
  }

  async function createWorkspaceFromModal() {
    const name = ($("workspace-name-input").value || "").trim();
    if (!name) { toast(t("workspace.error.nameRequired")); return; }
    const btn = $("btn-create-workspace");
    if (btn) btn.disabled = true;
    try {
      const res = await api("POST", "/api/v1/panel/workspaces", {
        name,
        description: ($("workspace-desc-input").value || "").trim(),
      });
      closeWorkspaceModal();
      await loadTasks();
      toast(t("workspace.toast.created", { name: (res.workspace && res.workspace.name) || name }));
    } catch (err) {
      toast(t("workspace.error.createFailed", { error: tErr(err, "common.tryLater") }));
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // ------------------------------------------------------------- new task
  function setNewTaskTaskMode(taskMode) {
    S.newTaskTaskMode = taskMode === "coach" ? "coach" : "handoff";
    if (!S.newTaskWorkspaceTouched) {
      const wsSel = $("newtask-workspace");
      const wanted = S.newTaskTaskMode === "coach" ? "ws_default_learn" : "ws_default_work";
      if (wsSel && Array.from(wsSel.options || []).some(o => o.value === wanted)) wsSel.value = wanted;
    }
    const container = $("newtask-taskmode-cards");
    if (container) container.querySelectorAll(".mode-card").forEach(btn => {
      btn.classList.toggle("active", btn.dataset.taskMode === S.newTaskTaskMode);
    });
    const fields = $("newtask-coach-fields");
    if (fields) fields.hidden = S.newTaskTaskMode !== "coach";
    const interviewCards = $("newtask-mode-cards");
    if (interviewCards) interviewCards.closest(".mode-cards").style.opacity = S.newTaskTaskMode === "coach" ? "0.45" : "1";
  }

  function openNewTask() {
    $("newtask-title-input").value = "";
    const sel = $("newtask-workspace");
    sel.replaceChildren();
    const allWorkspaces = visibleWorkspaces();
    const selectable = allWorkspaces;
    for (const ws of selectable) {
      const opt = document.createElement("option");
      opt.value = ws.workspace_id;
      opt.textContent = workspaceDisplayName(ws) || t("workspace.other");
      sel.appendChild(opt);
    }
    let preferred = null;
    try { preferred = localStorage.getItem("askme.lastWorkspace"); } catch (_) { /* ignore */ }
    if (preferred && selectable.some(w => w.workspace_id === preferred)) sel.value = preferred;
    else if (selectable.some(w => w.workspace_id === "ws_default_work")) sel.value = "ws_default_work";
    else if (selectable.some(w => w.workspace_id === "ws_default_other")) sel.value = "ws_default_other";
    else if (selectable.length) sel.value = selectable[0].workspace_id;
    S.newTaskWorkspaceTouched = false;
    setNewTaskMode("brainstorm");
    for (const id of ["newtask-coach-material", "newtask-coach-title", "newtask-coach-url", "newtask-coach-path"]) {
      const el = $(id); if (el) el.value = "";
    }
    const fileEl = $("newtask-coach-file");
    if (fileEl) fileEl.value = "";
    setNewTaskTaskMode("handoff");
    populateNewTaskLearningSelect();
    $("newtask-backdrop").hidden = false;
    $("newtask-title-input").focus();
  }

  $("btn-toggle-left").addEventListener("click", () => toggleSidePanel("left"));
  $("btn-collapse-left").addEventListener("click", () => setSidePanelCollapsed("left", true));
  $("btn-toggle-right").addEventListener("click", () => toggleSidePanel("right"));
  $("btn-collapse-right").addEventListener("click", () => setSidePanelCollapsed("right", true));
  $("btn-new-workspace").addEventListener("click", openWorkspaceModal);
  $("btn-close-workspace").addEventListener("click", closeWorkspaceModal);
  $("workspace-backdrop").addEventListener("click", (e) => { if (e.target === $("workspace-backdrop")) closeWorkspaceModal(); });
  $("btn-create-workspace").addEventListener("click", createWorkspaceFromModal);
  $("workspace-name-input").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); createWorkspaceFromModal(); } });
  $("btn-new-task").addEventListener("click", openNewTask);
  $("btn-close-newtask").addEventListener("click", () => { $("newtask-backdrop").hidden = true; });
  $("newtask-backdrop").addEventListener("click", (e) => { if (e.target === $("newtask-backdrop")) $("newtask-backdrop").hidden = true; });
  document.querySelectorAll("#newtask-mode-cards .mode-card").forEach(btn => {
    btn.addEventListener("click", () => setNewTaskMode(btn.dataset.mode));
  });
  document.querySelectorAll("#newtask-taskmode-cards .mode-card").forEach(btn => {
    btn.addEventListener("click", () => setNewTaskTaskMode(btn.dataset.taskMode));
  });
  const newTaskWs = $("newtask-workspace");
  if (newTaskWs) newTaskWs.addEventListener("change", () => { S.newTaskWorkspaceTouched = true; });
  const coachFile = $("newtask-coach-file");
  if (coachFile) coachFile.addEventListener("change", async () => {
    const file = coachFile.files && coachFile.files[0];
    if (!file) return;
    if (file.size > 15 * 1024 * 1024) {
      toast(t("newTask.error.tooLarge"));
      coachFile.value = "";
      return;
    }
    try {
      toast(t("newTask.toast.readingMaterial"));
      const bytes = new Uint8Array(await file.arrayBuffer());
      let binary = "";
      const chunk = 0x8000;
      for (let i = 0; i < bytes.length; i += chunk) {
        binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
      }
      const res = await api("POST", "/api/v1/panel/coach/extract", {
        file_name: file.name, content_base64: btoa(binary),
      });
      const mat = $("newtask-coach-material");
      if (mat) mat.value = res.text || "";
      const titleEl = $("newtask-coach-title");
      if (titleEl && !titleEl.value.trim()) titleEl.value = file.name.replace(/\.[^.]+$/, "");
      toast(res.truncated
        ? t("newTask.toast.materialLoadedTruncated", { name: file.name, chars: res.chars })
        : t("newTask.toast.materialLoaded", { name: file.name, chars: res.chars }));
    } catch (err) {
      toast(tErr(err, "newTask.error.readFile"));
      coachFile.value = "";
    }
  });
  $("btn-create-task").addEventListener("click", async () => {
    const head = $("newtask-title-input").value.trim();
    if (!head) { toast(t("newTask.error.coreRequired")); return; }
    const workspaceId = $("newtask-workspace").value;
    const taskMode = S.newTaskTaskMode === "coach" ? "coach" : "handoff";
    const coachMaterial = ($("newtask-coach-material")?.value || "").trim();
    const coachUrl = ($("newtask-coach-url")?.value || "").trim();
    const coachPath = ($("newtask-coach-path")?.value || "").trim();
    const coachTitle = ($("newtask-coach-title")?.value || "").trim();
    if (taskMode === "coach" && !coachMaterial && !coachUrl && !coachPath) {
      toast(t("newTask.error.coachNeedsMaterial"));
      return;
    }
    try {
      try { localStorage.setItem("askme.lastWorkspace", workspaceId); } catch (_) { /* ignore */ }
      const payload = {
        idempotency_key: newKey("ui-create"),
        head_question: head,
        workspace_id: workspaceId,
        interview_mode: taskMode === "coach" ? "brainstorm" : S.newTaskMode,
        task_mode: taskMode,
      };
      if (taskMode === "coach") {
        if (coachMaterial) payload.coach_material = coachMaterial;
        if (coachPath) payload.coach_material_path = coachPath;
        if (coachUrl) payload.coach_source_url = coachUrl;
        if (coachTitle) payload.coach_source_title = coachTitle;
      }
      const created = await api("POST", "/api/v1/panel/tasks", payload);
      const chosenStrategy = ($("newtask-learning-strategy")?.value || "adaptive");
      $("newtask-backdrop").hidden = true;
      await loadTasks();
      if (created && created.task) {
        if (chosenStrategy && chosenStrategy !== "adaptive" && chosenStrategy !== "__ai__") {
          try {
            await api("PUT", `/api/v1/panel/tasks/${encodeURIComponent(created.task.task_id)}/learning-strategy`, { strategy_id: chosenStrategy });
          } catch (_) { /* task opens with default adaptive; user can change later */ }
        }
        await selectTask(created.task.task_id);
        if (chosenStrategy === "__ai__") {
          requestStrategyRecommendation(created.task.task_id, { fromNewTask: true });
        }
      }
    } catch (err) {
      toast(tErr(err, "newTask.error.createFailed"));
    }
  });

  // ------------------------------------------------------------- misc buttons
  $("btn-start-opening").addEventListener("click", async () => {
    if (!S.taskId) return;
    if (!rootMethod()) {
      toast(t("topbar.start.toast.needMethod"));
      return;
    }
    const btn = $("btn-start-opening");
    btn.disabled = true;
    try {
      const res = await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/opening`, {});
      if (res.queued) {
        const connected = !!(S.binding && S.binding.connected);
        toast(res.already_queued
          ? t("topbar.start.toast.queuedAlready")
          : (connected ? t("topbar.start.toast.queuedConnected") : t("topbar.start.toast.queuedDisconnected")));
      } else {
        toast(t("topbar.start.toast.notNeeded"));
      }
      await refreshBundle({ fit: true });
    } catch (err) {
      toast(tErr(err, "topbar.start.toast.failed"));
    } finally {
      updateStartButton();
    }
  });
  $("btn-fit").addEventListener("click", fitGraph);
  $("btn-reconcile").addEventListener("click", async () => {
    if (!S.taskId) return;
    try {
      const res = await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/compat-mode/reconcile`, {});
      toast(res.reset ? t("compat.toast.restored") : (res.after === "LEGACY_READ_ONLY" ? t("compat.toast.stillReadOnly") : t("compat.toast.checked")));
      await refreshBundle({ fit: false });
    } catch (err) {
      toast(tErr(err, "compat.error.failed"));
    }
  });

  bindGraphNavigation();
  I18n.ready.then(() => { loadPersistedDrafts(); applyPanelCollapse(); boot(); });
})();
